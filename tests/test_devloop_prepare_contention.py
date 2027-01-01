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
"""

import dataclasses
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from devloop.config import DiskPolicy
from devloop.diskspace import MIB, Reservations
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.localtests import Prepare
from devloop.testcost import PREPARE, History, run_record
from devloop.workspace import PrepareFailed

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


if __name__ == '__main__':
    unittest.main()
