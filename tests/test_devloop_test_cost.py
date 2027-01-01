"""The cost of the local tests (#761).

The dispatcher measures each local command it runs (the sampled memory peak of its processes, the
load and the memory available before and after, a signal, a timeout), records the measures in the
``verification`` record and in a bounded history of the project in the ``state_dir``, compares
each run with the thresholds of ``[test_cost]`` and with the median of the comparable runs, and
alerts the supervisor once per kind in a window: never a stop, never the operator's ping.
"""

import contextlib
import dataclasses
import errno
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import config, ledger, testcost
from devloop.config import RunPolicy
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.testcost import History, Meter, Thresholds, exceeded, run_record
from devloop.workspace import Workspace

from helpers import devloop_project
from test_devloop import CFG, FakeRunner, FakeWS
from test_devloop_ledger import LedgerGH, TreeWS

CFG_DATA = devloop_project.data()
GiB = 1024 ** 3

# The measures of a quiet run: below every default threshold.
QUIET = {'peak_memory_pct': 10.0, 'samples': 4, 'coverage': 'complete', 'load_before': 0.2,
         'load_after': 0.3, 'load_max': 0.4, 'mem_available_before_pct': 70.0,
         'mem_available_after_pct': 69.5, 'timeout': False, 'signal': None,
         'child_signal': None, 'shell_signal': None, 'oom_kills': 0}


def fake_proc(root, total_kib=8 * 1024 * 1024, available_kib=4 * 1024 * 1024, processes=(),
              oom_kills=None):
    """A ``/proc`` in ``root``: ``meminfo``, a ``vmstat`` with ``oom_kills``, and, for each
    ``(pid, ppid, rss_pages)`` or ``(pid, ppid, rss_pages, wait_status)`` (a zombie), a
    ``<pid>/stat``; a pid with rss None has a ``stat`` that cannot be parsed."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / 'meminfo').write_text(f'MemTotal:       {total_kib} kB\n'
                                  f'MemFree:        1 kB\n'
                                  f'MemAvailable:   {available_kib} kB\n')
    if oom_kills is not None:
        (root / 'vmstat').write_text(f'nr_free_pages 1\noom_kill {oom_kills}\npgfault 3\n')
    for pid, ppid, pages, *status in processes:
        (root / str(pid)).mkdir(exist_ok=True)
        # Fields 3 to 52 of a real ``stat``: the state, the parent, the RSS (24), the exit
        # status (52).
        fields = (['Z' if status else 'S', str(ppid)] + ['0'] * 19 + [str(pages)]
                  + ['0'] * 27 + [str(status[0] if status else 0)])
        text = (f'{pid} (a (b) c) ' + ' '.join(fields)) if pages is not None else 'garbage'
        (root / str(pid) / 'stat').write_text(text)
    return root


def host_loaded():
    """The host's load simulated far beyond every threshold, whatever its CPUs (#841)."""
    return mock.patch.object(os, 'getloadavg', return_value=(1000.0, 1000.0, 1000.0))


# The load per CPU a ``Meter`` on a fake ``/proc`` reads: injected, like the rest of its data,
# never the host's (#841).
FAKE_LOAD = 0.25


def inject_load(test, load=FAKE_LOAD):
    """For the rest of ``test``, the load a ``Meter`` reads is ``load``."""
    patcher = mock.patch.object(testcost, 'load_per_cpu', return_value=load)
    patcher.start()
    test.addCleanup(patcher.stop)


class MeterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.page = os.sysconf('SC_PAGE_SIZE')
        inject_load(self)

    def test_the_peak_is_the_sum_of_the_tree_of_the_command(self):
        # 100 (the shell) -> 101 -> 102; 200 is another process of the host, not counted.
        pages = GiB // self.page
        proc = fake_proc(self.tmp / 'proc', processes=[
            (100, 1, pages), (101, 100, pages), (102, 101, 2 * pages), (200, 1, 3 * pages)])
        self.assertEqual(testcost.tree_rss(100, proc), (4 * GiB, True))
        meter = Meter(proc)
        meter.sample(100)
        measures = meter.finish(0)
        self.assertEqual(measures['peak_memory_pct'], 50.0)  # 4 GiB of 8
        self.assertEqual((measures['samples'], measures['coverage']), (1, 'complete'))
        self.assertEqual(measures['mem_available_before_pct'], 50.0)
        self.assertEqual(measures['mem_available_after_pct'], 50.0)
        self.assertFalse(measures['timeout'])
        self.assertIsNone(measures['signal'])

    def test_a_process_that_cannot_be_read_makes_the_coverage_partial(self):
        proc = fake_proc(self.tmp / 'proc', processes=[(100, 1, 10), (101, 100, None)])
        meter = Meter(proc)
        meter.sample(100)
        self.assertEqual(meter.finish(0)['coverage'], 'partial')

    def test_without_samples_the_peak_is_not_reported_never_zero(self):
        meter = Meter(fake_proc(self.tmp / 'proc'))
        meter.sample(4242)  # gone already
        measures = meter.finish(0)
        self.assertIsNone(measures['peak_memory_pct'])
        self.assertEqual((measures['samples'], measures['coverage']), (0, 'none'))
        empty = Meter(self.tmp / 'nothing').finish(0)
        self.assertIsNone(empty['mem_available_before_pct'])
        self.assertIsNone(empty['peak_memory_pct'])

    def test_signals_established_hinted_and_timeouts_are_told_apart(self):
        proc = fake_proc(self.tmp / 'proc')
        killed = Meter(proc).finish(-9)
        self.assertEqual((killed['signal'], killed['shell_signal']), ('SIGKILL', None))
        hinted = Meter(proc).finish(137)  # the shell reports a command killed by SIGKILL
        self.assertEqual((hinted['signal'], hinted['shell_signal']), (None, 'SIGKILL'))
        failed = Meter(proc).finish(1)
        self.assertEqual((failed['signal'], failed['shell_signal']), (None, None))
        timed_out = Meter(proc).finish(None, timeout=True)
        self.assertEqual((timed_out['timeout'], timed_out['signal']), (True, None))

    def test_a_process_of_the_tree_terminated_by_a_signal_is_seen_while_a_zombie(self):
        # 100 (the shell) -> 101 (the runner) -> 102, killed by SIGKILL, not collected yet,
        # and 103, ended normally; 200, killed too, is another process of the host.
        proc = fake_proc(self.tmp / 'proc', processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 9), (103, 101, 0, 1 << 8),
            (200, 1, 0, 15)])
        meter = Meter(proc)
        meter.sample(100)
        # The runner collects it and ends with a plain failure: the signal stays.
        (proc / '102' / 'stat').unlink()
        (proc / '102').rmdir()
        meter.sample(100)
        measures = meter.finish(1)
        self.assertEqual((measures['signal'], measures['child_signal'],
                          measures['shell_signal']), (None, 'SIGKILL', None))
        self.assertEqual(measures['coverage'], 'complete')
        # Alerted with a sign of memory pressure, here an OOM kill (#869).
        pressed = dict(QUIET, **dict(measures, oom_kills=1))
        self.assertEqual(exceeded(pressed, [], Thresholds(), 100)['signal'],
                         {'signal': 'SIGKILL', 'source': 'process'})
        # A zombie that ended without a signal, or one outside the tree, is no signal.
        quiet = Meter(fake_proc(self.tmp / 'other', processes=[
            (100, 1, 10), (103, 100, 0, 1 << 8), (200, 1, 0, 9)]))
        quiet.sample(100)
        self.assertIsNone(quiet.finish(1)['child_signal'])

    def test_a_crash_after_a_sigkill_the_tests_send_is_still_alerted(self):
        """#869: a test kills a process of its tree with SIGKILL, then another process
        crashes with SIGSEGV, on a host without memory pressure: the SIGKILL seen first must
        not hide the crash, which is alerted."""
        proc = fake_proc(self.tmp / 'proc', available_kib=7 * 1024 * 1024, processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 9)])
        meter = Meter(proc)
        meter.sample(100)
        (proc / '102' / 'stat').unlink()
        (proc / '102').rmdir()
        fake_proc(proc, available_kib=7 * 1024 * 1024, processes=[(103, 101, 0, 11)])
        meter.sample(100)
        self.assertEqual(meter.ended, {102: 9, 103: 11})
        measures = meter.finish(1)
        self.assertEqual(measures['child_signal'], 'SIGSEGV')
        self.assertEqual(exceeded(dict(QUIET, **measures), [], Thresholds(), 100)['signal'],
                         {'signal': 'SIGSEGV', 'source': 'process'})
        # In the other order the crash, seen first, stays.
        proc = fake_proc(self.tmp / 'other', processes=[
            (100, 1, 10), (101, 100, 10), (103, 101, 0, 11), (102, 101, 0, 9)])
        meter = Meter(proc)
        meter.sample(100)
        self.assertEqual(meter.finish(1)['child_signal'], 'SIGSEGV')

    def test_a_sigterm_the_tests_send_is_no_signal_but_a_crash_after_it_is(self):
        """#911: a test stops a process of its tree with SIGTERM, as the `timeout` of coreutils
        does to the `gh` of ``test_devloop_outbox``, the runner passes and the host has no
        memory pressure: no ``signal`` alert. A process that crashes with SIGSEGV in the same
        run is still alerted, and a SIGTERM is given before a SIGKILL."""
        proc = fake_proc(self.tmp / 'proc', available_kib=7 * 1024 * 1024, processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 15)])
        meter = Meter(proc)
        meter.sample(100)
        measures = meter.finish(0)
        self.assertEqual(measures['child_signal'], 'SIGTERM')  # still in the record
        passed = run_record(testcost.SELECTION,'python3 -m unittest x', True, 1000,
                            dict(QUIET, **measures))
        self.assertNotIn('signal', exceeded(passed, [], Thresholds(), 100))
        # The same run, then a crash: the crash is recorded and alerted.
        proc = fake_proc(self.tmp / 'crash', available_kib=7 * 1024 * 1024, processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 15)])
        meter = Meter(proc)
        meter.sample(100)
        (proc / '102' / 'stat').unlink()
        (proc / '102').rmdir()
        fake_proc(proc, available_kib=7 * 1024 * 1024, processes=[(103, 101, 0, 11)])
        meter.sample(100)
        self.assertEqual(meter.ended, {102: 15, 103: 11})
        measures = meter.finish(0)
        self.assertEqual(measures['child_signal'], 'SIGSEGV')
        crashed = run_record(testcost.SELECTION,'python3 -m unittest x', True, 1000,
                             dict(QUIET, **measures))
        self.assertEqual(exceeded(crashed, [], Thresholds(), 100)['signal'],
                         {'signal': 'SIGSEGV', 'source': 'process'})
        # A SIGKILL seen first does not hide a SIGTERM, which a failed runner alerts.
        proc = fake_proc(self.tmp / 'both', processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 9), (103, 101, 0, 15)])
        meter = Meter(proc)
        meter.sample(100)
        self.assertEqual(meter.finish(1)['child_signal'], 'SIGTERM')

    def test_a_sigpipe_seen_first_does_not_hide_another_signal(self):
        """#934: a SIGPIPE of a pipeline of the tests, seen before a SIGSEGV of another process
        of the same run, does not hide it: the SIGSEGV is recorded and alerted."""
        proc = fake_proc(self.tmp / 'proc', available_kib=7 * 1024 * 1024, processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 13)])
        meter = Meter(proc)
        meter.sample(100)
        (proc / '102' / 'stat').unlink()
        (proc / '102').rmdir()
        fake_proc(proc, available_kib=7 * 1024 * 1024, processes=[(103, 101, 0, 11)])
        meter.sample(100)
        self.assertEqual(meter.ended, {102: 13, 103: 11})
        measures = meter.finish(0)
        self.assertEqual(measures['child_signal'], 'SIGSEGV')
        crashed = run_record(testcost.SELECTION, 'python3 -m unittest x', True, 1000,
                             dict(QUIET, **measures))
        self.assertEqual(exceeded(crashed, [], Thresholds(), 100)['signal'],
                         {'signal': 'SIGSEGV', 'source': 'process'})
        # A SIGKILL seen first does not hide a SIGPIPE, which a failed runner alerts.
        proc = fake_proc(self.tmp / 'both', processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 9), (103, 101, 0, 13)])
        meter = Meter(proc)
        meter.sample(100)
        self.assertEqual(meter.finish(1)['child_signal'], 'SIGPIPE')

    def test_a_sighup_seen_first_does_not_hide_another_signal(self):
        """#1252: a SIGHUP the tests send to a process group of theirs, seen before a SIGSEGV
        of another process of the same run, does not hide it: the SIGSEGV is recorded and
        alerted; and a SIGKILL seen first does not hide a SIGHUP."""
        proc = fake_proc(self.tmp / 'proc', available_kib=7 * 1024 * 1024, processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 1)])
        meter = Meter(proc)
        meter.sample(100)
        measures = meter.finish(0)
        self.assertEqual(measures['child_signal'], 'SIGHUP')  # still in the record
        passed = run_record(testcost.SELECTION, 'python3 -m unittest x', True, 1000,
                            dict(QUIET, **measures))
        self.assertNotIn('signal', exceeded(passed, [], Thresholds(), 100))
        proc = fake_proc(self.tmp / 'crash', available_kib=7 * 1024 * 1024, processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 1)])
        meter = Meter(proc)
        meter.sample(100)
        (proc / '102' / 'stat').unlink()
        (proc / '102').rmdir()
        fake_proc(proc, available_kib=7 * 1024 * 1024, processes=[(103, 101, 0, 11)])
        meter.sample(100)
        self.assertEqual(meter.ended, {102: 1, 103: 11})
        measures = meter.finish(0)
        self.assertEqual(measures['child_signal'], 'SIGSEGV')
        crashed = run_record(testcost.SELECTION, 'python3 -m unittest x', True, 1000,
                             dict(QUIET, **measures))
        self.assertEqual(exceeded(crashed, [], Thresholds(), 100)['signal'],
                         {'signal': 'SIGSEGV', 'source': 'process'})
        proc = fake_proc(self.tmp / 'both', processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 0, 9), (103, 101, 0, 1)])
        meter = Meter(proc)
        meter.sample(100)
        self.assertEqual(meter.finish(1)['child_signal'], 'SIGHUP')

    def test_the_oom_kills_of_the_kernel_during_the_run(self):
        proc = fake_proc(self.tmp / 'proc', oom_kills=3)
        meter = Meter(proc)
        (proc / 'vmstat').write_text('oom_kill 5\n')
        measures = meter.finish(1)
        self.assertEqual(measures['oom_kills'], 2)
        self.assertIsNone(measures['signal'])  # a count of the host, never a signal
        self.assertEqual(exceeded(dict(QUIET, **measures), [], Thresholds(), 100)['oom'],
                         {'count': 2})
        none = Meter(fake_proc(self.tmp / 'quiet', oom_kills=3)).finish(0)
        self.assertEqual(none['oom_kills'], 0)
        self.assertNotIn('oom', exceeded(dict(QUIET, **none), [], Thresholds(), 100))
        # Without the counter (no vmstat, an older kernel): not reported, never 0.
        self.assertIsNone(Meter(fake_proc(self.tmp / 'old')).finish(0)['oom_kills'])

    def test_a_sample_never_raises(self):
        meter = Meter(fake_proc(self.tmp / 'proc'))
        with mock.patch.object(testcost, 'tree_rss', side_effect=RuntimeError('boom')):
            meter.sample(1)
        self.assertEqual(meter.finish(0)['coverage'], 'none')

    def test_commands_run_one_after_the_other_merge_into_one_run(self):
        first = dict(QUIET, peak_memory_pct=20.0, load_before=0.1, mem_available_before_pct=80.0)
        second = dict(QUIET, peak_memory_pct=30.0, load_after=0.9, coverage='partial',
                      shell_signal='SIGKILL', mem_available_after_pct=40.0,
                      child_signal='SIGKILL', oom_kills=2)
        merged = testcost.merge([first, None, second])
        self.assertEqual((merged['child_signal'], merged['oom_kills']), ('SIGKILL', 2))
        self.assertEqual(merged['peak_memory_pct'], 30.0)
        self.assertEqual((merged['load_before'], merged['load_after']), (0.1, 0.9))
        self.assertEqual((merged['mem_available_before_pct'], merged['mem_available_after_pct']),
                         (80.0, 40.0))
        self.assertEqual((merged['coverage'], merged['samples']), ('partial', 8))
        self.assertEqual(merged['shell_signal'], 'SIGKILL')
        self.assertIsNone(testcost.merge([None]))
        # The OOM kill of a unit (#847): of any command; none without the units.
        self.assertIsNone(merged['unit_oom'])
        units = [dict(QUIET, unit_oom=False), dict(QUIET, unit_oom=True)]
        self.assertIs(testcost.merge(units)['unit_oom'], True)
        self.assertIs(testcost.merge(units[:1] * 2)['unit_oom'], False)
        # Its limit (#1174): of the first command the OOM killer stopped.
        self.assertIsNone(merged['unit_oom_limit'])
        limits = [dict(QUIET, unit_oom=False, unit_oom_limit=None),
                  dict(QUIET, unit_oom=True, unit_oom_limit='turns'),
                  dict(QUIET, unit_oom=True, unit_oom_limit='turn')]
        self.assertEqual(testcost.merge(limits)['unit_oom_limit'], 'turns')


class WorkspaceMeasureTests(unittest.TestCase):
    def test_the_test_command_is_measured_while_it_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertIsNone(ws.measures(tmp))
            script = ('import time; b = bytearray(64 * 1024 * 1024); time.sleep(1.2)')
            passed, _ = ws.run_tests(tmp, f'{sys.executable} -c "{script}"', 60)
            self.assertTrue(passed)
            measures = ws.measures(tmp)
            self.assertGreater(measures['samples'], 0)
            self.assertIn(measures['coverage'], ('complete', 'partial'))
            self.assertGreater(measures['peak_memory_pct'], 0)
            self.assertIsNotNone(measures['load_before'])
            self.assertFalse(measures['timeout'])

    def test_without_the_turn_units_the_oom_kills_of_the_host_alert_as_before(self):
        """#847: without the turn units the count of the host alerts ``oom``, as before."""
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(
                testcost, 'oom_kills', side_effect=[3, 5]):
            ws = Workspace(tmp, '.state', 'main')
            self.assertTrue(ws.run_tests(tmp, 'true', 60)[0])
            measures = ws.measures(tmp)
            self.assertEqual(measures['oom_kills'], 2)
            self.assertIsNone(measures['unit_oom'])
            self.assertEqual(exceeded(measures, [], Thresholds(), 100)['oom'], {'count': 2})

    def test_a_killed_shell_and_a_timeout_are_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertFalse(ws.run_tests(tmp, 'kill -9 $$', 60)[0])
            self.assertEqual(ws.measures(tmp)['signal'], 'SIGKILL')
            self.assertFalse(ws.run_tests(tmp, "bash -c 'kill -9 $$'; exit $?", 60)[0])
            self.assertEqual(ws.measures(tmp)['shell_signal'], 'SIGKILL')
            self.assertFalse(ws.run_tests(tmp, 'sleep 5', 1)[0])
            self.assertTrue(ws.measures(tmp)['timeout'])

    def test_the_children_a_timeout_kills_are_no_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertFalse(ws.run_tests(tmp, "bash -c 'sleep 5; true'", 1)[0])
            measures = ws.measures(tmp)
            self.assertEqual((measures['timeout'], measures['signal'],
                              measures['child_signal'], measures['shell_signal']),
                             (True, None, None, None))
            found = exceeded(dict(QUIET, **measures), [], Thresholds(), 100)
            self.assertIn('timeout', found)
            self.assertNotIn('signal', found)

    def runner(self, collect_after):
        """A runner that starts a worker, kills it with SIGKILL, collects it ``collect_after``
        seconds later and fails with a plain exit status 1."""
        script = ('import subprocess, sys, time; p = subprocess.Popen([\'sleep\', \'30\']); '
                  f'time.sleep(0.6); p.kill(); time.sleep({collect_after}); p.wait(); '
                  'sys.exit(1)')
        return f'{sys.executable} -c "{script}"'

    def test_a_worker_killed_while_the_runner_fails_with_status_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertFalse(ws.run_tests(tmp, self.runner(1), 60)[0])
            measures = ws.measures(tmp)
            self.assertEqual((measures['signal'], measures['child_signal'],
                              measures['shell_signal']), (None, 'SIGKILL', None))

    def test_a_worker_its_runner_collects_at_once_is_seen_through_its_pidfd(self):
        if not pidfd_exit_supported():
            self.skipTest('the kernel gives no exit status through a pidfd (Linux 6.15)')
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertFalse(ws.run_tests(tmp, self.runner(0), 60)[0])
            measures = ws.measures(tmp)
            self.assertGreater(measures['samples'], 0)
            self.assertEqual((measures['signal'], measures['child_signal'],
                              measures['shell_signal'], measures['timeout']),
                             (None, 'SIGKILL', None, False))
            pressed = dict(measures, mem_available_after_pct=10.0)  # #869
            self.assertEqual(exceeded(pressed, [], Thresholds(), 100)['signal'],
                             {'signal': 'SIGKILL', 'source': 'process'})

    def test_a_sigkill_the_tests_send_without_pressure_is_no_signal(self):
        """#869: a test that kills a process of its own tree with SIGKILL, as the suite of
        devloop does to try time limits and stops, on a host without memory pressure: the
        measure records it, the ``signal`` alert does not fire."""
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertFalse(ws.run_tests(tmp, self.runner(1), 60)[0])
            measures = ws.measures(tmp)
        self.assertEqual(measures['child_signal'], 'SIGKILL')  # still in the record
        # The host's memory as on #76: far from every threshold, whatever the real host has.
        quiet = dict(measures, peak_memory_pct=1.7, mem_available_before_pct=69.5,
                     mem_available_after_pct=67.9, oom_kills=0, load_max=0.4)
        self.assertNotIn('signal', exceeded(quiet, [], Thresholds(), 100))

    def test_workers_that_end_normally_are_no_signal(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            script = ('import subprocess, sys; subprocess.run([\'sleep\', \'0.6\']); '
                      'sys.exit(subprocess.run([\'false\']).returncode)')
            self.assertFalse(ws.run_tests(tmp, f'{sys.executable} -c "{script}"', 60)[0])
            measures = ws.measures(tmp)
            self.assertEqual((measures['signal'], measures['child_signal']), (None, None))


def pidfd_exit_supported():
    """Whether this kernel gives the exit status of a collected process through a pidfd."""
    if not hasattr(os, 'pidfd_open'):
        return False
    child = subprocess.Popen(['sleep', '30'])
    fd = os.pidfd_open(child.pid)
    try:
        child.kill()
        child.wait()
        return testcost.pidfd_exit(fd) is not None
    except OSError:
        return False
    finally:
        os.close(fd)


class PidfdTests(unittest.TestCase):
    """The pidfds of the processes of the tree, with a simulated kernel."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.opened = {}  # fd -> pid
        self.exits = {}  # pid -> exit status once collected
        self.closed = set()
        inject_load(self)

    def pidfd_open(self, pid):
        fd = os.open(os.devnull, os.O_RDONLY)
        self.opened[fd] = pid
        return fd

    def pidfd_exit(self, fd):
        return self.exits.get(self.opened[fd])

    def open_fds(self):
        return [fd for fd in self.opened if fd not in self.closed]

    def patched(self, **testcost_attrs):
        """The simulated kernel: ``os.pidfd_open``, ``testcost.pidfd_exit`` (or what
        ``testcost_attrs`` gives) and ``os.close``, which records the descriptors it closes."""
        real_close = os.close

        def close(fd):
            self.closed.add(fd)
            real_close(fd)
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(os, 'pidfd_open', self.pidfd_open, create=True))
        stack.enter_context(mock.patch.object(os, 'close', close))
        for name, value in dict({'pidfd_exit': self.pidfd_exit}, **testcost_attrs).items():
            stack.enter_context(mock.patch.object(testcost, name, value))
        return stack

    def test_a_process_collected_between_two_samples_is_read_through_its_pidfd(self):
        # 100 (the shell) -> 101 (the runner) -> 102, 103 (workers). 102 is killed and
        # collected at once, 103 ends normally: neither is ever seen a zombie.
        proc = fake_proc(self.tmp / 'proc', processes=[
            (100, 1, 10), (101, 100, 10), (102, 101, 10), (103, 101, 10), (200, 1, 10)])
        with self.patched():
            meter = Meter(proc, pidfds=True)
            meter.sample(100)
            self.assertEqual(sorted(self.opened.values()), [101, 102, 103])  # not 100, not 200
            for pid, status in ((102, 9), (103, 1 << 8)):
                self.exits[pid] = status
                (proc / str(pid) / 'stat').unlink()
                (proc / str(pid)).rmdir()
            meter.sample(100)
            self.assertEqual(len(self.open_fds()), 1)  # the runner's, still running
            measures = meter.finish(1)
        self.assertEqual((measures['signal'], measures['child_signal'],
                          measures['shell_signal']), (None, 'SIGKILL', None))
        self.assertEqual(self.open_fds(), [])

    def test_the_processes_killed_by_a_timeout_are_no_signal(self):
        # 101 is still running at the last sample; the timeout kills the group with SIGKILL.
        # The host is loaded far beyond the threshold: the test does not read it (#841).
        proc = fake_proc(self.tmp / 'proc', processes=[(100, 1, 10), (101, 100, 10)])
        with self.patched(), host_loaded():
            meter = Meter(proc, pidfds=True)
            meter.sample(100)
            self.exits[101] = 9
            measures = meter.finish(None, timeout=True)
        self.assertEqual((measures['timeout'], measures['signal'], measures['child_signal']),
                         (True, None, None))
        self.assertEqual(measures['load_max'], FAKE_LOAD)
        self.assertEqual(self.open_fds(), [])
        self.assertEqual(list(exceeded(dict(QUIET, **measures), [], Thresholds(), 100)),
                         ['timeout'])

    def test_at_most_watch_limit_pidfds(self):
        proc = fake_proc(self.tmp / 'proc', processes=[(100, 1, 10)] + [
            (pid, 100, 1) for pid in range(101, 106)])
        with self.patched(WATCH_LIMIT=3):
            meter = Meter(proc, pidfds=True)
            meter.sample(100)
            self.assertEqual(len(self.open_fds()), 3)
            meter.finish(0)
        self.assertEqual(self.open_fds(), [])

    def test_a_kernel_without_the_exit_status_leaves_the_zombies(self):
        proc = fake_proc(self.tmp / 'proc', processes=[(100, 1, 10), (101, 100, 0, 15)])
        old = OSError(errno.ENOTTY, 'Inappropriate ioctl for device')
        with self.patched(pidfd_exit=mock.Mock(side_effect=old)):
            meter = Meter(proc, pidfds=True)
            meter.sample(100)
            self.assertEqual(self.open_fds(), [])  # closed at once, watched no more
            self.assertEqual(meter.finish(1)['child_signal'], 'SIGTERM')

    def test_a_fake_proc_is_not_watched_by_default(self):
        proc = fake_proc(self.tmp / 'proc', processes=[(100, 1, 10), (101, 100, 10)])
        with self.patched():
            meter = Meter(proc)
            meter.sample(100)
            meter.finish(0)
        self.assertEqual(self.opened, {})


class ThresholdTests(unittest.TestCase):
    """Each threshold, with simulated measures: beyond it a kind, below it none."""

    def run_of(self, duration_ms=1000, category='full', command='make test', passed=True,
               **measures):
        return run_record(category, command, passed, duration_ms, dict(QUIET, **measures),
                          at=1000)

    def test_below_every_threshold_nothing(self):
        history = [self.run_of() for _ in range(10)]
        self.assertEqual(exceeded(self.run_of(1400), history, Thresholds(), 100), {})

    def test_each_threshold(self):
        history = [self.run_of(1000) for _ in range(10)]
        cases = {
            'duration': (self.run_of(81_000), {'percent': 81}),
            'growth': (self.run_of(1600), {'percent': 60}),
            'memory': (self.run_of(peak_memory_pct=76.0), {'percent': 76.0}),
            'signal': (self.run_of(signal='SIGKILL'), {'signal': 'SIGKILL', 'source': 'shell'}),
            'oom': (self.run_of(oom_kills=1), {'count': 1}),
            'timeout': (self.run_of(timeout=True), {}),
            'load': (self.run_of(load_max=1.5), {'load': 1.5}),
        }
        for kind, (run, detail) in cases.items():
            with self.subTest(kind=kind):
                found = exceeded(run, history, Thresholds(), 100)
                self.assertEqual(found.get(kind), detail)
        hint = exceeded(self.run_of(shell_signal='SIGKILL'), history, Thresholds(), 100)
        self.assertEqual(hint['signal'], {'signal': 'SIGKILL', 'source': 'hint'})
        child = exceeded(self.run_of(child_signal='SIGSEGV', shell_signal='SIGKILL'), history,
                         Thresholds(), 100)
        self.assertEqual(child['signal'], {'signal': 'SIGSEGV', 'source': 'process'})
        # In a turn unit only its own OOM kill alerts, not the count of the host (#847).
        self.assertNotIn('oom', exceeded(self.run_of(oom_kills=1, unit_oom=False), history,
                                         Thresholds(), 100))
        self.assertEqual(exceeded(self.run_of(oom_kills=1, unit_oom=True), history,
                                  Thresholds(), 100)['oom'], {'count': 1, 'source': 'unit'})
        # The count of the host when it has one, at least the kill of the unit.
        self.assertEqual(exceeded(self.run_of(oom_kills=3, unit_oom=True), history,
                                  Thresholds(), 100)['oom'], {'count': 3, 'source': 'unit'})
        self.assertEqual(exceeded(self.run_of(oom_kills=None, unit_oom=True), history,
                                  Thresholds(), 100)['oom'], {'count': 1, 'source': 'unit'})
        # The limit the helper established (#1174); none when it is not established.
        # A global OOM of the host (#1233) is a field of its own, not a limit.
        for limit, detail in (('turn', {'limit': 'turn'}), ('turns', {'limit': 'turns'}),
                              ('host', {'host': True}), ('unknown', {}), (None, {})):
            with self.subTest(limit=limit):
                found = exceeded(self.run_of(oom_kills=2, unit_oom=True, unit_oom_limit=limit),
                                 history, Thresholds(), 100)
                self.assertEqual(found['oom'], {'count': 2, 'source': 'unit', **detail})
        self.assertEqual(set(testcost.KINDS), set(cases))
        # Just below each threshold: nothing.
        self.assertEqual(exceeded(self.run_of(80_000), [], Thresholds(), 100), {})
        for run in (self.run_of(1500), self.run_of(peak_memory_pct=75.0),
                    self.run_of(load_max=1.0)):
            self.assertEqual(exceeded(run, history, Thresholds(), 100), {})

    def test_a_sigkill_of_a_process_of_the_tests_needs_a_sign_of_pressure(self):
        """#869: a SIGKILL of a process of the tests alone is what the suite sends to its own
        processes; one from outside the tree, the OOM killer or the memory limit of the unit,
        comes with a sign of pressure, and is alerted."""
        killed = {'child_signal': 'SIGKILL'}
        self.assertNotIn('signal', exceeded(self.run_of(**killed), [], Thresholds(), 100))
        # Not measured is no sign either.
        unknown = self.run_of(**killed, peak_memory_pct=None, mem_available_before_pct=None,
                              mem_available_after_pct=None, oom_kills=None)
        self.assertNotIn('signal', exceeded(unknown, [], Thresholds(), 100))
        alerted = {'signal': 'SIGKILL', 'source': 'process'}
        for sign in ({'oom_kills': 1}, {'unit_oom': True, 'oom_kills': 0},
                     {'unit_oom': False, 'oom_kills': 2}, {'peak_memory_pct': 76.0},
                     {'mem_available_before_pct': 24.9}, {'mem_available_after_pct': 3.0}):
            with self.subTest(sign=sign):
                found = exceeded(self.run_of(**killed, **sign), [], Thresholds(), 100)
                self.assertEqual(found['signal'], alerted)
        # Just at the edge of the thresholds: no sign.
        edge = self.run_of(**killed, peak_memory_pct=75.0, mem_available_after_pct=25.0)
        self.assertNotIn('signal', exceeded(edge, [], Thresholds(), 100))
        # The edge follows ``memory_percent``.
        strict = Thresholds(memory_percent=50)
        self.assertEqual(exceeded(self.run_of(**killed, mem_available_after_pct=49.0), [],
                                  strict, 100)['signal'], alerted)
        # Any other signal of a process, the shell's and the hint are alerted as before.
        for run, detail in ((self.run_of(child_signal='SIGSEGV'), ('SIGSEGV', 'process')),
                            (self.run_of(signal='SIGKILL', **killed), ('SIGKILL', 'shell')),
                            (self.run_of(shell_signal='SIGKILL', **killed),
                             ('SIGKILL', 'hint'))):
            with self.subTest(run=detail):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'],
                                 dict(zip(('signal', 'source'), detail)))

    def test_a_sigterm_of_a_process_of_the_tests_needs_pressure_or_a_failed_runner(self):
        # #911: what the tests send to try the time limit of a command, with a runner that
        # passed and no sign of memory pressure, is no alert.
        stopped = {'child_signal': 'SIGTERM'}
        self.assertNotIn('signal', exceeded(self.run_of(**stopped), [], Thresholds(), 100))
        alerted = {'signal': 'SIGTERM', 'source': 'process'}
        for run in (self.run_of(passed=False, **stopped),
                    self.run_of(oom_kills=1, **stopped),
                    self.run_of(mem_available_after_pct=10.0, **stopped)):
            with self.subTest(run=run):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'], alerted)
        # The shell's SIGTERM and its hint are alerted as before.
        for run, source in ((self.run_of(signal='SIGTERM', **stopped), 'shell'),
                            (self.run_of(shell_signal='SIGTERM', **stopped), 'hint')):
            with self.subTest(source=source):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'],
                                 {'signal': 'SIGTERM', 'source': source})

    def test_a_sigpipe_of_a_process_of_the_tests_needs_pressure_or_a_failed_runner(self):
        # #934: a pipeline whose reader closes first (`... | head`) ends its writer with
        # SIGPIPE: with a runner that passed and no sign of memory pressure, no alert.
        piped = {'child_signal': 'SIGPIPE'}
        self.assertNotIn('signal', exceeded(self.run_of(**piped), [], Thresholds(), 100))
        alerted = {'signal': 'SIGPIPE', 'source': 'process'}
        for run in (self.run_of(passed=False, **piped),
                    self.run_of(oom_kills=1, **piped)):
            with self.subTest(run=run):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'], alerted)
        # The shell's SIGPIPE and its hint are alerted as before.
        for run, source in ((self.run_of(signal='SIGPIPE', **piped), 'shell'),
                            (self.run_of(shell_signal='SIGPIPE', **piped), 'hint')):
            with self.subTest(source=source):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'],
                                 {'signal': 'SIGPIPE', 'source': source})

    def test_a_sighup_of_a_process_of_the_tests_needs_pressure_or_a_failed_runner(self):
        # #1252: the suite sends SIGHUP to the process groups of its fakes, as the end of a
        # role's session does (`test_ops_wait`, `fake_agy_usage`): with a runner that passed
        # and no sign of memory pressure, no alert.
        hung_up = {'child_signal': 'SIGHUP'}
        self.assertNotIn('signal', exceeded(self.run_of(**hung_up), [], Thresholds(), 100))
        alerted = {'signal': 'SIGHUP', 'source': 'process'}
        for run in (self.run_of(passed=False, **hung_up),
                    self.run_of(oom_kills=1, **hung_up),
                    self.run_of(mem_available_after_pct=10.0, **hung_up)):
            with self.subTest(run=run):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'], alerted)
        # The shell's SIGHUP and its hint are alerted as before.
        for run, source in ((self.run_of(signal='SIGHUP', **hung_up), 'shell'),
                            (self.run_of(shell_signal='SIGHUP', **hung_up), 'hint')):
            with self.subTest(source=source):
                self.assertEqual(exceeded(run, [], Thresholds(), 100)['signal'],
                                 {'signal': 'SIGHUP', 'source': source})

    def test_configured_thresholds_replace_the_defaults(self):
        strict = Thresholds(duration_percent=10, growth_percent=5, memory_percent=5,
                            load_per_cpu=0.1)
        history = [self.run_of(1000) for _ in range(10)]
        self.assertEqual(set(exceeded(self.run_of(11_000), history, strict, 100)),
                         {'duration', 'growth', 'memory', 'load'})

    def test_growth_compares_only_comparable_successful_runs(self):
        few = [self.run_of(1000) for _ in range(testcost.MEDIAN_MIN - 1)]
        self.assertEqual(exceeded(self.run_of(5000), few, Thresholds(), 100), {})
        others = ([self.run_of(1000, category='selection') for _ in range(10)]
                  + [self.run_of(1000, command='other') for _ in range(10)]
                  + [self.run_of(1000, passed=False) for _ in range(10)]
                  + [self.run_of(1000, timeout=True) for _ in range(10)])
        self.assertEqual(exceeded(self.run_of(5000), others, Thresholds(), 100), {})
        # The median of the latest MEDIAN_OF: older, faster runs do not count.
        history = ([self.run_of(100) for _ in range(30)]
                   + [self.run_of(1000) for _ in range(testcost.MEDIAN_OF)])
        self.assertEqual(exceeded(self.run_of(1400), history, Thresholds(), 100), {})
        # A failed run is never a growth.
        self.assertEqual(exceeded(self.run_of(5000, passed=False), history, Thresholds(), 100),
                         {})


class HistoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.now = 1_000_000.0

    def run_of(self, **measures):
        return run_record('full', 'make test', True, 1000, dict(QUIET, **measures), at=self.now)

    def test_every_run_is_recorded_and_the_history_is_bounded(self):
        history = History(self.state, clock=lambda: self.now)
        for i in range(testcost.HISTORY_LIMIT + 15):
            history.add(dict(self.run_of(), n=i), Thresholds(), 100)
        runs = History(self.state).runs()  # from the file
        self.assertEqual(len(runs), testcost.HISTORY_LIMIT)
        self.assertEqual(runs[-1]['n'], testcost.HISTORY_LIMIT + 14)
        self.assertEqual(runs[0]['n'], 15)
        data = json.loads((self.state / testcost.FILE).read_text())
        self.assertEqual(len(data['runs']), testcost.HISTORY_LIMIT)
        # Relative values and a digest of the command, never its text nor a path.
        self.assertNotIn('make test', (self.state / testcost.FILE).read_text())

    @staticmethod
    def settle(history):
        for entry in history.pending():
            history.settle(entry['key'])

    def test_one_alert_per_kind_in_the_window(self):
        history = History(self.state, clock=lambda: self.now)
        for kind, run in (('memory', self.run_of(peak_memory_pct=90.0)),
                          ('timeout', self.run_of(timeout=True))):
            with self.subTest(kind=kind):
                self.assertEqual(list(history.add(run, Thresholds(), 100)), [kind])
                self.settle(history)
                self.now += 3600
                self.assertEqual(history.add(run, Thresholds(), 100), {})
                # Persistent: a restart does not alert it again in the window.
                again = History(self.state, clock=lambda: self.now)
                self.assertEqual(again.add(run, Thresholds(), 100), {})
                self.now += 24 * 3600
                self.assertEqual(list(again.add(run, Thresholds(), 100)), [kind])
                self.settle(again)
        self.assertEqual(set(history.alerts()), {'memory', 'timeout'})
        # A shorter window, from the configuration.
        self.now += 2 * 3600
        short = Thresholds(window_hours=1)
        self.assertEqual(list(history.add(self.run_of(peak_memory_pct=90.0), short, 100)),
                         ['memory'])

    def test_a_pending_alert_is_not_due_again_until_settled(self):
        history = History(self.state, clock=lambda: self.now)
        run = self.run_of(peak_memory_pct=90.0)
        self.assertEqual(list(history.add(run, Thresholds(), 100, 7)), ['memory'])
        (entry,) = History(self.state).pending()  # persistent, with a stable key
        self.assertEqual((entry['due'], entry['number']), ({'memory': {'percent': 90.0}}, 7))
        self.assertEqual(history.alerts(), {})  # not alerted yet
        self.now += 48 * 3600  # still pending past the window: still one
        self.assertEqual(history.add(run, Thresholds(), 100), {})
        self.assertEqual([p['key'] for p in history.pending()], [entry['key']])
        history.settle(entry['key'])
        self.assertEqual(history.pending(), [])
        # Alerted from the time of its run: past the window already, due again.
        self.assertEqual(history.alerts()['memory']['at'], entry['at'])
        self.assertEqual(list(history.add(run, Thresholds(), 100)), ['memory'])

    def test_below_the_thresholds_no_alert(self):
        history = History(self.state, clock=lambda: self.now)
        for _ in range(10):
            self.assertEqual(history.add(self.run_of(), Thresholds(), 100), {})
        self.assertEqual((history.alerts(), history.pending()), ({}, []))

    def test_an_unreadable_file_counts_as_empty(self):
        (self.state / testcost.FILE).write_text('{not json')
        history = History(self.state)
        self.assertEqual(history.runs(), [])
        history.add(self.run_of(), Thresholds(), 100)
        self.assertEqual(len(history.runs()), 1)

    def test_without_state_dir_in_memory(self):
        history = History()
        history.add(self.run_of(), Thresholds(), 100)
        self.assertEqual(len(history.runs()), 1)


class MeasuredWS(FakeWS):
    """A FakeWS whose test commands have the simulated measures of ``measures``, in order."""

    def __init__(self, measures=(QUIET,), **kw):
        super().__init__(**kw)
        self.queue = list(measures)
        self.last = None

    def run_tests(self, path, command, timeout):
        self.last = self.queue.pop(0) if len(self.queue) > 1 else self.queue[0]
        return super().run_tests(path, command, timeout)

    def measures(self, path):
        return self.last


class MeasuredTreeWS(TreeWS, MeasuredWS):
    pass


class DispatcherAlertTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.now = 1_000_000.0
        self.logs = []
        self.notifier = mock.Mock()

    def make(self, measures, alert_issue=99, ws=None, led=False):
        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=alert_issue))
        self.gh = LedgerGH()
        self.ws = ws or MeasuredWS(measures)
        return Dispatcher(cfg, self.gh, self.ws, FakeRunner(), log=self.logs.append,
                          ledger=Ledger(self.gh) if led else None, notifier=self.notifier,
                          test_cost=History(self.state, clock=lambda: self.now))

    def alerts(self):
        return [body for number, body in self.gh.comments if number == 99]

    def test_a_threshold_beyond_alerts_the_supervisor_once_in_the_window(self):
        d = self.make([dict(QUIET, peak_memory_pct=90.0)])
        for _ in range(3):
            passed, _, _ = d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1,
                                        CFG.test_cmd)
            self.assertTrue(passed)  # never a stop
        (body,) = self.alerts()
        self.assertIn('`memory`', body)
        self.assertIn('90.0%', body)
        self.assertIn('#7', body)
        self.assertNotIn('@', body.split('-->')[-1])  # nobody mentioned
        self.notifier.notify.assert_not_called()  # no ping to the operator
        self.assertEqual(len(History(self.state).runs()), 3)
        # Past the window, a new one.
        self.now += 25 * 3600
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertEqual(len(self.alerts()), 2)

    def test_each_kind_is_alerted_on_its_own(self):
        d = self.make([dict(QUIET, peak_memory_pct=90.0), dict(QUIET, load_max=3.0),
                       dict(QUIET, load_max=3.0, peak_memory_pct=95.0)])
        for _ in range(3):
            d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        first, second = self.alerts()
        self.assertIn('`memory`', first)
        self.assertNotIn('`load`', first)
        self.assertIn('`load`', second)
        self.assertNotIn('`memory`', second)

    def test_the_oom_alert_says_whose_the_kill_is(self):
        """#847: the OOM kill of the unit of the command, or the count of the host, whose it
        does not say; an OOM kill elsewhere with the units, no alert."""
        d = self.make([dict(QUIET, oom_kills=1, unit_oom=False),
                       dict(QUIET, oom_kills=1, unit_oom=True)])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertEqual(self.alerts(), [])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        (body,) = self.alerts()
        self.assertIn("ha fermato l'unità del comando (`Result=oom-kill`)", body)
        self.assertIn('non è accertato', body)  # no limit established
        self.assertNotIn('non dice di chi', body)
        self.state.joinpath(testcost.FILE).unlink()
        d = self.make([dict(QUIET, oom_kills=2)])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertIn('ha terminato 2 processi', self.alerts()[0])
        self.assertIn('non dice di chi', self.alerts()[0])

    def test_the_oom_alert_of_the_unit_names_the_limit(self):
        """#1174: the alert ``oom`` of the unit says which limit made the OOM killer act, the
        one of the turn or the one the turns of the host share, or that it is not
        established; the count of the host stays as context."""
        cases = {'turn': ('oltre il limite di memoria del turno', 'TURNS_MEMORY_MAX'),
                 'turns': ("comune ai turni dell'host (`TURNS_MEMORY_MAX`), non quello del turno",
                           'oltre il limite di memoria del turno'),
                 # #1233: the memory of the whole host, not a limit of the turns.
                 'host': ("è finita la memoria dell'host intero (un OOM globale), non oltre il "
                          'limite di memoria del turno', 'non è accertato'),
                 'unknown': ('non è accertato', 'oltre il limite di memoria del turno')}
        for limit, (said, unsaid) in cases.items():
            with self.subTest(limit=limit):
                path = self.state.joinpath(testcost.FILE)
                if path.exists():
                    path.unlink()
                d = self.make([dict(QUIET, oom_kills=2, unit_oom=True, unit_oom_limit=limit)])
                d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
                body = self.alerts()[-1]
                self.assertIn(said, body)
                self.assertNotIn(unsaid, body)
                self.assertNotIn('devloop-turn-', body)  # no detail of the host

    def test_a_pending_oom_alert_of_the_unit_is_rendered_by_the_code_before_it(self):
        """#847, a revert: an alert ``oom`` of the unit still pending in the history, as when
        its publication failed, is rendered by the text of ``oom`` before #847 too, which reads
        ``count``: it is not stuck there, holding back the next ones."""
        from devloop.dispatcher import TEXTS
        d = self.make([dict(QUIET, oom_kills=1, unit_oom=True)])
        with mock.patch.object(d, '_publish_alert', side_effect=RuntimeError('down')):
            d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        (entry,) = d.test_cost.pending()
        self.assertEqual(list(entry['due']), ['oom'])
        # The text of ``oom`` the dispatcher before #847 chose, with its fields.
        text = TEXTS.texts(CFG.language)('test_cost_oom', **entry['due']['oom'])
        self.assertIn('ha terminato 1 processi', text)

    def test_a_pending_alert_of_a_global_oom_is_rendered_by_the_code_before_it(self):
        """#1233, a revert: a pending alert ``oom`` of a global OOM of the host has no
        ``limit``, which a dispatcher before #1233 would turn into a text it does not have: it
        renders it with the text of the limit not established, and it is not stuck."""
        from devloop.dispatcher import TEXTS
        d = self.make([dict(QUIET, oom_kills=1, unit_oom=True, unit_oom_limit='host')])
        with mock.patch.object(d, '_publish_alert', side_effect=RuntimeError('down')):
            d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        (entry,) = d.test_cost.pending()
        detail = entry['due']['oom']
        self.assertEqual(detail, {'count': 1, 'source': 'unit', 'host': True})
        # The key the dispatcher before #1233 chose: no ``limit``, the text of ``unit``.
        text = TEXTS.texts(CFG.language)('test_cost_oom_unit', **detail)
        self.assertIn('non è accertato', text)

    def test_a_sigkill_the_tests_send_alerts_only_with_a_sign_of_pressure(self):
        """#869: a selection whose tests kill their own processes, on a host without memory
        pressure, alerts nothing; with an OOM kill during the run, ``signal`` too."""
        d = self.make([dict(QUIET, child_signal='SIGKILL'),
                       dict(QUIET, child_signal='SIGKILL', oom_kills=1)])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'python3 -m unittest x')
        self.assertEqual(self.alerts(), [])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'python3 -m unittest x')
        (body,) = self.alerts()
        self.assertIn('`signal`: `SIGKILL` ha terminato un processo dei test', body)
        self.assertIn('`oom`', body)

    def test_a_sigterm_the_tests_send_alerts_nothing_but_a_crash_does(self):
        """#911: a selection that passes, whose tests stop a process of theirs with SIGTERM,
        on a host without memory pressure (as on #76 for #909), alerts nothing; a process
        terminated by SIGSEGV alerts ``signal``."""
        d = self.make([dict(QUIET, child_signal='SIGTERM', peak_memory_pct=1.7,
                            mem_available_before_pct=71.0, mem_available_after_pct=60.0),
                       dict(QUIET, child_signal='SIGSEGV')])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'python3 -m unittest x')
        self.assertEqual(self.alerts(), [])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'python3 -m unittest x')
        (body,) = self.alerts()
        self.assertIn('`signal`: `SIGSEGV` ha terminato un processo dei test', body)

    def test_below_the_thresholds_no_alert(self):
        d = self.make([QUIET])
        for _ in range(10):
            d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertEqual(self.alerts(), [])
        self.assertEqual(len(History(self.state).runs()), 10)
        self.assertFalse([line for line in self.logs if 'WARNING' in line])

    def test_without_alert_issue_the_alert_stays_in_the_state_dir_and_the_log(self):
        d = self.make([dict(QUIET, timeout=True)], alert_issue=0)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertEqual(self.gh.comments, [])
        warnings = [line for line in self.logs if 'WARNING' in line]
        self.assertEqual(len(warnings), 1)
        self.assertIn('no [run].alert_issue', warnings[0])
        self.assertIn('timeout', History(self.state).alerts())

    def test_a_publication_that_certainly_failed_is_published_again_once(self):
        d = self.make([dict(QUIET, peak_memory_pct=90.0)])
        self.gh.fail = lambda body: True
        passed, _, _ = d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertTrue(passed)  # never a stop
        self.assertTrue([line for line in self.logs
                         if 'could not be published (GitHubError): tried again' in line])
        self.assertEqual(self.alerts(), [])
        history = History(self.state)
        (entry,) = history.pending()
        self.assertNotIn('memory', history.alerts())  # not silenced: never published
        # GitHub answers again; the next run beyond the same threshold publishes it, once.
        self.gh.fail = None
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        (body,) = self.alerts()
        self.assertIn('`memory`', body)
        self.assertIn('#7', body)
        self.assertEqual(len(history.runs()), 2)
        self.assertEqual(history.pending(), [])
        self.assertEqual(history.alerts()['memory']['at'], entry['at'])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertEqual(len(self.alerts()), 1)  # then silent in the window

    def test_a_failed_publication_is_tried_again_at_the_next_tick(self):
        d = self.make([dict(QUIET, timeout=True)])
        self.gh.fail = lambda body: True
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        d._flush_test_cost()  # still failing: still pending
        self.assertEqual((self.alerts(), len(History(self.state).pending())), ([], 1))
        self.gh.fail = None
        d.tick()
        self.assertEqual(len(self.alerts()), 1)
        self.assertIn('`timeout`', self.alerts()[0])
        self.assertEqual(History(self.state).pending(), [])

    def test_an_alert_with_an_uncertain_outcome_is_left_to_the_outbox(self):
        from types import SimpleNamespace

        from test_devloop_outbox import OutboxGH, make
        gh = OutboxGH()
        gh.uncertain_writes, gh.read_fails = ['applied'], 1
        box, client = make(gh, journal=Ledger(None, state_dir=self.state).journal)
        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=99))
        d = Dispatcher(cfg, client, MeasuredWS([QUIET]), FakeRunner(), log=self.logs.append,
                       identities=SimpleNamespace(outbox=box),
                       test_cost=History(self.state, clock=lambda: self.now))
        d._test_cost((7, 'implement'), 'full', 'make test', True, 1000,
                     dict(QUIET, peak_memory_pct=90.0))
        self.assertEqual(len(gh.bodies(99)), 1)
        self.assertTrue([line for line in self.logs
                         if 'has an uncertain outcome (GitHubUncertain)' in line])
        (entry,) = History(self.state).pending()
        self.assertEqual(box.alerts(), {entry['key']: 'uncertain'})
        d._flush_test_cost()  # the next tick, before the outbox settles it
        self.assertEqual(len(gh.bodies(99)), 1)
        self.assertEqual(box.resume(), [])
        d._flush_test_cost()
        self.assertIn('  alert of the cost of the local tests found published on #99: '
                      'recorded in the state_dir', self.logs)
        self.assertEqual(History(self.state).pending(), [])
        self.assertIn('memory', History(self.state).alerts())
        self.assertEqual(len(gh.sent), 1)  # one POST in all

    def test_each_command_is_compared_on_its_own(self):
        """R1-2: a command near its time limit followed by a short one is beyond
        ``duration_percent`` of its own limit, and each command has its own history."""
        clock = [0.0]

        class Timed(MeasuredWS):
            def run_tests(self, path, command, timeout):
                clock[0] += {'slow': 90, 'fast': 1}[command]
                return super().run_tests(path, command, timeout)

        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=99), test_timeout_seconds=100)
        self.gh = LedgerGH()
        d = Dispatcher(cfg, self.gh, Timed([QUIET]), FakeRunner(), log=self.logs.append,
                       test_cost=History(self.state, clock=lambda: self.now))
        with mock.patch('devloop.dispatcher.time.monotonic', lambda: clock[0]):
            passed, _, _ = d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1,
                                        ['slow', 'fast'])
        self.assertTrue(passed)
        runs = History(self.state).runs()
        self.assertEqual([(r['command'], r['duration_ms']) for r in runs],
                         [(testcost.command_key('slow'), 90_000),
                          (testcost.command_key('fast'), 1000)])
        (body,) = self.alerts()
        self.assertIn('`duration`: il 90%', body)
        self.assertIn('durata 90.0 s', body)

    def test_runs_are_categorised(self):
        d = self.make([QUIET])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'python3 -m unittest x')
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, ['a', 'b'], retried=['t.x'])
        runs = History(self.state).runs()
        self.assertEqual([r['category'] for r in runs], ['full', 'selection', 'retry', 'retry'])
        self.assertEqual([r['command'] for r in runs[-2:]],
                         [testcost.command_key('a'), testcost.command_key('b')])

    def test_the_verification_record_holds_the_measures(self):
        measured = dict(QUIET, peak_memory_pct=42.5, shell_signal='SIGKILL')
        ws = MeasuredTreeWS(measures=[measured])
        d = self.make(None, ws=ws, led=True)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        (record,) = self.gh.records(7, 'verification')
        # The wait for the CPU joins the measures of the command (#1200): none here. Only the
        # step that prepares waits for disk space (#1257): not reported for a test command.
        self.assertEqual(record['measures'], {k: dict(measured, wait_ms=0, wait_expired=0,
                                                      disk_wait_ms=None)[k]
                                              for k in ledger.MEASURES})
        body = self.gh.thread[7][-1]['body']
        self.assertIn('42.5', body)
        self.assertIn('Load per CPU prima', body)
        self.assertIn('Segnale di un comando della shell (indizio)', body)

    def test_without_a_history_nothing_is_kept_nor_alerted(self):
        cfg = dataclasses.replace(CFG, run=RunPolicy(alert_issue=99))
        gh = LedgerGH()
        d = Dispatcher(cfg, gh, MeasuredWS([dict(QUIET, timeout=True)]), FakeRunner(),
                       log=self.logs.append)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertEqual(gh.comments, [])


class LedgerRenderTests(unittest.TestCase):
    def test_a_value_not_measured_reads_not_reported(self):
        gh = LedgerGH()
        led = Ledger(gh)
        led.verification(7, kind='implement', attempt=1, command='make test', passed=True,
                         duration_ms=5, tree_before='t', tree_after='t',
                         measures=dict(QUIET, peak_memory_pct=None, coverage='none'))
        body = gh.thread[7][-1]['body']
        self.assertIn('**Sampled memory peak (% of the RAM):** not reported', body)
        led.verification(7, kind='implement', attempt=1, command='make test', passed=True,
                         duration_ms=5, tree_before='t', tree_after='t')
        self.assertNotIn('Sampled memory peak', gh.thread[7][-1]['body'])


class ConfigTests(unittest.TestCase):
    def data(self, **keys):
        return dict({k: v for k, v in CFG_DATA.items() if k != 'test_cost'}, **keys)

    def test_the_defaults(self):
        self.assertEqual(config.parse_config(self.data()).test_cost,
                         Thresholds(duration_percent=80, growth_percent=50, memory_percent=75,
                                    load_per_cpu=1.0, window_hours=24))

    def test_the_project_file_and_the_overlay_set_them(self):
        project = {'test_cmd': 'npm test',
                   'test_cost': {'growth_percent': 30, 'memory_percent': 60}}
        overlay = {'test_cost': {'memory_percent': 50, 'window_hours': 12}}
        cfg = config.parse_config(config.compose(CFG_DATA, project, overlay))
        self.assertEqual(cfg.test_cost, Thresholds(growth_percent=30, memory_percent=50,
                                                   window_hours=12))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'project.toml'
            path.write_text('test_cmd = "npm test"\n[test_cost]\nload_per_cpu = 1.5\n')
            cfg = config.parse_config(config.compose(CFG_DATA, config.read_project_toml(path)))
        self.assertEqual(cfg.test_cost, Thresholds(load_per_cpu=1.5))

    def test_a_wrong_value_stops_devloop(self):
        for bad in ({'bogus': 1}, {'growth_percent': 0}, {'memory_percent': -5},
                    {'load_per_cpu': True}, {'window_hours': '24'},
                    {'duration_percent': float('nan')}):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_config(self.data(test_cost=bad))


if __name__ == '__main__':
    unittest.main()
