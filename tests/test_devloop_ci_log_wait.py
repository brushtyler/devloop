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
from types import SimpleNamespace

from devloop.dispatch_actions import CI_LOG_MISSING, TEXTS, failed_jobs
from devloop.dispatcher import Dispatcher
from devloop.github import GitHub, GitHubError, LogUnreadable
from devloop.journal import TurnJournal
from devloop.ledger import Ledger
from devloop.localtests import FAILED_STEP_CHARS, FAILED_STEP_LINES
from devloop.redact import HOST_PATH, Redactor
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
REST_JOB = {
    'id': 1, 'status': 'completed', 'conclusion': 'failure', 'runner_id': 3,
    'runner_name': 'GitHub Actions 3', 'run_attempt': 1,
    'steps': [
        {'name': 'Set up job', 'status': 'completed', 'conclusion': 'success', 'number': 1,
         'started_at': '2026-12-11T10:00:00Z', 'completed_at': '2026-12-11T10:00:01Z'},
        {'name': 'Run tests', 'status': 'completed', 'conclusion': 'failure', 'number': 2,
         'started_at': '2026-12-11T10:00:01Z', 'completed_at': '2026-12-11T10:00:05Z'},
        {'name': 'Post Checkout', 'status': 'completed', 'conclusion': 'success', 'number': 3,
         'started_at': '2026-12-11T10:00:05Z', 'completed_at': '2026-12-11T10:00:06Z'},
    ],
}
REST_LOG = '\n'.join((
    '\ufeff2026-12-11T10:00:00.1000000Z ##[group]Operating System',
    '2026-12-11T10:00:00.2000000Z Ubuntu 24.04',
    '2026-12-11T10:00:00.3000000Z ##[endgroup]',
    '2026-12-11T10:00:01.1000000Z ##[group]Run python3 scripts/run-tests.py',
    '2026-12-11T10:00:01.2000000Z ##[endgroup]',
    f'2026-12-11T10:00:02.1234567Z {ERROR}',
    '2026-12-11T10:00:05.7000000Z FAILED (failures=1)',
    '2026-12-11T10:00:05.8000000Z ##[error]Process completed with exit code 1.',
    '2026-12-11T10:00:05.9000000Z Post job cleanup.',
    '2026-12-11T10:00:06.1000000Z Cleaning up orphan processes',
))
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
        self.jobs = {1: dict(ran(), run_attempt=1), 2: dict(ran(2), run_attempt=1)}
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
        self.gh.jobs = {3: dict(ran(3), run_attempt=2), 2: dict(ran(2), run_attempt=1)}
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

    def test_a_rerun_of_a_job_that_failed_later_has_a_wait_of_its_own(self):
        # The re-run of the only job that failed later, the first one kept: GitHub makes it a
        # new attempt of the run, whose wait counts from its own first read without the log, in
        # the journal and in memory alike, and across a restart.
        for ledger in (None, Ledger(LogGH(), clock=lambda: self.now)):
            with self.subTest(journal=ledger is not None):
                d = self.make(ledger=ledger)
                self.tick(d)
                self.now += TIMEOUT - 60
                self.gh.details = [check(1), check(2, name='Lint')]
                self.gh.logs = {(RUN, 1): LOG, (RUN, 2): ''}
                self.tick(d)
                self.now += 60
                self.tick(d)
                self.assertEqual(len(self.escalations(100)), 1)
                # Job 2 re-run from GitHub as job 3, of attempt 2; job 1 stays as it was.
                self.gh.details = [check(1), check(3, conclusion=None, name='Lint',
                                                   bucket='pending')]
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.gh.details = [check(1), check(3, name='Lint')]
                self.gh.jobs = {**self.gh.jobs, 3: dict(ran(3), run_attempt=2)}
                self.gh.logs = {(RUN, 1): LOG, (RUN, 3): ''}
                self.now += 60
                self.assertEqual(self.tick(d), [('ci_failed', 100)])
                self.assertEqual(len(self.escalations(100)), 1)
                self.assertIn('Lint', self.waited()[-1])
                if ledger is not None:
                    wait = ledger.journal.ci_log_wait(self.cfg.repo, 100, SHA1, RUN, 2)
                    self.assertEqual(wait['since'], self.now)
                    d = Dispatcher(self.cfg, self.gh, self.ws, self.runner,
                                   log=self.logs.append, identities=Identities(self.gh),
                                   clock=lambda: self.now, ledger=ledger)
                self.now += TIMEOUT - 1
                self.tick(d)
                self.assertEqual(len(self.escalations(100)), 1)
                self.now += 1
                self.tick(d)
                self.assertEqual(len(self.escalations(100)), 2)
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
        wait = ledger.journal.ci_log_wait(self.cfg.repo, 100, SHA1, RUN, 1)
        self.assertEqual((wait['attempt'], wait['since']), (1, NOW))
        # A new dispatcher with the same journal: the wait counts from the first read.
        self.now += TIMEOUT
        again = Dispatcher(self.cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                           identities=Identities(self.gh), clock=lambda: self.now,
                           ledger=ledger)
        self.assertEqual(self.tick(again), [('ci_failed', 100)])
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)

    def test_an_attempt_that_cannot_be_read_keeps_the_wait_of_the_run(self):
        # A read of the job that fails does not start the wait again: the latest one of the
        # run counts, in the journal and in memory alike.
        for ledger in (None, Ledger(LogGH(), clock=lambda: self.now)):
            with self.subTest(journal=ledger is not None):
                d = self.make(ledger=ledger)
                self.tick(d)
                self.gh.jobs = {**self.gh.jobs, 1: GitHubError('gh: HTTP 502')}
                self.now += TIMEOUT - 1
                self.tick(d)
                self.assertEqual(self.escalations(100), [])
                self.assertTrue(any('the attempt of run 42 of the job' in line
                                    for line in self.logs))
                self.now += 1
                self.tick(d)
                self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)

    def test_an_attempt_read_after_a_failed_read_keeps_the_first_deadline(self):
        # The wait recorded while the attempt of the job could not be read is that of its
        # attempt once read: it counts from the first read without the log, in the journal
        # and in memory alike, and across a restart.
        for ledger in (None, Ledger(LogGH(), clock=lambda: self.now)):
            with self.subTest(journal=ledger is not None):
                d = self.make(ledger=ledger)
                self.gh.jobs = {**self.gh.jobs, 1: GitHubError('gh: HTTP 502')}
                self.tick(d)
                self.assertEqual(self.escalations(100), [])
                # At minute 29:59 the job is read again, with its attempt.
                self.now += TIMEOUT - 1
                self.gh.jobs = {**self.gh.jobs, 1: dict(ran(), run_attempt=1)}
                self.tick(d)
                self.assertEqual(self.escalations(100), [])
                if ledger is not None:
                    wait = ledger.journal.ci_log_wait(self.cfg.repo, 100, SHA1, RUN, 1)
                    self.assertEqual((wait['attempt'], wait['job'], wait['since']), (1, 1, NOW))
                    d = Dispatcher(self.cfg, self.gh, self.ws, self.runner,
                                   log=self.logs.append, identities=Identities(self.gh),
                                   clock=lambda: self.now, ledger=ledger)
                self.now += 1
                self.assertEqual(self.tick(d), [('ci_failed', 100)])
                self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)
                self.assertEqual(self.reviews(), [])

    def test_a_failed_job_with_others_running_reads_the_rest_log(self):
        # #1109: job 1 completed and failed while job 2 is still running; `gh run view --job`
        # refuses the read, but the single-job REST log endpoint returns the failed step.
        d = self.make()
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB)}
        self.gh.log_errors = {(RUN, 1): IN_PROGRESS}
        self.gh.rest_logs = {1: REST_LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual((review['source'], review['round']), ('ci', 1))
        detail = review['blocking_findings'][0]['detail']
        self.assertIn(ERROR, detail)
        self.assertIn('##[error]Process completed with exit code 1.', detail)
        self.assertNotIn('Ubuntu 24.04', detail)
        self.assertNotIn('Post job cleanup.', detail)
        self.assertNotIn('2026-12-11T10:00:', detail)
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        self.assertEqual(self.escalations(100), [])

    def test_an_empty_log_after_completion_reads_the_rest_log(self):
        # #1109: every job of the run is completed, `gh run view --job --log-failed` still
        # returns no lines, and the REST endpoint has the failed step.
        d = self.make()
        self.gh.details = [check(1), check(2, conclusion='success', name='Lint', bucket='pass')]
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB)}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: REST_LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual((review['source'], review['round']), ('ci', 1))
        detail = review['blocking_findings'][0]['detail']
        self.assertIn(ERROR, detail)
        self.assertNotIn('Ubuntu 24.04', detail)
        self.assertNotIn('Post job cleanup.', detail)
        self.assertEqual(self.gh.labels[100], {'agent:changes'})

    def test_when_neither_path_has_useful_lines_the_wait_and_escalation_stay(self):
        # #1109: REST log with only passing-step output (no failed-step lines) or REST errors
        # still wait up to required_timeout_minutes and escalate ci_infrastructure (#1055).
        passing_only = '\n'.join((
            '2026-12-11T10:00:00.1000000Z ##[group]Operating System',
            '2026-12-11T10:00:00.2000000Z Ubuntu 24.04',
            '2026-12-11T10:00:00.3000000Z ##[endgroup]',
            '2026-12-11T10:00:06.1000000Z Cleaning up orphan processes',
        ))
        d = self.make()
        self.gh.details = [check(1), check(2, conclusion='success', name='Lint', bucket='pass')]
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB)}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: passing_only}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100), [])
        self.now += TIMEOUT
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)
        self.assertNotIn('Ubuntu 24.04', self.last_body())

        # Both primary and REST fail with errors containing host paths: redacted in escalation.
        d = self.make()
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB)}
        self.gh.log_errors = {(RUN, 1): IN_PROGRESS}
        self.gh.rest_log_errors = {
            1: 'gh api repos/o/r/actions/jobs/1/logs: open /home/devloop/secret/tmp: denied'}
        self.tick(d)
        self.assertEqual(self.reviews(), [])
        self.now += TIMEOUT
        self.tick(d)
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)
        body = self.last_body()
        self.assertIn('run 42 is still in progress', body)
        self.assertIn(f'open {HOST_PATH}: denied', body)
        self.assertNotIn('/home/devloop/secret/tmp', body)

    def test_ambiguous_passing_step_lines_in_shared_second_keep_the_wait(self):
        # #1109: when the previous passing step ends in the same second the failed step starts
        # and the REST log only has ambiguous lines in that shared second (no step delimiter and
        # no lines surely belonging to the failed step), treat it as empty and keep the wait.
        ambiguous = '\n'.join((
            '2026-12-11T10:00:01.0100000Z setup completed successfully',
            '2026-12-11T10:00:06.1000000Z Cleaning up orphan processes',
        ))
        d = self.make()
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB)}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: ambiguous}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100), [])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(len(self.waited()), 1)
        self.now += TIMEOUT
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)
        self.assertNotIn('setup completed successfully', self.last_body())

        # A generic `##[group]Run ...` emitted internally by the previous passing step (e.g. a
        # composite action) in the shared start second is still ambiguous without failed-step
        # evidence and must keep the wait and timeout.
        prepare_job = {
            **REST_JOB,
            'steps': [dict(REST_JOB['steps'][0], name='Prepare environment'),
                      *REST_JOB['steps'][1:]],
        }
        composite_run = '\n'.join((
            '2026-12-11T10:00:00.1000000Z ##[group]Run org/prepare@v1',
            '2026-12-11T10:00:01.0100000Z ##[group]Run echo prepare',
            '2026-12-11T10:00:01.0200000Z ##[endgroup]',
            '2026-12-11T10:00:01.0300000Z setup completed successfully',
            '2026-12-11T10:00:06.1000000Z Cleaning up orphan processes',
        ))
        d = self.make()
        self.gh.jobs = {**self.gh.jobs, 1: prepare_job}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: composite_run}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100), [])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(len(self.waited()), 1)
        self.now += TIMEOUT
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_LOG_MISSING)
        self.assertNotIn('Run echo prepare', self.last_body())
        self.assertNotIn('setup completed successfully', self.last_body())

    def test_a_job_not_completed_does_not_read_the_rest_log(self):
        d = self.make()
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB, status='in_progress')}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: REST_LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(getattr(self.gh, 'rest_log_reads', []), [])

    def test_two_failed_jobs_via_rest_keep_separate_attribution(self):
        job2 = {
            'id': 2, 'status': 'completed', 'conclusion': 'failure', 'runner_id': 4,
            'runner_name': 'GitHub Actions 4', 'run_attempt': 1,
            'steps': [
                {'name': 'Set up job', 'status': 'completed', 'conclusion': 'success',
                 'number': 1, 'started_at': '2026-12-11T10:01:00Z',
                 'completed_at': '2026-12-11T10:01:01Z'},
                {'name': 'Lint', 'status': 'completed', 'conclusion': 'failure',
                 'number': 2, 'started_at': '2026-12-11T10:01:01Z',
                 'completed_at': '2026-12-11T10:01:04Z'},
            ],
        }
        lint_rest = '\n'.join((
            '2026-12-11T10:01:00.5000000Z setup noise',
            '2026-12-11T10:01:01.2000000Z ##[group]Run ruff check .',
            '2026-12-11T10:01:01.3000000Z ##[endgroup]',
            '2026-12-11T10:01:02.0000000Z x.py:3:1: F401 unused import',
            '2026-12-11T10:01:04.2000000Z ##[error]Process completed with exit code 1.',
        ))
        d = self.make()
        self.gh.details = [check(1), check(2, name='Lint')]
        self.gh.jobs = {1: dict(REST_JOB), 2: job2}
        self.gh.log_errors = {(RUN, 1): IN_PROGRESS}
        self.gh.logs = {(RUN, 2): ''}
        self.gh.rest_logs = {1: REST_LOG, 2: lint_rest}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        detail = review['blocking_findings'][0]['detail']
        first, second = detail.split('`Lint`')
        self.assertIn('`Unit Tests (Python 3.12)`', first)
        self.assertIn(ERROR, first)
        self.assertNotIn('F401 unused import', first)
        self.assertIn('F401 unused import', second)
        self.assertNotIn(ERROR, second)
        self.assertNotIn('setup noise', detail)

        # If one job has REST lines and the second has none from either source, wait holds both.
        d = self.make()
        self.gh.details = [check(1), check(2, name='Lint')]
        self.gh.jobs = {1: dict(REST_JOB), 2: job2}
        self.gh.logs = {(RUN, 1): '', (RUN, 2): ''}
        self.gh.rest_logs = {1: REST_LOG, 2: ''}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertIn('Lint', self.waited()[0])
        self.assertNotIn('Unit Tests (Python 3.12)', self.waited()[0])

    def test_rest_log_applies_limits_failure_lines_first_and_redaction(self):
        long_rest = '\n'.join(
            ['2026-12-11T10:00:00.1000000Z setup line']
            + ['2026-12-11T10:00:01.1000000Z FAIL src/orders.test.js',
               '2026-12-11T10:00:01.2000000Z   ● Orders › totals',
               '2026-12-11T10:00:01.3000000Z     path /home/devloop/state/secret.json']
            + [f'2026-12-11T10:00:02.{i:07d}Z noise {i}' for i in range(120)]
            + ['2026-12-11T10:00:05.8000000Z ##[error]Process completed with exit code 1.',
               '2026-12-11T10:00:05.9000000Z Post job cleanup.']
        )
        d = self.make()
        d.identities.redactor = Redactor(paths=[('STATE_DIR', '/home/devloop/state')])
        self.gh.jobs = {**self.gh.jobs, 1: dict(REST_JOB)}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: long_rest}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        detail = review['blocking_findings'][0]['detail']
        block = detail.split('```text\n', 1)[1].split('\n```', 1)[0]
        self.assertLessEqual(len(block.splitlines()), FAILED_STEP_LINES)
        self.assertLessEqual(len(block), FAILED_STEP_CHARS)
        self.assertIn('FAIL src/orders.test.js', block)
        self.assertIn('path $STATE_DIR/secret.json', block)
        self.assertNotIn('/home/devloop/state', detail)
        self.assertIn('##[error]Process completed with exit code 1.', block)
        self.assertNotIn('setup line', detail)
        self.assertNotIn('Post job cleanup.', detail)

    def test_the_workspace_of_a_remote_runner_becomes_github_workspace(self):
        # #1199: a traceback of a runner on another host than the dispatcher's, whose paths
        # the redactor of the dispatcher does not know; the workspace of a self-hosted runner
        # too, under its own directory, of a job in a container and of a Windows runner, and a
        # path after a colour code.
        hosted, own = '/home/runner/work/r/r', '/srv/ci/actions-runner/_work/r/r'
        container, windows = '/__w/r/r', 'D:\\a\\r\\r'
        lines = ('Traceback (most recent call last):',
                 f'  File "{hosted}/tests/test_x.py", line 7, in test_total',
                 f'  File "{own}/devloop/x.py", line 3, in total',
                 f'  File "\x1b[31m{hosted}/tests/test_c.py\x1b[0m", line 5, in test_colour',
                 f'  File "{container}/tests/test_k.py", line 9, in test_container',
                 f'  File "{windows}\\tests\\test_w.py", line 4, in test_windows',
                 'AssertionError: 3 != 4', ERROR)
        d = self.make()
        d.identities.redactor = Redactor(paths=[('STATE_DIR', '/home/devloop/state')])
        self.gh.details = [check(1)]
        self.gh.logs = {(RUN, 1): '\n'.join(
            f'Unit Tests (Python 3.12)\tRun tests\t2026-12-11T10:00:0{i}.1234567Z {text}'
            for i, text in enumerate(lines))}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        body = self.last_body()
        detail = review['blocking_findings'][0]['detail']
        # In the visible body and in the decoded marker: the paths relative to the repository
        # stay, after the name of the parameter.
        for text in (body, detail):
            with self.subTest(text=text[:40]):
                self.assertIn('File "$GITHUB_WORKSPACE/tests/test_x.py", line 7', text)
                self.assertIn('File "$GITHUB_WORKSPACE/devloop/x.py", line 3', text)
                self.assertIn('File "$GITHUB_WORKSPACE/tests/test_c.py", line 5', text)
                self.assertIn('File "$GITHUB_WORKSPACE/tests/test_k.py", line 9', text)
                self.assertIn('File "$GITHUB_WORKSPACE\\tests\\test_w.py", line 4', text)
                for workspace in (hosted, own, container, windows, '/home/runner', '/__w/',
                                  'D:\\a\\'):
                    self.assertNotIn(workspace, text)
                self.assertIn(ERROR, text)
        # The verdict and the identifiers of the review and of the CI as before.
        self.assertEqual((review['source'], review['round'], review['verdict']),
                         ('ci', 1, 'request_changes'))
        self.assertEqual(review['head_sha'], SHA1)
        self.assertEqual(review['blocking_findings'][0]['key'], '1/ci/R1-1')
        self.assertIn('**1/ci/R1-1**', body)
        self.assertIn('Job `Unit Tests (Python 3.12)`', body)
        self.assertEqual(self.gh.labels[100], {'agent:changes'})


class JournalTests(unittest.TestCase):
    def test_one_wait_per_repository_pr_head_run_and_attempt_that_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as state:
            wait = TurnJournal(state).record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW)
            self.assertEqual((wait['attempt'], wait['since']), (1, NOW))
            again = TurnJournal(state)
            # Another job of the same attempt fails later: the same wait.
            self.assertEqual(again.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 60),
                             wait)
            for other in (('o/x', 100, SHA1, RUN, 1), ('o/r', 101, SHA1, RUN, 1),
                          ('o/r', 100, 'b' * 40, RUN, 1), ('o/r', 100, SHA1, RUN + 1, 1),
                          ('o/r', 100, SHA1, RUN, 2)):
                with self.subTest(other=other):
                    self.assertIsNone(again.ci_log_wait(*other))

    def test_a_rerun_is_a_new_wait(self):
        with tempfile.TemporaryDirectory() as state:
            journal = TurnJournal(state)
            first = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW)
            # A re-run, of all the failed jobs or of some of them: attempt 2, a wait of its own.
            wait = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, 2, NOW + 60)
            self.assertEqual((wait['attempt'], wait['since']), (2, NOW + 60))
            self.assertEqual(journal.ci_log_wait('o/r', 100, SHA1, RUN, 1), first)
            self.assertEqual(journal.ci_log_wait('o/r', 100, SHA1, RUN), wait)

    def test_an_attempt_not_read_is_the_latest_of_the_run(self):
        with tempfile.TemporaryDirectory() as state:
            journal = TurnJournal(state)
            # Without any wait of the run, one with an unknown attempt.
            unknown = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, None, NOW)
            self.assertEqual((unknown['attempt'], unknown['since']), (None, NOW))
            wait = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, 2, NOW + 60)
            self.assertEqual(journal.record_ci_log_wait('o/r', 100, SHA1, RUN, None, NOW + 120),
                             wait)

    def test_a_provisional_wait_becomes_that_of_the_attempt_of_its_job(self):
        with tempfile.TemporaryDirectory() as state:
            journal = TurnJournal(state)
            unknown = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, None, NOW, job=1)
            self.assertEqual((unknown['attempt'], unknown['job']), (None, 1))
            # Job 1 read with its attempt: the wait of attempt 1 keeps the first read.
            again = TurnJournal(state)
            wait = again.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 60, job=1)
            self.assertEqual((wait['attempt'], wait['job'], wait['since']), (1, 1, NOW))
            self.assertEqual(again.ci_log_wait('o/r', 100, SHA1, RUN, 1), wait)
            # Another job of attempt 1, and job 1 read again: the same wait.
            self.assertEqual(again.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 90,
                                                      job=2), wait)
            self.assertEqual(again.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 90,
                                                      job=1), wait)
            # A re-run, whose jobs are new ones: a wait of its own.
            rerun = again.record_ci_log_wait('o/r', 100, SHA1, RUN, 2, NOW + 120, job=3)
            self.assertEqual((rerun['attempt'], rerun['since']), (2, NOW + 120))

    def test_a_provisional_wait_earlier_than_that_of_its_attempt_moves_it_back(self):
        with tempfile.TemporaryDirectory() as state:
            journal = TurnJournal(state)
            # Job 1 not readable at the first read, job 2 of the same attempt read later.
            journal.record_ci_log_wait('o/r', 100, SHA1, RUN, None, NOW, job=1)
            later = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 60, job=2)
            self.assertEqual(later['since'], NOW + 60)
            wait = journal.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 90, job=1)
            self.assertEqual((wait['attempt'], wait['since']), (1, NOW))
            self.assertEqual(journal.record_ci_log_wait('o/r', 100, SHA1, RUN, 1, NOW + 120,
                                                        job=2), wait)

    def test_a_read_only_journal_records_nothing(self):
        with tempfile.TemporaryDirectory() as state:
            with self.assertRaises(GitHubError):
                TurnJournal(state, read_only=True).record_ci_log_wait('o/r', 100, SHA1, RUN, 1,
                                                                      NOW)


class HelperTests(unittest.TestCase):
    def test_the_job_is_read_with_the_attempt_of_its_run(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout='{"id": 1, "run_attempt": 2}\n',
                                   stderr='')
        self.assertEqual(GitHub('o/r', run=run).job_details(1), {'id': 1, 'run_attempt': 2})
        self.assertIn('run_attempt', calls[-1][-1])

    def test_job_rest_log_reads_the_rest_endpoint_and_retries_transient_errors(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=REST_LOG, stderr='')
        self.assertEqual(GitHub('o/r', run=run).job_rest_log(7), REST_LOG)
        self.assertEqual(calls, [['gh', 'api', 'repos/o/r/actions/jobs/7/logs']])

        # 404 fails at once without retrying.
        calls = []
        gh = GitHub('o/r', run=lambda argv, **kw: (
            calls.append(argv),
            SimpleNamespace(returncode=1, stdout='', stderr='gh: Not Found (HTTP 404)'),
        )[1], sleep=lambda s: None, log=lambda m: None)
        with self.assertRaises(LogUnreadable) as raised:
            gh.job_rest_log(7)
        self.assertEqual(str(raised.exception),
                         'gh api repos/o/r/actions/jobs/7/logs: gh: Not Found (HTTP 404)')
        self.assertEqual(len(calls), 1)

        # Transient 503 is repeated as a read-only call and reports the attempts.
        calls, slept = [], []
        gh = GitHub('o/r', run=lambda argv, **kw: (
            calls.append(argv),
            SimpleNamespace(returncode=1, stdout='', stderr='gh: Service Unavailable (HTTP 503)'),
        )[1], sleep=slept.append, log=lambda m: None)
        with self.assertRaises(LogUnreadable) as raised:
            gh.job_rest_log(7)
        self.assertIn('HTTP 503', str(raised.exception))
        self.assertIn('(3 attempts)', str(raised.exception))
        self.assertEqual((len(calls), slept), (3, [5, 15]))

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
