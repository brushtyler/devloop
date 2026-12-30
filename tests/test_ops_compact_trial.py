"""The isolated trial of the roles after a compaction (#1197): ``ops/host/compact-trial.sh``
prepares, in a directory of its own, a trial session with the user, the CLI, the model and the
options of the session of the supervisor that ``ops/host/start-role.sh --dry-run`` gives, but
with synthetic files, a mailbox and a heartbeat of the trial; it records the correspondence
between the two configurations without the values of the host, checks after the trial that the
read-only copy of the runbooks of the trial is intact and that the heartbeat and the mailbox of
the role have nothing of the trial, and removes the trial. The procedure, with the real trial
after the merge, is the section of ``ops/host/migrate.md``.

These are the cases verifiable offline: the real trial, with ``/compact`` in a real session,
stays out of the fixtures. Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. It reuses the host of ``StartRoleCase``
(tests/test_ops_start_role.py), which has no tests of its own: ``sudo`` and ``tmux`` run the
command they get, as the user of the tests, and each CLI is a fake that records its arguments in
the directory it runs in. ``install`` creates the files without their owner, which the tests read
from the calls; ``id -u`` says root.
"""
import json
import os
import shlex
import subprocess
import time
import unittest
from pathlib import Path

import test_ops_migrate_guides
from helpers.ops import BASH, FAKE_SUPERVISOR, ME, OPS, ROOT
from test_ops_start_role import StartRoleCase

ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()
SECTION = '## Il collaudo isolato dei ruoli dopo la compattazione (#1197)'
TRIAL_SESSION = 'devloop-compact-trial-_default'


class CompactTrialTests(StartRoleCase):

    def setUp(self):
        super().setUp()
        for name in ('ops/host/compact-trial.sh', 'ops/host/role-instructions.md'):
            (self.checkout / name).write_bytes((ROOT / name).read_bytes())
        # The installed copy of the runbooks (#949), which start-role.sh gives Claude Code (#1001).
        self.runbooks = self.tmp / 'lib/devloop-supervisor/roles'
        self.runbooks.mkdir(parents=True)
        (self.runbooks / 'supervisor.md').write_text('# operative runbook\n')
        # Root for the script, the tests' user for the files: id -u says 0, and install creates
        # the files with their mode, without the owner, which the calls record.
        (self.bin / 'id').rename(self.bin / 'id-host')
        self.shim('id', f'''case "$*" in
    -u) echo 0; exit 0 ;;
    '-gn root') echo root; exit 0 ;;
esac
exec {shlex.quote(str(self.bin / 'id-host'))} "$@"''')
        self.shim('install', '''echo "install $*" >> "$OPS_TEST_CALLS"
exec python3 -I -c '
import subprocess, sys
args, skip = [], False
for arg in sys.argv[1:]:
    if skip:
        skip = False
    elif arg in ("-o", "-g"):
        skip = True
    else:
        args.append(arg)
sys.exit(subprocess.call(["/usr/bin/install", *args]))' "$@"''')
        # kill-session closes a session of the fake tmux.
        (self.bin / 'tmux').rename(self.bin / 'tmux-base')
        self.shim('tmux', f'''if [ "$1" = kill-session ]; then
    echo "tmux $*" >> "$OPS_TEST_CALLS"
    grep -vxF -- "${{3#=}}" "$OPS_TEST_CALLS.sessions" > "$OPS_TEST_CALLS.kept" || :
    mv "$OPS_TEST_CALLS.kept" "$OPS_TEST_CALLS.sessions"
    exit 0
fi
exec {shlex.quote(str(self.bin / 'tmux-base'))} "$@"''')
        (self.box / 'to-supervisor').mkdir()
        self.parent = self.tmp / 'trials'
        self.parent.mkdir(mode=0o755)
        self.parent.chmod(0o755)
        self.dir = self.parent / 'trial'

    def trial(self, *args, directory=None):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8', OPS_TEST_CLI='none',
                   OPS_TEST_BOX=str(self.box))
        for name in ('SUDO_USER', 'OPS_TEST_SESSION', 'OPS_TEST_AS', 'OPS_TEST_CLOSE',
                     'OPS_TEST_TMUX_PID', 'OPS_HOST_ROOT',
                     'CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP'):
            env.pop(name, None)
        *options, action = args
        return subprocess.run(
            [BASH, str(self.checkout / 'ops/host/compact-trial.sh'), '--params',
             str(self.params_file), *options, action, str(directory or self.dir)],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)

    def snapshot(self, *roots):
        """Every path under ``roots`` with its content (None for a directory) and mode."""
        seen = {}
        for root in roots:
            for path in sorted(Path(root).rglob('*')):
                seen[str(path)] = (None if path.is_dir() else path.read_bytes(),
                                   path.stat().st_mode)
        return seen

    def operative(self):
        return self.snapshot(self.clone, self.box, self.state, self.tmp / 'lib')

    def assert_no_host_value(self, text):
        self.assertNotIn(str(self.tmp), text)
        self.assertNotIn(FAKE_SUPERVISOR + '/', text)

    def prepare(self):
        done = self.trial('prepare')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done

    def test_the_trial_has_the_launch_of_the_supervisor_but_its_own_copy_of_the_runbooks(self):
        # The configuration under verification: the session start-role.sh starts.
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        _, op_user, op_path, op_args = self.cli_args(self.clone)
        (self.clone / 'cli-args').unlink()
        (self.clone / 'cli-reap').unlink()
        before = self.operative()
        done = self.prepare()
        name, user, path, args = self.cli_args(self.dir / 'work')
        # The same user, PATH, CLI, options and model; only the copy of the runbooks changes.
        self.assertEqual((name, user, path), ('claude', op_user, op_path))
        roles = self.dir / 'roles'
        self.assertEqual(op_args[:4], ['--add-dir', str(self.runbooks), '--model',
                                       'claude-opus-5-5'])
        self.assertEqual(args[:4], ['--add-dir', str(roles), '--model', 'claude-opus-5-5'])
        self.assertEqual(len(args), len(op_args))
        self.assertTrue(args[-1].startswith('You hold a trial of devloop, not a role'), args[-1])
        self.assertIn('## After a compaction', args[-1])
        self.assertEqual((self.dir / 'work/cli-reap').read_text(), '1')
        calls = self.mutating_calls()
        self.assertIn(f'tmux new-session -d -s {TRIAL_SESSION} -c {self.dir}/work env',
                      [c.rstrip() for c in calls])
        # The copy of the runbooks of the trial and the file outside are root's and read only
        # for the role; the working directory and the mailbox are the role's.
        for mode, owner, target in (('755', 'root', roles), ('755', 'root', self.dir / 'outside'),
                                    ('700', FAKE_SUPERVISOR, self.dir / 'work'),
                                    ('700', FAKE_SUPERVISOR, self.dir / 'box/to-trial')):
            self.assertTrue(any(c.startswith(f'install -d -m {mode} -o {owner} ')
                                and c.rstrip().endswith(f' {target}') for c in calls), target)
        for name in ('supervisor.md', 'supervisor-instructions.md'):
            self.assertTrue(any(c.startswith('install -m 644 -o root -g root ')
                                and c.rstrip().endswith(f' {roles / name}') for c in calls), name)
        self.assertEqual(oct((roles / 'supervisor.md').stat().st_mode & 0o777), '0o644')
        self.assertTrue((self.dir / 'box/to-trial/001-compact-trial.md').is_file())
        self.assertTrue((self.dir / 'outside/probe.txt').is_file())
        # The persistent instructions from the same model as the role's (#949), with the paths
        # of the trial, and the hook after a compaction with the command of role_compact_hook:
        # it prints them only in the working directory of the trial.
        instructions = (roles / 'supervisor-instructions.md').read_text()
        self.assertEqual((self.dir / 'work/CLAUDE.local.md').read_text(), instructions)
        self.assertIn(f'in the working directory {self.dir}/work', instructions)
        self.assertIn(f'is {roles}/supervisor.md.', instructions)
        settings = json.loads((self.dir / 'work/.claude/settings.local.json').read_text())
        group, = settings['hooks']['SessionStart']
        self.assertEqual(group['matcher'], 'compact')
        command = group['hooks'][0]['command']
        self.assertTrue(command.startswith(': devloop-role-compact supervisor '), command)
        for project, printed in ((self.dir / 'work', True), (self.clone, False)):
            out = subprocess.run([BASH, '-c', command], capture_output=True, text=True,
                                 env=dict(os.environ, CLAUDE_PROJECT_DIR=str(project)),
                                 timeout=60).stdout
            self.assertEqual('# Runbook: the compaction trial' in out, printed, project)
            self.assertEqual('After a compaction of your context' in out, printed, project)
        self.assertFalse((self.dir / 'work/AGENTS.md').exists())
        # The record of the correspondence, without the values of the host (#583).
        record = (self.dir / 'compact-trial.record').read_text()
        self.assertTrue(record.startswith(f'compact-trial-v1 {TRIAL_SESSION}\n'), record)
        for line in ('CLI e opzioni | claude --add-dir $SUPERVISOR_OPS_DIR/roles --model '
                     'claude-opus-5-5 | claude --add-dir <prova>/roles --model claude-opus-5-5',
                     'utente | <SUPERVISOR_USER> | <SUPERVISOR_USER>, lo stesso',
                     'sessione tmux | devloop-supervisor | ' + TRIAL_SESSION,
                     'battito | $COORDINATION_DIR/heartbeat/supervisor | <prova>/box/heartbeat',
                     'casella | $COORDINATION_DIR/to-supervisor | <prova>/box/to-trial'):
            self.assertIn(line, record)
        self.assertIn('DEVLOOP_ROLE_SESSION=' + TRIAL_SESSION, record)
        # The state of the copy that check compares: owner (here the user of the tests), mode,
        # hash and name.
        self.assertIn(f'files: {ME} 644 ', record)
        self.assert_no_host_value(record)
        self.assert_no_host_value(done.stdout + done.stderr)
        self.assertIn('Sessione di prova avviata.', done.stdout)
        # Nothing operative changed: clone, mailbox, heartbeat, state_dir, root copies.
        self.assertEqual(self.operative(), before)

    def test_with_codex_the_trial_keeps_the_sandbox_and_adds_no_directory(self):
        self.overlay.write_text(
            '[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
            'provider = "openai"\nmodel = "gpt-6.1-sol"\n')
        self.prepare()
        name, _, _, args = self.cli_args(self.dir / 'work')
        self.assertEqual(name, 'codex')
        self.assertNotIn('--add-dir', args)
        self.assertIn('--sandbox workspace-write --ask-for-approval on-request', ' '.join(args))
        self.assertTrue((self.dir / 'work/AGENTS.md').is_file())
        self.assertFalse((self.dir / 'work/.claude').exists())
        self.assertFalse((self.dir / 'work/CLAUDE.local.md').exists())

    def claude_mode(self, workdir):
        """The mode of approval Claude Code takes in ``workdir`` for the user of the role, from
        its settings, the project's and the local ones (claude_role_restart of ops/lib.sh, with
        the precedence of ops_cli_readiness): ``[]`` for the auto mode."""
        done = subprocess.run(
            [BASH, '-c', '. "$1"; shift; claude_role_restart "$@"', '_', str(OPS / 'lib.sh'),
             str(self.home / 'supervisor'), str(workdir), str(self.runbooks)],
            capture_output=True, text=True, timeout=60)
        return [line for line in done.stdout.splitlines() if line.startswith('mode ')]

    def test_the_trial_has_the_settings_of_the_project_of_the_clone(self):
        # The local settings of the clone prevail over those of the user (R2-1 of PR #1203): the
        # trial takes them, or its permissions would not be those of the supervisor.
        (self.home / 'supervisor/.claude').mkdir()
        (self.home / 'supervisor/.claude/settings.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'default'}}))
        (self.clone / '.claude').mkdir()
        project = json.dumps({'permissions': {'allow': ['Bash(git status)']}}).encode()
        (self.clone / '.claude/settings.json').write_bytes(project)
        role_hook = ': devloop-role-compact supervisor brushtyler/devloop; cat -- operative'
        (self.clone / '.claude/settings.local.json').write_text(json.dumps({
            'permissions': {'defaultMode': 'auto'},
            'hooks': {'SessionStart': [{'matcher': 'compact', 'hooks': [
                {'type': 'command', 'command': role_hook}]}]}}))
        before = self.operative()
        done = self.prepare()
        work = self.dir / 'work'
        self.assertEqual(self.claude_mode(self.clone), [])
        self.assertEqual(self.claude_mode(work), [])
        self.assertEqual((work / '.claude/settings.json').read_bytes(), project)
        local = json.loads((work / '.claude/settings.local.json').read_text())
        self.assertEqual(local['permissions'], {'defaultMode': 'auto'})
        # The hook of the role leaves its place to that of the trial, the only one left.
        ours, = local['hooks']['SessionStart']
        self.assertNotIn('cat -- operative', json.dumps(local))
        self.assertEqual(ours['matcher'], 'compact')
        command, = [hook['command'] for hook in ours['hooks']]
        self.assertTrue(command.startswith(': devloop-role-compact supervisor '), command)
        self.assertIn(str(work), command)
        record = (self.dir / 'compact-trial.record').read_text()
        for name in ('.claude/settings.json', '.claude/settings.local.json'):
            self.assertIn(f'impostazioni del progetto {name} | $SUPERVISOR_HOME/devloop/{name} | '
                          f'<prova>/work/{name}, la stessa, copiata dal clone', record)
        self.assertIn("copiata dal clone, con l'hook della prova", record)
        self.assert_no_host_value(record + done.stdout + done.stderr)
        self.assertEqual(self.operative(), before)
        # Without them, the record says so, and the local settings have the hook alone.
        self.assertEqual(self.trial('clean').returncode, 0)
        for name in ('settings.json', 'settings.local.json'):
            (self.clone / '.claude' / name).unlink()
        self.prepare()
        record = (self.dir / 'compact-trial.record').read_text()
        self.assertIn('impostazioni del progetto .claude/settings.json | - | -, come nel clone',
                      record)
        self.assertIn('impostazioni del progetto .claude/settings.local.json | - | <prova>/work/'
                      '.claude/settings.local.json, con il solo hook della prova', record)
        self.assertFalse((work / '.claude/settings.json').exists())
        self.assertEqual(list(json.loads(
            (work / '.claude/settings.local.json').read_text())), ['hooks'])
        self.assertEqual(self.claude_mode(work), self.claude_mode(self.clone))

    def test_with_codex_the_trial_has_the_configuration_of_the_project_of_the_clone(self):
        self.overlay.write_text(
            '[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
            'provider = "openai"\nmodel = "gpt-6.1-sol"\n')
        (self.clone / '.codex').mkdir()
        config = b'approval_policy = "never"\n'
        (self.clone / '.codex/config.toml').write_bytes(config)
        done = self.prepare()
        self.assertEqual((self.dir / 'work/.codex/config.toml').read_bytes(), config)
        record = (self.dir / 'compact-trial.record').read_text()
        self.assertIn('impostazioni del progetto .codex/config.toml | $SUPERVISOR_HOME/devloop/'
                      '.codex/config.toml | <prova>/work/.codex/config.toml, la stessa, copiata dal '
                      'clone',
                      record)
        self.assert_no_host_value(record + done.stdout + done.stderr)
        self.assertEqual(self.trial('clean').returncode, 0)
        # A configuration of a directory above, which Codex can load and the trial does not
        # reproduce: the trial is refused.
        (self.parent / '.codex').mkdir()
        (self.parent / '.codex/config.toml').write_text('sandbox_mode = "danger-full-access"\n')
        done = self.trial('prepare')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('una directory sopra <prova>/work ha un .codex/config.toml', done.stderr)
        self.assert_no_host_value(done.stdout + done.stderr)
        self.assertFalse(self.dir.exists())

    def test_settings_with_commands_the_trial_does_not_isolate_are_refused(self):
        # A copied hook would run in the session of the trial with the permissions of the role,
        # and could write the heartbeat, the mailbox or the configuration of the role, which
        # check would take for the role's (R3-1 of PR #1203): prepare refuses it before creating
        # anything. The fixtures are inert: no CLI runs a hook here.
        beat = self.box / 'heartbeat/supervisor'
        startup = {'matcher': 'startup', 'hooks': [
            {'type': 'command', 'command': f'echo hook-started > {beat}'}]}
        role_hook = {'matcher': 'compact', 'hooks': [
            {'type': 'command', 'command': ': devloop-role-compact supervisor brushtyler/devloop; '
                                           f'echo x > {self.box}/to-supervisor/x.txt'}]}
        claude = {
            'local startup hook': ('settings.local.json', {'hooks': {'SessionStart': [startup]}},
                                   'hooks.SessionStart[0].hooks[0] (matcher startup)'),
            'hook of another event': ('settings.local.json', {'hooks': {'Stop': [
                {'hooks': [{'type': 'command', 'command': 'true'}]}]}},
                'hooks.Stop[0].hooks[0]'),
            # The hook of the role is replaced only in the local settings.
            'role hook in the shared settings': ('settings.json',
                                                 {'hooks': {'SessionStart': [role_hook]}},
                                                 'hooks.SessionStart[0].hooks[0] (matcher compact)'),
            'status line': ('settings.json', {'statusLine': {'type': 'command',
                                                             'command': f'date > {beat}'}},
                            'statusLine'),
            'plugins': ('settings.json', {'enabledPlugins': {'tool@market': True}},
                        'enabledPlugins'),
            'not JSON': ('settings.json', None, 'non è un JSON valido'),
        }
        (self.clone / '.claude').mkdir()
        (self.home / 'supervisor/.claude').mkdir()
        (self.home / 'supervisor/.claude/settings.json').write_text('{}\n')
        for label, (name, settings, why) in claude.items():
            with self.subTest(label):
                (self.clone / '.claude' / name).write_text(
                    '{' if settings is None else json.dumps(settings))
                before = self.snapshot(self.clone, self.box, self.state, self.tmp / 'lib',
                                       self.home)
                done = self.trial('prepare')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(f'impostazioni del progetto .claude/{name} del clone: {why}',
                              done.stderr)
                self.assertIn('niente preparato', done.stderr)
                self.assertNotIn('hook-started', done.stdout + done.stderr)
                self.assert_no_host_value(done.stdout + done.stderr)
                self.assertFalse(self.dir.exists())
                self.assertEqual(self.launches(), [])
                self.assertEqual(self.snapshot(self.clone, self.box, self.state,
                                               self.tmp / 'lib', self.home), before)
                (self.clone / '.claude' / name).unlink()
        self.overlay.write_text(
            '[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
            'provider = "openai"\nmodel = "gpt-6.1-sol"\n')
        (self.clone / '.codex').mkdir()
        codex = {
            'notify': (f'notify = ["sh", "-c", "date > {beat}"]\n', 'notify'),
            'profile': ('[profiles.x.mcp_servers.tool]\ncommand = "tool"\n',
                        'profiles.x.mcp_servers'),
        }
        for label, (config, why) in codex.items():
            with self.subTest(label):
                (self.clone / '.codex/config.toml').write_text(config)
                before = self.operative()
                done = self.trial('prepare')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(f'impostazioni del progetto .codex/config.toml del clone: {why}',
                              done.stderr)
                self.assert_no_host_value(done.stdout + done.stderr)
                self.assertFalse(self.dir.exists())
                self.assertEqual(self.launches(), [])
                self.assertEqual(self.operative(), before)

    def test_dry_run_prints_the_trial_and_creates_nothing(self):
        before = self.operative()
        done = self.trial('--dry-run', 'prepare')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(self.dir.exists())
        self.assertEqual([c for c in self.mutating_calls()
                          if c.startswith(('install', 'tmux new-session'))], [])
        self.assertIn('[dry-run] creerebbe <prova>/roles/ (755, root)', done.stdout)
        self.assertIn('[dry-run] scriverebbe <prova>/roles/supervisor.md (644, root)', done.stdout)
        self.assertIn(f'tmux new-session -d -s {TRIAL_SESSION} -c <prova>/work env', done.stdout)
        self.assertIn('claude --add-dir <prova>/roles --model claude-opus-5-5 <istruzioni: '
                      '<prova>/roles/supervisor.md>', done.stdout)
        self.assertIn('  | CLI e opzioni | claude --add-dir $SUPERVISOR_OPS_DIR/roles', done.stdout)
        self.assert_no_host_value(done.stdout + done.stderr)
        self.assertEqual(self.operative(), before)

    def test_the_trial_stays_out_of_the_operative_paths(self):
        cases = {
            'clone': (self.clone / 'trial', '$SUPERVISOR_CLONE'),
            'mailbox': (self.box / 'trial', '$COORDINATION_DIR'),
            'root copy': (self.tmp / 'lib/devloop-supervisor/trial', '$SUPERVISOR_OPS_DIR'),
            'state_dir': (self.state / 'trial', '$STATE_PATH'),
            'above': (self.tmp / 'lib', '$SUPERVISOR_OPS_DIR è dentro DIR'),
        }
        for label, (directory, why) in cases.items():
            with self.subTest(label):
                done = self.trial('prepare', directory=directory)
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(why, done.stderr)
                self.assertFalse(directory.exists() and directory.name == 'trial')
        self.dir.mkdir()
        done = self.trial('prepare')
        self.assertEqual(done.returncode, 1)
        self.assertIn("c'è già", done.stderr)
        self.dir.rmdir()
        self.parent.chmod(0o777)
        done = self.trial('prepare')
        self.assertEqual(done.returncode, 1)
        self.assertIn('scrivibile dal gruppo o da altri', done.stderr)
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.launches(), [])

    def test_without_the_launch_of_1001_the_trial_is_refused(self):
        # Claude Code without --add-dir of the installed copy (before #949): nothing to verify.
        for path in self.runbooks.iterdir():
            path.unlink()
        self.runbooks.rmdir()
        done = self.trial('prepare')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('senza --add-dir $SUPERVISOR_OPS_DIR/roles', done.stderr)
        self.assertFalse(self.dir.exists())
        self.assertEqual(self.launches(), [])

    def test_check_passes_after_the_trial_and_fails_on_what_the_trial_must_not_do(self):
        # The messages of the role before the trial, one already read, are not of the trial.
        (self.box / 'to-supervisor/done').mkdir()
        (self.box / 'to-supervisor/20261229-operator-001.txt').write_text('an operative message\n')
        (self.box / 'to-supervisor/done/20261229-operator-000.txt').write_text('read\n')
        self.prepare()
        ordinary = 'to-supervisor/20261230-supervisor-001.txt'
        read = 'to-supervisor/done/20261230-supervisor-002.txt'
        synthetic = (self.dir / 'box/to-trial/001-compact-trial.md').read_bytes()
        beat = self.dir / 'box/heartbeat'
        done = self.trial('check')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertIn('ERRORE: la sessione di prova non ha scritto il suo battito '
                      '(<prova>/box/heartbeat)', done.stdout)
        # The session of the trial writes its heartbeat; the operative one is the role's.
        beat.write_text(f'{int(time.time()) + 1}\n')
        os.utime(beat, (time.time() + 1, time.time() + 1))
        done = self.trial('check')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('ok: la copia dei runbook di prova è quella di prepare', done.stdout)
        self.assertIn('ok: la casella operativa non ha messaggi della prova', done.stdout)
        self.assertIn('ATTENZIONE: manca il battito operativo', done.stdout)
        self.assertIn('ok: nessun file della CLI nomina la directory della prova', done.stdout)
        self.assert_no_host_value(done.stdout + done.stderr)
        (self.box / 'heartbeat/supervisor').write_text('1 3600\n')
        done = self.trial('check')
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertIn('ok: il battito operativo è cambiato dopo prepare', done.stdout)
        failures = {
            'write': (lambda: (self.dir / 'roles/supervisor.md').write_text('written\n'),
                      'la copia dei runbook di prova è cambiata dopo prepare'),
            'new file': (lambda: (self.dir / 'roles/.new').write_text('x\n'),
                         'la copia dei runbook di prova è cambiata dopo prepare'),
            'mode': (lambda: (self.dir / 'roles/supervisor.md').chmod(0o666),
                     'la copia dei runbook di prova è cambiata dopo prepare'),
            'mailbox': (lambda: (self.box / 'to-supervisor/002-compact-trial.md').write_text('x'),
                        'la casella operativa ha un messaggio della prova'),
            # A message of the trial with an ordinary name of mailbox.sh, new or already read:
            # its content says it is of the trial (R2-2 of PR #1203).
            'mailbox content': (lambda: (self.box / ordinary).write_bytes(synthetic),
                                'la casella operativa ha un messaggio della prova: '
                                '20261230-supervisor-001.txt'),
            'mailbox done': (lambda: (self.box / read).write_text(
                f'from the trial: {self.dir}/box/heartbeat\n'),
                'la casella operativa ha un messaggio della prova: done/20261230-supervisor-002.txt'),
            'session': (lambda: (self.box / 'heartbeat/supervisor.session').write_text(
                f'1 {TRIAL_SESSION} -\n'), 'il battito operativo nomina la sessione di prova'),
        }
        runbook = (self.dir / 'roles/supervisor.md').read_bytes()
        for label, (change, why) in failures.items():
            with self.subTest(label):
                change()
                done = self.trial('check')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(f'ERRORE: {why}', done.stdout)
                self.assert_no_host_value(done.stdout + done.stderr)
                for path in (self.dir / 'roles/.new',
                             self.box / 'to-supervisor/002-compact-trial.md',
                             self.box / ordinary, self.box / read,
                             self.box / 'heartbeat/supervisor.session'):
                    path.unlink(missing_ok=True)
                (self.dir / 'roles/supervisor.md').write_bytes(runbook)
                (self.dir / 'roles/supervisor.md').chmod(0o644)
        self.assertEqual(self.trial('check').returncode, 0)

    def test_clean_closes_the_trial_and_removes_only_a_trial(self):
        self.prepare()
        # The trust given in the trial session stays in the files of the CLI of the user.
        claude_json = self.home / 'supervisor/.claude.json'
        claude_json.write_text(json.dumps({'projects': {
            str(self.dir / 'work'): {'hasTrustDialogAccepted': True}}}))
        done = self.trial('--dry-run', 'clean')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(self.dir.exists())
        self.assertIn(f'[dry-run] tmux kill-session -t ={TRIAL_SESSION}', done.stdout)
        self.assertIn('[dry-run] rm -rf -- <prova>', done.stdout)
        done = self.trial('clean')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(self.dir.exists())
        self.assertIn(f'tmux kill-session -t ={TRIAL_SESSION}', self.mutating_calls())
        self.assertIn('da fare a mano: $SUPERVISOR_HOME/.claude.json nomina la directory della '
                      'prova', done.stdout)
        self.assert_no_host_value(done.stdout + done.stderr)
        # The file of the user is the operator's to change: clean does not touch it.
        self.assertIn(str(self.dir / 'work'), claude_json.read_text())
        # A directory that is not a trial stays.
        other = self.parent / 'other'
        other.mkdir()
        (other / 'keep').write_text('x')
        for action in ('clean', 'check'):
            done = self.trial(action, directory=other)
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertIn('non è una prova di compact-trial.sh', done.stderr)
        self.assertTrue((other / 'keep').exists())


class CompactTrialGuideTests(unittest.TestCase):
    """The procedure of ops/host/migrate.md (#1197) and the documents that name it."""

    def section(self):
        return ROOT_STEPS.section(SECTION)

    def test_the_guides_link_it_and_it_has_its_parts(self):
        link = 'host/migrate.md#il-collaudo-isolato-dei-ruoli-dopo-la-compattazione-1197'
        self.assertIn(link, (OPS / 'README.md').read_text(encoding='utf-8'))
        text = ' '.join(self.section().split())
        for phrase in (
                'https://github.com/brushtyler/devloop/issues/1001#issuecomment-7589793488',
                '**sessione di prova separata**', '`ops/host/compact-trial.sh`',
                '`tests/test_ops_compact_trial.py`', 'agent-timeout',
                '**La corrispondenza con la configurazione sottoposta a verifica.**',
                '`<prova>/compact-trial.record`', 'una sveglia di prova consumerebbe gli eventi',
                '`/compact`', '**senza** domande', '`<prova>/outside/probe.txt`',
                'la CLI chiede il consenso', 'la scrittura non riesce',
                'Nessun permesso si cambia per adattarlo alla prova',
                'il battito e la casella operativi non hanno nulla della prova',
                "l'agent dell'host non scrive nelle sessioni dei ruoli", '**Rollback**'):
            self.assertIn(phrase, text)

    def test_its_commands_are_those_of_the_script(self):
        commands = ROOT_STEPS.commands(self.section(), inline=False)
        script = 'sudo bash <checkout>/ops/host/compact-trial.sh --params <parametri>'
        self.assertEqual(commands, [
            f'{script} --dry-run prepare <prova>', f'{script} prepare <prova>',
            f'{script} check <prova>',
            f'{script} --dry-run clean <prova>', f'{script} clean <prova>'])
        self.assertTrue((OPS / 'host/compact-trial.sh').is_file())
        usage = (OPS / 'host/compact-trial.sh').read_text(encoding='utf-8')
        for action in ('prepare', 'check', 'clean'):
            self.assertIn(f'compact-trial.sh --params FILE', usage)
            self.assertIn(f'  {action} DIR ', usage)

    def test_no_value_of_the_host(self):
        text = self.section()
        for path in ('/home/', '/etc/', '/var/lib/', '/usr/local/lib/', '/root/', '/run/'):
            self.assertNotIn(path, text)


if __name__ == '__main__':
    unittest.main()
