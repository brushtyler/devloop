"""ops/ (issue #402): guide, scripts and declarative files that recreate devloop's installation.

The scripts run here only with ``--dry-run`` and on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``apt-get``, ``useradd``, …), and the
tests check that none ran.

The module is being split by topic into ``tests/test_ops_<topic>.py`` (#977): the shared
constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``, and
``tests/test_ops_inventory.py`` checks that no test method is lost or added on the way.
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

import doc_contracts as docs
from helpers.ops import (BASH, FAKE_COORDINATOR, FAKE_SUPERVISOR, GROUP, ME, OPS, ROLE_RUNBOOKS,
                         ROOT, OpsTestCase)
import test_ops_migrate_guides

# The sections and the commands of ops/host/migrate.md, with the helpers of RootStepsGuideTests
# (tests/test_ops_migrate_guides.py): an instance, since a TestCase class in this module would
# run here too.
ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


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
    beat) printf '%s 3600\\n' "$(date +%s)" > "$OPS_TEST_BOX/heartbeat/$role" ;;
    rest) printf '%s riposo\\n' "$(date +%s)" > "$OPS_TEST_BOX/rest/$role" ;;
    trust) printf '%s\\n' ' Accessing workspace:' '' \\
        ' Quick safety check: Is this a project you created or one you trust?' '' \\
        ' > 1. No, exit' '   2. Yes, I trust this folder' '' '' '' ;;
    silent) printf '%s\\n' 'Waiting for something else.' ;;
esac
'''


@unittest.skipIf(BASH is None, 'bash is not installed')
class StartRoleTests(OpsTestCase):
    """ops/host/start-role.sh (#531): the session of a role in tmux, as the role's user, with the
    CLI and the model of its table of ``[roles]`` (for host, the operator's choice) and its
    runbook as the first message. It runs from a copy of the checkout, so that the session of the
    agent of the host, which starts in the checkout, writes there. The host is simulated:
    ``sudo`` and ``tmux`` run the command they get, and each CLI is a fake in the role user's
    ``~/.local/bin`` that records what it received."""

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

    def start(self, *args, sudo_user=None, session='', cli='beat', close=False):
        """start-role.sh with ``args``; ``session``, the names of the sessions tmux has; ``cli``,
        what the role does at its start (FAKE_CLI); ``close``, the session closes at once."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8', OPS_TEST_CLI=cli,
                   OPS_TEST_BOX=str(self.box))
        for name in ('SUDO_USER', 'OPS_TEST_SESSION', 'OPS_TEST_AS', 'OPS_TEST_CLOSE',
                     'CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP'):
            env.pop(name, None)
        if sudo_user is not None:
            env['SUDO_USER'] = sudo_user
        if session:
            env['OPS_TEST_SESSION'] = session
        if close:
            env['OPS_TEST_CLOSE'] = '1'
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
        # The padding keeps every runbook over 64 KB and under the limit of the kernel (below).
        for role in ROLE_RUNBOOKS:
            runbook = self.checkout / 'docs/devloop/roles' / f'{role}.md'
            runbook.write_text(ROLE_RUNBOOKS[role].read_text()
                               + ''.join(f'\nRiga {i} del runbook, con "virgolette", $HOME, '
                                         f'`backtick` e \\ barre.' for i in range(900)) + '\n')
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
                                 self.box / 'heartbeat/supervisor', self.box / 'rest/supervisor'):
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


class RoleInstructionsTests(unittest.TestCase):
    """The persistent instructions of the roles (#949): the setup of the role writes, as the user
    of the role, the block of the role and of the project in the file of instructions that each
    admitted CLI loads at every turn (CLAUDE.local.md of the clone for Claude Code,
    ~/.codex/AGENTS.md for Codex) and, for Claude Code, the SessionStart hook with matcher compact
    that puts the instructions and the runbook back in the context, keeping everything else."""

    REPO = 'owner/widget'

    def setUp(self):
        # The real path: the hook compares CLAUDE_PROJECT_DIR with the real path of the clone.
        self.tmp = Path(tempfile.mkdtemp(prefix='ops-instructions-')).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.home = self.tmp / 'home'
        self.clone = self.home / 'widget'
        (self.clone / '.git/info').mkdir(parents=True)
        (self.clone / '.git/info/exclude').write_text('# git ls-files --others --exclude-from\n')
        (self.clone / 'AGENTS.md').write_text('# versioned AGENTS.md\n')
        (self.clone / 'CLAUDE.md').write_text('@AGENTS.md\n')
        self.copy = self.tmp / 'lib/devloop-supervisor-widget/roles'
        self.copy.mkdir(parents=True)
        self.instructions = self.copy / 'supervisor-instructions.md'
        self.runbook = self.copy / 'supervisor.md'
        self.runbook.write_text('# Runbook: supervisor\nRUNBOOK-BODY\n')

    def lib(self, script, *args, repo=None):
        return subprocess.run(
            [BASH, '-c', 'set -euo pipefail; . "$1"; shift; DRY_RUN=0; REPO=$1; shift; '
             + script, '_', str(OPS / 'lib.sh'), repo or self.REPO, *map(str, args)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
            env=dict(os.environ, LC_ALL='C.UTF-8'))

    def text(self, role='supervisor', clone=None, repo=None):
        done = self.lib('role_instructions_text "$@"', role, clone or self.clone, self.runbook,
                        repo=repo)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def install(self, clone=None, repo=None):
        done = self.lib('install_role_instructions supervisor "$@"; echo dopo', ME, self.home,
                        clone or self.clone, self.instructions, self.runbook, repo=repo)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(done.stdout.endswith('dopo\n'), done.stdout)
        return done.stdout

    def settings(self):
        return json.loads((self.home / '.claude/settings.json').read_text())

    def hook_output(self, command, project_dir):
        done = subprocess.run([BASH, '-c', command], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60,
                              env=dict(os.environ, CLAUDE_PROJECT_DIR=str(project_dir)))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    @staticmethod
    def assert_dry_run(test, out, role, user, home, copy):
        """What the dry run of the setup of ROLE says about its persistent instructions."""
        runbook = f'{copy}/roles/{role}.md'
        test.assertIn(f'[dry-run] install -m 644 -o root -g root {ROOT}/docs/devloop/roles/'
                      f'{role}.md {runbook}\n', out)
        test.assertIn(f'[dry-run] scriverebbe {copy}/roles/{role}-instructions.md (mode 644, '
                      'proprietario root)', out)
        test.assertIn(f'    | <!-- devloop-role-instructions begin {role} ', out)
        test.assertIn(f'copy, installed by the setup of your role, is {runbook}.\n', out)
        for path, what in (
                (f'{home}/devloop/CLAUDE.local.md', 'il blocco delle istruzioni persistenti di '
                 f'{role} brushtyler/devloop per Claude Code'),
                (f'{home}/devloop/.git/info/exclude', '/CLAUDE.local.md, fuori da git'),
                (f'{home}/.claude/settings.json', "l'hook SessionStart (matcher compact) che "
                 f'rimette nel contesto le istruzioni e il runbook di {role} brushtyler/devloop'),
                (f'{home}/.codex/AGENTS.md', 'il blocco delle istruzioni persistenti di '
                 f'{role} brushtyler/devloop per Codex')):
            test.assertIn(f'  [dry-run] scriverebbe in {path}, come {user}, {what}\n', out)

    def test_the_block_names_the_role_the_project_the_runbook_and_the_rule(self):
        for role in ('supervisor', 'coordinator'):
            with self.subTest(role=role):
                text = self.text(role)
                lines = text.splitlines()
                self.assertTrue(lines[0].startswith(
                    f'<!-- devloop-role-instructions begin {role} {self.REPO} (#949)'), lines[0])
                self.assertEqual(lines[-1],
                                 f'<!-- devloop-role-instructions end {role} {self.REPO} -->')
                flat = ' '.join(text.split())
                for phrase in (f'the role "{role}" of devloop for {self.REPO}',
                               f'in the working directory {self.clone}.',
                               f'Its stable copy, installed by the setup of your role, is '
                               f'{self.runbook}.',
                               'After a compaction of your context, or whenever you do not '
                               'remember the runbook exactly',
                               'read that copy again, whole, before your next action',
                               'as its section "After a compaction" says',
                               f'You serve only {self.REPO}.', 'never print a token'):
                    self.assertIn(phrase, flat)
                self.assertNotRegex(text, r'@[A-Z_]+@')

    def test_the_setup_installs_the_files_of_both_clis_and_the_hook(self):
        self.instructions.write_text(self.text())
        out = self.install()
        block = self.text()
        local = self.clone / 'CLAUDE.local.md'
        codex = self.home / '.codex/AGENTS.md'
        self.assertEqual(local.read_text(), block)
        self.assertEqual(codex.read_text(), block)
        for path in (local, codex, self.home / '.claude/settings.json'):
            self.assertEqual(oct(path.stat().st_mode & 0o777), oct(0o600), path)
            self.assertIn(f'  + {path}: ', out)
        self.assertEqual(oct((self.home / '.codex').stat().st_mode & 0o777), oct(0o700))
        # The versioned instructions of the clone stay as they were, and the local file is out
        # of git.
        self.assertEqual((self.clone / 'AGENTS.md').read_text(), '# versioned AGENTS.md\n')
        self.assertEqual((self.clone / 'CLAUDE.md').read_text(), '@AGENTS.md\n')
        self.assertEqual((self.clone / '.git/info/exclude').read_text(),
                         '# git ls-files --others --exclude-from\n/CLAUDE.local.md\n')
        # The hook: SessionStart, matcher compact, a command that prints the instructions and the
        # runbook in the session of this clone only.
        [group] = self.settings()['hooks']['SessionStart']
        self.assertEqual(group['matcher'], 'compact')
        [hook] = group['hooks']
        self.assertEqual(hook['type'], 'command')
        self.assertTrue(hook['command'].startswith(
            f': devloop-role-compact supervisor {self.REPO};'), hook['command'])
        self.assertEqual(self.hook_output(hook['command'], self.clone),
                         block + '# Runbook: supervisor\nRUNBOOK-BODY\n')
        self.assertEqual(self.hook_output(hook['command'], self.tmp / 'other'), '')
        # A rerun changes nothing.
        files = (local, codex, self.home / '.claude/settings.json',
                 self.clone / '.git/info/exclude')
        before = [(p.stat().st_ino, p.stat().st_mtime_ns) for p in files]
        out = self.install()
        self.assertEqual([(p.stat().st_ino, p.stat().st_mtime_ns) for p in files], before)
        for path in files:
            self.assertIn(f'  ok: {path}: ', out)
        self.assertNotIn('  + ', out)

    def test_a_clone_with_agents_md_only_keeps_it_in_the_context_of_claude_code(self):
        # Claude Code reads AGENTS.md of the directory by itself only without CLAUDE.md and
        # CLAUDE.local.md: once the setup writes CLAUDE.local.md, its block imports AGENTS.md.
        (self.clone / 'CLAUDE.md').unlink()
        self.install()
        block = self.text()
        local = self.clone / 'CLAUDE.local.md'
        lines = block.splitlines()
        with_import = '\n'.join(lines[:-1]) + (
            '\n\nThe instructions that Claude Code loaded before this file existed, and no\n'
            'longer loads by itself, stay in force:\n\n@AGENTS.md\n') + lines[-1] + '\n'
        self.assertEqual(local.read_text(), with_import)
        self.assertIn('\n@AGENTS.md\n', local.read_text())
        # Codex reads AGENTS.md of the clone anyway: its global block has no import.
        self.assertEqual((self.home / '.codex/AGENTS.md').read_text(), block)
        self.assertEqual((self.clone / 'AGENTS.md').read_text(), '# versioned AGENTS.md\n')
        self.assertFalse((self.clone / 'CLAUDE.md').exists())
        # A rerun changes nothing.
        before = (local.stat().st_ino, local.stat().st_mtime_ns)
        self.assertIn(f'  ok: {local}: ', self.install())
        self.assertEqual((local.stat().st_ino, local.stat().st_mtime_ns), before)
        # With a CLAUDE.md of the project, in the clone or in .claude/, Claude Code reads that
        # one, as before the setup: the block goes back to no import.
        for name in ('CLAUDE.md', '.claude/CLAUDE.md'):
            with self.subTest(name=name):
                path = self.clone / name
                path.parent.mkdir(exist_ok=True)
                path.write_text('# the project\n')
                self.install()
                self.assertEqual(local.read_text(), block)
                path.unlink()
                self.install()
                self.assertEqual(local.read_text(), with_import)
        # Without AGENTS.md there is nothing to import.
        (self.clone / 'AGENTS.md').unlink()
        self.install()
        self.assertEqual(local.read_text(), block)

    def test_the_imports_keep_the_whole_chain_of_agents_md_claude_code_loaded(self):
        # Claude Code reads by itself AGENTS.md and .claude/AGENTS.md of the working directory and
        # of the directories above it, and stops once CLAUDE.local.md exists: the block imports
        # those of every level without instructions of Claude Code, from the farthest one.
        (self.clone / 'CLAUDE.md').unlink()
        (self.clone / 'AGENTS.md').unlink()
        (self.clone / '.claude').mkdir()
        (self.clone / '.claude/AGENTS.md').write_text('# hidden AGENTS.md\n')
        local = self.clone / 'CLAUDE.local.md'
        block = self.text()
        lines = block.splitlines()

        def with_imports(*imports):
            return '\n'.join(lines[:-1]) + (
                '\n\nThe instructions that Claude Code loaded before this file existed, and no\n'
                'longer loads by itself, stay in force:\n\n') + ''.join(
                    f'@{path}\n' for path in imports) + lines[-1] + '\n'

        self.install()
        self.assertEqual(local.read_text(), with_imports('.claude/AGENTS.md'))
        # An AGENTS.md of the directory above the clone, and one two levels up in .claude/.
        (self.home / 'AGENTS.md').write_text('# above the clone\n')
        (self.tmp / '.claude').mkdir()
        (self.tmp / '.claude/AGENTS.md').write_text('# two levels up\n')
        (self.clone / 'AGENTS.md').write_text('# versioned AGENTS.md\n')
        self.install()
        chain = ('../../.claude/AGENTS.md', '../AGENTS.md', 'AGENTS.md', '.claude/AGENTS.md')
        self.assertEqual(local.read_text(), with_imports(*chain))
        # Every import names a file that is there, from the directory of CLAUDE.local.md.
        for path in chain:
            self.assertTrue((self.clone / path).is_file(), path)
        # A rerun changes nothing.
        before = (local.stat().st_ino, local.stat().st_mtime_ns)
        self.assertIn(f'  ok: {local}: ', self.install())
        self.assertEqual((local.stat().st_ino, local.stat().st_mtime_ns), before)
        # A level with instructions of Claude Code keeps them, and its AGENTS.md stays out; the
        # other levels keep their imports. CLAUDE.local.md counts above the clone only.
        for name in ('CLAUDE.md', '.claude/CLAUDE.md', 'CLAUDE.local.md'):
            with self.subTest(name=name):
                path = self.home / name
                path.parent.mkdir(exist_ok=True)
                path.write_text('# the user\n')
                self.install()
                self.assertEqual(local.read_text(), with_imports(chain[0], *chain[2:]))
                path.unlink()
        (self.clone / 'CLAUDE.md').write_text('# the project\n')
        self.install()
        self.assertEqual(local.read_text(), with_imports(*chain[:2]))
        # The files of the chain stay as they were, and Codex gets the block without imports.
        self.assertEqual((self.clone / '.claude/AGENTS.md').read_text(), '# hidden AGENTS.md\n')
        self.assertEqual((self.home / 'AGENTS.md').read_text(), '# above the clone\n')
        self.assertEqual((self.tmp / '.claude/AGENTS.md').read_text(), '# two levels up\n')
        self.assertEqual((self.home / '.codex/AGENTS.md').read_text(), block)

    def test_the_setup_keeps_the_instructions_and_the_hooks_already_there(self):
        local = self.clone / 'CLAUDE.local.md'
        codex = self.home / '.codex/AGENTS.md'
        codex.parent.mkdir(parents=True)
        codex.parent.chmod(0o750)
        local.write_text('# notes of the operator\nkeep me\n')
        codex.write_text('# global instructions\nkeep me too')
        codex.chmod(0o644)
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir(parents=True)
        other = {'matcher': 'startup', 'hooks': [{'type': 'command', 'command': 'echo hi'}]}
        stale = f': devloop-role-compact supervisor {self.REPO}; cat -- /old/path'
        settings.write_text(json.dumps({
            'autoUpdates': False, 'env': {'DISABLE_AUTOUPDATER': '1'},
            'permissions': {'defaultMode': 'auto'},
            'hooks': {'PreToolUse': [{'matcher': 'Bash', 'hooks': [
                          {'type': 'command', 'command': 'true'}]}],
                      'SessionStart': [other, {'matcher': 'compact', 'hooks': [
                          {'type': 'command', 'command': stale},
                          {'type': 'command', 'command': 'echo mine'}]}]}}))
        self.install()
        block = self.text()
        self.assertEqual(local.read_text(), '# notes of the operator\nkeep me\n\n' + block)
        self.assertEqual(codex.read_text(), '# global instructions\nkeep me too\n\n' + block)
        self.assertEqual(oct(codex.stat().st_mode & 0o777), oct(0o644))
        # An existing ~/.codex keeps its mode.
        self.assertEqual(oct(codex.parent.stat().st_mode & 0o777), oct(0o750))
        data = self.settings()
        self.assertEqual(data['permissions'], {'defaultMode': 'auto'})
        self.assertEqual(data['autoUpdates'], False)
        self.assertEqual(data['hooks']['PreToolUse'][0]['hooks'][0]['command'], 'true')
        groups = data['hooks']['SessionStart']
        self.assertEqual(groups[0], other)
        # The stale hook of the same role and project goes, the other hook of its group stays.
        self.assertEqual(groups[1], {'matcher': 'compact', 'hooks': [
            {'type': 'command', 'command': 'echo mine'}]})
        self.assertEqual(len(groups), 3)
        self.assertNotIn('/old/path', groups[2]['hooks'][0]['command'])
        # A block of an older template is replaced in place: the rest stays where it was.
        old = block.replace('read that copy again', 'read it again')
        local.write_text('# before\n' + old + '# after\n')
        self.install()
        self.assertEqual(local.read_text(), '# before\n' + block + '# after\n')
        # A second project of the same user of the role: its own block and hook next to these;
        # each hook prints only in the session of its own clone.
        second = self.home / 'gadget'
        (second / '.git/info').mkdir(parents=True)
        self.install(clone=second, repo='owner/gadget')
        other_block = self.text(clone=second, repo='owner/gadget')
        self.assertEqual(codex.read_text(), '# global instructions\nkeep me too\n\n' + block
                         + '\n' + other_block)
        self.assertEqual((second / 'CLAUDE.local.md').read_text(), other_block)
        groups = self.settings()['hooks']['SessionStart']
        self.assertEqual(len(groups), 4)
        widget, gadget = groups[2]['hooks'][0]['command'], groups[3]['hooks'][0]['command']
        self.assertTrue(gadget.startswith(': devloop-role-compact supervisor owner/gadget;'))
        self.instructions.write_text('INSTRUCTIONS\n')
        self.assertEqual(self.hook_output(widget, second), '')
        self.assertEqual(self.hook_output(gadget, self.clone), '')
        self.assertTrue(self.hook_output(gadget, second).startswith('INSTRUCTIONS\n'))

    def test_a_file_not_safe_to_write_is_a_manual_step(self):
        local = self.clone / 'CLAUDE.local.md'
        settings = self.home / '.claude/settings.json'
        settings.parent.mkdir(parents=True)
        target = self.tmp / 'elsewhere.md'
        target.write_text('elsewhere\n')
        begin = f'<!-- devloop-role-instructions begin supervisor {self.REPO} (#949) -->\n'
        for path, setup, why in (
                (local, lambda: local.symlink_to(target), 'non è un file regolare'),
                (local, lambda: local.write_text(begin + 'half\n'), 'è a metà o ripetuto'),
                (local, lambda: local.write_bytes(b'\xff\xfe'), 'non è un testo UTF-8'),
                (settings, lambda: settings.write_text('{"hooks": '), 'non è un JSON valido'),
                (settings, lambda: settings.write_text('[]'), 'non è un oggetto JSON'),
                (settings, lambda: settings.write_text('{"hooks": []}'), 'hooks non è un oggetto'),
                (settings, lambda: settings.write_text('{"hooks": {"SessionStart": {}}}'),
                 'hooks.SessionStart non è una lista')):
            with self.subTest(why=why):
                for name in (local, settings):
                    if name.exists() or name.is_symlink():
                        name.unlink()
                setup()
                before = path.read_bytes()
                out = self.install()
                self.assertIn(f'  da fare a mano: {path}', out)
                self.assertIn(why, out)
                self.assertIn("(ops/README.md, «Le istruzioni persistenti dei ruoli (#949)»)", out)
                self.assertEqual(path.read_bytes(), before)
        self.assertEqual(target.read_text(), 'elsewhere\n')

    def test_an_override_of_codex_and_a_missing_clone_are_manual_steps(self):
        (self.home / '.codex').mkdir(parents=True)
        (self.home / '.codex/AGENTS.override.md').write_text('# override\n')
        out = self.install()
        self.assertIn(f"  da fare a mano: {self.home}/.codex/AGENTS.override.md c'è: Codex legge "
                      'quello al posto di AGENTS.md', out)
        missing = self.home / 'not-cloned'
        out = self.install(clone=missing)
        self.assertIn(f"  da fare a mano: {missing} non c'è ancora: rieseguire questo script dopo "
                      'il clone', out)
        self.assertFalse(missing.exists())


class RoleRunbookTests(unittest.TestCase):
    """The runbooks of the roles (#531) and the documents that cite them."""

    def test_the_runbooks_say_what_to_do_after_a_compaction(self):
        # #949: the section the persistent instructions send the role to.
        for role in ('supervisor',):
            with self.subTest(role=role):
                section = docs.plan_section(f'docs/devloop/roles/{role}.md',
                                            'After a compaction (#949)')
                docs.assert_documented(self, section, phrases=(
                    'read again, whole, the stable copy of this runbook',
                    'do not start again from At startup',
                    'the messages of your mailbox not yet moved to `done/`',
                    'whether the wake-up is still running',
                    f'`ops/host/setup-{role}.sh`',
                    '`CLAUDE.local.md`', '`~/.codex/AGENTS.md`', 'matcher `compact`'))

    def test_the_runbooks_exist_with_inputs_privileges_tasks_and_prohibitions(self):
        for role, path in ROLE_RUNBOOKS.items():
            text = path.read_text()
            with self.subTest(role=role):
                for heading in ('## Inputs', '## Privileges', '## Tasks', '## Prohibitions'):
                    self.assertIn(f'\n{heading}\n', text)
                self.assertIn('valid for any CLI', ' '.join(text.split()))
                self.assertIn(f'ops/host/start-role.sh {role}', text)

    def test_the_supervisor_runbook_says_what_to_do_without_the_coordinator(self):
        # #751: who decides the queue, whether the supervisor's issues wait for the operator,
        # and the daily summary to the operator, when [roles.coordinator] is off. #992: the
        # coordinator is retired, and the section always holds, without the first message of the
        # session saying so.
        section = docs.plan_section('docs/devloop/roles/supervisor.md',
                                    'Without the coordinator (#751)')
        docs.assert_documented(self, section, issues=(992,), phrases=(
            'Every project has the supervisor alone',
            'the coordinator is retired (ADR 0013, step 5), and `devloop role` no longer knows it',
            'so this section always holds, without the first message of your session saying so',
            'nobody reads `to-coordinator/`',
            '**Queue and priorities are yours.** You decide which issue goes in the queue and in '
            'which order, with the criteria of this runbook',
            'A priority label of the operator always wins',
            # #943: the issues it opens are its to authorize, within limits.
            '**You authorize the issues you open** (#943',
            'coherent with the operator\'s direction (case 1 of the rule of the three cases)',
            'write your reason in a comment on the issue',
            '**What is not yours stays with the operator.**',
            'waits without `agent:ready` until the operator queues it',
            'an issue that changes the trust policy or the powers of a role: do not queue it',
            '**10 a day.**', 'queue it again the next UTC day',
            'An urgent case', 'tell the operator at once in `to-operator/`',
            '**A daily summary to the operator**, once a day',
            'the merges of the day', 'the work stopped, each with its reason',
            'the decisions waiting for the operator',
            'never authorize beyond your own issues as above, never take a decision reserved',
            'Role setups of a project'))
        # The runbook points there from the parts that send something to the coordinator.
        runbook = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('the section Without the coordinator always changes these three points',
                      runbook)
        self.assertNotIn('the first message of your session says so', runbook)
        self.assertIn('you authorize your own issues coherent with the direction, with the reason '
                      'in a comment and within 10 a day (#943, Without the coordinator)', runbook)

    def test_the_guide_says_when_each_setup_of_the_roles_fits(self):
        # #751: the setups of the roles of a project, with the criteria to choose one, and what
        # the host does with a role turned off.
        # #966: the coordinator is retired, so the setups are two and none turns it on.
        section = docs.plan_section('docs/devloop/guide.md', 'Role setups of a project')
        docs.assert_documented(self, section, issues=(751, 966), phrases=(
            'The supervisor is **turned on** by `[roles.supervisor]` as a table',
            'The coordinator can no longer be turned on: an overlay with `[roles.coordinator]` '
            'or `[apps.coordinator]` stops devloop at startup',
            'migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938',
            'Two setups, with the criteria to choose one (the third, with both roles, is '
            'retired with the coordinator',
            '**The supervisor alone**: the operator decides the backlog and the merge is '
            'automatic (`auto`), or the repository is public, the code changes devloop itself, '
            'the agents propose much work, or merges are reserved to the operator',
            '**No role**: merge mode `strict` or `off`, or a project for trials.',
            # #992: devloop role no longer knows the coordinator.
            'The command no longer knows the coordinator (#992): a role named `coordinator` is '
            'refused with a message that points to ADR 0013',
            '`role disable coordinator` and `role enable coordinator`, which turned it off and '
            'on (#751), are gone',
            'names neither the coordinator nor `to-coordinator/` (#992)',
            'queues the issues it proposes only when coherent with the direction, with its '
            'reason in a comment and within 10 a day',
            'wait for the operator\'s `agent:ready`',
            'a daily summary in `to-operator/`',
            'watch and wake only the supervisor, when it is turned on',
            'the watchdog alerts the operator directly',
            '`events/roles`', '`supervisor=on coordinator=off`',
            'is an error of the installation, never roles turned off',
            'the **rest** of a role turned off holds no work',
            'the coordinator is retired (ADR 0013, step 5, #938, #966): '
            '`ops/host/start-role.sh` does not start it',
            'only checks that the overlay declares neither `[apps.coordinator]` nor '
            '`[roles.coordinator]`',
            'To change the setup, stop the service'))
        flat = ' '.join(section.text.split())
        self.assertIn('roles/supervisor.md#without-the-coordinator-751', flat)
        # The text of a section is normalised: lower case, without backticks and asterisks.
        for retired in ('both roles: the repository', 'the coordinator by [roles.coordinator]',
                        'role enable coordinator change the overlay',
                        'says that the coordinator is off', 'role disable coordinator changes'):
            self.assertNotIn(retired, flat)
        # The clone of a role in the reference: the supervisor's only, and no manifest of the
        # coordinator.
        clone = docs.plan_section('docs/devloop/reference.md', 'The clone of a role')
        docs.assert_documented(self, clone, issues=(966,), phrases=(
            'The supervisor works in a clone of the managed repository',
            'the coordinator, and its clone (`COORDINATOR_CLONE`), are retired',
            '(`ops/github/apps/supervisor.json`; the coordinator\'s is retired with the role'))
        flat = ' '.join(clone.text.split())
        self.assertNotIn('the supervisor and the coordinator work', flat)
        self.assertNotIn('coordinator.json', flat)

    def test_the_change_of_cli_of_the_roles_is_documented(self):
        # #753: the procedure of the operator in ops/README.md, with the preparation of a CLI,
        # the change, the way back, the recovery by hand, the stop and the setups.
        section = docs.plan_section('ops/README.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, section, phrases=(
            'Il comando lo esegue solo l\'operatore, come root',
            'un ruolo non cambia mai la propria CLI',
            'L\'app GitHub del ruolo non cambia',
            'I ruoli interni di devloop (implementer, reviewer, controllo di prontezza, advisory, '
            'conclave) restano fuori',
            '### Preparare una CLI per un ruolo',
            '**Installata**', '**Il login**, interattivo e fatto dall\'operatore',
            '**La fiducia nella directory di lavoro**', '**Un modo di approvazione ammesso**',
            'Claude Code: la modalità auto', 'Codex: Auto-review con la sandbox attiva',
            'mai `--dangerously-bypass-approvals-and-sandbox`',
            'agy non è ammessa per il supervisore finché non è provata',
            '`check-host.sh` dice per ogni utente di ruolo quali CLI sono pronte',
            'senza avviare la CLI né consumare un turno di modello',
            '### Il cambio', 'se manca qualcosa esce senza cambiare nulla, con il passo da fare',
            'salva una copia dell\'overlay',
            'lo stop aspetta che devloop finisca il tick e le azioni in corso',
            'i demoni di Codex (`codex app-server`)', 'aspettando il primo battito',
            '`journalctl -t devloop-role`',
            '`--dry-run` esegue i soli controlli, che non cambiano nulla',
            '`start-role.sh` mette nell\'ambiente della sessione `DEVLOOP_ROLE_SESSION`',
            'i processi venuti dalla sessione di un altro progetto restano',
            'un processo della CLI senza la sessione da cui viene',
            'ha un\'appartenenza incerta',
            'Vale la configurazione che Codex carica nel clone',
            'rifiuta il cambio prima di modificare overlay, servizio o sessioni',
            'la sessione nuova non conosce la conversazione della precedente',
            '### Tornare alla CLI di prima',
            '### Recupero a mano dopo un cambio fallito',
            'Un cambio fallito a metà non si ripristina da solo',
            '### Fermare un ruolo e cambiare assetto',
            '`$COORDINATION_DIR/rest/<ruolo>.stopped`', 'la causa «fermato dall\'operatore»',
            # #992: the command without the coordinator.
            'dal #992 il comando non lo conosce più. Un nome di ruolo `coordinator` è rifiutato',
            '`role disable coordinator` e `role enable coordinator`, che lo spegnevano e lo '
            'riaccendevano (#751), sono tolti',
            '`resume` riavvia solo il supervisore',
            'migrate.md#i-comandi-dei-ruoli-senza-il-coordinatore-992'))
        # start-role.sh stays the base tool, the command the recommended way.
        readme = ' '.join((OPS / 'README.md').read_text().split())
        self.assertIn('Resta lo strumento di base; per avviare, fermare o spostare su un\'altra '
                      'CLI il supervisore la via raccomandata è il comando dell\'host',
                      readme)
        # The step on the host, the ADR, the guide and the help of the command.
        section = docs.plan_section('ops/host/migrate.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, section, phrases=(
            'il comando `devloop` nuovo, con `role`', '### Comandi', '**il pin a mano**',
            'l\'agent dell\'host non esegue `role switch`', '**Rollback**'))
        section = docs.plan_section('docs/adr/0002-ruoli-e-responsabilita.md',
                                    'Decisioni riservate all\'operatore')
        docs.assert_documented(self, section, phrases=(
            '(modificata il 2026-12-01 da #753',
            'issuecomment-7311772525', 'issuecomment-7320479853', 'issuecomment-7329826716',
            'Lo esegue solo root, come `pause`, `resume` e `maintenance`',
            'l\'app GitHub del ruolo non cambia',
            'la lettura di `to-operator/` resta a root',
            'per Claude Code la modalità auto',
            'per Codex Auto-review con la sandbox attiva',
            'agy non è ammessa per i ruoli finché non è provata'))
        section = docs.plan_section('docs/devloop/guide.md', 'Role setups of a project')
        docs.assert_documented(self, section, issues=(753, 992), phrases=(
            '`role switch`', '`role stop`, `role start`',
            'ops/README.md#il-cambio-di-cli-dei-ruoli-753'))
        help_text = (OPS / 'host/devloop-command').read_text()
        for line in ('devloop [--project NOME] role status',
                     'devloop [--project NOME] role start|stop supervisor [--dry-run]',
                     'devloop [--project NOME] role switch supervisor --cli claude|codex'):
            self.assertIn(line, help_text)
        for gone in ('role disable coordinator', 'role enable coordinator',
                     'stop supervisor|coordinator', 'switch supervisor|coordinator'):
            self.assertNotIn(gone, help_text)
        # The runbooks: the new session after a change, the role never changes its CLI, the
        # approval modes admitted.
        for role in ('supervisor', 'host'):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                self.assertIn('does not know the conversation of the session before', text)
                self.assertIn('Auto-review', text)
                self.assertIn('changed on 2026-12-01 by #753', text)
        for role in ('supervisor',):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                self.assertIn('Never change your own CLI', text)
                self.assertIn('it starts here too, from the mailboxes and from GitHub', text)
                self.assertIn('«fermato dall\'operatore»', text)
        self.assertIn('never change your own CLI',
                      ' '.join(ROLE_RUNBOOKS['host'].read_text().split()))

    def test_the_runbooks_describe_the_channel_the_watching_and_the_startup(self):
        # #543: the channel between supervisor and coordinator (GitHub for what is tracked, the
        # mailbox for quick alerts), how each role watches, and what it does at startup. The
        # runbook of the coordinator is retired with #966.
        for role in ('supervisor',):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            other = 'coordinator' if role == 'supervisor' else 'supervisor'
            with self.subTest(role=role):
                for heading in ('## At startup', f'## Channel with the {other}', '## Watching'):
                    self.assertIn(f' {heading} ', text)
                startup = text.split('## At startup')[1].split('## ')[0]
                self.assertIn(f'Read your mailbox, `to-{role}/`', startup)
                self.assertIn('the journal of the project (issue #76 for devloop)', startup)
                self.assertIn('#316 for devloop', startup)
                self.assertIn('There is no local handoff file', startup)
                channel = text.split(f'## Channel with the {other}')[1].split('## ')[0]
                for phrase in ('**On GitHub**, for what must be tracked', '`agent:needs-operator`',
                               '**The mailbox**, for quick alerts, always available, also when '
                               'GitHub', '`/var/lib/devloop-coordination`', 'group `devloop-roles`',
                               'atomic rename', 'moves it to `done/` with `done <id>`',
                               'never in the mailbox',
                               # The box of the coordinator is gone (#994): to the operator.
                               f'/usr/local/lib/devloop-{role}/host/mailbox.sh send --to operator',
                               'the owner of the file', '`show` does not move the message'):
                    self.assertIn(phrase, channel)
                self.assertNotIn('send --to coordinator', channel)
                self.assertNotIn('--box coordinator', channel)
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('You follow the continuous stream', supervisor)
        # #602: the wake-up of the role, and what to do with a stopped role.
        self.assertIn('bash /usr/local/lib/devloop-supervisor/host/role-wait.sh --role '
                      'supervisor', supervisor)
        self.assertIn('## Stopped roles', supervisor)
        self.assertIn('devloop-role-watchdog@<project>', supervisor)
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        self.assertIn('## Channel, watching and startup', host)
        self.assertIn('never read its messages', host)

    def test_the_supervisor_reads_and_writes_github_with_the_tokens_of_its_app(self):
        # #643 (S2): the supervisor reads and writes GitHub with its own app, with no login of
        # gh; the token script of the retired coordinator is gone (#966).
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertNotIn('coordinator-token.py', supervisor)
        github = supervisor.split(' ## GitHub ')[1].split(' ## ')[0]
        for phrase in ('`scripts/supervisor-token.py`', 'You have no `gh` login of your own',
                       'every read and every write on GitHub', '`DEVLOOP_APP_KEY_DIR` set to your '
                       'key_dir', '--perm issues=read --perm pull_requests=read',
                       '--perm actions=read --perm checks=read',
                       'never print it, never export it in an assignment'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, github)
        self.assertNotRegex(github, r'/home/|/var/lib/|\.ghapps')

    def test_the_runbooks_write_and_read_the_mailbox_with_its_script(self):
        # #707: no command by hand any more; the script of the root copy of each role, and the
        # operator's folder through the same send. MailboxTests runs the commands.
        for role in ('supervisor',):
            text = ROLE_RUNBOOKS[role].read_text()
            with self.subTest(role=role):
                self.assertNotIn('mktemp', text)
                self.assertNotIn('box=/var/lib/', text)
                for command in ('list', 'show <id>', 'done <id>'):
                    self.assertIn(f'bash /usr/local/lib/devloop-{role}/host/mailbox.sh '
                                  f'{command}\n', text)
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        channel = host.split('## Channel, watching and startup')[1].split(' ## ')[0]
        for phrase in ('When the operator explicitly asks you, in this session',
                       'sudo bash <checkout>/ops/host/mailbox.sh --params <parametri> send --to',
                       'You never use `list`, `show`, `done` or `read`', 'never read its messages',
                       # #785: which file --params wants, with the example of a host with more
                       # projects, and the file of the devloop command it must never be.
                       '`ops/params.env` of your checkout, or its copy for the project '
                       '(`ops/params-<project>.env`)',
                       'Never `DEVLOOP_PROJECTS_DIR/params-<project>.env`',
                       'sudo bash <checkout>/ops/host/mailbox.sh --params '
                       '<checkout>/ops/params-widget.env send --to supervisor'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, channel)

    def test_the_anchors_between_the_ops_guide_and_the_migration_guide_resolve(self):
        # ops/ is not among the pages of test_doc_links: its anchors are checked here (#543).
        from test_doc_links import slug
        readme = (OPS / 'README.md').read_text()
        migrate = (OPS / 'host/migrate.md').read_text()

        def slugs(text):
            return {slug(h) for h in re.findall(r'^#+ (.*)$', text, re.M)}
        for source, pattern, target in ((readme, r'host/migrate\.md#([^)\s]+)\)', migrate),
                                        (readme, r'\]\(#([^)\s]+)\)', readme),
                                        (migrate, r'\]\(#([^)\s]+)\)', migrate),
                                        (migrate, r'\.\./README\.md#([^)\s]+)\)', readme)):
            for anchor in re.findall(pattern, source):
                with self.subTest(anchor=anchor):
                    self.assertIn(anchor, slugs(target))
        for anchor in ('spostare-linstallazione-su-un-altro-host-543',
                       'acl-delloverlay-e-del-file-di-progetto-543',
                       'casella-fra-i-ruoli-e-sveglia-del-coordinatore-543'):
            self.assertIn(f'(host/migrate.md#{anchor})', readme)

    def test_the_migration_guide_moves_the_installation_to_another_host(self):
        # #543: a procedure for the agent of the host, with users, keys, state_dir, project file
        # and overlay with their ACLs, mailbox, roles, services, logins of the CLIs and the final
        # check; and the warning that a file replaced with install loses its ACLs.
        migrate = (OPS / 'host/migrate.md').read_text()
        start = migrate.index("\n## Spostare l'installazione su un altro host (#543)\n")
        section = ' '.join(migrate[start:migrate.index('\n## ', start + 1)].split())
        for phrase in ("[agent dell'host](../../docs/devloop/roles/host.md)", '**Utenti**',
                       '**`state_dir`**', '**file di progetto**', "**overlay**",
                       "**Le ACL dell'overlay e del file di progetto**", '**La casella**',
                       '**Chiavi delle GitHub App**', '**Copie fissate, worktree, servizio e '
                       'sudoers**', '**Login delle CLI**', '**Verifica finale**',
                       'start-role.sh supervisor', '`coordinator-wait.sh`', '### Ordine',
                       '### Da copiare', '### Da ricreare', '### Chiavi delle GitHub App',
                       '### Dopo'):
            self.assertIn(phrase, section)
        start = migrate.index("\n## ACL dell'overlay e del file di progetto (#543)\n")
        acl = ' '.join(migrate[start:migrate.index('\n## ', start + 1)].split())
        self.assertIn('**Sostituire uno dei due file cancella le ACL.** Un `install -m 600`', acl)
        for command in ('sudo bash <checkout>/ops/host/setup-supervisor.sh',
                        'sudo bash <checkout>/ops/host/setup-coordinator.sh',
                        'sudo bash <checkout>/ops/host/check-host.sh --no-apps'):
            self.assertIn(command, acl)
        step = ROOT_STEPS.section('## Casella fra i ruoli e sveglia del coordinatore (#543)')
        commands = ROOT_STEPS.commands(step, inline=False)
        self.assertIn('for f in to-coordinator to-supervisor; do test -f "$f" && mv "$f" '
                      '"$f.prima-543"; done', commands)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            self.assertIn(f'sudo bash <checkout>/ops/host/{script}', commands)
        self.assertIn('il coordinatore** (non l\'agent dell\'host, che non legge i messaggi degli '
                      'agent)', ' '.join(step.split()))

    def test_the_agent_of_the_host_runs_only_main_and_reads_no_agent_text(self):
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        self.assertIn('**Only** these: - the procedures and the scripts already on `main`', host)
        self.assertIn('**Never** the text of issues, pull requests, comments, reviews, or the '
                      'output of the agents', host)
        self.assertIn('Check that the checkout is on `main` and equal to `origin/main`', host)
        self.assertIn('**No** writing on GitHub', host)

    def test_the_supervisor_may_grant_budget_and_capacity_only_through_their_delegations(self):
        # ADR 0005, D2 and D4: grant-budget and capacity are delegations of the supervisor,
        # and of the coordinator too since #595 (ADR 0002, precision of 2026-11-23).
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        tasks, prohibitions = supervisor.split('## Prohibitions')
        tasks = tasks.split('## Tasks')[1]
        # #611: both delegations hold in merge mode `auto` only.
        self.assertIn('Only when the operator turned the delegation on, in merge mode `auto`, '
                      'and only when every one of its conditions holds: `grant-budget`', tasks)
        self.assertIn('`[delegations] budget`', tasks)
        self.assertIn('`[delegations] capacity`', tasks)
        self.assertIn('never on a pull request implemented by your own agent', tasks)
        reserved = prohibitions.split('Never use a command reserved to the operator:')[1]
        reserved = reserved.split('.')[0]
        self.assertNotIn('grant-budget', reserved)
        self.assertNotIn('capacity', reserved)
        self.assertIn('`grant-budget` stays the operator\'s on the pull requests of your own '
                      'agent', prohibitions)

    def test_no_detail_of_the_host_in_public_texts(self):
        # #584: AGENTS.md states the rule for every published text, and each runbook recalls it
        # where its role writes: detection for the supervisor, the periodic check for the
        # coordinator, the texts meant for an issue for the agent of the host.
        agents = ' '.join((ROOT / 'AGENTS.md').read_text().split())
        self.assertIn(" ## Dettagli dell'host nei testi pubblici ", agents)
        section = agents.split(" ## Dettagli dell'host nei testi pubblici ")[1].split(' ## ')[0]
        for phrase in ('issue, commenti, PR, review, diario', 'percorsi assoluti dell\'host',
                       'nomi di file di chiave', 'nomi degli utenti di sistema dei ruoli',
                       'unità di systemd e file di sudoers', '`$STATE_DIR`, `$DEVLOOP_KEY_DIR`, '
                       '`$DEVLOOP_HOME`, `$AGENT_HOME`', 'output incollati', 'traceback',
                       '`check-host.sh`', 'Si puliscono prima di pubblicarli',
                       'percorsi del repository (come `ops/host/` o `tests/`)','i valori di un\'installazione reale',
                       'non lo ripubblica né lo cita', 'le revisioni vecchie le cancella '
                       'l\'operatore', '(docs/devloop/roles/supervisor.md)',
                       '(docs/devloop/roles/host.md)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        link = '](../../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici)'

        def part(text, heading):
            return text.split(f' ## {heading} ')[1].split(' ## ')[0]

        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        prohibitions = part(supervisor, 'Prohibitions')
        self.assertIn('Never publish a detail of the host in your texts on GitHub, the journal '
                      '(#76 for devloop) included', prohibitions)
        self.assertIn(link, prohibitions)
        tasks = part(supervisor, 'Tasks')
        for phrase in ('**Detect the details of the host**', link,
                       'Following the stream of the events', 'of the agents, of the dispatcher, '
                       'of the operator and of the coordinator', 'alert the coordinator with a '
                       'message in the mailbox that names the text',
                       'without quoting its content', 'correct your own texts'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        host = part(' '.join(ROLE_RUNBOOKS['host'].read_text().split()), 'Tasks')
        for phrase in ('a text meant for an issue', 'the names of the parameters', link,
                       'The real values stay in your local report to the operator'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, host)

    @staticmethod
    def part(text, heading):
        return text.split(f' ## {heading} ')[1].split(' ## ')[0]

    def test_the_supervisor_runbook_follows_the_operating_model_of_adr_0002(self):
        # #603: the supervisor puts in the queue only authorized work, in the coordinator's
        # order, writes every stop on purpose in the journal, opens its issues for the
        # coordinator and talks with the coordinator, not with the operator.
        text = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        self.assertIn('(../../adr/0002-ruoli-e-responsabilita.md#seconda-precisazione-del-'
                      '2026-11-23-modello-operativo-dei-ruoli-597)',
                      text.split(' ## Who you are ')[0])
        self.assertNotIn('Order the queue and its priorities', text)
        self.assertNotIn('alert the operator and the coordinator', text)
        self.assertNotIn('you tell the operator what needs a person', text)
        who = self.part(text, 'Who you are')
        for phrase in ('**You decide**: the non-critical escalations and the delegated merges',
                       'in the order the coordinator dictates', '**You do not decide**: the '
                       'priorities and the authorization of the work',
                       'nothing that is reserved to the operator',
                       'you put your own issues in the queue only as the section Without the '
                       'coordinator says',
                       '**You talk with** the coordinator, not with the operator'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, who)
        channel = self.part(text, 'Channel with the coordinator')
        for phrase in ('**The coordinator is the operator\'s interface**',
                       'Ask the operator for no decision and give them no command to run',
                       'write to the coordinator in `to-coordinator/`',
                       'has not read one of your messages within 15 minutes',
                       'a security emergency',
                       'The journal and the escalations on GitHub stay as they are',
                       'Move each message of the coordinator to `done/` as soon as you read it'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, channel)
        tasks = self.part(text, 'Tasks')
        # The coordinator's /devloop authorize and its label left with the role (#962): the
        # runbook says so, and asks for neither.
        for phrase in ('only for the authorized issues',
                       'your own within the limits of the section Without the coordinator (#943)',
                       'Follow the order and the priorities the coordinator dictates',
                       '**Every stop of the queue on purpose** goes in the journal at once, with '
                       'its reason', 'were removed (#962',
                       'which you queue only as the section Without the coordinator says'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, tasks)
        for phrase in ('Never write `/devloop authorize` yourself',
                       '`agent:needs-coordinator` (#607), never `agent:ready`'):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, tasks)
        prohibitions = self.part(text, 'Prohibitions')
        for phrase in ('Never set the priorities of the work, never authorize it',
                       'Never ask the operator for a decision and never give them a command'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, prohibitions)

    def test_the_roles_write_to_the_operator_in_to_operator(self):
        # #663: the supervisor writes there only in the two cases in which it writes to the
        # operator directly; only the operator reads it (the runbook of the coordinator, which
        # wrote there too, is retired with #966).
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        channel = self.part(supervisor, 'Channel with the coordinator')
        folder = channel.split("**The operator's folder** (#663)")[1]
        for phrase in ('the same command (`send --to operator`)',
                       'the script refuses `list`, `show` and `read` of `to-operator/`',
                       'You write there only in the two exceptions above',
                       'everything else still goes to the coordinator in `to-coordinator/`',
                       'your role and the project', 'stay on GitHub',
                       'nor the details of a vulnerability', '`to-operator/done/`',
                       'you never read it'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, folder)
        # The step for a host with the roles already installed, from the operator's checkout.
        step = ROOT_STEPS.section('## Cartella to-operator della casella (#663)')
        commands = ROOT_STEPS.commands(step, inline=False)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('il pin a mano', '`to-operator/done/`', 'Nessun ruolo legge quella cartella',
                       '**Rollback**'):
            self.assertIn(phrase, flat)
        self.assertIn('(host/migrate.md#cartella-to-operator-della-casella-663)',
                      (OPS / 'README.md').read_text())

    def test_the_roles_serve_one_project_and_have_no_channel_with_other_projects(self):
        # #629: the rule of the operator of 2026-11-24 in ADR 0002, cited by ADR 0006, the
        # runbooks of the roles and the ops guide; the procedure for a host whose roles are
        # shared between projects.
        adr = ' '.join((ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text().split())
        anchor = 'precisazione-del-2026-11-24-ruoli-per-progetto-629'
        section = adr.split(' ### Precisazione del 2026-11-24: ruoli per progetto (#629) ')[1]
        section = section.split(' ## ')[0]
        for phrase in ('https://github.com/brushtyler/devloop/issues/629#issuecomment-7138340811',
                       '**Supervisore e coordinatore sono per progetto.**',
                       '**Nessun canale fra i ruoli di progetti diversi**',
                       '**Un progetto usa un altro progetto come farebbe chiunque**',
                       '**Lo sviluppo a cavallo di più repository**',
                       '**Un utente di sistema per ruolo e per progetto** (R1, scelta (b))',
                       f'(../../ops/host/migrate.md#utenti-dei-ruoli-per-progetto-629)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        self.assertIn(f'(#{anchor})', adr.split(' ## Contesto ')[0])
        adr6 = (ROOT / 'docs/adr/0006-devloop-su-altri-repository.md').read_text()
        self.assertIn(f'(0002-ruoli-e-responsabilita.md#{anchor})',
                      adr6.split('### 3.8 Più progetti sullo stesso host')[1].split('\n### ')[0])
        link = f'(../../adr/0002-ruoli-e-responsabilita.md#{anchor})'
        for role in ('supervisor',):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                other = self.part(text, 'Other projects')
                for phrase in (link, 'You have no channel with the roles of other projects',
                               'never read or write the mailbox of another project',
                               "the roles of devloop's", 'a defect of devloop itself',
                               'the public links that show',
                               "The operator decides whether to open an issue on devloop's "
                               'repository'):
                    self.assertIn(phrase, other)
                self.assertIn('Never write to the roles of another project',
                              self.part(text, 'Prohibitions'))
                self.assertIn(f'with `PROJECT`, `{role}-<project>`', self.part(text, 'Who you are'))
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        other = self.part(host, 'Other projects')
        for phrase in (link, 'report it to the operator', "never to the roles of devloop's "
                       'repository', 'A note of yours in the mailbox of a project other than the '
                       "one you are working for is written only on the operator's explicit "
                       'request'):
            self.assertIn(phrase, other)
        self.assertIn('Never write in the mailbox of another project without the operator\'s '
                      'explicit request', self.part(host, 'Prohibitions'))
        readme = (OPS / 'README.md').read_text()
        self.assertIn(f'(../docs/adr/0002-ruoli-e-responsabilita.md#{anchor})', readme)
        self.assertIn('(host/migrate.md#utenti-dei-ruoli-per-progetto-629)', readme)
        self.assertIn('sudo -u supervisor-widget -H tmux attach -t devloop-supervisor-widget',
                      readme)
        # The procedure: the projects that move first, the keys moved, the ACLs of the shared
        # users removed, the logins of the operator, the check and the sessions.
        migrate = ROOT_STEPS.section('## Utenti dei ruoli per progetto (#629)')
        commands = ROOT_STEPS.commands(migrate, inline=False)
        steps = ['cp -p "$params" "$copie/params.env"', 'sed -i -E',
                 'systemctl stop "devloop-role-watchdog@$progetto.timer"',
                 'sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params" --dry-run',
                 'sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params"',
                 'chgrp -R', 'mv -n -t "$nuova"', 'setfacl -x',
                 'sudo bash <checkout>/ops/host/check-host.sh --params "$params" --no-apps']
        at = -1
        for step in steps:
            with self.subTest(step=step):
                found = [i for i, c in enumerate(commands) if i > at and step in c]
                self.assertTrue(found, commands)
                at = found[0]
        flat = ' '.join(migrate.split())
        for phrase in ('**prima i progetti che si separano**', '**Login e token, dell\'operatore**',
                       '`COORDINATION_GROUP=devloop-roles`', '`devloop-supervisor-devloop`',
                       '**Rollback**'):
            self.assertIn(phrase, flat)
        # R1-3: without SOURCE_REPO the coordinator's clone, in the new home, after its setup
        # (StartRoleTests runs it).
        clone = [i for i, c in enumerate(commands) if 'git clone' in c]
        setup = commands.index('sudo bash <checkout>/ops/host/setup-coordinator.sh --params '
                               '"$params"')
        self.assertEqual(len(clone), 1)
        self.assertGreater(clone[0], setup)
        # The old clones are removed only once the rollback is no longer needed (R1-4).
        removal = [i for i, c in enumerate(commands) if c.startswith('rm -rf')]
        rollback = migrate.index('**Rollback**')
        self.assertTrue(removal)
        self.assertLess(migrate.index('10. **Pulizia'), rollback)
        # R1-4: the scripts of this version refuse the shared users even with the parameters
        # of before (DryRunTests, test_the_sudoers_of_the_coordinator_gives_the_role_of_its_
        # project): the rollback first goes back to the scripts of before, then restores keys,
        # ACLs and parameters and runs those scripts.
        back = ROOT_STEPS.commands(migrate[rollback:], inline=False)
        steps = ['tmux kill-session -t "=devloop-supervisor-$progetto"',
                 "versione=$(git -C <checkout> rev-parse 'origin/main^{/^Merge pull request #641 }^1')",
                 'git -C <checkout> checkout --detach "$versione"',
                 'mv -n -t "$vecchia"', 'setfacl -x "u:$nsup"',
                 'cp -p "$copie/params.env" "$params"',
                 'sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params"',
                 'sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params"',
                 'chgrp -R "$(prima COORDINATION_GROUP)"']
        at = -1
        for step in steps:
            with self.subTest(rollback=step):
                found = [i for i, c in enumerate(back) if i > at and step in c]
                self.assertTrue(found, back)
                at = found[0]
        # The values of this version are read before the checkout of the version of before.
        self.assertLess(max(i for i, c in enumerate(back) if c.startswith(('nsup=', 'nsupkd='))),
                        min(i for i, c in enumerate(back) if 'checkout --detach' in c))
        self.assertIn('per **tutti i progetti dell\'host** passati da questa sezione, compreso '
                      'quello che resta', ' '.join(migrate[rollback:].split()))

    def test_the_roles_keep_to_the_maintenance_of_the_host(self):
        # #706, choice M4: the agent of the host and the operator open and close the maintenance
        # of #705, as step zero and last step of the sections of migrate.md; the supervisor
        # neither touches the service nor pins during it; the coordinator checks the outcome.
        anchor = 'precisazione-del-2026-11-27-la-manutenzione-dellhost-706'
        adr = ' '.join((ROOT / 'docs/adr/0002-ruoli-e-responsabilita.md').read_text().split())
        self.assertIn(f'(#{anchor})', adr.split(' ## Contesto ')[0])
        section = adr.split(" ### Precisazione del 2026-11-27: la manutenzione dell'host (#706) ")[1]
        section = section.split(' ## ')[0]
        for phrase in ('https://github.com/brushtyler/devloop/issues/706#issuecomment-7215503809',
                       '**La manutenzione è il terzo motivo dello stesso meccanismo**',
                       "**La aprono e la chiudono l'agent dell'host e l'operatore** (M4)",
                       '**I ruoli la leggono dallo stato** (M1 di #705)', '**Il supervisore**',
                       '**Il coordinatore**', 'la pausa vince', 'Non la chiude mai',
                       '(../../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, section)
        link = f'(../../adr/0002-ruoli-e-responsabilita.md#{anchor})'
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        part = self.part(host, 'The maintenance of the host')
        for phrase in (link, '**Step zero**', '**Last step**',
                       '`devloop --project <project> maintenance start "<sections>"`',
                       '`devloop --project <project> maintenance end`',
                       'within the same request of the operator', 'without asking for another',
                       'You never use it for anything else', 'you never touch `rest/pause`',
                       'a pause in progress stops you', 'adds no message in the mailboxes',
                       'leaves the maintenance open',
                       '(../../../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost)'):
            with self.subTest(host=phrase):
                self.assertIn(phrase, part)
        self.assertIn('Never open or close the maintenance of the host (#705) outside a section',
                      self.part(host, 'Prohibitions'))
        self.assertIn('**No** writing on GitHub', self.part(host, 'Privileges'))
        supervisor = ' '.join(ROLE_RUNBOOKS['supervisor'].read_text().split())
        part = self.part(supervisor, 'Maintenance of the host')
        for phrase in (link, '`manutenzione:`', '`finita`', 'as in the pause',
                       'no `systemctl start`, `stop` or `restart` of the service, and no pin',
                       'This is the second defence', 'the first is in the code (#705)'):
            with self.subTest(supervisor=phrase):
                self.assertIn(phrase, part)
        self.assertIn('never start, stop or restart the service, nor pin',
                      self.part(supervisor, 'Prohibitions'))
        for role in ('supervisor',):
            text = ' '.join(ROLE_RUNBOOKS[role].read_text().split())
            with self.subTest(role=role):
                self.assertIn('- **In maintenance** (#705)', self.part(text, 'Stopped roles'))
        # The rule written once in migrate.md, with the operator who may use it too.
        rule = ' '.join(ROOT_STEPS.section("### Ogni cambio con un passo sull'host")
                        .split())
        for phrase in (f'(../../docs/adr/0002-ruoli-e-responsabilita.md#{anchor})',
                       '**passo zero**', '**ultimo passo**', '**durante la manutenzione**',
                       '`devloop --project <progetto> maintenance start "<sezioni>"`',
                       '`devloop --project <progetto> maintenance end`',
                       '`devloop --project <progetto> pin origin/main`',
                       "l'agent dell'host, nella stessa richiesta dell'operatore",
                       "e l'operatore, quando esegue un passo lui stesso",
                       'anche per quelle che non la ripetono', 'lascia la manutenzione aperta',
                       '(../../docs/devloop/roles/host.md#the-maintenance-of-the-host)'):
            with self.subTest(rule=phrase):
                self.assertIn(phrase, rule)

    def test_the_format_of_the_sections_of_the_maintenance(self):
        # #734: the general rule and the runbook of the agent of the host say what `maintenance
        # start` accepts (one argument, one line, at most 300 characters, the limits the host
        # command checks), how the titles are joined, the single quotes for titles with backticks
        # or `$`, and that beyond the limit the step stops for the operator.
        command = (OPS / 'host/devloop-command').read_text()
        self.assertIn('[ $# -eq 3 ]', command)
        self.assertIn('[ "${#sections}" -le 300 ]', command)
        rule = ' '.join(ROOT_STEPS.section("### Ogni cambio con un passo sull'host")
                        .split())
        zero = rule[rule.index('**passo zero**'):rule.index('**durante la manutenzione**')]
        for phrase in ('**un solo argomento, su una riga, di al massimo 300 caratteri**',
                       'senza caratteri di controllo', '(#734)', 'senza il prefisso `## `',
                       'uniti su una riga', 'Con una locale non UTF-8 la shell conta i byte',
                       'come sostituzione di comando', 'se i titoli contengono backtick o `$`',
                       "fra virgolette singole (`'<sezioni>'`)", "scritto `'\\''`",
                       'Oltre il limite `start` si rifiuta',
                       'non si divide il passo in più manutenzioni',
                       "ci si ferma e si chiede all'operatore"):
            with self.subTest(rule=phrase):
                self.assertIn(phrase, zero)
        host = ' '.join(ROLE_RUNBOOKS['host'].read_text().split())
        part = self.part(host, 'The maintenance of the host')
        step = part[part.index('**Step zero**'):part.index('**During it**')]
        for phrase in ('**one argument, on one line, of at most 300 characters**', '(#734)',
                       'without the `## ` prefix', 'joined on one line',
                       'as a command substitution', 'contain backticks or `$`',
                       "within single quotes (`'<sections>'`)", "as `'\\''`",
                       'Beyond the limit `start` refuses',
                       'split the step into several maintenances', 'stop and ask the operator'):
            with self.subTest(host=phrase):
                self.assertIn(phrase, step)

    def test_the_documents_cite_the_runbooks(self):
        readme = (OPS / 'README.md').read_text()
        guide = (ROOT / 'docs' / 'devloop' / 'guide.md').read_text()
        for role in ROLE_RUNBOOKS:
            with self.subTest(role=role):
                self.assertIn(f'(../docs/devloop/roles/{role}.md)', readme)
                self.assertIn(f'(roles/{role}.md)', guide)
        # The index of devloop's documents leads to them through the guide.
        self.assertIn('their runbooks in [the guide](devloop/guide.md#who-does-what)',
                      (ROOT / 'docs' / 'devloop.md').read_text())
        # The agent of the host is cited where the steps on the host are described.
        self.assertIn('(../../docs/devloop/roles/host.md)', (OPS / 'host/migrate.md').read_text())
        self.assertIn('\n## I quattro ruoli\n', readme)
        self.assertIn('sudo bash ops/host/start-role.sh supervisor', readme)
        self.assertIn('start-role.sh            avvia in tmux', readme)


if __name__ == '__main__':
    unittest.main()
