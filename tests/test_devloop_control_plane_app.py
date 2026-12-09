"""The app of the control plane (ADR 0013, point 2, #937): recognition, token and trust.

- ``[apps.control-plane]`` of the overlay of each project declares the app, off by default:
  devloop reads no key of it and never acts with it; ``devloop token`` does not expose it.
- ``scripts/control-plane-token.py`` mints its tokens as ``scripts/supervisor-token.py`` does:
  ``issues`` and ``pull_requests`` in writing; ``actions``, ``checks``, ``statuses`` and
  ``contents`` read only, and only with an explicit ``--perm``; never ``contents`` nor ``actions``
  in writing; ``--check`` of the permissions against ``ops/github/control-plane.json``.
- With the table, ``devloop watch`` reports its issues, PRs and comments as a trusted provenance
  (``control-plane comment``), never as one of devloop's apps nor as a writer of its records.
- Its ``/devloop`` commands count for nothing, with the table alone or without it: its retry
  counts only with ``[delegations] control_plane`` too (#953,
  ``test_devloop_control_plane_retry``), and so do its fix and recheck (#976,
  ``test_devloop_control_plane_fix_recheck``); the other technical unblocks of point 3 are
  #954.
"""

import contextlib
import dataclasses
import importlib.util
import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import devloop.__main__ as cli
from devloop import apps, token, watch
from devloop.config import AppConfig, ConfigError
from helpers import devloop_project
from test_devloop_grant_round import OFF, REASON, GrantCase, ci_round
from test_devloop_supervision import HUMAN, STRICT, Case, crash
from test_devloop import raw_review
from test_devloop_watch import Harness, OPERATOR, STRANGER

ROOT = Path(__file__).resolve().parents[1]
SLUG = 'brushtyler-devloop-control-plane'
LOGIN = f'{SLUG}[bot]'
APP_ID = 6060606
SECRET = 'ghs_control-plane-token-never-printed'
TABLE = f'\n[apps.control-plane]\napp_id = {APP_ID}\nslug = "{SLUG}"\n'
# The unblocks of point 3, the new /devloop resume among them: none counts from the app here.
COMMANDS = ('/devloop retry', '/devloop recheck', '/devloop fix ' + REASON,
            '/devloop grant-round ' + REASON, '/devloop resume ' + REASON)


def script():
    spec = importlib.util.spec_from_file_location('control_plane_token',
                                                  ROOT / 'scripts/control-plane-token.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def manifest():
    return json.loads((ROOT / 'ops/github/control-plane.json').read_text(encoding='utf-8'))


def with_app(cfg):
    """``cfg`` with ``[apps.control-plane]``."""
    return dataclasses.replace(cfg, apps=dict(cfg.apps, **{
        apps.CONTROL_PLANE: AppConfig(app_id=APP_ID, slug=SLUG)}))


class StateCase(unittest.TestCase):
    """A state_dir with this repository's overlay, with the table or without, and a key_dir with
    the key of the app."""

    @classmethod
    def setUpClass(cls):
        cls.script = script()

    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        self.overlay(table=True)
        self.keys = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.keys)
        self.key = self.keys / f'{SLUG}.2026-12-08.private-key.pem'
        self.key.write_text('k')
        self.key.chmod(0o600)
        environ = mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': str(self.keys)})
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('GH_REPO', None)

    def overlay(self, table):
        text = devloop_project.OVERLAY.read_text(encoding='utf-8')
        (self.state / 'config.local.toml').write_text(text + (TABLE if table else ''),
                                                      encoding='utf-8')

    def cfg(self):
        return self.script.load_config(self.state)


class ConfigTests(StateCase):
    def test_the_table_is_off_by_default(self):
        self.overlay(table=False)
        self.assertNotIn(apps.CONTROL_PLANE, self.cfg().apps)
        self.assertNotIn(apps.CONTROL_PLANE, devloop_project.load().apps)

    def test_the_table_declares_the_app_and_devloop_never_acts_with_it(self):
        cfg = self.cfg()
        self.assertEqual(cfg.apps[apps.CONTROL_PLANE], AppConfig(app_id=APP_ID, slug=SLUG))
        self.assertFalse(apps.used(cfg, apps.CONTROL_PLANE))
        # devloop's identities read no key of it: the key_dir of devloop has none.
        with tempfile.TemporaryDirectory() as empty:
            for app in cfg.apps.values():
                if app.slug != SLUG:
                    key = Path(empty) / f'{app.slug}.2026-12-08.private-key.pem'
                    key.write_text('k')
                    key.chmod(0o600)
            with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': empty}):
                identities = apps.Identities.from_config(cfg)
        self.assertNotIn(apps.CONTROL_PLANE, identities.apps)
        self.assertIsNone(identities.login(apps.CONTROL_PLANE))
        self.assertNotIn(LOGIN, identities.agent_logins())

    def test_no_agent_may_be_called_as_it(self):
        raw = devloop_project.data()
        raw['agents']['control-plane'] = dict(next(iter(raw['agents'].values())))
        with self.assertRaisesRegex(ConfigError, "reserved to devloop's own app"):
            devloop_project.config.parse_config(raw)

    def test_devloop_token_does_not_expose_it(self):
        with mock.patch.object(cli, 'load') as load, \
                mock.patch.object(token.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, "unknown actor 'control-plane'"):
                cli.main(['token', 'control-plane', '--', 'gh', 'issue', 'comment', '76'])
            load.assert_not_called()
            run.assert_not_called()


class TokenTests(StateCase):
    def test_permissions(self):
        state = self.script.STATE
        default = {'issues': 'write', 'pull_requests': 'write'}
        self.assertEqual(self.script.parse(['--', 'gh', 'x']), (state, default, ['gh', 'x']))
        # Reads only with an explicit --perm, never in the default.
        for perm in ('actions=read', 'checks=read', 'statuses=read', 'contents=read',
                     'issues=read', 'pull_requests=read', 'metadata=read'):
            name, level = perm.split('=')
            with self.subTest(perm=perm):
                self.assertEqual(self.script.parse(['--perm', perm, '--', 'gh', 'x']),
                                 (state, {name: level}, ['gh', 'x']))
        for name in ('actions', 'checks', 'statuses', 'contents'):
            self.assertNotIn(name, default)
        # Never contents nor actions in writing, nor anything above the manifest.
        for perm in ('contents=write', 'actions=write', 'checks=write', 'statuses=write',
                     'workflows=write', 'administration=read', 'metadata=write', 'issues=admin'):
            with self.subTest(perm=perm), self.assertRaisesRegex(SystemExit, 'not allowed'):
                self.script.parse(['--perm', perm, '--', 'gh', 'x'])
        for argv in ([], ['--'], ['--help'], ['gh', 'x'], ['--perm', '--', 'gh'],
                     ['--other', '--', 'gh']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                self.script.parse(argv)

    def test_the_allowed_permissions_are_those_of_the_manifest(self):
        granted = manifest()['default_permissions']
        self.assertEqual(set(self.script.ALLOWED), set(granted))
        for name, levels in self.script.ALLOWED.items():
            self.assertIn(granted[name], levels, name)
            self.assertLessEqual(levels, {'read', 'write'} if granted[name] == 'write'
                                 else {'read'}, name)
        self.assertEqual({k for k, v in granted.items() if v == 'write'},
                         {'issues', 'pull_requests'})
        self.assertEqual(self.script.MANIFEST, ROOT / 'ops/github/control-plane.json')

    def test_only_its_key_is_read_and_the_token_is_never_printed(self):
        other = self.keys / 'brushtyler-devloop-supervisor.2026-12-08.private-key.pem'
        other.write_text('s')
        other.chmod(0o600)
        seen = {}

        def fake_run(command, env):
            seen.update(command=command, token=env['GH_TOKEN'], repo=env['GH_REPO'],
                        leaked={k for k in ('GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN') if k in env})
            return SimpleNamespace(returncode=3)

        def mint(app, permissions):
            seen.update(app=(app.app_id, app.slug, app.key_path, app.repo),
                        permissions=permissions)
            return SECRET
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {'GH_TOKEN': 'op', 'GITHUB_TOKEN': 'op2'}), \
                mock.patch.object(self.script.AppAuth, 'token', mint), \
                mock.patch.object(self.script.subprocess, 'run', fake_run), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = self.script.main(['--state-dir', str(self.state), '--perm', 'checks=read',
                                     '--', 'gh', 'pr', 'checks', '1'])
        self.assertEqual(code, 3)
        self.assertEqual(seen, {'command': ['gh', 'pr', 'checks', '1'], 'token': SECRET,
                                'repo': 'brushtyler/ssdlc', 'leaked': set(),
                                'app': (APP_ID, SLUG, self.key, 'brushtyler/ssdlc'),
                                'permissions': {'checks': 'read'}})
        self.assertEqual(out.getvalue() + err.getvalue(), '')
        self.assertNotRegex((ROOT / 'scripts/control-plane-token.py').read_text(),
                            r'\bprint\(|sys\.std(out|err)')

    def test_a_refused_permission_mints_nothing(self):
        with mock.patch.object(self.script.AppAuth, 'token') as mint, \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, 'actions=write is not allowed'):
                self.script.main(['--state-dir', str(self.state), '--perm', 'actions=write',
                                  '--', 'gh', 'x'])
            mint.assert_not_called()
            run.assert_not_called()

    def test_without_the_table_it_refuses(self):
        self.overlay(table=False)
        for argv in (['--state-dir', str(self.state), '--', 'gh', 'x'],
                     ['--state-dir', str(self.state), '--check']):
            with self.subTest(argv=argv), \
                    mock.patch.object(self.script.AppAuth, 'token') as mint, \
                    mock.patch.object(self.script.subprocess, 'run') as run:
                with self.assertRaisesRegex(SystemExit, r'no \[apps.control-plane\]'):
                    self.script.main(argv)
                mint.assert_not_called()
                run.assert_not_called()

    def test_another_repository_is_refused_before_any_key(self):
        with mock.patch.dict(os.environ, {'GH_REPO': 'brushtyler/devloop'}), \
                mock.patch.object(self.script, 'find_key') as find, \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, 'GH_REPO=brushtyler/devloop is not'):
                self.script.main(['--state-dir', str(self.state), '--', 'gh', 'x'])
            find.assert_not_called()
            run.assert_not_called()

    def test_a_text_with_a_detail_of_the_host_is_refused(self):
        with mock.patch.object(self.script, 'find_key') as find, \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaises(SystemExit):
                self.script.main(['--state-dir', str(self.state), '--', 'gh', 'issue',
                                  'comment', '1', '--body', 'see /home/devloop/devloop/run.log'])
            find.assert_not_called()
            run.assert_not_called()


class CheckTests(StateCase):
    def run_check(self, installed, public=True):
        out = io.StringIO()
        with mock.patch.object(self.script.AppAuth, 'installation_permissions',
                               return_value=(42, dict(installed))), \
                mock.patch.object(self.script.AppAuth, 'token') as mint, \
                mock.patch.object(apps, 'repo_public', return_value=public), \
                mock.patch.object(self.script.subprocess, 'run') as run:
            code = self.script.main(['--state-dir', str(self.state), '--check'], out=out)
            mint.assert_not_called()
            run.assert_not_called()
        return code, out.getvalue()

    def test_the_installation_with_the_manifest_passes(self):
        code, out = self.run_check(manifest()['default_permissions'])
        self.assertEqual(code, 0, out)
        self.assertIn(f'control-plane: {LOGIN}, installation 42 on brushtyler/ssdlc: ', out)
        self.assertIn('control-plane: manifest ops/github/control-plane.json: ', out)
        self.assertTrue(out.endswith('control-plane: the installation has the permissions the '
                                     'role needs\n'), out)

    def test_a_permission_missing_or_more_is_reported(self):
        granted = manifest()['default_permissions']
        code, out = self.run_check(dict(granted, issues='read'))
        self.assertEqual(code, 1)
        self.assertIn('control-plane: error: issues=write of the manifest is read', out)
        code, out = self.run_check(dict(granted, contents='write'))
        self.assertEqual(code, 0, out)
        self.assertIn('control-plane: warning: contents=write on the installation is more than '
                      'the manifest (contents=read)', out)
        missing = {k: v for k, v in granted.items() if k != 'contents'}
        self.assertEqual(self.run_check(missing, public=True)[0], 0)
        self.assertEqual(self.run_check(missing, public=False)[0], 1)

    def test_check_takes_no_command_and_no_permission(self):
        self.assertEqual(self.script.parse_check(['--state-dir', '/srv/p', '--check']),
                         Path('/srv/p'))
        for argv in (['--check', '--', 'gh', 'x'], ['--perm', 'issues=read', '--check']):
            with self.subTest(argv=argv), self.assertRaisesRegex(SystemExit, 'mints no token'):
                self.script.parse_check(argv)


class WatchTests(StateCase):
    """``devloop watch``: a trusted provenance with the table, an untrusted author without."""

    def news(self, trust):
        h = Harness(self, trust=trust)
        h.gh.add_issue(5)
        h.gh.add_pr(10, author=OPERATOR)
        h.run(timeout=1)
        h.out.clear()
        h.gh.add_issue(620, author=LOGIN, title='Run rossa su main')
        h.gh.comment(801, 5, LOGIN, '> [!NOTE]\n> **Agent:** piano di controllo\n\nNota')
        h.gh.comment(802, 10, LOGIN, '/devloop retry')
        self.assertEqual(h.run(timeout=1)[0], 0)
        return h

    def test_without_the_table_nothing_changes(self):
        self.overlay(table=False)
        trust = watch.Trust.from_config(self.cfg())
        self.assertFalse(trust.trusted(LOGIN))
        self.assertEqual(trust.roles.get(LOGIN), None)
        h = self.news(trust)
        self.assertEqual(h.lines(), ['new issue #620 by an untrusted author (ignored)'])

    def test_with_the_table_its_comments_are_a_trusted_provenance(self):
        cfg = self.cfg()
        trust = watch.Trust.from_config(cfg)
        self.assertTrue(trust.trusted(LOGIN))
        self.assertEqual(trust.roles[LOGIN], 'control-plane')
        # Never a writer of devloop's records, never one of devloop's apps.
        self.assertNotIn(LOGIN, trust.writers.values())
        self.assertNotIn(LOGIN, trust.devloop)
        for actor in ('dispatcher', 'claude', apps.CONTROL_PLANE):
            self.assertFalse(trust.wrote(LOGIN, actor), actor)
        # It admits nothing: on its issue only the trusted users' agent:ready counts.
        self.assertEqual(trust.ready_admitters(LOGIN), set(cfg.trusted_users))
        self.assertNotIn(LOGIN, trust.ready_admitters(OPERATOR))
        h = self.news(trust)
        self.assertEqual(h.lines(), ['new issue #620 [] Run rossa su main',
                                     f'issue #5 control-plane comment by {LOGIN}: Nota',
                                     f'PR #10 control-plane comment by {LOGIN}: /devloop retry'])
        self.assertFalse(trust.trusted(STRANGER))


class RetryCommandTests(Case):
    """A ``/devloop`` command of the app on an escalation to the operator: ignored as an
    untrusted author's, with the table and without."""

    def test_its_commands_are_ignored(self):
        for cfg in (STRICT, with_app(STRICT)):
            for text in COMMANDS:
                with self.subTest(table=apps.CONTROL_PLANE in cfg.apps, command=text):
                    d = self.make(cfg, crash(), raw_review())
                    self.assertEqual(self.tick(d), [('review', 100)])
                    self.assertEqual(self.gh.labels[100], {HUMAN})
                    self.gh.command(100, text, login=LOGIN)
                    self.assertNotIn(('supervise', 100), self.tick(d))
                    self.assertEqual(self.decisions(100), [])
                    self.assertEqual(self.gh.labels[100], {HUMAN})

    def test_the_same_retry_of_the_operator_applies(self):
        # The control of the test above: the escalation answers a trusted user's retry.
        d = self.make(with_app(STRICT), crash(), raw_review())
        self.assertEqual(self.tick(d), [('review', 100)])
        self.gh.command(100, '/devloop retry', login=OPERATOR)
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')


class GrantRoundCommandTests(GrantCase):
    def test_its_grant_round_is_ignored(self):
        for cfg in (OFF, with_app(OFF)):
            with self.subTest(table=apps.CONTROL_PLANE in cfg.apps):
                d = self.make(cfg)
                self.at_limit(d, ci_round())
                self.gh.command(100, '/devloop grant-round ' + REASON, login=LOGIN)
                self.assertNotIn(('supervise', 100), self.tick(d))
                self.assertEqual(self.decisions(100), [])
                self.assertEqual(d.ledger.journal.operator_grants(), [])


if __name__ == '__main__':
    unittest.main()
