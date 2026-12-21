"""Turns a reviewer's structured output into a consistent review record, and tracks findings.

The reviewer proposes a verdict; devloop enforces the rules that make the
verdict machine-actionable:

* ``approve`` only with no blocking finding and none of its own earlier findings left
  unresolved (another owner's open finding is the dispatcher's to check);
* ``request_changes`` only with at least one open finding to fix;
* every blocking finding of earlier rounds is accounted for, and one the
  reviewer does not assess stays open;
* the acceptance map of the PR (#134, :mod:`.acceptance`): a criterion ``not_covered`` without a
  reason, a missing map while the issue has criteria, or a map that does not list every criterion
  is a blocking finding of the review, whatever verdict the reviewer proposes;
* a ``needs_operator`` says why (#434, ``operator_reason``): ``trust_policy`` when the PR touches
  the trust policy, ``decision`` for anything else, and a record without the field is a
  ``decision``. Only a ``decision`` stops the loop at once (``flow_verdict``): a ``trust_policy``
  goes on as a request for changes while blocking findings of its own stay open, and otherwise
  as an approval whose merge is the operator's, unless the same reviewer later approves the
  latest round as the operator decided on 2026-11-19 (#461, ``trust_policy_parts``);
* a blocking finding states its ``evidence`` (#481): the scenario that shows it, or the code and
  the rule it violates, with the quotation. One the reviewer leaves without evidence is recorded
  as non-blocking (``without_evidence``) and does not send the PR to the fix, unless it is one of
  security, which stays blocking: in doubt, devloop fails closed. A ``request_changes`` left with
  nothing to fix by that alone becomes ``unproven``, a neutral verdict: it does not send the PR
  to the fix, but it is no approval, neither for the quorum nor for clearing a ``trust_policy``;
* a blocking finding of the rules of a group of conditional instructions active on the PR
  (#1076) names its file and line and cites a rule that a document of the group marks as
  verifiable; otherwise it is recorded as non-blocking (``ungrounded_rule``), as one without
  evidence is, also when it is of security.

Every blocking finding has an owner and an identity, ``round/reviewer/ID`` (``2/codex/R2-1``),
recorded in the marker. Only its owner closes it, in a later review. A finding of the reviewer
``ci`` is closed by the dispatcher when CI passes on the current head, and the operator can close
any finding with an explicit command: both are dispatcher records (``finding`` markers). Another
reviewer's assessment never closes a finding. A finding of the integrity check of the diff
(#820, owner ``integrity``, ``integrity_review``) is closed by the dispatcher too: ``resolved``
when a later head no longer has it, ``withdrawn`` when a reviewer's assessment or the
supervisor's command cites the source that wants it, and devloop finds the citation.

The findings-only reviewer (ADR 0005, D8, integration of 2026-11-19, #416) is the exception:
its record carries ``role`` ``FINDINGS_ONLY``, and its verdict acts only through its blocking
findings (``flow_verdict``), which send the PR to the fix as any other's. Its approval approves
nothing, and it never asks for the operator. Its findings are closed by the reviewers of the
quorum, not by it: in a later round where every reviewer the round's receipt requires marks one
``resolved`` or ``withdrawn`` (``finding_state``); while a reviewer of the quorum keeps one
``unresolved`` its approval becomes a request for changes, as for a finding of its own.
"""

import json
import re

from .acceptance import acceptance_findings
from .conditional import group_of, grounded
from .i18n import ENGLISH, Catalog
from .integrity import TEXTS as INTEGRITY_TEXTS
from .integrity import finding_of as integrity_finding
from .integrity import parse_citation
from .policy import receipt_of
from .schema import load_schema, validate, with_defaults

# The texts devloop writes in a new review record (#632): the notes on what it corrected, the
# defaults of what the reviewer left out, and the review of a CI failure, in the project's
# ``language`` (``i18n``) when the record is made. A record already published keeps them as
# written: devloop never reads them back.
TEXTS = Catalog(
    en={
        'derived': ('devloop added {count} blocking findings from the coverage map of the '
                    'acceptance criteria.'),
        'unproven': ('devloop recorded as non-blocking {count} findings that the reviewer gave '
                     'as blocking without evidence ({ids}): they do not send the PR to the fix.'),
        'ungrounded': ('devloop recorded as non-blocking {count} findings of the rules of a '
                       'group of conditional instructions that the reviewer gave as blocking '
                       'without a file and a line, or without citing a rule that a document of '
                       'the group marks as verifiable ({ids}): they do not send the PR to the '
                       'fix.'),
        'not_assessed': 'Not assessed by the reviewer.',
        'missing_previous': ('The reviewer did not assess every previous finding: the missing '
                             'ones stay open.'),
        'to_trust': ('Verdict corrected from {verdict} to needs_operator: the reviewer states '
                     'that the PR touches the trust policy.'),
        'to_changes': ('Verdict corrected from approve to request_changes: blocking findings '
                       'stay open.'),
        'to_unproven': ('Verdict corrected from request_changes to unproven: no blocking finding '
                        'has evidence. It does not send the PR to the fix, but it is not an '
                        'approval: it does not count for the quorum.'),
        'to_unproven_rule': ('Verdict corrected from request_changes to unproven: no blocking '
                             'finding is left once those without evidence, and those of a group '
                             'without a verifiable rule cited, are recorded as non-blocking. It '
                             'does not send the PR to the fix, but it is not an approval: it '
                             'does not count for the quorum.'),
        'no_findings_reason': 'The reviewer asked for changes without naming blocking findings.',
        'inconsistent': 'Inconsistent verdict: request_changes without blocking findings.',
        'no_trust_parts': 'The reviewer did not name the parts of the trust policy touched.',
        'no_decision': 'The reviewer did not name the decision required.',
        'no_merge_reserved_reason': ('The reviewer declared the merge reserved to the operator '
                                     'without stating the source.'),
        'foreign': ('The findings of other owners that the reviewer considers closed stay open '
                    '({keys}): only who opened them, the CI or the operator closes them.'),
        'findings_only': ('Findings-only review: the verdict counts neither for the quorum nor '
                          'as a round of its own; the blocking findings go to the fix and the '
                          'reviewers of the quorum close them.'),
        # The review of a CI failure (``ci_failure_review``).
        'ci_title': 'CI failed: {names}',
        'ci_no_log': 'Log not available.',
        # The detail of a CI finding (#873, ``ci_failure_detail``, ``ActionsMixin._failed_log``).
        'ci_job_lines': 'Job `{job}`, the lines of its failed step:',
        'ci_job_no_lines': 'Job `{job}`: the log of its failed step has no lines.',
        'ci_job_unreadable': 'Job `{job}`: the log of its failed step cannot be read: {reason}',
        'ci_jobs_more': 'Other failed jobs, not shown: {jobs}.',
        'ci_run_unreadable': 'The log of run {run} cannot be read: {reason}',
        'ci_fix': 'Fix the cause of the failure and make the CI pass.',
        'ci_summary': ('The CI is not green ({names}). The review of the code resumes after the '
                       'fix.'),
        'ci_not_assessed': 'Not assessed: CI failed.',
        # The notes of a CI failure (``ActionsMixin._do_ci_failed``).
        'ci_voided': ('The review of round {round} approved this same commit: the failure of '
                      'the CI voids the approval and joins its round, without opening a new one; '
                      'the verdict of the round becomes `request_changes` and the fix answers '
                      'the findings of the CI.'),
        'ci_joined': ('The review of round {round} asked for changes on this same commit: the '
                      'failure of the CI joins its round, without opening a new one, and a '
                      'single fix answers every finding.'),
        'ci_rerun': ('The failed jobs of this commit had already been run again once, because no '
                     'failed module was pertinent to the PR (run {runs}; modules: {modules}). '
                     'The new run failed too: {outcome}'),
        'ci_no_modules': 'none',
        'ci_rerun_joined': 'this failure joins the round.',
        'ci_rerun_round': 'this failure counts as a round.',
        'state_no_reviewer': 'round {round} does not record the reviewer',
        'state_no_origin': ('round {round} leaves open the finding `{id}`, whose round of origin '
                            'is not known'),
    },
    it={
        'derived': ('devloop ha aggiunto {count} finding bloccanti dalla mappa di copertura dei '
                    'criteri di accettazione.'),
        'unproven': ('devloop ha registrato come non bloccanti {count} finding che il reviewer '
                     'indicava come bloccanti senza evidenza ({ids}): non mandano la PR in '
                     'correzione.'),
        'ungrounded': ('devloop ha registrato come non bloccanti {count} finding sulle regole di '
                       'un gruppo di istruzioni condizionali che il reviewer indicava come '
                       'bloccanti senza file e riga, o senza citare una regola che un documento '
                       'del gruppo marca come verificabile ({ids}): non mandano la PR in '
                       'correzione.'),
        'not_assessed': 'Non valutato dal reviewer.',
        'missing_previous': ('Il reviewer non ha valutato tutti i finding precedenti: quelli '
                             'mancanti restano aperti.'),
        'to_trust': ('Verdetto corretto da {verdict} a needs_operator: il reviewer indica che '
                     'la PR tocca la policy di fiducia.'),
        'to_changes': ('Verdetto corretto da approve a request_changes: restano finding '
                       'bloccanti aperti.'),
        'to_unproven': ('Verdetto corretto da request_changes a unproven: nessun finding '
                        'bloccante ha un\'evidenza. Non manda la PR in correzione, ma non è '
                        'un\'approvazione: non conta per il quorum.'),
        'to_unproven_rule': ('Verdetto corretto da request_changes a unproven: non resta nessun '
                             'finding bloccante una volta registrati come non bloccanti quelli '
                             'senza evidenza e quelli di un gruppo senza una regola verificabile '
                             'citata. Non manda la PR in correzione, ma non è un\'approvazione: '
                             'non conta per il quorum.'),
        'no_findings_reason': ('Il reviewer ha chiesto modifiche senza indicare finding '
                               'bloccanti.'),
        'inconsistent': 'Verdetto incoerente: request_changes senza finding bloccanti.',
        'no_trust_parts': 'Il reviewer non ha indicato le parti della policy di fiducia toccate.',
        'no_decision': 'Il reviewer non ha indicato la decisione richiesta.',
        'no_merge_reserved_reason': ('Il reviewer ha dichiarato il merge riservato all\'operatore '
                                     'senza indicarne la fonte.'),
        'foreign': ('Restano aperti i finding di altri proprietari che il reviewer considera '
                    'chiusi ({keys}): li chiude solo chi li ha aperti, la CI o l\'operatore.'),
        'findings_only': ('Review di soli finding: il verdetto non conta per il quorum né come '
                          'round a sé; i finding bloccanti vanno in correzione e li chiudono i '
                          'reviewer del quorum.'),
        'ci_title': 'CI fallita: {names}',
        'ci_no_log': 'Log non disponibile.',
        'ci_job_lines': 'Job `{job}`, le righe del passo fallito:',
        'ci_job_no_lines': 'Job `{job}`: il log del passo fallito non ha righe.',
        'ci_job_unreadable': 'Job `{job}`: il log del passo fallito non si legge: {reason}',
        'ci_jobs_more': 'Altri job falliti, non riportati: {jobs}.',
        'ci_run_unreadable': 'Il log del run {run} non si legge: {reason}',
        'ci_fix': 'Correggere la causa del fallimento e far passare la CI.',
        'ci_summary': ('La CI non è verde ({names}). La review del codice riprende dopo la '
                       'correzione.'),
        'ci_not_assessed': 'Non valutato: CI fallita.',
        'ci_voided': ('La review del round {round} ha approvato questo stesso commit: il '
                      'fallimento della CI fa decadere l\'approvazione ed entra nel suo round, '
                      'non ne apre uno nuovo; il verdetto del round diventa `request_changes` e '
                      'la correzione risponde ai finding della CI.'),
        'ci_joined': ('La review del round {round} ha chiesto modifiche su questo stesso '
                      'commit: il fallimento della CI entra nel suo round, non ne apre uno '
                      'nuovo, e una sola correzione risponde a tutti i finding.'),
        'ci_rerun': ('I job falliti di questo commit erano già stati rilanciati una volta, '
                     'perché nessun modulo fallito era pertinente alla PR (run {runs}; moduli: '
                     '{modules}). Anche il rilancio è fallito: {outcome}'),
        'ci_no_modules': 'nessuno',
        'ci_rerun_joined': 'questo fallimento entra nel round.',
        'ci_rerun_round': 'questo fallimento conta come round.',
        'state_no_reviewer': 'il round {round} non registra il reviewer',
        'state_no_origin': ('il round {round} lascia aperto il finding `{id}`, di cui non risulta '
                            'il round di origine'),
    })

# The verdicts a reviewer gives: those of the schema.
VERDICTS = ('approve', 'request_changes', 'needs_operator')
# The neutral verdict of #481, which only devloop records: a ``request_changes`` whose blocking
# findings devloop all demoted for lack of evidence. It sends the PR neither to the fix nor to
# the operator, and it approves nothing: the quorum and ``_trust_cleared`` need an explicit
# ``approve``. A reviewer cannot give it: the schema does not list it.
UNPROVEN = 'unproven'
# Why a reviewer asks for the operator (#434): the PR touches the trust policy, or anything else
# needs the operator's decision. ``''`` with the other verdicts.
TRUST_POLICY = 'trust_policy'
DECISION = 'decision'
# The name of ``needs_operator`` before #248: records published with it are still read, as
# ``needs_operator`` (``current_verdict``).
LEGACY_VERDICT = 'needs_human'
CI = 'ci'
# The owner of the findings of the deterministic integrity check of the diff (#820): the
# dispatcher writes them before the review, and closes them, ``resolved`` when a later head no
# longer has them, ``withdrawn`` when a reviewer or the supervisor cites the source that wants
# them. Only those closures, and the operator's, close one: never the coordinator's.
INTEGRITY = 'integrity'
OPERATOR = 'operator'
# The coordinator's closure of a finding on an ``open_findings`` escalation (#606): like the
# operator's, it closed a finding of any owner. The dispatcher no longer writes one since #965
# (ADR 0013, point 1: the closure is the operator's); those it recorded before still count, as
# history, so that a finding they closed does not open again.
COORDINATOR = 'coordinator'
AUTHORITIES = (OPERATOR, COORDINATOR)
CLOSING = ('resolved', 'withdrawn')
KEY = re.compile(r'[1-9][0-9]*/[A-Za-z0-9_.-]+/R[1-9][0-9]*-[1-9][0-9]*')
FINDING_COMMAND = '/devloop finding'
_COMMAND = re.compile(r'/devloop finding\s+(\S+)\s+(\S+)\s+(\S.*)')
# The ``role`` of the record of a findings-only review (ADR 0005, D8, #416); the records of the
# reviewers of the quorum have none.
FINDINGS_ONLY = 'findings'


def current_verdict(verdict):
    """``verdict`` under its current name: ``LEGACY_VERDICT``, from a record published before
    #248, is ``needs_operator``."""
    return 'needs_operator' if verdict == LEGACY_VERDICT else verdict


def findings_only(review):
    """Whether ``review`` is the record of a findings-only review (#416)."""
    return review.get('source') == 'agent' and review.get('role') == FINDINGS_ONLY


def trust_policy(review):
    """Whether ``review`` asks for the operator because the PR touches the trust policy
    (#434). A ``needs_operator`` without ``operator_reason``, recorded before #434, is a
    ``decision``. A findings-only review (#416) never does: the trust policy is for the
    reviewers of the quorum to recognize."""
    return (current_verdict(review.get('verdict')) == 'needs_operator'
            and review.get('operator_reason') == TRUST_POLICY and not findings_only(review))


def merge_reserved(review):
    """Whether ``review`` declares an explicit operator merge reservation (#1112), independent
    of the technical diff verdict. A findings-only review (#416) never does."""
    return (review.get('source') == 'agent' and review.get('merge_reserved') is True
            and not findings_only(review))


def own_open_findings(review):
    """The blocking findings of its own that ``review`` leaves open: those it opens, and those
    of its reviewer from earlier rounds it marks ``unresolved``. Another owner's finding is not
    its to close (#111), so it does not count; a findings-only finding (#416) counts for a
    reviewer of the quorum, which closes it, and not for the findings-only reviewer."""
    owner = review.get('reviewer')
    quorum = not findings_only(review)
    earlier = [p for p in review['previous_findings'] if p['status'] == 'unresolved'
               and (quorum and (p.get('findings_only') is True or p.get('excluded') is True)
                    or not p.get('findings_only') and str(p.get('key', '')).split('/')[1:2]
                    == [owner])]
    return list(review['blocking_findings']) + earlier


def flow_verdict(review):
    """The verdict of ``review`` as devloop acts on it (#434). A ``needs_operator`` for the
    trust policy does not stop the loop: ``request_changes`` while blocking findings of its
    own stay open, otherwise ``approve``, whose merge stays the operator's
    (``trust_policy_parts``). Every other verdict is itself, under its current name: a
    ``needs_operator`` for a decision, or without a reason, stops the loop at once.

    A findings-only review (#416) acts only through its findings: ``request_changes`` when it
    opens blocking ones, otherwise ``approve``, which only leaves the round to the reviewers of
    the quorum: their approvals alone reach it (``_approvals_match``)."""
    if findings_only(review):
        return 'request_changes' if review['blocking_findings'] else 'approve'
    if trust_policy(review):
        return 'request_changes' if own_open_findings(review) else 'approve'
    return current_verdict(review['verdict'])


def finding_key(round_no, owner, finding_id):
    return f'{round_no}/{owner}/{finding_id}'


def owner_of(review):
    """The owner of a review's findings: ``ci`` for a CI round, ``integrity`` for a round of
    the integrity check (#820), else the recorded reviewer."""
    source = review.get('source')
    return CI if source == 'ci' else INTEGRITY if source == INTEGRITY else review.get('reviewer')


def _with_ids(findings, round_no, start):
    return [dict(f, id=f'R{round_no}-{start + i}') for i, f in enumerate(findings)]


def proven(finding):
    """Whether a blocking finding of a reviewer stays blocking (#481): it states its
    ``evidence``, or it is one of security, which stays blocking even without one."""
    evidence = finding.get('evidence')
    return finding.get('security') is True or (isinstance(evidence, str) and bool(evidence.strip()))


def _ungrounded(finding, groups):
    """Whether ``finding``, a blocking finding of a reviewer with its evidence, is one of the
    rules of a group of ``groups`` (``normalize_review``, #1076) that does not hold as blocking:
    its title names the group (``group_of``) and ``grounded`` fails. Also one of security: the
    operator's decision on #1076 makes a violation of the rules of a group blocking only with
    the rule verifiable and cited; a defect of security goes under the other items, whose rules
    are those of before (#481)."""
    if not groups:
        return False
    name = group_of(finding.get('title'), groups)
    return name is not None and not grounded(finding, groups[name],
                                             parse_citation(finding.get('evidence')))


def _keys(review):
    """How many of a record's findings carry a key, and how many there are. Records written
    since #110 carry one on every finding; older ones carry none."""
    items = review['blocking_findings'] + review['previous_findings']
    return sum('key' in f for f in items), len(items)


class FindingState:
    """``open``: blocking findings still open, oldest first, each with its ``key`` and
    ``owner``. ``known``: the key of every finding ever opened. ``problems``: why the owner of
    some finding cannot be reconstructed. ``quorum_closed``: the findings-only findings (#416)
    the quorum closed, by key: ``{status, by, round}``, ``by`` the reviewers of the quorum."""

    def __init__(self, open_, known, problems, quorum_closed=None):
        self.open = open_
        self.known = known
        self.problems = problems
        self.quorum_closed = quorum_closed or {}


def excluded_owners(receipt, findings):
    """The owners of ``findings`` (open) that the set of reviewers chosen for the PR (ADR 0012,
    P12-3, the ``choice`` of the round's ``receipt``) leaves out: reviewers outside it and outside
    the round's quorum, never the CI. Their open findings stay open, and the quorum of the round
    closes them as it closes those of the findings-only reviewer (D10 (a)). Empty without a
    chosen set."""
    choice = (receipt or {}).get('choice')
    keys = choice.get('keys') if isinstance(choice, dict) else None
    if not isinstance(keys, list):
        return set()
    return {f['owner'] for f in findings
            if f['owner'] not in (CI, INTEGRITY) and f['owner'] not in keys
            and f['owner'] not in receipt['reviewers']}


def _quorum_closures(records, open_):
    """The findings of ``open_`` that the quorum of round ``records`` closes, as ``{key:
    {status, by, round}}``: those of the findings-only reviewer (#416), and those of a reviewer
    the set chosen for the PR left out of the round (ADR 0012, P12-3, D10 (a):
    ``excluded_owners``), when every reviewer the receipt of the round's first agent record
    requires, or without a receipt every reviewer of the round other than a findings-only one,
    assessed it ``resolved`` or ``withdrawn``. A findings-only review, the CI and another
    reviewer outside the quorum do not count."""
    agents = [r for r in records if r.get('source') == 'agent']
    receipt = receipt_of(agents[0]) if agents else None
    quorum = (list(receipt['reviewers']) if receipt is not None
              else [owner_of(r) for r in agents if not findings_only(r)])
    if not quorum:
        return {}
    excluded = excluded_owners(receipt, open_.values()) if receipt is not None else set()
    statuses = {}
    for record in agents:
        owner = owner_of(record)
        if owner not in quorum or findings_only(record):
            continue
        for p in record['previous_findings']:
            statuses.setdefault(p.get('key'), {}).setdefault(owner, p.get('status'))
    closed = {}
    for key, given in statuses.items():
        finding = open_.get(key)
        if (finding is None
                or not (finding.get('findings_only') or finding['owner'] in excluded)
                or any(given.get(who) not in CLOSING for who in quorum)):
            continue
        status = 'resolved' if 'resolved' in given.values() else 'withdrawn'
        closed[key] = {'status': status, 'by': ', '.join(quorum),
                       'round': records[0]['round']}
    return closed


def finding_state(reviews, closures=(), language=ENGLISH):
    """The findings left open by ``reviews`` (sorted by round) and ``closures`` (the entries of
    the dispatcher's ``finding`` records); its ``problems`` in ``language`` (#635).

    A keyed review closes only the findings it owns, then opens its own. An older record without
    keys is read as before (migration): the open set becomes the earlier findings it marks
    unresolved plus its own, each attributed to the reviewer recorded in the round that opened
    it; a finding whose round is unknown cannot be attributed. Migration covers only the
    historical prefix: once a record carries keys, a later record without them (or with keys on
    only some findings) closes nothing and only opens its own findings. A closure is final: by
    ``ci`` it closes only a CI finding, by ``integrity`` only an integrity finding (#820), by
    ``operator`` any finding, by ``coordinator`` (#606, recorded before #965) any but an
    integrity finding (``closes``).

    A finding a findings-only review opens (#416) is closed neither by that reviewer nor by any
    single other one: only by the quorum of a later round, once that round's records are all
    read (``_quorum_closures``). So is a finding of a reviewer that the set chosen for the PR
    left out of that round (ADR 0012, P12-3, D10 (a)); its owner still closes it if it reviews
    again.
    """
    t = TEXTS.texts(language)
    open_, seen, known, problems = {}, {}, set(), []
    keyed_seen = False
    quorum_closed, round_records = {}, []

    def close_round():
        for key, closure in _quorum_closures(round_records, open_).items():
            del open_[key]
            quorum_closed[key] = closure
    for review in reviews:
        if round_records and review['round'] != round_records[0]['round']:
            close_round()
            round_records = []
        round_records.append(review)
        owner, round_no = owner_of(review), review['round']
        if not isinstance(owner, str) or not owner:
            problems.append(t('state_no_reviewer', round=round_no))
            continue
        with_key, total = _keys(review)
        if with_key == total:
            for p in review['previous_findings']:
                earlier = open_.get(p['key'])
                # A findings-only finding is the quorum's to close (#416), never its owner's.
                if (p['status'] in CLOSING and earlier is not None and earlier['owner'] == owner
                        and not earlier.get('findings_only')):
                    del open_[p['key']]
            own = review['blocking_findings']
        elif with_key or keyed_seen:
            # Not a historical record: its assessments close nothing.
            own = [dict(f, key=f.get('key') or finding_key(round_no, owner, f['id']))
                   for f in review['blocking_findings']]
        else:
            carried = {}
            for p in review['previous_findings']:
                if p.get('status') != 'unresolved':
                    continue
                earlier = seen.get(p.get('id'))
                if earlier is None:
                    problems.append(t('state_no_origin', round=round_no, id=p.get('id')))
                    continue
                carried[earlier['key']] = earlier
            open_ = carried
            own = [dict(f, key=finding_key(round_no, owner, f['id']))
                   for f in review['blocking_findings']]
        keyed_seen = keyed_seen or with_key > 0
        for f in own:
            f = dict(f, owner=owner, **({'findings_only': True} if findings_only(review) else {}))
            open_[f['key']] = f
            seen.setdefault(f['id'], f)
            known.add(f['key'])
    if round_records:
        close_round()
    for closure in closures:
        f = open_.get(closure['key'])
        if f is not None and closes(closure, f['owner']):
            del open_[closure['key']]
    return FindingState(list(open_.values()), known, problems, quorum_closed)


def closes(closure, owner):
    """Whether ``closure``, an entry of a dispatcher's ``finding`` record, closes a finding of
    ``owner``: the operator's closes any; the coordinator's, recorded before #965, any but an
    integrity finding (#820); one by ``integrity`` only an integrity finding; a CI finding is
    closed by any."""
    by = closure.get('by')
    if owner == INTEGRITY:
        return by in (OPERATOR, INTEGRITY)
    return by in AUTHORITIES or owner == CI


def open_findings(reviews, closures=()):
    """Blocking findings still open, oldest first (see :func:`finding_state`)."""
    return finding_state(reviews, closures).open


def only_ci(findings):
    """Whether the blocking ``findings`` (``open_findings``) are all of the CI, and there is at
    least one (#1088): only a new commit or a new run of the CI can close them."""
    return bool(findings) and all(f['owner'] == CI for f in findings)


def normalize_review(raw, *, previous_open, round_no, max_rounds, head_sha, ci, reviewer,
                     criteria=(), acceptance_map=None, role=None, excluded=(),
                     language=ENGLISH, groups=None):
    """Validate ``raw`` against the review schema and return a review record.

    ``previous_open`` comes from :func:`open_findings`. The reviewer may name a finding by its
    key or, when unambiguous, by its ID. Its assessment of a finding it does not own is
    recorded, but does not close it.

    ``criteria`` are the acceptance criteria of the issue and ``acceptance_map`` the latest map of
    the PR (None: none recorded). The findings ``acceptance_findings`` derives from them join
    the reviewer's blocking findings, so an ``approve`` with one of them is corrected.

    ``operator_reason`` (#434) is recorded with a ``needs_operator`` only: ``trust_policy`` or
    ``decision``, the latter also when the reviewer gives none. A ``trust_policy`` with another
    verdict turns it into ``needs_operator``: the merge of a PR that touches the trust policy is
    the operator's whatever the verdict.

    A blocking finding of the reviewer without ``evidence`` (#481), and not of security, is
    recorded among the non-blocking ones with ``without_evidence``, and the note says so. A
    ``request_changes`` left with nothing to fix by that alone becomes ``UNPROVEN``: the
    finding does not send the PR to the fix, and the reviewer, who never approved, gives no
    approval either.

    ``groups``: the verifiable rules of the groups of conditional instructions active on the PR
    (#1076), ``{name: {path: [rule, ...]}}`` as ``conditional.verifiable_rules`` reads them in
    the documents of each group on the base branch. A blocking finding of the reviewer whose
    title names one of them (``conditional.GROUP_TITLE``), even one of security, stays blocking
    only when it names its file and line and its ``evidence`` cites one of those rules
    (``conditional.grounded``); otherwise it is recorded among the non-blocking ones with
    ``ungrounded_rule``, the note says so, and a ``request_changes`` left with nothing to fix
    becomes ``UNPROVEN``, as for one without evidence.

    ``role`` ``FINDINGS_ONLY`` (#416) records a findings-only review: its verdict acts only
    through its findings (``flow_verdict``). For a reviewer of the quorum, a findings-only
    finding it leaves ``unresolved`` counts as one of its own: it cannot approve. So does a
    finding of one of ``excluded``, the reviewers the set chosen for the PR left out of the
    round (ADR 0012, P12-3, ``excluded_owners``), which the quorum closes.

    ``language``: the project's (#632), of the notes devloop writes in the record and of the
    defaults of what the reviewer left out (``TEXTS``); the reviewer's own texts are kept.
    """
    t = TEXTS.texts(language)
    # An output without ``operator_reason`` (#434) is read as before: a ``decision``.
    raw = with_defaults('review', raw)
    validate(raw, load_schema('review'))
    notes = []
    derived = acceptance_findings(criteria, acceptance_map, language=language)
    if derived:
        notes.append(t('derived', count=len(derived)))
    unproven = [dict(f, without_evidence=True) for f in raw['blocking_findings'] if not proven(f)]
    proved = [f for f in raw['blocking_findings'] if proven(f)]
    ungrounded = [dict(f, ungrounded_rule=True) for f in proved if _ungrounded(f, groups)]
    blocking = [dict(f, key=finding_key(round_no, reviewer, f['id']))
                for f in _with_ids([f for f in proved if not _ungrounded(f, groups)] + derived,
                                   round_no, 1)]
    non_blocking = _with_ids(unproven + ungrounded + raw['non_blocking_findings'], round_no,
                             len(blocking) + 1)
    if unproven:
        notes.append(t('unproven', count=len(unproven),
                       ids=', '.join(f['id'] for f in non_blocking[:len(unproven)])))
    if ungrounded:
        notes.append(t('ungrounded', count=len(ungrounded), ids=', '.join(
            f['id'] for f in non_blocking[len(unproven):len(unproven) + len(ungrounded)])))
    ids = [f['id'] for f in previous_open]
    by_ref = {f['id']: f for f in previous_open if ids.count(f['id']) == 1}
    by_ref.update({f['key']: f for f in previous_open})
    assessed = {}
    for p in raw['previous_findings']:
        target = by_ref.get(p['id'])
        if target is not None:
            assessed.setdefault(target['key'], p)
    previous = []
    for finding in previous_open:
        p = assessed.get(finding['key'])
        previous.append({'id': finding['id'], 'key': finding['key'],
                         'status': p['status'] if p else 'unresolved',
                         'note': p['note'] if p else t('not_assessed'),
                         # The quorum closes it (#416): ``own_open_findings`` reads this.
                         **({'findings_only': True} if finding.get('findings_only') else {}),
                         # So it does for a reviewer left out of the round (ADR 0012, D10).
                         **({'excluded': True} if finding['owner'] in excluded
                            and not finding.get('findings_only') else {})})
    if len(assessed) < len(previous_open):
        notes.append(t('missing_previous'))
    unresolved = [p for p in previous if p['status'] == 'unresolved']
    # Another owner's open finding alone does not turn an approval into a request for changes
    # (#111): the dispatcher checks every finding before promoting or fixing.
    # A findings-only finding (#416) is the quorum's to close: for a reviewer of the quorum it
    # counts as its own, and for the findings-only reviewer, which closes none, it does not.
    quorum = role != FINDINGS_ONLY
    own_unresolved = [p for p, f in zip(previous, previous_open)
                      if p['status'] == 'unresolved' and quorum
                      and (f['owner'] == reviewer or f.get('findings_only')
                           or f['owner'] in excluded)]
    foreign = [p['key'] for p, f in zip(previous, previous_open)
               if p['status'] in CLOSING and f['owner'] != reviewer
               and not (quorum and (f.get('findings_only') or f['owner'] in excluded))]

    verdict = raw['verdict']
    human_reason = raw['human_reason']
    reason = raw['operator_reason']
    if reason == TRUST_POLICY and verdict != 'needs_operator':
        notes.append(t('to_trust', verdict=verdict))
        verdict = 'needs_operator'
    if verdict == 'approve' and (blocking or own_unresolved):
        verdict = 'request_changes'
        notes.append(t('to_changes'))
    # Another owner's open finding is not the reviewer's to fix (#111): it does not keep the
    # request for changes alive once its own blocking findings were demoted.
    elif (verdict == 'request_changes' and (unproven or ungrounded)
          and not (blocking or own_unresolved)):
        verdict = UNPROVEN
        notes.append(t('to_unproven_rule' if ungrounded else 'to_unproven'))
    elif verdict == 'request_changes' and not (blocking or unresolved):
        verdict = 'needs_operator'
        human_reason = human_reason or t('no_findings_reason')
        notes.append(t('inconsistent'))
    elif verdict == 'needs_operator' and not human_reason.strip():
        human_reason = t('no_trust_parts' if reason == TRUST_POLICY else 'no_decision')
    if foreign:
        notes.append(t('foreign', keys=', '.join(foreign)))

    record = {
        'source': 'agent', 'reviewer': reviewer, 'verdict': verdict,
        'summary': raw['summary'], 'human_reason': human_reason,
        'blocking_findings': blocking, 'non_blocking_findings': non_blocking,
        'previous_findings': previous, 'checks_performed': raw['checks_performed'],
        'round': round_no, 'max_rounds': max_rounds, 'head_sha': head_sha, 'ci': ci,
        'note': ' '.join(notes),
    }
    if verdict == 'needs_operator':
        record['operator_reason'] = TRUST_POLICY if reason == TRUST_POLICY else DECISION
    if raw['merge_reserved'] is True:
        record['merge_reserved'] = True
        record['merge_reserved_reason'] = ((raw['merge_reserved_reason'] or '').strip()
                                           or t('no_merge_reserved_reason'))
    if role == FINDINGS_ONLY:
        record['role'] = FINDINGS_ONLY
        record['note'] = ' '.join(filter(None, [t('findings_only'), record['note']]))
    return record


def last_round(reviews):
    """The number of the latest round, 0 before the first. A round is one evaluation of the
    candidate: a CI failure, or the reviews of every reviewer the level requires (#111)."""
    return max((r['round'] for r in reviews), default=0)


def current_round(reviews):
    """The records of the latest round, in order, one per owner: a second record of the same
    owner in the round is a duplicate and does not count."""
    latest, records, owners = last_round(reviews), [], set()
    for record in reviews:
        if record['round'] == latest and owner_of(record) not in owners:
            owners.add(owner_of(record))
            records.append(record)
    return records


def round_verdict(records):
    """The verdict of a complete round, from the ``flow_verdict`` of each record:
    ``needs_operator`` if any reviewer asked for the operator's decision, else
    ``request_changes`` if any asked for changes, a ``needs_operator`` for the trust policy with
    findings of its own included (#434), else ``UNPROVEN`` if any reviewer's request for
    changes had no evidence (#481), else ``approve``. An ``UNPROVEN`` round is not approved: it
    lacks an explicit approval, and the PR gets a new review, within the round limit. Whether
    the merge of an approved PR is the operator's for the trust policy is
    ``trust_policy_parts``."""
    verdicts = {flow_verdict(r) for r in records}
    for verdict in ('needs_operator', 'request_changes', UNPROVEN):
        if verdict in verdicts:
            return verdict
    return 'approve'


def _closed_by_owner(key, owner, round_no, reviews):
    """Whether ``owner`` closed the finding ``key``, opened by or carried in its record of round
    ``round_no``, with a review of its own of a later round: never a closure of the operator or
    of the CI."""
    return bool(key) and any(
        owner_of(r) == owner and r['round'] > round_no
        and any(p.get('key') == key and p.get('status') in CLOSING
                for p in r.get('previous_findings', ()))
        for r in reviews)


def _trust_cleared(owner, reviews, final):
    """Whether the ``trust_policy`` of ``owner`` no longer holds the merge (#461): ``owner``
    approves the head of ``final``, the latest round, without the trust policy, and closed with
    its own reviews every finding its ``trust_policy`` records left open. That no reviewer of
    ``final`` gives ``trust_policy`` is the caller's to check."""
    if not any(owner_of(r) == owner and current_verdict(r.get('verdict')) == 'approve'
               for r in final):
        return False
    return all(_closed_by_owner(f.get('key'), owner, record['round'], reviews)
               for record in reviews if owner_of(record) == owner and trust_policy(record)
               for f in own_open_findings(record))


def trust_policy_parts(reviews):
    """The parts of the trust policy the reviewers of ``reviews`` say the PR touches (#434), as
    ``[(reviewer, round, human_reason)]``: the latest ``trust_policy`` record of each reviewer
    whose ``trust_policy`` still holds the merge, in order of round. Empty when none does, and
    then devloop merges as for any other PR.

    A ``trust_policy`` holds the merge for good, as after a conclave restart, unless the
    operator's decision of 2026-11-19 (#461, ADR 0005, D10) clears it: the reviewer who gave it
    approves the head of the latest round, it closed with its own reviews the findings its
    ``trust_policy`` records left open (not the operator, not the CI), and no reviewer of that
    round gives ``trust_policy``. One ``trust_policy`` in the latest round, even in a record
    that duplicates another of its reviewer, keeps every earlier one."""
    latest = {}
    for record in reviews:
        if trust_policy(record):
            latest[owner_of(record)] = record
    final = current_round(reviews)
    if not any(trust_policy(r) for r in reviews if r['round'] == last_round(reviews)):
        latest = {owner: r for owner, r in latest.items()
                  if not _trust_cleared(owner, reviews, final)}
    found = sorted(latest.values(), key=lambda r: r['round'])
    return [(owner_of(r), r['round'], (r.get('human_reason') or '').strip()) for r in found]


def merge_reserved_parts(reviews):
    """The explicit operator merge reservations declared by quorum reviewers in ``reviews``
    (#1112), as ``[(reviewer, round, reason)]``: the latest ``merge_reserved`` record of each
    quorum reviewer, in order of round. Unlike ``trust_policy_parts``, a later technical
    approval (for example after a base realignment) does not clear an explicit merge
    reservation."""
    latest = {}
    for record in reviews:
        if merge_reserved(record):
            latest[owner_of(record)] = record
    found = sorted(latest.values(), key=lambda r: r['round'])
    return [(owner_of(r), r['round'], (r.get('merge_reserved_reason') or '').strip())
            for r in found]


# The size of the detail of a CI finding (#873), measured as the marker serializes it
# (``markdown.marker``: JSON with its default escapes, where a character that is not ASCII takes
# six characters or twelve, then Base64). CI_DETAIL_BUDGET is its most, so that the comment holds
# it twice, readable and in the marker; the dispatcher gives less when the rest of the record
# leaves less room within GitHub's limit (``markdown.marker_room``).
CI_DETAIL_BUDGET = 20000
# Of the budget, the most the names of the jobs left out may take.
CI_NAMES_BUDGET = 1000
# The most of the name of a job that the detail shows.
CI_NAME_CHARS = 100
_REASON_CHARS = 500
_SEPARATOR = '\n\n'


def _inline(text, most=None):
    text = ' '.join(str(text).replace('`', "'").split())
    return text[:most] + '…' if most is not None and len(text) > most else text


def _size(text):
    """The size of ``text`` in the JSON of the marker, without the quotes."""
    return len(json.dumps(text)) - 2


def _ending(text, room):
    """The longest end of ``text`` whose ``_size`` is at most ``room``."""
    start, size = len(text), 0
    while start and size + _size(text[start - 1]) <= room:
        start -= 1
        size += _size(text[start])
    return text[start:]


def _job_text(t, job):
    """``(head, lines, tail)`` of a failed job in a CI finding: its text is ``head``, the lines
    kept of ``lines`` (the last ones) joined by line breaks, and ``tail``."""
    name, step = _inline(job.get('name'), CI_NAME_CHARS), job['failed_step']
    if 'unreadable' in step:
        reason = _inline(step['unreadable'], _REASON_CHARS)
        return t('ci_job_unreadable', job=name, reason=reason), [], ''
    if not step.get('lines'):
        return t('ci_job_no_lines', job=name), [], ''
    return (t('ci_job_lines', job=name) + '\n\n```text\n',
            [str(line).replace('```', "'''") for line in step['lines']], '\n```')


def _least(lines):
    """The least room for which ``_kept`` shows a character of ``lines``: the last character of
    the last line that is not empty, as the marker serializes it, with the line breaks after it."""
    breaks = 0
    for line in reversed(lines):
        if line:
            return _size(line[-1]) + _size('\n') * breaks
        breaks += 1
    return 0


def _kept(lines, room):
    """The last ``lines`` whose ``_size``, line breaks included, is at most ``room``; when not
    even the last one with text fits whole, its end (``_ending``)."""
    kept, size = [], 0
    for line in reversed(lines):
        cost = _size(line) + (_size('\n') if kept else 0)
        if size + cost > room:
            if not any(kept):
                kept.append(_ending(line, room - size - (cost - _size(line))))
            break
        size += cost
        kept.append(line)
    return kept[::-1]


def _left_out(t, jobs, room):
    """The line that names ``jobs``, left out of a CI finding, within ``room`` (``_size``): only
    the last names when not all fit, empty when not even one does."""
    names = ', '.join(f'`{_inline(j.get("name"), CI_NAME_CHARS)}`' for j in jobs)
    room -= _size(t('ci_jobs_more', jobs=''))
    if _size(names) > room:
        names = _ending(names, room - _size('…, ')).partition(', ')[2]
        if not names:
            return ''
        names = '…, ' + names
    return t('ci_jobs_more', jobs=names)


def ci_failure_detail(jobs, language=ENGLISH, budget=CI_DETAIL_BUDGET):
    """The detail of a CI finding (#873): for each failed job of ``jobs`` (``_ci_jobs``) whose
    failed step was read, its name and the last lines of that step in a code block, or why they
    could not be read. Empty when no failed job has one, such as a commit status, which has no
    log.

    The detail stays within ``budget``, measured as the marker serializes it (``_size``). The
    names of all the jobs come first; then the rest of the budget goes in equal shares to the
    lines of all of them, a job that needs less than its share leaving the rest to the others:
    with many jobs each one shows fewer lines, at least the end of its last one (its last
    character, ``_least``). Only when not even the name and that end fit for every job are the
    last ones only named, within ``CI_NAMES_BUDGET`` (a quarter of ``budget`` at most)."""
    t = TEXTS.texts(language)
    failed = [j for j in jobs or () if isinstance(j.get('failed_step'), dict)]
    texts = [_job_text(t, job) for job in failed]
    sep = _size(_SEPARATOR)
    wants = [sum(_size(line) for line in lines) + _size('\n') * (len(lines) - 1) if lines else 0
             for _, lines, _ in texts]
    # The least a job takes to be shown: its name and the end of its lines (``_least``), kept
    # in ``spent`` until the lines get their shares, after every job is counted.
    least = [_least(lines) for _, lines, _ in texts]
    costs = [_size(head) + _size(tail) + end
             for (head, _, tail), end in zip(texts, least)]
    # Every job, or the first ones, with room left for the names of the others.
    names_room = min(CI_NAMES_BUDGET, budget // 4)
    room = budget
    if sum(costs) + sep * (len(costs) - 1) > budget:
        room -= names_room
    shown, spent = 0, 0
    for cost in costs:
        cost += sep if shown else 0
        if spent + cost > room:
            break
        shown, spent = shown + 1, spent + cost
    named = ''
    if shown < len(texts):
        named = _left_out(t, failed[shown:],
                          min(names_room, budget - spent - (sep if shown else 0)))
        spent += _size(named) + (sep if shown and named else 0)
    # Each job shown has the end of its lines; the rest of the budget goes to the rest of their
    # lines, in equal shares (max-min).
    wants = {i: wants[i] - least[i] for i in range(shown) if texts[i][1]}
    left = budget - spent
    rooms = {}
    for n, i in enumerate(sorted(wants, key=wants.get)):
        share = min(wants[i], left // (len(wants) - n))
        rooms[i] = least[i] + share
        left -= share
    parts = []
    for i in range(shown):
        head, lines, tail = texts[i]
        parts.append(head + '\n'.join(_kept(lines, rooms[i])) + tail if lines else head)
    if named:
        parts.append(named)
    return _SEPARATOR.join(parts)


def ci_failure_review(*, failed_checks, log_tail, previous_open, round_no, max_rounds, head_sha,
                      language=ENGLISH):
    """A review record that sends a PR with failing CI back to the implementer, its texts in
    the project's ``language`` (#632)."""
    t = TEXTS.texts(language)
    names = ', '.join(failed_checks) or 'CI'
    finding = {'id': f'R{round_no}-1', 'key': finding_key(round_no, CI, f'R{round_no}-1'),
               'file': '', 'line': 0,
               'title': t('ci_title', names=names),
               'detail': log_tail.strip() or t('ci_no_log'),
               'suggested_fix': t('ci_fix'),
               # Written by devloop, not by a reviewer (#405): a CI failure is not a security
               # finding, so that the delegation of rounds may follow a CI round.
               'security': False}
    return {
        'source': 'ci', 'reviewer': CI, 'verdict': 'request_changes',
        'summary': t('ci_summary', names=names),
        'human_reason': '', 'blocking_findings': [finding], 'non_blocking_findings': [],
        'previous_findings': [{'id': f['id'], 'key': f['key'], 'status': 'unresolved',
                               'note': t('ci_not_assessed')} for f in previous_open],
        'checks_performed': [], 'round': round_no, 'max_rounds': max_rounds,
        'head_sha': head_sha, 'ci': 'fail', 'note': '',
    }


def integrity_review(*, hits, previous_open, round_no, max_rounds, head_sha, ci,
                     language=ENGLISH):
    """A review record of the integrity check of the diff (#820): one blocking finding per hit
    of ``hits`` (``integrity.Hit``), owned by ``integrity``, with its rule and fingerprint; the
    findings of earlier rounds stay as they are. It sends the PR to the fix as a CI failure
    does, its texts in the project's ``language``."""
    t = INTEGRITY_TEXTS.texts(language)
    findings = []
    for i, hit in enumerate(hits, 1):
        finding = dict(integrity_finding(hit, language), id=f'R{round_no}-{i}')
        finding['key'] = finding_key(round_no, INTEGRITY, finding['id'])
        findings.append(finding)
    return {
        'source': INTEGRITY, 'reviewer': INTEGRITY, 'verdict': 'request_changes',
        'summary': t('summary', count=len(findings)),
        'human_reason': '', 'blocking_findings': findings, 'non_blocking_findings': [],
        'previous_findings': [{'id': f['id'], 'key': f['key'], 'status': 'unresolved',
                               'note': t('not_assessed')} for f in previous_open],
        'checks_performed': [], 'round': round_no, 'max_rounds': max_rounds,
        'head_sha': head_sha, 'ci': ci, 'note': '',
    }


def integrity_findings(reviews):
    """Every finding the integrity check opened in ``reviews``, by key: the fingerprint of a
    hit, its rule, its file and line (#820)."""
    return {f['key']: f for r in reviews if owner_of(r) == INTEGRITY
            for f in r['blocking_findings'] if f.get('key')}


def finding_commands(body):
    """Each line of ``body`` that starts with ``FINDING_COMMAND``, as ``(line, parsed)``:
    ``parsed`` is ``(key, status, reason)``, or None when the line is malformed (unknown status,
    a key not of the form ``round/reviewer/ID``, or no reason)."""
    found = []
    for line in (body or '').splitlines():
        line = line.strip()
        if not line.startswith(FINDING_COMMAND):
            continue
        match = _COMMAND.fullmatch(line)
        ok = match and KEY.fullmatch(match.group(1)) and match.group(2) in CLOSING
        found.append((line, (match.group(1), match.group(2), match.group(3).strip())
                      if ok else None))
    return found
