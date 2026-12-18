"""Recovery, bounded retry, rollback verification and isolation for ``devloop role switch`` (#1098).

Covers:
- backup and restore of the overlay preserving owner, mode and ACL (#885, #1098);
- per-project serialization via ``restart_lock`` (#950) and respect for pause, maintenance,
  roles-off, operator stop and in-progress actions;
- shared-user isolation: a separate tmux configuration session of another project does not block
  the switch and stays intact, while a truly ambiguous process outside any session refuses the
  switch and stays intact;
- attributed startup verification (``DEVLOOP_ROLE_START_ID`` + ``heartbeat/supervisor.session``)
  and helper-access checks (``start-role.sh --check`` / ``--check-helpers`` and failure diagnosis);
- durable switch state (``rest/supervisor.switch``), single explicit retry (``role retry``) whose
  counter survives interruptions and re-runs, verified rollback (``role rollback``) and explicit
  reporting when both available profiles are blocked, plus documentation and migration guide.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
``tests/test_ops_inventory.py``): its tests are new.
"""
import json
import os
import shlex
import shutil
import stat
import subprocess
import textwrap
import threading
import time
import tomllib
import unittest
from pathlib import Path

import doc_contracts as docs
from helpers.ops import (BASH, FAKE_SUPERVISOR, GROUP, ME, OPS, ROLE_RUNBOOKS, ROOT, STAT,
                         DevloopCommandCase, OpsTestCase)


class RoleSwitchRecoveryTests(DevloopCommandCase):
    """``devloop role switch|retry|rollback|status`` recovery, serialization and isolation (#1098)."""

    ROLE_OVERLAY = textwrap.dedent('''\
        # The overlay of the tests.
        [run]
        rest_dir = "/coordination/rest"

        [roles.supervisor]
        # The supervisor actor.
        name = "claude-supervisor"
        kind = "claude"
        provider = "anthropic"
        model = "claude-opus-5-5"
        ''')

    def setup_role_project(self, name='widget'):
        """Set up a simulated project for ``devloop role``, treating root-written files under
        ``rest/`` created by ``devloop-command`` (``supervisor.switch``) as root-owned unless a
        test explicitly marks them untrusted."""
        self.roles_project(name)
        for real in ('chown', 'setfacl', 'mkdir'):
            (self.bin / real).unlink()
        self.box = self.rest.parent
        for sub in ('heartbeat', 'to-supervisor/done', 'to-operator/done'):
            (self.box / sub).mkdir(parents=True)
        self.state_dir = self.tmp / 'clones' / name / '.devloop'
        self.state_dir.mkdir()
        self.overlay = self.state_dir / 'config.local.toml'
        self.overlay.write_text(self.ROLE_OVERLAY)
        self.overlay.chmod(0o600)
        self.procs = self.tmp / 'procs'
        self.procs.mkdir()
        self.journal = self.tmp / 'journal'
        self.action = self.tmp / 'action'
        self.proc = self.tmp / 'proc'
        self.proc.mkdir()
        self.switch_file = self.rest / 'supervisor.switch'
        self.untrusted_switch = self.tmp / 'untrusted-switch'
        self.root_rest_files = set()
        self.install_stat_shim()

        suffix = '' if name == '_default' else f'-{name}'
        host = self.checkout / 'ops/host'
        q = shlex.quote
        (host / 'start-role.sh').write_text(f'''#!/bin/bash
echo "start-role $*" >> "$OPS_TEST_CALLS"
role=${{@: -1}} check=0 cli=''
while [ $# -gt 0 ]; do
    case $1 in --check) check=1 ;; --cli) cli=$2; shift ;; --params | --model) shift ;; esac
    shift
done
cur_cli=$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["roles"][sys.argv[2]]["kind"])' {q(str(self.overlay))} "$role" 2>/dev/null || true)
if [ "$check" = 1 ]; then
    [ -n "$cli" ] || cli=$cur_cli
    if [ -e {q(str(self.failing))}/check-$cli ]; then
        echo "  da fare: prerequisiti mancanti per $cli"; exit 1
    fi
    if [ -e {q(str(self.failing))}/helpers ]; then
        echo "  da fare: accesso in lettura a \\$SUPERVISOR_OPS_DIR/host/role-wait.sh per supervisor-set"
        echo "errore di accesso agli helper del supervisor" >&2
        exit 1
    fi
    echo "  ok: $cli pronta"; exit 0
fi
if [ -e {q(str(self.failing))}/start-$cur_cli ] || [ -e {q(str(self.failing))}/"$role" ]; then
    mkdir -p {q(str(self.sessions))}/supervisor-set
    : > {q(str(self.sessions))}/supervisor-set/devloop-$role{suffix}
    echo "start-role.sh: il $role non ha scritto il primo battito entro 300s" >&2
    exit 1
fi
mkdir -p {q(str(self.sessions))}/supervisor-set
: > {q(str(self.sessions))}/supervisor-set/devloop-$role{suffix}
if [ -e {q(str(self.tmp / 'drop-service-on-start'))} ]; then
    : > {q(str(self.tmp / 'inactive'))}
fi
if [ ! -e {q(str(self.tmp / 'no-beat-file'))} ]; then
    echo "$(date +%s) 300" > {q(str(self.box))}/heartbeat/"$role"
fi
echo "Sessione avviata"
''')
        (host / 'start-role.sh').chmod(0o755)
        self.shim('sudo', f'''if [ "$1" = -u ] && [ "$3" = -H ] && [ "$4" = -- ] && [ "$5" = tmux ]; then
    d={q(str(self.sessions))}/"$2"
    case "$6" in
        has-session) [ -e "$d/${{8#=}}" ]; exit ;;
        kill-session) echo "kill-session $2 $8" >> "$OPS_TEST_CALLS"; [ -e "$d/${{8#=}}.stuck" ] || rm -f "$d/${{8#=}}"; exit 0 ;;
        list-sessions) ls "$d" 2>/dev/null | grep -v '\\.stuck$'; exit 0 ;;
        list-panes) cat "$d/${{9#=}}" 2>/dev/null ;;
    esac
    exit
fi
{self.launcher_shim()}''')
        self.shim('ps', f'''[ "$1" = -u ] && [ "$3" = -o ] || exit 2
f={q(str(self.procs))}/"$2"
[ -s "$f" ] || exit 1
case "$4" in
    pid=,args=) awk '{{ out = $1; for (i = 3; i <= NF; i++) out = out " " $i; print out }}' "$f" ;;
    pid=,ppid=) awk '{{ print $1, $2 }}' "$f" ;;
    pid=) awk '{{ print $1 }}' "$f" ;;
esac''')
        self.shim('kill', f'''sig=$1; shift
echo "kill $sig $*" >> "$OPS_TEST_CALLS"
case $sig in -STOP | -CONT) exit 0 ;; esac
for pid; do
    for f in {q(str(self.procs))}/*; do
        grep -v "^$pid " "$f" > "$f.new"; mv "$f.new" "$f"
    done
done''')
        self.shim('logger', f'echo "$*" >> {q(str(self.journal))}')
        self.shim('systemctl', f'''case $1 in
    stop)
        while [ "$(cat {q(str(self.action))} 2>/dev/null)" = running ]; do sleep 0.1; done
        echo "systemctl stop $2 (azione: $(cat {q(str(self.action))} 2>/dev/null || echo nessuna))" >> "$OPS_TEST_CALLS" ;;
    is-active) [ ! -e {q(str(self.tmp / 'inactive'))} ] ;;
    is-enabled) [ ! -e {q(str(self.tmp / 'disabled'))} ] ;;
    *) echo "systemctl $*" >> "$OPS_TEST_CALLS" ;;
esac''')
        text = self.command.read_text()
        self.lock = self.tmp / 'role-boot.lock'
        for old, new in (('\nSTART_CHECK=5\n', '\nSTART_CHECK=0\n'),
                         ('\nROLE_KILL_WAIT=10\n', '\nROLE_KILL_WAIT=1\n'),
                         ('\nROLE_BOOT_LOCK=/run/devloop-role-boot.lock\n',
                          f'\nROLE_BOOT_LOCK={q(str(self.lock))}\n'),
                         ('\nROLE_PROC=/proc\n', f'\nROLE_PROC={q(str(self.proc))}\n')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.command.write_text(text)

    def install_stat_shim(self):
        q = shlex.quote
        projects = q(str(self.projects))
        sw = q(str(self.switch_file))
        untrusted = q(str(self.untrusted_switch))
        extra = ' '.join(q(str(p)) for p in sorted(self.root_rest_files))
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "${{OPS_TEST_OWNER:-0}} $({q(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$3" = -- ]; then
    if [ "$4" = {sw} ] && [ ! -e {untrusted} ]; then
        echo 0; exit 0
    fi
    for p in {extra}; do
        [ "$4" = "$p" ] && {{ echo 0; exit 0; }}
    done
fi
exec {q(STAT)} "$@"''')

    def mark_root_rest(self, *paths):
        self.root_rest_files.update(paths)
        self.install_stat_shim()

    def role(self, *args, **environ):
        environ.setdefault('SUDO_UID', str(os.getuid()))
        environ.setdefault('SUDO_USER', 'operatore')
        return self.devloop('--project', 'widget', 'role', *args, **environ)

    def processes(self, user, *lines):
        (self.procs / user).write_text(''.join(f'{line}\n' for line in lines))

    def came_from(self, session, *pids):
        for pid in pids:
            (self.proc / str(pid)).mkdir(exist_ok=True)
            (self.proc / str(pid) / 'environ').write_bytes(
                b'PATH=/usr/bin:/bin\0DEVLOOP_ROLE_SESSION=' + session.encode() + b'\0HOME=/x\0')

    def backups(self):
        return sorted(self.state_dir.glob('config.local.toml.role-*.bak'))

    def table(self, role='supervisor'):
        return tomllib.loads(self.overlay.read_text())['roles'].get(role)

    def parse_switch_state(self):
        out = {}
        for line in self.switch_file.read_text().splitlines():
            if '=' in line:
                k, v = line.split('=', 1)
                out[k] = v
        return out

    def test_successful_switch_preserves_backup_acl_and_clears_state(self):
        self.setup_role_project()
        getfacl, setfacl = shutil.which('getfacl'), shutil.which('setfacl')
        has_acl = False
        if getfacl and setfacl:
            (self.bin / 'getfacl').unlink(missing_ok=True)
            if subprocess.run([setfacl, '-m', f'u:{ME}:r--', str(self.overlay)],
                              capture_output=True).returncode == 0:
                has_acl = True
                acl_before = subprocess.run(
                    [getfacl, '-p', '--omit-header', str(self.overlay)],
                    capture_output=True, text=True, check=True).stdout
        self.open_session('supervisor')
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table()['kind'], 'codex')
        self.assertFalse(self.switch_file.exists())
        [backup] = self.backups()
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode),
                         stat.S_IMODE(self.overlay.stat().st_mode))
        if has_acl:
            for path in (backup, self.overlay):
                got = subprocess.run([getfacl, '-p', '--omit-header', str(path)],
                                     capture_output=True, text=True, check=True).stdout
                self.assertEqual(got, acl_before)
        # Status is clean without any pending switch line.
        st = self.role('status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertNotIn('cambio di profilo', st.stdout)

    def test_service_failure_persists_state_allows_one_retry_and_succeeds(self):
        self.setup_role_project()
        (self.tmp / 'inactive').touch()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('Fase raggiunta: service_failed', done.stderr)
        self.assertIn('retry usati: 0/1', done.stderr)
        self.assertIn('role retry supervisor', done.stderr)
        self.assertIn('role rollback supervisor', done.stderr)
        self.assertTrue(self.switch_file.exists())
        state = self.parse_switch_state()
        self.assertEqual(state['state'], 'failed')
        self.assertEqual(state['phase'], 'service_failed')
        self.assertEqual(state['attempts'], '1')
        self.assertEqual(state['retries'], '0')
        self.assertEqual(state['max_retries'], '1')

        # role status shows the failed switch, phase, counter, backup and recovery commands.
        st = self.role('status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn('cambio di profilo fallito', st.stdout)
        self.assertIn('fase: service_failed', st.stdout)
        self.assertIn('retry usati: 0/1', st.stdout)
        self.assertIn('role retry supervisor', st.stdout)

        # Re-running role switch (even with the same CLI/model) refuses instead of saying
        # "niente da cambiare" or resetting the counter.
        again = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(again.returncode, 2, again.stdout + again.stderr)
        self.assertIn('non azzera il contatore', again.stderr)
        self.assertNotIn('niente da cambiare', again.stdout)
        self.assertEqual(self.parse_switch_state()['retries'], '0')

        # role start is also refused while an interrupted switch is pending.
        start = self.role('start', 'supervisor')
        self.assertEqual(start.returncode, 2, start.stdout + start.stderr)
        self.assertIn('cambio di profilo interrotto', start.stderr)

        # Dry-run retry does not consume the single retry.
        dry = self.role('retry', 'supervisor', '--dry-run')
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn('[dry-run] riprenderei il cambio claude/claude-opus-5-5 -> codex/gpt-6.1-sol',
                      dry.stdout)
        self.assertEqual(self.parse_switch_state()['retries'], '0')

        # Fix the service and run the single explicit retry -> succeeds and clears state!
        (self.tmp / 'inactive').unlink()
        retry = self.role('retry', 'supervisor')
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertIn('role retry supervisor riuscito (tentativo 2): codex, modello gpt-6.1-sol',
                      retry.stdout)
        self.assertFalse(self.switch_file.exists())
        self.assertEqual(self.table()['kind'], 'codex')
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())

    def test_repeated_retry_exhausts_limit_survives_interruption_and_never_auto_rollbacks(self):
        self.setup_role_project()
        (self.failing / 'start-codex').touch()
        # Initial switch fails at session start (open session without heartbeat).
        first = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(first.returncode, 2, first.stdout + first.stderr)
        self.assertEqual(self.parse_switch_state()['phase'], 'start_failed')
        self.assertEqual(self.parse_switch_state()['retries'], '0')
        # Session was left open for diagnosis, overlay stays on codex (no auto-rollback).
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())
        self.assertEqual(self.table()['kind'], 'codex')

        # First (and only) explicit retry: closes the stuck session, retries start-role, fails.
        self.calls.unlink()
        retry1 = self.role('retry', 'supervisor')
        self.assertEqual(retry1.returncode, 2, retry1.stdout + retry1.stderr)
        self.assertIn('Retry esaurito (1/1)', retry1.stderr.replace('retry esaurito', 'Retry esaurito'))
        self.assertIn('Nessun ripristino automatico', retry1.stderr)
        self.assertIn('role rollback supervisor', retry1.stderr)
        self.assertEqual(self.table()['kind'], 'codex')
        self.assertIn('kill-session supervisor-set =devloop-supervisor-widget', self.mutating_calls())
        state = self.parse_switch_state()
        self.assertEqual(state['state'], 'retry_exhausted')
        self.assertEqual(state['attempts'], '2')
        self.assertEqual(state['retries'], '1')

        # Second retry is refused immediately without touching anything or calling start-role.
        self.calls.unlink()
        retry2 = self.role('retry', 'supervisor')
        self.assertEqual(retry2.returncode, 2, retry2.stdout + retry2.stderr)
        self.assertIn('retry esaurito (1/1', retry2.stderr)
        self.assertEqual(self.mutating_calls(), [])

        # Re-running role switch also refuses and does NOT reset the counter.
        sw2 = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw2.returncode, 2, sw2.stdout + sw2.stderr)
        self.assertIn('ha esaurito il retry (1/1', sw2.stderr)
        self.assertEqual(self.mutating_calls(), [])

        # Simulating an interruption mid-retry (state=in_progress with retries=1): re-running retry
        # still sees retries=1 and refuses.
        text = self.switch_file.read_text().replace('state=retry_exhausted', 'state=in_progress')
        self.switch_file.write_text(text)
        retry3 = self.role('retry', 'supervisor')
        self.assertEqual(retry3.returncode, 2, retry3.stdout + retry3.stderr)
        self.assertIn('retry esaurito (1/1', retry3.stderr)

    def test_verified_rollback_restores_overlay_acl_service_and_previous_profile(self):
        self.setup_role_project()
        acl_log = self.tmp / 'acl-ops'
        q = shlex.quote
        self.shim('getfacl', f'echo "getfacl $*" >> {q(str(acl_log))}\n'
                             f'echo "user::rw-"\necho "user:supervisor-set:r--"\n'
                             'echo "group::---"\necho "mask::r--"\necho "other::---"')
        self.shim('setfacl', f'echo "setfacl $*" >> {q(str(acl_log))}\ncat >/dev/null')
        old_overlay = self.overlay.read_text()
        (self.failing / 'start-codex').touch()
        failed = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(failed.returncode, 2, failed.stdout + failed.stderr)
        [backup] = self.backups()
        self.assertEqual(self.table()['kind'], 'codex')

        # Simulate an in-progress action of devloop that rollback's systemctl stop must wait for.
        self.action.write_text('running')
        timer = threading.Timer(0.6, self.action.write_text, ('finita',))
        timer.start()
        self.addCleanup(timer.cancel)
        self.calls.unlink()
        acl_log.unlink()

        rb = self.role('rollback', 'supervisor')
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertIn('role rollback supervisor riuscito e verificato', rb.stdout)
        self.assertEqual(self.overlay.read_text(), old_overlay)
        self.assertEqual(self.table()['kind'], 'claude')
        self.assertFalse(self.switch_file.exists())
        self.assertTrue(backup.exists())
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())
        self.assertTrue((self.box / 'heartbeat/supervisor').exists())
        self.assertIn('systemctl stop devloop@widget (azione: finita)', self.mutating_calls())
        self.assertIn('systemctl start devloop@widget', self.mutating_calls())
        # ACL was copied from the backup during restore.
        acl_ops = acl_log.read_text()
        self.assertIn(f'getfacl -p -- {backup}', acl_ops)
        self.assertIn('setfacl --set-file=- -- ', acl_ops)

    def test_both_profiles_blocked_is_reported_explicitly_and_recoverable(self):
        self.setup_role_project()
        (self.failing / 'start-codex').touch()
        (self.failing / 'start-claude').touch()
        sw = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw.returncode, 2, sw.stdout + sw.stderr)
        rb = self.role('rollback', 'supervisor')
        self.assertEqual(rb.returncode, 2, rb.stdout + rb.stderr)
        self.assertIn('entrambi i profili disponibili sono bloccati', rb.stderr)
        self.assertIn('Profilo di destinazione (codex, modello gpt-6.1-sol) fallito', rb.stderr)
        self.assertIn('Ripristino del profilo precedente (claude, modello claude-opus-5-5) fallito',
                      rb.stderr)
        state = self.parse_switch_state()
        self.assertEqual(state['state'], 'both_blocked')
        self.assertEqual(state['phase'], 'rollback_failed')

        # role status explicitly surfaces both profiles blocked.
        st = self.role('status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn('entrambi i profili disponibili sono bloccati', st.stdout)
        # role retry and role switch remain refused while both profiles are blocked.
        for args in (('retry', 'supervisor'),
                     ('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')):
            res = self.role(*args)
            self.assertEqual(res.returncode, 2)
            self.assertIn('entrambi i profili disponibili sono bloccati', res.stderr)

        # Once the previous profile is fixed, rollback completes and clears the state.
        (self.failing / 'start-claude').unlink()
        rb2 = self.role('rollback', 'supervisor')
        self.assertEqual(rb2.returncode, 0, rb2.stdout + rb2.stderr)
        self.assertFalse(self.switch_file.exists())
        self.assertEqual(self.table()['kind'], 'claude')

    def test_rollback_post_health_check_catches_service_dropping_after_start(self):
        self.setup_role_project()
        (self.failing / 'start-codex').touch()
        sw = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw.returncode, 2, sw.stdout + sw.stderr)
        # Service drops right after the restored session starts -> post-rollback health check fails.
        (self.tmp / 'drop-service-on-start').touch()
        rb = self.role('rollback', 'supervisor')
        self.assertEqual(rb.returncode, 2, rb.stdout + rb.stderr)
        self.assertIn('entrambi i profili disponibili sono bloccati', rb.stderr)
        self.assertIn('verifica salute dopo il ripristino non riuscita: devloop@widget non è attivo',
                      rb.stderr)
        self.assertEqual(self.parse_switch_state()['state'], 'both_blocked')

    def test_helper_access_error_refuses_switch_before_any_change(self):
        self.setup_role_project()
        self.open_session('supervisor')
        (self.failing / 'helpers').touch()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('errore di accesso agli helper', done.stderr)
        self.assertIn('nessuna modifica', done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        self.assertFalse(self.switch_file.exists())

    def test_shared_user_separate_config_session_succeeds_while_ambiguous_process_is_kept(self):
        self.setup_role_project()
        # Target project session (widget), plus a separate tmux config session of another project
        # (config-gadget) whose claude process has NO DEVLOOP_ROLE_SESSION in its environment.
        (self.sessions / 'supervisor-set').mkdir()
        (self.sessions / 'supervisor-set/devloop-supervisor-widget').write_text('100\n')
        (self.sessions / 'supervisor-set/config-gadget').write_text('700\n')
        self.processes('supervisor-set',
                       '100 1 bash -c role-wait',
                       '101 100 claude --model claude-opus-5-5',
                       '102 1 claude --resume',
                       '700 1 bash -l',
                       '701 700 claude --login',
                       '800 1 claude --daemon')
        self.came_from('devloop-supervisor-widget', 102)
        self.came_from('devloop-supervisor-gadget', 800)

        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table()['kind'], 'codex')
        # Only widget's session and attributable process (100, 101, 102) were terminated;
        # config-gadget (700, 701) and gadget daemon (800) remain intact!
        kill_calls = ' '.join(c for c in self.mutating_calls() if c.startswith('kill '))
        for pid in ('100', '101', '102'):
            self.assertIn(pid, kill_calls)
        for pid in ('700', '701', '800'):
            self.assertNotIn(pid, kill_calls)
        self.assertTrue((self.sessions / 'supervisor-set/config-gadget').exists())
        remaining = (self.procs / 'supervisor-set').read_text()
        self.assertIn('701 700 claude --login\n', remaining)
        self.assertIn('800 1 claude --daemon\n', remaining)

        # Now add a truly ambiguous codex process (PPID 1, outside every tmux session, no
        # DEVLOOP_ROLE_SESSION): switching back MUST refuse before changing anything and keep it!
        self.calls.unlink()
        self.processes('supervisor-set',
                       '700 1 bash -l',
                       '701 700 claude --login',
                       '900 1 codex app-server')
        before = self.overlay.read_text()
        refused = self.role('switch', 'supervisor', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('senza la sessione dei ruoli da cui vengono (900)', refused.stderr)
        self.assertIn('Nessuna modifica', refused.stderr)
        self.assertEqual(self.overlay.read_text(), before)
        self.assertIn('900 1 codex app-server\n', (self.procs / 'supervisor-set').read_text())
        self.assertNotIn('kill ', ' '.join(self.mutating_calls()))

    def test_respects_pause_maintenance_roles_off_stop_and_per_project_serialization(self):
        self.setup_role_project()
        now = int(time.time())

        # 1. Operator stop blocks role switch with zero changes.
        stopped = self.rest / 'supervisor.stopped'
        stopped.write_text(f'{now} fermato operatore\n')
        self.mark_root_rest(stopped)
        res = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn("è fermato dall'operatore", res.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.mutating_calls(), [])
        stopped.unlink()

        # 2. Maintenance blocks role switch with zero changes.
        maint = self.rest / 'maintenance'
        maint.write_text(f'{now} manutenzione - Sezione\n')
        self.mark_root_rest(maint)
        res = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(res.returncode, 2)
        self.assertIn('è in manutenzione', res.stderr)
        maint.unlink()

        # 3. Plain pause (without roles-off): switch and rollback leave service stopped!
        pause = self.rest / 'pause'
        pause.write_text(f'{now} pausa\n')
        self.mark_root_rest(pause)
        (self.tmp / 'inactive').touch()
        (self.failing / 'start-codex').touch()
        sw = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw.returncode, 2, sw.stdout + sw.stderr)
        self.assertNotIn('systemctl ', ' '.join(self.mutating_calls()))
        self.calls.unlink()
        rb = self.role('rollback', 'supervisor')
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertNotIn('systemctl ', ' '.join(self.mutating_calls()))
        self.assertFalse(self.switch_file.exists())
        pause.unlink()
        (self.tmp / 'inactive').unlink()
        (self.failing / 'start-codex').unlink()

        # 4. Per-project serialization via restart_lock: held lock blocks concurrent role switch,
        # and start-role.sh does not inherit fd 8.
        lock = self.tmp / 'devloop-role-restart-widget.lock'
        text = self.command.read_text()
        self.assertIn('\nROLE_RESTART_WAIT=900\n', text)
        self.command.write_text(text.replace('\nROLE_RESTART_WAIT=900\n', '\nROLE_RESTART_WAIT=1\n'))
        holder = subprocess.Popen(['flock', '-o', '-x', str(lock), 'sleep', '30'])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline)
            time.sleep(0.05)
        self.calls.unlink(missing_ok=True)
        blocked = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(blocked.returncode, 2, blocked.stdout + blocked.stderr)
        self.assertIn('il lock del riavvio periodico', blocked.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.mutating_calls(), [])
        holder.kill()
        holder.wait()

        # Verify fd 8 is closed in start-role.sh when role switch runs.
        fd_mark = self.tmp / 'fd-check'
        script = self.checkout / 'ops/host/start-role.sh'
        script.write_text(script.read_text().replace(
            'echo "Sessione avviata"',
            f'[ -e /proc/$$/fd/8 ] && echo fd8 > {shlex.quote(str(fd_mark))} || echo clean > {shlex.quote(str(fd_mark))}\n'
            'echo "Sessione avviata"'))
        ok = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual(fd_mark.read_text().strip(), 'clean')
        self.assertEqual(subprocess.run(['flock', '-n', str(lock), 'true']).returncode, 0)

    def test_untrusted_switch_state_is_ignored_and_boot_skips_pending_switch(self):
        self.setup_role_project()
        (self.failing / 'start-codex').touch()
        sw = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw.returncode, 2, sw.stdout + sw.stderr)
        # role boot does not auto-open a supervisor with a pending interrupted switch.
        self.calls.unlink()
        (self.sessions / 'supervisor-set/devloop-supervisor-widget').unlink()
        boot = self.devloop('--project', 'widget', 'role', 'boot',
                            '--operator-uid', str(os.getuid()))
        self.assertEqual(boot.returncode, 0, boot.stdout + boot.stderr)
        self.assertIn('ha un cambio di profilo interrotto', boot.stdout)
        self.assertEqual(self.mutating_calls(), [])

        # A non-root switch file is ignored by role status and rejected by role retry/rollback.
        self.untrusted_switch.touch()
        st = self.role('status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn('non valido o non di root: ignorato', st.stdout)
        for act in ('retry', 'rollback'):
            res = self.role(act, 'supervisor')
            self.assertEqual(res.returncode, 2)
            self.assertIn('nessun cambio di profilo interrotto', res.stderr)

    def install_simulated_owner_chown(self, initial_owner='devloop:devloop', fail_on=None,
                                      reset_map=True):
        """Simulate distinct file ownership per inode: newly created files default to root:root,
        while ``self.overlay`` starts with ``initial_owner``; only ``chown --reference`` transfers
        simulated ownership to temp files before rename."""
        self.owners_file = self.tmp / 'owners.tsv'
        self.chown_count = self.tmp / 'chown.count'
        self.chown_count.write_text('0\n')
        if reset_map:
            self.owners_file.write_text(f'{self.overlay.stat().st_ino}\t{initial_owner}\n')
        q = shlex.quote
        fail_expr = '' if fail_on is None else str(fail_on)
        self.shim('chown', f'''count=$(cat {q(str(self.chown_count))})
count=$((count + 1))
printf '%s\\n' "$count" > {q(str(self.chown_count))}
if [ {q(fail_expr)} = all ] || [ {q(fail_expr)} = "$count" ]; then
    echo "chown: operazione non permessa" >&2
    exit 1
fi
ref=''
while [ $# -gt 0 ]; do
    case $1 in
        --reference=*) ref=${{1#--reference=}}; shift ;;
        --) shift; break ;;
        -*) shift ;;
        *) break ;;
    esac
done
[ -n "$ref" ] && [ $# -eq 1 ] || exit 2
dst=$1
src_ino=$({q(STAT)} -c %i -- "$ref") || exit 1
dst_ino=$({q(STAT)} -c %i -- "$dst") || exit 1
owner=$(awk -v ino="$src_ino" '$1 == ino {{ o = $2 }} END {{ print (o != "" ? o : "root:root") }}' {q(str(self.owners_file))})
printf '%s\\t%s\\n' "$dst_ino" "$owner" >> {q(str(self.owners_file))}
''')

    def simulated_owner(self, path):
        ino = str(path.stat().st_ino)
        owner = 'root:root'
        if self.owners_file.exists():
            for line in self.owners_file.read_text().splitlines():
                parts = line.split('\t', 1)
                if len(parts) == 2 and parts[0] == ino:
                    owner = parts[1]
        return owner

    def test_overlay_owner_is_preserved_across_backup_switch_and_rollback(self):
        self.setup_role_project()
        self.install_simulated_owner_chown('devloop:devloop')
        orig_ino = self.overlay.stat().st_ino
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')

        # 1. Successful switch preserves distinct owner on both backup and rewritten overlay.
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [backup1] = self.backups()
        self.assertNotEqual(self.overlay.stat().st_ino, orig_ino)
        self.assertEqual(self.simulated_owner(backup1), 'devloop:devloop')
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')

        # 2. Failed switch + rollback restores distinct owner from backup (even if the current
        # overlay's owner drifted to root:root before rollback).
        (self.failing / 'start-claude').touch()
        failed = self.role('switch', 'supervisor', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(failed.returncode, 2, failed.stdout + failed.stderr)
        backup2 = self.backups()[-1]
        self.assertEqual(self.simulated_owner(backup2), 'devloop:devloop')
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')
        with self.owners_file.open('a') as fh:
            fh.write(f'{self.overlay.stat().st_ino}\troot:root\n')
        self.assertEqual(self.simulated_owner(self.overlay), 'root:root')

        codex_before_rb_ino = self.overlay.stat().st_ino
        rb = self.role('rollback', 'supervisor')
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertEqual(self.table()['kind'], 'codex')
        self.assertNotEqual(self.overlay.stat().st_ino, codex_before_rb_ino)
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')

    def test_overlay_owner_copy_failure_prevents_replacement(self):
        # 1. Failure of chown during backup refuses switch before modifying overlay or state.
        self.setup_role_project()
        self.install_simulated_owner_chown('devloop:devloop', fail_on=1)
        orig_ino = self.overlay.stat().st_ino
        orig_text = self.overlay.read_text()
        res = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
        self.assertIn('non salvo la copia con proprietario, modo e ACL', res.stderr)
        self.assertEqual(self.overlay.stat().st_ino, orig_ino)
        self.assertEqual(self.overlay.read_text(), orig_text)
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')
        self.assertEqual(self.backups(), [])
        self.assertFalse(self.switch_file.exists())
        self.assertEqual(list(self.state_dir.glob('.config.local.toml.role-*')), [])

        # 2. Failure of chown during overlay rewrite (2nd call, after backup succeeds) leaves
        # original overlay intact, cleans temp files and clears switch state.
        self.install_simulated_owner_chown('devloop:devloop', fail_on=2)
        res2 = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(res2.returncode, 2, res2.stdout + res2.stderr)
        self.assertIn("l'overlay non si cambia", res2.stderr)
        self.assertIn('resta com', res2.stderr)
        self.assertEqual(self.overlay.stat().st_ino, orig_ino)
        self.assertEqual(self.overlay.read_text(), orig_text)
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')
        self.assertFalse(self.switch_file.exists())
        self.assertEqual(list(self.state_dir.glob('.config.local.toml.role-*')), [])
        self.assertNotIn('systemctl ', ' '.join(self.mutating_calls()))

        # 3. Failure of chown during rollback restore prevents replacing the overlay.
        self.install_simulated_owner_chown('devloop:devloop')
        (self.failing / 'start-codex').touch()
        sw = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw.returncode, 2, sw.stdout + sw.stderr)
        codex_ino = self.overlay.stat().st_ino
        codex_text = self.overlay.read_text()
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')
        self.install_simulated_owner_chown('devloop:devloop', fail_on=1, reset_map=False)
        rb = self.role('rollback', 'supervisor')
        self.assertEqual(rb.returncode, 2, rb.stdout + rb.stderr)
        self.assertIn("ripristino dell'overlay con proprietario, modo e ACL non riuscito",
                      rb.stderr)
        self.assertEqual(self.overlay.stat().st_ino, codex_ino)
        self.assertEqual(self.overlay.read_text(), codex_text)
        self.assertEqual(self.simulated_owner(self.overlay), 'devloop:devloop')
        self.assertEqual(list(self.state_dir.glob('.config.local.toml.role-*')), [])

    def test_stop_during_pending_switch_can_be_revoked_explicitly_for_retry_and_rollback(self):
        # Sequence 1: failure -> role stop -> status/refusals -> dry-run --clear-stop ->
        # role retry --clear-stop (removes stop, closes measure, preserves counter, recovers).
        self.setup_role_project()
        (self.failing / 'start-codex').touch()
        sw = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(sw.returncode, 2, sw.stdout + sw.stderr)
        self.assertEqual(self.parse_switch_state()['retries'], '0')

        stopped = self.role('stop', 'supervisor', '--reason', 'indagine codex',
                            '--until', '2026-12-31')
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        stop_file = self.rest / 'supervisor.stopped'
        self.assertTrue(stop_file.exists())
        self.mark_root_rest(stop_file)
        self.assertEqual(self.measure_calls(), [
            'measure add role-stop:supervisor --by operatore --reason indagine codex '
            '--until 2026-12-31'])

        # role status surfaces both the operator stop and the --clear-stop recovery commands.
        st = self.role('status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn("fermato dall'operatore", st.stdout)
        self.assertIn('role retry supervisor --clear-stop', st.stdout)
        self.assertIn('role rollback supervisor --clear-stop', st.stdout)

        # role start, role retry and role rollback without --clear-stop all refuse without
        # removing the stop, closing the measure, or resetting the switch counter.
        self.calls.unlink()
        start = self.role('start', 'supervisor')
        self.assertEqual(start.returncode, 2, start.stdout + start.stderr)
        self.assertIn('cambio di profilo interrotto', start.stderr)
        self.assertIn('--clear-stop', start.stderr)
        for act in ('retry', 'rollback'):
            res = self.role(act, 'supervisor')
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn("fermato dall'operatore", res.stderr)
            self.assertIn(f'role {act} supervisor --clear-stop', res.stderr)
        self.assertTrue(stop_file.exists())
        self.assertEqual(self.parse_switch_state()['retries'], '0')
        self.assertEqual(len(self.measure_calls()), 1)
        self.assertEqual(self.mutating_calls(), [])

        # --clear-stop is rejected on other role subcommands.
        for args in (('status', '--clear-stop'), ('start', 'supervisor', '--clear-stop'),
                     ('stop', 'supervisor', '--clear-stop'),
                     ('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol',
                      '--clear-stop')):
            with self.subTest(args=args):
                bad = self.role(*args)
                self.assertEqual(bad.returncode, 2)
                self.assertIn('--clear-stop vale solo per role retry e role rollback', bad.stderr)

        # Fix the target profile; dry-run with --clear-stop changes nothing and keeps the counter.
        (self.failing / 'start-codex').unlink()
        dry = self.role('retry', 'supervisor', '--clear-stop', '--dry-run')
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("[dry-run] revocherei lo stop dell'operatore", dry.stdout)
        self.assertIn('chiuderei la misura role-stop:supervisor', dry.stdout)
        self.assertTrue(stop_file.exists())
        self.assertEqual(self.parse_switch_state()['retries'], '0')
        self.assertEqual(len(self.measure_calls()), 1)

        # Explicit retry --clear-stop removes stop, closes temporary measure, preserves counter
        # (attempt 2) and completes verified switch recovery.
        retry = self.role('retry', 'supervisor', '--clear-stop')
        self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
        self.assertIn('role retry supervisor riuscito (tentativo 2): codex, modello gpt-6.1-sol',
                      retry.stdout)
        self.assertFalse(stop_file.exists())
        self.assertFalse(self.switch_file.exists())
        self.assertEqual(self.table()['kind'], 'codex')
        self.assertEqual(self.measure_calls()[1:], ['measure close role-stop:supervisor'])
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())
        self.assertTrue((self.box / 'heartbeat/supervisor').exists())

    def test_stop_after_retry_exhausted_allows_verified_rollback_clear_stop(self):
        # Sequence 2: failure -> retry exhausted -> role stop -> retry --clear-stop still refused
        # -> rollback --clear-stop revokes stop, closes measure and restores previous profile.
        self.setup_role_project()
        (self.failing / 'start-codex').touch()
        self.assertEqual(
            self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol').returncode,
            2)
        self.assertEqual(self.role('retry', 'supervisor').returncode, 2)
        self.assertEqual(self.parse_switch_state()['state'], 'retry_exhausted')

        stopped2 = self.role('stop', 'supervisor', '--reason', 'attesa rollback',
                             '--until', '2026-12-31')
        self.assertEqual(stopped2.returncode, 0, stopped2.stdout + stopped2.stderr)
        stop_file = self.rest / 'supervisor.stopped'
        self.mark_root_rest(stop_file)
        st2 = self.role('status')
        self.assertEqual(st2.returncode, 0, st2.stdout + st2.stderr)
        self.assertIn('role rollback supervisor --clear-stop', st2.stdout)

        # Even with --clear-stop, an exhausted retry is still refused without removing the stop.
        exhausted = self.role('retry', 'supervisor', '--clear-stop')
        self.assertEqual(exhausted.returncode, 2, exhausted.stdout + exhausted.stderr)
        self.assertIn('retry esaurito (1/1', exhausted.stderr)
        self.assertTrue(stop_file.exists())
        self.assertEqual(len(self.measure_calls()), 1)

        # Dry-run rollback --clear-stop does not remove stop or close measure.
        dry_rb = self.role('rollback', 'supervisor', '--clear-stop', '--dry-run')
        self.assertEqual(dry_rb.returncode, 0, dry_rb.stdout + dry_rb.stderr)
        self.assertIn("[dry-run] revocherei lo stop dell'operatore", dry_rb.stdout)
        self.assertTrue(stop_file.exists())

        # Real rollback --clear-stop removes stop, closes measure and restores verified claude.
        rb = self.role('rollback', 'supervisor', '--clear-stop')
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertIn('role rollback supervisor riuscito e verificato', rb.stdout)
        self.assertFalse(stop_file.exists())
        self.assertFalse(self.switch_file.exists())
        self.assertEqual(self.table()['kind'], 'claude')
        self.assertEqual(self.measure_calls()[1:], ['measure close role-stop:supervisor'])
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())
        self.assertTrue((self.box / 'heartbeat/supervisor').exists())


class StartRoleAttributionAndHelperTests(OpsTestCase):
    """Real ``ops/host/start-role.sh`` + ``ops/host/role-wait.sh`` tests for heartbeat attribution
    to the new session and helper-access checks (#1098)."""

    OVERLAY = ('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
               'provider = "anthropic"\nmodel = "claude-opus-5-5"\n')

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR,))
        self.shim('sudo', '''echo "sudo $1 $2 $3 $4 $5 $6" >> "$OPS_TEST_CALLS"
[ "$1" = -u ] || exit 97
user=$2; shift 2
[ "$1" = -H ] && shift
[ "$1" = -- ] && shift
OPS_TEST_AS=$user exec "$@"''')
        self.shim('tmux', '''case $1 in
    has-session)
        grep -qxF -- "${3#=}" "$OPS_TEST_CALLS.sessions" 2>/dev/null && exit 0
        exit 1 ;;
    capture-pane)
        target=${4#=}
        grep -qxF -- "${target%:}" "$OPS_TEST_CALLS.sessions" 2>/dev/null || exit 1
        cat "$OPS_TEST_CALLS.pane" 2>/dev/null
        exit 0 ;;
    new-session)
        shift
        while [ $# -gt 0 ]; do
            case $1 in -d) shift ;; -s) session=$2; shift 2 ;; -c) dir=$2; shift 2 ;; *) break ;; esac
        done
        echo "$session" >> "$OPS_TEST_CALLS.sessions"
        cd "$dir" && exec "$@" >> "$OPS_TEST_CALLS.pane" 2>&1 ;;
esac
exit 2''')
        self.checkout = self.tmp / 'checkout'
        for name in ('ops/lib.sh', 'ops/host/start-role.sh', 'ops/host/role-wait.sh',
                     'devloop/config.toml',
                     *(f'docs/devloop/roles/{role}.md' for role in ROLE_RUNBOOKS)):
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.checkout / name)
        self.state = self.tmp / 'state'
        (self.state / 'events').mkdir(parents=True)
        (self.state / 'events/id').write_text('abc123\n')
        (self.state / 'events/events.log').write_text('')
        self.overlay = self.state / 'config.local.toml'
        self.overlay.write_text(self.OVERLAY)
        self.clone = self.home / 'supervisor' / 'devloop'
        (self.clone / 'scripts').mkdir(parents=True)
        (self.clone / 'scripts/supervisor-token.py').write_text('#!/usr/bin/env python3\n')
        self.box = self.tmp / 'coordination'
        for sub in ('heartbeat', 'rest', 'to-supervisor/done', 'to-operator/done'):
            (self.box / sub).mkdir(parents=True)
        self.sup_ops = self.tmp / 'lib/devloop-supervisor'
        (self.sup_ops / 'host').mkdir(parents=True)
        for name in ('lib.sh', 'host/role-wait.sh', 'host/mailbox.sh'):
            shutil.copy2(ROOT / 'ops' / name, self.sup_ops / name)
        self.params_file = self.params(
            SUPERVISOR_USER=FAKE_SUPERVISOR,
            SUPERVISOR_CLONE=str(self.clone),
            STATE_DIR=str(self.state),
            SUPERVISOR_OPS_DIR=str(self.sup_ops),
            COORDINATION_DIR=str(self.box),
        )
        shutil.copy2(self.params_file, self.sup_ops / 'params.env')
        # Prepare ready Claude CLI files for FAKE_SUPERVISOR.
        sup_home = self.home / 'supervisor'
        (sup_home / '.claude').mkdir(parents=True, exist_ok=True)
        (sup_home / '.claude/.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'refreshToken': 'tok'}}))
        (sup_home / '.claude.json').write_text(
            json.dumps({'projects': {str(self.clone): {'hasTrustDialogAccepted': True}}}))
        (sup_home / '.claude/settings.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'auto'}}))
        self.cli_path = sup_home / '.local/bin/claude'
        self.cli_path.parent.mkdir(parents=True, exist_ok=True)
        self.cli_path.write_text(f'''#!/bin/sh
case ${{OPS_TEST_MODE:-attributed}} in
    attributed)
        # Simulate real role-wait.sh writing heartbeat + attributed .session using inherited env.
        now=$(date +%s)
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s 3600\\n' "$now" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor"
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s %s %s\\n' "$now" "$DEVLOOP_ROLE_SESSION" "$DEVLOOP_ROLE_START_ID" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor.session"
        ;;
    foreign-beat)
        # Simulate a stale/foreign process writing a fresh heartbeat with another start_id!
        now=$(date +%s)
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s 3600\\n' "$now" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor"
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s %s stale-start-999\\n' "$now" "$DEVLOOP_ROLE_SESSION" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor.session"
        ;;
    missing-marker)
        # Simulate an older/residual helper writing a fresh heartbeat without .session!
        now=$(date +%s)
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s 3600\\n' "$now" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor"
        ;;
    dash-start-id)
        # Simulate a residual helper without DEVLOOP_ROLE_START_ID writing '-' as start_id!
        now=$(date +%s)
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s 3600\\n' "$now" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor"
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s %s -\\n' "$now" "$DEVLOOP_ROLE_SESSION" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor.session"
        ;;
    wrong-session)
        # Simulate another project's session writing a fresh heartbeat with matching start_id.
        now=$(date +%s)
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s 3600\\n' "$now" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor"
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s devloop-supervisor-other %s\\n' "$now" "$DEVLOOP_ROLE_START_ID" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/supervisor.session"
        ;;
    silent)
        echo "Waiting: helper failed with permission denied"
        ;;
esac
''')
        self.cli_path.chmod(0o755)

    def start(self, *args, mode='attributed'):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8',
                   OPS_TEST_MODE=mode, OPS_TEST_BOX=str(self.box))
        return subprocess.run(
            [BASH, str(self.checkout / 'ops/host/start-role.sh'), '--params',
             str(self.params_file), *args],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)

    def test_attributed_heartbeat_passes_and_foreign_start_id_is_rejected(self):
        # Attributed heartbeat matching DEVLOOP_ROLE_SESSION + DEVLOOP_ROLE_START_ID passes.
        ok = self.start('--startup-timeout', '2', 'supervisor', mode='attributed')
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn('Sessione avviata: il supervisor ha scritto il primo battito.', ok.stdout)

        sess_file = self.box / 'heartbeat/supervisor.session'
        for case, mode, pre_marker in (
                ('missing marker', 'missing-marker', None),
                ("dash start_id '-'", 'dash-start-id', None),
                ('previous marker unchanged', 'missing-marker',
                 f'{int(time.time())} devloop-supervisor prev-start-1\n'),
                ('stale explicit start_id', 'foreign-beat', None),
                ('wrong session name', 'wrong-session', None)):
            with self.subTest(case=case):
                Path(f'{self.calls}.sessions').unlink(missing_ok=True)
                (self.box / 'heartbeat/supervisor').unlink(missing_ok=True)
                sess_file.unlink(missing_ok=True)
                if pre_marker is not None:
                    sess_file.write_text(pre_marker)
                bad = self.start('--startup-timeout', '2', 'supervisor', mode=mode)
                self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
                self.assertIn('non ha scritto un primo battito attribuibile alla nuova sessione',
                              bad.stderr)
                self.assertNotIn('Sessione avviata', bad.stdout + bad.stderr)

    def test_role_wait_records_attributed_beat_session(self):
        # Run real role-wait.sh with DEVLOOP_ROLE_SESSION and DEVLOOP_ROLE_START_ID; it writes
        # heartbeat/supervisor.session alongside heartbeat/supervisor.
        (self.box / 'to-supervisor/wake.txt').write_text('ping\n')
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   HOME=str(self.home / 'supervisor'),
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8',
                   DEVLOOP_ROLE_SESSION='devloop-supervisor',
                   DEVLOOP_ROLE_START_ID='start-1098-test')
        # Fake id -un to match FAKE_SUPERVISOR for role-wait.sh user check.
        self.shim('id', f'[ "$1" = -un ] && echo {shlex.quote(FAKE_SUPERVISOR)} || echo 1001')
        done = subprocess.run(
            [BASH, str(self.sup_ops / 'host/role-wait.sh'), '--role', 'supervisor',
             '--params', str(self.sup_ops / 'params.env')],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=30)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sess_file = self.box / 'heartbeat/supervisor.session'
        self.assertTrue(sess_file.exists())
        at, sess, start_id = sess_file.read_text().split()
        self.assertTrue(at.isdigit())
        self.assertEqual(sess, 'devloop-supervisor')
        self.assertEqual(start_id, 'start-1098-test')

    def test_check_helpers_and_startup_failure_diagnose_helper_access_without_host_paths(self):
        # All helpers present and accessible -> --check-helpers passes.
        ok = self.start('--check-helpers', 'supervisor')
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn('$SUPERVISOR_OPS_DIR/host/role-wait.sh accessibile', ok.stdout)
        self.assertIn('claude è pronta per il supervisor', ok.stdout)

        # Remove role-wait.sh (simulating broken/missing helper access) -> --check fails and
        # startup_failed reports the helper access error without leaking host paths!
        rw = self.sup_ops / 'host/role-wait.sh'
        rw.unlink()
        bad_check = self.start('--check', 'supervisor')
        self.assertEqual(bad_check.returncode, 1, bad_check.stdout + bad_check.stderr)
        self.assertIn('da fare: accesso in lettura a $SUPERVISOR_OPS_DIR/host/role-wait.sh',
                      bad_check.stdout)
        self.assertIn('errore di accesso agli helper del supervisor', bad_check.stderr)
        self.assertNotIn(str(self.sup_ops), bad_check.stdout + bad_check.stderr)

        bad_start = self.start('--startup-timeout', '1', 'supervisor', mode='silent')
        self.assertEqual(bad_start.returncode, 1, bad_start.stdout + bad_start.stderr)
        self.assertIn('Errore di accesso agli helper del supervisor', bad_start.stderr)
        self.assertIn('$SUPERVISOR_OPS_DIR/host/role-wait.sh', bad_start.stderr)
        self.assertNotIn(str(self.sup_ops), bad_start.stderr)
        self.assertNotIn(str(self.box), bad_start.stderr)
        self.assertNotIn(str(self.state), bad_start.stderr)


class RoleSwitchDocsTests(unittest.TestCase):
    """Documentation and migration guide contracts for #1098."""

    def test_ops_readme_and_migrate_document_recovery_retry_rollback_and_status(self):
        section = docs.plan_section('ops/README.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, section, phrases=(
            'role retry supervisor',
            'role rollback supervisor',
            '--clear-stop',
            'role-stop:supervisor',
            'role status',
            'un solo retry esplicito',
            'non lo azzera',
            'entrambi i profili disponibili sono bloccati',
            'sessione di configurazione separata di un altro progetto',
            'DEVLOOP_ROLE_START_ID',
            'migrate.md#ripristino-del-supervisore-se-il-cambio-di-profilo-fallisce-1098',
        ))
        mig = docs.plan_section(
            'ops/host/migrate.md',
            'Ripristino del supervisore se il cambio di profilo fallisce (#1098)')
        docs.assert_documented(self, mig, phrases=(
            '### Comandi',
            'maintenance start "Ripristino del supervisore se il cambio di profilo fallisce (#1098)"',
            'devloop-shared-version: 6',
            'setup-devloop.sh --params <parametri> --dry-run',
            'setup-supervisor.sh --params <parametri> --dry-run',
            '**il pin a mano**',
            'start-role.sh --params <parametri> --check-helpers supervisor',
            'role status',
            '**Rollback**',
        ))


if __name__ == '__main__':
    unittest.main()
