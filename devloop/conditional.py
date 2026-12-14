"""Conditional instructions (#1073, #1074, #1078): the groups of ``[[prompts.conditional]]``.

A group adds its fragments to read to the sentence of the instructions of the turns of preflight
and implement of an issue only when one of its conditions holds on the issue: ``visual``, the
issue has the section "Viste visive" (``visual.has_section``); ``labels``, the issue has one of
the labels; ``paths``, the title or the body of the issue names a path that one of the globs
(``pathglob``) matches, or a directory with a path under it that one matches
(``named_paths``). A group that is not active leaves no trace in the prompt.

The definitions of the groups and the groups active at the start are frozen at the first
preflight of an issue, or at its first implement when the preflight is off, bound to the request
of the issue (its text and its comments, the ``request`` of the key of the step): the later
turns on the same request get the same groups, whatever the labels and the configuration say
then; a new request takes a new selection. A request without the table freezes an empty
selection, so that a table added later reaches only a new request. They are kept in
``state_dir`` (``Selections``), so that a restart does not lose them: a selection that cannot be
written there starts no turn (``Unsaved``).

The turns on the PR of the issue, review, fix and sync (#1075), get the groups frozen for the
issue, and add to them, cumulatively, the groups that the diff of the PR (``paths``, matched
against every path the diff adds, changes or deletes) or the labels of the issue and of the PR
(``labels``) activate (``extend``), among the definitions frozen. No group goes during the life
of the PR, even when a fix takes out the paths that activated it. The selection of the PR is
kept in ``state_dir`` too, apart from that of the issue (``Selections.get_pr``).

The review (#1076) has an item for each active group, whose findings start their title with
``GROUP_TITLE``. A blocking one stays blocking only when it names its file and line and cites a
rule that a document of the group marks as verifiable (``verifiable_rules``, ``grounded``).
"""

import json
import os
import re
import threading
from pathlib import Path
from urllib.parse import unquote

from .acceptance import _FENCE, _closes, _opens
from .pathglob import matches, reaches
from .visual import _indented_code, has_section

# The condition of a group active because the issue has the section "Viste visive".
VISUAL = 'visual'

# Inline code: a run of backticks, the code, a run of as many (CommonMark), on one line.
_CODE = re.compile(r'(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)')
# The target of an inline link or image, maybe between angle brackets, maybe with a title.
_LINK = re.compile(r'!?\[[^\]\n]*\]\(\s*(?:<([^>\n]*)>|([^\s()]+))'
                   r'(?:\s+(?:"[^"\n]*"|\'[^\'\n]*\'|\([^)\n]*\)))?\s*\)')
# The target of a link reference definition.
_DEFINITION = re.compile(r' {0,3}\[[^\]\n]+\]:\s*(?:<([^>\n]*)>|(\S+))')
# The scheme of a URL (``https:``, ``mailto:``), not a reference of line (``a.md:12``).
_SCHEME = re.compile(r'[A-Za-z][A-Za-z0-9+.-]*:(?!\d)')
# A reference of line at the end of a path: ``:12``, ``:12-30``, ``:12:5``, ``#L12-L30``.
_LINE = re.compile(r'(?::\d+(?:[-:]\d+)*|#L\d+(?:C\d+)?(?:-L?\d+(?:C\d+)?)?)$')
# The marker of a list item, with its indentation, and the spaces before its content.
_ITEM = re.compile(r'( *(?:[-+*]|\d{1,9}[.)]))( +)(?=\S)')
# An ATX heading, a thematic break, the underline of a setext heading, without the indentation.
_ATX = re.compile(r'#{1,6}(?:[ \t].*)?')
_BREAK = re.compile(r'([-*_])(?:[ \t]*\1){2,}[ \t]*')
_SETEXT = re.compile(r'(?:=+|-+)[ \t]*')
# The characters of a path the issue names.
_PATH = re.compile(r'[\w.@+\-/]+')


def _path(text, link):
    """The repository path ``text`` names, normalized (without ``./`` and the reference of
    line, a directory ending in ``/``), or None: an absolute path, a segment ``.`` or ``..``, a
    character outside ``_PATH`` (a space, ``:``, ``~``, a backslash) or, outside a ``link``, a
    name with neither ``/`` nor ``.``, which inline code holds as often as a path, unless it is
    written after ``./`` (``./Makefile``)."""
    path = _LINE.sub('', text.strip())
    explicit = path.startswith('./')
    while path.startswith('./'):
        path = path[2:]
    if not path or path.startswith('/') or not _PATH.fullmatch(path):
        return None
    directory = path.endswith('/')
    parts = path.rstrip('/').split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    if not link and not explicit and not directory and len(parts) == 1 and '.' not in path:
        return None
    return '/'.join(parts) + ('/' if directory else '')


def _target(match):
    """The repository path of the target of the link ``match``, or None: an external URL, an
    anchor of the page, an absolute path."""
    target = (match.group(1) if match.group(1) is not None else match.group(2)).strip()
    if not target or _SCHEME.match(target) or target.startswith(('/', '#')):
        return None
    target = _LINE.sub('', target)
    return _path(unquote(target.split('#', 1)[0].split('?', 1)[0]), link=True)


def _prose(body):
    """The lines of ``body`` outside its code blocks, fenced or indented (CommonMark), as
    ``_lines`` tells them apart."""
    return (line for line, prose in _lines(body) if prose)


def _lines(body):
    """Each line of ``body`` with whether it is prose, outside its code blocks, fenced or
    indented (CommonMark); a blank line is not. A line is indented code when it is indented
    four columns more than the content of the list item it is in, or four outside a list, and
    does not continue a paragraph: at the start, after a blank line, a heading, a thematic
    break, a fence or another line of the block. A fence opens and closes up to three columns
    past the content of the list item it is in (#1076), also on the line of the marker of the
    item, after it and after the markers of the items nested on that line, and its block ends
    with the item: at a line, not blank, indented less than that content. A list item ends at a
    line, after a blank
    one, indented less than its content, and at a heading, a thematic break or a fence
    indented less than its content."""
    fence, column, blank, paragraph, items = None, 0, True, False, []
    for line in body.splitlines():
        expanded = line.expandtabs(4)
        content = expanded.lstrip(' ')
        indent = len(expanded) - len(content)
        if fence is not None and not (line.strip() and indent < column):
            if _closes(_FENCE.match(expanded[column:]), fence):
                fence, blank = None, True
            yield line, False
            continue
        if fence is not None:
            fence, blank = None, True
        if not line.strip():
            blank, paragraph = True, False
            yield line, False
            continue
        while blank and items and not _indented_code(line, items[-1]):
            items.pop()
        blank, inner = False, (items[-1] if items else 0) + 4
        if not paragraph and _indented_code(line, inner):
            yield line, False
            continue
        # The content of the list item the line is in: a fence counts from there.
        container = max([c for c in items if c <= indent], default=0)
        fenced = _FENCE.match(expanded[container:])
        # A setext underline is never lazy: in a list item it takes the column of its content.
        underline = paragraph and indent >= (items[-1] if items else 0)
        block = indent < inner and bool(_opens(fenced) or _block(content, underline))
        if block:
            while items and items[-1] > indent:
                items.pop()
        if _opens(fenced):
            fence, column, paragraph = _opens(fenced), container, False
            yield line, False
            continue
        start, item = 0, None if block else _ITEM.match(expanded)
        while item:
            while items and items[-1] > start + len(item.group(1)) - len(item.group(1).lstrip()):
                items.pop()
            spaces = len(item.group(2))
            start += len(item.group(1)) + (spaces if spaces <= 4 else 1)
            items.append(start)
            rest = expanded[start:]
            block = _block(rest, False)
            # The content of the item may open a fence or another item on the same line.
            item = None if block or spaces > 4 else _ITEM.match(rest)
            if not item and not block and spaces <= 4 and _opens(_FENCE.match(rest)):
                fence, column = _opens(_FENCE.match(rest)), start
        if fence is not None:
            paragraph = False
            yield line, False
            continue
        paragraph = not block
        yield line, True


def _block(content, paragraph):
    """Whether ``content``, a line without its indentation, ends a paragraph and opens no
    other: an ATX heading, a thematic break, or, after the lines of a ``paragraph``, the
    underline of a setext heading."""
    return bool(_ATX.fullmatch(content) or _BREAK.fullmatch(content)
                or paragraph and _SETEXT.fullmatch(content))


def named_paths(title, body):
    """The repository paths the issue names in its ``title`` and ``body``, in order and without
    repeats: in inline code and in the targets of local Markdown links, as they are written,
    whether they exist or not; a directory ends in ``/``. Code blocks, external URLs and
    absolute paths name none. The comments of the issue are never read here."""
    found = []
    for line in (title or '').splitlines() + list(_prose(body or '')):
        paths, rest, last = [], [], 0
        for code in _CODE.finditer(line):
            paths.append(_path(code.group(2), link=False))
            rest.append(line[last:code.start()])
            last = code.end()
        text = ' '.join(rest + [line[last:]])
        paths += [_target(link) for link in _LINK.finditer(text)]
        definition = _DEFINITION.match(text)
        if definition:
            paths.append(_target(definition))
        found += [p for p in dict.fromkeys(paths) if p and p not in found]
    return found


def _activates(globs, path):
    """Whether one of ``globs`` matches the named ``path``, or, for a directory, a path under
    it."""
    if path.endswith('/'):
        return any(reaches(glob, path[:-1]) for glob in globs)
    return any(matches(glob, path) for glob in globs)


class Unsaved(RuntimeError):
    """The selection of an issue could not be written in ``state_dir``: no turn starts with it,
    since a restart would lose it and a later turn of the same request could get other
    groups."""


def select(groups, body, labels, title=''):
    """The groups of ``groups`` (``config.ConditionalGroup``) active on an issue with ``body``,
    the label names ``labels`` and ``title``, in configuration order, as ``{name,
    conditions}``: each condition that holds, ``visual``, ``label <name>`` or ``path <path>``,
    one for each path named that activates the group."""
    visual = named = None
    active = []
    for group in groups:
        conditions = []
        if group.visual:
            if visual is None:
                visual = has_section(body or '')
            if visual:
                conditions.append(VISUAL)
        conditions += [f'label {label}' for label in group.labels if label in labels]
        if group.paths:
            if named is None:
                named = named_paths(title, body)
            conditions += [f'path {path}' for path in named if _activates(group.paths, path)]
        if conditions:
            active.append({'name': group.name, 'conditions': conditions})
    return active


def freeze(groups, body, labels, step, title=''):
    """The selection of ``groups`` on an issue with ``body``, ``labels`` and ``title``, made at
    ``step`` (``preflight`` or ``implement``): the definitions of every group and the active
    ones."""
    return {'step': step, 'groups': [g.as_dict() for g in groups],
            'active': select(groups, body, labels, title)}


def valid(selection):
    """Whether ``selection`` has the form ``freeze`` gives it, maybe with the groups added on
    the PR (``extend``)."""
    if not isinstance(selection, dict) or not isinstance(selection.get('step'), str):
        return False
    groups, active = selection.get('groups'), selection.get('active')
    added = selection.get('added', [])
    if not all(isinstance(value, list) for value in (groups, active, added)):
        return False
    names = set()
    for group in groups:
        if (not isinstance(group, dict) or not isinstance(group.get('name'), str)
                or not isinstance(group.get('instructions'), list)
                or not all(isinstance(f, str) for f in group['instructions'])):
            return False
        names.add(group['name'])
    return all(isinstance(a, dict) and a.get('name') in names
               and isinstance(a.get('conditions'), list) and a['conditions']
               and all(isinstance(c, str) for c in a['conditions']) for a in active + added)


def _active(selection):
    """The names of the groups active in ``selection``: frozen or added on the PR."""
    return {a['name'] for a in selection['active'] + selection.get('added', [])}


def extend(selection, files, labels):
    """``selection`` with the groups of its frozen definitions that are not active yet and
    that the paths ``files`` of the diff of a PR (``paths``) or the label names ``labels`` of
    the issue and of the PR (``labels``) activate, added after those added before, as
    ``{name, conditions}``: ``label <name>`` and ``path <file>``, one for each file of the diff
    that a glob of the group matches. A group already active stays as it is, and none goes:
    the same ``selection`` when nothing is added."""
    active, added = _active(selection), []
    for group in selection['groups']:
        if group['name'] in active:
            continue
        globs = group.get('paths') or ()
        conditions = [f'label {label}' for label in group.get('labels') or () if label in labels]
        conditions += [f'path {path}' for path in files
                       if any(matches(glob, path) for glob in globs)]
        if conditions:
            added.append({'name': group['name'], 'conditions': conditions})
    if not added:
        return selection
    return dict(selection, added=selection.get('added', []) + added)


def active_groups(selection):
    """The definitions of the groups active in ``selection``, frozen or added on the PR, in
    configuration order."""
    active = _active(selection)
    return [group for group in selection['groups'] if group['name'] in active]


def instructions(selection):
    """The fragments of the active groups of ``selection``, frozen or added on the PR, in
    configuration order, without repeats."""
    found = []
    for group in active_groups(selection):
        found += [f for f in group['instructions'] if f not in found]
    return tuple(found)


def documents(group):
    """The repository files the fragments of ``group`` name (``named_paths``: in inline code
    or as the target of a local link), in order and without repeats: the documents where its
    verifiable rules are (#1076). A directory names none."""
    found = []
    for fragment in group['instructions']:
        found += [p for p in named_paths('', fragment) if not p.endswith('/') and p not in found]
    return found


# The mark of a verifiable rule (#1076): a line of its own, right below the text of the rule,
# ``Verifica: <how>`` or ``Verification: <how>``.
_VERIFY = re.compile(r'(?i)(?:verifica|verification)[ \t]*:[ \t]*\S.*')


def verifiable_rules(text):
    """The rules ``text``, a Markdown document, marks as verifiable (#1076), each with its
    whitespace collapsed and without its list markers: the lines right above a line ``Verifica:
    <how>`` (``_VERIFY``), back to a blank line, a heading or the line that opens the list item
    they are in. A line in a code block, fenced or indented, also in a list item (``_lines``),
    neither marks nor is a rule, and ends the rule above it, as a blank line does."""
    rules, lines = [], []
    for line, prose in _lines(text or ''):
        expanded = line.expandtabs(4)
        content = expanded.strip() if prose else ''
        if not content or _ATX.fullmatch(content):
            lines = []
        elif _VERIFY.fullmatch(content):
            if lines:
                rules.append(' '.join(' '.join(lines).split()))
            lines = []
        else:
            item, rest, opens = _ITEM.match(expanded), expanded, False
            while item:
                rest, opens = rest[item.end():], True
                item = _ITEM.match(rest)
            lines = [rest] if opens else lines + [content]
    return rules


# The prefix of the title of a finding of the item of a group in the review prompt (#1076).
GROUP_TITLE = 'Group {name}:'


def group_of(title, names):
    """The name among ``names`` whose prefix (``GROUP_TITLE``) starts ``title``, or None. A
    name may hold a colon, so the prefix of one can start that of another (``web`` and
    ``web:a11y``): the longest prefix that starts ``title`` wins."""
    title = (title or '').strip()
    found = [name for name in names if title.startswith(GROUP_TITLE.format(name=name))]
    return max(found, key=len, default=None)


def grounded(finding, rules, citation):
    """Whether ``finding``, a blocking finding of a group, holds as blocking (#1076): it names
    its ``file`` and a ``line``, and the ``citation`` of its ``evidence`` (``(source, path,
    quote)`` as ``integrity.parse_citation`` reads ``Citation: <document> "<text>"``, or None)
    names a document of the group, a key of ``rules`` ``{path: [rule, ...]}``, and a text that
    is literally in one of the verifiable rules of that document."""
    line = finding.get('line')
    if not (finding.get('file') or '').strip() or not isinstance(line, int) or line <= 0:
        return False
    if citation is None:
        return False
    _, path, quote = citation
    return any(quote in rule for rule in rules.get(path, ()))


def _listed(active):
    """``name (condition, …)`` of each group of ``active``."""
    return ', '.join(f'{a["name"]} ({", ".join(a["conditions"])})' for a in active)


def describe(selection):
    """The line of the log of a turn with the active groups of ``selection`` and the condition
    that activated each one: the frozen ones, then those added on the PR (``extend``)."""
    text = _listed(selection['active']) or 'none active'
    if selection.get('added'):
        text += f'; added on the PR: {_listed(selection["added"])}'
    return text


class Selections:
    """The frozen selection (``freeze``) of each issue, bound to its request, and that of each
    PR, with the groups added on it (``get_pr``, #1075). In ``state_dir``
    (``FILE``), so that a restart does not lose it; without ``state_dir``, in this process only.
    A selection that cannot be written in ``state_dir`` is not kept at all (``put`` returns
    False), and the caller starts no turn with it. A file that cannot be read counts as empty,
    and an entry that is not valid as missing. Parallel actions share it under a lock."""

    FILE = 'conditional-instructions.json'

    def __init__(self, state_dir=None):
        self._path = Path(state_dir) / self.FILE if state_dir is not None else None
        self._memory = {}
        self._lock = threading.Lock()

    def _load(self):
        if self._path is None:
            return {}
        try:
            data = json.loads(self._path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _store(self, data):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(f'.{self._path.name}.{os.getpid()}.tmp')
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + '\n', encoding='utf-8')
        os.replace(tmp, self._path)

    def _get(self, key):
        """The valid entry of ``key``, or None."""
        with self._lock:
            entry = self._memory.get(key) or self._load().get(key)
        if not isinstance(entry, dict) or not valid(entry.get('selection')):
            return None
        return entry

    def get(self, number, request):
        """The selection frozen for issue ``number`` with ``request``, or None."""
        entry = self._get(str(number))
        if entry is None or entry.get('request') != request:
            return None
        return entry['selection']

    def get_pr(self, number):
        """The selection of PR ``number`` (#1075): the one frozen for its issue, with the
        groups added on the PR (``extend``), or None."""
        entry = self._get(f'pr-{number}')
        return None if entry is None else entry['selection']

    def put(self, number, request, selection):
        """Freeze ``selection`` for issue ``number`` with ``request``, in place of any before.
        False when it could not be written in ``state_dir``: then it is not kept, not even in
        this process, so that no turn runs on a selection a restart would lose."""
        return self._put(str(number), {'request': request, 'selection': selection})

    def put_pr(self, number, selection):
        """Keep ``selection`` for PR ``number``, in place of any before, as ``put`` does."""
        return self._put(f'pr-{number}', {'selection': selection})

    def _put(self, key, entry):
        with self._lock:
            if self._path is None:
                self._memory[key] = entry
                return True
            try:
                data = self._load()
                data[key] = entry
                self._store(data)
            except (OSError, TypeError, ValueError):
                return False
            return True
