"""Post-turn wake delivery for the Codex supervisor (#1101).

When Codex ends a turn in tmux it does not automatically start a new turn when a background shell
exits, and a lost wait after a valid first heartbeat previously went unnoticed for two periods.
``ops/host/role-wait.sh --deliver tmux`` arms a detached, project-scoped waiter that holds a wait
lock, coalesces close events, respects pause/maintenance/stop/rest, and delivers wakes to the
project's tmux session (refusing to send keys while the pane is busy or on an approval/trust
dialog), restoring its cursor and recording ``heartbeat/supervisor.delivery-failed`` on failure so
``ops/host/role-watchdog.sh`` and ``ops/host/check-host.sh`` report it immediately.
``ops/host/start-role.sh --verify-delivery`` distinguishes open session, live wait and confirmed
delivery.

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
``tests/test_ops_inventory.py``): its tests are new.
"""
import datetime
import fcntl
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import time
import unittest
from pathlib import Path

from devloop import events
from helpers.ops import (BASH, FAKE_AGENT, FAKE_DEVLOOP, FAKE_SENTINEL, FAKE_SUPERVISOR,
                         FAKE_WATCHDOG, GROUP, ME, OPS, ROOT, CheckHostCase, OpsTestCase,
                         host_maintenance, operator_pause, operator_stop, roles_off)
import test_ops_migrate_guides

ROOT_STEPS = test_ops_migrate_guides.RootStepsGuideTests()


def _lock_held(path):
    """Whether the exclusive flock on ``path`` is currently held."""
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def _kill_waiters(role_home):
    """Terminate any detached ``role-wait.sh`` processes recorded under ``role_home``."""
    root = role_home / '.local/state/devloop-supervisor-wait'
    if not root.exists():
        return
    for meta in root.rglob('wait.meta'):
        try:
            parts = meta.read_text().split()
        except FileNotFoundError:
            continue
        if not parts or not parts[0].isdigit():
            continue
        try:
            os.kill(int(parts[0]), signal.SIGKILL)
        except ProcessLookupError:
            continue


def _install_fake_tmux(bin_dir, state_dir):
    """A fake ``tmux`` backed by files under ``state_dir``:
    - ``<session>.meta``: ``<dead> <session_id> <created>`` (present iff session is open);
    - ``<session>.mode``: ``0`` or ``1`` (``pane_in_mode``, default ``0``);
    - ``<session>.pane``: pane contents returned by ``capture-pane``;
    - ``<session>.pane_pid``: optional pane PID returned for ``#{pane_pid}``;
    - ``<session>.env``: ``NAME=VALUE`` lines managed by ``set-environment`` / ``show-environment``;
    - ``pane.<pane_id>``: session name returned for ``display-message -t <pane_id> #{session_name}``;
    - ``<session>.behavior``: TUI behavior on ``send-keys`` (``accept`` default, ``draft_stuck``,
      ``retry_once``, ``approval_after_literal``, ``approval_above_draft``, ``ignore``,
      ``fast_done``);
    - ``<session>.keys``: lines recorded by ``send-keys`` (``LITERAL:<text>`` / ``KEY:<key>``);
    - ``<session>.fail``: if present, ``send-keys`` exits 1.
    """
    q = shlex.quote(str(state_dir))
    script = f'''#!/usr/bin/env bash
dir={q}
cmd=$1
shift
target=''
fmt=''
literal=0
case "$cmd" in
    has-session)
        while [ $# -gt 0 ]; do
            case "$1" in -t) target=${{2#=}}; target=${{target%:}}; shift 2 ;; *) shift ;; esac
        done
        [ -f "$dir/$target.meta" ]
        exit $?
        ;;
    set-environment)
        while [ $# -gt 0 ]; do
            case "$1" in
                -t) target=${{2#=}}; target=${{target%:}}; shift 2 ;;
                -g) shift ;;
                *) break ;;
            esac
        done
        [ -f "$dir/$target.meta" ] || exit 1
        var=$1; val=$2
        envf="$dir/$target.env"
        if [ -f "$envf" ]; then
            grep -v "^$var=" "$envf" > "$envf.tmp" || true
            mv -f "$envf.tmp" "$envf"
        fi
        printf '%s=%s\\n' "$var" "$val" >> "$envf"
        exit 0
        ;;
    show-environment)
        while [ $# -gt 0 ]; do
            case "$1" in
                -t) target=${{2#=}}; target=${{target%:}}; shift 2 ;;
                -g) shift ;;
                *) break ;;
            esac
        done
        [ -f "$dir/$target.meta" ] || exit 1
        var=$1
        envf="$dir/$target.env"
        if [ -n "$var" ]; then
            grep "^$var=" "$envf" 2>/dev/null || exit 1
        elif [ -f "$envf" ]; then
            cat "$envf"
        fi
        exit 0
        ;;
    display-message)
        raw_target=''
        while [ $# -gt 0 ]; do
            case "$1" in
                -p) shift ;;
                -t) raw_target=$2; target=${{2#=}}; target=${{target%:}}; shift 2 ;;
                *) fmt=$1; shift ;;
            esac
        done
        if [ "$fmt" = '#{{session_name}}' ] && [ -f "$dir/pane.$raw_target" ]; then
            cat "$dir/pane.$raw_target"
            exit 0
        fi
        [ -f "$dir/$target.meta" ] || exit 1
        read -r dead sid created <"$dir/$target.meta"
        mode=$(cat "$dir/$target.mode" 2>/dev/null || echo 0)
        case "$fmt" in
            '#{{pane_dead}} #{{session_id}} #{{session_created}}')
                printf '%s %s %s\\n' "$dead" "$sid" "$created" ;;
            '#{{pane_in_mode}}')
                printf '%s\\n' "$mode" ;;
            '#{{pane_pid}}')
                cat "$dir/$target.pane_pid" 2>/dev/null || echo 0 ;;
            '#{{session_name}}')
                printf '%s\\n' "$target" ;;
            *)
                exit 2 ;;
        esac
        exit 0
        ;;
    capture-pane)
        while [ $# -gt 0 ]; do
            case "$1" in
                -p) shift ;;
                -t) target=${{2#=}}; target=${{target%:}}; shift 2 ;;
                *) shift ;;
            esac
        done
        [ -f "$dir/$target.meta" ] || exit 1
        cat "$dir/$target.pane" 2>/dev/null || true
        exit 0
        ;;
    send-keys)
        while [ $# -gt 0 ]; do
            case "$1" in
                -t) target=${{2#=}}; target=${{target%:}}; shift 2 ;;
                -l) literal=1; shift ;;
                --) shift; break ;;
                *) break ;;
            esac
        done
        [ -f "$dir/$target.meta" ] || exit 1
        [ ! -f "$dir/$target.fail" ] || exit 1
        behavior=$(cat "$dir/$target.behavior" 2>/dev/null || echo accept)
        if [ "$literal" = 1 ]; then
            printf 'LITERAL:%s\\n' "$1" >> "$dir/$target.keys"
            printf '%s' "$1" > "$dir/$target.draft"
            printf '0\\n' > "$dir/$target.enters"
            printf '0\\n' > "$dir/$target.draft_newlines"
            case "$behavior" in
                accept | draft_stuck | retry_once | fast_done)
                    printf '› %s\\n  ? for shortcuts\\n' "$1" > "$dir/$target.pane" ;;
                approval_after_literal)
                    printf 'Would you like to run the following command?\\nPress enter to confirm or esc to cancel\\n' > "$dir/$target.pane" ;;
                approval_above_draft)
                    printf 'Would you like to run the following command?\\nPress enter to confirm\\n› %s\\n  ? for shortcuts\\n' "$1" > "$dir/$target.pane" ;;
                ignore) ;;
            esac
        else
            printf 'KEY:%s\\n' "$*" >> "$dir/$target.keys"
            if [ "$*" = Enter ]; then
                enters=$(cat "$dir/$target.enters" 2>/dev/null || echo 0)
                enters=$((enters + 1))
                printf '%s\\n' "$enters" > "$dir/$target.enters"
                draft=$(cat "$dir/$target.draft" 2>/dev/null || true)
                case "$behavior" in
                    accept)
                        printf '› %s\\n• Working (0s • Esc to interrupt)\\n  ? for shortcuts\\n' "$draft" > "$dir/$target.pane" ;;
                    retry_once)
                        if [ "$enters" -ge 2 ]; then
                            printf '› %s\\n• Working (0s • Esc to interrupt)\\n  ? for shortcuts\\n' "$draft" > "$dir/$target.pane"
                        else
                            printf '1\\n' > "$dir/$target.draft_newlines"
                            printf '› %s\\n\\n  ? for shortcuts\\n' "$draft" > "$dir/$target.pane"
                        fi
                        ;;
                    fast_done)
                        printf '› %s\\n• Done.\\n› \\n  ? for shortcuts\\n' "$draft" > "$dir/$target.pane" ;;
                    draft_stuck | approval_after_literal | approval_above_draft | ignore) ;;
                esac
            elif [ "$*" = BSpace ]; then
                case "$behavior" in
                    accept | retry_once | fast_done)
                        nl=$(cat "$dir/$target.draft_newlines" 2>/dev/null || echo 0)
                        if [ "$nl" -gt 0 ]; then
                            nl=$((nl - 1))
                            printf '%s\\n' "$nl" > "$dir/$target.draft_newlines"
                        fi
                        ;;
                esac
            elif [ "$*" = C-u ]; then
                case "$behavior" in
                    accept | retry_once | fast_done)
                        nl=$(cat "$dir/$target.draft_newlines" 2>/dev/null || echo 0)
                        if [ "$nl" -eq 0 ]; then
                            : > "$dir/$target.draft"
                            printf '› \\n  ? for shortcuts\\n' > "$dir/$target.pane"
                        fi
                        ;;
                esac
            fi
        fi
        exit 0
        ;;
esac
exit 2
'''
    path = bin_dir / 'tmux'
    path.write_text(script)
    path.chmod(0o755)


class CodexWakeDeliveryTests(OpsTestCase):
    """Post-turn wake delivery for Codex supervisors via ``role-wait.sh --deliver tmux``,
    including coalescing, rest-to-active transitions, project isolation, busy/closed sessions,
    lost-wait detection, and recovery."""

    STAMP = '12:34 '

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_DEVLOOP, FAKE_SUPERVISOR, FAKE_AGENT))
        for name in ('mkdir', 'chmod'):
            (self.bin / name).unlink(missing_ok=True)
        self.tmux_dir = self.tmp / 'tmux-state'
        self.tmux_dir.mkdir()
        _install_fake_tmux(self.bin, self.tmux_dir)
        self.service_state = self.tmp / 'service'
        self.service_state.write_text('active\n')
        self.shim('systemctl', f'''case "$1" in
is-active)
    state=$(cat {shlex.quote(str(self.service_state))}); echo "$state"
    [ "$state" = active ] ;;
*) exit 2 ;;
esac''')
        self.role_home = self.home / 'supervisor'
        self.role_home.mkdir(parents=True, exist_ok=True)
        self.projects = {}
        self.addCleanup(self._kill_all_waiters)

    def _kill_all_waiters(self):
        _kill_waiters(self.role_home)

    def make_project(self, name):
        state = self.tmp / f'state-{name}'
        state.mkdir(parents=True, exist_ok=True)
        (state / 'config.local.toml').write_text('[run]\nalert_issue = 76\n')
        now = datetime.datetime(2026, 11, 26, 12, 34, 56, tzinfo=datetime.timezone.utc)
        stream = events.Stream(state, now=lambda: now)
        stream.open()
        stream.roles(events.ROLE_NAMES)
        (state / 'events/alive').write_text(f'{int(time.time())}\n')
        coord = self.tmp / f'coordination-{name}'
        for sub in ('heartbeat', 'rest', 'to-supervisor/done', 'to-operator/done'):
            (coord / sub).mkdir(parents=True, exist_ok=True)
        wstate = self.tmp / f'watchdog-{name}'
        wstate.mkdir(parents=True, exist_ok=True)
        sstate = self.tmp / f'sentinel-{name}'
        sstate.mkdir(parents=True, exist_ok=True)
        def write_params(tag, sup, wd, sent):
            p = self.params(
                PROJECT=name, REPO=f'brushtyler/{name}',
                DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=sup, AGENT_USER=FAKE_AGENT,
                WATCHDOG_USER=wd, SENTINEL_USER=sent,
                COORDINATION_DIR=str(coord), STATE_DIR=str(state),
                SUPERVISOR_KEY_DIR=str(self.tmp / f'keys-{name}'),
            )
            dest = self.tmp / f'params-{name}-{tag}.env'
            shutil.move(p, dest)
            return dest

        params_wait = write_params('wait', ME, FAKE_WATCHDOG, FAKE_SENTINEL)
        params_watchdog = write_params('wd', FAKE_SUPERVISOR, ME, FAKE_SENTINEL)
        params_sentinel = write_params('sent', FAKE_SUPERVISOR, FAKE_WATCHDOG, ME)
        # Prime cursor at end of stream.
        cursor = self.role_home / f'.local/state/devloop-supervisor-wait/{name}/events.cursor'
        cursor.parent.mkdir(parents=True, exist_ok=True)
        identity = (stream.dir / 'id').read_text().strip()
        cursor.write_text(f'{identity} {stream._seq} 0 0\n')
        session = f'devloop-supervisor-{name}'
        self.open_session(session)
        info = {
            'name': name, 'state': state, 'stream': stream, 'coord': coord,
            'wstate': wstate, 'sstate': sstate,
            'params': params_wait, 'params_wd': params_watchdog, 'params_sent': params_sentinel,
            'session': session,
            'mine': self.role_home / f'.local/state/devloop-supervisor-wait/{name}',
        }
        self.projects[name] = info
        return info

    def open_session(self, session, sid='$1', created=None, pane='> \n? for shortcuts\n'):
        created = created if created is not None else str(int(time.time()))
        (self.tmux_dir / f'{session}.meta').write_text(f'0 {sid} {created}\n')
        (self.tmux_dir / f'{session}.mode').write_text('0\n')
        (self.tmux_dir / f'{session}.pane').write_text(pane)

    def close_session(self, session):
        (self.tmux_dir / f'{session}.meta').unlink(missing_ok=True)

    def set_pane(self, session, text, mode=0):
        (self.tmux_dir / f'{session}.pane').write_text(text)
        (self.tmux_dir / f'{session}.mode').write_text(f'{mode}\n')

    def set_behavior(self, session, behavior):
        (self.tmux_dir / f'{session}.behavior').write_text(f'{behavior}\n')

    def sent_keys(self, session):
        path = self.tmux_dir / f'{session}.keys'
        return path.read_text().splitlines() if path.exists() else []

    def clear_keys(self, session):
        (self.tmux_dir / f'{session}.keys').unlink(missing_ok=True)
        if (self.tmux_dir / f'{session}.meta').exists():
            (self.tmux_dir / f'{session}.pane').write_text('› \n? for shortcuts\n')

    # The longest confirmation window of role-wait.sh (DELIVER_CONFIRM_TIMEOUT): the tests that
    # count the retries of Enter use it, not a short --delivery-timeout (#1176).
    RETRY_WINDOW = '10'

    def fast_retry_ops(self):
        """A copy of ops/ whose role-wait.sh retries Enter on a stuck draft after every poll, not
        every DELIVER_RETRY_POLLS polls (#1176): with the production interval a retry takes about
        2s of real time, and a loaded host fits none in a short window. Only the interval changes:
        the number of retries, the window and the classification are those of the script."""
        copy = self.tmp / 'ops-fast-retry'
        if not copy.exists():
            (copy / 'host').mkdir(parents=True)
            shutil.copy(OPS / 'lib.sh', copy / 'lib.sh')
            text = (OPS / 'host/role-wait.sh').read_text()
            self.assertIn('\nDELIVER_RETRY_POLLS=5\n', text)
            self.assertIn(f'\nDELIVER_CONFIRM_TIMEOUT={self.RETRY_WINDOW}\n', text)
            (copy / 'host/role-wait.sh').write_text(
                text.replace('\nDELIVER_RETRY_POLLS=5\n', '\nDELIVER_RETRY_POLLS=1\n'))
        return copy

    def run_wait(self, proj, *args, role_session=None, start_id=None, tmux_pane=None, ops=OPS):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), HOME=str(self.role_home), LC_ALL='C.UTF-8')
        env.pop('DEVLOOP_ROLE_SESSION', None)
        env.pop('DEVLOOP_ROLE_START_ID', None)
        env.pop('TMUX_PANE', None)
        if role_session is not None:
            env['DEVLOOP_ROLE_SESSION'] = role_session
        if start_id is not None:
            env['DEVLOOP_ROLE_START_ID'] = start_id
        if tmux_pane is not None:
            env['TMUX_PANE'] = tmux_pane
        return subprocess.run(
            [BASH, str(ops / 'host/role-wait.sh'), '--role', 'supervisor',
             '--params', str(proj['params']), *args],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60,
        )

    def run_watchdog(self, proj):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(proj['wstate']),
                   LC_ALL='C.UTF-8')
        return subprocess.run(
            [BASH, str(OPS / 'host/role-watchdog.sh'), '--params', str(proj['params_wd'])],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60,
        )

    def run_sentinel_once(self, proj):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), STATE_DIRECTORY=str(proj['sstate']),
                   LC_ALL='C.UTF-8')
        return subprocess.run(
            [BASH, str(OPS / 'host/role-sentinel.sh'), '--params', str(proj['params_sent']), '--once'],
            capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=60,
        )

    def until(self, condition, what, seconds=20):
        deadline = time.monotonic() + seconds
        while not condition():
            if time.monotonic() > deadline:
                self.fail(f'not within {seconds}s: {what}')
            time.sleep(0.1)

    def locks_released(self, proj):
        """Whether both normal wait and rest/maintenance locks for ``proj`` are released."""
        return (not _lock_held(proj['coord'] / 'heartbeat/supervisor.lock')
                and not _lock_held(proj['coord'] / 'rest/supervisor.lock'))

    def waiter_stopped(self, proj):
        """Whether the detached waiter in ``wait.meta`` has exited and released its locks."""
        if not self.locks_released(proj):
            return False
        meta = proj['mine'] / 'wait.meta'
        try:
            parts = meta.read_text().split()
        except FileNotFoundError:
            return True
        if not parts or not parts[0].isdigit():
            return True
        pid = int(parts[0])
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        try:
            stat_text = Path(f'/proc/{pid}/stat').read_text()
            if not stat_text:
                return True
            tail = stat_text.rsplit(')', 1)
            if len(tail) == 2 and tail[1].split()[:1] == ['Z']:
                return True
            cmdline = Path(f'/proc/{pid}/cmdline').read_bytes()
            if b'role-wait.sh' not in cmdline:
                return True
        except (FileNotFoundError, ProcessLookupError):
            return True
        return False

    def wait_delivered(self, proj, what):
        """Wait until tmux keys are sent and the detached waiter has exited and released locks."""
        self.until(
            lambda: len(self.sent_keys(proj['session'])) >= 2 and self.waiter_stopped(proj),
            what,
        )

    def test_codex_post_turn_event_and_mailbox_delivery_and_rearm(self):
        """Reproduces #1101: Codex arms the wait, ends its turn, then receives a dispatcher
        event, re-arms, and receives a second event and a mailbox message after later turns."""
        proj = self.make_project('alpha')
        session = proj['session']
        beat_lock = proj['coord'] / 'heartbeat/supervisor.lock'
        beat_wait = proj['coord'] / 'heartbeat/supervisor.wait'
        delivered = proj['coord'] / 'heartbeat/supervisor.delivered'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'

        # Turn 1 ends: Codex arms the wait with --deliver tmux and receives immediate confirmation.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'attesa: armata per la sessione {session}', done.stdout)
        self.assertTrue(_lock_held(beat_lock))
        self.assertTrue(beat_wait.exists())
        self.assertFalse(delivered.exists())
        self.assertEqual(self.sent_keys(session), [])

        # After turn 1 ended, a dispatcher event arrives: delivered to tmux.
        proj['stream'].append(['issue #42 labels +agent:needs-supervisor'])
        self.wait_delivered(proj, 'first event delivered to tmux')
        keys = self.sent_keys(session)
        self.assertTrue(keys[0].startswith(f'LITERAL:[devloop-wake progetto=alpha]'), keys)
        self.assertIn('issue #42 labels +agent:needs-supervisor', keys[0])
        self.assertEqual(keys[1], 'KEY:Enter')
        self.assertIn('evento: 12:34 issue #42 labels +agent:needs-supervisor',
                      (proj['mine'] / 'last-wake.txt').read_text())
        self.until(lambda: delivered.exists() and not beat_wait.exists(), 'delivered recorded')
        self.assertTrue(delivery_ok.exists())
        self.assertFalse(_lock_held(beat_lock))

        # Turn 2: Codex acts on Event 1 and re-arms the wait.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(delivered.exists())
        self.assertTrue(_lock_held(beat_lock))

        # After turn 2 ended, a second event arrives and is delivered too.
        proj['stream'].append(['PR #77 review changes_requested'])
        self.wait_delivered(proj, 'second event delivered to tmux')
        self.assertIn('PR #77 review changes_requested', self.sent_keys(session)[0])
        self.assertEqual(self.sent_keys(session)[1], 'KEY:Enter')

        # Turn 3: Codex re-arms, then a startup-probe mailbox message arrives and is delivered;
        # delivery-ok records both the tmux mode and the correlated probe filename.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        msg = proj['coord'] / 'to-supervisor/20261216T100000Z-startup-probe-abc123.txt'
        msg.write_text('Da: root, progetto brushtyler/alpha\n\ncontrollare escalation\n')
        self.wait_delivered(proj, 'mailbox message delivered to tmux')
        self.assertIn('casella: 1 messaggi', self.sent_keys(session)[0])
        self.assertIn(msg.name, (proj['mine'] / 'last-wake.txt').read_text())
        self.until(lambda: delivery_ok.exists() and f'probe={msg.name}' in delivery_ok.read_text(),
                   'delivery-ok records correlated probe tag')
        self.assertIn(f' tmux probe={msg.name}', delivery_ok.read_text())
        # Mailbox message is not consumed by role-wait.sh.
        self.assertTrue(msg.exists())

    def test_pending_events_at_arm_time_return_synchronously_without_detaching(self):
        proj = self.make_project('alpha')
        session = proj['session']
        beat_lock = proj['coord'] / 'heartbeat/supervisor.lock'
        delivered = proj['coord'] / 'heartbeat/supervisor.delivered'

        # Pending stream event at normal arm time: returned immediately, no detached waiter.
        proj['stream'].append(['PR #10 CI fail @deadbeef'])
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('evento: 12:34 PR #10 CI fail @deadbeef', done.stdout)
        self.assertEqual(self.sent_keys(session), [])
        self.assertTrue(delivered.exists())
        self.assertFalse(_lock_held(beat_lock))

        # Pending startup-probe mailbox message when trying to enter --rest: returns immediately,
        # does not rest, and does NOT record delivery-ok (no post-turn delivery occurred).
        msg = proj['coord'] / 'to-supervisor/20261216T100100Z-startup-probe-def456.txt'
        msg.write_text('pendente\n')
        done = self.run_wait(proj, '--deliver', 'tmux', '--rest', '--coalesce', '0',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f'casella: 1 messaggi in {msg.parent}: {msg.name}', done.stdout)
        self.assertFalse((proj['coord'] / 'rest/supervisor').exists())
        self.assertFalse((proj['coord'] / 'heartbeat/supervisor.delivery-ok').exists())
        self.assertEqual(self.sent_keys(session), [])

    def test_rest_to_active_transition_and_quiet_period(self):
        proj = self.make_project('alpha')
        session = proj['session']
        rest_state = proj['coord'] / 'rest/supervisor'
        rest_lock = proj['coord'] / 'rest/supervisor.lock'
        beat = proj['coord'] / 'heartbeat/supervisor'
        beat_lock = proj['coord'] / 'heartbeat/supervisor.lock'

        # Prime sentinel cursor at end of stream.
        self.assertEqual(self.run_sentinel_once(proj).returncode, 0)

        # Enter rest with --deliver tmux: holds rest lock, writes no heartbeat, sends no turns.
        done = self.run_wait(proj, '--deliver', 'tmux', '--rest', '--coalesce', '0',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(rest_state.exists())
        self.assertTrue(_lock_held(rest_lock))
        self.assertFalse(beat.exists())

        # Quiet period: sentinel runs with no new work -> zero model turns delivered.
        self.assertEqual(self.run_sentinel_once(proj).returncode, 0)
        time.sleep(1.2)
        self.assertEqual(self.sent_keys(session), [])
        self.assertTrue(_lock_held(rest_lock))

        # Active work arrives: stream event + hold file -> sentinel wakes -> waiter delivers to tmux.
        proj['stream'].append(['issue #99 labels +agent:ready'])
        (proj['state'] / 'events/hold').write_text(f'{int(time.time())} supervisor issue #99\n')
        sent = self.run_sentinel_once(proj)
        self.assertEqual(sent.returncode, 0, sent.stderr)
        self.assertIn('sveglio il supervisor:', sent.stdout)
        self.wait_delivered(proj, 'sentinel wake delivered to tmux')
        self.assertIn('sentinella:', self.sent_keys(session)[0])
        self.assertEqual(self.sent_keys(session)[1], 'KEY:Enter')
        # Rest state remains until supervisor re-arms without --rest.
        self.assertTrue(rest_state.exists())

        # Supervisor transitions from rest to active work: launches normal wait without --rest.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(rest_state.exists())
        self.assertTrue(beat.exists())
        self.assertIn('evento: 12:34 issue #99 labels +agent:ready', done.stdout)

        # After handling issue #99, supervisor re-arms normal active wait.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(_lock_held(beat_lock))

    def test_coalesces_close_events_into_a_single_delivery(self):
        proj = self.make_project('alpha')
        session = proj['session']
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '2', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        # Publish two events and a mailbox message within the 2s coalesce window.
        proj['stream'].append(['PR #11 CI pass @1111111'])
        time.sleep(0.4)
        proj['stream'].append(['PR #11 review approved'])
        msg = proj['coord'] / 'to-supervisor/20261216T110000Z-coal.txt'
        msg.write_text('nota\n')

        self.wait_delivered(proj, 'coalesced wake delivered')
        time.sleep(0.5)
        keys = self.sent_keys(session)
        # Exactly ONE delivery (1 LITERAL + 1 Enter), containing all coalesced items.
        self.assertEqual(len(keys), 2, keys)
        wake_text = (proj['mine'] / 'last-wake.txt').read_text()
        self.assertIn('PR #11 CI pass @1111111', wake_text)
        self.assertIn('PR #11 review approved', wake_text)
        self.assertIn('casella: 1 messaggi', wake_text)

    def test_two_projects_same_user_isolated_sessions_cursors_and_deliveries(self):
        alpha = self.make_project('alpha')
        beta = self.make_project('beta')

        # Wrong DEVLOOP_ROLE_SESSION for another project is refused.
        refused = self.run_wait(alpha, '--deliver', 'tmux', role_session=beta['session'])
        self.assertEqual(refused.returncode, 1)
        self.assertIn('isolamento fra progetti', refused.stderr)

        # Arm both projects sharing the same system user.
        self.assertEqual(
            self.run_wait(alpha, '--deliver', 'tmux', '--coalesce', '0',
                          role_session=alpha['session']).returncode, 0)
        self.assertEqual(
            self.run_wait(beta, '--deliver', 'tmux', '--coalesce', '0',
                          role_session=beta['session']).returncode, 0)

        # Event in alpha wakes ONLY alpha, never beta.
        alpha['stream'].append(['issue #501 labels +agent:needs-supervisor'])
        self.wait_delivered(alpha, 'alpha delivered')
        time.sleep(1.2)
        self.assertEqual(self.sent_keys(beta['session']), [])
        self.assertTrue(_lock_held(beta['coord'] / 'heartbeat/supervisor.lock'))

        # Mailbox message in beta wakes ONLY beta, never alpha.
        self.clear_keys(alpha['session'])
        (beta['coord'] / 'to-supervisor/20261216T120000Z-beta.txt').write_text('solo beta\n')
        self.wait_delivered(beta, 'beta delivered')
        self.assertIn('casella: 1 messaggi', self.sent_keys(beta['session'])[0])
        self.assertEqual(self.sent_keys(alpha['session']), [])

    def test_closed_session_records_delivery_failure_preserves_cursor_and_recovers(self):
        proj = self.make_project('alpha')
        session = proj['session']
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'

        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        # Close session unexpectedly and publish an event.
        self.close_session(session)
        proj['stream'].append(['issue #88 labels +agent:needs-supervisor'])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'delivery failure recorded on closed session')
        self.assertIn('sessione-chiusa', failed_marker.read_text())
        self.assertEqual(self.sent_keys(session), [])

        # Watchdog immediately alerts operator and leaves message in to-supervisor/.
        wd = self.run_watchdog(proj)
        self.assertEqual(wd.returncode, 0, wd.stdout + wd.stderr)
        self.assertIn('consegna della sveglia', wd.stdout)
        self.assertIn("avviso all'operatore:", wd.stdout)
        op_msgs = [p for p in (proj['coord'] / 'to-operator').iterdir()
                   if p.is_file() and not p.name.startswith('.')]
        self.assertEqual(len(op_msgs), 1)

        # Recovery: reopen session and re-arm -> failure marker cleared, preserved event delivered!
        self.open_session(session, sid='$2', created=str(int(time.time()) + 1))
        # Clear watchdog's message in to-supervisor/ so we see the preserved stream event directly.
        for p in (proj['coord'] / 'to-supervisor').iterdir():
            if p.is_file():
                p.unlink()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(failed_marker.exists())
        self.assertIn('evento: 12:34 issue #88 labels +agent:needs-supervisor', done.stdout)

        # Re-arm cleanly -> watchdog clears anomaly.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        wd = self.run_watchdog(proj)
        self.assertIn('il supervisore non è più fermo né in anomalia', wd.stdout)

    def test_a_failure_recorded_by_the_closed_session_is_not_of_the_new_start(self):
        # #1171: the detached waiter of the session of before records its failure with its start
        # ("avvio=<avvio>"), and after the restart, also newer than the new heartbeat, the
        # watchdog does not take it for the new session. With the start of the session of
        # before still current, the same record stays told.
        old_start, new_start = '4242-1766300000-17', '5151-1767000000-23'
        for current in (old_start, new_start):
            with self.subTest(current=current):
                proj = self.make_project(f'p{current[:4]}')
                session = proj['session']
                beats = proj['coord'] / 'heartbeat'
                failed_marker = beats / 'supervisor.delivery-failed'
                done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                                     role_session=session, start_id=old_start)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.close_session(session)
                proj['stream'].append(['issue #88 labels +agent:needs-supervisor'])
                self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                           'delivery failure recorded on closed session')
                at, why, start = failed_marker.read_text().split()
                self.assertEqual((why, start), ('sessione-chiusa', f'avvio={old_start}'))
                # The session of the start "current" beat before the failure was recorded.
                (beats / 'supervisor').write_text(f'{int(at) - 5} 3600\n')
                (beats / 'supervisor.session').write_text(
                    f'{int(at) - 5} {session} {current}\n')
                wd = self.run_watchdog(proj)
                self.assertEqual(wd.returncode, 0, wd.stdout + wd.stderr)
                op_msgs = [p for p in (proj['coord'] / 'to-operator').iterdir()
                           if p.is_file() and not p.name.startswith('.')]
                if current == old_start:
                    self.assertIn("avviso all'operatore:", wd.stdout)
                    self.assertEqual(len(op_msgs), 1)
                else:
                    self.assertIn(f'({failed_marker}) è di un avvio precedente del ruolo: non '
                                  'conta', wd.stdout)
                    self.assertIn('supervisore ok', wd.stdout)
                    self.assertNotIn("avviso all'operatore", wd.stdout)
                    self.assertEqual(op_msgs, [])

    def test_busy_session_waits_for_idle_and_never_sends_enter_into_approval_dialog(self):
        proj = self.make_project('alpha')
        session = proj['session']
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'
        cursor_path = proj['mine'] / 'events.cursor'

        # Case 1: briefly busy (active turn) -> waits, coalesces, then delivers once idle.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        before_cursor = cursor_path.read_text()
        self.set_pane(session, 'Working (12s • Esc to interrupt)\n')
        proj['stream'].append(['PR #21 CI pass @aaaaaaa'])
        self.until(lambda: cursor_path.read_text() != before_cursor,
                   'busy waiter read first event')
        after_first = cursor_path.read_text()
        time.sleep(0.5)
        # Must NOT have sent keys while busy!
        self.assertEqual(self.sent_keys(session), [])
        # Second event arrives while still busy and is coalesced before pane becomes idle.
        proj['stream'].append(['PR #21 review approved'])
        self.until(lambda: cursor_path.read_text() != after_first,
                   'busy waiter coalesced second event while busy')
        self.assertEqual(self.sent_keys(session), [])
        self.set_pane(session, '› \n? for shortcuts\n')
        self.wait_delivered(proj, 'delivered after session idle')
        wake_text = (proj['mine'] / 'last-wake.txt').read_text()
        self.assertIn('PR #21 CI pass @aaaaaaa', wake_text)
        self.assertIn('PR #21 review approved', wake_text)

        # Case 2: stuck on interactive approval dialog beyond --delivery-timeout -> NEVER sends
        # keys/Enter, preserves cursor, records delivery-failed, watchdog alerts.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '2', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.set_pane(session, 'Would you like to run the following command?\n'
                               'Press enter to confirm or esc to cancel\n')
        proj['stream'].append(['issue #22 labels +agent:needs-supervisor'])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'delivery failure on stuck approval dialog')
        self.assertEqual(self.sent_keys(session), [])
        self.assertIn('sessione-occupata:domanda-interattiva', failed_marker.read_text())
        wd = self.run_watchdog(proj)
        self.assertIn('sessione-occupata:domanda-interattiva', wd.stdout)
        self.assertIn("avviso all'operatore:", wd.stdout)

        # Recovery after dialog dismissed: preserved event is returned on re-arm!
        self.set_pane(session, '› \n? for shortcuts\n')
        for p in (proj['coord'] / 'to-supervisor').iterdir():
            if p.is_file():
                p.unlink()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('issue #22 labels +agent:needs-supervisor', done.stdout)

    def test_lost_wait_after_valid_heartbeat_detected_immediately_by_watchdog(self):
        proj = self.make_project('alpha')
        session = proj['session']
        beat_lock = proj['coord'] / 'heartbeat/supervisor.lock'
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', '--period', '3600',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(_lock_held(beat_lock))

        # Healthy while wait is alive.
        wd = self.run_watchdog(proj)
        self.assertIn('supervisore ok', wd.stdout)
        self.assertNotIn("avviso all'operatore:", wd.stdout)

        # Kill the detached role-wait process (simulating loss of wait after valid heartbeat!).
        pid = int((proj['mine'] / 'wait.meta').read_text().split()[0])
        os.kill(pid, signal.SIGKILL)
        self.until(lambda: self.waiter_stopped(proj), 'waiter stopped and lock released after kill')

        # Even though heartbeat is < 10s old (period=3600s), watchdog detects lost wait at once!
        wd = self.run_watchdog(proj)
        self.assertEqual(wd.returncode, 0, wd.stdout + wd.stderr)
        self.assertIn("l'attesa", wd.stdout)
        self.assertIn("non è viva", wd.stdout)
        self.assertIn("avviso all'operatore:", wd.stdout)

        # Recovery: re-arm clears anomaly.
        for p in (proj['coord'] / 'to-supervisor').iterdir():
            if p.is_file():
                p.unlink()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', '--period', '3600',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        wd = self.run_watchdog(proj)
        self.assertIn('il supervisore non è più fermo né in anomalia', wd.stdout)

    def test_respects_pause_maintenance_stop_and_roles_off(self):
        proj = self.make_project('alpha')
        session = proj['session']
        rest_dir = proj['coord'] / 'rest'
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'

        # 1. Pause started while normal wait is active -> enters pause without waking on events,
        # then delivers ripresa: when pause ends.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        pause = operator_pause(self, rest_dir, int(time.time()))
        self.until(lambda: (rest_dir / 'supervisor').exists()
                   and 'pausa' in (rest_dir / 'supervisor').read_text(), 'wait entered pause')
        proj['stream'].append(['PR #33 CI pass @bbbbbbb'])
        time.sleep(1.5)
        self.assertEqual(self.sent_keys(session), [])
        pause.unlink()
        self.wait_delivered(proj, 'resume delivered')
        self.assertIn('ripresa:', self.sent_keys(session)[0])

        # Drain PR #33 before testing busy-delivery pause transition.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('PR #33 CI pass @bbbbbbb', done.stdout)

        # 1b. Pause started while pane is busy in deliver_to_tmux -> preserves cursor, enters
        # pause without sending ordinary wake when pane becomes idle, then recovers event on resume.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.set_pane(session, 'Working (12s • Esc to interrupt)\n')
        cursor_path = proj['mine'] / 'events.cursor'
        before_cursor = cursor_path.read_text()
        proj['stream'].append(['issue #222 labels +agent:needs-supervisor'])
        self.until(lambda: cursor_path.read_text() != before_cursor,
                   'busy waiter read issue #222 before pause')
        pause = operator_pause(self, rest_dir, int(time.time()))
        self.set_pane(session, '› \n? for shortcuts\n')
        self.until(lambda: (rest_dir / 'supervisor').exists()
                   and 'pausa' in (rest_dir / 'supervisor').read_text()
                   and _lock_held(rest_dir / 'supervisor.lock'),
                   'busy delivery yielded to pause')
        time.sleep(0.5)
        self.assertEqual(self.sent_keys(session), [])
        pause.unlink()
        self.wait_delivered(proj, 'resume delivered after busy pause')
        self.assertIn('ripresa:', self.sent_keys(session)[0])
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('issue #222 labels +agent:needs-supervisor', done.stdout)

        # Re-arm for maintenance test.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

        # 2. Maintenance starts -> delivers manutenzione: iniziata, then re-armed waits in
        # maintenance (no wake on stopped service or stream), then delivers manutenzione: finita.
        maint = host_maintenance(self, rest_dir, int(time.time()) + 1, '-', 'Test (#1101)')
        self.wait_delivered(proj, 'maintenance start delivered')
        self.assertIn('manutenzione: iniziata', self.sent_keys(session)[0])
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('modalità manutenzione', done.stdout)
        self.service_state.write_text('inactive\n')
        proj['stream'].append(['PR #34 CI pass @ccccccc'])
        time.sleep(1.5)
        self.assertEqual(self.sent_keys(session), [])
        maint.unlink()
        self.service_state.write_text('active\n')
        self.wait_delivered(proj, 'maintenance end delivered')
        self.assertIn('manutenzione: finita', self.sent_keys(session)[0])

        # Drain event, re-arm, then operator stop + session close -> clean exit, no failure!
        self.clear_keys(session)
        drain = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(drain.returncode, 0, drain.stderr)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        operator_stop(self, rest_dir, 'supervisor', int(time.time()))
        self.close_session(session)
        self.until(lambda: self.waiter_stopped(proj), 'wait exited cleanly on operator stop')
        self.assertFalse(failed_marker.exists())

        # Same with pause --roles-off: clean exit, no delivery failure.
        (rest_dir / 'supervisor.stopped').unlink()
        self.open_session(session, sid='$3', created=str(int(time.time()) + 2))
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        pause = operator_pause(self, rest_dir, int(time.time()))
        roles_off(self, rest_dir, int(time.time()), roles='supervisor')
        self.close_session(session)
        self.until(lambda: self.waiter_stopped(proj), 'wait exited cleanly on roles-off')
        self.assertFalse(failed_marker.exists())
        pause.unlink()

    def test_maintenance_during_coalesce_preserves_already_read_events(self):
        proj = self.make_project('alpha')
        session = proj['session']
        rest_dir = proj['coord'] / 'rest'
        cursor_path = proj['mine'] / 'events.cursor'
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'

        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '6', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        before_cursor = cursor_path.read_text()

        # Publish event and wait until the waiter advances the cursor and enters coalescing.
        proj['stream'].append(['issue #333 labels +agent:needs-supervisor'])
        self.until(lambda: cursor_path.read_text() != before_cursor,
                   'waiter advanced cursor into coalesce window')

        # Maintenance starts during coalescing: delivers manutenzione: iniziata and restores cursor.
        maint = host_maintenance(self, rest_dir, int(time.time()) + 1, '-', 'Coalesce (#1101)')
        self.wait_delivered(proj, 'maintenance start delivered during coalesce')
        self.assertIn('manutenzione: iniziata', (proj['mine'] / 'last-wake.txt').read_text())
        self.assertFalse(failed_marker.exists())

        # End maintenance -> re-arm gets manutenzione: finita -> next re-arm recovers #333!
        self.clear_keys(session)
        maint.unlink()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('manutenzione: finita', done.stdout)

        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('issue #333 labels +agent:needs-supervisor', done.stdout)
        self.assertFalse(failed_marker.exists())

    def test_empty_mailbox_period_expiry_delivers_tmux_wake_and_rearms(self):
        """Reproduces #1114 / agenda #704: with an empty mailbox and no stream events, period
        expiry in ``--deliver tmux`` delivers a ``periodo:`` wake to tmux instead of leaving
        Codex idle, then re-arming renews the heartbeat and satisfies the watchdog."""
        proj = self.make_project('alpha')
        session = proj['session']
        beat = proj['coord'] / 'heartbeat/supervisor'
        beat_session = proj['coord'] / 'heartbeat/supervisor.session'
        beat_lock = proj['coord'] / 'heartbeat/supervisor.lock'
        beat_wait = proj['coord'] / 'heartbeat/supervisor.wait'
        delivered = proj['coord'] / 'heartbeat/supervisor.delivered'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'
        cursor_path = proj['mine'] / 'events.cursor'

        self.assertEqual([p for p in (proj['coord'] / 'to-supervisor').iterdir() if p.is_file()],
                         [])
        before_cursor = cursor_path.read_text()

        # Arm wait with a short period on an empty mailbox and quiet stream.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', '--period', '2',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'attesa: armata per la sessione {session}', done.stdout)
        self.assertTrue(_lock_held(beat_lock))
        self.assertTrue(beat_wait.exists())
        self.assertFalse(delivered.exists())
        self.assertEqual(self.sent_keys(session), [])
        first_beat_ts, first_beat_period = (int(x) for x in beat.read_text().split())
        self.assertEqual(first_beat_period, 2)

        # Period expires with empty mailbox and no events -> delivered via tmux.
        self.wait_delivered(proj, 'empty-mailbox period expiry delivered to tmux')
        keys = self.sent_keys(session)
        self.assertEqual(len(keys), 2, keys)
        self.assertTrue(keys[0].startswith('LITERAL:[devloop-wake progetto=alpha]'), keys)
        self.assertIn('periodo: 2s senza eventi del supervisore: il controllo periodico', keys[0])
        self.assertEqual(keys[1], 'KEY:Enter')
        self.assertIn('periodo: 2s senza eventi del supervisore: il controllo periodico',
                      (proj['mine'] / 'last-wake.txt').read_text())
        self.assertEqual([p for p in (proj['coord'] / 'to-supervisor').iterdir() if p.is_file()],
                         [])
        self.assertEqual(cursor_path.read_text(), before_cursor)
        self.until(lambda: delivered.exists() and not beat_wait.exists(),
                   'delivered recorded on period expiry')
        self.assertTrue(delivery_ok.exists())
        self.assertIn(' tmux', delivery_ok.read_text())
        self.assertFalse(failed_marker.exists())
        self.assertFalse(_lock_held(beat_lock))

        # Supervisor handles the periodic wake, renews heartbeat and re-arms the wait.
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', '--period', '3600',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse(delivered.exists())
        self.assertTrue(beat_wait.exists())
        self.assertTrue(_lock_held(beat_lock))
        second_beat_ts, second_beat_period = (int(x) for x in beat.read_text().split())
        self.assertGreater(second_beat_ts, first_beat_ts)
        self.assertEqual(second_beat_period, 3600)
        self.assertTrue(beat_session.exists())
        self.assertIn(session, beat_session.read_text())

        # Watchdog sees healthy supervisor with live wait and no anomaly.
        wd = self.run_watchdog(proj)
        self.assertEqual(wd.returncode, 0, wd.stdout + wd.stderr)
        self.assertIn('supervisore ok', wd.stdout)
        self.assertNotIn("avviso all'operatore:", wd.stdout)

    def test_fad_synthetic_mailbox_trial_single_delivery_busy_preserved_and_rearm(self):
        """The delivery trial of FAD (#1254, ops/host/migrate.md, section 3), on synthetic
        messages: with the wait armed and the pane busy no key is sent and the messages stay;
        with the pane free, exactly one delivery for both; a message written during the turn is
        returned at once by the re-arm, without keys; after the supervisor archives them, the
        re-arm renews the heartbeat and the watchdog sees the supervisor healthy."""
        proj = self.make_project('fad')
        session = proj['session']
        box = proj['coord'] / 'to-supervisor'
        beat = proj['coord'] / 'heartbeat/supervisor'
        beat_lock = proj['coord'] / 'heartbeat/supervisor.lock'
        beat_wait = proj['coord'] / 'heartbeat/supervisor.wait'
        delivered = proj['coord'] / 'heartbeat/supervisor.delivered'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'

        # The turn ends with the wait armed; the pane is still busy.
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(_lock_held(beat_lock))
        first_beat = int(beat.read_text().split()[0])
        self.set_pane(session, 'Working (3s • Esc to interrupt)\n')

        # Full mailbox, busy session: two synthetic messages, no key, both kept.
        first = box / '20270101T100000Z-prova1254a.txt'
        second = box / '20270101T100001Z-prova1254b.txt'
        first.write_text('Prova sintetica di consegna (#1254): nessuna azione.\n')
        second.write_text('Prova sintetica di consegna (#1254): nessuna azione.\n')
        time.sleep(1.5)
        self.assertEqual(self.sent_keys(session), [])
        self.assertTrue(first.exists() and second.exists())
        self.assertFalse(failed_marker.exists())

        # Free session: a single delivery for both messages, which stay in the mailbox.
        self.set_pane(session, '› \n? for shortcuts\n')
        self.wait_delivered(proj, 'synthetic messages delivered once the pane is free')
        keys = self.sent_keys(session)
        self.assertEqual(len(keys), 2, keys)
        self.assertTrue(keys[0].startswith('LITERAL:[devloop-wake progetto=fad]'), keys)
        self.assertIn('casella: 2 messaggi', keys[0])
        self.assertEqual(keys[1], 'KEY:Enter')
        wake = (proj['mine'] / 'last-wake.txt').read_text()
        self.assertIn(first.name, wake)
        self.assertIn(second.name, wake)
        self.until(lambda: delivered.exists() and not beat_wait.exists(), 'delivery recorded')
        self.assertIn(' tmux', delivery_ok.read_text())
        self.assertFalse(failed_marker.exists())
        self.assertTrue(first.exists() and second.exists())
        time.sleep(1)
        self.assertEqual(len(self.sent_keys(session)), 2, self.sent_keys(session))

        # During the turn a third message arrives: the re-arm returns it at once, without keys.
        self.clear_keys(session)
        (box / 'done' / first.name).write_bytes(first.read_bytes())
        first.unlink()
        (box / 'done' / second.name).write_bytes(second.read_bytes())
        second.unlink()
        third = box / '20270101T100100Z-prova1254c.txt'
        third.write_text('Prova sintetica di consegna (#1254): nessuna azione.\n')
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'casella: 1 messaggi in {box}: {third.name}', done.stdout)
        self.assertEqual(self.sent_keys(session), [])
        self.assertTrue(third.exists())
        self.assertFalse(_lock_held(beat_lock))

        # The supervisor archives it, ends the turn and re-arms: heartbeat renewed, lock held.
        (box / 'done' / third.name).write_bytes(third.read_bytes())
        third.unlink()
        time.sleep(1.1)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', '--period', '3600',
                             role_session=session)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn(f'attesa: armata per la sessione {session}', done.stdout)
        self.assertTrue(_lock_held(beat_lock))
        self.assertTrue(beat_wait.exists())
        self.assertFalse(delivered.exists())
        self.assertGreater(int(beat.read_text().split()[0]), first_beat)
        self.assertEqual(self.sent_keys(session), [])
        wd = self.run_watchdog(proj)
        self.assertEqual(wd.returncode, 0, wd.stdout + wd.stderr)
        self.assertIn('supervisore ok', wd.stdout)
        self.assertNotIn("avviso all'operatore:", wd.stdout)

    def test_wake_stuck_in_codex_input_draft_retries_enter_or_fails_and_recovers(self):
        """Reproduces #1121 (draft/bozza bug): when Codex leaves a wake in the input draft instead
        of starting a turn, role-wait.sh must retry Enter safely (never into an approval dialog),
        never record delivery-ok on an unaccepted draft, restore the cursor, record delivery-failed,
        and let the next re-arm recover the event (including empty-mailbox period expiry)."""
        proj = self.make_project('alpha')
        session = proj['session']
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'
        delivered = proj['coord'] / 'heartbeat/supervisor.delivered'
        cursor_path = proj['mine'] / 'events.cursor'

        # Case A: Stuck in draft permanently (exact Sicurgest 03:38-03:40 UTC failure). The
        # retries are counted: fast retry interval and the longest window (#1176).
        self.set_behavior(session, 'draft_stuck')
        before_cursor = cursor_path.read_text()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', self.RETRY_WINDOW,
                             role_session=session, start_id='start-1121-a',
                             ops=self.fast_retry_ops())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['issue #1121 labels +agent:ready'])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'stuck draft recorded delivery-failed', seconds=60)
        self.assertIn('bozza-non-inviata', failed_marker.read_text())
        self.assertFalse(delivery_ok.exists())
        self.assertFalse(delivered.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)
        keys = self.sent_keys(session)
        self.assertEqual(sum(1 for k in keys if k.startswith('LITERAL:')), 1, keys)
        self.assertGreaterEqual(sum(1 for k in keys if k == 'KEY:Enter'), 2, keys)

        # Watchdog immediately alerts on bozza-non-inviata.
        wd = self.run_watchdog(proj)
        self.assertEqual(wd.returncode, 0, wd.stdout + wd.stderr)
        self.assertIn('bozza-non-inviata', wd.stdout)
        self.assertIn("avviso all'operatore:", wd.stdout)

        # Recovery: clear watchdog notice, re-arm -> preserved queue event is returned immediately!
        for p in (proj['coord'] / 'to-supervisor').iterdir():
            if p.is_file():
                p.unlink()
        self.set_behavior(session, 'accept')
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-1121-a')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertFalse(failed_marker.exists())
        self.assertIn('issue #1121 labels +agent:ready', done.stdout)

        # Case B: Paste-burst eats 1st Enter; safe 2nd Enter submits and starts the turn!
        self.set_behavior(session, 'retry_once')
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', self.RETRY_WINDOW,
                             role_session=session, start_id='start-1121-a',
                             ops=self.fast_retry_ops())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['PR #1121 CI pass @abcdef1'])
        self.wait_delivered(proj, 'retry_once delivered after 2nd Enter')
        keys = self.sent_keys(session)
        self.assertEqual(sum(1 for k in keys if k.startswith('LITERAL:')), 1, keys)
        self.assertEqual(sum(1 for k in keys if k == 'KEY:Enter'), 2, keys)
        self.assertTrue(delivery_ok.exists())
        self.assertTrue(delivered.exists())
        self.assertFalse(failed_marker.exists())

        # Case C: Approval dialog appears after literal text -> MUST NOT send Enter!
        self.set_behavior(session, 'approval_after_literal')
        self.clear_keys(session)
        delivery_ok.unlink(missing_ok=True)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '4',
                             role_session=session, start_id='start-1121-a')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        before_cursor = cursor_path.read_text()
        proj['stream'].append(['issue #1122 labels +agent:needs-supervisor'])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'approval dialog after literal aborted without Enter')
        self.assertIn('sessione-occupata:domanda-interattiva', failed_marker.read_text())
        self.assertEqual([k for k in self.sent_keys(session) if k == 'KEY:Enter'], [])
        self.assertFalse(delivery_ok.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)

        # Drain preserved #1122 before Case D.
        self.set_behavior(session, 'accept')
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-1121-a')
        self.assertIn('issue #1122 labels +agent:needs-supervisor', done.stdout)

        # Case D: Pane completely ignores input (unchanged) -> fails with turno-non-avviato.
        self.set_behavior(session, 'ignore')
        self.clear_keys(session)
        delivery_ok.unlink(missing_ok=True)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '3',
                             role_session=session, start_id='start-1121-a')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        before_cursor = cursor_path.read_text()
        proj['stream'].append(['issue #1123 labels +agent:ready'])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'unchanged pane failed with turno-non-avviato')
        self.assertIn('turno-non-avviato', failed_marker.read_text())
        self.assertFalse(delivery_ok.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)

        # Drain #1123 and verify fast_done (turn completes before poll) is accepted.
        self.set_behavior(session, 'fast_done')
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-1121-a')
        self.assertIn('issue #1123 labels +agent:ready', done.stdout)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '5',
                             role_session=session, start_id='start-1121-a')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['PR #1124 review approved'])
        self.wait_delivered(proj, 'fast_done turn accepted')
        self.assertTrue(delivery_ok.exists())
        self.assertFalse(failed_marker.exists())

        # Case E: Empty-mailbox period expiry stuck in draft -> fails with bozza-non-inviata.
        self.set_behavior(session, 'draft_stuck')
        self.clear_keys(session)
        delivery_ok.unlink(missing_ok=True)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0', '--period', '1',
                             '--delivery-timeout', '2',
                             role_session=session, start_id='start-1121-a')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'empty-mailbox period expiry stuck in draft failed')
        self.assertIn('bozza-non-inviata', failed_marker.read_text())
        self.assertFalse(delivery_ok.exists())

    def test_start_id_propagation_through_env_stripping_shell_and_isolation(self):
        """Reproduces #1121 (start-id bug): when the CLI shell strips DEVLOOP_ROLE_START_ID and
        DEVLOOP_ROLE_SESSION, explicit --start-id and verified in-session tmux environment preserve
        attribution while foreign/external helpers still record '-' and cross-project panes are
        refused."""
        alpha = self.make_project('alpha')
        beta = self.make_project('beta')
        beat_session = alpha['coord'] / 'heartbeat/supervisor.session'

        # Set tmux session environment as start-role.sh does.
        (self.tmux_dir / f'{alpha["session"]}.env').write_text(
            f'DEVLOOP_ROLE_SESSION={alpha["session"]}\n'
            'DEVLOOP_ROLE_START_ID=tmux-start-1121\n')
        (self.tmux_dir / 'pane.%11').write_text(f'{alpha["session"]}\n')
        (self.tmux_dir / 'pane.%22').write_text(f'{beta["session"]}\n')

        # 1. Explicit --start-id works even when BOTH DEVLOOP_ROLE_SESSION and
        #    DEVLOOP_ROLE_START_ID are stripped by the shell, and overrides a stale env value.
        done = self.run_wait(alpha, '--deliver', 'tmux', '--coalesce', '0',
                             '--start-id', 'explicit-1121', start_id='stale-old-999')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        at, sess, sid = beat_session.read_text().split()
        self.assertTrue(at.isdigit())
        self.assertEqual(sess, alpha['session'])
        self.assertEqual(sid, 'explicit-1121')
        # Re-arm hint in tmux prompt also preserves --start-id for the next turn.
        alpha['stream'].append(['issue #1125 labels +agent:ready'])
        self.wait_delivered(alpha, 'wake delivered with --start-id hint')
        self.assertIn('--start-id explicit-1121', self.sent_keys(alpha['session'])[0])

        # 2. Without --start-id and with env stripped, running INSIDE alpha's tmux pane recovers
        #    DEVLOOP_ROLE_START_ID from alpha's tmux session environment.
        self.clear_keys(alpha['session'])
        done = self.run_wait(alpha, '--deliver', 'tmux', '--coalesce', '0', tmux_pane='%11')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        _, sess, sid = beat_session.read_text().split()
        self.assertEqual(sess, alpha['session'])
        self.assertEqual(sid, 'tmux-start-1121')
        # Stop the waiter cleanly before next subtest.
        alpha['stream'].append(['issue #1126 labels +agent:ready'])
        self.wait_delivered(alpha, 'in-pane wake delivered')

        # 3. Without --start-id and with env stripped, an EXTERNAL process (not inside alpha's
        #    tmux pane) MUST NOT read alpha's tmux env and MUST still record '-'.
        self.clear_keys(alpha['session'])
        done = self.run_wait(alpha, '--deliver', 'tmux', '--coalesce', '0')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        _, sess, sid = beat_session.read_text().split()
        self.assertEqual(sess, alpha['session'])
        self.assertEqual(sid, '-')
        alpha['stream'].append(['issue #1127 labels +agent:ready'])
        self.wait_delivered(alpha, 'external wake drained')

        # 4. Cross-project isolation: running from beta's tmux pane (%22) against alpha is refused
        #    even when DEVLOOP_ROLE_SESSION was stripped!
        self.clear_keys(alpha['session'])
        refused = self.run_wait(alpha, '--deliver', 'tmux', '--coalesce', '0', tmux_pane='%22')
        self.assertEqual(refused.returncode, 1)
        self.assertIn('isolamento fra progetti', refused.stderr)

        # 5. Without --start-id, without env and without TMUX_PANE, process ancestry via /proc
        #    (child of #{pane_pid}) still recovers DEVLOOP_ROLE_START_ID from tmux session env.
        (self.tmux_dir / f'{alpha["session"]}.pane_pid').write_text(f'{os.getpid()}\n')
        try:
            done = self.run_wait(alpha, '--deliver', 'tmux', '--coalesce', '0')
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            _, sess, sid = beat_session.read_text().split()
            self.assertEqual(sess, alpha['session'])
            self.assertEqual(sid, 'tmux-start-1121')
            alpha['stream'].append(['issue #1128 labels +agent:ready'])
            self.wait_delivered(alpha, 'pane_pid ancestry wake drained')
        finally:
            (self.tmux_dir / f'{alpha["session"]}.pane_pid').unlink(missing_ok=True)

        # 6. Invalid --start-id values (such as '-') are rejected with exit 2.
        for bad in ('-', 'bad id', ''):
            with self.subTest(bad_start_id=bad):
                res = self.run_wait(alpha, '--deliver', 'tmux', '--start-id', bad)
                self.assertEqual(res.returncode, 2)

    def test_draft_containing_activity_indicators_is_not_mistaken_for_accepted_turn(self):
        """Regression for R2-1 (#1121): event titles containing CLI busy/dialog text such as
        ``Working (12s)`` or ``Press enter to confirm`` inside the pasted draft must NOT be
        classified as ``accepted`` or ``busy`` before Enter submits the turn."""
        proj = self.make_project('alpha')
        session = proj['session']
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'
        cursor_path = proj['mine'] / 'events.cursor'

        # Stuck draft whose title contains "Working (12s)" -> must send Enter retries, fail with
        # bozza-non-inviata, restore cursor, and NEVER write delivery-ok. The retries are counted:
        # fast retry interval and the longest window (#1176).
        self.set_behavior(session, 'draft_stuck')
        before_cursor = cursor_path.read_text()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', self.RETRY_WINDOW,
                             role_session=session, start_id='start-r2-1',
                             ops=self.fast_retry_ops())
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append([
            'new issue #123 [agent:ready] Correggere Working (12s) nel pannello',
        ])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'draft with Working ( in title failed as bozza-non-inviata', seconds=60)
        keys = self.sent_keys(session)
        self.assertEqual(sum(1 for k in keys if k.startswith('LITERAL:')), 1, keys)
        self.assertGreaterEqual(sum(1 for k in keys if k == 'KEY:Enter'), 2, keys)
        self.assertFalse(delivery_ok.exists())
        self.assertIn('bozza-non-inviata', failed_marker.read_text())
        self.assertEqual(cursor_path.read_text(), before_cursor)
        self.assertIn('Working (12s)', (self.tmux_dir / f'{session}.pane').read_text())

        # Drain preserved event on re-arm, then verify an accepted wake containing both busy and
        # dialog phrases in its title still submits and confirms properly.
        self.set_behavior(session, 'accept')
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-r2-1')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('Correggere Working (12s) nel pannello', done.stdout)

        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '5',
                             role_session=session, start_id='start-r2-1')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append([
            'new issue #124 [agent:ready] Gestire Working (12s) e Press enter to confirm',
        ])
        self.wait_delivered(proj, 'wake with busy/dialog phrases accepted after Enter')
        keys = self.sent_keys(session)
        self.assertEqual(sum(1 for k in keys if k.startswith('LITERAL:')), 1, keys)
        self.assertEqual(sum(1 for k in keys if k == 'KEY:Enter'), 1, keys)
        self.assertTrue(delivery_ok.exists())
        self.assertFalse(failed_marker.exists())

    def test_operational_interrupts_between_literal_or_first_enter_and_retry_abort_draft(self):
        """Regression for R2-2 (#1121): operator pause, maintenance or stop arriving before the
        first Enter or between the first Enter and a retry must NOT send another Enter for
        disallowed wakes, must clear the draft without starting a turn, and must preserve events."""
        proj = self.make_project('alpha')
        session = proj['session']
        rest_dir = proj['coord'] / 'rest'
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'
        cursor_path = proj['mine'] / 'events.cursor'

        # 1. Pause starts after 1st Enter in retry_once (empty mailbox, ordinary event):
        #    MUST NOT send 2nd Enter, must clear draft, restore cursor, enter pause, and later
        #    deliver ripresa: cleanly and recover the preserved event.
        self.set_behavior(session, 'retry_once')
        before_cursor = cursor_path.read_text()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10',
                             role_session=session, start_id='start-r2-2')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['issue #123 labels +agent:ready'])
        self.until(lambda: self.sent_keys(session).count('KEY:Enter') == 1,
                   'first Enter sent in retry_once')
        pause = operator_pause(self, rest_dir, int(time.time()))
        self.until(lambda: (rest_dir / 'supervisor').exists()
                   and 'pausa' in (rest_dir / 'supervisor').read_text()
                   and _lock_held(rest_dir / 'supervisor.lock'),
                   'waiter yielded to pause between first Enter and retry')
        time.sleep(1.3)
        keys = self.sent_keys(session)
        self.assertEqual(keys.count('KEY:Enter'), 1, keys)
        self.assertIn('KEY:C-u', keys)
        self.assertFalse(delivery_ok.exists())
        self.assertFalse(failed_marker.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)
        pane_text = (self.tmux_dir / f'{session}.pane').read_text()
        self.assertNotIn('[devloop-wake', pane_text)
        self.assertNotIn('Working (', pane_text)

        # Resume after pause: ripresa: delivers cleanly and preserved #123 is recovered on re-arm.
        self.set_behavior(session, 'accept')
        self.clear_keys(session)
        pause.unlink()
        self.wait_delivered(proj, 'resume delivered after retry pause')
        self.assertIn('ripresa:', self.sent_keys(session)[0])
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-r2-2')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('issue #123 labels +agent:ready', done.stdout)

        # 2. Pause starts between literal send-keys and 1st Enter: zero Enters sent, draft cleared.
        self.set_behavior(session, 'retry_once')
        self.clear_keys(session)
        delivery_ok.unlink(missing_ok=True)
        before_cursor = cursor_path.read_text()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10',
                             role_session=session, start_id='start-r2-2')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['issue #125 labels +agent:ready'])
        self.until(lambda: any(k.startswith('LITERAL:') for k in self.sent_keys(session)),
                   'literal sent before pause')
        pause = operator_pause(self, rest_dir, int(time.time()))
        self.until(lambda: (rest_dir / 'supervisor').exists()
                   and 'pausa' in (rest_dir / 'supervisor').read_text()
                   and _lock_held(rest_dir / 'supervisor.lock'),
                   'waiter yielded to pause before first Enter')
        self.assertEqual(self.sent_keys(session).count('KEY:Enter'), 0, self.sent_keys(session))
        self.assertFalse(delivery_ok.exists())
        self.assertFalse(failed_marker.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)
        self.assertNotIn('[devloop-wake', (self.tmux_dir / f'{session}.pane').read_text())
        self.set_behavior(session, 'accept')
        self.clear_keys(session)
        pause.unlink()
        self.wait_delivered(proj, 'resume delivered after pre-enter pause')
        self.clear_keys(session)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-r2-2')
        self.assertIn('issue #125 labels +agent:ready', done.stdout)

        # 3. Maintenance starts after 1st Enter in retry_once: ordinary draft cleared,
        #    manutenzione: iniziata delivered cleanly, ordinary event recovered after end.
        self.set_behavior(session, 'retry_once')
        self.clear_keys(session)
        delivery_ok.unlink(missing_ok=True)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10',
                             role_session=session, start_id='start-r2-2')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['issue #126 labels +agent:ready'])
        self.until(lambda: self.sent_keys(session).count('KEY:Enter') == 1,
                   'first Enter sent before maintenance')
        self.set_behavior(session, 'accept')
        maint = host_maintenance(self, rest_dir, int(time.time()) + 1, '-', 'Retry maint (#1121)')
        self.until(lambda: delivery_ok.exists() and self.waiter_stopped(proj),
                   'maintenance delivered after aborting ordinary draft')
        self.assertIn('manutenzione: iniziata', (proj['mine'] / 'last-wake.txt').read_text())
        self.assertFalse(failed_marker.exists())
        self.clear_keys(session)
        maint.unlink()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-r2-2')
        self.assertIn('manutenzione: finita', done.stdout)
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             role_session=session, start_id='start-r2-2')
        self.assertIn('issue #126 labels +agent:ready', done.stdout)

        # 4. Operator stop after 1st Enter in retry_once: exits cleanly without 2nd Enter or
        #    delivery-failed, clears draft, and preserves cursor.
        self.set_behavior(session, 'retry_once')
        self.clear_keys(session)
        delivery_ok.unlink(missing_ok=True)
        before_cursor = cursor_path.read_text()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '10',
                             role_session=session, start_id='start-r2-2')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['issue #127 labels +agent:ready'])
        self.until(lambda: self.sent_keys(session).count('KEY:Enter') == 1,
                   'first Enter sent before operator stop')
        operator_stop(self, rest_dir, 'supervisor', int(time.time()))
        self.until(lambda: self.waiter_stopped(proj),
                   'waiter exited cleanly on operator stop before retry')
        self.assertEqual(self.sent_keys(session).count('KEY:Enter'), 1, self.sent_keys(session))
        self.assertFalse(delivery_ok.exists())
        self.assertFalse(failed_marker.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)
        self.assertNotIn('[devloop-wake', (self.tmux_dir / f'{session}.pane').read_text())

    def test_approval_dialog_above_draft_aborts_without_enter(self):
        """Regression for R3-1 (#1121): an approval dialog appearing above the pasted wake draft
        must classify the pane as ``busy:domanda-interattiva`` and abort with zero Enter keys."""
        proj = self.make_project('alpha')
        session = proj['session']
        failed_marker = proj['coord'] / 'heartbeat/supervisor.delivery-failed'
        delivery_ok = proj['coord'] / 'heartbeat/supervisor.delivery-ok'
        cursor_path = proj['mine'] / 'events.cursor'

        self.set_behavior(session, 'approval_above_draft')
        before_cursor = cursor_path.read_text()
        done = self.run_wait(proj, '--deliver', 'tmux', '--coalesce', '0',
                             '--delivery-timeout', '4',
                             role_session=session, start_id='start-r3-1')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        proj['stream'].append(['issue #1125 labels +agent:needs-supervisor'])
        self.until(lambda: failed_marker.exists() and self.waiter_stopped(proj),
                   'approval dialog above draft aborted without Enter')
        self.assertIn('sessione-occupata:domanda-interattiva', failed_marker.read_text())
        keys = self.sent_keys(session)
        self.assertEqual(sum(1 for k in keys if k.startswith('LITERAL:')), 1, keys)
        self.assertEqual([k for k in keys if k == 'KEY:Enter'], [], keys)
        self.assertFalse(delivery_ok.exists())
        self.assertEqual(cursor_path.read_text(), before_cursor)

    def test_ops_pane_wake_status_classifies_draft_accepted_busy_and_unchanged(self):
        """Unit test for ``ops_pane_wake_status`` in ``ops/lib.sh`` across Codex TUI layouts."""
        tag = 'wake=1797827000-42'
        prompt_working = (
            f'[devloop-wake progetto=a] {tag} evento: 12:34 new issue #123 '
            '[agent:ready] Correggere Working (12s) e Press enter to confirm nel pannello '
            '(dettaglio: /tmp/last-wake.txt). Agisci secondo il runbook e riarma '
            'role-wait.sh --role supervisor --deliver tmux.'
        )
        prompt_coalesced = (
            f'[devloop-wake progetto=a] {tag} evento: A | evento: B Working (12s) '
            '(dettaglio: /tmp/last-wake.txt). Agisci secondo il runbook.'
        )
        cases = (
            ('active turn',
             f'› [devloop-wake progetto=a] {tag} msg\n• Working (1s • Esc to interrupt)\n',
             '', 'accepted'),
            ('interactive approval',
             'Would you like to run the following command?\nPress enter to confirm\n',
             '', 'busy:domanda-interattiva'),
            ('unrelated active turn without tag is busy not accepted',
             '› altro prompt\n• Working (5s • Esc to interrupt)\n  ? for shortcuts\n',
             '', 'busy:turno-attivo'),
            ('single-line draft',
             f'› [devloop-wake progetto=a] {tag} msg\n  ? for shortcuts\n',
             '', 'draft'),
            ('single-line draft containing Working ( without prompt arg',
             f'› [devloop-wake progetto=a] {tag} Correggere Working (12s) nel pannello\n  ? for shortcuts\n',
             '', 'draft'),
            ('single-line draft containing footer phrase context left',
             f'› [devloop-wake progetto=a] {tag} Fix context left indicator\n  ? for shortcuts\n',
             '', 'draft'),
            ('single-line draft containing Working ( and dialog phrase with prompt arg',
             f'› {prompt_working}\n  ? for shortcuts\n',
             prompt_working, 'draft'),
            ('wrapped draft containing Working ( and dialog phrase with prompt arg',
             f'│ › [devloop-wake progetto=a] {tag} evento: 12:34 new issue #123 │\n'
             '│   [agent:ready] Correggere Working (12s) e Press enter to confirm nel pannello │\n'
             '│   (dettaglio: /tmp/last-wake.txt). Agisci secondo il runbook e riarma │\n'
             '│   role-wait.sh --role supervisor --deliver tmux. │\n'
             '  ╰───╯\n  ? for shortcuts  80% context left\n',
             prompt_working, 'draft'),
            ('wrapped draft containing Working ( at column 0 with prompt arg',
             f'› [devloop-wake progetto=a] {tag} evento: 12:34 new issue #123 [agent:ready] Correggere\n'
             'Working (12s) e Press enter to confirm nel pannello (dettaglio: /tmp/last-wake.txt).\n'
             'Agisci secondo il runbook e riarma role-wait.sh --role supervisor --deliver tmux.\n'
             '  ? for shortcuts\n',
             prompt_working, 'draft'),
            ('wrapped coalesced draft with pipe separator',
             f'› [devloop-wake progetto=a] {tag} evento: A\n'
             '| evento: B Working (12s) (dettaglio: /tmp/last-wake.txt).\n'
             'Agisci secondo il runbook.\n  ? for shortcuts\n',
             prompt_coalesced, 'draft'),
            ('draft containing Working ( accepted once CLI spinner appears after draft',
             f'› {prompt_working}\n• Working (0s • Esc to interrupt)\n  ? for shortcuts\n',
             prompt_working, 'accepted'),
            ('approval dialog below draft',
             f'› {prompt_working}\nWould you like to run the following command?\nPress enter to confirm\n',
             prompt_working, 'busy:domanda-interattiva'),
            ('approval dialog above draft without prompt arg',
             f'Would you like to run the following command?\nPress enter to confirm\n'
             f'› [devloop-wake progetto=a] {tag} msg\n  ? for shortcuts\n',
             '', 'busy:domanda-interattiva'),
            ('approval dialog above draft with prompt arg',
             f'Would you like to run the following command?\nPress enter to confirm\n'
             f'› {prompt_working}\n  ? for shortcuts\n',
             prompt_working, 'busy:domanda-interattiva'),
            ('approval dialog above wrapped draft containing dialog text',
             'Would you like to run the following command?\nPress enter to confirm\n'
             f'│ › [devloop-wake progetto=a] {tag} evento: 12:34 new issue #123 │\n'
             '│   [agent:ready] Correggere Working (12s) e Press enter to confirm nel pannello │\n'
             '│   (dettaglio: /tmp/last-wake.txt). Agisci secondo il runbook e riarma │\n'
             '│   role-wait.sh --role supervisor --deliver tmux. │\n'
             '  ╰───╯\n  ? for shortcuts  80% context left\n',
             prompt_working, 'busy:domanda-interattiva'),
            ('approval dialog above draft without prompt glyph on wake line',
             '› previous prompt\n'
             'Would you like to run the following command?\nPress enter to confirm\n'
             f'  [devloop-wake progetto=a] {tag} msg\n  ? for shortcuts\n',
             prompt_working, 'busy:domanda-interattiva'),
            ('approval dialog above wrapped draft longer than 12 lines',
             'Would you like to run the following command?\nPress enter to confirm\n'
             f'› [devloop-wake progetto=a] {tag}\n'
             + ''.join(f'  wrapped draft line {i}\n' for i in range(1, 14))
             + '  ? for shortcuts\n',
             '', 'busy:domanda-interattiva'),
            ('approval dialog below draft with ctrl+c to cancel on last line',
             f'› [devloop-wake progetto=a] {tag} msg\nRun git status?\nPress enter to confirm or ctrl+c to cancel\n',
             '', 'busy:domanda-interattiva'),
            ('approval dialog without tag and ctrl+c to cancel on last line',
             'Run git status?\nPress enter to confirm or ctrl+c to cancel\n',
             '', 'busy:domanda-interattiva'),
            ('old active indicator in history above new draft is still draft',
             f'› [devloop-wake progetto=a] wake=100-1 old\n• Working (12s • Esc to interrupt)\n'
             f'› [devloop-wake progetto=a] {tag} new\n  ? for shortcuts\n',
             '', 'draft'),
            ('multi-line wrapped draft with footer',
             f'│ › [devloop-wake progetto=a] {tag}\n  second line of wake\n\n  ╰───\n  ? for shortcuts  80% context left\n',
             '', 'draft'),
            ('old wake in history, new wake stuck in draft',
             f'› [devloop-wake progetto=a] wake=100-1 old\n• Handled.\n› [devloop-wake progetto=a] {tag} new\n  ? for shortcuts\n',
             '', 'draft'),
            ('old wake in history, idle prompt (new wake ignored)',
             '› [devloop-wake progetto=a] wake=100-1 old\n• Handled.\n› \n  ? for shortcuts\n',
             '', 'unchanged'),
            ('fast completed turn moved above empty prompt',
             f'› [devloop-wake progetto=a] {tag} msg\n• Done.\n› \n  ? for shortcuts\n',
             '', 'accepted'),
            ('assistant bullet immediately below wake',
             f'› [devloop-wake progetto=a] {tag} msg\n• Reading last-wake.txt\n  ? for shortcuts\n',
             '', 'accepted'),
            ('idle pane unchanged',
             '› \n  ? for shortcuts\n',
             '', 'unchanged'),
        )
        for label, pane_text, prompt_arg, expected in cases:
            with self.subTest(case=label):
                cmd = (f'. {shlex.quote(str(OPS / "lib.sh"))}; '
                       'if [ -n "$3" ]; then ops_pane_wake_status "$1" "$2" "$3"; '
                       'else ops_pane_wake_status "$1" "$2"; fi')
                done = subprocess.run(
                    [BASH, '-c', cmd, '_', pane_text, tag, prompt_arg],
                    capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=15,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
                self.assertEqual(done.stdout.strip(), expected)


class CheckHostAndStartRoleDeliveryTests(CheckHostCase):
    """``check-host.sh`` and ``start-role.sh --verify-delivery`` distinguish open session, live
    wait and successful/failed delivery (#1101)."""

    def sessions_section(self):
        params = self.params(DEVLOOP_USER=ME, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT)
        done = self.run_script('host/check-host.sh', '--read-only', '--params', str(params))
        out = done.stdout
        return out[out.index('==> Sessioni dei ruoli'):out.index('==> Esito')]

    def test_check_host_distinguishes_open_session_live_wait_and_delivery(self):
        self.sessions.write_text('devloop-supervisor\n')
        now = int(time.time())
        beat = self.box / 'heartbeat/supervisor'
        wait_state = self.box / 'heartbeat/supervisor.wait'
        wait_lock = self.box / 'heartbeat/supervisor.lock'
        deliv_ok = self.box / 'heartbeat/supervisor.delivery-ok'
        deliv_fail = self.box / 'heartbeat/supervisor.delivery-failed'

        beat.write_text(f'{now - 30} 3600\n')
        wait_state.write_text(f'{now - 30} tmux\n')
        wait_lock.write_text('')

        # Session open + fresh heartbeat, but lock NOT held -> warns wait not alive.
        sec = self.sessions_section()
        self.assertIn('ATTENZIONE:', sec)
        self.assertIn("non è viva", sec)

        # Lock held -> ok, attesa viva; with delivery-ok -> also reports last successful delivery.
        with wait_lock.open('r') as fh:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                sec = self.sessions_section()
                self.assertIn('ok: sessione devloop-supervisor aperta', sec)
                self.assertIn('attesa viva (tmux)', sec)
                self.assertNotIn('ATTENZIONE:', sec)

                deliv_ok.write_text(f'{now - 10}\n')
                sec = self.sessions_section()
                self.assertIn('ultima consegna riuscita', sec)
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

        # Delivery failure -> immediate warning even with fresh heartbeat (including draft stuck).
        wait_state.unlink()
        for reason in ('sessione-chiusa', 'bozza-non-inviata'):
            with self.subTest(reason=reason):
                deliv_fail.write_text(f'{now - 5} {reason}\n')
                sec = self.sessions_section()
                self.assertIn('ATTENZIONE:', sec)
                self.assertIn(f'non è riuscita ({reason})', sec)


class StartRoleVerifyDeliveryTests(OpsTestCase):
    """``ops/host/start-role.sh`` for Codex and ``--verify-delivery``: distinguishes closed
    session, open session without live wait, delivery failure, and confirmed delivery (#1101)."""

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR,))
        self.checkout = self.tmp / 'checkout'
        for name in ('ops/lib.sh', 'ops/host/start-role.sh', 'devloop/config.toml',
                     'docs/devloop/roles/supervisor.md', 'docs/devloop/roles/host.md'):
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.checkout / name)
        self.state = self.tmp / 'state'
        self.state.mkdir()
        (self.state / 'config.local.toml').write_text(
            '[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
            'provider = "openai"\nmodel = "gpt-6.2-sol"\n')
        self.clone = self.home / 'supervisor/devloop'
        self.clone.mkdir(parents=True)
        self.box = self.tmp / 'coordination'
        for sub in ('heartbeat', 'rest', 'to-supervisor/done'):
            (self.box / sub).mkdir(parents=True)
        self.params_file = self.params(
            SUPERVISOR_USER=FAKE_SUPERVISOR, SUPERVISOR_CLONE=str(self.clone),
            STATE_DIR=str(self.state), COORDINATION_DIR=str(self.box))
        self.shim('sudo', '''[ "$1" = -u ] || exit 97
user=$2; shift 2
[ "$1" = -H ] && shift
[ "$1" = -- ] && shift
OPS_TEST_AS=$user exec "$@"''')
        # With OPS_TEST_PROBE_SYNC (scenarios that answer the probe, #1138) has-session, the first
        # step of each round of start-role.sh's probe loop and so before its deadline check, waits
        # while the probe is still in the inbox and the simulated Codex has not finished handling
        # it: the verdict follows the simulator's answer, not the race with --startup-timeout.
        self.shim('tmux', '''case $1 in
has-session)
    if [ -n "${OPS_TEST_PROBE_SYNC:-}" ]; then
        for _ in $(seq 1 250); do
            [ -e "$OPS_TEST_CALLS.probe-handled" ] && break
            [ -n "$(find "$OPS_TEST_BOX/to-supervisor" -maxdepth 1 -type f ! -name '.*' | head -n 1)" ] || break
            sleep 0.1
        done
    fi
    grep -qxF -- "${3#=}" "$OPS_TEST_CALLS.sessions" 2>/dev/null && exit 0
    exit 1 ;;
set-environment)
    shift
    while [ $# -gt 0 ]; do
        case $1 in -t) target=${2#=}; target=${target%:}; shift 2 ;; *) break ;; esac
    done
    printf '%s=%s\\n' "$1" "$2" >> "$OPS_TEST_CALLS.$target.env"
    exit 0 ;;
display-message)
    while [ $# -gt 0 ]; do
        case $1 in -p) shift ;; -t) shift 2 ;; *) fmt=$1; shift ;; esac
    done
    case "$fmt" in
        '#{pane_in_mode}') echo 0; exit 0 ;;
    esac
    exit 2 ;;
capture-pane)
    echo x >> "$OPS_TEST_CALLS.captures"
    cat "$OPS_TEST_CALLS.pane" 2>/dev/null || true
    exit 0 ;;
new-session)
    shift
    while [ $# -gt 0 ]; do
        case $1 in -d) shift ;; -s) session=$2; shift 2 ;; -c) dir=$2; shift 2 ;; *) break ;; esac
    done
    echo "$session" >> "$OPS_TEST_CALLS.sessions"
    cd "$dir" && "$@" >> "$OPS_TEST_CALLS.pane" 2>&1 &
    echo $! >> "$OPS_TEST_CALLS.pids"
    exit 0 ;;
esac
exit 2''')
        # Simulated Codex CLI controlled by OPS_TEST_SCENARIO:
        # - beat_only: writes heartbeat without holding wait lock;
        # - alive_no_answer: writes heartbeat + holds lock, never answers probe;
        # - alive_fail_delivery: holds lock, writes delivery-failed once probe arrives;
        # - initial_turn_busy: holds lock, keeps pane busy on the initial turn;
        # - handled_without_delivery: archives probe + updates heartbeat without recording delivery;
        # - unrelated_delivery: records delivery-ok without matching probe tag, archives probe;
        # - full_delivery: finishes busy initial turn, verifies probe arrives only after turn end,
        #   records correlated tmux delivery-ok + delivered, archives probe, re-arms with fresh beat.
        # The scenarios that answer the probe find it with await_probe (OPS_TEST_PROBE_DELAY
        # simulates a slow simulator, #1138) and mark the end of their handling with probe_handled.
        fake_codex = self.home / 'supervisor/.local/bin/codex'
        fake_codex.parent.mkdir(parents=True)
        fake_codex.write_text('''#!/usr/bin/env bash
printf '%s\\0' "$@" > "$PWD/codex-args"
box=$OPS_TEST_BOX
beat=$box/heartbeat/supervisor
lock=$box/heartbeat/supervisor.lock
waitf=$box/heartbeat/supervisor.wait
pane=$OPS_TEST_CALLS.pane
now=$(date +%s)
write_beat() {
    local ts=${1:-$(date +%s)} start_id=${2-${DEVLOOP_ROLE_START_ID:-}} tmp
    tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
    printf '%s 3600\\n' "$ts" > "$tmp"
    mv -f "$tmp" "$beat"
    tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
    printf '%s %s %s\\n' "$ts" "${DEVLOOP_ROLE_SESSION:-}" "$start_id" > "$tmp"
    mv -f "$tmp" "$beat.session"
}
# handle_probe: a correlated tmux delivery of the probe, its archive and a re-arm with a fresh beat.
handle_probe() {
    await_probe || exit 1
    name=$(basename "$msg")
    tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
    printf '%s tmux probe=%s\\n' "$(date +%s)" "$name" > "$tmp"
    mv -f "$tmp" "$box/heartbeat/supervisor.delivery-ok"
    printf '%s\\n' "$(date +%s)" > "$box/heartbeat/supervisor.delivered"
    mv "$msg" "$box/to-supervisor/done/$name"
    sleep 0.2
    rm -f "$box/heartbeat/supervisor.delivered"
    write_beat '' "${1-${DEVLOOP_ROLE_START_ID:-}}"
    probe_handled
}
# await_probe: sets msg to the first probe of the inbox (up to 25s), after OPS_TEST_PROBE_DELAY.
await_probe() {
    msg=''
    for _ in $(seq 1 250); do
        msg=$(find "$box/to-supervisor" -maxdepth 1 -type f ! -name '.*' | head -n 1)
        if [ -n "$msg" ]; then
            sleep "${OPS_TEST_PROBE_DELAY:-0}"
            return 0
        fi
        sleep 0.1
    done
    return 1
}
# probe_handled: the simulator has finished answering the probe (archive, re-arm or failure).
probe_handled() {
    : > "$OPS_TEST_CALLS.probe-handled"
}
case "$OPS_TEST_SCENARIO" in
    beat_only)
        write_beat "$now"
        printf 'Codex ended turn without wait.\\n'
        ;;
    alive_no_answer)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        sleep 15
        ;;
    initial_turn_busy)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf 'Working (15s • Esc to interrupt)\\n' > "$pane"
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        sleep 15
        ;;
    alive_fail_delivery)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        await_probe || exit 1
        printf '%s sessione-occupata:turno-attivo\\n' "$(date +%s)" > "$box/heartbeat/supervisor.delivery-failed"
        rm -f "$waitf"
        probe_handled
        exit 1
        ;;
    handled_without_delivery)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        await_probe || exit 1
        mv "$msg" "$box/to-supervisor/done/$(basename "$msg")"
        sleep 0.2
        write_beat
        probe_handled
        sleep 10
        exit 0
        ;;
    unrelated_delivery)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        await_probe || exit 1
        tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
        printf '%s tmux\\n' "$(date +%s)" > "$tmp"
        mv -f "$tmp" "$box/heartbeat/supervisor.delivery-ok"
        mv "$msg" "$box/to-supervisor/done/$(basename "$msg")"
        sleep 0.2
        write_beat
        probe_handled
        sleep 10
        exit 0
        ;;
    post_probe_unattributed)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf '› \\n? for shortcuts\\n' > "$pane"
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        await_probe || exit 1
        name=$(basename "$msg")
        tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
        printf '%s tmux probe=%s\\n' "$(date +%s)" "$name" > "$tmp"
        mv -f "$tmp" "$box/heartbeat/supervisor.delivery-ok"
        printf '%s\\n' "$(date +%s)" > "$box/heartbeat/supervisor.delivered"
        mv "$msg" "$box/to-supervisor/done/$name"
        sleep 0.2
        rm -f "$box/heartbeat/supervisor.delivered"
        # Post-probe re-arm loses DEVLOOP_ROLE_START_ID ('-'): MUST be rejected!
        ts=$(date +%s)
        tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
        printf '%s 3600\\n' "$ts" > "$tmp"
        mv -f "$tmp" "$beat"
        tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
        printf '%s %s -\\n' "$ts" "${DEVLOOP_ROLE_SESSION:-}" > "$tmp"
        mv -f "$tmp" "$beat.session"
        probe_handled
        sleep 10
        exit 0
        ;;
    probe_stuck_in_draft)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf '› \\n? for shortcuts\\n' > "$pane"
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        await_probe || exit 1
        printf '› [devloop-wake progetto=_default] casella: 1 messaggi\\n  ? for shortcuts\\n' > "$pane"
        printf '%s bozza-non-inviata\\n' "$(date +%s)" > "$box/heartbeat/supervisor.delivery-failed"
        rm -f "$waitf"
        probe_handled
        exit 1
        ;;
    no_beat)
        printf '› \\n? for shortcuts\\n' > "$pane"
        sleep 15
        ;;
    stdout_unattributed)
        # The field case of #1170: the new session arms its wait as stdout ("wait") without
        # --start-id, so its beat has the session but '-' as the start identifier.
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf '› \\n? for shortcuts\\n' > "$pane"
        write_beat "$now" -
        printf '%s wait\\n' "$now" > "$waitf"
        sleep 15
        ;;
    stdout_attributed)
        # A stdout wait with the right start identifier: the role starts, but Codex gets no wake.
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf '› \\n? for shortcuts\\n' > "$pane"
        write_beat "$now"
        printf '%s wait\\n' "$now" > "$waitf"
        sleep 15
        ;;
    stdout_foreign_start)
        # A leftover helper of a previous start: fresh beat and stdout wait of the session, but an
        # explicit start identifier that is not this start's.
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf '› \\n? for shortcuts\\n' > "$pane"
        write_beat "$now" previous-start-999
        printf '%s wait\\n' "$now" > "$waitf"
        sleep 15
        ;;
    stdout_during_initial_turn)
        # A tmux wait with the right start identifier while the initial turn is busy; once
        # start-role.sh reads the busy pane (its wait for the end of the initial turn), the wait
        # turns into stdout with a fresh beat of this start.
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf 'Working (15s • Esc to interrupt)\\n' > "$pane"
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        for _ in $(seq 1 250); do
            [ -s "$OPS_TEST_CALLS.captures" ] && break
            sleep 0.1
        done
        sleep 1.1
        write_beat
        printf '%s wait\\n' "$(date +%s)" > "$waitf"
        sleep 15
        ;;
    stdout_then_rearm)
        # The accidental stdout wait, then the re-arm that start-role.sh prints at once in its log
        # (OPS_TEST_STDERR): the simulator reads it there, ends the stdout wait and runs it, then
        # answers the probe like full_delivery.
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf '› \\n? for shortcuts\\n' > "$pane"
        write_beat "$now" -
        printf '%s wait\\n' "$now" > "$waitf"
        rearm=''
        for _ in $(seq 1 250); do
            rearm=$(grep -o 'lanciare [^(]*' "$OPS_TEST_STDERR" 2>/dev/null | head -n 1)
            [ -n "$rearm" ] && break
            sleep 0.1
        done
        printf '%s\\n' "$rearm" > "$PWD/rearm-seen"
        case $rearm in *'--deliver tmux --start-id '*) ;; *) exit 1 ;; esac
        rearm_id=$(printf '%s' "$rearm" | sed -n 's/.*--start-id \\([A-Za-z0-9._-]*\\).*/\\1/p')
        [ -n "$rearm_id" ] || exit 1
        rm -f "$waitf"
        exec 9>&-
        exec 9>>"$lock"
        flock -n 9 || exit 1
        write_beat '' "$rearm_id"
        printf '%s tmux\\n' "$(date +%s)" > "$waitf"
        handle_probe "$rearm_id"
        sleep 10
        exit 0
        ;;
    full_delivery)
        exec 9>>"$lock"
        flock -n 9 || exit 1
        printf 'Working (1s • Esc to interrupt)\\n' > "$pane"
        write_beat "$now"
        printf '%s tmux\\n' "$now" > "$waitf"
        sleep 0.5
        if [ -n "$(find "$box/to-supervisor" -maxdepth 1 -type f ! -name '.*' | head -n 1)" ]; then
            printf 'probe-dropped-during-initial-turn\\n' > "$PWD/probe-early"
            exit 1
        fi
        printf '› \\n? for shortcuts\\n' > "$pane"
        await_probe || exit 1
        name=$(basename "$msg")
        tmp=$(mktemp "$box/heartbeat/.tmp-XXXXXX")
        printf '%s tmux probe=%s\\n' "$(date +%s)" "$name" > "$tmp"
        mv -f "$tmp" "$box/heartbeat/supervisor.delivery-ok"
        printf '%s\\n' "$(date +%s)" > "$box/heartbeat/supervisor.delivered"
        mv "$msg" "$box/to-supervisor/done/$name"
        sleep 0.2
        rm -f "$box/heartbeat/supervisor.delivered"
        write_beat
        probe_handled
        sleep 10
        exit 0
        ;;
esac
''')
        fake_codex.chmod(0o755)
        self.addCleanup(self._cleanup_children)

    def _cleanup_children(self):
        pids_file = Path(f'{self.calls}.pids')
        if not pids_file.exists():
            return
        for raw in pids_file.read_text().splitlines():
            if raw.strip().isdigit():
                try:
                    os.kill(int(raw.strip()), signal.SIGKILL)
                except ProcessLookupError:
                    continue
        pids_file.unlink(missing_ok=True)

    def run_start(self, scenario, *extra, answers_probe=False, probe_delay=0):
        """Runs start-role.sh with the simulated Codex of ``scenario``. ``answers_probe``: the
        scenario answers the probe, and start-role.sh's probe loop waits for that answer
        (OPS_TEST_PROBE_SYNC); without it the case checks a real timeout. ``probe_delay``: seconds
        the simulator waits after finding the probe. The stderr of start-role.sh, its local log,
        goes to a file the simulator can read while it runs (OPS_TEST_STDERR, #1170)."""
        self._cleanup_children()
        for suffix in ('sessions', 'pane', 'probe-handled', 'captures', 'devloop-supervisor.env'):
            Path(f'{self.calls}.{suffix}').unlink(missing_ok=True)
        for name in ('probe-early', 'rearm-seen'):
            (self.clone / name).unlink(missing_ok=True)
        for p in (self.box / 'heartbeat').iterdir():
            p.unlink()
        for sub in ('to-supervisor', 'to-supervisor/done'):
            for p in (self.box / sub).iterdir():
                if p.is_file():
                    p.unlink()
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8', OPS_TEST_BOX=str(self.box),
                   OPS_TEST_SCENARIO=scenario, OPS_TEST_PROBE_DELAY=str(probe_delay),
                   OPS_TEST_PROBE_SYNC='1' if answers_probe else '')
        stderr_file = self.tmp / 'start-role.stderr'
        env['OPS_TEST_STDERR'] = str(stderr_file)
        with stderr_file.open('w') as err:
            done = subprocess.run(
                [BASH, str(self.checkout / 'ops/host/start-role.sh'), '--params',
                 str(self.params_file), *extra, 'supervisor'],
                stdout=subprocess.PIPE, stderr=err, text=True, env=env,
                stdin=subprocess.DEVNULL, timeout=30)
        done.stderr = stderr_file.read_text()
        return done

    def start_id(self):
        """The start identifier start-role.sh put in the tmux environment of the session."""
        for line in Path(f'{self.calls}.devloop-supervisor.env').read_text().splitlines():
            if line.startswith('DEVLOOP_ROLE_START_ID='):
                return line.split('=', 1)[1]
        self.fail('DEVLOOP_ROLE_START_ID not set in the tmux environment of the session')

    def test_start_role_reports_stdout_wait_without_start_id_at_once(self):
        """#1170: a new beat of the awaited session, but armed as a stdout wait without the start
        identifier, is reported at once in the local log with the exact re-arm, and the verdict
        at the limit names it, distinct from a supervisor that wrote no beat."""
        done = self.run_start('stdout_unattributed', '--startup-timeout', '3', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        start_id = self.start_id()
        warning = ('ATTENZIONE: il supervisor ha scritto un battito nuovo della sessione '
                   'devloop-supervisor')
        self.assertIn(warning, done.stderr)
        self.assertIn("identificativo dell'avvio mancante ('-')", done.stderr)
        self.assertIn('attesa in modalità stdout invece che tmux', done.stderr)
        rearm = (f'role-wait.sh --role supervisor --deliver tmux --start-id {start_id} '
                 "(ops/host/migrate.md, «L'attesa stdout del supervisore Codex all'avvio (#1170)»)")
        self.assertIn(rearm, done.stderr)
        # The warning comes before the verdict at the limit, reported once.
        headline = done.stderr.index('start-role.sh: il supervisor non ha scritto un primo battito '
                                     'attribuibile alla nuova sessione devloop-supervisor')
        self.assertLess(done.stderr.index(warning), headline)
        self.assertEqual(done.stderr.count(warning), 1)
        self.assertIn('ha scritto un battito nuovo della sessione, ma la sua attesa è armata male',
                      done.stderr[headline:])
        self.assertIn(rearm, done.stderr[headline:])
        self.assertNotIn('non ha scritto il primo battito', done.stderr)
        self.assertNotIn('rilevato solo un battito senza identificativo', done.stderr)

        # A supervisor that wrote no beat keeps its own verdict, without the misarmed wait.
        done = self.run_start('no_beat', '--startup-timeout', '2', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('il supervisor non ha scritto il primo battito', done.stderr)
        self.assertNotIn('armata male', done.stdout + done.stderr)
        self.assertNotIn('Riarmo:', done.stdout + done.stderr)

    def test_start_role_reports_codex_stdout_wait_with_start_id(self):
        """#1170: a Codex stdout wait with the right start identifier starts the role, but it is
        still reported at once; the verification of the delivery keeps requiring tmux."""
        done = self.run_start('stdout_attributed', '--startup-timeout', '3')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('attesa in modalità stdout invece che tmux', done.stderr)
        self.assertNotIn("identificativo dell'avvio mancante", done.stderr)
        self.assertIn(f'--deliver tmux --start-id {self.start_id()} ', done.stderr)

        done = self.run_start('stdout_attributed', '--startup-timeout', '2', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('Attesa armata male: attesa in modalità stdout invece che tmux', done.stderr)

    def test_start_role_stdout_wait_of_previous_start_is_not_misarmed(self):
        """#1170: a fresh beat and stdout wait of the session, but with the explicit start
        identifier of a previous start, is a leftover helper: no misarmed wait nor re-arm of the
        new session, and the verdict of the unattributable beat stays."""
        done = self.run_start('stdout_foreign_start', '--startup-timeout', '2', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('rilevato solo un battito senza identificativo della nuova sessione o di un '
                      'avvio precedente', done.stderr)
        self.assertNotIn('armata male', done.stdout + done.stderr)
        self.assertNotIn('Riarmo:', done.stdout + done.stderr)

    def test_start_role_reports_stdout_wait_during_initial_turn(self):
        """#1170: a wait that turns into stdout while --verify-delivery waits for the end of the
        initial turn is reported at once, before the verdict at the limit."""
        done = self.run_start('stdout_during_initial_turn', '--startup-timeout', '5',
                              '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        warning = ('ATTENZIONE: il supervisor ha scritto un battito nuovo della sessione '
                   'devloop-supervisor')
        self.assertEqual(done.stderr.count(warning), 1, done.stderr)
        headline = done.stderr.index('start-role.sh: sessione devloop-supervisor aperta e attesa '
                                     'viva, ma il turno iniziale è ancora occupato')
        self.assertLess(done.stderr.index(warning), headline)
        self.assertIn('attesa in modalità stdout invece che tmux', done.stderr[:headline])
        self.assertNotIn("identificativo dell'avvio mancante", done.stderr)

    def test_start_role_accidental_stdout_wait_then_rearm_completes_verification(self):
        """#1170: the simulated Codex session arms a stdout wait by accident, then runs the re-arm
        start-role.sh printed at once in its log: tmux wait with the real start identifier,
        delivery of the probe, its archive and the re-arm, and the verification passes."""
        done = self.run_start('stdout_then_rearm', '--startup-timeout', '12', '--verify-delivery',
                              answers_probe=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn('Sessione avviata: sessione devloop-supervisor aperta, attesa viva, '
                      'consegna riuscita.', done.stdout)
        start_id = self.start_id()
        self.assertIn(f'--deliver tmux --start-id {start_id}',
                      (self.clone / 'rearm-seen').read_text())
        self.assertIn('la sua attesa è armata male', done.stderr)
        _, sess, marker_id = (self.box / 'heartbeat/supervisor.session').read_text().split()
        self.assertEqual((sess, marker_id), ('devloop-supervisor', start_id))
        archived = [p.name for p in (self.box / 'to-supervisor/done').iterdir()]
        self.assertEqual(len(archived), 1, archived)
        self.assertIn('-startup-probe-', archived[0])

    def test_start_role_codex_prompt_and_verify_delivery_verdicts(self):
        """The cases where the simulated Codex answers the probe (#1138: synchronised with
        answers_probe, so the verdict does not race with --startup-timeout)."""
        # 1. Full delivery succeeds only after initial turn ends and with correlated tmux delivery;
        # Codex gets --deliver tmux + sandbox/approval flags.
        done = self.run_start('full_delivery', '--startup-timeout', '8', '--verify-delivery',
                              answers_probe=True)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertFalse((self.clone / 'probe-early').exists())
        self.assertIn('Sessione avviata: sessione devloop-supervisor aperta, attesa viva, '
                      'consegna riuscita.', done.stdout)
        args = (self.clone / 'codex-args').read_text().split('\0')[:-1]
        self.assertEqual(args[:6], ['--model', 'gpt-6.2-sol', '--sandbox', 'workspace-write',
                                    '--ask-for-approval', 'on-request'])
        self.assertIn('role-wait.sh --role supervisor --deliver tmux --start-id ', args[-1])
        tmux_env = Path(f'{self.calls}.devloop-supervisor.env').read_text()
        self.assertIn('DEVLOOP_ROLE_SESSION=devloop-supervisor', tmux_env)
        self.assertIn('DEVLOOP_ROLE_START_ID=', tmux_env)

        # 2. Session open + wait alive, but delivery fails -> fails reporting delivery failure.
        done = self.run_start('alive_fail_delivery', '--startup-timeout', '6', '--verify-delivery',
                              answers_probe=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('consegna della sveglia non è riuscita', done.stderr)
        self.assertIn('sessione-occupata:turno-attivo', done.stderr)

        # 3. Probe archived and heartbeat refreshed WITHOUT any delivery recorded -> MUST fail!
        # 4. Unrelated delivery-ok (not correlated to the probe) -> MUST fail!
        for scenario in ('handled_without_delivery', 'unrelated_delivery'):
            with self.subTest(scenario=scenario):
                done = self.run_start(scenario, '--startup-timeout', '2', '--verify-delivery',
                                      answers_probe=True)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
                self.assertIn('senza alcuna consegna registrata', done.stderr)
                archived = [p.name for p in (self.box / 'to-supervisor/done').iterdir()]
                self.assertEqual(len(archived), 1, archived)
                self.assertIn('-startup-probe-', archived[0])

        # 5. Post-probe re-arm loses DEVLOOP_ROLE_START_ID ('-') -> MUST fail!
        done = self.run_start('post_probe_unattributed', '--startup-timeout', '3',
                              '--verify-delivery', answers_probe=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('non è stata confermata', done.stderr)

        # 6. Probe delivery left stuck in draft (bozza-non-inviata) -> fails immediately with cause!
        done = self.run_start('probe_stuck_in_draft', '--startup-timeout', '5',
                              '--verify-delivery', answers_probe=True)
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('bozza-non-inviata', done.stderr)

    def test_start_role_codex_verify_delivery_timeout_verdicts(self):
        """The cases that must really reach --startup-timeout: nobody answers a probe, so the
        probe loop is not synchronised with the simulator (#1138)."""
        # 1. Session open + heartbeat written, but wait NOT alive -> fails distinguishing them.
        done = self.run_start('beat_only', '--startup-timeout', '2', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('attesa', done.stderr)
        self.assertIn('non è viva', done.stderr)

        # 2. Session open + wait alive, but probe unanswered -> fails and removes unread probe.
        done = self.run_start('alive_no_answer', '--startup-timeout', '2', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn('verifica della consegna', done.stderr)
        self.assertIn('sonda non gestita', done.stderr)
        unread = [p for p in (self.box / 'to-supervisor').iterdir()
                  if p.is_file() and not p.name.startswith('.')]
        self.assertEqual(unread, [])

        # 3. Initial turn never finishes (pane stays busy) -> fails without dropping a probe.
        done = self.run_start('initial_turn_busy', '--startup-timeout', '2', '--verify-delivery')
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
        self.assertIn('il turno iniziale è ancora occupato (turno-attivo)', done.stderr)
        unread = [p for p in (self.box / 'to-supervisor').iterdir()
                  if p.is_file() and not p.name.startswith('.')]
        self.assertEqual(unread, [])

    def test_start_role_verify_delivery_verdicts_do_not_depend_on_simulator_speed(self):
        """#1138: the simulator answers the probe only after the startup deadline (as a loaded
        host can do): the verdicts of the archived probe without delivery and of the unrelated
        delivery stay the same, not the timeout of the unhandled probe."""
        for scenario in ('handled_without_delivery', 'unrelated_delivery'):
            with self.subTest(scenario=scenario):
                done = self.run_start(scenario, '--startup-timeout', '2', '--verify-delivery',
                                      answers_probe=True, probe_delay=3)
                self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
                self.assertNotIn('Sessione avviata', done.stdout + done.stderr)
                self.assertIn('senza alcuna consegna registrata', done.stderr)
                self.assertNotIn('sonda non gestita', done.stderr)

    def test_start_role_end_to_end_real_waiter_through_env_stripping_shell(self):
        """End-to-end #1121: start-role.sh launches Codex whose shell strips DEVLOOP_ROLE_START_ID
        and DEVLOOP_ROLE_SESSION before executing real role-wait.sh --deliver tmux --start-id;
        startup attribution, post-turn probe delivery, archive and re-arm all succeed."""
        sup_ops = self.tmp / 'lib/devloop-supervisor'
        (sup_ops / 'host').mkdir(parents=True, exist_ok=True)
        for rel in ('lib.sh', 'host/role-wait.sh', 'host/mailbox.sh'):
            shutil.copy2(OPS / rel, sup_ops / rel)
        params_sup = self.params(
            DEVLOOP_USER=FAKE_DEVLOOP, SUPERVISOR_USER=ME, AGENT_USER=FAKE_AGENT,
            SUPERVISOR_CLONE=str(self.clone), STATE_DIR=str(self.state),
            COORDINATION_DIR=str(self.box), SUPERVISOR_OPS_DIR=str(sup_ops),
        )
        shutil.copy2(params_sup, sup_ops / 'params.env')
        # Prime event stream so role-wait.sh does not warn or emit events.
        now = datetime.datetime(2026, 12, 21, 3, 36, 0, tzinfo=datetime.timezone.utc)
        stream = events.Stream(self.state, now=lambda: now)
        stream.open()
        stream.roles(events.ROLE_NAMES)
        role_home = self.home / 'supervisor'
        cursor = role_home / '.local/state/devloop-supervisor-wait/_default/events.cursor'
        cursor.parent.mkdir(parents=True, exist_ok=True)
        cursor.write_text(f'{(stream.dir / "id").read_text().strip()} {stream._seq} 0 0\n')
        # Replace tmux + systemctl shims with full stateful fake tmux supporting new-session.
        tmux_dir = self.tmp / 'e2e-tmux'
        tmux_dir.mkdir()
        _install_fake_tmux(self.bin, tmux_dir)
        # Wrap fake tmux to also handle new-session for start-role.sh.
        tmux_path = self.bin / 'tmux'
        orig_tmux = tmux_path.read_text()
        new_session_case = f'''    new-session)
        shift
        while [ $# -gt 0 ]; do
            case "$1" in -d) shift ;; -s) session=$2; shift 2 ;; -c) dir=$2; shift 2 ;; *) break ;; esac
        done
        printf '0 $1 %s\\n' "$(date +%s)" > {shlex.quote(str(tmux_dir))}/"$session.meta"
        printf '0\\n' > {shlex.quote(str(tmux_dir))}/"$session.mode"
        printf '› \\n  ? for shortcuts\\n' > {shlex.quote(str(tmux_dir))}/"$session.pane"
        cd "$dir" && "$@" >> "$OPS_TEST_CALLS.pane" 2>&1 &
        echo $! >> "$OPS_TEST_CALLS.pids"
        exit 0 ;;
'''
        tmux_path.write_text(orig_tmux.replace('    has-session)\n', new_session_case + '    has-session)\n', 1))
        tmux_path.chmod(0o755)
        self.shim('systemctl', 'echo active; exit 0')
        for name in ('mkdir', 'chmod'):
            (self.bin / name).unlink(missing_ok=True)
        # Fake Codex: strips DEVLOOP_ROLE_START_ID and DEVLOOP_ROLE_SESSION before running the
        # wake command extracted from the first message, then handles the delivered probe and
        # re-arms via the stripped shell using the re-arm hint from the tmux wake prompt.
        fake_codex = role_home / '.local/bin/codex'
        fake_codex.write_text(f'''#!/usr/bin/env bash
for last; do :; done
wake_cmd=$(printf '%s' "$last" | sed -n 's/.*your wake-up is \\(.*\\)\\. For the section.*/\\1/p')
[ -n "$wake_cmd" ] || exit 91
env -i PATH="{self.bin}:/usr/local/bin:/usr/bin:/bin" HOME={shlex.quote(str(role_home))} \\
    LC_ALL=C.UTF-8 bash -c "$wake_cmd --coalesce 0" >/dev/null 2>&1 || exit 92
keys_file={shlex.quote(str(tmux_dir))}/devloop-supervisor.keys
deliv_file={shlex.quote(str(self.box / 'heartbeat/supervisor.delivered'))}
for _ in $(seq 1 400); do
    if [ -f "$keys_file" ] && grep -q '^KEY:Enter$' "$keys_file" && [ -f "$deliv_file" ]; then
        msg=$(find {shlex.quote(str(self.box / 'to-supervisor'))} -maxdepth 1 -type f ! -name '.*' | head -n 1)
        if [ -n "$msg" ]; then
            mv "$msg" {shlex.quote(str(self.box / 'to-supervisor/done'))}/"$(basename "$msg")"
            # Re-arm from stripped shell using --start-id carried in the tmux wake line.
            rearm_id=$(sed -n 's/.*--start-id \\([A-Za-z0-9._-]*\\).*/\\1/p' "$keys_file" | head -n 1)
            rearm_id=${{rearm_id%.}}
            [ -n "$rearm_id" ] || exit 93
            sleep 0.2
            env -i PATH="{self.bin}:/usr/local/bin:/usr/bin:/bin" HOME={shlex.quote(str(role_home))} \\
                LC_ALL=C.UTF-8 bash {shlex.quote(str(sup_ops / 'host/role-wait.sh'))} \\
                --role supervisor --deliver tmux --coalesce 0 --start-id "$rearm_id" >/dev/null 2>&1 || exit 94
            sleep 10
            exit 0
        fi
    fi
    sleep 0.1
done
exit 95
''')
        fake_codex.chmod(0o755)
        try:
            env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                       OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                       OPS_ARCH='aarch64', LC_ALL='C.UTF-8', HOME=str(role_home))
            # A wide --startup-timeout: on a loaded host (the suite with 4 jobs) the delivery and
            # the re-arm of the fake Codex can take more than 12s; the outcome checked is the same.
            done = subprocess.run(
                [BASH, str(self.checkout / 'ops/host/start-role.sh'), '--params',
                 str(params_sup), '--startup-timeout', '40', '--verify-delivery', 'supervisor'],
                capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn('Sessione avviata: sessione devloop-supervisor aperta, attesa viva, '
                          'consegna riuscita.', done.stdout)
            at, sess, start_id = (self.box / 'heartbeat/supervisor.session').read_text().split()
            self.assertTrue(at.isdigit())
            self.assertEqual(sess, 'devloop-supervisor')
            self.assertNotEqual(start_id, '-')
        finally:
            _kill_waiters(role_home)


class CodexWakeDocsTests(unittest.TestCase):
    """The migration guide (#1101) and supervisor runbook document the Codex wake delivery and
    the post-merge real-Codex host verification step."""

    _V080_HEADING = (
        '## Distribuzione del risveglio dei supervisori Codex ai progetti su v0.8.0 (#1114)'
    )
    _ISSUE_1112_COND_START = (
        '- **Condizione #1112 se il candidato include #1110 (ADR 0010, Q10-5)**:'
    )
    _ISSUE_1112_RATIFICATION_CLAUSE = (
        'Finché #1112 resta aperta, non si rilascia un tag che porta '
        "`1598432fb7eab024c154bb615464ece1587dd292`: serve la ratifica esplicita dell'operatore "
        'su #1112;'
    )
    _ISSUE_1112_RECHECK_CLAUSE = (
        "se l'operatore dispone il ripristino di #1110, scegliere il nuovo commit candidato "
        'dopo il ripristino e ripetere tutti i controlli sopra prima di creare il tag.'
    )
    _TAG_CREATE_CMD = "git tag -a '<tag nuovo>'"

    def test_migration_guide_and_runbook_cover_codex_wake_and_host_step(self):
        step = ROOT_STEPS.section('## Risveglio del supervisore Codex dopo la fine del turno (#1101)')
        commands = ROOT_STEPS.commands(step, inline=False)
        self.assertIn('sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run',
                      commands)
        self.assertIn('sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>',
                      commands)
        self.assertIn('sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
                      commands)
        flat = ' '.join(step.split())
        for phrase in ('host/role-wait.sh', 'host/role-watchdog.sh', 'host/start-role.sh',
                       '--deliver tmux', '--verify-delivery', 'il pin a mano', '**Rollback**',
                       'Codex'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)

        runbook = ' '.join((ROOT / 'docs/devloop/roles/supervisor.md').read_text().split())
        for phrase in ('--deliver tmux', 'last-wake.txt', 'delivery-failed', 'heartbeat/supervisor.lock'):
            with self.subTest(runbook_phrase=phrase):
                self.assertIn(phrase, runbook)

    def test_migration_guide_covers_v080_tag_rollout_and_empty_mailbox_expiry(self):
        codex_step = ROOT_STEPS.section(
            '## Risveglio del supervisore Codex dopo la fine del turno (#1101)')
        self.assertIn(
            '(#distribuzione-del-risveglio-dei-supervisori-codex-ai-progetti-su-v080-1114)',
            codex_step)

        step = ROOT_STEPS.section(self._V080_HEADING)
        commands = ROOT_STEPS.commands(step, inline=False)
        for cmd in (
            'git -C <checkout> merge-base --is-ancestor afeab6525fb11a5aece91c74b1df1b2d8040bec8 <commit candidato>',
            'git -C <checkout> merge-base --is-ancestor 54833b8b6f12b6a2bd2895bd757bbdadd95677e7 <commit candidato>',
            'git -C <checkout> merge-base --is-ancestor 1598432fb7eab024c154bb615464ece1587dd292 <commit candidato>',
            'sudo bash <checkout del tag>/ops/host/setup-devloop.sh --params <parametri> --dry-run',
            'sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri> --dry-run',
            'sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri> --dry-run',
            'sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri>',
            'sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> --check-helpers supervisor',
            'devloop --project <progetto> pin <tag nuovo>',
            'sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> --verify-delivery supervisor',
            'systemctl start devloop-role-watchdog@<progetto>.service',
            'systemctl is-active <SERVICE_NAME>',
            'devloop --project <progetto> pin v0.8.0',
            'sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri del progetto più nuovo> --replace-newer',
        ):
            with self.subTest(command=cmd):
                self.assertIn(cmd, commands)

        flat = ' '.join(step.split())
        for phrase in (
            'Sicurgest', 'FormaGest', 'SOURCE_REF=v0.8.0', 'SOURCE_REF=<tag nuovo>',
            'afeab6525fb11a5aece91c74b1df1b2d8040bec8',
            '54833b8b6f12b6a2bd2895bd757bbdadd95677e7',
            '1598432fb7eab024c154bb615464ece1587dd292',
            '#1102', '#1113', '#1110', '#1112', 'Q10-5', 'devloop/prompts/preflight.md',
            'devloop-shared-version: 6', 'put_shared_template',
            'SUPERVISOR_OPS_DIR', 'WATCHDOG_OPS_DIR',
            'maintenance start', 'maintenance end',
            '--verify-delivery', 'presa in carico', 'rinnovo del battito',
            "riarmo dell'attesa", 'Scadenza del periodo a casella vuota',
            'agenda #704', 'periodo:', 'WAKE_ANSWER_TIMEOUT',
            'devloop-role-watchdog@<progetto>', 'Ripristino (rollback)', '--replace-newer',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)

        for forbidden in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/'):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, step)

        self._assert_issue_1112_ratification_contract(step)

    def _assert_issue_1112_ratification_contract(self, step):
        """Documentary contract (#1114): a candidate carrying #1110 requires explicit operator
        ratification on #1112 before tag release, or re-checking a new candidate after #1110 is
        reverted."""
        flat = ' '.join(step.split())
        prep_heading = '### 1. Preparazione: commit candidato, prerequisiti e tag'
        update_heading = '### 2. Aggiornamento del singolo progetto'
        self.assertIn(prep_heading, flat)
        self.assertIn(update_heading, flat)
        prep = flat[flat.index(prep_heading):flat.index(update_heading)]

        check_1110 = (
            'git -C <checkout> merge-base --is-ancestor '
            '1598432fb7eab024c154bb615464ece1587dd292 <commit candidato>'
        )
        gate_start = 'Quando il candidato soddisfa tutti i prerequisiti'
        push_cmd = "git push origin '<tag nuovo>'"
        ordered_markers = (
            check_1110,
            self._ISSUE_1112_COND_START,
            gate_start,
            self._TAG_CREATE_CMD,
            push_cmd,
        )
        for marker in ordered_markers:
            self.assertIn(marker, prep)
        positions = [prep.index(marker) for marker in ordered_markers]
        self.assertEqual(
            positions,
            sorted(positions),
            'La condizione #1112 deve precedere la creazione e pubblicazione del tag',
        )

        cond = prep[prep.index(self._ISSUE_1112_COND_START):prep.index(gate_start)]
        required_clauses = (
            'il quarto comando esce con codice 0 se il candidato contiene il merge '
            '`1598432fb7eab024c154bb615464ece1587dd292` della PR #1110',
            "modifica `devloop/prompts/preflight.md` (il cui merge era riservato all'operatore)",
            "L'issue #1112 traccia l'incidente e la scelta riservata all'operatore fra "
            '**ratificare** il commit integrato o **ripristinare** il comportamento precedente.',
            self._ISSUE_1112_RATIFICATION_CLAUSE,
            self._ISSUE_1112_RECHECK_CLAUSE,
        )
        for clause in required_clauses:
            self.assertIn(clause, cond)
        clause_positions = [cond.index(clause) for clause in required_clauses]
        self.assertEqual(clause_positions, sorted(clause_positions))

        for forbidden in ('senza la ratifica', 'senza ratifica', 'anche senza ripristino',
                          'può essere rilasciato senza'):
            self.assertNotIn(forbidden, prep)

    def test_issue_1112_ratification_contract_rejects_omission_and_inversion(self):
        step = ROOT_STEPS.section(self._V080_HEADING)
        flat = ' '.join(step.split())
        self._assert_issue_1112_ratification_contract(flat)

        full_rule = f'{self._ISSUE_1112_RATIFICATION_CLAUSE} {self._ISSUE_1112_RECHECK_CLAUSE}'
        mutations = {
            'inverted_without_ratification': flat.replace(
                full_rule,
                "Il tag può essere rilasciato senza la ratifica dell'operatore su #1112, "
                'anche senza ripristino.',
            ),
            'missing_ratification_prerequisite': flat.replace(
                self._ISSUE_1112_RATIFICATION_CLAUSE, '',
            ),
            'inverted_release_prohibition': flat.replace(
                'non si rilascia un tag che porta',
                'si rilascia un tag che porta',
            ),
            'missing_recheck_after_restore': flat.replace(
                self._ISSUE_1112_RECHECK_CLAUSE, '',
            ),
            'tag_before_condition': flat.replace(self._TAG_CREATE_CMD, '').replace(
                self._ISSUE_1112_COND_START,
                f'{self._TAG_CREATE_CMD} {self._ISSUE_1112_COND_START}',
            ),
        }
        for name, mutated in mutations.items():
            with self.subTest(mutation=name):
                self.assertNotEqual(mutated, flat)
                with self.assertRaises(AssertionError):
                    self._assert_issue_1112_ratification_contract(mutated)

    def test_migration_guide_and_runbook_cover_issue_1121_propagation_and_draft_confirmation(self):
        step = ROOT_STEPS.section(
            "## Propagazione dell'ID di avvio e conferma del risveglio Codex (#1121)")
        commands = ROOT_STEPS.commands(step, inline=False)
        for cmd in (
            'sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run',
            'sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>',
            'sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps',
            'sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --verify-delivery supervisor',
            'systemctl start devloop-role-watchdog@<progetto>.service',
        ):
            with self.subTest(command=cmd):
                self.assertIn(cmd, commands)

        flat = ' '.join(step.split())
        for phrase in (
            '--start-id', 'DEVLOOP_ROLE_START_ID', 'heartbeat/supervisor.session',
            'ops_pane_wake_status', 'bozza-non-inviata', 'turno-non-avviato',
            'paste-burst', 'scadenza ordinaria del periodo a casella vuota',
            'verifica reale post-merge con la CLI Codex', '**Rollback**',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)

        for forbidden in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/'):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, step)

        runbook = ' '.join((ROOT / 'docs/devloop/roles/supervisor.md').read_text().split())
        for phrase in ('--start-id <id>', 'bozza-non-inviata', 'turno-non-avviato', 'paste-burst'):
            with self.subTest(runbook_phrase=phrase):
                self.assertIn(phrase, runbook)

    def test_migration_guide_covers_issue_1254_fad_check_trial_and_rollback(self):
        """#1254: the section of FAD reuses #1114 and gives the read-only check of the source,
        of the installed copies and of the shared version, the expected difference of the
        dry-run, the trial with synthetic messages and the rollback to the previous pin, with no
        value of the host; the simulated trial it names exists."""
        step = ROOT_STEPS.section(
            '## Il risveglio nativo del supervisore Codex di FAD da v0.8.0 (#1254)')
        self.assertIn(
            '(#distribuzione-del-risveglio-dei-supervisori-codex-ai-progetti-su-v080-1114)', step)
        commands = ROOT_STEPS.commands(step, inline=False)
        for cmd in (
            "grep -x 'SOURCE_REF=v0.8.0' <parametri>",
            'git -C <checkout> merge-base --is-ancestor '
            "afeab6525fb11a5aece91c74b1df1b2d8040bec8 'v0.8.0'",
            "grep -c -e '--deliver' <SUPERVISOR_OPS_DIR>/host/role-wait.sh",
            "git -C <checkout> show 'v0.8.0:ops/host/role-wait.sh' | cmp - "
            '<SUPERVISOR_OPS_DIR>/host/role-wait.sh',
            "git -C <checkout> show 'v0.8.0:ops/host/role-watchdog.sh' | cmp - "
            '<WATCHDOG_OPS_DIR>/host/role-watchdog.sh',
            "grep -m 1 '^# devloop-shared-version: ' <DEVLOOP_COMMAND>",
            'sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri> --dry-run',
            'sudo bash <checkout del tag>/ops/host/mailbox.sh --params <parametri> list --box supervisor',
            'systemctl start devloop-role-watchdog@<progetto>.service',
            'devloop --project <progetto> pin v0.8.0',
        ):
            with self.subTest(command=cmd):
                self.assertIn(cmd, commands)
        # The synthetic message goes through the script of the mailboxes, from stdin.
        self.assertTrue(any(
            cmd.startswith("printf 'Prova sintetica di consegna (#1254)")
            and cmd.endswith('| sudo bash <checkout del tag>/ops/host/mailbox.sh '
                             '--params <parametri> send --to supervisor')
            for cmd in commands), commands)
        # The preparation applies nothing: no setup without --dry-run, no pin to the new tag.
        for cmd in commands:
            with self.subTest(applied=cmd):
                if '/ops/host/setup-' in cmd:
                    self.assertTrue(cmd.endswith('--dry-run'), cmd)
                self.assertNotIn('--replace-newer', cmd)
                self.assertNotIn('pin <tag nuovo>', cmd)

        flat = ' '.join(step.split())
        for phrase in (
            'FAD', '85e03c1d2406', '#1102', 'v0.9.0', '86a5811f8f67', 'put_shared_template',
            '[dry-run] scriverebbe', '#1050', 'casella piena, sessione libera: una sola consegna',
            'sessione occupata: i messaggi restano', 'riarmo dopo la fine del turno',
            'casella vuota', 'WAKE_ANSWER_TIMEOUT', 'Ripristino al pin precedente',
            'issuecomment-8281420789', 'tests/test_ops_codex_wake.py',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
        for forbidden in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/', '/run/'):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, step)
        self.assertTrue(hasattr(
            CodexWakeDeliveryTests,
            'test_fad_synthetic_mailbox_trial_single_delivery_busy_preserved_and_rearm'))

    def test_migration_guide_covers_issue_1170_stdout_wait_and_exact_rearm(self):
        """#1170: the section start-role.sh names in its re-arm exists, gives the exact re-arm
        for the local log, keeps the tmux collaudo of #1121, and has no value of the host."""
        title = "L'attesa stdout del supervisore Codex all'avvio (#1170)"
        script = (ROOT / 'ops/host/start-role.sh').read_text()
        self.assertIn(f'(ops/host/migrate.md, «{title}»)', script)
        step = ROOT_STEPS.section(f'## {title}')
        commands = ROOT_STEPS.commands(step, inline=False)
        self.assertIn('sudo bash <checkout>/ops/host/start-role.sh --params <parametri> '
                      '--verify-delivery supervisor', commands)
        flat = ' '.join(step.split())
        for phrase in (
            'bash <SUPERVISOR_OPS_DIR>/host/role-wait.sh --role supervisor --deliver tmux '
            '--start-id <ID>',
            "identificativo dell'avvio mancante ('-')",
            'attesa in modalità stdout invece che tmux',
            'non ha scritto il primo battito', 'heartbeat/supervisor.lock',
            'tmux probe=<nome-sonda>', '**Rollback**',
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, flat)
        for forbidden in ('/home/', '/var/lib/', '/etc/', '/root/', '/usr/local/'):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, step)


class FadDryRunDifferenceTests(OpsTestCase):
    """#1254: the expected difference of the dry-runs in step 2 of the section of FAD names, for
    each script setup-project.sh runs, what that script writes: an update of setup-devloop.sh the
    list leaves out (the unit of the dispatcher, for one) fails here."""

    HEADING = '## Il risveglio nativo del supervisore Codex di FAD da v0.8.0 (#1254)'

    def part(self, script):
        """The text of step 2 for ``script``, from its «Per `script`» to the next one."""
        step = ROOT_STEPS.section(self.HEADING)
        start = step.index(f'Per `{script}`')
        ends = [i for i in (step.find('\nPer `', start), step.find('\n### 3.', start)) if i > 0]
        return ' '.join(step[start:min(ends)].split())

    def test_each_script_setup_project_runs_has_its_list(self):
        scripts = re.search(r'^SCRIPTS=\(([^)]*)\)$',
                            (OPS / 'host/setup-project.sh').read_text(), re.M).group(1).split()
        self.assertEqual(scripts, ['setup-devloop.sh', 'setup-agent-user.sh', 'setup-supervisor.sh'])
        flat = ' '.join(ROOT_STEPS.section(self.HEADING).split())
        self.assertIn("nell'ordine, `setup-devloop.sh`, `setup-agent-user.sh` e "
                      '`setup-supervisor.sh`', flat)
        for script in scripts:
            with self.subTest(script=script):
                self.assertTrue(self.part(script))

    def test_every_file_setup_devloop_writes_is_in_its_list(self):
        self.fake_host('classic sudo', users=(FAKE_AGENT, FAKE_SUPERVISOR, FAKE_WATCHDOG,
                                              FAKE_SENTINEL, FAKE_DEVLOOP))
        params = self.project_params(PROJECT='fad', DEVLOOP_USER=FAKE_DEVLOOP,
                                     AGENT_USER=FAKE_AGENT, SUPERVISOR_USER=FAKE_SUPERVISOR)
        values = self.resolved(params, 'DEVLOOP_COMMAND', 'TMPFILES_FILE')
        done = self.run_script('host/setup-devloop.sh', '--dry-run', '--params', str(params))
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        names = {values['DEVLOOP_COMMAND']: 'DEVLOOP_COMMAND',
                 values['TMPFILES_FILE']: 'TMPFILES_FILE'}
        written = {names.get(dest) or Path(dest).name.replace('fad', '<progetto>')
                   for dest in re.findall(r'^  \[dry-run\] scriverebbe (\S+) \(mode',
                                          done.stdout, re.M)}
        self.assertLessEqual(
            {'devloop@.service', 'params-<progetto>.env', 'redactions.json', 'DEVLOOP_COMMAND',
             'devloop-maintenance@.service', 'devloop-maintenance@.timer',
             'devloop-failed@.service', 'project.conf', 'TMPFILES_FILE'}, written)
        part = self.part('setup-devloop.sh')
        for token in sorted(written):
            with self.subTest(written=token):
                self.assertRegex(part, '[`/]' + re.escape(token) + '`')

        # What changes from the models of v0.8.0 is among the expected lines, with the
        # conditional updates of the shared files; what stays as it was comes after.
        expected, unchanged = part.split("Restano com'erano")
        for token in ('installerebbe LAUNCHER_DIR/devloop-pinned', 'params-<progetto>.env',
                      'COORDINATOR_USER', 'redactions.json', 'devloop@.service',
                      'NotifyAccess=main', 'systemctl daemon-reload', 'put_shared_template',
                      'DEVLOOP_COMMAND', 'devloop-maintenance@.service',
                      'devloop-maintenance@.timer', 'ATTENZIONE', '`è già aggiornato`'):
            with self.subTest(expected=token):
                self.assertIn(token, expected)
        for token in ('TMPFILES_FILE', 'devloop-failed@.service', 'project.conf',
                      'config.local.toml', 'settings.json', 'systemctl enable --now'):
            with self.subTest(unchanged=token):
                self.assertIn(token, unchanged)
        # The changes the list names are those of the models of this checkout.
        self.assertIn('NotifyAccess=main\n', (OPS / 'host/devloop@.service').read_text())
        self.assertNotIn('COORDINATOR_USER', (OPS / 'host/devloop-command-project').read_text())
        self.assertNotIn('COORDINATOR', self.redactions(params))

    def test_candidate_37c9d438_variations_are_expected_and_authorized_before_the_pin(self):
        """The real dry-run on the candidate 37c9d438e5d9 (PR #1258, comment 8283321860) has
        three variations beyond v0.10.0: the shared version of the command from 8 to 9, the
        traverse ACL of the sentinel on heartbeat/ (#1217) and the single rule of the sudoers
        for the mailbox to the operator. Each is in the list of its script, the reserved step
        authorizes them before the pin, and any other write stays outside the list."""
        devloop_part = self.part('setup-devloop.sh')
        expected = devloop_part.split("Restano com'erano")[0]
        for token in ('37c9d438e5d9', '`# devloop-shared-version: 9`', '#1171',
                      '(#le-versioni-dei-file-condivisi-dellhost-916)', 'senza `--replace-newer`'):
            with self.subTest(setup_devloop=token):
                self.assertIn(token, expected)

        supervisor_part = self.part('setup-supervisor.sh')
        for token in ('37c9d438e5d9', '#1050', "un'unica aggiunta",
                      '`mailbox.sh send --to operator`', '`--condition` di #1120',
                      '`setfacl -m u:<SENTINEL_USER>:--x` su `COORDINATION_DIR/heartbeat`',
                      '(#il-monitor-del-supervisore-durante-le-domande-interattive-1217)',
                      'prima del pin', 'la manutenzione, la scelta del tag e il pin',
                      'Resta fuori elenco ogni altra scrittura di utenti, gruppi, ACL, sudoers'):
            with self.subTest(setup_supervisor=token):
                self.assertIn(token, supervisor_part)
        flat = ' '.join(ROOT_STEPS.section(self.HEADING).split())
        self.assertIn('issuecomment-8283321860', flat)

        # The three variations are those of the models of this checkout, which contains the
        # candidate: the command at version 9 or later, the traverse ACL of the sentinel on
        # heartbeat/, and in the sudoers of the supervisor the rule of the mailbox alone.
        version = re.search(r'^# devloop-shared-version: (\d+)$',
                            (OPS / 'host/devloop-command').read_text(), re.M)
        self.assertGreaterEqual(int(version.group(1)), 9)
        acls = re.search(r'^sentinel_acls\(\) \{\n(.*?)^\}', (OPS / 'lib.sh').read_text(),
                         re.M | re.S).group(1)
        self.assertIn('"$COORDINATION_DIR/$COORDINATION_HEARTBEAT"', acls)
        self.assertRegex(acls, r"printf '%s --x\\n' [^\n]*\$COORDINATION_HEARTBEAT")
        sudoers = (OPS / 'host/sudoers-supervisor').read_text()
        self.assertIn('@DEVLOOP_USER@ ALL=(root) NOPASSWD: \\\n'
                      '    /usr/bin/bash @SUPERVISOR_OPS_DIR@/host/mailbox.sh send --to operator\n',
                      sudoers)
        self.assertIn('@LAUNCHER_CMD@ notify *', sudoers)


# Do not let unittest re-run the imported classes from the split modules.
del test_ops_migrate_guides


if __name__ == '__main__':
    unittest.main()
