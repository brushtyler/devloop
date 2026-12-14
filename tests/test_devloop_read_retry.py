"""The reads of GitHub repeated after a transient error of the server (#1081)."""

import unittest
from types import SimpleNamespace

from devloop.github import GitHub, GitHubError, GitHubNotFound, GitHubUncertain

UNAVAILABLE = ('gh: No server is currently available to service your request. Sorry about '
               'that. Please try resubmitting your request and contact us if the problem '
               'persists. (HTTP 503)')
COMMENT = ('{"id": 1, "author": {"login": "brushtyler"}, "body": "ok", '
           '"created_at": "2026-12-14T14:00:00Z", "updated_at": "2026-12-14T14:00:00Z", '
           '"url": "https://github.com/o/r/issues/7#issuecomment-1"}\n')


class ReadRetryTest(unittest.TestCase):
    def make(self, answers, time_left=None):
        """A client whose `gh` gives ``answers`` in turn, ``(returncode, stdout, stderr)``,
        then the last one again."""
        self.calls, self.logged, self.slept = [], [], []

        def run(argv, **kw):
            self.calls.append(argv)
            rc, out, err = answers[min(len(self.calls), len(answers)) - 1]
            return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        gh = GitHub('o/r', run=run, time_left=time_left)
        gh.log, gh._sleep = self.logged.append, self.slept.append
        return gh

    def test_the_log_and_the_pause_of_the_constructor(self):
        logged, slept = [], []
        gh = GitHub('o/r', run=lambda argv, **kw: SimpleNamespace(
            returncode=1, stdout='', stderr=UNAVAILABLE), log=logged.append, sleep=slept.append)
        with self.assertRaises(GitHubError):
            gh.open_prs()
        self.assertEqual((len(logged), slept), (2, [5, 15]))

    def test_a_read_that_fails_with_503_is_repeated(self):
        gh = self.make([(1, '', UNAVAILABLE), (0, COMMENT, '')])
        comments = gh.pr_comments(7)
        self.assertEqual([c['id'] for c in comments], [1])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[0][:4],
                         ['gh', 'api', '--paginate', 'repos/o/r/issues/7/comments'])
        self.assertEqual(self.slept, [5])
        self.assertEqual(len(self.logged), 1)
        line = self.logged[0]
        self.assertIn('gh api --paginate repos/o/r/issues/7/comments', line)
        self.assertIn('attempt 1 failed', line)
        self.assertIn('HTTP 503', line)
        self.assertIn('attempt 2 in 5s', line)

    def test_a_read_failing_every_time_raises_with_the_attempts(self):
        gh = self.make([(1, '', UNAVAILABLE)])
        with self.assertRaises(GitHubError) as raised:
            gh.pr_comments(7)
        self.assertIs(type(raised.exception), GitHubError)
        self.assertIn('HTTP 503', str(raised.exception))
        self.assertIn('(3 attempts)', str(raised.exception))
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.slept, [5, 15])
        self.assertEqual(len(self.logged), 2)

    def test_the_transient_errors(self):
        for stderr in ('HTTP 500: Internal Server Error', 'HTTP 502: Bad Gateway',
                       'HTTP 504: Gateway Timeout',
                       'Get "https://api.github.com/x": read tcp: connection reset by peer',
                       'Post "https://api.github.com/graphql": dial tcp: connect: '
                       'connection refused',
                       'Get "https://api.github.com/x": unexpected EOF'):
            with self.subTest(stderr=stderr):
                gh = self.make([(1, '', stderr), (0, '[]', '')])
                self.assertEqual(gh.open_prs(), [])
                self.assertEqual(len(self.calls), 2)

    def test_a_4xx_is_not_repeated(self):
        for stderr, error in (('gh: Not Found (HTTP 404)', GitHubNotFound),
                              ('gh: Resource not accessible by integration (HTTP 403)',
                               GitHubError),
                              ('gh: Validation Failed (HTTP 422)', GitHubError)):
            with self.subTest(stderr=stderr):
                gh = self.make([(1, '', stderr), (0, COMMENT, '')])
                with self.assertRaises(error) as raised:
                    gh.pr_comments(7)
                self.assertNotIn('attempts', str(raised.exception))
                self.assertEqual(len(self.calls), 1)
                self.assertEqual((self.slept, self.logged), ([], []))

    def test_a_write_with_503_is_not_repeated(self):
        gh = self.make([(1, '', UNAVAILABLE), (0, '{"id": 3}', '')])
        with self.assertRaises(GitHubUncertain):
            gh.comment(7, 'body')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual((self.slept, self.logged), ([], []))

    def test_the_mutations_without_write_are_not_repeated(self):
        # write=False does not make a read: a merge, a label, a workflow dispatched.
        for call in (lambda gh: gh.merge_pr(7, 'a' * 40),
                     lambda gh: gh.edit_labels(7, add=['x']),
                     lambda gh: gh.dispatch_workflow('test.yml', 'main'),
                     lambda gh: gh.close_issue(7),
                     lambda gh: gh.ensure_label('x', 'ffffff', 'd'),
                     lambda gh: gh.create_pr(base='main', head='b', title='t', body='b'),
                     lambda gh: gh.submit_review(7, commit='a' * 40, event='APPROVE',
                                                 body='b')):
            gh = self.make([(1, '', UNAVAILABLE), (0, '{}', '')])
            with self.assertRaises(GitHubError):
                call(gh)
            with self.subTest(call=self.calls[0]):
                self.assertEqual(len(self.calls), 1)
                self.assertEqual(self.slept, [])

    def test_a_graphql_query_is_a_read(self):
        page = ('{"data": {"repository": {"issue": {"title": "t", "body": "b", "author": null, '
                '"lastEditedAt": null, "editor": null, "timelineItems": {"pageInfo": '
                '{"hasNextPage": false}, "nodes": []}}}}}')
        gh = self.make([(1, '', 'HTTP 502: Bad Gateway'), (0, page, '')])
        self.assertTrue(gh.issue_history(7)['complete'])
        self.assertEqual(len(self.calls), 2)

    def test_no_repetition_without_the_time_of_the_pause(self):
        gh = self.make([(1, '', UNAVAILABLE), (0, COMMENT, '')], time_left=lambda: 4)
        with self.assertRaises(GitHubError) as raised:
            gh.pr_comments(7)
        self.assertNotIn('attempts', str(raised.exception))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.slept, [])
        self.assertEqual(len(self.logged), 1)
        self.assertIn('not repeated: 4s left, the pause is 5s', self.logged[0])

    def test_the_second_pause_needs_its_time_too(self):
        left = iter([100, 100, 100, 100, 12, 12, 12])
        gh = self.make([(1, '', UNAVAILABLE)], time_left=lambda: next(left))
        with self.assertRaises(GitHubError) as raised:
            gh.pr_comments(7)
        self.assertIn('(2 attempts)', str(raised.exception))
        self.assertEqual(self.slept, [5])

    def test_the_log_has_no_host_path(self):
        gh = self.make([(1, '', 'open /home/someone/.config/gh/hosts.yml: connection reset'),
                        (0, '[]', '')])
        gh.open_prs()
        self.assertNotIn('/home/', self.logged[0])
        self.assertIn('<host path>', self.logged[0])


if __name__ == '__main__':
    unittest.main()
