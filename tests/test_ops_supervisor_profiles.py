"""Per-project preset supervisor profiles and quick selection in ``devloop role`` (#1118).

Covers:
- separate definition of preset profiles (``role profile set|list supervisor`` and
  ``[roles.supervisor.profiles.*]``) vs quick selection (``role select supervisor <profile>``),
  with ``ordinary`` (pilot ``medium``, configurable) and ``escalation`` (``high``), plus custom
  and cross-model/cross-CLI preset round-trips;
- unsupported and invalid profiles refused before any mutation (unknown preset, unsupported effort
  per CLI, CLI/model/provider mismatch, ``agy`` refused for supervisor, quick selection rejecting
  parameter flags, internal roles rejected, active-preset mutation guard);
- requested profile, effective profile and origin diagnostics (``profilo predisposto '<name>'``)
  in ``role status``, ``--dry-run`` and real ``ops/host/start-role.sh --check --profile``;
- two projects sharing the same ``SUPERVISOR_USER`` with independent presets and shared CLI
  config untouched, plus isolated ``role retry`` and ``role rollback`` (including ``--clear-stop``)
  resuming only the selected project;
- documentation and migration guide contracts (``ops/README.md``, ``ops/host/migrate.md``,
  ``ops/host/config.local.toml.example``, ``docs/devloop/reference.md``, ``docs/devloop/guide.md``).

Not part of the split of the tests of ``ops/`` (#977, ``NOT_SPLIT`` of
``tests/test_ops_inventory.py``): its tests are new.
"""
import json
import textwrap
import threading
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import doc_contracts as docs
from devloop.config import ConfigError
from helpers import devloop_project
from helpers.ops import OPS
from test_ops_supervisor_effort import StartRoleSupervisorCase, SupervisorProjectCase


class SupervisorProfilesCommandTests(SupervisorProjectCase):
    """``devloop role profile|select|status|retry|rollback`` with preset profiles (#1118)."""

    def test_define_and_quick_select_ordinary_and_escalation_profiles(self):
        proj = self.setup_project('widget')
        self.install_host_shims({'widget': proj})
        self.set_session('widget', '101\n')
        self.processes('101 1 claude --model claude-opus-5-5 --effort high')

        # 1. Dry-run of defining a preset mutates nothing and prints origin + preview.
        before = proj['overlay'].read_text()
        dr_def = self.role('widget', 'profile', 'set', 'supervisor', 'ordinary',
                           '--effort', 'medium', '--dry-run')
        self.assertEqual(dr_def.returncode, 0, dr_def.stdout + dr_def.stderr)
        self.assertIn("profilo predisposto 'ordinary' (overlay [roles.supervisor.profiles.ordinary])",
                      dr_def.stdout)
        self.assertIn('senza riavviare la sessione attiva', dr_def.stdout)
        self.assertEqual(proj['overlay'].read_text(), before)
        self.assertEqual(self.mutating_calls(), [])

        # 2. Define ordinary (pilot medium) and escalation (high) without touching active session.
        def_ord = self.role('widget', 'profile', 'set', 'supervisor', 'ordinary',
                            '--effort', 'medium')
        self.assertEqual(def_ord.returncode, 0, def_ord.stdout + def_ord.stderr)
        self.assertIn("definito profilo predisposto 'ordinary'", def_ord.stdout)
        self.assertIn('sessione attiva invariata', def_ord.stdout)
        def_esc = self.role('widget', 'profile', 'set', 'supervisor', 'escalation',
                            '--effort', 'high')
        self.assertEqual(def_esc.returncode, 0, def_esc.stdout + def_esc.stderr)
        # Defining presets must NOT restart the service, kill sessions, or launch start-role.sh.
        calls_after_def = '\n'.join(self.mutating_calls())
        for forbidden in ('systemctl', 'kill-session', 'start-role'):
            self.assertNotIn(forbidden, calls_after_def)
        self.calls.unlink()

        # Listing shows both presets with their overlay origins.
        listed = self.role('widget', 'profile', 'list', 'supervisor')
        self.assertEqual(listed.returncode, 0, listed.stdout + listed.stderr)
        self.assertIn('profilo ordinary: CLI claude, modello claude-opus-5-5, effort medium',
                      listed.stdout)
        self.assertIn('profilo escalation: CLI claude, modello claude-opus-5-5, effort high',
                      listed.stdout)

        # 3. Quick-select ordinary (pilot medium) through the shared switch path.
        self.action.write_text('running')
        timer = threading.Timer(0.4, self.action.write_text, ('finita',))
        timer.start()
        self.addCleanup(timer.cancel)
        sel_ord = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(sel_ord.returncode, 0, sel_ord.stdout + sel_ord.stderr)
        self.assertEqual(self.table(proj), {
            'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'anthropic',
            'model': 'claude-opus-5-5', 'effort': 'medium', 'profile': 'ordinary',
            'profiles': {
                'ordinary': {'effort': 'medium'},
                'escalation': {'effort': 'high'},
            },
        })
        self.assertIn('systemctl stop devloop@widget (azione: finita)', self.mutating_calls())
        self.assertTrue(any('--check' in c and '--effort medium' in c
                            for c in self.mutating_calls()), self.mutating_calls())
        self.assertFalse(proj['switch_file'].exists())
        self.assertIn('role select supervisor riuscito: claude, modello claude-opus-5-5, '
                      'effort medium, profilo ordinary', sel_ord.stdout)

        # Repeating quick-select ordinary is a clean no-op.
        self.calls.unlink()
        noop = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(noop.returncode, 0, noop.stdout + noop.stderr)
        self.assertIn("è già sul profilo predisposto 'ordinary'", noop.stdout)
        self.assertIn('niente da cambiare', noop.stdout)
        self.assertEqual(self.mutating_calls(), [])

        # 4. Quick-select escalation (high), then back to ordinary (medium).
        sel_esc = self.role('widget', 'select', 'supervisor', 'escalation')
        self.assertEqual(sel_esc.returncode, 0, sel_esc.stdout + sel_esc.stderr)
        self.assertEqual(self.table(proj)['effort'], 'high')
        self.assertEqual(self.table(proj)['profile'], 'escalation')
        self.assertEqual(self.table(proj)['profiles'], {
            'ordinary': {'effort': 'medium'}, 'escalation': {'effort': 'high'},
        })

        # Ordinary remains a configuration choice: update ordinary to low while escalation is active.
        redef = self.role('widget', 'profile', 'set', 'supervisor', 'ordinary', '--effort', 'low')
        self.assertEqual(redef.returncode, 0, redef.stdout + redef.stderr)
        sel_low = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(sel_low.returncode, 0, sel_low.stdout + sel_low.stderr)
        self.assertEqual(self.table(proj)['effort'], 'low')
        self.assertEqual(self.table(proj)['profile'], 'ordinary')

        # 5. Manual role switch clears active profile while preserving [roles.supervisor.profiles.*].
        manual = self.role('widget', 'switch', 'supervisor', '--effort', 'high')
        self.assertEqual(manual.returncode, 0, manual.stdout + manual.stderr)
        self.assertNotIn('profile', self.table(proj))
        self.assertEqual(self.table(proj)['effort'], 'high')
        self.assertEqual(self.table(proj)['profiles'], {
            'ordinary': {'effort': 'low'}, 'escalation': {'effort': 'high'},
        })

        # 6. Cross-CLI presets (Claude ordinary/medium <-> Codex escalation/high) round-trip cleanly.
        ov_cross = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "anthropic"
            model = "claude-opus-5-5"
            effort = "medium"
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            kind = "claude"
            model = "claude-opus-5-5"
            effort = "medium"

            [roles.supervisor.profiles.escalation]
            kind = "codex"
            model = "gpt-6.1-sol"
            effort = "high"
            ''')
        proj['overlay'].write_text(ov_cross)
        to_codex = self.role('widget', 'select', 'supervisor', 'escalation')
        self.assertEqual(to_codex.returncode, 0, to_codex.stdout + to_codex.stderr)
        self.assertEqual(self.table(proj)['kind'], 'codex')
        self.assertEqual(self.table(proj)['provider'], 'openai')
        self.assertEqual(self.table(proj)['model'], 'gpt-6.1-sol')
        self.assertEqual(self.table(proj)['effort'], 'high')
        self.assertEqual(self.table(proj)['profile'], 'escalation')
        back_claude = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(back_claude.returncode, 0, back_claude.stdout + back_claude.stderr)
        self.assertEqual(self.table(proj)['kind'], 'claude')
        self.assertEqual(self.table(proj)['provider'], 'anthropic')
        self.assertEqual(self.table(proj)['model'], 'claude-opus-5-5')
        self.assertEqual(self.table(proj)['effort'], 'medium')
        self.assertEqual(self.table(proj)['profile'], 'ordinary')

    def test_unsupported_and_invalid_profiles_refused_before_any_mutation(self):
        ov = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "anthropic"
            model = "claude-opus-5-5"
            effort = "medium"
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            effort = "medium"

            [roles.supervisor.profiles.bad_effort]
            effort = "xhigh"
            ''')
        proj = self.setup_project('widget', overlay_text=ov)
        self.install_host_shims({'widget': proj})
        self.set_session('widget', '101\n')
        before = proj['overlay'].read_text()

        cases = (
            # Unknown preset / missing name / invalid name.
            (('select', 'supervisor'), 'vuole il nome di un profilo predisposto'),
            (('select', 'supervisor', 'nonexistent'),
             "profilo predisposto 'nonexistent' non definito"),
            (('select', 'supervisor', 'BadName'), 'nome di profilo predisposto non valido'),
            # Quick selection stays separate from profile definition (rejects parameter flags).
            (('select', 'supervisor', 'ordinary', '--effort', 'high'),
             'seleziona un profilo predisposto senza ridefinirlo'),
            (('select', 'supervisor', 'ordinary', '--model', 'claude-sonnet-5-5'),
             'seleziona un profilo predisposto senza ridefinirlo'),
            # Internal roles / host / retired coordinator refused.
            (('select', 'implementer', 'ordinary'), "argomento sconosciuto: 'implementer'"),
            (('select', 'host', 'ordinary'), 'role select vuole supervisor'),
            (('select', 'coordinator', 'ordinary'), 'il coordinatore è ritirato'),
            (('profile', 'set', 'implementer', 'ordinary', '--effort', 'medium'),
             "argomento sconosciuto: 'implementer'"),
            # Unsupported effort in preset refused before mutation.
            (('select', 'supervisor', 'bad_effort'), "effort 'xhigh' non supportato da claude"),
            # Invalid profile set definitions refused before mutation.
            (('profile', 'set', 'supervisor', 'escalation'),
             'almeno uno fra --cli, --model, --effort e --provider'),
            (('profile', 'set', 'supervisor', 'escalation', '--effort', 'xhigh'),
             "effort 'xhigh' non supportato da claude"),
            (('profile', 'set', 'supervisor', 'escalation', '--cli', 'codex',
              '--model', 'gpt-6.1-sol', '--effort', 'max'),
             "effort 'max' non supportato da codex"),
            (('profile', 'set', 'supervisor', 'escalation', '--cli', 'agy',
              '--model', 'gemini-4-neon-high'),
             'agy non è ammessa per il supervisor'),
            (('profile', 'set', 'supervisor', 'escalation', '--cli', 'codex', '--effort', 'high'),
             'richiede anche --model'),
            (('profile', 'set', 'supervisor', 'escalation', '--model', 'gpt-6.1-sol'),
             "non compatibile con la CLI 'claude'"),
            (('profile', 'set', 'supervisor', 'ordinary', '--effort', 'low'),
             "il profilo predisposto 'ordinary' è attualmente attivo"),
        )
        for args, expected in cases:
            with self.subTest(args=args):
                done = self.role('widget', *args)
                self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
                self.assertIn(expected, done.stderr)

        # Incompatible model or kind = "agy" in preset overlay is also refused before any mutation.
        ov_bad = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "anthropic"
            model = "claude-opus-5-5"
            effort = "medium"

            [roles.supervisor.profiles.ordinary]
            kind = "claude"
            model = "claude-opus-5-5"
            effort = "medium"

            [roles.supervisor.profiles.bad_model]
            kind = "claude"
            model = "gpt-6.1-sol"
            effort = "high"

            [roles.supervisor.profiles.bad_agy]
            kind = "agy"
            model = "gemini-4-argon-high"
            effort = "high"
            ''')
        proj['overlay'].write_text(ov_bad)
        bad_model = self.role('widget', 'select', 'supervisor', 'bad_model')
        self.assertEqual(bad_model.returncode, 2, bad_model.stdout + bad_model.stderr)
        self.assertIn("non compatibile con la CLI 'claude'", bad_model.stderr)
        bad_agy = self.role('widget', 'select', 'supervisor', 'bad_agy')
        self.assertEqual(bad_agy.returncode, 2, bad_agy.stdout + bad_agy.stderr)
        self.assertIn('agy non è ammessa per il supervisor', bad_agy.stderr)
        self.assertEqual(proj['overlay'].read_text(), ov_bad)

        proj['overlay'].write_text(before)
        self.assertEqual(list(proj['state_dir'].glob('*.bak')), [])
        self.assertFalse(proj['switch_file'].exists())
        self.assertEqual(self.mutating_calls(), [])

    def test_diagnostics_requested_effective_origin_and_maintenance_order(self):
        ov = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            effort = "medium"
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            effort = "medium"

            [roles.supervisor.profiles.escalation]
            effort = "high"
            ''')
        proj = self.setup_project('widget', overlay_text=ov)
        self.install_host_shims({'widget': proj})

        # 1. Closed session: status shows preset name, origin, and configured presets list.
        st_closed = self.role('widget', 'status')
        self.assertEqual(st_closed.returncode, 0, st_closed.stdout + st_closed.stderr)
        self.assertIn('(profilo predisposto: ordinary)', st_closed.stdout)
        self.assertIn("origine: profilo predisposto 'ordinary' "
                      "(overlay [roles.supervisor.profiles.ordinary])", st_closed.stdout)
        self.assertIn('profili predisposti (overlay [roles.supervisor.profiles]): '
                      'escalation (CLI codex, modello gpt-6.1-sol, effort high, fornitore openai), '
                      'ordinary (CLI codex, modello gpt-6.1-sol, effort medium, fornitore openai) '
                      '[attivo: ordinary]', st_closed.stdout)

        # 2. Active session with CLI argv and then with Codex transcript attestation.
        now = int(time.time())
        start_ts = now - 60
        start_iso = datetime.fromtimestamp(start_ts + 1, tz=timezone.utc).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        self.set_session('widget', '201\n', created=start_ts)
        self.processes('201 1 codex --model gpt-6.1-sol -c model_reasoning_effort="medium"')
        st_run = self.role('widget', 'status')
        self.assertEqual(st_run.returncode, 0, st_run.stdout + st_run.stderr)
        self.assertIn("profilo effettivo: CLI codex, modello gpt-6.1-sol, effort medium "
                      "(origine: opzione CLI della sessione (da profilo predisposto 'ordinary' "
                      "(overlay [roles.supervisor.profiles.ordinary])))", st_run.stdout)

        sess_dir = proj['sup_home'] / '.codex/sessions/2026/12/21'
        sess_dir.mkdir(parents=True)
        (sess_dir / 'rollout-1.jsonl').write_text(
            json.dumps({'type': 'session_meta',
                        'payload': {'cwd': str(proj['sup_clone']),
                                    'timestamp': start_iso}}) + '\n'
            + json.dumps({'type': 'turn_context',
                          'payload': {'model': 'gpt-6.1-sol', 'effort': 'medium'}}) + '\n'
        )
        st_att = self.role('widget', 'status')
        self.assertEqual(st_att.returncode, 0, st_att.stdout + st_att.stderr)
        self.assertIn("attestato dalla CLI (codex); opzione CLI della sessione da "
                      "profilo predisposto 'ordinary' (overlay [roles.supervisor.profiles.ordinary])",
                      st_att.stdout)

        # 3. During maintenance: status and profile list work, while profile set / select dry-run
        #    are refused; after maintenance end, dry-runs succeed.
        maint = proj['rest'] / 'maintenance'
        maint.write_text(f'{now} manutenzione {now + 3600} Profili predisposti (#1118)\n')
        maint.chmod(0o644)
        self.assertEqual(self.role('widget', 'status').returncode, 0)
        self.assertEqual(self.role('widget', 'profile', 'list', 'supervisor').returncode, 0)
        for blocked in (
                ('profile', 'set', 'supervisor', 'escalation', '--effort', 'xhigh', '--dry-run'),
                ('select', 'supervisor', 'escalation', '--dry-run')):
            res = self.role('widget', *blocked)
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn('il progetto widget è in manutenzione', res.stderr)
        maint.unlink()
        dr_sel = self.role('widget', 'select', 'supervisor', 'escalation', '--dry-run')
        self.assertEqual(dr_sel.returncode, 0, dr_sel.stdout + dr_sel.stderr)
        self.assertIn("[dry-run] profilo richiesto: CLI codex, modello gpt-6.1-sol, effort high, "
                      "fornitore openai (origine: profilo predisposto 'escalation' "
                      "(overlay [roles.supervisor.profiles.escalation]))", dr_sel.stdout)
        self.assertIn('profilo ordinary -> escalation', dr_sel.stdout)

    def test_two_projects_same_user_isolated_select_retry_and_rollback(self):
        shared_home = self.tmp / 'shared-supervisor-home'
        (shared_home / '.codex').mkdir(parents=True)
        shared_codex_cfg = shared_home / '.codex/config.toml'
        shared_codex_cfg.write_text('model_reasoning_effort = "low"\n')

        widget_ov = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination-widget/rest"

            [roles.supervisor]
            name = "codex-supervisor"
            kind = "codex"
            provider = "openai"
            model = "gpt-6.1-sol"
            effort = "medium"
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            effort = "medium"

            [roles.supervisor.profiles.escalation]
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
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            effort = "low"

            [roles.supervisor.profiles.escalation]
            effort = "xhigh"
            ''')
        widget = self.setup_project('widget', overlay_text=widget_ov, sup_home=shared_home)
        gadget = self.setup_project('gadget', overlay_text=gadget_ov, sup_home=shared_home)
        self.install_host_shims({'widget': widget, 'gadget': gadget})

        self.set_session('widget', '101\n')
        self.set_session('gadget', '201\n')
        self.processes(
            '101 1 codex --model gpt-6.1-sol -c model_reasoning_effort="medium"',
            '102 1 codex app-server --listen unix://w',
            '201 1 codex --model gpt-6.1-sol -c model_reasoning_effort="low"',
            '202 1 codex app-server --listen unix://g',
        )
        self.came_from('devloop-supervisor-widget', 102)
        self.came_from('devloop-supervisor-gadget', 202)

        # 1. Fail quick-select escalation on widget: gadget and shared CLI config stay untouched.
        (self.failing / 'start-widget').touch()
        fail = self.role('widget', 'select', 'supervisor', 'escalation')
        self.assertEqual(fail.returncode, 2, fail.stdout + fail.stderr)
        self.assertEqual(self.table(widget)['effort'], 'high')
        self.assertEqual(self.table(widget)['profile'], 'escalation')
        self.assertEqual(self.table(gadget)['effort'], 'low')
        self.assertEqual(self.table(gadget)['profile'], 'ordinary')
        self.assertTrue(widget['switch_file'].exists())
        self.assertFalse(gadget['switch_file'].exists())
        self.assertTrue((self.sessions / 'supervisor-set/devloop-supervisor-gadget').exists())
        self.assertIn('202 1 codex app-server --listen unix://g',
                      (self.procs / 'supervisor-set').read_text())
        self.assertEqual(shared_codex_cfg.read_text(), 'model_reasoning_effort = "low"\n')
        self.assertNotIn('devloop@gadget', '\n'.join(self.mutating_calls()))

        # Status shows interrupted preset transition; re-running role select refuses without
        # resetting retry counter.
        st = self.role('widget', 'status')
        self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
        self.assertIn('codex/gpt-6.1-sol (effort medium, profilo ordinary) -> '
                      'codex/gpt-6.1-sol (effort high, profilo escalation)', st.stdout)
        reselect = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(reselect.returncode, 2, reselect.stdout + reselect.stderr)
        self.assertIn('Rilanciare role select non azzera il contatore', reselect.stderr)

        # 2. Explicit retry resumes ONLY widget; gadget stays untouched.
        self.calls.unlink()
        (self.failing / 'start-widget').unlink()
        dr_retry = self.role('widget', 'retry', 'supervisor', '--dry-run')
        self.assertEqual(dr_retry.returncode, 0, dr_retry.stdout + dr_retry.stderr)
        self.assertIn("profilo predisposto 'escalation'", dr_retry.stdout)

        retried = self.role('widget', 'retry', 'supervisor')
        self.assertEqual(retried.returncode, 0, retried.stdout + retried.stderr)
        self.assertFalse(widget['switch_file'].exists())
        self.assertEqual(self.table(widget)['effort'], 'high')
        self.assertEqual(self.table(widget)['profile'], 'escalation')
        self.assertEqual(self.table(gadget)['effort'], 'low')
        self.assertEqual(self.table(gadget)['profile'], 'ordinary')
        self.assertNotIn('devloop@gadget', '\n'.join(self.mutating_calls()))
        self.assertNotIn('devloop-supervisor-gadget', '\n'.join(self.mutating_calls()))

        # 3. Fail quick-select back to ordinary on widget, stop widget, then rollback with
        #    --clear-stop: restores ONLY widget to escalation (high), leaving gadget untouched.
        self.calls.unlink()
        (self.failing / 'start-widget').touch()
        fail2 = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(fail2.returncode, 2, fail2.stdout + fail2.stderr)
        self.assertEqual(self.table(widget)['profile'], 'ordinary')
        stopped = self.role('widget', 'stop', 'supervisor', '--reason', 'verifica',
                            '--until', '2026-12-22')
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)
        (self.failing / 'start-widget').unlink()

        dr_rb = self.role('widget', 'rollback', 'supervisor', '--clear-stop', '--dry-run')
        self.assertEqual(dr_rb.returncode, 0, dr_rb.stdout + dr_rb.stderr)
        self.assertIn("profilo predisposto 'escalation'", dr_rb.stdout)

        self.calls.unlink()
        rb = self.role('widget', 'rollback', 'supervisor', '--clear-stop')
        self.assertEqual(rb.returncode, 0, rb.stdout + rb.stderr)
        self.assertFalse(widget['switch_file'].exists())
        self.assertEqual(self.table(widget)['effort'], 'high')
        self.assertEqual(self.table(widget)['profile'], 'escalation')
        self.assertEqual(self.table(widget)['profiles'], {
            'ordinary': {'effort': 'medium'}, 'escalation': {'effort': 'high'},
        })
        self.assertEqual(self.table(gadget)['effort'], 'low')
        self.assertEqual(self.table(gadget)['profile'], 'ordinary')
        self.assertNotIn('devloop@gadget', '\n'.join(self.mutating_calls()))
        self.assertNotIn('devloop-supervisor-gadget', '\n'.join(self.mutating_calls()))
        self.assertEqual(shared_codex_cfg.read_text(), 'model_reasoning_effort = "low"\n')

    def test_manual_switch_refused_when_candidate_breaks_inherited_presets(self):
        # R1-1: active claude-opus-5-5 with ordinary inheriting model and escalation declaring
        # model = "claude-opus-5-5" is initially valid, but switching to claude-sonnet-5-5 would
        # leave ordinary without an explicit model while another preset uses a different model.
        ov_partial = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "anthropic"
            model = "claude-opus-5-5"
            effort = "high"

            [roles.supervisor.profiles.ordinary]
            effort = "medium"

            [roles.supervisor.profiles.escalation]
            model = "claude-opus-5-5"
            effort = "high"
            ''')
        proj = self.setup_project('widget', overlay_text=ov_partial)
        self.install_host_shims({'widget': proj})
        self.set_session('widget', '101\n')
        # Initial overlay is accepted by devloop/config.py.
        self.assertEqual(devloop_project.load(proj['overlay']).supervisor_actor.model,
                         'claude-opus-5-5')

        for extra in (('--dry-run',), ()):
            res = self.role('widget', 'switch', 'supervisor', '--model', 'claude-sonnet-5-5',
                            *extra)
            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
            self.assertIn('deve dichiarare model', res.stderr)
        self.assertEqual(proj['overlay'].read_text(), ov_partial)
        self.assertEqual(list(proj['state_dir'].glob('*.bak')), [])
        self.assertFalse(proj['switch_file'].exists())
        self.assertEqual(self.mutating_calls(), [])

        # Switching CLI to codex when an inherited preset uses effort = "max" (unsupported by
        # codex) is also refused before any mutation.
        ov_max = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "anthropic"
            model = "claude-opus-5-5"
            effort = "high"

            [roles.supervisor.profiles.ordinary]
            effort = "medium"

            [roles.supervisor.profiles.escalation]
            effort = "max"
            ''')
        proj['overlay'].write_text(ov_max)
        self.assertEqual(devloop_project.load(proj['overlay']).supervisor_actor.preset('escalation').effort,
                         'max')
        bad_cli = self.role('widget', 'switch', 'supervisor', '--cli', 'codex',
                            '--model', 'gpt-6.1-sol')
        self.assertEqual(bad_cli.returncode, 2, bad_cli.stdout + bad_cli.stderr)
        self.assertIn("effort 'max' non supportato da codex", bad_cli.stderr)
        self.assertEqual(proj['overlay'].read_text(), ov_max)
        self.assertEqual(self.mutating_calls(), [])

    def test_custom_provider_round_trip_and_explicit_provider_guard(self):
        # R1-2: omitting provider on a custom-provider preset while another preset changes CLI
        # would lose the custom provider on ordinary -> escalation -> ordinary; refuse it before
        # mutation, and preserve the custom provider when declared explicitly.
        ov_lossy = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "proxy"
            model = "deployment-alpha"
            effort = "medium"
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            kind = "claude"
            model = "deployment-alpha"
            effort = "medium"

            [roles.supervisor.profiles.escalation]
            kind = "codex"
            model = "gpt-6.1-sol"
            effort = "high"
            ''')
        proj = self.setup_project('widget', overlay_text=ov_lossy)
        self.install_host_shims({'widget': proj})
        self.set_session('widget', '101\n')
        with self.assertRaisesRegex(ConfigError, 'must declare provider explicitly'):
            devloop_project.load(proj['overlay'])
        refused = self.role('widget', 'select', 'supervisor', 'escalation')
        self.assertEqual(refused.returncode, 2, refused.stdout + refused.stderr)
        self.assertIn('deve dichiarare provider', refused.stderr)
        self.assertEqual(proj['overlay'].read_text(), ov_lossy)
        self.assertEqual(self.mutating_calls(), [])

        # Defining a cross-CLI preset via role profile set when ordinary omits its custom provider
        # is also refused before mutation.
        ov_single_proxy = textwrap.dedent('''\
            [run]
            rest_dir = "/coordination/rest"

            [roles.supervisor]
            name = "claude-supervisor"
            kind = "claude"
            provider = "proxy"
            model = "deployment-alpha"
            effort = "medium"
            profile = "ordinary"

            [roles.supervisor.profiles.ordinary]
            kind = "claude"
            model = "deployment-alpha"
            effort = "medium"
            ''')
        proj['overlay'].write_text(ov_single_proxy)
        refused_def = self.role('widget', 'profile', 'set', 'supervisor', 'escalation',
                                '--cli', 'codex', '--model', 'gpt-6.1-sol', '--effort', 'high')
        self.assertEqual(refused_def.returncode, 2, refused_def.stdout + refused_def.stderr)
        self.assertIn('deve dichiarare provider', refused_def.stderr)
        self.assertEqual(proj['overlay'].read_text(), ov_single_proxy)

        # With explicit provider = "proxy" on ordinary, ordinary -> escalation -> ordinary
        # round-trips losslessly and stays valid for devloop/config.py at every step.
        ov_explicit = ov_lossy.replace(
            '[roles.supervisor.profiles.ordinary]\nkind = "claude"\n',
            '[roles.supervisor.profiles.ordinary]\nkind = "claude"\nprovider = "proxy"\n',
        )
        proj['overlay'].write_text(ov_explicit)
        self.assertEqual(devloop_project.load(proj['overlay']).supervisor_actor.provider, 'proxy')
        to_esc = self.role('widget', 'select', 'supervisor', 'escalation')
        self.assertEqual(to_esc.returncode, 0, to_esc.stdout + to_esc.stderr)
        esc_actor = devloop_project.load(proj['overlay']).supervisor_actor
        self.assertEqual((esc_actor.kind, esc_actor.provider, esc_actor.profile),
                         ('codex', 'openai', 'escalation'))
        back_ord = self.role('widget', 'select', 'supervisor', 'ordinary')
        self.assertEqual(back_ord.returncode, 0, back_ord.stdout + back_ord.stderr)
        ord_actor = devloop_project.load(proj['overlay']).supervisor_actor
        self.assertEqual((ord_actor.kind, ord_actor.provider, ord_actor.model, ord_actor.effort,
                          ord_actor.profile),
                         ('claude', 'proxy', 'deployment-alpha', 'medium', 'ordinary'))

    def test_switch_state_downgrade_compatibility_and_pending_cleanup(self):
        # R1-3: a manual switch without presets omits old_profile/new_profile from supervisor.switch
        # (keeping compatibility with the previous command parser), while a preset switch records
        # them and clears supervisor.switch on verified retry/rollback before any downgrade.
        proj = self.setup_project('widget')
        self.install_host_shims({'widget': proj})
        self.set_session('widget', '101\n')
        (self.failing / 'start-widget').touch()
        fail_manual = self.role('widget', 'switch', 'supervisor', '--effort', 'medium')
        self.assertEqual(fail_manual.returncode, 2, fail_manual.stdout + fail_manual.stderr)
        state_text = proj['switch_file'].read_text()
        self.assertNotIn('old_profile=', state_text)
        self.assertNotIn('new_profile=', state_text)
        (self.failing / 'start-widget').unlink()
        rb_manual = self.role('widget', 'rollback', 'supervisor')
        self.assertEqual(rb_manual.returncode, 0, rb_manual.stdout + rb_manual.stderr)
        self.assertFalse(proj['switch_file'].exists())

        # Preset switch writes old_profile/new_profile and clears them upon rollback/retry.
        self.assertEqual(self.role('widget', 'profile', 'set', 'supervisor', 'ordinary',
                                   '--effort', 'medium').returncode, 0)
        self.assertEqual(self.role('widget', 'profile', 'set', 'supervisor', 'escalation',
                                   '--effort', 'high').returncode, 0)
        self.assertEqual(self.role('widget', 'select', 'supervisor', 'ordinary').returncode, 0)
        (self.failing / 'start-widget').touch()
        fail_preset = self.role('widget', 'select', 'supervisor', 'escalation')
        self.assertEqual(fail_preset.returncode, 2, fail_preset.stdout + fail_preset.stderr)
        preset_state = proj['switch_file'].read_text()
        self.assertIn('old_profile=ordinary\n', preset_state)
        self.assertIn('new_profile=escalation\n', preset_state)
        (self.failing / 'start-widget').unlink()
        rb_preset = self.role('widget', 'rollback', 'supervisor')
        self.assertEqual(rb_preset.returncode, 0, rb_preset.stdout + rb_preset.stderr)
        self.assertFalse(proj['switch_file'].exists())
        st_clean = self.role('widget', 'status')
        self.assertEqual(st_clean.returncode, 0, st_clean.stdout + st_clean.stderr)
        self.assertNotIn('cambio di profilo', st_clean.stdout)


class StartRoleProfilesTests(StartRoleSupervisorCase):
    """Real ``ops/host/start-role.sh`` launch & ``--check --profile`` with presets (#1118)."""

    def test_start_role_check_and_launch_with_preset_profiles(self):
        self.overlay.write_text(
            '[roles.supervisor]\n'
            'name = "claude-supervisor"\nkind = "claude"\nprovider = "anthropic"\n'
            'model = "claude-opus-5-5"\neffort = "medium"\nprofile = "ordinary"\n\n'
            '[roles.supervisor.profiles.ordinary]\neffort = "medium"\n\n'
            '[roles.supervisor.profiles.escalation]\neffort = "high"\n\n'
            '[roles.supervisor.profiles.bad]\neffort = "xhigh"\n'
        )
        # --check --profile ordinary / escalation report preset origin.
        ok_ord = self.start('--check-helpers', '--profile', 'ordinary', 'supervisor')
        self.assertEqual(ok_ord.returncode, 0, ok_ord.stdout + ok_ord.stderr)
        self.assertIn("Profilo predisposto 'ordinary' da verificare: CLI claude, modello "
                      "claude-opus-5-5, effort medium, fornitore anthropic", ok_ord.stdout)
        self.assertIn("origine: profilo predisposto 'ordinary' "
                      "(overlay [roles.supervisor.profiles.ordinary])", ok_ord.stdout)

        ok_esc = self.start('--check', '--profile', 'escalation', 'supervisor')
        self.assertEqual(ok_esc.returncode, 0, ok_esc.stdout + ok_esc.stderr)
        self.assertIn('effort high', ok_esc.stdout)
        self.assertIn("profilo predisposto 'escalation'", ok_esc.stdout)

        # Unsupported effort in preset fails --check cleanly.
        bad = self.start('--check', '--profile', 'bad', 'supervisor')
        self.assertEqual(bad.returncode, 1, bad.stdout + bad.stderr)
        self.assertIn("effort 'xhigh' non supportato da claude", bad.stdout)

        # Unknown preset or combining --profile with manual flags fails cleanly.
        missing = self.start('--check', '--profile', 'missing', 'supervisor')
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("profilo predisposto 'missing' non definito", missing.stderr)

        mixed = self.start('--check', '--profile', 'ordinary', '--effort', 'high', 'supervisor')
        self.assertNotEqual(mixed.returncode, 0)
        self.assertIn('--profile non si combina', mixed.stderr)

        # Real launch with active profile = "ordinary" passes --effort medium to Claude.
        launched = self.start('supervisor')
        self.assertEqual(launched.returncode, 0, launched.stdout + launched.stderr)
        self.assertIn('(profilo predisposto: ordinary)', launched.stdout)
        name, _, _, args = self.cli_args()
        self.assertEqual(name, 'claude')
        self.assertEqual(args[args.index('--effort') + 1], 'medium')

        # Real launch refuses an overlay whose active fields contradict profile = "ordinary".
        Path(f'{self.calls}.sessions').unlink()
        (self.clone / 'cli-args').unlink()
        self.overlay.write_text(
            '[roles.supervisor]\n'
            'name = "claude-supervisor"\nkind = "claude"\nprovider = "anthropic"\n'
            'model = "claude-opus-5-5"\neffort = "high"\nprofile = "ordinary"\n\n'
            '[roles.supervisor.profiles.ordinary]\neffort = "medium"\n'
        )
        contradictory = self.start('supervisor')
        self.assertEqual(contradictory.returncode, 1, contradictory.stdout + contradictory.stderr)
        self.assertIn("non coincide con il profilo predisposto 'ordinary'", contradictory.stderr)
        self.assertFalse((self.clone / 'cli-args').exists())

        # Real start-role.sh refuses cross-CLI presets where a custom provider is omitted (R1-2).
        self.overlay.write_text(
            '[roles.supervisor]\n'
            'name = "claude-supervisor"\nkind = "claude"\nprovider = "proxy"\n'
            'model = "deployment-alpha"\neffort = "medium"\nprofile = "ordinary"\n\n'
            '[roles.supervisor.profiles.ordinary]\n'
            'kind = "claude"\nmodel = "deployment-alpha"\neffort = "medium"\n\n'
            '[roles.supervisor.profiles.escalation]\n'
            'kind = "codex"\nmodel = "gpt-6.1-sol"\neffort = "high"\n'
        )
        lossy_provider = self.start('--check', '--profile', 'escalation', 'supervisor')
        self.assertEqual(lossy_provider.returncode, 1,
                         lossy_provider.stdout + lossy_provider.stderr)
        self.assertIn('deve dichiarare provider', lossy_provider.stderr)
        self.assertFalse((self.clone / 'cli-args').exists())


class SupervisorProfilesDocsTests(unittest.TestCase):
    """Documentation and migration guide contracts for #1118."""

    def test_docs_and_migration_guide_cover_supervisor_profiles_and_host_step(self):
        readme = docs.plan_section('ops/README.md', 'Il cambio di CLI dei ruoli (#753)')
        docs.assert_documented(self, readme, phrases=(
            'ordinary',
            'escalation',
            'role profile set',
            'role select supervisor',
            'profilo predisposto',
            'ADR 0010',
            'migrate.md#profili-predisposti-del-supervisore-e-selezione-rapida-1118',
        ))
        mig = docs.plan_section(
            'ops/host/migrate.md',
            'Profili predisposti del supervisore e selezione rapida (#1118)')
        docs.assert_documented(self, mig, phrases=(
            '### Comandi',
            'maintenance start "Profili predisposti del supervisore e selezione rapida (#1118)"',
            'devloop-shared-version: 8',
            'setup-devloop.sh --params <parametri> --dry-run',
            '**il pin a mano**',
            'role status',
            'role profile list supervisor',
            'start-role.sh --params <parametri> --check-helpers supervisor',
            'maintenance end',
            'role profile set supervisor ordinary --effort medium --dry-run',
            'role profile set supervisor escalation --effort high --dry-run',
            'Verifica sulle CLI reali (solo dall\'operatore)',
            'role select supervisor ordinary',
            'role select supervisor escalation',
            '**Rollback**',
            'rest/supervisor.switch',
            'role retry supervisor',
            'role rollback supervisor',
            'old_profile',
            'new_profile',
            'setup-devloop.sh --params <parametri> --replace-newer',
        ))
        ordered = (
            'maintenance start "Profili predisposti del supervisore e selezione rapida (#1118)"',
            'check-host.sh --params <parametri> --no-apps',
            'devloop --project <progetto> role status',
            'devloop --project <progetto> role profile list supervisor',
            'start-role.sh --params <parametri> --check-helpers supervisor',
            'devloop --project <progetto> maintenance end',
            'devloop --project <progetto> role profile set supervisor ordinary --effort medium --dry-run',
        )
        positions = [mig.text.index(docs.normalize(step)) for step in ordered]
        self.assertEqual(positions, sorted(positions), ordered)
        rollback_text = mig.text[mig.text.index(docs.normalize('**Rollback**')):]
        rollback_ordered = (
            'devloop --project <progetto> role status',
            'devloop --project <progetto> role retry supervisor',
            'devloop --project <progetto> role rollback supervisor',
            'Rimuovere quindi le eventuali chiavi `profile`',
            'setup-devloop.sh --params <parametri> --replace-newer',
        )
        rb_positions = [rollback_text.index(docs.normalize(step)) for step in rollback_ordered]
        self.assertEqual(rb_positions, sorted(rb_positions), rollback_ordered)

        ref = docs.plan_section('docs/devloop/reference.md', 'The supervisor app')
        docs.assert_documented(self, ref, phrases=(
            '[roles.supervisor.profiles.<name>]',
            'ordinary',
            'escalation',
            'role select supervisor',
            'role profile set|list supervisor',
            'ADR 0010',
        ))
        guide = docs.plan_section('docs/devloop/guide.md', 'Role setups of a project')
        docs.assert_documented(self, guide, issues=(753, 992, 1117, 1118), phrases=(
            '`role profile set supervisor`',
            '`role profile list supervisor`',
            '`role select supervisor <profile>`',
            'ADR 0010',
        ))
        example = (OPS / 'host/config.local.toml.example').read_text(encoding='utf-8')
        for snippet in ('[roles.supervisor.profiles.ordinary]',
                        '[roles.supervisor.profiles.escalation]',
                        'profile = "ordinary"'):
            self.assertIn(snippet, example)


if __name__ == '__main__':
    unittest.main()
