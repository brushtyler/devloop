"""The runtime default of the implementer and of the reviewers of the project (ADR 0012, P12-5):
the mixin ``DefaultMixin`` of ``Dispatcher``.

At each tick, before the choices of the issues, the dispatcher reads the runtime defaults of
``state_dir`` (``agentdefault.Store``): one that lapses under the configuration it runs with
(``agentdefault.lapse``: the configured default or the area map it replaced changed, or it
names an agent no longer admitted, D6 (b)) is marked as lapsed in the state first, so that it no
longer applies, and the dispatcher says so in its log, in the journal and with a comment on
``[report] issue``; the mark stays, and the journal and the comment are tried again at each
tick, until the journal holds the lapse and the comment is published (``_lapse_pending``). Then
it answers the ``/devloop agent`` commands of ``[report] issue`` not answered yet, oldest first (``_default_command``): only those
of the trusted users count (D8 (a)); any other, the supervisor's and the coordinator's included,
is ignored and only logged. A command that changes the runtime default is written in the
journal first (when the journal cannot take it the command is refused and nothing changes),
then in the state, where it applies, then answered with an ``agent-default`` record. A change
the journal holds for a command not answered yet (a stop, or a state that could not be written,
between the two) is completed as the journal recorded it, without a second event. Without
``[report] issue`` the command does not exist and no runtime default applies: the file stays as
it is.

The takeover (``implementer_decision``), the selection of the reviewers (``_round_choice``) and
``devloop status`` read the runtime defaults in force with ``_runtime_defaults``, which applies
the same rule of lapse without writing anything: a dry run and ``devloop status`` never apply a
runtime default that the next tick removes.
"""

from .agentchoice import parse_command
from .agentdefault import (CHOSEN, CLEARED, KIND, LAPSED, REFUSED, ROLES, SET, TEXTS, entry,
                           lapse, lapsing, pending_lapse, record, replaced, resolve,
                           status_lines)
from .choice import IMPLEMENTER, REVIEWERS, runtime_set
from .github import GitHubError
from .journal import JournalError
from .markdown import carries_record, render_agent_default
from .tickreads import reads_fresh


def _is_id(value):
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class DefaultMixin:
    def _read_defaults(self):
        """The entries of the runtime defaults in ``state_dir`` (``agentdefault.Store``), by
        role; a file that cannot be read counts as without any, logged once."""
        entries, error = self.agent_defaults.read()
        if error and error != self._defaults_error:
            self.log(f'agent defaults: the state of the runtime defaults cannot be read ({error}): '
                     'the configured defaults hold')
        self._defaults_error = error
        return entries, error

    def _runtime_defaults(self):
        """The runtime defaults in force, by role: with ``[report] issue``, those of
        ``state_dir`` neither lapsed nor lapsing under the configuration of now. Nothing is
        written."""
        if not self.cfg.report.issue:
            return {}
        entries, _ = self._read_defaults()
        return {role: e for role, e in entries.items()
                if not pending_lapse(e) and not lapse(self.cfg, e)[0]}

    def default_status_lines(self):
        """The lines of ``devloop status`` of the runtime default of each role, with its scope
        (``agentdefault.status_lines``); without ``[report] issue``, one line that says none
        applies."""
        if not self.cfg.report.issue:
            return ['runtime defaults: none, scope whole project: the command /devloop agent on '
                    'the issue of the summary needs [report] issue; the configured defaults '
                    'hold']
        entries, error = self._read_defaults()
        return status_lines(self.cfg, entries, error)

    def _runtime_implementer(self):
        """The entry of the runtime default of the implementer in force, or None."""
        return self._runtime_defaults().get(IMPLEMENTER)

    def _runtime_reviewers(self):
        """The runtime default of the reviewers in force as a set (``choice.runtime_set``), its
        keys in the order of the pool, or None."""
        found = self._runtime_defaults().get(REVIEWERS)
        if found is None:
            return None
        return runtime_set([k for k in self.cfg.pool() if k in found['keys']])

    def _journal_default(self, role, old, new, *, change, by, comment, cause='', replaces=None):
        """Record a change of a runtime default in the journal (``TurnJournal.agent_default``).
        ``JournalError`` when there is no journal or it cannot take it."""
        journal = getattr(self.ledger, 'journal', None)
        if journal is None:
            raise JournalError('no journal of the turns')
        journal.agent_default(role, old, new, change=change, by=by, comment=comment, cause=cause,
                              replaces=replaces)

    def _journaled(self, changes, comment):
        """The latest ``agent_default`` event of the journal with a change among ``changes``
        for the command ``comment``, or None (also without a journal, or one that cannot be
        read: then nothing can be written in it either)."""
        journal = getattr(self.ledger, 'journal', None)
        if journal is None:
            return None
        try:
            events = journal.agent_defaults()
        except JournalError:
            return None
        found = [e for e in events if e.get('comment') == comment and e.get('change') in changes]
        return found[-1] if found else None

    @reads_fresh
    def _agent_defaults(self):
        """Apply the rule of lapse to the runtime defaults, then answer the ``/devloop agent``
        commands of ``[report] issue`` not answered yet (see the module). A read that fails
        leaves the commands to the next tick, and so does a lapse whose comment cannot be
        published yet. The thread is read again here, never from the reads of the tick
        (``tickreads.reads_fresh``)."""
        cfg, issue = self.cfg, self.cfg.report.issue
        if not issue:
            return
        entries, error = self._read_defaults()
        if error:
            # Written over, the file would lose what it holds: the commands wait.
            return
        for role in ROLES:
            found = entries.get(role)
            if found is None or pending_lapse(found):
                continue
            cause, text = lapse(cfg, found, cfg.language)
            if cause:
                entries = self._lapse_default(entries, role, cause, text)
        journaled = {role for role in ROLES
                     if entries.get(role) and pending_lapse(entries[role])
                     and self._journal_lapse(role, entries[role])}
        if any(not pending_lapse(e) and lapse(cfg, e)[0] for e in entries.values()):
            # A lapse not marked in the state: no command takes its place before it is.
            return
        try:
            comments = self.gh.issue_comments(issue)
        except GitHubError as exc:
            self.log(f'agent defaults: #{issue} cannot be read ({exc}); next tick')
            return
        records = [r for _, r in self._dispatcher_records(comments, KIND)]
        for role in ROLES:
            if entries.get(role) and pending_lapse(entries[role]):
                entries = self._lapse_pending(issue, entries, role, records,
                                              role in journaled)
                if pending_lapse(entries.get(role) or {}):
                    # Its comment comes before the answers to the commands: they wait.
                    return
        answered = {r['comment'] for r in records} | self._default_done
        # The time of the latest command that changed the runtime default of each role: an older
        # command not answered yet comes too late.
        marks = {}
        for r in records:
            if r['outcome'] == CHOSEN:
                marks[r['role']] = max(marks.get(r['role'], ''), r['at'])
        for comment in comments:
            body = comment.get('body') or ''
            ident = comment.get('id')
            if not _is_id(ident) or ident in answered or carries_record(body):
                continue
            command = parse_command(body)
            if command is None:
                continue
            by = (comment.get('author') or {}).get('login') or ''
            if by not in cfg.trusted_users:
                if ident not in self._choice_ignored:
                    self._choice_ignored.add(ident)
                    self.log(f'agent defaults: #{issue}: ignored `/devloop agent` by {by}: only a '
                             'trusted user chooses the runtime default of the project')
                continue
            try:
                entries = self._default_command(issue, comment, command, by, entries, marks)
            except (GitHubError, OSError) as exc:
                # A change already in the journal is completed at the next tick, as recorded.
                self.log(f'agent defaults: #{issue}: the command of {by} is not answered ({exc}); '
                         'next tick')
                return

    def _lapse_default(self, entries, role, cause, text):
        """Mark the runtime default of ``role`` that lapses for ``cause`` (D6 (b)) in the state,
        where it no longer applies, and say so in the log. Returns the entries after it. The
        journal and the comment follow (``_journal_lapse``, ``_lapse_pending``). A state that
        cannot be written keeps the entry as it was: the rule of lapse keeps it out of force,
        and the next tick tries again."""
        found = entries[role]
        after = dict(entries)
        after[role] = lapsing(found, cause, text)
        try:
            self.agent_defaults.write(after)
        except OSError as exc:
            self.log(f'agent defaults: the lapse of the runtime default of the {role} is not '
                     f'written in the state_dir ({exc}): it is not applied all the same')
            return entries
        self.log(f'agent defaults: the runtime default of the {role} '
                 f'{", ".join(found["keys"])} of {found["by"]} lapsed ({cause}), scope whole '
                 'project: the configured default holds')
        return after

    def _journal_lapse(self, role, found):
        """Record in the journal the lapse of ``found``, the runtime default of ``role``, unless
        the journal holds it already. Returns whether the journal holds it. A journal that
        cannot take it is logged: the runtime default lapses all the same, its entry stays
        marked in the state (``_lapse_pending``), and the next tick tries again."""
        if self._journaled((LAPSED,), found['comment']) is not None:
            return True
        try:
            self._journal_default(role, found['keys'], None, change=LAPSED, by=found['by'],
                                  comment=found['comment'], cause=pending_lapse(found)['cause'])
        except JournalError as exc:
            self.log(f'agent defaults: the lapse of the runtime default of the {role} is not in '
                     f'the journal: {exc}; next tick')
            return False
        return True

    def _lapse_pending(self, issue, entries, role, records, journaled):
        """Publish on ``issue`` the comment of the lapse of the runtime default of ``role``,
        unless one of ``records`` (the dispatcher's ``agent-default`` records of ``issue``) is
        it already, then remove the entry from the state once the journal holds the lapse too
        (``journaled``). Returns the entries after it: with the entry still marked when the
        journal does not hold the lapse yet or the comment or the state cannot be written, for
        the next tick, which publishes no second comment."""
        cfg, found = self.cfg, entries[role]
        pending = pending_lapse(found)
        published = any(r['outcome'] == LAPSED and r['role'] == role
                        and r['comment'] == found['comment'] for r in records)
        if not published:
            data = record(role, found['keys'], LAPSED, by=found['by'], at=found['at'],
                          comment=found['comment'], cause=pending['cause'])
            try:
                self.gh.comment(issue, render_agent_default(
                    data, replaces=replaced(cfg, role), cause_text=pending['text'],
                    language=cfg.language))
            except GitHubError as exc:
                self.log(f'agent defaults: the lapse of the runtime default of the {role} is not '
                         f'published on #{issue} ({exc}); next tick')
                return entries
        if not journaled:
            # The journal has not taken the lapse yet: the entry stays marked, so the next tick
            # tries the journal again without a second comment.
            return entries
        after = {r: e for r, e in entries.items() if r != role}
        try:
            self.agent_defaults.write(after)
        except OSError as exc:
            self.log(f'agent defaults: the lapse of the runtime default of the {role}, published, '
                     f'is not removed from the state_dir ({exc}); next tick')
            return entries
        return after

    def _default_command(self, issue, comment, command, by, entries, marks):
        """Answer ``command`` of ``by`` in ``comment`` of ``issue`` (see the module). Returns the
        entries after it. ``OSError`` when the state cannot be written after the journal: the
        command is not answered, and the next tick completes the change as recorded."""
        cfg = self.cfg
        t = TEXTS.texts(cfg.language)
        ident, at = comment['id'], comment.get('created_at') or ''
        # A change recorded before a stop completes as the journal holds it; a change of the
        # configuration since makes it lapse at the next tick, as any other.
        event = self._journaled((SET, CLEARED), ident)
        replaces = None
        if event is not None and event.get('role') in ROLES:
            role, keys, why = event['role'], list(event.get('new') or []), ''
            if isinstance(event.get('replaces'), dict):
                replaces = event['replaces']
        else:
            event = None
            role, keys, why = resolve(cfg, command, cfg.language)
            if not why and at < marks.get(role, ''):
                why = t('superseded', at=marks[role])
        after = entries
        if not why:
            old = (entries.get(role) or {}).get('keys')
            after = {r: e for r, e in entries.items() if r != role}
            if keys:
                after[role] = entry(cfg, role, keys, by, at, ident, command.reason, issue,
                                    replaces)
            if event is None:
                # The journal first: the change applies only once it is recorded.
                try:
                    self._journal_default(role, old, keys, change=SET if keys else CLEARED,
                                          by=by, comment=ident,
                                          replaces=after[role]['replaces'] if keys else None)
                except JournalError as exc:
                    self.log(f'agent defaults: the runtime default of the {role} is not in the '
                             f'journal ({exc}): not applied')
                    why, after = t('journal'), entries
            written = ((entries.get(role) or {}).get('comment') == ident if keys
                       else role not in entries)
            if not why and not written:
                try:
                    self.agent_defaults.write(after)
                except OSError as exc:
                    self.log(f'agent defaults: the runtime default of the {role}, in the journal, '
                             f'is not written in the state_dir ({exc}): not applied yet')
                    raise
        if why:
            data = record(role, [], REFUSED, by=by, at=at, comment=ident,
                          reason=command.reason, refusal=why)
            self.log(f'agent defaults: #{issue}: `/devloop agent {role}` of {by} refused: {why}')
        else:
            data = record(role, keys, CHOSEN, by=by, at=at, comment=ident,
                          reason=command.reason)
            marks[role] = max(marks.get(role, ''), at)
            self.log(f'agent defaults: #{issue}: `/devloop agent {role}` of {by}: the runtime '
                     f'default of the {role} is ' + (', '.join(keys) or 'the configured one')
                     + ', scope whole project')
        current = (after.get(role) or {}).get('keys') or ()
        self.gh.comment(issue, render_agent_default(
            data, current=current, replaces=replaced(cfg, role) if role in ROLES else None,
            language=cfg.language))
        self._default_done.add(ident)
        return after
