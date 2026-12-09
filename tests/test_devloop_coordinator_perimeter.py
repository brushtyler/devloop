"""devloop: the coordinator's labels and issues (#595, ADR 0002, precision of 2026-11-23).

With ``[roles.coordinator]`` the coordinator's identity:

- sets priority labels that count where its ``agent:ready`` counts; its dependency and
  implementer labels still do not;
- opens issues that count as devloop's: the supervisor (with the coordinator's
  ``/devloop authorize`` since #607) and the coordinator queue them, but one
  the readiness check declares touching the trust policy goes to ``agent:needs-operator`` until
  a trusted user adds ``agent:ready``.

Its ``/devloop capacity`` and ``/devloop grant-budget`` (#595) are gone with the perimeter of
its commands (ADR 0013, step 5, #964): ``test_devloop_coordinator`` checks that they count no
more.
"""

import dataclasses
import unittest

import test_devloop_preflight_recheck as recheck_tests
from devloop.dispatcher import Dispatcher
from devloop.planning import plan
from test_devloop import FakeIdentities, FakeRunner, FakeWS
from test_devloop_coordinator import COORDINATOR, coordinated, declared
from test_devloop_preflight import checked
from test_devloop_supervision import HUMAN, SUPER, SUPERVISOR_LOGIN
from test_devloop_supervisor_labels import HIGH, READY, SCFG, QueueGH, added

ISSUE_CFG = coordinated(recheck_tests.CFG)


class PriorityTests(unittest.TestCase):
    """The coordinator's priority labels count where its ``agent:ready`` counts."""

    def make(self, issues, cfg):
        self.gh = QueueGH(issues)
        return Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=lambda m: None,
                          identities=FakeIdentities(self.gh))

    def priorities(self, cfg):
        d = self.make({
            1: ('brushtyler', {READY}, [added(READY, 1, by='brushtyler')]),
            2: ('brushtyler', {READY, HIGH},
                [added(READY, 2, by='brushtyler'), added(HIGH, 3, by=COORDINATOR)]),
            # Never on a stranger's issue, as for its agent:ready.
            3: ('stranger', {READY, HIGH},
                [added(READY, 1, by='brushtyler'), added(HIGH, 3, by=COORDINATOR)]),
        }, cfg)
        snap = d.snapshot()
        return ({i['number']: i['priority'] for i in snap.ready_issues},
                [a.number for a in plan(snap, cfg) if a.kind == 'implement'])

    def test_its_priority_counts(self):
        cfg = coordinated(SCFG)
        self.assertEqual(self.priorities(cfg), ({1: 'normal', 2: 'high', 3: 'normal'},
                                                [2, 1, 3]))

    def test_off_it_does_not(self):
        cfg = declared(SCFG)
        self.assertEqual(self.priorities(cfg)[0], {1: 'normal', 2: 'normal', 3: 'normal'})

    def test_its_dependency_and_implementer_labels_never_count(self):
        d = self.make({}, coordinated(SCFG))
        self.assertIn(COORDINATOR, d._admitters('brushtyler', coordinator=True))
        self.assertNotIn(COORDINATOR, d._admitters('brushtyler'))


class CoordinatorIssueTests(recheck_tests.Case):
    """The coordinator's issues: queued by the supervisor and by the coordinator, except a
    change of the trust policy, which waits for a trusted user's ``agent:ready``."""

    def issue(self, ready_by=COORDINATOR, cfg=ISSUE_CFG):
        d = self.make(cfg=cfg)
        self.gh.author = COORDINATOR
        self.gh.ready_events = [(ready_by, self.gh.now())]
        if ready_by == SUPERVISOR_LOGIN:
            self.authorized(d)
        return d

    def authorized(self, d):
        """The coordinator authorizes the issue: since #607 the supervisor's agent:ready
        admits it only so."""
        self.gh.command(7, '/devloop authorize', login=COORDINATOR)
        self.assertIn(('authorize', 7), self.planned(d, ISSUE_CFG))
        d._do_authorize(7)

    def check(self, d, trust, ready=True):
        self.runner.outputs.append(checked(ready, trust=trust,
                                           reason='' if trust == 'none' else 'punto 1'))
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        return self.records()[-1]

    def test_its_app_is_one_of_devloops(self):
        d = self.issue()
        self.assertIn(COORDINATOR, d._devloop_logins())
        self.assertEqual(d._admitters(COORDINATOR, coordinator=True),
                         {*d.cfg.trusted_users, SUPERVISOR_LOGIN, COORDINATOR})
        self.assertNotIn(COORDINATOR, d.cfg.trusted_users)

    def test_outside_the_trust_policy_its_label_queues_it(self):
        for ready_by in (COORDINATOR, SUPERVISOR_LOGIN):
            with self.subTest(ready_by=ready_by):
                d = self.issue(ready_by)
                self.assertEqual(self.planned(d, ISSUE_CFG), [('preflight', 7)])
                self.assertTrue(self.check(d, 'none')['ready'])
                self.assertEqual(self.gh.labels[7], {READY})
                self.assertEqual(self.planned(d, ISSUE_CFG), [('implement', 7)])

    def test_on_the_trust_policy_it_waits_for_a_trusted_user(self):
        for trust in ('covered', 'uncovered'):
            with self.subTest(trust=trust):
                d = self.issue()
                record = self.check(d, trust)
                self.assertFalse(record['ready'])
                self.assertEqual(record['gaps'][0]['kind'], 'operator_decision')
                self.assertIn('aperta dal coordinatore', record['gaps'][0]['description'])
                self.assertEqual(self.gh.labels[7], {READY, HUMAN})
                self.assertNotIn(SUPER, self.gh.labels[7])
                self.assertEqual(self.planned(d, ISSUE_CFG), [])
                # The coordinator's agent:ready again: the check runs, and stops it again.
                self.gh.relabel(COORDINATOR)
                self.assertFalse(self.check(d, trust)['ready'])
                self.assertEqual(self.gh.labels[7], {READY, HUMAN})
                # The operator's agent:ready admits it.
                self.gh.relabel('brushtyler')
                self.assertEqual(self.planned(d, ISSUE_CFG), [('preflight', 7)])
                self.assertTrue(self.check(d, 'covered')['ready'])
                self.assertEqual(self.gh.labels[7], {READY})
                self.assertEqual(self.planned(d, ISSUE_CFG), [('implement', 7)])

    def test_a_trusted_users_label_admits_it_at_once(self):
        d = self.issue('brushtyler')
        self.assertTrue(self.check(d, 'covered')['ready'])
        self.assertEqual(self.planned(d, ISSUE_CFG), [('implement', 7)])

    def test_a_reused_check_holds_only_while_a_trusted_user_queued_it(self):
        # The operator's agent:ready replaced by the coordinator's or the supervisor's after a
        # positive check: the reused outcome passes the gate again, and blocks the issue.
        for ready_by in (COORDINATOR, SUPERVISOR_LOGIN):
            with self.subTest(ready_by=ready_by):
                d = self.issue('brushtyler')
                self.assertTrue(self.check(d, 'covered')['ready'])
                self.gh.relabel(ready_by)
                if ready_by == SUPERVISOR_LOGIN:
                    self.authorized(d)
                self.assertEqual(self.planned(d, ISSUE_CFG), [('preflight_block', 7)])
                self.assertEqual([a.kind for a in d.tick()], ['preflight_block'])
                record = self.records()[-1]
                self.assertFalse(record['ready'])
                self.assertIn('aperta dal coordinatore', record['gaps'][0]['description'])
                self.assertEqual(self.gh.labels[7], {READY, HUMAN})
                self.assertEqual(self.planned(d, ISSUE_CFG), [])
                # The operator's agent:ready admits it again, with a new check.
                self.gh.relabel('brushtyler')
                self.assertEqual(self.planned(d, ISSUE_CFG), [('preflight', 7)])
                self.assertTrue(self.check(d, 'covered')['ready'])
                self.assertEqual(self.planned(d, ISSUE_CFG), [('implement', 7)])

    def test_a_reused_check_outside_the_trust_policy_still_holds(self):
        d = self.issue('brushtyler')
        self.assertTrue(self.check(d, 'none')['ready'])
        self.gh.relabel(COORDINATOR)
        self.assertEqual(self.planned(d, ISSUE_CFG), [('implement', 7)])

    def test_an_issue_of_a_trusted_user_is_not_held(self):
        d = self.make(cfg=ISSUE_CFG)
        self.gh.ready_events = [(COORDINATOR, self.gh.now())]
        self.assertTrue(self.check(d, 'covered')['ready'])

    def test_without_a_readiness_check_only_trusted_users_queue_it(self):
        cfg = coordinated(dataclasses.replace(recheck_tests.CFG, preflight=''))
        d = self.issue(cfg=cfg)
        self.assertEqual(d._admitters(COORDINATOR, coordinator=True), set(cfg.trusted_users))
        self.assertEqual(self.planned(d, cfg), [])


if __name__ == '__main__':
    unittest.main()
