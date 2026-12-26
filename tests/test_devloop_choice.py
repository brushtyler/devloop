"""devloop: one function for the constraints of the choice of the agents (ADR 0012, P12-1).

``choice.check`` evaluates every constraint of the table of section 3.7 of ADR 0012 for the
choice of an implementer or for a set of reviewers; the takeover, the selection of the reviewers
and the review turn call it in place of their own checks, with the same outcomes. ``devloop
status`` shows the implementer and the reviewers in effect of each ready issue and each open PR,
with the source of the choice and its scope; a new PR's marker records the source and the scope
of the choice of its implementer, informative only.
"""

import dataclasses
import unittest
from pathlib import Path
from unittest import mock

from devloop import choice, markdown
from devloop.choice import (CANDIDATE, GROUP, IMPLEMENTER, REVIEWERS, TURN, ReviewContext,
                            check, issue_choice_line, pr_choice_line)
from devloop.dispatcher import Dispatcher
from devloop.planning import Snapshot
from devloop.policy import agent_profile
from helpers.devloop_fakes import META, FakeGH
from test_devloop import CFG, FakeRunner, FakeWS, implemented, norm, pr, raw_review, ready
from test_devloop_implementer_app import (CHOICE, CODEX_IMPL, DATA, IMPL_APP, LabeledGH,
                                          RoleIdentities, choice_record, migrated, parse)
from test_devloop_reviewer_provider import QUORUM, quorum_data
from test_devloop_reviewer_provider import parse as parse_quorum

OPUS = CHOICE.agent('claude-implementer')
GPT = CHOICE.agent('codex-implementer')


def profile_of(cfg):
    """The profile of a reviewer as ``_profile`` gives it: its own app."""
    return lambda key, model: agent_profile(model or cfg.agent(key), f'{key}[bot]', 'review')


def author(cfg, key):
    return agent_profile(cfg.agent(key), IMPL_APP, 'write')


def context(cfg, level=1, stage=GROUP, **over):
    # An implementer known by default: a level 1 choice without one is not verifiable.
    over.setdefault('implementer', (OPUS,))
    return ReviewContext(level=level, profile=profile_of(cfg), stage=stage, **over)


def with_agent(cfg, key, **over):
    return dataclasses.replace(cfg, agents=dict(cfg.agents, **{
        key: dataclasses.replace(cfg.agent(key), **over)}))


class ImplementerTests(unittest.TestCase):
    """The rows of the table for an implementer."""

    def test_a_chosen_implementer_that_meets_every_constraint(self):
        self.assertTrue(check(CHOICE, IMPLEMENTER, 'codex-implementer'))
        self.assertEqual(check(CHOICE, IMPLEMENTER, 'claude-implementer'), choice.HOLDS)

    def test_the_key_serves_the_role(self):
        verdict = check(CHOICE, IMPLEMENTER, 'codex-reviewer')
        self.assertFalse(verdict)
        self.assertEqual((verdict.rule, verdict.key), (choice.ROLE, 'codex-reviewer'))
        self.assertIn('serves only that role', verdict.reason)

    def test_the_agent_is_configured(self):
        verdict = check(CHOICE, IMPLEMENTER, 'agy-implementer')
        self.assertEqual((verdict.rule, verdict.key), (choice.CONFIGURED, 'agy-implementer'))

    def test_not_the_same_agent_as_the_readiness_check(self):
        checker = dict(DATA['agents']['codex'], model='gpt-6.1-check')
        cfg = parse(dict(migrated({'codex-implementer': CODEX_IMPL, 'checker': checker}),
                         preflight='checker'))
        verdict = check(cfg, IMPLEMENTER, 'codex-implementer')
        self.assertEqual(verdict.rule, choice.PREFLIGHT)
        self.assertIn('`checker`', verdict.reason)
        self.assertTrue(check(cfg, IMPLEMENTER, 'claude-implementer'))

    def test_the_takeover_keeps_its_texts(self):
        # The constraints come from ``check``, the texts of the escalation are those of before.
        from devloop.planning import implementer_decision
        events = [('impl:agy', 'brushtyler', 't')]
        key, why, problem, source = implementer_decision(
            CHOICE, [{'name': 'impl:agy'}], events, {'brushtyler'},
            choice_record('agy-implementer'))
        self.assertEqual((key, source), (None, ''))
        self.assertIn('`agy-implementer`, che non è configurato', problem)
        self.assertEqual(implementer_decision(CHOICE, [], [], {'brushtyler'}),
                         ('claude-implementer', 'default', '', 'default'))
        self.assertEqual(implementer_decision(
            CHOICE, [{'name': 'area:ui'}], [('area:ui', 'brushtyler', 't')], {'brushtyler'})[::3],
            ('codex-implementer', 'area'))

    def test_unknown_role(self):
        with self.assertRaises(ValueError):
            check(CHOICE, 'conclave', 'claude')


class ReviewerTests(unittest.TestCase):
    """The rows of the table for a set of reviewers."""

    def test_the_key_serves_the_role(self):
        verdict = check(CHOICE, REVIEWERS, ['claude-implementer'], context(CHOICE))
        self.assertEqual((verdict.rule, verdict.key), (choice.ROLE, 'claude-implementer'))

    def test_the_agent_is_configured(self):
        verdict = check(CHOICE, REVIEWERS, ['nobody'], context(CHOICE))
        self.assertEqual((verdict.rule, verdict.key), (choice.CONFIGURED, 'nobody'))

    def test_no_reviewer_signs_with_a_role_app(self):
        cfg = with_agent(CHOICE, 'codex-reviewer', app='implementer')
        verdict = check(cfg, REVIEWERS, ['codex-reviewer'], context(cfg))
        self.assertEqual((verdict.rule, verdict.key), (choice.ROLE_APP, 'codex-reviewer'))

    def test_level_one_compares_the_implementer_only(self):
        # Level 1 without provider_quorum: the profile of the marker and the agent under the
        # implementer's key, not every author (P12-6 extends it).
        ctx = context(CHOICE, implementer=(OPUS,), authors=[author(CHOICE, 'codex-implementer')])
        self.assertTrue(check(CHOICE, REVIEWERS, ['codex-reviewer'], ctx))
        ctx = context(CHOICE, implementer=(author(CHOICE, 'codex-implementer'),))
        verdict = check(CHOICE, REVIEWERS, ['codex-reviewer'], ctx)
        self.assertEqual(verdict.rule, choice.IMPLEMENTER_AGENT)

    def test_level_two_compares_every_author(self):
        authors = [author(CHOICE, 'claude-implementer'), author(CHOICE, 'codex-implementer')]
        ctx = context(CHOICE, level=2, authors=authors, stage=CANDIDATE)
        verdict = check(CHOICE, REVIEWERS, ['codex-reviewer'], ctx)
        self.assertEqual((verdict.rule, verdict.key), (choice.AUTHOR, 'codex-reviewer'))
        self.assertTrue(check(CHOICE, REVIEWERS, ['agy-reviewer'], ctx))

    def test_level_two_wants_two_distinct_reviewers(self):
        authors = [author(CHOICE, 'claude-implementer')]
        ctx = context(CHOICE, level=2, authors=authors)
        self.assertTrue(check(CHOICE, REVIEWERS, ['codex-reviewer', 'agy-reviewer'], ctx))
        for group in (['codex-reviewer'], ['codex-reviewer', 'codex-reviewer']):
            with self.subTest(group=group):
                self.assertEqual(check(CHOICE, REVIEWERS, group, ctx).rule, choice.COUNT)
        # The same identity: two reviewers that count as one.
        shared = dataclasses.replace(ctx, profile=lambda key, model: agent_profile(
            model or CHOICE.agent(key), 'shared[bot]', 'review'))
        same = with_agent(CHOICE, 'agy-reviewer', kind='codex', model=GPT.model,
                          effort=GPT.effort, review_args=CHOICE.agent('codex-reviewer').review_args)
        verdict = check(same, REVIEWERS, ['codex-reviewer', 'agy-reviewer'], shared)
        self.assertEqual(verdict.rule, choice.DISTINCT)
        # At the turn, distinct from the round's other reviewers too.
        peer = profile_of(CHOICE)('codex-reviewer', None)
        turn = dataclasses.replace(ctx, stage=TURN, peers=(peer,))
        self.assertTrue(check(CHOICE, REVIEWERS, [('agy-reviewer', None)], turn))
        self.assertEqual(check(CHOICE, REVIEWERS, [('codex-reviewer', None)], turn).rule,
                         choice.DISTINCT)

    def test_provider_quorum(self):
        authors = [author(QUORUM, 'claude-implementer')]
        ctx = context(QUORUM, authors=authors)
        # claude-reviewer (Sonnet) is independent of Opus's code, but of its provider.
        self.assertTrue(check(QUORUM, REVIEWERS, ['claude-reviewer'],
                              dataclasses.replace(ctx, stage=CANDIDATE)))
        verdict = check(QUORUM, REVIEWERS, ['claude-reviewer'], ctx)
        self.assertEqual(verdict.rule, choice.PROVIDER_QUORUM)
        self.assertTrue(check(QUORUM, REVIEWERS, ['codex-reviewer'], ctx))
        # At level 2 one reviewer of another provider is enough.
        pair = dataclasses.replace(ctx, level=2)
        self.assertTrue(check(QUORUM, REVIEWERS, ['codex-reviewer', 'claude-reviewer'], pair))
        # At the turn the reviewers not run yet count in the quorum.
        turn = dataclasses.replace(ctx, level=2, stage=TURN,
                                   waiting=(profile_of(QUORUM)('codex-reviewer', None),))
        self.assertTrue(check(QUORUM, REVIEWERS, [('claude-reviewer', None)], turn))
        # A fallback of a reviewer is never of an author's provider.
        on_claude = dataclasses.replace(QUORUM.agent('agy-reviewer'), model='claude-haiku-5',
                                        provider='anthropic', fallback_for='gemini')
        verdict = check(QUORUM, REVIEWERS, [('agy-reviewer', on_claude)], turn)
        self.assertEqual(verdict.rule, choice.FALLBACK_PROVIDER)

    def test_fallback_provider_ban(self):
        cfg = parse_quorum(quorum_data(quorum=False))
        cfg = dataclasses.replace(cfg, review_policy=dataclasses.replace(
            cfg.review_policy, fallback_provider_ban=True))
        authors = [author(cfg, 'claude-implementer')]
        ctx = context(cfg, implementer=(OPUS,), authors=authors, stage=TURN)
        on_claude = dataclasses.replace(cfg.agent('agy-reviewer'), model='claude-haiku-5',
                                        provider='anthropic', fallback_for='gemini')
        verdict = check(cfg, REVIEWERS, [('agy-reviewer', on_claude)], ctx)
        self.assertEqual((verdict.rule, verdict.key),
                         (choice.FALLBACK_PROVIDER_BAN, 'agy-reviewer'))
        # The primary model is left to the other rules.
        self.assertTrue(check(cfg, REVIEWERS, [('agy-reviewer', None)], ctx))
        # Authors not known: no fallback.
        on_gemini = dataclasses.replace(cfg.agent('agy-reviewer'), fallback_for='gemini')
        unknown = dataclasses.replace(ctx, authors=None)
        self.assertEqual(check(cfg, REVIEWERS, [('agy-reviewer', on_gemini)], unknown).rule,
                         choice.FALLBACK_PROVIDER_BAN)
        self.assertTrue(check(cfg, REVIEWERS, [('agy-reviewer', on_gemini)], ctx))


class UnverifiableTests(unittest.TestCase):
    """An independence that cannot be verified: ``check`` refuses it when choosing, with the
    same outcome as the selection, and leaves the review turn the checks of before."""

    def test_level_two_without_the_authors(self):
        ctx = context(CHOICE, level=2, authors=None)
        for stage in (CANDIDATE, GROUP):
            for group in ([], ['codex-reviewer'], ['codex-reviewer', 'agy-reviewer']):
                with self.subTest(stage=stage, group=group):
                    verdict = check(CHOICE, REVIEWERS, group,
                                    dataclasses.replace(ctx, stage=stage))
                    self.assertEqual((verdict.ok, verdict.rule, verdict.key),
                                     (False, choice.UNVERIFIABLE, ''))
                    self.assertIn('cannot be verified', verdict.reason)
        # Before any other constraint: a key of another role is not reached.
        self.assertEqual(check(CHOICE, REVIEWERS, ['claude-implementer'], ctx).rule,
                         choice.UNVERIFIABLE)
        # The review turn keeps the checks of before: the selection verified it.
        turn = dataclasses.replace(ctx, stage=TURN)
        self.assertTrue(check(CHOICE, REVIEWERS, [('agy-reviewer', None)], turn))

    def test_provider_quorum_without_the_authors(self):
        verdict = check(QUORUM, REVIEWERS, ['codex-reviewer'],
                        context(QUORUM, implementer=(), authors=None))
        self.assertEqual(verdict.rule, choice.UNVERIFIABLE)

    def test_level_one_without_the_implementer(self):
        ctx = context(CHOICE, implementer=())
        for stage in (CANDIDATE, GROUP):
            with self.subTest(stage=stage):
                verdict = check(CHOICE, REVIEWERS, ['codex-reviewer'],
                                dataclasses.replace(ctx, stage=stage))
                self.assertEqual((verdict.ok, verdict.rule), (False, choice.UNVERIFIABLE))
        # Level 1 does not read the authors, nor does provider_quorum the implementer.
        self.assertTrue(check(CHOICE, REVIEWERS, ['codex-reviewer'],
                              context(CHOICE, authors=None)))
        self.assertTrue(check(QUORUM, REVIEWERS, ['codex-reviewer'],
                              context(QUORUM, implementer=(),
                                      authors=[author(QUORUM, 'claude-implementer')])))
        self.assertTrue(check(CHOICE, REVIEWERS, [('codex-reviewer', None)],
                              dataclasses.replace(ctx, stage=TURN)))

    def test_the_same_outcome_as_the_selection(self):
        # Level 2, a marker that does not record who wrote the code.
        d = Dispatcher(CFG, FakeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        with mock.patch.object(Dispatcher, '_authors', return_value=None):
            reviewers, problem = d._select(pr(), 2)
            verdict = check(CFG, REVIEWERS, [], d._review_context(pr(), 2, authors=None))
        self.assertEqual(reviewers, [])
        self.assertIn('non è verificabile', problem)
        self.assertEqual(verdict.rule, choice.UNVERIFIABLE)
        # Level 1, neither a profile in the marker nor a configured key of the implementer.
        with mock.patch.object(Dispatcher, '_implementer_agents', return_value=[]):
            reviewers, problem = d._select(pr(), 1)
            verdict = check(CFG, REVIEWERS, ['codex'], d._review_context(pr(), 1))
        self.assertEqual(reviewers, [])
        self.assertEqual(problem, d._merge_texts()('select_unverifiable_one',
                                                   implementer=pr().meta['implementer']))
        self.assertEqual(verdict.rule, choice.UNVERIFIABLE)


class SelectionTests(unittest.TestCase):
    """The selection and the takeover call ``check``: the same outcomes as before."""

    def test_the_selection_calls_check(self):
        d = Dispatcher(CFG, FakeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        with mock.patch('devloop.dispatch_merge.check_choice', wraps=choice.check) as called:
            self.assertEqual(d._select(pr(), 1), (['codex'], ''))
        self.assertIn((CFG, REVIEWERS, ('codex',)),
                      [call.args[:3] for call in called.call_args_list])

    def test_the_takeover_calls_check(self):
        with mock.patch('devloop.planning.check', wraps=choice.check) as called:
            from devloop.planning import implementer_choice
            implementer_choice(CHOICE, [], [], {'brushtyler'})
        called.assert_called_once_with(CHOICE, IMPLEMENTER, 'claude-implementer')

    def test_the_marker_records_source_and_scope(self):
        for labels, record in (([], {'source': 'default', 'scope': 'project'}),
                               (['impl:codex'], {'source': 'label', 'scope': 'issue'}),
                               (['area:ui'], {'source': 'area', 'scope': 'project'})):
            with self.subTest(labels=labels):
                gh = LabeledGH(labels)
                gh.labels[7] = {'agent:ready'}
                d = Dispatcher(CHOICE, gh, FakeWS(), FakeRunner(implemented()),
                               log=lambda m: None, identities=RoleIdentities(gh))
                d._do_implement(7)
                meta = markdown.read_marker(gh.created[0]['body'], 'pr')
                self.assertEqual(meta['implementer_choice'], record)


class StatusTests(unittest.TestCase):
    def test_a_ready_issue(self):
        line = issue_choice_line(CHOICE, 7, 'codex-implementer', '', 'label')
        self.assertEqual(line, 'agents of issue #7: implementer codex-implementer, source '
                               'label, scope only #7; reviewers from the pool codex-reviewer, '
                               'agy-reviewer, source default, scope whole project: each round '
                               'of the PR chooses among them')
        line = issue_choice_line(CHOICE, 7, 'claude-implementer', '', 'default')
        self.assertIn('implementer claude-implementer, source default, scope whole project;',
                      line)
        line = issue_choice_line(CHOICE, 7, 'codex-implementer', '', 'area')
        self.assertIn('implementer codex-implementer, source area, scope whole project;', line)
        line = issue_choice_line(CHOICE, 7, None, 'two labels', '')
        self.assertIn('implementer not determined, to the operator at the takeover: two '
                      'labels;', line)

    def test_an_open_pr(self):
        meta = dict(META, implementer_choice={'source': 'label', 'scope': 'issue'})
        line = pr_choice_line(CFG, dataclasses.replace(pr(), meta=meta), [])
        self.assertEqual(line, 'agents of PR #100 (issue #7): implementer claude, source label, '
                               'scope only #7; reviewers not chosen yet: the first round chooses '
                               'them on the diff of the PR, from the pool codex, agy, source '
                               'default, scope whole project')
        # A PR opened before P12-1: the source is not deduced.
        line = pr_choice_line(CFG, pr(), [norm(raw_review(), round_no=2)])
        self.assertEqual(line, 'agents of PR #100 (issue #7): implementer claude, source not '
                               'available; reviewers codex (level 1, round 2), source default, '
                               'scope whole project')

    def test_status_shows_the_lines(self):
        import devloop.__main__ as cli
        gh = FakeGH()
        d = Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=lambda m: None)
        snap = Snapshot(prs=[pr()], working_issues=[], ready_issues=[ready(9), ready(5)])
        lines = []
        with mock.patch.object(cli, 'build', return_value=(CFG, Path('/state'), d)), \
                mock.patch.object(cli, 'log', lines.append), \
                mock.patch.object(Dispatcher, 'snapshot', return_value=snap):
            cli.main(['status'])
        shown = [line for line in lines if line.startswith('agents of ')]
        self.assertEqual([line.split(':')[0] for line in shown],
                         ['agents of issue #5', 'agents of issue #9',
                          'agents of PR #100 (issue #7)'])
        self.assertIn('implementer claude, source default, scope whole project', shown[0])


if __name__ == '__main__':
    unittest.main()
