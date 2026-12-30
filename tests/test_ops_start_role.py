"""ops/host/start-role.sh and the readiness of the CLIs (#1029, split from tests/test_ops.py,
#977): the session of a role in tmux with the CLI and the model of its table (#531), its first
message, its start with the heartbeat or the rest (#745) and the sessions of two projects of the
same host; and ops_cli_readiness of ops/lib.sh (#753), whether a CLI is ready for the user of a
role, with the trust of Claude Code in the working directory of the role.

The scripts run here as the user of the tests on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``tmux``, …), and the tests check what
ran. The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from helpers.ops import (BASH, FAKE_COORDINATOR, FAKE_SUPERVISOR, GROUP, ME, OPS, ROLE_RUNBOOKS,
                         ROOT, OpsTestCase)

FAKE_OPERATOR = 'opsdry-operator'
# The supervisor of a second project of the same host (#629).
FAKE_SUPERVISOR_2 = 'opsdry-supervisor-2'
# The longest command the fake tmux accepts (#621): tmux 3.6 takes 15,000 bytes, not 16,500.
TMUX_COMMAND_LIMIT = 15000
# The fake of a CLI: its name, the user it runs as (the fake sudo says it), its PATH and its
# arguments, separated by NUL, in cli-args of the directory it runs in. Then, by OPS_TEST_CLI
# (#745), what the role does at its start, in the mailbox OPS_TEST_BOX: beat, the heartbeat of
# role-wait.sh; rest, its state of rest; trust, it stops on the question of the trust of the folder
# of Claude Code; silent, it stops elsewhere. The role is the one its first message names.
FAKE_CLI = '''#!/bin/sh
printf '%s\\0' "$(basename "$0")" "${OPS_TEST_AS:-}" "$PATH" "$@" > "$PWD/cli-args"
printf '%s' "${CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP-unset}" > "$PWD/cli-reap"
for last; do :; done
role=${last#You hold the role \\"}
role=${role%%\\"*}
case ${OPS_TEST_CLI:-} in
    beat)
        now=$(date +%s)
        printf '%s 3600\\n' "$now" > "$OPS_TEST_BOX/heartbeat/$role"
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s %s %s\\n' "$now" "${DEVLOOP_ROLE_SESSION:-}" "${DEVLOOP_ROLE_START_ID:-}" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/$role.session" ;;
    rest)
        now=$(date +%s)
        printf '%s riposo\\n' "$now" > "$OPS_TEST_BOX/rest/$role"
        tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
        printf '%s %s %s\\n' "$now" "${DEVLOOP_ROLE_SESSION:-}" "${DEVLOOP_ROLE_START_ID:-}" > "$tmp"
        mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/$role.session" ;;
    trust) printf '%s\\n' ' Accessing workspace:' '' \\
        ' Quick safety check: Is this a project you created or one you trust?' '' \\
        ' > 1. No, exit' '   2. Yes, I trust this folder' '' '' '' ;;
    silent) printf '%s\\n' 'Waiting for something else.' ;;
esac
'''


class StartRoleCase(OpsTestCase):
    """The host of the tests of ops/host/start-role.sh, without tests of its own, so that
    tests/test_ops_tmux_groups.py (#1169) reuses it without running those of ``StartRoleTests``
    twice. It runs from a copy of the checkout, so that the session of the agent of the host,
    which starts in the checkout, writes there. The host is simulated: ``sudo`` and ``tmux`` run
    the command they get, and each CLI is a fake in the role user's ``~/.local/bin`` that records
    what it received."""

    OVERLAY = ('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
               'provider = "anthropic"\nmodel = "claude-opus-5-5"\n\n'
               '[roles.coordinator]\nname = "codex-coordinator"\nkind = "codex"\n'
               'provider = "openai"\nmodel = "gpt-6.1-sol"\n')

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR, FAKE_COORDINATOR, FAKE_OPERATOR,
                                              FAKE_SUPERVISOR_2))
        # sudo -u USER -H -- CMD runs CMD, saying the user; tmux has only the sessions the test
        # names (OPS_TEST_SESSION), and runs the command of new-session in the directory of -c.
        self.shim('sudo', '''echo "sudo $1 $2 $3 $4 $5 $6 $7 $8 $9 ${10}" >> "$OPS_TEST_CALLS"
[ "$1" = -u ] || exit 97
user=$2; shift 2
[ "$1" = -H ] && shift
[ "$1" = -- ] && shift
# #1169: a probe of the access of the user (/usr/bin/bash -c EXPR _ PATH) to a path of
# .denied-user is refused, as the permissions would, with any user of the tests, root too.
if [ $# -eq 5 ] && [ "$1 $2 $4" = '/usr/bin/bash -c _' ] \\
        && grep -qxF -- "$5" "$OPS_TEST_CALLS.denied-user" 2>/dev/null; then
    exit 1
fi
OPS_TEST_AS=$user exec "$@"''')
        # #621: like tmux, it refuses a command over its limit (with tmux 3.6, 15,000 bytes pass
        # and 16,500 do not); it records the size of the command of new-session and the mode of
        # the file of the first message, which the session reads and removes. #745: the session
        # it starts stays open (in .sessions), unless OPS_TEST_CLOSE; the output of its command is
        # the pane, which capture-pane gives.
        self.shim('tmux', '''echo "tmux $1 $2 $3 $4 $5 $6 $7" >> "$OPS_TEST_CALLS"
size=0
for arg in "$@"; do size=$((size + ${#arg} + 1)); done
[ "$size" -le @LIMIT@ ] || { echo 'command too long' >&2; exit 1; }
case $1 in
    has-session)
        case " ${OPS_TEST_SESSION:-} " in *" ${3#=} "*) exit 0 ;; esac
        grep -qxF -- "${3#=}" "$OPS_TEST_CALLS.sessions" 2>/dev/null && exit 0
        exit 1 ;;
    capture-pane)
        [ "$2 $3" = "-p -t" ] || exit 2
        target=${4#=}
        grep -qxF -- "${target%:}" "$OPS_TEST_CALLS.sessions" 2>/dev/null || exit 1
        cat "$OPS_TEST_CALLS.pane" 2>/dev/null
        exit 0 ;;
    list-sessions)
        # #1169: the server of the user, with OPS_TEST_TMUX_PID, has two sessions; without, no
        # server, as tmux says it.
        [ -n "${OPS_TEST_TMUX_PID:-}" ] || { echo 'no server running' >&2; exit 1; }
        [ "$2 $3" = '-F #{pid}' ] || exit 2
        printf '%s\\n' "$OPS_TEST_TMUX_PID" "$OPS_TEST_TMUX_PID"
        exit 0 ;;
    run-shell)
        # #1169: the command, with the formats of tmux (## is a #), in a child of the server,
        # here with the credentials of the user of the tests; its output is that of the client.
        # With .run-shell-silent, a tmux that gives no output. A probe of a path of
        # .denied-server is refused, as the credentials of the server would, with any user of
        # the tests, root too: the exit of `[`, 1.
        [ -n "${OPS_TEST_TMUX_PID:-}" ] && [ $# -eq 2 ] || exit 1
        [ ! -e "$OPS_TEST_CALLS.run-shell-silent" ] || exit 0
        command=$(printf '%s' "$2" | sed 's/##/#/g')
        if [ -e "$OPS_TEST_CALLS.denied-server" ]; then
            while IFS= read -r denied; do
                case $command in *" '$denied' "*) echo 'devloop-probe-rc=1'; exit 0 ;; esac
            done < "$OPS_TEST_CALLS.denied-server"
        fi
        /bin/sh -c "$command"
        exit 0 ;;
    new-session)
        echo "$size" >> "$OPS_TEST_CALLS.tmux-size"
        shift
        while [ $# -gt 0 ]; do
            case $1 in
                -d) shift ;;
                -s) session=$2; shift 2 ;;
                -c) dir=$2; shift 2 ;;
                *) break ;;
            esac
        done
        # The file of the first message, after env and its variables (#746: more than one).
        for arg; do
            case $arg in */.devloop-start-role-*) stat -c '%a %n' "$arg" >> "$OPS_TEST_CALLS.first-message"; break ;; esac
        done
        [ -n "${OPS_TEST_CLOSE:-}" ] || echo "$session" >> "$OPS_TEST_CALLS.sessions"
        cd "$dir" && exec "$@" >> "$OPS_TEST_CALLS.pane" 2>&1 ;;
esac
exit 2'''.replace('@LIMIT@', str(TMUX_COMMAND_LIMIT)))
        self.operator = self.home / 'operator'
        self.shim('getent', f'''if [ "$1" = passwd ] && [ "$2" = {FAKE_OPERATOR} ]; then
    echo "{FAKE_OPERATOR}:x:1002:1002::{self.operator}:/bin/bash"; exit 0
fi
[ "$1" = group ] && [ $# -eq 2 ] || exit 2
echo "$2:x:1000:"''')
        self.checkout = self.tmp / 'checkout'
        for name in ('ops/lib.sh', 'ops/host/start-role.sh', 'devloop/config.toml',
                     *(f'docs/devloop/roles/{role}.md' for role in ROLE_RUNBOOKS)):
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.checkout / name)
        self.state = self.tmp / 'state'
        self.state.mkdir()
        self.overlay = self.state / 'config.local.toml'
        self.overlay.write_text(self.OVERLAY)
        self.clone = self.home / 'supervisor' / 'devloop'
        self.clone.mkdir(parents=True)
        # #621: the coordinator's session starts in its clone, COORDINATOR_HOME/<repository>.
        self.coordinator_clone = self.home / 'coordinator' / 'devloop'
        (self.coordinator_clone / '.git').mkdir(parents=True)
        for home in (self.home / 'supervisor', self.home / 'coordinator', self.operator):
            for cli in ('claude', 'codex', 'agy'):
                path = home / '.local' / 'bin' / cli
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(FAKE_CLI)
                path.chmod(0o755)
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state))
        # The mailbox of the parameters, with the heartbeats and the rest of the roles (#745).
        self.box = self.tmp / 'coordination'
        for name in ('heartbeat', 'rest'):
            (self.box / name).mkdir(parents=True)

    def start(self, *args, sudo_user=None, session='', cli='beat', close=False, tmux_pid=None):
        """start-role.sh with ``args``; ``session``, the names of the sessions tmux has; ``cli``,
        what the role does at its start (FAKE_CLI); ``close``, the session closes at once;
        ``tmux_pid``, the pid of the tmux server the user already has (#1169), whose status is
        under ``host_root``."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8', OPS_TEST_CLI=cli,
                   OPS_TEST_BOX=str(self.box))
        for name in ('SUDO_USER', 'OPS_TEST_SESSION', 'OPS_TEST_AS', 'OPS_TEST_CLOSE',
                     'OPS_TEST_TMUX_PID', 'OPS_HOST_ROOT',
                     'CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP'):
            env.pop(name, None)
        if sudo_user is not None:
            env['SUDO_USER'] = sudo_user
        if session:
            env['OPS_TEST_SESSION'] = session
        if close:
            env['OPS_TEST_CLOSE'] = '1'
        if tmux_pid is not None:
            env['OPS_TEST_TMUX_PID'] = str(tmux_pid)
            env['OPS_HOST_ROOT'] = str(self.host_root)
        return subprocess.run([BASH, str(self.checkout / 'ops/host/start-role.sh'), '--params',
                               str(self.params_file), *args], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=120)

    def cli_args(self, directory):
        """What the fake CLI received: its name, its user, its PATH and its arguments."""
        name, user, path, *args = (directory / 'cli-args').read_text().split('\0')[:-1]
        return name, user, path, args

    # #629: the rule of the roles of a project, in the first message of supervisor and
    # coordinator, after the repository.
    SCOPE = (' You serve only this project: you have no channel with the roles of other projects, '
             'on this host or elsewhere.')

    def assert_prompt(self, prompt, role, repo='brushtyler/devloop'):
        scope = '' if role == 'host' else self.SCOPE
        self.assertTrue(prompt.startswith(f'You hold the role "{role}" of devloop for '
                                          f'{repo}.{scope} Your instructions are the runbook '
                                          f'below (docs/devloop/roles/{role}.md'), prompt[:300])
        self.assertTrue(prompt.endswith(ROLE_RUNBOOKS[role].read_text().rstrip('\n')))

    def launches(self):
        """The sessions tmux started."""
        return [c for c in self.mutating_calls() if c.startswith('tmux new-session')]


class StartRoleTests(StartRoleCase):
    """ops/host/start-role.sh (#531): the session of a role in tmux, as the role's user, with the
    CLI and the model of its table of ``[roles]`` (for host, the operator's choice) and its
    runbook as the first message."""

    def test_check_verifies_the_cli_without_starting_anything(self):
        # #753: --check, for devloop role, says whether the CLI of the table, or of --cli, is
        # ready for the user of the role, and starts nothing.
        done = self.start('--check', '--cli', 'codex', 'supervisor')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('==> Prerequisiti di codex per opsdry-supervisor', done.stdout)
        self.assertIn('  ok: codex installata (~/.local/bin/codex)', done.stdout)
        self.assertIn('  da fare: il login, interattivo: sudo -iu opsdry-supervisor, poi codex '
                      'login', done.stdout)
        self.assertIn('codex non è pronta per il supervisor (opsdry-supervisor): fare i passi '
                      'indicati (ops/README.md, «Preparare una CLI per un ruolo»).', done.stderr)
        self.assertEqual(self.launches(), [])
        home = self.home / 'supervisor'
        (home / '.claude').mkdir()
        (home / '.claude/.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'refreshToken': 'sk-ant-ort01-SECRET-753'}}))
        (home / '.claude.json').write_text(
            json.dumps({'projects': {str(self.clone): {'hasTrustDialogAccepted': True}}}))
        (home / '.claude/settings.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'auto'}}))
        # The CLI of [roles.supervisor], claude.
        done = self.start('--check', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('claude è pronta per il supervisor (opsdry-supervisor).', done.stdout)
        self.assertNotIn('SECRET-753', done.stdout + done.stderr)
        self.assertEqual(self.launches(), [])
        for args, why in ((('--check', 'host'), '--check host vuole --cli'),
                          (('--check', '--startup-timeout', '5', 'supervisor'),
                           '--startup-timeout non vale con --check')):
            with self.subTest(args=args):
                done = self.start(*args, sudo_user=FAKE_OPERATOR)
                self.assertEqual(done.returncode, 1)
                self.assertIn(why, done.stderr)

    def test_the_supervisor_starts_with_the_cli_and_the_model_of_its_table(self):
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, user, path, args = self.cli_args(self.clone)
        self.assertEqual((name, user), ('claude', FAKE_SUPERVISOR))
        self.assertTrue(path.startswith(f'{self.home}/supervisor/.local/bin:'), path)
        self.assertEqual(args[:2], ['--model', 'claude-opus-5-5'])
        self.assertEqual(len(args), 3)
        self.assert_prompt(args[2], 'supervisor')
        calls = [c.rstrip() for c in self.mutating_calls()]
        self.assertIn(f'sudo -u {FAKE_SUPERVISOR} -H -- tmux has-session -t =devloop-supervisor',
                      calls)
        self.assertIn(f'tmux new-session -d -s devloop-supervisor -c {self.clone} env', calls)
        self.assertIn(f'sudo -u {FAKE_SUPERVISOR} -H tmux attach -t devloop-supervisor',
                      done.stdout)
        # The runbook is not printed: its name stands for the first message.
        self.assertIn('claude --model claude-opus-5-5 <istruzioni: '
                      'docs/devloop/roles/supervisor.md>', done.stdout)
        self.assertNotIn('## Prohibitions', done.stdout)

    def test_claude_code_has_the_installed_runbooks_among_its_working_directories(self):
        # #1001: the supervisor with Claude Code rereads its runbook in the installed copy of
        # the runbooks of the roles (#949) without stopping on the question of the reads outside
        # the working directories: that directory, and only it, is an additional working
        # directory of the session, before --model, so that the list does not take the first
        # message.
        runbooks = self.tmp / 'lib/devloop-supervisor/roles'
        runbooks.mkdir(parents=True)
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args(self.clone)
        self.assertEqual(name, 'claude')
        self.assertEqual(args[:4], ['--add-dir', str(runbooks), '--model', 'claude-opus-5-5'])
        self.assertEqual(len(args), 5)
        self.assert_prompt(args[4], 'supervisor')
        self.assertEqual(args.count('--add-dir'), 1)
        self.assertIn(f'claude --add-dir {runbooks} --model claude-opus-5-5 <istruzioni: '
                      'docs/devloop/roles/supervisor.md>', done.stdout)
        self.assertNotIn('ATTENZIONE', done.stdout)
        # Codex does not get it: in its sandbox the option makes the directory writable.
        self.overlay.write_text(
            '[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
            'provider = "openai"\nmodel = "gpt-6.1-sol"\n')
        Path(f'{self.calls}.sessions').unlink()
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args(self.clone)
        self.assertEqual(name, 'codex')
        self.assertNotIn('--add-dir', args)
        self.assertNotIn(str(runbooks), args[:-1])
        # The agent of the host works in the checkout, which has the runbooks: nothing more.
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args(self.checkout)
        self.assertEqual((name, args[:2], len(args)), ('claude', ['--model', 'm'], 3))

    def test_claude_code_without_the_installed_runbooks_starts_and_says_so(self):
        # #1001: a setup of the role older than #949 has no installed copy: the session starts
        # as before, without --add-dir, and the script says what to do.
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        _, _, _, args = self.cli_args(self.clone)
        self.assertEqual(args[:2], ['--model', 'claude-opus-5-5'])
        self.assertNotIn('--add-dir', args)
        self.assertIn('ATTENZIONE: manca la copia installata dei runbook dei ruoli '
                      f'{self.tmp}/lib/devloop-supervisor/roles', done.stdout)
        self.assertIn('rieseguire setup-supervisor.sh', done.stdout)

    def test_the_retired_coordinator_does_not_start(self):
        # #966 (ADR 0013, step 5): no session of the coordinator, even with its tables.
        self.refused('coordinator', says='il coordinatore è ritirato (ADR 0013, passo 5)')
        self.assertFalse((self.home / 'coordinator' / 'cli-args').exists())

    def test_claude_code_does_not_stop_the_wake_up_of_the_roles_for_memory(self):
        # #746: supervisor and coordinator with Claude Code get
        # CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1 in the environment of the session, so
        # that Claude Code does not stop their wake-up when the memory of the host runs low; the
        # other CLIs, and the agent of the host, which has no wake-up, do not.
        reap = 'CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1'
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.clone)[0], 'claude')
        self.assertEqual((self.clone / 'cli-reap').read_text(), '1')
        self.assertIn(f' {reap} sh -c ', done.stdout)
        # The session the processes came from (#753), which devloop role reads in them.
        self.assertIn(' DEVLOOP_ROLE_SESSION=devloop-supervisor ', done.stdout)
        # The supervisor with Antigravity.
        self.overlay.write_text(
            '[roles.supervisor]\nname = "agy-supervisor"\nkind = "agy"\n'
            'provider = "google"\nmodel = "gemini-4-argon-high"\n')
        # The sessions of before are closed.
        Path(f'{self.calls}.sessions').unlink()
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.clone)[0], 'agy')
        self.assertEqual((self.clone / 'cli-reap').read_text(), 'unset')
        # The agent of the host, with Claude Code too.
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.cli_args(self.checkout)[0], 'claude')
        self.assertEqual((self.checkout / 'cli-reap').read_text(), 'unset')
        self.assertNotIn(reap, done.stdout)
        # Each session read and removed its first message, wherever it is among the arguments.
        modes = Path(f'{self.calls}.first-message').read_text().splitlines()
        self.assertEqual(len(modes), 3)
        for line in modes:
            self.assertTrue(line.startswith('600 '), line)

    def test_the_session_gets_the_channel_and_starts_from_its_startup(self):
        # #543: before the runbook, the values of this installation for the mailbox and the
        # wake-up, and the start from "At startup": a new session follows them without
        # instructions from the operator. #992: the supervisor's own mailbox and the operator's
        # folder (#663), never the coordinator's.
        box = self.tmp / 'coordination'
        supervisor_copy = self.tmp / 'lib/devloop-supervisor'
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt = self.cli_args(self.clone)[3][-1]
        self.assert_prompt(prompt, 'supervisor')
        channel = prompt.split('\n\n')[1]
        for value in (f'the state_dir of devloop is {self.state}',
                      f'the mailbox of the roles is {box} (group {GROUP})',
                      f'your messages are in {box}/to-supervisor/',
                      f'yours to the operator go in {box}/to-operator/',
                      # #707: the script of the mailboxes of its root copy.
                      'the script of the mailboxes (send, list, show, done) is bash '
                      f'{supervisor_copy}/host/mailbox.sh;',
                      # #602: its wake-up.
                      f'your wake-up is bash {supervisor_copy}/host/role-wait.sh --role '
                      'supervisor.',
                      'Start now with the section "At startup".'):
            self.assertIn(value, channel)
        self.assertNotRegex(channel, r'@[A-Z_]+@|\$')
        self.assertNotIn('coordinator', channel)
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('Values of this installation', self.cli_args(self.checkout)[3][-1])

    def test_the_supervisor_gets_the_key_dir_and_the_clone_of_its_tokens(self):
        # #565, #643: the supervisor's session gets the key_dir of its app and the clone from
        # which it runs scripts/supervisor-token.py, so that its runbook holds no path of a host.
        supervisor_keys = self.tmp / 'keys-supervisor'
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state),
                                       SUPERVISOR_KEY_DIR=str(supervisor_keys))
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        channel = self.cli_args(self.clone)[3][-1].split('\n\n')[1]
        self.assertIn(f'For the section "GitHub": the key_dir of your app (DEVLOOP_APP_KEY_DIR) '
                      f'is {supervisor_keys}; you work in your clone {self.clone}, and you run '
                      f'scripts/supervisor-token.py from the clone {self.clone} (cd there for '
                      'each command).', channel)
        self.assertNotIn('coordinator-token.py', channel)

    def test_the_sessions_of_the_project_devloop_get_the_paths_of_563(self):
        # #563: PROJECT=devloop with the users of before and the supervisor's clone written. The
        # sessions start in the clone .../devloop, with the state_dir .devloop of devloop's clone,
        # the mailbox and the wake-up of the project, the defaults of PROJECT: the script only
        # names them. The sudoers stay those of the test, so that the check of the other
        # installations reads none of the host's (#566).
        devloop = self.home / 'devloop'
        state = devloop / 'devloop' / '.devloop'
        state.mkdir(parents=True)
        (state / 'config.local.toml').write_text(self.OVERLAY)
        self.params_file = self.params(
            PROJECT='devloop', REPO='brushtyler/devloop', DEVLOOP_USER='devloop',
            AGENT_USER='devloop-agent', SUPERVISOR_USER=FAKE_SUPERVISOR,
            COORDINATOR_USER=FAKE_COORDINATOR, DEVLOOP_HOME=str(devloop),
            SUPERVISOR_CLONE=str(self.clone), COORDINATOR_OPS_DIR='', COORDINATION_DIR='',
            SUPERVISOR_OPS_DIR='')
        self.assertEqual(self.clone, self.home / 'supervisor' / 'devloop')
        box = '/var/lib/devloop-coordination-devloop'
        for role, directory in (('supervisor', self.clone),):
            with self.subTest(role=role):
                # #745: the heartbeat is in the mailbox of the defaults, which the fake CLI does
                # not write: the wait ends after a second, whatever the host has there.
                done = self.start('--startup-timeout', '1', role)
                self.assertIn(done.returncode, (0, 1), done.stdout + done.stderr)
                self.assertNotIn('tmux non ha avviato', done.stderr)
                # #629: with PROJECT=devloop too, the session has the name of the project.
                self.assertIn(f'tmux new-session -d -s devloop-{role}-devloop -c {directory} env',
                              [c.rstrip() for c in self.mutating_calls()])
                channel = self.cli_args(directory)[3][-1].split('\n\n')[1]
                for value in (f'the state_dir of devloop is {state};',
                              f'the mailbox of the roles is {box} ',
                              'your wake-up is bash /usr/local/lib/'
                              'devloop-supervisor-devloop/host/role-wait.sh --role supervisor'):
                    self.assertIn(value, channel)
                self.assertNotIn('ssdlc', channel)
                self.assertNotIn('coordinator', channel)

    def test_the_overlay_sets_the_table_over_the_installation(self):
        # The installation's table, with the overlay's model over it.
        config = self.checkout / 'devloop/config.toml'
        config.write_text(config.read_text().replace(
            '\n[roles]\n', '\n[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
            'provider = "anthropic"\nmodel = "claude-opus-5-5"\n\n[roles]\n', 1))
        self.overlay.write_text('[roles.supervisor]\nmodel = "claude-sonnet-5-5"\n')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args(self.clone)
        self.assertEqual((name, args[:2]), ('claude', ['--model', 'claude-sonnet-5-5']))

    def test_the_agent_of_the_host_runs_the_cli_and_the_model_of_the_operator(self):
        done = self.start('host', '--cli', 'agy', '--model', 'gemini-4-argon-high',
                          sudo_user=FAKE_OPERATOR)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # In the checkout the script comes from, as the operator's user, from its home.
        name, user, path, args = self.cli_args(self.checkout)
        self.assertEqual((name, user), ('agy', FAKE_OPERATOR))
        self.assertTrue(path.startswith(f'{self.operator}/.local/bin:'), path)
        self.assertEqual(args[:3], ['--model', 'gemini-4-argon-high', '-i'])
        self.assert_prompt(args[3], 'host')
        self.assertEqual(len(self.launches()), 1)
        self.assertIn(f'-c {self.checkout} env', self.launches()[0])

    def test_a_runbook_of_any_length_reaches_the_cli_through_a_file(self):
        # #621: tmux refuses a command over about 16 KB. The first message, with a runbook of
        # 64 KB, goes in a file of the role's home (600), which the session reads and removes:
        # the CLI gets the same text, as its last argument, and the command of tmux stays short.
        # The padding keeps every runbook over 64 KB and under the limit of the kernel (below):
        # it stops just past 64 KB, so a runbook that grows does not push the test over it, and it
        # always adds some lines with the characters a shell would read.
        for role in ROLE_RUNBOOKS:
            runbook = self.checkout / 'docs/devloop/roles' / f'{role}.md'
            text = ROLE_RUNBOOKS[role].read_text()
            i = 0
            while i < 100 or len(text.encode()) <= 65 * 1024:
                text += f'\nRiga {i} del runbook, con "virgolette", $HOME, `backtick` e \\ barre.'
                i += 1
            runbook.write_text(text + '\n')
            self.assertGreater(len(runbook.read_bytes()), 64 * 1024)
        for role, cli, home, directory, extra in (
                ('supervisor', 'claude', self.home / 'supervisor', self.clone, ()),
                ('host', 'agy', self.operator, self.checkout, ('--cli', 'agy', '--model', 'm'))):
            with self.subTest(role=role):
                for record in (self.calls, Path(f'{self.calls}.tmux-size')):
                    record.unlink(missing_ok=True)
                done = self.start(role, *extra, sudo_user=FAKE_OPERATOR if extra else None)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                name, _, _, args = self.cli_args(directory)
                self.assertEqual(name, cli)
                prompt = args[-1]
                self.assertEqual(args[:-1], ['--model', args[1]] + (
                    ['-i'] if cli == 'agy' else ['--sandbox', 'workspace-write',
                                                 '--ask-for-approval', 'on-request']
                    if cli == 'codex' else []))
                runbook = (self.checkout / 'docs/devloop/roles' / f'{role}.md').read_text()
                self.assertTrue(prompt.endswith('\n\n' + runbook.rstrip('\n')))
                self.assertTrue(prompt.startswith(f'You hold the role "{role}" of devloop'))
                sizes = Path(f'{self.calls}.tmux-size').read_text().split()
                self.assertEqual(len(sizes), 1)
                self.assertLess(int(sizes[0]), 2048)
                mode, path = Path(f'{self.calls}.first-message').read_text().split()[-2:]
                self.assertEqual(mode, '600')
                self.assertTrue(path.startswith(f'{home}/.devloop-start-role-{role}.'), path)
                self.assertFalse(Path(path).exists())
                self.assertEqual(list(home.glob('.devloop-start-role-*')), [])

    def test_the_first_message_up_to_the_limit_of_the_kernel(self):
        # #621: the CLIs get the first message of an interactive session only as an argument, and
        # the kernel refuses an argument over MAX_ARG_STRLEN (32 pages). Just under it, the
        # session starts with the whole text; over it (a runbook of 256 KiB), the script stops
        # before writing the file and starting tmux, instead of a session that closes at once.
        limit = 32 * os.sysconf('SC_PAGE_SIZE')
        runbook = self.checkout / 'docs/devloop/roles/supervisor.md'
        line = 'Riga del runbook, abbastanza lunga da riempirlo in fretta.\n'
        runbook.write_text(line * ((limit - 4096) // len(line)))
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt = self.cli_args(self.clone)[3][-1]
        self.assertGreater(len(prompt.encode()), limit - 8192)
        self.assertTrue(prompt.endswith('\n\n' + runbook.read_text().rstrip('\n')))
        self.assertLess(int(Path(f'{self.calls}.tmux-size').read_text().split()[-1]), 2048)
        (self.clone / 'cli-args').unlink()
        self.calls.unlink()
        runbook.write_text(line * (256 * 1024 // len(line) + 1))
        self.assertGreaterEqual(len(runbook.read_bytes()), 256 * 1024)
        self.refused('supervisor', says='supera il limite del kernel per un argomento '
                     f'({limit - 1} byte): la CLI non partirebbe. Accorciare il runbook')
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])

    def test_the_first_message_is_the_one_of_before(self):
        # #621: the text the CLI gets is the one the script built before, when it was the last
        # argument of tmux: the header, the values of the installation and the runbook, with no
        # trailing newline. #629: the header says that the role serves only this project.
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        prompt = self.cli_args(self.clone)[3][-1]
        header, channel = prompt.split('\n\n')[:2]
        self.assertEqual(header, 'You hold the role "supervisor" of devloop for '
                         f'brushtyler/devloop.{self.SCOPE} Your instructions are the runbook below '
                         f'(docs/devloop/roles/supervisor.md of the checkout {self.checkout}, '
                         'started by ops/host/start-role.sh): follow it for the whole session.')
        self.assertEqual(prompt, f'{header}\n\n{channel}\n\n'
                         + ROLE_RUNBOOKS['supervisor'].read_text().rstrip('\n'))

    def test_the_command_of_tmux_over_its_limit_is_refused_by_the_fake(self):
        # The fake tmux holds the limit of the real one: the first message of before, as the
        # last argument of new-session, would not start (#621).
        env = dict(os.environ, OPS_TEST_CALLS=str(self.calls))
        done = subprocess.run([str(self.bin / 'tmux'), 'new-session', '-d', '-s', 'x', '-c',
                               str(self.tmp), 'true', 'x' * TMUX_COMMAND_LIMIT],
                              capture_output=True, text=True, env=env, timeout=60)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('command too long', done.stderr)

    def test_a_session_that_tmux_does_not_start_leaves_no_file(self):
        self.shim('tmux', '''[ "$1" = new-session ] || exit 1
exit 1''')
        self.refused('supervisor', says='tmux non ha avviato la sessione devloop-supervisor')
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])

    def test_dry_run_starts_nothing(self):
        done = self.start('--dry-run', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('[dry-run]', done.stdout)
        self.assertIn('claude --model claude-opus-5-5 <istruzioni: '
                      'docs/devloop/roles/supervisor.md>', done.stdout)
        self.assertIn(f'sh {self.home}/supervisor/.devloop-start-role-supervisor.XXXXXX claude',
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])
        self.assertFalse((self.clone / 'cli-args').exists())
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])
        # #745: and it says the wait it would make.
        self.assertIn('  [dry-run] poi il primo battito del ruolo ($COORDINATION_DIR/heartbeat/'
                      'supervisor), al più 300s (--startup-timeout)', done.stdout)

    # #745: what the script prints on a session started, the paths it prints today included.
    STARTED = 'Sessione avviata: il {role} ha scritto il primo battito. Per entrarci: '

    def test_the_role_that_beats_is_started(self):
        # #745: the script waits for the first heartbeat of the role after the start, or its
        # state of rest, which role-wait.sh writes, and only then says that the session started.
        for role, user, cli in (('supervisor', FAKE_SUPERVISOR, 'beat'),
                                ('supervisor', FAKE_SUPERVISOR, 'rest')):
            with self.subTest(role=role, cli=cli):
                Path(f'{self.calls}.sessions').unlink(missing_ok=True)
                for name in ('heartbeat', 'rest'):
                    (self.box / name / role).unlink(missing_ok=True)
                done = self.start('--startup-timeout', '5', role, cli=cli)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  attendo il primo battito del {role} ($COORDINATION_DIR/'
                              f'heartbeat/{role}), al più 5s (--startup-timeout)\n', done.stdout)
                self.assertIn(self.STARTED.format(role=role) + f'sudo -u {user} -H tmux attach '
                              f'-t devloop-{role}\n', done.stdout)
                self.assertEqual(done.stderr, '')

    def test_the_role_that_does_not_start_is_an_error_with_the_pane(self):
        # #745: the CLI stops on the question of the trust of the folder of Claude Code and the
        # role never beats. After the limit the script does not say that the session started: it
        # exits with an error, the last lines of the pane, the question named with its default,
        # and the command to enter the session, which stays open.
        before = time.monotonic()
        done = self.start('--startup-timeout', '2', 'supervisor', cli='trust')
        # The limit counts from the second of the start (date +%s): more than 1s goes by.
        self.assertGreaterEqual(time.monotonic() - before, 1.0)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('start-role.sh: il supervisor non ha scritto il primo battito '
                      '($COORDINATION_DIR/heartbeat/supervisor) entro 2s dall\'avvio: la sessione '
                      'devloop-supervisor è aperta, ma il ruolo non è partito.\n'
                      'Le ultime righe del pannello:\n'
                      '    |  Accessing workspace:\n    | \n'
                      '    |  Quick safety check: Is this a project you created or one you trust?\n'
                      '    | \n    |  > 1. No, exit\n    |    2. Yes, I trust this folder\n'
                      'La CLI è ferma sulla domanda di fiducia della cartella di lavoro', done.stderr)
        self.assertIn("l'opzione preselezionata è «No, exit»: un Invio senza scegliere l'altra "
                      'chiude la sessione.', done.stderr)
        self.assertIn(f'Per entrarci: sudo -u {FAKE_SUPERVISOR} -H tmux attach -t '
                      'devloop-supervisor (Ctrl-b d per uscire lasciandola aperta).', done.stderr)
        self.assertIn('tmux capture-pane -p -t =devloop-supervisor:',
                      [c.rstrip() for c in self.mutating_calls()])
        # The session was not closed.
        self.assertNotIn('kill-session', ' '.join(self.mutating_calls()))
        # The error names no path of the host beyond those the script prints when the session
        # starts: not the mailbox, nor the state_dir.
        Path(f'{self.calls}.sessions').unlink()
        started = self.start('supervisor')
        self.assertEqual(started.returncode, 0, started.stdout + started.stderr)
        def paths(text):
            # The file of the first message has a new name at each start (mktemp).
            text = re.sub(r'(\.devloop-start-role-supervisor)\.\w+', r'\1', text)
            return set(re.findall(r'/[^\s:()]+', text))
        self.assertLessEqual(paths(done.stdout + done.stderr), paths(started.stdout))
        for path in (self.box, self.state):
            self.assertNotIn(str(path), done.stdout + done.stderr)

    def test_the_lines_of_the_pane_add_no_path_of_the_host(self):
        # #745, #583: a diagnostic of the CLI in the pane names paths of the host. The error
        # shows the values of the installation as the names of their parameters and hides any
        # other absolute path: it adds none to those the script prints today.
        Path(f'{self.calls}.pane').write_text(
            f'Error reading {self.box}/settings.json: permission denied\n'
            f'See {self.home}/supervisor/.claude/logs and /var/lib/elsewhere/data.db, '
            f'or ({self.tmp}/other/file).\n'
            'Unable to open file:///var/lib/other-role/config.json, FILE://host/var/lib/x/y here.\n'
            'Config:/var/lib/other-role/config.json\n'
            f'Open file://{self.box}/settings.json\n'
            'Type /help for help; https://example.com/docs stays.\n')
        done = self.start('--startup-timeout', '1', 'supervisor', cli='silent')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('Le ultime righe del pannello:\n'
                      '    | Error reading $COORDINATION_DIR/settings.json: permission denied\n'
                      '    | See $SUPERVISOR_HOME/.claude/logs and <percorso dell\'host>, or '
                      '(<percorso dell\'host>).\n'
                      '    | Unable to open file://<percorso dell\'host>, '
                      'FILE://host<percorso dell\'host> here.\n'
                      '    | Config:<percorso dell\'host>\n'
                      '    | Open file://$COORDINATION_DIR/settings.json\n'
                      '    | Type /help for help; https://example.com/docs stays.\n'
                      '    | Waiting for something else.\n', done.stderr)
        for path in (self.box, self.home, self.tmp, '/var/lib/', 'other-role'):
            self.assertNotIn(str(path), done.stderr)

    def test_a_heartbeat_or_a_rest_of_before_in_the_same_second_is_not_the_start(self):
        # #745: the time of a heartbeat or of a rest has the precision of the second. One left by
        # the session before, in the second of the start, is not the start of the new one: the
        # CLI stopped on the question of the trust writes neither, and the script says so. The
        # first `date +%s` of the script, the start, is the second of the old file.
        now_file = Path(f'{self.calls}.now')
        self.shim('date', f'now="$OPS_TEST_CALLS.now"\n'
                          'if [ "$1" = +%s ] && [ -f "$now" ]; then cat "$now"; rm -f "$now"; '
                          'exit 0; fi\n'
                          f'exec {shlex.quote(shutil.which("date"))} "$@"')
        for name, text in (('heartbeat', '{} 3600\n'), ('rest', '{} riposo\n')):
            for cli in ('trust', 'beat'):
                with self.subTest(name=name, cli=cli):
                    for path in (Path(f'{self.calls}.sessions'), Path(f'{self.calls}.pane'),
                                 self.box / 'heartbeat/supervisor',
                                 self.box / 'heartbeat/supervisor.session',
                                 self.box / 'rest/supervisor'):
                        path.unlink(missing_ok=True)
                    now = int(time.time())
                    (self.box / name / 'supervisor').write_text(text.format(now))
                    now_file.write_text(f'{now}\n')
                    done = self.start('--startup-timeout', '2', 'supervisor', cli=cli)
                    self.assertFalse(now_file.exists())
                    if cli == 'trust':
                        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
                        self.assertIn('Quick safety check', done.stderr)
                    else:
                        # The heartbeat the new session writes, in the same second too.
                        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                        self.assertIn(self.STARTED.format(role='supervisor'), done.stdout)

    def test_a_role_stopped_elsewhere_and_an_old_heartbeat(self):
        # #745: a heartbeat written before the start is not the role's start; a pane without the
        # question of the trust says to enter the session and see.
        (self.box / 'heartbeat/supervisor').write_text(f'{int(time.time()) - 5} 3600\n')
        done = self.start('--startup-timeout', '1', 'supervisor', cli='silent')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('Le ultime righe del pannello:\n    | Waiting for something else.\n'
                      'Entrare nella sessione per vedere dove la CLI si è fermata', done.stderr)
        self.assertNotIn('fiducia', done.stderr)
        self.assertIn(f'sudo -u {FAKE_SUPERVISOR} -H tmux attach -t devloop-supervisor',
                      done.stderr)

    def test_a_session_that_closes_before_the_heartbeat_is_an_error(self):
        # #745: the CLI exits (for example with "No, exit"): the session is gone, the script stops
        # at once and says so.
        done = self.start('--startup-timeout', '60', 'supervisor', cli='silent', close=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('la sessione devloop-supervisor si è chiusa prima del primo battito del '
                      'supervisor: la CLI è uscita', done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout)

    def test_the_agent_of_the_host_is_not_waited_for(self):
        # #745: the agent of the host writes no heartbeat: the script says only that the tmux
        # session started, and that the start of the agent is not checked.
        done = self.start('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_OPERATOR,
                          cli='silent')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Sessione tmux avviata; l'avvio dell'agent dell'host non si verifica (non "
                      f'scrive battiti). Per entrarci: sudo -u {FAKE_OPERATOR} -H tmux attach -t '
                      'devloop-host\n', done.stdout)
        self.assertNotIn('attendo', done.stdout)
        self.calls.unlink()
        (self.checkout / 'cli-args').unlink()
        self.refused('host', '--cli', 'claude', '--model', 'm', '--startup-timeout', '5',
                     sudo_user=FAKE_OPERATOR, says='--startup-timeout vale solo per supervisor')

    def test_the_limit_of_the_start_is_a_positive_number_of_seconds(self):
        for value in ('0', '-1', 'abc', '1.5', ''):
            with self.subTest(value=value):
                self.calls.unlink(missing_ok=True)
                self.refused('--startup-timeout', value, 'supervisor',
                             says='--startup-timeout vuole un numero intero positivo di secondi')
        self.refused('supervisor', '--startup-timeout', says='--startup-timeout vuole un numero')

    def refused(self, *args, says, **kwargs):
        done = self.start(*args, **kwargs)
        self.assertNotEqual(done.returncode, 0, done.stdout)
        self.assertIn(says, done.stdout + done.stderr)
        self.assertEqual(self.launches(), [])
        for directory in (self.clone, self.home / 'coordinator', self.coordinator_clone,
                          self.checkout):
            self.assertFalse((directory / 'cli-args').exists(), directory)

    def test_without_the_table_nothing_starts(self):
        self.overlay.write_text('')
        self.refused('supervisor', says='manca la tabella [roles.supervisor]')

    def test_the_first_message_of_the_supervisor_does_not_name_the_coordinator(self):
        # #992 (ADR 0013, step 5): with or without [roles.coordinator] in the overlay, the
        # values before the runbook name neither the coordinator, nor its mailbox, nor its
        # wake-up: the coordinator is retired, and the runbook always applies its section
        # Without the coordinator.
        for overlay in (self.OVERLAY, self.OVERLAY.split('\n\n')[0] + '\n'):
            with self.subTest(coordinator='[roles.coordinator]' in overlay):
                Path(f'{self.calls}.sessions').unlink(missing_ok=True)
                self.overlay.write_text(overlay)
                done = self.start('supervisor')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                prompt = self.cli_args(self.clone)[3][-1]
                self.assert_prompt(prompt, 'supervisor')
                header, channel = prompt.split('\n\n')[:2]
                self.assertTrue(channel.startswith('Values of this installation'), channel)
                for text in (header, channel):
                    self.assertNotIn('coordinator', text)
                self.assertNotIn('turned off', prompt)
        runbook = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('the coordinator is retired (ADR 0013, step 5), so every project has only '
                      'you, and the section Without the coordinator always changes these three '
                      'points', runbook)
        self.assertIn('so this section always holds, without the first message of your session '
                      'saying so', runbook)

    def test_a_supervisor_that_is_an_agent_key_is_refused(self):
        self.overlay.write_text('[roles]\nsupervisor = "claude"\n')
        self.refused('supervisor', says='roles.supervisor non è una tabella')

    def test_the_table_decides_cli_and_model(self):
        self.refused('supervisor', '--cli', 'codex', says='--cli e --model valgono solo per host')
        self.overlay.write_text(self.OVERLAY.replace('kind = "claude"', 'kind = "bash"'))
        self.refused('supervisor', says="CLI sconosciuta: 'bash'")
        self.overlay.write_text(self.OVERLAY.replace('"claude-opus-5-5"', '"x; rm -rf /"'))
        self.refused('supervisor', says='modello non valido')

    def test_the_agent_of_the_host_needs_cli_model_and_the_operators_user(self):
        self.refused('host', '--model', 'm', sudo_user=FAKE_OPERATOR,
                     says="per host CLI e modello li sceglie l'operatore")
        self.refused('host', '--cli', 'claude', '--model', 'm', sudo_user='root',
                     says='non come root')
        self.refused('host', '--cli', 'claude', '--model', 'm', sudo_user=FAKE_SUPERVISOR,
                     says='SUPERVISOR_USER')

    def test_an_existing_session_is_not_started_again(self):
        self.refused('supervisor', session='devloop-supervisor',
                     says=f'la sessione devloop-supervisor di {FAKE_SUPERVISOR} esiste già: '
                     f'sudo -u {FAKE_SUPERVISOR} -H tmux attach -t devloop-supervisor')
        # Another name is another session: without PROJECT, the name of before.
        done = self.start('supervisor', session='devloop-supervisor-widget')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'tmux new-session -d -s devloop-supervisor -c {self.clone} env',
                      [c.rstrip() for c in self.mutating_calls()])

    def project(self, project, user, home):
        """The parameters of the project ``project`` of the host, with its supervisor ``user``
        in ``home`` (#629): its clone, its state_dir with the overlay, the fake CLIs."""
        clone = home / f'devloop-{project}'
        clone.mkdir(parents=True, exist_ok=True)
        for cli in ('claude', 'codex', 'agy'):
            path = home / '.local' / 'bin' / cli
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(FAKE_CLI)
            path.chmod(0o755)
        state = self.tmp / f'state-{project}'
        state.mkdir(exist_ok=True)
        (state / 'config.local.toml').write_text(self.OVERLAY)
        self.params_file = self.params(PROJECT=project, REPO=f'acme/{project}',
                                       SUPERVISOR_USER=user, SUPERVISOR_HOME=str(home),
                                       STATE_DIR=str(state))
        return clone

    def test_two_projects_start_the_sessions_of_the_same_role_on_one_host(self):
        # #629: the sessions of the same role of two projects of the host have distinct names,
        # devloop-<role>-<project>, each with the user of the role of its project and a first
        # message that names its repository and says that the role serves only that project.
        homes = {'widget': (FAKE_SUPERVISOR, self.home / 'supervisor-widget'),
                 'gadget': (FAKE_SUPERVISOR_2, self.home / 'supervisor-gadget')}
        for project, (user, home) in homes.items():
            with self.subTest(project=project):
                clone = self.project(project, user, home)
                # The session of the other project is there: it does not stop this one.
                other = 'gadget' if project == 'widget' else 'widget'
                done = self.start('supervisor', session=f'devloop-supervisor-{other}')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                calls = [c.rstrip() for c in self.mutating_calls()]
                self.assertIn(f'sudo -u {user} -H -- tmux has-session -t '
                              f'=devloop-supervisor-{project}', calls)
                self.assertIn(f'tmux new-session -d -s devloop-supervisor-{project} -c {clone} '
                              'env', calls)
                self.assertIn(f'sudo -u {user} -H tmux attach -t devloop-supervisor-{project}',
                              done.stdout)
                name, as_user, _, args = self.cli_args(clone)
                self.assertEqual((name, as_user), ('claude', user))
                self.assert_prompt(args[-1], 'supervisor', repo=f'acme/{project}')
        sessions = [c.split(' -s ')[1].split()[0] for c in self.launches()]
        self.assertEqual(sessions, ['devloop-supervisor-widget', 'devloop-supervisor-gadget'])

    def test_with_project_the_session_of_before_is_not_started_again(self):
        # #629: with PROJECT, a session of the role user with the name of before (devloop-<role>,
        # started before #629) is the same role: the script stops and says how to close it.
        self.project('widget', FAKE_SUPERVISOR, self.home / 'supervisor-widget')
        self.refused('supervisor', session='devloop-supervisor',
                     says=f'la sessione devloop-supervisor di {FAKE_SUPERVISOR}, con il nome di '
                     'prima di #629, esiste già: chiuderla prima (sudo -u '
                     f'{FAKE_SUPERVISOR} -H tmux kill-session -t =devloop-supervisor)')
        self.refused('supervisor', session='devloop-supervisor-widget',
                     says='la sessione devloop-supervisor-widget di '
                     f'{FAKE_SUPERVISOR} esiste già')
        # A dry run names the session it would start.
        done = self.start('--dry-run', 'supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('==> Sessione tmux devloop-supervisor-widget', done.stdout)


@unittest.skipIf(BASH is None, 'bash is not installed')
class CliReadinessTests(unittest.TestCase):
    """ops_cli_readiness of ops/lib.sh (#753): whether a CLI is ready for the user of a role, from
    the files of its home alone (installed, logged in, the trust in its working directory, an
    approval mode the operator admitted), without starting it nor using a turn of a model."""

    SECRET = 'sk-ant-oat01-SECRET-753'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-ready-'))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / 'home'
        self.workdir = self.home / 'devloop'
        self.workdir.mkdir(parents=True)
        self.box = self.tmp / 'coordination'
        self.box.mkdir()
        for cli in ('claude', 'codex', 'agy'):
            path = self.home / '.local/bin' / cli
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('#!/bin/sh\n')
            path.chmod(0o755)

    def ready(self, cli, who='role'):
        done = subprocess.run(
            [BASH, '-c', '. "$1"; shift; ops_cli_readiness "$@"', '_', str(OPS / 'lib.sh'), cli,
             who, 'opsdry-supervisor', str(self.home), str(self.workdir), str(self.box)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
            env=dict(os.environ, LC_ALL='C.UTF-8'))
        self.assertNotIn(self.SECRET, done.stdout + done.stderr)
        return done

    def write(self, name, text):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text if isinstance(text, str) else json.dumps(text))
        return path

    def claude_ready(self):
        self.write('.claude/.credentials.json',
                   {'claudeAiOauth': {'accessToken': self.SECRET, 'refreshToken': self.SECRET}})
        self.write('.claude.json',
                   {'projects': {str(self.workdir): {'hasTrustDialogAccepted': True}}})
        return self.write('.claude/settings.json', {'permissions': {'defaultMode': 'auto'}})

    CODEX = textwrap.dedent('''\
        approval_policy = "on-request"
        approvals_reviewer = "auto_review"
        sandbox_mode = "workspace-write"

        [sandbox_workspace_write]
        writable_roots = ["@BOX@"]

        [projects."@WORKDIR@"]
        trust_level = "trusted"
        ''')

    def codex_ready(self, top='', tables=''):
        self.write('.codex/auth.json', {'tokens': {'access_token': self.SECRET}})
        return self.write('.codex/config.toml', top + self.CODEX.replace(
            '@BOX@', str(self.box)).replace('@WORKDIR@', str(self.workdir)) + tables)

    def test_claude_says_each_missing_step_then_is_ready(self):
        done = self.ready('claude')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('  ok: claude installata (~/.local/bin/claude)\n', done.stdout)
        self.assertIn('  da fare: il login, interattivo: sudo -iu opsdry-supervisor, poi claude e '
                      '/login (~/.claude/.credentials.json manca)', done.stdout)
        self.assertIn(f'  da fare: la fiducia nella directory di lavoro: sudo -iu '
                      f'opsdry-supervisor, poi cd {self.workdir} e claude, e confermare la domanda '
                      'di fiducia della cartella (#745)', done.stdout)
        self.assertIn('  da fare: il modo di approvazione: la modalità auto', done.stdout)
        self.claude_ready()
        done = self.ready('claude')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(done.stdout.count('  ok: '), 4, done.stdout)
        self.assertNotIn('da fare', done.stdout)

    def test_claude_modes_outside_the_admitted_ones_are_refused(self):
        self.claude_ready()
        local = self.workdir / '.claude/settings.local.json'
        local.parent.mkdir()
        local.write_text(json.dumps({'permissions': {'defaultMode': 'bypassPermissions'}}))
        done = self.ready('claude')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('defaultMode = "bypassPermissions"', done.stdout)
        local.write_text(json.dumps({'permissions': {'additionalDirectories': ['/etc']}}))
        done = self.ready('claude')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("concede additionalDirectories fuori dal perimetro del ruolo: '/etc'",
                      done.stdout)
        # The mailbox between the roles is inside the perimeter.
        local.write_text(json.dumps({'permissions': {'additionalDirectories': [str(self.box)]}}))
        self.assertEqual(self.ready('claude').returncode, 0)

    def test_codex_wants_auto_review_with_the_sandbox(self):
        self.codex_ready()
        done = self.ready('codex')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('  ok: modo di approvazione: Auto-review con la sandbox attiva\n',
                      done.stdout)
        for top, tables, why in (
                ('profile = "free"\n', '[profiles.free]\nsandbox_mode = "danger-full-access"\n',
                 'sandbox_mode è "danger-full-access", non "workspace-write"'),
                ('dangerously_bypass_approvals_and_sandbox = true\n', '',
                 'dangerously_bypass_approvals_and_sandbox è attivo'),
                ('profile = "ask"\n', '[profiles.ask]\napprovals_reviewer = "user"\n',
                 'approvals_reviewer è "user", non "auto_review" (Auto-review)')):
            with self.subTest(top=top):
                self.codex_ready(top, tables)
                done = self.ready('codex')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(why, done.stdout)
        # Writes outside the perimeter, and a directory not trusted.
        config = self.codex_ready()
        config.write_text(config.read_text().replace(str(self.box), '/etc')
                          .replace('"trusted"', '"untrusted"'))
        done = self.ready('codex')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn("writable_roots concede la scrittura fuori dal perimetro del ruolo: '/etc'",
                      done.stdout)
        self.assertIn(f'[projects."{self.workdir}"] trust_level = "trusted"', done.stdout)
        # The .codex/config.toml of the project overrides the home's (finding R1-1 of PR #772):
        # the check reads the configuration Codex loads in the working directory.
        self.codex_ready()
        project = self.workdir / '.codex/config.toml'
        project.parent.mkdir()
        for text, why in (
                ('sandbox_mode = "danger-full-access"\napproval_policy = "never"\n',
                 'sandbox_mode è "danger-full-access", non "workspace-write" '
                 '(~/devloop/.codex/config.toml)'),
                ('approval_policy = "never"\n',
                 'approval_policy è "never", non "on-request" (~/devloop/.codex/config.toml)'),
                ('[sandbox_workspace_write]\nwritable_roots = ["/etc"]\n',
                 "writable_roots concede la scrittura fuori dal perimetro del ruolo: '/etc' "
                 '(~/devloop/.codex/config.toml)'),
                ('profile = "free"\n[profiles.free]\nsandbox_mode = "danger-full-access"\n',
                 'sandbox_mode è "danger-full-access", non "workspace-write" (il profilo free '
                 'di ~/devloop/.codex/config.toml)'),
                ('approval_policy = [', '~/devloop/.codex/config.toml non è un TOML valido')):
            with self.subTest(project=text):
                project.write_text(text)
                done = self.ready('codex')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(why, done.stdout)
                self.assertNotIn('ok: modo di approvazione', done.stdout)
        # From the root of the project (the directory with .git) down to the working directory.
        (self.workdir / '.git').mkdir()
        sub = self.workdir / 'sub'
        (sub / '.codex').mkdir(parents=True)
        (sub / '.codex/config.toml').write_text('approvals_reviewer = "user"\n')
        project.write_text('sandbox_mode = "workspace-write"\n')
        self.workdir, workdir = sub, self.workdir
        config = self.codex_ready()
        done = self.ready('codex')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('approvals_reviewer è "user", non "auto_review" (Auto-review) '
                      '(~/devloop/sub/.codex/config.toml)', done.stdout)
        self.assertIn('in ~/.codex/config.toml, e in ~/devloop/.codex/config.toml, '
                      '~/devloop/sub/.codex/config.toml del progetto, che prevale,', done.stdout)
        # A project file with the admitted values is no problem.
        (sub / '.codex/config.toml').write_text('approvals_reviewer = "auto_review"\n')
        done = self.ready('codex')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn('ok: modo di approvazione: Auto-review con la sandbox attiva (con '
                      '~/devloop/.codex/config.toml, ~/devloop/sub/.codex/config.toml del '
                      'progetto)', done.stdout)
        self.workdir = workdir
        config.unlink()
        # The root of the project follows project_root_markers of the home's file (finding R2-1
        # of PR #772): with a marker above the Git clone, the .codex/config.toml of that root is
        # loaded too, as Codex does.
        shutil.rmtree(self.workdir / '.codex')
        shutil.rmtree(sub)
        above = self.home / '.codex/config.toml'
        above_root = self.tmp / 'roles'
        self.workdir = above_root / 'devloop'
        (self.workdir / '.git').mkdir(parents=True)
        (above_root / '.role-root').write_text('')
        (above_root / '.codex').mkdir()
        (above_root / '.codex/config.toml').write_text(
            'sandbox_mode = "danger-full-access"\napproval_policy = "never"\n')
        for top, refused in (('', False),
                             ('project_root_markers = [".role-root"]\n', True),
                             ('project_root_markers = [".git", ".role-root"]\n', False),
                             ('project_root_markers = []\n', False)):
            with self.subTest(markers=top):
                self.codex_ready(top)
                done = self.ready('codex')
                if refused:
                    self.assertEqual(done.returncode, 1, done.stdout)
                    self.assertIn('sandbox_mode è "danger-full-access", non "workspace-write" '
                                  f'({above_root}/.codex/config.toml)', done.stdout)
                    self.assertIn('approval_policy è "never", non "on-request"', done.stdout)
                    self.assertNotIn('ok: modo di approvazione', done.stdout)
                else:
                    # The nearest marker wins; an empty list, the working directory alone.
                    self.assertEqual(done.returncode, 0, done.stdout)
        # A value that is not a list of names is refused, not guessed.
        for top in ('project_root_markers = ".role-root"\n', 'project_root_markers = [""]\n',
                    'project_root_markers = ["/srv"]\n'):
            with self.subTest(markers=top):
                self.codex_ready(top)
                done = self.ready('codex')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn('project_root_markers di ~/.codex/config.toml è', done.stdout)
                self.assertNotIn('ok: modo di approvazione', done.stdout)
        above.unlink()
        self.workdir = workdir
        # Without the login.
        self.codex_ready()
        (self.home / '.codex/auth.json').unlink()
        self.assertIn('il login, interattivo: sudo -iu opsdry-supervisor, poi codex login',
                      self.ready('codex').stdout)

    def test_agy_is_not_admitted_for_the_roles(self):
        done = self.ready('agy')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('agy non è ammessa per supervisore e coordinatore finché non è provata',
                      done.stdout)
        done = self.ready('agy', who='host')
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_a_cli_not_installed(self):
        if any(Path(d, 'codex').exists() for d in ('/usr/local/bin', '/usr/bin', '/bin')):
            self.skipTest('codex is installed on this host')
        (self.home / '.local/bin/codex').unlink()
        self.codex_ready()
        done = self.ready('codex')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('  da fare: installare codex per opsdry-supervisor', done.stdout)

    def trust(self, workdir=None, user=ME):
        """ensure_claude_folder_trust of ops/lib.sh (#925), as the setup scripts call it, for the
        user of the tests (no sudo)."""
        return subprocess.run(
            [BASH, '-c', 'set -euo pipefail; . "$1"; shift; DRY_RUN=0; '
             'ensure_claude_folder_trust "$@"; echo dopo', '_', str(OPS / 'lib.sh'), user,
             str(self.home), str(workdir or self.workdir)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
            env=dict(os.environ, LC_ALL='C.UTF-8'))

    def test_the_setup_trusts_the_working_directory_alone_once(self):
        # #925, point 5: the setup records the trust of Claude Code in the working directory of the
        # role, and ops_cli_readiness, which goes on checking it, finds it there.
        state = self.home / '.claude.json'
        done = self.trust()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'  + fiducia di Claude Code nella directory {self.workdir} registrata in '
                      f'{state}\n', done.stdout)
        self.assertTrue(done.stdout.endswith('dopo\n'), done.stdout)
        self.assertEqual(json.loads(state.read_text()),
                         {'projects': {str(self.workdir): {'hasTrustDialogAccepted': True}}})
        self.assertEqual(oct(state.stat().st_mode & 0o777), oct(0o600))
        self.assertIn(f'  ok: fiducia nella directory di lavoro {self.workdir}\n',
                      self.ready('claude').stdout)
        # A rerun finds it and writes nothing.
        before = state.stat().st_mtime_ns, state.stat().st_ino
        done = self.trust()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'  ok: {state}: fiducia di Claude Code nella directory {self.workdir}\n',
                      done.stdout)
        self.assertEqual((state.stat().st_mtime_ns, state.stat().st_ino), before)

    def test_the_trust_changes_nothing_else_of_the_state_of_claude(self):
        # Another directory of the user stays not trusted, the other keys of the file and of the
        # entry stay as they were, and the mode of the file too: no other folder, no other
        # permission.
        other = str(self.home / 'other')
        state = self.write('.claude.json', {
            'numStartups': 7, 'hasCompletedOnboarding': True,
            'projects': {other: {'hasTrustDialogAccepted': False, 'allowedTools': []},
                         str(self.workdir): {'allowedTools': [], 'lastCost': 0.5}}})
        state.chmod(0o640)
        done = self.trust()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads(state.read_text()), {
            'numStartups': 7, 'hasCompletedOnboarding': True,
            'projects': {other: {'hasTrustDialogAccepted': False, 'allowedTools': []},
                         str(self.workdir): {'allowedTools': [], 'lastCost': 0.5,
                                             'hasTrustDialogAccepted': True}}})
        self.assertEqual(oct(state.stat().st_mode & 0o777), oct(0o640))
        self.assertEqual([p.name for p in self.home.iterdir() if p.name.startswith('.claude.json')],
                         ['.claude.json'])

    def test_the_key_is_the_real_path_the_cli_sees(self):
        link = self.tmp / 'link'
        link.symlink_to(self.workdir)
        done = self.trust(workdir=link)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(json.loads((self.home / '.claude.json').read_text()),
                         {'projects': {str(self.workdir): {'hasTrustDialogAccepted': True}}})

    def test_a_state_not_safe_to_write_is_a_manual_step(self):
        state = self.home / '.claude.json'
        target = self.tmp / 'elsewhere.json'
        target.write_text('{}')
        for setup, why in (
                (lambda: state.write_text('{"projects": '), 'non è un JSON valido'),
                (lambda: state.write_text('[]'), 'non è un oggetto JSON'),
                (lambda: state.write_text('{"projects": []}'), 'projects non è un oggetto'),
                (lambda: state.write_text(json.dumps({'projects': {str(self.workdir): True}})),
                 f'projects["{self.workdir}"] non è un oggetto'),
                (lambda: state.symlink_to(target), 'non è un file regolare')):
            with self.subTest(why=why):
                if state.exists() or state.is_symlink():
                    state.unlink()
                setup()
                before = state.read_text()
                done = self.trust()
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(f'  da fare a mano: {state}', done.stdout)
                self.assertIn(why, done.stdout)
                self.assertIn(f'confermare la fiducia nella cartella come {ME}, con cd '
                              f'{self.workdir} e claude (#745)', done.stdout)
                self.assertTrue(done.stdout.endswith('dopo\n'), done.stdout)
                self.assertEqual(state.read_text(), before)
        self.assertEqual(target.read_text(), '{}')


if __name__ == '__main__':
    unittest.main()
