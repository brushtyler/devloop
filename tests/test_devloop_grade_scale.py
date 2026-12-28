"""devloop: model and effort by work grade (ADR 0010, sections 5.1, 5.2, 5.5, D-A, D-F, Q10-6).

An agent may declare a scale, ``[agents.<key>.grades.small]`` and ``[agents.<key>.grades.large]``,
off by default: without it the agent works at ``normal``, its configured profile, as before. The
implementer works at the grade of the issue, the fixers and the reviewers at the grade of the PR
(the section 5.3 exceptions of ``devloop/grade.py`` already keep ``small`` away from the PRs that
need a strong review, D-F (b)). The scale of a reviewer enters the version of the policy, and the
profiles of the grade enter the receipt, so a change of grade voids the approvals. The rules of
independence and quorum apply to the grade models at startup and at runtime (D-A (c)).
"""

import dataclasses
import tempfile
import unittest

from devloop import config, grade, markdown, policy, unavailability
from devloop.choice import CANDIDATE, REVIEWERS, ReviewContext, banned_fallback, check
from devloop.config import ConfigError, GradeModel
from devloop.dispatcher import Dispatcher
from helpers import devloop_project
from helpers.devloop_fakes import SHA1, FakeGH
from test_devloop import CFG, IMPL, REV, FakeRunner, FakeWS, finding, fixed, implemented, pr, \
    raw_review
from test_devloop_findings_reviewer import FINDINGS, KEY as FINDINGS_KEY, OPUS, SONNET, \
    change as findings_change, dispatcher as findings_dispatcher, findings_data, level, \
    parse as parse_roles
from test_devloop_grade import GradeGH
from test_devloop_implementer_app import RoleIdentities
from test_devloop_ledger import TreeWS
from test_devloop_preflight import PCFG, checked
from test_devloop_reviewer_provider import NOW, OFF, change, declared, quorum_data

SMALL_DIFF = [{'path': 'x.py', 'links': [], 'added': 3, 'deleted': 0}]
NORMAL_DIFF = [{'path': 'x.py', 'links': [], 'added': 120, 'deleted': 10}]
LARGE_DIFF = [{'path': 'x.py', 'links': [], 'added': 450, 'deleted': 0}]
HAIKU = 'claude-haiku-5-5'
FABLE = 'claude-fable-5-2'


def scaled(data, key, **grades):
    """``data`` with the grade tables ``grades`` (``small=…``, ``large=…``) on agent ``key``."""
    agents = dict(data['agents'])
    agents[key] = dict(agents[key], grades=grades)
    return dict(data, agents=agents)


def refused(test, data, *texts):
    with test.assertRaises(ConfigError) as ctx:
        config.parse_config(data)
    for text in texts:
        test.assertIn(text, str(ctx.exception))


def with_scale(cfg, key, **grades):
    """``cfg`` with agent ``key`` given the scale ``grades`` (``GradeModel`` each), without the
    checks at startup: what the runtime checks see."""
    order = [g for g in config.SCALE_GRADES if g in grades]
    agent = dataclasses.replace(cfg.agent(key), grades=tuple((g, grades[g]) for g in order))
    return dataclasses.replace(cfg, agents=dict(cfg.agents, **{key: agent}))


def lite(agent, suffix, effort='high', **over):
    """A ``GradeModel`` of ``agent``'s kind: its model with ``suffix``."""
    return GradeModel(model=f'{agent.model}-{suffix}', model_label=f'{agent.model_label} {suffix}',
                      effort=effort, **over)


def graded(receipt, name):
    """``receipt`` with the work grade ``name`` in its reasons, as ``_receipt`` records it (ADR
    0010, Q10-5); ``name`` None: a receipt without a grade, as one written before Q10-5."""
    reasons = [r for r in receipt.get('reasons') or ()
               if not (isinstance(r, dict) and r.get('kind') == 'grade')]
    if name is not None:
        reasons.append({'kind': 'grade', 'grade': name, 'source': grade.SOURCE_DIFF,
                        'reasons': []})
    return dict(receipt, reasons=reasons)


class ModelRunner(FakeRunner):
    """A ``FakeRunner`` that keeps the configuration each turn ran with."""

    def __init__(self, *outputs):
        super().__init__(*outputs)
        self.agents = []

    def run(self, agent, mode, prompt, schema_name, workdir, label):
        self.agents.append(agent)
        return super().run(agent, mode, prompt, schema_name, workdir, label)


class ScaleConfigTests(unittest.TestCase):
    """Section 5.1: the scale, off by default, and its constraints at startup."""

    def test_off_by_default_with_the_version_of_before(self):
        cfg = devloop_project.load_by_role()
        for agent in cfg.agents.values():
            self.assertEqual(agent.grades, ())
            for name in grade.GRADES:
                self.assertIs(agent.at_grade(name), agent)
            self.assertEqual(agent.every_model(), agent.chain())
        # No reviewer has a scale: its entry, and so the version, is the one before.
        before = dataclasses.replace(cfg.review_policy, reviewers=tuple(
            r[:9] for r in cfg.review_policy.reviewers))
        self.assertEqual(cfg.review_policy.version(), before.version())
        # The grades of the scale are those of devloop/grade.py, but normal.
        self.assertEqual(set(config.SCALE_GRADES) | {config.NORMAL_GRADE}, set(grade.GRADES))

    def test_the_scale_and_the_profile_of_each_grade(self):
        data = scaled(devloop_project.by_role(), 'agy-reviewer',
                      small={'model': 'gemini-4-hydrogen', 'effort': 'high',
                             'model_label': 'Gemini 4 Hydrogen', 'provider': 'google'})
        data = scaled(data, 'claude-implementer',
                      large={'model': FABLE, 'model_label': 'Claude Fable 5.2', 'effort': 'xhigh'},
                      small={'model': HAIKU, 'model_label': 'Claude Haiku 5.5'})
        cfg = config.parse_config(data)
        agy = cfg.agent('agy-reviewer')
        small = agy.at_grade('small')
        # agy: the name and the level apart compose the id (#763); the fallbacks are the agent's,
        # less the grade's own model.
        self.assertEqual((small.model, small.effort, small.grade, small.provider),
                         ('gemini-4-hydrogen-high', 'high', 'small', 'google'))
        self.assertEqual(small.fallback_models, ())
        self.assertEqual([m.model for m in small.chain()], ['gemini-4-hydrogen-high'])
        # No large table: large is the configured profile, as normal.
        self.assertIs(agy.at_grade('large'), agy)
        self.assertIs(agy.at_grade('normal'), agy)
        impl = cfg.agent('claude-implementer')
        self.assertEqual([name for name, _ in impl.grades], ['small', 'large'])
        self.assertEqual((impl.at_grade('large').model, impl.at_grade('large').effort),
                         (FABLE, 'xhigh'))
        # Without effort a claude grade takes the agent's.
        self.assertEqual(impl.at_grade('small').effort, impl.effort)
        # Every model the implementer may write with.
        self.assertEqual([m.model for m in impl.every_model()],
                         [impl.model, HAIKU, FABLE])
        # The scale of a reviewer enters the version of the policy, an implementer's does not.
        plain = config.parse_config(devloop_project.by_role())
        self.assertNotEqual(cfg.review_policy.version(), plain.review_policy.version())
        only_impl = config.parse_config(scaled(
            devloop_project.by_role(), 'claude-implementer',
            small={'model': HAIKU, 'model_label': 'Claude Haiku 5.5'}))
        self.assertEqual(only_impl.review_policy.version(), plain.review_policy.version())

    def test_the_grade_fallbacks_of_its_own(self):
        cfg = config.parse_config(scaled(
            devloop_project.by_role(), 'agy-reviewer',
            large={'model': 'gemini-4-carbon-xhigh', 'model_label': 'Gemini 4 Carbon',
                   'fallback_models': [{'model': 'gemini-4-neon', 'effort': 'max',
                                        'model_label': 'Gemini 4 Neon'}]}))
        large = cfg.agent('agy-reviewer').at_grade('large')
        self.assertEqual([(m.model, m.effort, m.fallback_for) for m in large.chain()],
                         [('gemini-4-carbon-xhigh', 'xhigh', ''),
                          ('gemini-4-neon-max', 'max', 'gemini-4-carbon-xhigh')])

    def test_the_constraints_of_section_5_1(self):
        data = devloop_project.by_role()
        at = 'agents.agy-reviewer.grades'
        hydrogen = {'model': 'gemini-4-hydrogen', 'model_label': 'Gemini 4 Hydrogen'}
        for grades, texts in (
                ({'normal': dict(hydrogen, effort='high')}, (f'{at}.normal', 'own profile')),
                ({'tiny': dict(hydrogen, effort='high')}, (f'{at}.tiny', 'unknown grade')),
                ({'small': 'gemini'}, (f'{at}.small: expected a table',)),
                ({'small': dict(hydrogen, effort='high', args=[])}, ('unknown keys',)),
                ({'small': {'model': 'gemini-4-hydrogen-high'}}, ("missing 'model_label'",)),
                # small never lowers the effort below high, neither in effort nor in the id.
                ({'small': dict(hydrogen, effort='medium')}, (f'{at}.small.effort',)),
                ({'small': dict(hydrogen, model='gemini-4-hydrogen-low')},
                 (f'{at}.small.effort', "'low'")),
                # agy: a level devloop does not know is not high.
                ({'small': hydrogen}, (f'{at}.small.effort', 'not known')),
                ({'small': dict(hydrogen, model='gemini-4-neon', effort='high')},
                 (f'{at}.small.model', "already the agent's model")),
                ({'large': dict(hydrogen, effort='high', provider='openai')},
                 (f'{at}.large.provider',))):
            with self.subTest(grades=grades):
                refused(self, scaled(data, 'agy-reviewer', **grades), *texts)
        refused(self, dict(data, agents=dict(data['agents'], **{
            'claude-reviewer': dict(data['agents']['claude-reviewer'], grades='small')})),
                'agents.claude-reviewer.grades: expected a table')
        refused(self, scaled(data, 'claude-reviewer',
                             large={'model': FABLE, 'model_label': 'Fable', 'effort': 'low'}),
                'agents.claude-reviewer.grades.large.effort')

    def test_large_may_raise_the_effort_of_the_agent_s_model(self):
        """Section 5.1: ``large`` may raise the effort, also with the agent's own model, for
        claude and codex; with no higher effort, and at ``small``, it is ``normal``."""
        data = devloop_project.by_role()
        for key in ('claude-implementer', 'codex-reviewer'):
            agent = config.parse_config(data).agent(key)
            same = {'model': agent.model, 'model_label': agent.model_label}
            with self.subTest(key=key):
                cfg = config.parse_config(scaled(data, key, large=dict(same, effort='max')))
                large = cfg.agent(key).at_grade('large')
                self.assertEqual((large.model, large.effort, large.grade),
                                 (agent.model, 'max', 'large'))
                at = f'agents.{key}.grades'
                refused(self, scaled(data, key, large=dict(same, effort=agent.effort)),
                        f'{at}.large.model', 'no higher effort')
                refused(self, scaled(data, key, small=dict(same, effort='max')),
                        f'{at}.small.model', "already the agent's model")
        # agy: the level is in the id, a higher one is another id.
        cfg = config.parse_config(scaled(data, 'agy-reviewer', large={
            'model': 'gemini-4-neon', 'model_label': 'Gemini 4 Neon', 'effort': 'max'}))
        self.assertEqual(cfg.agent('agy-reviewer').at_grade('large').model, 'gemini-4-neon-max')
        refused(self, scaled(data, 'agy-reviewer', large={
            'model': 'gemini-4-neon', 'model_label': 'Gemini 4 Neon', 'effort': 'high'}),
                'agents.agy-reviewer.grades.large.model', 'no higher effort')

    def test_the_providers_of_the_grade_fallbacks_enter_the_version(self):
        """The provider of a grade's fallback, which the reviewer rules read, enters the
        version of the policy and so the receipt."""
        def built(provider):
            grades = {'small': {'model': 'gemini-4-hydrogen', 'effort': 'high',
                                'model_label': 'Gemini 4 Hydrogen', 'provider': 'google',
                                'fallback_models': [{'model': 'custom-review-model',
                                                     'effort': 'high', 'model_label': 'Custom',
                                                     'provider': provider}]}}
            return config.parse_config(quorum_data(
                {'agy-reviewer': dict(declared('agy', app='agy'), grades=grades)}))
        google, openai = built('google'), built('openai')
        self.assertNotEqual(google.review_policy.version(), openai.review_policy.version())
        receipts = []
        for cfg in (google, openai):
            ws = FakeWS(head=SHA1)
            ws.diff = SMALL_DIFF
            receipts.append(Dispatcher(cfg, GradeGH(), ws, FakeRunner(),
                                       log=lambda m: None)._receipt(pr(head=SHA1)))
        self.assertIn('policy', policy.differences(*receipts))

    def test_the_overlay_sets_a_scale(self):
        small = {'model': 'gemini-4-hydrogen', 'model_label': 'Gemini 4 Hydrogen',
                 'effort': 'high'}
        raw = config.apply_overlay(devloop_project.by_role(), {
            'agents': {'agy-reviewer': {'grades': {'small': small}}}})
        cfg = config.parse_config(raw)
        self.assertEqual(cfg.agent('agy-reviewer').at_grade('small').model,
                         'gemini-4-hydrogen-high')
        with self.assertRaises(ConfigError) as ctx:
            config.apply_overlay(devloop_project.by_role(), {
                'agents': {'agy-reviewer': {'grades': {'small': dict(small, speed=1)}}}})
        self.assertIn('agents.agy-reviewer.grades.small.speed', str(ctx.exception))

    def test_the_provider_of_each_grade_model_with_the_reviewer_rules(self):
        grades = {'small': {'model': 'gemini-4-hydrogen', 'effort': 'high',
                            'model_label': 'Gemini 4 Hydrogen'}}
        data = quorum_data({'agy-reviewer': dict(declared('agy', app='agy'), grades=grades)})
        refused(self, data, 'agents.agy-reviewer.grades.small.provider: required with '
                            'review_policy.provider_quorum')
        grades['small']['provider'] = 'google'
        data = quorum_data({'agy-reviewer': dict(declared('agy', app='agy'), grades=grades)})
        self.assertEqual(config.parse_config(data).agent('agy-reviewer').at_grade('small')
                         .provider, 'google')

    def test_the_ban_refuses_a_reviewer_grade_of_the_provider_of_an_implementer(self):
        # ADR 0005, P5-6, with the grade models as the fallbacks (ADR 0010, section 1).
        grades = {'small': {'model': HAIKU, 'model_label': 'Claude Haiku 5.5', 'effort': 'high',
                            'provider': 'anthropic'}}
        data = quorum_data({'agy-reviewer': dict(declared('agy', app='agy'), grades=grades)},
                           quorum=False)
        data['review_policy'] = dict(data['review_policy'], fallback_provider_ban=True)
        refused(self, data, 'agents.agy-reviewer.grades.small.provider', "'anthropic'",
                'fallback_provider_ban')

    def test_independence_at_startup(self):
        """D-A (c), the check at startup: a model of a scale shared by a reviewer and an agent
        that may implement stops devloop."""
        data = devloop_project.by_role()
        sonnet = {'model': 'claude-sonnet-5-5', 'model_label': 'Claude Sonnet 5.5'}
        opus = {'model': 'claude-opus-5-5', 'model_label': 'Claude Opus 5.5'}
        # The example of the ADR: claude-implementer with Sonnet at small, claude-reviewer with
        # Sonnet at normal.
        refused(self, scaled(data, 'claude-implementer', small=sonnet),
                'agents.claude-implementer.grades.small.model', "'claude-sonnet-5-5'",
                'claude-reviewer', 'D-A')
        # A reviewer whose large is the implementer's model.
        refused(self, scaled(data, 'claude-reviewer', large=opus),
                'agents.claude-reviewer.grades.large.model', "'claude-opus-5-5'",
                'claude-implementer', 'D-A')
        # Two scales that meet.
        both = scaled(scaled(data, 'claude-implementer', small={**sonnet, 'model': HAIKU}),
                      'claude-reviewer', small={**sonnet, 'model': HAIKU})
        refused(self, both, f"'{HAIKU}'", 'D-A')
        # A reviewer of agy with a model of the implementer's scale.
        agy = scaled(scaled(data, 'claude-implementer', small={**sonnet, 'model': HAIKU}),
                     'agy-reviewer', small={'model': HAIKU, 'model_label': 'Haiku on agy',
                                            'effort': 'high'})
        refused(self, agy, f"'{HAIKU}'", 'agy-reviewer', 'D-A')
        # The findings-only reviewer, outside the pool, is checked as the pool.
        findings = scaled(data, 'claude-reviewer', large=opus)
        findings['roles'] = dict(findings['roles'],
                                 reviewers=['codex-reviewer', 'agy-reviewer'])
        findings['review_policy'] = dict(findings['review_policy'],
                                         findings_reviewer='claude-reviewer')
        refused(self, findings, 'agents.claude-reviewer.grades.large.model', 'D-A')
        findings['review_policy'] = dict(findings['review_policy'], findings_reviewer='')
        self.assertTrue(config.parse_config(findings))
        # A grade's model that is already one of the reviewer's fallbacks is a model of the
        # scale: at small claude-reviewer reviews with Opus, the implementer's model.
        fallback = dict(data, agents=dict(data['agents'], **{'claude-reviewer': dict(
            data['agents']['claude-reviewer'],
            fallback_models=[dict(opus, effort='high')])}))
        self.assertTrue(config.parse_config(fallback))
        refused(self, scaled(fallback, 'claude-reviewer', small=opus),
                'agents.claude-reviewer.grades.small.model', "'claude-opus-5-5'",
                'claude-implementer', 'D-A')
        # The fallbacks a grade takes from the agent keep their place: checked per PR, as
        # before.
        self.assertTrue(config.parse_config(scaled(fallback, 'claude-reviewer',
                                                   large={**sonnet, 'model': FABLE})))
        # Different models at every grade: devloop starts.
        ok = scaled(scaled(data, 'claude-implementer', small={**sonnet, 'model': HAIKU}),
                    'claude-reviewer', large={**sonnet, 'model': FABLE})
        self.assertTrue(config.parse_config(ok))


class GradeProfileTests(unittest.TestCase):
    """Section 5.2, D-F: the profile each role works with, and its traceability."""

    def test_the_implementer_works_at_the_grade_of_the_issue(self):
        gh = GradeGH()
        gh.labels[7] = {'agent:ready'}
        gh.issue_authors[7] = 'brushtyler'
        gh.issue_labeled[7] = [('agent:ready', 'brushtyler', '2026-12-01T10:00:00Z')]
        Dispatcher(PCFG, gh, FakeWS(), FakeRunner(checked(ready=True, grade='small',
                                                          grade_reason='doc fix')),
                   log=lambda m: None)._do_preflight(7)
        small = lite(PCFG.agent(IMPL), 'lite', effort='xhigh')
        cfg = with_scale(PCFG, IMPL, small=small)
        runner = ModelRunner(implemented())
        Dispatcher(cfg, gh, TreeWS(), runner, log=lambda m: None)._do_implement(7)
        (used,) = runner.agents
        self.assertEqual((used.key, used.model, used.effort, used.grade),
                         (IMPL, small.model, 'xhigh', 'small'))
        # Traceable: the PR marker records the profile of the grade with the grade.
        meta = markdown.read_marker(gh.created[0]['body'], 'pr')
        self.assertEqual((meta['profile']['model'], meta['profile']['effort']),
                         (small.model, 'xhigh'))
        self.assertEqual(meta['grade']['grade'], 'small')

    def test_without_a_scale_the_configured_profile_whatever_the_grade(self):
        gh = GradeGH()
        ws = FakeWS(head=SHA1)
        ws.diff = SMALL_DIFF
        runner = ModelRunner(raw_review('approve'))
        gh.labels[100] = {'agent:review'}
        Dispatcher(CFG, gh, ws, runner, log=lambda m: None)._do_review(pr(head=SHA1))
        (used,) = runner.agents
        self.assertIs(used, CFG.agent(REV))
        review = next(m for _, b in gh.comments if (m := markdown.read_marker(b, 'review')))
        self.assertEqual(grade.receipt_grade(review['receipt'])['grade'], 'small')
        self.assertEqual(review['receipt']['profiles'][0]['model'],
                         policy.model_name(used.kind, CFG.agent(REV).model))

    def test_the_reviewer_works_at_the_grade_of_the_pr_and_the_receipt_binds_it(self):
        agent = CFG.agent(REV)
        small, large = lite(agent, 'lite'), lite(agent, 'pro', effort='max')
        cfg = with_scale(CFG, REV, small=small, large=large)
        for diff, expected in ((SMALL_DIFF, small), (NORMAL_DIFF, agent), (LARGE_DIFF, large)):
            with self.subTest(grade=expected.model):
                gh = GradeGH()
                ws = FakeWS(head=SHA1)
                ws.diff = diff
                runner = ModelRunner(raw_review('approve'))
                gh.labels[100] = {'agent:review'}
                Dispatcher(cfg, gh, ws, runner, log=lambda m: None)._do_review(pr(head=SHA1))
                (used,) = runner.agents
                self.assertEqual((used.model, used.effort), (expected.model, expected.effort))
                review = next(m for _, b in gh.comments
                              if (m := markdown.read_marker(b, 'review')))
                # Traceable: the review's profile and the receipt's are those of the grade.
                self.assertEqual(review['profile']['model'], expected.model)
                self.assertEqual(review['receipt']['profiles'][0]['model'], expected.model)
                self.assertEqual(review['receipt']['profiles'][0]['effort'], expected.effort)

    def test_a_rise_of_the_grade_voids_the_approvals(self):
        agent = CFG.agent(REV)
        cfg = with_scale(CFG, REV, small=lite(agent, 'lite'))
        gh = GradeGH()
        ws = FakeWS(head=SHA1)
        ws.diff = SMALL_DIFF
        d = Dispatcher(cfg, gh, ws, FakeRunner(), log=lambda m: None)
        before = d._receipt(pr(head=SHA1))
        ws.diff = NORMAL_DIFF
        after = d._receipt(pr(head=SHA1))
        self.assertEqual(policy.differences(before, after), ['profiles'])

    def test_the_fixer_works_at_the_grade_of_the_pr(self):
        agent = CFG.agent(IMPL)
        large = lite(agent, 'pro', effort='max')
        cfg = with_scale(CFG, IMPL, large=large)
        gh = GradeGH()
        ws = TreeWS(head=SHA1)
        ws.diff = LARGE_DIFF
        gh.labels[100] = {'agent:review'}
        Dispatcher(cfg, gh, ws, FakeRunner(raw_review('request_changes', [finding()])),
                   log=lambda m: None)._do_review(pr(head=SHA1))
        review = next(m for _, b in gh.comments if (m := markdown.read_marker(b, 'review')))
        runner = ModelRunner(fixed())
        gh.labels[100] = {'agent:changes'}
        Dispatcher(cfg, gh, ws, runner, log=lambda m: None)._do_fix(
            pr(head=SHA1, labels={'agent:changes'}, reviews=[review]))
        (used,) = runner.agents
        self.assertEqual((used.model, used.effort, used.grade), (large.model, 'max', 'large'))
        fix = next(m for _, b in reversed(gh.comments) if (m := markdown.read_marker(b, 'fix')))
        self.assertEqual((fix['profile']['model'], fix['grade']['grade']),
                         (large.model, 'large'))


class RuntimeIndependenceTests(unittest.TestCase):
    """D-A (c), the check at runtime: the rules apply to the effective profiles of the grade."""

    def test_the_authors_include_every_grade_model_of_the_implementer(self):
        small = lite(CFG.agent(IMPL), 'lite')
        cfg = with_scale(CFG, IMPL, small=small)
        d = Dispatcher(cfg, GradeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        target = pr()
        target.meta = dict(target.meta, profile=d._profile(IMPL, 'write'))
        self.assertIn(small.model, [p['model'] for p in d._authors(target)])
        # Profiles of the records and configurations of the agent, read with ``same_agent``.
        self.assertIn(small.model, [config._field(m, 'model')
                                    for m in d._implementer_agents(target)])

    def test_a_reviewer_grade_model_of_an_author_is_refused(self):
        author = CFG.agent(IMPL)
        # The reviewer's small model is the implementer's model: the startup check refuses it,
        # the runtime check too, when the configuration is built without it.
        clash = GradeModel(model=author.model, model_label='clash', effort=author.effort)
        cfg = with_scale(CFG, REV, small=clash)
        d = Dispatcher(cfg, GradeGH(), FakeWS(), FakeRunner(), log=lambda m: None)
        # The implementer signs with an identity of its own.
        authors = [dict(d._profile(IMPL, 'write'), identity='impl[bot]')]
        for name, ok in (('', True), ('normal', True), ('small', False)):
            with self.subTest(grade=name):
                context = ReviewContext(
                    level=2, stage=CANDIDATE, authors=authors, grade=name,
                    profile=lambda key, model, g=name: d._profile(key, 'review', model, grade=g))
                self.assertEqual(bool(check(cfg, REVIEWERS, [REV], context)), ok)

    def test_the_quorum_reads_the_profile_of_the_grade(self):
        cfg = config.parse_config(quorum_data())
        reviewer = cfg.agent('codex-reviewer')
        # codex-reviewer reviews at small with a Claude model (bypassing the startup check): it
        # is no longer of a provider other than the author's, and alone it holds no quorum.
        claude = GradeModel(model='claude-haiku-5-5', model_label='Haiku', effort='high',
                            provider='anthropic')
        cfg = with_scale(cfg, 'codex-reviewer', small=claude)
        author = {'identity': 'impl[bot]', 'kind': 'claude', 'model': 'claude-opus-5-5',
                  'effort': 'high', 'args': [], 'provider': 'anthropic'}

        def context(name):
            return ReviewContext(level=1, authors=[author], grade=name, profile=lambda key, m: (
                policy.agent_profile(m or cfg.agent(key).at_grade(name), f'{key}[bot]',
                                     'review')))
        self.assertTrue(check(cfg, REVIEWERS, ['codex-reviewer'], context('')))
        verdict = check(cfg, REVIEWERS, ['codex-reviewer'], context('small'))
        self.assertFalse(verdict)
        self.assertEqual(verdict.key, 'codex-reviewer')
        self.assertEqual(reviewer.at_grade('normal'), reviewer)

    def test_a_grade_model_of_another_provider_is_a_fallback_for_the_ban(self):
        cfg = config.parse_config(quorum_data(quorum=False))
        cfg = dataclasses.replace(cfg, review_policy=dataclasses.replace(
            cfg.review_policy, fallback_provider_ban=True))
        agy = cfg.agent('agy-reviewer')
        other = GradeModel(model=HAIKU, model_label='Haiku', effort='high', provider='anthropic')
        same = GradeModel(model='gemini-4-hydrogen-high', model_label='Hydrogen', effort='high',
                          provider='google')
        cfg = with_scale(cfg, 'agy-reviewer', small=other, large=same)
        author = {'identity': 'impl[bot]', 'kind': 'claude', 'model': 'claude-opus-5-5',
                  'effort': 'high', 'args': [], 'provider': 'anthropic'}
        agents = cfg.agents
        self.assertTrue(config.stands_in(agents['agy-reviewer'].at_grade('small'), agents))
        self.assertFalse(config.stands_in(agents['agy-reviewer'].at_grade('large'), agents))
        self.assertFalse(config.stands_in(agy, agents))

        def banned(name):
            model = cfg.agent('agy-reviewer').at_grade(name)
            return banned_fallback(cfg, model, lambda: policy.agent_profile(model, None, 'review'),
                                   [author])
        self.assertTrue(banned('small'))
        self.assertFalse(banned('large'))


class OmittedValuesTests(unittest.TestCase):
    """#1150: how ``provider`` and ``quota_group`` omitted in a table of the scale resolve, and
    the approved boundaries of independence (D-A) and of the fallbacks (P5-6) at startup, with
    the profiles of a grade and the ordinary ones apart."""

    def test_an_omitted_provider_and_quota_group_are_never_the_agent_s(self):
        data = devloop_project.by_role()
        agy = dict(data['agents']['agy-reviewer'], quota_group='agy-account-b', grades={
            'small': {'model': HAIKU, 'model_label': 'Claude Haiku on agy', 'effort': 'high'},
            'large': {'model': 'gemini-4-carbon', 'model_label': 'Gemini 4 Carbon',
                      'effort': 'xhigh'}})
        codex = dict(data['agents']['codex-reviewer'],
                     grades={'small': {'model': 'o9-mystery', 'model_label': 'Mystery'}})
        cfg = config.parse_config(dict(data, agents=dict(
            data['agents'], **{'agy-reviewer': agy, 'codex-reviewer': codex})))
        agent = cfg.agent('agy-reviewer')
        self.assertEqual((config.provider_of(agent), config.quota_group_of(agent)),
                         ('google', 'agy-account-b'))
        small, large = agent.at_grade('small'), agent.at_grade('large')
        # Omitted: empty in the profile of the grade, never the agent's declared values.
        self.assertEqual([(m.provider, m.quota_group) for m in (small, large)], [('', '')] * 2)
        # Read from the grade's model: the prefix of its name and the default groups of agy.
        self.assertEqual((config.provider_of(small), config.quota_group_of(small)),
                         ('anthropic', 'agy-claude-gpt'))
        self.assertEqual((config.provider_of(large), config.quota_group_of(large)),
                         ('google', 'agy-gemini'))
        # The fallbacks a grade takes from the agent keep their own, as in the agent's chain.
        self.assertEqual([(m.model, config.provider_of(m), config.quota_group_of(m))
                          for m in large.chain()[1:]],
                         [('gemini-4-hydrogen-high', 'google', 'agy-gemini')])
        # The profile records the grade's provider as declared, none, and the rules read it from
        # the prefix of the model, as of the agent's.
        profile = policy.agent_profile(small, None, 'review')
        self.assertNotIn('provider', profile)
        self.assertEqual(config.provider_of(profile), 'anthropic')
        # A model of no known prefix: provider unknown, the default group of its CLI (codex);
        # for the rules of the fallbacks it takes the place of the configured model.
        mystery = cfg.agent('codex-reviewer').at_grade('small')
        self.assertEqual((mystery.effort, config.provider_of(mystery),
                          config.quota_group_of(mystery)),
                         (cfg.agent('codex-reviewer').effort, '', 'codex'))
        self.assertTrue(config.stands_in(mystery, cfg.agents))
        self.assertTrue(config.stands_in(small, cfg.agents))
        self.assertFalse(config.stands_in(large, cfg.agents))

    def test_independence_at_startup_with_grade_and_ordinary_profiles(self):
        """D-A (c): a name shared by a model of a grade and any model of the other side stops
        devloop; one shared only by ordinary profiles, the agent's fallbacks a grade inherits
        included, is checked per PR, as before."""
        data = devloop_project.by_role()
        haiku = {'model': HAIKU, 'model_label': 'Claude Haiku 5.5', 'effort': 'high'}
        sonnet = {'model': 'claude-sonnet-5-5', 'model_label': 'Claude Sonnet 5.5',
                  'effort': 'high'}
        fable = {'model': FABLE, 'model_label': 'Claude Fable 5.2', 'effort': 'xhigh'}

        def implementer_with(**table):
            return dict(data, agents=dict(data['agents'], **{'claude-implementer': dict(
                data['agents']['claude-implementer'], **table)}))
        # A reviewer's grade model that is an ordinary fallback of the implementer.
        refused(self, scaled(implementer_with(fallback_models=[haiku]), 'claude-reviewer',
                             large=dict(haiku, effort='xhigh')),
                'agents.claude-reviewer.grades.large.model', f"'{HAIKU}'", 'D-A')
        # The implementer's ordinary fallback is the reviewer's ordinary model: with a scale on
        # the implementer it still keeps its place, and devloop starts.
        ordinary = scaled(implementer_with(fallback_models=[sonnet]), 'claude-implementer',
                          large=fable)
        cfg = config.parse_config(ordinary)
        self.assertIn('claude-sonnet-5-5', [m.model for m in
                                            cfg.agent('claude-implementer').at_grade('large')
                                            .chain()])
        # The same model as a fallback of the grade's own is a model of the scale.
        refused(self, scaled(data, 'claude-implementer',
                             large=dict(fable, fallback_models=[sonnet])),
                'agents.claude-implementer.grades.large.model', "'claude-sonnet-5-5'",
                'claude-reviewer', 'D-A')
        # agy: the name counts, whatever the level of the id.
        refused(self, scaled(data, 'agy-reviewer', large={
            'model': 'claude-opus-5-5', 'model_label': 'Opus on agy', 'effort': 'max'}),
                'agents.agy-reviewer.grades.large.model', "'claude-opus-5-5'",
                'claude-implementer', 'D-A')

    def test_the_ban_at_startup_with_grade_and_ordinary_profiles(self):
        """P5-6 with the scales (ADR 0010, section 1): a grade model of a reviewer of its own
        model's provider is the reviewer itself, never a fallback; a grade model of an agent
        that may implement counts as its model."""
        def banned(agents):
            data = quorum_data(agents, quorum=False)
            data['review_policy'] = dict(data['review_policy'], fallback_provider_ban=True)
            return data
        # claude-reviewer at large with Fable, of anthropic as Sonnet and as the implementer.
        fable = {'model': FABLE, 'model_label': 'Claude Fable 5.2', 'effort': 'xhigh',
                 'provider': 'anthropic'}
        self.assertTrue(config.parse_config(banned({'claude-reviewer': dict(declared(
            'claude', app='claude', model='claude-sonnet-5-5', model_label='Claude Sonnet 5.5'),
            grades={'large': fable})})))
        # agy-reviewer falls back on GPT, of openai: no agent that may implement is of openai,
        # until agy-implementer works with GPT at small.
        reviewer = declared('agy', app='agy')
        reviewer['fallback_models'] = reviewer['fallback_models'] + [
            {'model': 'gpt-6-mini-high', 'model_label': 'GPT 6 mini', 'provider': 'openai'}]
        implementer = declared('agy', app='implementer')
        agents = {'agy-reviewer': reviewer, 'agy-implementer': implementer}
        self.assertTrue(config.parse_config(banned(agents)))
        gpt = {'model': 'gpt-6-high', 'model_label': 'GPT 6', 'provider': 'openai'}
        refused(self, banned(dict(agents, **{'agy-implementer': dict(implementer,
                                                                     grades={'small': gpt})})),
                'agents.agy-reviewer.fallback_models[1].provider', "'openai'",
                "'agy-implementer'", 'fallback_provider_ban')


class GradeRuntimePathTests(unittest.TestCase):
    """#1150: the paths of a round at a grade other than ``normal`` (ADR 0010, Q10-6): the
    recomputed receipt of a new round, the availability of a reviewer, the findings-only
    reviewer, and a receipt without a grade, which keeps the configured profiles."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.memory = unavailability.Memory(tmp.name, clock=lambda: NOW)
        # agy-reviewer reviews at small with GPT: another quota group than its Gemini chain,
        # and independent of claude-implementer, by kind, model and provider.
        self.gpt = GradeModel(model='gpt-6-high', model_label='GPT 6 on agy', effort='high',
                              provider='openai')
        self.cfg = with_scale(OFF, 'agy-reviewer', small=self.gpt)

    def make(self, cfg=None):
        gh = FakeGH()
        self.logs = []
        return Dispatcher(cfg or self.cfg, gh, FakeWS(), FakeRunner(), log=self.logs.append,
                          identities=RoleIdentities(gh), memory=self.memory)

    def test_the_availability_of_a_reviewer_at_the_grade(self):
        self.memory.record_group('agy-gemini', 'quota', NOW + 3600)
        d = self.make()
        # Without a grade (a receipt without one), at normal and at a grade without a table:
        # the configured chain, every model of agy-gemini.
        for name in (None, 'normal', 'large'):
            with self.subTest(grade=name):
                self.assertTrue(d._unavailable_reviewer('agy-reviewer', grade=name))
        # At small its turn would run GPT, of agy-claude-gpt.
        self.assertFalse(d._unavailable_reviewer('agy-reviewer', grade='small'))
        made = change(self.cfg, reviewer='agy-reviewer')
        self.assertEqual(d._select(made, 1, fresh=True), (['codex-reviewer'], ''))
        self.assertEqual(d._select(made, 1, fresh=True, grade='small'), (['agy-reviewer'], ''))
        # The other way round: only the group of the grade is exhausted.
        self.memory.forget_group('agy-gemini')
        self.memory.record_group('agy-claude-gpt', 'quota', NOW + 3600)
        self.assertFalse(d._unavailable_reviewer('agy-reviewer'))
        self.assertTrue(d._unavailable_reviewer('agy-reviewer', grade='small'))
        self.assertEqual(d._select(made, 1, fresh=True, grade='small'),
                         (['codex-reviewer'], ''))

    def test_the_receipt_of_a_new_round_at_the_grade(self):
        self.memory.record_group('agy-gemini', 'quota', NOW + 3600)
        d = self.make()
        made = change(self.cfg, reviewer='agy-reviewer')
        base = dict(d._receipt(made), level=1)
        # The round before was codex's; the new round at small chooses agy again, with the
        # profile of the grade, and keeps the grade of the receipt.
        before = graded(dict(base, reviewers=['codex-reviewer'],
                             profiles=[d._profile('codex-reviewer', 'review', grade='small')]),
                        'small')
        fresh = d._fresh_receipt(made, before)
        self.assertEqual(fresh['reviewers'], ['agy-reviewer'])
        self.assertEqual(fresh['profiles'], [d._profile('agy-reviewer', 'review', grade='small')])
        # The model by its name, the level apart (#763).
        self.assertEqual((fresh['profiles'][0]['model'], fresh['profiles'][0]['effort']),
                         ('gpt-6', 'high'))
        self.assertEqual(grade.receipt_grade(fresh)['grade'], 'small')
        # A receipt without a grade: the configured profiles, and still no grade.
        before = graded(dict(base, reviewers=['agy-reviewer'],
                             profiles=[d._profile('agy-reviewer', 'review')]), None)
        fresh = d._fresh_receipt(made, before)
        self.assertEqual(fresh['reviewers'], ['codex-reviewer'])
        self.assertEqual(fresh['profiles'], [d._profile('codex-reviewer', 'review')])
        self.assertIsNone(grade.receipt_grade(fresh))
        self.assertIsNone(d._receipt_grade(fresh))
        # The same reviewers: the receipt of before, whatever the grade.
        same = graded(dict(base, reviewers=['agy-reviewer'],
                           profiles=[d._profile('agy-reviewer', 'review', grade='small')]),
                      'small')
        self.assertIs(d._fresh_receipt(made, same), same)

    def test_the_findings_only_reviewer_at_the_grade_of_the_receipt(self):
        # At large it would review with the implementer's very model: not another model.
        clash = GradeModel(model=OPUS, model_label='Opus', effort='max')
        cfg = with_scale(FINDINGS, FINDINGS_KEY, large=clash)
        d = findings_dispatcher(cfg, FakeGH(), FakeWS(), FakeRunner(), lambda _: None)
        for name, expected in ((None, [FINDINGS_KEY]), ('small', [FINDINGS_KEY]),
                               ('normal', [FINDINGS_KEY]), ('large', [])):
            with self.subTest(grade=name):
                self.assertEqual(d._findings_reviewers(findings_change(cfg),
                                                       graded(level(2), name)), expected)
        # The other way round: configured with the implementer's model, independent at large.
        cfg = with_scale(parse_roles(findings_data(agents={FINDINGS_KEY: dict(SONNET,
                                                                             model=OPUS)})),
                         FINDINGS_KEY, large=GradeModel(model=FABLE, model_label='Fable',
                                                        effort='xhigh'))
        d = findings_dispatcher(cfg, FakeGH(), FakeWS(), FakeRunner(), lambda _: None)
        for name, expected in ((None, []), ('normal', []), ('large', [FINDINGS_KEY])):
            with self.subTest(grade=name, configured=OPUS):
                self.assertEqual(d._findings_reviewers(findings_change(cfg),
                                                       graded(level(2), name)), expected)

    def test_the_profile_chosen_the_turn_and_the_approval_agree(self):
        """A level 1 round at small, end to end: the reviewer chosen with the profile of the
        grade, its turn on that model, its record and the promoted receipt with that profile."""
        agent = CFG.agent(REV)
        small = lite(agent, 'lite')
        cfg = with_scale(CFG, REV, small=small)
        gh = GradeGH()
        ws = FakeWS(head=SHA1)
        ws.diff = SMALL_DIFF
        runner = ModelRunner(raw_review('approve'))
        gh.labels[100] = {'agent:review'}
        d = Dispatcher(cfg, gh, ws, runner, log=lambda m: None)
        d._do_review(pr(head=SHA1))
        (used,) = runner.agents
        self.assertEqual((used.model, used.grade), (small.model, 'small'))
        expected = d._profile(REV, 'review', grade='small')
        (review,) = [m for _, b in gh.comments if (m := markdown.read_marker(b, 'review'))]
        self.assertEqual({k: review['profile'].get(k) for k in expected}, expected)
        self.assertEqual(review['receipt']['profiles'], [expected])
        self.assertEqual(grade.receipt_grade(review['receipt'])['grade'], 'small')
        # The approval holds for the receipt computed now, and the PR is promoted with it.
        self.assertEqual(policy.differences(review['receipt'], d._receipt(pr(head=SHA1))), [])
        self.assertEqual(gh.labels[100], {'agent:ready-to-merge'})
        (promoted,) = [m for _, b in gh.comments if (m := markdown.read_marker(b, 'policy'))]
        self.assertEqual((promoted['event'], promoted['receipt']['profiles']),
                         ('promoted', [expected]))


if __name__ == '__main__':
    unittest.main()
