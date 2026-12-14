"""The UI and UX guidelines for the projects with a web interface (issue #1077)."""

import re
import unittest
from pathlib import Path

import doc_contracts as docs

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
                                             'devloop does not read it'], issues=[1077])
        self.assertIn('(devloop/ui-guidelines.md)', text('docs/devloop.md'))

    def test_no_prompt_and_no_code_reads_it(self):
        for directory in ('devloop', 'core', 'scripts', 'ops'):
            for path in (ROOT / directory).rglob('*'):
                if path.is_file() and '__pycache__' not in path.parts:
                    content = path.read_text(encoding='utf-8', errors='ignore')
                    self.assertNotIn('ui-guidelines', content, path)


if __name__ == '__main__':
    unittest.main()
