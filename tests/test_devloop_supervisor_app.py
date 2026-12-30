"""devloop: the supervisor's role app (#408, ADR 0005, P5-4).

``[roles.supervisor]`` as a table is the supervisor actor (``claude-supervisor``), outside
``[agents]``, which signs with the role app ``[apps.supervisor]``: the commands, labels and
requests of that app count as the supervisor's instead of those of an agent's app. Off by
default (D10): with ``roles.supervisor`` naming an agent nothing changes. devloop never reads the
app's key; ``scripts/agent-token.py`` does not expose it, and the supervisor mints its tokens with
``scripts/supervisor-token.py``.
"""

import dataclasses
import importlib.util
import os
import re
import shlex
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
from devloop import apps, config, token
from devloop.config import AppConfig, ConfigError, SupervisorActor, SupervisorProfile
from devloop.dispatcher import Dispatcher
from devloop.watch import Trust
from helpers import devloop_project
from test_devloop import CFG, FakeGH, FakeIdentities, FakeRunner, FakeWS, pr, raw_review
from test_devloop_supervision import AUTO, HUMAN, REVIEW, SUPER, Case, crash

ROOT = Path(__file__).resolve().parents[1]
DATA = devloop_project.data()
SUPERVISOR_APP = 'brushtyler-devloop-supervisor[bot]'
AGENT_APP = 'agy-agent[bot]'  # the app of the agent the supervisor of AUTO names
TABLE = {'name': 'agy-supervisor', 'kind': 'agy', 'provider': 'google',
         'model': 'gemini-4-argon-high'}
# The supervisor actor run by agy: neither the implementer (claude) nor its model.
ACTOR = SupervisorActor(**TABLE)
ROLE = dataclasses.replace(AUTO, supervisor=ACTOR.name, supervisor_actor=ACTOR)
# The same actor run by claude, the agent that implements the PRs of the tests.
OWN_ACTOR = SupervisorActor('claude-supervisor', 'claude', 'anthropic', 'claude-sonnet-5-5')
OWN = dataclasses.replace(AUTO, supervisor=OWN_ACTOR.name, supervisor_actor=OWN_ACTOR)


def script(name):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_'),
                                                  ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def with_roles(**roles):
    return dict(DATA, roles=dict(DATA['roles'], **roles))


class ConfigTests(unittest.TestCase):
    def test_off_by_default_with_the_app_declared(self):
        cfg = devloop_project.load()
        self.assertEqual((cfg.supervisor, cfg.supervisor_actor), ('', None))
        self.assertEqual(cfg.apps['supervisor'],
                         AppConfig(5824243, 'brushtyler-devloop-supervisor'))

    def test_the_table_describes_the_supervisor_actor(self):
        cfg = config.parse_config(with_roles(supervisor=dict(TABLE)))
        self.assertEqual((cfg.supervisor, cfg.supervisor_actor), ('agy-supervisor', ACTOR))
        self.assertNotIn('agy-supervisor', cfg.agents)
        # It is a supervisor for the merge modes, as an agent key was.
        auto = dict(with_roles(supervisor=dict(TABLE)), merge={'mode': 'auto'})
        self.assertEqual(config.parse_config(auto).merge.mode, 'auto')

    def test_the_overlay_turns_it_on(self):
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / 'config.local.toml'
            local.write_text('[roles.supervisor]\nname = "claude-supervisor"\nkind = "claude"\n'
                             'provider = "anthropic"\nmodel = "claude-opus-5-5"\n')
            cfg = devloop_project.load(local)
        self.assertEqual(cfg.supervisor_actor,
                         SupervisorActor('claude-supervisor', 'claude', 'anthropic',
                                         'claude-opus-5-5'))
        self.assertEqual(cfg.implementer, 'claude')  # the other roles are untouched

    def test_the_agent_key_of_before_still_works(self):
        cfg = config.parse_config(with_roles(supervisor='claude'))
        self.assertEqual((cfg.supervisor, cfg.supervisor_actor), ('claude', None))
        with self.assertRaisesRegex(ConfigError, "roles.supervisor: unknown agent 'nobody'"):
            config.parse_config(with_roles(supervisor='nobody'))

    def test_invalid_tables_stop_devloop(self):
        for change, error in (
                ({'name': 'claude-supervisor'}, "name: must be 'agy-supervisor'"),
                ({'name': 'agy'}, "name: must be 'agy-supervisor'"),
                ({'kind': 'gemini'}, 'kind: must be one of'),
                ({'provider': ' '}, 'provider: must not be empty'),
                ({'model': ''}, 'model: must not be empty'),
                ({'model': 5}, 'model: expected str'),
                ({'extra': 'high'}, "unknown key 'extra'")):
            with self.subTest(change=change), self.assertRaisesRegex(ConfigError, error):
                config.parse_config(with_roles(supervisor=dict(TABLE, **change)))
        for key in ('name', 'kind', 'provider', 'model'):
            table = {k: v for k, v in TABLE.items() if k != key}
            with self.subTest(missing=key), self.assertRaisesRegex(ConfigError, f"'{key}'"):
                config.parse_config(with_roles(supervisor=table))
        with self.assertRaisesRegex(ConfigError, 'an agent or a table'):
            config.parse_config(with_roles(supervisor=['claude']))

    def test_optional_effort_and_profile_compatibility_for_supervisor(self):
        # #1117: optional effort per project, validated per CLI, while preserving backwards
        # compatibility when omitted.
        claude_base = {'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'anthropic',
                       'model': 'claude-opus-5-5'}
        codex_base = {'name': 'codex-supervisor', 'kind': 'codex', 'provider': 'openai',
                      'model': 'gpt-6.1-sol'}
        # Valid efforts per CLI.
        for effort in ('low', 'medium', 'high', 'max'):
            with self.subTest(cli='claude', effort=effort):
                cfg = config.parse_config(with_roles(supervisor=dict(claude_base, effort=effort)))
                self.assertEqual(cfg.supervisor_actor,
                                 SupervisorActor(**claude_base, effort=effort))
        for effort in ('minimal', 'low', 'medium', 'high', 'xhigh'):
            with self.subTest(cli='codex', effort=effort):
                cfg = config.parse_config(with_roles(supervisor=dict(codex_base, effort=effort)))
                self.assertEqual(cfg.supervisor_actor,
                                 SupervisorActor(**codex_base, effort=effort))
        # agy effort coherent with suffix or without suffix.
        cfg = config.parse_config(with_roles(supervisor=dict(TABLE, effort='high')))
        self.assertEqual(cfg.supervisor_actor.effort, 'high')
        # Overlay loads effort too.
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / 'config.local.toml'
            local.write_text('[roles.supervisor]\nname = "codex-supervisor"\nkind = "codex"\n'
                             'provider = "openai"\nmodel = "gpt-6.1-sol"\neffort = "xhigh"\n')
            cfg = devloop_project.load(local)
        self.assertEqual(cfg.supervisor_actor,
                         SupervisorActor('codex-supervisor', 'codex', 'openai',
                                         'gpt-6.1-sol', 'xhigh'))
        # Invalid efforts or incompatible CLI/model/provider stop devloop.
        for table, error in (
                (dict(claude_base, effort='xhigh'), "not supported by CLI 'claude'"),
                (dict(claude_base, effort='minimal'), "not supported by CLI 'claude'"),
                (dict(claude_base, effort=''), 'effort: must not be empty'),
                (dict(claude_base, effort=3), 'effort: expected str'),
                (dict(codex_base, effort='max'), "not supported by CLI 'codex'"),
                (dict(codex_base, effort='ultra'), "not supported by CLI 'codex'"),
                (dict(TABLE, effort='low'), "contradicts the level 'high'"),
                (dict(claude_base, model='gpt-6.1-sol'), "not compatible with CLI 'claude'"),
                (dict(codex_base, model='claude-opus-5-5'), "not compatible with CLI 'codex'"),
                (dict(claude_base, provider='openai', model='custom-model'),
                 "not compatible with CLI 'claude'"),
                (dict(codex_base, provider='anthropic', model='custom-model'),
                 "not compatible with CLI 'codex'"),
                (dict(claude_base, provider='custom'), "is a model of 'anthropic'")):
            with self.subTest(table=table), self.assertRaisesRegex(ConfigError, error):
                config.parse_config(with_roles(supervisor=table))

    def test_preset_profiles_and_isolation_from_internal_agents(self):
        # #1118: per-project preset profiles (ordinary pilot medium, escalation high, configurable)
        # under [roles.supervisor.profiles.*], validated and strictly separate from internal agent
        # profiles (ADR 0010, sections 5.1 and 6).
        claude_base = {'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'anthropic',
                       'model': 'claude-opus-5-5', 'effort': 'medium'}
        presets = {'ordinary': {'effort': 'medium'}, 'escalation': {'effort': 'high'}}
        cfg = config.parse_config(with_roles(
            supervisor=dict(claude_base, profile='ordinary', profiles=presets)))
        self.assertEqual(cfg.supervisor_actor.profile, 'ordinary')
        self.assertEqual(cfg.supervisor_actor.preset('ordinary'),
                         SupervisorProfile('claude', 'anthropic', 'claude-opus-5-5', 'medium'))
        self.assertEqual(cfg.supervisor_actor.preset('escalation'),
                         SupervisorProfile('claude', 'anthropic', 'claude-opus-5-5', 'high'))
        # Custom ordinary configuration (e.g. effort = low or distinct models/CLIs) is supported.
        custom = dict(claude_base, model='claude-sonnet-5-5', effort='low', profile='ordinary',
                      profiles={
                          'ordinary': {'kind': 'claude', 'model': 'claude-sonnet-5-5',
                                       'effort': 'low'},
                          'escalation': {'kind': 'codex', 'model': 'gpt-6.1-sol',
                                         'effort': 'high'},
                      })
        cfg_custom = config.parse_config(with_roles(supervisor=custom))
        self.assertEqual(cfg_custom.supervisor_actor.preset('ordinary'),
                         SupervisorProfile('claude', 'anthropic', 'claude-sonnet-5-5', 'low'))
        self.assertEqual(cfg_custom.supervisor_actor.preset('escalation'),
                         SupervisorProfile('codex', 'openai', 'gpt-6.1-sol', 'high'))
        # Overlay loads [roles.supervisor.profiles.*] and profile cleanly.
        with tempfile.TemporaryDirectory() as tmp:
            local = Path(tmp) / 'config.local.toml'
            local.write_text(
                '[roles.supervisor]\n'
                'name = "codex-supervisor"\nkind = "codex"\nprovider = "openai"\n'
                'model = "gpt-6.1-sol"\neffort = "medium"\nprofile = "ordinary"\n\n'
                '[roles.supervisor.profiles.ordinary]\neffort = "medium"\n\n'
                '[roles.supervisor.profiles.escalation]\neffort = "high"\n')
            cfg_ov = devloop_project.load(local)
        self.assertEqual(cfg_ov.supervisor_actor.profile, 'ordinary')
        self.assertEqual(cfg_ov.supervisor_actor.preset('ordinary'),
                         SupervisorProfile('codex', 'openai', 'gpt-6.1-sol', 'medium'))
        self.assertEqual(cfg_ov.supervisor_actor.preset('escalation'),
                         SupervisorProfile('codex', 'openai', 'gpt-6.1-sol', 'high'))
        # Internal agent profiles (preflight, implementer, reviewers) stay untouched and follow
        # their own rules (e.g. internal fallback efforts below high are still rejected even while
        # supervisor ordinary uses effort = "medium").
        base_cfg = config.parse_config(DATA)
        self.assertEqual(cfg.agents, base_cfg.agents)
        self.assertEqual(cfg.preflight, base_cfg.preflight)
        self.assertEqual(cfg.implementer, base_cfg.implementer)
        self.assertEqual(cfg.reviewers, base_cfg.reviewers)
        agents_low_fb = dict(DATA['agents'])
        agents_low_fb['claude'] = dict(
            DATA['agents']['claude'],
            fallback_models=[{'model': 'claude-sonnet-5-5', 'model_label': 'Claude Sonnet 5.5',
                              'effort': 'medium'}])
        with self.assertRaisesRegex(ConfigError, 'not allowed for a fallback'):
            config.parse_config(dict(with_roles(
                supervisor=dict(claude_base, profile='ordinary', profiles=presets)),
                agents=agents_low_fb))
        # Invalid/unsupported preset configurations stop devloop at startup.
        for bad, error in (
                (dict(claude_base, profiles='ordinary'), 'profiles: expected a table'),
                (dict(claude_base, profiles={'BadName': {'effort': 'medium'}}),
                 'invalid profile name'),
                (dict(claude_base, profiles={'ordinary': {}}), 'must declare at least one'),
                (dict(claude_base, profiles={'ordinary': {'extra': 'medium'}}),
                 "unknown key 'extra'"),
                (dict(claude_base, profiles={'ordinary': {'effort': ''}}), 'must not be empty'),
                (dict(claude_base, profiles={'ordinary': {'effort': 'xhigh'}}),
                 "not supported by CLI 'claude'"),
                (dict(claude_base, profiles={'escalation': {'model': 'gpt-6.1-sol',
                                                            'effort': 'high'}}),
                 "not compatible with CLI 'claude'"),
                (dict(claude_base, profiles={'escalation': {'kind': 'codex', 'effort': 'high'}}),
                 "changing kind to 'codex' requires model"),
                (dict(claude_base, profiles={
                    'ordinary': {'effort': 'medium'},
                    'escalation': {'model': 'claude-sonnet-5-5', 'effort': 'high'}}),
                 'must declare model explicitly'),
                (dict(claude_base, profiles={
                    'ordinary': {'effort': 'medium'},
                    'escalation': {'kind': 'codex', 'model': 'gpt-6.1-sol', 'effort': 'high'}}),
                 'must declare kind and model explicitly'),
                (dict(claude_base, provider='proxy', model='deployment-alpha', profiles={
                    'ordinary': {'kind': 'claude', 'model': 'deployment-alpha',
                                 'effort': 'medium'},
                    'escalation': {'kind': 'codex', 'model': 'gpt-6.1-sol', 'effort': 'high'}}),
                 'must declare provider explicitly'),
                (dict(claude_base, provider='proxy', model='deployment-alpha', profiles={
                    'ordinary': {'model': 'deployment-alpha', 'effort': 'medium'},
                    'escalation': {'provider': 'anthropic', 'model': 'claude-opus-5-5',
                                   'effort': 'high'}}),
                 'must declare provider explicitly'),
                (dict(claude_base, profile='missing', profiles=presets),
                 "unknown preset profile 'missing'"),
                (dict(claude_base, profile='ordinary'),
                 "unknown preset profile 'ordinary'"),
                (dict(claude_base, effort='high', profile='ordinary', profiles=presets),
                 "does not match preset 'ordinary'")):
            with self.subTest(bad=bad), self.assertRaisesRegex(ConfigError, error):
                config.parse_config(with_roles(supervisor=bad))
        # Custom provider preserved across cross-CLI round trip when declared explicitly on the
        # custom-provider preset, and inherited cleanly when shared on the same CLI.
        proxy_presets = {
            'ordinary': {'kind': 'claude', 'provider': 'proxy', 'model': 'deployment-alpha',
                         'effort': 'medium'},
            'escalation': {'kind': 'codex', 'model': 'gpt-6.1-sol', 'effort': 'high'},
        }
        cfg_proxy_ord = config.parse_config(with_roles(supervisor={
            'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'proxy',
            'model': 'deployment-alpha', 'effort': 'medium', 'profile': 'ordinary',
            'profiles': proxy_presets,
        }))
        self.assertEqual(cfg_proxy_ord.supervisor_actor.preset('ordinary'),
                         SupervisorProfile('claude', 'proxy', 'deployment-alpha', 'medium'))
        cfg_proxy_esc = config.parse_config(with_roles(supervisor={
            'name': 'codex-supervisor', 'kind': 'codex', 'provider': 'openai',
            'model': 'gpt-6.1-sol', 'effort': 'high', 'profile': 'escalation',
            'profiles': proxy_presets,
        }))
        self.assertEqual(cfg_proxy_esc.supervisor_actor.preset('ordinary'),
                         SupervisorProfile('claude', 'proxy', 'deployment-alpha', 'medium'))
        cfg_same_proxy = config.parse_config(with_roles(supervisor={
            'name': 'claude-supervisor', 'kind': 'claude', 'provider': 'proxy',
            'model': 'deployment-alpha', 'effort': 'medium', 'profile': 'ordinary',
            'profiles': {'ordinary': {'effort': 'medium'}, 'escalation': {'effort': 'high'}},
        }))
        self.assertEqual(cfg_same_proxy.supervisor_actor.preset('escalation'),
                         SupervisorProfile('claude', 'proxy', 'deployment-alpha', 'high'))

    def test_the_actor_needs_its_role_app(self):
        without = {k: v for k, v in DATA['apps'].items() if k != 'supervisor'}
        with self.assertRaisesRegex(ConfigError, r'needs \[apps.supervisor\]'):
            config.parse_config(dict(with_roles(supervisor=dict(TABLE)), apps=without))
        # Declared without the actor, the app is only declared.
        self.assertIsNone(config.parse_config(dict(DATA, apps=DATA['apps'])).supervisor_actor)

    def test_no_agent_is_the_supervisor(self):
        agents = dict(DATA['agents'], **{'agy-supervisor': dict(DATA['agents']['agy'])})
        with self.assertRaisesRegex(ConfigError, 'not run by devloop'):
            config.parse_config(dict(with_roles(supervisor=dict(TABLE)), agents=agents))
        agents = dict(DATA['agents'], supervisor=dict(DATA['agents']['agy']))
        with self.assertRaisesRegex(ConfigError, 'agents.supervisor: .*reserved'):
            config.parse_config(dict(DATA, agents=agents))

    def test_the_role_app_is_its_own(self):
        apps_table = dict(DATA['apps'], supervisor={'app_id': DATA['apps']['claude']['app_id'],
                                                    'slug': 'x'})
        with self.assertRaisesRegex(ConfigError, 'each actor needs its own app'):
            config.parse_config(dict(DATA, apps=apps_table))


class IdentityTests(unittest.TestCase):
    def test_devloop_never_reads_the_supervisors_key(self):
        cfg = devloop_project.load()
        with tempfile.TemporaryDirectory() as tmp:
            for actor, app in cfg.apps.items():
                if actor != apps.SUPERVISOR:
                    key = Path(tmp) / f'{app.slug}.2026-11-19.private-key.pem'
                    key.write_text('k')
                    key.chmod(0o600)
            with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': tmp}):
                identities = apps.Identities.from_config(cfg)
        self.assertNotIn(apps.SUPERVISOR, identities.apps)
        self.assertIsNone(identities.login(apps.SUPERVISOR))
        self.assertNotIn(SUPERVISOR_APP, identities.agent_logins())

    def test_the_watcher_trusts_the_role_app_only_when_it_is_the_supervisor(self):
        self.assertNotIn(SUPERVISOR_APP, Trust.from_config(CFG).apps)
        self.assertIn(SUPERVISOR_APP, Trust.from_config(ROLE).apps)
        # #682: only the role app makes a comment a "supervisor comment"; the agent's app the
        # supervisor of AUTO signs with is shared with the agents' turns.
        self.assertEqual(Trust.from_config(ROLE).roles, {SUPERVISOR_APP: 'supervisor'})
        self.assertEqual(Trust.from_config(AUTO).roles, {})


class IdentityOfTheSupervisorTests(unittest.TestCase):
    def make(self, cfg):
        gh = FakeGH()
        return Dispatcher(cfg, gh, FakeWS(), FakeRunner(), log=lambda m: None,
                          identities=FakeIdentities(gh))

    def test_the_role_app_replaces_the_agents_app(self):
        role = self.make(ROLE)
        self.assertEqual(role._supervisor_login(), SUPERVISOR_APP)
        self.assertTrue(role._may_hold(SUPERVISOR_APP))
        self.assertFalse(role._may_hold(AGENT_APP))
        self.assertTrue(role._may_hold('brushtyler'))
        self.assertFalse(role._may_hold('stranger'))
        # With the agent key of before, the agent's app, as before.
        legacy = self.make(AUTO)
        self.assertEqual(legacy._supervisor_login(), AGENT_APP)
        self.assertTrue(legacy._may_hold(AGENT_APP))
        self.assertFalse(legacy._may_hold(SUPERVISOR_APP))
        self.assertIsNone(self.make(CFG)._supervisor_login())

    def test_the_role_app_admits_issues_of_trusted_users_and_of_devloop(self):
        d = self.make(ROLE)
        self.assertIn(SUPERVISOR_APP, d._admitters('brushtyler'))
        self.assertIn(SUPERVISOR_APP, d._admitters('codex-agent[bot]'))
        # An issue the supervisor opened with its app is one of devloop's.
        self.assertIn(SUPERVISOR_APP, d._admitters(SUPERVISOR_APP))
        self.assertTrue(d._devloop_author(SUPERVISOR_APP))
        self.assertEqual(d._admitters('stranger'), set(CFG.trusted_users))
        self.assertNotIn(AGENT_APP, d._admitters('brushtyler'))
        # Not the supervisor: the role app admits nothing and authors no devloop issue.
        legacy = self.make(AUTO)
        self.assertNotIn(SUPERVISOR_APP, legacy._admitters('brushtyler'))
        self.assertFalse(legacy._devloop_author(SUPERVISOR_APP))


class OwnPRTests(unittest.TestCase):
    def implemented(self, cfg, meta=None):
        gh = FakeGH()
        d = Dispatcher(cfg, gh, FakeWS(), FakeRunner(), log=lambda m: None)
        change = pr()
        if meta is not None:
            change.meta = meta
        return d._supervisor_implemented(change)

    def test_the_agent_key_of_before_compares_keys(self):
        self.assertTrue(self.implemented(dataclasses.replace(AUTO, supervisor=CFG.implementer)))
        self.assertFalse(self.implemented(AUTO))

    def test_the_actor_compares_the_agent_that_ran_never_the_key(self):
        # claude-supervisor is never a key of [agents], yet claude implemented the PR.
        self.assertTrue(self.implemented(OWN))
        self.assertFalse(self.implemented(ROLE))
        # The same model is the same agent, whatever the CLI.
        same_model = dataclasses.replace(ACTOR, model=CFG.agent(CFG.implementer).model)
        self.assertTrue(self.implemented(dataclasses.replace(ROLE, supervisor_actor=same_model)))

    def test_the_profile_in_the_marker_is_what_ran(self):
        profile = {'identity': None, 'kind': 'agy', 'model': 'gemini-4-argon-high',
                   'effort': 'high', 'args': []}
        meta = dict(pr().meta, profile=profile)
        self.assertTrue(self.implemented(ROLE, meta))
        self.assertFalse(self.implemented(OWN, meta))

    def test_an_agent_that_cannot_be_read_counts_as_the_supervisors(self):
        self.assertTrue(self.implemented(ROLE, dict(pr().meta, implementer='gone')))
        self.assertTrue(self.implemented(ROLE, dict(pr().meta, implementer='gone',
                                                    profile={'kind': 'codex'})))


class CommandTests(Case):
    def fail_review(self, d, label):
        self.assertEqual(self.tick(d), [('review', 100)])
        self.assertEqual(self.gh.labels[100], {label})

    def test_only_the_role_app_commands_as_the_supervisor(self):
        d = self.make(ROLE, crash(), raw_review())
        self.fail_review(d, SUPER)
        # The app of the agent that used to be the supervisor no longer counts.
        self.gh.command(100, '/devloop retry', login=AGENT_APP)
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.decisions(100), [])
        self.assertTrue(any(f'ignored `/devloop retry` by {AGENT_APP}' in line
                            for line in self.logs))
        self.gh.command(100, '/devloop retry', login=SUPERVISOR_APP)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        (decision,) = self.decisions(100)
        self.assertEqual((decision['by'], decision['outcome']), (SUPERVISOR_APP, 'applied'))

    def test_a_pr_of_the_supervisors_agent_goes_to_the_supervisor(self):
        # A retry is an escalation of process (#527): the role app decides it on its agent's
        # PRs too.
        d = self.make(OWN, crash(), raw_review())
        self.fail_review(d, SUPER)
        self.gh.command(100, '/devloop retry', login=SUPERVISOR_APP)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')


class AgentTokenTests(unittest.TestCase):
    def test_the_supervisors_app_is_not_exposed(self):
        # devloop token (ADR 0006, R6), which scripts/agent-token.py calls.
        for actor in ('supervisor', 'SUPERVISOR'):
            with self.subTest(actor=actor), \
                    mock.patch.object(cli, 'load') as load, \
                    mock.patch.object(token.subprocess, 'run') as run:
                with self.assertRaisesRegex(SystemExit, 'scripts/supervisor-token.py'):
                    cli.main(['token', actor, '--', 'gh', 'issue', 'comment', '76'])
                load.assert_not_called()
                run.assert_not_called()


class SupervisorTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = script('supervisor-token')

    def setUp(self):
        # The project's state_dir, with this repository's overlay (ADR 0006, R6): repo and [apps].
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        shutil.copy(devloop_project.OVERLAY, self.state / 'config.local.toml')
        # A GH_REPO of the environment running the tests would change what the script refuses.
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('GH_REPO', None)

    def test_permissions(self):
        state = self.script.STATE
        self.assertEqual(self.script.parse(['--', 'gh', 'x']),
                         (state, {'issues': 'write', 'pull_requests': 'write'}, ['gh', 'x']))
        self.assertEqual(self.script.parse(['--perm', 'issues=read', '--', 'gh', 'x']),
                         (state, {'issues': 'read'}, ['gh', 'x']))
        self.assertEqual(self.script.parse(['--state-dir', '/srv/p', '--', 'gh', 'x']),
                         (Path('/srv/p'), {'issues': 'write', 'pull_requests': 'write'},
                          ['gh', 'x']))
        # #643: the supervisor reads the CI with its app, read only and only when asked.
        self.assertEqual(self.script.parse(['--perm', 'actions=read', '--perm', 'checks=read',
                                            '--perm', 'statuses=read', '--', 'gh', 'x']),
                         (state, {'actions': 'read', 'checks': 'read', 'statuses': 'read'},
                          ['gh', 'x']))
        # #717: contents read, for the clone of a private repository, only when asked, never by
        # default.
        self.assertEqual(self.script.parse(['--perm', 'contents=read', '--', 'gh', 'x']),
                         (state, {'contents': 'read'}, ['gh', 'x']))
        self.assertNotIn('contents', self.script.DEFAULT)
        # The supervisor neither implements nor merges: no contents write, no other permission.
        for perm in ('contents=write', 'actions=write', 'checks=write',
                     'statuses=write', 'administration=write', 'metadata=write'):
            with self.subTest(perm=perm), self.assertRaisesRegex(SystemExit, 'not allowed'):
                self.script.parse(['--perm', perm, '--', 'gh', 'x'])
        for argv in ([], ['--'], ['--help'], ['gh', 'x'], ['--perm', '--', 'gh']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                self.script.parse(argv)

    def test_only_the_supervisors_key_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'brushtyler-devloop-supervisor.2026-11-18.private-key.pem'
            key.write_text('k')
            key.chmod(0o600)
            seen = {}

            def fake_run(command, env):
                seen.update(command=command, token=env['GH_TOKEN'])
                return SimpleNamespace(returncode=0)

            def token(app, permissions):
                seen.update(app=(app.app_id, app.slug, app.key_path), permissions=permissions)
                return 'sup-tok'
            with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': tmp, 'GH_TOKEN': 'op'}), \
                    mock.patch.object(self.script.AppAuth, 'token', token), \
                    mock.patch.object(self.script.subprocess, 'run', fake_run):
                self.assertEqual(self.script.main(['--state-dir', str(self.state), '--',
                                                   'gh', 'x']), 0)
        self.assertEqual(seen, {'command': ['gh', 'x'], 'token': 'sup-tok',
                                'app': (5824243, 'brushtyler-devloop-supervisor', key),
                                'permissions': {'issues': 'write', 'pull_requests': 'write'}})

    def test_an_issue_opens_through_rest_with_issues_write_alone(self):
        # #1230: the command of the runbook mints a token of the project's repository with
        # issues=write alone, no contents, runs the POST of REST as given (no GraphQL of gh
        # issue create), checks its title and body, and returns the exit of a denial as is.
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'brushtyler-devloop-supervisor.2026-11-18.private-key.pem'
            key.write_text('k')
            key.chmod(0o600)
            body = Path(tmp) / 'body.md'
            body.write_text('Problem seen in the logs.\n')
            command = ['gh', 'api', '-X', 'POST', 'repos/{owner}/{repo}/issues',
                       '-f', 'title=Offline preparation', '-F', f'body=@{body}',
                       '--jq', '.number, .html_url']
            seen = {}

            def fake_run(command, env):
                seen.update(command=command, repo=env['GH_REPO'])
                return SimpleNamespace(returncode=seen['exit'])

            def token(app, permissions):
                seen.update(repo_of_token=app.repo, permissions=permissions)
                return 'sup-tok'
            argv = ['--state-dir', str(self.state), '--perm', 'issues=write', '--', *command]
            with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': tmp}), \
                    mock.patch.object(self.script.AppAuth, 'token', token), \
                    mock.patch.object(self.script.subprocess, 'run', fake_run):
                for exit in (0, 1):  # gh exits 1 on a 403 of the endpoint
                    with self.subTest(exit=exit):
                        seen.clear()
                        seen['exit'] = exit
                        self.assertEqual(self.script.main(argv), exit)
                        self.assertEqual(seen, {'exit': exit, 'command': command,
                                                'repo': 'brushtyler/ssdlc',
                                                'repo_of_token': 'brushtyler/ssdlc',
                                                'permissions': {'issues': 'write'}})
                # The title and the body file pass the check of the details of the host.
                for title, text in (('title=see /home/devloop/run.log', 'ok\n'),
                                    ('title=ok', 'see /var/lib/devloop/state\n')):
                    body.write_text(text)
                    rest = [a if not a.startswith('title=') else title for a in command]
                    with self.subTest(title=title), mock.patch.object(
                            self.script.subprocess, 'run') as run, \
                            self.assertRaisesRegex(SystemExit, 'details of the host'):
                        self.script.main(['--state-dir', str(self.state), '--perm',
                                          'issues=write', '--', *rest])
                    run.assert_not_called()

    def test_the_repository_is_the_projects(self):
        # ADR 0006, R6: repo and the app come from the overlay of the state_dir given.
        (self.state / 'config.local.toml').write_text(
            (self.state / 'config.local.toml').read_text(encoding='utf-8').replace(
                'repo = "brushtyler/ssdlc"', 'repo = "brushtyler/widget"'), encoding='utf-8')
        cfg = self.script.load_config(self.state)
        self.assertEqual(cfg.repo, 'brushtyler/widget')
        self.assertEqual(cfg.apps[apps.SUPERVISOR].slug, 'brushtyler-devloop-supervisor')

    def test_gh_acts_on_the_projects_repository_not_on_the_clones(self):
        # #571: with the source apart, the supervisor runs the script from its clone of the
        # source, whose origin is not the project's repository; gh would pick the origin.
        overlay = self.state / 'config.local.toml'
        overlay.write_text(overlay.read_text(encoding='utf-8').replace(
            'repo = "brushtyler/ssdlc"', 'repo = "acme/widget"'), encoding='utf-8')
        with tempfile.TemporaryDirectory() as tmp:
            key = Path(tmp) / 'brushtyler-devloop-supervisor.2026-11-18.private-key.pem'
            key.write_text('k')
            key.chmod(0o600)
            for given in (None, 'acme/widget', 'ACME/Widget', 'github.com/acme/widget'):
                seen = {}

                def fake_run(command, env):
                    seen['repo'] = env.get('GH_REPO')
                    return SimpleNamespace(returncode=0)
                environ = {'DEVLOOP_APP_KEY_DIR': tmp}
                if given:
                    environ['GH_REPO'] = given
                with self.subTest(given=given), mock.patch.dict(os.environ, environ), \
                        mock.patch.object(self.script.AppAuth, 'token', return_value='sup-tok'), \
                        mock.patch.object(self.script.subprocess, 'run', fake_run):
                    self.assertEqual(self.script.main(['--state-dir', str(self.state), '--',
                                                       'gh', 'issue', 'view', '1']), 0)
                    self.assertEqual(seen, {'repo': 'acme/widget'})
            # A GH_REPO naming another repository, the source's for example, is refused before
            # any key is read: the token would not reach it.
            with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': tmp,
                                              'GH_REPO': 'brushtyler/devloop'}), \
                    mock.patch.object(self.script, 'find_key') as find, \
                    mock.patch.object(self.script.AppAuth, 'token') as mint, \
                    mock.patch.object(self.script.subprocess, 'run') as run:
                with self.assertRaisesRegex(SystemExit, 'GH_REPO=brushtyler/devloop is not the '
                                            "project's repository acme/widget"):
                    self.script.main(['--state-dir', str(self.state), '--', 'gh', 'x'])
                find.assert_not_called()
                mint.assert_not_called()
                run.assert_not_called()

    def test_no_key_in_an_agents_environment(self):
        # devloop's agents run with a key directory without keys: they cannot mint it.
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': tmp}), \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaises(FileNotFoundError):
                self.script.main(['--state-dir', str(self.state), '--', 'gh', 'x'])
            run.assert_not_called()

    def test_without_the_app_it_refuses(self):
        cfg = dataclasses.replace(CFG, apps={k: v for k, v in CFG.apps.items()
                                             if k != apps.SUPERVISOR})
        with mock.patch.object(self.script, 'load_config', return_value=cfg), \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, r'no \[apps.supervisor\]'):
                self.script.main(['--', 'gh', 'x'])
            run.assert_not_called()


class IssueCreationRunbookTests(unittest.TestCase):
    """The runbook of the supervisor opens issues through REST (#1230). Here, not in
    ``tests/test_ops_runbooks.py``, whose test methods are those of its inventory."""

    def test_the_supervisor_opens_issues_through_rest_with_issues_write_alone(self):
        # gh issue create reads the default branch through GraphQL, which the token of the
        # role app does not read; the POST of REST needs issues=write only. A denial is
        # reported, and an uncertain creation is looked for before a retry.
        runbook = ROOT / 'docs' / 'devloop' / 'roles' / 'supervisor.md'
        supervisor = ' '.join(runbook.read_text(encoding='utf-8').split())
        github = supervisor.split(' ## GitHub ')[1].split(' ## ')[0]
        for phrase in ('never with `gh issue create`', '`repository.defaultBranchRef`',
                       '`Resource not accessible by integration`',
                       "--perm issues=write -- gh api -X POST 'repos/{owner}/{repo}/issues'",
                       "-f title='<TITLE>' -F body=@<FILE>",
                       'Never ask the token for more (`contents` included)',
                       'report it as for any error of GitHub (below)',
                       'Before you retry a creation whose outcome is uncertain',
                       "'repos/{owner}/{repo}/issues?state=all&sort=created&direction=desc",
                       'select(.title == "<TITLE>")', 'create nothing again',
                       'Retry the `POST` only when none is there',
                       'A prerequisite written in the text becomes a native block',
                       'Without the coordinator'):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, github)
        # The REST path asks no permission on the contents, and the denial goes to the
        # paragraph that already rules the errors of GitHub.
        rest = github.split('Open an issue with the REST API')[1].split('Before you retry')[0]
        self.assertNotIn('contents=', rest)
        self.assertIn('write nothing on GitHub in another way', github)
        # A failed search is no "none there": it never allows a new POST.
        self.assertIn('exits with `0` and prints nothing', github)
        self.assertIn('A search that fails (any other exit, a denial included) tells nothing: '
                      'retry nothing', github)

    def test_the_search_before_a_retry_reads_every_page(self):
        # The issue created without its answer has 130 issues opened after it: on the second
        # page with per_page=100. The search of the runbook, run against a listing that gives
        # gh its pages as GitHub does, finds it only because it reads every page.
        text = (ROOT / 'docs' / 'devloop' / 'roles' / 'supervisor.md').read_text(encoding='utf-8')
        retry = text.split('**Before you retry a creation whose outcome is uncertain**')[1]
        block = retry.split('```bash\n')[1].split('```')[0]
        words = shlex.split(block.replace('\\\n', ' '))
        gh = words[words.index('--') + 1:]
        self.assertEqual(gh[:2], ['gh', 'api'])
        self.assertIn('--perm', words)
        self.assertEqual(words[words.index('--perm') + 1], 'issues=read')
        title = 'Offline preparation of the host'
        bot = 'brushtyler-devloop-supervisor[bot]'
        issues = [{'number': 2000 - i, 'title': f'Other {i}', 'user': {'login': 'someone'},
                   'html_url': f'https://github.com/o/r/issues/{2000 - i}'} for i in range(130)]
        issues.append({'number': 1870, 'title': title, 'user': {'login': bot},
                       'html_url': 'https://github.com/o/r/issues/1870'})
        issues += [{'number': 1869 - i, 'title': f'Older {i}', 'user': {'login': 'someone'},
                    'html_url': ''} for i in range(50)]

        def search(args):
            """What gh api prints: each page read through the filter of --jq."""
            endpoint = next(a for a in args[2:] if a.startswith('repos/'))
            query = dict(p.split('=') for p in endpoint.split('?')[1].split('&'))
            self.assertEqual((query['state'], query['sort'], query['direction']),
                             ('all', 'created', 'desc'))
            self.assertNotIn('page', query)
            size = int(query['per_page'])
            pages = [issues[i:i + size] for i in range(0, len(issues), size)]
            jq = args[args.index('--jq') + 1]
            wanted = re.fullmatch(r'\.\[\] \| select\(\.title == "<TITLE>"\) \| '
                                  r'"\\\(\.number\) \\\(\.user\.login\) \\\(\.html_url\)"', jq)
            self.assertIsNotNone(wanted, jq)
            read = pages if '--paginate' in args else pages[:1]
            return [f"{i['number']} {i['user']['login']} {i['html_url']}"
                    for page in read for i in page if i['title'] == title]

        self.assertEqual(search(gh), [f'1870 {bot} https://github.com/o/r/issues/1870'])
        # The same search without --paginate reads the first page only and misses it.
        self.assertEqual(search([a for a in gh if a != '--paginate']), [])


if __name__ == '__main__':
    unittest.main()
