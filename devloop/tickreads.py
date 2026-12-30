"""The reads of GitHub reused within the reads of one tick of the dispatcher (#1162, part 3 of
#1159): projects that share an installation share the limit of its API, and the same tick read
the same lists and threads more than once.

``TickReads`` stands for the dispatcher's client while a tick reads GitHub to plan (from the
transition of the labels to the snapshot, the choices and the reminders: ``Dispatcher.
_tick_reads``), and for nothing else:

- **Reused.** The reads of ``REUSED`` (the lists of the open PRs and issues and of the issues
  with a label, the labels of the repository, the comments, the native reviews and the label
  events of an issue or a PR) are answered, after the first, from what the first read, with
  the same arguments: a copy each time, so that a caller that changes what it got changes
  nothing for the next. A read that fails is not kept: the next one asks GitHub again.
- **Invalidated.** Every other call that is not a read of the ports (``devloop.ports``: a
  comment, a label, an edit, a merge, any method the ports do not name) drops everything kept,
  before it is sent and again after it, whatever its outcome (an uncertain write too): a read
  after a write of the tick is read from GitHub again.
- **Fresh.** Every other read of the ports (an issue and its history, the state and the head
  of a PR, the checks, the "blocked by", the events of one label, …) always goes to GitHub, as
  do all the reads of the actions: the tick closes its reads before it runs or starts any
  action, so the reads again before a merge, a promotion or a start, and those of the checks of
  trust and authorization of the actions, never come from here.
- **Read again where a command is applied.** Within the tick too, the reads of a method that
  checks who wrote a command and applies it (the choices of the agents and the runtime
  defaults: ``reads_fresh``) go to GitHub, those of ``REUSED`` included: a command deleted or
  edited after the reads that planned is never applied from them. What they read replaces
  what was kept, as the latest read.
- **Its thread only.** Only the thread that opened it reuses reads (the tick's): the actions
  that run meanwhile in other threads (``workers``, continuous mode) read GitHub themselves, and
  their writes through this client drop what it kept, as the tick's do. After ``close`` it
  only passes the calls on.

The reads are those of the project's client, with its credentials, kept in memory for one tick
of one project: nothing is shared between projects, identities or ticks.
"""

import copy
import functools
import threading
from contextlib import contextmanager, nullcontext

from .ports import PORTS, port_methods

# The writes of the ports: each drops the reads kept.
WRITES = frozenset({
    'edit_labels', 'comment', 'close_issue', 'add_blocked_by', 'remove_blocked_by',
    'edit_comment', 'ensure_label', 'rename_label', 'merge_pr', 'create_pr', 'edit_pr_title',
    'edit_pr_body', 'submit_review', 'rerun_failed_jobs', 'dispatch_workflow'})
# The reads reused within the reads of a tick.
REUSED = frozenset({
    'repo_labels', 'issues_with_label', 'open_issue_numbers', 'open_prs', 'issue_comments',
    'pr_comments', 'pr_reviews', 'labeled_events'})
# The reads of the ports: those not reused are always read again.
READS = frozenset(name for port in PORTS for name in port_methods(port)) - WRITES


class TickReads:
    """The client ``gh`` with the reads of a tick reused (module docstring)."""

    def __init__(self, gh):
        self.gh = gh
        self._owner = threading.get_ident()
        self._lock = threading.Lock()
        self._kept = {}
        self._generation = 0  # one more at each invalidation
        self._open = True
        self._fresh = 0  # the ``fresh`` blocks open in the thread that owns it
        self.reused = 0  # the reads answered from what was kept

    def close(self):
        """Drop what was kept: from now on every call is the client's."""
        with self._lock:
            self._open = False
            self._kept.clear()

    @contextmanager
    def fresh(self):
        """Within the block the reads of ``REUSED`` of the thread that owns it go to GitHub,
        and what they read replaces what was kept (module docstring)."""
        mine = threading.get_ident() == self._owner
        if mine:
            self._fresh += 1
        try:
            yield self
        finally:
            if mine:
                self._fresh -= 1

    def invalidate(self):
        with self._lock:
            self._generation += 1
            self._kept.clear()

    def __getattr__(self, name):
        attr = getattr(self.gh, name)
        if not callable(attr) or name.startswith('_') or (name in READS
                                                          and name not in REUSED):
            return attr
        if name in REUSED:
            return self._reused(name, attr)
        return self._write(attr)

    def _write(self, call):
        def write(*args, **kwargs):
            self.invalidate()
            try:
                return call(*args, **kwargs)
            finally:
                self.invalidate()
        return write

    def _reused(self, name, call):
        def read(*args, **kwargs):
            if not self._open or threading.get_ident() != self._owner:
                return call(*args, **kwargs)
            try:
                key = (name, args, tuple(sorted(kwargs.items())))
                hash(key)
            except TypeError:
                return call(*args, **kwargs)
            with self._lock:
                found = not self._fresh and key in self._kept
                kept = self._kept.get(key) if found else None
                generation = self._generation
                if found:
                    self.reused += 1
            if found:
                return copy.deepcopy(kept)
            result = call(*args, **kwargs)
            with self._lock:
                # Not kept when a write ran meanwhile, in another thread: on GitHub it may
                # have come after this read.
                if self._open and self._generation == generation:
                    self._kept[key] = copy.deepcopy(result)
            return result
        return read


def fresh(gh):
    """The block where the reads of ``gh`` all go to GitHub: ``TickReads.fresh`` when ``gh`` is
    the client of the reads of a tick, else nothing to do."""
    return gh.fresh() if isinstance(gh, TickReads) else nullcontext(gh)


def reads_fresh(method):
    """A method of the dispatcher whose reads check who wrote a command and apply it: every
    read of ``self.gh`` it makes, those of the methods it calls included, goes to GitHub, never
    to the reads of the tick (#1162)."""
    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with fresh(self.gh):
            return method(self, *args, **kwargs)
    return wrapper
