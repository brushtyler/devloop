"""The commands of a PR written almost in the form devloop accepts, and the near misses of them
(#899).

A trusted user confirms the actions of the operator with a comment whose first line is
exactly ``operatorstep.CONFIRM_COMMAND``, asks for a new review of the same head with one whose
first line is exactly ``context.REREVIEW_COMMAND``, asks for a fix with ``/devloop fix``
followed by the request, holds and releases a merge with ``/devloop hold <reason>`` and
``/devloop release``, and answers an escalation to the operator with the commands of
``supervision.COMMANDS``; the supervisor's identity writes the fix, the hold and the release
too, and the commands of ``supervision.COMMANDS``, its ``/devloop rereview <reason>``
included. A comment whose first line, after the attribution header if any, starts with
``/devloop`` and the name of one of the commands of its author (punctuation right after the
name included, such as ``/devloop rereview:``), but that the parser of that command does not
accept, is a near miss: devloop applies nothing, as before, and answers it once
(``command-malformed`` record) with the form accepted. The forms accepted do not change:
``near_miss`` only calls the parsers of the commands.

A command whose parser reads it as that command but finds it malformed, and answers it on its
own (a supervisor's command without its text on an escalation, ``missing_text``), is no near
miss here: it is answered there, once.
"""

from .context import REREVIEW_COMMAND, requests_rereview
from .operatorstep import CONFIRM_COMMAND, confirms
from .supervision import COMMANDS, NEEDS_TEXT, REREVIEW, command_line, supervisor_command

# What may follow the name of a command by mistake, such as ``/devloop rereview: …``.
_TRAILING = ':.,;!'

# The arguments of the commands of ``supervision.COMMANDS``, as the form shows them.
_ARGUMENTS = {'decide': '<text>', 'escalate': '<reason>', 'grant-round': '<reason>',
              'grant-budget': '<reason>', 'capacity': '<arguments>', 'merge': '<arguments>',
              'merge-budget': '<arguments>', REREVIEW: '<reason>'}


def _fix(body):
    # dispatch_supervision imports this module: its parsers are read when called.
    from .dispatch_supervision import fix_command
    return bool(fix_command(body))


def _merge(event, body):
    from .dispatch_supervision import merge_command
    parsed = merge_command(body)
    return parsed is not None and parsed[0] == event and parsed[1] is not None


def _escalation(name):
    """The form of the command ``name`` of ``supervision.COMMANDS`` and whether a comment is
    that command as ``supervisor_command`` reads it: a text missing is answered by the
    escalation reader (``missing_text``), not here."""
    form = f'/devloop {name}' + (f' {_ARGUMENTS[name]}' if name in NEEDS_TEXT else '')
    return form, lambda body: (supervisor_command(body) or (None,))[0] == name


def forms(supervisor=False, merge_auto=False):
    """The commands of a PR of a trusted user in person, or with ``supervisor`` of the
    supervisor's identity: ``{name: (form, accepts)}``, ``name`` as written after
    ``/devloop``, ``form`` the form accepted and ``accepts`` whether a comment is that command
    in that form. The hold and the release only with ``merge_auto``, the merge mode ``auto`` of
    the configuration: in any other mode devloop ignores them whatever their form."""
    found = {name: _escalation(name) for name in COMMANDS}
    found['fix'] = ('/devloop fix <request>', _fix)
    if merge_auto:
        found['hold'] = ('/devloop hold <reason>', lambda body: _merge('hold', body))
        found['release'] = ('/devloop release', lambda body: _merge('release', body))
    if not supervisor:
        # A trusted user's rereview is the request of a new review (#491), in its exact form;
        # the confirmation of the actions of the operator is a trusted user's only (#762).
        found[REREVIEW] = (REREVIEW_COMMAND, requests_rereview)
        found[CONFIRM_COMMAND.split()[1]] = (CONFIRM_COMMAND, confirms)
    return found


def near_miss(body, commands=None):
    """The form accepted of the command ``body`` almost writes, or None: its first line after
    the attribution header starts with ``/devloop`` and the name of a command of ``commands``
    (``forms``, a trusted user's by default; punctuation right after the name included), and
    that command does not accept ``body``. A comment the command accepts, or one that names no
    such command, is no near miss."""
    tokens = command_line(body).split()
    if len(tokens) < 2 or tokens[0] != '/devloop':
        return None
    found = (forms() if commands is None else commands).get(tokens[1].rstrip(_TRAILING))
    if found is None:
        return None
    form, accepts = found
    return None if accepts(body) else form
