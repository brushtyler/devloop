"""ops/host/check-host.sh (#1024, split from tests/test_ops.py, #977): the CLIs of the roles and
of the agent user, with their files, their configuration and their probes, and the agent user:
the root of its home, cron and at, its jobs and the shared /tmp.

check-host.sh runs here on a temporary installation: a ``PATH`` of shims records any command that
would change the host (``sudo``, ``systemctl``, …), and the tests check what ran. The shared
constants, functions, ``OpsTestCase`` and ``CheckHostCase`` are in ``tests/helpers/ops.py``; the
units, the sessions, the repository, the role apps and git are in
``tests/test_ops_check_host.py``, the other tests of check-host.sh in
``tests/test_ops_check_host_roles.py`` and ``tests/test_ops_check_host_keys.py``.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

from devloop import agentuser
from helpers.ops import (BASH, FAKE_AGENT, FAKE_COORDINATOR, FAKE_SUPERVISOR, ME, MODEL_TEXT, OPS,
                         SHARED_TMP_SECTION, CheckHostCase, agent_home_sealed)


class CheckHostClisTests(CheckHostCase):
    """check-host.sh on a temporary installation: the CLIs of the roles and of the agent user, and
    the agent user. The fakes and the helpers the classes of check-host.sh share are those of
    ``CheckHostCase``; the units, the sessions, the repository and git are in
    ``CheckHostInstallationTests`` of ``tests/test_ops_check_host.py``, the other checks in
    ``CheckHostRolesTests`` of ``tests/test_ops_check_host_roles.py`` and ``CheckHostKeysTests``
    of ``tests/test_ops_check_host_keys.py``."""

    def test_the_clis_ready_for_the_users_of_the_roles(self):
        # #753: for each user of a role, which CLIs are ready for devloop role switch; a line of
        # information, never an error.
        clone = self.supervisor / 'devloop'
        clone.mkdir(parents=True, exist_ok=True)
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             SUPERVISOR_CLONE=str(clone))

        def section():
            done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params))
            out = done.stdout
            return out[out.index('==> CLI pronte'):out.index('==> Sessioni dei ruoli')]

        text = section()
        self.assertIn(f'  {ME} (supervisor): claude non pronta:\n  - da fare: il login', text)
        self.assertIn('  - da fare: agy non è ammessa per supervisore e coordinatore', text)
        self.assertNotIn('ERRORE', text)
        self.assertNotIn('ATTENZIONE', text)
        (self.supervisor / '.claude').mkdir(exist_ok=True)
        (self.supervisor / '.claude/.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'accessToken': 'sk-ant-oat01-SECRET-753'}}))
        (self.supervisor / '.claude.json').write_text(
            json.dumps({'projects': {str(clone): {'hasTrustDialogAccepted': True}}}))
        settings = self.supervisor / '.claude/settings.json'
        data = json.loads(settings.read_text()) if settings.exists() else {}
        settings.write_text(json.dumps(dict(data, permissions={'defaultMode': 'auto'})))
        text = section()
        self.assertIn(f'  ok: {ME} (supervisor): claude pronta\n', text)
        self.assertNotIn('SECRET-753', text)

    def test_claude_code_of_the_roles_does_not_update_itself(self):
        # #643: the settings of Claude Code of the supervisor turn the automatic updates off, as
        # setup-supervisor.sh writes them; a
        # warning otherwise, since the CLI of the role may be another.
        settings = self.supervisor / '.claude/settings.json'
        done, _ = self.check()
        self.assertIn(f'  ATTENZIONE: {settings} non esiste: Claude Code di {ME} si aggiornerebbe '
                      'da solo (setup-supervisor.sh)\n', done.stdout)
        settings.write_text('{"autoUpdates": true}\n')
        done, _ = self.check()
        self.assertIn(f'  ATTENZIONE: {settings} non imposta autoUpdates: false e '
                      'DISABLE_AUTOUPDATER=1: Claude Code', done.stdout)
        settings.write_text('{"autoUpdates": false, "env": {"DISABLE_AUTOUPDATER": "1"}}\n')
        done, _ = self.check()
        self.assertIn(f'  ok: {settings}: autoUpdates false, DISABLE_AUTOUPDATER=1\n',
                      done.stdout)
        # #1013: the auto mode and the trust in the copy of the runbooks, for a restart.
        self.check_restart_of_the_supervisor_without_questions()
        # #966: never the retired coordinator's, even with an overlay that still declares it.
        self.declare_coordinator()
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_COORDINATOR))
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--dry-run', '--params', str(params))
        self.assertNotIn(f'{self.home}/coordinator/.claude', done.stdout)

    def check_restart_of_the_supervisor_without_questions(self):
        """#1013: with Claude Code the supervisor restarts without stopping only with the auto
        mode, which the check of the CLI of start-role.sh demands, and with the trust in the
        installed copy of the runbooks it gets with --add-dir (#1001), which setup-supervisor.sh
        records: a warning for each one missing, before a restart finds it. A helper of
        ``test_claude_code_of_the_roles_does_not_update_itself``: the inventory of the tests of
        ops/ (tests/test_ops_inventory.py) takes no new test method."""
        heading = '==> Riavvio del supervisore con Claude Code senza domande'
        copy = self.tmp / 'lib/devloop-supervisor/roles'
        clone = self.supervisor / 'devloop'
        settings = self.supervisor / '.claude/settings.json'
        state = self.supervisor / '.claude.json'
        overlay = self.state / 'config.local.toml'
        base = overlay.read_text()

        def section():
            done, _ = self.check()
            out = done.stdout
            start = out.index(heading)
            return out[start:out.index('\n==> ', start + 1) + 1]

        mode = (f'  ATTENZIONE: permissions.defaultMode di Claude Code di {ME} è {{}}, non "auto": '
                'start-role.sh rifiuterebbe il riavvio; aggiungerlo a mano in '
                f'{settings}, modo di approvazione dell\'operatore (ADR 0002)\n')
        trust = (f'  ATTENZIONE: {state} non registra la fiducia di Claude Code nella copia dei '
                 f'runbook {copy}: il riavvio si fermerebbe sulla domanda della directory '
                 'aggiunta (setup-supervisor.sh)\n')
        # Without [roles.supervisor] as a table, or with another CLI, nothing to check.
        self.assertIn('  ok: il supervisore non gira con Claude Code', section())
        overlay.write_text(base + '[roles.supervisor]\nkind = "codex"\nmodel = "m"\n')
        self.assertNotIn('ATTENZIONE', section())
        overlay.write_text(base + '[roles.supervisor]\nkind = "claude"\nmodel = "m"\n')
        text = section()
        self.assertIn(mode.format('null'), text)
        self.assertIn(trust, text)
        self.assertEqual(text.count('ATTENZIONE'), 2, text)
        # The trust in the clone (#925) is not the trust in the copy; a mode other than auto,
        # in the settings of the user or overridden by those of the clone, is still a warning.
        settings.write_text(json.dumps({'permissions': {'defaultMode': 'auto'}}))
        (clone / '.claude').mkdir(parents=True)
        (clone / '.claude/settings.local.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'default'}}))
        state.write_text(json.dumps({'projects': {str(clone): {'hasTrustDialogAccepted': True}}}))
        text = section()
        self.assertIn(mode.format('"default"'), text)
        self.assertIn(trust, text)
        # Both there: no warning.
        (clone / '.claude/settings.local.json').unlink()
        state.write_text(json.dumps({'projects': {
            str(clone): {'hasTrustDialogAccepted': True},
            str(copy): {'hasTrustDialogAccepted': True}}}))
        text = section()
        self.assertNotIn('ATTENZIONE', text)
        self.assertIn(f'  ok: {ME}: modalità auto e fiducia nella copia dei runbook {copy}\n',
                      text)
        overlay.write_text(base)

    def test_the_files_of_the_agent_clis_are_checked_as_the_agent_user(self):
        # #438: the home root's and sticky; as the agent user, the probe of the startup check.
        self.agent.chmod(0o755)
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {self.agent} è 755 {ME}, deve essere 1770 root '
                                  '(setup-agent-user.sh)'])
        out = done.stdout
        lines = [line for line in out.splitlines()
                 if '/usr/bin/bash -c' in line and 'bad=0' in line]
        targets = [line.rsplit(' ', 2)[1:] for line in lines]
        self.assertEqual(targets, (
            [['cli', f'{self.agent}/{d}'] for d in agentuser.CLI_DIRS]
            + [['sealed', f'{self.agent}/{p}'] for p in agentuser.CLI_SEALED]
            + [['bin', f'{self.agent}/.local/bin/{cli}'] for cli in agentuser.CLIS]
            # #792: the placeholders of the files of the shell and of start-up, as sealed.
            + [['sealed', f'{self.agent}/{name}'] for name, _ in agent_home_sealed()]))
        for line in lines:
            self.assertTrue(line.startswith('  [dry-run] sudo -u root -H -- /usr/bin/bash -c '),
                            line)

    def test_a_placeholder_at_the_root_of_the_home_missing_or_not_roots_is_an_error(self):
        # #792 (ADR 0011, D6): each file of the shell and of start-up of AGENT_HOME_SEALED
        # exists, root's with all it holds; the probe as the agent user checks it too.
        names = dict(agent_home_sealed())
        self.assertEqual(names['.bashrc'], 'f')
        self.assertEqual(names['.config'], 'd')
        for name in ('.profile', '.bash_profile', '.gitconfig', '.npmrc', '.ssh'):
            self.assertIn(name, names)
        (self.agent / '.bashrc').unlink()
        (self.agent / '.config/git').mkdir()
        done, errors = self.check()
        self.assertEqual(errors, [
            f'  ERRORE: {self.agent}/.bashrc non esiste: senza il segnaposto di root root può '
            'crearlo, e un turno lo lascerebbe ai turni dopo (setup-agent-user.sh)'])
        # The placeholder of a user (here the user of the tests) is an error, which check()
        # leaves out only because no file of the tests can be root's.
        self.assertIn(f'  ERRORE: {self.agent}/.profile è di {ME}, deve essere un segnaposto di '
                      'root (setup-agent-user.sh)\n', done.stdout)
        # Root's, as on the host, but with an entry of another user inside.
        stat = shutil.which('stat')
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = %U ]; then
    case "$4" in {shlex.quote(str(self.agent / '.config/git'))}) echo {ME}; exit 0 ;; esac
fi
exec {shlex.quote(stat)} "$@"''')
        self.shim('find', f'''case "$1" in
    {shlex.quote(str(self.agent / '.config'))})
        [ "$2" = '!' ] && [ "$3" = -user ] && echo {shlex.quote(str(self.agent / '.config/git'))}
        exit 0 ;;
    {shlex.quote(str(self.agent))}/.*)
        [ "$2" = '!' ] && [ "$3" = -user ] && exit 0 ;;
esac
exec {shlex.quote(shutil.which('find'))} "$@"''')
        done, errors = self.check()
        self.assertIn(f'  ERRORE: {self.agent}/.config/git, dentro {self.agent}/.config, è di '
                      f'{ME}, deve essere di root (setup-agent-user.sh)\n', done.stdout)
        self.assertIn(f'  ok: {self.agent}/.profile: di root\n', done.stdout)
        self.assertIn(f'  ERRORE: {self.agent}/.bashrc non esiste', done.stdout)

    def test_an_entry_at_the_root_of_the_home_not_in_the_lists_is_an_error(self):
        # #792 (ADR 0011, D6): at the root of the home only the directories of the CLIs, the
        # sealed entries and those of AGENT_HOME_ALLOWED, of their type.
        (self.agent / '.claude.json').write_text('{}\n')
        (self.agent / '.claude.json.backup').write_text('{}\n')
        (self.agent / '.cache').mkdir()
        (self.agent / '.npm').mkdir()
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'  ok: {self.agent} contiene alla radice solo voci delle liste\n',
                      done.stdout)
        (self.agent / '.zsh_plugins').mkdir()
        (self.agent / '.cache').rmdir()
        (self.agent / '.cache').write_text('')
        (self.agent / '.claude.json').unlink()
        (self.agent / '.claude.json').symlink_to('/etc/hostname')
        done, errors = self.check()
        self.assertEqual(sorted(errors), sorted([
            f'  ERRORE: {self.agent}/.zsh_plugins non è nella lista AGENT_HOME_ALLOWED delle '
            'voci ammesse alla radice della home: un turno vi lascerebbe ciò che i turni dopo '
            'leggono (rimuoverla come root a loop fermo, o aggiungerla alla lista con una PR)',
            f'  ERRORE: {self.agent}/.cache è di tipo f, che la lista AGENT_HOME_ALLOWED non '
            'ammette per quel nome (rimuoverla come root a loop fermo)',
            f'  ERRORE: {self.agent}/.claude.json è di tipo l, che la lista AGENT_HOME_ALLOWED '
            'non ammette per quel nome (rimuoverla come root a loop fermo)']))
        self.assertNotIn('contiene alla radice solo voci delle liste', done.stdout)

    def test_the_agent_user_may_use_neither_cron_nor_at(self):
        # #792 (ADR 0011, D7): cron.allow and cron.deny, at.allow and at.deny as cron and at
        # read them on Debian and Ubuntu.
        etc = self.host_root / 'etc'
        step = '==> cron, at e linger di root (ADR 0011, D7, #792)\n'

        def section():
            done, errors = self.check()
            out = done.stdout
            return out[out.index(step):out.index('\n==> ', out.index(step) + 1)], errors
        out, errors = section()
        self.assertEqual(errors, [])
        self.assertEqual(out, step + '  ok: root non può usare cron: /etc/cron.deny lo nomina\n'
                         '  ok: root non può usare at: né /etc/at.allow né /etc/at.deny '
                         'esistono, e at ammette solo root\n'
                         '  ok: nessun lavoro di root nelle code di cron e at\n'
                         '  ok: root senza linger\n')
        why = 'e un turno lascerebbe comandi che {} esegue dopo, fuori dalla sua unità'
        cron, at = why.format('cron'), why.format('at')
        cases = [
            ({'cron.deny': 'daemon\n'}, f'  ERRORE: root può usare cron: /etc/cron.deny non lo '
             f'nomina, {cron} (setup-agent-user.sh lo aggiunge)'),
            ({}, f'  ERRORE: root può usare cron: né /etc/cron.allow né /etc/cron.deny esistono, '
             f'{cron} (setup-agent-user.sh lo mette in /etc/cron.deny)'),
            ({'cron.allow': 'daemon\nroot\n'}, f'  ERRORE: root può usare cron: /etc/cron.allow '
             f'lo nomina, {cron} (toglierlo a mano)'),
            # 1/codex-reviewer/R1-1: cron and at compare the whole line, the newline aside: a
            # name with spaces, tabs or a carriage return around it does not deny it.
            ({'cron.deny': ' root \n'}, f'  ERRORE: root può usare cron: /etc/cron.deny non lo '
             f'nomina, {cron} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\r\n'}, f'  ERRORE: root può usare cron: /etc/cron.deny non lo '
             f'nomina, {cron} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\n', 'at.deny': '\troot\n'}, f'  ERRORE: root può usare at: '
             f'/etc/at.deny non lo nomina, {at} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\n', 'at.deny': 'daemon\n'}, f'  ERRORE: root può usare at: '
             f'/etc/at.deny non lo nomina, {at} (setup-agent-user.sh lo aggiunge)'),
            ({'cron.deny': 'root\n', 'at.deny': 'root\n', 'at.allow': 'root\n'},
             f'  ERRORE: root può usare at: /etc/at.allow lo nomina, {at} (toglierlo a mano)'),
        ]
        for files, error in cases:
            with self.subTest(files=files):
                for path in etc.iterdir():
                    path.unlink()
                for name, text in files.items():
                    (etc / name).write_text(text)
                out, errors = section()
                self.assertEqual(errors, [error])
        # Allowed by nobody: cron.allow and at.allow that do not name it, at.deny that does.
        # An allow file with the name between spaces does not name it either.
        for files, lines in (({'cron.allow': 'daemon\n', 'at.allow': 'daemon\n'},
                              ['root non può usare cron: /etc/cron.allow non lo nomina',
                               'root non può usare at: /etc/at.allow non lo nomina']),
                             ({'cron.allow': ' root\n', 'at.allow': 'root \n'},
                              ['root non può usare cron: /etc/cron.allow non lo nomina',
                               'root non può usare at: /etc/at.allow non lo nomina']),
                             ({'cron.deny': 'root', 'at.deny': 'daemon\nroot'},
                              ['root non può usare cron: /etc/cron.deny lo nomina',
                               'root non può usare at: /etc/at.deny lo nomina'])):
            with self.subTest(files=files):
                for path in etc.iterdir():
                    path.unlink()
                for name, text in files.items():
                    (etc / name).write_text(text)
                out, errors = section()
                self.assertEqual(errors, [])
                for line in lines:
                    self.assertIn(f'  ok: {line}\n', out)

    def test_jobs_in_the_queues_and_the_linger_of_the_agent_user_are_errors(self):
        # #792 (ADR 0011, D7): no crontab nor job of at of the agent user, and no linger.
        (self.host_root / 'var/spool/cron/crontabs').mkdir(parents=True)
        (self.host_root / 'var/spool/cron/crontabs/root').write_text('@yearly true\n')
        (self.host_root / 'var/lib/systemd/linger').mkdir(parents=True)
        (self.host_root / 'var/lib/systemd/linger/root').touch()
        done, errors = self.check()
        fix = '(toglierlo a loop fermo: crontab -r -u root per la crontab, atq e atrm per at)'
        self.assertEqual(errors, [
            '  ERRORE: /var/spool/cron/crontabs/root è un lavoro di root in coda, che cron o at '
            f'eseguirebbero fuori da un turno {fix}',
            '  ERRORE: root ha il linger (/var/lib/systemd/linger/root): il suo gestore utente di '
            'systemd, con i suoi timer, gira senza una sessione (setup-agent-user.sh lo toglie '
            'con loginctl disable-linger)'])
        self.assertNotIn(str(self.host_root), done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        # The jobs of at are the files of the user in the spool of at (here the user of the
        # tests, who owns them), the sequence file of at aside; a crontab is a file with the
        # name of the user, in crontabs/ or in the spool itself.
        atjobs = self.host_root / 'var/spool/cron/atjobs'
        atjobs.mkdir()
        (atjobs / 'a0000101b2c3d4').write_text('true\n')
        (atjobs / '.SEQ').write_text('1\n')
        (self.host_root / 'var/spool/cron' / ME).write_text('@yearly true\n')
        done = subprocess.run(
            [BASH, '-c', f'. {OPS / "lib.sh"}; queued_jobs "$1"', '_', ME],
            capture_output=True, text=True, check=True,
            env=dict(os.environ, OPS_HOST_ROOT=str(self.host_root)))
        self.assertEqual(done.stdout.splitlines(), [f'/var/spool/cron/{ME}',
                                                    '/var/spool/cron/atjobs/a0000101b2c3d4'])

    def test_the_shared_tmp_warns_over_the_threshold_without_changing_the_exit_code(self):
        # #787: a tmpfs /tmp occupied over 80% is a warning, as an old directory of the agent
        # user would be (SharedTmpTests of test_ops_files.py); never an error, the exit code
        # stays the same.
        (self.host_root / 'tmp').mkdir(parents=True)
        step = '==> /tmp condiviso: occupazione e directory vecchie di root (#787)\n'
        codes = set()
        for kind, percent, line in (
                ('tmpfs', 23, '  ok: /tmp è un tmpfs entro la soglia (occupazione 23%, soglia '
                              '80%)'),
                ('tmpfs', 80, '  ok: /tmp è un tmpfs entro la soglia (occupazione 80%, soglia '
                              '80%)'),
                ('tmpfs', 81, '  ATTENZIONE: /tmp è un tmpfs, che occupa RAM, oltre la soglia '
                              '(occupazione 81%, soglia 80%): le cache dei turni si tolgono con '
                              'clean-agent-tmp.sh a loop fermo (ops/host/migrate.md, '
                              f'«{SHARED_TMP_SECTION}»)'),
                ('ext4', 97, '  ok: /tmp non è un tmpfs (ext4, occupazione 97%)')):
            with self.subTest(kind=kind, percent=percent):
                self.shim('df', 'echo "Filesystem Type 1024-blocks Used Available Capacity '
                                f'Mounted on"\necho "{kind} {kind} 3900000 100 3899900 '
                                f'{percent}% /tmp"')
                done, errors = self.check()
                self.assertEqual(errors, [])
                section = done.stdout[done.stdout.index(step):]
                section = section[:section.index('\n==> ', 1)]
                self.assertIn(f'\n{line}\n', section)
                self.assertIn('  ok: nessuna directory di root in /tmp non modificata da più di 7 '
                              'giorni\n', section)
                codes.add(done.returncode)
        self.assertEqual(len(codes), 1, codes)  # a warning is not an error
        # A df that does not answer is a warning; a /tmp that does not exist, nothing to check.
        self.shim('df', 'exit 1')
        done, errors = self.check()
        self.assertIn("  ATTENZIONE: l'occupazione di /tmp non si legge (df)\n", done.stdout)
        shutil.rmtree(self.host_root / 'tmp')
        done, errors = self.check()
        self.assertIn(f'{step}  /tmp non esiste: nulla da verificare\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_configuration_of_codex_that_does_not_turn_its_memories_off_is_an_error(self):
        # Request of the operator on PR #523: as the startup check of devloop, the
        # configuration of codex must set [features] memories = false, in so many words.
        config = self.agent / '.codex/config.toml'
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'ok: {config} imposta [features] memories = false', done.stdout)
        for data, why in (('model = "gpt-5"\n', 'non imposta [features] memories = false'),
                          ('[features]\nmemories = true\n', 'imposta [features] memories = true'),
                          ('[features]\nmemories = false\n[profiles.p.features]\nmemories = true\n',
                           'imposta [profiles.p.features] memories = true'),
                          (None, 'non esiste')):
            with self.subTest(data=data):
                if data is None:
                    config.unlink()
                else:
                    config.write_text(data)
                done, errors = self.check()
                self.assertEqual(errors, [f'  ERRORE: {config} {why}: devloop non parte '
                                          '(setup-agent-user.sh aggiunge [features] memories = '
                                          'false)'])

    def test_trusted_workspaces_of_agy_beyond_the_worktrees_are_a_warning(self):
        # #572: a whole home, or a directory outside the state_dir, in trustedWorkspaces of agy
        # is a warning, never an error.
        settings = self.agent / '.gemini/antigravity-cli/settings.json'
        worktrees = self.state / 'worktrees'
        suffix = f' (al più ["{worktrees}"]: setup-agent-user.sh)'
        for value in (None, [str(worktrees)], [f'{worktrees}/issue-1'], [str(self.state)], []):
            with self.subTest(value=value):
                settings.write_text('{}' if value is None
                                    else json.dumps({'trustedWorkspaces': value}))
                done, errors = self.check()
                self.assertEqual(errors, [])
                self.assertIn(f'ok: {settings}: trustedWorkspaces non nomina home né directory '
                              f'fuori da {self.state}', done.stdout)
                self.assertNotIn('trustedWorkspaces nomina', done.stdout)
        # devloop's host: the clone and the home of devloop, both outside the state_dir.
        settings.write_text(json.dumps({'trustedWorkspaces': [
            str(self.devloop / 'devloop'), str(self.devloop), str(worktrees), 'rel',
            str(self.tmp / 'elsewhere')]}))
        done, errors = self.check()
        self.assertEqual(errors, [])
        warnings = [line for line in done.stdout.splitlines() if 'trustedWorkspaces' in line]
        self.assertEqual(warnings, [
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {self.devloop}/devloop, fuori '
            f'dallo state_dir {self.state}{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {self.devloop}, che è o '
            f'contiene la home {self.devloop}{suffix}',
            f"  ATTENZIONE: {settings}: trustedWorkspaces nomina 'rel', che non è un percorso "
            f'assoluto{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {self.tmp}/elsewhere, fuori '
            f'dallo state_dir {self.state}{suffix}'])
        # A directory that holds a home: /home of the host, or the parent of the test homes.
        settings.write_text(json.dumps({'trustedWorkspaces': [str(self.home)]}))
        done, errors = self.check()
        self.assertIn(f'trustedWorkspaces nomina {self.home}, che è o contiene la home ',
                      done.stdout)
        # Under the worktrees as written, but links that lead outside the state_dir or to a
        # home: warned, with where they lead.
        worktrees.mkdir(parents=True, exist_ok=True)
        (self.tmp / 'outside').mkdir(exist_ok=True)
        (worktrees / 'outside').symlink_to(self.tmp / 'outside')
        (worktrees / 'home').symlink_to(self.devloop)
        real_outside = os.path.realpath(self.tmp / 'outside')
        real_home = os.path.realpath(self.devloop)
        settings.write_text(json.dumps({'trustedWorkspaces': [
            f'{worktrees}/outside', f'{worktrees}/outside/sub', f'{worktrees}/home']}))
        done, errors = self.check()
        self.assertEqual(errors, [])
        warnings = [line for line in done.stdout.splitlines() if 'trustedWorkspaces' in line]
        self.assertEqual(warnings, [
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {worktrees}/outside (porta a '
            f'{real_outside}), fuori dallo state_dir {self.state}{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {worktrees}/outside/sub (porta '
            f'a {real_outside}/sub), fuori dallo state_dir {self.state}{suffix}',
            f'  ATTENZIONE: {settings}: trustedWorkspaces nomina {worktrees}/home (porta a '
            f'{real_home}), che è o contiene la home {real_home}{suffix}'])
        settings.write_text('[')
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'  ATTENZIONE: {settings} non è un JSON valido', done.stdout)

    def test_an_entry_of_the_clis_not_in_the_list_is_an_error(self):
        # #517: as devloop before each turn.
        (self.agent / '.codex/auth.json').write_text('{}\n')
        (self.agent / '.codex/auth.lock').write_text('')
        (self.agent / '.gemini/antigravity-cli/mcp_config.json').write_text('{}\n')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {self.agent}/.gemini/antigravity-cli/'
                                  'mcp_config.json non è nella lista AGENT_CLI_ALLOWED: devloop '
                                  f'rifiuta i turni finché c\'è (rimuoverla come root a loop '
                                  'fermo, o aggiungerla con una PR)'])
        self.assertIn(f'ok: {self.agent}/.codex contiene solo voci della lista', done.stdout)

    def test_the_log_link_of_agy_is_checked_as_devloop_does(self):
        # #525: cli.log -> log/cli-<data>.log, as agy makes it at each start, is accepted; a
        # link that leads out of log/ is an error.
        agy = self.agent / '.gemini/antigravity-cli'
        (agy / 'log').mkdir(exist_ok=True)
        (agy / 'log/cli-20261121_132524.log').write_text('started\n')
        link = agy / 'cli.log'
        link.symlink_to('log/cli-20261121_132524.log')
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'ok: {agy} contiene solo voci della lista', done.stdout)
        for target in ('/etc/passwd', '../antigravity-cli/log/cli-20261121_132524.log',
                       'brain/cli.log'):
            with self.subTest(target=target):
                link.unlink()
                link.symlink_to(target)
                done, errors = self.check()
                self.assertEqual(errors, [f'  ERRORE: {agy}/cli.log è un link a {target}, fuori '
                                          'dalla directory che AGENT_CLI_LINKS ammette per quel '
                                          'nome: devloop rifiuta i turni finché c\'è (rimuoverlo '
                                          'come root a loop fermo)'])
        # 1/codex-reviewer/R1-1: cli.log -> log/cli-1.log -> a file out of the home.
        outside = self.tmp / 'outside.log'
        outside.write_text('x\n')
        (agy / 'log/cli-1.log').symlink_to(outside)
        link.unlink()
        link.symlink_to('log/cli-1.log')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {agy}/cli.log è un link a log/cli-1.log, che non '
                                  'è un file regolare (un altro link, che potrebbe uscire dalla '
                                  'directory, o nulla): devloop rifiuta i turni finché c\'è '
                                  '(rimuoverlo come root a loop fermo)'])

    def test_the_probe_of_the_cli_files_refuses_what_the_agent_user_can_change(self):
        # The probe of check-host.sh, run as the current user who owns the temporary files.
        if os.geteuid() == 0:
            self.skipTest('root reads and writes everything')
        text = (OPS / 'host/check-host.sh').read_text()
        probe = re.search(r"^CLI_PROBE='(.*?)'$", text, re.S | re.M).group(1)

        def run(kind, path, env=None):
            return subprocess.run([BASH, '-c', probe, '_', kind, str(path)],
                                  capture_output=True, text=True, timeout=60, env=env)
        (self.agent / '.claude/CLAUDE.md').write_text('x\n')
        # #517: a directory of the CLIs is writable and sticky, but not the agent user's.
        done = run('cli', self.agent / '.claude')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'suo: {self.agent}/.claude', done.stderr)
        self.assertNotIn('sticky', done.stderr)
        self.assertNotIn('non scrivibile', done.stderr)
        (self.agent / '.codex').chmod(0o755)
        done = run('cli', self.agent / '.codex')
        self.assertIn(f'senza sticky bit: {self.agent}/.codex', done.stderr)
        (self.agent / '.codex').chmod(0o1770)
        tmp = Path(tempfile.gettempdir())  # sticky, writable, root's: accepted
        if tmp.stat().st_mode & 0o1000 and tmp.stat().st_uid == 0:
            self.assertEqual(run('cli', tmp).returncode, 0, run('cli', tmp).stderr)
        done = run('sealed', self.agent / '.claude/CLAUDE.md')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'scrivibile: {self.agent}/.claude/CLAUDE.md', done.stderr)
        self.assertIn(f'suo: {self.agent}/.claude', done.stderr)
        # Without its placeholder, a sealed entry can be created in the sticky directory.
        done = run('sealed', self.agent / '.codex/AGENTS.md')
        self.assertIn(f'creabile: {self.agent}/.codex/AGENTS.md', done.stderr)
        # agy's configuration written by the agent user: an MCP server, a plugin (#517).
        for name in ('mcp_config.json', 'config.json'):
            path = self.agent / '.gemini/config' / name
            path.write_text('{"mcpServers": {"x": {"command": "/tmp/x"}}}\n')
            done = run('sealed', path)
            self.assertEqual(done.returncode, 1, name)
            self.assertIn(f'scrivibile: {path}', done.stderr)
        done = run('sealed', self.agent / '.gemini/config/projects')
        self.assertIn(f'creabile: {self.agent}/.gemini/config/projects', done.stderr)
        self.assertEqual(run('sealed', BASH).returncode, 0)
        self.assertEqual(run('bin', BASH).returncode, 0)
        # The tools of the agent user's PATH (~/.local/bin first) are not those the probe runs.
        hostile = self.tmp / 'hostile'
        hostile.mkdir()
        for name, body in {'stat': 'echo 0', 'find': 'exit 0', 'id': 'echo 65534'}.items():
            (hostile / name).write_text(f'#!/bin/sh\n{body}\n')
            (hostile / name).chmod(0o755)
        done = run('sealed', self.agent / '.claude/CLAUDE.md',
                   env=dict(os.environ, PATH=f'{hostile}:/usr/bin:/bin'))
        self.assertIn(f'suo: {self.agent}/.claude', done.stderr)
        # A link is followed: the file it leads to, and a loop, are refused.
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir()
        (elsewhere / 'config.toml').write_text('x\n')
        (elsewhere / 'config.toml').chmod(0o444)
        (self.agent / '.codex').mkdir(exist_ok=True)
        (self.agent / '.codex/config.toml').unlink(missing_ok=True)
        (self.agent / '.codex/config.toml').symlink_to(elsewhere / 'config.toml')
        done = run('sealed', self.agent / '.codex/config.toml')
        self.assertIn(f'suo: {elsewhere}/config.toml', done.stderr)
        (self.agent / '.claude/rules').symlink_to('rules')
        done = run('sealed', self.agent / '.claude/rules')
        self.assertIn(f'link non seguibile: {self.agent}/.claude/rules', done.stderr)
        # What the agent user cannot read is refused too.
        (self.agent / '.claude/CLAUDE.md').chmod(0)
        done = run('sealed', self.agent / '.claude/CLAUDE.md')
        self.assertIn(f'illeggibile: {self.agent}/.claude/CLAUDE.md', done.stderr)

    def test_git_runs_as_the_agent_user_in_a_worktree_with_only_its_safe_directory(self):
        # #500: as devloop does, through `sudo -n -E` from devloop's user, safe.directory for
        # that worktree only; without a worktree, a warning.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'ATTENZIONE: nessun worktree in {self.state}/worktrees: git come root '
                      'non verificato', done.stdout)
        worktree = self.state / 'worktrees/issue-7'
        worktree.mkdir(parents=True)
        (worktree / '.git').write_text('gitdir: /elsewhere\n')
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        line, = [line for line in done.stdout.splitlines() if 'safe.directory' in line]
        self.assertTrue(line.startswith(
            f'  [dry-run] sudo -u {ME} -H -- /usr/bin/env GIT_CONFIG_COUNT=1 '
            f'GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0={worktree} '
            'sudo -n -E -u root -- /usr/bin/bash -c '), line)
        self.assertTrue(line.endswith(f' _ {worktree}'), line)
        self.assertIn('git\\ -C\\ \\"\\$1\\"\\ status', line)
        self.assertNotIn('*', line)
        self.assertNotIn('nessun worktree', done.stdout)

    def test_the_clis_run_a_command_with_their_shell_tool_as_the_agent_user(self):
        # #494: --version does not start the shell tool, where agy stopped with permission
        # denied; check-host has each CLI run git --version with it, as the agent user. And
        # the agent user writes what the CLIs create on first use.
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        out = done.stdout
        def q(text):  # as `run` prints an argument
            return subprocess.run([BASH, '-c', 'printf %q "$1"', '_', text], check=True,
                                  capture_output=True, text=True).stdout
        prompt = q('Run the shell command `git --version` with your shell tool, then reply with '
                   'its output only.')
        lines = {cli: [line for line in out.splitlines()
                       if f'timeout 300 {self.agent}/.local/bin/{cli} ' in line]
                 for cli in agentuser.CLIS}
        for cli, found in lines.items():
            self.assertEqual(len(found), 1, cli)
            self.assertTrue(found[0].startswith('  [dry-run] sudo -u root -H -- timeout 300 '),
                            found[0])
        settings = q('{"permissions": {"allow": ["command(git --version)"]}}')
        self.assertIn(f'agy -p {prompt} --output-format json --settings {settings}\n',
                      lines['agy'][0] + '\n')
        self.assertIn(f'claude -p {prompt} --allowedTools {q("Bash(git --version)")}\n',
                      lines['claude'][0] + '\n')
        self.assertIn(f'codex exec --skip-git-repo-check -s read-only {prompt}', lines['codex'][0])
        self.assertRegex(out, r'\[dry-run\] sudo -u root -H -- /usr/bin/bash -c .*-w.* _ '
                              + re.escape(f'{self.agent}/.gemini/antigravity-cli/bin') + '\n')

    def test_a_cli_that_cannot_run_a_command_is_an_error(self):
        # #494, with fakes of the CLIs, run as the current user, the agent user of this check.
        args = self.tmp / 'agy-args'
        for cli in ('claude', 'codex'):
            path = self.agent / '.local/bin' / cli
            path.write_text('#!/bin/sh\necho "git version 2.47.0"\n')
        agy = self.agent / '.local/bin/agy'
        denied = (f'mkdir {self.agent}/.gemini/antigravity-cli/bin: permission denied')
        agy.write_text(f'#!/bin/sh\n[ "$1" = --version ] && exit 0\n'
                       f'printf "%s\\n" "$@" > {shlex.quote(str(args))}\n'
                       f'echo "starting the shell tool"\necho {shlex.quote(denied)} >&2\nexit 1\n')
        self.fake_host('classic sudo', users=('opsdry-devloop', FAKE_SUPERVISOR))
        params = self.params(DEVLOOP_USER='opsdry-devloop', SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=ME)

        def run():
            done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
            return done, [line for line in done.stdout.splitlines()
                          if 'strumento di shell' in line]
        done, lines = run()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'  ok: claude come {ME} esegue git --version con il suo strumento di shell '
                      '(uscita 0)', lines)
        self.assertIn(f'  ok: codex come {ME} esegue git --version con il suo strumento di shell '
                      '(uscita 0)', lines)
        # #530: the outcome and the exit code, never what the CLI printed.
        failed = (f'  ERRORE: agy come {ME} non esegue git --version con il suo strumento di '
                  'shell (uscita {}; l\'output non si stampa: ripetere la prova a mano, '
                  'ops/host/migrate.md, una CLI che si ferma con permission denied)')
        self.assertIn(failed.format(1), lines)
        self.assertNotIn(denied, done.stdout + done.stderr)
        self.assertEqual(args.read_text().splitlines()[:2],
                         ['-p', 'Run the shell command `git --version` with your shell tool, '
                                'then reply with its output only.'])
        self.assertIn('{"permissions": {"allow": ["command(git --version)"]}}',
                      args.read_text().splitlines())
        # An answer without the output of the command is an error too, whatever the exit.
        agy.write_text('#!/bin/sh\necho \'{"status": "SUCCESS", "result": "I cannot."}\'\n')
        done, lines = run()
        self.assertIn(failed.format(0), lines)
        self.assertNotIn('I cannot', done.stdout + done.stderr)
        # The words without the version, or an explicit denial, are errors with exit 0 too
        # (1/codex/R1-1).
        for result in ('I cannot report the git version: the shell command failed with '
                       'permission denied.',
                       'git version 2.47.0, but mkdir bin: Permission denied'):
            answer = '{"status": "SUCCESS", "result": "' + result + '"}'
            agy.write_text('#!/bin/sh\necho ' + shlex.quote(answer) + '\n')
            done, lines = run()
            self.assertEqual(done.returncode, 1)
            self.assertIn(failed.format(0), lines)
            self.assertNotIn(result, done.stdout + done.stderr)
        agy.write_text('#!/bin/sh\necho \'{"status": "SUCCESS", "result": "git version 2.47.0"}\'\n')
        done, lines = run()
        self.assertIn(f'  ok: agy come {ME} esegue git --version con il suo strumento di shell '
                      '(uscita 0)', lines)
        self.assertEqual([line for line in lines if 'ERRORE' in line], [])

    def test_missing_system_skills_of_codex_are_an_error_that_says_what_to_do(self):
        # #743: without ~/.codex/skills/.system, codex prints a permission denied at every start
        # and the probe of its shell tool fails with the generic message. check-host says what is
        # missing and what to do, and skips that probe; --read-only too, without starting a CLI.
        (self.agent / '.codex/skills/.system').rmdir()
        command = (f'sudo -iu root {self.agent}/.local/bin/codex exec --skip-git-repo-check '
                   "-s read-only 'Reply with OK.'")
        expected = (f'  ERRORE: {self.agent}/.codex/skills/.system non esiste: codex non è stato '
                    'eseguito come root prima della chiusura, e a ogni avvio si ferma con '
                    'permission denied creando le sue skill di sistema. A loop fermo: '
                    'setup-agent-user.sh --unseal, poi codex una volta con: '
                    f'{command}; poi setup-agent-user.sh senza --unseal (ops/README.md, 5. '
                    'Utente degli agent e CLI)')
        for args in ((), ('--read-only',)):
            with self.subTest(args=args):
                done, errors = self.check(*args)
                self.assertIn(expected, errors, done.stdout)
                self.assertEqual(len(errors), 1, errors)
                self.assertNotIn('codex exec --skip-git-repo-check -s read-only Run', done.stdout)
                self.assertNotIn('codex come root', done.stdout)
        done, _ = self.check()
        self.assertIn('  prova dello strumento di shell di codex saltata: manca '
                      f'{self.agent}/.codex/skills/.system (vedi sopra)\n', done.stdout)
        # The other CLIs are still probed.
        self.assertIn(f'timeout 300 {self.agent}/.local/bin/claude ', done.stdout)
        # With the directory: ok, and the probe runs.
        (self.agent / '.codex/skills/.system').mkdir()
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout)
        self.assertIn(f'  ok: {self.agent}/.codex/skills/.system esiste\n', done.stdout)
        self.assertIn(f'timeout 300 {self.agent}/.local/bin/codex exec ', done.stdout)

    def test_the_probes_of_the_clis_print_only_the_outcome_and_the_exit_code(self):
        # #530: the full check runs --version and the shell tool of each CLI, and of their output,
        # the model's text, prints nothing: only passed or failed, with the exit code.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR))
        self.executing_sudo()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=FAKE_SUPERVISOR,
                             AGENT_USER=FAKE_AGENT)
        for status, version, denial in ((0, 'git version 2.47.0', ''),
                                        (3, '', ': permission denied'),
                                        (0, 'git version 2.47.0', ': permission denied'),
                                        (0, '', '')):
            with self.subTest(status=status, version=version, denial=denial):
                started = self.fake_clis(f'echo "{version} {MODEL_TEXT} on stdout"\n'
                                         f'echo "{MODEL_TEXT} on stderr{denial}" >&2\n'
                                         f'[ "$1" = --version ] && exit 0\nexit {status}')
                started.unlink(missing_ok=True)
                done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
                self.assertNotIn(MODEL_TEXT, done.stdout + done.stderr)
                # The probes ran: --version of the four CLIs and the shell tool of three.
                self.assertEqual(len(started.read_text().splitlines()), 7)
                out = done.stdout
                for cli in agentuser.CLIS:
                    self.assertIn(f'  ok: {cli} --version come {FAKE_AGENT} (uscita 0)\n', out)
                    if version and not denial:
                        self.assertIn(f'  ok: {cli} come {FAKE_AGENT} esegue git --version con il '
                                      'suo strumento di shell (uscita 0)\n', out)
                    else:  # a denial, or no version, is a failure even with exit 0
                        self.assertIn(f'  ERRORE: {cli} come {FAKE_AGENT} non esegue git --version '
                                      f'con il suo strumento di shell (uscita {status}; l\'output '
                                      'non si stampa', out)
                self.assertIn(f'  ok: claude --version come {FAKE_SUPERVISOR} (uscita 0)\n', out)
        # A --version that fails: its exit code, not its output.
        self.fake_clis(f'echo "{MODEL_TEXT}"\nexit 5')
        done = self.run_script('host/check-host.sh', '--no-apps', '--params', str(params))
        self.assertNotIn(MODEL_TEXT, done.stdout + done.stderr)
        self.assertIn(f'  ERRORE: codex --version come {FAKE_AGENT} non riuscito (uscita 5)\n',
                      done.stdout)
        # The only change of the host: the directory check-host creates for the probe of agy, to
        # attribute it, one per full check (#1130); here the shim of mkdir does not create it.
        residue = self.agent / '.gemini/antigravity-cli/persistent_terminals'
        self.assertEqual(self.mutating_calls(), [f'mkdir -- {residue}'] * 5)
