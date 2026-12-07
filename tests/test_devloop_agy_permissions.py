"""devloop: minimal per-turn permissions of headless agy, and its stops without output (#122)."""

import dataclasses
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from devloop import agents, config, markdown, policy, schema
from devloop.dispatch_conclave import ConclaveMixin
from devloop.dispatcher import Dispatcher
from devloop.planning import Action, Snapshot, plan
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import CFG, FakeRunner, FakeWS, norm, pr, raw_review
from test_devloop_fallback import NEON, DATA, HYDROGEN, QUOTA, FakeCLI, with_agent
from test_devloop_preflight import IssueGH, checked

JETSKI = ('jetski: no output produced — a tool required the "command" permission that headless '
          'mode cannot prompt for, so it was auto-denied.')
DEFAULT_RULES = ['command(python3 scripts/run-tests.py)', 'command(python3 -m unittest)',
                 'command(git status)', 'command(git diff)', 'command(git log)',
                 'command(git show)']


# agy without fallback models: a second denial escalates at once (#180, #319).
NO_FALLBACK = config.parse_config(with_agent('agy', fallback_models=None))


def settings(argv):
    return json.loads(argv[argv.index('--settings') + 1])


class AgyArgumentsTests(unittest.TestCase):
    def build(self, mode, agent=None):
        argv, _ = agents.build_command(agent or CFG.agent('agy'), mode, 'p',
                                       schema_file=schema.schema_path('review'), out_file='o')
        return argv

    def test_every_turn_gets_only_the_rules_of_its_mode(self):
        self.assertEqual(CFG.test_cmd, 'python3 scripts/run-tests.py')
        for mode in agents.MODES:
            with self.subTest(mode):
                argv = self.build(mode)
                self.assertEqual(argv.count('--settings'), 1)
                self.assertEqual(settings(argv), {'permissions': {'allow': DEFAULT_RULES}})
        agy = dataclasses.replace(CFG.agent('agy'), write_commands=('make check', 'git diff'),
                                  review_commands=('git log',))
        self.assertEqual(settings(self.build('write', agy))['permissions']['allow'],
                         ['command(make check)', 'command(git diff)'])
        self.assertEqual(settings(self.build('review', agy))['permissions']['allow'],
                         ['command(git log)'])
        # A fallback model runs with the same permissions.
        fallback = CFG.agent('agy').chain()[1]
        self.assertEqual(settings(self.build('review', fallback)),
                         {'permissions': {'allow': DEFAULT_RULES}})

    def test_agy_gets_no_effort_argument(self):
        # #763: agy's reasoning level is in the model name; agy rejected --effort for a model
        # (`--effort is not supported for model …`). Not for the primary, a fallback, a model
        # without a level in its name, nor a configured effort other than the name's.
        primary, fallback = CFG.agent('agy').chain()
        others = (dataclasses.replace(primary, effort='xhigh'),
                  dataclasses.replace(primary, model='claude-sonnet-5-5'))
        for agent in (primary, fallback, *others):
            for mode in agents.MODES:
                with self.subTest(model=agent.model, effort=agent.effort, mode=mode):
                    argv = self.build(mode, agent)
                    self.assertNotIn('--effort', argv)
                    self.assertFalse([a for a in argv if a.startswith('--effort')], argv)
                    self.assertEqual(argv[argv.index('--model') + 1], agent.model)
        # claude and codex still get the configured effort.
        claude, _ = agents.build_command(CFG.agent('claude'), 'review', 'p',
                                         schema_file=schema.schema_path('review'), out_file='o')
        self.assertEqual(claude[claude.index('--effort') + 1], CFG.agent('claude').effort)
        codex, _ = agents.build_command(CFG.agent('codex'), 'review', 'p',
                                        schema_file=schema.schema_path('review'), out_file='o')
        self.assertIn(f'model_reasoning_effort="{CFG.agent("codex").effort}"', codex)

    def test_the_effort_of_an_agy_turn_is_the_level_of_its_model_name(self):
        # #763: the level the model name ends with; without one, none (agy's own, unknown to
        # devloop), whatever the configured effort. The other CLIs: the configured effort.
        agy = CFG.agent('agy')
        cases = {(NEON, 'high'): 'high', (NEON, 'xhigh'): 'high',
                 ('gemini-4-neon-xhigh', 'high'): 'xhigh', ('Gemini-4-Neon-MAX', 'high'): 'max',
                 ('claude-sonnet-5-5', 'xhigh'): '', ('claude-sonnet-5-5', 'high'): '',
                 ('gemini-4-neon', 'max'): ''}
        for (model, effort), expected in cases.items():
            with self.subTest(model=model, effort=effort):
                agent = dataclasses.replace(agy, model=model, effort=effort)
                self.assertEqual(agents.turn_effort(agent), expected)
        self.assertEqual(agents.turn_effort(agy.chain()[1]), 'high')
        for key in ('claude', 'codex'):
            agent = dataclasses.replace(CFG.agent(key), model='gpt-6-high', effort='xhigh')
            self.assertEqual(agents.turn_effort(agent), 'xhigh')

    def test_no_global_permission_nor_bypass(self):
        for mode in agents.MODES:
            argv = self.build(mode)
            self.assertNotIn('--dangerously-skip-permissions', argv)
            rules = settings(argv)['permissions']['allow']
            self.assertEqual(list(settings(argv)), ['permissions'])
            self.assertEqual(list(settings(argv)['permissions']), ['allow'])
            for rule in rules:
                self.assertRegex(rule, r'^command\([^*():]+ [^*():]+\)$')
            for bare in ('*', 'python3', 'python', 'bash', 'sh', 'git'):
                self.assertNotIn(f'command({bare})', rules)
            self.assertNotIn('command(git add)', rules)
            self.assertNotIn('command(git commit)', rules)
        # The other CLIs keep their own permission arguments: claude's --settings only turns
        # its auto memory off (#438).
        for key in ('claude', 'codex'):
            argv, _ = agents.build_command(CFG.agent(key), 'review', 'p',
                                           schema_file=schema.schema_path('review'),
                                           out_file='o')
            given = [json.loads(argv[i + 1]) for i, a in enumerate(argv) if a == '--settings']
            self.assertEqual(given, [agents.CLAUDE_TURN_SETTINGS] if key == 'claude' else [])
            self.assertNotIn('permissions', agents.CLAUDE_TURN_SETTINGS)


def _table(base, over):
    """``base`` set over with ``over``, whose None values remove the key."""
    return {k: v for k, v in dict(base, **over).items() if v is not None}


def agy_reviewer(raw, **table):
    """``raw`` (``devloop_project.by_role``) with ``agy-reviewer`` set over with ``table``."""
    raw['agents'] = dict(raw['agents'],
                         **{'agy-reviewer': _table(raw['agents']['agy-reviewer'], table)})
    return raw


def two_agy(raw, implementer, reviewer):
    """``raw`` (``devloop_project.by_role``) with ``agy-implementer`` and ``agy-reviewer``, each
    the table of ``agy-reviewer`` without fallbacks set over with ``implementer`` and
    ``reviewer``."""
    base = dict(raw['agents']['agy-reviewer'], fallback_models=[])
    raw['agents'] = dict(raw['agents'],
                         **{'agy-implementer': _table(base, dict(implementer, app='implementer')),
                            'agy-reviewer': _table(base, reviewer)})
    return raw


# A model of agy whose id ends with no reasoning level.
PLAIN = 'gemini-pro-orchestrator'


class AgyModelLevelTests(unittest.TestCase):
    """#763, the operator's decision: agy takes its reasoning level in the model id, never
    with --effort, and devloop splits the id into the model's name and its level. The two forms
    of the configuration are one; the profiles, the checks and the policy version see
    ``(agy, gemini-4-neon, high)``; one model at two levels is one model for the findings-only
    reviewer, and two tuples for the other checks."""

    def profile(self, agent, identity='agy[bot]', mode='review'):
        return policy.agent_profile(agent, identity, mode)

    def test_the_id_and_the_name_with_its_effort_are_one_configuration(self):
        forms = {'id': {'model': NEON, 'effort': None},
                 'id and effort': {'model': NEON, 'effort': 'high'},
                 'name and effort': {'model': 'gemini-4-neon', 'effort': 'high'}}
        versions = set()
        runner = agents.AgentRunner(Path(tempfile.mkdtemp()), 60)
        for name, form in forms.items():
            with self.subTest(name):
                cfg = config.parse_config(agy_reviewer(devloop_project.by_role(), **form))
                agent = cfg.agent('agy-reviewer')
                self.assertEqual((agent.model, agent.effort), (NEON, 'high'))
                for mode in agents.MODES:
                    argv = agents.build_command(agent, mode, 'p', schema_file='s',
                                                out_file='o')[0]
                    self.assertEqual(argv[argv.index('--model') + 1], NEON)
                    self.assertFalse([a for a in argv if a.startswith('--effort')], argv)
                profile = self.profile(agent)
                self.assertEqual((profile['kind'], profile['model'], profile['effort']),
                                 ('agy', 'gemini-4-neon', 'high'))
                row = next(r for r in cfg.review_policy.reviewers if r[0] == 'agy-reviewer')
                self.assertEqual(row[2:5], ('agy', 'gemini-4-neon', 'high'))
                versions.add(cfg.review_policy.version())
                with mock.patch.object(runner, 'version', return_value='1.4.2'):
                    self.assertIn('**Reasoning Level:** High\n', runner.header(agent))
        self.assertEqual(len(versions), 1)

    def test_an_effort_other_than_the_level_of_the_id_stops_devloop(self):
        cases = {
            'agent': ({'model': NEON, 'effort': 'xhigh'},
                      r"agents\.agy-reviewer\.effort: 'xhigh' contradicts the level 'high' the "
                      r"model id 'gemini-4-neon-high' ends with"),
            'not a level': ({'model': 'gemini-4-neon', 'effort': 'turbo'},
                            r"agents\.agy-reviewer\.effort: 'turbo' is not a reasoning level"),
            'fallback': ({'fallback_models': [{'model': HYDROGEN, 'effort': 'max',
                                               'model_label': 'H'}]},
                         r"agents\.agy-reviewer\.fallback_models\[0\]\.effort: 'max' "
                         r"contradicts the level 'high'"),
        }
        for name, (table, message) in cases.items():
            with self.subTest(name), self.assertRaisesRegex(config.ConfigError, message):
                config.parse_config(agy_reviewer(devloop_project.by_role(), **table))

    def test_one_model_at_two_levels_is_one_model_and_two_tuples(self):
        # The implementer on gemini-4-neon-high, the reviewer on gemini-4-neon-medium, in
        # either form.
        for reviewer in ({'model': 'gemini-4-neon-medium', 'effort': None},
                         {'model': 'gemini-4-neon', 'effort': 'medium'}):
            with self.subTest(reviewer):
                cfg = config.parse_config(two_agy(devloop_project.by_role(),
                                                  {'model': NEON}, reviewer))
                implementer, agent = cfg.agent('agy-implementer'), cfg.agent('agy-reviewer')
                self.assertEqual(agent.model, 'gemini-4-neon-medium')
                author = self.profile(implementer, 'implementer[bot]', 'write')
                review = self.profile(agent)
                self.assertEqual((author['model'], author['effort']), ('gemini-4-neon', 'high'))
                self.assertEqual((review['model'], review['effort']),
                                 ('gemini-4-neon', 'medium'))
                self.assertTrue(policy.independent(review, author))
                self.assertFalse(policy.another_model(review, author))
                self.assertTrue(policy.distinct(review,
                                                self.profile(implementer, 'implementer[bot]')))
        # At one level, in the two forms: one tuple.
        cfg = config.parse_config(two_agy(devloop_project.by_role(), {'model': NEON},
                                          {'model': 'gemini-4-neon', 'effort': 'high'}))
        implementer = cfg.agent('agy-implementer')
        review = self.profile(cfg.agent('agy-reviewer'))
        self.assertFalse(policy.independent(
            review, self.profile(implementer, 'implementer[bot]', 'write')))
        self.assertFalse(policy.distinct(review, self.profile(implementer, 'implementer[bot]')))
        # Another model is another model.
        cfg = config.parse_config(two_agy(devloop_project.by_role(), {'model': NEON},
                                          {'model': HYDROGEN}))
        self.assertTrue(policy.another_model(
            self.profile(cfg.agent('agy-reviewer')),
            self.profile(cfg.agent('agy-implementer'), 'implementer[bot]', 'write')))

    def test_a_profile_recorded_before_763_is_read_as_one_after(self):
        # Before #763 a profile recorded agy's full id and the configured effort: read so, it is
        # the same model as one recorded after, with the name and the level apart.
        cfg = config.parse_config(two_agy(devloop_project.by_role(), {'model': HYDROGEN},
                                          {'model': NEON}))
        review = self.profile(cfg.agent('agy-reviewer'))
        author = dict(self.profile(cfg.agent('agy-implementer'), 'implementer[bot]', 'write'),
                      model=NEON, effort='high')
        self.assertFalse(policy.independent(review, author))
        self.assertFalse(policy.another_model(review, author))
        old = dict(review, identity='other[bot]', model=NEON, effort='high')
        self.assertFalse(policy.distinct(review, old))
        # At another level, the same model: independent, never another model.
        author = dict(author, model='gemini-4-neon-medium', effort='medium')
        self.assertTrue(policy.independent(review, author))
        self.assertFalse(policy.another_model(review, author))
        # Another model, recorded before #763, is another model.
        author = dict(author, model=HYDROGEN, effort='high')
        self.assertTrue(policy.another_model(review, author))
        # An id without a level: the effort once passed to agy is not known to differ from
        # agy's own level, which the profiles record as ''.
        cfg = config.parse_config(two_agy(devloop_project.by_role(), {'model': HYDROGEN},
                                          {'model': PLAIN}))
        review = self.profile(cfg.agent('agy-reviewer'))
        author = dict(author, model=PLAIN, effort='high')
        self.assertFalse(policy.independent(review, author))
        self.assertFalse(policy.distinct(review, dict(review, identity='other[bot]',
                                                      effort='high')))
        # The other CLIs compare their effort as before.
        base = {'identity': 'a[bot]', 'kind': 'codex', 'model': 'm', 'effort': '', 'args': []}
        self.assertTrue(policy.independent(base, dict(base, identity='b[bot]', effort='high')))

    def test_the_fallbacks_take_the_same_two_forms(self):
        raw = agy_reviewer(devloop_project.by_role(), model='gemini-4-neon', effort='xhigh',
                           fallback_models=[
                               {'model': HYDROGEN, 'model_label': 'H'},
                               {'model': 'gemini-4-helium', 'effort': 'max', 'model_label': 'He'},
                               {'model': PLAIN, 'model_label': 'O'}])
        cfg = config.parse_config(raw)
        chain = cfg.agent('agy-reviewer').chain()
        # The agent's effort is not a fallback's: an id without a level stays as it is.
        self.assertEqual([(a.model, a.effort) for a in chain],
                         [('gemini-4-neon-xhigh', 'xhigh'), (HYDROGEN, 'high'),
                          ('gemini-4-helium-max', 'max'), (PLAIN, '')])
        self.assertEqual([(p['model'], p['effort']) for p in map(self.profile, chain)],
                         [('gemini-4-neon', 'xhigh'), ('gemini-4-hydrogen', 'high'),
                          ('gemini-4-helium', 'max'), (PLAIN, '')])
        row = next(r for r in cfg.review_policy.reviewers if r[0] == 'agy-reviewer')
        self.assertEqual([tuple(f) for f in row[6]],
                         [('gemini-4-hydrogen', 'high'), ('gemini-4-helium', 'max'), (PLAIN, '')])
        # The default fallback in the form of its name and its effort: the same configuration.
        default = config.parse_config(devloop_project.by_role())
        named = config.parse_config(agy_reviewer(devloop_project.by_role(), fallback_models=[
            {'model': 'gemini-4-hydrogen', 'effort': 'high', 'model_label': 'Gemini 4 Hydrogen',
             'provider': 'google'}]))
        self.assertEqual(named.agent('agy-reviewer').fallback_models,
                         default.agent('agy-reviewer').fallback_models)
        self.assertEqual(named.review_policy.version(), default.review_policy.version())
        # Below high, in either form, stops devloop.
        for fallback in ({'model': 'gemini-4-hydrogen', 'effort': 'medium'},
                         {'model': 'gemini-4-hydrogen-medium'}):
            with self.subTest(fallback), self.assertRaises(config.ConfigError):
                config.parse_config(agy_reviewer(devloop_project.by_role(), fallback_models=[
                    dict(fallback, model_label='H')]))

    def test_an_id_without_a_level_keeps_its_name_at_a_level_not_known(self):
        cfg = config.parse_config(two_agy(devloop_project.by_role(), {'model': PLAIN},
                                          {'model': PLAIN}))
        implementer, reviewer = cfg.agent('agy-implementer'), cfg.agent('agy-reviewer')
        self.assertEqual([(a.model, a.effort) for a in (implementer, reviewer)],
                         [(PLAIN, ''), (PLAIN, '')])
        argv = agents.build_command(reviewer, 'review', 'p', schema_file='s', out_file='o')[0]
        self.assertEqual(argv[argv.index('--model') + 1], PLAIN)
        self.assertNotIn('--effort', argv)
        author = self.profile(implementer, 'implementer[bot]', 'write')
        review = self.profile(reviewer)
        self.assertTrue(policy.valid_profile(review))
        self.assertEqual((review['model'], review['effort']), (PLAIN, ''))
        self.assertFalse(policy.independent(review, author))
        self.assertFalse(policy.distinct(review, self.profile(implementer, 'implementer[bot]')))
        runner = agents.AgentRunner(Path(tempfile.mkdtemp()), 60)
        with mock.patch.object(runner, 'version', return_value='1.4.2'):
            # A configuration built otherwise still does not claim a level.
            for agent in (reviewer, dataclasses.replace(reviewer, effort='xhigh')):
                text = runner.header(agent)
                self.assertIn(f'**Reasoning Level:** {markdown.UNKNOWN}', text)
                self.assertNotIn('High', text)
        # With an effort, devloop composes the id: the Claude models of agy end with a level.
        cfg = config.parse_config(agy_reviewer(
            devloop_project.by_role(), model='claude-opus-5-5', effort='high', provider='anthropic',
            fallback_models=[]))
        agent = cfg.agent('agy-reviewer')
        self.assertEqual((agent.model, agent.effort), ('claude-opus-5-5-high', 'high'))
        self.assertEqual(self.profile(agent)['model'], 'claude-opus-5-5')

    def test_the_conclave_compares_the_name_and_the_level(self):
        raw = devloop_project.data()
        agy = _table(raw['agents']['agy'], {'effort': None})
        raw['agents'] = dict(raw['agents'], agy=dict(agy, model=NEON),
                             other=dict(agy, model='gemini-4-neon', effort='high'))
        raw['conclave'] = ['agy', 'other', 'codex']
        with self.assertRaisesRegex(config.ConfigError, r'conclave: the agents must differ'):
            config.parse_config(raw)
        raw['agents']['other'] = dict(raw['agents']['other'], effort='xhigh')
        self.assertEqual(config.parse_config(raw).conclave, ('agy', 'other', 'codex'))
        # The coordinator's substitute vote: an agy model by its name and its level too.
        for model, expected in ((NEON, ('gemini-4-neon', 'high')), (PLAIN, (PLAIN, ''))):
            actor = SimpleNamespace(kind='agy', model=model, provider='google')
            host = SimpleNamespace(cfg=SimpleNamespace(coordinator=actor))
            profile = ConclaveMixin._coordinator_profile(host, 'coordinator[bot]')
            self.assertEqual((profile['model'], profile['effort']), expected)


class AgyConfigTests(unittest.TestCase):
    def test_defaults_come_from_test_cmd(self):
        cfg = config.parse_config(dict(DATA, test_cmd='  make   check '))
        expected = ('make check', *config.AGY_DEFAULT_COMMANDS)
        self.assertEqual(cfg.agent('agy').review_commands, expected)
        self.assertEqual(cfg.agent('agy').write_commands, expected)
        self.assertEqual((cfg.agent('claude').review_commands, cfg.agent('codex').write_commands),
                         ((), ()))
        # A test_cmd already in the list is not repeated.
        cfg = config.parse_config(dict(DATA, test_cmd='python3 -m unittest'))
        self.assertEqual(cfg.agent('agy').review_commands, config.AGY_DEFAULT_COMMANDS)

    def test_lists_are_configurable_per_mode(self):
        cfg = config.parse_config(with_agent('agy', review_commands=['git diff'],
                                             write_commands=['git diff', 'make check']))
        self.assertEqual(cfg.agent('agy').review_commands, ('git diff',))
        self.assertEqual(cfg.agent('agy').write_commands, ('git diff', 'make check'))
        cfg = config.parse_config(with_agent('agy', review_commands=[]))
        self.assertEqual(cfg.agent('agy').review_commands, ())

    def test_global_or_unsafe_commands_are_refused(self):
        for value in ('*', 'python3', 'python3.12', 'bash', 'sh', 'env', 'git', '', '   ',
                      'python3:*', 'python3 *', 'command(*)', 'make test && rm -rf x',
                      'git diff; rm x', 'echo $HOME', 'python3 -c "x"', 'ls | sh',
                      'cat ~/.ssh/id_rsa'):
            for key in ('review_commands', 'write_commands'):
                with self.subTest(key=key, value=value), self.assertRaises(config.ConfigError):
                    config.parse_config(with_agent('agy', **{key: [value]}))
        # An interpreter, shell or git given by path is still bare.
        for value in ('/usr/bin/python3', '/bin/sh', '/bin/bash', '/usr/bin/env', '/usr/bin/git',
                      './python3', 'venv/bin/python', '.venv/bin/python3.12'):
            for key in ('review_commands', 'write_commands'):
                with self.subTest(key=key, value=value), self.assertRaises(config.ConfigError):
                    config.parse_config(with_agent('agy', **{key: [value]}))
        for test_cmd in ('python3', 'bash', 'make test && make lint', 'pytest -k "x"',
                         '/usr/bin/python3', '/bin/sh', 'venv/bin/python'):
            with self.subTest(test_cmd=test_cmd), self.assertRaises(config.ConfigError):
                config.parse_config(dict(DATA, test_cmd=test_cmd))
        # A path with arguments is a prefix like any other.
        cfg = config.parse_config(dict(DATA, test_cmd='/usr/bin/python3 scripts/run-tests.py'))
        self.assertEqual(cfg.agent('agy').review_commands[0],
                         '/usr/bin/python3 scripts/run-tests.py')
        # An explicit list does not need a usable test_cmd.
        config.parse_config(dict(with_agent('agy', review_commands=['git diff'],
                                            write_commands=['git diff']),
                                 test_cmd='make test && make lint'))

    def test_bypass_arguments_and_other_agents_are_refused(self):
        for key in ('write_args', 'review_args'):
            # --add-dir: agy reads the configuration of a workspace folder and of its parents
            # (advisory GHSA-3xpr-v9h8-27jh).
            for arg in ('--dangerously-skip-permissions', '--settings',
                        '--settings={"permissions": {"allow": ["command(*)"]}}', '--add-dir',
                        '--add-dir=../other'):
                with self.subTest(key=key, arg=arg), self.assertRaises(config.ConfigError):
                    config.parse_config(with_agent('agy', **{key: [arg]}))
        for key in ('claude', 'codex'):
            with self.subTest(key), self.assertRaises(config.ConfigError):
                config.parse_config(with_agent(key, review_commands=['git diff']))

    def test_claude_arguments_cannot_replace_the_settings_of_its_turns(self):
        # #438, 2/codex/R2-1: the last --settings counts, and devloop's turns the auto memory
        # off over the settings of the project, which a turn writes.
        for key in ('write_args', 'review_args'):
            for arg in ('--settings', '--settings={"autoMemoryEnabled": true}'):
                with self.subTest(key=key, arg=arg), \
                        self.assertRaisesRegex(config.ConfigError, 'auto memory'):
                    config.parse_config(with_agent('claude', **{key: [arg]}))
        argv, _ = agents.build_command(
            config.parse_config(DATA).agent('claude'), 'write', 'p',
            schema_file=schema.schema_path('implement'), out_file='out.json')
        self.assertEqual(argv.count('--settings'), 1)
        self.assertEqual(json.loads(argv[argv.index('--settings') + 1]),
                         {'autoMemoryEnabled': False,
                          'env': {'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1'}})

    def test_claude_turns_never_load_the_settings_of_the_project(self):
        # The hooks of the project's .claude/settings.json, which a turn writes in the
        # worktree, would run in the later turns: only the user's settings count, in every
        # mode, and the arguments of the configuration cannot change it.
        for mode, name in (('write', 'implement'), ('review', 'review')):
            argv, _ = agents.build_command(
                config.parse_config(DATA).agent('claude'), mode, 'p',
                schema_file=schema.schema_path(name), out_file='out.json')
            with self.subTest(mode=mode):
                self.assertEqual(argv.count('--setting-sources'), 1)
                self.assertEqual(argv[argv.index('--setting-sources') + 1], 'user')
        # Nor load settings, MCP servers or plugins from a directory of the checkout.
        for key in ('write_args', 'review_args'):
            for arg in ('--setting-sources', '--setting-sources=user,project,local',
                        '--mcp-config', '--mcp-config=.mcp.json', '--plugin-dir',
                        '--plugin-dir=plugins', '--plugin-url', '--plugin-url=https://x/p.zip',
                        '--add-dir', '--add-dir=../other'):
                with self.subTest(key=key, arg=arg), \
                        self.assertRaisesRegex(config.ConfigError, 'working directory'):
                    config.parse_config(with_agent('claude', **{key: [arg]}))


def with_pool(*keys, **agy):
    """The default configuration with the reviewer pool ``keys`` and ``[agents.agy]`` updated."""
    data = with_agent('agy', **agy)
    return config.parse_config(dict(data, roles=dict(data['roles'], reviewers=list(keys))))


class ApprovalBindingTests(unittest.TestCase):
    """The review commands of agy bind its approvals like its model and arguments (#122)."""

    def test_commands_enter_the_profile_and_the_policy_version(self):
        before, after = with_pool('agy'), with_pool('agy', review_commands=['git diff'])
        self.assertNotEqual(before.review_policy.version(), after.review_policy.version())
        profile = policy.agent_profile(before.agent('agy'), None, 'review')
        self.assertEqual(profile['commands'], list(before.agent('agy').review_commands))
        self.assertTrue(policy.valid_profile(profile))
        self.assertNotEqual(policy.agent_profile(after.agent('agy'), None, 'review'), profile)
        self.assertEqual(policy.agent_profile(before.agent('agy'), None, 'write')['commands'],
                         list(before.agent('agy').write_commands))
        # The other agents, and a pool without agy commands, keep their profile and version.
        self.assertNotIn('commands', policy.agent_profile(CFG.agent('codex'), None, 'review'))
        row = ('agy', None, 'agy', NEON, 'high', ())
        self.assertEqual(policy.ReviewPolicy(reviewers=(row + ((), ()),)).version(),
                         policy.ReviewPolicy(reviewers=(row,)).version())
        self.assertNotEqual(policy.ReviewPolicy(reviewers=(row + ((), ('git diff',)),)).version(),
                            policy.ReviewPolicy(reviewers=(row + ((('m', 'high'),),),)).version())

    def test_changed_commands_void_an_approval(self):
        # agy in the pool, and agy outside it as the PR's recorded reviewer: in both cases only
        # its review commands change.
        for pool in (('agy',), ('codex',)):
            before, after = with_pool(*pool), with_pool(*pool, review_commands=['git diff'])
            for cfg, stale in ((before, False), (after, True)):
                with self.subTest(pool=pool, stale=stale):
                    p = pr()
                    p.meta = dict(p.meta, reviewer='agy')
                    approval = dict(norm(raw_review()), reviewer='agy')
                    approval['receipt'] = Dispatcher(before, FakeGH(), FakeWS(), FakeRunner(),
                                                     log=lambda _: None)._receipt(p)
                    self.assertEqual(approval['receipt']['reviewers'], ['agy'])
                    p.reviews = [approval]
                    gh = FakeGH()
                    gh.labels[100] = set(p.labels)
                    self.assertEqual(plan(Snapshot([p], [], []), cfg), [
                        Action('apply_review', 100, 'approval already recorded')])
                    Dispatcher(cfg, gh, FakeWS(), FakeRunner(),
                               log=lambda _: None)._do_apply_review(p)
                    events = [r['event'] for r in (markdown.read_marker(body, 'policy')
                                                   for _, body in gh.comments) if r]
                    if stale:
                        self.assertEqual(gh.labels[100], {'agent:review'})
                        self.assertEqual(events, ['stale'])
                    else:
                        self.assertEqual(gh.labels[100], {'agent:ready-to-merge'})
                        self.assertEqual(events, ['promoted'])
            if pool == ('codex',):
                # Outside the pool only the recorded profile binds the commands.
                self.assertEqual(before.review_policy.version(), after.review_policy.version())


class OperatorProfileTests(unittest.TestCase):
    def test_turns_leave_the_operator_profile_and_home_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home'
            profile = home / '.gemini' / 'antigravity-cli' / 'settings.json'
            profile.parent.mkdir(parents=True)
            profile.write_text('{"model": "Gemini 4 Argon (High)"}', encoding='utf-8')
            before = profile.read_bytes()
            seen = []
            cli = FakeCLI()

            def run(argv, **kw):
                if argv[-1] != '--version':
                    seen.append(kw['env']['HOME'])
                return cli(argv, **kw)
            env = dict(os.environ, HOME=str(home))
            runner = agents.AgentRunner(Path(tmp) / 'logs', 10, run=run, env=env)
            for mode in agents.MODES:
                runner.run(CFG.agent('agy'), mode, 'p', 'review', tmp, f'pr-1-{mode}')
            self.assertEqual(seen, [str(home)] * 2)
            self.assertEqual(profile.read_bytes(), before)
            self.assertEqual(sorted(p.name for p in profile.parent.iterdir()), ['settings.json'])


class NoOutputTests(unittest.TestCase):
    def run_script(self, script):
        """A fake agy CLI: a real process running ``script``."""
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(agents, 'build_command',
                                  return_value=(['bash', '-c', script], None)):
            with self.assertRaises(agents.AgentError) as ctx:
                agents.AgentRunner(Path(tmp) / 'logs', 30).run(
                    CFG.agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')
            self.log = ctx.exception.log.read_text(encoding='utf-8')
        return ctx.exception

    def test_jetski_with_exit_zero_is_an_agent_error_with_its_reason(self):
        exc = self.run_script(f"printf '%s\\n' '{JETSKI}' >&2; exit 0")
        self.assertNotIsInstance(exc, agents.ModelUnavailable)
        self.assertEqual(str(exc), f'agy stopped without output: {JETSKI}')
        self.assertIn(JETSKI, self.log)
        self.assertIn('exit 0', self.log)

    def test_silent_exit_zero_is_an_agent_error(self):
        exc = self.run_script('exit 0')
        self.assertEqual(str(exc), 'agy stopped without output: no output')

    def test_jetski_with_a_failure_keeps_the_reason(self):
        exc = self.run_script(f"printf '%s\\n' '{JETSKI}' >&2; exit 3")
        self.assertEqual(str(exc), f'agy exited with 3: {JETSKI}')

    def test_other_clis_are_unchanged(self):
        self.assertIsNone(agents.no_output_reason('claude', '', JETSKI))
        self.assertIsNone(agents.no_output_reason('agy', '{"status": "SUCCESS"}', ''))

    def test_a_valid_answer_quoting_the_message_is_kept(self):
        answer = dict(raw_review(), summary=f'Gestito correttamente {agents.NO_OUTPUT}.',
                      checks_performed=[JETSKI])
        for out in (json.dumps({'status': 'SUCCESS', 'structured_output': answer}),
                    json.dumps({'status': 'SUCCESS', 'structured_output': answer}, indent=2)):
            with self.subTest(indent='\n' in out):
                self.assertIsNone(agents.no_output_reason('agy', out, ''))
                cli = FakeCLI(gemini_4_neon_high=(0, out, ''))
                with tempfile.TemporaryDirectory() as tmp:
                    result = agents.AgentRunner(tmp, 10, run=cli).run(
                        CFG.agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')
                self.assertEqual(result['summary'], answer['summary'])
        # The CLI's own diagnostic still counts, on stderr or on a line of its own.
        self.assertEqual(agents.no_output_reason('agy', '', f'warn\n{JETSKI}\n'), JETSKI)
        self.assertEqual(agents.no_output_reason('agy', f'  {JETSKI}\n', ''), JETSKI)

    def test_the_escalation_comment_gives_the_reason(self):
        cli = FakeCLI(gemini_4_neon_high=(0, '', JETSKI))
        gh = FakeGH()
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(NO_FALLBACK, gh, FakeWS(), agents.AgentRunner(tmp, 10, run=cli),
                           log=lambda _: None)
            p = pr()
            p.meta['reviewer'] = 'agy'
            gh.labels[100] = set(p.labels)
            d.snapshot = lambda: Snapshot([p], [], [])
            self.assertEqual(d.tick(), [Action('review', 100)])
        # Not an unavailable model: no fallback, one retry on the same model (#180).
        self.assertEqual(cli.models(), [NEON, NEON])
        self.assertNotIn(HYDROGEN, gh.comments[-1][1])
        self.assertEqual(gh.labels[100], {'agent:needs-operator'})
        self.assertIn(f'agy stopped without output: {JETSKI}', gh.comments[-1][1])


# What agy 1.5 printed on 2026-11-16 for a review stopped on a denied command (#155).
DENIED = '[{"action":"command","display_name":"Bash"}]'
DENIED_ENVELOPE = ('{"status":"SUCCESS","response":"","denied_actions":'
                   '[{"action":"command","display_name":"Bash"}]}')


class DeniedActionsTests(unittest.TestCase):
    """A turn stopped on a denied command says which action was denied (#155)."""

    def run_cli(self, code, out, err):
        cli = FakeCLI(gemini_4_neon_high=(code, out, err))
        with tempfile.TemporaryDirectory() as tmp, \
                self.assertRaises(agents.AgentError) as ctx:
            agents.AgentRunner(tmp, 10, run=cli).run(CFG.agent('agy'), 'review', 'p', 'review',
                                                     tmp, 'pr-1')
        self.assertEqual(cli.models(), [NEON])
        return ctx.exception

    def test_the_real_envelope_gives_the_denied_actions(self):
        exc = self.run_cli(0, DENIED_ENVELOPE, JETSKI)
        self.assertNotIsInstance(exc, agents.ModelUnavailable)
        self.assertEqual(str(exc),
                         f'agy stopped without output: {JETSKI}; denied_actions: {DENIED}')
        # Without the diagnostic on stderr the envelope still has no result.
        exc = self.run_cli(0, DENIED_ENVELOPE, '')
        self.assertNotIsInstance(exc, agents.ModelUnavailable)
        self.assertEqual(str(exc), f'agy returned no structured_output; denied_actions: {DENIED}')
        exc = self.run_cli(3, DENIED_ENVELOPE, JETSKI)
        self.assertEqual(str(exc), f'agy exited with 3: {JETSKI}; denied_actions: {DENIED}')

    def test_without_denied_actions_the_messages_are_unchanged(self):
        self.assertEqual(str(self.run_cli(0, '{"status":"SUCCESS","response":""}', JETSKI)),
                         f'agy stopped without output: {JETSKI}')
        for out in ('{"status":"SUCCESS","denied_actions":[]}', 'not json', '[1]'):
            self.assertIsNone(agents.denied_actions('agy', out))
        self.assertIsNone(agents.denied_actions('claude', DENIED_ENVELOPE))
        self.assertEqual(agents.denied_actions('agy', DENIED_ENVELOPE), DENIED)

    def test_the_escalation_cites_them_without_fallback(self):
        cli = FakeCLI(gemini_4_neon_high=(0, DENIED_ENVELOPE, JETSKI))
        gh = FakeGH()
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(NO_FALLBACK, gh, FakeWS(), agents.AgentRunner(tmp, 10, run=cli),
                           log=lambda _: None)
            p = pr()
            p.meta['reviewer'] = 'agy'
            gh.labels[100] = set(p.labels)
            d.snapshot = lambda: Snapshot([p], [], [])
            self.assertEqual(d.tick(), [Action('review', 100)])
        self.assertEqual(cli.models(), [NEON, NEON])  # one retry (#180), no fallback
        self.assertEqual(gh.labels[100], {'agent:needs-operator'})
        self.assertIn(f'denied_actions: {DENIED}', gh.comments[-1][1])


# The stop of the level-2 review of PR #159 (#180): agy read the log of its own background task.
READ_JETSKI = ('jetski: no output produced — a tool required the "read_file" permission that '
               'headless mode cannot prompt for, so it was auto-denied.')
READ_TARGET = '{"action":"read_file","display_name":"Read","path":"/home/op/.gemini/tasks/t1.log"}'
READ_ENVELOPE = ('{"status":"SUCCESS","response":"","denied_actions":[{"action":"command",'
                 f'"display_name":"Bash"}},{READ_TARGET}]}}')


class SequenceCLI(FakeCLI):
    """``FakeCLI`` where a model given a list answers, call after call, with the next reply of
    the list, and with a valid review once the list is exhausted."""

    def __init__(self, **replies):
        super().__init__(**{k: v for k, v in replies.items() if not isinstance(v, list)})
        self.queues = {k: list(v) for k, v in replies.items() if isinstance(v, list)}

    def __call__(self, argv, **kw):
        if argv[-1] != '--version':
            model = argv[argv.index('--model') + 1].replace('-', '_')
            queue = self.queues.get(model)
            if queue:
                self.replies[model] = queue.pop(0)
            elif queue is not None:
                self.replies.pop(model, None)
        return super().__call__(argv, **kw)


class PermissionRetryTests(unittest.TestCase):
    """A turn agy ends on a denied permission, with no output, is a failure of the tool: the same
    model runs it once more before the escalation (#180)."""

    def tick(self, cli, cfg=CFG):
        self.gh, self.logs = FakeGH(), []
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(cfg, self.gh, FakeWS(), agents.AgentRunner(tmp, 10, run=cli),
                           log=self.logs.append)
            p = pr()
            p.meta['reviewer'] = 'agy'
            self.gh.labels[100] = set(p.labels)
            d.snapshot = lambda: Snapshot([p], [], [])
            self.assertEqual(d.tick(), [Action('review', 100)])
            self.log_files = sorted(f.name for f in Path(tmp).glob('*.log'))
        return '\n'.join(self.logs)

    def test_the_runner_classifies_the_denial(self):
        cli = FakeCLI(gemini_4_neon_high=(0, '', READ_JETSKI))
        with tempfile.TemporaryDirectory() as tmp, \
                self.assertRaises(agents.PermissionDenied) as ctx:
            agents.AgentRunner(tmp, 10, run=cli).run(CFG.agent('agy'), 'review', 'p', 'review',
                                                     tmp, 'pr-1')
        self.assertEqual((ctx.exception.permission, ctx.exception.target), ('read_file', None))
        self.assertEqual(str(ctx.exception), f'agy stopped without output: {READ_JETSKI}')
        cli = FakeCLI(gemini_4_neon_high=(0, READ_ENVELOPE, READ_JETSKI))
        with tempfile.TemporaryDirectory() as tmp, \
                self.assertRaises(agents.PermissionDenied) as ctx:
            agents.AgentRunner(tmp, 10, run=cli).run(CFG.agent('agy'), 'review', 'p', 'review',
                                                     tmp, 'pr-1')
        self.assertEqual(ctx.exception.target, READ_TARGET)  # the last action denied
        self.assertEqual(agents.denied_permission(JETSKI), 'command')
        self.assertIsNone(agents.denied_permission('no output'))
        self.assertIsNone(agents.denied_target('claude', READ_ENVELOPE))

    def test_a_denied_permission_is_retried_once_on_the_same_model(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, '', READ_JETSKI)])
        log = self.tick(cli)
        self.assertEqual(cli.models(), [NEON, NEON])
        # The same prompt, with what was denied before the command block (#319).
        first, again = cli.calls[0][1], cli.calls[1][1]
        base = first[:first.index('\n\n## Shell commands\n')]
        self.assertTrue(again.startswith(base + '\n\n## Denied in the previous attempt\n'))
        self.assertTrue(again.endswith(first[len(base):]))
        self.assertIn('denied the `read_file` permission (target not reported by agy)', again)
        self.assertNotIn('Denied in the previous attempt', first)
        self.assertNotIn('Previous attempt on another model', cli.calls[1][1])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        body = self.gh.comments[0][1]
        self.assertEqual(markdown.read_marker(body, 'review')['verdict'], 'approve')
        self.assertIn('> **Model:** Gemini 4 Neon\n', body)
        self.assertIn(f'agy: model {NEON} denied the "read_file" permission '
                      '(target not reported by agy); retrying once', log)
        # Each attempt keeps its own log.
        self.assertEqual(len(self.log_files), 2)
        self.assertEqual(sum('-retry-' in name for name in self.log_files), 1)

    def test_a_second_denial_escalates_citing_the_permission(self):
        cli = FakeCLI(gemini_4_neon_high=(0, READ_ENVELOPE, READ_JETSKI))
        log = self.tick(cli, NO_FALLBACK)
        self.assertEqual(cli.models(), [NEON, NEON])  # once more, then no fallback
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        body = self.gh.comments[-1][1]
        self.assertIn(f'Il passo `review` è fallito: agy stopped without output: {READ_JETSKI}',
                      body)
        self.assertIn('permission `read_file` denied again after one retry; model '
                      f'`{NEON}`; target {READ_TARGET}', body)
        self.assertNotIn(HYDROGEN, body)
        self.assertIn(f'denied the "read_file" permission ({READ_TARGET}); retrying once', log)
        self.assertIn(f'denied the "read_file" permission again ({READ_TARGET})', log)

    def test_a_denial_on_the_fallback_model_is_retried_too(self):
        cli = SequenceCLI(gemini_4_neon_high=(1, '', QUOTA),
                          gemini_4_hydrogen_high=[(0, '', READ_JETSKI), (0, '', READ_JETSKI)])
        self.tick(cli)
        self.assertEqual(cli.models(), [NEON, HYDROGEN, HYDROGEN])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        body = self.gh.comments[-1][1]
        self.assertIn('the last model tried for `agy` failed', body)
        self.assertIn(f'- `{HYDROGEN}`: agy stopped without output: {READ_JETSKI}; permission '
                      '`read_file` denied again after one retry', body)

    def test_other_failures_keep_todays_path(self):
        # Quota: the fallback, no retry on the model.
        cli = FakeCLI(gemini_4_neon_high=(1, '', QUOTA))
        log = self.tick(cli)
        self.assertEqual(cli.models(), [NEON, HYDROGEN])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        self.assertNotIn('retrying once', log)
        # A non-zero exit, even with the denial on stderr, or a stop without a named permission:
        # escalation at the first failure.
        cases = {'exit 3': ((3, '', READ_JETSKI), f'agy exited with 3: {READ_JETSKI}'),
                 'exit 1': ((1, '', 'segmentation fault'), 'agy exited with 1.'),
                 'silent': ((0, '', ''), 'agy stopped without output: no output.')}
        for name, (reply, message) in cases.items():
            with self.subTest(name):
                cli = FakeCLI(gemini_4_neon_high=reply)
                log = self.tick(cli)
                self.assertEqual(cli.models(), [NEON])
                self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
                body = self.gh.comments[-1][1]
                self.assertIn(f'Il passo `review` è fallito: {message}', body)
                self.assertNotIn('after one retry', body)
                self.assertNotIn('retrying once', log)


# The stops of the review turns of agy on 2026-12-06 (#913): agy names the permission on stderr,
# but neither its envelope nor its stderr says what it wanted to write.
WRITE_JETSKI = ('jetski: no output produced — a tool required the "write_file" permission that '
                'headless mode cannot prompt for, so it was auto-denied. Add an allow-rule under '
                'permissions.allow in settings.json (e.g. write_file(<target>)).')
WRITE_ENVELOPE = '{"status":"SUCCESS","response":"","num_turns":1}'
# The same stop, had agy listed the denied write with its path, as it does for a read (#180).
WRITE_TARGET = '{"action":"write_file","display_name":"Write","path":"/tmp/review-notes.md"}'
WRITE_LISTED = ('{"status":"SUCCESS","response":"","num_turns":1,"denied_actions":'
                f'[{WRITE_TARGET}]}}')


class WriteDeniedTests(unittest.TestCase):
    """#913: a review turn agy ends on a denied ``write_file``. devloop records the target in
    its log line and the turn's log whenever agy's JSON reports it, and says ``target not
    reported by agy`` when, as on 2026-12-06, agy reports none."""

    def tick(self, cli):
        self.gh, self.logs = FakeGH(), []
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(CFG, self.gh, FakeWS(), agents.AgentRunner(tmp, 10, run=cli),
                           log=self.logs.append)
            p = pr()
            p.meta['reviewer'] = 'agy'
            self.gh.labels[100] = set(p.labels)
            d.snapshot = lambda: Snapshot([p], [], [])
            self.assertEqual(d.tick(), [Action('review', 100)])
            self.turn_logs = '\n'.join(f.read_text(encoding='utf-8')
                                       for f in sorted(Path(tmp).glob('*.log')))
        return '\n'.join(self.logs)

    def test_the_runner_finds_no_target_in_the_stop_of_2026_12_06(self):
        cli = FakeCLI(gemini_4_neon_high=(0, WRITE_ENVELOPE, WRITE_JETSKI))
        with tempfile.TemporaryDirectory() as tmp, \
                self.assertRaises(agents.PermissionDenied) as ctx:
            agents.AgentRunner(tmp, 10, run=cli).run(CFG.agent('agy'), 'review', 'p', 'review',
                                                     tmp, 'pr-1')
        exc = ctx.exception
        self.assertEqual((exc.permission, exc.target, exc.command), ('write_file', None, None))
        self.assertEqual(exc.denied(), 'target not reported by agy')
        # The placeholder of agy's hint is not taken for a target.
        self.assertNotIn('<target>', exc.denied())

    def test_without_a_target_the_log_says_so_and_the_retry_runs(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, WRITE_ENVELOPE, WRITE_JETSKI)])
        log = self.tick(cli)
        self.assertEqual(cli.models(), [NEON, NEON])
        self.assertIn(f'agy: model {NEON} denied the "write_file" permission '
                      '(target not reported by agy); retrying once', log)
        self.assertIn('denied the `write_file` permission (target not reported by agy)',
                      cli.calls[1][1])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        # The turn's log keeps all that agy wrote, for whoever looks for the target.
        self.assertIn(f'--- stdout\n{WRITE_ENVELOPE}\n--- stderr\n{WRITE_JETSKI}',
                      self.turn_logs)

    def test_a_target_agy_reports_is_in_the_log_line_and_the_retry(self):
        cli = SequenceCLI(gemini_4_neon_high=[(0, WRITE_LISTED, WRITE_JETSKI)])
        log = self.tick(cli)
        self.assertEqual(cli.models(), [NEON, NEON])
        self.assertIn(f'agy: model {NEON} denied the "write_file" permission ({WRITE_TARGET}); '
                      'retrying once', log)
        self.assertIn(f'denied the `write_file` permission (target {WRITE_TARGET})',
                      cli.calls[1][1])
        self.assertIn(WRITE_LISTED, self.turn_logs)


# agy 1.5.24 with --output-format stream-json (#920), as the host agent recorded it on
# 2026-12-07: one JSON event per line, the ``step_update`` of each tool, then ``result``,
# which holds the fields of the envelope of --output-format json.
CONV = '2f22371e-d737-404c-bf8a-dbe555caf972'


def stream(*events):
    return '\n'.join(json.dumps(e) for e in events) + '\n'


def init_event():
    return {'event': 'init', 'conversation_id': CONV,
            'init': {'model': NEON, 'cwd': '/w', 'permission_mode': 'request-review'}}


def step(index, state, tool=None, parameters=None, **extra):
    update = {'conversation_id': CONV, 'step_index': index, 'state': state,
              'step_type': 'tool' if tool else 'agent_response'}
    if tool:
        update['tool_name'] = tool
        update['tool_info'] = dict({'name': tool, 'parameters': parameters or {}}, **extra)
    return {'event': 'step_update', 'step_update': update}


def result_event(result):
    return {'event': 'result', 'result': result}


USAGE = {'input_tokens': 10102, 'output_tokens': 400, 'thinking_tokens': 358,
         'cache_read_tokens': 7, 'total_tokens': 10502}
# The result of a turn that stops on a denial: no structured_output (sample B of #920).
DENIED_RESULT = {'conversation_id': CONV, 'status': 'SUCCESS', 'response': '',
                 'duration_seconds': 5.92276273, 'num_turns': 1, 'usage': USAGE}
NOTES = '/tmp/review-notes.md'
# A write_file started, then denied: agy names the permission on stderr (WRITE_JETSKI).
WRITE_STREAM = stream(init_event(), step(0, 'DONE'), step(1, 'DONE'),
                      step(2, 'ACTIVE', 'write_file', {'Content': '# Review notes', 'Path': NOTES}),
                      result_event(DENIED_RESULT))
WRITE_STEP_TARGET_FULL = json.dumps(
    {'tool_name': 'write_file', 'parameters': {'Content': '# Review notes', 'Path': NOTES}},
    separators=(',', ':'))
DENIAL = ('permission check failed for unsandboxed "ls -la": user denied permission to run '
          'command:\nls -la\nDo not attempt to circumvent this denial.')
# Sample B: a command outside the prefixes, denied in an ERROR step; denied_actions without it.
LS_STREAM = stream(init_event(), step(0, 'DONE'), step(1, 'DONE'),
                   step(2, 'ACTIVE', 'run_command', {'CommandLine': 'ls -la'}),
                   step(2, 'ERROR', 'run_command', {'CommandLine': 'ls -la'},
                        error={'type': 'TOOL_ERROR', 'message': DENIAL}),
                   result_event(dict(DENIED_RESULT, denied_actions=[
                       {'action': 'command', 'display_name': 'Bash'}])))


class StreamJsonTests(unittest.TestCase):
    """#920: devloop runs agy with --output-format stream-json and reads the target of a denied
    permission from its ``step_update`` events; every other reading of agy's output is the one of
    the envelope of --output-format json."""

    tick = WriteDeniedTests.tick

    def run_turn(self, out, err='', code=0):
        """What a review turn of agy that wrote ``out`` and ``err`` gives: ``('ok', output,
        telemetry)`` or ``(type of the error, message, attributes)``."""
        cli = FakeCLI(gemini_4_neon_high=(code, out, err))
        with tempfile.TemporaryDirectory() as tmp:
            runner = agents.AgentRunner(tmp, 10, run=cli)
            try:
                output = runner.run(CFG.agent('agy'), 'review', 'p', 'review', tmp, 'pr-1')
            except agents.AgentError as exc:
                return (type(exc).__name__, str(exc).replace(tmp, '<tmp>'),
                        {k: getattr(exc, k, None) for k in ('permission', 'target', 'command',
                                                              'reason')})
        return 'ok', output, runner.last_report

    def test_agy_runs_with_stream_json(self):
        for mode in agents.MODES:
            argv, _ = agents.build_command(CFG.agent('agy'), mode, 'p',
                                           schema_file=schema.schema_path('review'),
                                           out_file='o')
            self.assertEqual(argv[argv.index('--output-format') + 1], 'stream-json')
            self.assertEqual(argv.count('--output-format'), 1)

    def test_a_write_file_step_gives_the_target_of_the_denial(self):
        # Failed before #920: the stream was not read, and the target was not reported.
        cli = SequenceCLI(gemini_4_neon_high=[(0, WRITE_STREAM, WRITE_JETSKI)])
        log = self.tick(cli)
        self.assertEqual(cli.models(), [NEON, NEON])
        self.assertIn(f'agy: model {NEON} denied the "write_file" permission '
                      f'({WRITE_STEP_TARGET_FULL}); retrying once', log)
        self.assertIn(f'denied the `write_file` permission (target {WRITE_STEP_TARGET_FULL})',
                      cli.calls[1][1])
        self.assertIn(NOTES, cli.calls[1][1])
        self.assertNotIn('target not reported by agy', log)
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})
        # The turn's log keeps the events whole.
        self.assertIn(f'--- stdout\n{WRITE_STREAM}', self.turn_logs)

    def test_a_second_denial_escalates_with_the_target_of_the_step(self):
        gh, logs = FakeGH(), []
        cli = FakeCLI(gemini_4_neon_high=(0, WRITE_STREAM, WRITE_JETSKI))
        with tempfile.TemporaryDirectory() as tmp:
            d = Dispatcher(NO_FALLBACK, gh, FakeWS(), agents.AgentRunner(tmp, 10, run=cli),
                           log=logs.append)
            p = pr()
            p.meta['reviewer'] = 'agy'
            gh.labels[100] = set(p.labels)
            d.snapshot = lambda: Snapshot([p], [], [])
            d.tick()
        self.assertEqual(gh.labels[100], {'agent:needs-operator'})
        self.assertIn('permission `write_file` denied again after one retry; model '
                      f'`{NEON}`; target {WRITE_STEP_TARGET_FULL}', gh.comments[-1][1])

    def test_a_stream_without_step_update_still_reports_no_target(self):
        bare = stream(init_event(), result_event(DENIED_RESULT))
        for out in (bare, stream(result_event(DENIED_RESULT))):
            with self.subTest(out=out):
                cli = SequenceCLI(gemini_4_neon_high=[(0, out, WRITE_JETSKI)])
                log = self.tick(cli)
                self.assertIn(f'agy: model {NEON} denied the "write_file" permission '
                              '(target not reported by agy); retrying once', log)
                self.assertIn('denied the `write_file` permission (target not reported by '
                              'agy)', cli.calls[1][1])

    def test_a_write_file_step_that_ended_done_is_not_the_target(self):
        done = stream(init_event(),
                      step(2, 'ACTIVE', 'write_file', {'Path': NOTES}),
                      step(2, 'DONE', 'write_file', {'Path': NOTES}),
                      result_event(DENIED_RESULT))
        self.assertIsNone(agents.step_target('agy', done, 'write_file'))
        self.assertIsNone(agents.denied_target('agy', done, 'write_file'))
        self.assertEqual(agents.step_target('agy', WRITE_STREAM, 'write_file'),
                         WRITE_STEP_TARGET_FULL)
        # A long content, listed first, does not push the Path past the cut.
        long = stream(step(2, 'ACTIVE', 'write_file', {'Content': 'x' * 2000, 'Path': NOTES}))
        target = agents.step_target('agy', long, 'write_file')
        self.assertEqual(len(target), 500)
        self.assertTrue(target.startswith('{"tool_name":"write_file","parameters":{"Path":'
                                          f'"{NOTES}","Content":"xxx'), target)
        # Another tool's step is not the target of a write_file denial; nor anything for
        # another CLI.
        self.assertIsNone(agents.step_target('agy', WRITE_STREAM, 'read_file'))
        self.assertIsNone(agents.step_target('claude', WRITE_STREAM, 'write_file'))

    def test_a_denied_command_step_gives_the_command(self):
        # Sample B: denied_actions names no command; its ERROR step does.
        target = json.dumps({'tool_name': 'run_command', 'parameters': {'CommandLine': 'ls -la'}},
                            separators=(',', ':'))
        kind, message, found = self.run_turn(LS_STREAM, JETSKI)
        self.assertEqual(kind, 'PermissionDenied')
        self.assertEqual((found['permission'], found['target'], found['command']),
                         ('command', target, 'ls -la'))
        self.assertIn('; denied_actions: [{"action":"command","display_name":"Bash"}]', message)
        self.assertEqual(agents.denied_class(CFG.agent('agy'), 'review', agents.raw_denied_command(
            'agy', LS_STREAM, 'command')), 'outside the allowed prefixes')
        cli = SequenceCLI(gemini_4_neon_high=[(0, LS_STREAM, JETSKI)])
        log = self.tick(cli)
        self.assertIn(f'denied the "command" permission (command `ls -la`, outside the allowed '
                      f'prefixes; {target}); retrying once', log)
        self.assertIn('denied the `command` permission (command `ls -la`)', cli.calls[1][1])

    def test_every_reading_of_the_stream_is_the_one_of_the_envelope(self):
        review = dict(DENIED_RESULT, response=json.dumps(raw_review()),
                      structured_output=raw_review())
        error = {'conversation_id': '', 'status': 'ERROR', 'response': '',
                 'error': 'invalid model selection: model x is not recognized',
                 'duration_seconds': 0, 'num_turns': 0, 'finished_reason': 'error',
                 'usage': dict.fromkeys(USAGE, 0)}
        cases = {
            'verdict': (review, '', 0, (step(2, 'ACTIVE', 'run_command',
                                             {'CommandLine': 'git diff'}),)),
            'denied, no result': (dict(DENIED_RESULT, denied_actions=[
                {'action': 'command', 'display_name': 'Bash'}]), '', 0, ()),
            'denied with jetski': (DENIED_RESULT, READ_JETSKI, 0, ()),
            'error': (error, 'invalid model selection: model x is not recognized', 1, ()),
            'no usage': ({'status': 'SUCCESS', 'structured_output': raw_review()}, '', 0, ()),
        }
        for name, (result, err, code, steps) in cases.items():
            with self.subTest(name):
                envelope = json.dumps(result)
                out = stream(init_event(), *steps, result_event(result))
                self.assertEqual(agents.agy_envelope('agy', out), json.dumps(result))
                self.assertEqual(self.run_turn(out, err, code),
                                 self.run_turn(envelope, err, code))
                self.assertEqual(agents.telemetry('agy', out), agents.telemetry('agy', envelope))
                self.assertEqual(agents.error_messages('agy', out, err),
                                 agents.error_messages('agy', envelope, err))
                self.assertEqual(agents.denied_actions('agy', out),
                                 agents.denied_actions('agy', envelope))
                self.assertEqual(agents.left_no_output('agy', out, 'o'),
                                 agents.left_no_output('agy', envelope, 'o'))
                self.assertEqual(agents.no_output_reason('agy', out, err),
                                 agents.no_output_reason('agy', envelope, err))
        # The telemetry of a review, read from the result event.
        fields, models = agents.telemetry('agy', stream(init_event(), result_event(review)))
        self.assertEqual((fields['duration_ms'], fields['num_turns'], fields['input_tokens'],
                          fields['cache_read_input_tokens'], fields['thinking_tokens'], models),
                         (5923, 1, 10102, 7, 358, None))
        self.assertEqual(self.run_turn(stream(init_event(), result_event(review)))[1],
                         raw_review())
        # The last result event counts; the envelope of --output-format json reads as before.
        twice = stream(result_event(error), result_event(review))
        self.assertEqual(agents.agy_envelope('agy', twice), json.dumps(review))
        self.assertEqual(agents.agy_envelope('agy', WRITE_ENVELOPE), WRITE_ENVELOPE)
        self.assertEqual(agents.agy_envelope('claude', twice), twice)

    def test_a_stream_without_result_is_an_empty_run(self):
        # As an empty stdout (#222): agy ended before writing its result.
        out = stream(init_event(), step(0, 'DONE'))
        empty = 'Error: run ended with no output'
        self.assertEqual(agents.agy_envelope('agy', out), '')
        self.assertEqual(self.run_turn(out, empty), self.run_turn('', empty))
        self.assertEqual(self.run_turn(out, empty)[0], 'NoOutput')
        self.assertEqual(self.run_turn(out), self.run_turn(''))
        self.assertEqual(agents.no_output_reason('agy', out, ''), 'no output')

    def test_the_reference_describes_the_stream_and_the_origin_of_the_target(self):
        """#920: the section on agy's permissions says that agy runs with stream-json, that the
        verdict and the rest come from the ``result`` of the last ``result`` event, and that the
        target of a denial comes from the ``step_update`` of the denied tool, ``Path`` included."""
        text = (Path(__file__).resolve().parents[1] / 'docs/devloop/reference.md').read_text(
            encoding='utf-8')
        start = text.index('\n### agy permissions\n')
        section = ' '.join(text[start:text.index('\n#', start + 1)].split())
        for part in ('devloop runs agy with `--output-format stream-json` (#920)',
                     'then a `step_update` for each step (for a tool, `tool_name`, its '
                     '`tool_info.parameters`, such as `Path` for `write_file` or `CommandLine` '
                     'for `run_command`',
                     'devloop reads the `result` of the last `result` event as it read the '
                     'envelope of `--output-format json`, which holds the same fields',
                     'A stream with no `result` event reads as an empty stdout',
                     'The `step_update` events are read only for the target of a denied '
                     'permission',
                     'that step is the last `step_update` of a tool in state `ERROR`',
                     'Without such a step, the target is the last action agy\'s JSON lists in '
                     '`denied_actions`, or `target not reported by agy` when there is none',
                     'devloop takes it then from the `CommandLine` of the denied step (#920)',
                     'Since #920 the target, with its `Path`, comes from the `step_update` of '
                     'the `write_file`; a stream without one still logs `target not reported by '
                     'agy`'):
            with self.subTest(part=part):
                self.assertIn(part, section)


class PreflightPermissionRetryTests(unittest.TestCase):
    """The readiness check run by agy gets the same single retry on a denied permission (#180)."""

    def tick(self, *outputs):
        cfg = dataclasses.replace(CFG, preflight='agy')
        self.assertNotEqual(cfg.implementer, 'agy')
        self.gh, self.ws, self.logs, self.labels = IssueGH(), FakeWS(), [], []
        self.runner = FakeRunner(*outputs)
        run = self.runner.run

        def recording(agent, mode, prompt, schema_name, workdir, label):
            self.labels.append(label)  # the label names the turn's log
            return run(agent, mode, prompt, schema_name, workdir, label)
        self.runner.run = recording
        d = Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append)
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        return '\n'.join(self.logs)

    @staticmethod
    def denied():
        return agents.PermissionDenied(f'agy stopped without output: {READ_JETSKI}', None,
                                       'read_file', READ_TARGET)

    def test_a_denied_check_is_retried_once_in_the_same_checkout(self):
        log = self.tick(self.denied(), checked(True))
        self.assertEqual([c[:3] for c in self.runner.calls], [('agy', 'review', 'preflight')] * 2)
        # The same prompt, told what was denied and which commands are allowed (#319).
        first, again = self.runner.calls[0][3], self.runner.calls[1][3]
        self.assertEqual(again, first + agents.denied_retry_note(CFG.agent('agy'), 'review',
                                                                 self.denied()))
        self.assertIn(f'denied the `read_file` permission (target {READ_TARGET})', again)
        self.assertEqual(self.runner.workdirs, [self.runner.workdirs[0]] * 2)
        self.assertEqual(self.labels, ['issue-7-preflight', 'issue-7-preflight-retry'])
        self.assertIn(f'agy: model {CFG.agent("agy").model} denied the "read_file" permission '
                      f'({READ_TARGET}); retrying once', log)
        self.assertIn('issue-7-preflight', self.ws.removed)
        self.assertNotIn('agent:needs-operator', self.gh.labels[7])
        record = markdown.read_marker(self.gh.thread[-1]['body'], 'preflight')
        self.assertTrue(record['ready'])

    def test_a_second_denial_escalates_citing_the_permission(self):
        # The check runs on the chain of models (#148): after two denials on the primary the
        # fallback runs, with its own retry; denied there too, the check escalates.
        log = self.tick(*[self.denied() for _ in range(4)])
        self.assertEqual(len(self.runner.calls), 4)
        fallback = CFG.agent('agy').chain()[1].model
        self.assertEqual(self.labels, ['issue-7-preflight', 'issue-7-preflight-retry',
                                       f'issue-7-preflight-{fallback}',
                                       f'issue-7-preflight-{fallback}-retry'])
        self.assertIn('agent:needs-operator', self.gh.labels[7])
        body = self.gh.thread[-1]['body']
        self.assertIn(f'agy stopped without output: {READ_JETSKI}', body)
        self.assertIn('permission `read_file` denied again after one retry', body)
        self.assertIn(f'denied the "read_file" permission again ({READ_TARGET})', log)
        self.assertIn('issue-7-preflight', self.ws.removed)

    def test_other_failures_of_the_check_are_not_retried(self):
        # An unavailable model is not retried either: the fallback runs instead (#148,
        # test_devloop_preflight.PreflightFallbackTests).
        for error in (agents.AgentError(f'agy exited with 3: {READ_JETSKI}'),
                      agents.AgentError('agy stopped without output: no output')):
            with self.subTest(error=str(error)):
                log = self.tick(error)
                self.assertEqual(len(self.runner.calls), 1)
                self.assertIn('agent:needs-operator', self.gh.labels[7])
                self.assertNotIn('after one retry', self.gh.thread[-1]['body'])
                self.assertNotIn('retrying once', log)


# The three rules on how agy runs each command (#858): one at a time, the output limited by the
# command's own options, several alternatives of `git grep` with one `-e` each.
COMMAND_RULES = (
    'Run one command at a time: no pipes (`|`), no `&&`, `||` or `;`, no redirections',
    'use the options of the command itself instead of `| head`, `| tail` or `| sed -n`: for '
    'example `git diff --stat`, `git log -n 20`, `git show <rev>:<file>`',
    'give one `-e` for each (`git grep -n -e A -e B`), never `A\\|B` in the pattern.',
)


def block_commands(prompt):
    """The command prefixes listed by the ``## Shell commands`` block at the end of ``prompt``."""
    block = prompt[prompt.index('\n\n## Shell commands\n'):]
    return [line[3:-1] for line in block.splitlines() if line.startswith('- `')]


class PromptBlockTests(unittest.TestCase):
    """agy is told, in its prompt, which commands it may run and how to read files (#155)."""

    def run_agy(self, agent, mode, prompt='the prompt'):
        cli = FakeCLI()
        with tempfile.TemporaryDirectory() as tmp:
            agents.AgentRunner(Path(tmp) / 'logs', 10, run=cli).run(
                agent, mode, prompt, 'review', tmp, f'pr-1-{mode}')
            logged = next((Path(tmp) / 'logs').glob('*.prompt.md')).read_text(encoding='utf-8')
        sent = cli.calls[0][1]
        self.assertEqual(logged, sent)
        return sent

    def test_both_modes_list_exactly_the_rules_of_settings(self):
        custom = dataclasses.replace(CFG.agent('agy'), write_commands=('make check', 'git diff'),
                                     review_commands=('git log',))
        fallback = CFG.agent('agy').chain()[1]
        for agent in (CFG.agent('agy'), custom, fallback):
            for mode in agents.MODES:
                with self.subTest(model=agent.model, mode=mode):
                    sent = self.run_agy(agent, mode)
                    self.assertTrue(sent.startswith('the prompt\n\n## Shell commands\n'))
                    argv, _ = agents.build_command(agent, mode, sent,
                                                   schema_file=schema.schema_path('review'),
                                                   out_file='o')
                    rules = settings(argv)['permissions']['allow']
                    self.assertEqual([f'command({c})' for c in block_commands(sent)], rules)
                    for text in ('own file tools', 'relative to the working directory',
                                 '`grep`, `ls`, `cat`, `find`, `sed`', 'ends the turn with no '
                                 'result'):
                        self.assertIn(text, sent)
        self.assertEqual(block_commands(self.run_agy(custom, 'write')), ['make check', 'git diff'])
        self.assertEqual(block_commands(self.run_agy(custom, 'review')), ['git log'])
        self.assertEqual(block_commands(self.run_agy(CFG.agent('agy'), 'review')),
                         [rule[len('command('):-1] for rule in DEFAULT_RULES])

    def test_the_block_keeps_output_short_and_reads_inside_the_workdir(self):
        """The instructions of #180 come in the same block as the commands, in every mode."""
        custom = dataclasses.replace(CFG.agent('agy'), review_commands=())
        for agent in (CFG.agent('agy'), custom):
            for mode in agents.MODES:
                with self.subTest(commands=bool(agents.agy_commands(agent, mode)), mode=mode):
                    sent = self.run_agy(agent, mode)
                    block = sent[sent.index('\n\n## Shell commands\n'):]
                    self.assertEqual(block, agents.agy_prompt_block(agent, mode))
                    for text in ('output stays short and complete',
                                 'a single test module at a time, with `-q`',
                                 'If an output is truncated, run the command again on a narrower '
                                 'scope',
                                 'Never read logs or files outside the working directory',
                                 'including the logs of your own background tasks'):
                        self.assertIn(text, block)
                    self.assertGreater(block.index('Never read logs'),
                                       block.index('Shell commands'))

    def test_the_block_says_to_run_one_command_at_a_time(self):
        """#858: no pipe, chain or redirection; the command's own options to limit the output;
        one `-e` for each alternative of `git grep`, after the same list as `--settings`."""
        custom = dataclasses.replace(CFG.agent('agy'), write_commands=('make check',))
        for agent in (CFG.agent('agy'), custom):
            for mode in agents.MODES:
                with self.subTest(model=agent.model, mode=mode):
                    block = agents.agy_prompt_block(agent, mode)
                    for rule in COMMAND_RULES:
                        self.assertIn(rule, block)
                    last = '- `' + agents.agy_commands(agent, mode)[-1] + '`\n'
                    self.assertGreater(block.index(COMMAND_RULES[0]), block.index(last))
                    argv, _ = agents.build_command(agent, mode, block,
                                                   schema_file=schema.schema_path('review'),
                                                   out_file='o')
                    self.assertEqual([f'command({c})' for c in block_commands(block)],
                                     settings(argv)['permissions']['allow'])

    def test_only_the_review_block_says_the_turn_is_read_only(self):
        """#918: the review turns of agy stopped on a denied `write_file` (#913); their block
        says that the turn writes no file. The write turns (implement, fix) do not get it."""
        line = ('This turn is read-only: do not create or write any file, inside or outside the '
                'working directory; put your notes in your answer.')
        custom = dataclasses.replace(CFG.agent('agy'), review_commands=())
        for agent in (CFG.agent('agy'), custom, CFG.agent('agy').chain()[1]):
            with self.subTest(model=agent.model, commands=bool(agent.review_commands)):
                sent = self.run_agy(agent, 'review')
                block = sent[sent.index('\n\n## Shell commands\n'):]
                self.assertEqual(block, agents.agy_prompt_block(agent, 'review'))
                self.assertTrue(block.endswith('\n\n' + line + '\n'))
                self.assertEqual(sent.count(line), 1)
                self.assertNotIn('read-only', self.run_agy(agent, 'write'))
                self.assertNotIn('read-only', agents.agy_prompt_block(agent, 'write'))

    def test_the_read_only_line_grants_no_permission(self):
        """#918: the line is in the prompt only; the settings of agy's turns stay the command
        prefixes of the mode, with no write rule and no other prefix, and the modes stay."""
        expected = {
            'write': {'permissions': {'allow': [f'command({c})'
                                                for c in CFG.agent('agy').write_commands]}},
            'review': {'permissions': {'allow': DEFAULT_RULES}},
        }
        for mode in agents.MODES:
            with self.subTest(mode=mode):
                agent = CFG.agent('agy')
                sent = self.run_agy(agent, mode)
                argv, _ = agents.build_command(agent, mode, sent,
                                               schema_file=schema.schema_path('review'),
                                               out_file='o')
                self.assertEqual(settings(argv), expected[mode])
                self.assertEqual(agents.agy_settings(agent, mode), expected[mode])
                self.assertEqual(argv[argv.index('--mode') + 1],
                                 'accept-edits' if mode == 'write' else 'plan')
                self.assertFalse([r for r in settings(argv)['permissions']['allow']
                                  if not r.startswith('command(')])

    def test_the_reference_describes_the_read_only_line_and_its_reason(self):
        """#918: the section on agy's permissions quotes the line, says which turns get it and
        why (the denied `write_file` of 2026-12-06), links #913 and says it grants nothing."""
        text = (Path(__file__).resolve().parents[1] / 'docs/devloop/reference.md').read_text(
            encoding='utf-8')
        start = text.index('\n### agy permissions\n')
        section = ' '.join(text[start:text.index('\n#', start + 1)].split())
        self.assertIn(f'`{agents.AGY_READ_ONLY.strip()}`', section)
        for part in ('In the turns of review mode (review, preflight, advisory and conclave '
                     'turns; not implement, fix or sync)',
                     'stopped 15 times on a denied `write_file` permission',
                     '([#913](https://github.com/brushtyler/devloop/issues/913))',
                     'The line only tells: it grants nothing'):
            with self.subTest(part=part):
                self.assertIn(part, section)

    def test_no_commands_says_so(self):
        agy = dataclasses.replace(CFG.agent('agy'), review_commands=())
        sent = self.run_agy(agy, 'review')
        self.assertEqual(block_commands(sent), [])
        self.assertIn('You may run no shell command in this turn.', sent)
        self.assertNotIn(COMMAND_RULES[0], sent)

    def test_other_agents_prompts_are_unchanged(self):
        for key in ('claude', 'codex'):
            for mode in agents.MODES:
                with self.subTest(key=key, mode=mode), tempfile.TemporaryDirectory() as tmp:
                    seen = []

                    def run(argv, **kw):
                        seen.append(kw.get('input'))
                        raise OSError('not started')
                    with self.assertRaises(agents.AgentError):
                        agents.AgentRunner(Path(tmp) / 'logs', 10, run=run).run(
                            CFG.agent(key), mode, 'the prompt', 'review', tmp, 'pr-1')
                    self.assertEqual(seen, ['the prompt'])
                    self.assertEqual(agents.agy_prompt_block(CFG.agent(key), mode), '')
                    logged = next((Path(tmp) / 'logs').glob('*.prompt.md'))
                    self.assertEqual(logged.read_text(encoding='utf-8'), 'the prompt')


if __name__ == '__main__':
    unittest.main()
