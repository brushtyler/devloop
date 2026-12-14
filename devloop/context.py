"""The texts devloop prepares for the prompts and the comments.

Moved from ``devloop/dispatcher.py`` without changes (#292, step S2 of #261): the comments of
trusted users as prompt input, the prompt templates, the sections of the documentation map, the
findings, fix requests and previous rounds of a fix or review prompt, the reasons and lists of
the dispatcher's comments, and the transition of the operator label of #248 with the label
styles it uses. Since #297 (step S7) ``devloop/dispatcher.py`` no longer re-exports these names:
import them from here.
"""

import re
import string
from pathlib import Path

from .agents import (AgentError, CliStateRefused, ContentRefused, StartFailure,
                     WorktreeConfigRefused)
from .conditional import GROUP_TITLE
from .config import LEGACY_NEEDS_OPERATOR
from .i18n import ENGLISH, Catalog
from .markdown import carries_record, neutralize, read_marker, without_attribution
from .planning import FIX_COMMAND
from .ports import Tracker
from .schema import blank
from .review import CI, FINDING_COMMAND, INTEGRITY, finding_key, findings_only, owner_of
from .supervision import ACCEPT_DEFAULTS, DECIDE, supervisor_command
from .turnunit import TurnNotClosed
from .workspace import PrepareFailed

PROMPT_DIR = Path(__file__).resolve().parent / 'prompts'
REREVIEW_COMMAND = '/devloop rereview'
# The decision of the operator on the trust policy of an issue (#483): the first line of a
# comment of a trusted user, followed by the text of the decision.
APPROVE_COMMAND = '/devloop approve'
# The colours of devloop's labels, by attribute of ``LabelPolicy``; their descriptions, in the
# project's ``language`` (#635), in ``LABEL_TEXTS``. The names of the labels never change.
LABEL_COLORS = {
    'ready': '0e8a16', 'working': 'fbca04', 'review': '1d76db', 'changes': 'd93f0b',
    'ready_to_merge': '0e8a16', 'needs_operator': 'b60205', 'merge_hold': '5319e7',
    'needs_supervisor': 'd876e3',
}
LABEL_TEXTS = Catalog(
    en={
        'ready': 'devloop: ready to be implemented by an agent',
        'working': 'devloop: implementation in progress',
        'review': 'devloop: waiting for the automatic review',
        'changes': 'devloop: changes requested by the review',
        'ready_to_merge': 'devloop: approved, waiting for the merge',
        'needs_operator': 'devloop: a decision of the operator is needed',
        'merge_hold': 'devloop: merge held by the supervisor or the operator',
        'needs_supervisor': 'devloop: non-critical escalation, the supervisor decides',
    },
    it={
        'ready': 'devloop: pronta per essere implementata da un agent',
        'working': 'devloop: implementazione in corso',
        'review': 'devloop: in attesa di review automatica',
        'changes': 'devloop: modifiche richieste dalla review',
        'ready_to_merge': 'devloop: approvata, in attesa del merge',
        'needs_operator': 'devloop: serve una decisione dell\'operatore',
        'merge_hold': 'devloop: merge trattenuto dal supervisore o dall\'operatore',
        'needs_supervisor': 'devloop: escalation non critica, decide il supervisore',
    })


def label_styles(language=ENGLISH):
    """``{attribute: (colour, description)}`` of devloop's labels, the descriptions in
    ``language`` (#635)."""
    t = LABEL_TEXTS.texts(language)
    return {attr: (color, t(attr)) for attr, color in LABEL_COLORS.items()}


LABEL_STYLE = label_styles()


def requested_fixes(fixes):
    """The fixes that ``FIX_COMMAND`` asked for (#195), among the fix records ``fixes``."""
    return [f for f in fixes if f.get('requests')]


def operator_comments(comments, trusted_users):
    """The comments in ``comments`` that a trusted user wrote in person.

    Every text devloop publishes starts with the AGENTS.md attribution header. An actor without
    a GitHub App publishes with the operator's own login, so the header, not the author alone,
    tells the text of devloop and its agents apart from the operator's.
    """
    return [c for c in comments
            if (c.get('author') or {}).get('login') in trusted_users
            and not (c.get('body') or '').lstrip().startswith('> [!NOTE]')]


def text_changed_at(history):
    """When the title or the body of issue ``history`` (``Tracker.issue_history``) last changed:
    the latest of its body's ``last_edited_at`` and of its ``renamed`` events; None when neither
    changed since the issue was opened."""
    times = [history.get('last_edited_at'), *(at for _, at in history.get('renamed') or ())]
    return max((t for t in times if isinstance(t, str)), default=None)


def approve_command(body, after_header=False):
    """The text of the decision of a ``APPROVE_COMMAND`` (#483): the rest of the comment after
    the command, its first line included, stripped (``''`` without a text); None when the
    comment is no such command. The command is the first line of the comment; with
    ``after_header``, the first line after the attribution header and any other quoted line, as
    ``supervision.supervisor_command`` reads it, to find the commands that are refused."""
    lines = (body or '').strip().splitlines()
    if after_header:
        while lines and (not lines[0].strip() or lines[0].strip().startswith('>')):
            lines.pop(0)
    tokens = lines[0].strip().split(None, 2) if lines else []
    if tokens[:2] != APPROVE_COMMAND.split():
        return None
    return '\n'.join([tokens[2] if len(tokens) > 2 else '', *lines[1:]]).strip()


def _app(login, devloop_logins):
    """Whether ``login`` is an app: one of devloop's (the supervisor's identity included) or any
    other GitHub App (``<slug>[bot]``)."""
    return login in devloop_logins or (login or '').endswith('[bot]')


def issue_decisions(comments, history, trusted_users, devloop_logins, working, taken=False):
    """The comments of an issue that record a decision of the operator on it (#472), oldest
    first: the ``APPROVE_COMMAND`` with a text (``approve_command``, #483) a trusted user wrote
    in person (``operator_comments``), not from an app (``_app``: one of ``devloop_logins``,
    the supervisor's identity, the agents' and the dispatcher's apps, or any other), after the
    latest change of the issue's text (``text_changed_at``) and before devloop took it on, the
    first ``labeled`` event of ``working`` after that change. Any other comment, an approval
    without the command too, decides nothing. A change of the text after a command drops it.
    With ``taken`` (a review) the issue must have been taken on after that change: without
    such an event no command counts. The comment is read as it is now, so its latest change
    (``updated_at``), not only its creation (``created_at``), must come before the takeover: a
    comment rewritten after it does not count. A comment without both times, or written in the
    same second as a bound, does not count. A history read only in part (``complete`` not
    True, #483) admits none: the takeover or the latest change might be among the events not
    read. What a command approves is the agents' to judge."""
    within = _decision_window(history, working, taken)
    if within is None:
        return []
    return [c for c in operator_comments(comments, trusted_users)
            if not _app(c['author']['login'], devloop_logins) and approve_command(c.get('body'))
            and within(c)]


def _decision_window(history, working, taken):
    """The bounds of time of a comment that records a decision on an issue (``issue_decisions``,
    ``delegated_decisions``): a test of a comment, true when it was written after the latest
    change of the issue's text and, it and its latest change, before the takeover (the first
    ``labeled`` event of ``working`` after that change), both its times known and neither in
    the same second as a bound. None when no comment counts: a history read only in part, or
    with ``taken`` (a review) one without such a takeover."""
    if history.get('complete') is not True:
        return None
    changed = text_changed_at(history)
    takeovers = sorted(at for label, _, at in history.get('labeled') or ()
                       if label == working and isinstance(at, str)
                       and (changed is None or at > changed))
    bound = takeovers[0] if takeovers else None
    if taken and bound is None:
        return None

    def within(c):
        at, edited = c.get('created_at'), c.get('updated_at')
        return ((isinstance(at, str) and bool(at)) and (isinstance(edited, str) and bool(edited))
                and (changed is None or at > changed)
                and (bound is None or max(at, edited) < bound))
    return within


def delegated_decisions(comments, history, login, working, taken=False):
    """The delegated decisions of the assistant on an issue (#1063, ADR 0013, precision of point
    2), oldest first, as ``(comment, text)``: the comments of ``login``, the app of the control
    plane whose decisions count (``Dispatcher._decision_login``, None when they do not), whose
    first line after the attribution header is ``/devloop decide <text>``
    (``supervision.supervisor_command``: the text is the rest of the comment), with the bounds
    of time of ``issue_decisions``: after the latest change of the issue's text and before
    devloop took it on, the takeover needed with ``taken`` (a review), the comment's latest
    change included, a history read in full. They are never decisions of the operator: they
    are not among ``issue_decisions``, and a ``/devloop approve`` of the app is refused as any
    app's (``refused_approvals``)."""
    within = _decision_window(history, working, taken) if login else None
    if within is None:
        return []
    found = []
    for c in comments:
        if (c.get('author') or {}).get('login') != login or not within(c):
            continue
        parsed = supervisor_command(c.get('body'))
        if parsed is not None and parsed[0] == DECIDE and parsed[1]:
            found.append((c, parsed[1]))
    return found


# The section of the delegated decisions of the assistant (#1063), and what each prompt that
# gets it is told of them: the readiness check (``preflight``), the implementer (``implement``)
# and the reviewers (``review``).
DELEGATED_HEAD = "## Delegated decisions of the assistant (Decisioni delegate dell'assistente)\n\n"
_DELEGATED_PERIMETER = (
    'Their perimeter: the gaps of kind `operator_decision` and `default_available` of the '
    'readiness check, and the other choices of product or design of the issue, outside the '
    'trust policy. Outside it they decide nothing: a part of the change that touches the trust '
    'policy (a readiness check with `trust_policy` other than `none`), an ADR or its approval, '
    'spending (budget, review rounds), credentials and permissions, and every other decision '
    'that ADR 0001 or ADR 0002 reserve to the operator stay with the operator\'s '
    f'`{APPROVE_COMMAND}`. They are not decisions of the operator: they are not among the '
    '"Decisions of the operator on the issue", they count for nothing under "Trust policy", and '
    'they are not a source `approve` of a `Citation:`.')
_DELEGATED_RULES = {
    'preflight': (
        'A gap of kind `operator_decision` or `default_available` that one of them settles '
        'within its perimeter is not a gap: do not list it. A gap outside its perimeter stays, '
        'whatever the decision says, and `trust_policy` `covered` never rests on one of them.'),
    'implement': (
        'Follow them as decisions taken on the issue. When the work needs a decision outside '
        'their perimeter and only one of them gives it, stop as blocked: that decision is the '
        'operator\'s.'),
    # #1063: the implementer of a fix, of the findings or asked with ``/devloop fix``.
    'fix': (
        'Follow them as decisions taken on the issue, as the implementer did. Do not block '
        'again on a choice that one of them settles within its perimeter, and do not fix a '
        'finding against it: answer that finding with `disputed`, quoting the decision with '
        'the link of its `Permalink:` line. When a finding or a request needs a decision '
        'outside their perimeter and only one of them gives it, return `status: "blocked"`: '
        'that decision is the operator\'s.'),
    'review': (
        'The implementer was told to follow them. Do not ask for the confirmation of the '
        'operator (`needs_operator` with `decision`) on a point that one of them settles within '
        'its perimeter, and do not ask, as a blocking finding, for what it settled otherwise. '
        'When one of them goes beyond its perimeter and the change relies on it, say so in '
        '`human_reason`, naming the decision and the part outside its perimeter: that point '
        'goes to the operator, with `needs_operator` and `operator_reason` `decision`.'),
}


def format_delegated_decisions(decisions, prompt, enabled=True):
    """The section of the delegated decisions of the assistant (#1063) of the prompt ``prompt``
    (``preflight``, ``implement``, ``fix`` or ``review``): the ``(comment, text)`` that
    ``delegated_decisions`` keeps, each with its author, its time and its permalink, the
    perimeter they decide in and what that prompt does with them, or a line that says there are
    none. '' when they do not count in the project (``enabled`` false: ``[delegations]
    control_plane_decisions`` off), so that its prompts stay as they were."""
    if not enabled:
        return ''
    if not decisions:
        return DELEGATED_HEAD + (f'None: no `/devloop {DECIDE}` of the app of the control plane '
                                 'counts on the issue.')
    rendered = '\n\n'.join(f'### Decision of {c["author"]["login"]}, {c["created_at"]}\n\n'
                           f'{_link_line(c)}{text}' for c, text in decisions)
    return (DELEGATED_HEAD + f'The `/devloop {DECIDE}` the app of the control plane wrote on the '
            'issue after the latest change of its title or body and before devloop took it on, '
            'each followed by the text of the decision: decisions the operator delegated to the '
            'assistant (ADR 0013, point 2). ' + _DELEGATED_PERIMETER + ' '
            + _DELEGATED_RULES[prompt] + '\n\n' + rendered)


# Why devloop refuses a ``/devloop approve`` (``refused_approvals``), in the project's
# ``language`` (#632): the reason the readiness check and the dispatcher's answer give.
REFUSED_TEXTS = Catalog(
    en={
        'app': ('the author is the supervisor or an app: a decision on the trust policy is '
                'taken by the operator only, in person'),
        'header': ('the comment carries the agents\' header: it is the text of an agent or of '
                   'the supervisor, not of the operator in person'),
        'not_first': 'the command is not the first line of the comment',
        'no_text': 'the text of the decision after the command is missing',
    },
    it={
        'app': ('l\'autore è il supervisore o un\'app: una decisione sulla policy di fiducia '
                'la prende solo l\'operatore, di persona'),
        'header': ('il commento porta l\'intestazione degli agent: è il testo di un agent o '
                   'del supervisore, non dell\'operatore di persona'),
        'not_first': 'il comando non è la prima riga del commento',
        'no_text': 'manca il testo della decisione dopo il comando',
    })


def refused_approvals(comments, trusted_users, devloop_logins, language=ENGLISH):
    """The ``APPROVE_COMMAND`` of ``comments`` that devloop refuses and says so (#483), oldest
    first, as ``(comment, reason)``: one written by an app (``_app``: the supervisor's identity,
    an app of devloop or any other), one of a trusted user after the attribution header (the
    text of an agent or of the supervisor with the operator's login), and one of a trusted user
    not on the first line of the comment or without the text of the decision. The command of
    anyone else is ignored, as any text of an untrusted author; one written outside the bounds
    of ``issue_decisions`` simply does not count. ``reason`` is in ``language``, the
    project's (#632)."""
    t = REFUSED_TEXTS.texts(language)
    found = []
    for c in comments:
        body = c.get('body') or ''
        if approve_command(body, after_header=True) is None:
            continue
        login = (c.get('author') or {}).get('login')
        if _app(login, devloop_logins):
            reason = t('app')
        elif login not in trusted_users:
            continue
        elif body.lstrip().startswith('> [!NOTE]'):
            reason = t('header')
        elif approve_command(body) is None:
            reason = t('not_first')
        elif not approve_command(body):
            reason = t('no_text')
        else:
            continue
        found.append((c, reason))
    return found


# The permalink GitHub gives a comment (``html_url``, #506), read as ``url`` by ``gh issue view``
# and by the REST reads of ``github.GitHub``.
_PERMALINK = re.compile(r'https://\S+#issuecomment-\d+')


def comment_link(comment):
    """The permalink of ``comment`` (#506), so that an ADR can cite it: its ``url`` when it is
    one, else ''. It comes from GitHub's read of the comment, never from its text."""
    url = comment.get('url')
    return url if isinstance(url, str) and _PERMALINK.fullmatch(url) else ''


def _link_line(comment):
    """The line with the permalink of ``comment`` (``comment_link``) that precedes its text in
    a prompt, or '' without one."""
    link = comment_link(comment)
    return f'Permalink: {link}\n\n' if link else ''


def format_operator_decisions(decisions, fix=False):
    """The section "Decisions of the operator on the issue" of a preflight, review or advisory
    prompt (#472): the commands ``issue_decisions`` keeps, each with its permalink (#506), or a
    line that says there are none. With ``fix``, for the fix prompt (#786), which has no "Trust
    policy" section to refer to."""
    head = '## Decisions of the operator on the issue\n\n'
    if not decisions:
        return head + (f'None: no comment on the issue counts as a decision of the operator. '
                       f'An approval written without `{APPROVE_COMMAND}` is not one.')
    rendered = '\n\n'.join(f'### Comment by {c["author"]["login"]}, {c["created_at"]}\n\n'
                           f'{_link_line(c)}{c["body"]}' for c in decisions)
    return (head + f'The `{APPROVE_COMMAND}` commands a trusted user wrote in person on the '
                   'issue after the latest change of its title or body and before devloop took '
                   'it on, each followed by the text of the decision. A decision of the '
                   'operator, as one written in the body of the issue'
                   + ('. It' if fix else ': see "Trust policy". It') + ' '
                   'covers only what its text approves, within the limits and on the '
                   'conditions it sets; any other comment, an approval without the command too, '
                   'decides nothing.\n\n' + rendered)


def cited_adrs(text, adr_dir):
    """The ADRs under ``adr_dir`` that ``text`` cites by their path (#942), in the order of
    their first citation, without repeats: ``<adr_dir><file>.md``, also inside a link or a URL
    (``docs/adr/0013-x.md#section``), also followed by the full stop that ends a sentence, but
    not by a further extension (``.md.bak``). Empty without ``adr_dir``."""
    if not adr_dir:
        return []
    directory = adr_dir if adr_dir.endswith('/') else adr_dir + '/'
    pattern = re.compile(r'(?<![\w.-])' + re.escape(directory)
                         + r'([\w-]+\.md)(?![\w-]|\.[\w-])')
    return list(dict.fromkeys(directory + name for name in pattern.findall(text or '')))


_HEADING = re.compile(r'(#{1,6})[ \t]+(.*?)[ \t#]*$')
# The opening fence of a block of code, as in CommonMark: the info string after backticks has
# none of them.
_FENCE_OPEN = re.compile(r'[ \t]*(`{3,}(?=[^`]*$)|~{3,})')


def decided_sections(text, heading):
    """The sections of the Markdown ``text`` whose heading contains ``heading`` (#942),
    regardless of case, as the operator's decisions in an ADR (``[prompts.adr] decided``):
    each from its heading up to the next heading of the same or a higher level. A heading
    inside a fenced block of code is text: as in CommonMark, only a fence of the character of
    the opening one, at least as long and with nothing after it, closes the block, so a shorter
    or other fence of an example inside it is text too."""
    sections, current, level, fence = [], None, 0, ''
    for line in (text or '').splitlines():
        match = None
        if fence:
            closing = line.strip()
            if len(closing) >= len(fence) and closing == fence[0] * len(closing):
                fence = ''
        elif opening := _FENCE_OPEN.match(line):
            fence = opening.group(1)
        else:
            match = _HEADING.fullmatch(line)
        if match and current is not None and len(match.group(1)) <= level:
            sections.append(current)
            current = None
        if match and current is None and heading.casefold() in match.group(2).casefold():
            current, level = [], len(match.group(1))
        if current is not None:
            current.append(line)
    if current is not None:
        sections.append(current)
    return ['\n'.join(lines).strip() for lines in sections]


def format_adr_decisions(issue_text, facts, base_branch, base_text):
    """The section of the review prompt with the operator's decisions in the ADRs the issue
    cites (#942, ADR 0013, point 1b, II (a)): the sections under the heading ``facts.adr_decided``
    of each ADR under ``facts.adr_dir`` that ``issue_text`` cites by its path
    (``cited_adrs``), as ``base_text(path)`` reads them on the base branch, never in the pull
    request: a section the PR adds or changes is no decision. '' when the project has no
    ``[prompts.adr]``, as the readiness check then has no such rule either."""
    if not facts.adr_dir:
        return ''
    head = '## Decisions of the operator in the ADRs the issue cites\n\n'
    base = f'origin/{base_branch}'
    found, without = [], []
    for path in cited_adrs(issue_text, facts.adr_dir):
        sections = decided_sections(base_text(path) or '', facts.adr_decided)
        if sections:
            found.extend((path, section) for section in sections)
        else:
            without.append(f'`{path}`')
    missing = (f'\n\nThe issue also cites {_english_list(without)}, with no section '
               f'"{facts.adr_decided}" on `{base}`: no decision of the operator comes from '
               f'{"them" if len(without) > 1 else "it"}.' if without else '')
    if not found:
        return head + (f'None: the issue cites by its path no ADR under `{facts.adr_dir}` with a '
                       f'section "{facts.adr_decided}" on `{base}`.') + missing
    rendered = '\n\n'.join(f'### `{path}`, as on `{base}`\n\n{section}'
                           for path, section in found)
    return (head + f'The sections "{facts.adr_decided}" of the ADRs under `{facts.adr_dir}` '
            f'that the issue cites by their path, as devloop read them on `{base}`, never in '
            f'this pull request: `{facts.adr_dir}` reaches `{base_branch}` only through the '
            'merge of the operator, so they are decisions of the operator (see "Trust '
            'policy"). A section that this pull request adds to an ADR or changes is part of '
            'its diff, not a decision: judge it as any other change. The points a section '
            'leaves open are not decisions.' + missing + '\n\n' + rendered)


def trust_policy_rule():
    """The rule on the trust policy the review and the advisory review prompts share (#447),
    from the "Trust policy" section of the review prompt up to the request of its verdict: the
    readiness check applies it to the issue (#472)."""
    text = (PROMPT_DIR / 'review.md').read_text(encoding='utf-8')
    start = text.index('## Trust policy\n') + len('## Trust policy\n')
    return text[start:text.index('\nWhen the change needs the operator under this rule', start)
                ].strip()


def requests_rereview(body):
    """Whether a comment asks for a new review: its first line is ``REREVIEW_COMMAND``."""
    lines = (body or '').strip().splitlines()
    return bool(lines) and lines[0].strip() == REREVIEW_COMMAND


def format_operator_comments(comments, fix=False):
    """The section of a review prompt with the comments ``operator_comments`` keeps since the
    previous verdict, or '' without any. With ``fix``, the same comments for the fix prompt
    (#786): the indications of the operator for the implementer, the reason of a
    ``/devloop grant-round`` included."""
    if not comments:
        return ''
    intro = ('A trusted user asked for a new review of this commit after the previous verdict. '
             if not fix and any(requests_rereview(c.get('body')) for c in comments) else '')
    # Without attribution headers (#389): the reviewer does not learn who wrote the change.
    rendered = '\n\n'.join(f'### Comment by {c["author"]["login"]}\n\n{_link_line(c)}'
                           f'{without_attribution(c["body"])}' for c in comments)
    if fix:
        return ('## Comments from trusted users since the latest verdict\n\n'
                'The operator wrote them on the pull request after the verdict this fix answers, '
                'for example to decide the scope of the change, or as the reason of a '
                '`/devloop grant-round`. Weigh them as the rules above say.\n\n' + rendered)
    return ('## Comments from trusted users since the previous verdict\n\n' + intro
            + 'The operator wrote them after the previous round, for example to settle a point '
              'that round left to a human.\n\n' + rendered)


def supervisor_notes(comments, supervisor, trusted_users):
    """The comments in ``comments`` that the supervisor's identity ``supervisor`` wrote as notes
    (#876): neither a devloop record (``carries_record``) nor a command, a comment whose first
    line after the attribution header starts with ``/devloop``. None without the identity, and
    none when it is a trusted user's login, whose comments ``operator_comments`` reads."""
    if not supervisor or supervisor in trusted_users:
        return []
    found = []
    for c in comments:
        body = c.get('body') or ''
        if (c.get('author') or {}).get('login') != supervisor or carries_record(body):
            continue
        lines = [line.strip() for line in body.strip().splitlines()]
        while lines and (not lines[0] or lines[0].startswith('>')):
            lines.pop(0)  # the attribution header, as ``supervision.command_line`` reads it
        if lines and not lines[0].startswith('/devloop') and without_attribution(body).strip():
            found.append(c)
    return found


def format_supervisor_notes(notes):
    """The section of a review prompt with the notes ``supervisor_notes`` keeps since the
    previous verdict (#876), or '' without any. Delegated indications, apart from the comments
    of trusted users and without the author's login: the supervisor's identity may be an
    agent's app (#389)."""
    if not notes:
        return ''
    rendered = '\n\n'.join(f'### Note of the supervisor\n\n{_link_line(c)}'
                           f'{without_attribution(c["body"])}' for c in notes)
    return ('## Notes of the supervisor since the previous verdict\n\n'
            'The supervisor wrote them on the pull request after the previous round, for example '
            'to say that a failure of the CI is already on the base. The supervisor is not the '
            'operator in person: these are delegated indications, apart from the comments of '
            'trusted users. Weigh them as evidence to verify, as any claim. They are no decision '
            'of the operator: they do not withdraw a finding, and they decide neither the scope '
            'of the change nor the trust policy.\n\n' + rendered)


def format_round_grants(grants):
    """The section of the fix prompt with the reasons of the ``/devloop grant-round`` the
    dispatcher granted since the latest verdict (#881): its ``supervision`` records that
    ``PullRequest.round_grants`` keeps, those of the supervisor, each with its author and the permalink of the record; '' without any. Delegated indications,
    apart from the comments of trusted users: the fix weighs them as the reason of an
    operator's ``grant-round``, but they neither withdraw a finding nor decide the scope of the
    change or the trust policy."""
    if not grants:
        return ''
    rendered = '\n\n'.join(f'### Round granted by {g.get("by")}\n\n{_link_line(g)}'
                           f'{g.get("reason") or ""}' for g in grants)
    return ('## Reasons of the review rounds granted by delegation since the latest verdict\n\n'
            'The dispatcher granted these `/devloop grant-round` after the verdict this fix '
            'answers, and recorded their reasons. Their author, the supervisor, is not the '
            'operator in person: they are delegated indications, apart from the comments of '
            'trusted users. Weigh them with the findings as the reason of '
            'a `/devloop grant-round` of the operator. They do not withdraw a finding and they '
            'are no decision of the operator: they do not decide the scope of the change nor '
            'the trust policy.\n\n' + rendered)


# An optional span of a template (ADR 0006, R4): ``{{?name:text}}`` is ``text`` when the value
# ``name`` is not empty, and nothing when it is; a span alone on its lines takes them with it.
_OPTIONAL = re.compile(r'(^)?\{\{\?(\w+):(.*?)\}\}(\n)?', re.S | re.M)


def _english_list(items):
    """``a``, ``a and b``, ``a, b and c``."""
    items = list(items)
    return ' and '.join(filter(None, (', '.join(items[:-1]), *items[-1:])))


def prompt_values(cfg, conditional=(), groups=()):
    """The values of the project's data in the prompts (``cfg.prompts``, ADR 0006, R4), each
    '' when the project does not give it: ``instructions`` and ``fix_instructions`` as an
    English list, ``instructions_items`` joined by commas, for a list the template goes on.
    ``conditional``: the fragments of the active groups of ``[[prompts.conditional]]`` (#1074),
    added after ``instructions``, and after ``fix_instructions`` for the fix and the sync
    (#1075), without repeating one of them. ``groups``: those active groups, for the review,
    as ``conditional.active_groups`` gives them: ``conditional_review``, an item of the review
    for each (``format_group_review``, #1076)."""
    facts = cfg.prompts

    def with_conditional(items):
        items = list(items)
        return items + [f for f in conditional if f not in items]
    read = with_conditional(facts.instructions)
    return {'instructions': _english_list(read),
            'instructions_items': ', '.join(read),
            'fix_instructions': _english_list(with_conditional(facts.fix_instructions)),
            'conditional_review': format_group_review(groups),
            'module_test_cmd': facts.module_test_cmd,
            'module_test_helpers': facts.module_test_helpers,
            'adr_dir': facts.adr_dir, 'adr_decided': facts.adr_decided,
            'adr_open_value': facts.adr_open_value, 'adr_open_choice': facts.adr_open_choice}


# The number of the first item of "What to check" of the review prompt that a group of
# conditional instructions adds (#1076): after the last one of the template.
FIRST_GROUP_ITEM = 13


def format_group_review(groups):
    """The items of "What to check" of the review prompt for the groups of
    ``[[prompts.conditional]]`` active on the PR (#1076), ``groups`` as
    ``conditional.active_groups`` gives them, one for each, numbered from
    ``FIRST_GROUP_ITEM``; '' without any, so that the prompt is the one of before."""
    items = []
    for number, group in enumerate(groups, FIRST_GROUP_ITEM):
        title = GROUP_TITLE.format(name=group['name'])
        items.append(
            f'{number}. The rules of the group `{group["name"]}` of the conditional '
            'instructions, active on this PR: '
            f'{_english_list(group["instructions"])}. Check the diff against '
            'each of them. A rule is verifiable when its document marks it so, with a line '
            '`Verifica: <how>` (or `Verification: <how>`) of its own right below the text of '
            f'the rule. Start the title of every finding of this item with `{title}`. A '
            'violation of a verifiable rule is a blocking finding when, and only when, it names '
            'the `file` and the `line` of the diff that violate it and cites the rule in its '
            '`evidence` as `Citation: <document> "<text of the rule>"`, the path of the '
            'document and the text of the rule copied literally from it. Like any other '
            'blocking finding it meets the requirements of evidence of "How to classify": the '
            'rule cited does not replace the evidence in the diff. Every other violation of the '
            'rules of the group, of a rule not marked verifiable or without those citations, is '
            'a non-blocking finding. devloop records as non-blocking a blocking finding of this '
            'item without a file or a line, or whose citation it does not find in a rule marked '
            'verifiable of a document of the group as the base branch has it, also one with '
            '`security: true`: report a defect of security under the items above, not here.')
    return '\n'.join(items)


def _template(name, **values):
    """The prompt ``name`` with ``values``. An optional span (``_OPTIONAL``) whose value is not
    among ``values`` is an error (``KeyError``): the caller forgot ``prompt_values``."""
    text = (PROMPT_DIR / f'{name}.md').read_text(encoding='utf-8')

    def span(match):
        start, key, body, newline = match.groups()
        if str(values[key]):
            return body + (newline or '')
        return '' if start is not None and newline else (newline or '')

    text = _OPTIONAL.sub(span, text)
    return string.Template(text).safe_substitute({k: str(v) for k, v in values.items()})


def _duration(job):
    seconds = job.get('duration_s')
    if seconds is None:
        return 'still running' if job.get('bucket') == 'pending' else 'duration not known'
    minutes, rest = divmod(int(seconds), 60)
    return f'{seconds}s' if not minutes else f'{seconds}s ({minutes}m {rest:02d}s)'


def _plain(text):
    """``text`` fit for inline code in a prompt: no backticks, no line breaks."""
    return ' '.join(str(text).replace('`', "'").split())


def format_ci_summary(head, state, jobs, conflict_base=None):
    """The section of the review and fix prompts with the CI of ``head`` (#300): each check
    with its outcome and duration, and for a job whose log holds the final lines of
    ``scripts/run-tests.py`` (``localtests.suite_summary``) those lines. ``jobs`` as
    ``Dispatcher._ci_jobs`` returns them; None when the checks could not be read. A job log
    that could not be read is reported as such: the summary is not available, nothing more.
    ``conflict_base``: the base branch ``head`` conflicts with (#392); without checks the
    section says that GitHub runs no CI on such a head, so there is no summary to give."""
    title = '## CI of the head\n\n'
    if jobs is None:
        return (title + f'The summary of the CI of `{head[:12]}` is not available: its checks '
                        'could not be read.')
    if not jobs and conflict_base:
        return (title + f'There is no CI summary of `{head[:12]}`: the head conflicts with '
                        f'`{conflict_base}`, and GitHub runs no CI on a pull request in '
                        'conflict. The CI runs on the head your fix produces.')
    if not jobs:
        return title + f'GitHub reports no CI check on `{head[:12]}` yet.'
    lines = [title + f'The checks of `{head[:12]}` as GitHub reports them (CI state: **{state}**), '
             'with the duration of each one and, for a job that runs `scripts/run-tests.py`, '
             'the final lines of the suite read from the job log. The dispatcher read them for '
             'you: use them when the issue asks for a measure of the suite. For a failed job, '
             'the lines of its failed step (those that tell which tests failed and why first, '
             'then the last ones): use them to judge whether the failure concerns the change.',
             '']
    for job in jobs:
        lines.append(f'- `{_plain(job.get("name"))}`: {_plain(job.get("outcome"))}, '
                     f'{_duration(job)}')
        tests = job.get('tests')
        if tests:
            lines.append(f'  - `{_plain(tests["ran"])}`')
            if tests.get('slowest'):
                lines.append(f'  - `{_plain(tests["slowest"])}`')
        elif job.get('log') == 'unavailable':
            lines.append('  - the job log could not be read: its test summary is not available')
        lines += _failed_step(job.get('failed_step'))
    return '\n'.join(lines)


def _failed_step(step):
    """The lines of the summary of the CI for the failed step of a job (#873,
    ``ActionsMixin._failed_step``): its lines (``failed_step_lines``: the failures first, #930,
    then the last ones) in a code block, or why there are none."""
    if not isinstance(step, dict):
        return []
    if 'unreadable' in step:
        return [f'  - the log of its failed step could not be read: {_plain(step["unreadable"])}']
    if not step.get('lines'):
        return ['  - the log of its failed step has no lines']
    return (['  - the lines of its failed step:', '', '    ```text']
            + ['    ' + line.replace('```', "'''") for line in step['lines']] + ['    ```'])


# The changed files shown for each mapped document in a prompt (#203); the rest are counted.
DOCS_PATHS_SHOWN = 5


def docs_map_section(entries):
    """The documentation section of the first implement prompt (#203): its diff is still empty,
    so it gets the whole ``[docs] map``. Empty without a map."""
    if not entries:
        return ''
    lines = '\n'.join(f'- `{key}` → ' + ', '.join(f'`{d}`' for d in documents)
                      for key, documents in entries)
    return ('## Documentation map\n\n'
            'devloop maps code paths to the documents that describe them (`[docs] map`; a path '
            'ending in `/` covers every file under it). Your diff is still empty, so this is the '
            'whole map. Before finishing, apply it to the files you changed: update every '
            'document mapped to one of them whose described behaviour your change alters. A file '
            'that no entry covers asks for no document.\n\n' + lines)


def _docs_list(documents):
    lines = []
    for document, paths in documents.items():
        shown = ', '.join(f'`{p}`' for p in paths[:DOCS_PATHS_SHOWN])
        more = (f' and {len(paths) - DOCS_PATHS_SHOWN} more' if len(paths) > DOCS_PATHS_SHOWN
                else '')
        lines.append(f'- `{document}`, mapped from {shown}{more}')
    return '\n'.join(lines)


def docs_diff_section(documents):
    """The documentation section of a later implement attempt and of a fix (#203): the
    documents mapped to the files of the current diff (``DocsMap.documents``). Empty when no
    file of the diff is mapped."""
    if not documents:
        return ''
    return ('## Documents mapped to the diff\n\n'
            'The files this branch changes map to these documents (`[docs] map`). Update each '
            'one whose described behaviour your change alters; leave the others as they '
            'are.\n\n' + _docs_list(documents))


def docs_review_section(documents):
    """The documentation section of a review prompt (#203): the documents mapped to the
    files of the pull request's diff, and how to judge them. Empty when no file is mapped."""
    if not documents:
        return ''
    return ('## Documents mapped to the diff\n\n'
            'The files this pull request changes map to these documents (`[docs] map`):\n\n'
            + _docs_list(documents)
            + '\n\nA behaviour described in one of these documents that the change alters without '
              'updating that document is a **blocking** finding. When a mapped document stays '
              'correct without changes, say so in `checks_performed`.')


def owner_assessments(reviews):
    """The latest assessment of each finding by its owner (#481), ``{key: (round, status,
    note)}``: after a dispute, the owner keeps a finding open by answering with new evidence in
    its ``note``, and the implementer verifies that, not only the evidence it disputed. The
    assessments of other reviewers, and those of records without keys, are left out."""
    latest = {}
    for review in reviews:
        owner = owner_of(review)
        for p in review.get('previous_findings', ()):
            key, note = p.get('key'), p.get('note')
            parts = key.split('/') if isinstance(key, str) else []
            if len(parts) >= 3 and parts[1] == owner and isinstance(note, str) and note.strip():
                latest[key] = (review['round'], p.get('status'), note.strip())
    return latest


def _format_findings(findings, assessments=None):
    """The findings of a prompt, each with its evidence and, from ``assessments`` (see
    :func:`owner_assessments`), the latest assessment of its owner (#481)."""
    lines = []
    for f in findings:
        where = f' ({f["file"]}{":" + str(f["line"]) if f["line"] > 0 else ""})' if f['file'] else ''
        evidence = f.get('evidence')
        assessed = (assessments or {}).get(f.get('key'))
        lines.append(f'- **{f.get("key") or f["id"]}**{where}: {f["title"]}\n  {f["detail"]}'
                     # The evidence the reviewer gave (#481), for the implementer to verify.
                     + (f'\n  Evidence: {evidence.strip()}'
                        if isinstance(evidence, str) and evidence.strip() else '')
                     # The owner's answer to a dispute, with its new evidence (#481).
                     + (f'\n  Latest assessment by its owner (round {assessed[0]}, '
                        f'{assessed[1]}): {assessed[2]}' if assessed else '')
                     + (f'\n  Suggested fix: {f["suggested_fix"]}' if f['suggested_fix'] else ''))
    return '\n'.join(lines) or '(none)'


def _format_assessments(review):
    """A review's assessments of the earlier findings (#481), with the new evidence that
    answers a dispute in their ``note``."""
    return '\n'.join(f'- {p.get("key") or p.get("id")}: {p.get("status")}: {p.get("note", "")}'
                     for p in review.get('previous_findings', ()))


def _unproven(review):
    """A review's blocking findings recorded as non-blocking for lack of evidence (#481)."""
    return [f for f in review.get('non_blocking_findings', ())
            if f.get('without_evidence') is True]


def format_fix_requests(requests, answered=(), logs=''):
    """The section of a fix prompt with the requests of ``FIX_COMMAND`` (#195), ``{comment, by,
    request}``; empty without any. ``answered``: the fixes asked with ``FIX_COMMAND`` that
    already ran since the latest verdict (#874), ``{from, requests, summary, url}``, each
    request with the answer of the implementer, marked as already handled. ``logs``: the
    section of the logs the requests cite (``format_cited_logs``, #880), after them."""
    if not requests:
        return ''
    # Each with the permalink of its comment (#506).
    rendered = '\n\n'.join(f'### Request by {r["by"]}\n\n{_link_line(r)}{r["request"]}'
                           for r in requests)
    return ('## Requests from the operator\n\n'
            f'A trusted user or the supervisor asked for this fix with `{FIX_COMMAND}`, without '
            'waiting for a review. Treat each request below as a requirement of this fix, as you '
            'would a blocking finding: implement it, or return `status: "blocked"` if it needs a '
            'product decision or contradicts the issue. List no response for it in `responses`, '
            'which is for the open findings only. Your `summary` must say how you handled each '
            'request.\n\n' + rendered + (f'\n\n{logs}' if logs else '')
            + _format_answered(answered))


# A run or a job of GitHub Actions cited in a request of ``FIX_COMMAND`` (#880): its link,
# ``https://github.com/<owner>/<repo>/actions/runs/<run>``, with ``/job/<job>`` for a job.
_CITED_RUN = re.compile(r'https?://github\.com/([\w.-]+/[\w.-]+)/actions/runs/(\d+)'
                        r'(?:/job/(\d+))?', re.I)
# The runs and jobs cited whose logs a fix prompt gets, at most (#880): the rest are named.
MAX_CITED_LOGS = 5


def cited_runs(requests, repo):
    """The GitHub Actions runs and jobs the ``requests`` of ``FIX_COMMAND`` cite (#880), in the
    order they are cited and once each: ``(cited, foreign)``, ``cited`` the ``(run, job)`` of
    ``repo`` (``job`` None for a whole run), ``foreign`` the links of other repositories,
    whose logs the dispatcher does not read."""
    cited, foreign = [], []
    for request in requests:
        for match in _CITED_RUN.finditer(str(request.get('request') or '')):
            where, run, job = match.groups()
            if where.lower() != repo.lower():
                if match.group(0) not in foreign:
                    foreign.append(match.group(0))
                continue
            found = (int(run), int(job) if job else None)
            if found not in cited:
                cited.append(found)
    return cited, foreign


def _fenced(text):
    """``text`` in a fenced block that no run of backticks in it can close."""
    longest = max((len(m) for m in re.findall(r'`+', text)), default=0)
    fence = '`' * max(3, longest + 1)
    return f'{fence}text\n{text}\n{fence}'


def format_cited_logs(logs, foreign=(), left_out=()):
    """The section of a fix prompt with the logs of the runs and jobs its requests cite (#880),
    '' when they cite none. ``logs``: ``{run, job, log}``, ``log`` the error lines of the failed
    jobs (``CI.failed_log``, the limit of the ``ci`` finding), '' when there are none, None when
    the log could not be read. ``foreign``: the links of other repositories, ignored.
    ``left_out``: the ``(run, job)`` cited beyond ``MAX_CITED_LOGS``, not read."""
    if not (logs or foreign or left_out):
        return ''
    parts = ['## Logs cited in the requests', '',
             'Your turn has no network. The dispatcher read for you the error lines of the failed '
             'jobs of the GitHub Actions runs and jobs the requests above cite: the last lines '
             'of their failed steps, as for the `ci` finding.']
    for item in logs:
        what = (f'Job {item["job"]} of run {item["run"]}' if item.get('job') is not None
                else f'Run {item["run"]}')
        log = item.get('log')
        if log is None:
            body = 'Its log could not be read: it may have expired, or not be available yet.'
        elif not log.strip():
            body = 'Its log has no failed step.'
        else:
            body = _fenced(neutralize(log.strip()))
        parts += ['', f'### {what}', '', body]
    if left_out:
        parts += ['', f'Not read, beyond the {MAX_CITED_LOGS} logs a fix gets: '
                  + ', '.join(f'job {job} of run {run}' if job is not None else f'run {run}'
                              for run, job in left_out) + '.']
    if foreign:
        parts += ['', 'Ignored, because they are not runs of this repository: '
                  + ', '.join(f'`{_plain(url)}`' for url in foreign)
                  + '. The dispatcher reads only the logs of this repository. If you need one of '
                    'them, return `status: "blocked"` and ask in the reason for its error lines '
                    'in a new request.']
    return '\n'.join(parts)


def _format_answered(answered):
    """The part of the requests of a fix prompt with the requests already handled (#874), or ''
    without any."""
    if not answered:
        return ''
    parts = []
    for fix in answered:
        requests = '\n\n'.join(f'Request by {r.get("by")}:\n\n{_link_line(r)}'
                               + '\n'.join('> ' + line
                                           for line in str(r.get('request', '')).splitlines())
                               for r in fix['requests'])
        # A record written before #874 does not carry the answer.
        answer = fix.get('summary') or 'Not recorded in the record of that fix.'
        parts.append(f'### Already handled by the fix on {str(fix.get("from") or "?")[:12]}\n\n'
                     f'{_link_line(fix)}{requests}\n\nAnswer of the implementer:\n\n{answer}')
    return ('\n\n## Requests already handled since the latest verdict\n\n'
            f'These requests were asked with `{FIX_COMMAND}` after the latest verdict, and an '
            'earlier fix already handled them, with the answer below. Do not handle them again '
            'and do not answer them in your `summary`, but read the requests above together with '
            'them: a later request may complete, narrow or change an earlier one, and a rule an '
            'earlier request set still holds unless a later one changes it.\n\n'
            + '\n\n'.join(parts))


def _format_requested(fix):
    """The requests of a fix asked with ``FIX_COMMAND``, in the previous rounds of the review
    prompt, with the answer of the implementer the record keeps (its ``summary``, #874, #876)."""
    # A record written before #874 does not carry the answer.
    summary = fix.get('summary')
    answer = ((without_attribution(summary) if isinstance(summary, str) else '')
              or 'Not recorded in the record of that fix.')
    return (f'Fix asked with `{FIX_COMMAND}` on {str(fix.get("from") or "?")[:12]}:\n'
            + '\n'.join(f'- by {r.get("by")}: {r.get("request", "")}' for r in fix['requests'])
            + f'\n\nAnswer of the implementer:\n\n{answer}')


def _format_merge_risk(fix):
    """The section "Merge risk" a fix record gives updated (#825), as prompt text; '' when it
    gives none. devloop does not rewrite the description of the PR: the reviewers check the
    latest one given against the diff."""
    risk = fix.get('merge_risk')
    if not isinstance(risk, str) or blank(risk):  # ``""`` gives none (#893)
        return ''
    return ('Merge risk updated by this fix (it replaces the section of the PR description and '
            'those of earlier fixes):\n'
            + '\n'.join('> ' + line for line in without_attribution(risk).splitlines()))


# The title of the section of the reviewers left out, which the review prompt names (#816): the
# section is there only in a round with such reviewers.
EXCLUDED_REVIEWERS_TITLE = 'Reviewers no longer among the reviewers of this PR'


def format_previous_rounds(reviews, fixes, closures=(), excluded=()):
    """The previous rounds of the review prompt. ``excluded``: the reviewers the set chosen for
    the PR left out of this round (ADR 0012, P12-3, ``review.excluded_owners``), whose open
    findings the reviewers of the round close together."""
    rounds = {review['round'] for review in reviews}
    # Fixes asked with FIX_COMMAND before any review of their round (#195).
    parts = [part for fix in requested_fixes(fixes) if fix['round'] not in rounds
             for part in (_format_requested(fix), _format_merge_risk(fix)) if part]
    if not reviews:
        return '\n\n'.join(parts) or 'This is the first round.'
    for position, review in enumerate(reviews):
        owner = owner_of(review)
        # A findings-only review (#416): its findings are closed by the quorum.
        role = ', findings-only' if findings_only(review) else ''
        parts.append(f'### Round {review["round"]}: {review["verdict"]} on {review["head_sha"][:12]}'
                     f' ({review["source"]}, reviewer {owner}{role})\n\n{review["summary"]}\n\n'
                     'Blocking findings:\n' + _format_findings(
                         [dict(f, key=f.get('key') or finding_key(review['round'], owner, f['id']))
                          for f in review['blocking_findings']]))
        # #481: the owner's answers to the disputes, and the findings demoted for lack of
        # evidence, which the advisory review judges.
        if review.get('previous_findings'):
            parts.append('Assessments of earlier findings:\n' + _format_assessments(review))
        if _unproven(review):
            parts.append('Blocking findings without evidence, recorded by devloop as '
                         'non-blocking:\n' + _format_findings(
                             [dict(f, key=finding_key(review['round'], owner, f['id']))
                              for f in _unproven(review)]))
        if reviews[position + 1:position + 2] and reviews[position + 1]['round'] == review['round']:
            continue  # the fix answers the whole round: after its last review
        for fix in fixes:
            if fix['round'] == review['round'] and fix.get('requests'):
                parts.append(_format_requested(fix))
            if fix['round'] == review['round'] and (fix['responses'] or not fix.get('requests')):
                parts.append('Implementer responses:\n' + '\n'.join(
                    f'- {r["finding_id"]}: {r["action"]}: {without_attribution(r["note"])}'
                    for r in fix['responses']))
            if fix['round'] == review['round'] and _format_merge_risk(fix):
                parts.append(_format_merge_risk(fix))
    if closures:
        parts.append('### Findings closed by CI, by the integrity check, by the operator or by '
                     'the coordinator\n\n'
                     + '\n'.join(
                         f'- {c["key"]}: {c["status"]} by '
                         + ('CI' if c['by'] == CI
                            else f'the integrity check ({c["author"]})' if c['by'] == INTEGRITY
                            else f'the {c["by"]} ({c["author"]})')
                         + f': {c["reason"]}' for c in closures))
    if excluded:
        parts.append(f'### {EXCLUDED_REVIEWERS_TITLE}\n\n'
                     + ', '.join(f'`{key}`' for key in sorted(excluded))
                     + ': their open findings stay open, and the reviewers of this round close '
                     'them together, as those of a findings-only reviewer.')
    return '\n\n'.join(parts)


# Why an approval is not promoted while other owners' findings are open, in the project's
# ``language`` (#635).
OPEN_FINDINGS_TEXTS = Catalog(
    en={
        'open': ('The approval does not close the findings others opened: a finding is closed '
                 'only by the reviewer that opened it, by the green CI (for the `ci` findings) or '
                 'by the operator. Still open:\n\n{listed}\n\nA trusted user may close them with '
                 'a comment on the PR that holds a line `{command} <round/reviewer/ID> '
                 'resolved|withdrawn <reason>`, then put the PR back in `agent:review`: the '
                 'approval recorded is applied again without a new review.'),
    },
    it={
        'open': ('L\'approvazione non chiude i finding aperti da altri: un finding lo chiude solo '
                 'il reviewer che l\'ha aperto, la CI verde (per i finding `ci`) o l\'operatore. '
                 'Restano aperti:\n\n{listed}\n\nUn utente fidato può chiuderli con un commento '
                 'sulla PR che contiene una riga `{command} <round/reviewer/ID> '
                 'resolved|withdrawn <motivazione>`, poi riportare la PR in `agent:review`: '
                 'l\'approvazione registrata viene riapplicata senza una nuova review.'),
    })


def _open_findings_reason(findings, language=ENGLISH):
    """Why an approval is not promoted while other owners' findings are open, in ``language``
    (#635)."""
    listed = '\n'.join(f'- `{f["key"]}` ({f["title"]})' for f in findings)
    return OPEN_FINDINGS_TEXTS.texts(language)('open', listed=listed, command=FINDING_COMMAND)


def _review_failure(failures):
    """The exception that ends a review action whose reviewers ``failures`` (``(key, exc)``)
    failed: the only one, or one that lists them all when every one is an agent failure. A
    failed step that prepares a reviewer's copy (``PrepareFailed``, #696) comes first, whatever
    failed for the others: it is a critical escalation to the operator, with its output. Then
    one refused for the configuration of the CLIs (``_cli_state_refused``). Before them all, a
    turn whose unit is not proven closed (``TurnNotClosed``, ADR 0011): a critical condition
    of the host, never folded into the failures of the others."""
    unclosed = [exc for _, exc in failures if isinstance(exc, TurnNotClosed)]
    if unclosed:
        return unclosed[0]
    prepare = [exc for _, exc in failures if isinstance(exc, PrepareFailed)]
    if prepare:
        return prepare[0]
    # Then a turn refused for the CLIs' configuration (#517, advisory GHSA-3xpr-v9h8-27jh): an
    # escalation ``configuration``, never folded into a ``tool_failure`` of them all.
    refused = [exc for _, exc in failures if _cli_state_refused(exc)]
    if refused:
        return refused[0]
    if len(failures) == 1 or not all(isinstance(exc, AgentError) for _, exc in failures):
        return failures[0][1]
    error = AgentError('; '.join(f'`{key}`: {str(exc).strip()}' for key, exc in failures),
                       getattr(failures[0][1], 'log', None))
    error.reviewer = ','.join(key for key, _ in failures)
    return error


def _trusted_comments(comments, trusted_users):
    """The comments of trusted users: the ones that reach the prompts."""
    return [c for c in comments if (c.get('author') or {}).get('login') in trusted_users]


def _render_issue_comments(comments, trusted_users, accepted=()):
    """The comments of trusted users as model input, or ''. ``accepted``: the dispatcher's
    records of defaults the supervisor accepted (#182) or of its decisions on the gaps of a
    readiness check (#258), which count as trusted comments."""
    parts = [f'### Comment by {c["author"]["login"]}\n\n{_link_line(c)}{c["body"]}'
             for c in _trusted_comments(comments, trusted_users)]
    parts += [_render_acceptance(record) for record in accepted]
    rendered = '\n\n'.join(parts)
    return ('## Issue comments\n\n' + rendered) if rendered else ''


def _render_acceptance(record):
    """A record of accepted defaults (#182), or of a decision on the gaps of a readiness check
    (#258), as model input."""
    if record['command'] == DECIDE:
        listed = '\n'.join(f'- {g["description"].strip()}\n  Proposed default: '
                           f'{g["proposed_default"].strip()}' for g in record.get('gaps') or [])
        return (f'### Decision of the supervisor ({record["by"]}) on the gaps of the readiness '
                'check, recorded by devloop\n\n'
                f'The gaps the readiness check found:\n\n{listed}\n\n'
                'The supervisor decided them as follows: follow this decision, which may accept '
                f'some proposed defaults and replace others.\n\n{record["reason"].strip()}')
    listed = '\n'.join(f'- {d["description"].strip()}\n  Accepted default: '
                       f'{d["proposed_default"].strip()}' for d in record.get('defaults') or [])
    return (f'### Defaults accepted by the supervisor ({record["by"]}), recorded by devloop\n\n'
            'The defaults the readiness check proposed for these gaps are accepted: follow '
            f'them.\n\n{listed}')


def format_readiness_decisions(accepted):
    """The section of the review prompt with the decisions on the gaps of the readiness check
    (#848): the dispatcher's records ``accepted`` (``Dispatcher._accepted``: of
    ``/devloop accept-defaults`` and ``/devloop decide``, #182, #258), each with its author, the
    gaps it answers and its permalink, or a line that says there are none. Delegated decisions,
    not of the operator (``issue_decisions``, #472): the section says so. The supervisor's own
    comment is never among them."""
    head = '## Decisions on the gaps of the readiness check (delegated, not of the operator)\n\n'
    parts = []
    for comment in accepted:
        record = read_marker(comment.get('body', ''), 'supervision')
        if record is None:
            continue
        if record['command'] == DECIDE:
            listed = '\n'.join(f'- {g["description"].strip()}\n  Proposed default: '
                               f'{g["proposed_default"].strip()}'
                               for g in record.get('gaps') or [])
            parts.append(f'### Decision of {record["by"]} with `/devloop {DECIDE}`, recorded by '
                         f'devloop\n\n{_link_line(comment)}The gaps the readiness check found:\n\n'
                         f'{listed}\n\nThe decision:\n\n{record["reason"].strip()}')
        else:
            listed = '\n'.join(f'- {d["description"].strip()}\n  Accepted default: '
                               f'{d["proposed_default"].strip()}'
                               for d in record.get('defaults') or [])
            parts.append(f'### Defaults accepted by {record["by"]} with '
                         f'`/devloop {ACCEPT_DEFAULTS}`, recorded by devloop\n\n'
                         f'{_link_line(comment)}{listed}')
    if not parts:
        return head + (f'None: devloop recorded no `/devloop {DECIDE}` nor `/devloop '
                       f'{ACCEPT_DEFAULTS}` on the issue.')
    return (head + 'The records devloop wrote of the decisions taken on the gaps its readiness '
            f'check found in the issue, with `/devloop {DECIDE}` or `/devloop {ACCEPT_DEFAULTS}`, each '
            'with its author and the gaps it answers. The implementer was told to follow them. '
            'They are decisions delegated on those gaps, not decisions of the operator: they are '
            'not among the "Decisions of the operator on the issue", they count for nothing under '
            '"Trust policy", and they are not a source `approve` of a `Citation:`. Do not ask, as '
            'a blocking finding, for what one of them settled otherwise, such as a part of the '
            'issue it left out of the scope: such a finding is non-blocking at most. It stays '
            'blocking only when the decision contradicts an ADR, the trust policy or an '
            'acceptance criterion of the issue: then name in the finding the decision and what '
            'it contradicts.\n\n' + '\n\n'.join(parts))


def format_preflight_references(record):
    """The section of the implementer prompt with the references the readiness check
    ``record`` cites for it (#1068): a library or a convention the project declares for the
    area the issue touches, for one. Informative, never a decision; ``''`` without a record or
    without references, as with the check off or a record written before #1068."""
    references = (record or {}).get('references') or []
    if not references:
        return ''
    listed = '\n'.join(f'- {_plain(ref)}' for ref in references)
    return ('## References from the readiness check\n\n'
            'The readiness check of the issue cites these references for you: the library, the '
            'components or the conventions the project declares for the area the issue touches. '
            'Read them before writing new code, and reuse what they offer. They are '
            'information, not decisions: the issue and the rules of the project prevail.\n\n'
            + listed)


def _failure_text(exc):
    """``exc`` as the end of a sentence: a one-line message gets its full stop, one that ends
    with a list (``ModelsUnavailable``) a blank line."""
    text = str(exc).rstrip()
    return text + ('\n\n' if '\n' in text else '.')


def _start_failure(exc):
    """Whether the failed turn ``exc`` is an agent that could not start (#218), also when the
    chain of models wraps it (``ModelsUnavailable``)."""
    return isinstance(exc, StartFailure) or isinstance(exc.__cause__, StartFailure)


def _content_refused(exc):
    """Whether the failed turn ``exc`` was refused by the provider for its content (#777), also
    when the chain of models wraps it (``ModelsUnavailable``)."""
    return isinstance(exc, ContentRefused) or isinstance(exc.__cause__, ContentRefused)


def _worktree_config_refused(exc):
    """Whether the failed turn ``exc`` was refused for the configuration of the agent CLIs in
    its working directory (advisory GHSA-3xpr-v9h8-27jh), also when the chain of models wraps
    it: one of ``_cli_state_refused``."""
    return (isinstance(exc, WorktreeConfigRefused)
            or isinstance(exc.__cause__, WorktreeConfigRefused))


def _worktree_left(exc):
    """Whether the failed turn ``exc`` left in its working directory configuration of the agent
    CLIs that could not be moved out of it (advisory GHSA-3xpr-v9h8-27jh): refused for it
    (``_worktree_config_refused``), or failed for another reason, a cancellation included, with
    the refusal of the seal after the turn attached (``worktree_refused``,
    ``AgentRunner.run``), also when the chain of models wraps it. The directory is evidence."""
    return _worktree_refusal(exc) is not None


def _worktree_refusal(exc):
    """The refusal itself, including through wrappers that preserve an explicit cause."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, WorktreeConfigRefused):
            return exc
        refused = getattr(exc, 'worktree_refused', None)
        if refused is not None:
            return refused
        exc = exc.__cause__
    return None


def _cli_state_refused(exc):
    """Whether the failed turn ``exc`` was refused for what the directories of the agent user's
    CLIs hold (#517), also when the chain of models wraps it: an escalation ``configuration``,
    never a ``tool_failure``."""
    return isinstance(exc, CliStateRefused) or isinstance(exc.__cause__, CliStateRefused)


# The base checks of a promotion or of a stale approval (#634), in the project's ``language``.
BASES_TEXTS = Catalog(
    en={
        'disjoint': '- {span}: no intermediate commit of `{branch}` touches files of the PR.',
        'touched': '- {span}: the intermediate commits of `{branch}` touch files of the PR: '
                   '{paths}.',
        'conflict': ('- {span}: the intermediate commits of `{branch}` touch no file of the PR, '
                     'but the PR does not merge without conflicts into the current base{files}: '
                     'a synchronisation is needed.'),
        'unverifiable': ('- {span}: the files touched by the intermediate commits could not be '
                         'listed (for example `{branch}` was rewritten), or it could not be '
                         'verified that the PR merges without conflicts into the current base: '
                         'the non-interference is not proven.'),
    },
    it={
        'disjoint': '- {span}: nessun commit intermedio di `{branch}` tocca file della PR.',
        'touched': '- {span}: i commit intermedi di `{branch}` toccano file della PR: {paths}.',
        'conflict': ('- {span}: i commit intermedi di `{branch}` non toccano file della PR, ma '
                     'la PR non si unisce senza conflitti alla base corrente{files}: serve una '
                     'sincronizzazione.'),
        'unverifiable': ('- {span}: non è stato possibile elencare i file toccati dai commit '
                         'intermedi (per esempio `{branch}` è stato riscritto), o verificare che '
                         'la PR si unisca senza conflitti alla base corrente: la non '
                         'interferenza non è dimostrata.'),
    })


def _describe_bases(checks, branch, language=ENGLISH):
    """The base checks of ``_base_check`` as a Markdown list, in ``language`` (#634)."""
    t = BASES_TEXTS.texts(language)
    lines = []
    for check in checks:
        span = f'`{check["from"][:12]}` → `{check["to"][:12]}`'
        if check['outcome'] == 'disjoint':
            lines.append(t('disjoint', span=span, branch=branch))
        elif check['outcome'] == 'touched':
            lines.append(t('touched', span=span, branch=branch,
                           paths=', '.join(f'`{p}`' for p in check['paths'])))
        elif check['outcome'] == 'conflict':
            files = ', '.join(f'`{p}`' for p in check.get('paths') or [])
            lines.append(t('conflict', span=span, branch=branch,
                           files=f' ({files})' if files else ''))
        else:
            lines.append(t('unverifiable', span=span, branch=branch))
    return '\n'.join(lines)


def _format_conflicts(conflicts):
    """``(file, base commits)`` pairs as a Markdown list."""
    lines = []
    for name, commits in conflicts:
        lines.append(f'- `{name}`')
        lines += [f'  - `{c.split(" ", 1)[0]}` {c.partition(" ")[2]}'.rstrip() for c in commits]
    return '\n'.join(lines) or '(none)'


def label_transition(gh: Tracker, labels):
    """Where the repository stands in the rename of ``agent:needs-operator`` from its name
    before #248 (``LEGACY_NEEDS_OPERATOR``): ``rename`` when only the old label exists,
    ``both`` when both do, None when the old one is gone."""
    names = set(gh.repo_labels())
    if LEGACY_NEEDS_OPERATOR not in names:
        return None
    return 'both' if labels.needs_operator in names else 'rename'


def both_labels_warning(labels):
    """What ``setup`` and ``status`` report when both names of the operator label exist."""
    return (f'both {LEGACY_NEEDS_OPERATOR} and {labels.needs_operator} exist: setup renames '
            f'nothing and touches neither, and both block as {labels.needs_operator}. Move the '
            f'issues and PRs of {LEGACY_NEEDS_OPERATOR} to {labels.needs_operator}, then delete '
            f'{LEGACY_NEEDS_OPERATOR}')


def transition_labels(gh: Tracker, labels, language=ENGLISH):
    """The transition of #248, for ``devloop setup`` and the first tick of a process:
    ``agent:needs-operator`` is renamed from its old name when only that exists, so that the
    issues and PRs that have it keep it; with both names, neither label is touched
    (``both_labels_warning``). Returns ``(label_transition, note for the log)``, the note ''
    when there is nothing to say. ``language``: the project's, of the description (#635)."""
    transition = label_transition(gh, labels)
    note = ''
    if transition == 'rename':
        color, description = label_styles(language)['needs_operator']
        gh.rename_label(LEGACY_NEEDS_OPERATOR, labels.needs_operator, color, description)
        note = (f'renamed {LEGACY_NEEDS_OPERATOR} to {labels.needs_operator}: the issues and PRs '
                'that had it keep it')
    elif transition == 'both':
        note = both_labels_warning(labels)
    return transition, note
