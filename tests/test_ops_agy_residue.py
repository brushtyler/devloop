"""The residue of the probe of agy in ``ops/host/check-host.sh`` (#1130).

The probe of agy's shell tool may leave the empty directory
``.gemini/antigravity-cli/persistent_terminals`` in the home of the agent user, not in
``AGENT_CLI_ALLOWED``, and the next start of devloop refuses. check-host removes it only when the
probe created it; what was there before, or what the probe leaves not empty, stays for the
isolation check. check-host.sh runs here on a temporary installation with fake CLIs, as in
``tests/test_ops_check_host_clis.py``, with ``CheckHostCase`` of ``tests/helpers/ops.py``.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
``tests/test_ops_inventory.py``): its tests are new.
"""
import os
import shlex
import shutil
import unittest

from helpers.ops import FAKE_SUPERVISOR, ME, CheckHostCase


class CheckHostAgyResidueTests(CheckHostCase):
    """check-host.sh and the empty directory its probe of agy may leave (#1130)."""

    def test_the_empty_directory_the_probe_of_agy_leaves_is_removed(self):
        # #1130: the probe of agy's shell tool may leave the empty directory persistent_terminals
        # among agy's entries, not in the list, and the next start of devloop refuses. check-host
        # removes it only when the probe created it: absent before, an empty directory of the
        # agent user after. What was there before, empty or not, and what the probe leaves with
        # something inside, or not as a directory, stays, for the isolation check.
        residue = self.agent / '.gemini/antigravity-cli/persistent_terminals'
        for cli in ('claude', 'codex'):
            (self.agent / '.local/bin' / cli).write_text('#!/bin/sh\necho "git version 2.47.0"\n')
        agy = self.agent / '.local/bin/agy'
        answer = shlex.quote('{"status": "SUCCESS", "result": "git version 2.47.0"}')

        def agy_leaves(make):
            agy.write_text(f'#!/bin/sh\n[ "$1" = --version ] && exit 0\n{make}\necho {answer}\n')
        self.fake_host('classic sudo', users=('opsdry-devloop', FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER='opsdry-devloop', SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=ME)

        def run():
            done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
            return done, [line for line in done.stdout.splitlines()
                          if 'persistent_terminals' in line]
        removed = (f'  ok: {residue}, vuota e assente prima della prova di agy, tolta come {ME} '
                   '(#1130)')
        not_listed = (f'  ERRORE: {residue} non è nella lista AGENT_CLI_ALLOWED: devloop rifiuta '
                      f'i turni finché c\'è (rimuoverla come {ME} a loop fermo, o aggiungerla '
                      'con una PR)')
        left = (f'  ERRORE: la prova di agy ha lasciato {residue}, non una directory vuota di '
                f'{ME}: devloop rifiuta i turni e l\'avvio finché c\'è (guardarla e rimuoverla '
                f'come {ME} a loop fermo, ops/host/migrate.md, «Il residuo della prova di agy '
                '(#1130)»)')
        # The real mkdir, not the shim that records it as a change of the host.
        mkdir = f'{shutil.which("mkdir", path=os.defpath)} -p {shlex.quote(str(residue))}'
        # The probe creates it, empty: removed.
        agy_leaves(mkdir)
        done, lines = run()
        self.assertFalse(residue.exists() or residue.is_symlink())
        self.assertEqual(lines, [removed], done.stdout)
        # Empty, but there before the probe: of uncertain origin, it stays, and the isolation
        # check reports it.
        residue.mkdir()
        done, lines = run()
        self.assertTrue(residue.is_dir())
        self.assertEqual(lines, [not_listed], done.stdout)
        # Not empty, there before: it stays, with what it holds.
        (residue / 'terminal').write_text('state\n')
        done, lines = run()
        self.assertEqual([p.name for p in residue.iterdir()], ['terminal'])
        self.assertEqual(lines, [not_listed], done.stdout)
        shutil.rmtree(residue)
        # The probe leaves it with something inside, or as a file: it stays, an error.
        for make in (f'{mkdir}\necho state > {shlex.quote(str(residue / "terminal"))}',
                     f'echo state > {shlex.quote(str(residue))}'):
            with self.subTest(make=make):
                agy_leaves(make)
                done, lines = run()
                self.assertTrue(residue.exists())
                self.assertEqual(lines, [left], done.stdout)
                shutil.rmtree(residue) if residue.is_dir() else residue.unlink()
        # --dry-run and --read-only start no CLI and remove nothing.
        residue.mkdir()
        for args in (('--dry-run',), ('--read-only',)):
            with self.subTest(args=args):
                done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params),
                                       *args)
                self.assertTrue(residue.is_dir())
                self.assertNotIn(removed, done.stdout)


if __name__ == '__main__':
    unittest.main()
