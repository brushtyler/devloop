"""ops/host/role-wait.sh and ops/host/role-sentinel.sh (#1026, split from tests/test_ops.py,
#977): the wake-up of the supervisor (#602, #991) with its mailbox, the stream of the events and
its cursor (#683), and the sentinel of the supervisor at rest (#684).

The scripts run here as the user of the tests on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``systemctl``, …), and the tests check
what ran. The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import datetime
import os
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import textwrap
import time
import unittest
from pathlib import Path

from devloop import events
from helpers.ops import (BASH, FAKE_AGENT, FAKE_DEVLOOP, FAKE_SENTINEL, FAKE_SUPERVISOR, ME, OPS,
                         OpsTestCase, host_maintenance, operator_pause, render, roles_off,
                         write_maintenance)
import test_ops_migrate_guides

# The sections and the commands of ops/host/migrate.md, with the helpers of RootStepsGuideTests
# (tests/test_ops_migrate_guides.py): an instance, since a TestCase class in this module would
# run here too.
ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


class WakeUpCase(OpsTestCase):
    """The wake-up of the supervisor run as the supervisor (the user of the tests) with simulated
    commands: ``sudo`` is only recorded (the wake-up runs nothing as another user, #991, and
    any call exits 97); ``systemctl is-active`` says the state of ``service``, ``systemctl
    show`` the start of the service from ``service-since`` (none without it). The stream of the
    events (#683) is the one devloop run writes, with ``devloop.events.Stream`` in the state_dir:
    the tests publish their lines in it, with the time ``STAMP``, and keep its sign of life
    fresh. The cursor of the supervisor is set at its start: a test of the base removes it."""

    # The wake-up of the supervisor only (#991): the coordinator is retired (ADR 0013, step 5).
    SCRIPT = 'host/role-wait.sh'
    ROLE_ARGS = ('--role', 'supervisor')
    # The UTC time of the lines of the stream, as the wake-up prints it before each event.
    STAMP = '12:34 '

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_AGENT))
        # The wake-up keeps its own state in the home of the role.
        (self.bin / 'mkdir').unlink()
        self.sudo_log = self.tmp / 'sudo-log'
        self.log = self.tmp / 'run.log'
        self.log.write_text('10:00:00 tick ok\n')
        self.shim('sudo', f'''echo "sudo $*" >> {shlex.quote(str(self.sudo_log))}
exit 97''')
        self.service_state = self.tmp / 'service'
        self.service_state.write_text('active\n')
        self.service_since = self.tmp / 'service-since'
        self.shim('systemctl', f'''case "$1" in
is-active)
    state=$(cat {shlex.quote(str(self.service_state))}); echo "$state"
    [ "$state" = active ] ;;
show) cat {shlex.quote(str(self.service_since))} 2>/dev/null || echo n/a ;;
*) exit 2 ;;
esac''')
        self.state = self.tmp / 'state'
        self.state.mkdir()
        (self.state / 'config.local.toml').write_text('[run]\nalert_issue = 76\n')
        self.stream = self.make_stream(self.state)
        self.box = self.tmp / 'coordination/to-supervisor'
        (self.box / 'done').mkdir(parents=True)
        self.role_home = self.home / 'supervisor'
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=ME,
                                       AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.state))
        self.prime('supervisor')

    def make_stream(self, state, **kwargs):
        """The stream of the events of ``state``, written as devloop run writes it, alive."""
        now = datetime.datetime(2026, 11, 26, 12, 34, 56, tzinfo=datetime.timezone.utc)
        stream = events.Stream(state, now=lambda: now, **kwargs)
        stream.open()
        # #751: both roles turned on, as devloop run writes them at its start.
        stream.roles(events.ROLE_NAMES)
        self.alive(state)
        return stream

    def alive(self, state=None, age=0):
        """The sign of life of the stream, ``age`` seconds old."""
        (Path(state or self.state) / 'events/alive').write_text(f'{int(time.time()) - age}\n')

    def cursor(self, role, instance='_default'):
        return self.role_home / f'.local/state/devloop-{role}-wait/{instance}/events.cursor'

    def prime(self, role, instance='_default', stream=None):
        """The cursor of ``role`` at the end of the stream, as a first start leaves it."""
        stream = stream or self.stream
        path = self.cursor(role, instance)
        path.parent.mkdir(parents=True, exist_ok=True)
        identity = (stream.dir / 'id').read_text().strip()
        path.write_text(f'{identity} {stream._seq} 0 0\n')

    def publish(self, lines, stream=None):
        (stream or self.stream).append(lines)

    def wait_command(self, *args):
        """The command of the wake-up and its environment."""
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), HOME=str(self.role_home),
                   LC_ALL='C.UTF-8')
        return [BASH, str(OPS / self.SCRIPT), *self.ROLE_ARGS, '--params',
                str(self.params_file), *args], env

    def wait(self, *args):
        command, env = self.wait_command(*args)
        return subprocess.run(command, capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=120)


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleWaitTests(WakeUpCase):
    """ops/host/role-wait.sh (#602), the wake-up of the supervisor only (#991): its mailbox,
    every event but the routine, and the heartbeat at each start; the stream of the events read
    as the supervisor, with a cursor per project (#683)."""

    def setUp(self):
        super().setUp()
        # The heartbeat is the role's file, 664 (#602).
        (self.bin / 'chmod').unlink()
        self.heartbeats = self.tmp / 'coordination/heartbeat'
        self.heartbeats.mkdir()
        # The rest of the roles (#684).
        self.rest = self.tmp / 'coordination/rest'
        self.rest.mkdir()

    def test_the_coordinator_is_refused(self):
        # #991: the wake-up serves the supervisor only; the retired coordinator is a wrong
        # role, refused before anything is read or written.
        self.ROLE_ARGS = ('--role', 'coordinator')
        (self.tmp / 'coordination/to-coordinator').mkdir()
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       AGENT_USER=FAKE_AGENT, COORDINATOR_USER=ME,
                                       STATE_DIR=str(self.state))
        done = self.wait('--period', '1')
        self.assertEqual((done.returncode, done.stdout), (2, ''), done.stderr)
        self.assertIn('--role vuole supervisor (il coordinatore è ritirato, ADR 0013)',
                      done.stderr)
        self.assertEqual(list(self.heartbeats.iterdir()), [])
        self.assertFalse((self.role_home / '.local/state/devloop-coordinator-wait').exists())

    def test_neither_run_log_nor_a_stopped_stream_wakes_the_supervisor(self):
        # #991: the errors of run.log and the stopped stream were the coordinator's wake-up:
        # the supervisor reads neither, and runs nothing as devloop.
        self.wait('--period', '1')
        with self.log.open('a') as fh:
            fh.write('11:00:00 Traceback (most recent call last):\n'
                     '11:00:01 ALERT: 3 consecutive ticks failed (network): the loop stops\n')
        self.alive(age=4000)
        done = self.wait('--period', '1')
        self.assertEqual((done.returncode, done.stdout),
                         (0, 'periodo: 1s senza eventi del supervisore: il controllo '
                             'periodico\n'), done.stderr)
        self.assertFalse(self.sudo_log.exists())

    def test_a_message_in_the_mailbox_wakes_it_without_consuming_it(self):
        message = self.box / '20261122T101500Z-a1b2c3.txt'
        message.write_text('CI di main rossa: vedi #560\n')
        (self.box / '.tmp-x9y8z7').write_text('not published yet\n')
        (self.box / 'done/20261121T090000Z-ffffff.txt').write_text('read\n')
        # A message left in the mailbox of the retired coordinator does not wake it (#991).
        other = self.tmp / 'coordination/to-coordinator/20261124T090000Z-other.txt'
        other.parent.mkdir()
        other.write_text('x\n')
        for _ in range(2):
            done = self.wait()
            self.assertEqual((done.returncode, done.stdout),
                             (0, f'casella: 1 messaggi in {self.box}: {message.name}\n'))
        self.assertTrue(message.exists())
        message.unlink()
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.assertTrue(other.exists())

    def test_a_stopped_service_wakes_it_once_per_change(self):
        self.service_state.write_text('failed\n')
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout, 'servizio: devloop è failed\n')
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.service_state.write_text('active\n')
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        self.service_state.write_text('inactive\n')
        self.assertEqual(self.wait('--period', '1').stdout, 'servizio: devloop è inactive\n')

    def test_another_user_is_an_error(self):
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.state))
        done = self.wait()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'va eseguito come {FAKE_SUPERVISOR}', done.stderr)

    def test_a_message_leaves_the_events_of_the_stream_to_the_next_wake_up(self):
        # A message wakes the supervisor at once; the events written meanwhile stay after its
        # cursor, and the next wake-up reports them.
        line = 'PR #5 CI pass @abc1234'
        self.publish([line])
        message = self.box / '20261124T101500Z-a1b2c3.txt'
        message.write_text('un messaggio\n')
        done = self.wait()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'casella: 1 messaggi in {message.parent}: {message.name}\n'),
                         done.stderr)
        message.unlink()
        done = self.wait()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'evento: {self.STAMP}{line}\n'), done.stderr)

    def test_every_event_wakes_the_supervisor_without_any_command_as_devloop(self):
        self.publish(['watch baseline: 3 open PRs, 2 open issues'])
        self.publish(['PR #5 CI pass @abc1234', 'issue #7 labels +agent:ready'])
        done = self.wait()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n'
                             f'evento: {self.STAMP}issue #7 labels +agent:ready\n'), done.stderr)
        # #683: the supervisor runs nothing as devloop.
        self.assertFalse(self.sudo_log.exists())
        self.assertEqual(self.mutating_calls(), [])
        # Read once: the events are behind its cursor now.
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))

    # The routine of the supervisor (#682), as devloop run marks it by the author it verifies:
    # the archive of the daily summary, the comments of its role app.
    REPORT = ('issue #316 report by brushtyler-devloop-dispatcher[bot]: ## Riepilogo devloop '
              'del 2026-11-25')
    SUPERVISOR_DIARY = ('issue #76 supervisor comment by brushtyler-devloop-supervisor[bot]: '
                        '## Diario del 2026-11-26')

    def test_the_routine_wakes_no_role(self):
        wake = 'issue #7 labels +agent:needs-operator'
        self.publish([self.REPORT, 'PR #12 supervisor comment by '
                      'brushtyler-devloop-supervisor[bot]: /devloop grant-round',
                      self.SUPERVISOR_DIARY, self.REPORT.replace('#316', '#76')])
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.publish([wake])
        done = self.wait()
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'evento: {self.STAMP}{wake}\n'), done.stderr)

    def test_what_is_not_routine_still_wakes_the_supervisor(self):
        for line in (
                # An alert of the dispatcher on the issue of the alarms: only the summary is
                # routine, not every comment of the dispatcher.
                'issue #76 comment by brushtyler-devloop-dispatcher[bot]: ## Passo '
                "sull'host da fare prima del pin",
                'issue #12 operator comment by brushtyler: guarda qui',
                'issue #672 operator reply by brushtyler: /devloop approve',
                'issue #7 labels +agent:needs-operator',
                # A comment that copies the summary from anyone but the dispatcher's identity is
                # a comment as the others: devloop run never marks it "report".
                'issue #316 comment by brushtyler-devloop-claude-agent[bot]: '
                '## Riepilogo devloop del 2026-11-25',
                # Without its role app the supervisor signs with its agent's app: a comment.
                'issue #76 comment by brushtyler-devloop-claude-agent[bot]: '
                '## Diario del 2026-11-26'):
            with self.subTest(line=line):
                self.prime('supervisor')
                self.publish([self.REPORT, line])
                done = self.wait()
                self.assertEqual((done.returncode, done.stdout),
                                 (0, f'evento: {self.STAMP}{line}\n'), done.stderr)

    def test_the_first_start_makes_a_base_at_the_end_of_the_stream(self):
        # #683: without a cursor the events already written wake nobody; a line says so.
        self.cursor('supervisor').unlink()
        self.publish(['PR #5 CI pass @abc1234', 'issue #7 labels +agent:ready'])
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout.splitlines(), [
            f"flusso: base alla fine del flusso {self.state}/events, dopo l'evento 2: gli eventi "
            'già scritti non svegliano',
            'periodo: 1s senza eventi del supervisore: il controllo periodico'], done.stderr)
        self.publish(['PR #6 CI fail @abc1234'])
        self.assertEqual(self.wait().stdout, f'evento: {self.STAMP}PR #6 CI fail @abc1234\n')

    def test_events_no_longer_kept_are_told_and_it_resumes_from_the_first_kept(self):
        # #683: a rotation past the cursor (here a segment of 200 bytes): the lost events are
        # named, and the wake-up goes on from the first one the stream still keeps.
        shutil.rmtree(self.state / 'events')
        self.stream = self.make_stream(self.state, max_bytes=200)
        self.prime('supervisor')
        self.publish([f'issue #{n} labels +agent:ready' for n in range(1, 13)])
        kept = [int(line.split()[0])
                for name in ('events.log.1', 'events.log')
                for line in (self.state / 'events' / name).read_text().splitlines()]
        self.assertGreater(kept[0], 1)
        done = self.wait()
        self.assertEqual(done.stdout.splitlines(), [
            f'flusso: gli eventi da 1 a {kept[0] - 1} non sono più conservati (rotazione del '
            f'flusso): riprendo dal primo conservato ({kept[0]})'] + [
            f'evento: {self.STAMP}issue #{n} labels +agent:ready' for n in kept], done.stderr)
        # Within the current segment it reads from where it stopped.
        self.publish(['issue #13 labels +agent:ready'])
        self.assertEqual(self.wait().stdout,
                         f'evento: {self.STAMP}issue #13 labels +agent:ready\n')

    def read_stream(self, on_open):
        """The Python of read_stream of role-wait.sh, run here on the stream and the cursor of
        the supervisor, with ``on_open(name)`` called before each file it opens: (exit code,
        output)."""
        import contextlib
        import io
        import sys
        from unittest import mock
        script = (OPS / 'host/role-wait.sh').read_text(encoding='utf-8')
        start = script.index('read_stream() {')
        begin = script.index("<<'EOF'\n", start) + len("<<'EOF'\n")
        code = compile(script[begin:script.index('\nEOF\n', begin)], 'read_stream', 'exec')

        def patched_open(path, *args, **kwargs):
            on_open(os.path.basename(str(path)))
            return open(path, *args, **kwargs)
        out = io.StringIO()
        argv = ['-', str(self.state / 'events'), str(self.cursor('supervisor'))]
        with mock.patch.object(sys, 'argv', argv), contextlib.redirect_stdout(out):
            try:
                exec(code, {'__name__': '__main__', 'open': patched_open})
                status = 0
            except SystemExit as exc:
                status = exc.code or 0
        return status, out.getvalue()

    def test_a_rotation_during_the_read_loses_no_kept_event(self):
        # #689: the reader opens the previous segment, then devloop rotates the stream and
        # writes event 5, then the reader opens the current one. The segment that became the
        # previous one (3 and 4) is still kept: the read is tried again, and the cursor never
        # goes past events it did not give. Event 2 went with the rotation, and a line says so.
        events_dir = self.state / 'events'
        self.publish(['PR #1 CI pass @abc1234', 'PR #2 CI pass @abc1234'])
        os.replace(events_dir / 'events.log', events_dir / 'events.log.1')
        self.publish(['PR #3 CI pass @abc1234', 'PR #4 CI pass @abc1234'])
        identity = (events_dir / 'id').read_text().strip()
        self.cursor('supervisor').write_text(f'{identity} 1 0 0\n')
        opened = []

        def rotate_once(name):
            if name == 'events.log' and opened == ['events.log.1']:
                os.replace(events_dir / 'events.log', events_dir / 'events.log.1')
                self.publish(['PR #5 CI pass @abc1234'])
            if name.startswith('events.log'):
                opened.append(name)
        status, out = self.read_stream(rotate_once)
        self.assertEqual(status, 0)
        self.assertEqual(out.splitlines(), [
            'W gli eventi da 2 a 2 non sono più conservati (rotazione del flusso): riprendo dal '
            'primo conservato (3)'] + [
            f'E {self.STAMP}PR #{n} CI pass @abc1234' for n in range(3, 6)])
        self.assertEqual(opened, ['events.log.1', 'events.log'] * 2)
        self.assertEqual(self.cursor('supervisor').read_text().split()[:2], [identity, '5'])
        self.assertEqual(self.read_stream(lambda name: None), (0, ''))
        # A rotation at every attempt leaves the cursor where it was, for the next round.
        self.cursor('supervisor').write_text(f'{identity} 3 0 0\n')

        def rotate_always(name):
            if name == 'events.log':
                os.replace(events_dir / 'events.log', events_dir / 'events.log.1')
                self.publish(['PR #6 CI pass @abc1234'])
        self.assertEqual(self.read_stream(rotate_always), (0, ''))
        self.assertEqual(self.cursor('supervisor').read_text(), f'{identity} 3 0 0\n')

    def test_a_replaced_stream_is_told_and_read_from_its_first_event(self):
        self.publish(['PR #5 CI pass @abc1234'])
        self.assertEqual(self.wait().stdout, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n')
        shutil.rmtree(self.state / 'events')
        self.stream = self.make_stream(self.state)
        self.publish(['issue #9 labels +agent:ready'])
        self.assertEqual(self.wait().stdout.splitlines(), [
            'flusso: il flusso degli eventi è stato sostituito: riprendo dal primo evento '
            'conservato (1)',
            f'evento: {self.STAMP}issue #9 labels +agent:ready'])

    def test_a_stream_it_cannot_read_is_told_and_the_wait_goes_on(self):
        shutil.rmtree(self.state / 'events')
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.assertEqual(done.stderr.count('role-wait: non leggo il flusso degli eventi '
                                           f'{self.state}/events'), 1, done.stderr)
        # No warning of a stopped stream: that was the retired coordinator's (#991).
        self.assertNotIn('eventi fermi', done.stdout)

    def test_the_same_role_user_on_two_projects_keeps_their_events_apart(self):
        # #683, with a set of apps shared by two projects (#643): one role user, one stream per
        # project, one cursor per project; no event of a project in the other's wake-up.
        projects = {}
        for name in ('alpha', 'beta'):
            box = self.tmp / f'coordination-{name}'
            for sub in ('heartbeat', 'to-supervisor/done'):
                (box / sub).mkdir(parents=True)
            state = self.tmp / f'state-{name}'
            state.mkdir()
            stream = self.make_stream(state)
            params = self.params(PROJECT=name, REPO=f'brushtyler/{name}',
                                 DEVLOOP_USER=FAKE_DEVLOOP, AGENT_USER=FAKE_AGENT,
                                 SUPERVISOR_USER=ME,
                                 COORDINATION_DIR=str(box), STATE_DIR=str(state),
                                 SUPERVISOR_KEY_DIR=str(self.tmp / f'keys-{name}'))
            shutil.move(params, self.tmp / f'params-{name}.env')
            projects[name] = (stream, self.tmp / f'params-{name}.env')
            self.prime('supervisor', name, stream)
        projects['alpha'][0].append(['PR #1 CI pass @aaaaaaa'])
        projects['beta'][0].append(['PR #2 CI fail @bbbbbbb', 'issue #3 labels +agent:ready'])
        for name, expected in (('alpha', ['PR #1 CI pass @aaaaaaa']),
                               ('beta', ['PR #2 CI fail @bbbbbbb',
                                         'issue #3 labels +agent:ready'])):
            with self.subTest(project=name):
                self.params_file = projects[name][1]
                done = self.wait()
                self.assertEqual(done.stdout.splitlines(),
                                 [f'evento: {self.STAMP}{line}' for line in expected], done.stderr)
        # Each cursor moved only on its own stream.
        self.assertEqual(self.cursor('supervisor', 'alpha').read_text().split()[1], '1')
        self.assertEqual(self.cursor('supervisor', 'beta').read_text().split()[1], '2')
        projects['beta'][0].append(['PR #4 CI pass @ccccccc'])
        self.params_file = projects['alpha'][1]
        self.assertTrue(self.wait('--period', '1').stdout.startswith('periodo:'))
        self.params_file = projects['beta'][1]
        self.assertEqual(self.wait().stdout, f'evento: {self.STAMP}PR #4 CI pass @ccccccc\n')

    def test_the_period_and_the_service_wake_the_supervisor(self):
        done = self.wait('--period', '1')
        self.assertEqual(done.stdout, 'periodo: 1s senza eventi del supervisore: il controllo '
                                      'periodico\n')
        self.service_state.write_text('failed\n')
        self.assertEqual(self.wait('--period', '1').stdout, 'servizio: devloop è failed\n')

    def test_each_start_writes_the_heartbeat_of_the_role(self):
        for period in (None, '1'):
            with self.subTest(period=period):
                (self.box / 'm.txt').write_text('wake up\n')
                before = int(time.time())
                done = self.wait(*(('--period', period) if period else ()))
                self.assertEqual(done.returncode, 0, done.stderr)
                beat = self.heartbeats / 'supervisor'
                at, written = beat.read_text().split()
                self.assertLessEqual(before, int(at))
                self.assertLessEqual(int(at), int(time.time()))
                # The period of the beat: --period, or ROLE_WAIT_PERIOD, one hour.
                self.assertEqual(written, period or '3600')
                self.assertEqual(stat.S_IMODE(beat.stat().st_mode), 0o664)
                # Written atomically: no temporary file left.
                self.assertEqual([p.name for p in self.heartbeats.iterdir()
                                  if p.name.startswith('.')], [])
                (self.box / 'm.txt').unlink()

    def test_each_delivered_wake_is_recorded_until_the_role_launches_it_again(self):
        # #1003: an exit with the lines for the role is a wake delivered, recorded in
        # heartbeat/<role>.delivered, 664; the next launch, with or without --rest, takes it
        # away before its heartbeat. An exit with an error delivers nothing.
        record = self.heartbeats / 'supervisor.delivered'
        before = int(time.time())
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        # "<ora>[ cursore=<id>:<numero>] avvio=<avvio>" (#1171, #1217): no start of
        # start-role.sh here, so "-".
        at, *_, start = record.read_text().split()
        at = int(at)
        self.assertEqual(start, 'avvio=-')
        self.assertLessEqual(before, at)
        self.assertLessEqual(at, int(time.time()))
        self.assertGreaterEqual(at, int((self.heartbeats / 'supervisor').read_text().split()[0]))
        self.assertEqual(stat.S_IMODE(record.stat().st_mode), 0o664)
        self.assertEqual([p.name for p in self.heartbeats.iterdir() if p.name.startswith('.')],
                         [])
        record.write_text('12345\n')
        (self.box / 'm.txt').write_text('x\n')
        done = self.wait('--rest')
        self.assertTrue(done.stdout.startswith('casella: 1 messaggi'), done.stdout)
        self.assertNotEqual(record.read_text(), '12345\n')
        # A launch that waits answers the wake of before.
        (self.box / 'm.txt').unlink()
        proc = self.resting('supervisor')
        self.assertFalse(record.exists())
        proc.kill()
        proc.communicate()
        self.assertFalse(record.exists())
        # An error: no wake delivered.
        record.write_text('12345\n')
        self.box.chmod(0)
        self.addCleanup(self.box.chmod, 0o755)
        done = self.wait('--period', '1')
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertFalse(record.exists())

    def test_a_wait_ended_by_a_signal_delivers_no_wake(self):
        # #1003: the session of the role closed (SIGHUP) or the wait stopped (SIGTERM) prints no
        # line for the role: no wake delivered, from the normal wait or from the rest. Signalled
        # to the process group, as the close of the session does.
        record = self.heartbeats / 'supervisor.delivered'
        for args in (('--period', '3600'), ('--rest',)):
            for sig in (signal.SIGTERM, signal.SIGHUP):
                with self.subTest(args=args, signal=sig.name):
                    record.unlink(missing_ok=True)
                    (self.rest / 'supervisor').unlink(missing_ok=True)
                    command, env = self.wait_command(*args)
                    proc = subprocess.Popen(command, stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, text=True, env=env,
                                            stdin=subprocess.DEVNULL, start_new_session=True)

                    def stop(proc=proc):
                        if proc.poll() is None:
                            proc.kill()
                        proc.communicate()
                    self.addCleanup(stop)
                    if args == ('--rest',):
                        self.until(lambda: self.lock_held('supervisor')
                                   and (self.rest / 'supervisor').exists(),
                                   'the lock of the rest held and the state written')
                    else:
                        self.until(lambda: (self.heartbeats / 'supervisor').exists(),
                                   'the heartbeat written')
                    time.sleep(1.5)
                    self.assertIsNone(proc.poll())
                    os.killpg(proc.pid, sig)
                    out, _ = proc.communicate(timeout=30)
                    self.assertEqual(proc.returncode, -sig, out)
                    self.assertEqual(out, '')
                    self.assertFalse(record.exists())

    def test_without_the_heartbeat_directory_it_warns_and_still_waits(self):
        self.heartbeats.rmdir()
        done = self.wait('--period', '1')
        self.assertTrue(done.stdout.startswith('periodo:'), done.stdout)
        self.assertIn('role-wait: non scrivo il battito', done.stderr)

    def test_a_wrong_role_is_refused(self):
        self.ROLE_ARGS = ('--role', 'operator')
        done = self.wait()
        self.assertEqual(done.returncode, 2)
        self.assertIn('--role vuole supervisor', done.stderr)

    # The rest of the roles (#684) ---------------------------------------------------------

    def until(self, condition, what, seconds=20):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f'not within {seconds}s: {what}')
            time.sleep(0.1)

    def lock_held(self, role):
        """Whether the lock of the rest of ``role`` is held, as the watchdog asks: a shared lock
        that cannot be taken."""
        import fcntl
        try:
            fd = os.open(self.rest / f'{role}.lock', os.O_RDONLY)
        except FileNotFoundError:
            return False
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        finally:
            os.close(fd)
        return False

    def resting(self, role):
        """role-wait.sh --rest of ``role``, started in the background once its rest is declared
        and its lock held."""
        command, env = self.wait_command('--rest')
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        # The lock first, then the state, then the look at the mailbox and the stream: once the
        # state is there, a moment more for that look.
        self.until(lambda: self.lock_held(role) and (self.rest / role).exists(),
                   'the lock of the rest held and the state written')
        time.sleep(1)
        return proc

    def test_the_rest_is_declared_with_its_lock_and_ends_on_the_signal_of_the_sentinel(self):
        role = 'supervisor'
        before = int(time.time())
        proc = self.resting(role)
        state = self.rest / role
        start, reason = state.read_text().split()
        self.assertLessEqual(before, int(start))
        self.assertEqual(reason, 'riposo')
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o664)
        # At rest a role writes no heartbeat.
        self.assertFalse((self.heartbeats / role).exists())
        # A signal of a rest of before does not wake it; one after its start does.
        wake = self.rest / f'{role}.wake'
        wake.write_text(f'{int(start) - 10} controllo giornaliero delle 00:30 UTC\n')
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        # Nor does a message in the box: the sentinel watches it, not the wait.
        message = self.box / '20261126T101500Z-a1b2c3.txt'
        message.write_text('un messaggio\n')
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        wake.write_text(f'{int(start)} casella: 1 messaggi in {message.parent}\n')
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'sentinella: casella: 1 messaggi in {message.parent}\n'), err)
        # The state stays until the role resumes its heartbeats with role-wait.sh.
        self.assertTrue(state.exists())
        self.assertFalse(self.lock_held(role))
        done = self.wait()
        self.assertEqual(done.stdout, f'casella: 1 messaggi in {message.parent}: '
                                      f'{message.name}\n', done.stderr)
        self.assertFalse(state.exists())
        self.assertTrue((self.heartbeats / role).exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_with_something_to_do_the_role_does_not_rest(self):
        # A message, or an event of the stream after its cursor: a wake-up as any other, with
        # the heartbeat, and no rest.
        line = 'PR #5 CI pass @abc1234'
        self.publish([line])
        done = self.wait('--rest')
        self.assertEqual((done.returncode, done.stdout),
                         (0, f'evento: {self.STAMP}{line}\n'), done.stderr)
        self.assertFalse((self.rest / 'supervisor').exists())
        self.assertTrue((self.heartbeats / 'supervisor').exists())
        message = self.box / 'm.txt'
        message.write_text('x\n')
        done = self.wait('--rest')
        self.assertTrue(done.stdout.startswith('casella: 1 messaggi'), done.stdout)
        self.assertFalse((self.rest / 'supervisor').exists())

    def test_a_second_rest_of_the_same_role_is_refused(self):
        proc = self.resting('supervisor')
        done = self.wait('--rest')
        self.assertEqual(done.returncode, 1)
        self.assertIn('è già tenuto: un\'altra attesa a riposo del supervisore', done.stderr)
        # The rest of the first wait stays as it was.
        self.assertIsNone(proc.poll())
        self.assertTrue((self.rest / 'supervisor').exists())
        self.assertTrue(self.lock_held('supervisor'))

    def test_a_rest_whose_state_is_removed_ends(self):
        proc = self.resting('supervisor')
        (self.rest / 'supervisor').unlink()
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'riposo: lo stato {self.rest}/supervisor è stato tolto: il '
                             'supervisore riprende\n'), err)

    def test_without_the_directory_of_the_rest_the_role_does_not_rest(self):
        self.rest.rmdir()
        done = self.wait('--rest')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'non scrivo in {self.rest}', done.stderr)
        self.assertIn('la sveglia normale', done.stderr)

    # The pause of the operator (#685) -----------------------------------------------------

    def background(self, *args):
        """role-wait.sh with ``args``, in the background."""
        command, env = self.wait_command(*args)
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        return proc

    def in_pause(self, role):
        """The state of ``role`` says pausa, and its lock is held."""
        state = self.rest / role
        return (self.lock_held(role) and state.exists()
                and state.read_text().split()[1:] == ['pausa'])

    def test_in_pause_the_wait_waits_only_for_the_sentinel_and_the_resume(self):
        role, line = 'supervisor', 'PR #5 CI pass @abc1234'
        for args in ((), ('--rest',)):
            with self.subTest(args=args):
                self.prime(role)
                pause = operator_pause(self, self.rest, int(time.time()) - 60)
                proc = self.background(*args)
                self.until(lambda: self.in_pause(role), 'the wait in pause')
                # The stream does not wake a role in pause, nor the service stopped by the
                # operator.
                self.publish([line])
                self.service_state.write_text('inactive\n')
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                # The operator resumes: the role wakes up, out of the pause, with its
                # heartbeat.
                (self.heartbeats / role).unlink(missing_ok=True)
                pause.unlink()
                self.service_state.write_text('active\n')
                out, err = proc.communicate(timeout=20)
                self.assertEqual((proc.returncode, out), (
                    0, "ripresa: l'operatore ha tolto la pausa: il supervisore riprende, con la "
                       'sveglia normale\n'), err)
                self.assertFalse((self.rest / role).exists())
                self.assertTrue((self.heartbeats / role).exists())
                self.assertFalse(self.lock_held(role))
                # The event is still after its cursor, for the usual wake-up.
                done = self.wait()
                self.assertEqual(done.stdout, f'evento: {self.STAMP}{line}\n', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_wait_in_progress_enters_the_pause_when_it_begins(self):
        proc = self.background()
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        self.assertFalse((self.rest / 'supervisor').exists())
        pause = operator_pause(self, self.rest, int(time.time()))
        self.until(lambda: self.in_pause('supervisor'), 'the wait in pause')
        # Woken by the sentinel in pause (a message, an alarm): out of the pause at once, with
        # its heartbeat; the pause of the operator stays.
        start = int((self.rest / 'supervisor').read_text().split()[0])
        (self.heartbeats / 'supervisor').unlink()
        (self.rest / 'supervisor.wake').write_text(
            f'{start} casella: 1 messaggi in {self.box}\n')
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'sentinella: casella: 1 messaggi in {self.box}\n'), err)
        self.assertFalse((self.rest / 'supervisor').exists())
        self.assertTrue((self.heartbeats / 'supervisor').exists())
        self.assertTrue(pause.exists())
        # A message waiting: the wake-up gives it at once, still in pause, and does not wait.
        message = self.box / '20261126T101500Z-a1b2c3.txt'
        message.write_text('x\n')
        done = self.wait('--rest')
        self.assertEqual(done.stdout, f'casella: 1 messaggi in {self.box}: {message.name}\n',
                         done.stderr)
        self.assertFalse((self.rest / 'supervisor').exists())
        self.assertTrue(pause.exists())

    def test_a_rest_that_sees_a_pause_wakes_at_the_resume(self):
        proc = self.resting('supervisor')
        pause = operator_pause(self, self.rest, int(time.time()))
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        pause.unlink()
        out, err = proc.communicate(timeout=20)
        self.assertTrue(out.startswith("ripresa: l'operatore ha tolto la pausa"), out + err)
        self.assertFalse((self.rest / 'supervisor').exists())

    def test_a_rest_that_enters_the_pause_says_pausa_and_ignores_the_signals_of_before(self):
        proc = self.resting('supervisor')
        rest_start = int((self.rest / 'supervisor').read_text().split()[0])
        pause = operator_pause(self, self.rest, int(time.time()))
        # The state of the role says pausa, with a new start after the pause began.
        self.until(lambda: self.in_pause('supervisor'), 'the rest in pause')
        start = int((self.rest / 'supervisor').read_text().split()[0])
        self.assertGreater(start, rest_start)
        # A signal of the sentinel of the rest, from a round begun before the pause (written
        # late, with the time of that round): no wake-up in pause.
        (self.rest / 'supervisor.wake').write_text(
            f'{rest_start} evento: 10:15 PR #5 CI pass @abc1234\n')
        time.sleep(2.5)
        self.assertIsNone(proc.poll())
        self.assertTrue(self.in_pause('supervisor'))
        # The signal of the sentinel in pause, after the new start: the role wakes up, out of
        # the pause.
        (self.rest / 'supervisor.wake').write_text(f'{start} casella: 1 messaggi in {self.box}\n')
        out, err = proc.communicate(timeout=20)
        self.assertEqual((proc.returncode, out),
                         (0, f'sentinella: casella: 1 messaggi in {self.box}\n'), err)
        self.assertFalse((self.rest / 'supervisor').exists())
        self.assertTrue(pause.exists())

    def test_an_alarm_of_the_sentinel_while_the_rest_enters_the_pause_wakes_the_role(self):
        # The real sentinel, as its own user, on the same mailbox and rest/.
        sentinel_state = self.tmp / 'sentinel-state'
        sentinel_state.mkdir()
        # params() writes one file: the sentinel's is a copy, before the role's is written again.
        sentinel_params = self.tmp / 'sentinel-params.env'
        shutil.copy(self.params(
            DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR, AGENT_USER=FAKE_AGENT,
            SENTINEL_USER=ME, STATE_DIR=str(self.state)), sentinel_params)
        self.params_file = self.params(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=ME,
                                       AGENT_USER=FAKE_AGENT, STATE_DIR=str(self.state))

        def sentinel():
            environ = dict(os.environ,
                           PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                           OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(sentinel_state),
                           LC_ALL='C.UTF-8')
            environ.pop('NOTIFY_SOCKET', None)
            done = subprocess.run([BASH, str(OPS / 'host/role-sentinel.sh'), '--params',
                                   str(sentinel_params), '--once'], capture_output=True,
                                  text=True, env=environ, stdin=subprocess.DEVNULL, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            return done
        # The base of the stream, with the service stopped before the rest.
        self.service_state.write_text('inactive\n')
        sentinel()
        proc = self.resting('supervisor')
        # The rest has not seen the pause yet when the sentinel, in pause, writes its alarm (the
        # service active again, not by the resume): the state of the service of the sentinel
        # goes past the change, and no later round writes it again.
        os.kill(proc.pid, signal.SIGSTOP)
        try:
            pause = operator_pause(self, self.rest, int(time.time()))
            self.service_state.write_text('active\n')
            self.assertIn('sveglio il supervisor: allarme: devloop è di nuovo attivo',
                          sentinel().stdout)
            time.sleep(1.1)  # the new start of the pause, a second later than the alarm
        finally:
            os.kill(proc.pid, signal.SIGCONT)
        out, err = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0, err)
        self.assertTrue(out.startswith('sentinella: allarme: devloop è di nuovo attivo durante '
                                       "la pausa dell'operatore"), out + err)
        self.assertFalse((self.rest / 'supervisor').exists())
        self.assertTrue(pause.exists())

    def short_rest_limit(self):
        """A copy of ops/ whose role-wait.sh ends a rest without signal after 2s, not 25h."""
        copy = self.tmp / 'ops-copy'
        (copy / 'host').mkdir(parents=True)
        shutil.copy(OPS / 'lib.sh', copy / 'lib.sh')
        text = (OPS / self.SCRIPT).read_text()
        self.assertIn('\nREST_MAX_WAIT=90000\n', text)
        (copy / self.SCRIPT).write_text(text.replace('\nREST_MAX_WAIT=90000\n',
                                                     '\nREST_MAX_WAIT=2\n'))
        return copy

    def test_in_pause_the_limit_of_the_rest_does_not_end_the_wait(self):
        copy = self.short_rest_limit()
        command, env = self.wait_command('--rest')
        command[1] = str(copy / self.SCRIPT)
        # Out of the pause the limit holds: the rest ends after 2s without a signal.
        done = subprocess.run(command, capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.stdout, 'riposo: nessun segnale della sentinella in 2s, il '
                         'controllo giornaliero è mancato: il controllo periodico\n', done.stderr)
        (self.rest / 'supervisor').unlink()
        # In pause it does not: only a message, an alarm of the sentinel or the resume.
        pause = operator_pause(self, self.rest, int(time.time()))
        proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, env=env, stdin=subprocess.DEVNULL)

        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate()
        self.addCleanup(stop)
        self.until(lambda: self.in_pause('supervisor'), 'the wait in pause')
        time.sleep(4)
        self.assertIsNone(proc.poll())
        self.assertTrue(self.in_pause('supervisor'))
        pause.unlink()
        out, err = proc.communicate(timeout=20)
        self.assertTrue(out.startswith("ripresa: l'operatore ha tolto la pausa"), out + err)
        self.assertFalse((self.rest / 'supervisor').exists())

    def test_a_role_neither_opens_nor_closes_the_pause(self):
        # A file of the role (or of anyone but root) is no pause: the wake-up goes on as usual.
        self.prime('supervisor')
        fake = operator_pause(self, self.rest, int(time.time()), root=False)
        self.publish(['PR #5 CI pass @abc1234'])
        done = self.wait()
        self.assertEqual(done.stdout, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n',
                         done.stderr)
        self.assertFalse((self.rest / 'supervisor').exists())
        fake.unlink()
        # The wake-up of a role never removes the pause of the operator: the end of a rest, the
        # wake-up in pause and the usual wake-up remove only the state of the role.
        pause = operator_pause(self, self.rest, int(time.time()))
        message = self.tmp / 'coordination/to-supervisor/m.txt'
        message.write_text('x\n')
        for args in ((), ('--rest',)):
            with self.subTest(args=args):
                done = self.wait(*args)
                self.assertTrue(done.stdout.startswith('casella: 1 messaggi'), done.stdout)
                self.assertTrue(pause.exists())

    # The maintenance of the host (#705) ---------------------------------------------------

    def in_maintenance(self, role):
        """The state of ``role`` says manutenzione, and its lock is held."""
        state = self.rest / role
        return (self.lock_held(role) and state.exists()
                and state.read_text().split()[1:] == ['manutenzione'])

    def test_without_a_maintenance_ever_seen_the_wait_writes_nothing_on_stderr(self):
        # #711: the state of the maintenance seen by the role is missing until its first
        # maintenance; each round of the wait, with the mailbox empty, reads it without an error.
        seen = self.role_home / '.local/state/devloop-supervisor-wait/_default/maintenance'
        done = self.wait('--period', '3')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith('periodo: 3s'), done.stdout)
        self.assertEqual(done.stderr, '')
        self.assertFalse(seen.exists())

    def test_the_migration_guide_has_the_step_on_the_host_of_711(self):
        # #711: the section the host_step names: the root copies again, then the pin by hand.
        step = ROOT_STEPS.section('## Sveglia dei ruoli senza errori su stderr (#711)')
        commands = ROOT_STEPS.commands(step, inline=False)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('host/role-wait.sh', 'il pin a mano', '**Rollback**',
                       '**Un progetto con `SOURCE_REF`** (#687)'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)

    def test_each_wait_leaves_at_the_start_of_the_maintenance_then_waits_in_it(self):
        # The usual wait, the rest and the pause: each one leaves with the start, once.
        for name, args, pause in (('normal', (), False), ('rest', ('--rest',), False),
                                  ('pause', (), True)):
            with self.subTest(wait=name):
                if pause:
                    paused = operator_pause(self, self.rest, int(time.time()) - 60)
                proc = self.background(*args)
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                start = int(time.time()) + 1
                (self.heartbeats / 'supervisor').unlink(missing_ok=True)
                maintenance = host_maintenance(self, self.rest, start, '-',
                                               'Il riposo dei ruoli (#684)')
                out, err = proc.communicate(timeout=20)
                when = datetime.datetime.fromtimestamp(start, datetime.timezone.utc)
                self.assertEqual((proc.returncode, out), (0, (
                    "manutenzione: iniziata: l'host è in manutenzione dal "
                    f"{when:%Y-%m-%dT%H:%M:%SZ}, sezioni: Il riposo dei ruoli (#684), scadenza "
                    'non ancora fissata: parte dallo stop del servizio; devloop run non fa tick '
                    'e devloop pin si rifiuta finché non finisce: rilanciare la sveglia, che '
                    'aspetta in manutenzione\n')), err)
                self.assertFalse((self.rest / 'supervisor').exists())
                self.assertTrue((self.heartbeats / 'supervisor').exists())
                # Launched again, it waits in maintenance: the state and the lock, the ok that
                # maintenance start reads; the stopped service and the stream do not wake it.
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance('supervisor'), 'the wait in maintenance')
                self.service_state.write_text('inactive\n')
                self.publish(['PR #12 labels +agent:needs-operator'])
                time.sleep(2.5)
                self.assertIsNone(proc.poll())
                # A message wakes it, still in maintenance.
                message = self.box / 'm.txt'
                message.write_text('x\n')
                out, err = proc.communicate(timeout=20)
                self.assertEqual(out, f'casella: 1 messaggi in {self.box}: m.txt\n', err)
                self.assertFalse((self.rest / 'supervisor').exists())
                message.unlink()
                # Launched again, it waits; the end of the maintenance wakes it, once.
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance('supervisor'), 'the wait in maintenance')
                maintenance.unlink()
                self.service_state.write_text('active\n')
                out, err = proc.communicate(timeout=20)
                self.assertEqual(out, (
                    'manutenzione: finita: la manutenzione dell\'host cominciata alle '
                    f'{when:%Y-%m-%dT%H:%M:%SZ} è chiusa: il supervisore riprende, con la '
                    'sveglia normale\n'), err)
                self.assertFalse((self.rest / 'supervisor').exists())
                self.assertFalse(self.lock_held('supervisor'))
                if pause:
                    paused.unlink()
                self.prime('supervisor')
        self.assertEqual(self.mutating_calls(), [])

    def test_a_wait_launched_during_the_maintenance_leaves_at_once_then_waits(self):
        role = 'supervisor'
        for args in ((), ('--rest',)):
            with self.subTest(args=args):
                now = int(time.time())
                maintenance = host_maintenance(self, self.rest, now - 600, now + 6600,
                                               'Comando devloop (#588)')
                done = self.wait(*args)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertTrue(done.stdout.startswith(
                    "manutenzione: in corso: l'host è in manutenzione dal "), done.stdout)
                self.assertIn('sezioni: Comando devloop (#588), scadenza ', done.stdout)
                # Launched again, it waits in maintenance (not again "in corso").
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance(role), 'the wait in maintenance')
                # The expiry, if nobody ends it: once. Rewritten as devloop writes it, by a
                # rename: a read during a truncation would see no maintenance, "finita" (#1235).
                write_maintenance(maintenance, now - 600, now - 1, 'Comando devloop (#588)')
                out, err = proc.communicate(timeout=20)
                self.assertTrue(out.startswith(
                    "manutenzione: scaduta: la manutenzione dell'host dal "), out + err)
                self.assertIn('non è stata chiusa; devloop run e devloop pin restano fermi', out)
                # After the expiry it waits in maintenance again, until the end.
                proc = self.background(*args)
                self.until(lambda: self.in_maintenance(role), 'the wait in maintenance')
                time.sleep(1.5)
                self.assertIsNone(proc.poll())
                proc.kill()
                proc.communicate()
                # A wait launched after an end it has not seen says the end, once.
                maintenance.unlink()
                done = self.wait(*args)
                self.assertTrue(done.stdout.startswith('manutenzione: finita: '), done.stdout)
                self.prime(role)
                done = self.wait('--period', '1')
                self.assertFalse(done.stdout.startswith('manutenzione:'), done.stdout)

    def test_the_expiry_set_after_a_slow_stop_reaches_the_role(self):
        # The start came while the service was stopping ("scadenza non ancora fissata"): once
        # maintenance start writes the expiry, the role has it, once.
        now = int(time.time())
        maintenance = host_maintenance(self, self.rest, now - 5, '-', 'Comando devloop (#588)')
        done = self.wait()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.startswith("manutenzione: in corso: "), done.stdout)
        self.assertIn('scadenza non ancora fissata', done.stdout)
        proc = self.background()
        self.until(lambda: self.in_maintenance('supervisor'), 'the wait in maintenance')
        expiry = now + 7200
        write_maintenance(maintenance, now - 5, expiry, 'Comando devloop (#588)')
        out, err = proc.communicate(timeout=20)
        when = datetime.datetime.fromtimestamp(expiry, datetime.timezone.utc)
        self.assertEqual((proc.returncode, out.count('\n')), (0, 1), out + err)
        self.assertTrue(out.startswith("manutenzione: scadenza fissata: il servizio è fermo, "
                                       "l'host è in manutenzione dal "), out)
        self.assertIn(f'sezioni: Comando devloop (#588), scadenza {when:%Y-%m-%dT%H:%M:%SZ}',
                      out)
        self.assertNotIn('non ancora fissata', out)
        # Launched again, it waits in maintenance: the expiry is not said again.
        proc = self.background()
        self.until(lambda: self.in_maintenance('supervisor'), 'the wait in maintenance')
        time.sleep(1.5)
        self.assertIsNone(proc.poll())
        proc.kill()
        proc.communicate()

    def test_a_maintenance_not_of_root_is_no_maintenance(self):
        self.prime('supervisor')
        host_maintenance(self, self.rest, int(time.time()), root=False)
        self.publish(['PR #5 CI pass @abc1234'])
        done = self.wait()
        self.assertEqual(done.stdout, f'evento: {self.STAMP}PR #5 CI pass @abc1234\n',
                         done.stderr)


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleSentinelTests(WakeUpCase):
    """ops/host/role-sentinel.sh (#684), the sentinel of the supervisor at rest (#991), run as its
    user (the user of the tests) for one round (--once), on the stream of the events, the
    service and the mailbox of WakeUpCase, with STATE_DIRECTORY as systemd sets it."""

    def setUp(self):
        super().setUp()
        (self.bin / 'chmod').unlink()  # the signal of the sentinel, 644
        self.box_dir = self.tmp / 'coordination'
        self.rest = self.box_dir / 'rest'
        self.rest.mkdir()
        self.sentinel_state = self.tmp / 'sentinel-state'
        self.sentinel_state.mkdir()
        # The stream written now, so that the rests begin before its events and after the last
        # daily check: its hour half an hour from now, whose last occurrence was yesterday.
        self.STREAM_AT = int(time.time())
        written = datetime.datetime.fromtimestamp(self.STREAM_AT, datetime.timezone.utc)
        self.STAMP = written.strftime('%H:%M ')
        shutil.rmtree(self.state / 'events')
        self.stream = events.Stream(self.state, now=lambda: written)
        self.stream.open()
        # #751: both flags on, as devloop run writes them; the coordinator's does not count.
        self.stream.roles(events.ROLE_NAMES)
        self.alive()
        self.daily = time.strftime('%H:%M', time.gmtime(self.STREAM_AT + 1800))
        self.params_file = self.sentinel_params()
        # The first round makes the base of the stream: what is already there is not new.
        self.assertEqual(self.sentinel().returncode, 0)

    def sentinel_params(self, **overrides):
        values = dict(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                      AGENT_USER=FAKE_AGENT, SENTINEL_USER=ME,
                      STATE_DIR=str(self.state), REST_DAILY_CHECK=self.daily)
        values.update(overrides)
        return self.params(**values)

    def sentinel(self, **env):
        environ = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(self.sentinel_state),
                       LC_ALL='C.UTF-8')
        environ.update(env)
        environ.pop('NOTIFY_SOCKET', None)
        return subprocess.run([BASH, str(OPS / 'host/role-sentinel.sh'), '--params',
                               str(self.params_file), '--once'], capture_output=True, text=True,
                              env=environ, stdin=subprocess.DEVNULL, timeout=120)

    def at_rest(self, role, start=None):
        start = self.STREAM_AT - 60 if start is None else start
        (self.rest / role).write_text(f'{start} riposo\n')
        return start

    def woken(self):
        """The signals of the sentinel: {role: reason}. The coordinator's too, which the
        sentinel never writes since #991."""
        found = {}
        for role in ('supervisor', 'coordinator'):
            path = self.rest / f'{role}.wake'
            if path.exists():
                found[role] = path.read_text().split(' ', 1)[1].rstrip('\n')
        return found

    def test_nobody_at_rest_nobody_is_woken(self):
        self.publish(['PR #5 CI pass @abc1234'])
        (self.box / 'm.txt').write_text('x\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.assertEqual(self.mutating_calls(), [])

    def test_a_message_wakes_the_supervisor_once_per_rest(self):
        self.at_rest('supervisor')
        (self.box / '20261126T101500Z-a1b2c3.txt').write_text('x\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(),
                         {'supervisor': f'casella: 1 messaggi in {self.box}'})
        self.assertIn('sveglio il supervisor: casella:', done.stdout)
        wake = self.rest / 'supervisor.wake'
        at = int(wake.read_text().split()[0])
        self.assertLessEqual(at, int(time.time()))
        self.assertEqual(stat.S_IMODE(wake.stat().st_mode), 0o644)
        # Once per rest: the signal is not written again.
        before = wake.read_text()
        time.sleep(1.1)
        self.sentinel()
        self.assertEqual(wake.read_text(), before)
        # The role left its rest: the signal goes.
        (self.rest / 'supervisor').unlink()
        self.sentinel()
        self.assertFalse(wake.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_every_event_but_the_routine_wakes_the_supervisor(self):
        self.at_rest('supervisor')
        self.publish(['issue #316 report by brushtyler-devloop-dispatcher[bot]: ## Riepilogo',
                      'issue #76 supervisor comment by brushtyler-devloop-supervisor[bot]: x'])
        self.sentinel()
        self.assertEqual(self.woken(), {})
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': f'evento: {self.STAMP}PR #5 CI pass '
                                                      '@abc1234'})

    def test_the_coordinator_is_never_woken(self):
        # #991: the sentinel serves the supervisor only. The coordinator's flag on in the
        # stream, a state of rest it left, a message in its mailbox, its events, an error of
        # run.log, the service stopped and the work held: no signal for it, and its state stays
        # where it is; nor a line of information about it.
        (self.box_dir / 'to-coordinator').mkdir()
        self.at_rest('coordinator')
        (self.box_dir / 'to-coordinator/20261126T101500Z-a1b2c3.txt').write_text('x\n')
        self.publish(['issue #7 labels +agent:needs-operator'])
        with (self.state / 'run.log').open('a') as fh:
            fh.write('11:00:01 Traceback (most recent call last):\n')
        (self.state / 'events/hold').write_text(f'{self.STREAM_AT} coordinator queue: issue #7\n')
        self.service_state.write_text('failed\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.assertNotIn('coordinator', done.stdout + done.stderr)
        self.assertTrue((self.rest / 'coordinator').exists())
        # The supervisor at rest beside it: woken alone.
        self.at_rest('supervisor')
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(set(self.woken()), {'supervisor'})
        self.assertEqual(self.mutating_calls(), [])

    def test_a_supervisor_turned_off_is_never_woken(self):
        # #751: [roles.supervisor] taken out of the overlay. Its state of rest stays where it
        # is, and gets no signal; a line of information says so, once.
        self.stream.roles(())
        self.at_rest('supervisor')
        (self.box / 'm.txt').write_text('x\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.assertIn("informazione: il supervisor è spento (l'overlay non ha "
                      '[roles.supervisor] come tabella): la sentinella non lo sveglia finché non '
                      'torna acceso', done.stdout)
        self.assertTrue((self.rest / 'supervisor').exists())
        # Turned on again: its mailbox wakes it, as before.
        self.stream.roles(events.ROLE_NAMES)
        done = self.sentinel()
        self.assertNotIn('informazione:', done.stdout)
        self.assertEqual(self.woken(), {'supervisor': f'casella: 1 messaggi in {self.box}'})

    def test_without_the_roles_turned_on_the_sentinel_stops(self):
        # #751: the file missing, or not in its form, is an error of the installation, never
        # roles turned off: the sentinel exits with 1 (systemd restarts it, and its OnFailure=
        # tells the operator), and wakes nobody.
        self.at_rest('supervisor')
        (self.box / '20261126T101500Z-a1b2c3.txt').write_text('x\n')
        path = self.state / 'events/roles'
        for content in (None, 'coordinator=on supervisor=on\n'):
            with self.subTest(content=content):
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                done = self.sentinel()
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn(f'errore: non leggo i ruoli accesi del progetto in {path} (#751): '
                              "è un errore dell'installazione, non dei ruoli spenti", done.stderr)
                self.assertEqual(self.woken(), {})

    def test_an_event_written_before_the_rest_wakes_nobody(self):
        self.at_rest('supervisor', start=self.STREAM_AT + 100)
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(self.woken(), {})

    def test_a_stopped_service_wakes_the_supervisor_once_per_change(self):
        self.at_rest('supervisor')
        self.service_state.write_text('failed\n')
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': 'servizio: devloop è failed'})
        (self.rest / 'supervisor').unlink()
        self.sentinel()
        self.at_rest('supervisor', start=int(time.time()))
        self.sentinel()
        self.assertEqual(self.woken(), {})

    def test_the_work_held_by_devloop_run_wakes_the_supervisor_at_rest(self):
        self.at_rest('supervisor')
        (self.state / 'events/hold').write_text(
            '1764115200 supervisor held: implement #12; queue: issue #12\n')
        self.sentinel()
        self.assertEqual(self.woken(), {
            'supervisor': "lavoro: c'è lavoro con un ruolo a riposo, e devloop run non avvia un "
                          "controllo di prontezza né un'implementazione finché i ruoli non "
                          'escono dal riposo (1764115200 supervisor held: implement #12; queue: '
                          'issue #12)'})

    def test_a_rotation_during_the_read_does_not_skip_events(self):
        # #684: the reader of the sentinel, run alone, with the current segment rotated between
        # its look at the names and its open of events.log: the events of the previous segment
        # still come, and the cursor never passes them.
        script = (OPS / 'host/role-sentinel.sh').read_text()
        # Run alone with the cursor only, it reads and writes that one (#1233: the sentinel
        # writes the next one apart, and confirms it at the end of the round).
        reader = script.split('read_events() {\n    python3 -I -B - "$STREAM" '
                              '"$STATE/$CURSOR" "$STATE/$CURSOR_NEXT" <<\'EOF\'\n')[1].split(
                                  '\nEOF\n}')[0]
        code = self.tmp / 'reader.py'
        code.write_text(reader + '\n')
        cursor = self.tmp / 'reader.cursor'
        wrapper = textwrap.dedent('''\
            import builtins, os, sys
            code, directory, cursor, rotate = sys.argv[1:5]
            done = [rotate != 'rotate']
            def hooked(path, *args, **kwargs):
                name = os.path.join(directory, 'events.log')
                if not done[0] and str(path) == name:
                    done[0] = True
                    os.replace(name, name + '.1')
                    with builtins.open(name, 'w') as fh:
                        fh.write('3 2026-11-26T12:35:00Z PR #9 CI pass @abc1234\\n')
                return builtins.open(path, *args, **kwargs)
            sys.argv = ['-', directory, cursor]
            exec(compile(builtins.open(code).read(), 'reader', 'exec'),
                 {'__name__': '__main__', 'open': hooked})
            ''')

        def read(rotate=''):
            done = subprocess.run([sys.executable, '-I', '-c', wrapper, str(code),
                                   str(self.stream.dir), str(cursor), rotate],
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(done.returncode, 0, done.stderr)
            # "<numero> <ora> <HH:MM> <riga>" (#1217).
            return [line.split(' ', 3)[3] for line in done.stdout.splitlines()]
        self.publish(['issue #1 labels +agent:ready'])
        self.assertEqual(read(), [])  # the base, at the end
        self.publish(['issue #7 labels +agent:needs-operator'])
        self.assertEqual(read('rotate'), ['issue #7 labels +agent:needs-operator',
                                          'PR #9 CI pass @abc1234'])
        self.assertEqual(read(), [])
        self.assertEqual(cursor.read_text().split()[1], '3')

    def test_the_daily_check_wakes_the_supervisor_at_a_fixed_hour(self):
        # The hour of the daily check two minutes ago: a rest begun after it does not end, one
        # begun before it does.
        now = int(time.time())
        hour = time.strftime('%H:%M', time.gmtime(now - 120))
        self.params_file = self.sentinel_params(REST_DAILY_CHECK=hour)
        self.at_rest('supervisor', start=now - 30)
        self.sentinel()
        self.assertEqual(self.woken(), {})
        self.at_rest('supervisor', start=now - 3600)
        self.sentinel()
        self.assertEqual(self.woken(),
                         {'supervisor': f'controllo giornaliero delle {hour} UTC'})
        # Without the daily summary too: the sentinel reads nothing of it.
        self.assertNotIn('report', (OPS / 'host/role-sentinel.sh').read_text().split(
            'daily_check() {')[1].split('\n}\n')[0])

    def test_another_user_no_state_directory_and_a_wrong_hour_are_errors(self):
        self.params_file = self.sentinel_params(SENTINEL_USER=FAKE_SENTINEL)
        done = self.sentinel()
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'va eseguito come {FAKE_SENTINEL}', done.stderr)
        self.params_file = self.sentinel_params()
        done = self.sentinel(STATE_DIRECTORY=str(self.tmp / 'missing'))
        self.assertEqual(done.returncode, 1)
        self.assertIn('manca STATE_DIRECTORY', done.stderr)
        self.params_file = self.sentinel_params(REST_DAILY_CHECK='24:00')
        done = self.sentinel()
        self.assertEqual(done.returncode, 1)
        self.assertIn("REST_DAILY_CHECK è un'ora UTC HH:MM", done.stderr)

    def test_the_unit_has_a_watchdog_restarts_and_notifies_the_operator(self):
        unit = (OPS / 'host/devloop-role-sentinel@.service').read_text()
        for line in ('Type=notify', 'NotifyAccess=all', 'WatchdogSec=120', 'Restart=on-failure',
                     'OnFailure=devloop-role-sentinel-failed@%i.service', 'NoNewPrivileges=yes',
                     'ProtectSystem=strict', 'ProtectHome=read-only'):
            self.assertIn(f'\n{line}\n', unit)
        failed = render('host/devloop-role-sentinel-failed@.service',
                        {'DEVLOOP_COMMAND': '/usr/local/bin/devloop'})
        self.assertIn('ExecStart=/usr/local/bin/devloop --project %i notify --sentinel-failed %i\n',
                      failed)
        dropin = render('host/role-sentinel-project.conf', {
            'REPO': 'brushtyler/devloop', 'SENTINEL_USER': 'role-sentinel',
            'COORDINATION_DIR': '/var/lib/devloop-coordination',
            'WATCHDOG_OPS_DIR': '/usr/local/lib/devloop-role-watchdog'})
        self.assertIn('User=role-sentinel\n', dropin)
        # Its only write: the signal of the wake-up in rest/.
        self.assertIn('ReadWritePaths=/var/lib/devloop-coordination/rest\n', dropin)
        self.assertIn('ExecStart=/usr/bin/bash /usr/local/lib/devloop-role-watchdog/host/'
                      'role-sentinel.sh --params /usr/local/lib/devloop-role-watchdog/params.env\n',
                      dropin)
        # A sign of life at every round, to systemd.
        script = (OPS / 'host/role-sentinel.sh').read_text()
        self.assertIn('    notify WATCHDOG=1\n    round\n', script)

    # The pause of the operator (#685) -----------------------------------------------------

    def test_in_pause_only_a_message_or_an_alarm_wakes_the_supervisor(self):
        # A rest that began before the last daily check: out of the pause, it would wake it.
        old = self.STREAM_AT - 3 * 86400
        self.at_rest('supervisor', start=old)
        operator_pause(self, self.rest, self.STREAM_AT - 120)
        # Neither the events, nor the service stopped by the operator, nor the work held.
        self.publish(['PR #5 CI pass @abc1234', 'PR #12 labels +agent:needs-operator'])
        self.service_state.write_text('inactive\n')
        (self.state / 'events/hold').write_text(
            '1764115200 supervisor held: implement #12; queue: issue #12\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        # A message wakes it.
        (self.box / 'm.txt').write_text('x\n')
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': f'casella: 1 messaggi in {self.box}'})

    def test_in_pause_the_service_active_again_is_an_alarm(self):
        self.at_rest('supervisor')
        operator_pause(self, self.rest, self.STREAM_AT - 120)
        self.service_state.write_text('inactive\n')
        self.sentinel()
        self.assertEqual(self.woken(), {})
        # Started by someone else than the operator's resume.
        self.service_state.write_text('active\n')
        self.sentinel()
        woken = self.woken()
        self.assertEqual(set(woken), {'supervisor'})
        self.assertTrue(woken['supervisor'].startswith(
            'allarme: devloop è di nuovo attivo durante la pausa dell\'operatore'),
            woken['supervisor'])

    def test_a_pause_not_of_root_changes_nothing(self):
        # A role cannot open the pause: its file leaves the sentinel as at rest.
        self.at_rest('supervisor')
        operator_pause(self, self.rest, self.STREAM_AT - 120, root=False)
        self.publish(['PR #5 CI pass @abc1234'])
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': f'evento: {self.STAMP}PR #5 CI pass @abc1234'})

    def test_with_the_roles_off_no_signal_is_written(self):
        # #748: the sessions of the roles are closed; the messages stay in the mailboxes until
        # the resume, and the alarms of the pause wake nobody.
        start = self.STREAM_AT - 120
        (self.rest / 'supervisor').write_text(f'{start} pausa\n')
        roles_off(self, self.rest, start, roles='supervisor')
        (self.box / 'm.txt').write_text('x\n')
        self.service_state.write_text('inactive\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.service_state.write_text('active\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.assertNotIn('sveglio', done.stdout)
        # The pause alone, as before #748: a message wakes the supervisor.
        (self.rest / 'roles-off').unlink()
        self.sentinel()
        self.assertEqual(set(self.woken()), {'supervisor'})
        # A roles off not of root is no such state.
        (self.rest / 'supervisor.wake').unlink()
        roles_off(self, self.rest, start, roles='supervisor', root=False)
        self.sentinel()
        self.assertEqual(set(self.woken()), {'supervisor'})

    def test_in_maintenance_only_a_message_wakes_the_supervisor(self):
        # #705: neither the events, the service stopped, the work held nor the daily check.
        old = self.STREAM_AT - 3 * 86400
        self.at_rest('supervisor', start=old)
        host_maintenance(self, self.rest, self.STREAM_AT - 120)
        self.publish(['PR #5 CI pass @abc1234', 'PR #12 labels +agent:needs-operator'])
        self.service_state.write_text('inactive\n')
        (self.state / 'events/hold').write_text(
            '1764115200 supervisor held: implement #12; queue: issue #12\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.woken(), {})
        self.service_state.write_text('active\n')
        self.sentinel()
        self.assertEqual(self.woken(), {})
        (self.box / 'm.txt').write_text('x\n')
        self.sentinel()
        self.assertEqual(self.woken(), {'supervisor': f'casella: 1 messaggi in {self.box}'})
