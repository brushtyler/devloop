"""devloop: the choice of the implementer of an issue with a command or a label (ADR 0012, P12-2).

``/devloop agent implementer <value> [reason]`` on an issue chooses its implementer, for that
issue only; the dispatcher's ``agent-choice`` record is the only data the takeover reads, and the
``impl:`` labels are its projection. A label of whoever may choose is a request with source
``label``, the latest event decides, a refused label is removed, a label removed by whoever may
not choose is put back, the label in effect removed by whoever may choose is ``default``. The
``impl:`` labels of before become choices with source ``label`` (migration). ``devloop status``
shows the source and the scope, and every label without a record or record without a label.
"""

import dataclasses
import datetime
import tempfile
import unittest
from unittest import mock

from devloop import agentchoice, markdown
from devloop.agentchoice import Command, parse_command
from devloop.dispatch_choice import ChoiceStart
from devloop.dispatcher import Dispatcher
from devloop.planning import Snapshot
from helpers.devloop_fakes import FakeGH, at
from test_devloop import FakeRunner, FakeWS, implemented, ready
from test_devloop_implementer_app import CHOICE

TRUSTED = 'brushtyler'
SUPERVISOR = 'supervisor[bot]'
COORDINATOR = 'coordinator[bot]'
STRANGER = 'stranger'
CFG = dataclasses.replace(CHOICE, max_open_prs=10, max_actions_per_tick=10)
# The time ``at(0)`` names, in seconds since the epoch.
EPOCH = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp()


class ChoiceGH(FakeGH):
    """Issue 7, opened by ``author``, with the comments of people (``command``) after those of
    the dispatcher, and every ``labeled`` and ``unlabeled`` event, of people and of the
    dispatcher (``labeler``), each at its own time; ``timeline`` holds the events and the
    comments of people in the order they were made, as GitHub's timeline does."""

    with_ids = True

    def __init__(self, author=TRUSTED):
        super().__init__()
        self.author, self.t = author, 1000
        self.people = []
        self.events, self.timeline = [], []
        self.event('labeled', 'agent:ready', TRUSTED, at(self.t))
        self.labels[7] = {'agent:ready'}
        self.existing_labels = ['impl:codex', 'impl:claude']

    def stamp(self):
        self.t += 10
        return at(self.t)

    def clock(self):
        """The dispatcher's clock: the time of the latest event."""
        return EPOCH + self.t

    def event(self, kind, name, by, when):
        self.events.append((kind, name, by, when))
        self.timeline.append((kind, name, by, when))

    def command(self, body, by=TRUSTED, when=None):
        ident = len(self.people) + 1
        self.people.append({'id': ident, 'author': {'login': by}, 'body': body,
                            'created_at': when or self.stamp()})
        self.timeline.append(('comment', ident, by, self.people[-1]['created_at']))
        return ident

    def add(self, name, by=TRUSTED, when=None):
        self.labels[7].add(name)
        self.event('labeled', name, by, when or self.stamp())

    def remove(self, name, by=TRUSTED, when=None):
        self.labels[7].discard(name)
        self.event('unlabeled', name, by, when or self.stamp())

    def edit_labels(self, number, add=(), remove=()):
        current = self.labels.get(number, set())
        for name in remove:
            if name in current:
                self.event('unlabeled', name, self.labeler, self.stamp())
        for name in add:
            if name not in current:
                self.event('labeled', name, self.labeler, self.stamp())
        super().edit_labels(number, add, remove)

    def issue(self, number):
        return {'number': number, 'title': f'Issue {number}', 'body': 'Do the thing.',
                'comments': [], 'state': 'OPEN',
                'labels': [{'name': n} for n in sorted(self.labels.get(number, ()))]}

    def issue_comments(self, number):
        return super().issue_comments(number) + (list(self.people) if number == 7 else [])

    def issue_history(self, number):
        history = super().issue_history(number)
        return dict(history, author=self.author,
                    labeled=[(n, b, a) for kind, n, b, a in self.events if kind == 'labeled'],
                    unlabeled=[(n, b, a) for kind, n, b, a in self.events
                               if kind == 'unlabeled'],
                    label_events=list(self.events), timeline=list(self.timeline))

    def labeled_events(self, number):
        return [{'label': n, 'by': b, 'at': a} for kind, n, b, a in self.events
                if kind == 'labeled']

    def issues_with_label(self, label):
        return [{'number': n, 'title': f'Issue {n}', 'author': {'login': self.author},
                 'labels': [{'name': name} for name in sorted(labels)]}
                for n, labels in sorted(self.labels.items()) if label in labels]

    def comments_since(self, since):
        return [{'id': c['id'], 'login': c['author']['login'], 'number': 7, 'body': c['body'],
                 'pull_request': False} for c in self.people if c['created_at'] >= since]

    def issues_updated_since(self, since):
        times = [a for *_, a in self.events] + [c['created_at'] for c in self.people]
        return [7] if any(a >= since for a in times) else []

    def open_issue_numbers(self):
        return [7]

    # What the dispatcher answered.
    def records(self):
        return [r for _, body in self.comments if (r := markdown.read_marker(body, 'agent-choice'))]

    def answers(self):
        return [body for _, body in self.comments
                if markdown.read_marker(body, 'agent-choice') is not None]

    def impl(self):
        return {n for n in self.labels[7] if n.startswith('impl:')}


def dispatcher(gh, cfg=CFG, runner=None, logs=None, choice_start=None):
    return Dispatcher(cfg, gh, FakeWS(), runner or FakeRunner(implemented()),
                      log=(logs.append if logs is not None else lambda m: None),
                      clock=gh.clock, choice_start=choice_start)


class CommandTests(unittest.TestCase):
    def test_the_command_and_its_reason(self):
        self.assertEqual(parse_command('> [!NOTE]\n> **Bot:** x\n\n/devloop agent implementer '
                                       'codex it knows the module\nand the tests'),
                         Command('implementer', 'codex', 'it knows the module\nand the tests'))
        self.assertEqual(parse_command('/devloop agent implementer default'),
                         Command('implementer', 'default', ''))
        self.assertEqual(parse_command('/devloop agent'), Command('', '', ''))
        self.assertIsNone(parse_command('/devloop approve'))
        self.assertIsNone(parse_command('please run /devloop agent implementer codex'))

    def resolve(self, text):
        t = agentchoice.TEXTS.texts('English')
        return agentchoice.resolve_command(CFG, parse_command(text), t)

    def test_the_value(self):
        self.assertEqual(self.resolve('/devloop agent implementer codex'),
                         ('codex-implementer', ''))
        self.assertEqual(self.resolve('/devloop agent implementer codex-implementer'),
                         ('codex-implementer', ''))
        self.assertEqual(self.resolve('/devloop agent implementer default'), ('', ''))
        key, why = self.resolve('/devloop agent implementer claude-findings')
        self.assertIn('not a key of the form `<kind>-implementer`', why)
        key, why = self.resolve('/devloop agent implementer agy')
        self.assertIn('`agy-implementer` is not configured', why)
        self.assertIn('only the implementer',
                      self.resolve('/devloop agent reviewers codex,agy')[1])
        self.assertIn('is written as', self.resolve('/devloop agent implementer')[1])

    def test_a_reason_that_begins_with_an_admitted_agent(self):
        # Clarification 3: a list with spaces is never read as a reason.
        for text, word in (('/devloop agent implementer codex claude', 'claude'),
                           ('/devloop agent implementer codex claude-implementer, then',
                            'claude-implementer'),
                           ('/devloop agent implementer default Codex', 'codex')):
            with self.subTest(text=text):
                key, why = self.resolve(text)
                self.assertIn(f'begins with `{word}`', why)
                self.assertIn('one agent only', why)
        self.assertIn('more than one agent',
                      self.resolve('/devloop agent implementer codex,claude')[1])
        # A reason that only names an agent later is a reason.
        self.assertEqual(self.resolve('/devloop agent implementer codex faster than claude'),
                         ('codex-implementer', ''))


class RecordTests(unittest.TestCase):
    def test_the_record_round_trips(self):
        record = {'role': 'implementer', 'key': 'codex-implementer', 'scope': 'issue',
                  'issue': 7, 'by': TRUSTED, 'at': at(1), 'reason': 'r', 'refusal': '',
                  'outcome': 'chosen', 'source': 'command', 'comment': 3}
        body = markdown.render_agent_choice(record, 'codex-implementer')
        self.assertEqual(markdown.read_marker(body, 'agent-choice'), record)
        self.assertTrue(markdown.carries_record(body))
        for broken in (dict(record, scope='project'), dict(record, source='area'),
                       dict(record, comment=None), dict(record, refusal='why'),
                       dict(record, outcome='refused', refusal='why'),
                       dict(record, key='', outcome='refused'),
                       dict(record, source='label')):
            with self.subTest(broken=broken):
                self.assertIsNone(markdown.read_marker(
                    markdown.publishable('x', 'agent-choice', broken), 'agent-choice'))


class CommandFlowTests(unittest.TestCase):
    def test_a_trusted_user_chooses_and_record_label_and_status_agree(self):
        gh = ChoiceGH()
        gh.existing_labels = []  # the projection creates the label (D4 (c))
        gh.command('/devloop agent implementer codex conosce il modulo\ne i suoi test')
        d = dispatcher(gh)
        d._agent_choices()
        (record,) = gh.records()
        self.assertEqual({k: record[k] for k in ('role', 'key', 'scope', 'by', 'source',
                                                 'outcome', 'comment', 'reason')},
                         {'role': 'implementer', 'key': 'codex-implementer', 'scope': 'issue',
                          'by': TRUSTED, 'source': 'command', 'outcome': 'chosen', 'comment': 1,
                          'reason': 'conosce il modulo\ne i suoi test'})
        self.assertEqual(record['at'], gh.people[0]['created_at'])
        self.assertIn('Portata: solo per #7', gh.answers()[0])
        self.assertEqual(gh.impl(), {'impl:codex'})
        self.assertIn('impl:codex', gh.label_styles)
        # devloop status: the source and the scope, and no line of a mismatch.
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, gh.impl())])
        lines = d.choice_lines(snap, {})
        self.assertEqual(len(lines), 1)
        self.assertIn('implementer codex-implementer, source command, scope only #7', lines[0])
        # Answered once: the next tick writes nothing.
        d._agent_choices()
        self.assertEqual(len(gh.records()), 1)
        # The takeover reads the record, and the PR records its source and scope.
        d._do_implement(7)
        meta = markdown.read_marker(gh.created[0]['body'], 'pr')
        self.assertEqual(meta['implementer'], 'codex-implementer')
        self.assertEqual(meta['implementer_choice'], {'source': 'command', 'scope': 'issue'})

    def test_the_whole_key_and_default(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex-implementer')
        d._settle_choice(7)
        self.assertEqual(gh.impl(), {'impl:codex'})
        gh.command('/devloop agent implementer default')
        records, _ = d._settle_choice(7)
        self.assertEqual([r['key'] for r in records], ['codex-implementer', ''])
        self.assertEqual(gh.impl(), set())
        self.assertIn('quello di default', gh.answers()[-1])
        self.assertIn('solo per #7', gh.answers()[-1])

    def test_a_reason_that_begins_with_an_agent_is_refused(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex claude')
        d = dispatcher(gh)
        d._settle_choice(7)
        (record,) = gh.records()
        self.assertEqual((record['outcome'], record['key']), ('refused', ''))
        self.assertIn('un solo agent', record['refusal'])
        self.assertIn('il motivo comincia con `claude`', gh.answers()[0])
        self.assertIn('solo per #7', gh.answers()[0])
        self.assertEqual(gh.impl(), set())
        # The takeover keeps the default.
        d._do_implement(7)
        self.assertEqual(markdown.read_marker(gh.created[0]['body'], 'pr')['implementer'],
                         'claude-implementer')

    def test_a_choice_that_breaks_a_constraint_does_not_change_the_record(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_choice(7)
        for value, text in (('agy', '`agy-implementer` non è configurato'),
                            ('claude-findings', 'non è una chiave della forma')):
            gh.command(f'/devloop agent implementer {value}')
            records, _ = d._settle_choice(7)
            self.assertEqual(records[-1]['outcome'], 'refused')
            self.assertIn(text, records[-1]['refusal'])
            self.assertIn('La scelta in vigore resta `codex-implementer`', gh.answers()[-1])
            self.assertEqual(agentchoice.current_key(records), 'codex-implementer')
            self.assertEqual(gh.impl(), {'impl:codex'})

    def test_the_constraints_of_the_preflight(self):
        checker = dataclasses.replace(CFG.agent('codex-implementer'), key='checker',
                                      model='gpt-6.1-check', app='codex')
        cfg = dataclasses.replace(CFG, agents=dict(CFG.agents, checker=checker),
                                  preflight='checker')
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        dispatcher(gh, cfg)._settle_choice(7)
        (record,) = gh.records()
        self.assertEqual(record['outcome'], 'refused')
        self.assertIn('stesso agent del controllo di prontezza (`checker`)', record['refusal'])

    def test_a_later_choice_does_not_touch_the_open_pr(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._do_implement(7)
        body = gh.created[0]['body']
        gh.command('/devloop agent implementer claude')
        d._settle_choice(7)
        self.assertEqual(gh.records()[-1]['key'], 'claude-implementer')
        self.assertIn('una PR aperta tengono il loro', gh.answers()[-1])
        self.assertEqual(gh.created[0]['body'], body)
        self.assertEqual(len(gh.created), 1)


class LabelFlowTests(unittest.TestCase):
    def test_a_label_is_a_request_and_the_latest_event_decides(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.add('impl:codex')
        # The first record of the issue: the label counts as it did before (migration).
        d._settle_choice(7)
        (record,) = gh.records()
        self.assertEqual((record['source'], record['key'], record['label'], record['event']),
                         ('label', 'codex-implementer', 'impl:codex', 'labeled'))
        self.assertIn('solo per #7', gh.answers()[0])
        # A command replaces it, and its projection removes the other impl: label.
        gh.command('/devloop agent implementer claude')
        d._settle_choice(7)
        self.assertEqual(gh.impl(), {'impl:claude'})
        self.assertIn('`impl:codex`', gh.answers()[-1])
        # A new label of whoever may choose replaces the command, and the dispatcher says that
        # it removed the other label.
        gh.add('impl:codex')
        records, _ = d._settle_choice(7)
        self.assertEqual((records[-1]['source'], records[-1]['key']),
                         ('label', 'codex-implementer'))
        self.assertEqual(gh.impl(), {'impl:codex'})
        self.assertIn('devloop ha tolto le label `impl:` che non mostrano la scelta in vigore: '
                      '`impl:claude`', gh.answers()[-1])
        # The projection's own events are no request: nothing more to answer.
        d._settle_choice(7)
        self.assertEqual(len(gh.records()), 3)

    def test_the_label_of_the_dispatcher_app_is_no_request(self):
        # The same with the dispatcher's own app, whose label events are not of a person.
        gh = ChoiceGH()
        gh.labeler = 'devloop-dispatcher[bot]'
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_choice(7)
        gh.command('/devloop agent implementer claude')
        d._settle_choice(7)
        d._settle_choice(7)
        self.assertEqual([r['key'] for r in gh.records()],
                         ['codex-implementer', 'claude-implementer'])
        self.assertEqual(gh.impl(), {'impl:claude'})

    def test_a_refused_label_is_removed(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_choice(7)
        gh.add('impl:agy')
        records, _ = d._settle_choice(7)
        self.assertEqual((records[-1]['outcome'], records[-1]['label']), ('refused', 'impl:agy'))
        self.assertIn('`agy-implementer` non è configurato', gh.answers()[-1])
        self.assertIn('`impl:agy`', gh.answers()[-1])
        self.assertEqual(gh.impl(), {'impl:codex'})
        self.assertEqual(agentchoice.current_key(records), 'codex-implementer')

    def test_a_label_removed_by_whoever_may_not_choose_is_put_back(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_choice(7)
        gh.remove('impl:codex', by=STRANGER)
        d._settle_choice(7)
        self.assertEqual(gh.impl(), {'impl:codex'})
        self.assertEqual(len(gh.records()), 1)

    def test_a_label_of_whoever_may_not_choose_is_removed(self):
        for who in (STRANGER, COORDINATOR):
            with self.subTest(who=who), \
                    mock.patch.object(Dispatcher, '_coordinator_login', return_value=COORDINATOR):
                gh = ChoiceGH()
                d = dispatcher(gh)
                gh.command('/devloop agent implementer codex')
                d._settle_choice(7)
                gh.add('impl:claude', by=who)
                d._settle_choice(7)
                self.assertEqual(gh.impl(), {'impl:codex'})
                self.assertEqual(len(gh.records()), 1)

    def test_the_label_in_effect_removed_by_whoever_may_choose_is_default(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_choice(7)
        gh.remove('impl:codex')
        records, _ = d._settle_choice(7)
        self.assertEqual((records[-1]['key'], records[-1]['source'], records[-1]['event']),
                         ('', 'label', 'unlabeled'))
        self.assertIn('ha tolto la label `impl:codex`', gh.answers()[-1])
        self.assertEqual(gh.impl(), set())
        # Removing a label that is not the choice in effect changes nothing.
        gh.add('impl:codex')
        d._settle_choice(7)
        gh.add('impl:claude', by=STRANGER)
        gh.remove('impl:claude')
        d._settle_choice(7)
        self.assertEqual(agentchoice.current_key(gh.records()), 'codex-implementer')

    def test_the_labels_of_before_keep_working(self):
        # Migration: an impl: label of before, of whoever may choose, is a choice with source
        # label; one of anyone else is not, and the projection removes it.
        gh = ChoiceGH()
        gh.add('impl:codex')
        gh.add('impl:claude', by=STRANGER)
        d = dispatcher(gh)
        d._agent_choices()
        (record,) = gh.records()
        self.assertEqual((record['key'], record['source'], record.get('migrated')),
                         ('codex-implementer', 'label', True))
        self.assertIn('prima del comando `/devloop agent`', gh.answers()[0])
        self.assertEqual(gh.impl(), {'impl:codex'})
        d._do_implement(7)
        self.assertEqual(markdown.read_marker(gh.created[0]['body'], 'pr')['implementer'],
                         'codex-implementer')


class TrustTests(unittest.TestCase):
    def test_who_may_choose(self):
        cases = ((TRUSTED, TRUSTED, True), (SUPERVISOR, TRUSTED, True),
                 (SUPERVISOR, STRANGER, False), (COORDINATOR, TRUSTED, False),
                 (STRANGER, TRUSTED, False))
        for who, author, chosen in cases:
            with self.subTest(who=who, author=author), \
                    mock.patch.object(Dispatcher, '_supervisor_login', return_value=SUPERVISOR), \
                    mock.patch.object(Dispatcher, '_coordinator_login', return_value=COORDINATOR):
                gh, logs = ChoiceGH(author=author), []
                d = dispatcher(gh, logs=logs)
                gh.command('/devloop agent implementer codex', by=who)
                d._agent_choices()
                d._settle_choice(7)
                if chosen:
                    self.assertEqual(gh.records()[0]['by'], who)
                    self.assertEqual(gh.impl(), {'impl:codex'})
                else:
                    # Ignored and logged, once, as for capacity.
                    self.assertEqual(gh.records(), [])
                    self.assertEqual(gh.impl(), set())
                    ignored = [m for m in logs if 'ignored `/devloop agent`' in m]
                    self.assertEqual(len(ignored), 1, logs)
                    self.assertIn(who, ignored[0])


class TickTests(unittest.TestCase):
    def test_the_tick_answers_before_the_takeover(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        d = dispatcher(gh)
        d.tick()
        self.assertEqual(gh.records()[0]['key'], 'codex-implementer')
        self.assertEqual(markdown.read_marker(gh.created[0]['body'], 'pr')['implementer'],
                         'codex-implementer')

    def test_a_dry_run_writes_nothing(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        dispatcher(gh).tick(dry_run=True)
        self.assertEqual(gh.comments, [])

    def test_only_what_changed_is_read_again(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        d._agent_choices()
        with mock.patch.object(Dispatcher, '_settle_choice',
                               wraps=d._settle_choice) as settle:
            d._agent_choices()
            settle.assert_not_called()
            gh.add('impl:codex')
            d._agent_choices()
            settle.assert_called_once_with(7)
        self.assertEqual(gh.records()[0]['key'], 'codex-implementer')

    def test_an_answered_command_is_not_read_again(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        d._agent_choices()
        gh.command('/devloop agent implementer codex')
        d._agent_choices()
        self.assertEqual(len(gh.records()), 1)
        with mock.patch.object(Dispatcher, '_settle_choice',
                               wraps=d._settle_choice) as settle:
            d._agent_choices()
            settle.assert_not_called()

    def test_a_command_written_while_devloop_was_stopped_is_answered_at_the_start(self):
        # An issue without agent:ready nor impl: labels; the command is an hour older than the
        # start, far past the margin of the comments read again.
        gh = ChoiceGH()
        gh.labels[7], gh.events, gh.timeline = set(), [], []
        gh.command('/devloop agent implementer codex')
        gh.t += 3600
        d = dispatcher(gh)
        d._agent_choices()
        d._agent_choices()
        self.assertEqual([(r['key'], r['source']) for r in gh.records()],
                         [('codex-implementer', 'command')])
        self.assertEqual(gh.impl(), {'impl:codex'})

    def test_a_label_added_and_removed_between_two_ticks_is_answered(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        d = dispatcher(gh)
        d._agent_choices()
        self.assertEqual(gh.impl(), {'impl:codex'})
        # Between two ticks the labels end as they were.
        gh.add('impl:claude')
        gh.remove('impl:claude')
        d._agent_choices()
        self.assertEqual([(r['key'], r['source']) for r in gh.records()],
                         [('codex-implementer', 'command'), ('claude-implementer', 'label'),
                          ('', 'label')])
        self.assertEqual(gh.impl(), set())
        # The projection the dispatcher made is not read again as a change.
        with mock.patch.object(Dispatcher, '_settle_choice',
                               wraps=d._settle_choice) as settle:
            d._agent_choices()
            settle.assert_not_called()

    def test_a_label_removed_and_added_back_in_the_same_second_keeps_its_order(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        d = dispatcher(gh)
        d._settle_choice(7)
        when = gh.stamp()
        gh.remove('impl:codex', when=when)
        gh.add('impl:codex', when=when)
        records, labels = d._settle_choice(7)
        self.assertEqual([(r['key'], r.get('event')) for r in records],
                         [('codex-implementer', None), ('', 'unlabeled'),
                          ('codex-implementer', 'labeled')])
        self.assertEqual((labels, gh.impl()), ({'impl:codex'}, {'impl:codex'}))

    def test_a_command_and_a_label_of_the_same_second_keep_their_order(self):
        # The timeline orders the comments and the label events of the same second: the
        # latest of the two decides, whichever it is.
        for first, final in (('command', 'codex-implementer'), ('label', 'claude-implementer')):
            with self.subTest(first=first):
                gh = ChoiceGH()
                d = dispatcher(gh)
                d._agent_choices()
                when = gh.stamp()
                if first == 'command':
                    gh.command('/devloop agent implementer claude', when=when)
                    gh.add('impl:codex', when=when)
                else:
                    gh.add('impl:codex', when=when)
                    gh.command('/devloop agent implementer claude', when=when)
                d._agent_choices()
                self.assertEqual(agentchoice.current_key(gh.records()), final)
                self.assertEqual(gh.records()[-1]['source'],
                                 'label' if first == 'command' else 'command')
                self.assertEqual(gh.impl(), {agentchoice.label_of(final)})

    def test_the_events_after_the_migration_count_without_a_record(self):
        # The first tick makes the migration and writes nothing; the events after it are
        # requests like any other, even with no record yet on the issue.
        gh = ChoiceGH()
        d = dispatcher(gh)
        d._agent_choices()
        self.assertEqual(gh.records(), [])
        gh.command('/devloop agent implementer codex')
        gh.add('impl:claude')
        gh.remove('impl:claude')
        d._agent_choices()
        self.assertEqual([(r['key'], r['source'], r.get('event'), r.get('migrated'))
                          for r in gh.records()],
                         [('codex-implementer', 'command', None, None),
                          ('claude-implementer', 'label', 'labeled', None),
                          ('', 'label', 'unlabeled', None)])
        self.assertEqual(gh.impl(), set())

    def test_the_events_of_the_second_of_the_migration_are_replayed(self):
        # GitHub's time is to the second: the events after the first tick, but in the second
        # of the migration, are requests in their order, not reduced to the labels left.
        gh = ChoiceGH()
        d = dispatcher(gh)
        d._agent_choices()
        self.assertEqual(gh.records(), [])
        start = at(gh.t)
        gh.command('/devloop agent implementer codex', when=start)
        gh.add('impl:claude', when=start)
        gh.remove('impl:claude', when=start)
        d._agent_choices()
        self.assertEqual([(r['key'], r['source'], r.get('event'), r.get('migrated'))
                          for r in gh.records()],
                         [('codex-implementer', 'command', None, None),
                          ('claude-implementer', 'label', 'labeled', None),
                          ('', 'label', 'unlabeled', None)])
        self.assertEqual(gh.impl(), set())

    def test_the_migration_takes_the_labels_before_its_second(self):
        # A label added before the second of the migration is a label of before; a label of
        # that second is a request like any other, in its order.
        start = at(1000)
        cases = ((at(999), [('codex-implementer', True)]),
                 (start, [('codex-implementer', None)]))
        for when, expected in cases:
            with self.subTest(when=when):
                gh = ChoiceGH()
                gh.add('impl:codex', when=when)
                d = dispatcher(gh)
                d._agent_choices()
                self.assertEqual([(r['key'], r.get('migrated')) for r in gh.records()],
                                 expected)
                self.assertEqual(gh.impl(), {'impl:codex'})
        # A label added and removed in that second: both events are requests.
        events = [{'event': kind, 'label': 'impl:codex', 'by': TRUSTED, 'at': start}
                  for kind in ('labeled', 'unlabeled')]
        found = agentchoice.pending([], [], events, set(), start)
        self.assertEqual([(data['event'], data.get('migrated')) for *_, data in found],
                         [('labeled', None), ('unlabeled', None)])

    def test_a_restart_does_not_make_the_migration_again(self):
        # The time of the migration is kept in the state_dir: the events written while devloop
        # was stopped are requests like any other.
        with tempfile.TemporaryDirectory() as state:
            gh = ChoiceGH()
            dispatcher(gh, choice_start=ChoiceStart(state))._agent_choices()
            self.assertEqual(gh.records(), [])
            gh.command('/devloop agent implementer codex')
            gh.add('impl:claude')
            gh.remove('impl:claude')
            gh.t += 3600
            dispatcher(gh, choice_start=ChoiceStart(state))._agent_choices()
            self.assertEqual([r['key'] for r in gh.records()],
                             ['codex-implementer', 'claude-implementer', ''])
            self.assertEqual(gh.impl(), set())
            self.assertEqual(ChoiceStart(state).at('2099-01-01T00:00:00Z'), at(1000))

    def test_a_busy_issue_waits(self):
        gh = ChoiceGH()
        gh.command('/devloop agent implementer codex')
        d = dispatcher(gh)
        d._agent_choices(busy={7})
        self.assertEqual(gh.records(), [])
        d._agent_choices()
        self.assertEqual(len(gh.records()), 1)


class StatusTests(unittest.TestCase):
    def test_a_label_without_record_and_a_record_without_label(self):
        gh = ChoiceGH()
        d = dispatcher(gh)
        gh.command('/devloop agent implementer codex')
        d._settle_choice(7)
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, {'impl:claude'})])
        lines = d.choice_lines(snap, {})
        self.assertIn('implementer codex-implementer, source command, scope only #7', lines[0])
        self.assertEqual(lines[1:], [
            'issue #7: label impl:claude without an agent-choice record that chooses it: the '
            'next tick reads it as a request, or removes it',
            'issue #7: the agent-choice record chooses codex-implementer (source command, scope '
            'only #7) without its label impl:codex: the next tick adds it'])

    def test_the_source_label(self):
        gh = ChoiceGH()
        gh.add('impl:codex')
        d = dispatcher(gh)
        d._settle_choice(7)
        snap = Snapshot(prs=[], working_issues=[], ready_issues=[ready(7, {'impl:codex'})])
        self.assertEqual(len(d.choice_lines(snap, {})), 1)
        self.assertIn('implementer codex-implementer, source label, scope only #7',
                      d.choice_lines(snap, {})[0])


if __name__ == '__main__':
    unittest.main()
