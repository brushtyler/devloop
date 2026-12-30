"""ops/host/check-host.sh (#1025, split from tests/test_ops.py, #977): the keys left in a default
key_dir, the mailbox and its group, sudo and its environment, the keys of the apps, their
key_dirs and the ACLs, the service and its units, the paths and the rest_dir of the overlay, the
repository locks, the projects of a host and the separate source.

check-host.sh runs here on a temporary installation: a ``PATH`` of shims records any command that
would change the host (``sudo``, ``systemctl``, …), and the tests check what ran. The shared
constants, functions, ``OpsTestCase`` and ``CheckHostCase`` are in ``tests/helpers/ops.py``; the
units of the turns, the sessions, the repository, the role apps and git are in
``tests/test_ops_check_host.py``, the CLIs and the agent user in
``tests/test_ops_check_host_clis.py``, the check in read only and the services of the roles in
``tests/test_ops_check_host_roles.py``.
"""
import os
import shlex
import shutil
import unittest

from helpers.ops import (DEVLOOP_KEYS, FAKE_AGENT, FAKE_SUPERVISOR, GROUP, ME, PREFIX, READS,
                         SUDO_FLAVORS, SUPERVISOR_KEYS, CheckHostCase, host_maintenance,
                         operator_pause, render)


class CheckHostKeysTests(CheckHostCase):
    """check-host.sh on a temporary installation: key permissions, ACLs and the service. The
    fakes and the helpers the classes of check-host.sh share are those of ``CheckHostCase``; the
    units, the repository and git are in ``CheckHostInstallationTests`` of
    ``tests/test_ops_check_host.py``, the CLIs and the agent user in ``CheckHostClisTests`` of
    ``tests/test_ops_check_host_clis.py``, the check in read only and the services of the roles in
    ``CheckHostRolesTests`` of ``tests/test_ops_check_host_roles.py``."""

    def left_keys(self, params):
        """The lines of check-host.sh on the keys left in a default key_dir (#582)."""
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        return [line for line in done.stdout.splitlines() if 'key_dir di default' in line]

    def test_a_key_left_in_the_default_key_dir_is_an_error(self):
        # #582: after the move of a key_dir (ops/host/migrate.md, "Spostare una key_dir"), a
        # key of an app of the project still in the default key_dir of its role is an error. The
        # lines name the parameter, never the new key_dir.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        users = dict(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT)
        # The parameters on the default key_dirs: nothing to say.
        self.assertEqual(self.left_keys(self.params(**users)), [])
        roles = ((self.devloop, 'DEVLOOP_KEY_DIR'), (self.supervisor, 'SUPERVISOR_KEY_DIR'))
        moved = {}
        for home, param in roles:
            moved[param] = home / '.k0123456789abcdef'
            (home / '.ghapps').rename(moved[param])
            (home / '.ghapps').mkdir(mode=0o700)
        params = self.params(**users, **{p: str(d) for p, d in moved.items()})
        lines = self.left_keys(params)
        self.assertEqual(lines, [f"  ok: {home}/.ghapps, key_dir di default, non ha chiavi del "
                                 f"progetto: {param} indica un'altra key_dir"
                                 for home, param in roles])
        # A key copied back, or left behind: an error, with how many; a key of an app of
        # another project is not counted.
        for home, param in roles:
            for key in moved[param].iterdir():
                shutil.copy2(key, home / '.ghapps' / key.name)
            (home / '.ghapps' / 'x-other-dispatcher.2026-11-18.private-key.pem').write_text('k')
        lines = self.left_keys(params)
        self.assertEqual(lines, [
            f'  ERRORE: {home}/.ghapps, key_dir di default, ha ancora '
            f'{len(list(moved[param].iterdir()))} chiavi di app del progetto, ma {param} indica '
            f'un\'altra key_dir: spostarle, non copiarle (ops/host/migrate.md, "Spostare una '
            f'key_dir")' for home, param in roles])
        for line in lines:
            self.assertNotIn('.k0123456789abcdef', line)
        # The old key_dirs removed, as the section does: nothing to say.
        for home, _ in roles:
            shutil.rmtree(home / '.ghapps')
        self.assertEqual(self.left_keys(params), [])
        self.assertEqual(self.mutating_calls(), [])

    def test_a_key_left_of_an_app_not_in_apps_is_an_error(self):
        # #582: APPS lists only the apps to create (with a shared set, only those missing,
        # ops/README.md): the apps of the project are also those of the keys of the roles and of
        # the tables [apps.<role>] of the overlay.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text() + '\n[apps.extra]\napp_id = 9\nslug = "x-extra"\n')
        moved = self.devloop / '.k0123456789abcdef'
        (self.devloop / '.ghapps').rename(moved)
        (self.devloop / '.ghapps').mkdir(mode=0o700)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root',
                             APPS='merger', DEVLOOP_KEY_DIR=str(moved))
        ok = (f"  ok: {self.devloop}/.ghapps, key_dir di default, non ha chiavi del progetto: "
              "DEVLOOP_KEY_DIR indica un'altra key_dir")
        error = (f'  ERRORE: {self.devloop}/.ghapps, key_dir di default, ha ancora 1 chiavi di '
                 "app del progetto, ma DEVLOOP_KEY_DIR indica un'altra key_dir: spostarle, non "
                 'copiarle (ops/host/migrate.md, "Spostare una key_dir")')
        self.assertIn(ok, self.left_keys(params))
        for role in ('dispatcher', 'extra'):
            with self.subTest(role=role):
                self.key(self.devloop, role)
                self.assertIn(error, self.left_keys(params))
                (self.devloop / '.ghapps' / f'{PREFIX}{role}.2026-11-18.private-key.pem').unlink()
                self.assertIn(ok, self.left_keys(params))

    def test_with_project_the_default_key_dirs_of_the_shared_roles(self):
        # #582: with PROJECT the default key_dir of the supervisor is ~/.ghapps-<project>, and
        # also ~/.ghapps, unless an installation without PROJECT on the host (a unit
        # devloop*.service other than this project's) may hold its keys there.
        unit = self.tmp / 'systemd/devloop.service'
        unit.write_text('[Service]\nUser=opsdry-other\n')
        project = self.supervisor / '.ghapps-opstest'
        project.mkdir(mode=0o700)
        self.key(self.supervisor, 'supervisor').rename(
            project / f'{PREFIX}supervisor.2026-11-18.private-key.pem')
        new = self.supervisor / '.k0123456789abcdef'
        new.mkdir(mode=0o700)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root',
                             PROJECT='opstest', SUPERVISOR_KEY_DIR=str(new))
        error = ('  ERRORE: {dir}, key_dir di default, ha ancora {n} chiavi di app del progetto, '
                 "ma SUPERVISOR_KEY_DIR indica un'altra key_dir: spostarle, non copiarle "
                 '(ops/host/migrate.md, "Spostare una key_dir")')
        self.assertEqual(self.left_keys(params), [error.format(dir=project, n=1)])
        unit.unlink()
        self.assertEqual(self.left_keys(params), [
            error.format(dir=self.supervisor / '.ghapps', n=1),
            error.format(dir=project, n=1)])

    def test_without_the_mailbox_or_the_supervisors_acl_the_check_fails(self):
        # #543: the supervisor lost the reading of the overlay when it was replaced, and nothing
        # saw it; the mailbox between the roles lived only on the host. With both, no error.
        overlay, project = self.state / 'config.local.toml', self.state / 'project.toml'
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        out = done.stdout
        for path in (overlay, project):
            self.assertIn(f'  ok: ACL user:{ME}:r-- su {path}\n', out)
            self.assertIn(f'  [dry-run] sudo -u {ME} -H -- {READS}{path}\n', out)
            # The agent user reads neither (#415).
            self.assertIn(f'[dry-run] sudo -u root -H -- /usr/bin/bash -c ' + r"\!\ \[\ -r\ "
                          + r'\"\$1\"\ \]' + f' _ {path}\n', out)
        self.assertIn(f'  ok: il gruppo {GROUP} esiste\n', out)
        self.assertIn(f'  ok: {ME} è nel gruppo {GROUP}\n', out)
        for path in self.box_dirs():
            mode = '3770' if path in (self.box, self.box / 'rest') else '2770'
            self.assertIn(f'  ok: {path}: {mode}, gruppo {GROUP}\n', out)
        # Without the supervisor's ACL (an overlay replaced with install), an error per file.
        self.acl(f'user:{ME}:--x', reads='')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f"  ERRORE: manca l'ACL u:{ME}:r-- su {path} "
                                  '(setup-supervisor.sh)' for path in (overlay, project)])
        self.acl(f'user:{ME}:--x', reads=f'user:{ME}:rw-')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: ACL user:{ME}:rw- su {path}: deve essere r--, '
                                  'senza scrittura' for path in (overlay, project)])
        self.acl(f'user:{ME}:--x')
        project.unlink()
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {project} non esiste o è un link'])
        project.write_text('')
        # Without the mailbox, an error per directory; a file in place of a destination too.
        shutil.rmtree(self.box)
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {path} non esiste o non è una directory '
                                  '(setup-supervisor.sh)' for path in self.box_dirs()])
        for path in (self.box, self.box / 'to-operator'):
            path.mkdir()
            path.chmod(0o2770)
        (self.box / 'to-supervisor').write_text('a message of before\n')
        (self.box / 'to-operator').chmod(0o770)
        done, errors = self.check()
        self.assertIn(f'  ERRORE: {self.box}/to-operator è 770 {GROUP}, deve essere 2770 del '
                      f'gruppo {GROUP}', errors)
        self.assertIn(f'  ERRORE: {self.box}/to-supervisor non esiste o non è una directory '
                      '(setup-supervisor.sh)', errors)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_group_of_the_mailbox_holds_the_two_roles_only(self):
        # #543: the supervisor in the group, devloop and the agent user out of it (the retired
        # coordinator is no role of the project any more, #966).
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        # The fake id puts each user in a group of its own: the agent user's is the mailbox's.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATION_GROUP=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn(f'  ok: il gruppo {FAKE_AGENT} esiste\n', out)
        for user in (FAKE_SUPERVISOR,):
            self.assertIn(f'  ERRORE: {user} non è nel gruppo {FAKE_AGENT} (setup-supervisor.sh)\n',
                          out)
        self.assertIn(f'  ERRORE: {FAKE_AGENT} è nel gruppo {FAKE_AGENT}: deve restarne fuori\n',
                      out)
        self.assertNotIn(f'{ME} è nel gruppo {FAKE_AGENT}', out)
        self.assertNotIn('non è un ruolo di questo progetto', out)
        # #629: a member of the group that is no role of this project, for example the
        # supervisor of another project, is an error; the project's roles are not.
        # A user whose primary group is the mailbox's is no member in getent group, and is one
        # all the same (R1-1).
        self.shim('getent', f'''if [ "$1" = passwd ] && [ $# -eq 1 ]; then
    echo "{FAKE_SUPERVISOR}:x:1001:1001::/h/s:/bin/sh"
    echo "coordinator-gadget:x:1003:34567::/h/c:/bin/sh"
    echo "unrelated:x:1004:1004::/h/u:/bin/sh"
    exit 0
fi
[ "$1" = group ] && [ $# -eq 2 ] || exit 2
case "$2" in
    {FAKE_AGENT}) echo "$2:x:34567:{FAKE_SUPERVISOR},supervisor-gadget" ;;
    opsdry-nogroup) exit 2 ;;
    *) echo "$2:x:1000:" ;;
esac''')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        errors = [line for line in done.stdout.splitlines()
                  if 'non è un ruolo di questo progetto' in line]
        self.assertEqual(errors, [
            f'  ERRORE: {user} è nel gruppo {FAKE_AGENT}, ma non è un ruolo di questo '
            'progetto: la casella è solo del supervisore del progetto '
            f'(gpasswd -d {user} {FAKE_AGENT}, o un altro gruppo primario; ops/host/migrate.md, '
            '"Utenti dei ruoli per progetto")'
            for user in ('supervisor-gadget', 'coordinator-gadget')])
        # Without --verbose the names of the foreign users stay out of the output (R1-2): they
        # are no parameters of the project, and the filter would not replace them (#583).
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        for name in ('supervisor-gadget', 'coordinator-gadget'):
            self.assertNotIn(name, done.stdout + done.stderr)
        errors = [line for line in done.stdout.splitlines()
                  if 'non è un ruolo di questo progetto' in line]
        self.assertEqual(len(errors), 2, done.stdout)
        for line in errors:
            self.assertTrue(line.startswith('  ERRORE: un utente che non è un ruolo di questo '
                                            'progetto è nel gruppo '), line)
            self.assertIn('(il nome e il comando con --verbose; ops/host/migrate.md, "Utenti '
                          'dei ruoli per progetto")', line)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, COORDINATION_GROUP='opsdry-nogroup')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn('  ERRORE: il gruppo opsdry-nogroup non esiste (setup-supervisor.sh)\n',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def real_sudo(self, sudo, env_stderr='', env_status=0):
        """A ``sudo`` whose ``--version`` is that of ``SUDO_FLAVORS``, and whose ``sudo -n -E``
        runs the command as the current user: sudo-rs with a minimal environment, the classic
        sudo with the caller's (#496). With ``env_status`` it fails, printing ``env_stderr``.
        Any other call is recorded, as the shims of ``MUTATING``."""
        start = ('exec env -i PATH=/usr/bin:/bin "$@"' if sudo == 'sudo-rs' else 'exec "$@"')
        if env_status:
            start = f'exit {env_status}'
        warning = f'printf "%s\\n" {shlex.quote(env_stderr)} >&2' if env_stderr else ':'
        self.shim('sudo', f'''if [ "$1" = --version ]; then
    echo {shlex.quote(SUDO_FLAVORS[sudo])}; exit 0
fi
if [ "$1" = -n ] && [ "$2" = -E ] && [ "$3" = -u ] && [ "$5" = -- ]; then
    shift 5
    {warning}
    {start}
fi
echo "sudo $*" >> "$OPS_TEST_CALLS"''')

    def check_for_real(self):
        """check-host.sh without --dry-run: the checks through sudo reach the shim of sudo."""
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root')
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        return done, [line for line in done.stdout.splitlines() if 'ERRORE' in line]

    def test_sudo_rs_is_an_error_with_the_fix(self):
        # #496: sudo-rs ignores -E, and the agents ran without the environment devloop prepares.
        self.real_sudo('sudo-rs', env_stderr="sudo: preserving the entire environment is not "
                                             "supported, '-E' is ignored")
        done, errors = self.check_for_real()
        self.assertEqual(done.returncode, 1)
        fix = 'update-alternatives --set sudo /usr/bin/sudo.ws'
        self.assertIn(f"  ERRORE: sudo è {SUDO_FLAVORS['sudo-rs']}: ignora -E e gli agent "
                      f"girerebbero senza l'ambiente che devloop prepara; serve sudo 1.9: {fix}",
                      errors)
        env_errors = [line for line in errors if "l'ambiente non arriva" in line]
        self.assertEqual(len(env_errors), 1, errors)
        self.assertIn(f'root con sudo -E (uscita 0): sudo-rs ignora -E: {fix}', env_errors[0])
        self.assertIn("'-E' is ignored", env_errors[0])

    def test_the_classic_sudo_passes_the_environment(self):
        self.real_sudo('classic sudo')
        done, errors = self.check_for_real()
        self.assertIn(f"  ok: sudo: {SUDO_FLAVORS['classic sudo']}", done.stdout)
        self.assertIn("  ok: l'ambiente arriva a root con sudo -E", done.stdout)
        # The errors of the check of sudo by their text, not by the word sudo, which a path of
        # the test may contain (#1220).
        self.assertEqual([line for line in errors
                          if 'ERRORE: sudo è' in line or "l'ambiente non arriva" in line],
                         [], done.stdout)

    def test_a_rule_without_setenv_is_an_error(self):
        self.real_sudo('classic sudo', env_status=1,
                       env_stderr='sudo: sorry, you are not allowed to preserve the environment')
        done, errors = self.check_for_real()
        self.assertEqual(done.returncode, 1)
        env_errors = [line for line in errors if "l'ambiente non arriva" in line]
        self.assertEqual(len(env_errors), 1, errors)
        self.assertIn('(uscita 1): manca il tag SETENV nel sudoers', env_errors[0])

    def test_the_dry_run_prints_the_check_of_the_environment(self):
        done, errors = self.check()
        self.assertIn('  [dry-run] sudo --version\n', done.stdout)
        self.assertRegex(done.stdout, r'\[dry-run\] env DEVLOOP_ENV_PROBE=devloop-env-probe-\S+ '
                                      r'sudo -n -E -u root -- /usr/bin/bash -c ')
        self.assertEqual(self.mutating_calls(), [])

    def test_an_overlay_without_the_agent_user_is_an_error(self):
        (self.state / 'config.local.toml').write_text(f'repo_lock_dir = "{self.locks}"\n'
                                                      '[merge]\nmode = "off"\n'
                                                      f'[run]\nrest_dir = "{self.box}/rest"\n')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.state}/config.local.toml non imposta '
                                  f'[agent_user] name = "root": gli agent girerebbero come {ME}'])

    def test_a_missing_agent_cli_is_an_error(self):
        (self.agent / '.local/bin/codex').unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.agent}/.local/bin/codex non trovato '
                                  '(setup-agent-user.sh)'])

    def test_a_key_readable_by_others_is_an_error(self):
        key = self.key(self.devloop, 'merger', 0o644)
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {key} è 644 {ME}, deve essere 600 {ME}'])

    def test_a_missing_key_is_an_error(self):
        next((self.devloop / '.ghapps').glob(f'{PREFIX}dispatcher.*')).unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: manca la chiave di {PREFIX}dispatcher in '
                                  f'{self.devloop}/.ghapps'])

    def test_the_implementer_key_is_required_only_when_the_overlay_declares_its_app(self):
        # #569: the default DEVLOOP_KEYS knows implementer: its key is no longer an app not
        # listed, and it is required only with [apps.implementer] in the project's overlay.
        overlay = self.state / 'config.local.toml'
        base = overlay.read_text()
        missing = f'  ERRORE: manca la chiave di {PREFIX}implementer in {self.devloop}/.ghapps'
        absent = (f"ok: nessuna chiave di {PREFIX}implementer: l'overlay non dichiara "
                  '[apps.implementer]')
        present = f'ok: chiave di {PREFIX}implementer presente'
        # Without the app and without its key: no error, no warning.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(absent, done.stdout)
        self.assertNotIn("chiave di un'app non elencata", done.stdout)
        # Without the app, with its key: recognised, no warning (the evidence of #569).
        key = self.key(self.devloop, 'implementer')
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(present, done.stdout)
        self.assertIn(f'{key}: 600, {ME}', done.stdout)
        self.assertNotIn("chiave di un'app non elencata", done.stdout)
        # With the app, its key is required.
        overlay.write_text(base + '[apps.implementer]\napp_id = 7\n'
                           'slug = "brushtyler-devloop-implementer"\n')
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(present, done.stdout)
        key.unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [missing])
        self.assertNotIn(absent, done.stdout)

    def test_an_explicit_devloop_keys_is_authoritative(self):
        # #569: a DEVLOOP_KEYS written in params.env decides which keys are required, whatever
        # the overlay declares.
        overlay = self.state / 'config.local.toml'
        missing = f'  ERRORE: manca la chiave di {PREFIX}implementer in {self.devloop}/.ghapps'
        listed = ' '.join(DEVLOOP_KEYS)
        # Listed: required even without [apps.implementer].
        done, errors = self.check(DEVLOOP_KEYS=shlex.quote(f'{listed} implementer'))
        self.assertEqual(errors, [missing])
        # Not listed: its key is an app not listed, even with [apps.implementer].
        overlay.write_text(overlay.read_text() + '[apps.implementer]\napp_id = 7\n')
        key = self.key(self.devloop, 'implementer')
        done, errors = self.check(DEVLOOP_KEYS=shlex.quote(listed))
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f"  ATTENZIONE: {key}: chiave di un'app non elencata ({listed})\n",
                      done.stdout)
        self.assertNotIn(f'{PREFIX}implementer presente', done.stdout)

    def test_a_key_dir_not_700_is_an_error(self):
        (self.devloop / '.ghapps').chmod(0o750)
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.devloop}/.ghapps è 750 {ME}, deve essere 700 {ME}'])

    def test_the_keys_of_a_shared_set_with_its_own_prefix_are_accepted(self):
        # #570 (ADR 0006, clarification of D3): a set shared between repositories of the same
        # owner keeps its APP_PREFIX, unrelated to the slug of the project's repository
        # (brushtyler/devloop here). check-host.sh checks the keys of APP_PREFIX, whatever it is.
        shared = 'brushtyler-apps-'
        for home in (self.devloop, self.supervisor):
            for key in (home / '.ghapps').glob(f'{PREFIX}*.pem'):
                key.rename(key.with_name(shared + key.name[len(PREFIX):]))
        done, errors = self.check(APP_PREFIX=shared)
        self.assertEqual(errors, [])
        for role in DEVLOOP_KEYS + SUPERVISOR_KEYS:
            self.assertIn(f'ok: chiave di {shared}{role} presente', done.stdout)
        self.assertNotIn('chiave non attesa', done.stdout)
        self.assertNotIn("chiave di un'app non elencata", done.stdout)
        # The keys follow APP_PREFIX, not the repository: with the repository's prefix they
        # are missing.
        done, errors = self.check()
        self.assertIn(f'  ERRORE: manca la chiave di {PREFIX}dispatcher in '
                      f'{self.devloop}/.ghapps', errors)

    def test_the_supervisor_holds_only_its_keys(self):
        extra = self.key(self.supervisor, 'dispatcher')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f'{extra}: chiave non attesa', errors[0])

    def test_a_listing_acl_is_an_error(self):
        self.acl(f'user:{ME}:r-x')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: ACL user:{ME}:r-x su {self.devloop}: deve essere '
                                  '--x, senza elenco né scrittura'])

    def test_a_missing_acl_is_an_error(self):
        self.acl('')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(f"manca l'ACL u:{ME}:--x", errors[0])

    def test_the_state_of_the_service_is_reported(self):
        self.service('inactive')
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [])
        self.assertIn('ATTENZIONE: devloop non è attivo (inactive)', done.stdout)
        self.assertIn('saltato (--no-apps)', done.stdout)
        self.service('failed')
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn('devloop è fallito', errors[0])
        # The service stopped by the pause of the operator (#685) is the pause, not a warning.
        self.service('inactive')
        rest = self.tmp / 'coordination/rest'
        rest.mkdir(parents=True, exist_ok=True)
        operator_pause(self, rest, 1764115200)
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [])
        self.assertIn("  in pausa per ordine dell'operatore dal 2025-11-26T00:00:00Z: devloop run "
                      "non parte finché l'operatore non la toglie (devloop resume)", done.stdout)
        self.assertIn("ok: devloop non è attivo (inactive): la pausa dell'operatore", done.stdout)
        self.assertNotIn('ATTENZIONE: devloop non è attivo', done.stdout)
        # And by the maintenance of the host (#705).
        (rest / 'pause').unlink()
        host_maintenance(self, rest, 1764115200, 1764122400)
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [])
        self.assertIn('  in manutenzione dal 2025-11-26T00:00:00Z, sezioni: Il riposo dei ruoli '
                      '(#684), scadenza 2025-11-26T02:00:00Z: devloop run non fa tick e devloop '
                      'pin si rifiuta finché non la si chiude (devloop maintenance end)',
                      done.stdout)
        self.assertIn("ok: devloop non è attivo (inactive): la manutenzione dell'host",
                      done.stdout)
        self.assertNotIn('ATTENZIONE: devloop non è attivo', done.stdout)

    def test_a_path_with_relative_or_empty_components_is_an_error(self):
        # #738: on a host already installed, check-host.sh does not stop at the parameters: it
        # reports a DEVLOOP_PATH or an AGENT_PATH with relative or empty components as an
        # error, and the same in the PATH that the setup installed in the unit.
        step = '==> PATH di devloop e degli agent: solo directory assolute (#738)\n'
        unit = self.tmp / 'systemd/devloop.service'
        good = f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'
        help_ = ('ogni componente deve essere una directory assoluta, perché git e le CLI '
                 'lanciati nel worktree risolverebbero lì un componente relativo o vuoto (#738); '
                 "correggerlo in params.env e rieseguire lo script di setup che lo installa")
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'{step}  ok: DEVLOOP_PATH dei parametri: solo directory assolute\n'
                      '  ok: AGENT_PATH dei parametri: solo directory assolute\n'
                      f'  ok: il PATH di {unit}: solo directory assolute\n', done.stdout)
        cases = (('DEVLOOP_PATH', f'{good}:', "un componente vuoto ('::', ':' iniziale o finale)"),
                 ('AGENT_PATH', f'.:{good}', "il componente relativo '.'"))
        for var, value, problem in cases:
            with self.subTest(var=var):
                done, errors = self.check('--no-apps', **{var: value})
                self.assertEqual(done.returncode, 1)
                self.assertEqual(errors, [f'  ERRORE: {var} dei parametri ha {problem}: {help_}'],
                                 done.stdout)
        unit.write_text(unit.read_text().replace(f'Environment=PATH={good}\n',
                                                 f'Environment=PATH=/usr/bin::{good}\n'))
        done, errors = self.check('--no-apps')
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f"  ERRORE: il PATH di {unit} ha un componente vuoto ('::', "
                                  f"':' iniziale o finale): {help_}"], done.stdout)
        # The project file of the devloop command of the host (#588), which it reads.
        project = self.tmp / 'etc-devloop/projects/params-_default.env'
        project.parent.mkdir(parents=True)
        project.write_text(f'DEVLOOP_USER={ME}\nDEVLOOP_PATH=bin:{good}\n')
        done, errors = self.check('--no-apps')
        self.assertIn(f"  ERRORE: il PATH di {project} ha il componente relativo 'bin': {help_}",
                      errors, done.stdout)
        # Without --verbose, the parameters in place of the paths (#583).
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root')
        done = self.run_script('host/check-host.sh', '--dry-run', '--no-apps', '--params',
                               str(params), redacted=True)
        self.assertIn("  ERRORE: il PATH di $SYSTEMD_DIR/devloop.service ha un componente "
                      "vuoto ('::', ':' iniziale o finale)", done.stdout)
        self.assertNotIn(str(self.home), done.stdout + done.stderr)
        self.assertNotIn(str(params), done.stdout + done.stderr)

    def test_an_overlay_without_rest_dir_is_an_error(self):
        # #729: devloop run and devloop pin read the rest, the pause and the maintenance from
        # [run] rest_dir of the overlay; without it, or with another directory, a service
        # started during a maintenance ticks and pins as if there were none.
        overlay = self.state / 'config.local.toml'
        rest = f'{self.box}/rest'
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'  ok: {overlay} ha [run] rest_dir = "{rest}"\n', done.stdout)
        overlay.write_text(f'repo_lock_dir = "{self.locks}"\n[agent_user]\nname = "root"\n'
                           f'[run]\nrest_dir = "{rest}/"\n')
        done, errors = self.check('--no-apps')
        self.assertEqual(errors, [], done.stdout)
        base = f'repo_lock_dir = "{self.locks}"\n[agent_user]\nname = "root"\n'
        missing = (f'  ERRORE: {overlay} non ha [run] rest_dir: devloop run e devloop pin non '
                   "leggono il riposo dei ruoli, la pausa né la manutenzione dell'host, e "
                   f'maintenance start si rifiuta; scrivere rest_dir = "{rest}" in [run] e '
                   'riavviare il servizio (ops/host/migrate.md, "Il riposo dei ruoli (#684)", '
                   'passo 3)')
        other = (f'  ERRORE: {overlay} ha [run] rest_dir = "/elsewhere/rest", non {rest}: '
                 "devloop run e devloop pin non leggono la pausa né la manutenzione dell'host, "
                 'e maintenance start si rifiuta (ops/host/migrate.md, "Il riposo dei ruoli '
                 '(#684)", passo 3)')
        # check-host.sh compares on the text (realpath -s -m), so it refuses what it cannot
        # compare so: a '..', which realpath drops before the symbolic links and after a missing
        # directory, and a relative path, which it completes with the current directory.
        self.box.joinpath('jump').symlink_to(self.tmp, target_is_directory=True)
        unresolved = [f'{self.box}/missing/../rest', f'{self.box}/jump/../rest', 'rest']
        cases = [(base, missing), (base + '[run]\nalert_issue = 7\n', missing),
                 (base + '[run]\nrest_dir = "/elsewhere/rest"\n', other)]
        for value in unresolved:
            cases.append((base + f'[run]\nrest_dir = "{value}"\n',
                          f'  ERRORE: {overlay} ha [run] rest_dir = "{value}", non un percorso '
                          'assoluto senza componenti "..": devloop run e devloop pin potrebbero '
                          "non leggere la pausa né la manutenzione dell'host da "
                          f'{rest}, e maintenance start si rifiuta; scrivere rest_dir = '
                          f'"{rest}" in [run] e riavviare il servizio (ops/host/migrate.md, '
                          '"Il riposo dei ruoli (#684)", passo 3)'))
        for text, error in cases:
            with self.subTest(overlay=text):
                overlay.write_text(text)
                done, errors = self.check('--no-apps')
                self.assertEqual(done.returncode, 1)
                self.assertEqual(errors, [error])
        self.assertEqual(self.mutating_calls(), [])

    def test_a_missing_unit_is_an_error(self):
        (self.tmp / 'systemd/devloop.service').unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [f'  ERRORE: {self.tmp}/systemd/devloop.service non esiste '
                                  '(setup-devloop.sh)'])

    def test_the_repository_lock_is_checked(self):
        # ADR 0006, R8: the directory, the group, the agent user outside it, the overlay.
        done, errors = self.check()
        out = done.stdout
        self.assertEqual(errors, [], out)
        self.assertIn(f'ok: {self.locks}: 3770, gruppo {GROUP}', out)
        self.assertIn(f'ok: {ME} è nel gruppo {GROUP}', out)
        self.assertIn(f'ok: {self.tmp}/tmpfiles.d/devloop-repos.conf coincide con '
                      'ops/host/tmpfiles-devloop-repos.conf', out)
        self.assertIn(f'ok: {self.state}/config.local.toml imposta repo_lock_dir = '
                      f'"{self.locks}"', out)
        self.assertIn(r'[dry-run] sudo -u root -H -- /usr/bin/bash -c \!\ \[\ -x\ \"\$1\"\ \]'
                      f' _ {self.locks}\n', out)

    @unittest.skipIf(os.geteuid() == 0, 'as root the directory of the tests is root\'s')
    def test_the_directory_of_the_repository_locks_is_roots(self):
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {self.locks} è di {ME}, deve essere di root\n', done.stdout)

    def test_a_missing_repository_lock_is_an_error(self):
        (self.state / 'config.local.toml').write_text('[agent_user]\nname = "root"\n'
                                                      f'[run]\nrest_dir = "{self.box}/rest"\n')
        self.locks.chmod(0o770)
        (self.tmp / 'tmpfiles.d/devloop-repos.conf').unlink()
        done, errors = self.check()
        self.assertEqual(done.returncode, 1)
        self.assertEqual(errors, [
            f'  ERRORE: {self.locks} è 770 {GROUP}, deve essere 3770 del gruppo {GROUP}',
            f'  ERRORE: {self.tmp}/tmpfiles.d/devloop-repos.conf non esiste (setup-devloop.sh): '
            f'{self.locks} non tornerebbe dopo un riavvio',
            f'  ERRORE: {self.state}/config.local.toml non imposta repo_lock_dir = '
            f'"{self.locks}": un altro dispatcher sullo stesso repository non sarebbe escluso'])
        self.locks.rmdir()
        done, errors = self.check()
        self.assertIn(f'  ERRORE: {self.locks} non esiste (setup-devloop.sh, systemd-tmpfiles)',
                      errors)

    def test_a_project_checks_its_instance_and_one_service_per_repository(self):
        # ADR 0006, R8: the template and the drop-in of devloop@widget; another unit of the host
        # on the same repository is an error.
        systemd = self.tmp / 'systemd'
        clone = self.devloop / 'widget'
        state = clone / '.devloop'
        (state / 'current').mkdir(parents=True)
        (state / 'run.log').touch()
        (state / 'config.local.toml').write_text(f'repo_lock_dir = "{self.locks}"\n'
                                                 '[agent_user]\nname = "root"\n')
        (systemd / 'devloop@.service').write_text(render('host/devloop@.service', {}))
        # Another installation of the host, with the service without instance, has a user of
        # its own (R1-1).
        unit = systemd / 'devloop.service'
        unit.write_text(unit.read_text().replace(f'User={ME}\n', 'User=opsdry-other\n'))
        dropin = systemd / 'devloop@widget.service.d/project.conf'
        dropin.parent.mkdir()
        dropin.write_text(render('host/devloop-project.conf', {
            'REPO': 'acme/widget', 'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'STATE_PATH': str(state),
            'DEVLOOP_PATH': f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'}))
        params = self.params(PROJECT='widget', REPO='acme/widget', DEVLOOP_USER=ME,
                             SUPERVISOR_USER=ME, AGENT_USER='root',
                             SUPERVISOR_KEY_DIR=str(self.supervisor / '.ghapps'),
                             SUDOERS_FILE=str(self.tmp / 'sudoers.d/devloop-supervisor-widget'))
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn(f'ok: {systemd}/devloop@.service coincide con ops/host/devloop@.service',
                      out)
        self.assertIn(f'ok: {dropin} coincide con ops/host/devloop-project.conf', out)
        self.assertIn('==> Servizio devloop@widget', out)
        self.assertNotIn('gestisce anche', out)
        # devloop.service of that installation is another repository; a second instance on
        # acme/widget is not.
        other = systemd / 'devloop@widget2.service.d/project.conf'
        other.parent.mkdir()
        other.write_text(dropin.read_text().replace('Description=devloop continuous loop '
                                                    '(acme/widget)',
                                                    'Description=devloop continuous loop '
                                                    '(Acme/Widget)')
                         .replace(f'User={ME}\n', 'User=opsdry-widget2\n'))
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'ERRORE: {other} gestisce anche acme/widget: un repository, un servizio',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_separate_source_checks_the_launcher_and_the_state_dir_of_the_host(self):
        # ADR 0006, R1: the launcher installed from the source's tag, the host's state_dir.
        state, lib = self.tmp / 'state', self.tmp / 'lib'
        (state / 'current').mkdir(parents=True)
        (state / 'run.log').touch()
        (self.devloop / 'devloop-source/.git').mkdir(parents=True)
        # #497: the host is simulated (fake_host, with the ACL of setUp): the user of the tests,
        # unprivileged, is devloop's and the supervisor, the agent user another one, and sudo is
        # sudo-rs or the classic one.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             REPO='acme/widget', DEVLOOP_CLONE=str(self.devloop / 'devloop'),
                             SOURCE_REPO='brushtyler/devloop', SOURCE_REF='v1.2.0',
                             STATE_DIR=str(state), LAUNCHER_DIR=str(lib))
        for sudo in SUDO_FLAVORS:
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT,))
                self.check_separate_source(params, state, lib)

    def check_separate_source(self, params, state, lib):
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertEqual(done.returncode, 1, out + done.stderr)
        self.assertIn('ATTENZIONE: non eseguito come root', out)
        self.assertIn(f"ok: l'utente {FAKE_AGENT} esiste", out)
        self.assertIn(f'ERRORE: {lib}/devloop-pinned non esiste (setup-devloop.sh, dal tag '
                      'v1.2.0)', out)
        self.assertIn(f'ok: {self.devloop}/devloop-source è un clone della sorgente', out)
        self.assertIn(f'[dry-run] sudo -u {ME} -H -- {READS}{state}/run.log\n', out)
        self.assertIn(f'[dry-run] sudo -u {ME} -H -- env -C {self.devloop}/devloop /usr/bin/python3 '
                      f'{lib}/devloop-pinned --state-dir {state} apps', out)
        self.assertEqual(self.mutating_calls(), [])


if __name__ == '__main__':
    unittest.main()
