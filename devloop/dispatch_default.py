"""The runtime default of the implementer and of the reviewers of the project (ADR 0012, P12-5):
the mixin ``DefaultMixin`` of ``Dispatcher``.

At each tick, before the choices of the issues, the dispatcher reads the runtime defaults of
``state_dir`` (``agentdefault.Store``): one that lapses under the configuration it runs with
(``agentdefault.lapse``: the configured default or the area map it replaced changed, or it
names an agent no longer admitted, D6 (b)) is removed, and the dispatcher says so in its log,
in the journal and with a comment on ``[report] issue``. Then it answers the ``/devloop agent``
commands of ``[report] issue`` not answered yet, oldest first (``_default_command``): only those
of the trusted users count (D8 (a)); any other, the supervisor's and the coordinator's included,
is ignored and only logged. A command that changes the runtime default writes the state, then
the journal (when the journal cannot take it the state goes back to what it was, and the
command is refused), then the answer, an ``agent-default`` record. Without ``[report] issue`` the
command does not exist and no runtime default applies: the file stays as it is.

The takeover (``implementer_decision``), the selection of the reviewers (``_round_choice``) and
``devloop status`` read the runtime defaults in force with ``_runtime_defaults``, which applies
the same rule of lapse without writing anything: a dry run and ``devloop status`` never apply a
runtime default that the next tick removes.
"""

from .agentchoice import parse_command
from .agentdefault import (CHOSEN, CLEARED, KIND, LAPSED, REFUSED, ROLES, SET, TEXTS, entry,
                           lapse, record, replaced, resolve, status_lines)
from .choice import IMPLEMENTER, REVIEWERS, runtime_set
from .github import GitHubError
from .journal import JournalError
from .markdown import carries_record, render_agent_default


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
        ``state_dir`` that do not lapse under the configuration of now. Nothing is written."""
        if not self.cfg.report.issue:
            return {}
        entries, _ = self._read_defaults()
        return {role: e for role, e in entries.items() if not lapse(self.cfg, e)[0]}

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

    def _journal_default(self, role, old, new, *, change, by, comment, cause=''):
        """Record a change of a runtime default in the journal (``TurnJournal.agent_default``).
        ``JournalError`` when there is no journal or it cannot take it."""
        journal = getattr(self.ledger, 'journal', None)
        if journal is None:
            raise JournalError('no journal of the turns')
        journal.agent_default(role, old, new, change=change, by=by, comment=comment, cause=cause)

    def _agent_defaults(self):
        """Apply the rule of lapse to the runtime defaults, then answer the ``/devloop agent``
        commands of ``[report] issue`` not answered yet (see the module). A read that fails
        leaves the commands to the next tick."""
        cfg, issue = self.cfg, self.cfg.report.issue
        if not issue:
            return
        entries, error = self._read_defaults()
        if error:
            # Written over, the file would lose what it holds: the commands wait.
            return
        for role in ROLES:
            found = entries.get(role)
            cause, text = lapse(cfg, found, cfg.language) if found else ('', '')
            if cause:
                entries = self._lapse_default(issue, entries, role, cause, text)
        try:
            comments = self.gh.issue_comments(issue)
        except GitHubError as exc:
            self.log(f'agent defaults: #{issue} cannot be read ({exc}); next tick')
            return
        records = [r for _, r in self._dispatcher_records(comments, KIND)]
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
            if by not in cfg.trusted_users or self._is_coordinator(by):
                if ident not in self._choice_ignored:
                    self._choice_ignored.add(ident)
                    self.log(f'agent defaults: #{issue}: ignored `/devloop agent` by {by}: only a '
                             'trusted user chooses the runtime default of the project')
                continue
            try:
                entries = self._default_command(issue, comment, command, by, entries, marks)
            except GitHubError as exc:
                self.log(f'agent defaults: #{issue}: the command of {by} is not answered ({exc}); '
                         'next tick')
                return

    def _lapse_default(self, issue, entries, role, cause, text):
        """Remove the runtime default of ``role`` that lapses for ``cause`` (D6 (b)): the state,
        the journal, the log and a comment on ``issue``. Returns the entries after it. A runtime
        default lapses even when the journal or the comment cannot be written: the log says
        so."""
        cfg, found = self.cfg, entries[role]
        after = {r: e for r, e in entries.items() if r != role}
        try:
            self.agent_defaults.write(after)
        except OSError as exc:
            self.log(f'agent defaults: the lapse of the runtime default of the {role} is not '
                     f'written in the state_dir ({exc}): it is not applied all the same')
            return entries
        try:
            self._journal_default(role, found['keys'], None, change=LAPSED, by=found['by'],
                                  comment=found['comment'], cause=cause)
        except JournalError as exc:
            self.log(f'agent defaults: the lapse of the runtime default of the {role} is not in '
                     f'the journal: {exc}')
        self.log(f'agent defaults: the runtime default of the {role} '
                 f'{", ".join(found["keys"])} of {found["by"]} lapsed ({cause}), scope whole '
                 'project: the configured default holds')
        data = record(role, found['keys'], LAPSED, by=found['by'], at=found['at'],
                      comment=found['comment'], cause=cause)
        try:
            self.gh.comment(issue, render_agent_default(
                data, replaces=replaced(cfg, role), cause_text=text, language=cfg.language))
        except GitHubError as exc:
            self.log(f'agent defaults: the lapse is not published on #{issue} ({exc})')
        return after

    def _default_command(self, issue, comment, command, by, entries, marks):
        """Answer ``command`` of ``by`` in ``comment`` of ``issue`` (see the module). Returns the
        entries after it."""
        cfg = self.cfg
        t = TEXTS.texts(cfg.language)
        ident, at = comment['id'], comment.get('created_at') or ''
        role, keys, why = resolve(cfg, command, cfg.language)
        if not why and at < marks.get(role, ''):
            why = t('superseded', at=marks[role])
        after = entries
        if not why:
            old = (entries.get(role) or {}).get('keys')
            after = {r: e for r, e in entries.items() if r != role}
            if keys:
                after[role] = entry(cfg, role, keys, by, at, ident, command.reason, issue)
            if (entries.get(role) or {}).get('comment') != ident:
                try:
                    self.agent_defaults.write(after)
                except OSError as exc:
                    self.log(f'agent defaults: the runtime default of the {role} is not written '
                             f'in the state_dir: {exc}')
                    why, after = t('journal'), entries
                if not why:
                    try:
                        self._journal_default(role, old, keys, change=SET if keys else CLEARED,
                                              by=by, comment=ident)
                    except JournalError as exc:
                        self.log(f'agent defaults: the runtime default of the {role} is not in '
                                 f'the journal ({exc}): not applied')
                        try:
                            self.agent_defaults.write(entries)
                        except OSError as again:
                            self.log(f'agent defaults: the state_dir cannot be put back: {again}')
                        why, after = t('journal'), entries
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
