"""Explicit operator merge reservations from already-authorized sources (#1112).

Separates technical approval of a pull request's diff (``verdict: "approve"``) from authorization
to merge it automatically. Even in merge mode ``auto`` or ``strict``, an explicit merge
reservation from a trusted, authorized source keeps the merge with the operator:

* ``adr``: an ADR under ``adr_dir`` on the base branch (``origin/<base_branch>``) that the issue
  or an operator ``/devloop approve`` cites, when its plan table or a step-specific sentence
  reserves the merge of the issue's step (or ``#<issue>``) to the operator;
* ``approve``: a ``/devloop approve`` comment of the operator on the issue that counts as a
  decision (``context.issue_decisions``) and explicitly reserves the merge to the operator;
* ``issue``: the issue's own title or body, when its text is authorized (not modified by an
  untrusted author after ``agent:ready``) and explicitly reserves the merge to the operator;
* ``preflight``: the latest valid readiness check record of the issue when it sets
  ``merge_reserved: true``;
* ``review``: any quorum review record of the PR that sets ``merge_reserved: true``
  (``review.merge_reserved_parts``), persisting across later rounds and base realignments.

Every check is deterministic and read-only. If an authorized source cannot be read, the caller
fails closed rather than auto-merging.
"""

import re

from .context import _FENCE_OPEN, approve_command, cited_adrs
from .i18n import ENGLISH, Catalog
from .review import merge_reserved_parts

SOURCES = ('adr', 'approve', 'issue', 'preflight', 'review')
MAX_REASON = 300

TEXTS = Catalog(
    en={
        'intro': ('- **Explicit operator merge reservation** (applies in `auto` and `strict` too, '
                  'and a `/devloop release` does not lift it: it releases only a hold):'),
        'unverifiable': ('- **Explicit operator merge reservation could not be verified:** '
                         'devloop could not read all authorized sources of the issue, so it '
                         'leaves the merge to the operator.'),
        'source_adr': 'ADR',
        'source_approve': 'operator `/devloop approve`',
        'source_issue': 'issue text',
        'source_preflight': 'readiness check',
        'source_review': 'review',
    },
    it={
        'intro': ('- **Riserva esplicita di merge all\'operatore** '
                  '(vale anche in modalità `auto` e `strict`, e un `/devloop release` non la '
                  'toglie: rilascia soltanto un blocco):'),
        'unverifiable': ('- **Riserva esplicita di merge all\'operatore non verificabile:** '
                         'devloop non ha potuto leggere tutte le fonti autorizzate dell\'issue, '
                         'quindi lascia il merge all\'operatore.'),
        'source_adr': 'ADR',
        'source_approve': '`/devloop approve` dell\'operatore',
        'source_issue': 'testo dell\'issue',
        'source_preflight': 'controllo di prontezza',
        'source_review': 'review',
    },
)

# Step identifiers used in ADR plan tables (e.g. Q10-5, P5-3, P12-2, S1-2).
_STEP_ID = re.compile(r'\b([A-Z][A-Z0-9]{0,3}-\d+[a-z]?)\b')
# Explicit declaration in an issue body that this issue implements a step, when the title names
# none; never matches a sentence describing another PR (e.g. "La PR #1110 attua Q10-5").
_BODY_STEP = re.compile(
    r'\b(?:attua|implementa|esegue|copre|passo|step|implements|covers)\s+'
    r'(?:il\s+passo\s+|the\s+step\s+)?[*_]*([A-Z][A-Z0-9]{0,3}-\d+[a-z]?)\b',
    re.IGNORECASE,
)
_OTHER_PR = re.compile(r'\b(?:PR|pull\s+request)\s*#\d+\b', re.IGNORECASE)
# Dependency references to another PR (e.g. "dipende dalla PR #1100", "depends on PR #1100") do
# not attribute the sentence's step or reservation to that other PR.
_DEPENDENCY_PR_PREFIX = re.compile(
    r'\b(?:dipend(?:e|ono|ente|enti)\s+da(?:lla|l|lle)?|'
    r'bloccat[oaie]\s+da(?:lla|l|lle)?|'
    r'dopo(?:\s+(?:la|il))?|'
    r'segu(?:e|ono)(?:\s+(?:la|il))?|'
    r'richied(?:e|ono)(?:\s+(?:la|il))?|'
    r'depends?\s+on(?:\s+the)?|'
    r'blocked\s+by(?:\s+the)?|'
    r'after(?:\s+the)?|'
    r'follows?(?:\s+the)?|'
    r'requires?(?:\s+the)?)\s*[\[*_]*$',
    re.IGNORECASE,
)
_DEPENDENCY_PR_CONT = re.compile(
    r'^(?:\]\([^)]*\))?[*_]*\s*(?:,|e|ed|and)\s*(?:da(?:lla|l|lle)?\s+)?[\[*_]*$',
    re.IGNORECASE,
)
# Follow-up sentence in a paragraph already describing another PR (e.g. "La PR #1110 attua Q10-5.
# L'ADR 0010 §7 riserva espressamente il suo merge all'operatore.") that refers anaphorically to
# that other PR's merge.
_ANAPHORIC_MERGE = re.compile(
    r'\b(?:(?:il\s+)?suo\s+merge|its\s+merge|their\s+merge|'
    r'ne\s+riserv\w*\s+(?:espressamente\s+)?(?:il\s+)?merge|'
    r'merge\s+(?:di\s+quella|of\s+that)\s+(?:PR|pull\s+request))\b',
    re.IGNORECASE,
)
_INLINE_CODE = re.compile(r'(`+)(?:(?!\1).)+\1')
_INLINE_STEP = re.compile(r'^(?:[A-Z][A-Z0-9]{0,3}-\d+[a-z]?|#\d+)$')
_HEADING_LINE = re.compile(r' {0,3}#{1,6}(?:[ \t]|$)')
_LIST_ITEM = re.compile(r'[ \t]*(?:[-*+]|\d{1,9}[.)])[ \t]+')
_THEMATIC_BREAK = re.compile(r' {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*$')
_TABLE_ROW = re.compile(r'^\s*\|.*\|\s*$')
_CLAUSE_SPLIT = re.compile(r'(?:[.!?]+(?=\s|$)|[;:\n]+)')
_SENTENCE_SPLIT = re.compile(r'[.!?]+(?=\s|$)')
_TABLE_SEP = re.compile(r'^:?-{2,}:?$')

# Positive explicit operator merge reservation phrases (Italian and English).
_APOS = r"['’]"
_RESERVE_PATTERNS = (
    re.compile(rf'\bmerge\s+(?:riservato\s+a(?:ll{_APOS}|\s+)|dell{_APOS})operatore\b',
               re.IGNORECASE),
    re.compile(rf'\b(?:il\s+)?merge\b[^.\n;:]{{0,80}}\b'
               rf'(?:è\s+|resta\s+|rimane\s+|va\s+|sia\s+|deve\s+(?:essere|restare|rimanere)\s+)?'
               rf'riservat[oa]\s+all{_APOS}operatore\b', re.IGNORECASE),
    re.compile(rf'\briserv(?:a|are|o|ato|ata|ano|iamo)\b[^.\n;:]{{0,60}}\bmerge\b'
               rf'[^.\n;:]{{0,40}}\ball{_APOS}operatore\b', re.IGNORECASE),
    re.compile(rf'\b(?:il\s+)?merge\b[^.\n;:]{{0,60}}\b'
               rf'(?:spetta|tocca|compete|rimane|resta)\s+(?:solo\s+|esclusivamente\s+)?'
               rf'all{_APOS}operatore\b', re.IGNORECASE),
    re.compile(rf'\b(?:da\s+)?mergiare\s+(?:solo\s+|esclusivamente\s+)?'
               rf'(?:da(?:ll{_APOS})?\s*operatore|manualmente\s+dall{_APOS}operatore)\b',
               re.IGNORECASE),
    re.compile(rf'\bmerge\s+manuale\s+(?:dell{_APOS}|da\s+parte\s+dell{_APOS})operatore\b',
               re.IGNORECASE),
    re.compile(r'\b(?:operator|human)[-\s]+only\s+merge\b', re.IGNORECASE),
    re.compile(r'\boperator\s+merge\s+only\b', re.IGNORECASE),
    re.compile(r'\bmerge\s+reserved\s+(?:to|for)\s+(?:the\s+)?(?:operator|human)\b',
               re.IGNORECASE),
    re.compile(r'\breserved\s+merge\s+(?:to|for)\s+(?:the\s+)?(?:operator|human)\b',
               re.IGNORECASE),
    re.compile(r'\bmerge\b[^.\n;:]{0,80}\b(?:is|stays|remains|must\s+(?:be|stay|remain))\s+'
               r'reserved\s+(?:to|for)\s+(?:the\s+)?(?:operator|human)\b', re.IGNORECASE),
    re.compile(r'\breserve(?:s|d)?\b[^.\n;:]{0,60}\bmerge\b[^.\n;:]{0,40}\b'
               r'(?:to|for)\s+(?:the\s+)?(?:operator|human)\b', re.IGNORECASE),
    re.compile(rf'\bmerge\b[^.\n;:]{{0,50}}\b(?:is|stays|remains)\s+'
               rf'(?:the\s+)?operator{_APOS}s\b', re.IGNORECASE),
    re.compile(r'\boperator\s+must\s+merge\b', re.IGNORECASE),
    re.compile(r'\bonly\s+(?:the\s+)?operator\s+(?:may|can|must|should)\s+merge\b',
               re.IGNORECASE),
)

# Negations that cancel a match when they govern the same sub-clause or appear inside the match.
_NEGATION = re.compile(
    rf'\b(?:non|senza|nessun[ao]?|not|without|no|never|'
    rf'doesn{_APOS}t|does\s+not|don{_APOS}t|do\s+not)\b',
    re.IGNORECASE,
)

# ADR prose listing reserved steps, e.g. "Passi riservati all'operatore: ... il merge di Q10-5 e
# Q10-6, ..." or "Il merge di Q10-1, Q10-5 e Q10-6 è riservato all'operatore."
_RESERVED_OPERATOR = re.compile(
    rf'(?:riservat[ioae]\s+all{_APOS}operatore|'
    rf'reserved\s+(?:to|for)\s+(?:the\s+)?(?:operator|human))',
    re.IGNORECASE,
)
_MERGE_STEP_LIST = re.compile(
    r'\bmerge\s+(?:di|del|della|of)\s+'
    r'([*_]*(?:[A-Z][A-Z0-9]{0,3}-\d+[a-z]?|#\d+)[*_]*'
    r'(?:\s*(?:,|e|ed|and)\s*[*_]*(?:[A-Z][A-Z0-9]{0,3}-\d+[a-z]?|#\d+)[*_]*)*)',
    re.IGNORECASE,
)


def _trim(text, limit=MAX_REASON):
    clean = ' '.join(str(text or '').split())
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip() + ' […]'


def _paragraphs(text, *, skip_quotes=False):
    """Yield Markdown blocks from ``text`` outside fenced code blocks (and, with
    ``skip_quotes``, outside blockquotes), joining soft-wrapped continuation lines of the
    same paragraph or list item into one line while keeping headings, table rows, thematic
    breaks and separate list items apart."""
    fence = ''
    current = []
    in_quote = False

    def flush():
        nonlocal current, in_quote
        if current:
            yield ' '.join(current)
            current = []
        in_quote = False

    for line in (text or '').splitlines():
        if fence:
            closing = line.strip()
            if len(closing) >= len(fence) and closing == fence[0] * len(closing):
                fence = ''
            continue
        opening = _FENCE_OPEN.match(line)
        if opening:
            yield from flush()
            fence = opening.group(1)
            continue
        stripped = line.strip()
        if not stripped:
            yield from flush()
            continue
        if stripped.startswith('>'):
            if skip_quotes:
                yield from flush()
                continue
            inner = stripped.lstrip('>').strip()
            if not inner:
                yield from flush()
                continue
            if not in_quote or _LIST_ITEM.match(inner):
                yield from flush()
                in_quote = True
            current.append(inner)
            continue
        if in_quote:
            yield from flush()
        if (_HEADING_LINE.match(line) or _THEMATIC_BREAK.match(line)
                or _TABLE_ROW.match(line)):
            yield from flush()
            yield stripped
            continue
        if _LIST_ITEM.match(line):
            yield from flush()
            current = [stripped]
            continue
        current.append(stripped)
    yield from flush()


def _strip_inline_code(text, *, keep_steps=False):
    """Remove inline code spans from ``text``. With ``keep_steps``, preserve inline code
    spans that contain only an ADR step identifier (e.g. `` `Q10-5` ``) or ``#<issue>``."""
    if not keep_steps:
        return _INLINE_CODE.sub(' ', text)

    def repl(match):
        fence = match.group(1)
        inner = match.group(0)[len(fence):-len(fence)].strip()
        if _INLINE_STEP.fullmatch(inner):
            return f' {inner} '
        return ' '

    return _INLINE_CODE.sub(repl, text)


def _negated(clause, match):
    """Whether a negation governs ``match`` inside ``clause``."""
    before = clause[:match.start()]
    # Only consider the same comma-delimited sub-clause before the match, plus the match itself.
    local_before = before.rsplit(',', 1)[-1][-40:]
    return bool(_NEGATION.search(local_before) or _NEGATION.search(match.group(0)))


def _explicit_in_cleaned(cleaned):
    for raw_clause in _CLAUSE_SPLIT.split(cleaned):
        clause = ' '.join(raw_clause.split())
        if not clause:
            continue
        for pattern in _RESERVE_PATTERNS:
            match = pattern.search(clause)
            if match and not _negated(clause, match):
                return _trim(clause)
    return ''


def explicit_reservation(text, *, skip_quotes=False):
    """The first non-negated explicit operator merge reservation found in ``text``, as a trimmed
    string, or ``''`` when none is present. Soft-wrapped paragraph continuations are joined;
    code blocks and inline code spans are ignored."""
    for para in _paragraphs(text, skip_quotes=skip_quotes):
        reason = _explicit_in_cleaned(_strip_inline_code(para))
        if reason:
            return reason
    return ''


def _has_other_pr_subject(sentence):
    """Whether ``sentence`` mentions another PR (``PR #<n>``) other than as a dependency
    reference (e.g. ``dipende dalla PR #1100``, ``depends on PR #1100``)."""
    dep_end = None
    for match in _OTHER_PR.finditer(sentence):
        before = sentence[:match.start()]
        if _DEPENDENCY_PR_PREFIX.search(before) or (
            dep_end is not None and _DEPENDENCY_PR_CONT.fullmatch(sentence[dep_end:match.start()])
        ):
            dep_end = match.end()
            continue
        return True
    return False


def _own_sentences(text, *, keep_steps=False, skip_anaphoric_merge=False):
    """Yield sentences from ``text`` (outside fenced code blocks and blockquotes) that do not
    attribute their subject to another PR (``PR #<n>``). Dependency references to another PR
    do not exclude the sentence."""
    for para in _paragraphs(text, skip_quotes=True):
        cleaned = _strip_inline_code(para, keep_steps=keep_steps)
        other_pr_topic = False
        for sentence in _SENTENCE_SPLIT.split(cleaned):
            if _has_other_pr_subject(sentence):
                other_pr_topic = True
                continue
            if skip_anaphoric_merge and other_pr_topic and _ANAPHORIC_MERGE.search(sentence):
                continue
            yield sentence


def _target_steps(issue_title, issue_body):
    """The ADR step identifiers targeted by this issue (e.g. ``('Q10-5',)``). Prefers IDs in
    ``issue_title`` so dependency references in the body (e.g. ``Dipende da Q10-1``) never
    inherit another step's reservation."""
    title_clean = _strip_inline_code(issue_title or '', keep_steps=True)
    in_title = list(dict.fromkeys(_STEP_ID.findall(title_clean)))
    if in_title:
        return tuple(in_title)
    found = []
    for sentence in _own_sentences(issue_body or '', keep_steps=True):
        for m in _BODY_STEP.finditer(sentence):
            step = m.group(1).upper()
            if step not in found:
                found.append(step)
    return tuple(found)


def _table_cells(line):
    stripped = line.strip()
    if not (stripped.startswith('|') and stripped.endswith('|') and stripped.count('|') >= 2):
        return None
    cells = [c.strip() for c in stripped.strip('|').split('|')]
    if not cells or all(_TABLE_SEP.fullmatch(c) for c in cells if c):
        return None
    return cells


def _cell_token(cell):
    return cell.strip().strip('*_` ')


def _match_target(text, step_ids, issue_tag):
    """The target step ID or ``#<issue>`` that ``text`` names as its subject, or ``''``."""
    token = _cell_token(text)
    upper = token.upper()
    for sid in step_ids:
        if upper == sid.upper():
            return sid
    if issue_tag and re.search(rf'(?<!\w){re.escape(issue_tag)}(?!\w)', token):
        return issue_tag
    return ''


def _adr_matches(path, text, step_ids, issue_tag):
    """Matches for ``step_ids`` or ``issue_tag`` inside the ADR ``text`` at ``path``."""
    found, seen_refs = [], set()
    for block in _paragraphs(text):
        cells = _table_cells(block)
        if cells is not None:
            matched = _match_target(cells[0], step_ids, issue_tag)
            if not matched:
                continue
            # Check remaining cells from right to left (the rightmost column is usually the
            # operator-steps / merge column).
            for cell in reversed(cells[1:]):
                reason = explicit_reservation(cell)
                if reason:
                    ref = f'{path} ({matched})'
                    if ref not in seen_refs:
                        seen_refs.add(ref)
                        found.append({'source': 'adr', 'ref': ref, 'reason': _trim(cell)})
                    break
            continue
        if not (step_ids or issue_tag):
            continue
        # Step-specific prose paragraph, e.g. "Passi riservati all'operatore: ... il merge di
        # Q10-5 e Q10-6, ..." or "Il merge di `Q10-5` e `Q10-6` è riservato all'operatore."
        clean_block = _strip_inline_code(block, keep_steps=True)
        for sentence in _SENTENCE_SPLIT.split(clean_block):
            if not _RESERVED_OPERATOR.search(sentence):
                continue
            for list_match in _MERGE_STEP_LIST.finditer(sentence):
                if _negated(sentence, list_match):
                    continue
                listed = [item.strip('*_ ')
                          for item in re.split(r'\s*(?:,|e|ed|and)\s*',
                                               list_match.group(1), flags=re.IGNORECASE)
                          if item.strip('*_ ')]
                listed_upper = {item.upper() for item in listed}
                for target in (*step_ids, *((issue_tag,) if issue_tag else ())):
                    if target.upper() in listed_upper:
                        ref = f'{path} ({target})'
                        if ref not in seen_refs:
                            seen_refs.add(ref)
                            found.append({'source': 'adr', 'ref': ref,
                                          'reason': _trim(sentence)})
    return found


def adr_reservations(issue_title, issue_body, issue_number, decisions, base_text, adr_dir):
    """Explicit operator merge reservations in ADRs under ``adr_dir`` on the base branch
    (``base_text``) cited by the issue or its operator ``/devloop approve`` decisions.
    Returns ``None`` (unverifiable, fail-closed) when a cited ADR cannot be read from the
    base branch (``base_text(path) is None``)."""
    if not adr_dir:
        return []
    combined = '\n'.join([
        issue_title or '',
        issue_body or '',
        *(c.get('body') or '' for c in (decisions or ())),
    ])
    paths = cited_adrs(combined, adr_dir)
    if not paths:
        return []
    step_ids = _target_steps(issue_title, issue_body)
    issue_tag = f'#{issue_number}' if issue_number else ''
    if not step_ids and not issue_tag:
        return []
    found = []
    for path in paths:
        text = base_text(path)
        if text is None:
            return None
        if text:
            found.extend(_adr_matches(path, text, step_ids, issue_tag))
    return found


def approve_reservations(decisions):
    """Explicit operator merge reservations in authorized ``/devloop approve`` comments
    (``context.issue_decisions``)."""
    found = []
    for comment in decisions or ():
        body = comment.get('body') or ''
        text = approve_command(body)
        if not text:
            continue
        reason = explicit_reservation(text, skip_quotes=True)
        if not reason:
            continue
        login = (comment.get('author') or {}).get('login') or 'operator'
        at = comment.get('created_at') or ''
        ref = f'{login}, {at}' if at else login
        found.append({'source': 'approve', 'ref': ref, 'reason': reason})
    return found


def issue_reservations(issue_number, title, body, *, untrusted=False):
    """Explicit operator merge reservations in the issue's own title or body, when authorized
    (``not untrusted``). Sentences attributing a reservation to another PR (``PR #<n>``) are
    ignored so incident descriptions do not falsely self-match, while other sentences or
    dependency references to other PRs in the same paragraph keep the issue's own reservation."""
    if untrusted:
        return []
    ref = f'issue #{issue_number}' if issue_number else 'issue'
    for text in (title or '', body or ''):
        for sentence in _own_sentences(text, skip_anaphoric_merge=True):
            reason = _explicit_in_cleaned(sentence)
            if reason:
                return [{'source': 'issue', 'ref': ref, 'reason': reason}]
    return []


def preflight_reservations(record):
    """Explicit operator merge reservation from the latest valid readiness check record."""
    if not isinstance(record, dict) or record.get('merge_reserved') is not True:
        return []
    agent = record.get('agent') or 'preflight'
    reason = _trim(record.get('merge_reserved_reason') or '')
    return [{'source': 'preflight', 'ref': f'preflight ({agent})', 'reason': reason}]


def review_reservations(reviews):
    """Explicit operator merge reservations from quorum review records
    (``review.merge_reserved_parts``)."""
    found = []
    for reviewer, round_no, reason in merge_reserved_parts(reviews or ()):
        found.append({'source': 'review', 'ref': f'{reviewer}, round {round_no}',
                      'reason': _trim(reason)})
    return found


def collect(*, issue_number, issue_title, issue_body, untrusted=False, decisions=(),
            base_text=None, adr_dir='', preflight=None, reviews=()):
    """Collect and deduplicate explicit operator merge reservations across every authorized
    source. Returns ``None`` (fail-closed) when a cited ADR cannot be read."""
    all_items = []
    if base_text is not None and adr_dir:
        adr_items = adr_reservations(
            issue_title, issue_body, issue_number, decisions, base_text, adr_dir)
        if adr_items is None:
            return None
        all_items.extend(adr_items)
    all_items.extend(approve_reservations(decisions))
    all_items.extend(issue_reservations(issue_number, issue_title, issue_body,
                                        untrusted=untrusted))
    all_items.extend(preflight_reservations(preflight))
    all_items.extend(review_reservations(reviews))
    deduped, seen = [], set()
    for item in all_items:
        key = (item['source'], item['ref'], item['reason'])
        if key not in seen:
            seen.add(key)
            deduped.append(item)
    return deduped


def valid_entry(entry):
    """Whether ``entry`` is a valid serialized merge reservation entry."""
    return (isinstance(entry, dict)
            and entry.get('source') in SOURCES
            and isinstance(entry.get('ref'), str) and bool(entry['ref'])
            and isinstance(entry.get('reason'), str))


def valid_list(items):
    """Whether ``items`` is a valid list of serialized merge reservation entries."""
    return isinstance(items, list) and all(valid_entry(item) for item in items)


def format_lines(reservations, language=ENGLISH):
    """Render ``reservations`` as Markdown lines for ``_operator_merge_reasons``."""
    t = TEXTS.texts(language)
    if reservations is None:
        return [t('unverifiable')]
    if not reservations:
        return []
    lines = [t('intro')]
    for entry in reservations:
        kind = t(f'source_{entry["source"]}')
        ref = str(entry['ref']).replace('`', "'")
        reason = _trim(entry.get('reason') or '')
        detail = f': {reason}' if reason else ''
        lines.append(f'  - {kind} (`{ref}`){detail}')
    return lines
