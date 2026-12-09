"""The test files import the modules of ``tests/`` directly (#960).

``python3 -m unittest discover -s tests`` and ``scripts/run-tests.py`` put ``tests/`` first on
``sys.path``, so a test file does not add its own folder there, and has no imports after code
that need a noqa comment for E402: the integrity check refuses an added noqa comment, and the
pattern, copied from the files that had it, cost a round of fixes. Only ``test_devloop.py`` and
``test_devloop_boundary.py`` may add ``tests/`` to ``sys.path``: the CI runs them as qualified
modules (``python3 -m unittest tests.test_devloop tests.test_devloop_boundary``), where
``tests/`` is not on it."""

import ast
import io
import re
import tokenize
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
# The modules the CI runs as ``tests.<name>``, where tests/ is not on sys.path.
QUALIFIED = frozenset({'test_devloop.py', 'test_devloop_boundary.py'})
# A noqa comment that names E402, alone or with other codes.
NOQA_E402 = re.compile(r'#\s*noqa\s*:[^#]*\bE402\b', re.IGNORECASE)
# The start of a noqa comment, for the fixtures below, written in two parts: this file does not
# hold one whole, so the integrity check of devloop, which refuses an added one, finds none here.
NOQA = '# ' 'noqa'


def noqa_e402_lines(source):
    """The lines of ``source`` with a noqa comment that names E402; strings do not count."""
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    return [tok.start[0] for tok in tokens
            if tok.type == tokenize.COMMENT and NOQA_E402.search(tok.string)]


def sys_path_changes(source):
    """The lines of ``source`` whose code calls ``sys.path.insert`` or ``sys.path.append``; the
    code in a string, such as a script a test runs in a subprocess, does not count."""
    lines = []
    for node in ast.walk(ast.parse(source)):
        func = node.func if isinstance(node, ast.Call) else None
        if (isinstance(func, ast.Attribute) and func.attr in ('insert', 'append')
                and isinstance(func.value, ast.Attribute) and func.value.attr == 'path'
                and isinstance(func.value.value, ast.Name) and func.value.value.id == 'sys'):
            lines.append(node.lineno)
    return lines


def python_files():
    return sorted(p for p in TESTS.rglob('*.py') if '__pycache__' not in p.parts)


class TestImportsTests(unittest.TestCase):
    def test_no_test_file_uses_noqa_e402(self):
        found = [f'{path.relative_to(TESTS)}:{line}' for path in python_files()
                 for line in noqa_e402_lines(path.read_text(encoding='utf-8'))]
        self.assertEqual(found, [], 'import the modules of tests/ at the top, without noqa')

    def test_only_the_qualified_modules_change_sys_path(self):
        found = [f'{path.relative_to(TESTS)}:{line}' for path in python_files()
                 if path.name not in QUALIFIED or path.parent != TESTS
                 for line in sys_path_changes(path.read_text(encoding='utf-8'))]
        self.assertEqual(found, [], 'discover already puts tests/ on sys.path')

    def test_the_checks_see_the_pattern_and_not_strings(self):
        pattern = ('import sys\n'
                   '_TESTS_DIR = "tests"\n'
                   'if _TESTS_DIR not in sys.path:\n'
                   '    sys.path.insert(0, _TESTS_DIR)\n'
                   f'from helpers import devloop_project  {NOQA}: E402\n'
                   f'import json  {NOQA}: E501,E402\n')
        self.assertEqual(sys_path_changes(pattern), [4])
        self.assertEqual(noqa_e402_lines(pattern), [5, 6])
        in_strings = ("SCRIPT = 'import sys; sys.path.insert(0, \"tests\")'\n"
                      f"NOTE = '{NOQA}: E402'\n"
                      f"f = lambda: 1  {NOQA}: E731\n")
        self.assertEqual(sys_path_changes(in_strings), [])
        self.assertEqual(noqa_e402_lines(in_strings), [])


if __name__ == '__main__':
    unittest.main()
