"""devloop: a local verification already green is not run again (#863).

Before running the local tests, the dispatcher looks in the ledger of the same issue or PR for a
``pass`` with the same tree before and after, the same command, the same fingerprint of the
environment and the same version of devloop, without warnings of cost: then it records a
``verification`` marked ``reused``, that names that run, and runs nothing. The suite that stands
for an absent CI before the promotion follows the same rule, and the receipt says so.
``reuse_local_tests = false`` runs the tests every time."""

import dataclasses
import unittest
from pathlib import Path
from unittest import mock

from devloop import config, ledger, localtests, receipt, redact
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from helpers import devloop_project
from test_devloop import CFG, FakeRunner, pr
from test_devloop_ledger import LedgerGH, TreeWS

VERSION = 'abcdef012345'
COMMAND = 'python3 -m unittest discover -s tests -p test_x.py'
PATH = Path('/wt/issue-7')
WHERE = (7, 'implement')


class ReuseDispatcherTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch('devloop.dispatcher.devloop_version', return_value=VERSION)
        self.version = patcher.start()
        self.addCleanup(patcher.stop)

    def make(self, cfg=CFG, **ws):
        self.gh = LedgerGH()
        self.ws = TreeWS(by_tests=(), **ws)
        self.logs = []
        return Dispatcher(cfg, self.gh, self.ws, FakeRunner(), log=self.logs.append,
                          ledger=Ledger(self.gh))

    def checks(self, number=7):
        return self.gh.records(number, 'verification')

    def test_a_second_step_on_the_same_tree_reuses_the_first_run(self):
        d = self.make()
        passed, _, first = d._run_tests(WHERE, PATH, 1, COMMAND)
        self.assertTrue(passed)
        passed, tail, entry = d._run_tests((7, 'fix'), PATH, 1, COMMAND)
        self.assertTrue(passed)
        self.assertEqual(tail, '')
        # The command ran once: the second step reused the first run.
        self.assertEqual(self.ws.commands, [(PATH, COMMAND)])
        original, reused = self.checks()
        self.assertNotIn('reused', original)
        self.assertEqual((original['devloop'], len(original['environment'])), (VERSION, 64))
        self.assertEqual(reused['reused'], {'comment': first.comment_id, 'section': None,
                                            'kind': 'implement', 'attempt': 1,
                                            'at': original['at']})
        self.assertEqual((reused['kind'], reused['outcome'], reused['command'],
                          reused['tree_before'], reused['tree_after'], reused['duration_ms']),
                         ('fix', 'pass', COMMAND, 't1', 't1', 0))
        self.assertEqual((reused['environment'], reused['devloop']),
                         (original['environment'], VERSION))
        # Whoever reads the ledger sees it was not run again, and which run it reuses.
        body = self.gh.thread[7][-1]['body']
        self.assertIn('**Verifica riusata** (#863): il comando non è stato rieseguito', body)
        self.assertIn(f'commento `{first.comment_id}`', body)
        self.assertTrue(any('not run again' in line for line in self.logs))
        # Bound to the commit whose tree is the one tested, as a run is.
        self.assertTrue(d.ledger.bind_commit(entry, 'c0ffee', 't1'))

    def test_a_command_redacted_in_the_ledger_is_still_reused(self):
        # The ledger publishes ``command`` redacted (redact.TEXT_FIELDS): a path of the host in
        # the command becomes a parameter. The comparison uses the digest of the command run.
        d = self.make()
        d.gh = redact.RedactingClient(self.gh, redact.Redactor(
            paths=[('AGENT_HOME', '/srv/agent-x')]))
        d.ledger = Ledger(d.gh)
        command = '/srv/agent-x/venv/bin/python -m pytest'
        _, _, first = d._run_tests(WHERE, PATH, 1, command)
        d._run_tests((7, 'fix'), PATH, 1, command)
        self.assertEqual(self.ws.commands, [(PATH, command)])
        original, reused = self.checks()
        self.assertEqual(original['command'], '$AGENT_HOME/venv/bin/python -m pytest')
        self.assertEqual(original['command_print'], localtests.command_print(command))
        self.assertEqual(reused['command_print'], original['command_print'])
        self.assertEqual(reused['reused']['comment'], first.comment_id)
        # Another command whose redacted text is the same is not the same command.
        d._run_tests((7, 'fix'), PATH, 2, '/srv/agent-y/venv/bin/python -m pytest')
        self.assertEqual(len(self.ws.commands), 2)

    def test_a_reuse_points_to_the_original_run_not_to_another_reuse(self):
        d = self.make()
        _, _, first = d._run_tests(WHERE, PATH, 1, COMMAND)
        d._run_tests(WHERE, PATH, 2, COMMAND)
        d._run_tests(WHERE, PATH, 3, COMMAND)
        self.assertEqual(len(self.ws.commands), 1)
        self.assertEqual([c.get('reused', {}).get('comment') for c in self.checks()],
                         [None, first.comment_id, first.comment_id])

    def test_what_changes_the_outcome_runs_the_tests_again(self):
        cases = {
            'another tree': dict(trees=('t1', 't1', 't1', 't2')),
            'another command': dict(command='python3 -m unittest discover -s tests -p y.py'),
            'a failed run': dict(tests=(False, True)),
            'another version of devloop (pin)': dict(version='fedcba987654'),
            'another environment': dict(cfg=dataclasses.replace(CFG, test_timeout_seconds=99)),
            'another mode of local_tests': dict(cfg=dataclasses.replace(CFG, local_tests='full')),
            'another test_cmd': dict(cfg=dataclasses.replace(CFG, test_cmd='make test')),
            'another PR': dict(where=(8, 'fix')),
        }
        for name, case in cases.items():
            with self.subTest(name):
                d = self.make(**({'trees': case['trees']} if 'trees' in case else {}),
                              **({'tests': case['tests']} if 'tests' in case else {}))
                d._run_tests(WHERE, PATH, 1, COMMAND)
                if 'version' in case:
                    self.version.return_value = case['version']
                if 'cfg' in case:
                    d.cfg = case['cfg']
                command = case.get('command', COMMAND)
                where = case.get('where', WHERE)
                d._run_tests(where, PATH, 2, command)
                self.version.return_value = VERSION
                self.assertEqual(len(self.ws.commands), 2)
                self.assertFalse([c for c in self.checks(where[0]) if 'reused' in c])

    def test_a_run_with_a_warning_of_cost_is_never_reused(self):
        cases = {
            'oom': {'oom_kills': 1},
            'time limit': {'timeout': True},
            'signal': {'child_signal': 9},
            'memory beyond [test_cost]': {'peak_memory_pct': 99},
        }
        for name, measures in cases.items():
            with self.subTest(name):
                d = self.make()
                self.ws.measures = lambda path, m=measures: dict(m)
                d._run_tests(WHERE, PATH, 1, COMMAND)
                first = self.checks()[0]
                self.assertTrue(first['cost_warnings'])
                self.ws.measures = lambda path: None
                d._run_tests(WHERE, PATH, 2, COMMAND)
                self.assertEqual(len(self.ws.commands), 2)
                self.assertFalse([c for c in self.checks() if 'reused' in c])

    def test_a_run_whose_tests_changed_the_tree_is_never_reused(self):
        # The tree after the first run is not the one before: no commit is bound, no reuse.
        d = self.make(trees=('t1', 't1', 't2', 't1'))
        d._run_tests(WHERE, PATH, 1, COMMAND)
        d._run_tests(WHERE, PATH, 2, COMMAND)
        self.assertEqual(len(self.ws.commands), 2)

    def test_a_later_failure_on_the_same_tree_runs_the_tests_again(self):
        d = self.make(tests=(True, False, True))
        d._run_tests(WHERE, PATH, 1, COMMAND)
        # A reuse is not a run: force a second real run that fails on the same tree.
        d.cfg = dataclasses.replace(CFG, reuse_local_tests=False)
        d._run_tests(WHERE, PATH, 2, COMMAND)
        d.cfg = CFG
        d._run_tests(WHERE, PATH, 3, COMMAND)
        self.assertEqual(len(self.ws.commands), 3)

    def test_with_the_key_off_the_tests_always_run(self):
        d = self.make(cfg=dataclasses.replace(CFG, reuse_local_tests=False))
        for attempt in (1, 2, 3):
            d._run_tests(WHERE, PATH, attempt, COMMAND)
        self.assertEqual(len(self.ws.commands), 3)
        self.assertFalse([c for c in self.checks() if 'reused' in c])

    def test_an_unknown_version_of_devloop_never_reuses(self):
        self.version.return_value = 'non nota'
        d = self.make()
        d._run_tests(WHERE, PATH, 1, COMMAND)
        d._run_tests(WHERE, PATH, 2, COMMAND)
        self.assertEqual(len(self.ws.commands), 2)

    def test_the_suite_before_the_promotion_reuses_the_one_before_the_review(self):
        # #863, decision of the operator: the full suite that stands for an absent CI, before the
        # review and again before the promotion of the same head, follows the same rule.
        d = self.make(cfg=dataclasses.replace(CFG, local_tests='changed'))
        p = pr(checks='none')
        self.assertTrue(d._full_suite_without_ci(p, Path('/wt/pr-100'), 'pr-100'))
        self.assertTrue(d._full_suite_without_ci(p, Path('/wt/pr-100'), 'pr-100',
                                                 approved=True))
        self.assertEqual(self.ws.commands, [(Path('/wt/pr-100-review'), CFG.test_cmd)])
        original, reused = self.checks(100)
        self.assertEqual(reused['reused']['at'], original['at'])
        # The receipt of the promotion says the verification is reused, and names the original.
        records = ledger.collect(self.gh.thread[100], lambda login: True)
        content = {'head': 'h' * 40, 'verifications': {
            'local': [receipt._verification(v) for v in records['verifications']],
            'head': [], 'ci': None}}
        text = '\n'.join(receipt._verifications(receipt.TEXTS.texts('Italian'), content))
        self.assertIn('**Verifiche riusate** (#863), non rieseguite', text)
        self.assertIn(f'riusa l\'esecuzione del commento `{reused["reused"]["comment"]}`', text)


class ReusableTests(unittest.TestCase):
    """``localtests.reusable`` alone, on the records of one issue or PR."""

    def record(self, **changes):
        return dict({'type': 'verification', 'kind': 'fix', 'attempt': 1, 'command': COMMAND,
                     'command_print': localtests.command_print(COMMAND), 'outcome': 'pass', 'tree_before': 't1', 'tree_after': 't1',
                     'environment': 'e', 'devloop': VERSION, 'at': 'x'}, **changes)

    def find(self, *records):
        return localtests.reusable(list(enumerate(records)), 't1', COMMAND, 'e', VERSION)

    def test_a_clean_pass_with_everything_the_same_is_reused(self):
        self.assertEqual(self.find(self.record()), (0, self.record()))

    def test_anything_else_is_not(self):
        for name, changes in {
                'fail': {'outcome': 'fail'}, 'tree before': {'tree_before': 't2'},
                'tree after': {'tree_after': 't2'},
                'command': {'command_print': localtests.command_print('make')},
                'no digest of the command': {'command_print': None},
                'environment': {'environment': 'f'}, 'version': {'devloop': 'other'},
                'no environment, before #863': {'environment': None},
                'no version, before #863': {'devloop': None},
                'cost warning': {'cost_warnings': ['growth']},
                'oom': {'measures': {'oom_kills': 2}},
                'time limit': {'measures': {'timeout': True}},
                'shell signal': {'measures': {'shell_signal': 9}},
                'changed by tests': {'changed_by_tests': ['x.pyc']},
                'retry alone': {'retried': ['test_x.T.test_a']},
                'prepare': {'kind': 'prepare'}}.items():
            with self.subTest(name):
                self.assertIsNone(self.find(self.record(**changes)))

    def test_only_the_latest_comparable_run_counts_and_never_a_reuse(self):
        self.assertIsNone(self.find(self.record(), self.record(outcome='fail')))
        self.assertEqual(self.find(self.record(), self.record(reused={'comment': 0}))[0], 0)
        self.assertEqual(self.find(self.record(outcome='fail'), self.record())[0], 1)

    def test_the_fingerprint_depends_on_every_fact(self):
        base = {'test_cmd': 'make', 'env': {'A': '1'}}
        self.assertEqual(localtests.environment_print(base),
                         localtests.environment_print(dict(reversed(list(base.items())))))
        self.assertNotEqual(localtests.environment_print(base),
                            localtests.environment_print(dict(base, env={'A': '2'})))


class ConfigTests(unittest.TestCase):
    def test_on_by_default_and_a_boolean(self):
        self.assertTrue(config.Config.reuse_local_tests)
        self.assertTrue(config.parse_config(dict(config_data())).reuse_local_tests)
        self.assertFalse(config.parse_config(dict(config_data(), reuse_local_tests=False))
                         .reuse_local_tests)
        with self.assertRaises(config.ConfigError):
            config.parse_config(dict(config_data(), reuse_local_tests='no'))

    def test_the_overlay_may_set_it(self):
        self.assertIn('reuse_local_tests', config.OVERLAY_KEYS)


def config_data():
    return devloop_project.data()


if __name__ == '__main__':
    unittest.main()
