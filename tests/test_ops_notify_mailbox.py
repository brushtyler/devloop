"""The mailbox channel of ``devloop notify`` on the host (#1050): ``ops/host/mailbox.sh`` with
devloop's user as a sender of ``to-operator/`` alone, the end-to-end write of the envelope with
the script, and the watchdog of the roles with a single delivery, its fallback and Telegram as
before.

Not part of the split of ``tests/test_ops.py`` (``NOT_SPLIT`` of tests/test_ops_inventory.py): its
tests are new. It reuses the helpers of ``MailboxTests`` (tests/test_ops_mailbox.py) and of
``RoleWatchdogTests`` (tests/test_ops_watchdog.py) by assignment, never by inheritance, so that
their tests do not run twice. The scripts run as the user of the tests on temporary
directories, with the shims of ``OpsTestCase`` (tests/helpers/ops.py).
"""
import os
import shlex
import stat
import unittest
import unittest.mock

import test_ops_mailbox
import test_ops_watchdog
from devloop import config, notify
from helpers.ops import (BASH, FAKE_AGENT, FAKE_COORDINATOR, FAKE_DEVLOOP, FAKE_SUPERVISOR, ME,
                         OPS, OpsTestCase)

# The classes whose helpers the tests reuse: removed from the module at its end, so that the
# loader does not run their tests here too.
MAILBOX = test_ops_mailbox.MailboxTests
WATCHDOG = test_ops_watchdog.RoleWatchdogTests


@unittest.skipIf(BASH is None, 'bash is not installed')
class MailboxSenderTests(OpsTestCase):
    """ops/host/mailbox.sh with devloop's user of the project (#1050): only ``send --to
    operator``, with the only permissions of its ACLs."""

    NAME = MAILBOX.NAME
    BOXES = MAILBOX.BOXES
    mailbox = MAILBOX.mailbox
    messages = MAILBOX.messages
    write = MAILBOX.write
    env = MAILBOX.env

    def setUp(self):
        super().setUp()
        self.box = self.tmp / 'coordination'
        for name in self.BOXES:
            (self.box / name / 'done').mkdir(parents=True)
        for path in [self.box, *self.box.rglob('*')]:
            os.chown(path, -1, os.getgid())
            path.chmod(0o3770 if path == self.box else 0o2770)
        self.whoami = self.tmp / 'whoami'
        # The fake id: the user of whoami for the script, any other user exists (1001).
        self.shim('id', f'''if [ $# -ge 2 ]; then echo 1001; exit 0; fi
read -r uid user < {shlex.quote(str(self.whoami))}
case "$1" in -u) echo "$uid" ;; -un) echo "$user" ;; *) echo "$user" ;; esac''')
        self.params_file = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR,
                                       DEVLOOP_USER=FAKE_DEVLOOP)

    def only_write_to_operator(self):
        """The ACLs of devloop's user on the mailbox (rest_devloop_acls of ops/lib.sh): --x on
        COORDINATION_DIR and -wx on to-operator/, given here to the owner of the temporary
        mailbox. Returns the function that gives the modes of the mailbox back, which the end of
        the test calls too."""
        operator = self.box / 'to-operator'
        modes = ((self.box, 0o100), (operator, 0o300))

        def restore():
            for path, _ in reversed(modes):
                path.chmod(0o3770 if path == self.box else 0o2770)
        self.addCleanup(restore)
        for path, mode in modes:
            path.chmod(mode)
        return restore

    def test_devloop_only_sends_to_to_operator(self):
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt',
                             'Da: supervisore, progetto brushtyler/devloop\n\nuna scelta\n')
        other = self.write('to-supervisor', '20261127T091000Z-d4e5f6.txt', 'del ruolo\n')
        restore = self.only_write_to_operator()
        done = self.mailbox(FAKE_DEVLOOP, 'send', '--to', 'operator',
                            text='devloop-notice: 1\nevent: activation\n\nil servizio è giù\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        sent = done.stdout.strip()
        self.assertRegex(sent, self.NAME)
        refused = (('send', '--to', 'supervisor'), ('list',), ('list', '--box', 'operator'),
                   ('list', '--box', 'supervisor'), ('show', message.name),
                   ('show', '--box', 'operator', message.name), ('done', message.name),
                   ('done', '--box', 'supervisor', other.name), ('read',), ('prune',))
        for args in refused:
            with self.subTest(args=args):
                done = self.mailbox(FAKE_DEVLOOP, *args, text='x\n')
                self.assertEqual(done.returncode, 1)
                self.assertIn("l'utente di devloop scrive solo in to-operator/, con send --to "
                              'operator', done.stderr)
                self.assertNotIn('una scelta', done.stdout)
                self.assertNotIn('del ruolo', done.stdout)
        restore()
        published = self.box / 'to-operator' / sent
        self.assertEqual(published.read_text(),
                         'Da: devloop (devloop notify), progetto brushtyler/devloop\n\n'
                         'devloop-notice: 1\nevent: activation\n\nil servizio è giù\n')
        self.assertEqual(stat.S_IMODE(published.stat().st_mode), 0o640)
        self.assertEqual(sorted(p.name for p in self.messages('to-operator')),
                         sorted([message.name, sent]))
        self.assertEqual(self.messages('to-supervisor'), [other])
        self.assertEqual(list((self.box / 'to-operator/done').iterdir()), [])
        # Another DEVLOOP_USER in the parameters: the same user is no one for the script.
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR)
        done = self.mailbox(FAKE_DEVLOOP, 'send', '--to', 'operator', params=params, text='x\n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('va eseguito come', done.stderr)

    def test_the_roles_keep_their_rules(self):
        # The supervisor and root write in to-operator/ as before, with their own permissions.
        for who in ('supervisor', 'root'):
            with self.subTest(who=who):
                done = self.mailbox(who, 'send', '--to', 'operator', text='nota\n')
                self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.messages('to-operator')), 2)

    def test_devloop_notify_writes_its_envelope_with_the_script(self):
        # End to end: [notify] backend = "mailbox" runs mailbox.sh of a copy of ops/ as
        # devloop's user, which publishes the envelope in to-operator/; the key and the interval
        # stay those of every backend.
        copy = self.tmp / 'copy'
        (copy / 'host').mkdir(parents=True)
        for name in ('lib.sh', 'host/mailbox.sh'):
            (copy / name).write_bytes((OPS / name).read_bytes())
            (copy / name).chmod(0o644)
        (copy / 'params.env').write_bytes(self.params_file.read_bytes())
        (copy / 'params.env').chmod(0o644)
        for path in (copy, copy / 'host'):
            path.chmod(0o755)
        self.whoami.write_text(f'1000 {FAKE_DEVLOOP}\n')
        restore = self.only_write_to_operator()
        policy = config.parse_notify({'backend': 'mailbox',
                                      'mailbox': str(copy / 'host/mailbox.sh')})
        state = self.tmp / 'state'
        state.mkdir()
        lines = []

        class Channel(notify.MailboxChannel):
            OWNER = os.geteuid()
        notifier = notify.Notifier(policy, state, repo='brushtyler/devloop', log=lines.append,
                                   channels={'mailbox': Channel})
        with unittest.mock.patch.dict(os.environ, {'PATH': self.env()['PATH']}):
            self.assertEqual(notifier.notify('Il servizio è nello stato failed.',
                                             key='service-failed:widget'), notify.SENT, lines)
            self.assertEqual(notifier.notify('di nuovo', key='service-failed:widget'),
                             notify.SKIPPED)
            # A token in the text: the script refuses it, and the notice is a failure.
            self.assertEqual(notifier.notify('token = ghp_' + 'a' * 36, key='other'),
                             notify.FAILED)
        self.assertIn('niente pubblicato', lines[-1])
        restore()
        published = self.messages('to-operator')
        self.assertEqual(len(published), 1)
        self.assertEqual(published[0].stat().st_uid, os.geteuid())
        head, _, envelope = published[0].read_text().partition('\n\n')
        self.assertEqual(head, 'Da: devloop (devloop notify), progetto brushtyler/devloop')
        self.assertTrue(envelope.startswith('devloop-notice: 1\nevent: activation\n'
                                            'class: urgent\nproject: brushtyler/devloop\n'
                                            'condition: service-failed\n'), envelope)
        self.assertTrue(envelope.endswith('\n\nIl servizio è nello stato failed.\n'), envelope)


@unittest.skipIf(BASH is None, 'bash is not installed')
class WatchdogMailboxTests(OpsTestCase):
    """ops/host/role-watchdog.sh and ``watchdog alarm`` of ops/host/devloop-command with the
    mailbox channel (#1050): one delivery, the direct write as the fallback, Telegram as
    before."""

    project = WATCHDOG.project
    turn_on = WATCHDOG.turn_on
    beat = WATCHDOG.beat
    watchdog = WATCHDOG.watchdog
    messages = WATCHDOG.messages
    operator_alarm = WATCHDOG.operator_alarm
    alarm = WATCHDOG.alarm
    notify_backend = WATCHDOG.notify_backend
    assert_notified = WATCHDOG.assert_notified

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_COORDINATOR,
                                              FAKE_AGENT))
        # The messages are the watchdog's files, 640.
        (self.bin / 'chmod').unlink()
        self.projects = {}

    def test_with_the_mailbox_backend_the_notice_is_delivered_once(self):
        # devloop notify writes the notice in to-operator/: the watchdog, which knows it from
        # the stream of the events, does not write it too; the message in to-supervisor/ stays.
        self.project('alpha')
        self.notify_backend('alpha', 'mailbox')
        self.beat('alpha', 'supervisor', 7300)
        done = self.watchdog('alpha')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.messages('alpha', 'to-operator'), [])
        since, text = self.operator_alarm('alpha')
        self.assertIn(f"avviso all'operatore: {text} (nel journal; in to-operator/ lo scrive "
                      'devloop notify, con [notify] backend = "mailbox", dall\'unità '
                      'devloop-role-watchdog-notify@alpha; se non lo consegna, la scrittura '
                      'diretta di ripiego)', done.stdout)
        self.assertEqual(self.messages('alpha', 'to-supervisor'),
                         [f'{text} Vedere il runbook, "Stopped roles".\n'])
        self.assertFalse((self.projects['alpha'][1] / 'operator-box').exists())
        clone = self.tmp / 'clone-alpha'
        for _ in range(2):
            # Delivered by devloop notify, with --require-channel: nothing else, the same key
            # at each check, which devloop notify repeats once per interval.
            done, args = self.alarm('alpha', notify='mailbox')
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertEqual(args, ['-u', 'devloop-alpha', '-H', '--', '/usr/bin/env',
                                    'PATH=/usr/bin:/bin', 'PYTHONUNBUFFERED=1',
                                    '/usr/bin/python3', f'{clone}/launcher', 'notify',
                                    '--require-channel', '--key',
                                    f'roles-stopped:alpha:{since}', text])
            self.assertIsNone(self.runuser_args)
            self.assertEqual(self.messages('alpha', 'to-operator'), [])
            done = self.watchdog('alpha')
            self.assertIn('stato invariato', done.stdout)
            self.assertEqual(self.messages('alpha', 'to-operator'), [])

    def test_with_the_mailbox_backend_a_notice_not_delivered_is_written_directly(self):
        # devloop notify did not deliver (exit code 1): the fallback, role-watchdog.sh as the
        # watchdog, writes the notice in to-operator/, once for that notice.
        self.project('alpha')
        self.notify_backend('alpha', 'mailbox')
        self.beat('alpha', 'supervisor', 7300)
        self.watchdog('alpha')
        since, text = self.operator_alarm('alpha')
        copy = self.tmp / 'alarm-projects/watchdog-ops-alpha'
        state = self.projects['alpha'][1]
        for _ in range(2):
            done, args = self.alarm('alpha', notify='mailbox', delivered=False)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn('--require-channel', args)
            self.assertIn('devloop notify non ha consegnato', done.stdout)
            self.assertEqual(self.runuser_args, [
                '-u', ME, '--', '/usr/bin/env', f'STATE_DIRECTORY={state}',
                'DEVLOOP_WATCHDOG_MODE=fallback', 'bash', f'{copy}/host/role-watchdog.sh',
                '--params', f'{copy}/params.env'])
            self.assertEqual(self.messages('alpha', 'to-operator'), [f'{text}\n'])
        self.assertEqual((state / 'operator-box').read_text(), f'{since}\n')
        name = next(p for p in (self.projects['alpha'][0] / 'to-operator').iterdir()
                    if p.is_file())
        self.assertRegex(name.name, r'^\d{8}T\d{6}Z-watchdog-[A-Za-z0-9]{6}\.txt$')
        # A copy of the watchdog that others could change is never run.
        (copy / 'host').chmod(0o775)
        (state / 'operator-box').unlink()
        done, _ = self.alarm('alpha', notify='mailbox', delivered=False)
        (copy / 'host').chmod(0o755)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn('la scrittura diretta di ripiego non si fa', done.stderr)
        self.assertIsNone(self.runuser_args)
        # The supervisor back: the notice and its sign go, nothing more to send.
        self.beat('alpha', 'supervisor', 60)
        self.watchdog('alpha')
        self.assertIsNone(self.operator_alarm('alpha'))
        self.assertFalse((state / 'operator-box').exists())
        done, args = self.alarm('alpha', notify='mailbox', delivered=False)
        self.assertEqual((done.returncode, args, self.runuser_args), (0, None, None))

    def test_with_the_mailbox_backend_left_and_no_notify_the_notice_is_written_directly(self):
        # The watchdog left the notice to devloop notify, and the overlay has no [notify] any
        # more: the fallback writes it, without devloop notify.
        self.project('alpha')
        self.notify_backend('alpha', 'mailbox')
        self.beat('alpha', 'supervisor', 7300)
        self.watchdog('alpha')
        _, text = self.operator_alarm('alpha')
        done, args = self.alarm('alpha', notify=False)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIsNone(args)
        self.assertIn("l'overlay non ha [notify], e il watchdog l'aveva lasciato a devloop notify",
                      done.stdout)
        self.assertEqual(self.messages('alpha', 'to-operator'), [f'{text}\n'])
        self.assertIn('scrittura diretta di ripiego', done.stdout)

    def test_with_telegram_the_notice_is_as_before(self):
        # With Telegram (or before the stream says the backend) the watchdog writes the notice
        # in to-operator/ itself, and devloop notify sends it on Telegram, as before: no
        # --require-channel, no fallback, even when the send fails.
        for backend in ('telegram', 'none', None):
            with self.subTest(backend=backend):
                name = f'p{backend or "x"}'
                self.project(name)
                self.notify_backend(name, backend)
                self.beat(name, 'supervisor', 7300)
                done = self.watchdog(name)
                since, text = self.operator_alarm(name)
                self.assertEqual(self.messages(name, 'to-operator'), [f'{text}\n'])
                self.assertIn(f"avviso all'operatore: {text} (in to-operator/ e nel journal; con "
                              "[notify] dell'overlay anche con devloop notify", done.stdout)
                self.assert_notified(name, since, text)
                self.assertIsNone(self.runuser_args)
                done, args = self.alarm(name, notify=True, delivered=False)
                self.assertNotIn('--require-channel', args)
                self.assertIsNone(self.runuser_args)
                self.assertEqual(len(self.messages(name, 'to-operator')), 1)


class MigrationGuideTests(unittest.TestCase):
    """The section of ops/host/migrate.md that the host_step of #1050 names."""

    def test_the_migration_guide_has_the_step_on_the_host(self):
        steps = test_ops_mailbox.ROOT_STEPS
        step = steps.section('## Gli avvisi nella casella con devloop notify (#1050)')
        commands = steps.commands(step, inline=False)
        for script in ('setup-devloop.sh', 'setup-supervisor.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        # The proof with the identity of the dispatcher, and the refusals of the script.
        self.assertIn('devloop --project <progetto> notify --test', commands)
        self.assertIn('sudo -u <DEVLOOP_USER> bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh list',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('maintenance start "Gli avvisi nella casella con devloop notify (#1050)"',
                       'il pin a mano', 'solo se l\'operatore l\'ha indicata',
                       'backend = "mailbox"', 'mailbox = "<SUPERVISOR_OPS_DIR>/host/mailbox.sh"',
                       '`setfacl -m u:<DEVLOOP_USER>:-wx`', '**La prova**', '**Rollback**',
                       'issues/1048#issuecomment-7630192248'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
        self.assertIn('(host/migrate.md#gli-avvisi-nella-casella-con-devloop-notify-1050)',
                      (OPS / 'README.md').read_text())


del MAILBOX, WATCHDOG

if __name__ == '__main__':
    unittest.main()
