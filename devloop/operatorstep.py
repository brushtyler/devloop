"""The actions of the operator a PR declares (#762).

Implementer and fixer return ``operator_step``: empty, or a short text of what the operator must
do on the managed repository that devloop does not publish, or that the project reserves to the
operator (a workflow under ``.github/``, another path of ``protected_paths``, a setting of the
repository on GitHub). The PR marker keeps the implementer's, a fix record the one that replaces
it; the latest holds (``latest``), as for ``host_step``.

devloop does not merge a PR whose declaration is not empty until the operator confirms it
(decision of the operator on #762): a comment of a user of ``trusted_users``, never of the
supervisor, of the coordinator or of an app, whose first line is ``CONFIRM_COMMAND``. A
confirmation holds while the text of the declaration does not change: a later fix that changes
it needs a new one (``confirmed``).

A fix that changes or withdraws the declaration says so in its comment (``render_step`` with
``changed``, ``render_cleared``), and devloop rewrites the section of the PR description and the
marker it wrote (#875, ``markdown.rewrite_declarations``): a marker so rewritten carries the
declaration of that fix, with ``operator_step_from``, and the declaration of the opening is no
longer known (``REWRITTEN``): no confirmation holds until the record of that fix is read. The
notice that holds the merge quotes the declaration in force and says where it comes from
(``origin``).
"""

from .i18n import ENGLISH, Catalog
from .schema import declaration

CONFIRM_COMMAND = '/devloop operator-step done'
# The declaration of the opening of a PR whose marker a fix rewrote (#875, ``confirmed``): not
# known, and different from every text.
REWRITTEN = object()

# The texts of the declaration on GitHub, in the project's ``language`` (#635); English for a
# language without translation. ``unreadable``: a declaration whose record is not a string,
# which holds the merge all the same.
TEXTS = Catalog(
    en={
        'unreadable': '(declaration not readable: see the PR)',
        'title': '### Operator steps',
        'intro': 'The change needs these actions of the operator on the repository:',
        'hold': ('devloop does not merge this PR until a trusted user confirms that they are '
                 'done, or no longer needed, with a comment whose first line is `{command}`. A '
                 'later change of the declaration needs a new confirmation.'),
        'protected_intro': 'The implementer declares these actions of the operator:',
        'changed': ('This fix changes the actions the PR declares: these hold, not those '
                    'declared before.'),
        'cleared': ('This fix withdraws the declaration: the PR no longer declares actions of the '
                    'operator, and the section "Operator steps" of the description no longer '
                    'holds.'),
    },
    it={
        'unreadable': '(dichiarazione non leggibile: vedere la PR)',
        'title': '### Azioni dell\'operatore',
        'intro': 'La modifica richiede queste azioni dell\'operatore sul repository:',
        'hold': ('devloop non mergia questa PR finché un utente fidato non conferma che sono '
                 'fatte, o superate, con un commento la cui prima riga è `{command}`. Una '
                 'modifica successiva della dichiarazione richiede una nuova conferma.'),
        'protected_intro': 'L\'implementer dichiara queste azioni dell\'operatore:',
        'changed': ('Questo fix cambia le azioni dichiarate dalla PR: valgono queste, non quelle '
                    'dichiarate prima.'),
        'cleared': ('Questo fix toglie la dichiarazione: la PR non dichiara più azioni '
                    'dell\'operatore, e la sezione «Azioni dell\'operatore» della descrizione non '
                    'vale più.'),
    })
UNREADABLE = TEXTS.texts(ENGLISH)('unreadable')


def declared(record, language=ENGLISH):
    """The declaration of one record (the PR marker or a fix record) that carries
    ``operator_step``: the text stripped, '' when it is ``blank`` as ``""`` (#893), or
    ``unreadable`` in ``language`` when it is not a string."""
    value = record['operator_step']
    return declaration(value) if isinstance(value, str) else TEXTS.texts(language)('unreadable')


def latest(meta, fixes, language=ENGLISH):
    """The actions of the operator that hold for a PR: those of the latest fix record that
    carries ``operator_step``, else those of the PR marker ``meta``; '' when none declares
    any."""
    for record in [meta or {}, *(fixes or ())][::-1]:
        if 'operator_step' in record:
            return declared(record, language)
    return ''


def origin(meta, fixes):
    """The fix record whose declaration holds for a PR (``latest``), or None when it is that of
    the PR marker ``meta``, or none declares any (#875)."""
    for record in (fixes or ())[::-1]:
        if 'operator_step' in record:
            return record
    return None


def confirms(body):
    """Whether a comment is a confirmation: its first line is ``CONFIRM_COMMAND``."""
    lines = (body or '').strip().splitlines()
    return bool(lines) and ' '.join(lines[0].split()) == CONFIRM_COMMAND


def confirmed(initial, events):
    """Whether the declaration that holds at the end of ``events`` is confirmed. ``initial``:
    the declaration of the PR marker; ``events``: in the order of the conversation, ``('step',
    text)`` for a fix record that carries a declaration, ``('confirm', None)`` for a valid
    confirmation. A declaration whose text changes voids every earlier confirmation; one that
    repeats the same text keeps it. An empty declaration needs none (False). ``initial`` is
    ``REWRITTEN`` for a marker a fix rewrote (#875): the first declaration of ``events`` voids
    the confirmations before it, as the fix that changed the text did. While none is read (the
    record of that fix deleted, or of an author not recognised), the declaration in force is
    still ``REWRITTEN`` and no confirmation holds: fail-closed."""
    current, ok = initial, False
    for kind, text in events:
        if kind == 'step':
            if text != current:
                current, ok = text, False
        elif kind == 'confirm' and current:
            ok = True
    return current is not REWRITTEN and bool(current) and ok


def format_step(step):
    """The declaration as prompt text."""
    if not step:
        return ('None: the pull request declares no action of the operator (`operator_step` is '
                'empty).')
    return quoted(step)


def quoted(step):
    """``step`` as a Markdown quote."""
    return '\n'.join('> ' + line for line in step.splitlines())


def render_step(step, language=ENGLISH, changed=False):
    """The declaration as Markdown for the PR, under its own heading, in ``language``; '' without
    one. ``changed``: in the comment of a fix that changes it, which says so (#875)."""
    if not step:
        return ''
    t = TEXTS.texts(language)
    return (t('title') + '\n\n' + (t('changed') + '\n\n' if changed else '') + t('intro')
            + '\n\n' + quoted(step) + '\n\n' + t('hold', command=CONFIRM_COMMAND))


def render_cleared(language=ENGLISH):
    """In the comment of a fix that withdraws the declaration, under its heading, in
    ``language`` (#875): the PR no longer declares actions, and the section of the description
    no longer holds."""
    t = TEXTS.texts(language)
    return t('title') + '\n\n' + t('cleared')


def render_protected(step, language=ENGLISH):
    """The declaration for the notice of ``agent:needs-operator`` of a change not published,
    for ``protected_paths`` or because the agent stopped as ``blocked``, in ``language``; ''
    without one."""
    if not step:
        return ''
    return TEXTS.texts(language)('protected_intro') + '\n\n' + quoted(step)
