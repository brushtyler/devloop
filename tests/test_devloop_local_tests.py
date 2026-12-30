"""Local tests limited to the modules pertinent to the diff (issue #169)."""

import dataclasses
import os
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from types import SimpleNamespace

from devloop import config, ledger, localtests, markdown
from devloop.dispatcher import Dispatcher
from devloop.generated import MAX_LISTED
from devloop.ledger import Ledger
from devloop.localtests import UNITTEST_MODULES, Tests, module_command, select_modules
from devloop.redact import Redactor
from devloop.workspace import Workspace

from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import (CFG, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr,
                          raw_review)
from test_devloop_ledger import LedgerGH, TreeWS

REPO = Path(__file__).resolve().parent.parent
MODULES = ['test_devloop.py', 'test_devloop_ledger.py', 'test_impact.py', 'test_impact_more.py',
           'test_orchestrator_cli.py', 'test_other.py', 'test_ssdlc_impact_x.py']


def config_data():
    return devloop_project.data()


def cmd(*modules):
    return module_command(list(modules))


# This repository's ``[tests]`` (ADR 0006, R5) with the prefix of the SSDLC engine's modules it had
# until the engine left (ADR 0007, R1): the rules these tests exercise, a source prefix among them.
PREFIXED = dataclasses.replace(CFG.tests, source_prefixes=('ssdlc_',))


def select(changed, modules=MODULES):
    """The selection with ``PREFIXED``."""
    return select_modules(changed, modules, PREFIXED)


class SelectionTests(unittest.TestCase):
    def test_a_source_module_selects_its_tests(self):
        # ssdlc_<name>.py: test_ssdlc_<name>*.py and test_<name>*.py.
        self.assertEqual(select(['ssdlc_impact.py']),
                         ['test_impact.py', 'test_impact_more.py', 'test_ssdlc_impact_x.py'])
        self.assertEqual(select(['orchestrator.py']), ['test_orchestrator_cli.py'])
        self.assertEqual(select(['pkg/other.py']), ['test_other.py'])

    def test_any_file_under_devloop_selects_the_devloop_tests(self):
        for path in ('devloop/dispatcher.py', 'devloop/config.toml', 'devloop/prompts/fix.md'):
            with self.subTest(path=path):
                self.assertEqual(select([path]), ['test_devloop.py', 'test_devloop_ledger.py'])

    def test_a_changed_test_module_selects_itself_if_it_exists(self):
        self.assertEqual(select(['tests/test_other.py']), ['test_other.py'])
        self.assertEqual(select(['tests/test_gone.py']), [])  # deleted

    def test_documentation_only_selects_nothing(self):
        self.assertEqual(select(['docs/devloop.md', 'README.md', '.py']), [])

    def test_the_name_rules_are_the_projects_parameters(self):
        # ADR 0006, R5: the same strategy with another project's rules; this repository's are not in
        # the code, so ssdlc_<name>.py selects only test_ssdlc_<name>*.py.
        other = Tests(selection=UNITTEST_MODULES, source_prefixes=('lib_', 'pkg_'),
                      dir_modules=(('app/', 'test_app'), ('tools/cli/', 'test_orch')))
        modules = MODULES + ['test_app.py', 'test_app_more.py', 'test_parse.py']
        self.assertEqual(select_modules(['ssdlc_impact.py'], modules, other),
                         ['test_ssdlc_impact_x.py'])
        self.assertEqual(select_modules(['src/lib_parse.py'], modules, other), ['test_parse.py'])
        self.assertEqual(select_modules(['pkg_other.py'], modules, other), ['test_other.py'])
        self.assertEqual(select_modules(['app/x.txt', 'tools/cli/run.sh'], modules, other),
                         ['test_app.py', 'test_app_more.py', 'test_orchestrator_cli.py'])
        self.assertEqual(select_modules(['devloop/dispatcher.py'], modules, other), [])
        bare = Tests(selection=UNITTEST_MODULES)
        self.assertEqual(select_modules(['ssdlc_impact.py', 'devloop/x.md'], modules, bare),
                         ['test_ssdlc_impact_x.py'])

    def test_without_a_strategy_nothing_selects(self):
        for tests in (Tests(), Tests(ci_log_format='run-tests')):
            with self.subTest(tests=tests), self.assertRaises(ValueError):
                select_modules(['ssdlc_impact.py'], MODULES, tests)

    def test_the_command_runs_each_module_on_its_own(self):
        self.assertEqual(cmd('test_a.py', "test_b'.py"),
                         "python3 -m unittest discover -s tests -p test_a.py && "
                         "python3 -m unittest discover -s tests -p 'test_b'\"'\"'.py'")

    def test_with_the_runner_more_modules_run_in_parallel(self):
        # #1182: a selection of more than one module runs with the parallel runner, as the suite.
        self.assertEqual(module_command(['test_a.py', "test_b'.py", 'test_c.py'], True),
                         "python3 scripts/run-tests.py test_a.py 'test_b'\"'\"'.py' test_c.py")
        # A small selection does not pay the runner's start: one module runs as before.
        self.assertEqual(module_command(['test_a.py'], True), cmd('test_a.py'))
        self.assertEqual(module_command([], True), '')

    def test_the_runner_needs_the_format_and_the_declaration(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertFalse(localtests.parallel_runner(tmp, CFG.tests))
            runner = Path(tmp) / localtests.RUN_TESTS_RUNNER
            runner.parent.mkdir()
            self.assertEqual(CFG.tests.ci_log_format, localtests.RUN_TESTS_LOG)
            # Codex review of #1183: the format of the logs and the file do not tell that the
            # runner accepts module names; the one before #1182 refuses them.
            runner.write_text('')
            self.assertFalse(localtests.parallel_runner(tmp, CFG.tests))
            runner.write_text(f'import os\n{localtests.RUN_TESTS_MODULES}\n')
            self.assertTrue(localtests.parallel_runner(tmp, CFG.tests))
            # The runner of this repository declares it.
            self.assertTrue(localtests.parallel_runner(REPO, CFG.tests))
            # A project that does not declare the format of scripts/run-tests.py may have a
            # script of its own with that name: the serial command stays.
            self.assertFalse(localtests.parallel_runner(
                tmp, dataclasses.replace(CFG.tests, ci_log_format='')))


class CommandOutputTailTests(unittest.TestCase):
    """#1122: the output of a failed local command shown to the next attempt has a limit, and
    each of its lines one, cut visibly."""

    def test_each_line_is_cut_visibly(self):
        self.assertEqual(localtests.cut_line('short'), 'short')
        line = 'a' * localtests.TEST_LINE_CHARS
        self.assertEqual(localtests.cut_line(line), line)
        self.assertEqual(localtests.cut_line(line + 'bbb'), line + ' … [3 characters cut]')
        self.assertEqual(localtests.command_output_tail('x' * 50, line_chars=10),
                         'x' * 10 + ' … [40 characters cut]')

    def test_the_failures_stay_within_the_limits(self):
        output = '\n'.join(['FAIL: test_y (test_m.Case.test_y)', 'AssertionError: ' + 'z' * 9000]
                           + ['y' * 900 for _ in range(100)] + ['\x1b[31mFAILED\x1b[0m', ''])
        tail = localtests.command_output_tail(output)
        lines = tail.split('\n')
        self.assertLessEqual(len(tail), localtests.TEST_OUTPUT_CHARS)
        self.assertLessEqual(len(lines), localtests.TEST_OUTPUT_LINES)
        self.assertEqual(lines[0], 'FAIL: test_y (test_m.Case.test_y)')
        self.assertTrue(lines[1].startswith('AssertionError: zzz'))
        self.assertTrue(lines[1].endswith(' … [8016 characters cut]'))
        self.assertEqual(lines[2], localtests.FAILURES_GAP)
        self.assertEqual(lines[-1], 'FAILED')
        # A short output stays as it is.
        self.assertEqual(localtests.command_output_tail('one\ntwo'), 'one\ntwo')
        self.assertEqual(localtests.command_output_tail(''), '')


# The failed suites of ``jest_output`` (#1201), in the order of their first line.
JEST_SUITES = (['src/orders.test.js', 'src/db.test.js']
               + [f'src/mod{i:02}.test.js' for i in range(24)]
               + ['src/colour.test.js', 'src/late.test.js'])


def jest_output(root, extra=(), reported=None, summary=True):
    """The whole output of a failed local Jest run in the worktree ``root`` (#1201):
    ``src/orders.test.js`` fails at the start and is named again in Jest's summary of the
    failing tests; ``src/db.test.js`` with the absolute path of the worktree and its duration,
    many others, one in colour and those of ``extra`` after it; ``src/late.test.js`` last,
    before much output, so that the tail of #930 and #1122 leaves it out. The final count is
    ``reported``, by default the failed suites; none without ``summary``."""
    lines = ['> app@1.0.0 test', '> jest --ci',
             'FAIL src/orders.test.js', '  ● Orders › totals the lines', '',
             '    Expected: 42', '    Received: 41', '',
             'PASS src/users.test.js',
             f'FAIL {root}/src/db.test.js (5.2 s)', '  ● Database › saves an order',
             '    error: relation "orders" does not exist', '']
    for i in range(24):
        lines += [f'FAIL src/mod{i:02}.test.js', f'  ● Mod {i} › works', '    Expected: 1',
                  '    Received: 2', '']
    lines += ['\x1b[1m\x1b[31m FAIL \x1b[39m\x1b[22m \x1b[2msrc/\x1b[22m\x1b[1mcolour.test.js'
              '\x1b[22m', '  ● Colour › paints', '    Expected: red', '']
    lines += [f'FAIL {name}' for name in extra]
    lines += ['FAIL src/late.test.js', '  ● Late › runs last', '    Expected: 3', '']
    lines += [f'  query {i}: SELECT * FROM table_{i} WHERE id = $1' for i in range(120)]
    lines += ['Summary of all failing tests', 'FAIL src/orders.test.js',
              '  ● Orders › totals the lines', '', '    Expected: 42', '    Received: 41', '']
    failed = len(JEST_SUITES) + len(extra)
    if summary:
        lines += [f'Test Suites: {failed if reported is None else reported} failed, 1 passed, '
                  f'{failed + 1} total',
                  f'Tests:       {failed} failed, 30 passed, {failed + 30} total',
                  'Ran all test suites.']
    return '\n'.join(lines)


class FailedJestSuitesTests(unittest.TestCase):
    """#1201: the failed Jest suites, read from the whole output of a local run, each once,
    relative to the repository, beyond the tail of #930 and #1122."""

    ROOT = '/srv/wt/issue-7'

    def test_every_failed_suite_is_read_once_relative_to_the_repository(self):
        output = jest_output(self.ROOT)
        tail = localtests.command_output_tail(output)
        # The tail names the first suite, and leaves out the last one.
        self.assertIn('FAIL src/orders.test.js', tail)
        self.assertNotIn('src/late.test.js', tail)
        self.assertEqual(localtests.failed_suites(output, self.ROOT),
                         {'suites': JEST_SUITES, 'reported': len(JEST_SUITES)})
        # Without the worktree an absolute path stays as it is; ``./`` is left out.
        found = localtests.failed_suites(output.replace('FAIL src/late', 'FAIL ./src/late'))
        self.assertIn(f'{self.ROOT}/src/db.test.js', found['suites'])
        self.assertIn('src/late.test.js', found['suites'])

    def test_a_worktree_through_a_link_is_the_same_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            real = Path(tmp) / 'real'
            real.mkdir()
            link = Path(tmp) / 'link'
            link.symlink_to(real)
            found = localtests.failed_suites(jest_output(real.resolve()), link)
        self.assertEqual(found['suites'], JEST_SUITES)

    def test_no_failed_suite_is_nothing_to_record(self):
        self.assertIsNone(localtests.failed_suites(''))
        self.assertIsNone(localtests.failed_suites(
            'PASS src/a.test.js\nTest Suites: 1 passed, 1 total'))
        # unittest's lines are not Jest's.
        self.assertIsNone(localtests.failed_suites(
            'FAIL: test_y (test_m.Case.test_y)\nFAILED (failures=1)'))
        # A count without the suites: none of them is known, and the list says so.
        self.assertEqual(localtests.failed_suites('Test Suites: 2 failed, 2 total'),
                         {'suites': [], 'reported': 2})
        self.assertEqual(localtests.suites_fields(None), {})

    def test_the_list_is_complete_only_when_it_has_every_suite_of_the_count(self):
        fields = localtests.suites_fields(localtests.failed_suites(jest_output(self.ROOT),
                                                                   self.ROOT))
        self.assertEqual(fields, {'failed_suites': JEST_SUITES,
                                  'failed_suites_reported': len(JEST_SUITES),
                                  'failed_suites_completeness': localtests.SUITES_COMPLETE})
        # Jest counts more suites than the output names.
        more = localtests.suites_fields(localtests.failed_suites(
            jest_output(self.ROOT, reported=31), self.ROOT))
        self.assertEqual((more['failed_suites_reported'], more['failed_suites_completeness']),
                         (31, localtests.SUITES_INCOMPLETE))
        # No final count (Jest stopped before its end): whether it is complete cannot be told.
        cut = localtests.suites_fields(localtests.failed_suites(
            jest_output(self.ROOT, summary=False), self.ROOT))
        self.assertNotIn('failed_suites_reported', cut)
        self.assertEqual(cut['failed_suites_completeness'], localtests.SUITES_UNVERIFIABLE)
        # Beyond the limit of ``generated.capped`` the others are counted, and the list is
        # incomplete even when the count matches.
        extra = [f'src/extra{i}.test.js' for i in range(5)]
        capped_fields = localtests.suites_fields(localtests.failed_suites(
            jest_output(self.ROOT, extra=extra), self.ROOT))
        self.assertEqual(len(capped_fields['failed_suites']), MAX_LISTED)
        self.assertEqual(capped_fields['failed_suites'], (JEST_SUITES[:-1] + extra)[:MAX_LISTED])
        self.assertEqual(capped_fields['failed_suites_omitted'],
                         len(JEST_SUITES) + len(extra) - MAX_LISTED)
        self.assertEqual(capped_fields['failed_suites_completeness'],
                         localtests.SUITES_INCOMPLETE)

    def test_the_suites_of_the_base_and_of_the_branch_compare(self):
        # The base copy is another worktree: relative to the repository, the same failed suite
        # is the same entry, and the difference is the suites only the branch fails.
        base_root, branch_root = '/srv/wt/issue-7-base', self.ROOT
        base = localtests.failed_suites(jest_output(base_root), base_root)
        branch = localtests.failed_suites(jest_output(branch_root, extra=['src/new.test.js']),
                                          branch_root)
        self.assertEqual(set(branch['suites']) - set(base['suites']), {'src/new.test.js'})
        self.assertEqual(set(base['suites']) - set(branch['suites']), set())
        for found in (base, branch):
            fields = localtests.suites_fields(found)
            self.assertEqual(fields['failed_suites_completeness'], localtests.SUITES_COMPLETE)

    def test_a_path_keeps_its_spaces_without_the_details_of_the_reporter(self):
        # Jest's ``getResultHeader``: the path, spaces included, then ``(<time> s)``,
        # ``(<n> MB heap size)`` with ``--logHeapUsage``, or both.
        for line, wanted in (
                ('FAIL src/order history.test.js', 'src/order history.test.js'),
                ('FAIL src/a.test.js (55 MB heap size)', 'src/a.test.js'),
                ('FAIL src/a b.test.js (6.123 s, 55 MB heap size)', 'src/a b.test.js'),
                ('FAIL ./src/a b.test.js 120ms', 'src/a b.test.js'),
                (f'FAIL {self.ROOT}/src/old area/orders.test.js (5.2 s)',
                 'src/old area/orders.test.js'),
                ('FAIL /opt/my dir/c.test.js', '/opt/my dir/c.test.js')):
            with self.subTest(line):
                self.assertEqual(localtests.failed_suites(line + '\nTest Suites: 1 failed, 1 total',
                                                          self.ROOT),
                                 {'suites': [wanted], 'reported': 1})
                self.assertEqual(localtests.suites_fields(localtests.failed_suites(
                    line + '\nTest Suites: 1 failed, 1 total', self.ROOT))
                    ['failed_suites_completeness'], localtests.SUITES_COMPLETE)

    def test_the_project_name_is_left_out(self):
        # In colour Jest prints the project name in reverse video, as the label ``FAIL``.
        coloured = ('\x1b[0m\x1b[7m\x1b[1m\x1b[31m FAIL \x1b[39m\x1b[22m\x1b[27m\x1b[0m '
                    '\x1b[0m\x1b[7m\x1b[37m my app \x1b[39m\x1b[27m\x1b[0m '
                    '\x1b[2mmy dir/\x1b[22m\x1b[1ma.test.js\x1b[22m (55 MB heap size)')
        self.assertEqual(localtests.failed_suites(coloured)['suites'], ['my dir/a.test.js'])
        # Without colour: from the first word with a ``/``, else the last word.
        for line, wanted in (('FAIL web src/a.test.js', 'src/a.test.js'),
                             ('FAIL my app src/order history.test.js (6.1 s)',
                              'src/order history.test.js'),
                             ('FAIL web a.test.js', 'a.test.js'),
                             (f'FAIL web {self.ROOT}/src/x y.test.js', 'src/x y.test.js')):
            with self.subTest(line):
                self.assertEqual(localtests.failed_suites(line, self.ROOT)['suites'], [wanted])
        # A file of the worktree is the path, however many words it has.
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'my dir').mkdir()
            (Path(tmp) / 'my dir' / 'a.test.js').write_text('')
            (Path(tmp) / 'order history.test.js').write_text('')
            found = localtests.failed_suites(
                'FAIL web my dir/a.test.js\nFAIL order history.test.js (5.5 s)', tmp)
        self.assertEqual(found['suites'], ['my dir/a.test.js', 'order history.test.js'])

    def test_a_candidate_that_cannot_be_stat_is_no_file(self):
        # A suite name of 252 characters is valid; with the project name before it, the first
        # candidate has 256 and its stat fails with ENAMETOOLONG. ``Path.is_file`` as in Python
        # 3.11 and 3.12, which raises it, so that the case fails the same on every version.
        def is_file(path):
            try:
                return stat.S_ISREG(os.stat(path).st_mode)
            except FileNotFoundError:
                return False
        name = 'x' * 244 + '.test.js'
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(Path, 'is_file', is_file):
            root = Path(tmp)
            (root / name).write_text('')
            with self.assertRaises(OSError):
                os.stat(root / f'web {name}')
            (root / 'jest.txt').write_text(f'FAIL web {name}\nTest Suites: 1 failed, 1 total\n')
            ws = Workspace(root, '.state', 'main')
            passed, _ = ws.run_tests(root, 'cat jest.txt; exit 1', 60)
            self.assertFalse(passed)
            self.assertEqual(ws.failed_suites(root), {'suites': [name], 'reported': 1})

    def test_suites_in_directories_with_spaces_compare_and_are_recorded_whole(self):
        base_root, branch_root = '/srv/wt/issue-7-base', self.ROOT
        base = localtests.failed_suites(
            f'FAIL {base_root}/src/old area/orders.test.js (55 MB heap size)\n'
            'Test Suites: 1 failed, 1 total', base_root)
        branch = localtests.failed_suites(
            f'FAIL {branch_root}/src/new area/orders.test.js (55 MB heap size)\n'
            'Test Suites: 1 failed, 1 total', branch_root)
        self.assertEqual(set(branch['suites']) - set(base['suites']),
                         {'src/new area/orders.test.js'})
        self.assertEqual(set(base['suites']) - set(branch['suites']),
                         {'src/old area/orders.test.js'})
        # Through the verification of the tree, the path stays whole and the list complete.
        gh = LedgerGH()
        ws = TreeWS(tests=(False,))
        ws.failed_suites = lambda path: localtests.failed_suites(
            'FAIL src/order history.test.js\nFAIL src/a.test.js (55 MB heap size)\n'
            'Test Suites: 2 failed, 2 total', path)
        d = Dispatcher(CFG, gh, ws, FakeRunner(), log=lambda _: None, ledger=Ledger(gh))
        d._run_tests((7, 'implement'), '/wt', 1, 'npm test')
        (check,) = gh.records(7, 'verification')
        self.assertEqual(check['failed_suites'], ['src/order history.test.js', 'src/a.test.js'])
        self.assertEqual(check['failed_suites_completeness'], localtests.SUITES_COMPLETE)

    def test_the_workspace_keeps_them_for_the_latest_failed_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'jest.txt').write_text(jest_output(root))
            ws = Workspace(root, '.state', 'main')
            passed, _ = ws.run_tests(root, 'cat jest.txt; exit 1', 60)
            self.assertFalse(passed)
            self.assertEqual(ws.failed_suites(root),
                             {'suites': JEST_SUITES, 'reported': len(JEST_SUITES)})
            self.assertTrue(ws.run_tests(root, 'true', 60)[0])
            self.assertIsNone(ws.failed_suites(root))

    def test_the_verification_of_the_tree_records_them_redacted(self):
        gh = LedgerGH()
        ws = TreeWS(tests=(False,))
        found = {'suites': ['src/a.test.js', '/srv/state/x/b.test.js', '/opt/c.test.js',
                            '/opt/d.test.js'], 'reported': 4}
        ws.failed_suites = lambda path: found
        identities = SimpleNamespace(redactor=Redactor(paths=[('STATE_DIR', '/srv/state')]))
        d = Dispatcher(CFG, gh, ws, FakeRunner(), log=lambda _: None, ledger=Ledger(gh),
                       identities=identities)
        passed, _, entry = d._run_tests((7, 'implement'), '/wt', 1, 'npm test')
        self.assertFalse(passed)
        (check,) = gh.records(7, 'verification')
        # Two paths of the host outside the worktree are one ``<host path>``: the list has
        # fewer suites than the count, and is incomplete.
        self.assertEqual(check['failed_suites'],
                         ['src/a.test.js', '$STATE_DIR/x/b.test.js', '<host path>'])
        self.assertEqual(check['failed_suites_reported'], 4)
        self.assertEqual(check['failed_suites_completeness'], localtests.SUITES_INCOMPLETE)
        body = gh.thread[7][-1]['body']
        self.assertIn('**Suite Jest fallite** (#1201)', body)
        self.assertIn('- `$STATE_DIR/x/b.test.js`', body)
        self.assertIn('L\'elenco è **incompleto**: il conteggio finale di Jest è `4`.', body)
        self.assertNotIn('/srv/state', body)
        # A passing run records none.
        ws.tests = [True]
        d._run_tests((8, 'implement'), '/wt', 1, 'npm test')
        (green,) = gh.records(8, 'verification')
        self.assertNotIn('failed_suites', green)

    def test_the_comment_tells_how_complete_the_list_is(self):
        base = {'type': 'verification', 'kind': 'implement', 'attempt': 1, 'command': 'npm t',
                'outcome': 'fail', 'duration_ms': 1, 'tree_before': 't', 'tree_after': 't',
                'commit': None, 'at': 't', 'failed_suites': ['src/a.test.js']}
        for fields, wanted in (
                ({'failed_suites_reported': 1, 'failed_suites_completeness': 'complete'},
                 'The list is complete: as many suites as the final count of Jest, `1`.'),
                ({'failed_suites_omitted': 2, 'failed_suites_completeness': 'incomplete'},
                 'The list is **incomplete**: the final count of Jest is not reported.'),
                ({'failed_suites_completeness': 'unverifiable'},
                 'Whether the list is complete cannot be told'),
                ({}, 'The list is **incomplete**')):
            with self.subTest(fields):
                body = ledger.render(dict(base, **fields), language='en')
                self.assertIn('**Failed Jest suites** (#1201), read from the whole output:\n'
                              '- `src/a.test.js`', body)
                self.assertIn(wanted, body)
                if 'failed_suites_omitted' in fields:
                    self.assertIn('- … and 2 more', body)


class ConfigTests(unittest.TestCase):
    def test_this_repository_runs_the_changed_modules(self):
        self.assertEqual(CFG.local_tests, 'changed')

    def test_default_is_full_and_unknown_values_are_refused(self):
        data = config_data()
        del data['local_tests']
        self.assertEqual(config.parse_config(data).local_tests, 'full')
        for mode in ('full', 'changed', 'none'):
            self.assertEqual(config.parse_config(dict(data, local_tests=mode)).local_tests, mode)
        for bad in ('all', 'Changed', '', 1, True, ['full']):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_config(dict(data, local_tests=bad))


class ProjectTestsConfigTests(unittest.TestCase):
    """``[tests]`` (ADR 0006, R5): the selection and the format of the CI logs, facts of the
    project, each optional."""

    def without_tests(self, **keys):
        data = {k: v for k, v in config_data().items() if k != 'tests'}
        return dict(data, **keys)

    def test_the_project_declares_the_strategy_of_before_with_its_rules_and_format(self):
        # Without the prefix of the engine's modules since the engine left (ADR 0007, R1).
        # tests/test_ops*.py check ops/ and the runbooks of the roles too (#615).
        self.assertEqual(CFG.tests, Tests(selection='python-unittest-modules',
                                          dir_modules=(('devloop/', 'test_devloop'),
                                                       ('ops/', 'test_ops'),
                                                       ('docs/devloop/roles/', 'test_ops')),
                                          ci_log_format='run-tests'))

    def test_the_project_selects_test_ops_for_ops_and_the_runbooks_of_the_roles(self):
        # #615: local tests after implement and fix, and the pertinence of a CI failure.
        modules = ['test_devloop_watch.py', 'test_doc_links.py', 'test_ops_runbooks.py']
        for path in ('ops/host/setup-supervisor.sh', 'ops/README.md',
                     'docs/devloop/roles/supervisor.md'):
            with self.subTest(path=path):
                self.assertEqual(select_modules([path], modules, CFG.tests),
                                 ['test_ops_runbooks.py'])
        for path in ('docs/devloop/guide.md', 'docs/devloop/roles.md', 'scripts/run-tests.py'):
            with self.subTest(path=path):
                self.assertEqual(select_modules([path], modules, CFG.tests), [])

    def test_the_installation_and_the_code_declare_none(self):
        self.assertEqual(config.Config.tests, Tests())
        self.assertNotIn('tests', config.read_toml(config.DEFAULT_CONFIG))

    def test_without_a_selection_changed_is_full(self):
        cfg = config.parse_config(self.without_tests(local_tests='changed'))
        self.assertEqual((cfg.local_tests, cfg.tests), ('full', Tests()))
        only_format = self.without_tests(local_tests='changed',
                                         tests={'ci_log_format': 'run-tests'})
        self.assertEqual(config.parse_config(only_format).local_tests, 'full')
        for mode in ('full', 'none'):
            self.assertEqual(config.parse_config(self.without_tests(local_tests=mode)).local_tests,
                             mode)
        with_selection = self.without_tests(local_tests='changed',
                                            tests={'selection': 'python-unittest-modules'})
        self.assertEqual(config.parse_config(with_selection).local_tests, 'changed')

    def test_wrong_values_stop_devloop(self):
        for bad, message in (
                ({'selection': 'pytest'}, 'tests.selection: must be one of'),
                ({'selection': 1}, 'tests.selection'),
                ({'ci_log_format': 'junit'}, 'tests.ci_log_format: must be one of'),
                ({'other': 1}, 'unknown keys'),
                ({'source_prefixes': ['ssdlc_']}, 'need tests.selection'),
                ({'dir_modules': {'devloop/': 'test_devloop'}}, 'need tests.selection'),
                ({'selection': 'python-unittest-modules', 'source_prefixes': 'ssdlc_'},
                 'expected a list of strings'),
                ({'selection': 'python-unittest-modules', 'source_prefixes': ['a-b']},
                 'not a name prefix'),
                ({'selection': 'python-unittest-modules', 'source_prefixes': ['']},
                 'not a name prefix'),
                ({'selection': 'python-unittest-modules', 'dir_modules': ['devloop/']},
                 'expected a table'),
                ({'selection': 'python-unittest-modules', 'dir_modules': {'devloop': 'test_d'}},
                 'relative directory'),
                ({'selection': 'python-unittest-modules', 'dir_modules': {'/abs/': 'test_d'}},
                 'relative directory'),
                ({'selection': 'python-unittest-modules', 'dir_modules': {'../up/': 'test_d'}},
                 'relative directory'),
                ({'selection': 'python-unittest-modules', 'dir_modules': {'a//': 'test_d'}},
                 'relative directory'),
                ({'selection': 'python-unittest-modules', 'dir_modules': {'a/': 'devloop'}},
                 'test_<name>'),
                ({'selection': 'python-unittest-modules', 'dir_modules': {'a/': 'test_*'}},
                 'test_<name>'),
                ('python-unittest-modules', 'tests: expected a table')):
            with self.subTest(bad=bad), self.assertRaisesRegex(config.ConfigError, message):
                config.parse_config(self.without_tests(tests=bad))

    def test_the_project_file_declares_them_and_the_overlay_may_replace_them(self):
        project = {'test_cmd': 'make test', 'local_tests': 'changed',
                   'tests': {'selection': 'python-unittest-modules',
                             'source_prefixes': ['lib_'], 'dir_modules': {'app/': 'test_app'},
                             'ci_log_format': 'run-tests'}}
        installation = self.without_tests()
        for key in ('test_cmd', 'local_tests'):
            installation.pop(key, None)
        cfg = config.parse_config(config.compose(installation, project))
        self.assertEqual(cfg.tests, Tests(selection='python-unittest-modules',
                                          source_prefixes=('lib_',),
                                          dir_modules=(('app/', 'test_app'),),
                                          ci_log_format='run-tests'))
        self.assertEqual(cfg.local_tests, 'changed')
        overlay = {'tests': {'source_prefixes': ['core_']}}
        cfg = config.parse_config(config.compose(installation, project, overlay))
        self.assertEqual(cfg.tests.source_prefixes, ('core_',))
        self.assertEqual(cfg.tests.dir_modules, (('app/', 'test_app'),))
        with self.assertRaisesRegex(config.ConfigError, "unknown key 'tests.rules'"):
            config.compose(installation, {'tests': {'rules': []}})

    def test_the_tests_of_the_project_never_become_permissions_of_the_agents(self):
        # ADR 0006, D2: the agents' commands derived from the project's tests are the
        # overlay's alone. The project file's [tests] and test_cmd change no agent's commands.
        installation = self.without_tests()
        installation.pop('test_cmd')
        project = {'test_cmd': 'make check', 'local_tests': 'changed',
                   'tests': {'selection': 'python-unittest-modules',
                             'ci_log_format': 'run-tests'}}
        bare = {'test_cmd': 'make check', 'local_tests': 'changed'}
        # As parse_composed: the agents' commands derive from the test command of the
        # installation or the overlay (``agent_test_cmd``), none here.
        tables = {'config': installation, 'project': project}
        self.assertEqual(config.agent_test_cmd(tables), '')
        with_tests, without = (
            config.parse_config(config.compose(installation, table), agent_test_cmd='')
            for table in (project, bare))
        self.assertEqual(with_tests.tests.selection, 'python-unittest-modules')
        for key, agent in with_tests.agents.items():
            with self.subTest(agent=key):
                other = without.agents[key]
                self.assertEqual((agent.write_args, agent.review_args, agent.write_commands,
                                  agent.review_commands),
                                 (other.write_args, other.review_args, other.write_commands,
                                  other.review_commands))
                self.assertNotIn('make check', agent.write_commands + agent.review_commands)


class DispatcherTests(unittest.TestCase):
    def make(self, runner, ws, mode='changed', ci='pass'):
        self.gh, self.ws = FakeGH(ci=ci), ws
        self.logs = []
        cfg = dataclasses.replace(CFG, local_tests=mode, tests=PREFIXED)
        return Dispatcher(cfg, self.gh, ws, runner, log=self.logs.append)

    def implement(self, files, mode='changed', tests=(True,)):
        runner = FakeRunner(implemented(), implemented())
        ws = FakeWS(files=files, modules=MODULES, tests=tests)
        self.make(runner, ws, mode)._do_implement(7)
        return runner

    def marker(self):
        return markdown.read_marker(self.gh.created[0]['body'], 'pr')['local_tests']

    def test_changed_runs_only_the_pertinent_modules(self):
        self.implement(['ssdlc_impact.py'])
        expected = ['test_impact.py', 'test_impact_more.py', 'test_ssdlc_impact_x.py']
        self.assertEqual(self.ws.commands, [(Path('/wt/issue-7'), cmd(*expected))])
        self.assertNotIn(CFG.test_cmd, self.ws.commands[0][1])
        self.assertEqual(self.marker(), {'mode': 'changed', 'modules': expected})
        self.assertIn('  local tests (changed): ' + ', '.join(expected), self.logs)

    def test_a_change_under_devloop_runs_the_devloop_modules(self):
        self.implement(['devloop/dispatcher.py'])
        self.assertEqual([c for _, c in self.ws.commands],
                         [cmd('test_devloop.py', 'test_devloop_ledger.py')])

    def test_an_empty_set_runs_nothing_and_the_pr_goes_to_ci(self):
        runner = self.implement(['docs/devloop.md'])
        self.assertEqual(self.ws.commands, [])
        self.assertEqual(len(runner.calls), 1)
        self.assertEqual(self.gh.labels[100], {'agent:review'})
        self.assertEqual(self.ws.pushes, [('agent/issue-7', True)])
        self.assertEqual(self.marker(), {'mode': 'changed', 'modules': []})

    def test_a_worktree_with_the_runner_runs_the_selection_in_parallel(self):
        # #1182: the same selection, in a worktree that has scripts/run-tests.py.
        ws = FakeWS(files=['ssdlc_impact.py'], modules=MODULES)
        d = self.make(FakeRunner(), ws)
        expected = ['test_impact.py', 'test_impact_more.py', 'test_ssdlc_impact_x.py']
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(d._local_tests(tmp),
                             (cmd(*expected), {'mode': 'changed', 'modules': expected}))
            (Path(tmp) / 'scripts').mkdir()
            (Path(tmp) / 'scripts' / 'run-tests.py').write_text(localtests.RUN_TESTS_MODULES)
            self.assertEqual(d._local_tests(tmp),
                             ('python3 scripts/run-tests.py ' + ' '.join(expected),
                              {'mode': 'changed', 'modules': expected}))
            ws.files = ['tests/test_other.py']
            self.assertEqual(d._local_tests(tmp)[0], cmd('test_other.py'))
            ws.files = ['docs/devloop.md']
            self.assertEqual(d._local_tests(tmp), (None, {'mode': 'changed', 'modules': []}))

    def test_full_runs_the_test_command_and_none_runs_nothing(self):
        self.implement(['ssdlc_impact.py'], mode='full')
        self.assertEqual([c for _, c in self.ws.commands], [CFG.test_cmd])
        self.assertEqual(self.marker(), {'mode': 'full'})
        self.implement(['ssdlc_impact.py'], mode='none')
        self.assertEqual(self.ws.commands, [])
        self.assertEqual(self.marker(), {'mode': 'none', 'modules': []})
        self.assertEqual(self.gh.labels[100], {'agent:review'})

    def test_retries_apply_to_the_local_tests_recomputed_on_each_attempt(self):
        runner = FakeRunner(implemented(), implemented())
        ws = FakeWS(files=['ssdlc_impact.py'], modules=MODULES, tests=(False, True))
        d = self.make(runner, ws)
        original = ws.run_tests

        def run_tests(path, command, timeout):
            ws.files = ['ssdlc_impact.py', 'tests/test_other.py']  # the second attempt adds it
            return original(path, command, timeout)
        ws.run_tests = run_tests
        d._do_implement(7)
        self.assertEqual(len(runner.calls), 2)
        self.assertIn('FAILED test_x', runner.calls[1][3])
        self.assertEqual([c for _, c in ws.commands],
                         [cmd('test_impact.py', 'test_impact_more.py', 'test_ssdlc_impact_x.py'),
                          cmd('test_impact.py', 'test_impact_more.py', 'test_other.py',
                              'test_ssdlc_impact_x.py')])
        self.assertIn('test_other.py', self.marker()['modules'])

    def test_a_huge_line_of_the_test_output_reaches_the_fix_cut(self):
        # #1122: the AssertionError of one failed test held a whole file of the repository, in a
        # line of about 180 KB; the whole line went into the prompt of the next attempt, and
        # agy, which gets the prompt as one argument, could not start. Each line is now cut,
        # visibly, and the output has a limit, with the lines that tell what failed kept.
        huge = 'AssertionError: ' + 'x' * 180_000
        output = '\n'.join(['FAIL: test_y (test_impact.Case.test_y)',
                            'Traceback (most recent call last):',
                            '  File "tests/test_impact.py", line 9, in test_y',
                            huge] + [f'noise {i}' for i in range(20)]
                           + ['Ran 1 test in 0.1s', 'FAILED (failures=1)'])
        replies = [(1, output), (0, 'OK')]

        def run(argv, **kw):
            code, out = replies.pop(0)
            return subprocess.CompletedProcess(argv, code, out, '')
        real = Workspace('/repo', '.state', 'main', run=run)
        runner = FakeRunner(implemented(), implemented())
        ws = FakeWS(files=['ssdlc_impact.py'], modules=MODULES)
        ws.run_tests = real.run_tests
        self.make(runner, ws)._do_implement(7)
        self.assertEqual(len(runner.calls), 2)
        prompt = runner.calls[1][3]
        section = prompt[prompt.index('## Test failures after your previous attempt'):]
        self.assertLess(len(section), localtests.TEST_OUTPUT_CHARS + 500)
        self.assertIn('FAIL: test_y (test_impact.Case.test_y)', section)
        cut = huge[:localtests.TEST_LINE_CHARS] + localtests.LINE_CUT.format(
            count=len(huge) - localtests.TEST_LINE_CHARS)
        self.assertIn(cut, section)
        self.assertIn('FAILED (failures=1)', section)

    def test_a_local_failure_after_the_retries_escalates_as_before(self):
        runner = self.implement(['ssdlc_impact.py'], tests=(False, False))
        self.assertEqual(len(runner.calls), 1 + CFG.implement_test_retries)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[7], {'agent:needs-operator'})
        self.assertIn('I test locali falliscono', self.gh.comments[-1][1])
        self.assertIn('FAILED test_x', self.gh.comments[-1][1])

    def test_the_fix_marker_records_mode_and_modules(self):
        first = norm(raw_review('request_changes', [finding()]))
        ws = FakeWS(files=['devloop/review.py'], modules=MODULES)
        self.make(FakeRunner(fixed()), ws)._do_fix(pr(labels=['agent:changes'], reviews=[first]))
        record = markdown.read_marker(self.gh.comments[0][1], 'fix')
        self.assertEqual(record['local_tests'],
                         {'mode': 'changed', 'modules': ['test_devloop.py',
                                                         'test_devloop_ledger.py']})


class CiGateTests(unittest.TestCase):
    """Without the full suite locally, a review needs the CI passed; without CI, the full suite
    runs locally before the review."""

    def review(self, mode, checks, tests=(True,)):
        runner = FakeRunner(raw_review())
        self.gh, self.ws = FakeGH(ci=checks), FakeWS(tests=tests)
        d = Dispatcher(dataclasses.replace(CFG, local_tests=mode), self.gh, self.ws, runner,
                       log=lambda m: None)
        p = pr(checks=checks)
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        return runner

    def test_a_head_without_ci_gets_the_full_suite_before_the_review(self):
        for mode in ('changed', 'none'):
            with self.subTest(mode=mode):
                runner = self.review(mode, 'none')
                self.assertEqual(self.ws.commands, [(Path('/wt/pr-100-review'), CFG.test_cmd)])
                self.assertEqual(len(runner.calls), 1)
                self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_a_failing_full_suite_escalates_without_review(self):
        runner = self.review('changed', 'none', tests=(False,))
        self.assertEqual(runner.calls, [])
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertIn('FAILED test_x', self.gh.comments[-1][1])
        self.assertIn('pr-100-review', self.ws.removed)

    def test_passed_ci_or_full_mode_runs_no_local_suite(self):
        for mode, checks in (('changed', 'pass'), ('none', 'pass'), ('full', 'none')):
            with self.subTest(mode=mode, checks=checks):
                runner = self.review(mode, checks)
                self.assertEqual(self.ws.commands, [])
                self.assertEqual(len(runner.calls), 1)


def git(cwd, *args):
    return subprocess.run(['git', *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout


class WorktreeChangesTests(unittest.TestCase):
    def test_the_diff_covers_commits_index_changes_and_new_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            git(root, 'init', '-q', '-b', 'main')
            git(root, 'config', 'user.email', 't@example.com')
            git(root, 'config', 'user.name', 't')
            for name in ('a.py', 'b.py', 'c.py', 'd.py', '.gitignore'):
                (root / name).write_text('*.log\n' if name == '.gitignore' else 'x\n')
            (root / 'tests').mkdir()
            (root / 'tests' / 'test_a.py').write_text('')
            (root / 'tests' / 'helper.py').write_text('')
            git(root, 'add', '-A')
            git(root, 'commit', '-q', '-m', 'base')
            git(root, 'update-ref', 'refs/remotes/origin/main', 'HEAD')
            git(root, 'checkout', '-q', '-b', 'work')
            (root / 'a.py').write_text('committed\n')
            git(root, 'commit', '-q', '-am', 'branch')
            (root / 'b.py').write_text('staged\n')
            git(root, 'add', 'b.py')
            (root / 'c.py').write_text('unstaged\n')
            git(root, 'rm', '-q', 'd.py')
            (root / 'new.py').write_text('')
            (root / 'run.log').write_text('')  # ignored
            ws = Workspace(root, '.state', 'main')
            self.assertEqual(ws.worktree_changes(root), ['a.py', 'b.py', 'c.py', 'd.py', 'new.py'])
            self.assertEqual(ws.test_modules(root), ['test_a.py'])


class ParallelSelectionTests(unittest.TestCase):
    """#1182: a selection run by ``scripts/run-tests.py`` in a real project, read as before."""

    def test_a_failed_module_is_in_the_tail_and_in_the_failed_cases(self):
        passing = 'import unittest\nclass Case(unittest.TestCase):\n    def test_ok(self):\n        pass\n'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scripts').mkdir()
            shutil.copy(REPO / localtests.RUN_TESTS_RUNNER, root / localtests.RUN_TESTS_RUNNER)
            (root / 'tests').mkdir()
            (root / 'tests' / 'test_a.py').write_text(passing)
            (root / 'tests' / 'test_b.py').write_text(
                'import unittest\nclass Case(unittest.TestCase):\n'
                '    def test_bad(self):\n        self.assertEqual(1, 2)\n'
                '    def test_good(self):\n        pass\n')
            (root / 'tests' / 'test_c.py').write_text(passing)
            # Not selected: the runner does not even import it.
            (root / 'tests' / 'test_unselected.py').write_text('import not_a_module_1182\n')
            self.assertTrue(localtests.parallel_runner(root, CFG.tests))
            command = module_command(['test_a.py', 'test_b.py', 'test_c.py'], True)
            ws = Workspace(root, '.state', 'main')
            passed, tail = ws.run_tests(root, command.replace('python3', shlex.quote(sys.executable)),
                                        120)
            self.assertFalse(passed)
            self.assertIn('FAILED MODULE test_b', tail)
            self.assertIn('FAIL: test_bad (test_b.Case', tail)
            self.assertIn('Ran 4 tests', tail)
            self.assertNotIn('not_a_module_1182', tail)
            self.assertEqual(ws.failed_cases(root), ['test_b.Case.test_bad'])
            self.assertEqual(localtests.case_modules(ws.failed_cases(root)), ['test_b.py'])
            # Without the failing module the selection passes.
            command = module_command(['test_a.py', 'test_c.py'], True)
            self.assertTrue(ws.run_tests(root, command.replace('python3', shlex.quote(sys.executable)),
                                         120)[0])
            self.assertEqual(ws.failed_cases(root), [])

    def test_a_runner_that_refuses_the_modules_keeps_the_serial_command(self):
        # Codex review of #1183: a project with the runner before #1182 (only `-j`) and
        # ci_log_format = "run-tests" got the parallel command, which ended with
        # "unrecognized arguments" before any test; without the declaration it runs serially.
        passing = 'import unittest\nclass Case(unittest.TestCase):\n    def test_ok(self):\n        pass\n'
        old_runner = ('import argparse, sys\n'
                      'parser = argparse.ArgumentParser()\n'
                      "parser.add_argument('-j', '--jobs', type=int, default=2)\n"
                      'parser.parse_args(sys.argv[1:])\n')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'scripts').mkdir()
            (root / localtests.RUN_TESTS_RUNNER).write_text(old_runner)
            (root / 'tests').mkdir()
            (root / 'tests' / 'test_a.py').write_text(passing)
            (root / 'tests' / 'test_b.py').write_text(passing)
            python = shlex.quote(sys.executable)
            ws = Workspace(root, '.state', 'main')
            modules = ['test_a.py', 'test_b.py']
            refused = module_command(modules, True).replace('python3', python)
            passed, tail = ws.run_tests(root, refused, 120)
            self.assertFalse(passed)
            self.assertIn('unrecognized arguments', tail)
            self.assertFalse(localtests.parallel_runner(root, CFG.tests))
            command = module_command(modules, localtests.parallel_runner(root, CFG.tests))
            self.assertEqual(command, cmd(*modules))
            self.assertTrue(ws.run_tests(root, command.replace('python3', python), 120)[0])


if __name__ == '__main__':
    unittest.main()
