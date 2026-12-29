"""The artifact quota of GitHub Actions hit after the tests is a failure of the CI, not of the
code (#1146).

A job whose steps ran, with the tests green, may still fail at the upload of its artifact when
the artifact service refuses it: ``Failed to CreateArtifact: Artifact storage quota has been
hit``. That refusal, read in the only failed step of the job as the error annotation of the
runner, is a failure of the infrastructure as those of #879: when every failed job is such a
failure the PR escalates ``ci_infrastructure``, with no ci finding, no round and no re-run, and
resumes by itself when the CI of the same head runs again. A red test beside it, the phrase in
the output of a test or in another step, stays a ci finding; a log missing waits for it
(#1055).
"""

import dataclasses
import unittest

from devloop import queuenotice
from devloop.dispatch_actions import CI_ARTIFACT_QUOTA, TEXTS
from devloop.github import (ARTIFACT_QUOTA, artifact_quota_hit, artifact_quota_refused,
                            infrastructure_reason)
from devloop.localtests import failed_step_lines, step_log_lines
from devloop.supervision import CI_INFRASTRUCTURE
from test_devloop import SHA1, pr, raw_review, ready
from test_devloop_ci_infrastructure import RUN, InfraGH, check, ran
from test_devloop_ci_rerun import suite_log
from test_devloop_supervision import AUTO, REVIEW, SUPER, Case, Identities, StepRunner, SupWS

from devloop.dispatcher import Dispatcher

VISUAL = 'Visual Tests'
REFUSAL = (f'##[error]{ARTIFACT_QUOTA}. Unable to upload any new artifacts. Usage is '
           'recalculated every 6-12 hours.')


def gh_lines(step, *texts, job=VISUAL):
    """``texts`` as `gh run view --job <id> --log-failed` prints them: job, step, timestamp."""
    return '\n'.join(f'{job}\t{step}\t2026-12-11T10:05:0{i}.1234567Z {text}'
                     for i, text in enumerate(texts))


UPLOAD_LOG = gh_lines('Upload visual artifact', '##[group]Run actions/upload-artifact@v4',
                      'with:', '  name: playwright-report', '##[endgroup]',
                      'With the provided path, there will be 148 files uploaded',
                      'Artifact name is valid!', REFUSAL)


def uploaded(job=1, failed=('Upload visual artifact',)):
    """A completed job that ran its steps; the steps named in ``failed`` failed."""
    names = ('Set up job', 'Run Playwright', 'Upload visual artifact', 'Post Checkout')
    return {'id': job, 'status': 'completed', 'conclusion': 'failure', 'runner_id': 3,
            'runner_name': 'GitHub Actions 3', 'run_attempt': 1,
            'steps': [{'name': name, 'number': i + 1, 'status': 'completed',
                       'conclusion': 'failure' if name in failed else 'success'}
                      for i, name in enumerate(names)]}


class QuotaGH(InfraGH):
    """PR #100 in agent:review whose only failed job, ``Visual Tests``, ran its steps: the
    Playwright tests passed, the upload of the artifact was refused for the quota."""

    def __init__(self):
        super().__init__()
        self.details = [check(1, name=VISUAL)]
        self.jobs = {1: uploaded()}
        self.logs = {(RUN, 1): UPLOAD_LOG}


class RecognitionTests(unittest.TestCase):
    def test_the_refusal_in_the_only_failed_step(self):
        lines = ['With the provided path, there will be 148 files uploaded', REFUSAL]
        self.assertTrue(artifact_quota_hit(lines))
        self.assertEqual(infrastructure_reason('failure', uploaded(), artifact_quota_hit(lines)),
                         'artifact_quota')

    def test_the_phrase_outside_an_error_annotation_is_not_it(self):
        # A test that prints the phrase, or asserts on it.
        lines = [f'  expected: {ARTIFACT_QUOTA}', '##[error]Process completed with exit code 1.']
        self.assertFalse(artifact_quota_hit(lines))
        self.assertFalse(artifact_quota_hit([f'console.log: {REFUSAL}']))
        self.assertFalse(artifact_quota_hit([]))
        self.assertFalse(artifact_quota_hit(None))

    def test_a_step_that_also_fails_for_its_command_is_not_it(self):
        lines = [REFUSAL, '##[error]Process completed with exit code 1.']
        self.assertFalse(artifact_quota_hit(lines))
        self.assertTrue(artifact_quota_refused(lines))  # a re-run would meet it, though
        self.assertFalse(artifact_quota_refused(['##[error]Process completed with exit code 1.']))

    def test_two_failed_steps_or_no_refusal_are_not_it(self):
        both = uploaded(failed=('Run Playwright', 'Upload visual artifact'))
        self.assertIsNone(infrastructure_reason('failure', both, True))
        self.assertIsNone(infrastructure_reason('failure', uploaded()))
        self.assertIsNone(infrastructure_reason('failure', uploaded(), False))
        self.assertIsNone(infrastructure_reason('failure', None, True))  # not read

    def test_an_error_beyond_the_lines_shown_counts(self):
        # The lines shown of a step (``failed_step_lines``) may leave out an error of its own
        # command; every line of it (``step_log_lines``) does not.
        log = gh_lines('Run Playwright', 'AssertionError: expected 1 to equal 2',
                       '##[error]Process completed with exit code 1.',
                       *(f'output {i}' for i in range(50)), REFUSAL)
        self.assertTrue(artifact_quota_hit(failed_step_lines(log)))
        self.assertFalse(artifact_quota_hit(step_log_lines(log)))

    def test_both_languages_have_the_text(self):
        for language in ('en', 'it'):
            with self.subTest(language=language):
                self.assertIn('CreateArtifact', TEXTS.texts(language)('infra_artifact_quota'))


class QuotaTests(Case):
    def make(self, cfg=AUTO, *outputs):
        self.cfg = cfg
        self.gh, self.ws = QuotaGH(), SupWS()
        self.runner, self.logs = StepRunner(*outputs or (raw_review(),)), []
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          identities=Identities(self.gh))

    def reviews(self):
        return self.gh.records(100, 'review')

    def last_body(self):
        return self.gh.threads[100][-1]['body']

    def test_only_the_upload_refused_escalates_without_finding_round_or_rerun(self):
        d = self.make()
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])  # no ci finding, no round
        self.assertEqual(getattr(self.gh, 'reruns', []), [])  # no re-run at the quota
        self.assertEqual(self.gh.labels[100], {SUPER})
        (record,) = self.escalations(100)
        self.assertEqual((record['class'], record['critical'], record['to']),
                         (CI_INFRASTRUCTURE, False, 'supervisor'))
        self.assertEqual((record['cause'], record['jobs'], record['key'], record['resume']),
                         (CI_ARTIFACT_QUOTA, [1], {'step': 'review', 'head': SHA1}, REVIEW))
        self.assertIn(f'`{VISUAL}` (failure)', self.last_body())
        self.assertIn('quota di archiviazione degli artefatti è esaurita', self.last_body())
        # The same failure, read again, holds the gate: no resumption, no new escalation.
        for _ in range(2):
            self.assertEqual(self.tick(d), [])
        self.assertEqual(self.gh.labels[100], {SUPER})
        self.assertEqual(len(self.escalations(100)), 1)

    def test_a_green_ci_of_the_same_head_resumes_without_a_round(self):
        d = self.make()
        self.tick(d)
        self.gh.details = [check(2, name=VISUAL, conclusion='success', bucket='pass')]
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.escalations(100)[-1]['resumed'], 'pass')
        self.assertEqual(self.decisions(100), [])  # no command, no grant
        self.assertEqual(self.tick(d), [('review', 100)])
        (review,) = self.reviews()
        self.assertEqual(review['round'], 1)  # the round count did not change

    def test_the_snapshot_reads_the_cause_the_pr_waits_on(self):
        """#1156: the cause of the escalation of the head, read from the thread the snapshot
        reads already, for the saturation of the queue; gone once the PR resumes."""
        d = self.make()
        self.assertEqual([pr.ci_block for pr in d.snapshot().prs], [''])
        self.tick(d)
        self.assertEqual([pr.ci_block for pr in d.snapshot().prs], [CI_ARTIFACT_QUOTA])
        self.gh.details = [check(2, name=VISUAL, conclusion='success', bucket='pass')]
        self.tick(d)  # the CI of the same head runs again: it resumes
        self.assertEqual([pr.ci_block for pr in d.snapshot().prs], [''])

    def test_a_ci_that_runs_again_no_longer_saturates_the_queue(self):
        """#1156: the snapshot that plans the ci-resume of a PR whose CI runs again no longer
        counts it on the cause of its escalation, nor among the PRs that do not move on."""
        d = self.make()
        self.tick(d)
        cfg = dataclasses.replace(self.cfg, max_open_prs=1)
        snap = d.snapshot()
        snap.ready_issues = [ready(8)]
        self.assertEqual(list(queuenotice.saturation(snap, cfg)), ['ci-artifact-quota'])
        self.gh.details = [check(2, name=VISUAL, conclusion='in_progress', bucket='pending')]
        snap = d.snapshot()
        (pr,) = snap.prs
        self.assertEqual((pr.ci_block, pr.ci_resumed), ('', 'pending'))
        self.assertIn(('ci-resume', 100),
                      [(item['command'], item['number']) for item in snap.supervised])
        snap.ready_issues = [ready(8)]
        self.assertFalse(queuenotice.stuck(pr, cfg))
        self.assertEqual(queuenotice.saturation(snap, cfg), {})

    def test_a_concurrent_red_test_is_a_ci_finding(self):
        d = self.make()
        self.gh.details = [check(1, name=VISUAL), check(2)]
        self.gh.jobs = {1: uploaded(), 2: ran(2)}
        self.gh.logs = {(RUN, 1): UPLOAD_LOG,
                        (RUN, 2): suite_log('test_x') + '\n'
                        + gh_lines('Run tests', '##[error]Process completed with exit code 1.',
                                   job='Unit Tests (Python 3.12)')}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual((review['source'], review['round']), ('ci', 1))
        self.assertEqual(self.escalations(100), [])

    def test_a_red_test_before_the_refused_upload_in_the_same_job_is_a_ci_finding(self):
        # The re-run of unrelated modules does not run either: it would meet the same quota.
        d = self.make()
        self.gh.jobs = {1: uploaded(failed=('Run Playwright', 'Upload visual artifact'))}
        self.gh.logs = {(RUN, 1): suite_log('test_devloop_parallel') + '\n' + gh_lines(
            'Run Playwright', '##[error]Process completed with exit code 1.') + '\n' + UPLOAD_LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(getattr(self.gh, 'reruns', []), [])
        self.assertTrue(any('hit the artifact storage quota; no re-run' in line
                            for line in self.logs))
        self.assertEqual(len(self.reviews()), 1)
        self.assertEqual(self.escalations(100), [])

    def test_the_phrase_in_the_log_of_a_test_is_a_ci_finding(self):
        d = self.make()
        self.gh.jobs = {1: uploaded(failed=('Run Playwright',))}
        self.gh.logs = {(RUN, 1): gh_lines(
            'Run Playwright', f'  1) quota.spec.ts: shows "{REFUSAL}"',
            '  1 failed', '##[error]Process completed with exit code 1.')}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(len(self.reviews()), 1)
        self.assertEqual(self.escalations(100), [])

    def test_an_error_cut_from_the_lines_shown_still_makes_it_a_ci_finding(self):
        # A single failed step, such as a composite action that runs the tests and uploads:
        # the error of its own command is beyond the lines shown (``failed_step_lines``), the
        # refusal is not; the classification reads the whole log of the step.
        d = self.make()
        self.gh.jobs = {1: uploaded(failed=('Run Playwright',))}
        self.gh.logs = {(RUN, 1): gh_lines(
            'Run Playwright', 'AssertionError: expected 1 to equal 2',
            '##[error]Process completed with exit code 1.',
            *(f'output {i}' for i in range(50)), REFUSAL)}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual(review['source'], 'ci')
        self.assertEqual(self.escalations(100), [])

    def test_an_error_cut_from_the_lines_shown_of_the_rest_log_is_a_ci_finding(self):
        # The same step read from the REST log of the job (#1109).
        d = self.make()
        self.gh.jobs = {1: dict(uploaded(failed=('Run Playwright',)), steps=[
            {'name': 'Set up job', 'number': 1, 'status': 'completed', 'conclusion': 'success',
             'started_at': '2026-12-11T10:00:00Z', 'completed_at': '2026-12-11T10:00:01Z'},
            {'name': 'Run Playwright', 'number': 2, 'status': 'completed',
             'conclusion': 'failure', 'started_at': '2026-12-11T10:00:03Z',
             'completed_at': '2026-12-11T10:00:05Z'}])}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: '\n'.join((
            '2026-12-11T10:00:03.1000000Z ##[group]Run ./.github/actions/playwright',
            '2026-12-11T10:00:03.2000000Z ##[endgroup]',
            '2026-12-11T10:00:03.5000000Z AssertionError: expected 1 to equal 2',
            '2026-12-11T10:00:03.6000000Z ##[error]Process completed with exit code 1.',
            *(f'2026-12-11T10:00:04.{i:02d}00000Z output {i}' for i in range(50)),
            f'2026-12-11T10:00:04.9000000Z {REFUSAL}'))}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertIn('AssertionError', review['blocking_findings'][0]['detail'])
        self.assertEqual(self.escalations(100), [])

    def test_the_refusal_in_a_step_that_did_not_fail_is_a_ci_finding(self):
        # Read from the REST log of the job (#1109): only its failed step counts, not an upload
        # before it that GitHub refused under ``continue-on-error``.
        d = self.make()
        self.gh.jobs = {1: dict(uploaded(failed=('Run Playwright',)), steps=[
            {'name': 'Set up job', 'number': 1, 'status': 'completed', 'conclusion': 'success',
             'started_at': '2026-12-11T10:00:00Z', 'completed_at': '2026-12-11T10:00:01Z'},
            {'name': 'Upload screenshots', 'number': 2, 'status': 'completed',
             'conclusion': 'success', 'started_at': '2026-12-11T10:00:01Z',
             'completed_at': '2026-12-11T10:00:02Z'},
            {'name': 'Run Playwright', 'number': 3, 'status': 'completed',
             'conclusion': 'failure', 'started_at': '2026-12-11T10:00:03Z',
             'completed_at': '2026-12-11T10:00:05Z'}])}
        self.gh.logs = {(RUN, 1): ''}
        self.gh.rest_logs = {1: '\n'.join((
            '2026-12-11T10:00:01.1000000Z ##[group]Run actions/upload-artifact@v4',
            '2026-12-11T10:00:01.2000000Z ##[endgroup]',
            f'2026-12-11T10:00:01.5000000Z {REFUSAL}',
            '2026-12-11T10:00:03.1000000Z ##[group]Run npx playwright test',
            '2026-12-11T10:00:03.2000000Z ##[endgroup]',
            '2026-12-11T10:00:04.1000000Z   1 failed',
            '2026-12-11T10:00:04.9000000Z ##[error]Process completed with exit code 1.'))}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertIn('1 failed', review['blocking_findings'][0]['detail'])
        self.assertEqual(self.escalations(100), [])

    def test_a_missing_log_waits_for_it(self):
        d = self.make()
        self.gh.logs = {(RUN, 1): ''}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100), [])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertTrue(any('is not available yet' in line for line in self.logs))
        # The log arrives: it is the refusal, and the PR escalates as above.
        self.gh.logs = {(RUN, 1): UPLOAD_LOG}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.escalations(100)[-1]['cause'], CI_ARTIFACT_QUOTA)

    def test_with_a_job_that_never_ran_it_is_still_the_infrastructure(self):
        d = self.make()
        self.gh.details = [check(1, name=VISUAL), check(2, name='Lint')]
        self.gh.jobs = {1: uploaded(), 2: dict(ran(2), steps=[])}
        self.gh.logs = {(RUN, 1): UPLOAD_LOG, (RUN, 2): ''}
        self.tick(d)
        self.assertEqual(self.reviews(), [])
        record = self.escalations(100)[-1]
        self.assertEqual((record['class'], record['cause'], record['jobs']),
                         (CI_INFRASTRUCTURE, CI_ARTIFACT_QUOTA, [1, 2]))
        self.assertIn('nessun passo eseguito', self.last_body())

    def test_a_rerun_that_fails_again_for_the_quota_escalates_again(self):
        d = self.make()
        self.tick(d)
        self.gh.details = [check(3, name=VISUAL)]
        self.gh.jobs = {3: uploaded(3)}
        self.gh.logs = {(RUN, 3): UPLOAD_LOG}
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalations(100)[-1]['jobs'], [3])
        self.assertEqual(self.gh.labels[100], {SUPER})

    def test_at_the_round_limit_it_is_no_round_limit(self):
        d = self.make()
        d._do_round_limit(pr(checks='fail'))
        record = self.escalations(100)[-1]
        self.assertEqual((record['class'], record['cause']), (CI_INFRASTRUCTURE, CI_ARTIFACT_QUOTA))
        self.gh.jobs = {1: uploaded(failed=('Run Playwright', 'Upload visual artifact'))}
        d._do_round_limit(pr(checks='fail'))
        self.assertEqual(self.escalations(100)[-1]['class'], 'round_limit')


if __name__ == '__main__':
    unittest.main()
