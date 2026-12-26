"""devloop: Claude Code quota readings from stream-json turns (ADR 0010, Q10-2, #1091)."""

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from devloop import agents, config, follow, ledger, policy, quota, schema, unavailability
from devloop.dispatcher import Dispatcher
from devloop.ledger import Ledger
from devloop.planning import Action, Snapshot
from test_devloop import CFG, FakeWS, pr, raw_review
from test_devloop_fallback import with_agent
from test_devloop_fallback_memory import Clock
from test_devloop_ledger import CLAUDE_ENVELOPE, LedgerGH, NULLS

# Synthetic fixtures built from the fields of ADR 0010 (sections 2, 3, 4.1 and 4.4).
NOW = 1_800_000_000  # 2027-01-15T08:00:00Z
RESET_5H = NOW + 3 * 3600  # 2027-01-15T11:00:00Z
RESET_7D = NOW + 5 * 86400  # 2027-01-20T08:00:00Z
NOW_ISO = unavailability.iso(NOW)
RESET_5H_ISO = unavailability.iso(RESET_5H)
RESET_7D_ISO = unavailability.iso(RESET_7D)


def stream_json(*events):
    """Render NDJSON lines as Claude Code ``--output-format stream-json --verbose`` writes."""
    return '\n'.join(json.dumps(event) for event in events) + '\n'


def claude_result(structured_output=None, **extra):
    """A Claude Code ``result`` event carrying telemetry and optional ``structured_output``."""
    event = dict(CLAUDE_ENVELOPE)
    if structured_output is not None:
        event['structured_output'] = structured_output
    event.update(extra)
    return event


def rate_limit_event(five_hour=None, seven_day=None, *, nested=False, **extra):
    """A synthetic Claude Code ``rate_limit_event`` with ``unifiedWindows``."""
    unified = {}
    if five_hour is not None:
        unified['five_hour'] = five_hour
    if seven_day is not None:
        unified['seven_day'] = seven_day
    if nested:
        return {'type': 'rate_limit_event', 'rate_limit_info': {'unifiedWindows': unified}, **extra}
    return {'type': 'rate_limit_event', 'unifiedWindows': unified, **extra}


# Fixture 1: successful turn with both windows (plus an earlier event overridden by the last).
SUCCESS_BOTH_WINDOWS = stream_json(
    {'type': 'system', 'subtype': 'init', 'session_id': 'sess-1'},
    {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'Checking diff'}]}},
    rate_limit_event(
        {'utilization': 0.25, 'resetsAt': RESET_5H, 'status': 'allowed'},
        {'utilization': 0.10, 'resetsAt': RESET_7D, 'status': 'allowed'},
    ),
    rate_limit_event(
        {'utilization': 0.42, 'resetsAt': RESET_5H, 'status': 'allowed', 'extra_secret': 'drop'},
        {'utilization': 0.155, 'resetsAt': RESET_7D, 'status': 'allowed_warning'},
        account_id='acct-never-stored',
    ),
    claude_result(structured_output=raw_review()),
)

# Fixture 2: quota exhausted with reset (both as error envelope without 429/quota text and as
# non-zero exit without a result event).
EXHAUSTED_ENVELOPE = stream_json(
    {'type': 'system', 'subtype': 'init', 'session_id': 'sess-2'},
    rate_limit_event(
        {'utilization': 1.0, 'resetsAt': RESET_5H, 'status': 'rejected'},
        {'utilization': 0.45, 'resetsAt': RESET_7D, 'status': 'allowed'},
    ),
    claude_result(
        structured_output=None, is_error=True, subtype='error_during_execution',
        result="You've hit your usage limit for now.",
    ),
)

EXHAUSTED_NO_RESULT = stream_json(
    {'type': 'system', 'subtype': 'init', 'session_id': 'sess-3'},
    rate_limit_event(
        seven_day={'utilization': 1.0, 'resetsAt': RESET_7D, 'status': 'rejected'},
    ),
)

# Fixture 3: successful turn with no quota data.
SUCCESS_NO_QUOTA = stream_json(
    {'type': 'system', 'subtype': 'init', 'session_id': 'sess-4'},
    {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'All good'}]}},
    claude_result(structured_output=raw_review()),
)


class FakeClaudeCLI:
    """``subprocess.run`` fake for Claude turns that records every invocation."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = []

    def __call__(self, argv, **kw):
        if argv[-1] == '--version':
            return SimpleNamespace(returncode=0, stdout='2.1.328 (Claude Code)', stderr='')
        self.calls.append(list(argv))
        code, stdout, stderr = self.replies.pop(0)
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)


class ClaudeStreamAndQuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _claude_cfg(self, *, language='en'):
        data = with_agent('claude')
        data['roles']['implementer'] = 'codex'
        data['roles']['reviewers'] = ['claude']
        data['language'] = language
        return config.parse_config(data)

    def _run_review_tick(self, cli, *, clock=None, language='en'):
        clock = clock or Clock(NOW)
        cfg = self._claude_cfg(language=language)
        gh = LedgerGH()
        state = self.root / 'state'
        memory = unavailability.Memory(state, clock=clock)
        store = quota.Store(state, clock=clock)
        runner = agents.AgentRunner(self.root / 'logs', 10, run=cli, clock=clock)
        led = Ledger(gh, state_dir=state, language=language)
        d = Dispatcher(cfg, gh, FakeWS(), runner, log=lambda _: None, ledger=led,
                       memory=memory, quota_state=store, clock=clock)
        p = pr()
        p.meta = dict(p.meta, implementer='codex',
                      profile=policy.agent_profile(cfg.agent('codex'), None, 'write'))
        gh.labels[100] = set(p.labels)
        d.snapshot = lambda: Snapshot([p], [], [])
        actions = d.tick()
        return actions, gh, memory, store, runner

    def test_claude_command_uses_stream_json_verbose_without_dedicated_turns(self):
        schema_file = schema.schema_path('review')
        for mode in agents.MODES:
            with self.subTest(mode=mode):
                argv, stdin = agents.build_command(
                    CFG.agent('claude'), mode, 'prompt', schema_file=schema_file, out_file='o')
                self.assertEqual(stdin, 'prompt')
                self.assertEqual(argv[argv.index('--output-format') + 1], 'stream-json')
                self.assertIn('--verbose', argv)
                self.assertEqual(argv.count('--output-format'), 1)

    def test_claude_stream_envelope_result_telemetry_and_error_isolation(self):
        # Tool output quoting 429 in a user event must never leak into error_messages (#777).
        noisy = stream_json(
            {'type': 'system', 'subtype': 'init'},
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'content': 'HTTP 429 quota exceeded in docs/test.md'}]}},
            {'type': 'assistant', 'message': {'content': [
                {'type': 'text', 'text': 'Saw 429 in docs'}]}},
            claude_result(structured_output={'ok': True}),
        )
        self.assertEqual(agents.extract_output('claude', noisy, None), {'ok': True})
        self.assertEqual(agents.error_messages('claude', noisy, ''), '')
        self.assertFalse(agents.left_no_output('claude', noisy, None))
        fields, models = agents.telemetry('claude', noisy)
        self.assertEqual(fields['cost_usd'], 1.25)
        self.assertEqual(fields['input_tokens'], 10)
        self.assertEqual(models, ['claude-haiku-5-5', 'claude-opus-5-5'])

        # Stream without a result event reads as empty stdout: left_no_output is True,
        # telemetry is all null, and error_messages reads only stderr (never tool output).
        truncated = stream_json(
            {'type': 'system', 'subtype': 'init'},
            {'type': 'user', 'message': {'content': [
                {'type': 'tool_result', 'content': '429 RESOURCE_EXHAUSTED in file'}]}},
        )
        self.assertEqual(agents.claude_envelope('claude', truncated), '')
        self.assertTrue(agents.left_no_output('claude', truncated, None))
        self.assertEqual(agents.telemetry('claude', truncated), (NULLS, None))
        self.assertEqual(agents.error_messages('claude', truncated, 'process crashed'),
                         'process crashed')

        # Multiple result events: the last one wins.
        first = claude_result(structured_output={'step': 1})
        second = claude_result(structured_output={'step': 2}, total_cost_usd=2.5)
        both = stream_json(first, second)
        self.assertEqual(agents.extract_output('claude', both, None), {'step': 2})
        self.assertEqual(agents.telemetry('claude', both)[0]['cost_usd'], 2.5)

        # Legacy --output-format json without "type" still reads as before.
        legacy = json.dumps({'is_error': False, 'structured_output': {'legacy': 1}})
        self.assertEqual(agents.extract_output('claude', legacy, None), {'legacy': 1})
        # Other CLIs pass through claude_envelope untouched.
        self.assertEqual(agents.claude_envelope('agy', both), both)

    def test_successful_turn_with_both_windows_records_ledger_and_group_state(self):
        cli = FakeClaudeCLI((0, SUCCESS_BOTH_WINDOWS, ''))
        actions, gh, memory, store, runner = self._run_review_tick(cli, language='it')
        self.assertEqual(actions, [Action('review', 100)])
        # Only the ordinary review turn ran: no dedicated quota-reading turn.
        self.assertEqual(len(cli.calls), 1)
        self.assertIn('stream-json', cli.calls[0])
        self.assertIn('--verbose', cli.calls[0])
        self.assertEqual(memory.group_entries(), [])

        expected_windows = {
            'five_hour': {'status': 'allowed', 'used_percent': 42.0, 'resets_at': RESET_5H_ISO},
            'seven_day': {'status': 'allowed_warning', 'used_percent': 15.5,
                          'resets_at': RESET_7D_ISO},
        }
        expected_turn_quota = {
            'group': 'claude',
            'read_at': NOW_ISO,
            'windows': expected_windows,
        }
        self.assertEqual(runner.last_quota, expected_turn_quota)

        # Turn record in the ledger holds telemetry and quota (only allowed fields, no extras).
        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'success')
        self.assertEqual(turn['telemetry']['cost_usd'], 1.25)
        self.assertEqual(turn['model_real'], ['claude-haiku-5-5', 'claude-opus-5-5'])
        self.assertEqual(turn['quota'], expected_turn_quota)
        self.assertNotIn('account_id', json.dumps(turn))
        self.assertNotIn('extra_secret', json.dumps(turn))

        # Ledger comment renders the quota section in Italian (and English via render()).
        comment_body = '\n'.join(c['body'] for c in gh.thread[100])
        self.assertIn('**Quota** (riportata dalla CLI, non autenticata):', comment_body)
        self.assertIn(f'`status=allowed, 42.0%, resets={RESET_5H_ISO}`', comment_body)
        en_rendered = ledger.render(turn, language='en')
        self.assertIn('**Quota** (reported by the CLI, not authenticated):', en_rendered)
        self.assertIn(f'- **Read at:** `{NOW_ISO}`', en_rendered)

        # Group state persisted in <state_dir>/quota-state.json.
        self.assertEqual(store.get('claude'), {'read_at': NOW_ISO, 'windows': expected_windows})
        raw_disk = json.loads((self.root / 'state' / quota.FILE).read_text(encoding='utf-8'))
        self.assertEqual(raw_disk, {'version': quota.VERSION,
                                    'groups': {'claude': {'read_at': NOW_ISO,
                                                          'windows': expected_windows}}})

        # Nested rate_limit_info.unifiedWindows is also accepted.
        nested = stream_json(
            rate_limit_event({'utilization': 0.5, 'resetsAt': RESET_5H_ISO, 'status': 'allowed'},
                             nested=True),
            claude_result(structured_output=raw_review()),
        )
        self.assertEqual(
            agents.claude_quota('claude', nested, read_at=NOW_ISO, group='claude'),
            {'group': 'claude', 'read_at': NOW_ISO,
             'windows': {'five_hour': {'status': 'allowed', 'used_percent': 50.0,
                                       'resets_at': RESET_5H_ISO}}},
        )

    def test_exhausted_quota_with_reset_records_state_and_group_unavailability(self):
        # Case 1: exit 0 with is_error=true envelope whose text lacks 429/quota/Resets in;
        # rate_limit_event carries status=rejected and resetsAt.
        cli = FakeClaudeCLI((0, EXHAUSTED_ENVELOPE, ''))
        actions, gh, memory, store, _ = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertEqual(len(cli.calls), 1)
        self.assertEqual(gh.labels[100], {'agent:needs-operator'})

        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'unavailable')
        self.assertEqual(turn['quota'], {
            'group': 'claude',
            'read_at': NOW_ISO,
            'windows': {
                'five_hour': {'status': 'rejected', 'used_percent': 100.0,
                              'resets_at': RESET_5H_ISO},
                'seven_day': {'status': 'allowed', 'used_percent': 45.0,
                              'resets_at': RESET_7D_ISO},
            },
        })
        self.assertEqual(store.get('claude'), {
            'read_at': NOW_ISO,
            'windows': turn['quota']['windows'],
        })
        # Quota group 'claude' is remembered unavailable until the rejected window's resetsAt.
        (group_entry,) = memory.group_entries()
        self.assertEqual(group_entry[0], 'claude')
        self.assertEqual(group_entry[1]['until'], RESET_5H_ISO)
        self.assertIn('five_hour', group_entry[1]['reason'])

        # Case 2: non-zero exit with rate_limit_event and no result event.
        cli2 = FakeClaudeCLI((1, EXHAUSTED_NO_RESULT, 'rate limit reached'))
        runner = agents.AgentRunner(self.root / 'logs2', 10, run=cli2, clock=Clock(NOW))
        with self.assertRaises(agents.ModelUnavailable) as ctx:
            runner.run(CFG.agent('claude'), 'review', 'p', 'review', str(self.root), 'pr-1')
        self.assertEqual(ctx.exception.kind, unavailability.QUOTA)
        self.assertEqual(ctx.exception.resets_at, RESET_7D)
        self.assertEqual(runner.last_quota['windows']['seven_day'],
                         {'status': 'rejected', 'used_percent': 100.0, 'resets_at': RESET_7D_ISO})

        # Case 3: safety refusal still prevails over an exhausted rate_limit_event (#777).
        refused_out = stream_json(
            rate_limit_event({'utilization': 1.0, 'resetsAt': RESET_5H, 'status': 'rejected'}),
            claude_result(structured_output=None, is_error=True, subtype='error',
                          result='This content was flagged for possible cybersecurity risk.'),
        )
        runner3 = agents.AgentRunner(self.root / 'logs3', 10,
                                     run=FakeClaudeCLI((0, refused_out, '')), clock=Clock(NOW))
        with self.assertRaises(agents.ContentRefused):
            runner3.run(CFG.agent('claude'), 'review', 'p', 'review', str(self.root), 'pr-1')

        # Case 4: explicit HTTP 400 request error never counts as unavailability (#443).
        bad_req = stream_json(
            rate_limit_event({'utilization': 1.0, 'resetsAt': RESET_5H, 'status': 'rejected'}),
            claude_result(structured_output=None, is_error=True, subtype='error',
                          result='INVALID_ARGUMENT (code 400)'),
        )
        runner4 = agents.AgentRunner(self.root / 'logs4', 10,
                                     run=FakeClaudeCLI((0, bad_req, '')), clock=Clock(NOW))
        with self.assertRaises(agents.EnvelopeError) as ctx4:
            runner4.run(CFG.agent('claude'), 'review', 'p', 'review', str(self.root), 'pr-1')
        self.assertNotIsInstance(ctx4.exception, agents.ModelUnavailable)

        # Case 5: a successful turn with valid structured_output never fails even if a window
        # reports rejected; it still records the quota reading.
        ok_rejected = stream_json(
            rate_limit_event({'utilization': 1.0, 'resetsAt': RESET_5H, 'status': 'rejected'}),
            claude_result(structured_output=raw_review()),
        )
        runner5 = agents.AgentRunner(self.root / 'logs5', 10,
                                     run=FakeClaudeCLI((0, ok_rejected, '')), clock=Clock(NOW))
        self.assertEqual(
            runner5.run(CFG.agent('claude'), 'review', 'p', 'review', str(self.root), 'pr-1'),
            raw_review(),
        )
        self.assertEqual(runner5.last_quota['windows']['five_hour']['status'], 'rejected')

    def test_turn_without_quota_and_malformed_events_do_not_fail_or_invent_values(self):
        # Turn without any rate_limit_event: succeeds, quota absent from ledger and state.
        cli = FakeClaudeCLI((0, SUCCESS_NO_QUOTA, ''))
        actions, gh, _, store, runner = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        self.assertIsNone(runner.last_quota)
        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'success')
        self.assertNotIn('quota', turn)
        self.assertIsNone(store.get('claude'))
        self.assertFalse((self.root / 'state' / quota.FILE).exists())

        # Malformed rate_limit_event variants never fail the turn and leave quota absent.
        malformed_cases = {
            'truncated json line': '{"type": "rate_limit_event", "unifiedWindows": {\n'
                                   + json.dumps(claude_result(structured_output=raw_review())),
            'missing unifiedWindows': stream_json(
                {'type': 'rate_limit_event'}, claude_result(structured_output=raw_review())),
            'non-dict unifiedWindows': stream_json(
                {'type': 'rate_limit_event', 'unifiedWindows': ['five_hour']},
                claude_result(structured_output=raw_review())),
            'unknown window only': stream_json(
                {'type': 'rate_limit_event', 'unifiedWindows': {'one_minute': {'utilization': 0.5}}},
                claude_result(structured_output=raw_review())),
            'all invalid fields': stream_json(
                rate_limit_event(
                    {'utilization': True, 'resetsAt': 'not-a-date', 'status': 'has spaces /path'},
                    {'utilization': -0.5, 'resetsAt': 0, 'status': ''},
                ),
                claude_result(structured_output=raw_review()),
            ),
            'naive iso resetsAt and overflow epoch': stream_json(
                rate_limit_event(
                    {'utilization': float('nan'), 'resetsAt': '2027-01-15T11:00:00', 'status': 42},
                    {'utilization': 101, 'resetsAt': 1e20},
                ),
                claude_result(structured_output=raw_review()),
            ),
        }
        for name, stdout in malformed_cases.items():
            with self.subTest(name):
                runner_m = agents.AgentRunner(self.root / 'logs-m', 10,
                                              run=FakeClaudeCLI((0, stdout, '')), clock=Clock(NOW))
                self.assertEqual(
                    runner_m.run(CFG.agent('claude'), 'review', 'p', 'review',
                                 str(self.root), 'pr-1'),
                    raw_review(),
                )
                self.assertIsNone(runner_m.last_quota)

        # Partial window: only available fields are recorded (no invented percent or reset).
        partial = stream_json(
            rate_limit_event(
                {'status': 'allowed_warning', 'resetsAt': RESET_5H * 1000},  # ms epoch, no util
                {'utilization': 0},  # 0 is attested, not missing; no status or resetsAt
            ),
            claude_result(structured_output=raw_review()),
        )
        parsed = agents.claude_quota('claude', partial, read_at=NOW_ISO, group='claude')
        self.assertEqual(parsed, {
            'group': 'claude',
            'read_at': NOW_ISO,
            'windows': {
                'five_hour': {'status': 'allowed_warning', 'resets_at': RESET_5H_ISO},
                'seven_day': {'used_percent': 0.0},
            },
        })

        # An existing group state is preserved when a later turn reports no quota.
        store.record('claude', {'read_at': NOW_ISO,
                                'windows': {'five_hour': {'status': 'allowed', 'used_percent': 12.0}}})
        cli_later = FakeClaudeCLI((0, SUCCESS_NO_QUOTA, ''))
        self._run_review_tick(cli_later, clock=Clock(NOW + 60))
        self.assertEqual(store.get('claude')['read_at'], NOW_ISO)

    def test_unrepresentable_quota_values_do_not_fail_turn_and_preserve_valid_fields(self):
        # Overflowing integers (10**400 -> OverflowError in float/isfinite) and timezone shifts
        # past datetime.min/max (OverflowError in astimezone) must drop only the unrepresentable
        # field, keep valid sibling fields, return structured_output and still write the turn log.
        cases = {
            'utilization int overflow': (
                rate_limit_event(
                    {'utilization': 10**400, 'resetsAt': RESET_5H, 'status': 'allowed'},
                    {'utilization': 0.15, 'resetsAt': RESET_7D, 'status': 'allowed'},
                ),
                {
                    'five_hour': {'status': 'allowed', 'resets_at': RESET_5H_ISO},
                    'seven_day': {'status': 'allowed', 'used_percent': 15.0,
                                  'resets_at': RESET_7D_ISO},
                },
            ),
            'resetsAt int overflow': (
                rate_limit_event(
                    {'utilization': 0.42, 'resetsAt': 10**400, 'status': 'allowed'},
                ),
                {'five_hour': {'status': 'allowed', 'used_percent': 42.0}},
            ),
            'resetsAt float max overflow': (
                rate_limit_event(
                    {'utilization': 0.3, 'resetsAt': 10**308, 'status': 'allowed'},
                ),
                {'five_hour': {'status': 'allowed', 'used_percent': 30.0}},
            ),
            'resetsAt iso min astimezone overflow': (
                rate_limit_event(
                    {'utilization': 0.25, 'resetsAt': '0001-01-01T00:00:00+01:00',
                     'status': 'allowed'},
                ),
                {'five_hour': {'status': 'allowed', 'used_percent': 25.0}},
            ),
            'resetsAt iso max astimezone overflow': (
                rate_limit_event(
                    {'utilization': 0.5, 'resetsAt': '9999-12-31T23:59:59-01:00',
                     'status': 'allowed_warning'},
                ),
                {'five_hour': {'status': 'allowed_warning', 'used_percent': 50.0}},
            ),
            'only unrepresentable fields': (
                rate_limit_event(
                    {'utilization': -10**400, 'resetsAt': -10**400},
                    {'utilization': 10**400, 'resetsAt': '0001-01-01T00:00:00+01:00'},
                ),
                None,
            ),
        }
        for idx, (name, (event, expected_windows)) in enumerate(cases.items()):
            with self.subTest(name):
                log_dir = self.root / f'logs-overflow-{idx}'
                stdout = stream_json(event, claude_result(structured_output=raw_review()))
                runner = agents.AgentRunner(log_dir, 10, run=FakeClaudeCLI((0, stdout, '')),
                                            clock=Clock(NOW))
                result = runner.run(CFG.agent('claude'), 'review', 'p', 'review',
                                    str(self.root), 'pr-1')
                self.assertEqual(result, raw_review())
                logs = list(log_dir.glob('*.log'))
                self.assertEqual(len(logs), 1)
                if expected_windows is None:
                    self.assertIsNone(runner.last_quota)
                else:
                    self.assertEqual(runner.last_quota, {
                        'group': 'claude',
                        'read_at': NOW_ISO,
                        'windows': expected_windows,
                    })

        # Persisted quota-state.json with overflowing numbers also drops only invalid fields.
        state = self.root / 'overflow-store'
        state.mkdir()
        (state / quota.FILE).write_text(json.dumps({
            'version': quota.VERSION,
            'groups': {
                'claude': {
                    'read_at': NOW_ISO,
                    'windows': {
                        'five_hour': {
                            'status': 'allowed',
                            'used_percent': 10**400,
                            'resets_at': '0001-01-01T00:00:00+01:00',
                        },
                    },
                },
            },
        }), encoding='utf-8')
        store = quota.Store(state, clock=Clock(NOW))
        self.assertEqual(store.get('claude'), {
            'read_at': NOW_ISO,
            'windows': {'five_hour': {'status': 'allowed'}},
        })

    def test_quota_store_atomic_ordering_and_small_percent_roundtrip(self):
        state = self.root / 'store-state'
        store = quota.Store(state, clock=Clock(NOW))
        # Small percentage 0.5% (utilization=0.005) must round-trip as 0.5, never rescaled to 50.0.
        small = stream_json(
            rate_limit_event({'utilization': 0.005, 'resetsAt': RESET_5H, 'status': 'allowed'}),
            claude_result(structured_output=raw_review()),
        )
        reading = agents.claude_quota('claude', small, read_at=NOW_ISO, group='claude')
        self.assertEqual(reading['windows']['five_hour']['used_percent'], 0.5)
        store.record('claude', reading)
        self.assertEqual(store.get('claude')['windows']['five_hour']['used_percent'], 0.5)

        # A newer reading replaces the older one; an older reading never overwrites a newer one.
        newer_iso = unavailability.iso(NOW + 120)
        older_iso = unavailability.iso(NOW - 60)
        store.record('claude', {'read_at': newer_iso,
                                'windows': {'five_hour': {'status': 'allowed', 'used_percent': 8.0}}})
        self.assertEqual(store.get('claude')['read_at'], newer_iso)
        store.record('claude', {'read_at': older_iso,
                                'windows': {'five_hour': {'status': 'allowed', 'used_percent': 1.0}}})
        self.assertEqual(store.get('claude')['read_at'], newer_iso)
        self.assertEqual(store.get('claude')['windows']['five_hour']['used_percent'], 8.0)

        # Corrupt or unknown-version files count as empty.
        store.path.write_text('{broken', encoding='utf-8')
        self.assertEqual(store.groups(), {})
        store.path.write_text(json.dumps({'version': 99, 'groups': {}}), encoding='utf-8')
        self.assertEqual(store.entries(), [])

        # An OSError writing quota-state.json is logged and never fails the turn.
        cli = FakeClaudeCLI((0, SUCCESS_BOTH_WINDOWS, ''))
        with mock.patch.object(quota.Store, 'record', side_effect=OSError('disk full')):
            actions, gh, _, _, _ = self._run_review_tick(cli)
        self.assertEqual(actions, [Action('review', 100)])
        (turn,) = gh.records(100, 'turn')
        self.assertEqual(turn['outcome'], 'success')
        self.assertIn('quota', turn)

    def test_follow_and_interrupted_turn_diagnostics_preserved(self):
        # Claude transcript with stream-json event types alongside assistant/user tool calls.
        transcript = self.root / 'session.jsonl'
        records = [
            {'type': 'system', 'subtype': 'init'},
            {'type': 'rate_limit_event', 'unifiedWindows': {
                'five_hour': {'utilization': 0.2, 'resetsAt': RESET_5H, 'status': 'allowed'}}},
            {'type': 'assistant', 'timestamp': '2027-01-15T08:00:01Z', 'message': {'content': [
                {'type': 'text', 'text': 'Running tests'},
                {'type': 'tool_use', 'id': 'call-1', 'name': 'Bash',
                 'input': {'command': 'python3 -m unittest'}},
            ]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False},
        ]
        transcript.write_text('\n'.join(json.dumps(r) for r in records) + '\n', encoding='utf-8')
        buf = io.StringIO()
        follow.show(transcript.read_text(encoding='utf-8').splitlines(), buf)
        shown = buf.getvalue()
        self.assertIn('Running tests', shown)
        self.assertIn('Bash python3 -m unittest', shown)
        self.assertEqual(follow.pending_call(transcript), 'Bash python3 -m unittest')

        # Interrupted (timed out) Claude turn: partial stream-json output is saved in log and
        # redacted in tail, while last_quota stays None (nothing attested on incomplete turn).
        secret = 'sk-' + 'a1b2c3d4e5' * 3
        partial_out = stream_json(
            {'type': 'system', 'subtype': 'init'},
            rate_limit_event({'utilization': 0.3, 'resetsAt': RESET_5H, 'status': 'allowed'}),
            {'type': 'assistant', 'message': {'content': [
                {'type': 'text', 'text': f'reading /secret/path/file token={secret}'}]}},
        )

        def timeout_run(argv, **kw):
            raise subprocess.TimeoutExpired(argv, 1, output=partial_out, stderr='')

        runner = agents.AgentRunner(self.root / 'timeout-logs', 1, run=timeout_run,
                                    clock=Clock(NOW), env={})
        with self.assertRaises(agents.AgentError) as ctx:
            runner.run(CFG.agent('claude'), 'review', 'p', 'review', str(self.root), 'pr-1')
        self.assertTrue(ctx.exception.timed_out)
        self.assertIsNone(runner.last_quota)
        self.assertIsNone(runner.last_report)
        self.assertTrue(Path(ctx.exception.log).is_file())
        self.assertIn('rate_limit_event', Path(ctx.exception.log).read_text(encoding='utf-8'))
        self.assertNotIn(secret, ctx.exception.tail)
        self.assertNotIn('/secret/path', ctx.exception.tail)
        self.assertIn('[REDACTED]', ctx.exception.tail)

    def test_host_step_migration_section_documented(self):
        migrate = (Path(__file__).resolve().parent.parent / 'ops' / 'host' / 'migrate.md').read_text(
            encoding='utf-8')
        self.assertIn('## Lettura della quota di Claude Code dai turni (#1091)', migrate)
        section = migrate.split('## Lettura della quota di Claude Code dai turni (#1091)', 1)[1]
        section = section.split('\n## ', 1)[0]
        self.assertIn('senza avviare alcun turno dedicato', section)
        self.assertIn('manca ancora un campione reale di quota', section)
        self.assertIn('quota-state.json', section)


if __name__ == '__main__':
    unittest.main()
