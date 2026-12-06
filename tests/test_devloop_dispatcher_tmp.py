"""devloop: the dispatcher's temporary files are in ``state_dir``, not in ``/tmp`` (#787).

On the host ``/tmp`` is a tmpfs that the agents' caches can fill. The commit of a turn that
succeeded copied the index of the worktree to a temporary directory of ``/tmp``, and an
``ENOSPC`` there lost the turn's work. The copy, and the index of a three-way merge, now go to
``<state_dir>/dispatcher-tmp``: these tests simulate a full ``/tmp`` and check that the commit
and the merge do not need it.
"""

import errno
import os
import stat
import subprocess
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

from devloop.workspace import Workspace

IDENTITY = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@x', 'GIT_COMMITTER_NAME': 't',
            'GIT_COMMITTER_EMAIL': 't@x'}
AUTHOR = {'name': 'Bot', 'email': 'bot@example.com'}


@contextmanager
def system_tmp_full(system):
    """The system's temporary directory full: ``system`` stands for it (``tempfile.tempdir``),
    and every temporary file or directory made there (``dir`` not given, or under ``system``)
    fails with ``ENOSPC``, as on the host on 2026-12-02; those made elsewhere are made. Yields
    the list of the refused attempts."""
    system = os.path.realpath(system)
    real_mkdtemp, real_mkstemp = tempfile.mkdtemp, tempfile.mkstemp
    refused = []

    def in_system(dir):
        where = os.path.realpath(dir if dir is not None else system)
        return where == system or where.startswith(system + os.sep)

    def full(real):
        def make(suffix=None, prefix=None, dir=None, *args, **kwargs):
            if in_system(dir):
                refused.append(dir)
                raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
            return real(suffix, prefix, dir, *args, **kwargs)
        return make

    with mock.patch.object(tempfile, 'tempdir', system), \
            mock.patch.object(tempfile, 'mkdtemp', full(real_mkdtemp)), \
            mock.patch.object(tempfile, 'mkstemp', full(real_mkstemp)):
        yield refused


class DispatcherTmpTests(unittest.TestCase):
    def setUp(self):
        env = mock.patch.dict(os.environ, IDENTITY)
        env.start()
        self.addCleanup(env.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        # The system's temporary directory of the tests (system_tmp_full), apart from the
        # repository and its state_dir.
        self.system = Path(tmp.name) / 'system-tmp'
        self.system.mkdir()
        self.repo = Path(tmp.name) / 'repo'
        self.repo.mkdir()
        self.git('init', '-q', '-b', 'main')
        (self.repo / '.gitignore').write_text('.state/\n')
        (self.repo / 'a.txt').write_text('a\nb\nc\nd\ne\nf\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'init')
        self.ws = Workspace(self.repo, '.state', 'main')
        self.tmp = self.repo / '.state' / 'dispatcher-tmp'

    def git(self, *args, input=None):
        return subprocess.run(['git', *args], cwd=self.repo, check=True, capture_output=True,
                              input=input).stdout

    def assert_left_clean(self):
        """``dispatcher-tmp`` exists, the dispatcher's only (700), and nothing is left in it but
        the ``.gitignore`` that keeps its files out of git."""
        self.assertTrue(self.tmp.is_dir())
        self.assertEqual(stat.S_IMODE(self.tmp.stat().st_mode), 0o700)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ['.gitignore'])
        self.assertEqual((self.tmp / '.gitignore').read_text(), '*\n')

    def test_the_commit_of_a_turn_does_not_need_the_system_tmp(self):
        # The work of a turn that succeeded: a changed file and a new one, not staged.
        (self.repo / 'a.txt').write_text('changed\n')
        (self.repo / 'new.txt').write_text('new\n')
        with system_tmp_full(self.system) as refused:
            # The simulation works: a temporary file of /tmp fails as on the host.
            with self.assertRaises(OSError) as raised:
                tempfile.TemporaryDirectory()
            self.assertEqual(raised.exception.errno, errno.ENOSPC)
            refused.clear()
            tree = self.ws.tree(self.repo)
            commit = self.ws.commit_all(self.repo, 'fix: x', author=AUTHOR)
        self.assertEqual(refused, [])
        self.assertEqual(self.ws.commit_tree(self.repo, commit), tree)
        self.assertEqual(self.git('show', f'{commit}:new.txt'), b'new\n')
        self.assert_left_clean()

    def test_a_three_way_merge_does_not_need_the_system_tmp(self):
        # #475: a saved patch whose context moved is merged three ways, in a temporary index.
        (self.repo / 'a.txt').write_text('changed\nb\nc\nd\ne\nf\n')
        patch = self.git('diff', '--binary', '--full-index')
        self.git('checkout', '--', 'a.txt')
        (self.repo / 'a.txt').write_text('a\nb\nc\nmain\ne\nf\n')
        self.git('commit', '-q', '-am', 'main moves')
        with system_tmp_full(self.system) as refused:
            applied, error = self.ws.apply_work(self.repo, patch)
        self.assertTrue(applied, error)
        self.assertEqual(refused, [])
        self.assertEqual((self.repo / 'a.txt').read_text(), 'changed\nb\nc\nmain\ne\nf\n')
        self.assert_left_clean()

    def test_the_directory_is_made_private_again(self):
        # A directory left with wider permissions (by hand, an older umask) is set back to 700.
        self.tmp.mkdir(parents=True)
        self.tmp.chmod(0o755)
        (self.repo / 'a.txt').write_text('changed\n')
        self.ws.tree(self.repo)
        self.assert_left_clean()

    def test_its_files_stay_out_of_a_tree_that_does_not_ignore_state_dir(self):
        # A state_dir inside a work tree whose .gitignore does not exclude it, as in the tests
        # of #627: the index copied to dispatcher-tmp is not part of the tree it computes.
        (self.repo / '.gitignore').unlink()
        self.git('commit', '-q', '-am', 'no ignore')
        (self.repo / 'a.txt').write_text('changed\n')
        tree = self.ws.tree(self.repo)
        commit = self.ws.commit_all(self.repo, 'fix: x', author=AUTHOR)
        self.assertEqual(self.ws.commit_tree(self.repo, commit), tree)
        files = self.git('ls-tree', '-r', '--name-only', commit).decode().split()
        self.assertEqual(files, ['a.txt'])
        self.assert_left_clean()


if __name__ == '__main__':
    unittest.main()
