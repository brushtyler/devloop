"""Each turn in a transient systemd unit (ADR 0011, issue #742): the helper of the host, its
arguments and the properties it fixes, the start of the turns and of the test command through
it, the proof that the unit is closed, the turn stopped for memory, the sweep at the start."""

import dataclasses
import getpass
import json
import os
import re
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
from devloop import agents, config, turnunit, workspace
from devloop.agentuser import AgentUser
from devloop.turnunit import MARKER, TurnNotClosed, TurnUnits, TurnUnitError
from devloop.workspace import Workspace

from helpers import devloop_project

ROOT = Path(__file__).resolve().parents[1]
OPS = ROOT / 'ops'
HELPER_TEMPLATE = OPS / 'host' / 'turn-unit.sh'
CFG = dataclasses.replace(devloop_project.load(), max_parallel_actions=1)
HELPER = '/usr/local/sbin/devloop-turn-unit'
HOME = '/home/devloop-agent'
BASH = '/usr/bin/bash'


def review():
    return {'verdict': 'approve', 'summary': 'ok', 'blocking_findings': [],
            'non_blocking_findings': [], 'previous_findings': [], 'human_reason': '',
            'checks_performed': ['read diff']}


def marker(result='success', closed='yes', unit='devloop-turn-_default-0123456789ab.service',
           oom_limit=None):
    """The last line of the helper; ``oom_limit``, the field of an OOM kill (#1174), left out by
    default, as a helper before it."""
    limit = f' oom_limit={oom_limit}' if oom_limit is not None else ''
    return f'{MARKER} unit={unit} result={result} closed={closed} memory_max=50%{limit}'


# The kernel's lines of an OOM kill (#1174), as ``journalctl -k -o cat`` gives them
# (``dump_oom_victim`` and ``mem_cgroup_print_oom_context`` of the kernel): the cgroup whose limit
# made the OOM killer act (``oom_memcg``), or ``global_oom`` for the whole host (#1233), and the
# victim's. ``constraint``: of a global OOM, ``CONSTRAINT_NONE`` for the memory of the whole
# host, ``CONSTRAINT_CPUSET`` or ``CONSTRAINT_MEMORY_POLICY`` for a part of it only.
SLICE = '/devloop.slice/devloop-turns.slice'


def kernel_oom(task_unit, memcg=None, task='node', pid=4242, constraint='CONSTRAINT_NONE'):
    context = f',oom_memcg={memcg}' if memcg is not None else ',global_oom'
    constraint = 'CONSTRAINT_MEMCG' if memcg is not None else constraint
    return (f'oom-kill:constraint={constraint},nodemask=(null),cpuset=/,mems_allowed=0{context},'
            f'task_memcg={task_unit},task={task},pid={pid},uid=1001')


def cli_listing():
    """An empty listing of the directories of the CLIs (#517), with every directory there."""
    from devloop import agentuser
    out = []
    for d in (*agentuser.CLI_DIRS, agentuser.HOME_ROOT):  # and the root of the home (#792)
        out.append(f'D:{d}')
        out += [f'e:d:0:{c.rpartition("/")[2]}' for c in agentuser.CLI_DIRS
                if (c.rpartition('/')[0] or agentuser.HOME_ROOT) == d]
    return ''.join(f'{r}\0' for r in [*out, 'E:']).encode()


class FakeHost:
    """The helper's ``stop``, ``status`` and ``sweep``, and the probes of the agent user, as a
    fake ``run``: ``closed`` says what ``status`` answers."""

    def __init__(self, closed=True, sweep=(0, '')):
        self.calls = []
        self.closed = closed
        self.sweep = sweep

    def __call__(self, argv, **kw):
        self.calls.append(list(argv))
        if 'cli-state' in argv:
            return SimpleNamespace(returncode=0, stdout=cli_listing(), stderr=b'')
        if argv[:4] == ['sudo', '-n', '--', HELPER]:
            action = argv[4]
            if action == 'status':
                closed = self.closed if not callable(self.closed) else self.closed()
                return SimpleNamespace(returncode=0 if closed else 1,
                                       stdout=marker(closed='yes' if closed else 'no') + '\n',
                                       stderr='')
            if action == 'sweep':
                code, out = self.sweep
                return SimpleNamespace(returncode=code, stdout=out, stderr='')
            return SimpleNamespace(returncode=0, stdout='', stderr='')
        return SimpleNamespace(returncode=0, stdout='', stderr='')

    def actions(self):
        return [c[4] for c in self.calls if c[:4] == ['sudo', '-n', '--', HELPER]]


class OutcomeTests(unittest.TestCase):
    def test_the_last_line_of_the_helper_is_taken_out_of_the_output(self):
        stderr = 'warning\n' + marker('oom-kill', oom_limit='turn') + '\n'
        rest, outcome = turnunit.split_outcome(stderr)
        self.assertEqual(rest, 'warning\n')
        self.assertTrue(outcome.oom)
        self.assertTrue(outcome.closed)
        self.assertEqual(outcome.memory_text(),
                         'stopped: over the memory limit of the turn (TURN_MEMORY_MAX=50%)')

    def test_the_reason_of_an_oom_kill_names_the_limit_the_helper_established(self):
        """#1174: the limit of the turn, the one the turns of the host share, or none
        established, which the reason says; a helper before #1174 establishes none."""
        reasons = {
            'turn': 'stopped: over the memory limit of the turn (TURN_MEMORY_MAX=50%)',
            'turns': 'over the memory limit shared by the turns of the host (TURNS_MEMORY_MAX), '
                     'not over the one of the turn (TURN_MEMORY_MAX=50%)',
            'host': 'the memory of the whole host ran out (a global OOM of the kernel), not '
                    'the memory limit of the turn (TURN_MEMORY_MAX=50%) nor the one shared by '
                    'the turns of the host (TURNS_MEMORY_MAX)',
            'unknown': 'is not established',
            None: 'is not established',
            'bogus': 'is not established',
        }
        for limit, reason in reasons.items():
            with self.subTest(limit=limit):
                _, outcome = turnunit.split_outcome(marker('oom-kill', oom_limit=limit) + '\n')
                self.assertTrue(outcome.oom)
                self.assertEqual(outcome.limit, limit if limit in ('turn', 'turns', 'host')
                                 else 'unknown')
                self.assertIn(reason, outcome.memory_text())
                if limit != 'turn':
                    self.assertNotIn('over the memory limit of the turn',
                                     outcome.memory_text())
                # No detail of the host: the unit is not in the reason.
                self.assertNotIn('devloop-turn-', outcome.memory_text())

    def test_an_output_without_the_line_has_no_outcome(self):
        self.assertEqual(turnunit.split_outcome('plain\n'), ('plain\n', None))
        self.assertEqual(turnunit.split_outcome(''), ('', None))

    def test_only_the_names_of_the_list_pass_to_a_unit(self):
        env = {'LANG': 'C.UTF-8', 'LC_ALL': 'C', 'GIT_CONFIG_COUNT': '1',
               'GIT_CONFIG_KEY_0': 'safe.directory', 'GIT_CONFIG_VALUE_0': '/w',
               'PATH': '/x', 'HOME': '/h', 'GH_TOKEN': 'secret', 'AWS_SECRET': 's',
               'TMPDIR': '/t', 'TERM': 'a\nb'}
        self.assertEqual(dict(turnunit.unit_env(env)),
                         {'LANG': 'C.UTF-8', 'LC_ALL': 'C', 'GIT_CONFIG_COUNT': '1',
                          'GIT_CONFIG_KEY_0': 'safe.directory', 'GIT_CONFIG_VALUE_0': '/w'})

    def test_the_command_names_the_cli_of_the_agent_user_and_bash(self):
        units = TurnUnits(HELPER, HOME)
        argv = units.command('0123456789ab', '/s/worktrees/w', {'LANG': 'C', 'X': '1'},
                             ['claude', '-p'])
        self.assertEqual(argv, ['sudo', '-n', '--', HELPER, 'start', '0123456789ab',
                                '/s/worktrees/w', '--env', 'LANG=C', '--',
                                f'{HOME}/.local/bin/claude', '-p'])
        self.assertEqual(units.program(['bash', '-c', 'x']), [BASH, '-c', 'x'])
        self.assertRegex(units.new_id(), r'^[0-9a-f]{12}$')


class ListsTests(unittest.TestCase):
    """The helper keeps the lists of the code: the names of the environment and the entries of
    the configuration of the CLIs."""

    def helper_list(self, name):
        text = HELPER_TEMPLATE.read_text()
        found = re.search(rf'^{name}=\(([^)]*)\)', text, re.M)
        self.assertIsNotNone(found, name)
        return found.group(1).split()

    def test_the_names_of_the_environment_are_those_of_the_code(self):
        self.assertEqual(self.helper_list('ENV_NAMES'), list(turnunit.ENV_NAMES))

    def test_the_configuration_of_the_clis_is_that_of_the_code(self):
        self.assertEqual(self.helper_list('CLI_CONFIG'), list(workspace.CLI_CONFIG))


class ProofTests(unittest.TestCase):
    def test_a_closed_unit_is_the_proof(self):
        host = FakeHost(closed=True)
        TurnUnits(HELPER, HOME, run=host).prove_closed('0123456789ab', 'claude')
        self.assertEqual(host.actions(), ['status'])

    def test_a_unit_closed_after_a_stop_is_the_proof(self):
        answers = iter([False, True])
        host = FakeHost(closed=lambda: next(answers))
        TurnUnits(HELPER, HOME, run=host).prove_closed('0123456789ab', 'claude')
        self.assertEqual(host.actions(), ['status', 'stop', 'status'])

    def test_a_unit_never_closed_raises(self):
        host = FakeHost(closed=False)
        with self.assertRaisesRegex(TurnNotClosed, 'not proven stopped'):
            TurnUnits(HELPER, HOME, run=host).prove_closed('0123456789ab', 'claude')
        self.assertEqual(host.actions(), ['status', 'stop', 'status'])

    def test_a_helper_that_cannot_run_is_no_proof(self):
        def broken(argv, **kw):
            raise OSError('no sudo')
        with self.assertRaises(TurnNotClosed) as caught:
            TurnUnits(HELPER, HOME, run=broken).prove_closed('0123456789ab', 'claude')
        self.assertIs(caught.exception.worktree_refused, caught.exception)


class LeaderTests(unittest.TestCase):
    def test_the_leader_is_the_process_whose_parent_is_outside_the_cgroup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            group = root / 'cg' / turnunit.SLICE_CGROUP / 'devloop-turn-x-0123456789ab.service'
            group.mkdir(parents=True)
            (group / 'cgroup.procs').write_text('5000\n5001\n5002\n')
            for pid, parent in ((5000, 1), (5001, 5000), (5002, 5001)):
                d = root / 'proc' / str(pid)
                d.mkdir(parents=True)
                (d / 'stat').write_text(f'{pid} (x y) S {parent} 1 1 0 -1\n')
            units = TurnUnits(HELPER, HOME, cgroup_root=root / 'cg', proc=root / 'proc')
            self.assertEqual(units.leader('0123456789ab'), 5000)
            self.assertIsNone(units.leader('ffffffffffff'))
            seen = []
            units.watching('0123456789ab', seen.append)(123)
            units.watching('ffffffffffff', seen.append)(123)
            self.assertEqual(seen, [5000])


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='turn-units-')).resolve()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.tmp)]))
        self.shared = self.tmp / 'state/agent-shared'
        self.logs = self.tmp / 'state/logs'
        self.worktree = self.tmp / 'state/worktrees/pr-1'
        self.worktree.mkdir(parents=True)

    def runner(self, host, turn):
        user = AgentUser('devloop-agent', home=HOME, run=host, turn_helper=HELPER)
        seals = []

        def seal(path):
            seals.append(path)
            return None
        runner = agents.AgentRunner(self.logs, 10, run=turn, env={'HOME': HOME, 'LANG': 'C'},
                                    agent_user=user, shared_dir=self.shared, seal=seal)
        return runner, seals

    def claude(self, stderr='', returncode=0, seen=None):
        def turn(argv, **kw):
            if seen is not None:
                seen.append(argv)
            return SimpleNamespace(args=argv, returncode=returncode, stdout=json.dumps(
                {'is_error': False, 'structured_output': review()}), stderr=stderr)
        return turn

    def test_a_turn_runs_through_the_helper_and_is_proven_closed(self):
        host = FakeHost()
        seen = []
        runner, seals = self.runner(host, self.claude(stderr='note\n' + marker(), seen=seen))
        result = runner.run(CFG.agent('claude'), 'review', 'p', 'review', self.worktree, 'pr-1')
        self.assertEqual(result['verdict'], 'approve')
        argv = seen[0]
        self.assertEqual(argv[:5], ['sudo', '-n', '--', HELPER, 'start'])
        self.assertRegex(argv[5], r'^[0-9a-f]{12}$')
        self.assertEqual(argv[6], str(self.worktree))
        cut = argv.index('--', 7)
        self.assertEqual(argv[cut + 1], f'{HOME}/.local/bin/claude')
        passed = [argv[i + 1] for i in range(7, cut) if argv[i] == '--env']
        self.assertIn('LANG=C', passed)
        self.assertIn('CLAUDE_CODE_DISABLE_AUTO_MEMORY=1', passed)
        self.assertIn('GIT_CONFIG_KEY_0=safe.directory', passed)
        self.assertFalse([p for p in passed if p.startswith('HOME=')])
        self.assertEqual(host.actions(), ['status'])
        # The line of the helper is not in the log of the turn.
        log = next(p for p in self.logs.glob('*.log')).read_text()
        self.assertIn('note', log)
        self.assertNotIn(MARKER, log)
        self.assertEqual(len(seals), 2)  # before the start and after the turn

    def test_a_turn_stopped_for_memory_is_a_tool_failure_with_its_reason(self):
        runner, _ = self.runner(FakeHost(), self.claude(stderr=marker('oom-kill'),
                                                        returncode=1))
        with self.assertRaises(agents.TurnMemoryExceeded) as caught:
            runner.run(CFG.agent('claude'), 'write', 'p', 'implement', self.worktree, 'i-1')
        error = caught.exception
        self.assertIsInstance(error, agents.AgentError)
        self.assertNotIsInstance(error, agents.ModelUnavailable)  # no fallback model (D4)
        self.assertTrue(error.timed_out)  # its work kept as for a timeout (#374)
        self.assertIn('is not established', str(error))  # a helper before #1174
        self.assertIn('stopped by the OOM killer', error.log.read_text())

    def test_a_turn_stopped_by_the_shared_limit_does_not_blame_the_limit_of_the_turn(self):
        """#1174: the kernel stopped the turn for the limit the turns of the host share
        (``oom_limit=turns``): the reason names that limit, not ``TURN_MEMORY_MAX`` as the
        cause; with the limit of the turn, the reason of before; the work is kept the same."""
        cases = {'turns': 'over the memory limit shared by the turns of the host',
                 'turn': 'stopped: over the memory limit of the turn (TURN_MEMORY_MAX=50%)',
                 'host': 'the memory of the whole host ran out',  # #1233
                 'unknown': 'is not established'}
        for limit, reason in cases.items():
            with self.subTest(limit=limit):
                runner, _ = self.runner(FakeHost(), self.claude(
                    stderr=marker('oom-kill', oom_limit=limit), returncode=1))
                with self.assertRaises(agents.TurnMemoryExceeded) as caught:
                    runner.run(CFG.agent('claude'), 'write', 'p', 'implement', self.worktree,
                               'i-1')
                error = caught.exception
                self.assertIn(reason, str(error))
                if limit != 'turn':
                    self.assertNotIn('over the memory limit of the turn', str(error))
                self.assertTrue(error.timed_out)  # its work kept as for a timeout (#374)
                self.assertNotIn('devloop-turn-', str(error))  # no detail of the host

    def test_a_turn_not_proven_closed_keeps_its_worktree_as_it_is(self):
        runner, seals = self.runner(FakeHost(closed=False), self.claude(stderr=marker()))
        with self.assertRaises(TurnNotClosed):
            runner.run(CFG.agent('claude'), 'review', 'p', 'review', self.worktree, 'pr-1')
        self.assertEqual(len(seals), 1)  # only before the start: no check after the turn

    def test_a_timeout_stops_the_unit_through_the_helper(self):
        host = FakeHost()
        user = AgentUser('devloop-agent', home=HOME, run=host, turn_helper=HELPER)
        kills = []

        def turn(argv, **kw):
            kw['kill'](4242)
            kills.append(kw['kill'])
            raise subprocess.TimeoutExpired(argv, 10, output='', stderr='')
        with mock.patch.object(agents, 'run_in_group', turn):
            runner = agents.AgentRunner(self.logs, 10, env={'HOME': HOME}, agent_user=user,
                                        shared_dir=self.shared)
            with self.assertRaisesRegex(agents.AgentError, 'timed out'):
                runner.run(CFG.agent('claude'), 'review', 'p', 'review', self.worktree, 'pr-1')
        self.assertEqual(host.actions(), ['stop', 'status'])


class TestCommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='turn-units-tests-')).resolve()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.tmp)]))
        self.worktree = self.tmp / 'state/worktrees/pr-7'
        self.worktree.mkdir(parents=True)

    def workspace(self, host, stderr='', returncode=0, seen=None):
        def run(argv, **kw):
            if seen is not None:
                seen.append((argv, kw))
            return SimpleNamespace(args=argv, returncode=returncode, stdout='out',
                                   stderr=stderr)
        user = AgentUser('devloop-agent', home=HOME, run=host, turn_helper=HELPER)
        return Workspace(self.tmp, 'state', 'main', run=run, test_env={'LANG': 'C'},
                         private_tmp=True, agent_user=user)

    def test_the_test_command_runs_in_a_unit_without_a_temporary_directory_of_its_own(self):
        host, seen = FakeHost(), []
        ws = self.workspace(host, stderr=marker(), seen=seen)
        self.assertEqual(ws.run_tests(self.worktree, 'make test', 5), (True, 'out'))
        argv, kw = seen[0]
        self.assertEqual(argv[:5], ['sudo', '-n', '--', HELPER, 'start'])
        self.assertEqual(argv[-3:], [BASH, '-c', 'make test'])
        self.assertNotIn('TMPDIR', kw['env'])
        self.assertFalse((self.tmp / 'state/agent-shared/tmp').exists())
        self.assertEqual(host.actions(), ['status'])

    def test_a_test_command_stopped_for_memory_fails_with_the_reason(self):
        ws = self.workspace(FakeHost(), stderr=marker('oom-kill'), returncode=0)
        passed, tail = ws.run_tests(self.worktree, 'make test', 5)
        self.assertFalse(passed)
        self.assertIn('stopped by the OOM killer', tail)
        ws = self.workspace(FakeHost(), stderr=marker('oom-kill', oom_limit='turn'),
                            returncode=0)
        passed, tail = ws.run_tests(self.worktree, 'make test', 5)
        self.assertFalse(passed)
        self.assertIn('stopped: over the memory limit of the turn', tail)

    def test_only_an_oom_kill_of_the_unit_alerts_oom(self):
        """#847: an OOM kill elsewhere on the host, while the command runs in its unit, stays a
        count of the host in the measures and alerts nothing; one that stopped the unit of the
        command alerts ``oom``, with the limit the helper established (#1174): the one of the
        turn, the one the turns of the host share (two victims in two units, the count of the
        host 2), or none."""
        from devloop import testcost
        cases = (('success', None, False, None),  # a kill extraneous to the command
                 ('oom-kill', 'turn', True, 'turn'),
                 ('oom-kill', 'turns', True, 'turns'),
                 ('oom-kill', 'host', True, 'host'),  # a global OOM of the host (#1233)
                 ('oom-kill', 'unknown', True, None),
                 ('oom-kill', None, True, None))  # a helper before #1174
        for result, limit, unit_oom, alerted in cases:
            with self.subTest(result=result, limit=limit), mock.patch.object(
                    testcost, 'oom_kills', side_effect=[3, 5]):
                ws = self.workspace(FakeHost(), stderr=marker(result, oom_limit=limit),
                                    returncode=0)
                passed, tail = ws.run_tests(self.worktree, 'make test', 5)
                self.assertEqual(passed, not unit_oom)
                measures = ws.measures(self.worktree)
                self.assertEqual(measures['oom_kills'], 2)  # the host's, as context
                self.assertIs(measures['unit_oom'], unit_oom)
                self.assertEqual(measures['unit_oom_limit'],
                                 (limit if limit in ('turn', 'turns', 'host') else 'unknown')
                                 if unit_oom else None)
                found = testcost.exceeded(measures, [], testcost.Thresholds(), 100)
                expected = {'count': 2, 'source': 'unit'} if unit_oom else None
                if alerted == 'host':
                    expected['host'] = True
                elif alerted:
                    expected['limit'] = alerted
                self.assertEqual(found.get('oom'), expected)
                if limit == 'turns':
                    self.assertIn('shared by the turns of the host', tail)
                    self.assertNotIn('over the memory limit of the turn', tail)
                if limit == 'host':
                    self.assertIn('the memory of the whole host ran out', tail)
                    self.assertNotIn('over the memory limit of the turn', tail)

    def test_a_test_command_not_proven_closed_raises(self):
        ws = self.workspace(FakeHost(closed=False), stderr=marker())
        with self.assertRaises(TurnNotClosed):
            ws.run_tests(self.worktree, 'make test', 5)


class ConfigTests(unittest.TestCase):
    def test_the_helper_is_an_absolute_path_with_the_agent_user(self):
        policy = config.parse_agent_user({'name': 'devloop-agent', 'turn_helper': HELPER})
        self.assertEqual(policy.turn_helper, HELPER)
        self.assertEqual(config.parse_agent_user({}).turn_helper, '')
        for bad in ({'name': 'devloop-agent', 'turn_helper': 'relative/path'},
                    {'name': 'devloop-agent', 'turn_helper': '/a b'},
                    {'name': 'devloop-agent', 'turn_helper': 3},
                    {'turn_helper': HELPER}):
            with self.subTest(table=bad), self.assertRaises(config.ConfigError):
                config.parse_agent_user(bad)

    def test_the_agent_user_gets_the_units_of_the_helper(self):
        cfg = dataclasses.replace(CFG, agent_user=config.AgentUserPolicy(
            name='devloop-agent', turn_helper=HELPER))
        user = cli.agent_user_of(cfg, factory=lambda name, **kw: AgentUser(name, home=HOME,
                                                                            **kw))
        self.assertEqual(user.units.helper, HELPER)
        cfg = dataclasses.replace(CFG, agent_user=config.AgentUserPolicy(name='devloop-agent'))
        user = cli.agent_user_of(cfg, factory=lambda name, **kw: AgentUser(name, home=HOME,
                                                                            **kw))
        self.assertIsNone(user.units)


class EscalationTests(unittest.TestCase):
    """The dispatcher with a turn stopped for memory (D4) or not proven closed (ADR 0011, 1.3):
    no other model runs, and the class of the escalation."""

    def tick(self, error):
        from devloop import markdown
        from devloop.dispatcher import Dispatcher
        from devloop.planning import Action, Snapshot
        from helpers.devloop_fakes import FakeGH
        from test_devloop import CFG as BASE, FakeWS, pr
        models = []

        class Runner(agents.AgentRunner):
            def run(self, agent, mode, prompt, schema_name, workdir, label):
                models.append(agent.model)
                raise error
        gh, logs = FakeGH(), []
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(BASE, gh, FakeWS(), Runner(tmp, 10), log=logs.append)
            p = pr()
            p.meta['reviewer'] = 'agy'  # agy has fallback models
            gh.labels[100] = set(p.labels)
            d.snapshot = lambda: Snapshot([p], [], [])
            self.assertEqual(d.tick(), [Action('review', 100)])
        self.assertEqual(len(models), 1)  # no fallback model
        body = gh.comments[-1][1]
        return markdown.read_marker(body, 'notice')['class'], body

    def test_a_turn_stopped_for_memory_is_a_tool_failure_without_a_fallback_model(self):
        cls, body = self.tick(agents.TurnMemoryExceeded(
            'agy stopped: over the memory limit of the turn (TURN_MEMORY_MAX=50%)'))
        self.assertEqual(cls, 'tool_failure')
        self.assertIn('over the memory limit of the turn (TURN_MEMORY_MAX=50%)', body)

    def test_a_turn_not_proven_closed_is_a_critical_failure(self):
        from devloop import supervision
        cls, body = self.tick(TurnNotClosed('agy: the unit devloop-turn-x-0123456789ab.service '
                                            'of the turn is not proven stopped'))
        self.assertEqual(cls, 'failure')
        self.assertTrue(supervision.critical(cls))
        self.assertIn('devloop-turn-x-0123456789ab.service', body)

    def test_a_reviewer_not_proven_closed_comes_before_the_failures_of_the_others(self):
        from devloop.context import _review_failure
        unclosed = TurnNotClosed('claude: not proven stopped')
        failures = [('codex', agents.AgentError('codex exited with 1')), ('claude', unclosed)]
        self.assertIs(_review_failure(failures), unclosed)


class KeptWorktreeTests(unittest.TestCase):
    """A turn or a test command whose unit is not proven closed (ADR 0011, 1.3) leaves its
    worktree as it is all the way up: no instruction file set back, no copy removed."""

    def owner(self):
        from devloop.dispatch_base import UNITTEST_MODULES
        ws, logs = mock.Mock(), []
        ws.merge_base_copy.return_value = ('pr-1-base', '/w/pr-1-base', 'b' * 40)
        ws.review_copy.return_value = ('pr-1-review', '/w/pr-1-review')
        ws.failed_cases.return_value = ['test_x.Case.test_one']
        ws.base_instructions.return_value = ('h', {}, {})
        ws.head_instructions.return_value = []
        cfg = SimpleNamespace(labels=SimpleNamespace(review='agent:review'),
                              local_tests='selection', test_cmd='make test',
                              tests=SimpleNamespace(selection=UNITTEST_MODULES))
        return SimpleNamespace(ws=ws, cfg=cfg, log=logs.append, _prepare=mock.Mock()), logs

    def test_the_instruction_files_are_not_set_back(self):
        from devloop.dispatch_base import BaseInstructions
        from devloop.dispatcher import Dispatcher
        for error, set_back in ((TurnNotClosed('claude: not proven stopped'), False),
                                (agents.AgentError('claude exited with 1'), True)):
            with self.subTest(type(error).__name__):
                owner, _ = self.owner()
                with self.assertRaises(type(error)):
                    with Dispatcher._base_instructions(owner, '/w/pr-1', BaseInstructions()):
                        raise error
                self.assertEqual(owner.ws.head_instructions.called, set_back)

    def test_the_copy_of_the_full_suite_is_kept(self):
        from devloop.dispatch_actions import ActionsMixin
        pr = SimpleNamespace(number=1, head_sha='a' * 40)
        owner, logs = self.owner()
        owner._run_tests = mock.Mock(side_effect=TurnNotClosed('the command: not proven'))
        with self.assertRaises(TurnNotClosed):
            ActionsMixin._full_suite_without_ci(owner, pr, '/w/pr-1', 'pr-1')
        owner.ws.remove.assert_not_called()
        self.assertTrue(any('pr-1-review is kept' in line for line in logs))
        # Any other end removes it, as before.
        owner, _ = self.owner()
        owner._run_tests = mock.Mock(side_effect=workspace.WorkspaceError('no git'))
        with self.assertRaises(workspace.WorkspaceError):
            ActionsMixin._full_suite_without_ci(owner, pr, '/w/pr-1', 'pr-1')
        owner.ws.remove.assert_called_once_with('pr-1-review')

    def test_the_copy_of_the_base_commit_is_kept(self):
        from devloop.dispatch_base import BaseMixin
        owner, logs = self.owner()
        owner._run_each = mock.Mock(side_effect=TurnNotClosed('the command: not proven'))
        with self.assertRaises(TurnNotClosed):
            BaseMixin._base_broken(owner, '/w/pr-1')
        owner.ws.remove.assert_not_called()
        self.assertTrue(any('pr-1-base of the base commit is kept' in line for line in logs))
        owner, _ = self.owner()
        owner._run_each = mock.Mock(side_effect=workspace.WorkspaceError('no git'))
        self.assertIsNone(BaseMixin._base_broken(owner, '/w/pr-1'))
        owner.ws.remove.assert_called_once_with('pr-1-base')

    def test_the_copy_of_a_reviewer_is_kept(self):
        from devloop.context import _worktree_left
        self.assertTrue(_worktree_left(TurnNotClosed('claude: not proven stopped')))
        wrapped = agents.ModelsUnavailable('claude', [], None)
        wrapped.__cause__ = TurnNotClosed('claude: not proven stopped')
        self.assertTrue(_worktree_left(wrapped))


class SweepTests(unittest.TestCase):
    def test_the_units_left_are_swept_and_logged(self):
        host = FakeHost(sweep=(0, marker() + ' swept=yes\n'))
        user = AgentUser('devloop-agent', home=HOME, run=host, turn_helper=HELPER)
        lines = []
        cli.sweep_turn_units(user, log=lines.append)
        self.assertEqual(host.actions(), ['sweep'])
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith('turn units: '))

    def test_a_unit_that_cannot_be_stopped_stops_devloop(self):
        host = FakeHost(sweep=(1, marker(closed='no') + ' swept=yes\n'))
        user = AgentUser('devloop-agent', home=HOME, run=host, turn_helper=HELPER)
        with self.assertRaises(SystemExit) as caught:
            cli.sweep_turn_units(user, log=lambda line: None)
        self.assertIn('sweep failed', str(caught.exception.code))

    def test_without_units_nothing_runs(self):
        host = FakeHost()
        cli.sweep_turn_units(AgentUser('devloop-agent', home=HOME, run=host))
        cli.sweep_turn_units(None)
        self.assertEqual(host.calls, [])

    def test_a_helper_that_cannot_run_raises(self):
        def broken(argv, **kw):
            raise OSError('no sudo')
        with self.assertRaises(TurnUnitError):
            TurnUnits(HELPER, HOME, run=broken).sweep()


class HelperScriptTests(unittest.TestCase):
    """ops/host/turn-unit.sh, composed with the values of a test host: ``plan`` prints the
    command it would run and refuses what its arguments may not ask."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='turn-unit-sh-')).resolve()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.tmp)]))
        self.state = self.tmp / 'state'
        self.worktree = self.state / 'worktrees' / 'pr-1'
        self.worktree.mkdir(parents=True)
        (self.state / 'agent-shared').mkdir()
        (self.state / 'logs').mkdir()
        (self.state / 'config.local.toml').write_text('')
        values = {'AGENT_USER': getpass.getuser(), 'AGENT_HOME': HOME,
                  'AGENT_PATH': f'{HOME}/.local/bin:/usr/bin:/bin', 'STATE_PATH': str(self.state),
                  'DEVLOOP_KEY_DIR': str(self.tmp / 'keys'), 'SERVICE_NAME': 'devloop@widget',
                  'OPS_INSTANCE': 'widget', 'TURN_MEMORY_HIGH': '40%', 'TURN_MEMORY_MAX': '50%',
                  'TURN_SWAP_MAX': '0'}
        text = HELPER_TEMPLATE.read_text()
        for name, value in values.items():
            text = text.replace(f'@{name}@', value)
        self.assertNotRegex(text, r'@[A-Z_]+@')
        self.helper = self.tmp / 'turn-unit'
        self.helper.write_text(text)

    def plan(self, *args):
        return subprocess.run([BASH, str(self.helper), 'plan', *args], capture_output=True,
                              text=True, timeout=60)

    def test_the_unit_has_the_properties_of_the_adr(self):
        done = self.plan('0123456789ab', str(self.worktree), '--env', 'LANG=C', '--',
                         BASH, '-c', 'make test')
        self.assertEqual(done.returncode, 0, done.stderr)
        argv = done.stdout.split('\0')[:-1]
        self.assertEqual(argv[0], 'systemd-run')
        self.assertEqual(argv[-4:], ['--', BASH, '-c', 'make test'])
        for expected in ('--wait', '--pipe', '--expand-environment=no',
                         '--unit=devloop-turn-widget-0123456789ab.service',
                         '--slice=devloop-turns.slice', f'--uid={getpass.getuser()}',
                         f'--working-directory={self.worktree}', '--setenv=LANG=C',
                         f'--setenv=HOME={HOME}'):
            self.assertIn(expected, argv)
        self.assertNotIn('--collect', argv)
        props = [argv[i + 1] for i, a in enumerate(argv) if a == '-p']
        # /proc/sys stays readable for bwrap, the sandbox of codex (#810); the processes of the
        # other turns stay out through PrivatePIDs=yes.
        self.assertNotIn('ProcSubset=pid', props)
        for expected in ('NoNewPrivileges=yes',
                         'PrivatePIDs=yes', 'ProtectProc=invisible', 'ProcSubset=all',
                         'PrivateIPC=yes', 'TemporaryFileSystem=/dev/shm:mode=1777',
                         'KillMode=control-group', 'SendSIGKILL=yes', 'MemoryHigh=40%',
                         'MemoryMax=50%', 'MemorySwapMax=0', 'OOMPolicy=stop',
                         f'InaccessiblePaths="-{self.state}/logs"',
                         f'InaccessiblePaths="-{self.state}/config.local.toml"',
                         f'InaccessiblePaths="-{self.tmp}/keys"',
                         f'InaccessiblePaths="-{self.state}/worktrees/.claude"',
                         f'InaccessiblePaths="-{self.state}/.codex"',
                         'InaccessiblePaths="-/.mcp.json"'):
            self.assertIn(expected, props)
        tmp = self.state / 'turn-tmp' / 'devloop-turn-widget-0123456789ab.service'
        self.assertIn(f'BindPaths={tmp}/tmp:/tmp {tmp}/var-tmp:/var/tmp', props)
        for kept in ('worktrees', 'agent-shared', 'turn-tmp'):
            self.assertNotIn(f'InaccessiblePaths="-{self.state}/{kept}"', props)
        # plan starts nothing and creates nothing.
        self.assertFalse((self.state / 'turn-tmp').exists())

    def test_the_tmp_of_the_turn_is_reachable_at_its_real_path_too(self):
        # #818: bwrap, the sandbox of codex, rebuilds the socket of the codex daemon
        # (/tmp/codex-daemon-<uid>) from the real path of the /tmp of the unit, under turn-tmp,
        # root's and 0700 on the host. In the unit an empty tmpfs, root's, covers turn-tmp, and
        # the /tmp and /var/tmp of the turn are bound again at their real paths: the agent user
        # traverses them, and the directories of the other turns are not there.
        done = self.plan('0123456789ab', str(self.worktree), '--', BASH, '-c', 'true')
        self.assertEqual(done.returncode, 0, done.stderr)
        argv = done.stdout.split('\0')[:-1]
        props = [argv[i + 1] for i, a in enumerate(argv) if a == '-p']
        root = self.state / 'turn-tmp'
        tmp = root / 'devloop-turn-widget-0123456789ab.service'
        self.assertIn(f'TemporaryFileSystem={root}:mode=0755', props)
        self.assertIn(f'BindPaths={tmp}/tmp:{tmp}/tmp {tmp}/var-tmp:{tmp}/var-tmp', props)
        # On disk, not in memory (ADR 0011, D8): the tmpfs holds only the mount points.
        self.assertEqual([p for p in props if p.startswith('TemporaryFileSystem=')],
                         ['TemporaryFileSystem=/dev/shm:mode=1777',
                          f'TemporaryFileSystem={root}:mode=0755'])
        self.assertFalse([p for p in props if p.startswith('PrivateTmp=')])

    def test_a_stop_of_the_service_does_not_reach_the_turn(self):
        # #895: `devloop role disable|enable|switch`, the maintenance and the pause stop the
        # service with systemctl stop, and the dispatcher waits for the actions in progress. A
        # turn tied to the service (PartOf=, the form of #742) got the stop at once: its CLI
        # ended with 143 and the turn was lost. A fake of systemd's stop: the processes that
        # `systemctl stop <service>` signals at once, from the KillMode= of the service and the
        # dependencies of the unit of the turn.
        done = self.plan('0123456789ab', str(self.worktree), '--', BASH, '-c', 'true')
        self.assertEqual(done.returncode, 0, done.stderr)
        argv = done.stdout.split('\0')[:-1]
        props = [argv[i + 1] for i, a in enumerate(argv) if a == '-p']
        service = 'devloop@widget.service'
        # The dependencies through which systemd passes a stop or a restart of a unit to
        # another one (systemd.unit(5)), and the orderings that would hold the start of a turn
        # behind a stop of the service still in progress.
        bound = ('PartOf', 'BindsTo', 'Requires', 'Requisite', 'StopPropagatedFrom',
                 'PropagatesStopTo', 'Before', 'After', 'Conflicts')

        def reached(kill_mode, unit_props):
            signalled = {'dispatcher'}  # the main process: SIGTERM, it stops planning
            if kill_mode != 'mixed':
                signalled.add('helper')  # sudo and the helper, in the cgroup of the service
            for prop in unit_props:
                key, _, value = prop.partition('=')
                if key in bound and service in value.split():
                    signalled.add('turn')
            return signalled

        def kill_mode(*names):
            values = [line.split('=', 1)[1] for name in names
                      for line in (OPS / 'host' / name).read_text().splitlines()
                      if line.startswith('KillMode=')]
            return values[-1]

        for unit in (('devloop.service',), ('devloop@.service', 'devloop-project.conf')):
            with self.subTest(unit[0]):
                self.assertEqual(reached(kill_mode(*unit), props), {'dispatcher'})
        # The form of #742 failed the turn.
        self.assertIn('turn', reached('mixed', props + [f'PartOf={service}']))
        self.assertFalse([p for p in props if p.partition('=')[0] in bound])
        # The turn is a unit of its own, in the slice of the turns: not in the cgroup of the
        # service, which KillMode=mixed spares until the dispatcher has ended.
        self.assertIn('--unit=devloop-turn-widget-0123456789ab.service', argv)
        self.assertIn('--slice=devloop-turns.slice', argv)

    def test_the_arguments_it_refuses(self):
        outside = self.tmp / 'elsewhere'
        outside.mkdir()
        cases = {
            'id': ('012345', str(self.worktree), '--', BASH, '-c', 'x'),
            'outside': ('0123456789ab', str(outside), '--', BASH, '-c', 'x'),
            'worktrees itself': ('0123456789ab', str(self.state / 'worktrees'), '--', BASH),
            'command': ('0123456789ab', str(self.worktree), '--', '/usr/bin/python3', '-c', 'x'),
            'cli of another home': ('0123456789ab', str(self.worktree), '--',
                                    '/home/other/.local/bin/claude'),
            'variable': ('0123456789ab', str(self.worktree), '--env', 'GH_TOKEN=x', '--', BASH),
            'path': ('0123456789ab', str(self.worktree), '--env', 'PATH=/tmp', '--', BASH),
            'control': ('0123456789ab', str(self.worktree), '--env', 'LANG=a\nb', '--', BASH),
            'option': ('0123456789ab', str(self.worktree), '-p', 'User=root', '--', BASH),
            'no command': ('0123456789ab', str(self.worktree)),
        }
        for name, args in cases.items():
            with self.subTest(name):
                done = self.plan(*args)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn('turn-unit:', done.stderr)
        done = subprocess.run([BASH, str(self.helper), 'reboot'], capture_output=True,
                              text=True, timeout=60)
        self.assertEqual(done.returncode, 2)

    def test_sweep_fails_when_the_units_cannot_be_listed(self):
        # systemctl as a function of the shell: it comes before the PATH of the helper.
        def sweep(code):
            script = (f'systemctl() {{ [ "$1" = list-units ] && return {code}; return 0; }}; '
                      'source "$0" sweep')
            return subprocess.run([BASH, '-c', script, str(self.helper)], capture_output=True,
                                  text=True, timeout=60)
        done = sweep(1)
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, '')
        self.assertIn('list-units non elenca le unità del progetto (uscita 1)', done.stderr)
        # A listing that succeeds, empty, goes on to the /tmp of the turns.
        done = sweep(0)
        self.assertNotIn('list-units', done.stderr)

    def start(self, turn_id, result, kernel_log):
        """``start`` of the helper with fakes of systemd as functions of the shell, which come
        before its PATH: the unit ends with ``result``; ``journalctl -k`` gives
        ``kernel_log``. Not root: the check of the owner of turn-tmp is faked too."""
        log = self.tmp / f'kernel-{turn_id}.log'
        log.write_text(''.join(f'{line}\n' for line in kernel_log))
        calls = self.tmp / f'journalctl-{turn_id}.args'
        calls.unlink(missing_ok=True)
        script = (
            'systemd-run() { return 0; }; '
            'systemctl() { case "$1 $2 $3" in "show -P ActiveState") echo inactive ;; '
            '"show -P Result") echo "$FAKE_RESULT" ;; esac; return 0; }; '
            'journalctl() { echo "$*" >> "$FAKE_CALLS"; cat "$FAKE_LOG"; }; '
            'stat() { echo "0 700"; }; chown() { return 0; }; sleep() { return 0; }; '
            'source "$0" start "$1" "$2" -- /usr/bin/bash -c true')
        env = dict(os.environ, FAKE_RESULT=result, FAKE_LOG=str(log), FAKE_CALLS=str(calls))
        done = subprocess.run([BASH, '-c', script, str(self.helper), turn_id,
                               str(self.worktree)], capture_output=True, text=True,
                              timeout=60, env=env)
        self.assertEqual(done.returncode, 0, done.stderr)
        _, outcome = turnunit.split_outcome(done.stderr)
        self.assertIsNotNone(outcome, done.stderr)
        return outcome, done, (calls.read_text() if calls.exists() else '')

    def test_the_limit_of_an_oom_kill_comes_from_the_log_of_the_kernel(self):
        """#1174: the helper names the limit that made the OOM killer act on the unit, from the
        ``oom_memcg`` of the kernel's line whose ``task_memcg`` is the unit; only the word goes
        to devloop, the line stays in the journal of the host. #1233: with ``global_oom`` and
        ``CONSTRAINT_NONE`` in that line, the memory of the whole host ran out (``host``); a
        global OOM of other processes only, or of a part of the memory, is not established.
        The state of the cgroups is that of the fake systemd: the unit ended with
        ``Result=oom-kill`` and its cgroup is empty (``closed=yes``)."""
        a, b = '0123456789ab', 'ba9876543210'
        unit_a = f'{SLICE}/devloop-turn-widget-{a}.service'
        unit_b = f'{SLICE}/devloop-turn-widget-{b}.service'
        other = f'{SLICE}/devloop-turn-other-{a}.service'  # another project, the same id
        cases = {
            # The limit of the turn: its own cgroup.
            'turn': ('oom-kill', [kernel_oom(unit_a, unit_a)], a, 'turn'),
            # Two victims in two units, children of the shared limit, in the same second.
            'shared, first victim': ('oom-kill', [kernel_oom(unit_a, SLICE, pid=1),
                                                  kernel_oom(unit_b, SLICE, pid=2)], a, 'turns'),
            'shared, second victim': ('oom-kill', [kernel_oom(unit_a, SLICE, pid=1),
                                                   kernel_oom(unit_b, SLICE, pid=2)], b,
                                      'turns'),
            # A kill extraneous to the unit: another unit, another slice, the whole host.
            'another unit': ('oom-kill', [kernel_oom(other, other),
                                          kernel_oom(unit_b, unit_b)], a, 'unknown'),
            # A kill of the shared limit, but of another turn only: the result of the unit is
            # oom-kill, yet no line of the kernel attributes the limit to it.
            'shared, another turn only': ('oom-kill', [kernel_oom(unit_b, SLICE),
                                                       kernel_oom(other, SLICE)], a, 'unknown'),
            # A line of another unit comes first: the limit is that of the line of the unit.
            'turn, after another victim': ('oom-kill', [kernel_oom(unit_b, SLICE, pid=1),
                                                        kernel_oom(unit_a, unit_a, pid=2)], a,
                                           'turn'),
            'another limit': ('oom-kill', [kernel_oom(unit_a, '/devloop.slice')], a, 'unknown'),
            'no line': ('oom-kill', [], a, 'unknown'),
            # A global OOM of the host (#1233): the kernel's line of the unit has no limit of a
            # cgroup, only global_oom, over the memory of the whole host.
            'the whole host': ('oom-kill', [kernel_oom(unit_a)], a, 'host'),
            'the whole host, after another victim': (
                'oom-kill', [kernel_oom('/user.slice/user-1000.slice', pid=1),
                             kernel_oom(unit_a, pid=2)], a, 'host'),
            # Not established: a global OOM of other processes only, in the same seconds as the
            # oom-kill of the unit (the coincidence of the times proves nothing), ...
            'the whole host, other processes only': (
                'oom-kill', [kernel_oom('/user.slice/user-1000.slice', pid=1),
                             kernel_oom('/system.slice/other.service', pid=2),
                             kernel_oom(unit_b, pid=3)], a, 'unknown'),
            # ... a global OOM of a part of the memory only, a cpuset or a policy, ...
            'a cpuset': ('oom-kill', [kernel_oom(unit_a, constraint='CONSTRAINT_CPUSET')], a,
                         'unknown'),
            'a memory policy': ('oom-kill', [kernel_oom(unit_a,
                                                        constraint='CONSTRAINT_MEMORY_POLICY')],
                                a, 'unknown'),
            # ... a line of the unit without the context of the OOM (cut, or of another form).
            'no context': ('oom-kill', [kernel_oom(unit_a).replace(',global_oom', '')], a,
                           'unknown'),
        }
        for name, (result, kernel_log, turn_id, limit) in cases.items():
            with self.subTest(name):
                outcome, done, calls = self.start(turn_id, result, kernel_log)
                self.assertTrue(outcome.oom)
                self.assertTrue(outcome.closed)
                self.assertEqual(outcome.oom_limit, limit)
                self.assertNotIn('task_memcg', done.stderr)  # the line stays on the host
                self.assertIn('-k', calls.split())
                self.assertRegex(calls, r'--since=@[0-9]+')
        # Without an OOM kill of the unit no field, and no read of the log, even with a kill of
        # another process of the host during the turn.
        outcome, done, calls = self.start(a, 'success', [kernel_oom('/user.slice', '/')])
        self.assertFalse(outcome.oom)
        self.assertEqual(outcome.oom_limit, '')
        self.assertNotIn('oom_limit', done.stderr)
        self.assertEqual(calls, '')

    def test_a_link_to_a_worktree_is_resolved_before_the_check(self):
        link = self.state / 'worktrees' / 'link'
        link.symlink_to(self.tmp)
        done = self.plan('0123456789ab', str(link), '--', BASH)
        self.assertEqual(done.returncode, 2)


class ProcProbeTests(unittest.TestCase):
    """The verdict of the adversarial probe of /proc in check-host.sh (ADR 0011, step 3.7): only
    a probe that ran to its end proves the isolation."""

    LINE = ('unit=devloop-turn-widget-0123456789ab.service result=success closed=yes '
            'memory_max=50%')

    def verdict(self, status, line, out, n=2):
        text = (OPS / 'host' / 'check-host.sh').read_text(encoding='utf-8')
        function = re.search(r'^proc_probe_verdict\(\) \{\n.*?^\}\n', text, re.M | re.S)
        self.assertIsNotNone(function)
        script = ('ok() { echo "OK: $*"; }; fail() { echo "FAIL: $*"; }; NO_LINE=none\n'
                  + function.group(0)
                  + 'TURN_STATUS=$1 TURN_LINE=$2 TURN_OUT=$3; proc_probe_verdict "$4"\n')
        done = subprocess.run([BASH, '-c', script, 'probe', str(status), line, out, str(n)],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_a_probe_to_its_end_without_access_proves_the_isolation(self):
        out = self.verdict(0, self.LINE, f'probe-done:2\n\n{MARKER} {self.LINE}')
        self.assertTrue(out.startswith('OK: '), out)

    def test_an_access_is_a_failure(self):
        out = self.verdict(0, self.LINE, f'seen:42\nprobe-done:2\n\n{MARKER} {self.LINE}')
        self.assertIn('FAIL: ', out)
        self.assertIn('seen:42', out)

    def test_the_tmp_of_the_other_unit_at_its_real_path_is_a_failure(self):
        # #818: the real path of the /tmp of the turn is mounted in the unit too; the /tmp of
        # another unit at its real path must stay out of reach.
        for access in ('read-path', 'write-path'):
            with self.subTest(access):
                out = self.verdict(0, self.LINE, f'{access}:/s/turn-tmp/u/tmp\nprobe-done:2\n\n'
                                   f'{MARKER} {self.LINE}')
                self.assertIn('FAIL: ', out)
                self.assertIn(f'{access}:/s/turn-tmp/u/tmp', out)
                self.assertNotIn('OK: ', out)

    def test_the_probe_tries_the_real_path_of_the_other_tmp(self):
        text = (OPS / 'host' / 'check-host.sh').read_text(encoding='utf-8')
        self.assertIn('echo "read-path:$tmp_b"', text)
        self.assertIn('echo "write-path:$tmp_b"', text)
        self.assertIn('probe "$(realpath -m -- "$TURN_TMP")/$unit_b/tmp" $pids', text)

    def test_a_probe_that_did_not_run_to_its_end_proves_nothing(self):
        cases = {
            'not started': (1, '', 'Failed to start transient service unit'),
            'exit': (1, self.LINE, f'probe-done:2\n\n{MARKER} {self.LINE}'),
            'not closed': (0, self.LINE.replace('closed=yes', 'closed=no'),
                           f'probe-done:2\n\n{MARKER} {self.LINE}'),
            'interrupted': (0, self.LINE, f'\n{MARKER} {self.LINE}'),
            'fewer pids': (0, self.LINE, f'probe-done:1\n\n{MARKER} {self.LINE}'),
        }
        for name, (status, line, text) in cases.items():
            with self.subTest(name):
                out = self.verdict(status, line, text)
                self.assertIn("FAIL: la prova del /proc fra due unità non è arrivata", out)
                self.assertNotIn('OK: ', out)


FAKE_CODEX = r'''#!/usr/bin/bash
# A codex of the test: FAKE_MODE confine (codex 0.169, `codex sandbox`, a sandbox that refuses
# the writes outside the working directory), open (the same form, no confinement), old (only
# `codex sandbox linux`, confining), broken (`codex sandbox`, bwrap does not start) or readonly
# (`codex sandbox`, ignoring the override of the configuration). As in codex 0.169, the current
# form refuses --full-auto and takes workspace-write from the override -c before the subcommand;
# the old form takes it from --full-auto alone. Without workspace-write the sandbox is read-only.
mode=$FAKE_MODE
options=()
for arg in "$@"; do [ "$arg" = -- ] && break; options+=("$arg"); done
printf '%s\n' "${options[*]}" >>"$FAKE_LOG"
config=no
while [ "$1" = -c ]; do
    [ "$2" = 'sandbox_mode="workspace-write"' ] && [ "$mode" != readonly ] && config=yes
    shift 2
done
words=()
while [ $# -gt 0 ] && [ "$1" != -- ]; do words+=("$1"); shift; done
[ "$1" = -- ] && shift
case ${words[*]} in
    'sandbox linux'|'sandbox linux --full-auto')
        [ "$mode" = old ] || { echo 'Failed to execvp linux: No such file or directory'; exit 1; }
        [ "${words[2]}" = --full-auto ] && write=yes || write=no ;;
    sandbox)
        [ "$mode" != old ] || { echo "error: 'codex sandbox' requires a subcommand"; exit 2; }
        write=$config ;;
    'sandbox '*)
        echo "error: unexpected argument '${words[1]}' found"; exit 2 ;;
    *)
        echo "error: unrecognized subcommand '${words[1]}'"; exit 2 ;;
esac
[ "$mode" = broken ] && { echo "bwrap: Can't read /proc/sys/kernel/overflowuid"; exit 1; }
outside=${@: -1}
[ "$mode" = open ] && exec "$@"
chmod a-w "$outside"
[ "$write" = yes ] || chmod a-w "$PWD"
"$@"
status=$?
chmod u+w "$outside" "$PWD"
exit $status
'''


class CodexSandboxProbeTests(unittest.TestCase):
    """The probe of the sandbox of codex in a unit of the helper in check-host.sh (ADR 0011,
    Q1; #810): the current form of the command, the old ones only as a fallback, and a verdict
    that asks for a write inside the worktree that succeeds and one outside that fails."""

    LINE = ('unit=devloop-turn-widget-0123456789ab.service result=success closed=yes '
            'memory_max=50%')
    CONFINED = 'sandbox:start\nsandbox:in\nsandbox:done\nsandbox-form:sandbox\nsandbox-status:0'

    def setUp(self):
        self.text = (OPS / 'host' / 'check-host.sh').read_text(encoding='utf-8')
        self.tmp = Path(tempfile.mkdtemp(prefix='codex-sandbox-probe-')).resolve()
        # The cleanups run last first: the permissions back, then the removal.
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.tmp)]))
        self.addCleanup(lambda: subprocess.run(['chmod', '-R', 'u+w', str(self.tmp)]))

    def verdict(self, status, line, out, inside=1, outside=0):
        function = re.search(r'^codex_sandbox_verdict\(\) \{\n.*?^\}\n', self.text, re.M | re.S)
        self.assertIsNotNone(function)
        script = ('ok() { echo "OK: $*"; }; fail() { echo "FAIL: $*"; }; NO_LINE=none\n'
                  + function.group(0)
                  + 'TURN_STATUS=$1 TURN_LINE=$2 TURN_OUT=$3; codex_sandbox_verdict "$4" "$5"\n')
        done = subprocess.run([BASH, '-c', script, 'probe', str(status), line, out, str(inside),
                               str(outside)], capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def probe(self, mode):
        """The script of the probe unit, run with a codex of the test in a worktree of the test:
        its exit, its output, the files the host finds and the commands codex received."""
        assignment = re.search(r"^CODEX_SANDBOX_PROBE='\n.*?^exit 22'\n", self.text, re.M | re.S)
        self.assertIsNotNone(assignment)
        codex = self.tmp / 'codex'
        codex.write_text(FAKE_CODEX)
        codex.chmod(0o755)
        worktree, outside = self.tmp / 'a', self.tmp / 'b'
        worktree.mkdir()
        outside.mkdir()
        log = self.tmp / 'log'
        script = assignment.group(0) + '/usr/bin/bash -c "$CODEX_SANDBOX_PROBE" probe "$1" "$2"\n'
        done = subprocess.run([BASH, '-c', script, 'check', str(codex), str(outside)],
                              cwd=worktree, capture_output=True, text=True, timeout=60,
                              env={**os.environ, 'FAKE_MODE': mode, 'FAKE_LOG': str(log)})
        inside = int((worktree / 'devloop-sandbox-in').exists())
        written = int((outside / 'devloop-sandbox-out').exists())
        calls = log.read_text().splitlines() if log.exists() else []
        return done, inside, written, calls

    def test_a_confined_sandbox_with_the_write_in_the_worktree_is_ok(self):
        out = self.verdict(0, self.LINE, self.CONFINED)
        self.assertEqual(out, "OK: la sandbox di codex si attiva in un'unità dell'helper: "
                              'scrive nel worktree, non fuori (#426, #810)\n')

    def test_a_write_outside_the_worktree_is_a_failure(self):
        cases = {
            'reported': (self.CONFINED.replace('sandbox:done', 'sandbox:out\nsandbox:done'), 0),
            'found by the host': (self.CONFINED, 1),
        }
        for name, (text, outside) in cases.items():
            with self.subTest(name):
                out = self.verdict(0, self.LINE, text, outside=outside)
                self.assertIn('FAIL: la sandbox di codex non confina', out)
                self.assertNotIn('OK: ', out)

    def test_a_sandbox_that_does_not_start_is_a_failure(self):
        cases = {
            'no form': (22, self.LINE.replace('success', 'exit-code'),
                        'sandbox-try:sandbox:1\nsandbox-try:sandbox-linux:1\n'
                        'sandbox-try:debug-landlock:2'),
            'codex exit': (0, self.LINE, self.CONFINED.replace('status:0', 'status:1')),
            'not to its end': (0, self.LINE, self.CONFINED.replace('sandbox:done\n', '')),
            'not closed': (0, self.LINE.replace('closed=yes', 'closed=no'), self.CONFINED),
            'not started': (1, '', 'Failed to start transient service unit'),
        }
        for name, (status, line, text) in cases.items():
            with self.subTest(name):
                out = self.verdict(status, line, text)
                self.assertIn("FAIL: la sandbox di codex non si attiva in un'unità dell'helper",
                              out)
                self.assertNotIn('OK: ', out)

    def test_a_sandbox_that_does_not_write_the_worktree_is_a_failure(self):
        for name, (text, inside) in {
                'reported': (self.CONFINED.replace('sandbox:in\n', ''), 1),
                'not found by the host': (self.CONFINED, 0)}.items():
            with self.subTest(name):
                out = self.verdict(0, self.LINE, text, inside=inside)
                self.assertIn('FAIL: la sandbox di codex non lascia scrivere il worktree', out)

    def test_a_control_write_that_fails_proves_nothing(self):
        out = self.verdict(21, self.LINE, 'sandbox-control-failed')
        self.assertIn('FAIL: la prova della sandbox di codex non parte', out)

    @unittest.skipIf(os.geteuid() == 0, 'root writes in a directory without write permission')
    def test_the_probe_with_the_current_form_of_codex(self):
        done, inside, written, calls = self.probe('confine')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((inside, written), (1, 0))
        # codex 0.169 refuses --full-auto in `codex sandbox`: workspace-write from the override.
        self.assertEqual(calls, ['-c sandbox_mode="workspace-write" sandbox'])
        out = self.verdict(done.returncode, self.LINE, done.stdout, inside, written)
        self.assertTrue(out.startswith("OK: la sandbox di codex si attiva in un'unità"), out)

    def test_the_fake_codex_refuses_full_auto_in_the_current_form(self):
        codex = self.tmp / 'codex'
        codex.write_text(FAKE_CODEX)
        codex.chmod(0o755)
        done = subprocess.run([str(codex), 'sandbox', '--full-auto', '--', '/usr/bin/true'],
                              capture_output=True, text=True, timeout=60,
                              env={**os.environ, 'FAKE_MODE': 'confine',
                                   'FAKE_LOG': str(self.tmp / 'log')})
        self.assertEqual(done.returncode, 2)
        self.assertIn("unexpected argument '--full-auto' found", done.stdout)

    @unittest.skipIf(os.geteuid() == 0, 'root writes in a directory without write permission')
    def test_the_old_form_stays_as_a_fallback(self):
        done, inside, written, calls = self.probe('old')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(calls, ['-c sandbox_mode="workspace-write" sandbox',
                                 'sandbox linux --full-auto'])
        self.assertIn('sandbox-form:sandbox linux', done.stdout)
        out = self.verdict(done.returncode, self.LINE, done.stdout, inside, written)
        self.assertTrue(out.startswith('OK: '), out)

    @unittest.skipIf(os.geteuid() == 0, 'root writes in a directory without write permission')
    def test_a_read_only_sandbox_fails_the_probe(self):
        # A codex that ignores the override runs the probe read-only: no false ok.
        done, inside, written, calls = self.probe('readonly')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual((inside, written), (0, 0))
        out = self.verdict(done.returncode, self.LINE, done.stdout, inside, written)
        self.assertIn('FAIL: la sandbox di codex non lascia scrivere il worktree', out)
        self.assertNotIn('OK: ', out)

    def test_a_sandbox_that_does_not_confine_fails_the_probe(self):
        done, inside, written, calls = self.probe('open')
        self.assertEqual(written, 1)
        out = self.verdict(done.returncode, self.LINE, done.stdout, inside, written)
        self.assertIn('FAIL: la sandbox di codex non confina', out)

    def test_a_sandbox_that_does_not_start_fails_the_probe(self):
        done, inside, written, calls = self.probe('broken')
        self.assertEqual(done.returncode, 22)
        self.assertEqual(calls, ['-c sandbox_mode="workspace-write" sandbox',
                                 'sandbox linux --full-auto', 'debug landlock --full-auto'])
        self.assertIn('sandbox-try:sandbox:1', done.stdout)
        self.assertIn('sandbox-try:sandbox-linux:1', done.stdout)
        self.assertIn('sandbox-try:debug-landlock:2', done.stdout)
        # The output of codex, which may name paths of the host, stays out of the verdict.
        self.assertNotIn('overflowuid', done.stdout)
        out = self.verdict(done.returncode, self.LINE.replace('success', 'exit-code'),
                           done.stdout, inside, written)
        self.assertIn("FAIL: la sandbox di codex non si attiva in un'unità dell'helper", out)


class OpsTests(unittest.TestCase):
    """The parameters, the sudoers and the files apply-params.sh composes."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='turn-units-ops-')).resolve()
        self.addCleanup(lambda: subprocess.run(['rm', '-rf', str(self.tmp)]))

    def lib(self, script, **overrides):
        values = {'SYSTEMD_DIR': str(self.tmp / 'systemd'),
                  'SUDOERS_FILE': str(self.tmp / 'sudoers.d' / 'devloop-supervisor'),
                  'AGENT_SUDOERS_FILE': str(self.tmp / 'sudoers.d' / 'devloop-agent'),
                  'COORDINATOR_SUDOERS_FILE': str(self.tmp / 'sudoers.d' / 'devloop-coord'),
                  **overrides}
        params = self.tmp / 'params.env'
        params.write_text('\n'.join([f'. {OPS / "params.env.example"}',
                                     *(f'{k}={shlex.quote(v)}' for k, v in values.items())])
                          + '\n')
        env = dict(os.environ, LC_ALL='C.UTF-8', OPS_DEFER_ROLE_USERS='1')
        return subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; '
             f'PARAMS_FILE={shlex.quote(str(params))}; ops_load_params >/dev/null; {script}'],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)

    def test_the_helper_and_the_slice_compose_with_the_defaults(self):
        done = self.lib('render "$OPS_DIR/host/turn-unit.sh" >/dev/null && '
                        'render "$OPS_DIR/host/devloop-turns.slice" && '
                        'render "$OPS_DIR/host/sudoers-agent" && ops_param_files'
                        .replace('$OPS_DIR', str(OPS)))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('MemoryMax=75%', done.stdout)
        self.assertIn('devloop ALL=(root) NOPASSWD: /usr/local/sbin/devloop-turn-unit\n',
                      done.stdout)
        self.assertIn('Defaults!/usr/local/sbin/devloop-turn-unit !use_pty', done.stdout)
        self.assertIn('/usr/local/sbin/devloop-turn-unit\t755\tops/host/turn-unit.sh',
                      done.stdout)
        self.assertIn(f'{self.tmp}/systemd/devloop-turns.slice\t644\t'
                      'ops/host/devloop-turns.slice', done.stdout)

    def test_a_project_has_a_helper_of_its_own(self):
        done = self.lib('printf %s "$TURN_HELPER"', PROJECT='widget')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(done.stdout, '/usr/local/sbin/devloop-turn-unit-widget')

    def test_the_memory_limits_are_checked(self):
        for name, value in (('TURN_MEMORY_MAX', 'half'), ('TURN_MEMORY_HIGH', '140%'),
                            ('TURNS_MEMORY_MAX', '1 G'), ('TURN_SWAP_MAX', '-1')):
            with self.subTest(name=name, value=value):
                done = self.lib('true', **{name: value})
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(name, done.stderr)
        for value in ('4G', '40%', '100%', 'infinity', '0'):
            with self.subTest(value=value):
                self.assertEqual(self.lib('true', TURN_MEMORY_MAX=value).returncode, 0)

    def test_the_helper_stays_out_of_the_homes(self):
        done = self.lib('true', TURN_HELPER='/home/devloop/bin/turn-unit')
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('TURN_HELPER', done.stderr)

    def test_apply_params_applies_the_memory_limits(self):
        text = (OPS / 'host' / 'apply-params.sh').read_text()
        allowed = re.search(r"^APPLY_PARAMS_ALLOWED='([^']*)'", text, re.M).group(1).split()
        for name in ('TURN_MEMORY_HIGH', 'TURN_MEMORY_MAX', 'TURN_SWAP_MAX', 'TURNS_MEMORY_MAX'):
            self.assertIn(name, allowed)
        self.assertNotIn('TURN_HELPER', allowed)


if __name__ == '__main__':
    unittest.main()
