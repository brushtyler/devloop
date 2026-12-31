"""ops/host/role-watchdog.sh (#1028, split from tests/test_ops.py, #977): the watchdog of the
supervisor (#602), its notices to the operator and to the mailbox of the supervisor with the alarm
of devloop-role-watchdog-notify@.service (#744), the rest, the pause, the roles off and the
maintenance of the operator, the flags of the roles turned on that
the setup publishes (#751) and the instances of two projects of the same host.

The scripts run here as the user of the tests on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``systemctl``, …), and the tests check
what ran. The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import os
import shlex
import shutil
import stat
import subprocess
import time
import unittest

from helpers.ops import (BASH, FAKE_AGENT, FAKE_COORDINATOR, FAKE_DEVLOOP, FAKE_SUPERVISOR,
                         GROUP, ME, OPS, STAT, OpsTestCase,
                         host_maintenance, operator_pause, operator_stop, render, roles_off)


@unittest.skipIf(BASH is None, 'bash is not installed')
class RoleWatchdogTests(OpsTestCase):
    """ops/host/role-watchdog.sh (#602), run as the watchdog of the project (the user of the
    tests) on a mailbox under the temporary directory, with STATE_DIRECTORY as systemd sets it.
    Since #967 it watches the supervisor alone: the coordinator is retired (ADR 0013, step 5)."""

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_AGENT))
        # The messages are the watchdog's files, 640.
        (self.bin / 'chmod').unlink()
        self.projects = {}

    def project(self, name):
        """A project on the host: its mailbox, its state of the watchdog and its parameters."""
        box = self.tmp / f'coordination-{name}'
        for sub in ('heartbeat', 'to-coordinator/done', 'to-supervisor/done', 'to-operator/done',
                    'rest'):
            (box / sub).mkdir(parents=True)
        state = self.tmp / f'watchdog-state/{name}'
        state.mkdir(parents=True)
        # The state_dir of devloop of the project, with the stream of the events (#684: the
        # work held by devloop run).
        (self.tmp / f'state-{name}/events').mkdir(parents=True)
        # #751: the roles turned on, as devloop run writes them since the coordinator is retired
        # (#938): the supervisor alone.
        self.turn_on(name, 'supervisor')
        params = self.params(PROJECT=name, REPO=f'brushtyler/{name}',
                             DEVLOOP_USER=f'{FAKE_DEVLOOP}-{name}', AGENT_USER=FAKE_AGENT,
                             SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             WATCHDOG_USER=ME, COORDINATION_DIR=str(box),
                             STATE_DIR=str(self.tmp / f'state-{name}'),
                             SUPERVISOR_KEY_DIR=str(self.tmp / f'keys-{name}'))
        shutil.move(params, self.tmp / f'params-{name}.env')
        self.projects[name] = (box, state, self.tmp / f'params-{name}.env')
        return box

    def turn_on(self, name, *roles):
        """The roles turned on of the project (#751), in its stream of the events; None: no
        file."""
        path = self.tmp / f'state-{name}/events/roles'
        if roles == (None,):
            path.unlink()
            return
        path.write_text(' '.join(f'{role}={"on" if role in roles else "off"}'
                                 for role in ('supervisor', 'coordinator')) + '\n')

    def beat(self, name, role, age, period=3600):
        box = self.projects[name][0]
        (box / 'heartbeat' / role).write_text(f'{int(time.time()) - age} {period}\n')

    def watchdog(self, name, mode=None):
        box, state, params = self.projects[name]
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(state), LC_ALL='C.UTF-8')
        env.pop('DEVLOOP_WATCHDOG_MODE', None)
        if mode:
            env['DEVLOOP_WATCHDOG_MODE'] = mode
        return subprocess.run([BASH, str(OPS / 'host/role-watchdog.sh'), '--params', str(params)],
                              capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                              timeout=120)

    def messages(self, name, box):
        """The messages published in a box of the project: their text, in order of name."""
        directory = self.projects[name][0] / box
        return [p.read_text() for p in sorted(directory.iterdir())
                if p.is_file() and not p.name.startswith('.')]

    def operator_alarm(self, name):
        """The notice to the operator the watchdog leaves for devloop notify (#744), its
        STATE_DIRECTORY/operator: ``(since, text)``, or None without it."""
        path = self.projects[name][1] / 'operator'
        if not path.exists():
            return None
        since, text = path.read_text().rstrip('\n').split(' ', 1)
        return int(since), text

    def alarm(self, name, notify=True, delivered=True, interval=None):
        """devloop-role-watchdog-notify@<name>.service (#744): the devloop command of the host,
        as root, with ``watchdog alarm`` on the state of the watchdog of ``name``, and the overlay
        of the project with ``[notify]`` when ``notify`` (``True`` or ``'telegram'``, or
        ``'mailbox'``, #1050, or ``'broken'``, a TOML that does not parse), with its
        ``interval`` when given (#1171). Its fakes come first in its PATH: ``id -u`` says root, ``stat``
        shows the directory of the projects as root's, ``sudo`` records its arguments, runs
        nothing and exits with 0, or with 1 when not ``delivered``; ``runuser`` records its
        arguments and runs the command as the user of the tests (the watchdog), with the fakes of
        the watchdog. The result, and the arguments of sudo (None if it did not run); those of
        runuser in ``self.runuser_args``."""
        root = self.tmp / 'bin-alarm'
        projects = self.tmp / 'alarm-projects'
        record = self.tmp / 'alarm-sudo'
        runuser = self.tmp / 'alarm-runuser'
        outcome = self.tmp / 'alarm-sudo-exit'
        if not root.exists():
            root.mkdir()
            projects.mkdir()
            projects.chmod(0o755)
            quoted = shlex.quote(str(projects))
            watchdog_path = f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}'
            shims = {
                'id': '[ "$1" = -u ] && echo 0',
                'stat': f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {quoted}|{quoted}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
exec {shlex.quote(STAT)} "$@"''',
                'sudo': f'printf "%s\\0" "$@" > {shlex.quote(str(record))}\n'
                        f'exit "$(cat {shlex.quote(str(outcome))})"',
                'runuser': f'printf "%s\\0" "$@" > {shlex.quote(str(runuser))}\n'
                           '[ "$1" = -u ] && [ "$3" = -- ] || exit 9\nshift 3\n'
                           f'PATH={shlex.quote(watchdog_path)} '
                           f'OPS_TEST_CALLS={shlex.quote(str(self.calls))} exec "$@"',
            }
            for shim, body in shims.items():
                (root / shim).write_text(f'#!/bin/sh\n{body}\n')
                (root / shim).chmod(0o755)
        outcome.write_text('0\n' if delivered else '1\n')
        clone = self.tmp / f'clone-{name}'
        clone.mkdir(exist_ok=True)
        # The root copy of the watchdog of the project (WATCHDOG_OPS_DIR), with its parameters:
        # the fallback of #1050 runs role-watchdog.sh from there.
        copy = projects / f'watchdog-ops-{name}'
        (copy / 'host').mkdir(parents=True, exist_ok=True)
        for source, target in ((OPS / 'lib.sh', copy / 'lib.sh'),
                               (OPS / 'host/role-watchdog.sh', copy / 'host/role-watchdog.sh'),
                               (self.projects[name][2], copy / 'params.env')):
            target.write_bytes(source.read_bytes())
            target.chmod(0o644)
        params = projects / f'params-{name}.env'
        params.write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': f'devloop-{name}', 'DEVLOOP_CLONE': str(clone),
            'DEVLOOP_PATH': '/usr/bin:/bin', 'LAUNCHER_CMD': f'/usr/bin/python3 {clone}/launcher',
            'SERVICE_NAME': f'devloop@{name}', 'COORDINATION_DIR': str(self.projects[name][0]),
            'STATE_PATH': str(self.tmp / f'state-{name}'), 'MAINTENANCE_TIMEOUT': '7200',
            'MAINTENANCE_ACK_TIMEOUT': '300', 'WATCHDOG_OPS_DIR': str(copy)}))
        params.chmod(0o644)
        if notify == 'mailbox':
            overlay = ('[notify]\nbackend = "mailbox"\n'
                       'mailbox = "/nonexistent/copy/host/mailbox.sh"\n')
        elif notify == 'broken':
            overlay = '[notify\n'
        elif notify:
            overlay = ('[notify]\nbackend = "telegram"\nchat_id = "12345"\n'
                       'token_file = "/nonexistent/notify-token"\n')
        else:
            overlay = 'language = "it"\n'
        if interval is not None:
            overlay += f'interval = {interval}\n'
        (self.tmp / f'state-{name}/config.local.toml').write_text(overlay)
        command = self.tmp / 'devloop-alarm'
        command.write_text(render('host/devloop-command', {'DEVLOOP_PROJECTS_DIR': str(projects)}))
        record.unlink(missing_ok=True)
        runuser.unlink(missing_ok=True)
        env = dict(os.environ, PATH=f'{root}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   LC_ALL='C.UTF-8')
        done = subprocess.run([BASH, str(command), '--project', name, 'watchdog', 'alarm',
                               str(self.projects[name][1])], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=60, cwd=self.tmp)
        args = record.read_text().split('\0')[:-1] if record.exists() else None
        self.runuser_args = runuser.read_text().split('\0')[:-1] if runuser.exists() else None
        return done, args

    def notify_backend(self, name, backend):
        """The backend of [notify] in the stream of the events of the project (#1050), as
        devloop run writes it at its start; None: no file (a pinned copy before #1050)."""
        path = self.tmp / f'state-{name}/events/notify'
        if backend is None:
            path.unlink(missing_ok=True)
        else:
            path.write_text(f'{backend}\n')

    def assert_notified(self, name, since, text):
        """``alarm`` passes the notice of the watchdog to devloop notify, with its key, as the
        devloop user of the project; without [notify], it says that the notice is only in
        to-operator/ and in the journal, and runs nothing."""
        clone = self.tmp / f'clone-{name}'
        done, args = self.alarm(name)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(args, ['-u', f'devloop-{name}', '-H', '--', '/usr/bin/env',
                                'PATH=/usr/bin:/bin', 'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                                f'{clone}/launcher', 'notify', '--key',
                                f'roles-stopped:{name}:{since}', text])
        done, args = self.alarm(name, notify=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIsNone(args)
        self.assertIn("l'overlay non ha [notify], l'avviso è solo in to-operator/ della casella "
                      'e nel journal del watchdog', done.stdout)

    def test_fresh_heartbeats_give_no_alert(self):
        self.project('alpha')
        self.beat('alpha', 'supervisor', 60)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('progetto alpha (brushtyler/alpha): supervisore ok (battito di 1 minuti '
                      'fa)\n', done.stdout)
        self.assertIn('stato invariato: nessun avviso nuovo', done.stdout)
        self.assertNotIn('coordinatore', done.stdout)
        for box in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', box), [], box)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual(self.mutating_calls(), [])
        # The unit of the notice (#744), after the check: nothing to send, in silence.
        done, args = self.alarm('alpha')
        self.assertEqual((done.returncode, done.stdout, args), (0, '', None), done.stderr)

    def test_a_stopped_supervisor_is_told_to_the_operator_and_in_its_mailbox_once(self):
        # #967: with the coordinator retired nobody else handles a stopped supervisor: the
        # notice goes to the operator (#744: in to-operator/, in the journal, for devloop
        # notify), and the message in to-supervisor/, for when it starts again; nothing in
        # to-coordinator/.
        self.project('alpha')
        self.beat('alpha', 'supervisor', 7300)  # more than two periods of an hour
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1)
        text = notices[0].rstrip('\n')
        self.assertTrue(text.startswith('watchdog dei ruoli, progetto alpha (brushtyler/alpha): '
                                        'il supervisore è fermo (ultimo battito '), text)
        self.assertTrue(text.endswith(', più di due periodi di 3600s).'), text)
        self.assertNotIn('coordinatore', done.stdout)
        alerts = [line for line in done.stdout.splitlines()
                  if line.startswith("avviso all'operatore:")]
        self.assertEqual(alerts, [f"avviso all'operatore: {text} (in to-operator/ e nel journal; "
                                  "con [notify] dell'overlay anche con devloop notify, dall'unità "
                                  'devloop-role-watchdog-notify@alpha)'])
        # The message to the supervisor: the same text, with its runbook.
        self.assertEqual(self.messages('alpha', 'to-supervisor'),
                         [f'{text} Vedere il runbook, "Stopped roles".\n'])
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        name = next(p for p in (self.projects['alpha'][0] / 'to-supervisor').iterdir()
                    if p.is_file())
        self.assertRegex(name.name, r'^\d{8}T\d{6}Z-watchdog-[A-Za-z0-9]{6}\.txt$')
        self.assertEqual(stat.S_IMODE(name.stat().st_mode), 0o640)
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assertLessEqual(abs(since - time.time()), 60)
        self.assert_notified('alpha', since, text)
        # The same state: no new message, the same notice, and the same key, which devloop
        # notify repeats once per interval of [notify] while the supervisor stays stopped.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.assertEqual(self.operator_alarm('alpha'), (since, text))
        self.assert_notified('alpha', since, text)
        # Its own period: a supervisor that waits four hours is not stopped after two. Back:
        # the notice is gone, nothing more to send.
        self.beat('alpha', 'supervisor', 7300, period=14400)
        done = self.watchdog('alpha')
        self.assertIn('progetto alpha (brushtyler/alpha): il supervisore non è più fermo né in '
                      'anomalia', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        done, args = self.alarm('alpha')
        self.assertEqual((done.returncode, done.stdout, args), (0, '', None), done.stderr)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])

    def test_a_change_of_the_state_of_the_supervisor_is_a_new_notice(self):
        # #744: deduplicated while the state stays, with the same key; a change of state (here
        # from stopped to at rest with an anomaly) is a new notice, with a new key, sent at once.
        self.sentinel_state('active')
        self.project('alpha')
        self.assertEqual(self.watchdog('alpha').returncode, 0)  # no heartbeat: stopped
        text = self.messages('alpha', 'to-operator')[0].rstrip('\n')
        self.assertIn('il supervisore è fermo (nessun battito in ', text)
        (self.projects['alpha'][1] / 'operator').write_text(f'12345 {text}\n')
        self.assertIn('stato invariato', self.watchdog('alpha').stdout)
        self.assertEqual(self.operator_alarm('alpha'), (12345, text))
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.at_rest('alpha', 'supervisor', lock=False)
        done = self.watchdog('alpha')
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      '(brushtyler/alpha): il supervisore è a riposo dal ', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 2)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)
        since, alarm = self.operator_alarm('alpha')
        self.assertNotEqual(since, 12345)
        self.assertIn('il lock', alarm)
        self.assert_notified('alpha', since, alarm)

    def test_a_state_saved_before_the_retirement_of_the_coordinator(self):
        # #967: the state saved by a watchdog that still watched the coordinator. Its key of the
        # coordinator is no alarm any more: the notice of a stopped coordinator ends, and is not
        # repeated, nor does a new one start.
        self.project('coo')
        state = self.projects['coo'][1]
        self.beat('coo', 'supervisor', 0)
        (state / 'last').write_text('supervisor=ok coordinator=fermo\n')
        (state / 'operator').write_text('12345 watchdog dei ruoli, progetto coo (brushtyler/coo): '
                                        'il coordinatore è fermo (nessun battito).\n')
        done = self.watchdog('coo')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertNotIn('coordinatore', done.stdout)
        for box in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('coo', box), [], box)
        self.assertIsNone(self.operator_alarm('coo'))
        self.assertEqual((state / 'last').read_text(), 'supervisor=ok\n')
        self.assertIn('stato invariato', self.watchdog('coo').stdout)
        # #744, R1-2, and #967: a supervisor already stopped, which the watchdog of before told
        # only to the coordinator, or before #744 to nobody. The notice to the operator has never
        # been in to-operator/: the first check writes it there, once, and leaves it for devloop
        # notify; nothing in the mailboxes of the roles, deduplicated as before.
        for old in ('supervisor=fermo coordinator=ok', 'supervisor=fermo coordinator=fermo'):
            with self.subTest(old=old):
                name = 'one' if old.endswith('=ok') else 'both'
                box = self.project(name)
                (self.projects[name][1] / 'last').write_text(f'{old}\n')
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(self.messages(name, 'to-supervisor'), [])
                self.assertEqual(self.messages(name, 'to-coordinator'), [])
                notices = self.messages(name, 'to-operator')
                self.assertEqual(len(notices), 1)
                text = notices[0].rstrip('\n')
                self.assertTrue(text.startswith(f'watchdog dei ruoli, progetto {name} '
                                                f'(brushtyler/{name}): il supervisore è fermo '
                                                '(nessun battito in '), text)
                self.assertEqual(len([line for line in done.stdout.splitlines()
                                      if line.startswith("avviso all'operatore:")]), 1)
                since, alarm = self.operator_alarm(name)
                self.assertEqual(alarm, text)
                self.assert_notified(name, since, text)
                # Then deduplicated as usual: nothing new in to-operator/, the same key.
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn('stato invariato', done.stdout)
                self.assertNotIn("avviso all'operatore", done.stdout)
                self.assertEqual(len(self.messages(name, 'to-operator')), 1)
                self.assertEqual(self.operator_alarm(name), (since, text))
                self.assertFalse(any((box / 'to-operator').glob('.*')))

    def test_a_notice_to_the_operator_it_cannot_write_fails_the_check(self):
        # Without its ACL on to-operator/ (#744) the check fails, its OnFailure= says so in the
        # mailbox of the supervisor, and the state is not saved: the next check tries again.
        box = self.project('alpha')
        shutil.rmtree(box / 'to-operator')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'errore: non scrivo in {box}/to-operator', done.stderr)
        self.assertFalse((self.projects['alpha'][1] / 'last').exists())
        self.assertIsNone(self.operator_alarm('alpha'))

    def test_a_failed_check_is_told_once_in_the_mailbox_of_the_supervisor(self):
        self.project('alpha')
        state = self.projects['alpha'][1]
        # The roles turned on, as the last check that read them saved them (#751).
        self.beat('alpha', 'supervisor', 0)
        self.assertEqual(self.watchdog('alpha').returncode, 0)
        self.assertEqual((state / 'roles').read_text(), 'supervisor\n')
        for _ in range(2):
            done = self.watchdog('alpha', mode='failed')
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        sent = self.messages('alpha', 'to-supervisor')
        self.assertEqual(len(sent), 1)
        self.assertIn('progetto alpha (brushtyler/alpha): il controllo dei battiti è fallito',
                      sent[0])
        self.assertIn('journalctl -u devloop-role-watchdog@alpha.service', sent[0])
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        # A check that succeeds clears it: the next failure is told again.
        self.assertEqual(self.watchdog('alpha').returncode, 0)
        self.watchdog('alpha', mode='failed')
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)
        # #967: the roles saved by a watchdog of before. The coordinator does not count: with the
        # supervisor the failure goes to its mailbox, without it to the operator.
        for saved, box in (('supervisor coordinator', 'to-supervisor'),
                           ('coordinator', 'to-operator')):
            with self.subTest(saved=saved):
                (state / 'roles').write_text(f'{saved}\n')
                (state / 'failed').unlink(missing_ok=True)
                before = len(self.messages('alpha', box))
                done = self.watchdog('alpha', mode='failed')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(len(self.messages('alpha', box)), before + 1)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])

    def test_the_coordinator_is_not_watched_even_turned_on_in_the_roles(self):
        # #967: the coordinator is retired. A file of the roles turned on that still says it on
        # (written before #938), its old heartbeat, its rest and its stop by the operator: the
        # watchdog reads none of them and writes nothing to it; only the supervisor counts.
        box = self.project('alpha')
        now = int(time.time())
        self.turn_on('alpha', 'supervisor', 'coordinator')
        self.beat('alpha', 'supervisor', 60)
        self.beat('alpha', 'coordinator', 90000)
        (box / 'rest/coordinator').write_text(f'{now - 86400} riposo\n')
        operator_stop(self, box / 'rest', 'coordinator', now - 60)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('progetto alpha (brushtyler/alpha): supervisore ok (battito di 1 minuti '
                      'fa)\n', done.stdout)
        self.assertNotIn('coordinatore', done.stdout)
        for name in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', name), [], name)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertTrue((box / 'rest/coordinator').exists())
        # The supervisor stopped: told to the operator and in its own mailbox only.
        self.beat('alpha', 'supervisor', 7300)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('coordinatore', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        # Its failure as well: not in to-coordinator/.
        self.watchdog('alpha', mode='failed')
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])

    def test_a_supervisor_turned_off_is_not_watched(self):
        # #751: [roles.supervisor] taken out of the overlay. The supervisor, stopped before, with
        # a state of rest it left, is neither stopped nor at rest: the notice to the operator
        # ends, no message, a line of information in the journal once.
        box = self.project('alpha')
        self.assertEqual(self.watchdog('alpha').returncode, 0)  # no heartbeat: stopped
        self.assertIsNotNone(self.operator_alarm('alpha'))
        self.turn_on('alpha')
        (box / 'rest/supervisor').write_text(f'{int(time.time()) - 86400} riposo\n')
        info = ("informazione: progetto alpha (brushtyler/alpha): il supervisore è spento "
                "(l'overlay non ha [roles.supervisor] come tabella): il watchdog non lo controlla "
                'e non gli scrive finché non torna acceso\n')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(info, done.stdout)
        self.assertNotIn('non è più fermo', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        self.assertEqual((self.projects['alpha'][1] / 'last').read_text(), 'supervisor=spento\n')
        done = self.watchdog('alpha')
        self.assertIn('stato invariato: nessun avviso nuovo', done.stdout)
        self.assertNotIn('informazione:', done.stdout)
        # Its failure goes to the operator: no role turned on reads it.
        self.watchdog('alpha', mode='failed')
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 2)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        # Turned on again, without a heartbeat: stopped, as before.
        (box / 'rest/supervisor').unlink()
        self.turn_on('alpha', 'supervisor')
        done = self.watchdog('alpha')
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      '(brushtyler/alpha): il supervisore è fermo (nessun battito in ', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 3)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 2)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])

    def test_a_supervisor_stopped_by_the_operator_is_stopped_with_its_cause(self):
        # #753: devloop role stop leaves the configuration as it is: the supervisor is still
        # expected, so it is stopped and told to the operator; the notice says it was the
        # operator, with the time and the author.
        box = self.project('alpha')
        now = int(time.time())
        self.beat('alpha', 'supervisor', 7300)
        operator_stop(self, box / 'rest', 'supervisor', now - 60)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        when = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 60))
        cause = (f"il supervisore è fermo (fermato dall'operatore con devloop role stop alle "
                 f"{when} (operatore), non caduto; lo riavvia l'operatore con devloop role start)")
        [sent] = self.messages('alpha', 'to-supervisor')
        self.assertIn(cause, sent)
        self.assertIn(cause, self.messages('alpha', 'to-operator')[0])
        self.assertIn(cause, self.operator_alarm('alpha')[1])
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        # A stop older than the latest beat (the role started again by hand) is no cause: the
        # role is stopped as one that fell.
        operator_stop(self, box / 'rest', 'supervisor', now - 8000)
        done = self.watchdog('alpha')
        self.assertIn('supervisore fermo (ultimo battito', done.stdout)
        self.assertNotIn("fermato dall'operatore", done.stdout)
        # A file that is not root's is no stop of the operator.
        self.shim('stat', f'exec {shlex.quote(STAT)} "$@"')
        (box / 'rest/supervisor.stopped').write_text(f'{now} fermato operatore\n')
        done = self.watchdog('alpha')
        self.assertNotIn("fermato dall'operatore", done.stdout)

    # The wakes delivered to the roles (#1003) -----------------------------------------------

    def delivered(self, name, role, age):
        """The wake delivered to ``role`` of project ``name`` ``age`` seconds ago, not answered
        yet, as role-wait.sh records it."""
        box = self.projects[name][0]
        (box / 'heartbeat' / f'{role}.delivered').write_text(f'{int(time.time()) - age}\n')

    def test_a_delivered_wake_without_a_heartbeat_after_it_is_an_anomaly(self):
        # #1003: on 2026-12-10 the supervisor stayed for about 7 hours on an interactive question
        # of its CLI after a wake, while the watchdog said ok: its heartbeat, with a period of
        # four hours, was not older than two periods. A wake delivered and not answered for more
        # than 900 seconds is an anomaly, whatever the period, told to the operator once.
        self.project('alpha')
        self.beat('alpha', 'supervisor', 1200, period=14400)
        self.delivered('alpha', 'supervisor', 1000)
        at = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(int(time.time()) - 1000))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1, done.stdout)
        text = notices[0].rstrip('\n')
        self.assertEqual(text, 'watchdog dei ruoli, progetto alpha (brushtyler/alpha): il '
                               f'supervisore è senza risposta alla sveglia consegnata alle {at}: '
                               "da più di 900s non l'ha rilanciata né ha ripreso i battiti, per "
                               'esempio fermo su una domanda interattiva della CLI.')
        self.assertIn(f"avviso all'operatore: {text} (in to-operator/", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-supervisor'),
                         [f'{text} Vedere il runbook, "Stopped roles".\n'])
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assert_notified('alpha', since, text)
        # Not repeated while it stays, not even when the heartbeat gets older than two periods.
        self.assertIn('stato invariato', self.watchdog('alpha').stdout)
        self.beat('alpha', 'supervisor', 30000, period=14400)
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        self.assertEqual(self.operator_alarm('alpha'), (since, text))
        # Answered: role-wait.sh launched again took the record away and beat.
        (self.projects['alpha'][0] / 'heartbeat/supervisor.delivered').unlink()
        self.beat('alpha', 'supervisor', 0, period=14400)
        done = self.watchdog('alpha')
        self.assertIn('il supervisore non è più fermo né in anomalia', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        # A wake delivered less than 900 seconds ago is a turn in progress: ok.
        self.delivered('alpha', 'supervisor', 800)
        done = self.watchdog('alpha')
        self.assertIn('supervisore ok (battito di 0 minuti fa)\n', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))
        # Stopped by the operator in the middle of a turn: the cause is the operator (#753).
        self.beat('alpha', 'supervisor', 1200, period=14400)
        self.delivered('alpha', 'supervisor', 1000)
        operator_stop(self, self.projects['alpha'][0] / 'rest', 'supervisor',
                      int(time.time()) - 60)
        done = self.watchdog('alpha')
        self.assertIn("il supervisore è fermo (fermato dall'operatore con devloop role stop",
                      done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_message_waiting_in_the_mailbox_of_a_normal_wait_is_an_anomaly(self):
        # #1003: the wake-up reads the mailbox every second; a message there for more than 900
        # seconds, with a valid heartbeat, means it does not run.
        box = self.project('alpha')
        self.beat('alpha', 'supervisor', 1200, period=14400)
        now = int(time.time())
        message = box / 'to-supervisor/20261210T090000Z-a1b2c3.txt'
        message.write_text('x\n')
        os.utime(message, (now - 800, now - 800))
        done = self.watchdog('alpha')
        self.assertIn('supervisore ok (battito di 20 minuti fa)\n', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        os.utime(message, (now - 1000, now - 1000))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        [notice] = self.messages('alpha', 'to-operator')
        self.assertEqual(notice, 'watchdog dei ruoli, progetto alpha (brushtyler/alpha): il '
                                 'supervisore è attivo (battito di 20 minuti fa), ma un messaggio '
                                 'aspetta in to-supervisor/ da 16 minuti, più di 900s: la sua '
                                 'sveglia non gira.\n')
        self.assertIsNotNone(self.operator_alarm('alpha'))
        self.assertIn('stato invariato', self.watchdog('alpha').stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)

    def test_a_role_at_rest_without_a_pending_wake_stays_at_rest(self):
        # #1003: at rest a role does not beat; without a wake delivered and not answered it is
        # at rest, as before, whatever the age of its heartbeat.
        self.sentinel_state('active')
        self.project('alpha')
        self.beat('alpha', 'supervisor', 90000)
        start = self.at_rest('alpha', 'supervisor')
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'supervisore riposo (a riposo dal {since}, coda vuota)\n', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNone(self.operator_alarm('alpha'))

    def test_roles_off_pause_and_maintenance_stay_as_before_with_a_pending_wake(self):
        # #1003: a wake delivered and not answered (the session closed in the middle of a turn)
        # changes neither the roles off, nor the wait in pause or in maintenance, with their own
        # checks.
        self.sentinel_state('active')
        now = int(time.time())
        box = self.project('off')
        self.beat('off', 'supervisor', 5000)
        self.delivered('off', 'supervisor', 4000)
        roles_off(self, box / 'rest', now - 3600, roles='supervisor')
        done = self.watchdog('off')
        self.assertIn("supervisore spento (spento per ordine dell'operatore dal ", done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        box = self.project('pause')
        operator_pause(self, box / 'rest', now - 600)
        self.delivered('pause', 'supervisor', 4000)
        self.at_rest('pause', 'supervisor', start=now - 500)
        (box / 'rest/supervisor').write_text(f'{now - 500} pausa\n')
        done = self.watchdog('pause')
        self.assertIn("supervisore pausa (in pausa per ordine dell'operatore dal ", done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        box = self.project('maint')
        host_maintenance(self, box / 'rest', now - 600, now + 6600, 'Il watchdog (#1003)')
        self.delivered('maint', 'supervisor', 4000)
        self.at_rest('maint', 'supervisor')
        (box / 'rest/supervisor').write_text(f'{now - 500} manutenzione\n')
        done = self.watchdog('maint')
        self.assertIn('supervisore manutenzione (in manutenzione dal ', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for name in ('off', 'pause', 'maint'):
            self.assertEqual(self.messages(name, 'to-operator'), [], name)
            self.assertIsNone(self.operator_alarm(name), name)

    def test_the_setup_publishes_the_roles_turned_on(self):
        # #751: ensure_role_flags, which setup-supervisor.sh and setup-coordinator.sh run with the
        # watchdog, writes the two flags of the overlay in the stream, as devloop run writes them,
        # atomically, 640, of the devloop user; again only when the overlay changed. An overlay
        # it cannot read is a warning, and the file stays as it is.
        state = self.tmp / 'state'
        (state / 'events').mkdir(parents=True)
        overlay = state / 'config.local.toml'
        overlay.write_text('[roles.supervisor]\nname = "claude-supervisor"\n'
                           '[apps.coordinator]\napp_id = 7\n')

        def publish():
            run = (f'. {shlex.quote(str(OPS / "lib.sh"))}; DRY_RUN=0; WARNINGS=0; '
                   f'STATE_PATH={shlex.quote(str(state))}; DEVLOOP_USER={ME}; '
                   'ensure_role_flags; echo "warnings=$WARNINGS"')
            done = subprocess.run([BASH, '-c', run], capture_output=True, text=True,
                                  env=dict(os.environ, LC_ALL='C.UTF-8'),
                                  stdin=subprocess.DEVNULL, timeout=60)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            return done.stdout

        flags = state / 'events/roles'
        out = publish()
        self.assertIn(f'  + i ruoli accesi in {flags}: supervisor=on coordinator=off\n', out)
        self.assertEqual(flags.read_text(), 'supervisor=on coordinator=off\n')
        self.assertEqual(stat.S_IMODE(flags.stat().st_mode), 0o640)
        self.assertEqual([p.name for p in (state / 'events').iterdir()], ['roles'])
        self.assertIn("  ok: i ruoli accesi in", publish())
        overlay.write_text(overlay.read_text() + '[roles.coordinator]\nname = "x"\n')
        publish()
        self.assertEqual(flags.read_text(), 'supervisor=on coordinator=on\n')
        overlay.write_text('[roles\n')
        out = publish()
        self.assertIn(f"ATTENZIONE: non leggo l'overlay {overlay}", out)
        self.assertIn('warnings=1', out)
        self.assertEqual(flags.read_text(), 'supervisor=on coordinator=on\n')

    def test_without_the_roles_turned_on_the_check_fails(self):
        # #751: the file of the roles turned on missing, or not in its form, is an error of the
        # installation, never roles turned off: the check fails (its OnFailure= says so), and
        # writes nothing. The failure, with no roles read yet, goes to the operator.
        self.project('alpha')
        self.beat('alpha', 'supervisor', 7300)
        for content in (None, 'supervisor=on\n', 'supervisor=yes coordinator=off\n'):
            with self.subTest(content=content):
                path = self.tmp / 'state-alpha/events/roles'
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_text(content)
                done = self.watchdog('alpha')
                self.assertEqual(done.returncode, 1, done.stdout)
                self.assertIn('errore: non leggo i ruoli accesi del progetto in '
                              f'{path} (#751): è un errore dell\'installazione, non dei ruoli '
                              'spenti', done.stderr)
                for name in ('to-coordinator', 'to-supervisor', 'to-operator'):
                    self.assertEqual(self.messages('alpha', name), [], name)
                self.assertFalse((self.projects['alpha'][1] / 'last').exists())
        done = self.watchdog('alpha', mode='failed')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.assertEqual(self.messages('alpha', 'to-supervisor'), [])
        self.assertIn('il controllo dei battiti è fallito',
                      self.messages('alpha', 'to-operator')[0])
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha", done.stdout)

    def test_a_mailbox_it_cannot_write_fails_the_check(self):
        box = self.project('alpha')
        shutil.rmtree(box / 'to-supervisor')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn('errore: non scrivo in', done.stderr)
        # The state is not saved: the next check tries again.
        self.assertFalse((self.projects['alpha'][1] / 'last').exists())

    def test_another_user_and_no_state_directory_are_errors(self):
        self.project('alpha')
        params = self.projects['alpha'][2]
        params.write_text(params.read_text() + f'WATCHDOG_USER={FAKE_AGENT}-wd\n')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn(f'va eseguito come {FAKE_AGENT}-wd', done.stderr)
        params.write_text(params.read_text() + f'WATCHDOG_USER={ME}\n')
        shutil.rmtree(self.projects['alpha'][1])
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 1)
        self.assertIn('manca STATE_DIRECTORY', done.stderr)

    # The rest of the roles (#684) ---------------------------------------------------------

    def sentinel_state(self, state):
        """systemctl as the watchdog reads it: the state of the sentinel, nothing recorded."""
        self.shim('systemctl', f'[ "$1" = is-active ] && echo {state}')

    def at_rest(self, name, role, start=None, lock=True):
        """``role`` of project ``name`` at rest since ``start``, with its lock held by a process
        of its own (here the tests') when ``lock``."""
        import fcntl
        rest = self.projects[name][0] / 'rest'
        start = int(time.time()) - 3600 if start is None else start
        (rest / role).write_text(f'{start} riposo\n')
        # One lock per file: a second open of it would wait for the first.
        locks = self.__dict__.setdefault('locks', {})
        if lock and rest / role not in locks:
            fh = locks[rest / role] = open(rest / f'{role}.lock', 'a')
            self.addCleanup(fh.close)
            fcntl.flock(fh, fcntl.LOCK_EX)
        return start

    def test_a_role_at_rest_is_information_once_not_an_alarm(self):
        self.sentinel_state('active')
        self.project('alpha')
        # No heartbeat for hours: at rest, it does not beat.
        start = self.at_rest('alpha', 'supervisor', start=int(time.time()) - 90000)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('informazione: progetto alpha (brushtyler/alpha): il supervisore è a riposo '
                      f'dal {since}, coda vuota\n', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        # Once per entry.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('informazione', done.stdout)
        # Out of the rest, with its heartbeats: no alarm; a new rest is told again.
        (self.projects['alpha'][0] / 'rest/supervisor').unlink()
        self.beat('alpha', 'supervisor', 0)
        done = self.watchdog('alpha')
        self.assertNotIn('informazione', done.stdout)
        self.at_rest('alpha', 'supervisor', start=int(time.time()) - 10)
        done = self.watchdog('alpha')
        self.assertIn('il supervisore è a riposo', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for box in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', box), [], box)
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertEqual(self.mutating_calls(), [])

    def test_the_anomalies_of_a_rest_are_told_as_a_stopped_role(self):
        now = int(time.time())
        # project: (what breaks the rest, what the message says)
        cases = {
            'sentinella': ('la sentinella devloop-role-sentinel@sentinella non è attiva (failed)'),
            'lock': 'il lock',
            'lavoro': "c'è lavoro: held: implement #12; queue: issue #12 dalle",
            # An issue in the queue that no action starts (blocked by a prerequisite): devloop
            # run holds nothing, but writes the queue.
            'coda': "c'è lavoro: queue: issue #7 dalle",
            'casella': 'un messaggio aspetta in to-supervisor/ da 6 minuti',
        }
        for name, text in cases.items():
            with self.subTest(anomaly=name):
                self.sentinel_state('failed' if name == 'sentinella' else 'active')
                box = self.project(name)
                start = self.at_rest(name, 'supervisor', lock=name != 'lock')
                if name == 'lavoro':
                    (self.tmp / f'state-{name}/events/hold').write_text(
                        f'{now - 400} supervisor held: implement #12; queue: issue #12\n')
                elif name == 'coda':
                    (self.tmp / f'state-{name}/events/hold').write_text(
                        f'{now - 400} supervisor queue: issue #7\n')
                elif name == 'casella':
                    message = box / 'to-supervisor/20261126T101500Z-a1b2c3.txt'
                    message.write_text('x\n')
                    os.utime(message, (now - 400, now - 400))
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                # #967: told to the operator, and in the mailbox of the supervisor.
                notices = self.messages(name, 'to-operator')
                self.assertEqual(len(notices), 1, done.stdout)
                notice = notices[0].rstrip('\n')
                since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
                self.assertIn(f'il supervisore è a riposo dal {since}, ma ', notice)
                self.assertIn(text, notice)
                sent = [m for m in self.messages(name, 'to-supervisor')
                        if m.startswith('watchdog dei ruoli')]
                self.assertEqual(sent, [f'{notice} Vedere il runbook, "Stopped roles".\n'])
                self.assertEqual(self.messages(name, 'to-coordinator'), [])
                self.assertNotIn('informazione', done.stdout)
                # Not repeated while it stays.
                self.assertIn('stato invariato', self.watchdog(name).stdout)
                self.assertEqual(len(self.messages(name, 'to-operator')), 1)

    def test_a_supervisor_woken_at_rest_that_does_not_answer_is_stopped(self):
        # #746: the CLI stopped the wake-up at rest of the supervisor (for memory): the rest
        # stays, the sentinel writes the signal and nobody reads it. Past REST_WAKE_TIMEOUT the
        # supervisor is stopped, not at rest, and is told as stopped: to the operator (#744,
        # #967) and in its mailbox, without the reason of the signal, which may hold paths of the
        # host (a line of run.log, the mailbox): no path beyond those the watchdog already writes.
        self.sentinel_state('active')
        box = self.project('alpha')
        now = int(time.time())
        start = self.at_rest('alpha', 'supervisor', lock=False)
        (box / 'rest/supervisor.wake').write_text(
            f'{now - 400} log: Traceback: File "/home/devloop-alpha/devloop/devloop/run.py"\n')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        woken = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 400))
        self.assertIn(f'supervisore fermo (a riposo dal {since}, la sentinella', done.stdout)
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1, done.stdout)
        text = notices[0].rstrip('\n')
        self.assertEqual(text, 'watchdog dei ruoli, progetto alpha (brushtyler/alpha): il '
                               f"supervisore è fermo (a riposo dal {since}, la sentinella l'ha "
                               f'svegliato alle {woken} (riga di run.log), ma dopo più di 300s '
                               '(REST_WAKE_TIMEOUT) non ha tolto il riposo né ripreso i battiti: '
                               'il suo risveglio non gira, per esempio fermato dalla CLI per la '
                               'memoria).')
        self.assertNotIn('/', text.replace('brushtyler/alpha', ''))
        self.assertEqual(self.messages('alpha', 'to-supervisor'),
                         [f'{text} Vedere il runbook, "Stopped roles".\n'])
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        since, alarm = self.operator_alarm('alpha')
        self.assertEqual(alarm, text)
        self.assert_notified('alpha', since, text)
        self.assertIn('stato invariato', self.watchdog('alpha').stdout)
        self.assertEqual(len(self.messages('alpha', 'to-operator')), 1)
        # Its wake-up started again: the rest is gone, the heartbeat is there.
        (box / 'rest/supervisor').unlink()
        self.beat('alpha', 'supervisor', 0)
        done = self.watchdog('alpha')
        self.assertIn('il supervisore non è più fermo né in anomalia', done.stdout)
        self.assertIsNone(self.operator_alarm('alpha'))

    def test_a_rest_without_a_signal_or_with_a_recent_or_old_one_stays_a_rest(self):
        # #746: only a signal written after the start of the rest, and older than
        # REST_WAKE_TIMEOUT, makes a role at rest stopped.
        self.sentinel_state('active')
        now = int(time.time())
        cases = {
            'none': None,
            'recent': f'{now - 60} evento: 10:00 issue #3 labeled agent:ready',
            # The signal of a rest of before: the sentinel has not woken this one yet.
            'before': f'{now - 7300} evento: 08:00 issue #2 labeled agent:ready',
        }
        for name, wake in cases.items():
            with self.subTest(wake=name):
                box = self.project(name)
                start = self.at_rest(name, 'supervisor', start=now - 3600)
                if wake is not None:
                    (box / 'rest/supervisor.wake').write_text(f'{wake}\n')
                done = self.watchdog(name)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
                self.assertIn(f'il supervisore è a riposo dal {since}, coda vuota', done.stdout)
                self.assertNotIn('fermo', done.stdout)
                for box_name in ('to-coordinator', 'to-supervisor', 'to-operator'):
                    self.assertEqual(self.messages(name, box_name), [], box_name)

    def test_a_signal_within_its_time_or_a_recent_message_is_no_anomaly(self):
        self.sentinel_state('active')
        box = self.project('alpha')
        self.at_rest('alpha', 'supervisor', lock=False)
        now = int(time.time())
        # Woken a minute ago: the lock is no longer held, and the role has its time.
        (box / 'rest/supervisor.wake').write_text(f'{now - 60} controllo giornaliero\n')
        (box / 'to-supervisor/m.txt').write_text('x\n')
        (self.tmp / 'state-alpha/events/hold').write_text(f'{now - 30} supervisor preflight #3\n')
        done = self.watchdog('alpha')
        self.assertIn('il supervisore è a riposo', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNone(self.operator_alarm('alpha'))

    def test_a_rest_with_work_found_recently_is_not_told_as_an_empty_queue(self):
        # #684: devloop run found the queue not empty 30 seconds ago; the sentinel wakes the role.
        self.sentinel_state('active')
        self.project('alpha')
        self.at_rest('alpha', 'supervisor')
        now = int(time.time())
        (self.tmp / 'state-alpha/events/hold').write_text(f'{now - 30} supervisor queue: issue #7\n')
        done = self.watchdog('alpha')
        self.assertIn("il supervisore è a riposo dal", done.stdout)
        self.assertIn("c'è lavoro dalle", done.stdout)
        self.assertIn('(queue: issue #7), la sentinella lo sveglia', done.stdout)
        self.assertNotIn('coda vuota', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])

    # The pause of the operator (#685) -----------------------------------------------------

    def test_in_pause_the_roles_are_in_pause_with_the_waiting_work_told_once(self):
        self.sentinel_state('active')
        box = self.project('alpha')
        now = int(time.time())
        start = now - 7200
        operator_pause(self, box / 'rest', start)
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        self.at_rest('alpha', 'supervisor')
        # Work that waits: at rest it would be an anomaly, in pause it is what the operator
        # stopped. The queue of the latest tick, as devloop run writes it.
        events_dir = self.tmp / 'state-alpha/events'
        (events_dir / 'hold').write_text(f'{now - 7300} supervisor queue: issue #7\n')
        (events_dir / 'queue').write_text(f'{now - 7300} issue #7, PR #9\n')
        queued = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(now - 7300))
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"supervisore pausa (in pausa per ordine dell'operatore dal {since})\n",
                      done.stdout)
        self.assertIn("informazione: progetto alpha (brushtyler/alpha): in pausa per ordine "
                      f"dell'operatore dal {since}, lavoro in attesa: issue #7, PR #9 (la coda "
                      f'di devloop run dalle {queued}); la riprende solo l\'operatore (devloop '
                      'resume)\n', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for name in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('alpha', name), [])
        # Once per pause.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('informazione', done.stdout)
        # A new pause is told again; without the queue of devloop run, the work is not known.
        (events_dir / 'queue').unlink()
        operator_pause(self, box / 'rest', now - 60)
        done = self.watchdog('alpha')
        self.assertIn("in pausa per ordine dell'operatore dal", done.stdout)
        self.assertIn('lavoro in attesa non noto: devloop run non ha scritto '
                      f'{events_dir}/queue', done.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_in_pause_the_other_anomalies_of_a_rest_stay(self):
        self.sentinel_state('active')
        box = self.project('alpha')
        operator_pause(self, box / 'rest', int(time.time()) - 600)
        self.at_rest('alpha', 'supervisor', lock=False)
        done = self.watchdog('alpha')
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1, done.stdout)
        self.assertIn("il supervisore è in pausa per ordine dell'operatore dal ", notices[0])
        self.assertIn('il lock', notices[0])
        self.assertIn("avviso all'operatore", done.stdout)
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)

    def test_a_pause_not_of_root_is_a_rest_with_its_anomalies(self):
        # A role cannot open the pause: with its file, the work held is still an anomaly.
        self.sentinel_state('active')
        box = self.project('alpha')
        operator_pause(self, box / 'rest', int(time.time()) - 600, root=False)
        self.at_rest('alpha', 'supervisor')
        (self.tmp / 'state-alpha/events/hold').write_text(
            f'{int(time.time()) - 400} supervisor queue: issue #7\n')
        done = self.watchdog('alpha')
        sent = self.messages('alpha', 'to-operator')
        self.assertEqual(len(sent), 1, done.stdout)
        self.assertIn('il supervisore è a riposo dal', sent[0])
        self.assertIn("c'è lavoro: queue: issue #7", sent[0])
        self.assertNotIn('pausa', done.stdout)

    # The roles off by order of the operator (#748) ----------------------------------------

    def test_with_the_roles_off_closed_sessions_are_no_anomaly_and_the_state_is_told_once(self):
        # Even the sentinel not active: no session reads its signals.
        self.sentinel_state('inactive')
        box = self.project('alpha')
        now = int(time.time())
        start = now - 7200
        since = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(start))
        # The session that pause --roles-off closed: the supervisor's wait in pause without its
        # lock, with a signal of the sentinel unanswered and an old message in its mailbox.
        (box / 'rest/supervisor').write_text(f'{start + 10} pausa\n')
        (box / 'rest/supervisor.wake').write_text(f'{start + 60} casella: 1 messaggi\n')
        message = box / 'to-supervisor/20261126T101500Z-a1b2c3.txt'
        message.write_text('x\n')
        os.utime(message, (now - 3600, now - 3600))
        roles_off(self, box / 'rest', start, roles='supervisor')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f"supervisore spento (spento per ordine dell'operatore dal {since})\n",
                      done.stdout)
        self.assertIn('informazione: progetto alpha (brushtyler/alpha): ruoli spenti per ordine '
                      f"dell'operatore dal {since} (sessioni chiuse: supervisor)", done.stdout)
        # No anomaly nor notice: nothing in the mailboxes, nothing for devloop notify.
        self.assertNotIn("avviso all'operatore", done.stdout)
        self.assertEqual(self.messages('alpha', 'to-coordinator'), [])
        self.assertEqual(self.messages('alpha', 'to-supervisor'), ['x\n'])
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNone(self.operator_alarm('alpha'))
        # Once per state.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('informazione', done.stdout)
        # The pause without the roles off, as before #748: the closed session is a stopped role.
        (box / 'rest/roles-off').unlink()
        done = self.watchdog('alpha')
        self.assertIn("avviso all'operatore: watchdog dei ruoli, progetto alpha "
                      "(brushtyler/alpha): il supervisore è fermo (in pausa per ordine "
                      "dell'operatore dal ", done.stdout)
        self.assertIn("la sentinella l'ha svegliato", done.stdout)
        self.assertIsNotNone(self.operator_alarm('alpha'))

    def test_a_roles_off_not_of_root_or_without_the_pause_is_no_such_state(self):
        # Only the operator turns the roles off, during a pause: the file of a role, or one
        # without the pause, leaves the closed session an anomaly.
        self.sentinel_state('active')
        box = self.project('alpha')
        state = self.projects['alpha'][1]
        start = int(time.time()) - 600
        for root, pause in ((False, True), (True, False)):
            with self.subTest(root=root, pause=pause):
                for name in ('pause', 'roles-off'):
                    (box / 'rest' / name).unlink(missing_ok=True)
                for path in state.iterdir():
                    path.unlink()
                (box / 'rest/supervisor').write_text(f'{start} pausa\n')
                roles_off(self, box / 'rest', start, root=root, pause=pause)
                done = self.watchdog('alpha')
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertNotIn('spento', done.stdout)
                self.assertIn(f'il lock {box}/rest/supervisor.lock non è tenuto', done.stdout)

    # The maintenance of the host (#705) ---------------------------------------------------

    def test_in_maintenance_the_roles_are_information_and_the_expiry_an_alarm_once(self):
        # The sentinel stopped by the step on the host: in maintenance no anomaly.
        self.sentinel_state('inactive')
        box = self.project('alpha')
        now = int(time.time())
        start = now - 600
        maintenance = host_maintenance(self, box / 'rest', start, now + 6600,
                                       'Comando devloop (#588)')
        self.at_rest('alpha', 'supervisor')
        (box / 'rest/supervisor').write_text(f'{now - 500} manutenzione\n')
        # Work that waits is no anomaly either.
        (self.tmp / 'state-alpha/events/hold').write_text(
            f'{now - 7300} supervisor queue: issue #7\n')
        text = (f'in manutenzione dal {time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start))}, '
                'sezioni: Comando devloop (#588), scadenza '
                f'{time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 6600))}')
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'supervisore manutenzione ({text})\n', done.stdout)
        self.assertIn(f'informazione: progetto alpha (brushtyler/alpha): {text}; devloop run non '
                      'fa tick e devloop pin si rifiuta finché non la si chiude (devloop '
                      'maintenance end)\n', done.stdout)
        self.assertNotIn('allarme', done.stdout)
        self.assertNotIn("avviso all'operatore", done.stdout)
        for name in ('to-coordinator', 'to-supervisor', 'to-operator'):
            self.assertEqual(self.messages('alpha', name), [], name)
        # Once per maintenance.
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        # The expiry, not ended: an alarm to the operator, once.
        maintenance.write_text(f'{start} manutenzione {now - 1} Comando devloop (#588)\n')
        done = self.watchdog('alpha')
        self.assertIn("allarme all'operatore: progetto alpha (brushtyler/alpha): la manutenzione "
                      "dell'host dal ", done.stdout)
        self.assertIn('è scaduta senza essere chiusa: devloop run e devloop pin restano fermi',
                      done.stdout)
        self.assertNotIn('informazione', done.stdout)
        done = self.watchdog('alpha')
        self.assertIn('stato invariato', done.stdout)
        self.assertNotIn('allarme', done.stdout)
        # A supervisor whose session died is still an anomaly in maintenance.
        maintenance.write_text(f'{start} manutenzione {now + 6600} Comando devloop (#588)\n')
        (box / 'rest/supervisor.lock').unlink()
        (box / 'rest/supervisor.lock').touch()
        done = self.watchdog('alpha')
        notices = self.messages('alpha', 'to-operator')
        self.assertEqual(len(notices), 1, done.stdout)
        self.assertIn('il supervisore è in manutenzione dal ', notices[0])
        self.assertIn('il lock', notices[0])
        self.assertEqual(len(self.messages('alpha', 'to-supervisor')), 1)
        self.assertEqual(self.mutating_calls(), [])

    def test_the_instances_of_two_projects_are_isolated(self):
        # Two projects on the same host: each instance reads and writes only its own mailbox.
        alpha, beta = self.project('alpha'), self.project('beta')
        self.beat('beta', 'supervisor', 90000)
        self.beat('alpha', 'supervisor', 0)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn('beta', done.stdout)
        for box in ('to-coordinator', 'to-supervisor'):
            self.assertEqual(self.messages('beta', box), [])
            self.assertEqual(self.messages('alpha', box), [])
        done = self.watchdog('beta')
        self.assertIn('progetto beta (brushtyler/beta): il supervisore è fermo (ultimo battito',
                      done.stdout)
        self.assertEqual(self.messages('alpha', 'to-supervisor'), [])
        self.assertEqual(len(self.messages('beta', 'to-supervisor')), 1)
        # The notice to the operator of beta (#744), in its mailbox and in its state only.
        self.assertEqual(len(self.messages('beta', 'to-operator')), 1)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        self.assertIsNotNone(self.operator_alarm('beta'))
        self.assertIsNone(self.operator_alarm('alpha'))
        # The units: one user, one mailbox and one copy per instance, with only its own ACLs.
        units = {}
        for name, box in (('alpha', alpha), ('beta', beta)):
            values = {'REPO': f'brushtyler/{name}', 'WATCHDOG_USER': f'role-watchdog-{name}',
                      'COORDINATION_DIR': str(box),
                      'WATCHDOG_OPS_DIR': f'/usr/local/lib/devloop-role-watchdog-{name}'}
            units[name] = render('host/role-watchdog-project.conf', values)
        for name, other in (('alpha', 'beta'), ('beta', 'alpha')):
            self.assertIn(f'User=role-watchdog-{name}\n', units[name])
            self.assertIn(f'ReadWritePaths={self.tmp}/coordination-{name}\n', units[name])
            self.assertNotIn(other, units[name])
        # What setup-supervisor.sh gives each watchdog: a user of its own, outside the group of
        # the roles, with ACLs on its own mailbox only, and its own drop-ins (the coordinator's
        # setup, which did the same, is retired with #966).
        (self.home / 'devloop').mkdir(parents=True)
        for name, other in (('alpha', 'beta'), ('beta', 'alpha')):
            with self.subTest(project=name):
                params = self.projects[name][2]
                params.write_text(params.read_text() + f'WATCHDOG_USER=role-watchdog-{name}\n')
                (self.tmp / f'state-{name}/config.local.toml').write_text(
                    '[roles.supervisor]\nname = "claude-supervisor"\n')
                # A new installation: no roles turned on in the stream yet.
                self.turn_on(name, None)
                done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                       str(params))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                out = done.stdout
                # #751: the roles turned on of its own overlay, in its own stream.
                self.assertIn(f'[dry-run] scriverebbe {self.tmp}/state-{name}/events/roles (mode '
                              f'640, proprietario {FAKE_DEVLOOP}-{name}): supervisor=on '
                              'coordinator=off\n', out)
                self.assertNotIn(f'state-{other}/events/roles', out)
                self.assertIn('[dry-run] useradd --system --user-group --no-create-home '
                              f'--home-dir / --shell /usr/sbin/nologin role-watchdog-{name}\n',
                              out)
                acls = [line.split()[-2:] for line in out.splitlines()
                        if 'setfacl' in line and 'role-watchdog' in line
                        and 'coordination' in line]
                box = self.projects[name][0]
                # #684: the rest of the roles, and the list of the messages a role at rest has.
                self.assertEqual(acls, [[f'u:role-watchdog-{name}:--x', str(box)],
                                        [f'u:role-watchdog-{name}:--x', f'{box}/heartbeat'],
                                        [f'u:role-watchdog-{name}:--x', f'{box}/rest'],
                                        [f'u:role-watchdog-{name}:rwx', f'{box}/to-supervisor'],
                                        # The notice to the operator (#744): write only.
                                        [f'u:role-watchdog-{name}:-wx', f'{box}/to-operator']])
                # The sentinel of the project (#684): a user of its own, its ACLs on its mailbox
                # only, its drop-in and its service enabled.
                self.assertIn('[dry-run] useradd --system --user-group --no-create-home '
                              f'--home-dir / --shell /usr/sbin/nologin role-sentinel-{name}\n',
                              out)
                acls = [line.split()[-2:] for line in out.splitlines()
                        if 'setfacl' in line and 'role-sentinel' in line
                        and 'coordination' in line]
                # Since #1217 the traversal of heartbeat/: the wake delivered, read by name.
                self.assertEqual(acls, [[f'u:role-sentinel-{name}:--x', str(box)],
                                        [f'u:role-sentinel-{name}:--x', f'{box}/heartbeat'],
                                        [f'u:role-sentinel-{name}:-wx', f'{box}/rest'],
                                        [f'u:role-sentinel-{name}:r-x', f'{box}/to-supervisor']])
                # devloop's user (#684, #1050): the rest of the roles, and nothing on to-operator/,
                # where root publishes the notices of devloop notify (sudoers-supervisor).
                acls = [line.split()[-2:] for line in out.splitlines()
                        if 'setfacl' in line and f'u:{FAKE_DEVLOOP}-{name}:' in line
                        and 'coordination' in line]
                self.assertEqual(acls, [[f'u:{FAKE_DEVLOOP}-{name}:--x', str(box)],
                                        [f'u:{FAKE_DEVLOOP}-{name}:--x', f'{box}/rest']])
                self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop-role-sentinel@{name}.'
                              'service.d/project.conf', out)
                self.assertIn(f'[dry-run] systemctl enable --now devloop-role-sentinel@{name}.'
                              'service\n', out)
                # The sessions of the roles at the boot of the host (#926): the unit of the
                # host, the drop-in of the project, after its own service and with its own
                # command, and its instance enabled, not started.
                self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop-role-boot@.service ', out)
                self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop-role-boot@{name}.'
                              'service.d/project.conf', out)
                dropin_text = out[out.index(f'devloop-role-boot@{name}.service.d/project.conf'):]
                self.assertIn(f'    | After=devloop@{name}.service\n', dropin_text)
                self.assertRegex(dropin_text, rf'    \| ExecStart=\S+/devloop --project {name} '
                                              r'role boot --operator-uid [0-9]+\n')
                self.assertIn(f'[dry-run] systemctl enable devloop-role-boot@{name}.service\n',
                              out)
                self.assertNotIn('enable --now devloop-role-boot', out)
                # Idempotent: an instance already enabled is not enabled again.
                wants = self.tmp / 'systemd/multi-user.target.wants'
                wants.mkdir(parents=True, exist_ok=True)
                (wants / f'devloop-role-boot@{name}.service').symlink_to(
                    self.tmp / 'systemd/devloop-role-boot@.service')
                again = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params',
                                        str(params))
                self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
                self.assertIn(f'  ok: devloop-role-boot@{name}.service è abilitato\n',
                              again.stdout)
                self.assertNotIn('systemctl enable devloop-role-boot', again.stdout)
                self.assertNotIn(f'usermod -aG {GROUP} role-watchdog', out)
                self.assertNotIn(f'coordination-{other}', out)
                self.assertIn(f'scriverebbe {self.tmp}/systemd/devloop-role-watchdog@{name}.'
                              'service.d/project.conf', out)
                self.assertIn(f'[dry-run] systemctl enable --now devloop-role-watchdog@{name}.'
                              'timer\n', out)
        # The user of the watchdog of another project is refused: it would read its mailbox.
        dropin = self.tmp / 'systemd/devloop-role-watchdog@beta.service.d/project.conf'
        dropin.parent.mkdir(parents=True)
        dropin.write_text(units['beta'])
        params = self.projects['alpha'][2]
        params.write_text(params.read_text() + 'WATCHDOG_USER=role-watchdog-beta\n')
        done = self.run_script('host/setup-supervisor.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 1)
        self.assertIn("WATCHDOG_USER 'role-watchdog-beta' è già l'utente watchdog di un'altra "
                      f'installazione di devloop dell\'host ({dropin})', done.stderr)
        self.assertEqual(self.mutating_calls(), [])


if __name__ == '__main__':
    unittest.main()
