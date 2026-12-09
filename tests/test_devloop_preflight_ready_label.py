"""devloop: the readiness check's prompt says who added the latest ``agent:ready`` (#883).

A trusted user's label is the operator's decision to queue the issue: a sentence of the issue
that asks to wait for the operator is then satisfied, not a gap. The supervisor's and the
coordinator's labels are not a decision of the operator, and no label stands for the decisions
reserved to the operator (the trust policy, #595, #607, #644, and the ADRs).
"""

import unittest

from devloop.dispatch_preflight import (COORDINATOR_ROLE, OTHER_ROLE, SUPERVISOR_ROLE,
                                        TRUSTED_ROLE, format_ready_label)
import test_devloop_preflight as preflight_tests
import test_devloop_preflight_recheck as recheck_tests
import test_devloop_supervisor_authorization as authorization_tests
from test_devloop_coordinator import COORDINATOR, coordinated
from test_devloop_preflight import checked
from test_devloop_supervision import SUPERVISOR_LOGIN

READY = 'agent:ready'
AT = '2026-12-06T09:34:00Z'
OPERATOR_DECISION = 'is the decision of the operator to queue the issue'
NOT_OPERATOR = 'It is not a decision of the operator'


def flat(text):
    return ' '.join(text.split())


def section(prompt):
    """The section "Who queued the issue" of a readiness check's prompt."""
    return flat(prompt[prompt.index('## Who queued the issue'):])


class FormatTests(unittest.TestCase):
    def test_a_trusted_users_label_is_the_operators_decision(self):
        text = flat(format_ready_label(READY, ('brushtyler', AT, TRUSTED_ROLE)))
        for words in (f'The latest `{READY}` was added by brushtyler, a trusted user, at {AT}.',
                      OPERATOR_DECISION, 'is satisfied, and is not a gap'):
            self.assertIn(words, text)
        self.assertNotIn(NOT_OPERATOR, text)

    def test_the_labels_of_the_roles_and_of_others_are_not(self):
        for role, who in ((SUPERVISOR_ROLE, "the supervisor's identity"),
                          (COORDINATOR_ROLE, "the coordinator's identity"),
                          (OTHER_ROLE, 'neither a trusted user')):
            with self.subTest(role=role):
                text = flat(format_ready_label(READY, ('someone[bot]', AT, role)))
                self.assertIn(f'added by someone[bot], {who}', text)
                self.assertIn(NOT_OPERATOR, text)
                self.assertIn('is not satisfied by this label', text)
                self.assertNotIn(OPERATOR_DECISION, text)

    def test_without_a_label_no_decision_is_recorded(self):
        text = flat(format_ready_label(READY, None))
        self.assertIn(f'devloop found no `{READY}` on the issue', text)
        self.assertNotIn(OPERATOR_DECISION, text)


class TrustedLabelTests(unittest.TestCase):
    make = preflight_tests.PreflightTests.make

    def test_the_prompt_names_the_trusted_author_of_the_label_and_its_role(self):
        d = self.make(checked(True))
        d.tick()
        prompt = self.runner.calls[0][3]
        text = section(prompt)
        self.assertIn('The latest `agent:ready` was added by brushtyler, a trusted user, at '
                      '2026-11-13T10:00:00Z.', text)
        self.assertIn(OPERATOR_DECISION, text)
        self.assertNotIn(NOT_OPERATOR, text)
        # The rule of the gaps: the label satisfies a wait for the operator, and nothing else.
        gaps = flat(prompt[prompt.index('## Gaps'):prompt.index('## Size and split')])
        for words in ('A trusted user\'s label is the decision of the operator to queue the issue',
                      'asks to wait for the operator before it is queued is then satisfied, and '
                      'is not a gap',
                      'The label of the supervisor or of the coordinator is not a decision of the '
                      'operator',
                      'the decisions reserved to the operator above, the trust policy and the ADRs '
                      'still need their own decision of the operator'):
            self.assertIn(words, gaps)


class RoleLabelTests(authorization_tests.Case):
    """An issue the supervisor proposed, queued by a role with the supervisor's reason (#943):
    the prompt names that role, and never presents its label as the operator's."""

    def prompt_after_ready(self, login):
        d = self.make(coordinated(recheck_tests.CFG))
        self.reason()
        self.gh.ready(login)
        self.check(d)
        return self.runner.calls[-1][3]

    def test_the_supervisors_label_is_not_the_operators_decision(self):
        text = section(self.prompt_after_ready(SUPERVISOR_LOGIN))
        self.assertIn(f'added by {SUPERVISOR_LOGIN}, the supervisor\'s identity, at', text)
        self.assertIn(NOT_OPERATOR, text)
        self.assertNotIn(OPERATOR_DECISION, text)
        self.assertNotIn('a trusted user, at', text)

    def test_the_coordinators_label_is_not_the_operators_decision(self):
        text = section(self.prompt_after_ready(COORDINATOR))
        self.assertIn(f'added by {COORDINATOR}, the coordinator\'s identity, at', text)
        self.assertIn(NOT_OPERATOR, text)
        self.assertNotIn(OPERATOR_DECISION, text)

    def test_the_operators_label_on_a_proposal_of_the_supervisor_is_its_decision(self):
        # #869: the supervisor's proposal waits for the operator, who adds agent:ready.
        text = section(self.prompt_after_ready('brushtyler'))
        self.assertIn('added by brushtyler, a trusted user, at', text)
        self.assertIn(OPERATOR_DECISION, text)


if __name__ == '__main__':
    unittest.main()
