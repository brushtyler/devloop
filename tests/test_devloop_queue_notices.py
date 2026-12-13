"""devloop: the notices of the queue to the operator (#1051, child B of #1048).

Two conditions of the dispatcher, told with ``devloop notify`` and the envelope of the mailbox
of child A (#1050): the stopped queue (ready issues and no turn nor PR in progress for
``[notify] queue_stopped_minutes``, 2 hours) and the cap of the authorizations of the supervisor
reached with ready issues refused (at most ``[notify] authorization_cap_notices_per_day``, one,
per UTC day). Each with a simulated state: under the threshold no notice, past it one, the same
state no repetition, the resolution a distinct event, a reopening a new episode; the state in
the state_dir across a restart; the thresholds of the overlay with their defaults; the guide.
"""

import dataclasses
import json
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

import test_devloop_supervisor_authorization as auth_tests
from devloop import __main__ as main
from devloop import config, notify, queuenotice, runloop
from devloop.config import ConfigError, NotifyPolicy
from devloop.planning import Snapshot
from devloop.queuenotice import AUTHORIZATION_CAP, QUEUE_STOPPED, QueueNotices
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


def snapshot(issues=(), prs=(), working=()):
    return Snapshot(prs=list(prs), ready_issues=list(issues), working_issues=list(working))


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
                     'midnight UTC'):
            with self.subTest(text=text):
                self.assertIn(text, section)
        reference = (ROOT / 'docs/devloop/reference.md').read_text()
        for key in ('`[notify] queue_stopped_minutes`',
                    '`[notify] authorization_cap_notices_per_day`',
                    '`queue-stopped:-:<episode>`', '`authorization-cap:-:<episode>`'):
            with self.subTest(key=key):
                self.assertIn(key, reference)


if __name__ == '__main__':
    unittest.main()
