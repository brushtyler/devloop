"""The guard of the disk space of the step that prepares a worktree (#1255).

The case of the issue, on a fixture: several open worktrees, one with an action running, others of
issues blocked by a prerequisite, each with the dependencies the ordinary ``[prepare] cmd``
installs again, and a new preparation that competes with them for the space. With ``[disk] guard``
the step reserves its space first, counting the other reservations; when it is short, the
``[prepare] regenerable`` directories of the blocked worktrees with nothing running are recovered,
after a read-only plan and under the exclusion of the admission, and the step runs; their next turn
installs them again from the lock file. Tracked files, what git does not ignore, undeclared caches,
the worktrees with an action or an open turn stay. Without room the step waits, spending no
attempt. Off by default: nothing changes.
"""

import dataclasses
import json
import os
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from devloop import config
from devloop.agents import TurnCancelled
from devloop.config import DiskPolicy
from devloop.diskspace import MIB, Reservations, StateError, used_bytes
from devloop.dispatcher import Dispatcher, Workers
from devloop.localtests import Prepare
from devloop.planning import Action
from devloop.workspace import Workspace, WorkspaceError

from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, FakeRunner

CFG_DATA = devloop_project.data()
LOCK = '{"lockfileVersion": 3}\n'
# Rebuilds node_modules/ from the lock file alone, as `npm ci` does.
COMMAND = 'mkdir -p node_modules && cp package-lock.json node_modules/.installed-from-lock'
PREPARE = Prepare(command=COMMAND, inputs=('package-lock.json',),
                  outputs=('node_modules/', 'vendor/', '.cache/', 'packages/*/node_modules/'),
                  regenerable=('node_modules/', 'vendor/', 'packages/*/node_modules/'))
GUARD = DiskPolicy(guard=True, min_free_mib=1, reserve_mib=1)
SIZE = 2 * MIB  # the dependencies of each worktree of the fixture


def git(*args, cwd):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


def fill(path, size=SIZE):
    """``path``, a directory, with ``size`` bytes of data that no filesystem compresses."""
    path.mkdir(parents=True, exist_ok=True)
    (path / 'blob.bin').write_bytes(os.urandom(size))


class ConfigTests(unittest.TestCase):
    def data(self, **keys):
        return dict({k: v for k, v in CFG_DATA.items() if k not in ('prepare', 'disk')}, **keys)

    def test_off_by_default(self):
        self.assertEqual(config.parse_config(self.data()).disk, DiskPolicy())
        self.assertFalse(DiskPolicy().guard)
        self.assertEqual(CFG.disk, DiskPolicy())
        self.assertEqual(config.parse_config(self.data()).prepare.regenerable, ())

    def test_the_guard_needs_the_minimum_and_the_reservation(self):
        cfg = config.parse_config(self.data(disk={'guard': True, 'min_free_mib': 2048,
                                                  'reserve_mib': 1536}))
        self.assertEqual(cfg.disk, DiskPolicy(True, 2048, 1536))
        self.assertEqual(config.parse_config(self.data(disk={
            'guard': True, 'min_free_mib': 1, 'reserve_mib': 1,
            'registry_dir': '/var/lib/devloop-disk'})).disk.registry_dir, '/var/lib/devloop-disk')
        for bad, message in (({'registry_dir': 'relative'}, 'disk.registry_dir: expected'),
                             ({'registry_dir': '/a/../b'}, 'disk.registry_dir: expected'),
                             ({'registry_dir': 1}, 'disk.registry_dir: expected'),
                             ({'guard': True}, 'disk.min_free_mib: needed'),
                             ({'guard': True, 'min_free_mib': 1}, 'disk.reserve_mib: needed'),
                             ({'guard': 'yes'}, 'disk.guard: expected true or false'),
                             ({'min_free_mib': 0}, 'at least 1'),
                             ({'reserve_mib': True}, 'at least 1'),
                             ({'free': 1}, 'unknown keys')):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, message):
                config.parse_config(self.data(disk=bad))
        # A key of the overlay, not a fact of the project.
        self.assertIn('disk', config.OVERLAY_KEYS)
        self.assertNotIn('disk', config.PROJECT_FACTS)

    def test_regenerable_is_a_directory_the_outputs_cover(self):
        cfg = config.parse_config(self.data(prepare={
            'cmd': 'npm ci', 'outputs': ['node_modules/', 'packages/*/node_modules/'],
            'regenerable': ['node_modules/', 'packages/ui/node_modules/']}))
        self.assertEqual(cfg.prepare.regenerable, ('node_modules/', 'packages/ui/node_modules/'))
        self.assertIn('regenerable', config.PROJECT_FACTS['prepare'])
        for bad, message in (
                ({'cmd': 'x', 'regenerable': ['node_modules/']}, 'prepare.outputs covers'),
                ({'cmd': 'x', 'outputs': ['node_modules/', '.tool-versions'],
                  'regenerable': ['.tool-versions']}, 'prepare.outputs covers'),
                ({'cmd': 'x', 'outputs': ['node_modules/'], 'regenerable': ['build/']},
                 'prepare.outputs covers'),
                ({'cmd': 'x', 'outputs': ['node_modules/'], 'regenerable': ['../x/']},
                 'not a relative path'),
                ({'regenerable': ['node_modules/']}, 'need prepare.cmd')):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, message):
                config.parse_config(self.data(prepare=bad))


class ReservationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.free = 10 * MIB

    def store(self, state=True, alive=lambda pid: True, registry=None):
        # Two filesystems: the paths under /a and the others.
        return Reservations(self.state if state is True else (state or None), registry=registry,
                            free=lambda path: self.free,
                            device=lambda path: 1 if str(path).startswith('/a') else 2,
                            alive=alive)

    def files(self, directory=None):
        return sorted((directory or self.state).glob('disk-reservations-*.json'))

    def test_a_reservation_counts_those_of_the_other_preparations(self):
        for state in (True, False):
            with self.subTest(state_dir=state):
                store = self.store(state)
                first, _ = store.reserve('/a/issue-1', 4 * MIB, 3 * MIB)
                self.assertIsNotNone(first)
                key, short = store.reserve('/a/issue-2', 4 * MIB, 3 * MIB)
                self.assertIsNone(key)
                self.assertEqual((short.free, short.reserved, short.need, short.floor,
                                  short.missing),
                                 (10 * MIB, 4 * MIB, 4 * MIB, 3 * MIB, MIB))
                self.assertIn('10 MiB free, 4 MiB reserved by other preparations', short.text())
                # Another filesystem does not count them.
                other, _ = store.reserve('/b/issue-3', 4 * MIB, 3 * MIB)
                self.assertIsNotNone(other)
                store.release(first)
                again, _ = store.reserve('/a/issue-2', 4 * MIB, 3 * MIB)
                self.assertIsNotNone(again)
                store.release(again)
                store.release(other)
                store.release(other)  # twice: nothing
                self.assertEqual(store.held(), {})
        self.assertEqual(self.files(), [])

    def test_a_state_that_cannot_be_read_never_counts_as_no_reservation(self):
        # The case of the review: 10 MiB free, 6 MiB reserved, 3 MiB to keep free. A second
        # reservation is refused; with the state unreadable or not valid it must not be granted
        # as if nothing were reserved, nor the first one lost.
        first, _ = self.store().reserve('/a/issue-1', 6 * MIB, 3 * MIB)
        self.assertIsNotNone(first)
        self.assertIsNone(self.store().reserve('/a/issue-2', 6 * MIB, 3 * MIB)[0])
        path, = self.files()
        good = path.read_text(encoding='utf-8')
        with mock.patch('devloop.diskspace._read_state', side_effect=PermissionError('denied')):
            with self.assertRaises(PermissionError):
                self.store().reserve('/a/issue-2', 6 * MIB, 3 * MIB)
        self.assertEqual(path.read_text(encoding='utf-8'), good)

        def state(**changes):
            entry = dict({'device': 1, 'bytes': 6 * MIB, 'pid': os.getpid(), 'at': 0},
                         **changes)
            return json.dumps({'version': 1, 'reservations': {'k': entry}})
        for name, text in (('truncated', good[:len(good) // 2]),
                           ('not a table', '[]'),
                           ('another version', '{"version": 2, "reservations": {}}'),
                           ('reservations not a table', '{"version": 1, "reservations": []}'),
                           ('bytes not a number', state(bytes='6')),
                           ('a pid not valid', state(pid=0))):
            with self.subTest(state=name):
                path.write_text(text, encoding='utf-8')
                with self.assertRaises(StateError):
                    self.store().reserve('/a/issue-2', 6 * MIB, 3 * MIB)
                with self.assertRaises(OSError):  # as _disk_room catches it
                    self.store().release(first)
                self.assertEqual(path.read_text(encoding='utf-8'), text)  # kept as it is
        path.write_text(good, encoding='utf-8')
        self.assertIn(first, self.store().held())
        self.assertIsNone(self.store().reserve('/a/issue-2', 6 * MIB, 3 * MIB)[0])

    def test_the_projects_that_share_the_registry_count_each_others_reservations(self):
        # The case of the review: two projects, each with its state_dir, worktrees on the same
        # filesystem with 10 MiB free, 3 MiB to keep free: of two reservations of 6 MiB only
        # one passes when they share [disk] registry_dir.
        registry = self.state / 'registry'
        registry.mkdir()
        one, two = self.state / 'one', self.state / 'two'
        first, _ = self.store(one, registry=registry).reserve('/a/p1/issue-1', 6 * MIB, 3 * MIB)
        self.assertIsNotNone(first)
        key, short = self.store(two, registry=registry).reserve('/a/p2/issue-1', 6 * MIB,
                                                               3 * MIB)
        self.assertIsNone(key)
        self.assertEqual(short.reserved, 6 * MIB)
        # Each its own file, readable by the other's system user; none in the state_dirs.
        self.assertEqual(len(self.files(registry)), 1)
        self.assertEqual(self.files(registry)[0].stat().st_mode & 0o777, 0o644)
        self.assertEqual((registry / 'disk-reservations.lock').stat().st_mode & 0o777, 0o644)
        self.assertFalse(one.exists() or two.exists())
        # Another filesystem does not count it; a process gone counts no longer, and its file
        # is left to its owner.
        other, _ = self.store(two, registry=registry).reserve('/b/p2/issue-1', 6 * MIB, 3 * MIB)
        self.assertIsNotNone(other)
        gone = self.store(two, registry=registry, alive=lambda pid: False)
        self.assertIsNotNone(gone.reserve('/a/p2/issue-2', 6 * MIB, 3 * MIB)[0])
        self.assertIn(first, self.store(one, registry=registry).held())
        # Without a shared registry each project counts only its own: the default.
        self.assertIsNotNone(self.store(one).reserve('/a/p1/issue-2', 6 * MIB, 3 * MIB)[0])
        self.assertIsNotNone(self.store(two).reserve('/a/p2/issue-3', 6 * MIB, 3 * MIB)[0])
        # A file of another project that is not valid stops the reservation, never ignored.
        (registry / f'disk-reservations-{"0" * 16}.json').write_text('{', encoding='utf-8')
        with self.assertRaises(StateError):
            self.store(two, registry=registry).reserve('/a/p2/issue-4', MIB, MIB)

    def test_the_lock_of_the_registry_made_by_another_user_is_opened_without_o_creat(self):
        # R3-1: in the registry of the runbook, a sticky directory writable by a group, Linux
        # with fs.protected_regular=2 refuses O_CREAT on the lock another dispatcher's user
        # created, even when it exists. Simulated: any O_CREAT on an existing file is refused.
        registry = self.state / 'registry'
        registry.mkdir()
        lock = registry / 'disk-reservations.lock'
        lock.write_text('')
        lock.chmod(0o640)
        inode = lock.stat().st_ino
        real, calls = os.open, []

        def protected(path, flags, *args, **kwargs):
            calls.append(flags)
            if flags & os.O_CREAT and os.path.exists(path):
                raise PermissionError(13, 'Permission denied', str(path))
            return real(path, flags, *args, **kwargs)
        store = self.store(self.state / 'two', registry=registry)
        with mock.patch('os.open', protected):
            key, _ = store.reserve('/a/p2/issue-1', 6 * MIB, 3 * MIB)
        self.assertIsNotNone(key)
        self.assertFalse(calls[0] & os.O_CREAT)
        self.assertTrue(calls[0] & os.O_NOFOLLOW)
        # Left as it is: neither replaced nor given another mode.
        self.assertEqual((lock.stat().st_ino, lock.stat().st_mode & 0o777), (inode, 0o640))

    def test_the_reservation_of_a_process_gone_counts_no_longer(self):
        gone = set()
        store = self.store(alive=lambda pid: pid not in gone)
        key, _ = store.reserve('/a/issue-1', 6 * MIB, 3 * MIB)
        self.assertIsNotNone(key)
        self.assertIsNone(store.reserve('/a/issue-2', 6 * MIB, 3 * MIB)[0])
        # The state is in the file: another process (a restart) reads it.
        self.assertIn(key, self.store().held())
        gone.add(os.getpid())
        self.assertIsNotNone(store.reserve('/a/issue-2', 6 * MIB, 3 * MIB)[0])
        self.assertNotIn(key, store.held())

    def test_parallel_preparations_never_count_the_same_free_space(self):
        # 10 MiB free, 1 MiB to keep: of twelve preparations of 3 MiB at once only three pass,
        # each through its own open file of the lock, as the threads of parallel actions.
        granted, start = [], threading.Barrier(12)

        def prepare(n):
            start.wait()
            key, _ = self.store().reserve(f'/a/issue-{n}', 3 * MIB, MIB)
            if key is not None:
                granted.append(key)
        threads = [threading.Thread(target=prepare, args=(n,)) for n in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(len(granted), 3)
        self.assertEqual(set(self.store().held()), set(granted))


class WorkersExclusionTests(unittest.TestCase):
    def test_no_action_starts_on_a_number_held_and_none_is_held_while_one_runs(self):
        workers = Workers(2)
        self.addCleanup(workers.close)
        release, started = threading.Event(), []
        workers.start(Action('implement', 7), {7}, release.wait)
        with workers.excluding({7}) as clear:
            self.assertFalse(clear)  # an action runs there
        with workers.excluding({511}) as clear:
            self.assertTrue(clear)
            with workers.excluding({511}) as again:
                self.assertFalse(again)  # held by the other block
            # Admitted meanwhile on that number: it starts only once the block ends.
            admitted = threading.Thread(target=workers.start, args=(
                Action('implement', 511), {511}, lambda: started.append(511)))
            admitted.start()
            admitted.join(0.2)
            self.assertTrue(admitted.is_alive())
            self.assertEqual(started, [])
        admitted.join(5)
        self.assertFalse(admitted.is_alive())
        release.set()
        workers.close()
        self.assertEqual(started, [511])


class BlockedGH(FakeGH):
    """Issues open, each blocked by the issues of ``blocks`` (added by a trusted user);
    ``closed``: the issues closed."""

    def __init__(self, blocks, closed=()):
        super().__init__()
        self.blocks, self.closed = blocks, set(closed)

    def issue(self, number):
        return dict(super().issue(number), state='CLOSED' if number in self.closed else 'OPEN')

    def issue_dependencies(self, number):
        found = self.blocks.get(number, ())
        return {'author': 'brushtyler',
                'blocked_by': [{'repo': CFG.repo, 'number': n, 'state': 'OPEN',
                                'state_reason': None, 'prs': []} for n in found],
                'added': [{'repo': CFG.repo, 'number': n, 'by': 'brushtyler'} for n in found]}


class OpenTurns:
    """A ledger with a turn still open on ``numbers``."""

    def __init__(self, *numbers):
        self.numbers = list(numbers)

    def pending(self):
        return list(self.numbers)


class Fixture(unittest.TestCase):
    """A repository with the worktrees of the case: issue-511 and issue-512 blocked by #513,
    issue-7 blocked too but with an action running, issue-8 blocked with a turn open in the
    ledger, issue-6 of an issue not blocked, issue-5 of a closed issue, and issue-9, a new
    worktree to prepare. Each but issue-9 holds ``SIZE`` bytes of ``node_modules/``."""

    BLOCKED = (511, 512, 7, 8)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / 'repo'
        self.root.mkdir()
        home = Path(tmp.name) / 'home'
        home.mkdir()
        (self.root / '.gitignore').write_text('node_modules/\nvendor/\n.cache/\n.state/\n'
                                              'packages/*/node_modules/\n')
        (self.root / 'package-lock.json').write_text(LOCK)
        (self.root / 'vendor').mkdir()
        (self.root / 'vendor' / 'kept.txt').write_text('tracked\n')
        git('init', '-q', '-b', 'main', cwd=self.root)
        git('add', '-A', cwd=self.root)
        git('add', '-f', 'vendor/kept.txt', cwd=self.root)
        git('-c', 'user.name=t', '-c', 'user.email=t@x', 'commit', '-q', '-m', 'c',
            cwd=self.root)
        self.ws = Workspace(self.root, '.state', 'main', test_env=dict(os.environ, HOME=str(home)))
        self.paths = {}
        for number in (511, 512, 7, 8, 6, 5, 9):
            path = self.ws.path(f'issue-{number}')
            path.parent.mkdir(parents=True, exist_ok=True)
            git('worktree', 'add', '-q', '--detach', str(path), 'HEAD', cwd=self.root)
            self.paths[number] = path
            if number != 9:
                fill(path / 'node_modules')
                self.ws.mark_prepared(path, self.ws.prepare_stamp(path, COMMAND,
                                                                  PREPARE.inputs))
        # What must stay whatever the pressure: a file of the user git does not ignore among
        # the dependencies, a tracked file in a regenerable directory, an undeclared cache.
        (self.paths[512] / 'node_modules' / 'NOTES.md').write_text('mine\n')
        (self.paths[512] / '.gitignore').write_text('node_modules/*\n!node_modules/NOTES.md\n'
                                                    'vendor/\n.cache/\n')
        fill(self.paths[511] / 'vendor' / 'extra', MIB)
        fill(self.paths[511] / '.cache', MIB)
        self.gh = BlockedGH({n: (513,) for n in self.BLOCKED}, closed=(5,))
        self.logs = []

    def used(self):
        """The bytes of every ``node_modules/`` of the fixture: what the filesystem holds."""
        return sum(used_bytes(path / 'node_modules') for path in self.paths.values()
                   if (path / 'node_modules').is_dir())

    def dispatcher(self, free_beyond, workers=True, **cfg):
        """The dispatcher of the fixture, whose filesystem has ``free_beyond`` bytes free once
        every ``node_modules/`` is removed."""
        capacity = self.used() + free_beyond
        self.reservations = Reservations(free=lambda path: capacity - self.used(),
                                         device=lambda path: 1)
        d = Dispatcher(dataclasses.replace(CFG, prepare=PREPARE, disk=GUARD, **cfg), self.gh,
                       self.ws, FakeRunner(), log=self.logs.append, ledger=OpenTurns(8),
                       disk_reservations=self.reservations)
        d.disk_retry_seconds = 0
        if workers:
            d.workers = Workers(2)
            self.running = threading.Event()
            self.addCleanup(d.workers.close)
            self.addCleanup(self.running.set)
            d.workers.start(Action('implement', 7), {7}, self.running.wait)
        return d

    def listing(self):
        return {n: sorted(os.listdir(p)) for n, p in self.paths.items()}


class RecoveryTests(Fixture):
    def test_the_plan_is_read_only_and_lists_only_the_blocked_idle_worktrees(self):
        d = self.dispatcher(0)
        before, marks = self.listing(), {n: self.ws.prepared(p) for n, p in self.paths.items()}
        plan = d._reclaim_plan(self.paths[9])
        self.assertEqual([(number, name, [rel for rel, _ in dirs])
                          for number, name, _, dirs in plan],
                         [(511, 'issue-511', ['node_modules/'])])
        ((_, _, _, [(_, size)]),) = plan
        self.assertGreaterEqual(size, SIZE)
        # Nothing removed, nothing forgotten.
        self.assertEqual(self.listing(), before)
        self.assertEqual({n: self.ws.prepared(p) for n, p in self.paths.items()}, marks)
        # Out of it: issue-512, whose node_modules/ has a file git does not ignore; vendor/ of
        # issue-511, which holds a tracked file; its .cache/, not regenerable; issue-7, with an
        # action running; issue-8, with a turn open; issue-6, not blocked; issue-5, closed.
        self.assertTrue(all((self.paths[n] / 'node_modules').is_dir()
                            for n in (511, 512, 7, 8, 6, 5)))

    def test_a_short_preparation_recovers_a_blocked_worktree_and_it_is_rebuilt_at_its_turn(self):
        # Reproduces the case: the new worktree needs 1 MiB with 1 MiB free, and only 1 MiB
        # is free beyond the dependencies the worktrees hold.
        d = self.dispatcher(MIB)
        d._prepare(self.paths[9])
        # The step ran in issue-9, after the recovery of the dependencies of issue-511 only.
        self.assertTrue((self.paths[9] / 'node_modules' / '.installed-from-lock').is_file())
        self.assertFalse((self.paths[511] / 'node_modules').exists())
        self.assertIsNone(self.ws.prepared(self.paths[511]))
        for n in (512, 7, 8, 6, 5):
            self.assertTrue((self.paths[n] / 'node_modules' / 'blob.bin').is_file(), n)
        self.assertTrue((self.paths[512] / 'node_modules' / 'NOTES.md').is_file())
        self.assertEqual((self.paths[511] / 'vendor' / 'kept.txt').read_text(), 'tracked\n')
        self.assertTrue((self.paths[511] / 'vendor' / 'extra' / 'blob.bin').is_file())
        self.assertTrue((self.paths[511] / '.cache' / 'blob.bin').is_file())
        self.assertEqual(git('status', '--porcelain', cwd=self.paths[511]), '')
        self.assertEqual(self.reservations.held(), {})  # released after the step
        plan = next(line for line in self.logs if 'disk space: plan to recover' in line)
        removed = next(line for line in self.logs if 'disk space: removed' in line)
        self.assertLess(self.logs.index(plan), self.logs.index(removed))
        self.assertIn('issue-511 node_modules/', plan)
        self.assertIn('issue #511 blocked by a prerequisite', removed)
        # The next turn of #511 prepares its worktree again from the lock file.
        d._prepare(self.paths[511])
        self.assertEqual((self.paths[511] / 'node_modules' / '.installed-from-lock').read_text(),
                         LOCK)
        self.assertIsNotNone(self.ws.prepared(self.paths[511]))

    def test_a_partial_removal_leaves_the_worktree_to_prepare_again(self):
        d = self.dispatcher(MIB)

        def half(path, ignore_errors=False):
            os.unlink(Path(path) / 'blob.bin')
            raise PermissionError(13, 'Permission denied', str(path))
        self.ws._rmtree = half
        self.assertEqual(d._reclaim(self.paths[9], MIB), 0)
        self.assertFalse((self.paths[511] / 'node_modules' / 'blob.bin').exists())
        self.assertIsNone(self.ws.prepared(self.paths[511]))
        self.assertTrue(any('issue-511 node_modules/ not removed' in line for line in self.logs))

    def test_the_plan_is_checked_again_under_the_exclusion_of_the_admission(self):
        d = self.dispatcher(MIB)
        plan = d._reclaim_plan(self.paths[9])
        self.assertEqual([n for n, *_ in plan], [511])
        d._reclaim_plan = lambda current: plan
        # Between the plan and the removal an action on #511 starts: nothing is removed.
        busy = threading.Event()
        self.addCleanup(busy.set)
        d.workers.start(Action('implement', 511), {511}, busy.wait)
        self.assertEqual(d._reclaim(self.paths[9], MIB), 0)
        self.assertIn('  disk space: issue-511 stays, no longer in the plan', self.logs)
        busy.set()
        deadline = time.monotonic() + 5
        while any(511 in numbers for _, numbers in d.workers.running()):
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.01)
        # Or a turn of #511 opened in the ledger meanwhile, or its prerequisite closed.
        d.ledger.numbers.append(511)
        self.assertEqual(d._reclaim(self.paths[9], MIB), 0)
        d.ledger.numbers.remove(511)
        self.gh.blocks.pop(511)
        self.assertEqual(d._reclaim(self.paths[9], MIB), 0)
        self.assertTrue((self.paths[511] / 'node_modules' / 'blob.bin').is_file())
        self.assertIsNotNone(self.ws.prepared(self.paths[511]))
        # Blocked and idle again: it goes.
        self.gh.blocks[511] = (513,)
        self.assertGreaterEqual(d._reclaim(self.paths[9], MIB), SIZE)
        self.assertFalse((self.paths[511] / 'node_modules').exists())

    def test_with_one_action_at_a_time_the_running_one_is_its_own(self):
        d = self.dispatcher(0, workers=False)
        self.assertEqual([n for n, *_ in d._reclaim_plan(self.paths[9])], [511, 7])
        # The copy of the base commit of issue-7 is prepared inside the action of #7.
        self.assertEqual([n for n, *_ in d._reclaim_plan(self.ws.path('issue-7-base'))], [511])
        # Parallel actions without their registry: nothing is recovered.
        d = self.dispatcher(0, workers=False, max_parallel_actions=2)
        self.assertEqual(d._reclaim_plan(self.paths[9]), [])
        self.assertIn('  disk space: nothing recovered, the running actions cannot be told',
                      self.logs)

    def test_without_regenerable_directories_or_a_ledger_nothing_is_recovered(self):
        d = self.dispatcher(0)
        d.cfg = dataclasses.replace(d.cfg, prepare=dataclasses.replace(PREPARE, regenerable=()))
        self.assertEqual(d._reclaim_plan(self.paths[9]), [])
        d = self.dispatcher(0)
        from devloop.ledger import LedgerError

        class Unreadable:
            def pending(self):
                raise LedgerError('journal unreadable')
        d.ledger = Unreadable()
        self.assertEqual(d._reclaim_plan(self.paths[9]), [])
        self.assertTrue(any('open turns of the ledger cannot be read' in line
                            for line in self.logs))

    def test_a_directory_whose_size_cannot_be_read_stays_out_of_the_plan(self):
        d = self.dispatcher(0)
        lstat = os.lstat

        def denied(path, *args, **kwargs):
            # Only what lies within: the directory itself is still seen as one.
            if str(path).startswith(str(self.paths[511] / 'node_modules') + os.sep):
                raise PermissionError(13, 'Permission denied', str(path))
            return lstat(path, *args, **kwargs)
        with mock.patch('devloop.diskspace.os.lstat', denied):
            self.assertEqual(d._reclaim_plan(self.paths[9]), [])
        self.assertTrue(any(line.startswith('  disk space: issue-511 stays, its state cannot '
                                            'be read:') and 'Permission denied' in line
                            for line in self.logs))
        self.assertTrue((self.paths[511] / 'node_modules' / 'blob.bin').is_file())


class UsedBytesTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_what_is_gone_holds_nothing_and_other_errors_raise(self):
        fill(self.root / 'deps' / 'a', MIB)
        fill(self.root / 'deps' / 'b', MIB)
        self.assertGreaterEqual(used_bytes(self.root / 'deps'), 2 * MIB)
        self.assertEqual(used_bytes(self.root / 'missing'), 0)
        lstat = os.lstat

        def gone(path, *args, **kwargs):
            if Path(path).parent.name == 'b':
                raise FileNotFoundError(2, 'No such file or directory', str(path))
            return lstat(path, *args, **kwargs)
        with mock.patch('devloop.diskspace.os.lstat', gone):
            size = used_bytes(self.root / 'deps')
        self.assertGreaterEqual(size, MIB)
        self.assertLess(size, 2 * MIB)

        def denied(path, *args, **kwargs):
            raise PermissionError(13, 'Permission denied', str(path))
        with mock.patch('devloop.diskspace.os.lstat', denied):
            with self.assertRaises(PermissionError):
                used_bytes(self.root / 'deps')
        with mock.patch('os.scandir', side_effect=PermissionError(13, 'Permission denied')):
            with self.assertRaises(PermissionError):
                used_bytes(self.root / 'deps')


class WaitTests(Fixture):
    def test_without_room_the_step_waits_spending_no_attempt(self):
        # 2.5 MiB free: this step needs 1 MiB and 1 MiB left free, after the 1 MiB another
        # preparation holds.
        d = self.dispatcher(5 * MIB // 2)
        self.gh.blocks = {}  # nothing to recover
        waits = []
        # The end of the other preparation, after two waits, lets this one through.
        other, _ = self.reservations.reserve(self.paths[6], MIB, 0)
        original = d._reclaim

        def reclaim(current, missing):
            waits.append(missing)
            if len(waits) == 2:
                self.reservations.release(other)
            return original(current, missing)
        d._reclaim = reclaim
        self.assertIsNone(self.ws.prepared(self.paths[9]))
        d._prepare(self.paths[9])
        self.assertTrue((self.paths[9] / 'node_modules' / '.installed-from-lock').is_file())
        lines = [line for line in self.logs if 'waits for disk space' in line]
        self.assertEqual(len(lines), 2)
        self.assertIn('no pass, no fail, no attempt spent', lines[0])
        self.assertTrue(any('prepare issue-9 starts after' in line for line in self.logs))
        self.assertEqual(self.gh.comments, [])  # no escalation, no record
        self.assertEqual(self.reservations.held(), {})

    def test_a_cancelled_wait_ends_the_step_without_running_it(self):
        d = self.dispatcher(0)
        self.gh.blocks = {}
        cancel = threading.Event()
        cancel.set()
        d._cancel_event = lambda: cancel
        d.disk_retry_seconds = 60
        with self.assertRaises(TurnCancelled):
            d._prepare(self.paths[9])
        self.assertFalse((self.paths[9] / 'node_modules').exists())
        self.assertIsNone(self.ws.prepared(self.paths[9]))
        self.assertEqual(self.reservations.held(), {})

    def test_a_state_of_the_reservations_not_valid_stops_the_step_and_stays(self):
        d = self.dispatcher(64 * MIB)
        state = self.root / '.state'
        d.disk_reservations = Reservations(state, free=lambda path: 64 * MIB,
                                           device=lambda path: 1)
        held, _ = d.disk_reservations.reserve(self.paths[6], MIB, 0)
        path, = state.glob('disk-reservations-*.json')
        path.write_text('{"version": 1, "reservations": {', encoding='utf-8')
        with self.assertRaisesRegex(WorkspaceError, 'cannot be reserved'):
            d._prepare(self.paths[9])
        self.assertFalse((self.paths[9] / 'node_modules').exists())  # never run unguarded
        self.assertIsNone(self.ws.prepared(self.paths[9]))
        self.assertEqual(path.read_text(encoding='utf-8'), '{"version": 1, "reservations": {')
        self.assertIsNotNone(held)

    def test_off_nothing_is_reserved_nor_recovered(self):
        d = self.dispatcher(0)
        d.cfg = dataclasses.replace(d.cfg, disk=DiskPolicy())
        d.disk_reservations = None  # never used
        d._prepare(self.paths[9])
        self.assertTrue((self.paths[9] / 'node_modules' / '.installed-from-lock').is_file())
        self.assertTrue((self.paths[511] / 'node_modules' / 'blob.bin').is_file())
        self.assertFalse(any('disk' in line for line in self.logs))


class WorkspaceTests(Fixture):
    def test_the_regenerable_directories_are_real_ignored_directories_of_the_worktree(self):
        ws, path = self.ws, self.paths[6]
        fill(path / 'packages' / 'ui' / 'node_modules', 4096)
        (path / 'packages' / 'api').mkdir()
        outside = Path(self.root.parent) / 'outside'
        fill(outside / 'node_modules', 4096)
        (path / 'packages' / 'link').symlink_to(outside)
        self.assertEqual(ws.regenerable_dirs(path, PREPARE.regenerable),
                         ['node_modules/', 'packages/ui/node_modules/'])
        # A link in place of the directory is never followed.
        os.rename(path / 'node_modules', path / 'moved')
        (path / 'node_modules').symlink_to(path / 'moved')
        self.assertEqual(ws.regenerable_dirs(path, PREPARE.regenerable),
                         ['packages/ui/node_modules/'])
        with self.assertRaisesRegex(Exception, 'no longer a directory'):
            ws.remove_regenerable(path, 'node_modules/')
        self.assertTrue((path / 'moved' / 'blob.bin').is_file())
        self.assertTrue((outside / 'node_modules' / 'blob.bin').is_file())
        self.assertIsNone(ws.prepared(path))  # forgotten even when nothing went
        ws.remove_regenerable(path, 'packages/ui/node_modules/')
        self.assertFalse((path / 'packages' / 'ui' / 'node_modules').exists())
        self.assertTrue((path / 'packages' / 'ui').is_dir())


class StepOnTheHostTests(unittest.TestCase):
    def test_the_runbook_activates_the_keys_after_the_pin_and_rolls_them_back_first(self):
        root = Path(__file__).resolve().parents[1]
        text = (root / 'ops' / 'host' / 'migrate.md').read_text(encoding='utf-8')
        section = text.split('## Lo spazio su disco delle preparazioni (#1255)\n', 1)[1]
        section = section.split('\n## ', 1)[0]
        for part in ('### Comandi', 'pin origin/main', '[disk]', 'guard = true',
                     'min_free_mib', 'reserve_mib', 'regenerable = ["node_modules/"]',
                     '**Rollback**', 'maintenance end', 'registry_dir = '):
            self.assertIn(part, section)
        commands = section.split('### Comandi', 1)[1]
        self.assertLess(commands.index('pin origin/main'), commands.index('guard = true'))
        reference = (root / 'docs' / 'devloop' / 'reference.md').read_text(encoding='utf-8')
        self.assertIn('migrate.md#lo-spazio-su-disco-delle-preparazioni-1255', reference)


if __name__ == '__main__':
    unittest.main()
