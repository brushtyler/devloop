"""After a push the review does not run the full suite locally in place of the CI (#263), and
starts while the CI runs: the merge waits for the CI of the same head (#271)."""

import dataclasses
import json
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace

from devloop import config, markdown, review
from devloop.dispatcher import Dispatcher
from devloop.github import GitHub, GitHubError, GitHubPlanUnavailable
from devloop.planning import Action, ci_joins_round, counted_rounds, plan, round_reasons
from devloop.review import open_findings
from devloop.unavailability import iso
from devloop.workspace import WorkspaceError

from helpers import devloop_project
from helpers.devloop_fakes import SHA1, SnapshotGH
from test_devloop import CFG, SHA2, FakeRunner, FakeWS, finding, fixed, norm, pr, raw_review

NOW = 1_795_000_000.0  # the controlled clock: 2026-11-18, any fixed moment will do
SUITE = (Path('/wt/pr-100-review'), CFG.test_cmd)  # the full suite before a review
WAITING = f'waiting for CI on {SHA1[:12]}'
# What `gh api` writes for a feature the plan of the repository does not have (#884).
PLAN = ('Upgrade to GitHub Pro or make this repository public to enable this feature. '
        '(HTTP 403)')


class CIWaitTests(unittest.TestCase):
    """PR #100 in agent:review, with local_tests = "changed" as in this repository."""

    def make(self, committed=NOW - 30, cfg=CFG, ci='none'):
        self.gh = SnapshotGH([])
        self.gh.labels[100] = {'agent:review'}
        self.gh.ci = ci
        if committed is not None:
            self.gh.committed = iso(committed)
        self.ws, self.runner, self.lines = FakeWS(), FakeRunner(raw_review()), []
        self.now = NOW
        self.cfg = cfg
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.lines.append,
                          clock=lambda: self.now)

    def step(self, d):
        """One tick, as plan() and the actions see it: the kinds of the actions run."""
        snap = d.snapshot()
        actions = plan(snap, self.cfg)
        prs = {p.number: p for p in snap.prs}
        for action in actions:
            getattr(d, f'_do_{action.kind}')(prs[action.number])
        return [a.kind for a in actions]

    def waits(self):
        return [line for line in self.lines if WAITING in line]

    def notices(self):
        return [m for _, body in self.gh.comments
                if (m := markdown.read_marker(body, 'notice')) is not None]

    def prompt(self):
        """The prompt of the latest review."""
        return self.runner.calls[-1][3]

    def test_a_head_pushed_30_seconds_ago_is_reviewed_at_once_and_ready_when_the_ci_passes(self):
        # Within the window the review starts as if the CI were pending (#271), without the
        # full suite locally; the approval waits for the CI of the same head.
        self.assertEqual(CFG.local_tests, 'changed')
        d = self.make(committed=NOW - 30)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((len(self.runner.calls), self.ws.commands), (1, []))
        self.assertIn('CI status for this commit: **pending**', self.prompt())
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertEqual(self.waits(), [f'  PR #100: {WAITING}: pushed 30 s ago, within '
                                        '[ci] grace_minutes = 5'])
        self.assertIn('  not promoted: no CI on ' + SHA1[:12]
                      + ' yet, and the approval did not see it', self.lines)
        # Still within the window a minute later, then the CI registers and runs.
        self.now += 60
        self.assertEqual(self.step(d), [])
        self.assertIn('pushed 90 s ago', self.waits()[-1])
        self.gh.ci = 'pending'
        self.assertEqual(self.step(d), [])
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(len(self.runner.calls), 1)  # no second review
        self.assertEqual(self.ws.commands, [])  # the CI passed: no local suite
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_a_head_without_ci_after_the_window_gets_the_full_suite_as_before(self):
        d = self.make(committed=NOW - 6 * 60)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.ws.commands, [SUITE])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertIn('CI status for this commit: **none**', self.prompt())
        self.assertEqual(self.waits(), [])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_the_window_ends_on_the_controlled_clock(self):
        # Reviewed within the window; once it ends without CI the full suite runs locally
        # before the promotion, not before a second review.
        d = self.make(committed=NOW - 30)
        self.assertEqual(self.step(d), ['review'])
        self.now += 269  # 299 s after the push
        self.assertEqual(self.step(d), [])
        self.assertEqual(self.ws.commands, [])
        self.now += 1    # 300 s: the window is over and no CI appeared
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.ws.commands, [SUITE])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_a_full_suite_that_fails_after_a_blind_approval_escalates(self):
        d = self.make(committed=NOW - 30)
        self.ws.tests = [False]
        self.assertEqual(self.step(d), ['review'])
        self.now += 5 * 60
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.ws.commands, [SUITE])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertNotIn((100, 'agent:ready-to-merge'), getattr(self.gh, 'label_log', {}))
        body = self.gh.comments[-1][1]
        self.assertIn('prima della promozione, fallisce', body)
        self.assertEqual(self.notices()[-1]['class'], 'tests_failed')

    def test_the_push_the_dispatcher_recorded_counts_over_the_commit_date(self):
        # A fix that pushed only an older merge commit: the commit date is old, the push new.
        d = self.make(committed=NOW - 3600)
        self.now = NOW - 30
        d._pushed(SHA1)
        self.now = NOW
        self.assertEqual(self.step(d), ['review'])
        self.assertIn('pushed 30 s ago', self.waits()[-1])
        self.assertEqual(self.ws.commands, [])
        self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_a_future_or_unreadable_commit_date_counts_from_the_first_look(self):
        for name in ('future', 'unreadable'):
            with self.subTest(name):
                d = self.make(committed=NOW + 86400)
                if name == 'unreadable':
                    def fail(sha):
                        raise GitHubError('gh api repos/o/r/commits: HTTP 502')
                    self.gh.commit_date = fail
                self.assertEqual(self.step(d), ['review'])
                self.assertIn('pushed 0 s ago', self.waits()[-1])
                self.assertEqual(self.ws.commands, [])
                self.now += 5 * 60
                self.assertEqual(self.step(d), ['apply_review'])
                self.assertEqual(self.ws.commands, [SUITE])

    def test_full_local_tests_never_wait(self):
        cfg = dataclasses.replace(CFG, local_tests='full')
        d = self.make(committed=NOW - 30, cfg=cfg)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.ws.commands, self.waits()), ([], []))

    def test_a_grace_of_zero_turns_the_window_off(self):
        cfg = dataclasses.replace(CFG, ci=config.CIPolicy(grace_minutes=0))
        d = self.make(committed=NOW, cfg=cfg)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.ws.commands, [SUITE])

    def test_required_checks_are_waited_for_then_escalated_to_the_operator(self):
        d = self.make(committed=NOW - 6 * 60)
        self.gh.required = ['Unit Tests (Python 3.12)']
        # The review runs while the required checks are awaited (#271); the merge waits.
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.waits()[-1],
                         f'  PR #100: {WAITING}: main requires Unit Tests (Python 3.12), not '
                         'reported 360 s after the push ([ci] required_timeout_minutes = 30)')
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.now += 24 * 60 - 1  # 29:59 after the push
        self.assertEqual(self.step(d), [])
        self.now += 1
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual((len(self.runner.calls), self.ws.commands), (1, []))
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        body = self.gh.comments[-1][1]
        self.assertIn('30 minuti dopo il push', body)
        self.assertIn('`Unit Tests (Python 3.12)`', body)
        # Not a class of the catalogue: critical, to the operator, never to the supervisor.
        self.assertEqual(self.notices(), [{'event': 'escalation', 'class': 'ci_missing',
                                           'critical': True, 'to': 'operator'}])

    def test_the_required_timeout_prevails_over_a_longer_grace(self):
        cfg = dataclasses.replace(CFG, ci=config.CIPolicy(grace_minutes=60,
                                                          required_timeout_minutes=30))
        d = self.make(committed=NOW - 29 * 60, cfg=cfg)
        self.gh.required = ['Unit Tests (Python 3.12)']
        self.assertEqual(self.step(d), ['review'])
        self.assertIn('within [ci] grace_minutes = 60', self.waits()[-1])
        self.now += 2 * 60  # 31 minutes after the push, still within the grace
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual((len(self.runner.calls), self.ws.commands), (1, []))
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertEqual(self.notices()[-1]['class'], 'ci_missing')
        # Without required checks the same head still waits for the whole grace.
        d = self.make(committed=NOW - 31 * 60, cfg=cfg)
        self.assertEqual(self.step(d), ['review'])
        self.assertIn('pushed 1860 s ago, within [ci] grace_minutes = 60', self.waits()[-1])
        self.now += 28 * 60
        self.assertEqual(self.step(d), [])
        self.now += 60  # 60 minutes after the push: the full suite, as before
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.ws.commands, [SUITE])

    def test_required_checks_that_appear_are_reviewed_without_local_suite(self):
        d = self.make(committed=NOW - 6 * 60)
        self.gh.required = ['Unit Tests (Python 3.12)']
        self.assertEqual(self.step(d), ['review'])
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.ws.commands, [])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_ci_that_appears_before_the_escalation_runs_stops_it(self):
        d = self.make(committed=NOW - 31 * 60)
        self.gh.required = ['Unit Tests (Python 3.12)']
        [p] = d.snapshot().prs
        self.assertEqual(p.ci_missing, ['Unit Tests (Python 3.12)'])
        self.gh.ci = 'pending'
        d._do_ci_missing(p)
        self.assertEqual((self.gh.comments, self.gh.labels[100]), ([], {'agent:review'}))

    def test_unreadable_required_checks_count_as_none(self):
        # Since #884 only the 403 of the plan counts as none: any other failure is `unread`
        # (ExpectedCITests).
        d = self.make(committed=NOW - 6 * 60)

        def fail(branch):
            raise GitHubPlanUnavailable(f'gh api repos/o/r/rules/branches/main: {PLAN}')
        self.gh.required_checks = fail
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.ws.commands, [SUITE])
        self.assertTrue(any('neither rulesets nor branch protection on main: no required check'
                            in line for line in self.lines))


class ReviewDuringCITests(unittest.TestCase):
    """The review starts with the CI of the head running; the merge waits for it (#271)."""

    make, step, prompt = CIWaitTests.make, CIWaitTests.step, CIWaitTests.prompt

    def test_with_ci_pending_the_review_runs_and_the_approval_waits_for_the_ci(self):
        d = self.make(ci='pending')
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((len(self.runner.calls), self.ws.commands), (1, []))
        self.assertIn('CI status for this commit: **pending**', self.prompt())
        self.assertIn('With `pending`\nthe outcome of the tests is not known yet', self.prompt())
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertIn('  not promoted: CI is pending', self.lines)
        [record] = [m for _, body in self.gh.comments
                    if (m := markdown.read_marker(body, 'review')) is not None]
        self.assertEqual((record['verdict'], record['ci']), ('approve', 'pending'))
        # While the CI runs, nothing more: no second review, no local suite.
        self.assertEqual(self.step(d), [])
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(len(self.runner.calls), 1)  # promoted without a second review
        self.assertEqual(self.ws.commands, [])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_an_approval_whose_ci_then_fails_goes_to_the_fix_without_merge(self):
        cfg = dataclasses.replace(CFG, merge=config.MergePolicy(mode='strict'))
        d = self.make(ci='pending', cfg=cfg)
        self.assertEqual(self.step(d), ['review'])
        self.gh.ci = 'fail'
        self.assertEqual(self.step(d), ['ci_failed'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        self.assertNotIn((100, 'agent:ready-to-merge'), getattr(self.gh, 'label_log', {}))
        self.assertEqual(getattr(self.gh, 'merged', []), [])
        self.assertEqual((len(self.runner.calls), self.ws.commands), (1, []))
        records = [m for _, body in self.gh.comments
                   if (m := markdown.read_marker(body, 'review')) is not None]
        # One head, one round (#359): the CI failure is a ci finding of the approving round,
        # whose effective verdict becomes request_changes; the approval decays.
        self.assertEqual([(r['source'], r['round'], r['verdict']) for r in records],
                         [('agent', 1, 'approve'), ('ci', 1, 'request_changes')])
        self.assertEqual(records[1]['blocking_findings'][0]['key'], '1/ci/R1-1')
        self.assertIn("fa decadere l'approvazione", records[1]['note'])
        self.assertIn('  CI failure joins round 1, voiding its approval', self.lines)
        snap = d.snapshot()
        reviews = snap.prs[0].reviews
        self.assertEqual(review.round_verdict(review.current_round(reviews)), 'request_changes')
        self.assertEqual(counted_rounds(reviews), 1)
        self.assertEqual(round_reasons(reviews, language=CFG.language),
                         [(1, 'prima review, con la CI fallita dello stesso head, che ne ha '
                              "fatto decadere l'approvazione", True)])
        self.assertEqual([f['key'] for f in open_findings(reviews)], ['1/ci/R1-1'])
        # The fix follows without a new round: it answers round 1.
        self.assertEqual([a.kind for a in plan(snap, cfg)], ['fix'])
        self.runner.outputs = [fixed()]
        d._do_fix(snap.prs[0])
        self.assertIn('CI fallita', self.prompt())
        (fix,) = [m for _, body in self.gh.comments
                  if (m := markdown.read_marker(body, 'fix')) is not None]
        self.assertEqual(fix['round'], 1)
        self.assertEqual(getattr(self.gh, 'merged', []), [])

    def test_an_approved_ready_pr_whose_ci_then_fails_joins_its_round_and_is_not_merged(self):
        # Promoted after its CI passed; the CI of the same head then fails (a re-run, say).
        cfg = dataclasses.replace(CFG, merge=config.MergePolicy(mode='strict'))
        d = self.make(ci='pending', cfg=cfg)
        self.assertEqual(self.step(d), ['review'])
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.gh.ci = 'fail'
        self.assertEqual(plan(d.snapshot(), cfg), [Action(
            'ci_failed', 100, 'CI failed after approval: it joins its round')])
        self.assertEqual(self.step(d), ['ci_failed'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        self.assertEqual(getattr(self.gh, 'merged', []), [])
        records = [m for _, body in self.gh.comments
                   if (m := markdown.read_marker(body, 'review')) is not None]
        self.assertEqual([(r['source'], r['round']) for r in records], [('agent', 1), ('ci', 1)])
        snap = d.snapshot()
        self.assertEqual(counted_rounds(snap.prs[0].reviews), 1)
        self.assertEqual([a.kind for a in plan(snap, cfg)], ['fix'])

    def changes(self, ci='pending', committed=NOW - 6 * 60, required=()):
        """PR #100 after a review that asked for changes before its CI was known."""
        d = self.make(ci=ci, committed=committed)
        self.gh.required = list(required)
        self.runner.outputs = [raw_review('request_changes', [finding('reviewer bug')]),
                               fixed()]
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        return d

    def test_changes_asked_with_ci_pending_wait_and_a_failure_joins_the_same_round(self):
        d = self.changes()
        # While the CI of the reviewed head runs, the fix does not start.
        self.assertEqual(self.step(d), [])
        self.assertEqual(len(self.runner.calls), 1)
        self.gh.ci = 'fail'
        snap = d.snapshot()
        self.assertEqual(plan(snap, self.cfg), [Action(
            'ci_failed', 100, 'CI failed after the review: it joins its round')])
        self.assertEqual(self.step(d), ['ci_failed'])
        records = [m for _, body in self.gh.comments
                   if (m := markdown.read_marker(body, 'review')) is not None]
        # One head, one round (#352): the CI failure is a ci finding of the review's round.
        self.assertEqual([(r['source'], r['round'], r['verdict']) for r in records],
                         [('agent', 1, 'request_changes'), ('ci', 1, 'request_changes')])
        self.assertEqual(records[1]['blocking_findings'][0]['key'], '1/ci/R1-1')
        self.assertIn('entra nel suo round', records[1]['note'])
        self.assertIn('  CI failure joins round 1', self.lines)
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        snap = d.snapshot()
        reviews = snap.prs[0].reviews
        self.assertEqual(counted_rounds(reviews), 1)
        self.assertEqual(round_reasons(reviews, language=CFG.language),
                         [(1, 'prima review, con la CI fallita dello stesso head', True)])
        self.assertEqual(sorted(f['owner'] for f in open_findings(reviews)),
                         ['ci', CFG.reviewer])
        # One fix, with the reviewer's finding and the CI failure, answering round 1.
        self.assertEqual([a.kind for a in plan(snap, self.cfg)], ['fix'])
        d._do_fix(snap.prs[0])
        self.assertEqual(len(self.runner.calls), 2)
        prompt = self.prompt()
        self.assertIn('reviewer bug', prompt)
        self.assertIn('CI fallita', prompt)
        (fix,) = [m for _, body in self.gh.comments
                  if (m := markdown.read_marker(body, 'fix')) is not None]
        self.assertEqual(fix['round'], 1)

    def test_changes_asked_with_ci_pending_go_to_the_fix_once_the_ci_passes(self):
        d = self.changes()
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['fix'])
        self.assertEqual(len(self.runner.calls), 2)
        self.assertNotIn('CI fallita', self.prompt())

    def test_changes_asked_within_the_window_wait_for_it(self):
        d = self.changes(ci='none', committed=NOW - 30)
        self.assertEqual(self.step(d), [])
        self.assertEqual(self.ws.commands, [])
        self.gh.ci = 'fail'
        self.assertEqual(self.step(d), ['ci_failed'])
        # Past the window without any CI, the fix starts: no local suite in its place.
        d = self.changes(ci='none', committed=NOW - 30)
        self.now += 5 * 60
        self.assertEqual(self.step(d), ['fix'])
        self.assertEqual(self.ws.commands.count(SUITE), 0)

    def conflict(self):
        """PR #100 conflicts with main from now on: GitHub runs no pull_request workflow on its
        head (#392)."""
        raw = SnapshotGH.open_prs(self.gh)
        self.gh.open_prs = lambda: [dict(r, mergeable='CONFLICTING', mergeStateStatus='DIRTY')
                                    for r in raw]

    def test_changes_on_a_conflicting_head_start_the_fix_without_waiting_for_the_ci(self):
        d = self.changes(ci='none', committed=NOW - 6 * 60, required=['Unit Tests (Python 3.12)'])
        # Without conflict the fix waits for the required checks, as before.
        self.assertEqual(self.step(d), [])
        self.assertIn(f'{WAITING}: main requires Unit Tests (Python 3.12)', self.lines[-1])
        self.assertEqual(len(self.runner.calls), 1)
        # main moved and the PR conflicts: its CI never comes, so the fix starts at once.
        self.conflict()
        waited = len(self.lines)
        self.assertEqual(self.step(d), ['fix'])
        self.assertIn(f'  PR #100: no CI expected on {SHA1[:12]}: it conflicts with main, and '
                      'GitHub runs no pull_request workflow on it', self.lines[waited:])
        self.assertFalse([line for line in self.lines[waited:] if WAITING in line])
        self.assertEqual(len(self.runner.calls), 2)
        prompt = self.prompt()
        self.assertIn('reviewer bug', prompt)  # the findings of the review, as always
        self.assertIn(f'There is no CI summary of `{SHA1[:12]}`: the head conflicts with '
                      '`main`, and GitHub runs no CI on a pull request in conflict.', prompt)
        self.assertNotIn('ci_missing', [n['class'] for n in CIWaitTests.notices(self)])

    def test_a_conflicting_head_is_never_escalated_as_ci_missing(self):
        for label in ('agent:review', 'agent:changes'):
            with self.subTest(label):
                if label == 'agent:review':
                    d = self.make(committed=NOW - 31 * 60)
                    self.gh.required = ['Unit Tests (Python 3.12)']
                else:
                    # Reviewed while the required checks were awaited, before the timeout.
                    d = self.changes(ci='none', committed=NOW - 6 * 60,
                                     required=['Unit Tests (Python 3.12)'])
                    self.now += 25 * 60
                self.conflict()
                snap = d.snapshot()
                [p] = snap.prs
                self.assertEqual((p.merge_state, p.ci_wait, p.ci_missing), ('conflict', '', []))
                kinds = [a.kind for a in plan(snap, self.cfg)]
                self.assertNotIn('ci_missing', kinds)
                self.assertEqual(kinds, ['sync'] if label == 'agent:review' else ['fix'])
        # The same head without conflict, past the timeout, is escalated as before.
        d = self.make(committed=NOW - 31 * 60)
        self.gh.required = ['Unit Tests (Python 3.12)']
        [p] = d.snapshot().prs
        self.assertEqual(p.ci_missing, ['Unit Tests (Python 3.12)'])

    def test_a_ci_failed_before_the_review_takes_the_path_of_today(self):
        d = self.make(ci='fail')
        self.assertEqual(self.step(d), ['ci_failed'])
        self.assertEqual((self.runner.calls, self.ws.commands), ([], []))
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        records = [m for _, body in self.gh.comments
                   if (m := markdown.read_marker(body, 'review')) is not None]
        self.assertEqual([(r['source'], r['round']) for r in records], [('ci', 1)])
        # A round of its own, counted, with no review to join (#352).
        self.assertNotIn('entra nel suo round', records[0]['note'])
        snap = d.snapshot()
        self.assertEqual(round_reasons(snap.prs[0].reviews, language=CFG.language),
                         [(1, 'CI fallita', True)])
        self.assertEqual([a.kind for a in plan(snap, self.cfg)], ['fix'])

    def test_no_local_full_suite_while_the_ci_runs_or_within_the_window(self):
        for ci, committed in (('pending', NOW - 6 * 60), ('none', NOW - 30)):
            with self.subTest(ci=ci):
                d = self.make(ci=ci, committed=committed)
                self.assertEqual(self.step(d), ['review'])
                self.assertEqual(self.step(d), [])
                self.assertEqual(self.ws.commands, [])
                self.assertEqual(len(self.runner.calls), 1)
                self.assertEqual(self.gh.labels[100], {'agent:review'})


class PlanTests(unittest.TestCase):
    def test_a_waiting_head_is_reviewed_and_a_missing_ci_escalates(self):
        waiting = dataclasses.replace(pr(checks='none'), ci_wait=f'{WAITING}: pushed 30 s ago')
        self.assertEqual(plan(SimpleNamespace(prs=[waiting], ready_issues=[], working_issues=[],
                                              supervised=[], conclaves=[], advisories=[], authorizations=[]), CFG),
                         [Action('review', 100, 'CI pending: the merge waits for it')])
        # A recorded approval of the head waits for its CI (#271), as with CI pending.
        approval = norm(raw_review())
        for checks, wait in (('none', 'waiting'), ('pending', '')):
            approved = dataclasses.replace(pr(checks=checks, reviews=[approval]), ci_wait=wait)
            self.assertEqual(plan(SimpleNamespace(prs=[approved], ready_issues=[],
                                                  working_issues=[], supervised=[],
                                                  conclaves=[], advisories=[], authorizations=[]), CFG), [])
        # Changes asked before the CI was known (#271): the fix waits for the CI of the head,
        # also for a re-run of #200; a failure joins the round (#352), then the same fix.
        seen = norm(raw_review('request_changes', [finding()]))
        blind = dict(seen, ci='pending')
        cases = (('pending', '', False, []), ('none', 'waiting', False, []),
                 ('fail', '', True, []), ('fail', '', False, ['ci_failed']),
                 ('pass', '', False, ['fix']), ('none', '', False, ['fix']))
        for checks, wait, rerun, kinds in cases:
            with self.subTest(checks=checks, wait=wait, rerun=rerun):
                waiting = dataclasses.replace(pr(checks=checks, reviews=[blind],
                                                 labels={'agent:changes'}),
                                              ci_wait=wait, rerun_waiting=rerun)
                self.assertEqual([a.kind for a in plan(SimpleNamespace(
                    prs=[waiting], ready_issues=[], working_issues=[], supervised=[],
                    conclaves=[], advisories=[], authorizations=[]), CFG)], kinds)
        # A review that saw its CI goes to the fix at once, as before.
        known = pr(checks='pending', reviews=[seen], labels={'agent:changes'})
        self.assertEqual([a.kind for a in plan(SimpleNamespace(
            prs=[known], ready_issues=[], working_issues=[], supervised=[], conclaves=[],
            advisories=[], authorizations=[]), CFG)], ['fix'])
        missing = dataclasses.replace(pr(checks='none'), ci_missing=['unittest'])
        self.assertEqual(plan(SimpleNamespace(prs=[missing], ready_issues=[], working_issues=[],
                                              supervised=[], conclaves=[], advisories=[], authorizations=[]), CFG),
                         [Action('ci_missing', 100, 'expected CI missing: unittest')])

    def plan_of(self, p, cfg=CFG):
        return plan(SimpleNamespace(prs=[p], ready_issues=[], working_issues=[], supervised=[],
                                    conclaves=[], advisories=[], authorizations=[]), cfg)

    def test_one_head_one_round(self):
        """#352: a CI failure on the head of a round that asked for changes joins that round,
        and takes no round of the limit; before any review of the head it is a round of its
        own, as before."""
        last = dataclasses.replace(CFG, max_review_rounds=1)
        changes = dict(norm(raw_review('request_changes', [finding()])), ci='pending')
        joins = Action('ci_failed', 100, 'CI failed after the review: it joins its round')
        failed = pr(checks='fail', reviews=[changes], labels={'agent:changes'})
        self.assertEqual(ci_joins_round(failed), [changes])
        for cfg in (CFG, last):
            with self.subTest(max_review_rounds=cfg.max_review_rounds):
                # No round of the limit: never round_limit, also with no round left.
                self.assertEqual(self.plan_of(failed, cfg), [joins])
        # Once joined, the round goes to the one fix: no second CI record.
        ci = review.ci_failure_review(failed_checks=['Unit Tests'], log_tail='boom',
                                      previous_open=[], round_no=1, max_rounds=3,
                                      head_sha=SHA1)
        joined = pr(checks='fail', reviews=[changes, ci], labels={'agent:changes'})
        self.assertEqual(ci_joins_round(joined), [])
        self.assertEqual(self.plan_of(joined), [Action('fix', 100)])
        # A round answered by a fix, voided by a rereview or on another head takes nothing.
        answered = dataclasses.replace(failed, fixes=[{'round': 1, 'head_sha': SHA1,
                                                       'responses': []}])
        for other in (answered, dataclasses.replace(failed, rereview=True),
                      pr(checks='fail', reviews=[changes], head=SHA2)):
            self.assertEqual(ci_joins_round(other), [])
        # Before any review of the head the failure is a round of its own, as before.
        self.assertEqual(ci_joins_round(pr(checks='fail')), [])
        self.assertEqual(self.plan_of(pr(checks='fail')), [Action('ci_failed', 100)])
        self.assertEqual(self.plan_of(pr(checks='fail'), last), [Action('ci_failed', 100)])
        spent = dataclasses.replace(CFG, max_review_rounds=0)
        self.assertEqual(self.plan_of(pr(checks='fail'), spent), [Action('round_limit', 100)])
        # On a head the latest round did not review, the same.
        other = pr(checks='fail', reviews=[dict(norm(raw_review()), head_sha=SHA2)])
        self.assertEqual(ci_joins_round(other), [])
        self.assertEqual(self.plan_of(other), [Action('ci_failed', 100)])
        self.assertEqual(self.plan_of(other, last), [Action('round_limit', 100)])

    def test_one_head_one_round_after_an_approval(self):
        """#359: a CI failure on the head a round approved joins that round, waiting for the CI
        or already ready to merge, and takes no round of the limit."""
        last = dataclasses.replace(CFG, max_review_rounds=1)
        approval = dict(norm(raw_review()), ci='pending')
        approved = pr(checks='fail', reviews=[approval])
        self.assertEqual(ci_joins_round(approved), [approval])
        ready = dataclasses.replace(approved, labels={'agent:ready-to-merge'},
                                    merge_mode='strict')
        for cfg in (CFG, last):
            with self.subTest(max_review_rounds=cfg.max_review_rounds):
                self.assertEqual(self.plan_of(approved, cfg), [Action(
                    'ci_failed', 100, 'CI failed after the approval: it joins its round')])
                self.assertEqual(self.plan_of(ready, cfg), [Action(
                    'ci_failed', 100, 'CI failed after approval: it joins its round')])
        # The #351 case: round 3 of 4 approved, its CI failed. The failure no longer spends
        # round 4 before any fix: it joins round 3, which counts once.
        four = dataclasses.replace(CFG, max_review_rounds=4)
        earlier = [dict(norm(raw_review(), round_no=n), head_sha=SHA2) for n in (1, 2)]
        third = dict(norm(raw_review(), round_no=3), ci='pending')
        p351 = pr(checks='fail', reviews=earlier + [third])
        self.assertEqual(ci_joins_round(p351), [third])
        self.assertEqual([a.kind for a in self.plan_of(p351, four)], ['ci_failed'])
        ci = review.ci_failure_review(failed_checks=['Unit Tests'], log_tail='boom',
                                      previous_open=[], round_no=3, max_rounds=4,
                                      head_sha=SHA1)
        joined = dataclasses.replace(p351, reviews=earlier + [third, ci],
                                     labels={'agent:changes'})
        self.assertEqual(counted_rounds(joined.reviews), 3)
        self.assertEqual(review.round_verdict(review.current_round(joined.reviews)),
                         'request_changes')
        self.assertEqual(round_reasons(joined.reviews, language=CFG.language)[-1],
                         (3, 'review di un nuovo head, con la CI fallita dello stesso head, '
                             "che ne ha fatto decadere l'approvazione", True))
        self.assertEqual(self.plan_of(joined, four), [Action('fix', 100)])
        # The merge never starts with the CI failed, the round holding an approval or not.
        ci1 = review.ci_failure_review(failed_checks=['Unit Tests'], log_tail='boom',
                                       previous_open=[], round_no=1, max_rounds=3,
                                       head_sha=SHA1)
        for labels in ({'agent:review'}, {'agent:ready-to-merge'}):
            for reviews in ([approval], [approval, ci1]):
                p = dataclasses.replace(approved, labels=labels, reviews=reviews,
                                        merge_mode='strict', mergeable='MERGEABLE',
                                        merge_status='CLEAN')
                with self.subTest(labels=labels, records=len(reviews)):
                    kinds = [a.kind for a in self.plan_of(p)]
                    self.assertNotIn('merge', kinds)
                    self.assertNotIn('operator_merge', kinds)
        # An approval the base revoked (stale receipt, #252), or without a receipt, is
        # already void: the failure is a round of its own, as before.
        for void in (dataclasses.replace(approved, stale_receipt=True),
                     pr(checks='fail', reviews=[dict(approval, receipt=None)])):
            self.assertEqual(ci_joins_round(void), [])
            self.assertEqual(self.plan_of(void), [Action('ci_failed', 100)])
            self.assertEqual(self.plan_of(void, last), [Action('round_limit', 100)])

    def test_a_needs_operator_round_keeps_its_escalation_after_a_ci_failure(self):
        """#359: a needs_operator verdict keeps precedence: a CI failure on its head joins
        nothing, and the recorded verdict sends the PR to the operator."""
        needs = norm(raw_review('needs_operator', human='decisione di prodotto'))
        for checks in ('fail', 'pass'):
            with self.subTest(checks=checks):
                p = pr(checks=checks, reviews=[needs])
                self.assertEqual(ci_joins_round(p), [])
                self.assertEqual(self.plan_of(p), [Action('apply_review', 100,
                                                          'verdict already recorded')])
        # Also with an approval of another reviewer in the round.
        mixed = pr(checks='fail', reviews=[norm(raw_review()), dict(needs, reviewer='other')])
        self.assertEqual(ci_joins_round(mixed), [])


class ConfigTests(unittest.TestCase):
    def data(self):
        return devloop_project.data()

    def test_defaults_and_values(self):
        self.assertEqual(config.CIPolicy(), config.CIPolicy(5, 30))
        self.assertEqual(devloop_project.load().ci, config.CIPolicy(5, 30))
        data = self.data()
        data.pop('ci')
        self.assertEqual(config.parse_config(data).ci, config.CIPolicy(5, 30))
        data['ci'] = {'grace_minutes': 0, 'required_timeout_minutes': 60}
        self.assertEqual(config.parse_config(data).ci, config.CIPolicy(0, 60))

    def test_invalid_values_and_unknown_keys_stop_devloop(self):
        bad = [{'grace_minutes': -1}, {'grace_minutes': 1.5}, {'grace_minutes': '5'},
               {'grace_minutes': True}, {'required_timeout_minutes': 0},
               {'timeout': 3}, 'yes']
        for table in bad:
            with self.subTest(table=table), self.assertRaises(config.ConfigError):
                config.parse_config(dict(self.data(), ci=table))

    def test_the_local_overlay_may_set_them(self):
        data = config.apply_overlay(self.data(), {'ci': {'grace_minutes': 2}})
        self.assertEqual(config.parse_config(data).ci, config.CIPolicy(2, 30))
        with self.assertRaises(config.ConfigError):
            config.apply_overlay(self.data(), {'ci': {'other': 1}})


WORKFLOW = {'.github/workflows/test.yml': 'name: Test\non:\n  pull_request:\n    branches: [ main ]\n'
                                          'jobs:\n  t:\n    runs-on: ubuntu-latest\n'}


class ExpectedCITests(unittest.TestCase):
    """One rule for promotion and merge (#788): a head without CI is pending when its CI is
    expected, else its CI is absent, and devloop merges it."""

    make, step = CIWaitTests.make, CIWaitTests.step

    def auto(self, committed=NOW - 6 * 60, local_tests='changed'):
        return self.make(committed=committed, cfg=dataclasses.replace(
            CFG, local_tests=local_tests, merge=config.MergePolicy(mode='auto')))

    def merged(self):
        return getattr(self.gh, 'merged', [])

    def test_a_ready_pr_without_ci_and_without_ci_expected_is_merged(self):
        # Promoted with CI none, as before: the merge applies the same rule and merges it.
        d = self.auto()
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.ws.commands, [SUITE])  # no CI expected: the local suite, as before
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(self.step(d), ['merge'])
        self.assertEqual(self.merged(), [(100, SHA1)])

    def test_a_pr_whose_expected_ci_never_started_waits_then_goes_to_the_operator(self):
        # The incident of #788: a workflow runs on pull_request, but the CI of the head never
        # started. No local suite in its place, no promotion, then ci_missing.
        d = self.auto()
        self.ws.workflows = dict(WORKFLOW)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.ws.commands, [])
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertIn(f'  PR #100: {WAITING}: the workflows `.github/workflows/test.yml` run on '
                      '`pull_request` towards `main`, not reported 360 s after the push ([ci] '
                      'required_timeout_minutes = 30)', self.lines)
        self.now += 24 * 60 - 1
        self.assertEqual(self.step(d), [])
        self.now += 1
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        body = self.gh.comments[-1][1]
        self.assertIn('i workflow `.github/workflows/test.yml` girano su `pull_request` verso '
                      '`main`', body)
        self.assertIn('i test locali non la sostituiscono', body)
        self.assertEqual(CIWaitTests.notices(self)[-1], {
            'event': 'escalation', 'class': 'ci_missing', 'critical': True, 'to': 'operator'})
        self.assertEqual(self.merged(), [])

    def test_the_ci_that_appears_is_waited_for_and_then_merged(self):
        d = self.auto()
        self.ws.workflows = dict(WORKFLOW)
        self.assertEqual(self.step(d), ['review'])
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.step(d), ['merge'])
        self.assertEqual(self.merged(), [(100, SHA1)])
        self.assertEqual((len(self.runner.calls), self.ws.commands), (1, []))

    def test_a_ready_pr_whose_ci_is_expected_goes_back_to_review(self):
        # PR 108 of the incident: promoted with CI none before the rule; its CI is expected.
        d = self.auto()
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.ws.workflows = dict(WORKFLOW)
        snap = d.snapshot()
        self.assertEqual(plan(snap, self.cfg), [Action(
            'revoke', 100, 'no CI on the approved commit, but one is expected')])
        self.assertIn(f'  PR #100: no CI on {SHA1[:12]}, but one is expected: the workflows '
                      '`.github/workflows/test.yml` run on `pull_request` towards `main`',
                      self.lines)
        d._do_revoke(snap.prs[0])
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertIn('Sul commit approvato', self.gh.comments[-1][1])
        # In review the approval waits for the CI, then the PR goes to the operator.
        self.assertEqual(self.step(d), [])
        self.now += 24 * 60
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual(self.merged(), [])

    def test_the_merge_reads_the_rule_again(self):
        d = self.auto()
        self.assertEqual(self.step(d), ['review'])
        [p] = d.snapshot().prs
        self.ws.workflows = dict(WORKFLOW)
        d._do_merge(p)
        self.assertEqual(self.merged(), [])
        self.assertIn(f'  not merged: CI is none on {SHA1[:12]}, but one is expected: the '
                      'workflows `.github/workflows/test.yml` run on `pull_request` towards '
                      '`main`', self.lines)

    def test_an_earlier_head_with_ci_makes_it_expected(self):
        d = self.auto()
        self.gh.commits = [SHA2, SHA1]
        self.gh.checks = lambda sha: ('pass' if sha == SHA2 else self.gh.ci, [], [])
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.ws.commands, self.gh.labels[100]), ([], {'agent:review'}))
        self.assertIn(f'an earlier head of this PR, `{SHA2[:12]}`, had checks or statuses',
                      '\n'.join(self.lines))

    def test_the_ci_of_an_earlier_head_that_appears_late_holds_the_merge(self):
        # The earlier head had no CI when the promotion read it, as in a delay of GitHub; its
        # checks appear before the merge, which reads it again (#788).
        d = self.auto()
        self.gh.commits = [SHA2, SHA1]
        earlier = {SHA2: 'none'}
        self.gh.checks = lambda sha: (earlier.get(sha, self.gh.ci), [], [])
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        earlier[SHA2] = 'pass'
        self.step(d)
        self.assertEqual(self.merged(), [])
        self.assertIn(f'  not merged: CI is none on {SHA1[:12]}, but one is expected: an '
                      f'earlier head of this PR, `{SHA2[:12]}`, had checks or statuses',
                      self.lines)
        self.assertEqual(self.step(d), ['revoke'])
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertEqual(self.merged(), [])

    def test_a_workflow_with_a_yaml_anchor_holds_promotion_and_merge(self):
        # ``on: &events [...]`` is valid for GitHub: not read, the CI counts as expected.
        d = self.auto()
        self.ws.workflows = {'.github/workflows/test.yml':
                             'name: Test\non: &events [push, pull_request]\njobs: {}\n'}
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.ws.commands, self.gh.labels[100]), ([], {'agent:review'}))
        self.assertTrue(any('could not be read' in line and '&events' in line
                            for line in self.lines))
        self.assertEqual(self.step(d), [])
        self.assertEqual(self.merged(), [])

    def test_a_negated_pattern_of_branches_ignore_holds_promotion_and_merge(self):
        # `branches-ignore: ['**', '!main']` ignores every branch but `main`: the CI is expected.
        d = self.auto()
        self.ws.workflows = {'.github/workflows/test.yml':
                             "name: Test\non:\n  pull_request:\n    branches-ignore:\n"
                             "      - '**'\n      - '!main'\njobs: {}\n"}
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.ws.commands, self.gh.labels[100]), ([], {'agent:review'}))
        self.assertTrue(any('`.github/workflows/test.yml` run on `pull_request` towards `main`'
                            in line for line in self.lines))
        self.assertEqual(self.step(d), [])
        self.assertEqual(self.merged(), [])

    def test_evidence_that_cannot_be_read_makes_it_expected(self):
        for what in ('workflows', 'commits'):
            with self.subTest(what=what):
                d = self.auto()
                if what == 'workflows':
                    self.ws.workflows = WorkspaceError('git ls-tree: bad object')
                else:
                    def fail(number):
                        raise GitHubError('HTTP 502')
                    self.gh.pr_commits = fail
                self.assertEqual(self.step(d), ['review'])
                self.assertEqual((self.ws.commands, self.gh.labels[100]),
                                 ([], {'agent:review'}))
                self.assertTrue(any('could not be read' in line for line in self.lines))

    def required_fail(self, error):
        """``required_checks`` raises ``error``; returns the list of its calls."""
        calls = []

        def fail(branch):
            calls.append(branch)
            raise error
        self.gh.required_checks = fail
        return calls

    def test_the_403_of_the_plan_counts_as_no_required_check(self):
        # A private repository on the free plan (#884): the answer is the same at every call,
        # and the PR goes on with the other evidence.
        d = self.auto()
        calls = self.required_fail(
            GitHubPlanUnavailable(f'gh api repos/o/r/rules/branches/main: {PLAN}'))
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.ws.commands, [SUITE])  # no CI expected: the local suite
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(self.step(d), ['merge'])
        self.assertEqual(self.merged(), [(100, SHA1)])
        # Read once, without retry: not at the later ticks, nor for another head.
        self.assertEqual(calls, ['main'])
        self.assertEqual(d._ci_expected(100, 'f' * 40), ())
        self.assertEqual(calls, ['main'])
        # Written to the log once, not at each read.
        self.assertEqual(len([line for line in self.lines if 'plan' in line]), 1)
        self.assertIn('  the plan of the repository has neither rulesets nor branch protection '
                      'on main: no required check, not read again', self.lines)
        # The other evidence is still read.
        d = self.auto()
        self.required_fail(GitHubPlanUnavailable(PLAN))
        self.ws.workflows = dict(WORKFLOW)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.ws.commands, self.gh.labels[100]), ([], {'agent:review'}))
        self.assertTrue(any('the workflows `.github/workflows/test.yml` run on' in line
                            for line in self.lines))

    def test_a_5xx_or_a_timeout_of_the_required_checks_hold_the_promotion(self):
        for error in ('gh api repos/o/r/rules/branches/main: HTTP 502 Bad Gateway (HTTP 502)',
                      'gh api repos/o/r/rules/branches/main: timed out after 30s'):
            with self.subTest(error=error):
                d = self.auto()
                calls = self.required_fail(GitHubError(error))
                self.assertEqual(self.step(d), ['review'])
                self.assertEqual((self.ws.commands, self.gh.labels[100]),
                                 ([], {'agent:review'}))
                [p] = d.snapshot().prs
                self.assertEqual(p.ci_expected[0], 'unread')
                self.assertIn('checks required by main', p.ci_expected[1][0])
                self.assertTrue(any('could not be read' in line and error[-20:] in line
                                    for line in self.lines))
                # Read again at the next tick; no promotion, no merge.
                before = len(calls)
                self.assertEqual(self.step(d), [])
                self.assertGreater(len(calls), before)
                self.assertEqual(self.merged(), [])

    def test_a_403_of_the_permissions_counts_as_unread(self):
        d = self.auto()
        reason = ('gh api repos/o/r/rules/branches/main: Resource not accessible by '
                  'integration (HTTP 403)')
        self.required_fail(GitHubError(reason))
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.ws.commands, self.gh.labels[100]), ([], {'agent:review'}))
        self.assertTrue(any('Resource not accessible by integration' in line
                            for line in self.lines))
        self.assertEqual(self.step(d), [])
        self.assertEqual(self.merged(), [])

    def test_local_tests_full_do_not_replace_an_expected_ci(self):
        d = self.auto(committed=NOW - 30, local_tests='full')
        self.ws.workflows = dict(WORKFLOW)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.now += 30 * 60
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})

    def test_level_zero_is_not_promoted_while_the_ci_is_expected(self):
        d = self.auto()
        self.ws.workflows = dict(WORKFLOW)
        receipt = d._receipt(d.snapshot().prs[0])
        d._promote_zero(d.snapshot().prs[0], receipt)
        self.assertIn(f'  not promoted: no CI on {SHA1[:12]} yet, but one is expected: the '
                      'workflows `.github/workflows/test.yml` run on `pull_request` towards '
                      '`main`', self.lines)
        self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_plan_merges_a_ready_pr_only_with_its_ci_absent(self):
        approval = norm(raw_review())
        cfg = dataclasses.replace(CFG, merge=config.MergePolicy(mode='auto'))
        for expected, kinds in (((), ['merge']), (('workflows', ['t.yml']), ['revoke']),
                                (None, [])):
            with self.subTest(expected=expected):
                ready = dataclasses.replace(
                    pr(checks='none', reviews=[approval], labels={'agent:ready-to-merge'}),
                    ci_expected=expected, merge_mode='auto', mergeable='MERGEABLE',
                    merge_status='CLEAN')
                self.assertEqual([a.kind for a in plan(SimpleNamespace(
                    prs=[ready], ready_issues=[], working_issues=[], supervised=[],
                    conclaves=[], advisories=[], authorizations=[]), cfg)], kinds)


class AdapterTests(unittest.TestCase):
    def make(self, outputs):
        self.calls = []

        def run(argv, **kw):
            self.calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=outputs.pop(0), stderr='')
        return GitHub('o/r', run=run)

    def test_the_commit_date(self):
        gh = self.make([json.dumps({'date': '2026-11-17T11:50:20Z'})])
        self.assertEqual(gh.commit_date(SHA1), '2026-11-17T11:50:20Z')
        self.assertEqual(self.calls, [['gh', 'api', f'repos/o/r/commits/{SHA1}', '--jq',
                                       '{date: .commit.committer.date}']])

    def test_the_required_checks_of_rulesets_and_branch_protection(self):
        rules = '\n'.join(json.dumps({'context': c}) for c in ('unittest', 'lint'))
        gh = self.make([rules, json.dumps({'contexts': ['lint', 'legacy']})])
        self.assertEqual(gh.required_checks('main'), ['legacy', 'lint', 'unittest'])
        self.assertEqual([argv[:4] for argv in self.calls],
                         [['gh', 'api', '--paginate', 'repos/o/r/rules/branches/main?per_page=100'],
                          ['gh', 'api', 'repos/o/r/branches/main', '--jq']])
        gh = self.make(['', json.dumps({'contexts': None})])
        self.assertEqual(gh.required_checks('main'), [])

    def answers(self, outputs):
        """A ``GitHub`` whose `gh` answers each ``(returncode, stdout, stderr)`` in turn."""
        def run(argv, **kw):
            code, stdout, stderr = outputs.pop(0)
            return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)
        return GitHub('o/r', run=run, sleep=lambda seconds: None)

    def test_the_403_of_the_plan_is_told_from_the_other_errors(self):
        # #884: the plan refuses both sources of a private repository on the free plan.
        gh = self.answers([(1, '', f'gh: {PLAN}\n'), (1, '', f'gh: {PLAN}\n')])
        with self.assertRaises(GitHubPlanUnavailable):
            gh.required_checks('main')
        # One source refused by the plan, the other requires checks: they count.
        gh = self.answers([(1, '', f'gh: {PLAN}\n'), (0, json.dumps({'contexts': ['lint']}), '')])
        self.assertEqual(gh.required_checks('main'), ['lint'])
        gh = self.answers([(1, '', f'gh: {PLAN}\n'), (0, json.dumps({'contexts': None}), '')])
        with self.assertRaises(GitHubPlanUnavailable):
            gh.required_checks('main')
        # A 403 of the permissions, a 5xx: errors, not the plan, and never swallowed. A 5xx
        # fails at each of the three attempts of a read (#1081).
        for stderr, attempts in (('gh: Resource not accessible by integration (HTTP 403)\n', 1),
                                 ('gh: Server Error (HTTP 502)\n', 3),
                                 (f'gh: {PLAN[:-len(" (HTTP 403)")]} (HTTP 404)\n', 1)):
            with self.subTest(stderr=stderr):
                gh = self.answers([(1, '', stderr)] * attempts)
                with self.assertRaises(GitHubError) as caught:
                    gh.required_checks('main')
                self.assertNotIsInstance(caught.exception, GitHubPlanUnavailable)
        gh = self.answers([(0, '', '')] + [(1, '', 'gh: Server Error (HTTP 500)\n')] * 3)
        with self.assertRaises(GitHubError) as caught:
            gh.required_checks('main')
        self.assertNotIsInstance(caught.exception, GitHubPlanUnavailable)

    def test_the_commits_of_a_pr(self):
        gh = self.make([f'{{"sha": "{SHA2}"}}\n{{"sha": "{SHA1}"}}\n'])
        self.assertEqual(gh.pr_commits(100), [SHA2, SHA1])
        self.assertEqual(self.calls, [['gh', 'api', '--paginate',
                                       'repos/o/r/pulls/100/commits?per_page=100', '--jq',
                                       '.[] | {sha}']])


if __name__ == '__main__':
    unittest.main()
