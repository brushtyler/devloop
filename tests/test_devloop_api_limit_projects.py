"""The limit of the GitHub API with two projects of the same installation (#1246, the residue of
#1158): two projects of devloop, each with its own state_dir, served by the same shared set of
apps, so by the same installation and the same limit of GitHub. The tests reproduce it offline,
with the answers of `gh` simulated, and record the properties of today without changing them.
The calls of the tests follow one another; none is sent while another is waiting for its answer:

- each project learns of the limit from a call of its own, sent and refused: after the limit of
  the first, the second sends one call for its identity, whatever process of it calls first, and
  nothing more until the end of the wait. With calls already sent when the limit is met, by
  another process of either project, those are refused too: the wait is read before a call and
  written after its answer, so one call per project is what these tests show, not a bound;
- each tells the primary limit, the secondary limit and the refusal of a permission apart, and
  waits for the end that GitHub declares;
- each opens its own episode in its own ``api-limit.json``, logs its own opening and its own end,
  and resumes at its own first call after the wait;
- each keeps its own checkpoints: the paginated reads, the cursor of `devloop watch`, the
  episodes.

The diagnosis: the calls are duplicated between the projects, one refused call for each project
that the first one's wait does not hold (``ExpectedTests``, marked as an expected failure), and so
are the episodes and the lines of the log, one for each project, in its own log: that one is the
log of each project, not a duplicate to remove. The coordination between the projects of the same
installation stays to be decided apart (#1158)."""

import math
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from devloop import apilimit, apipages
from devloop.apilimit import EXTENDED, OPENED, PRIMARY, SECONDARY, Limits
from devloop.github import GitHub, GitHubError, GitHubRateLimited
from devloop.watch import LIMITED, Watcher, load_state

from test_devloop_api_limit import (COMMENTS, NO_PRS, PERMISSION, PRIMARY_GRAPHQL, PRIMARY_REST,
                                    T0, Wall, included)
from test_devloop_api_limit import SECONDARY as SECONDARY_TEXT
from test_devloop_api_pages import Pager, comment
from test_devloop_watch import OPERATOR, TRUST, Clock, Gh246

# The app of the shared set: the same identity, and the same installation, in both projects.
SLUG = 'dl-dispatcher'
# The wait of the limit of the installation, from the call that spent its last call.
WAIT = 900
UNAVAILABLE = 'gh: Service Unavailable (HTTP 503)'
# The line of the baseline of the watch of each project, with its one open issue.
BASELINE = '10:00 watch baseline: 0 open PRs, 1 open issues'


class Installation:
    """One installation of a GitHub App on the repositories of two projects, and so one limit of
    the GitHub API. ``left`` is the calls it still answers (None: no limit near); once they are
    spent it refuses every call of either project for ``kind`` of limit, with the end of its wait
    in the headers as GitHub declares it, until ``until``, ``WAIT`` seconds after the first call
    refused; at ``until`` the hour starts again and it answers every call. With ``forbid`` it
    refuses every call for a permission, a 403 that names no limit. ``calls`` holds the project
    and the argv of each call it received."""

    def __init__(self, wall, kind):
        self.wall, self.kind = wall, kind
        self.left = self.until = None
        self.forbid = False
        self.calls = []

    def runner(self, project, answer):
        """The `gh` of ``project``: the refusal of the installation, else ``answer(argv)``, a
        ``(returncode, stdout, stderr)``."""
        def run(argv, **kwargs):
            self.calls.append((project, argv))
            rc, out, err = self.refusal(argv) or answer(argv)
            return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        return run

    def sent(self, project):
        """The calls of ``project`` the installation received."""
        return [argv for name, argv in self.calls if name == project]

    def refusal(self, argv):
        now = self.wall()
        if self.forbid:
            return 1, '', PERMISSION
        if self.until is not None and now >= self.until:
            self.until = self.left = None
        if self.until is None and self.left is not None:
            if self.left > 0:
                self.left -= 1
                return None
            self.until = now + WAIT
        if self.until is None:
            return None
        if self.kind == PRIMARY:
            headers = [('X-Ratelimit-Remaining', '0'),
                       ('X-Ratelimit-Reset', str(int(self.until)))]
            text = PRIMARY_GRAPHQL if argv[1:3] == ['api', 'graphql'] else PRIMARY_REST
        else:
            headers = [('Retry-After', str(math.ceil(self.until - now))),
                       ('X-Ratelimit-Remaining', '4000')]
            text = SECONDARY_TEXT
        return 1, included('403 Forbidden', headers, '{"message": "rate limit"}'), text


def answer(argv):
    """GitHub's answer to the reads of the tests: no open PR, one comment of #7."""
    return (0, NO_PRS, '') if argv[1:3] == ['api', 'graphql'] else (0, COMMENTS, '')


def issue(number, title):
    """An open issue of the operator, without labels, as the reads of the watch give it."""
    return {'number': number, 'title': title, 'labels': [],
            'author': {'login': OPERATOR, 'is_bot': False}}


def through(runner):
    """``answer`` of a runner of the form of ``Gh246.run``."""
    def answer(argv):
        done = runner.run(argv)
        return done.returncode, done.stdout, done.stderr
    return answer


class Project:
    """A project of devloop on the installation: its repository, its own state_dir with its
    ``Limits``, and its log, ``run.log`` of its clients."""

    def __init__(self, root, name, wall):
        self.name, self.repo, self.wall = name, f'o/{name}', wall
        self.state_dir = root / name
        self.state_dir.mkdir()
        self.limits = Limits(self.state_dir, clock=wall)
        self.logged = []

    def client(self, installation, answer=answer, process=False):
        """A client of the identity ``SLUG`` of the project; ``process``: of another process of
        it (`devloop watch` beside `devloop run`), with its own ``Limits`` on the same
        state_dir."""
        limits = Limits(self.state_dir, clock=self.wall) if process else self.limits
        return GitHub(self.repo, run=installation.runner(self.name, answer),
                      log=self.logged.append, sleep=lambda s: None, limit=limits.of(SLUG))

    def lines(self, word):
        return [line for line in self.logged if word in line]

    def checkpoints(self):
        folder = self.state_dir / apipages.DIR
        return sorted(folder.glob('*.json')) if folder.exists() else []


class ProjectsCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.wall = Wall()
        self.a = Project(self.tmp, 'a', self.wall)
        self.b = Project(self.tmp, 'b', self.wall)

    def limited(self, kind):
        """The installation of ``kind`` with no call left, and the clients of the two projects:
        the first project meets the limit at ``T0``, the second ten seconds later, each with a
        call of its own."""
        installation = Installation(self.wall, kind)
        installation.left = 0
        gha, ghb = self.a.client(installation), self.b.client(installation)
        with self.assertRaises(GitHubRateLimited) as first:
            gha.open_prs()
        self.assertEqual((first.exception.kind, first.exception.left), (kind, WAIT))
        self.wall.t += 10
        with self.assertRaises(GitHubRateLimited) as second:
            ghb.open_prs()
        self.assertEqual((second.exception.kind, second.exception.left), (kind, WAIT - 10))
        return installation, gha, ghb


class LimitTests(ProjectsCase):
    def test_a_primary_limit_with_a_declared_reset(self):
        self.each_waits_and_resumes(PRIMARY)

    def test_a_secondary_limit_with_a_retry_after(self):
        self.each_waits_and_resumes(SECONDARY)

    def each_waits_and_resumes(self, kind):
        """The first project meets the limit; the second, which the wait of the first does not
        hold, sends one call, refused, and then nothing until the end of the wait, in any of its
        processes. Each project has its own episode with the same end, the one GitHub declares,
        and its own line of the opening; each resumes at its own first call after the wait, in
        the order of their calls, and logs its own end."""
        installation, gha, ghb = self.limited(kind)
        # One call each, refused; no read of GET /rate_limit, since the answer declares the end.
        self.assertEqual([len(installation.sent(p)) for p in 'ab'], [1, 1])
        for project in (self.a, self.b):
            with self.subTest(project=project.name):
                hold = project.limits.held(SLUG)
                self.assertEqual((hold.kind, hold.since, hold.until, hold.declared),
                                 (kind, T0 if project is self.a else T0 + 10, T0 + WAIT, True))
                self.assertTrue((project.state_dir / apilimit.FILE).exists())
                [line] = project.lines('refused by the')
                self.assertIn(f'refused by the {kind} limit of the GitHub API', line)
                self.assertIn(f'{OPENED}: ', line)
                self.assertIn('declared by GitHub', line)
        # During the wait no call of either project is sent, from the client that met the limit
        # or from another process of the project, a read or a write.
        others = (self.a.client(installation, process=True),
                  self.b.client(installation, process=True))
        for elapsed in (60, 300, WAIT - 1):
            self.wall.t = T0 + elapsed
            for gh in (gha, ghb, *others):
                for call in (gh.open_prs, lambda gh=gh: gh.pr_comments(7),
                             lambda gh=gh: gh.comment(7, 'text')):
                    with self.assertRaises(GitHubRateLimited):
                        call()
        self.assertEqual(len(installation.calls), 2)
        self.assertEqual([len(p.lines('refused by the')) for p in (self.a, self.b)], [1, 1])
        # At the end of the wait: the first project calls, resumes and logs it; the episode of
        # the second, whose wait is over too, ends only at its own next call.
        self.wall.t = T0 + WAIT
        self.assertEqual(gha.open_prs(), [])
        self.assertEqual(len(self.a.lines('calls resumed')), 1)
        self.assertEqual(self.b.lines('calls resumed'), [])
        self.assertIsNone(self.b.limits.held(SLUG))
        self.assertIsNone(self.b.limits.episode(SLUG).resumed_at)
        self.wall.t += 5
        self.assertEqual([c['id'] for c in ghb.pr_comments(7)], [1])
        self.assertEqual(len(installation.calls), 4)
        for project, resumed in ((self.a, T0 + WAIT), (self.b, T0 + WAIT + 5)):
            with self.subTest(project=project.name):
                self.assertEqual(project.limits.episode(SLUG).resumed_at, resumed)
                [line] = project.lines('calls resumed')
                self.assertIn(f'calls resumed after the {kind} limit of the GitHub API for '
                              f'{SLUG}', line)

    def test_a_refusal_of_a_permission_holds_neither_project(self):
        """A 403 that names no limit: no wait in either project, each call sent and failed as
        before, no file of the waits and no line of the log."""
        installation = Installation(self.wall, PRIMARY)
        installation.forbid = True
        for project in (self.a, self.b):
            gh = project.client(installation)
            for _ in range(2):
                with self.assertRaises(GitHubError) as raised:
                    gh.open_prs()
                self.assertNotIsInstance(raised.exception, GitHubRateLimited)
        self.assertEqual([len(installation.sent(p)) for p in 'ab'], [2, 2])
        for project in (self.a, self.b):
            self.assertIsNone(project.limits.episode(SLUG))
            self.assertFalse((project.state_dir / apilimit.FILE).exists())
            self.assertEqual(project.logged, [])

    def test_each_project_tells_the_limits_apart_in_its_episode(self):
        """A secondary limit after the end of a primary one, on the same installation: in each
        project the first episode ends, the second is opened with its own kind; a refusal of a
        permission after it opens nothing."""
        installation, gha, ghb = self.limited(PRIMARY)
        self.wall.t = T0 + WAIT
        gha.open_prs()
        ghb.open_prs()
        installation.kind, installation.left = SECONDARY, 0
        self.wall.t += 10
        for gh in (gha, ghb):
            with self.assertRaises(GitHubRateLimited) as raised:
                gh.open_prs()
            self.assertEqual((raised.exception.kind, raised.exception.left), (SECONDARY, WAIT))
        for project in (self.a, self.b):
            with self.subTest(project=project.name):
                hold = project.limits.held(SLUG)
                self.assertEqual((hold.kind, hold.since, hold.step),
                                 (SECONDARY, T0 + WAIT + 10, 0))
                self.assertEqual([OPENED in line for line in project.lines('refused by the')],
                                 [True, True])
                self.assertEqual(project.lines(EXTENDED), [])
        self.wall.t += WAIT
        installation.forbid = True
        for project, gh in ((self.a, gha), (self.b, ghb)):
            with self.assertRaises(GitHubError) as raised:
                gh.open_prs()
            self.assertNotIsInstance(raised.exception, GitHubRateLimited)
            self.assertIsNone(project.limits.held(SLUG))
            self.assertIsNone(project.limits.episode(SLUG).resumed_at)


class CheckpointTests(ProjectsCase):
    def test_each_project_resumes_its_own_paginated_read(self):
        """The second project has a read of its comments stopped on page 2 by a 503; the first
        reads its page 1, and the installation refuses its page 2. Each keeps its checkpoint in
        its own state_dir, the second's resumed from page 2 and refused again, kept; after the
        wait each read starts from its own page 2, every comment once and in order."""
        installation = Installation(self.wall, SECONDARY)
        pagers = {'a': Pager('repos/o/a/issues/7/comments',
                             [comment(1) + comment(2), comment(3), comment(4)]),
                  'b': Pager('repos/o/b/issues/7/comments', [comment(5), comment(6), comment(7)])}
        gha = self.a.client(installation, pagers['a'])
        ghb = self.b.client(installation, pagers['b'])

        def asked(project):
            return [pagers[project].number(argv) for argv in installation.sent(project)]
        pagers['b'].fail[2] = (1, UNAVAILABLE)
        ghb.READ_RETRY_PAUSES = ()
        with self.assertRaises(GitHubError):
            ghb.pr_comments(7)
        self.assertIsNone(self.b.limits.episode(SLUG))
        installation.left = 1
        with self.assertRaises(GitHubRateLimited):
            gha.pr_comments(7)
        self.wall.t += 10
        with self.assertRaises(GitHubRateLimited):
            ghb.pr_comments(7)
        self.assertEqual((asked('a'), asked('b')), ([1, 2], [1, 2, 2]))
        saved = {}
        for project in (self.a, self.b):
            [saved[project.name]] = project.checkpoints()
        self.assertNotEqual(saved['a'].read_text(), saved['b'].read_text())
        self.assertIn('repos/o/a/issues/7/comments?page=2', saved['a'].read_text())
        self.assertIn('repos/o/b/issues/7/comments?page=2', saved['b'].read_text())
        # During the wait: nothing sent, each checkpoint as it was.
        before = {name: path.read_bytes() for name, path in saved.items()}
        self.wall.t = T0 + WAIT - 1
        for gh in (gha, ghb):
            with self.assertRaises(GitHubRateLimited):
                gh.pr_comments(7)
        self.assertEqual({name: path.read_bytes() for name, path in saved.items()}, before)
        self.assertEqual(len(installation.calls), 5)
        # After it: each from its own page 2, its checkpoint dropped.
        self.wall.t = T0 + WAIT
        self.assertEqual([c['id'] for c in gha.pr_comments(7)], [1, 2, 3, 4])
        self.assertEqual([c['id'] for c in ghb.pr_comments(7)], [5, 6, 7])
        self.assertEqual((asked('a'), asked('b')), ([1, 2, 2, 3], [1, 2, 2, 2, 3]))
        for project in (self.a, self.b):
            with self.subTest(project=project.name):
                self.assertEqual(project.checkpoints(), [])
                self.assertIn('gh api repos/o/{0}/issues/7/comments: resumed from page 2, after '
                              'the 1 pages of the checkpoint of {1}'.format(project.name, SLUG),
                              project.logged)

    def test_the_watch_of_each_project_waits_and_keeps_its_cursor(self):
        """Each project has its `devloop watch` with a state of its own: an open issue of its
        own. `devloop run` of the first project meets the limit. Its watch sends nothing; that
        of the second, which the wait of the first does not hold, sends one call, refused, and
        its `devloop run` then nothing. Both rounds are ``LIMITED``, each cursor stays as the
        latest complete round left it. During the wait each repository changes: after it each
        watch reports the events of its own project once, compared with its own state and not
        from a new baseline, and each episode ends in its own project."""
        installation = Installation(self.wall, PRIMARY)
        issues = {'a': 5, 'b': 8}
        for project in (self.a, self.b):
            number = issues[project.name]
            project.runner, project.err, project.out = Gh246(), [], []
            project.runner.issues = [issue(number, f'Crash of {project.name}')]
            project.clock = Clock()
            project.cursor = project.state_dir / 'watch-state.json'
            project.watcher = Watcher(
                project.client(installation, through(project.runner), process=True), TRUST,
                project.cursor, now=project.clock.now, out=project.out.append,
                err=project.err.append)
            self.assertEqual(project.watcher.round(), [])
            self.assertEqual(project.out, [BASELINE])
            self.assertEqual(sorted(load_state(project.cursor)['issues']), [str(number)])
        saved = {p.name: p.cursor.read_bytes() for p in (self.a, self.b)}
        self.assertNotEqual(saved['a'], saved['b'])
        installation.left = 0
        with self.assertRaises(GitHubRateLimited):
            self.a.client(installation).open_prs()
        sent = {p: len(installation.sent(p)) for p in 'ab'}
        self.assertIs(self.a.watcher.round(), LIMITED)
        self.assertEqual(len(installation.sent('a')), sent['a'])
        self.wall.t += 10
        self.assertIs(self.b.watcher.round(), LIMITED)
        self.assertEqual(len(installation.sent('b')), sent['b'] + 1)
        with self.assertRaises(GitHubRateLimited):
            self.b.client(installation).open_prs()
        self.assertEqual(len(installation.sent('b')), sent['b'] + 1)
        for project, left in ((self.a, WAIT), (self.b, WAIT - 10)):
            with self.subTest(project=project.name):
                self.assertEqual(project.watcher.limited, left)
                self.assertEqual(project.cursor.read_bytes(), saved[project.name])
                self.assertIn('devloop watch: round stopped by the primary limit of the GitHub '
                              f'API: next round in {left}s', project.err)
                self.assertEqual(len(project.lines('refused by the')), 1)
        # During the wait the issue of each project is closed and another one is opened, each in
        # its own repository; a round of either watch, its clock moved on, sends nothing and
        # keeps its cursor.
        opened = {'a': 6, 'b': 9}
        for project in (self.a, self.b):
            project.runner.states[issues[project.name]] = {'state': 'closed',
                                                           'state_reason': 'completed'}
            project.runner.issues = [issue(opened[project.name], f'Bug of {project.name}')]
        self.wall.t = T0 + WAIT - 1
        for project in (self.a, self.b):
            project.clock.t = WAIT - 1
            self.assertIs(project.watcher.round(), LIMITED)
            self.assertEqual(project.cursor.read_bytes(), saved[project.name])
        self.assertEqual({p: len(installation.sent(p)) for p in 'ab'},
                         {'a': sent['a'], 'b': sent['b'] + 1})
        # After the wait: each watch compares with its own state and reports the events of its
        # own project, and ends the episode of its own project only.
        self.wall.t = T0 + WAIT
        for project in (self.a, self.b):
            project.clock.t = WAIT
        self.assertEqual(self.a.watcher.round(), [
            'new issue #6 [] Bug of a', 'issue #5 closed (completed): Crash of a'])
        self.assertIsNotNone(self.a.limits.episode(SLUG).resumed_at)
        self.assertIsNone(self.b.limits.episode(SLUG).resumed_at)
        self.assertEqual(self.b.watcher.round(), [
            'new issue #9 [] Bug of b', 'issue #8 closed (completed): Crash of b'])
        self.assertIsNotNone(self.b.limits.episode(SLUG).resumed_at)
        for project in (self.a, self.b):
            with self.subTest(project=project.name):
                # Once: the next round has no news, and the baseline stays the first one.
                self.assertEqual(project.watcher.round(), [])
                self.assertEqual(project.out, [BASELINE])
                self.assertEqual(sorted(load_state(project.cursor)['issues']),
                                 [str(opened[project.name])])
                self.assertEqual(sorted(p.name for p in project.state_dir.iterdir()),
                                 [apilimit.FILE, apilimit.LOCK, 'watch-state.json'])


class ExpectedTests(ProjectsCase):
    @unittest.expectedFailure
    def test_the_second_project_sends_no_call_during_the_wait_of_the_first(self):
        # What the diagnosis of #1246 finds undesired, marked as an expected failure: the wait
        # of the first project is in its own state_dir, so the second, on the same installation
        # and so under the same limit, sends a call of its own into it, refused, and with N
        # projects calling one after the other N - 1 calls, more with calls already sent;
        # GitHub asks not to call during a secondary limit. Today the
        # call is sent (``LimitTests``): the assertion fails. A coordination between the
        # projects of the same installation, still to be decided (#1158), makes this test
        # pass, and its decorator goes away.
        installation, _, _ = self.limited(SECONDARY)
        self.assertEqual(installation.sent('b'), [])


if __name__ == '__main__':
    unittest.main()
