"""devloop: the decisions of the ADRs the issue cites reach the reviewers (#942).

ADR 0013, point 1b, II (a): a section "Decise dall'operatore" of an ADR on the base branch, cited
by the issue, reaches the reviewers as it already reaches the readiness check. devloop reads it on
the base branch, never in the pull request: a section the PR adds or changes is no decision."""

import subprocess
import tempfile
import unittest
from pathlib import Path

from devloop.config import PromptFacts
from devloop.context import cited_adrs, decided_sections, format_adr_decisions
from devloop.dispatcher import Dispatcher
from devloop.workspace import Workspace
from test_devloop import CFG, FakeRunner, FakeWS, pr, raw_review
from test_devloop_trust_decisions import DECISIONS, READINESS, DecisionGH, history

ADR = 'docs/adr/0099-esempio.md'
OTHER = 'docs/adr/0098-altro.md'
TITLE = '## Decisions of the operator in the ADRs the issue cites'
BASE_DECISION = 'Il tetto è di 10 merge per giorno UTC.'
PR_DECISION = 'Il tetto è di 100 merge per giorno UTC.'


def adr(decision, decided=True):
    """An ADR with its decisions of the operator (``decided``) or still only proposed."""
    heading = "## Decise dall'operatore il 2026-12-05" if decided else '## Decisioni riservate'
    return (f'# ADR 0099: esempio\n\n## Contesto\n\nTesto.\n\n{heading}\n\n1. {decision}\n\n'
            '### Punti aperti\n\n- Il nome: da decidere.\n\n## Alternative\n\nAltro testo.\n')


def body(*paths):
    return 'Attua le decisioni di ' + ' e '.join(f'[ADR]({path}#decise)' for path in paths) + '.'


class CitedAdrsTests(unittest.TestCase):
    def test_the_paths_under_the_directory_in_order_without_repeats(self):
        text = (f'Vedi [ADR 0099]({ADR}#sezione), `{OTHER}` e di nuovo '
                f'https://github.com/o/r/blob/main/{ADR}. Non `docs/adr/README` né '
                'mydocs/adr/0001-x.md né docs/adr/sub/0002-y.md.')
        self.assertEqual(cited_adrs(text, 'docs/adr/'), [ADR, OTHER])

    def test_a_path_that_ends_the_sentence(self):
        # The full stop after the path ends the sentence; a further extension is another file.
        for text in (f'Attua {ADR}.', f'Attua {ADR}, poi {OTHER}; fine', f'({ADR}).'):
            with self.subTest(text=text):
                self.assertEqual(cited_adrs(text, 'docs/adr/')[0], ADR)
        self.assertEqual(cited_adrs(f'Attua {ADR}.bak e {ADR}-old.', 'docs/adr/'), [])

    def test_no_directory_no_citation(self):
        self.assertEqual(cited_adrs(body(ADR), ''), [])


class DecidedSectionsTests(unittest.TestCase):
    def test_the_section_with_its_subsections_up_to_the_next_heading_of_its_level(self):
        sections = decided_sections(adr(BASE_DECISION), "Decise dall'operatore")
        self.assertEqual(sections, ["## Decise dall'operatore il 2026-12-05\n\n1. "
                                    f'{BASE_DECISION}\n\n### Punti aperti\n\n- Il nome: da '
                                    'decidere.'])

    def test_a_proposed_adr_has_none(self):
        self.assertEqual(decided_sections(adr(BASE_DECISION, decided=False),
                                          "Decise dall'operatore"), [])

    def test_a_heading_in_a_code_block_is_text(self):
        text = "Testo.\n\n```markdown\n## Decise dall'operatore\n```\n"
        self.assertEqual(decided_sections(text, "Decise dall'operatore"), [])

    def test_a_shorter_or_other_fence_inside_a_code_block_does_not_close_it(self):
        # As in CommonMark: only a fence of the same character, at least as long as the
        # opening one and with nothing after it, closes the block.
        for inner in ('```python', '```', '~~~~', '````markdown'):
            with self.subTest(inner=inner):
                text = ("## Esempio di formato\n\n````markdown\n" + inner + "\n"
                        "## Decise dall'operatore\n\n1. Esempio.\n````\n")
                self.assertEqual(decided_sections(text, "Decise dall'operatore"), [])
        text = ("~~~\n```\n## Decise dall'operatore\n~~~\n\n"
                "## Decise dall'operatore il 2026-12-05\n\n1. Vera.\n")
        self.assertEqual(decided_sections(text, "Decise dall'operatore"),
                         ["## Decise dall'operatore il 2026-12-05\n\n1. Vera."])


class FormatTests(unittest.TestCase):
    FACTS = CFG.prompts

    def test_a_project_without_the_rule_gets_no_section(self):
        self.assertEqual(format_adr_decisions(body(ADR), PromptFacts(), 'main',
                                              {ADR: adr(BASE_DECISION)}.get), '')

    def test_a_single_citation_that_ends_the_sentence_brings_the_decision(self):
        text = format_adr_decisions(f'Attua {ADR}.', self.FACTS, 'main',
                                    {ADR: adr(BASE_DECISION)}.get)
        self.assertIn(f"### `{ADR}`, as on `origin/main`\n\n## Decise dall'operatore il "
                      f'2026-12-05\n\n1. {BASE_DECISION}', text)
        self.assertNotIn('None:', text)

    def test_an_issue_that_cites_no_adr(self):
        self.assertEqual(format_adr_decisions('Nessun ADR.', self.FACTS, 'main', {}.get),
                         f'{TITLE}\n\nNone: the issue cites by its path no ADR under `docs/adr/` '
                         "with a section \"Decise dall'operatore\" on `origin/main`.")


class ReviewAdrDecisionsTests(unittest.TestCase):
    """The review prompt with the decisions of the ADRs the issue cites, from the base."""

    def prompt(self, base_texts, text):
        runner = FakeRunner(raw_review())
        ws = FakeWS()
        ws.base_texts = base_texts
        gh = DecisionGH([], dict(history(), body=text))
        Dispatcher(CFG, gh, ws, runner, log=lambda m: None)._do_review(pr())
        return runner.calls[0][3]

    def test_the_section_on_the_base_reaches_the_reviewers(self):
        prompt = self.prompt({ADR: adr(BASE_DECISION)}, body(ADR))
        self.assertLess(prompt.index(DECISIONS), prompt.index(TITLE))
        self.assertLess(prompt.index(TITLE), prompt.index(READINESS))
        section = prompt[prompt.index(TITLE):prompt.index(READINESS)]
        self.assertIn(f"### `{ADR}`, as on `origin/main`\n\n## Decise dall'operatore il "
                      f'2026-12-05\n\n1. {BASE_DECISION}', section)
        self.assertNotIn('## Alternative', section)
        text = ' '.join(section.split())
        self.assertIn('as devloop read them on `origin/main`, never in this pull request', text)
        self.assertIn('A section that this pull request adds to an ADR or changes is part of its '
                      'diff, not a decision', text)

    def test_a_section_only_the_pr_adds_is_no_decision(self):
        # On the base the ADR is still proposed, or is not there at all: the PR adds the
        # section, or the whole ADR, and neither reaches the reviewers as a decision.
        for base_texts in ({ADR: adr(BASE_DECISION, decided=False)}, {}):
            with self.subTest(base=sorted(base_texts)):
                prompt = self.prompt(base_texts, body(ADR))
                section = prompt[prompt.index(TITLE):prompt.index(READINESS)]
                self.assertNotIn(BASE_DECISION, section)
                self.assertIn('None: the issue cites by its path no ADR under `docs/adr/` with '
                              "a section \"Decise dall'operatore\" on `origin/main`.", section)
                self.assertIn(f'The issue also cites `{ADR}`, with no section "Decise '
                              "dall'operatore\" on `origin/main`: no decision of the operator "
                              'comes from it.', ' '.join(section.split()))


class BaseBranchTests(unittest.TestCase):
    """With a real repository: the section the PR changes or adds is read as on the base."""

    @staticmethod
    def git(*args, cwd):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@x', *args], cwd=cwd,
                       check=True, capture_output=True)

    def test_the_section_is_read_on_the_base_never_in_the_pr(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'docs' / 'adr').mkdir(parents=True)
            (root / '.gitignore').write_text('.state/\n')
            (root / ADR).write_text(adr(BASE_DECISION))
            self.git('init', '-q', '-b', 'pr', cwd=tmp)
            self.git('add', '-A', cwd=tmp)
            self.git('commit', '-q', '-m', 'base', cwd=tmp)
            self.git('update-ref', 'refs/remotes/origin/main', 'HEAD', cwd=tmp)
            # The PR changes the decision of the ADR on the base and adds a new decided ADR.
            (root / ADR).write_text(adr(PR_DECISION))
            (root / OTHER).write_text(adr(PR_DECISION))
            self.git('add', '-A', cwd=tmp)
            self.git('commit', '-q', '-m', 'pr', cwd=tmp)
            ws = Workspace(tmp, '.state', 'main')
            text = format_adr_decisions(body(ADR, OTHER), CFG.prompts, 'main', ws.base_text)
        self.assertIn(BASE_DECISION, text)
        self.assertNotIn(PR_DECISION, text)
        self.assertIn(f'The issue also cites `{OTHER}`, with no section', ' '.join(text.split()))


if __name__ == '__main__':
    unittest.main()
