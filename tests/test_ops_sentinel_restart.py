"""The surveillance of the supervisor at rest across a restart of the sentinel and of the watchdog
(#1233, the offline part of #1221).

On 30 December, during a global OOM of the host, the sentinel of the roles at rest
(``ops/host/role-sentinel.sh``) went past the ``WatchdogSec=`` of its unit and systemd restarted
it. These tests check, on isolated fixtures, what happens then:

1. **The sentinel.** After a restart the wake-up of the supervisor at rest resumes: the events
   written while the sentinel was down wake it, from the cursor of the sentinel kept in its
   ``STATE_DIRECTORY``; and a round stopped in its middle (systemd kills the unit at the
   ``WatchdogSec=``) loses no wake: the cursor of the sentinel advances only at the end of the
   round (``stream.cursor.next``, then ``stream.cursor``).
2. **The cursor of the supervisor.** The events arrived in the meantime stay deliverable: the
   wake-up of the supervisor (``ops/host/role-wait.sh``) gives them all from its own cursor,
   which the sentinel never touches.
3. **The watchdog.** ``ops/host/role-watchdog.sh`` tells the sentinel not active while it is
   restarted, and after the restart sees the rest again; a check of its own stopped before it
   saves its state loses no notice: the next one tells it again.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. It reuses ``RolesFixture``
(tests/test_ops_interactive_wait.py), a base without tests, on ``CheckHostCase``
(tests/helpers/ops.py): every script runs as the user of the tests on temporary directories,
with the shims of ``OpsTestCase``; no root, no real service, no pressure of memory. The stop of
systemd is a ``SIGKILL`` of the process group of the script, from a shim.
"""
import fcntl
import shlex
import shutil
import subprocess
import time
import unittest

from helpers.ops import BASH, OPS
from test_ops_interactive_wait import RolesFixture

# The events of the downtime of the sentinel: neither is routine for the supervisor.
ADMITTED = 'issue #1215 labeled agent:working by brushtyler-devloop-dispatcher[bot]'
OPENED = 'PR #1216 opened by brushtyler-devloop-implementer[bot]'
SENTINEL_UNIT = 'devloop-role-sentinel@_default'


class RestartFixture(RolesFixture):
    """``RolesFixture`` with the stop of systemd and the supervisor at rest. No tests."""

    def setUp(self):
        super().setUp()
        self.wake = self.rest / 'supervisor.wake'
        # systemctl: the state of the service of devloop and of the sentinel, from files; with
        # the file ``stop`` present, the call of the round stops the script as systemd does at
        # the WatchdogSec= of the unit, with a SIGKILL of its process group.
        self.sentinel_unit = self.tmp / 'sentinel-unit'
        self.sentinel_unit.write_text('active\n')
        self.stop = self.tmp / 'stop'
        self.shim('systemctl', f'''[ -e {shlex.quote(str(self.stop))} ] && kill -9 0
case "$1" in
is-active)
    case "$2" in
    {SENTINEL_UNIT}*) state=$(cat {shlex.quote(str(self.sentinel_unit))}) ;;
    *) state=active ;;
    esac
    echo "$state"; [ "$state" = active ] ;;
is-enabled) echo enabled ;;
show) echo mixed ;;
esac''')

    def at_rest(self, age=60):
        """The supervisor at rest since ``age`` seconds, as role-wait.sh --rest leaves it: its
        state and its lock, held by the tests. Its start."""
        start = int(time.time()) - age
        (self.rest / 'supervisor').write_text(f'{start} riposo\n')
        lock = open(self.rest / 'supervisor.lock', 'a')
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        return start

    def stopped_sentinel(self):
        """A round of the sentinel stopped in its middle, after its read of the stream, as
        systemd stops a unit past its WatchdogSec=."""
        self.stop.touch()
        try:
            return subprocess.run([BASH, str(OPS / 'host/role-sentinel.sh'), '--once',
                                   '--params', str(self.params_files['sentinel'])],
                                  capture_output=True, text=True, stdin=subprocess.DEVNULL,
                                  env=self.env(STATE_DIRECTORY=str(self.sentinel_dir)),
                                  start_new_session=True, timeout=120)
        finally:
            self.stop.unlink()

    def resume(self):
        """The supervisor woken: its wake-up, launched again without --rest, as its runbook
        says. Its output."""
        done = self.wait()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((self.rest / 'supervisor').exists())
        return done.stdout


@unittest.skipIf(BASH is None, 'bash is not installed')
class SentinelRestartTests(RestartFixture):
    """1 and 2: the sentinel restarted, and the cursor of the supervisor."""

    def test_after_a_restart_the_events_of_the_downtime_wake_the_rest(self):
        self.at_rest()
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(self.wake.exists())
        # The sentinel is down, systemd restarts it: the events of the meantime.
        now = time.time()
        self.publish(ADMITTED, now)
        self.publish(OPENED, now)
        cursor = self.cursor.read_text()
        # The new process, with the state of before (StateDirectory=): it wakes the supervisor.
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.wake.read_text().split(' ', 1)[1],
                         f'evento: {time.strftime("%H:%M", time.gmtime(now))} {ADMITTED}\n')
        # It consumes nothing of the supervisor: its wake-up gives both, from its cursor.
        self.assertEqual(self.cursor.read_text(), cursor)
        out = self.resume()
        self.assertIn(ADMITTED, out)
        self.assertIn(OPENED, out)
        identity = (self.stream.dir / 'id').read_text().strip()
        self.assertEqual(self.cursor.read_text().split()[:2], [identity, str(self.stream._seq)])

    def test_a_round_stopped_in_its_middle_loses_no_wake(self):
        # #1233: the round read the stream, then systemd stopped the sentinel before it woke
        # the supervisor. Its cursor advanced only at the end of a round: the restarted
        # sentinel reads the events again, and wakes it.
        self.at_rest()
        now = time.time()
        self.publish(ADMITTED, now)
        before = (self.sentinel_dir / 'stream.cursor').read_text()
        done = self.stopped_sentinel()
        self.assertEqual(done.returncode, -9, done.stdout + done.stderr)
        self.assertFalse(self.wake.exists())
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.wake.read_text().split(' ', 1)[1],
                         f'evento: {time.strftime("%H:%M", time.gmtime(now))} {ADMITTED}\n')
        self.assertNotEqual((self.sentinel_dir / 'stream.cursor').read_text(), before)
        self.assertFalse((self.sentinel_dir / 'stream.cursor.next').exists())
        # Once per rest, and the event is given to the supervisor from its cursor.
        signal = self.wake.read_text()
        self.sentinel()
        self.assertEqual(self.wake.read_text(), signal)
        self.assertIn(ADMITTED, self.resume())

    def test_a_round_stopped_out_of_the_rest_leaves_the_events_to_the_supervisor(self):
        # Without the rest nothing is lost either: the stopped round wrote nothing, and the
        # events stay for the supervisor after its cursor.
        cursor = self.cursor.read_text()
        self.publish(OPENED, time.time())
        done = self.stopped_sentinel()
        self.assertEqual(done.returncode, -9, done.stdout + done.stderr)
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(self.wake.exists())
        self.assertEqual(self.cursor.read_text(), cursor)
        done = self.wait()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(OPENED, done.stdout)


@unittest.skipIf(BASH is None, 'bash is not installed')
class WatchdogRestartTests(RestartFixture):
    """3: the watchdog, while the sentinel is restarted and after a check of its own stopped."""

    def test_the_sentinel_restarted_is_an_anomaly_then_the_rest_again(self):
        start = self.at_rest(age=600)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        done = self.watchdog()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'il supervisore è a riposo dal {since}', done.stdout)
        self.assertEqual(self.messages('to-operator'), [])
        # systemd restarts the sentinel: not active, nobody wakes the role.
        self.sentinel_unit.write_text('activating\n')
        done = self.watchdog()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [notice] = self.messages('to-operator')
        self.assertIn(f'la sentinella {SENTINEL_UNIT} non è attiva (activating): nessuno '
                      'sveglia il ruolo', notice)
        # Restarted: the rest again, and the surveillance goes on; an event wakes the role.
        self.sentinel_unit.write_text('active\n')
        done = self.watchdog()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('il supervisore non è più fermo né in anomalia', done.stdout)
        self.publish(ADMITTED, time.time())
        self.sentinel()
        self.assertTrue(self.wake.exists())
        done = self.watchdog()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(self.messages('to-operator')), 1)
        # The supervisor handles the notice the watchdog left in its mailbox, as its runbook
        # says, and its wake-up gives the event from its cursor.
        for path in (self.box / 'to-supervisor').iterdir():
            if path.is_file():
                path.rename(self.box / 'to-supervisor/done' / path.name)
        self.assertIn(ADMITTED, self.resume())

    def test_a_check_stopped_before_it_saves_its_state_loses_no_notice(self):
        # The check of the watchdog stopped after its notice and before it saves its state (the
        # timer starts a new one): the next check tells the anomaly again, never loses it.
        self.at_rest(age=600)
        self.sentinel_unit.write_text('failed\n')
        real_mv = shutil.which('mv')
        self.shim('mv', f'case "$*" in *last.tmp*) kill -9 0 ;; esac\nexec {real_mv} "$@"')
        done = subprocess.run([BASH, str(OPS / 'host/role-watchdog.sh'), '--params',
                               str(self.params_files['watchdog'])], capture_output=True,
                              text=True, stdin=subprocess.DEVNULL,
                              env=self.env(STATE_DIRECTORY=str(self.watchdog_dir)),
                              start_new_session=True, timeout=120)
        self.assertEqual(done.returncode, -9, done.stdout + done.stderr)
        self.assertFalse((self.watchdog_dir / 'last').exists())
        told = len(self.messages('to-operator'))
        (self.bin / 'mv').unlink()
        done = self.watchdog()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertGreater(len(self.messages('to-operator')), 0)
        self.assertGreaterEqual(len(self.messages('to-operator')), told)
        self.assertIn('supervisor=', (self.watchdog_dir / 'last').read_text())
        self.assertIn(f'la sentinella {SENTINEL_UNIT} non è attiva (failed)',
                      self.messages('to-operator')[-1])


if __name__ == '__main__':
    unittest.main()
