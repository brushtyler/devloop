"""The monitor of the supervisor kept active during an interactive question (#1217).

After a wake delivered to the supervisor, its session can stop on an interactive question of the
CLI (on 30 December, the refusal of Auto-review): no wake-up waits, while ``devloop run`` keeps
writing events. ``ops/host/role-sentinel.sh``, the monitor without a model or keys, keeps
detecting the new events and the messages, with its own cursor, and records them in
``rest/supervisor.pending`` (``ops_pending`` of ``ops/lib.sh``) until the session takes them in
charge by launching ``ops/host/role-wait.sh`` again; it consumes nothing, so the wake-up gives
them all at the resume. ``ops/host/role-watchdog.sh`` and ``ops/host/check-host.sh`` tell the
active monitor apart from the session that does not act, the watchdog with the key of the
delivery (one notice, however the counts grow), check-host with the interactive wait read on the
pane as the user of the role. Nothing answers the question or sends a key to the session.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
tests/test_ops_inventory.py): its tests are new. The scripts run as the user of the tests on the
installation of ``CheckHostCase`` (tests/helpers/ops.py), with a fake ``tmux`` that records every
call and the stream of the events written with ``devloop.events.Stream``.
"""
import datetime
import os
import shlex
import shutil
import subprocess
import time
import unittest

from devloop import events
from helpers.ops import (BASH, FAKE_AGENT, FAKE_DEVLOOP, FAKE_SUPERVISOR, ME, OPS,
                         CheckHostCase, operator_pause)

# The start of start-role.sh of the session (#1171), given to the wake-up with --start-id.
START = '6161-1767100000-31'
# The pane of the session: an idle prompt, and the question of the permissions of Claude Code
# after a refusal, as on 30 December.
IDLE = '> \n? for shortcuts\n'
QUESTION = ('Bash command\n  gh pr merge 1215\nAuto-review refused this action.\n'
            'Do you want to proceed?\n> 1. Yes\n  2. No, and tell Claude what to do differently '
            '(esc)\n')


def utc(at):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(at))


class RolesFixture(CheckHostCase):
    """The wake-up, the sentinel, the watchdog and check-host of one project, all as the user of
    the tests, on the mailbox and the state_dir of ``CheckHostCase``. A base without tests: the
    modules that reuse it (tests/test_ops_sentinel_restart.py, #1233) do not run these again."""

    def setUp(self):
        super().setUp()
        # The scripts write their files themselves: the wake-up its state, 664 heartbeats.
        for name in ('chmod', 'mkdir'):
            (self.bin / name).unlink()
        self.clock = time.time()
        self.stream = events.Stream(self.state, now=lambda: datetime.datetime.fromtimestamp(
            self.clock, datetime.timezone.utc))
        self.stream.open()
        self.stream.roles(events.ROLE_NAMES)
        self.stream.alive()
        self.heartbeats = self.box / 'heartbeat'
        self.rest = self.box / 'rest'
        self.pending = self.rest / 'supervisor.pending'
        self.sentinel_dir = self.tmp / 'sentinel-state'
        self.watchdog_dir = self.tmp / 'watchdog-state'
        self.sentinel_dir.mkdir()
        self.watchdog_dir.mkdir()
        # tmux: the session of the supervisor and its pane; every call recorded.
        self.pane = self.tmp / 'pane'
        self.pane.write_text(IDLE)
        self.tmux_log = self.tmp / 'tmux-log'
        self.sessions.write_text('devloop-supervisor\n')
        self.shim('tmux', f'''echo "tmux $*" >> {shlex.quote(str(self.tmux_log))}
case "$1" in
    has-session) grep -qxF -- "${{3#=}}" {shlex.quote(str(self.sessions))} ;;
    display-message) echo 0 ;;
    capture-pane) cat {shlex.quote(str(self.pane))} ;;
    *) exit 1 ;;
esac''')
        # The parameters of each script, with its user the user of the tests: the users of the
        # roles differ (ops_load_params of ops/lib.sh).
        others = dict(DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=FAKE_SUPERVISOR,
                      AGENT_USER=FAKE_AGENT)
        self.params_files = {
            'wait': self.params_file_for('wait', **dict(others, SUPERVISOR_USER=ME)),
            'sentinel': self.params_file_for('sentinel', **dict(others, SENTINEL_USER=ME)),
            'watchdog': self.params_file_for('watchdog', **dict(others, WATCHDOG_USER=ME)),
            'check': self.params_file_for('check', DEVLOOP_USER=ME, SUPERVISOR_USER=ME,
                                          AGENT_USER=FAKE_AGENT),
        }
        # The cursor of the supervisor at the end of the stream, as a first start leaves it, and
        # the base of the sentinel.
        self.cursor = (self.supervisor / '.local/state/devloop-supervisor-wait/_default/'
                       'events.cursor')
        self.cursor.parent.mkdir(parents=True)
        identity = (self.stream.dir / 'id').read_text().strip()
        self.cursor.write_text(f'{identity} {self.stream._seq} 0 0\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def env(self, **extra):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), HOME=str(self.supervisor), LC_ALL='C.UTF-8',
                   **extra)
        for name in ('TMUX', 'TMUX_PANE', 'NOTIFY_SOCKET', 'DEVLOOP_ROLE_START_ID',
                     'DEVLOOP_ROLE_SESSION', 'DEVLOOP_WATCHDOG_MODE'):
            env.pop(name, None)
        return env

    def params_file_for(self, name, **values):
        path = self.tmp / f'params-{name}.env'
        shutil.move(self.params(**values), path)
        return path

    def run_ops(self, script, who, *args, **extra):
        return subprocess.run([BASH, str(OPS / script), *args, '--params',
                               str(self.params_files[who])], capture_output=True, text=True,
                              env=self.env(**extra), stdin=subprocess.DEVNULL, timeout=120)

    def wait(self):
        """The wake-up of the supervisor, as its session launches it, with its start."""
        return self.run_ops('host/role-wait.sh', 'wait', '--role', 'supervisor', '--start-id',
                            START)

    def sentinel(self):
        return self.run_ops('host/role-sentinel.sh', 'sentinel', '--once',
                            STATE_DIRECTORY=str(self.sentinel_dir))

    def watchdog(self):
        return self.run_ops('host/role-watchdog.sh', 'watchdog',
                            STATE_DIRECTORY=str(self.watchdog_dir))

    def sessions_out(self):
        done = self.run_script('host/check-host.sh', '--read-only', '--params',
                               str(self.params_files['check']))
        out = done.stdout
        return out[out.index('==> Sessioni dei ruoli'):out.index('==> Esito')]

    def publish(self, line, at):
        self.clock = at
        self.stream.append([line])
        self.stream.alive()

    def messages(self, box):
        return [p.read_text() for p in sorted((self.box / box).iterdir())
                if p.is_file() and not p.name.startswith('.')]


class InteractiveWaitTests(RolesFixture):
    """The monitor of the supervisor during an interactive question (#1217), on ``RolesFixture``."""

    def deliver(self, age=1000):
        """A wake of an event delivered to the session ``age`` seconds ago: the wake-up exits with
        the event, and its records are moved back in time, as if it had run then. The time of
        the delivery."""
        self.publish('PR #1214 CI pass @abc1234', time.time() - age - 10)
        done = self.wait()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('evento: ', done.stdout)
        self.assertIn('PR #1214 CI pass @abc1234', done.stdout)
        at = int(time.time()) - age
        # With the cursor of the wake-up after the event it gave (#1217): the sentinel tells the
        # new events by their number.
        identity = (self.stream.dir / 'id').read_text().strip()
        _, cursor, start = (self.heartbeats / 'supervisor.delivered').read_text().split()
        self.assertEqual(cursor, f'cursore={identity}:{self.stream._seq}')
        self.assertEqual(start, f'avvio={START}')
        (self.heartbeats / 'supervisor.delivered').write_text(f'{at} {cursor} {start}\n')
        (self.heartbeats / 'supervisor.session').write_text(
            f'{at - 5} devloop-supervisor {START}\n')
        (self.heartbeats / 'supervisor').write_text(f'{at - 5} 3600\n')
        return at

    def test_the_monitor_keeps_the_events_of_an_interactive_question_until_the_resume(self):
        # #1217: the sequence of 30 December. The wake.
        at = self.deliver()
        # The session acts, and stops on an interactive question: nothing waits.
        self.pane.write_text(QUESTION)
        # New events arrive: the dispatcher admits an issue.
        self.publish('issue #1215 labeled agent:working by brushtyler-devloop-dispatcher[bot]',
                     at + 600)
        cursor = self.cursor.read_text()
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('presa in carico: il supervisor non ha ancora ripreso la sveglia '
                      f'consegnata alle {utc(at)}, e ci sono 1 eventi nuovi e 0 messaggi', done.stdout)
        since, = (int(field) for field in self.pending.read_text().split()[1:2])
        self.assertEqual(self.pending.read_text(), f'{at} {since} 1 0\n')
        self.assertEqual(oct(self.pending.stat().st_mode & 0o777), '0o644')
        # The sentinel consumes nothing of the supervisor, and writes no wake outside the rest.
        self.assertEqual(self.cursor.read_text(), cursor)
        self.assertFalse((self.rest / 'supervisor.wake').exists())
        # check-host: the session is open and beats, but waits on the question; the monitor acts.
        out = self.sessions_out()
        self.assertIn(f'  ATTENZIONE: la sessione devloop-supervisor di {ME} è aperta, ma è ferma '
                      'su una domanda interattiva della CLI dopo la sveglia delle '
                      f'{utc(at)}: attesa interattiva, la sessione non agisce finché '
                      "l'operatore non risponde o la annulla (nessun recupero la conferma né "
                      "ritenta l'azione rifiutata), il monitor degli eventi sì: la sentinella ha "
                      f'rilevato dalle {utc(since)} 1 eventi nuovi e 0 messaggi nella casella, '
                      'conservati finché la sessione non li prende in carico; entrarci con ',
                      out)
        self.assertNotIn('  ok: sessione devloop-supervisor', out)
        # The watchdog, past the 900 seconds: one notice, which tells the monitor from the
        # session.
        done = self.watchdog()
        self.assertEqual(done.returncode, 0, done.stderr)
        [notice] = self.messages('to-operator')
        self.assertIn(f'il supervisore è senza risposta alla sveglia consegnata alle {utc(at)}: '
                      "da più di 900s non l'ha rilanciata né ha ripreso i battiti, per esempio "
                      'fermo su una domanda interattiva della CLI; la sessione non agisce, il '
                      'monitor degli eventi è attivo: la sentinella ha rilevato dalle '
                      f'{utc(since)} 1 eventi nuovi e 0 messaggi nella casella, conservati finché '
                      'la sessione non li prende in carico.', notice)
        self.assertEqual(len(self.messages('to-supervisor')), 1)
        self.assertEqual((self.watchdog_dir / 'last').read_text(),
                         f'supervisor=anomalia@{at}:sveglia\n')
        # More events, and a message: the counts grow, the notice is not repeated.
        self.publish('PR #1216 opened by brushtyler-devloop-implementer[bot]', at + 700)
        (self.box / 'to-supervisor/20261230T155000Z-operator-a1b2.txt').write_text('x\n')
        self.sentinel()
        self.assertEqual(self.pending.read_text(), f'{at} {since} 2 2\n')
        done = self.watchdog()
        self.assertIn('stato invariato: nessun avviso nuovo', done.stdout)
        self.assertEqual(len(self.messages('to-operator')), 1)
        self.assertIn('rilevato dalle', (self.watchdog_dir / 'operator').read_text())
        self.assertIn(' 2 eventi nuovi e 2 messaggi', (self.watchdog_dir / 'operator').read_text())
        # Nothing answered the question nor sent a key to the session: tmux only read the pane,
        # and no command ran tmux as another user (the calls of check-host are its read-only
        # probes of the other users).
        self.assertEqual({line.split()[1] for line in self.tmux_log.read_text().splitlines()},
                         {'has-session', 'display-message', 'capture-pane'})
        self.assertEqual([call for call in self.mutating_calls() if 'tmux' in call], [])
        # The question is cancelled: the pane is idle again, the wake still not answered.
        self.pane.write_text(IDLE)
        out = self.sessions_out()
        self.assertNotIn('domanda interattiva', out)
        self.assertIn(f'la sveglia consegnata alle {utc(at)} è senza risposta da più di 900s: il '
                      'supervisor può essere fermo; la sentinella ha rilevato dalle', out)
        # The supervisor resumes: its wake-up answers the wake and gives at once the events kept
        # after its cursor. It handles the messages of its mailbox, as its runbook says.
        for path in (self.box / 'to-supervisor').iterdir():
            if path.is_file():
                path.rename(self.box / 'to-supervisor/done' / path.name)
        done = self.wait()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('issue #1215 labeled agent:working', done.stdout)
        self.assertIn('PR #1216 opened', done.stdout)
        self.assertNotEqual(self.cursor.read_text(), cursor)
        # The delivery taken in charge: the record goes; the new wake is a fresh one.
        self.sentinel()
        self.assertFalse(self.pending.exists())
        done = self.watchdog()
        self.assertIn('il supervisore non è più fermo né in anomalia', done.stdout)
        self.assertEqual(len(self.messages('to-operator')), 1)
        self.assertNotIn('send-keys', self.tmux_log.read_text())

    def test_an_event_in_the_second_of_the_delivery_is_told_by_its_number(self):
        # The times of the stream and of the delivery have the precision of the second: an event
        # written after the delivery in its very second is new, the one the wake gave is not.
        base = (self.sentinel_dir / 'stream.cursor').read_text()
        self.deliver()
        given = int(self.clock)  # the second of the event the wake gave
        delivered = self.heartbeats / 'supervisor.delivered'
        _, cursor, start = delivered.read_text().split()
        delivered.write_text(f'{given} {cursor} {start}\n')
        self.pane.write_text(QUESTION)
        self.publish('issue #1215 labeled agent:working by brushtyler-devloop-dispatcher[bot]',
                     given)
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'consegnata alle {utc(given)}, e ci sono 1 eventi nuovi e 0 messaggi',
                      done.stdout)
        self.assertEqual(self.pending.read_text().split()[2:], ['1', '0'])
        # A delivery without the cursor (written by the copy of role-wait.sh before #1217) goes
        # by the time, its second included: both events, rather than none.
        (self.sentinel_dir / 'stream.cursor').write_text(base)
        self.pending.unlink()
        delivered.write_text(f'{given} {start}\n')
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.pending.read_text().split()[2:], ['2', '0'])

    def test_a_failed_delivery_on_a_question_is_followed_too(self):
        # The detached waiter of Codex (#1101) does not deliver on the question and records the
        # failure: the sentinel follows the events after it, and the watchdog says so.
        self.publish('PR #1214 CI pass @abc1234', time.time() - 100)
        at = int(time.time()) - 60
        (self.heartbeats / 'supervisor').write_text(f'{at - 5} 3600\n')
        (self.heartbeats / 'supervisor.session').write_text(
            f'{at - 5} devloop-supervisor {START}\n')
        (self.heartbeats / 'supervisor.delivery-failed').write_text(
            f'{at} sessione-occupata:domanda-interattiva avvio={START}\n')
        self.sentinel()
        self.assertFalse(self.pending.exists())
        self.publish('issue #1215 labeled agent:working by brushtyler-devloop-dispatcher[bot]',
                     at + 10)
        self.sentinel()
        self.assertTrue(self.pending.read_text().startswith(f'{at} '))
        done = self.watchdog()
        [notice] = self.messages('to-operator')
        self.assertIn(f'consegna della sveglia delle {utc(at)} non riuscita '
                      '(sessione-occupata:domanda-interattiva): verificare la sessione del ruolo; '
                      'la sessione non agisce, il monitor degli eventi è attivo: la sentinella ha '
                      'rilevato dalle ', notice)
        self.assertIn(' 1 eventi nuovi e 0 messaggi', notice)
        self.pane.write_text(QUESTION)
        self.assertIn('ferma su una domanda interattiva della CLI dopo la sveglia delle '
                      f'{utc(at)}', self.sessions_out())
        self.assertNotIn('send-keys', self.tmux_log.read_text())

    def test_before_the_timeout_the_monitor_is_told_in_the_journal_only(self):
        at = self.deliver(age=120)
        self.publish('issue #1215 labeled agent:working by brushtyler-devloop-dispatcher[bot]',
                     at + 30)
        self.sentinel()
        done = self.watchdog()
        self.assertIn('supervisore ok (battito di ', done.stdout)
        self.assertIn('; la sessione non agisce, il monitor degli eventi è attivo: la sentinella '
                      'ha rilevato dalle ', done.stdout)
        self.assertIn('stato invariato: nessun avviso nuovo', done.stdout)
        self.assertEqual(self.messages('to-operator'), [])
        self.assertFalse((self.watchdog_dir / 'operator').exists())

    def test_a_sentinel_not_active_is_told_with_what_it_had_seen(self):
        at = self.deliver()
        self.publish('issue #1215 labeled agent:working by brushtyler-devloop-dispatcher[bot]',
                     at + 600)
        self.sentinel()
        self.shim('systemctl', 'case "$1" in is-active) case "$2" in devloop-role-sentinel*) '
                               'echo failed; exit 3 ;; esac; echo active ;; esac')
        self.watchdog()
        [notice] = self.messages('to-operator')
        self.assertIn(' 1 eventi nuovi e 0 messaggi nella casella, conservati finché la sessione '
                      'non li prende in carico, ma il monitor degli eventi, la sentinella '
                      'devloop-role-sentinel@_default, ora non è attivo (failed).', notice)

    def test_the_rest_the_pause_and_the_heartbeats_out_of_reach(self):
        at = self.deliver()
        # In pause no new event is counted; the messages are.
        operator_pause(self, self.rest, int(time.time()) - 30)
        self.publish('PR #1216 opened by brushtyler-devloop-implementer[bot]', at + 600)
        (self.box / 'to-supervisor/m.txt').write_text('x\n')
        self.sentinel()
        self.assertEqual(self.pending.read_text().split()[2:], ['0', '1'])
        (self.rest / 'pause').unlink()
        # At rest the wake-up was launched again: the record goes.
        (self.rest / 'supervisor').write_text(f'{int(time.time())} riposo\n')
        self.sentinel()
        self.assertFalse(self.pending.exists())
        (self.rest / 'supervisor').unlink()
        # Without the ACL on heartbeat/ (before the step on the host), said once, nothing
        # recorded.
        self.heartbeats.chmod(0o600)
        self.addCleanup(self.heartbeats.chmod, 0o2770)
        done = self.sentinel()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('non attraverso', done.stderr)
        self.assertFalse(self.pending.exists())

    def test_the_question_of_the_permissions_of_claude_code_is_an_interactive_question(self):
        lib = shlex.quote(str(OPS / 'lib.sh'))
        for pane, reason in ((QUESTION, 'domanda-interattiva'), (IDLE, '')):
            done = subprocess.run([BASH, '-c', f'. {lib}; ops_pane_text_busy_reason "$1"', '_',
                                   pane], capture_output=True, text=True, timeout=60)
            self.assertEqual(done.stdout, reason)


if __name__ == '__main__':
    unittest.main()
