"""The tables of the retired coordinator role (ADR 0013, step 5, #938): a local overlay, or a
project file, that still has ``[roles.coordinator]`` or ``[apps.coordinator]`` stops devloop at
startup, with a message that names the section of ``ops/host/migrate.md`` that removes them
(the operator's choice (a) of the issue's point 5): a clear error, never a role believed active.

``/devloop authorize`` (#607), the dispatcher's record of it ("Lavoro autorizzato dal
coordinatore") and the label ``agent:needs-coordinator`` left with the role (#962): the
dispatcher neither reads the command nor writes the record, ``devloop setup`` no longer creates
the label, and nothing reads it.
"""

import shutil
import tempfile
import unittest
from pathlib import Path

import test_devloop_preflight_recheck as recheck_tests
import test_devloop_supervisor_authorization as authorization_tests
from devloop import authorization, config, context, markdown, supervision
from helpers import devloop_project
from test_devloop_coordinator import COORDINATOR, coordinated, header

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


NEEDS_COORDINATOR = 'agent:needs-coordinator'


class AuthorizeRemovedTest(authorization_tests.Case):
    """#962: ``/devloop authorize``, its record and ``agent:needs-coordinator`` are gone, even
    with a coordinator actor built in the code (the overlay can no longer declare one)."""

    def test_the_command_is_neither_read_nor_recorded(self):
        d = self.make(coordinated(recheck_tests.CFG))
        self.gh.labels[7] = {NEEDS_COORDINATOR}
        self.gh.say(7, COORDINATOR, header() + '\n/devloop authorize priority:high\n\nMotivo.')
        thread = len(self.gh.threads[7])
        # No ``authorize`` action, no record of the dispatcher, the label left alone.
        self.assertEqual(self.ticked(d), [])
        self.assertEqual(len(self.gh.threads[7]), thread)
        self.assertEqual(self.gh.labels[7], {NEEDS_COORDINATOR})
        self.assertFalse(hasattr(d, '_do_authorize'))

    def test_the_supervisors_ready_on_its_issue_needs_its_reason_not_the_coordinators(self):
        # With a coordinator actor too, the supervisor's agent:ready on an issue it opened is
        # its own authorization (#943): its reason admits it, no command of the coordinator.
        d = self.make(coordinated(recheck_tests.CFG))
        self.gh.ready()
        self.gh.say(7, COORDINATOR, header() + '\n/devloop authorize')
        self.assertEqual(self.planned(d), [])
        self.reason()
        self.assertEqual(self.planned(d), [('preflight', 7)])

    def test_the_label_the_marker_and_the_command_are_gone(self):
        self.assertNotIn(NEEDS_COORDINATOR, config.Labels().all())
        self.assertFalse(hasattr(config.Labels(), 'needs_coordinator'))
        self.assertNotIn('needs_coordinator', context.LABEL_STYLE)
        self.assertNotIn('authorize', supervision.COORDINATOR_DELEGATED)
        self.assertNotIn('authorize', markdown._VALID)
        self.assertFalse(hasattr(markdown, 'render_authorize'))
        for name in ('AUTHORIZE_COMMAND', 'authorize_arguments', 'valid_authorization'):
            with self.subTest(name=name):
                self.assertFalse(hasattr(authorization, name))
        # The helpers the supervisor's authorization uses stay (#943).
        self.assertTrue(callable(authorization.text_hash))
        self.assertTrue(callable(authorization.changed_since))

    def test_the_docs_no_longer_list_the_label(self):
        readme = (ROOT / 'README.md').read_text(encoding='utf-8')
        self.assertNotIn(f'| `{NEEDS_COORDINATOR}` |', readme)
        for path in ('docs/devloop/guide.md', 'docs/devloop/reference.md',
                     'docs/devloop/protocol.md', 'docs/devloop/roles/supervisor.md'):
            with self.subTest(path=path):
                text = ' '.join((ROOT / path).read_text(encoding='utf-8').split())
                self.assertIn('#962', text)


if __name__ == '__main__':
    unittest.main()
