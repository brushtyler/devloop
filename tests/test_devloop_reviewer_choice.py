"""devloop: the choice of the reviewers of an issue or a PR (ADR 0012, P12-3, #784).

``/devloop agent reviewers <value> [reason]`` chooses the whole set of reviewers of an issue or a
PR, for it only; a ``rev:<kind>`` label adds a reviewer to the set in effect, its removal removes
it. The constraints of each reviewer added and the sufficiency of the whole set for the level are
checked with ``choice.check``: a list with spaces, a reviewer that breaks a constraint and a
command whose list is not enough are refused; a set of labels that is not enough yet stays
pending. On an issue the trusted users and the supervisor choose, on a PR only the trusted users.
The choice holds from the next round, and passes from the issue to its PR when the PR opens. The
open findings of a reviewer the set leaves out are closed by the quorum (D10 (a)).
"""

import dataclasses
import subprocess
import unittest
from unittest import mock

from devloop import markdown
from devloop import reviewerchoice as rv
from devloop.agentchoice import parse_command
from devloop.choice import ReviewContext
from devloop.context import EXCLUDED_REVIEWERS_TITLE
from devloop.dispatcher import Dispatcher
from devloop.github import GitHub
from devloop.planning import Snapshot, plan
from devloop.policy import agent_profile, describe
from devloop.review import finding_state, normalize_review, own_open_findings
from helpers.devloop_fakes import SHA1, FakeGH, at
from test_devloop import FakeRunner, FakeWS, finding, implemented, pr, raw_review, ready
from test_devloop_agent_choice import (COORDINATOR, SUPERVISOR, TRUSTED, ChoiceGH)
from test_devloop_implementer_app import WITH_CLAUDE, RoleIdentities, role_meta

# The pool: claude-reviewer (the same agent as the implementer, claude-implementer),
# codex-reviewer and agy-reviewer.
CFG = dataclasses.replace(WITH_CLAUDE, max_open_prs=10, max_actions_per_tick=10)
CODEX, AGY, CLAUDE = 'codex-reviewer', 'agy-reviewer', 'claude-reviewer'
IMPL = 'claude-implementer'


def context(level):
    """The data of a round of a PR of ``claude-implementer`` at ``level``."""
    chain = CFG.agent(IMPL).chain()
    return ReviewContext(
        level=level, implementer=tuple(chain),
        authors=[agent_profile(m, 'implementer[bot]', 'write') for m in chain],
        profile=lambda key, model: agent_profile(model or CFG.agent(key), f'{key}[bot]',
                                                 'review'))


def judge(level):
    return rv.Judge(CFG, context(level), rv.TEXTS.texts(CFG.language))


def label(event, name, seconds, by=TRUSTED):
    return {'event': event, 'label': name, 'by': by, 'at': at(seconds)}


def command(text, seconds, ident, by=TRUSTED):
    return {'id': ident, 'by': by, 'at': at(seconds), 'command': parse_command(text)}


def replay(events=(), commands=(), level=1, records=(), may=lambda login: login == TRUSTED,
           base=None, target=rv.PR):
    return rv.replay(CFG, 100, target, list(records), list(commands), list(events), may,
                     judge(level), base)


class CommandTests(unittest.TestCase):
    def resolve(self, text, level=1, target=rv.PR):
        return rv.resolve_command(CFG, parse_command(text), judge(level), target)

    def test_a_list_with_spaces_is_refused_with_the_form_to_use(self):
        # Clarification 3: `codex claude` is never `codex` with the reason `claude`.
        keys, why = self.resolve('/devloop agent reviewers codex claude')
        self.assertEqual(keys, [])
        self.assertIn('comincia con `claude`', why)
        self.assertIn('`/devloop agent reviewers codex,claude`', why)
        # The name of any agent configured, an implementer's too, and a whole key.
        self.assertIn('comincia con `claude-implementer`',
                      self.resolve('/devloop agent reviewers codex claude-implementer')[1])
        # A reason that names an agent later is a reason.
        self.assertEqual(self.resolve('/devloop agent reviewers agy faster than codex'),
                         ([AGY], ''))

    def test_the_list_is_the_whole_set_in_the_order_of_the_pool(self):
        self.assertEqual(self.resolve('/devloop agent reviewers agy,codex', level=2),
                         ([CODEX, AGY], ''))
        self.assertEqual(self.resolve('/devloop agent reviewers codex-reviewer'), ([CODEX], ''))
        self.assertEqual(self.resolve('/devloop agent reviewers default'), ([], ''))

    def test_what_is_refused(self):
        for text, level, words in (
                ('/devloop agent reviewers claude', 1, 'stesso agent dell\'implementer'),
                ('/devloop agent reviewers codex,claude', 2, 'stesso agent di un autore'),
                ('/devloop agent reviewers codex', 2, 'secondo reviewer, distinto da '
                                                      '`codex-reviewer`'),
                ('/devloop agent reviewers foo', 1, '`foo-reviewer` non è fra i reviewer '
                                                    'ammessi'),
                ('/devloop agent reviewers claude-findings', 1, 'non è una chiave della forma'),
                ('/devloop agent reviewers codex,,agy', 1, 'si scrive'),
                ('/devloop agent reviewers', 1, 'si scrive'),
                ('/devloop agent preflight codex', 1, 'su una PR questo comando sceglie solo '
                                                      'l\'implementer o i reviewer')):
            with self.subTest(text=text):
                keys, why = self.resolve(text, level)
                self.assertEqual(keys, [])
                self.assertIn(words, why)
        # A list not enough for the level is refused: the list is complete.
        self.assertIn('la lista non basta per il livello 2',
                      self.resolve('/devloop agent reviewers codex', 2)[1])


class RecordTests(unittest.TestCase):
    def test_the_record_round_trips_next_to_the_implementer_s(self):
        record = {'role': 'reviewers', 'keys': [CODEX, AGY], 'scope': 'issue', 'target': 'pr',
                  'number': 100, 'by': TRUSTED, 'at': at(1), 'reason': 'r', 'refusal': '',
                  'missing': '', 'outcome': 'chosen', 'source': 'command', 'comment': 3}
        body = markdown.render_reviewer_choice(record, [record], language=CFG.language)
        self.assertEqual(markdown.read_marker(body, 'agent-choice'), record)
        self.assertIn('Portata: solo per #100', body)
        for broken in (dict(record, scope='project'), dict(record, target='repo'),
                       dict(record, outcome='pending'), dict(record, refusal='why'),
                       dict(record, outcome='refused', refusal='why'),
                       dict(record, keys='codex'), dict(record, source='label')):
            with self.subTest(broken=broken):
                self.assertIsNone(markdown.read_marker(
                    markdown.publishable('x', 'agent-choice', broken), 'agent-choice'))


class ReplayTests(unittest.TestCase):
    def test_labels_form_the_pair_and_the_first_waits_pending(self):
        # Acceptance: rev:codex then rev:agy on a PR of level 2 form the pair; the first stays
        # pending, with why, until the second comes.
        first, _ = replay([label('labeled', 'rev:codex', 1)], level=2)
        (pending,) = first
        self.assertEqual((pending['outcome'], pending['keys']), ('pending', [CODEX]))
        self.assertIn('secondo reviewer, distinto da `codex-reviewer`', pending['missing'])
        # The record in effect does not change, the label stays.
        self.assertIsNone(rv.effect_set(first))
        self.assertEqual(rv.projection(first), {'rev:codex'})
        second, _ = replay([label('labeled', 'rev:codex', 1), label('labeled', 'rev:agy', 2)],
                           level=2, records=first)
        (chosen,) = second
        self.assertEqual((chosen['outcome'], chosen['keys']), ('chosen', [CODEX, AGY]))
        self.assertEqual(rv.effect_set(first + second)['keys'], [CODEX, AGY])
        self.assertIsNone(rv.pending_set(first + second))
        self.assertEqual(rv.projection(first + second), {'rev:codex', 'rev:agy'})

    def test_a_removed_label_removes_and_the_last_goes_back_to_the_default(self):
        events = [label('labeled', 'rev:codex', 1), label('labeled', 'rev:agy', 2),
                  label('unlabeled', 'rev:agy', 3)]
        written, _ = replay(events)
        self.assertEqual([(r['outcome'], r['keys']) for r in written],
                         [('chosen', [CODEX]), ('chosen', [CODEX, AGY]), ('chosen', [CODEX])])
        written, _ = replay(events + [label('unlabeled', 'rev:codex', 4)])
        self.assertEqual((written[-1]['outcome'], written[-1]['keys']), ('chosen', []))
        self.assertIsNone(rv.effect_set(written))
        # At level 2 the removal of one of a pair leaves a set pending: the pair stays in effect.
        written, _ = replay(events, level=2)
        self.assertEqual([r['outcome'] for r in written], ['pending', 'chosen', 'pending'])
        self.assertEqual(rv.effect_keys(written), [CODEX, AGY])
        self.assertEqual(rv.projection(written), {'rev:codex'})

    def test_a_label_that_breaks_a_constraint_is_refused_and_the_others_stay(self):
        written, _ = replay([label('labeled', 'rev:codex', 1), label('labeled', 'rev:claude', 2),
                             label('labeled', 'rev:agy', 3)])
        self.assertEqual([(r['outcome'], r['keys']) for r in written],
                         [('chosen', [CODEX]), ('refused', []), ('chosen', [CODEX, AGY])])
        self.assertIn('stesso agent dell\'implementer', written[1]['refusal'])
        # The refused label is removed by the projection.
        self.assertEqual(rv.projection(written), {'rev:codex', 'rev:agy'})

    def test_a_command_replaces_the_set_and_closes_the_pending_one(self):
        first, _ = replay([label('labeled', 'rev:codex', 1)], level=2)
        written, _ = replay([label('labeled', 'rev:codex', 1)],
                            [command('/devloop agent reviewers agy,codex', 5, 9)], level=2,
                            records=first)
        self.assertEqual((written[-1]['source'], written[-1]['keys']), ('command', [CODEX, AGY]))
        after = first + written
        self.assertIsNone(rv.pending_set(after))
        # `default` removes the set and every rev: label.
        more, _ = replay((), [command('/devloop agent reviewers agy,codex', 5, 9),
                              command('/devloop agent reviewers default', 6, 10)],
                         level=2, records=after)
        self.assertEqual(more[-1]['keys'], [])
        self.assertEqual(rv.projection(after + more), set())

    def test_only_whoever_may_choose(self):
        written, ignored = replay([label('labeled', 'rev:agy', 1, by='stranger')],
                                  [command('/devloop agent reviewers agy', 2, 3,
                                           by='stranger')])
        self.assertEqual(written, [])
        self.assertEqual([c['id'] for c in ignored], [3])
        # The label of whoever may not choose is removed by the projection.
        self.assertEqual(rv.projection(written), set())

    def test_the_set_carried_from_the_issue_is_the_base_of_the_pr(self):
        base = {'keys': [AGY], 'source': 'command', 'scope': 'issue', 'number': 7}
        self.assertEqual(rv.projection([], base), {'rev:agy'})
        written, _ = replay([label('labeled', 'rev:codex', 1)], base=base)
        self.assertEqual(written[-1]['keys'], [CODEX, AGY])
        written, _ = replay([label('unlabeled', 'rev:agy', 1)], base=base)
        self.assertEqual(written[-1]['keys'], [])
        self.assertIsNone(rv.effect_set(written, base))

    def test_status_shows_the_set_in_effect_and_the_pending_one(self):
        first, _ = replay([label('labeled', 'rev:codex', 1)], level=2)
        lines = rv.status_lines(100, rv.PR, first, {'rev:codex'})
        self.assertEqual(len(lines), 1)
        self.assertIn('set codex-reviewer pending: al livello 2 serve un secondo reviewer',
                      lines[0])
        second, _ = replay([label('labeled', 'rev:codex', 1), label('labeled', 'rev:agy', 2)],
                           level=2, records=first)
        lines = rv.status_lines(100, rv.PR, first + second, {'rev:codex'})
        self.assertIn('reviewers of PR #100: codex-reviewer, agy-reviewer, source label, scope '
                      'only #100', lines[0])
        self.assertIn('the agent-choice records show the label rev:agy, which is missing',
                      lines[-1])


class PRGH(FakeGH):
    """PR #100 of issue 7, with the comments of people (``command``) after those of the
    dispatcher, and its timeline: the comments of people and the events of its ``rev:`` labels,
    of people and of the dispatcher, in the order they happened. ``same``: the next event has
    the second of the previous one."""

    with_ids = True

    def __init__(self):
        super().__init__()
        self.t = 100
        self.people = []
        self.timeline = []
        self.labels[100] = {'agent:review'}

    def stamp(self, same=False):
        if not same:
            self.t += 10
        return at(self.t)

    def command(self, body, by=TRUSTED, same=False):
        ident, stamp = 500 + len(self.people), self.stamp(same)
        self.people.append({'id': ident, 'author': {'login': by}, 'body': body,
                            'created_at': stamp})
        self.timeline.append(('comment', ident, by, stamp))

    def add(self, name, by=TRUSTED, same=False):
        self.labels[100].add(name)
        self.timeline.append(('labeled', name, by, self.stamp(same)))

    def remove(self, name, by=TRUSTED, same=False):
        self.labels[100].discard(name)
        self.timeline.append(('unlabeled', name, by, self.stamp(same)))

    def edit_labels(self, number, add=(), remove=()):
        current = self.labels.get(number, set())
        for name in remove:
            if name in current:
                self.timeline.append(('unlabeled', name, 'dispatcher', self.stamp()))
        for name in add:
            if name not in current:
                self.timeline.append(('labeled', name, 'dispatcher', self.stamp()))
        super().edit_labels(number, add, remove)

    def pr_comments(self, number):
        # What devloop wrote carries the dispatcher's app.
        mine = [dict(c, author={'login': RoleIdentities.LOGINS['dispatcher']})
                for c in super().pr_comments(number)]
        return mine + (list(self.people) if number == 100 else [])

    def label_timeline(self, number):
        return list(self.timeline) if number == 100 else []

    def comments_since(self, since):
        return [{'id': c['id'], 'login': c['author']['login'], 'number': 100, 'body': c['body'],
                 'pull_request': True} for c in self.people]

    def prs_updated_since(self, since):
        # Every read finds the PR updated: only its rev: events say whether to answer.
        return [100] if self.timeline else []

    def records(self):
        return [r for _, body in self.comments
                if (r := markdown.read_marker(body, 'agent-choice'))]


def the_pr(gh, reviews=()):
    change = pr(reviews=reviews)
    change.meta = role_meta(CFG, IMPL)
    change.labels = set(gh.labels[100])
    return change


def make(gh, cfg=CFG):
    """The dispatcher, with the apps of the agents: without them every agent shares one
    identity, and level 2 has no independent pair."""
    return Dispatcher(cfg, gh, FakeWS(), FakeRunner(implemented()), log=lambda m: None,
                      identities=RoleIdentities(gh))


class PRTests(unittest.TestCase):
    def test_a_trusted_user_chooses_the_reviewers_of_one_pr(self):
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        # The default chooses the PR's recorded reviewer.
        self.assertEqual(d._select(change, 1, fresh=True), ([CODEX], ''))
        gh.command('/devloop agent reviewers agy il fornitore rifiuta codex')
        d._settle_pr_reviewers(change)
        (record,) = gh.records()
        self.assertEqual((record['role'], record['keys'], record['target'], record['number'],
                          record['reason']),
                         ('reviewers', [AGY], 'pr', 100, 'il fornitore rifiuta codex'))
        body = gh.comments[0][1]
        self.assertIn('Portata: solo per #100', body)
        self.assertIn('Vale dal prossimo round', body)
        self.assertEqual({n for n in gh.labels[100] if n.startswith('rev:')}, {'rev:agy'})
        self.assertIn('rev:agy', gh.label_styles)  # the projection creates the label
        self.assertEqual(change.reviewer_choice, {'keys': [AGY], 'source': 'command',
                                                  'scope': 'issue', 'number': 100})
        # The next round chooses among the set, even if codex owns an open finding.
        finding = {'source': 'agent', 'reviewer': CODEX, 'verdict': 'request_changes',
                   'round': 1, 'head_sha': 'b' * 40, 'blocking_findings': [
                       {'id': 'R1-1', 'title': 't', 'key': f'1/{CODEX}/R1-1'}],
                   'previous_findings': [], 'non_blocking_findings': []}
        change.reviews = [finding]
        self.assertEqual(d._select(change, 1, fresh=True), ([AGY], ''))
        # Answered once.
        d._settle_pr_reviewers(change)
        self.assertEqual(len(gh.records()), 1)

    def test_on_a_pr_only_the_trusted_users_choose(self):
        for who in (SUPERVISOR, COORDINATOR, 'stranger'):
            with self.subTest(who=who), \
                    mock.patch.object(Dispatcher, '_supervisor_login', return_value=SUPERVISOR), \
                    mock.patch.object(Dispatcher, '_coordinator_login',
                                      return_value=COORDINATOR):
                gh = PRGH()
                d = make(gh)
                change = the_pr(gh)
                gh.command('/devloop agent reviewers agy', by=who)
                gh.add('rev:agy', by=who)
                change.labels = set(gh.labels[100])
                d._settle_pr_reviewers(change)
                self.assertEqual(gh.records(), [])
                self.assertIsNone(change.reviewer_choice)
                # The label of whoever may not choose is removed.
                self.assertNotIn('rev:agy', gh.labels[100])

    def test_two_labels_form_the_pair_of_a_level_2_pr(self):
        # Acceptance: rev:codex then rev:agy on a level 2 PR form the pair.
        gh = PRGH()
        gh.level_labelers = [TRUSTED]  # reviews:2 of a trusted user
        d = make(gh)
        change = the_pr(gh)
        gh.add('rev:codex')
        change.labels = set(gh.labels[100])
        d._settle_pr_reviewers(change)
        (pending,) = gh.records()
        self.assertEqual(pending['outcome'], 'pending', pending)
        self.assertIn('al livello 2 serve un secondo reviewer, distinto da `codex-reviewer`',
                      gh.comments[-1][1])
        self.assertIn('rev:codex', gh.labels[100])
        self.assertIsNone(change.reviewer_choice)
        gh.add('rev:agy')
        change.labels = set(gh.labels[100])
        d._settle_pr_reviewers(change)
        self.assertEqual(gh.records()[-1]['outcome'], 'chosen')
        self.assertEqual(change.reviewer_choice['keys'], [CODEX, AGY])
        self.assertEqual(d._select(change, 2, fresh=True), ([CODEX, AGY], ''))

    def test_the_list_with_spaces_is_refused_on_the_pr(self):
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        gh.command('/devloop agent reviewers codex claude')
        d._settle_pr_reviewers(change)
        (record,) = gh.records()
        self.assertEqual(record['outcome'], 'refused')
        self.assertIn('`/devloop agent reviewers codex,claude`', gh.comments[-1][1])
        self.assertIsNone(change.reviewer_choice)

    def test_a_command_and_a_label_of_the_same_second_keep_the_order_of_the_timeline(self):
        # The timeline of the PR orders a command and a label event of the same second.
        for command_first, keys in ((True, [[CODEX], [CODEX, AGY]]),
                                    (False, [[AGY], [CODEX]])):
            with self.subTest(command_first=command_first):
                gh = PRGH()
                d = make(gh)
                change = the_pr(gh)
                if command_first:
                    gh.command('/devloop agent reviewers codex')
                    gh.add('rev:agy', same=True)
                else:
                    gh.add('rev:agy')
                    gh.command('/devloop agent reviewers codex', same=True)
                change.labels = set(gh.labels[100])
                d._settle_pr_reviewers(change)
                self.assertEqual([r['keys'] for r in gh.records()], keys)
                self.assertEqual(change.reviewer_choice['keys'], keys[-1])
                self.assertEqual({n for n in gh.labels[100] if n.startswith('rev:')},
                                 {rv.label_of(k) for k in keys[-1]})

    def test_the_sensitive_paths_of_the_diff_count_before_the_first_round(self):
        # The PR is already of level 2 by its diff: a list of one is refused, and a label of one
        # stays pending.
        gh = PRGH()
        d = make(gh)
        d.ws.diff = [{'path': 'devloop/config.py', 'links': []}]
        change = the_pr(gh)
        self.assertEqual(d._receipt(change)['level'], 2)
        gh.command('/devloop agent reviewers codex')
        d._settle_pr_reviewers(change)
        (refused,) = gh.records()
        self.assertEqual(refused['outcome'], 'refused')
        self.assertIn('la lista non basta per il livello 2', refused['refusal'])
        gh.add('rev:codex')
        change.labels = set(gh.labels[100])
        d._settle_pr_reviewers(change)
        self.assertEqual((gh.records()[-1]['outcome'], gh.records()[-1]['keys']),
                         ('pending', [CODEX]))
        self.assertIsNone(change.reviewer_choice)
        self.assertIn('rev:codex', gh.labels[100])

    def test_a_label_removed_and_added_back_between_two_ticks_is_answered(self):
        # The labels end as they were, but the events change the record in effect.
        gh = PRGH()
        gh.level_labelers = [TRUSTED]  # reviews:2 of a trusted user
        d = make(gh)
        change = the_pr(gh)
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])

        def tick():
            d._agent_choices()
            d._reviewer_choices(snap)

        tick()
        gh.command('/devloop agent reviewers codex,agy')
        tick()
        self.assertEqual(change.reviewer_choice['keys'], [CODEX, AGY])
        gh.remove('rev:agy')
        change.labels = set(gh.labels[100])
        tick()
        self.assertEqual(gh.records()[-1]['outcome'], 'pending')
        self.assertEqual(change.reviewer_choice['keys'], [CODEX, AGY])
        gh.remove('rev:codex')
        gh.add('rev:codex')
        change.labels = set(gh.labels[100])
        tick()
        # Without the last label the choice went back to the default; codex alone is pending.
        self.assertIsNone(change.reviewer_choice)
        self.assertEqual(rv.pending_set(gh.records()), [CODEX])
        # The PR is updated, but nothing new: not answered again.
        with mock.patch.object(Dispatcher, '_settle_pr_reviewers') as settle:
            tick()
            settle.assert_not_called()

    def test_the_tick_reads_a_pr_with_a_command_or_new_labels(self):
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        d._reviewer_choices(snap)  # the first time this process sees the PR
        self.assertEqual(gh.records(), [])
        gh.add('rev:agy')
        change.labels = set(gh.labels[100])
        d._reviewer_choices(snap)
        self.assertEqual(gh.records()[-1]['keys'], [AGY])
        # Nothing changed: not read again.
        with mock.patch.object(Dispatcher, '_settle_pr_reviewers') as settle:
            d._reviewer_choices(snap)
            settle.assert_not_called()
            d._choice_prs = {100}  # a command found by ``_agent_choices``
            d._reviewer_choices(snap)
            settle.assert_called_once()


class AdapterTests(unittest.TestCase):
    def test_the_timeline_and_the_prs_updated_are_read_with_rest(self):
        calls = []
        outputs = iter([
            '["comment",501,"brushtyler","2026-01-01T00:00:10Z"]\n'
            '["labeled","rev:agy","brushtyler","2026-01-01T00:00:10Z"]\n',
            '100\n101\n'])

        def run(cmd, **_):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, next(outputs), '')

        gh = GitHub('o/r', run=run)
        self.assertEqual(gh.label_timeline(100),
                         [('comment', 501, 'brushtyler', '2026-01-01T00:00:10Z'),
                          ('labeled', 'rev:agy', 'brushtyler', '2026-01-01T00:00:10Z')])
        self.assertIn('repos/o/r/issues/100/timeline?per_page=100', calls[0])
        self.assertEqual(gh.prs_updated_since(at(1)), [100, 101])
        self.assertIn('.pull_request != null', calls[1][-1])


def round_record(reviewer, head, choice=None, level=1, previous=(), blocking=()):
    receipt = {'pr': 100, 'base': 'd' * 40, 'head': head, 'policy': 'v', 'level': level,
               'reasons': [], 'reviewers': [reviewer], 'profiles': []}
    if choice is not None:
        receipt['choice'] = choice
    return {'source': 'agent', 'reviewer': reviewer, 'verdict': 'approve', 'round': 1,
            'head_sha': head, 'receipt': receipt, 'blocking_findings': list(blocking),
            'previous_findings': list(previous), 'non_blocking_findings': []}


class RoundTests(unittest.TestCase):
    AGY_SET = {'keys': [AGY], 'source': 'command', 'scope': 'issue', 'number': 100}

    def test_the_open_round_keeps_its_receipt_and_the_next_one_uses_the_choice(self):
        d = make(PRGH())
        change = the_pr(PRGH(), reviews=[round_record(CODEX, SHA1)])
        change.reviewer_choice = self.AGY_SET
        # The round of the head keeps the reviewers of its receipt, and its promotion with it:
        # the choice voids no approval (D7 (b)).
        self.assertIsNone(d._round_choice(change))
        self.assertEqual(d._select(change, 1), ([CODEX], ''))
        receipt, _ = d._receipt_and_paths(change)
        self.assertEqual(receipt['reviewers'], [CODEX])
        self.assertNotIn('choice', receipt)
        # A new round uses the choice, and records it in its receipt.
        fresh = d._fresh_receipt(change, receipt)
        self.assertEqual((fresh['reviewers'], fresh['choice']), ([AGY], self.AGY_SET))
        self.assertIn('Reviewer scelti solo per questa PR', describe(fresh, CFG.language))
        # After a fix the head moved: the choice holds.
        change.head_sha = 'c' * 40
        self.assertEqual(d._select(change, 1), ([AGY], ''))
        # A round that recorded the choice keeps it on its head.
        change.reviews = [round_record(AGY, change.head_sha, self.AGY_SET)]
        change.reviewer_choice = None
        self.assertEqual(d._select(change, 1), ([AGY], ''))

    def test_a_set_no_longer_enough_gives_no_reviewers(self):
        d = make(PRGH())
        change = the_pr(PRGH())
        change.reviewer_choice = {'keys': [CODEX], 'source': 'label', 'scope': 'issue',
                                  'number': 100}
        reviewers, why = d._select(change, 2, fresh=True)
        self.assertEqual(reviewers, [])
        self.assertIn('`codex-reviewer`', why)

    def test_a_reviewer_removed_from_the_pool_no_longer_reviews(self):
        # The operator removes agy-reviewer from roles.reviewers after the choice: still
        # configured, it is no longer admitted, and neither a new round nor the open one runs it.
        cfg = dataclasses.replace(CFG, reviewers=(CLAUDE, CODEX))
        gh = PRGH()
        runner = FakeRunner(raw_review('approve'))
        d = Dispatcher(cfg, gh, FakeWS(), runner, log=lambda m: None,
                       identities=RoleIdentities(gh))
        change = the_pr(gh)
        change.reviewer_choice = self.AGY_SET
        self.assertEqual(d._select(change, 1, fresh=True)[0], [])
        change.reviewer_choice = dict(self.AGY_SET, keys=[AGY, CODEX])
        self.assertEqual(d._select(change, 1, fresh=True), ([CODEX], ''))
        # The open round that recorded the choice on its head.
        change.reviewer_choice = None
        change.reviews = [round_record(AGY, change.head_sha, self.AGY_SET)]
        self.assertEqual(d._select(change, 1)[0], [])
        # A review turn of a new round does not run it.
        change.reviews = []
        change.reviewer_choice = self.AGY_SET
        d._do_review(change)
        self.assertNotIn(AGY, [call[0] for call in runner.calls])

    def test_a_new_round_applies_the_new_choice_before_checking_it(self):
        # The old round of the head recorded agy-reviewer, since removed from the pool; a
        # trusted user chooses codex and asks for a rereview of the same head. The new round
        # applies the choice before checking whether it is enough: no escalation.
        cfg = dataclasses.replace(CFG, reviewers=(CLAUDE, CODEX))
        gh = PRGH()
        runner = FakeRunner(raw_review('approve'))
        d = Dispatcher(cfg, gh, FakeWS(), runner, log=lambda m: None,
                       identities=RoleIdentities(gh))
        change = the_pr(gh)
        change.reviews = [dict(round_record(AGY, change.head_sha, self.AGY_SET), summary='s')]
        change.rereview = True
        gh.command('/devloop agent reviewers codex')
        d._settle_pr_reviewers(change)
        self.assertEqual(change.reviewer_choice['keys'], [CODEX])
        self.assertEqual(d._select(change, 1, fresh=True), ([CODEX], ''))
        d._do_review(change)
        self.assertEqual([call[0] for call in runner.calls], [CODEX])
        self.assertNotIn(cfg.labels.needs_operator, gh.labels[100])

    def test_an_open_round_left_without_enough_gives_way_to_the_new_choice(self):
        # A level 2 round of the head reviewed by codex waits for agy-reviewer, since removed
        # from the pool; a trusted user chooses claude and codex, without a rereview. The open
        # round cannot go on with the reviewers of its receipt: a new round starts with the
        # choice in effect, with no escalation.
        policy = dataclasses.replace(CFG.review_policy, provider_quorum=True)
        cfg = dataclasses.replace(CFG, reviewers=(CLAUDE, CODEX), review_policy=policy)
        gh = PRGH()
        runner = FakeRunner(raw_review('approve'))
        d = Dispatcher(cfg, gh, FakeWS(), runner, log=lambda m: None,
                       identities=RoleIdentities(gh))
        d.ws.diff = [{'path': 'devloop/config.py', 'links': []}]
        change = the_pr(gh)
        old = dict(self.AGY_SET, keys=[CODEX, AGY])
        done = dict(round_record(CODEX, change.head_sha, old, level=2), summary='s')
        done['receipt'] = dict(done['receipt'], reviewers=[CODEX, AGY])
        change.reviews = [done]
        self.assertTrue(d._open_round(change, change.reviews))
        self.assertEqual(d._select(change, 2)[0], [])
        gh.command('/devloop agent reviewers claude,codex')
        d._settle_pr_reviewers(change)
        self.assertEqual(change.reviewer_choice['keys'], [CLAUDE, CODEX])
        d._do_review(change)
        # The first reviewer of the new round, one per action.
        self.assertEqual([call[0] for call in runner.calls], [CLAUDE])
        bodies = [body for _, body in gh.comments] + [r['body'] for _, r in gh.native]
        (record,) = [r for body in bodies if (r := markdown.read_marker(body, 'review'))]
        self.assertEqual(record['round'], 2)
        self.assertEqual(record['receipt']['reviewers'], [CLAUDE, CODEX])
        self.assertEqual(record['receipt']['choice']['keys'], [CLAUDE, CODEX])
        self.assertNotIn(cfg.labels.needs_operator, gh.labels[100])

    def left_without_enough(self, provider_quorum, choice):
        """#815: the level 2 round of the head, reviewed by codex, waits for agy-reviewer, since
        removed from the pool; no new choice, no rereview, no fix. ``choice``: the set chosen
        for the PR, recorded by the round and still in effect, or None for the default. ``(d,
        gh, runner, change, cfg)``, with the tick planning the review of the round."""
        policy = dataclasses.replace(CFG.review_policy, provider_quorum=provider_quorum)
        cfg = dataclasses.replace(CFG, reviewers=(CLAUDE, CODEX), review_policy=policy)
        gh = PRGH()
        runner = FakeRunner(raw_review('approve'))
        d = Dispatcher(cfg, gh, FakeWS(), runner, log=lambda m: None,
                       identities=RoleIdentities(gh))
        d.ws.diff = [{'path': 'devloop/config.py', 'links': []}]
        change = the_pr(gh)
        done = dict(round_record(CODEX, change.head_sha, choice, level=2), summary='s')
        done['receipt'] = dict(done['receipt'], reviewers=[CODEX, AGY])
        change.reviews = [done]
        change.reviewer_choice = choice
        self.assertTrue(d._open_round(change, change.reviews))
        self.assertFalse(change.rereview)
        # The receipt of the round is no longer enough: one of its reviewers is not admitted.
        self.assertNotIn(AGY, cfg.pool())
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        self.assertEqual([(a.kind, a.number) for a in plan(snap, cfg)], [('review', 100)])
        return d, gh, runner, change, cfg

    def assert_escalated(self, gh, runner, change, cfg):
        """No reviewer ran, the PR is the operator's (``review_level``), and the next tick plans
        nothing for it: it waits with the label, not in silence."""
        lb = cfg.labels
        self.assertEqual(runner.calls, [])
        self.assertIn(lb.needs_operator, gh.labels[100])
        self.assertNotIn(lb.review, gh.labels[100])
        policies = [r for _, body in gh.comments if (r := markdown.read_marker(body, 'policy'))]
        self.assertEqual([(p['event'], p.get('class')) for p in policies],
                         [('level', 'review_level')])
        self.assertFalse([r for _, body in gh.comments if markdown.read_marker(body, 'review')])
        change.labels = set(gh.labels[100])
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        self.assertEqual([a for a in plan(snap, cfg) if a.number == 100], [])

    def test_an_open_round_left_without_enough_and_no_new_choice_escalates(self):
        # #815, next to the test above: the set chosen for the PR is still codex and agy, and
        # codex alone is not enough for level 2. The new round would start with fewer reviewers
        # than the level: the PR goes to the operator.
        old = dict(self.AGY_SET, keys=[CODEX, AGY])
        d, gh, runner, change, cfg = self.left_without_enough(True, old)
        receipt, _ = d._receipt_and_paths(change)
        self.assertEqual(receipt['reviewers'], [])
        self.assertEqual(d._select(change, 2, fresh=True)[0], [])
        d._do_review(change)
        self.assertEqual(gh.labels[100], {cfg.labels.needs_operator})
        self.assert_escalated(gh, runner, change, cfg)

    def test_the_same_receipt_of_a_new_round_without_enough_escalates(self):
        # #815: without provider_quorum and with the default set, the new round chooses as the
        # open one (``_fresh_receipt`` gives the same receipt): claude-reviewer is the same
        # agent as the implementer, and codex alone is not enough. The PR goes to the operator.
        d, gh, runner, change, cfg = self.left_without_enough(False, None)
        receipt, _ = d._receipt_and_paths(change)
        self.assertEqual(receipt['reviewers'], [])
        self.assertIs(d._fresh_receipt(change, receipt), receipt)
        d._do_review(change)
        self.assert_escalated(gh, runner, change, cfg)

    def test_an_open_round_left_without_enough_starts_with_the_reviewers_admitted_now(self):
        # #815: with the default set and provider_quorum, claude and codex, both admitted now,
        # are enough for level 2: a new round starts with both, with no escalation.
        d, gh, runner, change, cfg = self.left_without_enough(True, None)
        d._do_review(change)
        self.assertEqual([call[0] for call in runner.calls], [CLAUDE])
        bodies = [body for _, body in gh.comments] + [r['body'] for _, r in gh.native]
        (record,) = [r for body in bodies if (r := markdown.read_marker(body, 'review'))]
        self.assertEqual(record['round'], 2)
        self.assertEqual(record['receipt']['reviewers'], [CLAUDE, CODEX])
        self.assertNotIn(cfg.labels.needs_operator, gh.labels[100])

    def test_the_other_prs_do_not_change(self):
        d = make(PRGH())
        chosen, other = the_pr(PRGH()), the_pr(PRGH())
        other.number = 101
        before = d._receipt(other)
        chosen.reviewer_choice = self.AGY_SET
        self.assertEqual(d._receipt(other), before)
        self.assertEqual(d._receipt(chosen)['policy'], before['policy'])
        self.assertEqual(d._select(other, 1, fresh=True), ([CODEX], ''))


class ReviewTurnTests(unittest.TestCase):
    def test_the_next_round_uses_the_chosen_reviewer_and_closes_the_excluded_finding(self):
        # Acceptance: the trusted user's choice holds for the next round, even if the reviewer
        # left out owns an open finding; the quorum of that round closes it (D10 (a)).
        key = f'1/{CODEX}/R1-1'
        earlier = dict(round_record(CODEX, 'b' * 40), verdict='request_changes', summary='s',
                       blocking_findings=[dict(finding(), id='R1-1', key=key)])
        gh = PRGH()
        answer = raw_review('approve', previous=[{'id': key, 'status': 'resolved',
                                                  'note': 'fixed'}])
        runner = FakeRunner(answer)
        d = Dispatcher(CFG, gh, FakeWS(), runner, log=lambda m: None,
                       identities=RoleIdentities(gh))
        change = the_pr(gh, reviews=[earlier])
        gh.command('/devloop agent reviewers agy')
        d._settle_pr_reviewers(change)
        d._do_review(change)
        self.assertEqual([call[0] for call in runner.calls], [AGY])
        bodies = [body for _, body in gh.comments] + [r['body'] for _, r in gh.native]
        (record,) = [r for body in bodies if (r := markdown.read_marker(body, 'review'))]
        self.assertEqual(record['receipt']['reviewers'], [AGY])
        self.assertEqual(record['receipt']['choice']['keys'], [AGY])
        self.assertTrue(record['previous_findings'][0]['excluded'])
        self.assertEqual(record['verdict'], 'approve')
        state = finding_state([earlier, record])
        self.assertEqual(state.open, [])
        self.assertEqual(state.quorum_closed[key]['by'], AGY)

    def review_prompt(self, choice):
        """The prompt of the second round after an open finding of codex-reviewer, with the
        reviewers of ``choice`` (``None``: no choice)."""
        key = f'1/{CODEX}/R1-1'
        earlier = dict(round_record(CODEX, 'b' * 40), verdict='request_changes', summary='s',
                       blocking_findings=[dict(finding(), id='R1-1', key=key)])
        gh = PRGH()
        runner = FakeRunner(raw_review('approve', previous=[
            {'id': key, 'status': 'resolved', 'note': 'fixed'}]))
        d = Dispatcher(CFG, gh, FakeWS(), runner, log=lambda m: None,
                       identities=RoleIdentities(gh))
        change = the_pr(gh, reviews=[earlier])
        if choice:
            gh.command(f'/devloop agent reviewers {choice}')
            d._settle_pr_reviewers(change)
        d._do_review(change)
        ((_, _, _, prompt),) = runner.calls
        # The prompt wraps its lines: the reference is read with its spaces normalized.
        return prompt, ' '.join(prompt.split())

    def test_the_prompt_names_the_section_of_the_excluded_reviewers_only_as_a_condition(self):
        # #816: the rule names the section exactly, and does not refer to one that is missing.
        title = EXCLUDED_REVIEWERS_TITLE
        reference = f'only if "Previous rounds" below has a section "{title}"; without that section'
        prompt, flat = self.review_prompt('agy')
        self.assertIn(f'### {title}\n\n`{CODEX}`: their open findings stay open', prompt)
        self.assertGreater(prompt.index(f'### {title}'), prompt.index('## Previous rounds'))
        self.assertIn(reference, flat)
        prompt, flat = self.review_prompt(None)
        self.assertNotIn(title + '\n', prompt)
        # The only mention of the section is the condition, true in no round without it.
        self.assertEqual(flat.count(title), 1)
        self.assertIn(reference, flat)


class IssueTests(unittest.TestCase):
    def test_the_choice_of_the_issue_passes_to_its_pr(self):
        gh = ChoiceGH()
        gh.existing_labels = []
        d = Dispatcher(CFG, gh, FakeWS(), FakeRunner(implemented()), log=lambda m: None,
                       clock=gh.clock)
        gh.command('/devloop agent reviewers agy,codex')
        d._settle_choice(7)
        records = [r for r in gh.records() if r['role'] == 'reviewers']
        self.assertEqual([(r['keys'], r['target'], r['number']) for r in records],
                         [([CODEX, AGY], 'issue', 7)])
        self.assertIn('Portata: solo per #7', gh.answers()[0])
        self.assertIn('passa alla PR di questa issue alla sua apertura', gh.answers()[0])
        self.assertEqual({n for n in gh.labels[7] if n.startswith('rev:')},
                         {'rev:codex', 'rev:agy'})
        # The implementer is not touched by the command of the reviewers.
        self.assertEqual(gh.impl(), set())
        # devloop status.
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, gh.labels[7])])
        lines = d.choice_lines(snap, {})
        self.assertIn('reviewers from the set codex-reviewer, agy-reviewer, source command, '
                      'scope only #7', lines[0])
        d._do_implement(7)
        meta = markdown.read_marker(gh.created[0]['body'], 'pr')
        self.assertEqual(meta['reviewer_choice'], {'keys': [CODEX, AGY], 'source': 'command',
                                                   'scope': 'issue', 'number': 7})

    def test_the_supervisor_chooses_on_an_issue(self):
        with mock.patch.object(Dispatcher, '_supervisor_login', return_value=SUPERVISOR), \
                mock.patch.object(Dispatcher, '_coordinator_login', return_value=COORDINATOR):
            for who, chosen in ((SUPERVISOR, True), (COORDINATOR, False)):
                with self.subTest(who=who):
                    gh = ChoiceGH()
                    d = Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=lambda m: None,
                                   clock=gh.clock)
                    gh.command('/devloop agent reviewers agy', by=who)
                    d._settle_choice(7)
                    self.assertEqual(bool(gh.records()), chosen)


class FindingTests(unittest.TestCase):
    KEY = f'1/{CODEX}/R1-1'
    CHOICE = {'keys': [AGY], 'source': 'command', 'scope': 'issue', 'number': 100}

    def opened(self):
        return round_record(CODEX, 'a' * 40, blocking=[{'id': 'R1-1', 'title': 't',
                                                        'key': self.KEY}])

    def second(self, status, choice):
        record = round_record(AGY, 'b' * 40, choice,
                              previous=[{'id': 'R1-1', 'key': self.KEY, 'status': status,
                                         'note': 'n'}])
        return dict(record, round=2)

    def test_the_quorum_closes_the_finding_of_an_excluded_reviewer(self):
        # D10 (a): the finding stays open until the quorum of a later round resolves it.
        state = finding_state([self.opened(), self.second('unresolved', self.CHOICE)])
        self.assertEqual([f['key'] for f in state.open], [self.KEY])
        state = finding_state([self.opened(), self.second('resolved', self.CHOICE)])
        self.assertEqual(state.open, [])
        self.assertEqual(state.quorum_closed[self.KEY]['by'], AGY)
        # Without a choice another reviewer's assessment closes nothing, as before.
        state = finding_state([self.opened(), self.second('resolved', None)])
        self.assertEqual([f['key'] for f in state.open], [self.KEY])

    def test_a_reviewer_of_the_quorum_cannot_approve_while_it_stays_unresolved(self):
        previous = finding_state([self.opened()]).open
        raw = {'verdict': 'approve', 'summary': 's', 'blocking_findings': [],
               'non_blocking_findings': [], 'checks_performed': ['x'], 'human_reason': '',
               'operator_reason': 'none',
               'previous_findings': [{'id': self.KEY, 'status': 'unresolved', 'note': 'n'}]}
        record = normalize_review(raw, previous_open=previous, round_no=2, max_rounds=5,
                                  head_sha='b' * 40, ci='pass', reviewer=AGY,
                                  excluded={CODEX})
        self.assertEqual(record['verdict'], 'request_changes')
        self.assertTrue(record['previous_findings'][0]['excluded'])
        self.assertEqual(len(own_open_findings(record)), 1)
        # Without the exclusion, as before: another owner's finding is not its own.
        record = normalize_review(raw, previous_open=previous, round_no=2, max_rounds=5,
                                  head_sha='b' * 40, ci='pass', reviewer=AGY)
        self.assertEqual(record['verdict'], 'approve')


if __name__ == '__main__':
    unittest.main()
