"""The limit of the GitHub API (#1159): the primary and the secondary limit told apart from the
refusal of a permission, the wait GitHub declares or the pauses of devloop, shared by the
processes of a project, with no call during it, and the run loop, ``devloop watch`` and the
producer of the events that wait for its end without counting a failure."""

import json
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as devloop_main
from devloop import apilimit, events, watch
from devloop.apilimit import AMBIENT, EXTENDED, LENGTHENED, OPENED, PAUSES, Limits
from devloop.apps import AppAuth, Identities
from devloop.github import (GitHub, GitHubError, GitHubRateLimited, GitHubUncertain, api_limit,
                            declared_wait, exhausted_reset, rate_limited, split_headers)
from devloop.watch import ERROR_LINE, LIMITED, Watcher, load_state

from helpers import devloop_project, legacy_watch
from test_devloop_run import LoopCase
from test_devloop_watch import OPERATOR, TRUST, Clock, FakeGitHub, Gh246

T0 = 1_798_000_000.0  # 2026-12-23, a wall clock for the file of the waits
PRIMARY_REST = ('gh: API rate limit exceeded for installation ID 4242. If you reach out to '
                'GitHub Support for help, please include the request ID ABCD. (HTTP 403)')
PRIMARY_GRAPHQL = 'GraphQL: API rate limit already exceeded for installation ID 4242.'
SECONDARY = ('gh: You have exceeded a secondary rate limit. Please wait a few minutes before '
             'you try again. (HTTP 403)')
PERMISSION = 'gh: Resource not accessible by integration (HTTP 403)'
# The answer of `gh api graphql` to ``open_prs`` with no open PR (#1159).
NO_PRS = ('{"data": {"repository": {"pullRequests": {"pageInfo": {"hasNextPage": false}, '
          '"nodes": []}}}}')
COMMENTS = ('{"id": 1, "author": {"login": "brushtyler"}, "body": "ok", '
            '"created_at": "2026-12-14T14:00:00Z", "updated_at": "2026-12-14T14:00:00Z", '
            '"url": "https://github.com/o/r/issues/7#issuecomment-1"}\n')


class Wall:
    """A wall clock that moves only when the test moves it."""

    def __init__(self, t=T0):
        self.t = t

    def __call__(self):
        return self.t


def included(status, headers, body=''):
    """An answer as `gh api --include` prints it on stdout (gh 2.46, ``processResponse``): the
    status line, a ``Name: value`` line for each header, an empty line, then the body."""
    return (f'HTTP/2.0 {status}\n' + ''.join(f'{name}: {value}\r\n' for name, value in headers)
            + '\r\n' + body)


def rate_limit(reset, remaining=0):
    """The answer of ``GET /rate_limit`` with ``core`` exhausted until ``reset``."""
    return json.dumps({'resources': {
        'core': {'limit': 5000, 'remaining': remaining, 'reset': int(reset)},
        'graphql': {'limit': 5000, 'remaining': 4000, 'reset': int(reset) + 100}}})


class Case(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.wall = Wall()
        self.limits = Limits(self.tmp, clock=self.wall)

    def client(self, answer, key='dl-dispatcher', limits=None):
        """A client of ``key`` whose `gh` answers each call with ``answer(argv)``, a
        ``(returncode, stdout, stderr)``; the calls in ``self.calls``, the log in
        ``self.logged``."""
        self.calls, self.logged = getattr(self, 'calls', []), getattr(self, 'logged', [])

        def run(argv, **kw):
            self.calls.append(argv)
            rc, out, err = answer(argv)
            return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        return GitHub('o/r', run=run, log=self.logged.append, sleep=lambda s: None,
                      limit=(limits or self.limits).of(key))


class ClassifyTests(unittest.TestCase):
    def test_the_primary_and_secondary_limits_and_the_refusal_of_a_permission(self):
        self.assertEqual(api_limit(PRIMARY_REST), 'primary')
        self.assertEqual(api_limit(PRIMARY_GRAPHQL), 'primary')
        self.assertEqual(api_limit('{"errors":[{"type":"RATE_LIMITED"}]}'), 'primary')
        self.assertEqual(api_limit('gh: Too Many Requests (HTTP 429)'), 'primary')
        self.assertEqual(api_limit(SECONDARY), 'secondary')
        self.assertEqual(api_limit('gh: You have triggered an abuse detection mechanism. '
                                   '(HTTP 403)'), 'secondary')
        for text in (PERMISSION, 'gh: Forbidden (HTTP 403)', 'gh: Not Found (HTTP 404)',
                     'gh: Bad credentials (HTTP 401)', 'gh: Service Unavailable (HTTP 503)',
                     'gh: already rate limited (HTTP 403)'):
            with self.subTest(text=text):
                self.assertIsNone(api_limit(text))

    def test_the_wait_an_answer_declares(self):
        self.assertEqual(declared_wait('HTTP/2.0 403\nRetry-After: 120\n', T0), T0 + 120)
        self.assertEqual(declared_wait('x-ratelimit-remaining: 0\r\n'
                                       'x-ratelimit-reset: 1798003600\r\n', T0), 1798003600)
        # Every answer carries the reset of the hour: with calls left it declares no wait.
        self.assertIsNone(declared_wait('X-Ratelimit-Remaining: 4000\r\n'
                                        'X-Ratelimit-Reset: 1798003600\r\n', T0))
        self.assertIsNone(declared_wait(SECONDARY, T0))
        self.assertEqual(exhausted_reset(json.loads(rate_limit(T0 + 900))), T0 + 900)
        self.assertIsNone(exhausted_reset(json.loads(rate_limit(T0 + 900, remaining=12))))
        self.assertIsNone(exhausted_reset({'resources': 'none'}))

    def test_the_headers_are_taken_out_of_the_output(self):
        first = included('200 OK', [('Link', '<https://api.github.com/x?page=2>; rel="next"')])
        last = included('403 Forbidden', [('Retry-After', '900')])
        # A paginated read: the headers of each page, those of the last answer kept.
        body, headers = split_headers(first + '{"id": 1}\n' + '\n' + last + '{"m": 2}', True)
        self.assertEqual((body, headers), ('{"id": 1}\n\n{"m": 2}', last))
        # One answer: only the headers at the start, whatever its body holds (a log, raw).
        log = 'step 1\nHTTP/1.1 200 OK\r\nX: y\r\n\r\nstep 2\n'
        self.assertEqual(split_headers(first + log), (log, first))
        self.assertEqual(split_headers((first + 'PK\x03\x04').encode()),
                         (b'PK\x03\x04', first))
        # No answer (gh could not reach GitHub), or a runner without --include: as it is.
        self.assertEqual(split_headers(''), ('', ''))
        self.assertEqual(split_headers('[]', True), ('[]', ''))
        self.assertEqual(split_headers(b'PK'), (b'PK', ''))


class ClientTests(Case):
    def test_a_primary_limit_waits_for_the_reset_that_github_declares(self):
        state = {'limited': True}

        def answer(argv):
            if argv[1:3] == ['api', 'rate_limit']:
                return 0, rate_limit(T0 + 1234), ''
            if state['limited']:
                return 1, '', PRIMARY_REST
            return 0, COMMENTS, ''
        gh = self.client(answer)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.pr_comments(7)
        self.assertEqual((raised.exception.kind, raised.exception.left), ('primary', 1234))
        # One refusal, one read of /rate_limit (which counts in no limit), never repeated. The
        # paginated read asks for its first page itself (#1161).
        self.assertEqual([argv[1:3] for argv in self.calls],
                         [['api', 'repos/o/r/issues/7/comments'], ['api', 'rate_limit']])
        self.assertEqual(len(self.logged), 1)
        self.assertIn('refused by the primary limit of the GitHub API', self.logged[0])
        self.assertIn('opened', self.logged[0])
        self.assertIn('declared by GitHub', self.logged[0])
        self.assertNotIn('4242', self.logged[0])
        # During the wait no call starts, a read or a write, nor a log line more.
        self.wall.t += 1000
        for call in (lambda: gh.pr_comments(7), lambda: gh.comment(7, 'text'),
                     lambda: gh.job_log(9)):
            try:
                result = call()
            except GitHubRateLimited as exc:
                self.assertNotIsInstance(exc, GitHubUncertain)  # nothing was sent
                self.assertEqual(exc.left, 234)
            else:
                self.assertIsNone(result)  # job_log: a log that cannot be read, as before
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.logged), 1)
        # At the reset the next call is sent, and its success ends the episode, once.
        self.wall.t += 234
        state['limited'] = False
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1])
        gh.pr_comments(7)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(len(self.logged), 2)
        self.assertIn('calls resumed after the primary limit of the GitHub API for '
                      'dl-dispatcher', self.logged[1])
        episode = self.limits.episode('dl-dispatcher')
        self.assertEqual((episode.kind, episode.since, episode.until, episode.resumed_at),
                         ('primary', T0, T0 + 1234, T0 + 1234))
        saved = json.loads((self.tmp / apilimit.FILE).read_text())
        self.assertEqual(saved['version'], 1)
        self.assertEqual(saved['identities']['dl-dispatcher']['resumed_at'],
                         '2026-12-23T04:47:14Z')

    def test_without_a_declared_wait_the_pauses_are_60_300_1800_then_1800(self):
        state = {'limited': True}

        def answer(argv):
            return (1, '', SECONDARY) if state['limited'] else (0, '[]', '')
        gh = self.client(answer)
        lefts = []
        for _ in range(5):
            with self.assertRaises(GitHubRateLimited) as raised:
                gh.open_prs()
            lefts.append(raised.exception.left)
            self.wall.t += raised.exception.left  # the wait ends: the next call is sent
        self.assertEqual(lefts, [60, 300, 1800, 1800, 1800])
        self.assertEqual(len(self.calls), 5)  # no read of /rate_limit for a secondary limit
        self.assertEqual([OPENED in line for line in self.logged], [True] + [False] * 4)
        self.assertEqual([EXTENDED in line for line in self.logged], [False] + [True] * 4)
        # One notice for the episode, its opening; the extensions are diagnostics (#1263).
        self.assertEqual(['no call of dl-dispatcher until the end of the wait' in line
                          for line in self.logged], [True] + [False] * 4)
        self.assertEqual(['diagnostics of the episode, no notice' in line
                          for line in self.logged], [False] + [True] * 4)
        state['limited'] = False
        self.assertEqual(gh.open_prs(), [])
        self.assertIn('calls resumed', self.logged[-1])
        # After the end of the episode a new refusal opens another, from the first pause.
        state['limited'] = True
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.open_prs()
        self.assertEqual(raised.exception.left, PAUSES[0])
        self.assertEqual(self.limits.episode('dl-dispatcher').since, self.wall.t)

    def test_a_primary_limit_without_an_exhausted_resource_takes_the_pauses(self):
        def answer(argv):
            if argv[1:3] == ['api', 'rate_limit']:
                return 1, '', 'gh: Service Unavailable (HTTP 503)'
            return 1, '', PRIMARY_GRAPHQL
        with self.assertRaises(GitHubRateLimited) as raised:
            self.client(answer).issue(5)
        self.assertEqual(raised.exception.left, 60)
        self.assertIn('pause 1 of devloop', self.logged[0])

    def test_the_declared_wait_is_never_shortened(self):
        hold, change = self.limits.hit('app', 'primary', T0 + 600)
        self.assertEqual((hold.until, hold.declared, change), (T0 + 600, True, OPENED))
        # A refusal within the wait, with an earlier end: the wait stays.
        hold, change = self.limits.hit('app', 'secondary', T0 + 100)
        self.assertEqual((hold.until, change), (T0 + 600, None))
        hold, change = self.limits.hit('app', 'secondary')
        self.assertEqual((hold.until, change), (T0 + 600, None))
        # A later end declared within it lengthens it.
        hold, change = self.limits.hit('app', 'primary', T0 + 900)
        self.assertEqual((hold.until, change), (T0 + 900, None))
        # A declared end already past declares nothing: the pause of devloop.
        self.wall.t = T0 + 900
        hold, change = self.limits.hit('app', 'primary', T0 + 10)
        self.assertEqual((hold.until, hold.declared, change), (T0 + 960, False, EXTENDED))
        # A success while the wait still runs (a call sent before it) ends nothing.
        self.assertIsNone(self.limits.resume('app'))
        self.assertIsNotNone(self.limits.held('app'))

    def test_the_retry_after_of_a_secondary_limit_comes_from_the_headers_of_gh(self):
        """`gh` writes only the message of the error on stderr: the headers of the answer come
        on stdout, before its body, and only with --include. The client asks for them, waits
        the 900 s that the answer declares instead of its own 60, and gives its callers the
        pages without them. Each page of the paginated read is a call of its own (#1161): the
        second, refused, is asked again after the wait, the first not."""
        state = {'limited': True}
        hour = str(int(T0) + 3600)
        page = included('200 OK', [('Link', '<https://api.github.com/x?page=2>; rel="next"'),
                                   ('X-Ratelimit-Remaining', '4999'),
                                   ('X-Ratelimit-Reset', hour)])
        second = COMMENTS.replace('"id": 1', '"id": 2')

        def answer(argv):
            if argv[1:3] == ['api', 'graphql']:
                return 0, page + NO_PRS, ''
            if argv[2] != 'x?page=2':
                return 0, page + COMMENTS, ''
            if state['limited']:
                return 1, included(
                    '403 Forbidden', [('Content-Type', 'application/json; charset=utf-8'),
                                      ('Retry-After', '900'),
                                      ('X-Ratelimit-Remaining', '4000'),
                                      ('X-Ratelimit-Reset', hour)],
                    '{"message": "You have exceeded a secondary rate limit."}'), SECONDARY
            return 0, included('200 OK', [('X-Ratelimit-Remaining', '4998'),
                                          ('X-Ratelimit-Reset', hour)], second), ''
        gh = self.client(answer)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.pr_comments(7)
        self.assertEqual((raised.exception.kind, raised.exception.left), ('secondary', 900))
        self.assertEqual([argv[-1] for argv in self.calls], ['--include', '--include'])
        self.assertEqual(len(self.calls), 2)  # the two pages, nothing else read
        self.assertIn('declared by GitHub', self.logged[0])
        self.assertEqual(self.limits.episode('dl-dispatcher').until, T0 + 900)
        self.wall.t += 899
        with self.assertRaises(GitHubRateLimited):
            gh.pr_comments(7)
        self.assertEqual(len(self.calls), 2)
        self.wall.t += 1
        state['limited'] = False
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2])
        self.assertEqual(self.calls[2][2], 'x?page=2')
        # The reads that were porcelain ask for the headers too (#1159).
        self.assertEqual(gh.open_prs(), [])
        self.assertEqual(self.calls[-1][1:3], ['api', 'graphql'])
        self.assertEqual(self.calls[-1][-1], '--include')

    def test_the_retry_after_of_a_read_that_was_porcelain_is_waited(self):
        """`gh pr list` cannot print the headers of its answers: ``open_prs``, which the round
        of the run loop and of `devloop watch` starts with, reads with `gh api graphql
        --include`. A secondary limit with ``Retry-After: 900`` holds every call for 900 s,
        not for the 60 of devloop, and the read is sent again only at its end."""
        state = {'limited': True}

        def answer(argv):
            if state['limited']:
                return 1, included('403 Forbidden', [('Retry-After', '900'),
                                                     ('X-Ratelimit-Remaining', '4000')],
                                   '{"message": "You have exceeded a secondary rate limit."}'), \
                    SECONDARY
            return 0, included('200 OK', [('X-Ratelimit-Remaining', '3999')]) + NO_PRS, ''
        gh = self.client(answer)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.open_prs()
        self.assertEqual((raised.exception.kind, raised.exception.left), ('secondary', 900))
        self.assertEqual(self.calls[0][1:3], ['api', 'graphql'])
        self.assertEqual(self.calls[0][-1], '--include')
        hold = self.limits.held('dl-dispatcher')
        self.assertEqual((hold.until, hold.declared), (T0 + 900, True))
        self.assertIn('declared by GitHub', self.logged[0])
        # Past the 60 s of the first pause of devloop, and up to the end GitHub declared, no
        # call is sent: neither the read again nor the other reads of a round.
        for elapsed in (60, 61, 300, 899):
            self.wall.t = T0 + elapsed
            for call in (gh.open_prs, gh.open_issues, lambda: gh.issue(5),
                         lambda: gh.pr_state(5)):
                with self.assertRaises(GitHubRateLimited):
                    call()
        self.assertEqual(len(self.calls), 1)
        self.wall.t = T0 + 900
        state['limited'] = False
        self.assertEqual(gh.open_prs(), [])
        self.assertEqual(len(self.calls), 2)
        self.assertIn('calls resumed', self.logged[-1])

    def test_the_retry_after_of_a_log_of_actions_is_waited(self):
        """R3-3: `gh run view --log` and `--log-failed` cannot print the headers of their
        answers (gh 2.46 has no ``--include`` there): ``job_log`` and ``failed_log`` read with
        `gh api --include`, the job and its REST log. A secondary limit with ``Retry-After:
        900`` on either holds every call for 900 s, not for the 60 of devloop."""
        job = json.dumps({'id': 9, 'name': 'tests', 'status': 'completed',
                          'conclusion': 'failure', 'steps': [
                              {'name': 'Run tests', 'number': 1, 'conclusion': 'failure'}]})
        log = '##[group]Run tests\nFAILED (failures=1)\n##[error]exit 1\n'
        for read in ('job_log', 'failed_log'):
            with self.subTest(read=read):
                self.setUp()
                self.calls, self.logged = [], []
                state = {'limited': True}

                def answer(argv):
                    if state['limited']:
                        return 1, included('403 Forbidden', [('Retry-After', '900')]), SECONDARY
                    body = job if argv[2] == 'repos/o/r/actions/jobs/9' else log
                    return 0, included('200 OK', [('X-Ratelimit-Remaining', '3999')]) + body, ''
                gh = self.client(answer)
                call = ((lambda: gh.job_log(9)) if read == 'job_log'
                        else (lambda: gh.failed_log(1, job_id=9)))
                if read == 'job_log':
                    self.assertIsNone(call())  # a log that cannot be read, as before
                else:
                    with self.assertRaises(GitHubError):
                        call()
                self.assertEqual(self.calls[0][1], 'api')
                self.assertEqual(self.calls[0][-1], '--include')
                hold = self.limits.held('dl-dispatcher')
                self.assertEqual((hold.until, hold.declared), (T0 + 900, True))
                for elapsed in (60, 61, 899):
                    self.wall.t = T0 + elapsed
                    self.assertIsNone(gh.job_log(9))
                    with self.assertRaises(GitHubError):
                        gh.failed_log(1, job_id=9)
                    with self.assertRaises(GitHubRateLimited):
                        gh.open_prs()
                self.assertEqual(len(self.calls), 1)
                self.wall.t = T0 + 900
                state['limited'] = False
                result = call()
                if read == 'job_log':
                    self.assertEqual(result, log)
                else:
                    self.assertEqual(result.splitlines()[-1], 'tests\tRun tests\t##[error]exit 1')
                self.assertIn('calls resumed', self.logged[-1])

    def test_the_failed_log_keeps_the_failed_steps_of_the_failed_jobs(self):
        """``failed_log`` of a whole run (#1159): the jobs of its latest attempt, the REST log
        only of those that failed, each line after its job and step as `gh run view
        --log-failed` printed it, the last ``max_lines``."""
        jobs = [{'id': 8, 'name': 'lint', 'status': 'completed', 'conclusion': 'success',
                 'steps': []},
                {'id': 9, 'name': 'tests', 'status': 'completed', 'conclusion': 'failure',
                 'steps': [{'name': 'Set up', 'number': 1, 'conclusion': 'success'},
                           {'name': 'Run tests', 'number': 2, 'conclusion': 'failure'}]}]
        log = ('##[group]Set up\nready\n##[endgroup]\n##[group]Run tests\nFAILED\n'
               '##[error]exit 1\n')

        def answer(argv):
            # The jobs, a paginated read asked for one page at a time (#1161).
            if argv[1:3] == ['api', 'repos/o/r/actions/runs/1/jobs?per_page=100']:
                return 0, ''.join(json.dumps(j) + '\n' for j in jobs), ''
            if argv[1:3] == ['api', 'repos/o/r/actions/jobs/9/logs']:
                return 0, log, ''
            raise AssertionError(argv)
        gh = self.client(answer)
        self.assertEqual(gh.failed_log(1).splitlines(),
                         ['tests\tRun tests\t##[group]Run tests', 'tests\tRun tests\tFAILED',
                          'tests\tRun tests\t##[error]exit 1'])
        self.assertEqual(gh.failed_log(1, max_lines=1), 'tests\tRun tests\t##[error]exit 1')
        # The log of the job that succeeded is never read.
        self.assertNotIn(['gh', 'api', 'repos/o/r/actions/jobs/8/logs', '--include'],
                         self.calls)

    def test_a_read_repeated_after_a_transient_error_asks_the_wait_again(self):
        """A wait opened by another client while this one pauses after a 503 stops the
        repetition: it is not sent."""
        other = Limits(self.tmp, clock=self.wall)
        sent = []

        def answer(argv):
            sent.append(self.limits.held('dl-dispatcher') is not None)
            if len(sent) == 1:
                return 1, '', 'gh: Service Unavailable (HTTP 503)'
            return 0, '[]', ''
        gh = self.client(answer)
        gh._sleep = lambda seconds: other.hit('dl-dispatcher', 'secondary', T0 + 600)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.open_prs()
        self.assertEqual(sent, [False])
        self.assertEqual(raised.exception.left, 600)
        self.assertIn('devloop: not sent', str(raised.exception))
        self.assertIsNone(self.limits.episode('dl-dispatcher').resumed_at)

    def test_a_later_end_declared_within_the_wait_lengthens_it(self):
        """A call sent before another client opened the wait, refused with a later Retry-After:
        the episode takes that end, with no read of /rate_limit, and is logged once."""
        other = Limits(self.tmp, clock=self.wall)

        def answer(argv):
            if argv[1:3] == ['api', 'rate_limit']:
                return 0, rate_limit(T0 + 60), ''
            other.hit('dl-dispatcher', 'primary', T0 + 600)  # while this call runs
            return 1, included('403 Forbidden', [('Retry-After', '900')]), SECONDARY
        with self.assertRaises(GitHubRateLimited) as raised:
            self.client(answer).pr_comments(7)
        self.assertEqual(raised.exception.left, 900)
        self.assertEqual(len(self.calls), 1)
        saved = json.loads((self.tmp / apilimit.FILE).read_text())
        self.assertEqual(saved['identities']['dl-dispatcher']['until'], '2026-12-23T04:41:40Z')
        self.assertEqual(Limits(self.tmp, clock=self.wall).held('dl-dispatcher').until, T0 + 900)
        self.assertEqual(len(self.logged), 1)
        self.assertIn(f'{LENGTHENED}: ', self.logged[0])
        self.assertIn('diagnostics of the episode, no notice', self.logged[0])  # #1263
        # A refusal within the wait with an earlier end, or none, leaves it as it is, with no
        # line and no read of /rate_limit.
        self.wall.t += 10
        gh = self.client(answer)
        for headers in (included('403 Forbidden', [('Retry-After', '60')]), ''):
            done = SimpleNamespace(returncode=1, stderr=PRIMARY_REST,
                                   headers=split_headers(headers)[1])
            gh._record_limit('api repos/o/r/issues', done)
            self.assertEqual((done.limited.until, done.limited.left), (T0 + 900, 890))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(self.logged), 1)

    def test_a_refusal_of_a_permission_opens_no_wait(self):
        gh = self.client(lambda argv: (1, '', PERMISSION))
        for _ in range(2):
            with self.assertRaises(GitHubError) as raised:
                gh.open_prs()
            self.assertNotIsInstance(raised.exception, GitHubRateLimited)
        self.assertEqual(len(self.calls), 2)  # each call sent, none repeated
        self.assertEqual(self.logged, [])
        self.assertIsNone(self.limits.episode('dl-dispatcher'))
        self.assertFalse((self.tmp / apilimit.FILE).exists())

    def test_a_page_that_names_a_limit_is_no_limit(self):
        # A paginated read that fails after its first pages: their text is no answer of GitHub.
        gh = self.client(lambda argv: (1, '[{"body": "API rate limit exceeded"}]',
                                       'gh: Not Acceptable (HTTP 406)'))
        with self.assertRaises(GitHubError) as raised:
            gh.pr_comments(7)
        self.assertNotIsInstance(raised.exception, GitHubRateLimited)
        self.assertIsNone(self.limits.episode('dl-dispatcher'))

    def test_a_write_refused_by_a_limit_is_certain(self):
        gh = self.client(lambda argv: (1, '', SECONDARY))
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.comment(7, 'text')
        self.assertNotIsInstance(raised.exception, GitHubUncertain)

    def test_a_wait_that_cannot_be_recorded_fails_the_call_as_before(self):
        limits = Limits(self.tmp / 'missing' / 'file-not-dir', clock=self.wall)
        (self.tmp / 'missing').write_text('a file where the state_dir should be')
        gh = self.client(lambda argv: (1, '', SECONDARY), limits=limits)
        with self.assertRaises(GitHubError) as raised:
            gh.open_prs()
        self.assertNotIsInstance(raised.exception, GitHubRateLimited)
        self.assertIn('the wait on the limit of the GitHub API could not be recorded',
                      self.logged[-1])

    def test_a_file_that_cannot_be_read_holds_nothing(self):
        (self.tmp / apilimit.FILE).write_text('{not json')
        self.assertIsNone(self.limits.held('app'))
        (self.tmp / apilimit.FILE).write_text(json.dumps(
            {'version': 1, 'identities': {'app': {'kind': 'other'}}}))
        self.assertIsNone(self.limits.episode('app'))
        self.assertEqual(self.limits.hit('app', 'primary')[1], OPENED)


class SharedTests(Case):
    def test_the_wait_is_shared_by_run_and_watch_of_the_project(self):
        """The loop's client opens the wait; ``devloop watch``, another process with its own
        ``Limits`` on the same state_dir, sends nothing during it, its round is not a failure
        and keeps the state, and it reads again at the end of the wait."""
        def refused(argv):
            if argv[1:3] == ['api', 'rate_limit']:
                return 0, rate_limit(T0 + 300), ''
            return 1, '', PRIMARY_REST
        with self.assertRaises(GitHubRateLimited):
            self.client(refused).open_prs()
        run_calls = len(self.calls)

        runner = Gh246()
        watch_limits = Limits(self.tmp, clock=self.wall)
        gh = GitHub('o/r', run=runner.run, log=self.logged.append,
                    limit=watch_limits.of('dl-dispatcher'))
        clock = Clock()
        watcher = Watcher(gh, TRUST, self.tmp / 'watch-state.json', now=clock.now,
                          out=lambda line: None, err=self.logged.append)
        self.assertIs(watcher.round(), LIMITED)
        self.assertEqual((runner.calls, watcher.limited), ([], 300))
        self.assertFalse((self.tmp / 'watch-state.json').exists())
        self.assertEqual(len(self.calls), run_calls)
        self.assertIn('devloop watch: round stopped by the primary limit of the GitHub API: '
                      'next round in 300s', self.logged)
        # Another identity of the project has its own installation, and its own limit.
        other = GitHub('o/r', run=runner.run, limit=watch_limits.of(AMBIENT))
        self.assertEqual(other.open_prs(), [])
        self.assertEqual(len(runner.calls), 1)
        # At the end of the wait the watcher reads, and the episode ends.
        self.wall.t += 300
        self.assertEqual(watcher.round(), [])
        self.assertTrue((self.tmp / 'watch-state.json').exists())
        self.assertIsNotNone(self.limits.episode('dl-dispatcher').resumed_at)

    def test_watch_with_a_cursor_elsewhere_waits_in_the_state_dir_of_the_project(self):
        """`devloop watch --state` in another directory moves only its cursor: the wait is the
        one of the state_dir of the project, which `devloop run` opened."""
        devloop_project.as_default(self)
        project, cursor = self.tmp / 'project', self.tmp / 'elsewhere' / 's.json'
        project.mkdir()
        Limits(project).hit(AMBIENT, 'primary', time.time() + 600)
        runner, built, rounds = Gh246(), [], []

        def from_config(cfg, **kwargs):
            built.append(kwargs['limits'])
            return Identities('o/r', {}, run=runner.run, limits=kwargs['limits'])

        def one_round(watcher):
            rounds.append(watcher.round())
            return 3
        with mock.patch.object(devloop_main, 'state_path', return_value=project), \
                mock.patch.object(Identities, 'from_config', side_effect=from_config), \
                mock.patch.object(Watcher, 'run', one_round), mock.patch('sys.stderr'), \
                self.assertRaises(SystemExit) as raised:
            devloop_main.main(['watch', '--state', str(cursor)])
        self.assertEqual(raised.exception.code, 3)
        self.assertEqual(built[0].path, project / apilimit.FILE)
        self.assertIs(rounds[0], LIMITED)
        self.assertEqual(runner.calls, [])
        self.assertFalse(cursor.exists())

    def test_identities_give_each_client_the_wait_of_its_identity(self):
        app = AppAuth(1, 'dl-dispatcher', self.tmp / 'none.pem', 'o/r')
        identities = Identities('o/r', {'dispatcher': app}, limits=self.limits)
        self.assertEqual(identities.direct('dispatcher').limit.key, 'dl-dispatcher')
        self.assertEqual(identities.direct('claude').limit.key, AMBIENT)
        self.assertIsNone(Identities('o/r', {'dispatcher': app}).direct('dispatcher').limit)


class LimitedGitHub(FakeGitHub):
    """``FakeGitHub`` whose reads, while ``limited``, raise the error of a client in the wait
    of a limit, as ``GitHub`` does: nothing is sent."""

    limited = False

    def _call(self, name):
        if self.limited:
            raise GitHubRateLimited('gh pr list: devloop: not sent', 'primary', 1234)
        super()._call(name)


class WatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.path = self.tmp / 'watch-state.json'

    def test_a_command_before_the_limit_is_reported_after_its_wait(self):
        """The trattenimento received before the limit is not lost: the rounds stopped by it
        are not failures, keep the state of the latest complete round, emit no error line,
        and the round after the wait reports the command."""
        gh = LimitedGitHub()
        gh.add_issue(7, labels=('agent:ready',))
        out, err = [], []

        def limit():
            gh.comment(101, 7, OPERATOR, '/devloop hold')
            gh.limited = True
            self.saved = self.path.read_bytes()

        def check():
            self.assertEqual(self.path.read_bytes(), self.saved)

        def resume():
            check()
            gh.limited = False
        clock = Clock(steps=[limit, check, check, resume])
        watcher = Watcher(gh, TRUST, self.path, interval=60, clock=clock.monotonic,
                          sleep=clock.sleep, now=clock.now, out=out.append, err=err.append)
        self.assertEqual(watcher.run(), 0)
        self.assertEqual(clock.sleeps, [60, 1234, 1234, 1234])
        self.assertNotIn(ERROR_LINE, ' '.join(out))
        self.assertEqual(len(out), 2)
        self.assertIn('watch baseline', out[0])
        self.assertIn('issue #7 operator reply by brushtyler: /devloop hold', out[1])
        self.assertEqual(err.count('devloop watch: round stopped by the primary limit of the '
                                   'GitHub API: next round in 1234s'), 3)

    def test_the_producer_waits_for_the_limit_without_counting_failures(self):
        gh = LimitedGitHub()
        gh.add_pr(5)
        logs = []
        watcher = Watcher(gh, TRUST, self.tmp / 'run-watch-state.json',
                          out=lambda line: None, err=logs.append)
        producer = events.Producer(watcher, events.Stream(self.tmp), log=logs.append)
        self.assertEqual(producer.step(), [])
        self.assertEqual(producer._pause(), 60)
        gh.limited = True
        for _ in range(4):
            self.assertIsNone(producer.step())
            self.assertEqual(producer._pause(), 1234)
        self.assertEqual(producer._failures, 0)
        self.assertFalse(producer._news.is_set())
        self.assertNotIn(ERROR_LINE, (self.tmp / 'events' / 'events.log').read_text()
                         if (self.tmp / 'events' / 'events.log').exists() else '')
        gh.limited = False
        gh.set_labels(5, 'agent:needs-operator')
        self.assertEqual(producer.step(), ['PR #5 labels +agent:needs-operator -agent:review'])
        self.assertEqual(producer._pause(), 60)


class Refusing(Gh246):
    """``Gh246`` that also answers the comments since the cursor (``comments``, as the ``--jq``
    of ``comments_since`` gives them) and, while ``refusing``, refuses every call it receives
    for the primary limit of the installation, as GitHub does."""

    def __init__(self):
        super().__init__()
        self.comments, self.refusing = [], False

    def run(self, args, **kwargs):
        if self.refusing:
            self.calls.append(args)
            return SimpleNamespace(returncode=1, stdout='', stderr=PRIMARY_REST)
        if args[1] == 'api' and '/issues/comments' in ' '.join(args):
            self.calls.append(args)
            return SimpleNamespace(returncode=0, stderr='', stdout=''.join(
                json.dumps(c) + '\n' for c in self.comments))
        return super().run(args, **kwargs)


class RollbackTests(Case):
    def test_the_earlier_copy_resumes_from_the_state_of_the_limit(self):
        """The rollback (guide, «Rollback»): the earlier copy pinned again with the files this
        one left, ``api-limit.json`` with a wait still running and the cursor of `devloop watch`
        saved before a ``/devloop hold``. The earlier copy neither reads nor writes
        ``api-limit.json``: it calls GitHub, a refusal is a failed round that keeps the cursor,
        and the first round GitHub answers reports the hold, once. Pinned again, this copy
        finds the episode in the file: it holds until its end, the next call ends it, and the
        hold is not reported twice."""
        self._rollback()

    def test_a_cursor_the_earlier_copy_rejects_fails_the_rollback(self):
        """The check of the test above holds: a cursor this copy writes in a format the reader
        of the earlier copy rejects (here a version other than 3) would be lost by the
        rollback, a new baseline that never reports the hold, and the sequence fails on it."""
        with mock.patch.object(watch, 'STATE_VERSION', 999), \
                self.assertRaises(AssertionError) as caught:
            self._rollback()
        self.assertIn('the earlier copy rejects the cursor', str(caught.exception))

    def _rollback(self):
        """The sequence of the rollback. A process of the earlier copy reads the cursor at its
        start with the reader of the copy before #1159, frozen in ``helpers.legacy_watch`` and
        independent of ``devloop.watch``, and calls GitHub with a client without ``limit``:
        without it a refusal is the ``GitHubError`` of before, a failed round. Its rounds are
        those of this ``Watcher``: #1159 changes neither the comparison nor ``save_state``."""
        cursor, waits = self.tmp / 'watch-state.json', self.tmp / apilimit.FILE
        runner = Refusing()
        runner.issues = [{'number': 7, 'title': 'Crash', 'labels': [],
                          'author': {'login': OPERATOR, 'is_bot': False}}]
        runner.states[7] = {'state': 'open', 'state_reason': None}
        out, err = [], []

        def watcher(limit, load=load_state):
            # A new process: the copy pinned, `devloop watch` started again, its cursor read
            # by the reader of that copy (as ``Watcher.run`` at its start).
            gh = GitHub('o/r', run=runner.run, log=self.logged.append, sleep=lambda s: None,
                        limit=limit)
            started = Watcher(gh, TRUST, cursor, now=Clock().now, out=out.append,
                              err=err.append)
            started.state = load(cursor)
            return started

        def earlier():
            started = watcher(None, legacy_watch.load_state)
            self.assertIsNotNone(started.state, 'the earlier copy rejects the cursor')
            return started
        self.logged = []
        current = watcher(self.limits.of('dl-dispatcher'))
        self.assertEqual(current.round(), [])
        self.assertIn('watch baseline: 0 open PRs, 1 open issues', out[0])
        # The hold arrives, then `devloop run` of the project meets the limit.
        runner.comments.append({'id': 101, 'login': OPERATOR, 'number': 7,
                                'body': '/devloop hold', 'pull_request': False})
        runner.refusing = True
        self.limits.hit('dl-dispatcher', 'primary', T0 + 1800)
        sent = len(runner.calls)
        self.assertIs(current.round(), LIMITED)
        self.assertEqual(len(runner.calls), sent)
        saved_cursor, saved_waits = cursor.read_bytes(), waits.read_bytes()

        # Rollback: the earlier copy, with the wait still running, a process for each round.
        self.wall.t = T0 + 600
        self.assertIsNone(earlier().round())
        self.assertGreater(len(runner.calls), sent)  # it does not wait
        self.assertEqual(err[-1], 'devloop watch: round failed (rate limit)')
        self.assertEqual(cursor.read_bytes(), saved_cursor)
        runner.refusing = False
        lines = earlier().round()
        self.assertEqual(lines, ['issue #7 operator reply by brushtyler: /devloop hold'])
        self.assertEqual(earlier().round(), [])
        # The file of the waits is as this copy left it: the earlier one does not know it.
        self.assertEqual(waits.read_bytes(), saved_waits)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()),
                         [apilimit.FILE, apilimit.LOCK, 'watch-state.json'])

        # This copy pinned again: the episode it left holds until its end, then ends.
        sent = len(runner.calls)
        again = watcher(Limits(self.tmp, clock=self.wall).of('dl-dispatcher'))
        self.assertIsNotNone(again.state)
        self.assertIs(again.round(), LIMITED)
        self.assertEqual((len(runner.calls), again.limited), (sent, 1200))
        self.wall.t = T0 + 1800
        self.assertEqual(again.round(), [])  # the hold, already reported, is not repeated
        self.assertIsNotNone(self.limits.episode('dl-dispatcher').resumed_at)
        self.assertIsNone(self.limits.held('dl-dispatcher'))
        self.assertIn('calls resumed', self.logged[-1])


class RunLoopTests(LoopCase):
    def test_a_tick_stopped_by_the_limit_waits_its_end_and_counts_no_failure(self):
        """Before #1159 a limit was a failed tick: the generic backoff, and the third in a row
        stopped the loop. Now the loop waits for the end of the limit's wait, also when the
        dispatcher raised another error from it, and the count of the failures stays."""
        try:
            try:
                raise GitHubRateLimited('gh api: not sent', 'secondary', 299.2)
            except GitHubRateLimited as exc:
                raise RuntimeError('the tick failed') from exc
        except RuntimeError as exc:
            wrapped = exc
        self.assertIsNotNone(rate_limited(wrapped))
        code = self.loop([GitHubError('gh: HTTP 502'), GitHubError('gh: HTTP 502'),
                          GitHubRateLimited('gh api: refused', 'primary', 1234), wrapped,
                          []]).run()
        self.assertEqual(code, 0)
        self.assertEqual(self.alerts, [])
        self.assertEqual(self.clock.slept[:2], [1, 1])  # 60 and 300 s, a second at a time
        self.assertEqual(sum(self.clock.slept), 60 + 300 + 1234 + 300)
        self.assertIn('tick stopped by the primary limit of the GitHub API: next tick in 1234 '
                      'seconds, at the end of its wait; not counted as a failed tick', self.logs)
        self.assertIn('tick stopped by the secondary limit of the GitHub API: next tick in 300 '
                      'seconds, at the end of its wait; not counted as a failed tick', self.logs)
        # A generic failure after them is the third in a row: the count was kept.
        self.stop.unlink()
        code = self.loop([GitHubError('gh: HTTP 502'), GitHubError('gh: HTTP 502'),
                          GitHubRateLimited('gh api: refused', 'primary', 10),
                          GitHubError('gh: HTTP 502')]).run()
        self.assertEqual(code, 4)

    def test_a_stop_ends_the_wait_of_the_limit(self):
        code = self.loop([GitHubRateLimited('gh api: refused', 'primary', 1800)]).run()
        self.assertEqual(code, 0)
        self.assertEqual(self.clock.slept, [])


if __name__ == '__main__':
    unittest.main()
