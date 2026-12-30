"""The access of the new session of a role to its mailbox and heartbeat before
ops/host/start-role.sh starts the supervisor (#1169), checked in the context the session will be
born in: the tmux server the role user already has, whose process has the credentials of when it
started (``ops_role_session_access`` of ops/lib.sh, with ``tmux run-shell``), or the new server,
with the configured groups. A server started before the user got the group of the mailbox of a
project added to the same account would neither read the mailbox nor write the heartbeat until
the limit of the start: the script stops at once, with the difference between the configured
groups and those of the process (``ops_tmux_stale_groups`` of ops/lib.sh) and the remedy of
ops/host/migrate.md. An access denied despite the group stops it too, with the remedy of the
permissions; an access granted despite stale groups (an ACL) does not; the ordinary restart, in
a new server, is the start of before.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. It reuses the host of ``StartRoleCase``
(tests/test_ops_start_role.py), which has no tests of its own, so that those of ``StartRoleTests``
do not run twice. The scripts run as the user of the tests on temporary directories, with the
shims of ``OpsTestCase`` (tests/helpers/ops.py): the fake ``tmux run-shell`` runs the probe with
the credentials of that user, and the fake ``sudo`` runs it as that user. The accesses denied are
those the test names (``deny``): the two fakes refuse their probes, in the server or as the user,
whatever the user of the tests, root too, so that the verdicts do not depend on who runs the
tests; the other probes run the ``[`` of bash on the real directories.
"""
import shlex
import time
import unittest
from pathlib import Path

import test_ops_start_role
from helpers.ops import FAKE_SUPERVISOR
from test_ops_start_role import StartRoleCase


class TmuxGroupsTests(StartRoleCase):
    """ops/host/start-role.sh supervisor with a tmux server of the role user already running
    (#1169): its process has the groups ``Groups:`` of /proc/<pid>/status under ``host_root``,
    the user those of ``id -G``; ``deny`` says what the new session may not access."""

    STARTED = test_ops_start_role.StartRoleTests.STARTED
    # The group of the mailbox, with a name of its own so that the tests see whether a text names
    # it; the fake getent gives every group the gid 1000.
    MAILBOX_GROUP = 'opsdry-roles-1169'
    TMUX_PID = 4242

    def tmux_server(self, configured, process):
        """The user of the supervisor has the groups ``configured`` (id -G) and a tmux server,
        already running, whose process has the groups ``process`` (/proc/<pid>/status under
        ``host_root``); the mailbox is of MAILBOX_GROUP, gid 1000, with its directory
        to-supervisor."""
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       SUPERVISOR_CLONE=str(self.clone),
                                       STATE_DIR=str(self.state),
                                       COORDINATION_GROUP=self.MAILBOX_GROUP)
        host_id = self.bin / 'id-host'
        if not host_id.exists():
            (self.bin / 'id').rename(host_id)
        self.shim('id', f'if [ "$1" = -G ] && [ "$2" = {FAKE_SUPERVISOR} ]; then '
                        f'echo {shlex.quote(configured)}; exit 0; fi\n'
                        f'exec {shlex.quote(str(host_id))} "$@"')
        status = self.host_root / 'proc' / str(self.TMUX_PID) / 'status'
        status.parent.mkdir(parents=True, exist_ok=True)
        if process is None:
            status.unlink(missing_ok=True)
        else:
            status.write_text(f'Name:\ttmux: server\nGid:\t1001\t1001\t1001\t1001\n'
                              f'Groups:\t{process} \n')
        (self.box / 'to-supervisor').mkdir(exist_ok=True)
        self.deny()

    def deny(self, server=(), user=()):
        """The directories of the mailbox (``to-supervisor``, ``heartbeat``) the new session may
        not access: ``server``, in the tmux server already running (its probes with run-shell);
        ``user``, as the user of the role with sudo, the context of a new server. The fakes
        refuse those probes with the exit of ``[``, whatever the user of the tests: the modes
        stay as they are."""
        for context, names in (('server', server), ('user', user)):
            Path(f'{self.calls}.denied-{context}').write_text(
                ''.join(f'{self.box / name}\n' for name in names))

    def modes(self):
        """The modes of the directories of the mailbox, which the script does not change."""
        return {name: (self.box / name).stat().st_mode & 0o7777
                for name in ('to-supervisor', 'heartbeat')}

    def silent_run_shell(self, silent):
        """A tmux whose run-shell gives no output: the probe has no result."""
        flag = Path(f'{self.calls}.run-shell-silent')
        if silent:
            flag.touch()
        else:
            flag.unlink(missing_ok=True)

    def fresh(self):
        """The calls and the sessions of the fake host, removed between two starts."""
        self.calls.unlink(missing_ok=True)
        Path(f'{self.calls}.sessions').unlink(missing_ok=True)

    def probes(self):
        """The probes of the access run in the tmux server."""
        return [c for c in self.mutating_calls() if c.startswith('tmux run-shell ')]

    def assert_no_host_values(self, text):
        # The diagnosis names the parameters, not the values of the host (#583): no user,
        # group, pid or path.
        for value in (FAKE_SUPERVISOR, self.MAILBOX_GROUP, str(self.TMUX_PID), '1500',
                      str(self.tmp), str(self.box)):
            self.assertNotIn(value, text)

    def assert_nothing_started(self, done):
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertNotIn('attendo il primo battito', done.stdout)
        # No session, no file of the first message left in the home of the role.
        self.assertEqual(self.launches(), [])
        self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')), [])
        self.assertFalse((self.clone / 'cli-args').exists())

    DIAGNOSIS = ('start-role.sh: il server tmux già attivo di $SUPERVISOR_USER ha i gruppi di '
                 'quando è partito: non ha $COORDINATION_GROUP, il gruppo della casella fra i '
                 "ruoli, che la configurazione dell'utente gli dà. La sessione nuova nascerebbe "
                 'in quel server, e il supervisor non leggerebbe la sua casella '
                 '($COORDINATION_DIR/to-supervisor) né scriverebbe il battito '
                 "($COORDINATION_DIR/heartbeat/supervisor) fino al limite dell'avvio: niente "
                 'avviato.\n')
    REMEDY = ("Rimedio: ops/host/migrate.md, «I gruppi del server tmux all'avvio del supervisore "
              '(#1169)»')
    DENIED_IN_SERVER = (
        'Accessi negati alla sessione nuova:\n'
        '  da fare: accesso in lettura alla directory $COORDINATION_DIR/to-supervisor per la '
        'sessione nuova, nel server tmux già attivo\n'
        '  da fare: accesso in scrittura alla directory $COORDINATION_DIR/heartbeat per la '
        'sessione nuova, nel server tmux già attivo\n')
    DENIED = ('start-role.sh: la sessione nuova del supervisor non leggerebbe la sua casella o '
              'non scriverebbe il battito ($COORDINATION_DIR/heartbeat/supervisor) fino al '
              "limite dell'avvio: niente avviato.\n"
              'Accessi negati alla sessione nuova:\n'
              '  da fare: accesso in scrittura alla directory $COORDINATION_DIR/heartbeat per la '
              'sessione nuova, {where}\n')
    PERMISSIONS_REMEDY = ("Rimedio: ops/host/migrate.md, «I gruppi del server tmux all'avvio "
                          "del supervisore (#1169)», «Un accesso negato con i gruppi»: "
                          'setup-supervisor.sh rimette i permessi della casella fra i ruoli.')

    def test_a_tmux_server_without_the_group_of_the_mailbox_stops_before_the_session(self):
        # The user of the supervisor already has a tmux server, started before the user got the
        # group of the mailbox of a project added to it (#643). A new session would be born in
        # it, with its credentials, and never beat: the probe in the server (tmux run-shell) is
        # denied, while the user, with the configured groups, would have the access; the script
        # stops at once, before the limit of the start and without starting the session, and
        # says the accesses denied and the difference between the configured groups and those of
        # the process, with the remedy of the runbook. When the probe gives no result, the
        # difference of the groups decides alone.
        for process, extra, silent in (('1001', 0, False), ('1001 1500', 1, False),
                                       ('1001', 0, True)):
            with self.subTest(process=process, silent=silent):
                self.fresh()
                self.tmux_server('1001 1000', process)
                self.deny(server=('to-supervisor', 'heartbeat'))
                self.silent_run_shell(silent)
                before = time.monotonic()
                done = self.start('--startup-timeout', '60', 'supervisor',
                                  tmux_pid=self.TMUX_PID)
                self.assertLess(time.monotonic() - before, 30)
                self.assert_nothing_started(done)
                self.assertIn(self.DIAGNOSIS, done.stderr)
                if silent:
                    self.assertNotIn('Accessi negati', done.stderr)
                else:
                    self.assertIn(self.DIAGNOSIS.rstrip('\n') + '\n' + self.DENIED_IN_SERVER,
                                  done.stderr)
                self.assertEqual(len(self.probes()), 2)
                self.assertIn('Gruppi configurati che il processo del server non ha: 1, fra cui '
                              '$COORDINATION_GROUP; gruppi del processo non più configurati: '
                              f'{extra}; sessioni aperte nel server: 2.\n', done.stderr)
                self.assertIn(self.REMEDY, done.stderr)
                self.assert_no_host_values(done.stderr)
        self.silent_run_shell(False)

    def test_an_access_denied_with_the_group_stops_before_the_session(self):
        # The server has the group of the mailbox, or there is no server, but the permissions
        # deny the heartbeat to the new session: the script stops at once, without starting the
        # session, with the accesses denied, the groups that do not explain it and the remedy of
        # the permissions, which it does not change.
        for process, tmux_pid, where, note in (
                ('1001 1000', self.TMUX_PID, 'nel server tmux già attivo',
                 'I gruppi non spiegano il diniego'),
                ('1001 1000', None, 'nel server tmux nuovo, con i gruppi configurati',
                 'I gruppi non spiegano il diniego'),
                (None, self.TMUX_PID, 'nel server tmux già attivo',
                 'I gruppi del processo del server tmux già attivo di $SUPERVISOR_USER non si '
                 'leggono')):
            with self.subTest(process=process, server=tmux_pid):
                self.fresh()
                self.tmux_server('1001 1000', process)
                # The permissions deny the heartbeat in any context: in the server and as the
                # user.
                self.deny(server=('heartbeat',), user=('heartbeat',))
                modes = self.modes()
                before = time.monotonic()
                done = self.start('--startup-timeout', '60', 'supervisor', tmux_pid=tmux_pid)
                self.assertLess(time.monotonic() - before, 30)
                self.assert_nothing_started(done)
                self.assertIn(self.DENIED.format(where=where), done.stderr)
                self.assertIn(note, done.stderr)
                self.assertIn(self.PERMISSIONS_REMEDY, done.stderr)
                self.assertNotIn('ha i gruppi di quando è partito', done.stderr)
                self.assertEqual(len(self.probes()), 2 if tmux_pid else 0)
                self.assert_no_host_values(done.stderr)
                # The permissions stay as they are.
                self.assertEqual(self.modes(), modes)
                self.assertEqual([c for c in self.mutating_calls()
                                  if c.split(' ', 1)[0] in ('chmod', 'chown', 'setfacl')], [])

    def test_an_access_granted_despite_the_groups_of_the_server_starts(self):
        # The process of the server lacks the group of the mailbox, but the probe in the server
        # reads the mailbox and writes the heartbeat (an ACL, say): the access, not the groups,
        # decides, and the session starts.
        self.tmux_server('1001 1000', '1001')
        done = self.start('--startup-timeout', '5', 'supervisor', tmux_pid=self.TMUX_PID)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(self.STARTED.format(role='supervisor'), done.stdout)
        self.assertEqual(len(self.probes()), 2)
        self.assertEqual(len(self.launches()), 1)
        self.assertNotIn('#1169', done.stdout + done.stderr)

    def test_the_ordinary_restart_and_a_server_that_has_the_group(self):
        # Once the server has gone (the remedy: its sessions closed), the session is born in a
        # new server with the configured groups, and the start is the one of before. A server
        # that has the group, a group the user is not configured with (the check of the helpers
        # says it) or groups that cannot be read do not stop the start when the access is there;
        # when the probe gives no result and the groups cannot be read, a warning.
        for configured, process, tmux_pid, silent in (
                ('1001 1000', '1001', None, False),
                ('1001 1000', '1001 1000', self.TMUX_PID, False),
                ('1001', '1001', self.TMUX_PID, False),
                ('1001 1000', None, self.TMUX_PID, False),
                ('1001 1000', '1001 1000', self.TMUX_PID, True),
                ('1001 1000', None, self.TMUX_PID, True)):
            with self.subTest(configured=configured, process=process, server=tmux_pid,
                              silent=silent):
                self.fresh()
                self.tmux_server(configured, process)
                self.silent_run_shell(silent)
                done = self.start('--startup-timeout', '5', 'supervisor', tmux_pid=tmux_pid)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(self.STARTED.format(role='supervisor'), done.stdout)
                self.assertNotIn('#1169', done.stderr)
                self.assertEqual(len(self.launches()), 1)
                self.assertEqual(len(self.probes()), 2 if tmux_pid else 0)
                if silent and process is None:
                    self.assertIn("ATTENZIONE: non verifico l'accesso della sessione nuova alla "
                                  'casella e al battito nel server tmux già attivo di '
                                  '$SUPERVISOR_USER, né ne leggo i gruppi: la sessione nuova ne '
                                  'avrà le credenziali, non verificate (#1169)', done.stdout)
                else:
                    self.assertNotIn('#1169', done.stdout)
        self.silent_run_shell(False)


if __name__ == '__main__':
    unittest.main()
