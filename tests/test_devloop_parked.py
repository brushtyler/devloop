"""devloop: PRs waiting for a person do not take the slots of max_open_prs (#199)."""

import dataclasses
import unittest
from pathlib import Path
from unittest import mock

from devloop import config
from devloop.config import ConfigError, MergePolicy
from devloop.dispatcher import pr_counts_line
from devloop.planning import Snapshot, full_hold, issue_priority, parked, plan, pr_counts
from helpers import devloop_project
from test_devloop import CFG, FakeWS, norm, pr, raw_review, ready
from test_devloop_merge import AUTO, HOLD, STRICT, Case
from test_devloop_zero import changes

NEEDS_OPERATOR, READY = 'agent:needs-operator', 'agent:ready-to-merge'
OFF = dataclasses.replace(CFG, merge=MergePolicy(mode='off'), max_open_prs=3, max_parked_prs=3,
                          max_actions_per_tick=10)


def ready_pr(number, mode=None):
    """An approved PR in agent:ready-to-merge, its merge mode as the snapshot computed it. A
    merge that is the operator's was already told (#248)."""
    p = pr(number=number, issue=number, labels=[READY], reviews=[norm(raw_review())])
    p.mergeable, p.merge_status, p.merge_mode = 'MERGEABLE', 'CLEAN', mode
    p.operator_merges = [p.head_sha]
    return p


def in_review(number):
    """A PR devloop is working on: in review, its approval waiting for CI (#271)."""
    return pr(number=number, issue=number, checks='pending', reviews=[norm(raw_review())])


def snapshot(prs, *issues):
    return Snapshot(prs=list(prs), ready_issues=list(issues), working_issues=[])


def started(snap, cfg):
    return [a.number for a in plan(snap, cfg) if a.kind == 'implement']


class PlanTests(unittest.TestCase):
    def test_parked_prs_leave_the_slots_of_max_open_prs_free(self):
        # Three open PRs, two of them waiting for a person: with max_open_prs = 3 a new issue
        # starts, as many as the slots left by the PRs in progress.
        prs = [in_review(1), pr(number=2, issue=2, labels=[NEEDS_OPERATOR]), ready_pr(3)]
        snap = snapshot(prs, ready(10), ready(11), ready(12))
        self.assertEqual(pr_counts(snap, OFF), (1, 2, 0))
        self.assertEqual(started(snap, OFF), [10, 11])
        # Before #199 every open PR took a slot: the PRs in progress still do.
        snap.prs.append(in_review(4))
        self.assertEqual(started(snap, OFF), [10])
        snap.prs.append(in_review(5))
        self.assertEqual(started(snap, OFF), [])

    def test_the_operator_merge_label_does_not_change_the_count(self):
        # A ready PR devloop does not merge was already parked (#199); the label the dispatcher
        # adds to it (#248) does not count it twice, nor does an escalation's label.
        told = ready_pr(2)
        told.labels.add(NEEDS_OPERATOR)
        told.operator_owned = True
        for prs in ([told], [ready_pr(2)], [pr(number=2, issue=2, labels=[NEEDS_OPERATOR])]):
            with self.subTest(labels=prs[0].labels):
                self.assertEqual(pr_counts(snapshot(prs), OFF), (0, 1, 0))

    def test_no_new_issue_once_max_parked_prs_is_reached(self):
        cfg = dataclasses.replace(OFF, max_parked_prs=2)
        prs = [pr(number=1, issue=1, labels=[NEEDS_OPERATOR]), ready_pr(2)]
        snap = snapshot(prs, ready(10))
        self.assertEqual(pr_counts(snap, cfg), (0, 2, 0))
        self.assertEqual(started(snap, cfg), [])
        # One parked PR fewer, and the issue starts again.
        self.assertEqual(started(snapshot(prs[:1], ready(10)), cfg), [10])
        # The same with the readiness check: no check of a new issue starts either.
        checked = dataclasses.replace(cfg, preflight='codex')
        issue = dict(ready(10), preflight={'record': None, 'hash': 'h', 'recheck': False,
                                           'owned': False})
        self.assertEqual(plan(snapshot(prs, issue), checked), [])
        self.assertEqual([(a.kind, a.number) for a in plan(snapshot(prs[:1], issue), checked)],
                         [('preflight', 10)])

    def test_a_high_priority_issue_starts_with_max_parked_prs_reached(self):
        # #274: three PRs parked (3/3) waiting for the fix of the same test, and the fix is a
        # ready priority:high issue: it starts, a normal or low one waits as before.
        prs = [pr(number=n, issue=n, labels=[NEEDS_OPERATOR]) for n in (1, 2, 3)]
        snap = snapshot(prs, ready(10), ready(11, priority='high'), ready(12, priority='low'))
        self.assertEqual(pr_counts(snap, OFF), (0, 3, 0))
        actions = [a for a in plan(snap, OFF) if a.kind == 'implement']
        self.assertEqual([a.number for a in actions], [11])
        self.assertEqual(actions[0].reason,
                         'priority high: starts although 3/3 PRs are parked (max_parked_prs)')
        self.assertEqual(started(snapshot(prs, ready(10), ready(12, priority='low')), OFF), [])
        # A priority_labels label (prerequisito) counts as high, as it does for the order.
        labels, events = {'agent:ready', 'prerequisito'}, [{'label': 'prerequisito',
                                                            'by': 'brushtyler', 'at': 't'}]
        priority = issue_priority(labels, events, OFF.trusted_users, ('prerequisito',))
        self.assertEqual(started(snapshot(prs, ready(10), ready(13, ['prerequisito'],
                                                                priority=priority)), OFF), [13])
        # Below the limit nothing changes: every issue starts, without the reason.
        actions = plan(snapshot(prs[:2], ready(10), ready(11, priority='high')), OFF)
        self.assertEqual([(a.kind, a.number, a.reason) for a in actions],
                         [('implement', 11, ''), ('implement', 10, '')])
        # The same with the readiness check: only the high issue is checked, with the reason.
        checked = dataclasses.replace(OFF, preflight='codex')
        view = {'record': None, 'hash': 'h', 'recheck': False, 'owned': False}
        issues = [dict(ready(10), preflight=view), dict(ready(11, priority='high'), preflight=view)]
        self.assertEqual([(a.kind, a.number, a.reason) for a in plan(snapshot(prs, *issues),
                                                                     checked)],
                         [('preflight', 11, 'no readiness check yet; priority high: starts '
                                            'although 3/3 PRs are parked (max_parked_prs)')])
        passed = dict(view, record={'hash': 'h', 'ready': True})
        issues = [dict(ready(10), preflight=passed),
                  dict(ready(11, priority='high'), preflight=passed)]
        self.assertEqual([(a.kind, a.number) for a in plan(snapshot(prs, *issues), checked)],
                         [('implement', 11)])

    def test_a_high_priority_issue_still_respects_max_open_prs(self):
        # Parked limit reached and every slot of max_open_prs taken: the high issue waits too.
        parked_prs = [pr(number=n, issue=n, labels=[NEEDS_OPERATOR]) for n in (1, 2, 3)]
        busy = parked_prs + [in_review(4), in_review(5), in_review(6)]
        high = [ready(10, priority='high'), ready(11, priority='high')]
        self.assertEqual(pr_counts(snapshot(busy), OFF), (3, 3, 0))
        self.assertEqual(started(snapshot(busy, *high), OFF), [])
        # One slot free: one high issue starts, not both.
        self.assertEqual(started(snapshot(busy[:-1], *high), OFF), [10])
        # A slot reserved by an action still running (continuous mode) counts as taken.
        self.assertEqual([a.number for a in plan(snapshot(busy[:-1], *high), OFF, reserved=1)
                          if a.kind == 'implement'], [])
        # The same with the readiness check.
        checked = dataclasses.replace(OFF, preflight='codex')
        view = {'record': None, 'hash': 'h', 'recheck': False, 'owned': False}
        self.assertEqual(plan(snapshot(busy, dict(high[0], preflight=view)), checked), [])

    def test_a_ready_pr_devloop_merges_itself_is_not_parked(self):
        for cfg in (dataclasses.replace(OFF, merge=STRICT.merge),
                    dataclasses.replace(OFF, merge=AUTO.merge, supervisor=AUTO.supervisor)):
            mode = cfg.merge.mode
            with self.subTest(mode=mode):
                p = ready_pr(1, mode)
                self.assertFalse(parked(p, cfg))
                # It takes a slot of max_open_prs while devloop merges it.
                one = dataclasses.replace(cfg, max_open_prs=1)
                snap = snapshot([p], ready(10))
                self.assertEqual(pr_counts(snap, one), (1, 0, 0))
                self.assertEqual([(a.kind, a.number) for a in plan(snap, one)], [('merge', 1)])
                # A mode "off" for this PR (level override, operator-only path) parks it.
                self.assertTrue(parked(ready_pr(1, 'off'), cfg))
                self.assertEqual(started(snapshot([ready_pr(1, 'off')], ready(10)), one), [10])
                # A mode not computable in this tick: devloop may still merge it.
                self.assertFalse(parked(ready_pr(1, None), cfg))
        # With [merge] off every ready PR waits for a person; agent:needs-operator always does.
        self.assertTrue(parked(ready_pr(1, None), OFF))
        self.assertTrue(parked(pr(labels=[NEEDS_OPERATOR]), STRICT))
        self.assertTrue(parked(pr(labels=[READY, NEEDS_OPERATOR]), STRICT))
        for labels in (['agent:review'], ['agent:changes'], []):
            with self.subTest(labels=labels):
                self.assertFalse(parked(pr(labels=labels), OFF))


def held(number, *labels):
    """A PR in full hold (#877): ``agent:merge-hold`` on a PR devloop works on, which no new
    review nor fix of starts."""
    return pr(number=number, issue=number, labels=['agent:review', HOLD, *labels])


def release(p, event='release'):
    """``p`` with a hold or release command still to apply (#172)."""
    p.hold = {'event': event, 'by': 'brushtyler', 'reason': ''}
    return p


class FullHoldTests(unittest.TestCase):
    """#1166: the PRs in full hold are counted apart, against neither limit."""

    # The configuration of the project of the observed case: 2 slots in progress, 3 parked.
    CFG = dataclasses.replace(OFF, max_open_prs=2, max_parked_prs=3)

    def observed(self, *issues):
        """Two PRs in full hold, two waiting for the operator, and the ready issue #341."""
        prs = [held(344), held(346), pr(number=316, issue=316, labels=[NEEDS_OPERATOR]),
               pr(number=345, issue=345, labels=[NEEDS_OPERATOR])]
        return snapshot(prs, *(issues or (ready(341),)))

    def test_the_observed_case_lets_the_independent_fix_start(self):
        # Before #1166 the two held PRs took the 2/2 slots of max_open_prs, no turn running,
        # and #341 waited: they take none now, the parked PRs still take theirs.
        snap = self.observed()
        self.assertEqual(pr_counts(snap, self.CFG), (0, 2, 2))
        self.assertEqual(started(snap, self.CFG), [341])
        # Nor does a held PR start a review: only the fix of the queue starts.
        self.assertEqual([(a.kind, a.number) for a in plan(snap, self.CFG)],
                         [('implement', 341)])
        # The same with the readiness check.
        checked = dataclasses.replace(self.CFG, preflight='codex')
        issue = dict(ready(341), preflight={'record': None, 'hash': 'h', 'recheck': False,
                                            'owned': False})
        self.assertEqual([(a.kind, a.number) for a in plan(self.observed(issue), checked)],
                         [('preflight', 341)])

    def test_capacity_available_admits_only_within_both_limits(self):
        # One PR in progress beside the held ones: one slot left, one issue starts, in order.
        snap = self.observed(ready(341), ready(342, priority='high'))
        snap.prs.append(in_review(400))
        self.assertEqual(pr_counts(snap, self.CFG), (1, 2, 2))
        self.assertEqual(started(snap, self.CFG), [342])

    def test_capacity_exhausted_admits_nothing(self):
        # max_open_prs taken by the PRs in progress: the held ones free nothing more.
        snap = self.observed()
        snap.prs += [in_review(400), in_review(401)]
        self.assertEqual(pr_counts(snap, self.CFG), (2, 2, 2))
        self.assertEqual(started(snap, self.CFG), [])
        # A slot reserved by an implementation still running counts as taken.
        snap.prs.pop()
        self.assertEqual([a.number for a in plan(snap, self.CFG, reserved=1)
                          if a.kind == 'implement'], [])
        # max_parked_prs reached by the parked PRs: only a priority:high issue starts (#274).
        full = dataclasses.replace(self.CFG, max_parked_prs=2)
        snap = self.observed(ready(341), ready(342, priority='high'))
        self.assertEqual(started(snap, full), [342])
        self.assertEqual(started(self.observed(), full), [])

    def test_a_held_pr_waiting_for_the_operator_stays_parked(self):
        # parked() comes first: the hold does not move a PR that waits for a person.
        for p in (held(1, NEEDS_OPERATOR), ready_pr(2)):
            p.labels.add(HOLD)
            with self.subTest(labels=sorted(p.labels)):
                self.assertTrue(parked(p, OFF))
                self.assertFalse(full_hold(p, OFF))
                self.assertEqual(pr_counts(snapshot([p]), OFF), (0, 1, 0))
        # With max_parked_prs reached by them, no normal issue starts.
        cfg = dataclasses.replace(OFF, max_parked_prs=1)
        self.assertEqual(started(snapshot([held(1, NEEDS_OPERATOR)], ready(10)), cfg), [])

    def test_a_pending_release_takes_back_its_slot(self):
        cfg = dataclasses.replace(OFF, max_open_prs=1)
        # Held: the slot is free and the issue starts.
        self.assertEqual(started(snapshot([held(1)], ready(10)), cfg), [10])
        # A release still to apply: the PR counts in progress in this same plan, which applies
        # the release and starts nothing else.
        snap = snapshot([release(held(1))], ready(10))
        self.assertFalse(full_hold(snap.prs[0], cfg))
        self.assertEqual(pr_counts(snap, cfg), (1, 0, 0))
        self.assertEqual([(a.kind, a.number) for a in plan(snap, cfg)], [('hold', 1)])
        # A hold still to apply leaves the PR in progress until its label is there.
        snap = snapshot([release(in_review(1), 'hold')], ready(10))
        self.assertEqual(pr_counts(snap, cfg), (1, 0, 0))
        self.assertEqual(started(snap, cfg), [])
        # The label removed by hand: the next snapshot counts the PR in progress.
        self.assertEqual(pr_counts(snapshot([in_review(1)]), cfg), (1, 0, 0))

    def test_released_prs_past_the_limit_end_their_work_and_admit_nothing_new(self):
        # Two held PRs released at once with max_open_prs = 1: 2/1 in progress. Their reviews
        # go on, no new issue starts until the count is back under the limit.
        cfg = dataclasses.replace(OFF, max_open_prs=1)
        released = [pr(number=n, issue=n) for n in (1, 2)]
        snap = snapshot(released, ready(10))
        self.assertEqual(pr_counts(snap, cfg), (2, 0, 0))
        self.assertEqual([(a.kind, a.number) for a in plan(snap, cfg)],
                         [('review', 1), ('review', 2)])
        # One of them merged: still 1/1, nothing new.
        self.assertEqual(started(snapshot(released[1:], ready(10)), cfg), [])
        # Both gone: the issue starts.
        self.assertEqual(started(snapshot([], ready(10)), cfg), [10])

    def test_tick_log_shows_the_held_prs_apart(self):
        snap = self.observed()
        self.assertEqual(pr_counts_line(snap, self.CFG),
                         'open PRs: 0/2 in progress (max_open_prs), 2/3 parked '
                         '(max_parked_prs), 2 in full hold (agent:merge-hold)')


class SnapshotTests(Case):
    def test_the_merge_mode_of_a_ready_pr_is_known_even_when_it_cannot_be_merged_now(self):
        # Not mergeable now (a required review missing): devloop still merges it later.
        d = self.make(STRICT)
        self.gh.status = 'BLOCKED'
        snap = d.snapshot()
        self.assertEqual(snap.prs[0].merge_mode, 'strict')
        self.assertEqual(pr_counts(snap, STRICT), (1, 0, 0))
        self.assertEqual(plan(snap, STRICT), [])
        # The same PR touching an operator-only path is the operator's to merge: parked.
        ws = FakeWS()
        ws.diff = changes('x.py', 'docs/adr/0003.md')
        d = self.make(STRICT, ws=ws)
        self.gh.status = 'BLOCKED'
        snap = d.snapshot()
        self.assertEqual(snap.prs[0].merge_mode, 'off')
        self.assertEqual(pr_counts(snap, STRICT), (0, 1, 0))

    def test_tick_log_and_status_show_both_counters(self):
        import devloop.__main__ as cli
        line = ('open PRs: 0/2 in progress (max_open_prs), 1/3 parked (max_parked_prs), '
                '0 in full hold (agent:merge-hold)')
        d = self.make(CFG)  # [merge] off: the ready PR waits for a person
        d.tick(dry_run=True)
        self.assertEqual(self.logs[0], f'[dry-run] {line}')
        d = self.make(CFG)
        d.tick()
        self.assertEqual(self.logs[0], line)
        lines = []
        with mock.patch.object(cli, 'build', return_value=(CFG, Path('/state'), d)), \
                mock.patch.object(cli, 'log', lines.append):
            cli.main(['status'])
        self.assertIn(line, lines)

    def test_tick_log_and_status_say_why_a_high_issue_starts_over_the_parked_limit(self):
        import devloop.__main__ as cli
        cfg = dataclasses.replace(CFG, max_parked_prs=1)
        reason = 'priority high: starts although 1/1 PRs are parked (max_parked_prs)'
        snap = snapshot([pr(number=1, issue=1, labels=[NEEDS_OPERATOR])],
                        ready(10), ready(11, priority='high'))
        d = self.make(cfg)
        with mock.patch.object(d, 'snapshot', return_value=snap):
            d.tick(dry_run=True)
        self.assertIn(f'[dry-run] implement #11: {reason}', self.logs)
        self.assertNotIn('[dry-run] implement #10', self.logs)
        lines = []
        with mock.patch.object(cli, 'build', return_value=(cfg, Path('/state'), d)), \
                mock.patch.object(cli, 'log', lines.append), \
                mock.patch.object(d, 'snapshot', return_value=snap):
            cli.main(['status'])
        self.assertEqual([line for line in lines if line.startswith('next: ')],
                         [f'next: implement #11: {reason}'])


class ConfigTests(unittest.TestCase):
    DATA = devloop_project.data()

    def test_max_parked_prs_is_configured_and_checked(self):
        self.assertEqual(config.Config.max_parked_prs, 3)
        self.assertEqual(self.DATA['max_parked_prs'], 3)
        self.assertEqual(config.parse_config(dict(self.DATA, max_parked_prs=5)).max_parked_prs, 5)
        without = {k: v for k, v in self.DATA.items() if k != 'max_parked_prs'}
        self.assertEqual(config.parse_config(without).max_parked_prs, 3)
        for value in (0, -1, '3', True):
            with self.subTest(value=value):
                with self.assertRaises(ConfigError):
                    config.parse_config(dict(self.DATA, max_parked_prs=value))
        self.assertIn('max_parked_prs', config.OVERLAY_KEYS)

    def test_documented(self):
        root = Path(__file__).resolve().parent.parent
        self.assertIn('max_parked_prs', (root / 'docs' / 'devloop' / 'guide.md').read_text())
        self.assertIn('max_parked_prs', (root / 'devloop' / 'config.toml').read_text())


if __name__ == '__main__':
    unittest.main()
