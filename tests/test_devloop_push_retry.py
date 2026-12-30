"""devloop: a transient error of GitHub on the push of a step's branch (#645).

The push of an implementation, a fix or a sync is tried once more after a transient error of the
remote (a 5xx answer, a connection lost). When the second attempt fails too, the escalation is
``push_failed``, non-critical, and ``/devloop retry`` pushes again the commits of the turn already
done, without a new turn. Any other refusal of the remote stays a ``failure``, critical."""

import dataclasses
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devloop import markdown, supervision
from devloop.dispatch_actions import PendingPush, PendingPushes
from devloop.dispatcher import Dispatcher
from devloop.github import GitHubError
from devloop.planning import Action
from devloop.workspace import TransientPushError, Workspace, WorkspaceError, transient_push
from test_devloop import BASE, SHA1, SHA2, finding, fixed, implemented, norm, pr, raw_review
from test_devloop_conclave import NEEDS_OPERATOR, proposal, vote
from test_devloop_conclave_resume import DIFF, ResumeBase
from test_devloop_supervision import (AUTO, HUMAN, READY, REVIEW, STRICT, SUPER, Case,
                                      Identities, SupWS)

FIVE_XX = ('git push --force: remote: Internal Server Error\n'
           'To https://github.com/o/r.git\n'
           ' ! [remote rejected] HEAD -> agent/issue-7 (Internal Server Error)\n'
           'error: failed to push some refs to \'https://github.com/o/r.git\'')
LOST = ('git push --force: error: RPC failed; curl 56 Recv failure: Connection reset by peer\n'
        'fatal: the remote end hung up unexpectedly')
RULE = ('git push --force: remote: error: GH013: Repository rule violations found for '
        'refs/heads/agent/issue-7.\n'
        ' ! [remote rejected] HEAD -> agent/issue-7 (push declined due to repository rule '
        'violations)')


def git_error(message):
    """The error ``Workspace.push`` raises for ``message`` (``transient_push``)."""
    return TransientPushError(message) if transient_push(message) else WorkspaceError(message)


class PushWS(SupWS):
    """A workspace whose pushes fail, in order, with ``errors`` (None: a push that succeeds)."""

    def __init__(self, *errors):
        super().__init__()
        self.errors = [git_error(e) if isinstance(e, str) else e for e in errors]
        self.copies = []

    def push(self, path, branch, replace=False, auth=None, commit=None, lease=None):
        before = dict(self.remote)
        super().push(path, branch, replace, auth, commit, lease)
        if self.errors:
            error = self.errors.pop(0)
            if error is not None:
                self.remote = before  # a push that failed leaves the branch where it was
                raise error

    def commit_copy(self, name, commit, branch=None):
        self.copies.append((name, commit))
        return Path('/wt') / name

    def move_after_commit(self, paths=()):
        """Leave HEAD at a clean commit right after producing the candidate with ``paths``."""
        commit_all = self.commit_all

        def commit_then_move(*args, **kwargs):
            commit = commit_all(*args, **kwargs)
            self._head = 'e' * 40
            return commit

        self.commit_all = commit_then_move
        self.changed_files = lambda path, since=None, until='HEAD': paths if until == SHA2 else ()


class Restart:
    """A ``state_dir`` for the pushes kept, and a new dispatcher on it, with the same GitHub,
    checkout and runner: what ``devloop`` has after a restart (#645)."""

    def setUp(self):
        super().setUp()
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)

    def kept(self):
        return PendingPushes(self.state.name)

    def restarted(self):
        d = Dispatcher(self.cfg, self.gh, self.ws, self.runner, log=self.logs.append,
                       identities=Identities(self.gh), pending_pushes=self.kept())
        d.push_retry_pause = 0
        return d


class ClassificationTests(unittest.TestCase):
    def test_5xx_and_lost_connections_are_transient(self):
        for message in (FIVE_XX, LOST, 'remote: Bad Gateway', 'HTTP 503 Service Unavailable',
                        'fatal: unable to access \'https://github.com/o/r.git/\': The requested '
                        'URL returned error: 502',
                        'fatal: unable to access \'https://github.com/o/r.git/\': Could not '
                        'resolve host: github.com',
                        'git push --force: timed out after 600s'):
            with self.subTest(message=message):
                self.assertTrue(transient_push(message))

    def test_refusals_are_not_transient(self):
        for message in (RULE,
                        'remote: error: GH006: Protected branch update failed for '
                        'refs/heads/main.',
                        'remote: Permission to o/r.git denied to app[bot].\nfatal: unable to '
                        'access \'https://github.com/o/r.git/\': The requested URL returned '
                        'error: 403',
                        ' ! [rejected] HEAD -> agent/issue-7 (non-fast-forward)',
                        ' ! [rejected] HEAD -> agent/issue-7 (fetch first)',
                        # A refusal prevails over a sign of a transient error in the same text.
                        RULE + '\nremote: Internal Server Error',
                        '', None):
            with self.subTest(message=message):
                self.assertFalse(transient_push(message))

    def test_the_push_of_the_workspace_tells_them_apart(self):
        ws = Workspace.__new__(Workspace)
        for message, error in ((FIVE_XX, TransientPushError), (RULE, WorkspaceError)):
            with self.subTest(error=error.__name__):
                def git(*args, **kwargs):
                    raise WorkspaceError(message)
                ws._git = git
                with self.assertRaises(WorkspaceError) as ctx:
                    ws.push(Path('/wt/issue-7'), 'agent/issue-7', replace=True)
                self.assertIs(type(ctx.exception), error)
                self.assertIn('remote', str(ctx.exception))


class ImplementTests(Restart, Case):
    def start(self, cfg, *errors):
        d = self.make(cfg, implemented(), has_pr=False)
        self.ws = d.ws = PushWS(*errors)
        d.push_retry_pause = 0
        d.pending_pushes = self.kept()
        return d

    def test_after_a_restart_the_retry_still_pushes_without_a_turn(self):
        # Criterion 2 of #645 across a restart, or a `devloop tick` of its own: the push is
        # kept in state_dir.
        d = self.start(AUTO, FIVE_XX, FIVE_XX, None)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(len(self.runner.calls), 1)
        (kept,) = [self.kept().get(n) for n in self.kept().numbers()]
        self.assertEqual((kept.step, kept.number, kept.commit, kept.branch, kept.armed),
                         ('implement', 7, SHA2, 'agent/issue-7', False))
        again = self.restarted()
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(again), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(len(self.ws.pushes), 3)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.gh.labels[7], set())
        self.assertEqual(self.kept().numbers(), [])

    def test_the_first_implementation_push_checks_the_candidate_before_sending_it(self):
        d = self.start(AUTO)
        self.ws.move_after_commit(('.agents/example',))
        self.ws.branch_base = mock.Mock(wraps=self.ws.branch_base)
        self.tick(d)
        self.assertEqual(self.ws.pushes, [])
        self.assertEqual(self.escalations(7)[-1]['class'], 'protected_paths')
        self.assertEqual(self.ws.branch_base.call_args.args[1], SHA2)

    def test_one_5xx_then_a_push_opens_the_pr_without_an_escalation(self):
        # Criterion 1 of #645.
        d = self.start(AUTO, FIVE_XX, None)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(self.ws.pushes, [('agent/issue-7', True)] * 2)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(self.escalations(7), [])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.gh.labels[7], set())
        # The log of the dispatcher records the second attempt.
        log = '\n'.join(self.logs)
        self.assertIn('push of agent/issue-7 failed with a transient error of the remote', log)
        self.assertIn('Internal Server Error', log)
        self.assertIn('push of agent/issue-7 done at the second attempt', log)
        self.assertEqual(d.pending_pushes.numbers(), [])

    def test_two_5xx_escalate_a_retryable_push_and_the_retry_pushes_without_a_turn(self):
        # Criterion 2 of #645: the supervisor's retry in auto.
        d = self.start(AUTO, FIVE_XX, LOST, None)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(len(self.ws.pushes), 2)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[7], {SUPER})  # agent:ready went at the takeover
        record = self.escalations(7)[-1]
        self.assertEqual({k: record[k] for k in ('class', 'critical', 'to', 'step')},
                         {'class': 'push_failed', 'critical': False, 'to': 'supervisor',
                          'step': 'implement'})
        self.assertEqual(record['key']['step'], 'implement')
        body = self.gh.threads[7][-1]['body']
        self.assertIn('`push_failed`', body)
        self.assertIn(SHA2[:12], body)  # the commit kept
        self.assertIn('/devloop retry', body)
        self.assertEqual(len(self.runner.calls), 1)
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        # Only the push again: no new turn of the implementer, no new commit.
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(self.ws.pushes, [('agent/issue-7', True)] * 3)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.gh.labels[7], set())
        self.assertIn('the retry pushes ' + SHA2[:12] + ' again, without a new turn',
                      '\n'.join(self.logs))
        self.assertEqual(d.pending_pushes.numbers(), [])

    def test_the_operator_retry_pushes_without_a_turn_too(self):
        # In strict the escalation goes to the operator, still non-critical and with its step.
        d = self.start(STRICT, FIVE_XX, FIVE_XX, None)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(self.gh.labels[7], {HUMAN})
        record = self.escalations(7)[-1]
        self.assertEqual((record['class'], record['critical'], record['step']),
                         ('push_failed', False, 'implement'))
        self.gh.command(7, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.gh.created), 1)
        self.assertNotIn(HUMAN, self.gh.labels[7])

    def test_a_retry_whose_push_fails_again_is_a_new_push_failed(self):
        d = self.start(AUTO, FIVE_XX, FIVE_XX, FIVE_XX, FIVE_XX, None)
        self.tick(d)
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(len(self.ws.pushes), 4)
        self.assertEqual([r['class'] for r in self.escalations(7)], ['push_failed'] * 2)
        self.assertEqual(self.gh.labels[7], {SUPER})  # agent:ready went at the takeover
        # Kept again: the second retry pushes the same commit, still without a turn.
        self.gh.command(7, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['attempt'], 2)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.gh.created), 1)

    def test_a_worktree_gone_is_recreated_at_the_commit_kept(self):
        d = self.start(AUTO, FIVE_XX, FIVE_XX, None)
        self.tick(d)
        self.ws._head = SHA1  # the worktree moved, or was removed, meanwhile
        self.gh.command(7, '/devloop retry')
        self.tick(d)
        self.assertEqual(self.ws.copies, [('issue-7', SHA2)])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.gh.created), 1)

    def test_a_rule_of_the_branch_stays_a_critical_failure(self):
        # Criterion 3 of #645: no second attempt, and to the operator even in auto.
        d = self.start(AUTO, RULE, None)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[7], {HUMAN})
        record = self.escalations(7)[-1]
        self.assertEqual((record['class'], record['critical'], record['to']),
                         ('failure', True, 'operator'))
        self.assertNotIn('second attempt', '\n'.join(self.logs))
        self.assertEqual(d.pending_pushes.numbers(), [])

    def test_a_step_that_runs_again_drops_the_push_kept(self):
        # Without a retry (the operator put agent:ready back by hand) the step runs again with
        # a new turn, and the push kept is not used.
        d = self.start(AUTO, FIVE_XX, FIVE_XX, None)
        self.runner.outputs.append(implemented())
        self.tick(d)
        self.assertIn(7, d.pending_pushes.numbers())
        self.gh.labels[7] = {READY}
        d._do_implement(7)
        self.assertEqual(len(self.runner.calls), 2)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(d.pending_pushes.numbers(), [])
        self.assertIn('kept after a transient error is dropped', '\n'.join(self.logs))

    def test_the_retry_checks_the_protected_paths_again_before_its_push(self):
        # Advisory GHSA-3xpr-v9h8-27jh: the policy may have changed since the first push (a
        # new pin), and the commit kept is checked again over the same spans.
        d = self.start(AUTO, FIVE_XX, FIVE_XX, None)
        self.tick(d)
        # The merge base with the base branch, saved as a commit when it was checked.
        self.assertEqual(self.kept().get(7).data['checked'], [BASE])
        # The commit the checks verified is pushed, not whatever HEAD is.
        self.assertEqual(self.ws.pushed_commits, [SHA2, SHA2])
        self.ws.files = ['src/x.py', '.agents/mcp_config.json']
        self.gh.command(7, '/devloop retry')
        self.tick(d)
        self.assertEqual(len(self.ws.pushes), 2)  # no third push
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.escalations(7)[-1]['class'], 'protected_paths')
        self.assertIn('`.agents/mcp_config.json`', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_the_second_attempt_checks_the_protected_paths_again(self):
        d = self.start(AUTO, FIVE_XX, None)
        # The commit changes during the pause of the transient error.
        self.ws.changed_files = (lambda path, since=None, until='HEAD':
                                 ['.claude/settings.json'] if self.ws.pushes else [])
        self.tick(d)
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.escalations(7)[-1]['class'], 'protected_paths')

    def test_the_second_attempt_checks_the_commit_it_pushes_whatever_head_is(self):
        # Review of codex: the refspec sends the commit kept, and the check reads that one, not
        # HEAD of the worktree; a real repository in ``SparseWorktreeTests`` too.
        d = self.start(AUTO, FIVE_XX, None)
        moved = 'e' * 40
        push = self.ws.push

        def push_then_move(*args, **kwargs):
            try:
                return push(*args, **kwargs)
            except TransientPushError:
                self.ws._head = moved  # HEAD moves before the retry's check and push
                raise
        self.ws.push = push_then_move
        self.tick(d)
        self.assertEqual(self.ws._head, moved)
        self.assertEqual(set(d._ci_since), {SHA2})
        # The two protected-path checks bracket the generated-file listing.
        self.assertEqual(self.ws.ends, [SHA2, SHA2, SHA2])
        self.assertEqual(self.ws.pushed_commits, [SHA2, SHA2])
        self.assertEqual(len(self.gh.created), 1)

    def test_a_push_kept_without_the_record_of_its_checks_runs_the_step_again(self):
        # Kept by a version of devloop before the advisory: the step runs again, with a turn
        # and every check of the current policy.
        d = self.start(AUTO, FIVE_XX, FIVE_XX, None)
        self.runner.outputs.append(implemented())
        self.tick(d)
        kept = self.kept().get(7)
        del kept.data['checked']
        self.kept().put(kept)
        self.gh.command(7, '/devloop retry')
        self.tick(d)
        self.assertEqual(len(self.runner.calls), 2)
        self.assertIn('has no record of its checks', '\n'.join(self.logs))
        self.assertEqual(len(self.gh.created), 1)


RATE_LIMIT = 'gh: HTTP 403: API rate limit exceeded for installation ID 1'


def once(method, error, first=None, when=lambda: True):
    """``method``, whose first call once ``when()`` holds raises ``error`` after ``first``
    (called with its arguments): a simulated failure of GitHub, whatever its cause (#1160)."""
    calls = []

    def call(*args, **kwargs):
        if not calls and when():
            calls.append(None)
            if first is not None:
                first(*args, **kwargs)
            raise error
        return method(*args, **kwargs)
    return call


class PublicationTests(Restart, Case):
    """A GitHub error between the commit of a turn already tested and the end of its
    publication (#1160): the commit, its checks and the PR prepared are kept for a retry, which
    resumes them without a new turn, after the current checks, and opens one PR only."""

    def start(self, cfg=AUTO):
        d = self.make(cfg, implemented(), implemented(), has_pr=False)
        self.ws = d.ws = PushWS()
        d.push_retry_pause = 0
        d.pending_pushes = self.kept()
        self.gh.any_prs = {}
        return d

    def failed(self, d, pushes):
        """The tick whose publication failed with a GitHub error: a ``failure``, critical, to
        the operator, with the step and the key of its input, and the commit kept."""
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.pushes), pushes)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        record = self.escalations(7)[-1]
        self.assertEqual({k: record[k] for k in ('class', 'critical', 'to', 'step')},
                         {'class': 'failure', 'critical': True, 'to': 'operator',
                          'step': 'implement'})
        self.assertEqual(record['key']['step'], 'implement')
        body = self.gh.threads[7][-1]['body']
        self.assertIn(SHA2[:12], body)
        self.assertIn('/devloop retry', body)
        kept = self.kept().get(7)
        self.assertEqual((kept.commit, kept.branch, kept.key, kept.armed, kept.data['checked']),
                         (SHA2, 'agent/issue-7', record['key'], False, [BASE]))
        return kept

    def retry(self):
        """The operator's retry, on a dispatcher restarted."""
        again = self.restarted()
        self.gh.command(7, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(again), [('supervise', 7)])
        return again

    def opened(self, pushes):
        """One PR, opened with the commit of the only turn, and nothing kept."""
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'applied')
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(self.ws.pushed_commits, [SHA2] * pushes)
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(self.gh.created[0]['head'], 'agent/issue-7')
        self.assertEqual(markdown.read_marker(self.gh.created[0]['body'], 'pr')['issue'], 7)
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.gh.labels[7], set())
        self.assertEqual(self.kept().numbers(), [])

    def test_an_error_before_the_push_keeps_the_tested_commit_across_a_restart(self):
        # The check that reads GitHub before the push gets a limit of the API (Sicurgest #332).
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.assertIn('API rate limit', self.gh.threads[7][-1]['body'])
        self.retry()
        self.opened(pushes=1)
        self.assertIn('the retry pushes ' + SHA2[:12] + ' again, without a new turn',
                      '\n'.join(self.logs))

    def test_an_error_after_the_push_opens_the_pr_with_the_same_commit(self):
        d = self.start()
        # The read that completes the marker of the PR, after the push.
        self.gh.issue_comments = once(self.gh.issue_comments, GitHubError(RATE_LIMIT),
                                      when=lambda: bool(self.ws.pushes))
        self.failed(d, pushes=1)
        self.retry()
        self.opened(pushes=1)  # the branch is at the commit kept already: no new push
        self.assertIn('agent/issue-7 is already at ' + SHA2[:12], '\n'.join(self.logs))

    def test_a_branch_changed_after_the_push_stops_the_retry(self):
        # #1160, R1-1: the push reached the branch, the PR did not open, and someone pushed to
        # the branch during the wait: the retry does not overwrite it, nor opens a PR.
        d = self.start()
        self.gh.create_pr = once(self.gh.create_pr, GitHubError('gh: HTTP 502'))
        self.failed(d, pushes=1)
        self.ws.remote['agent/issue-7'] = 'f' * 40
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'f' * 40)
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        self.assertIn('is at ffffffffffff since the push of the commit kept',
                      self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_branch_deleted_after_the_push_stops_the_retry(self):
        d = self.start()
        self.gh.create_pr = once(self.gh.create_pr, GitHubError('gh: HTTP 502'))
        self.failed(d, pushes=1)
        del self.ws.remote['agent/issue-7']
        self.retry()
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertIn('is deleted since the push', self.gh.threads[7][-1]['body'])

    def test_the_branch_of_an_earlier_attempt_is_replaced_under_a_lease(self):
        # Before the push of the step the branch may hold an earlier attempt: the retry
        # replaces it, as the step does, only if it is still at the commit read.
        d = self.start()
        self.ws.remote['agent/issue-7'] = 'd' * 40
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        leases = []
        push = self.ws.push

        def leased(*args, **kwargs):
            leases.append(kwargs.get('lease'))
            return push(*args, **kwargs)
        self.ws.push = leased
        self.retry()
        self.assertEqual(leases, ['d' * 40])
        self.opened(pushes=1)

    def test_a_first_attempt_under_a_lease_that_reached_the_branch_is_not_repeated(self):
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        push = self.ws.push

        def lost(*args, **kwargs):
            push(*args, **kwargs)  # the branch got it, the answer was lost
            raise TransientPushError(LOST)
        self.ws.push = lost
        self.retry()
        self.opened(pushes=1)
        self.assertIn('the first attempt of the push of agent/issue-7 had reached it',
                      '\n'.join(self.logs))

    def lost_then_unread(self, d):
        """The push reaches the branch and its answer is lost; the read that would tell it
        fails too: the outcome of the push stays unknown (#1160, R2-1)."""
        push, read = self.ws.push, self.ws.remote_head

        def lost(*args, **kwargs):
            self.ws.push = push
            push(*args, **kwargs)
            raise TransientPushError(LOST)

        def unread(*args, **kwargs):
            if self.ws.push is push and self.ws.pushes:
                self.ws.remote_head = read
                raise TransientPushError(FIVE_XX)
            return read(*args, **kwargs)
        self.ws.push, self.ws.remote_head = lost, unread

    def test_a_branch_changed_after_a_push_of_unknown_outcome_stops_the_retry(self):
        # #1160, R2-1: an error before the push; the first retry's push reaches the branch, its
        # answer and the read after it fail; someone pushes during the wait: the second retry
        # does not overwrite it.
        d = self.start()
        self.ws.remote['agent/issue-7'] = 'd' * 40  # an earlier attempt
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.assertEqual(self.kept().get(7).data['lease'], 'd' * 40)
        self.lost_then_unread(d)
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], SHA2)
        kept = self.kept().get(7)
        self.assertEqual((kept.data.get('pushed'), kept.data['lease']), (None, 'd' * 40))
        self.ws.remote['agent/issue-7'] = 'f' * 40
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'f' * 40)
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        self.assertIn('is at ffffffffffff, and was at dddddddddddd when the publication',
                      self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_branch_created_after_a_first_push_of_unknown_outcome_stops_the_retry(self):
        # The same on the push of the step itself, on a branch that did not exist.
        d = self.start()
        self.lost_then_unread(d)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(self.escalations(7)[-1]['class'], 'push_failed')
        self.assertEqual(self.kept().get(7).data['lease'], '')
        self.ws.remote['agent/issue-7'] = 'f' * 40
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'f' * 40)
        self.assertEqual(self.gh.created, [])
        self.assertIn('is at ffffffffffff, and was absent when the publication',
                      self.gh.threads[7][-1]['body'])

    def test_a_branch_put_back_after_a_push_confirmed_by_the_retry_stops_the_next(self):
        # #1160, R3-1: the push of the step reaches the branch, its answer and the read after
        # it fail; the first retry finds the commit kept on the branch, and the PR gets an
        # error of GitHub; someone puts the branch back at the commit read at the start: the
        # second retry does not overwrite it, since the first confirmed the push.
        d = self.start()
        self.ws.remote['agent/issue-7'] = 'd' * 40  # an earlier attempt
        self.lost_then_unread(d)
        self.assertEqual(self.tick(d), [('implement', 7)])
        self.assertEqual(self.escalations(7)[-1]['class'], 'push_failed')
        self.assertEqual(self.ws.remote['agent/issue-7'], SHA2)
        kept = self.kept().get(7)
        self.assertEqual((kept.data.get('pushed'), kept.data['lease']), (None, 'd' * 40))
        self.gh.create_pr = once(self.gh.create_pr, GitHubError('gh: HTTP 502'))
        self.retry()
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.kept().get(7).data.get('pushed'), True)
        self.ws.remote['agent/issue-7'] = 'd' * 40
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'd' * 40)
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        self.assertIn('is at dddddddddddd since the push of the commit kept',
                      self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_push_of_unknown_outcome_that_reached_the_branch_opens_the_pr(self):
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.lost_then_unread(d)
        self.retry()
        self.retry()
        self.opened(pushes=1)
        self.assertIn('agent/issue-7 is already at ' + SHA2[:12], '\n'.join(self.logs))

    def test_a_push_of_unknown_outcome_that_did_not_reach_the_branch_is_repeated(self):
        d = self.start()
        self.ws.remote['agent/issue-7'] = 'd' * 40
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.ws.errors = [git_error(FIVE_XX), git_error(FIVE_XX)]
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'd' * 40)
        self.retry()
        self.opened(pushes=3)

    def test_a_branch_changed_before_any_push_stops_the_retry(self):
        # The branch read when the publication began is kept: an update during the wait is
        # not taken for the earlier attempt the step replaces.
        d = self.start()
        self.ws.remote['agent/issue-7'] = 'd' * 40
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.ws.remote['agent/issue-7'] = 'f' * 40
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'f' * 40)
        self.assertEqual(self.ws.pushes, [])
        self.assertEqual(self.gh.created, [])
        self.assertIn('is at ffffffffffff, and was at dddddddddddd',
                      self.gh.threads[7][-1]['body'])

    def test_a_branch_moved_between_the_read_and_the_push_is_not_overwritten(self):
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        read = self.ws.remote_head

        def moved(*args, **kwargs):
            head = read(*args, **kwargs)
            self.ws.remote['agent/issue-7'] = 'f' * 40  # someone pushes meanwhile
            return head
        self.ws.remote_head = moved
        self.retry()
        self.assertEqual(self.ws.remote['agent/issue-7'], 'f' * 40)
        self.assertEqual(self.ws.pushes, [])
        self.assertEqual(self.gh.created, [])
        self.assertIn('stale info', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_an_answer_lost_after_the_pr_was_created_opens_no_second_pr(self):
        d = self.start()

        def created(**kw):
            self.gh.created.append(kw)
            self.gh.any_prs = {100: {'number': 100, 'title': kw['title'], 'body': kw['body'],
                                     'labels': [], 'headRefName': kw['head'],
                                     'headRefOid': SHA2, 'author': {'login': 'brushtyler'},
                                     'isCrossRepository': False, 'state': 'OPEN'}}
        self.gh.create_pr = once(self.gh.create_pr, GitHubError('gh: timed out after 120s'),
                                 first=created)
        self.failed(d, pushes=1)
        self.retry()
        # No new push and no second PR: the PR open at the commit kept is recorded.
        self.opened(pushes=1)
        self.assertIn('PR #100 of agent/issue-7 is already open', '\n'.join(self.logs))

    def test_the_pr_of_the_commit_closed_during_the_wait_is_not_opened_again(self):
        # #1160, R1-2: the PR was created, its answer lost, and it was closed before the retry.
        d = self.start()

        def created(**kw):
            self.gh.created.append(kw)
            self.gh.any_prs = {100: {'number': 100, 'title': kw['title'], 'body': kw['body'],
                                     'labels': [], 'headRefName': kw['head'],
                                     'headRefOid': SHA2, 'author': {'login': 'brushtyler'},
                                     'isCrossRepository': False, 'state': 'CLOSED'}}
        self.gh.create_pr = once(self.gh.create_pr, GitHubError('gh: timed out after 120s'),
                                 first=created)
        self.failed(d, pushes=1)
        self.retry()
        self.assertEqual(len(self.gh.created), 1)
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        self.assertIn('PR #100 of the commit kept ' + SHA2[:12] + ' is closed',
                      self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_closed_pr_of_an_earlier_attempt_does_not_stop_the_retry(self):
        d = self.start()
        self.ws.remote['agent/issue-7'] = 'e' * 40  # the branch of the earlier attempt
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.gh.any_prs = {90: {'number': 90, 'title': 't', 'body': '', 'labels': [],
                                'headRefName': 'agent/issue-7', 'headRefOid': 'e' * 40,
                                'author': {'login': 'brushtyler'},
                                'isCrossRepository': False, 'state': 'CLOSED'}}
        self.retry()
        self.opened(pushes=1)

    def test_a_pr_of_the_branch_at_another_head_stops_the_retry(self):
        d = self.start()
        self.gh.create_pr = once(self.gh.create_pr, GitHubError('gh: HTTP 502'))
        self.failed(d, pushes=1)
        self.gh.any_prs = {100: {'number': 100, 'title': 't', 'body': '', 'labels': [],
                                 'headRefName': 'agent/issue-7', 'headRefOid': 'e' * 40,
                                 'author': {'login': 'brushtyler'},
                                 'isCrossRepository': False, 'state': 'OPEN'}}
        self.retry()
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(self.gh.labels[7], {HUMAN})
        self.assertIn('has PR #100 open at eeeeeeeeeeee', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_request_changed_since_refuses_the_retry_and_the_step_runs_again(self):
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.gh.say(7, 'brushtyler', 'Anche Y.')
        self.gh.command(7, '/devloop retry', login='brushtyler')
        again = self.restarted()
        self.assertEqual(self.tick(again), [('supervise', 7)])
        self.assertEqual(self.decisions(7)[-1]['outcome'], 'refused')
        self.assertIn('(`request`)', self.gh.threads[7][-1]['body'])
        self.assertEqual(self.gh.created, [])
        # The operator gives the issue back: a new turn, on the new request, drops the commit.
        self.gh.labels[7] = {READY}
        again._do_implement(7)
        self.assertEqual(len(self.runner.calls), 2)
        self.assertEqual(len(self.gh.created), 1)
        self.assertIn('kept after a transient error is dropped', '\n'.join(self.logs))
        self.assertEqual(self.kept().numbers(), [])

    def test_the_retry_applies_the_protected_paths_of_now(self):
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        self.ws.files = ['src/x.py', '.agents/mcp_config.json']  # a new policy, a new pin
        self.retry()
        self.assertEqual(self.ws.pushes, [])
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.escalations(7)[-1]['class'], 'protected_paths')
        self.assertEqual(self.kept().numbers(), [])

    def test_the_retry_checks_the_veto_again(self):
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        self.failed(d, pushes=0)
        with mock.patch.object(Dispatcher, '_push_vetoed', return_value=True) as vetoed:
            self.retry()
        self.assertEqual(vetoed.call_count, 1)
        self.assertEqual(self.ws.pushes, [])
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_request_kept_with_its_body_is_opened_as_it_is(self):
        # Kept before #1160, with the body built already.
        d = self.start()
        d._push_vetoed = once(d._push_vetoed, GitHubError(RATE_LIMIT))
        kept = self.failed(d, pushes=0)
        kept.data['pr'] = {'title': 't', 'body': 'b', 'attempt': None}
        self.kept().put(kept)
        self.retry()
        self.assertEqual([(c['title'], c['body']) for c in self.gh.created], [('t', 'b')])


class SyncTests(Restart, Case):
    """The push of a PR's step: a sync without conflicts, which runs no agent, and its retry."""

    def failed(self, *errors, landed=False):
        """The sync of PR #100 whose push failed twice for ``errors``, escalated. ``landed``:
        the push reached the branch anyway, whose head on GitHub is the merge kept (``SHA2``):
        its merge mode, read on a head that is not the snapshot's, is not computable, and the
        escalation goes to the operator."""
        d = self.make(AUTO)
        self.ws = d.ws = PushWS(*errors)
        self.ws.conflicts = ()
        d.push_retry_pause = 0
        d.pending_pushes = self.kept()
        p = pr(merge='conflict')
        self.gh.labels[100] = set(p.labels)
        with self.assertRaises(TransientPushError) as ctx:
            d._do_sync(p)
        if landed:
            self.gh.head = SHA2
        else:
            self.ws._head = SHA1  # the branch on GitHub did not move: the push failed
        d._escalate_failure(Action('sync', 100), p, ctx.exception)
        return d, p

    def test_the_first_sync_push_checks_the_merge_commit_before_sending_it(self):
        d = self.make(AUTO)
        self.ws = d.ws = PushWS()
        self.ws.conflicts = ()
        self.ws.move_after_commit(('.agents/example',))
        d._do_sync(pr(merge='conflict'))
        self.assertEqual(self.ws.pushes, [])
        self.assertEqual(self.escalations(100)[-1]['class'], 'protected_paths')

    def test_a_retry_after_a_restart_pushes_the_merge_already_made(self):
        self.failed(FIVE_XX, FIVE_XX, None)
        again = self.restarted()
        self.gh.command(100, '/devloop retry')
        self.assertEqual(self.tick(again), [('supervise', 100)])
        again._do_sync(pr(merge='conflict'))
        self.assertEqual(self.ws.copies, [('pr-100', SHA2)])
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(len(self.ws.pushes), 3)
        self.assertIn('Il merge locale non aveva conflitti.', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.kept().numbers(), [])

    def test_a_push_that_reached_github_is_recorded_by_the_retry_without_a_push(self):
        # Both attempts lost the connection, but the push reached the branch: its head is the
        # merge kept, and the retry records the sync with no new push.
        self.failed(LOST, LOST, landed=True)
        self.assertEqual(self.escalations(100)[-1]['class'], 'push_failed')
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(self.restarted()), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
        self.assertEqual(len(self.ws.pushes), 2)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertIn('Il merge locale non aveva conflitti.', self.gh.threads[100][-1]['body'])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertIn('had already reached agent/issue-7', '\n'.join(self.logs))
        self.assertEqual(self.kept().numbers(), [])

    def test_a_head_that_is_not_the_push_kept_still_refuses_the_retry(self):
        self.failed(LOST, LOST, landed=True)
        self.gh.head = 'f' * 40  # someone else's commit
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(self.restarted()), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'refused')
        self.assertEqual(self.gh.labels[100], {HUMAN})
        self.assertEqual(len(self.ws.pushes), 2)
        self.assertEqual(self.gh.records(100, 'sync'), [])
        self.assertEqual(self.kept().numbers(), [100])

    def test_the_retry_of_a_sync_pushes_the_merge_already_made(self):
        d, p = self.failed(FIVE_XX, FIVE_XX, None)
        record = self.escalations(100)[-1]
        self.assertEqual((record['class'], record['to'], record['step'], record['key']['head']),
                         ('push_failed', 'supervisor', 'sync', SHA1))
        self.assertEqual(self.gh.labels[100], {SUPER})
        self.gh.command(100, '/devloop retry')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {REVIEW})
        # The sync, planned again, pushes the merge it made, without merging again.
        d._do_sync(p)
        self.assertEqual(self.ws.copies, [('pr-100', SHA2)])
        self.assertEqual(len(self.ws.merge_authors), 1)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(len(self.ws.pushes), 3)
        self.assertIn('Il merge locale non aveva conflitti.', self.gh.threads[100][-1]['body'])
        self.assertEqual(d.pending_pushes.numbers(), [])


def changes():
    return pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                 [finding()]))])


class FixTests(Restart, Case):
    def test_the_first_fix_push_and_record_keep_the_checked_candidate(self):
        d = self.make(STRICT, fixed())
        self.ws = d.ws = PushWS()
        self.ws.move_after_commit()
        p = changes()
        self.gh.labels[100] = set(p.labels)
        d._do_fix(p)
        self.assertEqual(self.ws.pushed_commits, [SHA2])
        (record,) = self.gh.records(100, 'fix')
        self.assertEqual(record['head_sha'], SHA2)

    def test_the_first_fix_push_checks_the_candidate_before_sending_it(self):
        d = self.make(STRICT, fixed())
        self.ws = d.ws = PushWS()
        self.ws.move_after_commit(('.agents/example',))
        p = changes()
        self.gh.labels[100] = set(p.labels)
        d._do_fix(p)
        self.assertEqual(self.ws.pushed_commits, [])
        self.assertEqual(self.escalations(100)[-1]['class'], 'protected_paths')

    def failed(self, *errors, landed=False):
        """The fix of PR #100 whose push failed twice for ``errors``, escalated to the operator
        (``STRICT``). ``landed``: the push reached the branch anyway, whose head on GitHub is
        the commit kept (``SHA2``)."""
        d = self.make(STRICT, fixed())
        self.ws = d.ws = PushWS(*errors)
        d.push_retry_pause = 0
        d.pending_pushes = self.kept()
        p = changes()
        self.gh.labels[100] = set(p.labels)
        with self.assertRaises(TransientPushError) as ctx:
            d._do_fix(p)
        self.assertEqual(self.gh.records(100, 'fix'), [])  # nothing recorded before the push
        if landed:
            self.gh.head = SHA2
        else:
            self.ws._head = SHA1  # the branch on GitHub did not move: the push failed
        d._escalate_failure(Action('fix', 100), p, ctx.exception)
        return d, p

    def test_a_retry_after_a_restart_pushes_the_fix_and_records_it_without_a_turn(self):
        self.failed(FIVE_XX, FIVE_XX, None)
        again = self.restarted()
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(again), [('supervise', 100)])
        again._do_fix(changes())
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(len(self.ws.pushes), 3)
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual((fix['round'], fix['head_sha']), (1, SHA2))
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.kept().numbers(), [])

    def test_a_push_that_reached_github_is_recorded_by_the_retry_without_a_push(self):
        # Both attempts lost the connection, but the push reached the branch (#645): the
        # retry, refused before as a superseded input, records the fix.
        self.failed(LOST, LOST, landed=True)
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(self.restarted()), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.pushes), 2)
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual((fix['round'], fix['head_sha']), (1, SHA2))
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(self.kept().numbers(), [])

    def test_a_github_error_on_the_record_after_the_push_is_completed_by_the_retry(self):
        # #1160: the push reached the branch, the record of the fix got an error of GitHub.
        d = self.make(STRICT, fixed())
        self.ws = d.ws = PushWS()
        d.pending_pushes = self.kept()
        d._publish_fix_record = once(d._publish_fix_record, GitHubError(RATE_LIMIT))
        p = changes()
        self.gh.labels[100] = set(p.labels)
        with self.assertRaises(GitHubError) as ctx:
            d._do_fix(p)
        self.assertEqual(ctx.exception.kept_push, SHA2)
        self.assertEqual(self.kept().get(100).commit, SHA2)
        self.gh.head = SHA2
        d._escalate_failure(Action('fix', 100), p, ctx.exception)
        record = self.escalations(100)[-1]
        self.assertEqual((record['class'], record['step'], record['key']['head']),
                         ('failure', 'fix', SHA1))
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(self.restarted()), [('supervise', 100)])
        self.assertEqual(self.decisions(100)[-1]['outcome'], 'applied')
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.pushes), 1)
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual(fix['head_sha'], SHA2)
        self.assertEqual(self.kept().numbers(), [])

    def test_the_retry_of_a_fix_pushes_its_commit_and_records_it_without_a_turn(self):
        d, p = self.failed(FIVE_XX, FIVE_XX, None)
        record = self.escalations(100)[-1]
        self.assertEqual((record['class'], record['critical'], record['step'], record['resume']),
                         ('push_failed', False, 'fix', 'agent:changes'))
        self.gh.command(100, '/devloop retry', login='brushtyler')
        self.assertEqual(self.tick(d), [('supervise', 100)])
        self.assertEqual(self.gh.labels[100], {'agent:changes'})
        # The fix, planned again, pushes the commit of its turn and records it.
        d._do_fix(p)
        self.assertEqual(len(self.runner.calls), 1)
        self.assertEqual(len(self.ws.commits), 1)
        self.assertEqual(len(self.ws.pushes), 3)
        (fix,) = self.gh.records(100, 'fix')
        self.assertEqual(fix['round'], 1)
        self.assertEqual(self.gh.labels[100], {REVIEW})
        self.assertEqual(d.pending_pushes.numbers(), [])


class VetoTests(ResumeBase):
    def test_a_veto_written_during_the_pause_stops_the_second_attempt(self):
        # Nothing produced with a vetoed resolution is published (#142), not even by the second
        # attempt of a push (#645).
        cid = self.unanimous_issue(implemented(), diff=DIFF)
        errors, push = [git_error(FIVE_XX)], self.ws.push

        def failing(path, branch, replace=False, auth=None, commit=None, lease=None):
            push(path, branch, replace, auth, commit, lease)
            if errors:
                raise errors.pop(0)

        self.ws.push = failing
        self.d.push_retry_pause = 0

        def pause(seconds):
            self.gh.say(7, '/devloop veto', 'brushtyler')

        with mock.patch('devloop.dispatch_actions.time.sleep', pause):
            self.d._do_conclave(7)
        self.assertEqual(len(self.ws.pushes), 1)
        self.assertEqual(self.gh.created, [])
        self.assertEqual(self.gh.labels[7], {NEEDS_OPERATOR})
        (escalation,) = self.escalations(7)
        self.assertEqual((escalation['class'], escalation['veto_of']), ('conclave_veto', cid))
        self.assertIn('second attempt of the push of agent/issue-7 not made', '\n'.join(self.logs))
        self.assertEqual(self.d.pending_pushes.numbers(), [])

    def landed_fix(self):
        """PR #100 whose fix, run with the resolution of a unanimous conclave, lost the
        connection on both attempts of its push, which reached the branch anyway: escalated as
        ``push_failed``, its commit kept. Returns the conclave comment and the PR."""
        self.make(proposal(), vote(), vote(), fixed())
        self.block_pr()
        self.run_conclave()
        cid = self.conclave_comment(100)
        self.d._do_conclave(self.target())
        errors, push = [git_error(LOST), git_error(LOST)], self.ws.push

        def failing(path, branch, replace=False, auth=None, commit=None):
            push(path, branch, replace, auth, commit)
            if errors:
                raise errors.pop(0)

        self.ws.push = failing
        self.d.push_retry_pause = 0
        p = pr(labels=['agent:changes'], reviews=[norm(raw_review('request_changes',
                                                                  [finding()]))])
        self.gh.labels[100] = set(p.labels)
        with self.assertRaises(TransientPushError) as ctx:
            self.d._do_fix(p)
        (kept,) = [self.d.pending_pushes.get(n) for n in self.d.pending_pushes.numbers()]
        self.gh.head = kept.commit  # the push reached the branch
        self.d._escalate_failure(Action('fix', 100), p, ctx.exception)
        self.assertEqual(self.escalations(100)[-1]['class'], 'push_failed')
        return cid, p

    def fixes(self):
        return [c for c in self.gh.thread.get(100, []) if markdown.read_marker(c['body'], 'fix')]

    def test_a_veto_before_a_retry_completes_a_landed_push_publishes_nothing(self):
        # The retry finds the push already on the branch (#645): a veto written after the push
        # suspends the step, as before any other publication of the resolution's work (#142).
        cid, p = self.landed_fix()
        arm = self.d._arm_pending_push

        def armed(*args):
            pending = arm(*args)
            self.gh.say(7, '/devloop veto', 'brushtyler')
            return pending

        self.d._arm_pending_push = armed
        self.gh.say(100, '/devloop retry', 'brushtyler')
        self.d._do_supervise(pr(labels=[NEEDS_OPERATOR]))
        self.assertEqual(self.fixes(), [])
        self.assertEqual(self.gh.labels[100], {NEEDS_OPERATOR})
        self.assertEqual([(e['class'], e.get('veto_of')) for e in self.escalations(100)][-1],
                         ('conclave_veto', cid))
        self.assertEqual(self.d.pending_pushes.numbers(), [])

    def test_a_veto_before_the_fix_completes_a_landed_push_publishes_nothing(self):
        # The same push completed by the fix the retry planned again (``_resume_push``).
        cid, p = self.landed_fix()
        self.d._arm_pending_push(100, 'fix', {'head': p.head_sha})
        self.gh.say(7, '/devloop veto', 'brushtyler')
        self.d._do_fix(dataclasses.replace(p, head_sha=self.gh.head))
        self.assertEqual(self.fixes(), [])
        self.assertEqual(self.gh.labels[100], {NEEDS_OPERATOR})
        self.assertEqual([(e['class'], e.get('veto_of')) for e in self.escalations(100)][-1],
                         ('conclave_veto', cid))
        self.assertEqual(self.d.pending_pushes.numbers(), [])


def kept_push(number=7, **changes):
    fields = dict(step='implement', number=number, key={'step': 'implement'}, name='issue-7',
                  path='/wt/issue-7', commit=SHA2, branch='agent/issue-7', agent='claude',
                  data={'conclave': None, 'pr': {'title': 't', 'body': 'b', 'attempt': None}},
                  replace=True)
    fields.update(changes)
    return PendingPush(**fields)


class StoreTests(unittest.TestCase):
    """The pushes kept in ``state_dir`` (#645, ``PendingPushes``)."""

    def setUp(self):
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)
        self.file = Path(self.state.name) / PendingPushes.FILE

    def test_a_push_kept_survives_a_new_store(self):
        PendingPushes(self.state.name).put(kept_push())
        self.assertEqual(PendingPushes(self.state.name).get(7), kept_push())
        self.assertTrue(PendingPushes(self.state.name).drop(7))
        self.assertIsNone(PendingPushes(self.state.name).get(7))
        self.assertEqual(json.loads(self.file.read_text()), {})

    def test_an_entry_that_is_not_valid_counts_as_missing(self):
        for entry in ({'step': 'implement'}, [], dict(vars(kept_push()), step='review'),
                      dict(vars(kept_push()), commit='')):
            with self.subTest(entry=entry):
                self.file.write_text(json.dumps({'7': entry}))
                self.assertIsNone(PendingPushes(self.state.name).get(7))
        self.file.write_text('not json')
        self.assertEqual(PendingPushes(self.state.name).numbers(), [])

    def test_a_push_that_cannot_be_written_lasts_in_the_process(self):
        store = PendingPushes(self.state.name)
        with mock.patch.object(PendingPushes, '_store', side_effect=OSError('full')):
            self.assertFalse(store.put(kept_push()))
            self.assertEqual(store.get(7), kept_push())
            self.assertIsNone(PendingPushes(self.state.name).get(7))
        store.put(kept_push(number=8))
        with mock.patch.object(PendingPushes, '_store', side_effect=OSError('full')):
            self.assertFalse(store.drop(8))
        # Dropped in this process, even if the file still has it.
        self.assertIsNone(store.get(8))
        self.assertIsNotNone(PendingPushes(self.state.name).get(8))

    def test_without_state_dir_it_lasts_in_memory(self):
        store = PendingPushes()
        self.assertTrue(store.put(kept_push()))
        self.assertEqual(store.numbers(), [7])
        store.drop(7)
        self.assertEqual(store.numbers(), [])


class ClassTests(unittest.TestCase):
    def test_push_failed_is_non_critical_and_retryable(self):
        self.assertFalse(supervision.critical(supervision.PUSH_FAILED))
        self.assertIn(supervision.PUSH_FAILED, supervision.RETRY_CLASSES)
        self.assertIn('GitHub', supervision.describe('push_failed', 'en'))
        self.assertIn('GitHub', supervision.describe('push_failed', 'it'))

    def test_the_escalation_comment_names_the_class(self):
        body = markdown.render_escalation('x', cls='push_failed')
        self.assertIn('`push_failed`', body)


if __name__ == '__main__':
    unittest.main()
