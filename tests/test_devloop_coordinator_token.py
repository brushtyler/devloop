"""``scripts/coordinator-token.py`` (#549): the coordinator mints the tokens of its role app.

As ``scripts/supervisor-token.py`` does for the supervisor: ``repo`` and ``[apps.coordinator]``
from the overlay of the state_dir given with ``--state-dir``, only the coordinator's key from
its own key_dir, only ``issues`` and ``pull_requests`` and the reads of its manifest
(``actions``, ``checks``, ``statuses``, ``metadata``), and the token only in ``GH_TOKEN``,
never printed. ``devloop token`` (``scripts/agent-token.py``) does not expose the app.

Since #938 (ADR 0013, step 5) the role is retired: an overlay with ``[apps.coordinator]`` is
refused, and one without it has no app of the coordinator, so the script mints no token. The
script, with these tests, is removed by #966.
"""

import dataclasses
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import devloop.__main__ as cli
from devloop import apps, token
from helpers import devloop_project
from test_devloop import CFG

ROOT = Path(__file__).resolve().parents[1]
SLUG = 'brushtyler-devloop-coordinator'
APP_ID = 7777777


def script():
    spec = importlib.util.spec_from_file_location('coordinator_token',
                                                  ROOT / 'scripts/coordinator-token.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class CoordinatorTokenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.script = script()

    def setUp(self):
        # The project's state_dir, with this repository's overlay (ADR 0006, R6) and the
        # coordinator's app.
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.state)
        overlay = devloop_project.OVERLAY.read_text(encoding='utf-8')
        (self.state / 'config.local.toml').write_text(
            overlay + f'\n[apps.coordinator]\napp_id = {APP_ID}\nslug = "{SLUG}"\n',
            encoding='utf-8')
        self.keys = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.keys)
        self.key = self.keys / f'{SLUG}.2026-11-22.private-key.pem'
        self.key.write_text('k')
        self.key.chmod(0o600)
        # A GH_REPO of the environment running the tests would change what the script refuses.
        environ = mock.patch.dict(os.environ)
        environ.start()
        self.addCleanup(environ.stop)
        os.environ.pop('GH_REPO', None)

    def test_permissions(self):
        state = self.script.STATE
        default = {'issues': 'write', 'pull_requests': 'write'}
        self.assertEqual(self.script.parse(['--', 'gh', 'x']), (state, default, ['gh', 'x']))
        self.assertEqual(self.script.parse(['--state-dir', '/srv/p', '--', 'gh', 'x']),
                         (Path('/srv/p'), default, ['gh', 'x']))
        # The reads of the manifest, for the diagnosis of the CI.
        for perm in ('issues=read', 'pull_requests=read', 'actions=read', 'checks=read',
                     'statuses=read', 'metadata=read'):
            name, level = perm.split('=')
            with self.subTest(perm=perm):
                self.assertEqual(self.script.parse(['--perm', perm, '--', 'gh', 'x']),
                                 (state, {name: level}, ['gh', 'x']))
        # #717: contents read, for the clone of a private repository, only when asked.
        self.assertEqual(self.script.parse(['--perm', 'contents=read', '--', 'gh', 'x']),
                         (state, {'contents': 'read'}, ['gh', 'x']))
        self.assertNotIn('contents', default)
        # The coordinator neither implements nor merges: nothing above its manifest.
        for perm in ('contents=write', 'actions=write', 'checks=write',
                     'statuses=write', 'administration=write', 'workflows=write',
                     'metadata=write', 'issues=admin'):
            with self.subTest(perm=perm), self.assertRaisesRegex(SystemExit, 'not allowed'):
                self.script.parse(['--perm', perm, '--', 'gh', 'x'])
        for argv in ([], ['--'], ['--help'], ['gh', 'x'], ['--perm', '--', 'gh'],
                     ['--other', '--', 'gh']):
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                self.script.parse(argv)

    def test_a_refused_permission_mints_nothing(self):
        with mock.patch.object(self.script.AppAuth, 'token') as mint, \
                mock.patch.object(self.script.subprocess, 'run') as run, \
                mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': str(self.keys)}):
            with self.assertRaisesRegex(SystemExit, 'contents=write is not allowed'):
                self.script.main(['--state-dir', str(self.state), '--perm', 'contents=write',
                                  '--', 'gh', 'x'])
            mint.assert_not_called()
            run.assert_not_called()

    def test_the_allowed_permissions_are_those_of_the_manifest(self):
        manifest = json.loads((ROOT / 'ops/github/apps/coordinator.json').read_text())
        granted = manifest['default_permissions']
        for name, levels in self.script.ALLOWED.items():
            self.assertIn(granted[name], levels, name)
            self.assertLessEqual(levels, {'read', 'write'} if granted[name] == 'write'
                                 else {'read'}, name)
        self.assertEqual(set(self.script.ALLOWED), set(granted))
        # #717: contents read only, never write, never by default.
        self.assertEqual(self.script.ALLOWED['contents'], {'read'})
        self.assertNotIn('contents', self.script.DEFAULT)

    def test_the_overlay_with_the_app_of_the_retired_role_is_refused(self):
        # #938 (ADR 0013, step 5): [apps.coordinator] stops every reader of the overlay, this
        # script too, before any key is read, any token minted or any command run.
        with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': str(self.keys)}), \
                mock.patch.object(self.script, 'find_key') as find, \
                mock.patch.object(self.script.AppAuth, 'token') as mint, \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaises(SystemExit) as ctx:
                self.script.main(['--state-dir', str(self.state), '--', 'gh', 'x'])
            message = str(ctx.exception)
            self.assertIn('[apps.coordinator] was removed (ADR 0013, step 5, #938)', message)
            self.assertIn('ops/host/migrate.md', message)
            find.assert_not_called()
            mint.assert_not_called()
            run.assert_not_called()

    def test_without_the_table_the_overlay_has_no_app_of_the_coordinator(self):
        # The overlay as #938 leaves it: without [apps.coordinator] the script has no app.
        (self.state / 'config.local.toml').write_text(
            devloop_project.OVERLAY.read_text(encoding='utf-8'), encoding='utf-8')
        self.assertNotIn(apps.COORDINATOR, self.script.load_config(self.state).apps)
        with mock.patch.dict(os.environ, {'DEVLOOP_APP_KEY_DIR': str(self.keys)}), \
                mock.patch.object(self.script.AppAuth, 'token') as mint, \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, r'no \[apps.coordinator\]'):
                self.script.main(['--state-dir', str(self.state), '--', 'gh', 'x'])
            mint.assert_not_called()
            run.assert_not_called()

    def test_without_an_overlay_it_refuses(self):
        with tempfile.TemporaryDirectory() as empty, \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, 'no local overlay'):
                self.script.main(['--state-dir', empty, '--', 'gh', 'x'])
            run.assert_not_called()

    def test_without_the_app_it_refuses(self):
        cfg = dataclasses.replace(CFG, apps={k: v for k, v in CFG.apps.items()
                                             if k != apps.COORDINATOR})
        with mock.patch.object(self.script, 'load_config', return_value=cfg), \
                mock.patch.object(self.script.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, r'no \[apps.coordinator\]'):
                self.script.main(['--', 'gh', 'x'])
            run.assert_not_called()

    def test_devloop_token_does_not_expose_it(self):
        # devloop token, which scripts/agent-token.py calls.
        with mock.patch.object(cli, 'load') as load, \
                mock.patch.object(token.subprocess, 'run') as run:
            with self.assertRaisesRegex(SystemExit, "unknown actor 'coordinator'"):
                cli.main(['token', 'coordinator', '--', 'gh', 'issue', 'comment', '76'])
            load.assert_not_called()
            run.assert_not_called()


if __name__ == '__main__':
    unittest.main()
