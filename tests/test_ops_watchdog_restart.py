"""The watchdog of the roles at a restart of the supervisor (#1171), on a fixture of the restart:
the session of before, with its start of ``start-role.sh``, and the new one, with another.

1. The wakes attributed to their start: ``role-wait.sh`` records the start (``avvio=<avvio>``)
   with a wake delivered and with a failed delivery, and ``role-watchdog.sh`` counts them only
   when they are of the start of the last heartbeat or rest (``heartbeat/<role>.session``,
   ``ops_delivery_current`` of ``ops/lib.sh``): those of the session of before open no episode
   on the new one, those of the current session stay told, with the same key. The failure
   recorded by the detached waiter of a closed session, with its start, is in
   ``CodexWakeDeliveryTests`` (tests/test_ops_codex_wake.py), which has the fixture of tmux.
2. The switch to the backend ``mailbox`` before ``devloop run`` publishes it: the watchdog,
   which still writes its notice itself, marks it in ``operator-box`` (``<since> controllo``), and
   ``watchdog alarm`` of the devloop command of the host does not have ``devloop notify`` write it
   again within the interval of ``[notify]``; after it, the same key, as always. The fallback
   stays for a real failure of the channel.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. It reuses the helpers of ``RoleWatchdogTests``
(tests/test_ops_watchdog.py) by assignment, never by inheritance, so that its tests do not run
twice, and the wake-up of ``WakeUpCase`` (tests/test_ops_wait.py), a base without tests. The
scripts run as the user of the tests on temporary directories, with the shims of
``OpsTestCase`` (tests/helpers/ops.py).
"""
import os
import subprocess
import time
import unittest

import test_ops_wait
import test_ops_watchdog
from helpers.ops import BASH, FAKE_AGENT, FAKE_COORDINATOR, FAKE_DEVLOOP, FAKE_SUPERVISOR, OPS
from helpers.ops import OpsTestCase

WATCHDOG = test_ops_watchdog.RoleWatchdogTests
# The starts of start-role.sh of the two sessions ("<pid>-<epoch>-<random>").
OLD_START = '4242-1766300000-17'
NEW_START = '5151-1767000000-23'
DAY = 86400


def utc(at):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at))


class RestartFixture(OpsTestCase):
    """The host of ``RoleWatchdogTests`` and the restart of the supervisor of a project."""

    project = WATCHDOG.project
    turn_on = WATCHDOG.turn_on
    beat = WATCHDOG.beat
    watchdog = WATCHDOG.watchdog
    messages = WATCHDOG.messages
    operator_alarm = WATCHDOG.operator_alarm
    alarm = WATCHDOG.alarm
    notify_backend = WATCHDOG.notify_backend
    sentinel_state = WATCHDOG.sentinel_state
    at_rest = WATCHDOG.at_rest

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_AGENT))
        # The messages are the watchdog's files, 640.
        (self.bin / 'chmod').unlink()
        self.projects = {}

    def restart(self, name, age=60, start=NEW_START, beat=True):
        """The new session of the supervisor of ``name``, of the start ``start``: its role-wait.sh
        wrote the mark of the session (and its heartbeat, when ``beat``) ``age`` seconds ago, as
        record_beat_session does. Its time."""
        at = int(time.time()) - age
        if beat:
            self.beat(name, 'supervisor', age)
        (self.projects[name][0] / 'heartbeat/supervisor.session').write_text(
            f'{at} devloop-supervisor-{name} {start}\n')
        return at

    def record(self, name, kind, age, start=None, why='sessione-chiusa'):
        """The record ``kind`` (``delivered`` or ``delivery-failed``) of ``age`` seconds ago, as
        role-wait.sh writes it with the start ``start`` (#1171), or without it (None: a record
        written before #1171). Its time."""
        at = int(time.time()) - age
        fields = [str(at)]
        if kind == 'delivery-failed':
            fields.append(why)
        if start is not None:
            fields.append(f'avvio={start}')
        (self.projects[name][0] / f'heartbeat/supervisor.{kind}').write_text(
            ' '.join(fields) + '\n')
        return at


class PreviousSessionTests(RestartFixture):
    """1. The wakes of the session of before open no episode on the new one; those of the
    current session stay told."""

    def assert_quiet(self, name, done, at, kind):
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'la consegna della sveglia delle {utc(at)} ', done.stdout)
        self.assertIn(f'heartbeat/supervisor.{kind}) è di un avvio precedente del ruolo: non '
                      'conta', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(self.messages(name, 'to-operator'), [])
        self.assertEqual(self.messages(name, 'to-supervisor'), [])
        self.assertIsNone(self.operator_alarm(name))

    def test_a_wake_of_the_previous_session_opens_no_episode(self):
        # #1171: at the end of a maintenance the watchdog took for current a wake not answered
        # eight days before, and told the operator. The new session beats, with its own start:
        # the wake of the session of before, with its start or recorded before #1171 without one
        # (older than the new heartbeat), is no anomaly of the new session.
        for start in (OLD_START, None):
            with self.subTest(start=start):
                name = f'p{"old" if start else "legacy"}'
                self.project(name)
                self.restart(name)
                at = self.record(name, 'delivered', 8 * DAY, start=start)
                done = self.watchdog(name)
                self.assert_quiet(name, done, at, 'delivered')
                self.assertIn('supervisore ok (battito di 1 minuti fa)\n', done.stdout)

    def test_a_failure_of_the_previous_session_opens_no_episode(self):
        # The waiter of the closed session records its failure after the start of the new one:
        # newer than the new heartbeat, of another start. And a failure recorded before #1171,
        # older than the new heartbeat.
        for start, age in ((OLD_START, 10), (None, 2 * DAY)):
            with self.subTest(start=start):
                name = f'p{"old" if start else "legacy"}'
                self.project(name)
                self.restart(name)
                at = self.record(name, 'delivery-failed', age, start=start)
                done = self.watchdog(name)
                self.assert_quiet(name, done, at, 'delivery-failed')
                self.assertIn('supervisore ok (battito di 1 minuti fa)\n', done.stdout)

    def test_at_rest_a_failure_of_the_previous_session_is_no_anomaly(self):
        # The new session at rest: the failure of the waiter of the session of before, after the
        # start of the rest, is not an anomaly of the rest.
        self.sentinel_state('active')
        self.project('alpha')
        start = self.restart('alpha', age=120, beat=False)
        self.at_rest('alpha', 'supervisor', start=start)
        at = self.record('alpha', 'delivery-failed', 30, start=OLD_START)
        done = self.watchdog('alpha')
        self.assert_quiet('alpha', done, at, 'delivery-failed')
        self.assertIn(f'supervisore riposo (a riposo dal {utc(start)}, coda vuota)\n',
                      done.stdout)

    def test_the_wakes_of_the_current_session_stay_told(self):
        # A wake of the current session not answered for more than 900 seconds: the anomaly of
        # #1003, with its text and its key, once; the same for a record without the start newer
        # than the last heartbeat, and without the mark of the session (before #1098).
        cases = (('current', NEW_START, True), ('legacy', None, True), ('nomark', NEW_START, False))
        for name, start, mark in cases:
            with self.subTest(name=name):
                self.project(name)
                if mark:
                    self.restart(name, age=1200)
                else:
                    self.beat(name, 'supervisor', 1200)
                at = self.record(name, 'delivered', 1000, start=start)
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                [notice] = self.messages(name, 'to-operator')
                self.assertEqual(notice, f'watchdog dei ruoli, progetto {name} (brushtyler/{name}): '
                                         'il supervisore è senza risposta alla sveglia consegnata '
                                         f"alle {utc(at)}: da più di 900s non l'ha rilanciata né "
                                         'ha ripreso i battiti, per esempio fermo su una domanda '
                                         'interattiva della CLI.\n')
                self.assertNotIn('avvio precedente', done.stdout)
                self.assertEqual((self.projects[name][1] / 'last').read_text(),
                                 f'supervisor=anomalia@{at}:sveglia\n')
                self.assertIn('stato invariato', self.watchdog(name).stdout)
                self.assertEqual(len(self.messages(name, 'to-operator')), 1)

    def test_a_failure_of_the_current_session_stays_told(self):
        # A failed delivery of the current session, in the normal wait and at rest: the anomaly
        # of #1101, with its reason and without the start in the text.
        self.sentinel_state('active')
        self.project('alpha')
        self.restart('alpha', age=60)
        at = self.record('alpha', 'delivery-failed', 10, start=NEW_START, why='bozza-non-inviata')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [notice] = self.messages('alpha', 'to-operator')
        self.assertEqual(notice, 'watchdog dei ruoli, progetto alpha (brushtyler/alpha): il '
                                 f'supervisore è consegna della sveglia delle {utc(at)} non '
                                 'riuscita (bozza-non-inviata): verificare la sessione del '
                                 'ruolo.\n')
        self.assertEqual((self.projects['alpha'][1] / 'last').read_text(),
                         f'supervisor=anomalia@{at}:consegna\n')
        self.project('rest')
        start = self.restart('rest', age=120, beat=False)
        self.at_rest('rest', 'supervisor', start=start)
        at = self.record('rest', 'delivery-failed', 30, start=NEW_START)
        done = self.watchdog('rest')
        self.assertIn(f'la consegna della sveglia delle {utc(at)} non è riuscita '
                      '(sessione-chiusa): verificare la sessione del ruolo', done.stdout)
        self.assertEqual(len(self.messages('rest', 'to-operator')), 1)


class DeliveryRecordTests(RestartFixture):
    """The records of the deliveries with their start, read by ops/lib.sh."""

    def lib(self, script):
        box = self.projects['alpha'][0]
        return subprocess.run(
            [BASH, '-c', f'. "$1"; COORDINATION_DIR="$2"; {script}', '_', str(OPS / 'lib.sh'),
             str(box)], capture_output=True, text=True, timeout=60,
            env=dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}'))

    def test_the_start_is_read_and_kept_out_of_the_reason(self):
        self.project('alpha')
        at = self.record('alpha', 'delivery-failed', 5, start=NEW_START, why='errore-tmux')
        done = self.lib('ops_delivery_failed supervisor; ops_delivery_start supervisor '
                        'delivery-failed')
        self.assertEqual(done.stdout, f'{at} errore-tmux\n{NEW_START}\n', done.stderr)
        # A record of before #1171: no start, the reason as it is.
        at = self.record('alpha', 'delivery-failed', 5, why='sessione-occupata:turno-attivo')
        done = self.lib('ops_delivery_failed supervisor; ops_delivery_start supervisor '
                        'delivery-failed')
        self.assertEqual(done.stdout, f'{at} sessione-occupata:turno-attivo\n-\n', done.stderr)
        # Only the start, without a reason: not a failure.
        (self.projects['alpha'][0] / 'heartbeat/supervisor.delivery-failed').write_text(
            f'{at} avvio={NEW_START}\n')
        self.assertEqual(self.lib('ops_delivery_failed supervisor').returncode, 1)
        # Without the record: nothing, and 1.
        done = self.lib('ops_delivery_start supervisor delivered')
        self.assertEqual((done.returncode, done.stdout), (1, ''))


class RoleWaitStartTests(test_ops_wait.WakeUpCase):
    """role-wait.sh records the start of its session with the wake delivered (#1171)."""

    def setUp(self):
        super().setUp()
        (self.bin / 'chmod').unlink()
        self.heartbeats = self.tmp / 'coordination/heartbeat'
        self.heartbeats.mkdir()
        (self.tmp / 'coordination/rest').mkdir()

    def test_a_wake_delivered_is_recorded_with_the_start(self):
        command, env = self.wait_command('--period', '1')
        for given, recorded in ((NEW_START, NEW_START), ('', '-')):
            with self.subTest(start=given):
                env['DEVLOOP_ROLE_START_ID'] = given
                done = subprocess.run(command, capture_output=True, text=True, env=env,
                                      stdin=subprocess.DEVNULL, timeout=120)
                self.assertTrue(done.stdout.startswith('periodo:'), done.stdout + done.stderr)
                # The cursor of the stream (#1217) between the time and the start.
                at, *_, start = (self.heartbeats / 'supervisor.delivered').read_text().split()
                session = (self.heartbeats / 'supervisor.session').read_text().split()
                self.assertEqual(start, f'avvio={recorded}')
                self.assertEqual(session[2], recorded)
                self.assertGreaterEqual(int(at), int(session[0]))


class MailboxSwitchTests(RestartFixture):
    """2. The switch to the backend ``mailbox`` before the first tick of devloop run: one write
    in the mailbox, the fallback after a real failure, the same key and cadence."""

    def stopped(self, name, backend):
        """The supervisor of ``name`` stopped, with the backend ``backend`` in the stream of the
        events: the watchdog's notice, ``(since, text)``."""
        self.project(name)
        self.notify_backend(name, backend)
        self.beat(name, 'supervisor', 7300)
        done = self.watchdog(name)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return self.operator_alarm(name)

    def move(self, name, since, how='controllo'):
        """The notice of the watchdog and its sign moved to ``since``."""
        state = self.projects[name][1]
        _, text = self.operator_alarm(name)
        (state / 'operator').write_text(f'{since} {text}\n')
        (state / 'operator-box').write_text(f'{since} {how}\n')

    def test_before_the_first_tick_the_notice_is_written_once(self):
        # #1171: the overlay switched to "mailbox", and devloop run has not published it yet in
        # the stream (still "telegram", or nothing): the watchdog writes its notice itself, and
        # devloop notify, which reads the overlay, would write it a second time seconds later.
        for backend in ('telegram', None):
            with self.subTest(backend=backend):
                name = f'p{backend or "x"}'
                since, text = self.stopped(name, backend)
                self.assertEqual(self.messages(name, 'to-operator'), [f'{text}\n'])
                state = self.projects[name][1]
                self.assertEqual((state / 'operator-box').read_text(), f'{since} controllo\n')
                for published in (backend, 'mailbox'):
                    # Also after devloop run published "mailbox": no second write.
                    self.notify_backend(name, published)
                    self.assertIn('stato invariato', self.watchdog(name).stdout)
                    done, args = self.alarm(name, notify='mailbox')
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    self.assertIsNone(args)
                    self.assertIsNone(self.runuser_args)
                    self.assertIn(f"dalle {utc(since)}, è già in to-operator/, scritto dal "
                                  'watchdog: devloop notify (backend mailbox) lo ripete dopo '
                                  "l'intervallo di [notify] (900s), con la stessa chiave",
                                  done.stdout)
                    self.assertEqual(self.messages(name, 'to-operator'), [f'{text}\n'])

    def test_after_the_interval_the_same_key_and_the_fallback_on_a_failure(self):
        # The cadence of [notify]: within the interval from the write of the watchdog nothing,
        # after it devloop notify with the same key of the episode; a failure of the channel then
        # leads to the fallback, which does not write the notice again.
        since, text = self.stopped('alpha', 'telegram')
        clone = self.tmp / 'clone-alpha'
        old = since - 960
        self.move('alpha', old)
        done, args = self.alarm('alpha', notify='mailbox', interval=3600)
        self.assertIsNone(args, done.stdout)
        self.assertIn("l'intervallo di [notify] (3600s)", done.stdout)
        done, args = self.alarm('alpha', notify='mailbox')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(args, ['-u', 'devloop-alpha', '-H', '--', '/usr/bin/env',
                                'PATH=/usr/bin:/bin', 'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                                f'{clone}/launcher', 'notify', '--require-channel', '--key',
                                f'roles-stopped:alpha:{old}', text])
        self.assertIsNone(self.runuser_args)
        done, args = self.alarm('alpha', notify='mailbox', delivered=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop notify non ha consegnato', done.stdout)
        self.assertIsNotNone(self.runuser_args)
        self.assertIn("è già in to-operator/: niente da scrivere", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [f'{text}\n'])

    def test_a_notice_written_by_the_fallback_or_left_to_devloop_notify_is_as_before(self):
        # The sign of the fallback, which follows an attempt of devloop notify, and a notice the
        # watchdog left to devloop notify: devloop notify runs, as before.
        since, text = self.stopped('alpha', 'telegram')
        self.move('alpha', since, how='ripiego')
        done, args = self.alarm('alpha', notify='mailbox')
        self.assertEqual(args[-5:], ['notify', '--require-channel', '--key',
                                     f'roles-stopped:alpha:{since}', text], done.stdout)
        since, text = self.stopped('beta', 'mailbox')
        self.assertEqual(self.messages('beta', 'to-operator'), [])
        done, args = self.alarm('beta', notify='mailbox')
        self.assertEqual(args[-5:], ['notify', '--require-channel', '--key',
                                     f'roles-stopped:beta:{since}', text], done.stdout)
        # With Telegram in the overlay, the sign of the watchdog changes nothing.
        since, text = self.stopped('gamma', 'telegram')
        done, args = self.alarm('gamma', notify='telegram')
        self.assertEqual(args[-4:], ['notify', '--key', f'roles-stopped:gamma:{since}', text])


del WATCHDOG

if __name__ == '__main__':
    unittest.main()
