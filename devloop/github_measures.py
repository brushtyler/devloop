"""The temporary measures devloop reads on GitHub (#845), for the registry of the measures
(``measures``, #838): ``devloop status`` and the summary of ``[report] issue`` show them among the
measures in force, with what, since when, why, until when and how each is removed.

- ``merge-hold:<PR>``: an open PR with ``agent:merge-hold``, while the label is there. Its
  author, its why and its start are those of the latest ``hold`` record of the dispatcher on the
  PR (#172), when that record is a ``hold``; a label added by hand has none.
- ``capacity:<key>``: a temporary capacity limit in force, only the grants a tick plans with
  (``dispatch_supervision.capacity_limits``, the same rules), from the ``supervision`` records
  of ``[report] issue``: its author, its why, its start and its end (``until``) are those of the
  grant.
- ``grant-round:<PR>.<n>``: the n-th review round granted with ``/devloop grant-round`` to an
  open PR (#405, #553), while the PR is open, also once used: its author, its why and its start
  are those of the ``supervision`` record of the grant.
- ``merge-budget:<comment>``: an extension of the cap of the delegated merges granted with
  ``/devloop merge-budget`` in the comment ``<comment>`` of ``[report] issue`` (#941), while it
  is in force, with the same rules as the cap of a tick (``dispatch_supervision.
  merge_budget_extensions``): its author, its why, its start, its value and its end (its expiry,
  or the UTC day of an extension recorded before #941) are those of the grant.

Only the records the dispatcher signed count. The registry may complete their why and their
end; an end these records do not give stays "to complete". Reading them grants and revokes
nothing: a hold, a capacity limit and a round keep their own rules.

``pr_states`` reads the state of the PRs the ends ``pr-merged:<PR>`` of the registry name (#846).
"""

from .apps import DISPATCHER
from .dispatch_supervision import _epoch, capacity_limits, merge_budget_extensions
from .github import GitHubError
from .markdown import read_marker
from .measures import TEXT_MAX
from .supervision import GRANT_ROUND

HOLD = 'merge-hold'
CAPACITY = 'capacity'
ROUND = 'grant-round'
BUDGET = 'merge-budget'


def read(cfg, gh, trust, now, log=lambda line: None):
    """``(seen, families)`` for ``measures.active``: ``{key: {since, by, reason, until, value}}``
    of the measures in force on GitHub, and the families read. A family that cannot be read is
    left out of both, and logged: its records are shown with their state not known."""
    seen, families = {}, set()

    def signed(comment, kind):
        record = read_marker(comment.get('body') or '', kind)
        if record is None or not trust.wrote((comment.get('author') or {}).get('login'),
                                             DISPATCHER):
            return None
        return record

    try:
        found = {}
        for pr in gh.open_prs():
            number = pr.get('number')
            if not isinstance(number, int) or isinstance(number, bool):
                continue
            comments = gh.pr_comments(number)
            labels = {label.get('name') for label in pr.get('labels') or []}
            if cfg.labels.merge_hold in labels:
                found[f'{HOLD}:{number}'] = _hold(comments, signed)
            rounds = 0
            for comment in comments:
                record = signed(comment, 'supervision')
                if (record and record.get('command') == GRANT_ROUND
                        and record.get('outcome') == 'granted'):
                    rounds += 1
                    found[f'{ROUND}:{number}.{rounds}'] = _measure(record, comment)
        seen.update(found)
        families |= {HOLD, ROUND}
    except GitHubError as exc:
        log(f'measures: the holds and the rounds granted on the open PRs cannot be read: {exc}')
    try:
        records = _report_records(cfg, gh, signed)
        seen.update(_capacity(cfg, records, now))
        seen.update(_merge_budget(records, now))
        families |= {CAPACITY, BUDGET}
    except GitHubError as exc:
        log('measures: the temporary capacity limits and the extensions of the delegated merges '
            f'cannot be read: {exc}')
    return seen, families


def pr_states(gh, log=lambda line: None):
    """The reader of the state of a PR for the ends ``pr-merged:<PR>`` (#846,
    ``measures.verify``): ``MERGED``, ``OPEN`` or ``CLOSED`` as GitHub gives it, None when the
    PR cannot be read (logged). Each PR is read once."""
    cache = {}

    def read(number):
        if number not in cache:
            try:
                state = (gh.pr_state(number) or {}).get('state')
            except GitHubError as exc:
                log(f'measures: whether #{number} was merged is not known: {exc}')
                state = None
            cache[number] = state if state in ('MERGED', 'OPEN', 'CLOSED') else None
        return cache[number]
    return read


def _hold(comments, signed):
    """The measure of a PR in ``agent:merge-hold``, from the latest ``hold`` record of the
    dispatcher when it is a hold; without one, nothing is known of it."""
    latest = None
    for comment in comments:
        record = signed(comment, 'hold')
        if record is not None:
            latest = (record, comment)
    if latest is None or latest[0].get('event') != 'hold':
        return {}
    return _measure(*latest)


def _report_records(cfg, gh, signed):
    """The dispatcher's ``supervision`` records of ``[report] issue``, oldest first, each with
    the time of its comment: none without the issue."""
    issue = cfg.report.issue
    if not issue:
        return []
    records = []
    for comment in gh.issue_comments(issue):
        record = signed(comment, 'supervision')
        if record is not None:
            records.append((record, comment.get('created_at')))
    return records


def _capacity(cfg, records, now):
    """The temporary capacity limits in force, as a tick plans with them
    (``Dispatcher._capacity``): none with the delegation off."""
    if not (cfg.delegations.capacity or cfg.coordinator is not None):
        return {}
    return {f'{CAPACITY}:{key}': dict(_measure(limit, {'created_at': limit.get('at')}),
                                      until=limit['until'], value=limit['value'])
            for key, limit in capacity_limits(cfg, records, now, lambda line: None).items()}


def _merge_budget(records, now):
    """The extensions of the cap of the delegated merges in force, as the cap of a tick counts
    them (``MergeMixin._merge_budget_extensions``), by the id of the comment of their command:
    their end is their expiry, or the UTC day of one recorded before #941. The dispatcher's
    records always carry that id; one without it has no key, and is not shown."""
    found = {}
    for extension in merge_budget_extensions(records, now):
        ident = extension['comment']
        if not isinstance(ident, int) or isinstance(ident, bool) or ident < 0:
            continue
        found[f'{BUDGET}:{ident}'] = dict(_measure(extension, {'created_at': extension['at']}),
                                          until=extension['until'] or extension['day'],
                                          value=extension['n'])
    return found


def _measure(record, comment):
    """Author, why and start of a measure from its ``record`` and its ``comment``."""
    at = _epoch(comment.get('created_at'))
    return {'since': int(at) if at is not None else None, 'by': _one_line(record.get('by'), 40),
            'reason': _one_line(record.get('reason'), TEXT_MAX)}


def _one_line(text, limit):
    """``text`` on one line, at most ``limit`` characters; None when empty."""
    if not isinstance(text, str):
        return None
    text = ' '.join(''.join(c if c.isprintable() else ' ' for c in text).split())
    if len(text) > limit:
        text = text[:limit - 1].rstrip() + '…'
    return text or None
