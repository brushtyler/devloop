"""Acceptance criteria of an issue and the coverage map the writing agents return (#134).

The criteria are the items of a checkbox list (``- [ ]``, ``- [x]``) or of a numbered list
(``1.``, ``1)``) in the first section of the issue whose heading is "Criteri di accettazione" or
"Acceptance criteria", and the first-level items of its bullet lists (``-``, ``*``, ``+``) too, the
indented ones continuing the item above (#878); a section that yields no criterion at all is a gap
of the readiness check (:func:`criteria_gap`).
Implementer and fixer return ``acceptance_map``: one entry per criterion, in the order of the
issue, ``{criterion, tests: [{file, name}], status, reason}``. The latest map of a PR holds: the
one of the latest fix that carries one, else the one recorded when the PR was opened. A sync
carries no map, so the previous one still holds after it.

:func:`acceptance_findings` turns the map into the blocking findings devloop adds to every review
on its own, whatever the reviewer proposes: a criterion ``not_covered`` without a reason, a map
missing while the issue has criteria, and a map with a different number of entries than the
criteria. A ``not_covered`` criterion with a reason is for the reviewer to judge. An issue without
recognisable criteria needs no map: a missing one counts as the empty map. The dispatcher applies
the same findings before reusing or keeping an approval recorded without seeing the map.
"""

import json
import re

from .i18n import ENGLISH, Catalog
from .schema import SchemaError, load_schema, validate

TITLES = ('criteri di accettazione', 'acceptance criteria')
_HEADING = re.compile(r'(#{1,6})\s+(.*?)\s*#*\s*')
_ITEM = re.compile(r'( {0,3})(?:[-*+]\s+\[[ xX]\]|\d{1,9}[.)])\s+(\S.*)')
_BULLET = re.compile(r'( {0,3})[-*+]\s+(\S.*)')
# Any list item, at any indentation: under a first-level item it continues that item (#878).
_NESTED = re.compile(r'( *)(?:[-*+]|\d{1,9}[.)])\s+(\S.*)')
_BREAK = re.compile(r' {0,3}([-*_])\s*(?:\1\s*){2,}')
_FENCE = re.compile(r'\s{0,3}(`{3,}|~{3,})(.*)')


def _opens(match):
    """The fence ``match`` opens, or None: a backtick fence whose info string has a backtick
    opens nothing (CommonMark)."""
    if match is None or (match.group(1)[0] == '`' and '`' in match.group(2)):
        return None
    return match.group(1)


def _closes(match, fence):
    """Whether ``match`` closes the block ``fence`` opened: the same character, at least as
    many times, and nothing else on the line (CommonMark)."""
    return (match is not None and match.group(1)[0] == fence[0]
            and len(match.group(1)) >= len(fence) and not match.group(2).strip())


def acceptance_criteria(body):
    """The criteria of the issue ``body``, in order (an empty list when it has none): the items
    of the checkbox and numbered lists of its section of acceptance criteria, and the
    first-level items of its bullet lists (#878)."""
    return _section(body)[1]


def criteria_gap(body):
    """Whether the issue ``body`` has a section of acceptance criteria from which no criterion
    is recognised (#878): the readiness check reports it as a gap."""
    found, criteria = _section(body)
    return found and not criteria


def _section(body):
    """``(found, criteria)`` of the issue ``body``: whether it has a section of acceptance
    criteria, and the items of its checkbox, numbered and bullet lists. Indented lines continue
    the item above them. A list item indented more than the first-level item above it continues
    that item too, at any indentation and also after a blank line, until a line of text not
    indented ends the list (#878): a bullet under any item, any item under a bullet. A checkbox
    or numbered item under another one stays a criterion of its own, as before #878."""
    # ``top``: the indentation of the latest first-level item, and whether it is a bullet.
    criteria, level, current, fence, top = [], None, None, None, None
    for line in (body or '').splitlines():
        stripped = line.strip()
        fenced = _FENCE.match(line)
        if fence is None and _opens(fenced):
            fence, current, top = _opens(fenced), None, None
            continue
        if fence is not None:
            if _closes(fenced, fence):
                fence = None
            current = None
            continue
        heading = _HEADING.fullmatch(stripped) if not line.startswith('    ') else None
        if heading:
            depth = len(heading.group(1))
            if level is not None and depth <= level:
                break
            title = heading.group(2).strip().rstrip(':').strip().lower()
            if level is None and title in TITLES:
                level = depth
            current = top = None
            continue
        if level is None:
            continue
        text = line.rstrip()
        rule = _BREAK.fullmatch(text)
        item = _ITEM.fullmatch(text)
        bullet = _BULLET.fullmatch(text) if not item and not rule else None
        nested = _NESTED.fullmatch(text) if not rule else None
        if (nested and top is not None and len(nested.group(1)) > top[0]
                and (top[1] or not item)):
            # A nested item: it continues the first-level item above it.
            criteria[-1] += ' ' + ' '.join(stripped.split())
            current = len(criteria) - 1
        elif item or bullet:
            criteria.append(' '.join((item or bullet).group(2).split()))
            current = len(criteria) - 1
            top = (len((item or bullet).group(1)), bullet is not None)
        elif stripped and current is not None and line[:1].isspace():
            criteria[current] += ' ' + ' '.join(stripped.split())
        else:
            current = None
            if stripped and not line[:1].isspace():
                top = None
    return level is not None, criteria


def _map_schema():
    return load_schema('implement')['properties']['acceptance_map']


def valid_map(value):
    """Whether ``value`` is a well-formed acceptance map."""
    try:
        validate(value, _map_schema())
    except SchemaError:
        return False
    return True


def latest_map(meta, fixes):
    """The map that holds for a PR: the latest fix record that carries one, else the PR marker
    ``meta``. None when no record carries one, or the latest that does is malformed."""
    for record in [meta or {}, *(fixes or ())][::-1]:
        if 'acceptance_map' in record:
            return record['acceptance_map'] if valid_map(record['acceptance_map']) else None
    return None


# The texts of the findings of the coverage map, in the project's ``language`` (#632) when the
# review that carries them is made.
TEXTS = Catalog(
    en={
        'missing_title': 'Coverage map of the acceptance criteria missing',
        'missing_detail': ('The issue has {count} recognisable acceptance criteria, but the PR '
                           'records no coverage map (`acceptance_map`).'),
        'missing_fix': ('Provide `acceptance_map` with one entry per criterion, in the order of '
                        'the issue.'),
        'mismatch_title': 'The coverage map does not match the acceptance criteria',
        'mismatch_detail': ('The issue has {count} recognisable acceptance criteria, the map has '
                            '{entries} entries.'),
        'mismatch_fix': ('Provide one entry of `acceptance_map` per criterion, in the order of '
                         'the issue.'),
        'uncovered_title': 'Acceptance criterion {position} not covered, without a reason',
        'uncovered_fix': ('Add the tests that verify the criterion, or explain in `reason` why '
                          'it stays not covered.'),
        # The section of the map in the PR and in a fix record (#635).
        'map_title': '### Coverage of the acceptance criteria',
        'map_empty': 'Empty map: no recognisable acceptance criterion in the issue.',
        'map_columns': '| # | Criterion | Status | Tests | Reason |',
        'status_covered': 'covered',
        'status_not_covered': 'not covered',
    },
    it={
        'missing_title': 'Mappa di copertura dei criteri di accettazione assente',
        'missing_detail': ('L\'issue ha {count} criteri di accettazione riconoscibili, ma la PR '
                           'non registra una mappa di copertura (`acceptance_map`).'),
        'missing_fix': ('Fornire `acceptance_map` con una voce per ogni criterio, nell\'ordine '
                        'dell\'issue.'),
        'mismatch_title': 'La mappa di copertura non corrisponde ai criteri di accettazione',
        'mismatch_detail': ('L\'issue ha {count} criteri di accettazione riconoscibili, la '
                            'mappa ha {entries} voci.'),
        'mismatch_fix': ('Fornire una voce di `acceptance_map` per ogni criterio, nell\'ordine '
                         'dell\'issue.'),
        'uncovered_title': 'Criterio di accettazione {position} non coperto, senza motivo',
        'uncovered_fix': ('Aggiungere i test che verificano il criterio, oppure spiegare in '
                          '`reason` perché resta non coperto.'),
        'map_title': '### Copertura dei criteri di accettazione',
        'map_empty': 'Mappa vuota: nessun criterio di accettazione riconoscibile nell\'issue.',
        'map_columns': '| # | Criterio | Stato | Test | Motivo |',
        'status_covered': 'coperto',
        'status_not_covered': 'non coperto',
    })


def _finding(title, detail, suggested_fix):
    # A finding of the coverage map (#134) is never one of security (#405, the review schema).
    return {'file': '', 'line': 0, 'title': title, 'detail': detail,
            'suggested_fix': suggested_fix, 'security': False}


def acceptance_findings(criteria, acceptance_map, language=ENGLISH):
    """The blocking findings devloop raises on its own for ``acceptance_map`` (None: no map
    recorded) against the ``criteria`` of the issue, their texts in ``language`` (#632)."""
    t = TEXTS.texts(language)
    criteria = list(criteria or ())
    if acceptance_map is None:
        if not criteria:
            return []  # no recognisable criteria: a missing map is the empty map
        return [_finding(t('missing_title'), t('missing_detail', count=len(criteria)),
                         t('missing_fix'))]
    found = []
    if criteria and len(acceptance_map) != len(criteria):
        found.append(_finding(t('mismatch_title'),
                              t('mismatch_detail', count=len(criteria),
                                entries=len(acceptance_map)),
                              t('mismatch_fix')))
    for position, entry in enumerate(acceptance_map, 1):
        if entry['status'] == 'not_covered' and not entry['reason'].strip():
            found.append(_finding(t('uncovered_title', position=position),
                                  entry['criterion'].strip(), t('uncovered_fix')))
    return found


def format_criteria(criteria):
    """The criteria as prompt text."""
    if not criteria:
        return ('None: the issue has no recognisable acceptance criteria, so the expected '
                '`acceptance_map` is empty (`[]`). That is allowed and blocks nothing.')
    return '\n'.join(f'{i}. {c}' for i, c in enumerate(criteria, 1))


def format_map(acceptance_map):
    """The map as prompt text."""
    if acceptance_map is None:
        return 'No acceptance map is recorded for this pull request.'
    if not acceptance_map:
        return 'The recorded acceptance map is empty (`[]`).'
    return '```json\n' + json.dumps(acceptance_map, indent=2, ensure_ascii=False) + '\n```'


def _cell(text):
    return ' '.join(str(text).split()).replace('|', '\\|')


def render_map(acceptance_map, language=ENGLISH):
    """The map as Markdown for GitHub, under its own heading, in ``language`` (#635)."""
    text = TEXTS.texts(language)
    parts = [text('map_title'), '']
    if not acceptance_map:
        parts.append(text('map_empty'))
        return '\n'.join(parts)
    parts += [text('map_columns'), '|---|---|---|---|---|']
    for i, entry in enumerate(acceptance_map, 1):
        tests = ', '.join(f'`{_cell(t["file"])}`: {_cell(t["name"])}' for t in entry['tests'])
        parts.append(f'| {i} | {_cell(entry["criterion"])} | {text("status_" + entry["status"])} '
                     f'| {tests or "—"} | {_cell(entry["reason"]) or "—"} |')
    return '\n'.join(parts)
