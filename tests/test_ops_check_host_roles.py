"""ops/host/check-host.sh (#1025, split from tests/test_ops.py, #977): the check in read only and
the output without the paths of the host, the retired coordinator, and the wake-up, the watchdog,
the cleanup of the mailboxes, the monitors, the boot, the periodic restart and the sentinel of the
roles.

check-host.sh runs here on a temporary installation: a ``PATH`` of shims records any command that
would change the host (``sudo``, ``systemctl``, …), and the tests check what ran. The shared
constants, functions, ``OpsTestCase`` and ``CheckHostCase`` are in ``tests/helpers/ops.py``; the
units of the turns, the sessions, the repository, the role apps and git are in
``tests/test_ops_check_host.py``, the CLIs and the agent user in
``tests/test_ops_check_host_clis.py``, the mailbox, sudo, the keys, the service, the units and the
repository locks in ``tests/test_ops_check_host_keys.py``.
"""
import json
import os
import shlex
import subprocess
import unittest

from devloop import redact
from helpers.ops import (BASH, FAKE_AGENT, FAKE_COORDINATOR, FAKE_SENTINEL, FAKE_SUPERVISOR,
                         FAKE_WATCHDOG, GROUP, ME, MODEL_TEXT, NO_COORDINATOR, OPS, PREFIX,
                         CheckHostCase, render)


class CheckHostRolesTests(CheckHostCase):
    """check-host.sh on a temporary installation: the check in read only, the output, the retired
    coordinator and the services of the roles. The fakes and the helpers the classes of
    check-host.sh share are those of ``CheckHostCase``; the units, the repository and git are in
    ``CheckHostInstallationTests`` of ``tests/test_ops_check_host.py``, the CLIs and the agent user
    in ``CheckHostClisTests`` of ``tests/test_ops_check_host_clis.py``, the keys and the service in
    ``CheckHostKeysTests`` of ``tests/test_ops_check_host_keys.py``."""

    def test_the_read_only_check_starts_no_cli_and_writes_nothing(self):
        # #530: the check in read only: no CLI started, no devloop apps, nothing written, only
        # status lines (the root copy and the sudoers of the coordinator, which ran it as root,
        # are retired with #966).
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        sudo_log = self.executing_sudo()
        self.shim('visudo', 'exit 0')  # visudo -c only reads
        started = self.fake_clis(f'echo "{MODEL_TEXT}"')
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        # From another directory, with a module python would import from there.
        cwd = self.tmp / 'cwd'
        cwd.mkdir()
        (cwd / 'tomllib.py').write_text(f'open({str(self.tmp / "imported")!r}, "w")\n')
        before = self.tree()
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, str(OPS / 'host/check-host.sh'), '--read-only',
                               '--params', str(params)],
                              capture_output=True, text=True, env=env, cwd=cwd,
                              stdin=subprocess.DEVNULL, timeout=120)
        out = done.stdout
        self.assertNotIn('No such file', done.stderr)
        self.assertFalse(started.exists(), started.read_text() if started.exists() else '')
        self.assertNotIn(MODEL_TEXT, out + done.stderr)
        self.assertEqual(self.tree(), before)
        self.assertEqual(self.mutating_calls(), [])
        # The checks as the other users ran, through sudo, and none was a CLI or devloop: only
        # the probes of bash, never /usr/bin/test, which may ignore the ACLs (#554).
        calls = sudo_log.read_text().splitlines()
        self.assertTrue(any(f'-u {FAKE_AGENT} ' in call for call in calls), calls)
        self.assertEqual({call.rsplit(' -- ', 1)[1] for call in calls}, {'/usr/bin/bash'})
        self.assertIn('Sola lettura (--read-only): nessuna CLI avviata, niente devloop apps.', out)
        self.assertIn('  prove delle CLI saltate (--read-only): nessuna CLI avviata\n', out)
        # Without --verbose the output names the parameters, not the paths of the host (#583):
        # it can be quoted as evidence.
        self.assertIn('  ok: $AGENT_HOME/.local/bin/agy presente\n', out)
        self.assertIn('  ok: $SUPERVISOR_HOME/.local/bin/claude presente\n', out)
        self.assertIn('==> GitHub App (devloop apps)\n  saltato (--read-only)\n', out)
        for path in (self.agent, self.supervisor, self.state,
                     self.tmp / 'lib/devloop-supervisor', self.tmp / 'lib/devloop-role-watchdog'):
            self.assertNotIn(str(path), out + done.stderr)
        self.assertNotIn(FAKE_WATCHDOG, out + done.stderr)
        self.assertIn('==> Risveglio del supervisore: copia di root in $SUPERVISOR_OPS_DIR', out)
        # Only status lines: steps, results and the count.
        for line in out.splitlines():
            self.assertRegex(line, r'^(|==> .*|  \S.*|Sola lettura .*|\d+ errori, \d+ avvisi)$')
        # The same host, without --read-only, starts the CLIs.
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        self.assertTrue(started.exists())

    def test_the_output_names_the_parameters_unless_verbose(self):
        # #583: by default the output of check-host.sh can be quoted as evidence in a public
        # text: the names of the parameters in place of the paths, the longest first (the
        # state_dir lies in devloop's home), the role of the app in place of a key file, the
        # users that are not the documented defaults as <NAME>. --verbose shows the host.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        out = done.stdout + done.stderr
        for path in (self.home, self.tmp / 'locks', self.tmp / 'coordination',
                     self.tmp / 'systemd', self.tmp / 'sudoers.d', self.tmp / 'tmpfiles.d',
                     self.tmp / 'lib/devloop-supervisor', self.tmp / 'lib/devloop-role-watchdog'):
            self.assertNotIn(str(path), out)
        self.assertNotIn('.private-key.pem', out)
        for user in (FAKE_AGENT, FAKE_SUPERVISOR, FAKE_WATCHDOG):
            self.assertNotIn(user, out)
        self.assertIn('copia di root in $SUPERVISOR_OPS_DIR', out)
        self.assertIn('$STATE_DIR/run.log', out)
        self.assertNotIn('$DEVLOOP_HOME/devloop/.devloop', out)
        self.assertIn("  ok: $DEVLOOP_KEY_DIR/<chiave dell'app dispatcher>: 600, ", out)
        self.assertIn("  ok: chiave di brushtyler-devloop-dispatcher presente", out)
        self.assertIn('$AGENT_HOME/.local/bin/claude', out)
        self.assertIn('$SUPERVISOR_HOME/.local/bin/claude', out)
        self.assertIn("l'utente <AGENT_USER> esiste", out)
        self.assertIn('==> Esito\n', done.stdout)
        verbose = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertEqual(verbose.returncode, done.returncode)
        self.assertIn(str(self.state / 'run.log'), verbose.stdout)
        self.assertIn(f'{self.devloop}/.ghapps/{PREFIX}dispatcher.2026-11-18.private-key.pem: '
                      '600, ', verbose.stdout)
        self.assertIn(f"l'utente {FAKE_AGENT} esiste", verbose.stdout)
        self.assertNotIn('$STATE_DIR', verbose.stdout)
        # The same lines, in the same order: only the values change.
        self.assertEqual(len(done.stdout.splitlines()), len(verbose.stdout.splitlines()))

    def test_the_service_name_is_a_parameter_unless_verbose(self):
        # #583, R1-3: a service name that is not the default is an installation's detail too,
        # alone and in the name of its unit.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        unit = self.tmp / 'systemd/private-loop-example.service'
        (self.tmp / 'systemd/devloop.service').rename(unit)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, SERVICE_NAME='private-loop-example')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        out = done.stdout + done.stderr
        self.assertNotIn('private-loop-example', out)
        self.assertIn('==> Servizio $SERVICE_NAME\n', done.stdout)
        self.assertIn('$SYSTEMD_DIR/$SERVICE_NAME.service', out)
        self.assertIn('$SERVICE_NAME è attivo', out)
        verbose = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertIn('==> Servizio private-loop-example\n', verbose.stdout)
        self.assertIn(str(unit), verbose.stdout)

    def test_an_error_of_the_parameters_shows_no_value_unless_verbose(self):
        # #583, R1-4: the parameters fail before the map exists: a generic message, the detail
        # with --verbose.
        missing = self.tmp / 'example-private-installation/missing-params.env'
        invalid = self.params(AGENT_PATH=f"'{self.home}/agent bin'")
        for params, detail in ((missing, str(missing)), (invalid, str(self.home))):
            with self.subTest(params=params.name):
                done = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                       str(params), redacted=True)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn(detail, done.stdout + done.stderr)
                self.assertIn('i parametri non si caricano o non sono validi: il dettaglio, con '
                              "i valori dell'host, con --verbose", done.stderr)
                verbose = self.run_script('host/check-host.sh', '--dry-run', '--params',
                                          str(params))
                self.assertEqual(verbose.returncode, 1)
                self.assertIn(detail, verbose.stderr)
        # What bash writes while it loads valid parameters reaches the output, redacted, with
        # $PARAMS_FILE in place of their file.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        with params.open('a') as fh:
            fh.write('not-a-command-of-the-tests\n')
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params),
                               redacted=True)
        self.assertIn('$PARAMS_FILE: line ', done.stderr)
        self.assertIn('not-a-command-of-the-tests', done.stderr)
        self.assertNotIn(str(params), done.stdout + done.stderr)
        self.assertIn('==> Esito\n', done.stdout)

    def test_the_filter_of_ops_and_the_redactor_of_devloop_agree(self):
        # #583: check-host.sh runs from the root copy of the coordinator, which has only the
        # files of ops/: its filter repeats the rule of devloop/redact.py, on the same map.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER='dl-widget', SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.home / 'devloop/state'),
                             SERVICE_NAME='loop-widget', SYSTEMD_DIR=str(self.tmp / 'systemd'))
        data = self.redactions(params)
        self.assertEqual(json.loads(data)['paths']['STATE_DIR'], str(self.home / 'devloop/state'))
        self.assertEqual(json.loads(data)['names'], {'SERVICE_NAME': 'loop-widget'})
        text = (f'File "{self.home}/devloop/state/worktrees/issue-570/x.py", line 3\n'
                f'{self.home}/devloop/.ghapps/{PREFIX}implementer.2026-01-02.private-key.pem\n'
                f'sudo -u {FAKE_AGENT} ls {self.home}/agent {self.home}/agent-x devloop\n'
                f'{self.home}/supervisor/.ghapps/x and dl-widget, not dl-widget-2\n'
                f'{self.tmp}/systemd/loop-widget.service: loop-widget, not loop-widget-2\n'
                f'{self.tmp}/lib/devloop-role-watchdog/role-watchdog.sh as {FAKE_WATCHDOG}, '
                'role-watchdog\n'
                # #929: the units of the turns and of the project.
                'Transaction for devloop-turn-widget-0a1b2c3d4e5f.service/start is destructive, '
                f'{self.tmp}/systemd/devloop-role-watchdog@widget.timer, '
                'devloop-role-watchdog@_default.timer\n'
                # #950: each template of the project as devloop/redact.py lists it, so that the
                # two lists cannot part.
                + ''.join(f'{unit}@widget.service, {self.tmp}/systemd/{unit}@widget.timer\n'
                          for unit in redact.PROJECT_UNITS))
        lib = shlex.quote(str(OPS / 'lib.sh'))
        done = subprocess.run([BASH, '-c', f'. {lib}; ops_redact_filter "$1"', '_', data],
                              input=text, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        expected = redact.Redactor.from_map(json.loads(data)).redact(text)
        self.assertEqual(done.stdout, expected)
        self.assertEqual(expected.splitlines(), [
            'File "$STATE_DIR/worktrees/issue-570/x.py", line 3',
            "$DEVLOOP_KEY_DIR/<chiave dell'app implementer>",
            f'sudo -u <AGENT_USER> ls $AGENT_HOME {self.home}/agent-x devloop',
            '$SUPERVISOR_KEY_DIR/x and <DEVLOOP_USER>, not dl-widget-2',
            '$SYSTEMD_DIR/$SERVICE_NAME.service: $SERVICE_NAME, not loop-widget-2',
            '$WATCHDOG_OPS_DIR/role-watchdog.sh as <WATCHDOG_USER>, role-watchdog',
            'Transaction for <unità del turno>.service/start is destructive, '
            '$SYSTEMD_DIR/devloop-role-watchdog@$PROJECT.timer, '
            'devloop-role-watchdog@_default.timer']
            + [f'{unit}@$PROJECT.service, $SYSTEMD_DIR/{unit}@$PROJECT.timer'
               for unit in redact.PROJECT_UNITS])
        self.assertIn('devloop-role-restart', redact.PROJECT_UNITS)

    def test_the_retired_coordinator_is_only_a_check_of_the_overlay(self):
        # #938, #966 (ADR 0013, step 5): without the tables, a line, no error; with either of
        # them, which stop devloop, an error that names the section of migrate.md, and none of
        # the checks of the role (user, key, sudoers, copy, group of the mailbox).
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        overlay = self.state / 'config.local.toml'
        original = overlay.read_text()

        def coordinator():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Casella'):out.index('==> Utente degli agent')]
        out = coordinator()
        self.assertIn('==> Coordinatore ritirato (ADR 0013, passo 5)\n'
                      + NO_COORDINATOR.format(overlay=overlay), out)
        self.assertNotIn('ERRORE', out[out.index('==> Coordinatore'):])
        for table in ('apps', 'roles', 'both'):
            with self.subTest(table=table):
                overlay.write_text(original)
                self.declare_coordinator(table)
                out = coordinator()
                self.assertIn(f'  ERRORE: {overlay} dichiara ancora [apps.coordinator] o '
                              '[roles.coordinator], che fermano devloop: il coordinatore è '
                              'ritirato, toglierli con ops/host/migrate.md, "Il coordinatore '
                              'tolto (ADR 0013, passo 5, #938)"\n', out)
                self.assertNotIn(f"l'utente {FAKE_COORDINATOR}", out)
                self.assertNotIn('sudoers.d/devloop-coordinator', out)
                self.assertNotIn(f'{FAKE_COORDINATOR} non è nel gruppo', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_box_of_the_retired_coordinator_left_on_the_host_is_a_warning(self):
        # #994 (ADR 0013, step 5): to-coordinator/ is no box any more. Without it, a line; left
        # on the host, with or without messages, a warning that names the section of migrate.md,
        # never an error and nothing changed; its mode and its ACLs are checked no more.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER='root')

        def coordinator():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            start = out.index('==> Coordinatore ritirato')
            return out[start:out.index('\n==> ', start)]
        out = coordinator()
        self.assertIn(f'  ok: {self.box}/to-coordinator non c\'è: nessuna casella del '
                      'coordinatore\n', out)
        self.assertNotIn('ATTENZIONE', out)
        old = self.box / 'to-coordinator'
        (old / 'done').mkdir(parents=True)
        (old / '20261127T090000Z-a1b2c3.txt').write_text('rimasto\n')
        old.chmod(0o700)
        self.addCleanup(old.chmod, 0o2770)
        out = coordinator()
        self.assertIn(f'  ATTENZIONE: {old} c\'è ancora: la casella del coordinatore ritirato '
                      'non la usa più nessuno; archiviarla e toglierla con ops/host/migrate.md, '
                      '"La casella del coordinatore tolta (#994)"\n', out)
        self.assertNotIn('ERRORE', out)
        self.assertNotIn(f'{old}: ', out)
        self.assertNotIn(f'{old} è ', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_wake_up_and_the_watchdog_of_the_roles_are_checked(self):
        # #602: the supervisor's copy of role-wait.sh (a warning when missing); the watchdog of
        # the roles only when the project has the coordinator: its units, its instance enabled,
        # its user and its ACLs on the mailbox of the project.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        out = done.stdout
        copy = self.tmp / 'lib/devloop-supervisor'
        self.assertIn(f'  ATTENZIONE: {copy} non esiste: il supervisore non ha role-wait.sh né '
                      'il battito (setup-supervisor.sh)\n', out)
        self.assertIn('  ok: il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] '
                      'come tabella): nessun watchdog dei ruoli\n', out)
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text()
                           + '\n[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        self.service('active')

        def watchdog():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Watchdog dei ruoli'):out.index('==> Utente degli agent')]
        out = watchdog()
        systemd = self.tmp / 'systemd'
        # With the unit of root of the notice to the operator (#744).
        units = ('devloop-role-watchdog@.service', 'devloop-role-watchdog@.timer',
                 'devloop-role-watchdog-failed@.service', 'devloop-role-watchdog-notify@.service')
        dropins = [systemd / f'{unit}@_default.service.d/project.conf'
                   for unit in ('devloop-role-watchdog', 'devloop-role-watchdog-failed')]
        for unit in units:
            self.assertIn(f'  ERRORE: {systemd}/{unit} non esiste (setup-supervisor.sh)\n', out)
        for dropin in dropins:
            self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn(f"  ERRORE: l'utente {FAKE_WATCHDOG} non esiste", out)
        self.assertIn('  ok: devloop-role-watchdog@_default.timer è abilitato\n', out)
        # Installed as the setup scripts install them, with the ACLs of the watchdog.
        for unit in units:
            (systemd / unit).write_text(render(f'host/{unit}', {
                'DEVLOOP_COMMAND': str(self.tmp / 'bin-root/devloop')}))
        watchdog_copy = self.tmp / 'lib/devloop-role-watchdog'
        for dropin in dropins:
            dropin.parent.mkdir()
            dropin.write_text(render('host/role-watchdog-project.conf', {
                'REPO': 'brushtyler/devloop', 'WATCHDOG_USER': FAKE_WATCHDOG,
                'COORDINATION_DIR': str(self.box), 'WATCHDOG_OPS_DIR': str(watchdog_copy)}))
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_WATCHDOG))
        acls = {self.box: '--x', self.box / 'heartbeat': '--x', self.box / 'rest': '--x',
                self.box / 'to-supervisor': 'rwx', self.box / 'to-operator': '-wx'}
        self.shim('getfacl', 'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                  + ''.join(f'[ "$last" = "{path}" ] && echo "user:{FAKE_WATCHDOG}:{perms}"\n'
                            for path, perms in acls.items() if path != self.box / 'to-supervisor')
                  + 'echo "other::---"')
        self.assertTrue((self.box / 'to-operator').is_dir())
        out = watchdog()
        for unit in units:
            self.assertIn(f'  ok: {systemd}/{unit} coincide con ops/host/{unit}\n', out)
        for dropin in dropins:
            self.assertIn(f'  ok: {dropin} coincide con ops/host/role-watchdog-project.conf\n',
                          out)
        self.assertIn(f"  ok: l'utente {FAKE_WATCHDOG} esiste\n", out)
        for path, perms in acls.items():
            if path == self.box / 'to-supervisor':
                self.assertIn(f"  ERRORE: su {path} serve l'ACL u:{FAKE_WATCHDOG}:rwx, non "
                              "'nessuna'", out)
            else:
                self.assertIn(f'  ok: ACL user:{FAKE_WATCHDOG}:{perms} su {path}\n', out)
        # The box of the retired coordinator is gone (#994): no ACL is checked on it.
        self.assertNotIn('to-coordinator', out)
        self.assertIn(f'  ERRORE: {watchdog_copy}/host/role-watchdog.sh non esiste', out)
        # A timer not enabled is an error.
        self.shim('systemctl', 'case "$1" in is-active) echo active ;; is-enabled) echo disabled'
                               ' ;; show) echo mixed ;; esac')
        self.assertIn('  ERRORE: devloop-role-watchdog@_default.timer non è abilitato (disabled)',
                      watchdog())
        # #751: the roles turned on in the stream of the events, which the watchdog and the
        # sentinel read instead of the overlay: missing, or not those of the overlay, an error.
        flags = self.state / 'events/roles'
        self.assertIn(f'  ERRORE: {flags} non esiste o non si legge: il watchdog e la sentinella '
                      'dei ruoli non sanno quali ruoli sono accesi, e si fermano (#751;',
                      watchdog())
        flags.parent.mkdir(exist_ok=True)
        flags.write_text('supervisor=on coordinator=off\n')
        self.assertIn(f"  ok: i ruoli accesi in {flags} sono quelli dell'overlay: "
                      'supervisor=on coordinator=off\n', watchdog())
        flags.write_text('supervisor=off coordinator=off\n')
        self.assertIn(f"  ERRORE: i ruoli accesi in {flags} ('supervisor=off coordinator=off') "
                      "non sono quelli dell'overlay (supervisor=on coordinator=off): l'overlay è "
                      'cambiato senza un setup o un riavvio di devloop; rieseguire '
                      'setup-supervisor.sh (#751)\n', watchdog())
        self.assertEqual(self.mutating_calls(), [])

    def test_the_cleanup_of_the_mailboxes_and_the_copies_of_mailbox_sh_are_checked(self):
        # #707: the units of the cleanup of done/, the drop-in of the instance with the copy it
        # runs from (the supervisor's), its timer enabled and active; mailbox.sh in the root copy
        # of the supervisor.
        def prune(params=None):
            params = params or self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME,
                                           AGENT_USER='root')
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Pulizia di done/'):out.index('==> Flusso degli eventi')]
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        systemd = self.tmp / 'systemd'
        dropin = systemd / 'devloop-mailbox-prune@_default.service.d/project.conf'
        supervisor_copy = self.tmp / 'lib/devloop-supervisor'
        coordinator_copy = self.tmp / 'lib/devloop-coordinator'
        out = prune()
        for unit in ('devloop-mailbox-prune@.service', 'devloop-mailbox-prune@.timer'):
            self.assertIn(f'  ok: {systemd}/{unit} coincide con ops/host/{unit}\n', out)
        self.assertIn(f'  ok: {dropin} coincide con ops/host/mailbox-prune-project.conf, dalla '
                      f'copia {supervisor_copy}\n', out)
        self.assertIn('  ok: devloop-mailbox-prune@_default.timer è abilitato\n', out)
        self.assertIn('  ok: devloop-mailbox-prune@_default.timer è attivo\n', out)
        # A copy of the supervisor without mailbox.sh: setup-supervisor.sh puts it there.
        (supervisor_copy / 'host').mkdir(parents=True)
        done, _ = self.check()
        self.assertIn(f'  ATTENZIONE: {supervisor_copy}/host/mailbox.sh non esiste '
                      '(setup-supervisor.sh)\n', done.stdout)
        # Missing, the units and the drop-in are errors; a timer not enabled or not active too.
        for path in (dropin, systemd / 'devloop-mailbox-prune@.timer'):
            path.unlink()
        self.shim('systemctl', 'case "$1" in is-active) echo inactive ;; is-enabled) echo '
                               'disabled ;; show) echo mixed ;; esac')
        out = prune()
        self.assertIn(f'  ERRORE: {systemd}/devloop-mailbox-prune@.timer non esiste '
                      '(setup-supervisor.sh)\n', out)
        self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn('  ERRORE: devloop-mailbox-prune@_default.timer non è abilitato (disabled)',
                      out)
        self.assertIn('  ERRORE: devloop-mailbox-prune@_default.timer non è attivo (inactive): '
                      'done/ delle caselle non si pulisce', out)
        # #966, #994: from the copy of the retired coordinator, whose parameter
        # (COORDINATOR_OPS_DIR) no script reads any more, the drop-in differs from the checkout,
        # as from any other copy; that copy is checked no more.
        self.service('active')
        self.prune_units(str(coordinator_copy))
        out = prune()
        self.assertIn(f'  ATTENZIONE: {dropin} è diverso da ops/host/mailbox-prune-project.conf '
                      'con questi parametri\n', out)
        self.assertNotIn('coordinatore', out)
        done, _ = self.check()
        self.assertNotIn(f'{coordinator_copy}/host', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_monitors_of_the_supervisor_alone_are_checked(self):
        # #751, R1-1: with [roles.supervisor] alone, without the coordinator's app nor its user,
        # the watchdog and the sentinel of the project are checked as setup-supervisor.sh
        # installs them: missing, an error.
        overlay = self.state / 'config.local.toml'
        overlay.write_text('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        done, errors = self.check()
        out = done.stdout
        self.assertNotIn('nessun watchdog dei ruoli', out)
        self.assertNotIn('nessuna sentinella dei ruoli', out)
        systemd = self.tmp / 'systemd'
        self.assertIn(f'  ERRORE: {systemd}/devloop-role-watchdog@.service non esiste '
                      '(setup-supervisor.sh)', errors)
        self.assertIn(f'  ERRORE: {systemd}/devloop-role-sentinel@.service non esiste '
                      '(setup-supervisor.sh; ops/host/migrate.md, "Il '
                      'riposo dei ruoli (#684)")', errors)
        self.assertIn(f'  ERRORE: {self.state}/events/roles non esiste o non si legge: il '
                      'watchdog e la sentinella dei ruoli non sanno quali ruoli sono accesi, e si '
                      'fermano (#751; lo scrivono setup-supervisor.sh e '
                      'devloop run al suo avvio)', errors)
        # The coordinator, neither declared nor installed, is not required.
        self.assertIn('nessun coordinatore per questo progetto', out)
        self.assertNotIn('ERRORE', out[out.index('==> Coordinatore'):out.index('==> Watchdog')])
        self.assertEqual(self.mutating_calls(), [])

    def test_the_sessions_of_the_roles_at_the_boot_of_the_host_are_checked(self):
        # #926: with roles to watch, the unit of the host, the drop-in of the project and its
        # instance enabled, which after a reboot opens the sessions of the roles again.
        done, errors = self.check()
        self.assertIn("  ok: il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] "
                      "come tabella): nessuna sessione da riaprire all'avvio\n",
                      done.stdout)
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text()
                           + '\n[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        checkout = self.tmp / 'operator-checkout'
        checkout.mkdir()
        values = dict(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT)
        self.service('active')

        def boot(**overrides):
            params = self.params(**values, **overrides)
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index("==> Riapertura dei ruoli all'avvio dell'host: "
                                 'devloop-role-boot@_default (#926)'):
                       out.index('==> Riavvio periodico delle sessioni dei ruoli')]
        out = boot()
        systemd = self.tmp / 'systemd'
        dropin = systemd / 'devloop-role-boot@_default.service.d/project.conf'
        self.assertIn(f'  ERRORE: {systemd}/devloop-role-boot@.service non esiste '
                      '(setup-supervisor.sh; ops/host/migrate.md, "Le '
                      'sessioni dei ruoli all\'avvio dell\'host (#926)")\n', out)
        self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn("  ATTENZIONE: manca ROLES_CHECKOUT: all'avvio dell'host "
                      'devloop-role-boot@_default non riapre le sessioni dei ruoli\n', out)
        # Installed as the setup scripts install them: no error, no warning.
        (systemd / 'devloop-role-boot@.service').write_text(
            render('host/devloop-role-boot@.service', {}))
        dropin.parent.mkdir()
        dropin.write_text(render('host/role-boot-project.conf', {
            'REPO': 'brushtyler/devloop', 'SERVICE_NAME': 'devloop',
            'DEVLOOP_COMMAND': str(self.tmp / 'bin-root' / 'devloop'), 'OPS_INSTANCE': '_default',
            'ROLE_BOOT_UID': '0'}))
        self.assertIn('After=devloop.service\n', dropin.read_text())
        out = boot(ROLES_CHECKOUT=str(checkout))
        self.assertIn(f'  ok: {systemd}/devloop-role-boot@.service coincide con '
                      'ops/host/devloop-role-boot@.service\n', out)
        self.assertIn(f'  ok: {dropin} coincide con ops/host/role-boot-project.conf\n', out)
        self.assertIn('  ok: devloop-role-boot@_default.service è abilitato\n', out)
        self.assertNotIn('ERRORE', out)
        self.assertNotIn('ATTENZIONE', out)
        # An instance not enabled is an error: after a reboot the sessions stay closed.
        self.shim('systemctl', 'case "$1" in is-active) echo active ;; is-enabled) echo disabled'
                               ' ;; show) echo mixed ;; esac')
        out = boot(ROLES_CHECKOUT=str(checkout))
        self.assertIn("  ERRORE: devloop-role-boot@_default.service non è abilitato (disabled): "
                      "dopo un riavvio dell'host le sessioni dei ruoli non si riaprono "
                      '(setup-supervisor.sh)\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_periodic_restart_of_the_roles_is_checked(self):
        # #950: off by default, and then its timer must not be enabled; on, the units of the
        # host, the drop-ins of the service and of the timer, and the timer enabled and active.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text()
                           + '\n[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        values = dict(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT)
        self.service('active')

        def restart(**overrides):
            params = self.params(**values, **overrides)
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Riavvio periodico delle sessioni dei ruoli: '
                                 'devloop-role-restart@_default (#950)'):
                       out.index('==> Pulizia di done/')]
        self.shim('systemctl', 'case "$1" in is-active) echo inactive ;; is-enabled) echo '
                               'disabled ;; show) echo mixed ;; esac')
        out = restart()
        self.assertIn('  ok: riavvio periodico spento (ROLE_RESTART_HOUR vuoto, il default)\n', out)
        self.assertNotIn('ERRORE', out)
        out = restart(ROLE_RESTART_HOUR='4')
        systemd = self.tmp / 'systemd'
        service = systemd / 'devloop-role-restart@_default.service.d/project.conf'
        timer = systemd / 'devloop-role-restart@_default.timer.d/project.conf'
        self.assertIn(f'  ERRORE: {systemd}/devloop-role-restart@.service non esiste', out)
        self.assertIn(f'  ERRORE: {timer} non esiste', out)
        self.assertIn('  ERRORE: devloop-role-restart@_default.timer non è abilitato (disabled)', out)
        self.assertIn('  ERRORE: devloop-role-restart@_default.timer non è attivo (inactive)', out)
        # Installed as the setup scripts install them, the timer enabled and active.
        for unit in ('devloop-role-restart@.service', 'devloop-role-restart@.timer'):
            (systemd / unit).write_text(render(f'host/{unit}', {}))
        service.parent.mkdir()
        service.write_text(render('host/role-restart-project.conf', {
            'REPO': 'brushtyler/devloop', 'SERVICE_NAME': 'devloop',
            'DEVLOOP_COMMAND': str(self.tmp / 'bin-root' / 'devloop'), 'OPS_INSTANCE': '_default',
            'ROLE_BOOT_UID': '0'}))
        timer.parent.mkdir()
        timer.write_text(render('host/role-restart-timer-project.conf', {'ROLE_RESTART_HOUR': '4'}))
        self.shim('systemctl', 'case "$1" in is-active) echo active ;; is-enabled) echo enabled'
                               ' ;; show) echo mixed ;; esac')
        out = restart(ROLE_RESTART_HOUR='4')
        self.assertIn(f'  ok: {timer} coincide con ops/host/role-restart-timer-project.conf\n', out)
        self.assertIn(f'  ok: {service} coincide con ops/host/role-restart-project.conf\n', out)
        self.assertIn('  ok: devloop-role-restart@_default.timer è abilitato\n', out)
        self.assertIn('  ok: devloop-role-restart@_default.timer è attivo\n', out)
        self.assertNotIn('ERRORE', out)
        self.assertNotIn('ATTENZIONE', out)
        # Another hour in the parameters: the drop-in of the timer is not the one of the setup.
        out = restart(ROLE_RESTART_HOUR='5')
        self.assertIn(f'  ATTENZIONE: {timer} è diverso da ops/host/role-restart-timer-project.conf '
                      'con questi parametri\n', out)
        # Off again, with the timer still enabled: a warning, the setup turns it off.
        out = restart()
        self.assertIn('  ATTENZIONE: devloop-role-restart@_default.timer è abilitato, ma '
                      'ROLE_RESTART_HOUR è vuoto: setup-supervisor.sh lo spegne\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_sentinel_of_the_roles_at_rest_and_its_directory_are_checked(self):
        # #684: with the supervisor turned on, the units of the sentinel, its drop-in, its
        # service enabled and active, its user and its ACLs on the mailbox, devloop's reading of
        # the rest; and the directory of the rest, 3770.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn('  ok: il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] '
                      'come tabella): nessuna sentinella dei ruoli\n', done.stdout)
        self.assertIn(f'  ok: {self.box}/rest: 3770, gruppo {GROUP}\n', done.stdout)
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text()
                           + '\n[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, SENTINEL_USER=FAKE_SENTINEL)
        self.service('active')

        def sentinel():
            done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
            out = done.stdout
            return out[out.index('==> Sentinella dei ruoli'):out.index('==> Flusso degli eventi')]
        out = sentinel()
        systemd = self.tmp / 'systemd'
        units = ('devloop-role-sentinel@.service', 'devloop-role-sentinel-failed@.service')
        dropin = systemd / 'devloop-role-sentinel@_default.service.d/project.conf'
        for unit in units:
            self.assertIn(f'  ERRORE: {systemd}/{unit} non esiste (setup-supervisor.sh; '
                          'ops/host/migrate.md, "Il riposo dei ruoli (#684)")\n', out)
        self.assertIn(f'  ERRORE: {dropin} non esiste', out)
        self.assertIn(f"  ERRORE: l'utente {FAKE_SENTINEL} non esiste", out)
        self.assertIn('  ok: devloop-role-sentinel@_default.service è abilitato\n', out)
        self.assertIn('  ok: devloop-role-sentinel@_default.service è attivo\n', out)
        # Installed as the setup scripts install them, with the ACLs of the sentinel and of
        # devloop.
        for unit in units:
            (systemd / unit).write_text(render(f'host/{unit}', {
                'DEVLOOP_COMMAND': str(self.tmp / 'bin-root' / 'devloop')}))
        dropin.parent.mkdir()
        dropin.write_text(render('host/role-sentinel-project.conf', {
            'REPO': 'brushtyler/devloop', 'SENTINEL_USER': FAKE_SENTINEL,
            'COORDINATION_DIR': str(self.box),
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib/devloop-role-watchdog')}))
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_SENTINEL))
        # The traversal of heartbeat/ since #1217: the delivered wake, read by name.
        acls = {(FAKE_SENTINEL, self.box): '--x', (FAKE_SENTINEL, self.box / 'heartbeat'): '--x',
                (FAKE_SENTINEL, self.box / 'rest'): '-wx',
                (FAKE_SENTINEL, self.box / 'to-supervisor'): 'r-x',
                (ME, self.box): '--x', (ME, self.box / 'rest'): '--x'}
        missing = (FAKE_SENTINEL, self.box / 'to-supervisor')
        self.shim('getfacl', 'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                  + ''.join(f'[ "$last" = "{path}" ] && echo "user:{user}:{perms}"\n'
                            for (user, path), perms in acls.items() if (user, path) != missing)
                  + 'echo "other::---"')
        out = sentinel()
        for unit in units:
            self.assertIn(f'  ok: {systemd}/{unit} coincide con ops/host/{unit}\n', out)
        self.assertIn(f'  ok: {dropin} coincide con ops/host/role-sentinel-project.conf\n', out)
        self.assertIn(f"  ok: l'utente {FAKE_SENTINEL} esiste\n", out)
        for (user, path), perms in acls.items():
            if (user, path) == missing:
                self.assertIn(f"  ERRORE: su {path} serve l'ACL u:{user}:{perms}, non 'nessuna'",
                              out)
            else:
                self.assertIn(f'  ok: ACL user:{user}:{perms} su {path}\n', out)
        # A sentinel not enabled, or not running, is an error.
        self.shim('systemctl', 'case "$1" in is-active) echo failed ;; is-enabled) echo disabled'
                               ' ;; show) echo mixed ;; esac')
        out = sentinel()
        self.assertIn('  ERRORE: devloop-role-sentinel@_default.service non è abilitato (disabled)',
                      out)
        self.assertIn('  ERRORE: devloop-role-sentinel@_default.service non è attivo (failed): i '
                      'ruoli a riposo non si svegliano', out)
        # The directory of the rest without its sticky bit.
        (self.box / 'rest').chmod(0o2770)
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {self.box}/rest è 2770 {GROUP}, deve essere 3770 del gruppo '
                      f'{GROUP}\n', done.stdout)
        # Nor the box (#685): a role would rename rest/, and the pause with it.
        (self.box / 'rest').chmod(0o3770)
        self.box.chmod(0o2770)
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {self.box} è 2770 {GROUP}, deve essere 3770 del gruppo '
                      f'{GROUP}\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])


if __name__ == '__main__':
    unittest.main()
