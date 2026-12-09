"""devloop: the closure of the findings of an ``open_findings`` escalation is the operator's (ADR
0013, point 1); the coordinator's closure (#606) was removed with the role (ADR 0013, step 5,
#965).

An approval that leaves open findings no agent can close any more sends the PR to
``agent:needs-operator`` with the class ``open_findings``. A trusted user closes them with
``/devloop finding <round/reviewer/ID> resolved|withdrawn <reason>`` and puts the PR back in
``agent:review``, where the recorded approval is applied again. The supervisor's closure is
refused with the reason, but for the withdrawal of an integrity finding (#820, #945). The
coordinator's identity, even when a configuration still names it, closes nothing: its
``/devloop finding`` is no longer a delegated command and is refused as such. The closures of
the coordinator the dispatcher recorded before still count, as history; the daily summary no
longer lists them.
"""

import dataclasses
import unittest

from devloop import markdown, report, review, supervision
from devloop.context import _open_findings_reason
from devloop.ledger import Ledger
from test_devloop import CFG, IMPL, REV, SHA1, finding, raw_review, receipt
from test_devloop_coordinator import COORDINATOR, coordinated
from test_devloop_report import TRUST, ReportGH
from test_devloop_supervision import HUMAN, REVIEW, SUPERVISOR, SUPERVISOR_LOGIN, Case, header

# A reviewer other than the one of the later round: its finding is no agent's to close then.
OTHER = next(k for k in sorted(CFG.agents) if k not in (IMPL, REV))
KEY = f'1/{OTHER}/R1-1'
REASON = 'il controllo è già nel chiamante, vedi x.py:3'
READY = 'agent:ready-to-merge'
# The supervisor's identity, the app of its agent (``SUPERVISOR_LOGIN``), outside merge mode
# ``auto``: an escalation to the operator does not depend on it.
SUPERVISED = dataclasses.replace(CFG, supervisor=SUPERVISOR)
# The same with the coordinator's identity, as ``[roles.coordinator]`` gave it before #938
# refused the table.
CO = coordinated(SUPERVISED)


def reviewed(reviewer, raw, previous_open=(), round_no=1, head=SHA1):
    record = review.normalize_review(raw, previous_open=list(previous_open), round_no=round_no,
                                     max_rounds=3, head_sha=head, ci='pass', reviewer=reviewer)
    record['receipt'] = receipt(head=head)
    return record


def first_round(**raw):
    """Round 1: ``OTHER`` asks for changes with one finding, ``KEY``."""
    return reviewed(OTHER, raw_review(raw.pop('verdict', 'request_changes'),
                                      raw.pop('blocking', [finding()]), **raw))


def approval():
    """Round 1 and the approval of round 2, which leaves ``KEY`` open."""
    first = first_round()
    return first, reviewed(REV, raw_review('approve'), review.open_findings([first]), round_no=2)


class FindingCase(Case):
    def make(self, cfg=SUPERVISED, *outputs):
        d = super().make(cfg, *outputs)
        d.ledger = Ledger(self.gh)
        self.ws.tree = lambda path: 'e' * 40
        return d

    def record(self, record):
        # The supervisor's agent signs with its app in these tests; the others with the ambient
        # (trusted) login.
        login = SUPERVISOR_LOGIN if record['reviewer'] == SUPERVISOR else 'brushtyler'
        self.gh.say(100, login, markdown.publishable('review', 'review', record))

    def escalated(self, *records):
        """The thread of PR #100 with ``records``, escalated ``open_findings`` as the
        dispatcher does when an approval leaves findings of other owners open."""
        for record in records:
            self.record(record)
        self.gh.labels[100] = {HUMAN}
        left = review.open_findings(list(records))
        self.gh.say(100, 'brushtyler', markdown.render_escalation(
            _open_findings_reason(left), cls='open_findings'))

    def close(self, d, text, login):
        self.gh.command(100, text, login=login)
        return self.tick(d)

    def closures(self):
        return [c for r in self.gh.records(100, 'finding') for c in r['closed']]

    def trace(self):
        return ' '.join([c['body'] for c in self.gh.threads[100]
                         if markdown.read_marker(c['body'], 'supervision')][-1].split())

    def refused(self, d, text, why, login):
        self.assertEqual(self.close(d, text, login), [('supervise', 100)])
        decision = self.decisions(100)[-1]
        self.assertEqual((decision['command'], decision['by'], decision['outcome']),
                         ('finding', login, 'refused'))
        self.assertIn(why, self.trace())
        self.assertEqual(self.closures(), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})
        return decision


class PerimeterTests(unittest.TestCase):
    def test_the_closure_and_the_vote_are_no_longer_delegated_to_the_coordinator(self):
        for command in ('finding', 'vote'):
            with self.subTest(command=command):
                self.assertNotIn(command, supervision.COORDINATOR_DELEGATED)
                self.assertEqual(supervision.coordinator_refusal(command)[0],
                                 'not delegated to the coordinator')
        # Not a supervisor's command: a trusted user's line stays the operator's closure.
        self.assertNotIn('finding', supervision.COMMANDS)

    def test_a_closure_of_the_coordinator_recorded_before_still_counts(self):
        # History: the record the dispatcher wrote for the coordinator's closure (#606) is still
        # read, and still closes the finding, so that it does not open again.
        entry = {'key': KEY, 'status': 'resolved', 'by': 'coordinator', 'author': COORDINATOR,
                 'reason': REASON, 'head_sha': SHA1}
        body = markdown.render_supervision(
            {'command': 'finding', 'by': COORDINATOR, 'reason': 'x', 'comment': 1,
             'outcome': 'closed'}, 't', records=[('finding', {'closed': [entry]})])
        self.assertEqual(markdown.read_marker(body, 'finding'), {'closed': [entry]})
        self.assertEqual(markdown.read_marker(body, 'supervision')['outcome'], 'closed')
        # Its record still spends the command it answered.
        self.assertTrue(supervision.recorded_command('finding', 'closed'))
        # Like the operator's, it closes a finding of any owner.
        self.assertEqual(review.open_findings([first_round()], [entry]), [])


class CoordinatorTests(FindingCase):
    """The coordinator's ``/devloop finding`` closes nothing since #965, even with a
    configuration that still names its identity."""

    def test_its_closure_on_the_escalation_is_refused_and_closes_nothing(self):
        d = self.make(CO, raw_review('approve'))
        self.escalated(*approval())
        self.refused(d, f'/devloop finding {KEY} withdrawn {REASON}',
                     '`/devloop finding` non è tra i comandi delegati al coordinatore',
                     login=COORDINATOR)
        # Spent: answered once, and the PR stays with the operator.
        self.assertEqual(self.tick(d), [])
        self.assertEqual(len(self.decisions(100)), 1)
        self.assertEqual(self.runner.calls, [])

    def test_back_in_review_its_line_is_no_operator_closure(self):
        d = self.make(CO)
        self.escalated(*approval())
        self.gh.say(100, COORDINATOR, f'/devloop finding {KEY} withdrawn {REASON}')
        self.gh.labels[100] = {REVIEW}
        (found,) = [p for p in d.snapshot().prs if p.number == 100]
        self.assertEqual(found.commands, [])
        self.tick(d)
        self.assertEqual(self.closures(), [])


class OperatorTests(FindingCase):
    """ADR 0013, point 1 (#945): the closure of findings on an ``open_findings`` escalation is
    the operator's, never the supervisor's."""

    def test_the_supervisors_closure_is_refused_with_the_reason(self):
        # The same with a configuration that still names the coordinator's identity.
        for name, cfg in (('without the coordinator', SUPERVISED), ('with the coordinator', CO)):
            with self.subTest(name):
                d = self.make(cfg)
                self.escalated(*approval())
                decision = self.refused(
                    d, f'/devloop finding {KEY} withdrawn {REASON}',
                    'chiudere i finding su un\'escalation spetta all\'operatore, mai al '
                    'supervisore (ADR 0013, punto 1)', login=SUPERVISOR_LOGIN)
                self.assertEqual(decision['class'], 'open_findings')
                self.assertIn('un utente fidato chiude gli altri con `/devloop finding`',
                              self.trace())
                # Spent: answered once.
                self.assertEqual(self.tick(d), [])
                self.assertEqual(len(self.decisions(100)), 1)

    def test_a_closure_from_an_untrusted_identity_closes_nothing(self):
        # Not a command of the escalation, and back in review no operator's closure either.
        d = self.make()
        self.escalated(*approval())
        self.assertEqual(self.close(d, f'/devloop finding {KEY} resolved {REASON}',
                                    login='someone-else'), [])
        self.assertEqual(self.decisions(100), [])
        self.assertEqual(self.closures(), [])
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.labels[100] = {REVIEW}
        (found,) = [p for p in d.snapshot().prs if p.number == 100]
        self.assertEqual(found.commands, [])
        self.tick(d)
        self.assertEqual(self.closures(), [])

    def test_an_integrity_withdrawal_of_the_supervisor_is_not_refused_here(self):
        d = self.make()
        integrity = f'/devloop finding 1/{review.INTEGRITY}/R1-1 withdrawn {REASON}'
        self.assertFalse(d._supervisor_closure(SUPERVISOR_LOGIN, header() + '\n' + integrity))
        # Mixed with another finding, the comment is refused whole.
        self.assertTrue(d._supervisor_closure(
            SUPERVISOR_LOGIN, header() + f'\n{integrity}\n/devloop finding {KEY} withdrawn x'))
        # A `resolved` is a near miss of the supervisor's form, answered there.
        self.assertFalse(d._supervisor_closure(
            SUPERVISOR_LOGIN, header() + f'\n/devloop finding {KEY} resolved {REASON}'))
        # Only the supervisor's identity.
        self.assertFalse(d._supervisor_closure(
            'brushtyler', f'/devloop finding {KEY} withdrawn {REASON}'))

    def test_the_operators_closure_counts(self):
        d = self.make(SUPERVISED, raw_review('approve'))
        self.escalated(*approval())
        # The operator's line, in person: no command of the escalation, nothing refused.
        self.gh.say(100, 'brushtyler', f'/devloop finding {KEY} withdrawn {REASON}')
        self.assertEqual(self.tick(d), [])
        self.assertEqual(self.decisions(100), [])
        # Back in review, it is the operator's closure, applied with the recorded approval.
        self.gh.labels[100] = {REVIEW}
        self.tick(d)
        self.assertEqual(self.closures(), [{'key': KEY, 'status': 'withdrawn',
                                            'by': review.OPERATOR, 'author': 'brushtyler',
                                            'reason': REASON, 'head_sha': SHA1}])
        # No finding left open: the recorded approval is applied, without a new review.
        self.tick(d)
        self.assertEqual(self.gh.labels[100], {READY})
        self.assertEqual(self.runner.calls, [])


class SummaryTests(unittest.TestCase):
    def test_the_daily_summary_no_longer_lists_the_coordinators_closures(self):
        gh = ReportGH()
        dispatcher = TRUST.writers['dispatcher']
        entry = {'key': KEY, 'status': 'withdrawn', 'by': 'coordinator', 'author': COORDINATOR,
                 'reason': REASON, 'head_sha': SHA1}
        gh.add(12, dispatcher, markdown.render_supervision(
            {'command': 'finding', 'by': COORDINATOR, 'reason': 'x', 'comment': 1,
             'outcome': 'closed', 'class': 'open_findings'}, 't',
            records=[('finding', {'closed': [entry]})]), '2026-11-24T10:00:00Z')
        # A refused command closes nothing, and the summary does not list it here either.
        gh.add(12, dispatcher, markdown.render_supervision(
            {'command': 'finding', 'by': COORDINATOR, 'reason': 'x', 'comment': 2,
             'outcome': 'refused'}, 't'), '2026-11-24T11:00:00Z')
        day = report.parse_day('2026-11-24')
        s = report.Records(gh, TRUST, day, day, CFG.agents, 'Italian').summary(day)
        self.assertTrue(s.empty())
        self.assertNotIn('coordinatore', report.render(s))


if __name__ == '__main__':
    unittest.main()
