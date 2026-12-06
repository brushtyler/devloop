"""The final part of the CI, run by the dispatcher with ``workflow_dispatch`` only on the head
that meets the conditions of its promotion, once per head (#882, ``[ci] final_workflow``)."""

import dataclasses
import tempfile
import unittest
from types import SimpleNamespace

from devloop import config, markdown
from devloop.dispatcher import Dispatcher
from devloop.github import GitHub, GitHubError, GitHubNotFound, workflow_run_state
from devloop.journal import TurnJournal
from devloop.ledger import Ledger
from devloop.planning import Action, plan

from helpers import devloop_project
from helpers.devloop_fakes import SHA1
from test_devloop import CFG, FakeRunner, FakeWS, pr, raw_review
from test_devloop_ledger import LedgerGH, SnapLedgerGH
from test_devloop_merge import MERGE, STRICT, Identities, MergeGH
from test_devloop_zero import SUCCESS, ZCFG, ZERO_LABELS, changes

WORKFLOW = 'final.yml'
NOW = 1_795_000_000.0
FINAL = dataclasses.replace(CFG, ci=config.CIPolicy(final_workflow=WORKFLOW))
# The round CI of the head, passed.
ROUND = [{'name': 'Unit Tests (Python 3.12)', 'bucket': 'pass', 'link': None,
          'conclusion': 'success', 'run_id': None, 'duration_s': 60}]


def run(status='completed', conclusion='success', id_=7):
    return {'id': id_, 'status': status, 'conclusion': conclusion,
            'html_url': f'https://github.com/o/r/actions/runs/{id_}'}


class Reads:
    """Counts the reads of the runs of the final part, besides recording the dispatches."""

    def workflow_dispatch_runs(self, workflow, sha):
        self.run_reads = getattr(self, 'run_reads', 0) + 1
        return super().workflow_dispatch_runs(workflow, sha)


class FinalGH(Reads, SnapLedgerGH):
    """PR #100 in agent:review at SHA1, its round CI passed, with comment ids for the ledger."""

    def __init__(self):
        super().__init__()
        self.labels[100] = {'agent:review'}
        self.details = list(ROUND)
        self.dispatch_runs = {}


class FinalMergeGH(Reads, MergeGH):
    def __init__(self):
        super().__init__()
        self.dispatch_runs = {}


def reviews(gh):
    return [r for _, body in gh.comments if (r := markdown.read_marker(body, 'review'))]


class ConfigTests(unittest.TestCase):
    def test_off_by_default_and_parsed(self):
        self.assertEqual(devloop_project.load().ci.final_workflow, '')
        self.assertEqual(config.parse_ci({}).final_workflow, '')
        self.assertEqual(config.parse_ci({'final_workflow': 'final.yml'}).final_workflow,
                         'final.yml')
        self.assertEqual(config.parse_ci({'final_workflow': ''}).final_workflow, '')
        for value in ('.github/workflows/final.yml', 'final', 'a b.yml', 3, ['final.yml']):
            with self.subTest(value=value):
                with self.assertRaisesRegex(config.ConfigError, 'ci.final_workflow'):
                    config.parse_ci({'final_workflow': value})

    def test_a_key_of_the_overlay(self):
        data = dict(devloop_project.data(), ci={'final_workflow': 'final.yml'})
        self.assertEqual(config.parse_config(data).ci.final_workflow, 'final.yml')


class AdapterTests(unittest.TestCase):
    def test_dispatch_and_runs_use_the_rest_api(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            out = '{"id":7,"status":"queued","conclusion":null,"html_url":"u"}\n'
            return SimpleNamespace(returncode=0, stdout=out if 'runs?' in argv[3] else '',
                                   stderr='')
        gh = GitHub('o/r', run=fake_run)
        gh.dispatch_workflow('final.yml', 'agent/issue-7')
        self.assertEqual(calls[-1], ['gh', 'api', '-X', 'POST',
                                     'repos/o/r/actions/workflows/final.yml/dispatches',
                                     '-f', 'ref=agent/issue-7'])
        self.assertEqual(gh.workflow_dispatch_runs('final.yml', SHA1),
                         [{'id': 7, 'status': 'queued', 'conclusion': None, 'html_url': 'u'}])
        self.assertIn(f'repos/o/r/actions/workflows/final.yml/runs?head_sha={SHA1}'
                      '&event=workflow_dispatch&per_page=100', calls[-1])

    def test_the_state_of_the_latest_run(self):
        self.assertEqual(workflow_run_state([]), ('none', None))
        self.assertEqual(workflow_run_state([run('in_progress', None)])[0], 'pending')
        self.assertEqual(workflow_run_state([run()])[0], 'pass')
        for conclusion in ('failure', 'cancelled', 'timed_out', 'startup_failure'):
            self.assertEqual(workflow_run_state([run(conclusion=conclusion)])[0], 'fail')
        # The most recent run counts.
        self.assertEqual(workflow_run_state([run(conclusion='failure', id_=9), run(id_=8)]),
                         ('fail', run(conclusion='failure', id_=9)))


class JournalTests(unittest.TestCase):
    def test_one_intent_per_repository_pr_workflow_and_head_that_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as state:
            journal = TurnJournal(state)
            intent, new = journal.record_final_ci('o/r', 100, WORKFLOW, SHA1, NOW)
            self.assertTrue(new)
            self.assertEqual((intent['number'], intent['head'], intent['since']),
                             (100, SHA1, NOW))
            again = TurnJournal(state)  # a new dispatcher
            self.assertEqual(again.record_final_ci('o/r', 100, WORKFLOW, SHA1, NOW + 60),
                             (intent, False))
            for other in (('o/x', 100, WORKFLOW, SHA1), ('o/r', 101, WORKFLOW, SHA1),
                          ('o/r', 100, 'other.yml', SHA1), ('o/r', 100, WORKFLOW, 'b' * 40)):
                with self.subTest(other=other):
                    self.assertIsNone(again.final_ci(*other))

    def test_a_read_only_journal_records_nothing(self):
        with tempfile.TemporaryDirectory() as state:
            with self.assertRaises(GitHubError):
                TurnJournal(state, read_only=True).record_final_ci('o/r', 100, WORKFLOW, SHA1,
                                                                   NOW)


class FinalCITests(unittest.TestCase):
    """PR #100 in agent:review, approved by its reviewer on a head whose round CI passed."""

    def make(self, cfg=FINAL, ledger=True):
        self.gh = FinalGH()
        self.ws, self.runner, self.lines = FakeWS(), FakeRunner(raw_review()), []
        self.now, self.cfg = NOW, cfg
        self.ledger = Ledger(self.gh, clock=lambda: self.now) if ledger else None
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.lines.append,
                          clock=lambda: self.now, ledger=self.ledger)

    def step(self, d):
        """One tick, as plan() and the actions see it: the kinds of the actions run."""
        snap = d.snapshot()
        actions = plan(snap, self.cfg)
        prs = {p.number: p for p in snap.prs}
        for action in actions:
            getattr(d, f'_do_{action.kind}')(prs[action.number])
        return [a.kind for a in actions]

    def dispatches(self):
        return getattr(self.gh, 'dispatches', [])

    def test_without_the_key_the_approval_is_promoted_as_before(self):
        d = self.make(CFG)
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(self.dispatches(), [])
        self.assertEqual(getattr(self.gh, 'run_reads', 0), 0)
        # Ready, nothing is read nor revoked for a final part: the merge is the operator's, as
        # [merge] is off.
        self.assertEqual(self.step(d), ['operator_merge'])
        self.assertEqual(getattr(self.gh, 'run_reads', 0), 0)

    def test_the_approval_dispatches_once_per_head_and_the_promotion_waits_for_it(self):
        d = self.make()
        # The quorum approves: instead of the promotion, the final part is dispatched.
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(self.dispatches(), [(WORKFLOW, 'agent/issue-7')])
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertIn('  not promoted: final CI final.yml dispatched on agent/issue-7 at '
                      f'{SHA1[:12]}; the promotion waits for it', self.lines)
        intent = self.ledger.journal.final_ci(CFG.repo, 100, WORKFLOW, SHA1)
        self.assertEqual((intent['since'], intent['head']), (NOW, SHA1))
        # Dispatched, no run yet: pending, the approval waits as with a CI pending.
        self.now += 60
        self.assertEqual(self.step(d), [])
        # The run starts, then passes: the recorded approval is promoted, without a new
        # review and without a second dispatch.
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run('in_progress', None)]
        self.assertEqual(self.step(d), [])
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run()]
        self.assertEqual(self.step(d), ['apply_review'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.dispatches(), [(WORKFLOW, 'agent/issue-7')])
        # Ready, with its final part passed: not revoked, the merge is the operator's.
        self.assertEqual(self.step(d), ['operator_merge'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge', 'agent:needs-operator'})

    def test_a_dispatch_with_an_unknown_outcome_is_not_sent_again(self):
        d = self.make()
        self.gh.dispatch_error = GitHubError('gh api: timed out after 300s')
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(len(self.dispatches()), 1)
        self.assertTrue(any('outcome is unknown, and it is not sent again' in line
                            for line in self.lines))
        # The next ticks reconcile the runs on the head: no second POST, even after a restart
        # of the dispatcher with the same journal.
        self.gh.dispatch_error = None
        self.assertEqual(self.step(d), [])
        d2 = Dispatcher(FINAL, self.gh, self.ws, self.runner, log=self.lines.append,
                        clock=lambda: self.now, ledger=self.ledger)
        self.assertEqual(self.step(d2), [])
        self.assertEqual(len(self.dispatches()), 1)
        # The POST had taken effect: its run passes, and the approval is promoted.
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run()]
        self.assertEqual(self.step(d2), ['apply_review'])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertEqual(len(self.dispatches()), 1)

    def test_a_run_missing_after_the_timeout_escalates_ci_missing(self):
        d = self.make()
        self.assertEqual(self.step(d), ['review'])
        self.now += 30 * 60 - 1
        self.assertEqual(self.step(d), [])
        self.now += 1
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        body = self.gh.comments[-1][1]
        self.assertIn('`final.yml`', body)
        self.assertIn('30 minuti dopo l\'avvio', body)
        self.assertEqual(len(self.dispatches()), 1)

    def test_a_failed_final_part_is_a_ci_finding(self):
        d = self.make()
        self.assertEqual(self.step(d), ['review'])
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run(conclusion='failure')]
        self.assertEqual(self.step(d), ['ci_failed'])
        approval, ci = reviews(self.gh)
        # It joins the round that approved the head, and voids its approval (#359).
        self.assertEqual((ci['source'], ci['reviewer'], ci['round'], ci['verdict']),
                         ('ci', 'ci', approval['round'], 'request_changes'))
        [blocking] = ci['blocking_findings']
        self.assertIn(WORKFLOW, blocking['title'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        self.assertNotIn('agent:ready-to-merge', self.gh.labels[100])
        self.assertEqual(len(self.dispatches()), 1)

    def test_a_workflow_github_does_not_know_escalates_ci_missing(self):
        # A wrong name, or a workflow not on the default branch: GitHub answers 404 to the
        # reads of its runs and to its dispatch. Dispatched once, then ci_missing.
        d = self.make()
        missing = GitHubNotFound('gh api repos/o/r/actions/workflows/final.yml/runs: HTTP 404')

        def no_workflow(workflow, sha):
            raise missing
        self.gh.workflow_dispatch_runs = no_workflow
        self.gh.dispatch_error = missing
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual(len(self.dispatches()), 1)
        self.assertIsNotNone(self.ledger.journal.final_ci(CFG.repo, 100, WORKFLOW, SHA1))
        self.now += 30 * 60 - 1
        self.assertEqual(self.step(d), [])
        self.now += 1
        self.assertEqual(self.step(d), ['ci_missing'])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertIn('`final.yml`', self.gh.comments[-1][1])
        self.assertEqual(len(self.dispatches()), 1)

    def test_a_failed_run_without_a_dispatch_recorded_is_a_ci_finding_kept_open(self):
        # A run started by hand on the head, failed before any job: no intent in the journal.
        d = self.make()
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run(conclusion='startup_failure')]
        snap = d.snapshot()
        [p] = snap.prs
        self.assertEqual((p.final_ci, p.checks), ('fail', 'fail'))
        self.assertIn(WORKFLOW, p.failed_checks)
        self.assertNotIn('apply_review', [a.kind for a in plan(snap, self.cfg)])
        # A ci finding, as any CI failure: nothing dispatched, nothing promoted.
        self.assertIn('ci_failed', self.step(d))
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        [ci] = [r for r in reviews(self.gh) if r['source'] == 'ci']
        self.assertIn(WORKFLOW, ci['blocking_findings'][0]['title'])
        self.assertEqual(self.dispatches(), [])
        # In agent:changes, the round CI alone (passed) does not close the ci finding.
        snap = d.snapshot()
        [p] = snap.prs
        self.assertEqual((p.final_ci, p.checks), ('fail', 'fail'))

    def test_without_a_journal_nothing_is_dispatched_nor_promoted(self):
        d = self.make(ledger=False)
        self.gh.ci = 'pass'
        self.assertEqual(self.step(d), ['review'])
        self.assertEqual((self.dispatches(), self.gh.labels[100]), ([], {'agent:review'}))
        self.assertIn('  not promoted: the final CI final.yml is not dispatched without the '
                      'journal of the turns, which records its intent', self.lines)


class ReadyTests(unittest.TestCase):
    """A ready PR, approved: the final part must have passed on its head for the merge."""

    def make(self, cfg):
        self.gh, self.logs = FinalMergeGH(), []
        return Dispatcher(cfg, self.gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          identities=Identities(self.gh))

    def test_without_the_key_the_merge_is_as_before(self):
        d = self.make(STRICT)
        self.assertEqual(d.tick(), [MERGE])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        self.assertEqual(getattr(self.gh, 'run_reads', 0), 0)

    def test_with_the_key_a_ready_head_without_its_final_part_goes_back_to_review(self):
        cfg = dataclasses.replace(STRICT, ci=config.CIPolicy(final_workflow=WORKFLOW))
        d = self.make(cfg)
        self.assertEqual(d.tick(), [Action('revoke', 100,
                                           'the final CI has not run on the approved commit')])
        self.assertEqual(self.gh.merged, [])
        self.assertIn('agent:review', self.gh.labels[100])
        self.assertIn('il workflow `final.yml`, non è passata', self.gh.comments[-1][1])
        # Passed on the head, it is merged.
        d = self.make(cfg)
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run()]
        self.assertEqual(d.tick(), [MERGE])
        self.assertEqual(self.gh.merged, [(100, SHA1)])
        # Running again: back to review as with a CI pending, never merged.
        d = self.make(cfg)
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run('in_progress', None)]
        self.assertEqual([a.kind for a in d.tick()], ['revoke'])
        self.assertEqual(self.gh.merged, [])

    def test_the_merge_checks_the_final_part_again(self):
        cfg = dataclasses.replace(STRICT, ci=config.CIPolicy(final_workflow=WORKFLOW))
        d = self.make(cfg)
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run()]
        snap = d.snapshot()
        self.assertEqual(plan(snap, cfg), [MERGE])
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run(conclusion='failure', id_=8)]
        d._do_merge(snap.prs[0])
        self.assertEqual(self.gh.merged, [])
        self.assertIn('  not merged: the final CI final.yml is fail on ' + SHA1[:12], self.logs)


class ZeroTests(unittest.TestCase):
    """Level 0: the final part starts once the head meets the conditions of its promotion."""

    def make(self):
        self.gh, self.ws = LedgerGH(), FakeWS()
        self.ws.diff = changes('docs/a.txt')
        self.gh.zero_events = [{'event': 'labeled', 'by': 'brushtyler',
                                'at': '2026-11-16T10:00:00Z'}]
        self.gh.runs, self.gh.dispatch_runs = list(SUCCESS), {}
        self.gh.labels[100] = set(ZERO_LABELS)
        self.lines = []
        self.ledger = Ledger(self.gh)
        cfg = dataclasses.replace(ZCFG, ci=config.CIPolicy(final_workflow=WORKFLOW))
        return Dispatcher(cfg, self.gh, self.ws, FakeRunner(), log=self.lines.append,
                          ledger=self.ledger)

    def test_level_zero_dispatches_then_waits_for_the_final_part(self):
        d = self.make()
        d._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(self.gh.dispatches, [(WORKFLOW, 'agent/issue-7')])
        self.assertEqual(self.gh.labels[100], set(ZERO_LABELS))
        # Pending: not promoted, not dispatched again.
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run('queued', None)]
        d._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(self.gh.labels[100], set(ZERO_LABELS))
        self.assertEqual(len(self.gh.dispatches), 1)
        # Passed: promoted at level 0, without a review.
        self.gh.dispatch_runs[(WORKFLOW, SHA1)] = [run()]
        d._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(self.gh.labels[100], {'reviews:0', 'agent:ready-to-merge'})
        self.assertEqual(len(self.gh.dispatches), 1)

    def test_level_zero_without_its_conditions_dispatches_nothing(self):
        d = self.make()
        self.gh.runs = [dict(SUCCESS[0], status='in_progress', conclusion=None)]
        d._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(getattr(self.gh, 'dispatches', []), [])


if __name__ == '__main__':
    unittest.main()
