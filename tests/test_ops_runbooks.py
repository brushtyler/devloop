"""The persistent instructions and the runbooks of the roles (#1030, split from tests/test_ops.py,
#977): install_role_instructions of ops/lib.sh (#949), the block of the role in the files of
instructions of the CLIs with the hook after a compaction, and the runbooks of the roles (#531)
with the documents and the sections of ops/host/migrate.md that cite them.

The shared constants and functions are in ``tests/helpers/ops.py``, and
``tests/test_ops_inventory.py`` checks that no test method of ``ops/`` is lost or added.
"""
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import doc_contracts as docs
from helpers.ops import BASH, ME, OPS, ROLE_RUNBOOKS, ROOT
import test_ops_migrate_guides

# The sections and the commands of ops/host/migrate.md, with the helpers of RootStepsGuideTests
# (tests/test_ops_migrate_guides.py): an instance, since a TestCase class in this module would
# run here too.
ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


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
                     'devloop [--project NOME] role switch supervisor [--cli claude|codex]',
                     '[--model MODELLO] [--effort EFFORT] [--provider FORNITORE] [--dry-run]'):
            self.assertIn(line, help_text, f'attesa in devloop-command: {line!r}')
        for gone in ('role disable coordinator', 'role enable coordinator',
                     'stop supervisor|coordinator', 'switch supervisor|coordinator'):
            self.assertNotIn(gone, help_text, f'non attesa in devloop-command: {gone!r}')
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
