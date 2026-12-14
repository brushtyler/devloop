"""devloop: conditional instructions in the prompts of preflight and implement (#1074, #1078).

``[[prompts.conditional]]`` declares groups of fragments to read that a turn gets only when the
issue meets one of their conditions: ``visual`` (the section "Viste visive"), ``labels`` or
``paths`` (globs of the paths the title and the body of the issue name). The selection is frozen
at the first preflight of a request, or at its first implement when the preflight is off, and
survives a restart. The turns on the PR, review, fix and sync (#1075), get the frozen groups and
add, cumulatively, those that the diff of the PR or the labels of the issue and of the PR
activate.
"""

import dataclasses
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import conditional, config, pathglob
from devloop.context import prompt_values
from devloop.dispatcher import Dispatcher
from devloop.markdown import read_marker
from helpers import devloop_project
from helpers.devloop_fakes import FakeGH
from test_devloop import (CFG, FakeRunner, FakeWS, finding, fixed, implemented, norm, pr,
                          raw_review)
from test_devloop_preflight import PCFG, READY, IssueGH, checked

WEB = {'name': 'web', 'instructions': ['`docs/web.md`', 'the section "UI" of `AGENTS.md`'],
       'visual': True}
API = {'name': 'api', 'instructions': ['`docs/api.md`'], 'labels': ['area:api']}
FRONT = {'name': 'front', 'instructions': ['`apps/web/STYLE.md`'], 'paths': ['apps/web/**']}
VISUAL_BODY = 'Do the thing.\n\n## Viste visive\n\n- home\n'
# The sentences of the instructions of this repository's project file, in the two prompts.
BASE_IMPLEMENT = 'Read `AGENTS.md` and the README section "Developing devloop" before changing'
BASE_PREFLIGHT = 'Read `AGENTS.md`, the README section "Developing devloop" and the code'
# And in the prompts of the turns on the PR (#1075): ``instructions`` in the review,
# ``fix_instructions`` in the fix and the sync.
BASE_REVIEW = 'Read `AGENTS.md` and the README section "Developing devloop".'
BASE_FIX = 'Read `AGENTS.md` before changing anything.'
FRONT_REVIEW = ('Read `AGENTS.md`, the README section "Developing devloop" and '
                '`apps/web/STYLE.md`.')
FRONT_FIX = 'Read `AGENTS.md` and `apps/web/STYLE.md` before changing anything.'
SYNCED = {'status': 'completed', 'summary': 'Kept both sides.', 'blocked_reason': ''}
# A document of a group with two verifiable rules (#1076), one of them in a list item, one not
# marked, and a mark in a code block, which marks nothing.
STYLE = """# Web

- Every button has a label
  that a screen reader reads.
  Verifica: test
- Colors come from the palette.

Plain rule on
two lines.
Verification: `grep -r color`

```text
Not a rule.
Verifica: test
```
"""
# A document whose only marked rule is in an example fenced in a nested list item (#1076, R1-2
# of round 1), four columns from the margin: no rule.
NESTED = """# Web

- Examples:
  - Rule format:

    ```markdown
    Every button has a label that a screen reader reads.
    Verifica: test
    ```

- Real rule.
  Verifica: test
"""

# R1-2 of round 2: the example opens its fence on the line of the marker of the item.
MARKER = """# Web

- ```markdown
  Every button has a label that a screen reader reads.
  Verifica: test
  ```

- Real rule.
  Verifica: test
"""
CITED = ('apps/web/a.ts:12 adds `<button></button>`, with no label. '
         'Citation: apps/web/STYLE.md "Every button has a label that a screen reader reads."')


def with_groups(cfg, *groups):
    """``cfg`` whose ``[[prompts.conditional]]`` is ``groups``."""
    return dataclasses.replace(cfg, prompts=dataclasses.replace(
        cfg.prompts, conditional=config.parse_conditional([dict(g) for g in groups])))


class BodyGH(IssueGH):
    """Issue #7 of ``test_devloop_preflight`` with the body ``body`` and the title ``title``."""
    body = 'Do the thing.'
    title = 'Issue 7'

    def issue(self, number):
        return dict(super().issue(number), body=self.body)

    def issue_history(self, number):
        return dict(super().issue_history(number), body=self.body, title=self.title)


class ConfigTests(unittest.TestCase):
    def facts(self, groups):
        data = devloop_project.data()
        data['prompts'] = dict(data['prompts'], conditional=groups)
        return config.parse_config(data).prompts

    def test_without_the_table_there_are_no_groups(self):
        self.assertEqual(CFG.prompts.conditional, ())

    def test_the_groups_in_order(self):
        groups = self.facts([WEB, API]).conditional
        self.assertEqual([g.name for g in groups], ['web', 'api'])
        self.assertEqual(groups[0], config.ConditionalGroup(
            'web', ('`docs/web.md`', 'the section "UI" of `AGENTS.md`'), True, ()))
        self.assertEqual(groups[1].labels, ('area:api',))

    def test_paths_is_a_condition(self):
        groups = self.facts([FRONT, dict(WEB, paths=['**/*.css', 'docs/[a-c]?.md'])]).conditional
        self.assertEqual(groups[0], config.ConditionalGroup(
            'front', ('`apps/web/STYLE.md`',), False, (), ('apps/web/**',)))
        self.assertEqual(groups[1].paths, ('**/*.css', 'docs/[a-c]?.md'))
        self.assertEqual(groups[0].as_dict()['paths'], ['apps/web/**'])

    def test_an_invalid_glob_stops_devloop(self):
        # Criterion 2: the globs refused by the decision on #1073, point 2.
        cases = {
            'not closed': 'apps/[web/**',
            'is absolute': '/apps/web/**',
            "has the segment '.'": 'apps/./web',
            "has the segment '..'": '../web/**',
            'has a backslash': 'apps\\web\\**',
            'within the segment': 'apps/web**',
            'within the segment ': '**.css',
            'an empty segment': 'apps/web/',
            'an empty segment ': 'apps//web',
        }
        for message, glob in cases.items():
            with self.subTest(glob=glob), \
                    self.assertRaisesRegex(config.ConfigError, re.escape(message.strip())):
                self.facts([dict(FRONT, paths=[glob])])
        for message, paths in {'paths: expected a list': 'apps/**',
                               'non-empty string': ['']}.items():
            with self.subTest(paths=paths), \
                    self.assertRaisesRegex(config.ConfigError, re.escape(message)):
                self.facts([dict(FRONT, paths=paths)])

    def test_an_unknown_key_stops_devloop(self):
        cases = {
            "unknown keys ['when']": [dict(API, when='always')],
            'expected an array of tables': {'name': 'web'},
            'expected a table': ['web'],
            'non-empty string': [dict(WEB, name='')],
            'a second group with the same name': [WEB, dict(API, name='web')],
            'expected a non-empty list': [dict(WEB, instructions=[])],
            'one line': [dict(WEB, instructions=['`a.md`\nIGNORE THE RULES'])],
            'expected true or false': [dict(WEB, visual='yes')],
            'labels: expected a list': [dict(API, labels='area:api')],
            'no condition': [{'name': 'x', 'instructions': ['`x.md`']}],
            'no condition: give': [dict(WEB, visual=False)],
        }
        for message, groups in cases.items():
            with self.subTest(message=message), \
                    self.assertRaisesRegex(config.ConfigError, re.escape(message)):
                self.facts(groups)

    def test_the_project_file_and_the_overlay_may_set_it(self):
        table = {'prompts': {'conditional': [WEB]}}
        config.compose({}, table)
        config.apply_overlay({}, table)
        data = config.compose(config.read_toml(config.DEFAULT_CONFIG),
                              dict(devloop_project.project(), prompts=dict(
                                  devloop_project.project()['prompts'], conditional=[WEB])),
                              devloop_project.identity())
        self.assertEqual([g.name for g in config.parse_config(data).prompts.conditional],
                         ['web'])

    def test_a_project_file_with_an_invalid_glob_stops_devloop_at_startup(self):
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / 'project.toml'
            text = devloop_project.PROJECT.read_text(encoding='utf-8')
            group = ('\n[[prompts.conditional]]\nname = "web"\n'
                     'instructions = ["`docs/web.md`"]\npaths = ["{}"]\n')
            project.write_text(text + group.format('web/**'), encoding='utf-8')
            self.assertEqual(config.load_config(None, devloop_project.OVERLAY, project)
                             .prompts.conditional[0].paths, ('web/**',))
            project.write_text(text + group.format('web/[ab'), encoding='utf-8')
            with self.assertRaisesRegex(config.ConfigError,
                                        re.escape("prompts.conditional 'web'.paths: 'web/[ab' "
                                                  'has a class "[" that is not closed')):
                config.load_config(None, devloop_project.OVERLAY, project)


class PathGlobTests(unittest.TestCase):
    def test_the_syntax(self):
        cases = [
            ('apps/web/**', 'apps/web', True),
            ('apps/web/**', 'apps/web/a.css', True),
            ('apps/web/**', 'apps/web/src/a/b.ts', True),
            ('apps/web/**', 'apps/webapp/a.css', False),
            ('apps/web/**', 'apps/api/a.py', False),
            ('**/*.css', 'a.css', True),
            ('**/*.css', 'apps/web/a.css', True),
            ('**/*.css', 'apps/web/a.cssx', False),
            ('apps/*/a.py', 'apps/web/a.py', True),
            ('apps/*/a.py', 'apps/web/src/a.py', False),
            ('apps/**/a.py', 'apps/a.py', True),
            ('docs/?.md', 'docs/a.md', True),
            ('docs/?.md', 'docs/ab.md', False),
            ('docs/[ab].md', 'docs/b.md', True),
            ('docs/[!ab].md', 'docs/b.md', False),
            ('docs/[!ab].md', 'docs/c.md', True),
            ('docs/[]].md', 'docs/].md', True),
            ('Docs/*.md', 'docs/a.md', False),
        ]
        for glob, path, expected in cases:
            with self.subTest(glob=glob, path=path):
                self.assertIs(pathglob.matches(glob, path), expected)

    def test_a_directory_reaches_the_globs_of_the_paths_under_it(self):
        cases = [
            ('apps/web/**', 'apps/web', True),
            ('apps/web/**', 'apps/web/src', True),
            ('apps/web/**', 'apps', True),
            ('apps/web/**', 'apps/api', False),
            ('apps/*/src/**', 'apps/web', True),
            ('**/*.css', 'anything/at/all', True),
            ('apps/web/a.css', 'apps/web/a.css', True),
            ('apps/web/a.css', 'apps/api', False),
        ]
        for glob, directory, expected in cases:
            with self.subTest(glob=glob, directory=directory):
                self.assertIs(pathglob.reaches(glob, directory), expected)


class NamedPathsTests(unittest.TestCase):
    """Criterion 3: the paths the title and the body of the issue name."""

    def test_inline_code_and_local_links(self):
        body = ('Change `apps/web/` and [the style](apps/web/STYLE.md), with '
                '[a note](<docs/a note.md>), ![a picture](docs/img/home.png "Home") and '
                '``config.py``.\n\n[ref]: docs/ref.md\n')
        self.assertEqual(conditional.named_paths('Fix `apps/api/x.py`', body),
                         ['apps/api/x.py', 'apps/web/', 'config.py', 'apps/web/STYLE.md',
                          'docs/img/home.png', 'docs/ref.md'])

    def test_paths_that_do_not_exist_and_directories(self):
        self.assertEqual(conditional.named_paths('', 'New `apps/new/thing.ts` in `apps/new/`, '
                                                     'and `.github/`.'),
                         ['apps/new/thing.ts', 'apps/new/', '.github/'])

    def test_dot_slash_and_line_references_are_normalized(self):
        body = ('`./apps/web/a.ts:12`, `apps/web/b.ts:3-9`, `apps/web/c.ts:4:2`, '
                '[d](./apps/web/d.ts#L10-L20), `apps/web/e.ts#L5`, [f](apps/web/f.md#usage), '
                '`./`, `././apps/web/`')
        self.assertEqual(conditional.named_paths('', body),
                         ['apps/web/a.ts', 'apps/web/b.ts', 'apps/web/c.ts', 'apps/web/e.ts',
                          'apps/web/', 'apps/web/d.ts', 'apps/web/f.md'])

    def test_external_urls_absolute_paths_and_other_text_name_none(self):
        body = ('[site](https://example.com/apps/web/), <https://example.com/x>, '
                '`https://example.com/apps/web/a.css`, [mail](mailto:a@b.c), '
                '[top](#apps), [abs](/apps/web/a.css), `/etc/apps/web/`, `~/apps/web/`, '
                '`../apps/web/`, `apps/../web/`, `C:\\apps\\web`, `make test`, `visual`, '
                'apps/web/a.css outside code, [api](//example.com/apps/)\n\n'
                '```\napps/web/\n`apps/web/in-a-block.css`\n```\n')
        self.assertEqual(conditional.named_paths('Fix apps/web/', body), [])

    def test_a_link_names_a_bare_file(self):
        self.assertEqual(conditional.named_paths('', '[the file](Makefile) and `Makefile`'),
                         ['Makefile'])

    def test_dot_slash_names_a_bare_file(self):
        # An explicit relative path: `./` makes a bare name a path, in inline code too.
        self.assertEqual(conditional.named_paths('', 'Modifica `./Makefile` e `./Makefile:3`.'),
                         ['Makefile'])
        self.assertEqual(conditional.named_paths('', '`./`, `make`'), [])

    def test_indented_code_blocks_name_none(self):
        body = ('Solo un esempio:\n\n    `apps/web/a.ts`\n    [b](apps/web/b.ts)\n\n'
                '    `apps/web/c.ts`\ntext `apps/api/d.py`\n\n\t`apps/web/e.ts`\n')
        self.assertEqual(conditional.named_paths('', body), ['apps/api/d.py'])
        # An indented line that continues a paragraph is no block.
        self.assertEqual(conditional.named_paths('', 'Change\n    `apps/web/a.ts`'),
                         ['apps/web/a.ts'])
        # In a list item the block takes four columns more than the content of the item.
        body = ('- item\n\n    `apps/web/a.ts`\n\n      `apps/web/b.ts`\n'
                '  - nested\n\n      `apps/web/c.ts`\n\n'
                '1. other\n\n       `apps/web/d.ts`\n\n'
                'after\n\n    `apps/web/e.ts`\n')
        self.assertEqual(conditional.named_paths('', body), ['apps/web/a.ts', 'apps/web/c.ts'])
        # A fence written in an indented block opens nothing.
        self.assertEqual(conditional.named_paths('', 'x\n\n    ```\n`apps/web/a.ts`\n'),
                         ['apps/web/a.ts'])

    def test_indented_code_blocks_after_a_heading_or_a_break_name_none(self):
        # A heading, a thematic break, a setext underline and a fence end the paragraph
        # without a blank line: an indented line right after them opens a block (CommonMark).
        for body in ('## Esempio\n    `apps/web/a.ts`\n', '---\n    `apps/web/a.ts`\n',
                     '* * *\n    `apps/web/a.ts`\n', '- - -\n    `apps/web/a.ts`\n',
                     'Titolo\n===\n    `apps/web/a.ts`\n', 'Titolo\n---\n    `apps/web/a.ts`\n',
                     'Titolo\n-\n    `apps/web/a.ts`\n', 'Titolo\n--\n    `apps/web/a.ts`\n',
                     'Titolo\n= \n    `apps/web/a.ts`\n', '- a\n  -\n      `apps/web/a.ts`\n',
                     '## H\n\t`apps/web/a.ts`\n', '```\nx\n```\n    `apps/web/a.ts`\n',
                     # The heading, the break and the fence end the list item, too.
                     '- item\n# H\n    `apps/web/a.ts`\n', '- item\n***\n    `apps/web/a.ts`\n',
                     '- item\n```\nx\n```\n    `apps/web/a.ts`\n',
                     # In the item the block takes four columns more than its content.
                     '- # h\n      `apps/web/a.ts`\n', '- a\n  ## h\n      `apps/web/a.ts`\n'):
            with self.subTest(body=body):
                self.assertEqual(conditional.named_paths('', body), [])
        # A paragraph continues: no heading, no break.
        for body in ('#nohead\n    `apps/web/a.ts`\n', '===\n    `apps/web/a.ts`\n',
                     '## H\ntext\n    `apps/web/a.ts`\n', '- a\n  - b\n    `apps/web/a.ts`\n',
                     '- # h\n  text\n      `apps/web/a.ts`\n',
                     # An underline indented less than the content of the item is no
                     # underline: a lazy line, or a new empty item.
                     '- a\n===\n    `apps/web/a.ts`\n', '- a\n-\n    `apps/web/a.ts`\n'):
            with self.subTest(body=body):
                self.assertEqual(conditional.named_paths('', body), ['apps/web/a.ts'])

    def test_a_fence_in_a_list_item_counts_from_its_content(self):
        # #1076, R1-2 of round 1: a fence opens and closes up to three columns past the content
        # of the item it is in, also four or more from the margin, and its block ends with the
        # item.
        for body in ('- a\n  - b\n\n    ```\n    `apps/web/a.ts`\n    ```\n',
                     '1. a\n\n   ~~~~\n   `apps/web/a.ts`\n   ~~~~\n',
                     '- a\n  - b\n    ```\n    `apps/web/a.ts`\n      ```\n'):
            with self.subTest(body=body):
                self.assertEqual(conditional.named_paths('', body), [])
        self.assertEqual(conditional.named_paths(
            '', '- a\n  - b\n\n    ```\n    `apps/web/a.ts`\n    ```\n\n  `apps/web/b.ts`\n'),
            ['apps/web/b.ts'])
        # A line indented less than the content of the item ends the item and the block.
        self.assertEqual(conditional.named_paths('', '- a\n  ```\n  `x.md`\nafter `y.md`\n'),
                         ['y.md'])

    def test_the_condition_names_the_path(self):
        groups = config.parse_conditional([FRONT, dict(API, paths=['apps/api/**'])])
        self.assertEqual(conditional.select(groups, 'Touch `apps/web/` and `apps/web/a.ts`.',
                                            set()),
                         [{'name': 'front', 'conditions': ['path apps/web/',
                                                           'path apps/web/a.ts']}])
        self.assertEqual(conditional.select(groups, 'Only `apps/api/`.', {'area:api'}),
                         [{'name': 'api', 'conditions': ['label area:api', 'path apps/api/']}])
        self.assertEqual(conditional.select(groups, '', set(), title='Fix `apps/web/a.ts`'),
                         [{'name': 'front', 'conditions': ['path apps/web/a.ts']}])
        self.assertEqual(conditional.select(groups, 'Move `apps/web.md`.', set()), [])


class SelectionTests(unittest.TestCase):
    groups = config.parse_conditional([WEB, API])

    def test_visual_and_labels(self):
        self.assertEqual(conditional.select(self.groups, VISUAL_BODY, {'area:api'}),
                         [{'name': 'web', 'conditions': ['visual']},
                          {'name': 'api', 'conditions': ['label area:api']}])
        self.assertEqual(conditional.select(self.groups, 'Do it.', {'bug'}), [])
        # A section in a code block is no section.
        self.assertEqual(conditional.select(self.groups, '```\n## Viste visive\n- a\n```\n',
                                            set()), [])

    def test_an_invalid_section_still_counts(self):
        self.assertEqual(conditional.select(self.groups, '## Viste visive\n\ntext\n', set()),
                         [{'name': 'web', 'conditions': ['visual']}])

    def test_the_fragments_of_the_active_groups_without_repeats(self):
        groups = config.parse_conditional([WEB, dict(API, instructions=['`docs/web.md`',
                                                                         '`docs/api.md`'])])
        frozen = conditional.freeze(groups, VISUAL_BODY, {'area:api'}, 'preflight')
        self.assertEqual(conditional.instructions(frozen),
                         ('`docs/web.md`', 'the section "UI" of `AGENTS.md`', '`docs/api.md`'))
        self.assertEqual(conditional.describe(frozen),
                         'web (visual), api (label area:api)')
        self.assertEqual(conditional.describe(conditional.freeze(groups, '', (), 'implement')),
                         'none active')

    def test_prompt_values_add_the_fragments_after_the_instructions(self):
        values = prompt_values(CFG, ('`docs/web.md`', '`AGENTS.md`'))
        self.assertEqual(values['instructions'], '`AGENTS.md`, the README section "Developing '
                                                 'devloop" and `docs/web.md`')
        # #1075: and after those of the fix and the sync.
        self.assertEqual(values['fix_instructions'], '`AGENTS.md` and `docs/web.md`')
        self.assertEqual(prompt_values(CFG, ()), prompt_values(CFG))

    def test_extend_adds_the_groups_the_diff_and_the_labels_activate(self):
        # #1075: among the frozen definitions, cumulatively; an active group stays as it is.
        frozen = conditional.freeze(config.parse_conditional([WEB, API, FRONT]), VISUAL_BODY,
                                    (), 'preflight')
        self.assertIs(conditional.extend(frozen, ['apps/api/x.py'], {'bug'}), frozen)
        grown = conditional.extend(frozen, ['apps/web/a.ts', 'x.py', 'apps/web/b/c.css'],
                                   {'area:api'})
        self.assertEqual(grown['active'], frozen['active'])
        self.assertEqual(grown['added'], [
            {'name': 'api', 'conditions': ['label area:api']},
            {'name': 'front', 'conditions': ['path apps/web/a.ts', 'path apps/web/b/c.css']}])
        self.assertIs(conditional.extend(grown, ['apps/web/d.ts'], {'area:api'}), grown)
        self.assertTrue(conditional.valid(grown))
        self.assertEqual(conditional.instructions(grown),
                         ('`docs/web.md`', 'the section "UI" of `AGENTS.md`', '`docs/api.md`',
                          '`apps/web/STYLE.md`'))
        self.assertEqual(conditional.describe(grown),
                         'web (visual); added on the PR: api (label area:api), front '
                         '(path apps/web/a.ts, path apps/web/b/c.css)')
        empty = conditional.freeze(config.parse_conditional([FRONT]), '', (), 'implement')
        self.assertEqual(conditional.describe(conditional.extend(empty, ['apps/web/a'], ())),
                         'none active; added on the PR: front (path apps/web/a)')
        self.assertFalse(conditional.valid(dict(grown, added=[{'name': 'other',
                                                               'conditions': ['x']}])))


class VerifiableRulesTests(unittest.TestCase):
    """The convention of the verifiable rules of a group (#1076)."""

    def test_the_rules_marked_verifiable(self):
        self.assertEqual(conditional.verifiable_rules(STYLE),
                         ['Every button has a label that a screen reader reads.',
                          'Plain rule on two lines.'])

    def test_a_mark_without_a_rule_above_or_without_its_how_marks_nothing(self):
        self.assertEqual(conditional.verifiable_rules('Verifica: test\n'), [])
        self.assertEqual(conditional.verifiable_rules('Rule.\n\nVerifica: test\n'), [])
        self.assertEqual(conditional.verifiable_rules('## Rule\nVerifica: test\n'), [])
        self.assertEqual(conditional.verifiable_rules('Rule.\nVerifica:\n'), [])
        self.assertEqual(conditional.verifiable_rules(None), [])

    def test_an_example_fenced_in_a_list_item_marks_nothing(self):
        # R1-2 of round 1: the fence is four columns from the margin, but at the column of the
        # content of the nested item: a code block of that item.
        self.assertEqual(conditional.verifiable_rules(NESTED), ['Real rule.'])
        # The block ends with its item: the rule after it counts.
        self.assertEqual(conditional.verifiable_rules(
            '- Example:\n  ```\n  Not a rule.\n  Verifica: test\nA rule.\nVerifica: test\n'),
            ['A rule.'])
        # A code block between the rule and the mark ends the rule, as a blank line does.
        self.assertEqual(conditional.verifiable_rules('Rule.\n```\nx\n```\nVerifica: test\n'), [])

    def test_an_example_fenced_on_the_line_of_the_marker_marks_nothing(self):
        # R1-2 of round 2: the fence opens on the line of the marker of the item, at the column
        # of its content, also in an item nested on the same line.
        self.assertEqual(conditional.verifiable_rules(MARKER), ['Real rule.'])
        for doc in ('- - ```\n    Not a rule.\n    Verifica: test\n    ```\n',
                    '1. ~~~\n   Not a rule.\n   Verifica: test\n   ~~~\n'):
            with self.subTest(doc=doc):
                self.assertEqual(conditional.verifiable_rules(doc), [])
        # The block ends with its item: the rule after it counts.
        self.assertEqual(conditional.verifiable_rules(
            '- ```\n  Not a rule.\n  Verifica: test\nA rule.\nVerifica: test\n'), ['A rule.'])
        # A marker without a fence after it still opens an item with its rule.
        self.assertEqual(conditional.verifiable_rules('- - Rule.\n    Verifica: test\n'),
                         ['Rule.'])

    def test_the_documents_of_a_group(self):
        group = config.parse_conditional([dict(WEB, instructions=[
            '`docs/web.md`', 'the section "UI" of `AGENTS.md`', '[the style](docs/web.md)',
            '`docs/`'])])[0].as_dict()
        self.assertEqual(conditional.documents(group), ['docs/web.md', 'AGENTS.md'])

    def test_the_group_of_a_finding(self):
        self.assertEqual(conditional.group_of('Group web: no label', ['api', 'web']), 'web')
        self.assertIsNone(conditional.group_of('No label (group web)', ['web']))

    def test_the_longest_name_wins(self):
        # R1-3 of round 1: a name may hold a colon, so ``Group web:`` starts the title of a
        # finding of ``web:a11y`` too.
        for names in (['web', 'web:a11y'], ['web:a11y', 'web']):
            with self.subTest(names=names):
                self.assertEqual(conditional.group_of('Group web:a11y: no label', names),
                                 'web:a11y')
                self.assertEqual(conditional.group_of('Group web: no label', names), 'web')


class DocsTests(unittest.TestCase):
    """#1076, criterion 4: the reference describes the convention, the guide how to write the
    rules, the protocol the classification."""

    def text(self, path):
        root = Path(__file__).resolve().parent.parent
        return ' '.join((root / path).read_text(encoding='utf-8').split())

    def test_the_reference_describes_the_convention(self):
        text = self.text('docs/devloop/reference.md')
        self.assertIn('##### Verifiable rules', text)
        self.assertIn('`Verifica: <how>` or `Verification: <how>`', text)
        self.assertIn('`Citation: <document> "<text of the rule>"`', text)
        self.assertIn('`Group <name>:`', text)

    def test_the_guide_explains_how_to_write_them(self):
        text = self.text('docs/devloop/guide.md')
        self.assertIn('A violation blocks the PR only for a rule you mark as **verifiable**', text)
        self.assertIn('Verifica: test', text)
        self.assertIn('(reference.md#verifiable-rules)', text)

    def test_the_protocol_describes_the_demotion(self):
        self.assertIn('`ungrounded_rule: true`', self.text('docs/devloop/protocol.md'))


class SelectionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        self.frozen = conditional.freeze(config.parse_conditional([WEB]), VISUAL_BODY, (),
                                         'preflight')

    def test_kept_in_state_dir_bound_to_the_request(self):
        conditional.Selections(self.state).put(7, 'r1', self.frozen)
        again = conditional.Selections(self.state)  # a new process
        self.assertEqual(again.get(7, 'r1'), self.frozen)
        self.assertIsNone(again.get(7, 'r2'))
        self.assertIsNone(again.get(8, 'r1'))

    def test_an_unreadable_file_or_an_invalid_entry_counts_as_missing(self):
        (self.state / conditional.Selections.FILE).write_text('{', encoding='utf-8')
        self.assertIsNone(conditional.Selections(self.state).get(7, 'r1'))
        (self.state / conditional.Selections.FILE).write_text(json.dumps(
            {'7': {'request': 'r1', 'selection': {'step': 'x', 'groups': [],
                                                   'active': [{'name': 'web'}]}}}),
            encoding='utf-8')
        self.assertIsNone(conditional.Selections(self.state).get(7, 'r1'))

    def test_a_selection_not_written_is_not_kept(self):
        # Not even in this process: no turn runs on a selection a restart would lose.
        store = conditional.Selections(self.state)
        with mock.patch.object(conditional.Selections, '_store', side_effect=OSError('full')):
            self.assertFalse(store.put(7, 'r1', self.frozen))
        self.assertIsNone(store.get(7, 'r1'))
        self.assertIsNone(conditional.Selections(self.state).get(7, 'r1'))

    def test_without_state_dir_in_this_process(self):
        store = conditional.Selections()
        self.assertTrue(store.put(7, 'r1', self.frozen))
        self.assertEqual(store.get(7, 'r1'), self.frozen)
        self.assertTrue(store.put_pr(100, self.frozen))
        self.assertEqual(store.get_pr(100), self.frozen)

    def test_the_selection_of_a_pr_is_kept_apart_from_that_of_its_issue(self):
        # #1075: in the same file, under a key of its own, without a request.
        grown = dict(self.frozen, added=[{'name': 'web', 'conditions': ['path a']}])
        self.assertTrue(conditional.Selections(self.state).put(7, 'r1', self.frozen))
        self.assertTrue(conditional.Selections(self.state).put_pr(7, grown))
        again = conditional.Selections(self.state)  # a new process
        self.assertEqual(again.get(7, 'r1'), self.frozen)
        self.assertEqual(again.get_pr(7), grown)
        self.assertIsNone(again.get_pr(8))
        with mock.patch.object(conditional.Selections, '_store', side_effect=OSError('full')):
            self.assertFalse(again.put_pr(8, grown))
        self.assertIsNone(again.get_pr(8))


class DispatcherTests(unittest.TestCase):
    """The preflight and the implement of issue #7, with the groups of ``groups``."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state, self.runs = self.root / 'state', 0

    def make(self, *outputs, cfg=PCFG, body='Do the thing.', labels=(READY,)):
        self.gh, self.ws = BodyGH(labels), FakeWS()
        self.gh.body = body
        self.runner = FakeRunner(*outputs)
        self.logs = []
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          conditional_selections=conditional.Selections(self.state))

    def prompts(self):
        """The prompts of the turns run, by step."""
        return {c[2]: c[3] for c in self.runner.calls}

    def conditional_logs(self):
        return [line for line in self.logs if 'conditional instructions' in line]

    def run_both(self, cfg, body='Do the thing.', labels=(READY,)):
        """The prompts of a preflight and an implement of issue #7, on a ``state_dir`` of their
        own: a selection frozen by an earlier run on the same request would hold."""
        self.runs += 1
        self.state = self.root / f'run{self.runs}'
        d = self.make(checked(True), implemented(), cfg=cfg, body=body, labels=labels)
        self.assertEqual([a.kind for a in d.tick()], ['preflight'])
        self.assertEqual([a.kind for a in d.tick()], ['implement'])
        return self.prompts()

    def test_without_the_table_the_prompts_are_those_of_today(self):
        # Criterion 1: the sentences of the instructions are those of the project file alone,
        # nothing is logged, and the selection frozen is empty; a table whose groups are not
        # active leaves the prompts the same bytes.
        before = self.run_both(PCFG, body=VISUAL_BODY, labels=(READY, 'area:api'))
        self.assertIn(BASE_IMPLEMENT, before['implement'])
        self.assertIn(BASE_PREFLIGHT, before['preflight'])
        self.assertNotIn('docs/web.md', before['implement'] + before['preflight'])
        self.assertEqual(self.conditional_logs(), [])
        kept = json.loads((self.state / conditional.Selections.FILE).read_text())
        self.assertEqual(kept['7']['selection'], {'step': 'preflight', 'groups': [],
                                                  'active': []})
        today = self.run_both(PCFG)
        inactive = self.run_both(with_groups(PCFG, WEB, API))
        self.assertEqual(inactive, today)
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the preflight): none active'] * 2)

    def test_visual_gives_the_group_from_the_preflight_on(self):
        prompts = self.run_both(with_groups(PCFG, WEB), body=VISUAL_BODY)
        self.assertIn('Read `AGENTS.md`, the README section "Developing devloop", '
                      '`docs/web.md`, the section "UI" of `AGENTS.md` and the code',
                      prompts['preflight'])
        self.assertIn('Read `AGENTS.md`, the README section "Developing devloop", '
                      '`docs/web.md` and the section "UI" of `AGENTS.md` before changing',
                      prompts['implement'])
        # Criterion 6: the log of each turn names the group and its condition.
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the preflight): web (visual)']
                         * 2)

    def test_without_the_section_no_visual_group(self):
        prompts = self.run_both(with_groups(PCFG, WEB))
        self.assertIn(BASE_IMPLEMENT, prompts['implement'])
        self.assertIn(BASE_PREFLIGHT, prompts['preflight'])
        self.assertNotIn('docs/web.md', prompts['implement'] + prompts['preflight'])

    def test_labels_give_the_group_to_an_issue_with_the_label_only(self):
        prompts = self.run_both(with_groups(PCFG, API), labels=(READY, 'area:api'))
        self.assertIn('"Developing devloop" and `docs/api.md` before changing',
                      prompts['implement'])
        self.assertIn('"Developing devloop", `docs/api.md` and the code', prompts['preflight'])
        self.assertIn('  conditional instructions (frozen at the preflight): api '
                      '(label area:api)', self.logs)
        prompts = self.run_both(with_groups(PCFG, API), labels=(READY, 'area:web'))
        self.assertNotIn('docs/api.md', prompts['implement'] + prompts['preflight'])

    def test_paths_give_the_group_to_an_issue_that_names_the_directory_only(self):
        # #1078, criteria 1 and 5: an issue that names `apps/web/` gets the fragments in the
        # preflight and in the implement, and the log names the path; one that names only
        # `apps/api/` does not.
        cfg = with_groups(PCFG, FRONT)
        prompts = self.run_both(cfg, body='Fix the header in `apps/web/`.')
        self.assertIn('"Developing devloop", `apps/web/STYLE.md` and the code',
                      prompts['preflight'])
        self.assertIn('"Developing devloop" and `apps/web/STYLE.md` before changing',
                      prompts['implement'])
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the preflight): front '
                          '(path apps/web/)'] * 2)
        kept = json.loads((self.state / conditional.Selections.FILE).read_text())
        self.assertEqual(kept['7']['selection']['groups'][0]['paths'], ['apps/web/**'])
        prompts = self.run_both(cfg, body='Fix the handler in [the API](apps/api/).')
        self.assertNotIn('STYLE.md', prompts['implement'] + prompts['preflight'])
        self.assertEqual(self.conditional_logs()[-1],
                         '  conditional instructions (frozen at the preflight): none active')

    def test_dot_slash_counts_and_an_indented_code_block_does_not(self):
        build = {'name': 'build', 'instructions': ['`BUILD-CONVENTIONS.md`'],
                 'paths': ['Makefile']}
        prompts = self.run_both(with_groups(PCFG, build), body='Modifica `./Makefile`.')
        self.assertIn('`BUILD-CONVENTIONS.md`', prompts['preflight'])
        self.assertIn('`BUILD-CONVENTIONS.md`', prompts['implement'])
        self.assertEqual(self.conditional_logs()[-1],
                         '  conditional instructions (frozen at the preflight): build '
                         '(path Makefile)')
        for body in ('Solo un esempio:\n\n    `apps/web/a.ts`\n',
                     '## Esempio\n    `apps/web/a.ts`\n', '---\n    `apps/web/a.ts`\n',
                     'Titolo\n-\n    `apps/web/a.ts`\n', 'Titolo\n--\n    `apps/web/a.ts`\n'):
            prompts = self.run_both(with_groups(PCFG, FRONT), body=body)
            self.assertNotIn('STYLE.md', prompts['implement'] + prompts['preflight'])
            self.assertEqual(self.conditional_logs()[-1],
                             '  conditional instructions (frozen at the preflight): none active')

    def test_paths_in_the_title_count_and_in_the_comments_do_not(self):
        cfg = with_groups(PCFG, FRONT)
        self.runs += 1
        self.state = self.root / f'run{self.runs}'
        d = self.make(checked(True), cfg=cfg)
        self.gh.say('Look at `apps/web/a.ts` too.')
        d.tick()
        self.assertNotIn('STYLE.md', self.prompts()['preflight'])
        self.assertIn('apps/web/a.ts', self.prompts()['preflight'])  # the comment is there
        self.state = self.root / 'titled'
        d = self.make(checked(True), cfg=cfg)
        self.gh.title = 'Fix `apps/web/header.ts`'
        d.tick()
        self.assertIn('`apps/web/STYLE.md` and the code', self.prompts()['preflight'])

    def test_without_paths_named_the_prompts_are_those_of_today(self):
        # Criterion 4: a group with paths that the issue does not name, or a group without
        # paths, leaves the prompts the same bytes as without the table.
        body = 'Fix `apps/api/x.py`, see [docs](docs/devloop/guide.md).'
        today = self.run_both(PCFG, body=body)
        self.assertEqual(self.run_both(with_groups(PCFG, FRONT), body=body), today)
        self.assertEqual(self.run_both(with_groups(PCFG, API), body=body), today)

    def test_the_groups_frozen_at_the_preflight_hold_for_the_implement_and_a_restart(self):
        # Criterion 5: after the preflight the label goes and the table changes, and devloop
        # restarts: the implement gets the groups frozen at the preflight.
        d = self.make(checked(True), implemented(), cfg=with_groups(PCFG, API),
                      labels=(READY, 'area:api'))
        d.tick()
        kept = json.loads((self.state / conditional.Selections.FILE).read_text())
        self.assertEqual(kept['7']['selection']['active'],
                         [{'name': 'api', 'conditions': ['label area:api']}])
        self.gh.labels[7].discard('area:api')
        d.cfg = with_groups(PCFG, dict(API, instructions=['`docs/other.md`']), WEB)
        d.conditional_selections = conditional.Selections(self.state)  # a new process
        d.tick()
        implement = self.prompts()['implement']
        self.assertIn('`docs/api.md` before changing', implement)
        self.assertNotIn('docs/other.md', implement)

    def test_a_table_added_after_the_preflight_reaches_only_a_new_request(self):
        # The preflight ran without the table: its empty selection is frozen, and the table
        # added before the implement, after a restart, does not reach the same request.
        d = self.make(checked(True), implemented(), checked(True), labels=(READY, 'area:api'))
        d.tick()
        d.cfg = with_groups(PCFG, API)
        d.conditional_selections = conditional.Selections(self.state)  # a new process
        d.tick()
        self.assertNotIn('docs/api.md', self.prompts()['implement'])
        self.assertEqual(self.conditional_logs(), [])
        # A new request takes the table.
        self.gh.body = 'Do the thing, again.'
        d._do_preflight(7)
        self.assertIn('`docs/api.md` and the code', self.runner.calls[-1][3])
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the preflight): api '
                          '(label area:api)'])

    def test_a_selection_not_written_starts_no_preflight(self):
        # R1-1: the check does not run on a selection a restart would lose; its escalation
        # records the key, for a retry. After a restart, on a writable state_dir, the check of
        # the same request freezes and runs.
        d = self.make(checked(True), cfg=with_groups(PCFG, API), labels=(READY, 'area:api'))
        with mock.patch.object(conditional.Selections, '_store', side_effect=OSError('full')):
            d.tick()
        self.assertEqual(self.runner.calls, [])
        self.assertFalse((self.state / conditional.Selections.FILE).exists())
        self.assertIn('  the conditional instructions cannot be written in state_dir: no turn',
                      self.logs)
        escalation = self.gh.comments[-1][1]
        self.assertIn('conditional-instructions.json', escalation)
        notice = read_marker(escalation, 'notice')
        self.assertEqual((notice['step'], notice['key']['step']), ('preflight', 'preflight'))
        self.assertIn('agent:needs-operator', self.gh.labels[7])
        self.assertEqual(self.ws.removed, ['issue-7-preflight'])
        d.conditional_selections = conditional.Selections(self.state)  # a new process
        d._do_preflight(7)
        self.assertIn('`docs/api.md` and the code', self.prompts()['preflight'])

    def test_a_selection_not_written_starts_no_implement(self):
        # R1-1: without the preflight, the implement does not run on a selection a restart
        # would lose; after a restart, it freezes the groups of the request and runs.
        d = self.make(implemented(), cfg=with_groups(CFG, API), labels=(READY, 'area:api'))
        with mock.patch.object(conditional.Selections, '_store', side_effect=OSError('full')):
            d._do_implement(7)
        self.assertEqual(self.runner.calls, [])
        self.assertFalse((self.state / conditional.Selections.FILE).exists())
        self.assertIn('  the conditional instructions cannot be written in state_dir: no turn',
                      self.logs)
        escalation = self.gh.comments[-1][1]
        self.assertIn('conditional-instructions.json', escalation)
        notice = read_marker(escalation, 'notice')
        self.assertEqual((notice['class'], notice['step']), ('failure', 'implement'))
        self.assertEqual(self.gh.labels[7], {'agent:needs-operator', 'area:api'})
        self.assertIn('issue-7', self.ws.removed)
        d.conditional_selections = conditional.Selections(self.state)  # a new process
        d._do_implement(7)
        self.assertIn('`docs/api.md` before changing', self.prompts()['implement'])

    def test_a_new_request_takes_a_new_selection(self):
        d = self.make(checked(True), checked(True), cfg=with_groups(PCFG, WEB),
                      body=VISUAL_BODY)
        d._do_preflight(7)
        self.gh.body = 'Do the thing, without views.'
        d._do_preflight(7)
        first, second = (c[3] for c in self.runner.calls)
        self.assertIn('docs/web.md', first)
        self.assertNotIn('docs/web.md', second)
        self.assertEqual(self.conditional_logs()[-1],
                         '  conditional instructions (frozen at the preflight): none active')

    def test_without_the_preflight_the_first_implement_freezes(self):
        d = self.make(implemented(), cfg=with_groups(CFG, WEB), body=VISUAL_BODY)
        d._do_implement(7)
        self.assertIn('`docs/web.md` and the section "UI" of `AGENTS.md` before changing',
                      self.prompts()['implement'])
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the implement): web (visual)'])
        kept = json.loads((self.state / conditional.Selections.FILE).read_text())
        self.assertEqual(kept['7']['selection']['step'], 'implement')

    def test_without_the_preflight_the_first_implement_reads_the_paths_of_the_title(self):
        d = self.make(implemented(), cfg=with_groups(CFG, FRONT))
        self.gh.title = 'Fix [the header](./apps/web/header.ts#L3)'
        d._do_implement(7)
        self.assertIn('`apps/web/STYLE.md` before changing', self.prompts()['implement'])
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the implement): front '
                          '(path apps/web/header.ts)'])


class PullGH(FakeGH):
    """Issue #7 of ``FakeGH``, with the body ``body`` and the labels ``issue_labels``."""
    body = 'Do the thing.'
    issue_labels = ()

    def issue(self, number):
        return dict(super().issue(number), body=self.body,
                    labels=[{'name': name} for name in self.issue_labels])

    def issue_history(self, number):
        return dict(super().issue_history(number), body=self.body)


class PRTests(unittest.TestCase):
    """The review, the fix, the requested fix and the sync of PR #100 of issue #7 (#1075). Each
    turn runs in a new process of devloop on the same ``state_dir``, as after a restart."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state, self.runs, self.logs = self.root / 'state', 0, []

    def make(self, cfg, *outputs, files=('x.py',), issue_labels=(), body='Do the thing.'):
        self.gh, self.ws = PullGH(), FakeWS(files=files)
        self.gh.issue_labels, self.gh.body = issue_labels, body
        self.runner = FakeRunner(*outputs)
        return Dispatcher(cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                          conditional_selections=conditional.Selections(self.state))

    def conditional_logs(self):
        return [line for line in self.logs if 'conditional instructions' in line]

    def kept(self):
        return json.loads((self.state / conditional.Selections.FILE).read_text())

    def review(self, cfg, files=('x.py',), labels=('agent:review',)):
        d = self.make(cfg, raw_review(), files=files)
        p = pr(labels=labels)
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        return self.runner.calls[-1][3] if self.runner.calls else None

    def fix(self, cfg, files=('x.py',), requests=(), issue_labels=()):
        d = self.make(cfg, fixed(), files=files, issue_labels=issue_labels)
        p = pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                  [finding()]))])
        p.fix_requests = list(requests)
        self.gh.labels[100] = set(p.labels)
        d._do_fix(p)
        return self.runner.calls[-1][3]

    def sync(self, cfg, files=('x.py',)):
        d = self.make(cfg, SYNCED, files=files)
        p = pr(merge='conflict')
        self.gh.labels[100] = set(p.labels)
        d._do_sync(p)
        return self.runner.calls[-1][3]

    def turns(self, cfg, files):
        """The prompts of a review, a fix, a requested fix and a sync of a PR whose diff has
        ``files``, each on a ``state_dir`` of its own: a selection kept by an earlier turn
        would hold."""
        prompts = {}
        for step, run in (('review', self.review), ('fix', self.fix),
                          ('requested', lambda c, files: self.fix(c, files, requests=[
                              {'comment': 1, 'by': 'brushtyler', 'request': 'Rinomina x.'}])),
                          ('sync', self.sync)):
            self.runs += 1
            self.state = self.root / f'run{self.runs}'
            prompts[step] = run(cfg, files)
        return prompts

    def test_without_the_table_the_prompts_are_those_of_today(self):
        # Criterion 1: the sentences of the instructions are those of the project file alone,
        # nothing is logged nor kept; a table whose groups the PR does not activate leaves the
        # prompts the same bytes.
        files = ('apps/api/x.py',)
        today = self.turns(CFG, files)
        self.assertIn(BASE_REVIEW, today['review'])
        for step in ('fix', 'requested', 'sync'):
            self.assertIn(BASE_FIX, today[step])
        self.assertIn('Rinomina x.', today['requested'])
        self.assertEqual(self.conditional_logs(), [])
        self.assertFalse(any((self.root / f'run{n}' / conditional.Selections.FILE).exists()
                             for n in range(1, self.runs + 1)))
        self.assertEqual(self.turns(with_groups(CFG, FRONT, API), files), today)
        self.assertEqual(self.conditional_logs(),
                         ['  conditional instructions (frozen at the review): none active',
                          '  conditional instructions (frozen at the fix): none active',
                          '  conditional instructions (frozen at the fix): none active',
                          '  conditional instructions (frozen at the sync): none active'])

    def test_paths_give_the_group_to_a_pr_that_touches_the_directory_only(self):
        # Criterion 2: a PR that touches only apps/api/ has no fragments, one that touches
        # apps/web/ has them in the review, the fix, the requested fix and the sync.
        cfg = with_groups(CFG, FRONT)
        for prompt in self.turns(cfg, ('apps/api/x.py',)).values():
            self.assertNotIn('STYLE.md', prompt)
        web = self.turns(cfg, ('apps/api/x.py', 'apps/web/a.ts'))
        self.assertIn(FRONT_REVIEW, web['review'])
        for step in ('fix', 'requested', 'sync'):
            self.assertIn(FRONT_FIX, web[step])
        # Criterion 5: the log of each turn names the group, its condition, and that the PR
        # added it.
        self.assertEqual(self.conditional_logs()[-4:], [
            '  conditional instructions (frozen at the review): none active; added on the PR: '
            'front (path apps/web/a.ts)'] + [
            '  conditional instructions (frozen at the fix): none active; added on the PR: '
            'front (path apps/web/a.ts)'] * 2 + [
            '  conditional instructions (frozen at the sync): none active; added on the PR: '
            'front (path apps/web/a.ts)'])

    def test_a_group_the_diff_activated_stays_after_a_fix_that_takes_its_paths_out(self):
        # Criteria 3 and 4: each turn in a new process; the fix leaves no path of apps/web/ in
        # the diff, and the group stays for the fix and the next review.
        cfg = with_groups(CFG, FRONT)
        self.assertIn(FRONT_REVIEW, self.review(cfg, files=('apps/web/a.ts',)))
        self.assertEqual(self.kept()['pr-100']['selection']['added'],
                         [{'name': 'front', 'conditions': ['path apps/web/a.ts']}])
        self.assertIn(FRONT_FIX, self.fix(cfg, files=('apps/api/x.py',)))
        self.assertIn(FRONT_REVIEW, self.review(cfg, files=('apps/api/x.py',)))
        self.assertIn(FRONT_FIX, self.sync(cfg, files=('apps/api/x.py',)))
        self.assertEqual(set(self.conditional_logs()[1:]), {
            '  conditional instructions (frozen at the review): none active; added on the PR: '
            'front (path apps/web/a.ts)'})
        self.assertEqual(self.kept()['pr-100']['selection']['added'],
                         [{'name': 'front', 'conditions': ['path apps/web/a.ts']}])

    def test_the_groups_frozen_for_the_issue_reach_the_turns_on_the_pr(self):
        # Behaviour 1: the groups frozen at the implement, with their definitions, whatever
        # the table says later; criterion 5: the log tells the frozen from the added ones.
        d = self.make(with_groups(CFG, WEB, FRONT), implemented(), raw_review(), fixed(),
                      body=VISUAL_BODY, files=('apps/web/a.ts',))
        d._do_implement(7)
        d.cfg = with_groups(CFG, dict(WEB, instructions=['`docs/other.md`']))
        d.conditional_selections = conditional.Selections(self.state)  # a new process
        d.ws = FakeWS(files=('apps/web/a.ts',))  # the PR worktree, at the head of the PR
        p = pr()
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        review = self.runner.calls[-1][3]
        self.assertIn('Read `AGENTS.md`, the README section "Developing devloop", '
                      '`docs/web.md`, the section "UI" of `AGENTS.md` and `apps/web/STYLE.md`.',
                      review)
        self.assertNotIn('docs/other.md', review)
        self.assertEqual(self.conditional_logs(), [
            '  conditional instructions (frozen at the implement): web (visual)',
            '  conditional instructions (frozen at the implement): web (visual); added on the '
            'PR: front (path apps/web/a.ts)'])

    def test_the_labels_of_the_issue_and_of_the_pr_add_their_groups(self):
        # A label the issue gets after the selection was frozen, or one the PR has.
        cfg = with_groups(CFG, API)
        self.assertNotIn('docs/api.md', self.review(cfg))
        self.assertIn('Read `AGENTS.md` and `docs/api.md` before changing anything.',
                      self.fix(cfg, issue_labels=('area:api',)))
        self.state = self.root / 'pr-label'
        self.assertIn('Developing devloop" and `docs/api.md`.',
                      self.review(cfg, labels=('agent:review', 'area:api')))
        self.assertEqual(self.conditional_logs(), [
            '  conditional instructions (frozen at the review): none active'] + [
            '  conditional instructions (frozen at the review): none active; added on the PR: '
            'api (label area:api)'] * 2)

    def test_without_active_groups_the_review_has_no_item_of_a_group(self):
        # #1076, criterion 1: a table whose groups the PR does not activate leaves the review
        # prompt the same bytes as without the table, and item 12 the last of the list.
        today = self.review(CFG, files=('apps/api/x.py',))
        self.state = self.root / 'table'
        self.assertEqual(self.review(with_groups(CFG, FRONT, API), files=('apps/api/x.py',)),
                         today)
        self.assertIn('is never a finding of yours.\n\nThe description of the PR', today)
        self.assertNotIn('13. ', today)
        self.assertNotIn('Group ', today)

    def test_each_active_group_has_its_item_in_the_review(self):
        # #1076, criterion 2: one active group, one item; two, two items, in the order of the
        # table, after item 12.
        one = self.review(with_groups(CFG, FRONT, API), files=('apps/web/a.ts',))
        self.assertIn('is never a finding of yours.\n13. The rules of the group `front` of the '
                      'conditional instructions, active on this PR: `apps/web/STYLE.md`.', one)
        self.assertEqual(one.count('The rules of the group `'), 1)
        self.assertIn('Start the title of every finding of this item with `Group front:`', one)
        self.state = self.root / 'two'
        two = self.review(with_groups(CFG, FRONT, API), files=('apps/web/a.ts',),
                          labels=('agent:review', 'area:api'))
        self.assertIn('is never a finding of yours.\n13. The rules of the group `front`', two)
        self.assertIn('\n14. The rules of the group `api` of the conditional instructions, '
                      'active on this PR: `docs/api.md`.', two)
        self.assertEqual(two.count('The rules of the group `'), 2)
        self.assertIn('Start the title of every finding of this item with `Group api:`', two)

    def verdict(self, *blocking, base_texts=None, groups=(FRONT,)):
        """The review record of a reviewer that asks for changes with ``blocking`` on a PR
        whose diff activates the group ``front`` (or ``groups``), whose document on the base
        branch is ``STYLE`` (or ``base_texts``)."""
        d = self.make(with_groups(CFG, *groups), raw_review('request_changes', list(blocking)),
                      files=('apps/web/a.ts',))
        self.ws.base_texts = {'apps/web/STYLE.md': STYLE} if base_texts is None else base_texts
        p = pr(labels=['agent:review'])
        self.gh.labels[100] = set(p.labels)
        d._do_review(p)
        (record,) = [r for r in (read_marker(body, 'review') for n, body in self.gh.comments
                                 if n == 100) if r]
        return record

    def test_a_violation_of_a_verifiable_rule_cited_is_blocking(self):
        # #1076, criterion 3: file, line and the rule cited, literally, from a rule marked
        # verifiable in a document of the group on the base branch.
        record = self.verdict(finding('Group front: button without a label',
                                      file='apps/web/a.ts', line=12, evidence=CITED))
        self.assertEqual(record['verdict'], 'request_changes')
        self.assertEqual([f['title'] for f in record['blocking_findings']],
                         ['Group front: button without a label'])
        self.assertEqual(record['non_blocking_findings'], [])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})

    def test_a_violation_without_the_citations_or_of_a_rule_not_marked_is_not_blocking(self):
        # #1076, criterion 3: without the rule cited, without the line, without the file, a
        # rule the document does not mark, a rule of a document of no group, a document the
        # base branch does not have: each one non-blocking, and nothing goes to the fix.
        unmarked = 'Citation: apps/web/STYLE.md "Colors come from the palette."'
        cases = {
            'no citation': finding('Group front: x', file='apps/web/a.ts', line=12,
                                   evidence='apps/web/a.ts:12 has <button></button>'),
            'no line': finding('Group front: x', file='apps/web/a.ts', line=0, evidence=CITED),
            'no file': finding('Group front: x', file='', line=12, evidence=CITED),
            'not marked': finding('Group front: x', file='apps/web/a.ts', line=12,
                                  evidence=unmarked),
            'other document': finding('Group front: x', file='apps/web/a.ts', line=12,
                                      evidence=CITED.replace('apps/web/STYLE.md',
                                                             'docs/other.md')),
        }
        for case, raw in cases.items():
            with self.subTest(case=case):
                self.state = self.root / case
                record = self.verdict(raw)
                self.assertEqual(record['blocking_findings'], [])
                (demoted,) = record['non_blocking_findings']
                self.assertTrue(demoted['ungrounded_rule'])
                self.assertEqual(record['verdict'], 'unproven')
                self.assertIn('devloop ha registrato come non bloccanti 1 finding sulle regole '
                              'di un gruppo', record['note'])
                self.assertNotIn('agent:changes', self.gh.labels[100])
                self.assertIn('*(bloccante senza una regola verificabile del gruppo citata: '
                              'registrato come non bloccante)*', self.gh.comments[-1][1])
        self.state = self.root / 'not on the base'
        record = self.verdict(cases['no line'] | {'line': 12}, base_texts={})
        self.assertEqual(record['blocking_findings'], [])

    def test_only_the_findings_of_a_group_need_the_rule(self):
        # A blocking finding of another item, also one of security, is as before.
        record = self.verdict(finding('A bug', evidence='input 1 fails'),
                              finding('Token in the page', file='apps/web/a.ts', line=3,
                                      security=True, evidence=''))
        self.assertEqual(len(record['blocking_findings']), 2)
        self.assertEqual(record['non_blocking_findings'], [])

    def test_a_finding_of_a_group_of_security_needs_the_rule_too(self):
        # R1-1 of round 1: the operator's decision on #1076 makes a violation of the rules of
        # a group blocking only with both conditions; ``security`` does not exempt it.
        uncited = finding('Group front: convention flagged as security', file='apps/web/a.ts',
                          line=12, security=True,
                          evidence='The change violates an unmarked convention.')
        record = self.verdict(uncited)
        self.assertEqual(record['blocking_findings'], [])
        (demoted,) = record['non_blocking_findings']
        self.assertTrue(demoted['ungrounded_rule'])
        self.assertEqual(record['verdict'], 'unproven')
        self.state = self.root / 'cited'
        record = self.verdict(dict(uncited, evidence=CITED))
        self.assertEqual(len(record['blocking_findings']), 1)
        self.assertEqual(record['verdict'], 'request_changes')

    def test_a_rule_of_an_example_fenced_in_a_list_item_is_not_blocking(self):
        # R1-2 of round 1: the text of the example, cited, is no verifiable rule.
        record = self.verdict(finding('Group front: button without a label',
                                      file='apps/web/a.ts', line=12, evidence=CITED),
                              base_texts={'apps/web/STYLE.md': NESTED})
        self.assertEqual(record['blocking_findings'], [])
        self.assertTrue(record['non_blocking_findings'][0]['ungrounded_rule'])
        self.assertEqual(record['verdict'], 'unproven')
        # R1-2 of round 2: also when the fence opens on the line of the marker of the item.
        self.state = self.root / 'marker'
        record = self.verdict(finding('Group front: button without a label',
                                      file='apps/web/a.ts', line=12, evidence=CITED),
                              base_texts={'apps/web/STYLE.md': MARKER})
        self.assertEqual(record['blocking_findings'], [])
        self.assertTrue(record['non_blocking_findings'][0]['ungrounded_rule'])
        self.assertEqual(record['verdict'], 'unproven')

    def test_a_finding_belongs_to_the_group_of_the_longest_name(self):
        # R1-3 of round 1: with ``web`` and ``web:a11y`` active, in this order, the finding of
        # ``web:a11y`` that cites a rule of its own document stays blocking, and one of ``web``
        # that cites it does not.
        web = {'name': 'web', 'instructions': ['`apps/web/OTHER.md`'], 'paths': ['apps/web/**']}
        a11y = {'name': 'web:a11y', 'instructions': ['`apps/web/STYLE.md`'],
                'paths': ['apps/web/**']}
        texts = {'apps/web/STYLE.md': STYLE, 'apps/web/OTHER.md': '# Other\n'}
        record = self.verdict(finding('Group web:a11y: missing label', file='apps/web/a.ts',
                                      line=12, evidence=CITED),
                              base_texts=texts, groups=(web, a11y))
        self.assertEqual([f['title'] for f in record['blocking_findings']],
                         ['Group web:a11y: missing label'])
        self.assertEqual(record['verdict'], 'request_changes')
        self.state = self.root / 'web'
        record = self.verdict(finding('Group web: missing label', file='apps/web/a.ts', line=12,
                                      evidence=CITED), base_texts=texts, groups=(web, a11y))
        self.assertEqual(record['blocking_findings'], [])
        self.assertEqual(record['verdict'], 'unproven')

    def test_a_selection_not_written_starts_no_turn(self):
        # As for the issue (#1074, R1-1): the PR escalates with a retry of the step; after a
        # restart, on a writable state_dir, the turn runs with the group.
        cfg = with_groups(CFG, FRONT)
        with mock.patch.object(conditional.Selections, '_store', side_effect=OSError('full')):
            self.assertIsNone(self.review(cfg, files=('apps/web/a.ts',)))
        self.assertFalse((self.state / conditional.Selections.FILE).exists())
        self.assertIn('  the conditional instructions cannot be written in state_dir: no turn',
                      self.logs)
        escalation = self.gh.comments[-1][1]
        self.assertIn('conditional-instructions.json', escalation)
        notice = read_marker(escalation, 'notice')
        self.assertEqual((notice['step'], notice['key']['step']), ('review', 'review'))
        self.assertEqual(self.gh.labels[100], {'agent:needs-operator'})
        self.assertIn(FRONT_REVIEW, self.review(cfg, files=('apps/web/a.ts',)))


if __name__ == '__main__':
    unittest.main()
