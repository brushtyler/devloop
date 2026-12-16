"""The UI and UX guidelines for the projects with a web interface (issues #1077, #1096)."""

import re
import tomllib
import unittest
from pathlib import Path

import doc_contracts as docs
from devloop import conditional, config

ROOT = Path(__file__).resolve().parents[1]
GUIDELINES = 'docs/devloop/ui-guidelines.md'
SECTIONS = ['1. Purpose and use',
            '2. Modal, page, inline, side panel',
            '3. Selection by the amount of data',
            '4. Patterns users expect',
            '5. Accessibility',
            '6. Verification',
            '7. Skills, activation per task and cost',
            '8. Sources']


def text(name):
    return (ROOT / name).read_text(encoding='utf-8')


def raw_section(heading):
    """The raw lines of a section of the guidelines, up to the next section."""
    return text(GUIDELINES).split(f'\n## {heading}\n', 1)[1].split('\n## ', 1)[0]


def fenced_blocks(heading, language):
    """The fenced code blocks tagged ``language`` in ``heading``."""
    pattern = rf'^```{re.escape(language)}\n(.*?)\n```$'
    return re.findall(pattern, raw_section(heading), flags=re.M | re.S)


CHECK = re.compile(r'\*Check: (?:test|review)\b')
DEFAULT_CHECK = re.compile(
    r'Unless stated otherwise, these rules are checked in \*\*(?:test|review)\*\*')
ITEM = re.compile(r'^( *)- (.*)$')


def blocks(heading):
    """The blocks of a section: ``[kind, indent, text]`` with kind item, paragraph or table.

    An item or a paragraph takes its continuation lines, up to a blank line.
    """
    result, previous_blank = [], True
    for line in raw_section(heading).splitlines():
        item = ITEM.match(line)
        if not line.strip():
            previous_blank = True
            continue
        if item:
            result.append(['item', len(item.group(1)), item.group(2)])
        elif line.startswith('|'):
            result.append(['table', None, line])
        elif not previous_blank and result and result[-1][0] in ('item', 'paragraph'):
            result[-1][2] += ' ' + line.strip()
        else:
            result.append(['paragraph', None, line.strip()])
        previous_blank = False
    return result


def list_rules(heading):
    """The rules in the lists of a section, each as ``(text, check)``.

    A rule is a leaf item of a list. Its check is the ``*Check: ...*`` note of the item, or
    else the one of the bold paragraph that heads its group (``**Modal (APG, dialog modal).**
    *Check: ...*``), or else the default the section declares (``Unless stated otherwise,
    these rules are checked in **review**``); ``None`` when it names none.
    """
    parts = blocks(heading)
    rules, default, group = [], None, None
    for index, (kind, indent, body) in enumerate(parts):
        if kind == 'paragraph':
            if DEFAULT_CHECK.search(body):
                default = 'section'
            # Only a bold paragraph with a check heads a group; any other paragraph closes it.
            group = 'group' if body.startswith('**') and CHECK.search(body) else None
        elif kind == 'table':
            group = None
        else:
            following = parts[index + 1] if index + 1 < len(parts) else None
            if following and following[0] == 'item' and following[1] > indent:
                continue  # a parent item: its children are the rules
            own = 'own' if CHECK.search(body) else None
            rules.append((body, own or group or default))
    return rules


class UiGuidelinesTests(unittest.TestCase):
    def test_the_document_has_the_eight_sections_in_order(self):
        headings = re.findall(r'^## (.+)$', text(GUIDELINES), flags=re.M)
        self.assertEqual(headings, SECTIONS)

    def test_thresholds_are_indications_and_every_rule_names_its_check(self):
        purpose = docs.plan_section(GUIDELINES, SECTIONS[0], root=ROOT)
        docs.assert_documented(self, purpose, [
            'Thresholds are indications', 'the decision stays an assessment',
            'Every rule names its source and its check', '**test**', '**review**'])
        # Every table of rules (sections 2, 3 and 5) has a column with the check.
        for heading in (SECTIONS[1], SECTIONS[2], SECTIONS[4]):
            tables = [line for line in raw_section(heading).splitlines() if line.startswith('| ')
                      and not line.startswith('| ---')]
            headers = [line for line in tables if '| Check |' in line]
            self.assertTrue(headers, heading)
            # And every row of them names a check.
            for line in tables:
                if line in headers:
                    continue
                last = line.rstrip(' |').rsplit('|', 1)[-1]
                self.assertRegex(last, r'test|review', line)

    def test_every_rule_in_the_lists_names_its_check(self):
        # The rules of sections 2 to 5 outside the tables are list items: each names its
        # check, or inherits it from the bold paragraph that heads its group or from the
        # default of its section.
        for heading in SECTIONS[1:5]:
            rules = list_rules(heading)
            self.assertGreaterEqual(len(rules), 5, heading)
            for body, check in rules:
                self.assertIsNotNone(check, f'{heading}: {body}')

    def test_the_sections_have_the_contents_of_the_appendix(self):
        contents = {
            SECTIONS[0]: [
                'Who it is for', 'the operator, the assistant',
                'the implementers and the reviewers',
                'the binding rules of a project live in its repository', "Jakob's law",
                'before inventing a behaviour, use the standard one',
                'sicur-gest is the first project that applies it'],
            SECTIONS[1]: [
                'A modal is only for short tasks in a single context',
                '| Modal |', '| Page |', '| Inline |', '| Side panel |',
                'Choosing between modal and page', 'space taken', 'at 1366×768',
                'complexity of the fields', 'actual number and time',
                'Closing and unsaved data', 'never closes on a click on the backdrop',
                'showModal()', 'With unsaved changes', 'beforeunload',
                'the focus goes to the first error', 'a visible close button',
                'No modal on top of a modal', 'Navigation of the create or edit pages',
                'Back to <origin>', '"Cancel" returns to the origin without saving'],
            SECTIONS[2]: [
                'a search is always needed', 'USWDS: fewer than 7', 'USWDS: about 7 to 15',
                'the select is the last resort',
                'USWDS: over 15; HDS: from 8; SAP Fiori: 13 to 200', 'about 10 or fewer',
                'chosen entries as chips', 'PatternFly: from 20', 'bulk action bar',
                'Never an unbounded list of checkboxes inside a modal', 'Pagination:',
                'pagination on the server', 'infinite scrolling', 'about 50 entries',
                'Home and End beyond 5 entries', 'type-ahead beyond 7', 'WCAG 3.2.2',
                'WCAG 3.3.2'],
            SECTIONS[3]: [
                'Designers Italia', 'GOV.UK Design System', "Nielsen's 10 heuristics",
                'Navigation and state.', 'are in the URL', '"⋯" menu', 'breadcrumbs',
                'Tables.', 'indicator of the direction', '"1–25 of 132"', 'Sticky header',
                'Empty states with an action', 'appears only when there is a selection',
                'Forms.', 'Label above the field', 'a summary of the errors at the top',
                'The submit button stays enabled', 'dd/mm/yyyy', '"1.234,56 €"',
                'autocomplete', '"Saving…"', 'one question per page',
                'Outcomes and destructive actions.', 'only for destructive actions', '"Undo"',
                'role="status"', 'skeleton of the page', 'Session and search.',
                '"Stay signed in"', 'Ctrl+K'],
            SECTIONS[4]: [
                'WCAG 2.2 AA', 'WAI-ARIA Authoring Practices', 'Modal (APG, dialog modal).',
                'aria-labelledby', 'tabindex="-1"', 'Tab and Shift+Tab stay inside the modal',
                'formnovalidate', 'closedby', 'Filterable box (APG, combobox).',
                'role="combobox"', 'aria-activedescendant', 'aria-autocomplete="list"',
                'aria-multiselectable', 'announced as a status message', '| 1.4.10 |',
                '| 2.1.2 |', '| 2.4.3 |', '| 2.4.7 |', '| 2.4.11 |', '| 2.5.8 |', '| 3.2.2 |',
                '| 3.3.1, 3.3.2 |', '| 3.3.7 |', '| 4.1.2, 4.1.3 |',
                'European Accessibility Act'],
            SECTIONS[5]: [
                "goes in the project's CI; the reviewer judges the rest",
                '@axe-core/playwright', 'wcag22aa', 'about 57% of the issues',
                'eslint-plugin-jsx-a11y', 'configuration strict',
                'end-to-end tests written by hand', 'a click outside the modal leaves it open',
                'at 320 px there is no horizontal scrolling', "Nielsen's heuristics",
                'screen reader'],
            SECTIONS[6]: [
                'Activation per task.', 'devloop decides it, not the model',
                'only the name and the description',
                'The turns ignore the skills of the checkout',
                'web-design-guidelines by Vercel (MIT)',
                'decision of the operator of 2026-12-14', 'frontend-design by Anthropic',
                'accessibility-review and design-critique by Anthropic',
                'web-quality-skills by Addy Osmani (MIT)', 'Cost.', 'about 1.25 times',
                'about 0.1 times', 'a lifetime of 5 minutes', '18,000 normal tokens',
                'the distraction of the model'],
        }
        for heading, phrases in contents.items():
            section = docs.plan_section(GUIDELINES, heading, root=ROOT)
            docs.assert_documented(self, section, phrases,
                                   issues=[1073] if heading == SECTIONS[6] else [])

    def test_the_sources_are_links(self):
        sources = raw_section(SECTIONS[7])
        for name in ('NN/g', 'Atlassian', 'Carbon', 'Primer', 'Fluent 2', 'Cloudscape',
                     'Smashing Magazine', 'USWDS', 'GOV.UK Design System', 'Designers Italia',
                     'PatternFly', 'WAI-ARIA APG', 'WCAG 2.2', 'MDN', 'Playwright', 'Deque',
                     'Vercel'):
            self.assertRegex(sources, r'\[' + re.escape(name) + r'[^\]]*\]\(https://', name)

    def test_the_guide_and_the_index_cite_it(self):
        guide = docs.plan_section('docs/devloop/guide.md',
                                  'Instructions of the project and its web interface', root=ROOT)
        docs.assert_documented(self, guide, ['`[prompts] instructions`',
                                             '(ui-guidelines.md)',
                                             'devloop does not read it',
                                             '[[prompts.conditional]]',
                                             '(#instructions-for-one-part-of-the-project)',
                                             'Verification: <how>',
                                             '(reference.md#verifiable-rules)'], issues=[1077])
        self.assertIn('(devloop/ui-guidelines.md)', text('docs/devloop.md'))

    def test_anchored_popover_and_accessibility_rules(self):
        # #1096: anchored popover for searchable selection fields in sections 3 and 5.
        selection = docs.plan_section(GUIDELINES, SECTIONS[2], root=ROOT)
        docs.assert_documented(self, selection, [
            'Anchored popover for searchable selection fields',
            'popover anchored to the field, out of the layout flow',
            'keeps the height and position of the row, the page and the modal stable',
            'height bounded to the available space and scrolls internally',
            'table with overflow or near the edges of a modal or the screen',
            'offers "Create", any inline creation form expands only after that action'])
        a11y = docs.plan_section(GUIDELINES, SECTIONS[4], root=ROOT)
        docs.assert_documented(self, a11y, [
            'role="listbox"', 'role="option"',
            'keeping search, status announcements and combobox/listbox semantics intact',
            'Keyboard navigation and selection (arrows, Enter), closing with Esc, and focus '
            'management',
            'Usability on narrow screens (320 px, WCAG 1.4.10)',
            'offers "Create", any inline creation form expands only after that action'])

    def test_repeatable_checklist_and_mockup_criterion(self):
        # #1096: repeatable checklist with many results (page + modal) and HTML mockup criterion.
        verification = docs.plan_section(GUIDELINES, SECTIONS[5], root=ROOT)
        docs.assert_documented(self, verification, [
            'Repeatable checklist for searchable selection fields (many results)',
            'adjacent rows and surrounding content remain in the same position',
            'scrolls internally',
            'Repeat the same check inside a modal dialog',
            'HTML mockups and reaching implementers and reviewers',
            'visual and flow reference while applying the project\'s agreed UI/UX rules for '
            'interaction details',
            '[[prompts.conditional]]',
            'Verification: <how>'])

    def test_documented_conditional_example_is_parsed_by_devloop(self):
        # #1096: the documented [[prompts.conditional]] snippet and Verification: <how> example
        # are valid inputs for devloop's conditional instructions and verifiable_rules parser.
        toml_blocks = fenced_blocks(SECTIONS[5], 'toml')
        self.assertEqual(len(toml_blocks), 1)
        groups = config.parse_conditional(tomllib.loads(toml_blocks[0])['prompts']['conditional'])
        self.assertEqual(len(groups), 1)
        docs_list = conditional.documents(groups[0].as_dict())
        self.assertEqual(docs_list, ['web/UI.md'])

        md_blocks = fenced_blocks(SECTIONS[5], 'markdown')
        self.assertEqual(len(md_blocks), 1)
        rules = conditional.verifiable_rules(md_blocks[0])
        self.assertEqual(len(rules), 2)
        self.assertIn('anchored popover', rules[0])
        self.assertIn('HTML mockup', rules[1])
        self.assertTrue(conditional.grounded(
            {'file': 'web/Select.tsx', 'line': 42},
            {docs_list[0]: rules},
            ('rule', docs_list[0], 'HTML mockup, use it as the visual and flow reference')))

    def test_no_prompt_and_no_code_reads_it(self):
        for directory in ('devloop', 'core', 'scripts', 'ops'):
            for path in (ROOT / directory).rglob('*'):
                if path.is_file() and '__pycache__' not in path.parts:
                    content = path.read_text(encoding='utf-8', errors='ignore')
                    self.assertNotIn('ui-guidelines', content, path)


if __name__ == '__main__':
    unittest.main()
