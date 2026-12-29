"""The commands of a PR written almost in the form devloop accepts, and the near misses of them
(#899).

A trusted user confirms the actions of the operator with a comment whose first line is
exactly ``operatorstep.CONFIRM_COMMAND``, asks for a new review of the same head with one whose
first line is exactly ``context.REREVIEW_COMMAND``, asks for a fix with ``/devloop fix``
followed by the request, holds and releases a merge with ``/devloop hold <reason>`` and
``/devloop release``, closes a finding with ``/devloop finding``, annuls the latest decision
of a conclave with ``/devloop veto``, reconciles an uncertain turn with ``/devloop reconcile``,
and answers an escalation to the operator with the commands of ``supervision.COMMANDS``; the
supervisor's identity writes the fix, the hold and the release too, the withdrawal of a finding
(``/devloop finding <key> withdrawn <reason>``, #820), and the commands of
``supervision.COMMANDS``, its ``/devloop rereview <reason>`` included. A comment whose first line, after the attribution header if any, starts with
``/devloop`` and the name of one of the commands of its author (punctuation right after the
name included, such as ``/devloop rereview:``), but that the parser of that command does not
accept, is a near miss: devloop applies nothing, as before, and answers it once
(``command-malformed`` record) with the form accepted. The forms accepted do not change:
``near_miss`` only calls the parsers of the commands.

A command whose parser reads it as that command but finds it malformed, and answers it on its
own (a supervisor's command without its text on an escalation, ``missing_text``), is no near
miss here: it is answered there, once. A ``/devloop reconcile`` with its name in its form but
malformed parts is a near miss all the same (``reconcile_parts``): its reader answers it only
while a turn waits, and the dispatcher keeps the two answers from repeating each other
(``Dispatcher._malformed_commands``, ``Dispatcher._reconcile_turns``).

On an issue (#968) the commands are those of ``issue_forms``: the commands of an escalation,
and a trusted user's ``/devloop recheck``. Their near misses are answered on the issue, the same
way.
"""

from .conclave import VETO_COMMAND, veto_command
from .context import REREVIEW_COMMAND, requests_rereview
from .journal import RECONCILE_COMMAND, reconcile_command
from .operatorstep import CONFIRM_COMMAND, confirms
from .planning import RECHECK_COMMAND
from .review import FINDING_COMMAND, finding_commands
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


def _finding(withdrawn_only):
    """Whether the first line of a comment, after the attribution header, is a
    ``/devloop finding`` in its form (``review.finding_commands``); with ``withdrawn_only``, as
    the supervisor writes it, which only withdraws (#820)."""
    def accepts(body):
        lines = finding_commands(command_line(body))
        return bool(lines) and all(parsed is not None
                                   and (not withdrawn_only or parsed[1] == 'withdrawn')
                                   for _, parsed in lines)
    return accepts


def reconcile_parts(body):
    """Whether ``body`` is a ``/devloop reconcile`` with its name in its form but malformed
    parts (``journal.reconcile_command``): a turn, an outcome or the note missing or not valid.
    Its reader answers it on its own, but only while a turn waits
    (``Dispatcher._reconcile_turns``)."""
    command = reconcile_command(body)
    return command is not None and None in command


def _reconcile(body):
    command = reconcile_command(body)
    return command is not None and None not in command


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
    in that form. The holds (``hold``, and ``hold-merge`` of #1165) and the release only with
    ``merge_auto``, the merge mode ``auto`` of the configuration: in any other mode devloop
    ignores them whatever their form. The
    supervisor's ``/devloop finding`` only withdraws (#820); the veto, the reconciliation and
    the confirmation of the actions of the operator are a trusted user's only."""
    found = {name: _escalation(name) for name in COMMANDS}
    found['fix'] = ('/devloop fix <request>', _fix)
    if merge_auto:
        found['hold'] = ('/devloop hold <reason>', lambda body: _merge('hold', body))
        found['hold-merge'] = ('/devloop hold-merge <reason>',
                               lambda body: _merge('hold-merge', body))
        found['release'] = ('/devloop release', lambda body: _merge('release', body))
    if not supervisor:
        # A trusted user's rereview is the request of a new review (#491), in its exact form;
        # the confirmation of the actions of the operator is a trusted user's only (#762).
        found[REREVIEW] = (REREVIEW_COMMAND, requests_rereview)
        found[CONFIRM_COMMAND.split()[1]] = (CONFIRM_COMMAND, confirms)
        found['finding'] = (f'{FINDING_COMMAND} <round/reviewer/ID> resolved|withdrawn <reason>',
                            _finding(False))
        # A trusted user's only: the veto, whose reason is optional (#142), and the
        # reconciliation, whose note is in the lines below (#362).
        found['veto'] = (f'{VETO_COMMAND} [<reason>]',
                         lambda body: veto_command(body) is not None)
        found['reconcile'] = (f'{RECONCILE_COMMAND} <turn> <outcome>', _reconcile)
    else:
        found['finding'] = (f'{FINDING_COMMAND} <round/reviewer/ID> withdrawn <reason>',
                            _finding(True))
    return found


def issue_forms(supervisor=False):
    """The commands of an issue (#968) of a trusted user in person, or with ``supervisor`` of
    the supervisor's identity, as ``forms`` gives them: the commands of an escalation
    (``supervision.COMMANDS``), as the escalation reader reads them on an issue, but the
    ``/devloop rereview``, a PR's; and a trusted user's request for a new readiness check,
    ``/devloop recheck`` alone on its line. The commands of a PR only, such as ``/devloop
    fix``, are none of an issue."""
    found = {name: _escalation(name) for name in COMMANDS if name != REREVIEW}
    if not supervisor:
        found[RECHECK_COMMAND.split()[1]] = (
            RECHECK_COMMAND, lambda body: command_line(body) == RECHECK_COMMAND)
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
