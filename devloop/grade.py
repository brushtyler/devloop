"""Work grade for issues and pull requests (ADR 0010, sections 5.2, 5.3, 5.5, Q10-5).

A work item is classified into one of three grades — ``small``, ``normal`` or ``large``:

- **Issue** (for the implementer, recorded in the ``request`` snapshot, in the implementer's
  turns and in the PR marker): from the readiness check (``preflight``), or ``normal`` by
  default when no readiness check ran or when a legacy record has no grade.
- **PR** (for reviewers, fixers and sync turns, recorded in the policy receipt's ``reasons``,
  in authenticated ``fix``/``sync`` markers and in the PR's ledger turns): from the PR's full diff
  against the base branch, at each head:
  - ``small``: at most ``SMALL_MAX_LINES`` (40) changed lines in at most ``SMALL_MAX_FILES``
    (3) files, no binary file (unknown line count), review level 1, and none of the exceptions
    of section 5.3;
  - ``large``: more than ``LARGE_MIN_LINES`` (400) changed lines or more than
    ``LARGE_MIN_FILES`` (15) files;
  - ``normal``: everything else.

The labels ``grade:small``, ``grade:normal`` and ``grade:large`` override the readiness check on
an issue and the diff on a PR, when currently present and whose latest ``labeled`` event came
from an admitted login (ADR 0010, D-G: trusted users, and the supervisor on issues and PRs of
trusted users or of devloop's apps, as ``label_admitters`` decides; the coordinator is retired
since ADR 0013, #963). Two or more admitted grade labels on the same issue or PR are incompatible
and escalate as ``configuration``.

The exceptions of section 5.3 always enforce at least ``normal``, overriding labels too:

- review level 2 (sensitive paths, level label, previous level 2, or ``default_level >= 2``);
- security implications: a finding with ``security: true`` in any round of the PR, or a
  readiness check declaring ``security: true``;
- operator-only paths: ``MergePolicy.operator_only`` (including CLI instruction files and CLI
  configuration);
- trust policy: ``TRUST_RULE_PATHS`` (with ``merge_trust_paths``) and ``DELEGATION_PATHS`` /
  ``SUPERVISION_PATH``, a readiness check declaring ``trust_policy`` other than ``none``, or a
  reviewer declaring the trust policy touched in any round of the PR.

A PR's grade never goes down between heads: it rises when the diff grows (or a higher label is
applied) and stays acquired when the diff shrinks, persisted through the PR's policy receipts
and authenticated ``fix``/``sync`` records (independently of the optional ledger).
The model and effort of each grade come from the agent's scale (``[agents.<key>.grades.*]``,
``config.AgentConfig.at_grade``, Q10-6): the implementer works at the grade of the issue, the
fixers and the reviewers at the grade of the PR.

The quota left shifts the grade (ADR 0010, section 5.4, D-D, D-H, Q10-7): at the first decision
of a work (the takeover of an issue; the first grade of a PR, normally its first round), each
quota group of an agent with a ``small`` grade in its scale whose weekly window has less than
``shift_percent`` left, with its reset more than 24 hours away (``quota.low_week``), is recorded
as a ``{kind: 'quota', group, ...}`` reason, but only when the work is ``normal`` and none of the
exceptions of section 5.3 holds. The grade of the work does not change: each agent of a recorded
group with a ``small`` grade works it at ``small`` (``agent_grade``), and its turn records the
grade ``small`` with the source ``quota`` (``agent_record``). A reading absent or too old, a
``large`` work, an agent without scale or of another group keep the ordinary grade. On a PR the
groups recorded at its first decision stay for every later head (``recorded_quota``): a new
reading neither adds nor removes one; a rise of the grade (``large``) or an exception at a head
leaves them unused there.
"""

from dataclasses import dataclass

from .config import quota_group_of
from .i18n import ENGLISH, Catalog
from .planning import label_names
from .policy import link_target, receipt_of
from .review import trust_policy as review_trust_policy
from .supervision import (DELEGATION_PATHS, SUPERVISION_PATH, TRUST_RULE_PATHS, delegation_paths,
                          trust_rule_paths)

# The three grades of work, ordered from lightest to heaviest (ADR 0010, section 5.1).
SMALL, NORMAL, LARGE = 'small', 'normal', 'large'
GRADES = (SMALL, NORMAL, LARGE)
RANK = {SMALL: 0, NORMAL: 1, LARGE: 2}
DEFAULT_GRADE = NORMAL

# Sources of a grade decision (ADR 0010, section 5.5). ``SOURCE_QUOTA``: the grade an agent
# works at when the quota of its group shifted a ``normal`` work (section 5.4, Q10-7).
SOURCE_LABEL = 'label'
SOURCE_PREFLIGHT = 'preflight'
SOURCE_DIFF = 'diff'
SOURCE_QUOTA = 'quota'
SOURCE_DEFAULT = 'default'
SOURCES = (SOURCE_LABEL, SOURCE_PREFLIGHT, SOURCE_DIFF, SOURCE_QUOTA, SOURCE_DEFAULT)

# Labels that set or override the grade on an issue or PR (ADR 0010, section 5.2, D-G).
GRADE_LABELS = {'grade:small': SMALL, 'grade:normal': NORMAL, 'grade:large': LARGE}
GRADE_LABEL_COLORS = {
    'grade:small': 'c5def5',
    'grade:normal': 'c2e0c6',
    'grade:large': 'd93f0b',
}

# Diff thresholds for PR grading (ADR 0010, section 5.2).
SMALL_MAX_LINES = 40
SMALL_MAX_FILES = 3
LARGE_MIN_LINES = 400
LARGE_MIN_FILES = 15

# Section 5.3 exception rule names.
EXC_REVIEW_LEVEL = 'review_level'
EXC_SECURITY = 'security'
EXC_OPERATOR_ONLY = 'operator_only'
EXC_TRUST_POLICY = 'trust_policy'

# The kind of the reason that records the shift of the quota of a group (section 5.4, Q10-7).
KIND_QUOTA = 'quota'

MAX_LISTED_PATHS = 50
MAX_REASON_CHARS = 300


@dataclass(frozen=True)
class GradeDecision:
    """Result of classifying an issue or PR."""
    grade: str
    source: str
    reasons: tuple = ()
    exceptions: tuple = ()
    conflict: tuple = ()

    def to_record(self):
        """JSON record for ledger requests, ledger turns and PR markers (ADR 0010, §5.5)."""
        return {'grade': self.grade, 'source': self.source,
                'reasons': [dict(r) for r in self.reasons]}

    def as_receipt_reason(self):
        """Entry for ``receipt['reasons']`` (excluded from binding receipt comparisons)."""
        return {'kind': 'grade', **self.to_record()}


def valid_grade(value):
    return isinstance(value, str) and value in GRADES


def valid_record(record):
    """Whether ``record`` is a valid persisted grade record (``GradeDecision.to_record``)."""
    return (isinstance(record, dict)
            and record.get('grade') in GRADES
            and record.get('source') in SOURCES
            and isinstance(record.get('reasons'), list)
            and all(isinstance(r, dict) for r in record['reasons']))


def higher(a, b):
    """The heavier of two grades ``a`` and ``b`` (each may be None)."""
    if a not in RANK:
        return b if b in RANK else None
    if b not in RANK:
        return a
    return a if RANK[a] >= RANK[b] else b


def max_grade(grades):
    """The highest valid grade in ``grades``, or None when none is valid."""
    best = None
    for g in grades:
        best = higher(best, g)
    return best


def quota_reason(group, detail):
    """The reason that records the shift of the quota of ``group`` (ADR 0010, section 5.4):
    ``detail`` is ``quota.low_week`` of its reading."""
    return {'kind': KIND_QUOTA, 'group': group, **detail}


def quota_reasons(record):
    """The quota reasons (``quota_reason``) of the grade record ``record``, in order."""
    if not isinstance(record, dict):
        return []
    return [r for r in record.get('reasons') or ()
            if isinstance(r, dict) and r.get('kind') == KIND_QUOTA
            and isinstance(r.get('group'), str) and r['group']]


def with_quota(grade, exceptions, reasons, quota):
    """``reasons`` with the quota reasons ``quota`` when they shift the work (ADR 0010, section
    5.4, D-H): only a ``normal`` work without exceptions of section 5.3; ``large`` never goes
    down, and an exception keeps every agent at least at ``normal``."""
    if grade != NORMAL or exceptions or not quota:
        return reasons
    groups = set()
    for reason in quota:
        if reason['group'] not in groups:
            groups.add(reason['group'])
            reasons.append(dict(reason))
    return reasons


def _scaled_small(agent):
    return any(grade == SMALL for grade, _ in getattr(agent, 'grades', ()) or ())


def agent_grade(grade, agent):
    """The grade ``agent`` (a configured ``AgentConfig``) works at on a work of grade ``grade``:
    a grade name, returned as it is, or a grade record (``GradeDecision.to_record``). A
    ``normal`` record with a quota reason of the quota group of ``agent`` gives ``small`` when
    its scale has that grade (ADR 0010, section 5.4, D-H); everything else, the grade of the
    record."""
    if not isinstance(grade, dict):
        return grade
    name = grade.get('grade')
    if name != NORMAL or not _scaled_small(agent):
        return name
    group = quota_group_of(agent)
    if group and any(r['group'] == group for r in quota_reasons(grade)):
        return SMALL
    return name


def agent_record(record, agent):
    """The grade record of the turn of ``agent`` on a work whose grade record is ``record``
    (ADR 0010, section 5.5): ``record`` itself, unless the quota shifts the work for ``agent``
    (``agent_grade``): then ``small`` with the source ``quota``, the reasons of the work and the
    quota reason of its group only."""
    if (not isinstance(record, dict) or record.get('grade') != NORMAL
            or agent_grade(record, agent) != SMALL):
        return record
    group = quota_group_of(agent)
    return {'grade': SMALL, 'source': SOURCE_QUOTA,
            'reasons': [dict(r) for r in record.get('reasons') or ()
                        if isinstance(r, dict)
                        and (r.get('kind') != KIND_QUOTA or r.get('group') == group)]}


def recorded_quota(records):
    """The quota reasons recorded on a PR among ``records`` (its policy receipts and its
    ``fix``/``sync`` records), one per group, the first found: those of the first decision of
    its grade, which later heads keep (ADR 0010, section 5.4)."""
    found, groups = [], set()
    for record in records:
        if not isinstance(record, dict):
            continue
        rec = receipt_of(record)
        entries = [receipt_grade(rec) if rec is not None else None, record.get('grade')]
        for entry in entries:
            if not valid_record(entry):
                continue
            for reason in quota_reasons(entry):
                if reason['group'] not in groups:
                    groups.add(reason['group'])
                    found.append(dict(reason))
    return found


def _latest_labelers(events):
    """Map label name -> login of its latest ``labeled`` event.

    Accepts both ``{label, by, at}`` dicts (``Tracker.labeled_events``) and ``(label, by, at)``
    tuples (``Tracker.issue_history['labeled']``), oldest first.
    """
    latest = {}
    for event in events:
        if isinstance(event, dict):
            name, by = event.get('label'), event.get('by')
        elif isinstance(event, (tuple, list)) and len(event) >= 2:
            name, by = event[0], event[1]
        else:
            continue
        if isinstance(name, str):
            latest[name] = by
    return latest


def label_grade(labels, events, admitters):
    """Resolve ``grade:*`` labels currently present on an issue or PR (ADR 0010, §5.2, D-G).

    Only labels currently present in ``labels`` whose latest ``labeled`` event in ``events``
    came from a login in ``admitters`` count.

    Returns ``(grade, label, by, conflict)``:
    - no admitted grade label: ``(None, '', '', ())``
    - one admitted grade label: ``(grade, label_name, login, ())``
    - two or more admitted grade labels: ``(None, '', '', tuple(sorted(valid_names)))``
    """
    present = label_names(labels)
    if not (present & set(GRADE_LABELS)):
        return None, '', '', ()
    latest = _latest_labelers(events)
    valid = sorted(name for name in present
                   if name in GRADE_LABELS and latest.get(name) in admitters)
    if len(valid) > 1:
        return None, '', '', tuple(valid)
    if len(valid) == 1:
        name = valid[0]
        return GRADE_LABELS[name], name, latest[name], ()
    return None, '', '', ()


def diff_metrics(changes, numstat=None):
    """Summary metrics of a PR diff for grading: file count, changed lines, binary count.

    ``changes``: ``[{path, links}]`` from ``Workspace.review_diff``.
    ``numstat``: ``[(path, added, removed)]`` from ``Workspace.diff_numstat``, or None when line
    counts are not available (treated conservatively: never ``small``).
    """
    paths = {c['path'] for c in changes if isinstance(c, dict) and c.get('path')}
    files = len(paths)
    if numstat is None:
        return {'files': files, 'lines': None, 'binary': 0, 'known': False}
    lines = 0
    binary = 0
    stat_paths = set()
    for name, added, removed in numstat:
        stat_paths.add(name)
        if added is None or removed is None:
            binary += 1
        else:
            lines += added + removed
    return {'files': max(files, len(stat_paths)), 'lines': lines, 'binary': binary, 'known': True}


def diff_grade(metrics):
    """Classify PR diff ``metrics`` according to ADR 0010, section 5.2 thresholds."""
    files = metrics['files']
    lines = metrics['lines']
    if files > LARGE_MIN_FILES or (metrics['known'] and lines is not None
                                   and lines > LARGE_MIN_LINES):
        return LARGE
    if (metrics['known'] and metrics['binary'] == 0
            and files <= SMALL_MAX_FILES and lines is not None and lines <= SMALL_MAX_LINES):
        return SMALL
    return NORMAL


def _ancestor_of(path, entries):
    norm = path.strip('/')
    return any(norm in ('', '.') or entry.startswith(norm + '/') for entry in entries)


def operator_only_changes(merge_policy, changes):
    """Paths in ``changes`` that hit ``MergePolicy.operator_only`` (including CLI instruction
    files, CLI configuration, and symlinks pointing there or outside the repository)."""
    entries = tuple(e.strip().strip('/') for e in merge_policy.operator_only_paths if e.strip())
    hits = set()
    for change in changes:
        path = change['path']
        if merge_policy.operator_only(path):
            hits.add(path)
        for target in change.get('links') or ():
            resolved = link_target(path, target)
            if (resolved is None or merge_policy.operator_only(resolved)
                    or _ancestor_of(resolved, entries)):
                hits.add(path)
    return sorted(hits)


def trust_policy_changes(changes, extra_trust_paths=()):
    """Paths in ``changes`` touching trust-rule or delegation paths (``supervision.TRUST_RULE_PATHS``
    with ``extra_trust_paths``, ``DELEGATION_PATHS`` and ``SUPERVISION_PATH``), symlinks included."""
    paths = [c['path'] for c in changes]
    hits = set(delegation_paths(paths)) | set(trust_rule_paths(paths, extra_trust_paths))
    entries = tuple(e.strip().strip('/') for e in (
        *DELEGATION_PATHS, SUPERVISION_PATH, *TRUST_RULE_PATHS, *extra_trust_paths) if e.strip())
    for change in changes:
        path = change['path']
        for target in change.get('links') or ():
            resolved = link_target(path, target)
            if (resolved is None
                    or delegation_paths([resolved])
                    or trust_rule_paths([resolved], extra_trust_paths)
                    or _ancestor_of(resolved, entries)):
                hits.add(path)
    return sorted(hits)


def security_finding_round(reviews):
    """The first round number in ``reviews`` carrying any finding with ``security: true``
    (blocking or non-blocking), or None."""
    rounds = []
    for r in reviews:
        if not isinstance(r, dict):
            continue
        findings = [*(r.get('blocking_findings') or ()), *(r.get('non_blocking_findings') or ())]
        if any(isinstance(f, dict) and f.get('security') is True for f in findings):
            rounds.append(r.get('round', 0))
    return min(rounds) if rounds else None


def trust_policy_review_round(reviews):
    """The first round number in ``reviews`` where a reviewer declared the trust policy touched
    (``review.trust_policy``), or None."""
    rounds = [r.get('round', 0) for r in reviews
              if isinstance(r, dict) and review_trust_policy(r)]
    return min(rounds) if rounds else None


def issue_grade(*, preflight=None, labels=(), labeled_events=(), admitters=(), default_level=1,
                quota=()):
    """Compute the grade of an issue at takeover (ADR 0010, sections 5.2, 5.3, 5.4, 5.5, D-G,
    D-H).

    Precedence:
    1. Incompatible admitted ``grade:*`` labels -> ``conflict`` (escalated as ``configuration``).
    2. Single admitted ``grade:*`` label overrides ``preflight``.
    3. ``preflight['grade']`` when present and valid, else ``normal`` (``default``).
    4. Section 5.3 exceptions available on the issue (``default_level >= 2``, ``preflight``
       ``security: true``, ``preflight`` ``trust_policy != 'none'``) enforce minimum ``normal``,
       overriding both preflight and label.
    5. ``quota``: the quota reasons of the groups whose weekly quota is low (``quota_reason``),
       recorded only on a ``normal`` issue without exceptions (``with_quota``); the implementer
       of such a group with a scale works it at ``small`` (``agent_grade``).
    """
    lbl_grade, lbl_name, lbl_by, conflict = label_grade(labels, labeled_events, admitters)
    if conflict:
        return GradeDecision(grade=DEFAULT_GRADE, source=SOURCE_DEFAULT, conflict=conflict)

    reasons = []
    if lbl_grade is not None:
        base_grade, source = lbl_grade, SOURCE_LABEL
        reasons.append({'kind': 'label', 'label': lbl_name, 'by': lbl_by, 'grade': lbl_grade})
    elif isinstance(preflight, dict) and valid_grade(preflight.get('grade')):
        base_grade, source = preflight['grade'], SOURCE_PREFLIGHT
        entry = {'kind': 'preflight', 'grade': base_grade}
        text = (preflight.get('grade_reason') or '').strip()[:MAX_REASON_CHARS]
        if text:
            entry['reason'] = text
        reasons.append(entry)
    else:
        base_grade, source = DEFAULT_GRADE, SOURCE_DEFAULT
        reasons.append({'kind': 'default', 'grade': DEFAULT_GRADE})

    exceptions = []
    if default_level >= 2:
        exceptions.append(EXC_REVIEW_LEVEL)
        reasons.append({'kind': 'exception', 'rule': EXC_REVIEW_LEVEL, 'level': default_level})
    if isinstance(preflight, dict) and preflight.get('security') is True:
        exceptions.append(EXC_SECURITY)
        reasons.append({'kind': 'exception', 'rule': EXC_SECURITY, 'where': 'preflight'})
    if isinstance(preflight, dict) and preflight.get('trust_policy', 'none') != 'none':
        exceptions.append(EXC_TRUST_POLICY)
        reasons.append({'kind': 'exception', 'rule': EXC_TRUST_POLICY, 'where': 'preflight',
                        'trust_policy': preflight['trust_policy']})

    effective = higher(base_grade, NORMAL) if exceptions else base_grade
    reasons = with_quota(effective, exceptions, reasons, quota)
    return GradeDecision(grade=effective, source=source, reasons=tuple(reasons),
                         exceptions=tuple(dict.fromkeys(exceptions)))


def pr_grade(*, changes, numstat=None, level=1, merge_policy=None, extra_trust_paths=(),
             reviews=(), preflight=None, labels=(), labeled_events=(), admitters=(),
             previous_grade=None, quota=()):
    """Compute the grade of a PR head (ADR 0010, sections 5.2, 5.3, 5.4, 5.5, D-F, D-G, D-H).

    Precedence:
    1. Incompatible admitted ``grade:*`` labels -> ``conflict`` (escalated as ``configuration``).
    2. Single admitted ``grade:*`` label overrides the diff grade.
    3. Otherwise the diff thresholds decide ``small`` / ``normal`` / ``large``.
    4. Section 5.3 exceptions enforce minimum ``normal``, overriding diff and label.
    5. Monotonicity: ``previous_grade`` (the highest grade already recorded on the PR) is a
       floor — the grade of a PR may rise between heads and never goes down.
    6. ``quota``: the quota reasons of the first decision of the PR (``recorded_quota``, or the
       readings of now at the first one), recorded only when the grade is ``normal`` and no
       exception holds (``with_quota``): the agents of those groups with a scale review and fix
       it at ``small`` (``agent_grade``). A ``large`` grade or an exception leaves them out.
    """
    lbl_grade, lbl_name, lbl_by, conflict = label_grade(labels, labeled_events, admitters)
    if conflict:
        return GradeDecision(grade=DEFAULT_GRADE, source=SOURCE_DEFAULT, conflict=conflict)

    metrics = diff_metrics(changes, numstat)
    from_diff = diff_grade(metrics)
    diff_entry = {'kind': 'diff', 'files': metrics['files'], 'lines': metrics['lines'],
                  'binary': metrics['binary'], 'grade': from_diff}

    if lbl_grade is not None:
        base_grade, source = lbl_grade, SOURCE_LABEL
        reasons = [{'kind': 'label', 'label': lbl_name, 'by': lbl_by, 'grade': lbl_grade},
                   diff_entry]
    else:
        base_grade, source = from_diff, SOURCE_DIFF
        reasons = [diff_entry]

    exceptions = []
    if level >= 2:
        exceptions.append(EXC_REVIEW_LEVEL)
        reasons.append({'kind': 'exception', 'rule': EXC_REVIEW_LEVEL, 'level': level})
    sec_round = security_finding_round(reviews)
    if sec_round is not None:
        exceptions.append(EXC_SECURITY)
        reasons.append({'kind': 'exception', 'rule': EXC_SECURITY, 'where': 'review',
                        'round': sec_round})
    if isinstance(preflight, dict) and preflight.get('security') is True:
        exceptions.append(EXC_SECURITY)
        reasons.append({'kind': 'exception', 'rule': EXC_SECURITY, 'where': 'preflight'})
    if merge_policy is not None:
        op_paths = operator_only_changes(merge_policy, changes)
        if op_paths:
            exceptions.append(EXC_OPERATOR_ONLY)
            reasons.append({'kind': 'exception', 'rule': EXC_OPERATOR_ONLY,
                            'paths': op_paths[:MAX_LISTED_PATHS], 'count': len(op_paths)})
    tp_paths = trust_policy_changes(changes, extra_trust_paths)
    if tp_paths:
        exceptions.append(EXC_TRUST_POLICY)
        reasons.append({'kind': 'exception', 'rule': EXC_TRUST_POLICY, 'where': 'paths',
                        'paths': tp_paths[:MAX_LISTED_PATHS], 'count': len(tp_paths)})
    if isinstance(preflight, dict) and preflight.get('trust_policy', 'none') != 'none':
        exceptions.append(EXC_TRUST_POLICY)
        reasons.append({'kind': 'exception', 'rule': EXC_TRUST_POLICY, 'where': 'preflight',
                        'trust_policy': preflight['trust_policy']})
    tp_round = trust_policy_review_round(reviews)
    if tp_round is not None:
        exceptions.append(EXC_TRUST_POLICY)
        reasons.append({'kind': 'exception', 'rule': EXC_TRUST_POLICY, 'where': 'review',
                        'round': tp_round})

    effective = higher(base_grade, NORMAL) if exceptions else base_grade
    if valid_grade(previous_grade) and RANK[previous_grade] > RANK[effective]:
        effective = previous_grade
        reasons.append({'kind': 'previous', 'grade': previous_grade})
    reasons = with_quota(effective, exceptions, reasons, quota)

    return GradeDecision(grade=effective, source=source, reasons=tuple(reasons),
                         exceptions=tuple(dict.fromkeys(exceptions)))


def receipt_grade(receipt):
    """Extract the valid grade record from ``receipt['reasons']``, or None."""
    if not isinstance(receipt, dict):
        return None
    for reason in reversed(receipt.get('reasons') or ()):
        if isinstance(reason, dict) and reason.get('kind') == 'grade':
            candidate = {'grade': reason.get('grade'), 'source': reason.get('source'),
                         'reasons': reason.get('reasons', [])}
            if valid_record(candidate):
                return candidate
    return None


def recorded_grade(records):
    """The highest grade recorded in any valid policy receipt or PR record (``fix``, ``sync``)
    among ``records``, or None."""
    found = []
    for record in records:
        if not isinstance(record, dict):
            continue
        rec = receipt_of(record)
        if rec is not None:
            entry = receipt_grade(rec)
            if entry is not None:
                found.append(entry['grade'])
        direct = record.get('grade')
        if valid_record(direct):
            found.append(direct['grade'])
    return max_grade(found)


def grade_reason(decision):
    """Build the ``receipt['reasons']`` entry for ``decision``."""
    return decision.as_receipt_reason()


# Human-readable rendering (i18n) ------------------------------------------
TEXTS = Catalog(
    en={
        'receipt_line': '- Work grade: **{grade}** (source `{source}`{details}).',
        'summary': '`{grade}` (source `{source}`{details})',
        'reason_label': 'label `{label}` by `{by}`',
        'reason_preflight': 'preflight `{grade}`',
        'reason_preflight_why': 'preflight `{grade}`: {reason}',
        'reason_diff': '{files} files, {lines} lines',
        'reason_diff_binary': '{files} files, {lines} lines, {binary} binary',
        'reason_diff_unknown': '{files} files',
        'reason_default': 'default `{grade}`',
        'reason_previous': 'previous grade `{grade}` kept',
        'reason_quota': ('quota of `{group}`: {left}% of the weekly window left, below '
                         '{threshold}%, reset at {resets_at} (read at {read_at}): `small` for its '
                         'agents with a scale'),
        'exc_review_level': 'minimum `normal`: review level {level}',
        'exc_security_preflight': 'minimum `normal`: security declared by preflight',
        'exc_security_review': 'minimum `normal`: security finding in round {round}',
        'exc_operator_only': 'minimum `normal`: operator-only paths ({paths}{more})',
        'exc_trust_paths': 'minimum `normal`: trust-policy paths ({paths}{more})',
        'exc_trust_preflight': ('minimum `normal`: trust policy declared by preflight '
                                '(`{trust_policy}`)'),
        'exc_trust_review': 'minimum `normal`: trust policy declared by reviewer in round {round}',
        'more': ' and {n} more',
        'conflict_issue': ('The issue has incompatible grade labels ({labels}): leave at most '
                           'one of `grade:small`, `grade:normal`, `grade:large`.'),
        'conflict_pr': ('The PR has incompatible grade labels ({labels}): leave at most one of '
                        '`grade:small`, `grade:normal`, `grade:large`.'),
    },
    it={
        'receipt_line': '- Grado del lavoro: **{grade}** (fonte `{source}`{details}).',
        'summary': '`{grade}` (fonte `{source}`{details})',
        'reason_label': 'label `{label}` di `{by}`',
        'reason_preflight': 'preflight `{grade}`',
        'reason_preflight_why': 'preflight `{grade}`: {reason}',
        'reason_diff': '{files} file, {lines} righe',
        'reason_diff_binary': '{files} file, {lines} righe, {binary} binari',
        'reason_diff_unknown': '{files} file',
        'reason_default': 'default `{grade}`',
        'reason_previous': 'grado precedente `{grade}` mantenuto',
        'reason_quota': ('quota di `{group}`: {left}% rimasto della finestra settimanale, sotto il '
                         '{threshold}%, ricarica alle {resets_at} (letta alle {read_at}): `small` '
                         'per i suoi agent con la scala'),
        'exc_review_level': 'minimo `normal`: livello di review {level}',
        'exc_security_preflight': 'minimo `normal`: sicurezza dichiarata dal preflight',
        'exc_security_review': 'minimo `normal`: finding di sicurezza nel round {round}',
        'exc_operator_only': 'minimo `normal`: percorsi riservati all\'operatore ({paths}{more})',
        'exc_trust_paths': 'minimo `normal`: percorsi della policy di fiducia ({paths}{more})',
        'exc_trust_preflight': ('minimo `normal`: policy di fiducia dichiarata dal preflight '
                                '(`{trust_policy}`)'),
        'exc_trust_review': ('minimo `normal`: policy di fiducia dichiarata dal reviewer nel '
                             'round {round}'),
        'more': ' e altri {n}',
        'conflict_issue': ('L\'issue ha label di grado incompatibili ({labels}): lasciarne al più '
                           'una fra `grade:small`, `grade:normal`, `grade:large`.'),
        'conflict_pr': ('La PR ha label di grado incompatibili ({labels}): lasciarne al più una '
                        'fra `grade:small`, `grade:normal`, `grade:large`.'),
    })


def _listed_paths(t, reason):
    paths = reason.get('paths') or []
    more = (reason.get('count') or len(paths)) - len(paths)
    return ', '.join(f'`{p}`' for p in paths[:5]), (t('more', n=more + max(0, len(paths) - 5))
                                                    if more + max(0, len(paths) - 5) > 0 else '')


def _number(value):
    """A percentage of a record as text, without useless decimals."""
    return f'{value:g}' if isinstance(value, (int, float)) and not isinstance(value, bool) else '?'


def _format_reasons(t, reasons):
    parts = []
    for r in reasons or ():
        if not isinstance(r, dict):
            continue
        kind = r.get('kind')
        if kind == 'label':
            parts.append(t('reason_label', label=r.get('label'), by=r.get('by')))
        elif kind == 'preflight':
            text = (r.get('reason') or '').strip()
            parts.append(t('reason_preflight_why', grade=r.get('grade'), reason=text) if text
                         else t('reason_preflight', grade=r.get('grade')))
        elif kind == 'diff':
            if r.get('lines') is None:
                parts.append(t('reason_diff_unknown', files=r.get('files', 0)))
            elif r.get('binary'):
                parts.append(t('reason_diff_binary', files=r.get('files', 0),
                               lines=r.get('lines', 0), binary=r.get('binary')))
            else:
                parts.append(t('reason_diff', files=r.get('files', 0), lines=r.get('lines', 0)))
        elif kind == 'default':
            parts.append(t('reason_default', grade=r.get('grade')))
        elif kind == 'previous':
            parts.append(t('reason_previous', grade=r.get('grade')))
        elif kind == KIND_QUOTA:
            parts.append(t('reason_quota', group=r.get('group'),
                           left=_number(r.get('left_percent')),
                           threshold=_number(r.get('threshold')), resets_at=r.get('resets_at'),
                           read_at=r.get('read_at')))
        elif kind == 'exception':
            rule = r.get('rule')
            if rule == EXC_REVIEW_LEVEL:
                parts.append(t('exc_review_level', level=r.get('level')))
            elif rule == EXC_SECURITY:
                if r.get('where') == 'review':
                    parts.append(t('exc_security_review', round=r.get('round')))
                else:
                    parts.append(t('exc_security_preflight'))
            elif rule == EXC_OPERATOR_ONLY:
                paths, more = _listed_paths(t, r)
                parts.append(t('exc_operator_only', paths=paths, more=more))
            elif rule == EXC_TRUST_POLICY:
                where = r.get('where')
                if where == 'paths':
                    paths, more = _listed_paths(t, r)
                    parts.append(t('exc_trust_paths', paths=paths, more=more))
                elif where == 'review':
                    parts.append(t('exc_trust_review', round=r.get('round')))
                else:
                    parts.append(t('exc_trust_preflight', trust_policy=r.get('trust_policy')))
    return ('; ' + '; '.join(parts)) if parts else ''


def describe_record(record, language=ENGLISH):
    """Readable summary of a grade record (``GradeDecision.to_record``) in ``language``."""
    t = TEXTS.texts(language)
    return t('summary', grade=record.get('grade'), source=record.get('source'),
             details=_format_reasons(t, record.get('reasons')))


def describe_receipt_grade(reason, language=ENGLISH):
    """Markdown bullet line for a ``kind: 'grade'`` entry in ``policy.describe``."""
    t = TEXTS.texts(language)
    return t('receipt_line', grade=reason.get('grade'), source=reason.get('source'),
             details=_format_reasons(t, reason.get('reasons')))


def conflict_text(labels, *, pr=False, language=ENGLISH):
    """Escalation text for incompatible ``grade:*`` labels (class ``configuration``)."""
    t = TEXTS.texts(language)
    listed = ', '.join(f'`{name}`' for name in labels)
    return t('conflict_pr' if pr else 'conflict_issue', labels=listed)
