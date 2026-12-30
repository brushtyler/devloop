"""devloop: the notices of the queue to the operator (#1051, child B of #1048).

Two conditions of the dispatcher, told with ``devloop notify`` and the envelope of the mailbox
of child A (#1050): the stopped queue (ready issues and no turn nor PR in progress for
``[notify] queue_stopped_minutes``, 2 hours) and the cap of the authorizations of the supervisor
reached with ready issues refused (at most ``[notify] authorization_cap_notices_per_day``, one,
per UTC day). Each with a simulated state: under the threshold no notice, past it one, the same
state no repetition, the resolution a distinct event, a reopening a new episode; the state in
the state_dir across a restart; the thresholds of the overlay with their defaults; the guide.
With #1127 a third, the blocked backlog: no turn in progress nor ready issue that may start
while admitted work waits blocked, at most once per UTC day for the same block.
"""

import dataclasses
import json
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import test_devloop_capacity as capacity_tests
import test_devloop_prerequisites as prerequisites
import test_devloop_supervisor_authorization as auth_tests
from devloop import __main__ as main
from devloop import config, events, notify, queuenotice, runloop, sharednotice
from devloop.config import ConfigError, NotifyPolicy
from devloop.planning import Snapshot, plan
from devloop.queuenotice import AUTHORIZATION_CAP, QUEUE_BLOCKED, QUEUE_STOPPED, QueueNotices
from helpers import devloop_project
from test_devloop import CFG
from test_devloop import pr as planned_pr
from test_devloop import ready as planned_ready
from test_devloop_notify import envelope_lines

ROOT = Path(__file__).resolve().parents[1]
DAY = datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp()
HOUR = 3600


class Recorder:
    """A notifier that records each notice: ``(event, key, text, notice)``."""

    def __init__(self):
        self.sent = []

    def notify(self, message, key=None, force=False, notice=None):
        self.sent.append((notice.event, notice.key(), message, notice))
        return notify.SENT


class Clock:
    def __init__(self, now=DAY):
        self.now = now

    def __call__(self):
        return self.now


def ready(number, **extra):
    return dict({'number': number, 'title': f'Issue {number}', 'labels': {'agent:ready'},
                 'admitted': True}, **extra)


def snapshot(issues=(), prs=(), working=(), waits=None):
    return Snapshot(prs=list(prs), ready_issues=list(issues), working_issues=list(working),
                    base_waits=dict(waits or {}))


def wait(holds=True, *labels, **extra):
    """The wait of an implementation in agent:working (``Snapshot.base_waits``)."""
    return dict({'holds': holds, 'labels': {'agent:working', *labels}, 'preflight': None,
                 'ci': ''}, **extra)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.state = Path(self.dir.name)
        self.clock = Clock()
        self.notifier = Recorder()
        self.lines = []
        self.cfg = CFG
        self.notices = self.fresh()

    def fresh(self):
        """The notices of the project, as a dispatcher (re)started on the same state_dir."""
        return QueueNotices(self.state, self.notifier, log=self.lines.append, clock=self.clock)

    def events(self, condition):
        return [(event, key) for event, key, _, _ in self.notifier.sent
                if key.startswith(condition + ':')]


class StoppedQueueTests(Base):
    STOPPED = snapshot([ready(7), ready(8)])

    def tick(self, snap=None, active=False, after=0):
        self.clock.now += after
        self.notices.queue(self.STOPPED if snap is None else snap, self.cfg, active)

    def test_under_the_threshold_no_notice(self):
        self.tick()
        self.tick(after=2 * HOUR - 60)
        self.assertEqual(self.notifier.sent, [])

    def test_past_the_threshold_one_notice_with_the_contract_of_child_a(self):
        self.tick()
        self.tick(after=HOUR)
        self.tick(after=HOUR)
        ((event, key, text, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', f'queue-stopped:-:{int(DAY)}'))
        self.assertEqual(notice.kind(), notify.ORDINARY)
        self.assertEqual(notice.since, DAY)
        self.assertIn('#7, #8', notice.stopped)
        self.assertTrue(notice.action and notice.actor)
        self.assertIn('2026-12-09T10:00:00Z', text)
        self.assertNotIn('@', text)

    def test_the_same_state_does_not_repeat_it(self):
        self.tick()
        self.tick(after=2 * HOUR)
        for _ in range(5):  # only the age grows
            self.tick(after=HOUR)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_the_resolution_is_a_distinct_event(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.tick(active=True, after=60)  # a turn starts
        self.tick(active=True, after=60)
        self.assertEqual(self.events(QUEUE_STOPPED),
                         [('activation', f'queue-stopped:-:{int(DAY)}'),
                          ('resolution', f'queue-stopped:-:{int(DAY)}')])
        # An open PR, a working issue or an empty queue resolve it too.
        for snap in (snapshot([ready(7)], prs=[object()]), snapshot([ready(7)], working=[7]),
                     snapshot([])):
            with self.subTest(snap=snap):
                self.notifier.sent.clear()
                self.tick(after=60)
                self.tick(after=2 * HOUR)
                self.tick(snap, after=60)
                # A new episode of the same UTC day: a reopening.
                self.assertEqual([e for e, _ in self.events(QUEUE_STOPPED)],
                                 ['reopening', 'resolution'])

    def test_a_resolution_without_an_activation_is_not_sent(self):
        self.tick()
        self.tick(active=True, after=HOUR)
        self.assertEqual(self.notifier.sent, [])

    def test_a_reopening_is_a_new_episode(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.tick(active=True, after=60)
        self.tick(after=60)
        reopened = self.clock.now
        self.tick(after=HOUR)
        self.assertEqual(len(self.notifier.sent), 2)
        self.tick(after=HOUR)
        self.assertEqual(self.events(QUEUE_STOPPED)[-1],
                         ('reopening', f'queue-stopped:-:{int(reopened)}'))
        # On another UTC day, a new episode is an activation.
        self.tick(active=True, after=60)
        self.tick(after=86400)
        self.tick(after=2 * HOUR)
        self.assertEqual(self.events(QUEUE_STOPPED)[-1][0], 'activation')

    def test_blocked_issues_are_not_a_stopped_queue(self):
        lb = self.cfg.labels
        blocked = snapshot([ready(1, blocked_by=['#2']), ready(3, cycle=['#3', '#4']),
                            ready(5, merged=[9]), ready(6, admitted=False),
                            ready(7, labels={'agent:ready', lb.needs_operator}),
                            ready(8, labels={'agent:ready', lb.needs_supervisor})])
        self.assertEqual(queuenotice.startable(blocked, self.cfg), [])
        self.tick(blocked)
        self.tick(blocked, after=3 * HOUR)
        self.assertEqual(self.notifier.sent, [])

    def test_a_gap_longer_than_the_threshold_starts_the_count_again(self):
        self.tick()
        self.tick(after=3 * HOUR)  # the loop was stopped: the first tick after it
        self.assertEqual(self.notifier.sent, [])
        self.tick(after=2 * HOUR)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_the_state_survives_a_restart(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.notices = self.fresh()
        self.tick(after=HOUR)
        self.assertEqual(len(self.notifier.sent), 1)
        self.notices = self.fresh()
        self.tick(active=True, after=60)
        self.assertEqual([e for e, _ in self.events(QUEUE_STOPPED)],
                         ['activation', 'resolution'])
        mode = (self.state / queuenotice.STATE_FILE).stat().st_mode & 0o777
        self.assertEqual(mode, 0o600)

    def test_the_threshold_of_the_overlay(self):
        self.cfg = dataclasses.replace(CFG, notify=NotifyPolicy(queue_stopped_minutes=30))
        self.tick()
        self.tick(after=29 * 60)
        self.assertEqual(self.notifier.sent, [])
        self.tick(after=60)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_a_threshold_shorter_than_the_wait_of_the_loop(self):
        # 5 minutes, with the ticks of the loop 15 minutes apart (runloop.IDLE_TIMEOUT): the
        # normal wait does not start the count again, the first tick past the threshold tells it.
        self.cfg = dataclasses.replace(CFG, notify=NotifyPolicy(queue_stopped_minutes=5))
        wait = runloop.IDLE_TIMEOUT
        self.tick()
        self.assertEqual(self.notifier.sent, [])
        self.tick(after=wait)
        self.assertEqual(self.events(QUEUE_STOPPED),
                         [('activation', f'queue-stopped:-:{int(DAY)}')])
        for _ in range(8):
            self.tick(after=wait)
        self.assertEqual(len(self.notifier.sent), 1)
        # A stop of the loop longer than twice its wait starts the count again.
        self.tick(active=True, after=60)
        self.tick(after=60)
        self.tick(after=queuenotice.GAP_SECONDS + 1)
        self.assertEqual([e for e, _ in self.events(QUEUE_STOPPED)], ['activation', 'resolution'])
        self.tick(after=wait)
        self.assertEqual(self.events(QUEUE_STOPPED)[-1][0], 'reopening')

    def test_the_gap_follows_the_wait_of_the_loop(self):
        self.assertEqual(queuenotice.IDLE_TIMEOUT, runloop.IDLE_TIMEOUT)
        self.assertEqual(queuenotice.GAP_SECONDS, 2 * runloop.IDLE_TIMEOUT)
        # A loop with a longer --idle-timeout: its wait is not a stop either.
        self.cfg = dataclasses.replace(CFG, notify=NotifyPolicy(queue_stopped_minutes=30))
        self.notices.gap = queuenotice.gap_for(HOUR)
        self.tick()
        self.tick(after=HOUR)
        self.assertEqual(len(self.notifier.sent), 1)

    def test_run_gives_the_wait_of_the_loop_to_the_notices(self):
        dispatcher = types.SimpleNamespace(queue_notices=self.notices, identities=None, gh=None)
        with mock.patch.object(main.watch.Trust, 'from_config'), \
                mock.patch.object(main.report, 'build', side_effect=RuntimeError('stop here')):
            with self.assertRaises(RuntimeError):
                main.run_loop(CFG, self.state, dispatcher, 1200)
        self.assertEqual(self.notices.gap, 2400)

    def test_run_gives_the_stream_of_the_events_to_the_notices(self):
        """#1156: the saturation of the queue goes to the stream the supervisor reads too, through
        the producer of the loop, the one writer of its numbers."""
        dispatcher = types.SimpleNamespace(queue_notices=self.notices, identities=None, gh=None)
        with mock.patch.object(main.watch.Trust, 'from_config'), \
                mock.patch.object(main.report, 'build', return_value=None), \
                mock.patch.object(main.watch, 'Watcher'), \
                mock.patch.object(main.events, 'Stream') as stream:
            stream.return_value.alert_issue.side_effect = RuntimeError('stop here')
            with self.assertRaises(RuntimeError):
                main.run_loop(CFG, self.state, dispatcher, 1200)
        self.assertIsInstance(self.notices.publish.__self__, main.events.Producer)
        self.assertEqual(self.notices.publish.__func__, main.events.Producer.publish)

    def test_a_state_that_cannot_be_read_starts_again(self):
        (self.state / queuenotice.STATE_FILE).write_text('not json')
        self.tick()
        self.assertIn('is not readable', self.lines[0])
        self.tick(after=2 * HOUR)
        self.assertEqual(len(self.notifier.sent), 1)


def pr(number, *labels, issue=0, ci_block=''):
    """An open PR with ``labels``, whose merge mode devloop does not know, of ``issue``, waiting
    on the CI cause ``ci_block`` of its escalation (#1156)."""
    return types.SimpleNamespace(number=number, labels=set(labels), merge_mode=None,
                                 issue=issue or 1000 + number, ci_block=ci_block)


class BlockedBacklogTests(Base):
    """#1127: no turn in progress nor ready issue that may start, while admitted work waits
    blocked, for ``queue_stopped_minutes``."""

    ESCALATED = {9: {'agent:needs-operator'}}
    BLOCKED = snapshot([ready(1, blocked_by=['#2']), ready(3, cycle=['#3', '#4']),
                        ready(5, labels={'agent:ready', 'agent:needs-supervisor'}),
                        ready(6, admitted=False)])

    def setUp(self):
        super().setUp()
        self.cfg = dataclasses.replace(CFG, language='English')
        self.reads = 0
        self.escalated = self.ESCALATED

    def read(self):
        self.reads += 1
        return self.escalated

    def tick(self, snap=None, active=False, after=0, intentional=False):
        self.clock.now += after
        snap = self.BLOCKED if snap is None else snap
        self.notices.queue(snap, self.cfg, active)
        self.notices.blocked(snap, self.cfg, active, self.read, intentional)

    def test_a_backlog_all_blocked_is_told_once_past_the_threshold(self):
        self.tick()
        self.tick(after=2 * HOUR - 60)
        self.assertEqual(self.notifier.sent, [])
        self.tick(after=60)
        for _ in range(5):  # only the age grows
            self.tick(after=HOUR)
        ((event, key, text, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', f'queue-blocked:-:{int(DAY)}'))
        self.assertEqual(notice.kind(), notify.ORDINARY)
        self.assertEqual(notice.since, DAY)
        self.assertEqual(notice.stopped, (
            'the queue: no turn in progress nor ready issue that may start, and 4 admitted '
            'items blocked (#1 (blocked by #2), #3 (dependency cycle #3, #4), '
            '#5 (agent:needs-supervisor), #9 (escalated, agent:needs-operator))'))
        self.assertNotIn('#6', notice.stopped)  # not admitted: no backlog yet
        self.assertTrue(notice.action and notice.actor)
        self.assertIsNone(notice.unblocks_itself)
        self.assertIn('2026-12-09T10:00:00Z', text)
        self.assertIn('changes no label, priority nor decision', text)
        self.assertNotIn('@', text)
        # Not a stopped queue: no ready issue may start.
        self.assertEqual(self.events(QUEUE_STOPPED), [])

    def test_independent_work_that_starts_again(self):
        self.tick()
        self.tick(after=2 * HOUR)
        # An independent issue becomes ready: the block is over, and the stopped queue counts.
        free = snapshot(self.BLOCKED.ready_issues + [ready(10)])
        self.tick(free, after=60)
        self.assertEqual(self.events(QUEUE_BLOCKED),
                         [('activation', f'queue-blocked:-:{int(DAY)}'),
                          ('resolution', f'queue-blocked:-:{int(DAY)}')])
        self.assertIn('a ready issue may start', self.notifier.sent[-1][2])
        # Its turn starts: the stopped queue is never told, the backlog is not told again.
        self.tick(free, active=True, after=60)
        self.tick(snapshot(self.BLOCKED.ready_issues, working=[10]), after=3 * HOUR)
        self.assertEqual(len(self.notifier.sent), 2)
        # While something moves, the escalations are not read.
        self.assertEqual(self.reads, 2)

    def test_the_stopped_queue_keeps_its_meaning(self):
        # A ready issue that may start: the stopped queue, not the blocked backlog.
        stopped = snapshot(self.BLOCKED.ready_issues + [ready(10)])
        self.tick(stopped)
        self.tick(stopped, after=2 * HOUR)
        self.assertEqual([e for e, _ in self.events(QUEUE_STOPPED)], ['activation'])
        self.assertEqual(self.events(QUEUE_BLOCKED), [])
        self.assertIn('#10', self.notifier.sent[0][3].stopped)

    def test_only_prs_on_hold(self):
        held = snapshot(prs=[pr(20, 'agent:merge-hold'), pr(21, 'agent:needs-operator')])
        self.escalated = {}
        self.tick(held)
        self.tick(held, after=2 * HOUR)
        ((event, _, _, notice),) = self.notifier.sent
        self.assertEqual(event, 'activation')
        self.assertIn('PR #20 (on hold, agent:merge-hold), PR #21 (on hold, '
                      'agent:needs-operator)', notice.stopped)
        # A PR in progress (in review, waiting for its CI) is no block.
        self.notifier.sent.clear()
        moving = snapshot(prs=held.prs + [pr(22, 'agent:review')])
        self.tick(moving, after=60)
        self.tick(moving, after=3 * HOUR)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)], ['resolution'])

    def test_an_empty_queue_is_no_block(self):
        self.escalated = {}
        self.tick(snapshot())
        self.tick(snapshot(), after=3 * HOUR)
        self.assertEqual(self.notifier.sent, [])
        # A backlog emptied after its notice: the resolution.
        self.escalated = self.ESCALATED
        self.tick(after=60)
        self.tick(after=2 * HOUR)
        self.escalated = {}
        self.tick(snapshot(), after=60)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)],
                         ['activation', 'resolution'])
        self.assertIn('no blocked work waits any more', self.notifier.sent[-1][2])

    def test_the_maintenance_is_no_block(self):
        # The pause of the operator or the maintenance of the host: never a block.
        self.tick(intentional=True)
        self.tick(intentional=True, after=3 * HOUR)
        self.assertEqual(self.notifier.sent, [])
        self.assertEqual(self.reads, 0)
        # A maintenance that stops the loop for 3 hours: the count starts again after it.
        self.tick(after=HOUR)
        self.tick(after=3 * HOUR)
        self.assertEqual(self.notifier.sent, [])
        self.tick(after=2 * HOUR)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)], ['activation'])
        # A maintenance that begins while it is told ends the episode.
        self.tick(intentional=True, after=60)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)],
                         ['activation', 'resolution'])
        self.assertIn('the maintenance of the host', self.notifier.sent[-1][2])

    def test_the_same_block_at_most_once_per_utc_day(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.tick(active=True, after=60)  # a turn, then the same block again
        self.tick(after=60)
        again = self.clock.now
        self.tick(after=2 * HOUR)
        self.tick(active=True, after=60)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)],
                         ['activation', 'resolution'])
        self.assertTrue(any(f'queue-blocked:{int(again)} (reopening): not sent, the same '
                            'block' in line for line in self.lines), self.lines)
        self.assertTrue(any(f'queue-blocked:{int(again)} (resolution): not sent' in line
                            for line in self.lines), self.lines)
        # Another block the same day: a reopening, told.
        self.escalated = {9: {'agent:needs-operator'}, 11: {'agent:needs-supervisor'}}
        self.tick(after=60)
        self.tick(after=2 * HOUR)
        self.assertEqual(self.events(QUEUE_BLOCKED)[-1][0], 'reopening')
        self.assertIn('#11 (escalated, agent:needs-supervisor)', self.notifier.sent[-1][3].stopped)
        # The first block the next UTC day: told again.
        self.escalated = self.ESCALATED
        self.tick(active=True, after=60)
        self.tick(after=86400)
        self.tick(after=2 * HOUR)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)],
                         ['activation', 'resolution', 'reopening', 'resolution', 'activation'])

    def test_the_state_survives_a_restart(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.notices = self.fresh()
        self.tick(after=HOUR)
        self.tick(active=True, after=60)
        self.notices = self.fresh()
        self.tick(after=60)
        self.tick(after=2 * HOUR)  # the same block, the same day, after a restart
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)],
                         ['activation', 'resolution'])
        state = json.loads((self.state / queuenotice.STATE_FILE).read_text())
        self.assertEqual(list(state[QUEUE_BLOCKED]['told_blocks']), ['2026-12-09'])

    def test_an_implementation_that_waits_is_blocked_work(self):
        # Implementations in agent:working with no turn: one waits for its prerequisite, one
        # for the base branch, one escalated during its wait (named once).
        snap = snapshot(working=[7, 8, 9], waits={
            7: wait(True, blocked_by=['#5']), 8: wait(True, base='a' * 40),
            9: wait(False, 'agent:needs-operator')})
        self.tick(snap)
        self.tick(snap, after=2 * HOUR)
        ((event, _, _, notice),) = self.notifier.sent
        self.assertEqual(event, 'activation')
        self.assertEqual(notice.stopped, (
            'the queue: no turn in progress nor ready issue that may start, and 3 admitted '
            'items blocked (#7 (blocked by #5), #8 (its implementation waits for the base '
            f'branch to move past {"a" * 12}), #9 (agent:needs-operator))'))
        # Its wait is over: it starts again, no block any more.
        free = snapshot(working=[7], waits={7: wait(False, blocked_by=[])})
        self.tick(free, after=60)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)], ['activation', 'resolution'])
        self.assertIn('a ready issue may start', self.notifier.sent[-1][2])
        # An issue being worked on without a wait is a turn in progress.
        self.tick(snapshot(working=[10]), after=60)
        self.tick(snapshot(working=[10]), after=3 * HOUR)
        self.assertEqual(len(self.notifier.sent), 2)

    def recorded(self):
        return json.loads((self.state / queuenotice.STATE_FILE).read_text())[QUEUE_BLOCKED]

    def test_a_block_that_changes_during_its_episode_keeps_it(self):
        # #1209: 4 items blocked and told; the escalation of #9 is removed, 3 stay blocked, and
        # no turn starts in between: the same stop, one episode, no resolution nor new notice.
        self.tick()
        self.tick(after=2 * HOUR)
        self.escalated = {}
        self.tick(after=10 * 60)
        self.tick(after=2 * HOUR)
        key = f'queue-blocked:-:{int(DAY)}'
        self.assertEqual(self.events(QUEUE_BLOCKED), [('activation', key)])
        self.assertIn('4 admitted items blocked', self.notifier.sent[0][3].stopped)
        # The detail is updated in the state and in the log, and the key stays the one the
        # supervisor shares.
        st = self.recorded()
        self.assertEqual((st['open'], st['open_since'], st['told']), (str(int(DAY)), DAY, True))
        self.assertEqual(st['items'], ['issue-1', 'issue-3', 'issue-5'])
        self.assertEqual(st['block'], queuenotice.fingerprint(
            queuenotice.blocked_backlog(self.BLOCKED, self.cfg, {})))
        self.assertTrue(any(f'queue-blocked:{int(DAY)}: the blocked work changed, 3 items '
                            '(#1 (blocked by #2), #3 (dependency cycle #3, #4), '
                            '#5 (agent:needs-supervisor)): the same episode, no notice again'
                            in line for line in self.lines), self.lines)
        self.assertEqual(self.notices.opened(QUEUE_BLOCKED), (str(int(DAY)), DAY, 'activation',
                                                              True))
        # Other work, or other reasons for the same work: still the same stop.
        self.tick(snapshot([ready(100, blocked_by=['#101'])]), after=HOUR)
        self.tick(snapshot([ready(100, cycle=['#100', '#101'])]), after=HOUR)
        self.assertEqual(self.events(QUEUE_BLOCKED), [('activation', key)])
        # The queue moves again: the resolution of that episode, once.
        self.tick(active=True, after=60)
        self.tick(active=True, after=60)
        self.assertEqual(self.events(QUEUE_BLOCKED), [('activation', key), ('resolution', key)])
        self.assertIn('began at 2026-12-09T10:00:00Z', self.notifier.sent[-1][2])
        self.assertIn('a turn or a PR is in progress', self.notifier.sent[-1][2])
        # A new stop after the resumption: a new episode, told with its own key.
        self.tick(after=60)
        again = self.clock.now
        self.tick(after=2 * HOUR)
        self.assertEqual(self.events(QUEUE_BLOCKED)[2:],
                         [('reopening', f'queue-blocked:-:{int(again)}')])
        self.assertIn('3 admitted items blocked', self.notifier.sent[-1][3].stopped)

    def test_a_block_that_changes_keeps_its_episode_across_a_restart(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.notices = self.fresh()
        self.escalated = {}
        self.tick(after=10 * 60)
        self.notices = self.fresh()
        self.tick(after=2 * HOUR)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)], ['activation'])
        self.assertEqual(self.recorded()['items'], ['issue-1', 'issue-3', 'issue-5'])
        self.notices = self.fresh()
        self.tick(active=True, after=60)
        self.assertEqual(self.events(QUEUE_BLOCKED),
                         [('activation', f'queue-blocked:-:{int(DAY)}'),
                          ('resolution', f'queue-blocked:-:{int(DAY)}')])

    def test_an_episode_held_back_is_told_once_when_its_block_changes(self):
        self.tick()
        self.tick(after=2 * HOUR)
        self.tick(active=True, after=60)
        self.tick(after=60)  # the same block again the same day: held back
        again = self.clock.now
        self.tick(after=2 * HOUR)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)], ['activation', 'resolution'])
        # Its block changes to one not told today: that episode is told now, once.
        self.escalated = {}
        self.tick(after=60)
        self.escalated = {9: {'agent:needs-operator'}, 11: {'agent:needs-supervisor'}}
        self.tick(after=60)
        self.assertEqual(self.events(QUEUE_BLOCKED)[2:],
                         [('reopening', f'queue-blocked:-:{int(again)}')])
        notice = self.notifier.sent[-1][3]
        self.assertEqual(notice.since, again)
        self.assertIn('3 admitted items blocked', notice.stopped)
        self.tick(active=True, after=60)
        self.assertEqual(self.events(QUEUE_BLOCKED)[-1],
                         ('resolution', f'queue-blocked:-:{int(again)}'))

    def test_an_escalated_ready_issue_is_named_once(self):
        snap = snapshot([ready(9, labels={'agent:ready', 'agent:needs-operator'})])
        self.assertEqual(queuenotice.blocked_backlog(snap, self.cfg, self.ESCALATED),
                         [('issue-9', 'label', 'agent:needs-operator')])

    def test_the_texts_in_italian(self):
        self.cfg = dataclasses.replace(CFG, language='italiano')
        self.tick()
        self.tick(after=2 * HOUR)
        notice = self.notifier.sent[0][3]
        self.assertIn('#1 (bloccata da #2)', notice.stopped)
        self.assertIn('#9 (in escalation, agent:needs-operator)', notice.stopped)


def parked_prs(count, first=20):
    """``count`` PRs parked in agent:needs-operator (``planning.parked``), as the snapshot reads
    them."""
    return [planned_pr(first + i, issue=40 + i, labels=('agent:needs-operator',))
            for i in range(count)]


def ci_blocked(number, cause='ci_artifact_quota', label='agent:needs-supervisor'):
    """A PR escalated ``ci_infrastructure`` whose head waits on ``cause`` (``ci_block``)."""
    found = planned_pr(number, issue=60 + number, labels=(label,), checks='fail')
    found.ci_block = cause
    return found


def ci_pending(number, *states, status=False):
    """A PR in agent:review whose CI is pending, its checks as ``check_details`` reads them:
    one check run per state of ``states`` (``queued``, ``in_progress``, …), and a commit status
    ``pending`` with ``status``."""
    found = planned_pr(number, issue=60 + number, checks='pending')
    found.check_details = [{'name': f'job {i}', 'bucket': 'pending', 'conclusion': state,
                            'run_id': 9, 'link': '', 'duration_s': None}
                           for i, state in enumerate(states)]
    if status:
        found.check_details.append({'name': 'external', 'bucket': 'pending',
                                    'conclusion': 'pending', 'run_id': None, 'link': '',
                                    'duration_s': None})
    return found


class SaturationTests(Base):
    """#1156: admitted work that would start or move on without a common block of capacity or
    of CI, impeded by it for ``queue_stopped_minutes``: one urgent notice per block, in the
    mailbox and in the stream of the events, with its start, its work, its cause, the first next
    authorized action and when it ends."""

    def setUp(self):
        super().setUp()
        self.cfg = dataclasses.replace(CFG, language='English', max_open_prs=3,
                                       max_parked_prs=3)
        self.published = []
        self.notices.publish = self.published.extend

    def fresh(self):
        notices = super().fresh()
        notices.publish = getattr(self, 'published', []).extend
        return notices

    def tick(self, snap, after=0, intentional=False, active=False):
        self.clock.now += after
        self.notices.queue(snap, self.cfg, active)
        self.notices.blocked(snap, self.cfg, active, dict, intentional)
        self.notices.saturated(snap, self.cfg, intentional)

    def saturated(self):
        return self.events(queuenotice.QUEUE_SATURATED)

    def key(self, cause, since=DAY):
        return f'queue-saturated:-:{cause}.{int(since)}'

    def stopped(self, issues=(7,), prs=5, extra=()):
        return Snapshot(prs=parked_prs(prs) + list(extra),
                        ready_issues=[planned_ready(n) for n in issues], working_issues=[])

    def test_five_parked_prs_over_three_with_a_normal_issue_ready(self):
        snap = self.stopped()
        self.assertFalse([a for a in plan(snap, self.cfg) if a.number == 7])  # it cannot start
        self.tick(snap)
        self.tick(snap, after=2 * HOUR - 60)
        self.assertEqual(self.notifier.sent, [])
        self.tick(snap, after=60)
        for _ in range(4):  # only the age grows
            self.tick(snap, after=HOUR)
        ((event, key, text, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', self.key('max-parked-prs')))
        self.assertEqual(notice.kind(), notify.URGENT)
        self.assertEqual(notice.since, DAY)
        self.assertEqual(notice.stopped, (
            'the queue: 1 admitted items impeded by the limit `max_parked_prs` (5/3 PRs parked) '
            '(#7); held by PR #20, PR #21, PR #22, PR #23, PR #24'))
        self.assertIn('merge or close the parked PRs', notice.action)
        self.assertEqual(notice.actor, 'the operator')
        for part in ('URGENT: since 2026-12-09T10:00:00Z', 'Cause (verified)',
                     'First next authorized action', 'It ends when no admitted work waits',
                     'a single start is not the end', '`priority:high`'):
            with self.subTest(part=part):
                self.assertIn(part, text)
        self.assertNotIn('@', text)
        # One urgent notice: neither the blocked backlog nor the stopped queue tells it too.
        self.assertEqual(self.events(QUEUE_BLOCKED), [])
        self.assertEqual(self.events(QUEUE_STOPPED), [])
        # The same episode in the stream of the events, for the supervisor.
        (line,) = self.published
        self.assertTrue(line.startswith(f'{self.key("max-parked-prs")} (activation) urgent '
                                        'since 2026-12-09T10:00:00Z'), line)
        self.assertIn('next: merge or close the parked PRs', line)

    def test_a_priority_high_issue_starts_by_the_exception(self):
        snap = Snapshot(prs=parked_prs(5), working_issues=[],
                        ready_issues=[planned_ready(7, priority='high')])
        (action,) = [a for a in plan(snap, self.cfg) if a.number == 7]
        self.assertIn('priority high', action.reason)
        self.assertEqual(queuenotice.capacity_held(snap, self.cfg), {})
        self.tick(snap)
        self.tick(snap, after=3 * HOUR)
        self.assertEqual(self.saturated(), [])
        # Beside it, a normal issue is still impeded: only that one.
        both = Snapshot(prs=parked_prs(5), working_issues=[],
                        ready_issues=[planned_ready(7, priority='high'), planned_ready(8)])
        self.assertEqual(queuenotice.saturation(both, self.cfg)['max-parked-prs']['issues'], [8])

    def test_one_common_block_of_the_artifact_quota(self):
        # Three PRs wait on the artifact quota and hold the slots of max_open_prs.
        snap = Snapshot(prs=[ci_blocked(n) for n in (20, 21, 22)], working_issues=[],
                        ready_issues=[planned_ready(7)])
        self.assertFalse([a for a in plan(snap, self.cfg) if a.number == 7])
        self.assertEqual(list(queuenotice.saturation(snap, self.cfg)), ['ci-artifact-quota'])
        self.tick(snap)
        self.tick(snap, after=2 * HOUR)
        ((event, key, text, notice),) = self.notifier.sent  # one block, one notice
        self.assertEqual((event, key), ('activation', self.key('ci-artifact-quota')))
        self.assertIn('4 admitted items impeded by the artifact storage quota of GitHub '
                      'Actions', notice.stopped)
        self.assertIn('#7, PR #20, PR #21, PR #22', notice.stopped)
        self.assertIn('`/devloop retry`', notice.action)
        self.assertIn('Cause (verified)', text)
        # Two PRs on the same cause are a common block, a single one is its own escalation.
        two = Snapshot(prs=[ci_blocked(20), ci_blocked(21)], ready_issues=[], working_issues=[])
        self.assertEqual(queuenotice.saturation(two, self.cfg)['ci-artifact-quota']['prs'],
                         [20, 21])
        one = Snapshot(prs=[ci_blocked(20)], ready_issues=[], working_issues=[])
        self.assertEqual(queuenotice.saturation(one, self.cfg), {})

    def test_a_pr_with_a_healthy_ci_in_progress(self):
        healthy = planned_pr(30, issue=50, labels=('agent:review',), checks='pending')
        self.tick(self.stopped())
        # A PR whose CI runs halfway: it is not impeded, and the others still count.
        snap = self.stopped(extra=[healthy])
        self.tick(snap, after=HOUR, active=True)
        self.tick(snap, after=HOUR, active=True)
        ((event, key, _, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', self.key('max-parked-prs')))
        self.assertNotIn('PR #30', notice.stopped)
        # A single PR with a healthy CI, nothing else impeded: no urgency.
        self.notifier.sent.clear()
        alone = Snapshot(prs=[healthy], ready_issues=[], working_issues=[])
        self.tick(alone, after=60)
        self.tick(alone, after=3 * HOUR)
        self.assertEqual([e for e, _ in self.saturated()], ['resolution'])
        # Nor are the slots of max_open_prs taken by PRs that move on: the issue waits for them.
        busy = Snapshot(prs=[planned_pr(n, issue=50 + n) for n in (30, 31, 32)],
                        ready_issues=[planned_ready(7)], working_issues=[])
        self.assertEqual(queuenotice.capacity_held(busy, self.cfg), {7: 'max-open-prs'})
        self.assertEqual(queuenotice.saturation(busy, self.cfg), {})

    def test_the_prs_in_full_hold_hold_no_slot(self):
        # #1166: PRs in agent:merge-hold take no slot of max_open_prs, as in the plan: the ready
        # issue starts, and is neither held by the limit nor a saturation.
        snap = Snapshot(prs=[planned_pr(n, issue=50 + n, labels=('agent:review',
                                                                   'agent:merge-hold'))
                             for n in (30, 31, 32)],
                        ready_issues=[planned_ready(7)], working_issues=[])
        self.assertTrue([a for a in plan(snap, self.cfg) if a.number == 7])
        self.assertFalse(any(queuenotice.stuck(p, self.cfg) for p in snap.prs))
        self.assertEqual(queuenotice.capacity_held(snap, self.cfg), {})
        self.assertEqual(queuenotice.saturation(snap, self.cfg), {})
        # Released and back past the limit with a fourth PR: the issue waits for them, and
        # they move on (a review), so no block either.
        snap.prs = [planned_pr(n, issue=50 + n) for n in (30, 31, 32, 33)]
        self.assertEqual(queuenotice.capacity_held(snap, self.cfg), {7: 'max-open-prs'})
        self.assertEqual(queuenotice.saturation(snap, self.cfg), {})

    def test_a_ci_only_queued_is_no_movement(self):
        # Three PRs whose CI only waits in the queue of GitHub Actions hold the slots.
        snap = Snapshot(prs=[ci_pending(n, 'queued') for n in (20, 21, 22)],
                        ready_issues=[planned_ready(7)], working_issues=[])
        self.assertFalse([a for a in plan(snap, self.cfg) if a.number == 7])
        found = queuenotice.saturation(snap, self.cfg)
        self.assertEqual(list(found), ['ci-queued'])
        self.assertEqual((found['ci-queued']['issues'], found['ci-queued']['prs']),
                         ([7], [20, 21, 22]))
        self.tick(snap)
        self.tick(snap, after=HOUR)
        self.tick(snap, after=HOUR)
        ((event, key, text, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', self.key('ci-queued')))
        self.assertIn('only waits in the queue of GitHub Actions', notice.stopped)
        self.assertIn('the runners', notice.action)
        self.assertIn('Cause (verified)', text)
        # A CI that runs, a check of it in progress, or a commit status pending, which may be
        # running, is no such block.
        for running in (ci_pending(22, 'queued', 'in_progress'), ci_pending(22, 'in_progress'),
                        ci_pending(22, 'queued', status=True), planned_pr(22, checks='pending')):
            with self.subTest(checks=running.check_details):
                self.assertFalse(queuenotice.ci_queued(running))
        moving = Snapshot(prs=[ci_pending(n, 'in_progress') for n in (20, 21, 22)],
                          ready_issues=[planned_ready(7)], working_issues=[])
        self.assertEqual(queuenotice.saturation(moving, self.cfg), {})

    def test_a_pr_whose_escalation_resumes_no_longer_holds_its_cause(self):
        # The CI of the head runs again: the PR resumes at this tick (``ci_resumed``).
        resumed = ci_blocked(20)
        resumed.ci_block, resumed.ci_resumed = '', 'pending'
        snap = Snapshot(prs=[resumed], ready_issues=[planned_ready(8)], working_issues=[])
        cfg = dataclasses.replace(self.cfg, max_open_prs=1)
        self.assertFalse(queuenotice.stuck(resumed, cfg))
        self.assertEqual(queuenotice.saturation(snap, cfg), {})
        # Without it, the issue is impeded by the cause of the escalation.
        snap.prs = [ci_blocked(20)]
        self.assertEqual(list(queuenotice.saturation(snap, cfg)), ['ci-artifact-quota'])

    def test_the_block_lasts_while_one_pr_stays_on_its_cause(self):
        two = Snapshot(prs=[ci_blocked(20), ci_blocked(21)], ready_issues=[], working_issues=[])
        restarted = planned_pr(21, issue=81, checks='pending')
        one = Snapshot(prs=[ci_blocked(20), restarted], ready_issues=[], working_issues=[])
        # Before the activation: one of the two restarts, the count goes on.
        self.tick(two)
        self.tick(one, after=HOUR)
        self.tick(one, after=HOUR)
        ((event, key, _, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', self.key('ci-artifact-quota')))
        self.assertEqual(notice.since, DAY)
        # After the activation: two again, then one: the same episode, no reentry.
        self.tick(two, after=HOUR)
        self.tick(one, after=HOUR)
        self.assertEqual(len(self.notifier.sent), 1)
        self.assertEqual(self.notices.opened(queuenotice.QUEUE_SATURATED)[0],
                         f'ci-artifact-quota.{int(DAY)}')
        # The last one restarts too: the reentry.
        free = Snapshot(prs=[restarted], ready_issues=[], working_issues=[])
        self.tick(free, after=60)
        self.assertEqual([e for e, _ in self.saturated()], ['activation', 'resolution'])
        self.assertIsNone(self.notices.opened(queuenotice.QUEUE_SATURATED))
        # A single PR on the cause from the start stays its own escalation.
        alone = Snapshot(prs=[ci_blocked(20)], ready_issues=[], working_issues=[])
        self.tick(alone, after=60)
        self.tick(alone, after=3 * HOUR)
        self.assertEqual(len(self.notifier.sent), 2)

    def test_an_event_not_written_is_written_again_at_the_next_tick(self):
        stream = events.Stream(self.state)
        producer = events.Producer(None, stream, log=self.lines.append)
        self.notices.publish = producer.publish
        snap = self.stopped()
        self.tick(snap)
        real = stream._append
        calls = []

        def once(lines):  # the write of the opening fails once
            calls.append(lines)
            if len(calls) == 1:
                raise OSError('full')
            return real(lines)
        with mock.patch.object(stream, '_append', side_effect=once):
            self.tick(snap, after=2 * HOUR)
            self.assertFalse(stream.current.exists())
            self.tick(snap, after=HOUR)
            self.tick(snap, after=HOUR)
        # One notice in the mailbox, its line in the stream once, at the tick after the failure.
        self.assertEqual([e for e, _ in self.saturated()], ['activation'])
        self.assertEqual(len(calls), 2)
        written = stream.current.read_text().splitlines()
        self.assertEqual(len(written), 1)
        self.assertIn(f'{self.key("max-parked-prs")} (activation) urgent', written[0])
        self.assertTrue(any('events of the stream not written' in line for line in self.lines),
                        self.lines)
        # In their order: the resolution after its opening, both kept across a restart.
        with mock.patch.object(stream, '_append', side_effect=OSError('full')):
            self.tick(self.stopped(issues=()), after=60)
        self.notices = self.fresh()
        self.notices.publish = producer.publish
        self.tick(self.stopped(issues=()), after=60)
        written = stream.current.read_text().splitlines()
        self.assertEqual(len(written), 2)
        self.assertIn(f'{self.key("max-parked-prs")} (resolution)', written[1])
        self.tick(self.stopped(issues=()), after=60)
        self.assertEqual(len(stream.current.read_text().splitlines()), 2)
        self.assertEqual(len(self.notifier.sent), 2)

    def test_a_partial_turnover_leaves_the_rest_stopped(self):
        self.tick(self.stopped(issues=(7, 8)))
        # One parked PR merged and one issue started before the threshold: the count goes on.
        self.tick(self.stopped(issues=(8,), prs=4), after=HOUR)
        self.tick(self.stopped(issues=(8,), prs=4), after=HOUR)
        ((event, key, _, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', self.key('max-parked-prs')))
        self.assertEqual(notice.since, DAY)
        # Another one moves on after the notice: the work changes, the episode stays.
        self.tick(self.stopped(issues=(8, 9), prs=3), after=HOUR)
        self.tick(self.stopped(issues=(9,), prs=3), after=HOUR)
        self.assertEqual(len(self.notifier.sent), 1)
        state = json.loads((self.state / queuenotice.STATE_FILE).read_text())
        sub = state[queuenotice.QUEUE_SATURATED]['causes']['max-parked-prs']
        self.assertEqual((sub['open'], sub['items']), (f'max-parked-prs.{int(DAY)}', ['issue-9']))
        # The limit no longer stops it: the reentry, once, in the mailbox and in the stream.
        self.tick(self.stopped(issues=(9,), prs=2), after=60)
        self.assertEqual(self.saturated(), [('activation', self.key('max-parked-prs')),
                                            ('resolution', self.key('max-parked-prs'))])
        self.assertIn('is over (no work is impeded by that block any more',
                      self.notifier.sent[-1][2])
        self.assertEqual(self.notifier.sent[-1][3].kind(), notify.URGENT)
        self.assertEqual(len(self.published), 2)
        self.assertTrue(self.published[1].startswith(f'{self.key("max-parked-prs")} '
                                                     '(resolution)'), self.published)

    def test_the_deliberate_pause(self):
        snap = self.stopped()
        self.tick(snap, intentional=True)
        self.tick(snap, intentional=True, after=3 * HOUR)
        self.assertEqual(self.notifier.sent, [])
        self.tick(snap, after=HOUR)
        self.tick(snap, after=2 * HOUR)
        self.assertEqual([e for e, _ in self.saturated()], ['activation'])
        # The pause or the maintenance that begins ends the episode.
        self.tick(snap, intentional=True, after=60)
        self.assertEqual([e for e, _ in self.saturated()], ['activation', 'resolution'])
        self.assertIn('the pause of the operator or the maintenance', self.notifier.sent[-1][2])

    def test_the_same_block_once_per_utc_day_and_its_reentry(self):
        snap, free = self.stopped(), self.stopped(issues=())
        self.tick(snap)
        self.tick(snap, after=2 * HOUR)
        # An episode open across midnight is not told again.
        for _ in range(16):
            self.tick(snap, after=HOUR)
        self.assertEqual([e for e, _ in self.saturated()], ['activation'])
        self.tick(free, after=60)  # its reentry, the next UTC day
        self.tick(snap, after=60)
        again = self.clock.now
        # The same block, open earlier on this UTC day: not told again.
        self.tick(snap, after=2 * HOUR)
        self.tick(free, after=60)
        self.assertEqual([e for e, _ in self.saturated()], ['activation', 'resolution'])
        self.assertTrue(any(f'queue-saturated:max-parked-prs.{int(again)} (activation): not '
                            'sent, the same block' in line for line in self.lines), self.lines)
        self.assertTrue(any(f'queue-saturated:max-parked-prs.{int(again)} (resolution): not '
                            'sent' in line for line in self.lines), self.lines)
        self.assertEqual(len(self.published), 2)
        # Another cause the same day is another block, told.
        other = Snapshot(prs=[ci_blocked(30), ci_blocked(31)], ready_issues=[],
                         working_issues=[])
        self.tick(other, after=60)
        self.tick(other, after=2 * HOUR)
        self.assertEqual(self.saturated()[-1][1].split('.')[0],
                         'queue-saturated:-:ci-artifact-quota')
        # The first block the next UTC day: told again, after a restart too.
        self.tick(free, after=60)
        self.notices = self.fresh()
        self.tick(snap, after=86400)
        self.tick(snap, after=2 * HOUR)
        self.assertEqual([e for e, _ in self.saturated()],
                         ['activation', 'resolution', 'activation', 'resolution',
                          'activation'])

    def test_a_reopening_the_same_day_is_a_new_episode_not_told(self):
        snap, free = self.stopped(), self.stopped(issues=())
        self.tick(snap)
        self.tick(snap, after=2 * HOUR)
        self.tick(free, after=60)
        self.tick(snap, after=60)
        again = self.clock.now
        self.tick(snap, after=2 * HOUR)
        self.assertEqual([e for e, _ in self.saturated()], ['activation', 'resolution'])
        self.assertTrue(any(f'queue-saturated:max-parked-prs.{int(again)} (reopening): not '
                            'sent, the same block' in line for line in self.lines), self.lines)
        state = json.loads((self.state / queuenotice.STATE_FILE).read_text())
        sub = state[queuenotice.QUEUE_SATURATED]['causes']['max-parked-prs']
        self.assertEqual((sub['open'], sub['event'], sub['told']),
                         (f'max-parked-prs.{int(again)}', 'reopening', False))
        # Its episode is not admitted to the supervisor's message either.
        self.assertFalse(sharednotice.notice_of(self.state, queuenotice.QUEUE_SATURATED)[1])

    def test_a_cause_to_verify_is_kept_apart(self):
        snap = Snapshot(prs=[ci_blocked(20, 'ci_log_missing'), ci_blocked(21, 'ci_log_missing'),
                             ci_blocked(22), ci_blocked(23)],
                        ready_issues=[], working_issues=[])
        self.assertEqual(sorted(queuenotice.saturation(snap, self.cfg)),
                         ['ci-artifact-quota', 'ci-unverified'])
        self.tick(snap)
        self.tick(snap, after=2 * HOUR)
        texts = {key.split(':')[2].split('.')[0]: text
                 for _, key, text, _ in self.notifier.sent}
        self.assertIn('Cause (to verify): a CI failure whose log is missing',
                      texts['ci-unverified'])
        self.assertIn('Cause (verified)', texts['ci-artifact-quota'])
        # The CI holders that do not share one cause leave the limit as the cause.
        mixed = Snapshot(prs=[ci_blocked(20, 'ci_log_missing'), ci_blocked(21),
                              planned_pr(22, issue=52, labels=('agent:needs-supervisor',))],
                         ready_issues=[planned_ready(7)], working_issues=[])
        self.assertEqual(queuenotice.saturation(mixed, self.cfg)['max-open-prs']['issues'], [7])

    def test_the_envelope_and_the_key_shared_with_the_supervisor(self):
        sent = []

        class Mailbox:
            ENVELOPE = True

            def __init__(self, policy):
                pass

            def send(self, text):
                sent.append(text)

        policy = NotifyPolicy(backend='mailbox', mailbox='/x/host/mailbox.sh')
        notifier = notify.Notifier(policy, self.state, repo='o/r', log=self.lines.append,
                                   clock=self.clock, channels={'mailbox': Mailbox})
        notices = QueueNotices(self.state, notifier, log=self.lines.append, clock=self.clock)
        for _ in range(2):
            notices.saturated(self.stopped(), self.cfg)
            self.clock.now += 2 * HOUR
        (message,) = sent
        head, body = envelope_lines(message)
        self.assertEqual((head['event'], head['class'], head['condition'], head['episode']),
                         ('activation', 'urgent', 'queue-saturated', f'max-parked-prs.{int(DAY)}'))
        self.assertEqual(head['since'], '2026-12-09T10:00:00Z')
        self.assertIn('#7', head['stopped'])
        self.assertEqual(head['unblock-by'], 'the operator')
        # Without a stream of the events, a line of the log.
        self.assertTrue(any('no stream of the events: queue-saturated:' in line
                            for line in self.lines), self.lines)
        # The supervisor's message about it takes the same key and class.
        found, told = sharednotice.notice_of(self.state, queuenotice.QUEUE_SATURATED)
        self.assertTrue(told)
        self.assertEqual((found.key(), found.kind()),
                         (self.key('max-parked-prs'), notify.URGENT))

    def test_the_blocked_backlog_a_candidate_held_by_a_limit_is_no_movement(self):
        # A ready issue that no slot lets start, with no block that saturates the queue: the
        # escalated issue is told as the blocked backlog, the ready one is no movement.
        self.cfg = dataclasses.replace(self.cfg, max_open_prs=0)
        snap = Snapshot(prs=[], ready_issues=[planned_ready(7)], working_issues=[])
        self.assertEqual(queuenotice.saturation(snap, self.cfg), {})
        for after in (0, 2 * HOUR):
            self.clock.now += after
            self.notices.blocked(snap, self.cfg, False, lambda: {9: {'agent:needs-operator'}})
        ((event, key, _, notice),) = self.notifier.sent
        self.assertEqual(key, f'queue-blocked:-:{int(DAY)}')
        self.assertIn('#9 (escalated, agent:needs-operator)', notice.stopped)

    def test_the_texts_in_italian(self):
        self.cfg = dataclasses.replace(self.cfg, language='italiano')
        self.tick(self.stopped())
        self.tick(self.stopped(), after=2 * HOUR)
        (_, _, text, notice), = self.notifier.sent
        self.assertIn('impediti da il limite `max_parked_prs` (5/3 PR parcheggiate)',
                      notice.stopped)
        self.assertIn('Prima prossima azione autorizzata', text)
        self.assertIn('prossima azione:', self.published[0])


def stuck_prs(count, first=20):
    """``count`` PRs in agent:needs-supervisor, without a CI cause: they hold the slots of
    ``max_open_prs`` and do not move on (``stuck``)."""
    return [planned_pr(first + i, issue=40 + i, labels=('agent:needs-supervisor',))
            for i in range(count)]


class CapacityRemedyTests(Base):
    """#1180: the notice of a saturation by a capacity limit names its temporary raise, the
    ``/devloop capacity`` of the delegation when it is usable, else the hot change of the overlay
    reserved to the operator, beside the remedies of the PRs that hold the slots, and whether the
    raise alone ends the block. Nothing changes the limits: only the text."""

    def setUp(self):
        super().setUp()
        self.off = dataclasses.replace(CFG, language='English', max_open_prs=3,
                                       max_parked_prs=3)
        self.cfg = dataclasses.replace(self.off, merge=config.MergePolicy(mode='auto'),
                                       report=config.ReportPolicy(issue=50),
                                       delegations=config.DelegationPolicy(capacity=True))
        self.published = []
        self.notices.publish = self.published.extend

    def again(self):
        """Another case from the start: a state_dir of its own, nothing sent."""
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        self.state = Path(other.name)
        self.notifier.sent.clear()
        self.notices = self.fresh()

    def told(self, snap, grants=0, cfg=None, limits=None):
        """The notices of ``snap`` past the threshold, with ``grants`` of the day and
        ``limits``, the grants in force."""
        for after in (0, 2 * HOUR):
            self.clock.now += after
            self.notices.saturated(snap, cfg or self.cfg, False, grants, limits)
        return {key.split(':')[2].split('.')[0]: notice
                for _, key, _, notice in self.notifier.sent}

    def parked(self, extra=()):
        return Snapshot(prs=parked_prs(3) + list(extra), ready_issues=[planned_ready(7)],
                        working_issues=[])

    def test_the_parked_limit_with_the_delegation_usable(self):
        snap = self.parked()
        before = plan(snap, self.cfg)
        notice = self.told(snap)['max-parked-prs']
        # The remedies of the PRs stay the first options.
        self.assertTrue(notice.action.startswith('merge or close the parked PRs, or answer their '
                                                 'escalations'), notice.action)
        for part in ('or a temporary raise of the slots of the parked PRs (`max_parked_prs`, '
                     'apart from those of the PRs in progress)',
                     '`/devloop capacity max_parked_prs <value> <duration> <reason>`',
                     'on the issue of the summary #50', 'the value from 4 to 6 (the cap of the '
                     'delegation)', 'the duration up to 24h', '(0/3 today)',
                     'the next tick plans with the configured value again',
                     'with it the impeded issues may start'):
            with self.subTest(part=part):
                self.assertIn(part, notice.action)
        self.assertEqual(notice.actor, 'the operator; for the raise: the supervisor or a '
                                       'trusted user')
        self.assertIn('/devloop capacity max_parked_prs', self.published[0])
        # Powers and limits unchanged: the plan is the same, the configuration untouched.
        self.assertEqual(plan(snap, self.cfg), before)
        self.assertEqual(self.cfg.max_parked_prs, 3)

    def test_the_parked_limit_with_the_delegation_off(self):
        notice = self.told(self.parked(), cfg=self.off)['max-parked-prs']
        self.assertIn('merge or close the parked PRs', notice.action)
        for part in ('or, the delegation `capacity` not usable (`[delegations] capacity` is '
                     'off), a temporary raise of the slots of the parked PRs',
                     'reserved to the operator: `max_parked_prs` in the overlay, read again '
                     'before each tick without a restart', '(4 at least)',
                     'the previous value back at that time'):
            with self.subTest(part=part):
                self.assertIn(part, notice.action)
        self.assertNotIn('/devloop capacity', notice.action)
        self.assertEqual(notice.actor, 'the operator')

    def test_the_delegation_not_applicable(self):
        cases = {
            'mode': (dataclasses.replace(self.cfg, merge=config.MergePolicy(mode='strict')), 0,
                     'the merge mode is `strict`, not `auto`'),
            'daily': (self.cfg, 3, 'the grants of today reached the daily cap, 3'),
            'unknown': (self.cfg, None, 'the grants of today cannot be read'),
        }
        for name, (cfg, grants, why) in cases.items():
            with self.subTest(name=name):
                self.again()
                notice = self.told(self.parked(), grants, cfg)['max-parked-prs']
                self.assertIn(f'not usable ({why})', notice.action)
                self.assertIn('reserved to the operator', notice.action)
                self.assertNotIn('/devloop capacity', notice.action)

    def test_the_limit_already_at_the_delegated_cap(self):
        cfg = dataclasses.replace(self.cfg, delegations=config.DelegationPolicy(
            capacity=True, capacity_max_parked_prs=3))
        notice = self.told(self.parked(), cfg=cfg)['max-parked-prs']
        self.assertIn('not usable (the least value that lets the work start, 4, is over the cap '
                      'of the delegation, 3)', notice.action)
        self.assertIn('`max_parked_prs` in the overlay', notice.action)
        self.assertEqual(notice.actor, 'the operator')
        self.assertNotIn('grant in force', notice.action)

    def test_a_grant_in_force_at_the_delegated_cap(self):
        # The plan runs with the grant (6 in place of the configured 3): it prevails over the
        # overlay, so raising the key there changes nothing until the grant ends or is revoked.
        granted = dataclasses.replace(self.cfg, max_parked_prs=6)
        limits = {'max_parked_prs': {'value': 6, 'until': '2026-11-20T09:30:00Z', 'by': 'x'}}
        snap = Snapshot(prs=parked_prs(6), ready_issues=[planned_ready(7)], working_issues=[])
        notice = self.told(snap, 1, granted, limits)['max-parked-prs']
        for part in ('not usable (the least value that lets the work start, 7, is over the cap '
                     'of the delegation, 6)', '`max_parked_prs` in the overlay',
                     '(7 at least)', 'the previous value back at that time',
                     'the grant in force (`max_parked_prs` = 6 until 2026-11-20T09:30:00Z) '
                     'prevails over the overlay, whatever its value: the change applies only at '
                     'the end of the grant, or once the operator turns `[delegations] capacity` '
                     'off, which revokes the grants of every key'):
            with self.subTest(part=part):
                self.assertIn(part, notice.action)
        self.assertEqual(notice.actor, 'the operator')
        # A grant of the other key does not hold this one.
        self.again()
        other = {'max_open_prs': {'value': 4, 'until': '2026-11-20T09:30:00Z', 'by': 'x'}}
        notice = self.told(snap, 1, granted, other)['max-parked-prs']
        self.assertNotIn('grant in force', notice.action)

    def test_a_grant_in_force_below_the_delegated_cap(self):
        # A later command of the same key replaces the grant in force.
        granted = dataclasses.replace(self.cfg, max_parked_prs=4)
        limits = {'max_parked_prs': {'value': 4, 'until': '2026-11-20T09:30:00Z', 'by': 'x'}}
        snap = Snapshot(prs=parked_prs(4), ready_issues=[planned_ready(7)], working_issues=[])
        notice = self.told(snap, 1, granted, limits)['max-parked-prs']
        for part in ('`/devloop capacity max_parked_prs <value> <duration> <reason>`',
                     'the value from 5 to 6', '(1/3 today), replacing the grant in force '
                     '(`max_parked_prs` = 4 until 2026-11-20T09:30:00Z)'):
            with self.subTest(part=part):
                self.assertIn(part, notice.action)
        self.assertNotIn('prevails over the overlay', notice.action)
        # In Italian.
        self.again()
        notice = self.told(snap, 1, dataclasses.replace(granted, language='italiano'),
                           limits)['max-parked-prs']
        self.assertIn('(1/3 oggi), che sostituisce la concessione in vigore (`max_parked_prs` = '
                      '4 fino a 2026-11-20T09:30:00Z)', notice.action)

    def test_the_open_limit_is_kept_apart_from_the_parked_one(self):
        snap = Snapshot(prs=stuck_prs(3), ready_issues=[planned_ready(7)], working_issues=[])
        self.assertEqual(list(queuenotice.saturation(snap, self.cfg)), ['max-open-prs'])
        notice = self.told(snap)['max-open-prs']
        self.assertTrue(notice.action.startswith('answer the escalations of the PRs that hold the '
                                                 'slots'), notice.action)
        for part in ('the slots of the PRs in progress (`max_open_prs`, apart from those of the '
                     'parked PRs; the PRs that hold them stay where they are)',
                     '`/devloop capacity max_open_prs <value> <duration> <reason>`',
                     'the value from 4 to 6'):
            with self.subTest(part=part):
                self.assertIn(part, notice.action)
        self.assertNotIn('max_parked_prs', notice.action)
        self.assertEqual(notice.actor, 'the supervisor, or the operator for a decision reserved '
                                       'to them; for the raise: the supervisor or a trusted user')
        # With the delegation off, the raise is the operator's.
        self.again()
        notice = self.told(snap, cfg=self.off)['max-open-prs']
        self.assertIn('`max_open_prs` in the overlay', notice.action)
        self.assertTrue(notice.actor.endswith('; for the raise: the operator'), notice.actor)

    def test_the_other_bottlenecks_before_the_raise(self):
        # The slots of the PRs in progress are full too: a raise of max_parked_prs starts nothing.
        busy = self.parked(extra=[planned_pr(n, issue=50 + n) for n in (30, 31, 32)])
        notice = self.told(busy)['max-parked-prs']
        self.assertIn('alone it does not end the block: the slots of the PRs in progress are '
                      'full too (`max_open_prs`, 3/3)', notice.action)
        self.assertNotIn('with it the impeded issues may start', notice.action)
        # Another cause saturates the queue beside the limit.
        self.again()
        both = self.parked(extra=[ci_blocked(30), ci_blocked(31)])
        notices = self.told(both)
        self.assertEqual(sorted(notices), ['ci-artifact-quota', 'max-parked-prs'])
        self.assertIn('alone it does not end the block: the queue is saturated by '
                      '`ci-artifact-quota` too, which no raise removes',
                      notices['max-parked-prs'].action)

    def test_a_block_of_the_ci_alone_names_no_raise(self):
        snap = Snapshot(prs=[ci_blocked(n) for n in (20, 21, 22)], working_issues=[],
                        ready_issues=[planned_ready(7)])
        notice = self.told(snap)['ci-artifact-quota']
        self.assertIn('`/devloop retry`', notice.action)
        self.assertNotIn('temporary raise', notice.action)
        self.assertNotIn('/devloop capacity', notice.action)
        self.assertEqual(notice.actor, 'the operator')

    def test_the_notice_with_the_raise_is_not_repeated(self):
        snap = self.parked()
        self.told(snap)
        for grants in (1, 2, 3):  # the grants change, the block stays
            self.clock.now += HOUR
            self.notices.saturated(snap, self.cfg, False, grants)
        self.assertEqual([(e, k.split('.')[0]) for e, k, _, _ in self.notifier.sent],
                         [('activation', 'queue-saturated:-:max-parked-prs')])
        self.assertEqual(len(self.published), 1)
        # After a restart, on the same UTC day, the same cause is not told again.
        free = Snapshot(prs=parked_prs(2), ready_issues=[planned_ready(7)], working_issues=[])
        self.clock.now += 60
        self.notices.saturated(free, self.cfg, False, 0)
        self.notices = self.fresh()
        self.told(snap)
        self.assertEqual([e for e, _, _, _ in self.notifier.sent], ['activation', 'resolution'])

    def test_the_texts_in_italian(self):
        cfg = dataclasses.replace(self.cfg, language='italiano')
        notice = self.told(self.parked(), cfg=cfg)['max-parked-prs']
        self.assertIn('oppure un aumento temporaneo dei posti delle PR parcheggiate '
                      '(`max_parked_prs`, distinti da quelli delle PR in corso)', notice.action)
        self.assertIn('il valore da 4 a 6', notice.action)
        self.assertEqual(notice.actor, 'l\'operatore; per l\'aumento: il supervisore o un utente '
                                       'fidato')
        self.again()
        off = dataclasses.replace(self.off, language='italiano')
        notice = self.told(self.parked(), cfg=off)['max-parked-prs']
        self.assertIn('con la delega `capacity` non utilizzabile (`[delegations] capacity` è '
                      'spenta)', notice.action)
        self.assertIn('riservato all\'operatore', notice.action)


class CapTests(Base):
    def refuse(self, number, after=0):
        self.clock.now += after
        self.notices.cap_refused(number, 10, self.cfg)

    def check(self, count=10, cap=10, after=0):
        self.clock.now += after
        self.notices.cap_check(count, cap, self.cfg)

    def test_under_the_cap_no_notice(self):
        self.check(count=9)
        self.check(count=10)
        self.assertEqual(self.notifier.sent, [])

    def test_one_notice_per_utc_day_with_more_issues_refused(self):
        self.refuse(7)
        self.check(after=60)
        self.refuse(8, after=60)
        self.refuse(9, after=HOUR)
        self.check(after=HOUR)
        ((event, key, text, notice),) = self.notifier.sent
        self.assertEqual((event, key), ('activation', f'authorization-cap:-:{int(DAY)}'))
        self.assertEqual(notice.kind(), notify.ORDINARY)
        self.assertTrue(notice.unblocks_itself)
        self.assertIn('2026-12-10T00:00:00Z', notice.unblocks_at)
        self.assertIn('agent:ready', notice.action)
        self.assertIn('#7', notice.action)
        self.assertIn('max_authorizations_per_day', text)
        state = json.loads((self.state / queuenotice.STATE_FILE).read_text())
        self.assertEqual(state[AUTHORIZATION_CAP]['refused'], [7, 8, 9])

    def test_a_new_notice_the_next_utc_day(self):
        self.refuse(7)
        # Midnight UTC: the episode resolves by itself, a distinct event.
        self.check(count=0, after=14 * HOUR + 60)
        self.assertEqual([e for e, _ in self.events(AUTHORIZATION_CAP)],
                         ['activation', 'resolution'])
        # The block comes back the next UTC day: a new notice.
        self.refuse(8, after=HOUR)
        self.assertEqual(self.events(AUTHORIZATION_CAP)[-1],
                         ('activation', f'authorization-cap:-:{int(self.clock.now)}'))
        self.assertEqual(len(self.notifier.sent), 3)

    def test_a_refusal_of_the_next_day_resolves_the_old_episode_first(self):
        self.refuse(7)
        self.refuse(8, after=15 * HOUR)  # no tick in between
        self.assertEqual([e for e, _ in self.events(AUTHORIZATION_CAP)],
                         ['activation', 'resolution', 'activation'])

    def test_the_resolution_and_a_reopening_on_the_same_day(self):
        self.refuse(7)
        # The operator raises the cap: the authorizations of the day are below it.
        self.check(count=10, cap=12, after=60)
        self.assertEqual(self.events(AUTHORIZATION_CAP)[-1][0], 'resolution')
        # Reached again the same day: a new episode, a reopening, whose notice the daily
        # limit suppresses; its resolution is sent all the same.
        self.refuse(8, after=HOUR)
        self.assertEqual([e for e, _ in self.events(AUTHORIZATION_CAP)],
                         ['activation', 'resolution'])
        self.assertTrue(any('not sent' in line and 'reopening' in line for line in self.lines))
        state = json.loads((self.state / queuenotice.STATE_FILE).read_text())
        self.assertEqual(state[AUTHORIZATION_CAP]['open'], str(int(self.clock.now)))
        self.check(count=12, cap=14, after=60)
        self.assertEqual([e for e, _ in self.events(AUTHORIZATION_CAP)],
                         ['activation', 'resolution', 'resolution'])
        self.assertEqual(self.events(AUTHORIZATION_CAP)[-1][1],
                         f'authorization-cap:-:{int(self.clock.now - 60)}')

    def test_the_limit_of_the_overlay(self):
        self.cfg = dataclasses.replace(
            CFG, notify=NotifyPolicy(authorization_cap_notices_per_day=2))
        self.refuse(7)
        self.check(count=10, cap=12, after=60)
        self.refuse(8, after=60)
        self.assertEqual([e for e, _ in self.events(AUTHORIZATION_CAP)],
                         ['activation', 'resolution', 'reopening'])

    def test_the_state_survives_a_restart(self):
        self.refuse(7)
        self.notices = self.fresh()
        self.refuse(8, after=60)
        self.check(after=60)
        self.assertEqual(len(self.notifier.sent), 1)


class EnvelopeTests(Base):
    """The notices reach the mailbox in the envelope of child A, without mentions."""

    def test_the_envelope_of_the_stopped_queue(self):
        sent = []

        class Mailbox:
            ENVELOPE = True

            def __init__(self, policy):
                pass

            def send(self, text):
                sent.append(text)

        policy = NotifyPolicy(backend='mailbox', mailbox='/x/host/mailbox.sh')
        notifier = notify.Notifier(policy, self.state, repo='o/r', log=self.lines.append,
                                   clock=self.clock, channels={'mailbox': Mailbox})
        notices = QueueNotices(self.state, notifier, log=self.lines.append, clock=self.clock)
        notices.queue(snapshot([ready(7)]), CFG, False)
        self.clock.now += 2 * HOUR
        notices.queue(snapshot([ready(7)]), CFG, False)
        self.clock.now += HOUR
        notices.queue(snapshot([ready(7)]), CFG, False)
        notices.cap_refused(9, 10, CFG)
        head, body = envelope_lines(sent[0])
        self.assertEqual((head['event'], head['class'], head['condition']),
                         ('activation', 'ordinary', 'queue-stopped'))
        self.assertEqual(head['since'], '2026-12-09T10:00:00Z')
        self.assertIn('#7', head['stopped'])
        head, body = envelope_lines(sent[1])
        self.assertEqual(head['condition'], 'authorization-cap')
        self.assertTrue(head['self-unblock'].startswith('yes, '))
        self.assertIn('UTC (2026-12-10T00:00:00Z)', head['self-unblock'])
        self.assertEqual(len(sent), 2)
        self.assertNotIn('@', ''.join(sent).replace('devloop-notice', ''))

    def test_telegram_is_not_a_channel_of_the_notices(self):
        """No external channel (#1051): with ``backend = "telegram"`` both conditions are lines
        of the log alone, their activations and their resolutions."""
        sent = []

        class Telegram:
            def __init__(self, policy):
                pass

            def send(self, text):
                sent.append(text)

        policy = NotifyPolicy(backend='telegram', chat_id='42', token_file='/k', interval=900)
        self.assertTrue(policy.enabled())
        notifier = notify.Notifier(policy, self.state, repo='o/r', log=self.lines.append,
                                   clock=self.clock, channels={'telegram': Telegram})
        notices = QueueNotices(self.state, notifier, log=self.lines.append, clock=self.clock)
        for _ in range(3):
            notices.queue(snapshot([ready(7)]), CFG, False)
            self.clock.now += HOUR
        notices.cap_refused(9, 10, CFG)
        self.clock.now += 60
        notices.queue(snapshot([ready(7)]), CFG, True)
        notices.cap_check(10, 12, CFG)
        self.assertEqual(sent, [])
        logged = [line for line in self.lines if 'only in the log' in line]
        for condition in (QUEUE_STOPPED, AUTHORIZATION_CAP):
            for event in ('activation', 'resolution'):
                self.assertTrue(any(f'{condition}:' in line and f'({event})' in line
                                    and 'telegram' in line for line in logged), (condition,
                                                                                  event, logged))
        self.assertFalse(any(line.startswith('notify:') for line in self.lines), self.lines)


class DispatcherTests(auth_tests.OwnCase):
    """The dispatcher tells the cap at its refusal, and checks both conditions at each tick."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.recorder = Recorder()

    def make(self, cfg=auth_tests.CFG, journal=True):
        d = super().make(cfg, journal)
        d.queue_notices = QueueNotices(self.dir.name, self.recorder, log=self.logs.append,
                                       clock=lambda: self.now)
        return d

    def test_the_refusal_of_the_cap_is_told_once(self):
        d = self.make()
        for i in range(10):
            d.ledger.journal.authorization(100 + i, 'h', auth_tests.SUPERVISOR_LOGIN, 10)
        self.reason()
        self.gh.ready()
        self.assertFalse(d._supervisor_authorization(7))
        self.gh.ready()
        self.assertFalse(d._supervisor_authorization(7))
        self.assertEqual([(e, k) for e, k, _, _ in self.recorder.sent],
                         [('activation', f'authorization-cap:-:{int(auth_tests.DAY)}')])
        # The next UTC day the tick resolves it.
        self.now += 86400
        d._queue_notices(snapshot(), False)
        self.assertEqual([e for e, _, _, _ in self.recorder.sent], ['activation', 'resolution'])

    def test_a_tick_with_a_stopped_queue(self):
        # No slot for new work: the ready issue of a trusted user waits, and nothing runs.
        d = self.make(dataclasses.replace(auth_tests.CFG, max_open_prs=0))
        self.gh.author = 'brushtyler'
        self.gh.ready('brushtyler')
        self.assertEqual(self.ticked(d), [])
        self.now += 2 * HOUR
        self.assertEqual(self.ticked(d), [])
        self.assertEqual([(e, k) for e, k, _, _ in self.recorder.sent],
                         [('activation', f'queue-stopped:-:{int(auth_tests.DAY)}')])
        self.assertEqual(self.ticked(d), [])
        self.assertEqual(len(self.recorder.sent), 1)

    def escalate(self, number=9):
        """Issue ``number`` escalated to the operator, without agent:ready."""
        def issues_with_label(label):
            return ([{'number': number, 'title': f'Issue {number}',
                      'labels': [{'name': label}], 'author': {'login': 'brushtyler'}}]
                    if label == 'agent:needs-operator' else [])
        self.gh.issues_with_label = issues_with_label

    def test_a_tick_with_a_blocked_backlog(self):
        d = self.make()
        self.escalate()
        self.assertEqual(self.ticked(d), [])
        self.now += 2 * HOUR
        self.assertEqual(self.ticked(d), [])
        ((event, key, _, notice),) = self.recorder.sent
        self.assertEqual((event, key), ('activation', f'queue-blocked:-:{int(auth_tests.DAY)}'))
        self.assertIn('#9 (', notice.stopped)
        # The labels of the escalated issue are left as they were.
        self.assertNotIn(9, self.gh.labels)

    def test_a_tick_with_a_saturated_queue(self):
        # The configuration of the plan (the temporary capacity limits, #412) is the one read.
        d = self.make()
        cfg = dataclasses.replace(auth_tests.CFG, max_open_prs=3, max_parked_prs=3)
        snap = Snapshot(prs=parked_prs(5), ready_issues=[planned_ready(7)], working_issues=[])
        d._queue_notices(snap, False, cfg)
        self.now += 2 * HOUR
        d._queue_notices(snap, False, cfg)
        ((event, key, _, notice),) = self.recorder.sent
        self.assertEqual((event, key),
                         ('activation', f'queue-saturated:-:max-parked-prs.{int(auth_tests.DAY)}'))
        self.assertEqual(notice.kind(), notify.URGENT)
        # In maintenance it ends.
        d.rest = types.SimpleNamespace(paused=lambda: None, maintenance=lambda: (1, None, 'x'),
                                       apply=lambda actions, snap=None: actions)
        d._queue_notices(snap, False, cfg)
        self.assertEqual([e for e, _, _, _ in self.recorder.sent], ['activation', 'resolution'])

    def test_the_grants_of_the_day_from_the_journal(self):
        # #1180: the raise the saturation names counts the grants of the day in the journal.
        d = self.make()
        cfg = dataclasses.replace(auth_tests.CFG, language='English', max_open_prs=3,
                                  max_parked_prs=3, merge=config.MergePolicy(mode='auto'),
                                  report=config.ReportPolicy(issue=50),
                                  delegations=config.DelegationPolicy(capacity=True))
        d.ledger.journal.grant('capacity', 50, 1, auth_tests.SUPERVISOR_LOGIN, 3)
        snap = Snapshot(prs=parked_prs(3), ready_issues=[planned_ready(7)], working_issues=[])
        d._queue_notices(snap, False, cfg)
        self.now += 2 * HOUR
        d._queue_notices(snap, False, cfg)
        ((_, _, _, notice),) = self.recorder.sent
        self.assertIn('/devloop capacity max_parked_prs', notice.action)
        self.assertIn('(1/3 today)', notice.action)

    def test_no_blocked_backlog_in_maintenance(self):
        d = self.make()
        self.escalate()
        d.rest = types.SimpleNamespace(paused=lambda: None, maintenance=lambda: (1, None, 'x'),
                                       apply=lambda actions, snap=None: actions)
        self.ticked(d)
        self.now += 3 * HOUR
        self.ticked(d)
        self.assertEqual(self.recorder.sent, [])


class WaitingImplementationTests(unittest.TestCase):
    """#1127: an implementation that keeps agent:working while it waits for its prerequisite
    (#672) is blocked work, not a turn in progress."""

    def test_the_dispatcher_tells_an_implementation_that_waits(self):
        state = tempfile.TemporaryDirectory()
        self.addCleanup(state.cleanup)
        gh, recorder, logs, now = prerequisites.ImplementGH(), Recorder(), [], [DAY]
        d = prerequisites.Dispatcher(CFG, gh, prerequisites.FakeWS(),
                                     prerequisites.FakeRunner(prerequisites.blocked(5)),
                                     log=logs.append)
        d.queue_notices = QueueNotices(state.name, recorder, log=logs.append,
                                       clock=lambda: now[0])
        d._do_implement(7)
        for _ in range(2):
            snap = d.snapshot()
            self.assertEqual(plan(snap, CFG), [])
            d._queue_notices(snap, False)
            now[0] += 2 * HOUR
        ((event, _, _, notice),) = recorder.sent
        self.assertEqual(event, 'activation')
        self.assertIn('#7 (', notice.stopped)
        self.assertIn('#5', notice.stopped)
        self.assertEqual(gh.labels[7], {'agent:working'})  # its labels left as they were


class ConfigTests(unittest.TestCase):
    def test_the_defaults_of_the_decision(self):
        policy = config.parse_notify({})
        self.assertEqual((policy.queue_stopped_minutes, policy.authorization_cap_notices_per_day),
                         (120, 1))
        self.assertEqual((config.QUEUE_STOPPED_MINUTES, config.AUTHORIZATION_CAP_NOTICES),
                         (120, 1))
        self.assertEqual(CFG.notify.queue_stopped_minutes, 120)

    def test_the_overlay_sets_them(self):
        script = '/usr/local/lib/devloop-supervisor-x/host/mailbox.sh'
        data = config.apply_overlay(devloop_project.data(),
                                    {'notify': {'backend': 'mailbox', 'mailbox': script,
                                                'queue_stopped_minutes': 60,
                                                'authorization_cap_notices_per_day': 2}})
        cfg = config.parse_config(data)
        self.assertEqual((cfg.notify.queue_stopped_minutes,
                          cfg.notify.authorization_cap_notices_per_day), (60, 2))
        # Without a backend too: the thresholds hold for the lines of the log.
        alone = config.parse_notify({'queue_stopped_minutes': 30})
        self.assertFalse(alone.enabled())
        self.assertEqual(alone.queue_stopped_minutes, 30)

    def test_values_not_valid(self):
        for key in ('queue_stopped_minutes', 'authorization_cap_notices_per_day'):
            for value in (0, -1, True, '2', 1.5):
                with self.subTest(key=key, value=value), self.assertRaises(ConfigError):
                    config.parse_notify({key: value})

    def test_not_keys_of_the_project_file_and_read_again_by_run(self):
        self.assertNotIn('notify', config.PROJECT_KEYS)
        self.assertEqual(config.LIVE_TABLE_KEYS['notify'],
                         ('interval', 'queue_stopped_minutes',
                          'authorization_cap_notices_per_day'))


class DocsTests(unittest.TestCase):
    def test_the_guide_lists_the_two_conditions_and_their_thresholds(self):
        guide = (ROOT / 'docs/devloop/guide.md').read_text()
        section = guide.split('## Notices to the operator', 1)[1].split('\n## ', 1)[0]
        for text in ('### The notices of the queue', 'stopped queue', '2 hours',
                     '`queue_stopped_minutes`', 'max_authorizations_per_day',
                     'once per UTC day', '`authorization_cap_notices_per_day`',
                     'midnight UTC', '`queue-blocked`', 'blocked backlog',
                     'at most once per UTC day for the same block',
                     'the pause of the operator nor the maintenance of the host',
                     '`queue-saturated`', '**urgent**', 'at most once per UTC day for the same '
                     'cause', 'a single start or restart is no end', '`ci-unverified`',
                     'stream of the'):
            with self.subTest(text=text):
                self.assertIn(text, section)
        reference = (ROOT / 'docs/devloop/reference.md').read_text()
        for key in ('`[notify] queue_stopped_minutes`',
                    '`[notify] authorization_cap_notices_per_day`',
                    '`queue-stopped:-:<episode>`', '`authorization-cap:-:<episode>`',
                    '`queue-blocked:-:<episode>`', '`queue-saturated:-:<cause>.<since>`'):
            with self.subTest(key=key):
                self.assertIn(key, reference)


class GrantInForceTests(capacity_tests.CapacityCase):
    """#1180: a grant of ``/devloop capacity`` in force prevails over the overlay, so the
    notice of its saturation does not offer the change of the overlay as if it applied now."""

    def test_the_grant_at_the_cap_prevails_over_the_overlay(self):
        cfg = dataclasses.replace(capacity_tests.ON, language='English')
        d = self.make(cfg)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        recorder = Recorder()
        d.queue_notices = QueueNotices(folder.name, recorder, log=self.logs.append,
                                       clock=lambda: self.now)
        self.command('/devloop capacity max_parked_prs 6 24h ' + capacity_tests.REASON)
        snap = Snapshot(prs=parked_prs(6), ready_issues=[planned_ready(7)], working_issues=[])
        for after in (0, 2 * HOUR):
            self.now += after
            planned = d._capacity()
            self.assertEqual(planned.max_parked_prs, 6)
            d._queue_notices(snap, False, planned)
        ((_, _, _, notice),) = recorder.sent
        self.assertIn('`max_parked_prs` in the overlay', notice.action)
        self.assertIn('the grant in force (`max_parked_prs` = 6 until 2026-11-20T09:30:00Z) '
                      'prevails over the overlay', notice.action)
        # What the notice says: the overlay raised alone leaves the grant in force.
        d.cfg = dataclasses.replace(cfg, max_parked_prs=7)
        self.assertEqual(d._capacity().max_parked_prs, 6)
        self.assertEqual(plan(snap, d._capacity()), [])
        # Once the operator turns the delegation off, the overlay applies.
        d.cfg = dataclasses.replace(d.cfg, delegations=config.DelegationPolicy())
        self.assertEqual(d._capacity().max_parked_prs, 7)


if __name__ == '__main__':
    unittest.main()
