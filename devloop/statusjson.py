"""``devloop status --json``: the schema v1 of the status (#956, ADR 0013, «Interfaccia stabile»).

One JSON object, with ``SCHEMA_VERSION``, for the control plane and any other reader: the
project, the actions running, the open devloop PRs, the issues in progress, the queue of the
ready issues, the escalations with their class and the state of resumption they recorded, the
counters of the open PRs, the next actions and the diagnostics; with #998 also the state of the
pin, the models temporarily unavailable, the temporary measures (the raises of a cap and their
expiry among them) and the budget of the stories. Its codes are those of devloop,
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

from . import activity, budget, github_measures, measures, pin, unavailability, watch
from .config import LEGACY_NEEDS_OPERATOR
from .dispatcher import pr_rounds
from .github import GitHubError
from .journal import JournalError
from .planning import parked, plan, pr_counts, start_order
from .supervision import CONTROL_PLANE_CLASSES, CRITICAL, NON_CRITICAL, critical

SCHEMA_VERSION = 1
# The keys of the object, every one always present (#956).
KEYS = ('schema_version', 'generated_at', 'project', 'activity', 'prs', 'issues', 'queue',
        'escalations', 'capacity', 'next', 'diagnostics',
        # #998, added to v1: the rest of the text of ``devloop status``, first part.
        'pin', 'unavailable_models', 'measures', 'budget')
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
DIAGNOSTIC_CODES = (ACTIVITY_UNREADABLE, ESCALATION_UNREADABLE, PIN_UNREADABLE,
                    MEASURES_UNREADABLE, BUDGET_UNREADABLE)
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


def pr_entry(pr, cfg, reviews=None):
    return {'number': pr.number, 'issue': _int(pr.issue), 'title': pr.title,
            'head_sha': _text(pr.head_sha),
            'labels': sorted(l for l in pr.labels if l.startswith('agent:')),
            'rounds': pr_rounds(pr, cfg, reviews), 'ci': _text(pr.checks),
            'merge_state': _text(pr.merge_state), 'parked': parked(pr, cfg)}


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


def empty_parity(cfg):
    """The keys of #998 with nothing to show: ``null`` and empty lists."""
    return {'pin': {'behind': None, 'failed': None, 'held': []}, 'unavailable_models': [],
            'measures': [],
            'budget': {'enabled': cfg.budget.enabled, 'stories': [], 'no_story': []}}


def build(cfg, snap, reviews, planned, actions, activity_part, escalations, diagnostics,
          now, unreadable=(), parity=None):
    """The object of schema v1 from what ``devloop status`` reads: ``snap`` and the ``reviews``
    of its PRs by number, the configuration it ``planned`` with, the next ``actions``,
    ``activity_part`` (``activity_section``), the ``escalations`` (``escalation``), the
    ``diagnostics`` and ``now`` (epoch). ``unreadable``: the escalated items whose thread could
    not be read; nothing is deduced from it, so a PR among them has ``rounds`` ``null`` and no
    next action on one of them is listed. ``parity``: the keys of #998 (``pin``,
    ``unavailable_models``, ``measures``, ``budget``), each ``null`` or empty without it."""
    unreadable = set(unreadable)
    working, held = pr_counts(snap, planned)
    return {
        'schema_version': SCHEMA_VERSION,
        'generated_at': _iso(now),
        'project': {'repo': cfg.repo, 'base_branch': cfg.base_branch,
                    'merge_mode': cfg.merge.mode, 'language': cfg.language},
        'activity': activity_part,
        'prs': [dict(pr_entry(pr, cfg, reviews.get(pr.number)), rounds=None)
                if pr.number in unreadable else pr_entry(pr, cfg, reviews.get(pr.number))
                for pr in sorted(snap.prs, key=lambda p: p.number)],
        'issues': [{'number': n, 'state': 'working'} for n in sorted(set(snap.working_issues))],
        'queue': [queue_entry(position, issue) for position, issue
                  in enumerate(sorted(snap.ready_issues, key=start_order), 1)],
        'escalations': sorted(escalations, key=lambda e: (e['item'], e['number'])),
        'capacity': {'open_prs': working, 'max_open_prs': planned.max_open_prs,
                     'parked_prs': held, 'max_parked_prs': planned.max_parked_prs},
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
