"""Per-project explicit supervisor effort in ``devloop role`` and ``start-role.sh`` (#1117).

Covers:
- model-only and effort-only switches on the same CLI/provider, plus full CLI+model+effort
  switches and clearing incompatible effort when switching CLI without ``--effort``;
- pre-mutation profile compatibility checks (unsupported effort per CLI, CLI/model/provider
  mismatch, ``agy`` refused for supervisor);
- requested profile, effective profile and configuration origin in ``role status``,
  ``role switch --dry-run`` and ``start-role.sh --check``, including ``effort sconosciuto`` when
  the CLI does not attest effective effort (and runtime attestation from CLI transcripts/argv
  vs layered CLI config);
- two projects sharing the same ``SUPERVISOR_USER`` with distinct efforts, without mutating
  shared CLI config files, and isolated ``role switch`` / ``role retry`` / ``role rollback`` on
  the selected project alone;
- durable switch state, bounded single retry, verified rollback restoring previous effort, and
  respect for in-progress actions and pause (#1098);
- real ``ops/host/start-role.sh`` command construction (``--effort`` for Claude,
  ``-c model_reasoning_effort=...`` for Codex) and ``--check`` profile/readiness checks;
- documentation and migration guide contracts (``ops/README.md``, ``ops/host/migrate.md``,
  ``docs/devloop/reference.md``, ``docs/devloop/guide.md``).

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
``tests/test_ops_inventory.py``): its tests are new.
"""
import json
import os
import shlex
import shutil
import stat
import subprocess
import textwrap
import threading
import time
import tomllib
import unittest
from datetime import datetime, timezone
from pathlib import Path

import doc_contracts as docs
from helpers.ops import (BASH, FAKE_SUPERVISOR, GROUP, ME, OPS, ROLE_RUNBOOKS, ROOT, STAT,
                         DevloopCommandCase, OpsTestCase)


class SupervisorProjectCase(DevloopCommandCase):
    """Shared simulated multi-project supervisor fixture for ``devloop role`` tests (#1117,
    #1118)."""

    def setup_project(self, name='widget', *, overlay_text=None, sup_home=None, sup_clone=None):
        """Set up a simulated project under ``self.projects`` (supporting multiple projects on
        the same ``SUPERVISOR_USER``)."""
        box = self.tmp / f'coordination-{name}'
        rest = box / 'rest'
        rest.mkdir(parents=True, exist_ok=True)
        for sub in ('heartbeat', 'to-supervisor/done', 'to-operator/done'):
            (box / sub).mkdir(parents=True, exist_ok=True)
        box.chmod(0o3770)
        rest.chmod(0o3770)

        copy = self.tmp / f'watchdog-copy-{name}'
        copy.mkdir(parents=True, exist_ok=True)
        copy.chmod(0o755)

        if sup_home is None:
            sup_home = self.tmp / 'home-supervisor-set'
        sup_home.mkdir(parents=True, exist_ok=True)
        if sup_clone is None:
            sup_clone = sup_home / name
        (sup_clone / '.git').mkdir(parents=True, exist_ok=True)

        (copy / 'params.env').write_text(
            f'PROJECT={name}\n'
            f'REPO=brushtyler/{name}\n'
            f'SUPERVISOR_USER=supervisor-set\n'
            f'SUPERVISOR_HOME={sup_home}\n'
            f'SUPERVISOR_CLONE={sup_clone}\n'
        )
        (copy / 'params.env').chmod(0o644)

        checkout = self.tmp / 'checkout'
        host = checkout / 'ops/host'
        host.mkdir(parents=True, exist_ok=True)
        for path in (checkout, checkout / 'ops', host):
            path.chmod(0o755)
        (checkout / 'ops/lib.sh').write_text('# lib.sh\n')
        (checkout / 'ops/lib.sh').chmod(0o644)

        self.project(name, service=f'devloop@{name}', box=box, roles={
            'SUPERVISOR_USER': 'supervisor-set',
            'WATCHDOG_OPS_DIR': str(copy),
            'ROLES_CHECKOUT': str(checkout),
        })

        state_dir = self.tmp / 'clones' / name / '.devloop'
        state_dir.mkdir(parents=True, exist_ok=True)
        overlay = state_dir / 'config.local.toml'
        if overlay_text is None:
            overlay_text = textwrap.dedent('''\
                # Overlay of project.
                [run]
                rest_dir = "/coordination/rest"

                [roles.supervisor]
                name = "claude-supervisor"
                kind = "claude"
                provider = "anthropic"
                model = "claude-opus-5-5"
                effort = "high"
                ''')
        overlay.write_text(overlay_text)
        overlay.chmod(0o600)

        return {
            'name': name, 'box': box, 'rest': rest, 'copy': copy, 'checkout': checkout,
            'state_dir': state_dir, 'overlay': overlay, 'sup_home': sup_home,
            'sup_clone': sup_clone, 'switch_file': rest / 'supervisor.switch',
            'session_name': f'devloop-supervisor-{name}',
        }

    def install_host_shims(self, projects):
        """Install shims shared across all configured projects."""
        for real in ('chown', 'setfacl', 'mkdir'):
            p = self.bin / real
            if p.exists():
                p.unlink()
        self.sessions = self.tmp / 'sessions'
        self.sessions.mkdir(exist_ok=True)
        self.procs = self.tmp / 'procs'
        self.procs.mkdir(exist_ok=True)
        self.proc = self.tmp / 'proc'
        self.proc.mkdir(exist_ok=True)
        self.journal = self.tmp / 'journal'
        self.action = self.tmp / 'action'
        self.failing = self.tmp / 'failing'
        self.failing.mkdir(exist_ok=True)
        self.root_rest_files = {p['switch_file'] for p in projects.values()} | {
            p['rest'] / 'maintenance' for p in projects.values()
        }
        self.install_stat_shim()

        q = shlex.quote
        # Fake start-role.sh that reads PROJECT from --params and handles --check, --cli,
        # --model, --effort, --provider, plus project-scoped start failures.
        proj_map = '\n'.join(
            f'    {name}) overlay={q(str(p["overlay"]))}; box={q(str(p["box"]))}; suffix=-{name} ;;'
            for name, p in projects.items()
        )
        start_role = self.tmp / 'checkout/ops/host/start-role.sh'
        start_role.write_text(f'''#!/bin/bash
echo "start-role $*" >> "$OPS_TEST_CALLS"
role=${{@: -1}} check=0 cli='' model='' effort='' provider='' pfile=''
while [ $# -gt 0 ]; do
    case $1 in
        --check) check=1 ;;
        --cli) cli=$2; shift ;;
        --model) model=$2; shift ;;
        --effort) effort=$2; shift ;;
        --provider) provider=$2; shift ;;
        --params) pfile=$2; shift ;;
    esac
    shift
done
proj=$(awk -F= '$1=="PROJECT" {{print $2}}' "$pfile")
case "$proj" in
{proj_map}
esac
cur_cli=$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["roles"][sys.argv[2]]["kind"])' "$overlay" "$role" 2>/dev/null || true)
if [ "$check" = 1 ]; then
    [ -n "$cli" ] || cli=$cur_cli
    if [ -e {q(str(self.failing))}/check-$cli ] || [ -e {q(str(self.failing))}/check-$proj-$cli ]; then
        echo "  da fare: prerequisiti mancanti per $cli"; exit 1
    fi
    echo "  ok: $cli pronta (effort=${{effort:-none}})"; exit 0
fi
if [ -e {q(str(self.failing))}/start-$proj ] || [ -e {q(str(self.failing))}/start-$cur_cli ]; then
    mkdir -p {q(str(self.sessions))}/supervisor-set
    : > {q(str(self.sessions))}/supervisor-set/devloop-$role$suffix
    echo "start-role.sh: il $role non ha scritto il primo battito entro 300s" >&2
    exit 1
fi
mkdir -p {q(str(self.sessions))}/supervisor-set
: > {q(str(self.sessions))}/supervisor-set/devloop-$role$suffix
echo "$(date +%s) 300" > "$box/heartbeat/$role"
echo "Sessione avviata"
''')
        start_role.chmod(0o755)

        self.shim('sudo', f'''if [ "$1" = -u ] && [ "$3" = -H ] && [ "$4" = -- ] && [ "$5" = tmux ]; then
    d={q(str(self.sessions))}/"$2"
    case "$6" in
        has-session) [ -e "$d/${{8#=}}" ]; exit ;;
        kill-session) echo "kill-session $2 $8" >> "$OPS_TEST_CALLS"; [ -e "$d/${{8#=}}.stuck" ] || rm -f "$d/${{8#=}}" "$d/${{8#=}}.created"; exit 0 ;;
        list-sessions) ls "$d" 2>/dev/null | grep -Ev '\\.(stuck|created)$'; exit 0 ;;
        list-panes) cat "$d/${{9#=}}" 2>/dev/null ;;
        display-message)
            if [ "$7" = -p ] && [ "$8" = -t ] && [ "${{10}}" = '#{{session_created}}' ]; then
                cat "$d/${{9#=}}.created" 2>/dev/null || true
                exit 0
            fi ;;
    esac
    exit
fi
{self.launcher_shim()}''')
        self.shim('ps', f'''[ "$1" = -u ] && [ "$3" = -o ] || exit 2
f={q(str(self.procs))}/"$2"
[ -s "$f" ] || exit 1
case "$4" in
    pid=,args=) awk '{{ out = $1; for (i = 3; i <= NF; i++) out = out " " $i; print out }}' "$f" ;;
    pid=,ppid=) awk '{{ print $1, $2 }}' "$f" ;;
    pid=) awk '{{ print $1 }}' "$f" ;;
esac''')
        self.shim('kill', f'''sig=$1; shift
echo "kill $sig $*" >> "$OPS_TEST_CALLS"
case $sig in -STOP | -CONT) exit 0 ;; esac
for pid; do
    for f in {q(str(self.procs))}/*; do
        grep -v "^$pid " "$f" > "$f.new"; mv "$f.new" "$f"
    done
done''')
        self.shim('logger', f'echo "$*" >> {q(str(self.journal))}')
        self.shim('systemctl', f'''case $1 in
    stop)
        while [ "$(cat {q(str(self.action))} 2>/dev/null)" = running ]; do sleep 0.1; done
        echo "systemctl stop $2 (azione: $(cat {q(str(self.action))} 2>/dev/null || echo nessuna))" >> "$OPS_TEST_CALLS" ;;
    is-active) [ ! -e {q(str(self.tmp / 'inactive'))} ] ;;
    is-enabled) [ ! -e {q(str(self.tmp / 'disabled'))} ] ;;
    *) echo "systemctl $*" >> "$OPS_TEST_CALLS" ;;
esac''')
        text = self.command.read_text()
        self.lock = self.tmp / 'role-boot.lock'
        for old, new in (('\nSTART_CHECK=5\n', '\nSTART_CHECK=0\n'),
                         ('\nROLE_KILL_WAIT=10\n', '\nROLE_KILL_WAIT=1\n'),
                         ('\nROLE_BOOT_LOCK=/run/devloop-role-boot.lock\n',
                          f'\nROLE_BOOT_LOCK={q(str(self.lock))}\n'),
                         ('\nROLE_PROC=/proc\n', f'\nROLE_PROC={q(str(self.proc))}\n')):
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.command.write_text(text)

    def install_stat_shim(self):
        q = shlex.quote
        projects = q(str(self.projects))
        extra = ' '.join(q(str(p)) for p in sorted(self.root_rest_files))
        self.shim('stat', f'''if [ "$1" = -c ] && [ "$2" = '%u %a' ] && [ $# -eq 3 ]; then
    case "$3" in {projects}|{projects}/*)
        echo "${{OPS_TEST_OWNER:-0}} $({q(STAT)} -c %a "$3")"; exit 0 ;;
    esac
fi
if [ "$1" = -c ] && [ "$2" = %u ] && [ "$3" = -- ]; then
    for p in {extra}; do
        [ "$4" = "$p" ] && {{ echo 0; exit 0; }}
    done
fi
exec {q(STAT)} "$@"''')

    def role(self, project, *args, **environ):
        environ.setdefault('SUDO_UID', str(os.getuid()))
        environ.setdefault('SUDO_USER', 'operatore')
        return self.devloop('--project', project, 'role', *args, **environ)

    def set_session(self, name, pids='', *, created=None):
        d = self.sessions / 'supervisor-set'
        d.mkdir(parents=True, exist_ok=True)
        f = d / f'devloop-supervisor-{name}'
        f.write_text(pids)
        cf = d / f'devloop-supervisor-{name}.created'
        if created is not None:
            cf.write_text(f'{int(created)}\n')
        elif cf.exists():
            cf.unlink()
        return f

    def processes(self, *lines):
        (self.procs / 'supervisor-set').write_text(''.join(f'{line}\n' for line in lines))

    def came_from(self, session, *pids):
        for pid in pids:
            (self.proc / str(pid)).mkdir(exist_ok=True)
            (self.proc / str(pid) / 'environ').write_bytes(
                b'PATH=/usr/bin:/bin\0DEVLOOP_ROLE_SESSION=' + session.encode() + b'\0HOME=/x\0')

    def table(self, proj):
        return tomllib.loads(proj['overlay'].read_text())['roles']['supervisor']


class SupervisorEffortCommandTests(SupervisorProjectCase):
    """``devloop role switch|status|retry|rollback`` with per-project effort (#1117)."""

    def test_model_only_and_effort_only_switch_same_provider(self):
        proj = self.setup_project('widget')
        self.install_host_shims({'widget': proj})
        self.set_session('widget', '101\n')
        self.processes('101 1 claude --model claude-opus-5-5 --effort high')

        # 1. Model-only switch (no --cli, no --effort): keeps CLI=claude and effort=high.
        self.action.write_text('running')
        timer = threading.Timer(0.4, self.action.write_text, ('finita',))
        timer.start()
        self.addCleanup(timer.cancel)
        done = self.role('widget', 'switch', 'supervisor', '--model', 'claude-sonnet-5-5')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table(proj), {
            'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'anthropic',
            'model': 'claude-sonnet-5-5', 'effort': 'high',
        })
        self.assertIn('systemctl stop devloop@widget (azione: finita)', self.mutating_calls())
        self.assertFalse(proj['switch_file'].exists())

        # 2. Effort-only switch (no --cli, no --model): keeps model=claude-sonnet-5-5.
        self.calls.unlink()
        done = self.role('widget', 'switch', 'supervisor', '--effort', 'medium')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table(proj), {
            'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'anthropic',
            'model': 'claude-sonnet-5-5', 'effort': 'medium',
        })
        self.assertIn('effort high -> medium', self.journal.read_text())
        self.assertIn('role switch supervisor riuscito: claude, modello claude-sonnet-5-5, '
                      'effort medium', done.stdout)
        # Check that start-role --check received --effort medium.
        self.assertTrue(any('--check' in c and '--effort medium' in c
                            for c in self.mutating_calls()), self.mutating_calls())

        # 3. Repeating the exact same effort is a no-op.
        self.calls.unlink()
        noop = self.role('widget', 'switch', 'supervisor', '--effort', 'medium')
        self.assertEqual(noop.returncode, 0, noop.stdout + noop.stderr)
        self.assertIn('niente da cambiare', noop.stdout)
        self.assertEqual(self.mutating_calls(), [])

    def test_cli_switch_with_and_without_effort(self):
        proj = self.setup_project('widget')
        self.install_host_shims({'widget': proj})
        # Move claude (effort high) -> claude (effort max), then switch to codex WITHOUT --effort:
        # incompatible Claude-only effort must be cleared rather than carried over.
        done = self.role('widget', 'switch', 'supervisor', '--effort', 'max')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table(proj)['effort'], 'max')

        done = self.role('widget', 'switch', 'supervisor', '--cli', 'codex',
                         '--model', 'gpt-6.1-sol')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table(proj), {
            'name': 'codex-supervisor', 'kind': 'codex', 'provider': 'openai',
            'model': 'gpt-6.1-sol',
        })
        self.assertNotIn('effort', self.table(proj))

        # Now set effort on codex (xhigh).
        done = self.role('widget', 'switch', 'supervisor', '--effort', 'xhigh')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.table(proj)['effort'], 'xhigh')

    def test_unsupported_profiles_are_refused_before_any_mutation(self):
        proj = self.setup_project('widget')
        self.install_host_shims({'widget': proj})
        before = proj['overlay'].read_text()
        self.set_session('widget', '101\n')

        cases = (
            (('switch', 'supervisor'), 'almeno uno fra --cli, --model, --effort e --provider'),
            (('switch', 'supervisor', '--effort', 'xhigh'),
             "effort 'xhigh' non supportato da claude"),
            (('switch', 'supervisor', '--effort', 'minimal'),
             "effort 'minimal' non supportato da claude"),
            (('switch', 'supervisor', '--cli', 'codex', '--model', 'gpt-6.1-sol',
              '--effort', 'max'),
             "effort 'max' non supportato da codex"),
            (('switch', 'supervisor', '--cli', 'codex', '--effort', 'high'),
             'role switch vuole --cli e --model'),
            (('switch', 'supervisor', '--model', 'gpt-6.1-sol'),
             "non compatibile con la CLI 'claude'"),
            (('switch', 'supervisor', '--cli', 'codex', '--model', 'claude-opus-5-5'),
             "non compatibile con la CLI 'codex'"),
            (('switch', 'supervisor', '--provider', 'openai', '--model', 'custom-m'),
             "non è compatibile con la CLI 'claude'"),
            (('switch', 'supervisor', '--cli', 'agy', '--model', 'gemini-4-neon-high'),
             'agy non è ammessa per il supervisor'),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                done = self.role('widget', *args)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn(expected, done.stderr)
        self.assertEqual(proj['overlay'].read_text(), before)
        self.assertEqual(list(proj['state_dir'].glob('*.bak')), [])
        self.assertFalse(proj['switch_file'].exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_dry_run_and_status_show_requested_effective_origin_and_unknown_effort(self):
        # Legacy overlay without effort and without CLI config -> effort sconosciuto.
        legacy = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            ''')
        proj = self.setup_project('widget', overlay_text=legacy)
        self.install_host_shims({'widget': proj})

        # 1. Closed session, no CLI config -> effort sconosciuto (non attestato dalla CLI).
        st = self.role('widget', 'status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn('profilo richiesto: CLI codex, modello gpt-6.1-sol, effort non impostato, '
                      'fornitore openai (origine: overlay [roles.supervisor])', st.stdout)
        self.assertIn('effort sconosciuto', st.stdout)
        self.assertIn('effort non attestato dalla CLI', st.stdout)

        # 2. Dry-run changing only model without effort and without CLI config -> effort sconosciuto.
        dr = self.role('widget', 'switch', 'supervisor', '--model', 'gpt-6.2-sol', '--dry-run')
        self.assertEqual(dr.returncode, 0, dr.stdout + dr.stderr)
        self.assertIn('[dry-run] profilo richiesto: CLI codex, modello gpt-6.2-sol, '
                      'effort non impostato', dr.stdout)
        self.assertIn('[dry-run] profilo effettivo previsto: CLI codex, modello gpt-6.2-sol, '
                      'effort sconosciuto', dr.stdout)
        self.assertIn('effort non attestato dalla CLI', dr.stdout)

        # 3. Layered CLI config (~/.codex/config.toml -> project .codex/config.toml -> profile).
        codex_dir = proj['sup_home'] / '.codex'
        codex_dir.mkdir(parents=True)
        (codex_dir / 'config.toml').write_text('model_reasoning_effort = "medium"\n')
        st_cfg = self.role('widget', 'status')
        self.assertEqual(st_cfg.returncode, 0, st_cfg.stdout + st_cfg.stderr)
        self.assertIn('effort medium', st_cfg.stdout)
        self.assertIn('~/.codex/config.toml (model_reasoning_effort)', st_cfg.stdout)

        # Project .codex/config.toml overrides home config.
        proj_codex = proj['sup_clone'] / '.codex'
        proj_codex.mkdir(parents=True)
        (proj_codex / 'config.toml').write_text('model_reasoning_effort = "low"\n')
        dr_override = self.role('widget', 'switch', 'supervisor', '--effort', 'high', '--dry-run')
        self.assertEqual(dr_override.returncode, 0, dr_override.stdout + dr_override.stderr)
        self.assertIn('[dry-run] profilo richiesto: CLI codex, modello gpt-6.1-sol, effort high',
                      dr_override.stdout)
        self.assertIn('[dry-run] profilo effettivo previsto: CLI codex, modello gpt-6.1-sol, '
                      'effort high', dr_override.stdout)
        self.assertIn('prevale su ~/widget/.codex/config.toml (model_reasoning_effort)',
                      dr_override.stdout)

        # 4. Open session where CLI process does NOT pass effort and CLI config has no effort,
        #    and transcript attests model WITHOUT effort -> effective effort is sconosciuto.
        (codex_dir / 'config.toml').unlink()
        (proj_codex / 'config.toml').unlink()
        now = int(time.time())
        start_ts = now - 60
        start_iso = datetime.fromtimestamp(start_ts + 1, tz=timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        self.set_session('widget', '201\n', created=start_ts)
        self.processes('201 1 codex --model gpt-6.1-sol')
        (proj['box'] / 'heartbeat/supervisor.session').write_text(
            f'{now} devloop-supervisor-widget 4242-{start_ts}-777\n')
        sess_dir = codex_dir / 'sessions/2026/12/21'
        sess_dir.mkdir(parents=True)
        rollout = sess_dir / 'rollout-1.jsonl'
        rollout.write_text(
            json.dumps({'type': 'session_meta',
                        'payload': {'cwd': str(proj['sup_clone']),
                                    'timestamp': start_iso}}) + '\n'
            + json.dumps({'type': 'turn_context',
                          'payload': {'model': 'gpt-6.1-sol'}}) + '\n'
        )
        st_unatt = self.role('widget', 'status')
        self.assertEqual(st_unatt.returncode, 0, st_unatt.stdout + st_unatt.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort sconosciuto',
                      st_unatt.stdout)
        self.assertIn('non attestato dalla CLI (sessione senza effort dichiarato)', st_unatt.stdout)

        # 5. Once Codex transcript attests effort in turn_context (with realistic session_meta
        #    timestamp), status reports attested effort.
        rollout.write_text(
            json.dumps({'type': 'session_meta',
                        'payload': {'cwd': str(proj['sup_clone']),
                                    'timestamp': start_iso}}) + '\n'
            + json.dumps({'type': 'turn_context',
                          'payload': {'model': 'gpt-6.1-sol', 'effort': 'xhigh'}}) + '\n'
        )
        st_att = self.role('widget', 'status')
        self.assertEqual(st_att.returncode, 0, st_att.stdout + st_att.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort xhigh '
                      '(origine: attestato dalla CLI (codex))', st_att.stdout)

        # 6. Running process with explicit -c model_reasoning_effort="high" (no transcript).
        rollout.unlink()
        self.processes('201 1 codex --model gpt-6.1-sol -c model_reasoning_effort="high"')
        st_arg = self.role('widget', 'status')
        self.assertEqual(st_arg.returncode, 0, st_arg.stdout + st_arg.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort high '
                      '(origine: opzione CLI della sessione (da overlay [roles.supervisor]))',
                      st_arg.stdout)

    def test_active_session_on_disk_config_does_not_attest_effective_effort(self):
        # Active session without runtime attestation or CLI effort arg must keep effective effort
        # as sconosciuto even when the CLI config file exists and is modified after startup.
        legacy = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            ''')
        proj = self.setup_project('widget', overlay_text=legacy)
        self.install_host_shims({'widget': proj})
        codex_dir = proj['sup_home'] / '.codex'
        codex_dir.mkdir(parents=True)
        cfg = codex_dir / 'config.toml'
        cfg.write_text('model_reasoning_effort = "medium"\n')
        self.set_session('widget', '201\n', created=int(time.time()) - 30)
        self.processes('201 1 codex --model gpt-6.1-sol')

        st1 = self.role('widget', 'status')
        self.assertEqual(st1.returncode, 0, st1.stdout + st1.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort sconosciuto',
                      st1.stdout)
        self.assertIn('non attestato dalla CLI', st1.stdout)
        self.assertIn('configurazione su disco (al prossimo avvio): medium da '
                      '~/.codex/config.toml (model_reasoning_effort)', st1.stdout)
        self.assertNotIn('effort medium', st1.stdout)

        # Modifying ~/.codex/config.toml without restarting the process must NOT make status
        # claim xhigh as effective effort.
        cfg.write_text('model_reasoning_effort = "xhigh"\n')
        st2 = self.role('widget', 'status')
        self.assertEqual(st2.returncode, 0, st2.stdout + st2.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort sconosciuto',
                      st2.stdout)
        self.assertIn('configurazione su disco (al prossimo avvio): xhigh da '
                      '~/.codex/config.toml (model_reasoning_effort)', st2.stdout)
        self.assertNotIn('effort xhigh', st2.stdout)

    def test_codex_runtime_attestation_survives_subsequent_heartbeats(self):
        # Heartbeat updates in heartbeat/supervisor.session must NOT invalidate a Codex session
        # transcript created at session startup; stale transcripts from earlier sessions are still
        # ignored.
        ov = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            effort = "high"
            ''')
        proj = self.setup_project('widget', overlay_text=ov)
        self.install_host_shims({'widget': proj})
        now = int(time.time())
        start_ts = now - 60
        start_iso = datetime.fromtimestamp(start_ts + 1, tz=timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        start_id = f'4242-{start_ts}-777'

        sess_dir = proj['sup_home'] / '.codex/sessions/2026/12/21'
        sess_dir.mkdir(parents=True)
        rollout = sess_dir / 'rollout-current.jsonl'
        rollout.write_text(
            json.dumps({'type': 'session_meta',
                        'payload': {'cwd': str(proj['sup_clone']),
                                    'timestamp': start_iso}}) + '\n'
            + json.dumps({'type': 'turn_context',
                          'payload': {'model': 'gpt-6.1-sol', 'effort': 'xhigh'}}) + '\n'
        )
        self.processes('201 1 codex --model gpt-6.1-sol -c model_reasoning_effort="high"')

        # 1. Without tmux #{session_created}, using immutable epoch from DEVLOOP_ROLE_START_ID in
        #    heartbeat/supervisor.session (and surviving later beat() timestamp updates).
        self.set_session('widget', '201\n')
        beat_sess = proj['box'] / 'heartbeat/supervisor.session'
        beat_sess.write_text(f'{start_ts + 5} devloop-supervisor-widget {start_id}\n')
        st_init = self.role('widget', 'status')
        self.assertEqual(st_init.returncode, 0, st_init.stdout + st_init.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort xhigh '
                      '(origine: attestato dalla CLI (codex); opzione CLI della sessione da '
                      'overlay [roles.supervisor])', st_init.stdout)

        # Simulate subsequent heartbeats updating only field 1 (now, then now + 120).
        for beat_ts in (now, now + 120):
            beat_sess.write_text(f'{beat_ts} devloop-supervisor-widget {start_id}\n')
            st_later = self.role('widget', 'status')
            self.assertEqual(st_later.returncode, 0, st_later.stdout + st_later.stderr)
            self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort xhigh '
                          '(origine: attestato dalla CLI (codex);', st_later.stdout)

        # 2. With tmux #{session_created}, attestation also survives later beats even when
        #    start_id is an opaque non-timestamped token.
        self.set_session('widget', '201\n', created=start_ts)
        beat_sess.write_text(f'{now} devloop-supervisor-widget start-opaque\n')
        st_tmux = self.role('widget', 'status')
        self.assertEqual(st_tmux.returncode, 0, st_tmux.stdout + st_tmux.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort xhigh '
                      '(origine: attestato dalla CLI (codex);', st_tmux.stdout)

        # 3. A stale transcript from an earlier session (before start_ts) is ignored.
        old_iso = datetime.fromtimestamp(start_ts - 300, tz=timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        rollout.write_text(
            json.dumps({'type': 'session_meta',
                        'payload': {'cwd': str(proj['sup_clone']),
                                    'timestamp': old_iso}}) + '\n'
            + json.dumps({'type': 'turn_context',
                          'payload': {'model': 'gpt-6.1-sol', 'effort': 'xhigh'}}) + '\n'
        )
        st_old = self.role('widget', 'status')
        self.assertEqual(st_old.returncode, 0, st_old.stdout + st_old.stderr)
        self.assertIn('profilo effettivo: CLI codex, modello gpt-6.1-sol, effort high '
                      '(origine: opzione CLI della sessione (da overlay [roles.supervisor]))',
                      st_old.stdout)

    def test_migration_sequence_maintenance_blocks_dry_run_until_end(self):
        # During maintenance, role status works while role switch --dry-run is refused; after
        # maintenance ends, role switch --dry-run succeeds without mutating anything.
        legacy = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            ''')
        proj = self.setup_project('widget', overlay_text=legacy)
        self.install_host_shims({'widget': proj})
        now = int(time.time())
        maint = proj['rest'] / 'maintenance'
        maint.write_text(f'{now} manutenzione {now + 3600} Effort esplicito (#1117)\n')
        maint.chmod(0o644)

        st = self.role('widget', 'status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)

        dr_maint = self.role('widget', 'switch', 'supervisor', '--effort', 'high', '--dry-run')
        self.assertEqual(dr_maint.returncode, 2, dr_maint.stdout + dr_maint.stderr)
        self.assertIn('il progetto widget è in manutenzione', dr_maint.stderr)

        # After maintenance end, role switch --dry-run succeeds.
        maint.unlink()
        dr_after = self.role('widget', 'switch', 'supervisor', '--effort', 'high', '--dry-run')
        self.assertEqual(dr_after.returncode, 0, dr_after.stdout + dr_after.stderr)
        self.assertIn('[dry-run] profilo richiesto: CLI codex, modello gpt-6.1-sol, effort high',
                      dr_after.stdout)

    def test_two_projects_same_user_isolated_switch_retry_and_rollback(self):
        shared_home = self.tmp / 'shared-supervisor-home'
        (shared_home / '.codex').mkdir(parents=True)
        shared_codex_cfg = shared_home / '.codex/config.toml'
        shared_codex_cfg.write_text('model_reasoning_effort = "medium"\n')

        widget_ov = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination-widget/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            effort = "high"
            ''')
        gadget_ov = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination-gadget/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            effort = "low"
            ''')
        widget = self.setup_project('widget', overlay_text=widget_ov, sup_home=shared_home)
        gadget = self.setup_project('gadget', overlay_text=gadget_ov, sup_home=shared_home)
        self.install_host_shims({'widget': widget, 'gadget': gadget})

        # Both sessions open on the same supervisor-set user with distinct efforts.
        self.set_session('widget', '101\n')
        self.set_session('gadget', '201\n')
        self.processes(
            '101 1 codex --model gpt-6.1-sol -c model_reasoning_effort="high"',
            '102 1 codex app-server --listen unix://w',
            '201 1 codex --model gpt-6.1-sol -c model_reasoning_effort="low"',
            '202 1 codex app-server --listen unix://g',
        )
        self.came_from('devloop-supervisor-widget', 102)
        self.came_from('devloop-supervisor-gadget', 202)

        # Status on each project reports its own per-project effort independently.
        sw = self.role('widget', 'status')
        sg = self.role('gadget', 'status')
        self.assertEqual(sw.returncode, 0, sw.stdout + sw.stderr)
        self.assertEqual(sg.returncode, 0, sg.stdout + sg.stderr)
        self.assertIn('effort high', sw.stdout)
        self.assertIn('effort low', sg.stdout)

        # Fail the start of widget's effort switch (high -> xhigh): gadget must stay untouched!
        (self.failing / 'start-widget').touch()
        fail = self.role('widget', 'switch', 'supervisor', '--effort', 'xhigh')
        self.assertEqual(fail.returncode, 2, fail.stdout + fail.stderr)
        self.assertEqual(self.table(widget)['effort'], 'xhigh')
        self.assertEqual(self.table(gadget)['effort'], 'low')
        self.assertTrue(widget['switch_file'].exists())
        self.assertFalse(gadget['switch_file'].exists())
        # Gadget's session and daemon are untouched; shared ~/.codex/config.toml is untouched!
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-gadget').exists())
        self.assertIn('202 1 codex app-server --listen unix://g',
                      (self.procs / 'supervisor-set').read_text())
        self.assertEqual(shared_codex_cfg.read_text(), 'model_reasoning_effort = "medium"\n')
        self.assertNotIn('devloop@gadget', '\n'.join(self.mutating_calls()))

        # Switch state records old_effort=high and new_effort=xhigh, and role status shows them.
        st = self.role('widget', 'status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn('codex/gpt-6.1-sol (effort high) -> codex/gpt-6.1-sol (effort xhigh)',
                      st.stdout)

        # Explicit retry on widget alone succeeds once failure is cleared; gadget stays untouched.
        self.calls.unlink()
        (self.failing / 'start-widget').unlink()
        retried = self.role('widget', 'retry', 'supervisor')
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertFalse(widget['switch_file'].exists())
        self.assertEqual(self.table(widget)['effort'], 'xhigh')
        self.assertEqual(self.table(gadget)['effort'], 'low')
        self.assertNotIn('devloop@gadget', '\n'.join(self.mutating_calls()))
        self.assertNotIn('devloop-supervisor-gadget', '\n'.join(self.mutating_calls()))

        # Now fail another effort switch on widget (xhigh -> minimal) and verify rollback restores
        # widget's previous effort (xhigh) without touching gadget!
        self.calls.unlink()
        (self.failing / 'start-widget').touch()
        fail2 = self.role('widget', 'switch', 'supervisor', '--effort', 'minimal')
        self.assertEqual(fail2.returncode, 2, fail2.stdout + fail2.stderr)
        self.assertEqual(self.table(widget)['effort'], 'minimal')
        (self.failing / 'start-widget').unlink()
        rb = self.role('widget', 'rollback', 'supervisor')
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertFalse(widget['switch_file'].exists())
        self.assertEqual(self.table(widget)['effort'], 'xhigh')
        self.assertEqual(self.table(gadget)['effort'], 'low')
        self.assertNotIn('devloop@gadget', '\n'.join(self.mutating_calls()))
        self.assertEqual(shared_codex_cfg.read_text(), 'model_reasoning_effort = "medium"\n')


class StartRoleSupervisorCase(OpsTestCase):
    """Shared real ``ops/host/start-role.sh`` + ``ops/lib.sh`` fixture (#1117, #1118)."""

    FAKE_CLI = '''#!/bin/sh
printf '%s\\0' "$(basename "$0")" "${OPS_TEST_AS:-}" "$PATH" "$@" > "$PWD/cli-args"
for last; do :; done
role=${last#You hold the role \\"}
role=${role%%\\"*}
now=$(date +%s)
printf '%s 3600\\n' "$now" > "$OPS_TEST_BOX/heartbeat/$role"
tmp=$(mktemp "$OPS_TEST_BOX/heartbeat/.tmp-XXXXXX")
printf '%s %s %s\\n' "$now" "${DEVLOOP_ROLE_SESSION:-}" "${DEVLOOP_ROLE_START_ID:-}" > "$tmp"
mv -f "$tmp" "$OPS_TEST_BOX/heartbeat/$role.session"
'''

    def setUp(self):
        super().setUp()
        self.fake_host('classic sudo', users=(FAKE_SUPERVISOR,))
        self.shim('sudo', '''[ "$1" = -u ] || exit 97
user=$2; shift 2
[ "$1" = -H ] && shift
[ "$1" = -- ] && shift
OPS_TEST_AS=$user exec "$@"''')
        self.shim('tmux', '''case $1 in
    has-session) grep -qxF -- "${3#=}" "$OPS_TEST_CALLS.sessions" 2>/dev/null && exit 0; exit 1 ;;
    new-session)
        shift
        while [ $# -gt 0 ]; do
            case $1 in -d) shift ;; -s) session=$2; shift 2 ;; -c) dir=$2; shift 2 ;; *) break ;; esac
        done
        echo "$session" >> "$OPS_TEST_CALLS.sessions"
        cd "$dir" && exec "$@" ;;
esac
exit 2''')
        self.checkout = self.tmp / 'checkout'
        for name in ('ops/lib.sh', 'ops/host/start-role.sh', 'devloop/config.toml',
                     *(f'docs/devloop/roles/{role}.md' for role in ROLE_RUNBOOKS)):
            (self.checkout / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / name, self.checkout / name)
        self.state = self.tmp / 'state'
        (self.state / 'events').mkdir(parents=True)
        self.overlay = self.state / 'config.local.toml'
        self.clone = self.home / 'supervisor' / 'devloop'
        (self.clone / '.git').mkdir(parents=True)
        (self.clone / 'scripts').mkdir(parents=True)
        (self.clone / 'scripts/supervisor-token.py').write_text('#!/usr/bin/env python3\n')
        self.sup_home = self.home / 'supervisor'
        for cli in ('claude', 'codex'):
            p = self.sup_home / '.local/bin' / cli
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(self.FAKE_CLI)
            p.chmod(0o755)
        self.sup_ops = self.tmp / 'lib/devloop-supervisor'
        for rel in ('host/role-wait.sh', 'host/mailbox.sh', 'lib.sh', 'params.env',
                    'roles/supervisor.md'):
            f = self.sup_ops / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text('#!/bin/sh\n')
        self.box = self.tmp / 'coordination'
        for sub in ('heartbeat', 'rest', 'to-supervisor', 'to-operator'):
            (self.box / sub).mkdir(parents=True)
        self.params_file = self.params(
            SUPERVISOR_USER=FAKE_SUPERVISOR,
            SUPERVISOR_HOME=str(self.sup_home),
            SUPERVISOR_CLONE=str(self.clone),
            SUPERVISOR_OPS_DIR=str(self.sup_ops),
            STATE_DIR=str(self.state),
        )
        # Prepare ready Claude and Codex logins, trust and approval modes.
        (self.sup_home / '.claude').mkdir(exist_ok=True)
        (self.sup_home / '.claude/.credentials.json').write_text(
            json.dumps({'claudeAiOauth': {'refreshToken': 'tok'}}))
        (self.sup_home / '.claude.json').write_text(
            json.dumps({'projects': {str(self.clone): {'hasTrustDialogAccepted': True}}}))
        (self.sup_home / '.claude/settings.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'auto'}}))
        (self.sup_home / '.codex').mkdir(exist_ok=True)
        (self.sup_home / '.codex/auth.json').write_text(json.dumps({'tokens': {'a': 'b'}}))
        (self.sup_home / '.codex/config.toml').write_text(
            'approval_policy = "on-request"\n'
            'approvals_reviewer = "auto_review"\n'
            'sandbox_mode = "workspace-write"\n'
            f'[projects."{self.clone}"]\n'
            'trust_level = "trusted"\n'
        )

    def start(self, *args):
        env = dict(os.environ, PATH=f'{self.bin}:{os.environ.get("PATH", "/usr/bin:/bin")}',
                   OPS_TEST_CALLS=str(self.calls), OPS_OS_RELEASE=str(self.release),
                   OPS_ARCH='aarch64', LC_ALL='C.UTF-8', OPS_TEST_BOX=str(self.box))
        return subprocess.run([BASH, str(self.checkout / 'ops/host/start-role.sh'), '--params',
                               str(self.params_file), *args], capture_output=True, text=True,
                              env=env, stdin=subprocess.DEVNULL, timeout=120)

    def cli_args(self):
        name, user, path, *args = (self.clone / 'cli-args').read_text().split('\0')[:-1]
        return name, user, path, args


class StartRoleEffortTests(StartRoleSupervisorCase):
    """Real ``ops/host/start-role.sh`` + ``ops/lib.sh`` effort launch & ``--check`` (#1117)."""

    def test_start_role_passes_effort_to_claude_and_codex_and_refuses_invalid(self):
        # Claude with effort = "medium".
        self.overlay.write_text(
            '[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
            'provider = "anthropic"\nmodel = "claude-opus-5-5"\neffort = "medium"\n')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args()
        self.assertEqual(name, 'claude')
        self.assertIn('--model', args)
        self.assertEqual(args[args.index('--model') + 1], 'claude-opus-5-5')
        self.assertIn('--effort', args)
        self.assertEqual(args[args.index('--effort') + 1], 'medium')

        # Codex with effort = "xhigh".
        Path(f'{self.calls}.sessions').unlink()
        self.overlay.write_text(
            '[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
            'provider = "openai"\nmodel = "gpt-6.1-sol"\neffort = "xhigh"\n')
        done = self.start('supervisor')
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        name, _, _, args = self.cli_args()
        self.assertEqual(name, 'codex')
        self.assertIn('--model', args)
        self.assertEqual(args[args.index('--model') + 1], 'gpt-6.1-sol')
        self.assertIn('-c', args)
        self.assertEqual(args[args.index('-c') + 1], 'model_reasoning_effort="xhigh"')
        self.assertIn('--sandbox', args)
        self.assertIn('--ask-for-approval', args)

        # Invalid effort in overlay stops direct launch before tmux.
        Path(f'{self.calls}.sessions').unlink()
        (self.clone / 'cli-args').unlink()
        self.overlay.write_text(
            '[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
            'provider = "anthropic"\nmodel = "claude-opus-5-5"\neffort = "xhigh"\n')
        bad = self.start('supervisor')
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn("effort 'xhigh' non supportato da claude", bad.stderr)
        self.assertFalse((self.clone / 'cli-args').exists())

    def test_start_role_check_validates_profile_and_reports_origin_and_unknown_effort(self):
        self.overlay.write_text(
            '[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
            'provider = "anthropic"\nmodel = "claude-opus-5-5"\n')
        # Valid check without effort and without effortLevel in settings -> effort sconosciuto.
        ok = self.start('--check', 'supervisor')
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertIn('profilo compatibile (CLI claude, modello claude-opus-5-5, fornitore anthropic)',
                      ok.stdout)
        self.assertIn('profilo effettivo previsto: CLI claude, modello claude-opus-5-5, '
                      'effort sconosciuto', ok.stdout)
        self.assertIn('effort non attestato dalla CLI', ok.stdout)

        # Effort from ~/.claude/settings.json overridden by explicit --effort high.
        (self.sup_home / '.claude/settings.json').write_text(
            json.dumps({'permissions': {'defaultMode': 'auto'}, 'effortLevel': 'low'}))
        ok2 = self.start('--check', '--cli', 'claude', '--model', 'claude-opus-5-5',
                         '--effort', 'high', 'supervisor')
        self.assertEqual(ok2.returncode, 0, ok2.stdout + ok2.stderr)
        self.assertIn('profilo effettivo previsto: CLI claude, modello claude-opus-5-5, effort high',
                      ok2.stdout)
        self.assertIn('prevale su ~/.claude/settings.json (effortLevel)', ok2.stdout)

        # --check-helpers with --effort high (used during maintenance in migrate.md step 5).
        ok_helpers = self.start('--check-helpers', '--effort', 'high', 'supervisor')
        self.assertEqual(ok_helpers.returncode, 0, ok_helpers.stdout + ok_helpers.stderr)
        self.assertIn('profilo effettivo previsto: CLI claude, modello claude-opus-5-5, effort high',
                      ok_helpers.stdout)

        # Unsupported effort in --check fails cleanly.
        bad = self.start('--check', '--cli', 'codex', '--model', 'gpt-6.1-sol',
                         '--effort', 'max', 'supervisor')
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn("effort 'max' non supportato da codex", bad.stdout)
        self.assertIn('profilo non supportato per il supervisor', bad.stderr)


class SupervisorEffortDocsTests(unittest.TestCase):
    """Documentation and migration guide contracts for #1117."""

    def test_docs_and_migration_guide_cover_supervisor_effort_and_host_step(self):
        readme = docs.plan_section('ops/README.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, readme, phrases=(
            '--effort',
            'low', 'medium', 'high', 'max', 'minimal', 'xhigh',
            'profilo richiesto',
            'profilo effettivo',
            'origine della configurazione',
            'effort sconosciuto',
            'migrate.md#effort-esplicito-del-supervisore-per-progetto-1117',
        ))
        mig = docs.plan_section(
            'ops/host/migrate.md',
            'Effort esplicito del supervisore per progetto (#1117)')
        docs.assert_documented(self, mig, phrases=(
            '### Comandi',
            'maintenance start "Effort esplicito del supervisore per progetto (#1117)"',
            'devloop-shared-version: 7',
            'setup-devloop.sh --params <parametri> --dry-run',
            'setup-supervisor.sh --params <parametri> --dry-run',
            '**il pin a mano**',
            'role status',
            'start-role.sh --params <parametri> --check-helpers --effort high supervisor',
            'maintenance end',
            'role switch supervisor --effort high --dry-run',
            'Verifica sulle CLI reali (solo dall\'operatore)',
            '**Rollback**',
        ))
        # Verify the documented order: compatible checks during maintenance, then maintenance end,
        # and role switch --dry-run only after maintenance end.
        ordered = (
            'maintenance start "Effort esplicito del supervisore per progetto (#1117)"',
            'check-host.sh --params <parametri> --no-apps',
            'devloop --project <progetto> role status',
            'start-role.sh --params <parametri> --check-helpers --effort high supervisor',
            'devloop --project <progetto> maintenance end',
            'devloop --project <progetto> role switch supervisor --effort high --dry-run',
        )
        positions = [mig.text.index(docs.normalize(step)) for step in ordered]
        self.assertEqual(positions, sorted(positions), ordered)
        ref = docs.plan_section('docs/devloop/reference.md', 'The supervisor app')
        docs.assert_documented(self, ref, phrases=(
            'effort', 'model_reasoning_effort', '--effort',
        ))
        guide = docs.plan_section('docs/devloop/guide.md', 'Role setups of a project')
        docs.assert_documented(self, guide, issues=(753, 992, 1117), phrases=(
            '`role switch`', '`role status`', '`--dry-run`',
        ))


if __name__ == '__main__':
    unittest.main()
