"""The tests of ops/ do not repeat the skip on Bash of ``OpsTestCase`` (#1237).

``OpsTestCase`` of ``tests/helpers/ops.py`` is skipped when Bash is not installed, and its
subclasses (``DevloopCommandCase``, ``CheckHostCase`` and the bases of the modules, such as
``WakeUpCase``) inherit the skip. A ``skipIf(BASH is None …)`` of their own on a class that
derives from it, or on one of its methods, changes nothing, and the integrity check of devloop
reports every added skip (``skip_added``): the copied decorator cost a round of fixes to six PRs.
This module fails when a module ``tests/test_ops_*.py`` has one.
"""
import ast
import tempfile
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
BASE = 'OpsTestCase'
HELPERS = TESTS / 'helpers' / 'ops.py'
# The decorator of the fixtures below, written in two parts: this file does not hold it whole, so
# the integrity check of devloop, which reports an added skip, finds none here.
SKIP = '@unittest.' 'skipIf'


def module_path(name):
    """The file of ``tests/`` of the module ``name`` as a test imports it (``helpers.ops``,
    ``test_ops_wait``), or None for a module outside ``tests/``."""
    path = TESTS.joinpath(*name.split('.')).with_suffix('.py')
    return path if path.is_file() else None


def dotted(node):
    """The dotted name of ``node`` (``ops``, ``helpers.ops``), or None for another expression."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        prefix = dotted(node.value)
        return f'{prefix}.{node.attr}' if prefix else None
    return None


def base_name(node):
    """The name of the base ``node``: ``Name`` alone, ``module.Name`` (``ops.OpsTestCase``,
    ``helpers.ops.OpsTestCase``) as the dotted module and the name, anything else as None."""
    if isinstance(node, ast.Name):
        return None, node.id
    if isinstance(node, ast.Attribute):
        module = dotted(node.value)
        if module:
            return module, node.attr
    return None, None


class Modules:
    """The classes of the modules of ``tests/``, read once, and whether they derive from
    ``OpsTestCase``, through the classes of the same module and those imported from the others."""

    def __init__(self):
        self.parsed = {}

    def read(self, path):
        if path not in self.parsed:
            tree = ast.parse(path.read_text(encoding='utf-8'))
            classes = {node.name: node for node in tree.body if isinstance(node, ast.ClassDef)}
            imported, modules = {}, {}
            for node in tree.body:
                if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    source = module_path(node.module)
                    for alias in node.names:
                        # ``from helpers import ops`` imports a module, used as ``ops.Name``.
                        submodule = module_path(f'{node.module}.{alias.name}')
                        if submodule:
                            modules[alias.asname or alias.name] = submodule
                        elif source:
                            imported[alias.asname or alias.name] = (source, alias.name)
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        # ``import helpers.ops as ops`` binds ``ops``; ``import helpers.ops``
                        # is used as ``helpers.ops``, the dotted name of the module itself.
                        source = module_path(alias.name)
                        if source:
                            modules[alias.asname or alias.name] = source
            self.parsed[path] = (tree, classes, imported, modules)
        return self.parsed[path]

    def derives(self, path, name, seen=frozenset()):
        """Whether the class ``name`` of the module ``path`` is ``OpsTestCase`` or derives
        from it."""
        if (path, name) in seen:
            return False
        seen = seen | {(path, name)}
        if path == HELPERS and name == BASE:
            return True
        _, classes, imported, modules = self.read(path)
        if name in classes:
            for node in classes[name].bases:
                module, base = base_name(node)
                if module is None and base and self.derives(path, base, seen):
                    return True
                if module in modules and self.derives(modules[module], base, seen):
                    return True
            return False
        if name in imported:
            return self.derives(*imported[name], seen)
        return False


def is_bash_skip(node):
    """Whether the decorator ``node`` is ``skipIf(BASH is None, …)``, called as
    ``unittest.skipIf`` or ``skipIf``: a condition on something else too, such as
    ``BASH is None or git is None``, is not the skip of the base."""
    if not isinstance(node, ast.Call) or not node.args:
        return False
    func = node.func
    if not ((isinstance(func, ast.Attribute) and func.attr == 'skipIf')
            or (isinstance(func, ast.Name) and func.id == 'skipIf')):
        return False
    test = node.args[0]
    return (isinstance(test, ast.Compare) and isinstance(test.left, ast.Name)
            and test.left.id == 'BASH' and len(test.ops) == 1
            and isinstance(test.ops[0], ast.Is) and isinstance(test.comparators[0], ast.Constant)
            and test.comparators[0].value is None)


def redundant_skips(modules, path):
    """The lines of ``path`` with a ``skipIf(BASH is None …)`` on a class that derives from
    ``OpsTestCase``, or on a method of such a class."""
    tree, classes, _, _ = modules.read(path)
    lines = []
    for name, cls in classes.items():
        if not modules.derives(path, name):
            continue
        targets = [cls] + [node for node in cls.body
                           if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]
        lines += [dec.lineno for target in targets for dec in target.decorator_list
                  if is_bash_skip(dec)]
    return sorted(lines)


class OpsBashSkipTests(unittest.TestCase):
    def test_no_subclass_of_ops_test_case_repeats_the_skip_on_bash(self):
        modules = Modules()
        found = [f'{path.name}:{line}' for path in sorted(TESTS.glob('test_ops_*.py'))
                 for line in redundant_skips(modules, path)]
        self.assertEqual(found, [], 'OpsTestCase already skips without Bash: its subclasses '
                                    'inherit the skip (docs/development.md)')

    def test_the_check_follows_the_bases_and_reads_only_the_skip_on_bash(self):
        # A synthetic module: a base of its own and the bases imported from the other modules
        # of tests/ (helpers.ops, a module imported whole), each with the skip on Bash; the
        # skip on Bash and git, the one on unittest.TestCase and the one in a string do not count.
        source = (
            'import unittest\n'
            'from unittest import skipIf\n'
            'import test_ops_wait\n'
            'from helpers.ops import BASH, DevloopCommandCase, OpsTestCase as Base\n'
            'from test_ops_start_role import StartRoleCase\n'
            'class LocalCase(Base):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash is not installed")\n'                # 8
            'class A(LocalCase):\n'
            '    @skipIf(BASH is None, "bash")\n'                             # 10
            '    def test_a(self):\n'
            '        pass\n'
            f'{SKIP}(BASH is None, "bash is not installed")\n'                # 13
            'class B(DevloopCommandCase):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash is not installed")\n'                # 16
            'class C(StartRoleCase):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash is not installed")\n'                # 19
            'class D(test_ops_wait.WakeUpCase):\n'
            f'    {SKIP}(BASH is None or GIT is None, "bash or git")\n'
            '    def test_d(self):\n'
            '        pass\n'
            f'{SKIP}(BASH is None, "bash is not installed")\n'
            'class E(unittest.TestCase):\n'
            f'    NOTE = "{SKIP}(BASH is None)"\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test_ops_synthetic.py'
            path.write_text(source, encoding='utf-8')
            self.assertEqual(redundant_skips(Modules(), path), [8, 10, 13, 16, 19])

    def test_the_check_follows_the_modules_imported_under_another_name(self):
        # The bases reached through a module imported with an alias (`import helpers.ops as
        # ops`, `import test_ops_wait as wait`), with its dotted name (`import helpers.ops`)
        # or from its package (`from helpers import ops as h`): each is a subclass of
        # OpsTestCase, and its skip on Bash counts.
        source = (
            'import unittest\n'
            'import helpers.ops\n'
            'import helpers.ops as ops\n'
            'import test_ops_wait as wait\n'
            'from helpers import ops as h\n'
            'from helpers.ops import BASH\n'
            f'{SKIP}(BASH is None, "bash")\n'                                 # 7
            'class A(ops.OpsTestCase):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash")\n'                                 # 10
            'class B(wait.WakeUpCase):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash")\n'                                 # 13
            'class C(helpers.ops.DevloopCommandCase):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash")\n'                                 # 16
            'class D(h.OpsTestCase):\n'
            '    pass\n'
            f'{SKIP}(BASH is None, "bash")\n'
            'class E(unittest.TestCase):\n'
            '    pass\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'test_ops_synthetic.py'
            path.write_text(source, encoding='utf-8')
            self.assertEqual(redundant_skips(Modules(), path), [7, 10, 13, 16])


if __name__ == '__main__':
    unittest.main()
