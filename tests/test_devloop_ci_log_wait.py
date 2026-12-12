"""The ci finding waits for the log of the failed step (#1055).

GitHub gives the log of a failed job reliably only once its run is complete: read while other
jobs of the run are still in progress, the log of the failed step comes back empty, or `gh`
cannot read it. The finding never goes to the implementer without those lines: the dispatcher
reads them again at each tick, from the first read without them for up to ``[ci]
required_timeout_minutes`` (a wait the journal keeps across the restarts), and after that
escalates ``ci_infrastructure``, a technical failure of the CI that the technical unblocks of
that class close (the operator's decision on the issue).
"""

import dataclasses
import tempfile
import unittest

from devloop.dispatch_actions import CI_LOG_MISSING, TEXTS, failed_jobs
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError
from devloop.journal import TurnJournal
from devloop.ledger import Ledger
from devloop.supervision import CI_INFRASTRUCTURE
from test_devloop import SHA1, fixed, raw_review
from test_devloop_ci_infrastructure import RUN, InfraGH, check, ran
from test_devloop_supervision import (AUTO, HUMAN, REVIEW, SUPER, SUPERVISOR_LOGIN, Case,
                                      Identities, StepRunner, SupWS)

NOW = 1_795_000_000.0
TIMEOUT = AUTO.ci.required_timeout_minutes * 60
ERROR = 'FAIL: test_total (test_x.TotalTests)'
LOG = '\n'.join(f'Unit Tests (Python 3.12)\tRun tests\t2026-12-11T10:00:0{i}.1234567Z {text}'
                for i, text in enumerate(('Ran 349 tests in 12.3s', ERROR,
                                          'FAILED (failures=1)')))
IN_PROGRESS = 'gh run view --job 1: run 42 is still in progress; logs will be available when ' \
              'it is complete'
OPERATOR = 'brushtyler'  # a trusted user of the configuration of the tests
FIX_REQUEST = f'Il log del passo fallito dice: {ERROR}'


class LogGH(InfraGH):
    """PR #100 in agent:review: job 1 of run 42 failed after running its steps, job 2, Lint,
    still in progress; the log of the failed step of job 1 is empty, as GitHub gives it while
    the run is not complete."""

    def __init__(self):
        super().__init__()
        self.details = [check(1),
                        check(2, conclusion=None, name='Lint', bucket='pending')]
        self.jobs = {1: ran(), 2: ran(2)}
        self.logs = {(RUN, 1): ''}
        self.log_errors = {}


class WaitTests(Case):
    def make(self, cfg=AUTO, ledger=None):
        self.cfg, self.now = cfg, NOW
        self.gh, self.ws = LogGH(), SupWS()
        self.runner, self.logs = StepRunner(raw_review()), []
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          identities=Identities(self.gh), clock=lambda: self.now,
                          ledger=ledger)

    def reviews(self):
        return self.gh.records(100, 'review')

    def last_body(self):
        return self.gh.threads[100][-1]['body']

    def waited(self):
        return [line for line in self.logs if 'is not available yet' in line]

    def test_a_failed_job_with_others_running_and_an_empty_log_waits_for_it(self):
        d = self.make()
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        # No finding without the log, nor a round, nor an escalation: the PR stays in review.
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100), [])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        (line,) = self.waited()
        self.assertIn('Unit Tests (Python 3.12)', line)
        self.assertIn('[ci] required_timeout_minutes = 30', line)
        # The next tick reads it again: the run is complete, and the finding has its lines.
        self.now += 120
        self.gh.details = [check(1), check(2, conclusion='success', name='Lint', bucket='pass')]
        self.gh.logs = {(RUN, 1): LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual((review['source'], review['round']), ('ci', 1))
        self.assertIn(ERROR, review['blocking_findings'][0]['detail'])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})

    def test_a_log_gh_cannot_read_waits_too(self):
        d = self.make()
        self.gh.log_errors = {(RUN, 1): IN_PROGRESS}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(len(self.waited()), 1)

    def test_one_job_without_the_log_holds_the_finding_of_the_others(self):
        d = self.make()
        self.gh.details = [check(1), check(2, name='Lint')]
        self.gh.logs = {(RUN, 1): '', (RUN, 2): LOG}
        self.tick(d)
        self.assertEqual(self.reviews(), [])
        self.assertIn('Unit Tests (Python 3.12)', self.waited()[0])
        self.assertNotIn('Lint', self.waited()[0])

    def test_after_the_timeout_it_is_a_technical_escalation(self):
        d = self.make()
        self.tick(d)
        self.now += TIMEOUT - 1
        self.tick(d)
        self.assertEqual(self.escalations(100), [])
        self.now += 1
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])  # still no finding, no round
        self.assertEqual(self.gh.labels[100], {SUPER})
        (record,) = self.escalations(100)
        self.assertEqual((record['class'], record['critical'], record['to']),
                         (CI_INFRASTRUCTURE, False, 'supervisor'))
        self.assertEqual((record['step'], record['key'], record['resume']),
                         ('review', {'step': 'review', 'head': SHA1}, REVIEW))
        self.assertEqual((record['cause'], record['jobs']), (CI_LOG_MISSING, [1]))
        body = self.last_body()
        self.assertIn('il log del passo fallito di questi job non era ancora disponibile dopo '
                      '30 minuti', body)
        self.assertIn('- `Unit Tests (Python 3.12)`: il log del passo fallito non ha righe', body)
        self.assertIn('`/devloop fix`', body)
        # While the CI stays the same failure without the log, it does not resume by itself.
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.gh.labels[100], {SUPER})

    def test_the_escalation_names_why_the_log_cannot_be_read(self):
        d = self.make()
        self.gh.log_errors = {(RUN, 1): IN_PROGRESS}
        self.tick(d)
        self.now += TIMEOUT
        self.tick(d)
        self.assertIn('il log non si legge (gh run view --job 1: run 42 is still in progress',
                      self.last_body())

    def test_without_the_supervisor_it_goes_to_the_operator_with_a_retry(self):
        d = self.make(dataclasses.replace(AUTO, supervisor=None))
        self.tick(d)
        self.now += TIMEOUT
        self.tick(d)
        (record,) = self.escalations(100)
        self.assertEqual((record['class'], record['to'], record['step'], record['cause']),
                         (CI_INFRASTRUCTURE, 'operator', 'review', CI_LOG_MISSING))
        self.assertEqual(self.gh.labels[100], {HUMAN})

    def test_a_retry_reads_the_log_again(self):
        d = self.make()
        self.tick(d)
        self.now += TIMEOUT
        self.tick(d)
        self.gh.command(100, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        # The log is there now: the finding goes with its lines.
        self.gh.logs = {(RUN, 1): LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertIn(ERROR, review['blocking_findings'][0]['detail'])

    def test_a_retry_with_the_log_still_missing_escalates_again(self):
        d = self.make()
        self.tick(d)
        self.now += TIMEOUT
        self.tick(d)
        self.gh.command(100, '/devloop retry')
        self.tick(d)
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(len(self.escalations(100)), 2)
        self.assertEqual(self.reviews(), [])

    def test_a_rerun_of_the_failed_jobs_resumes_by_itself_with_a_wait_of_its_own(self):
        d = self.make()
        self.tick(d)
        self.now += TIMEOUT
        self.tick(d)
        # Re-run from GitHub: the failed job is a new one, and the CI runs again.
        self.gh.details = [check(3, conclusion=None, bucket='pending'),
                           check(2, conclusion='success', name='Lint', bucket='pass')]
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        # It fails again, its log not there yet: a new wait, not the expired one.
        self.gh.details = [check(3), check(2, conclusion='success', name='Lint', bucket='pass')]
        self.gh.jobs = {3: ran(3), 2: ran(2)}
        self.gh.logs = {(RUN, 3): ''}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(len(self.escalations(100)), 1)
        self.assertEqual(len(self.waited()), 2)

    def test_another_job_of_the_same_attempt_without_the_log_keeps_the_first_deadline(self):
        # The operator's decision: the wait counts from the first read without the log for the
        # same head and attempt of the run, in the journal and in memory alike.
        for ledger in (None, Ledger(LogGH(), clock=lambda: self.now)):
            with self.subTest(journal=ledger is not None):
                d = self.make(ledger=ledger)
                self.tick(d)
                # At minute 29 the log of job 1 is there, but job 2 of the same run failed
                # without its own.
                self.now += TIMEOUT - 60
                self.gh.details = [check(1), check(2, name='Lint')]
                self.gh.logs = {(RUN, 1): LOG, (RUN, 2): ''}
                self.tick(d)
                self.assertEqual(self.escalations(100), [])
                self.assertIn('Lint', self.waited()[-1])
                self.now += 60
                self.assertEqual(self.tick(d), [('ci_failed', 100)])
                (record,) = self.escalations(100)
                self.assertEqual((record['cause'], record['jobs']), (CI_LOG_MISSING, [1, 2]))
                self.assertEqual(self.reviews(), [])

    def escalated(self, cfg=AUTO):
        """A dispatcher whose PR #100 escalated, the log of its failed step missing."""
        d = self.make(cfg)
        self.tick(d)
        self.now += TIMEOUT
        self.tick(d)
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)
        self.runner.outputs = [dict(fixed(), responses=[])]
        self.ws.commit_tree = lambda path, commit: 'e' * 40  # the ledger binds the tested tree
        return d

    def assert_fixed_with_the_log(self, d, by):
        """The fix asked with the log by ``by`` is applied on the escalation, and the next tick
        runs it with the log in its prompt, before any review."""
        (decision,) = self.decisions(100)
        self.assertEqual({k: decision[k] for k in ('command', 'by', 'outcome', 'reason')},
                         {'command': 'fix', 'by': by, 'outcome': 'applied',
                          'reason': FIX_REQUEST})
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.tick(d), [('fix', 100)])
        self.assertIn(ERROR, self.runner.calls[-1][3])
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual(fix['requests'], [{'comment': decision['comment'], 'by': by,
                                            'request': FIX_REQUEST}])
        self.assertEqual(self.reviews(), [])  # no round

    def test_a_fix_with_the_log_of_the_supervisor_unblocks_it(self):
        d = self.escalated()
        self.assertEqual(self.gh.labels[100], {SUPER})
        self.gh.command(100, '/devloop fix ' + FIX_REQUEST)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assert_fixed_with_the_log(d, SUPERVISOR_LOGIN)

    def test_a_fix_with_the_log_of_a_trusted_user_unblocks_it_without_the_supervisor(self):
        d = self.escalated(dataclasses.replace(AUTO, supervisor=None))
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.command(100, '/devloop fix ' + FIX_REQUEST, login=OPERATOR)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assert_fixed_with_the_log(d, OPERATOR)

    def test_a_fix_without_the_request_is_answered_as_not_in_its_form(self):
        d = self.escalated()
        self.gh.command(100, '/devloop fix')
        self.assertEqual(self.tick(d), [('command_malformed', 100)])
        self.assertEqual(self.decisions(100), [])
        self.assertEqual(self.gh.labels[100], {SUPER})

    def test_a_fix_of_anyone_else_is_ignored(self):
        d = self.escalated()
        self.gh.command(100, '/devloop fix ' + FIX_REQUEST, login='mallory')
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.decisions(100), [])
        self.assertEqual(self.gh.labels[100], {SUPER})

    def test_the_wait_survives_a_restart(self):
        ledger = Ledger(LogGH(), clock=lambda: self.now)
        d = self.make(ledger=ledger)
        self.tick(d)
        wait = ledger.journal.ci_log_wait(self.cfg.repo, 100, SHA1, RUN)
        self.assertEqual((wait['jobs'], wait['since']), ([1], NOW))
        # A new dispatcher with the same journal: the wait counts from the first read.
        self.now += TIMEOUT
        again = Dispatcher(self.cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                           identities=Identities(self.gh), clock=lambda: self.now,
                           ledger=ledger)
        self.assertEqual(self.tick(again), [('ci_failed', 100)])
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)


class JournalTests(unittest.TestCase):
    def test_one_wait_per_repository_pr_head_and_run_attempt_that_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as state:
            wait = TurnJournal(state).record_ci_log_wait('o/r', 100, SHA1, RUN, [1], {1, 2}, NOW)
            self.assertEqual((wait['jobs'], wait['since']), ([1], NOW))
            again = TurnJournal(state)
            # Another job of the same attempt fails later: the same wait.
            self.assertEqual(again.record_ci_log_wait('o/r', 100, SHA1, RUN, [1, 2], {1, 2},
                                                      NOW + 60), wait)
            for other in (('o/x', 100, SHA1, RUN), ('o/r', 101, SHA1, RUN),
                          ('o/r', 100, 'b' * 40, RUN), ('o/r', 100, SHA1, RUN + 1)):
                with self.subTest(other=other):
                    self.assertIsNone(again.ci_log_wait(*other))

    def test_a_rerun_of_the_failed_jobs_is_a_new_wait(self):
        with tempfile.TemporaryDirectory() as state:
            journal = TurnJournal(state)
            journal.record_ci_log_wait('o/r', 100, SHA1, RUN, [1], {1, 2}, NOW)
            # Job 1 re-run as job 3: a new attempt of the run, with a wait of its own.
            wait = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, [3], {2, 3}, NOW + 60)
            self.assertEqual((wait['jobs'], wait['since']), ([3], NOW + 60))
            self.assertEqual(journal.ci_log_wait('o/r', 100, SHA1, RUN), wait)

    def test_a_read_only_journal_records_nothing(self):
        with tempfile.TemporaryDirectory() as state:
            with self.assertRaises(GitHubError):
                TurnJournal(state, read_only=True).record_ci_log_wait('o/r', 100, SHA1, RUN,
                                                                      [1], {1}, NOW)


class HelperTests(unittest.TestCase):
    def test_the_failed_jobs_of_the_checks(self):
        self.assertEqual(failed_jobs([check(3), check(1), check(2, bucket='pass'),
                                      {'name': 'status', 'bucket': 'fail', 'run_id': None,
                                       'link': None}]), [1, 3])

    def test_both_languages_have_the_texts(self):
        for key in ('log_missing_text', 'log_missing_job', 'log_missing_empty',
                    'log_missing_unreadable'):
            for language in ('en', 'it'):
                with self.subTest(key=key, language=language):
                    self.assertTrue(TEXTS.texts(language)(key, head='h', minutes=30, jobs='j',
                                                          name='n', why='w', reason='r'))


if __name__ == '__main__':
    unittest.main()
