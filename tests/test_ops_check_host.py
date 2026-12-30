"""ops/host/check-host.sh (#1024, split from tests/test_ops.py, #977): the units of the turns of
the host and their probes, the sessions of the roles, the managed repository and the clones of the
roles, the role apps, the stream of the events, the devloop command and the file of the project,
and the git of the service.

check-host.sh runs here on a temporary installation: a ``PATH`` of shims records any command that
would change the host (``sudo``, ``systemctl``, …), and the tests check what ran. The shared
constants, functions, ``OpsTestCase`` and ``CheckHostCase`` are in ``tests/helpers/ops.py``; the
CLIs and the agent user are in ``tests/test_ops_check_host_clis.py``, the other tests of
check-host.sh in ``tests/test_ops_check_host_roles.py`` and ``tests/test_ops_check_host_keys.py``.
"""
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from helpers.ops import (BASH, DEVLOOP_KEYS, FAKE_AGENT, FAKE_COORDINATOR, FAKE_DEVLOOP, ME, OPS,
                         PREFIX, READS, STAT, CheckHostCase, operator_stop, render, roles_off)


class CheckHostInstallationTests(CheckHostCase):
    """check-host.sh on a temporary installation: the units of the turns, the sessions of the
    roles, the repository and the clones, the role apps, the stream of the events, the devloop
    command and git. The fakes and the helpers the classes of check-host.sh share are those of
    ``CheckHostCase``; the CLIs and the agent user are in ``CheckHostClisTests`` of
    ``tests/test_ops_check_host_clis.py``, the other checks in ``CheckHostRolesTests`` of
    ``tests/test_ops_check_host_roles.py`` and ``CheckHostKeysTests`` of
    ``tests/test_ops_check_host_keys.py``."""

    def sessions_section(self, *args, coordinator=False):
        """check-host.sh with ``args``, as the user of the roles: its step on the sessions of
        the roles and their heartbeats (#745)."""
        if coordinator:
            # The coordinator's user, whose probe sudo runs as the user of the tests.
            self.declare_coordinator()
            self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_COORDINATOR))
            self.executing_sudo()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--read-only', *args, '--params',
                               str(params))
        out = done.stdout
        return out[out.index('==> Sessioni dei ruoli'):out.index('==> Esito')]

    def test_the_turn_units_of_the_host(self):
        # #742, ADR 0011: systemd 257 or later, the helper and the slice of setup-agent-user.sh,
        # the directory of the /tmp of the turns root's 0700, the key of the overlay; the probes
        # of the units not with --read-only.
        helper = self.tmp / 'sbin' / 'devloop-turn-unit'
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             TURN_HELPER=str(helper))

        def systemd(version):
            self.shim('systemctl', 'case "$1" in show) if [ "$3" = Version ]; then '
                                   f'echo {version}; else echo inactive; fi ;;'
                                   ' is-enabled) echo enabled ;; *) echo active ;; esac')

        def section():
            done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params))
            out = done.stdout
            start = out.index('==> Turni in unità systemd temporanee')
            return out[start:out.index('\n==> ', start + 1)]
        # Before the step on the host: a warning, nothing else.
        systemd('255.4-1')
        out = section()
        self.assertIn('  ATTENZIONE: i turni degli agent e il comando dei test girano senza '
                      'unità systemd temporanee', out)
        self.assertNotIn('ERRORE', out)
        self.assertIn("prove delle unità saltate: il passo sull'host non è fatto", out)
        # With the key, every check counts.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text().replace(
            '[agent_user]\nname = "root"\n',
            f'[agent_user]\nname = "root"\nturn_helper = "{helper}"\n'))
        out = section()
        self.assertIn('  ERRORE: systemd 255: i turni nelle unità vogliono systemd 257 o '
                      'successivo', out)
        self.assertIn(f'  ERRORE: {helper} non esiste o è un link (setup-agent-user.sh)', out)
        self.assertIn(f'  ERRORE: {self.tmp}/systemd/devloop-turns.slice non esiste', out)
        self.assertIn(f'  ERRORE: {self.state}/turn-tmp non esiste o è un link', out)
        self.assertIn(f'  ok: {overlay} imposta [agent_user] turn_helper = "{helper}"\n', out)
        self.assertIn('prove delle unità saltate (--read-only)', out)
        # The helper installed, without the key: the key is an error too.
        overlay.write_text(overlay.read_text().replace(f'turn_helper = "{helper}"\n', ''))
        systemd('257.9-1ubuntu1')
        helper.parent.mkdir()
        helper.write_text('#!/usr/bin/bash\n')
        helper.chmod(0o644)
        (self.state / 'turn-tmp').mkdir()
        (self.state / 'turn-tmp').chmod(0o700)
        out = section()
        self.assertIn('  ok: systemd 257 (257 o successivo)\n', out)
        self.assertIn(f'  ERRORE: {helper} è 644 {ME}, deve essere 755 root', out)
        self.assertIn(f'  ERRORE: {helper} è diverso da ops/host/turn-unit.sh', out)
        self.assertIn(f'  ERRORE: {self.state}/turn-tmp è 700 {ME}, deve essere 700 root', out)
        self.assertIn(f'  ERRORE: {overlay} non imposta [agent_user] turn_helper = '
                      f'"{helper}"', out)

    def test_the_worktrees_of_the_probes_of_the_units_are_removed(self):
        # #742: turn_dir records each worktree of the probes in TURN_DIRS in the shell of
        # turn_probes, never in the subshell of a command substitution, so that the end of the
        # probes removes them all. The function, its two calls and the cleanup of check-host.sh,
        # with a sudo that runs the command as the user of the tests.
        script = (OPS / 'host/check-host.sh').read_text()
        self.assertNotRegex(script, r'\$\(\s*turn_dir\b')
        turn_id = re.search(r'^turn_id\(\) \{.*\}\n', script, re.M).group(0)
        function = re.search(r'^turn_dir\(\) \{\n.*?^\}\n', script, re.M | re.S).group(0)
        calls = re.findall(r'^    turn_dir \|\| \{.*\}\n    \w+=\$TURN_DIR\n', script, re.M)
        self.assertEqual(len(calls), 2)
        cleanup = re.search(r'^    for dir in "\$\{TURN_DIRS\[@\]\}"; do\n.*?^    done\n',
                            script, re.M | re.S).group(0)
        program = ('set -euo pipefail\nSTATE=$1\nDEVLOOP_USER=nobody\n'
                   'sudo() { shift 4; "$@"; }\nfail() { echo "fail: $*"; }\n'
                   + turn_id + function + 'TURN_DIRS=()\n'
                   + 'probes() {\n    local dir dir_b\n' + ''.join(calls)
                   + '    echo "made: $dir $dir_b"\n}\nprobes\n' + cleanup
                   + 'ls -A "$STATE/worktrees"\n')
        with tempfile.TemporaryDirectory() as tmp:
            state = Path(tmp)
            (state / 'worktrees').mkdir()
            (state / 'worktrees' / 'pr-1').mkdir()
            done = subprocess.run(['bash', '-c', program, 'check', str(state)],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            made = done.stdout.splitlines()[0].split()[1:]
            self.assertEqual(len(set(made)), 2, done.stdout)
            for path in made:
                self.assertTrue(Path(path).name.startswith('.check-turn-'), path)
                self.assertFalse(Path(path).exists(), path)
            # Only the worktree that was there before stays.
            self.assertEqual(done.stdout.splitlines()[1:], ['pr-1'])

    def test_an_open_session_of_a_role_without_a_recent_heartbeat_is_a_warning(self):
        # #745: a role whose tmux session is open, but which does not beat, may be stopped on a
        # question of its CLI: check-host.sh says so, with the command to enter the session.
        beat = self.box / 'heartbeat/supervisor'
        attach = f'entrarci con sudo -u {ME} -H tmux attach -t devloop-supervisor'
        section = self.sessions_section()
        self.assertIn(f'  nessuna sessione devloop-supervisor di {ME}: il supervisor non gira con '
                      'start-role.sh su questo host\n', section)
        self.assertNotIn('ATTENZIONE', section)
        self.sessions.write_text('devloop-supervisor\n')
        section = self.sessions_section()
        self.assertIn(f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta, ma il '
                      f'supervisor non ha un battito ({beat}): può essere fermo (per esempio '
                      f'sulla domanda di fiducia della cartella, #745); {attach}\n', section)
        beat.write_text(f'{int(time.time()) - 7300} 3600\n')
        section = self.sessions_section()
        # The minutes are those of when check-host.sh reads the beat: on a loaded host it can
        # get there more than the 20s after the write that keep them at 121.
        self.assertRegex(section, re.escape(
            f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta, ma l\'ultimo '
            f'battito ({beat}) è di ') + r'12[1-9] ' + re.escape(
                'minuti fa, più di due periodi di 3600s'))
        self.assertIn(attach, section)
        beat.write_text(f'{int(time.time()) - 130} 3600\n')
        self.assertIn('  ok: sessione devloop-supervisor aperta, battito di 2 minuti fa\n',
                      self.sessions_section())
        # A role at rest does not beat (#684), while its wait holds the lock of the rest.
        import fcntl
        beat.unlink()
        rest = self.box / 'rest/supervisor'
        rest.write_text('1798761600 riposo\n')
        with open(self.box / 'rest/supervisor.lock', 'a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            section = self.sessions_section()
        self.assertIn('  ok: sessione devloop-supervisor aperta, il supervisor ha dichiarato il '
                      'riposo dalle 2027-01-01T00:00:00Z\n', section)
        self.assertNotIn('ATTENZIONE', section)
        # A state of rest left by a session that ended, without the lock, does not hide the
        # role stopped before its first heartbeat (#745), as for the watchdog of the roles.
        rest.write_text(f'{int(time.time()) - 86400} riposo\n')
        section = self.sessions_section()
        self.assertIn(f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta e c\'è il '
                      'riposo del supervisor dalle ', section)
        self.assertIn(f', ma il lock ({self.box}/rest/supervisor.lock) non è tenuto: è il riposo '
                      'di una sessione finita, e il supervisor può essere fermo (per esempio '
                      f'sulla domanda di fiducia della cartella, #745); {attach}\n', section)
        self.assertNotIn('  ok: sessione devloop-supervisor', section)
        # Woken by the sentinel after the start of the rest, the role resumes its heartbeats
        # within REST_WAKE_TIMEOUT (300s by default); after it, it may be stopped.
        wake = self.box / 'rest/supervisor.wake'
        wake.write_text(f'{int(time.time()) - 60} casella: un messaggio\n')
        self.assertIn('  ok: sessione devloop-supervisor aperta, il supervisor a riposo dalle ',
                      self.sessions_section())
        wake.write_text(f'{int(time.time()) - 600} casella: un messaggio\n')
        section = self.sessions_section()
        self.assertIn('ma la sentinella l\'ha svegliato 10 minuti fa e dopo più di 300s '
                      f'(REST_WAKE_TIMEOUT) non ha ripreso i battiti: può essere fermo; {attach}\n',
                      section)
        # A signal before the start of the rest is not a wake: the lock decides.
        wake.write_text(f'{int(time.time()) - 90000} casella: un messaggio\n')
        self.assertIn('ma il lock (', self.sessions_section())
        wake.unlink()
        # Without --verbose the output names the parameters (#583).
        rest.unlink()
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params),
                               redacted=True)
        self.assertIn('il supervisor non ha un battito ($COORDINATION_DIR/heartbeat/supervisor)',
                      done.stdout)
        self.assertNotIn(str(self.box), done.stdout + done.stderr)

    def test_the_session_of_the_retired_coordinator_is_never_checked(self):
        # #745, #966: the coordinator is retired: its session is not probed, even with an
        # overlay that still declares it (which stops devloop, and check-host.sh says so).
        self.sessions.write_text('devloop-coordinator\n')
        (self.box / 'heartbeat/coordinator').write_text(f'{int(time.time())} 600\n')
        section = self.sessions_section(coordinator=True)
        self.assertNotIn('devloop-coordinator', section)
        self.assertIn('  nessuna sessione devloop-supervisor di', section)
        self.assertNotIn(f'sudo -u {FAKE_COORDINATOR}', (self.bin / 'sudo-log').read_text())
        # #748, R1-3: with the roles off by order of the operator the closed session is the
        # state, not an error; resume starts it again.
        self.sessions.write_text('')
        roles_off(self, self.box / 'rest', int(time.time()) - 600)
        section = self.sessions_section()
        self.assertIn('  ok: nessuna sessione devloop-supervisor di', section)
        self.assertNotIn('ERRORE', section)
        # With --dry-run, the probe is only printed.
        section = self.sessions_section('--dry-run')
        self.assertIn(f'  [dry-run] sudo -u {ME} -H -- tmux has-session -t =devloop-supervisor; '
                      f'se è aperta, il battito {self.box}/heartbeat/supervisor\n', section)

    def test_a_role_stopped_by_the_operator_is_no_error(self):
        # #819: after `devloop role stop` (#753, rest/<role>.stopped of root) the closed session
        # is the choice of the operator, read as the watchdog of the roles reads it (the
        # coordinator, whose closed session was an error, is retired with #966).
        self.sessions.write_text('')
        at = int(time.time()) - 600
        operator_stop(self, self.box / 'rest', 'supervisor', at)
        section = self.sessions_section()
        self.assertIn(f'  ok: nessuna sessione devloop-supervisor di {ME}: il supervisor è fermo '
                      "per ordine dell'operatore (devloop role stop) dal ", section)
        self.assertNotIn('ERRORE', section)

    def repository_section(self, *args):
        """check-host.sh with ``args``: its exit code and its step on the managed repository
        (#718)."""
        params = self.params(DEVLOOP_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--no-apps', *args, '--params', str(params))
        out = done.stdout
        return out[out.index('==> Repository gestito'):out.index('==> GitHub App')]

    def test_a_public_repository_asks_for_nothing_more(self):
        # #718: GitHub gives it without credentials (the git ls-remote of the fakes succeeds).
        section = self.repository_section()
        self.assertEqual(section, '==> Repository gestito: pubblico o privato (#718)\n'
                                  '  ok: GitHub dà brushtyler/devloop senza credenziali: è '
                                  'pubblico\n\n')
        section = self.repository_section('--dry-run')
        self.assertIn('  [dry-run] git ls-remote anonimo di https://github.com/brushtyler/'
                      'devloop.git; se non riesce, il repository è privato e si verifica come '
                      f'{ME}, nel clone, devloop fetch\n', section)
        self.assertFalse([call for call in self.mutating_calls() if call.startswith('git ')])

    def test_a_private_repository_needs_the_fetch_with_the_dispatcher_token(self):
        # #718: GitHub does not give it without credentials. The dispatcher's app, the clone and
        # a pinned copy are needed, then the fetch of devloop as devloop's user: devloop fetch,
        # or with --read-only devloop fetch --check, which writes nothing.
        self.shim('git', 'if [ "$1" = ls-remote ]; then exit 128; fi\n'
                         'echo "$(basename "$0") $*" >> "$OPS_TEST_CALLS"')
        overlay = self.state / 'config.local.toml'
        private = ('  GitHub non dà brushtyler/devloop senza credenziali: è privato (o GitHub non '
                   'si raggiunge)\n')
        section = self.repository_section()
        self.assertIn(private, section)
        self.assertIn("  ERRORE: un repository privato vuole l'app del dispatcher: "
                      f'[apps.dispatcher] in {overlay} (ops/README.md, «Un repository privato»)\n',
                      section)
        with overlay.open('a') as fh:
            fh.write('[apps.dispatcher]\napp_id = 1\nslug = "brushtyler-devloop-dispatcher"\n')
        clone = self.devloop / 'devloop'
        shutil.rmtree(clone / '.git', ignore_errors=True)
        self.assertIn(f'  ERRORE: {clone} non è un clone: setup-devloop.sh lo fa con il token del '
                      'dispatcher', self.repository_section())
        (clone / '.git').mkdir()
        (self.state / 'current').rmdir()
        self.assertIn(f'  ERRORE: nessuna copia fissata in {self.state}/current: fare il primo '
                      'pin', self.repository_section())
        (self.state / 'current').mkdir()
        # The launcher of the clone, which records its arguments and its directory.
        seen = self.tmp / 'launcher-args'
        launcher = clone / 'scripts/devloop-pinned'
        launcher.parent.mkdir()
        status = self.tmp / 'launcher-status'
        launcher.write_text('import os, sys\n'
                            f'open({str(seen)!r}, "a").write(os.getcwd() + " " '
                            '+ " ".join(sys.argv[1:]) + "\\n")\n'
                            f'sys.exit(int(open({str(status)!r}).read()))\n')
        status.write_text('0')
        for args, command in (((), 'fetch'), (('--read-only',), 'fetch --check')):
            with self.subTest(args=args):
                seen.unlink(missing_ok=True)
                section = self.repository_section(*args)
                self.assertIn(private, section)
                self.assertIn('  ok: fetch autenticato di brushtyler/devloop con il token del '
                              f'dispatcher (devloop {command})\n', section)
                self.assertEqual(seen.read_text(), f'{clone} {command}\n')
        status.write_text('1')
        self.assertIn('  ERRORE: fetch autenticato di brushtyler/devloop con il token del '
                      'dispatcher (devloop fetch): non riuscito\n', self.repository_section())
        self.assertFalse([call for call in self.mutating_calls() if call.startswith('git ')])

    def test_the_clone_of_each_role_updates(self):
        # #717: the clone of a role of a private repository updates with the role's app,
        # contents=read only: role-git.py check, as the role's user, from the clone of the token
        # script. A dry run does not reach GitHub: it prints the command; --no-apps skips it.
        step = '==> Aggiornamento dei clone dei ruoli (#717)\n'
        clone = self.supervisor / 'devloop'
        done, errors = self.check()
        self.assertIn(f'{step}  {clone} non è un clone: nessun aggiornamento da verificare '
                      '(setup-supervisor.sh)\n', done.stdout)
        (clone / '.git').mkdir(parents=True)
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'{step}  se brushtyler/devloop si legge senza credenziali (repository '
                      f'pubblico):\n  [dry-run] sudo -u {ME} -H -- /usr/bin/bash -c ', done.stdout)
        probe = next(line for line in done.stdout.splitlines()
                     if line.startswith(f'  [dry-run] sudo -u {ME} -H -- /usr/bin/bash -c ')
                     and 'ls-remote' in line)
        self.assertIn(r'git\ -C\ \"\$1\"\ ls-remote\ --quiet\ origin\ HEAD', probe)
        self.assertTrue(probe.endswith(f' _ {clone}'), probe)
        self.assertIn(f'  se brushtyler/devloop non si legge senza credenziali (repository '
                      f'privato, #717):\n  [dry-run] sudo -u {ME} -H -- env -C {clone} '
                      f'DEVLOOP_APP_KEY_DIR={self.supervisor}/.ghapps /usr/bin/python3 '
                      f'scripts/supervisor-token.py --state-dir {self.state} --perm contents=read '
                      f'-- /usr/bin/python3 scripts/role-git.py check {clone}\n', done.stdout)
        for flag, why in (('--no-apps', '--no-apps'), ('--read-only', '--read-only')):
            with self.subTest(flag=flag):
                done, _ = self.check(flag)
                self.assertIn(f'{step}  saltato ({why})\n', done.stdout)
                self.assertNotIn('role-git.py', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_clone_of_a_public_repository_updates_from_its_own_config(self):
        # #717, check_role_clone outside a dry run, for a repository that reads without
        # credentials: the probe runs as the role's user from the clone itself, with its own
        # config, so an origin that does not answer (here a URL rewrite of the clone to nowhere)
        # is an error, not an "ok"; it writes nothing in the clone. No network: the rewrite
        # sends the GitHub URL to a local repository, and repo_public answers yes.
        real_git = shutil.which('git')
        git_env = dict(os.environ, GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null',
                       GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@example.invalid',
                       GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@example.invalid')

        def git(*args):
            subprocess.run([real_git, *args], check=True, capture_output=True, env=git_env)

        upstream, clone = self.tmp / 'upstream', self.tmp / 'clone'
        git('init', '-q', str(upstream))
        git('-C', str(upstream), 'commit', '-q', '--allow-empty', '-m', 'first')
        git('init', '-q', str(clone))
        git('-C', str(clone), 'remote', 'add', 'origin', 'https://github.com/acme/widget.git')
        text = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        functions = [re.search(rf'^{name}\(\) {{\n.*?^}}\n', text, re.M | re.S).group(0)
                     for name in ('check_as', 'check_role_clone')]
        probe = re.search(r"^ORIGIN_PROBE=.*\n", text, re.M).group(0)
        defs = self.tmp / 'defs.sh'
        defs.write_text(probe + ''.join(functions))

        def check():
            script = (f'. {shlex.quote(str(OPS / "lib.sh"))}; . {shlex.quote(str(defs))}; '
                      'repo_public() { return 0; }; DRY_RUN=0; WARNINGS=0; FAILURES=0; '
                      'REPO=acme/widget; APP_PREFIX=acme-devloop-; STATE_PATH=/srv/state; '
                      f'check_role_clone supervisor {ME} {clone} {self.tmp}/keys '
                      f'{self.tmp}/source; echo "failures=$FAILURES"')
            return subprocess.run([BASH, '-c', script], capture_output=True, text=True,
                                  env=dict(git_env, LC_ALL='C.UTF-8'),
                                  stdin=subprocess.DEVNULL, timeout=60)

        rewrite = 'url.{}.insteadOf'
        git('-C', str(clone), 'config', rewrite.format(upstream),
            'https://github.com/acme/widget.git')
        before = sorted(p.relative_to(clone) for p in clone.rglob('*'))
        done = check()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'  ok: acme/widget si legge senza credenziali: {clone} si aggiorna con '
                      "git fetch, senza l'app supervisor\nfailures=0\n", done.stdout)
        self.assertNotIn('role-git.py', done.stdout)
        self.assertEqual(sorted(p.relative_to(clone) for p in clone.rglob('*')), before)
        # The clone's own config sends origin nowhere: an error, though GitHub reads.
        git('-C', str(clone), 'config', '--unset', rewrite.format(upstream))
        git('-C', str(clone), 'config', rewrite.format(self.tmp / 'nowhere'),
            'https://github.com/acme/widget.git')
        done = check()
        self.assertIn(f'  ERRORE: acme/widget si legge senza credenziali: {clone} si aggiorna '
                      "con git fetch, senza l'app supervisor: non riuscito\nfailures=1\n",
                      done.stdout)
        self.assertEqual(subprocess.run([real_git, '-C', str(clone), 'fetch', '-q', 'origin'],
                                        capture_output=True, env=git_env).returncode, 128)

    def role_apps_section(self, *args):
        """check-host.sh --dry-run with ``args``: its step on the role apps (#726)."""
        done, _ = self.check(*args)
        out = done.stdout
        return out[out.index('==> Permessi delle app dei ruoli'):out.index('==> Repository gestito')]

    def test_the_role_apps_are_checked_against_their_manifests(self):
        # #726: when the overlay declares the role's app, scripts/<role>-token.py --check as the
        # role's user, with its key_dir, from the clone of its token script. A dry run prints
        # it; --no-apps and --read-only skip it, as devloop apps.
        step = '==> Permessi delle app dei ruoli contro i manifest (#726)\n'
        overlay = self.state / 'config.local.toml'
        self.assertEqual(self.role_apps_section(),
                         f'{step}  {overlay} non dichiara [apps.supervisor]: il ruolo firma con '
                         "l'app del suo agent, nessuna app supervisor da verificare\n\n")
        with overlay.open('a') as fh:
            fh.write('[apps.supervisor]\napp_id = 11\nslug = "brushtyler-devloop-supervisor"\n')
        clone = self.supervisor / 'devloop'
        self.assertEqual(self.role_apps_section(),
                         f'{step}  [dry-run] sudo -u {ME} -H -- env -C {clone} '
                         f'DEVLOOP_APP_KEY_DIR={self.supervisor}/.ghapps /usr/bin/python3 '
                         f'scripts/supervisor-token.py --state-dir {self.state} --check\n\n')
        for flag in ('--no-apps', '--read-only'):
            with self.subTest(flag=flag):
                self.assertEqual(self.role_apps_section(flag), f'{step}  saltato ({flag})\n\n')
        self.assertEqual(self.mutating_calls(), [])

    def test_the_check_of_a_role_app_counts_its_outcome(self):
        # #726, check_role_app outside a dry run: the token script of the role's clone, as the
        # role's user (here the user of the tests, with no sudo), with its key_dir and the
        # project's state_dir; its exit code is the outcome. A script that predates --check is
        # a warning, not a failure of a command it does not know.
        text = (OPS / 'host/check-host.sh').read_text(encoding='utf-8')
        defs = self.tmp / 'defs.sh'
        defs.write_text(''.join(re.search(rf'^{name}\(\) {{\n.*?^}}\n', text, re.M | re.S)
                                .group(0) for name in ('check_as', 'check_role_app')))
        overlay, source = self.tmp / 'config.local.toml', self.tmp / 'source'
        overlay.write_text('[apps.coordinator]\napp_id = 7\nslug = "acme-coordinator"\n')
        (source / 'scripts').mkdir(parents=True)
        script, seen = source / 'scripts/coordinator-token.py', self.tmp / 'seen'

        def check(role='coordinator', code=0):
            run = (f'. {shlex.quote(str(OPS / "lib.sh"))}; . {shlex.quote(str(defs))}; '
                   f'DRY_RUN=0; WARNINGS=0; FAILURES=0; OVERLAY_FILE={overlay}; '
                   f'STATE_PATH=/srv/state; check_role_app {role} {ME} {self.tmp}/keys {source}; '
                   'echo "failures=$FAILURES warnings=$WARNINGS"')
            return subprocess.run([BASH, '-c', run], capture_output=True, text=True,
                                  env=dict(os.environ, LC_ALL='C.UTF-8', SEEN=str(seen),
                                           CODE=str(code)),
                                  stdin=subprocess.DEVNULL, timeout=60).stdout

        self.assertIn(f'  {overlay} non dichiara [apps.supervisor]: il ruolo firma con l\'app '
                      'del suo agent, nessuna app supervisor da verificare\n'
                      'failures=0 warnings=0\n', check('supervisor'))
        missing = (f'  ATTENZIONE: {script} manca o non ha --check (#726): i permessi dell\'app '
                   'coordinator non si verificano')
        self.assertIn(missing, check())
        script.write_text('import sys\nsys.exit(3)\n')  # a script of before #726
        out = check()
        self.assertIn(missing, out)
        self.assertIn('failures=0 warnings=1\n', out)
        script.write_text("import os, sys\nCHECK = '--check'\n"
                          "with open(os.environ['SEEN'], 'w') as fh:\n"
                          "    fh.write(' '.join([os.getcwd(), os.environ['DEVLOOP_APP_KEY_DIR'],"
                          " *sys.argv[1:]]))\n"
                          "sys.exit(int(os.environ['CODE']))\n")
        what = "l'app coordinator ha i permessi di ops/github/apps/coordinator.json (#726)"
        self.assertIn(f'  ok: {what}\nfailures=0 warnings=0\n', check())
        self.assertEqual(seen.read_text(),
                         f'{source} {self.tmp}/keys --state-dir /srv/state --check')
        self.assertIn(f'  ERRORE: {what}: non riuscito\nfailures=1 warnings=0\n', check(code=1))

    def events_acl(self, extra=''):
        """getfacl as ``acl`` gives it, and on the stream of the events (#683) the read-only
        ACLs of the supervisor (the user of the tests), with ``extra`` on its directory."""
        stream = self.state / 'events'
        self.shim('getfacl', f'for a in "$@"; do last=$a; done\necho "user::rwx"\n'
                             f'case "$last" in\n'
                             f'  "{self.devloop}") echo "user:{ME}:--x" ;;\n'
                             f'  "{self.state}/config.local.toml" | "{self.state}/project.toml")'
                             f' echo "user:{ME}:r--" ;;\n'
                             f'  "{stream}") echo "user:{ME}:r-x"; echo "default:user:{ME}:r--"'
                             f'{"; echo " + shlex.quote(extra) if extra else ""} ;;\n'
                             f'  "{stream}"/*) echo "user:{ME}:r--" ;;\n'
                             f'esac\necho "group::r-x"\necho "other::---"')
        return stream

    def test_the_stream_of_the_events_is_written_by_devloop_and_read_by_the_roles(self):
        # #683: no stream yet, a warning; then devloop's, without writing for others, and
        # readable by the supervisor with its ACLs, on the directory and on each file.
        stream = self.state / 'events'
        done, errors = self.check()
        self.assertIn(f'  ATTENZIONE: {stream} non esiste: le sveglie dei ruoli non hanno eventi',
                      done.stdout)
        self.assertEqual(errors, [])
        stream.mkdir(mode=0o750)
        for name in ('alive', 'events.log', 'id'):
            (stream / name).write_text('1\n')
            (stream / name).chmod(0o640)
        self.events_acl()
        done, errors = self.check()
        self.assertEqual(errors, [])
        for line in (f'ok: {stream}: 750, {ME}, scritto solo da devloop',
                     f'ok: {stream}/events.log: 640, {ME}, scritto solo da devloop',
                     f'ok: ACL user:{ME}:r-x su {stream}',
                     f'ok: ACL default:user:{ME}:r-- su {stream}',
                     f'ok: ACL user:{ME}:r-- su {stream}/events.log',
                     f'[dry-run] sudo -u {ME} -H -- /usr/bin/bash -c \\[\\ -r\\ \\"\\$1\\"\\ \\] '
                     f'_ {stream}/alive'):
            self.assertIn(f'  {line}\n', done.stdout)
        # Writable by others: by the group, or with an ACL.
        (stream / 'events.log').chmod(0o660)
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {stream}/events.log è 660 {ME}: il flusso è di '
                                  f'{ME} e solo devloop lo scrive'])
        (stream / 'events.log').chmod(0o640)
        self.events_acl(extra='user:mallory:rwx')
        done, errors = self.check()
        self.assertEqual(errors, [f"  ERRORE: {stream} ha un'ACL di scrittura "
                                  '(user:mallory:rwx): solo devloop scrive il flusso'])
        # Without the ACLs of the role: not readable.
        self.acl(f'user:{ME}:--x')
        done, errors = self.check()
        self.assertIn(f"  ERRORE: su {stream} serve l'ACL user:{ME}:r-x, non '' "
                      '(setup-supervisor.sh)', errors)
        self.assertIn(f"  ERRORE: su {stream} serve l'ACL default:user:{ME}:r--, non '' "
                      '(setup-supervisor.sh)', errors)
        self.assertIn(f"  ERRORE: manca l'ACL u:{ME}:r-- su {stream}/alive (setup-supervisor.sh)",
                      errors)

    def test_the_old_sudoers_rule_of_devloop_watch_is_an_error(self):
        # #683: the wake-ups read the stream; a sudoers of the roles still with devloop-pinned
        # watch is one of before, and setup-supervisor.sh installs the new one.
        sudoers = self.tmp / 'sudoers.d/devloop-supervisor'
        sudoers.parent.mkdir()
        launcher = f'/usr/bin/python3 {self.devloop}/devloop/scripts/devloop-pinned'
        sudoers.write_text(f'{ME} ALL=({ME}) NOPASSWD: \\\n    {launcher} status, \\\n'
                           f'    {launcher} watch *\n')
        done, _ = self.check()
        self.assertIn(f'  ERRORE: {sudoers} contiene ancora la regola dei sudoers per '
                      'devloop-pinned watch, tolta dal #683: rieseguire setup-supervisor.sh '
                      '(ops/host/migrate.md, "Il flusso degli eventi per le sveglie dei ruoli '
                      '(#683)")\n', done.stdout)
        sudoers.write_text(f'{ME} ALL=({ME}) NOPASSWD: \\\n    {launcher} status\n')
        done, _ = self.check()
        self.assertIn(f'  ok: {sudoers} non ha la regola dei sudoers per devloop-pinned watch '
                      '(#683)\n', done.stdout)

    def test_a_correct_installation_has_no_errors(self):
        done, errors = self.check()
        self.assertEqual(errors, [], done.stdout + done.stderr)

    def test_a_shared_file_newer_than_the_checkout_is_a_warning(self):
        # #916: the devloop command and the units of the maintenance, shared by the projects of
        # the host, installed with a higher version than this checkout's: a warning that says so
        # (the setup from here keeps them), not the one of a file to install again.
        command = self.tmp / 'bin-root/devloop'
        command.parent.mkdir()
        files = {command: render('host/devloop-command', {
            'DEVLOOP_PROJECTS_DIR': str(self.tmp / 'etc-devloop/projects')})}
        for unit in ('devloop-maintenance@.service', 'devloop-maintenance@.timer'):
            files[self.tmp / 'systemd' / unit] = (self.tmp / 'systemd' / unit).read_text()
        models = dict(zip(files, ('devloop-command', 'devloop-maintenance@.service',
                                  'devloop-maintenance@.timer')))
        for path, text in files.items():
            path.write_text(text)
        done, errors = self.check()
        for path, model in models.items():
            self.assertIn(f'  ok: {path} coincide con ops/host/{model}', done.stdout)
        for path, text in files.items():
            path.write_text(re.sub(r'(?m)^# devloop-shared-version: (\d+)$',
                                   lambda m: f'# devloop-shared-version: {int(m[1]) + 1}', text))
        done, errors = self.check()
        for path, model in models.items():
            version = int(re.search(r'(?m)^# devloop-shared-version: (\d+)$', files[path])[1])
            with self.subTest(file=model):
                self.assertIn(f'  ATTENZIONE: {path} è più recente di ops/host/{model} di questo '
                              f'checkout (versione {version + 1}, il checkout ha la {version}): '
                              'viene da un checkout più nuovo, e il setup da questo lo conserva '
                              '(#916)\n', done.stdout)
                self.assertNotIn(f'{path} è diverso da', done.stdout)
        # Without a readable version, a different file is the warning of before.
        for path, text in files.items():
            path.write_text(re.sub(r'(?m)^# devloop-shared-version: \d+\n', '', text))
        done, errors = self.check()
        for path, model in models.items():
            with self.subTest(file=model):
                self.assertIn(f'  ATTENZIONE: {path} è diverso da ops/host/{model} con questi '
                              'parametri', done.stdout)
                self.assertNotIn(f'{path} è più recente', done.stdout)

    def test_the_devloop_command_and_the_file_of_the_project_are_checked(self):
        # #588: as setup-devloop.sh generates them, root's (755 and 644), in a directory of root
        # that others cannot write. Without them the service runs all the same: a warning.
        command = self.tmp / 'bin-root/devloop'
        projects = self.tmp / 'etc-devloop/projects'
        entry = projects / 'params-_default.env'
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'==> Comando devloop: {command}, progetto _default (#588)', done.stdout)
        for path in (command, entry):
            self.assertIn(f'  ATTENZIONE: {path} non esiste o è un link: il comando devloop non '
                          "c'è per questo progetto (setup-devloop.sh)", done.stdout)
        projects.mkdir(parents=True)
        projects.chmod(0o755)
        command.parent.mkdir()
        command.write_text(render('host/devloop-command', {'DEVLOOP_PROJECTS_DIR': str(projects)}))
        command.chmod(0o755)
        clone = self.devloop / 'devloop'
        entry.write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': ME, 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': f'{self.devloop}/.local/bin:/usr/local/bin:/usr/bin:/bin',
            'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/scripts/devloop-pinned',
            'SERVICE_NAME': 'devloop', 'COORDINATION_DIR': str(self.tmp / 'coordination'),
            'STATE_PATH': f'{clone}/.devloop',
            'MAINTENANCE_TIMEOUT': '7200', 'MAINTENANCE_ACK_TIMEOUT': '300',
            # #748: the users of the roles, the root copy of the parameters, no checkout.
            'SUPERVISOR_USER': ME, 'COORDINATOR_USER': FAKE_COORDINATOR,
            'WATCHDOG_OPS_DIR': str(self.tmp / 'lib' / 'devloop-role-watchdog'),
            'ROLES_CHECKOUT': ''}))
        entry.chmod(0o644)
        # Outside root, the files are the user's: an error each, and the contents coincide.
        done, errors = self.check()
        self.assertEqual(errors, [
            f'  ERRORE: {projects} è 755 {ME}: deve essere di root e non scrivibile dal gruppo né '
            'dagli altri',
            f'  ERRORE: {command} è 755 {ME}, deve essere 755 root (setup-devloop.sh)',
            f'  ERRORE: {entry} è 644 {ME}, deve essere 644 root (setup-devloop.sh)'])
        self.assertIn(f'  ok: {command} coincide con ops/host/devloop-command', done.stdout)
        self.assertIn(f'  ok: {entry} coincide con ops/host/devloop-command-project', done.stdout)
        # As root's (a fake stat), no error; a file that others can write is one, and a file
        # different from the generated one is a warning.
        roots = '|'.join(shlex.quote(str(p)) for p in (projects, command, entry))
        self.shim('stat', f'''if [ "$1" = -c ] && [ $# -eq 3 ]; then
    case "$3" in {roots})
        mode=$({shlex.quote(STAT)} -c %a "$3")
        printf '%s\\n' "$2" | sed "s/%U/root/g; s/%a/$mode/g"; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''')
        done, errors = self.check()
        self.assertEqual(errors, [])
        self.assertIn(f'  ok: {projects} è di root, non scrivibile da altri', done.stdout)
        projects.chmod(0o777)
        entry.write_text(entry.read_text() + 'DEVLOOP_USER=root\n')
        done, errors = self.check()
        self.assertEqual(errors, [f'  ERRORE: {projects} è 777 root: deve essere di root e non '
                                  'scrivibile dal gruppo né dagli altri'])
        self.assertIn(f'  ATTENZIONE: {entry} è diverso da ops/host/devloop-command-project con questi '
                      'parametri: rieseguire setup-devloop.sh', done.stdout)
        out = done.stdout
        for role in DEVLOOP_KEYS:
            self.assertIn(f'{self.devloop}/.ghapps/{PREFIX}{role}.2026-11-18.private-key.pem: '
                          f'600, {ME}', out)
        self.assertIn(f'ok: ACL user:{ME}:--x su {self.devloop}', out)
        self.assertIn('ok: devloop è attivo', out)
        # The checks through sudo or the network are only printed.
        self.assertIn(f'[dry-run] sudo -u {ME} -H -- {READS}{self.devloop}/devloop/.devloop/'
                      'run.log\n', out)
        self.assertIn(f'[dry-run] sudo -u root -H -- {self.agent}/.local/bin/claude --version',
                      out)
        self.assertRegex(out, r'\[dry-run\] sudo .*/scripts/devloop-pinned apps')
        # The agent user reads neither the keys nor state_dir (#415).
        for path in (self.devloop / '.ghapps', self.state, self.state / 'config.local.toml'):
            self.assertIn(f'[dry-run] sudo -u root -H -- /usr/bin/bash -c ' + r"\!\ \[\ -r\ "
                          + r'\"\$1\"\ \]' + f' _ {path}\n', out)
        self.assertIn(r'\!\ \[\ -x\ \"\$1\"\ \]' + f' _ {self.devloop}/.ghapps\n', out)
        # Every other entry of state_dir is neither read nor entered (1/codex/R1-3).
        for name in ('run.log', 'current', 'config.local.toml'):
            self.assertRegex(out, r'\[dry-run\] sudo -u root -H -- /usr/bin/bash -c .*-r.*-x.* _ '
                                  + re.escape(f'{self.state}/{name}') + '\n')
        # It enters the directories of the worktrees and of the turns without writing them,
        # and writes nothing in .git (1/codex/R1-1, 1/codex/R1-2).
        for name in ('worktrees', 'agent-shared', 'agent-shared/turns', 'agent-shared/tmp',
                     'agent-shared/schemas'):
            self.assertRegex(out, r'\[dry-run\] sudo -u root -H -- /usr/bin/bash -c .*\\!\\ '
                                  r'\\\[\\ -w.* _ ' + re.escape(f'{self.state}/{name}') + '\n')
        self.assertRegex(out, r'-writable.* _ ' + re.escape(f'{self.devloop}/devloop/.git') + '\n')
        self.assertIn(f'ok: {self.state}/config.local.toml imposta [agent_user] name = "root"',
                      out)
        self.assertEqual(self.mutating_calls(), [])

    def test_an_overlay_readable_by_everyone_is_a_warning(self):
        # #573: the overlay names trusted_users, app_id and key_dir; 600, or 640 with the ACL of
        # a role, it is read by no other user of the host.
        overlay = self.state / 'config.local.toml'
        warning = f'  ATTENZIONE: {overlay} è leggibile da tutti (-rw-r--r--)'
        for mode, warned in ((0o600, False), (0o640, False), (0o644, True)):
            with self.subTest(mode=oct(mode)):
                overlay.chmod(mode)
                done, errors = self.check()
                self.assertEqual(errors, [], done.stdout)
                if warned:
                    self.assertIn(warning, done.stdout)
                else:
                    self.assertNotIn(f'{overlay} è leggibile da tutti', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def git_section(self, *args, user=ME, git='', redacted=False):
        """check-host.sh --read-only with ``args``, devloop's user ``user`` and a DEVLOOP_PATH
        whose first directory has a ``git`` with the body ``git`` (none if empty): its step on
        the git of the service (#735)."""
        gitbin = self.tmp / 'service-bin'
        gitbin.mkdir(exist_ok=True)
        (gitbin / 'git').unlink(missing_ok=True)
        if git:
            (gitbin / 'git').write_text(f'#!/bin/sh\n{git}\n')
            (gitbin / 'git').chmod(0o755)
        # Without a git in its first directory, only an empty directory: no git of the host.
        path = f'{gitbin}:/usr/bin:/bin' if git else str(gitbin)
        params = self.params(DEVLOOP_USER=user, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
                             DEVLOOP_PATH=path)
        done = self.run_script('host/check-host.sh', '--read-only', *args, '--params',
                               str(params), redacted=redacted)
        out = done.stdout
        start = out.index('==> git di ')
        return done, out[start:out.index('==> Utenti', start)]

    def test_the_git_of_the_service_path_must_be_2_38_or_later(self):
        # #735: devloop tick and run need git 2.38 or later; check-host.sh runs git --version
        # as devloop's user with the PATH of the service (DEVLOOP_PATH) and reports an older one.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_DEVLOOP))
        step = f'==> git di {ME} con DEVLOOP_PATH: 2.38 o successivo (#735)\n'
        fix = ('installare git 2.38 o successivo in una directory di DEVLOOP_PATH '
               '(ops/README.md, «Piattaforma verificata»)')
        for version in ('2.38.0', '2.38.0.vendor.1', '2.47.3', '3.0.0', '10.1'):
            with self.subTest(version=version):
                done, section = self.git_section(git=f'echo "git version {version}"')
                self.assertEqual(section, f'{step}  ok: git di {ME} con DEVLOOP_PATH: '
                                          f'{version}\n\n')
        for version in ('2.37.9', '2.9.5', '1.99.0', '2.037.1'):
            with self.subTest(version=version):
                done, section = self.git_section(git=f'echo "git version {version}"')
                self.assertEqual(section, f'{step}  ERRORE: git di {ME} con DEVLOOP_PATH è '
                                          f'{version}: devloop tick e run vogliono 2.38 o '
                                          f'successivo; {fix}\n\n')
                self.assertEqual(done.returncode, 1)
        # A git that fails, or none in DEVLOOP_PATH, and one that does not say its version.
        for git, status in (('exit 3', 3), ('', 127)):
            with self.subTest(git=git):
                done, section = self.git_section(git=git)
                self.assertEqual(section, f'{step}  ERRORE: git --version come {ME} con '
                                          f'DEVLOOP_PATH non riuscito (uscita {status}): '
                                          f'{fix}\n\n')
        done, section = self.git_section(git='echo "something else 2.40"')
        self.assertEqual(section, f'{step}  ERRORE: git --version come {ME} con DEVLOOP_PATH '
                                  f'non dice la versione: {fix}\n\n')
        # The git is the one of DEVLOOP_PATH, not of the PATH of check-host.sh.
        done, section = self.git_section(git='echo "git version 2.30.0"')
        self.assertIn('è 2.30.0', section)
        self.assertNotIn('git --version', self.mutating_calls())
        # As devloop's user when check-host.sh runs as another (root, on the host).
        log = self.executing_sudo()
        done, section = self.git_section(user=FAKE_DEVLOOP, git='echo "git version 2.40.1"')
        self.assertIn(f'  ok: git di {FAKE_DEVLOOP} con DEVLOOP_PATH: 2.40.1\n', section)
        self.assertIn(f'sudo -u {FAKE_DEVLOOP} -H -- /usr/bin/env', log.read_text().splitlines())
        # With --dry-run, the command is only printed.
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_DEVLOOP))
        done, section = self.git_section('--dry-run', user=FAKE_DEVLOOP,
                                         git='echo "git version 2.30.0"; exit 9')
        self.assertEqual(section, f'==> git di {FAKE_DEVLOOP} con DEVLOOP_PATH: 2.38 o '
                                  f'successivo (#735)\n  [dry-run] sudo -u {FAKE_DEVLOOP} -H -- '
                                  '/usr/bin/env '
                                  f'PATH={self.tmp}/service-bin:/usr/bin:/bin git --version\n\n')
        # Without --verbose, the output names the parameters (#583).
        done, section = self.git_section(git='echo "git version 2.37.0"', redacted=True)
        self.assertIn('ERRORE: git di', section)
        self.assertNotIn(str(self.tmp), done.stdout + done.stderr)
