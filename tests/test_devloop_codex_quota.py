"""devloop: Codex quota readings from turns (ADR 0010, sections 4.2 & 4.4, Q10-3, #1092)."""

import json
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from devloop import agents, config, follow, ledger, policy, quota, unavailability
from devloop.agentuser import AgentUser
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.planning import Action, Snapshot
from test_devloop import CFG, FakeWS, pr, raw_review
from test_devloop_fallback import with_agent
from test_devloop_fallback_memory import Clock
from test_devloop_ledger import LedgerGH
from test_devloop_turn_units import FakeHost, HELPER, marker

NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
RESET_5H = NOW + 3 * 3600  # 2027-01-15T11:00:00Z
RESET_7D = NOW + 5 * 86400  # 2027-01-20T08:00:00Z
NOW_ISO = unavailability.iso(NOW)
RESET_5H_ISO = unavailability.iso(RESET_5H)
RESET_7D_ISO = unavailability.iso(RESET_7D)


def ndjson(*events):
    return '\n'.join(json.dumps(event) for event in events) + '\n'


def codex_stdout(thread_id='thr-1', *extra_events):
    events = []
    if thread_id is not None:
        events.append({'type': 'thread.started', 'thread_id': thread_id})
    events.extend(extra_events)
    events.append({'type': 'turn.completed',
                   'usage': {'input_tokens': 120, 'cached_input_tokens': 20, 'output_tokens': 15}})
    return ndjson(*events)


def rate_limits_event(primary=None, secondary=None, *, limit_id='codex', wrapper='event_msg',
                      **extra):
    rl = dict(extra)
    if limit_id is not None:
        rl['limit_id'] = limit_id
    if primary is not None:
        rl['primary'] = primary
    if secondary is not None:
        rl['secondary'] = secondary
    if wrapper == 'event_msg':
        return {'timestamp': NOW_ISO, 'type': 'event_msg',
                'payload': {'type': 'token_count', 'info': {'total': 10}, 'rate_limits': rl}}
    if wrapper == 'token_count':
        return {'type': 'token_count', 'rate_limits': rl}
    if wrapper == 'rate_limits':
        return {'type': 'rate_limits', 'rate_limits': rl}
    if wrapper == 'turn.completed':
        return {'type': 'turn.completed',
                'usage': {'input_tokens': 10, 'output_tokens': 5}, 'rate_limits': rl}
    raise ValueError(wrapper)


def write_session(home, name, *, cwd, session_id=None, timestamp=NOW_ISO, events=(), mtime=None,
                  day='2027/01/15', under_codex_home=False):
    base = (Path(home) / 'sessions') if under_codex_home else (Path(home) / '.codex' / 'sessions')
    folder = base / day
    folder.mkdir(parents=True, exist_ok=True)
    payload = {}
    if cwd is not None:
        payload['cwd'] = str(cwd)
    if session_id is not None:
        payload['id'] = session_id
    if timestamp is not None:
        payload['timestamp'] = timestamp
    lines = [json.dumps({'timestamp': timestamp or NOW_ISO, 'type': 'session_meta',
                         'payload': payload})]
    lines.extend(event if isinstance(event, str) else json.dumps(event) for event in events)
    path = folder / name
    path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


class FakeCodexCLI:
    """``subprocess.run`` fake for Codex turns that writes ``-o`` and optionally creates a
    session JSONL file during the turn."""

    def __init__(self, *steps):
        self.steps = list(steps)
        self.calls = []

    def __call__(self, argv, **kw):
        if argv[-1] == '--version':
            return SimpleNamespace(returncode=0, stdout='codex-cli 0.178.0', stderr='')
        self.calls.append(list(argv))
        step = self.steps.pop(0)
        code, stdout, stderr, final, hook = step
        if hook is not None:
            hook(argv, kw)
        if final is not None and '-o' in argv:
            out_file = Path(argv[argv.index('-o') + 1])
            out_file.write_text(json.dumps(final), encoding='utf-8')
        return SimpleNamespace(args=argv, returncode=code, stdout=stdout, stderr=stderr)


class CodexQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / 'home'
        self.home.mkdir()
        self.wt = self.root / 'worktrees' / 'pr-100-review'
        self.wt.mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def _codex_cfg(self, *, language='en'):
        data = with_agent('codex')
        data['roles']['implementer'] = 'claude'
        data['roles']['reviewers'] = ['codex']
        data['language'] = language
        return config.parse_config(data)

    def _run_review_tick(self, cli, *, clock=None, language='en', env=None):
        clock = clock or Clock(NOW)
        cfg = self._codex_cfg(language=language)
        gh = LedgerGH()
        logs = []
        state = self.root / 'state'
        memory = unavailability.Memory(state, clock=clock)
        store = quota.Store(state, clock=clock)
        alerts = quota.Alerts(state, clock=clock)
        runner = agents.AgentRunner(
            self.root / 'logs', 10, run=cli, clock=clock,
            env={'HOME': str(self.home)} if env is None else env,
        )
        led = Ledger(gh, state_dir=state, language=language)
        ws = FakeWS()
        ws.review_copy = lambda path, suffix='': ('pr-100-review', str(self.wt))
        d = Dispatcher(cfg, gh, ws, runner, log=logs.append, ledger=led,
                       memory=memory, quota_state=store, quota_alerts=alerts, clock=clock)
        p = pr()
        p.meta = dict(p.meta, implementer='claude',
                      profile=policy.agent_profile(cfg.agent('claude'), None, 'write'))
        gh.labels[100] = set(p.labels)
        d.snapshot = lambda: Snapshot([p], [], [])
        actions = d.tick()
        return actions, gh, memory, store, alerts, runner, logs

    def test_stdout_rate_limits_preferred_without_touching_session_files(self):
        # First check: when codex exec --json itself emits rate_limits on stdout, devloop reads
        # from stdout without touching ~/.codex/sessions and without any dedicated turn.
        stdout = codex_stdout(
            'thr-stdout-1',
            rate_limits_event(
                {'used_percent': 10.0, 'window_minutes': 10080, 'resets_at': RESET_7D},
                wrapper='token_count',
            ),
            # Foreign limit_id and null rate_limits must not overwrite the codex reading.
            rate_limits_event(
                {'used_percent': 99.0, 'window_minutes': 10080, 'resets_at': RESET_7D},
                limit_id='other_limit', wrapper='token_count',
            ),
            {'type': 'event_msg', 'payload': {'type': 'token_count', 'rate_limits': None}},
            # Command output quoting rate_limits must be ignored (#777).
            {'type': 'item.completed', 'item': {
                'type': 'command_execution',
                'command': 'cat fixture.json',
                'aggregated_output': json.dumps(rate_limits_event(
                    {'used_percent': 88.0, 'window_minutes': 10080, 'resets_at': RESET_7D})),
            }},
            # Latest codex snapshot wins; extra account/credits fields are dropped.
            rate_limits_event(
                {'used_percent': 37.5, 'window_minutes': 10080, 'resets_at': RESET_7D},
                wrapper='event_msg',
                credits={'balance': '99.00', 'has_credits': True},
                plan_type='pro',
                account_id='acct-secret',
            ),
        )
        cli = FakeCodexCLI((0, stdout, '', raw_review(), None))
        actions, gh, _, store, _, runner, _ = self._run_review_tick(cli, language='it')
        self.assertEqual(actions, [Action('review', 100)])
        # Reused the existing review turn: no dedicated quota turn.
        self.assertEqual(len(cli.calls), 1)
        self.assertIn('--json', cli.calls[0])
        self.assertEqual(runner.last_quota_status, 'stdout')

        expected_windows = {
            'seven_day': {'used_percent': 37.5, 'window_minutes': 10080,
                          'resets_at': RESET_7D_ISO},
        }
        expected_quota = {'group': 'codex', 'read_at': NOW_ISO, 'windows': expected_windows}
        self.assertEqual(runner.last_quota, expected_quota)

        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'success')
        self.assertEqual(turn['telemetry']['input_tokens'], 120)
        self.assertEqual(turn['quota'], expected_quota)
        self.assertNotIn('acct-secret', json.dumps(turn))
        self.assertNotIn('plan_type', json.dumps(turn))
        self.assertNotIn('credits', json.dumps(turn))

        # Ledger renders window_minutes alongside percent and reset in IT and EN.
        comment_body = '\n'.join(c['body'] for c in gh.thread[100])
        self.assertIn('**Quota** (riportata dalla CLI, non autenticata):', comment_body)
        self.assertIn(f'`37.5%, window=10080m, resets={RESET_7D_ISO}`', comment_body)
        en_rendered = ledger.render(turn, language='en')
        self.assertIn(f'`37.5%, window=10080m, resets={RESET_7D_ISO}`', en_rendered)
        self.assertEqual(store.get('codex'), {'read_at': NOW_ISO, 'windows': expected_windows})

        # Other recognised stdout shapes (rate_limits, turn.completed) also work.
        for wrapper in ('rate_limits', 'turn.completed'):
            with self.subTest(wrapper=wrapper):
                out = ndjson(
                    {'type': 'thread.started', 'thread_id': f'thr-{wrapper}'},
                    rate_limits_event(
                        {'used_percent': 22.0, 'window_minutes': 10080, 'resets_at': RESET_7D},
                        wrapper=wrapper,
                    ),
                )
                reading, status = agents.codex_quota_detail(
                    'codex', out, read_at=NOW_ISO, group='codex')
                self.assertEqual(status, 'stdout')
                self.assertEqual(reading['windows']['seven_day']['used_percent'], 22.0)

    def test_valid_weekly_and_dual_windows_from_attributed_session_jsonl_read_only(self):
        # Stdout has thread.started and telemetry, no rate_limits: devloop reads the attributed
        # session JSONL in read-only mode (never mutating it) and persists quota-state.json.
        created = []

        def make_session(argv, kw):
            p = write_session(
                self.home, 'rollout-2027-01-15T08-00-00-thr-sess-1.jsonl',
                cwd=self.wt, session_id='thr-sess-1',
                events=[
                    {'type': 'response_item', 'payload': {
                        'type': 'function_call_output',
                        'output': json.dumps(rate_limits_event(
                            {'used_percent': 95.0, 'window_minutes': 10080,
                             'resets_at': RESET_7D})),
                    }},
                    rate_limits_event(
                        primary={'used_percent': 14.5, 'window_minutes': 300,
                                 'resets_at': RESET_5H},
                        secondary={'used_percent': 84.0, 'window_minutes': 10080,
                                   'resets_at': RESET_7D},
                        plan_type='team',
                    ),
                ],
            )
            created.append((p, p.read_bytes()))

        cli = FakeCodexCLI((0, codex_stdout('thr-sess-1'), '', raw_review(), make_session))
        actions, gh, _, store, alerts, runner, _ = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertEqual(len(cli.calls), 1)
        self.assertEqual(runner.last_quota_status, 'session')

        expected_windows = {
            'five_hour': {'used_percent': 14.5, 'window_minutes': 300, 'resets_at': RESET_5H_ISO},
            'seven_day': {'used_percent': 84.0, 'window_minutes': 10080, 'resets_at': RESET_7D_ISO},
        }
        self.assertEqual(runner.last_quota, {
            'group': 'codex', 'read_at': NOW_ISO, 'windows': expected_windows})
        self.assertEqual(store.get('codex'), {'read_at': NOW_ISO, 'windows': expected_windows})
        # Session JSONL stayed untouched (read-only) and its host path is never in the ledger.
        self.assertEqual(created[0][0].read_bytes(), created[0][1])
        (turn,) = gh.records(100, 'turn')
        self.assertNotIn(str(self.home), json.dumps(turn))
        self.assertNotIn('rollout-', json.dumps(turn))

        # Thresholds (Q10-4) pick up the Codex weekly window ('seven_day') directly.
        due = alerts.check(store.groups(), [], quota.Thresholds())
        self.assertEqual(list(due), ['quota_week:codex'])
        self.assertEqual(due['quota_week:codex']['used_percent'], 84.0)

        # CODEX_HOME environment variable is also honoured.
        custom = self.root / 'custom-codex'
        write_session(
            custom, 'rollout-custom.jsonl', cwd=self.wt, session_id='thr-custom',
            events=[rate_limits_event(
                {'used_percent': 0.5, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            under_codex_home=True,
        )
        reading, status = agents.codex_quota_detail(
            'codex', codex_stdout('thr-custom'), read_at=NOW_ISO, group='codex',
            workdir=self.wt, env={'CODEX_HOME': str(custom)})
        self.assertEqual(status, 'session')
        self.assertEqual(reading['windows']['seven_day']['used_percent'], 0.5)

    def test_missing_partial_and_malformed_data_keep_turn_succeeding_and_visible(self):
        # 1. Attributed session without any rate_limits: turn succeeds, quota omitted,
        #    quota-state.json untouched, quota_alerts expects 'codex', log records '(absent)'.
        def make_empty_session(argv, kw):
            write_session(self.home, 'rollout-empty.jsonl', cwd=self.wt, session_id='thr-empty',
                          events=[{'type': 'response_item', 'payload': {'type': 'message'}}])

        cli = FakeCodexCLI((0, codex_stdout('thr-empty'), '', raw_review(), make_empty_session))
        actions, gh, _, store, alerts, runner, logs = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertIsNone(runner.last_quota)
        self.assertEqual(runner.last_quota_status, 'absent')
        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'success')
        self.assertNotIn('quota', turn)
        self.assertIsNone(store.get('codex'))
        self.assertFalse((self.root / 'state' / quota.FILE).exists())
        self.assertIn('codex', alerts.expected())
        self.assertIn('  quota for group codex not recorded (absent)', logs)

        # 2. Malformed rate_limits variants (both stdout and JSONL) never fail the turn.
        malformed_events = {
            'truncated json': '{"type": "event_msg", "payload": {"type": "token_count", "rate_limits": {',
            'non-dict rate_limits': rate_limits_event(wrapper='token_count') | {'rate_limits': ['x']},
            'only window_minutes': rate_limits_event({'window_minutes': 10080}),
            'all invalid fields': rate_limits_event({
                'used_percent': True, 'window_minutes': -5, 'resets_at': 'not-a-date',
                'status': 'bad /path',
            }),
            'out of range and naive reset': rate_limits_event({
                'used_percent': 101.0, 'window_minutes': 0, 'resets_at': '2027-01-20T08:00:00',
            }),
            'overflow numbers and iso': rate_limits_event({
                'used_percent': 10**400, 'window_minutes': 10**400,
                'resets_at': '0001-01-01T00:00:00+01:00',
            }),
            'foreign limit_id only': rate_limits_event(
                {'used_percent': 50.0, 'window_minutes': 10080, 'resets_at': RESET_7D},
                limit_id='other',
            ),
        }
        for idx, (name, bad) in enumerate(malformed_events.items()):
            with self.subTest(name):
                tid = f'thr-bad-{idx}'
                write_session(self.home, f'rollout-bad-{idx}.jsonl', cwd=self.wt,
                              session_id=tid, events=[bad])
                reading, status = agents.codex_quota_detail(
                    'codex', codex_stdout(tid), read_at=NOW_ISO, group='codex',
                    workdir=self.wt, home=self.home)
                self.assertIsNone(reading)
                self.assertEqual(status, 'absent')

        # 3. Partial valid fields: only reported valid fields are recorded, never invented.
        partial_cases = {
            'zero percent without reset': (
                {'used_percent': 0, 'window_minutes': 10080},
                {'seven_day': {'used_percent': 0.0, 'window_minutes': 10080}},
            ),
            'percent and reset without window_minutes': (
                {'used_percent': 25.0, 'resets_at': RESET_7D},
                {'primary': {'used_percent': 25.0, 'resets_at': RESET_7D_ISO}},
            ),
            'custom window_minutes': (
                {'used_percent': 12.0, 'window_minutes': 1440, 'resets_at': RESET_7D_ISO},
                {'primary': {'used_percent': 12.0, 'window_minutes': 1440,
                             'resets_at': RESET_7D_ISO}},
            ),
            'overflowing sibling dropped while valid fields kept': (
                {'used_percent': 10**400, 'window_minutes': 10080, 'resets_at': RESET_7D},
                {'seven_day': {'window_minutes': 10080, 'resets_at': RESET_7D_ISO}},
            ),
            'invalid window_minutes dropped while valid percent kept': (
                {'used_percent': 42.0, 'window_minutes': True, 'resets_at': 10**400},
                {'primary': {'used_percent': 42.0}},
            ),
        }
        for name, (raw_win, expected) in partial_cases.items():
            with self.subTest(name):
                out = codex_stdout('thr-part', rate_limits_event(raw_win))
                reading, status = agents.codex_quota_detail(
                    'codex', out, read_at=NOW_ISO, group='codex')
                self.assertEqual(status, 'stdout')
                self.assertEqual(reading, {'group': 'codex', 'read_at': NOW_ISO,
                                           'windows': expected})

        # 4. Existing quota-state.json entry is preserved when a later turn has no quota.
        store.record('codex', {'read_at': NOW_ISO,
                               'windows': {'seven_day': {'used_percent': 30.0,
                                                         'window_minutes': 10080}}})
        cli_later = FakeCodexCLI((0, codex_stdout('thr-later'), '', raw_review(), None))
        self._run_review_tick(cli_later, clock=Clock(NOW + 60))
        self.assertEqual(store.get('codex')['read_at'], NOW_ISO)
        self.assertEqual(store.get('codex')['windows']['seven_day']['used_percent'], 30.0)

    def test_foreign_ambiguous_and_symlink_sessions_are_never_attributed(self):
        # 1. Newer session in a DIFFERENT worktree must never be attributed.
        other_wt = self.root / 'worktrees' / 'pr-999-review'
        other_wt.mkdir(parents=True)
        write_session(
            self.home, 'rollout-other-wt.jsonl', cwd=other_wt, session_id='thr-other-wt',
            events=[rate_limits_event(
                {'used_percent': 77.0, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            mtime=NOW + 500,
        )
        # 2. Newer session in the SAME worktree with a DIFFERENT thread_id must never be
        #    attributed to our turn (never falls back to newest file).
        write_session(
            self.home, 'rollout-foreign-same-wt.jsonl', cwd=self.wt, session_id='thr-foreign',
            events=[rate_limits_event(
                {'used_percent': 88.0, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            mtime=NOW + 600,
        )
        # 3. Session in the SAME worktree without session_meta.id must not match a known thread_id.
        write_session(
            self.home, 'rollout-no-id.jsonl', cwd=self.wt, session_id=None,
            events=[rate_limits_event(
                {'used_percent': 66.0, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            mtime=NOW + 700,
        )

        cli = FakeCodexCLI((0, codex_stdout('thr-this-turn'), '', raw_review(), None))
        actions, gh, _, store, alerts, runner, logs = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertIsNone(runner.last_quota)
        self.assertEqual(runner.last_quota_status, 'unattributable')
        (turn,) = gh.records(100, 'turn')
        self.assertNotIn('quota', turn)
        self.assertIsNone(store.get('codex'))
        self.assertIn('codex', alerts.expected())
        self.assertIn('  quota for group codex not recorded (unattributable)', logs)
        # No host path or session filename leaked in logs.
        self.assertFalse(any(str(self.home) in line or 'rollout-' in line for line in logs))

        # 4. Pre-existing session in the same worktree when stdout has NO thread_id must not be
        #    attributed (known_before excludes it).
        cli_no_tid = FakeCodexCLI((0, codex_stdout(None), '', raw_review(), None))
        _, _, _, _, _, runner_no_tid, _ = self._run_review_tick(cli_no_tid)
        self.assertIsNone(runner_no_tid.last_quota)
        self.assertEqual(runner_no_tid.last_quota_status, 'unattributable')

        # 5. Direct call without thread_id, known_before or started_at refuses to guess newest.
        reading, status = agents.codex_quota_detail(
            'codex', codex_stdout(None), read_at=NOW_ISO, group='codex',
            workdir=self.wt, home=self.home)
        self.assertIsNone(reading)
        self.assertEqual(status, 'unattributable')

        # 6. Two new sessions created during a turn without thread_id are ambiguous -> refused.
        def make_two_sessions(argv, kw):
            for n in (1, 2):
                write_session(
                    self.home, f'rollout-ambig-{n}.jsonl', cwd=self.wt, session_id=f'amb-{n}',
                    events=[rate_limits_event(
                        {'used_percent': 10.0 * n, 'window_minutes': 10080,
                         'resets_at': RESET_7D})],
                )

        cli_ambig = FakeCodexCLI((0, codex_stdout(None), '', raw_review(), make_two_sessions))
        _, _, _, _, _, runner_ambig, _ = self._run_review_tick(cli_ambig)
        self.assertIsNone(runner_ambig.last_quota)
        self.assertEqual(runner_ambig.last_quota_status, 'unattributable')

        # 7. Symlinked session file (pointing outside .codex/sessions) is refused.
        secret_file = self.root / 'outside.jsonl'
        secret_file.write_text(
            json.dumps({'type': 'session_meta',
                        'payload': {'id': 'thr-sym', 'cwd': str(self.wt),
                                    'timestamp': NOW_ISO}}) + '\n'
            + json.dumps(rate_limits_event(
                {'used_percent': 55.0, 'window_minutes': 10080, 'resets_at': RESET_7D})) + '\n',
            encoding='utf-8',
        )
        sym_dir = self.home / '.codex' / 'sessions' / '2027' / '01' / '15'
        sym_dir.mkdir(parents=True, exist_ok=True)
        (sym_dir / 'rollout-thr-sym.jsonl').symlink_to(secret_file)
        reading_sym, status_sym = agents.codex_quota_detail(
            'codex', codex_stdout('thr-sym'), read_at=NOW_ISO, group='codex',
            workdir=self.wt, home=self.home)
        self.assertIsNone(reading_sym)
        self.assertEqual(status_sym, 'unattributable')

    def test_failed_exhausted_turn_interrupted_turn_and_parallel_thread_isolation(self):
        # 1. Failed turn with 429 quota error and attributed weekly window at 100%: records
        #    quota and remembers quota group 'codex' unavailable until resets_at.
        def make_exhausted(argv, kw):
            write_session(
                self.home, 'rollout-thr-exh.jsonl', cwd=self.wt, session_id='thr-exh',
                events=[rate_limits_event(
                    {'used_percent': 100.0, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            )

        out_exh = ndjson(
            {'type': 'thread.started', 'thread_id': 'thr-exh'},
            {'type': 'error', 'message': 'HTTP 429: weekly quota exceeded'},
        )
        cli = FakeCodexCLI((1, out_exh, '', None, make_exhausted))
        actions, gh, memory, store, _, runner, _ = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertEqual(gh.labels[100], {'agent:needs-operator'})
        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'unavailable')
        self.assertEqual(turn['quota']['windows']['seven_day'], {
            'used_percent': 100.0, 'window_minutes': 10080, 'resets_at': RESET_7D_ISO})
        self.assertEqual(store.get('codex')['windows']['seven_day']['used_percent'], 100.0)
        (group_entry,) = memory.group_entries()
        self.assertEqual(group_entry[0], 'codex')
        self.assertEqual(group_entry[1]['until'], RESET_7D_ISO)

        # 2. Timed-out turn leaves last_quota and last_quota_status None.
        def timeout_run(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1, output=codex_stdout('thr-to'), stderr='')

        runner_to = agents.AgentRunner(
            self.root / 'timeout-logs', 1, run=timeout_run, clock=Clock(NOW),
            env={'HOME': str(self.home)})
        with self.assertRaises(agents.AgentError) as ctx:
            runner_to.run(CFG.agent('codex'), 'review', 'p', 'review', str(self.wt), 'pr-1')
        self.assertTrue(ctx.exception.timed_out)
        self.assertIsNone(runner_to.last_quota)
        self.assertIsNone(runner_to.last_quota_status)

        # 3. Parallel turns in two threads sharing one AgentRunner keep independent readings.
        wt_a = self.root / 'worktrees' / 'pr-1-review-a'
        wt_b = self.root / 'worktrees' / 'pr-2-review-b'
        wt_a.mkdir(parents=True)
        wt_b.mkdir(parents=True)
        barrier = threading.Barrier(2)

        def parallel_run(argv, **kw):
            cwd = Path(kw['cwd'])
            tid, pct = ('thr-par-a', 21.0) if cwd == wt_a else ('thr-par-b', 63.0)
            write_session(
                self.home, f'rollout-{tid}.jsonl', cwd=cwd, session_id=tid,
                events=[rate_limits_event(
                    {'used_percent': pct, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            )
            Path(argv[argv.index('-o') + 1]).write_text(json.dumps(raw_review()), encoding='utf-8')
            barrier.wait(timeout=5)
            return SimpleNamespace(returncode=0, stdout=codex_stdout(tid), stderr='')

        shared_runner = agents.AgentRunner(
            self.root / 'par-logs', 10, run=parallel_run, clock=Clock(NOW),
            env={'HOME': str(self.home)})
        seen = {}

        def worker(key, workdir):
            shared_runner.run(CFG.agent('codex'), 'review', 'p', 'review', str(workdir), key)
            seen[key] = (shared_runner.last_quota['windows']['seven_day']['used_percent'],
                         shared_runner.last_quota_status)

        t1 = threading.Thread(target=worker, args=('a', wt_a))
        t2 = threading.Thread(target=worker, args=('b', wt_b))
        t1.start()
        t2.start()
        t1.join(timeout=5)
        t2.join(timeout=5)
        self.assertEqual(seen, {'a': (21.0, 'session'), 'b': (63.0, 'session')})

    def test_malformed_session_cwd_and_paths_keep_turn_succeeding_and_unattributable(self):
        # 1. Malformed cwd values in session_meta (embedded NUL -> ValueError, lone surrogate ->
        #    UnicodeEncodeError in realpath) must never fail a completed Codex turn through
        #    AgentRunner/Dispatcher and must remain visible as unattributable.
        for label, bad_cwd in (('embedded-null', '/\x00'), ('lone-surrogate', '/\ud800')):
            with self.subTest(label):
                tid = f'thr-bad-cwd-{label}'

                def make_bad_cwd_session(argv, kw, *, _tid=tid, _cwd=bad_cwd, _label=label):
                    write_session(
                        self.home, f'rollout-{_label}.jsonl', cwd=_cwd, session_id=_tid,
                        events=[rate_limits_event(
                            {'used_percent': 45.0, 'window_minutes': 10080,
                             'resets_at': RESET_7D})],
                    )

                cli = FakeCodexCLI((0, codex_stdout(tid), '', raw_review(), make_bad_cwd_session))
                actions, gh, _, store, alerts, runner, logs = self._run_review_tick(cli)
                self.assertEqual(actions, [Action('review', 100)])
                self.assertIsNone(runner.last_quota)
                self.assertEqual(runner.last_quota_status, 'unattributable')
                (turn,) = gh.records(100, 'turn')
                self.assertEqual(turn['outcome'], 'success')
                self.assertNotIn('quota', turn)
                self.assertIsNone(store.get('codex'))
                self.assertIn('codex', alerts.expected())
                self.assertIn('  quota for group codex not recorded (unattributable)', logs)

        # 2. Pre-existing malformed sessions do not prevent attributing a valid turn session.
        def make_valid_session(argv, kw):
            write_session(
                self.home, 'rollout-valid-after-bad.jsonl', cwd=self.wt,
                session_id='thr-valid-sibling',
                events=[rate_limits_event(
                    {'used_percent': 33.0, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            )

        cli_valid = FakeCodexCLI((0, codex_stdout('thr-valid-sibling'), '', raw_review(),
                                  make_valid_session))
        actions, _, _, _, _, runner_valid, _ = self._run_review_tick(cli_valid)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertEqual(runner_valid.last_quota_status, 'session')
        self.assertEqual(runner_valid.last_quota['windows']['seven_day']['used_percent'], 33.0)

        # 3. Malformed CODEX_HOME in env does not fail the turn before or after launch.
        cli_bad_env = FakeCodexCLI((0, codex_stdout('thr-bad-env'), '', raw_review(), None))
        actions, gh, _, _, _, runner_bad_env, logs = self._run_review_tick(
            cli_bad_env, env={'HOME': str(self.home), 'CODEX_HOME': str(self.root / 'bad\x00')})
        self.assertEqual(actions, [Action('review', 100)])
        self.assertIsNone(runner_bad_env.last_quota)
        self.assertEqual(runner_bad_env.last_quota_status, 'unattributable')
        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'success')
        self.assertIn('  quota for group codex not recorded (unattributable)', logs)

        # 4. Unexpected OSError/ValueError inside session lookup is contained by codex_quota_detail.
        for exc in (ValueError('bad path'), OSError('unreadable')):
            with self.subTest(exc=type(exc).__name__):
                with mock.patch.object(agents, 'find_codex_session', side_effect=exc):
                    reading, status = agents.codex_quota_detail(
                        'codex', codex_stdout('thr-err'), read_at=NOW_ISO, group='codex',
                        workdir=self.wt, home=self.home)
                self.assertIsNone(reading)
                self.assertEqual(status, 'unattributable')

    def test_turn_units_uses_agent_user_home_ignoring_unforwarded_codex_home(self):
        # With TurnUnits ([agent_user] turn_helper), CODEX_HOME is not forwarded to the unit and
        # the helper sets HOME to the agent user's home: Codex writes under agent_user.home while
        # the runner's env may hold a divergent CODEX_HOME or HOME.
        agent_home = self.root / 'agent-home'
        agent_home.mkdir()
        divergent_codex_home = self.root / 'dispatcher-codex-home'
        other_home = self.root / 'dispatcher-home'
        shared = self.root / 'turn-units-state' / 'agent-shared'
        # Decoy session under the unforwarded CODEX_HOME must be ignored.
        write_session(
            divergent_codex_home, 'rollout-decoy.jsonl', cwd=self.wt, session_id='thr-unit-1',
            events=[rate_limits_event(
                {'used_percent': 99.0, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            under_codex_home=True,
        )

        seen_env_args = []

        def make_unit_session(argv, kw):
            self.assertEqual(argv[:5], ['sudo', '-n', '--', HELPER, 'start'])
            cut = argv.index('--', 7)
            seen_env_args.extend(argv[i + 1] for i in range(7, cut) if argv[i] == '--env')
            write_session(
                agent_home, 'rollout-thr-unit-1.jsonl', cwd=self.wt, session_id='thr-unit-1',
                events=[rate_limits_event(
                    {'used_percent': 41.5, 'window_minutes': 10080, 'resets_at': RESET_7D})],
            )

        host = FakeHost()
        user = AgentUser('devloop-agent', home=agent_home, run=host, turn_helper=HELPER)
        cli = FakeCodexCLI((0, codex_stdout('thr-unit-1'), marker() + '\n', raw_review(),
                            make_unit_session))
        divergent_env = {
            'HOME': str(other_home),
            'CODEX_HOME': str(divergent_codex_home),
            'LANG': 'C',
        }
        runner = agents.AgentRunner(
            self.root / 'unit-logs', 10, run=cli, clock=Clock(NOW), env=divergent_env,
            agent_user=user, shared_dir=shared, seal=lambda _p: None,
        )
        result = runner.run(CFG.agent('codex'), 'review', 'p', 'review', str(self.wt), 'pr-1')
        self.assertEqual(result['verdict'], 'approve')
        self.assertFalse([e for e in seen_env_args if e.startswith(('CODEX_HOME=', 'HOME='))])
        self.assertEqual(runner.last_quota_status, 'session')
        self.assertEqual(runner.last_quota, {
            'group': 'codex', 'read_at': NOW_ISO,
            'windows': {'seven_day': {'used_percent': 41.5, 'window_minutes': 10080,
                                      'resets_at': RESET_7D_ISO}},
        })
        self.assertEqual(host.actions(), ['status'])

        # Direct codex_quota_detail with TurnUnits agent_user resolves the same session.
        reading, status = agents.codex_quota_detail(
            'codex', codex_stdout('thr-unit-1'), read_at=NOW_ISO, group='codex',
            workdir=self.wt, env=divergent_env, agent_user=user)
        self.assertEqual(status, 'session')
        self.assertEqual(reading['windows']['seven_day']['used_percent'], 41.5)

    def test_host_step_migration_section_documented(self):
        migrate = (Path(__file__).resolve().parent.parent / 'ops' / 'host' / 'migrate.md').read_text(
            encoding='utf-8')
        heading = '## Lettura della quota di Codex dai turni (#1092)'
        self.assertIn(heading, migrate)
        section = ' '.join(migrate.split(heading, 1)[1].split('\n## ', 1)[0].split())
        self.assertIn('senza avviare alcun turno dedicato', section)
        self.assertIn('codex exec --json', section)
        self.assertIn('$AGENT_HOME/.codex/sessions/', section)
        self.assertIn('quota-state.json', section)


if __name__ == '__main__':
    unittest.main()
