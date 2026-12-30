"""The CPU of the host for the local verifications (#1200).

Two verifications of the same dispatcher, in parallel actions, compete for the same CPUs. The
parallel runner gets as workers the CPUs the dispatcher may run on less the load measured at its
start, at least 1; any other command, whose processes devloop does not govern (such as Jest),
runs in the one slot of the dispatcher, in the order of the requests. The wait, the load before
the start and the duration are recorded apart; the time limit starts with the process; a wait
that reaches its limit leaves the verification pending, neither passed nor failed, in its place.
"""

import dataclasses
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from devloop import ledger, testcost
from devloop.config import RunPolicy
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.localtests import (RUN_TESTS_MODULES, RUN_TESTS_RUNNER, Slot, command_print,
                                free_jobs, runner_command)
from devloop.testcost import History

from test_devloop import CFG, FakeRunner
from test_devloop_ledger import LedgerGH
from test_devloop_test_cost import QUIET, MeasuredTreeWS, host_loaded

# How long a simulated command runs.
RUN = 0.3


def started(event, timeout=5):
    if not event.wait(timeout):
        raise AssertionError('the simulated command never started')


class FreeJobsTests(unittest.TestCase):
    def test_the_cpus_less_the_load_at_the_start_at_least_one(self):
        self.assertEqual(free_jobs(4, 0.0), 4)
        self.assertEqual(free_jobs(4, 0.3), 2)  # 4 - 1.2 CPUs busy, rounded down
        self.assertEqual(free_jobs(4, 0.74), 1)
        self.assertEqual(free_jobs(4, 5.0), 1)  # a persistent load: still 1, never a stop
        self.assertEqual(free_jobs(8, -1.0), 8)  # never more than the CPUs

    def test_a_value_not_measured(self):
        self.assertEqual(free_jobs(None, 0.1), 1)
        self.assertEqual(free_jobs(6, None), 6)


class RunnerCommandTests(unittest.TestCase):
    def test_the_runner_alone_gets_its_workers(self):
        self.assertEqual(runner_command(f'python3 {RUN_TESTS_RUNNER}', 2),
                         f'python3 {RUN_TESTS_RUNNER} -j 2')
        self.assertEqual(runner_command(f'python3 {RUN_TESTS_RUNNER} test_a.py test_b.py', 3),
                         f'python3 {RUN_TESTS_RUNNER} -j 3 test_a.py test_b.py')

    def test_any_other_command_is_not_governed(self):
        for command in ('npx jest', 'python3 -m unittest discover -s tests -p test_a.py',
                        f'python3 {RUN_TESTS_RUNNER} -j 8',
                        f'python3 {RUN_TESTS_RUNNER} && npx jest',
                        f'python3 {RUN_TESTS_RUNNER} test_a.py; rm x',
                        f'python3 {RUN_TESTS_RUNNER} "unbalanced', ''):
            self.assertIsNone(runner_command(command, 2), command)


class Holder:
    """A thread that takes ``slot`` and keeps it until ``release`` is set."""

    def __init__(self, slot, limit=60, expired=None):
        self.slot, self.limit, self.expired = slot, limit, expired
        self.holding, self.release, self.error, self.waited = (threading.Event(),
                                                                threading.Event(), None, None)
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _run(self):
        try:
            self.waited = self.slot.acquire(self.limit, expired=self.expired)
        except BaseException as exc:  # recorded for the test
            self.error = exc
            return
        self.holding.set()
        self.release.wait(10)
        self.slot.release()

    def start(self):
        self.thread.start()
        return self

    def join(self):
        self.release.set()
        self.thread.join(10)


def queued(slot, count, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with slot._ready:
            if len(slot._queue) >= count:
                return
        time.sleep(0.01)
    raise AssertionError(f'{count} requests never queued')


class SlotTests(unittest.TestCase):
    def test_the_requests_take_the_slot_in_order(self):
        slot = Slot()
        first = Holder(slot).start()
        started(first.holding)
        second = Holder(slot).start()
        queued(slot, 1)
        third = Holder(slot).start()
        queued(slot, 2)
        self.assertFalse(second.holding.is_set())
        first.join()
        started(second.holding)
        self.assertFalse(third.holding.is_set())
        second.join()
        started(third.holding)
        third.join()
        self.assertFalse(slot.busy())
        self.assertGreater(second.waited.seconds, 0)
        self.assertEqual(second.waited.expired, 0)

    def test_an_expired_wait_stays_pending_in_its_place(self):
        """The wait of the second request reaches its limit more than once while the first
        holds the slot: each time it is told, and the third, which asked later, never
        overtakes it."""
        slot = Slot()
        first = Holder(slot).start()
        started(first.holding)
        told = []
        second = Holder(slot, limit=0.05, expired=lambda n, s: told.append((n, s))).start()
        queued(slot, 1)
        third = Holder(slot, limit=0.05).start()
        queued(slot, 2)
        deadline = time.monotonic() + 5
        while len(told) < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertGreaterEqual(len(told), 3)
        self.assertEqual([n for n, _ in told[:3]], [1, 2, 3])
        self.assertTrue(all(b >= a for (_, a), (_, b) in zip(told, told[1:])))
        first.join()
        started(second.holding)
        self.assertFalse(third.holding.is_set())
        second.join()
        started(third.holding)
        third.join()
        self.assertGreaterEqual(second.waited.expired, 3)

    def test_a_cancelled_wait_leaves_the_queue_and_the_next_one_goes_on(self):
        slot = Slot()
        first = Holder(slot).start()
        started(first.holding)

        def cancel(count, seconds):
            raise KeyboardInterrupt  # the wait ends without the slot

        second = Holder(slot, limit=0.05, expired=cancel).start()
        queued(slot, 1)
        third = Holder(slot).start()
        second.thread.join(5)
        self.assertIsInstance(second.error, KeyboardInterrupt)
        first.join()
        started(third.holding)
        third.join()
        self.assertFalse(slot.busy())

    def test_a_persistent_load_does_not_hold_the_slot(self):
        """The load is only a measure: under it the released slot goes to the next request."""
        slot = Slot()
        with host_loaded():
            first = Holder(slot).start()
            started(first.holding)
            second = Holder(slot).start()
            queued(slot, 1)
            first.join()
            started(second.holding)
            second.join()


class SlowWS(MeasuredTreeWS):
    """A workspace whose commands run ``RUN`` seconds, recording when they ran, the command and
    the time limit they got; ``boom`` makes the first command raise."""

    def __init__(self, *a, boom=False, **kw):
        super().__init__(*a, **kw)
        self.spans, self.timeouts, self.boom = [], [], boom
        self.running = threading.Event()
        self._lock = threading.Lock()

    def run_tests(self, path, command, timeout):
        start = time.monotonic()
        self.running.set()
        time.sleep(RUN)
        with self._lock:
            self.spans.append((command, start, time.monotonic()))
            self.timeouts.append(timeout)
            if self.boom:
                self.boom = False
                raise RuntimeError('the command could not start')
        return super().run_tests(path, command, timeout)


def overlap(a, b):
    return a[1] < b[2] and b[1] < a[2]


class DispatcherCapacityTests(unittest.TestCase):
    """Two verifications of the same dispatcher at once, as two parallel actions run them."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / 'state'
        self.root = Path(tmp.name)
        self.logs = []

    def make(self, ws, timeout=None, **cfg):
        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=None), **cfg,
                                  **({'test_timeout_seconds': timeout} if timeout else {}))
        self.gh = LedgerGH()
        self.ws = ws
        return Dispatcher(cfg, self.gh, ws, FakeRunner(), log=self.logs.append,
                          ledger=Ledger(self.gh), test_cost=History(self.state))

    def runner_worktree(self, name):
        path = self.root / name
        (path / 'scripts').mkdir(parents=True)
        (path / RUN_TESTS_RUNNER).write_text(f'{RUN_TESTS_MODULES}\n')
        return path

    def both(self, d, first, second, command='npx jest'):
        """Run the verification of ``first`` (issue 7) and, once it started, of ``second``
        (issue 8), in two threads; their results by issue."""
        results = {}

        def run(number, path):
            results[number] = d._run_tests((number, 'implement'), path, 1, command)
        one = threading.Thread(target=run, args=(7, first))
        one.start()
        started(self.ws.running)
        two = threading.Thread(target=run, args=(8, second))
        two.start()
        one.join(10)
        two.join(10)
        return results

    def test_two_opaque_verifications_run_one_at_a_time(self):
        """The fixture of #1200: the second waits for the first, and its record keeps apart
        the wait, the load before its start and its own duration."""
        d = self.make(SlowWS(measures=[dict(QUIET, load_before=0.4)]))
        results = self.both(d, Path('/wt/issue-7'), Path('/wt/issue-8'))
        self.assertTrue(results[7][0] and results[8][0])
        a, b = self.ws.spans
        self.assertFalse(overlap(a, b))
        self.assertEqual(self.ws.timeouts, [CFG.test_timeout_seconds] * 2)
        (first,) = self.gh.records(7, 'verification')
        (second,) = self.gh.records(8, 'verification')
        self.assertEqual(first['outcome'], 'pass')
        self.assertEqual(second['outcome'], 'pass')
        self.assertLess(first['measures']['wait_ms'], RUN * 1000 / 2)
        self.assertGreater(second['measures']['wait_ms'], RUN * 1000 / 2)
        self.assertEqual(second['measures']['load_before'], 0.4)
        # The duration is that of the command alone, not of the wait.
        self.assertGreaterEqual(second['duration_ms'], RUN * 1000 - 10)
        self.assertLess(second['duration_ms'], RUN * 1000 + second['measures']['wait_ms'])
        self.assertEqual(second['measures']['wait_expired'], 0)
        self.assertNotIn('jobs', second['measures'])  # in the history, not in the record
        runs = History(self.state).runs()
        self.assertEqual([r['jobs'] for r in runs], [None, None])
        self.assertTrue(any('waiting for the CPU' in line for line in self.logs))
        self.assertFalse(d.capacity.busy())

    def test_an_expired_wait_is_pending_not_failed_nor_recorded(self):
        """The wait of the second reaches its limit, ``test_timeout_seconds``: the log says
        capacity, no verification is recorded, the command keeps its whole time limit, and
        the verification passes once it gets the slot."""
        d = self.make(SlowWS(measures=[QUIET]), timeout=0.1)
        results = self.both(d, Path('/wt/issue-7'), Path('/wt/issue-8'))
        self.assertTrue(results[8][0])
        pending = [line for line in self.logs if 'reason capacity' in line]
        self.assertTrue(pending)
        self.assertIn('no pass, no fail, no attempt spent', pending[0])
        (second,) = self.gh.records(8, 'verification')
        self.assertEqual(second['outcome'], 'pass')
        self.assertGreaterEqual(second['measures']['wait_expired'], 1)
        self.assertEqual(self.ws.timeouts, [0.1, 0.1])
        # One run each in the history: a pending wait is no run, and no evidence to reuse.
        self.assertEqual(len(History(self.state).runs()), 2)

    def test_a_failing_command_releases_the_slot(self):
        d = self.make(SlowWS(measures=[QUIET], boom=True))
        with self.assertRaises(RuntimeError):
            d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'npx jest')
        self.assertFalse(d.capacity.busy())
        passed, _, _ = d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'npx jest')
        self.assertTrue(passed)

    def test_the_runner_gets_the_free_cpus_and_does_not_wait(self):
        """Under a persistent load the parallel runner of a worktree that has it starts at
        once with 1 worker; the ledger and the history keep the command as given."""
        d = self.make(SlowWS(measures=[QUIET]))
        first, second = self.runner_worktree('issue-7'), self.runner_worktree('issue-8')
        with mock.patch('devloop.dispatcher.allowed_cpus', return_value=4), \
                mock.patch('devloop.dispatcher.load_per_cpu', return_value=5.0):
            results = self.both(d, first, second, command=CFG.test_cmd)
        self.assertTrue(results[7][0] and results[8][0])
        a, b = self.ws.spans
        self.assertTrue(overlap(a, b))
        self.assertEqual({a[0], b[0]}, {f'python3 {RUN_TESTS_RUNNER} -j 1'})
        (record,) = self.gh.records(8, 'verification')
        self.assertEqual(record['command'], CFG.test_cmd)
        self.assertEqual(record['command_print'], command_print(CFG.test_cmd))
        self.assertEqual(record['measures']['wait_ms'], 0)
        runs = History(self.state).runs()
        self.assertEqual([r['jobs'] for r in runs], [1, 1])
        self.assertEqual({r['command'] for r in runs}, {testcost.command_key(CFG.test_cmd)})
        self.assertIn('  local tests with 1 of 4 workers: load per CPU 5.00 at the start',
                      self.logs)

    def test_the_runner_of_an_idle_host_gets_every_cpu(self):
        d = self.make(SlowWS(measures=[QUIET]))
        path = self.runner_worktree('issue-7')
        with mock.patch('devloop.dispatcher.allowed_cpus', return_value=4), \
                mock.patch('devloop.dispatcher.load_per_cpu', return_value=0.0):
            d._run_tests((7, 'implement'), path, 1, f'{CFG.test_cmd} test_a.py test_b.py')
        ((command, _, _),) = self.ws.spans
        self.assertEqual(command, f'python3 {RUN_TESTS_RUNNER} -j 4 test_a.py test_b.py')
        self.assertFalse(any('workers' in line for line in self.logs))

    def test_the_verification_record_shows_the_wait(self):
        self.assertIn('wait_ms', ledger.MEASURES)
        self.assertIn('wait_expired', ledger.MEASURES)
        d = self.make(SlowWS(measures=[QUIET]))
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'npx jest')
        body = self.gh.thread[7][-1]['body']
        self.assertIn('Attesa della CPU prima dell\'avvio (ms, esclusa dalla durata)', body)


class MergeTests(unittest.TestCase):
    def test_the_waits_add_up_and_the_fewest_workers_count(self):
        parts = [dict(QUIET, wait_ms=100, wait_expired=0, jobs=3),
                 dict(QUIET, wait_ms=50, wait_expired=1, jobs=None),
                 dict(QUIET, wait_ms=0, wait_expired=0, jobs=2)]
        merged = testcost.merge(parts)
        self.assertEqual((merged['wait_ms'], merged['wait_expired'], merged['jobs']),
                         (150, 1, 2))
        old = testcost.merge([QUIET, QUIET])  # measures of before #1200
        self.assertEqual((old['wait_ms'], old['wait_expired'], old['jobs']), (None, None, None))


if __name__ == '__main__':
    unittest.main()
