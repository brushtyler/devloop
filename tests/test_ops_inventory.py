"""The inventory of the tests of ops/ (#977, #1017).

``tests/test_ops.py`` was split by topic into modules ``tests/test_ops_<topic>.py``, a few
classes at a time, and removed with the last split (#1030).
``tests/fixtures/ops-tests-inventory.txt`` lists the test methods it had before the split, and
this test checks that the modules split from it define exactly those: the same names, each as
many times. A method that moves to another class or module is the same; one removed, renamed or
added fails here. ``tests/test_ops_apply_params.py`` existed before the split, and this module is
not part of it: neither counts.
"""
import ast
import collections
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
INVENTORY = TESTS / 'fixtures' / 'ops-tests-inventory.txt'
# The modules named test_ops_*.py that are not part of the split: test_ops_notify_mailbox.py has
# the new tests of ops/ of #1050, test_ops_playwright.py those of #1065, test_ops_codex_wake.py
# those of #1101, test_ops_role_switch_recovery.py those of #1098, test_ops_supervisor_effort.py
# those of #1117, test_ops_supervisor_profiles.py those of #1118, test_ops_agy_residue.py those
# of #1130, test_ops_agy_usage.py those of #1142, test_ops_tmux_groups.py those of #1169,
# test_ops_compact_trial.py those of #1197, test_ops_watchdog_restart.py those of #1171,
# test_ops_tmp_names.py those of #1220, test_ops_interactive_wait.py those of #1217,
# test_ops_sentinel_restart.py those of #1233, test_ops_maintenance_rewrite.py those of #1235,
# test_ops_bash_skip.py those of #1237, test_ops_candidate_guide.py those of #1259, none of
# tests/test_ops.py.
NOT_SPLIT = frozenset({'test_ops_agy_residue.py', 'test_ops_agy_usage.py',
                       'test_ops_apply_params.py', 'test_ops_bash_skip.py',
                       'test_ops_candidate_guide.py', 'test_ops_codex_wake.py', 'test_ops_compact_trial.py',
                       'test_ops_interactive_wait.py',
                       'test_ops_inventory.py', 'test_ops_maintenance_rewrite.py',
                       'test_ops_notify_mailbox.py',
                       'test_ops_playwright.py', 'test_ops_role_switch_recovery.py',
                       'test_ops_sentinel_restart.py',
                       'test_ops_supervisor_effort.py', 'test_ops_supervisor_profiles.py',
                       'test_ops_tmp_names.py', 'test_ops_tmux_groups.py',
                       'test_ops_watchdog_restart.py'})


def split_modules():
    """The modules ``tests/test_ops_<topic>.py`` split from ``tests/test_ops.py``."""
    return sorted(path for path in TESTS.glob('test_ops_*.py') if path.name not in NOT_SPLIT)


def test_methods(source):
    """The names of the test methods of ``source``: the functions named ``test*`` defined in the
    body of a class of the module, as many times as they are defined."""
    return [node.name for cls in ast.parse(source).body if isinstance(cls, ast.ClassDef)
            for node in cls.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith('test')]


def inventory():
    lines = INVENTORY.read_text(encoding='utf-8').splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith('#')]


class OpsTestsInventoryTests(unittest.TestCase):
    def test_the_tests_of_ops_are_those_of_the_inventory(self):
        found = collections.Counter(name for path in split_modules()
                                    for name in test_methods(path.read_text(encoding='utf-8')))
        expected = collections.Counter(inventory())
        self.assertEqual(sorted((expected - found).elements()), [],
                         'test methods of the inventory missing from the tests of ops/')
        self.assertEqual(sorted((found - expected).elements()), [],
                         'test methods of ops/ not in the inventory')
        self.assertEqual(sum(found.values()), sum(expected.values()))

    def test_the_inventory_is_that_of_the_base_of_the_split(self):
        # 526 methods at b935278, two names defined in two classes each.
        names = inventory()
        self.assertEqual(len(names), 526)
        self.assertEqual(sorted(n for n, c in collections.Counter(names).items() if c > 1),
                         ['test_the_guides_link_it_and_it_has_its_parts',
                          'test_the_migration_guide_has_the_step_on_the_host'])

    def test_the_split_modules(self):
        names = [path.name for path in split_modules()]
        # The split is over (#1030): the module it started from is gone, and its tests are all in
        # the modules split from it.
        self.assertFalse((TESTS / 'test_ops.py').exists())
        self.assertEqual(names, [
            'test_ops_check_host.py', 'test_ops_check_host_clis.py',
            'test_ops_check_host_keys.py', 'test_ops_check_host_roles.py',
            'test_ops_command_pause.py', 'test_ops_command_role.py', 'test_ops_files.py',
            'test_ops_mailbox.py', 'test_ops_migrate_guides.py', 'test_ops_runbooks.py',
            'test_ops_setup_project.py', 'test_ops_setup_roles.py', 'test_ops_start_role.py',
            'test_ops_upgrade_guides.py', 'test_ops_wait.py', 'test_ops_watchdog.py'])
        for name in NOT_SPLIT:
            self.assertNotIn(name, names)

    def test_the_count_sees_the_methods_of_every_class_and_nothing_else(self):
        source = ('import unittest\n'
                  'def test_function():\n    pass\n'
                  'class A(unittest.TestCase):\n'
                  '    def test_one(self):\n        def test_nested():\n            pass\n'
                  '    def helper(self):\n        pass\n'
                  '    async def test_two(self):\n        pass\n'
                  'class B(A):\n'
                  '    def test_one(self):\n        pass\n'
                  '    TEST = "def test_in_a_string(self): pass"\n')
        self.assertEqual(sorted(test_methods(source)), ['test_one', 'test_one', 'test_two'])


if __name__ == '__main__':
    unittest.main()
