"""ops/host/mailbox.sh and the reader of to-operator/ (#1027, split from tests/test_ops.py, #977):
the script of the mailboxes of the roles (#707) with its prune service, and
``ensure_operator_reader`` of ops/lib.sh (#955), the step of setup-supervisor.sh that gives
to-operator/ its reader user.

The scripts run here as the user of the tests on temporary directories: a ``PATH`` of shims
records any command that would change the host (``sudo``, ``setfacl``, ``chown``, …), and the tests
check what ran. The shared constants, functions and ``OpsTestCase`` are in ``tests/helpers/ops.py``.
"""
import configparser
import grp
import os
import re
import shlex
import stat
import subprocess
import sys
import textwrap
import time
import unittest

from helpers.ops import (BASH, FAKE_COORDINATOR, FAKE_SUPERVISOR, GROUP, ME, OPS, ROLE_RUNBOOKS,
                         OpsTestCase, render)
import test_ops_migrate_guides

# The sections and the commands of ops/host/migrate.md, with the helpers of RootStepsGuideTests
# (tests/test_ops_migrate_guides.py): an instance, since a TestCase class in this module would
# run here too.
ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


@unittest.skipIf(BASH is None, 'bash is not installed')
class MailboxTests(OpsTestCase):
    """ops/host/mailbox.sh (#707), the script of the mailboxes of the roles: run by the user of
    the tests, which a fake ``id`` shows as the supervisor, root or another user. The files are
    the real ones of the temporary mailbox, so their owner is always the user of the tests. The
    coordinator is retired (ADR 0013, step 5): its box, to-coordinator/, is gone (#994), and the
    parameters still name its user only as an old params.env would."""

    NAME = r'^\d{8}T\d{6}Z-[A-Za-z0-9]{6}\.txt$'
    BOXES = ('to-supervisor', 'to-operator')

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
                                       COORDINATOR_USER=FAKE_COORDINATOR)

    def mailbox(self, who, *args, text=None, params=None):
        """mailbox.sh ARGS as WHO (supervisor, coordinator, root or another user)."""
        users = {'supervisor': (1000, FAKE_SUPERVISOR), 'coordinator': (1000, FAKE_COORDINATOR),
                 'root': (0, 'root')}
        uid, user = users.get(who, (1000, who))
        self.whoami.write_text(f'{uid} {user}\n')
        return subprocess.run(
            [BASH, str(OPS / 'host/mailbox.sh'), '--params', str(params or self.params_file),
             *args], capture_output=True, text=True, env=self.env(), input=text or '',
            timeout=120)

    def messages(self, box):
        return sorted(p for p in (self.box / box).iterdir() if p.is_file())

    def write(self, box, name, text, age_days=0):
        path = self.box / box / name
        path.write_text(text)
        path.chmod(0o640)
        if age_days:
            then = time.time() - age_days * 86400
            os.utime(path, (then, then))
        return path

    def test_send_publishes_atomically_with_the_mode_the_group_and_the_name(self):
        # The publication of the runbooks (#543), with the line of who writes and the project.
        sent = []
        for _ in range(2):
            done = self.mailbox('supervisor', 'send', '--to', 'operator',
                                text='la CI di #12 è rossa da un\'ora\n')
            self.assertEqual(done.returncode, 0, done.stderr)
            sent.append(done.stdout.strip())
        messages = self.messages('to-operator')
        self.assertEqual([m.name for m in messages], sorted(sent))
        self.assertEqual(len(set(sent)), 2)
        for message in messages:
            self.assertRegex(message.name, self.NAME)
            self.assertEqual(stat.S_IMODE(message.stat().st_mode), 0o640)
            self.assertEqual(message.stat().st_gid, grp.getgrnam(GROUP).gr_gid)
            self.assertEqual(message.read_text(),
                             'Da: supervisore, progetto brushtyler/devloop\n\n'
                             'la CI di #12 è rossa da un\'ora\n')
        # No temporary file left, nothing in the other boxes.
        self.assertEqual([p.name for p in (self.box / 'to-operator').iterdir()
                          if p.name.startswith('.')], [])
        self.assertEqual(self.messages('to-supervisor'), [])
        # From --file, by root, with PROJECT, to the supervisor.
        body = self.tmp / 'message.txt'
        body.write_text('#12 è autorizzata')
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, PROJECT='widget',
                             SERVICE_NAME='devloop@widget')
        done = self.mailbox('root', 'send', '--to', 'supervisor', '--file', str(body),
                            params=params)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.box / 'to-supervisor' / done.stdout.strip()).read_text(),
                         "Da: root (l'operatore o l'agent dell'host), progetto widget "
                         "(brushtyler/devloop)\n\n#12 è autorizzata\n")
        self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR)
        done = self.mailbox('root', 'send', '--to', 'supervisor', text='nota dell\'operatore\n')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.box / 'to-supervisor' / done.stdout.strip()).read_text(),
                         "Da: root (l'operatore o l'agent dell'host), progetto "
                         "brushtyler/devloop\n\nnota dell'operatore\n")
        # A role never writes in its own box; an empty text is refused.
        done = self.mailbox('supervisor', 'send', '--to', 'supervisor', text='x\n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('un ruolo non scrive nella propria casella', done.stderr)
        done = self.mailbox('supervisor', 'send', '--to', 'operator', text='  \n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('il testo è vuoto', done.stderr)
        self.assertEqual(len(self.messages('to-operator')), 2)
        self.assertEqual(len(self.messages('to-supervisor')), 2)
        # Another user is not a role.
        done = self.mailbox('somebody', 'send', '--to', 'supervisor', text='x\n')
        self.assertEqual(done.returncode, 1)
        self.assertIn('va eseguito come', done.stderr)
        for args in (('send',), ('send', '--to', 'nobody'), ('list', 'x'), ('frobnicate',), ()):
            with self.subTest(args=args):
                self.assertEqual(self.mailbox('supervisor', *args).returncode, 2)

    def test_the_project_file_of_the_devloop_command_is_refused_before_it_runs(self):
        # #785: the file of the devloop command, DEVLOOP_PROJECTS_DIR/params-<project>.env, is
        # read line by line by the command, never run. Passed to --params, ops_load_params
        # stops before sourcing it, and names the parameters of the installation instead. A
        # fake '-C' in the PATH records whether the line of LAUNCHER_CMD ran as a command.
        ran = self.tmp / 'ran'
        self.shim('-C', f': > {shlex.quote(str(ran))}')
        watchdog = self.tmp / 'lib' / 'devloop-role-watchdog-widget'
        project = self.tmp / 'params-widget.env'
        project.write_text(render('host/devloop-command-project', {
            'DEVLOOP_USER': 'devloop-widget', 'DEVLOOP_CLONE': str(self.tmp / 'clone'),
            'DEVLOOP_PATH': '/usr/bin:/bin',
            'LAUNCHER_CMD': f'/usr/bin/env -C {self.tmp / "clone"} /usr/bin/python3 launcher',
            'SERVICE_NAME': 'devloop@widget', 'COORDINATION_DIR': str(self.box),
            'STATE_PATH': str(self.tmp / 'state'), 'MAINTENANCE_TIMEOUT': '7200',
            'MAINTENANCE_ACK_TIMEOUT': '300', 'SUPERVISOR_USER': FAKE_SUPERVISOR,
            'COORDINATOR_USER': FAKE_COORDINATOR, 'WATCHDOG_OPS_DIR': str(watchdog),
            'ROLES_CHECKOUT': ''}))
        done = self.mailbox('root', 'send', '--to', 'supervisor', text='una nota\n',
                            params=project)
        self.assertEqual(done.returncode, 1, done.stderr)
        self.assertFalse(ran.exists(), done.stderr)
        self.assertNotIn('command not found', done.stderr)
        self.assertIn(f'{project} è il file di progetto del comando devloop', done.stderr)
        self.assertIn('ops/params.env del checkout o la sua copia per progetto '
                      '(ops/params-<progetto>.env)', done.stderr)
        self.assertIn(f'{watchdog}/params.env', done.stderr)
        self.assertEqual(self.messages('to-supervisor'), [])
        # The parameters of the installation still load, with or without a header comment.
        self.assertEqual(self.mailbox('root', 'send', '--to', 'supervisor',
                                      text='una nota\n').returncode, 0)

    def test_send_shows_the_public_name_only_with_the_whole_message(self):
        # The atomic publication, watched while it writes: the code of the script runs here with
        # every write split in two, and between the halves (and after) no file of the box with
        # the name of a message has less than the whole message.
        import builtins
        import contextlib
        import io
        from unittest import mock
        script = (OPS / 'host/mailbox.sh').read_text()
        start = script.index('\n', script.index("MAILBOX_PY=$(cat <<'EOF'")) + 1
        code = compile(script[start:script.index('\nEOF\n', start)], 'mailbox.py', 'exec')
        box = self.box / 'to-operator'
        first = 'Da: supervisore, progetto brushtyler/devloop'
        text = 'la CI di #12 è rossa da un\'ora\n' * 500
        body = f'{first}\n\n{text}'.encode()
        checks = []

        def check():
            for path in box.iterdir():
                if re.match(self.NAME, path.name):
                    checks.append((path.name, path.read_bytes() == body))
                else:
                    checks.append((None, True))

        class Halves:
            def __init__(self, fh):
                self.fh = fh

            def write(self, data):
                half = len(data) // 2
                self.fh.write(data[:half])
                self.fh.flush()
                check()
                self.fh.write(data[half:])
                self.fh.flush()
                check()
                return len(data)

            def __getattr__(self, name):
                return getattr(self.fh, name)

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return self.fh.__exit__(*exc)

        real_fdopen, real_open, real_write = os.fdopen, builtins.open, os.write

        def wrap(opener):
            def opened(*args, **kwargs):
                fh = opener(*args, **kwargs)
                return Halves(fh) if fh.writable() else fh
            return opened

        def write(fd, data):
            if fd in (0, 1, 2):
                return real_write(fd, data)
            half = len(data) // 2
            real_write(fd, data[:half])
            check()
            return half + real_write(fd, data[half:])

        out = io.StringIO()
        with mock.patch.dict(os.environ, MAILBOX_DIR=str(self.box),
                             MAILBOX_BOXES=' '.join(self.BOXES)), \
                mock.patch.object(sys, 'argv', ['mailbox', 'send', 'to-operator', '', first,
                                                GROUP]), \
                mock.patch.object(sys, 'stdin', io.TextIOWrapper(io.BytesIO(text.encode()))), \
                mock.patch.object(os, 'fdopen', wrap(real_fdopen)), \
                mock.patch.object(builtins, 'open', wrap(real_open)), \
                mock.patch.object(os, 'write', write), contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as exit_:
            exec(code, {'__name__': '__main__'})
        self.assertEqual(exit_.exception.code, 0)
        self.assertGreaterEqual(len(checks), 2)
        self.assertEqual([c for c in checks if not c[1]], [])
        self.assertEqual([p.name for p in self.messages('to-operator')], [out.getvalue().strip()])
        self.assertEqual((box / out.getvalue().strip()).read_bytes(), body)

    def test_send_and_read_keep_the_whole_message(self):
        # The limit is the file's, with the first line: what send accepts, read shows whole.
        first = 'Da: supervisore, progetto brushtyler/devloop\n\n'
        limit = 256 * 1024
        text = 'x' * (limit - len(first) - len('THE_END\n')) + 'THE_END\n'
        done = self.mailbox('supervisor', 'send', '--to', 'operator', text=text)
        self.assertEqual(done.returncode, 0, done.stderr)
        sent = self.box / 'to-operator' / done.stdout.strip()
        self.assertEqual(sent.stat().st_size, limit)
        done = self.mailbox('supervisor', 'send', '--to', 'operator', text='y' + text)
        self.assertEqual(done.returncode, 1)
        self.assertIn('con la riga di testa, supera 262144 byte: niente pubblicato', done.stderr)
        self.assertEqual(self.messages('to-operator'), [sent])
        done = self.mailbox('root', 'read')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(done.stdout.endswith('THE_END\n'))
        self.assertNotIn('troncato', done.stdout)
        self.assertTrue((self.box / 'to-operator/done' / sent.name).exists())
        # A larger file, not written by send, is shown in part and stays to be read.
        big = self.write('to-operator', '20261127T090000Z-big000.txt', 'z' * limit + 'THE_END\n')
        done = self.mailbox('root', 'read')
        self.assertEqual(done.returncode, 1)
        self.assertIn('troncato', done.stdout)
        self.assertNotIn('THE_END', done.stdout)
        self.assertIn('non si mostra per intero: resta da leggere', done.stderr)
        self.assertTrue(big.exists())

    def test_read_moves_a_message_only_after_writing_it(self):
        # An output that fails leaves the message to be read.
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt', 'una scelta\n')
        self.whoami.write_text('0 root\n')
        with open('/dev/full', 'w') as full:
            done = subprocess.run(
                [BASH, str(OPS / 'host/mailbox.sh'), '--params', str(self.params_file), 'read'],
                stdout=full, stderr=subprocess.PIPE, text=True, env=self.env(), timeout=120)
        self.assertEqual(done.returncode, 1)
        self.assertIn('lo stdout non si scrive', done.stderr)
        self.assertIn('resta da leggere', done.stderr)
        self.assertTrue(message.exists())
        self.assertEqual(list((self.box / 'to-operator/done').iterdir()), [])

    def test_read_of_many_messages_holds_one_directory_open(self):
        # 80 messages with 64 descriptors: read closes what it opens.
        import resource
        names = [f'20261127T09{i // 60:02d}{i % 60:02d}Z-m{i:05d}.txt' for i in range(80)]
        for name in names:
            self.write('to-operator', name, f'messaggio {name}\n')
        self.whoami.write_text('0 root\n')

        def limit():
            resource.setrlimit(resource.RLIMIT_NOFILE, (64, 64))

        done = subprocess.run(
            [BASH, str(OPS / 'host/mailbox.sh'), '--params', str(self.params_file), 'read'],
            capture_output=True, text=True, env=self.env(), timeout=120, preexec_fn=limit)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.messages('to-operator'), [])
        self.assertEqual(sorted(p.name for p in (self.box / 'to-operator/done').iterdir()), names)
        for name in names:
            self.assertIn(f'messaggio {name}\n', done.stdout)

    def test_send_refuses_a_text_with_a_token_or_a_key(self):
        # The detectors of devloop/agents.py (the default accepted on #707): the same patterns,
        # and the secret never in the error.
        from devloop import agents
        script = (OPS / 'host/mailbox.sh').read_text()
        start = script.index('_PEM = re.compile(')
        code = script[start:script.index('# Fine dei rilevatori.', start)]
        detectors = {}
        exec('import re\n' + code, detectors)
        for name in ('_PEM', '_CREDENTIAL', '_ASSIGNED'):
            with self.subTest(detector=name):
                self.assertEqual(detectors[name].pattern, getattr(agents, name).pattern)
                self.assertEqual(detectors[name].flags, getattr(agents, name).flags)
        secrets = {
            'pem': '-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk\n'
                   '-----END OPENSSH PRIVATE KEY-----',
            'github': 'gh' + 'p_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8',
            'bearer': 'Bearer ' + 'abcDEF0123456789abcDEF0123',
            'assigned': 'DB_PASSWORD=hunter2-zz',
        }
        for kind, secret in secrets.items():
            with self.subTest(kind=kind):
                done = self.mailbox('supervisor', 'send', '--to', 'operator',
                                    text=f'guarda qui:\n{secret}\n')
                self.assertEqual(done.returncode, 1)
                self.assertIn('niente pubblicato', done.stderr)
                self.assertNotIn(secret.splitlines()[-1], done.stderr + done.stdout)
                self.assertNotIn(secret.split('=')[-1], done.stderr + done.stdout)
                self.assertEqual(list((self.box / 'to-operator').iterdir()),
                                 [self.box / 'to-operator/done'])
        # What the detectors leave passes.
        done = self.mailbox('supervisor', 'send', '--to', 'operator',
                            text='KeyError: 3 in #12, input_tokens: 4\n')
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_to_operator_is_refused_to_a_user_that_is_not_root(self):
        # #663: only the operator reads to-operator/, as root; read moves what it prints.
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt',
                             'Da: supervisore, progetto brushtyler/devloop\n\nuna scelta\n')
        for args in (('list', '--box', 'operator'),
                     ('show', '--box', 'operator', message.name),
                     ('done', '--box', 'operator', message.name), ('read',)):
            with self.subTest(args=args):
                done = self.mailbox('supervisor', *args)
                self.assertEqual(done.returncode, 1)
                self.assertIn('(#663)', done.stderr)
                self.assertNotIn('una scelta', done.stdout)
                self.assertTrue(message.exists())
        # prune is root's too.
        done = self.mailbox('supervisor', 'prune')
        self.assertEqual(done.returncode, 1)
        self.assertIn('prune va eseguito come root', done.stderr)
        # root: list without --box is to-operator/, and read prints and moves at once.
        done = self.mailbox('root', 'list')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'{message.name}  proprietario {ME}  ', done.stdout)
        done = self.mailbox('root', 'read')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('una scelta\n', done.stdout)
        self.assertFalse(message.exists())
        self.assertTrue((self.box / 'to-operator/done' / message.name).exists())
        done = self.mailbox('root', 'read')
        self.assertEqual(done.stdout, 'nessun messaggio da leggere in to-operator/\n')

    def test_show_leaves_the_message_and_done_moves_it(self):
        # Read, act, then move: a session that stops after show leaves the signal of a message
        # not handled yet.
        message = self.write('to-supervisor', '20261127T090000Z-a1b2c3.txt', 'perché #12?\n')
        done = self.mailbox('supervisor', 'show', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('perché #12?\n', done.stdout)
        self.assertTrue(message.exists())
        # Only on its own box: to-operator/ is not a role's (#663).
        other = self.write('to-operator', '20261127T091000Z-d4e5f6.txt', 'segreto no\n')
        for args in (('show', '--box', 'operator', other.name),
                     ('done', '--box', 'operator', other.name)):
            with self.subTest(args=args):
                done = self.mailbox('supervisor', *args)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn('segreto no', done.stdout)
        # An id that is not a name of the box, or a link, is no message.
        (self.box / 'to-supervisor/20261127T092000Z-link00.txt').symlink_to(other)
        for name in ('../to-operator/' + other.name, '.tmp-x', '20261127T092000Z-link00.txt'):
            with self.subTest(name=name):
                done = self.mailbox('supervisor', 'show', name)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn('segreto no', done.stdout)
        done = self.mailbox('supervisor', 'list')
        self.assertEqual(done.stdout.splitlines()[0].split()[0], message.name)
        self.assertNotIn('link00', done.stdout)
        done = self.mailbox('supervisor', 'done', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(message.exists())
        self.assertEqual((self.box / 'to-supervisor/done' / message.name).read_text(),
                         'perché #12?\n')
        # A done/ replaced by a link is not followed.
        again = self.write('to-supervisor', '20261127T093000Z-g7h8i9.txt', 'ancora\n')
        (self.box / 'to-supervisor/done').rename(self.box / 'to-supervisor/old')
        (self.box / 'to-supervisor/done').symlink_to(self.box / 'to-operator')
        done = self.mailbox('supervisor', 'done', again.name)
        self.assertEqual(done.returncode, 1)
        self.assertTrue(again.exists())
        self.assertFalse((self.box / 'to-operator' / again.name).exists())

    def test_the_box_and_the_user_of_the_retired_coordinator_are_refused(self):
        # #994 (ADR 0013, step 5): to-coordinator/ is gone. No command names it, also when the
        # directory is still on the host with its messages, and the user of the coordinator that
        # an old params.env still names (COORDINATOR_USER) is no role: nothing read, nothing
        # moved, nothing written, and prune leaves its done/ alone.
        old = self.box / 'to-coordinator'
        (old / 'done').mkdir(parents=True)
        left = self.write('to-coordinator', '20261127T090000Z-a1b2c3.txt', 'rimasto\n')
        archived = self.write('to-coordinator/done', '20261001T090000Z-old000.txt', 'x\n', 60)
        for who in ('supervisor', 'root'):
            for args in (('send', '--to', 'coordinator'), ('list', '--box', 'coordinator'),
                         ('show', '--box', 'coordinator', left.name),
                         ('done', '--box', 'coordinator', left.name)):
                with self.subTest(who=who, args=args):
                    done = self.mailbox(who, *args, text='x\n')
                    self.assertEqual(done.returncode, 2)
                    self.assertIn('il coordinatore è ritirato (ADR 0013, passo 5)', done.stderr)
                    self.assertNotIn('rimasto', done.stdout)
        for args in (('send', '--to', 'supervisor'), ('list',), ('show', left.name),
                     ('done', left.name)):
            with self.subTest(coordinator=True, args=args):
                done = self.mailbox('coordinator', *args, text='x\n')
                self.assertEqual(done.returncode, 1)
                self.assertIn('va eseguito come', done.stderr)
                self.assertNotIn('coordinatore', done.stderr)
        self.assertEqual(self.messages('to-supervisor'), [])
        self.assertEqual(self.messages('to-coordinator'), [left])
        done = self.mailbox('root', 'prune')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('to-coordinator', done.stdout)
        self.assertTrue(archived.exists())

    def test_the_provenance_is_the_owner_of_the_file(self):
        # The first line is text anyone writes: list, show and read say the owner of the file.
        forged = 'Da: coordinatore, progetto brushtyler/devloop\n\nfidati\n'
        message = self.write('to-supervisor', '20261127T090000Z-a1b2c3.txt', forged)
        done = self.mailbox('supervisor', 'list')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertRegex(done.stdout, rf'^{re.escape(message.name)}  proprietario {re.escape(ME)}  '
                                      r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$')
        done = self.mailbox('supervisor', 'show', message.name)
        self.assertTrue(done.stdout.startswith(
            f'== messaggio {message.name}, proprietario del file {ME}, scritto '), done.stdout)
        self.write('to-operator', message.name, forged)
        done = self.mailbox('root', 'read')
        self.assertTrue(done.stdout.startswith(
            f'== messaggio {message.name}, proprietario del file {ME}, scritto '), done.stdout)

    def test_prune_removes_only_from_done_and_only_beyond_the_threshold(self):
        # 30 days by default (the operator's choice), MAILBOX_DONE_DAYS otherwise; never a
        # message not read yet, a temporary file or a link.
        old, recent, unread, hidden = {}, {}, {}, {}
        for box in self.BOXES:
            old[box] = self.write(f'{box}/done', '20261020T090000Z-old000.txt', 'x\n', 31)
            recent[box] = self.write(f'{box}/done', '20261101T090000Z-new000.txt', 'x\n', 29)
            unread[box] = self.write(box, '20261001T090000Z-unread.txt', 'x\n', 60)
            hidden[box] = self.write(f'{box}/done', '.tmp-abcdef', 'x\n', 60)
        target = self.write('to-operator', '20261001T090000Z-target.txt', 'x\n', 60)
        link = self.box / 'to-supervisor/done/20261001T090000Z-link00.txt'
        link.symlink_to(target)
        os.utime(link, (time.time() - 60 * 86400,) * 2, follow_symlinks=False)
        done = self.mailbox('root', 'prune')
        self.assertEqual(done.returncode, 0, done.stderr)
        for box in self.BOXES:
            with self.subTest(box=box):
                self.assertFalse(old[box].exists())
                self.assertTrue(recent[box].exists())
                self.assertTrue(unread[box].exists())
                self.assertTrue(hidden[box].exists())
                self.assertIn(f'{box}/done/: tolti 1 messaggi più vecchi di 30 giorni\n',
                              done.stdout)
        self.assertTrue(link.is_symlink())
        self.assertTrue(target.exists())
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             MAILBOX_DONE_DAYS='7')
        done = self.mailbox('root', 'prune', params=params)
        self.assertEqual(done.returncode, 0, done.stderr)
        for box in self.BOXES:
            self.assertFalse(recent[box].exists())
            self.assertTrue(unread[box].exists())
        params = self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR,
                             MAILBOX_DONE_DAYS='0')
        done = self.mailbox('root', 'prune', params=params)
        self.assertEqual(done.returncode, 1)
        self.assertIn('MAILBOX_DONE_DAYS è un numero di giorni', done.stderr)
        self.params(SUPERVISOR_USER=FAKE_SUPERVISOR, COORDINATOR_USER=FAKE_COORDINATOR)
        # A done/ that is a link is not followed: the other boxes are cleaned all the same.
        (self.box / 'elsewhere').mkdir()
        kept = self.write('elsewhere', '20261001T090000Z-kept00.txt', 'x\n', 60)
        (self.box / 'to-operator/done').rename(self.box / 'to-operator/old')
        (self.box / 'to-operator/done').symlink_to(self.box / 'elsewhere')
        gone = self.write('to-supervisor/done', '20261001T090000Z-gone00.txt', 'x\n', 60)
        done = self.mailbox('root', 'prune')
        self.assertEqual(done.returncode, 1)
        self.assertIn('to-operator/done non si apre come directory', done.stderr)
        self.assertTrue(kept.exists())
        self.assertFalse(gone.exists())

    def test_the_commands_of_the_runbooks_publish_and_handle_a_message(self):
        # The blocks of the runbooks of the roles, run as written, with the script of this
        # checkout in place of the root copy (#707; the publication of #543).
        copy = re.compile(r'/usr/local/lib/devloop-supervisor/host/mailbox\.sh')
        script = f'{OPS}/host/mailbox.sh --params {self.params_file}'
        users = {'supervisor': FAKE_SUPERVISOR}
        for role in ('supervisor',):
            text = ROLE_RUNBOOKS[role].read_text()
            blocks = [textwrap.dedent(b) for b in re.findall(r'```bash\n(.*?)\n *```', text, re.S)
                      if 'mailbox.sh' in b]
            # The box of the retired coordinator is gone (#994): no block writes to it.
            self.assertEqual([b for b in blocks if 'coordinator' in b], [])
            send = next(b for b in blocks if 'send --to operator <<' in b)
            handle = next(b for b in blocks if 'mailbox.sh list' in b)
            with self.subTest(role=role):
                self.whoami.write_text(f'1000 {users[role]}\n')
                line = copy.sub(script, send).replace('<message>', 'CI rossa su #12')
                done = subprocess.run([BASH, '-c', line], capture_output=True, text=True,
                                      env=self.env(), timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr)
                message = self.box / 'to-operator' / done.stdout.strip()
                self.assertRegex(message.name, self.NAME)
                self.assertTrue(message.read_text().endswith('\n\nCI rossa su #12\n'))
                mine = self.write(f'to-{role}', '20261127T090000Z-a1b2c3.txt', 'per te\n')
                outputs = []
                for line in handle.splitlines():
                    line = copy.sub(script, line).replace('<id>', mine.name)
                    done = subprocess.run([BASH, '-c', line], capture_output=True, text=True,
                                          env=self.env(), timeout=60)
                    self.assertEqual(done.returncode, 0, done.stderr)
                    outputs.append(done.stdout)
                self.assertIn(mine.name, outputs[0])
                self.assertIn('per te\n', outputs[1])
                self.assertTrue((self.box / f'to-{role}/done' / mine.name).exists())

    def test_the_reader_works_with_only_the_permissions_of_its_acls(self):
        # #955: the reader has only the ACLs of operator_reader_acls (ops/lib.sh): --x on
        # COORDINATION_DIR, rwx on to-operator/ and -wx on to-operator/done/. The same bits on
        # the owner of the temporary mailbox give the script the reader's effective permissions:
        # list, show and done must not need to read COORDINATION_DIR nor to-operator/done/.
        reader = 'opsdry-reader'
        (self.box / 'operator-reader').write_text(f'{reader}\n')
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt',
                             'Da: supervisore, progetto brushtyler/devloop\n\nuna scelta\n')
        operator = self.box / 'to-operator'
        modes = ((self.box, 0o100), (operator, 0o700), (operator / 'done', 0o300))
        self.addCleanup(lambda: [path.chmod(0o3770 if path == self.box else 0o2770)
                                 for path, _ in reversed(modes)])
        for path, mode in modes:
            path.chmod(mode)
        done = self.mailbox(reader, 'list')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'{message.name}  proprietario {ME}  ', done.stdout)
        done = self.mailbox(reader, 'show', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('una scelta\n', done.stdout)
        self.assertTrue(message.exists())
        done = self.mailbox(reader, 'done', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('spostato in to-operator/done/', done.stdout)
        self.assertFalse(message.exists())
        # The same message again in done/ is refused, as before: the check on the name reads
        # done/ only by name, which -wx allows.
        again = self.write('to-operator', message.name, 'di nuovo\n')
        done = self.mailbox(reader, 'done', again.name)
        self.assertEqual(done.returncode, 1)
        self.assertIn('esiste già', done.stderr)
        self.assertTrue(again.exists())
        for path, _ in reversed(modes):
            path.chmod(0o3770 if path == self.box else 0o2770)
        self.assertEqual((operator / 'done' / message.name).read_text(),
                         'Da: supervisore, progetto brushtyler/devloop\n\nuna scelta\n')

    def test_the_reader_of_the_overlay_reads_and_archives_to_operator(self):
        # #955 (ADR 0013, point 8): the user that setup-supervisor.sh publishes in the mailbox
        # from [mailbox] operator_reader of the overlay reads and archives to-operator/ with
        # list, show and done; nothing else, and no other user.
        reader = 'opsdry-reader'
        published = self.box / 'operator-reader'
        message = self.write('to-operator', '20261127T090000Z-a1b2c3.txt',
                             'Da: supervisore, progetto brushtyler/devloop\n\nuna scelta\n')
        # Without the published name nothing changes: the user is no one for the script.
        for args in (('list',), ('show', message.name), ('done', message.name)):
            with self.subTest(published=False, args=args):
                done = self.mailbox(reader, *args)
                self.assertEqual(done.returncode, 1)
                self.assertIn('va eseguito come', done.stderr)
                self.assertNotIn('una scelta', done.stdout)
                self.assertTrue(message.exists())
        published.write_text(f'{reader}\n')
        # Another user is still refused, whatever it asks.
        for args in (('list', '--box', 'operator'), ('show', '--box', 'operator', message.name),
                     ('done', '--box', 'operator', message.name), ('read',)):
            with self.subTest(other=True, args=args):
                done = self.mailbox('somebody', *args)
                self.assertEqual(done.returncode, 1)
                self.assertIn('va eseguito come', done.stderr)
                self.assertNotIn('una scelta', done.stdout)
                self.assertTrue(message.exists())
        # The reader: nothing outside list, show and done of to-operator/.
        other = self.write('to-supervisor', '20261127T091000Z-d4e5f6.txt', 'del ruolo\n')
        for args, why in ((('list', '--box', 'supervisor'), 'solo to-operator/'),
                          (('show', '--box', 'supervisor', other.name), 'solo to-operator/'),
                          (('done', '--box', 'supervisor', other.name), 'solo to-operator/'),
                          (('send', '--to', 'supervisor'), 'non scrive nelle caselle'),
                          (('send', '--to', 'operator'), 'non scrive nelle caselle'),
                          (('read',), "read è dell'operatore"),
                          (('prune',), 'prune va eseguito come root')):
            with self.subTest(reader=True, args=args):
                done = self.mailbox(reader, *args, text='x\n')
                self.assertEqual(done.returncode, 1)
                self.assertIn(why, done.stderr)
                self.assertNotIn('del ruolo', done.stdout)
                self.assertTrue(message.exists())
                self.assertTrue(other.exists())
        self.assertEqual(len(self.messages('to-supervisor')), 1)
        self.assertEqual(self.messages('to-operator'), [message])
        # list, show (to-operator/ by default) and done, as a role on its own box.
        done = self.mailbox(reader, 'list')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'{message.name}  proprietario {ME}  ', done.stdout)
        done = self.mailbox(reader, 'show', '--box', 'operator', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('una scelta\n', done.stdout)
        self.assertTrue(message.exists())
        done = self.mailbox(reader, 'done', message.name)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(message.exists())
        self.assertEqual((self.box / 'to-operator/done' / message.name).read_text(),
                         'Da: supervisore, progetto brushtyler/devloop\n\nuna scelta\n')
        # The roles keep their rule: to-operator/ is not theirs.
        again = self.write('to-operator', '20261127T092000Z-g7h8i9.txt', 'ancora\n')
        done = self.mailbox('supervisor', 'done', '--box', 'operator', again.name)
        self.assertEqual(done.returncode, 1)
        self.assertIn('(#663)', done.stderr)
        self.assertTrue(again.exists())
        # A published file that is a link, names root, or is not a user name admits no one.
        target = self.tmp / 'elsewhere'
        target.write_text(f'{reader}\n')
        published.unlink()
        published.symlink_to(target)
        for content in (None, 'root\n', f'{reader} x\n', '\n'):
            if content is not None:
                published.unlink()
                published.write_text(content)
            with self.subTest(content=content):
                done = self.mailbox(reader, 'done', again.name)
                self.assertEqual(done.returncode, 1)
                self.assertIn('va eseguito come', done.stderr)
                self.assertTrue(again.exists())

    def env(self):
        return dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                    OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8')

    def test_the_migration_guide_has_the_step_on_the_host(self):
        # #707: the section the host_step names, from the operator's checkout, for every project.
        step = ROOT_STEPS.section('## Script delle caselle e pulizia di done/ (#707)')
        commands = ROOT_STEPS.commands(step, inline=False)
        for script in ('setup-supervisor.sh', 'setup-coordinator.sh'):
            for dry in (' --dry-run', ''):
                self.assertIn(f'sudo bash <checkout>/ops/host/{script} --params <parametri>{dry}',
                              commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('`MAILBOX_DONE_DAYS`', 'devloop-mailbox-prune@<progetto>.timer',
                       'il pin a mano', '**Un progetto con `SOURCE_REF`** (#687)',
                       'resta il comando a mano', '**Rollback**',
                       "**per ogni progetto dell'host** con il supervisore, con il suo file di "
                       'parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
        self.assertIn('(host/migrate.md#script-delle-caselle-e-pulizia-di-done-707)',
                      (OPS / 'README.md').read_text())

    def test_the_unit_runs_prune_as_root_daily_from_the_copy_of_the_drop_in(self):
        service = configparser.ConfigParser(interpolation=None, strict=False)
        service.read_string((OPS / 'host/devloop-mailbox-prune@.service').read_text())
        self.assertNotIn('User', service['Service'])
        self.assertEqual(service['Service']['ProtectSystem'], 'strict')
        timer = configparser.ConfigParser(interpolation=None)
        timer.read_string((OPS / 'host/devloop-mailbox-prune@.timer').read_text())
        self.assertEqual(timer['Timer']['OnCalendar'], 'daily')
        self.assertEqual(timer['Timer']['Persistent'], 'true')
        dropin = render('host/mailbox-prune-project.conf', {
            'REPO': 'brushtyler/devloop', 'COORDINATION_DIR': '/x/box',
            'MAILBOX_OPS_DIR': '/x/copy'})
        self.assertIn('ReadWritePaths=/x/box\n', dropin)
        self.assertIn('ExecStart=/usr/bin/bash /x/copy/host/mailbox.sh --params '
                      '/x/copy/params.env prune\n', dropin)


FAKE_READER = 'opsdry-reader'


class OperatorReaderSetupTests(OpsTestCase):
    """ensure_operator_reader of ops/lib.sh (#955), the step of setup-supervisor.sh that gives
    to-operator/ its reader user from [mailbox] operator_reader of the overlay: on the temporary
    mailbox, with the fakes of the host; setfacl, chown and chmod are only recorded."""

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_READER, 'opsdry-old'))
        self.box = self.tmp / 'coordination'
        for name in ('to-supervisor', 'to-coordinator', 'to-operator'):
            (self.box / name / 'done').mkdir(parents=True)
        self.state = self.tmp / 'state'
        self.state.mkdir()
        self.overlay = self.state / 'config.local.toml'
        self.params_file = self.params(STATE_DIR=str(self.state),
                                       SUPERVISOR_USER=FAKE_SUPERVISOR)
        self.published = self.box / 'operator-reader'

    def ensure(self, dry_run=False):
        if self.calls.exists():
            self.calls.unlink()
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), LC_ALL='C.UTF-8')
        done = subprocess.run(
            [BASH, '-c', f'. {shlex.quote(str(OPS / "lib.sh"))}; '
             f'PARAMS_FILE={shlex.quote(str(self.params_file))}; ops_load_params; '
             f'DRY_RUN={int(dry_run)}; ensure_operator_reader'],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout + done.stderr

    def test_without_the_key_of_the_overlay_nothing_changes(self):
        for overlay in ('repo = "brushtyler/devloop"\n', '[mailbox]\n'):
            with self.subTest(overlay=overlay):
                self.overlay.write_text(overlay)
                out = self.ensure()
                self.assertIn('nessun utente lettore di to-operator/', out)
                self.assertFalse(self.published.exists())
                self.assertEqual(self.mutating_calls(), [])

    def test_the_reader_is_published_with_its_acls(self):
        message = self.box / 'to-operator/20261127T090000Z-a1b2c3.txt'
        message.write_text('una scelta\n')
        self.overlay.write_text(f'[mailbox]\noperator_reader = "{FAKE_READER}"\n')
        out = self.ensure(dry_run=True)
        self.assertIn(f'[dry-run] scriverebbe {self.published}', out)
        self.assertFalse(self.published.exists())
        out = self.ensure()
        self.assertEqual(self.published.read_text(), f'{FAKE_READER}\n')
        operator = self.box / 'to-operator'
        calls = self.mutating_calls()
        for call in (f'setfacl -m u:{FAKE_READER}:--x {self.box}',
                     f'setfacl -m u:{FAKE_READER}:rwx {operator}',
                     f'setfacl -m u:{FAKE_READER}:-wx {operator}/done',
                     f'setfacl -m d:u:{FAKE_READER}:r-- {operator}',
                     f'setfacl -m u:{FAKE_READER}:r-- {message}'):
            self.assertIn(call, calls)
        self.assertIn('chown root:root', ' '.join(calls))
        # No ACL on the boxes of the roles, nor on done/ of to-operator/ beyond -wx.
        self.assertEqual([c for c in calls if 'to-supervisor' in c or 'to-coordinator' in c], [])
        # Published again: the file is not rewritten.
        out = self.ensure()
        self.assertIn(f'nomina già l\'utente lettore {FAKE_READER}', out)
        self.assertNotIn('chown', ' '.join(self.mutating_calls()))

    def test_a_reader_removed_from_the_overlay_loses_the_file_and_the_acls(self):
        self.published.write_text('opsdry-old\n')
        self.overlay.write_text('repo = "brushtyler/devloop"\n')
        out = self.ensure()
        self.assertFalse(self.published.exists())
        self.assertIn("l'utente lettore di to-operator/ non è più opsdry-old", out)
        operator = self.box / 'to-operator'
        self.assertEqual(sorted(self.mutating_calls()), sorted([
            f'setfacl -x u:opsdry-old {self.box}', f'setfacl -x u:opsdry-old {operator}',
            f'setfacl -x u:opsdry-old {operator}/done',
            f'setfacl -x d:u:opsdry-old {operator}']))

    def test_the_migration_guide_has_the_step_on_the_host(self):
        # The section the host_step of #955 names: the copies, the pin, the key only on the
        # operator's word, the proof as the reader and as another user, the rollback.
        step = ROOT_STEPS.section("## L'utente lettore di to-operator/ (#955)")
        commands = ROOT_STEPS.commands(step, inline=False)
        for dry in (' --dry-run', ''):
            self.assertIn('sudo bash <checkout>/ops/host/setup-supervisor.sh --params '
                          f'<parametri>{dry}', commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('operator_reader = "<utente>"', 'il pin a mano',
                       "l'agent dell'host non aggiunge la chiave da sé", '**La prova**',
                       '`va eseguito come …`', '**Rollback**', 'La chiave si scrive dopo il pin'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
        self.assertIn('(host/migrate.md#lutente-lettore-di-to-operator-955)',
                      (OPS / 'README.md').read_text())

    def test_a_user_that_is_not_a_reader_changes_nothing(self):
        for value, why in (('opsdry-missing', 'non esiste'),
                           (FAKE_SUPERVISOR, "un utente di devloop o di un ruolo"),
                           ('root', 'non è il nome di un utente'),
                           ('Not A User', 'non è il nome di un utente')):
            with self.subTest(value=value):
                self.overlay.write_text(f'[mailbox]\noperator_reader = "{value}"\n')
                out = self.ensure()
                self.assertIn(why, out)
                self.assertFalse(self.published.exists())
                self.assertEqual(self.mutating_calls(), [])


if __name__ == '__main__':
    unittest.main()
