"""devloop: the supervisor authorizes the issues it opens (#943, ADR 0013, point 1).

The supervisor's ``agent:ready`` on an issue it opened is its own authorization:

- it admits the issue only with a readiness check and with its reason in a comment written
  after the latest change of the title or of the body; without it the label is ignored and
  logged;
- an issue that the readiness check declares touching the trust policy or the powers of a role
  (``trust_policy`` other than ``none``) stays the operator's: it goes to
  ``agent:needs-operator`` (``supervisor_gap``), and only the operator admits it;
- at the start of the implementation the journal counts it, once per issue and text, within
  the daily cap (10 per UTC day, the rule of the caps of ADR 0013): the eleventh is refused with
  its reason, a comment of the dispatcher, and its label removed (``agent:working`` too, on a
  restart after the wait for the base branch); the next UTC day the count starts again;
- the steps of the runbook for changing the text of a queued issue (#1242) readmit it, while a
  change with ``agent:ready`` left on stays blocked, a comment after it notwithstanding.

The coordinator's ``/devloop authorize`` (#607) left with the coordinator role (ADR 0013, step 5,
#962, ``test_devloop_coordinator_removed``). ``TextGH`` and ``Case`` are shared with the tests
of the operator's ``/devloop approve`` (#644) and of the prompt of the readiness check (#883).
"""

import dataclasses
import unittest
from datetime import datetime, timezone
from pathlib import Path

import test_devloop_preflight_recheck as recheck_tests
from devloop import authorization, config, supervision
from devloop.config import ConfigError, parse_delegations
from devloop.dispatch_base import BaseBroken
from devloop.dispatch_preflight import GAP_TEXTS
from devloop.dispatcher import Dispatcher
from devloop.journal import AUTHORIZATION
from devloop.ledger import Ledger
from devloop.planning import plan, preflight_state
from test_devloop import implemented
from test_devloop_coordinator import header
from test_devloop_preflight import checked, gap
from test_devloop_supervision import HUMAN, READY, SUPER, SUPERVISOR_LOGIN, Identities

CFG = recheck_tests.CFG  # a supervisor with its app, a readiness check, no coordinator
ROOT = Path(__file__).resolve().parents[1]
WORKING = 'agent:working'
REASON = header() + '\nRientra nel primo tema della direzione (#864): sblocca le review.'
SUPERVISOR_GAP = GAP_TEXTS.texts(CFG.language)('supervisor_gap')
DAY = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp()


class TextGH(recheck_tests.ClockGH):
    """Issue #7, opened by the supervisor, with no label, whose title and body may change
    (``edit``, ``rename``)."""

    def __init__(self):
        super().__init__()
        self.author = SUPERVISOR_LOGIN
        self.title, self.body = 'Issue 7', 'Do the thing.'
        self.labels[7] = set()
        self.ready_events = []

    def issue_history(self, number):
        return dict(super().issue_history(number), title=self.title, body=self.body)

    def edit(self, body, login='brushtyler'):
        """``login`` changes the body: even a trusted user's edit voids an authorization."""
        self.body = body
        self.edits = (self.now(), login)

    def rename(self, title, login='brushtyler'):
        """``login`` changes the title."""
        self.title = title
        self.renames = [*self.renames, (login, self.now())]

    def ready(self, login=SUPERVISOR_LOGIN):
        """``login`` adds agent:ready."""
        self.labels[7].add(READY)
        self.ready_events.append((login, self.now()))


class Case(unittest.TestCase):
    GH = TextGH

    def make(self, cfg=CFG):
        self.cfg = cfg
        self.gh, self.ws = self.GH(), recheck_tests.CountingWS()
        self.runner, self.logs = recheck_tests.StepRunner(), []
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          identities=Identities(self.gh))

    def planned(self, d):
        return [(a.kind, a.number) for a in plan(d.snapshot(), self.cfg)]

    def ticked(self, d):
        return [(a.kind, a.number) for a in d.tick()]

    def reason(self, text=REASON):
        """The supervisor's reason for queuing issue 7, in a comment."""
        self.gh.say(7, SUPERVISOR_LOGIN, text)

    def check(self, d, trust='none'):
        self.runner.outputs.append(checked(True, trust=trust,
                                           reason='' if trust == 'none' else 'punto 1'))
        self.assertEqual(self.ticked(d), [('preflight', 7)])
        return self.gh.records(7, 'preflight')[-1]

    def ignored(self):
        return [m for m in self.logs if 'ignored agent:ready by' in m]


class OwnGH(TextGH):
    """Issue #7, opened by the supervisor, with no label."""


class TreeWS(recheck_tests.CountingWS):
    """A workspace whose trees the verifications of the ledger read: always the same one."""

    def tree(self, path):
        return 't1'

    def tree_changes(self, path, old, new):
        return []

    def commit_tree(self, path, commit):
        return 't1'


class OwnCase(Case):
    GH = OwnGH

    def make(self, cfg=CFG, journal=True):
        d = super().make(cfg)
        self.ws = d.ws = TreeWS()
        self.now = DAY
        d.clock = lambda: self.now
        if journal:
            d.ledger = Ledger(self.gh, clock=lambda: self.now)
        return d

    def counted(self, d):
        return [a['number'] for a in d.ledger.journal.authorizations()]


class AdmissionTests(OwnCase):
    def test_an_issue_of_the_supervisor_with_its_reason_is_queued(self):
        d = self.make()
        self.gh.ready()
        # Without its reason the supervisor's agent:ready is ignored, and logged.
        self.assertEqual(self.planned(d), [])
        self.assertEqual(len(self.ignored()), 1)
        self.assertIn('no reason of the supervisor', self.ignored()[0])
        self.reason()
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.assertTrue(self.check(d)['ready'])
        self.assertEqual(self.planned(d), [('implement', 7)])
        # At the start of the implementation the journal counts it, once.
        turns = len(self.runner.calls)
        self.runner.outputs.append(implemented())
        self.assertEqual(self.ticked(d), [('implement', 7)])
        self.assertEqual(len(self.runner.calls), turns + 1)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(self.counted(d), [7])
        self.assertTrue(any('authorized by the supervisor (1 of 10 today, UTC)' in m
                            for m in self.logs))
        # A start again of the same text counts nothing.
        self.assertTrue(d._supervisor_authorization(7))
        self.assertEqual(self.counted(d), [7])

    def test_a_command_is_no_reason(self):
        d = self.make()
        self.gh.ready()
        self.gh.say(7, SUPERVISOR_LOGIN, header() + '\n/devloop agent implementer codex perché')
        self.assertEqual(self.planned(d), [])
        # Nor is another identity's comment.
        self.gh.say(7, 'someone', REASON)
        self.assertEqual(self.planned(d), [])

    def test_a_text_changed_after_the_reason_voids_it(self):
        d = self.make()
        self.reason()
        self.gh.edit('Do another thing.')
        self.gh.ready()
        self.assertEqual(self.planned(d), [])
        self.assertTrue(self.ignored())
        self.reason()
        self.assertEqual(self.planned(d), [('preflight', 7)])

    def test_a_change_after_the_snapshot_stops_a_restart_without_the_coordinators_label(self):
        d = self.make()
        self.reason()
        self.gh.ready()
        self.gh.labels[7] = {'agent:working'}
        self.gh.edit('Do another thing.')
        d._do_unauthorized(7)
        self.assertEqual(self.gh.labels[7], set())
        self.assertTrue(any('agent:working removed' in m for m in self.logs))

    def test_without_a_readiness_check_only_a_trusted_user_queues_it(self):
        d = self.make(dataclasses.replace(CFG, preflight=''))
        self.reason()
        self.gh.ready()
        self.assertEqual(self.planned(d), [])
        self.assertIn('readiness check', self.ignored()[0])
        self.gh.ready('brushtyler')
        self.assertEqual(self.planned(d), [('implement', 7)])

    def test_trust_policy_or_powers_of_a_role_stay_with_the_operator(self):
        for trust in ('covered', 'uncovered'):
            with self.subTest(trust=trust):
                d = self.make()
                self.reason()
                self.gh.ready()
                self.runner.outputs.append(checked(True, trust=trust,
                                                   reason='poteri di un ruolo'))
                self.assertEqual(self.ticked(d), [('preflight', 7)])
                record = self.gh.records(7, 'preflight')[-1]
                self.assertFalse(record['ready'])
                self.assertEqual(record['gaps'][0]['kind'], 'operator_decision')
                self.assertEqual(record['gaps'][0]['description'], SUPERVISOR_GAP)
                self.assertEqual(self.gh.labels[7], {READY, HUMAN})
                self.assertEqual(self.planned(d), [])
                self.assertEqual(self.counted(d), [])
                # The operator's agent:ready admits it, and counts no authorization.
                self.gh.labels[7].discard(HUMAN)
                self.gh.ready('brushtyler')
                self.assertTrue(self.check(d, 'covered')['ready'])
                self.assertEqual(self.planned(d), [('implement', 7)])
                self.assertTrue(d._supervisor_authorization(7))
                self.assertEqual(self.counted(d), [])

    def test_a_label_replaced_by_the_supervisor_during_the_start_stops_it(self):
        # #1249: the operator's agent:ready admits the issue, and its checks pass on it; the
        # supervisor's replaces it while the start runs, after those checks. Its start, read
        # again at the takeover, does not start: the checks of the next tick read the new
        # label, which without a reason, or with a check that touches the trust policy, does
        # not admit the issue.
        for trust, reason in (('none', False), ('covered', True)):
            with self.subTest(trust=trust, reason=reason):
                d = self.make()
                if reason:
                    self.reason()
                self.gh.ready('brushtyler')
                self.assertTrue(self.check(d, trust)['ready'])
                actions = plan(d.snapshot(), self.cfg)
                self.assertEqual([(a.kind, a.number) for a in actions], [('implement', 7)])
                settle = d._settle_choice

                def replaced(number, settle=settle):
                    self.gh.ready()
                    return settle(number)
                d._settle_choice = replaced
                turns = len(self.runner.calls)
                self.runner.outputs.append(implemented())  # the turn, should it start
                self.assertIsNone(d._run_action(actions[0], {}))
                self.assertEqual(len(self.runner.calls), turns)
                self.assertEqual(self.gh.created, [])
                self.assertEqual(self.gh.labels[7], {READY})
                self.assertEqual(self.counted(d), [])
                self.assertIn(f'  issue #7: {READY} was added again, by {SUPERVISOR_LOGIN}, '
                              'after the checks of the start; it does not start', self.logs)
                # The checks of the next start read the label of the supervisor.
                if reason:
                    self.assertNotEqual(preflight_state(d._preflight_view(7, ()))[0], 'ready')
                else:
                    self.assertIn('no reason of the supervisor', d._unauthorized_ready(7))

    def test_a_trusted_users_issue_needs_no_reason_nor_cap(self):
        d = self.make()
        self.gh.author = 'brushtyler'
        self.gh.ready()
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.assertTrue(d._supervisor_authorization(7))
        self.assertEqual(self.counted(d), [])


class EditOfAQueuedIssueTests(OwnCase):
    """The rules of the dispatcher that the runbook's steps for changing the text of a queued
    issue rely on (#1242, ``docs/devloop/roles/supervisor.md``, "Changing the text of a queued
    issue"): the order of the steps decides whether the issue goes back in the queue."""

    CONFIRMATION = header() + '\nConfermo: il criterio ora usa solo gli strumenti disponibili.'

    def test_an_edit_with_agent_ready_left_on_then_a_comment_stays_blocked(self):
        d = self.make()
        self.reason()
        self.gh.ready()
        self.assertEqual(self.planned(d), [('preflight', 7)])
        # The supervisor changes the body leaving agent:ready on, then confirms in a comment.
        self.gh.edit('Do another thing.', login=SUPERVISOR_LOGIN)
        self.gh.say(7, SUPERVISOR_LOGIN, self.CONFIRMATION)
        turns = len(self.runner.calls)
        self.assertEqual(self.ticked(d), [('preflight', 7)])
        # No check runs on the changed text: the escalation is the operator's, critical.
        self.assertEqual(len(self.runner.calls), turns)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        notice = self.gh.records(7, 'notice')[-1]
        self.assertEqual((notice['class'], notice['to'], notice['critical']),
                         ('untrusted', 'operator', True))
        self.assertIn(f'modificato da `{SUPERVISOR_LOGIN}`', self.gh.threads[7][-1]['body'])
        # The supervisor's agent:ready added again does not lift it either.
        self.gh.ready()
        self.assertEqual(self.planned(d), [])
        self.assertEqual(self.counted(d), [])

    def test_the_steps_readmit_an_issue_of_the_supervisor_after_a_failed_check(self):
        d = self.make()
        self.reason()
        self.gh.ready()
        self.runner.outputs.append(checked(False, [gap('default_available', default='JSON')]))
        self.assertEqual(self.ticked(d), [('preflight', 7)])
        self.assertEqual(self.gh.labels[7], {READY, SUPER})
        # 1. agent:ready goes, with the escalation of the failed check.
        self.gh.labels[7] -= {READY, SUPER}
        # 2. The change of the text.
        self.gh.edit('Do another thing.', login=SUPERVISOR_LOGIN)
        # 3. The effective text, read again, is the one meant; the issue is out of the queue.
        self.assertEqual(self.gh.issue_history(7)['body'], 'Do another thing.')
        self.assertEqual(self.planned(d), [])
        # 4. A new reason written after the change, then agent:ready again.
        self.reason()
        self.gh.ready()
        self.assertTrue(self.check(d)['ready'])
        self.assertIn('Do another thing.', self.runner.calls[-1][3])
        self.assertEqual(self.planned(d), [('implement', 7)])

    def test_the_runbook_cites_tests_that_exist(self):
        runbook = ' '.join((ROOT / 'docs/devloop/roles/supervisor.md')
                           .read_text(encoding='utf-8').split())
        self.assertIn('## Changing the text of a queued issue (#1242)', runbook)
        for path, name in (
                ('tests/test_devloop_supervisor_authorization.py', 'EditOfAQueuedIssueTests'),
                ('tests/test_devloop_supervisor_authorization.py',
                 'test_a_text_changed_after_the_reason_voids_it'),
                ('tests/test_devloop_supervisor_labels.py',
                 'test_an_edit_by_the_supervisor_after_the_label_voids_trust'),
                ('tests/test_devloop_relabeled_command.py',
                 'test_a_decide_on_a_changed_text_is_answered')):
            with self.subTest(name=name):
                self.assertIn(name, runbook)
                self.assertIn(name, (ROOT / path).read_text(encoding='utf-8'))


class CapTests(OwnCase):
    def fill(self, d, n):
        """``n`` authorizations of other issues, today."""
        for i in range(n):
            self.assertIsNotNone(d.ledger.journal.authorization(100 + i, 'h', SUPERVISOR_LOGIN,
                                                                n))

    def ready_with_reason(self):
        self.reason()
        self.gh.ready()

    def refusals(self):
        title = 'Autorizzazione del supervisore rifiutata'
        return [c for c in self.gh.threads.get(7, []) if title in c['body']]

    def checked_ready(self, d):
        """Issue 7 queued by the supervisor with its reason, and its readiness check passed:
        the next tick implements it."""
        self.ready_with_reason()
        self.assertTrue(self.check(d)['ready'])
        self.assertEqual(self.planned(d), [('implement', 7)])

    def test_the_eleventh_of_the_utc_day_is_refused_and_the_next_day_counts_again(self):
        d = self.make()
        self.fill(d, 10)
        self.checked_ready(d)
        turns = len(self.runner.calls)
        self.assertEqual(self.ticked(d), [('implement', 7)])
        # No turn and no pull request: refused with its reason, a comment of the dispatcher,
        # and the label removed.
        self.assertEqual(len(self.runner.calls), turns)
        self.assertEqual(self.gh.created, [])
        (refusal,) = self.refusals()
        self.assertIn('2026-12-09', refusal['body'])
        self.assertIn('max_authorizations_per_day', refusal['body'])
        self.assertIn('10', refusal['body'])
        self.assertEqual(self.gh.labels[7], set())
        self.assertEqual(len(d.ledger.journal.authorizations()), 10)
        self.assertTrue(any('reached their daily cap (10)' in m for m in self.logs))
        self.assertEqual(self.planned(d), [])
        # The next UTC day the count starts again: the supervisor queues it again.
        self.now += 86400
        self.gh.ready()
        self.assertTrue(self.check(d)['ready'])
        self.assertEqual(self.planned(d), [('implement', 7)])
        turns = len(self.runner.calls)
        self.runner.outputs.append(implemented())
        self.assertEqual(self.ticked(d), [('implement', 7)])
        self.assertEqual(len(self.runner.calls), turns + 1)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(self.counted(d), [7])
        self.assertEqual(len(self.refusals()), 1)

    def test_a_restart_past_the_cap_leaves_agent_working_and_is_refused_once(self):
        d = self.make()
        self.checked_ready(d)
        # Its implementation waits for a base branch that has already moved on (#459): it
        # holds agent:working, and its text is not counted yet (a text changed meanwhile, with
        # a new reason, or a start before the journal counted it).
        self.gh.labels[7] = {WORKING}
        d._wait_base(7, 'implement', BaseBroken('f' * 40, ['test_x.Case.test_a']), 'f' * 40)
        self.fill(d, 10)
        self.assertEqual(self.planned(d), [('implement', 7)])
        turns = len(self.runner.calls)
        self.assertEqual(self.ticked(d), [('implement', 7)])
        self.assertEqual(len(self.runner.calls), turns)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(len(self.refusals()), 1)
        self.assertEqual(self.gh.labels[7], set())
        # Neither planned nor refused again at the next tick.
        self.assertEqual(self.planned(d), [])
        self.assertEqual(self.ticked(d), [])
        self.assertEqual(len(self.refusals()), 1)

    def test_a_label_replaced_after_the_readiness_check_counts_and_refuses_nothing(self):
        # #1249: the label replaced right after the read of the readiness check, before the
        # count of the authorizations. The count and the refusal at the cap refer to the label
        # the checks admitted: a newer one withdraws the start first, with no count, no comment
        # and no label changed, below the cap and at it. Both ways: the operator's label
        # replaced by the supervisor's, and the supervisor's, with its reason, by the
        # operator's.
        for first, then in (('brushtyler', SUPERVISOR_LOGIN), (SUPERVISOR_LOGIN, 'brushtyler')):
            for filled in (0, 10):
                with self.subTest(first=first, filled=filled):
                    d = self.make()
                    self.fill(d, filled)
                    self.reason()
                    self.gh.ready(first)
                    self.assertTrue(self.check(d)['ready'])
                    actions = plan(d.snapshot(), self.cfg)
                    self.assertEqual([(a.kind, a.number) for a in actions], [('implement', 7)])
                    view = d._preflight_view

                    def replaced(*args, view=view, then=then, **kwargs):
                        read = view(*args, **kwargs)
                        self.gh.ready(then)
                        return read
                    d._preflight_view = replaced
                    turns = len(self.runner.calls)
                    self.runner.outputs.append(implemented())  # the turn, should it start
                    self.assertIsNone(d._run_action(actions[0], {}))
                    self.assertEqual(len(self.runner.calls), turns)
                    self.assertEqual(self.gh.created, [])
                    self.assertEqual(self.gh.labels[7], {READY})
                    self.assertEqual(self.refusals(), [])
                    self.assertEqual(len(d.ledger.journal.authorizations()), filled)
                    self.assertNotIn(7, self.counted(d))
                    self.assertFalse(any('authorized by the supervisor' in m
                                         or 'daily cap' in m for m in self.logs))
                    self.assertIn(f'  issue #7: {READY} was added again, by {then}, after the '
                                  'checks of the start; it does not start', self.logs)

    def test_the_tenth_of_the_day_starts(self):
        d = self.make()
        self.fill(d, 9)
        self.checked_ready(d)
        self.runner.outputs.append(implemented())
        self.assertEqual(self.ticked(d), [('implement', 7)])
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(len(d.ledger.journal.authorizations()), 10)
        self.assertEqual(self.refusals(), [])

    def test_a_lowered_cap_holds(self):
        cfg = dataclasses.replace(CFG, delegations=parse_delegations(
            {'max_authorizations_per_day': 2}, now=DAY))
        d = self.make(cfg)
        self.fill(d, 2)
        self.ready_with_reason()
        self.assertFalse(d._supervisor_authorization(7))
        self.assertEqual(len(self.refusals()), 1)

    def test_a_raise_holds_until_its_expiry(self):
        rules = parse_delegations({'max_authorizations_per_day': 12,
                                   'max_authorizations_per_day_until': '2026-12-10'}, now=DAY)
        d = self.make(dataclasses.replace(CFG, delegations=rules))
        self.fill(d, 11)
        self.ready_with_reason()
        self.assertTrue(d._supervisor_authorization(7))
        # Past the expiry, the default again.
        self.assertEqual(rules.authorizations_cap(DAY + 2 * 86400),
                         supervision.MAX_SUPERVISOR_AUTHORIZATIONS)

    def test_without_a_journal_it_does_not_start(self):
        d = self.make(journal=False)
        self.ready_with_reason()
        self.assertFalse(d._supervisor_authorization(7))
        self.assertEqual(self.refusals(), [])
        self.assertIn(READY, self.gh.labels[7])


class TextTests(unittest.TestCase):
    """The helpers of ``devloop.authorization`` the authorization of the supervisor uses."""

    def test_the_hash_binds_title_and_body(self):
        digest = authorization.text_hash('T', 'B')
        self.assertEqual(len(digest), 64)
        self.assertNotEqual(digest, authorization.text_hash('T', 'B2'))
        self.assertNotEqual(digest, authorization.text_hash('T2', 'B'))
        self.assertNotEqual(authorization.text_hash('a', 'bc'), authorization.text_hash('ab', 'c'))

    def test_a_change_in_the_same_second_counts_as_after(self):
        at = '2026-11-24T10:00:00Z'
        history = {'last_edited_at': at, 'renamed': []}
        self.assertTrue(authorization.changed_since(history, at))
        self.assertFalse(authorization.changed_since(history, '2026-11-24T10:00:01Z'))
        renamed = {'last_edited_at': None, 'renamed': [('x', '2026-11-24T10:00:05Z')]}
        self.assertTrue(authorization.changed_since(renamed, at))
        self.assertFalse(authorization.changed_since({'last_edited_at': None, 'renamed': []}, ''))


class ConfigTests(unittest.TestCase):
    def test_the_cap_of_the_code_and_the_rule_of_the_caps(self):
        self.assertEqual(supervision.MAX_SUPERVISOR_AUTHORIZATIONS, 10)
        rules = config.DelegationPolicy()
        self.assertEqual(rules.authorizations_cap(DAY), 10)
        self.assertEqual(rules.raises(DAY), {})
        self.assertEqual(parse_delegations({'max_authorizations_per_day': 0},
                                           now=DAY).authorizations_cap(DAY), 0)
        raised = parse_delegations({'max_authorizations_per_day': 30,
                                    'max_authorizations_per_day_until': '2026-12-15'}, now=DAY)
        self.assertEqual(raised.authorizations_cap(DAY), 30)
        self.assertEqual(set(raised.raises(DAY)), {'max_authorizations_per_day'})
        for table in ({'max_authorizations_per_day': 11},
                      {'max_authorizations_per_day': 31,
                       'max_authorizations_per_day_until': '2026-12-15'},
                      {'max_authorizations_per_day': 12,
                       'max_authorizations_per_day_until': '2026-12-20'},
                      {'max_authorizations_per_day': 5,
                       'max_authorizations_per_day_until': '2026-12-15'},
                      {'max_authorizations_per_day': -1}):
            with self.subTest(table=table), self.assertRaises(ConfigError):
                parse_delegations(table, now=DAY)

    def test_only_the_overlay_raises_it(self):
        self.assertIn('max_authorizations_per_day_until', config.OVERLAY_KEYS['delegations'])
        with self.assertRaises(ConfigError):
            config.compose({'delegations': {'max_authorizations_per_day_until': '2026-12-12'}})

    def test_the_journal_counts_per_utc_day(self):
        now = [DAY]
        journal = Ledger(None, clock=lambda: now[0]).journal
        self.assertEqual(journal.authorization(7, 'a', SUPERVISOR_LOGIN, 1), (1, True))
        self.assertIsNone(journal.authorization(8, 'b', SUPERVISOR_LOGIN, 1))
        # The same issue and text is not counted twice, the next day either.
        now[0] += 86400
        self.assertEqual(journal.authorization(7, 'a', SUPERVISOR_LOGIN, 1), (0, False))
        self.assertEqual(journal.authorization(8, 'b', SUPERVISOR_LOGIN, 1), (1, True))
        self.assertEqual([e['event'] for e in journal._events].count(AUTHORIZATION), 2)


class DocsTests(unittest.TestCase):
    def test_the_guide_and_the_runbook_describe_it(self):
        for path in ('docs/devloop/guide.md', 'docs/devloop/roles/supervisor.md',
                     'docs/devloop/reference.md'):
            with self.subTest(path=path):
                text = ' '.join((ROOT / path).read_text(encoding='utf-8').split())
                for phrase in ('#943', 'max_authorizations_per_day'):
                    self.assertIn(phrase, text)
        guide = ' '.join((ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8').split())
        self.assertIn('Authorization by the supervisor', guide)


if __name__ == '__main__':
    unittest.main()
