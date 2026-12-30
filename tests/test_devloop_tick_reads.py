"""devloop: the reads of GitHub reused within the reads of a tick (#1162, part 3 of #1159).

A tick that plans reads the lists and the threads it needs once while no write of the tick
changes them (``tickreads.TickReads``); the actions, with their reads again before a merge or a
start, read GitHub themselves. The tests count the calls that reach the in-memory GitHub in a
simulated tick, with the reuse and without it (``REUSED`` empty: the reads as before #1162)."""

import collections
import contextlib
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from devloop import markdown, tickreads
from devloop.agentdefault import Store
from devloop.dispatcher import Dispatcher, Workers
from devloop.github import GitHubError, GitHubUncertain
from devloop.planning import Action
from devloop.ports import PORTS, port_methods
from devloop.tickreads import READS, REUSED, WRITES, TickReads

from helpers.devloop_fakes import PORT_METHODS
from test_devloop import CFG, FakeRunner, FakeWS, finding, implemented, norm, raw_review
from test_devloop_agent_choice import ChoiceGH
from test_devloop_agent_choice import dispatcher as choice_dispatcher
from test_devloop_agent_default import REPORT, DefaultGH
from test_devloop_agent_default import dispatcher as default_dispatcher
from test_devloop_merge import REV_NAME, STRICT, Case, header
from test_devloop_ports_equivalence import TrackerGH, raw_pr
from test_devloop_reviewer_choice import PRGH, the_pr
from test_devloop_reviewer_choice import make as pr_dispatcher


class Counted:
    """A double of the client that counts each call by method and arguments."""

    def __init__(self):
        self.calls = collections.Counter()
        self.comments = {7: [{'body': 'a'}]}
        self.fail = False

    def issue_comments(self, number):
        self.calls['issue_comments', number] += 1
        if self.fail:
            raise GitHubError('boom')
        return [dict(c) for c in self.comments.get(number, [])]

    def issue_history(self, number):
        self.calls['issue_history', number] += 1
        return {'title': 't'}

    def comment(self, number, body):
        self.calls['comment', number] += 1
        self.comments.setdefault(number, []).append({'body': body})

    def edit_comment(self, comment_id, body):
        raise GitHubUncertain('timeout')

    repo = 'o/r'


class TickReadsTests(unittest.TestCase):
    def test_a_reused_read_reaches_github_once_and_gives_a_copy(self):
        gh = Counted()
        reads = TickReads(gh)
        first = reads.issue_comments(7)
        first[0]['body'] = 'changed by its caller'
        self.assertEqual(reads.issue_comments(7), [{'body': 'a'}])
        self.assertEqual(reads.issue_comments(7), [{'body': 'a'}])
        self.assertEqual(gh.calls['issue_comments', 7], 1)
        self.assertEqual(reads.reused, 2)

    def test_a_write_drops_the_reads_kept(self):
        gh = Counted()
        reads = TickReads(gh)
        reads.issue_comments(7)
        reads.comment(7, 'b')
        self.assertEqual(reads.issue_comments(7), [{'body': 'a'}, {'body': 'b'}])
        self.assertEqual(gh.calls['issue_comments', 7], 2)

    def test_a_write_with_an_uncertain_outcome_drops_them_too(self):
        gh = Counted()
        reads = TickReads(gh)
        reads.issue_comments(7)
        with self.assertRaises(GitHubUncertain):
            reads.edit_comment(1, 'b')
        reads.issue_comments(7)
        self.assertEqual(gh.calls['issue_comments', 7], 2)

    def test_the_other_reads_always_reach_github(self):
        gh = Counted()
        reads = TickReads(gh)
        reads.issue_history(7)
        reads.issue_history(7)
        self.assertEqual(gh.calls['issue_history', 7], 2)
        self.assertEqual(reads.repo, 'o/r')

    def test_a_failed_read_is_not_kept(self):
        gh = Counted()
        reads = TickReads(gh)
        gh.fail = True
        with self.assertRaises(GitHubError):
            reads.issue_comments(7)
        gh.fail = False
        self.assertEqual(reads.issue_comments(7), [{'body': 'a'}])
        self.assertEqual(gh.calls['issue_comments', 7], 2)

    def test_another_thread_and_a_closed_client_read_github(self):
        gh = Counted()
        reads = TickReads(gh)
        reads.issue_comments(7)
        thread = threading.Thread(target=reads.issue_comments, args=(7,))
        thread.start()
        thread.join()
        self.assertEqual(gh.calls['issue_comments', 7], 2)
        reads.close()
        reads.issue_comments(7)
        reads.issue_comments(7)
        self.assertEqual(gh.calls['issue_comments', 7], 4)

    def test_a_read_crossed_by_a_write_of_another_thread_is_not_kept(self):
        gh = Counted()
        reads = TickReads(gh)
        read = gh.issue_comments

        def crossed(number):
            found = read(number)
            writer = threading.Thread(target=reads.comment, args=(number, 'b'))
            writer.start()
            writer.join()
            return found
        gh.issue_comments = crossed
        self.assertEqual(reads.issue_comments(7), [{'body': 'a'}])
        gh.issue_comments = read
        self.assertEqual(reads.issue_comments(7), [{'body': 'a'}, {'body': 'b'}])

    def test_a_fresh_block_reads_github_and_keeps_the_latest(self):
        gh = Counted()
        reads = TickReads(gh)
        reads.issue_comments(7)
        gh.comments[7] = [{'body': 'edited'}]
        with tickreads.fresh(reads):
            with reads.fresh():
                self.assertEqual(reads.issue_comments(7), [{'body': 'edited'}])
            self.assertEqual(reads.issue_comments(7), [{'body': 'edited'}])
        self.assertEqual(gh.calls['issue_comments', 7], 3)
        # After the block, the latest read is the one reused.
        self.assertEqual(reads.issue_comments(7), [{'body': 'edited'}])
        self.assertEqual((gh.calls['issue_comments', 7], reads.reused), (3, 1))
        # Without the reads of a tick there is nothing to do.
        with tickreads.fresh(gh) as same:
            self.assertIs(same, gh)

    def test_every_method_of_the_ports_is_a_read_or_a_write(self):
        methods = {name for port in PORTS for name in port_methods(port)}
        self.assertLessEqual(WRITES, methods)
        self.assertLessEqual(REUSED, READS)
        self.assertEqual(READS | WRITES, methods)
        self.assertFalse(READS & WRITES)


def counting(base):
    """``base`` with every call of a port method counted, by method and arguments, in
    ``calls``; ``phase`` names the part of the tick the calls belong to."""
    calls = collections.Counter()

    def wrap(name):
        method = getattr(base, name)

        def call(self, *args, **kwargs):
            if not self._inner:
                calls[self.phase, name, repr(args)] += 1
            self._inner += 1
            try:
                return method(self, *args, **kwargs)
            finally:
                self._inner -= 1
        return call

    cls = type(f'Counting{base.__name__}', (base,),
               {name: wrap(name) for name in PORT_METHODS if hasattr(base, name)})
    cls._inner, cls.phase = 0, 'reads'
    return cls, calls


FRESH = TickReads.fresh


@contextlib.contextmanager
def counted_fresh(reads):
    """``TickReads.fresh``, with the calls of the block counted in the phase ``fresh``."""
    before, reads.gh.phase = reads.gh.phase, 'fresh'
    try:
        with FRESH(reads):
            yield reads
    finally:
        reads.gh.phase = before


def reads_of_a_tick(scenario, reuse=True, continuous=False):
    """The calls of the reads of a tick in ``scenario`` that reach GitHub, up to the first
    action, which does not run; those of the blocks that read again what they apply
    (``tickreads.reads_fresh``) in the phase ``fresh``."""
    cls, calls = counting(TrackerGH)
    gh = cls()
    if scenario == 'ready':
        gh.labels[7] = {'agent:ready'}
    elif scenario == 'review':
        gh.labels[100] = {'agent:review'}
        gh.open = [raw_pr(labels=['agent:review'])]
    d = Dispatcher(CFG, gh, FakeWS(), FakeRunner(), log=lambda m: None)
    started = []
    if continuous:
        d.workers = Workers(3)
        d.workers.start = lambda action, numbers, job: started.append(action)
    else:
        d._run_action = lambda action, prs: started.append(action)
    with mock.patch.object(tickreads, 'REUSED', REUSED if reuse else frozenset()), \
            mock.patch.object(TickReads, 'fresh', counted_fresh):
        d.tick()
    assert d.gh is gh, 'the client of before the tick, once its reads are over'
    return calls, started


def repeated(calls):
    """The reads of ``REUSED`` that reached GitHub more than once outside the blocks that read
    again (``fresh``)."""
    return {key: n for key, n in calls.items()
            if key[0] == 'reads' and key[1] in REUSED and n > 1}


def phase(calls, name, reused=None):
    """The calls of ``calls`` in the phase ``name``: of the reads of ``REUSED`` only, or of the
    others only (``reused`` True or False), or all of them."""
    return {key: n for key, n in calls.items() if key[0] == name
            and (reused is None or (key[1] in REUSED) == reused)}


class TickCountTests(unittest.TestCase):
    """The criterion: in each simulated tick no read of ``REUSED`` reaches GitHub twice outside
    the blocks that read again what they apply, while no write changes it; those blocks read
    GitHub as without the reuse; and the tick reaches GitHub fewer times than without the
    reuse, by the repetitions it had at least (a read again in a block also answers the later
    reads with the same arguments)."""

    def test_the_reads_of_a_tick_reach_github_fewer_times(self):
        for scenario, continuous in (('idle', False), ('ready', False), ('review', False),
                                     ('ready', True)):
            with self.subTest(scenario=scenario, continuous=continuous):
                before, planned = reads_of_a_tick(scenario, reuse=False, continuous=continuous)
                after, same = reads_of_a_tick(scenario, continuous=continuous)
                self.assertEqual(planned, same)
                self.assertTrue(repeated(before))
                self.assertEqual(repeated(after), {})
                self.assertEqual(phase(after, 'fresh'), phase(before, 'fresh'))
                self.assertEqual(phase(after, 'reads', False), phase(before, 'reads', False))
                saved = sum(n - 1 for n in repeated(before).values())
                self.assertLessEqual(sum(after.values()), sum(before.values()) - saved)
                self.assertLessEqual(set(after), set(before))

    def test_the_repetitions_measured_before_the_reuse(self):
        before, _ = reads_of_a_tick('ready', reuse=False)
        self.assertEqual(repeated(before), {
            ('reads', 'repo_labels', '()'): 2,
            ('reads', 'issues_with_label', "('agent:ready',)"): 2})
        # The thread of the issue, read again by its choice and then by the snapshot: the
        # snapshot reuses the read of the choice.
        after, _ = reads_of_a_tick('ready')
        for calls in (before, after):
            self.assertEqual(calls['fresh', 'issue_comments', '(7,)'], 1)
        self.assertEqual((before['reads', 'issue_comments', '(7,)'],
                          after['reads', 'issue_comments', '(7,)']), (1, 0))
        # The thread of a PR, read by the snapshot and again by the choice of its reviewers,
        # which checks and applies its commands: both read GitHub, with the reuse too.
        for reuse in (False, True):
            calls, _ = reads_of_a_tick('review', reuse=reuse)
            self.assertEqual((calls['reads', 'pr_comments', '(100,)'],
                              calls['fresh', 'pr_comments', '(100,)']), (1, 1))


class FreshReadsTests(unittest.TestCase):
    """The actions read again what they check: never from the reads of the tick."""

    def test_the_start_of_an_issue_reads_its_thread_and_history_again(self):
        cls, calls = counting(TrackerGH)
        gh = cls()
        gh.labels[7] = {'agent:ready'}
        d = Dispatcher(CFG, gh, FakeWS(), FakeRunner(implemented()), log=lambda m: None)
        run = d._run_action

        def action(*args):
            gh.phase = 'action'
            return run(*args)
        d._run_action = action
        self.assertEqual(d.tick(), [Action('implement', 7)])
        for read in ('issue_comments', 'issue_history', 'issue'):
            with self.subTest(read=read):
                self.assertGreaterEqual(calls['action', read, '(7,)'], 1)

    def test_an_edit_after_the_reads_of_the_tick_stops_the_start(self):
        runner = FakeRunner(implemented())
        gh = TrackerGH()
        gh.labels[7] = {'agent:ready'}
        d = Dispatcher(CFG, gh, FakeWS(), runner, log=lambda m: None)
        run = d._run_action

        def action(*args):
            gh.edits = ('2026-11-13T11:00:00Z', 'stranger')
            return run(*args)
        d._run_action = action
        self.assertEqual(d.tick(), [Action('implement', 7)])
        self.assertEqual((runner.calls, gh.created), ([], []))
        self.assertEqual(gh.labels[7], {'agent:needs-operator'})


class CommandsReadAgainTests(unittest.TestCase):
    """A command checked and applied within the reads of the tick is read again there: one
    deleted after the reads that planned is not applied (``tickreads.reads_fresh``)."""

    def test_a_command_deleted_before_its_choice_is_answered_is_not_applied(self):
        for body, label in (('/devloop agent implementer codex', 'impl:codex'),
                            ('/devloop agent reviewers codex', 'rev:codex')):
            for deleted in (False, True):
                with self.subTest(body=body, deleted=deleted):
                    gh = ChoiceGH()
                    gh.labels[7] = set()  # not ready: the scan at the start reads its thread
                    gh.command(body)
                    d = choice_dispatcher(gh)
                    settle = d._settle_choice

                    def late(number, gh=gh, deleted=deleted):
                        if deleted:
                            gh.people.clear()
                            gh.timeline[:] = [e for e in gh.timeline if e[0] != 'comment']
                        return settle(number)
                    d._settle_choice = late
                    d.tick()
                    self.assertEqual(bool(gh.records()), not deleted)
                    self.assertEqual(label in gh.labels[7], not deleted)

    def test_a_command_on_a_pr_deleted_after_the_snapshot_is_not_applied(self):
        gh = PRGH()
        d = pr_dispatcher(gh)
        change = the_pr(gh)
        gh.command('/devloop agent reviewers agy')
        with d._tick_reads():
            d.gh.pr_comments(100)
            gh.people.clear()
            gh.timeline.clear()
            d._settle_pr_reviewers(change)
        self.assertEqual(gh.records(), [])
        self.assertIsNone(change.reviewer_choice)
        self.assertNotIn('rev:agy', gh.labels[100])

    def test_a_default_command_deleted_after_a_read_of_the_tick_is_not_applied(self):
        for deleted in (False, True):
            with self.subTest(deleted=deleted), tempfile.TemporaryDirectory() as state:
                gh = DefaultGH()
                gh.report_command('/devloop agent implementer codex')
                d = default_dispatcher(gh, Store(Path(state)))
                with d._tick_reads():
                    d.gh.issue_comments(REPORT)
                    if deleted:
                        gh.report_people.clear()
                    d._agent_defaults()
                self.assertEqual(bool(gh.defaults()), not deleted)
                self.assertEqual(bool(d._runtime_defaults()), not deleted)


class MergeAfterTheReadsTests(Case):
    def tick(self, late=None):
        d = self.make(STRICT)
        run = d._run_action

        def action(*args):
            if late is not None:
                late(self.gh)
            return run(*args)
        d._run_action = action
        return d.tick()

    def test_a_ready_pr_merges_in_a_tick(self):
        self.assertEqual([a.kind for a in self.tick()], ['merge'])
        self.assertEqual(self.gh.merged, [(100, 'a' * 40)])

    def test_a_review_after_the_reads_of_the_tick_stops_the_merge(self):
        blocking = markdown.render_review(
            norm(raw_review('request_changes', blocking=[finding()]), round_no=2),
            header(REV_NAME))
        self.assertEqual([a.kind for a in self.tick(lambda gh: gh.say('brushtyler', blocking))],
                         ['merge'])
        self.assert_not_merged()

    def test_a_label_removed_after_the_reads_of_the_tick_stops_the_merge(self):
        self.tick(lambda gh: gh.labels[100].discard('agent:ready-to-merge'))
        self.assert_not_merged()


if __name__ == '__main__':
    unittest.main()
