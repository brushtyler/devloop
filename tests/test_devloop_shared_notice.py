"""devloop: the notices of the supervisor under the key of the dispatcher's (#1120).

The control plane groups the envelopes of the mailbox by host, project and key: the alarm of the
supervisor and the structured reminder of the dispatcher about the same block must expose the
same key. ``devloop notify --condition`` reads the open episode from the state of devloop (the
waits of the operator, #1052; the notices of the queue, #1051, #1127), never from the time of the
send: the same key for the same subject and episode, a reopening still distinct, no notice
beyond the cadences already approved, and the free path when no key is shared. GitHub, the
holds, the clock and the mailbox are simulated (the fakes of ``test_devloop_waits``)."""

import contextlib
import io
import json
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
import test_devloop_queue_notices as queue_tests
from devloop import notify, sharednotice, waits
from devloop.queuenotice import AUTHORIZATION_CAP, QUEUE_BLOCKED, QUEUE_STOPPED, QueueNotices
from test_devloop_waits import HOUR, START, Base, Box, confirmed_hold, fields

# The language of the project, as that of ``CFG``: the texts of the envelope in it.
MAILBOX_OVERLAY = ('repo = "o/r"\nlanguage = "Italian"\n[notify]\nbackend = "mailbox"\n'
                   'mailbox = "/x/host/mailbox.sh"\ninterval = 900\n')
TELEGRAM_OVERLAY = ('repo = "o/r"\n[notify]\nbackend = "telegram"\nchat_id = 42\n'
                    'token_file = "/k/bot.token"\n')


class SharedBase(Base):
    """The dispatcher of ``test_devloop_waits`` and ``devloop notify`` of the supervisor on the
    same state_dir, the overlay beside it, with the same clock and the same fake mailbox."""

    def setUp(self):
        super().setUp()
        self.overlay = self.state / 'config.local.toml'
        self.overlay.write_text(MAILBOX_OVERLAY)
        original = notify.from_overlay
        for patch in (mock.patch.dict(notify.CHANNELS, {'mailbox': Box}),
                      mock.patch.object(cli, 'log', self.lines.append),
                      mock.patch.object(cli.notify, 'from_overlay', lambda path, log: original(
                          path, log=log, clock=self.clock))):
            patch.start()
            self.addCleanup(patch.stop)

    def supervisor(self, *argv, message='supervisore, progetto o/r: blocco'):
        """``devloop notify`` as the supervisor runs it: its exit code."""
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            cli.main(['--local-config', str(self.overlay), 'notify', *argv, message])
        return caught.exception.code

    def keys(self):
        return [(f['event'], f['notice']) for f in map(fields, Box.sent)]


class EscalationTests(SharedBase):
    def test_the_supervisor_and_the_dispatcher_share_the_key(self):
        # brushtyler/devloop-control#72: the alarm of the supervisor and the reminder of the
        # dispatcher on the same escalation were two items of the agenda.
        self.gh.escalated[7] = START - HOUR
        self.tick()
        waits_state = (self.state / 'operator-waits.json').read_bytes()
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        # Only a read of the state of the dispatcher.
        self.assertEqual((self.state / 'operator-waits.json').read_bytes(), waits_state)
        self.tick(12)
        key = f'operator-escalation:issue-7:{START - HOUR}'
        self.assertEqual(self.keys(), [('activation', key), ('activation', key)])
        supervisor, dispatcher = map(fields, Box.sent)
        # The episode is the label event, never the time of the send.
        self.assertEqual(supervisor['episode'], str(START - HOUR))
        for name in ('condition', 'subject', 'episode', 'class', 'since', 'unblock-by'):
            self.assertEqual(supervisor[name], dispatcher[name], name)
        self.assertIn('supervisore, progetto o/r', Box.sent[0].split('\n\n', 1)[1])

    def test_a_pull_request(self):
        self.prs = [SimpleNamespace(number=40, labels={self.cfg.labels.needs_operator})]
        self.gh.escalated[40] = START
        self.tick()
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--pr', '40'), 0)
        self.assertEqual(self.keys(), [('activation', f'operator-escalation:pr-40:{START}')])

    def test_a_reopening_stays_distinct(self):
        self.gh.escalated[7] = START
        self.tick()
        self.tick(13)
        del self.gh.escalated[7]
        self.tick(1)
        again = START + 20 * HOUR
        self.clock.now = again
        self.gh.escalated[7] = again
        self.tick()
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        self.tick(12)
        first = f'operator-escalation:issue-7:{START}'
        second = f'operator-escalation:issue-7:{again}'
        self.assertEqual(self.keys(), [('activation', first), ('resolution', first),
                                       ('reopening', second), ('reopening', second)])

    def test_a_chronic_block_adds_no_notice(self):
        self.gh.escalated[7] = START
        self.tick()
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        self.clock.now += 600
        # The same block, told again within the interval: the deduplication of the key.
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        for _ in range(12):  # three days of the same escalation
            self.tick(6)
        key = f'operator-escalation:issue-7:{START}'
        # One notice of the supervisor, one of the dispatcher: the cadences already approved.
        self.assertEqual(self.keys(), [('activation', key), ('activation', key)])
        self.assertTrue(any('already attempted' in line for line in self.lines), self.lines)

    def test_told_before_the_threshold_it_is_resolved_and_reopened(self):
        # The supervisor tells the escalation before the threshold of the reminder, and the
        # label goes before it: the dispatcher sends the resolution of that episode, and the
        # next one on the same issue is a reopening, told under its own key.
        self.gh.escalated[7] = START
        self.tick()
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        del self.gh.escalated[7]
        self.tick(1)
        again = START + 2 * HOUR
        self.clock.now = again
        self.gh.escalated[7] = again
        self.tick(1)
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        first = f'operator-escalation:issue-7:{START}'
        second = f'operator-escalation:issue-7:{again}'
        self.assertEqual(self.keys(), [('activation', first), ('resolution', first),
                                       ('reopening', second)])
        # The reminder keeps its threshold: the reopening of the dispatcher at 12 hours.
        self.tick(10)
        self.assertEqual(self.keys()[3:], [])
        self.tick(1)
        self.assertEqual(self.keys()[3:], [('reopening', second)])

    def test_the_end_seen_between_the_send_and_the_record_waits_for_it(self):
        # R2-1: the dispatcher sees the end of the block after the notice of the supervisor went
        # and before it is recorded. Its step waits for the record (``told_lock``), so the told
        # episode is resolved, never dropped as untold, and the next one is a reopening.
        self.gh.escalated[7] = START
        self.tick()
        record, ticks = sharednotice.record_told, []

        def late_record(*args, **kwargs):
            del self.gh.escalated[7]
            dispatcher = threading.Thread(target=self.tick, args=(1,))
            dispatcher.start()
            # Long enough for the step to end, were it not waiting for the record.
            dispatcher.join(0.5)
            ticks.append(dispatcher)
            return record(*args, **kwargs)

        with mock.patch.object(sharednotice, 'record_told', late_record):
            self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'),
                             0)
        ticks[0].join(10)
        self.assertFalse(ticks[0].is_alive())
        first = f'operator-escalation:issue-7:{START}'
        self.assertEqual(self.keys(), [('activation', first), ('resolution', first)])
        again = START + 2 * HOUR
        self.clock.now = again
        self.gh.escalated[7] = again
        self.tick(1)
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 0)
        self.assertEqual(self.keys()[2:], [('reopening', f'operator-escalation:issue-7:{again}')])

    def test_a_record_not_readable_leaves_the_reminder(self):
        self.gh.escalated[7] = START
        self.tick()
        (self.state / waits.TOLD_FILE).write_text('{')
        del self.gh.escalated[7]
        self.tick(1)
        self.assertEqual(Box.sent, [])
        self.assertTrue(any(f'{waits.TOLD_FILE} not readable' in line for line in self.lines),
                        self.lines)

    def test_without_an_open_episode_the_free_path(self):
        # The label was added after the latest tick: no episode yet, and no time of the send.
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'),
                         sharednotice.NOT_SHARED)
        self.assertEqual(Box.sent, [])
        self.assertIn('no open episode', self.lines[-1])
        self.assertIn('free path', self.lines[-1])

    def test_without_the_mailbox_the_free_path(self):
        self.gh.escalated[7] = START
        self.tick()
        for text in (TELEGRAM_OVERLAY, 'repo = "o/r"\n'):
            with self.subTest(text=text):
                self.overlay.write_text(text)
                self.assertEqual(
                    self.supervisor('--condition', 'operator-escalation', '--issue', '7'),
                    sharednotice.NOT_SHARED)
        self.assertEqual(Box.sent, [])

    def test_a_failed_send_exits_with_1(self):
        self.gh.escalated[7] = START
        self.tick()
        Box.fail = True
        self.assertEqual(self.supervisor('--condition', 'operator-escalation', '--issue', '7'), 1)


class HostStepTests(SharedBase):
    def test_the_key_of_the_hold(self):
        self.pinner.steps = [confirmed_hold(pr=12, at=START)]
        self.tick()
        self.assertEqual(self.supervisor('--condition', 'host-step-pending', '--pr', '12'), 0)
        self.tick(24)
        key = f'host-step-pending:pr-12:{START}'
        self.assertEqual(self.keys(), [('activation', key), ('activation', key)])

    def test_told_before_the_threshold_it_is_resolved(self):
        self.pinner.steps = [confirmed_hold(pr=12, at=START)]
        self.tick()
        self.assertEqual(self.supervisor('--condition', 'host-step-pending', '--pr', '12'), 0)
        self.pinner.steps = []  # the hold released before the threshold
        self.tick(2)
        key = f'host-step-pending:pr-12:{START}'
        self.assertEqual(self.keys(), [('activation', key), ('resolution', key)])


class QueueTests(SharedBase):
    def queue(self):
        recorder = queue_tests.Recorder()
        return recorder, QueueNotices(self.state, recorder, log=self.lines.append,
                                      clock=self.clock)

    def test_the_cap_of_the_authorizations(self):
        recorder, notices = self.queue()
        notices.cap_refused(7, 10, self.cfg)
        self.assertEqual(self.supervisor('--condition', AUTHORIZATION_CAP), 0)
        ((event, key, _, _),) = recorder.sent
        self.assertEqual(self.keys(), [(event, key)])
        self.assertEqual(key, f'{AUTHORIZATION_CAP}:-:{START}')

    def test_a_reopening_the_daily_limit_suppressed_is_not_told(self):
        recorder, notices = self.queue()
        notices.cap_refused(7, 10, self.cfg)
        notices.cap_check(10, 12, self.cfg)  # the operator raised the cap
        self.clock.now += HOUR
        notices.cap_refused(8, 12, self.cfg)  # reached again the same day
        self.assertEqual([e for e, *_ in recorder.sent], ['activation', 'resolution'])
        self.assertEqual(self.supervisor('--condition', AUTHORIZATION_CAP), 0)
        self.assertEqual(Box.sent, [])
        self.assertIn('daily limit', self.lines[-1])

    def test_the_blocked_backlog_and_its_reopening(self):
        recorder, notices = self.queue()
        blocked = queue_tests.BlockedBacklogTests
        snap = blocked.BLOCKED

        def tick(after=0, active=False):
            self.clock.now += after
            notices.blocked(snap, self.cfg, active, lambda: blocked.ESCALATED)

        tick()
        tick(after=2 * HOUR)
        self.assertEqual(self.supervisor('--condition', QUEUE_BLOCKED), 0)
        tick(active=True, after=60)
        # Another block the same UTC day: a reopening, with its own key.
        snap = queue_tests.snapshot([queue_tests.ready(1, blocked_by=['#2'])])
        tick(after=60)
        tick(after=2 * HOUR)
        self.assertEqual(self.supervisor('--condition', QUEUE_BLOCKED), 0)
        told = [(event, key) for event, key, _, _ in recorder.sent]
        self.assertEqual([e for e, _ in told], ['activation', 'resolution', 'reopening'])
        self.assertEqual(self.keys(), [told[0], told[2]])
        self.assertNotEqual(told[0][1], told[2][1])

    def test_a_state_before_1120_is_an_activation(self):
        path = self.state / 'queue-notices.json'
        path.write_text(json.dumps({QUEUE_STOPPED: {'open': str(START), 'open_since': START}}))
        self.assertEqual(self.supervisor('--condition', QUEUE_STOPPED), 0)
        self.assertEqual(self.keys(), [('activation', f'{QUEUE_STOPPED}:-:{START}')])

    def test_a_cap_before_1120_adds_no_notice_beyond_the_limit(self):
        # Before #1120 the cap recorded neither the event nor whether its notice went, also
        # for a reopening the daily limit suppressed: that state cannot say it, and the
        # episode counts as not told.
        recorder, notices = self.queue()
        notices.cap_refused(7, 10, self.cfg)
        notices.cap_check(10, 12, self.cfg)
        self.clock.now += HOUR
        notices.cap_refused(8, 12, self.cfg)  # suppressed by the limit of 1 a day
        self.assertEqual([e for e, *_ in recorder.sent], ['activation', 'resolution'])
        path = self.state / 'queue-notices.json'
        state = json.loads(path.read_text())
        for name in ('event', 'told'):
            del state[AUTHORIZATION_CAP][name]
        path.write_text(json.dumps(state))
        self.assertEqual(self.supervisor('--condition', AUTHORIZATION_CAP), 0)
        self.assertEqual(Box.sent, [])
        self.assertIn('daily limit', self.lines[-1])

    def test_without_an_open_episode_the_free_path(self):
        self.assertEqual(self.supervisor('--condition', 'queue-stopped'),
                         sharednotice.NOT_SHARED)
        self.assertEqual(Box.sent, [])


class ArgumentTests(SharedBase):
    def test_arguments_not_valid(self):
        for argv in (('--condition', 'operator-escalation'),
                     ('--condition', 'operator-escalation', '--issue', '7', '--pr', '8'),
                     ('--condition', 'operator-escalation', '--issue', '0'),
                     ('--condition', 'host-step-pending', '--issue', '7'),
                     ('--condition', 'queue-stopped', '--issue', '7'),
                     ('--condition', 'run-stopped'),
                     ('--condition', 'queue-stopped', '--key', 'supervisor:x'),
                     ('--condition', 'queue-stopped', '--require-channel'),
                     ('--issue', '7')):
            with self.subTest(argv=argv):
                self.assertEqual(self.supervisor(*argv), 2)
        self.assertEqual(Box.sent, [])


class DocsTests(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_the_runbook_and_the_reference_name_the_shared_key(self):
        runbook = (self.ROOT / 'docs/devloop/roles/supervisor.md').read_text(encoding='utf-8')
        reference = (self.ROOT / 'docs/devloop/reference.md').read_text(encoding='utf-8')
        for text in (runbook, reference):
            self.assertIn('notify --condition', text)
            for condition in sharednotice.CONDITIONS:
                self.assertIn(condition, text)


if __name__ == '__main__':
    unittest.main()
