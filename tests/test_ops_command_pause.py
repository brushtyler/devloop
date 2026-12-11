"""ops/host/devloop-command, the devloop command of the host (#588, #1022, split from
tests/test_ops.py, #977): the choice of the project and the launcher, the pause of the operator
(#685), the maintenance of the host (#705) and the roles off by order of the operator (#748),
with the resume.

The command runs here on temporary directories: a ``PATH`` of shims records any command that
would change the host (``sudo``, ``systemctl``, …), and the tests check what ran. The shared
constants, functions, ``OpsTestCase`` and ``DevloopCommandCase`` are in ``tests/helpers/ops.py``.
"""
import configparser
import os
import shlex
import shutil
import stat
import subprocess
import threading
import time
import unittest

from helpers.ops import BASH, OPS, STAT, DevloopCommandCase, render


@unittest.skipIf(BASH is None, 'bash is not installed')
class DevloopCommandPauseTests(DevloopCommandCase):
    """The devloop command of the host (#588): the project and the launcher it runs, the pause
    of the operator (#685), the maintenance of the host (#705) and the roles off (#748). The
    fakes are those of ``DevloopCommandCase``."""

    def sudo_call(self):
        """The directory sudo ran in, and its arguments; None if it did not run."""
        if not self.sudo.exists():
            return None
        cwd, *args = self.sudo.read_text().split('\0')[:-1]
        return cwd, args

    def launched(self, clone, user, project, *args):
        return (str(clone), ['-u', user, '-H', '--', '/usr/bin/env',
                             f'PATH=/home/devloop-{project}/.local/bin:/usr/bin:/bin',
                             'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                             f'{clone}/scripts/devloop-pinned', *args])

    def test_the_command_passes_with_bash_n(self):
        done = subprocess.run([BASH, '-n', str(self.command)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.command.read_text().splitlines()[0], '#!/bin/bash')

    def test_the_only_project_is_the_default(self):
        clone = self.project('_default', user='devloop')
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(),
                         self.launched(clone, 'devloop', '_default', 'pin', 'origin/main'))
        # Subcommand and arguments as they are, options of devloop's included.
        done = self.devloop('follow', 'issue-12', '--project', 'x', '--help')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), self.launched(
            clone, 'devloop', '_default', 'follow', 'issue-12', '--project', 'x', '--help'))
        # And by its name.
        done = self.devloop('--project', '_default', 'status')
        self.assertEqual(self.sudo_call(), self.launched(clone, 'devloop', '_default', 'status'))

    def test_the_project_is_chosen_with_project(self):
        widget = self.project('widget')
        gadget = self.project('gadget')
        for args, clone, name in ((('--project', 'widget'), widget, 'widget'),
                                  (('--project=gadget',), gadget, 'gadget'),
                                  (('--project', 'widget', '--'), widget, 'widget')):
            with self.subTest(args=args):
                done = self.devloop(*args, 'status')
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.sudo_call(),
                                 self.launched(clone, f'devloop-{name}', name, 'status'))

    def test_several_projects_without_project_are_refused_and_listed(self):
        self.project('widget')
        self.project('gadget')
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stderr, 'devloop: più progetti installati (gadget, widget): '
                                      'sceglierne uno con --project NOME\n')
        self.assertIsNone(self.sudo_call())
        done = self.devloop('--project', 'other', 'status')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stderr, 'devloop: il progetto other non è installato (progetti: '
                                      'gadget, widget)\n')
        for name in ('../widget', 'Widget', '_x', 'widget '):
            with self.subTest(name=name):
                done = self.devloop('--project', name, 'status')
                self.assertEqual(done.returncode, 2)
                self.assertIn('nome di progetto non valido', done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_no_project_is_refused(self):
        done = self.devloop('status')
        self.assertEqual(done.returncode, 2)
        self.assertEqual(done.stderr, f'devloop: nessun progetto installato in {self.projects} '
                                      '(setup-devloop.sh)\n')
        self.projects.rmdir()
        done = self.devloop('status')
        self.assertEqual(done.returncode, 2)
        self.assertIn('non esiste (setup-devloop.sh)', done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_the_launcher_of_the_unit_with_its_state_dir(self):
        clone = self.tmp / 'clones/widget'
        launcher = (f'/usr/bin/env -C {clone} /usr/bin/python3 /usr/local/lib/devloop/widget/'
                    'devloop-pinned --state-dir /var/lib/devloop/widget')
        self.project('widget', launcher=launcher)
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), (str(clone), [
            '-u', 'devloop-widget', '-H', '--', '/usr/bin/env',
            'PATH=/home/devloop-widget/.local/bin:/usr/bin:/bin', 'PYTHONUNBUFFERED=1',
            *launcher.split(), 'pin', 'origin/main']))

    def test_another_user_runs_it_again_with_sudo(self):
        self.project('widget')
        done = self.devloop('--project', 'widget', 'status', uid=1000)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), (str(self.tmp), [
            '--', str(self.command), '--project', 'widget', 'status']))

    def test_the_help_and_a_missing_subcommand(self):
        done = self.devloop('--help', uid=1000)
        self.assertEqual(done.returncode, 0)
        self.assertIn('Uso: devloop [--project NOME] <sottocomando> [argomenti...]', done.stdout)
        self.assertIsNone(self.sudo_call())
        self.project('widget')
        done = self.devloop('--project', 'widget')
        self.assertEqual(done.returncode, 2)
        self.assertIn('Uso: devloop', done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_files_that_others_can_change_are_refused(self):
        # Root runs what they say: a directory or a file not root's, or that others can write.
        self.project('widget')
        done = self.devloop('status', owner=1000)
        self.assertEqual(done.returncode, 2)
        self.assertIn(f'{self.projects} deve essere di root e non scrivibile da altri',
                      done.stderr)
        for path, mode in ((self.projects, 0o775), (self.projects / 'params-widget.env', 0o666)):
            with self.subTest(path=path):
                path.chmod(mode)
                done = self.devloop('status')
                self.assertEqual(done.returncode, 2)
                self.assertIn(f'{path} deve essere di root e non scrivibile da altri',
                              done.stderr)
                path.chmod(0o755 if path.is_dir() else 0o644)
        self.assertIsNone(self.sudo_call())

    def test_the_file_of_a_project_is_read_not_run(self):
        for extra, why in (('DEVLOOP_USER=root\n', "DEVLOOP_USER non valido: 'root'"),
                           ('touch /tmp/x\n', 'riga non riconosciuta: touch /tmp/x'),
                           ('PATH=/tmp\n', 'riga non riconosciuta: PATH'),
                           ('LAUNCHER_CMD=/bin/sh -c "id"\n', 'LAUNCHER_CMD non valido'),
                           ('DEVLOOP_CLONE=$(id)\n', 'DEVLOOP_CLONE non valido')):
            with self.subTest(extra=extra):
                shutil.rmtree(self.tmp / 'clones', ignore_errors=True)
                self.project('widget', extra=extra)
                done = self.devloop('status')
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
                self.assertIsNone(self.sudo_call())

    # The pause of the operator (#685) -----------------------------------------------------

    def paused_project(self, name='widget', service='devloop@widget'):
        """A project with the service and the mailbox of #685 in its file, and the directory of
        the rest of the roles. ``systemctl`` records whether the pause is there when it runs;
        ``chmod`` is the real one (the pause is 644)."""
        box = self.tmp / f'coordination-{name}'
        (box / 'rest').mkdir(parents=True)
        # Both sticky, as setup-supervisor.sh leaves them (#685).
        box.chmod(0o3770)
        (box / 'rest').chmod(0o3770)
        self.project(name, service=service, box=box)
        (self.bin / 'chmod').unlink(missing_ok=True)
        pause = box / 'rest/pause'
        self.shim('systemctl', f'''if [ -e {shlex.quote(str(pause))} ]; then at=paused; else at=running; fi
echo "systemctl $* ($at)" >> "$OPS_TEST_CALLS"''')
        return pause

    def test_pause_writes_the_pause_then_stops_the_service_and_resume_undoes_it(self):
        pause = self.paused_project()
        before = int(time.time())
        done = self.devloop('--project', 'widget', 'pause', SUDO_USER='alice')
        self.assertEqual(done.returncode, 0, done.stderr)
        start, reason = pause.read_text().split()
        self.assertLessEqual(before, int(start))
        self.assertEqual(reason, 'pausa')
        self.assertEqual(stat.S_IMODE(pause.stat().st_mode), 0o644)
        # The pause first: the roles do not wake on the stopped service, and a loop that sees it
        # starts no other tick.
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)'])
        self.assertIn('devloop: progetto widget in pausa dal ', done.stdout)
        self.assertIn('devloop: devloop@widget fermo e i ruoli in pausa; per riprendere: '
                      'devloop --project widget resume\n', done.stdout)
        # Of the launcher only the record of the measure (#838), without why and end; no
        # temporary file is left.
        self.assertEqual(self.sudo_call(), self.launched(
            self.tmp / 'clones/widget', 'devloop-widget', 'widget', 'measure', 'add', 'pause',
            '--by', 'alice'))
        self.assertEqual(sorted(p.name for p in pause.parent.iterdir()), ['pause'])
        # The resume: the pause goes first, then the service starts.
        done = self.devloop('--project', 'widget', 'resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)',
                                                 'systemctl start devloop@widget (running)'])
        self.assertIn('devloop: pausa del progetto widget tolta\n', done.stdout)
        self.assertIn('devloop: devloop@widget avviato; i ruoli in pausa si svegliano\n',
                      done.stdout)
        self.assertEqual(self.measure_calls(), ['measure add pause --by alice',
                                                'measure close pause'])
        # A resume without a pause starts the service all the same (a resume that stopped half
        # way, run again).
        done = self.devloop('--project', 'widget', 'resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('il progetto widget non era in pausa', done.stdout)

    def test_pause_records_the_measure_with_its_reason_and_end(self):
        # #838: pause with --reason and --until records the measure in the registry of the
        # state_dir, with the launcher as the devloop user; resume closes the record.
        pause = self.paused_project()
        why = "i passi sull'host di GHSA-x"
        done = self.devloop('pause', '--until', '2026-12-10', '--reason', why, SUDO_USER='alice')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(pause.exists())
        self.assertEqual(self.sudo_call()[1][9:], ['measure', 'add', 'pause', '--by', 'alice',
                                                   '--reason', why, '--until', '2026-12-10'])
        self.assertEqual(self.measure_calls(),
                         [f'measure add pause --by alice --reason {why} --until 2026-12-10'])
        # A record not written does not stop the pause: the command says how to write it.
        pause.unlink()
        (self.tmp / 'measure-fails').touch()
        done = self.devloop('pause', '--reason', 'x', SUDO_USER='alice')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(pause.exists())
        self.assertIn('la misura pause è messa ma non registrata nello state_dir: registrarla '
                      'con devloop --project widget measure add pause', done.stderr)
        done = self.devloop('resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.exists())
        self.assertIn('la registrazione della misura pause non si chiude: chiuderla con devloop '
                      '--project widget measure close pause', done.stderr)
        # Options refused, before anything changes.
        self.calls.unlink(missing_ok=True)
        for args, why in ((('pause', '--reason'), '--reason vuole un valore'),
                          (('pause', '--until', 'a\tb'), '--until vuole una riga di testo'),
                          (('pause', '--reason', ' '), '--reason vuole una riga di testo'),
                          (('pause', '--roles-off', '--why', 'x'),
                           'pause non vuole argomenti, salvo --roles-off, --reason e --until'),
                          (('resume', '--reason', 'x'), 'resume non vuole argomenti')):
            with self.subTest(args=args):
                done = self.devloop(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_a_pause_again_keeps_the_start_of_the_pause_of_root(self):
        pause = self.paused_project()
        pause.write_text('1764115200 pausa\n')
        # The file of root (a fake stat): the same pause.
        projects = shlex.quote(str(self.projects))
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$4" = {shlex.quote(str(pause))} ]; then echo 0; exit 0; fi
exec {shlex.quote(STAT)} "$@"''')
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('devloop: il progetto widget è già in pausa dal 2025-11-26T00:00:00Z\n',
                      done.stdout)
        self.assertEqual(pause.read_text(), '1764115200 pausa\n')
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)'])

    def test_a_pause_written_by_another_user_is_replaced(self):
        # A role writes in rest/: its file is no pause, and the operator's takes its place.
        pause = self.paused_project()
        pause.write_text('1 pausa\n')
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotEqual(pause.read_text(), '1 pausa\n')
        self.assertIn('devloop: progetto widget in pausa dal ', done.stdout)

    def test_pause_needs_the_sticky_bit_on_the_box_and_on_rest(self):
        # Without it, a role, which writes in both, would rename rest/ (or the pause) and the
        # pause would vanish from the path that devloop and the roles read.
        pause = self.paused_project()
        box = pause.parent.parent
        for path in (box, pause.parent):
            with self.subTest(path=path.name):
                path.chmod(0o2770)
                done = self.devloop('pause')
                self.assertEqual(done.returncode, 2)
                self.assertIn('devono avere lo sticky bit (3770), o un ruolo toglierebbe la pausa: '
                              'rieseguire setup-supervisor.sh '
                              '(ops/host/migrate.md, "La pausa dell\'operatore (#685)")',
                              done.stderr)
                self.assertFalse(pause.exists())
                path.chmod(0o3770)
        self.assertEqual(self.mutating_calls(), [])

    def test_a_directory_in_place_of_the_pause_stops_pause_before_the_service(self):
        # mv would move the pause into it, and no reader would see a pause: the command stops,
        # and the service runs on.
        pause = self.paused_project()
        pause.mkdir()
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 2)
        self.assertIn(f'{pause} è una directory, non la pausa dell\'operatore: toglierla',
                      done.stderr)
        self.assertEqual(list(pause.iterdir()), [])
        self.assertEqual(sorted(p.name for p in pause.parent.iterdir()), ['pause'])
        self.assertEqual(self.mutating_calls(), [])
        # A link to a directory is replaced, not followed: the pause is a file, and the
        # directory it pointed to stays empty.
        pause.rmdir()
        elsewhere = self.tmp / 'elsewhere'
        elsewhere.mkdir()
        pause.symlink_to(elsewhere)
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.is_symlink())
        self.assertTrue(pause.is_file())
        self.assertEqual(pause.read_text().split()[1:], ['pausa'])
        self.assertEqual(list(elsewhere.iterdir()), [])
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused)'])

    def test_only_the_operator_pauses_and_resumes(self):
        # Another user runs it again with sudo, which asks the operator's credentials: no role
        # has a rule of sudo for this command (sudoers-supervisor, sudoers-coordinator).
        pause = self.paused_project()
        for subcommand in ('pause', 'resume'):
            with self.subTest(subcommand=subcommand):
                done = self.devloop('--project', 'widget', subcommand, uid=1000)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.sudo_call(), (str(self.tmp), [
                    '--', str(self.command), '--project', 'widget', subcommand]))
                self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])
        for sudoers in ('sudoers-supervisor', 'sudoers-agent'):
            text = (OPS / 'host' / sudoers).read_text()
            self.assertNotIn('@DEVLOOP_COMMAND@', text)
            self.assertNotIn(' pause', text)
            self.assertNotIn(' resume', text)

    def test_pause_needs_the_new_file_of_the_project_and_no_arguments(self):
        # A file of the project written before #685: the other subcommands work as before.
        clone = self.project('widget')
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 2)
        self.assertIn('mancano SERVICE_NAME e COORDINATION_DIR, che pause usa: rieseguire '
                      'setup-devloop.sh', done.stderr)
        done = self.devloop('status')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(),
                         self.launched(clone, 'devloop-widget', 'widget', 'status'))
        shutil.rmtree(self.tmp / 'clones')
        self.paused_project()
        done = self.devloop('pause', 'now')
        self.assertEqual(done.returncode, 2)
        self.assertIn('pause non vuole argomenti', done.stderr)
        for extra, why in (('SERVICE_NAME=devloop;id\n', 'SERVICE_NAME non valido'),
                           ('COORDINATION_DIR=$(id)\n', 'COORDINATION_DIR non valido')):
            with self.subTest(extra=extra):
                path = self.projects / 'params-widget.env'
                path.write_text(path.read_text() + extra)
                done = self.devloop('pause')
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
                path.write_text(''.join(line for line in path.read_text().splitlines(True)
                                        if line != extra))
        # Without the directory of the rest of the roles (#684) there is no pause.
        (self.tmp / 'coordination-widget/rest').rmdir()
        done = self.devloop('pause')
        self.assertEqual(done.returncode, 2)
        self.assertIn('la directory del riposo dei ruoli', done.stderr)
        self.assertEqual(self.mutating_calls(), [])

    # The maintenance of the host (#705) ---------------------------------------------------

    SECTIONS = 'Il riposo dei ruoli (#684), La pausa dell\'operatore (#685)'

    def maintained_project(self, ack='1', stop_seconds=0):
        """A project with the service and the mailbox (#685), for the maintenance. ``systemctl``
        records what the maintenance file says when it runs, and its stop takes
        ``stop_seconds``; its ``is-active`` fails while ``self.inactive`` exists (#739: the
        loop exited right after the start); ``logger`` records its arguments."""
        box = self.tmp / 'coordination-widget'
        (box / 'rest').mkdir(parents=True)
        box.chmod(0o3770)
        (box / 'rest').chmod(0o3770)
        clone = self.project('widget', service='devloop@widget', box=box, ack=ack)
        (self.bin / 'chmod').unlink(missing_ok=True)
        self.rest = box / 'rest'
        # The overlay with [run] rest_dir, from which devloop run and devloop pin read the
        # maintenance (#729).
        self.overlay = clone / '.devloop/config.local.toml'
        self.overlay.parent.mkdir()
        self.overlay.write_text(f'[run]\nrest_dir = "{self.rest}"\n')
        maintenance = self.rest / 'maintenance'
        quoted = shlex.quote(str(maintenance))
        self.inactive = self.tmp / 'inactive'
        self.shim('systemctl', f'''if [ -e {quoted} ]; then at="$(cut -d' ' -f2,3 {quoted})"; else at=none; fi
echo "systemctl $* ($at)" >> "$OPS_TEST_CALLS"
[ "$1" = stop ] && [ "$2" = devloop@widget ] && sleep {stop_seconds}
[ "$1" = is-active ] && [ -e {shlex.quote(str(self.inactive))} ] && exit 3
exit 0''')
        self.shim('logger', f'echo "$*" >> {shlex.quote(str(self.tmp / "logger"))}')
        return maintenance

    def test_maintenance_start_creates_the_state_stops_the_service_and_counts_from_the_stop(self):
        maintenance = self.maintained_project(stop_seconds=2)
        before = int(time.time())
        done = self.devloop('--project', 'widget', 'maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        start, word, expiry, sections = maintenance.read_text().rstrip('\n').split(' ', 3)
        self.assertLessEqual(before, int(start))
        self.assertEqual((word, sections), ('manutenzione', self.SECTIONS))
        self.assertEqual(stat.S_IMODE(maintenance.stat().st_mode), 0o644)
        # The maintenance first, without the expiry while the service stops; the expiry is two
        # hours after the stop, not after the start.
        calls = self.mutating_calls()
        self.assertEqual(calls[0], 'systemctl stop devloop@widget (manutenzione -)')
        self.assertGreaterEqual(int(expiry) - int(start), 7200 + 2)
        self.assertLessEqual(int(expiry), int(time.time()) + 7200)
        # The notice of the expiry is the timer of setup-devloop.sh, not one of start: nothing
        # else changes on the host.
        self.assertEqual(calls, ['systemctl stop devloop@widget (manutenzione -)'])
        self.assertIn(f'devloop: progetto widget in manutenzione dal ', done.stdout)
        self.assertIn(f'la manutenzione scade alle ', done.stdout)
        # Nothing of the launcher, no temporary file left.
        self.assertIsNone(self.sudo_call())
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()), ['maintenance'])

    def test_maintenance_start_shows_the_roles_and_goes_on_after_the_timeout(self):
        self.maintained_project(ack='2')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('devloop: il supervisor non aspetta ancora in manutenzione\n', done.stdout)
        self.assertIn('devloop: aspetto al più 2s che supervisor confermino '
                      '(MAINTENANCE_ACK_TIMEOUT)\n', done.stdout)
        unconfirmed = ('non hanno confermato entro 2s di aspettare in manutenzione: supervisor; '
                       'la manutenzione prosegue comunque')
        # #992: the retired coordinator is neither awaited nor named.
        self.assertNotIn('coordinator', done.stdout)
        self.assertIn(unconfirmed, done.stdout)
        # The log of the system says it too.
        self.assertIn(unconfirmed, (self.tmp / 'logger').read_text())
        self.assertIn('devloop: il progetto widget è in manutenzione; alla fine del passo: '
                      'devloop --project widget maintenance end\n', done.stdout)

    def test_maintenance_start_waits_for_the_ok_of_the_roles(self):
        self.maintained_project(ack='30')
        # A state of before the maintenance is no ok; the supervisor confirms while start waits.
        (self.rest / 'supervisor').write_text('1 manutenzione\n')

        def confirm():
            (self.rest / 'supervisor').write_text(f'{int(time.time())} manutenzione\n')
            self.hold_lock('supervisor')
        timer = threading.Timer(1.5, confirm)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.time()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(time.time() - started, 25)
        self.assertIn('devloop: il supervisor non aspetta ancora in manutenzione\n', done.stdout)
        self.assertIn('devloop: il supervisor aspetta in manutenzione\n', done.stdout)
        self.assertIn('devloop: tutti i ruoli aspettano in manutenzione\n', done.stdout)
        # #992: the coordinator is retired: start does not wait for it, which never confirms.
        self.assertNotIn('coordinator', done.stdout)

    def test_maintenance_start_with_the_supervisor_waiting_does_not_wait(self):
        # The supervisor already waits in maintenance, its state and its lock: start goes on at
        # once, with a long MAINTENANCE_ACK_TIMEOUT, and no wait for the retired coordinator
        # (#992), whose old state is still in rest/.
        self.maintained_project(ack='30')
        (self.rest / 'supervisor').write_text(f'{int(time.time()) + 5} manutenzione\n')
        self.hold_lock('supervisor')
        (self.rest / 'coordinator').write_text('1 riposo\n')
        started = time.time()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertLess(time.time() - started, 10)
        self.assertIn('devloop: il supervisor aspetta già in manutenzione\n', done.stdout)
        self.assertIn('devloop: tutti i ruoli aspettano in manutenzione\n', done.stdout)
        self.assertNotIn('coordinator', done.stdout)

    def test_maintenance_start_waits_for_a_pin_in_progress(self):
        # A pin that holds the lock of the pins passed its check before the maintenance: start
        # returns only once it has ended (devloop pin checks the maintenance again under that
        # lock, just before current moves, and refuses).
        self.maintained_project()
        state = self.tmp / 'clones/widget/.devloop'
        lock = state / 'pin.lock'
        lock.touch()
        pin = subprocess.Popen(['flock', '-x', str(lock), 'sleep', '3'])
        self.addCleanup(pin.wait)
        self.addCleanup(pin.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', '-s', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock of the pins is not held')
            time.sleep(0.05)
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIsNotNone(pin.poll(), 'start returned while the pin held its lock')
        self.assertIn('devloop: un pin è in corso: aspetto al più 600s che finisca', done.stdout)
        self.assertIn('il pin in corso è finito: da qui nessun pin sposta la copia fissata',
                      done.stdout)
        # The maintenance first, then the service stopped, then the wait.
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (manutenzione -)'])
        # Without a pin in progress, no wait (the lock free, or no lock at all).
        self.calls.unlink()
        (self.rest / 'maintenance').unlink()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertNotIn('un pin è in corso', done.stdout)

    def test_maintenance_start_fails_when_the_pin_in_progress_does_not_end(self):
        # A pin still holding the lock of the pins after PIN_WAIT may have passed its last check
        # of the maintenance and move current later: start fails, the maintenance stays and the
        # service stays stopped, and the step on the host does not begin. PIN_WAIT shortened to
        # one second in the rendered command.
        text = self.command.read_text()
        self.assertIn('\nPIN_WAIT=600\n', text)
        self.command.write_text(text.replace('\nPIN_WAIT=600\n', '\nPIN_WAIT=1\n'))
        maintenance = self.maintained_project(ack='30')
        state = self.tmp / 'clones/widget/.devloop'
        lock = state / 'pin.lock'
        lock.touch()
        pin = subprocess.Popen(['flock', '-x', str(lock), 'sleep', '30'])
        self.addCleanup(pin.wait)
        self.addCleanup(pin.kill)
        deadline = time.time() + 10
        while subprocess.run(['flock', '-n', '-s', str(lock), 'true']).returncode == 0:
            self.assertLess(time.time(), deadline, 'the lock of the pins is not held')
            time.sleep(0.05)
        started = time.time()
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2, done.stdout)
        # It does not wait for the ok of the roles: it stops at the pin.
        self.assertLess(time.time() - started, 20)
        self.assertIsNone(pin.poll(), 'the pin ended before the timeout')
        self.assertIn('devloop: un pin è in corso: aspetto al più 1s che finisca', done.stdout)
        self.assertIn("il pin in corso non è finito entro 1s: può ancora spostare la copia "
                      "fissata, il passo sull'host non comincia", done.stdout)
        self.assertIn(f'maintenance start non riuscito: un pin tiene ancora {lock}', done.stderr)
        self.assertIn('devloop --project widget maintenance end', done.stderr)
        self.assertNotIn('aspetta già in manutenzione', done.stdout)
        self.assertNotIn('è in manutenzione; alla fine del passo', done.stdout)
        # The maintenance stays, with its expiry, and the service stays stopped.
        self.assertTrue(maintenance.exists())
        self.assertNotEqual(maintenance.read_text().split(' ')[2], '-')
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (manutenzione -)'])
        self.assertIn('il pin in corso non è finito entro 1s', (self.tmp / 'logger').read_text())

    def test_maintenance_start_needs_the_state_dir_of_the_project(self):
        maintenance = self.maintained_project()
        path = self.projects / 'params-widget.env'
        path.write_text(''.join(line for line in path.read_text().splitlines(True)
                                if not line.startswith('STATE_PATH=')))
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn('manca STATE_PATH, o non è valido, che maintenance start usa: rieseguire '
                      'setup-devloop.sh', done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_maintenance_start_needs_rest_dir_in_the_overlay(self):
        # #729: devloop run and devloop pin read the maintenance from [run] rest_dir of the
        # overlay. Without it, or with another directory, a service started during the
        # maintenance would tick and pin as if there were none: start refuses, naming the key,
        # before it writes anything or stops the service.
        maintenance = self.maintained_project()
        hint = (f'scrivere in [run] rest_dir = "{self.rest}" (ops/host/migrate.md, "Il riposo '
                'dei ruoli (#684)", passo 3)')
        # A '..' that os.path.normpath would drop on the text, while devloop/rest.py opens the
        # path as it is: after a missing directory it does not resolve, and after a symbolic link
        # it reaches the parent of the link's target, here another directory with its rest/.
        box = self.rest.parent
        elsewhere = self.tmp / 'elsewhere'
        (elsewhere / 'deep').mkdir(parents=True)
        (elsewhere / 'rest').mkdir()
        (box / 'jump').symlink_to(elsewhere / 'deep')
        dots = 'con un componente ".." che devloop run e devloop pin risolvono sul filesystem'
        for text, why in (
                (f'[run]\nrest_dir = "{box}/missing/../rest"\n',
                 f'ha [run] rest_dir = "{box}/missing/../rest", {dots}'),
                (f'[run]\nrest_dir = "{box}/jump/../rest"\n',
                 f'ha [run] rest_dir = "{box}/jump/../rest", {dots}'),
                ('[run]\nrest_dir = "rest"\n',
                 'ha [run] rest_dir = "rest", non la directory del riposo'),
                (None, 'non esiste o non è un file regolare, quindi non ha [run] rest_dir'),
                ('[agent_user]\nname = "devloop-agent"\n', 'non ha [run] rest_dir'),
                ('[run]\nalert_issue = 7\n', 'non ha [run] rest_dir'),
                ('[run]\nrest_dir = ""\n', 'non ha [run] rest_dir'),
                ('[run]\nrest_dir = "/elsewhere/rest"\n',
                 'ha [run] rest_dir = "/elsewhere/rest", non la directory del riposo'),
                ('[run\n', 'non si legge (un TOML non valido?)')):
            with self.subTest(overlay=text):
                if text is None:
                    self.overlay.unlink()
                else:
                    self.overlay.write_text(text)
                done = self.devloop('maintenance', 'start', self.SECTIONS)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(f'devloop: {self.overlay} {why}', done.stderr)
                self.assertIn('devloop run e devloop pin non leggerebbero la manutenzione, che '
                              'non si apre', done.stderr)
                self.assertIn(hint, done.stderr)
                self.assertFalse(maintenance.exists())
                self.assertEqual(self.mutating_calls(), [])
        # The same directory, written with a trailing slash, is rest_dir.
        self.overlay.write_text(f'[run]\nrest_dir = "{self.rest}/"\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(maintenance.exists())

    def test_maintenance_start_refuses_an_open_maintenance_or_pause(self):
        maintenance = self.maintained_project()
        pause = self.rest / 'pause'
        self.as_root(maintenance, pause)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn('il progetto widget è già in manutenzione (dal 2025-11-26T00:00:00Z, '
                      'sezioni: Il riposo (#684), scadenza 2025-11-26T02:00:00Z): chiuderla con '
                      'devloop --project widget maintenance end', done.stderr)
        self.assertEqual(maintenance.read_text(),
                         '1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        maintenance.unlink()
        pause.write_text('1764115200 pausa\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn('il progetto widget è in pausa dal 2025-11-26T00:00:00Z: la manutenzione '
                      'non si apre durante la pausa dell\'operatore', done.stderr)
        self.assertFalse(maintenance.exists())
        pause.unlink()
        # A file of another user in its place: created exclusively, the command stops.
        self.as_root()
        maintenance.write_text('1 manutenzione - x\n')
        done = self.devloop('maintenance', 'start', self.SECTIONS)
        self.assertEqual(done.returncode, 2)
        self.assertIn("c'è ma non è una manutenzione di root: toglierlo", done.stderr)
        self.assertEqual(maintenance.read_text(), '1 manutenzione - x\n')
        self.assertEqual(self.mutating_calls(), [])
        # The sections: one argument, a line of text.
        maintenance.unlink()
        for args, why in ((('start',), 'maintenance start vuole le sezioni'),
                          (('start', 'a', 'b'), 'maintenance start vuole le sezioni'),
                          (('start', 'a\nb'), 'le sezioni sono una riga di testo'),
                          (('start', '   '), 'le sezioni sono una riga di testo'),
                          (('now',), 'maintenance vuole start'),
                          (('end', 'now'), 'maintenance end non vuole argomenti')):
            with self.subTest(args=args):
                done = self.devloop('maintenance', *args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_maintenance_end_removes_it_and_starts_the_service_unless_paused(self):
        maintenance = self.maintained_project()
        pause = self.rest / 'pause'
        self.as_root(maintenance, pause)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        # The wait after the start (#739), recorded instead of slept.
        self.shim('sleep', 'echo "sleep $*" >> "$OPS_TEST_CALLS"')
        started = ['systemctl start devloop@widget (none)', 'sleep 5',
                   'systemctl is-active --quiet devloop@widget (none)']
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), started)
        self.assertIn('devloop: manutenzione del progetto widget tolta (dal '
                      '2025-11-26T00:00:00Z, sezioni: Il riposo (#684)', done.stdout)
        self.assertIn('devloop: devloop@widget avviato e attivo dopo 5 secondi; i ruoli in '
                      'manutenzione si svegliano\n', done.stdout)
        # A pause of the operator in the meantime wins: the service stays stopped.
        self.calls.unlink()
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        pause.write_text('1764118800 pausa\n')
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(maintenance.exists())
        self.assertTrue(pause.exists())
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn('la pausa dell\'operatore vince, devloop@widget resta fermo', done.stdout)
        # And the resume of that pause does not start the service during a maintenance.
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        done = self.devloop('resume')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(pause.exists())
        self.assertTrue(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])
        self.assertIn('devloop@widget resta fermo fino a devloop --project widget maintenance '
                      'end', done.stdout)
        # Without a maintenance, end starts the service all the same (an end run again).
        maintenance.unlink()
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('il progetto widget non era in manutenzione', done.stdout)
        self.assertEqual(self.mutating_calls(), started)

    def test_maintenance_end_fails_when_the_service_does_not_stay_active(self):
        # Type=simple (#739): systemctl start succeeds as soon as the process starts, also when
        # the loop exits right after with an error. end waits 5 seconds and checks is-active.
        maintenance = self.maintained_project()
        self.as_root(maintenance)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        self.shim('sleep', 'echo "sleep $*" >> "$OPS_TEST_CALLS"')
        self.inactive.touch()
        done = self.devloop('maintenance', 'end')
        self.assertEqual(done.returncode, 2, done.stdout)
        # The maintenance is removed all the same: the procedure for a failed end reopens it.
        self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [
            'systemctl start devloop@widget (none)', 'sleep 5',
            'systemctl is-active --quiet devloop@widget (none)'])
        self.assertNotIn('avviato', done.stdout)
        self.assertIn('devloop: devloop@widget non è attivo 5 secondi dopo l\'avvio: la '
                      'manutenzione è tolta, il servizio no; controllare run.log dello state_dir '
                      'e journalctl -u devloop@widget\n', done.stderr)
        self.assertIn('progetto widget: devloop@widget non è attivo 5 secondi dopo',
                      (self.tmp / 'logger').read_text())

    def test_the_expiry_tells_the_operator_with_devloop_notify(self):
        # The timer of setup-devloop.sh runs maintenance expired every 5 minutes, also after a
        # reboot: the notice does not depend on maintenance start.
        maintenance = self.maintained_project()
        self.as_root(maintenance)
        now = int(time.time())
        # No maintenance, or one not expired yet (also one whose service is being stopped):
        # nothing, in silence.
        for text in (None, f'{now - 60} manutenzione {now + 7000} Il riposo (#684)\n',
                     f'{now - 60} manutenzione - Il riposo (#684)\n'):
            with self.subTest(maintenance=text):
                maintenance.unlink(missing_ok=True)
                if text:
                    maintenance.write_text(text)
                done = self.devloop('maintenance', 'expired')
                self.assertEqual((done.returncode, done.stdout), (0, ''), done.stderr)
                self.assertIsNone(self.sudo_call())
        maintenance.write_text(f'{now - 7300} manutenzione {now - 100} Il riposo (#684)\n')
        # Each run passes the same key: devloop notify sends it at most once per interval of
        # [notify], and tries again after it when a send failed.
        for _ in range(2):
            done = self.devloop('maintenance', 'expired')
            self.assertEqual(done.returncode, 0, done.stderr)
            cwd, args = self.sudo_call()
            self.assertEqual(args[:9], ['-u', 'devloop-widget', '-H', '--', '/usr/bin/env',
                                        'PATH=/home/devloop-widget/.local/bin:/usr/bin:/bin',
                                        'PYTHONUNBUFFERED=1', '/usr/bin/python3',
                                        f'{self.tmp}/clones/widget/scripts/devloop-pinned'])
            self.assertEqual(args[9:12], ['notify', '--key',
                                          f'maintenance-expired:widget:{now - 7300}'])
            self.assertIn('La manutenzione dell\'host del progetto widget', args[12])
            self.assertIn('per le sezioni Il riposo (#684), è scaduta', args[12])
            self.assertIn('devloop --project widget maintenance end', args[12])
        done = self.devloop('maintenance', 'expired', str(now - 7300))
        self.assertEqual(done.returncode, 2)
        self.assertIn('maintenance expired non vuole argomenti', done.stderr)

    def test_the_timer_of_the_expiry_runs_the_devloop_command_as_root(self):
        units = {name: configparser.ConfigParser(interpolation=None, strict=False)
                 for name in ('service', 'timer')}
        for name, parser in units.items():
            parser.read_string(render(f'host/devloop-maintenance@.{name}',
                                      {'DEVLOOP_COMMAND': '/usr/local/sbin/devloop'}))
        service, timer = units['service'], units['timer']
        # The check of the temporary measures first (#838), its outcome ignored, then that of
        # the maintenance.
        text = render('host/devloop-maintenance@.service',
                      {'DEVLOOP_COMMAND': '/usr/local/sbin/devloop'})
        self.assertEqual([line for line in text.splitlines() if line.startswith('ExecStart=')], [
            'ExecStart=-/usr/local/sbin/devloop --project %i measure check',
            'ExecStart=/usr/local/sbin/devloop --project %i maintenance expired'])
        self.assertEqual(service['Service']['Type'], 'oneshot')
        self.assertNotIn('User', service['Service'])
        self.assertEqual((timer['Timer']['OnBootSec'], timer['Timer']['OnUnitActiveSec']),
                         ('2min', '5min'))
        self.assertEqual(timer['Install']['WantedBy'], 'timers.target')

    def test_the_notice_of_the_watchdog_of_the_roles_goes_to_devloop_notify(self):
        # #744: after each check that succeeds, the unit of root of the watchdog runs watchdog
        # alarm with the state of the watchdog; root reads there only the watchdog's notice.
        units = {}
        for name in ('devloop-role-watchdog@.service', 'devloop-role-watchdog-notify@.service'):
            units[name] = configparser.ConfigParser(interpolation=None, strict=False)
            units[name].read_string(render(f'host/{name}',
                                           {'DEVLOOP_COMMAND': '/usr/local/sbin/devloop'}))
        self.assertEqual(units['devloop-role-watchdog@.service']['Unit']['OnSuccess'],
                         'devloop-role-watchdog-notify@%i.service')
        notify_unit = units['devloop-role-watchdog-notify@.service']['Service']
        self.assertEqual(notify_unit['ExecStart'], '/usr/local/sbin/devloop --project %i watchdog '
                                                   'alarm %S/devloop-role-watchdog/%i')
        self.assertEqual(notify_unit['Type'], 'oneshot')
        self.assertNotIn('User', notify_unit)

        clone = self.project('widget', service='devloop@widget', box=self.tmp / 'box')
        (clone / '.devloop').mkdir()
        (clone / '.devloop/config.local.toml').write_text('[notify]\nbackend = "telegram"\n')
        state = self.tmp / 'watchdog-state'
        state.mkdir()
        alarm = state / 'operator'
        for args in (('watchdog',), ('watchdog', 'alarm'), ('watchdog', 'expired', str(state)),
                     ('watchdog', 'alarm', str(state), 'x')):
            with self.subTest(args=args):
                done = self.devloop(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn('watchdog vuole alarm', done.stderr)
                self.assertIsNone(self.sudo_call())
        (self.tmp / 'state-link').symlink_to(state)
        for directory in ('watchdog-state', str(self.tmp / 'missing'),
                          str(self.tmp / 'state-link')):
            with self.subTest(directory=directory):
                done = self.devloop('watchdog', 'alarm', directory)
                self.assertEqual(done.returncode, 2)
                self.assertIn('non è la directory dello stato del watchdog', done.stderr)
        # No notice: nothing, in silence.
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, '', ''))
        self.assertIsNone(self.sudo_call())
        # Not the watchdog's own file: a link, a second name, too long, or of another owner.
        secret = self.tmp / 'secret'
        secret.write_text('1700000000 a secret of root\n')
        alarm.symlink_to(secret)
        cases = {'link': lambda: None,
                 'second name': lambda: (alarm.unlink(), os.link(secret, alarm)),
                 'too long': lambda: (alarm.unlink(), alarm.write_text('1 ' + 'x' * 5000)),
                 'another owner': lambda: self.as_root(state)}
        for case, prepare in cases.items():
            with self.subTest(case=case):
                prepare()
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 2)
                self.assertIn("non è l'avviso del watchdog", done.stderr)
                self.assertIsNone(self.sudo_call())
        self.as_root()
        for text in ('no-number il coordinatore è fermo\n', '1700000000\n', '1700000000   \n'):
            with self.subTest(text=text):
                alarm.write_text(text)
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 2)
                self.assertIn('non è nella forma', done.stderr)
                self.assertIsNone(self.sudo_call())
        # The notice, to devloop notify as the devloop user, with the key of its start; control
        # characters become spaces.
        alarm.write_text('1700000000 watchdog dei ruoli: il coordinatore\tè fermo\n')
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("l'avviso all'operatore del watchdog dei ruoli del progetto widget, dalle "
                      '2023-11-14T22:13:20Z, con devloop notify', done.stdout)
        self.assertEqual(self.sudo_call(), self.launched(
            clone, 'devloop-widget', 'widget', 'notify', '--key', 'roles-stopped:widget:1700000000',
            'watchdog dei ruoli: il coordinatore è fermo'))
        # Without [notify] in the overlay, or without the overlay: a line, and nothing sent.
        for overlay in ('language = "it"\n', '[notify]\n', None):
            with self.subTest(overlay=overlay):
                path = clone / '.devloop/config.local.toml'
                path.unlink(missing_ok=True)
                if overlay is not None:
                    path.write_text(overlay)
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertIn("l'overlay non ha [notify], l'avviso è solo in to-operator/ della "
                              'casella e nel journal del watchdog: watchdog dei ruoli: il '
                              'coordinatore è fermo', done.stdout)
                self.assertIsNone(self.sudo_call())
        # An overlay that does not parse is devloop notify's to judge.
        (clone / '.devloop/config.local.toml').write_text('[notify\n')
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call()[1][9:11], ['notify', '--key'])
        # setup-devloop.sh installs both and enables the timer of the project.
        setup = (OPS / 'host/setup-devloop.sh').read_text()
        self.assertIn('run systemctl enable --now "$MAINTENANCE_UNIT.timer"', setup)

    def test_the_notice_of_the_watchdog_replaced_after_the_checks_is_not_read(self):
        # #744, R1-1: the watchdog owns its directory and can replace operator between the
        # checks and the read. root opens it without following links and checks the open file:
        # a link put there after the check of the owner is refused, its target never read.
        clone = self.project('widget', service='devloop@widget', box=self.tmp / 'box')
        (clone / '.devloop').mkdir()
        (clone / '.devloop/config.local.toml').write_text('[notify]\nbackend = "telegram"\n')
        state = self.tmp / 'watchdog-state'
        state.mkdir()
        alarm = state / 'operator'
        secret = self.tmp / 'secret'
        secret.write_text('1700000000 SENTINELLA_PRIVATA_NON_AVVISO\n')
        projects = shlex.quote(str(self.projects))
        cases = {'link': f'ln -sfn {shlex.quote(str(secret))} {shlex.quote(str(alarm))}',
                 'second name': f'rm -f {shlex.quote(str(alarm))} && '
                                f'ln {shlex.quote(str(secret))} {shlex.quote(str(alarm))}',
                 'too long': f'printf "1 %05000d\\n" 0 > {shlex.quote(str(alarm))}.new && '
                             f'mv -f {shlex.quote(str(alarm))}.new {shlex.quote(str(alarm))}'}
        for case, swap in cases.items():
            with self.subTest(case=case):
                alarm.unlink(missing_ok=True)
                alarm.write_text('1700000000 watchdog dei ruoli: il coordinatore è fermo\n')
                # stat swaps the notice when it is asked the owner of the directory; the
                # projects as setUp shows them.
                self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "0 $({shlex.quote(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$3" = -- ] && [ "$4" = {shlex.quote(str(state))} ]; then
    {swap}
fi
exec {shlex.quote(STAT)} "$@"''')
                done = self.devloop('watchdog', 'alarm', str(state))
                self.assertEqual(done.returncode, 2)
                self.assertIn("non è l'avviso del watchdog", done.stderr)
                self.assertNotIn('SENTINELLA', done.stdout + done.stderr)
                self.assertIsNone(self.sudo_call())
        # A fifo in its place does not hold root: refused at once.
        alarm.unlink()
        os.mkfifo(alarm)
        self.as_root()
        done = self.devloop('watchdog', 'alarm', str(state))
        self.assertEqual(done.returncode, 2)
        self.assertIn("non è l'avviso del watchdog", done.stderr)
        self.assertIsNone(self.sudo_call())

    def test_the_pin_of_the_host_command_passes_during_the_maintenance(self):
        # devloop pin refuses in maintenance (devloop/rest.py), but the pin of the step on the
        # host, from this command as root, carries the start of the maintenance.
        maintenance = self.maintained_project()
        clone = self.tmp / 'clones/widget'
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(),
                         self.launched(clone, 'devloop-widget', 'widget', 'pin', 'origin/main'))
        self.as_root(maintenance)
        maintenance.write_text('1764115200 manutenzione 1764122400 Il riposo (#684)\n')
        done = self.devloop('pin', 'origin/main')
        self.assertEqual(done.returncode, 0, done.stderr)
        cwd, args = self.sudo_call()
        self.assertEqual(args[:7], ['-u', 'devloop-widget', '-H', '--', '/usr/bin/env',
                                    'PATH=/home/devloop-widget/.local/bin:/usr/bin:/bin',
                                    'PYTHONUNBUFFERED=1'])
        self.assertEqual(args[7], 'DEVLOOP_MAINTENANCE_PIN=1764115200')
        self.assertEqual(args[-2:], ['pin', 'origin/main'])
        self.assertIn("il pin del passo sull'host, durante la manutenzione", done.stderr)
        # Any other subcommand, and a file not of root, without it.
        done = self.devloop('status')
        self.assertNotIn('DEVLOOP_MAINTENANCE_PIN=1764115200', self.sudo_call()[1])
        self.as_root()
        done = self.devloop('pin', 'origin/main')
        self.assertNotIn('DEVLOOP_MAINTENANCE_PIN=1764115200', self.sudo_call()[1])

    def test_only_the_operator_runs_the_maintenance(self):
        maintenance = self.maintained_project()
        for args in (('start', self.SECTIONS), ('end',)):
            with self.subTest(args=args):
                done = self.devloop('maintenance', *args, uid=1000)
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(self.sudo_call(), (str(self.tmp), [
                    '--', str(self.command), 'maintenance', *args]))
                self.assertFalse(maintenance.exists())
        self.assertEqual(self.mutating_calls(), [])
        for sudoers in ('sudoers-supervisor', 'sudoers-agent'):
            self.assertNotIn('maintenance', (OPS / 'host' / sudoers).read_text())

    # The roles off by order of the operator (#748) ----------------------------------------

    def confirm(self, role):
        """``role`` waits in pause: the state of its wake-up, after the start of the pause, and
        its lock held."""
        (self.rest / role).write_text(f'{int(time.time()) + 5} pausa\n')
        self.hold_lock(role)

    def test_pause_roles_off_waits_for_the_pause_of_the_roles_then_closes_their_sessions(self):
        self.roles_project()
        supervisor = self.open_session('supervisor')
        # #992: a session of the retired coordinator left on the host is not the command's: it
        # neither waits for it nor closes it.
        coordinator = self.open_session('coordinator')
        # The session of the same user for another project stays.
        other = self.open_session('supervisor', name='gadget')
        timer = threading.Timer(1.5, self.confirm, ('supervisor',))
        timer.start()
        self.addCleanup(timer.cancel)
        before = int(time.time())
        done = self.devloop('--project', 'widget', 'pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The pause, the service stopped, the ok of the supervisor, then its session closed, and
        # only then the state.
        self.assertEqual(self.mutating_calls(), [
            'systemctl stop devloop@widget (paused, roles on)',
            'kill-session supervisor-set =devloop-supervisor-widget'])
        off = self.rest / 'roles-off'
        start, word, *roles = off.read_text().split()
        self.assertLessEqual(before, int(start))
        self.assertEqual((word, roles), ('ruoli-spenti', ['supervisor']))
        self.assertEqual(stat.S_IMODE(off.stat().st_mode), 0o644)
        self.assertFalse(supervisor.exists())
        self.assertTrue(coordinator.exists())
        self.assertTrue(other.exists())
        self.assertIn('devloop: aspetto al più 300s che supervisor confermino la pausa',
                      done.stdout)
        self.assertIn('devloop: il supervisor aspetta in pausa\n', done.stdout)
        self.assertIn('devloop: sessione devloop-supervisor-widget di supervisor-set chiusa\n',
                      done.stdout)
        self.assertIn("devloop: ruoli del progetto widget spenti per ordine dell'operatore dal ",
                      done.stdout)
        self.assertIn('(sessioni chiuse: supervisor)\n', done.stdout)
        self.assertIn('devloop: devloop@widget fermo e i ruoli spenti; per riprendere: devloop '
                      '--project widget resume, che riavvia le sessioni\n', done.stdout)
        self.assertNotIn('coordinator', done.stdout + done.stderr)
        # No temporary file left.
        self.assertEqual(sorted(p.name for p in self.rest.iterdir()),
                         ['pause', 'roles-off', 'supervisor', 'supervisor.lock'])

    def test_pause_roles_off_without_the_ok_of_a_role_closes_no_session(self):
        self.roles_project(wait=1)
        session = self.open_session('supervisor')
        # A wait in pause of before the pause is no ok.
        (self.rest / 'supervisor').write_text('1 pausa\n')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('devloop: il supervisor non ha confermato la pausa: entrarci con sudo -u '
                      'supervisor-set -H tmux attach -t devloop-supervisor-widget\n', done.stderr)
        self.assertIn('non hanno confermato la pausa entro 1s: supervisor; nessuna sessione '
                      'chiusa: il progetto widget resta in pausa con i ruoli accesi. Ripetere '
                      'devloop --project widget pause --roles-off', done.stderr)
        # No forced close: the pause stays, without the state.
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@widget (paused, roles on)'])
        self.assertTrue(session.exists())
        self.assertTrue((self.rest / 'pause').exists())
        self.assertFalse((self.rest / 'roles-off').exists())

    def test_pause_roles_off_takes_absent_sessions_as_closed_and_stops_at_one_that_stays(self):
        self.roles_project(name='_default')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: nessuna sessione devloop-supervisor di supervisor-set: il '
                      'supervisor è già spento\n', done.stdout)
        self.assertIn('(sessioni chiuse: nessuna)\n', done.stdout)
        self.assertEqual((self.rest / 'roles-off').read_text().split()[1:], ['ruoli-spenti', '-'])
        self.assertEqual(self.mutating_calls(), ['systemctl stop devloop@_default (paused, roles on)'])
        # A session that tmux kill-session does not close: no state, the pause stays.
        (self.rest / 'roles-off').unlink()
        self.calls.unlink()
        session = self.open_session('supervisor', name='_default', stuck=True)
        self.confirm('supervisor')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('la sessione devloop-supervisor di supervisor-set non si è chiusa (tmux '
                      'kill-session): il progetto _default resta in pausa, i ruoli non sono '
                      'spenti', done.stderr)
        self.assertEqual(self.mutating_calls(), [
            'systemctl stop devloop@_default (paused, roles on)',
            'kill-session supervisor-set =devloop-supervisor'])
        self.assertTrue(session.exists())
        # Only the record of the close (R1-1), which nobody takes for the roles off.
        self.assertEqual((self.rest / 'roles-off').read_text().split()[1:],
                         ['ruoli-in-chiusura', 'supervisor'])
        self.assertTrue((self.rest / 'pause').exists())

    def test_a_close_not_ended_keeps_the_sessions_already_closed_for_the_retry_and_resume(self):
        # R1-1: the supervisor's session does not close. The record of root keeps it: the retry
        # closes it and writes it as off, and resume starts it again.
        self.roles_project()
        supervisor = self.open_session('supervisor', stuck=True)
        self.confirm('supervisor')
        off = self.rest / 'roles-off'
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn('la sessione devloop-supervisor-widget di supervisor-set non si è chiusa',
                      done.stderr)
        self.assertIn(f'(il registro {off} tiene le sessioni già chiuse, che anche resume '
                      'riavvia)', done.stderr)
        self.assertTrue(supervisor.exists())
        start, word, *roles = off.read_text().split()
        self.assertEqual((word, roles), ('ruoli-in-chiusura', ['supervisor']))
        self.as_root(self.rest / 'pause', off)
        # The retry, once the session closes: in the state, with the start of the record.
        (self.sessions / 'supervisor-set/devloop-supervisor-widget.stuck').unlink()
        self.calls.unlink()
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: una chiusura dei ruoli del progetto widget non è finita', done.stdout)
        self.assertEqual(off.read_text().split(), [start, 'ruoli-spenti', 'supervisor'])
        self.assertFalse(supervisor.exists())
        self.as_root(self.rest / 'pause', off)
        self.calls.unlink()
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        # resume after the failure, without the retry: the closed session starts again, and the
        # record goes.
        off.write_text(f'{start} ruoli-in-chiusura supervisor\n')
        (self.rest / 'pause').write_text(f'{start} pausa\n')
        self.as_root(self.rest / 'pause', off)
        self.calls.unlink()
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('riavvio le sessioni chiuse', done.stdout)
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        self.assertFalse(off.exists())

    def test_a_record_of_before_992_with_the_coordinator_serves_only_the_supervisor(self):
        # #992: a record or a state of the roles off written before, which names the retired
        # coordinator too, still holds; the retry writes the supervisor alone, without touching a
        # session of the coordinator left on the host, and resume starts only the supervisor.
        self.roles_project()
        start = int(time.time()) - 600
        off = self.rest / 'roles-off'
        off.write_text(f'{start} ruoli-in-chiusura supervisor coordinator\n')
        (self.rest / 'pause').write_text(f'{start} pausa\n')
        self.as_root(self.rest / 'pause', off)
        coordinator = self.open_session('coordinator')
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: una chiusura dei ruoli del progetto widget non è finita', done.stdout)
        self.assertEqual(off.read_text().split(), [str(start), 'ruoli-spenti', 'supervisor'])
        self.assertTrue(coordinator.exists())
        self.assertNotIn('kill-session', ' '.join(self.mutating_calls()))
        for record in ('ruoli-spenti supervisor coordinator', 'ruoli-in-chiusura coordinator'):
            with self.subTest(record=record):
                off.write_text(f'{start} {record}\n')
                (self.rest / 'pause').write_text(f'{start} pausa\n')
                self.as_root(self.rest / 'pause', off)
                self.calls.unlink(missing_ok=True)
                done = self.devloop('resume', SUDO_UID=str(os.getuid()))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                starts = ([f'start-role --params {self.copy}/params.env supervisor '
                           '(paused, roles off)'] if 'supervisor' in record else [])
                self.assertEqual(self.mutating_calls(),
                                 starts + ['systemctl start devloop@widget (running, roles on)'])
                self.assertFalse(off.exists())
                self.assertFalse((self.rest / 'pause').exists())

    def test_pause_roles_off_needs_the_users_of_the_roles(self):
        # A file of the project written before #748: pause --roles-off stops before the pause.
        pause = self.paused_project()
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2)
        self.assertIn('manca SUPERVISOR_USER, o non è valido, che pause --roles-off usa: '
                      'rieseguire setup-devloop.sh (ops/host/migrate.md, "I ruoli spenti per '
                      'ordine dell\'operatore (#748)")', done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])
        for args, why in ((('pause', '--roles'), 'pause non vuole argomenti, salvo --roles-off'),
                          (('resume', '--roles-off'), 'resume non vuole argomenti')):
            with self.subTest(args=args):
                done = self.devloop(*args)
                self.assertEqual(done.returncode, 2)
                self.assertIn(why, done.stderr)
        self.assertFalse(pause.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_pause_roles_off_is_refused_in_maintenance(self):
        # In maintenance the roles wait in maintenance, not in pause: nothing changes.
        self.roles_project()
        session = self.open_session('supervisor')
        maintenance = self.rest / 'maintenance'
        maintenance.write_text(f'{int(time.time())} manutenzione - Sezione\n')
        self.as_root(maintenance)
        done = self.devloop('pause', '--roles-off')
        self.assertEqual(done.returncode, 2)
        self.assertIn('i ruoli aspettano in manutenzione, non in pausa, e non si spengono',
                      done.stderr)
        self.assertFalse((self.rest / 'pause').exists())
        self.assertTrue(session.exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_resume_restarts_the_sessions_closed_by_the_roles_off_then_ends_the_pause(self):
        self.roles_project()
        self.roles_off_of_root('supervisor')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The sessions first, in pause and with the roles off: nobody reports them while they
        # start; then the state and the pause go, and the service starts. Only the roles whose
        # session the roles off closed.
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        self.assertFalse((self.rest / 'roles-off').exists())
        self.assertFalse((self.rest / 'pause').exists())
        self.assertIn(f'devloop: riavvio il supervisor: {self.checkout}/ops/host/start-role.sh\n',
                      done.stdout)
        self.assertIn('devloop: stato dei ruoli spenti del progetto widget tolto\n', done.stdout)
        self.assertIn('devloop: pausa del progetto widget tolta\n', done.stdout)
        # A session already open does not start again.
        self.calls.unlink()
        self.roles_off_of_root()
        self.open_session('supervisor')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('devloop: la sessione devloop-supervisor-widget del supervisor è già '
                      'aperta: non la riavvio\n', done.stdout)
        self.assertEqual(self.mutating_calls(),
                         ['systemctl start devloop@widget (running, roles on)'])

    def test_resume_of_a_pause_without_the_roles_off_of_root_starts_no_session(self):
        self.roles_project()
        start = int(time.time()) - 600
        pause = self.rest / 'pause'
        off = self.rest / 'roles-off'
        # The pause alone: as before #748.
        pause.write_text(f'{start} pausa\n')
        self.as_root(pause)
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl start devloop@widget (running, roles on)'])
        self.assertNotIn('ruoli spenti', done.stdout)
        self.assertNotIn('riavvio', done.stdout)
        # A roles off that a role wrote (not root's) starts nothing as root, and goes.
        self.calls.unlink()
        pause.write_text(f'{start} pausa\n')
        off.write_text(f'{start} ruoli-spenti supervisor coordinator\n')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl start devloop@widget (running, roles on)'])
        self.assertFalse(off.exists())
        self.assertFalse(pause.exists())

    def test_resume_says_how_to_start_again_a_role_that_does_not_start(self):
        self.roles_project()
        self.roles_off_of_root()
        (self.failing / 'supervisor').touch()
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 2, done.stdout)
        # The resume ends all the same: the state and the pause go, the service starts.
        self.assertEqual(self.mutating_calls(), [
            f'start-role --params {self.copy}/params.env supervisor (paused, roles off)',
            'systemctl start devloop@widget (running, roles on)'])
        self.assertFalse((self.rest / 'roles-off').exists())
        self.assertFalse((self.rest / 'pause').exists())
        self.assertIn('devloop: le sessioni di supervisor non sono ripartite: la pausa è tolta, '
                      'avviarle a mano (il watchdog dei ruoli le segnala finché non ripartono):\n'
                      f'  sudo bash {self.checkout}/ops/host/start-role.sh --params '
                      f'{self.copy}/params.env supervisor\n', done.stderr)

    def test_resume_runs_start_role_only_from_a_checkout_of_root_or_of_the_operator(self):
        if os.getuid() == 0:
            self.skipTest('the checkout of the tests would be root\'s')
        self.roles_project()
        script = f'{self.checkout}/ops/host/start-role.sh'
        retry = f'  sudo bash {script} --params {self.copy}/params.env supervisor\n'
        # The checkout is the user's of the tests: run by root directly, nobody's but root's
        # counts; with sudo, the operator's (SUDO_UID) too, unless the group or others write it.
        host = self.checkout / 'ops/host'
        for environ, mode, refused in (({}, 0o755, self.checkout),
                                       ({'SUDO_UID': str(os.getuid() + 1)}, 0o755, self.checkout),
                                       ({'SUDO_UID': str(os.getuid())}, 0o775, host)):
            with self.subTest(environ=environ, mode=oct(mode)):
                host.chmod(mode)
                self.calls.unlink(missing_ok=True)
                self.roles_off_of_root('supervisor')
                done = self.devloop('resume', **environ)
                self.assertEqual(done.returncode, 2, done.stdout)
                self.assertIn(f"devloop: non riavvio il supervisor: {refused} non c'è, o non è di "
                              "root o dell'operatore, o il gruppo o altri lo scrivono", done.stderr)
                self.assertIn(retry, done.stderr)
                self.assertEqual(self.mutating_calls(),
                                 ['systemctl start devloop@widget (running, roles on)'])
        host.chmod(0o755)
        # Without ROLES_CHECKOUT, resume says the command with the checkout to choose.
        path = self.projects / 'params-widget.env'
        path.write_text(path.read_text().replace(f'ROLES_CHECKOUT={self.checkout}\n',
                                                 'ROLES_CHECKOUT=\n'))
        self.calls.unlink()
        self.roles_off_of_root('supervisor')
        done = self.devloop('resume', SUDO_UID=str(os.getuid()))
        self.assertEqual(done.returncode, 2, done.stdout)
        self.assertIn("non riavvio il supervisor: manca ROLES_CHECKOUT, il checkout "
                      "dell'operatore da cui riavviarle", done.stderr)
        self.assertIn(f'  sudo bash <checkout>/ops/host/start-role.sh --params '
                      f'{self.copy}/params.env supervisor\n', done.stderr)
        self.assertEqual(self.mutating_calls(), ['systemctl start devloop@widget (running, roles on)'])

    def test_only_the_operator_turns_the_roles_off_and_on(self):
        # No role has a rule of sudo for the devloop command: the roles off are root's, as the
        # pause.
        self.roles_project()
        done = self.devloop('pause', '--roles-off', uid=1000)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.sudo_call(), (str(self.tmp), [
            '--', str(self.command), 'pause', '--roles-off']))
        self.assertEqual(self.mutating_calls(), [])
        for sudoers in ('sudoers-supervisor', 'sudoers-agent'):
            text = (OPS / 'host' / sudoers).read_text()
            self.assertNotIn('roles-off', text)
            self.assertNotIn('@DEVLOOP_COMMAND@', text)
