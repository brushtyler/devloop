"""devloop: quota groups, quota vs single-model unavailability, cross-group fallbacks, reviewer
selection and startup warnings (ADR 0010, Q10-1, issue #1090)."""

import contextlib
import dataclasses
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli_main
from devloop import agents, config, markdown, policy, review, unavailability
from devloop.config import ConfigError
from devloop.dispatch_actions import Models
from devloop.dispatcher import Dispatcher
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH, FakeIdentities
from test_devloop import CFG, SHA1, SHA2, FakeRunner, FakeWS, finding, pr, raw_review
from test_devloop_fallback import (DATA, HYDROGEN, NEON, QUOTA, RETIRED, FakeCLI, with_agent)
from test_devloop_fallback_memory import FIXTURE, FIXTURE_RESET, T0, Clock
from test_devloop_implementer_app import RoleIdentities
from test_devloop_reviewer_provider import (OFF, QUORUM, SONNET, change, declared, parse,
                                            quorum_data, with_pool)

GPT_AGY = 'gpt-6-high'


class QuotaGroupConfigTests(unittest.TestCase):
    """ADR 0010, section 3.1: quota_group declaration, default table and validation."""

    def test_default_quota_groups_match_adr_table(self):
        cfg = devloop_project.load_by_role()
        self.assertEqual(config.quota_group_of(cfg.agent('claude-implementer')), 'claude')
        self.assertEqual(config.quota_group_of(cfg.agent('claude-reviewer')), 'claude')
        self.assertEqual(config.quota_group_of(cfg.agent('codex-reviewer')), 'codex')
        agy = cfg.agent('agy-reviewer')
        self.assertEqual([config.quota_group_of(m) for m in agy.chain()],
                         ['agy-gemini', 'agy-gemini'])
        # agy with name and effort apart (#768) resolves identically.
        split = config.parse_config(with_agent(
            'agy', model='gemini-4-neon', effort='high',
            fallback_models=[
                {'model': 'claude-sonnet-5-5', 'model_label': 'Claude', 'effort': 'high'},
                {'model': 'gpt-6', 'model_label': 'GPT 6', 'effort': 'high'},
                {'model': 'mystery-model-high', 'model_label': 'Mystery'},
            ]))
        self.assertEqual([config.quota_group_of(m) for m in split.agent('agy').chain()],
                         ['agy-gemini', 'agy-claude-gpt', 'agy-claude-gpt', ''])
        self.assertEqual(config.unknown_quota_group_models(split),
                         [('agy', 'mystery-model-high')])

    def test_declared_quota_group_on_agent_and_fallback_and_validation(self):
        cfg = config.parse_config(with_agent(
            'agy', quota_group='Custom-Primary',
            fallback_models=[
                {'model': HYDROGEN, 'model_label': 'Gemini 4 Hydrogen'},
                {'model': GPT_AGY, 'model_label': 'GPT 6', 'quota_group': 'Alt-Account'},
            ]))
        # Fallback never inherits the agent's quota_group: Hydrogen uses the default table.
        self.assertEqual([config.quota_group_of(m) for m in cfg.agent('agy').chain()],
                         ['custom-primary', 'agy-gemini', 'alt-account'])
        # Declaring quota_group does not change the review policy version.
        plain = config.parse_config(with_agent(
            'agy', fallback_models=[
                {'model': HYDROGEN, 'model_label': 'Gemini 4 Hydrogen'},
                {'model': GPT_AGY, 'model_label': 'GPT 6'},
            ]))
        self.assertEqual(cfg.review_policy.version(), plain.review_policy.version())
        self.assertIn('quota_group', config.OVERLAY_KEYS['agents']['*'])
        self.assertIn('quota_patterns', config.OVERLAY_KEYS['agents']['*'])
        for bad in ({'quota_group': ''}, {'quota_group': '   '}, {'quota_group': 1},
                    {'fallback_models': [{'model': HYDROGEN, 'model_label': 'H',
                                          'quota_group': ''}]},
                    {'fallback_models': [{'model': HYDROGEN, 'model_label': 'H',
                                          'quota_group': 2}]}):
            with self.subTest(bad), self.assertRaises(ConfigError):
                config.parse_config(with_agent('agy', **bad))

    def test_quota_patterns_validation_and_defaults(self):
        self.assertEqual(CFG.agent('agy').quota_patterns, config.DEFAULT_QUOTA_PATTERNS)
        self.assertEqual(config.DEFAULT_QUOTA_PATTERNS, ('RESOURCE_EXHAUSTED', 'quota', '429'))
        self.assertIn('404', config.DEFAULT_UNAVAILABLE_PATTERNS)
        cfg = config.parse_config(with_agent('agy', quota_patterns=['weekly limit']))
        self.assertEqual(cfg.agent('agy').quota_patterns, ('weekly limit',))
        for bad in ([''], ['('], ['(?i)quota'], 'quota'):
            with self.subTest(bad), self.assertRaises(ConfigError):
                config.parse_config(with_agent('agy', quota_patterns=bad))


class ClassificationTests(unittest.TestCase):
    """ADR 0010, section 3.2: quota exhaustion vs single-model unavailability."""

    def run_agy(self, reply, agent=None):
        cli = FakeCLI(gemini_4_neon_high=reply)
        with tempfile.TemporaryDirectory() as tmp:
            return agents.AgentRunner(tmp, 10, run=cli, clock=Clock()).run(
                agent or CFG.agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')

    def test_quota_vs_model_classification_and_precedences(self):
        for name, reply in (
                ('fixture', FIXTURE),
                ('quota text', (1, '', QUOTA)),
                ('429', (1, '', 'HTTP 429 Too Many Requests')),
                ('resets in only', (1, '', 'Rate limit reached. Resets in 10m.')),
                ('envelope quota', (0, json.dumps({'status': 'FAILED',
                                                   'response': 'Quota exceeded'}), ''))):
            with self.subTest(quota=name), self.assertRaises(agents.ModelUnavailable) as ctx:
                self.run_agy(reply)
            self.assertEqual(ctx.exception.kind, unavailability.QUOTA)

        for name, reply in (
                ('not available', (1, '', 'Model gemini-4-neon-high is not available')),
                ('invalid selection', (1, '', RETIRED['invalid model selection'])),
                ('unknown model', (1, '', RETIRED['not recognized as a known model'])),
                ('http 404', (1, '', 'HTTP 404 Not Found: model retired'))):
            with self.subTest(model=name), self.assertRaises(agents.ModelUnavailable) as ctx:
                self.run_agy(reply)
            self.assertEqual(ctx.exception.kind, unavailability.MODEL)

        # Exit code without quota pattern counts as single-model unavailability (safer default).
        by_code = dataclasses.replace(CFG.agent('agy'), unavailable_exit_codes=(75,))
        with self.assertRaises(agents.ModelUnavailable) as ctx:
            self.run_agy((75, '', 'try later'), by_code)
        self.assertEqual(ctx.exception.kind, unavailability.MODEL)

        # Custom quota_patterns separate quota from model unavailability.
        custom = config.parse_config(with_agent(
            'agy', unavailable_patterns=['weekly limit', 'retired'],
            quota_patterns=['weekly limit'])).agent('agy')
        with self.assertRaises(agents.ModelUnavailable) as ctx:
            self.run_agy((1, '', 'weekly limit reached'), custom)
        self.assertEqual(ctx.exception.kind, unavailability.QUOTA)
        with self.assertRaises(agents.ModelUnavailable) as ctx:
            self.run_agy((1, '', 'model retired'), custom)
        self.assertEqual(ctx.exception.kind, unavailability.MODEL)

        # Precedences preserved: 400 request error, provider refusal, valid structured result.
        with self.assertRaises(agents.AgentError) as ctx:
            self.run_agy((1, '', 'INVALID_ARGUMENT (code 400): quota field invalid'))
        self.assertNotIsInstance(ctx.exception, agents.ModelUnavailable)
        with self.assertRaises(agents.ContentRefused):
            self.run_agy((1, '', 'This content was flagged. HTTP 429'))
        valid = json.dumps({'status': 'SUCCESS', 'structured_output': raw_review()})
        self.assertEqual(self.run_agy((0, valid, QUOTA))['verdict'], 'approve')


class GroupMemoryPersistenceTests(unittest.TestCase):
    """ADR 0010, section 3.3: persistence, v1 compatibility, expiry and explicit reset."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'state'
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def memory(self):
        return unavailability.Memory(self.state, clock=self.clock)

    def test_group_state_persists_until_announced_reset_or_configured_wait_and_clears_on_recovery(self):
        # Announced reset (Resets in ...): survives restart until T0 + FIXTURE_RESET.
        cli = FakeCLI(gemini_4_neon_high=FIXTURE)
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(CFG, FakeGH(), FakeWS(), runner, log=lambda _: None, memory=self.memory())
        with self.assertRaises(agents.ModelsUnavailable):
            d._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        until = unavailability.iso(T0 + FIXTURE_RESET)
        raw = json.loads((self.state / unavailability.FILE).read_text())
        self.assertEqual(raw['version'], unavailability.VERSION)
        self.assertEqual(raw['groups']['agy-gemini']['until'], until)
        self.assertEqual(raw['models'], {})
        (line,) = unavailability.describe(self.state, now=T0 + 10)
        self.assertIn(f'quota group agy-gemini unavailable until {until}', line)

        # At reset, the model runs again and forgets the group (file removed).
        self.clock.now = T0 + FIXTURE_RESET
        cli = FakeCLI()
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(CFG, FakeGH(), FakeWS(), runner, log=lambda _: None, memory=self.memory())
        _, used = d._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(used.model, NEON)
        self.assertEqual(cli.models(), [NEON])
        self.assertFalse((self.state / unavailability.FILE).exists())

        # Without announced reset: lasts fallback_memory_seconds.
        cfg = config.parse_config(with_agent('agy', fallback_memory_seconds=900))
        cli = FakeCLI(gemini_4_neon_high=(1, '', QUOTA))
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(cfg, FakeGH(), FakeWS(), runner, log=lambda _: None, memory=self.memory())
        with self.assertRaises(agents.ModelsUnavailable):
            d._turn(Models(cfg.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(self.memory().active_group('agy-gemini')['until'],
                         unavailability.iso(T0 + FIXTURE_RESET + 900))
        self.clock.now = T0 + FIXTURE_RESET + 900
        self.assertIsNone(self.memory().active_group('agy-gemini'))

    def test_reads_v1_records_and_migrates_legacy_keys_alongside_groups(self):
        self.state.mkdir(parents=True)
        v1 = {
            'agy': {NEON: {'since': unavailability.iso(T0),
                           'until': unavailability.iso(T0 + 3600),
                           'reason': 'retired'}},
            'claude': {'claude-opus-5-5': {'since': unavailability.iso(T0),
                                           'until': unavailability.iso(T0 + 1800),
                                           'reason': 'old'}},
        }
        (self.state / unavailability.FILE).write_text(json.dumps(v1), encoding='utf-8')
        mem = self.memory()
        self.assertEqual(mem.active('agy', NEON)['reason'], 'retired')
        self.assertEqual(mem.group_entries(), [])
        # Adding a group preserves the v1 model records and upgrades the file to v2.
        mem.record_group('agy-gemini', 'quota', T0 + 7200)
        self.assertEqual(mem.active('agy', NEON)['reason'], 'retired')
        self.assertEqual(mem.active_group('agy-gemini')['reason'], 'quota')
        # Role-key migration moves legacy model records and keeps groups intact.
        by_role = devloop_project.load_by_role()
        moved = mem.migrate(by_role.agents)
        self.assertEqual(moved, [('agy', ['agy-reviewer']),
                                 ('claude', ['claude-implementer', 'claude-reviewer'])])
        self.assertEqual(mem.active('agy-reviewer', NEON)['reason'], 'retired')
        self.assertEqual(mem.active_group('agy-gemini')['reason'], 'quota')

    def test_explicit_reset_by_agent_and_by_group(self):
        devloop_project.as_default(self)

        def run_main(root, *argv):
            out = io.StringIO()
            with mock.patch.object(cli_main, 'main_checkout', return_value=root), \
                    contextlib.redirect_stdout(out):
                cli_main.main(list(argv))
            return out.getvalue()

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = root / CFG.state_dir
            mem = unavailability.Memory(state)
            far = mem.now() + 86400
            mem.record('agy-reviewer', NEON, 'retired', far)
            mem.record_group('agy-gemini', 'quota', far)
            mem.record_group('codex', 'quota', far)
            # Resetting an agent forgets both its per-model records and its chain's quota groups.
            out = run_main(root, 'fallback', 'reset', 'agy-reviewer')
            self.assertIn(f'agy-reviewer: forgot the unavailability of {NEON} and quota groups '
                          'agy-gemini', out)
            mem = unavailability.Memory(state)
            self.assertIsNone(mem.active('agy-reviewer', NEON))
            self.assertIsNone(mem.active_group('agy-gemini'))
            self.assertIsNotNone(mem.active_group('codex'))

            # Resetting a group by name forgets only that group, leaving per-model records intact.
            mem.record('agy-reviewer', NEON, 'retired', far)
            mem.record_group('agy-gemini', 'quota', far)
            out = run_main(root, 'fallback', 'reset', '--group', 'agy-gemini')
            self.assertIn('quota group agy-gemini: forgot its unavailability', out)
            mem = unavailability.Memory(state)
            self.assertIsNone(mem.active_group('agy-gemini'))
            self.assertIsNotNone(mem.active('agy-reviewer', NEON))
            out = run_main(root, 'fallback', 'reset', '--group', 'agy-gemini')
            self.assertIn('quota group agy-gemini: not remembered unavailable', out)

            for bad in (('fallback', 'reset'),
                        ('fallback', 'reset', 'agy-reviewer', '--group', 'agy-gemini'),
                        ('fallback', 'reset', '--group', 'no-such-group')):
                with self.subTest(bad), self.assertRaises(SystemExit):
                    run_main(root, *bad)


class SharedQuotaAndFallbackTests(unittest.TestCase):
    """ADR 0010, section 3.3: shared block across models/agents vs retired model recovery."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'state'
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def memory(self):
        return unavailability.Memory(self.state, clock=self.clock)

    def test_quota_exhaustion_skips_same_group_fallbacks_and_uses_other_group_or_fails_fast(self):
        # 1. Both Neon and Hydrogen are in agy-gemini: quota on Neon skips Hydrogen (0 CLI calls).
        cli = FakeCLI(gemini_4_neon_high=FIXTURE)
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        logs = []
        d = Dispatcher(CFG, FakeGH(), FakeWS(), runner, log=logs.append, memory=self.memory())
        with self.assertRaises(agents.ModelsUnavailable) as ctx:
            d._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(cli.models(), [NEON])
        self.assertIn('quota group `agy-gemini`', ctx.exception.tried[1][1])
        # Even without persisted Memory, same-group fallbacks are skipped in the same action.
        cli2 = FakeCLI(gemini_4_neon_high=FIXTURE)
        runner2 = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli2, clock=self.clock)
        d_no_mem = Dispatcher(CFG, FakeGH(), FakeWS(), runner2, log=lambda _: None)
        with self.assertRaises(agents.ModelsUnavailable):
            d_no_mem._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(cli2.models(), [NEON])

        # 2. Chain: Neon (agy-gemini) -> Hydrogen (agy-gemini) -> GPT (agy-claude-gpt).
        # Quota on Neon skips Hydrogen and runs GPT without wasting an attempt on Hydrogen.
        self.state = Path(self.tmp.name) / 'state2'
        cfg = config.parse_config(with_agent('agy', fallback_models=[
            {'model': HYDROGEN, 'model_label': 'Gemini 4 Hydrogen'},
            {'model': GPT_AGY, 'model_label': 'GPT 6'},
        ]))
        cli3 = FakeCLI(gemini_4_neon_high=FIXTURE)
        runner3 = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli3, clock=self.clock)
        d3 = Dispatcher(cfg, FakeGH(), FakeWS(), runner3, log=lambda _: None,
                        memory=self.memory())
        _, used = d3._turn(Models(cfg.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(cli3.models(), [NEON, GPT_AGY])
        self.assertEqual(used.model, GPT_AGY)
        self.assertEqual([s[0] for s in used.skipped], [HYDROGEN])

    def test_shared_quota_across_agent_keys_without_fallbacks_and_separate_account_override(self):
        cfg = QUORUM
        # claude-implementer has no fallback_models, shares group `claude` with claude-reviewer.
        self.assertEqual(cfg.agent('claude-implementer').fallback_models, ())
        self.assertEqual(cfg.agent('claude-reviewer').fallback_models, ())
        quota_exc = agents.ModelUnavailable('claude exited with 1', reason='`429` in "HTTP 429"',
                                            resets_at=T0 + 3600, kind=unavailability.QUOTA)
        d = Dispatcher(cfg, FakeGH(), FakeWS(), FakeRunner(quota_exc), log=lambda _: None,
                       memory=self.memory())
        with self.assertRaises(agents.ModelUnavailable):
            d._turn(Models(cfg.agent('claude-implementer')), 'write', 'p', 'implement', '/wt', 'x')
        self.assertEqual(self.memory().active_group('claude')['until'],
                         unavailability.iso(T0 + 3600))
        # Next turn of claude-reviewer runs no CLI at all while group `claude` is exhausted.
        runner = FakeRunner(raw_review())
        d2 = Dispatcher(cfg, FakeGH(), FakeWS(), runner, log=lambda _: None, memory=self.memory())
        with self.assertRaises(agents.ModelsUnavailable) as ctx:
            d2._turn(Models(cfg.agent('claude-reviewer')), 'review', 'p', 'review', '/wt', 'x')
        self.assertEqual(runner.calls, [])
        self.assertIn('quota group `claude`', ctx.exception.tried[0][1])

        # A key that declares a different quota_group (separate account) is unaffected.
        other_account = parse(quorum_data({
            'claude-reviewer': declared('claude', app='claude', model=SONNET,
                                        model_label='Claude Sonnet 5.5',
                                        quota_group='claude-secondary'),
        }))
        runner3 = FakeRunner(raw_review())
        d3 = Dispatcher(other_account, FakeGH(), FakeWS(), runner3, log=lambda _: None,
                        memory=self.memory())
        _, used = d3._turn(Models(other_account.agent('claude-reviewer')), 'review', 'p', 'review',
                           '/wt', 'x')
        self.assertEqual(used.model, SONNET)
        self.assertEqual(len(runner3.calls), 1)

        # After reset, claude-reviewer runs again and clears the group.
        self.clock.now = T0 + 3600
        runner4 = FakeRunner(raw_review())
        d4 = Dispatcher(cfg, FakeGH(), FakeWS(), runner4, log=lambda _: None, memory=self.memory())
        _, used = d4._turn(Models(cfg.agent('claude-reviewer')), 'review', 'p', 'review', '/wt',
                           'x')
        self.assertEqual(used.model, SONNET)
        self.assertIsNone(self.memory().active_group('claude'))

    def test_retired_model_still_uses_same_group_fallback_and_recovers_after_reset(self):
        cli = FakeCLI(gemini_4_neon_high=(1, '', RETIRED['not recognized as a known model']))
        runner = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli, clock=self.clock)
        d = Dispatcher(CFG, FakeGH(), FakeWS(), runner, log=lambda _: None, memory=self.memory())
        _, used = d._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(cli.models(), [NEON, HYDROGEN])
        self.assertEqual(used.model, HYDROGEN)
        # Only the retired model is remembered, NEVER the shared quota group.
        self.assertIsNotNone(self.memory().active('agy', NEON))
        self.assertIsNone(self.memory().active_group('agy-gemini'))
        # Next turn skips only Neon and runs Hydrogen directly.
        self.clock.now = T0 + 60
        cli2 = FakeCLI()
        runner2 = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli2, clock=self.clock)
        d2 = Dispatcher(CFG, FakeGH(), FakeWS(), runner2, log=lambda _: None, memory=self.memory())
        _, used2 = d2._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(cli2.models(), [HYDROGEN])
        self.assertEqual(used2.model, HYDROGEN)
        # After cooldown expires, Neon is tried again and forgotten on success.
        self.clock.now = T0 + 3600
        cli3 = FakeCLI()
        runner3 = agents.AgentRunner(Path(self.tmp.name) / 'logs', 10, run=cli3, clock=self.clock)
        d3 = Dispatcher(CFG, FakeGH(), FakeWS(), runner3, log=lambda _: None, memory=self.memory())
        _, used3 = d3._turn(Models(CFG.agent('agy')), 'review', 'p', 'review', self.tmp.name, 'x')
        self.assertEqual(cli3.models(), [NEON])
        self.assertEqual(used3.model, NEON)
        self.assertIsNone(self.memory().active('agy', NEON))

    def test_concurrent_success_does_not_clear_active_quota_group_block(self):
        # Overlapping turns sharing quota group `claude` on a fixed clock:
        # 1. claude-implementer starts and stays in flight;
        # 2. claude-reviewer hits quota exhaustion until T0 + 3600;
        # 3. claude-implementer finishes with success — the active group block must stay;
        # 4. a third turn on claude-reviewer before reset runs no CLI;
        # 5. after reset, claude-reviewer runs and clears the expired record.
        cfg = QUORUM
        memory = self.memory()
        invoked = []
        started = threading.Event()
        proceed = threading.Event()
        quota_exc = agents.ModelUnavailable(
            'claude exited with 1', reason='`429` in "HTTP 429"',
            resets_at=T0 + 3600, kind=unavailability.QUOTA)

        class OverlappingRunner:
            def __init__(self, reply):
                self.reply = reply

            def run(self, agent, *args, **kwargs):
                invoked.append(agent.key)
                if agent.key == 'claude-implementer':
                    started.set()
                    assert proceed.wait(timeout=5)
                if isinstance(self.reply, Exception):
                    raise self.reply
                return self.reply

        d_impl = Dispatcher(cfg, FakeGH(), FakeWS(), OverlappingRunner({'status': 'ok'}),
                            log=lambda _: None, memory=memory)
        d_rev = Dispatcher(cfg, FakeGH(), FakeWS(), OverlappingRunner(quota_exc),
                           log=lambda _: None, memory=memory)
        errors = []

        def run_impl():
            try:
                d_impl._turn(Models(cfg.agent('claude-implementer')), 'write', 'p', 'implement',
                             '/wt', 'x')
            except BaseException as exc:
                errors.append(exc)

        thread = threading.Thread(target=run_impl)
        thread.start()
        self.assertTrue(started.wait(timeout=5))
        with self.assertRaises(agents.ModelUnavailable):
            d_rev._turn(Models(cfg.agent('claude-reviewer')), 'review', 'p', 'review', '/wt', 'x')
        self.assertEqual(memory.active_group('claude')['until'], unavailability.iso(T0 + 3600))
        proceed.set()
        thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

        # The active quota block survives the concurrent success.
        self.assertEqual(memory.active_group('claude')['until'], unavailability.iso(T0 + 3600))
        d_third = Dispatcher(cfg, FakeGH(), FakeWS(), OverlappingRunner(raw_review()),
                             log=lambda _: None, memory=memory)
        with self.assertRaises(agents.ModelsUnavailable):
            d_third._turn(Models(cfg.agent('claude-reviewer')), 'review', 'p', 'review', '/wt',
                          'x')
        self.assertEqual(invoked, ['claude-implementer', 'claude-reviewer'])

        # Once the reset arrives, the next turn runs and clears the expired record.
        self.clock.now = T0 + 3600
        d_after = Dispatcher(cfg, FakeGH(), FakeWS(), OverlappingRunner(raw_review()),
                             log=lambda _: None, memory=memory)
        _, used = d_after._turn(Models(cfg.agent('claude-reviewer')), 'review', 'p', 'review',
                                '/wt', 'x')
        self.assertEqual(used.model, SONNET)
        self.assertEqual(invoked, ['claude-implementer', 'claude-reviewer', 'claude-reviewer'])
        self.assertIsNone(memory.active_group('claude'))
        self.assertFalse((self.state / unavailability.FILE).exists())


class ReviewerSelectionTests(unittest.TestCase):
    """ADR 0010, section 3.3 and section 6.9: reviewer selection at new rounds for every setup."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.clock = Clock()

    def tearDown(self):
        self.tmp.cleanup()

    def memory(self):
        return unavailability.Memory(self.tmp.name, clock=self.clock)

    def make(self, cfg, memory=None):
        self.logs = []
        gh = FakeGH()
        return Dispatcher(cfg, gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          identities=RoleIdentities(gh), memory=memory)

    def round_of(self, d, made, level, reviewers, verdicts, round_no=1):
        receipt = dict(d._receipt(made), level=level, reviewers=list(reviewers),
                       profiles=[d._profile(k, 'review') for k in reviewers])
        records = []
        for key, verdict in zip(reviewers, verdicts):
            raw = (raw_review('request_changes', blocking=[finding()]) if verdict == 'changes'
                   else raw_review())
            record = review.normalize_review(raw, previous_open=[], round_no=round_no,
                                             max_rounds=3, head_sha=SHA1, ci='pass', reviewer=key)
            record['receipt'] = receipt
            records.append(record)
        return records

    def test_new_round_skips_quota_exhausted_reviewer_without_provider_quorum_and_restores_after_reset(self):
        # provider_quorum is OFF, level 1: pool has codex-reviewer (no fallbacks) and agy-reviewer.
        mem = self.memory()
        mem.record_group('codex', 'quota', T0 + 3600)
        d = self.make(OFF, memory=mem)
        made = change(OFF, reviewer='codex-reviewer')
        # A new round skips codex-reviewer (group exhausted) and picks agy-reviewer.
        self.assertEqual(d._select(made, 1, fresh=True), (['agy-reviewer'], ''))
        receipt = dict(d._receipt(made), level=1, reviewers=['codex-reviewer'],
                       profiles=[d._profile('codex-reviewer', 'review')])
        fresh = d._fresh_receipt(made, receipt)
        self.assertEqual(fresh['reviewers'], ['agy-reviewer'])
        self.assertEqual(fresh['profiles'], [d._profile('agy-reviewer', 'review')])

        # Promotion of a round approved by agy-reviewer keeps agy-reviewer even after codex resets.
        approved = change(OFF, reviewer='codex-reviewer',
                          reviews=self.round_of(d, made, 1, ['agy-reviewer'], ['approve']))
        self.clock.now = T0 + 3600
        self.assertEqual(d._select(approved, 1, fresh=False), (['agy-reviewer'], ''))
        # A new round after reset returns to codex-reviewer.
        self.assertEqual(d._select(approved, 1, fresh=True), (['codex-reviewer'], ''))

        # Never replaced in the middle of a round (level 2 without provider_quorum, 3 eligible).
        third_agent = {k: v for k, v in declared(
            'agy', model='gpt-6-high', model_label='GPT 6', provider='openai',
            fallback_models=[], quota_group='third-group').items() if k != 'app'}
        cfg3 = parse(quorum_data(
            {'alt': third_agent},
            quorum=False,
            reviewers=['codex-reviewer', 'agy-reviewer', 'alt']))
        mem2 = self.memory()
        mem2.record_group('agy-gemini', 'quota', T0 + 7200)
        d3 = self.make(cfg3, memory=mem2)
        base_pr = change(cfg3)
        # New round skips agy-reviewer and picks alt.
        self.assertEqual(d3._select(base_pr, 2, fresh=True),
                         (['codex-reviewer', 'alt'], ''))
        # Open round that already started with codex + agy keeps them until it ends.
        mid = change(cfg3, reviews=self.round_of(
            d3, base_pr, 2, ['codex-reviewer', 'agy-reviewer'], ['approve'])[:1])
        self.assertEqual(d3._select(mid, 2, fresh=False), (['codex-reviewer', 'agy-reviewer'], ''))

    def test_new_round_respects_provider_quorum_independence_roles_and_open_findings(self):
        # 1. With provider_quorum ON: claude-implementer hits quota -> claude-reviewer skipped;
        # agy-reviewer (both models in agy-gemini) hits quota -> claude-reviewer takes its place.
        mem = self.memory()
        mem.record_group('agy-gemini', 'quota', T0 + 3600)
        d = self.make(QUORUM, memory=mem)
        self.assertEqual(d._select(change(), 2, fresh=True),
                         (['codex-reviewer', 'claude-reviewer'], ''))

        # 2. codex-reviewer (no fallbacks) hits quota: with agy-reviewer available, quorum holds
        # with agy-reviewer + claude-reviewer (foreign provider google).
        mem2 = unavailability.Memory(Path(self.tmp.name) / 'm2', clock=self.clock)
        mem2.record_group('codex', 'quota', T0 + 3600)
        d2 = self.make(QUORUM, memory=mem2)
        self.assertEqual(d2._select(change(), 2, fresh=True),
                         (['agy-reviewer', 'claude-reviewer'], ''))

        # 3. If skipping the unavailable reviewer would break provider quorum, it is kept.
        only_codex_and_claude = with_pool(QUORUM, 'codex-reviewer', 'claude-reviewer')
        d3 = self.make(only_codex_and_claude, memory=mem2)
        self.assertEqual(d3._select(change(only_codex_and_claude), 1, fresh=True),
                         (['codex-reviewer'], ''))

        # 4. Open findings: owner of an open finding is NEVER dropped even if its quota is out.
        owned = change(reviews=self.round_of(
            d, change(), 2, ['codex-reviewer', 'agy-reviewer'], ['approve', 'changes']))
        self.assertEqual(d._select(owned, 2, fresh=True),
                         (['codex-reviewer', 'agy-reviewer'], ''))
        # And if claude-reviewer replaced agy and opened a finding, it stays after agy resets.
        replaced_finding = change(reviews=self.round_of(
            d, change(), 2, ['codex-reviewer', 'claude-reviewer'], ['approve', 'changes']))
        self.clock.now = T0 + 3600
        self.assertEqual(d._select(replaced_finding, 2, fresh=True),
                         (['codex-reviewer', 'claude-reviewer'], ''))

        # 5. A reviewer with an available cross-group fallback is NOT considered unavailable.
        self.clock.now = T0
        agy_cross = declared('agy', app='agy')
        agy_cross['fallback_models'] = [
            {'model': HYDROGEN, 'model_label': 'Gemini 4 Hydrogen', 'provider': 'google'},
            {'model': GPT_AGY, 'model_label': 'GPT 6', 'provider': 'openai'},
        ]
        cfg_cross = parse(quorum_data({'agy-reviewer': agy_cross}))
        d_cross = self.make(cfg_cross, memory=mem)
        self.assertFalse(d_cross._unavailable_reviewer('agy-reviewer'))
        self.assertEqual(d_cross._select(change(cfg_cross), 2, fresh=True),
                         (['codex-reviewer', 'agy-reviewer'], ''))
        # Once BOTH groups of its chain are exhausted, it IS skipped.
        mem.record_group('agy-claude-gpt', 'quota', T0 + 3600)
        self.assertTrue(d_cross._unavailable_reviewer('agy-reviewer'))
        self.assertEqual(d_cross._select(change(cfg_cross), 2, fresh=True),
                         (['codex-reviewer', 'claude-reviewer'], ''))


class StartupWarningTests(unittest.TestCase):
    """ADR 0010, sections 3.1 and 3.3: startup warnings for same-group fallbacks and unknown
    models."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'state'
        self.state.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_warns_at_startup_when_all_fallbacks_share_the_primary_quota_group(self):
        cfg_it = dataclasses.replace(
            devloop_project.load_by_role(),
            run=config.RunPolicy(alert_issue=99),
            language='Italian')
        self.assertEqual(config.same_quota_group_fallbacks(cfg_it),
                         [('agy-reviewer', 'agy-gemini')])
        gh, logs = FakeGH(), []
        cli_main.quota_groups_warning(cfg_it, self.state, gh, out=logs.append)
        self.assertTrue(any('agy-reviewer' in line and 'agy-gemini' in line for line in logs),
                        logs)
        self.assertEqual(len(gh.comments), 1)
        number, body = gh.comments[0]
        self.assertEqual(number, 99)
        self.assertIn('le riserve di `agy-reviewer` non sono una riserva contro la quota', body)
        self.assertTrue((self.state / cli_main.QUOTA_GROUPS_ALERTED).exists())

        # Second start with same config: logs again, does not publish a duplicate comment.
        logs.clear()
        cli_main.quota_groups_warning(cfg_it, self.state, gh, out=logs.append)
        self.assertTrue(any('agy-reviewer' in line for line in logs))
        self.assertEqual(len(gh.comments), 1)

        # Adding a fallback in another quota group clears the warning and removes the marker file.
        agy = cfg_it.agent('agy-reviewer')
        fixed_agy = dataclasses.replace(agy, fallback_models=agy.fallback_models + (
            config.FallbackModel(GPT_AGY, 'GPT 6', 'high', provider='openai'),))
        fixed = dataclasses.replace(cfg_it, agents=dict(cfg_it.agents, **{'agy-reviewer': fixed_agy}))
        self.assertEqual(config.same_quota_group_fallbacks(fixed), [])
        logs.clear()
        cli_main.quota_groups_warning(fixed, self.state, gh, out=logs.append)
        self.assertEqual(logs, [])
        self.assertFalse((self.state / cli_main.QUOTA_GROUPS_ALERTED).exists())

        # English warning + regression publishes again.
        cfg_en = dataclasses.replace(cfg_it, language='English')
        cli_main.quota_groups_warning(cfg_en, self.state, gh, out=logs.append)
        self.assertEqual(len(gh.comments), 2)
        self.assertIn('the fallbacks of `agy-reviewer` are not a fallback against an exhausted '
                      'quota', gh.comments[1][1])

    def test_unknown_model_is_logged_and_not_flagged_as_same_group_and_errors_do_not_stop(self):
        cfg = config.parse_config(with_agent(
            'agy', model='mystery-one-high',
            fallback_models=[{'model': 'mystery-two-high', 'model_label': 'Mystery Two'}]))
        cfg = dataclasses.replace(cfg, run=config.RunPolicy(alert_issue=99))
        self.assertEqual(config.same_quota_group_fallbacks(cfg), [])
        gh, logs = FakeGH(), []
        cli_main.quota_groups_warning(cfg, self.state, gh, out=logs.append)
        self.assertEqual(gh.comments, [])
        self.assertTrue(any('mystery-one-high' in line and 'group of its own' in line
                            for line in logs), logs)
        self.assertTrue(any('mystery-two-high' in line and 'group of its own' in line
                            for line in logs), logs)

        # A comment failure is logged by class name only and does not raise.
        def boom(number, body):
            raise RuntimeError('secret_token')
        failing_cfg = dataclasses.replace(CFG, run=config.RunPolicy(alert_issue=99))
        logs.clear()
        cli_main.quota_groups_warning(failing_cfg, self.state, SimpleNamespace(comment=boom),
                                      out=logs.append)
        self.assertTrue(any('could not be published (RuntimeError)' in line for line in logs),
                        logs)
        self.assertFalse(any('secret_token' in line for line in logs))

        # Dry run of tick writes no alert.
        dispatcher = SimpleNamespace(
            gh=FakeGH(), tick=mock.Mock(return_value=[]),
            ws=SimpleNamespace(read_only=mock.Mock()))
        with mock.patch.object(cli_main, 'build', return_value=(failing_cfg, self.state,
                                                                dispatcher)), \
                mock.patch.object(cli_main, 'log'):
            cli_main.main(['tick', '--dry-run'])
        self.assertEqual(dispatcher.gh.comments, [])


if __name__ == '__main__':
    unittest.main()
