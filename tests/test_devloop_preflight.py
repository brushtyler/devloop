"""devloop: readiness check before implement (#114, part 1)."""

import dataclasses
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from devloop import agents, config, dispatch_preflight, markdown, schema
from devloop.dispatcher import FALLBACK_NOTE, Dispatcher, preflight_hash
from devloop.planning import Snapshot, plan
from devloop.workspace import Workspace
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, IMPL, REV, FakeRunner, FakeWS, implemented, pr
from test_devloop_fallback import NEON, HYDROGEN, FakeCLI
from test_devloop_fallback_memory import FIXTURE, FIXTURE_STDERR

# The checker is any agent other than the implementer; the distributed config leaves it off.
PCFG = dataclasses.replace(CFG, preflight=REV)
NEEDS_OPERATOR, READY = 'agent:needs-operator', 'agent:ready'


def gap(kind='operator_decision', default='', repository=False, prerequisite='', blocked_by=0):
    """A gap of a readiness check; ``prerequisite`` and ``blocked_by`` (#672) name a missing
    prerequisite, in words and by the number of its issue."""
    return {'kind': kind, 'description': 'Quale formato usare?', 'code_refs': ['devloop/x.py:3'],
            'proposed_default': default, 'repository_dependent': repository,
            'prerequisite': prerequisite, 'blocked_by': blocked_by}


def checked(ready=True, gaps=(), split='', trust='none', reason='', references=(),
            grade='normal', grade_reason='', security=False,
            merge_reserved=False, merge_reserved_reason=''):
    """The structured output of a readiness check, with its declaration on the trust policy
    (#472), its references for the implementer (#1068), its work grade and security
    indicator (ADR 0010, Q10-5, #1103) and its explicit operator merge reservation (#1112)."""
    return {'ready': ready, 'gaps': list(gaps), 'split': split, 'trust_policy': trust,
            'trust_policy_reason': reason, 'references': list(references),
            'grade': grade, 'grade_reason': grade_reason, 'security': security,
            'merge_reserved': merge_reserved, 'merge_reserved_reason': merge_reserved_reason}


class IssueGH(FakeGH):
    """Issue #7, labelled agent:ready by a trusted user, with an ordered comment thread. Without
    GitHub Apps every actor, the dispatcher included, writes with the operator's login."""

    def __init__(self, labels=(READY,)):
        super().__init__()
        self.labels[7] = set(labels)
        self.thread = []
        # Logins of the `labeled` events of agent:needs-operator. Not `label_events`: that name is a
        # method of the Tracker port, and an attribute would hide it.
        self.needs_operator_labelers = []

    def say(self, body, who='brushtyler'):
        self.thread.append({'author': {'login': who}, 'body': body})

    def comment(self, number, body):
        super().comment(number, body)
        if number == 7:
            self.say(body)

    def edit_labels(self, number, add=(), remove=()):
        if NEEDS_OPERATOR in add and NEEDS_OPERATOR not in self.labels.get(number, set()):
            self.needs_operator_labelers.append('brushtyler')
        super().edit_labels(number, add=add, remove=remove)

    def issue(self, number):
        return dict(super().issue(number),
                    labels=[{'name': n} for n in sorted(self.labels.get(number, ()))])

    def issue_comments(self, number):
        return [dict(c) for c in self.thread] if number == 7 else []

    def labelers(self, number, label):
        return list(self.needs_operator_labelers) if label == NEEDS_OPERATOR else super().labelers(number, label)

    def labeled_events(self, number):
        return [{'label': READY, 'by': 'brushtyler', 'at': '2026-11-13T10:00:00Z'}]

    def issues_with_label(self, label):
        if label in self.labels.get(7, ()):
            return [{'number': 7, 'title': 'Issue 7',
                     'labels': [{'name': n} for n in sorted(self.labels[7])]}]
        return []


class PreflightTests(unittest.TestCase):
    def make(self, *outputs, cfg=PCFG, labels=(READY,)):
        self.gh, self.ws = IssueGH(labels), FakeWS()
        self.runner = FakeRunner(*outputs)
        self.logs = []
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append)

    def planned(self, d, cfg=PCFG):
        return [(a.kind, a.number) for a in plan(d.snapshot(), cfg)]

    def test_a_refused_preflight_copy_is_kept(self):
        d = self.make(agents.WorktreeConfigRefused('cannot move .agents'))
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        self.assertNotIn('issue-7-preflight', self.ws.removed)
        self.assertTrue(any('preflight copy issue-7-preflight is kept' in m for m in self.logs))
        self.assertIn(NEEDS_OPERATOR, self.gh.labels[7])

    def records(self):
        return [r for c in self.gh.thread if (r := markdown.read_marker(c['body'], 'preflight'))]

    def blocked(self, d, *gaps):
        """Issue #7 after a failed check: blocked by the check."""
        self.runner.outputs.append(checked(False, gaps or [gap()]))
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})

    # Not ready ---------------------------------------------------------------------

    def test_not_ready_blocks_with_the_gaps_and_the_implementer_never_starts(self):
        d = self.make(checked(False, [gap(), gap('default_available', 'JSON')], 'Dividere in due.'))
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        # The checker reads a checkout of the base branch, in review (read-only) mode.
        self.assertEqual(self.runner.calls[0][:3], (REV, 'review', 'preflight'))
        self.assertEqual(str(self.runner.workdirs[0]), '/wt/issue-7-preflight')
        self.assertIn('issue-7-preflight', self.ws.removed)
        self.assertIn('Do the thing.', self.runner.calls[0][3])
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
        body = self.gh.thread[-1]['body']
        for text in ('issue non pronta', 'Quale formato usare?', '*Default proposto:* JSON',
                     '`devloop/x.py:3`', 'Dividere in due.', '/devloop recheck'):
            self.assertIn(text, body)
        record = self.records()[-1]
        self.assertEqual((record['ready'], record['blocked'], record['labeled']), (False, True, 0))
        # Nothing changes: the block stays and nothing runs, tick after tick.
        self.assertEqual(d.tick(), [])
        self.assertEqual(self.planned(d), [])
        self.assertEqual([c[0] for c in self.runner.calls], [REV])

    def test_a_default_available_gap_or_a_split_blocks_even_if_the_agent_says_ready(self):
        for output in (checked(True, [gap('default_available', 'JSON')]),
                       checked(True, split='Prima la parte A.')):
            with self.subTest(output=output):
                d = self.make(output)
                d.tick()
                self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
                self.assertFalse(self.records()[-1]['ready'])

    def test_a_cached_failure_blocks_again_without_a_new_check(self):
        d = self.make()
        self.blocked(d)
        # The operator removes agent:needs-operator without changing the issue.
        self.gh.labels[7].discard(NEEDS_OPERATOR)
        self.assertEqual(self.planned(d), [('preflight_block', 7)])
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
        self.assertEqual(len(self.runner.calls), 1)
        self.assertIn('riusato', self.gh.thread[-1]['body'])
        # The new block is the check's own again: a positive recheck removes it.
        self.gh.say('/devloop recheck')
        self.assertEqual(self.planned(d), [('preflight', 7)])

    def test_a_positive_check_reused_has_the_gap_of_a_criteria_section_without_criteria(self):
        # #878: a positive check recorded before the gap existed, for the same text, does not
        # start the implementer: it reads as failed, and the issue is blocked with the gap.
        d = self.make(checked(True))
        history = self.gh.issue_history
        self.gh.issue_history = lambda n: dict(
            history(n), body='Fare la cosa.\n\n## Criteri di accettazione\n\nLa cosa è fatta.\n')
        with mock.patch.object(dispatch_preflight, 'criteria_gate', lambda outcome, *a, **k: outcome):
            d.tick()
            self.assertTrue(self.records()[-1]['ready'])
            self.assertEqual(self.planned(d), [('implement', 7)])
        self.assertEqual(self.planned(d), [('preflight_block', 7)])
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
        self.assertEqual(len(self.runner.calls), 1)
        record = self.records()[-1]
        self.assertFalse(record['ready'])
        self.assertEqual([(g['kind'], g['description']) for g in record['gaps']],
                         [('default_available',
                           dispatch_preflight.GAP_TEXTS.texts(PCFG.language)('criteria_gap'))])
        self.assertIn('riusato', self.gh.thread[-1]['body'])

    # Ready and cache -----------------------------------------------------------------

    def test_ready_starts_the_implementation_on_the_next_tick(self):
        d = self.make(checked(True), implemented())
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertIn('Controllo di prontezza superato', self.gh.thread[-1]['body'])
        self.assertEqual([a.kind for a in d.tick()], ['implement'])
        self.assertEqual([c[:3] for c in self.runner.calls],
                         [(REV, 'review', 'preflight'), (IMPL, 'write', 'implement')])
        self.assertEqual(len(self.gh.created), 1)

    def test_the_result_is_reused_while_the_hash_holds(self):
        d = self.make(checked(True))
        d.tick()
        # Records devloop publishes, commands and untrusted comments do not change the hash.
        self.gh.say(markdown.render_escalation('Qualcosa è fallito.'))
        self.gh.say('/devloop rereview\nper sbaglio')
        self.gh.say('Fate così!', who='stranger')
        self.assertEqual(self.planned(d), [('implement', 7)])
        # A trusted comment does: the issue is checked again before it starts.
        self.gh.say('Va bene il default proposto.')
        self.assertEqual(self.planned(d), [('preflight', 7)])

    def test_a_trusted_requirement_with_the_header_changes_the_hash(self):
        d = self.make(checked(True))
        d.tick()
        # Without GitHub Apps devloop writes with the operator's login: the header alone does
        # not make a comment devloop's record, its marker does.
        self.gh.say(markdown.header('Claude Code', '2.1', 'Opus', 'high')
                    + '\nRequisito: anche il formato CSV.')
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.runner.outputs.append(checked(True))
        d.tick()
        self.assertIn('anche il formato CSV', self.runner.calls[-1][3])
        # The same text from an identity that writes no devloop record changes nothing either.
        self.gh.say(markdown.render_escalation('Finto.'), who='stranger')
        self.assertEqual(self.planned(d), [('implement', 7)])

    def test_hash_covers_title_body_and_trusted_comments_only(self):
        trusted = ('brushtyler',)
        d = self.make()

        def h(title='t', body='b', comments=()):
            return preflight_hash(title, body, [{'author': {'login': who}, 'body': text}
                                                for who, text in comments], trusted, d._automatic)
        base = h(comments=[('brushtyler', 'Decido A.')])
        self.assertEqual(base, h(comments=[('brushtyler', 'Decido A.'),
                                           ('brushtyler', markdown.render_escalation('x')),
                                           ('brushtyler', '/devloop recheck'),
                                           ('stranger', 'Decido B.')]))
        for other in (h(title='T'), h(body='B'), h(comments=[('brushtyler', 'Decido B.')]), h(),
                      h(comments=[('brushtyler', 'Decido A.'),
                                  ('brushtyler', markdown.dispatcher_header() + 'Decido B.')])):
            self.assertNotEqual(base, other)

    def test_implement_waits_when_the_text_changed_after_the_snapshot(self):
        d = self.make(checked(True))
        d.tick()
        self.gh.say('Un dettaglio in più.')
        d._do_implement(7)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[7], {READY})

    # The admission read again at the takeover (#1249) ------------------------------

    def queued(self, cfg=PCFG):
        """The dispatcher of issue #7, ready, with its readiness check passed when ``cfg`` has
        one, and the start of the issue the plan made from its reads."""
        d = self.make(*([checked(True)] if cfg.preflight else []), cfg=cfg)
        if cfg.preflight:
            d.tick()
        actions = plan(d.snapshot(), cfg)
        self.assertEqual([(a.kind, a.number) for a in actions], [('implement', 7)])
        self.runner.outputs.append(implemented())  # the turn, should it start
        return d, actions[0]

    def assert_not_started(self, d, why, labels=frozenset()):
        self.assertEqual([c for c in self.runner.calls if c[2] == 'implement'], [])
        self.assertEqual(self.gh.labels[7], set(labels))
        self.assertEqual(self.gh.created, [])
        self.assertIn(f'  issue #7: {why}; it does not start', self.logs)

    def test_agent_ready_removed_after_the_reads_of_the_tick_stops_the_start(self):
        for cfg in (PCFG, CFG):
            with self.subTest(preflight=bool(cfg.preflight)):
                d, action = self.queued(cfg)
                # The supervisor removes agent:ready after the tick read it, before the start.
                self.gh.labels[7].discard(READY)
                self.assertIsNone(d._run_action(action, {}))
                self.assert_not_started(d, f'{READY} was removed after the tick read it')
                self.assertEqual(self.planned(d, cfg), [])

    def test_agent_ready_still_there_starts_as_today(self):
        for cfg in (PCFG, CFG):
            with self.subTest(preflight=bool(cfg.preflight)):
                d, action = self.queued(cfg)
                self.assertIsNone(d._run_action(action, {}))
                self.assertEqual(self.runner.calls[-1][2], 'implement')
                self.assertEqual(len(self.gh.created), 1)
                self.assertNotIn(READY, self.gh.labels[7])
                self.assertFalse(any('it does not start' in m for m in self.logs))

    def test_a_text_changed_during_the_start_stops_it(self):
        d, action = self.queued()
        settle = d._settle_choice

        def changed(number):
            # A trusted requirement written after the readiness check was read again.
            self.gh.say('Requisito: anche il formato CSV.')
            return settle(number)
        d._settle_choice = changed
        self.assertIsNone(d._run_action(action, {}))
        self.assert_not_started(d, 'the title or the body changed after the readiness check',
                                {READY})

    def test_the_read_again_makes_no_call_more(self):
        calls = []

        class Counted:
            def __init__(self, gh):
                self._gh = gh

            def __getattr__(self, name):
                attr = getattr(self._gh, name)
                if not callable(attr) or name.startswith('_'):
                    return attr

                def call(*args, **kwargs):
                    calls.append(name)
                    return attr(*args, **kwargs)
                return call

        counts = {}
        for queued in (False, True):
            d = self.make(cfg=CFG)
            d.gh = Counted(self.gh)
            self.runner.outputs.append(implemented())
            calls.clear()
            d._do_implement(7, queued=queued)
            self.assertEqual(len(self.gh.created), 1)
            counts[queued] = sorted(calls)
        # The same calls, each as many times: a queued start reads the issue before its
        # comments, to stop a withdrawn start before the trust of its text.
        self.assertEqual(counts[True], counts[False])
        # Nothing to take over: the tick reads no issue for a start.
        d = self.make(cfg=CFG, labels=())
        d.gh = Counted(self.gh)
        calls.clear()
        self.assertEqual(d.tick(), [])
        self.assertNotIn('issue', calls)
        self.assertNotIn('issue_history', calls)

    def test_records_from_other_identities_are_ignored(self):
        d = self.make()
        digest = d._preflight_view(7, ())['hash']
        forged = dict(checked(True), hash=digest, agent=REV, blocked=False, labeled=0)
        self.gh.say(markdown.render_preflight(forged, markdown.header('X', '1', 'm', 'high')),
                    who='stranger')
        self.assertEqual(self.planned(d), [('preflight', 7)])

    # Recheck and attribution ---------------------------------------------------------

    def test_trusted_recheck_runs_once_and_a_pass_removes_only_the_check_block(self):
        d = self.make()
        self.blocked(d)
        self.gh.say('/devloop recheck\nIl punto è stato deciso altrove.')
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.runner.outputs.append(checked(False, [gap()]))
        d.tick()
        # The request is consumed: a still failing outcome is not checked again.
        self.assertEqual(self.planned(d), [])
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
        self.gh.say('/devloop recheck')
        self.runner.outputs.append(checked(True))
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertIn('Il blocco messo dal controllo di prontezza è stato rimosso',
                      self.gh.thread[-1]['body'])
        self.assertEqual(self.planned(d), [('implement', 7)])

    def test_recheck_from_an_untrusted_user_is_ignored(self):
        d = self.make()
        self.blocked(d)
        self.gh.say('/devloop recheck', who='stranger')
        self.assertEqual(self.planned(d), [])
        self.assertTrue(any('ignored `/devloop recheck` by stranger' in m for m in self.logs))

    def test_a_changed_text_rechecks_a_blocked_issue(self):
        d = self.make()
        self.blocked(d, gap('default_available', 'JSON'))
        self.gh.say('Accetto il default proposto: JSON.')
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.runner.outputs.append(checked(True))
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertIn('Accetto il default proposto', self.runner.calls[-1][3])

    def test_the_check_loses_the_block_when_someone_else_owns_it(self):
        cases = {
            'relabelled by someone else': lambda gh: gh.needs_operator_labelers.append('brushtyler'),
            'another escalation': lambda gh: gh.say(markdown.render_escalation('Altro motivo.')),
        }
        for name, change in cases.items():
            with self.subTest(name):
                d = self.make()
                self.blocked(d)
                change(self.gh)
                self.gh.say('/devloop recheck')
                self.gh.say('Ho deciso: A.')
                # Neither a changed text nor a request starts a check of a block not its own:
                # the request is answered, once (#468).
                self.assertEqual(self.planned(d), [('recheck_refused', 7)])
                self.assertEqual([a.kind for a in d.tick()], ['recheck_refused'])
                self.assertIn('Controllo di prontezza non ripetuto', self.gh.thread[-1]['body'])
                self.assertEqual(self.planned(d), [])
                self.assertEqual(len(self.runner.calls), 1)
                self.runner.outputs.append(checked(True))
                d._do_preflight(7)
                self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
                self.assertIn('resta', self.gh.thread[-1]['body'])

    def test_an_untrusted_comment_with_the_header_keeps_the_block_the_checks(self):
        d = self.make()
        self.blocked(d)
        self.gh.say(markdown.render_escalation('Finta escalation.'), who='stranger')
        self.gh.say(markdown.dispatcher_header() + '\nAltro.', who='stranger')
        self.gh.say('Ho deciso: A.')
        self.gh.say('/devloop recheck')
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.runner.outputs.append(checked(True))
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY})
        self.assertIn('Il blocco messo dal controllo di prontezza è stato rimosso',
                      self.gh.thread[-1]['body'])

    def test_a_label_already_present_is_never_the_checks(self):
        d = self.make(checked(False, [gap()]), checked(True), labels=(READY, NEEDS_OPERATOR))
        self.gh.needs_operator_labelers.append('brushtyler')
        d._do_preflight(7)
        record = self.records()[-1]
        self.assertFalse(record['blocked'])
        self.assertEqual(self.gh.needs_operator_labelers, ['brushtyler'])
        self.gh.say('/devloop recheck')
        self.assertEqual(self.planned(d), [('recheck_refused', 7)])
        d._do_preflight(7)
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})

    # Capacity and failures -----------------------------------------------------------

    def test_each_check_takes_an_action_slot(self):
        cfg = dataclasses.replace(PCFG, max_open_prs=10, max_actions_per_tick=2)
        views = {'hash': 'h', 'record': None, 'recheck': False, 'owned': False}
        issues = [{'number': n, 'title': 't', 'labels': {READY}, 'labeler': 'brushtyler',
                   'admitted': True,
                   'preflight': dict(views)} for n in (1, 2, 3)]
        actions = [(a.kind, a.number) for a in plan(Snapshot([], issues, []), cfg)]
        self.assertEqual(actions, [('preflight', 1), ('preflight', 2)])
        # Shared with reviews and the other agent actions.
        snap = Snapshot([pr(number=100, issue=50)], issues, [])
        self.assertEqual([(a.kind, a.number) for a in plan(snap, cfg)],
                         [('review', 100), ('preflight', 1)])
        # And bounded by the free PR slots, like implementations.
        cfg = dataclasses.replace(cfg, max_open_prs=1)
        self.assertEqual([(a.kind, a.number) for a in plan(Snapshot([], issues, []), cfg)],
                         [('preflight', 1)])

    def test_a_timeout_goes_to_needs_operator_without_the_implementer(self):
        d = self.make(agents.AgentError(f'{REV} timed out after 3600s'))
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        self.assertIn(NEEDS_OPERATOR, self.gh.labels[7])
        self.assertIn('timed out', self.gh.thread[-1]['body'])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.created, [])

    # Configuration, schema and records -----------------------------------------------

    def test_without_preflight_issues_start_as_before(self):
        self.assertEqual(CFG.preflight, '')
        text = config.DEFAULT_CONFIG.read_text()
        self.assertIn('\n# preflight = "', text)
        d = self.make(implemented(), cfg=CFG)
        self.assertEqual([a.kind for a in d.tick()], ['implement'])
        self.assertEqual([c[2] for c in self.runner.calls], ['implement'])
        self.assertEqual(self.gh.thread, [])

    def test_config_validation(self):
        data = devloop_project.data()
        self.assertEqual(config.parse_config(dict(data, preflight=REV)).preflight, REV)
        for value in (IMPL, 'nobody', 1, ''):
            with self.subTest(value=value), self.assertRaises(config.ConfigError):
                config.parse_config(dict(data, preflight=value))

    def test_schema_and_boolean_validation(self):
        s = schema.load_schema('preflight')
        schema.validate(checked(False, [gap()]), s)
        self.assertIs(schema.validate(True, {'type': 'boolean'}), True)
        bad = [checked(1), checked('true'), dict(checked(), split=None),
               {'ready': True, 'gaps': []}, checked(False, [dict(gap(), kind='other')]),
               checked(False, [dict(gap(), code_refs='x.py')]),
               checked(False, [{k: v for k, v in gap().items() if k != 'proposed_default'}]),
               checked(False, [{k: v for k, v in gap().items()
                                if k != 'repository_dependent'}]),
               checked(False, [dict(gap(), repository_dependent='yes')]),
               # #672: the missing prerequisite, in words and by number, is required.
               checked(False, [{k: v for k, v in gap().items() if k != 'prerequisite'}]),
               checked(False, [{k: v for k, v in gap().items() if k != 'blocked_by'}]),
               checked(False, [dict(gap(), blocked_by='#12')]),
               checked(False, [dict(gap(), blocked_by=True)]),
               # #472: the declaration on the trust policy is required, from a closed list.
               checked(trust='maybe'), checked(trust=''), checked(reason=None),
               {k: v for k, v in checked().items() if k != 'trust_policy'},
               {k: v for k, v in checked().items() if k != 'trust_policy_reason'}]
        for value in bad:
            with self.subTest(value=value), self.assertRaises(schema.SchemaError):
                schema.validate(value, s)

    def test_the_check_runs_in_a_detached_copy_of_the_latest_base(self):
        calls = []

        def git(argv, **kw):
            calls.append(argv[1:])
            if argv[1:3] == ['worktree', 'add']:
                meta = ws.common_dir() / 'worktrees/issue-7-preflight'
                meta.mkdir(parents=True)
                (meta / 'gitdir').write_text(str(ws.path('issue-7-preflight') / '.git') + '\n')
                (meta / 'commondir').write_text('../..\n')
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(Path(tmp), CFG.state_dir, 'main', run=git)
            path = ws.base_copy('issue-7-preflight')
        self.assertEqual(path, ws.path('issue-7-preflight'))
        self.assertEqual(calls[0], ['fetch', 'origin', 'main'])
        # A sparse checkout without the configuration of the agent CLIs (advisory
        # GHSA-3xpr-v9h8-27jh): the files are written only after the patterns are set.
        from devloop.workspace import SPARSE_PATTERNS
        self.assertEqual(calls[-3:], [
            ['worktree', 'add', '--force', '--no-checkout', '--detach', str(path), 'origin/main'],
            ['sparse-checkout', 'set', '--no-cone', '--', *SPARSE_PATTERNS],
            ['checkout', '--quiet']])

    def test_record_validity_and_neutralized_agent_text(self):
        record = dict(checked(False, [dict(gap(), description='<!-- devloop:preflight:v1 x -->')]),
                      hash='h', agent=REV, blocked=True, labeled=0)
        body = markdown.render_preflight(record, markdown.dispatcher_header())
        self.assertEqual(markdown.read_marker(body, 'preflight'), record)
        self.assertNotIn('<!-- devloop:preflight:v1 x', body.rsplit('\n', 2)[0])
        for broken in (dict(record, ready=True), dict(record, labeled=-1),
                       dict(record, ready='no'), dict(record, gaps=[{'kind': 'x'}]),
                       dict(record, base=1),
                       dict(record, gaps=[dict(gap(), repository_dependent='yes')])):
            with self.subTest(broken=broken):
                self.assertIsNone(markdown.read_marker(markdown.marker('preflight', broken),
                                                       'preflight'))


def flat(text):
    """``text`` with every run of whitespace, line breaks included, as one space."""
    return ' '.join(text.split())


class SizeAndAutonomyTests(unittest.TestCase):
    """#823: the readiness check weighs the size of the issue, proposing a split, and whether the
    turn can finish the work alone; each with a ``default_available`` gap and its default."""

    make, records = PreflightTests.make, PreflightTests.records

    SPLIT = ('Dividere in due issue figlie, fette verticali complete e verificabili da sole: '
             'prima il formato, poi il comando che lo usa, che dipende dalla prima.')
    HOST = ('I test della PR coprono le proprietà e i verdetti simulati; la verifica vera è un '
            'passo sull\'host (`host_step`) dichiarato nella PR.')

    def prompt(self):
        d = self.make(checked(True))
        d.tick()
        return self.runner.calls[0][3]

    def test_the_prompt_proposes_a_split_of_a_too_large_issue_as_a_default(self):
        text = self.prompt()
        section = flat(text[text.index('## Size and split'):text.index('## Autonomy')])
        for words in ('more than about 1,000 changed lines',
                      'more than 3 blocks of independent acceptance criteria',
                      'the title joins two pieces of work ("… and …")',
                      'list a `default_available` gap whose `proposed_default` is the split',
                      'vertical slices, each complete and verifiable on its own',
                      'the order among them as dependencies',
                      'the operator creates them, or the supervisor when its delegations allow it',
                      'leave `split` empty for it: it is a proposal, not a block',
                      'decides, with a reason, to keep the issue whole'):
            self.assertIn(words, section)
        # Before the trust policy and the final answer, which keep `split` as it was.
        self.assertLess(text.index('## Autonomy'), text.index('## Trust policy'))
        self.assertIn('- `split`: when the issue is too large for one run', text)

    def test_the_prompt_checks_the_autonomy_with_the_host_or_operator_step_default(self):
        text = self.prompt()
        section = flat(text[text.index('## Autonomy'):text.index('## Trust policy')])
        for words in ('without questions and without people',
                      'the decisions it needs are taken',
                      '(`write_args` or `write_commands`), with no root and nothing done on the '
                      'host',
                      'verified with the tests of the repository',
                      'do not certify the allowlists in force',
                      'the examples in the repository may differ from them',
                      'verified only on the host or by a person',
                      'list a `default_available` gap',
                      'the simulated verdicts', '(`host_step`)', '(`operator_step`)'):
            self.assertIn(words, section)
        # #1064: the real verification is a step on the host after the merge, not a step of the
        # operator that holds the merge.
        self.assertIn('the real verification is a step on the host after the merge (`host_step`) '
                      'that the pull request declares, not a step of the operator '
                      '(`operator_step`)', section)
        self.assertNotIn('or a step of the operator', section)

    def test_a_too_large_issue_waits_on_a_default_not_on_the_operator(self):
        # The split proposed as the default of a gap, with `split` empty: the issue is blocked,
        # but the class is the defaults', which a supervisor may accept in `auto` mode.
        self.check_default(self.SPLIT)

    def test_an_issue_verified_on_the_host_waits_on_a_default_not_on_the_operator(self):
        self.check_default(self.HOST)

    def check_default(self, default):
        from devloop.supervision import PREFLIGHT_DEFAULT, preflight_class
        d = self.make(checked(False, [gap('default_available', default)]))
        d.tick()
        self.assertEqual(self.gh.labels[7], {READY, NEEDS_OPERATOR})
        record = self.records()[-1]
        self.assertEqual((record['ready'], record['split']), (False, ''))
        self.assertEqual(preflight_class(record), PREFLIGHT_DEFAULT)
        self.assertIn(f'*Default proposto:* {default}', self.gh.thread[-1]['body'])
        # The same proposal in `split` stays the operator's decision, as before #823.
        self.assertEqual(preflight_class(dict(record, split=self.SPLIT)), 'operator_decision')


class PreflightFallbackTests(unittest.TestCase):
    """The readiness check runs on the checker's chain of models (#148): with ``preflight =
    "agy"`` and Neon out of quota (the real fixture of agy 1.5.9), Hydrogen runs the check."""

    def tick(self, cli, *, cross_group=True):
        agy = CFG.agent('agy')
        if cross_group:
            # Hydrogen in another quota group so quota exhaustion on Neon falls back to it.
            agy = dataclasses.replace(agy, fallback_models=(
                dataclasses.replace(agy.fallback_models[0], quota_group='agy-other'),))
        cfg = dataclasses.replace(CFG, preflight='agy', agents=dict(CFG.agents, agy=agy))
        self.assertNotEqual(cfg.implementer, 'agy')
        self.gh, self.ws, self.logs = IssueGH(), FakeWS(), []
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(cfg, self.gh, self.ws, agents.AgentRunner(tmp, 10, run=cli),
                           log=self.logs.append)
            self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        return '\n'.join(self.logs)

    def test_an_unavailable_primary_runs_the_check_on_the_fallback(self):
        passed = json.dumps({'status': 'SUCCESS', 'structured_output': checked(True)})
        cli = FakeCLI(gemini_4_neon_high=FIXTURE, gemini_4_hydrogen_high=(0, passed, ''))
        log = self.tick(cli)
        self.assertEqual(cli.models(), [NEON, HYDROGEN])
        # The same prompt, then the note fit for a readiness check: no pull request there.
        first, again = cli.calls[0][1], cli.calls[1][1]
        self.assertNotIn('Previous attempt on another model', first)
        self.assertIn(FALLBACK_NOTE['preflight'].strip(), again)
        self.assertIn('readiness check', FALLBACK_NOTE['preflight'])
        self.assertNotIn('pull request', FALLBACK_NOTE['preflight'])
        self.assertIn('Do the thing.', again)
        line = FIXTURE_STDERR.splitlines()[1]
        self.assertIn(f'agy: model {NEON} unavailable: `RESOURCE_EXHAUSTED` in "{line[:200]}…"',
                      log)
        self.assertIn(f'agy ran on fallback model {HYDROGEN}', log)
        self.assertIn('issue-7-preflight', self.ws.removed)
        # The outcome is published as usual, by the configured checker, on the model that ran.
        self.assertEqual(self.gh.labels[7], {READY})
        body = self.gh.thread[-1]['body']
        self.assertIn('Controllo di prontezza superato', body)
        self.assertIn('> **Model:** Gemini 4 Hydrogen\n', body)
        record = markdown.read_marker(body, 'preflight')
        self.assertEqual((record['agent'], record['ready']), ('agy', True))

    def test_every_model_unavailable_goes_to_the_operator_listing_them(self):
        cli = FakeCLI(gemini_4_neon_high=FIXTURE,
                      gemini_4_hydrogen_high=(1, '', 'HTTP 429: rate limit, giving up'))
        self.tick(cli)
        self.assertEqual(cli.models(), [NEON, HYDROGEN])
        self.assertIn(NEEDS_OPERATOR, self.gh.labels[7])
        body = self.gh.thread[-1]['body']
        self.assertIn('no model of `agy` was available', body)
        self.assertIn(f'- `{NEON}`: agy exited with 3 (`RESOURCE_EXHAUSTED`', body)
        self.assertIn(f'- `{HYDROGEN}`: agy exited with 1', body)
        self.assertEqual(self.records_of_checks(), [])
        self.assertEqual(self.gh.created, [])

    def records_of_checks(self):
        return [r for c in self.gh.thread if (r := markdown.read_marker(c['body'], 'preflight'))]


if __name__ == '__main__':
    unittest.main()
