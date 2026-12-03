"""Size limits of the ADRs in ``docs/adr/`` (ADR 0009, section 4.6, P15 and P16, #824).

A new ADR, any ``NNNN-*.md`` without a ceiling below, has the dual word limit of ADR 0009
section 4.5: it passes with a warning line above ``ADR_SOFT_WORD_LIMIT`` and fails above
``ADR_HARD_WORD_LIMIT``. The ADRs that were in force on 2026-12-03 keep their size of that day
as a single, blocking ceiling, which can only go down: a PR that shortens one lowers its ceiling.
"""
import io
import re
import unittest

import doc_contracts as docs
from test_readme_structure import check_word_limit, word_count

ADR_DIR = docs.ROOT / 'docs' / 'adr'
ADR_NAME = re.compile(r'^(\d{4})-.+\.md$')
# P16 of ADR 0009, as the operator decided it on PR #831.
ADR_SOFT_WORD_LIMIT = 2500
ADR_HARD_WORD_LIMIT = 3000
# Words (``wc -w``) of the ADRs in force on 2026-12-03. Only lower them; never add a new ADR here.
ADR_CEILINGS = {
    '0001': 2797,
    '0002': 8979,
    '0003': 4917,
    '0004': 6657,
    '0005': 12274,
    '0006': 11481,
    '0007': 930,
    '0008': 6979,
    '0009': 10322,
    '0010': 6196,
    '0011': 5832,
    '0012': 6847,
}
LAST_ADR_WITH_CEILING = 12


def adr_files():
    """Map the number of every ADR in ``docs/adr/`` to its path."""
    found = {}
    for path in sorted(ADR_DIR.glob('*.md')):
        match = ADR_NAME.match(path.name)
        if match:
            found[match.group(1)] = path
    return found


def check_adr_size(case, number, text, *, stream=None, name=None):
    """Hold an existing ADR under its ceiling, and a new one within the dual limit."""
    name = name or f'docs/adr/{number}'
    ceiling = ADR_CEILINGS.get(number)
    if ceiling is None:
        return check_word_limit(case, text, soft=ADR_SOFT_WORD_LIMIT, hard=ADR_HARD_WORD_LIMIT,
                                name=name, stream=stream)
    words = word_count(text)
    if words > ceiling:
        case.fail(f'{name}: {words} words, over its ceiling of {ceiling} (ADR 0009, section 4.6): '
                  'condense in the same PR')
    return words


class AdrLimitTests(unittest.TestCase):
    def test_every_adr_stays_within_its_limit(self):
        files = adr_files()
        self.assertTrue(files)
        for number, path in files.items():
            with self.subTest(adr=path.name):
                check_adr_size(self, number, path.read_text(encoding='utf-8'),
                               name=path.relative_to(docs.ROOT).as_posix())

    def test_ceilings_are_only_for_the_adrs_in_force_on_2026_12_03(self):
        files = adr_files()
        for number in ADR_CEILINGS:
            self.assertLessEqual(int(number), LAST_ADR_WITH_CEILING)
            self.assertIn(number, files, f'ADR {number} has a ceiling but no file')

    def test_the_limits_are_those_of_adr_0009(self):
        self.assertLess(ADR_SOFT_WORD_LIMIT, ADR_HARD_WORD_LIMIT)
        def italian(words):
            return f'{words:,}'.replace(',', '.')
        values = f'soft {italian(ADR_SOFT_WORD_LIMIT)}, hard {italian(ADR_HARD_WORD_LIMIT)}'
        section = docs.plan_section('docs/adr/0009-documentazione-audit-e-limiti-di-crescita.md',
                                    "4.6 Quando serve un ADR, e com'è fatto", root=docs.ROOT)
        docs.assert_documented(self, section, [values])
        index = docs.plan_section('docs/adr/README.md', "Quando serve un ADR, e com'è fatto",
                                  root=docs.ROOT)
        docs.assert_documented(self, index, [values])

    def test_a_new_adr_warns_over_the_soft_limit_and_fails_over_the_hard_one(self):
        buf = io.StringIO()
        words = check_adr_size(self, '0013', ' '.join(['word'] * ADR_SOFT_WORD_LIMIT), stream=buf)
        self.assertEqual(words, ADR_SOFT_WORD_LIMIT)
        self.assertEqual(buf.getvalue(), '')

        buf = io.StringIO()
        check_adr_size(self, '0013', ' '.join(['word'] * ADR_HARD_WORD_LIMIT), stream=buf)
        self.assertIn(f'docs/adr/0013: {ADR_HARD_WORD_LIMIT} words, over the soft limit of '
                      f'{ADR_SOFT_WORD_LIMIT} (hard {ADR_HARD_WORD_LIMIT})', buf.getvalue())

        with self.assertRaises(AssertionError) as ctx:
            check_adr_size(self, '0013', ' '.join(['word'] * (ADR_HARD_WORD_LIMIT + 1)),
                           stream=io.StringIO())
        self.assertIn(f'docs/adr/0013: {ADR_HARD_WORD_LIMIT + 1} words, over the hard limit of '
                      f'{ADR_HARD_WORD_LIMIT}', str(ctx.exception))

    def test_an_existing_adr_fails_over_its_ceiling_without_the_dual_limit(self):
        ceiling = ADR_CEILINGS['0007']
        buf = io.StringIO()
        self.assertEqual(check_adr_size(self, '0007', ' '.join(['word'] * ceiling), stream=buf),
                         ceiling)
        self.assertEqual(buf.getvalue(), '')
        with self.assertRaises(AssertionError) as ctx:
            check_adr_size(self, '0007', ' '.join(['word'] * (ceiling + 1)), stream=buf)
        self.assertIn(f'docs/adr/0007: {ceiling + 1} words, over its ceiling of {ceiling}',
                      str(ctx.exception))
        # A long ADR in force is held by its ceiling, not by the limit of the new ones.
        ceiling = ADR_CEILINGS['0005']
        self.assertGreater(ceiling, ADR_HARD_WORD_LIMIT)
        check_adr_size(self, '0005', ' '.join(['word'] * ceiling), stream=buf)
        self.assertEqual(buf.getvalue(), '')

    def test_adr_0009_states_the_two_rules(self):
        section = docs.plan_section('docs/adr/0009-documentazione-audit-e-limiti-di-crescita.md',
                                    "4.6 Quando serve un ADR, e com'è fatto", root=docs.ROOT)
        docs.assert_documented(self, section, [
            '(modificata il 2026-12-03 da #824)',
            'difficile da tornare indietro',
            'sorprendente senza il contesto',
            'il risultato di un compromesso reale',
            '/devloop approve <testo>',
            'Prima la decisione e le sue conseguenze, poi l\'analisi.',
            'Un limite doppio, in parole',
            'Le alternative scartate in una riga ciascuna',
            'Il registro delle domande «come proposte» resta, breve',
            'tests/test_adr_limits.py',
        ])


if __name__ == '__main__':
    unittest.main()
