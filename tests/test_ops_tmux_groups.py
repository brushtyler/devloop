"""The groups of the tmux server of a role user before ops/host/start-role.sh starts the
supervisor (#1169): a server already running, started before the user got the group of the
mailbox of a project added to the same account, has the groups of when it started, and a new
session born in it would neither read the mailbox nor write the heartbeat until the limit of the
start. The script stops at once, with the difference between the configured groups and those of
the process (``ops_tmux_stale_groups`` of ops/lib.sh) and the remedy of ops/host/migrate.md; the
ordinary restart, in a new server, is the start of before.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. It reuses the host of ``StartRoleCase``
(tests/test_ops_start_role.py), which has no tests of its own, so that those of ``StartRoleTests``
do not run twice. The scripts run as the user of the tests on temporary directories, with the
shims of ``OpsTestCase`` (tests/helpers/ops.py).
"""
import shlex
import time
import unittest
from pathlib import Path

import test_ops_start_role
from helpers.ops import BASH, FAKE_SUPERVISOR
from test_ops_start_role import StartRoleCase


@unittest.skipIf(BASH is None, 'bash is not installed')
class TmuxGroupsTests(StartRoleCase):
    """ops/host/start-role.sh supervisor with a tmux server of the role user already running
    (#1169): its process has the groups ``Groups:`` of /proc/<pid>/status under ``host_root``,
    the user those of ``id -G``."""

    STARTED = test_ops_start_role.StartRoleTests.STARTED
    # The group of the mailbox, with a name of its own so that the tests see whether a text names
    # it; the fake getent gives every group the gid 1000.
    MAILBOX_GROUP = 'opsdry-roles-1169'
    TMUX_PID = 4242

    def tmux_server(self, configured, process):
        """The user of the supervisor has the groups ``configured`` (id -G) and a tmux server,
        already running, whose process has the groups ``process`` (/proc/<pid>/status under
        ``host_root``); the mailbox is of MAILBOX_GROUP, gid 1000."""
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

    DIAGNOSIS = ('start-role.sh: il server tmux già attivo di $SUPERVISOR_USER ha i gruppi di '
                 'quando è partito: non ha $COORDINATION_GROUP, il gruppo della casella fra i '
                 "ruoli, che la configurazione dell'utente gli dà. La sessione nuova nascerebbe "
                 'in quel server, e il supervisor non leggerebbe la sua casella '
                 '($COORDINATION_DIR/to-supervisor) né scriverebbe il battito '
                 "($COORDINATION_DIR/heartbeat/supervisor) fino al limite dell'avvio: niente "
                 'avviato.\n')
    REMEDY = ("Rimedio: ops/host/migrate.md, «I gruppi del server tmux all'avvio del supervisore "
              '(#1169)»')

    def test_a_tmux_server_without_the_group_of_the_mailbox_stops_before_the_session(self):
        # The user of the supervisor already has a tmux server, started before the user got the
        # group of the mailbox of a project added to it (#643). A new session would be born in
        # it, with its groups, and never beat: the script stops at once, before the limit of the
        # start and without starting the session, and says the difference between the
        # configured groups and those of the process, with the remedy of the runbook.
        for process, extra in (('1001', 0), ('1001 1500', 1)):
            with self.subTest(process=process):
                self.calls.unlink(missing_ok=True)
                Path(f'{self.calls}.sessions').unlink(missing_ok=True)
                self.tmux_server('1001 1000', process)
                before = time.monotonic()
                done = self.start('--startup-timeout', '60', 'supervisor',
                                  tmux_pid=self.TMUX_PID)
                self.assertLess(time.monotonic() - before, 30)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertIn(self.DIAGNOSIS, done.stderr)
                self.assertIn('Gruppi configurati che il processo del server non ha: 1, fra cui '
                              '$COORDINATION_GROUP; gruppi del processo non più configurati: '
                              f'{extra}; sessioni aperte nel server: 2.\n', done.stderr)
                self.assertIn(self.REMEDY, done.stderr)
                self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
                self.assertNotIn('attendo il primo battito', done.stdout)
                # No session, no file of the first message left in the home of the role.
                self.assertEqual(self.launches(), [])
                self.assertEqual(list((self.home / 'supervisor').glob('.devloop-start-role-*')),
                                 [])
                self.assertFalse((self.clone / 'cli-args').exists())
                # The diagnosis names the parameters, not the values of the host (#583): no
                # user, group, pid or path.
                for value in (FAKE_SUPERVISOR, self.MAILBOX_GROUP, str(self.TMUX_PID), '1500',
                              str(self.tmp), str(self.box)):
                    self.assertNotIn(value, done.stderr)

    def test_the_ordinary_restart_and_a_server_that_has_the_group(self):
        # Once the server has gone (the remedy: its sessions closed), the session is born in a
        # new server with the configured groups, and the start is the one of before. A server
        # that has the group, or a group the user is not configured with (the check of the
        # helpers says it), does not stop the start; groups that cannot be read are a warning.
        self.tmux_server('1001 1000', '1001')
        done = self.start('--startup-timeout', '5', 'supervisor', tmux_pid=self.TMUX_PID)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn(self.REMEDY, done.stderr)
        for configured, process, tmux_pid in (('1001 1000', '1001', None),
                                              ('1001 1000', '1001 1000', self.TMUX_PID),
                                              ('1001', '1001', self.TMUX_PID),
                                              ('1001 1000', None, self.TMUX_PID)):
            with self.subTest(configured=configured, process=process, server=tmux_pid):
                Path(f'{self.calls}.sessions').unlink(missing_ok=True)
                self.tmux_server(configured, process)
                done = self.start('--startup-timeout', '5', 'supervisor', tmux_pid=tmux_pid)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn(self.STARTED.format(role='supervisor'), done.stdout)
                self.assertNotIn('#1169', done.stderr)
                self.assertEqual(len(self.launches()), 1)
                self.calls.unlink()
                if process is None:
                    self.assertIn('ATTENZIONE: non leggo i gruppi del processo del server tmux '
                                  'già attivo di $SUPERVISOR_USER: la sessione nuova ne avrà i '
                                  'gruppi, non verificati (#1169)', done.stdout)
                else:
                    self.assertNotIn('#1169', done.stdout)


if __name__ == '__main__':
    unittest.main()
