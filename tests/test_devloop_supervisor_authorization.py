"""devloop: the supervisor authorizes the issues it opens (#943, ADR 0013, point 1).

Without ``[roles.coordinator]`` the supervisor's ``agent:ready`` on an issue it opened is its own
authorization:

- it admits the issue only with a readiness check and with its reason in a comment written
  after the latest change of the title or of the body; without it the label is ignored and
  logged;
- an issue that the readiness check declares touching the trust policy or the powers of a role
  (``trust_policy`` other than ``none``) stays the operator's: it goes to
  ``agent:needs-operator`` (``supervisor_gap``), and only the operator admits it;
- at the start of the implementation the journal counts it, once per issue and text, within
  the daily cap (10 per UTC day, the rule of the caps of ADR 0013): the eleventh is refused with
  its reason, a comment of the dispatcher, and its label removed (``agent:working`` too, on a
  restart after the wait for the base branch); the next UTC day the count starts again.

With ``[roles.coordinator]`` the coordinator's ``/devloop authorize`` stays as it is
(``test_devloop_authorize``).
"""

import dataclasses
import unittest
from datetime import datetime, timezone
from pathlib import Path

import test_devloop_preflight_recheck as recheck_tests
from devloop import config, supervision
from devloop.config import ConfigError, parse_delegations
from devloop.dispatch_base import BaseBroken
from devloop.dispatch_preflight import GAP_TEXTS
from devloop.journal import AUTHORIZATION
from devloop.ledger import Ledger
from test_devloop import implemented
from test_devloop_authorize import WORKING, Case, TextGH
from test_devloop_coordinator import header
from test_devloop_preflight import checked
from test_devloop_supervision import HUMAN, READY, SUPERVISOR_LOGIN

CFG = recheck_tests.CFG  # a supervisor with its app, a readiness check, no coordinator
ROOT = Path(__file__).resolve().parents[1]
REASON = header() + '\nRientra nel primo tema della direzione (#864): sblocca le review.'
SUPERVISOR_GAP = GAP_TEXTS.texts(CFG.language)('supervisor_gap')
DAY = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp()


class OwnGH(TextGH):
    """Issue #7, opened by the supervisor, with no label."""

    def __init__(self):
        super().__init__()
        self.labels[7] = set()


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

    def reason(self, text=REASON):
        self.gh.say(7, SUPERVISOR_LOGIN, text)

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

    def test_a_trusted_users_issue_needs_no_reason_nor_cap(self):
        d = self.make()
        self.gh.author = 'brushtyler'
        self.gh.ready()
        self.assertEqual(self.planned(d), [('preflight', 7)])
        self.assertTrue(d._supervisor_authorization(7))
        self.assertEqual(self.counted(d), [])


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
