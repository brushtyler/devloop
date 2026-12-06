"""The GitHub Actions workflows that run on a pull request towards a branch (#788).

A head without CI is waited for only when its CI is expected: one of the evidences is a workflow
of the repository that GitHub runs on ``pull_request`` for the base branch. This module reads the
``on`` key of each workflow file as text, without a YAML library, in the forms GitHub documents:

- ``on: pull_request``, ``on: [push, pull_request]``, ``on:`` with a block list of events;
- ``on:`` with a block mapping whose ``pull_request`` key has no value, or a block mapping of
  filters: ``branches``, ``branches-ignore`` and ``types``, each a flow list (``[a, 'b']``), a
  scalar or a block list (``- a``).

A ``pull_request`` trigger applies to the base branch when its ``branches`` match it (``*`` does
not match ``/``, ``**`` does; a ``!`` pattern excludes; the last match wins), its
``branches-ignore`` do not, and its ``types``, when given, include ``opened``, ``synchronize`` or
``reopened``: those that run on a push to the PR. ``paths`` and ``paths-ignore`` are not
evaluated: such a workflow counts as applicable. A pattern with ``?``, ``+`` or ``[`` (other
glob forms) counts as matching in ``branches`` and as not matching in ``branches-ignore``. In
doubt the workflow applies, and the CI is expected: what cannot be read raises
``WorkflowUnreadable``. So does, in the ``on`` key, any YAML construct other than those above
and plain or quoted scalars without escapes: anchors, aliases, merge keys, tags, block scalars,
escapes, nested collections (``_scalar``). GitHub reads them, so read as plain text they could
hide a ``pull_request`` trigger."""

import re

PUSH_TYPES = frozenset(('opened', 'synchronize', 'reopened'))
ON_KEYS = ('on', '"on"', "'on'", 'true')
_UNSUPPORTED = re.compile(r'[?+\[\]]')
# The first characters of a YAML construct other than a plain scalar (#788).
YAML_INDICATORS = frozenset('&*!|>%@`[]{},?:#-')


class WorkflowUnreadable(ValueError):
    """The ``on`` key of a workflow cannot be read."""


def _strip(line):
    """``line`` without a trailing comment: a ``#`` at its start or after a blank, outside
    quotes."""
    quote = None
    for i, char in enumerate(line):
        if quote:
            if char == quote:
                quote = None
        elif char in '"\'':
            quote = char
        elif char == '#' and (i == 0 or line[i - 1] in ' \t'):
            return line[:i].rstrip()
    return line.rstrip()


def _scalar(text):
    """The value of the scalar ``text``: plain, or quoted without escapes. Any other YAML
    construct raises ``WorkflowUnreadable``: an anchor (``&a``), an alias (``*a``), a tag
    (``!t``), a block scalar (``|``, ``>``), a nested collection, an escape (``\\`` in double
    quotes, ``''`` in single quotes), a quote not closed or a ``: `` in a plain scalar. Read as
    a string, such a construct could hide a ``pull_request`` trigger (#788)."""
    text = text.strip()
    if not text:
        return text
    quote = text[0]
    if quote in '"\'':
        inner = text[1:-1]
        if len(text) < 2 or text[-1] != quote or quote in inner or (
                quote == '"' and '\\' in inner):
            raise WorkflowUnreadable(f'quoted scalar not read: {text}')
        return inner
    if quote in YAML_INDICATORS or ': ' in text or text.endswith(':'):
        raise WorkflowUnreadable(f'YAML construct not read: {text}')
    return text


def _flow_items(inner):
    """The items of the flow list whose text between the brackets is ``inner``: the commas
    inside quotes do not separate, a nested collection raises ``WorkflowUnreadable``."""
    items, current, quote = [], '', None
    for char in inner:
        if quote:
            if char == quote:
                quote = None
        elif char in '"\'':
            quote = char
        elif char in '[]{}':
            raise WorkflowUnreadable(f'nested collection not read: [{inner}]')
        elif char == ',':
            items.append(current)
            current = ''
            continue
        current += char
    if quote:
        raise WorkflowUnreadable(f'quote not closed: [{inner}]')
    items.append(current)
    return [_scalar(item) for item in items if item.strip()]


def _flow_list(text):
    """The items of a flow list ``[a, 'b']``, or of a scalar as a list of one."""
    text = text.strip()
    if text.startswith('['):
        if not text.endswith(']'):
            raise WorkflowUnreadable(f'unterminated list: {text}')
        return _flow_items(text[1:-1])
    if text.startswith('{'):
        raise WorkflowUnreadable(f'flow mapping not read: {text}')
    return [_scalar(text)] if text else []


def _indent(line):
    return len(line) - len(line.lstrip(' '))


def _is_item(line):
    text = line.strip()
    return text == '-' or text.startswith('- ')


def _block(lines, start, parent):
    """The lines after ``start`` that belong to a key indented at ``parent``: those indented
    more, or a block list at the same indent (``key:`` then ``- item``, as YAML allows)."""
    block = []
    compact = None
    for line in lines[start:]:
        if not line.strip():
            continue
        level = _indent(line)
        if compact is None:
            compact = level == parent and _is_item(line)
        if level < parent or (level == parent and not (compact and _is_item(line))):
            break
        block.append(line)
    return block


def _entries(block):
    """``[(key, inline value, its own block)]`` of a block mapping, or ``[(item, None, [])]`` of
    a block list, at the indent of the first line of ``block``."""
    if not block:
        return []
    level = _indent(block[0])
    entries = []
    i = 0
    while i < len(block):
        line = block[i]
        text = line.strip()
        # A line indented more than an item continues it, as a scalar on more lines or a
        # collection inside the item: not read (#788).
        if _indent(line) != level:
            raise WorkflowUnreadable(f'unexpected indentation: {text}')
        if _is_item(line):
            entries.append((_scalar(text[1:]), None, []))
            i += 1
            continue
        key, colon, value = text.partition(':')
        if not colon:
            raise WorkflowUnreadable(f'not a mapping nor a list: {text}')
        key = _scalar(key)
        if key == '<<':
            raise WorkflowUnreadable(f'merge key not read: {text}')
        sub = _block(block, i + 1, level)
        entries.append((key, value.strip(), sub))
        i += 1 + len(sub)
    return entries


def _values(value, block):
    """The list of a filter: inline (flow list or scalar) or as a block list."""
    if value:
        return _flow_list(value)
    return [item for item, inline, _ in _entries(block) if inline is None]


def pull_request_trigger(text):
    """The ``pull_request`` trigger of the workflow ``text``: None when it has none, else a dict
    of its filters (``branches``, ``branches-ignore``, ``types``, ``paths``, ``paths-ignore``),
    empty without filters. Raises ``WorkflowUnreadable`` when its ``on`` cannot be read."""
    lines = [_strip(line) for line in text.replace('\t', '    ').splitlines()]
    for i, line in enumerate(lines):
        if not line or line[0] in ' -':
            continue
        key, colon, value = line.partition(':')
        if not colon or key.strip() not in ON_KEYS:
            continue
        value = value.strip()
        if value:
            events = _flow_list(value)
            return {} if 'pull_request' in events else None
        for event, inline, block in _entries(_block(lines, i + 1, 0)):
            if event != 'pull_request':
                continue
            if inline is None or inline in ('', 'null', '~', '{}'):
                if inline is None or not block:
                    return {}
            elif inline:
                raise WorkflowUnreadable(f'pull_request: {inline}')
            return {name: _values(val, sub) for name, val, sub in _entries(block)}
        return None
    raise WorkflowUnreadable('no on key')


def _match(pattern, branch):
    """Whether the filter ``pattern`` matches ``branch``: None when its glob form is not read."""
    if _UNSUPPORTED.search(pattern):
        return None
    regex = ''.join('.*' if part == '**' else '[^/]*' if part == '*' else re.escape(part)
                    for part in re.split(r'(\*\*|\*)', pattern))
    return re.fullmatch(regex, branch) is not None


def applies(trigger, branch):
    """Whether the ``pull_request`` ``trigger`` runs on a push to a PR towards ``branch``."""
    types = trigger.get('types')
    if types and not PUSH_TYPES & set(types):
        return False
    if 'branches' in trigger:
        included = False
        for pattern in trigger['branches']:
            negated = pattern.startswith('!')
            matched = _match(pattern[1:] if negated else pattern, branch)
            if negated and matched:
                included = False
            elif not negated and matched is not False:
                included = True
        if not included:
            return False
    ignored = False
    for pattern in trigger.get('branches-ignore') or ():
        negated = pattern.startswith('!')
        matched = _match(pattern[1:] if negated else pattern, branch)
        if negated and matched is not False:
            ignored = False
        elif not negated and matched:
            ignored = True
    return not ignored


def pull_request_workflows(files, branch):
    """``(applicable, unreadable)``: the paths of the workflows of ``files`` (``{path: text}``)
    that run on a PR towards ``branch``, and those whose ``on`` cannot be read, each with the
    reason, both sorted."""
    found, unreadable = [], []
    for path, text in sorted(files.items()):
        try:
            trigger = pull_request_trigger(text)
        except WorkflowUnreadable as exc:
            unreadable.append(f'{path} ({exc})')
            continue
        if trigger is not None and applies(trigger, branch):
            found.append(path)
    return found, unreadable
