"""The cost of the local tests (#761).

The dispatcher measures each local command it runs (the sampled memory peak of its processes, the
load and the memory available before and after, a signal, a timeout), records the measures in the
``verification`` record and in a bounded history of the project in the ``state_dir``, compares
each run with the thresholds of ``[test_cost]`` and with the median of the comparable runs, and
alerts the supervisor once per kind in a window: never a stop, never the operator's ping.
"""

import dataclasses
import json
import os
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

from helpers import ssdlc_project
from test_devloop import CFG, FakeRunner, FakeWS
from test_devloop_ledger import LedgerGH, TreeWS

CFG_DATA = ssdlc_project.data()
GiB = 1024 ** 3

# The measures of a quiet run: below every default threshold.
QUIET = {'peak_memory_pct': 10.0, 'samples': 4, 'coverage': 'complete', 'load_before': 0.2,
         'load_after': 0.3, 'load_max': 0.4, 'mem_available_before_pct': 70.0,
         'mem_available_after_pct': 69.5, 'timeout': False, 'signal': None, 'shell_signal': None}


def fake_proc(root, total_kib=8 * 1024 * 1024, available_kib=4 * 1024 * 1024, processes=()):
    """A ``/proc`` in ``root``: ``meminfo`` and, for each ``(pid, ppid, rss_pages)``, a
    ``<pid>/stat``; a pid with rss None has a ``stat`` that cannot be parsed."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    (root / 'meminfo').write_text(f'MemTotal:       {total_kib} kB\n'
                                  f'MemFree:        1 kB\n'
                                  f'MemAvailable:   {available_kib} kB\n')
    for pid, ppid, pages in processes:
        (root / str(pid)).mkdir()
        fields = ['S', str(ppid)] + ['0'] * 19 + [str(pages)] + ['0'] * 10
        text = (f'{pid} (a (b) c) ' + ' '.join(fields)) if pages is not None else 'garbage'
        (root / str(pid) / 'stat').write_text(text)
    return root


class MeterTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.page = os.sysconf('SC_PAGE_SIZE')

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

    def test_a_sample_never_raises(self):
        meter = Meter(fake_proc(self.tmp / 'proc'))
        with mock.patch.object(testcost, 'tree_rss', side_effect=RuntimeError('boom')):
            meter.sample(1)
        self.assertEqual(meter.finish(0)['coverage'], 'none')

    def test_commands_run_one_after_the_other_merge_into_one_run(self):
        first = dict(QUIET, peak_memory_pct=20.0, load_before=0.1, mem_available_before_pct=80.0)
        second = dict(QUIET, peak_memory_pct=30.0, load_after=0.9, coverage='partial',
                      shell_signal='SIGKILL', mem_available_after_pct=40.0)
        merged = testcost.merge([first, None, second])
        self.assertEqual(merged['peak_memory_pct'], 30.0)
        self.assertEqual((merged['load_before'], merged['load_after']), (0.1, 0.9))
        self.assertEqual((merged['mem_available_before_pct'], merged['mem_available_after_pct']),
                         (80.0, 40.0))
        self.assertEqual((merged['coverage'], merged['samples']), ('partial', 8))
        self.assertEqual(merged['shell_signal'], 'SIGKILL')
        self.assertIsNone(testcost.merge([None]))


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

    def test_a_killed_shell_and_a_timeout_are_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Workspace(tmp, '.state', 'main')
            self.assertFalse(ws.run_tests(tmp, 'kill -9 $$', 60)[0])
            self.assertEqual(ws.measures(tmp)['signal'], 'SIGKILL')
            self.assertFalse(ws.run_tests(tmp, "bash -c 'kill -9 $$'; exit $?", 60)[0])
            self.assertEqual(ws.measures(tmp)['shell_signal'], 'SIGKILL')
            self.assertFalse(ws.run_tests(tmp, 'sleep 5', 1)[0])
            self.assertTrue(ws.measures(tmp)['timeout'])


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
            'signal': (self.run_of(signal='SIGKILL'), {'signal': 'SIGKILL',
                                                       'established': True}),
            'timeout': (self.run_of(timeout=True), {}),
            'load': (self.run_of(load_max=1.5), {'load': 1.5}),
        }
        for kind, (run, detail) in cases.items():
            with self.subTest(kind=kind):
                found = exceeded(run, history, Thresholds(), 100)
                self.assertEqual(found.get(kind), detail)
        hint = exceeded(self.run_of(shell_signal='SIGKILL'), history, Thresholds(), 100)
        self.assertEqual(hint['signal'], {'signal': 'SIGKILL', 'established': False})
        # Just below each threshold: nothing.
        self.assertEqual(exceeded(self.run_of(80_000), [], Thresholds(), 100), {})
        for run in (self.run_of(1500), self.run_of(peak_memory_pct=75.0),
                    self.run_of(load_max=1.0)):
            self.assertEqual(exceeded(run, history, Thresholds(), 100), {})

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

    def test_one_alert_per_kind_in_the_window(self):
        history = History(self.state, clock=lambda: self.now)
        for kind, run in (('memory', self.run_of(peak_memory_pct=90.0)),
                          ('timeout', self.run_of(timeout=True))):
            with self.subTest(kind=kind):
                self.assertEqual(list(history.add(run, Thresholds(), 100)), [kind])
                self.now += 3600
                self.assertEqual(history.add(run, Thresholds(), 100), {})
                # Persistent: a restart does not alert it again in the window.
                again = History(self.state, clock=lambda: self.now)
                self.assertEqual(again.add(run, Thresholds(), 100), {})
                self.now += 24 * 3600
                self.assertEqual(list(again.add(run, Thresholds(), 100)), [kind])
        self.assertEqual(set(history.alerts()), {'memory', 'timeout'})
        # A shorter window, from the configuration.
        self.now += 2 * 3600
        short = Thresholds(window_hours=1)
        self.assertEqual(list(history.add(self.run_of(peak_memory_pct=90.0), short, 100)),
                         ['memory'])

    def test_below_the_thresholds_no_alert(self):
        history = History(self.state, clock=lambda: self.now)
        for _ in range(10):
            self.assertEqual(history.add(self.run_of(), Thresholds(), 100), {})
        self.assertEqual(history.alerts(), {})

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

    def test_a_failed_publication_is_only_logged(self):
        d = self.make([dict(QUIET, peak_memory_pct=90.0)])
        self.gh.fail = lambda body: True
        passed, _, _ = d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        self.assertTrue(passed)
        self.assertTrue([line for line in self.logs if 'could not be published' in line])

    def test_runs_are_categorised(self):
        d = self.make([QUIET])
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, 'python3 -m unittest x')
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, ['a', 'b'], retried=['t.x'])
        runs = History(self.state).runs()
        self.assertEqual([r['category'] for r in runs], ['full', 'selection', 'retry'])
        self.assertEqual(runs[-1]['commands'], 2)

    def test_the_verification_record_holds_the_measures(self):
        measured = dict(QUIET, peak_memory_pct=42.5, shell_signal='SIGKILL')
        ws = MeasuredTreeWS(measures=[measured])
        d = self.make(None, ws=ws, led=True)
        d._run_tests((7, 'implement'), Path('/wt/issue-7'), 1, CFG.test_cmd)
        (record,) = self.gh.records(7, 'verification')
        self.assertEqual(record['measures'], {k: measured[k] for k in ledger.MEASURES})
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
