"""The rewrite of the maintenance of the host under a wait that reads it (#1235).

On 31 December ``test_ops_wait.RoleWaitTests.test_a_wait_launched_during_the_maintenance_leaves
_at_once_then_waits`` failed once in the CI: the wait in maintenance said ``finita`` instead of
``scaduta``. At the step of the expiry the test rewrote the file of the maintenance with
``Path.write_text``, which truncates it and then writes it: ``ops_maintenance`` of ops/lib.sh,
read by ``ops/host/role-wait.sh`` in that instant, found the empty file, which is no maintenance,
and the wait said its end. ``put_maintenance`` of ops/host/devloop-command never leaves the file
empty: it writes a temporary beside it and renames it over the file. ``write_maintenance`` of
tests/helpers/ops.py writes it the same way.

These tests read the file with the real ``ops_maintenance``, with the shims of ``OpsTestCase``
and the fake ``stat`` of ``host_maintenance``: no root, no service, no host.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new.
"""
import os
import shlex
import subprocess
import time
import unittest

from helpers.ops import BASH, OPS, OpsTestCase, host_maintenance, write_maintenance

SECTIONS = 'Comando devloop (#588)'


@unittest.skipIf(BASH is None, 'bash is not installed')
class MaintenanceRewriteTests(OpsTestCase):
    def setUp(self):
        super().setUp()
        self.box = self.tmp / 'coordination'
        self.rest = self.box / 'rest'
        self.rest.mkdir(parents=True)
        self.now = int(time.time())
        self.maintenance = host_maintenance(self, self.rest, self.now - 600, self.now + 6600,
                                            SECTIONS)

    def env(self):
        return dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                    COORDINATION_DIR=str(self.box), LC_ALL='C.UTF-8')

    def ops_maintenance(self):
        return subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; ops_maintenance'],
            capture_output=True, text=True, env=self.env(), stdin=subprocess.DEVNULL, timeout=30)

    def test_an_empty_file_is_no_maintenance(self):
        # The cause: the instant of the truncation of Path.write_text is no maintenance, which a
        # wait that has seen one takes for its end.
        done = self.ops_maintenance()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'{self.now - 600} {self.now + 6600} {SECTIONS}\n'), done.stderr)
        self.maintenance.write_text('')
        done = self.ops_maintenance()
        self.assertEqual((done.returncode, done.stdout), (1, ''), done.stderr)

    def test_a_reader_never_misses_the_maintenance_while_it_is_rewritten(self):
        # The race of #1235, aimed: ops_maintenance read in a loop while the expiry is rewritten
        # back and forth, as the test of the wait does once. Each read finds a maintenance, and
        # the rename leaves no temporary behind.
        stop = self.tmp / 'stop'
        loop = (f'. {shlex.quote(str(OPS / "lib.sh"))}; reads=0 misses=0; '
                'while ! [ -e "$1" ]; do reads=$((reads + 1)); '
                'ops_maintenance >/dev/null || misses=$((misses + 1)); done; '
                'echo "$reads $misses"')
        reader = subprocess.Popen([BASH, '-c', loop, '_', str(stop)], stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True, env=self.env(),
                                  stdin=subprocess.DEVNULL)
        self.addCleanup(lambda: reader.poll() is None and reader.kill())
        rewrites = 0
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            expiry = self.now - 1 if rewrites % 2 else self.now + 6600
            write_maintenance(self.maintenance, self.now - 600, expiry, SECTIONS)
            rewrites += 1
        stop.touch()
        out, err = reader.communicate(timeout=30)
        self.assertEqual(reader.returncode, 0, err)
        reads, misses = map(int, out.split())
        self.assertGreater(reads, 50, 'the reader did not run alongside the rewrites')
        self.assertGreater(rewrites, 50)
        self.assertEqual(misses, 0, f'{misses} of {reads} reads found no maintenance')
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()), ['maintenance'])
        self.assertEqual(self.maintenance.stat().st_mode & 0o777, 0o644)


if __name__ == '__main__':
    unittest.main()
