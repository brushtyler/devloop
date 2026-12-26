"""devloop: the unavailability patterns read only the CLI's error messages, never the output of
the agent's commands, and a refusal of the provider's safety filter is named (#777)."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from devloop import agents, config, unavailability
from devloop.dispatcher import Dispatcher
from devloop.planning import Action, Snapshot
from helpers.devloop_fakes import FakeGH
from test_devloop import FakeWS, pr, raw_review
from test_devloop_fallback import DATA, FakeCLI, NEON, with_agent
from test_devloop_fallback_memory import Clock

CODEX_FALLBACK = 'gpt-6-fallback'
CFG = config.parse_config(with_agent('codex', fallback_models=[
    {'model': CODEX_FALLBACK, 'model_label': 'fallback'}]))
CODEX = CFG.agent('codex')
PRIMARY = CODEX.model
# What a reviewer's command read from a served project, as on the day of #777 (no text of the
# project): a delimited `429` inside the ``aggregated_output`` of a ``command_execution``.
PROJECT_TEXT = 'Il client riceve la risposta 429 già al quinto fallimento.\n'
# The refusal of codex's safety filter, as its CLI reported it (cut).
REFUSAL = ('This content was flagged for possible cybersecurity risk. If this seems wrong, try '
           'rephrasing your request.')
QUOTA = "You've hit your usage limit (429 Too Many Requests). Try again in 2 hours."


def events(*more):
    """codex's ``--json`` stdout: a thread, a turn, a command whose output quotes the project,
    then ``more``."""
    return '\n'.join(json.dumps(e) for e in (
        {'type': 'thread.started', 'thread_id': '0199a213-81c0-7800-8aa1-bbab2a035a53'},
        {'type': 'turn.started'},
        {'type': 'item.started', 'item': {'id': 'item_1', 'type': 'command_execution',
                                          'command': "bash -lc 'cat docs/client.md'",
                                          'aggregated_output': '', 'status': 'in_progress'}},
        {'type': 'item.completed', 'item': {'id': 'item_1', 'type': 'command_execution',
                                            'command': "bash -lc 'cat docs/client.md'",
                                            'aggregated_output': PROJECT_TEXT, 'exit_code': 0,
                                            'status': 'completed'}},
        *more)) + '\n'


def failed(message):
    """The end of a codex turn that failed with ``message``: an ``error`` and a
    ``turn.failed``."""
    return events({'type': 'error', 'message': message},
                  {'type': 'turn.failed', 'error': {'message': message}})


class FakeCodex:
    """``subprocess.run`` for codex: the primary model answers with ``reply``, a ``(returncode,
    stdout, stderr)`` triple without a final message; any other model with a valid review."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def __call__(self, argv, **kw):
        if argv[-1] == '--version':
            return SimpleNamespace(returncode=0, stdout='codex-cli 0.130.0', stderr='')
        model = argv[argv.index('-m') + 1]
        self.calls.append(model)
        if model == PRIMARY:
            code, out, err = self.reply
            return SimpleNamespace(returncode=code, stdout=out, stderr=err)
        Path(argv[argv.index('-o') + 1]).write_text(json.dumps(raw_review()), encoding='utf-8')
        return SimpleNamespace(returncode=0, stdout=events(), stderr='')


class FakeClaude:
    """``subprocess.run`` for claude: every turn answers with ``reply``, a ``(returncode,
    stdout, stderr)`` triple."""

    def __init__(self, reply):
        self.reply = reply

    def __call__(self, argv, **kw):
        if argv[-1] == '--version':
            return SimpleNamespace(returncode=0, stdout='2.1.0 (Claude Code)', stderr='')
        code, out, err = self.reply
        return SimpleNamespace(returncode=code, stdout=out, stderr=err)


class ErrorMessagesTests(unittest.TestCase):
    """What ``unavailable_reason`` and ``refusal_reason`` read of a failed turn."""

    def test_codex_keeps_only_its_error_events_and_stderr(self):
        text = agents.error_messages('codex', failed('stream disconnected') + 'not JSON 429\n',
                                     'warning: slow\n')
        self.assertEqual(text, 'stream disconnected\nstream disconnected\nwarning: slow\n')
        self.assertNotIn('429', text)
        self.assertEqual(agents.error_messages('codex', events(), ''), '')

    def test_claude_and_agy_keep_only_the_error_envelope_and_stderr(self):
        answer = json.dumps({'status': 'SUCCESS', 'response': PROJECT_TEXT})
        self.assertEqual(agents.error_messages('agy', answer, 'boom'), 'boom')
        error = json.dumps({'status': 'FAILED', 'response': 'Quota exceeded'})
        self.assertEqual(agents.error_messages('agy', error, ''),
                         'agy status FAILED: Quota exceeded')
        result = json.dumps({'is_error': False, 'result': PROJECT_TEXT})
        self.assertEqual(agents.error_messages('claude', result, ''), '')
        error = json.dumps({'is_error': True, 'subtype': 'error', 'result': 'API Error: 429'})
        self.assertEqual(agents.error_messages('claude', error, ''),
                         'claude reported an error: error: API Error: 429')

    def test_an_agy_answer_quoting_429_is_no_unavailability(self):
        answer = json.dumps({'status': 'SUCCESS', 'response': PROJECT_TEXT})
        cli = FakeCLI(gemini_4_neon_high=(1, answer, 'segmentation fault'))
        with tempfile.TemporaryDirectory() as tmp, self.assertRaises(agents.AgentError) as ctx:
            agents.AgentRunner(tmp, 10, run=cli).run(
                config.parse_config(DATA).agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')
        self.assertNotIsInstance(ctx.exception, agents.ModelUnavailable)
        self.assertEqual(cli.models(), [NEON])

    def test_a_refusal_in_an_error_envelope_is_cleaned_once(self):
        # agy and claude exit 0 with the refusal in the envelope: the provider's message, with
        # a path outside the working directory and a credential, reaches the escalation only
        # cleaned, and only once.
        secret = 'sk-' + '1234567890' * 3
        message = (f'This content was flagged for possible cybersecurity risk: '
                   f'/secret/dir/file token={secret}')
        cfg = config.parse_config(DATA)
        for kind, envelope, model in (
                ('agy', {'status': 'FAILED', 'response': message}, 'gemini_4_neon_high'),
                ('claude', {'is_error': True, 'subtype': 'error', 'result': message}, None)):
            with self.subTest(kind), tempfile.TemporaryDirectory() as tmp:
                reply = (0, json.dumps(envelope), '')
                run = FakeCLI(**{model: reply}) if kind == 'agy' else FakeClaude(reply)
                with self.assertRaises(agents.ContentRefused) as ctx:
                    agents.AgentRunner(tmp, 10, run=run).run(
                        cfg.agent(kind), 'review', 'p', 'review', tmp, 'pr-1')
                exc = ctx.exception
                for leak in (secret, '/secret/dir'):
                    self.assertNotIn(leak, exc.refusal)
                    self.assertNotIn(leak, str(exc))
                self.assertIn('[REDACTED]', exc.refusal)
                self.assertEqual(str(exc).count('content was flagged'), 1)
                self.assertEqual(str(exc), f'{kind} returned an error; the provider refused the '
                                           f'content of the turn: "{exc.refusal}"')


class CodexReviewTests(unittest.TestCase):
    """A codex review that fails, through the runner and the dispatcher, with the memory."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.memory = unavailability.Memory(self.root / 'state', clock=Clock())

    def tearDown(self):
        self.tmp.cleanup()

    def run_turn(self, reply):
        with self.assertRaises(agents.AgentError) as ctx:
            agents.AgentRunner(self.root / 'logs', 10, run=FakeCodex(reply), clock=Clock()).run(
                CODEX, 'review', 'p', 'review', str(self.root), 'pr-1')
        return ctx.exception

    def review(self, reply):
        """One review of a PR whose reviewer is codex, from a tick."""
        cli = FakeCodex(reply)
        self.gh = FakeGH()
        d = Dispatcher(CFG, self.gh, FakeWS(), agents.AgentRunner(
            self.root / 'logs', 10, run=cli, clock=Clock()), log=lambda _: None,
            memory=self.memory)
        p = pr()
        self.gh.labels[100] = set(p.labels)
        d.snapshot = lambda: Snapshot([p], [], [])
        self.assertEqual(d.tick(), [Action('review', 100)])
        return cli

    def test_429_only_in_a_command_output_is_no_unavailability(self):
        self.assertIn('429', events())
        exc = self.run_turn((1, failed('stream disconnected before completion'), ''))
        self.assertNotIsInstance(exc, agents.ModelUnavailable)
        self.assertEqual(str(exc), 'codex exited with 1')
        cli = self.review((1, failed('stream disconnected before completion'), ''))
        self.assertEqual(cli.calls, [PRIMARY])  # no fallback
        self.assertEqual(self.memory.entries(), [])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})

    def test_a_quota_error_of_codex_still_counts(self):
        for name, out in {'error event': events({'type': 'error', 'message': QUOTA}),
                          'turn.failed': events({'type': 'turn.failed',
                                                 'error': {'message': QUOTA}})}.items():
            with self.subTest(name):
                exc = self.run_turn((1, out, ''))
                self.assertIsInstance(exc, agents.ModelUnavailable)
                self.assertEqual(exc.kind, unavailability.QUOTA)
                self.assertEqual(exc.reason, f'`429` in "{QUOTA}"')
        # Same-group fallback is skipped on quota exhaustion; group `codex` is remembered.
        cli = self.review((1, failed(QUOTA), ''))
        self.assertEqual(cli.calls, [PRIMARY])
        (group_entry,) = self.memory.group_entries()
        self.assertEqual(group_entry[0], 'codex')
        self.assertIn(QUOTA, group_entry[1]['reason'])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})

    def test_a_refusal_of_the_safety_filter_is_named_and_not_remembered(self):
        # The output of #777, reduced: the refusal, with a 429 in the project's text and one
        # on stderr too; the refusal prevails over both.
        reply = (1, failed(REFUSAL), 'ERROR: 429 retry\n')
        exc = self.run_turn(reply)
        self.assertIsInstance(exc, agents.ContentRefused)
        self.assertNotIsInstance(exc, agents.ModelUnavailable)
        self.assertEqual(exc.refusal, REFUSAL)
        self.assertEqual(str(exc), f'codex exited with 1; the provider refused the content of '
                                   f'the turn: "{REFUSAL}"')
        cli = self.review(reply)
        self.assertEqual(cli.calls, [PRIMARY])  # no fallback
        self.assertEqual(self.memory.entries(), [])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        body = self.gh.comments[-1][1]
        self.assertIn('Il passo `review` è fallito: codex exited with 1; the provider refused '
                      f'the content of the turn: "{REFUSAL}".', body)
        self.assertIn('Il fornitore ha rifiutato il contenuto del turno', body)
        self.assertIn('**Classe:** `tool_failure`', body)  # no class of its own

    def test_refusal_patterns_are_configurable(self):
        self.assertEqual(CODEX.refusal_patterns, config.DEFAULT_REFUSAL_PATTERNS)
        self.assertIn('refusal_patterns', config.OVERLAY_KEYS['agents']['*'])
        cfg = config.parse_config(with_agent('codex', refusal_patterns=['rejected by policy']))
        agent = cfg.agent('codex')
        self.assertEqual(agent.refusal_patterns, ('rejected by policy',))
        self.assertIsNone(agents.refusal_reason(agent, REFUSAL))
        self.assertEqual(agents.refusal_reason(agent, 'Request rejected by policy.'),
                         'Request rejected by policy.')
        for bad in ([''], ['('], 'x'):
            with self.subTest(bad), self.assertRaises(config.ConfigError):
                config.parse_config(with_agent('codex', refusal_patterns=bad))


if __name__ == '__main__':
    unittest.main()
