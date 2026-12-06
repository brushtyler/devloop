"""A CI failure of the infrastructure is no ci finding and no round (#879).

The rule is the operator's decision on the issue: a CI failure of a head is of the infrastructure
only when every failed job of that head has conclusion ``startup_failure``, or its data, read
with the API, establish that it had no runner or ran no step; a ``cancelled`` job only so too.
Jobs that cannot be read make it a failure of the code, as before. Such a failure is a
``ci_infrastructure`` escalation, non-critical, to the supervisor, with the text of the
annotations of the jobs; when the CI of the same head runs again the PR resumes by itself.
"""

import dataclasses
import unittest
from types import SimpleNamespace

from devloop.dispatcher import Dispatcher
from devloop.github import GitHub, GitHubError, infrastructure_reason
from devloop.ports import summarize_checks
from devloop.supervision import CI_INFRASTRUCTURE, critical
from test_devloop import SHA1, pr, raw_review
from test_devloop_supervision import (AUTO, HUMAN, REVIEW, SUPER, Case, Identities, StepRunner,
                                      SupGH, SupWS)

RUN = 42
LOCKED = ('The job was not started because your account is locked due to a billing issue.')


def check(job=1, conclusion='failure', name='Unit Tests (Python 3.12)', bucket='fail'):
    """A check of a GitHub Actions job as ``check_details`` reports it."""
    return {'name': name, 'bucket': bucket, 'conclusion': conclusion, 'run_id': RUN,
            'link': f'https://github.com/o/r/actions/runs/{RUN}/job/{job}', 'duration_s': 2}


def never_ran(job=1, conclusion='failure', runner=True):
    """A completed job that ran no step; without ``runner``, one that had no runner either."""
    return {'id': job, 'status': 'completed', 'conclusion': conclusion,
            'runner_id': 3 if runner else None, 'runner_name': 'GitHub Actions 3' if runner
            else '', 'steps': []}


def ran(job=1, conclusion='failure'):
    return {'id': job, 'status': 'completed', 'conclusion': conclusion, 'runner_id': 3,
            'runner_name': 'GitHub Actions 3',
            'steps': [{'name': 'Set up job', 'status': 'completed', 'conclusion': 'success'},
                      {'name': 'Run tests', 'status': 'completed', 'conclusion': conclusion}]}


class InfraGH(SupGH):
    """PR #100 in agent:review whose CI is ``details``, with the jobs ``jobs``."""

    def __init__(self):
        super().__init__()
        self.details = [check()]
        self.jobs = {1: never_ran()}
        self.annotations = {}

    def checks(self, sha):
        return summarize_checks(self.check_details(sha))

    def edit_comment(self, comment_id, body):
        """As GitHub does: the comment keeps its id, its author and its place."""
        super().edit_comment(comment_id, body)
        for thread in self.threads.values():
            for c in thread:
                if c['id'] == comment_id:
                    c['body'] = body


class ReasonTests(unittest.TestCase):
    def test_the_conditions_of_the_rule(self):
        self.assertEqual(infrastructure_reason('startup_failure', None), 'startup_failure')
        self.assertEqual(infrastructure_reason('failure', never_ran()), 'no_steps')
        skipped = dict(ran(), steps=[{'name': 'x', 'status': 'completed',
                                      'conclusion': 'skipped'},
                                     {'name': 'y', 'status': 'queued', 'conclusion': None}])
        self.assertEqual(infrastructure_reason('failure', skipped), 'no_steps')
        no_runner = dict(ran(), runner_id=None, runner_name=None)
        self.assertEqual(infrastructure_reason('failure', no_runner), 'no_runner')
        self.assertEqual(infrastructure_reason('timed_out', never_ran(runner=False)), 'no_steps')

    def test_what_does_not_establish_it(self):
        self.assertIsNone(infrastructure_reason('failure', ran()))
        self.assertIsNone(infrastructure_reason('failure', None))  # not read
        self.assertIsNone(infrastructure_reason('failure', dict(never_ran(), status='queued')))
        # Without the fields the rule reads, nothing is established.
        self.assertIsNone(infrastructure_reason('failure', {'status': 'completed'}))
        self.assertIsNone(infrastructure_reason('failure', dict(ran(), steps=['odd'])))

    def test_a_cancelled_job_counts_only_with_one_of_the_conditions(self):
        self.assertIsNone(infrastructure_reason('cancelled', ran('cancelled')))
        self.assertEqual(infrastructure_reason('cancelled', never_ran(conclusion='cancelled')),
                         'no_steps')

    def test_the_class_is_not_critical(self):
        self.assertFalse(critical(CI_INFRASTRUCTURE))


class AdapterTests(unittest.TestCase):
    def test_the_job_and_the_annotations_are_read_with_the_api(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout='{"id": 1}\n', stderr='')
        gh = GitHub('o/r', run=run)
        self.assertEqual(gh.job_details(1), {'id': 1})
        self.assertEqual(calls[-1][:3], ['gh', 'api', 'repos/o/r/actions/jobs/1'])
        self.assertEqual(gh.check_annotations(1), [{'id': 1}])
        self.assertEqual(calls[-1][:4], ['gh', 'api', '--paginate',
                                         'repos/o/r/check-runs/1/annotations?per_page=100'])

    def test_a_job_that_cannot_be_read_raises(self):
        gh = GitHub('o/r', run=lambda argv, **kw: SimpleNamespace(
            returncode=1, stdout='', stderr='gh: Not Found (HTTP 404)'))
        with self.assertRaises(GitHubError):
            gh.job_details(1)


class InfrastructureTests(Case):
    def make(self, cfg=AUTO, *outputs):
        self.cfg = cfg
        self.gh, self.ws = InfraGH(), SupWS()
        self.runner, self.logs = StepRunner(*outputs), []
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          identities=Identities(self.gh))

    def reviews(self):
        return self.gh.records(100, 'review')

    def escalation(self):
        return self.escalations(100)[-1]

    def last_body(self):
        return self.gh.threads[100][-1]['body']

    def test_only_zero_step_jobs_open_no_ci_finding_and_count_no_round(self):
        d = self.make(AUTO, raw_review())
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(self.reviews(), [])  # no ci finding, no round
        self.assertEqual(self.gh.labels[100], {SUPER})
        record = self.escalation()
        self.assertEqual((record['class'], record['critical'], record['to']),
                         (CI_INFRASTRUCTURE, False, 'supervisor'))
        self.assertEqual((record['step'], record['key'], record['resume']),
                         ('review', {'step': 'review', 'head': SHA1}, REVIEW))
        self.assertIn('`Unit Tests (Python 3.12)` (failure)', self.last_body())
        self.assertIn('nessun passo eseguito', self.last_body())
        self.assertIn('I job non hanno annotazioni', self.last_body())
        # While the CI stays what it was nothing happens.
        self.assertEqual(self.tick(d), [])
        # The CI of the same head runs again: the PR resumes by itself, no grant-round.
        self.gh.details = [check(2, conclusion='in_progress', bucket='pending')]
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertIn('CI di nuovo in esecuzione', self.last_body())
        self.assertEqual(self.decisions(100), [])  # no command, no grant
        self.gh.details = [check(2, conclusion='success', bucket='pass')]
        self.assertEqual(self.tick(d), [('review', 100)])
        (review,) = self.reviews()
        self.assertEqual(review['round'], 1)  # the round count did not change

    def test_the_escalation_holds_the_text_of_the_annotations(self):
        d = self.make()
        self.gh.annotations = {1: [{'level': 'failure', 'title': '', 'message': LOCKED}]}
        self.tick(d)
        self.assertEqual(self.escalation()['class'], CI_INFRASTRUCTURE)
        body = self.last_body()
        self.assertIn('Le annotazioni dei job:', body)
        self.assertIn(f'[Unit Tests (Python 3.12)] failure: {LOCKED}', body)

    def test_annotations_that_cannot_be_read_are_named_and_do_not_stop_it(self):
        d = self.make()
        self.gh.annotations = {1: GitHubError('gh: Resource not accessible (HTTP 403)')}
        self.tick(d)
        self.assertEqual(self.escalation()['class'], CI_INFRASTRUCTURE)
        self.assertIn('Le annotazioni di `Unit Tests (Python 3.12)` non si leggono', self.last_body())

    def test_a_failed_job_that_ran_steps_is_a_ci_finding_as_today(self):
        d = self.make()
        self.gh.jobs = {1: ran()}
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual((review['source'], review['round']), ('ci', 1))
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        self.assertEqual(self.escalations(100), [])

    def test_one_job_that_ran_steps_among_zero_step_ones_is_a_ci_finding(self):
        d = self.make()
        self.gh.details = [check(1), check(2, name='Lint')]
        self.gh.jobs = {1: never_ran(), 2: ran(2)}
        self.tick(d)
        self.assertEqual(len(self.reviews()), 1)
        self.assertEqual(self.escalations(100), [])

    def test_a_cancelled_job_with_steps_is_a_ci_finding_without_them_it_is_not(self):
        d = self.make()
        self.gh.details = [check(conclusion='cancelled')]
        self.gh.jobs = {1: ran(conclusion='cancelled')}
        self.tick(d)
        self.assertEqual(len(self.reviews()), 1)
        d = self.make()
        self.gh.details = [check(conclusion='cancelled')]
        self.gh.jobs = {1: never_ran(conclusion='cancelled')}
        self.tick(d)
        self.assertEqual(self.reviews(), [])
        self.assertEqual(self.escalation()['class'], CI_INFRASTRUCTURE)

    def test_a_startup_failure_needs_no_job_data(self):
        d = self.make()
        self.gh.details = [check(conclusion='startup_failure')]
        self.gh.jobs = {1: GitHubError('not read')}
        self.tick(d)
        self.assertEqual(self.reviews(), [])
        self.assertIn('`startup_failure`', self.last_body())

    def test_jobs_that_cannot_be_read_are_a_ci_finding_as_today(self):
        d = self.make()
        self.gh.jobs = {1: GitHubError('gh: Not Found (HTTP 404)')}
        self.tick(d)
        self.assertEqual(len(self.reviews()), 1)
        self.assertEqual(self.escalations(100), [])
        self.assertTrue(any('cannot be read' in line for line in self.logs))

    def test_a_commit_status_is_a_ci_finding_as_today(self):
        d = self.make()
        self.gh.details = [{'name': 'ci/other', 'bucket': 'fail', 'conclusion': 'failure',
                            'run_id': None, 'link': None, 'duration_s': None}]
        self.tick(d)
        self.assertEqual(len(self.reviews()), 1)

    def test_at_the_round_limit_it_is_no_round_limit(self):
        d = self.make()
        d._do_round_limit(pr(checks='fail'))
        self.assertEqual(self.escalation()['class'], CI_INFRASTRUCTURE)
        self.gh.jobs = {1: ran()}
        d._do_round_limit(pr(checks='fail'))
        self.assertEqual(self.escalation()['class'], 'round_limit')

    def test_the_supervisor_may_check_it_again_with_a_retry(self):
        d = self.make()
        self.tick(d)
        self.gh.command(100, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
        # Still the same failure: a new escalation, still no round.
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        self.assertEqual(len(self.escalations(100)), 2)
        self.assertEqual(self.reviews(), [])

    def test_handed_to_the_operator_it_no_longer_resumes_by_itself(self):
        d = self.make()
        self.tick(d)
        self.gh.command(100, '/devloop escalate account locked')
        self.tick(d)
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.details = [check(2, conclusion='success', bucket='pass')]
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})

    def test_without_the_supervisor_it_goes_to_the_operator_and_resumes_the_same(self):
        d = self.make(dataclasses.replace(AUTO, supervisor=None))
        self.tick(d)
        record = self.escalation()
        self.assertEqual((record['class'], record['to'], record['step']),
                         (CI_INFRASTRUCTURE, 'operator', 'review'))
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.assertEqual(self.tick(d), [])
        self.gh.details = [check(2, conclusion='in_progress', bucket='pending')]
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})

    def test_a_resumed_escalation_does_not_remove_a_later_manual_label(self):
        # The resumption concludes that escalation: its notice records it (``resumed``), and a
        # needs-operator or needs-supervisor put back by hand on the same head stays.
        for cfg, label in ((dataclasses.replace(AUTO, supervisor=None), HUMAN), (AUTO, SUPER)):
            with self.subTest(label=label):
                d = self.make(cfg)
                self.assertEqual(self.tick(d), [('ci_failed', 100)])
                self.gh.details = [check(2, conclusion='success', bucket='pass')]
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.assertEqual(self.gh.labels[100], {REVIEW})
                self.assertEqual(self.escalation()['resumed'], 'pass')
                notice = next(c['body'] for c in self.gh.threads[100]
                              if 'nessun passo eseguito' in c['body'])
                self.assertTrue(notice.startswith(self.gh.threads[100][-1]['body'][:40]))
                self.assertIn('CI di nuovo in esecuzione', notice)
                self.gh.labels[100] = {REVIEW, label}
                for _ in range(2):
                    self.assertEqual(self.tick(d), [])
                    self.assertEqual(self.gh.labels[100], {REVIEW, label})
                self.assertEqual(sum('CI di nuovo in esecuzione' in c['body']
                                     for c in self.gh.threads[100]), 2)  # notice and comment

    def test_an_escalation_retried_does_not_remove_a_later_manual_label(self):
        # A retry applied concludes the escalation too: once the CI runs again, a
        # needs-supervisor or needs-operator put back by hand on the same head stays.
        for cfg, label in ((AUTO, SUPER), (dataclasses.replace(AUTO, supervisor=None), HUMAN)):
            with self.subTest(label=label):
                d = self.make(cfg)
                self.assertEqual(self.tick(d), [('ci_failed', 100)])
                self.assertEqual(self.gh.labels[100], {label})
                self.gh.command(100, '/devloop retry', login='brushtyler')
                self.assertEqual(self.tick(d), [('supervise', 100)])
                self.assertEqual(self.gh.labels[100], {REVIEW})
                self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
                self.gh.details = [check(2, conclusion='success', bucket='pass')]
                self.gh.labels[100] = {REVIEW, label}
                for _ in range(2):
                    self.assertEqual(self.tick(d), [])
                    self.assertEqual(self.gh.labels[100], {REVIEW, label})
                self.assertFalse(any('CI di nuovo in esecuzione' in c['body']
                                     for c in self.gh.threads[100]))

    def test_a_head_moved_since_the_escalation_does_not_resume(self):
        d = self.make()
        self.tick(d)
        # The head read just before resuming moved: the green CI is another head's.
        self.gh.head = 'f' * 40
        self.gh.details = [check(2, conclusion='success', bucket='pass')]
        self.tick(d)
        self.assertEqual(self.gh.labels[100], {SUPER})
        self.assertNotIn('CI di nuovo in esecuzione', self.last_body())
        self.assertIn('  no command to apply', self.logs)

    def test_a_new_failure_of_the_code_on_the_same_head_resumes_to_its_finding(self):
        d = self.make()
        self.tick(d)
        self.gh.details = [check(2)]
        self.gh.jobs = {2: ran(2)}
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.tick(d), [('ci_failed', 100)])
        (review,) = self.reviews()
        self.assertEqual((review['source'], review['round']), ('ci', 1))

class TextTests(unittest.TestCase):
    def test_both_languages_have_the_texts(self):
        from devloop.dispatch_actions import TEXTS
        for key in ('infra_text', 'infra_job', 'infra_startup_failure', 'infra_no_steps',
                    'infra_no_runner', 'infra_annotations', 'infra_no_annotations',
                    'infra_unreadable', 'infra_resumed_title', 'infra_resumed'):
            for language in ('en', 'it'):
                with self.subTest(key=key, language=language):
                    self.assertTrue(TEXTS.texts(language)(key, head='h', jobs='j', name='n',
                                                          conclusion='c', why='w', reason='r',
                                                          state='s', label='l'))


if __name__ == '__main__':
    unittest.main()
