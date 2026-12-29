"""The checks of the tests that a process killed on a timeout or a cancellation has ended (#1186).

In the turn unit of the local tests the PID 1 of the namespace is ``scripts/run-tests.py``, which
does not reap the orphans: a child killed with the group of its command stays a zombie until the
runner ends, and ``os.kill(pid, 0)`` still finds it. The driver below reproduces that without a
unit: a child subreaper (``PR_SET_CHILD_SUBREAPER``) gets the orphans of its descendants as a PID
1 does, and does not reap them while the test looks at them."""

import ctypes
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from helpers.processes import group_running, running, wait_gone, wait_group_gone

ROOT = Path(__file__).resolve().parents[1]
PR_SET_CHILD_SUBREAPER = 36
# Run as a child subreaper, as the PID 1 of the unit: start the command of argv[3] with
# run_in_group, stop it on a timeout or a cancellation (argv[2]), then hold its orphans, unreaped,
# until stdin closes. argv[1] is the file where the command writes the pid of interest.
DRIVER = '\n'.join([
    'import ctypes, subprocess, sys, threading',
    'from devloop.workspace import Cancelled, run_in_group',
    f'assert ctypes.CDLL(None, use_errno=True).prctl({PR_SET_CHILD_SUBREAPER}, 1, 0, 0, 0) == 0',
    'command = sys.argv[3]',
    'try:',
    '    if sys.argv[2] == "timeout":',
    '        run_in_group(["bash", "-c", command], timeout=0.5)',
    '    else:',
    '        event = threading.Event()',
    '        threading.Timer(0.5, event.set).start()',
    '        run_in_group(["bash", "-c", command], timeout=60, cancel=event)',
    'except (subprocess.TimeoutExpired, Cancelled):',
    '    print("stopped", flush=True)',
    'sys.stdin.read()',
])
# A background child whose parent never reaps it (``exec sleep``): killed with its group, it is
# an orphan that only the reaper, the driver, collects. With ``wait`` in place of ``exec`` the
# shell may reap it first, and the test would not see the case of #1186 every time.
ORPHAN = 'sleep 60 & echo $! > {pid}; exec sleep 60'


def subreaper_available():
    if not sys.platform.startswith('linux'):
        return False
    try:
        return hasattr(ctypes.CDLL(None), 'prctl')
    except OSError:
        return False


def state(pid):
    """The state of ``pid`` in /proc, '' without an entry."""
    try:
        return (Path('/proc') / str(pid) / 'stat').read_text().rpartition(')')[2].split()[0]
    except (OSError, IndexError):
        return ''


def parent(pid):
    return int((Path('/proc') / str(pid) / 'stat').read_text().rpartition(')')[2].split()[1])


@unittest.skipUnless(subreaper_available(), 'needs Linux and prctl')
class SubreaperTests(unittest.TestCase):
    """The behaviour of the parallel runner as the PID 1 of the turn unit, without a unit."""

    def drive(self, mode, command):
        """Start the driver on ``command`` (``{pid}``: the file for the pid), wait until it has
        stopped it; return the driver and the pid. The driver ends with the test."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        pid_file = Path(tmp.name) / 'pid'
        driver = subprocess.Popen([sys.executable, '-c', DRIVER, str(pid_file), mode,
                                   command.format(pid=pid_file)],
                                  cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  text=True)

        def end():
            driver.stdin.close()
            driver.wait(timeout=30)
            driver.stdout.close()
        self.addCleanup(end)
        self.assertEqual(driver.stdout.readline(), 'stopped\n')
        return driver, int(pid_file.read_text()), pid_file

    def zombie_of(self, driver, pid):
        """Wait until ``pid`` is a zombie of the driver, as of the PID 1 of the unit."""
        deadline = time.monotonic() + 10
        while state(pid) != 'Z':
            self.assertLess(time.monotonic(), deadline, f'{pid} is not a zombie: {state(pid)!r}')
            time.sleep(0.05)
        self.assertEqual(parent(pid), driver.pid)

    def test_a_child_killed_on_a_timeout_and_not_reaped_has_ended(self):
        driver, pid, _ = self.drive('timeout', ORPHAN)
        self.zombie_of(driver, pid)
        os.kill(pid, 0)  # what the tests checked before #1186: it finds the zombie
        self.assertFalse(running(pid))
        wait_gone(self, pid)

    def test_a_child_killed_on_a_cancellation_and_not_reaped_has_ended(self):
        driver, pid, _ = self.drive('cancel', ORPHAN)
        self.zombie_of(driver, pid)
        wait_gone(self, pid)

    def test_a_group_killed_on_a_timeout_with_a_zombie_left_has_ended(self):
        driver, pgid, pid_file = self.drive('timeout', 'echo $$ > {pid}; sleep 30 & '
                                                       'echo $! > {pid}.child; exec sleep 30')
        self.zombie_of(driver, int(Path(f'{pid_file}.child').read_text()))
        os.killpg(pgid, 0)  # the group still has its zombie
        self.assertFalse(group_running(pgid))
        wait_group_gone(self, pgid)

    def test_a_child_still_running_after_a_cancellation_stays_an_error(self):
        # A child that left the group of the command survives its kill: it is no zombie.
        driver, pid, _ = self.drive('cancel', 'setsid sleep 60 >/dev/null 2>&1 & '
                                              'echo $! > {pid}; exec sleep 60')
        self.assertTrue(running(pid))
        with self.assertRaisesRegex(self.failureException, f'process {pid} outlived'):
            wait_gone(self, pid, seconds=1)
        # The failure kills it: it ends, and its parent, the driver, reaps it at its end.
        deadline = time.monotonic() + 10
        while running(pid):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)


class OwnChildTests(unittest.TestCase):
    """The same checks on a child of the test itself, whatever reaps the orphans."""

    def test_a_killed_child_not_reaped_yet_has_ended(self):
        child = subprocess.Popen(['sleep', '60'], start_new_session=True)
        self.addCleanup(child.wait)
        os.kill(child.pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while state(child.pid) not in ('Z', 'X', '') and time.monotonic() < deadline:
            time.sleep(0.05)
        os.killpg(child.pid, 0)  # unreaped: the kill of signal 0 still finds it
        self.assertFalse(running(child.pid))
        self.assertFalse(group_running(child.pid))
        wait_gone(self, child.pid)
        wait_group_gone(self, child.pid)

    def test_a_running_child_and_its_group_are_an_error(self):
        for check, name in ((wait_gone, 'outlived'), (wait_group_gone, 'still alive')):
            with self.subTest(check=check.__name__):
                child = subprocess.Popen(['sleep', '60'], start_new_session=True)
                self.addCleanup(child.wait)
                self.assertTrue(running(child.pid))
                self.assertTrue(group_running(child.pid))
                with self.assertRaisesRegex(self.failureException, name):
                    check(self, child.pid, seconds=0.5)
                # The failure killed it.
                self.assertEqual(child.wait(timeout=10), -signal.SIGKILL)


if __name__ == '__main__':
    unittest.main()
