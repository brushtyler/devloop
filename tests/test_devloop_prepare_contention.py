"""Two preparations of distinct projects at once on the same host (#1257).

The case of the issue, offline: two dispatchers, of two projects, each with its ``state_dir``, its
history of the cost and its ledger, run ``[prepare] cmd`` at the same time, with the measures of
the host of the issue injected (a load per CPU of 2.83 and 3.72 before, 4.23 and 3.94 at most).
With ``[disk] guard`` and the registry shared between the projects (#1255) only one has room at a
time: the other waits, spending no attempt and recording no outcome, and then runs. The record of
each, and its run in the history, tell apart the wait for capacity (``disk_wait_ms``, apart from
the duration), a slow run (its duration and the thresholds of ``[test_cost]`` it exceeded,
``cost_warnings``) and a failure (its outcome). The step takes no share of the CPU: its contention
shows only in the load and in the thresholds.

The experiment of the contention for the CPU (``CpuContentionExperimentTests``) runs the same two
steps, the same work each, on one CPU they share, once at the same time and once with the second
deferred by ``[disk] guard``, and compares the overall delay; ``RealCpuContentionTests`` runs them
as real commands pinned to one CPU.
"""

import dataclasses
import os
import sys
import tempfile
import threading
import time
import unittest
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from devloop.config import DiskPolicy
from devloop.diskspace import MIB, Reservations
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.localtests import Prepare
from devloop.testcost import PREPARE, History, run_record
from devloop.workspace import PrepareFailed, Workspace

from test_devloop import CFG, FakeRunner
from test_devloop_ledger import LedgerGH
from test_devloop_prepare import PrepareWS
from test_devloop_test_cost import QUIET

STEP = Prepare(command='npm ci', inputs=('package-lock.json',), outputs=('node_modules/',))
# 10 MiB free, 1 MiB to keep free, 6 MiB for each step: one preparation at a time.
GUARD = DiskPolicy(guard=True, min_free_mib=1, reserve_mib=6)
FREE = 10 * MIB
# The host of the issue: the load per CPU before each preparation and its peak.
LOADED = {'alpha': dict(QUIET, load_before=2.83, load_max=4.23, load_after=3.1),
          'beta': dict(QUIET, load_before=3.72, load_max=3.94, load_after=3.5)}
# Long enough for the other dispatcher to find its space taken, a few retries.
HOLD = 0.3
WAIT = 10  # seconds a synchronisation of the test may take at most


class ContendedWS(PrepareWS):
    """The workspace of a project whose step runs for ``seconds`` (after ``gate``, when given),
    then gives ``measures``; ``started`` is set once it runs."""

    def __init__(self, measures, seconds=0.0, gate=None, **kw):
        super().__init__(**kw)
        self.injected, self.seconds, self.gate = measures, seconds, gate
        self.started = threading.Event()

    def run_prepare(self, path, command, timeout, cache):
        self.started.set()
        if self.gate is not None and not self.gate.wait(WAIT):
            raise AssertionError('the step of the test was never released')
        time.sleep(self.seconds)
        return super().run_prepare(path, command, timeout, cache)

    def measures(self, path):
        return dict(self.injected)


class ContentionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = self.root / 'registry'
        self.registry.mkdir()

    def project(self, name, ws, history=()):
        """Project ``name``: its dispatcher (``run``), with its own ``state_dir`` and history
        (``cost``, with the runs ``history`` of its step before), the registry of the
        reservations shared; its ``gh``, ``ws``, ``logs``, and ``waiting``, set once its step
        waits for disk space."""
        state = self.root / name
        cost = History(state)
        for duration in history:
            cost.add(run_record(PREPARE, STEP.command, True, duration, QUIET), CFG.test_cost,
                     CFG.test_timeout_seconds)
        gh, logs, line = LedgerGH(), [], threading.Event()

        def log(text):
            logs.append(text)
            if 'waits for disk space' in text:
                line.set()
        cfg = dataclasses.replace(CFG, repo=f'brushtyler/{name}', prepare=STEP, disk=GUARD)
        d = Dispatcher(cfg, gh, ws, FakeRunner(), log=log, ledger=Ledger(gh), test_cost=cost,
                       disk_reservations=Reservations(state, registry=self.registry,
                                                      free=lambda path: FREE,
                                                      device=lambda path: 1))
        d.disk_retry_seconds = 0.02
        return SimpleNamespace(run=d, gh=gh, ws=ws, logs=logs, waiting=line, cost=cost)

    def test_the_wait_for_capacity_is_apart_from_the_duration_and_spends_nothing(self):
        gate = threading.Event()
        alpha = self.project('alpha', ContendedWS(LOADED['alpha'], gate=gate))
        beta = self.project('beta', ContendedWS(LOADED['beta']))
        errors = []

        def run(p, path):
            try:
                p.run._prepare(path, (7, 'implement'), 1)
            except Exception as exc:  # reported by the test, never lost in the thread
                errors.append(exc)
        first = threading.Thread(target=run, args=(alpha, Path('/wt/alpha/issue-7')))
        first.start()
        self.assertTrue(alpha.ws.started.wait(WAIT))
        second = threading.Thread(target=run, args=(beta, Path('/wt/beta/issue-7')))
        second.start()
        self.assertTrue(beta.waiting.wait(WAIT))
        # While it waits: no run, no record, no run in the history, no attempt spent.
        self.assertFalse(beta.ws.started.is_set())
        self.assertEqual(beta.gh.records(7, 'verification'), [])
        self.assertEqual(beta.cost.runs(), [])
        waiting = next(line for line in beta.logs if 'waits for disk space' in line)
        self.assertIn('no pass, no fail, no attempt spent', waiting)
        time.sleep(HOLD)
        gate.set()
        first.join(WAIT)
        second.join(WAIT)
        self.assertEqual(errors, [])
        # Each project went on: prepared once, one record of attempt 1 that passed.
        for p in (alpha, beta):
            (record,) = p.gh.records(7, 'verification')
            self.assertEqual((record['kind'], record['attempt'], record['outcome']),
                             ('prepare', 1, 'pass'))
            self.assertEqual(p.ws.events, [('prepare', 'issue-7')])
            (run_,) = p.cost.runs()
            self.assertEqual((run_['category'], run_['outcome']), (PREPARE, 'pass'))
            # The contention for the CPU of the host: the load and its threshold.
            self.assertEqual(record['cost_warnings'], ['load'])
        a, = alpha.gh.records(7, 'verification')
        b, = beta.gh.records(7, 'verification')
        self.assertEqual((a['measures']['load_before'], a['measures']['load_max']), (2.83, 4.23))
        self.assertEqual((b['measures']['load_before'], b['measures']['load_max']), (3.72, 3.94))
        # The wait of beta is its own measure, not its duration; alpha waited for nothing.
        self.assertGreaterEqual(b['measures']['disk_wait_ms'], HOLD * 1000)
        self.assertLess(b['duration_ms'], b['measures']['disk_wait_ms'])
        self.assertLess(a['measures']['disk_wait_ms'], HOLD * 1000)
        self.assertGreaterEqual(a['duration_ms'], HOLD * 1000)
        self.assertEqual(beta.cost.runs()[0]['disk_wait_ms'], b['measures']['disk_wait_ms'])
        self.assertIn('Attesa dello spazio su disco prima dell\'avvio',
                      beta.gh.thread[7][-1]['body'])
        self.assertTrue(any('prepare issue-7 starts after' in line for line in beta.logs))
        self.assertFalse(any('waits for disk space' in line for line in alpha.logs))
        for p in (alpha, beta):
            self.assertEqual(p.run.disk_reservations.held(), {})

    def test_a_slow_run_is_told_by_its_duration_and_thresholds_not_by_a_wait(self):
        # Earlier runs of 20 ms, as the earlier preparations of the issue: this one is slower.
        p = self.project('alpha', ContendedWS(LOADED['alpha'], seconds=0.15),
                         history=[20] * 5)
        p.run._prepare(Path('/wt/alpha/issue-7'), (7, 'implement'), 1)
        (record,) = p.gh.records(7, 'verification')
        self.assertEqual(record['outcome'], 'pass')
        self.assertGreaterEqual(record['duration_ms'], 150)
        self.assertLess(record['measures']['disk_wait_ms'], 150)
        self.assertEqual(record['cost_warnings'], ['growth', 'load'])
        self.assertEqual(p.cost.runs()[-1]['outcome'], 'pass')

    def test_a_failure_is_its_outcome_never_a_wait(self):
        p = self.project('beta', ContendedWS(LOADED['beta'], results=(False,)))
        with self.assertRaises(PrepareFailed):
            p.run._prepare(Path('/wt/beta/issue-7'), (7, 'implement'), 1)
        (record,) = p.gh.records(7, 'verification')
        self.assertEqual((record['outcome'], record['attempt']), ('fail', 1))
        self.assertLess(record['measures']['disk_wait_ms'], 1000)
        self.assertEqual(p.cost.runs()[-1]['outcome'], 'fail')
        self.assertIsNone(p.ws.prepared(Path('/wt/beta/issue-7')))
        self.assertEqual(p.run.disk_reservations.held(), {})

    def test_without_the_guard_the_step_waits_for_nothing(self):
        p = self.project('alpha', ContendedWS(LOADED['alpha']))
        p.run.cfg = dataclasses.replace(p.run.cfg, disk=DiskPolicy())
        p.run._prepare(Path('/wt/alpha/issue-7'), (7, 'implement'), 1)
        (record,) = p.gh.records(7, 'verification')
        self.assertEqual(record['measures']['disk_wait_ms'], 0)
        self.assertIsNone(record['measures']['wait_ms'])  # the step takes no share of the CPU


def pinned_cpu():
    """The CPU both steps of the experiment run on, or None: no affinity on this system, and
    the steps run unpinned."""
    try:
        return min(os.sched_getaffinity(0))
    except (AttributeError, OSError, ValueError):
        return None


class MeasuredWS(PrepareWS):
    """The workspace of a project whose step really runs, as ``Workspace.run_prepare`` runs it,
    measured by ``testcost.Meter``; the rest of the workspace is the fake one."""

    def __init__(self, root, **kw):
        super().__init__(**kw)
        self.root = root
        self.real = Workspace(root, '.state', 'main')

    def prepare_cache(self, project):
        return self.root / 'cache'

    def run_prepare(self, path, command, timeout, cache):
        self.events.append(('prepare', Path(path).name))
        return self.real.run_prepare(path, command, timeout, cache)

    def measures(self, path):
        return self.real.measures(path)


class SharedCPU:
    """One CPU that the steps share with ``background`` other processes, always runnable: every
    ``quantum`` seconds one tick, given in turn to one of them, as a scheduler of fair shares
    does; a step ends once it had its ``work`` ticks. The ticks are the clock of the experiment:
    what the real time of a loaded host adds to each tick does not change them. Its load is
    the number of processes runnable on it, the load per CPU of a host of one CPU."""

    def __init__(self, background, quantum=0.002):
        self.background, self.quantum = background, quantum
        self.changed = threading.Condition()
        self.tick = self.turn = 0
        self.running = {}  # name: ticks left, in the order they arrived
        self.loads = {}  # name: [load before, highest load, load after]
        self.stop = threading.Event()
        self.clock = threading.Thread(target=self._clock, daemon=True)
        self.clock.start()

    def close(self):
        self.stop.set()
        self.clock.join(WAIT)

    def now(self):
        with self.changed:
            return self.tick

    def load(self):
        return self.background + len(self.running)

    def run(self, name, work):
        """Run ``work`` ticks of step ``name``; return once they are done."""
        with self.changed:
            self.loads[name] = [self.load(), self.load() + 1, None]
            self.running[name] = work
            while name in self.running:
                if not self.changed.wait(WAIT):
                    raise AssertionError('the CPU of the experiment stopped')
            self.loads[name][2] = self.load()

    def _clock(self):
        while not self.stop.wait(self.quantum):
            with self.changed:
                self.tick += 1
                shares = list(self.running) + [None] * self.background
                if not shares:
                    continue
                owner = shares[self.turn % len(shares)]
                self.turn += 1
                if owner is not None:
                    self.running[owner] -= 1
                    if not self.running[owner]:
                        del self.running[owner]
                        self.changed.notify_all()
                for name in self.running:
                    self.loads[name][1] = max(self.loads[name][1], self.load())


class ModelledWS(PrepareWS):
    """The workspace of a project whose step is ``work`` ticks of ``cpu``, measured by it: the
    load before, at most and after, the rest of the measures quiet."""

    def __init__(self, cpu, work, **kw):
        super().__init__(**kw)
        self.cpu, self.work = cpu, work

    def run_prepare(self, path, command, timeout, cache):
        self.cpu.run(str(path), self.work)
        return super().run_prepare(path, command, timeout, cache)

    def measures(self, path):
        before, highest, after = self.cpu.loads[str(path)]
        return dict(QUIET, load_before=float(before), load_max=float(highest),
                    load_after=float(after))


# What the record of a step gives (the wait for capacity, the load per CPU before and at most,
# the duration, the thresholds exceeded) and its end from the common start.
Row = namedtuple('Row', 'wait_ms load_before load_max duration_ms warnings end')


class TwoSteps(unittest.TestCase):
    """Two dispatchers, of two projects, each with its ``state_dir``, history and ledger, run
    ``[prepare] cmd`` from the same moment: at the same time, with ``[disk]`` off as today, or
    with the second deferred by the capacity check already there, ``[disk] guard`` with room
    for one step at a time (#1255)."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def dispatcher(self, mode, name, ws, step, alone_ms, guard):
        """The dispatcher of project ``name`` in the run ``mode``, with ``ws`` and ``step``: its
        own ``state_dir``, its history of five runs of the step alone, of ``alone_ms`` each, the
        registry of the reservations of ``mode`` shared; with its worktree, a directory."""
        state = self.root / mode / name
        worktree = state / 'wt' / 'issue-7'
        worktree.mkdir(parents=True)
        cost = History(state)
        for _ in range(5):
            cost.add(run_record(PREPARE, step.command, True, alone_ms, QUIET), CFG.test_cost,
                     CFG.test_timeout_seconds)
        registry = self.root / mode / 'registry'
        registry.mkdir(exist_ok=True)
        cfg = dataclasses.replace(CFG, repo=f'brushtyler/{name}', prepare=step,
                                  disk=GUARD if guard else DiskPolicy())
        gh = LedgerGH()
        d = Dispatcher(cfg, gh, ws, FakeRunner(), log=lambda text: None, ledger=Ledger(gh),
                       test_cost=cost,
                       disk_reservations=Reservations(state, registry=registry,
                                                      free=lambda path: FREE,
                                                      device=lambda path: 1))
        d.disk_retry_seconds = 0.01
        return d, gh, worktree

    def alone(self, ws, step):
        """The duration in ms of the step run alone, as the history of both projects holds."""
        d, gh, worktree = self.dispatcher('alone', 'solo', ws, step, 1000, guard=False)
        d._prepare(worktree, (7, 'implement'), 1)
        (record,) = gh.records(7, 'verification')
        self.assertEqual(record['outcome'], 'pass')
        return record['duration_ms']

    def run_both(self, mode, workspace, step, alone_ms, guard, clock):
        """The two steps of ``mode``, the workspace of each from ``workspace()``, from the same
        moment: for each, in the order they end, the ``Row`` of its record, its end on
        ``clock`` from the common start."""
        projects = [self.dispatcher(mode, name, workspace(), step, alone_ms, guard)
                    for name in ('alpha', 'beta')]
        start = threading.Barrier(len(projects) + 1)
        ends, errors = {}, []

        def run(d, worktree):
            try:
                start.wait(WAIT)
                d._prepare(worktree, (7, 'implement'), 1)
                ends[d.cfg.repo] = clock()
            except Exception as exc:  # reported by the test, never lost in the thread
                errors.append(exc)
        threads = [threading.Thread(target=run, args=(d, worktree)) for d, _, worktree in projects]
        for thread in threads:
            thread.start()
        start.wait(WAIT)
        began = clock()
        for thread in threads:
            thread.join(60)
        self.assertEqual(errors, [])
        rows = []
        for d, gh, _ in projects:
            # Each project went on: one record of attempt 1 that passed, its space given back.
            (record,) = gh.records(7, 'verification')
            self.assertEqual((record['kind'], record['attempt'], record['outcome']),
                             ('prepare', 1, 'pass'))
            self.assertEqual(d.disk_reservations.held(), {})
            measures = record['measures']
            rows.append(Row(measures['disk_wait_ms'], measures['load_before'],
                            measures['load_max'], record['duration_ms'],
                            record.get('cost_warnings') or [], ends[d.cfg.repo] - began))
        return sorted(rows, key=lambda row: row.end)


class CpuContentionExperimentTests(TwoSteps):
    """The experiment of #1257 on a modelled CPU (``SharedCPU``), the same work ``W`` for each
    step and ``b`` other processes runnable on it. Alone a step ends at ``W(1+b)`` ticks; at the
    same time both end at ``W(2+b)``; deferred the first ends at ``W(1+b)``, the second at
    ``2W(1+b)``. So the last end never comes sooner deferred, and later by ``bW``; the overall
    delay, the sum of the ends, ``3W(1+b)`` deferred against ``2W(2+b)``, is shorter only while
    ``b < 1``: by a quarter with the two steps alone on the CPU, longer on a loaded one, as the
    host of the issue, whose load per CPU was 2.83 and 3.72 before the two steps."""

    WORK = 50  # ticks of 2 ms
    SLACK = 12  # ticks: the start of the threads and the retries of the one deferred

    def compare(self, background):
        """``(alone, together, deferred)`` on a CPU with ``background`` other processes: the
        duration of the step alone, in ms, then the rows of the two steps at the same time and
        deferred, their ends in ticks. It checks what holds whatever ``b``."""
        step = dataclasses.replace(STEP, command='modelled step')

        def cpu():
            shared = SharedCPU(background)
            self.addCleanup(shared.close)
            return shared
        solo = cpu()
        alone_ms = self.alone(ModelledWS(solo, self.WORK), step)
        rows = {}
        for mode, guard in (('together', False), ('deferred', True)):
            shared = cpu()
            rows[mode] = self.run_both(mode, lambda: ModelledWS(shared, self.WORK), step,
                                       alone_ms, guard, shared.now)
        together, deferred = rows['together'], rows['deferred']
        alone, both = self.WORK * (1 + background), self.WORK * (2 + background)
        # At the same time: no wait for capacity, both end at W(2+b), above the load of the
        # CPU alone; the contention shows in the load, with no admission and no attempt spent.
        for row in together:
            self.assertEqual(row.wait_ms, 0)
            self.assertAlmostEqual(row.end, both, delta=self.SLACK)
            self.assertEqual(row.load_max, background + 2)
            self.assertIn('load', row.warnings)
        # Deferred: the first does not wait and ends at W(1+b); the second waits as long as the
        # first runs, its wait apart from its duration, and ends at 2W(1+b); each runs with the
        # load of the CPU alone.
        first, second = deferred
        self.assertAlmostEqual(first.end, alone, delta=self.SLACK)
        self.assertAlmostEqual(second.end, 2 * alone, delta=self.SLACK)
        self.assertLess(first.wait_ms, first.duration_ms / 2)
        self.assertGreater(second.wait_ms, first.duration_ms / 2)
        for row in deferred:
            self.assertEqual(row.load_max, background + 1)
        return alone_ms, together, deferred

    def test_with_the_two_steps_alone_on_the_cpu_deferring_shortens_the_overall_delay(self):
        alone_ms, together, deferred = self.compare(background=0)
        # Together each lasts as the two (growth above the history of the step alone); deferred
        # each as alone, with no threshold exceeded.
        for row in together:
            self.assertGreater(row.duration_ms, 1.5 * alone_ms)
            self.assertEqual(row.warnings, ['growth', 'load'])
        for row in deferred:
            self.assertLess(row.duration_ms, 1.5 * alone_ms)
            self.assertEqual(row.warnings, [])
        # The overall delay falls by a quarter, 3W against 4W; the last end does not move.
        self.assertLess(sum(row.end for row in deferred),
                        0.85 * sum(row.end for row in together))
        self.assertAlmostEqual(deferred[-1].end, together[-1].end, delta=self.SLACK)

    def test_on_a_loaded_cpu_deferring_delays_both(self):
        # Two other processes on the CPU (b = 2): deferred the last end comes later by 2W, the
        # overall delay grows, 9W against 8W; both exceed the load per CPU either way.
        alone_ms, together, deferred = self.compare(background=2)
        self.assertGreater(deferred[-1].end, together[-1].end + self.WORK)
        self.assertGreater(sum(row.end for row in deferred), sum(row.end for row in together))
        for row in together + deferred:
            self.assertIn('load', row.warnings)
            self.assertGreaterEqual(row.load_before, 2)


class RealCpuContentionTests(TwoSteps):
    """The same two steps as real commands, bound by the CPU, pinned to one CPU so that they
    contend for it whatever the CPUs of the host (unpinned on a system without CPU affinity),
    run and measured as ``Workspace.run_prepare`` runs them. The other load of the host on that
    CPU is not known, so only what does not depend on it is checked: the delays are those of
    the modelled CPU."""

    def test_two_real_steps_on_one_cpu_record_their_wait_apart(self):
        # Without CPU affinity the steps run unpinned: what is checked holds either way.
        cpu = pinned_cpu()
        pin = '' if cpu is None else f'import os; os.sched_setaffinity(0, {{{cpu}}}); '
        script = pin + '[sum(range(100000)) for _ in range(100)]'
        step = dataclasses.replace(STEP, command=f'{sys.executable} -c "{script}"')
        created = []

        def workspace():
            created.append(MeasuredWS(self.root / 'real' / str(len(created))))
            return created[-1]
        alone_ms = self.alone(workspace(), step)
        together = self.run_both('together', workspace, step, alone_ms, False, time.monotonic)
        deferred = self.run_both('deferred', workspace, step, alone_ms, True, time.monotonic)
        for row in together + deferred:
            self.assertIsNotNone(row.load_before)  # measured by testcost.Meter
        self.assertEqual([row.wait_ms for row in together], [0, 0])
        first, second = deferred
        self.assertLess(first.wait_ms, first.duration_ms / 2)
        self.assertGreater(second.wait_ms, first.duration_ms / 2)


if __name__ == '__main__':
    unittest.main()
