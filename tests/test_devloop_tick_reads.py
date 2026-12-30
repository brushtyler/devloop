"""devloop: the reads of GitHub reused within the reads of a tick (#1162, part 3 of #1159).

A tick that plans reads the lists and the threads it needs once while no write of the tick
changes them (``tickreads.TickReads``); the actions, with their reads again before a merge or a
start, read GitHub themselves. The tests count the calls that reach the in-memory GitHub in a
simulated tick, with the reuse and without it (``REUSED`` empty: the reads as before #1162)."""

import collections
import threading
import unittest
from unittest import mock

from devloop import markdown, tickreads
from devloop.dispatcher import Dispatcher, Workers
from devloop.github import GitHubError, GitHubUncertain
from devloop.planning import Action
from devloop.ports import PORTS, port_methods
from devloop.tickreads import READS, REUSED, WRITES, TickReads

from helpers.devloop_fakes import PORT_METHODS
from test_devloop import CFG, FakeRunner, FakeWS, finding, implemented, norm, raw_review
from test_devloop_merge import REV_NAME, STRICT, Case, header
from test_devloop_ports_equivalence import TrackerGH, raw_pr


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


def reads_of_a_tick(scenario, reuse=True, continuous=False):
    """The calls of the reads of a tick in ``scenario`` that reach GitHub, up to the first
    action, which does not run."""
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
    with mock.patch.object(tickreads, 'REUSED', REUSED if reuse else frozenset()):
        d.tick()
    assert d.gh is gh, 'the client of before the tick, once its reads are over'
    return calls, started


def repeated(calls):
    """The reads of ``REUSED`` that reached GitHub more than once."""
    return {key: n for key, n in calls.items() if key[1] in REUSED and n > 1}


class TickCountTests(unittest.TestCase):
    """The criterion: in each simulated tick no read of ``REUSED`` reaches GitHub twice while
    no write changes it, and the tick reaches GitHub fewer times than without the reuse, by
    exactly the repetitions it had."""

    def test_the_reads_of_a_tick_reach_github_fewer_times(self):
        for scenario, continuous in (('idle', False), ('ready', False), ('review', False),
                                     ('ready', True)):
            with self.subTest(scenario=scenario, continuous=continuous):
                before, planned = reads_of_a_tick(scenario, reuse=False, continuous=continuous)
                after, same = reads_of_a_tick(scenario, continuous=continuous)
                self.assertEqual(planned, same)
                self.assertTrue(repeated(before))
                self.assertEqual(repeated(after), {})
                saved = sum(n - 1 for n in repeated(before).values())
                self.assertEqual(sum(after.values()), sum(before.values()) - saved)
                self.assertEqual(set(after), set(before))

    def test_the_repetitions_measured_before_the_reuse(self):
        before, _ = reads_of_a_tick('ready', reuse=False)
        self.assertEqual(repeated(before), {
            ('reads', 'repo_labels', '()'): 2,
            ('reads', 'issues_with_label', "('agent:ready',)"): 2,
            ('reads', 'issue_comments', '(7,)'): 2})
        before, _ = reads_of_a_tick('review', reuse=False)
        self.assertEqual(repeated(before)[('reads', 'pr_comments', '(100,)')], 2)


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
