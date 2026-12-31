"""devloop: ``devloop run`` reads the configuration and its local overlay again before each tick
(#278). Only ``max_open_prs``, ``max_parked_prs``, ``max_review_rounds``, ``[delegations]`` and,
since #980, the operating limits change while the loop runs, for the actions that start from the
next tick; any other key waits for a restart, and a configuration that does not load leaves the
previous one in use."""

import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
from devloop import agents, config, notify, pin, report
from devloop.config import LIVE_KEYS, LIVE_TABLE_KEYS, Reloader
from devloop.dispatcher import Dispatcher
from devloop.journal import MIB, TurnJournal
from devloop.planning import Action, Snapshot
from devloop.stall import StallWatch
from devloop.watch import NOTHING_NEW
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, FakeRunner, FakeWS, raw_review, ready

REPO = Path(__file__).resolve().parent.parent


class FilesCase(unittest.TestCase):
    """A config.toml (this repository's as one file, ``devloop_project.text``) and an overlay in a
    temporary directory."""

    OVERLAY = 'max_open_prs = 1\n'

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.base = self.tmp / 'config.toml'
        self.base.write_text(devloop_project.text(), encoding='utf-8')
        self.local = self.tmp / 'config.local.toml'
        self.local.write_text(self.OVERLAY, encoding='utf-8')
        self.cfg = config.load_config(self.base, self.local)
        self.logs = []
        self.reloader = Reloader(self.cfg, self.base, self.local, log=self.logs.append)

    def overlay(self, text):
        self.local.write_text(text, encoding='utf-8')


class ReloaderTests(FilesCase):
    def test_unchanged_files_keep_the_configuration(self):
        self.assertIs(self.reloader.refresh(), self.cfg)
        self.assertIs(self.reloader.refresh(), self.cfg)
        self.assertEqual(self.logs, [])

    def test_the_limits_of_the_overlay_apply_from_the_next_tick(self):
        self.overlay('max_open_prs = 4\nmax_parked_prs = 5\nmax_review_rounds = 6\n')
        new = self.reloader.refresh()
        self.assertEqual((new.max_open_prs, new.max_parked_prs, new.max_review_rounds),
                         (4, 5, 6))
        for field in config.dataclasses.fields(config.Config):
            if field.name not in LIVE_KEYS:
                self.assertEqual(getattr(new, field.name), getattr(self.cfg, field.name))
        self.assertIn('config: max_open_prs 1 -> 4 from this tick', self.logs)
        self.assertIn('config: max_parked_prs 3 -> 5 from this tick', self.logs)
        self.assertIn('config: max_review_rounds 3 -> 6 from this tick', self.logs)
        self.logs.clear()
        self.assertIs(self.reloader.refresh(), new)  # read again only after the next change
        self.assertEqual(self.logs, [])

    def test_a_change_of_the_installations_config_is_read_too(self):
        text = self.base.read_text(encoding='utf-8')
        self.base.write_text(text.replace('\nmax_review_rounds = 3', '\nmax_review_rounds = 5', 1),
                             encoding='utf-8')
        self.assertEqual(self.reloader.refresh().max_review_rounds, 5)

    def test_an_invalid_overlay_leaves_the_previous_configuration_in_use(self):
        for text in ('max_open_prs = \n', 'bogus = 1\n', 'max_open_prs = 0\n',
                     'max_open_prs = "3"\n', '[merge]\nmode = "always"\n',
                     'roles = 1\n', b'\xff\xfe'):
            with self.subTest(text=text):
                self.logs.clear()
                if isinstance(text, bytes):
                    self.local.write_bytes(text)
                else:
                    self.overlay(text)
                self.assertIs(self.reloader.refresh(), self.cfg)
                self.assertEqual(len(self.logs), 1)
                self.assertTrue(self.logs[0].startswith(
                    'config: changed but not valid, the previous configuration stays in use: '),
                    self.logs[0])
                # The error is logged once, not at every tick.
                self.assertIs(self.reloader.refresh(), self.cfg)
                self.assertEqual(len(self.logs), 1)
        self.overlay('max_open_prs = 3\n')
        self.assertEqual(self.reloader.refresh().max_open_prs, 3)

    def test_a_removed_overlay_leaves_the_previous_configuration_in_use(self):
        self.local.unlink()
        self.assertIs(self.reloader.refresh(), self.cfg)
        self.assertIn('cannot be read', self.logs[0])

    def test_any_other_key_waits_for_a_restart(self):
        self.overlay('max_open_prs = 3\nstate_dir = "elsewhere"\n'
                     'trusted_users = ["someone"]\nmax_parallel_actions = 1\n'
                     '[merge]\nmode = "strict"\n[pin]\nauto = true\n'
                     # The supervisor actor: since #499 no agent key without a role.
                     '[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
                     'provider = "anthropic"\nmodel = "claude-opus-5-5"\n')
        new = self.reloader.refresh()
        self.assertEqual(new.max_open_prs, 3)
        self.assertEqual(
            (new.state_dir, new.trusted_users, new.max_parallel_actions, new.merge, new.pin,
             new.supervisor),
            (self.cfg.state_dir, self.cfg.trusted_users, self.cfg.max_parallel_actions,
             self.cfg.merge, self.cfg.pin, self.cfg.supervisor))
        restart = [line for line in self.logs if 'only after a restart' in line]
        self.assertEqual(len(restart), 1)
        for key in ('state_dir', 'trusted_users', 'max_parallel_actions', 'merge', 'pin',
                    'supervisor'):
            self.assertIn(key, restart[0])
        self.assertNotIn('max_open_prs', restart[0])

    def test_a_change_before_the_reloader_exists_is_read_at_the_first_tick(self):
        # main loads the configuration and only then creates the reloader: an overlay changed
        # in between is not taken as the one already applied.
        cfg = config.load_config(self.base, self.local)
        self.overlay('max_open_prs = 2\n')
        reloader = Reloader(cfg, self.base, self.local, log=self.logs.append)
        for _ in range(3):
            self.assertEqual(reloader.refresh().max_open_prs, 2)
        self.assertEqual(self.logs, ['config: max_open_prs 1 -> 2 from this tick'])


class RunLoopTests(FilesCase):
    """``cli.run_loop`` with the reloader ``main`` gives it."""

    def test_a_new_max_open_prs_starts_an_action_while_another_runs(self):
        # Continuous mode, one PR slot: #9 starts. The operator raises max_open_prs while it
        # runs, and the next tick starts #10 alongside it; #9 ends as it would have.
        self.overlay('max_open_prs = 1\nmax_parallel_actions = 3\n')
        self.cfg = config.load_config(self.base, self.local)
        self.reloader = Reloader(self.cfg, self.base, self.local, log=self.logs.append)
        gh = FakeGH()
        gh.time_left = None  # the wait for news bounds the client's calls with it
        d = Dispatcher(self.cfg, gh, FakeWS(), FakeRunner(), log=lambda line: None)
        snapshots = []

        def snapshot():
            snapshots.append(d.cfg.max_open_prs)
            if len(snapshots) > 2:
                return Snapshot([], [], [])
            return Snapshot([], [ready(9), ready(10)], [])
        d.snapshot = snapshot
        release = threading.Event()
        events = []

        def implement(number, queued=False):
            events.append(('start', number, [a for a, _ in d.workers.running()]))
            if number == 10:
                (self.tmp / 'STOP').touch()
                release.set()
            else:
                release.wait(timeout=10)
            events.append(('end', number))
        d._do_implement = implement
        waits = []

        class Producer:  # the reader of GitHub of the loop (#683): its waits, without reads
            def __init__(producer, watcher, stream, *, log):
                pass

            def start(producer, stopped):
                pass

            def close(producer):
                pass

            def wait(producer, seconds, sleep, check):
                waits.append(1)
                if len(waits) == 1:  # the operator edits the overlay during the wait
                    self.overlay('max_open_prs = 2\nmax_parallel_actions = 3\n')
                    return 0
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    time.sleep(0.01)
                    if (self.tmp / 'STOP').exists() or d.workers.ended():
                        return 0
                (self.tmp / 'STOP').touch()  # a test that fails ends anyway
                return NOTHING_NEW
        with mock.patch.object(cli.events, 'Producer', Producer), mock.patch.object(cli, 'log'):
            code = cli.run_loop(self.cfg, self.tmp, d, 900, self.reloader)
        self.assertEqual(code, 0)
        self.assertEqual(snapshots[:2], [1, 2])
        self.assertEqual(d.cfg.max_open_prs, 2)
        self.assertIn('config: max_open_prs 1 -> 2 from this tick', self.logs)
        self.assertEqual(events[0], ('start', 9, [Action('implement', 9)]))
        start10 = events.index(('start', 10, [Action('implement', 9), Action('implement', 10)]))
        self.assertLess(start10, events.index(('end', 9)))  # #10 started while #9 ran
        self.assertIn(('end', 9), events)  # the running action was not touched

    def test_an_invalid_overlay_does_not_stop_the_loop(self):
        ticks = []
        d = SimpleNamespace(cfg=self.cfg, gh=mock.Mock(time_left=None), identities=None)

        def tick():
            ticks.append(d.cfg)
            if len(ticks) == 1:
                self.overlay('max_open_prs = [\n')
            elif len(ticks) == 3:
                (self.tmp / 'STOP').touch()
            return [Action('implement', len(ticks))]
        d.tick = tick
        with mock.patch.object(cli, 'log') as log:
            code = cli.run_loop(self.cfg, self.tmp, d, 900, self.reloader)
        self.assertEqual(code, 0)
        self.assertEqual(len(ticks), 3)
        self.assertTrue(all(cfg is self.cfg for cfg in ticks))
        self.assertFalse(any('tick failed' in str(call) for call in log.call_args_list))
        self.assertEqual(len(self.logs), 1)
        self.assertIn('previous configuration stays in use', self.logs[0])

    def test_main_gives_run_the_files_it_started_with(self):
        seen = []
        with mock.patch.object(cli, 'build', return_value=(self.cfg, self.tmp, None)), \
                mock.patch.object(cli, 'log'), \
                mock.patch.object(cli, 'run_loop',
                                  lambda cfg, state, d, timeout, reloader: seen.append(reloader)
                                  or 0):
            cli.main(['--config', str(self.base), '--local-config', str(self.local), 'run'])
        self.assertEqual(seen[0].paths, {'config': self.base, 'local': self.local})
        self.assertIs(seen[0].cfg, self.cfg)


def turn_output():
    out = json.dumps({'status': 'SUCCESS', 'structured_output': raw_review()})
    return SimpleNamespace(returncode=0, stdout=out, stderr='')


class OperatingLimitsTests(FilesCase):
    """#980: the operating limits are read again before each tick, the other keys of their
    tables are not."""

    LIMITS = ('agent_timeout_seconds = 7200\ntest_timeout_seconds = 1800\n'
              'agent_command_timeout_seconds = 300\nagent_stall_seconds = 600\n'
              'agent_stall_action = "abort"\nconclave_substitute_timeout_seconds = 3600\n'
              'max_requested_fix_rounds = 1\nmax_actions_per_tick = 2\n'
              'implement_test_retries = 0\njournal_max_mib = 128\n'
              '[ci]\ngrace_minutes = 10\nrequired_timeout_minutes = 60\n'
              '[gc]\npins = false\nkeep_pins = 3\nworktrees = false\nlogs = true\nlog_days = 7\n'
              'interval_minutes = 30\n'
              '[report]\ninterval = 30\n')

    def wait_for_the_restart(self, minutes):
        """``[pin] restart_max_wait_minutes`` of config.toml: the overlay has only ``auto``."""
        text = self.base.read_text(encoding='utf-8')
        old = '\nrestart_max_wait_minutes = 30\n'
        self.assertIn(old, text)
        self.base.write_text(text.replace(old, f'\nrestart_max_wait_minutes = {minutes}\n', 1),
                             encoding='utf-8')

    def test_the_operating_limits_apply_from_the_next_tick(self):
        self.overlay('max_open_prs = 1\n' + self.LIMITS)
        self.wait_for_the_restart(45)
        new = self.reloader.refresh()
        top = {'agent_timeout_seconds': 7200, 'test_timeout_seconds': 1800,
               'agent_command_timeout_seconds': 300, 'agent_stall_seconds': 600,
               'agent_stall_action': 'abort', 'conclave_substitute_timeout_seconds': 3600,
               'max_requested_fix_rounds': 1, 'max_actions_per_tick': 2,
               'implement_test_retries': 0, 'journal_max_mib': 128}
        self.assertEqual({key: getattr(new, key) for key in top}, top)
        self.assertEqual((new.ci.grace_minutes, new.ci.required_timeout_minutes), (10, 60))
        self.assertEqual(new.pin.restart_max_wait_minutes, 45)
        self.assertEqual(new.gc, config.GCPolicy(pins=False, keep_pins=3, worktrees=False,
                                                 logs=True, log_days=7, interval_minutes=30))
        self.assertEqual(new.report.interval, 30)
        self.assertFalse([line for line in self.logs if 'only after a restart' in line])
        for key in top:
            self.assertIn(f'config: {key} {getattr(self.cfg, key)} -> {top[key]} from this tick',
                          self.logs)
        for line in ('config: ci.grace_minutes 5 -> 10 from this tick',
                     'config: pin.restart_max_wait_minutes 30 -> 45 from this tick',
                     'config: gc.keep_pins 5 -> 3 from this tick',
                     'config: report.interval 15 -> 30 from this tick'):
            self.assertIn(line, self.logs)
        # The other keys of those tables stay as they were.
        self.assertEqual((new.pin.auto, new.pin.paths, new.ci.final_workflow, new.report.issue),
                         (self.cfg.pin.auto, self.cfg.pin.paths, self.cfg.ci.final_workflow,
                          self.cfg.report.issue))

    def test_merge_mode_and_pin_auto_wait_for_a_restart_beside_a_live_key_of_pin(self):
        self.overlay('max_open_prs = 1\n[merge]\nmode = "strict"\n[pin]\nauto = true\n')
        self.wait_for_the_restart(45)
        new = self.reloader.refresh()
        self.assertNotEqual(self.cfg.merge.mode, 'strict')
        self.assertEqual(new.merge, self.cfg.merge)
        self.assertFalse(new.pin.auto)
        self.assertEqual(new.pin.restart_max_wait_minutes, 45)
        restart = [line for line in self.logs if 'only after a restart' in line]
        self.assertEqual(restart, ['config: merge, pin.auto changed: the change applies only '
                                   'after a restart, the running values stay in use'])
        self.assertIn('config: pin.restart_max_wait_minutes 30 -> 45 from this tick', self.logs)

    def test_during_run_merge_mode_and_pin_auto_keep_the_values_of_the_start(self):
        ticks = []
        d = SimpleNamespace(cfg=self.cfg, gh=mock.Mock(time_left=None), identities=None)

        def tick():
            ticks.append(d.cfg)
            if len(ticks) == 1:
                self.overlay('max_open_prs = 1\nagent_timeout_seconds = 7200\n'
                             '[merge]\nmode = "strict"\n[pin]\nauto = true\n')
            else:
                (self.tmp / 'STOP').touch()
            return [Action('implement', len(ticks))]
        d.tick = tick
        with mock.patch.object(cli, 'log'):
            code = cli.run_loop(self.cfg, self.tmp, d, 900, self.reloader)
        self.assertEqual(code, 0)
        self.assertEqual((ticks[1].merge, ticks[1].pin), (self.cfg.merge, self.cfg.pin))
        self.assertEqual(ticks[1].agent_timeout_seconds, 7200)
        self.assertIn('config: merge, pin.auto changed: the change applies only after a '
                      'restart, the running values stay in use', self.logs)

    def test_the_interval_of_notify_is_read_again_and_its_channel_is_not(self):
        table = '[notify]\nbackend = "telegram"\ntoken_file = "/keys/bot"\n'
        self.overlay(table + 'chat_id = "123"\n')
        cfg = config.load_config(self.base, self.local)
        reloader = Reloader(cfg, self.base, self.local, log=self.logs.append)
        reloader.refresh()
        self.overlay(table + 'chat_id = "456"\ninterval = 60\n')
        new = reloader.refresh()
        self.assertEqual((new.notify.interval, new.notify.chat_id), (60, '123'))
        self.assertIn('config: notify.interval 900 -> 60 from this tick', self.logs)
        self.assertIn('config: notify.chat_id changed: the change applies only after a restart, '
                      'the running values stay in use', self.logs)

    def test_the_lists_say_the_keys_of_the_issue(self):
        for key in ('agent_timeout_seconds', 'test_timeout_seconds',
                    'agent_command_timeout_seconds', 'agent_stall_seconds', 'agent_stall_action',
                    'conclave_substitute_timeout_seconds', 'max_requested_fix_rounds',
                    'max_actions_per_tick', 'implement_test_retries', 'journal_max_mib'):
            self.assertIn(key, LIVE_KEYS)
        self.assertEqual(LIVE_TABLE_KEYS['pin'], ('restart_max_wait_minutes',))
        for key in ('trusted_users', 'merge', 'pin', 'roles', 'agents', 'reviewers',
                    'implementer', 'implementers', 'state_dir', 'test_cmd', 'local_tests',
                    'tests', 'budget', 'max_parallel_actions', 'run', 'report', 'direction',
                    'apps', 'review_policy', 'protected_paths'):
            self.assertNotIn(key, LIVE_KEYS)
        self.assertNotIn('budget', LIVE_TABLE_KEYS)


class LiveLimitsTests(unittest.TestCase):
    """``cli.live_limits``: the parts ``build`` made with the limits of the start."""

    def test_the_parts_built_at_the_start_get_the_new_limits(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        env = {'BASH_DEFAULT_TIMEOUT_MS': '600000', 'BASH_MAX_TIMEOUT_MS': '99',
               'HOME': '/home/x'}
        stall = StallWatch(900, 'warn', log=lambda line: None, home=tmp)
        runner = agents.AgentRunner(tmp, 3600, env=env, stall=stall)
        journal = TurnJournal(None)
        pinner = pin.AutoPin(tmp, tmp, keep=5)
        notifier = notify.Notifier(config.NotifyPolicy(), tmp)
        daily = report.AutoReport(None, tmp, 15, log=lambda line: None)
        d = SimpleNamespace(runner=runner, ledger=SimpleNamespace(journal=journal),
                            pinner=pinner, notifier=notifier)
        cfg = config.dataclasses.replace(
            CFG, agent_timeout_seconds=7200, agent_stall_seconds=300,
            agent_stall_action='abort', agent_command_timeout_seconds=120,
            test_timeout_seconds=1800, journal_max_mib=8,
            gc=config.GCPolicy(keep_pins=2), notify=config.NotifyPolicy(interval=60),
            report=config.ReportPolicy(interval=30))
        # The operator set BASH_MAX_TIMEOUT_MS in the service's environment: it stays.
        cli.live_limits(d, cfg, daily, environ={'BASH_MAX_TIMEOUT_MS': '99'})
        self.assertEqual(runner.timeout, 7200)
        new_stall = runner.limits()[1]
        self.assertEqual((new_stall.seconds, new_stall.action), (300, 'abort'))
        self.assertEqual((stall.seconds, stall.action), (900, 'warn'))  # the old turns' watch
        self.assertIs(runner._env, env)  # the same environment, the tests' too
        self.assertEqual(env, {'BASH_DEFAULT_TIMEOUT_MS': '120000', 'BASH_MAX_TIMEOUT_MS': '99',
                               'HOME': '/home/x'})
        self.assertEqual(journal.max_bytes, 8 * MIB)
        self.assertEqual(pinner.keep, 2)
        self.assertEqual(notifier.policy.interval, 60)
        self.assertEqual(daily.interval, 30 * 60)
        # [gc] pins off: a pin keeps every copy, as at the start (keep_pins).
        cli.live_limits(d, config.dataclasses.replace(cfg, gc=config.GCPolicy(pins=False)))
        self.assertIsNone(pinner.keep)

    def test_a_dispatcher_without_those_parts_is_left_alone(self):
        cli.live_limits(SimpleNamespace(runner=FakeRunner()), CFG)


class RunningTurnTests(FilesCase):
    """#980: a new ``agent_timeout_seconds`` holds for the turns that start from the next tick,
    without a restart; a turn running keeps its own."""

    def runner(self, release, running, timeouts, during):
        def run(argv, **kw):
            if argv[-1] == '--version':
                return SimpleNamespace(returncode=0, stdout='agy 1.4.2', stderr='')
            timeouts.append(kw['timeout'])
            if len(timeouts) == 1:  # the first turn runs until released
                running.set()
                release.wait(timeout=10)
            else:
                during.append(sorted(runner.deadlines()))
            return turn_output()
        runner = agents.AgentRunner(self.tmp / 'logs', self.cfg.agent_timeout_seconds, run=run,
                                    monotonic=lambda: 100.0)
        return runner

    def test_a_new_agent_timeout_holds_for_the_turns_of_the_next_tick(self):
        release, running = threading.Event(), threading.Event()
        timeouts, during, ticks = [], [], []
        runner = self.runner(release, running, timeouts, during)
        (self.tmp / 'logs').mkdir()
        d = SimpleNamespace(cfg=self.cfg, gh=mock.Mock(time_left=None), identities=None,
                            runner=runner)
        first = threading.Thread(target=lambda: runner.run(
            CFG.agent('agy'), 'review', 'p', 'review', str(self.tmp), 'pr-1'))

        def tick():
            ticks.append(d.cfg.agent_timeout_seconds)
            if len(ticks) == 1:  # a turn starts, and the operator raises the limit meanwhile
                first.start()
                self.assertTrue(running.wait(timeout=10))
                self.overlay('max_open_prs = 1\nagent_timeout_seconds = 7200\n')
            else:  # the next tick: a new turn while the first still runs
                runner.run(CFG.agent('agy'), 'review', 'p', 'review', str(self.tmp), 'pr-2')
                release.set()
                first.join(timeout=10)
                (self.tmp / 'STOP').touch()
            return [Action('review', len(ticks))]
        d.tick = tick
        with mock.patch.object(cli, 'log'):
            code = cli.run_loop(self.cfg, self.tmp, d, 900, self.reloader)
        self.assertEqual(code, 0)
        self.assertEqual(ticks, [3600, 7200])
        self.assertEqual(timeouts, [3600, 7200])
        # While the second turn ran, the first still had the end of its own limit.
        self.assertEqual(during, [[3700.0, 7300.0]])
        self.assertEqual(runner.deadlines(), [])
        self.assertIn('config: agent_timeout_seconds 3600 -> 7200 from this tick', self.logs)
        self.assertFalse([line for line in self.logs if 'only after a restart' in line])

    def test_an_action_of_the_continuous_mode_keeps_the_limits_it_started_with(self):
        release, running = threading.Event(), threading.Event()
        timeouts, during, seen = [], [], []
        runner = self.runner(release, running, timeouts, during)
        release.set()  # no wait: the action's turn runs at once
        (self.tmp / 'logs').mkdir()
        d = Dispatcher(self.cfg, FakeGH(), FakeWS(), runner, log=lambda line: None)

        def started(action, prs):
            seen.append((d.cfg.agent_timeout_seconds, d.cfg.implement_test_retries))
            runner.run(CFG.agent('agy'), 'review', 'p', 'review', str(self.tmp), 'pr-1')
            seen.append(d.cfg.agent_timeout_seconds)
        d._run_started = started
        job = d._held_job(Action('implement', 9), {})  # the action starts with these limits
        new = config.dataclasses.replace(self.cfg, agent_timeout_seconds=7200,
                                         implement_test_retries=0)
        d.cfg = new  # the next tick's, read while the action runs
        cli.live_limits(d, new)
        thread = threading.Thread(target=job)
        thread.start()
        thread.join(timeout=10)
        self.assertEqual(seen, [(3600, 1), 3600])
        self.assertEqual(timeouts, [3600])
        self.assertIs(d.cfg, new)  # outside the action, the new limits
        self.assertEqual(runner.limits()[0], 7200)

    def test_a_delegation_turned_off_is_revoked_for_an_action_already_running(self):
        # Only the operating limits of #980 are held: a delegation turned off while an action
        # runs refuses the next command of that action (guide, «Changes while the loop runs»).
        cfg = config.dataclasses.replace(
            self.cfg, delegations=config.dataclasses.replace(self.cfg.delegations, merge=True))
        d = Dispatcher(cfg, FakeGH(), FakeWS(), FakeRunner(), log=lambda line: None)
        seen, traced = [], []

        def started(action, prs):
            seen.append((d.cfg.delegations.merge, d.cfg.max_open_prs,
                         d.cfg.agent_timeout_seconds))
            d._delegated_merge(None, 7, [], {'by': 'supervisor', 'reason': f'{"a" * 40} ok'},
                               lambda event, text: traced.append((event, text)))
        d._run_started = started
        job = d._held_job(Action('supervise', 7), {})  # started with the delegation on
        new = config.dataclasses.replace(
            cfg, delegations=config.dataclasses.replace(cfg.delegations, merge=False),
            max_open_prs=9, agent_timeout_seconds=7200)
        d.cfg = new  # the next tick's: the operator turned the delegation off
        thread = threading.Thread(target=job)
        thread.start()
        thread.join(timeout=10)
        self.assertEqual(seen, [(False, 9, 3600)])
        self.assertEqual([event for event, _ in traced], ['refused'])
        texts = d._merge_texts()
        self.assertIn(texts('delegation_off'), traced[0][1])

    def test_the_parallel_reviews_of_an_action_keep_the_limits_it_started_with(self):
        release, running = threading.Event(), threading.Event()
        timeouts, during, seen = [], [], []
        runner = self.runner(release, running, timeouts, during)
        release.set()
        (self.tmp / 'logs').mkdir()
        d = Dispatcher(self.cfg, FakeGH(), FakeWS(), runner, log=lambda line: None)
        lock = threading.Lock()

        def review(key):
            with lock:
                seen.append((key, d.cfg.agent_timeout_seconds, d.cfg.max_open_prs))
            return runner.run(CFG.agent('agy'), 'review', 'p', 'review', str(self.tmp),
                              f'pr-1-{key}')

        def started(action, prs):
            outcome = d._together(['claude', 'codex'], review)
            self.assertEqual([exc for _, _, exc in outcome], [None, None])
        d._run_started = started
        job = d._held_job(Action('review', 1), {})  # the action starts with 3600
        new = config.dataclasses.replace(self.cfg, agent_timeout_seconds=7200, max_open_prs=9)
        d.cfg = new  # read before the reviews of the action start
        cli.live_limits(d, new)
        thread = threading.Thread(target=job)
        thread.start()
        thread.join(timeout=10)
        self.assertEqual(sorted(seen), [('claude', 3600, 9), ('codex', 3600, 9)])
        self.assertEqual(sorted(timeouts), [3600, 3600])
        self.assertIs(d.cfg, new)
        self.assertEqual(runner.limits()[0], 7200)


class DocumentationTests(unittest.TestCase):
    def test_the_documents_say_which_keys_are_read_again(self):
        guide = (REPO / 'docs' / 'devloop' / 'guide.md').read_text(encoding='utf-8')
        start = guide.index('#### Changes while the loop runs')
        section = guide[start:guide.index('\n#### ', start + 1)]
        for needle in ('`max_open_prs`, `max_parked_prs` and `max_review_rounds`',
                       '`agent_timeout_seconds`', '`[pin] restart_max_wait_minutes`',
                       'keeps the limits it started with',
                       '**Every other key needs a restart**', '`[merge]`', '`[pin] auto`',
                       '`trusted_users`', '`[apps]`', '`state_dir`',
                       'the previous configuration stays in use', 'not interrupted'):
            self.assertIn(needle, section)
        self.assertIn('(#changes-while-the-loop-runs)', guide)
        reference = (REPO / 'docs' / 'devloop' / 'reference.md').read_text(encoding='utf-8')
        self.assertIn('guide.md#changes-while-the-loop-runs', reference)


if __name__ == '__main__':
    unittest.main()
