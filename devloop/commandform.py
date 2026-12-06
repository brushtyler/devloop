"""The commands devloop accepts on a PR only in one exact form, and the near misses of them
(#899).

A trusted user confirms the actions of the operator with a comment whose first line is
exactly ``operatorstep.CONFIRM_COMMAND``, and asks for a new review of the same head with one
whose first line is exactly ``context.REREVIEW_COMMAND``. A comment whose first line, after
the attribution header if any, starts with ``/devloop`` and the name of one of them, but that
the command does not accept (text on the same line, such as ``/devloop operator-step done:
…``, an argument more, a header or another line before it), is a near miss: devloop applies
nothing, as before, and answers it once (``command-malformed`` record) with the form it
accepts. The forms accepted do not change: ``near_miss`` only reads them.
"""

from .context import REREVIEW_COMMAND, requests_rereview
from .operatorstep import CONFIRM_COMMAND, confirms
from .supervision import command_line

# The name of each command, as written after ``/devloop``, with the form accepted and the
# function that accepts it.
FORMS = {
    CONFIRM_COMMAND.split()[1]: (CONFIRM_COMMAND, confirms),
    REREVIEW_COMMAND.split()[1]: (REREVIEW_COMMAND, requests_rereview),
}
# What may follow the name of a command by mistake, such as ``/devloop rereview: …``.
_TRAILING = ':.,;!'


def near_miss(body):
    """The form accepted of the command ``body`` almost writes, or None: its first line after
    the attribution header starts with ``/devloop`` and the name of a command of ``FORMS``
    (punctuation right after the name included), and that command does not accept ``body``.
    A comment the command accepts, or one that names no such command, is no near miss."""
    tokens = command_line(body).split()
    if len(tokens) < 2 or tokens[0] != '/devloop':
        return None
    found = FORMS.get(tokens[1].rstrip(_TRAILING))
    if found is None:
        return None
    form, accepts = found
    return None if accepts(body) else form
