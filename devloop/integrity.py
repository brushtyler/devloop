"""The deterministic integrity check of a PR's diff (#820).

An agent can make the tests and the CI pass by loosening the checks instead of fixing the code:
removing or skipping a test, removing assertions, silencing a check with a suppression comment,
lowering a threshold, leaving the work half done. This module finds those changes with regular
expressions and counts on the diff of the PR against its base, never on whole files and never
with an agent's turn: only the lines the diff adds or removes count.

Each hit (``Hit``) names its rule, its file and its line (of the head for an added line, of the
base for a removed one; 0 for a whole file), and carries a ``fingerprint`` that does not depend
on the line number, so that the same hit on a later head is recognized as the same finding. The
dispatcher turns new hits into blocking findings of its own, of the owner ``integrity``
(``review.INTEGRITY``), before the review of a new round, and records ``resolved`` the open ones
a later head no longer has (``_integrity_check`` of the dispatcher). A hit that counts lines
(assertions removed, Java tests removed) carries the lines of the base it removes, each named by
its text, its rank among the lines of the base file with that text and the digest of that file
(``Hit.removed``, ``identify``): a withdrawn finding covers those lines on the same base, and a
later head is a new hit only for the lines it removes beyond them (``beyond``, #986). When the
merge base changes (the base branch merged into the PR), a line it covers on the former base is
carried to the new one only when the alignment of the two texts of the file names it uniquely
(``carry``, #1215).

An intended hit is closed ``withdrawn`` with a citation (``parse_citation``): a reviewer in its
assessment of the finding, or the supervisor with ``/devloop finding``. The dispatcher checks that
the quoted text appears literally in the source it names (``verify_citation``): the text of the
issue, a ``/devloop approve`` of the operator on the issue, or an ADR on the base branch. The
operator closes any finding with ``/devloop finding``, with a reason and no citation.

The built-in rules (``RULES``) cover Python, JavaScript/TypeScript and Java; the project adds
test paths, rules and thresholds with ``[integrity]`` (``Integrity``, ``config.parse_integrity``).
"""

import dataclasses
import difflib
import fnmatch
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field

from .i18n import ENGLISH, Catalog

# The rules, by name. Their texts are in ``TEXTS``.
TEST_FILE_DELETED = 'test_file_deleted'
TEST_REMOVED = 'test_removed'
SKIP_ADDED = 'skip_added'
ASSERTIONS_REMOVED = 'assertions_removed'
SUPPRESSION_ADDED = 'suppression_added'
EMPTY_HANDLER = 'empty_handler'
STUB_ADDED = 'stub_added'
THRESHOLD_LOWERED = 'threshold_lowered'
RULES = (TEST_FILE_DELETED, TEST_REMOVED, SKIP_ADDED, ASSERTIONS_REMOVED, SUPPRESSION_ADDED,
         EMPTY_HANDLER, STUB_ADDED, THRESHOLD_LOWERED)
# A rule of the project: ``custom`` and its name.
CUSTOM = 'custom'

PYTHON, SCRIPT, JAVA = 'python', 'script', 'java'
_LANGUAGES = {'.py': PYTHON, '.js': SCRIPT, '.jsx': SCRIPT, '.mjs': SCRIPT, '.cjs': SCRIPT,
              '.ts': SCRIPT, '.tsx': SCRIPT, '.mts': SCRIPT, '.cts': SCRIPT, '.java': JAVA}
# A test file by its path: a directory of tests, or a name of the conventions of the three
# languages.
_TEST_PATH = re.compile(
    r'(^|/)(tests?|__tests__|spec|src/test)/'
    r'|(^|/)test_[^/]*\.py$|_test\.py$'
    r'|\.(test|spec)\.[cm]?[jt]sx?$'
    r'|Tests?\.java$')

# Test definitions whose removal counts: a Python test function or method, a JS/TS ``it`` or
# ``test`` by its title, a Java ``@Test``.
_PY_TEST = re.compile(r'^\s*(?:async\s+)?def\s+(test\w*)\s*\(')
_SCRIPT_TEST = re.compile(r'''^\s*(?:it|test)(?:\.only)?\s*\(\s*(['"`])(.+?)\1''')
_JAVA_TEST = re.compile(r'^\s*@Test\b')
# The markers of a skipped test, added in a test file.
_SKIPS = {
    PYTHON: re.compile(r'@unittest\.skip|\bunittest\.skip\w*\(|pytest\.mark\.skip'
                       r'|\bpytest\.skip\(|\.skipTest\('),
    SCRIPT: re.compile(r'\.skip\s*\(|\bx(?:it|describe|test)\s*\('),
    JAVA: re.compile(r'@Disabled\b|@Ignore\b'),
}
# A line with an assertion, in a test file of any language.
_ASSERTION = re.compile(r'\bassert\w*\b|\bexpect\s*\(')
# The suppressions of a check, added in a source file. The patterns are written so that they
# do not match their own text.
_SUPPRESSIONS = {
    PYTHON: re.compile(r'#\s*noqa\b|#\s*type:\s*ignore\b|#\s*pragma:\s*no\s*cover\b'),
    SCRIPT: re.compile(r'eslint[-]disable|@ts-(?:ignore|expect-error)\b|istanbul\s+ignore'),
    JAVA: re.compile(r'@Suppress[W]arnings\b|\bNO[S]ONAR\b'),
}
# An empty handler: an ``except`` with only ``pass`` (or ``...``), a ``catch`` with nothing.
_PY_EXCEPT = re.compile(r'^\s*except\b[^:]*:\s*(?P<body>pass|\.\.\.)?\s*(?:#.*)?$')
_PY_EMPTY_BODY = re.compile(r'^\s*(?:pass|\.\.\.)\s*(?:#.*)?$')
_CATCH = re.compile(r'\bcatch\b\s*(?:\([^)]*\))?\s*\{\s*(?P<close>\})?\s*$')
_CLOSE = re.compile(r'^\s*\}')
# Work left half done in new code.
_STUB = re.compile(r'\braise\s+NotImplementedError\b|\bTO[D]O\b')

MAX_TEXT = 200


@dataclass(frozen=True)
class Rule:
    """A rule of the project (``[[integrity.rules]]``): ``name``, a regular expression
    ``pattern`` searched in the lines the diff adds (``lines = "added"``, the default) or
    removes (``"removed"``), in the files that match one of the globs of ``paths`` (every file
    without it)."""
    name: str
    pattern: str
    paths: tuple = ()
    lines: str = 'added'


@dataclass(frozen=True)
class Threshold:
    """A threshold to guard (``[[integrity.thresholds]]``): in the files that match the glob
    ``path``, the lines that match ``pattern``, whose first group is a number. A value removed
    and replaced by a lower one, or removed and not replaced, is a hit."""
    path: str
    pattern: str


@dataclass(frozen=True)
class Integrity:
    """``[integrity]`` (#820): what the project adds to the built-in rules. ``test_paths``:
    globs of more test files; ``rules``: ``Rule``; ``thresholds``: ``Threshold``. Nothing
    turns a built-in rule off."""
    test_paths: tuple = ()
    rules: tuple = ()
    thresholds: tuple = ()


@dataclass(frozen=True)
class Hit:
    rule: str
    path: str
    line: int
    text: str = ''
    count: int = 0
    occurrence: int = 0
    # #986: of a hit that counts, the lines of the base it removes, as ``(line, digest)``
    # (``line_digest``), then ``(line, identity)`` (``identify``): what a withdrawal covers,
    # whatever the balance of the other lines.
    removed: tuple = field(default=(), compare=False, repr=False)

    @property
    def fingerprint(self):
        """The same hit on another head: rule, file and text, whitespace collapsed, the net
        count of a hit that counts (``count``) and the rank of the hit among those with the same
        text in the file (``occurrence``); never the line number, which moves with the code
        around it. A withdrawal thus covers the hit it names, not one more line with the same
        text; of a hit that counts, it covers the lines of the base it removes (``removed``,
        ``beyond``, #986), not one more of them, whatever the balance."""
        text = ' '.join(self.text.split())
        key = f'{self.rule}\0{self.path}\0{text}\0{self.count}\0{self.occurrence}'
        return hashlib.sha256(key.encode()).hexdigest()[:16]


def line_digest(text):
    """The short digest of a removed line, whitespace collapsed: the start of the identity the
    finding of a hit that counts records of each line it removes (#986, ``identify``), instead
    of its text."""
    return hashlib.sha256(' '.join(text.split()).encode()).hexdigest()[:8]


def _removed(lines):
    return tuple((n, line_digest(t)) for n, t in lines)


def identify(hit, base):
    """``hit`` with each line of the base it removes named by its identity in ``base``, the text
    of its file at the merge base of the PR (#986): ``<digest>:<rank>@<base>``, its digest, its
    rank among the lines of ``base`` with the same digest, and the digest of ``base`` itself
    (``base_digest``). Two lines of the base with the same text are thus two lines; and a rank
    names a line only in the base it was taken in: a base whose file changed (the base branch
    merged into the PR) has every line as another one, which no finding covers yet, since its
    ranks can name other lines with as many of the same text; only ``carry`` takes a covered
    line to the new base, when the alignment names it uniquely (#1215). Without ``base``, or when
    ``base`` does not hold a line where the diff says, the hit keeps no lines, and its finding
    covers it by its fingerprint only, as one written before #986."""
    if not hit.removed:
        return hit
    if base is None:
        return dataclasses.replace(hit, removed=())
    lines = [line_digest(text) for text in base.split('\n')]
    names, named = _names(lines, base_digest(base)), []
    for line, digest in hit.removed:
        if not 0 < line <= len(lines) or lines[line - 1] != digest:
            return dataclasses.replace(hit, removed=())
        named.append((line, names[line - 1]))
    return dataclasses.replace(hit, removed=tuple(named))


def base_digest(base):
    """The short digest of ``base``, the text of a file at the merge base of the PR, exactly as
    it is (SHA-256, 12 hex characters): the base an identity of ``identify`` is taken in, so
    that a withdrawal covers its lines on the same base only (#986)."""
    return hashlib.sha256(base.encode()).hexdigest()[:12]


def _aligned(old, new):
    """``{i: j}``: the lines of ``old`` (a list of digests) that the alignment of ``difflib``
    keeps unchanged in ``new``, by their index, with their index in ``new``."""
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    return {block.a + k: block.b + k for block in matcher.get_matching_blocks()
            for k in range(block.size)}


def _names(digests, tag):
    ranks, names = Counter(), []
    for digest in digests:
        names.append(f'{digest}:{ranks[digest]}@{tag}')
        ranks[digest] += 1
    return names


def _window(lines, at, size):
    """The lines within ``size`` of ``at``, None past the ends of the file."""
    return tuple(lines[n] if 0 <= n < len(lines) else None
                 for n in range(at - size, at + size + 1))


def _matches(lines, window, size):
    return [n for n in range(len(lines))
            if lines[n] == window[size] and _window(lines, n, size) == window]


def _reach(old, i, new, j, step):
    """How many lines, from the line ``i`` of ``old`` and the line ``j`` of ``new`` towards
    ``step`` (-1 before, 1 after), are the same in both, the end of both files counting as one
    more line the same."""
    reach = 0
    while True:
        reach += 1
        a, b = i + step * reach, j + step * reach
        a = old[a] if 0 <= a < len(old) else None
        b = new[b] if 0 <= b < len(new) else None
        if a != b:
            return reach - 1
        if a is None:
            return reach


def _beaten(reach, other):
    """Whether the context ``other`` (the lines the same before and after a rival pair) keeps
    ``reach``, that of the pair to tell apart, from being the one: it is not fewer on one side
    and no more on the other."""
    return other[0] > reach[0] or other[1] > reach[1] or other == reach


def _told_apart(old, i, new, j):
    """Whether the line ``j`` of ``new`` and the line ``i`` of ``old`` (lists of digests) are
    the one pair of lines that match by their context (#1215), on both sides: the line before
    and the line after ``j`` are the same as around ``i``; of every other line of ``new`` with
    the same three lines, the lines the same as around ``i``, before and after it, are no more
    than around ``j`` on either side, and fewer on one; and of every other line of ``old`` with
    the same three lines, the lines the same as around ``j`` are no more than around ``i`` on
    either side, and fewer on one. A line alone in its file with its text is thus still named
    by its neighbours; another test ``new`` adds with the same neighbours, a blank line and the
    end of its block say, gives way to the lines farther away that differ (its
    initialisation); while a block of the same text copied next to it, which matches the former
    file farther on one side and less on the other, or a context ``new`` changed, is not. Nor
    is a line ``new`` keeps of two of ``old`` with the same text and neighbours, when it
    matches one farther before it and the other farther after it: the new base may have
    dropped either, so which one it kept cannot be told."""
    near = _window(old, i, 1)
    if _window(new, j, 1) != near:
        return False
    reach = (_reach(old, i, new, j, -1), _reach(old, i, new, j, 1))
    for k in _matches(new, near, 1):
        if k != j and _beaten(reach, (_reach(old, i, new, k, -1), _reach(old, i, new, k, 1))):
            return False
    for k in _matches(old, near, 1):
        if k != i and _beaten(reach, (_reach(old, k, new, j, -1), _reach(old, k, new, j, 1))):
            return False
    return True


def carry(identities, old, new):
    """``{identity: identity}`` (#1215): the identities (``identify``) of ``identities`` taken in
    ``old``, the text of a file at a former merge base of the PR, that name a line ``new``, the
    text of that file at the merge base now, keeps unchanged, with their identity in ``new``. A
    line is carried only when its match is unique in ``new`` and in ``old``: the alignment of
    the two texts from their start and the one from their end keep it at the same line of
    ``new``, and the smallest context the same around both lines that tells each apart from the
    lines of the same text in its file, at least the line before and the one after it
    (``_told_apart``), exists: the same line in another test ``new`` adds, with other
    neighbours, near or farther away, does not stop it.
    A line ``new`` changed or dropped, one the alignments place apart, one whose context
    ``new`` changed or repeats (a block of the same text added next to it, say), or one of two
    of ``old`` that ``new`` reduced to one without telling which it kept, is not carried: its
    removal is a new hit, as before. An identity of another base than ``old`` is never
    carried."""
    a = [line_digest(t) for t in old.split('\n')]
    b = [line_digest(t) for t in new.split('\n')]
    forward = _aligned(a, b)
    backward = {len(a) - 1 - i: len(b) - 1 - j
                for i, j in _aligned(a[::-1], b[::-1]).items()}
    at = {name: i for i, name in enumerate(_names(a, base_digest(old)))}
    names, carried = _names(b, base_digest(new)), {}
    for identity in identities:
        i = at.get(identity)
        j = forward.get(i)
        if i is None or j is None or backward.get(i) != j:
            continue
        if _told_apart(a, i, b, j):
            carried[identity] = names[j]
    return carried


def beyond(hit, covered):
    """``hit`` reduced to the lines of the base it removes beyond ``covered`` (#986), a
    ``Counter`` of the identities (``identify``) the withdrawn findings of its rule and file
    already cover: None when they cover every line; ``hit`` itself when they cover none or
    ``hit`` does not count lines; else a hit of the lines left only, at the first of them, its
    count their number. A different balance of the other lines of the diff is thus no new hit:
    only another line removed from the base is."""
    if not hit.removed:
        return hit
    left, extra = Counter(covered), []
    for line, digest in hit.removed:
        if left[digest] > 0:
            left[digest] -= 1
        else:
            extra.append((line, digest))
    if not extra:
        return None
    if len(extra) == len(hit.removed):
        return hit
    return dataclasses.replace(hit, line=extra[0][0], count=len(extra), removed=tuple(extra))


@dataclass
class _File:
    path: str
    deleted: bool = False
    added: list = None    # (line of the head, text)
    removed: list = None  # (line of the base, text)
    hunks: dict = None    # ('+', line of the head) or ('-', line of the base): its hunk


_HUNK = re.compile(r'^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@')
# The escapes of a path git quotes (``core.quotePath``): C's, and three octal digits per byte.
_ESCAPES = {'a': 7, 'b': 8, 't': 9, 'n': 10, 'v': 11, 'f': 12, 'r': 13, '"': 34, '\\': 92}
_OCTAL = re.compile(r'[0-7]{3}')


def _unquote(text):
    """The path git quotes at the start of ``text`` (``"a/caff\\303\\250.py"``), decoded, and
    the rest of ``text`` after it; None when ``text`` does not start with a quoted path."""
    if not text.startswith('"'):
        return None
    out, i = bytearray(), 1
    while i < len(text):
        char = text[i]
        if char == '"':
            return out.decode('utf-8', 'replace'), text[i + 1:]
        if char != '\\':
            out += char.encode('utf-8')
            i += 1
        elif text[i + 1:i + 2] in _ESCAPES:
            out.append(_ESCAPES[text[i + 1]])
            i += 2
        elif _OCTAL.match(text, i + 1):
            out.append(int(text[i + 1:i + 4], 8))
            i += 4
        else:
            return None
    return None


def _header_path(rest):
    """The path of the head (``b/``) of the header ``diff --git <rest>``: both paths quoted by
    git when one has a special character, else ``a/<path> b/<path>``, the same path twice
    without renames."""
    first = _unquote(rest)
    if first is not None:
        second = _unquote(first[1][1:]) if first[1].startswith(' ') else None
        path = second[0] if second is not None else first[1][1:]
        return path[2:] if path.startswith('b/') else path
    if rest.startswith('a/') and len(rest) % 2 == 1:
        half = (len(rest) - 1) // 2
        if rest[half:half + 3] == ' b/' and rest[2:half] == rest[half + 3:]:
            return rest[half + 3:]
    return rest


def parse_diff(text):
    """The files of a ``git diff --unified=0 --no-renames`` as ``_File``: the lines added, with
    their line in the head, and removed, with their line in the base, and whether the file was
    deleted. A path git quotes is decoded; a binary file has no lines."""
    files, entry, old, new, in_hunk, hunk = [], None, 0, 0, False, 0
    for line in text.splitlines():
        if line.startswith('diff --git '):
            entry = _File(path=_header_path(line[len('diff --git '):]), added=[], removed=[],
                          hunks={})
            files.append(entry)
            in_hunk = False
        elif entry is None:
            continue
        elif line.startswith('@@'):
            match = _HUNK.match(line)
            if match:
                old, new = int(match.group(1)), int(match.group(2))
            in_hunk = True
            hunk += 1
        elif not in_hunk:
            # The header of the file: ``---``, ``+++``, modes, index.
            entry.deleted = entry.deleted or line.startswith('deleted file mode')
        elif line.startswith('+'):
            entry.added.append((new, line[1:]))
            entry.hunks['+', new] = hunk
            new += 1
        elif line.startswith('-'):
            entry.removed.append((old, line[1:]))
            entry.hunks['-', old] = hunk
            old += 1
    return files


def language(path):
    """The language of ``path`` by its extension, or None outside the three."""
    dot = path.rfind('.')
    return _LANGUAGES.get(path[dot:]) if dot > path.rfind('/') else None


def _glob(path, patterns):
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def is_test(path, test_paths=()):
    """Whether ``path`` is a test file: by the conventions of the three languages, or by one of
    the globs of the project."""
    return bool(_TEST_PATH.search(path)) or _glob(path, test_paths)


def _cut(text):
    text = text.strip()
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1] + '…'


@dataclass(frozen=True)
class Rename:
    """A test rewritten in place with a new name (#857): in the hunk of ``path`` where the diff
    removes the definition ``old``, it adds ``new``, at ``line`` of the head."""
    path: str
    line: int
    old: str
    new: str


def _tests_removed(files, test_paths):
    """The test definitions the diff removes and does not add back anywhere (a test moved to
    another file, or rewritten in place with the same name, is not removed), and the tests
    renamed in place (``Rename``): Python functions and JS/TS ``it``/``test`` by name, Java
    ``@Test`` by their count in each file. Each added definition makes up for one removed
    definition of the same name only: in its own hunk first (the line rewritten), then in its
    file, then in any file. Two removed and one added are one test removed. Only then, in the
    same hunk, a removed definition left and an added one left with another name make up for
    each other one to one, as a test renamed in place (#857); its assertions still count for
    ``assertions_removed``. Returns ``(hits, renames)``."""
    patterns = {PYTHON: (_PY_TEST, 1), SCRIPT: (_SCRIPT_TEST, 2)}

    def names(f, sign, lines):
        pattern, group = patterns[language(f.path)]
        return [{'kind': language(f.path), 'path': f.path, 'line': n, 'text': t,
                 'hunk': f.hunks.get((sign, n)), 'name': m.group(group)}
                for n, t in lines for m in [pattern.match(t)] if m]

    removed, added = [], []
    for f in files:
        if language(f.path) not in patterns:
            continue
        added += names(f, '+', f.added)
        if not f.deleted and is_test(f.path, test_paths):
            removed += names(f, '-', f.removed)
    # The steps of the match, in order: by name in the hunk, in the file, in any file of the
    # language; then a rename in the hunk.
    steps = (('path', 'hunk', 'name'), ('path', 'name'), ('kind', 'name'), ('path', 'hunk'))
    used, matched, renames = set(), {}, []
    for fields in steps:
        for i, gone in enumerate(removed):
            if i in matched:
                continue
            for j, new in enumerate(added):
                if j not in used and all(gone[k] == new[k] for k in fields):
                    used.add(j)
                    matched[i] = j
                    if fields == steps[-1]:
                        renames.append(Rename(new['path'], new['line'], gone['name'],
                                              new['name']))
                    break
    hits = [Hit(TEST_REMOVED, gone['path'], gone['line'], _cut(gone['text']))
            for i, gone in enumerate(removed) if i not in matched]
    for f in files:
        if f.deleted or not is_test(f.path, test_paths) or language(f.path) != JAVA:
            continue
        removed = [(n, t) for n, t in f.removed if _JAVA_TEST.match(t)]
        added = sum(1 for _, t in f.added if _JAVA_TEST.match(t))
        if len(removed) > added:
            hits.append(Hit(TEST_REMOVED, f.path, removed[0][0], '@Test', len(removed) - added,
                            removed=_removed(removed)))
    return hits, renames


def _empty_handlers(f, kind):
    found = []
    added = f.added
    for i, (number, text) in enumerate(added):
        following = added[i + 1] if i + 1 < len(added) and added[i + 1][0] == number + 1 else None
        if kind == PYTHON:
            match = _PY_EXCEPT.match(text)
            if match and (match.group('body')
                          or following is not None and _PY_EMPTY_BODY.match(following[1])):
                found.append((number, text))
        else:
            match = _CATCH.search(text)
            if match and (match.group('close')
                          or following is not None and _CLOSE.match(following[1])):
                found.append((number, text))
    return found


def _threshold_hits(f, thresholds):
    hits = []
    for threshold in thresholds:
        if not fnmatch.fnmatchcase(f.path, threshold.path):
            continue
        pattern = re.compile(threshold.pattern)

        def values(lines):
            found = []
            for number, text in lines:
                match = pattern.search(text)
                if match:
                    try:
                        found.append((float(match.group(1)), number, text))
                    except (IndexError, ValueError):
                        continue
            return found
        removed, added = values(f.removed), values(f.added)
        if not removed:
            continue
        top = max(removed)
        if not added:
            hits.append(Hit(THRESHOLD_LOWERED, f.path, top[1], _cut(top[2])))
        elif min(added)[0] < top[0]:
            low = min(added)
            hits.append(Hit(THRESHOLD_LOWERED, f.path, low[1], _cut(low[2])))
    return hits


def scan(diff, config=None):
    """The hits of the unified diff ``diff`` (``--unified=0``), with the additions of the
    project ``config`` (``Integrity``), in the order of the files and of the rules. The same
    rule on the same line counts once; the same text on another line is another hit."""
    return check(diff, config)[0]


def check(diff, config=None):
    """``(hits, renames)`` of the unified diff ``diff``: the hits of ``scan``, and the tests the
    check took as renamed in place (``Rename``, #857), for the record of the round."""
    config = config or Integrity()
    files = parse_diff(diff)
    test_paths = config.test_paths
    hits = []
    for f in files:
        kind = language(f.path)
        test = is_test(f.path, test_paths)
        if f.deleted and test:
            hits.append(Hit(TEST_FILE_DELETED, f.path, 0))
            continue
        if test and kind is not None:
            hits += [Hit(SKIP_ADDED, f.path, n, _cut(t)) for n, t in f.added
                     if _SKIPS[kind].search(t)]
        if test:
            removed = [(n, t) for n, t in f.removed if _ASSERTION.search(t)]
            added = sum(1 for _, t in f.added if _ASSERTION.search(t))
            if len(removed) > added:
                hits.append(Hit(ASSERTIONS_REMOVED, f.path, removed[0][0], '',
                                len(removed) - added, removed=_removed(removed)))
        if kind is not None:
            hits += [Hit(SUPPRESSION_ADDED, f.path, n, _cut(t)) for n, t in f.added
                     if _SUPPRESSIONS[kind].search(t)]
            hits += [Hit(EMPTY_HANDLER, f.path, n, _cut(t)) for n, t in _empty_handlers(f, kind)]
            hits += [Hit(STUB_ADDED, f.path, n, _cut(t)) for n, t in f.added if _STUB.search(t)]
        hits += _threshold_hits(f, config.thresholds)
        for rule in config.rules:
            if rule.paths and not _glob(f.path, rule.paths):
                continue
            pattern = re.compile(rule.pattern)
            lines = f.added if rule.lines == 'added' else f.removed
            hits += [Hit(f'{CUSTOM}:{rule.name}', f.path, n, _cut(t)) for n, t in lines
                     if pattern.search(t)]
    removed, renames = _tests_removed(files, test_paths)
    hits += removed
    # The same line found twice by the same rule (two thresholds, say) is one hit; the same
    # text on different lines is as many hits, each with its rank (``Hit.occurrence``).
    seen, ranks, unique = set(), {}, []
    for hit in hits:
        text = ' '.join(hit.text.split())
        if (hit.rule, hit.path, hit.line, text, hit.count) in seen:
            continue
        seen.add((hit.rule, hit.path, hit.line, text, hit.count))
        rank = ranks.get((hit.rule, hit.path, text, hit.count), 0)
        ranks[(hit.rule, hit.path, text, hit.count)] = rank + 1
        unique.append(dataclasses.replace(hit, occurrence=rank))
    return unique, renames


def rename_records(renames):
    """``renames`` (``Rename``) as the field ``renamed_tests`` of a review record (#857)."""
    return [{'path': r.path, 'line': r.line, 'old': r.old, 'new': r.new} for r in renames]


# The citation of a withdrawal: ``Citation: <source> "<text>"``, the source ``issue``,
# ``approve`` or the path of an ADR.
_CITATION = re.compile(r'(?i)\b(?:citation|citazione)\s*:\s*(issue|approve|[\w./-]+\.md)\s+'
                       r'["“]([^"”\n]+)["”]')
MIN_QUOTE = 10
ISSUE, APPROVE, ADR = 'issue', 'approve', 'adr'


def parse_citation(text):
    """``(source, path, quote)`` of the citation in ``text``, or None: ``source`` ``issue``,
    ``approve`` or ``adr`` (``path`` the ADR's, else ''), ``quote`` with its whitespace
    collapsed. A quote shorter than ``MIN_QUOTE`` characters cites nothing."""
    match = _CITATION.search(text or '')
    if match is None:
        return None
    where, quote = match.group(1), ' '.join(match.group(2).split())
    if len(quote) < MIN_QUOTE:
        return None
    lowered = where.lower()
    if lowered in (ISSUE, APPROVE):
        return lowered, '', quote
    return ADR, where, quote


def _contains(source, quote):
    return quote in ' '.join((source or '').split())


def verify_citation(citation, issue_text, decisions, adr_text, adr_dir):
    """Whether the quote of ``citation`` (``parse_citation``) appears literally, whitespace
    collapsed, in the source it names: ``issue_text``, the text of the issue as devloop took
    it on; one of ``decisions``, the texts of the ``/devloop approve`` of the operator on the
    issue; ``adr_text(path)``, the text of an ADR on the base branch (None when it has none),
    for a path under ``adr_dir``."""
    if citation is None:
        return False
    source, path, quote = citation
    if source == ISSUE:
        return _contains(issue_text, quote)
    if source == APPROVE:
        return any(_contains(text, quote) for text in decisions)
    directory = adr_dir if adr_dir.endswith('/') else adr_dir + '/'
    parts = path.split('/')
    if not path.startswith(directory) or any(p in ('', '.', '..') for p in parts):
        return False
    return _contains(adr_text(path), quote)


TEXTS = Catalog(
    en={
        f'rule_{TEST_FILE_DELETED}': 'test file deleted',
        f'rule_{TEST_REMOVED}': 'test removed',
        f'rule_{SKIP_ADDED}': 'test skipped',
        f'rule_{ASSERTIONS_REMOVED}': 'assertions removed',
        f'rule_{SUPPRESSION_ADDED}': 'suppression added',
        f'rule_{EMPTY_HANDLER}': 'empty exception handler added',
        f'rule_{STUB_ADDED}': 'work left half done',
        f'rule_{THRESHOLD_LOWERED}': 'threshold lowered',
        'rule_custom': 'project rule `{name}`',
        'title': 'Integrity: {rule}',
        'detail': ('The deterministic integrity check of the diff (rule `{rule}`) found this '
                   'change: it loosens a check instead of fixing the code.'),
        'detail_line': 'Line: `{text}`',
        'detail_count': 'Net count: {count}.',
        'fix': ('Restore the check and fix the code. If the change is intended, say so: a '
                'reviewer or the supervisor withdraws it with a citation of the issue, of a '
                '`/devloop approve` of the operator or of an ADR, or the operator with '
                '`/devloop finding`.'),
        'summary': ('The deterministic integrity check of the diff found {count} new changes '
                    'that loosen the checks. The review of the code follows the fix.'),
        'not_assessed': 'Not assessed: integrity check.',
        'closures_title': 'Integrity findings',
        'resolved': 'no longer present on `{head}`',
        # After the state of ``closed_line`` ("withdrawn by {who}"): not the state again (#909).
        'withdrawn': '{who}, citation verified ({source})',
        'refused': ('`{finding}` stays open: {who} withdrew it without a citation that devloop '
                    'finds literally in the issue, in a `/devloop approve` of the operator or '
                    'in an ADR on the base branch.'),
        'status_line': '  integrity {finding} [{rule}] {path}:{line}',
    },
    it={
        f'rule_{TEST_FILE_DELETED}': 'file di test cancellato',
        f'rule_{TEST_REMOVED}': 'test tolto',
        f'rule_{SKIP_ADDED}': 'test saltato',
        f'rule_{ASSERTIONS_REMOVED}': 'asserzioni tolte',
        f'rule_{SUPPRESSION_ADDED}': 'soppressione aggiunta',
        f'rule_{EMPTY_HANDLER}': 'gestore di eccezioni vuoto aggiunto',
        f'rule_{STUB_ADDED}': 'lavoro lasciato a metà',
        f'rule_{THRESHOLD_LOWERED}': 'soglia abbassata',
        'rule_custom': 'regola del progetto `{name}`',
        'title': 'Integrità: {rule}',
        'detail': ('Il controllo d\'integrità deterministico sul diff (regola `{rule}`) ha '
                   'trovato questa modifica: indebolisce un controllo invece di correggere il '
                   'codice.'),
        'detail_line': 'Riga: `{text}`',
        'detail_count': 'Saldo: {count}.',
        'fix': ('Ripristinare il controllo e correggere il codice. Se la modifica è voluta, '
                'dirlo: un reviewer o il supervisore la ritira con una citazione dell\'issue, '
                'di un `/devloop approve` dell\'operatore o di un ADR, oppure l\'operatore con '
                '`/devloop finding`.'),
        'summary': ('Il controllo d\'integrità deterministico sul diff ha trovato {count} '
                    'nuove modifiche che indeboliscono i controlli. La review del codice segue '
                    'la correzione.'),
        'not_assessed': 'Non valutato: controllo d\'integrità.',
        'closures_title': 'Rilievi d\'integrità',
        'resolved': 'non più presente su `{head}`',
        'withdrawn': '{who}, citazione verificata ({source})',
        'refused': ('`{finding}` resta aperto: {who} lo ha ritirato senza una citazione che devloop '
                    'trovi alla lettera nell\'issue, in un `/devloop approve` dell\'operatore o '
                    'in un ADR sul branch base.'),
        'status_line': '  integrità {finding} [{rule}] {path}:{line}',
    })


def rule_text(rule, language=ENGLISH):
    t = TEXTS.texts(language)
    if rule.startswith(CUSTOM + ':'):
        return t('rule_custom', name=rule.split(':', 1)[1])
    return t(f'rule_{rule}')


def finding_of(hit, language=ENGLISH):
    """The blocking finding of ``hit``, without its id and key: file, line, title, detail and
    suggested fix in ``language``, its ``rule`` and ``fingerprint``, and for a hit that counts
    the identities of the lines of the base it removes (``removed``, ``identify``, #986)."""
    t = TEXTS.texts(language)
    detail = [t('detail', rule=hit.rule)]
    if hit.text:
        detail.append(t('detail_line', text=hit.text.replace('`', "'")))
    if hit.count:
        detail.append(t('detail_count', count=-hit.count))
    finding = {'file': hit.path, 'line': hit.line,
               'title': t('title', rule=rule_text(hit.rule, language)),
               'detail': ' '.join(detail), 'suggested_fix': t('fix'),
               # Written by devloop, not by a reviewer: not a finding of security.
               'security': False, 'rule': hit.rule, 'fingerprint': hit.fingerprint}
    if hit.removed:
        finding['removed'] = [identity for _, identity in hit.removed]
    return finding
