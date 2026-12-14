"""Globs of repository paths (#1078): the syntax of ``paths`` in ``[[prompts.conditional]]``.

A glob is a relative POSIX path, its segments separated by ``/``. Within a segment ``*`` matches
any run of characters and ``?`` one character, never a ``/``; ``[...]`` is a class of
characters (``[!...]`` its complement), as in ``fnmatch``. ``**`` as a whole segment crosses
zero or more directories: ``apps/web/**`` matches ``apps/web`` itself and every path under it,
``**/*.css`` every ``.css`` file. Matching is case-sensitive.

``check`` refuses, at startup, an empty glob, an absolute one, a backslash, an empty segment
(``a//b``, a trailing ``/``), a segment ``.`` or ``..``, ``**`` within a segment (``a**``) and a
class whose bracket is not closed.
"""

import fnmatch

GLOBSTAR = '**'


class GlobError(ValueError):
    """A glob that ``check`` refuses."""


def _closed(segment):
    """Whether every ``[`` of ``segment`` opens a class that a ``]`` closes (``fnmatch``: a
    ``!`` after the bracket negates it, and a ``]`` right after the bracket, or after the ``!``,
    is a character of the class)."""
    i = 0
    while i < len(segment):
        if segment[i] == '[':
            j = i + 1
            if j < len(segment) and segment[j] == '!':
                j += 1
            if j < len(segment) and segment[j] == ']':
                j += 1
            j = segment.find(']', j)
            if j < 0:
                return False
            i = j
        i += 1
    return True


def check(pattern):
    """The segments of the glob ``pattern``; ``GlobError`` when it is not valid."""
    if not isinstance(pattern, str) or not pattern:
        raise GlobError('expected a non-empty glob')
    if '\\' in pattern:
        raise GlobError(f'{pattern!r} has a backslash: paths are POSIX, separated by "/"')
    if pattern.startswith('/'):
        raise GlobError(f'{pattern!r} is absolute: paths are relative to the repository')
    segments = pattern.split('/')
    for segment in segments:
        if not segment:
            raise GlobError(f'{pattern!r} has an empty segment: for a directory and what is '
                            f'under it write {pattern.rstrip("/") + "/**"!r}')
        if segment in ('.', '..'):
            raise GlobError(f'{pattern!r} has the segment {segment!r}')
        if GLOBSTAR in segment and segment != GLOBSTAR:
            raise GlobError(f'{pattern!r} has "**" within the segment {segment!r}: "**" is a '
                            'whole segment')
        if not _closed(segment):
            raise GlobError(f'{pattern!r} has a class "[" that is not closed')
    return tuple(segments)


def _states(segments, parts):
    """The positions of ``segments`` reachable after matching ``parts`` from the start, each
    followed by the ``**`` that may match nothing."""
    def close(states):
        found, todo = set(states), list(states)
        while todo:
            i = todo.pop()
            if i < len(segments) and segments[i] == GLOBSTAR and i + 1 not in found:
                found.add(i + 1)
                todo.append(i + 1)
        return found

    states = close({0})
    for part in parts:
        step = set()
        for i in states:
            if i == len(segments):
                continue
            if segments[i] == GLOBSTAR:
                step.add(i)
            elif fnmatch.fnmatchcase(part, segments[i]):
                step.add(i + 1)
        states = close(step)
        if not states:
            break
    return states


def matches(pattern, path):
    """Whether the glob ``pattern`` (valid for ``check``) matches the relative ``path``."""
    segments = check(pattern)
    return len(segments) in _states(segments, path.split('/'))


def reaches(pattern, directory):
    """Whether the glob ``pattern`` matches the relative ``directory`` or some path under it,
    one that exists or not."""
    segments = check(pattern)
    return bool(_states(segments, directory.split('/')))
