"""devloop: stalled agent turns in the tick log and in `status` (#100)."""

import dataclasses
import functools
import json
import os
import shlex
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from devloop import activity, agents, config, follow, stall
from devloop.dispatcher import Dispatcher
from devloop.planning import Action, Snapshot
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from helpers.processes import wait_gone
from test_devloop import CFG, IMPL, FakeWS, implemented, ready

HAS_PROC = Path('/proc/self/stat').exists()


class StallConfigTests(unittest.TestCase):
    def test_keys_are_validated_with_warn_by_default(self):
        data = devloop_project.data()
        self.assertEqual((CFG.agent_stall_seconds, CFG.agent_stall_action), (900, 'warn'))
        omitted = {k: v for k, v in data.items()
                   if k not in ('agent_stall_seconds', 'agent_stall_action')}
        cfg = config.parse_config(omitted)
        self.assertEqual((cfg.agent_stall_seconds, cfg.agent_stall_action), (900, 'warn'))
        cfg = config.parse_config(dict(data, agent_stall_seconds=60, agent_stall_action='abort'))
        self.assertEqual((cfg.agent_stall_seconds, cfg.agent_stall_action), (60, 'abort'))
        for key, value in (('agent_stall_seconds', 0), ('agent_stall_seconds', '900'),
                           ('agent_stall_seconds', True), ('agent_stall_action', 'kill'),
                           ('agent_stall_action', 1)):
            with self.subTest(key=key, value=value), self.assertRaises(config.ConfigError):
                config.parse_config(dict(data, **{key: value}))


class FakeProc:
    """A /proc directory: ``{pid: (ppid, session, utime, stime, cutime, cstime)}``."""

    def __init__(self, root, table):
        self.root = Path(root)
        for pid, (ppid, session, *times) in table.items():
            (self.root / str(pid)).mkdir()
            fields = ['S', ppid, pid, session] + [0] * 7 + times + [0] * 5
            (self.root / str(pid) / 'stat').write_text(
                f'{pid} (a (weird) name) ' + ' '.join(map(str, fields)) + '\n')
        (self.root / 'self').mkdir()


class CpuTicksTests(unittest.TestCase):
    def test_descendants_and_session_members_without_the_cli_itself(self):
        with tempfile.TemporaryDirectory() as tmp:
            FakeProc(tmp, {
                10: (1, 10, 500, 500, 7, 3),   # the CLI: only its reaped children count
                11: (10, 10, 1, 2, 3, 4),      # its Bash tool
                12: (11, 12, 5, 0, 0, 0),      # a descendant in its own session
                13: (1, 10, 6, 0, 0, 0),       # an orphan of the session, reparented to init
                20: (1, 20, 99, 0, 0, 0),      # unrelated
            })
            self.assertEqual(stall.cpu_ticks(10, Path(tmp)), {10: 10, 11: 10, 12: 5, 13: 6})
            self.assertIsNone(stall.cpu_ticks(10, Path(tmp) / 'missing'))

    @unittest.skipUnless(HAS_PROC, 'needs /proc')
    def test_reads_the_real_proc(self):
        ticks = stall.cpu_ticks(os.getpid())
        self.assertIn(os.getpid(), ticks)


class Clock:
    def __init__(self):
        self.now = 1_000_000.0

    def __call__(self):
        return self.now


class StallWatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / 'home'
        self.wt = Path(os.path.realpath(self.tmp.name)) / 'worktrees' / 'issue-52'
        self.wt.mkdir(parents=True)
        self.state = Path(self.tmp.name) / 'state'
        self.clock, self.cpu, self.logs = Clock(), {1: {1: 0}}, []
        self.current = activity.Activity(self.state, clock=self.clock, pid=os.getpid())
        self.current.start('implement', 52)
        self.current.turn('claude', '/state/logs/x.prompt.md')

    def watch(self, action='warn'):
        return stall.StallWatch(100, action, log=self.logs.append, activity=self.current,
                                home=self.home, clock=self.clock,
                                cpu=lambda pid: dict(self.cpu[pid]), interval=10)

    def transcript(self, lines, mtime):
        folder = follow.claude_dirs(self.home, self.wt)[0]
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / 's.jsonl'
        path.write_text(''.join(json.dumps(line) + '\n' for line in lines))
        os.utime(path, (mtime, mtime))
        return path

    def step(self, check, seconds, ticks=0):
        self.clock.now += seconds
        self.cpu[1][1] = self.cpu[1].get(1, 0) + ticks
        check(1)

    def status(self):
        return activity.describe(self.state, now=self.clock.now, held=lambda path: True)

    def test_no_events_nor_cpu_is_reported_once_with_the_command(self):
        call = {'type': 'assistant', 'message': {'content': [
            {'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'sleep 3600'}}]}}
        self.transcript([call], self.clock.now + 5)
        check = self.watch().turn('claude', self.wt)
        for _ in range(10):
            self.step(check, 10)  # 100s since the last event: 105s after the start
        self.assertEqual(self.logs, [])
        self.step(check, 10)
        self.assertEqual(self.logs, [
            '  claude in issue-52 stalled: no transcript event nor child process using CPU for '
            '1m45s, command: Bash sleep 3600; not stopped (agent_stall_action = "warn")'])
        self.assertEqual(activity.read(self.state)['stalled'],
                         {'since': '1970-01-12T13:46:45Z', 'command': 'Bash sleep 3600'})
        self.step(check, 10)
        self.assertEqual(len(self.logs), 1)  # reported once
        self.assertEqual(self.status(),
                         'stalled: implement #52 with claude, no agent activity for 1m55s (since '
                         '1970-01-12T13:46:45Z, command: Bash sleep 3600); running for 2m00s '
                         '(since 1970-01-12T13:46:40Z, prompt /state/logs/x.prompt.md)')

    def test_transcript_events_keep_the_turn_active(self):
        check = self.watch('abort').turn('claude', self.wt)
        for _ in range(30):
            self.transcript([{'type': 'assistant'}], self.clock.now + 5)
            self.step(check, 10)
        self.assertEqual(self.logs, [])
        self.assertNotIn('stalled', activity.read(self.state))
        self.assertTrue(self.status().startswith('running:'), self.status())

    def test_a_child_using_cpu_keeps_the_turn_active(self):
        # A long test suite writes nothing to the transcript, but its processes use CPU.
        check = self.watch('abort').turn('claude', self.wt)
        for _ in range(30):
            self.step(check, 10, ticks=500)
        self.assertEqual(self.logs, [])
        # A wait loop wakes up now and then, for much less than 1% of the time.
        for _ in range(8):
            self.step(check, 10, ticks=0)
        self.step(check, 10, ticks=1)  # 90s without activity
        self.assertEqual(self.logs, [])
        with self.assertRaisesRegex(stall.AgentStalled, 'stopped by agent_stall_action = "abort"'):
            self.step(check, 10, ticks=0)
        self.assertIn('stopping it', self.logs[0])

    def test_warn_goes_on_and_reports_the_recovery(self):
        check = self.watch().turn('claude', self.wt)
        for _ in range(11):
            self.step(check, 10)
        self.assertIn('stalled', activity.read(self.state))
        self.step(check, 10, ticks=500)
        self.assertEqual(self.logs[-1], '  claude in issue-52 is active again')
        self.assertNotIn('stalled', activity.read(self.state))
        # A new turn starts without the mark.
        self.current.stalled(self.clock.now)
        self.current.turn('claude', '/state/logs/y.prompt.md')
        self.assertNotIn('stalled', activity.read(self.state))

    def test_check_is_off_without_cpu_information(self):
        watch = stall.StallWatch(1, 'abort', log=self.logs.append, home=self.home,
                                 clock=self.clock, cpu=lambda pid: None, interval=1)
        check = watch.turn('claude', self.wt)
        for _ in range(5):
            self.step(check, 10)
        self.assertEqual(len(self.logs), 1)
        self.assertIn('stall check off', self.logs[0])

    def test_pending_call_of_each_cli(self):
        claude = [
            {'type': 'assistant', 'message': {'content': [
                {'type': 'tool_use', 'id': 'a', 'name': 'Bash', 'input': {'command': 'ls'}}]}},
            {'type': 'user', 'message': {'content': [{'type': 'tool_result', 'tool_use_id': 'a'}]}},
        ]
        path = self.transcript(claude, self.clock.now)
        self.assertIsNone(follow.pending_call(path))
        path = self.transcript(claude[:1], self.clock.now)
        self.assertEqual(follow.pending_call(path), 'Bash ls')
        codex = [{'type': 'response_item', 'payload': {
                     'type': 'function_call', 'call_id': 'c', 'name': 'shell',
                     'arguments': '{"command":["pytest"]}'}},
                 {'type': 'response_item', 'payload': {
                     'type': 'function_call', 'call_id': 'd', 'name': 'shell',
                     'arguments': '{"command":["sleep","9"]}'}},
                 {'type': 'response_item', 'payload': {
                     'type': 'function_call_output', 'call_id': 'd'}}]
        path = self.transcript(codex, self.clock.now)
        self.assertEqual(follow.pending_call(path), 'shell {"command":["pytest"]}')
        self.assertIsNone(follow.pending_call(Path(self.tmp.name) / 'missing.jsonl'))


class RunInGroupWatchTests(unittest.TestCase):
    def test_the_prompt_survives_several_watch_intervals(self):
        # Review of #103: input passed again to communicate() after its timeout raised
        # ValueError, so every turn longer than watch_interval failed.
        from devloop.workspace import run_in_group
        pids = []
        done = run_in_group(['bash', '-c', 'read -r line; sleep 0.3; echo "got $line"'],
                            input='prompt\n', watch=pids.append, watch_interval=0.05,
                            timeout=30)
        self.assertEqual((done.returncode, done.stdout), (0, 'got prompt\n'))
        self.assertGreater(len(pids), 1)


class SlowWS(FakeWS):
    def __init__(self, root):
        super().__init__()
        self.root = Path(root)

    def new_branch(self, name, branch):
        path = self.root / name
        path.mkdir(parents=True, exist_ok=True)
        return path


class ChildWatch(stall.StallWatch):
    """A watch that checks a turn only while its child is busy (#1193): from the file ``busy``,
    which the child writes as its busy loop starts, to the file ``done``, written as it ends.
    The turn's check starts with the first of them, its times in ``checks``."""

    def __init__(self, busy, done, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.busy, self.done, self.checks = busy, done, []

    def turn(self, agent, workdir):
        check = None

        def gated(pid):
            nonlocal check
            if not self.busy.exists() or self.done.exists():
                return
            if check is None:
                check = stall.StallWatch.turn(self, agent, workdir)
            self.checks.append(self.clock())
            check(pid)
        return gated


class EventWatch(stall.StallWatch):
    """A watch that checks a turn once for each event the agent writes to ``transcript``, on
    simulated time (#1206). The clock stays still between checks, and each check moves it to the
    time of the newest write plus one check interval, so a pause of the scheduler between two
    writes is no silence. After each check the watch writes the number of events it saw to
    ``observed``, which the agent waits for before it writes the next one. CPU is never activity:
    only the transcript keeps the turn active. ``checks`` holds the events seen and the clock of
    each check."""

    def __init__(self, transcript, observed, *args, **kwargs):
        super().__init__(*args, clock=Clock(), cpu=lambda pid: {}, **kwargs)
        self.transcript, self.observed, self.checks = transcript, observed, []

    def turn(self, agent, workdir):
        check = None

        def synced(pid):
            nonlocal check
            try:
                written = self.transcript.stat().st_mtime
                events = len(self.transcript.read_text().splitlines())
            except FileNotFoundError:
                return
            if events <= (self.checks[-1][0] if self.checks else 0):
                return  # no new event since the previous check
            self.clock.now = written + self.interval
            if check is None:
                check = stall.StallWatch.turn(self, agent, workdir)
            self.checks.append((events, self.clock.now))
            check(pid)
            self.observed.write_text(str(events))
        return synced


@unittest.skipUnless(HAS_PROC, 'needs /proc')
class StalledTickTests(unittest.TestCase):
    """A tick with a real agent process, a stand-in for the CLI."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(os.path.realpath(self.tmp.name))
        self.state = self.root / 'state'
        self.home = self.root / 'home'
        self.out = self.root / 'out.json'
        self.out.write_text(json.dumps({'is_error': False, 'structured_output': implemented()}))
        self.seen = self.root / 'seen.json'
        self.logs = []

    def tick(self, script, action='warn', watch=stall.StallWatch):
        """One tick that implements issue #5 with ``script`` as the agent CLI, its turn checked
        by a ``watch`` (``self.watch``)."""
        cfg = dataclasses.replace(CFG, agent_stall_action=action)
        current = activity.Activity(self.state)
        self.watch = watch = watch(0.5, cfg.agent_stall_action, log=self.logs.append,
                                   activity=current, home=self.home, interval=0.1)
        runner = agents.AgentRunner(self.state / 'logs', 60, stall=watch,
                                    on_turn=lambda agent, path: current.turn(agent.key, path))
        self.gh = FakeGH()
        self.gh.labels[5] = {'agent:ready'}  # as the snapshot read it: the takeover reads it again
        d = Dispatcher(cfg, self.gh, SlowWS(self.root / 'worktrees'), runner,
                       log=self.logs.append, activity=current)
        d.snapshot = lambda: Snapshot([], [ready(5)], [])
        with mock.patch.object(agents, 'build_command', return_value=(['bash', '-c', script], None)), \
                mock.patch.object(runner, 'version', return_value='9.9'):
            started = time.monotonic()
            self.assertEqual(d.tick(), [Action('implement', 5)])
        return time.monotonic() - started

    def finish(self):
        """Shell code that saves the activity record as `status` reads it, then answers."""
        return (f'cp {shlex.quote(str(self.state / activity.FILE))} {shlex.quote(str(self.seen))};'
                f' cat {shlex.quote(str(self.out))}')

    def test_silent_agent_is_reported_in_the_log_and_in_status_without_interruption(self):
        self.tick(f'sleep 1.5; {self.finish()}')
        stalled = [line for line in self.logs if 'stalled' in line]
        self.assertEqual(len(stalled), 1, self.logs)
        self.assertIn(f'{IMPL} in issue-5 stalled: no transcript event nor child process using '
                      'CPU', stalled[0])
        self.assertIn('not stopped (agent_stall_action = "warn")', stalled[0])
        self.assertEqual(self.gh.created[0]['head'], 'agent/issue-5')  # the turn went on
        status = self.state / 'status'
        status.mkdir()
        (status / activity.FILE).write_bytes(self.seen.read_bytes())
        line = activity.describe(status, held=lambda path: True)
        self.assertTrue(line.startswith(f'stalled: implement #5 with {IMPL}, no agent activity '
                                        'for '), line)

    def test_agent_writing_events_is_not_reported(self):
        # The agent writes an event, then waits until a check has seen it (#1206): the checks
        # follow the writes, on the clock of the writes, whatever the load of the runner.
        folder = follow.claude_dirs(self.home, self.root / 'worktrees' / 'issue-5')[0]
        folder.mkdir(parents=True)
        transcript, observed = folder / 's.jsonl', self.root / 'observed'
        t, o = shlex.quote(str(transcript)), shlex.quote(str(observed))
        self.tick(f'for i in $(seq 10); do echo "{{}}" >> {t}; sleep 0.1; n=0; '
                  f'until [ "$(cat {o} 2>/dev/null)" = "$i" ] || [ $n -ge 400 ]; do '
                  f'sleep 0.05; n=$((n+1)); done; done; {self.finish()}',
                  watch=functools.partial(EventWatch, transcript, observed))
        self.assertEqual([line for line in self.logs if 'stalled' in line], [], self.logs)
        self.assertNotIn('stalled', json.loads(self.seen.read_text()))
        # One check for each event, spanning more than the stall limit: without the events,
        # the last checks would find the turn silent.
        checks = self.watch.checks
        self.assertEqual([events for events, _ in checks], list(range(1, 11)))
        self.assertGreater(checks[-1][1] - checks[0][1], self.watch.seconds)

    def test_agent_with_a_busy_child_is_not_reported(self):
        # The child starts late, as under a loaded parallel runner (#1193): the silence before
        # it would be a real stall, so the watch checks the turn only during the child's busy
        # loop. The silent agent of the other tests keeps the proof of a real stall.
        marks = self.root / 'busy', self.root / 'done'
        busy = (f'import pathlib, time\nbusy, done = map(pathlib.Path, {tuple(map(str, marks))})\n'
                'busy.touch()\nt = time.time()\nwhile time.time() - t < 1.5: pass\ndone.touch()')
        self.tick(f'sleep 0.6; python3 -c {shlex.quote(busy)}; {self.finish()}',
                  watch=functools.partial(ChildWatch, *marks))
        self.assertEqual([line for line in self.logs if 'stalled' in line], [], self.logs)
        self.assertEqual(self.gh.created[0]['head'], 'agent/issue-5')
        # The checks spanned more than the stall limit with no transcript event: only the CPU
        # of the child kept the turn active.
        checks = self.watch.checks
        self.assertGreaterEqual(len(checks), 2)
        self.assertGreater(checks[-1] - checks[0], self.watch.seconds)

    def test_abort_stops_the_agent_and_escalates_with_a_comment(self):
        pid_file = self.root / 'pid'
        elapsed = self.tick(f'sleep 60 & echo $! > {shlex.quote(str(pid_file))}; sleep 60; '
                            f'{self.finish()}', action='abort')
        self.assertLess(elapsed, 30)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[5], {'agent:needs-operator'})
        number, body = self.gh.comments[-1]
        self.assertEqual(number, 5)
        self.assertIn(f'{IMPL} in issue-5 stalled: no transcript event nor child process', body)
        self.assertIn('agent_stall_action = "abort"', body)
        wait_gone(self, int(pid_file.read_text()), 'the agent background child outlived the abort')
        self.assertIsNone(activity.read(self.state))


if __name__ == '__main__':
    unittest.main()
