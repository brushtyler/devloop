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

import test_devloop_prerequisites as prerequisites
import test_devloop_supervisor_authorization as auth_tests
from devloop import __main__ as main
from devloop import config, notify, queuenotice, runloop
from devloop.config import ConfigError, NotifyPolicy
from devloop.planning import Snapshot, plan
from devloop.queuenotice import AUTHORIZATION_CAP, QUEUE_BLOCKED, QUEUE_STOPPED, QueueNotices
from helpers import devloop_project
from test_devloop import CFG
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

    def test_a_state_that_cannot_be_read_starts_again(self):
        (self.state / queuenotice.STATE_FILE).write_text('not json')
        self.tick()
        self.assertIn('is not readable', self.lines[0])
        self.tick(after=2 * HOUR)
        self.assertEqual(len(self.notifier.sent), 1)


def pr(number, *labels):
    """An open PR with ``labels``, whose merge mode devloop does not know."""
    return types.SimpleNamespace(number=number, labels=set(labels), merge_mode=None)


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

    def test_a_block_that_changes_during_its_episode_is_told(self):
        self.tick()
        self.tick(after=2 * HOUR)
        # Other work, with no turn nor anything else in between.
        self.escalated = {}
        other = snapshot([ready(100, blocked_by=['#101'])])
        self.tick(other, after=2 * HOUR)
        changed = self.clock.now
        self.tick(other, after=2 * HOUR)  # the same block: nothing again
        self.assertEqual(self.events(QUEUE_BLOCKED),
                         [('activation', f'queue-blocked:-:{int(DAY)}'),
                          ('resolution', f'queue-blocked:-:{int(DAY)}'),
                          ('reopening', f'queue-blocked:-:{int(changed)}')])
        self.assertIn('the blocked work or its reasons changed', self.notifier.sent[1][2])
        notice = self.notifier.sent[2][3]
        self.assertIn('1 admitted items blocked (#100 (blocked by #101))', notice.stopped)
        self.assertEqual(notice.since, DAY)  # the condition lasts since its start
        # Other reasons for the same work are another block too.
        self.tick(snapshot([ready(100, cycle=['#100', '#101'])]), after=60)
        self.assertIn('#100 (dependency cycle #100, #101)', self.notifier.sent[-1][3].stopped)
        # Back to the first block, told today already: a new episode, with a line alone.
        self.escalated = self.ESCALATED
        self.tick(after=60)
        self.assertEqual([e for e, _ in self.events(QUEUE_BLOCKED)],
                         ['activation', 'resolution', 'reopening', 'resolution', 'reopening',
                          'resolution'])
        self.assertTrue(any(f'queue-blocked:{int(self.clock.now)} (reopening): not sent, the '
                            'same block' in line for line in self.lines), self.lines)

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
                     'the pause of the operator nor the maintenance of the host'):
            with self.subTest(text=text):
                self.assertIn(text, section)
        reference = (ROOT / 'docs/devloop/reference.md').read_text()
        for key in ('`[notify] queue_stopped_minutes`',
                    '`[notify] authorization_cap_notices_per_day`',
                    '`queue-stopped:-:<episode>`', '`authorization-cap:-:<episode>`',
                    '`queue-blocked:-:<episode>`'):
            with self.subTest(key=key):
                self.assertIn(key, reference)


if __name__ == '__main__':
    unittest.main()
