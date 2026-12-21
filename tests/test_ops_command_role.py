"""ops/host/devloop-command, the devloop command of the host (#588, #1023, split from
tests/test_ops.py, #977): ``devloop role`` (#753) with its switch, stop and start, the sessions of
the roles at the boot of the host (#926) and their periodic restart (#950).

The command runs here on temporary directories: a ``PATH`` of shims records any command that
would change the host (``sudo``, ``systemctl``, …), and the tests check what ran. The shared
constants, functions, ``OpsTestCase`` and ``DevloopCommandCase`` are in ``tests/helpers/ops.py``.
"""
import os
import re
import shlex
import shutil
import stat
import subprocess
import textwrap
import threading
import time
import tomllib
import unittest

import doc_contracts as docs
from helpers.ops import BASH, ME, OPS, ROOT, DevloopCommandCase, render


@unittest.skipIf(BASH is None, 'bash is not installed')
class DevloopCommandTests(DevloopCommandCase):
    """The devloop command of the host (#588): ``devloop role`` (#753), the sessions of the roles
    at the boot of the host (#926) and their periodic restart (#950). The fakes are those of
    ``DevloopCommandCase``; the pause, the maintenance and the roles off are in
    ``tests/test_ops_command_pause.py``."""

    # The roles and their CLI (#753) -------------------------------------------------------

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

        [roles.coordinator]
        name = "codex-coordinator"
        kind = "codex"
        provider = "openai"
        model = "gpt-6.1-sol"
        max_merges_per_day = 5

        # The coordinator's app.
        [apps.coordinator]
        app_id = 1234567
        slug = "brushtyler-devloop-coordinator"
        ''')
    # The tables of the retired coordinator stop devloop (#938), but devloop role neither reads
    # nor changes them (#992): they stay in the overlay of the tests to show it.
    # What a session must never print: the value of a credential of a role (#753).
    SECRET = 'sk-ant-oat01-SECRET-753'

    def role_project(self, name='widget'):
        """``roles_project`` (#748) with what ``devloop role`` uses (#753): the overlay of the
        state_dir of the project, the boxes and the heartbeats, and fakes of the host.

        - ``start-role.sh`` of the checkout: with ``--check`` it fails for the CLIs in
          ``self.failing/check-<cli>``, saying the step; a start fails for the roles in
          ``self.failing``, else opens the session of the role and writes its first beat;
        - ``sudo … tmux`` on ``self.sessions/<user>/<session>``, whose content is the pids of its
          panes; ``ps`` on ``self.procs/<user>`` ("pid ppid args"), ``kill`` removes the pids it
          signals, but with SIGSTOP and SIGCONT, and with SIGSTOP runs ``self.tmp/on-stop`` if
          it is there (what happens just before the processes stop); ``logger`` writes to
          ``self.journal``;
        - ``systemctl stop`` waits for the simulated action (``self.action``, "running") to end
          and says how it found it; ``is-active`` fails with ``self.tmp/inactive``."""
        self.roles_project(name)
        # The real chown (the overlay keeps its owner, the user of the tests), setfacl (and its
        # ACL, #885) and mkdir.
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
if [ "$check" = 1 ]; then
    [ -n "$cli" ] || cli=$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["roles"][sys.argv[2]]["kind"])' {q(str(self.overlay))} "$role")
    if [ -e {q(str(self.failing))}/check-$cli ]; then
        echo "  da fare: il login, interattivo: sudo -iu USER, poi $cli"; exit 1
    fi
    echo "  ok: $cli pronta"; exit 0
fi
[ ! -e {q(str(self.failing))}/"$role" ] || exit 1
case $role in
    supervisor) user=supervisor-set ;;
    host) user=$SUDO_USER ;;
esac
mkdir -p {q(str(self.sessions))}/"$user"
: > {q(str(self.sessions))}/"$user"/devloop-$role{suffix}
[ "$role" = host ] || echo "$(date +%s) 300" > {q(str(self.box))}/heartbeat/"$role"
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
        on_stop = q(str(self.tmp / 'on-stop'))
        self.shim('kill', f'''sig=$1; shift
echo "kill $sig $*" >> "$OPS_TEST_CALLS"
case $sig in
    -STOP) [ ! -x {on_stop} ] || {on_stop}; exit 0 ;;
    -CONT) exit 0 ;;
esac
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
    *) echo "systemctl $*" >> "$OPS_TEST_CALLS" ;;
esac''')
        # The environment of the processes (DEVLOOP_ROLE_SESSION), in self.proc/<pid>/environ.
        self.proc = self.tmp / 'proc'
        self.proc.mkdir()
        text = self.command.read_text()
        for old, new in (('\nSTART_CHECK=5\n', '\nSTART_CHECK=0\n'),
                         ('\nROLE_KILL_WAIT=10\n', '\nROLE_KILL_WAIT=1\n'),
                         ('\nROLE_PROC=/proc\n', f'\nROLE_PROC={q(str(self.proc))}\n')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.command.write_text(text)

    def role(self, *args, **environ):
        """``devloop --project widget role …`` by the operator with sudo."""
        environ.setdefault('SUDO_UID', str(os.getuid()))
        environ.setdefault('SUDO_USER', 'operatore')
        return self.devloop('--project', 'widget', 'role', *args, **environ)

    def processes(self, user, *lines):
        """The processes of ``user``, "pid ppid args"."""
        (self.procs / user).write_text(''.join(f'{line}\n' for line in lines))

    def came_from(self, session, *pids):
        """The processes ``pids`` came from the tmux session ``session``: DEVLOOP_ROLE_SESSION
        in their environment, as start-role.sh puts it in the session (#753)."""
        for pid in pids:
            (self.proc / str(pid)).mkdir(exist_ok=True)
            (self.proc / str(pid) / 'environ').write_bytes(
                b'PATH=/usr/bin:/bin\0DEVLOOP_ROLE_SESSION=' + session.encode() + b'\0HOME=/x\0')

    def backups(self):
        return sorted(self.state_dir.glob('config.local.toml.role-*.bak'))

    def table(self, role):
        return tomllib.loads(self.overlay.read_text())['roles'].get(role)

    def test_role_switch_without_a_prerequisite_changes_nothing_and_says_the_step(self):
        self.role_project()
        session = self.open_session('supervisor')
        (self.failing / 'check-codex').touch()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn('da fare: il login, interattivo', done.stdout)
        self.assertIn('nessuna modifica: codex non è pronta per il supervisor (supervisor-set); '
                      'fare i passi indicati sopra (ops/README.md, "Preparare una CLI per un '
                      'ruolo") e ripetere', done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        self.assertTrue(session.exists())
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check --cli codex supervisor'])
        # agy is not admitted for the roles, and the internal roles are not the command's.
        for args, why in (
                (('switch', 'supervisor', '--cli', 'agy', '--model', 'gemini-4'),
                 'agy non è ammessa per il supervisor finché non è provata'),
                (('switch', 'implementer', '--cli', 'codex', '--model', 'x'),
                 "role: argomento sconosciuto: 'implementer'"),
                (('switch', 'supervisor', '--cli', 'codex'), 'role switch vuole --cli e --model'),
                (('switch', '--cli', 'codex', '--model', 'x'), 'role switch vuole supervisor o host'),
                (('start',), 'role start vuole supervisor'),
                (('switch', 'host', '--cli', 'codex', '--model', 'gpt-6.1-sol'),
                 "l'utente dell'operatore non si determina")):
            with self.subTest(args=args):
                environ = {'SUDO_USER': 'root'} if args[1:2] == ('host',) else {}
                done = self.role(*args, **environ)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(why, done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(len(self.mutating_calls()), 1)

    def test_role_switch_moves_the_role_waiting_for_the_actions_in_progress(self):
        self.role_project()
        # The session of the supervisor with Claude Code, and a process of claude of its user
        # left outside it, which came from the session: it is the role's.
        (self.sessions / 'supervisor-set').mkdir()
        (self.sessions / 'supervisor-set/devloop-supervisor-widget').write_text('101\n')
        self.processes('supervisor-set', '101 1 bash -c role-wait', '102 101 claude --model x',
                       '200 1 /home/s/.local/bin/claude --resume', '300 1 bash other')
        self.came_from('devloop-supervisor-widget', 200)
        # An action of devloop in progress, which the stop waits for.
        self.action.write_text('running')
        timer = threading.Timer(1.0, self.action.write_text, ('finita',))
        timer.start()
        self.addCleanup(timer.cancel)
        old = self.overlay.read_text()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The table changed in place, the rest untouched (comments included).
        self.assertEqual(self.table('supervisor'), {
            'name': 'codex-supervisor', 'kind': 'codex', 'provider': 'openai',
            'model': 'gpt-6.1-sol'})
        new = self.overlay.read_text()
        self.assertIn('# The supervisor actor.\n', new)
        self.assertEqual(tomllib.loads(new)['roles']['coordinator'],
                         tomllib.loads(old)['roles']['coordinator'])
        self.assertEqual(stat.S_IMODE(self.overlay.stat().st_mode), 0o600)
        # The copy of before, beside it.
        [backup] = self.backups()
        self.assertEqual(backup.read_text(), old)
        self.assertRegex(backup.name,
                         r'^config\.local\.toml\.role-\d{8}T\d{6}Z-switch-supervisor\.bak$')
        # The checks first, then the service restarted after the action, then the session and
        # the processes left by claude (not the others of the user), then the new session.
        calls = self.mutating_calls()
        self.assertEqual(calls[:4], [
            f'start-role --params {self.copy}/params.env --check --cli codex supervisor',
            'systemctl stop devloop@widget (azione: finita)',
            'systemctl start devloop@widget',
            'kill-session supervisor-set =devloop-supervisor-widget'])
        self.assertEqual(calls[4].split()[:2], ['kill', '-TERM'])
        self.assertEqual(sorted(calls[4].split()[2:]), ['101', '102', '200'])
        self.assertEqual(calls[5:], [f'start-role --params {self.copy}/params.env supervisor'])
        self.assertEqual((self.procs / 'supervisor-set').read_text(), '300 1 bash other\n')
        # The new session, with its first beat.
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-widget').exists())
        self.assertTrue((self.box / 'heartbeat/supervisor').exists())
        # The outcome, in the output and in the journal, with the old and new values.
        change = ('CLI claude -> codex, modello claude-opus-5-5 -> gpt-6.1-sol, fornitore '
                  'anthropic -> openai, name claude-supervisor -> codex-supervisor')
        journal = self.journal.read_text()
        self.assertIn(f'progetto widget: role switch supervisor (operatore): {change}', journal)
        self.assertIn(f'progetto widget: copia dell\'overlay salvata: {backup}', journal)
        self.assertIn('devloop: role switch supervisor riuscito: codex, modello gpt-6.1-sol',
                      done.stdout)
        self.assertNotIn(self.SECRET, done.stdout + done.stderr + journal)

    def test_role_switch_back_to_the_previous_cli(self):
        self.role_project()
        # Claude Code left behind the session (node …/claude): the switch terminates it, and
        # only the processes of the CLI it leaves.
        self.processes('supervisor-set', '400 1 /usr/bin/node /home/s/.local/bin/claude',
                       '402 1 bash other')
        self.came_from('devloop-supervisor-widget', 400, 401)
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table('supervisor'), {
            'name': 'codex-supervisor', 'kind': 'codex', 'provider': 'openai',
            'model': 'gpt-6.1-sol'})
        self.assertIn('kill -TERM 400', self.mutating_calls())
        # The way back, with the daemon of Codex left behind (#753).
        self.processes('supervisor-set', '400 1 /usr/bin/node /home/s/.local/bin/claude',
                       '401 1 codex app-server --listen unix://')
        self.calls.unlink()
        done = self.role('switch', 'supervisor', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(tomllib.loads(self.overlay.read_text()),
                         tomllib.loads(self.ROLE_OVERLAY))
        self.assertEqual(len(self.backups()), 2)
        self.assertIn('kill -TERM 401', self.mutating_calls())
        self.assertEqual((self.procs / 'supervisor-set').read_text(),
                         '400 1 /usr/bin/node /home/s/.local/bin/claude\n')
        self.assertEqual(self.mutating_calls()[-1],
                         f'start-role --params {self.copy}/params.env supervisor')
        # The same CLI and model again: nothing to change.
        self.calls.unlink()
        done = self.role('switch', 'supervisor', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('niente da cambiare', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_role_dry_run_changes_nothing(self):
        self.role_project()
        self.open_session('supervisor')
        for args, says in ((('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol'),
                            '[dry-run] salverei una copia'),
                           (('stop', 'supervisor'), "[dry-run] scriverei lo stop dell'operatore")):
            with self.subTest(args=args):
                done = self.role(*args, '--dry-run')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(says, done.stdout)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()), [])
        self.assertFalse(self.journal.exists())
        # Only the checks ran.
        self.assertTrue(all(call.startswith('start-role ') and ' --check ' in call
                            for call in self.mutating_calls()), self.mutating_calls())

    def test_role_refuses_the_retired_coordinator(self):
        # #992 (ADR 0013, step 5): devloop role no longer knows the coordinator. Any subcommand
        # that names it, and disable and enable, which were only its (#751), are refused before
        # any change, with the ADR; also with its tables left in the overlay (which stop
        # devloop, #938) and a session of its left on the host.
        self.role_project()
        session = self.open_session('coordinator')
        retired = ('il coordinatore è ritirato (ADR 0013, passo 5: '
                   'docs/adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md): devloop '
                   'role non lo conosce più, e il progetto ha il solo supervisore')
        for args in (('start', 'coordinator'), ('stop', 'coordinator'),
                     ('stop', 'coordinator', '--reason', 'x', '--until', '2026-12-31'),
                     ('switch', 'coordinator', '--cli', 'claude', '--model', 'claude-opus-5-5'),
                     ('start', 'coordinator', '--dry-run'), ('status', 'coordinator'),
                     ('disable', 'coordinator'), ('enable', 'coordinator'),
                     ('enable', 'coordinator', '--cli', 'codex', '--model', 'gpt-6.1-sol'),
                     ('disable',), ('enable',), ('disable', 'supervisor')):
            with self.subTest(args=args):
                done = self.role(*args)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(retired, done.stderr)
                self.assertEqual(done.stdout, '')
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        self.assertTrue(session.exists())
        self.assertEqual(self.mutating_calls(), [])
        self.assertEqual(self.measure_calls(), [])
        self.assertFalse(self.journal.exists())
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()), [])
        # role status shows the supervisor alone, whatever the overlay still holds.
        done = self.role('status')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(
            done.stdout,
            'devloop: supervisor: [roles.supervisor] claude-supervisor: CLI claude, modello '
            'claude-opus-5-5, fornitore anthropic; nessuna sessione devloop-supervisor-widget di '
            'supervisor-set\n'
            'devloop: supervisor: profilo richiesto: CLI claude, modello claude-opus-5-5, effort '
            'non impostato, fornitore anthropic (origine: overlay [roles.supervisor]); profilo '
            'effettivo: nessuna sessione attiva (al prossimo avvio: CLI claude, modello '
            'claude-opus-5-5, effort sconosciuto; origine: modello da overlay [roles.supervisor]; '
            'effort non attestato dalla CLI)\n')
        # The help names neither disable nor enable.
        done = self.devloop('--help', uid=1000)
        self.assertEqual(done.returncode, 0)
        self.assertIn('devloop [--project NOME] role start|stop supervisor [--dry-run]',
                      done.stdout)
        self.assertIn('un nome di ruolo coordinator è rifiutato', done.stdout)
        for gone in ('role disable', 'role enable', 'supervisor|coordinator'):
            self.assertNotIn(gone, done.stdout)

    def test_role_switch_refuses_processes_of_uncertain_membership_before_any_change(self):
        self.role_project()
        self.open_session('supervisor')
        # The same user serves another project too: a claude outside the session, without the
        # session it came from, may be its; with or without the session of the other project
        # open (finding R1-2 of PR #772: its daemons outlive it).
        for gadget_open in (True, False):
            with self.subTest(gadget_open=gadget_open):
                gadget = self.open_session('supervisor', name='gadget')
                if not gadget_open:
                    gadget.unlink()
                self.processes('supervisor-set', '500 1 claude --model x')
                done = self.role('switch', 'supervisor', '--cli', 'codex', '--model',
                                 'gpt-6.1-sol')
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn('processi di claude di supervisor-set fuori dalla sessione '
                              'devloop-supervisor-widget, senza la sessione dei ruoli da cui '
                              'vengono (500): possono servire un altro progetto di '
                              'supervisor-set', done.stderr)
                self.assertIn('Nessuna modifica', done.stderr)
                self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
                self.assertEqual(self.backups(), [])
                self.assertEqual(self.mutating_calls(), [
                    f'start-role --params {self.copy}/params.env --check --cli codex supervisor'])
                self.calls.unlink()

    def test_role_switch_leaves_the_processes_of_another_project(self):
        # Finding R1-2 of PR #772: widget and gadget share the user of the supervisor, and only
        # the session of widget is open; a claude that came from the session of gadget, closed
        # since, is not widget's: the switch of widget leaves it, and terminates only its own.
        self.role_project()
        self.open_session('supervisor')
        self.processes('supervisor-set', '502 1 claude --model x', '503 1 claude --resume')
        self.came_from('devloop-supervisor-gadget', 502)
        self.came_from('devloop-supervisor-widget', 503)
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("processi di claude di supervisor-set venuti da un'altra sessione dei ruoli "
                      '(502): non sono di questo progetto, restano', done.stdout)
        self.assertIn('kill -TERM 503', self.mutating_calls())
        self.assertNotIn('502', ' '.join(c for c in self.mutating_calls()
                                         if c.startswith('kill ')))
        self.assertEqual((self.procs / 'supervisor-set').read_text(),
                         '502 1 claude --model x\n')

    def test_role_switch_failed_half_way_is_not_rolled_back_and_says_the_steps(self):
        self.role_project()
        (self.tmp / 'inactive').touch()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        [backup] = self.backups()
        self.assertIn('role switch supervisor interrotto: devloop@widget non è attivo 0 secondi '
                      'dopo l\'avvio', done.stderr)
        self.assertIn("Passi fatti: copia dell'overlay; [roles.supervisor] cambiata", done.stderr)
        self.assertIn(f"Copia dell'overlay di prima: {backup}. Nessun ripristino automatico",
                      done.stderr)
        self.assertEqual(self.table('supervisor')['kind'], 'codex')
        self.assertIn('errore: role switch supervisor interrotto', self.journal.read_text())
        self.assertNotIn('kill-session', ' '.join(self.mutating_calls()))

    def test_role_stop_keeps_the_configuration_and_role_start_removes_the_stop(self):
        self.role_project()
        self.open_session('supervisor')
        self.processes('supervisor-set', '600 1 claude --resume')
        self.came_from('devloop-supervisor-widget', 600)
        before = int(time.time())
        done = self.role('stop', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The configuration stays: the role is still expected.
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.backups(), [])
        stop = self.rest / 'supervisor.stopped'
        at, word, who = stop.read_text().split()
        self.assertLessEqual(before, int(at))
        self.assertEqual((word, who), ('fermato', 'operatore'))
        self.assertEqual(stat.S_IMODE(stop.stat().st_mode), 0o644)
        self.assertEqual(self.mutating_calls(), [
            'kill-session supervisor-set =devloop-supervisor-widget', 'kill -TERM 600'])
        self.assertIn('il watchdog lo segnala come fermo, «fermato dall\'operatore»', done.stdout)
        self.assertNotIn('systemctl', ' '.join(self.mutating_calls()))
        # role status says it.
        self.as_root(stop)
        done = self.role('status')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: supervisor: [roles.supervisor] claude-supervisor: CLI claude, '
                      'modello claude-opus-5-5, fornitore anthropic; nessuna sessione '
                      'devloop-supervisor-widget di supervisor-set; fermato dall\'operatore '
                      'alle ', done.stdout)
        # role start: the checks, the stop removed, the session with its first beat.
        self.calls.unlink()
        done = self.role('start', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(stop.exists())
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check supervisor',
            f'start-role --params {self.copy}/params.env supervisor'])
        self.assertTrue((self.box / 'heartbeat/supervisor').exists())

    def test_role_stop_records_the_measure_and_role_start_closes_it(self):
        # #838: role stop records the measure in the state_dir, with --reason and --until;
        # role start closes the record. role disable and role enable, which did the same for
        # the coordinator, are gone with it (#992).
        self.role_project()
        self.open_session('supervisor')
        done = self.role('stop', 'supervisor', '--reason', 'fino alla decisione di #813',
                         '--until', 'fino al merge di #813')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.measure_calls(), [
            'measure add role-stop:supervisor --by operatore --reason fino alla decisione di '
            '#813 --until fino al merge di #813'])
        self.assertTrue((self.rest / 'supervisor.stopped').exists())
        done = self.role('start', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.measure_calls()[1:], ['measure close role-stop:supervisor'])
        # Only stop takes them, and nothing changes.
        calls = self.measure_calls()
        for args in (('start', 'supervisor'), ('status',),
                     ('switch', 'supervisor', '--cli', 'claude', '--model', 'm')):
            with self.subTest(args=args):
                done = self.role(*args, '--reason', 'x')
                self.assertEqual(done.returncode, 2)
                self.assertIn('non vuole --reason né --until: valgono per role stop, le misure '
                              'temporanee (#838)', done.stderr)
        self.assertEqual(self.measure_calls(), calls)
        # The dry run says what it would record.
        done = self.role('stop', 'supervisor', '--dry-run', '--reason', 'prova')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run] registrerei la misura role-stop:supervisor nello state_dir, con '
                      'motivo e fine: prova; da completare', done.stdout)
        self.assertEqual(self.measure_calls(), calls)

    def test_role_switch_keeps_the_acl_of_the_overlay(self):
        # #885: the rewrite of the overlay copied only its owner and mode, and lost the ACL
        # entry that lets the users of the roles read it: supervisor-token.py then failed.
        getfacl, setfacl = shutil.which('getfacl'), shutil.which('setfacl')
        if getfacl is None or setfacl is None:
            self.skipTest('getfacl or setfacl is not installed (package acl)')
        self.role_project()
        (self.bin / 'getfacl').unlink(missing_ok=True)  # the real one, as setfacl
        if subprocess.run([setfacl, '-m', f'u:{ME}:r--', str(self.overlay)],
                          capture_output=True).returncode != 0:
            self.skipTest('the file system of the temporary directory has no ACLs')

        def acl():
            return subprocess.run([getfacl, '-p', '--omit-header', str(self.overlay)],
                                  capture_output=True, text=True, check=True).stdout

        before = acl()
        self.assertIn(f'user:{ME}:r--', before)
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table('supervisor')['kind'], 'codex')
        self.assertEqual(acl(), before)
        done = self.role('switch', 'supervisor', '--cli', 'claude', '--model', 'claude-opus-5-5')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table('supervisor')['kind'], 'claude')
        self.assertEqual(acl(), before)

    def test_role_switch_without_the_acl_of_the_overlay_changes_nothing(self):
        # #885: a copy of the ACL that fails stops the command as chown and chmod do.
        self.role_project()
        self.shim('getfacl', f'echo "user::rw-"\necho "user:{ME}:r--"\necho "group::---"\n'
                             'echo "mask::r--"\necho "other::---"')
        self.shim('setfacl', 'echo "setfacl: operazione non permessa" >&2\nexit 1')
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertIn("l'overlay non si cambia", done.stderr)
        self.assertIn('resta com', done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(list(self.state_dir.glob('.config.local.toml.role-*')), [])
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check --cli codex supervisor'])

    def test_role_switch_host_replaces_only_the_session_of_the_operator(self):
        self.role_project()
        (self.sessions / 'operatore').mkdir()
        (self.sessions / 'operatore/devloop-host-widget').touch()
        self.processes('operatore', '700 1 claude')
        done = self.role('switch', 'host', '--cli', 'agy', '--model', 'gemini-4')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env --check --cli agy host',
            'kill-session operatore =devloop-host-widget',
            f'start-role --params {self.copy}/params.env --cli agy --model gemini-4 host'])
        # No overlay, no service, no process of the operator.
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual((self.procs / 'operatore').read_text(), '700 1 claude\n')
        self.assertIn('role switch host (operatore): sessione devloop-host-widget di operatore',
                      self.journal.read_text())

    def test_role_is_refused_in_maintenance_and_with_the_roles_off(self):
        self.role_project()
        maintenance = self.rest / 'maintenance'
        maintenance.write_text(f'{int(time.time())} manutenzione - Sezione\n')
        self.as_root(maintenance)
        done = self.role('stop', 'supervisor')
        self.assertEqual(done.returncode, 2)
        self.assertIn('è in manutenzione', done.stderr)
        maintenance.unlink()
        self.roles_off_of_root()
        done = self.role('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 2)
        self.assertIn('sono spenti per la pausa (pause --roles-off', done.stderr)
        self.assertEqual(self.overlay.read_text(), self.ROLE_OVERLAY)
        self.assertEqual(self.mutating_calls(), [])
        # Only the operator: no role has a rule of sudo for it.
        for sudoers in ('sudoers-supervisor', 'sudoers-agent'):
            self.assertNotIn('role ', (OPS / 'host' / sudoers).read_text())

    # The sessions of the roles at the boot of the host (#926) ---------------------------------

    def boot_project(self):
        """``role_project`` for ``role boot``, as the unit devloop-role-boot@widget runs it at
        the boot of the host: as root, without SUDO_UID nor SUDO_USER. ``systemctl is-enabled``
        says the service enabled unless ``self.tmp/disabled`` exists; the lock of the host is
        ``self.lock``."""
        self.role_project()
        q = shlex.quote
        self.shim('systemctl', f'''case $1 in
    is-enabled) [ ! -e {q(str(self.tmp / 'disabled'))} ] ;;
    *) echo "systemctl $*" >> "$OPS_TEST_CALLS" ;;
esac''')
        self.lock = self.tmp / 'role-boot.lock'
        text = self.command.read_text()
        old = '\nROLE_BOOT_LOCK=/run/devloop-role-boot.lock\n'
        self.assertIn(old, text)
        self.command.write_text(text.replace(old, f'\nROLE_BOOT_LOCK={q(str(self.lock))}\n'))

    def boot(self, *args):
        """``devloop --project widget role boot`` as the unit runs it, with the operator's uid
        (the owner of the checkout of the tests)."""
        return self.devloop('--project', 'widget', 'role', 'boot',
                            *(args or ('--operator-uid', str(os.getuid()))))

    def started(self):
        return [call for call in self.mutating_calls() if call.startswith('start-role ')]

    def test_role_boot_opens_the_supervisor_turned_on(self):
        self.boot_project()
        done = self.boot()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The same start-role.sh and parameters as resume, waiting for the first beat
        # (start-role.sh, without --startup-timeout: 300s). #992: the supervisor alone, even
        # with the tables of the retired coordinator left in the overlay.
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor'])
        self.assertIn(f'devloop: riavvio il supervisor: {self.checkout}/ops/host/start-role.sh\n',
                      done.stdout)
        self.assertIn('devloop: role boot: sessioni dei ruoli del progetto widget avviate o già '
                      'aperte: supervisor\n', done.stdout)
        self.assertNotIn('coordinator', done.stdout + done.stderr)
        # Nothing to do the second time: the sessions are open.
        self.calls.unlink()
        done = self.boot()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn('devloop: la sessione devloop-supervisor-widget del supervisor è già '
                      'aperta: non la riavvio\n', done.stdout)

    def test_role_boot_opens_only_the_roles_turned_on_in_the_overlay(self):
        self.boot_project()
        for overlay, roles in (
                (self.ROLE_OVERLAY.split('[roles.coordinator]')[0], ['supervisor']),
                # roles.supervisor not as a table: no session of start-role.sh.
                ('[roles]\nsupervisor = "claude"\n', []),
                ('', [])):
            with self.subTest(roles=roles):
                shutil.rmtree(self.sessions)
                self.sessions.mkdir()
                self.calls.unlink(missing_ok=True)
                self.overlay.write_text(overlay)
                done = self.boot()
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.started(), [
                    f'start-role --params {self.copy}/params.env {role}' for role in roles])
                # #992: the retired coordinator is not looked at.
                self.assertNotIn('coordinator', done.stdout)
        self.assertIn("devloop: role boot: il supervisor è spento (l'overlay non ha "
                      '[roles.supervisor] come tabella)\n', done.stdout)
        self.assertIn('nessuna sessione dei ruoli del progetto widget da riaprire', done.stdout)

    def test_role_boot_opens_nothing_the_operator_wanted_stopped(self):
        self.boot_project()
        start = int(time.time()) - 600
        maintenance = self.rest / 'maintenance'
        pause = self.rest / 'pause'
        stopped = self.rest / 'supervisor.stopped'
        # The maintenance, the pause, the pause with the roles off: no session.
        for files, why in (
                ({maintenance: f'{start} manutenzione - Sezione\n'},
                 'role boot: il progetto widget è in manutenzione'),
                ({pause: f'{start} pausa\n'},
                 'role boot: il progetto widget è in pausa dal '),
                ({pause: f'{start} pausa\n',
                  self.rest / 'roles-off': f'{start} ruoli-spenti supervisor\n'},
                 'role boot: i ruoli del progetto widget sono spenti per la pausa '
                 '(pause --roles-off')):
            with self.subTest(why=why):
                for path, text in files.items():
                    path.write_text(text)
                self.as_root(*files)
                self.calls.unlink(missing_ok=True)
                done = self.boot()
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(why, done.stdout)
                self.assertEqual(self.mutating_calls(), [])
                for path in files:
                    path.unlink()
        # The supervisor stopped with role stop stays closed.
        stopped.write_text(f'{start} fermato operatore\n')
        self.as_root(stopped)
        done = self.boot()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn("devloop: role boot: il supervisor è fermato dall'operatore dalle ", done.stdout)
        self.assertTrue(stopped.exists())
        # The files of another user are no stop: a role cannot keep itself closed.
        shutil.rmtree(self.sessions)
        self.sessions.mkdir()
        self.calls.unlink(missing_ok=True)
        self.as_root()
        pause.write_text(f'{start} pausa\n')
        done = self.boot()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.started(),
                         [f'start-role --params {self.copy}/params.env supervisor'])

    def test_role_boot_needs_the_service_enabled(self):
        self.boot_project()
        (self.tmp / 'disabled').touch()
        done = self.boot()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: role boot: devloop@widget non è abilitato: le sessioni dei ruoli '
                      'del progetto widget non si riaprono\n', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_role_boot_does_not_retry_a_role_that_does_not_start_and_says_what_to_do(self):
        self.boot_project()
        (self.failing / 'supervisor').touch()
        done = self.boot()
        # The unit fails: one start of the supervisor, which did not write its first beat, and
        # no other attempt.
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor'])
        self.assertIn('devloop: role boot: le sessioni di supervisor del progetto widget non sono '
                      "ripartite all'avvio dell'host, e non si riprovano da sole: il watchdog dei "
                      'ruoli le segnala.', done.stderr)
        self.assertIn('Togliere la causa: entrare nella sessione rimasta aperta e rispondere alla '
                      'CLI, oppure chiuderla e riavviare il ruolo:\n'
                      '  devloop --project widget role start supervisor\n', done.stderr)
        self.assertIn('role boot: le sessioni di supervisor', self.journal.read_text())

    def test_role_boot_runs_start_role_only_from_a_checkout_of_root_or_of_the_operator(self):
        self.boot_project()
        # The checkout is of a user other than root: the user's of the tests, or nobody's when
        # the tests run as root.
        owner = self.checkout.stat().st_uid
        if owner == 0:
            owner = 65534
            os.chown(self.checkout, owner, -1)
        # Without --operator-uid, or with another uid, only root's counts; SUDO_UID and
        # ROLES_OPERATOR_UID of the environment count neither.
        for args, environ in (((), {}),
                              (('--operator-uid', str(owner + 1)), {}),
                              (('--operator-uid', '0'), {'ROLES_OPERATOR_UID': str(owner)})):
            with self.subTest(args=args, environ=environ):
                self.calls.unlink(missing_ok=True)
                done = self.devloop('--project', 'widget', 'role', 'boot', *args, **environ)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(f"devloop: non riavvio il supervisor: {self.checkout} non c'è, o non "
                              "è di root o dell'operatore", done.stderr)
                self.assertEqual(self.started(), [])
        for args, why in ((('--operator-uid', 'x'), "--operator-uid vuole un uid numerico: 'x'"),
                          (('supervisor',), 'role boot vuole solo --operator-uid'),
                          (('--dry-run',), 'role boot vuole solo --operator-uid')):
            with self.subTest(args=args):
                done = self.boot(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        done = self.role('status', '--operator-uid', str(os.getuid()))
        self.assertEqual(done.returncode, 2)
        self.assertIn('--operator-uid vale solo per role boot', done.stderr)
        self.assertEqual(self.started(), [])

    def test_role_boot_starts_the_roles_one_project_at_a_time_on_the_host(self):
        self.boot_project()
        # start-role.sh leaves a process running, as the tmux server of the sessions: it ends
        # by itself when the test removes its marker, at most after 30 seconds.
        daemons = self.tmp / 'daemons'
        running = self.tmp / 'daemons-running'
        running.touch()
        self.addCleanup(running.unlink, missing_ok=True)
        q = shlex.quote
        script = self.checkout / 'ops/host/start-role.sh'
        script.write_text(script.read_text() + (
            f'((end=$((SECONDS + 30)); while [ -e {q(str(running))} ] && [ $SECONDS -lt $end ]; '
            f'do sleep 0.1; done) >/dev/null 2>&1 </dev/null & echo $! >> {q(str(daemons))})\n'))
        # Another project of the host holds the lock while it starts its roles.
        holder = subprocess.Popen(['flock', '-x', str(self.lock), 'sleep', '60'])
        self.addCleanup(holder.wait)
        self.addCleanup(holder.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', str(self.lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock is not held')
            time.sleep(0.05)
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_UID='0', OPS_TEST_OWNER='0', OPS_TEST_CALLS=str(self.calls),
                   LC_ALL='C.UTF-8')
        env.pop('SUDO_UID', None)
        boot = subprocess.Popen([BASH, str(self.command), '--project', 'widget', 'role', 'boot',
                                 '--operator-uid', str(os.getuid())], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env,
                                stdin=subprocess.DEVNULL, cwd=self.tmp)
        self.addCleanup(boot.kill)
        time.sleep(1.5)
        self.assertIsNone(boot.poll())
        self.assertEqual(self.mutating_calls(), [])
        holder.kill()
        out, err = boot.communicate(timeout=60)
        self.assertEqual(boot.returncode, 0, out + err)
        self.assertIn("devloop: role boot: aspetto gli avvii dei ruoli di un altro progetto "
                      "dell'host (uno per volta)\n", out)
        self.assertEqual(len(self.started()), 1)
        # The lock goes with the command: the processes it leaves running do not hold it, and
        # the next project of the host does not wait for them.
        self.assertEqual(len(daemons.read_text().split()), 1)
        self.assertEqual(subprocess.run(['flock', '-n', str(self.lock), 'true']).returncode, 0)

    def test_the_unit_of_the_sessions_at_boot(self):
        # #926: one instance per project, of root, after the service of the project, enabled
        # for the boot of the host; no retry, and the tmux server of the sessions outlives it.
        unit = (OPS / 'host/devloop-role-boot@.service').read_text()
        self.assertIn('\nType=exec\n', unit)
        self.assertIn('\nKillMode=process\n', unit)
        self.assertIn('\nWantedBy=multi-user.target\n', unit)
        self.assertNotRegex(unit, r'(?m)^(Restart|User|ExecStart)=')
        dropin = render('host/role-boot-project.conf', {
            'REPO': 'brushtyler/widget', 'SERVICE_NAME': 'devloop@widget',
            'DEVLOOP_COMMAND': '/usr/local/bin/devloop', 'OPS_INSTANCE': 'widget',
            'ROLE_BOOT_UID': '1000'})
        self.assertIn('\nAfter=devloop@widget.service\n', dropin)
        self.assertIn('\nExecStart=/usr/local/bin/devloop --project widget role boot '
                      '--operator-uid 1000\n', dropin)
        self.assertNotRegex(dropin, r'@[A-Z_]+@')
        # #993: the supervisor alone; setup-supervisor.sh installs them, and the retired
        # coordinator (ADR 0013, step 5) and its setup script are no longer named.
        self.assert_supervisor_only('devloop-role-boot@.service', 'role-boot-project.conf')

    def assert_supervisor_only(self, *names):
        for name in names:
            text = ' '.join(re.sub(r'(?m)^#', '', (OPS / 'host' / name).read_text()).split())
            with self.subTest(file=name):
                self.assertRegex(text, r'setup-supervisor\.sh l[ao] installa')
                self.assertNotIn('setup-coordinator.sh', text)
                self.assertNotRegex(text, r'(?i)coordinator\b|coordinatore(?! è ritirato)')

    # The periodic restart of the sessions of the roles (#950) ---------------------------------

    def restart(self, *args):
        """``devloop --project widget role restart`` as its unit runs it, once a day."""
        return self.devloop('--project', 'widget', 'role', 'restart',
                            *(args or ('--operator-uid', str(os.getuid()))))

    def at_rest(self, role):
        """``role`` at rest, a safe point: its open session, with a pane of its own, the state
        "<ora> riposo" of its wake-up and its lock held."""
        session = self.open_session(role)
        pane = 300 if role == 'supervisor' else 400
        session.write_text(f'{pane}\n')
        (self.rest / role).write_text(f'{int(time.time()) - 60} riposo\n')
        self.hold_lock(role)
        return session, pane

    def test_role_restart_restarts_the_sessions_of_the_roles_at_rest(self):
        self.boot_project()
        supervisor, s_pane = self.at_rest('supervisor')
        # #992: a session of the retired coordinator at rest, with its tables left in the
        # overlay, is not the command's: it stays as it is.
        coordinator, c_pane = self.at_rest('coordinator')
        self.processes('supervisor-set', f'{s_pane} 1 claude --model x',
                       f'{s_pane + 1} 1 claude --resume')
        self.came_from('devloop-supervisor-widget', s_pane + 1)
        self.processes('coordinator-set', f'{c_pane} 1 codex')
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # Its processes stopped (those of the session and the one that came from it) and held
        # at rest until its session is closed, then continued and ended, and the session
        # started again by start-role.sh, which waits for its first beat.
        self.assertEqual(self.mutating_calls(), [
            f'kill -STOP {s_pane} {s_pane + 1}',
            'kill-session supervisor-set =devloop-supervisor-widget',
            f'kill -CONT {s_pane} {s_pane + 1}',
            f'kill -TERM {s_pane} {s_pane + 1}',
            f'start-role --params {self.copy}/params.env supervisor'])
        self.assertTrue(supervisor.exists())
        self.assertTrue(coordinator.exists())
        self.assertEqual((self.procs / 'coordinator-set').read_text(), f'{c_pane} 1 codex\n')
        self.assertIn('devloop: role restart: progetto widget, sessioni riavviate: supervisor; '
                      'rinviate a domani: nessuna\n', done.stdout)
        self.assertNotIn('coordinator', done.stdout + done.stderr)
        self.assertIn('role restart: progetto widget, sessioni riavviate', self.journal.read_text())

    def test_role_restart_defers_a_busy_role_or_one_with_an_uncertain_state(self):
        self.boot_project()
        for case in ('busy', 'state without its lock', 'state of a pause', 'unknown process',
                     'unreadable table'):
            with self.subTest(case=case):
                shutil.rmtree(self.sessions)
                self.sessions.mkdir()
                for path in self.rest.iterdir():
                    if path.is_file():
                        path.unlink()
                self.calls.unlink(missing_ok=True)
                self.overlay.write_text(self.ROLE_OVERLAY.split('[roles.coordinator]')[0])
                session = self.open_session('supervisor')
                session.write_text('300\n')
                self.processes('supervisor-set', '300 1 claude')
                if case == 'state without its lock':
                    (self.rest / 'supervisor').write_text(f'{int(time.time())} riposo\n')
                elif case == 'state of a pause':
                    (self.rest / 'supervisor').write_text(f'{int(time.time())} pausa\n')
                    self.hold_lock('supervisor')
                elif case != 'busy':
                    self.at_rest('supervisor')
                if case == 'unknown process':
                    # A process of its CLI outside the session, without the session it came from:
                    # it may serve another project of the same user.
                    self.processes('supervisor-set', '300 1 claude', '301 1 claude')
                if case == 'unreadable table':
                    self.overlay.write_text('[roles.supervisor]\nkind = "claude"\n')
                done = self.restart()
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                # Nothing is touched: the session stays as it is, until tomorrow's attempt.
                self.assertEqual(self.mutating_calls(), [])
                self.assertTrue(session.exists())
                self.assertIn('il riavvio si rinvia al tentativo di domani', done.stdout)
                self.assertIn('sessioni riavviate: nessuna; rinviate a domani: supervisor\n',
                              done.stdout)

    def test_role_restart_restarts_nothing_the_operator_wanted_stopped(self):
        self.boot_project()
        supervisor, _ = self.at_rest('supervisor')
        coordinator, _ = self.at_rest('coordinator')
        start = int(time.time()) - 600
        maintenance = self.rest / 'maintenance'
        pause = self.rest / 'pause'
        # The maintenance, the pause, the pause with the roles off: no session is closed.
        for files, why in (
                ({maintenance: f'{start} manutenzione - Sezione\n'},
                 'role restart: il progetto widget è in manutenzione'),
                ({pause: f'{start} pausa\n'},
                 'role restart: il progetto widget è in pausa dal '),
                ({pause: f'{start} pausa\n',
                  self.rest / 'roles-off': f'{start} ruoli-spenti supervisor\n'},
                 'role restart: i ruoli del progetto widget sono spenti per la pausa '
                 '(pause --roles-off')):
            with self.subTest(why=why):
                for path, text in files.items():
                    path.write_text(text)
                self.as_root(*files)
                self.calls.unlink(missing_ok=True)
                done = self.restart()
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(why, done.stdout)
                self.assertEqual(self.mutating_calls(), [])
                for path in files:
                    path.unlink()
        # The supervisor stopped with role stop: its session is not touched, nor the one of
        # the retired coordinator (#992).
        stopped = self.rest / 'supervisor.stopped'
        stopped.write_text(f'{start} fermato operatore\n')
        self.as_root(stopped)
        self.calls.unlink(missing_ok=True)
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn("devloop: role restart: il supervisor è fermato dall'operatore dalle ",
                      done.stdout)
        self.assertTrue(supervisor.exists())
        self.assertTrue(coordinator.exists())
        # The supervisor off in the overlay: likewise.
        self.overlay.write_text('[run]\nrest_dir = "/coordination/rest"\n')
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn("devloop: role restart: il supervisor è spento (l'overlay non ha "
                      '[roles.supervisor] come tabella)\n', done.stdout)
        self.overlay.write_text(self.ROLE_OVERLAY)
        # A closed session is not opened: the restart only restarts an open one.
        stopped.unlink()
        supervisor.unlink()
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn('nessuna sessione devloop-supervisor-widget di supervisor-set: il riavvio '
                      'periodico riavvia solo una sessione aperta', done.stdout)

    def test_role_restart_holds_the_role_at_rest_until_its_session_is_closed(self):
        # The wake-up can end the rest after the first check. The rest is checked again with
        # the processes of the session stopped (its CLI, and the wake-up below it, which holds
        # the lock): from there they cannot leave the rest until the session is closed. A
        # wake-up just before they stop, the last moment it can come, defers the restart: the
        # processes continue, and the session stays as it is.
        self.boot_project()
        self.overlay.write_text(self.ROLE_OVERLAY.split('[roles.coordinator]')[0])
        on_stop = self.tmp / 'on-stop'
        q = shlex.quote
        for case in ('the state removed', 'the lock released'):
            with self.subTest(case=case):
                self.calls.unlink(missing_ok=True)
                session = self.open_session('supervisor')
                session.write_text('300\n')
                self.processes('supervisor-set', '300 1 claude', '301 300 bash role-wait.sh --rest')
                (self.rest / 'supervisor').write_text(f'{int(time.time()) - 60} riposo\n')
                holder = self.hold_lock('supervisor')
                if case == 'the state removed':
                    # The wake-up takes the role out of the rest (end_rest), then reads its box.
                    wake = f'rm -f {q(str(self.rest / "supervisor"))}'
                else:
                    # The wake-up ends on a signal of the sentinel: the state stays, the lock
                    # goes with it.
                    wake = (f'pkill -P {holder.pid} sleep\n'
                            f'while ! flock -n -s {q(str(self.rest / "supervisor.lock"))} true; '
                            'do sleep 0.05; done')
                on_stop.write_text(f'#!/bin/sh\n{wake}\n')
                on_stop.chmod(0o755)
                done = self.restart()
                on_stop.unlink()
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.mutating_calls(), ['kill -STOP 300 301', 'kill -CONT 300 301'])
                self.assertTrue(session.exists())
                self.assertIn("devloop: role restart: il supervisor si è svegliato: la sessione "
                              "devloop-supervisor-widget resta com'è, il riavvio si rinvia al "
                              'tentativo di domani\n', done.stdout)
                self.assertIn('sessioni riavviate: nessuna; rinviate a domani: supervisor\n',
                              done.stdout)
                subprocess.run(['pkill', '-P', str(holder.pid), 'sleep'])
                holder.wait()
        # Without a wake-up the role stays at rest, stopped, until its session is closed.
        self.hold_lock('supervisor')
        self.calls.unlink()
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [
            'kill -STOP 300 301', 'kill-session supervisor-set =devloop-supervisor-widget',
            'kill -CONT 300 301', 'kill -TERM 300 301',
            f'start-role --params {self.copy}/params.env supervisor'])

    def test_role_restart_and_the_blocks_of_the_operator_are_one_at_a_time(self):
        # #950, point 3: a pause, a maintenance or a stop is never written halfway
        # through a restart. The restart holds the lock of the project from the reading of the
        # blocks to the reopening of the sessions; the commands of the operator take it before
        # writing theirs.
        self.boot_project()
        lock = self.tmp / 'devloop-role-restart-widget.lock'
        q = shlex.quote
        self.at_rest('supervisor')
        self.overlay.write_text(self.ROLE_OVERLAY.split('[roles.coordinator]')[0])
        # While start-role.sh waits for the first beat the lock is still held, by the restart
        # only: start-role.sh, and the tmux server it leaves, do not have it.
        marks = self.tmp / 'marks'
        script = self.checkout / 'ops/host/start-role.sh'
        script.write_text(script.read_text() + (
            f'flock -n {q(str(lock))} true && echo free >> {q(str(marks))} '
            f'|| echo held >> {q(str(marks))}\n'
            f'[ -e /proc/$$/fd/8 ] && echo fd8 >> {q(str(marks))}\n'
            f'[ -e /proc/$$/fd/9 ] && echo fd9 >> {q(str(marks))}\n'
            'exit 0\n'))
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(marks.read_text(), 'held\n')
        self.assertEqual(subprocess.run(['flock', '-n', str(lock), 'true']).returncode, 0)

        def hold(seconds, then=''):
            """The lock held for ``seconds``, as a restart (or a command) in progress holds it;
            ``then`` runs before it is released. Only flock holds it (-o): ending flock
            releases it."""
            holder = subprocess.Popen(['flock', '-o', '-x', str(lock), 'sh', '-c',
                                       f'sleep {seconds}; {then}'])
            self.addCleanup(holder.wait)
            self.addCleanup(holder.kill)
            deadline = time.time() + 10
            while subprocess.run(['flock', '-n', str(lock), 'true']).returncode == 0:
                self.assertLess(time.time(), deadline, 'the lock is not held')
                time.sleep(0.05)
            return holder

        # A restart in progress that does not end: each block is refused after
        # ROLE_RESTART_WAIT, with nothing written.
        text = self.command.read_text()
        self.assertIn('\nROLE_RESTART_WAIT=900\n', text)
        self.command.write_text(text.replace('\nROLE_RESTART_WAIT=900\n',
                                             '\nROLE_RESTART_WAIT=1\n'))
        holder = hold(60)
        self.calls.unlink(missing_ok=True)
        for args in (('pause',), ('pause', '--roles-off'),
                     ('maintenance', 'start', 'Una sezione'),
                     ('role', 'stop', 'supervisor')):
            with self.subTest(args=args):
                done = self.devloop('--project', 'widget', *args, SUDO_UID=str(os.getuid()),
                                    SUDO_USER='operatore')
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn('aspetto al più 1s la fine del riavvio periodico delle sessioni '
                              'dei ruoli del progetto widget', done.stdout)
                self.assertIn(f'il lock del riavvio periodico {lock} è ancora tenuto dopo 1s',
                              done.stderr)
                self.assertEqual(self.mutating_calls(), [])
                self.assertEqual(sorted(p.name for p in self.rest.iterdir()
                                        if not p.name.startswith('supervisor')), [])
        holder.kill()
        holder.wait()
        # A restart that ends while the operator's pause waits: the pause comes after it.
        self.command.write_text(text.replace('\nROLE_RESTART_WAIT=900\n',
                                             '\nROLE_RESTART_WAIT=30\n'))
        hold(1.5, then=f'echo restarted >> {q(str(self.calls))}')
        done = self.devloop('--project', 'widget', 'pause', SUDO_UID=str(os.getuid()),
                            SUDO_USER='operatore')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: pause: aspetto al più 30s la fine del riavvio periodico',
                      done.stdout)
        self.assertEqual(self.mutating_calls()[0], 'restarted')
        self.assertTrue((self.rest / 'pause').exists())
        (self.rest / 'pause').unlink()
        # A command of the operator in progress, which writes its block (here the pause) while
        # the restart waits for it: the restart reads it, and closes nothing.
        pause = self.rest / 'pause'
        self.as_root(pause)
        self.calls.unlink(missing_ok=True)
        hold(1.5, then=f'echo "$(date +%s) pausa" > {q(str(pause))}')
        done = self.restart()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('role restart: il progetto widget è in pausa dal ', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_role_restart_does_not_retry_a_role_without_its_first_beat(self):
        self.boot_project()
        self.at_rest('supervisor')
        (self.failing / 'supervisor').touch()
        done = self.restart()
        # The unit fails: one start of the supervisor, which did not write its first beat, and
        # no other attempt.
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(self.started(), [
            f'start-role --params {self.copy}/params.env supervisor'])
        self.assertIn('devloop: role restart: le sessioni di supervisor del progetto widget non '
                      'sono state riavviate, e non si riprovano da sole', done.stderr)
        self.assertIn('  devloop --project widget role start supervisor\n', done.stderr)
        self.assertNotIn('role start coordinator', done.stderr)
        self.assertIn('role restart: le sessioni di supervisor', self.journal.read_text())

    def test_role_restart_closes_nothing_without_the_checkout_to_reopen_it(self):
        self.boot_project()
        session, _ = self.at_rest('supervisor')
        self.overlay.write_text(self.ROLE_OVERLAY.split('[roles.coordinator]')[0])
        # The checkout is of a user other than root: the user's of the tests, or nobody's when
        # the tests run as root. With another --operator-uid it does not count, and root would
        # not reopen the session: none is closed.
        owner = self.checkout.stat().st_uid
        if owner == 0:
            owner = 65534
            os.chown(self.checkout, owner, -1)
        done = self.restart('--operator-uid', str(owner + 1))
        self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [])
        self.assertTrue(session.exists())
        self.assertIn(f"devloop: role restart: il supervisor non si riavvia: {self.checkout} non "
                      "c'è, o non è di root o dell'operatore", done.stdout)
        for args, why in ((('supervisor',), 'role restart vuole solo --operator-uid'),
                          (('--dry-run',), 'role restart vuole solo --operator-uid')):
            with self.subTest(args=args):
                done = self.restart(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)

    def test_the_units_of_the_periodic_restart(self):
        # #950: one attempt a day at the hour of the drop-in of the timer, a missed one not made
        # up; no retry, nothing that keeps the unit active until the next day, and the tmux
        # server of the sessions outlives it.
        unit = (OPS / 'host/devloop-role-restart@.service').read_text()
        self.assertIn('\nType=oneshot\n', unit)
        self.assertIn('\nKillMode=process\n', unit)
        self.assertNotRegex(unit, r'(?m)^(Restart|RemainAfterExit|User|ExecStart)=')
        timer = (OPS / 'host/devloop-role-restart@.timer').read_text()
        self.assertIn('\nPersistent=false\n', timer)
        self.assertIn('\nWantedBy=timers.target\n', timer)
        self.assertNotRegex(timer, r'(?m)^On[A-Za-z]+=')
        dropin = render('host/role-restart-project.conf', {
            'REPO': 'brushtyler/widget', 'SERVICE_NAME': 'devloop@widget',
            'DEVLOOP_COMMAND': '/usr/local/bin/devloop', 'OPS_INSTANCE': 'widget',
            'ROLE_BOOT_UID': '1000'})
        self.assertIn('\nAfter=devloop@widget.service\n', dropin)
        self.assertIn('\nExecStart=/usr/local/bin/devloop --project widget role restart '
                      '--operator-uid 1000\n', dropin)
        self.assertNotRegex(dropin, r'@[A-Z_]+@')
        timer_dropin = render('host/role-restart-timer-project.conf', {'ROLE_RESTART_HOUR': '4'})
        self.assertIn('\nOnCalendar=*-*-* 4:00:00 UTC\n', timer_dropin)
        # #993: the supervisor alone, installed by setup-supervisor.sh only.
        self.assert_supervisor_only('devloop-role-restart@.service', 'devloop-role-restart@.timer',
                                    'role-restart-project.conf',
                                    'role-restart-timer-project.conf')

    def test_the_guides_of_boot_restart_pause_and_resume_name_the_supervisor_alone(self):
        # #993 (ADR 0013, step 5, part 4): the reopening at the boot of the host (#926), the
        # periodic restart (#950), the pause with the roles off and the resume treat the
        # supervisor alone, as the command of #992 already does; the guides no longer describe
        # a session of the coordinator, nor role disable (gone with #992).
        readme = ' '.join((OPS / 'README.md').read_text().split())
        start = readme.index('**I ruoli spenti per ordine dell\'operatore** (#748)')
        section = readme[start:readme.index('**La manutenzione dell\'host** (#705)', start)]
        for gone in ('poi il coordinatore', '[roles.coordinator]', 'role disable',
                     'coordinatore acceso', 'due sessioni dell\'agent'):
            with self.subTest(gone=gone):
                self.assertNotIn(gone, section)
        for phrase in ('la sessione aperta del supervisore (`devloop-supervisor-<progetto>`',
                       'la sessione del supervisore acceso (`[roles.supervisor]` come tabella)',
                       'riavvia solo la sessione esistente del supervisore',
                       'il coordinatore non riparte',
                       'migrate.md#la-riapertura-e-il-riavvio-del-solo-supervisore-993'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        pause = readme[readme.index('**La pausa dell\'operatore** (#685'):start]
        self.assertNotIn('per il coordinatore una riga di `run.log`', pause)
        section = docs.plan_section('docs/devloop/guide.md', 'The pause of the operator')
        docs.assert_documented(self, section, issues=(748, 950, 993), phrases=(
            'the open session of the supervisor to wait in pause',
            'the reopening at the boot of the host, the periodic restart, the roles off and the '
            'resume neither start nor close a session of it'))
        self.assertEqual(section.missing(['two sessions of the agent']),
                         ['two sessions of the agent'])
        # The step on the host: the units and the drop-ins rewritten by setup-supervisor.sh.
        section = docs.plan_section(
            'ops/host/migrate.md', 'La riapertura e il riavvio del solo supervisore (#993)')
        docs.assert_documented(self, section, phrases=(
            '### Comandi', 'maintenance start "La riapertura e il riavvio del solo supervisore '
            '(#993)"', 'sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> '
            '--dry-run', '`devloop-role-boot@.service`', '`devloop-role-restart@.timer`',
            '**il pin a mano**', 'non esegue `role boot` né `role restart`', '**Rollback**'))
        self.assertEqual(section.missing(['setup-coordinator.sh --params']),
                         ['setup-coordinator.sh --params'])

    def test_the_box_and_the_parameters_of_the_coordinator_are_gone(self):
        # #994 (ADR 0013, step 5, part 5): the mailbox has to-supervisor/ and to-operator/ only,
        # and the parameters of the coordinator no script reads have no default; what is left
        # on the host goes with the section of migrate.md that the host_step names.
        lib = (OPS / 'lib.sh').read_text()
        self.assertIn("\nCOORDINATION_BOXES='to-supervisor'\n", lib)
        for name in ('COORDINATOR_USER', 'COORDINATOR_OPS_DIR', 'COORDINATOR_WAIT_PERIOD',
                     'EVENTS_STALE_AFTER'):
            with self.subTest(name=name):
                self.assertNotIn(f'${{{name}', lib)
                self.assertNotIn(f'${name}', lib)
                self.assertNotIn(name, (OPS / 'host/devloop-command-project').read_text())
                self.assertNotRegex((OPS / 'params.env.example').read_text(),
                                    rf'(?m)^#? ?{name}=')
        self.assertNotIn('overlay_coordinator_on', lib)
        for path in ('host/mailbox.sh', 'host/setup-supervisor.sh', 'host/check-host.sh',
                     'host/start-role.sh'):
            with self.subTest(path=path):
                text = (OPS / path).read_text()
                self.assertNotIn('$COORDINATOR_USER', text)
                self.assertNotIn('$COORDINATOR_OPS_DIR', text)
                self.assertNotIn('send --to coordinator', text)
        # The step on the host.
        section = docs.plan_section('ops/host/migrate.md',
                                    'La casella del coordinatore tolta (#994)')
        docs.assert_documented(self, section, phrases=(
            '### Comandi', 'maintenance start "La casella del coordinatore tolta (#994)"',
            'cp -a <COORDINATION_DIR>/to-coordinator <lavoro>/to-coordinator.994-<progetto>',
            "find <lavoro>/to-coordinator.994-<progetto> -maxdepth 1 -type f ! -name '.*'",
            'rm -r <COORDINATION_DIR>/to-coordinator',
            "sed -i -E '/^(COORDINATOR_[A-Z_]+|EVENTS_STALE_AFTER)=/d' <parametri>",
            'sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run',
            'sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run',
            'test -d <COORDINATOR_OPS_DIR> && rm -r <COORDINATOR_OPS_DIR>',
            '**il pin a mano**', 'sudo bash <checkout>/ops/host/check-host.sh --params '
            '<parametri> --no-apps', '**Rollback**'))
        readme = (OPS / 'README.md').read_text()
        self.assertIn('(host/migrate.md#la-casella-del-coordinatore-tolta-994)', readme)
        # The documented syntax of the script names the two boxes left, not the coordinator.
        self.assertIn('`send --to supervisor|operator` pubblica', readme)
        self.assertIn("toglie dalle `done/` delle due caselle", readme)
        self.assertNotIn('delle tre caselle', readme)
        host = (ROOT / 'docs/devloop/roles/host.md').read_text()
        self.assertIn('send --to <supervisor|operator> --file <file>', host)
        for path, text in (('ops/README.md', readme), ('docs/devloop/roles/host.md', host)):
            with self.subTest(path=path):
                self.assertNotRegex(text, r'--to <?[a-z|]*coordinator')
        self.assertIn('La casella del coordinatore tolta (#994)',
                      (OPS / 'host/check-host.sh').read_text())
