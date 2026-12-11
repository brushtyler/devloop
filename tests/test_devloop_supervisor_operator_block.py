"""The supervisor blocked by a limit that only the operator lifts (#1046).

The rule is the supervisor's runbook's alone, carried out by the agent of the role: no code
applies it, and the dispatcher, ``devloop notify`` and the mentions do not change (decisions of
the operator on #1046). These tests check the text of the runbook, as the other tests of the
runbooks of the roles do, and the section of ``ops/host/migrate.md`` that installs its stable
copy.
"""
import re
import unittest

import doc_contracts as docs

RUNBOOK = 'docs/devloop/roles/supervisor.md'
HEADING = 'Blocked by a limit of the operator (#1046)'
MIGRATE = 'ops/host/migrate.md'
MIGRATE_HEADING = "Il supervisore bloccato da un limite dell'operatore (#1046)"
DECISION = 'https://github.com/brushtyler/devloop/issues/1046#issuecomment-7626998553'


def section(heading=HEADING, name=RUNBOOK):
    return docs.plan_section(name, heading)


def raw_section(heading, name):
    """The text of the section of level 2 under ``heading``, as it is."""
    text = (docs.ROOT / name).read_text(encoding='utf-8')
    start = text.index(f'\n## {heading}\n')
    end = text.find('\n## ', start + 1)
    return text[start:] if end < 0 else text[start:end]


class RunbookRuleTests(unittest.TestCase):
    def test_the_general_rule_says_when_where_and_what(self):
        docs.assert_documented(self, section(), phrases=(
            # Its reason: the operator's decision, cited by its permalink.
            'waiting in silence for a limit to reset is against it', DECISION,
            'The rule holds for every project devloop serves.',
            # When.
            'You are left with no action you can take while work is ready or waiting',
            'a limit that only the operator lifts',
            # Where: at once, in the operator's folder, not in the daily summary.
            '**At once, in `to-operator/`** (`mailbox.sh send --to operator`',
            'not in the daily summary',
            # What: the four parts of the message.
            'the reason, with its reference: the dispatcher\'s comment, the delegation or the cap',
            'what stays stopped: the issues and the pull requests, and since when (UTC)',
            'the action that unblocks it, for example "`agent:ready` on #N from a trusted user"',
            'when it would unblock by itself, if it does',
            'a decision reserved to the operator still goes on GitHub, with '
            '`agent:needs-operator`'))

    def test_the_cap_of_the_authorizations_is_the_first_case(self):
        docs.assert_documented(self, section(), issues=(943,), phrases=(
            '**The cap of the authorizations is the first case.**',
            'At the first refusal of the dispatcher for the daily cap of your authorizations',
            '`[delegations] max_authorizations_per_day`',
            'that leaves the queue stopped, the message goes'))
        # "10 a day" no longer only queues it again the next day: it tells the operator at once
        # and does not rest.
        cap = section('Without the coordinator (#751)')
        docs.assert_documented(self, cap, phrases=(
            'When that refusal leaves the queue stopped, tell the operator at once in '
            '`to-operator/` (Blocked by a limit of the operator, below: it is its first case)',
            'note the stop in the journal, and do not rest waiting for the next UTC day',
            'queue it again the next UTC day if nobody has unblocked it before'))

    def test_one_message_per_block(self):
        docs.assert_documented(self, section(), phrases=(
            '**One message per block, not one per round.**',
            'While the block stays the same (the same cause, the same issues and pull requests '
            'stopped) do not send it again',
            'When it changes (another cause, other issues or pull requests stopped), send a new '
            'message, which says what changed',
            'Note each message in the journal'))

    def test_no_rest_while_the_operator_can_unblock(self):
        docs.assert_documented(self, section(), phrases=(
            '**No rest while the operator can unblock.**',
            'you do not rest (Rest): use the usual wake-up, without `--rest`'))
        # The section Rest does not count a queue stopped by such a limit as nothing to do.
        docs.assert_documented(self, section('Rest'), issues=(1046,), phrases=(
            'no work stopped by a limit that only the operator lifts',
            'issues refused for the daily cap of your authorizations, which wait for the next '
            'UTC day'))

    def test_no_dispatcher_notice_nor_mentions(self):
        # The channel of this rule is the operator's folder alone (decisions of the operator on
        # #1046): no `devloop notify` and no mentions.
        text = docs.normalize(section().text)
        for absent in ('devloop notify', 'notify --key', 'operator_mentions'):
            with self.subTest(absent=absent):
                self.assertNotIn(absent, text)


class HostStepTests(unittest.TestCase):
    def test_the_host_step_installs_and_checks_the_stable_copy(self):
        part = section(MIGRATE_HEADING, MIGRATE)
        docs.assert_documented(self, part, issues=(949,), phrases=(
            '`SUPERVISOR_OPS_DIR/roles/supervisor.md`',
            'il pin non aggiorna: serve `setup-supervisor.sh` dal checkout nuovo',
            'maintenance start "Il supervisore bloccato da un limite dell\'operatore (#1046)"',
            'devloop --project <progetto> pin origin/main',
            'cmp <checkout>/docs/devloop/roles/supervisor.md '
            '<SUPERVISOR_OPS_DIR>/roles/supervisor.md',
            'maintenance end',
            'Nessuna prova nella sessione del supervisore',
            'la prima occorrenza reale fa da verifica, e il supervisore la annota nel diario',
            '**Rollback**'))
        raw = raw_section(MIGRATE_HEADING, MIGRATE)
        dry = raw.index('setup-supervisor.sh --params <parametri> --dry-run')
        real = raw.index('setup-supervisor.sh --params <parametri>\n')
        self.assertLess(dry, real)

    def test_the_check_of_the_copy_matches_the_heading_of_the_runbook(self):
        raw = raw_section(MIGRATE_HEADING, MIGRATE)
        pattern = re.search(r"grep -c '(\^## [^']+\$)' <SUPERVISOR_OPS_DIR>/roles/supervisor\.md",
                            raw)
        self.assertIsNotNone(pattern)
        lines = (docs.ROOT / RUNBOOK).read_text(encoding='utf-8').splitlines()
        matching = [line for line in lines
                    if re.fullmatch(pattern.group(1).replace('(', r'\(').replace(')', r'\)'),
                                    line)]
        self.assertEqual(matching, [f'## {HEADING}'])


if __name__ == '__main__':
    unittest.main()
