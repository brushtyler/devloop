"""The retry of the app of the control plane (ADR 0013, point 3, #953).

- Off by default: without ``[apps.control-plane]`` or without ``[delegations] control_plane``
  the commands of the app are an untrusted author's, ignored.
- With both, its ``/devloop retry <reason>`` runs again the step of an escalation to the
  operator only of a technical class (``supervision.CONTROL_PLANE_CLASSES``) and within the caps
  common to every unblock of the app, recorded in the journal of the turns: 3 per issue or PR,
  10 per project per UTC day, under the rule of the caps of ADR 0013. Outside them, and for
  every other command of the app, devloop answers with the reason and the escalation stays the
  operator's.
"""

import dataclasses
import shutil
import tempfile
import time
import unittest
from pathlib import Path

from devloop import markdown, supervision
from devloop.config import ConfigError, DelegationPolicy, parse_delegations
from devloop.journal import TurnJournal
from devloop.ledger import Ledger
from helpers import devloop_project
from test_devloop import REV, SHA1, raw_review
from test_devloop_control_plane_app import COMMANDS, LOGIN, TABLE, with_app
from test_devloop_supervision import HUMAN, REVIEW, STRICT, SUPER, AUTO, Case, crash

ON = with_app(dataclasses.replace(STRICT, delegations=DelegationPolicy(control_plane=True)))
REASON = 'il modello non ha risposto per un errore 529 del provider, passato'
RETRY = '/devloop retry ' + REASON


def escalation(cls, to='operator'):
    """A dispatcher's escalation of class ``cls`` of the review of PR #100 at SHA1."""
    return markdown.publishable(
        markdown.dispatcher_header() + '\nescalation', 'notice',
        {'event': 'escalation', 'class': cls, 'to': to, 'critical': supervision.critical(cls),
         'step': 'review', 'key': {'step': 'review', 'head': SHA1, 'reviewer': REV},
         'resume': REVIEW})


class UnblockCase(Case):
    def make(self, cfg=ON, *outputs, ledger=True, has_pr=True):
        d = super().make(cfg, *outputs, has_pr=has_pr)
        if ledger:
            d.ledger = Ledger(self.gh)
            self.ws.tree = lambda path: 'e' * 40
        return d

    def escalate(self, d, cls, to='operator'):
        """PR #100 in an escalation of class ``cls``, with its label."""
        self.gh.say(100, 'brushtyler', escalation(cls, to))
        self.gh.labels[100] = {HUMAN if to == 'operator' else SUPER}

    def answer(self):
        """The body of the dispatcher's answer to the latest command, which it spent."""
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['outcome'], decision['by']), ('refused', LOGIN))
        self.assertEqual(self.gh.labels[100], {HUMAN})
        return self.gh.threads[100][-1]['body']

    def unblocks(self, d):
        return d.ledger.journal.unblocks()


class OffByDefaultTests(UnblockCase):
    def test_the_delegation_is_off_by_default(self):
        self.assertFalse(DelegationPolicy().control_plane)
        self.assertFalse(devloop_project.load().delegations.control_plane)

    def test_without_either_key_its_commands_are_ignored(self):
        without_app = dataclasses.replace(ON, apps=STRICT.apps)
        without_delegation = with_app(STRICT)
        for cfg in (STRICT, without_app, without_delegation):
            for text in (*COMMANDS, RETRY):
                with self.subTest(app='control-plane' in cfg.apps,
                                  delegation=cfg.delegations.control_plane, command=text):
                    d = self.make(cfg, crash(), raw_review())
                    self.assertEqual(self.tick(d), [('review', 100)])
                    self.assertEqual(self.gh.labels[100], {HUMAN})
                    self.gh.command(100, text, login=LOGIN)
                    self.assertNotIn(('supervise', 100), self.tick(d))
                    self.assertEqual(self.decisions(100), [])
                    self.assertEqual(self.gh.labels[100], {HUMAN})
                    self.assertEqual(self.unblocks(d), [])

    def test_the_delegation_needs_the_app(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        overlay = devloop_project.OVERLAY.read_text(encoding='utf-8')
        local = state / 'config.local.toml'
        local.write_text(overlay + '\n[delegations]\ncontrol_plane = true\n', encoding='utf-8')
        with self.assertRaisesRegex(ConfigError, r'delegations\.control_plane: needs '
                                                 r'\[apps\.control-plane\]'):
            devloop_project.load_by_role(local)
        local.write_text(overlay + TABLE + '\n[delegations]\ncontrol_plane = true\n',
                         encoding='utf-8')
        self.assertTrue(devloop_project.load_by_role(local).delegations.control_plane)


class RetryTests(UnblockCase):
    def test_its_retry_resumes_a_tool_failure_escalated_to_the_operator(self):
        d = self.make(ON, crash(), raw_review())
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(self.escalations(100)[-1]['class'], 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        (decision,) = self.decisions(100)
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome', 'reason')},
                         {'command': 'retry', 'by': LOGIN, 'outcome': 'applied',
                          'reason': REASON})
        (unblock,) = self.unblocks(d)
        self.assertEqual({k: unblock[k] for k in ('command', 'number', 'comment', 'by')},
                         {'command': 'retry', 'number': 100, 'comment': decision['comment'],
                          'by': LOGIN})
        # The review runs again, as round 1; the command is spent.
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(self.gh.records(100, 'review')[-1]['round'], 1)
        self.assertNotIn(('supervise', 100), self.tick(d))
        self.assertEqual(len(self.unblocks(d)), 1)

    def test_its_retry_applies_again_a_review_whose_application_failed(self):
        # #1082: a 503 of gh while the recorded approval was applied. The retry applies the
        # verdicts already recorded, with no new reviewer turn, and the PR is promoted.
        d = self.make(ON, raw_review())
        self.fail_apply_review(d)
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        (decision,) = self.decisions(100)
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome')},
                         {'command': 'retry', 'by': LOGIN, 'outcome': 'applied'})
        self.assertEqual(len(self.unblocks(d)), 1)
        self.assertEqual(self.tick(d)[:1], [('apply_review', 100)])
        self.assertIn('agent:ready-to-merge', self.gh.labels[100])
        self.assertEqual(len(self.runner.calls), 1)  # no new reviewer turn
        self.assertEqual([r['round'] for r in self.gh.records(100, 'review')], [1])

    def test_every_technical_class_is_retried(self):
        for cls in supervision.CONTROL_PLANE_CLASSES:
            with self.subTest(cls=cls):
                d = self.make(ON)
                self.escalate(d, cls)
                self.gh.command(100, RETRY, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
                self.assertEqual(self.gh.labels[100], {REVIEW})
                self.assertEqual(len(self.unblocks(d)), 1)

    def test_any_other_class_is_refused_with_the_reason(self):
        others = [cls for cls in (*supervision.NON_CRITICAL, *supervision.CRITICAL)
                  if cls not in supervision.CONTROL_PLANE_CLASSES]
        self.assertIn('reviewer_decision', others)
        self.assertIn('supervisor_escalated', others)
        for cls in others:
            with self.subTest(cls=cls):
                d = self.make(ON)
                self.escalate(d, cls)
                self.gh.command(100, RETRY, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                body = self.answer()
                self.assertIn('classe tecnica', body)
                self.assertIn(f'`{cls}`', body)
                self.assertIn('decide l\'operatore', body)
                self.assertEqual(self.runner.calls, [])
                self.assertEqual(self.unblocks(d), [])

    def test_a_failed_readiness_check_is_refused(self):
        # Not an escalation of a technical class: a question of the readiness check.
        d = self.make(ON, has_pr=False)
        self.gh.say(7, 'brushtyler', markdown.publishable(
            markdown.dispatcher_header() + '\nescalation', 'notice',
            {'event': 'escalation', 'class': 'operator_decision', 'to': 'operator',
             'critical': True}))
        self.gh.labels[7] = {HUMAN, 'agent:ready'}
        self.gh.command(7, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('`operator_decision`', self.gh.threads[7][-1]['body'])
        self.assertIn(HUMAN, self.gh.labels[7])

    def test_a_retry_without_the_reason_is_refused(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, '/devloop retry', login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('`/devloop retry <motivo>`', self.answer())
        self.assertEqual(self.unblocks(d), [])

    def test_its_other_commands_are_out_of_the_perimeter(self):
        sha = 'a' * 40
        for text in ('/devloop accept-defaults', '/devloop decide YAML',
                     f'/devloop merge {sha} pronta', '/devloop escalate serve aiuto',
                     '/devloop grant-budget ' + REASON,
                     '/devloop rereview ' + REASON):
            with self.subTest(command=text):
                d = self.make(ON)
                self.escalate(d, 'tool_failure')
                self.gh.command(100, text, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                body = self.answer()
                self.assertIn('fuori dal perimetro dell\'app del piano di controllo', body)
                self.assertIn('push, merge, workflow', body)
                self.assertEqual(self.unblocks(d), [])

    def test_its_push_workflow_and_commit_are_refused_with_the_reason(self):
        # None of them is a command of the escalations: read from the app alone, and refused.
        for name in supervision.CONTROL_PLANE_REFUSED:
            with self.subTest(command=name):
                d = self.make(ON)
                self.escalate(d, 'tool_failure')
                self.gh.command(100, f'/devloop {name} ' + REASON, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                body = self.answer()
                self.assertEqual(self.decisions(100)[-1]['command'], name)
                self.assertIn(f'`/devloop {name}` è fuori dal perimetro', body)
                self.assertEqual(self.unblocks(d), [])
                self.assertEqual(self.runner.calls, [])
                # The refusal spent it.
                self.assertNotIn(('supervise', 100), self.tick(d))
                self.assertEqual(len(self.decisions(100)), 1)

    def test_its_push_on_an_escalation_to_the_supervisor_is_out_of_the_perimeter(self):
        d = self.make(dataclasses.replace(AUTO, apps=ON.apps, delegations=ON.delegations))
        self.escalate(d, 'tool_failure', to='supervisor')
        self.gh.command(100, '/devloop push ' + REASON, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'refused')
        self.assertIn('fuori dal perimetro', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.gh.labels[100], {SUPER})

    def test_anyone_elses_push_is_no_command(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, '/devloop push ' + REASON, login='brushtyler')
        self.tick(d)
        self.assertEqual(self.decisions(100), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})

    def test_red_on_the_base_too_needs_the_link_to_the_run(self):
        for reason in ('rosso anche sulla base', 'Rosso anche sulla base, come ieri',
                       'red on the base too',
                       'rosso anche sulla base: https://github.com/someone/else/actions/runs/7'):
            with self.subTest(reason=reason):
                d = self.make(ON)
                self.escalate(d, 'ci_infrastructure')
                self.gh.command(100, '/devloop retry ' + reason, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                body = self.answer()
                self.assertIn('solo con il link alla run rossa', body)
                self.assertEqual(self.unblocks(d), [])
                self.assertEqual(self.runner.calls, [])

    def test_red_on_the_base_too_with_the_link_applies(self):
        d = self.make(ON)
        self.escalate(d, 'ci_infrastructure')
        link = f'https://github.com/{ON.repo}/actions/runs/123456'
        self.gh.command(100, f'/devloop retry rosso anche sulla base, {link}', login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(len(self.unblocks(d)), 1)

    def test_on_an_escalation_to_the_supervisor_it_is_refused(self):
        d = self.make(dataclasses.replace(AUTO, apps=ON.apps, delegations=ON.delegations))
        self.escalate(d, 'tool_failure', to='supervisor')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual(decision['outcome'], 'refused')
        self.assertIn('affidata al supervisore', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.gh.labels[100], {SUPER})
        self.assertEqual(self.unblocks(d), [])

    def test_a_trusted_users_command_waiting_wins(self):
        d = self.make(ON)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['by'], 'brushtyler')
        self.assertEqual(self.unblocks(d), [])

    def test_without_a_journal_the_caps_are_not_verifiable(self):
        d = self.make(ON, ledger=False)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('non sono verificabili', self.answer())
        self.assertEqual(self.runner.calls, [])


class CapTests(UnblockCase):
    def fill(self, d, number, n, start=9000):
        for i in range(n):
            over, _, _ = d.ledger.journal.unblock('retry', number(i), start + i, LOGIN, 99, 99)
            self.assertIsNone(over)

    def test_the_fourth_unblock_of_a_pr_is_refused(self):
        d = self.make(ON)
        self.fill(d, lambda i: 100, supervision.MAX_UNBLOCKS_PER_PR)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        body = self.answer()
        self.assertIn('`[delegations] max_unblocks_per_pr` = 3', body)
        self.assertIn('solo dell\'operatore', body)
        self.assertEqual(len(self.unblocks(d)), 3)
        self.assertEqual(self.runner.calls, [])

    def test_the_eleventh_unblock_of_a_day_is_refused(self):
        d = self.make(ON)
        self.fill(d, lambda i: 200 + i, supervision.MAX_UNBLOCKS_PER_DAY)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        body = self.answer()
        self.assertIn('tetto giornaliero (`[delegations] max_unblocks_per_day` = 10, 10 oggi)',
                      body)
        self.assertEqual(len(self.unblocks(d)), 10)

    def test_the_unblocks_of_another_day_do_not_count_today(self):
        d = self.make(ON)
        journal = d.ledger.journal
        yesterday = time.time() - 86400
        journal._clock = lambda: yesterday
        self.fill(d, lambda i: 200 + i, supervision.MAX_UNBLOCKS_PER_DAY)
        journal._clock = time.time
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')

    def test_the_overlay_lowers_the_caps(self):
        for policy, text in (
                (DelegationPolicy(control_plane=True, max_unblocks_per_pr=0),
                 'max_unblocks_per_pr` = 0'),
                (DelegationPolicy(control_plane=True, max_unblocks_per_day=0),
                 'max_unblocks_per_day` = 0')):
            with self.subTest(text=text):
                d = self.make(dataclasses.replace(ON, delegations=policy))
                self.escalate(d, 'tool_failure')
                self.gh.command(100, RETRY, login=LOGIN)
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.assertIn(text, self.answer())

    def test_a_raise_holds_until_its_expiry(self):
        now = time.time()
        raised = DelegationPolicy(control_plane=True, max_unblocks_per_day=12,
                                  max_unblocks_per_day_until=now + 3600)
        self.assertEqual(raised.unblocks_caps(now), (3, 12))
        self.assertEqual(raised.unblocks_caps(now + 3600), (3, 10))
        self.assertEqual(raised.raises(now)['max_unblocks_per_day'], (12, 10, now + 3600))
        d = self.make(dataclasses.replace(ON, delegations=raised))
        self.fill(d, lambda i: 200 + i, supervision.MAX_UNBLOCKS_PER_DAY)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
        self.assertEqual(len(self.unblocks(d)), 11)

    def test_a_raise_that_expires_during_the_checks_no_longer_holds(self):
        # The caps are read right before the check and the record of the unblock, not before
        # the checks of the retry that read the remote (ADR 0013, point 1, «Tetti»).
        now = time.time()
        raised = DelegationPolicy(control_plane=True, max_unblocks_per_day=12,
                                  max_unblocks_per_day_until=now + 3600)
        d = self.make(dataclasses.replace(ON, delegations=raised))
        d.clock = lambda: now
        self.fill(d, lambda i: 200 + i, supervision.MAX_UNBLOCKS_PER_DAY)
        self.escalate(d, 'tool_failure')
        self.gh.command(100, RETRY, login=LOGIN)
        current_key = d._current_key

        def expiring(*args, **kwargs):
            d.clock = lambda: now + 7200
            return current_key(*args, **kwargs)

        d._current_key = expiring
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertIn('`[delegations] max_unblocks_per_day` = 10', self.answer())
        self.assertEqual(len(self.unblocks(d)), 10)
        self.assertEqual(self.runner.calls, [])

    def test_the_rule_of_the_caps(self):
        now = time.time()
        in_3_days = time.strftime('%Y-%m-%d', time.gmtime(now + 3 * 86400))
        self.assertEqual(parse_delegations({'max_unblocks_per_pr': 1}, now=now)
                         .max_unblocks_per_pr, 1)
        raised = parse_delegations({'max_unblocks_per_pr': 9,
                                    'max_unblocks_per_pr_until': in_3_days}, now=now)
        self.assertEqual(raised.max_unblocks_per_pr, 9)
        for table, error in (
                ({'max_unblocks_per_pr': 4}, 'has no expiry'),
                ({'max_unblocks_per_day': 11}, 'has no expiry'),
                ({'max_unblocks_per_pr': 10, 'max_unblocks_per_pr_until': in_3_days},
                 'above 3 times the default'),
                ({'max_unblocks_per_day': 31, 'max_unblocks_per_day_until': in_3_days},
                 'above 3 times the default'),
                ({'control_plane': 'yes'}, 'expected true or false')):
            with self.subTest(table=table):
                with self.assertRaisesRegex(ConfigError, error):
                    parse_delegations(table, now=now)


class JournalTests(unittest.TestCase):
    def test_the_caps_are_checked_and_the_unblock_recorded_in_one_step(self):
        journal = TurnJournal()
        self.assertEqual(journal.unblock('retry', 100, 1, LOGIN, 3, 10), (None, 1, 1))
        # The same comment is neither recorded nor counted twice.
        self.assertEqual(journal.unblock('retry', 100, 1, LOGIN, 3, 10), (None, 1, 1))
        self.assertEqual(journal.unblock('retry', 100, 2, LOGIN, 3, 10), (None, 2, 2))
        self.assertEqual(journal.unblock('retry', 100, 3, LOGIN, 3, 10), (None, 3, 3))
        self.assertEqual(journal.unblock('retry', 100, 4, LOGIN, 3, 10), ('pr', 3, 3))
        for n in range(7):
            self.assertIsNone(journal.unblock('retry', 200 + n, 10 + n, LOGIN, 3, 10)[0])
        self.assertEqual(journal.unblock('retry', 300, 99, LOGIN, 3, 10), ('day', 0, 10))
        self.assertEqual(len(journal.unblocks()), 10)
        self.assertEqual(len(journal.unblocks(number=100)), 3)

    def test_the_unblocks_persist_across_a_restart(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state)
        journal = TurnJournal(state)
        for comment in (1, 2, 3):
            self.assertIsNone(journal.unblock('retry', 100, comment, LOGIN, 3, 10)[0])
        again = TurnJournal(state)
        self.assertEqual(again.unblock('retry', 100, 4, LOGIN, 3, 10), ('pr', 3, 3))
        self.assertEqual(len(again.unblocks(number=100)), 3)


if __name__ == '__main__':
    unittest.main()
