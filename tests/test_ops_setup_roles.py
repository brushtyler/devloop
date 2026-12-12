"""ops/host/, the setup of the roles with ``--dry-run`` (#1020, split from tests/test_ops.py,
#977): ``setup-devloop.sh``, ``setup-supervisor.sh`` with the wake-up and the monitors of the
roles, and ``setup-agent-user.sh`` with the home and the files of the CLIs of the agent user.

The scripts run here only with ``--dry-run`` and on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``apt-get``, ``useradd``, …), and the
tests check that none ran. The shared constants, functions and ``OpsTestCase`` are in
``tests/helpers/ops.py``.
"""
import itertools
import json
import re
import shlex
import shutil
import stat
import subprocess
import unittest

from devloop import agentuser
from helpers.ops import (BASH, DEVLOOP_KEYS, FAKE_AGENT, FAKE_COORDINATOR, FAKE_SENTINEL,
                         FAKE_SUPERVISOR, FAKE_WATCHDOG, GROUP, ME, OPS, PREFIX, STAT,
                         SUDO_FLAVORS, OpsTestCase, agent_home_sealed, failed_unit, render)


class SetupRolesDryRunTests(OpsTestCase):
    def test_setup_devloop_dry_run_prints_the_actions_and_changes_nothing(self):
        params = self.params(DEVLOOP_USER='opsdry-nouser')
        before = self.tree()
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn('piattaforma verificata', out)
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {self.home}/devloop', out)
        self.assertIn('[dry-run] sudo -u opsdry-nouser -H -- git clone '
                      f'https://github.com/brushtyler/devloop.git {self.home}/devloop/devloop', out)
        self.assertIn(f'[dry-run] install -d -m 700 -o opsdry-nouser -g opsdry-nouser '
                      f'{self.home}/devloop/.ghapps', out)
        self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop.service', out)
        self.assertIn('    | User=opsdry-nouser\n', out)
        self.assertIn(f'    | StandardOutput=append:{self.home}/devloop/devloop/.devloop/run.log',
                      out)
        # Without SOURCE_REPO and with the default state_dir, the launcher of the clone without
        # parameters, as before ADR 0006, R1.
        self.assertIn(f'    | ExecStart=/usr/bin/python3 {self.home}/devloop/devloop/scripts/'
                      'devloop-pinned run\n', out)
        self.assertNotIn('env -C', out)
        self.assertNotIn('scrivere state_dir', out)
        self.assertNotIn("Sorgente dell'installazione", out)
        # #573: the state_dir 750 and the overlay 600, read by no other user of the host.
        state = f'{self.home}/devloop/devloop/.devloop'
        self.assertIn(f'[dry-run] sudo -u opsdry-nouser -H -- mkdir -p -m 750 {state}\n', out)
        self.assertIn(f'[dry-run] scriverebbe {state}/config.local.toml (mode 600, proprietario '
                      'opsdry-nouser)', out)
        self.assertIn('    |   "autoUpdates": false,', out)
        # #583: the map of the substitutions of the published texts, from the parameters only,
        # devloop's alone (600).
        self.assertIn(f'[dry-run] scriverebbe {state}/redactions.json (mode 600, proprietario '
                      'opsdry-nouser)', out)
        self.assertIn(f'    |     "STATE_DIR": "{state}",\n', out)
        self.assertIn(f'    |     "DEVLOOP_KEY_DIR": "{self.home}/devloop/.ghapps",\n', out)
        self.assertIn('    |     "DEVLOOP_USER": "opsdry-nouser",\n', out)
        # The CLIs are the agent user's (#415).
        self.assertIn("le CLI e i loro login sono dell'utente devloop-agent (#415): "
                      'setup-agent-user.sh', out)
        self.assertNotIn('installare claude', out)
        # #588: the devloop command of the host and the file of the project, root's.
        projects = self.tmp / 'etc-devloop/projects'
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g root {projects}\n', out)
        self.assertIn(f'[dry-run] scriverebbe {projects}/params-_default.env (mode 644, '
                      'proprietario root):', out)
        self.assertIn('    | DEVLOOP_USER=opsdry-nouser\n'
                      f'    | DEVLOOP_CLONE={self.home}/devloop/devloop\n'
                      f'    | DEVLOOP_PATH={self.home}/devloop/.local/bin:/usr/local/bin:/usr/bin:'
                      '/bin\n'
                      f'    | LAUNCHER_CMD=/usr/bin/python3 {self.home}/devloop/devloop/scripts/'
                      'devloop-pinned\n', out)
        self.assertIn(f'[dry-run] scriverebbe {self.tmp}/bin-root/devloop (mode 755, proprietario '
                      'root):', out)
        self.assertIn(f'    | PROJECTS_DIR={projects}\n', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_devloop_registers_the_project_for_the_devloop_command(self):
        # #588: with PROJECT the file of the project has its name and the launcher of the unit,
        # with the state_dir of the project.
        params = self.params(PROJECT='widget', DEVLOOP_USER='opsdry-nouser',
                             AGENT_USER=FAKE_AGENT, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             STATE_DIR='/var/lib/devloop/widget')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        projects = self.tmp / 'etc-devloop/projects'
        clone = self.home / 'devloop/devloop'
        self.assertIn(f'==> Comando devloop: {self.tmp}/bin-root/devloop, progetto widget (#588)',
                      out)
        self.assertIn(f'[dry-run] scriverebbe {projects}/params-widget.env (mode 644, '
                      'proprietario root):', out)
        launcher = (f'/usr/bin/env -C {clone} /usr/bin/python3 {clone}/scripts/devloop-pinned '
                    '--state-dir /var/lib/devloop/widget')
        self.assertIn(f'    | LAUNCHER_CMD={launcher}\n', out)
        self.assertIn(f'    | ExecStart={launcher} run\n', out)
        self.assertIn('per togliere il progetto dal comando devloop: rimuovere '
                      f'{projects}/params-widget.env', out)
        # The timer of the expiry of the maintenance of the host (#705), with its unit.
        self.assertIn('[dry-run] systemctl enable --now devloop-maintenance@widget.timer', out)
        for unit in ('devloop-maintenance@.service', 'devloop-maintenance@.timer'):
            self.assertIn(f'[dry-run] scriverebbe {self.tmp}/systemd/{unit} (mode 644', out)
        self.assertIn(f'    | STATE_PATH=/var/lib/devloop/widget\n', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_devloop_asks_for_the_implementer_key_only_with_its_app(self):
        # #569: the default DEVLOOP_KEYS knows implementer, but its key is a manual step only
        # when the project's overlay declares [apps.implementer]; an explicit DEVLOOP_KEYS of
        # params.env is authoritative.
        overlay = self.home / 'devloop/devloop/.devloop/config.local.toml'
        todo = (f'da fare a mano: copiare la chiave di {PREFIX}implementer in '
                f'{self.home}/devloop/.ghapps')
        optional = (f'la chiave di {PREFIX}implementer serve solo con [apps.implementer] '
                    "nell'overlay: per ora non manca")

        def keys(overlay_text=None, **overrides):
            if overlay_text is None:
                overlay.unlink(missing_ok=True)
            else:
                overlay.parent.mkdir(parents=True, exist_ok=True)
                overlay.write_text(overlay_text)
            params = self.params(DEVLOOP_USER='opsdry-nouser', **overrides)
            done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            section = out[out.index('==> Chiavi delle GitHub App'):out.index('==> Fatto')]
            for role in DEVLOOP_KEYS:
                if 'DEVLOOP_KEYS' not in overrides or role in overrides['DEVLOOP_KEYS']:
                    self.assertIn(f'copiare la chiave di {PREFIX}{role} in', section)
            return section

        # An installation without the app: its key is not asked for.
        for text in (None, 'repo = "brushtyler/devloop"\n[apps.dispatcher]\napp_id = 1\n'):
            with self.subTest(overlay=text):
                section = keys(text)
                self.assertNotIn(todo, section)
                self.assertIn(optional, section)
        # With [apps.implementer] it is.
        declared = '[apps.implementer]\napp_id = 7\nslug = "brushtyler-devloop-implementer"\n'
        section = keys(declared)
        self.assertIn(todo, section)
        self.assertNotIn(optional, section)
        # An explicit DEVLOOP_KEYS decides, with or without the app.
        without = 'dispatcher claude-agent codex-agent agy-agent'
        for text in (None, declared):
            with self.subTest(explicit=without, overlay=text):
                section = keys(text, DEVLOOP_KEYS=shlex.quote(without))
                self.assertNotIn('implementer', section)
                self.assertNotIn(f'{PREFIX}merger', section)
        section = keys(None, DEVLOOP_KEYS=shlex.quote(f'{without} implementer'))
        self.assertIn(todo, section)
        self.assertNotIn(optional, section)

    def test_setup_devloop_dry_run_does_nothing_already_done(self):
        # The state of an installation already in place: a rerun has nothing left to do.
        devloop = self.home / 'devloop'
        clone = devloop / 'devloop'
        state = clone / '.devloop'
        (clone / '.git').mkdir(parents=True)
        state.mkdir(parents=True)
        (state / 'run.log').touch()
        locks = self.tmp / 'locks/repos'
        # The repository is the overlay's since ADR 0006, R6.
        (state / 'config.local.toml').write_text('repo = "brushtyler/devloop"\n'
                                                 f'repo_lock_dir = "{locks}"\n'
                                                 '[merge]\nmode = "off"\n')
        self.lock_dir(locks)
        for name, mode in (('.ghapps', 0o700), ('.claude', 0o700), ('.codex', 0o700),
                           ('.local', 0o755), ('.local/bin', 0o755)):
            (devloop / name).mkdir(exist_ok=True)
            (devloop / name).chmod(mode)
        (devloop / '.claude/settings.json').write_text(
            '{"autoUpdates": false, "env": {"DISABLE_AUTOUPDATER": "1"}}')
        for cli in ('claude', 'codex', 'agy'):
            (devloop / '.local/bin' / cli).write_text('#!/bin/sh\n')
            (devloop / '.local/bin' / cli).chmod(0o755)
        for role in DEVLOOP_KEYS:
            key = devloop / '.ghapps' / f'{PREFIX}{role}.2026-11-18.private-key.pem'
            key.write_text('not a key\n')
            key.chmod(0o600)
        (self.tmp / 'systemd').mkdir()
        (self.tmp / 'systemd/devloop.service').write_text(render('host/devloop.service', {
            'REPO': 'brushtyler/devloop', 'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'STATE_PATH': f'{clone}/.devloop', 'OPS_INSTANCE': '_default',
            'DEVLOOP_PATH': f'{devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin'}))
        failed_unit(self.tmp)
        # The timer of the expiry of the maintenance (#705), enabled.
        wants = self.tmp / 'systemd/timers.target.wants'
        wants.mkdir()
        (wants / 'devloop-maintenance@_default.timer').symlink_to(
            self.tmp / 'systemd/devloop-maintenance@.timer')
        # The devloop command of the host and the file of the project (#588), as written.
        projects = self.tmp / 'etc-devloop/projects'
        projects.mkdir(parents=True)
        (projects / 'params-_default.env').write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': f'{devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin',
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            # #685: the service and the mailbox, for pause and resume.
            'SERVICE_NAME': 'devloop', 'COORDINATION_DIR': str(self.tmp / 'coordination'),
            # #705: the maintenance of the host, with the state_dir and the default parameters.
            'STATE_PATH': f'{clone}/.devloop',
            'MAINTENANCE_TIMEOUT': '7200', 'MAINTENANCE_ACK_TIMEOUT': '300',
            # #748: the roles off, with the users of the roles and the root copy of the
            # parameters; without ROLES_CHECKOUT.
            'SUPERVISOR_USER': FAKE_SUPERVISOR, 'COORDINATOR_USER': FAKE_COORDINATOR,
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib' / 'devloop-role-watchdog'),
            'ROLES_CHECKOUT': ''}))
        (self.tmp / 'bin-root').mkdir()
        (self.tmp / 'bin-root/devloop').write_text(render('host/devloop-command', {
            'DEVLOOP_PROJECTS_DIR': str(projects)}))
        # #497: the host is simulated (fake_host): the user of the tests is devloop's, the agent
        # user and the supervisor are other users, and sudo is sudo-rs or the classic one.
        params = self.params(DEVLOOP_USER=ME, AGENT_USER=FAKE_AGENT,
                             SUPERVISOR_USER=FAKE_SUPERVISOR)
        # The map of the substitutions of the published texts (#583), as it would be written.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        (state / 'redactions.json').write_text(self.redactions(params))
        for sudo in SUDO_FLAVORS:
            self.fake_host(sudo, users=(FAKE_AGENT, FAKE_SUPERVISOR))
            for _ in range(2):
                with self.subTest(sudo):
                    done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                                           str(params))
                    self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                    actions = [line for line in done.stdout.splitlines()
                               if '[dry-run]' in line and 'apt-get' not in line]
                    self.assertEqual(actions, [])
                    self.assertNotIn('da fare a mano', done.stdout)
                    self.assertIn(f"ok: l'utente {ME} esiste", done.stdout)
                    self.assertIn(f'ok: {ME} è nel gruppo {GROUP}', done.stdout)
                    self.assertIn('devloop.service è già aggiornato', done.stdout)
                    self.assertIn('params-_default.env è già aggiornato', done.stdout)
                    self.assertIn('bin-root/devloop è già aggiornato', done.stdout)
                    self.assertIn(f"dell'utente {FAKE_AGENT} (#415)", done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_supervisor_dry_run_prints_the_acl_and_the_sudoers(self):
        (self.home / 'devloop').mkdir(parents=True)
        # #497: the host is simulated (fake_host): the user of the tests is devloop's, the agent
        # user exists, the supervisor does not yet, no ACL on the home of devloop, and sudo is
        # sudo-rs or the classic one.
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER='opsdry-nosup',
                             AGENT_USER=FAKE_AGENT)
        before = self.tree()
        for sudo in SUDO_FLAVORS:
            with self.subTest(sudo):
                self.fake_host(sudo, users=(FAKE_AGENT,))
                self.check_setup_supervisor(params, before)

    def check_setup_supervisor(self, params, before):
        # Imported here, not at the top: a test class in this module's namespace would run here
        # too, twice in the suite.
        from test_ops_runbooks import RoleInstructionsTests
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f"ok: l'utente {ME} e {self.home}/devloop esistono", out)
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {self.home}/supervisor '
                      '--shell /bin/bash opsdry-nosup', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-nosup:--x {self.home}/devloop', out)
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-supervisor (mode 440', out)
        self.assertIn(f'    | Defaults>{ME} always_set_home, secure_path="{self.home}/devloop/'
                      '.local/bin:/usr/local/bin:/usr/bin:/bin"', out)
        self.assertIn(f'    | opsdry-nosup ALL=({ME}) NOPASSWD:', out)
        self.assertIn(f'/usr/bin/python3 {self.home}/devloop/devloop/scripts/devloop-pinned '
                      'tick --dry-run', out)
        self.assertIn('/usr/bin/systemctl restart devloop', out)
        self.assertIn(f'install -d -m 700 -o opsdry-nosup -g opsdry-nosup '
                      f'{self.home}/supervisor/.ghapps', out)
        # #643 (S2): no personal token of gh, the reads too go through the app.
        self.assertNotIn('token fine-grained', out)
        self.assertIn('nessun token personale di gh (#643)', out)
        # #925: the trust of Claude Code in the clone alone, written as the supervisor.
        self.assertIn(f'[dry-run] registrerebbe in {self.home}/supervisor/.claude.json, come '
                      'opsdry-nosup, la fiducia di Claude Code nella sola directory '
                      f'{self.home}/supervisor/devloop\n', out)
        # #949: the persistent instructions and the hook after a compaction.
        copy = re.search(r'install -d -m 755 -o root -g root (\S+)/roles\n', out).group(1)
        RoleInstructionsTests.assert_dry_run(self, out, 'supervisor', 'opsdry-nosup',
                                             self.home / 'supervisor', copy)
        # #1013: the trust of Claude Code in the installed copy of the runbooks too, which the
        # session gets with --add-dir (#1001), so that a restart does not stop on the question
        # of the added directory; only that one besides the clone, and never defaultMode.
        trusted = re.findall(r'\[dry-run\] registrerebbe in (\S+), come (\S+), la fiducia di '
                             r'Claude Code nella sola directory (\S+)\n', out)
        claude_json = f'{self.home}/supervisor/.claude.json'
        self.assertEqual(trusted, [(claude_json, 'opsdry-nosup', f'{self.home}/supervisor/devloop'),
                                   (claude_json, 'opsdry-nosup', f'{copy}/roles')])
        self.assertIn('==> Fiducia di Claude Code nella copia dei runbook dei ruoli (#1013)\n'
                      f'  [dry-run] registrerebbe in {claude_json}', out)
        self.assertNotIn('defaultMode', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_supervisor_gives_the_reading_of_the_state_files_and_the_mailbox(self):
        # #543: the supervisor reads the overlay and the project file through an ACL r--, which
        # the script adds when missing (a file replaced with install loses it), and the mailbox
        # between the roles is made: the group, the supervisor in it, the directories root's,
        # 2770; to-operator/ too, with the same permissions (#663). Not to-coordinator/ of the
        # retired coordinator (#994): neither made, nor corrected when it is still there.
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        files = [state / 'config.local.toml', state / 'project.toml']
        for path in files:
            path.write_text('')
            path.chmod(0o600)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        box = self.tmp / 'coordination'
        dirs = [box] + [box / name / sub
                        for name in ('to-supervisor', 'to-operator')
                        for sub in ('', 'done')]
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertNotIn('to-coordinator', out)
        # #573: the state_dir is 750, and the supervisor traverses it without listing it.
        self.assertIn(f'==> Accesso allo state_dir: ACL u:{FAKE_SUPERVISOR}:--x su {state}\n'
                      f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:--x {state}\n', out)
        for path in files:
            self.assertIn(f'==> Lettura di {path.name}: ACL u:{FAKE_SUPERVISOR}:r-- su {path}\n'
                          f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:r-- {path}\n', out)
        # #683: the stream of the events, devloop's and 750, read-only for the supervisor, its
        # future segments too (the default ACL).
        self.assertIn(f'  [dry-run] install -d -m 750 -o {ME} -g {GROUP} {state}/events\n'
                      f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:r-x\\,d:u:{FAKE_SUPERVISOR}:r-- '
                      f'{state}/events\n', out)
        self.assertIn(f'  ok: il gruppo {GROUP} esiste\n', out)
        self.assertIn(f'  [dry-run] usermod -aG {GROUP} {FAKE_SUPERVISOR}\n', out)
        # The box itself is sticky (#685): a role does not rename rest/ with the pause.
        for path in dirs:
            mode = '3770' if path == box else '2770'
            self.assertIn(f'  [dry-run] install -d -m {mode} -o root -g {GROUP} {path}\n', out)
        # Present, the ACL stays; the directories of the tests are not root's: corrected; the
        # box of before #685, 2770, becomes sticky.
        self.shim('getfacl', 'echo "user::rw-"\n'
                             f'echo "user:{FAKE_SUPERVISOR}:r--\t#effective:r--"\necho "other::---"')
        for path in dirs + [box / 'to-coordinator' / 'done']:
            path.mkdir(parents=True, exist_ok=True)
            path.chmod(0o2770)
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertNotIn('to-coordinator', out)
        self.assertEqual(out.count(f'  ok: ACL presente: user:{FAKE_SUPERVISOR}:r--\n'), 2)
        self.assertNotIn('setfacl -m u:opsdry-supervisor:r--', out)
        # On the state_dir an entry other than --x is reduced to --x (#573).
        self.assertIn(f'  ATTENZIONE: ACL attuale user:{FAKE_SUPERVISOR}:r--: la riduco a --x\n'
                      f'  [dry-run] setfacl -m u:{FAKE_SUPERVISOR}:--x {state}\n', out)
        for path in dirs:
            mode = '3770' if path == box else '2770'
            self.assertIn(f'  [dry-run] chown root:{GROUP} {path}\n'
                          f'  [dry-run] chmod {mode} {path}\n', out)
        # The mailbox of before, one file per destination, is not changed: the script stops.
        shutil.rmtree(box / 'to-supervisor')
        (box / 'to-supervisor').write_text('a message\n')
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'{box}/to-supervisor non è una directory: la casella di prima va '
                      'spostata (ops/host/migrate.md, "Casella fra i ruoli e sveglia del '
                      'coordinatore (#543)")', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_setup_of_each_role_gives_the_reading_of_the_stream_of_its_project(self):
        # #683: the ACLs on the stream that devloop run already writes: the directory (r-x and the
        # default r-- for the new segments) and each file, r--; present, they stay; wider, they
        # are reduced. Per project: the parameters of the project name its state_dir.
        for role, script, user in (('supervisor', 'setup-supervisor.sh', FAKE_SUPERVISOR),):
            with self.subTest(role=role):
                state = self.tmp / f'state-{role}'
                stream = state / 'events'
                stream.mkdir(parents=True, mode=0o750)
                for name in ('events.log', 'events.log.1', 'alive', 'id'):
                    (stream / name).write_text('1\n')
                params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                     AGENT_USER=FAKE_AGENT, STATE_DIR=str(state))
                self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
                done = self.run_script(f'host/{script}', '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'  ok: {stream} esiste (750, {ME})\n'
                              f'  [dry-run] setfacl -m u:{user}:r-x\\,d:u:{user}:r-- {stream}\n',
                              out)
                for name in ('alive', 'events.log', 'events.log.1', 'id'):
                    self.assertIn(f'  [dry-run] setfacl -m u:{user}:r-- {stream / name}\n', out)
                self.shim('getfacl', f'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                                     f'if [ "$last" = {shlex.quote(str(stream))} ]; then\n'
                                     f'  echo "user:{user}:r-x"; echo "default:user:{user}:r--"\n'
                                     f'else echo "user:{user}:rw-"; fi\necho "other::---"')
                done = self.run_script(f'host/{script}', '--dry-run', '--params', str(params))
                out = done.stdout
                self.assertIn(f'  ok: ACL presenti su {stream}: user:{user}:r-x, '
                              f'default:user:{user}:r--\n', out)
                self.assertNotIn(f'r-x\\,d:u:{user}:r-- {stream}', out)
                self.assertEqual(out.count(f'  ATTENZIONE: ACL attuale user:{user}:rw-: la '
                                           'riduco a r--\n'), 4)
                (self.bin / 'getfacl').unlink()
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_supervisor_installs_its_wake_up_and_the_watchdog_of_the_roles(self):
        # #602: the root copy of role-wait.sh, the heartbeats in the mailbox, the template units
        # of the watchdog once per host and, only when the project has the coordinator too, the
        # instance of the project with its user, its ACLs and its timer enabled.
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        overlay = state / 'config.local.toml'
        overlay.write_text('')
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        copy = self.tmp / 'lib/devloop-supervisor'
        systemd = self.tmp / 'systemd'
        units = ('devloop-role-watchdog@.service', 'devloop-role-watchdog@.timer',
                 'devloop-role-watchdog-failed@.service')
        for users in ((FAKE_AGENT, FAKE_SUPERVISOR), (FAKE_AGENT, FAKE_SUPERVISOR,
                                                      FAKE_COORDINATOR)):
            with self.subTest(users=users):
                self.fake_host('classic sudo', users=users)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertIn(f'  [dry-run] install -d -m 2770 -o root -g {GROUP} '
                              f'{self.tmp}/coordination/heartbeat\n', out)
                for name in ('lib.sh', 'host/role-wait.sh'):
                    self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                                  f'{copy}/{name}\n', out)
                self.assertIn(f'[dry-run] install -m 644 -o root -g root {params} '
                              f'{copy}/params.env\n', out)
                for unit in units:
                    self.assertIn(f'scriverebbe {systemd}/{unit} (mode 644, proprietario root)',
                                  out)
                self.assertIn(f'  bash {copy}/host/role-wait.sh --role supervisor\n', out)
                self.assertNotRegex(out, r'@[A-Z_]+@')
        # Without the supervisor turned on: no instance (the user of the retired coordinator
        # counts for nothing, #966).
        self.assertIn('  ok: il progetto non ha ancora ruoli da sorvegliare (nessun '
                      '[roles.supervisor] come tabella): l\'istanza '
                      "devloop-role-watchdog@_default si prepara quando c'è", out)
        self.assertNotIn(FAKE_WATCHDOG, out)
        self.assertNotIn('systemctl enable --now devloop-role-watchdog', out)
        # #707: the cleanup of done/ of the mailboxes runs from the supervisor's copy (#966: an
        # overlay that still declares the coordinator changes nothing).
        prune = systemd / 'devloop-mailbox-prune@_default.service.d/project.conf'
        for unit in ('devloop-mailbox-prune@.service', 'devloop-mailbox-prune@.timer'):
            self.assertIn(f'scriverebbe {systemd}/{unit} (mode 644, proprietario root)', out)
        self.assertIn(f'scriverebbe {prune} (mode 644, proprietario root)', out)
        self.assertIn(f'    | ExecStart=/usr/bin/bash {copy}/host/mailbox.sh --params '
                      f'{copy}/params.env prune\n', out)
        self.assertIn(f'    | ReadWritePaths={self.tmp}/coordination\n', out)
        self.assertIn('  [dry-run] systemctl enable --now devloop-mailbox-prune@_default.timer\n',
                      out)
        self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/host/mailbox.sh '
                      f'{copy}/host/mailbox.sh\n', out)
        overlay.write_text('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        out = done.stdout
        self.assertIn(f'scriverebbe {prune}', out)
        self.assertIn('[dry-run] useradd --system --user-group --no-create-home --home-dir / '
                      f'--shell /usr/sbin/nologin {FAKE_WATCHDOG}\n', out)
        box = self.tmp / 'coordination'
        # #744: in to-operator/ too, where the watchdog writes its notice to the operator.
        for path, perms in ((box, '--x'), (box / 'heartbeat', '--x'),
                            (box / 'to-supervisor', '-wx'), (box / 'to-operator', '-wx')):
            # The directories do not exist in the dry run: the script says to run it again.
            self.assertIn(f'  ATTENZIONE: {path} non esiste o è un link: crearlo, poi rieseguire '
                          'questo script\n', out)
        # No ACL on the box of the retired coordinator, gone since #994.
        self.assertNotIn('to-coordinator', out)
        self.assertNotIn(f'usermod -aG {GROUP} {FAKE_WATCHDOG}', out)
        # With the watchdog, the unit of root that passes its notice to devloop notify (#744).
        self.assertIn(f'scriverebbe {systemd}/devloop-role-watchdog-notify@.service (mode 644, '
                      'proprietario root)', out)
        self.assertIn(f'    | ExecStart={self.tmp}/bin-root/devloop --project %i watchdog alarm '
                      '%S/devloop-role-watchdog/%i\n', out)
        watchdog = self.tmp / 'lib/devloop-role-watchdog'
        for name in ('lib.sh', 'host/role-watchdog.sh'):
            self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                          f'{watchdog}/{name}\n', out)
        for unit in ('devloop-role-watchdog@_default', 'devloop-role-watchdog-failed@_default'):
            self.assertIn(f'scriverebbe {systemd}/{unit}.service.d/project.conf (mode 644', out)
        for line in (f'User={FAKE_WATCHDOG}', f'ReadWritePaths={box}',
                     f'ExecStart=/usr/bin/bash {watchdog}/host/role-watchdog.sh --params '
                     f'{watchdog}/params.env'):
            self.assertIn(f'    | {line}\n', out)
        self.assertIn('  [dry-run] systemctl daemon-reload\n'
                      '  [dry-run] systemctl enable --now devloop-role-watchdog@_default.timer\n',
                      out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_supervisor_installs_the_monitors_of_the_supervisor_alone(self):
        # #751, R1-1: with [roles.supervisor] alone in the overlay, without the coordinator's app
        # nor its user, setup-supervisor.sh prepares the watchdog and the sentinel of the project
        # and publishes the roles turned on; an instance already installed is updated even when
        # no role is turned on any more, so that no copy of before remains.
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        overlay = state / 'config.local.toml'
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT, SENTINEL_USER=FAKE_SENTINEL)
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        systemd = self.tmp / 'systemd'
        watchdog = self.tmp / 'lib/devloop-role-watchdog'
        dropin = systemd / 'devloop-role-watchdog@_default.service.d/project.conf'
        for body, flags in (('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n',
                             'supervisor=on coordinator=off'),
                            ('', 'supervisor=off coordinator=off')):
            with self.subTest(flags=flags):
                overlay.write_text(body)
                if not body:
                    # The instance of before, which the setup updates.
                    dropin.parent.mkdir(parents=True)
                    dropin.write_text('[Service]\n')
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                self.assertNotIn('non ha ancora ruoli da sorvegliare', out)
                self.assertIn(f'[dry-run] scriverebbe {state}/events/roles (mode 640, '
                              f'proprietario {ME}): {flags}\n', out)
                for name in ('lib.sh', 'host/role-watchdog.sh', 'host/role-sentinel.sh'):
                    self.assertIn(f'[dry-run] install -m 644 -o root -g root {OPS}/{name} '
                                  f'{watchdog}/{name}\n', out)
                for user in (FAKE_WATCHDOG, FAKE_SENTINEL):
                    self.assertIn('[dry-run] useradd --system --user-group --no-create-home '
                                  f'--home-dir / --shell /usr/sbin/nologin {user}\n', out)
                self.assertIn(f'scriverebbe {dropin} (mode 644', out)
                self.assertIn('[dry-run] systemctl enable --now '
                              'devloop-role-watchdog@_default.timer\n', out)
                self.assertIn('[dry-run] systemctl enable --now '
                              'devloop-role-sentinel@_default.service\n', out)
                # Without the coordinator, the cleanup of done/ from the supervisor's copy.
                self.assertIn(f'    | ExecStart=/usr/bin/bash {self.tmp}/lib/devloop-supervisor/'
                              'host/mailbox.sh --params ', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_periodic_restart_of_the_roles_is_off_by_default(self):
        # #950: without ROLE_RESTART_HOUR, the default of params.env.example, the setup installs
        # nothing of the periodic restart; with it, the units, the drop-ins with the command and
        # the hour, and the timer enabled and started; without it again, the timer turned off.
        self.assertIn('\n# ROLE_RESTART_HOUR=\n', (OPS / 'params.env.example').read_text())
        state = self.home / 'devloop/devloop/.devloop'
        state.mkdir(parents=True)
        (state / 'config.local.toml').write_text(
            '[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n')
        values = dict(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT,
                      SENTINEL_USER=FAKE_SENTINEL)
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        systemd = self.tmp / 'systemd'

        def setup(**overrides):
            done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                   str(self.params(**values, **overrides)))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout
        out = setup()
        self.assertIn('  ok: riavvio periodico delle sessioni dei ruoli spento (ROLE_RESTART_HOUR '
                      'vuoto, il default; ops/host/migrate.md, "Il riavvio periodico delle '
                      'sessioni dei ruoli (#950)")\n', out)
        self.assertNotIn('devloop-role-restart', out.replace('"Il riavvio periodico', ''))
        out = setup(ROLE_RESTART_HOUR='4')
        self.assertIn(f'scriverebbe {systemd}/devloop-role-restart@.service ', out)
        self.assertIn(f'scriverebbe {systemd}/devloop-role-restart@.timer ', out)
        service = out[out.index('devloop-role-restart@_default.service.d/project.conf'):]
        self.assertIn('    | After=devloop.service\n', service)
        self.assertRegex(service, r'    \| ExecStart=\S+/devloop --project _default role restart '
                                  r'--operator-uid [0-9]+\n')
        timer = out[out.index('devloop-role-restart@_default.timer.d/project.conf'):]
        self.assertIn('    | OnCalendar=*-*-* 4:00:00 UTC\n', timer)
        self.assertIn('[dry-run] systemctl enable --now devloop-role-restart@_default.timer\n',
                      out)
        # Turned off again: the timer a setup of before enabled is disabled and stopped.
        wants = systemd / 'timers.target.wants'
        wants.mkdir(parents=True, exist_ok=True)
        (wants / 'devloop-role-restart@_default.timer').symlink_to(
            systemd / 'devloop-role-restart@.timer')
        out = setup()
        self.assertIn('[dry-run] systemctl disable --now devloop-role-restart@_default.timer\n',
                      out)
        self.assertNotIn('enable --now devloop-role-restart', out)
        # An hour that is not one is refused before any change.
        for hour in ('24', '4:30', 'x'):
            with self.subTest(hour=hour):
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(self.params(**values, ROLE_RESTART_HOUR=hour)))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("ROLE_RESTART_HOUR è vuoto (riavvio periodico spento) o un'ora UTC "
                              f"da 0 a 23: '{hour}'", done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_parameters_of_the_retired_coordinator_are_read_no_more(self):
        # #994 (ADR 0013, step 5): COORDINATOR_USER, COORDINATOR_OPS_DIR,
        # COORDINATOR_WAIT_PERIOD and EVENTS_STALE_AFTER have no default and no check any more:
        # what an old params.env still writes for them changes nothing, and no script names them.
        names = ('COORDINATOR_USER', 'COORDINATOR_OPS_DIR', 'COORDINATOR_WAIT_PERIOD',
                 'EVENTS_STALE_AFTER')
        done = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; ops_check_host_users() {{ :; }}; '
                         'PARAMS_FILE=$1; shift; ops_load_params; '
                         'for name; do printf "%s=%s\\n" "$name" "${!name-unset}"; done',
             '_', str(self.params()), *names],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout, ''.join(f'{name}=unset\n' for name in names))
        old = {'COORDINATOR_OPS_DIR': str(self.home / 'devloop/ops'), 'COORDINATOR_USER': ME,
               'COORDINATOR_WAIT_PERIOD': 'x', 'EVENTS_STALE_AFTER': '0'}
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params',
                               str(self.params(**old)))
        out = done.stdout + done.stderr
        for name in ('COORDINATOR_OPS_DIR', 'COORDINATOR_WAIT_PERIOD', 'EVENTS_STALE_AFTER'):
            self.assertNotIn(name, out)
        # The devloop command, which the dry run shows whole, still accepts the line in a file
        # of before; the project file it reads has it no more.
        self.assertNotRegex(out, r'(?m)^    \| COORDINATOR_USER=')
        self.assertNotIn('coordinat', render('host/devloop-command-project', {}))
        self.assertEqual(self.mutating_calls(), [])

    def test_a_sudoers_of_the_retired_coordinator_gives_no_role(self):
        # #530, #966: a sudoers of a coordinator left on the host gives no role to its users
        # (the section of migrate.md of #938 removes it).
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir()
        (sudoers / 'devloop-coordinator-gadget').write_text(
            'Defaults>devloop-gadget always_set_home\n\n'
            'coordinator ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        params = self.params(DEVLOOP_USER='devloop-gadget')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertNotIn('è già l\'utente', done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_users_of_the_roles_are_shared_only_within_a_set_of_apps(self):
        # #643 (S1): the supervisor has one user per set of apps. The user of the role of
        # another project of the host is accepted only in the same role and with the same
        # app_id of the role's app in the two overlays; another app_id stops every script, dry
        # runs included.
        sudoers = self.tmp / 'sudoers.d'
        sudoers.mkdir()
        (sudoers / 'devloop-supervisor-gadget').write_text(
            'supervisor-acme ALL=(devloop-gadget) NOPASSWD: \\\n    /usr/bin/true\n')
        gadget = self.tmp / 'state-gadget'
        gadget.mkdir()
        dropin = self.tmp / 'systemd/devloop@gadget.service.d/project.conf'
        dropin.parent.mkdir(parents=True)
        dropin.write_text('[Service]\nUser=devloop-gadget\nGroup=devloop-gadget\n'
                          f'StandardOutput=append:{gadget}/run.log\n')
        state = self.home / 'devloop/widget/.devloop'
        state.mkdir(parents=True)

        def apps(supervisor):
            return f'[apps.supervisor]\napp_id = {supervisor}\nslug = "acme-supervisor"\n'

        (gadget / 'config.local.toml').write_text(apps(11))
        params = self.params(APP_PREFIX='acme-', SUPERVISOR_USER='',
                             PROJECT='widget', REPO='acme/widget',
                             SERVICE_NAME='', SUDOERS_FILE=str(sudoers / 'devloop-supervisor-w'),
                             AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-w'))
        # The default users are the set's: APP_SET is APP_PREFIX without its last '-'.
        self.assertEqual(self.resolved(params, 'SUPERVISOR_USER', 'SUPERVISOR_KEY_DIR',
                                       'COORDINATION_GROUP'),
                         {'SUPERVISOR_USER': 'supervisor-acme',
                          'SUPERVISOR_KEY_DIR': f'{self.home}/supervisor/.ghapps',
                          'COORDINATION_GROUP': GROUP})
        # The same set: accepted.
        (state / 'config.local.toml').write_text(apps(11))
        for script in ('host/setup-supervisor.sh',):
            with self.subTest(script=script):
                done = self.run_script(script, '--dry-run', '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('è già l\'utente', done.stdout + done.stderr)
        # Another set: refused, even in a dry run, naming the two app_ids.
        for overlay, role, var, ids in ((apps(21), 'supervisor', 'SUPERVISOR_USER', (11, 21)),):
            with self.subTest(role=role):
                (state / 'config.local.toml').write_text(overlay)
                done = self.run_script(f'host/setup-{role}.sh', '--dry-run', '--params',
                                       str(params))
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"{var} '{role}-acme' è già l'utente {role} di un'altra "
                              "installazione di devloop dell'host "
                              f"({sudoers}/devloop-{role}-gadget), di un altro insieme di app: "
                              f'app_id {ids[0]} in [apps.{role}] del suo overlay, {ids[1]} in '
                              'quello di questo progetto', done.stderr)
        # A user of a role is never shared in another role, whatever the set.
        (state / 'config.local.toml').write_text(apps(11))
        params = self.params(APP_PREFIX='acme-', SUPERVISOR_USER='devloop-gadget',
                             PROJECT='widget', REPO='acme/widget', SERVICE_NAME='',
                             SUDOERS_FILE=str(sudoers / 'devloop-supervisor-w'),
                             AGENT_SUDOERS_FILE=str(sudoers / 'devloop-agent-w'))
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("SUPERVISOR_USER 'devloop-gadget' è già l'utente devloop di un'altra "
                      'installazione', done.stderr)
        self.assertIn('si condivide solo nello stesso ruolo', done.stderr)
        # A name of the set that does not fit a user is refused, with the parameter to write.
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(
            self.project_params(APP_PREFIX='a-very-long-prefix-of-apps-')))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('APP_SET, il nome dell\'insieme di app', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_dry_run_prints_the_user_the_acls_and_the_sudoers(self):
        # #415: the agent user traverses the home of devloop and state_dir, writes only in the
        # worktrees and in the directories of its turns and tests, never in .git, and has no
        # access to any other entry of state_dir.
        devloop = self.home / 'devloop'
        state = devloop / 'devloop/.devloop'
        (state / 'logs').mkdir(parents=True)
        (state / 'turn-journal.jsonl').write_text('')
        (state / 'config.local.toml').write_text('[merge]\nmode = "off"\n')
        git_worktrees = devloop / 'devloop/.git/worktrees'
        git_worktrees.mkdir(parents=True)
        # The ACL an earlier version gave the agent user on .git/worktrees, nothing elsewhere.
        self.shim('getfacl', f'for a in "$@"; do last=$a; done\n'
                             f'if [ "$last" = "{git_worktrees}" ]; then '
                             f'echo "default:user:opsdry-noagent:rwx"; fi')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        before = self.tree()
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        agent = self.home / 'agent'
        self.assertIn(f'[dry-run] useradd --create-home --home-dir {agent} --shell /bin/bash '
                      'opsdry-noagent', out)
        # #438: the home root's and sticky, ~/.local root's; #517: the directories of the CLIs
        # root's, of the agent user's group and sticky, as the home; the sessions the agent
        # user's.
        self.assertIn(f'[dry-run] install -d -m 1770 -o root -g opsdry-noagent {agent}\n', out)
        for name in agentuser.CLI_DIRS:
            self.assertIn(f'[dry-run] install -d -m 1770 -o root -g opsdry-noagent '
                          f'{agent}/{name}\n', out)
        for name in ('.local', '.local/bin'):
            self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                          f'{agent}/{name}\n', out)
        self.assertNotIn(f'-m 755 -o root -g root {agent}/.claude\n', out)
        # #517: each sealed entry that does not exist is a placeholder of root: a file when
        # its name has a suffix ({} for a JSON file), a directory otherwise.
        for name in agentuser.CLI_SEALED[:-1]:  # .local: created above
            if name.endswith('.json'):
                line = f'install -m 644 -o root -g opsdry-noagent {OPS}/host/placeholder.json'
            elif agentuser.placeholder_is_file(name):
                line = 'install -m 644 -o root -g opsdry-noagent /dev/null'
            else:
                line = 'install -d -m 755 -o root -g opsdry-noagent'
            self.assertIn(f'[dry-run] {line} {agent}/{name}\n', out)
        self.assertEqual(json.loads((OPS / 'host/placeholder.json').read_text()), {})
        self.assertIn(f'[dry-run] install -d -m 750 -o opsdry-noagent -g opsdry-noagent '
                      f'{agent}/.claude/projects', out)
        self.assertIn(f'scriverebbe {agent}/.claude/settings.json (mode 644, proprietario root)',
                      out)
        self.assertNotIn('Directory delle CLI aperte', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:--x {devloop}\n', out)
        # `run` prints each argument as printf %q does: a comma is escaped.
        self.assertIn(f'[dry-run] setfacl -m u:{ME}:r-x\\,d:u:{ME}:r-x\\,d:u:opsdry-noagent:rwx '
                      f'{agent}/.claude/projects', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:--x\\,d:u:opsdry-noagent:--- '
                      f'{state}\n', out)
        # The agent user enters the directories that hold the worktrees and the directories of
        # the turns and of the tests without writing them (1/codex/R1-2), and writes in what
        # is created there; the shared directory and the schemas are read-only.
        container = f'u:opsdry-noagent:r-x\\,d:u:opsdry-noagent:rwx\\,d:u:{ME}:rwx'
        shared = state / 'agent-shared'
        for path in (state / 'worktrees', shared / 'turns', shared / 'tmp'):
            self.assertIn(f'[dry-run] setfacl -m {container} {path}\n', out)
        for path in (shared, shared / 'schemas'):
            self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:r-x\\,d:u:opsdry-noagent:r-x '
                          f'{path}\n', out)
        self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:rwx\\,d:u:opsdry-noagent:rwx'
                      f'\\,d:u:{ME}:rwx {shared}/gh-config\n', out)
        # Write access to an existing directory of devloop: the empty gh config only.
        self.assertEqual(re.findall(r'setfacl -m u:opsdry-noagent:rwx\S* (\S+)', out),
                         [f'{shared}/gh-config'])
        # The git metadata: the ACL of an earlier version is removed (1/codex/R1-1).
        self.assertIn(f'[dry-run] setfacl -R -b {git_worktrees}\n', out)
        for name in ('logs', 'turn-journal.jsonl', 'config.local.toml'):
            self.assertIn(f'[dry-run] setfacl -m u:opsdry-noagent:--- {state / name}\n', out)
        self.assertNotIn(f'u:opsdry-noagent:--- {state / "worktrees"}', out)
        self.assertIn(f'scriverebbe {self.tmp}/sudoers.d/devloop-agent (mode 440', out)
        self.assertIn(f'    | {ME} ALL=(opsdry-noagent) NOPASSWD:SETENV: \\', out)
        self.assertIn(f'    |     {agent}/.local/bin/claude, \\', out)
        self.assertIn('da fare a mano: con --unseal, installare claude come opsdry-noagent', out)
        self.assertIn('da fare a mano: impostare [agent_user] name = "opsdry-noagent"', out)
        self.assertNotRegex(out, r'@[A-Z_]+@')
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.tree(), before)

    def test_setup_agent_user_seals_the_root_of_the_home(self):
        # #792 (ADR 0011, D6): the files of the shell and of start-up become root's, with a
        # placeholder of their type where missing; an entry not in the lists is reported, not
        # removed.
        agent = self.home / 'agent'
        agent.mkdir(parents=True)
        (agent / '.bashrc').write_text('# skel\n')
        (agent / '.claude.json').write_text('{}\n')
        (agent / '.cache').mkdir()
        (agent / '.zsh_plugins').mkdir()
        (agent / '.npm').write_text('not a directory\n')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {agent}/.bashrc\n', out)
        self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {agent}/.bashrc\n', out)
        self.assertNotIn(f'/dev/null {agent}/.bashrc\n', out)
        for name, kind in agent_home_sealed():
            if name == '.bashrc':
                continue
            line = ('install -m 644 -o root -g opsdry-noagent /dev/null' if kind == 'f'
                    else 'install -d -m 755 -o root -g opsdry-noagent')
            self.assertIn(f'[dry-run] {line} {agent}/{name}\n', out)
        # Dotted names without a suffix are files all the same: the type is the list's.
        self.assertIn(f'/dev/null {agent}/.profile\n', out)
        self.assertIn(f'install -d -m 755 -o root -g opsdry-noagent {agent}/.config\n', out)
        step = '==> Voci della radice di'
        section = out[out.index(step):out.index('\n==> ', out.index(step) + 1)]
        self.assertIn(f'da fare a mano: {agent}/.zsh_plugins non è nella lista '
                      'AGENT_HOME_ALLOWED', section)
        self.assertIn(f'da fare a mano: {agent}/.npm è di tipo f, che la lista '
                      'AGENT_HOME_ALLOWED non ammette per quel nome', section)
        command = next(line for line in section.splitlines() if 'rm -rf --' in line)
        self.assertIn(': sudo -u opsdry-noagent rm -rf -- ', command)
        self.assertEqual(sorted(command.split(' rm -rf -- ')[1].split()),
                         [f'{agent}/.npm', f'{agent}/.zsh_plugins'])
        section = section.replace(command, '')
        for name in ('.claude.json', '.cache', '.bashrc', '.claude ', '.local'):
            self.assertNotIn(f'{agent}/{name}', section)
        self.assertTrue((agent / '.zsh_plugins').exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_denies_cron_and_at_and_the_linger(self):
        # #792 (ADR 0011, D7): the agent user in cron.deny, created if missing, and in at.deny
        # when it exists (without either file at admits root only); a cron.allow or at.allow
        # that names it, and its jobs in the queues, are reported; the linger is turned off.
        etc = self.host_root / 'etc'
        etc.mkdir(parents=True)
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def section():
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            step = '==> cron, at e linger di opsdry-noagent (ADR 0011, D7, #792)\n'
            return out[out.index(step):out.index('\n==> ', out.index(step) + 1)]
        out = section()
        deny = etc / 'cron.deny'
        self.assertIn(f'  [dry-run] install -m 644 -o root -g root /dev/null {deny}\n', out)
        self.assertRegex(out, rf'  \[dry-run\] sh -c .+ _ opsdry-noagent {re.escape(str(deny))}\n')
        self.assertIn('  ok: né /etc/at.allow né /etc/at.deny: at ammette solo root\n', out)
        self.assertIn('  ok: nessun lavoro di opsdry-noagent nelle code di cron e at\n', out)
        self.assertIn('  ok: opsdry-noagent senza linger\n', out)
        # Already in cron.deny; at.deny without it, which gets it without being created.
        deny.write_text('daemon\nopsdry-noagent\n')
        (etc / 'at.deny').write_text('daemon')
        out = section()
        self.assertIn('  ok: /etc/cron.deny nomina opsdry-noagent\n', out)
        self.assertNotIn('install -m 644', out)
        self.assertRegex(out, rf'  \[dry-run\] sh -c .+ _ opsdry-noagent '
                              rf'{re.escape(str(etc / "at.deny"))}\n')
        # The command, run, adds the user on a line of its own, even after a last line without
        # a newline.
        line = next(line for line in out.splitlines() if ' sh -c ' in line)
        subprocess.run(shlex.split(line.split('[dry-run] ', 1)[1]), check=True)
        self.assertEqual((etc / 'at.deny').read_text(), 'daemon\nopsdry-noagent\n')
        out = section()
        self.assertIn('  ok: /etc/at.deny nomina opsdry-noagent\n', out)
        self.assertNotIn('sh -c', out)
        # 1/codex-reviewer/R1-1: a line with the name between spaces or tabs does not deny it
        # for cron and at, which compare the whole line: the script adds a line that does.
        (etc / 'at.deny').write_text(' opsdry-noagent \n\topsdry-noagent\n')
        out = section()
        self.assertNotIn('ok: /etc/at.deny nomina', out)
        line = next(line for line in out.splitlines() if ' sh -c ' in line)
        subprocess.run(shlex.split(line.split('[dry-run] ', 1)[1]), check=True)
        self.assertEqual((etc / 'at.deny').read_text(),
                         ' opsdry-noagent \n\topsdry-noagent\nopsdry-noagent\n')
        out = section()
        self.assertIn('  ok: /etc/at.deny nomina opsdry-noagent\n', out)
        # The allow files are the operator's.
        (etc / 'cron.allow').write_text('opsdry-noagent\n')
        (etc / 'at.allow').write_text('daemon\n')
        out = section()
        self.assertIn('  da fare a mano: /etc/cron.allow nomina opsdry-noagent: toglierlo a mano, '
                      'perché non possa usare cron\n', out)
        self.assertIn('  ok: /etc/at.allow non nomina opsdry-noagent: non può usare at\n', out)
        self.assertNotIn('sh -c', out)
        # A crontab in the queue and the linger.
        (self.host_root / 'var/spool/cron/crontabs').mkdir(parents=True)
        (self.host_root / 'var/spool/cron/crontabs/opsdry-noagent').write_text('@yearly true\n')
        (self.host_root / 'var/lib/systemd/linger').mkdir(parents=True)
        (self.host_root / 'var/lib/systemd/linger/opsdry-noagent').touch()
        out = section()
        self.assertIn('  da fare a mano: lavori di opsdry-noagent in coda: '
                      '/var/spool/cron/crontabs/opsdry-noagent; toglierli a loop fermo '
                      '(crontab -r -u opsdry-noagent per la crontab, atq e atrm per i lavori di '
                      'at)\n', out)
        self.assertIn('  [dry-run] loginctl disable-linger opsdry-noagent\n', out)
        self.assertTrue((self.host_root / 'var/spool/cron/crontabs/opsdry-noagent').exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_the_shell_knows_the_entries_at_the_root_of_the_home(self):
        # #792: agent_home_entry_known of ops/lib.sh, for setup-agent-user.sh and check-host.sh.
        cases = [('.claude', 'd', 0), ('.local', 'd', 0), ('.bashrc', 'f', 0),
                 ('.bashrc', 'l', 0), ('.config', 'd', 0), ('.claude.json', 'f', 0),
                 ('.claude.json.tmp.42.1', 'f', 0), ('.claude.json.lock', 'd', 0),
                 ('.cache', 'd', 0), ('.npm', 'd', 0), ('.bash_history', 'f', 0),
                 ('.zsh_plugins', 'd', 1), ('.npmrc.bak', 'f', 1), ('.gnupg', 'd', 1),
                 ('.claude.jsonx', 'f', 1), ('.cache', 'f', 2), ('.claude.json', 'l', 2),
                 ('.npm', 'l', 2)]
        for name, kind, expected in cases:
            with self.subTest(name=name, kind=kind):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_home_entry_known "$@"; '
                                 'echo $?', '_', name, kind],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                # 1/codex-reviewer/R1-2: devloop, before each turn, admits the same entries
                # (the owner of the sealed ones, here root, is checked by both apart).
                problems = agentuser.home_entry_problems('/h', f'{kind}:0:{name}'.encode())
                self.assertEqual(bool(problems), expected != 0, problems)

    def test_the_lists_of_the_home_are_those_of_devloop(self):
        # 1/codex-reviewer/R1-2: the lists of ops/lib.sh, for setup-agent-user.sh and
        # check-host.sh, are those devloop checks before each turn.
        allowed = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; printf "%s\\n" "${{AGENT_HOME_ALLOWED[@]}}"'],
            capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(agent_home_sealed(), list(agentuser.HOME_SEALED))
        self.assertEqual(allowed, [f'{pattern}:{types}'
                                   for pattern, types in agentuser.HOME_ALLOWED])

    def test_setup_agent_user_makes_the_files_of_the_clis_roots(self):
        # #438: what carries instructions, configuration or binaries becomes root's and not
        # writable; the rest (credentials, sessions, caches, logs) stays the agent user's.
        agent = self.home / 'agent'
        for name in ('.claude/CLAUDE.md', '.claude/.credentials.json', '.codex/config.toml',
                     '.local/bin/claude'):
            (agent / name).parent.mkdir(parents=True, exist_ok=True)
            (agent / name).write_text('x\n')
        (agent / '.claude/skills').mkdir()
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        # Root's, of the agent user's group, which reads them but cannot write them.
        for name in ('.claude/CLAUDE.md', '.claude/skills', '.codex/config.toml', '.local'):
            self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {agent}/{name}\n', out)
            self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {agent}/{name}\n', out)
        # #517: what does not exist becomes a placeholder of root, which the agent user cannot
        # create, rename nor remove in the sticky directories of the CLIs.
        self.assertIn(f'[dry-run] install -m 644 -o root -g opsdry-noagent /dev/null '
                      f'{agent}/.codex/AGENTS.md\n', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                      f'{agent}/.claude/rules\n', out)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                      f'{agent}/.codex/plugins\n', out)
        self.assertNotIn(f'install -m 644 -o root -g opsdry-noagent /dev/null '
                         f'{agent}/.claude/CLAUDE.md', out)  # it exists: sealed as it is
        self.assertNotIn('.credentials.json', out)
        self.assertNotIn(' porta a ', out)
        # --unseal gives the directories of the CLIs back, and says devloop will not start.
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--unseal', '--params',
                               str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        for name in ('.claude', '.codex', '.local'):
            self.assertIn(f'[dry-run] chown -hR opsdry-noagent:opsdry-noagent {agent}/{name}\n',
                          out)
        self.assertNotIn('chown -hR root:root', out)
        self.assertIn('devloop non parte finché non si riesegue lo script senza --unseal', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_leaves_the_local_directory_as_it_left_it(self):
        # #680: a second run without --unseal finds ~/.local and ~/.local/bin as the first left
        # them, root's, of the agent user's group, 755: it changes neither their owner nor their
        # mode. A fake stat and find show them, and what ~/.local holds, so.
        self.fake_host('classic sudo', users=(FAKE_AGENT,))
        agent = self.home / 'agent'
        local = agent / '.local'
        (local / 'bin').mkdir(parents=True)
        paths = '|'.join(shlex.quote(str(p)) for p in (local, local / 'bin'))
        self.shim('stat', f'''if [ "$1" = -c ] && [ $# -eq 3 ]; then
    case "$3" in {paths})
        printf '%s\\n' "$2" | sed 's/%a/755/g; s/%U/root/g; s/%G/{FAKE_AGENT}/g'; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        # unsealed of the script: nothing in ~/.local that is not root's and of the group, or
        # that the group cannot read.
        find = shutil.which('find') or '/usr/bin/find'
        self.shim('find', f'''case "$1" in {shlex.quote(str(local))}) exit 0 ;; esac
exec {shlex.quote(find)} "$@"''')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'ok: {local}: 755, root:{FAKE_AGENT}', out)
        self.assertIn(f'ok: {local / "bin"}: 755, root:{FAKE_AGENT}', out)
        self.assertIn(f'ok: {local}: di root, leggibile da {FAKE_AGENT}, non scrivibile', out)
        self.assertEqual([line for line in out.splitlines()
                          if re.match(r'\[dry-run\] (chown|chmod|install)\b', line)
                          and str(local) in line], [])

    def test_setup_agent_user_seals_the_configuration_of_agy(self):
        # #517: ~/.gemini/config, 700 of the agent user on the host, holds the plugins agy
        # enables and the MCP servers it loads: it becomes a directory of the CLIs, root's and
        # sticky, with config.json, mcp_config.json and projects root's; .migrated stays.
        agent = self.home / 'agent'
        config_dir = agent / '.gemini/config'
        (config_dir / 'projects').mkdir(parents=True)
        config_dir.chmod(0o700)
        (config_dir / 'config.json').write_text('{"plugins": {"swarm": {"enabled": true}}}\n')
        (config_dir / 'mcp_config.json').write_text('{}\n')
        (config_dir / 'projects/default-cli-project.json').write_text('{}\n')
        (config_dir / '.migrated').write_text('')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'[dry-run] chown root:opsdry-noagent {config_dir}\n', out)
        self.assertIn(f'[dry-run] chmod 1770 {config_dir}\n', out)
        for name in ('config.json', 'mcp_config.json', 'projects'):
            self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {config_dir}/{name}\n', out)
            self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {config_dir}/{name}\n', out)
        self.assertNotIn(f'{config_dir}/.migrated', out)
        self.assertNotIn(f'{config_dir}/config.json non è nella lista', out)
        # Missing, each one is a placeholder of root.
        for path in (config_dir / 'config.json', config_dir / 'mcp_config.json',
                     config_dir / 'projects/default-cli-project.json'):
            path.unlink()
        (config_dir / 'projects').rmdir()
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for name in ('config.json', 'mcp_config.json'):
            self.assertIn(f'[dry-run] install -m 644 -o root -g opsdry-noagent '
                          f'{OPS}/host/placeholder.json {config_dir}/{name}\n', done.stdout)
        self.assertIn(f'[dry-run] install -d -m 755 -o root -g opsdry-noagent '
                      f'{config_dir}/projects\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_turns_the_memories_of_codex_off(self):
        # Request of the operator on PR #523: the sealed ~/.codex/config.toml sets
        # [features] memories = false in so many words; the script adds the line that is
        # missing, and changes none that is there.
        agent = self.home / 'agent'
        config = agent / '.codex/config.toml'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def written(before):
            if before is None:
                config.unlink(missing_ok=True)
            else:
                config.parent.mkdir(parents=True, exist_ok=True)
                config.write_text(before)
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            head = f'  [dry-run] scriverebbe {config} (mode '
            if head not in out:
                return out, None
            lines = out.split(head, 1)[1].splitlines()[1:]
            content = ''.join(line[6:] + '\n' for line in
                              itertools.takewhile(lambda l: l.startswith('    | '), lines))
            self.assertEqual(config.read_text() if before is not None else None, before)
            return out, content
        # Missing: the placeholder of root gets the line.
        out, content = written(None)
        self.assertIn(f'[dry-run] install -m 644 -o root -g opsdry-noagent /dev/null {config}\n',
                      out)
        self.assertIn(f'scriverebbe {config} (mode 644, proprietario root):', out)
        self.assertEqual(content, '[features]\nmemories = false\n')
        # Without [features]: a new table at the end.
        out, content = written('model = "gpt-5"\n')
        self.assertEqual(content, 'model = "gpt-5"\n\n[features]\nmemories = false\n')
        # With [features]: the line in it.
        out, content = written('model = "gpt-5"\n[features] # on\nshell_tool = true\n'
                               '[tui]\nx = 1\n')
        self.assertEqual(content, 'model = "gpt-5"\n[features] # on\nmemories = false\n'
                                  'shell_tool = true\n[tui]\nx = 1\n')
        # Already there: nothing to write.
        out, content = written('[features]\nmemories = false\n')
        self.assertIsNone(content)
        self.assertIn(f'ok: {config} imposta [features] memories = false', out)
        # Another value, or a table the line cannot be added to: reported, never changed.
        for before, why in (('[features]\nmemories = true\n', 'imposta [features] memories = true'),
                            ('features = { shell_tool = true }\n',
                             'non imposta [features] memories = false, e la riga non si '
                             'aggiunge da sola')):
            with self.subTest(before=before):
                out, content = written(before)
                self.assertIsNone(content)
                self.assertIn(f'da fare a mano: {config} {why}', out)
        # A link: what it leads to is set by hand.
        config.unlink()
        config.symlink_to(self.tmp / 'elsewhere.toml')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'da fare a mano: {config} è un link: impostare a mano [features] '
                      'memories = false', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_narrows_the_trusted_workspaces_of_agy(self):
        # #572: the sealed settings.json of agy trusts at most the directory of the worktrees
        # of the state_dir; a value already narrower is not touched.
        agent = self.home / 'agent'
        settings = agent / '.gemini/antigravity-cli/settings.json'
        worktrees = self.home / 'devloop/devloop/.devloop/worktrees'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def written(before):
            if before is None:
                settings.unlink(missing_ok=True)
            else:
                settings.parent.mkdir(parents=True, exist_ok=True)
                settings.write_text(before)
                settings.chmod(0o640)
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            out = done.stdout
            head = f'  [dry-run] scriverebbe {settings} (mode '
            if head not in out:
                return out, None
            lines = out.split(head, 1)[1].splitlines()[1:]
            content = ''.join(line[6:] + '\n' for line in
                              itertools.takewhile(lambda l: l.startswith('    | '), lines))
            self.assertEqual(settings.read_text() if before is not None else None, before)
            return out, json.loads(content)
        # Wider than the worktrees, as on devloop's host: only the worktrees, the rest kept.
        out, data = written(json.dumps({'model': 'm (high)', 'trustedWorkspaces': [
            '/home/devloop/devloop', '/home/devloop', f'{worktrees}/issue-1']}))
        self.assertIn(f'scriverebbe {settings} (mode 640, proprietario root):', out)
        self.assertEqual(data, {'model': 'm (high)', 'trustedWorkspaces': [str(worktrees)]})
        # Missing, or the placeholder {}: the worktrees.
        for before in (None, '{}\n'):
            with self.subTest(before=before):
                out, data = written(before)
                self.assertEqual(data, {'trustedWorkspaces': [str(worktrees)]})
        # Already narrower: untouched.
        for value in ([str(worktrees)], [f'{worktrees}/issue-1/'], []):
            with self.subTest(value=value):
                out, data = written(json.dumps({'trustedWorkspaces': value}))
                self.assertIsNone(data)
                self.assertIn(f'ok: {settings}: trustedWorkspaces non nomina nulla fuori da '
                              f'{worktrees}', out)
        # Under the worktrees as written, but a link that leads outside the state_dir or to a
        # home: not narrower, so the worktrees take its place.
        worktrees.mkdir(parents=True, exist_ok=True)
        (self.tmp / 'outside').mkdir(exist_ok=True)
        (worktrees / 'outside').symlink_to(self.tmp / 'outside')
        (worktrees / 'home').symlink_to(self.home / 'devloop')
        try:
            for entry in ('outside', 'outside/sub', 'home'):
                with self.subTest(entry=entry):
                    out, data = written(json.dumps({'trustedWorkspaces': [
                        f'{worktrees}/issue-1', f'{worktrees}/{entry}']}))
                    self.assertEqual(data, {'trustedWorkspaces': [str(worktrees)]})
        finally:
            (worktrees / 'outside').unlink()
            (worktrees / 'home').unlink()
        # Not JSON, or not a list of paths: reported, never changed.
        for before, why in (('{', 'non è un JSON valido'),
                            ('{"trustedWorkspaces": "/home"}',
                             'imposta trustedWorkspaces a un valore che non è una lista di '
                             'percorsi')):
            with self.subTest(before=before):
                out, data = written(before)
                self.assertIsNone(data)
                self.assertIn(f'da fare a mano: {settings} {why}', out)
        # A link: what it leads to is set by hand.
        settings.unlink()
        settings.symlink_to(self.tmp / 'elsewhere.json')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'da fare a mano: {settings} è un link: impostare a mano trustedWorkspaces '
                      f'al più a ["{worktrees}"]', done.stdout)
        # --unseal leaves the sealed files alone.
        settings.unlink()
        settings.write_text('{"trustedWorkspaces": ["/home"]}')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--unseal', '--params',
                               str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('trustedWorkspaces', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_reports_the_daemon_codex_leaves_running(self):
        # #572: codex's interactive login leaves `codex app-server` running and entries not in
        # the list; the script reports the processes of the agent user and prints the commands
        # to stop them and to remove the entries, running neither. The list is not widened.
        agent = self.home / 'agent'
        codex = agent / '.codex'
        codex.mkdir(parents=True)
        for name in ('app-server-control', '.tmp'):
            (codex / name).mkdir()
        for name in ('version.json', 'app-server-daemon', 'tui-thread-reference-capabilities'):
            (codex / name).write_text('x\n')
        for name in ('app-server-control', 'app-server-daemon', 'version.json', '.tmp',
                     'tui-thread-reference-capabilities'):
            self.assertNotIn(f'.codex/{name}', [entry for entry, _ in agentuser.CLI_ALLOWED])
        self.shim('pgrep', '[ "$*" = "-l -u opsdry-noagent" ] || exit 2\n'
                           'echo "4242 codex"\necho "4243 node"')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn('da fare a mano: processi attivi di opsdry-noagent: 4242 codex, 4243 node '
                      '(il login di codex lascia acceso il demone codex app-server): fermarli, a '
                      'loop fermo, con: sudo kill 4242 4243; poi togliere le voci segnalate qui '
                      'sotto e rieseguire lo script', out)
        removal = [line for line in out.splitlines() if 'rm -rf --' in line]
        self.assertEqual(len(removal), 1, out)
        self.assertTrue(removal[0].startswith(
            '  da fare a mano: per togliere queste voci come opsdry-noagent, a loop fermo e dopo '
            "aver fermato i suoi processi: sudo -u opsdry-noagent rm -rf -- "), removal[0])
        paths = shlex.split(removal[0].split(' rm -rf -- ', 1)[1])
        self.assertEqual(sorted(paths), sorted(
            f'{codex}/{name}' for name in ('app-server-control', 'app-server-daemon',
                                           'version.json', '.tmp',
                                           'tui-thread-reference-capabilities')))
        # The processes are reported before the entries, which go after the daemon stops.
        self.assertLess(out.index('processi attivi'), out.index(' rm -rf -- '))
        self.assertEqual(self.mutating_calls(), [])
        # No process, no entry: nothing to do.
        self.shim('pgrep', 'exit 1')
        for name in ('app-server-control', '.tmp'):
            (codex / name).rmdir()
        for name in ('version.json', 'app-server-daemon', 'tui-thread-reference-capabilities'):
            (codex / name).unlink()
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('ok: nessun processo di opsdry-noagent attivo', done.stdout)
        self.assertIn('ok: le directory delle CLI contengono solo voci della lista', done.stdout)
        self.assertNotIn('rm -rf', done.stdout)
        # With --unseal the processes are not checked: the logins are still running.
        self.shim('pgrep', 'echo "4242 codex"')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--unseal', '--params',
                               str(params))
        self.assertNotIn('processi attivi', done.stdout)

    def test_setup_agent_user_reports_the_missing_system_skills_of_codex(self):
        # #743: `codex login` does not create ~/.codex/skills/.system, codex creates it at its
        # first real run; once ~/.codex/skills is sealed it cannot. The run without --unseal
        # reports it among the steps by hand, with the command, and does not run codex.
        agent = self.home / 'agent'
        skills = agent / '.codex/skills'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')

        def run(*args):
            done = self.run_script('host/setup-agent-user.sh', '--dry-run', *args, '--params',
                                   str(params))
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout
        # Without codex there is nothing to check.
        out = run()
        self.assertIn('ok: codex non è installato: nessuna skill di sistema da controllare', out)
        self.assertNotIn('.system non c\'è', out)
        # codex installed, without .system: a step by hand, with the command.
        (agent / '.local/bin').mkdir(parents=True)
        (agent / '.local/bin/codex').write_text('#!/bin/sh\n')
        (agent / '.local/bin/codex').chmod(0o755)
        skills.mkdir(parents=True)
        out = run()
        command = (f'sudo -iu opsdry-noagent {agent}/.local/bin/codex exec '
                   "--skip-git-repo-check -s read-only 'Reply with OK.'")
        self.assertIn(f'  da fare a mano: {skills}/.system non c\'è: codex crea le sue skill di '
                      'sistema alla prima esecuzione, non al login, e con ~/.codex/skills chiusa '
                      'non può più crearle', out)
        self.assertIn('A loop fermo: rieseguire lo script con --unseal, eseguire codex una volta '
                      f'come opsdry-noagent con: {command}; poi rieseguire lo script senza '
                      '--unseal\n', out)
        # The command runs as written: the user, then codex of its ~/.local/bin.
        self.assertEqual(shlex.split(command)[:4],
                         ['sudo', '-iu', 'opsdry-noagent', f'{agent}/.local/bin/codex'])
        self.assertEqual(self.mutating_calls(), [])
        # With .system: nothing to do.
        (skills / '.system').mkdir()
        out = run()
        self.assertIn(f'ok: {skills}/.system esiste', out)
        self.assertNotIn('.system non c\'è', out)
        # With --unseal it is not checked: codex has yet to run.
        (skills / '.system').rmdir()
        self.assertNotIn('.system', run('--unseal'))

    def test_setup_agent_user_keeps_the_files_of_the_clis_readable(self):
        # #438: a version before wrote settings.json 600, and a CLI may keep a directory 700:
        # once root's, the agent user still reads them, through its group, without writing.
        agent = self.home / 'agent'
        rules = agent / '.claude/rules'
        rules.mkdir(parents=True)
        rules.chmod(0o700)
        (rules / 'style.md').write_text('x\n')
        (rules / 'style.md').chmod(0o600)
        (agent / '.claude/settings.json').write_text('{}\n')
        (agent / '.claude/settings.json').chmod(0o600)
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        for path in (rules, agent / '.claude/settings.json'):
            self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {path}\n', done.stdout)
            self.assertIn(f'[dry-run] chmod -R g+rX\\,go-w {path}\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        # The modes the same chmod gives: readable and enterable by the group, never writable.
        subprocess.run(['chmod', '-R', 'g+rX,go-w', str(rules), str(agent / '.claude/settings.json')],
                       check=True)
        self.assertEqual(stat.S_IMODE(rules.stat().st_mode), 0o750)
        self.assertEqual(stat.S_IMODE((rules / 'style.md').stat().st_mode), 0o640)
        self.assertEqual(stat.S_IMODE((agent / '.claude/settings.json').stat().st_mode), 0o640)

    def test_setup_agent_user_reports_the_links_that_lead_out_of_the_sealed_files(self):
        # #438: chown -h changes a link, not what it leads to; the startup check follows it and
        # refuses a target the agent user can change: setup says to make it root's.
        agent = self.home / 'agent'
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'config.toml').write_text('x\n')
        (agent / '.codex').mkdir(parents=True)
        (agent / '.codex/config.toml').symlink_to(elsewhere / 'config.toml')
        versions = agent / '.local/share/claude/versions'
        versions.mkdir(parents=True)
        (versions / '2.0.0').write_text('#!/bin/sh\n')
        (versions / '2.0.0').chmod(0o755)
        (agent / '.local/bin').mkdir()
        (agent / '.local/bin/claude').symlink_to(versions / '2.0.0')  # inside ~/.local: fine
        (agent / '.local/bin/agy').symlink_to(elsewhere / 'agy')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'da fare a mano: {agent}/.codex/config.toml porta a '
                      f'{elsewhere}/config.toml: renderlo di root', out)
        self.assertIn(f'da fare a mano: {agent}/.local/bin/agy porta a {elsewhere}/agy', out)
        self.assertNotIn(f'{agent}/.local/bin/claude porta a', out)
        # chmod would follow the link given as an argument: not run on it.
        self.assertIn(f'[dry-run] chown -hR root:opsdry-noagent {agent}/.codex/config.toml\n', out)
        self.assertNotIn(f'chmod -R g+rX\\,go-w {agent}/.codex/config.toml', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_setup_agent_user_creates_what_the_clis_create_on_first_use(self):
        # #494: agy creates ~/.gemini/antigravity-cli/bin at its first shell command, in a
        # directory of root's: the script creates it as the agent user's, 700.
        agent = self.home / 'agent'
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        agy_bin = agent / '.gemini/antigravity-cli/bin'
        for unseal in ((), ('--unseal',)):
            with self.subTest(unseal=unseal):
                done = self.run_script('host/setup-agent-user.sh', '--dry-run', *unseal,
                                       '--params', str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'[dry-run] install -d -m 700 -o opsdry-noagent -g opsdry-noagent '
                              f'{agy_bin}\n', done.stdout)
        # One that exists, of another owner or mode, becomes the agent user's, 700.
        agy_bin.mkdir(parents=True)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'[dry-run] chown opsdry-noagent:opsdry-noagent {agy_bin}\n', done.stdout)
        self.assertIn(f'[dry-run] chmod 700 {agy_bin}\n', done.stdout)
        self.assertNotIn(f'root:opsdry-noagent {agy_bin}', done.stdout)  # never sealed
        # A link is never followed by chown: it is reported.
        agy_bin.rmdir()
        agy_bin.symlink_to(self.tmp)
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertIn(f'da fare a mano: {agy_bin} è un link: sostituirlo con una directory di '
                      'opsdry-noagent', done.stdout)
        self.assertNotIn(f'chown opsdry-noagent:opsdry-noagent {agy_bin}', done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(agentuser.CLI_WRITABLE, ('.gemini/antigravity-cli/bin',))
        self.assertEqual(agentuser.AGY_BIN, agentuser.CLI_WRITABLE[0])

    def test_setup_agent_user_gives_the_group_write_in_the_acl_of_an_earlier_version(self):
        # 1/codex-reviewer/R1-1: an earlier version gave ~/.claude and ~/.codex, then 755, an
        # ACL entry for devloop: chmod 1770 then changes the mask, not group::r-x, and the agent
        # user could not write there. The script sets group::rwx where it is missing.
        agent = self.home / 'agent'
        for name in agentuser.CLI_DIRS:
            (agent / name).mkdir(parents=True, exist_ok=True)
        earlier = (f'{agent}/.claude|{agent}/.codex')
        self.shim('getfacl', f'''for a in "$@"; do last=$a; done
case "$last" in
    {earlier}) printf '%s\\n' user::rwx "user:{ME}:--x" group::r-x mask::r-x other::r-x ;;
    *) printf '%s\\n' user::rwx group::rwx other::--- ;;
esac''')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        for name in ('.claude', '.codex'):
            self.assertIn(f'[dry-run] chmod 1770 {agent}/{name}\n', out)
            self.assertIn(f'[dry-run] setfacl -m g::rwx {agent}/{name}\n', out)
        for name in ('.gemini', '.gemini/config', '.gemini/antigravity-cli'):  # group::rwx
            self.assertNotIn(f'setfacl -m g::rwx {agent}/{name}\n', out)
            self.assertIn(f'ACL di {agent}/{name}: group::rwx', out)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_lists_of_the_cli_files_are_those_of_the_startup_check(self):
        lists = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; set +u; '
                         'printf "%s\\n" "${AGENT_CLI_DIRS[*]}" "${AGENT_CLI_SEALED[*]}" '
                         '"${AGENT_CLIS[*]}" "${AGENT_CLI_WRITABLE[*]}" '
                         '"${AGENT_CLI_ALLOWED[*]}" "${AGENT_CLI_LINKS[*]}"'],
            capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual([line.split() for line in lists],
                         [list(agentuser.CLI_DIRS), list(agentuser.CLI_SEALED),
                          list(agentuser.CLIS), list(agentuser.CLI_WRITABLE),
                          [f'{entry}:{types}' for entry, types in agentuser.CLI_ALLOWED],
                          [f'{entry}:{inside}' for entry, inside in agentuser.CLI_LINKS]])

    def test_the_shell_knows_the_entries_of_the_list_as_devloop_does(self):
        # #517: agent_cli_entry_known of ops/lib.sh, for setup-agent-user.sh and check-host.sh,
        # matches the names as cli_state_problems of devloop/agentuser.py.
        cases = [('.claude', '.credentials.json', 'f', 0),
                 ('.claude', '.credentials.json.tmp.4242', 'f', 0),
                 ('.claude', 'CLAUDE.md', 'f', 0), ('.claude', 'skills', 'd', 0),
                 ('.codex', '.auth-Xa12', 'f', 0), ('.codex', 'auth.lock', 'f', 0),
                 ('.codex', 'memories_1.sqlite-shm', 'f', 0), ('.codex', 'plugins', 'd', 0),
                 ('.gemini', 'antigravity-cli', 'd', 0), ('.gemini', 'config', 'd', 0),
                 ('.gemini/antigravity-cli', 'jetbox_summaries_proto.pb.a1.tmp', 'f', 0),
                 ('.gemini/config', 'config.json', 'f', 0),
                 ('.gemini/config', 'mcp_config.json', 'f', 0),
                 ('.gemini/config', 'projects', 'd', 0), ('.gemini/config', '.migrated', 'f', 0),
                 ('.codex', 'hooks.json', 'f', 1), ('.claude', 'agents.bak', 'd', 1),
                 ('.gemini', 'mcp_config.json', 'f', 1),
                 ('.gemini/config', 'settings.json', 'f', 1),
                 ('.gemini/config', '.migrated', 'd', 2), ('.codex', 'auth.json', 'l', 2),
                 ('.claude', 'projects', 'f', 2)]
        for directory, name, kind, expected in cases:
            with self.subTest(name=name):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; '
                                 'echo $?', '_', directory, name, kind],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                listing = f'D:{directory}\0e:{kind}:0:{name}\0'.encode()
                baseline = agentuser.cli_state_problems('/h', f'D:{directory}\0'.encode())
                problems = agentuser.cli_state_problems('/h', listing)
                self.assertEqual(bool(set(problems) - set(baseline)), expected != 0)

    def test_the_shell_knows_the_cleanup_mark_of_claude_as_devloop_does(self):
        # #525: Claude Code writes ~/.claude/.last-cleanup at each start; a file only.
        for kind, expected in (('f', 0), ('d', 2), ('l', 2)):
            with self.subTest(kind=kind):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; '
                                 'echo $?', '_', '.claude', '.last-cleanup', kind],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                listing = f'D:.claude\0e:{kind}:0:.last-cleanup\0'.encode()
                baseline = agentuser.cli_state_problems('/h', b'D:.claude\0')
                problems = agentuser.cli_state_problems('/h', listing)
                self.assertEqual(bool(set(problems) - set(baseline)), expected != 0)

    def test_the_shell_knows_the_link_of_agy_as_devloop_does(self):
        # #525: cli.log of agy may be a link, only to a file of log/ next to it.
        agy = '.gemini/antigravity-cli'
        cases = [(agy, 'cli.log', 'l', 'log/cli-20261121_132524.log', 0),
                 (agy, 'cli.log', 'f', '', 0),
                 (agy, 'cli.log', 'l', '/var/log/cli.log', 3),
                 (agy, 'cli.log', 'l', '../antigravity-cli/log/cli-1.log', 3),
                 (agy, 'cli.log', 'l', 'log/../cli-1.log', 3), (agy, 'cli.log', 'l', 'log/..', 3),
                 (agy, 'cli.log', 'l', 'log/', 3), (agy, 'cli.log', 'l', 'log', 3),
                 (agy, 'cli.log', 'l', 'log/sub/cli-1.log', 3),
                 (agy, 'cli.log', 'l', 'brain/cli-1.log', 3),
                 (agy, 'cli.log', 'l', './log/cli-1.log', 3), (agy, 'cli.log', 'l', '', 3),
                 (agy, 'cli.log', 'd', '', 2), (agy, 'log', 'l', 'brain', 2),
                 (agy, 'installation_id', 'l', 'log/cli-1.log', 2),
                 # 1/codex-reviewer/R1-1: into log/, but not to a regular file there: a link
                 # again (out of log/ or not), a directory, nothing.
                 (agy, 'cli.log', 'l', 'log/chained.log', 4),
                 (agy, 'cli.log', 'l', 'log/inside.log', 4),
                 (agy, 'cli.log', 'l', 'log/sub', 4), (agy, 'cli.log', 'l', 'log/missing.log', 4)]
        log = self.home / agy / 'log'
        log.mkdir(parents=True)
        (log / 'cli-20261121_132524.log').write_text('started\n')
        outside = self.tmp / 'outside.log'
        outside.write_text('x\n')
        (log / 'chained.log').symlink_to(outside)
        (log / 'inside.log').symlink_to('cli-20261121_132524.log')
        (log / 'sub').mkdir()
        for directory, name, kind, target, expected in cases:
            with self.subTest(name=name, kind=kind, target=target):
                done = subprocess.run(
                    [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; '
                                 'echo $?', '_', directory, name, kind, target, str(self.home)],
                    capture_output=True, text=True, check=True)
                self.assertEqual(done.stdout.strip(), str(expected))
                entry = f'e:{kind}:0:{name}\0' + (f't:{target}\0' if kind == 'l' else '')
                regular = (f'F:{directory}/{name}\0'
                           if (self.home / directory / target).is_file()
                           and not (self.home / directory / target).is_symlink() else '')
                problems = agentuser.cli_state_problems(
                    '/h', f'{regular}D:{directory}\0{entry}'.encode())
                baseline = agentuser.cli_state_problems('/h', f'D:{directory}\0'.encode())
                self.assertEqual(bool(set(problems) - set(baseline)), expected != 0)
        # Without the home the target cannot be checked: the link is refused.
        done = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; set +e; agent_cli_entry_known "$@"; echo $?',
             '_', agy, 'cli.log', 'l', 'log/cli-20261121_132524.log'],
            capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), '4')

    def test_setup_agent_user_reports_the_entries_not_in_the_list(self):
        # #517: devloop refuses every turn while one is there; setup says so, removes nothing.
        agent = self.home / 'agent'
        (agent / '.codex').mkdir(parents=True)
        (agent / '.codex/auth.json').write_text('{}\n')
        (agent / '.codex/hooks.json').write_text('{}\n')
        (agent / '.claude').mkdir()
        (agent / '.claude/projects').write_text('not a directory\n')
        # #525: the log link of agy into log/ is accepted, one out of it reported.
        (agent / '.gemini/antigravity-cli/log').mkdir(parents=True)
        (agent / '.gemini/antigravity-cli/log/cli-20261121_132524.log').write_text('started\n')
        (agent / '.gemini/antigravity-cli/cli.log').symlink_to('log/cli-20261121_132524.log')
        (agent / '.gemini/antigravity-cli/installation_id').symlink_to('/etc/hostname')
        (agent / '.gemini/config').mkdir()
        (agent / '.gemini/config/.migrated').symlink_to('../antigravity-cli/log/x')
        params = self.params(DEVLOOP_USER=ME, AGENT_USER='opsdry-noagent')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        out = done.stdout
        self.assertIn(f'da fare a mano: {agent}/.codex/hooks.json non è nella lista '
                      'AGENT_CLI_ALLOWED', out)
        self.assertIn(f'da fare a mano: {agent}/.claude/projects è di tipo f', out)
        self.assertIn(f'da fare a mano: {agent}/.gemini/antigravity-cli/installation_id è di '
                      'tipo l', out)
        self.assertIn(f'da fare a mano: {agent}/.gemini/config/.migrated è di tipo l', out)
        self.assertNotIn('cli.log', out)
        self.assertNotIn('auth.json', out)
        self.assertNotIn('contengono solo voci della lista', out)
        self.assertTrue((agent / '.codex/hooks.json').exists())
        self.assertEqual(self.mutating_calls(), [])
        (agent / '.gemini/antigravity-cli/cli.log').unlink()
        (agent / '.gemini/antigravity-cli/cli.log').symlink_to('/var/log/cli.log')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'da fare a mano: {agent}/.gemini/antigravity-cli/cli.log è un link a '
                      '/var/log/cli.log, fuori dalla directory che AGENT_CLI_LINKS ammette per '
                      'quel nome', done.stdout)
        self.assertTrue((agent / '.gemini/antigravity-cli/cli.log').is_symlink())
        # 1/codex-reviewer/R1-1: into log/, to a link again that leads out of it.
        (agent / '.gemini/antigravity-cli/cli.log').unlink()
        (agent / '.gemini/antigravity-cli/log/cli-1.log').symlink_to('/var/log/cli.log')
        (agent / '.gemini/antigravity-cli/cli.log').symlink_to('log/cli-1.log')
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'da fare a mano: {agent}/.gemini/antigravity-cli/cli.log è un link a '
                      'log/cli-1.log, che non è un file regolare (un altro link, che potrebbe '
                      'uscire dalla directory, o nulla)', done.stdout)

    def test_the_agent_user_must_differ_from_devloop(self):
        done = self.run_script('host/setup-agent-user.sh', '--dry-run', '--params',
                               str(self.params(DEVLOOP_USER=ME, AGENT_USER=ME)))
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('AGENT_USER deve essere diverso da DEVLOOP_USER', done.stderr)
        self.assertEqual(self.mutating_calls(), [])


if __name__ == '__main__':
    unittest.main()
