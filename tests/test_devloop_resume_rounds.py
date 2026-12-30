"""The resumption of the checkpoints of the paginated reads in the rounds of ``devloop watch``
and in the reads of the dispatcher (#1219, part 2c of #1159): a round or a tick stopped in the
middle of a read by a limit of the GitHub API, or by a restart, asks the same read again, which
starts from the page that was missing; what it consumes (the commands of a thread, the lines of
a round) is each once, in the order of the thread, with nothing lost.

The guarantee is about the results of the reads and their consumption. The deliveries of
``devloop watch`` (stdout, ``--exec``) and the stream of the events keep their own: the state of
the watcher moves only with a complete round, saved before the lines are delivered by
``devloop watch`` and after they are written to the stream by ``devloop run``."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

from devloop import apipages, events
from devloop.apilimit import Limits
from devloop.dispatcher import Dispatcher
from devloop.github import GitHub, GitHubRateLimited
from devloop.planning import Action
from devloop.watch import LIMITED, Watcher, load_state

from test_devloop import FakeRunner, FakeWS
from test_devloop_api_limit import SECONDARY, Case, included
from test_devloop_api_pages import PagedComments
from test_devloop_merge import (AUTO, HOLD, READY, SUPERVISOR_LOGIN, Identities, MergeGH,
                                header, records)
from test_devloop_watch import OPERATOR, TRUST, Clock

PER_PAGE = 2  # comments in each page of the thread


class PagedThreadGH(MergeGH):
    """``MergeGH`` whose conversation of PR #100 is read by a real client (``GitHub``, with the
    wait of the limit and the checkpoints of its project), from a REST endpoint that gives
    ``PER_PAGE`` comments a page with the ``Link`` to the next. ``refuse`` holds the pages
    refused once by a secondary limit; ``asked`` the pages asked, in order; ``on_page`` maps a
    page to what happens on GitHub once it is read."""

    ENDPOINT = 'repos/o/r/issues/100/comments'

    def __init__(self, limits):
        super().__init__()
        self.refuse, self.asked, self.on_page, self.logged = set(), [], {}, []
        self.connect(limits)

    def connect(self, limits):
        """A new client of the project of ``limits``, as a restarted process builds it."""
        self.client = GitHub('o/r', run=self._run, log=self.logged.append,
                             sleep=lambda s: None, limit=limits.of('dl-dispatcher'))

    def _run(self, argv, **kw):
        target = argv[2]
        if not target.startswith(self.ENDPOINT):
            raise AssertionError(argv)
        page = int(target.rsplit('=', 1)[1]) if '?page=' in target else 1
        self.asked.append(page)
        if page in self.refuse:
            self.refuse.discard(page)
            return SimpleNamespace(returncode=1, stdout='', stderr=SECONDARY)
        thread = self.thread[(page - 1) * PER_PAGE:page * PER_PAGE]
        more = len(self.thread) > page * PER_PAGE
        headers = ([('Link', f'<https://api.github.com/{self.ENDPOINT}?page={page + 1}>; '
                             'rel="next"')] if more else [])
        body = ''.join(json.dumps({'id': c['id'], 'author': c['author'], 'body': c['body'],
                                   'created_at': '2026-12-30T10:00:00Z',
                                   'updated_at': '2026-12-30T10:00:00Z', 'url': f'u{c["id"]}'})
                       + '\n' for c in thread)
        self.on_page.pop(page, lambda: None)()
        return SimpleNamespace(returncode=0, stdout=included('200 OK', headers, body), stderr='')

    def pr_comments(self, number):
        if number != 100:  # the issue of the PR, as ``MergeGH`` reads it
            return super().pr_comments(number)
        return [{k: c[k] for k in ('id', 'author', 'body')}
                for c in self.client.pr_comments(number)]


class DispatcherCase(Case):
    def make(self, gh):
        self.gh, self.logs = gh, []
        return Dispatcher(AUTO, gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          identities=Identities(gh))

    def files(self):
        folder = self.tmp / apipages.DIR
        return sorted(folder.glob('*.json')) if folder.exists() else []

    def stopped(self, d):
        """A tick of ``d`` stopped by the limit on a page of the thread: nothing merged, held
        or recorded; the checkpoint of the read kept. The seconds of its wait."""
        with self.assertRaises(GitHubRateLimited) as raised:
            d.tick()
        self.assertEqual(self.gh.merged, [])
        self.assertEqual(records(self.gh, 'hold'), [])
        self.assertNotIn(HOLD, self.gh.labels[100])
        self.assertEqual(len(self.files()), 1)
        return raised.exception.left


class HoldReplayTests(DispatcherCase):
    def thread(self, gh):
        """The approval (page 1), the supervisor's hold (page 1, ``hold``) and a comment of the
        operator (page 2)."""
        hold = gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetto la #182')
        gh.say('brushtyler', 'una nota')
        return hold

    def test_a_hold_read_before_the_limit_is_applied_once_after_it(self):
        """The thread stopped on page 2, after the page with the hold: no partial result, so
        neither the merge nor the hold. After the wait the read starts from page 2, the hold
        is applied once, with the id of its command, and the next tick applies nothing again
        nor merges."""
        gh = PagedThreadGH(self.limits)
        hold = self.thread(gh)
        gh.refuse.add(2)
        d = self.make(gh)
        left = self.stopped(d)
        self.assertEqual(gh.asked, [1, 2])
        self.wall.t += left
        gh.asked.clear()
        self.assertEqual(d.tick(), [Action('hold', 100, f'hold by {SUPERVISOR_LOGIN}')])
        self.assertEqual(gh.asked[0], 2)  # the page that was missing, not the first again
        self.assertIn('gh api repos/o/r/issues/100/comments: resumed from page 2, after the 1 '
                      'pages of the checkpoint of dl-dispatcher', gh.logged)
        (record,) = records(gh, 'hold')
        self.assertEqual((record['event'], record['comment']), ('hold', hold))
        self.assertEqual(gh.labels[100], {READY, HOLD})
        self.assertEqual(self.files(), [])
        self.assertEqual(d.tick(), [])
        self.assertEqual(len(records(gh, 'hold')), 1)
        self.assertEqual(gh.merged, [])

    def test_a_restart_resumes_the_thread_and_applies_the_hold_once(self):
        """The same, with a new dispatcher and a new client of the same project after the
        limit, as after a restart of ``devloop run``."""
        gh = PagedThreadGH(self.limits)
        hold = self.thread(gh)
        gh.refuse.add(2)
        left = self.stopped(self.make(gh))
        self.wall.t += left
        gh.connect(Limits(self.tmp, clock=self.wall))
        gh.asked.clear()
        d = self.make(gh)
        self.assertEqual(d.tick(), [Action('hold', 100, f'hold by {SUPERVISOR_LOGIN}')])
        self.assertEqual(gh.asked[0], 2)
        self.assertEqual([r['comment'] for r in records(gh, 'hold')], [hold])
        self.assertEqual(d.tick(), [])
        self.assertEqual(gh.merged, [])

    def test_the_commands_are_replayed_in_the_order_of_the_thread(self):
        """A hold on page 1, before the limit, and a release written during the wait, on page
        2: the resumed read gives both in their order, so the release, the latest, is the one
        applied; the hold is never applied after it, and the PR merges."""
        gh = PagedThreadGH(self.limits)
        gh.say(SUPERVISOR_LOGIN, header() + '/devloop hold aspetto')
        gh.say('brushtyler', 'una nota')
        gh.refuse.add(2)
        d = self.make(gh)
        left = self.stopped(d)
        release = gh.say(SUPERVISOR_LOGIN, header() + '/devloop release')
        self.wall.t += left
        gh.asked.clear()
        self.assertEqual(d.tick(), [Action('hold', 100, f'release by {SUPERVISOR_LOGIN}')])
        self.assertEqual(gh.asked[0], 2)
        self.assertEqual([(r['event'], r['comment']) for r in records(gh, 'hold')],
                         [('release', release)])
        self.assertNotIn(HOLD, gh.labels[100])
        self.assertEqual(d.tick(), [Action('merge', 100, 'merge mode auto')])
        self.assertEqual(gh.merged, [(100, gh.head)])


class FreshLabelsTests(DispatcherCase):
    def test_the_labels_are_read_again_before_the_merge_after_a_resumed_read(self):
        """The thread resumed after the limit, while a hold label is added by hand: the
        snapshot, read before it, plans the merge, and the labels read again just before the
        merge call hold it. The resumed pages never stand for that read."""
        gh = PagedThreadGH(self.limits)
        gh.say('brushtyler', 'una nota')
        gh.say('brushtyler', "un'altra nota")
        gh.refuse.add(2)
        d = self.make(gh)
        left = self.stopped(d)
        self.wall.t += left
        gh.on_page[2] = lambda: gh.labels[100].add(HOLD)
        d.tick()
        self.assertEqual(gh.merged, [])
        self.assertEqual(records(gh, 'merged'), [])
        self.assertEqual(self.files(), [])

    def test_the_read_of_the_state_of_a_pr_has_no_checkpoint(self):
        """``pr_state``, where the labels before the merge come from, is one call, made each
        time, even with the checkpoint of another read of the same client."""
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            if argv[2] == 'graphql':
                data = {'repository': {'pullRequest': {
                    'state': 'OPEN', 'headRefOid': 'a' * 40, 'mergeable': 'MERGEABLE',
                    'mergeStateStatus': 'CLEAN', 'mergeCommit': None,
                    'labels': {'nodes': [{'name': READY}]}}}}
                return SimpleNamespace(returncode=0, stderr='',
                                       stdout=included('200 OK', [], json.dumps({'data': data})))
            return SimpleNamespace(returncode=1, stdout='', stderr=SECONDARY)
        gh = GitHub('o/r', run=run, log=[].append, sleep=lambda s: None,
                    limit=Limits(self.tmp / 'other', clock=self.wall).of('dl-dispatcher'))
        apipages.Pages(self.tmp / 'other', 'dl-dispatcher', clock=self.wall).of(
            'o/r', ['api', 'x']).save(['page'], 'x?page=2')
        for _ in range(2):
            self.assertEqual([lb['name'] for lb in gh.pr_state(100)['labels']], [READY])
        self.assertEqual([argv[2] for argv in calls], ['graphql', 'graphql'])
        self.assertNotIn('--paginate', calls[0])


class WatchRestartTests(Case):
    def runner(self):
        runner = PagedComments()
        runner.issues = [{'number': 7, 'title': 'Crash', 'labels': [],
                          'author': {'login': OPERATOR, 'is_bot': False}}]
        return runner

    def watcher(self, runner, cursor, clock, limits=None, **kwargs):
        gh = GitHub('o/r', run=runner.run, log=[].append, sleep=lambda s: None,
                    limit=(limits or self.limits).of('dl-dispatcher'))
        return Watcher(gh, TRUST, cursor, now=clock.now, **kwargs)

    def comments(self, runner):
        runner.pages = [
            [{'id': 101, 'login': OPERATOR, 'number': 7, 'body': '/devloop hold',
              'pull_request': False}],
            [{'id': 102, 'login': OPERATOR, 'number': 7, 'body': '/devloop resume ok',
              'pull_request': False}]]
        runner.refuse = True

    LINES = ['issue #7 operator reply by brushtyler: /devloop hold',
             'issue #7 operator reply by brushtyler: /devloop resume ok']

    def test_a_restarted_watch_resumes_the_round_and_reports_each_comment_once(self):
        """A round stopped on page 2 of the comments, then a new process of `devloop watch`
        with the same cursor: it reads only page 2 of them, reports each comment once and in
        order, and the round after it reports nothing."""
        runner, cursor, clock = self.runner(), self.tmp / 'watch-state.json', Clock()
        first = self.watcher(runner, cursor, clock, out=[].append, err=[].append)
        self.assertEqual(first.round(), [])  # the baseline
        self.comments(runner)
        runner.asked.clear()
        saved = cursor.read_bytes()
        self.assertIs(first.round(), LIMITED)
        self.assertEqual(cursor.read_bytes(), saved)
        self.wall.t += first.limited
        again = self.watcher(runner, cursor, clock, limits=Limits(self.tmp, clock=self.wall),
                             out=[].append, err=[].append)
        again.state = load_state(cursor)  # as ``Watcher.run`` loads it at its start
        self.assertEqual(again.round(), self.LINES)
        self.assertEqual(runner.asked, [1, 2, 2])
        self.assertEqual(again.round(), [])

    def test_a_baseline_stopped_by_the_limit_resumes_its_read(self):
        """A baseline stopped on page 2 of its comments asks, at the next attempt, the same
        read (its ``since``), which starts from page 2; the cursor is written only then."""
        runner, cursor = self.runner(), self.tmp / 'watch-state.json'
        moments = [datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)]
        watcher = self.watcher(runner, cursor, SimpleNamespace(now=lambda: moments[0]),
                               out=[].append, err=[].append)
        self.comments(runner)
        self.assertIs(watcher.round(), LIMITED)
        self.assertFalse(cursor.exists())
        first = [a[2] for a in runner.calls]
        moments[0] += timedelta(minutes=30)
        self.wall.t += watcher.limited
        self.assertEqual(watcher.round(), [])
        self.assertEqual(runner.asked, [1, 2, 2])
        self.assertEqual(runner.calls[-1][2], first[-1])  # the same since, page 2
        self.assertEqual(json.loads(cursor.read_text())['comments']['floor'], 102)
        # A baseline after it starts from its own time again.
        self.assertIsNone(watcher._baseline_since)

    def test_a_baseline_stopped_longer_than_a_checkpoint_lives_reads_from_its_own_time(self):
        """After ``apipages.MAX_AGE`` the checkpoint is no longer resumed: the next attempt of
        the baseline reads the comments from its own time, from the first page."""
        runner, cursor = self.runner(), self.tmp / 'watch-state.json'
        moments = [datetime(2026, 12, 30, 10, 0, tzinfo=timezone.utc)]
        watcher = self.watcher(runner, cursor, SimpleNamespace(now=lambda: moments[0]),
                               out=[].append, err=[].append)
        self.comments(runner)
        self.assertIs(watcher.round(), LIMITED)
        first = runner.calls[-1][2]
        moments[0] += timedelta(seconds=apipages.MAX_AGE + 1)
        self.wall.t += apipages.MAX_AGE + 1
        self.assertEqual(watcher.round(), [])
        self.assertEqual(runner.asked, [1, 2, 1, 2])
        self.assertNotEqual(runner.calls[-2][2].split('&page=')[0], first.split('&page=')[0])

    def test_the_stream_of_the_events_moves_only_with_a_complete_round(self):
        """The reader of `devloop run` (``events.Producer``): a round stopped on page 2 writes
        no event and keeps the state of the watcher; the round after the wait writes each event
        once, in order. The checkpoint is about the read: the stream keeps its own guarantee,
        the events written before the state is saved."""
        runner, cursor, clock = self.runner(), self.tmp / 'run-watch-state.json', Clock()
        watcher = self.watcher(runner, cursor, clock, out=[].append, err=[].append)
        stream = events.Stream(self.tmp)
        producer = events.Producer(watcher, stream, log=[].append)
        self.assertEqual(producer.step(), [])
        self.comments(runner)
        runner.asked.clear()
        saved = cursor.read_bytes()
        self.assertIsNone(producer.step())
        self.assertEqual(cursor.read_bytes(), saved)
        log = self.tmp / 'events' / 'events.log'
        self.assertNotIn('/devloop hold', log.read_text() if log.exists() else '')
        self.wall.t += producer._pause()
        self.assertEqual(producer.step(), self.LINES)
        self.assertEqual(runner.asked, [1, 2, 2])
        written = log.read_text()
        self.assertEqual(written.count('/devloop hold'), 1)
        self.assertLess(written.index('/devloop hold'), written.index('/devloop resume ok'))
        self.assertEqual(producer.step(), [])
