"""The residue of the probe of agy in ``ops/host/check-host.sh`` (#1130).

The probe of agy's shell tool may leave the empty directory
``.gemini/antigravity-cli/persistent_terminals`` in the home of the agent user, not in
``AGENT_CLI_ALLOWED``, and the next start of devloop refuses. When it is absent before the probe,
check-host creates it itself, as the agent user, on a name of its own, records its identity there
and only then puts it in place with ``mv -n``; after the probe it removes only that same
directory, still empty, which it first moves aside with an atomic rename and checks there: what
was there before, what the probe leaves not empty, and what another process creates or replaces
meanwhile, even between check-host's creation and its record of the identity or between its last
check and its rmdir, stay for the isolation check. check-host.sh runs here on a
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

    def pause(self):
        """Shell lines that stop until the other process of the tests has acted: the n-th pause
        of a run creates pause.started.n and waits for pause.go.n."""
        count, mark = shlex.quote(str(self.tmp / 'pauses')), shlex.quote(str(self.tmp / 'pause'))
        return (f'n=$(cat {count} 2>/dev/null || echo 0); echo $((n + 1)) > {count}\n'
                f': > {mark}.started.$n\n'
                f'i=0; while [ ! -e {mark}.go.$n ] && [ $i -lt 600 ]; do '
                'sleep 0.05; i=$((i + 1)); done\n')

    def pause_before(self, name, pattern):
        """A shim of ``name`` that pauses before the real command when its arguments match the
        shell pattern ``pattern``."""
        real = shutil.which(name, path=os.defpath)
        self.shim(name, f'case "$*" in\n{pattern})\n{self.pause()};;\nesac\nexec {real} "$@"')

    def while_check_host_pauses(self, *actions):
        """check-host.sh, while another process of the agent user (a turn of agy of another
        project with the same AGENT_HOME) performs ``actions[n]`` at the n-th pause: a thread of
        the tests, independent of the fake CLI and of the shims."""
        outcome = []

        def other_process():
            for n, action in enumerate(actions):
                started, go = self.tmp / f'pause.started.{n}', self.tmp / f'pause.go.{n}'
                deadline = time.monotonic() + 60
                while not started.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                try:
                    if started.exists():
                        outcome.append(action())
                finally:
                    go.touch()
        thread = threading.Thread(target=other_process)
        thread.start()
        try:
            done, lines = self.run_check()
        finally:
            thread.join()
            for path in self.tmp.glob('pause*'):
                path.unlink()
        return done, lines, outcome

    def asides(self):
        """The names check-host moves its directory to before removing it."""
        return sorted(self.residue.parent.glob('persistent_terminals.check-host.*'))

    def leftovers(self):
        """The names check-host creates its directory on or moves it to, and the changes of the
        host on it the shims of the tests record (a mkdir, for one): none is left after a
        check."""
        return self.asides() + [call for call in self.mutating_calls()
                                if 'persistent_terminals' in call]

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
        self.assertEqual(self.leftovers(), [])
        # The probe removes it itself: nothing left, nothing to say.
        self.agy_does(f'rmdir {residue}')
        done, lines = self.run_check()
        self.assertFalse(self.residue.exists())
        self.assertEqual(lines, [], done.stdout)
        # Empty, but there before the probe: of uncertain origin, it stays, and the isolation
        # check reports it.
        self.agy_does(f'{MKDIR} -p {residue}')
        self.residue.mkdir()
        done, lines = self.run_check()
        self.assertTrue(self.residue.is_dir())
        self.assertEqual(lines, [self.not_listed], done.stdout)
        self.assertEqual(self.leftovers(), [])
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
                done, lines = self.run_check(*args)
                self.assertFalse(self.residue.exists())
                self.assertNotIn(self.removed, done.stdout)
                self.assertEqual(self.leftovers(), [])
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
        self.agy_does(self.pause())
        during_the_probe = self.while_check_host_pauses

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
        mktemp = shutil.which('mktemp', path=os.defpath)
        self.shim('mktemp', 'case "$*" in\n*persistent_terminals.check-host.*) exit 1;;\nesac\n'
                            f'exec {mktemp} "$@"')
        done, lines, outcome = during_the_probe(create)
        self.assertEqual(outcome, ['created'])
        self.assertTrue(self.residue.is_dir())
        self.assertEqual(lines, [self.left], done.stdout)
        self.assertEqual(self.leftovers(), [])

    def test_check_host_removes_only_what_it_moved_aside_and_checked(self):
        # #1130, R2-1 of the review: between a check on the path and rmdir of the path another
        # process may replace the directory, and rmdir would remove the replacement. check-host
        # first moves the directory, with an atomic rename, onto an empty directory of its own
        # (mktemp -d, a name no other process knows), checks what it moved, and removes only that
        # name; what is not its own it puts back with mv -n, which replaces nothing. The other
        # process is a thread of the tests, independent of the fake CLI, which acts while a shim
        # of mv or rmdir pauses before the real command.
        self.agy_does(f'{MKDIR} -p {shlex.quote(str(self.residue))}')

        def replace():
            # A directory of its own in place of whatever is there: another inode.
            other = self.residue.with_name('persistent_terminals.other')
            other.mkdir()
            if self.residue.is_dir():
                self.residue.rmdir()
            other.rename(self.residue)
            return self.residue.stat().st_ino
        # Replaced after check-host's last check, just before its rmdir: rmdir removes the name
        # check-host moved its own directory to, and only that; the other one stays at the path,
        # an error.
        self.pause_before('rmdir', '*persistent_terminals*')
        done, lines, outcome = self.while_check_host_pauses(replace)
        self.assertEqual(len(outcome), 1)
        self.assertEqual(self.residue.stat().st_ino, outcome[0])
        self.assertEqual(lines, [self.removed, self.left], done.stdout)
        self.assertEqual(self.asides(), [])
        self.residue.rmdir()
        (self.bin / 'rmdir').unlink()
        # Replaced after check-host's last check on the path, before it moves it aside: what it
        # moved is not its own, and it goes back, an error.
        self.pause_before('mv', '"-T "*')
        done, lines, outcome = self.while_check_host_pauses(replace)
        self.assertEqual(len(outcome), 1)
        self.assertEqual(self.residue.stat().st_ino, outcome[0])
        self.assertEqual(lines, [self.left], done.stdout)
        self.assertEqual(self.asides(), [])
        self.residue.rmdir()
        (self.bin / 'mv').unlink()
        # Replaced before the move, and created again before check-host can put back what it
        # moved: mv -n does not replace the new one, and what check-host moved stays aside, an
        # error that names both. The first mv is the one that puts check-host's directory in
        # place before the probe: nothing happens there.
        self.pause_before('mv', '*')
        done, lines, outcome = self.while_check_host_pauses(lambda: None, replace, replace)
        self.assertEqual(len(outcome), 3)
        self.assertEqual(self.residue.stat().st_ino, outcome[2])
        [aside] = self.asides()
        self.assertEqual(aside.stat().st_ino, outcome[1])
        self.assertEqual(lines, [
            f'  ERRORE: dopo la prova di agy c\'era {self.residue}, non la directory vuota che '
            'check-host aveva creato per la prova, e un altro processo ne ha creata un\'altra '
            f'prima che check-host potesse rimetterla al suo posto: è in {aside} (guardarle e '
            f'rimuoverle come {ME} a loop fermo, ops/host/migrate.md, «Il residuo della prova di '
            'agy (#1130)»)'], done.stdout)

    def test_check_host_records_the_identity_before_the_directory_is_in_place(self):
        # #1130, R3-1 of the review: between check-host's creation of the directory and its
        # record of the identity another process may replace it, and check-host would record and
        # remove the replacement. check-host creates it on a name of its own (mktemp -d), records
        # its identity there, puts it in place with mv -n, which replaces nothing, and records
        # the identity only if the path is still its directory after the rename. The other
        # process is a thread of the tests, independent of the fake CLI, which acts while a shim
        # of stat pauses before check-host reads an identity: the first read is of the name of
        # its own, the second of the path, after the rename.
        self.agy_does(f'{MKDIR} -p {shlex.quote(str(self.residue))}')
        self.pause_before('stat', '"-c %d:%i:%w -- "*')

        def create():
            # A directory of its own at the path, still free: mv -n does not replace it.
            self.residue.mkdir()
            return self.residue.stat().st_ino

        def replace():
            # A directory of its own in place of check-host's, just put there: another inode.
            other = self.residue.with_name('persistent_terminals.other')
            other.mkdir()
            self.residue.rmdir()
            other.rename(self.residue)
            return self.residue.stat().st_ino
        # Created at the path after check-host's creation, before its record of the identity:
        # check-host's directory does not go in place, and is removed from the name of its own;
        # the other one, of uncertain origin, stays, an error.
        done, lines, outcome = self.while_check_host_pauses(create)
        self.assertEqual(len(outcome), 1)
        self.assertEqual(self.residue.stat().st_ino, outcome[0])
        self.assertEqual(lines, [self.left], done.stdout)
        self.assertEqual(self.leftovers(), [])
        self.residue.rmdir()
        # Replaced just after the rename, before check-host reads the identity at the path: the
        # identity there is not the one recorded, and the replacement stays, an error.
        done, lines, outcome = self.while_check_host_pauses(lambda: None, replace)
        self.assertEqual(len(outcome), 2)
        self.assertEqual(self.residue.stat().st_ino, outcome[1])
        self.assertEqual(lines, [self.left], done.stdout)
        self.assertEqual(self.leftovers(), [])


if __name__ == '__main__':
    unittest.main()
