"""The residue of the probe of agy in ``ops/host/check-host.sh`` (#1130).

The probe of agy's shell tool may leave the empty directory
``.gemini/antigravity-cli/persistent_terminals`` in the home of the agent user, not in
``AGENT_CLI_ALLOWED``, and the next start of devloop refuses. When it is absent before the probe,
check-host creates it itself, as the agent user, and after the probe removes only that same
directory, still empty: what was there before, what the probe leaves not empty, and what another
process creates or replaces meanwhile stay for the isolation check. check-host.sh runs here on a
temporary installation with fake CLIs, as in ``tests/test_ops_check_host_clis.py``, with
``CheckHostCase`` of ``tests/helpers/ops.py``.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
``tests/test_ops_inventory.py``): its tests are new.
"""
import os
import shlex
import shutil
import threading
import time
import unittest

from helpers.ops import FAKE_SUPERVISOR, ME, CheckHostCase

# The real mkdir, not the shim that records it as a change of the host.
MKDIR = shutil.which('mkdir', path=os.defpath)


class CheckHostAgyResidueTests(CheckHostCase):
    """check-host.sh and the empty directory its probe of agy may leave (#1130)."""

    def setUp(self):
        super().setUp()
        self.residue = self.agent / '.gemini/antigravity-cli/persistent_terminals'
        for cli in ('claude', 'codex'):
            (self.agent / '.local/bin' / cli).write_text('#!/bin/sh\necho "git version 2.47.0"\n')
        self.fake_host('classic sudo', users=('opsdry-devloop', FAKE_SUPERVISOR))
        self.params_file = self.params(DEVLOOP_USER='opsdry-devloop',
                                       SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=ME)
        # check-host's own mkdir creates the directory, and is recorded.
        self.shim('mkdir', f'echo "mkdir $*" >> "$OPS_TEST_CALLS"\nexec {MKDIR} "$@"')
        self.removed = (f'  ok: {self.residue}, creata da check-host per la prova di agy e vuota '
                        f'dopo, tolta come {ME} (#1130)')
        self.not_listed = (f'  ERRORE: {self.residue} non è nella lista AGENT_CLI_ALLOWED: '
                           f'devloop rifiuta i turni finché c\'è (rimuoverla come {ME} a loop '
                           'fermo, o aggiungerla con una PR)')
        self.left = (f'  ERRORE: dopo la prova di agy c\'è {self.residue}, non la directory vuota '
                     'che check-host aveva creato per la prova (non vuota, sostituita o di '
                     'origine incerta): devloop rifiuta i turni e l\'avvio finché c\'è '
                     f'(guardarla e rimuoverla come {ME} a loop fermo, ops/host/migrate.md, «Il '
                     'residuo della prova di agy (#1130)»)')

    def agy_does(self, script):
        answer = shlex.quote('{"status": "SUCCESS", "result": "git version 2.47.0"}')
        (self.agent / '.local/bin/agy').write_text(
            f'#!/bin/sh\n[ "$1" = --version ] && exit 0\n{script}\necho {answer}\n')

    def mkdirs(self):
        """The calls of mkdir among the changes of the host."""
        return [call for call in self.mutating_calls() if call.startswith('mkdir ')]

    def run_check(self, *args):
        done = self.run_script('host/check-host.sh', '--no-apps', '--params',
                               str(self.params_file), *args)
        return done, [line for line in done.stdout.splitlines()
                      if 'persistent_terminals' in line]

    def test_the_empty_directory_check_host_creates_for_the_probe_of_agy_is_removed(self):
        # #1130: the probe of agy's shell tool may leave the empty directory persistent_terminals
        # among agy's entries, not in the list, and the next start of devloop refuses. Absent
        # before the probe, check-host creates it as the agent user, the probe finds it, and
        # after the probe check-host removes it, still empty and the same directory. What was
        # there before, empty or not, and what the probe leaves with something inside, or not as
        # a directory, stays, for the isolation check.
        residue = shlex.quote(str(self.residue))
        seen = self.tmp / 'seen'
        # The probe creates it as agy does (mkdir -p): it is already there, check-host's.
        self.agy_does(f'[ -d {residue} ] && echo there > {shlex.quote(str(seen))}\n'
                      f'{MKDIR} -p {residue}')
        done, lines = self.run_check()
        self.assertEqual(seen.read_text(), 'there\n')
        self.assertFalse(self.residue.exists() or self.residue.is_symlink())
        self.assertEqual(lines, [self.removed], done.stdout)
        self.assertEqual(self.mkdirs(), [f'mkdir -- {self.residue}'])
        # The probe removes it itself: nothing left, nothing to say.
        self.agy_does(f'rmdir {residue}')
        done, lines = self.run_check()
        self.assertFalse(self.residue.exists())
        self.assertEqual(lines, [], done.stdout)
        # Empty, but there before the probe: of uncertain origin, it stays, and the isolation
        # check reports it.
        self.agy_does(f'{MKDIR} -p {residue}')
        self.residue.mkdir()
        self.calls.unlink()
        done, lines = self.run_check()
        self.assertTrue(self.residue.is_dir())
        self.assertEqual(lines, [self.not_listed], done.stdout)
        self.assertEqual(self.mkdirs(), [])
        # Not empty, there before: it stays, with what it holds.
        (self.residue / 'terminal').write_text('state\n')
        done, lines = self.run_check()
        self.assertEqual([p.name for p in self.residue.iterdir()], ['terminal'])
        self.assertEqual(lines, [self.not_listed], done.stdout)
        shutil.rmtree(self.residue)
        # The probe leaves it with something inside, or as a file: it stays, an error.
        for make in (f'echo state > {shlex.quote(str(self.residue / "terminal"))}',
                     f'rmdir {residue}\necho state > {residue}'):
            with self.subTest(make=make):
                self.agy_does(make)
                done, lines = self.run_check()
                self.assertTrue(self.residue.exists())
                self.assertEqual(lines, [self.left], done.stdout)
                shutil.rmtree(self.residue) if self.residue.is_dir() else self.residue.unlink()
        # --dry-run and --read-only start no CLI, and create or remove nothing.
        for args in (('--dry-run',), ('--read-only',)):
            with self.subTest(args=args):
                self.calls.unlink(missing_ok=True)
                done, lines = self.run_check(*args)
                self.assertFalse(self.residue.exists())
                self.assertNotIn(self.removed, done.stdout)
                self.assertEqual(self.mkdirs(), [])
        self.residue.mkdir()
        for args in (('--dry-run',), ('--read-only',)):
            with self.subTest(args=args, there=True):
                self.run_check(*args)
                self.assertTrue(self.residue.is_dir())

    def test_a_directory_another_process_creates_during_the_probe_stays(self):
        # #1130, R1-1 of the review: another process of the agent user (a turn of agy of another
        # project with the same AGENT_HOME) may create the directory while the probe runs. The
        # absence before the probe does not attribute it: check-host removes only the directory
        # it created itself, still the same. The other process here is a thread of the tests,
        # independent of the fake CLI, which runs while the probe waits.
        started, go = self.tmp / 'started', self.tmp / 'go'
        self.agy_does(f': > {shlex.quote(str(started))}\n'
                      f'i=0; while [ ! -e {shlex.quote(str(go))} ] && [ $i -lt 600 ]; do '
                      'sleep 0.05; i=$((i + 1)); done')

        def during_the_probe(action):
            outcome = []

            def other_process():
                deadline = time.monotonic() + 60
                while not started.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                try:
                    outcome.append(action())
                finally:
                    go.touch()
            thread = threading.Thread(target=other_process)
            thread.start()
            try:
                done, lines = self.run_check()
            finally:
                thread.join()
                started.unlink(missing_ok=True)
                go.unlink(missing_ok=True)
            return done, lines, outcome

        def create():
            try:
                self.residue.mkdir()
            except FileExistsError:
                return 'there'
            return 'created'

        def replace():
            # A directory of its own in place of check-host's: another one, whatever inode the
            # file system would reuse.
            other = self.residue.with_name('persistent_terminals.other')
            other.mkdir()
            self.residue.rmdir()
            other.rename(self.residue)
            return 'replaced'
        # The other process tries to create it: it is already there, check-host's, and it
        # creates nothing; check-host removes its own.
        done, lines, outcome = during_the_probe(create)
        self.assertEqual(outcome, ['there'])
        self.assertFalse(self.residue.exists())
        self.assertEqual(lines, [self.removed], done.stdout)
        # The other process removes check-host's and creates its own: not check-host's, it
        # stays, an error.
        done, lines, outcome = during_the_probe(replace)
        self.assertEqual(outcome, ['replaced'])
        self.assertTrue(self.residue.is_dir())
        self.assertEqual(lines, [self.left], done.stdout)
        self.residue.rmdir()
        # check-host cannot create it before the probe (another process was first, or the
        # directory of agy is missing), and the other process creates it during the probe: of
        # uncertain origin, it stays, an error.
        self.shim('mkdir', 'echo "mkdir $*" >> "$OPS_TEST_CALLS"\nexit 1')
        done, lines, outcome = during_the_probe(create)
        self.assertEqual(outcome, ['created'])
        self.assertTrue(self.residue.is_dir())
        self.assertEqual(lines, [self.left], done.stdout)


if __name__ == '__main__':
    unittest.main()
