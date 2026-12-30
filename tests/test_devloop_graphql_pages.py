"""The checkpoints of the paginated GraphQL reads (#1218, part 2b of #1159): the lists, the
comments of an issue and its timelines, read forwards (``$after``) or backwards (``$before``),
stopped in the middle of their pages by a limit of the GitHub API, a transient error, a timeout
or a restart, start again from the next page in the same direction, with no element lost or
repeated and in GitHub's order; the result is returned only when complete; the checkpoints are
those of the REST reads (#1161), per project, repository, identity and query."""

import json
import subprocess
from types import SimpleNamespace

from devloop import apipages
from devloop.apilimit import Limits
from devloop.github import GitHub, GitHubError, GitHubNotFound, GitHubRateLimited

from helpers.github_graphql import graphql_node, query_of
from test_devloop_api_limit import SECONDARY, Case, included

UNAVAILABLE = 'gh: Service Unavailable (HTTP 503)'
AT = '2026-12-14T14:00:00Z'  # every event of the same second: only the order tells them apart


def variable(argv, name):
    """The value of the variable ``name`` of the `gh api graphql` with ``argv``, or None."""
    return next((a[len(name) + 1:] for a in argv if a.startswith(f'{name}=')), None)


class GraphQLPager:
    """The pages of a GraphQL connection, as `gh api graphql --include` prints them: page ``i``
    (0, the first read) is asked with no cursor or with ``C<i>``, as ``$after`` (``forwards``)
    or ``$before``, and links ``C<i+1>``. ``data(i, nodes, info)`` is the ``data`` of the answer
    of page ``i``, with its ``nodes`` and its ``pageInfo``; ``fail`` maps a page to the
    ``(returncode, stderr)`` of its next answer, once."""

    def __init__(self, pages, data, forwards=True):
        self.pages, self.data, self.forwards, self.fail = pages, data, forwards, {}
        self.cursor = 'after' if forwards else 'before'

    def number(self, argv):
        cursor = variable(argv, self.cursor)
        return 0 if cursor is None else int(cursor[1:])

    def plain(self, argv):
        """The answer to ``argv`` as `gh api` prints it without ``--include``."""
        page = self.number(argv)
        if page in self.fail:
            rc, err = self.fail.pop(page)
            return rc, '', err
        more = page < len(self.pages) - 1
        info = ({'hasNextPage': more, 'endCursor': f'C{page + 1}'} if self.forwards
                else {'hasPreviousPage': more, 'startCursor': f'C{page + 1}'})
        return 0, json.dumps({'data': self.data(page, self.pages[page], info)}), ''

    def __call__(self, argv):
        rc, body, err = self.plain(argv)
        return rc, included('200 OK', [], body) if rc == 0 else body, err


def labeled(label):
    return {'__typename': 'LabeledEvent', 'createdAt': AT,
            'actor': {'__typename': 'User', 'login': 'brushtyler'}, 'label': {'name': label}}


def history(page, nodes, info):
    """The ``data`` of page ``page`` of ``GitHub.issue_history(7)``: the text says which page
    gave it."""
    return {'repository': {'issue': {
        'title': f'title of page {page}', 'body': 'b',
        'author': {'__typename': 'User', 'login': 'brushtyler'}, 'lastEditedAt': None,
        'editor': None, 'timelineItems': {'pageInfo': info, 'nodes': nodes}}}}


def added(number, day):
    return {'__typename': 'BlockedByAddedEvent', 'createdAt': f'2026-12-{day:02d}T10:00:00Z',
            'actor': {'__typename': 'User', 'login': 'brushtyler'},
            'blockingIssue': {'number': number, 'repository': {'nameWithOwner': 'o/r'}}}


def dependencies(page, nodes, info):
    """The ``data`` of page ``page`` of ``GitHub.issue_dependencies(7)``: #1 is an open blocker
    added before every other, on the oldest page."""
    return {'repository': {'issue': {
        'author': {'__typename': 'User', 'login': 'brushtyler'},
        'blockedBy': {'nodes': [{'number': 1, 'state': 'OPEN',
                                 'repository': {'nameWithOwner': 'o/r'}}]},
        'timelineItems': {'pageInfo': info, 'nodes': nodes}}}}


def issues(page, nodes, info):
    return {'repository': {'issues': {'pageInfo': info, 'nodes': nodes}}}


def view(page, nodes, info):
    """The ``data`` of page ``page`` of ``GitHub.issue(7)``, with its comments ``nodes``."""
    return {'repository': {'issueOrPullRequest': {
        'number': 7, 'title': f'title of page {page}', 'body': 'b', 'issueState': 'OPEN',
        'labels': {'nodes': []}, 'comments': {'pageInfo': info, 'nodes': nodes}}}}


class GraphQLPagesCase(Case):
    def setUp(self):
        super().setUp()
        # Three pages of label events, all of the same second.
        self.pager = GraphQLPager([[labeled('a'), labeled('b')], [labeled('c')],
                                   [labeled('d'), labeled('e')]], history)

    def asked(self, pager=None):
        """The pages asked for, in order."""
        return [(pager or self.pager).number(argv) for argv in self.calls]

    def files(self, root=None):
        folder = (root or self.tmp) / apipages.DIR
        return sorted(folder.glob('*.json')) if folder.exists() else []

    def labels(self, gh):
        read = gh.issue_history(7)
        self.assertTrue(read['complete'])
        return [label for _, label, _, _ in read['label_events']]


class ForwardTests(GraphQLPagesCase):
    def test_a_limit_in_the_middle_of_a_timeline_resumes_from_the_next_page(self):
        """A secondary limit on page 2 of the timeline: no partial result; the checkpoint holds
        page 1 and the cursor of page 2; during the wait nothing is sent; after it the same
        read asks for page 2 with that cursor, and its events are each there once, in the order
        of the timeline although of the same second; the text is that of the last page."""
        self.pager.fail[1] = (1, SECONDARY)
        gh = self.client(self.pager)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.issue_history(7)
        self.assertEqual(self.asked(), [0, 1])
        [saved] = self.files()
        entry = json.loads(saved.read_text())
        self.assertEqual((entry['version'], entry['repo'], entry['identity'], entry['next']),
                         (1, 'o/r', 'dl-dispatcher', '[["after", "C1"]]'))
        self.assertEqual(len(entry['pages']), 1)
        self.assertIn('title of page 0', entry['pages'][0])
        self.assertEqual(entry['query'][:2], ['api', 'graphql'])
        self.assertIn('timelineItems(', query_of(entry['query']))
        self.assertIn('number=7', entry['query'])
        self.assertIsNone(variable(entry['query'], 'after'))
        # During the wait: not sent, the checkpoint as it was.
        self.wall.t += 30
        with self.assertRaises(GitHubRateLimited):
            gh.issue_history(7)
        self.assertEqual(self.asked(), [0, 1])
        self.assertEqual(json.loads(saved.read_text())['pages'], entry['pages'])
        # After it: from page 2, every event once and in order, the checkpoint dropped.
        self.wall.t += raised.exception.left
        read = gh.issue_history(7)
        self.assertEqual([label for _, label, _, _ in read['label_events']],
                         ['a', 'b', 'c', 'd', 'e'])
        self.assertTrue(read['complete'])
        self.assertEqual(read['title'], 'title of page 2')
        self.assertEqual(self.asked(), [0, 1, 1, 2])
        self.assertEqual(variable(self.calls[2], 'after'), 'C1')
        self.assertEqual(self.files(), [])
        self.assertIn('gh api graphql (timeline of #7): resumed from page 2, after the 1 pages '
                      'of the checkpoint of dl-dispatcher', self.logged)

    def test_a_restart_resumes_from_the_checkpoint_of_the_project(self):
        """A timeout on page 3, then a new process (a new client, its own ``Limits`` on the same
        state_dir): it reads only page 3."""
        def timed_out(argv):
            if self.pager.number(argv) == 2 and not getattr(self, 'restarted', False):
                raise subprocess.TimeoutExpired(argv, 300)
            return self.pager(argv)
        with self.assertRaises(GitHubError):
            self.client(timed_out).issue_history(7)
        self.assertEqual(self.asked(), [0, 1, 2])
        self.assertEqual(len(json.loads(self.files()[0].read_text())['pages']), 2)
        self.restarted = True
        again = self.client(timed_out, limits=Limits(self.tmp, clock=self.wall))
        self.assertEqual(self.labels(again), ['a', 'b', 'c', 'd', 'e'])
        self.assertEqual(self.asked(), [0, 1, 2, 2])
        self.assertEqual(self.files(), [])

    def test_a_list_resumes_with_the_size_of_its_next_page(self):
        """The open issues, up to 250 (``_graphql_nodes``): pages of 100, 100 and 50, stopped on
        the third by a 503; the read resumes from it, with ``$first`` 50, and gives each issue
        once, newest first. The same list with another limit is another logical read."""
        numbers = list(range(300, 0, -1))
        pager = GraphQLPager([[graphql_node({'number': n, 'title': f't{n}', 'labels': []})
                               for n in numbers[i:i + 100]] for i in range(0, 300, 100)],
                             issues)
        pager.fail[2] = (1, UNAVAILABLE)
        gh = self.client(pager)
        gh.READ_RETRY_PAUSES = ()
        with self.assertRaises(GitHubError):
            gh.open_issues(limit=250)
        self.assertEqual([variable(argv, 'first') for argv in self.calls], ['100', '100', '50'])
        self.assertEqual(len(self.files()), 1)
        # Another limit: from the first page, its own checkpoint.
        pager.fail[1] = (1, UNAVAILABLE)
        with self.assertRaises(GitHubError):
            gh.open_issues(limit=300)
        self.assertEqual(self.asked(pager)[3:], [0, 1])
        self.assertEqual(len(self.files()), 2)
        self.calls.clear()
        self.assertEqual([i['number'] for i in gh.open_issues(limit=250)], numbers[:250])
        self.assertEqual(self.asked(pager), [2])
        self.assertEqual(variable(self.calls[0], 'first'), '50')
        self.assertEqual(variable(self.calls[0], 'after'), 'C2')
        self.assertEqual(len(self.files()), 1)

    def test_the_comments_of_an_issue_resume_with_the_text_of_the_first_page(self):
        comment = [{'id': f'IC_{n}', 'author': {'login': 'brushtyler'}, 'body': f'c{n}'}
                   for n in range(5)]
        pager = GraphQLPager([comment[:2], comment[2:3], comment[3:]], view)
        pager.fail[1] = (1, SECONDARY)
        gh = self.client(pager)
        with self.assertRaises(GitHubRateLimited) as raised:
            gh.issue(7)
        self.wall.t += raised.exception.left
        read = gh.issue(7)
        self.assertEqual(read['comments'], comment)
        self.assertEqual((read['title'], read['state']), ('title of page 0', 'OPEN'))
        self.assertEqual(self.asked(pager), [0, 1, 1, 2])
        self.assertEqual(self.files(), [])

    def test_an_answer_a_new_attempt_would_not_change_drops_the_checkpoint(self):
        self.pager.fail[1] = (1, 'gh: Could not resolve to an issue with the number of 7.')
        gh = self.client(self.pager)
        with self.assertRaises(GitHubNotFound):
            gh.issue_history(7)
        self.assertEqual(self.files(), [])
        self.assertEqual(self.labels(gh), ['a', 'b', 'c', 'd', 'e'])
        self.assertEqual(self.asked(), [0, 1, 0, 1, 2])

    def test_a_read_in_one_page_records_nothing(self):
        self.pager.pages = [[labeled('a')]]
        self.assertEqual(self.labels(self.client(self.pager)), ['a'])
        self.assertEqual(self.asked(), [0])
        self.assertFalse((self.tmp / apipages.DIR).exists())
        self.assertEqual(self.logged, [])

    def test_without_the_wait_of_the_limit_there_is_no_checkpoint(self):
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            rc, out, err = self.pager.plain(argv)
            return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        read = GitHub('o/r', run=run).issue_history(7)
        self.assertEqual(len(read['label_events']), 5)
        self.assertEqual(len(calls), 3)
        self.assertFalse((self.tmp / apipages.DIR).exists())


class BackwardTests(GraphQLPagesCase):
    def test_a_timeline_read_backwards_resumes_backwards(self):
        """The additions of the "blocked by" read from the latest page backwards until the one
        of the open blocker #1, on the oldest: stopped on the second page by a 503, the read
        resumes from it with ``$before``, and the additions are each there once, oldest
        first."""
        pages = [[added(30 + i, 20) for i in range(3)], [added(20 + i, 15) for i in range(2)],
                 [added(1, 1), added(10, 2)]]
        pager = GraphQLPager(pages, dependencies, forwards=False)
        pager.fail[1] = (1, UNAVAILABLE)
        gh = self.client(pager)
        gh.READ_RETRY_PAUSES = ()
        with self.assertRaises(GitHubError):
            gh.issue_dependencies(7)
        [saved] = self.files()
        self.assertEqual(json.loads(saved.read_text())['next'], '[["before", "C1"]]')
        read = gh.issue_dependencies(7)
        self.assertEqual([a['number'] for a in read['added']], [1, 10, 20, 21, 30, 31, 32])
        self.assertEqual(read['blocked_by'][0]['number'], 1)
        self.assertEqual(self.asked(pager), [0, 1, 1, 2])
        self.assertEqual(variable(self.calls[2], 'before'), 'C1')
        self.assertEqual(self.files(), [])

    def test_a_backward_read_stops_once_the_blocks_have_their_addition(self):
        """#1 added on the latest page: no earlier page, no checkpoint."""
        pager = GraphQLPager([[added(1, 20)], [added(2, 1)]], dependencies, forwards=False)
        read = self.client(pager).issue_dependencies(7)
        self.assertEqual([a['number'] for a in read['added']], [1])
        self.assertEqual(self.asked(pager), [0])
        self.assertEqual(self.files(), [])


class CheckpointTests(GraphQLPagesCase):
    def interrupted(self, gh):
        """``issue_history(7)`` of ``gh`` stopped by a 503 on page 2, its checkpoint kept."""
        self.pager.fail[1] = (1, UNAVAILABLE)
        gh.READ_RETRY_PAUSES = ()
        with self.assertRaises(GitHubError):
            gh.issue_history(7)

    def test_another_identity_or_project_reads_from_the_first_page(self):
        self.interrupted(self.client(self.pager))
        for gh in (self.client(self.pager, key='other-app'),
                   self.client(self.pager, limits=Limits(self.tmp / 'other', clock=self.wall))):
            with self.subTest(identity=gh.limit.key, state_dir=gh.limit.state_dir):
                self.calls.clear()
                self.assertEqual(self.labels(gh), ['a', 'b', 'c', 'd', 'e'])
                self.assertEqual(self.asked(), [0, 1, 2])
        self.assertEqual(len(self.files()), 1)  # the checkpoint of the first identity stays
        self.assertEqual(self.files(self.tmp / 'other'), [])

    def test_another_issue_reads_from_the_first_page(self):
        gh = self.client(self.pager)
        self.interrupted(gh)
        self.calls.clear()
        gh.issue_history(8)
        self.assertEqual(self.asked(), [0, 1, 2])
        self.assertEqual(len(self.files()), 1)

    def test_a_stale_checkpoint_is_not_resumed(self):
        gh = self.client(self.pager)
        self.interrupted(gh)
        self.wall.t += apipages.MAX_AGE + 1
        self.calls.clear()
        self.assertEqual(self.labels(gh), ['a', 'b', 'c', 'd', 'e'])
        self.assertEqual(self.asked(), [0, 1, 2])
        self.assertEqual(self.files(), [])

    def test_a_checkpoint_that_cannot_be_parsed_is_logged_and_the_read_starts_again(self):
        gh = self.client(self.pager)
        self.interrupted(gh)
        [saved] = self.files()
        entry = json.loads(saved.read_text())
        for pages, nxt in ((['{not json'], entry['next']), (entry['pages'], 'not json'),
                           (entry['pages'], '[1]')):
            with self.subTest(pages=pages[0][:9], next=nxt):
                saved.write_text(json.dumps(dict(entry, pages=pages, next=nxt)))
                self.calls.clear()
                self.logged.clear()
                self.assertEqual(self.labels(gh), ['a', 'b', 'c', 'd', 'e'])
                self.assertEqual(self.asked(), [0, 1, 2])
                self.assertEqual(self.files(), [])
                [line] = self.logged
                self.assertTrue(line.startswith('gh api graphql (timeline of #7): the checkpoint '
                                                'of the paginated read could not be read ('))
                self.assertTrue(line.endswith('); read from the first page'))
