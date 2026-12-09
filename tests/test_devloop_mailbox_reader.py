"""devloop: ``[mailbox] operator_reader`` of the overlay (#955, ADR 0013, point 8), the system user
that, besides root, reads and archives the messages of ``to-operator/`` of the mailbox between the
roles. devloop only checks the key; ``setup-supervisor.sh`` publishes it in the mailbox and
``ops/host/mailbox.sh`` admits that user (``tests/test_ops.py``, ``MailboxTests`` and
``OperatorReaderSetupTests``)."""

import sys
import unittest
from pathlib import Path

_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from devloop import config  # noqa: E402
from devloop.config import ConfigError, MailboxPolicy  # noqa: E402

from helpers import devloop_project  # noqa: E402

READER = 'control-plane'
ROOT = Path(__file__).resolve().parents[1]


class MailboxConfigTests(unittest.TestCase):
    def test_default_and_values(self):
        self.assertEqual(config.parse_config(devloop_project.data()).mailbox, MailboxPolicy())
        self.assertEqual(config.parse_mailbox({}), MailboxPolicy(operator_reader=''))
        self.assertEqual(config.parse_mailbox({'operator_reader': READER}),
                         MailboxPolicy(operator_reader=READER))
        for table in ({'operator_reader': 'root'}, {'operator_reader': ''},
                      {'operator_reader': 'Not A User'}, {'operator_reader': '-x'},
                      {'operator_reader': 'a' * 33}, {'operator_reader': 7},
                      {'operator_reader': ['x']}, {'other': 'x'}, []):
            with self.subTest(table=table), self.assertRaises(ConfigError):
                config.parse_mailbox(table)

    def test_the_overlay_sets_it(self):
        data = config.apply_overlay(devloop_project.data(),
                                    {'mailbox': {'operator_reader': READER}})
        self.assertEqual(config.parse_config(data).mailbox.operator_reader, READER)
        with self.assertRaises(ConfigError):
            config.apply_overlay(devloop_project.data(), {'mailbox': {'other': 'x'}})

    def test_not_a_key_of_the_project_file(self):
        self.assertNotIn('mailbox', config.PROJECT_KEYS)

    def test_the_host_reads_it_as_devloop_checks_it(self):
        # overlay_operator_reader of ops/lib.sh accepts the same names as parse_mailbox.
        lib = (ROOT / 'ops/lib.sh').read_text()
        self.assertIn(r"re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', value, re.ASCII)", lib)
        self.assertEqual(config._SYSTEM_USER.pattern, r'[a-z_][a-z0-9_-]{0,31}')
        mailbox = (ROOT / 'ops/host/mailbox.sh').read_text()
        self.assertIn(r'[[ $name =~ ^[a-z_][a-z0-9_-]{0,31}$ ]]', mailbox)


if __name__ == '__main__':
    unittest.main()
