"""devloop: the runtime default of the implementer and of the reviewers (ADR 0012, P12-5).

``/devloop agent implementer|reviewers <value> [reason]`` on the issue of the summary (``[report]
issue``) chooses the agents of the whole project, without the overlay and without a restart;
``default`` goes back to the configured default. Only the trusted users choose it. The precedence:
the choice for the issue or the PR, the runtime default, the area map, the configured default.
The state is in ``state_dir`` (``agent-defaults.json``) and lapses when the configured default,
the area map or the admitted agents change; each change is in the journal. ``devloop status``
shows the runtime default of each role with its scope.
"""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from devloop import agentdefault, markdown
from devloop.agentchoice import parse_command
from devloop.agentdefault import FILE, Store
from devloop.choice import (IMPLEMENTER, PROJECT_SCOPE, REVIEWERS, RUNTIME, check_default,
                            runtime_set)
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError
from devloop.journal import TurnJournal
from devloop.planning import Snapshot, implementer_decision
from devloop.reviewerchoice import valid_set
from helpers.devloop_fakes import FakeGH
from test_devloop import FakeRunner, FakeWS, implemented, ready
from test_devloop_agent_choice import CFG as CHOICE_CFG
from test_devloop_agent_choice import COORDINATOR, SUPERVISOR, TRUSTED, ChoiceGH
from test_devloop_implementer_app import CODEX_IMPL, migrated, parse

REPORT = 90
CFG = dataclasses.replace(CHOICE_CFG, report=dataclasses.replace(CHOICE_CFG.report,
                                                                 issue=REPORT))
EN = dataclasses.replace(CFG, language='English')


def with_report(cfg):
    return dataclasses.replace(cfg, max_open_prs=10, max_actions_per_tick=10,
                               report=dataclasses.replace(cfg.report, issue=REPORT))


class DefaultGH(ChoiceGH):
    """``ChoiceGH``, with the issue of the summary (``REPORT``) and the commands of people on
    it."""

    def __init__(self, author=TRUSTED):
        super().__init__(author)
        self.report_people = []

    def report_command(self, body, by=TRUSTED):
        ident = 500 + len(self.report_people)
        self.report_people.append({'id': ident, 'author': {'login': by}, 'body': body,
                                   'created_at': self.stamp()})
        return ident

    def issue_comments(self, number):
        if number == REPORT:
            return FakeGH.issue_comments(self, number) + list(self.report_people)
        return super().issue_comments(number)

    def comments_since(self, since):
        return super().comments_since(since) + [
            {'id': c['id'], 'login': c['author']['login'], 'number': REPORT, 'body': c['body'],
             'pull_request': False} for c in self.report_people if c['created_at'] >= since]

    def defaults(self):
        return [r for n, body in self.comments
                if n == REPORT and (r := markdown.read_marker(body, 'agent-default'))]

    def default_answers(self):
        return [body for n, body in self.comments
                if n == REPORT and markdown.read_marker(body, 'agent-default') is not None]

    # The comments of a lapse that GitHub refuses, one each, before it takes them again.
    fail_lapses = 0

    def comment(self, number, body):
        data = markdown.read_marker(body, 'agent-default')
        if self.fail_lapses and data and data['outcome'] == 'lapsed':
            self.fail_lapses -= 1
            raise GitHubError('HTTP 502: bad gateway')
        return super().comment(number, body)


class Stop(BaseException):
    """The process stops between two writes."""


class StopsOnJournal(TurnJournal):
    """A journal whose process stops as a runtime default is about to be recorded."""

    def agent_default(self, *args, **kwargs):
        raise Stop()


class StopsOnWrite(Store):
    """A state whose process stops as it is about to be written."""

    def write(self, entries):
        raise Stop()


class FailsOnce(Store):
    """A state that cannot be written the first time."""

    fails = 1

    def write(self, entries):
        if self.fails:
            self.fails -= 1
            raise OSError('No space left on device')
        super().write(entries)


def dispatcher(gh, store, cfg=CFG, logs=None, journal=None):
    ledger = SimpleNamespace(journal=journal if journal is not None else TurnJournal(None))
    return Dispatcher(cfg, gh, FakeWS(), FakeRunner(implemented()),
                      log=(logs.append if logs is not None else lambda m: None),
                      clock=gh.clock, ledger=ledger, agent_defaults=store)


class ResolveTests(unittest.TestCase):
    def resolve(self, text, cfg=EN):
        return agentdefault.resolve(cfg, parse_command(text), 'English')

    def test_the_grammar_of_the_command_on_an_issue(self):
        self.assertEqual(self.resolve('/devloop agent implementer codex quota'),
                         (IMPLEMENTER, ['codex-implementer'], ''))
        self.assertEqual(self.resolve('/devloop agent implementer codex-implementer'),
                         (IMPLEMENTER, ['codex-implementer'], ''))
        self.assertEqual(self.resolve('/devloop agent implementer default'), (IMPLEMENTER, [], ''))
        self.assertEqual(self.resolve('/devloop agent reviewers agy,codex'),
                         (REVIEWERS, ['codex-reviewer', 'agy-reviewer'], ''))
        self.assertEqual(self.resolve('/devloop agent reviewers default'), (REVIEWERS, [], ''))

    def test_the_refusals(self):
        for text, words in (
                ('/devloop agent implementer codex claude', 'begins with `claude`'),
                ('/devloop agent implementer codex,claude', 'more than one agent'),
                ('/devloop agent reviewers codex agy', '`/devloop agent reviewers codex,agy`'),
                ('/devloop agent reviewers codex,codex', 'listed twice'),
                ('/devloop agent implementer agy', '`agy-implementer` is not among the admitted'),
                ('/devloop agent reviewers claude', '`claude-reviewer` is not among the admitted'),
                ('/devloop agent implementer claude-findings', 'not a key of the form'),
                ('/devloop agent preflight codex', 'implementer or of the reviewers only'),
                ('/devloop agent implementer', 'is written as')):
            with self.subTest(text=text):
                role, keys, why = self.resolve(text)
                self.assertEqual(keys, [])
                self.assertIn(words, why)

    def test_refused_as_the_configuration_would_be_at_startup(self):
        # The one function of the constraints (#802): an implementer that is the same agent as
        # the readiness check is refused as in the overlay.
        checker = dataclasses.replace(EN.agent('codex-implementer'), key='checker',
                                      model='gpt-6.1-check', app='codex')
        cfg = dataclasses.replace(EN, agents=dict(EN.agents, checker=checker), preflight='checker')
        self.assertFalse(check_default(cfg, IMPLEMENTER, 'codex-implementer'))
        role, keys, why = self.resolve('/devloop agent implementer codex', cfg)
        self.assertIn('same agent as the readiness check (`checker`)', why)
        self.assertTrue(check_default(EN, REVIEWERS, ['agy-reviewer']))
        self.assertFalse(check_default(EN, REVIEWERS, []))


class RecordTests(unittest.TestCase):
    def test_the_record_round_trips(self):
        record = agentdefault.record(IMPLEMENTER, ['codex-implementer'], 'chosen', by=TRUSTED,
                                     at='2026-01-01T00:00:00Z', comment=5, reason='quota')
        body = markdown.render_agent_default(record, current=['codex-implementer'],
                                             replaces=agentdefault.replaced(EN, IMPLEMENTER))
        self.assertEqual(markdown.read_marker(body, 'agent-default'), record)
        self.assertIn('Scope: the whole project', body)
        self.assertIn('`area:docs` → `claude-implementer`', body)
        for broken in (dict(record, scope='issue'), dict(record, comment=None),
                       dict(record, refusal='why'), dict(record, outcome='refused'),
                       dict(record, keys=['a', 'b']), dict(record, outcome='lapsed'),
                       dict(record, role='preflight')):
            self.assertFalse(agentdefault.valid(broken), broken)
        refused = dict(record, role='preflight', keys=[], outcome='refused', refusal='why')
        self.assertTrue(agentdefault.valid(refused))
        lapsed = dict(record, outcome='lapsed', cause='areas_changed')
        self.assertTrue(agentdefault.valid(lapsed))

    def test_the_journal_records_each_change(self):
        journal = TurnJournal(None)
        journal.agent_default(IMPLEMENTER, None, ['codex-implementer'], change='chosen',
                              by=TRUSTED, comment=5)
        journal.agent_default(IMPLEMENTER, ['codex-implementer'], None, change='lapsed',
                              by=TRUSTED, comment=5, cause='default_changed')
        events = journal.agent_defaults()
        self.assertEqual([(e['old'], e['new'], e['change']) for e in events],
                         [(None, ['codex-implementer'], 'chosen'),
                          (['codex-implementer'], None, 'lapsed')])
        self.assertEqual(events[1]['cause'], 'default_changed')


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)

    def test_a_trusted_user_moves_the_implementer_of_the_whole_project(self):
        gh, logs, journal = DefaultGH(), [], TurnJournal(None)
        gh.add('area:docs')  # the area map gives the issue to claude-implementer
        gh.report_command('/devloop agent implementer codex the default has no quota left')
        d = dispatcher(gh, Store(self.state), logs=logs, journal=journal)
        d._agent_defaults()
        (record,) = gh.defaults()
        self.assertEqual((record['outcome'], record['keys'], record['scope']),
                         ('chosen', ['codex-implementer'], PROJECT_SCOPE))
        answer = gh.default_answers()[0]
        self.assertIn('Portata: per tutto il progetto', answer)
        # The areas of the map it takes the place of (clarification 1).
        for area in ('`area:docs` → `claude-implementer`', '`area:ui` → `codex-implementer`',
                     '`area:text` → `claude-implementer`'):
            self.assertIn(area, answer)
        # The state in state_dir, never in the overlay.
        state = json.loads((self.state / FILE).read_text())
        self.assertEqual(state[IMPLEMENTER]['keys'], ['codex-implementer'])
        self.assertEqual(state[IMPLEMENTER]['scope'], PROJECT_SCOPE)
        self.assertEqual(state[IMPLEMENTER]['replaces'],
                         {'default': 'claude-implementer',
                          'areas': [['area:docs', 'claude-implementer'],
                                    ['area:ui', 'codex-implementer'],
                                    ['area:text', 'claude-implementer']]})
        self.assertEqual(state[IMPLEMENTER]['comment'], 500)
        # The journal.
        (event,) = journal.agent_defaults()
        self.assertEqual((event['new'], event['change'], event['by']),
                         (['codex-implementer'], 'chosen', TRUSTED))
        # Answered once.
        d._agent_defaults()
        self.assertEqual(len(gh.defaults()), 1)
        # devloop status: the runtime default with its scope, and the issue mapped by area.
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, gh.labels[7])])
        lines = d.default_status_lines()
        self.assertIn('runtime default of the implementer: codex-implementer, scope whole '
                      'project, by brushtyler', lines[0])
        self.assertIn('replaces roles.implementer claude-implementer and the areas area:docs → '
                      'claude-implementer', lines[0])
        self.assertIn('runtime default of the reviewers: none, scope whole project', lines[1])
        lines = d.choice_lines(snap, {})
        self.assertIn('implementer codex-implementer, source runtime default, scope whole '
                      'project', lines[0])
        self.assertIn('reviewers from the pool codex-reviewer, agy-reviewer, source default',
                      lines[0])
        # The issue mapped by area goes to the new implementer, without a restart.
        d.ledger = None
        d._do_implement(7)
        meta = markdown.read_marker(gh.created[0]['body'], 'pr')
        self.assertEqual(meta['implementer'], 'codex-implementer')
        self.assertEqual(meta['implementer_choice'], {'source': RUNTIME, 'scope': 'project'})

    def test_the_choice_for_the_issue_prevails(self):
        gh = DefaultGH()
        gh.report_command('/devloop agent implementer codex')
        gh.command('/devloop agent implementer claude')
        d = dispatcher(gh, Store(self.state))
        d._agent_defaults()
        d.ledger = None
        d._do_implement(7)
        meta = markdown.read_marker(gh.created[0]['body'], 'pr')
        self.assertEqual(meta['implementer'], 'claude-implementer')
        self.assertEqual(meta['implementer_choice']['source'], 'command')

    def test_default_goes_back_to_the_configuration(self):
        gh, journal = DefaultGH(), TurnJournal(None)
        d = dispatcher(gh, Store(self.state), journal=journal)
        gh.report_command('/devloop agent implementer codex')
        d._agent_defaults()
        gh.report_command('/devloop agent implementer default')
        d._agent_defaults()
        self.assertEqual([r['keys'] for r in gh.defaults()], [['codex-implementer'], []])
        self.assertIn('Implementer di tutto il progetto: il default configurato',
                      gh.default_answers()[-1])
        self.assertFalse((self.state / FILE).exists())
        self.assertEqual(d._runtime_implementer(), None)
        self.assertEqual([e['change'] for e in journal.agent_defaults()], ['chosen', 'cleared'])

    def test_the_reviewers_of_the_whole_project(self):
        gh = DefaultGH()
        d = dispatcher(gh, Store(self.state))
        gh.report_command('/devloop agent reviewers agy')
        d._agent_defaults()
        (record,) = gh.defaults()
        self.assertEqual(record['keys'], ['agy-reviewer'])
        self.assertIn('nessuna approvazione è invalidata', gh.default_answers()[0])
        self.assertEqual(d._runtime_reviewers(), runtime_set(['agy-reviewer']))
        self.assertIn('runtime default of the reviewers: agy-reviewer, scope whole project',
                      d.default_status_lines()[1])
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, gh.labels[7])])
        self.assertIn('reviewers from the set agy-reviewer, source runtime default, scope whole '
                      'project', d.choice_lines(snap, {})[0])
        # A round uses it without a choice of the PR, and its receipt records it.
        pr = SimpleNamespace(reviews=[], head_sha='abc', reviewer_choice=None)
        self.assertEqual(d._round_choice(pr), runtime_set(['agy-reviewer']))
        self.assertEqual(d._chosen_keys(pr), ['agy-reviewer'])
        self.assertEqual(valid_set(runtime_set(['agy-reviewer'])), runtime_set(['agy-reviewer']))
        # The choice for the PR prevails.
        chosen = {'keys': ['codex-reviewer'], 'source': 'command', 'scope': 'issue', 'number': 3}
        pr.reviewer_choice = chosen
        self.assertEqual(d._round_choice(pr), chosen)

    def test_only_the_trusted_users_choose_it(self):
        gh, logs = DefaultGH(), []
        for login in (SUPERVISOR, COORDINATOR, 'stranger'):
            gh.report_command('/devloop agent implementer codex', by=login)
        d = dispatcher(gh, Store(self.state), logs=logs)
        d._agent_defaults()
        d._agent_defaults()
        self.assertEqual(gh.defaults(), [])
        self.assertFalse((self.state / FILE).exists())
        ignored = [line for line in logs if 'ignored `/devloop agent`' in line]
        self.assertEqual(len(ignored), 3)

    def test_the_command_on_the_summary_is_not_a_choice_of_that_issue(self):
        gh = DefaultGH()
        gh.report_command('/devloop agent implementer codex')
        d = dispatcher(gh, Store(self.state))
        d._choice_since = gh.clock() - 1000
        d._agent_choices()
        self.assertEqual(gh.records(), [])

    def test_without_the_issue_of_the_summary_there_is_no_command(self):
        cfg = dataclasses.replace(CFG, report=dataclasses.replace(CFG.report, issue=0))
        gh = DefaultGH()
        gh.report_command('/devloop agent implementer codex')
        store = Store(self.state)
        store.write({IMPLEMENTER: agentdefault.entry(cfg, IMPLEMENTER, ['codex-implementer'],
                                                     TRUSTED, 'x', 5, '', REPORT)})
        d = dispatcher(gh, store, cfg)
        d._agent_defaults()
        self.assertEqual(gh.defaults(), [])
        self.assertIsNone(d._runtime_implementer())
        self.assertIn('needs [report] issue', d.default_status_lines()[0])

    def test_a_journal_that_cannot_take_it_refuses_the_change(self):
        class Broken(TurnJournal):
            def agent_default(self, *args, **kwargs):
                from devloop.journal import JournalError
                raise JournalError('/home/someone/state/turn-journal.jsonl: full')
        gh = DefaultGH()
        gh.report_command('/devloop agent implementer codex')
        d = dispatcher(gh, Store(self.state), journal=Broken(None))
        d._agent_defaults()
        (record,) = gh.defaults()
        self.assertEqual(record['outcome'], 'refused')
        self.assertNotIn('/home/', gh.default_answers()[0])
        self.assertFalse((self.state / FILE).exists())


class StopTests(unittest.TestCase):
    """A stop of the process, or a state that cannot be written, between the journal and the
    state: the change applies only once it is recorded, and is completed at the restart without
    a second event."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.gh = DefaultGH()
        self.gh.report_command('/devloop agent implementer codex quota')

    def restart(self):
        journal = TurnJournal(self.state)
        d = dispatcher(self.gh, Store(self.state), journal=journal)
        d._agent_defaults()
        return d, journal

    def assert_chosen_once(self, d, journal):
        (record,) = self.gh.defaults()
        self.assertEqual((record['outcome'], record['keys']), ('chosen', ['codex-implementer']))
        self.assertEqual(d._runtime_implementer()['keys'], ['codex-implementer'])
        (event,) = journal.agent_defaults()
        self.assertEqual((event['change'], event['new'], event['comment']),
                         ('chosen', ['codex-implementer'], 500))
        self.assertEqual(event['replaces'], agentdefault.replaced(CFG, IMPLEMENTER))

    def test_a_stop_before_the_journal_applies_nothing(self):
        d = dispatcher(self.gh, Store(self.state), journal=StopsOnJournal(self.state))
        with self.assertRaises(Stop):
            d._agent_defaults()
        self.assertFalse((self.state / FILE).exists())
        self.assertIsNone(d._runtime_implementer())
        self.assertEqual(self.gh.defaults(), [])
        self.assert_chosen_once(*self.restart())

    def test_a_stop_after_the_journal_completes_the_change_at_the_restart(self):
        d = dispatcher(self.gh, StopsOnWrite(self.state), journal=TurnJournal(self.state))
        with self.assertRaises(Stop):
            d._agent_defaults()
        # Recorded, but not in force nor answered yet.
        self.assertEqual([e['change'] for e in TurnJournal(self.state).agent_defaults()],
                         ['chosen'])
        self.assertIsNone(d._runtime_implementer())
        self.assertEqual(self.gh.defaults(), [])
        self.assert_chosen_once(*self.restart())

    def test_a_state_without_its_event_is_recorded_at_the_restart(self):
        # The state names the command, the journal does not: the command is not skipped.
        at = self.gh.report_people[0]['created_at']
        Store(self.state).write({IMPLEMENTER: agentdefault.entry(
            CFG, IMPLEMENTER, ['codex-implementer'], TRUSTED, at, 500, 'quota', REPORT)})
        self.assert_chosen_once(*self.restart())

    def test_a_state_that_cannot_be_written_leaves_the_command_to_the_next_tick(self):
        logs, journal = [], TurnJournal(self.state)
        d = dispatcher(self.gh, FailsOnce(self.state), logs=logs, journal=journal)
        d._agent_defaults()
        self.assertEqual(self.gh.defaults(), [])
        self.assertIsNone(d._runtime_implementer())
        self.assertTrue(any('not answered' in line for line in logs))
        d._agent_defaults()
        self.assert_chosen_once(d, journal)


class LapseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name)
        self.gh = DefaultGH()
        self.gh.report_command('/devloop agent implementer codex')
        self.gh.report_command('/devloop agent reviewers agy')
        dispatcher(self.gh, Store(self.state))._agent_defaults()
        self.assertEqual(len(self.gh.defaults()), 2)

    def restart(self, cfg, journal=None):
        logs, journal = [], journal if journal is not None else TurnJournal(None)
        d = dispatcher(self.gh, Store(self.state), with_report(cfg), logs, journal)
        d._agent_defaults()
        return d, logs, journal

    def test_it_stays_after_a_restart_without_changes(self):
        d, logs, journal = self.restart(CFG)
        self.assertEqual(d._runtime_implementer()['keys'], ['codex-implementer'])
        self.assertEqual(d._runtime_reviewers(), runtime_set(['agy-reviewer']))
        self.assertEqual(len(self.gh.defaults()), 2)
        self.assertEqual(journal.agent_defaults(), [])

    def lapsed(self, cfg, cause, roles=(IMPLEMENTER,)):
        d, logs, journal = self.restart(cfg)
        records = self.gh.defaults()[2:]
        self.assertEqual([(r['outcome'], r['role'], r['cause']) for r in records],
                         [('lapsed', role, cause) for role in roles])
        self.assertIn('Portata: per tutto il progetto', self.gh.default_answers()[2])
        self.assertEqual([(e['change'], e['cause']) for e in journal.agent_defaults()],
                         [('lapsed', cause)] * len(roles))
        self.assertTrue(any('lapsed' in line for line in logs))
        for role in roles:
            self.assertNotIn(role, d._runtime_defaults())
        # Once: the next tick writes nothing.
        d._agent_defaults()
        self.assertEqual(len(self.gh.defaults()), 2 + len(roles))
        return d

    def test_the_configured_default_changed(self):
        cfg = parse(migrated({'codex-implementer': CODEX_IMPL}, implementer='codex-implementer',
                             implementers={'area:docs': 'claude-implementer',
                                           'area:ui': 'codex-implementer',
                                           'area:text': 'claude-implementer'}))
        self.lapsed(cfg, 'default_changed')

    def test_the_area_map_changed(self):
        cfg = parse(migrated({'codex-implementer': CODEX_IMPL},
                             implementers={'area:docs': 'claude-implementer'}))
        self.lapsed(cfg, 'areas_changed')

    def test_the_agent_is_no_longer_admitted(self):
        # A readiness check of the same agent as the runtime default: codex may not implement.
        checker = {k: v for k, v in CODEX_IMPL.items() if k != 'app'}
        data = migrated({'codex-implementer': CODEX_IMPL, 'checker': checker},
                        implementers={'area:docs': 'claude-implementer',
                                      'area:ui': 'codex-implementer',
                                      'area:text': 'claude-implementer'})
        cfg = parse(dict(data, preflight='checker'))
        self.lapsed(cfg, 'not_admitted')

    def test_the_pool_changed(self):
        cfg = parse(migrated({'codex-implementer': CODEX_IMPL}, reviewers=['agy-reviewer'],
                             implementers={'area:docs': 'claude-implementer',
                                           'area:ui': 'codex-implementer',
                                           'area:text': 'claude-implementer'}))
        d = self.lapsed(cfg, 'default_changed', roles=(REVIEWERS,))
        self.assertIsNone(d._runtime_reviewers())
        self.assertEqual(d._runtime_implementer()['keys'], ['codex-implementer'])

    AREAS = staticmethod(lambda: parse(migrated({'codex-implementer': CODEX_IMPL},
                                                implementers={'area:docs': 'claude-implementer'})))

    def test_a_lapse_github_refuses_is_published_at_a_later_tick(self):
        cfg, journal = self.AREAS(), TurnJournal(self.state / 'journal')
        self.gh.fail_lapses = 1
        self.gh.report_command('/devloop agent reviewers codex')
        d, logs, _ = self.restart(cfg, journal)
        # Not published: the lapse applies all the same and stays due in the state.
        self.assertEqual(len(self.gh.defaults()), 2)
        self.assertIsNone(d._runtime_implementer())
        state = json.loads((self.state / FILE).read_text())
        self.assertEqual(state[IMPLEMENTER]['lapse']['cause'], 'areas_changed')
        self.assertIn('lapsed (areas_changed): no longer in force', d.default_status_lines()[0])
        self.assertTrue(any('not published on #90' in line for line in logs))
        # The next process publishes it, once, then answers the command that waited.
        d, logs, journal = self.restart(cfg, TurnJournal(self.state / 'journal'))
        self.assertEqual([(r['outcome'], r['role']) for r in self.gh.defaults()[2:]],
                         [('lapsed', IMPLEMENTER), ('chosen', REVIEWERS)])
        self.assertIn('Default a runtime decaduto', self.gh.default_answers()[2])
        self.assertIsNone(d._runtime_implementer())
        self.assertNotIn(IMPLEMENTER, json.loads((self.state / FILE).read_text()))
        self.assertEqual([e['change'] for e in journal.agent_defaults()], ['lapsed', 'chosen'])
        d._agent_defaults()
        self.assertEqual(len(self.gh.defaults()), 4)

    def test_a_stop_before_the_journal_of_a_lapse(self):
        cfg = self.AREAS()
        d = dispatcher(self.gh, Store(self.state), with_report(cfg),
                       journal=StopsOnJournal(self.state / 'journal'))
        with self.assertRaises(Stop):
            d._agent_defaults()
        self.assertIsNone(d._runtime_implementer())
        d, logs, journal = self.restart(cfg, TurnJournal(self.state / 'journal'))
        self.assertEqual([(e['change'], e['cause']) for e in journal.agent_defaults()],
                         [('lapsed', 'areas_changed')])
        self.assertEqual([r['outcome'] for r in self.gh.defaults()[2:]], ['lapsed'])
        self.assertFalse(IMPLEMENTER in json.loads((self.state / FILE).read_text()))

    def test_a_lapse_the_journal_refuses_is_recorded_at_a_later_tick(self):
        from devloop.journal import JournalError

        class RefusesLapseOnce(TurnJournal):
            fails = 1

            def agent_default(self, *args, **kwargs):
                if kwargs.get('change') == 'lapsed' and RefusesLapseOnce.fails:
                    RefusesLapseOnce.fails -= 1
                    raise JournalError('turn-journal.jsonl: full')
                return super().agent_default(*args, **kwargs)

        cfg = self.AREAS()
        d, logs, journal = self.restart(cfg, RefusesLapseOnce(self.state / 'journal'))
        # The comment is published, the journal refused the lapse: the entry stays marked.
        self.assertEqual([r['outcome'] for r in self.gh.defaults()[2:]], ['lapsed'])
        self.assertEqual(journal.agent_defaults(), [])
        self.assertIsNone(d._runtime_implementer())
        state = json.loads((self.state / FILE).read_text())
        self.assertEqual(state[IMPLEMENTER]['lapse']['cause'], 'areas_changed')
        self.assertTrue(any('is not in the journal' in line for line in logs))
        # The next process records it in the journal, with no second comment, then removes it.
        d, logs, journal = self.restart(cfg, TurnJournal(self.state / 'journal'))
        self.assertEqual([(e['change'], e['cause']) for e in journal.agent_defaults()],
                         [('lapsed', 'areas_changed')])
        self.assertEqual([r['outcome'] for r in self.gh.defaults()[2:]], ['lapsed'])
        self.assertNotIn(IMPLEMENTER, json.loads((self.state / FILE).read_text()))
        self.assertIsNone(d._runtime_implementer())
        d._agent_defaults()
        self.assertEqual(len(self.gh.defaults()), 3)
        self.assertEqual(len(journal.agent_defaults()), 1)

    def test_status_says_it_lapses_without_writing(self):
        cfg = parse(migrated({'codex-implementer': CODEX_IMPL},
                             implementers={'area:docs': 'claude-implementer'}))
        d = dispatcher(self.gh, Store(self.state), with_report(cfg))
        line = d.default_status_lines()[0]
        self.assertIn('lapses at the next tick', line)
        self.assertIsNone(d._runtime_implementer())
        self.assertEqual(len(self.gh.defaults()), 2)
        self.assertTrue((self.state / FILE).exists())


class PrecedenceTests(unittest.TestCase):
    def test_the_runtime_default_takes_the_place_of_the_area_map(self):
        runtime = {'keys': ['codex-implementer'], 'by': TRUSTED}
        labeled = [('area:docs', TRUSTED, 'x')]
        key, why, problem, source = implementer_decision(EN, ['area:docs'], labeled, {TRUSTED},
                                                         None, runtime)
        self.assertEqual((key, source, problem), ('codex-implementer', RUNTIME, ''))
        self.assertIn('runtime default of the project', why)
        record = {'key': 'claude-implementer', 'source': 'command', 'by': TRUSTED}
        self.assertEqual(implementer_decision(EN, [], [], {TRUSTED}, record, runtime)[3],
                         'command')
        self.assertEqual(implementer_decision(EN, ['area:docs'], labeled, {TRUSTED})[3], 'area')


if __name__ == '__main__':
    unittest.main()
