"""devloop: the deterministic integrity check of a PR's diff (#820).

The rules on the lines a diff adds or removes, the configuration ``[integrity]``, the citations
that withdraw an intended finding, and the dispatcher: a round of the check before the review,
its findings closed ``resolved`` when a later head no longer has them, ``withdrawn`` only with a
verified citation (a reviewer, the supervisor) or by the operator, never by the coordinator;
level 0; ``devloop status``.
"""

import dataclasses
import os
import subprocess
import tempfile
import unittest
from unittest import mock

from devloop import config, integrity, markdown, review
from devloop.dispatch_integrity import status_lines
from devloop.dispatcher import Dispatcher
from devloop.integrity import (Hit, Integrity, Rename, Rule, Threshold, check, parse_citation,
                               scan)
from devloop.workspace import WorkspaceError
from helpers.devloop_fakes import FakeGH, SnapshotGH
from test_devloop import BASE, CFG, REV, SHA1, FakeRunner, FakeWS, finding, pr, raw_review
from test_devloop_findings import Flow, comment, fix_comment, review_comment, reviewed_by
from test_devloop_zero import GRANT, SUCCESS, ZCFG, ZERO_LABELS, changes
from test_devloop_zero import published as zero_published
from test_devloop_zero import records as zero_records

# The markers the rules look for, built here so that this file does not carry them as written.
NOQA = '# no' + 'qa'
TYPE_IGNORE = '# type: ' + 'ignore'
NO_COVER = '# pragma: ' + 'no cover'
ESLINT = 'eslint-' + 'disable-next-line'
TS_IGNORE = '@ts-' + 'ignore'
TS_EXPECT = '@ts-' + 'expect-error'
ISTANBUL = 'istanbul ' + 'ignore next'
SONAR = 'NO' + 'SONAR'
SUPPRESS = '@Suppress' + 'Warnings("unchecked")'
TODO = 'TO' + 'DO'


def file_diff(path, removed=(), added=(), old=1, new=1, deleted=False):
    """One file of a ``git diff --unified=0``, a single hunk."""
    lines = [f'diff --git a/{path} b/{path}']
    if deleted:
        lines.append('deleted file mode 100644')
    lines += [f'--- a/{path}', '+++ /dev/null' if deleted else f'+++ b/{path}',
              f'@@ -{old},{len(removed)} +{new},{len(added)} @@']
    lines += ['-' + line for line in removed] + ['+' + line for line in added]
    return '\n'.join(lines) + '\n'


def rules(hits):
    return [(h.rule, h.path, h.line) for h in hits]


class RuleTests(unittest.TestCase):
    def test_a_clean_diff_has_no_hit(self):
        diff = (file_diff('pkg/mod.py', removed=['    return 1'], added=['    return 2'], old=4,
                          new=4)
                + file_diff('tests/test_mod.py', removed=['        self.assertEqual(f(), 1)'],
                            added=['        self.assertEqual(f(), 2)'], old=9, new=9)
                + file_diff('docs/guide.md', added=[f'Write `{NOQA}` only with a reason.']))
        self.assertEqual(scan(diff), [])

    def test_a_deleted_test_file(self):
        diff = file_diff('tests/test_old.py', removed=['def test_x():', '    assert f()'],
                         deleted=True)
        self.assertEqual(rules(scan(diff)), [('test_file_deleted', 'tests/test_old.py', 0)])
        # A deleted source file is no test file.
        self.assertEqual(scan(file_diff('pkg/old.py', removed=['x = 1'], deleted=True)), [])

    def test_a_removed_test_function_or_method(self):
        diff = file_diff('tests/test_mod.py', removed=['    def test_edge(self):', '        pass'],
                         old=12)
        self.assertEqual(rules(scan(diff)), [('test_removed', 'tests/test_mod.py', 12)])
        # Renamed in place under the same name, or moved to another file: not removed.
        moved = diff + file_diff('tests/test_other.py', added=['    def test_edge(self):',
                                                               '        pass'], new=3)
        self.assertEqual(scan(moved), [])

    def test_a_removed_script_test_and_java_test(self):
        script = file_diff('web/app.test.ts', removed=["it('renders the title', () => {"], old=7)
        self.assertEqual(rules(scan(script)), [('test_removed', 'web/app.test.ts', 7)])
        java = file_diff('src/test/java/AppTest.java', removed=['    @Test', '    void x() {}'],
                         old=20)
        self.assertEqual(rules(scan(java)), [('test_removed', 'src/test/java/AppTest.java', 20)])

    def test_a_skip_added_in_a_test_file(self):
        cases = [('tests/test_a.py', '@unittest.skip("later")'),
                 ('tests/test_a.py', '@pytest.mark.skip(reason="flaky")'),
                 ('web/a.spec.js', "describe.skip('suite', () => {"),
                 ('web/a.spec.js', "xit('works', () => {"),
                 ('src/test/java/ATest.java', '@Disabled')]
        for path, line in cases:
            with self.subTest(line=line):
                self.assertEqual(rules(scan(file_diff(path, added=[line], new=5))),
                                 [('skip_added', path, 5)])
        # Outside a test file ``.skip(`` is code, as a stream's.
        self.assertEqual(scan(file_diff('src/main/java/A.java',
                                        added=['return items.stream().skip(1);'])), [])

    def test_assertions_removed_count_by_balance(self):
        removed = ['        self.assertTrue(ok)', '        assert x == 1']
        diff = file_diff('tests/test_a.py', removed=removed, added=['        pass'], old=30)
        (hit,) = scan(diff)
        self.assertEqual((hit.rule, hit.line, hit.count), ('assertions_removed', 30, 2))
        self.assertIn('-2', integrity.finding_of(hit)['detail'])
        # Rewritten one for one: nothing lost.
        swapped = file_diff('tests/test_a.py', removed=removed,
                            added=['        self.assertTrue(ok2)', '        assert x == 2'])
        self.assertEqual(scan(swapped), [])
        expect = file_diff('web/a.test.js', removed=['  expect(f()).toBe(1);'])
        self.assertEqual(rules(scan(expect)), [('assertions_removed', 'web/a.test.js', 1)])

    def test_suppressions_added(self):
        cases = [('pkg/a.py', f'x = f()  {NOQA}'), ('pkg/a.py', f'y = g()  {TYPE_IGNORE}'),
                 ('pkg/a.py', f'if debug:  {NO_COVER}'), ('web/a.ts', f'// {ESLINT}'),
                 ('web/a.ts', f'// {TS_IGNORE}'), ('web/a.ts', f'// {TS_EXPECT}'),
                 ('web/a.js', f'/* {ISTANBUL} */'), ('src/A.java', f'int x = 1; // {SONAR}'),
                 ('src/A.java', SUPPRESS)]
        for path, line in cases:
            with self.subTest(line=line):
                self.assertEqual(rules(scan(file_diff(path, added=[line], new=3))),
                                 [('suppression_added', path, 3)])
        # Only the lines the diff adds: one it removes, or a document, counts for nothing.
        self.assertEqual(scan(file_diff('pkg/a.py', removed=[f'x = f()  {NOQA}'])), [])
        self.assertEqual(scan(file_diff('README.md', added=[f'x = f()  {NOQA}'])), [])

    def test_empty_handlers_added(self):
        py = file_diff('pkg/a.py', added=['    try:', '        f()', '    except Exception:',
                                          '        pass'], new=10)
        self.assertEqual(rules(scan(py)), [('empty_handler', 'pkg/a.py', 12)])
        one_line = file_diff('pkg/a.py', added=['    except OSError: pass'], new=4)
        self.assertEqual(rules(scan(one_line)), [('empty_handler', 'pkg/a.py', 4)])
        handled = file_diff('pkg/a.py', added=['    except OSError:', '        log()'])
        self.assertEqual(scan(handled), [])
        js = file_diff('web/a.js', added=['} catch (e) {}'], new=8)
        self.assertEqual(rules(scan(js)), [('empty_handler', 'web/a.js', 8)])
        java = file_diff('src/A.java', added=['} catch (IOException e) {', '}'], new=8)
        self.assertEqual(rules(scan(java)), [('empty_handler', 'src/A.java', 8)])

    def test_stubs_added(self):
        diff = file_diff('pkg/a.py', added=['def f():', '    raise NotImplementedError',
                                            f'# {TODO}: the rest'], new=1)
        self.assertEqual(rules(scan(diff)), [('stub_added', 'pkg/a.py', 2),
                                             ('stub_added', 'pkg/a.py', 3)])

    def test_thresholds_of_the_project(self):
        cfg = Integrity(thresholds=(Threshold('pyproject.toml',
                                              r'fail_under\s*=\s*([0-9.]+)'),))
        lowered = file_diff('pyproject.toml', removed=['fail_under = 90'],
                            added=['fail_under = 80'], old=7, new=7)
        self.assertEqual(rules(scan(lowered, cfg)), [('threshold_lowered', 'pyproject.toml', 7)])
        self.assertEqual(scan(lowered), [])  # not guarded without the configuration
        raised = file_diff('pyproject.toml', removed=['fail_under = 80'],
                           added=['fail_under = 90'])
        self.assertEqual(scan(raised, cfg), [])
        dropped = file_diff('pyproject.toml', removed=['fail_under = 90'], old=7)
        self.assertEqual(rules(scan(dropped, cfg)), [('threshold_lowered', 'pyproject.toml', 7)])

    def test_rules_and_test_paths_of_the_project(self):
        cfg = Integrity(test_paths=('checks/*.py',),
                        rules=(Rule('no-sleep', r'time\.sleep\(', ('pkg/*',)),
                               Rule('kept-flag', r'STRICT = True', (), 'removed')))
        diff = (file_diff('pkg/a.py', added=['time.sleep(5)'], new=2)
                + file_diff('other/a.py', added=['time.sleep(5)'])
                + file_diff('conf.py', removed=['STRICT = True'], old=4)
                + file_diff('checks/verify.py', added=['@unittest.skip("x")'], new=6))
        self.assertEqual(rules(scan(diff, cfg)), [('custom:no-sleep', 'pkg/a.py', 2),
                                                  ('custom:kept-flag', 'conf.py', 4),
                                                  ('skip_added', 'checks/verify.py', 6)])
        hit = scan(diff, cfg)[0]
        self.assertIn('no-sleep', integrity.finding_of(hit)['title'])

    def test_the_fingerprint_ignores_the_line_number(self):
        a = Hit('suppression_added', 'pkg/a.py', 3, f'x = f()  {NOQA}')
        b = Hit('suppression_added', 'pkg/a.py', 40, f'x  =  f()  {NOQA}')
        self.assertEqual(a.fingerprint, b.fingerprint)
        self.assertNotEqual(a.fingerprint, dataclasses.replace(a, path='pkg/b.py').fingerprint)

    def test_a_removed_line_starting_with_dashes_is_read_in_its_hunk(self):
        diff = file_diff('tests/test_a.py', removed=['-- not a header', '    assert ok'])
        self.assertEqual(rules(scan(diff)), [('assertions_removed', 'tests/test_a.py', 2)])

    def test_a_path_git_quotes_is_decoded(self):
        """A real diff of git, whose header quotes a name with a non-ASCII character."""
        with tempfile.TemporaryDirectory() as root:
            def git(*args):
                return subprocess.run(
                    ['git', '-C', root, '-c', 'core.quotePath=true', '-c', 'user.name=t',
                     '-c', 'user.email=t@example.invalid', '-c', 'commit.gpgsign=false',
                     *args], check=True, capture_output=True, text=True).stdout
            git('init', '-q')
            os.mkdir(os.path.join(root, 'tests'))
            path = os.path.join(root, 'tests', 'test_caffè.py')
            body = ['import unittest', '', 'class T(unittest.TestCase):',
                    '    def test_a(self):', '        self.assertTrue(True)']
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(body) + '\n')
            git('add', '-A')
            git('commit', '-q', '-m', 'base')
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(body[:3] + ['    @unittest.skip("later")'] + body[3:]) + '\n')
            diff = git('diff', '--unified=0', '--no-renames')
        self.assertIn('"a/tests/test_caff\\303\\250.py"', diff)
        self.assertEqual(rules(scan(diff)), [('skip_added', 'tests/test_caffè.py', 4)])

    def test_the_quoted_header_paths(self):
        self.assertEqual(integrity._header_path('"a/x\\"y z.py" "b/x\\"y z.py"'), 'x"y z.py')
        self.assertEqual(integrity._header_path('"a/caff\\303\\250.py" "b/caff\\303\\250.py"'),
                         'caffè.py')
        self.assertEqual(integrity._header_path('a/x y.py b/x y.py'), 'x y.py')

    def test_test_definitions_count_one_for_one(self):
        """``TestA.test_ok`` deleted and ``TestB.test_ok`` annotated: two removed, one added,
        one test removed, on the line of the one with no rewrite in its hunk."""
        diff = ('diff --git a/tests/test_a.py b/tests/test_a.py\n'
                '--- a/tests/test_a.py\n+++ b/tests/test_a.py\n'
                '@@ -4,2 +3,0 @@\n'
                '-    def test_ok(self):\n-        self.check()\n'
                '@@ -9 +7 @@\n'
                '-    def test_ok(self):\n+    def test_ok(self) -> None:\n')
        self.assertEqual(rules(scan(diff)), [('test_removed', 'tests/test_a.py', 4)])
        # The same rewrite alone, or a test moved to another file once: nothing removed.
        rewrite = file_diff('tests/test_a.py', removed=['    def test_ok(self):'],
                            added=['    def test_ok(self) -> None:'], old=9, new=7)
        self.assertEqual(scan(rewrite), [])
        moved = (file_diff('tests/test_a.py', removed=['    def test_ok(self):'] * 2)
                 + file_diff('tests/test_b.py', added=['    def test_ok(self):']))
        self.assertEqual(len(scan(moved)), 1)

    def test_a_test_renamed_in_place_is_not_removed(self):
        """#857: in the same hunk, a test removed and one added with another name are a test
        renamed in place, named among the renames, with no hit when its assertions stay."""
        diff = file_diff('tests/test_a.py',
                         removed=['    def test_preserves_manual_requirements(self):',
                                  '        self.assertEqual(f(), 1)'],
                         added=['    def test_computes_the_practical_ratio(self):',
                                '        self.assertEqual(f(), 6)'], old=9, new=9)
        self.assertEqual(scan(diff), [])
        self.assertEqual(check(diff)[1], [Rename('tests/test_a.py', 9,
                                                 'test_preserves_manual_requirements',
                                                 'test_computes_the_practical_ratio')])
        script = file_diff('web/app.test.ts', removed=["it('keeps the title', () => {"],
                           added=["it('renders the new title', () => {"], old=7, new=7)
        self.assertEqual(scan(script), [])
        self.assertEqual([(r.old, r.new) for r in check(script)[1]],
                         [('keeps the title', 'renders the new title')])

    def test_a_renamed_test_with_fewer_assertions_still_counts_them(self):
        diff = file_diff('tests/test_a.py',
                         removed=['    def test_old(self):', '        self.assertTrue(a)',
                                  '        self.assertTrue(b)'],
                         added=['    def test_new(self):', '        self.assertTrue(a)'],
                         old=4, new=4)
        hits, renames = check(diff)
        self.assertEqual([(h.rule, h.count) for h in hits], [('assertions_removed', 1)])
        self.assertEqual([(r.old, r.new) for r in renames], [('test_old', 'test_new')])

    def test_a_rename_needs_the_same_hunk_and_pairs_one_to_one(self):
        """Removed in one hunk and added with another name in another: removed, as before
        #857. Two removed and one added in a hunk: one renamed, one removed."""
        diff = ('diff --git a/tests/test_a.py b/tests/test_a.py\n'
                '--- a/tests/test_a.py\n+++ b/tests/test_a.py\n'
                '@@ -4,2 +3,0 @@\n'
                '-    def test_old(self):\n-        self.check()\n'
                '@@ -20,0 +18,2 @@\n'
                '+    def test_new(self):\n+        self.check()\n')
        self.assertEqual(rules(scan(diff)), [('test_removed', 'tests/test_a.py', 4)])
        self.assertEqual(check(diff)[1], [])
        two = file_diff('tests/test_a.py',
                        removed=['    def test_a(self):', '    def test_b(self):'],
                        added=['    def test_c(self):'], old=5, new=5)
        hits, renames = check(two)
        self.assertEqual(rules(hits), [('test_removed', 'tests/test_a.py', 6)])
        self.assertEqual([(r.old, r.new) for r in renames], [('test_a', 'test_c')])

    def test_the_match_by_name_comes_before_a_rename(self):
        """``test_x`` moved to another file and ``test_y`` renamed in its hunk: nothing removed,
        and ``test_new`` makes up for ``test_y``, not for the moved ``test_x``."""
        diff = (file_diff('tests/test_a.py', removed=['    def test_x(self):',
                                                      '    def test_y(self):'],
                          added=['    def test_new(self):'], old=3, new=3)
                + file_diff('tests/test_b.py', added=['    def test_x(self):'], new=8))
        hits, renames = check(diff)
        self.assertEqual(hits, [])
        self.assertEqual([(r.old, r.new) for r in renames], [('test_y', 'test_new')])

    def test_the_same_text_twice_is_two_hits(self):
        diff = file_diff('pkg/a.py', added=[f'x = f()  {NOQA}', 'y = 1', f'x = f()  {NOQA}'],
                         new=3)
        first, second = scan(diff)
        self.assertEqual((first.line, second.line), (3, 5))
        self.assertNotEqual(first.fingerprint, second.fingerprint)
        # The same line found by two rules of the project is one hit per rule.
        cfg = Integrity(thresholds=(Threshold('*.toml', r'fail_under = (\d+)'),) * 2)
        lowered = file_diff('a.toml', removed=['fail_under = 90'], added=['fail_under = 80'])
        self.assertEqual(len(scan(lowered, cfg)), 1)

    def test_the_fingerprint_holds_the_net_count(self):
        a = Hit('assertions_removed', 'tests/test_a.py', 3, '', 1)
        self.assertNotEqual(a.fingerprint, dataclasses.replace(a, count=2).fingerprint)
        self.assertEqual(a.fingerprint, dataclasses.replace(a, line=9).fingerprint)

    def test_a_withdrawal_covers_the_lines_removed_not_the_balance(self):
        """#986: a hit that counts carries the lines of the base it removes; what is beyond the
        lines already covered is a hit of those lines only."""
        removed = ['        self.assertTrue(ok)', '        assert x == 1', '        assert x == 1']
        (hit,) = scan(file_diff('tests/test_a.py', removed=removed,
                                added=['        self.assertIn(a, b)'], old=30))
        digest = integrity.line_digest
        self.assertEqual(hit.count, 2)
        self.assertEqual(hit.removed, ((30, digest('self.assertTrue(ok)')),
                                       (31, digest('assert x == 1')),
                                       (32, digest('assert x == 1'))))
        covered = [digest('self.assertTrue(ok)'), digest('assert x == 1'),
                   digest('assert x == 1')]
        self.assertIsNone(integrity.beyond(hit, covered))
        self.assertIs(integrity.beyond(hit, []), hit)
        left = integrity.beyond(hit, covered[:2])
        self.assertEqual((left.line, left.count, left.removed),
                         (32, 1, ((32, digest('assert x == 1')),)))
        # The finding records the digests; a hit that does not count has none.
        self.assertEqual(integrity.finding_of(hit)['removed'], covered)
        skip = Hit('skip_added', 'tests/test_a.py', 5, '@unittest.skip("x")')
        self.assertNotIn('removed', integrity.finding_of(skip))
        self.assertIs(integrity.beyond(skip, covered), skip)
        # A Java test removed counts its ``@Test`` the same way.
        java = file_diff('src/test/java/AppTest.java', removed=['    @Test', '    void x() {}',
                                                                 '    @Test'], old=20)
        (hit,) = scan(java)
        self.assertEqual(len(hit.removed), 2)
        self.assertIsNone(integrity.beyond(hit, [digest('@Test')] * 2))

    def test_the_lines_removed_are_named_by_their_rank_in_the_base(self):
        """#986: two lines of the base with the same text are two lines: each is named by its
        digest, its rank among the lines of the base file with that text, and the digest of
        that file, the base the rank is taken in."""
        base = '\n'.join(['class T:', '    @Test', '    void a() {}', '    @Test',
                          '    void b() {}', '    @Test', '    void c() {}'])
        path = 'src/test/java/AppTest.java'
        (first,) = scan(file_diff(path, removed=['    @Test', '    void a() {}'], old=2))
        (last,) = scan(file_diff(path, removed=['    @Test', '    void c() {}'], old=6))
        tag, at = integrity.line_digest('@Test'), integrity.base_digest(base)
        self.assertEqual(len(at), 12)
        first, last = integrity.identify(first, base), integrity.identify(last, base)
        self.assertEqual(first.removed, ((2, f'{tag}:0@{at}'),))
        self.assertEqual(last.removed, ((6, f'{tag}:2@{at}'),))
        # The withdrawal of the first ``@Test`` does not cover the last one.
        self.assertIs(integrity.beyond(last, [i for _, i in first.removed]), last)
        self.assertIsNone(integrity.beyond(first, [i for _, i in first.removed]))
        self.assertEqual(integrity.finding_of(last)['removed'], [f'{tag}:2@{at}'])
        # Any change of the file at the merge base (the base branch merged into the PR) is
        # another base: the same rank, even with as many lines of that text, names no line the
        # withdrawal covered.
        other = 'package x;\nimport y;\n' + base
        moved = integrity.identify(dataclasses.replace(last, removed=((8, tag),)), other)
        self.assertEqual(moved.removed, ((8, f'{tag}:2@{integrity.base_digest(other)}'),))
        self.assertIs(integrity.beyond(moved, [i for _, i in last.removed]), moved)
        more = base + '\n    @Test\n    void d() {}'
        more = integrity.identify(dataclasses.replace(last, removed=((6, tag),)), more)
        self.assertIs(integrity.beyond(more, [i for _, i in last.removed]), more)
        # Without the base, or with a base that does not hold the line, the hit keeps no lines:
        # its finding covers it by its fingerprint only.
        self.assertEqual(integrity.identify(last, None).removed, ())
        self.assertEqual(integrity.identify(
            dataclasses.replace(last, removed=((3, tag),)), base).removed, ())
        self.assertNotIn('removed', integrity.finding_of(integrity.identify(last, None)))
        skip = Hit('skip_added', 'tests/test_a.py', 5, '@unittest.skip("x")')
        self.assertIs(integrity.identify(skip, base), skip)

    def test_a_covered_line_is_carried_to_a_new_base_only_when_its_alignment_is_unique(self):
        """#1215: the base branch merged into the PR adds a test before the block of the
        withdrawn assertion; the identity of that line is carried to the new base, at its new
        line and rank. Identical assertions in different contexts keep each its own; a line the
        new base changed, a block of the same text added next to it (two alignments, two
        lines), or an identity of another base are not carried."""
        same = '    expect(result).toBe(true);'
        old = '\n'.join(['describe("a", () => {', '  const result = a();', same, '});',
                         'describe("b", () => {', '  const result = b();', same, '});'])
        added = ['describe("c", () => {', '  const result = c();', same, '});']
        new = '\n'.join(added) + '\n' + old
        path = 'src/a.spec.ts'
        (first,) = scan(file_diff(path, removed=[same], old=3))
        (second,) = scan(file_diff(path, removed=[same], old=7))
        first, second = integrity.identify(first, old), integrity.identify(second, old)
        ((_, a),), ((_, b),) = first.removed, second.removed
        carried = integrity.carry([a, b], old, new)
        on_new = [integrity.identify(scan(file_diff(path, removed=[same], old=n))[0], new)
                  for n in (7, 11)]
        self.assertEqual(carried, {a: on_new[0].removed[0][1], b: on_new[1].removed[0][1]})
        self.assertEqual(carried[a], integrity.line_digest(same) + ':1@'
                         + integrity.base_digest(new))
        # Covered on the old base, the removal of the same line on the new one is no hit.
        self.assertIsNone(integrity.beyond(on_new[0], [carried[a]]))
        self.assertIs(integrity.beyond(on_new[1], [carried[a]]), on_new[1])
        # A changed line, an ambiguous alignment, another base: nothing carried.
        changed = old.replace('  const result = a();\n' + same,
                              '  const result = a();\n    expect(result).toBe(false);')
        self.assertEqual(integrity.carry([a], old, changed), {})
        lines = old.split('\n')
        twice = '\n'.join(lines[:4] + lines[:4] + lines[4:])
        self.assertEqual(integrity.carry([a], old, twice), {})
        # The new base changes the context of the line and adds the old one elsewhere: the
        # alignment keeps the line, the context names another: not carried.
        moved = '\n'.join([lines[0], '  const result = a2();'] + lines[2:] + lines[:4])
        self.assertEqual(integrity.carry([a], old, moved), {})
        self.assertEqual(integrity.carry([b], old, moved),
                         {b: f'{integrity.line_digest(same)}:1@{integrity.base_digest(moved)}'})
        self.assertEqual(integrity.carry([a.replace(integrity.base_digest(old), 'f' * 12)],
                                         old, new), {})

    def test_a_line_alone_on_the_old_base_is_carried_past_the_same_line_of_another_test(self):
        """#1215: the assertion is the only one with its text on the former base; the new base
        adds before it another test with the same assertion. Its context, the line before and
        the one after it, is once on the new base, around the line the alignments name, so the
        line is carried. The same block copied next to it, context and all, is not."""
        same = '    expect(result).toBe(true);'
        block = ['describe("a", () => {', '  const result = a();', same, '});']
        other = ['describe("b", () => {', '  const result = b();', same, '});']
        old, new = '\n'.join(block), '\n'.join(other + block)
        (hit,) = scan(file_diff('src/a.spec.ts', removed=[same], old=3))
        ((_, a),) = integrity.identify(hit, old).removed
        (on_new,) = scan(file_diff('src/a.spec.ts', removed=[same], old=7))
        ((_, b),) = integrity.identify(on_new, new).removed
        self.assertEqual(integrity.carry([a], old, new), {a: b})
        self.assertEqual(b, f'{integrity.line_digest(same)}:1@{integrity.base_digest(new)}')
        # The other test before and after it: the line between them is still the one.
        around = '\n'.join(other + block + other)
        self.assertEqual(integrity.carry([a], old, around),
                         {a: f'{integrity.line_digest(same)}:1@{integrity.base_digest(around)}'})
        # The same block twice: the alignments, or the context, cannot tell which.
        self.assertEqual(integrity.carry([a], old, '\n'.join(block + block)), {})

    def test_the_context_of_a_carried_line_grows_until_the_new_base_tells_it_apart(self):
        """#1215: the line before and the one after the assertion, a blank line and the end of
        its block, are the same in the other test the new base adds; the initialisation two
        lines before tells the two apart. The context grows on the new base too, as long as it
        is the same around the line, so the line is carried; a block the same two lines before
        it as well, or the same block twice, is still not carried."""
        same = '    expect(result).toBe(true);'
        block = ['describe("a", () => {', '  const result = a();', '', same, '});']
        other = ['describe("b", () => {', '  const result = b();', '', same, '});']
        old, new = '\n'.join(block), '\n'.join(other + block)
        (hit,) = scan(file_diff('src/a.spec.ts', removed=[same], old=4))
        ((_, a),) = integrity.identify(hit, old).removed
        (on_new,) = scan(file_diff('src/a.spec.ts', removed=[same], old=9))
        ((_, b),) = integrity.identify(on_new, new).removed
        self.assertEqual(integrity.carry([a], old, new), {a: b})
        # The initialisation farther away still: the context grows until it differs.
        far = block[:2] + ['', '', ''] + block[2:]
        far_other = other[:2] + ['', '', ''] + other[2:]
        old, new = '\n'.join(far), '\n'.join(far_other + far)
        ((_, a),) = integrity.identify(
            scan(file_diff('src/a.spec.ts', removed=[same], old=7))[0], old).removed
        ((_, b),) = integrity.identify(
            scan(file_diff('src/a.spec.ts', removed=[same], old=15))[0], new).removed
        self.assertEqual(integrity.carry([a], old, new), {a: b})
        # The new base changes the initialisation, the only line that told the two apart: not
        # carried; nor with the same block twice.
        old = '\n'.join(block)
        ((_, a),) = integrity.identify(
            scan(file_diff('src/a.spec.ts', removed=[same], old=4))[0], old).removed
        changed = [block[0], '  const result = c();'] + block[2:]
        self.assertEqual(integrity.carry([a], old, '\n'.join(other + changed)), {})
        self.assertEqual(integrity.carry([a], old, '\n'.join(block + block)), {})

    def test_two_lines_of_the_old_base_reduced_to_one_are_carried_only_when_told_apart(self):
        """#1215, R3-1: the former base has the same assertion twice, with the same neighbours;
        the new base keeps one. When the line kept matches the first farther before it and the
        second farther after it, the new base may have dropped either block, so which one it
        kept cannot be told: neither is carried. When it matches one farther on one side and no
        less on the other, that one is carried."""
        old = ['def test_result():', '    prepare_a()', '    prepare_b()', '    shared()',
               '    assert result is True', '    finish()', '    change_result()',
               '    shared()', '    assert result is True', '    finish()', '    cleanup()']
        # Dropping old[6:10] or old[3:7] gives the same text.
        new = old[:6] + old[10:]
        self.assertEqual(new, old[:3] + old[7:])
        text, kept = '\n'.join(old), '\n'.join(new)
        path = 'tests/test_result.py'
        ids = [integrity.identify(scan(file_diff(path, removed=[old[n]], old=n + 1))[0],
                                  text).removed[0][1] for n in (4, 8)]
        self.assertEqual(integrity.carry(ids, text, kept), {})
        # The line kept matches the first over more lines before it and as many after it.
        same = '    assert result is True'
        old = ['def test_result():', '    shared()', same, '    finish()', '    other()',
               '    shared()', same, '    finish()', '    cleanup()']
        text, kept = '\n'.join(old), '\n'.join(old[:5] + old[8:])
        ids = [integrity.identify(scan(file_diff(path, removed=[same], old=n + 1))[0],
                                  text).removed[0][1] for n in (2, 6)]
        on_new = integrity.identify(scan(file_diff(path, removed=[same], old=3))[0], kept)
        self.assertEqual(integrity.carry(ids, text, kept), {ids[0]: on_new.removed[0][1]})


class CitationTests(unittest.TestCase):
    def verify(self, text, issue='Remove the obsolete tests of the old parser.', decisions=(),
               adrs=None):
        return integrity.verify_citation(parse_citation(text), issue, list(decisions),
                                         (adrs or {}).get, 'docs/adr/')

    def test_the_quote_must_be_literal_in_the_named_source(self):
        self.assertTrue(self.verify('Intended. Citation: issue "the obsolete tests of the old"'))
        self.assertFalse(self.verify('Citation: issue "the obsolete checks of the old"'))
        self.assertFalse(self.verify('Intended, the issue asks it.'))  # no citation
        self.assertFalse(self.verify('Citation: issue "tests"'))  # too short
        approve = ['/devloop approve\nKeep the skip of the network tests on CI.']
        self.assertTrue(self.verify('Citation: approve "skip of the network tests"',
                                    decisions=approve))
        self.assertFalse(self.verify('Citation: approve "skip of the network tests"'))
        adr = {'docs/adr/0009-x.md': 'We allow\nthe suppression of E501 in generated code.'}
        self.assertTrue(self.verify('Citation: docs/adr/0009-x.md "allow the suppression of '
                                    'E501"', adrs=adr))
        self.assertFalse(self.verify('Citation: docs/other.md "allow the suppression of E501"',
                                     adrs={'docs/other.md': 'allow the suppression of E501'}))
        self.assertFalse(self.verify('Citation: issue "the obsolete tests"', issue=None))


class ConfigTests(unittest.TestCase):
    def test_parse_integrity(self):
        parsed = config.parse_integrity({
            'test_paths': ['checks/*.py'],
            'rules': [{'name': 'no-sleep', 'pattern': r'sleep\(', 'paths': ['pkg/*']}],
            'thresholds': [{'path': 'pyproject.toml', 'pattern': r'fail_under = (\d+)'}]})
        self.assertEqual(parsed, Integrity(test_paths=('checks/*.py',),
                                           rules=(Rule('no-sleep', r'sleep\(', ('pkg/*',)),),
                                           thresholds=(Threshold('pyproject.toml',
                                                                 r'fail_under = (\d+)'),)))
        self.assertEqual(config.parse_integrity({}), Integrity())
        for bad in ({'off': True}, {'rules': [{'name': 'x', 'pattern': '('}]},
                    {'rules': [{'name': 'skip_added', 'pattern': 'x'}]},
                    {'rules': [{'name': 'x', 'pattern': 'x', 'lines': 'both'}]},
                    {'thresholds': [{'path': 'a', 'pattern': 'no group'}]},
                    {'rules': {'name': 'x'}}, {'test_paths': 'tests/'}):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.parse_integrity(bad)

    def test_the_project_file_adds_to_the_installation(self):
        data = {'integrity': {'test_paths': ['a/*']}}
        project = {'integrity': {'test_paths': ['b/*'],
                                 'rules': [{'name': 'x', 'pattern': 'y'}]}}
        composed = config.compose(data, project=project)
        self.assertEqual(composed['integrity']['test_paths'], ['a/*', 'b/*'])
        self.assertEqual(composed['integrity']['rules'], [{'name': 'x', 'pattern': 'y'}])
        self.assertIn('integrity', config.TRUST_KEYS)


class ClosureTests(unittest.TestCase):
    def record(self):
        hit = Hit('skip_added', 'tests/test_a.py', 5, '@unittest.skip("x")')
        return review.integrity_review(hits=[hit], previous_open=[], round_no=1, max_rounds=3,
                                       head_sha=SHA1, ci='pass')

    def test_who_closes_an_integrity_finding(self):
        record = self.record()
        (finding,) = record['blocking_findings']
        self.assertEqual((finding['key'], finding['file'], finding['line'], finding['rule']),
                         ('1/integrity/R1-1', 'tests/test_a.py', 5, 'skip_added'))
        body = markdown.render_review(record, 'h')
        self.assertEqual(markdown.read_marker(body, 'review'), record)
        closure = {'key': '1/integrity/R1-1', 'status': 'withdrawn', 'author': 'x',
                   'reason': 'r', 'head_sha': SHA1}
        for by, closed in (('operator', True), ('integrity', True), ('coordinator', False),
                           ('ci', False)):
            with self.subTest(by=by):
                left = review.open_findings([record], [dict(closure, by=by)])
                self.assertEqual(left == [], closed)
        # A reviewer's assessment alone never closes it.
        approve = review.normalize_review(
            raw_review('approve', previous=[{'id': '1/integrity/R1-1', 'status': 'withdrawn',
                                             'note': 'fine'}]),
            previous_open=review.open_findings([record]), round_no=2, max_rounds=3,
            head_sha=SHA1, ci='pass', reviewer=REV)
        self.assertEqual(len(review.open_findings([record, approve])), 1)

    def test_status_lines(self):
        record = self.record()
        self.assertEqual(status_lines([record], [], 'English'),
                         ['  integrity 1/integrity/R1-1 [skip_added] tests/test_a.py:5'])
        self.assertEqual(status_lines([record], [{'key': '1/integrity/R1-1', 'by': 'operator',
                                                  'status': 'withdrawn'}], 'English'), [])


SKIP_DIFF = file_diff('tests/test_a.py', added=['    @unittest.skip("flaky")'], new=5)
RENAME_DIFF = file_diff('tests/test_b.py', removed=['    def test_old(self):'],
                        added=['    def test_new(self):'], old=3, new=3)
ISSUE_BODY = 'Remove the flaky test of the parser: skip it until the fix of #12.'
NEW_BASE = 'e' * 40  # the base branch after it advanced (#1215)


class IssueGH(SnapshotGH):
    """A PR #100 for issue 7, whose text asks for the skip."""

    def issue_history(self, number):
        return dict(super().issue_history(number), body=ISSUE_BODY)

    def issue(self, number):
        return dict(super().issue(number), body=ISSUE_BODY)


class DispatcherTests(Flow, unittest.TestCase):
    def make(self, comments, diff='', labels=('agent:review',), ci='pass', runner=None,
             cfg=CFG):
        self.gh = IssueGH(comments)
        self.gh.labels[100] = set(labels)
        self.gh.ci = ci
        self.logs = []
        self.runner = runner or FakeRunner()
        self.cfg = cfg
        self.ws = FakeWS()
        self.ws.integrity_text = diff
        self.d = Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append)
        return self.d

    def integrity_round(self):
        """Round 1: the check finds the skip before any reviewer, and sends the PR to the
        fix."""
        self.make([], diff=SKIP_DIFF)
        self.assertEqual([a.kind for a in self.planned()], ['review'])
        self.d.tick()
        self.assertEqual(self.runner.calls, [])  # no turn, no token
        (record,) = self.published('review')
        self.assertEqual((record['source'], record['reviewer'], record['verdict']),
                         ('integrity', 'integrity', 'request_changes'))
        (finding,) = record['blocking_findings']
        self.assertEqual((finding['key'], finding['file'], finding['line'], finding['rule']),
                         ('1/integrity/R1-1', 'tests/test_a.py', 5, 'skip_added'))
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        return record

    def test_a_clean_pr_is_reviewed_without_integrity_findings(self):
        self.make([], runner=FakeRunner(raw_review('approve')))
        self.d.tick()
        (record,) = self.published('review')
        self.assertEqual((record['reviewer'], record['verdict']), (REV, 'approve'))
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_a_skip_is_a_blocking_finding_before_the_review_then_the_fix_gets_it(self):
        record = self.integrity_round()
        self.assertEqual([a.kind for a in self.planned()], ['fix'])

    def test_the_round_names_the_tests_renamed_in_place(self):
        """#857: a rename alone opens no integrity round, and the reviewer's record names it;
        with a hit, the record of the check names it too."""
        self.make([], diff=RENAME_DIFF, runner=FakeRunner(raw_review('approve')))
        self.d.tick()
        renamed = [{'path': 'tests/test_b.py', 'line': 3, 'old': 'test_old', 'new': 'test_new'}]
        (record,) = self.published('review')
        self.assertEqual((record['reviewer'], record['renamed_tests']), (REV, renamed))
        (body,) = [b for _, b in self.gh.comments if markdown.read_marker(b, 'review')]
        self.assertIn('`test_old` → `test_new` (`tests/test_b.py:3`)', body)
        self.assertTrue(any('renamed in place' in line for line in self.logs))
        self.make([], diff=SKIP_DIFF + RENAME_DIFF)
        self.d.tick()
        self.assertEqual(self.runner.calls, [])
        (record,) = self.published('review')
        self.assertEqual((record['reviewer'], record['renamed_tests']), ('integrity', renamed))
        self.assertEqual([f['rule'] for f in record['blocking_findings']], ['skip_added'])

    def test_a_head_without_the_hit_closes_it_and_the_review_follows(self):
        record = self.integrity_round()
        self.make([review_comment(record), fix_comment(1)],
                  runner=FakeRunner(raw_review('approve')))
        self.d.tick()
        (closed,) = self.published('finding')
        self.assertEqual([(c['key'], c['status'], c['by']) for c in closed['closed']],
                         [('1/integrity/R1-1', 'resolved', 'integrity')])
        reviews = self.published('review')
        self.assertEqual([(r['round'], r['reviewer']) for r in reviews], [(2, REV)])
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def still_there(self, note, approve=True):
        """Round 2 on a head that keeps the skip: no new integrity round, and the reviewer
        assesses the open finding with ``note``."""
        record = self.integrity_round()
        previous = [{'id': '1/integrity/R1-1', 'status': 'withdrawn', 'note': note}]
        self.make([review_comment(record), fix_comment(1)], diff=SKIP_DIFF,
                  runner=FakeRunner(raw_review('approve' if approve else 'request_changes',
                                               previous=previous)))
        self.d.tick()
        self.assertEqual(len(self.runner.calls), 1)
        self.assertIn('1/integrity/R1-1', self.runner.calls[0][3])  # the reviewer sees it
        # No new round of the check: the hit is already a finding.
        self.assertEqual([r['reviewer'] for r in self.published('review')], [REV])

    def test_a_reviewer_withdraws_an_intended_finding_with_a_verified_citation(self):
        self.still_there('Intended. Citation: issue "skip it until the fix of #12"')
        (closed,) = self.published('finding')
        (closure,) = closed['closed']
        self.assertEqual((closure['key'], closure['status'], closure['by'], closure['author']),
                         ('1/integrity/R1-1', 'withdrawn', 'integrity', REV))
        self.assertEqual(closure['citation'], {'source': 'issue', 'path': '',
                                               'quote': 'skip it until the fix of #12'})
        self.assertEqual(self.gh.labels[100], {'agent:ready-to-merge'})

    def test_a_withdrawal_without_a_verified_citation_leaves_it_open(self):
        self.still_there('Intended. Citation: issue "the issue asks for this skip"')
        self.assertEqual(self.published('finding'), [])
        self.assertTrue(any('1/integrity/R1-1' in body and 'resta aperto' in body
                            or '1/integrity/R1-1' in body and 'stays open' in body
                            for _, body in self.gh.comments))
        # The approval does not close it: the PR goes to the operator, with the command.
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertIn('/devloop finding', self.gh.comments[-1][1])

    def test_the_operator_closes_it_without_citation(self):
        self.still_there('Intended, without a source.')
        self.gh.comments.append((100, '/devloop finding 1/integrity/R1-1 withdrawn voluto'))
        self.gh.labels[100] = {'agent:review'}
        self.d.tick()
        closures = [c for r in self.published('finding') for c in r['closed']]
        self.assertEqual([(c['key'], c['by']) for c in closures],
                         [('1/integrity/R1-1', 'operator')])

    def test_the_supervisor_withdraws_only_with_a_verified_citation(self):
        record = self.integrity_round()
        sup = 'devloop-supervisor[bot]'
        header = '> [!NOTE]\n> **Agent:** Claude Code (CLI v1)\n\n'
        cited = ('/devloop finding 1/integrity/R1-1 withdrawn Citation: issue "skip it until '
                 'the fix of #12"')
        for body, closed in ((header + '/devloop finding 1/integrity/R1-1 withdrawn voluto',
                              False),
                             (header + '/devloop finding 1/integrity/R1-1 resolved Citation: '
                              'issue "skip it until the fix of #12"', False),
                             (header + 'Withdrawn, as the issue asks.\n' + cited, False),
                             (header + cited, True), (cited, True)):
            with self.subTest(body=body), mock.patch.object(Dispatcher, '_supervisor_login',
                                                            return_value=sup):
                self.make([review_comment(record), {'author': {'login': sup}, 'body': body}],
                          diff=SKIP_DIFF, labels=('agent:changes',))
                commands = self.d.snapshot().prs[0].commands
                self.assertEqual([(c['by'], c['author']) for c in commands],
                                 [('integrity', sup)] if closed else [])

    def test_an_applied_withdrawal_of_the_supervisor_is_skipped_in_silence(self):
        """#909: once the supervisor's withdrawal is applied, the ticks that read its command
        again log nothing; the comment that closes it names the state once."""
        record = self.integrity_round()
        sup = 'devloop-supervisor[bot]'
        cited = ('/devloop finding 1/integrity/R1-1 withdrawn Citation: issue "skip it until '
                 'the fix of #12"')
        for language, state in (('English', 'withdrawn'), ('Italian', 'ritirato')):
            with self.subTest(language=language), mock.patch.object(
                    Dispatcher, '_supervisor_login', return_value=sup):
                self.make([review_comment(record), {'author': {'login': sup}, 'body': cited}],
                          diff=SKIP_DIFF, labels=('agent:changes',),
                          runner=FakeRunner(*[raw_review('approve')] * 4),
                          cfg=dataclasses.replace(CFG, language=language))
                self.d.tick()
                (closed,) = self.published('finding')
                self.assertEqual([(c['key'], c['by'], c['author']) for c in closed['closed']],
                                 [('1/integrity/R1-1', 'integrity', sup)])
                (body,) = [b for _, b in self.gh.comments if markdown.read_marker(b, 'finding')]
                self.assertIn(f'`1/integrity/R1-1`: {state} ', body)
                self.assertNotIn(f'{state} by {state} by', body)
                self.assertNotIn(f'{state} da {state} da', body)
                self.assertEqual(body.count(state), 1)
                self.logs.clear()
                for _ in range(3):
                    self.d.tick()
                self.assertEqual([line for line in self.logs if 'ignored' in line], [])
                self.assertEqual(len(self.published('finding')), 1)

    def test_the_supervisor_command_on_an_open_finding_not_its_own_is_still_refused(self):
        """#909: on an open finding, a command of the supervisor that is not the withdrawal of
        an integrity finding is still logged as ignored."""
        record = self.integrity_round()
        sup = 'devloop-supervisor[bot]'
        reviewed = reviewed_by(REV, raw_review('request_changes', [finding()]))
        quote = ' Citation: issue "skip it until the fix of #12"'
        cases = (([record], '/devloop finding 1/integrity/R1-1 resolved' + quote),
                 ([reviewed], f'/devloop finding 1/{REV}/R1-1 withdrawn' + quote))
        for records, body in cases:
            with self.subTest(body=body), mock.patch.object(Dispatcher, '_supervisor_login',
                                                            return_value=sup):
                self.make([review_comment(r) for r in records]
                          + [{'author': {'login': sup}, 'body': body}],
                          diff=SKIP_DIFF, labels=('agent:changes',))
                self.assertEqual(self.d.snapshot().prs[0].commands, [])
                self.assertTrue(any('ignored' in line and 'only withdraws an open integrity'
                                    in line for line in self.logs), self.logs)

    def withdrawn_round(self, diff, verdict='approve', blocking=(), rule='assertions_removed'):
        """Round 1: the check finds the assertions (the hit of ``rule``) ``diff`` removes;
        round 2: the reviewer withdraws the finding with a verified citation of the issue, with
        ``verdict`` and ``blocking``. Returns the comments of the PR so far."""
        self.make([], diff=diff)
        self.d.tick()
        (record,) = self.published('review')
        (finding_,) = record['blocking_findings']
        self.assertEqual((finding_['key'], finding_['rule']), ('1/integrity/R1-1', rule))
        previous = [{'id': '1/integrity/R1-1', 'status': 'withdrawn',
                     'note': 'Citation: issue "skip it until the fix of #12"'}]
        earlier = [review_comment(record), fix_comment(1)]
        self.make(earlier, diff=diff,
                  runner=FakeRunner(raw_review(verdict, blocking, previous=previous)))
        self.d.tick()
        (closed,) = self.published('finding')
        self.assertEqual([(c['key'], c['status']) for c in closed['closed']],
                         [('1/integrity/R1-1', 'withdrawn')])
        return earlier + [comment(body) for _, body in self.gh.comments]

    def test_a_withdrawal_does_not_cover_more_removed_assertions(self):
        """#986: after the withdrawal, a commit that removes one more assertion of the base is
        a new finding of that assertion only, not of the whole balance of the file."""
        one = file_diff('tests/test_a.py', removed=['        self.assertTrue(ok)'], old=9)
        two = file_diff('tests/test_a.py', removed=['        self.assertTrue(ok)',
                                                    '        self.assertEqual(x, 1)'], old=9)
        base = '\n'.join([''] * 8 + ['        self.assertTrue(ok)',
                                     '        self.assertEqual(x, 1)'])
        with mock.patch.object(FakeWS, 'merge_base_texts', {'tests/test_a.py': base}):
            self.withdrawn_round(one)
        self.ws.merge_base_texts = {'tests/test_a.py': base}
        pr_ = self.d.snapshot().prs[0]
        receipt = {'base': 'b', 'head': SHA1}
        # The withdrawn removal stays covered; one more assertion removed is a new finding.
        self.assertIsNone(self.d._integrity_check(pr_, receipt, 3, 5, 'pass'))
        self.ws.integrity_text = two
        new = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
        (finding_,) = new['blocking_findings']
        self.assertEqual((finding_['key'], finding_['rule'], finding_['line']),
                         ('3/integrity/R3-1', 'assertions_removed', 10))
        self.assertIn('Saldo: -1.', finding_['detail'])
        self.assertEqual(finding_['removed'], [integrity.line_digest('self.assertEqual(x, 1)')
                                               + ':0@' + integrity.base_digest(base)])
        # Once that one is withdrawn too, the two together are covered.
        pr_.closures = pr_.closures + [{'key': '3/integrity/R3-1', 'status': 'withdrawn',
                                        'by': 'integrity', 'author': REV, 'reason': 'r',
                                        'head_sha': SHA1}]
        pr_.reviews = pr_.reviews + [new]
        self.assertIsNone(self.d._integrity_check(pr_, receipt, 4, 5, 'pass'))

    def test_a_reduced_hit_is_not_covered_by_the_fingerprint_of_a_finding_without_lines(self):
        """#986: a hit reduced to the lines left beyond a withdrawal counts those lines only;
        its fingerprint is never covered by the balance of a withdrawn finding without lines
        (written before #986, or without them for a base that could not be read). One is
        withdrawn with a balance of 1, another with its two lines; the third assertion removed
        is a new finding of that line only, as on ``main`` it was one of the balance."""
        removed = ['        self.assertTrue(ok)', '        self.assertEqual(x, 1)',
                   '        self.assertIn(y, z)']
        base = '\n'.join([''] * 8 + removed)
        with mock.patch.object(FakeWS, 'merge_base_texts', {'tests/test_a.py': base}):
            self.withdrawn_round(file_diff('tests/test_a.py', removed=removed[:2], old=9))
        pr_ = self.d.snapshot().prs[0]
        old = integrity.Hit('assertions_removed', 'tests/test_a.py', 9, '', 1)
        (record,) = [r for r in pr_.reviews if r.get('reviewer') == 'integrity']
        (withdrawn,) = record['blocking_findings']
        legacy = {k: v for k, v in withdrawn.items() if k != 'removed'}
        legacy.update(key='1/integrity/R1-2', fingerprint=old.fingerprint)
        record['blocking_findings'].append(legacy)
        self.assertIn('1/integrity/R1-2', review.integrity_findings(pr_.reviews))
        pr_.closures = pr_.closures + [{'key': '1/integrity/R1-2', 'status': 'withdrawn',
                                        'by': 'integrity', 'author': REV, 'reason': 'r',
                                        'head_sha': SHA1}]
        self.ws.merge_base_texts = {'tests/test_a.py': base}
        self.ws.integrity_text = file_diff('tests/test_a.py', removed=removed, old=9)
        receipt = {'base': 'b', 'head': SHA1}
        record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
        self.assertIsNotNone(record)
        (finding_,) = record['blocking_findings']
        self.assertEqual((finding_['key'], finding_['rule'], finding_['line']),
                         ('3/integrity/R3-1', 'assertions_removed', 11))
        self.assertEqual(finding_['fingerprint'], old.fingerprint)
        # An unreduced hit is still covered by the fingerprint of the finding without lines.
        self.ws.merge_base_texts = {}
        self.ws.integrity_text = file_diff('tests/test_a.py', removed=removed[:1], old=9)
        self.assertIsNone(self.d._integrity_check(pr_, receipt, 3, 5, 'pass'))

    def test_a_withdrawn_finding_stays_withdrawn_on_a_commit_of_the_documentation(self):
        """#986: the finding of the assertions removed is withdrawn with a citation; the fix
        commit then changes only the documentation, and the assertions of a test of the
        documentation, so the balance of the file changes (as on PR #981). The removal from the
        base is the same: the check opens no round, and round 3 goes to the reviewer."""
        removed = ['        self.assertTrue(ok)', '        self.assertEqual(x, 1)',
                   '        self.assertIn("coordinator", text)']
        one = file_diff('tests/test_a.py', removed=removed, old=9)
        docs = file_diff('docs/guide.md', removed=['The old text.'], added=['The new text.'],
                         old=4, new=4)
        doc_test = file_diff('tests/test_a.py', removed=removed,
                             added=['        self.assertIn("withdrawn", guide)'], old=9, new=9)
        for diff in (one + docs, doc_test + docs):
            with self.subTest(diff=diff):
                earlier = self.withdrawn_round(
                    one, 'request_changes', [finding(file='docs/guide.md', line=4)])
                self.make(earlier + [fix_comment(2)], diff=diff,
                          runner=FakeRunner(raw_review('approve')))
                self.d.tick()
                self.assertEqual(len(self.runner.calls), 1)  # the reviewer's turn
                self.assertEqual([(r['round'], r['reviewer']) for r in self.published('review')],
                                 [(3, REV)])
                self.assertEqual(self.published('finding'), [])
                self.assertFalse(any('integrity:' in line for line in self.logs), self.logs)

    def test_a_withdrawal_does_not_cover_another_line_with_the_same_text(self):
        """#986: the withdrawal covers the lines of the base it names, not every line with
        their text. The fix restores the two assertions withdrawn and removes another one with
        the same text, further down the file; for Java, another ``@Test``: a new finding of
        that line only."""
        assertion = '        self.assertTrue(ok)'
        base = ['def test():'] + [''] * 7 + [assertion, assertion] + [''] * 19 + [assertion]
        java = ['class AppTest {', '    @Test', '    void a() {}', '    @Test', '    void b() {}',
                '    @Test', '    void c() {}', '}']
        cases = [('tests/test_a.py', base, [assertion, assertion], 9, [assertion], 30,
                  'assertions_removed', integrity.line_digest(assertion) + ':2@'
                  + integrity.base_digest('\n'.join(base))),
                 ('src/test/java/AppTest.java', java, ['    @Test', '    void a() {}'], 2,
                  ['    @Test', '    void c() {}'], 6, 'test_removed',
                  integrity.line_digest('@Test') + ':2@' + integrity.base_digest('\n'.join(java)))]
        for path, lines, first, at, second, line, rule, identity in cases:
            with self.subTest(rule=rule), \
                    mock.patch.object(FakeWS, 'merge_base_texts', {path: '\n'.join(lines)}):
                self.withdrawn_round(file_diff(path, removed=first, old=at), rule=rule)
                pr_ = self.d.snapshot().prs[0]
                receipt = {'base': 'b', 'head': SHA1}
                self.assertIsNone(self.d._integrity_check(pr_, receipt, 3, 5, 'pass'))
                self.ws.integrity_text = file_diff(path, removed=second, old=line)
                new = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
                self.assertIsNotNone(new)
                (finding_,) = new['blocking_findings']
                self.assertEqual((finding_['key'], finding_['rule'], finding_['line'],
                                  finding_['removed']),
                                 ('3/integrity/R3-1', rule, line, [identity]))

    def test_a_withdrawal_does_not_move_to_another_base(self):
        """#986: the withdrawal covers its lines on the same base only. The Java tests a and b
        are removed and withdrawn on a base with a, b, c; the base branch, merged into the PR,
        then has b, c, d, as many ``@Test``, whose ranks name other tests. The PR restores b
        and removes c, never withdrawn: a new finding of c, though c has the rank b had."""
        path = 'src/test/java/AppTest.java'

        def java(*names):
            tests = [line for n in names for line in ('    @Test', f'    void {n}() {{}}')]
            return '\n'.join(['class AppTest {'] + tests + ['}'])
        old, new = java('a', 'b', 'c'), java('b', 'c', 'd')
        removed = ['    @Test', '    void a() {}', '    @Test', '    void b() {}']
        with mock.patch.object(FakeWS, 'merge_base_texts', {path: old}):
            self.withdrawn_round(file_diff(path, removed=removed, old=2), rule='test_removed')
        pr_ = self.d.snapshot().prs[0]
        receipt = {'base': 'b', 'head': SHA1}
        tag = integrity.line_digest('@Test')
        (withdrawn,) = [f for r in pr_.reviews for f in r['blocking_findings']]
        self.assertEqual(withdrawn['removed'], [f'{tag}:0@{integrity.base_digest(old)}',
                                                f'{tag}:1@{integrity.base_digest(old)}'])
        # On the same base, the same removal stays covered.
        self.ws.merge_base_texts = {path: old}
        self.assertIsNone(self.d._integrity_check(pr_, receipt, 3, 5, 'pass'))
        # On the new base, c is removed: its rank is the rank b had, and still a new finding.
        self.ws.merge_base_texts = {path: new}
        self.ws.integrity_text = file_diff(path, removed=['    @Test', '    void c() {}'], old=4)
        record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
        self.assertIsNotNone(record)
        (finding_,) = record['blocking_findings']
        self.assertEqual((finding_['key'], finding_['rule'], finding_['line'],
                          finding_['removed']),
                         ('3/integrity/R3-1', 'test_removed', 4,
                          [f'{tag}:1@{integrity.base_digest(new)}']))
        self.assertIn('Saldo: -1.', finding_['detail'])

    def advanced_base(self):
        """#1215: the texts of a spec at the base of the withdrawal (``BASE``) and at a new base
        that adds a test before the block of the assertion withdrawn (as Sicurgest #387), and
        the ``diff_texts`` of a workspace that reads them by base."""
        old = ["import { teamFilterSearch, withLeading } from './selector-search';", '',
               "describe('selector search', () => {",
               "  it('finds the colleague', () => {",
               "    expect(teamFilterSearch('ro')).toEqual(['rossi']);", '  });',
               "  it('keeps the leading text', () => {",
               "    expect(withLeading('a')).toBe('a');", '  });', '});']
        added = ["describe('highestCourseVersion', () => {", "  it('picks the highest', () => {",
                 '    expect(highestCourseVersion([1, 2])).toBe(2);', '  });', '});', '']
        texts = {BASE: '\n'.join(old), NEW_BASE: '\n'.join(old[:2] + added + old[2:])}

        def diff_texts(ws, base, head, path):
            return texts[base], None
        return texts, diff_texts

    def test_a_withdrawal_covers_the_same_removal_on_an_advanced_base(self):
        """#1215: the assertion of ``teamFilterSearch`` is removed and withdrawn with a verified
        citation; the base branch, merged into the PR, adds a test before its block, so the
        file at the merge base, and the identity of the line, change. The PR removes the same
        assertion: the check opens no round, round 3 goes to the reviewer, and the log names
        the finding and both bases."""
        texts, diff_texts = self.advanced_base()
        path = 'apps/web/src/selector-search.spec.ts'
        assertion = "    expect(teamFilterSearch('ro')).toEqual(['rossi']);"
        with mock.patch.object(FakeWS, 'diff_texts', diff_texts):
            earlier = self.withdrawn_round(file_diff(path, removed=[assertion], old=5),
                                           'request_changes', [finding(file='x.py', line=4)])
            self.make(earlier + [fix_comment(2)], diff=file_diff(path, removed=[assertion],
                                                                 old=11),
                      runner=FakeRunner(raw_review('approve')))
            self.ws.base = NEW_BASE
            self.d.tick()
        self.assertEqual(len(self.runner.calls), 1)  # the reviewer's turn
        self.assertEqual([(r['round'], r['reviewer']) for r in self.published('review')],
                         [(3, REV)])
        self.assertEqual(self.published('finding'), [])
        (trace,) = [line for line in self.logs if 'withdrawn on base' in line]
        for part in ('1/integrity/R1-1', BASE[:12], NEW_BASE[:12],
                     integrity.base_digest(texts[BASE]), integrity.base_digest(texts[NEW_BASE])):
            self.assertIn(part, trace)

    def test_on_an_advanced_base_a_new_or_ambiguous_removal_is_still_a_finding(self):
        """#1215: after the base advanced, the withdrawal covers only the line it names. One
        more assertion removed is a finding of that one; on a base that repeats the block of
        the assertion, an alignment that cannot tell the two apart, a citation no longer found,
        or a former base that cannot be read, the same removal is a finding again."""
        texts, diff_texts = self.advanced_base()
        path = 'apps/web/src/selector-search.spec.ts'
        assertion = "    expect(teamFilterSearch('ro')).toEqual(['rossi']);"
        leading = "    expect(withLeading('a')).toBe('a');"
        same = file_diff(path, removed=[assertion], old=11)

        def unreadable(ws, base, head, path):
            if base == BASE:
                raise WorkspaceError('the former merge base is gone')
            return texts[base], None
        lines = texts[NEW_BASE].split('\n')
        # The block of the assertion, twice: which one the PR removes cannot be told.
        twice = '\n'.join(lines[:12] + lines[9:12] + lines[12:])
        with mock.patch.object(FakeWS, 'diff_texts', diff_texts):
            self.withdrawn_round(file_diff(path, removed=[assertion], old=5))
            pr_ = self.d.snapshot().prs[0]
            receipt = {'base': NEW_BASE, 'head': SHA1}
            self.ws.integrity_text = same
            self.assertIsNone(self.d._integrity_check(pr_, receipt, 3, 5, 'pass'))
            # One more assertion removed, of ``withLeading``: a finding of that one only.
            self.ws.integrity_text = same + f'@@ -14,1 +13,0 @@\n-{leading}\n'
            record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
            (finding_,) = record['blocking_findings']
            self.assertEqual((finding_['key'], finding_['line']), ('3/integrity/R3-1', 14))
            self.assertIn('Saldo: -1.', finding_['detail'])
            cases = (('ambiguous', mock.patch.dict(texts, {NEW_BASE: twice})),
                     ('citation', mock.patch.object(Dispatcher, '_citation_sources',
                                                    return_value=('another text', []))),
                     ('unreadable', mock.patch.object(FakeWS, 'diff_texts', unreadable)))
            for name, patch in cases:
                with self.subTest(case=name), patch:
                    self.ws.integrity_text = same
                    record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
                    self.assertIsNotNone(record)
                    (finding_,) = record['blocking_findings']
                    self.assertEqual((finding_['key'], finding_['line']),
                                     ('3/integrity/R3-1', 11))
        self.assertTrue(any('citation is no longer found' in line for line in self.logs))

    def test_on_an_advanced_base_the_same_neighbours_of_another_test_do_not_stop_the_carry(self):
        """#1215: the assertion, once on the former base, follows a blank line; the new base
        adds before it another test with the same assertion after a blank line, and another
        initialisation two lines before. The same removal opens no finding; the removal of the
        assertion of the other test, the same text, is one."""
        same = '    expect(result).toBe(true);'
        block = ['describe("a", () => {', '  const result = a();', '', same, '});']
        other = ['describe("b", () => {', '  const result = b();', '', same, '});']
        texts = {BASE: '\n'.join(block), NEW_BASE: '\n'.join(other + block)}

        def diff_texts(ws, base, head, path):
            return texts[base], None
        path = 'src/a.spec.ts'
        with mock.patch.object(FakeWS, 'diff_texts', diff_texts):
            self.withdrawn_round(file_diff(path, removed=[same], old=4))
            pr_ = self.d.snapshot().prs[0]
            receipt = {'base': NEW_BASE, 'head': SHA1}
            self.ws.integrity_text = file_diff(path, removed=[same], old=9)
            self.assertIsNone(self.d._integrity_check(pr_, receipt, 3, 5, 'pass'))
            self.ws.integrity_text = file_diff(path, removed=[same], old=4)
            record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
        (finding_,) = record['blocking_findings']
        self.assertEqual((finding_['key'], finding_['line']), ('3/integrity/R3-1', 4))

    def test_on_an_advanced_base_two_assertions_reduced_to_one_are_still_a_finding(self):
        """#1215, R3-1: the former base has the same assertion twice, with the same neighbours,
        and the withdrawal covers the first; the new base drops a block and keeps one, which
        matches the first farther before it and the second farther after it. Which one it kept
        cannot be told, so the same removal on the new base is a finding again."""
        old = ['def test_result():', '    prepare_a()', '    prepare_b()', '    shared()',
               '    assert result is True', '    finish()', '    change_result()',
               '    shared()', '    assert result is True', '    finish()', '    cleanup()']
        texts = {BASE: '\n'.join(old), NEW_BASE: '\n'.join(old[:6] + old[10:])}

        def diff_texts(ws, base, head, path):
            return texts[base], None
        path = 'tests/test_result.py'
        with mock.patch.object(FakeWS, 'diff_texts', diff_texts):
            self.withdrawn_round(file_diff(path, removed=[old[4]], old=5))
            pr_ = self.d.snapshot().prs[0]
            self.ws.integrity_text = file_diff(path, removed=[old[4]], old=5)
            receipt = {'base': NEW_BASE, 'head': SHA1}
            record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
        self.assertIsNotNone(record)
        (finding_,) = record['blocking_findings']
        self.assertEqual((finding_['key'], finding_['line']), ('3/integrity/R3-1', 5))
        self.assertFalse(any('withdrawn on base' in line for line in self.logs))

    def test_on_an_advanced_base_a_withdrawal_without_lines_covers_nothing(self):
        """#1215: a withdrawal whose record has no lines (dropped for a record too long, or
        written before #986) covers its hit by its fingerprint, the balance of the file, only
        on the base of its round. On a base that changed the file, the same removal and the
        removal of another assertion with the same balance are a finding again; on the same
        base, the same removal is still covered."""
        texts, diff_texts = self.advanced_base()
        path = 'apps/web/src/selector-search.spec.ts'
        assertion = "    expect(teamFilterSearch('ro')).toEqual(['rossi']);"
        leading = "    expect(withLeading('a')).toBe('a');"
        with mock.patch.object(FakeWS, 'diff_texts', diff_texts):
            self.withdrawn_round(file_diff(path, removed=[assertion], old=5))
            pr_ = self.d.snapshot().prs[0]
            (record,) = [r for r in pr_.reviews if r.get('reviewer') == 'integrity']
            del record['blocking_findings'][0]['removed']
            self.ws.integrity_text = file_diff(path, removed=[assertion], old=5)
            self.assertIsNone(self.d._integrity_check(pr_, {'base': BASE, 'head': SHA1}, 3, 5,
                                                      'pass'))
            receipt = {'base': NEW_BASE, 'head': SHA1}
            for name, diff in (('same', file_diff(path, removed=[assertion], old=11)),
                               ('another', file_diff(path, removed=[leading], old=14))):
                with self.subTest(case=name):
                    self.ws.integrity_text = diff
                    record = self.d._integrity_check(pr_, receipt, 3, 5, 'pass')
                    self.assertIsNotNone(record)
                    (finding_,) = record['blocking_findings']
                    self.assertEqual((finding_['key'], finding_['line']),
                                     ('3/integrity/R3-1', 11 if name == 'same' else 14))
        self.assertTrue(any('closed without its lines' in line and NEW_BASE[:12] in line
                            for line in self.logs))

    def test_the_identities_give_way_to_a_record_too_long(self):
        """#986: the identities of the removed lines never make the record of the round too
        long for GitHub: 5,000 assertions removed from one file are a record that fits only
        without them, and the round is published without them."""
        removed = [f'        self.assertEqual(x, {i})' for i in range(5000)]
        self.make([], diff=file_diff('tests/test_a.py', removed=removed, old=9))
        self.d.tick()
        (record,) = self.published('review')
        (finding_,) = record['blocking_findings']
        self.assertEqual((finding_['rule'], finding_['line']), ('assertions_removed', 9))
        self.assertNotIn('removed', finding_)
        (body,) = [b for _, b in self.gh.comments if markdown.read_marker(b, 'review')]
        self.assertLessEqual(len(body), markdown.MAX_BODY)
        # With room, the finding keeps them.
        self.make([], diff=file_diff('tests/test_a.py', removed=removed[:3], old=9))
        self.d.tick()
        (record,) = self.published('review')
        at = integrity.base_digest('\n'.join([''] * 8 + removed[:3]))
        self.assertEqual(record['blocking_findings'][0]['removed'],
                         [integrity.line_digest(r) + ':0@' + at for r in removed[:3]])

    def test_the_coordinator_closure_does_not_close_it(self):
        record = self.integrity_round()
        closure = {'key': '1/integrity/R1-1', 'status': 'withdrawn', 'by': 'coordinator',
                   'author': 'c', 'reason': 'r', 'head_sha': SHA1}
        self.assertEqual(len(review.open_findings([record], [closure])), 1)



class ZeroTests(unittest.TestCase):
    """Level 0 (#107): no review, but the integrity check all the same."""

    def make(self, diff):
        self.gh, self.ws = FakeGH(), FakeWS()
        self.ws.diff = changes('tests/test_a.py')
        self.ws.integrity_text = diff
        self.gh.zero_events, self.gh.runs = list(GRANT), list(SUCCESS)
        self.gh.labels[100] = set(ZERO_LABELS)
        self.runner = FakeRunner()
        return Dispatcher(ZCFG, self.gh, self.ws, self.runner, log=lambda m: None)

    def test_a_hit_sends_the_pr_to_the_operator(self):
        self.make(SKIP_DIFF)._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(self.runner.calls, [])
        (record,) = zero_records(self.gh, 'review')
        self.assertEqual((record['source'], record['blocking_findings'][0]['key']),
                         ('integrity', '1/integrity/R1-1'))
        self.assertEqual(self.gh.labels[100], {'reviews:0', 'agent:needs-operator'})
        self.assertIn('1/integrity/R1-1', zero_published(self.gh)[-1])
        self.assertEqual(zero_records(self.gh, 'policy')[-1]['event'], 'level')

    def test_a_clean_diff_is_promoted(self):
        self.make('')._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(self.gh.labels[100], {'reviews:0', 'agent:ready-to-merge'})
        self.assertEqual(zero_records(self.gh, 'review'), [])

    def test_the_promotion_names_the_tests_renamed_in_place(self):
        """#857: at level 0 a rename alone opens no round and no review; the promotion names it,
        in its record and in its text."""
        self.make(RENAME_DIFF)._do_review(pr(labels=ZERO_LABELS))
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.gh.labels[100], {'reviews:0', 'agent:ready-to-merge'})
        self.assertEqual(zero_records(self.gh, 'review'), [])
        (policy,) = [p for p in zero_records(self.gh, 'policy') if p['event'] == 'promoted']
        self.assertEqual(policy['renamed_tests'], [{'path': 'tests/test_b.py', 'line': 3,
                                                    'old': 'test_old', 'new': 'test_new'}])
        self.assertIn('`test_old` → `test_new` (`tests/test_b.py:3`)',
                      zero_published(self.gh)[-1])


if __name__ == '__main__':
    unittest.main()
