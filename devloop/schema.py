"""Structured-output schemas shared by every agent CLI, plus a strict validator.

The schemas use only the JSON Schema subset that all three CLIs accept for
structured output (codex requires every property to be required and
``additionalProperties: false``). The validator covers exactly that subset, so
devloop stays free of third-party dependencies.
"""

import json
from pathlib import Path

SCHEMA_DIR = Path(__file__).resolve().parent / 'schemas'
SCHEMA_NAMES = ('implement', 'fix', 'review', 'sync', 'preflight', 'conclave_proposal',
                'conclave_vote', 'advisory')


class SchemaError(ValueError):
    pass


# Fields that the schema keeps required, so that the CLIs always write them, but that an output
# may lack because it was written before they existed: devloop fills them in before validating.
# A review without ``operator_reason`` (#434) is read as before, a ``decision``: the field gets
# ``none``, the value of the verdicts other than ``needs_operator``. No ``enum`` holds an empty
# string, which Gemini rejects in a structured-output schema (#441).
# An implementation or a fix without ``host_step`` (#462) declares no step on the host, and one
# without ``operator_step`` (#762) no action of the operator. An implementation without
# ``prerequisite`` and ``blocked_by`` (#672) names no missing prerequisite. A fix without
# ``merge_risk`` (#825) keeps the section "Merge risk" in force, and one without ``title`` (#880)
# the title of the pull request. A readiness check without ``references`` (#1068) cites nothing
# for the implementer, and one without ``grade``, ``grade_reason`` and ``security`` (ADR 0010,
# Q10-5, #1103) defaults to ``normal``, empty reason and no security implications. A review or
# readiness check without ``merge_reserved`` and ``merge_reserved_reason`` (#1112) declares no
# explicit operator merge reservation.
DEFAULTS = {'review': {'operator_reason': 'none', 'merge_reserved': False,
                       'merge_reserved_reason': ''},
            'implement': {'host_step': '', 'operator_step': '', 'prerequisite': '',
                          'blocked_by': 0},
            'fix': {'host_step': '', 'operator_step': '', 'merge_risk': '', 'title': ''},
            'preflight': {'references': [], 'grade': 'normal', 'grade_reason': '',
                          'security': False, 'merge_reserved': False,
                          'merge_reserved_reason': ''}}


# The fields of a turn that declare something only with a text (#893, decision of the operator):
# the step on the host (#462), the actions of the operator (#762) and the merge risk a fix
# updates (#825). A value that, without spaces and line ends, is empty or made only of quotes
# (``BLANK_QUOTES``), as ``""`` written for the empty string, is absent: no other word (``-``,
# ``none``, ``n/a``) is.
DECLARATIONS = {'implement': ('host_step', 'operator_step'),
                'fix': ('host_step', 'operator_step', 'merge_risk')}
BLANK_QUOTES = frozenset('"\'`“”‘’')


def blank(text):
    """Whether ``text`` declares nothing (#893): without spaces and line ends, it is empty or
    made only of quotes."""
    return all(char.isspace() or char in BLANK_QUOTES for char in text)


def declaration(text):
    """The declaration ``text`` stripped, '' when it is ``blank`` (#893)."""
    return '' if blank(text) else text.strip()


def without_blank_declarations(name, value):
    """``value``, the output of a turn of schema ``name``, with every field of
    ``DECLARATIONS[name]`` that is ``blank`` made the empty string (#893); anything else is
    returned as it is."""
    fields = DECLARATIONS.get(name)
    if not fields or not isinstance(value, dict):
        return value
    blanks = {key: '' for key in fields if isinstance(value.get(key), str) and blank(value[key])}
    return {**value, **blanks} if blanks else value


def with_defaults(name, value):
    """``value`` with the missing fields of ``DEFAULTS[name]`` filled in; anything that is not
    an object is returned as it is, for the validator to reject."""
    defaults = DEFAULTS.get(name)
    if not defaults or not isinstance(value, dict):
        return value
    return {**defaults, **value}


def schema_path(name):
    if name not in SCHEMA_NAMES:
        raise KeyError(name)
    return SCHEMA_DIR / f'{name}.json'


def load_schema(name):
    return json.loads(schema_path(name).read_text(encoding='utf-8'))


_TYPES = {
    'object': lambda v: isinstance(v, dict),
    'array': lambda v: isinstance(v, list),
    'string': lambda v: isinstance(v, str),
    # bool is a subclass of int in Python; JSON booleans are not integers.
    'integer': lambda v: isinstance(v, int) and not isinstance(v, bool),
    'boolean': lambda v: isinstance(v, bool),
}


def validate(value, schema, path='$'):
    """Raise SchemaError unless ``value`` matches ``schema`` exactly."""
    kind = schema.get('type')
    if kind not in _TYPES:
        raise SchemaError(f'{path}: unsupported schema type {kind!r}')
    if not _TYPES[kind](value):
        raise SchemaError(f'{path}: expected {kind}')
    if 'enum' in schema and value not in schema['enum']:
        raise SchemaError(f'{path}: {value!r} not in {schema["enum"]}')
    if kind == 'object':
        props = schema.get('properties', {})
        missing = [k for k in schema.get('required', ()) if k not in value]
        if missing:
            raise SchemaError(f'{path}: missing {", ".join(missing)}')
        if schema.get('additionalProperties') is False:
            extra = sorted(set(value) - set(props))
            if extra:
                raise SchemaError(f'{path}: unexpected {", ".join(extra)}')
        for key, sub in props.items():
            if key in value:
                validate(value[key], sub, f'{path}.{key}')
    elif kind == 'array':
        for i, item in enumerate(value):
            validate(item, schema['items'], f'{path}[{i}]')
    return value
