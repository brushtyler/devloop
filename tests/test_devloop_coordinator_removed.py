"""The tables of the retired coordinator role (ADR 0013, step 5, #938): a local overlay, or a
project file, that still has ``[roles.coordinator]`` or ``[apps.coordinator]`` stops devloop at
startup, with a message that names the section of ``ops/host/migrate.md`` that removes them
(the operator's choice (a) of the issue's point 5): a clear error, never a role believed active.
"""

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from devloop import config  # noqa: E402
from helpers import devloop_project  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
MIGRATE = ROOT / 'ops' / 'host' / 'migrate.md'
SECTION = 'Il coordinatore tolto (ADR 0013, passo 5, #938)'
ROLE = {'name': 'codex-coordinator', 'kind': 'codex', 'provider': 'openai',
        'model': 'gpt-6.1-sol'}
APP = {'app_id': 999001, 'slug': 'example-devloop-coordinator'}
TABLES = {
    '[roles.coordinator]': {'roles': {'coordinator': ROLE}},
    '[apps.coordinator]': {'apps': {'coordinator': APP}},
}


class RetiredCoordinatorTablesTest(unittest.TestCase):

    def assert_refused(self, load, where, table):
        with self.assertRaises(config.ConfigError) as ctx:
            load()
        message = str(ctx.exception)
        self.assertTrue(message.startswith(f'{where}: {table} was removed (ADR 0013, step 5, '
                                           '#938)'), message)
        self.assertIn('Remove the table from the local overlay', message)
        self.assertIn(f'ops/host/migrate.md, "{SECTION}"', message)

    def test_the_overlay_with_a_table_of_the_coordinator_is_refused(self):
        data = devloop_project.data()
        for table, overlay in TABLES.items():
            with self.subTest(table=table):
                self.assert_refused(lambda: config.apply_overlay(data, overlay),
                                    'local config', table)

    def test_both_tables_together_are_refused(self):
        data = devloop_project.data()
        overlay = {'roles': {'coordinator': ROLE}, 'apps': {'coordinator': APP}}
        with self.assertRaises(config.ConfigError) as ctx:
            config.apply_overlay(data, overlay)
        self.assertIn('ops/host/migrate.md', str(ctx.exception))

    def test_the_project_file_with_a_table_of_the_coordinator_is_refused(self):
        # The project file has neither [roles] nor [apps]: it names the retired table all the
        # same, not the generic "set it in the local overlay".
        data = devloop_project.data()
        for table, project in TABLES.items():
            with self.subTest(table=table):
                self.assert_refused(lambda: config.compose(data, project=project),
                                    'project file', table)

    def test_the_startup_stops_on_an_overlay_file_with_the_tables(self):
        # The path of the startup (and of the pin): the files on the host, read and composed.
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        installation = tmp / 'config.toml'
        installation.write_text(devloop_project.text() + '\n', encoding='utf-8')
        for table, extra in TABLES.items():
            with self.subTest(table=table):
                overlay = tmp / 'config.local.toml'
                text = devloop_project.toml_text(config._merge(devloop_project.identity(),
                                                               extra))
                overlay.write_text(text + '\n', encoding='utf-8')
                self.assert_refused(lambda: config.load_config(installation, local=overlay),
                                    'local config', table)
        overlay.write_text(devloop_project.toml_text(devloop_project.identity()) + '\n',
                           encoding='utf-8')
        cfg = config.load_config(installation, local=overlay)
        self.assertIsNone(cfg.coordinator)
        self.assertNotIn('coordinator', cfg.apps)

    def test_an_overlay_without_the_tables_still_loads(self):
        data = devloop_project.data()
        overlay = {'roles': {'supervisor': 'claude-reviewer'}}
        self.assertEqual(config.apply_overlay(data, overlay)['roles']['supervisor'],
                         'claude-reviewer')
        # A supervisor table, or the app of another role, is not a table of the coordinator.
        self.assertIn('supervisor',
                      config.apply_overlay(data, {'apps': {'supervisor': APP}})['apps'])

    def test_the_section_of_migrate_md_the_message_names_exists(self):
        text = MIGRATE.read_text(encoding='utf-8')
        self.assertTrue(f'\n## {SECTION}\n' in text, f'no section "{SECTION}"')
        section = text.split(f'\n## {SECTION}\n', 1)[1].split('\n## ', 1)[0]
        for needed in ('[roles.coordinator]', '[apps.coordinator]', 'sudoers', 'key_dir',
                       'userdel', 'check-host.sh', 'pin origin/main', 'Rollback'):
            with self.subTest(needed=needed):
                self.assertIn(needed, section)


if __name__ == '__main__':
    unittest.main()
