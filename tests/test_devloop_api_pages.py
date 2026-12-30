"""The checkpoints of the paginated REST reads (#1161, part 2a of #1159): a read stopped in the
middle of its pages by a limit of the GitHub API, a transient error, a timeout or a restart
starts again from the next page, with no page lost or repeated and in GitHub's order; its result
is returned only when complete; the checkpoints are per project, repository, identity and query.
The guarantee is about the result of the read: the deliveries of ``devloop watch`` keep their
own (the state saved before the lines are delivered)."""

import json
import subprocess
from types import SimpleNamespace

from devloop import apipages
from devloop.apilimit import Limits
from devloop.github import (GitHub, GitHubError, GitHubNotFound, GitHubRateLimited,
                            LogUnreadable, next_page)
from devloop.watch import LIMITED, Watcher

from test_devloop_api_limit import SECONDARY, Case, included
from test_devloop_watch import OPERATOR, TRUST, Clock, Gh246

COMMENTS = 'repos/o/r/issues/7/comments'


def paged(endpoint, page):
    """The endpoint of page ``page`` of ``endpoint``, as GitHub links it."""
    return f'{endpoint}{"&" if "?" in endpoint else "?"}page={page}'


def link(endpoint, page):
    """The ``Link`` header of a page of ``endpoint`` whose next one is ``page``."""
    return ('Link', f'<https://api.github.com/{paged(endpoint, page)}>; rel="next", '
                    f'<https://api.github.com/{paged(endpoint, 9)}>; rel="last"')


def comment(cid):
    return json.dumps({'id': cid, 'author': {'login': OPERATOR}, 'body': f'c{cid}',
                       'created_at': '2026-12-14T14:00:00Z',
                       'updated_at': '2026-12-14T14:00:00Z', 'url': f'u{cid}'}) + '\n'


class Pager:
    """The pages of ``endpoint`` (``pages``: the ``--jq`` output of each), as `gh api
    --include` prints them, each but the last with the ``Link`` to the next; ``fail`` maps the
    number of a page to the ``(returncode, stderr)`` of its next answer, once."""

    def __init__(self, endpoint, pages):
        self.endpoint, self.pages, self.fail = endpoint, pages, {}

    def number(self, argv):
        """The page that ``argv`` asks for, or None for another endpoint."""
        target = argv[2]
        if target == self.endpoint:
            return 1
        if target.startswith(paged(self.endpoint, '')):
            return int(target.rsplit('=', 1)[1])
        return None

    def __call__(self, argv):
        page = self.number(argv)
        if page is None:
            raise AssertionError(argv)
        if page in self.fail:
            rc, err = self.fail.pop(page)
            return rc, '', err
        headers = [link(self.endpoint, page + 1)] if page < len(self.pages) else []
        return 0, included('200 OK', headers, self.pages[page - 1]), ''


class PagesCase(Case):
    def setUp(self):
        super().setUp()
        self.pager = Pager(COMMENTS, [comment(1) + comment(2), comment(3), comment(4)])

    def asked(self):
        """The pages asked for, in order."""
        return [self.pager.number(argv) for argv in self.calls]

    def files(self, root=None):
        folder = (root or self.tmp) / apipages.DIR
        return sorted(folder.glob('*.json')) if folder.exists() else []


class PaginationTests(PagesCase):
    def test_a_read_follows_the_links_of_its_pages_in_their_order(self):
        gh = self.client(self.pager)
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 3])
        # Each page a call of its own, with --include, without --paginate; the addresses of
        # api.github.com as paths.
        self.assertEqual(self.calls[1][:3], ['gh', 'api', f'{COMMENTS}?page=2'])
        self.assertNotIn('--paginate', self.calls[0])
        self.assertEqual(self.calls[0][-1], '--include')
        self.assertEqual(self.files(), [])  # no checkpoint once complete
        self.assertEqual(self.logged, [])

    def test_the_next_page_of_the_link_header(self):
        self.assertEqual(next_page('HTTP/2.0 200 OK\nLink: <https://api.github.com/x?page=2>; '
                                   'rel="next", <https://api.github.com/x?page=5>; rel="last"\n'),
                         'x?page=2')
        self.assertEqual(next_page('link: <https://ghe.example/api/v3/x?page=3>; rel="next"\n'),
                         'https://ghe.example/api/v3/x?page=3')
        self.assertIsNone(next_page('Link: <https://api.github.com/x?page=1>; rel="prev", '
                                    '<https://api.github.com/x?page=1>; rel="first"\n'))
        self.assertIsNone(next_page(''))

    def test_without_the_wait_of_the_limit_gh_paginates_as_before(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            return SimpleNamespace(returncode=0, stdout=comment(1), stderr='')
        GitHub('o/r', run=run).pr_comments(7)
        self.assertEqual(calls[0][:3], ['gh', 'api', '--paginate'])
        self.assertFalse((self.tmp / apipages.DIR).exists())


class ResumeTests(PagesCase):
    def test_a_limit_in_the_middle_resumes_from_the_next_page(self):
        """A secondary limit on page 2: no partial result; the checkpoint holds page 1 and the
        address of page 2; during the wait nothing is sent; after it the same read starts from
        page 2, and its result has every comment once, in order."""
        self.pager.fail[2] = (1, SECONDARY)
        gh = self.client(self.pager)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.pr_comments(7)
        self.assertEqual(raised.exception.kind, 'secondary')
        self.assertEqual(self.asked(), [1, 2])
        [saved] = self.files()
        entry = json.loads(saved.read_text())
        self.assertEqual((entry['version'], entry['repo'], entry['identity'], entry['next']),
                         (1, 'o/r', 'dl-dispatcher', f'{COMMENTS}?page=2'))
        self.assertEqual(entry['pages'], [comment(1) + comment(2)])
        self.assertEqual(entry['query'][:2], ['api', COMMENTS])
        # During the wait: not sent, the checkpoint as it was.
        self.wall.t += 30
        with self.assertRaises(GitHubRateLimited):
            gh.pr_comments(7)
        self.assertEqual(self.asked(), [1, 2])
        self.assertEqual(json.loads(saved.read_text())['pages'], entry['pages'])
        # After it: from page 2, every comment once and in order, the checkpoint dropped.
        self.wall.t += raised.exception.left
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 2, 3])
        self.assertEqual(self.files(), [])
        self.assertIn(f'gh api {COMMENTS}: resumed from page 2, after the 1 pages of the '
                      'checkpoint of dl-dispatcher', self.logged)

    def test_a_restart_resumes_from_the_checkpoint_of_the_project(self):
        """A timeout on page 3, then a new process (a new client, its own ``Limits`` on the same
        state_dir): it reads only page 3."""
        def timed_out(argv):
            if self.pager.number(argv) == 3 and not getattr(self, 'restarted', False):
                raise subprocess.TimeoutExpired(argv, 300)
            return self.pager(argv)
        with self.assertRaises(GitHubError):
            self.client(timed_out).pr_comments(7)
        self.assertEqual(self.asked(), [1, 2, 3])
        self.restarted = True
        again = self.client(timed_out, limits=Limits(self.tmp, clock=self.wall))
        self.assertEqual([c['id'] for c in again.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 3, 3])
        self.assertEqual(self.files(), [])

    def test_a_transient_error_keeps_the_checkpoint(self):
        self.pager.fail[2] = (1, 'gh: Service Unavailable (HTTP 503)')
        gh = self.client(self.pager)
        gh.READ_RETRY_PAUSES = ()  # no repetition: the error ends the read
        with self.assertRaises(GitHubError):
            gh.pr_comments(7)
        self.assertEqual(len(self.files()), 1)
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 2, 3])

    def test_an_answer_a_new_attempt_would_not_change_drops_the_checkpoint(self):
        self.pager.fail[2] = (1, 'gh: Not Found (HTTP 404)')
        gh = self.client(self.pager)
        with self.assertRaises(GitHubNotFound):
            gh.pr_comments(7)
        self.assertEqual(self.files(), [])
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 1, 2, 3])

    JOBS = 'repos/o/r/actions/runs/1/jobs?per_page=100'

    def jobs(self, refusal):
        """A client whose run 1 has the failed job 9 on page 1 of its jobs, page 2 refused
        once with ``refusal``, and the log of job 9 readable; its pager."""
        job = json.dumps({'id': 9, 'name': 'tests', 'status': 'completed',
                          'conclusion': 'failure', 'steps': []}) + '\n'
        pager = Pager(self.JOBS, [job, ''])
        pager.fail[2] = (1, refusal)

        def answer(argv):
            if pager.number(argv) is not None:
                return pager(argv)
            if argv[2] == 'repos/o/r/actions/jobs/9/logs':
                return 0, '##[error]exit 1\n', ''
            raise AssertionError(argv)
        gh = self.client(answer)
        gh.READ_RETRY_PAUSES = ()  # no repetition: the refusal ends the read
        return gh, pager

    def test_a_read_that_does_not_check_gets_no_partial_result(self):
        """The jobs of a run read for its failed log (``check=False``): stopped on page 2 by a
        503, which opens no wait, the read fails although the log of the job of page 1 could
        be read: it is not asked for, and the log cannot be read. Once page 2 answers, the
        read resumes from it and asks for the log of job 9."""
        gh, pager = self.jobs('gh: Service Unavailable (HTTP 503)')
        with self.assertRaises(LogUnreadable):
            gh.failed_log(1)
        self.assertEqual([pager.number(argv) for argv in self.calls], [1, 2])
        self.assertEqual(len(self.files()), 1)
        self.calls.clear()
        gh.failed_log(1)
        self.assertEqual([pager.number(argv) for argv in self.calls], [2, None])
        self.assertEqual(self.calls[1][2], 'repos/o/r/actions/jobs/9/logs')
        self.assertEqual(self.files(), [])

    def test_a_paginated_read_that_does_not_check_ends_with_its_failure(self):
        """The paginated read itself with ``check=False``: a page that fails, for a transient
        error or a limit, gives a failure, never a success with the pages before it."""
        for refusal in ('gh: Service Unavailable (HTTP 503)', SECONDARY):
            with self.subTest(refusal=refusal):
                gh, _ = self.jobs(refusal)
                done = gh._gh('api', '--paginate', self.JOBS, '--jq', '.jobs[]', check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(refusal, done.stderr)

    def test_a_read_that_does_not_check_stopped_by_a_limit_gets_no_partial_result(self):
        """As with the 503, for a secondary limit on page 2: the log cannot be read."""
        gh, _ = self.jobs(SECONDARY)
        with self.assertRaises(LogUnreadable):
            gh.failed_log(1)
        self.assertFalse(any('jobs/9/logs' in ' '.join(argv) for argv in self.calls))
        self.assertEqual(len(self.files()), 1)

    def test_a_stale_checkpoint_is_not_resumed(self):
        self.pager.fail[2] = (1, SECONDARY)
        gh = self.client(self.pager)
        with self.assertRaises(GitHubRateLimited):
            gh.pr_comments(7)
        self.wall.t += apipages.MAX_AGE + 1
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 1, 2, 3])
        self.assertEqual(self.files(), [])

    def test_the_stale_checkpoints_of_other_reads_are_removed(self):
        self.pager.fail[2] = (1, SECONDARY)
        with self.assertRaises(GitHubRateLimited):
            self.client(self.pager, key='other-app').pr_comments(7)
        [orphan] = self.files()
        (self.tmp / apipages.DIR / 'unreadable.json').write_text('{not json')
        self.wall.t += apipages.MAX_AGE + 1
        self.assertEqual([c['id'] for c in self.client(self.pager).pr_comments(7)],
                         [1, 2, 3, 4])
        self.assertFalse(orphan.exists())
        self.assertEqual(self.files(), [])

    def test_a_stale_checkpoint_that_cannot_be_removed_is_logged_and_the_others_go(self):
        self.pager.fail[2] = (1, SECONDARY)
        with self.assertRaises(GitHubRateLimited):
            self.client(self.pager, key='other-app').pr_comments(7)
        [orphan] = self.files()
        # A directory with the name of a checkpoint: unreadable, and unlink refuses it.
        stuck = self.tmp / apipages.DIR / '0.json'
        stuck.mkdir()
        self.wall.t += apipages.MAX_AGE + 1
        self.assertEqual([c['id'] for c in self.client(self.pager).pr_comments(7)],
                         [1, 2, 3, 4])
        self.assertFalse(orphan.exists())
        self.assertTrue(stuck.exists())
        self.assertTrue(any('the checkpoint of the paginated read could not be recorded' in line
                            for line in self.logged))

    def test_a_checkpoint_that_cannot_be_written_is_logged_and_the_read_goes_on(self):
        (self.tmp / apipages.DIR).write_text('a file where the directory should be')
        gh = self.client(self.pager)
        self.assertEqual([c['id'] for c in gh.pr_comments(7)], [1, 2, 3, 4])
        self.assertTrue(any('the checkpoint of the paginated read could not be recorded' in line
                            for line in self.logged))


class IsolationTests(PagesCase):
    def interrupted(self, gh):
        """``pr_comments(7)`` of ``gh`` stopped by a 503 on page 2, its checkpoint kept."""
        self.pager.fail[2] = (1, 'gh: Service Unavailable (HTTP 503)')
        gh.READ_RETRY_PAUSES = ()
        with self.assertRaises(GitHubError):
            gh.pr_comments(7)

    def test_another_identity_reads_from_the_first_page(self):
        self.interrupted(self.client(self.pager))
        self.calls.clear()
        self.assertEqual([c['id'] for c in self.client(self.pager, key='other-app')
                          .pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual(self.asked(), [1, 2, 3])
        self.assertEqual(len(self.files()), 1)  # the checkpoint of the first identity stays

    def test_another_query_reads_from_the_first_page(self):
        gh = self.client(self.pager)
        self.interrupted(gh)
        other = ['api', '--paginate', COMMENTS, '--jq', '.[] | {id}']
        self.calls.clear()
        self.assertEqual(gh._gh(*other).stdout.count('"id"'), 4)
        self.assertEqual(self.asked(), [1, 2, 3])
        self.assertEqual(len(self.files()), 1)

    def test_another_project_or_repository_reads_from_the_first_page(self):
        self.interrupted(self.client(self.pager))
        project = self.tmp / 'other-project'
        self.calls.clear()
        gh = self.client(self.pager, limits=Limits(project, clock=self.wall))
        self.assertEqual(len(gh.pr_comments(7)), 4)
        self.assertEqual(self.asked(), [1, 2, 3])
        self.assertEqual(self.files(project), [])
        self.assertEqual(apipages.read_key('o/r', 'dl-dispatcher', ['q']),
                         apipages.read_key('o/r', 'dl-dispatcher', ['q']))
        self.assertNotEqual(apipages.read_key('o/r', 'dl-dispatcher', ['q']),
                            apipages.read_key('o/x', 'dl-dispatcher', ['q']))
        self.assertEqual(len(self.files()), 1)


class PagedComments(Gh246):
    """``Gh246`` whose comments since the cursor come in two pages, the second refused once
    by a secondary limit when ``refuse`` is set."""

    def __init__(self):
        super().__init__()
        self.pages, self.refuse, self.asked = [[], []], False, []

    def run(self, args, **kwargs):
        if args[1] == 'api' and '/issues/comments' in args[2]:
            self.calls.append(args)
            second = '&page=2' in args[2]
            self.asked.append(2 if second else 1)
            if second and self.refuse:
                self.refuse = False
                return SimpleNamespace(returncode=1, stdout='', stderr=SECONDARY)
            page = self.pages[1 if second else 0]
            headers = [] if second else [
                ('Link', f'<https://api.github.com/{args[2]}&page=2>; rel="next"')]
            return SimpleNamespace(returncode=0, stderr='', stdout=included(
                '200 OK', headers, ''.join(json.dumps(c) + '\n' for c in page)))
        return super().run(args, **kwargs)


class WatchTests(PagesCase):
    def test_the_checkpoint_of_the_read_is_not_the_delivery_of_watch(self):
        """A round of `devloop watch` stopped on the second page of the comments: ``LIMITED``,
        its cursor kept as the latest complete round left it, the checkpoint of the read in
        ``api-pages/``. The next round, with the same cursor and so the same read, starts from
        page 2 and reports each comment once; the checkpoint, dropped, never stands for the
        cursor, and the round after it reports nothing again."""
        runner = PagedComments()
        runner.issues = [{'number': 7, 'title': 'Crash', 'labels': [],
                          'author': {'login': OPERATOR, 'is_bot': False}}]
        cursor, out, err = self.tmp / 'watch-state.json', [], []
        gh = GitHub('o/r', run=runner.run, log=[].append, sleep=lambda s: None,
                    limit=self.limits.of('dl-dispatcher'))
        watcher = Watcher(gh, TRUST, cursor, now=Clock().now, out=out.append, err=err.append)
        self.assertEqual(watcher.round(), [])  # the baseline
        runner.asked.clear()
        runner.pages = [
            [{'id': 101, 'login': OPERATOR, 'number': 7, 'body': '/devloop hold',
              'pull_request': False}],
            [{'id': 102, 'login': OPERATOR, 'number': 7, 'body': '/devloop resume ok',
              'pull_request': False}]]
        runner.refuse = True
        saved = cursor.read_bytes()
        self.assertIs(watcher.round(), LIMITED)
        self.assertEqual(cursor.read_bytes(), saved)
        self.assertEqual(len(self.files()), 1)
        self.assertEqual(runner.asked, [1, 2])
        self.wall.t += watcher.limited
        lines = watcher.round()
        self.assertEqual(runner.asked, [1, 2, 2])
        self.assertEqual(lines, ['issue #7 operator reply by brushtyler: /devloop hold',
                                 'issue #7 operator reply by brushtyler: /devloop resume ok'])
        self.assertEqual(self.files(), [])
        self.assertNotEqual(cursor.read_bytes(), saved)
        self.assertEqual(watcher.round(), [])
