"""devloop: the change of the implementer of an open PR (ADR 0012, P12-6, D9 (b), #806).

``/devloop agent implementer <value> [reason]`` on an open PR, only of the trusted users, changes
its implementer from the next fix or sync, never during a turn. The dispatcher's ``agent-choice``
record on the PR keeps the implementer replaced, with its key and its profile, so that the profile
of every implementer of the PR stays: the marker's, those of the fixes and of the syncs, and those
of the changes. The reviewers are never the same agent as any author of the PR, at level 1 as at
level 2, with or without ``provider_quorum``, in the selection and in every model the review turn
runs; a record without a profile leaves the independence unverifiable.
"""

import dataclasses
import unittest
from unittest import mock

from devloop import agents, markdown
from devloop import agentchoice as ac
from devloop.choice import pr_choice_line
from devloop.dispatcher import Dispatcher
from devloop.planning import Snapshot
from devloop.policy import agent_profile
from helpers.devloop_fakes import FakeGH
from test_devloop import FakeRunner, FakeWS, finding, fixed, norm, pr, raw_review
from test_devloop_agent_choice import COORDINATOR, SUPERVISOR, TRUSTED
from test_devloop_implementer_app import (DATA, IMPL_APP, SONNET, RoleIdentities, migrated, parse,
                                          role_meta)
from test_devloop_reviewer_choice import PRGH

CLAUDE_IMPL, CODEX_IMPL, AGY_IMPL = 'claude-implementer', 'codex-implementer', 'agy-implementer'
CLAUDE, CODEX, AGY = 'claude-reviewer', 'codex-reviewer', 'agy-reviewer'
# Three implementers, which sign with the implementer app, and three reviewers, one of each agent.
CFG = dataclasses.replace(
    parse(migrated({CLAUDE: SONNET,
                    CODEX_IMPL: dict(DATA['agents']['codex'], app='implementer'),
                    AGY_IMPL: dict(DATA['agents']['agy'], app='implementer')},
                   reviewers=[CLAUDE, CODEX, AGY])),
    max_open_prs=10, max_actions_per_tick=10)
QUORUM = dataclasses.replace(CFG, review_policy=dataclasses.replace(CFG.review_policy,
                                                                    provider_quorum=True))
DISPATCHER = RoleIdentities.LOGINS['dispatcher']


def make(gh, cfg=CFG, runner=None):
    return Dispatcher(cfg, gh, FakeWS(), runner or FakeRunner(), log=lambda m: None,
                      identities=RoleIdentities(gh))


def the_pr(gh, cfg=CFG):
    """PR #100 of claude-implementer, its marker with its profile."""
    change = pr()
    change.meta = role_meta(cfg, CLAUDE_IMPL)
    change.labels = set(gh.labels[100])
    return change


def implementer_records(gh):
    return [r for r in gh.records() if r.get('role') == 'implementer']


def passages(gh, d, change, *kinds):
    """The changes of the implementer of ``change`` to each of ``kinds``, in order."""
    for kind in kinds:
        gh.command(f'/devloop agent implementer {kind} quota finita')
        d._settle_pr_reviewers(change)


class CommandTests(unittest.TestCase):
    def test_a_trusted_user_changes_the_implementer_of_the_pr(self):
        # Acceptance: the record keeps the profile of the implementer replaced.
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        gh.command('/devloop agent implementer codex la quota di claude è finita')
        d._settle_pr_reviewers(change)
        (record,) = implementer_records(gh)
        self.assertEqual((record['target'], record['number'], record['key'], record['replaced'],
                          record['outcome'], record['by'], record['reason'], record['scope']),
                         ('pr', 100, CODEX_IMPL, CLAUDE_IMPL, 'chosen', TRUSTED,
                          'la quota di claude è finita', 'issue'))
        self.assertEqual(record['replaced_profile'], d._profile(CLAUDE_IMPL, 'write'))
        self.assertEqual(record['replaced_profile']['identity'], IMPL_APP)
        self.assertEqual(change.implementer_records, [record])
        self.assertEqual(d._pr_implementer(change), CODEX_IMPL)
        body = gh.comments[-1][1]
        self.assertIn('Implementer di questa PR: `codex-implementer`', body)
        self.assertIn('Portata: solo per #100', body)
        self.assertIn('Sostituisce `claude-implementer`', body)
        self.assertIn('Vale dal prossimo fix o dalla prossima sync', body)
        # The marker of the PR keeps the initial implementer: no change removes a profile.
        self.assertEqual(change.meta['implementer'], CLAUDE_IMPL)
        # Answered once.
        d._settle_pr_reviewers(change)
        self.assertEqual(len(implementer_records(gh)), 1)
        # ``default`` goes back to the implementer of the marker, keeping codex's profile.
        gh.command('/devloop agent implementer default')
        d._settle_pr_reviewers(change)
        back = implementer_records(gh)[-1]
        self.assertEqual((back['key'], back['replaced'], back['default']),
                         (CLAUDE_IMPL, CODEX_IMPL, True))
        self.assertEqual(back['replaced_profile']['kind'], 'codex')
        self.assertEqual(ac.replaced_profiles(change.implementer_records),
                         [record['replaced_profile'], back['replaced_profile']])

    def test_only_the_trusted_users_change_it(self):
        for who in (SUPERVISOR, COORDINATOR, 'stranger'):
            with self.subTest(who=who), \
                    mock.patch.object(Dispatcher, '_supervisor_login', return_value=SUPERVISOR), \
                    mock.patch.object(Dispatcher, '_coordinator_login',
                                      return_value=COORDINATOR):
                gh = PRGH()
                d = make(gh)
                change = the_pr(gh)
                gh.command('/devloop agent implementer codex', by=who)
                d._settle_pr_reviewers(change)
                self.assertEqual(gh.records(), [])
                self.assertEqual(d._pr_implementer(change), CLAUDE_IMPL)

    def test_what_is_refused(self):
        for text, words in (
                ('/devloop agent implementer codex agy', 'l\'implementer è un solo agent'),
                ('/devloop agent implementer codex,agy', 'nomina più di un agent'),
                ('/devloop agent implementer foo', '`foo-implementer` non è configurato'),
                ('/devloop agent implementer claude', '`claude-implementer` è già '
                                                      'l\'implementer di questa PR'),
                ('/devloop agent implementer default', 'è già l\'implementer'),
                ('/devloop agent implementer', 'si scrive')):
            with self.subTest(text=text):
                gh = PRGH()
                d = make(gh)
                change = the_pr(gh)
                gh.command(text)
                d._settle_pr_reviewers(change)
                (record,) = implementer_records(gh)
                self.assertEqual(record['outcome'], 'refused')
                self.assertIn(words, record['refusal'])
                self.assertIsNone(record['replaced_profile'])
                self.assertIn('Cambio dell\'implementer di questa PR rifiutato',
                              gh.comments[-1][1])
                self.assertEqual(d._pr_implementer(change), CLAUDE_IMPL)

    def test_the_implementer_may_not_be_the_readiness_check(self):
        cfg = dataclasses.replace(CFG, preflight=CODEX)
        gh = PRGH()
        d = make(gh, cfg)
        change = the_pr(gh, cfg)
        gh.command('/devloop agent implementer codex')
        d._settle_pr_reviewers(change)
        (record,) = implementer_records(gh)
        self.assertEqual(record['outcome'], 'refused')
        self.assertIn('controllo di prontezza', record['refusal'])

    def test_a_set_of_reviewers_chosen_for_the_pr_left_without_enough_refuses_it(self):
        # The PR's set is codex alone: with codex among the authors it is not enough.
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        gh.command('/devloop agent reviewers codex')
        d._settle_pr_reviewers(change)
        gh.command('/devloop agent implementer codex')
        d._settle_pr_reviewers(change)
        record = implementer_records(gh)[-1]
        self.assertEqual(record['outcome'], 'refused')
        self.assertIn('con `codex-implementer` fra gli autori del codice', record['refusal'])
        # Without a set of its own the change holds, and the answer says what the round lacks.
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        passages(gh, d, change, 'codex', 'agy')
        last = implementer_records(gh)[-1]
        self.assertEqual((last['outcome'], last['key']), ('chosen', AGY_IMPL))
        self.assertIn('il prossimo round di questa PR non avrebbe reviewer', last['note'])
        self.assertIn('va all\'operatore', gh.comments[-1][1])

    def test_status_shows_the_implementer_in_effect(self):
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        passages(gh, d, change, 'codex')
        line = pr_choice_line(CFG, change, [])
        self.assertIn('implementer codex-implementer, source command, scope only #100, in place '
                      'of the marker\'s claude-implementer (1 change)', line)

    def test_the_record_round_trips(self):
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_pr_reviewers(change)
        body = gh.comments[-1][1]
        record = markdown.read_marker(body, 'agent-choice')
        self.assertTrue(ac.valid_pr(record))
        self.assertFalse(ac.valid(record))
        broken = dict(record, replaced='')
        self.assertIsNone(markdown.read_marker(markdown.render_pr_implementer_choice(
            broken, CODEX_IMPL), 'agent-choice'))
        # On an issue the records of a PR are never the choice of its implementer.
        self.assertEqual(d._choice_records([{'author': {'login': DISPATCHER}, 'body': body}]),
                         [])


class RunningTurnTests(unittest.TestCase):
    def test_a_command_during_a_running_turn_holds_from_the_next_one(self):
        # Acceptance: a fix runs on the PR; the command written meanwhile is answered at the next
        # tick after it, and the next fix is the new agent's.
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        snap = Snapshot(prs=[change], working_issues=[], ready_issues=[])
        d._reviewer_choices(snap)
        gh.command('/devloop agent implementer codex')
        d._choice_prs = {100}  # the command, found by ``_agent_choices``
        d._reviewer_choices(snap, busy={100})
        self.assertEqual(gh.records(), [])
        self.assertEqual(d._pr_implementer(change), CLAUDE_IMPL)
        # The turn ends: the next tick answers it.
        d._reviewer_choices(snap)
        self.assertEqual(implementer_records(gh)[-1]['key'], CODEX_IMPL)
        self.assertEqual(d._pr_implementer(change), CODEX_IMPL)


class FixTests(unittest.TestCase):
    def changed(self, kind='codex'):
        gh = PRGH()
        runner = FakeRunner(fixed())
        d = make(gh, runner=runner)
        change = the_pr(gh)
        gh.command(f'/devloop agent implementer {kind}')
        d._settle_pr_reviewers(change)
        change.labels = {'agent:changes'}
        change.reviews = [norm(raw_review('request_changes', [finding()]))]
        return gh, d, runner, change

    def test_the_next_fix_is_the_new_agents(self):
        # Acceptance: the fix after the change is made by the new agent, and its record is read
        # back as the PR's, written with the identity of the new implementer.
        gh, d, runner, change = self.changed()
        d._do_fix(change)
        self.assertEqual([call[0] for call in runner.calls], [CODEX_IMPL])
        self.assertEqual(gh.labels[100], {'agent:review'})
        body = next(b for _, b in gh.comments if markdown.read_marker(b, 'fix'))
        fix = markdown.read_marker(body, 'fix')
        self.assertEqual(fix['profile']['kind'], 'codex')
        # Read back as a fix of the PR when the new implementer signs with another identity
        # than the marker's (a key of before, with its agent's app), only after the change.
        comments = [{'author': {'login': DISPATCHER}, 'body': b}
                    for _, b in gh.comments if markdown.read_marker(b, 'agent-choice')]
        written = comments + [{'author': {'login': 'codex-app[bot]'}, 'body': body}]
        logins = {CLAUDE_IMPL: 'claude-app[bot]', CODEX_IMPL: 'codex-app[bot]',
                  'dispatcher': DISPATCHER}
        with mock.patch.object(Dispatcher, '_app_login', side_effect=logins.get):
            self.assertEqual(len(d._markers(change, written, 'fix')), 1)
            self.assertEqual(d._markers(change, written[-1:], 'fix'), [])

    def test_a_sync_is_the_new_agents_too(self):
        gh, d, runner, change = self.changed()
        change.merge_state = 'conflict'
        d.runner = FakeRunner(agents.AgentError('stop once the sync turn started'))
        try:
            d._do_sync(change)
        except agents.AgentError:
            pass
        self.assertEqual([call[:3] for call in d.runner.calls], [(CODEX_IMPL, 'write', 'sync')])

    def test_the_constraints_are_checked_again_at_its_use(self):
        # The readiness check becomes codex after the change: the fix goes to the operator.
        gh, d, runner, change = self.changed()
        d.cfg = dataclasses.replace(CFG, preflight=CODEX)
        d._do_fix(change)
        self.assertEqual(runner.calls, [])
        self.assertIn('agent:needs-operator', gh.labels[100])
        self.assertIn('scelto con `/devloop agent implementer`', gh.comments[-1][1])


class IndependenceTests(unittest.TestCase):
    """After claude → codex → agy, none of the three reviews the PR (acceptance)."""

    def passed(self, cfg=CFG, level2=False):
        gh = PRGH()
        if level2:
            gh.level_labelers = [TRUSTED]  # reviews:2 of a trusted user
        runner = FakeRunner(raw_review('approve'))
        d = make(gh, cfg, runner)
        change = the_pr(gh, cfg)
        passages(gh, d, change, 'codex', 'agy')
        self.assertEqual([r['key'] for r in implementer_records(gh)], [CODEX_IMPL, AGY_IMPL])
        return gh, d, runner, change

    def test_in_the_selection(self):
        for cfg, level in ((CFG, 1), (CFG, 2), (QUORUM, 1), (QUORUM, 2)):
            with self.subTest(quorum=cfg is QUORUM, level=level):
                gh, d, runner, change = self.passed(cfg, level == 2)
                self.assertEqual(d._select(change, level, fresh=True)[0], [])
                # Only codex's profile, in the record of the change, keeps codex out.
                kept = d._implementer_agents(change)
                self.assertIn(change.implementer_records[-1]['replaced_profile'], kept)

    def test_before_the_change_to_agy_the_other_agent_reviews(self):
        # claude → codex: at level 1 agy reviews, never codex nor claude.
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        passages(gh, d, change, 'codex')
        self.assertEqual(d._select(change, 1, fresh=True), ([AGY], ''))

    def test_in_every_model_of_the_review_turn(self):
        # A round that would still name codex-reviewer (a choice of before, say): the review
        # turn runs no model of it, at either level and with or without provider_quorum.
        for cfg, level in ((CFG, 1), (CFG, 2), (QUORUM, 1)):
            with self.subTest(quorum=cfg is QUORUM, level=level):
                gh, d, runner, change = self.passed(cfg, level == 2)
                reviewers = [CODEX] if level == 1 else [CODEX, AGY]
                with mock.patch.object(Dispatcher, '_select', return_value=(reviewers, '')), \
                        self.assertRaises(agents.ModelsUnavailable) as ctx:
                    d._do_review(change)
                self.assertEqual(runner.calls, [])
                self.assertIn('not independent', ctx.exception.tried[-1][1])

    def test_a_record_without_a_profile_is_unverifiable_at_level_1(self):
        gh = PRGH()
        d = make(gh)
        change = the_pr(gh)
        passages(gh, d, change, 'codex')
        change.implementer_records = [dict(change.implementer_records[0],
                                           replaced_profile=None)]
        reviewers, problem = d._select(change, 1, fresh=True)
        self.assertEqual(reviewers, [])
        self.assertEqual(problem, d._merge_texts()('select_unverifiable'))
        # So does a fix without one, at level 1 too.
        change.implementer_records = []
        change.fixes = [{'round': 1, 'head_sha': 'a' * 40, 'responses': []}]
        self.assertEqual(d._select(change, 1, fresh=True),
                         ([], d._merge_texts()('select_unverifiable')))
        change.fixes[0]['profile'] = agent_profile(CFG.agent(CLAUDE_IMPL), IMPL_APP, 'write')
        self.assertEqual(d._select(change, 1, fresh=True), ([CODEX], ''))

    def test_a_change_of_the_configuration_between_two_fixes(self):
        # The gap of before: codex-implementer fixed, then the key of the implementer was
        # configured again; codex, a fixer, never reviews at level 1.
        gh = FakeGH()
        d = make(gh)
        change = the_pr(PRGH())
        change.fixes = [{'round': 1, 'head_sha': 'a' * 40, 'responses': [],
                         'profile': agent_profile(CFG.agent(CODEX_IMPL), 'codex[bot]', 'write')}]
        self.assertEqual(d._select(change, 1, fresh=True), ([AGY], ''))


class ReceiptTests(unittest.TestCase):
    def test_every_implementer_of_the_pr_runs_its_fixes(self):
        from devloop import receipt
        content = {'head': 'h', 'policy': {'head': 'h'}, 'issue': 7, 'request': None,
                   'verifications': {'ci': None},
                   'turns': [{'on': 'pr', 'kind': 'fix', 'agent': CODEX_IMPL, 'started_at': 't'},
                             {'on': 'pr', 'kind': 'review', 'agent': CODEX_IMPL,
                              'started_at': 'u'}]}
        problems = receipt.contradictions(content, implementer=[CLAUDE_IMPL, CODEX_IMPL],
                                          approved_head='h')
        self.assertEqual(len(problems), 1)  # the review by an implementer, not the fix
        self.assertEqual(len(receipt.contradictions(content, implementer=CLAUDE_IMPL,
                                                    approved_head='h')), 1)


if __name__ == '__main__':
    unittest.main()
