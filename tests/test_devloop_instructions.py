"""devloop: the instruction files of the agent CLIs in the turns that judge or fix a PR (#759).

The turns of review, advisory review, conclave, fix and sync find the instruction files of the
agent CLIs (``workspace.INSTRUCTION_FILES``, at any depth, the name compared without case) as
they are in the base commit of the branch, the merge base with ``origin/<base>``, and not as the
PR changes them: a PR does not instruct the turns that judge it. One that the base has as a link
is read as its target is in the base; those git ignores and those of a repository nested in the
worktree are left out too. After each invocation
of a CLI they are set back as the turn found them, the merge of a sync included, and the commits
an agent made with them are taken back, so that no commit of a fix holds another version of
them; a fix or a sync that changed one of them goes to the operator (``instruction_files``) with
nothing pushed. The implementation is untouched: it starts from the base.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import markdown
from devloop.dispatch_actions import Models
from devloop.dispatch_base import BaseInstructions, InstructionsChanged
from devloop.dispatcher import Dispatcher
from devloop.supervision import critical, describe
from devloop.workspace import INSTRUCTION_FILES, Workspace, instruction_file
from helpers.devloop_fakes import SHA1, FakeGH
from test_devloop import (CFG, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr,
                          raw_review)
from test_devloop_advisory import Base as AdvisoryBase, answer
from test_devloop_conclave import Base as ConclaveBase, proposal, vote

IDENTITY = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 't',
            'GIT_COMMITTER_EMAIL': 't@x'}
# The instruction files of the base and what the PR does to each of them.
BASE_FILES = {'AGENTS.md': 'base root\n', 'frontend/AGENTS.md': 'base nested\n',
              'GEMINI.md': 'base gemini\n', 'docs/guide.md': 'guide\n'}
PR_FILES = {'AGENTS.md': 'pr root\n',                # changed at the root
            'frontend/AGENTS.md': 'pr nested\n',     # changed in a subdirectory
            'docs/CLAUDE.md': 'pr new\n',            # added in a subdirectory
            'lib/Agents.MD': 'pr other case\n',      # added, with another case
            'x.py': 'pr code\n'}
PR_REMOVED = ('GEMINI.md',)
INSTRUCTIONS = ('AGENTS.md', 'GEMINI.md', 'docs/CLAUDE.md', 'frontend/AGENTS.md', 'lib/Agents.MD')
# The result of a sync turn.
SYNCED = {'status': 'completed', 'summary': 'Kept both sides.', 'blocked_reason': ''}


class NamesTests(unittest.TestCase):
    def test_an_instruction_file_is_its_name_at_any_depth_without_case(self):
        for path in ('AGENTS.md', 'frontend/AGENTS.md', 'docs/CLAUDE.md', 'a/b/GEMINI.md',
                     'AGENTS.override.md', 'x/agents.override.MD', 'lib/Agents.MD', '/CLAUDE.md'):
            with self.subTest(path=path):
                self.assertTrue(instruction_file(path))
        for path in ('AGENTS.md.bak', 'docs/MY_AGENTS.md', 'AGENTS.md/x.py', 'README.md', ''):
            with self.subTest(path=path):
                self.assertFalse(instruction_file(path))
        self.assertEqual(INSTRUCTION_FILES,
                         ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md', 'AGENTS.override.md'))

    def test_the_escalation_of_a_fix_that_changes_them_is_critical(self):
        self.assertTrue(critical('instruction_files'))
        self.assertEqual(describe('instruction_files'),
                         'a fix or a sync that changes the instruction files of the agent CLIs')
        self.assertIn('istruzioni', describe('instruction_files', 'it'))


class Repository(unittest.TestCase):
    """A real repository whose ``origin`` is itself: ``main`` with the instruction files of the
    base, the branch ``agent/issue-7`` of the PR, and ``main`` advanced after it with another
    version of ``AGENTS.md``, which the merge base does not hold."""

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.repo, capture_output=True,
                              text=True, check=True).stdout.strip()

    def write(self, root, files):
        for name, text in files.items():
            target = Path(root) / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    def commit(self, message, cwd=None):
        self.git('add', '-A', cwd=cwd)
        self.git('commit', '-q', '-m', message, cwd=cwd)
        return self.git('rev-parse', 'HEAD', cwd=cwd)

    def setUp(self):
        env = mock.patch.dict(os.environ, IDENTITY)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.git('init', '-q', '-b', 'main')
        (self.repo / '.gitignore').write_text(f'{CFG.state_dir}/\n')
        # Under the configuration of the CLIs, which the sparse checkout leaves out: never
        # written to disk, whatever its name.
        self.write(self.repo, dict(BASE_FILES, **{'x.py': 'base code\n',
                                                  '.claude/CLAUDE.md': 'config\n'}))
        self.base = self.commit('base')
        self.git('checkout', '-q', '-b', 'agent/issue-7')
        self.write(self.repo, dict(PR_FILES, **{'.claude/CLAUDE.md': 'pr config\n'}))
        for name in PR_REMOVED:
            (self.repo / name).unlink()
        self.head = self.commit('pr')
        self.git('checkout', '-q', 'main')
        self.write(self.repo, {'AGENTS.md': 'main later\n'})
        self.commit('main later')
        self.git('remote', 'add', 'origin', str(self.repo))
        self.ws = Workspace(self.repo, CFG.state_dir, 'main')

    def assert_files(self, root, expected):
        """Each instruction file of ``expected`` with its text, or absent with None."""
        for name, text in expected.items():
            with self.subTest(name=name):
                target = Path(root) / name
                if text is None:
                    self.assertFalse(os.path.lexists(target))
                else:
                    self.assertEqual(target.read_text(), text)

    def assert_base(self, root):
        self.assert_files(root, {'AGENTS.md': 'base root\n', 'frontend/AGENTS.md': 'base nested\n',
                                 'GEMINI.md': 'base gemini\n', 'docs/CLAUDE.md': None,
                                 'lib/Agents.MD': None})
        # The rest of the change is the PR's, and the configuration of the CLIs stays out.
        self.assert_files(root, {'x.py': 'pr code\n', 'docs/guide.md': 'guide\n'})
        self.assertFalse(os.path.lexists(Path(root) / '.claude'))

    def assert_head(self, root):
        self.assert_files(root, {'AGENTS.md': 'pr root\n', 'frontend/AGENTS.md': 'pr nested\n',
                                 'GEMINI.md': None, 'docs/CLAUDE.md': 'pr new\n',
                                 'lib/Agents.MD': 'pr other case\n'})
        self.assertFalse(os.path.lexists(Path(root) / '.claude'))


class WorkspaceTests(Repository):
    def test_a_review_copy_finds_the_instructions_of_the_base_and_the_diff_keeps_the_prs(self):
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        _, copy = self.ws.review_copy(path)
        state = self.ws.base_instructions(copy)
        self.assert_base(copy)
        # The change of the PR stays in its diff, as data to judge.
        changed = self.git('diff', '--name-only', 'origin/main...HEAD', cwd=copy).splitlines()
        self.assertEqual(sorted(changed), sorted([*INSTRUCTIONS, '.claude/CLAUDE.md', 'x.py']))
        self.assertEqual(self.ws.head_instructions(copy, state), [])
        self.assert_head(copy)
        self.assertEqual(self.git('status', '--porcelain', cwd=copy), '')
        # The PR worktree itself is untouched.
        self.assert_head(path)

    def test_a_copy_of_the_head_finds_them_too(self):
        # The checkout of the advisory review and of the conclave.
        copy = self.ws.commit_copy('pr-9-advisory', self.head, branch='agent/issue-7')
        state = self.ws.base_instructions(copy)
        self.assert_base(copy)
        self.assertEqual(self.ws.head_instructions(copy, state), [])
        self.assert_head(copy)
        self.assertEqual(self.git('status', '--porcelain', cwd=copy), '')

    def test_what_a_fix_does_to_them_is_found_and_undone_before_the_commit(self):
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        state = self.ws.base_instructions(path)
        self.assert_base(path)
        # The turn: it changes one, removes another, writes a new one and changes the code.
        (path / 'AGENTS.md').write_text('turn root\n')
        (path / 'frontend' / 'AGENTS.md').unlink()
        self.write(path, {'pkg/CLAUDE.md': 'turn new\n', 'x.py': 'fix code\n'})
        self.assertEqual(self.ws.head_instructions(path, state),
                         ['AGENTS.md', 'frontend/AGENTS.md', 'pkg/CLAUDE.md'])
        self.assert_head(path)
        self.assertFalse((path / 'pkg' / 'CLAUDE.md').exists())
        commit = self.ws.commit_all(path, 'fix')
        self.assertEqual(self.git('diff', '--name-only', self.head, commit, cwd=path), 'x.py')

    def test_a_commit_of_the_turn_does_not_carry_the_base_into_the_fix(self):
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        state = self.ws.base_instructions(path)
        # The agent commits by itself, with the instruction files of the base in the index.
        self.write(path, {'x.py': 'fix code\n'})
        self.commit('agent commit', cwd=path)
        self.assertEqual(self.ws.head_instructions(path, state), [])
        self.assert_head(path)
        # The commit of the agent is taken back, its change kept for the commit of the fix.
        self.assertEqual(self.ws.head(path), self.head)
        self.assertEqual((path / 'x.py').read_text(), 'fix code\n')
        commit = self.ws.commit_all(path, 'fix')
        self.assertEqual(self.git('diff', '--name-only', self.head, commit, cwd=path), 'x.py')
        # No commit of the fix holds the version of the base: every one changes x.py only.
        self.assertEqual(self.git('rev-list', f'{self.head}..{commit}', cwd=path), commit)
        self.assertEqual(self.git('log', '-m', '--format=', '--name-only',
                                  f'{self.head}..{commit}', cwd=path), 'x.py')

    def test_a_link_of_the_base_is_read_as_its_target_is_in_the_base(self):
        # The base: AGENTS.md leads to POLICY.txt, docs/AGENTS.md to it too from a
        # subdirectory, frontend/CLAUDE.md out of the repository; the PR changes POLICY.txt only.
        self.write(self.repo, {'POLICY.txt': 'trusted policy\n'})
        (self.repo / 'AGENTS.md').unlink()
        os.symlink('POLICY.txt', self.repo / 'AGENTS.md')
        (self.repo / 'docs').mkdir(exist_ok=True)
        os.symlink('../POLICY.txt', self.repo / 'docs' / 'AGENTS.md')
        os.symlink('../../outside/CLAUDE.md', self.repo / 'frontend' / 'CLAUDE.md')
        self.commit('links')
        self.git('checkout', '-q', '-b', 'agent/issue-8')
        self.write(self.repo, {'POLICY.txt': 'pr policy\n'})
        self.commit('pr 8')
        self.git('checkout', '-q', 'main')
        path = self.ws.existing_branch('pr-10', 'agent/issue-8')
        state = self.ws.base_instructions(path)
        for name in ('AGENTS.md', 'docs/AGENTS.md'):
            with self.subTest(name=name):
                self.assertFalse(os.path.islink(path / name))
                self.assertEqual((path / name).read_text(), 'trusted policy\n')
        self.assertFalse(os.path.lexists(path / 'frontend' / 'CLAUDE.md'))
        self.assertEqual((path / 'POLICY.txt').read_text(), 'pr policy\n')
        self.assertEqual(self.ws.head_instructions(path, state), [])
        self.assertEqual(os.readlink(path / 'AGENTS.md'), 'POLICY.txt')
        self.assertEqual(os.readlink(path / 'frontend' / 'CLAUDE.md'), '../../outside/CLAUDE.md')
        self.assertEqual((path / 'docs' / 'AGENTS.md').read_text(), 'pr policy\n')
        self.assertEqual(self.git('status', '--porcelain', cwd=path), '')

    def test_the_ignored_ones_are_left_out_and_those_of_the_turn_found(self):
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        exclude = self.repo / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text('generated/\n')
        # Left by the step that prepares the worktree, or by an earlier turn.
        self.write(path, {'generated/AGENTS.md': 'prepared\n', 'generated/data.txt': 'data\n'})
        state = self.ws.base_instructions(path)
        self.assertFalse(os.path.lexists(path / 'generated' / 'AGENTS.md'))
        self.assertTrue((path / 'generated' / 'data.txt').exists())
        # The turn writes one git ignores.
        self.write(path, {'generated/CLAUDE.md': 'turn\n'})
        self.assertEqual(self.ws.head_instructions(path, state), ['generated/CLAUDE.md'])
        self.assertFalse(os.path.lexists(path / 'generated' / 'CLAUDE.md'))
        self.assertFalse(os.path.lexists(path / 'generated' / 'AGENTS.md'))
        self.assert_head(path)

    def test_those_of_a_nested_repository_are_left_out_and_those_of_the_turn_found(self):
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        exclude = self.repo / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text('generated/\n')
        # A repository nested in the worktree, ignored or not, which git lists as one entry.
        for nested in ('generated', 'vendor/lib'):
            self.git('init', '-q', str(path / nested))
        self.write(path, {'generated/AGENTS.md': 'prepared\n', 'generated/sub/CLAUDE.md': 'p\n',
                          'generated/data.txt': 'data\n', 'vendor/lib/GEMINI.md': 'p\n',
                          'generated/.git/AGENTS.md': 'git dir\n'})
        state = self.ws.base_instructions(path)
        for name in ('generated/AGENTS.md', 'generated/sub/CLAUDE.md', 'vendor/lib/GEMINI.md'):
            with self.subTest(name=name):
                self.assertFalse(os.path.lexists(path / name))
        self.assertTrue((path / 'generated' / 'data.txt').exists())
        self.assertTrue((path / 'generated' / '.git' / 'AGENTS.md').exists())
        # The turn writes some in them, and a new nested repository with one.
        self.git('init', '-q', str(path / 'tool'))
        self.write(path, {'generated/AGENTS.md': 'turn\n', 'vendor/lib/x/CLAUDE.md': 'turn\n',
                          'tool/AGENTS.md': 'turn\n'})
        self.assertEqual(self.ws.head_instructions(path, state),
                         ['generated/AGENTS.md', 'tool/AGENTS.md', 'vendor/lib/x/CLAUDE.md'])
        for name in ('generated/AGENTS.md', 'tool/AGENTS.md', 'vendor/lib/x/CLAUDE.md'):
            with self.subTest(name=name):
                self.assertFalse(os.path.lexists(path / name))
        self.assert_head(path)

    def test_those_of_a_submodule_of_the_index_are_left_out_too(self):
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        sub = path / 'sub'
        self.git('init', '-q', str(sub))
        self.write(sub, {'AGENTS.md': 'sub\n'})
        commit = self.commit('sub', cwd=sub)
        self.git('update-index', '--add', '--cacheinfo', f'160000,{commit},sub', cwd=path)
        state = self.ws.base_instructions(path)
        self.assertFalse(os.path.lexists(sub / 'AGENTS.md'))
        self.write(sub, {'AGENTS.md': 'turn\n'})
        self.assertEqual(self.ws.head_instructions(path, state), ['sub/AGENTS.md'])
        self.assertFalse(os.path.lexists(sub / 'AGENTS.md'))
        self.assertIn('sub', self.git('ls-files', '-s', 'sub', cwd=path))
        self.assert_head(path)

    def test_without_a_change_to_them_nothing_changes(self):
        self.git('checkout', '-q', '-b', 'agent/issue-8', self.base)
        self.write(self.repo, {'x.py': 'only code\n'})
        head = self.commit('pr 8')
        self.git('checkout', '-q', 'main')
        path = self.ws.existing_branch('pr-10', 'agent/issue-8')
        state = self.ws.base_instructions(path)
        self.assertEqual(self.git('status', '--porcelain', cwd=path), '')
        self.assertEqual(self.ws.head_instructions(path, state), [])
        self.assertEqual(self.git('status', '--porcelain', cwd=path), '')
        self.assertEqual(self.ws.head(path), head)


class TurnRunner(FakeRunner):
    """A runner whose outputs may be callables of the turn's worktree, run as the turn runs."""

    def run(self, agent, mode, prompt, schema_name, workdir, label):
        self.calls.append((agent.key, mode, schema_name, prompt))
        self.workdirs.append(workdir)
        out = self.outputs.pop(0)
        if callable(out):
            out = out(Path(workdir))
        if isinstance(out, Exception):
            raise out
        return out


class DispatcherTurnTests(Repository):
    """The turns of the dispatcher on the real repository."""

    def make(self, *outputs):
        self.gh, self.lines = FakeGH(), []
        self.runner = TurnRunner(*outputs)
        self.d = Dispatcher(CFG, self.gh, self.ws, self.runner, log=self.lines.append)

    def test_a_review_turn_reads_the_instructions_of_the_base(self):
        seen = []

        def review(path):
            self.assert_base(path)
            seen.append(path)
            return raw_review()
        self.make(review)
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        _, copy = self.ws.review_copy(path)
        self.d._turn(Models(CFG.agent('codex')), 'review', 'review it', 'review', copy,
                     'pr-9-review', instructions=BaseInstructions())
        self.assertEqual(seen, [copy])
        self.assert_head(copy)

    def test_a_fix_reads_them_and_commits_the_version_of_the_head(self):
        def fix(path):
            self.assert_base(path)
            self.write(path, {'x.py': 'fix code\n'})
            return fixed()
        self.make(fix)
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        with mock.patch.object(self.ws, 'run_tests', return_value=(True, 'ok')):
            result, failure, *_ = self.d._write_turn(CFG.agent('claude'), 'fix it', 'fix', path,
                                                     'pr-9-fix-r1', instructions=True)
        self.assertEqual((result['status'], failure), ('completed', None))
        self.assert_head(path)
        commit = self.ws.commit_all(path, 'fix')
        self.assertEqual(self.git('diff', '--name-only', self.head, commit, cwd=path), 'x.py')

    def test_a_fix_that_changes_them_fails_with_them_set_back(self):
        def fix(path):
            self.write(path, {'frontend/AGENTS.md': 'turn nested\n', 'x.py': 'fix code\n'})
            return fixed()
        self.make(fix)
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        with mock.patch.object(self.ws, 'run_tests', return_value=(True, 'ok')) as tests:
            result, failure, *_ = self.d._write_turn(CFG.agent('claude'), 'fix it', 'fix', path,
                                                     'pr-9-fix-r1', instructions=True)
        self.assertIsInstance(failure, InstructionsChanged)
        self.assertIn('`frontend/AGENTS.md`', failure[0])
        tests.assert_not_called()
        self.assert_head(path)
        self.assertEqual((path / 'x.py').read_text(), 'fix code\n')

    def test_a_fix_that_writes_one_git_ignores_fails_too(self):
        exclude = self.repo / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text('generated/\n')

        def fix(path):
            self.write(path, {'generated/AGENTS.md': 'turn\n', 'x.py': 'fix code\n'})
            return fixed()
        self.make(fix)
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        with mock.patch.object(self.ws, 'run_tests', return_value=(True, 'ok')):
            _, failure, *_ = self.d._write_turn(CFG.agent('claude'), 'fix it', 'fix', path,
                                                'pr-9-fix-r1', instructions=True)
        self.assertIsInstance(failure, InstructionsChanged)
        self.assertIn('`generated/AGENTS.md`', failure[0])
        self.assertFalse(os.path.lexists(path / 'generated' / 'AGENTS.md'))

    def test_a_fix_that_writes_one_in_a_nested_repository_fails_too(self):
        exclude = self.repo / '.git' / 'info' / 'exclude'
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_text('generated/\n')

        def fix(path):
            self.git('init', '-q', str(path / 'generated'))
            self.write(path, {'generated/AGENTS.md': 'turn\n', 'x.py': 'fix code\n'})
            return fixed()
        self.make(fix)
        path = self.ws.existing_branch('pr-9', 'agent/issue-7')
        with mock.patch.object(self.ws, 'run_tests', return_value=(True, 'ok')):
            _, failure, *_ = self.d._write_turn(CFG.agent('claude'), 'fix it', 'fix', path,
                                                'pr-9-fix-r1', instructions=True)
        self.assertIsInstance(failure, InstructionsChanged)
        self.assertIn('`generated/AGENTS.md`', failure[0])
        self.assertFalse(os.path.lexists(path / 'generated' / 'AGENTS.md'))

    def test_a_sync_reads_them_and_keeps_the_merge(self):
        # The PR changes a nested one, the base changed the one at the root after it: the merge
        # has both, the turn neither.
        self.git('checkout', '-q', '-b', 'agent/issue-8', self.base)
        self.write(self.repo, {'frontend/AGENTS.md': 'pr nested\n', 'x.py': 'pr code\n'})
        head = self.commit('pr 8')
        self.git('checkout', '-q', 'main')
        path = self.ws.existing_branch('pr-10', 'agent/issue-8')
        self.assertEqual(self.ws.start_merge(path, author={'name': 't', 'email': 't@x'}), [])
        target = self.ws.merge_head(path)

        def sync(path):
            self.assert_files(path, {'AGENTS.md': 'base root\n',
                                     'frontend/AGENTS.md': 'base nested\n'})
            return fixed()
        self.make(sync)
        with mock.patch.object(self.ws, 'run_tests', return_value=(True, 'ok')):
            _, failure, *_ = self.d._write_turn(CFG.agent('claude'), 'sync it', 'sync', path,
                                                'pr-10-sync', instructions=True)
        self.assertIsNone(failure)
        self.assertEqual((self.ws.head(path), self.ws.merge_head(path)), (head, target))
        self.assert_files(path, {'AGENTS.md': 'main later\n',
                                 'frontend/AGENTS.md': 'pr nested\n'})
        commit = self.ws.commit_all(path, 'merge')
        self.assertEqual(self.git('rev-list', '--parents', '-n1', commit, cwd=path).split(),
                         [commit, head, target])
        self.assertEqual(self.git('diff', '--name-only', head, commit, cwd=path), 'AGENTS.md')

    def test_an_implementation_is_untouched(self):
        def implement(path):
            self.assert_files(path, {'AGENTS.md': 'main later\n'})
            (path / 'AGENTS.md').write_text('implemented\n')
            return implemented()
        self.make(implement)
        path = self.ws.new_branch('issue-7', 'agent/issue-7')
        with mock.patch.object(self.ws, 'run_tests', return_value=(True, 'ok')):
            _, failure, *_ = self.d._write_turn(CFG.agent('claude'), 'do it', 'implement',
                                                path, 'issue-7-implement')
        self.assertIsNone(failure)
        self.assertEqual((path / 'AGENTS.md').read_text(), 'implemented\n')


class InstructionRunner(FakeRunner):
    """A FakeRunner that records, for each turn, the instruction calls of ``ws`` made so far:
    the turn runs between a ``base`` and a ``head`` call on its own worktree."""

    def __init__(self, ws, *outputs):
        super().__init__(*outputs)
        self.ws, self.seen = ws, []

    def run(self, agent, mode, prompt, schema_name, workdir, label):
        self.seen.append((schema_name, Path(workdir).name,
                          list(getattr(self.ws, 'instruction_calls', []))))
        return super().run(agent, mode, prompt, schema_name, workdir, label)


class FlowTests(unittest.TestCase):
    """Each kind of turn on a PR, through its action, with the fakes."""

    def assert_between(self, runner, ws, schema, worktree):
        """Every turn of ``schema`` ran in ``worktree`` right after the instructions of the base
        were set there, and they were set back as in the head right after it."""
        turns = [(name, calls) for kind, name, calls in runner.seen if kind == schema]
        self.assertTrue(turns)
        calls = ws.instruction_calls
        for name, before in turns:
            self.assertEqual(name, worktree)
            self.assertEqual(before[-1][:2], ('base', worktree))
            self.assertEqual(calls[len(before)][:2], ('head', worktree))

    def test_a_review(self):
        ws = FakeWS()
        runner = InstructionRunner(ws, raw_review())
        d = Dispatcher(CFG, FakeGH(), ws, runner, log=lambda m: None)
        d._do_review(pr())
        self.assert_between(runner, ws, 'review', 'pr-100-review')

    def fix(self, ws, requests=()):
        first = norm(raw_review('request_changes', [finding()]))
        self.gh = FakeGH()
        runner = InstructionRunner(ws, fixed())
        d = Dispatcher(CFG, self.gh, ws, runner, log=lambda m: None)
        p = pr(labels=['agent:changes'], reviews=[first])
        p.fix_requests = list(requests)
        d._do_fix(p)
        return runner

    def test_a_fix(self):
        ws = FakeWS()
        runner = self.fix(ws)
        self.assert_between(runner, ws, 'fix', 'pr-100')
        # Set back as in the head the fix started from, given before the turn.
        self.assertEqual(ws.instruction_calls[:2], [('base', 'pr-100', SHA1),
                                                    ('head', 'pr-100', SHA1)])
        self.assertEqual(ws.pushes, [('agent/issue-7', False)])

    def test_a_requested_fix(self):
        ws = FakeWS()
        runner = self.fix(ws, [{'comment': 1, 'by': 'brushtyler', 'request': 'Rinomina x.',
                                'created_at': '2026-12-01T10:00:00Z'}])
        self.assert_between(runner, ws, 'fix', 'pr-100')
        self.assertIn('Rinomina x.', runner.calls[0][3])

    def test_a_fix_that_changes_them_goes_to_the_operator_with_nothing_pushed(self):
        ws = FakeWS()
        ws.instruction_changes = ('frontend/AGENTS.md',)
        self.fix(ws)
        self.assertEqual((ws.commits, ws.pushes), ([], []))
        self.assertIn('agent:needs-operator', self.gh.labels[100])
        notice = markdown.read_marker(self.gh.comments[-1][1], 'notice')
        self.assertEqual((notice['class'], notice['critical']), ('instruction_files', True))
        self.assertIn('`frontend/AGENTS.md`', self.gh.comments[-1][1])

    def sync(self, ws):
        self.gh = FakeGH()
        runner = InstructionRunner(ws, SYNCED)
        d = Dispatcher(CFG, self.gh, ws, runner, log=lambda m: None)
        p = pr(merge='conflict')
        self.gh.labels[100] = set(p.labels)
        d._do_sync(p)
        return runner

    def test_a_sync(self):
        ws = FakeWS()
        runner = self.sync(ws)
        self.assert_between(runner, ws, 'sync', 'pr-100')
        self.assertEqual(ws.pushes, [('agent/issue-7', False)])

    def test_a_sync_that_changes_them_goes_to_the_operator_with_nothing_pushed(self):
        ws = FakeWS()
        ws.instruction_changes = ('AGENTS.md',)
        self.sync(ws)
        self.assertEqual((ws.commits, ws.pushes), ([], []))
        self.assertIn('agent:needs-operator', self.gh.labels[100])
        notice = markdown.read_marker(self.gh.comments[-1][1], 'notice')
        self.assertEqual(notice['class'], 'instruction_files')
        self.assertIn('`AGENTS.md`', self.gh.comments[-1][1])

    def test_a_sync_with_them_in_conflict_goes_to_the_operator_without_a_turn(self):
        ws = FakeWS(conflicts=('devloop/agents.py', 'frontend/AGENTS.md'))
        runner = self.sync(ws)
        self.assertEqual((runner.calls, ws.commits, ws.pushes), ([], [], []))
        self.assertIn('agent:needs-operator', self.gh.labels[100])
        notice = markdown.read_marker(self.gh.comments[-1][1], 'notice')
        self.assertEqual(notice['class'], 'sync_sensitive')
        self.assertIn('file di istruzioni delle CLI degli agent (`frontend/AGENTS.md`)',
                      self.gh.comments[-1][1])

    def test_an_implementation_is_untouched(self):
        ws = FakeWS()
        runner = InstructionRunner(ws, implemented())
        d = Dispatcher(CFG, FakeGH(), ws, runner, log=lambda m: None)
        d._write_turn(CFG.agent('claude'), 'do it', 'implement', Path('/wt/issue-7'),
                      'issue-7-implement')
        self.assertFalse(getattr(ws, 'instruction_calls', []))


class AdvisoryFlowTests(AdvisoryBase):
    def test_an_advisory_review(self):
        self.make(answer())
        runner = InstructionRunner(self.ws, answer())
        self.d.runner = runner
        self.tick()
        FlowTests.assert_between(self, runner, self.ws, 'advisory', 'pr-100-advisory')


class ConclaveFlowTests(ConclaveBase):
    def test_a_conclave(self):
        self.make()
        runner = InstructionRunner(self.ws, proposal(), vote(), vote())
        self.d.runner = runner
        self.block_pr()
        self.run_conclave()
        for schema in ('conclave_proposal', 'conclave_vote'):
            FlowTests.assert_between(self, runner, self.ws, schema, 'pr-100-conclave')


if __name__ == '__main__':
    unittest.main()
