"""The offline check of the rollout of the wait on the limit of the GitHub API (#1259, after
#1158): a candidate commit that carries #1164 (the shared wait), #1222 (the checkpoints of the
paginated reads) and #1229 (the reuse of the reads) passes these tests before a project pinned
to a tag moves to it (``ops/host/migrate.md``, «Qualificare un candidato dell'attesa sul limite
dell'API (#1259)»).

The run loop (``runloop.Loop``) of two projects of the same installation (the fixtures of #1247,
each project with its own state_dir), with real components of devloop in each tick: the client
of GitHub with the wait of the state_dir and the checkpoints of its paginated reads, the ledger
with the journal of the turns, and the reader of the events (``events.Producer``) with the
cursor of its watcher. The answers of `gh` are simulated; nothing leaves the process.

- The loop goes through three ticks stopped by the limit (403 with the quota at zero), then a
  tick that succeeds: the read resumes from its checkpoint, the turn left open is found in the
  journal, the events are compared with the cursor; every comment, label, record and event once.
- A stop of the service during the wait, and the restart that waits for the rest of it.
- A definitive error, not a limit: failed ticks, no wait, the stop of the loop with its alert.

Each check fails when the keeping of the checkpoints or of the cursors is taken out in memory,
or when the definitive error is taken for a wait: the ``Broken…`` tests patch them and expect
the failure, as ``RollbackTests`` does for the cursor of the rollback.

Two cases of the same episode, each with the properties of today and, marked as an expected
failure while it is missing, the one asked by an issue of its own (``Expected…``):

- (a) the resumption of a publication: a turn of the implementer of the dispatcher that ended,
  its outcomes ready, meets the limit while they are published. After the wait no new turn of
  the agent and nothing twice (``PublicationTests``), and the outcomes are published once
  (``ExpectedPublicationTests``, #1262);
- (b) the notices of an episode: one line opens it and one ends it for the identity, none for
  the calls not sent during the wait, and a line of diagnostics for each tick refused again at
  the end of a wait (``NoticeTests``): one notice for the episode (``ExpectedNoticeTests``, no
  longer an expected failure since #1263)."""

import contextlib
import dataclasses
import functools
import json
import os
import re
import signal
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import mock

from devloop import apilimit, apipages, events, github, runloop, watch
from devloop.apilimit import PRIMARY, SECONDARY
from devloop.dispatch_actions import PendingPushes
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubRateLimited
from devloop.journal import RETURNED, TurnJournal
from devloop.ledger import Ledger, entries, open_turns
from devloop.markdown import read_marker
from devloop.planning import Snapshot
from devloop.watch import load_state
from devloop.workspace import TransientPushError

from helpers.devloop_fakes import PORT_METHODS
from test_devloop_api_limit_projects import SLUG, WAIT, Installation, ProjectsCase, issue
from test_devloop_api_limit import included
from test_devloop_api_pages import comment, link
from test_devloop import CFG, FakeRunner, implemented, ready
from test_devloop_ledger import LedgerGH, TreeWS, ledger_records
from test_devloop_run import Clock as LoopClock
from test_devloop_run import LoopCase
from test_devloop_watch import TRUST, Gh246

# The login of the dispatcher's app of the shared set, the author of its records.
DISPATCHER = f'{SLUG}[bot]'
# The issue with the turn left open, and the issues of the watch, before and after the wait.
TURN, CLOSED, OPENED = 7, 5, 6
LABEL = 'agent:triage'
STOPPED = ('tick stopped by the primary limit of the GitHub API: next tick in {} seconds, at the '
           'end of its wait; not counted as a failed tick')


def signed(login):
    return login == DISPATCHER


class Shared(Installation):
    """``Installation`` whose `gh` gives the answer the stdin of the call too: the body of a
    comment."""

    def runner(self, project, answer):
        def run(argv, input=None, **kwargs):
            self.calls.append((project, argv))
            rc, out, err = self.refusal(argv) or answer(argv, input)
            return SimpleNamespace(returncode=rc, stdout=out, stderr=err)
        return run

    def exhaust(self):
        """No call left from now on: the next one is refused, and opens a wait of ``WAIT``."""
        self.until, self.left = None, 0


class Repository:
    """The repository of a project as its `gh` answers: issue ``TURN`` with four comments of the
    operator and those written on it, read two a page; the comments written (``posted``), the
    edits (``edited``) and the labels (``labelled``); the reads of the watch answered by
    ``runner`` (``Gh246``). ``then``: what happens right after a page of issue ``TURN`` is
    served, once (page → callable)."""

    PER_PAGE = 2

    def __init__(self, repo):
        self.repo = repo
        self.thread = {TURN: [json.loads(comment(cid)) for cid in range(1, 5)]}
        self.posted, self.edited, self.labelled = [], [], []
        self.then = {}
        self.runner = Gh246()
        self.runner.issues = [issue(CLOSED, f'Crash of {repo}')]
        self.endpoint = f'repos/{repo}/issues/{TURN}/comments'

    def number(self, argv):
        """The page of issue ``TURN`` that ``argv`` asks for, or None."""
        if argv[2] == self.endpoint:
            return 1
        if argv[2].startswith(self.endpoint + '?page='):
            return int(argv[2].rsplit('=', 1)[1])
        return None

    def __call__(self, argv, stdin):
        if argv[2] == '-X':
            return self.write(argv[3], argv[4], argv, stdin)
        if self.number(argv) is not None:
            return self.page(self.number(argv))
        done = self.runner.run(argv)
        return done.returncode, done.stdout, done.stderr

    def page(self, number):
        thread = self.thread[TURN]
        chunk = thread[(number - 1) * self.PER_PAGE:number * self.PER_PAGE]
        more = number * self.PER_PAGE < len(thread)
        headers = [link(self.endpoint, number + 1)] if more else []
        body = ''.join(json.dumps(c) + '\n' for c in chunk)
        if number in self.then:
            self.then.pop(number)()
        return 0, included('200 OK', headers, body), ''

    def write(self, method, path, argv, stdin):
        if method == 'POST' and path.endswith('/comments'):
            number = int(path.split('/')[-2])
            cid = 1000 + len(self.posted)
            self.posted.append((number, stdin))
            self.thread.setdefault(number, []).append(
                {'id': cid, 'author': {'login': DISPATCHER}, 'body': stdin,
                 'created_at': '2026-12-23T00:00:00Z', 'updated_at': '2026-12-23T00:00:00Z',
                 'url': f'u{cid}'})
            return 0, json.dumps({'id': cid}), ''
        if method == 'PATCH' and '/issues/comments/' in path:
            cid = int(path.rsplit('/', 1)[1])
            self.edited.append(cid)
            for thread in self.thread.values():
                for c in thread:
                    if c['id'] == cid:
                        c['body'] = stdin
            return 0, '{}', ''
        if method == 'POST' and path.endswith('/labels'):
            self.labelled.append((int(path.split('/')[-2]),
                                  [a.split('=', 1)[1] for a in argv if a.startswith('labels[]=')]))
            return 0, '[]', ''
        raise AssertionError(argv)

    def change(self):
        """During the wait issue ``CLOSED`` is closed and issue ``OPENED`` opened."""
        self.runner.states[CLOSED] = {'state': 'closed', 'state_reason': 'completed'}
        self.runner.issues = [issue(OPENED, f'Bug of {self.repo}')]

    def records(self, number):
        """The ledger records of the dispatcher on ``number``."""
        return [r for _, r in entries(self.thread.get(number, []), signed)]

    def published(self):
        """What the dispatcher wrote: the comments that are no ledger record, the labels, the
        records of the turns."""
        notices = [(n, body) for n, body in self.posted if read_marker(body, 'ledger') is None]
        return notices, list(self.labelled), self.records(TURN)


class Served:
    """A process of devloop for ``project`` (its `devloop run`), everything from its state_dir
    as a start of the service finds it: a client of the installation with the wait of the
    state_dir and the checkpoints of its reads, the ledger with the journal of the turns, the
    reader of the events with the cursor of its watcher."""

    def __init__(self, project, installation, repository, wall):
        def now():
            return datetime.fromtimestamp(wall(), timezone.utc)
        self.log = []
        self.gh = project.client(installation, repository, process=True)
        self.ledger = Ledger(self.gh, clock=wall, state_dir=project.state_dir, signed=signed)
        self.watcher = loop_watcher(self.gh, project.state_dir, now, self.log)
        self.producer = events.Producer(self.watcher, events.Stream(project.state_dir, now=now),
                                        log=self.log.append)

    def tick(self):
        """The turns left open, as the start of a tick of the dispatcher checks them
        (``Dispatcher._flag_incomplete``): on each issue the journal still traces, the turns
        without an outcome made uncertain, the records never closed marked incomplete; then the
        events since the cursor, and a notice and a label on each new issue. Returns the issues
        it published on."""
        journal = self.ledger.journal
        for number in self.ledger.pending():
            if any(t['number'] == number and t['outcome'] is None
                   for t in journal.turns().values()):
                journal.uncertain(number)
            for comment_id, record in open_turns(self.gh.issue_comments(number), signed):
                self.ledger.flag_incomplete(number, comment_id, record)
            self.ledger.settle(number)
        lines = self.producer.step()
        if lines is None:
            raise RuntimeError('the read of the events did not complete')
        published = []
        for line in lines:
            found = re.match(r'new issue #(\d+) ', line)
            if found:
                number = int(found.group(1))
                self.gh.comment(number, f'Seen: {line}')
                self.gh.edit_labels(number, add=[LABEL])
                published.append(number)
        return published


def loop_watcher(gh, state_dir, now, log):
    """The loop's own watcher (``runloop.WATCH_STATE_FILE``) in ``state_dir``."""
    return watch.Watcher(gh, TRUST, state_dir / runloop.WATCH_STATE_FILE, now=now,
                         out=log.append, err=log.append)


class Sleeper(LoopClock):
    """The clock of the loop that moves the wall of the installation with it: after each sleep
    it runs, once, the alarms whose time has come."""

    def __init__(self, wall):
        super().__init__()
        self.wall, self.alarms = wall, []

    def at(self, delay, action):
        self.alarms.append((self.wall.t + delay, action))

    def sleep(self, seconds):
        super().sleep(seconds)
        self.wall.t += seconds
        due = [a for a in self.alarms if a[0] <= self.wall.t]
        self.alarms = [a for a in self.alarms if a[0] > self.wall.t]
        for _, action in due:
            action()


class RolloutCase(ProjectsCase, LoopCase):
    def setUp(self):
        LoopCase.setUp(self)
        ProjectsCase.setUp(self)
        self.clock = Sleeper(self.wall)
        # The quota of the installation at zero: 403, X-Ratelimit-Remaining 0 and its reset.
        self.installation = Shared(self.wall, PRIMARY)
        self.repos = {p.name: Repository(p.repo) for p in (self.a, self.b)}

    def served(self, project):
        return Served(project, self.installation, self.repos[project.name], self.wall)

    def run_loop(self, ticks):
        """One run of the loop, until the ticks run out or a stop: its exit code."""
        self.logs, self.clock.slept, self.events = [], [], []
        code = self.loop(ticks).run()
        self.stop.unlink(missing_ok=True)
        return code

    def previous(self, project):
        """The process before: the first round of the events (the baseline of the cursor) and
        a turn opened on issue ``TURN``, never closed: the process ends while it runs."""
        served = self.served(project)
        self.assertEqual(served.producer.step(), [])
        served.ledger.open_turn(TURN, kind='implement', agent='claude', identity=SLUG,
                                mode='write', model='m1', effort='high', fallback_for=None,
                                label='agent:working')
        self.assertEqual(self.journal(project), [TURN])

    def journal(self, project):
        return TurnJournal(project.state_dir).pending()

    def asked(self, project):
        """The pages of the read of issue ``TURN`` that ``project`` sent, refused or not."""
        repo = self.repos[project.name]
        return [repo.number(argv) for argv in self.installation.sent(project.name)
                if repo.number(argv) is not None]

    def cursor(self, project):
        return project.state_dir / runloop.WATCH_STATE_FILE

    def stream(self, project):
        path = project.state_dir / events.DIRECTORY / events.CURRENT
        lines = path.read_text().splitlines() if path.exists() else []
        return [line.split(' ', 2)[2] for line in lines]

    def files(self, project):
        return {p.relative_to(project.state_dir): p.read_bytes()
                for p in sorted(project.state_dir.rglob('*')) if p.is_file()}

    def observe(self, project, seen):
        """What the state_dir of ``project`` keeps during a wait, in ``seen``."""
        def look():
            seen.update(checkpoints=[p.read_text() for p in project.checkpoints()],
                        pending=self.journal(project), cursor=self.cursor(project).read_bytes(),
                        held=project.limits.held(SLUG))
        return look

    def assert_kept(self, project, seen, cursor):
        """During the wait: the checkpoint of the read on page 2, the turn still traced, the
        cursor of the latest complete round, the wait held."""
        self.assertEqual(len(seen['checkpoints']), 1,
                         'the checkpoint of the paginated read is not kept during the wait')
        self.assertIn(f'{self.repos[project.name].endpoint}?page=2', seen['checkpoints'][0])
        self.assertEqual(seen['pending'], [TURN], 'the turn left open is not traced')
        self.assertEqual(seen['cursor'], cursor, 'the cursor of the events is not kept')
        self.assertIsNotNone(seen['held'])

    def assert_resumed(self, project, pages):
        """After the resume: the read from page 2 of its checkpoint, the turn marked incomplete
        once, the events of the wait once, against the cursor, and a notice and a label once."""
        repo = self.repos[project.name]
        self.assertEqual(self.asked(project), pages,
                         'the read did not resume from its checkpoint')
        self.assertIn(f'gh api {repo.endpoint}: resumed from page 2, after the 1 pages of the '
                      f'checkpoint of {SLUG}', project.logged)
        self.assertEqual(project.checkpoints(), [])
        self.assertEqual(self.journal(project), [])
        self.assertEqual(self.stream(project), [f'new issue #{OPENED} [] Bug of {project.repo}',
                                                f'issue #{CLOSED} closed (completed): Crash of '
                                                f'{project.repo}'],
                         'the events since the cursor, once')
        self.assertEqual(sorted(load_state(self.cursor(project))['issues']), [str(OPENED)],
                         'the cursor of the events is not kept after the resume')
        self.assertIsNotNone(project.limits.episode(SLUG).resumed_at)
        self.assert_published(project)

    def assert_published(self, project):
        notices, labels, turns = self.repos[project.name].published()
        self.assertEqual([n for n, _ in notices], [OPENED], 'a notice published twice')
        self.assertEqual(labels, [(OPENED, [LABEL])], 'a label published twice')
        self.assertEqual([(t['kind'], t['state']) for t in turns], [('implement', 'incomplete')],
                         'a record of the turn written twice')
        self.assertEqual(len(self.repos[project.name].edited), 1)

    def restarted(self, project):
        """Another start of the service after the resume: nothing is published again."""
        before = (self.repos[project.name].published(), self.stream(project))
        self.assertEqual(self.run_loop([self.served(project).tick]), 0)
        self.assertEqual((self.repos[project.name].published(), self.stream(project)), before,
                         'a start after the resume published again')


class Scenarios(RolloutCase):
    """The scenarios of the check; ``broken`` patches devloop after the process before the
    limit (``BrokenTests``). No ``subTest`` in them: a failure must reach the caller."""

    def _rollout(self, broken=contextlib.nullcontext()):
        """Each project, one after the other on the same installation: at page 1 of the read
        of the turn left open the installation spends its last call, page 2 is refused; the
        ticks at the end of the first two waits are refused again; the fourth tick succeeds.
        The state_dir of the other project stays as it was."""
        for project in (self.a, self.b):
            self.previous(project)
        with broken:
            for project, other in ((self.a, self.b), (self.b, self.a)):
                self._limited(project, other)
            for project in (self.a, self.b):
                self.restarted(project)

    def _limited(self, project, other):
        repo, served = self.repos[project.name], self.served(project)
        untouched, cursor = self.files(other), self.cursor(project).read_bytes()
        repo.then[1] = self.installation.exhaust
        seen = {}
        self.clock.at(300, repo.change)
        self.clock.at(300, self.observe(project, seen))

        def refused_again():
            self.installation.exhaust()
            return served.tick()
        code = self.run_loop([served.tick, refused_again, refused_again, served.tick,
                              served.tick])
        self.assertEqual(code, 0)
        self.assertEqual(self.alerts, [])
        self.assertEqual([line for line in self.logs if 'tick failed' in line], [])
        self.assertEqual(self.logs.count(STOPPED.format(WAIT)), 3)
        self.assertEqual(sum(self.clock.slept), 3 * WAIT)
        self.assertEqual([e for e in self.events if e[0] == 'tick'],
                         [('tick', n) for n in range(1, 6)])
        self.assert_kept(project, seen, cursor)
        self.assert_resumed(project, [1, 2, 2, 2, 2, 3])
        self.assertEqual(self.files(other), untouched, 'the state_dir of the other project')

    def _stopped(self, broken=contextlib.nullcontext()):
        """`devloop run` stopped by SIGTERM during the wait, 300 s into it: no other tick, no
        failure, the state kept. The restart finds the wait in the state_dir: it sends nothing
        until its end, 600 s later, then resumes."""
        project, repo = self.a, self.repos['a']
        self.previous(project)
        with broken:
            cursor = self.cursor(project).read_bytes()
            served = self.served(project)
            repo.then[1] = self.installation.exhaust
            seen = {}
            self.clock.at(300, self.observe(project, seen))
            self.clock.at(300, lambda: os.kill(os.getpid(), signal.SIGTERM))
            self.assertEqual(self.run_loop([served.tick, served.tick]), 0)
            self.assertEqual(self.events, [('tick', 1)])
            self.assertIn('stop requested (SIGTERM): no further tick', self.logs)
            self.assertEqual(sum(self.clock.slept), 300)
            self.assert_kept(project, seen, cursor)
            notices, labels, turns = repo.published()
            self.assertEqual((notices, labels), ([], []))
            self.assertEqual([(t['kind'], t['state']) for t in turns], [('implement', 'open')])
            repo.change()
            sent = [len(self.installation.calls)]
            restarted = self.served(project)

            def first():
                try:
                    return restarted.tick()
                finally:
                    sent.append(len(self.installation.calls))
            self.assertEqual(self.run_loop([first, restarted.tick]), 0)
            self.assertEqual(sent[1], sent[0], 'a call sent during the wait after the restart')
            self.assertIn(STOPPED.format(WAIT - 300), self.logs)
            self.assertEqual(sum(self.clock.slept), WAIT - 300)
            self.assert_resumed(project, [1, 2, 2, 3])
            self.restarted(project)

    def _definitive(self, broken=contextlib.nullcontext()):
        """A refusal of a permission (a 403 that names no limit) from page 2 of the read on:
        each tick fails, with the backoff of the failures, and the third stops the loop with
        its alert (exit 4). No wait is opened; the turn stays traced, the cursor as it was,
        nothing published."""
        project, repo = self.a, self.repos['a']
        self.previous(project)
        with broken:
            cursor = self.cursor(project).read_bytes()
            served = self.served(project)
            repo.then[1] = lambda: setattr(self.installation, 'forbid', True)
            code = self.run_loop([served.tick, served.tick, served.tick])
            self.assertEqual(code, runloop.FAILED, 'the definitive error was taken for a wait')
            self.assertEqual(len(self.alerts), 1)
            self.assertEqual([line for line in self.logs if 'tick stopped by the' in line], [])
            self.assertIn('tick failed (3 in a row)', ' '.join(self.logs))
            self.assertEqual(sum(self.clock.slept), 60 + 300)
            self.assertIsNone(project.limits.episode(SLUG))
            self.assertFalse((project.state_dir / apilimit.FILE).exists())
            self.assertEqual(self.asked(project), [1, 2, 1, 1])
            self.assertEqual(project.checkpoints(), [])
            self.assertEqual(self.journal(project), [TURN])
            self.assertEqual(self.cursor(project).read_bytes(), cursor)
            self.assertEqual(len(repo.posted), 1)  # the record of the turn, before
            self.assertEqual((repo.edited, repo.labelled), ([], []))


class RolloutTests(Scenarios):
    def test_the_loop_waits_three_limits_then_each_project_resumes_its_own_state(self):
        self._rollout()

    def test_a_stop_of_the_service_during_the_wait_and_the_restart(self):
        self._stopped()

    def test_a_definitive_error_is_no_wait(self):
        self._definitive()


def no_checkpoint(self, pages, nxt):
    """``apipages.Checkpoint.save`` that keeps nothing."""


def no_cursor(path, state):
    """``watch.save_state`` that keeps nothing."""


class BrokenTests(Scenarios):
    """The checks of ``RolloutTests`` fail when devloop loses what they check: each patch, in
    memory, from the process after the one before the limit."""

    SCENARIOS = ('_rollout', '_stopped')

    def fails(self, scenario, patch, message):
        with self.assertRaises(AssertionError) as caught:
            getattr(self, scenario)(patch)
        self.assertIn(message, str(caught.exception))

    def each(self, patch, message):
        for scenario in self.SCENARIOS:
            with self.subTest(scenario=scenario):
                self.setUp()
                self.fails(scenario, patch(), message)

    def test_without_the_checkpoints_the_check_fails(self):
        self.each(lambda: mock.patch.object(apipages.Checkpoint, 'save', no_checkpoint),
                  'the checkpoint of the paginated read is not kept')

    def test_without_the_cursor_saved_the_check_fails(self):
        self.each(lambda: mock.patch.object(watch, 'save_state', no_cursor),
                  'the cursor of the events is not kept after the resume')

    def test_without_the_cursor_read_the_check_fails(self):
        self.each(lambda: mock.patch.object(events, 'load_state', lambda path: None),
                  'the events since the cursor, once')

    def test_a_definitive_error_taken_for_a_wait_fails_the_check(self):
        waits = {
            # The loop takes any failed tick for a limit.
            'loop': lambda: mock.patch.object(runloop, 'rate_limited', lambda exc: (
                GitHubRateLimited('gh api: refused', SECONDARY, 60))),
            # The client takes the refusal of a permission for a limit.
            'client': lambda: mock.patch.object(github, 'api_limit', lambda text: SECONDARY)}
        for where, patch in waits.items():
            with self.subTest(where=where):
                self.setUp()
                self.fails('_definitive', patch(), 'the definitive error was taken for a wait')


# The calls of the ports that write, as ``GitHub._gh`` tells them (``write``).
WRITES = frozenset({'comment', 'edit_comment', 'submit_review', 'create_pr', 'edit_pr_title'})
READY, WORKING = CFG.labels.ready, CFG.labels.working


class LimitedGH(LedgerGH):
    """``LedgerGH`` (comments with ids, the records of the ledger) whose every call of the ports
    is first a call of the installation, sent by ``client``, a real client of the project with
    the wait of its state_dir: refused, or not sent during the wait, it raises
    ``GitHubRateLimited`` and the fake changes nothing; answered, the fake answers it."""

    def __init__(self, client):
        super().__init__()
        self.client = client


def _gated(name, method):
    @functools.wraps(method)
    def call(self, *args, **kwargs):
        self.client._gh('api', f'repos/{self.client.repo}/{name}', write=name in WRITES)
        return method(self, *args, **kwargs)
    return call


for _name in sorted(PORT_METHODS):
    if hasattr(LedgerGH, _name):
        setattr(LimitedGH, _name, _gated(_name, getattr(LedgerGH, _name)))


class Concluded(FakeRunner):
    """The agent CLI: each turn returns its output, and the installation has then spent its last
    call (``Shared.exhaust``): the limit arrives while devloop publishes what the turn made."""

    def __init__(self, installation, *outputs):
        super().__init__(*outputs)
        self.installation = installation

    def run(self, *args, **kwargs):
        try:
            return super().run(*args, **kwargs)
        finally:
            self.installation.exhaust()


class PublicationCase(RolloutCase):
    """Case (a) of the check (#1259): the dispatcher of project a (``Dispatcher`` with the
    ledger and the journal of its state_dir) takes issue ``TURN``; the turn of the implementer
    ends, its outcomes ready (the commit tested, the records, the PR to open), and the limit
    arrives while they are published. Then two ticks refused again at the end of their wait,
    and one that succeeds. ``publishing`` returns the dispatcher of the last tick; with
    ``restart`` the ticks after the first are of another one, on the same state_dir, as after
    a restart of the service during the wait."""

    def publishing(self, restart=False):
        project = self.a
        self.gh = LimitedGH(project.client(self.installation, lambda argv, stdin: (0, '{}', '')))
        self.gh.labels[TURN] = {READY}
        self.runner = Concluded(self.installation, implemented())
        self.dispatched = []
        ws = TreeWS()

        def dispatcher():
            made = Dispatcher(dataclasses.replace(CFG, state_dir=str(project.state_dir)),
                              self.gh, ws, self.runner, log=self.dispatched.append,
                              clock=self.wall,
                              ledger=Ledger(self.gh, clock=self.wall, state_dir=project.state_dir),
                              pending_pushes=PendingPushes(project.state_dir))
            made.snapshot = self.snapshot
            return made
        first = dispatcher()
        d = dispatcher() if restart else first

        def refused_again():
            self.installation.exhaust()
            return d.tick()
        code = self.run_loop([first.tick, d.tick, refused_again, refused_again, d.tick])
        self.assertEqual(code, 0)
        self.assertEqual(self.alerts, [])
        self.assertEqual([line for line in self.logs if 'tick failed' in line], [])
        self.assertEqual(self.logs.count(STOPPED.format(WAIT)), 3)
        self.assertEqual(sum(self.clock.slept), 3 * WAIT)
        self.assertIsNotNone(project.limits.episode(SLUG).resumed_at)
        # The turn ended with its output: the journal of the state_dir has its outcome.
        [turn] = TurnJournal(project.state_dir).turns().values()
        self.assertEqual((turn['number'], turn['kind'], turn['outcome']),
                         (TURN, 'implement', RETURNED))
        self.assertIn(f'gh api repos/{project.repo}/edit_comment: refused by the {PRIMARY} '
                      f'limit of the GitHub API; no call of {SLUG} until the end of the wait, '
                      f'{apilimit.OPENED}: ', ' '.join(project.logged))
        return d

    def snapshot(self):
        """The issues as a snapshot reads them, from the labels of ``TURN``, after a read of the
        open PRs, a call as any other."""
        self.gh.open_prs()
        labels = self.gh.labels.get(TURN, set())
        return Snapshot([], [ready(TURN, labels=labels)] if READY in labels else [],
                        [TURN] if WORKING in labels and not self.gh.created else [])

    def thread(self, kind=None):
        return ledger_records(self.gh.thread.get(TURN, []), kind)

    def notices(self):
        """The escalations of the dispatcher on issue ``TURN``."""
        return [read_marker(c['body'], 'notice')['class'] for c in self.gh.thread.get(TURN, [])
                if read_marker(c['body'], 'notice') is not None]

    def assert_published_once(self):
        """The outcomes of the turn published once, without a new turn nor an escalation: the
        PR, the record of the turn closed, the verification and the labels."""
        self.assertEqual(len(self.runner.calls), 1, 'a new turn of the agent')
        self.assertEqual([created['head'] for created in self.gh.created],
                         [f'agent/issue-{TURN}'], 'the PR of the turn is not opened once')
        self.assertEqual(self.notices(), [])
        [record] = self.thread('turn')
        self.assertEqual(record['state'], 'closed')
        self.assertEqual([r['outcome'] for r in self.thread('verification')], ['pass'])
        self.assertEqual(self.gh.labels[100], {CFG.labels.review})
        self.assertEqual(self.gh.label_log[(100, CFG.labels.review)], [self.gh.labeler])
        self.assertNotIn(WORKING, self.gh.labels[TURN])

    def history_fails(self, error):
        """From 300 seconds, during the wait, the next read of the history of an issue raises
        ``error``, once; the others answer. Returns the issues whose read raised it."""
        failed = []

        def arm():
            history = self.gh.issue_history

            def read(number):
                if not failed:
                    failed.append(number)
                    raise error
                return history(number)
            self.gh.issue_history = read
        self.clock.at(300, arm)
        return failed


class PublicationTests(PublicationCase):
    def test_after_the_wait_no_new_turn_and_nothing_twice(self):
        """After the ticks stopped by the limit, the successful tick runs no new turn of the
        agent and writes nothing twice: one record of each kind, one PR, the push kept gone. A
        later tick publishes nothing more, and leaves no turn traced in the journal."""
        d = self.publishing()
        self.assertEqual(len(self.runner.calls), 1, 'a new turn of the agent')
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual([r['type'] for r in self.thread()], ['request', 'turn', 'verification'])
        self.assertEqual(self.gh.labels[TURN], set())
        self.assertIsNone(PendingPushes(self.a.state_dir).get(TURN))
        self.assertIn('  no escalation: the publication of', '\n'.join(self.dispatched))
        before = (self.gh.thread.get(TURN), list(self.gh.created))
        self.assertEqual(self.run_loop([d.tick]), 0)
        self.assertEqual((self.gh.thread.get(TURN), self.gh.created), before)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(TurnJournal(self.a.state_dir).pending(), [])

    def test_a_restart_during_the_wait_publishes_the_outcomes_once(self):
        """The records of the turn and the commit kept in the state_dir (#1262): a restart of
        the service during the wait resumes the publication as the same process does."""
        self.publishing(restart=True)
        self.assert_published_once()

    def test_a_request_changed_during_the_wait_is_an_interrupted_implementation(self):
        """A request changed by the operator during the wait voids the outcomes kept, as it
        voids a retry: no PR, the commit dropped, the issue to the operator as an interrupted
        implementation, and the record of the turn, no longer kept, marked incomplete by the
        tick after."""
        self.clock.at(300, lambda: self.gh.thread[TURN].append(
            {'id': 5000, 'author': {'login': 'brushtyler'}, 'body': 'Also Y.'}))
        d = self.publishing()
        self.assertEqual(len(self.runner.calls), 1, 'a new turn of the agent')
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.notices(), ['interrupted'])
        self.assertIsNone(PendingPushes(self.a.state_dir).get(TURN))
        self.assertIn('its input changed (request)', '\n'.join(self.dispatched))
        self.assertEqual(self.run_loop([d.tick]), 0)
        [record] = self.thread('turn')
        self.assertEqual(record['state'], 'incomplete')

    def test_an_untrusted_edit_during_the_wait_stops_the_publication(self):
        """A text edited by an untrusted author during the wait, then put back as it was: the
        hash of the request is the same, but the authorization of ``agent:ready`` no longer
        holds (``_issue_context``, as for an implementation): nothing published, the commit
        dropped, the issue to the operator as ``untrusted``."""
        self.clock.at(300, lambda: setattr(self.gh, 'edits', ('2026-11-13T11:00:00Z',
                                                              'stranger')))
        d = self.publishing()
        self.assertEqual(len(self.runner.calls), 1, 'a new turn of the agent')
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.notices(), ['untrusted'])
        self.assertIsNone(PendingPushes(self.a.state_dir).get(TURN))
        self.assertEqual(self.gh.labels[TURN], {CFG.labels.needs_operator})
        self.assertEqual(self.run_loop([d.tick]), 0)
        [record] = self.thread('turn')
        self.assertEqual(record['state'], 'incomplete')

    def test_a_push_failed_after_the_wait_is_a_retry_of_the_implementation(self):
        """The resumed publication meets a transient error of the push: the escalation is that
        of the implementation (``push_failed``, with its step and key), the commit kept, and the
        retry pushes it and opens the PR, without a new turn."""
        push, failed = Dispatcher._push, []

        def transient(d, *args, **kwargs):
            if not failed:
                failed.append(True)
                raise TransientPushError('remote: HTTP 503')
            return push(d, *args, **kwargs)
        with mock.patch.object(Dispatcher, '_push', transient):
            d = self.publishing()
            self.assertEqual(self.gh.created, [])
            self.assertEqual(self.notices(), ['push_failed'])
            notice = read_marker(self.gh.thread[TURN][-1]['body'], 'notice')
            pending = PendingPushes(self.a.state_dir).get(TURN)
            self.assertEqual((notice['step'], notice['key']), ('implement', pending.key))
            self.assertTrue(d._retryable(notice, False))
            # The retry of the operator (``_apply_retry``) on the step and key recorded.
            self.assertIsNotNone(d._arm_pending_push(TURN, notice['step'], notice['key']))
            self.gh.labels[TURN] = set()
            d._do_implement(TURN)
        self.assertEqual(len(self.runner.calls), 1, 'a new turn of the agent')
        self.assertEqual([created['head'] for created in self.gh.created],
                         [f'agent/issue-{TURN}'])
        self.assertIsNone(PendingPushes(self.a.state_dir).get(TURN))
        [record] = self.thread('turn')
        self.assertEqual(record['state'], 'closed')
        self.assertEqual([r['outcome'] for r in self.thread('verification')], ['pass'])

    def test_a_read_failed_before_the_resumed_push_is_a_retry_of_the_implementation(self):
        """A GitHub error of the checks of trust that precede the resumed publication (an HTTP
        502 reading the issue): the escalation is that of the implementation (``failure``, with
        its step and key), the commit kept, and the retry publishes it, without a new turn."""
        failed = self.history_fails(github.GitHubError('gh api issue history: HTTP 502'))
        d = self.publishing()
        self.assertEqual(failed, [TURN])
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.notices(), ['failure'])
        notice = read_marker(self.gh.thread[TURN][-1]['body'], 'notice')
        pending = PendingPushes(self.a.state_dir).get(TURN)
        self.assertNotIn('limited', pending.data)
        self.assertEqual((notice['step'], notice['key']), ('implement', pending.key))
        self.assertTrue(d._retryable(notice, False))
        self.assertIsNotNone(d._arm_pending_push(TURN, notice['step'], notice['key']))
        self.gh.labels[TURN] = set()
        d._do_implement(TURN)
        self.assertEqual(len(self.runner.calls), 1, 'a new turn of the agent')
        self.assertEqual([created['head'] for created in self.gh.created],
                         [f'agent/issue-{TURN}'])
        self.assertIsNone(PendingPushes(self.a.state_dir).get(TURN))
        [record] = self.thread('turn')
        self.assertEqual(record['state'], 'closed')
        self.assertEqual([r['outcome'] for r in self.thread('verification')], ['pass'])

    def test_a_limit_again_before_the_resumed_push_waits_again(self):
        """The limit of the GitHub API again on the checks of trust that precede the resumed
        publication: no escalation, the commit still kept for the resumption, and the tick
        after publishes it once."""
        refused = self.history_fails(
            GitHubRateLimited('gh api issue history: refused', SECONDARY, 60))
        d = self.publishing()
        self.assertEqual(refused, [TURN])
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.notices(), [])
        self.assertTrue(PendingPushes(self.a.state_dir).get(TURN).data.get('limited'))
        self.assertEqual(self.run_loop([d.tick]), 0)
        self.assert_published_once()


class ExpectedPublicationTests(PublicationCase):
    def test_the_outcomes_of_the_turn_are_published_once_after_the_wait(self):
        # Case (a) of #1259, an expected failure until #1262: the limit comes after the turn,
        # at the close of its record and at the record of its verification. The ledger keeps
        # them (``Ledger.keeping``) with the commit tested among the pushes kept, the
        # publication stopped by the limit escalates nothing, and the first tick that succeeds
        # resumes it (``_resume_limited``): the records, the push and the PR, once.
        self.publishing()
        self.assert_published_once()


class NoticeCase(Scenarios):
    """Case (b) of the check (#1259): the episode of ``_limited`` for project a, three ticks
    stopped by the limit and the tick that ends the episode, while another process of the
    project (its `devloop watch`, with its own ``Limits`` on the same state_dir) asks a read in
    each wait, not sent."""

    def episode(self):
        self.previous(self.a)
        other, held = self.served(self.a), []

        def call():
            sent = len(self.installation.calls)
            with self.assertRaises(GitHubRateLimited):
                other.gh.open_prs()
            held.append(len(self.installation.calls) - sent)
        for wait in range(3):
            self.clock.at(wait * WAIT + 300, call)
        self._limited(self.a, self.b)
        self.assertEqual(held, [0, 0, 0], 'a call sent during the wait')
        self.assertEqual(self.b.logged, [])
        return self.a.lines(f'limit of the GitHub API; no call of {SLUG} until the end of the '
                            'wait')


class NoticeTests(NoticeCase):
    def test_one_opening_of_the_episode_for_its_identity(self):
        """One line opens the episode of the identity, one ends it; the calls not sent during
        the wait, of any process, write none. Each tick refused again at the end of a wait
        extends the episode with a line of diagnostics, no notice, as the reference documents
        («The limit of the GitHub API», #1263)."""
        notices = self.episode()
        self.assertEqual([line for line in notices if f'{apilimit.OPENED}: ' in line],
                         notices[:1])
        extensions = self.a.lines(f'wait {apilimit.EXTENDED}: ')
        self.assertEqual(len(extensions), 2)
        for line in extensions:
            self.assertIn('diagnostics of the episode, no notice', line)
        self.assertEqual(len(self.a.lines('calls resumed')), 1)


class ExpectedNoticeTests(NoticeCase):
    def test_one_notice_of_the_limit_for_the_episode_and_its_identity(self):
        # Case (b) of #1259, corrected by #1263: through three ticks stopped by the limit and
        # the one that ends the episode, devloop writes one notice of the limit for the
        # identity, at the opening of the episode; the extensions at the end of each wait are
        # diagnostics (``NoticeTests``).
        self.assertEqual(len(self.episode()), 1, 'a notice of the limit for each attempt')


if __name__ == '__main__':
    unittest.main()
