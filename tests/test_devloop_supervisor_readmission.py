"""The readmission of a work after the test of a local candidate (#1211).

The rule is the supervisor's runbook's alone, carried out by the agent of the role: no code
applies it, and the identities, the permissions, the protected paths, the review and the CI do
not change. These tests check the text of the runbook, as the other tests of the runbooks of the
roles do (``tests/test_devloop_supervisor_operator_block.py``, #1046), and the section of
``ops/host/migrate.md`` that installs its stable copy.
"""
import re
import unittest

import doc_contracts as docs

RUNBOOK = 'docs/devloop/roles/supervisor.md'
HEADING = 'Before a readmission with a tested candidate (#1211)'
MIGRATE = 'ops/host/migrate.md'
MIGRATE_HEADING = 'Il candidato collaudato prima della riammissione (#1211)'


def section(heading=HEADING, name=RUNBOOK):
    return docs.plan_section(name, heading)


class RunbookRuleTests(unittest.TestCase):
    def test_the_reference_must_be_in_the_trusted_context_before_the_readmission(self):
        docs.assert_documented(self, section(), phrases=(
            'The turn sees only the trusted context the dispatcher admits',
            'Before you readmit such a work',
            '**The reference is in the trusted context.**',
            # The three things, each where the first turn reads it.
            'the decision to reuse the candidate',
            'the exact commit or tree with its full hash',
            'the adaptation perimeter',
            'Where to write the indications for the implementer',
            'a `/devloop approve` of the operator',
            # The delegated channel only when it is already on.
            'only where `[delegations] control_plane_decisions` is already on',
            'Your own comments carry the attribution header and do not count',
            'When one of the three is missing, do not readmit'))

    def test_a_superseded_candidate_updates_the_decision_and_repeats_the_test(self):
        docs.assert_documented(self, section(), phrases=(
            '**The candidate is still valid.**',
            'when it needs changes outside the perimeter, the candidate is superseded',
            'The decision is updated and the test repeated before the readmission',
            'keep the work out of the queue until the new decision is on the issue'))

    def test_it_says_how_to_check_the_first_turn_and_compare_the_published_candidate(self):
        docs.assert_documented(self, section(), phrases=(
            '**The first turn received it.**',
            'the `.prompt.md` of the turn), which you cannot read',
            'names the commit or the tree of the candidate',
            '**Compare the published candidate.**',
            '`gh pr view <PR> --json headRefOid`',
            'A difference outside the perimeter is not a reuse',
            'Write `/devloop fix <request>`'))

    def test_the_comparison_reads_the_content_not_only_the_paths(self):
        # R1-1: the same path can hold a change outside the perimeter.
        docs.assert_documented(self, section(), phrases=(
            'The paths, as a first check only',
            'Same paths do not mean same content',
            'compare the two changes line by line',
            'read every hunk that differs',
            'Each one must be a change the perimeter authorizes',
            'a fixture replaced in the same file is not'))

    def test_the_comparison_leaves_out_the_independent_advances_of_main(self):
        # R1-2: each change from its own base, never the candidate against the head.
        part = section()
        docs.assert_documented(self, part, phrases=(
            'Do not compare the candidate directly with the head',
            '`git merge-base origin/main <candidate>`',
            '`git merge-base origin/main <head>`',
            '`git diff origin/main...<head>`',
            'the independent advances of `main` drop out',
            '`git rev-parse <head>^{tree}` must give that tree only while `main` is '
            'still at `<candidate-base>`'))
        self.assertNotIn(docs.normalize('git diff --name-only <candidate> <head>'), part.text)

    def test_a_tree_carries_its_base_since_merge_base_refuses_a_tree(self):
        # R2-1: `git merge-base` fails on a tree ("is a tree, not a commit"), so the base of a
        # tree comes from the trusted context, and only a commit goes through merge-base.
        docs.assert_documented(self, section(), phrases=(
            'with a tree also the full hash of the commit of `main` it was tested on, its base',
            'For a commit, `git merge-base origin/main <candidate>`',
            'For a tree, the base named in the trusted context, used as it is',
            '`git merge-base` accepts only commits and fails on a tree',
            'Without that base, the reference is incomplete: do not readmit',
            '`git diff <candidate-base> <tree>` from the base of the trusted context',
            # The synthetic case: a tree, with `main` advanced on an independent file.
            '**Reuse admitted, with a tree.**',
            '`main` has then changed a file the tree does not touch',
            '`git merge-base origin/main f00d…` fails, since a tree is not a commit',
            'the tested change is `git diff ba5e… f00d…`',
            'Had #N named the tree without its base, the reference would be incomplete'))

    def test_private_references_stay_in_the_authorized_channel(self):
        docs.assert_documented(self, section(), phrases=(
            '**The references of a private repository stay in the authorized channel**',
            'Never copy its hashes, paths or content into a public text'))

    def test_nothing_else_changes_and_publication_after_an_error_is_another_case(self):
        docs.assert_documented(self, section(), issues=(1160,), phrases=(
            'The identities, the permissions, the protected paths, the review and the CI stay '
            'as they are',
            'A GitHub error during the publication'))

    def test_the_two_synthetic_cases(self):
        docs.assert_documented(self, section(), phrases=(
            '**Reuse admitted.**', 'The reuse holds',
            '`main` has changed only a file the candidate does not touch',
            "lists the candidate's files and not the one `main` changed",
            'replaced a fixture in one of those files, the list of paths would be the same',
            'it would not be a reuse, and you would write the `/devloop fix`',
            '**Candidate superseded.**', 'You do not readmit #N',
            'a new decision and a new test'))


class HostStepTests(unittest.TestCase):
    def test_the_host_step_installs_and_checks_the_stable_copy(self):
        part = section(MIGRATE_HEADING, MIGRATE)
        docs.assert_documented(self, part, issues=(949,), phrases=(
            '`SUPERVISOR_OPS_DIR/roles/supervisor.md`',
            'il pin non aggiorna: serve `setup-supervisor.sh` dal checkout nuovo',
            'maintenance start "Il candidato collaudato prima della riammissione (#1211)"',
            'devloop --project <progetto> pin origin/main',
            'cmp <checkout>/docs/devloop/roles/supervisor.md '
            '<SUPERVISOR_OPS_DIR>/roles/supervisor.md',
            'maintenance end',
            'Nessuna prova nella sessione del supervisore',
            '**Rollback**'))
        text = (docs.ROOT / MIGRATE).read_text(encoding='utf-8')
        start = text.index(f'\n## {MIGRATE_HEADING}\n')
        dry = text.index('setup-supervisor.sh --params <parametri> --dry-run', start)
        real = text.index('setup-supervisor.sh --params <parametri>\n', start)
        self.assertLess(dry, real)

    def test_the_check_of_the_copy_matches_the_heading_of_the_runbook(self):
        text = (docs.ROOT / MIGRATE).read_text(encoding='utf-8')
        start = text.index(f'\n## {MIGRATE_HEADING}\n')
        found = re.compile(r"grep -c '\^## ([^']+)\$' <SUPERVISOR_OPS_DIR>/roles/supervisor\.md")
        match = found.search(text, start)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), HEADING)
        lines = (docs.ROOT / RUNBOOK).read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines.count(f'## {HEADING}'), 1)


if __name__ == '__main__':
    unittest.main()
