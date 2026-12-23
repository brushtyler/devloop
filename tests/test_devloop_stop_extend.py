"""devloop: the stop of the service waits for the turns running (#978, ``stopextend``).

systemd is simulated: it stops the service at the later of ``TimeoutStopSec`` from the stop and
the time the last ``EXTEND_TIMEOUT_USEC`` asked for (systemd.service(5), sd_notify(3)).
"""

import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
from devloop import agents, runloop, stopextend
from devloop.stopextend import STOP_MARGIN_SECONDS, StopExtender

from helpers import devloop_project
from test_devloop import CFG, raw_review

ROOT = Path(__file__).resolve().parent.parent
# The TimeoutStopSec of the units of the service, ops/host/devloop.service and devloop@.service.
TIMEOUT_STOP_SEC = 4200
EXTEND = 'EXTEND_TIMEOUT_USEC='


class Clock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now


def killed_at(stop, sent):
    """When simulated systemd kills a service stopped at ``stop`` that sent ``sent``, the
    ``(time, message)`` of its notifications: an extension never shortens TimeoutStopSec."""
    end = stop + TIMEOUT_STOP_SEC
    for at, message in sent:
        if message.startswith(EXTEND):
            end = max(end, at + int(message[len(EXTEND):]) / 1_000_000)
    return end


class Recorder:
    def __init__(self, clock):
        self.clock = clock
        self.sent = []

    def __call__(self, address, message):
        self.sent.append((self.clock(), message))


class StepTests(unittest.TestCase):
    def extender(self, deadlines, address='/run/notify', margin=STOP_MARGIN_SECONDS,
                 requested=0.0):
        """An extender whose ``deadlines`` ignores ``started_by``; the stop requested at
        ``requested`` (None: not requested)."""
        self.clock = Clock()
        self.logs = []
        self.send = Recorder(self.clock)
        ext = StopExtender(lambda started_by: deadlines(), address, log=self.logs.append,
                           margin=margin, send=self.send, clock=self.clock)
        ext.requested = requested
        return ext

    def simulate(self, turns, stop, collect=300):
        """The stop at ``stop`` of a loop whose turns ``turns`` are ``(start, limit, end)``; the
        dispatcher collects the result of each turn ``collect`` seconds after it ends. The
        extender looks every ``INTERVAL_SECONDS``, as its thread does; returns when systemd
        kills the service and when the loop returned."""
        self.clock = Clock()
        self.logs = []
        self.send = Recorder(self.clock)
        ext = StopExtender(lambda started_by: [start + limit for start, limit, end in turns
                                               if start <= started_by
                                               and start <= self.clock.now < end],
                           '/run/notify', log=self.logs.append, send=self.send,
                           clock=self.clock)
        returned = max(end for _, _, end in turns) + collect
        self.clock.now = stop
        ext.request()  # the signal handler of the loop
        while self.clock.now < returned:
            ext.step()
            self.clock.now += stopextend.INTERVAL_SECONDS
        return killed_at(stop, self.send.sent), returned

    def test_the_stop_waits_for_a_turn_longer_than_timeout_stop_sec(self):
        # agent_timeout_seconds raised to 7200 (#966): a turn started at 0 ends at 6900; the stop
        # at 1000 would be killed at 5200 by TimeoutStopSec alone, with the turn running.
        killed, returned = self.simulate([(0, 7200, 6900)], stop=1000)
        self.assertGreaterEqual(killed, returned)
        # Never beyond the limit of the turn plus the margin.
        self.assertLessEqual(killed, 7200 + STOP_MARGIN_SECONDS)
        self.assertTrue(all(m.startswith(EXTEND) for _, m in self.send.sent))
        self.assertIn('stop: the stop timeout of the service extended by', self.logs[0])

    def test_a_turn_that_outlives_its_limit_is_not_waited_beyond_it(self):
        # A turn that would end after its limit (the runner stops it there): systemd kills the
        # loop at the limit plus the margin, not later.
        killed, returned = self.simulate([(0, 7200, 9000)], stop=1000, collect=0)
        self.assertEqual(killed, 7200 + STOP_MARGIN_SECONDS)
        self.assertLess(killed, returned)

    def test_the_longest_of_the_parallel_turns_sets_the_bound(self):
        killed, returned = self.simulate([(0, 3600, 3000), (500, 7200, 7000)], stop=1000)
        self.assertGreaterEqual(killed, returned)
        self.assertLessEqual(killed, 500 + 7200 + STOP_MARGIN_SECONDS)

    def test_a_turn_started_after_the_stop_does_not_raise_the_bound(self):
        # The retry of an action already running starts a turn after the SIGTERM (#978, R1-1):
        # the stop waits for the turn running at the signal, its limit plus the margin, and the
        # turn that follows does not move the bound to its own end.
        killed, returned = self.simulate([(0, 7200, 6900), (6900, 7200, 13800)], stop=1000)
        self.assertEqual(killed, 7200 + STOP_MARGIN_SECONDS)
        self.assertLess(killed, returned)
        self.assertEqual(len(self.logs), 1)

    def test_a_turn_started_after_the_stop_alone_asks_for_nothing(self):
        killed, _ = self.simulate([(1500, 7200, 6900)], stop=1000)
        self.assertEqual(self.send.sent, [])
        self.assertEqual(killed, 1000 + TIMEOUT_STOP_SEC)

    def test_without_a_request_nothing_is_asked(self):
        ext = self.extender(lambda: [7200.0], requested=None)
        self.clock.now = 1000
        self.assertIsNone(ext.step())
        self.assertEqual((self.send.sent, self.logs, ext.bound), ([], [], None))

    def test_only_the_first_request_sets_its_time(self):
        seen = []
        ext = self.extender(lambda: [], requested=None)
        ext._deadlines = lambda started_by: seen.append(started_by) or []
        self.clock.now = 1000
        ext.request()
        self.clock.now = 2000
        ext.request()  # a second signal
        ext.step()
        self.assertEqual((ext.requested, seen), (1000, [1000]))

    def test_the_bound_is_never_lowered_once_the_turn_ended(self):
        turns = [7200.0]
        ext = self.extender(lambda: turns)
        self.clock.now = 1000
        self.assertEqual(ext.step(), 7200 + STOP_MARGIN_SECONDS - 1000)
        turns.clear()  # the turn ended: the dispatcher collects its result
        self.clock.now = 7000
        self.assertEqual(ext.step(), 7200 + STOP_MARGIN_SECONDS - 7000)
        self.clock.now = 7200 + STOP_MARGIN_SECONDS
        self.assertIsNone(ext.step())
        self.assertEqual(len(self.send.sent), 2)
        # One line for the bound, not one for each notification.
        self.assertEqual(len(self.logs), 1)

    def test_with_no_turn_running_nothing_is_asked(self):
        ext = self.extender(lambda: [])
        self.clock.now = 10
        self.assertIsNone(ext.step())
        self.assertEqual((self.send.sent, self.logs), ([], []))
        # TimeoutStopSec of the unit alone, as before #978.
        self.assertEqual(killed_at(10, self.send.sent), 10 + TIMEOUT_STOP_SEC)

    def test_without_the_socket_nothing_is_sent_and_the_log_says_it_once(self):
        ext = self.extender(lambda: [7200.0], address=None)
        for now in (1000, 1010):
            self.clock.now = now
            self.assertIsNone(ext.step())
        self.assertEqual(self.send.sent, [])
        self.assertEqual(len(self.logs), 1)
        self.assertIn('no NOTIFY_SOCKET', self.logs[0])
        self.assertIn('NotifyAccess=main', self.logs[0])

    def test_a_failed_send_is_logged_once_and_never_raised(self):
        ext = self.extender(lambda: [7200.0])
        ext._send = mock.Mock(side_effect=ConnectionRefusedError('refused'))
        for now in (1000, 1010):
            self.clock.now = now
            self.assertIsNone(ext.step())
        self.assertEqual(len(self.logs), 1)
        self.assertIn('failed (ConnectionRefusedError)', self.logs[0])


class SocketTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def listener(self, address):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(address)
        sock.settimeout(5)
        return sock

    def test_the_message_reaches_the_socket_of_the_service(self):
        path = str(self.tmp / 'notify')
        sock = self.listener(path)
        stopextend.sd_notify(path, 'EXTEND_TIMEOUT_USEC=5000000')
        self.assertEqual(sock.recv(256), b'EXTEND_TIMEOUT_USEC=5000000')

    def test_an_abstract_address_starts_with_an_at_sign(self):
        name = f'devloop-test-{os.getpid()}-{time.monotonic_ns()}'
        sock = self.listener('\0' + name)
        stopextend.sd_notify('@' + name, 'EXTEND_TIMEOUT_USEC=1')
        self.assertEqual(sock.recv(256), b'EXTEND_TIMEOUT_USEC=1')

    def test_the_address_comes_from_notify_socket(self):
        self.assertEqual(stopextend.notify_socket({'NOTIFY_SOCKET': '/run/x'}), '/run/x')
        self.assertIsNone(stopextend.notify_socket({'NOTIFY_SOCKET': ''}))
        self.assertIsNone(stopextend.notify_socket({}))

    def test_a_missing_socket_raises_oserror(self):
        with self.assertRaises(OSError):
            stopextend.sd_notify(str(self.tmp / 'none'), 'EXTEND_TIMEOUT_USEC=1')


class RunnerDeadlineTests(unittest.TestCase):
    def test_a_running_turn_has_its_end_and_keeps_the_limit_it_started_with(self):
        clock = Clock(100.0)
        seen = {}

        def run(argv, **kw):
            if argv[-1] == '--version':
                return SimpleNamespace(returncode=0, stdout='agy 1.4.2', stderr='')
            seen['during'] = runner.deadlines()
            # Only the turns started by a time: this one started at 100.
            seen['started by 100'] = runner.deadlines(100.0)
            seen['started by 99'] = runner.deadlines(99.0)
            seen['timeout'] = kw['timeout']
            runner.timeout = 3600  # a limit changed while the turn runs (#980)
            seen['after change'] = runner.deadlines()
            out = json.dumps({'status': 'SUCCESS', 'structured_output': raw_review()})
            return SimpleNamespace(returncode=0, stdout=out, stderr='')
        with tempfile.TemporaryDirectory() as tmp:
            runner = agents.AgentRunner(tmp, 7200, run=run, monotonic=clock)
            self.assertEqual(runner.deadlines(), [])
            runner.run(CFG.agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')
        self.assertEqual(seen, {'during': [7300.0], 'timeout': 7200,
                                'started by 100': [7300.0], 'started by 99': [],
                                'after change': [7300.0]})
        self.assertEqual(runner.deadlines(), [])  # ended: no longer waited

    def test_a_failed_turn_leaves_no_end(self):
        def run(argv, **kw):
            if argv[-1] == '--version':
                return SimpleNamespace(returncode=0, stdout='agy 1.4.2', stderr='')
            raise subprocess.TimeoutExpired(argv, kw['timeout'])
        with tempfile.TemporaryDirectory() as tmp:
            runner = agents.AgentRunner(tmp, 10, run=run)
            with self.assertRaises(agents.AgentError):
                runner.run(CFG.agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')
        self.assertEqual(runner.deadlines(), [])


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_a_sigterm_during_a_tick_with_a_turn_running_extends_the_stop(self):
        # The loop of `devloop run` under a service: SIGTERM while a tick runs a turn started with
        # 7200 seconds; the extender's thread asks systemd for the time up to its end plus the
        # margin, on the NOTIFY_SOCKET of the environment, until the loop returns.
        path = str(self.tmp / 'notify')
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(sock.close)
        sock.bind(path)
        sock.settimeout(5)
        started = time.monotonic()
        sent = threading.Event()

        def tick():
            os.kill(os.getpid(), signal.SIGTERM)
            sent.wait(5)  # the turn runs on, after the signal
            return []
        # The turn started before the signal: its end, for a request after its start.
        runner = SimpleNamespace(deadlines=lambda started_by: [started + 7200]
                                 if started <= started_by else [])
        dispatcher = SimpleNamespace(tick=tick, gh=mock.Mock(time_left=None), identities=None,
                                     runner=runner)
        before = signal.getsignal(signal.SIGTERM)
        real = stopextend.StopExtender

        def extender(*args, **kw):
            made = real(*args, interval=0.01, **kw)
            send = made._send

            def send_and_tell(address, message):
                send(address, message)
                sent.set()
            made._send = send_and_tell
            return made
        logs = []
        with mock.patch.dict(os.environ, {'NOTIFY_SOCKET': path}), \
                mock.patch.object(stopextend, 'StopExtender', extender), \
                mock.patch.object(cli, 'log', logs.append):
            code = cli.run_loop(devloop_project.load(), self.tmp, dispatcher, 900)
        self.assertEqual(code, 0)
        self.assertTrue(sent.is_set())
        message = sock.recv(256).decode()
        self.assertTrue(message.startswith(EXTEND), message)
        seconds = int(message[len(EXTEND):]) / 1_000_000
        self.assertGreater(seconds, 7200 + STOP_MARGIN_SECONDS - 60)
        self.assertLessEqual(seconds, 7200 + STOP_MARGIN_SECONDS)
        self.assertIn('stop requested (SIGTERM): no further tick', logs)
        self.assertTrue(any(line.startswith('stop: the stop timeout of the service extended')
                            for line in logs))
        self.assertIs(signal.getsignal(signal.SIGTERM), before)

    def test_a_turn_started_after_the_signal_asks_for_no_time(self):
        # The signal handler of the loop records the request: a turn that starts after it (a
        # retry of the action running) does not extend the stop.
        turns = []
        sent = []
        ext = StopExtender(lambda started_by: [end for start, end in turns
                                               if start <= started_by],
                           '/run/notify', log=lambda line: None, interval=0.01,
                           send=lambda *a: sent.append(a))

        def tick():
            os.kill(os.getpid(), signal.SIGTERM)
            requested = ext.requested
            turns.append((time.monotonic(), time.monotonic() + 7200))  # the retry starts
            time.sleep(0.1)  # the extender looks several times
            self.assertIsNotNone(requested)
            return []
        loop = runloop.Loop(tick, lambda *a: 0, self.tmp / 'STOP', log=lambda line: None,
                            extender=ext)
        self.assertEqual(loop.run(), 0)
        self.assertEqual(sent, [])
        self.assertIsNone(ext.bound)

    def test_no_stop_asks_for_no_time(self):
        # The STOP file is not a stop of the service: nothing is sent, and the thread ends.
        stop = self.tmp / 'STOP'
        steps = []
        ext = StopExtender(lambda: [time.monotonic() + 7200], '/nonexistent', log=steps.append,
                           interval=0.01, send=lambda *a: steps.append(a))

        def tick():
            stop.touch()
            time.sleep(0.05)
            return []
        loop = runloop.Loop(tick, lambda *a: 0, stop, log=lambda line: None, extender=ext)
        self.assertEqual(loop.run(), 0)
        self.assertEqual(steps, [])
        self.assertIsNone(ext._thread)  # closed with the loop


# The dispatcher of ``SelectionStopTests``, in a process of its own: the loop of `devloop run` in
# continuous mode with one action, which runs a local selection (``Workspace.run_tests`` with
# ``module_command``) and writes what the dispatcher would record of it.
SELECTION_DISPATCHER = '''
import json, sys
from pathlib import Path
from types import SimpleNamespace
from devloop import runloop
from devloop.dispatcher import Workers
from devloop.localtests import module_command
from devloop.workspace import Workspace

tmp = Path(sys.argv[1])
work = tmp / 'work'
ws = Workspace(tmp, 'state', 'main')
workers = Workers(1)
started = []


def job():
    passed, tail = ws.run_tests(work, module_command(['test_slow.py']), 120)
    (tmp / 'result.json').write_text(json.dumps({
        'passed': passed, 'tail': tail, 'measures': ws.measures(work),
        'failed': ws.failed_cases(work)}))
    (tmp / 'STOP').touch()  # the loop ends after the action, also without a signal


def tick():
    if started:
        return []
    action = SimpleNamespace(kind='selection', number=1)
    started.append(action)
    workers.start(action, [1], job)
    return [action]


with open(tmp / 'loop.log', 'a', encoding='utf-8') as fh:
    def log(message):
        print(message, file=fh, flush=True)
    sys.exit(runloop.Loop(tick, lambda *a: 0, tmp / 'STOP', log=log, workers=workers).run())
'''

# The module of the selection: it tells when it runs, with its pid, and waits for the stop to
# have reached the loop (``go``) before it ends; with ``FAIL`` it fails as a real defect would.
SLOW_MODULE = '''
import os, time, unittest
from pathlib import Path

MARK = Path(os.environ['MARK'])


class Slow(unittest.TestCase):
    def test_runs_through_the_stop(self):
        (MARK / 'started').write_text(str(os.getpid()))
        deadline = time.monotonic() + 60
        while not (MARK / 'go').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        (MARK / 'finished').touch()
        self.assertFalse(os.environ.get('FAIL'), 'a real failure of the branch')
'''


class SelectionStopTests(unittest.TestCase):
    """#1119: an ordered stop of the loop while a local selection runs (#978). The service sends
    ``SIGTERM`` to the dispatcher alone (``KillMode=mixed``); a terminal sends ``SIGINT`` to the
    process group of `devloop run`. The selection runs in a session of its own
    (``run_in_group``): the stop does not interrupt it, the loop waits for it, and its outcome,
    a pass or a real failure, is recorded as without the stop, with no signal in its measures.
    A ``SIGTERM`` that reaches the test process itself shows in the record instead."""

    TEST = 'test_slow.Slow.test_runs_through_the_stop'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / 'work' / 'tests').mkdir(parents=True)
        (self.tmp / 'work' / 'tests' / 'test_slow.py').write_text(SLOW_MODULE)

    def wait_for(self, what, seconds=60):
        deadline = time.monotonic() + seconds
        while not what():
            if time.monotonic() > deadline:
                self.fail(f'timed out; the log of the loop: {self.log()!r}')
            time.sleep(0.05)

    def log(self):
        path = self.tmp / 'loop.log'
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def run_dispatcher(self, signal_it, fail=False, stop=True):
        """Start the dispatcher, call ``signal_it(dispatcher, test_pid)`` once the selection
        runs, let the selection end (after the loop logged the stop, with ``stop``), and return
        ``(exit code, record of the selection)``."""
        env = {k: v for k, v in os.environ.items() if k not in ('NOTIFY_SOCKET', 'FAIL')}
        env['MARK'] = str(self.tmp)
        if fail:
            env['FAIL'] = '1'
        with open(self.tmp / 'dispatcher.err', 'w') as err:
            proc = subprocess.Popen([sys.executable, '-c', SELECTION_DISPATCHER, str(self.tmp)],
                                    cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=err,
                                    start_new_session=True)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        started = self.tmp / 'started'
        self.wait_for(started.exists)
        self.wait_for(lambda: started.read_text().strip())
        signal_it(proc, int(started.read_text()))
        if stop:
            self.wait_for(lambda: 'waiting for selection #1 to end' in self.log())
        (self.tmp / 'go').touch()
        code = proc.wait(timeout=120)
        self.assertTrue((self.tmp / 'result.json').exists(),
                        (self.tmp / 'dispatcher.err').read_text())
        return code, json.loads((self.tmp / 'result.json').read_text())

    def assert_not_interrupted(self, record):
        measures = record['measures']
        for key in ('signal', 'child_signal', 'shell_signal'):
            self.assertIsNone(measures[key], (key, record))
        self.assertFalse(measures['timeout'])
        self.assertTrue((self.tmp / 'finished').exists())

    def test_the_stop_of_the_service_does_not_interrupt_a_passing_selection(self):
        code, record = self.run_dispatcher(lambda proc, pid: os.kill(proc.pid, signal.SIGTERM))
        self.assertEqual(code, 0)
        self.assertTrue(record['passed'], record['tail'])
        self.assertEqual(record['failed'], [])
        self.assert_not_interrupted(record)
        log = self.log()
        self.assertIn('stop requested (SIGTERM): no further tick', log)
        self.assertIn('waiting for selection #1 to end', log)

    def test_the_stop_keeps_a_real_failure_of_the_selection(self):
        code, record = self.run_dispatcher(lambda proc, pid: os.kill(proc.pid, signal.SIGTERM),
                                           fail=True)
        self.assertEqual(code, 0)
        self.assertFalse(record['passed'])
        # The failed test is named, as the base and the retry alone need it (#459, #598).
        self.assertEqual(record['failed'], [self.TEST])
        self.assertIn('a real failure of the branch', record['tail'])
        self.assert_not_interrupted(record)

    def test_a_sigint_of_the_terminal_does_not_interrupt_the_selection(self):
        code, record = self.run_dispatcher(lambda proc, pid: os.killpg(proc.pid, signal.SIGINT))
        self.assertEqual(code, 0)
        self.assertTrue(record['passed'], record['tail'])
        self.assert_not_interrupted(record)
        self.assertIn('stop requested (SIGINT): no further tick', self.log())

    def test_a_sigterm_that_reaches_the_tests_shows_in_the_record(self):
        # The contrast: the fixture sees an interruption when there is one. Not a stop of the
        # loop, which goes on until the action ends.
        code, record = self.run_dispatcher(lambda proc, pid: os.kill(pid, signal.SIGTERM),
                                           stop=False)
        self.assertEqual(code, 0)
        self.assertFalse(record['passed'])
        measures = record['measures']
        self.assertIn('SIGTERM', (measures['signal'], measures['child_signal'],
                                  measures['shell_signal']), measures)
        self.assertFalse((self.tmp / 'finished').exists())
        self.assertNotIn('stop requested (SIGTERM)', self.log())


class ProbeTests(unittest.TestCase):
    def test_the_probe_asks_for_the_time_of_its_simulated_turn_and_exits_0(self):
        # The controlled proof of ops/host/migrate.md: a SIGTERM, then a turn of 2 seconds.
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / 'notify')
            sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.addCleanup(sock.close)
            sock.bind(path)
            sock.settimeout(10)
            env = dict(os.environ, NOTIFY_SOCKET=path, PYTHONPATH=str(ROOT))
            proc = subprocess.Popen([sys.executable, '-m', 'devloop.stopextend', 'probe', '2'],
                                    stdout=subprocess.PIPE, text=True, env=env, cwd=tmp)
            self.addCleanup(proc.kill)
            self.assertEqual(proc.stdout.readline(), 'probe: waiting for SIGTERM\n')
            proc.send_signal(signal.SIGTERM)
            message = sock.recv(256).decode()
            out, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, out)
        self.assertTrue(message.startswith(EXTEND), message)
        # The rest of the turn, plus the margin for the exit of the probe (#985).
        self.assertGreater(int(message[len(EXTEND):]), 2_000_000)
        self.assertLessEqual(int(message[len(EXTEND):]),
                             (2 + stopextend.PROBE_MARGIN_SECONDS) * 1_000_000)
        self.assertIn('probe: the simulated turn ended: exit 0', out)

    def simulated_probe(self, seconds):
        """``probe(seconds)`` with a simulated clock and send: the first sleep is the SIGTERM;
        during the turn the clock stands still until the extender has sent, then passes the end
        of the turn. Returns the exit code, the messages sent and the log."""
        clock = Clock(100.0)
        sent, lines = [], []
        sent_once = threading.Event()
        signalled = []

        def send(address, message):
            sent.append((address, message))
            sent_once.set()

        def sleep(poll):
            if not signalled:
                signalled.append(clock())
                signal.raise_signal(signal.SIGTERM)
                return
            self.assertTrue(sent_once.wait(10), 'the probe asked for no time')
            clock.now += seconds + 10

        code = stopextend.probe(seconds, log=lines.append,
                                environ={'NOTIFY_SOCKET': '/run/notify'}, interval=0.01,
                                clock=clock, sleep=sleep, send=send)
        return code, sent, lines

    def test_the_probe_asks_for_the_end_of_its_turn_plus_the_margin(self):
        # #985: with margin=0 the probe asked for the exact end of the turn, exited a few
        # milliseconds later, and systemd killed it even when it accepted the extension.
        code, sent, lines = self.simulated_probe(30)
        self.assertEqual(code, 0)
        self.assertEqual(stopextend.PROBE_MARGIN_SECONDS, 5)
        self.assertEqual(sent[0], ('/run/notify', f'{EXTEND}{(30 + 5) * 1_000_000}'))
        self.assertIn('probe: the simulated turn ended: exit 0', lines)

    def test_the_extension_message_of_the_probe_names_the_margin(self):
        _, _, lines = self.simulated_probe(30)
        self.assertIn('probe: SIGTERM; a simulated turn runs 30 more seconds, and the stop is '
                      'asked to wait 5 seconds more for the exit of the probe', lines)
        extended = [line for line in lines if line.startswith('stop: the stop timeout of the '
                                                              'service extended by')]
        self.assertEqual(len(extended), 1, lines)
        self.assertIn('extended by 35 seconds', extended[0])
        self.assertTrue(extended[0].endswith('reach their limit plus 5 seconds'), extended[0])


class UnitTests(unittest.TestCase):
    def test_the_units_let_the_main_process_extend_the_stop(self):
        for name in ('devloop.service', 'devloop@.service'):
            with self.subTest(name):
                lines = (ROOT / 'ops/host' / name).read_text().splitlines()
                self.assertIn('NotifyAccess=main', lines)
                self.assertIn(f'TimeoutStopSec={TIMEOUT_STOP_SEC}', lines)
                self.assertIn('KillMode=mixed', lines)
        # The margin of the extension is the one the unit keeps over the default limit.
        self.assertEqual(TIMEOUT_STOP_SEC - devloop_project.load().agent_timeout_seconds,
                         STOP_MARGIN_SECONDS)

    def test_the_host_step_and_the_docs_describe_the_extension(self):
        text = (ROOT / 'ops/host/migrate.md').read_text(encoding='utf-8')
        start = text.index("\n## L'arresto del servizio e i turni in corso (#978)\n")
        section = text[start:text.index('\n## ', start + 1)]
        for needle in ('NotifyAccess=main', 'setup-devloop.sh --params <parametri> --dry-run',
                       'pin origin/main', 'check-host.sh', '-m devloop.stopextend probe 30',
                       '-p TimeoutStopSec=5', 'maintenance end', '**Rollback**'):
            self.assertIn(needle, section)
        # Point 5: the expected outcome with the margin of the probe, and the SIGKILL after an
        # extension as a defect of the probe, not a refusal of systemd (#985).
        margin = stopextend.PROBE_MARGIN_SECONDS
        for needle in (f'margine fisso di {margin} secondi',
                       f'reach their limit plus {margin} seconds', 'Deactivated successfully',
                       'uno stop di circa 5 secondi', 'con il `SIGKILL` alla fine',
                       'difetto della sonda'):
            self.assertIn(needle, section)
        guide =(ROOT / 'docs/devloop/guide.md').read_text(encoding='utf-8')
        start = guide.index('### Continuous loop')
        loop = guide[start:guide.index('\n### ', start + 1)]
        for needle in ('NotifyAccess=main', 'EXTEND_TIMEOUT_USEC', 'stop: no NOTIFY_SOCKET',
                       "L'arresto del servizio e i turni in corso (#978)"):
            self.assertIn(needle, loop)
        self.assertIn('EXTEND_TIMEOUT_USEC',
                      (ROOT / 'docs/devloop/reference.md').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
