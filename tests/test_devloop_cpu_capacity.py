"""The CPU of the host for the local verifications (#1200).

Two verifications of the same dispatcher, in parallel actions, compete for the same CPUs. The
parallel runner gets as workers the CPUs the dispatcher may run on less the load measured at its
start, at least 1; any other command, whose processes devloop does not govern (such as Jest),
runs in the one slot of the dispatcher, in the order of the requests. The wait, the load before
the start and the duration are recorded apart; the time limit starts with the process; a wait
that reaches its limit leaves the verification pending, neither passed nor failed, in its place,
and the same action examines it again; a cancelled wait leaves the queue without a verdict.
"""

import contextlib
import dataclasses
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from devloop import ledger, testcost
from devloop.agents import AgentRunner, TurnCancelled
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


def queued(slot, count, timeout=5):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with slot._ready:
            if len(slot._queue) >= count:
                return
        time.sleep(0.01)
    raise AssertionError(f'{count} requests never queued')


@contextlib.contextmanager
def asleep(slot, timeout=5):
    """Hold the lock of ``slot`` once a thread sleeps in its wait: what the block does there
    happens before that thread wakes up."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with slot._ready:
            if slot._ready._waiters:
                yield
                return
        time.sleep(0.01)
    raise AssertionError('no thread ever waited for the slot')


class SlotTests(unittest.TestCase):
    """One wait at a time (``Slot.wait``): the caller examines the request again at its end."""

    def test_the_requests_take_the_slot_in_order(self):
        slot = Slot()
        first, second, third = slot.request(), slot.request(), slot.request()
        self.assertFalse(slot.wait(second, 0))  # the first asked before it
        self.assertTrue(slot.wait(first, 0))
        self.assertFalse(slot.wait(third, 0.01))
        slot.release()
        self.assertFalse(slot.wait(third, 0.01))  # the second, still queued, comes first
        self.assertTrue(slot.wait(second, 0))
        slot.release()
        self.assertTrue(slot.wait(third, 0))
        slot.release()
        self.assertFalse(slot.busy())

    def test_an_expired_wait_stays_pending_in_its_place(self):
        """Each wait of the second request ends at its limit while the first holds the slot:
        it is still queued before the third, which asked later and never overtakes it."""
        slot = Slot()
        first, second, third = slot.request(), slot.request(), slot.request()
        self.assertTrue(slot.wait(first, 0))
        for _ in range(3):
            begun = time.monotonic()
            self.assertFalse(slot.wait(second, 0.05))
            self.assertGreaterEqual(time.monotonic() - begun, 0.05)
        with slot._ready:
            self.assertEqual(list(slot._queue), [second, third])
        slot.release()
        self.assertFalse(slot.wait(third, 0))
        self.assertTrue(slot.wait(second, 0))

    def test_a_wait_ends_at_its_limit_whatever_wakes_it(self):
        """The end of a wait is absolute: the notices of other requests leaving the queue do
        not move it."""
        slot = Slot()
        holder, waiting = slot.request(), slot.request()
        self.assertTrue(slot.wait(holder, 0))
        stop = threading.Event()

        def churn():
            while not stop.is_set():
                slot.leave(slot.request())
                time.sleep(0.005)
        thread = threading.Thread(target=churn, daemon=True)
        thread.start()
        try:
            begun = time.monotonic()
            self.assertFalse(slot.wait(waiting, 0.2))
            took = time.monotonic() - begun
        finally:
            stop.set()
            thread.join(5)
        self.assertGreaterEqual(took, 0.2)
        self.assertLess(took, 1.0)

    def test_a_cancelled_wait_ends_before_its_limit_and_leaves_the_queue(self):
        slot = Slot()
        first, second = slot.request(), slot.request()
        self.assertTrue(slot.wait(first, 0))
        cancel = threading.Event()
        threading.Timer(0.05, cancel.set).start()
        begun = time.monotonic()
        self.assertFalse(slot.wait(second, 60, cancel, poll=0.01))
        self.assertLess(time.monotonic() - begun, 5)
        third = slot.request()
        slot.leave(second)
        slot.leave(second)  # once out, nothing
        with self.assertRaises(ValueError):
            slot.wait(second, 0)
        slot.release()
        self.assertTrue(slot.wait(third, 0))
        slot.release()
        self.assertFalse(slot.busy())

    def test_a_wait_cancelled_as_the_slot_frees_does_not_take_it(self):
        """Cancelled and released under the lock, before the waiting thread wakes up: the
        slot is free and the ticket first, yet the wait ends False, the ticket in its place."""
        slot = Slot()
        first, second = slot.request(), slot.request()
        self.assertTrue(slot.wait(first, 0))
        cancel, result = threading.Event(), []
        thread = threading.Thread(target=lambda: result.append(slot.wait(second, 60, cancel,
                                                                          poll=60)))
        thread.start()
        with asleep(slot):
            cancel.set()
            slot.release()
        thread.join(5)
        self.assertEqual(result, [False])
        with slot._ready:
            self.assertEqual(list(slot._queue), [second])
            self.assertFalse(slot._held)
        slot.leave(second)
        self.assertFalse(slot.busy())

    def test_a_persistent_load_does_not_hold_the_slot(self):
        """The load is only a measure: under it the released slot goes to the next request."""
        slot = Slot()
        with host_loaded():
            first, second = slot.request(), slot.request()
            self.assertTrue(slot.wait(first, 0))
            threading.Timer(0.05, slot.release).start()
            self.assertTrue(slot.wait(second, 5))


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

    def test_an_expired_wait_is_pending_and_resumed_in_the_same_action(self):
        """Each wait of the second reaches its limit, ``test_timeout_seconds``, while the first
        runs: at each end the verification is pending, reason capacity, with no command of its
        own started and no record, and the same call examines it again in its place; once the
        slot is free the same call runs it, with the same tree and attempt, and its whole time
        limit. The wait and the duration are recorded apart."""
        seen = []

        def log(line):
            self.logs.append(line)
            if 'reason capacity' in line:  # the state at the end of a wait
                seen.append((threading.current_thread().name, len(self.gh.records(8)),
                             len(self.ws.spans)))
        d = self.make(SlowWS(measures=[QUIET]), timeout=0.05)
        d.log.sink = log
        results = {}

        def run(number):
            results[number] = d._run_tests((number, 'implement'), Path(f'/wt/issue-{number}'),
                                           1, 'npx jest')
        one = threading.Thread(target=run, args=(7,), name='action-7')
        one.start()
        started(self.ws.running)
        two = threading.Thread(target=run, args=(8,), name='action-8')
        two.start()
        one.join(10)
        two.join(10)
        self.assertGreaterEqual(len(seen), 2)
        # Every end of a wait is in the action of #8, before anything of #8 ran or was recorded.
        self.assertEqual({s[0] for s in seen}, {'action-8'})
        self.assertTrue(all(s[1] == 0 for s in seen))
        self.assertEqual(seen[0][2], 0)
        pending = [line for line in self.logs if 'reason capacity' in line]
        self.assertIn('no pass, no fail, no attempt spent; examined again in this action',
                      pending[0])
        self.assertIn('wait 2 of at most 0.05 s', pending[0])
        self.assertTrue(results[8][0])
        (second,) = self.gh.records(8, 'verification')
        self.assertEqual((second['outcome'], second['attempt']), ('pass', 1))
        self.assertEqual(second['tree_before'], 't1')
        self.assertEqual(second['measures']['wait_expired'], len(seen))
        self.assertGreaterEqual(second['measures']['wait_ms'], 50 * len(seen))
        self.assertGreaterEqual(second['duration_ms'], RUN * 1000 - 10)
        self.assertLess(second['duration_ms'], RUN * 1000 + second['measures']['wait_ms'])
        self.assertEqual(self.ws.timeouts, [0.05, 0.05])
        a, b = self.ws.spans
        self.assertFalse(overlap(a, b))
        # One run each in the history: a pending wait is no run, and no evidence to reuse.
        self.assertEqual(len(History(self.state).runs()), 2)
        self.assertFalse(d.capacity.busy())

    def cancellable(self, d, events):
        """The runner gives each thread the cancel event ``events`` holds under its name."""
        d.runner.cancel_event = lambda: events.get(threading.current_thread().name)

    def test_a_cancelled_wait_leaves_the_queue_without_a_verdict(self):
        """The cancellation of the turns of a thread (#521) ends its wait for the CPU before
        its limit: ``TurnCancelled``, nothing run nor recorded, the request out of the queue,
        and the next one gets the slot at the release of the holder."""
        d = self.make(SlowWS(measures=[QUIET]))
        cancel = threading.Event()
        self.cancellable(d, {'action-8': cancel})
        holder = d.capacity.request()  # another verification holds the slot
        self.assertTrue(d.capacity.wait(holder, 0))
        errors, results = {}, {}

        def run(number):
            try:
                results[number] = d._run_tests((number, 'implement'),
                                               Path(f'/wt/issue-{number}'), 1, 'npx jest')
            except BaseException as exc:  # recorded for the test
                errors[number] = exc
        with mock.patch('devloop.dispatcher.CANCEL_POLL_SECONDS', 0.01):
            two = threading.Thread(target=run, args=(8,), name='action-8')
            two.start()
            queued(d.capacity, 1)
            three = threading.Thread(target=run, args=(9,), name='action-9')
            three.start()
            queued(d.capacity, 2)
            cancel.set()
            two.join(5)
            self.assertFalse(two.is_alive())  # while the slot is still held
            self.assertIsInstance(errors[8], TurnCancelled)
            with d.capacity._ready:
                self.assertEqual(len(d.capacity._queue), 1)  # only #9 waits
            self.assertEqual(self.ws.spans, [])
            d.capacity.release()
            three.join(10)
        self.assertEqual(self.gh.records(8), [])
        self.assertEqual([command for command, _, _ in self.ws.spans], ['npx jest'])
        self.assertTrue(results[9][0])
        self.assertEqual(len(History(self.state).runs()), 1)
        self.assertFalse(d.capacity.busy())

    def test_a_cancelled_thread_does_not_wait(self):
        """A thread already cancelled when it asks for a busy slot leaves the queue at once."""
        d = self.make(SlowWS(measures=[QUIET]))
        cancel = threading.Event()
        cancel.set()
        self.cancellable(d, {'action-8': cancel})
        holder = d.capacity.request()
        self.assertTrue(d.capacity.wait(holder, 0))
        error = []

        def run():
            try:
                d._run_tests((8, 'implement'), Path('/wt/issue-8'), 1, 'npx jest')
            except TurnCancelled as exc:
                error.append(exc)
        thread = threading.Thread(target=run, name='action-8')
        thread.start()
        thread.join(5)
        self.assertEqual(len(error), 1)
        d.capacity.release()
        self.assertFalse(d.capacity.busy())
        self.assertEqual(self.ws.spans, [])

    def test_a_wait_cancelled_as_the_slot_frees_runs_nothing(self):
        """R3-1: the cancellation and the release of the holder both happen before the waiting
        thread wakes up, so the slot is free for it: ``TurnCancelled`` all the same, no command
        started, no verification nor run recorded, the request out of the queue."""
        d = self.make(SlowWS(measures=[QUIET]))
        cancel = threading.Event()
        self.cancellable(d, {'action-8': cancel})
        holder = d.capacity.request()
        self.assertTrue(d.capacity.wait(holder, 0))
        errors = []

        def run():
            try:
                d._run_tests((8, 'implement'), Path('/wt/issue-8'), 1, 'npx jest')
            except TurnCancelled as exc:
                errors.append(exc)
        with mock.patch('devloop.dispatcher.CANCEL_POLL_SECONDS', 60):  # only a notice wakes it
            thread = threading.Thread(target=run, name='action-8')
            thread.start()
            with asleep(d.capacity):
                cancel.set()
                d.capacity.release()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.ws.spans, [])
        self.assertEqual(self.gh.records(8), [])
        self.assertEqual(History(self.state).runs(), [])
        self.assertFalse(d.capacity.busy())

    def test_a_thread_cancelled_once_it_holds_the_slot_passes_it_on(self):
        """Cancelled right after the slot is given, before the command starts: no command, no
        verdict, and the slot goes back, so that the next verification runs."""
        d = self.make(SlowWS(measures=[QUIET]))
        cancel = threading.Event()
        self.cancellable(d, {'action-8': cancel})
        wait = d.capacity.wait

        def given_then_cancelled(*args, **kwargs):
            held = wait(*args, **kwargs)
            if held and threading.current_thread().name == 'action-8':
                cancel.set()
            return held
        d.capacity.wait = given_then_cancelled
        errors = []

        def run():
            try:
                d._run_tests((8, 'implement'), Path('/wt/issue-8'), 1, 'npx jest')
            except TurnCancelled as exc:
                errors.append(exc)
        thread = threading.Thread(target=run, name='action-8')
        thread.start()
        thread.join(5)
        self.assertEqual(len(errors), 1)
        self.assertEqual(self.ws.spans, [])
        self.assertEqual(self.gh.records(8), [])
        self.assertFalse(d.capacity.busy())
        passed, _, _ = d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'npx jest')
        self.assertTrue(passed)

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


class CancelEventTests(unittest.TestCase):
    def test_the_event_of_the_cancellable_block_of_this_thread(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner = AgentRunner(tmp, 60)
        event, other = threading.Event(), []
        self.assertIsNone(runner.cancel_event())
        with runner.cancellable(event):
            self.assertIs(runner.cancel_event(), event)
            thread = threading.Thread(target=lambda: other.append(runner.cancel_event()))
            thread.start()
            thread.join(5)
        self.assertEqual(other, [None])  # only the thread of the block
        self.assertIsNone(runner.cancel_event())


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
