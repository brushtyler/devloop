"""``devloop status --json``: the schema v1 of the status (#956, ADR 0013, «Interfaccia stabile»).

One JSON object, with ``SCHEMA_VERSION``, for the control plane and any other reader: the
project, the actions running, the open devloop PRs, the issues in progress, the queue of the
ready issues, the escalations with their class and the state of resumption they recorded, the
counters of the open PRs, the next actions and the diagnostics; with #998 also the state of the
pin, the models temporarily unavailable, the temporary measures (the raises of a cap and their
expiry among them) and the budget of the stories; with #1002 the runtime defaults of the
implementer and of the reviewers, the choices of the agents of each ready issue and open PR,
and the warnings on the labels of the agents; with #1005 the operator's direction, the
channel of the notices with the logins the requests for a decision mention, and the label of
the tracking issues; with #1012 the test commands the turns of each agent admit, the transition
of the operator label from its old name, and the open findings of the integrity check of each
PR; with #1090 the quota groups remembered unavailable, so that every section of the text has
its field. Its codes are those of devloop,
never translated; a value devloop does not have is ``null``, the absence of elements an empty
list. The contract, its compatibility and its errors are in ``docs/devloop/reference.md``
(«devloop status --json»).

``build`` is pure: it takes what ``devloop status`` already reads and returns the object, so
that the tests check it offline. ``collect`` reads those inputs from the dispatcher, as the
text of ``devloop status`` does, and writes nothing.
"""

import json
import time
from pathlib import Path
from types import SimpleNamespace

from . import (activity, agentchoice, agentdefault, agentlabels, budget, direction,
               github_measures, measures, pin, reviewerchoice, tracking, unavailability, watch)
from .agents import checked_commands, command_checks
from .choice import (CHOICE_FIELD, COMMAND, DEFAULT, IMPLEMENTER, ISSUE_SCOPE, PROJECT_SCOPE,
                     SOURCE_SCOPES)
from .config import IMPLEMENTER_LABEL, LEGACY_NEEDS_OPERATOR, REVIEWER_LABEL
from .context import label_transition
from .dispatch_integrity import open_integrity
from .dispatcher import pr_rounds
from .github import GitHubError
from .journal import JournalError
from .planning import parked, plan, pr_counts, start_order
from .policy import receipt_of
from .review import current_round
from .supervision import CONTROL_PLANE_CLASSES, CRITICAL, NON_CRITICAL, critical

SCHEMA_VERSION = 1
# The keys of the object, every one always present (#956).
KEYS = ('schema_version', 'generated_at', 'project', 'activity', 'prs', 'issues', 'queue',
        'escalations', 'capacity', 'next', 'diagnostics',
        # #998, added to v1: the rest of the text of ``devloop status``, first part.
        'pin', 'unavailable_models', 'measures', 'budget',
        # #1002, added to v1: the choices of the agents and the runtime defaults.
        'runtime_defaults', 'choices',
        # #1005, added to v1: the direction, the notices and the tracking issues.
        'direction', 'notify', 'tracking',
        # #1012, added to v1: the admitted commands and the transition of the labels (the open
        # findings of integrity are ``integrity_findings`` of each PR).
        'commands', 'label_transition',
        # #1090, added to v1: the quota groups remembered unavailable (ADR 0010, Q10-1).
        'unavailable_quota_groups')
# The states of an action (``activity``), as the text of ``devloop status`` names them.
ACTION_STATES = ('running', 'stalled', 'interrupted')
# Where an escalation waits: its label, ``agent:needs-operator`` or ``agent:needs-supervisor``.
ESCALATION_TARGETS = ('operator', 'supervisor')
# The records that may put an item in escalation (``SupervisionMixin._operator_record``).
RECORD_KINDS = ('notice', 'policy', 'preflight')
# The codes of the diagnostics of v1.
ACTIVITY_UNREADABLE = 'activity_unreadable'
ESCALATION_UNREADABLE = 'escalation_unreadable'
# #998: the pinned copy not compared with the base branch, the measures (their registry, or a
# family of those read on GitHub) and the journal of the budget, not read.
PIN_UNREADABLE = 'pin_unreadable'
MEASURES_UNREADABLE = 'measures_unreadable'
BUDGET_UNREADABLE = 'budget_unreadable'
# #1002: the state of the runtime defaults, and the labels of the repository with the open
# issues whose choice names an agent no longer admitted, not read.
RUNTIME_DEFAULTS_UNREADABLE = 'runtime_defaults_unreadable'
AGENT_LABELS_UNREADABLE = 'agent_labels_unreadable'
# #1005: the issue of the direction, and the label of the tracking issues, not read.
DIRECTION_UNREADABLE = 'direction_unreadable'
TRACKING_UNREADABLE = 'tracking_unreadable'
# #1012: the labels of the repository, for the transition of the operator label, not read.
LABEL_TRANSITION_UNREADABLE = 'label_transition_unreadable'
DIAGNOSTIC_CODES = (ACTIVITY_UNREADABLE, ESCALATION_UNREADABLE, PIN_UNREADABLE,
                    MEASURES_UNREADABLE, BUDGET_UNREADABLE, RUNTIME_DEFAULTS_UNREADABLE,
                    AGENT_LABELS_UNREADABLE, DIRECTION_UNREADABLE, TRACKING_UNREADABLE,
                    LABEL_TRANSITION_UNREADABLE)
# #1012: where the repository stands in the rename of the operator label from its old name
# (``context.label_transition``): only the old one exists, or both; ``null`` when the old one is
# gone, or the labels were not read.
TRANSITION_STATES = ('rename', 'both')
# #1002: the states of a runtime default: in force, lapsing at the next tick, lapsed with its
# comment or its journal event not recorded yet.
DEFAULT_STATES = ('in_force', 'lapsing', 'lapsed')
# #1002: an ``impl:`` or ``rev:`` label that does not show the records: on the item without a
# record that chooses it, or shown by the records and missing from the item.
LABEL_STATES = ('without_record', 'missing')
# The families of the temporary measures (``measures``): those of the host command, those read
# on GitHub, the raises of a cap; a measure recorded by hand has none (``null``).
MEASURE_FAMILIES = (measures.PAUSE, measures.ROLE_STOP.rstrip(':'),
                    measures.ROLE_DISABLE.split(':', 1)[0], *measures.OBSERVED, measures.RAISE)
# The classes of escalation of the contract (``docs/devloop/guide.md``): any other is critical.
KNOWN_CLASSES = (*NON_CRITICAL, *CRITICAL)


def _iso(epoch):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(epoch))


def _text(value):
    """``value`` when a non-empty string, else ``None``."""
    return value if isinstance(value, str) and value else None


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _when(epoch):
    """``epoch`` (seconds) in ISO 8601 UTC, or ``None`` when it is not a number."""
    number = epoch if isinstance(epoch, (int, float)) and not isinstance(epoch, bool) else None
    return None if number is None else _iso(number)


def diagnostic(code, message):
    return {'code': code, 'message': message}


def activity_section(state_dir, alive=activity.pid_alive, held=activity.lock_held):
    """``({actions, restart}, diagnostics)`` from the records of ``state_dir``: each action
    running, stalled or interrupted, as ``activity.describe`` reads it, and the restart from a
    new pinned copy that waits for them (``null`` without one)."""
    record = activity.read(state_dir)
    actions, found = [], []
    if record is not None and 'error' in record:
        found.append(diagnostic(ACTIVITY_UNREADABLE, record['error']))
        record = None
    records = []
    if record is not None:
        records = record['actions'] if isinstance(record.get('actions'), list) else [record]
    live = held(Path(state_dir) / activity.LOCK)
    for entry in records:
        if not isinstance(entry, dict):
            found.append(diagnostic(ACTIVITY_UNREADABLE, 'an action is not an object'))
            continue
        stalled = entry.get('stalled') if isinstance(entry.get('stalled'), dict) else None
        if not (live and alive(entry.get('pid'))):
            state = 'interrupted'
        else:
            state = 'stalled' if stalled is not None else 'running'
        actions.append({
            'state': state, 'kind': _text(entry.get('kind')), 'number': _int(entry.get('number')),
            'agent': _text(entry.get('agent')), 'fallback_model': _text(entry.get('fallback')),
            'started_at': _text(entry.get('started_at')),
            'stalled_since': _text((stalled or {}).get('since')) if state == 'stalled' else None,
            'stalled_command': (_text((stalled or {}).get('command')) if state == 'stalled'
                                else None)})
    restart = None
    line = activity.describe_restart(state_dir, alive=alive, held=held)
    if line is not None:
        try:
            saved = json.loads((Path(state_dir) / activity.RESTART).read_text(encoding='utf-8'))
        except (OSError, ValueError):
            saved = {}
        saved = saved if isinstance(saved, dict) else {}
        restart = {'sha': _text(saved.get('sha')), 'since': _text(saved.get('since')),
                   'running': len(actions)}
    return {'actions': actions, 'restart': restart}, found


def escalation(kind, number, labels, cfg, record_kind=None, record=None, origin=None):
    """The escalation of issue or PR ``number`` (``kind``: ``issue`` or ``pr``) with ``labels``,
    from the record that put it there (``record_kind``, ``record``): its class and the state
    of resumption it recorded, never changed (#956). ``origin``: the class the supervisor had,
    for one it handed to the operator."""
    lb = cfg.labels
    record = record if isinstance(record, dict) else {}
    cls = _text(record.get('class'))
    head = record.get('head') if isinstance(record.get('head'), str) else None
    if head is None and isinstance(record.get('key'), dict):
        head = _text(record['key'].get('head'))
    return {
        'item': kind, 'number': number,
        'to': 'operator' if labels & lb.operator() else 'supervisor',
        'class': cls, 'critical': critical(cls), 'known_class': cls in KNOWN_CLASSES,
        'technical': cls in CONTROL_PLANE_CLASSES,
        'origin_class': _text(origin),
        'record': record_kind if record_kind in RECORD_KINDS else None,
        'event': _text(record.get('event')),
        'step': _text(record.get('step')), 'resume': _text(record.get('resume')),
        'head': _text(head)}


def integrity_entry(finding):
    """An open finding of the integrity check (#820) as ``devloop status`` shows it under its
    PR (#1012): its ``key``, its ``rule``, its ``file`` and its ``line``."""
    return {'key': finding['key'], 'rule': _text(finding.get('rule')),
            'file': _text(finding.get('file')), 'line': _int(finding.get('line'))}


def pr_entry(pr, cfg, reviews=None):
    found = open_integrity(pr.reviews if reviews is None else reviews, pr.closures)
    return {'number': pr.number, 'issue': _int(pr.issue), 'title': pr.title,
            'head_sha': _text(pr.head_sha),
            'labels': sorted(l for l in pr.labels if l.startswith('agent:')),
            'rounds': pr_rounds(pr, cfg, reviews), 'ci': _text(pr.checks),
            'merge_state': _text(pr.merge_state), 'parked': parked(pr, cfg),
            # #1012, added to v1.
            'integrity_findings': [integrity_entry(f) for f in found]}


def queue_entry(position, issue):
    return {'position': position, 'number': issue['number'], 'title': issue.get('title') or '',
            'priority': issue.get('priority', 'normal'), 'ready_at': _text(issue.get('ready_at')),
            'labeled_by': _text(issue.get('labeler')),
            'blocked_by': list(issue.get('blocked_by') or ()),
            'blocks': list(issue.get('blocks') or ()), 'cycle': list(issue.get('cycle') or ()),
            'dropped': [{'ref': ref, 'reason': reason}
                        for ref, reason in issue.get('dropped') or ()],
            'orphans': list(issue.get('orphans') or ())}


def pin_section(cfg, state_dir, pinner):
    """``({behind, failed, held}, diagnostics)``, the state of the pin as ``devloop status``
    shows it (#998): the pinned copy behind ``origin/<base_branch>`` in the files of the
    installation (#430, ``null`` when it is not, or without a pinned copy), the last auto-pin
    that failed the checks (#453, ``null`` without one) and the steps on the host that hold
    the auto-pin (#462, #473)."""
    found, behind = [], None
    if pinner is not None:
        try:
            drift = pinner.drift(cfg.base_branch, cfg.pin.touches)
        except (pin.PinError, OSError) as exc:
            found.append(diagnostic(PIN_UNREADABLE, f'pinned copy: not compared with '
                                                    f'origin/{cfg.base_branch}: {exc}'))
            drift = None
        if drift is not None:
            behind = {'copy': drift['copy'], 'commit': drift['commit'],
                      'base_commit': drift['head'], 'ancestor': drift['ancestor'],
                      'changed_files': list(drift['changed'])}
    record = pin.failed(state_dir)
    failed = None if record is None else {
        'sha': record['sha'], 'ref': _text(record.get('ref')),
        'reason': _text(record.get('reason')), 'step': _text(record.get('step')),
        'at': _when(record.get('at'))}
    held = [{'pr': _int(s.get('pr')), 'issue': _int(s.get('issue')),
             'head': _text(s.get('head')), 'merge': pin.merge_known(s),
             'outside': bool(s.get('outside')), 'uncertain': bool(s.get('uncertain')),
             'alerted': s.get('alerted') is not False, 'step': _text(s.get('step'))}
            for s in pin.held(state_dir) or ()]
    return {'behind': behind, 'failed': failed, 'held': held}, found


def unavailable_section(state_dir, now):
    """The models an agent skips until their time (#151), as ``devloop status`` shows them."""
    memory = unavailability.Memory(state_dir, clock=lambda: now)
    return [{'agent': key, 'model': model, 'since': entry['since'], 'until': entry['until'],
             'reason': entry['reason']} for key, model, entry in memory.entries()]


def unavailable_groups_section(state_dir, now):
    """The quota groups remembered unavailable until their time (#1090, ADR 0010, Q10-1), as
    ``devloop status`` shows them."""
    memory = unavailability.Memory(state_dir, clock=lambda: now)
    return [{'group': group, 'since': entry['since'], 'until': entry['until'],
             'reason': entry['reason']} for group, entry in memory.group_entries()]


def measure_family(key):
    """The family of the measure ``key`` (``MEASURE_FAMILIES``), ``None`` for one by hand."""
    if key == measures.PAUSE:
        return measures.PAUSE
    name = key.split(':', 1)[0] if ':' in key else None
    return name if name in MEASURE_FAMILIES else None


def measure_entry(m, now):
    """A temporary measure (``measures.Measure``) as ``devloop status`` shows it (#838)."""
    found = measures.condition(m.until)
    return {
        'key': m.key, 'family': measure_family(m.key), 'what': m.what_text(),
        'since': _when(m.since) if m.since else None, 'by': _text(m.by),
        'reason': _text(m.reason), 'until': _text(m.until), 'until_at': _when(m.until_at),
        'past': m.past(now),
        'condition': None if found is None else {'kind': found[0], 'number': found[1],
                                                 'state': _text(m.condition),
                                                 'note': _text(m.note)},
        'value': _int(m.value), 'default': _int(m.default), 'undo': m.undo_text(),
        'registered': m.registered, 'in_force': m.in_force}


def measures_section(cfg, state_dir, gh, now):
    """``(measures, diagnostics)``: the temporary measures in force, those read on GitHub and
    the raises of a cap too, as ``devloop status`` shows them (#838, #845, #846, #941). A
    registry that cannot be read leaves the list empty, a family of GitHub that cannot be read
    leaves the state of its measures ``null``: each with a diagnostic."""
    found = []

    def log(line):
        found.append(diagnostic(MEASURES_UNREADABLE, line))
    observed = github_measures.read(cfg, gh, watch.Trust.from_config(cfg), now, log=log)
    try:
        active = measures.active(cfg, state_dir, observed=observed, now=now)
    except measures.MeasureError as exc:
        return [], found + [diagnostic(MEASURES_UNREADABLE, f'measures: {exc}')]
    measures.verify(active, measures.pending_in(state_dir),
                    github_measures.pr_states(gh, log=log))
    return [measure_entry(m, now) for m in active], found


def budget_section(cfg, ledger, issues):
    """``({enabled, stories, no_story}, diagnostics)``: with the budget on (#393), the state of
    the budget of each story of ``issues`` (``budget.view``) and the issues of no story
    (#396), as ``devloop status`` shows them; empty lists with the budget off or without a
    ledger."""
    part = {'enabled': cfg.budget.enabled, 'stories': [], 'no_story': []}
    if ledger is None:
        return part, []
    try:
        found = budget.status(cfg.budget, ledger.journal, cfg.repo, issues)
    except JournalError as exc:
        return part, [diagnostic(BUDGET_UNREADABLE,
                                 f'budget: the journal cannot be read: {exc}')]
    for issue, view in found:
        if view is None:
            part['no_story'].append(issue)
        else:
            part['stories'].append(view)
    return part, []


def default_entry(cfg, found):
    """The runtime default ``found`` of a role (``agentdefault.Store``, ADR 0012, P12-5) as
    ``devloop status`` shows it (#1002): in force, lapsing at the next tick, or lapsed."""
    pending = agentdefault.pending_lapse(found)
    if pending:
        state, cause, text = 'lapsed', pending.get('cause'), pending.get('text')
    else:
        cause, text = agentdefault.lapse(cfg, found)
        state = 'lapsing' if cause else 'in_force'
    replaces = found.get('replaces') or {}
    default = replaces.get('default')
    return {'keys': list(found['keys']), 'scope': PROJECT_SCOPE, 'state': state,
            'cause': _text(cause), 'cause_text': _text(text), 'by': _text(found.get('by')),
            'at': _text(found.get('at')), 'issue': _int(found.get('issue')),
            'reason': _text(found.get('reason')),
            'replaces': {'default': list(default) if isinstance(default, list)
                         else [default] if isinstance(default, str) else [],
                         'areas': [{'label': label, 'key': key}
                                   for label, key in replaces.get('areas') or ()]}}


def runtime_defaults_section(cfg, dispatcher):
    """``({enabled, implementer, reviewers}, diagnostics)``: the runtime default of each role,
    as ``devloop status`` shows it (#1002); ``enabled`` with ``[report] issue``, without which
    no runtime default applies. A state that cannot be read is a diagnostic, and the configured
    defaults hold."""
    part = {'enabled': bool(cfg.report.issue), 'implementer': None, 'reviewers': None}
    if not cfg.report.issue:
        return part, []
    entries, error = dispatcher._read_defaults()
    for role in agentdefault.ROLES:
        if entries.get(role) is not None:
            part[role] = default_entry(cfg, entries[role])
    if not error:
        return part, []
    return part, [diagnostic(RUNTIME_DEFAULTS_UNREADABLE,
                             f'runtime defaults: {agentdefault.FILE} cannot be read ({error}): '
                             'the configured defaults hold')]


def reviewer_set(cfg, chosen, runtime, target):
    """The set of reviewers each round chooses among: ``chosen`` for the issue or the PR (its
    item ``target``), or the runtime default of the project (``runtime``), or the pool."""
    if chosen:
        return {'keys': list(chosen['keys']), 'source': chosen['source'],
                'scope': chosen['scope'], 'target': target, 'number': _int(chosen.get('number'))}
    keys, source = (runtime['keys'], runtime['source']) if runtime else (cfg.pool(), DEFAULT)
    return {'keys': list(keys), 'source': source, 'scope': PROJECT_SCOPE, 'target': None,
            'number': None}


def pending_reviewers(records):
    """The set of reviewers pending (``reviewerchoice.pending_set``) with what it lacks."""
    keys = reviewerchoice.pending_set(records)
    if keys is None:
        return None
    why = next((r.get('missing') for r in reversed(records)
                if r.get('outcome') == reviewerchoice.PENDING), None)
    return {'keys': list(keys), 'missing': _text(why)}


def label_states(role, prefix, want, labels):
    """The labels of ``role`` (``prefix``) among ``labels`` that the records (``want``, their
    projection) do not show, and those they show that are missing."""
    present = {name for name in labels if name.startswith(prefix)}
    return ([{'label': n, 'role': role, 'state': 'without_record'}
             for n in sorted(present - want)]
            + [{'label': n, 'role': role, 'state': 'missing'} for n in sorted(want - present)])


def unconfigured(cfg, implementer, reviewers):
    """The agents a choice in effect names that are no longer admitted (ADR 0012, P12-4)."""
    keys = agentlabels.unconfigured_keys(cfg, agentchoice.ROLE,
                                         [implementer] if implementer else [])
    return {'implementer': keys[0] if keys else None,
            'reviewers': agentlabels.unconfigured_keys(cfg, reviewerchoice.ROLE, reviewers)}


def issue_choice(cfg, c, runtime):
    """A ready issue of ``Dispatcher.agent_choices`` as ``devloop status`` shows it."""
    implementer = None if c['problem'] else {
        'key': c['key'], 'source': c['source'], 'scope': SOURCE_SCOPES[c['source']]}
    return {'number': c['number'], 'implementer': implementer, 'problem': _text(c['problem']),
            'reviewers': reviewer_set(cfg, c['chosen'], runtime, reviewerchoice.ISSUE),
            'pending_reviewers': pending_reviewers(c['reviewers']),
            'labels': (label_states(IMPLEMENTER, IMPLEMENTER_LABEL,
                                    agentchoice.projection(c['records']), c['labels'])
                       + label_states(reviewerchoice.ROLE, REVIEWER_LABEL,
                                      reviewerchoice.projection(c['reviewers']), c['labels'])),
            'unconfigured': unconfigured(cfg, c['implementer_choice'], c['reviewer_keys'])}


def pr_choice(cfg, c, runtime):
    """An open PR of ``Dispatcher.agent_choices`` as ``devloop status`` shows it: the
    implementer of its marker, with the source and the scope the marker records (``null``
    before P12-1), or that of its latest change; the reviewers of its latest round; the set
    its next round chooses among."""
    pr = c['pr']
    meta = pr.meta or {}
    record = meta.get(CHOICE_FIELD)
    known = (isinstance(record, dict) and record.get('source') in SOURCE_SCOPES
             and record.get('scope') in (ISSUE_SCOPE, PROJECT_SCOPE))
    marker = _text(meta.get('implementer'))
    changes = [r for r in getattr(pr, 'implementer_records', None) or ()
               if r.get('outcome') == agentchoice.CHOSEN]
    if changes:
        implementer = {'key': _text(changes[-1].get('key')), 'source': COMMAND,
                       'scope': ISSUE_SCOPE}
    else:
        implementer = {'key': marker, 'source': record['source'] if known else None,
                       'scope': record['scope'] if known else None}
    records = [r for r in current_round(c['reviews']) if r.get('source') == 'agent']
    receipt = receipt_of(records[0]) if records else None
    latest = None
    if receipt is not None and receipt['reviewers']:
        latest = {'reviewers': list(receipt['reviewers']), 'level': receipt['level'],
                  'round': _int(records[0].get('round'))}
    target = (reviewerchoice.PR if reviewerchoice.in_effect(c['reviewers']) is not None
              else reviewerchoice.ISSUE)
    return {'number': pr.number, 'issue': _int(pr.issue), 'implementer': implementer,
            'marker_implementer': marker, 'implementer_changes': len(changes),
            'latest_round': latest,
            'reviewers': reviewer_set(cfg, getattr(pr, 'reviewer_choice', None), runtime,
                                      target),
            'pending_reviewers': pending_reviewers(c['reviewers']),
            'labels': (label_states(reviewerchoice.ROLE, REVIEWER_LABEL,
                                    reviewerchoice.projection(c['reviewers'], c['base']),
                                    pr.labels) if pr.meta else []),
            'unconfigured': unconfigured(cfg, c['implementer_choice'], c['reviewer_keys'])}


# The fields of a choice read from the thread of its item: ``null`` when it was not read.
ISSUE_THREAD_FIELDS = ('implementer', 'problem', 'reviewers', 'pending_reviewers', 'labels',
                       'unconfigured')
PR_THREAD_FIELDS = ('implementer', 'implementer_changes', 'latest_round', 'reviewers',
                    'pending_reviewers', 'labels', 'unconfigured')


def choices_section(cfg, chosen, unreadable=()):
    """``{issues, prs}``: the implementer and the reviewers in effect of each ready issue and
    of each open PR (``Dispatcher.agent_choices``, ADR 0012, P12-1 to P12-6), as ``devloop
    status`` shows them (#1002). An item of ``unreadable`` has the fields read from its thread
    ``null``: nothing is deduced from a thread not read."""
    runtime, issues, prs = chosen
    found = {'issues': [issue_choice(cfg, c, runtime) for c in issues],
             'prs': [pr_choice(cfg, c, runtime) for c in prs]}
    for name, fields in (('issues', ISSUE_THREAD_FIELDS), ('prs', PR_THREAD_FIELDS)):
        found[name] = [dict(entry, **dict.fromkeys(fields)) if entry['number'] in unreadable
                       else entry for entry in found[name]]
    return found


def agent_labels_section(cfg, dispatcher, snap):
    """``({others, missing_labels}, diagnostics)``, the warnings of ``devloop status`` on the
    labels of the agents (ADR 0012, P12-4, #1002): the open issues other than the ready ones
    whose choice in effect names an agent no longer admitted, and the labels of the admitted
    agents the repository lacks. Not read, both empty, with a diagnostic."""
    try:
        names = dispatcher.gh.repo_labels()
        others = dispatcher.unconfigured_choices([i['number'] for i in snap.ready_issues])
    except GitHubError as exc:
        return {'others': [], 'missing_labels': []}, [
            diagnostic(AGENT_LABELS_UNREADABLE, f'agent labels: not checked: {exc}')]
    return {'others': [{'number': o['number'],
                        'unconfigured': unconfigured(cfg, o['implementer_choice'],
                                                     o['reviewer_keys'])} for o in others],
            'missing_labels': agentlabels.missing_labels(cfg, names)}, []


def direction_section(cfg, gh):
    """``({issue, in_force, ignored}, diagnostics)``, the operator's direction as ``devloop
    status`` shows it (#604, #1005): the issue of ``[direction] issue`` (``null`` without one),
    the direction in force on it (``null`` without one) and the comments of trusted users after
    it that look like a direction without being one, not used. Not read, a diagnostic."""
    issue = cfg.direction.issue
    part = {'issue': issue or None, 'in_force': None, 'ignored': []}
    if not issue:
        return part, []
    try:
        comments = gh.issue_comments(issue)
    except GitHubError as exc:
        return part, [diagnostic(DIRECTION_UNREADABLE,
                                 f'direction: not read from issue #{issue}: {exc}')]
    found, doubtful = direction.scan(issue, comments, cfg.trusted_users)
    if found is not None:
        edited = found.updated_at if found.updated_at != found.created_at else None
        part['in_force'] = {'author': found.author, 'created_at': _text(found.created_at),
                            'edited_at': _text(edited), 'url': _text(found.url)}
    part['ignored'] = [{'author': direction.login(c), 'created_at': _text(c.get('created_at')),
                        'url': _text(c.get('url'))} for c in doubtful]
    return part, []


def notify_section(cfg):
    """How the operator is warned, as ``devloop status`` shows it (#593, #1005): the channel of
    the notices (``backend`` and ``interval``, both ``null`` without ``[notify]``: the notices
    are only lines of the log) and the logins the requests for a decision mention."""
    on = cfg.notify.enabled()
    return {'backend': cfg.notify.backend if on else None,
            'interval': cfg.notify.interval if on else None,
            'operator_mentions': list(cfg.operator_mentions)}


def tracking_section(cfg, gh):
    """``({label, label_exists, issues, not_configured}, diagnostics)``, the label of the
    tracking issues in use as ``devloop status`` checks it (#690, #1005): whether the repository
    has it, each issue the configuration names with its keys and whether it has the label, and
    the issues with the label that no key names. Not read: ``label_exists`` and each
    ``labelled`` ``null``, with a diagnostic."""
    configured = tracking.tracking_issues(cfg)
    try:
        exists, labelled = tracking.read(gh)
    except GitHubError as exc:
        exists, labelled = None, None
        found = [diagnostic(TRACKING_UNREADABLE, f'tracking: the label '
                                                 f'{tracking.TRACKING_ACTIVE} not checked: {exc}')]
    else:
        found = []
    return {'label': tracking.TRACKING_ACTIVE, 'label_exists': exists,
            'issues': [{'number': n, 'keys': list(keys),
                        'labelled': None if labelled is None else n in labelled}
                       for n, keys in configured.items()],
            'not_configured': sorted((labelled or set()) - set(configured))}, found


def commands_section(cfg):
    """``{test_cmd, module_test_cmd, turns}``, the test commands the turns of each agent admit,
    as ``devloop status`` checks them (#697, #1012): the two commands (``null`` when not set)
    and, for each agent and mode of its turns, the key that says it (``null`` for an agent with
    no list, codex) and whether each command is admitted (``null``: not set, or no list)."""
    values = checked_commands(cfg)
    return {'test_cmd': _text(values['test_cmd']),
            'module_test_cmd': _text(values['module_test_cmd']),
            'turns': [{'agent': turn['agent'], 'mode': turn['mode'], 'key': _text(turn['key']),
                       **turn['admitted']} for turn in command_checks(cfg)]}


def empty_transition(cfg):
    """``label_transition`` with the labels not read: the flags and ``state`` ``null``."""
    return {'old': LEGACY_NEEDS_OPERATOR, 'new': cfg.labels.needs_operator, 'old_exists': None,
            'new_exists': None, 'state': None}


def label_transition_section(cfg, gh):
    """``({old, new, old_exists, new_exists, state}, diagnostics)``, where the repository
    stands in the rename of the operator label from its name before #248, as ``devloop setup``
    and ``devloop status`` read it (#1012): ``state`` ``rename`` (only the old name: the next
    setup or tick renames it), ``both`` (``devloop status`` warns), or ``null`` (the old name
    is gone). Not read: the flags and ``state`` ``null``, with a diagnostic."""
    part = empty_transition(cfg)
    try:
        names = set(gh.repo_labels())
    except GitHubError as exc:
        return part, [diagnostic(LABEL_TRANSITION_UNREADABLE, f'labels: not checked: {exc}')]
    part.update(old_exists=LEGACY_NEEDS_OPERATOR in names,
                new_exists=cfg.labels.needs_operator in names,
                state=label_transition(SimpleNamespace(repo_labels=lambda: names), cfg.labels))
    return part, []


def empty_parity(cfg):
    """The keys of #998, #1002, #1005, #1012 and #1090 with nothing to show: ``null`` and empty
    lists."""
    return {'pin': {'behind': None, 'failed': None, 'held': []}, 'unavailable_models': [],
            'measures': [],
            'budget': {'enabled': cfg.budget.enabled, 'stories': [], 'no_story': []},
            'runtime_defaults': {'enabled': bool(cfg.report.issue), 'implementer': None,
                                 'reviewers': None},
            'choices': {'issues': [], 'prs': [], 'others': [], 'missing_labels': []},
            'direction': {'issue': cfg.direction.issue or None, 'in_force': None, 'ignored': []},
            'notify': notify_section(cfg),
            'tracking': {'label': tracking.TRACKING_ACTIVE, 'label_exists': None,
                         'issues': [{'number': n, 'keys': list(keys), 'labelled': None}
                                    for n, keys in tracking.tracking_issues(cfg).items()],
                         'not_configured': []},
            'commands': commands_section(cfg), 'label_transition': empty_transition(cfg),
            'unavailable_quota_groups': []}


def build(cfg, snap, reviews, planned, actions, activity_part, escalations, diagnostics,
          now, unreadable=(), parity=None):
    """The object of schema v1 from what ``devloop status`` reads: ``snap`` and the ``reviews``
    of its PRs by number, the configuration it ``planned`` with, the next ``actions``,
    ``activity_part`` (``activity_section``), the ``escalations`` (``escalation``), the
    ``diagnostics`` and ``now`` (epoch). ``unreadable``: the escalated items whose thread could
    not be read; nothing is deduced from it, so a PR among them has ``rounds`` and
    ``integrity_findings`` ``null`` and no next action on one of them is listed. ``parity``:
    the keys of #998 (``pin``, ``unavailable_models``, ``measures``, ``budget``), of #1002
    (``runtime_defaults``, ``choices``), of #1005 (``direction``, ``notify``, ``tracking``),
    of #1012 (``commands``, ``label_transition``) and of #1090 (``unavailable_quota_groups``),
    each ``null`` or empty without it."""
    unreadable = set(unreadable)
    working, parked_prs, held = pr_counts(snap, planned)
    return {
        'schema_version': SCHEMA_VERSION,
        'generated_at': _iso(now),
        'project': {'repo': cfg.repo, 'base_branch': cfg.base_branch,
                    'merge_mode': cfg.merge.mode, 'language': cfg.language},
        'activity': activity_part,
        'prs': [dict(pr_entry(pr, cfg, reviews.get(pr.number)), rounds=None,
                     integrity_findings=None)
                if pr.number in unreadable else pr_entry(pr, cfg, reviews.get(pr.number))
                for pr in sorted(snap.prs, key=lambda p: p.number)],
        'issues': [{'number': n, 'state': 'working'} for n in sorted(set(snap.working_issues))],
        'queue': [queue_entry(position, issue) for position, issue
                  in enumerate(sorted(snap.ready_issues, key=start_order), 1)],
        'escalations': sorted(escalations, key=lambda e: (e['item'], e['number'])),
        'capacity': {'open_prs': working, 'max_open_prs': planned.max_open_prs,
                     'parked_prs': parked_prs, 'max_parked_prs': planned.max_parked_prs,
                     # #1166, added to v1: the PRs in full hold, against neither limit.
                     'held_prs': held},
        'next': [{'kind': a.kind, 'number': a.number, 'reason': _text(a.reason)}
                 for a in actions if a.number not in unreadable],
        'diagnostics': list(diagnostics),
        **dict(empty_parity(cfg), **(parity or {}))}


def _record(dispatcher, comments, to_operator):
    """``(record_kind, record, origin)`` of the record that put an item in escalation, read as
    the dispatcher reads it to answer a command there (``_supervisor_view``)."""
    if to_operator:
        _, anchor = dispatcher._operator_anchor(comments)
        return anchor['kind'], anchor['record'], anchor.get('origin')
    found = dispatcher._dispatcher_records(comments, 'notice', 'escalation')
    return ('notice', found[-1][1], None) if found else (None, {}, None)


class _Threads:
    """``dispatcher.gh`` while the status is read (#956): a read of a comment thread
    (``THREAD_READS``) that fails gives an empty thread, and its error is kept in ``failed``
    by number, for ``collect`` to tell an escalated item from any other. Every other read is
    that of ``gh``."""

    THREAD_READS = ('issue_comments', 'pr_comments', 'pr_reviews')

    def __init__(self, gh):
        self.gh = gh
        self.failed = {}

    def __getattr__(self, name):
        read = getattr(self.gh, name)
        if name not in self.THREAD_READS:
            return read

        def thread(number, *args, **kwargs):
            if number in self.failed:
                return []
            try:
                return read(number, *args, **kwargs)
            except GitHubError as exc:
                self.failed[number] = exc
                return []
        return thread


def _escalated(cfg, dispatcher, snap):
    """The items in escalation, ``(kind, number, labels)``: the PRs of ``snap`` and the issues
    with ``agent:needs-operator`` (under both its names) or ``agent:needs-supervisor``."""
    lb = cfg.labels
    waiting = lb.operator() | {lb.needs_supervisor}
    items = [('pr', pr.number, set(pr.labels)) for pr in snap.prs if pr.labels & waiting]
    seen = {number for _, number, _ in items}
    for label in (lb.needs_operator, LEGACY_NEEDS_OPERATOR, lb.needs_supervisor):
        for raw in dispatcher.gh.issues_with_label(label) or ():
            if raw['number'] in seen:
                continue
            seen.add(raw['number'])
            names = {l['name'] if isinstance(l, dict) else l for l in raw.get('labels') or ()}
            items.append(('issue', raw['number'], names | {label}))
    return items


def collect(cfg, state, dispatcher, now=None, alive=activity.pid_alive,
            held=activity.lock_held):
    """The object of schema v1, read as ``devloop status`` reads its text: nothing is written,
    no command is answered. A comment thread of an escalated item that cannot be read, by the
    snapshot, by ``status_reviews`` or here, leaves its record ``null``, with a diagnostic,
    and nothing is deduced from it (``build``, ``unreadable``). The thread of any other item
    that cannot be read, and any other failure to read GitHub, are the caller's (the command
    fails, nothing on stdout)."""
    now = time.time() if now is None else now
    activity_part, diagnostics = activity_section(state, alive=alive, held=held)
    threads = _Threads(dispatcher.gh)
    dispatcher.gh = threads
    try:
        snap = dispatcher.snapshot()
        reviews = {pr.number: dispatcher.status_reviews(pr) for pr in snap.prs}
        planned = dispatcher._capacity(dry_run=True)
        actions = plan(snap, planned)
        items = _escalated(cfg, dispatcher, snap)
        comments = {number: (threads.pr_comments(number) if kind == 'pr'
                             else threads.issue_comments(number))
                    for kind, number, _ in items}
        # #1002: the implementer and the reviewers of each ready issue and open PR.
        chosen = dispatcher.agent_choices(snap, reviews)
    finally:
        dispatcher.gh = threads.gh
    escalated = {number for _, number, _ in items}
    for number, exc in threads.failed.items():
        if number not in escalated:
            raise exc
    # #998: the rest of the text, read as it reads it, each part that cannot be read a
    # diagnostic.
    parity = {}
    parity['pin'], found = pin_section(cfg, state, getattr(dispatcher, 'pinner', None))
    diagnostics += found
    parity['unavailable_models'] = unavailable_section(state, now)
    parity['measures'], found = measures_section(cfg, state, dispatcher.gh, now)
    diagnostics += found
    parity['budget'], found = budget_section(
        cfg, getattr(dispatcher, 'ledger', None),
        list(snap.working_issues) + [pr.issue for pr in snap.prs])
    diagnostics += found
    # #1002: the runtime defaults, the choices of the agents and the warnings on their labels.
    parity['runtime_defaults'], found = runtime_defaults_section(cfg, dispatcher)
    diagnostics += found
    parity['choices'] = choices_section(cfg, chosen, threads.failed)
    labels_part, found = agent_labels_section(cfg, dispatcher, snap)
    parity['choices'].update(labels_part)
    diagnostics += found
    # #1005: the direction, the notices and the label of the tracking issues.
    parity['direction'], found = direction_section(cfg, dispatcher.gh)
    diagnostics += found
    parity['notify'] = notify_section(cfg)
    parity['tracking'], found = tracking_section(cfg, dispatcher.gh)
    diagnostics += found
    # #1012: the admitted commands and the transition of the operator label.
    parity['commands'] = commands_section(cfg)
    parity['label_transition'], found = label_transition_section(cfg, dispatcher.gh)
    diagnostics += found
    # #1090: the quota groups remembered unavailable (ADR 0010, Q10-1).
    parity['unavailable_quota_groups'] = unavailable_groups_section(state, now)
    escalations = []
    for kind, number, labels in items:
        if number in threads.failed:
            diagnostics.append(diagnostic(ESCALATION_UNREADABLE,
                                          f'#{number}: {threads.failed[number]}'))
            escalations.append(escalation(kind, number, labels, cfg))
            continue
        to_operator = bool(labels & cfg.labels.operator())
        record_kind, record, origin = _record(dispatcher, comments[number], to_operator)
        escalations.append(escalation(kind, number, labels, cfg, record_kind, record, origin))
    return build(cfg, snap, reviews, planned, actions, activity_part, escalations, diagnostics,
                 now, unreadable=threads.failed, parity=parity)
