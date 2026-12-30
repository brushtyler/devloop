"""Headless invocation of the agent CLIs with schema-validated final output."""

import json
import math
import os
import re
import secrets
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .agentuser import SCHEMAS, TURNS, AgentUserError, SharedDir, cleared_for
from .config import agy_effort, key_role, quota_group_of
from .follow import codex_session_paths, find_codex_session, open_regular_ro
from .markdown import agent_bot, devloop_version, header, parse_version
from .quota import (CODEX_WINDOW_NAMES, WINDOWS as CLAUDE_QUOTA_WINDOWS, exhausted_reset_epoch,
                    exhausted_windows, normalize_window)
from .schema import load_schema, schema_path, validate, with_defaults, SchemaError
from .turnunit import TurnNotClosed, split_outcome, unit_env
from .unavailability import MODEL, QUOTA, delimited, iso, reset_match, reset_seconds
from .workspace import (Cancelled, WorkspaceError, cli_config_in, git_config_env,
                        partial_text, run_in_group)

MODES = ('write', 'review')
# With an agent user (#415): the file codex writes its final message to, in the directory of
# the turn (``agentuser.SharedDir.new_dir``).
FINAL_MESSAGE = 'last.json'
# The tools that start sub-agents, denied in every claude turn (issue #219): a headless turn
# ends with the final answer and does not wait for a sub-agent still running in the background,
# and these tools can run in the background. Agent was called Task before; Workflow runs its
# sub-agents in the background only.
CLAUDE_DENIED_TOOLS = ('Agent', 'Task', 'Workflow')
# One user runs every turn (#438): what a turn writes in the home must not reach the turns after
# it. The auto memory of ``~/.claude/projects/<project>/memory``, shared by the worktrees of a
# repository, is neither loaded nor written; the MCP servers of ``~/.claude.json``, which the
# agent user writes, are ignored by ``--strict-mcp-config``. The command-line settings
# carry the same memory setting as the environment. Config refuses ``--settings``,
# ``--setting-sources``, ``--mcp-config``, ``--plugin-dir``, ``--plugin-url`` and ``--add-dir``
# in ``write_args`` and ``review_args`` for Claude at startup.
CLAUDE_TURN_ENV = {'CLAUDE_CODE_DISABLE_AUTO_MEMORY': '1'}
CLAUDE_TURN_SETTINGS = {'autoMemoryEnabled': False, 'env': dict(CLAUDE_TURN_ENV)}
# The settings of the project in the working directory are code the turn can write: their hooks
# run commands outside the turn's allowed tools, with their own ``env``, in every later turn of
# the same worktree and in the review of its copy if the settings are loaded. With
# ``--setting-sources user``, Claude skips the project's settings and ``CLAUDE.md``. The prompt
# names the instructions to read (``[prompts] instructions``).
CLAUDE_SETTING_SOURCES = 'user'
# A blocked turn whose reason says that background work was still running (issue #219): the
# turn ended before its own work, a failure of the tool rather than of the change. Both
# patterns must match the same sentence. "Before" counts only with a verb of completion
# ("prima che l'audit si concludesse"): "prima che venga introdotto il job" describes a
# decision to take, not work left running. A reason that asks for the operator's decision
# stays a block, whatever else it says.
_BACKGROUND = re.compile(r'background|parallel|sotto-?agent|sub-?agent', re.I)
_UNFINISHED = re.compile(r'in corso|ancora attiv|still (running|active|in progress)'
                         r'|not (yet )?(finish|complet|done|conclu)'
                         r'|non (ancora )?(conclus|terminat|finit|complet)'
                         r'|prima che\b.*\b(conclud|conclus|termin|finiss|finit|complet)'
                         r'|before\b.*\b(finish|complet|conclu|ended\b|(was|were) done)', re.I)
_DECISION = re.compile(r'decisione|decidere|decida|operatore|\bdecision|\bdecide|operator'
                       r'|product call', re.I)


def background_unfinished(reason):
    """Whether the ``blocked_reason`` of a turn says that background work (sub-agents, parallel
    tasks) was still running when the turn ended (issue #219). A reason that asks for a
    decision of the operator is never one: the block is the operator's."""
    if _DECISION.search(reason or ''):
        return False
    return any(_BACKGROUND.search(s) and _UNFINISHED.search(s)
               for s in re.split(r'[.;:!?\n]+', reason or ''))
CREDENTIAL_VARS = ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN',
                   'SSH_AUTH_SOCK', 'GIT_CONFIG_PARAMETERS')


def isolated_env(gh_config_dir, base=None, git_config=()):
    """Environment for agent CLIs and the test command: no GitHub credentials in reach of `gh`
    or `git`. ``git_config``: further ``(key, value)`` pairs applied to every git command, after
    those below.

    - ``gh`` gets an empty config directory and no token variables;
    - git may only use local repositories (``GIT_ALLOW_PROTOCOL=file``), so neither SSH keys nor
      HTTPS credentials can be used, whatever the config files say;
    - as further layers, credential helpers, askpass programs (``GIT_ASKPASS`` overrides
      ``core.askPass``), preconfigured authentication headers and SSH are disabled;
    - ``DEVLOOP_APP_KEY_DIR`` points to a directory without keys, so the GitHub App helpers in
      the worktree (``devloop.apps``, ``scripts/agent-token.py``) find no app key: the dispatcher
      does every GitHub write.

    This prevents accidental use of the operator's credentials, not deliberate access: code
    running as the same system user can still read files. The isolation comes from the agent
    user (``[agent_user]``, ``agentuser``, #415), which cannot read the keys at all.
    """
    env = {k: v for k, v in (os.environ if base is None else base).items()
           if k not in CREDENTIAL_VARS and not k.startswith('GIT_CONFIG_')}
    env.update(git_config_env([('credential.helper', ''), ('http.extraHeader', ''),
                               *git_config]))
    env.update({'GH_CONFIG_DIR': str(gh_config_dir), 'GIT_ALLOW_PROTOCOL': 'file',
                'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': 'false', 'SSH_ASKPASS': 'false',
                'GIT_SSH_COMMAND': 'false',
                'DEVLOOP_APP_KEY_DIR': str(Path(gh_config_dir) / 'no-app-keys')})
    return env


class AgentError(RuntimeError):
    """A failed turn. ``log``: the turn's local log; ``tail``: for a turn the dispatcher stopped
    (a timeout, issue #215), the last lines of its output, cleaned by ``output_tail``, or ''.
    ``timed_out``: the turn was stopped after the runner's timeout (#374)."""

    tail = ''
    timed_out = False

    def __init__(self, message, log=None):
        super().__init__(message)
        self.log = log


TAIL_LINES = 10
TAIL_WIDTH = 300
COMMAND_WIDTH = 200
_SECRET_NAME = re.compile(r'KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL', re.I)
# Values of secret-looking variables shorter than this are replaced only as whole words, however
# short: a value such as ``pw1`` would otherwise be blanked inside longer words too. A known
# secret is never published, even at the cost of blanking a common word (``1`` of ``ran 1 test``).
_SECRET_WORD = 8
_PEM = re.compile(r'-----BEGIN [^-]+-----.*?(?:-----END [^-]+-----|\Z)', re.S)
_CREDENTIAL = re.compile(r'(?<![A-Za-z0-9_])(?:sk-[A-Za-z0-9_-]{20,}'
                         r'|(?:ghp_|ghs_|gho_|ghu_|ghr_|github_pat_)[A-Za-z0-9_]{20,}'
                         r'|AKIA[A-Z0-9]{16}|Bearer\s+[A-Za-z0-9._~+/-]{20,}=*)(?![A-Za-z0-9_])')
# The value assigned to a secret-looking name, whatever its length: ``DB_PASSWORD=x``,
# ``api-key: x``, ``"token": "x"``, also inside the JSON events of a CLI (``\"x\"``). The word
# must be a whole part of the name: ``KeyError: 'x'`` and ``input_tokens: 3`` stay. A quoted
# value is replaced up to its closing quote, spaces, separators and escaped quotes included, or
# to the end of the line when the quote is not closed: ``"open \"se\" same"`` in shell or JSON,
# ``'a b'``, and ``\"a \\\"b\\\" c\"`` inside a JSON string.
_ASSIGNED = re.compile(
    r'(?<![A-Za-z0-9])((?:[A-Za-z0-9]+[_.-])*(?:key|token|secret|password|passwd|credentials?)'
    r'(?:[_.-][A-Za-z0-9]+)*(?![A-Za-z0-9])\\?["\']?\s*[=:]\s*)'
    r'(?:(\\")(?:\\\\(?:\\.|[^\\"\n])|\\[^"\\\n]|[^"\\\n])*(\\"|$)'  # inside a JSON string
    r'|(")(?:\\.|[^"\\\n])*("|$)'
    r"|(')[^'\n]*('|$)"
    r'|[^\s"\'`\\,;&|]+)', re.I | re.M)


def _redact_assigned(match):
    quotes = [q for q in match.groups()[1:] if q is not None]
    opening, closing = quotes if quotes else ('', '')
    return f'{match.group(1)}{opening}[REDACTED]{closing}'


# A terminal escape sequence (colours, cursor, titles), raw or as the JSON events of a CLI
# write it (``\u001b``): it would hide what follows it, an absolute path for example.
_ESC = r'(?:\x1b|\\u001[bB]|\\x1[bB]|\\033)'
_ANSI = re.compile(_ESC + r'(?:\[[0-?]*[ -/]*[@-~]'  # CSI: colours, cursor
                   r'|\][^\x07\x1b\n]*?(?:\x07|\\u0007|' + _ESC + r'\\{1,2})'  # OSC: titles, links
                   r'|[@-Z^_])')  # other two-character sequences
# An absolute path: a slash not preceded by a word, a dot, a tilde or another slash (save the
# ``\n``, ``\t`` and ``\r`` of a JSON string), followed by one or more segments. Relative
# paths, ``~/…`` and URLs (``//`` after the scheme) do not match.
_ABSOLUTE = re.compile(r'(?:(?<=\\[nrt])|(?<![\w.~/\\]))(?:/[^\s/\'"`,;:()\[\]{}<>|\\]+)+/?')


def _local_path(match):
    name = match.group(0).rstrip('/').rsplit('/', 1)[-1]
    return f'…/{name}' if name else '…'


def public_text(text, workdir=None, env=None):
    """``text`` written by an agent, cleaned for a public comment (issue #215): terminal escape
    sequences removed; private keys, credentials, values assigned to secret-looking names and
    the values of secret-looking variables of ``env`` (default ``os.environ``) replaced with
    ``[REDACTED]``; paths inside ``workdir`` made relative and any other absolute path reduced
    to its last segment."""
    text = _ANSI.sub('', text)
    values = {v for k, v in (os.environ if env is None else env).items()
              if _SECRET_NAME.search(k) and isinstance(v, str) and v.strip()}
    text = _PEM.sub('[REDACTED]', text)
    for secret in sorted(values, key=lambda v: (-len(v), v)):
        if len(secret) >= _SECRET_WORD:
            text = text.replace(secret, '[REDACTED]')
        else:
            text = re.sub(r'(?<![A-Za-z0-9_])' + re.escape(secret) + r'(?![A-Za-z0-9_])',
                          '[REDACTED]', text)
    text = _CREDENTIAL.sub('[REDACTED]', text)
    text = _ASSIGNED.sub(_redact_assigned, text)
    if workdir is not None:
        roots = {str(Path(workdir)), os.path.realpath(workdir)}
        for root in sorted((r.rstrip('/') for r in roots if r.rstrip('/')), key=len,
                           reverse=True):
            text = re.sub(re.escape(root) + r'(?=[/\s\'"`:,;)\]}\\]|$)', '.', text,
                          flags=re.M)
    return _ABSOLUTE.sub(_local_path, text)


def _cut(line, width):
    return line if len(line) <= width else line[:width - 1] + '…'


def output_tail(stdout, stderr, workdir=None, env=None, lines=TAIL_LINES, width=TAIL_WIDTH):
    """The last ``lines`` non-blank lines of a turn's output (stdout, then stderr), cleaned by
    ``public_text`` for a public comment (issue #215), each cut to ``width`` characters. ''
    when the turn wrote nothing."""
    text = public_text(f'{stdout or ""}\n{stderr or ""}', workdir, env)
    kept = [line.rstrip() for line in text.splitlines() if line.strip()][-lines:]
    return '\n'.join(_cut(line, width) for line in kept)


def last_command(kind, stdout):
    """The last command the turn's output says the agent ran or started, as written, or None
    when the CLI does not expose it (issue #215). Only codex does, with ``--json``: its
    ``command_execution`` items. claude writes its JSON only at the end, without the commands;
    agy's ``step_update`` events are read only for a denied permission (``step_target``)."""
    if kind != 'codex':
        return None
    found = None
    for line in (stdout or '').splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get('item') if isinstance(event, dict) else None
        if (isinstance(item, dict) and item.get('type') == 'command_execution'
                and isinstance(item.get('command'), str) and item['command'].strip()):
            found = item['command']
    return found


def public_command(kind, stdout, workdir=None, env=None, width=COMMAND_WIDTH):
    """``last_command`` cleaned by ``public_text`` for the turn's ledger marker, on one line
    and cut to ``width`` characters; None when the CLI does not expose it."""
    command = last_command(kind, stdout)
    if command is None:
        return None
    return _cut(' '.join(public_text(command, workdir, env).split()), width) or None


class EnvelopeError(AgentError):
    """The CLI's JSON envelope says, explicitly, that the turn failed."""


class ModelUnavailable(AgentError):
    """A failed turn whose output says that the model is unavailable (issue #121). The message
    is the one the plain failure would have; ``reason`` says what matched. ``resets_at``: the
    epoch the error announces the model back at (``Resets in <duration>`` after the failure
    was detected, #151), or None when it announces none. ``kind`` (ADR 0010, section 3.2):
    ``QUOTA`` (quota exhaustion, affects the model's quota group) or ``MODEL`` (single-model
    unavailability, such as a retired or unknown model)."""

    def __init__(self, message, log=None, reason='', resets_at=None, kind=MODEL):
        super().__init__(message, log)
        self.reason = reason
        self.resets_at = resets_at
        self.kind = kind


class ContentRefused(AgentError):
    """A failed turn whose CLI error messages say that the provider refused its content, such
    as codex's safety filter (#777, ``refusal_patterns``): a failure of the tool, never the
    model's unavailability. ``refusal``: the provider's message, cleaned for a public comment
    (``public_text``) and cut as an unavailability reason is."""

    def __init__(self, message, log=None, refusal=''):
        super().__init__(message, log)
        self.refusal = refusal


class PermissionDenied(AgentError):
    """An agy turn that exited 0 with no output because headless mode denied a permission it
    cannot ask for (issue #180): a failure of the tool, not of the change. ``permission`` is the
    denied one, as agy names it; ``target`` the denied step of agy's events or else the last
    action agy's JSON lists as denied (``denied_target``), as compact JSON, or None when agy
    does not report it."""

    def __init__(self, message, log=None, permission='', target=None, command=None,
                 command_class=''):
        super().__init__(message, log)
        self.permission = permission
        self.target = target
        # The command line of that action, cleaned by ``public_text``, or None when agy's JSON
        # does not report it (#319).
        self.command = command
        # How that command line, read whole before it is cleaned and cut, stands against the
        # prefixes of the turn (``denied_class``, #836), '' without a command.
        self.command_class = command_class

    def denied(self):
        """What was denied, for the retry prompt, the log and the escalation (#319): the
        command when agy reports it, else ``command not reported by agy`` with the action it
        does report; for another permission, its target. In English, as the rest of the error
        (#635)."""
        if self.command:
            return f'command `{self.command}`'
        if self.permission == 'command':
            return f'command not reported by agy (action: {self.target or "not reported"})'
        return f'target {self.target or "not reported by agy"}'


class NoOutput(AgentError):
    """An agy turn that exited 0 with no result and no error (issue #222): empty stdout with
    ``run ended with no output`` on stderr, or a JSON envelope without ``structured_output``,
    without an error and without ``denied_actions``. The model was not usable for that turn,
    maybe only for a moment: the dispatcher moves on to the next model of the chain, or runs
    the last one once more, and never remembers it as unavailable (#151)."""


class TurnCancelled(AgentError):
    """A turn devloop stopped, or did not start, because its result was no longer needed
    (#521): with ``second_reviewer = "parallel_cancel"`` the first reviewer of the round asked
    for changes while the second still ran. Neither a failure of the tool nor of the change,
    nor an uncertain turn: its record is closed ``cancelled``, no other model of the chain
    runs, and it never escalates."""


class ModelsUnavailable(AgentError):
    """Every model of an agent's chain was unavailable, or left out, in one action; or, with
    ``last_failed``, the last model tried failed otherwise after the others had been. ``tried``:
    ``(model, why)`` pairs, in order."""

    def __init__(self, key, tried, log=None, last_failed=False):
        listed = '\n'.join(f'- `{model}`: {why}' for model, why in tried)
        headline = (f'the last model tried for `{key}` failed' if last_failed
                    else f'no model of `{key}` was available')
        super().__init__(f'{headline}; models tried:\n\n{listed}', log)
        self.tried = list(tried)
        # Read by the review that reruns without the images of the visual comparison (#1062):
        # a chain all unavailable is no refusal of the images.
        self.last_failed = last_failed


# The explicit error codes of a CLI's output (#443): ``INVALID_ARGUMENT (code 400)`` in the text
# and ``"error_code":400`` in agy's structured error (``AGY_ERROR {…}``).
EXPLICIT_CODE = re.compile(r'\(code (\d{3})\)|"error_code"\s*:\s*(\d{3})(?!\d)')
# A request the model rejected: never its unavailability, whatever else the output says.
REQUEST_ERROR_CODES = frozenset({400})
# How much of the line around a match the reason quotes: at most EXCERPT characters, starting
# at most EXCERPT_BEFORE characters before the match.
EXCERPT, EXCERPT_BEFORE = 200, 80


def explicit_codes(text):
    """The explicit error codes in ``text``, as a set of integers."""
    return {int(a or b) for a, b in EXPLICIT_CODE.findall(text or '')}


def _excerpt(text, match):
    """The part of the line of ``match`` around it, at most ``EXCERPT`` characters, ``…`` where
    it was cut."""
    start = text.rfind('\n', 0, match.start()) + 1
    end = text.find('\n', match.end())
    end = len(text) if end < 0 else end
    first = max(start, match.start() - EXCERPT_BEFORE)
    last = min(end, first + EXCERPT)  # a longer match is cut too
    head = text[first:last]
    head = head.lstrip() if first == start else f'…{head}'
    return head.rstrip() if last == end else f'{head}…'


def unavailable_reason(agent, returncode, text):
    """Why a failed turn of ``agent`` counts as its model being unavailable, or None. Call it
    only for a non-zero exit (``returncode``) or an explicit error envelope (``returncode``
    None); a valid result, a parse or schema error and a timeout never count. ``text``: the
    CLI's error messages (``error_messages``), never the output of the agent's commands (#777).

    A pattern matches only as a delimited word or code (``delimited``). An output whose
    explicit error codes are all request errors (``INVALID_ARGUMENT (code 400)``) never counts,
    not even with an exit code in ``unavailable_exit_codes``: the model answered, and rejected
    the request (#443). The reason names the pattern and the part of the line around the match."""
    text = text or ''
    codes = explicit_codes(text)
    if codes and codes <= REQUEST_ERROR_CODES:
        return None
    if returncode is not None and returncode in agent.unavailable_exit_codes:
        return f'exit code {returncode}'
    for pattern in agent.unavailable_patterns:
        match = re.search(delimited(pattern), text, re.IGNORECASE)
        if match:
            return f'`{pattern}` in "{_excerpt(text, match)}"'
    match = reset_match(text)
    if match:
        return f'`Resets in` in "{_excerpt(text, match)}"'
    return None


def unavailable_kind(agent, text):
    """Whether an unavailability in ``text`` (``error_messages``) is quota exhaustion
    (``QUOTA``) or single-model unavailability (``MODEL``) (ADR 0010, section 3.2). Recognised
    as quota when ``Resets in <duration>`` appears or any pattern of ``agent.quota_patterns``
    matches as a delimited word or code; anything else counts as ``MODEL``."""
    text = text or ''
    if reset_match(text) is not None:
        return QUOTA
    for pattern in agent.quota_patterns:
        if re.search(delimited(pattern), text, re.IGNORECASE):
            return QUOTA
    return MODEL


def refusal_reason(agent, text):
    """The part of the line of ``text``, the error messages of a failed turn of ``agent``
    (``error_messages``), that says the provider refused the turn's content (#777): the first
    match of one of ``agent.refusal_patterns``, matched as ``unavailable_reason`` matches its
    patterns, cut as its reason is; or None."""
    text = text or ''
    for pattern in agent.refusal_patterns:
        match = re.search(delimited(pattern), text, re.IGNORECASE)
        if match:
            return _excerpt(text, match)
    return None


def error_messages(kind, stdout, stderr):
    """The error messages a failed turn's CLI wrote, the only text ``unavailable_reason`` and
    ``refusal_reason`` read (#777): never the output of the commands the agent ran, which holds
    the project's text (codex's ``aggregated_output``), nor the model's answer.

    - codex (``--json``): the ``message`` of its ``error`` events and the ``error.message`` of
      its ``turn.failed`` events; any other event or line of stdout is left out;
    - claude and agy: the explicit error of the JSON envelope (``envelope_error``), when stdout
      is one;
    - every CLI: stderr."""
    found = []
    if kind == 'codex':
        for line in (stdout or '').splitlines():
            try:
                event = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(event, dict):
                continue
            if event.get('type') == 'error':
                message = event.get('message')
            elif event.get('type') == 'turn.failed' and isinstance(event.get('error'), dict):
                message = event['error'].get('message')
            else:
                continue
            if isinstance(message, str) and message.strip():
                found.append(message)
    else:
        try:
            envelope = json.loads(cli_envelope(kind, stdout) or '')
        except (ValueError, RecursionError):
            envelope = None
        error = envelope_error(kind, envelope) if isinstance(envelope, dict) else None
        if error:
            found.append(error)
    if (stderr or '').strip():
        found.append(stderr)
    return '\n'.join(found)


# ``thinking_tokens``: only agy reports them apart (#358); never added to another field.
TELEMETRY_FIELDS = ('cost_usd', 'duration_ms', 'num_turns', 'input_tokens', 'output_tokens',
                    'cache_read_input_tokens', 'cache_creation_input_tokens', 'thinking_tokens')


def _count(value):
    """A count the CLI reported, or None: never 0 for a value that is missing or not a count."""
    return value if type(value) is int and value >= 0 else None


def _amount(value):
    return value if type(value) in (int, float) and value >= 0 else None


def _milliseconds(seconds):
    """A duration in seconds as whole milliseconds, or None when it is not one: json reads
    Infinity, NaN and integers too large for a float, and ``1e308 * 1000`` is infinite."""
    seconds = _amount(seconds)
    if seconds is None:
        return None
    try:
        ms = float(seconds) * 1000
    except OverflowError:
        return None
    return round(ms) if math.isfinite(ms) else None


def telemetry(kind, stdout):
    """``(fields, models)`` that one turn's output attests (#133). ``fields`` has every key of
    ``TELEMETRY_FIELDS``, None where the CLI did not report the value; ``models`` is the list of
    model identifiers the CLI reports, or None. Nothing here is authenticated: it is what the
    CLI wrote.

    - claude (the ``result`` event of ``--output-format stream-json --verbose``, ADR 0010,
      section 4.1, ``claude_envelope``, or the envelope of ``--output-format json``):
      ``total_cost_usd``, ``duration_ms``, ``num_turns``, ``usage`` and the keys of
      ``modelUsage``;
    - codex (``--json``): the token usage of every ``turn.completed`` event, summed; its
      ``input_tokens`` already includes the cached input (``cached_input_tokens``). No cost,
      duration or model;
    - agy (the envelope of ``--output-format json``, #358, or the ``result`` of the last
      ``result`` event of ``stream-json``, #920, ``agy_envelope``): ``duration_seconds`` (as
      ``duration_ms``),
      ``num_turns`` and ``usage``: ``input_tokens`` (without the cached input, unlike codex),
      ``output_tokens``, ``cache_read_tokens`` (as ``cache_read_input_tokens``) and
      ``thinking_tokens``, each as reported: whether ``output_tokens`` already counts the
      thinking is not established. Only the top-level keys of the envelope, never those of
      ``structured_output``. ``usage`` covers the whole conversation, which is the turn because
      every turn starts a new one (``-p``, never ``-c``). Without ``usage`` every field is None,
      duration and turns included; a duration that is not a finite number of milliseconds is
      None. ``total_tokens`` is not kept; no cost or model."""
    fields = dict.fromkeys(TELEMETRY_FIELDS)
    models = None
    if kind == 'agy':
        try:
            envelope = json.loads(agy_envelope(kind, stdout) or '')
        except (ValueError, RecursionError):  # also an integer with too many digits
            return fields, None
        if not isinstance(envelope, dict):
            return fields, None
        usage = envelope.get('usage')
        if not isinstance(usage, dict):
            return fields, None
        fields['duration_ms'] = _milliseconds(envelope.get('duration_seconds'))
        fields['num_turns'] = _count(envelope.get('num_turns'))
        for source, target in (('input_tokens', 'input_tokens'),
                               ('output_tokens', 'output_tokens'),
                               ('cache_read_tokens', 'cache_read_input_tokens'),
                               ('thinking_tokens', 'thinking_tokens')):
            fields[target] = _count(usage.get(source))
    elif kind == 'claude':
        try:
            envelope = json.loads(cli_envelope(kind, stdout) or '')
        except (ValueError, RecursionError):
            return fields, None
        if not isinstance(envelope, dict):
            return fields, None
        fields['cost_usd'] = _amount(envelope.get('total_cost_usd'))
        fields['duration_ms'] = _count(envelope.get('duration_ms'))
        fields['num_turns'] = _count(envelope.get('num_turns'))
        usage = envelope.get('usage') if isinstance(envelope.get('usage'), dict) else {}
        for key in ('input_tokens', 'output_tokens', 'cache_read_input_tokens',
                    'cache_creation_input_tokens'):
            fields[key] = _count(usage.get(key))
        used = envelope.get('modelUsage')
        if isinstance(used, dict):
            models = sorted(k for k in used if isinstance(k, str) and k) or None
    elif kind == 'codex':
        names = {'input_tokens': 'input_tokens', 'output_tokens': 'output_tokens',
                 'cached_input_tokens': 'cache_read_input_tokens'}
        for line in (stdout or '').splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if not (isinstance(event, dict) and event.get('type') == 'turn.completed'
                    and isinstance(event.get('usage'), dict)):
                continue
            for source, target in names.items():
                value = _count(event['usage'].get(source))
                if value is not None:
                    fields[target] = (fields[target] or 0) + value
    return fields, models


def turn_effort(agent):
    """The reasoning level a turn of ``agent`` records (#763). agy gets no ``--effort``: its
    level is the one its model id ends with (``gemini-4-neon-high``), or, for an id without one
    (``gemini-pro-orchestrator``), ``''``: the CLI's own, which devloop does not know, so the
    header says it is unknown. The other CLIs get the configured effort. ``parse_config``
    already gives an agy agent this effort: this keeps it for a configuration built
    otherwise."""
    return agy_effort(agent.kind, agent.model, agent.effort)


def build_command(agent, mode, prompt, *, schema_file, out_file, images=()):
    """Return ``(argv, stdin)`` for one headless agent turn in the current directory.
    ``images``: the paths of the reference images codex gets attached (``--image``, #1061);
    the other CLIs get none here (``visual.IMAGE_INPUT``)."""
    if mode not in MODES:
        raise ValueError(mode)
    extra = list(agent.write_args if mode == 'write' else agent.review_args)
    if agent.kind == 'claude':
        schema = Path(schema_file).read_text(encoding='utf-8')
        # stream-json --verbose (ADR 0010, section 4.1, #1091): one JSON event per line, so
        # stdout holds the final ``result`` event (same fields as ``json``) and any
        # ``rate_limit_event`` with the turn's quota windows.
        argv = ['claude', '-p', '--model', agent.model, '--effort', agent.effort,
                '--output-format', 'stream-json', '--verbose', '--json-schema', schema,
                '--disallowedTools', *CLAUDE_DENIED_TOOLS, '--strict-mcp-config',
                '--setting-sources', CLAUDE_SETTING_SOURCES,
                '--settings', json.dumps(CLAUDE_TURN_SETTINGS), *extra]
        return argv, prompt
    if agent.kind == 'codex':
        # A reviewer runs in a disposable copy of the PR worktree (Workspace.review_copy): it
        # may write there and in the temporary directory, so that tests creating temporary
        # files can run, but not elsewhere (no extra writable roots from the operator's
        # config) and without network.
        review = ['-c', 'sandbox_workspace_write.network_access=false',
                  '-c', 'sandbox_workspace_write.writable_roots=[]'] if mode == 'review' else []
        # Not --ephemeral: the session transcript in ~/.codex/sessions is what `devloop follow`
        # reads while the turn runs. --json: the events on stdout carry the token usage (#133);
        # the final message still comes from -o.
        argv = ['codex', 'exec', '--json', '-m', agent.model,
                '-c', f'model_reasoning_effort="{agent.effort}"', '-s', 'workspace-write',
                *review, *(f'--image={image}' for image in images),
                '--output-schema', str(schema_file), '-o', str(out_file), *extra, '-']
        return argv, prompt
    if agent.kind == 'agy':
        # No --effort (#763): agy's reasoning level is in the model name (``…-high``), and agy
        # rejects --effort for some models. stream-json (#920): the ``step_update`` of each
        # tool, the only place that names the target of a denied permission, then the final
        # ``result`` event, which holds what the envelope of ``json`` held (``agy_envelope``).
        # The prompt on stdin (#1124), not as an argument (``-p``), which the kernel refuses
        # over MAX_ARG_STRLEN: ``--input-format stream-json`` reads one message per line, and
        # the single line of ``agy_input`` makes the single turn.
        argv = ['agy', '--input-format', 'stream-json', '--model', agent.model,
                '--output-format', 'stream-json', '--json-schema', str(schema_file),
                '--mode', 'accept-edits' if mode == 'write' else 'plan',
                '--settings', json.dumps(agy_settings(agent, mode)), *extra]
        return argv, agy_input(prompt)
    raise ValueError(agent.kind)


def agy_input(prompt):
    """The standard input of an agy turn (#1124): ``prompt`` as the one ``user`` event of
    ``--input-format stream-json``, a JSON object on a single line that ends with a newline.
    Its kind is in ``event``, as in the documentation of agy and in its own output, not in
    ``type``: agy 1.5.13 refuses a line without ``event`` (#1135). The JSON is ASCII, so no
    character of the prompt can split the line. The runner closes stdin after it
    (``run_in_group``): agy ends after the ``result`` of that one turn."""
    return json.dumps({'event': 'user', 'message': {'content': prompt}}) + '\n'


def agy_settings(agent, mode):
    """The settings of one agy turn (issue #122), applied by ``--settings`` to that session only:
    the operator's profile stays as it is. Only the configured command prefixes of the mode are
    allowed; reads and edits stay inside the turn's working directory, which agy enforces
    without rules."""
    return {'permissions': {'allow': [f'command({c})' for c in agy_commands(agent, mode)]}}


def agy_commands(agent, mode):
    """The command prefixes an agy turn of ``mode`` may run: those of its ``--settings``."""
    return agent.write_commands if mode == 'write' else agent.review_commands


# The arguments of a claude turn that open every command (#697): no rule is checked then.
_CLAUDE_EVERY_COMMAND = ('--dangerously-skip-permissions',)
_CLAUDE_BYPASS_MODE = 'bypassPermissions'
_CLAUDE_ALLOW = ('--allowedTools', '--allowed-tools')
_CLAUDE_DENY = ('--disallowedTools', '--disallowed-tools')


def _shell_commands(command):
    """The commands of the shell line ``command`` that claude checks one by one (#697): split at
    the operators ``&&``, ``||``, ``;``, ``|``, ``|&``, ``&`` and at newlines, outside single and
    double quotes and not after a backslash. The ``&`` of a redirection (``2>&1``, ``&>``, ``<&``)
    splits nothing. Each command stripped, the empty ones left out."""
    parts, current, quote, i = [], [], None, 0
    while i < len(command):
        ch = command[i]
        if quote:
            current.append(ch)
            if ch == '\\' and quote == '"' and i + 1 < len(command):
                current.append(command[i + 1])
                i += 1
            elif ch == quote:
                quote = None
        elif ch == '\\' and i + 1 < len(command):
            if command[i + 1] != '\n':  # A backslash before a newline joins the two lines.
                current.append(command[i:i + 2])
            i += 1
        elif ch in '\'"':
            quote = ch
            current.append(ch)
        elif ((ch == '&' and (_last(current) in ('<', '>') or command[i + 1:i + 2] == '>'))
              or (ch == '|' and _last(current) == '>')):
            current.append(ch)
        elif ch in ';\n|&':
            parts.append(''.join(current))
            current = []
            if command[i + 1:i + 2] in ('&', '|') and ch in '&|':
                i += 1
        else:
            current.append(ch)
        i += 1
    parts.append(''.join(current))
    return [part.strip() for part in parts if part.strip()]


def _last(current):
    """The last character of the command being read, '' at its start."""
    return current[-1][-1:] if current else ''


def _claude_rules(args):
    """``(every, allow, deny)`` of claude's arguments ``args``: whether they open every command,
    and the rules of ``--allowedTools`` and ``--disallowedTools``, each argument one rule."""
    every, allow, deny, target, mode = False, [], [], None, False
    for arg in args:
        if mode:
            every, mode = every or arg == _CLAUDE_BYPASS_MODE, False
            continue
        if not arg.startswith('-'):
            if target is not None:
                target.append(arg)
            continue
        name, eq, value = arg.partition('=')
        target = allow if name in _CLAUDE_ALLOW else deny if name in _CLAUDE_DENY else None
        if eq and target is not None:
            target.append(value)
            target = None
        if name in _CLAUDE_EVERY_COMMAND:
            every = True
        elif name == '--permission-mode':
            if eq:
                every = every or value == _CLAUDE_BYPASS_MODE
            else:
                mode = True
    return every, allow, deny


def _bash_match(rule, command):
    """Whether claude's rule ``rule`` covers the single command ``command``: ``Bash`` (or
    ``Bash(*)``) every command, ``Bash(<prefix>:*)`` and ``Bash(<prefix> *)`` ``<prefix>`` alone
    or followed by any argument, ``Bash(<pattern>)`` the commands that ``<pattern>`` matches
    whole, ``*`` standing for any text. A rule of another tool covers none."""
    if rule == 'Bash':
        return True
    if not (rule.startswith('Bash(') and rule.endswith(')')):
        return False
    pattern = rule[len('Bash('):-1].strip()
    if pattern in ('', '*'):
        return True
    for suffix in (':*', ' *'):
        if pattern.endswith(suffix) and command == pattern[:-len(suffix)].rstrip():
            return True
    if pattern.endswith(':*'):
        prefix = pattern[:-2]
        return command.startswith(prefix + ' ')
    regex = '.*'.join(re.escape(part) for part in pattern.split('*'))
    return re.fullmatch(regex, command, re.S) is not None


def admits_command(agent, mode, command):
    """Whether a turn of ``agent`` in ``mode`` may run the shell command ``command`` as its
    permissions read (#697), or None when devloop gives that agent no list of commands (codex
    runs any command inside its sandbox). claude: its ``--allowedTools`` and
    ``--disallowedTools`` of ``write_args`` or ``review_args``, each command of a chain on its
    own (``_shell_commands``), as claude checks them; agy: the prefixes of
    ``write_commands`` or ``review_commands``, word by word. Read only: what the agent may run
    stays what its configuration says, and ``devloop status`` only warns."""
    if agent.kind == 'agy':
        words = command.split()
        return any(words[:len(p.split())] == p.split() for p in agy_commands(agent, mode))
    if agent.kind != 'claude':
        return None
    every, allow, deny = _claude_rules(agent.write_args if mode == 'write' else agent.review_args)
    parts = _shell_commands(command)
    return bool(parts) and all(
        not any(_bash_match(rule, part) for rule in deny)
        and (every or any(_bash_match(rule, part) for rule in allow)) for part in parts)


def denied_class(agent, mode, command):
    """How the command headless agy denied (``command``, as agy's JSON reports it, before
    ``denied_command`` puts it on one line and cuts it) reads against the prefixes of the turn's
    ``--settings`` (#836), for the dispatcher's log: ``outside the allowed prefixes``, a command
    the prompt forbids; ``starts with an allowed prefix``, a
    command the list should admit, so a defect of that list or of agy; ``chained with other
    commands`` added when the line holds more than one command (``_shell_commands``), which agy
    may judge one by one. The prefix is read on the first command of the line, once split: an
    operator with no space before it (``git diff;``) does not hide it, and a newline does not
    join two commands into one prefix. '' without a command, or for an agent with no list of
    prefixes."""
    if not command or agent.kind != 'agy':
        return ''
    parts = _shell_commands(command)
    if not parts or not admits_command(agent, mode, parts[0]):
        return 'outside the allowed prefixes'
    if len(parts) > 1:
        return 'starts with an allowed prefix, chained with other commands'
    return 'starts with an allowed prefix'


def command_key(agent, mode):
    """The key of the configuration that says which commands a turn of ``agent`` in ``mode``
    may run (#697), '' for an agent without a list (``admits_command``)."""
    if agent.kind == 'claude':
        return (f'agents.{agent.key}.{"write_args" if mode == "write" else "review_args"} '
                '(--allowedTools)')
    if agent.kind == 'agy':
        return f'agents.{agent.key}.{"write_commands" if mode == "write" else "review_commands"}'
    return ''


def agent_modes(cfg):
    """The modes of the turns each agent of ``cfg`` may run, by its roles (#697): ``write`` for
    the keys that may implement (``roles.implementer``, ``[roles.implementers]``, every
    ``<kind>-implementer``), ``review`` for the reviewers of the pool, the reviewer keys, the
    readiness check, the conclave, the advisory and the findings-only reviewer. An agent of
    neither runs no turn, and has no mode."""
    policy = cfg.review_policy
    writers = ({cfg.implementer} | {key for _, key in cfg.implementers}
               | {key for key in cfg.agents if key_role(key) == 'implementer'})
    readers = ({*cfg.reviewers, cfg.preflight, *cfg.conclave, policy.advisory_reviewer,
                policy.findings_reviewer}
               | {key for key in cfg.agents if key_role(key) == 'reviewer'})
    return {key: tuple(mode for mode, keys in (('write', writers), ('review', readers))
                       if key in keys)
            for key in cfg.agents}


# The test commands an agent's turns are checked against (#697): their name in ``devloop status
# --json`` (#1012) and the key of the configuration that sets them.
TEST_COMMANDS = (('test_cmd', 'test_cmd'), ('module_test_cmd', 'prompts.module_test_cmd'))


def checked_commands(cfg):
    """``{name: command}`` of ``TEST_COMMANDS`` in ``cfg``, '' for one not set."""
    return {'test_cmd': cfg.test_cmd, 'module_test_cmd': cfg.prompts.module_test_cmd}


def command_checks(cfg):
    """The test commands each agent of ``cfg`` admits in the turns of its roles (#697), as data
    for ``devloop status`` and ``devloop status --json`` (#1012): one entry per agent and mode
    (``agent_modes``), with ``key``, the key of the configuration that says it (``command_key``,
    '' without a list), and for each command of ``TEST_COMMANDS`` whether it is admitted:
    ``True``, ``False``, or ``None`` for a command not set or an agent with no list of
    commands (codex). Read only, as ``admits_command``."""
    commands = checked_commands(cfg)
    found = []
    for key, modes in agent_modes(cfg).items():
        agent = cfg.agents[key]
        for mode in modes:
            found.append({'agent': key, 'mode': mode, 'key': command_key(agent, mode),
                          'admitted': {name: (admits_command(agent, mode, value) if value
                                              else None)
                                       for name, value in commands.items()}})
    return found


AGY_COMMAND_RULES = (
    'Run one command at a time: no pipes (`|`), no `&&`, `||` or `;`, no redirections (`>`, '
    '`<`). A command joined to another asks for a permission even when it starts with an '
    'allowed prefix, and is denied. To limit the output, use the options of the command itself '
    'instead of `| head`, `| tail` or `| sed -n`: for example `git diff --stat`, '
    '`git log -n 20`, `git show <rev>:<file>` for one file at a revision, and the files of the '
    'working directory read with your own file tools. To search for several alternatives with '
    '`git grep`, give one `-e` for each (`git grep -n -e A -e B`), never `A\\|B` in the '
    'pattern.\n')
# How an agy turn must shape each command it runs (#858), after the list of its prefixes in the
# `## Shell commands` block and in the retry's note: headless agy denies a pipe, a chain or a
# `\|` in a pattern even after an allowed prefix, since each asks for a confirmation.

AGY_READ_ONLY = ('This turn is read-only: do not create or write any file, inside or outside the '
                 'working directory; put your notes in your answer.\n')
# What the `## Shell commands` block of an agy turn in review mode adds (#918): on 2026-12-06 the
# review turns of agy stopped 15 times on a denied `write_file` (#913), and the block did not say
# that such a turn writes no file. The line grants nothing: `agy_settings` stays the same.


def agy_prompt_block(agent, mode):
    """What an agy turn is told about its shell commands (issue #155), generated from the same
    list as its ``--settings``: headless agy cannot ask for a permission, and a command outside
    the list ends the turn with no result; with a list, how to run each command
    (``AGY_COMMAND_RULES``, #858); in review mode, that the turn writes no file
    (``AGY_READ_ONLY``, #918). Empty for the other agents."""
    if agent.kind != 'agy':
        return ''
    commands = agy_commands(agent, mode)
    if commands:
        allowed = ('The only shell commands you may run in this turn are those that start with '
                   'one of these prefixes:\n\n' + ''.join(f'- `{c}`\n' for c in commands)
                   + '\n' + AGY_COMMAND_RULES)
    else:
        allowed = 'You may run no shell command in this turn.\n'
    return ('\n\n## Shell commands\n\nThis session cannot ask for permissions. ' + allowed +
            '\nRead and search files only with your own file tools, using paths relative to the '
            'working directory. Do not use `grep`, `ls`, `cat`, `find`, `sed` or any other shell '
            'command to read or search files. Any command not in the list above is denied, and '
            'a denied command ends the turn with no result.\n'
            '\nRun commands so that their output stays short and complete: for example a single '
            'test module at a time, with `-q`. If an output is truncated, run the command again '
            'on a narrower scope. Never read logs or files outside the working directory, '
            'including the logs of your own background tasks: reading them needs a permission '
            'this session cannot ask for, and ends the turn with no result.\n'
            + ('\n' + AGY_READ_ONLY if mode == 'review' else ''))


def denied_retry_note(agent, mode, denial):
    """What the retry of a turn stopped on a denied permission (``denial``, a
    ``PermissionDenied``) is told before it runs (#319): what was denied, and the command
    prefixes it may run, from the same list as its ``--settings``, and how to run each command
    (``AGY_COMMAND_RULES``, #858)."""
    commands = agy_commands(agent, mode) if agent.kind == 'agy' else ()
    if commands:
        allowed = ('Use only shell commands that start with one of these prefixes:\n\n'
                   + ''.join(f'- `{c}`\n' for c in commands) + '\n' + AGY_COMMAND_RULES)
    else:
        allowed = 'Run no shell command in this turn.\n'
    return ('\n\n## Denied in the previous attempt\n\nThe previous attempt at this turn, on this '
            f'model, ended with no result: headless mode denied the `{denial.permission}` '
            f'permission ({denial.denied()}). Do not run it again. ' + allowed +
            '\nRead and search files only with your own file tools, inside the working '
            'directory.\n')


def turn_prompt(agent, mode, prompt):
    """The prompt one turn of ``agent`` runs with: for agy, followed by its command block."""
    return prompt + agy_prompt_block(agent, mode)


NO_OUTPUT = 'jetski: no output produced'
# What agy writes on stderr when a session ends with neither a result nor an error (#222).
EMPTY_RUN = 'run ended with no output'


def empty_run(kind, stdout, stderr):
    """The line of agy's stderr saying that the run ended with no output, when stdout is empty,
    or None (issue #222)."""
    if kind != 'agy' or (agy_envelope(kind, stdout) or '').strip():
        return None
    lines = [line.strip() for line in (stderr or '').splitlines() if EMPTY_RUN in line]
    return lines[0][:500] if lines else None


def _stream_events(stdout, key):
    """The NDJSON events of a ``stream-json`` output in order: each line of ``stdout`` that is
    a JSON object with a string ``key`` (``'event'`` for agy, ``'type'`` for claude). Empty when
    no line holds such an event."""
    marker = f'"{key}"'
    events = []
    for line in (stdout or '').splitlines():
        if marker not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict) and isinstance(event.get(key), str):
            events.append(event)
    return events


def _agy_events(stdout):
    """The events of an agy ``--output-format stream-json`` output (#920), in order: each line
    of stdout that is a JSON object with an ``event`` key. Empty for the single envelope of
    ``--output-format json``, which has none."""
    return _stream_events(stdout, 'event')


def _claude_events(stdout):
    """The events of a claude ``--output-format stream-json --verbose`` output (#1091), in
    order: each line of stdout that is a JSON object with a ``type`` key."""
    return _stream_events(stdout, 'type')


def agy_envelope(kind, stdout):
    """agy's output as the envelope of ``--output-format json`` would hold it (#920): for the
    ``--output-format stream-json`` events devloop runs agy with, the ``result`` of the last
    ``result`` event as compact JSON, or '' when the stream has none (the run ended before
    agy wrote it); stdout as it is for any other output, an envelope of ``json`` included,
    and for the other CLIs. Every reading of agy's envelope goes through it: the result, the
    error, the telemetry and ``denied_actions`` read the same fields as before."""
    if kind != 'agy':
        return stdout
    events = _agy_events(stdout)
    if not events:
        return stdout
    results = [e['result'] for e in events
               if e['event'] == 'result' and isinstance(e.get('result'), dict)]
    return json.dumps(results[-1], ensure_ascii=False) if results else ''


def claude_envelope(kind, stdout):
    """claude's output as the envelope of ``--output-format json`` would hold it (ADR 0010,
    section 4.1, #1091): for the ``--output-format stream-json --verbose`` events devloop runs
    claude with, the last ``result`` event as compact JSON, or '' when the stream has events
    but no ``result`` (the run ended before claude wrote it); stdout as it is for any other
    output (an envelope of ``json`` without ``type`` included) and for the other CLIs."""
    if kind != 'claude':
        return stdout
    events = _claude_events(stdout)
    if not events:
        return stdout
    results = [e for e in events if e['type'] == 'result']
    return json.dumps(results[-1], ensure_ascii=False) if results else ''


def cli_envelope(kind, stdout):
    """Normalised JSON envelope for ``kind`` (``agy_envelope`` or ``claude_envelope``)."""
    if kind == 'agy':
        return agy_envelope(kind, stdout)
    if kind == 'claude':
        return claude_envelope(kind, stdout)
    return stdout


def _build_quota_reading(windows, *, read_at=None, group=''):
    if not windows:
        return None
    reading = {'windows': windows}
    if group:
        reading['group'] = group
    if read_at:
        reading['read_at'] = read_at
    return reading


def claude_quota(kind, stdout, *, read_at=None, group=''):
    """The quota reading attested by the last ``rate_limit_event`` of a claude
    ``stream-json --verbose`` turn (ADR 0010, sections 3, 4.1 and 4.4, #1091), or None when
    absent or malformed. Reads only the ``five_hour`` and ``seven_day`` windows of
    ``unifiedWindows`` (top-level or under ``rate_limit_info``), keeping only the available
    valid ``status``, ``used_percent`` and ``resets_at`` fields. Never raises."""
    if kind != 'claude':
        return None
    events = [e for e in _claude_events(stdout) if e['type'] == 'rate_limit_event']
    if not events:
        return None
    last = events[-1]
    unified = last.get('unifiedWindows')
    if not isinstance(unified, dict):
        info = last.get('rate_limit_info')
        unified = info.get('unifiedWindows') if isinstance(info, dict) else None
    if not isinstance(unified, dict):
        return None
    windows = {}
    for name in CLAUDE_QUOTA_WINDOWS:
        win = normalize_window(unified.get(name), from_utilization=True)
        if win is not None:
            windows[name] = win
    return _build_quota_reading(windows, read_at=read_at, group=group)


def codex_thread_id(stdout):
    """The ``thread_id`` attested by ``codex exec --json``'s ``thread.started`` event, or None."""
    for line in (stdout or '').splitlines():
        if 'thread.started' not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict) and event.get('type') == 'thread.started':
            tid = event.get('thread_id')
            if isinstance(tid, str) and tid.strip():
                return tid.strip()
    return None


def _codex_rate_limits_from_event(event):
    """Extract a ``rate_limits`` dict from a recognised Codex CLI event (ignoring items,
    command output and model messages), or None."""
    if not isinstance(event, dict):
        return None
    etype = event.get('type')
    if etype == 'event_msg':
        payload = event.get('payload')
        if not isinstance(payload, dict):
            return None
        ptype = payload.get('type')
        if ptype == 'token_count':
            rl = payload.get('rate_limits')
            return rl if isinstance(rl, dict) else None
        if ptype == 'rate_limits':
            rl = payload.get('rate_limits')
            return rl if isinstance(rl, dict) else payload
        return None
    if etype == 'token_count':
        rl = event.get('rate_limits')
        if isinstance(rl, dict):
            return rl
        payload = event.get('payload')
        if isinstance(payload, dict) and isinstance(payload.get('rate_limits'), dict):
            return payload['rate_limits']
        return None
    if etype == 'rate_limits':
        rl = event.get('rate_limits')
        if isinstance(rl, dict):
            return rl
        payload = event.get('payload')
        if isinstance(payload, dict):
            return payload
        return event
    if etype == 'turn.completed':
        rl = event.get('rate_limits')
        return rl if isinstance(rl, dict) else None
    return None


def _codex_windows_from_lines(lines):
    """``(windows, saw_event)`` from the last Codex ``rate_limits`` event in ``lines`` whose
    ``limit_id`` is absent, null, empty or ``'codex'``. Never raises."""
    last_rl = None
    for line in lines:
        if 'rate_limits' not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        rl = _codex_rate_limits_from_event(event)
        if not isinstance(rl, dict):
            continue
        limit_id = rl.get('limit_id')
        if limit_id not in (None, '', 'codex'):
            continue
        last_rl = rl
    if last_rl is None:
        return {}, False
    windows = {}
    for slot in ('primary', 'secondary'):
        win = normalize_window(last_rl.get(slot), from_utilization=False)
        if win is None:
            continue
        name = CODEX_WINDOW_NAMES.get(win.get('window_minutes'), slot)
        if name in windows:
            name = slot
        windows[name] = win
    return windows, True


def _codex_sessions_dir(*, env=None, home=None, sessions_root=None, agent_user=None):
    """The directory where Codex writes its session JSONL files (read-only), or None.

    With ``TurnUnits`` (``agent_user.units``), only variables forwarded by ``unit_env`` reach the
    unit and the helper sets ``HOME`` to ``units.home``, so unforwarded variables such as
    ``CODEX_HOME`` in the dispatcher's environment are ignored."""
    if sessions_root is not None:
        return Path(sessions_root)
    if home is not None:
        return Path(home) / '.codex' / 'sessions'
    source = os.environ if env is None else env
    units = getattr(agent_user, 'units', None)
    if units is not None:
        effective = dict(unit_env(source))
        codex_home = effective.get('CODEX_HOME')
        if codex_home:
            return Path(codex_home) / 'sessions'
        return Path(units.home) / '.codex' / 'sessions'
    codex_home = source.get('CODEX_HOME')
    if codex_home:
        return Path(codex_home) / 'sessions'
    env_home = source.get('HOME')
    if env_home:
        return Path(env_home) / '.codex' / 'sessions'
    if agent_user is not None:
        return Path(agent_user.home) / '.codex' / 'sessions'
    return None


def codex_quota_detail(kind, stdout, *, read_at=None, group='', workdir=None, home=None,
                       sessions_root=None, env=None, agent_user=None, known_before=None,
                       started_at=None):
    """``(reading, status)`` for a Codex turn (ADR 0010, sections 4.2 and 4.4, #1092).

    First checks ``codex exec --json`` ``stdout`` for ``rate_limits`` events (``status``
    ``'stdout'``). Otherwise locates in read-only mode the single session JSONL under
    ``$HOME/.codex/sessions`` attributable to this turn via ``find_codex_session`` (``status``
    ``'session'``). Returns ``(None, 'absent')`` when the turn or its attributed session has no
    valid ``rate_limits`` data, ``(None, 'unattributable')`` when no session can be safely
    attributed to this turn (foreign, missing or ambiguous), and ``(None, None)`` for non-codex
    CLIs. Never raises."""
    if kind != 'codex':
        return None, None
    windows, saw_stdout = _codex_windows_from_lines((stdout or '').splitlines())
    if windows:
        return _build_quota_reading(windows, read_at=read_at, group=group), 'stdout'
    try:
        root = _codex_sessions_dir(env=env, home=home, sessions_root=sessions_root,
                                   agent_user=agent_user)
        session = find_codex_session(workdir, root, thread_id=codex_thread_id(stdout),
                                     known_before=known_before, started_at=started_at)
        if session is None:
            return None, 'absent' if saw_stdout else 'unattributable'
        with open_regular_ro(session, root=root) as fh:
            windows, _ = _codex_windows_from_lines(fh)
    except (OSError, ValueError):
        return None, 'absent' if saw_stdout else 'unattributable'
    if windows:
        return _build_quota_reading(windows, read_at=read_at, group=group), 'session'
    return None, 'absent'


def codex_quota(kind, stdout, **kwargs):
    """The quota reading for a Codex turn (``codex_quota_detail``), or None when absent,
    malformed or not attributable. Never raises."""
    return codex_quota_detail(kind, stdout, **kwargs)[0]


def turn_quota(kind, stdout, *, read_at=None, group='', workdir=None, home=None,
               sessions_root=None, env=None, agent_user=None, known_before=None,
               started_at=None):
    """``(reading, status)`` for one completed agent turn (Claude Code or Codex), or
    ``(None, None)`` for CLIs without a turn quota reader."""
    if kind == 'claude':
        reading = claude_quota(kind, stdout, read_at=read_at, group=group)
        return reading, 'stdout' if reading is not None else 'absent'
    if kind == 'codex':
        return codex_quota_detail(kind, stdout, read_at=read_at, group=group, workdir=workdir,
                                  home=home, sessions_root=sessions_root, env=env,
                                  agent_user=agent_user, known_before=known_before,
                                  started_at=started_at)
    return None, None


def quota_unavailable_reason(text, reading):
    """The unavailability reason when ``reading`` reports an exhausted quota window (ADR 0010,
    section 3.2), or None. Explicit request errors (code 400, #443) still never count as
    unavailability."""
    codes = explicit_codes(text)
    if codes and codes <= REQUEST_ERROR_CODES:
        return None
    exhausted = exhausted_windows(reading)
    if not exhausted:
        return None
    parts = [f'{name} ({win["status"]}'
             + (f', resets {win["resets_at"]}' if win.get('resets_at') else '') + ')'
             for name, win in exhausted]
    return f'quota exhausted: {", ".join(parts)}'


# The tools whose ``step_update`` holds a denied permission that agy names otherwise (#920).
_AGY_TOOLS = {'command': ('run_command',)}
# How agy's error says that it denied a tool's permission (``user denied permission to run
# command: …``).
_DENIED_STEP = 'denied permission'


def _denied_step(stdout, permission=''):
    """The last ``step_update`` of agy that holds the denied action (``step_target``), as
    ``{"tool_name":…,"parameters":{…}}``, or None."""
    steps = [e['step_update'] for e in _agy_events(stdout)
             if e['event'] == 'step_update' and isinstance(e.get('step_update'), dict)]
    steps = [s for s in steps if isinstance(s.get('tool_name'), str) and s['tool_name']]

    def info(step):
        found = step.get('tool_info')
        return found if isinstance(found, dict) else {}

    def denied(step):
        error = info(step).get('error') or step.get('error')
        message = error.get('message') if isinstance(error, dict) else None
        return (step.get('state') == 'ERROR' and isinstance(message, str)
                and _DENIED_STEP in message)

    chosen = next((s for s in reversed(steps) if denied(s)), None)
    if chosen is None and permission:
        tools = _AGY_TOOLS.get(permission, (permission,))
        done = {(s.get('step_index'), s['tool_name']) for s in steps if s.get('state') == 'DONE'}
        chosen = next((s for s in reversed(steps) if s['tool_name'] in tools
                       and (s.get('step_index'), s['tool_name']) not in done), None)
    if chosen is None:
        return None
    parameters = info(chosen).get('parameters')
    parameters = parameters if isinstance(parameters, dict) else {}
    # The shortest first: the content of a write_file never pushes its Path past the cut.
    return {'tool_name': chosen['tool_name'],
            'parameters': dict(sorted(parameters.items(),
                                      key=lambda item: len(json.dumps(item[1], default=str))))}


def step_target(kind, stdout, permission=''):
    """The target of the denied action, from agy's ``step_update`` events (#920): the last
    step of a tool that ended in ``ERROR`` with agy's ``denied permission`` message, else the
    last step of the tool of ``permission`` (``write_file``; ``run_command`` for ``command``)
    that never ended ``DONE``. ``{"tool_name":…,"parameters":{…}}`` as compact JSON, cut to
    500 characters, or None when the output holds no such step (an envelope of
    ``--output-format json`` holds none)."""
    if kind != 'agy':
        return None
    step = _denied_step(stdout, permission)
    if step is None:
        return None
    return json.dumps(step, ensure_ascii=False, separators=(',', ':'))[:500]


def denied_actions(kind, stdout):
    """The ``denied_actions`` of an agy JSON envelope, as compact JSON, or None (issue #155):
    the actions headless agy denied, for example ``[{"action":"command",...}]``."""
    if kind != 'agy':
        return None
    try:
        envelope = json.loads(agy_envelope(kind, stdout) or '')
    except json.JSONDecodeError:
        return None
    denied = envelope.get('denied_actions') if isinstance(envelope, dict) else None
    if not denied:
        return None
    return json.dumps(denied, ensure_ascii=False, separators=(',', ':'))[:500]


PERMISSION = re.compile(r'a tool required the "([^"]+)" permission')


def denied_permission(stopped):
    """The permission named by agy's ``jetski: no output produced`` diagnostic (``stopped``, from
    ``no_output_reason``), for example ``read_file``, or None (issue #180)."""
    match = PERMISSION.search(stopped or '')
    return match.group(1) if match else None


def denied_target(kind, stdout, permission=''):
    """The target of the action headless agy denied, as compact JSON, or None: the one of its
    ``step_update`` events (``step_target``, #920), which names the tool and its parameters,
    such as the ``Path`` of a ``write_file``; without such a step, the last action agy's JSON
    envelope lists in ``denied_actions``, with the arguments agy reports for it (issue #180),
    which in agy 1.5 is only ``{"action":"command","display_name":"Bash"}``."""
    if kind != 'agy':
        return None
    step = step_target(kind, stdout, permission)
    if step is not None:
        return step
    denied = _denied_actions(stdout)
    if not denied:
        return None
    return json.dumps(denied[-1], ensure_ascii=False, separators=(',', ':'))[:500]


def _denied_actions(stdout):
    """The ``denied_actions`` list of agy's envelope (``agy_envelope``), or None."""
    try:
        envelope = json.loads(agy_envelope('agy', stdout) or '')
    except (ValueError, RecursionError):
        return None
    denied = envelope.get('denied_actions') if isinstance(envelope, dict) else None
    return denied if isinstance(denied, list) and denied else None


# The keys of a denied action, or of its arguments, that may hold its command line (#319): agy
# 1.5 reports none of them (``{"action":"command","display_name":"Bash"}``), later versions may.
# ``CommandLine`` is the parameter of agy's ``run_command`` in its ``step_update`` (#920).
_COMMAND_KEYS = ('command', 'command_line', 'commandLine', 'CommandLine', 'cmd')


def _command_of(action):
    if not isinstance(action, dict):
        return None
    for key in _COMMAND_KEYS:
        value = action.get(key)
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            value = ' '.join(value)
        if isinstance(value, str) and value.strip():
            return value
    for key in ('args', 'arguments', 'input', 'parameters'):
        found = _command_of(action.get(key))
        if found:
            return found
    return None


def raw_denied_command(kind, stdout, permission=''):
    """The command line of the last action agy's JSON envelope lists in ``denied_actions``, or,
    when it reports none, of the denied step of its ``step_update`` events (``step_target``,
    #920), as agy reports it (not cleaned: never to publish), or None (#319). ``denied_class``
    reads it whole, newlines and all, before ``denied_command`` flattens and cuts it (#836)."""
    if kind != 'agy':
        return None
    denied = _denied_actions(stdout)
    command = _command_of(denied[-1]) if denied else None
    return command or _command_of(_denied_step(stdout, permission))


def denied_command(kind, stdout, workdir=None, env=None, width=COMMAND_WIDTH, permission=''):
    """The command line ``raw_denied_command`` reads, cleaned by ``public_text``, on one line
    and cut to ``width``, or None when agy does not report it (#319)."""
    command = raw_denied_command(kind, stdout, permission)
    if command is None:
        return None
    return _cut(' '.join(public_text(command, workdir, env).split()), width) or None


def no_output_reason(kind, stdout, stderr):
    """Why an agy turn stopped without output, or None (issue #122): in headless mode a denied
    permission ends the session with exit 0, no output and ``jetski: no output produced …`` on
    stderr. The message counts only as a diagnostic of the CLI: anywhere on stderr, and on stdout
    only as a line of its own, so that a structured answer quoting it is not taken for it."""
    if kind != 'agy':
        return None
    lines = [line for line in (stderr or '').splitlines() if NO_OUTPUT in line]
    lines += [line for line in (stdout or '').splitlines() if line.strip().startswith(NO_OUTPUT)]
    if lines:
        return lines[0].strip()[:500]
    if not (agy_envelope(kind, stdout) or '').strip():  # a stream-json without result too
        return 'no output'
    return None


def envelope_error(kind, envelope):
    """The message of an envelope (a dict) that says, explicitly, that the turn failed, or None."""
    if kind == 'claude' and envelope.get('is_error'):
        return (f'claude reported an error: {envelope.get("subtype")}: '
                f'{str(envelope.get("result"))[:500]}')
    if kind == 'agy' and envelope.get('status') not in (None, 'SUCCESS'):
        return f'agy status {envelope.get("status")}: {str(envelope.get("response"))[:500]}'
    return None


def extract_output(kind, stdout, out_file):
    """The structured final message of one agent turn, before schema validation."""
    if kind == 'codex':
        try:
            text = Path(out_file).read_text(encoding='utf-8')
        except OSError as exc:
            raise AgentError(f'codex wrote no final message: {exc}') from exc
        return json.loads(text)
    try:
        envelope = json.loads(cli_envelope(kind, stdout))
    except json.JSONDecodeError as exc:
        raise AgentError(f'{kind} output is not JSON: {exc}') from exc
    if not isinstance(envelope, dict):
        raise AgentError(f'{kind} output is not a JSON object: {type(envelope).__name__}')
    error = envelope_error(kind, envelope)
    if error:
        raise EnvelopeError(error)
    output = envelope.get('structured_output')
    if output is None:
        # For agy an envelope with no result and no error is an empty run (#222).
        error = NoOutput if kind == 'agy' else AgentError
        raise error(f'{kind} returned no structured_output')
    return output


def left_no_output(kind, stdout, out_file):
    """Whether a failed invocation left no output at all, or only an explicit error envelope:
    only then may its text say that the model is unavailable (#121). A structured result, valid
    against the schema or not, and output that cannot be parsed (not JSON, or not an object
    where the CLI writes an envelope) take precedence over any text match."""
    if kind == 'codex':
        try:
            text = Path(out_file).read_text(encoding='utf-8')
        except OSError:
            return True
        return not text.strip()
    stdout = cli_envelope(kind, stdout)
    if not (stdout or '').strip():
        return True
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError:
        return False
    if not isinstance(envelope, dict):
        return False
    return bool(envelope_error(kind, envelope)) or envelope.get('structured_output') is None


class StartFailure(AgentError):
    """The agent's CLI could not start (#218): its executable missing or not executable, for
    example while it replaces itself during an update. A failure of the tool, never of the
    change: its escalation is a ``tool_failure`` whatever the step."""


class CliStateRefused(AgentError):
    """A turn refused before it started (#517): a directory of the agent user's CLIs, or the
    root of its home (#792), holds an entry that is not in the list of the code
    (``agentuser.CLI_ALLOWED``, ``agentuser.HOME_ALLOWED``), a sealed entry that is not root's,
    or cannot be read. Not a failure of the tool nor of the change: its
    escalation is a ``configuration``, to the operator, and names the entry."""


class WorktreeConfigRefused(CliStateRefused):
    """A turn refused before it started: the configuration of the agent CLIs at the root of its
    working directory (``CLI_CONFIG``) could not be moved out of it (``Workspace.seal``), or,
    without a seal, was there. As ``CliStateRefused``, an escalation ``configuration`` to the
    operator that names the entries."""


class TurnMemoryExceeded(AgentError):
    """A turn stopped by the OOM killer of its unit (``Result=oom-kill``, ADR 0011, D4): a
    ``tool_failure`` with its reason and the limit in force, never retried by itself nor passed
    to a fallback model. Its uncommitted work is kept as for a timeout (``timed_out``, #374)."""

    timed_out = True


class ToolChanged(StartFailure):
    """An agy turn refused before it started (#494): the agent user's ``bin`` of agy's shell
    tool holds something other than the wrapper agy writes there, which a turn may have left
    for the turns after it. A failure of the tool, as ``StartFailure``: a ``tool_failure``."""


# The longest single argument Linux passes to a program, its final NUL included
# (``MAX_ARG_STRLEN``, 32 pages): a longer one fails the ``exec`` with ``E2BIG``.
MAX_ARG_STRLEN = 32 * os.sysconf('SC_PAGE_SIZE')


class PromptTooLarge(StartFailure):
    """A turn refused before it started (#1122): its command takes the prompt as one argument
    (``build_command`` with no standard input), and the prompt is longer than
    ``MAX_ARG_STRLEN`` allows, so the ``exec`` would fail with ``Argument list too long``,
    again at each retry. A failure of the tool, as ``StartFailure``: a ``tool_failure``, whose
    reason says so. Every CLI now reads its prompt from standard input, agy too (#1124): the
    check stays for a command that would not."""


def prompt_too_large(agent, prompt, stdin):
    """The reason a turn of ``agent`` cannot start with ``prompt`` (#1122), or None: a command
    that does not read it from standard input (``stdin`` None) gets it as one argument, which
    the kernel refuses over ``MAX_ARG_STRLEN`` bytes, its final NUL included."""
    if stdin is not None:
        return None
    size = len(prompt.encode('utf-8'))
    if size < MAX_ARG_STRLEN:
        return None
    return (f'{agent.key} not started: its prompt is {size} bytes, and {agent.kind} takes it as '
            f'one argument, which the kernel accepts up to {MAX_ARG_STRLEN - 1} bytes '
            '(MAX_ARG_STRLEN); a retry with the same prompt fails the same way')


# A CLI that could not start for a missing or non-executable binary is started once more, after
# this pause, in the same turn (#218): an update that replaces the binary lasts a few seconds.
START_RETRY_SECONDS = 30
START_RETRY_ERRORS = (FileNotFoundError, PermissionError)


class AgentRunner:
    """``on_turn(agent, prompt_path)``, if given, is called when a turn starts. ``stall``
    (``stall.StallWatch``), if given, checks each turn for stalls while it runs. A CLI that cannot
    start (``START_RETRY_ERRORS``) is started once more after ``START_RETRY_SECONDS``, waited
    with ``sleep``; a second failure raises ``StartFailure``.

    ``last_report`` is the ``telemetry`` of the latest turn, ``(fields, models)``, set whether
    the turn succeeded or failed; None when the CLI did not complete (timeout, stall, failed
    start), so that nothing is attested. It belongs to the calling thread: parallel actions
    (#176) each read the report of their own turn. ``last_command``, in the same way, is the
    last command the latest turn's output exposes (``public_command``), whether the turn ended
    or was stopped, or None. ``clock`` dates the failures that announce when the model is back
    (#151).

    ``agent_user`` (``agentuser.AgentUser``, #415), if given, runs every CLI, its version
    included, as that user, and kills a stopped turn as that user. The files the CLI reads or
    writes besides its worktree, the schema of the turn and the final message of codex, are
    then in ``shared_dir`` (``agentuser.SharedDir``): the schema a new file in its ``schemas``,
    which that user cannot write, the final message in a new directory of the turn in its
    ``turns``, the only place that user writes. The final message is then copied to the turn's
    log without following links, and read from there, as without an agent user: a link, a hard
    link or anything but a regular file fails the turn. Before each agy turn, the ``bin`` of
    agy's shell tool in that user's home is read as that user: anything but the wrapper agy
    writes there refuses the turn before it starts (``ToolChanged``, #494).

    Before every turn, with an agent user, the directories of its CLIs and the root of its home
    are listed as that user (``AgentUser.cli_state``, #517, #792): an entry that is not in the list of the code refuses the
    turn before it starts (``CliStateRefused``). Before it, what the CLI of the turn would read
    again as context (``agentuser.CLI_CLEARED``) is removed. The turns of a CLI that keeps such
    memories (agy) run one at a time: a turn waits for the one of the same CLI that runs,
    which could leave it memories while both run, and is cancelled while it waits (#521). The
    turns of different CLIs, and those of claude and codex, whose memories are off, still run
    together.

    ``seal`` (``Workspace.seal``), if given, is called with the working directory just before
    each start of a CLI and after each turn (advisory GHSA-3xpr-v9h8-27jh): the configuration of
    the agent CLIs (``workspace.CLI_CONFIG``) found at its root is moved out of it, with an
    ``ALERT:`` line on ``log``; what it cannot move before a start refuses the turn, and after
    a turn fails it (``WorktreeConfigRefused``). Without a seal, such an entry refuses the
    turn.

    ``deadlines(started_by)`` gives the ends of the turns running now, on the ``monotonic``
    clock: each the start of the CLI plus the ``timeout`` it started with (#978); with
    ``started_by``, only those of the turns started by then. The extension of the stop of the
    service (``stopextend.StopExtender``) waits for those started by the request to stop."""

    def __init__(self, log_dir, timeout, run=subprocess.run, env=None, on_turn=None, stall=None,
                 clock=time.time, sleep=time.sleep, agent_user=None, shared_dir=None, seal=None,
                 log=None, monotonic=time.monotonic):
        if agent_user is not None and shared_dir is None:
            raise ValueError('an agent user needs a shared directory')
        self.agent_user = agent_user
        self._seal = seal
        self._log = log
        # The turns of each CLI running now (#517): parallel actions share the runner. A turn
        # of a CLI with memories to clear waits on ``_cli_idle`` until none of its CLI runs.
        self._running = {}
        self._running_lock = threading.Lock()
        self._cli_idle = threading.Condition(self._running_lock)
        self.shared_dir = None if shared_dir is None else Path(shared_dir)
        self.shared = None if shared_dir is None else SharedDir(shared_dir)
        self.log_dir = Path(log_dir)
        self._clock = clock
        self._sleep = sleep
        self.timeout = timeout
        self._run = run
        self._env = env
        self._on_turn = on_turn
        self._stall = stall
        self._versions = {}
        self._local = threading.local()
        self._monotonic = monotonic
        # The monotonic start and end of each turn running now (#978): the end is its start plus
        # the limit it started with, for the extension of the stop of the service
        # (``stopextend``).
        self._deadlines = {}

    def deadlines(self, started_by=None):
        """The monotonic ends of the turns running now, each its start plus its limit (#978);
        with ``started_by`` (a ``monotonic`` time), only those of the turns started by then."""
        with self._running_lock:
            return [end for start, end in self._deadlines.values()
                    if started_by is None or start <= started_by]

    def configure(self, timeout, stall_seconds, stall_action, env):
        """The limits of the turns that start from now (#980, ``devloop run`` reads them again
        before each tick): ``timeout``, the inactivity of the stall check (a new watch: the turns
        running keep theirs) and the variables ``env`` of the environment. A turn running keeps
        the limits it started with."""
        self.timeout = timeout
        if self._stall is not None and (self._stall.seconds, self._stall.action) != (
                stall_seconds, stall_action):
            self._stall = self._stall.with_limits(stall_seconds, stall_action)
        if self._env is not None:
            self._env.update(env)

    def limits(self):
        """The limits a turn starting now in this thread gets, those its action holds included:
        for ``holding``, in this thread or in another one of the same action."""
        timeout, stall, env = self._limits()
        return (timeout, stall, None if env is None else dict(env))

    @contextmanager
    def holding(self, limits):
        """The turns this thread runs inside the block have ``limits`` (of ``limits()``), not
        those ``configure`` sets meanwhile (#980): an action of the continuous mode keeps the
        limits it started with."""
        previous = getattr(self._local, 'limits', None)
        self._local.limits = limits
        try:
            yield
        finally:
            self._local.limits = previous

    def _limits(self):
        """``(timeout, stall, env)`` of a turn starting now in this thread."""
        held = getattr(self._local, 'limits', None)
        return held if held is not None else (self.timeout, self._stall, self._env)

    @contextmanager
    def _timed(self, timeout):
        """The block runs a turn with the limit ``timeout``: its end is in ``deadlines``."""
        key = object()
        with self._running_lock:
            start = self._monotonic()
            self._deadlines[key] = (start, start + timeout)
        try:
            yield
        finally:
            with self._running_lock:
                del self._deadlines[key]

    @property
    def last_report(self):
        return getattr(self._local, 'report', None)

    @last_report.setter
    def last_report(self, report):
        self._local.report = report

    @property
    def last_quota(self):
        return getattr(self._local, 'quota', None)

    @last_quota.setter
    def last_quota(self, quota):
        self._local.quota = quota

    @property
    def last_quota_status(self):
        return getattr(self._local, 'quota_status', None)

    @last_quota_status.setter
    def last_quota_status(self, status):
        self._local.quota_status = status

    @contextmanager
    def cancellable(self, event):
        """The turns this thread runs inside the block stop when ``event`` is set (#521): one
        that has not started yet raises ``TurnCancelled`` without starting, a running one has
        its whole process group killed, and raises ``TurnCancelled``."""
        previous = getattr(self._local, 'cancel', None)
        self._local.cancel = event
        try:
            yield
        finally:
            self._local.cancel = previous

    def cancel_event(self):
        """The event of the ``cancellable`` block this thread runs in, or None: it also ends
        the wait of the local tests of this thread for the CPU (#1200)."""
        return getattr(self._local, 'cancel', None)

    @property
    def last_command(self):
        return getattr(self._local, 'command', None)

    @last_command.setter
    def last_command(self, command):
        self._local.command = command

    def _refused(self, agent, message, text, log, workdir):
        """Raise ``ContentRefused`` when ``text``, the error messages of a failed turn, says
        that the provider refused its content (#777): before any check of unavailability,
        which it never is. The provider's message is cleaned for a public comment, and so is
        ``message``: the caller never puts the provider's raw message in it."""
        refusal = refusal_reason(agent, text)
        if refusal:
            refusal = public_text(refusal, workdir, self._env)
            message = public_text(message, workdir, self._env)
            raise ContentRefused(f'{message}; the provider refused the content of the turn: '
                                 f'"{refusal}"', log, refusal)

    def _resets_at(self, text):
        """The epoch the error in ``text`` announces the model back at, or None (#151)."""
        seconds = reset_seconds(text)
        return None if seconds is None else self._clock() + seconds

    def _unavailable_outcome(self, agent, returncode, text, quota):
        """``(reason, resets_at, kind)`` when a failed turn counts as unavailable from its
        CLI error text or from an exhausted quota window in ``quota`` (ADR 0010, section 3.2),
        else ``(None, None, None)``."""
        reason = unavailable_reason(agent, returncode, text)
        quota_reason = quota_unavailable_reason(text, quota)
        if not reason and not quota_reason:
            return None, None, None
        kind = QUOTA if quota_reason else unavailable_kind(agent, text)
        resets_at = self._resets_at(text)
        if resets_at is None and kind == QUOTA:
            resets_at = exhausted_reset_epoch(quota, now=self._clock(), include_full=bool(reason))
        return reason or quota_reason, resets_at, kind

    def version(self, agent):
        """The CLI version, cached once known; a failed lookup is retried on the next call."""
        if agent.key in self._versions:
            return self._versions[agent.key]
        argv, kwargs = list(agent.version_cmd), {}
        if self.agent_user is not None:  # the CLI the turns run (#415)
            argv = self.agent_user.command(argv)
            if self._env is not None:
                kwargs['env'] = self._env
        try:
            done = self._run(argv, capture_output=True, text=True, timeout=60, **kwargs)
        except (OSError, subprocess.SubprocessError):
            return None
        version = parse_version(done.stdout + done.stderr)
        if version:
            self._versions[agent.key] = version
        return version

    def header(self, agent):
        """The header of a text of ``agent`` that devloop publishes (#232): the identity it
        publishes with and the version of devloop, then the agent, its model and reasoning
        level, in one block."""
        return header(agent.display_name, self.version(agent), agent.model_label,
                      turn_effort(agent), bot=agent_bot(agent.key), version=devloop_version())

    def run(self, agent, mode, prompt, schema_name, workdir, label, images=()):
        """Run one turn in ``workdir`` and return its schema-valid output. ``images``: the
        reference images attached to a codex turn (#1061, ``build_command``)."""
        self.last_report = None
        self.last_quota = None
        self.last_quota_status = None
        self.last_command = None
        cancel = getattr(self._local, 'cancel', None)
        if cancel is not None and cancel.is_set():  # no longer needed (#521): never started
            raise TurnCancelled(f'{agent.key}: turn cancelled before it started')
        try:
            if self.agent_user is None:
                result = self._started(agent, mode, prompt, schema_name, workdir, label,
                                       images)
            else:
                self._check_cli_state(agent)
                try:
                    result = self._started(agent, mode, prompt, schema_name, workdir, label,
                                           images)
                finally:
                    with self._cli_idle:
                        self._running[agent.kind] -= 1
                        self._cli_idle.notify_all()
        except TurnNotClosed:
            # Its processes may still write (ADR 0011, 1.3): the worktree stays as it is.
            raise
        except BaseException as exc:
            refused = self._seal_after(agent, workdir)
            if refused is not None:
                # The turn keeps its own error, a cancellation too; what could not be moved out
                # of the working directory rides along (advisory GHSA-3xpr-v9h8-27jh), so that
                # the caller keeps the directory as evidence (``context._worktree_left``).
                try:
                    exc.worktree_refused = refused
                except AttributeError:
                    pass
            raise
        refused = self._seal_after(agent, workdir)
        if refused is not None:
            raise refused
        return result

    def _seal_after(self, agent, workdir):
        """After a turn, whatever its end: what it left of the configuration of the agent CLIs
        is moved out of ``workdir`` at once (``seal``), with its ``ALERT:``, so that the evidence
        stays even when the worktree is removed. What cannot be moved is an ``ALERT:`` too, and
        the ``WorktreeConfigRefused`` returned: the turn that ended fails with it, so that its
        result is not published; a turn that failed keeps its own error, with the refusal in
        its ``worktree_refused``."""
        if self._seal is None:
            return None
        try:
            self._sealed(agent, workdir, self._seal(workdir), 'after the turn')
        except (WorkspaceError, OSError) as exc:
            if self._log is not None:
                self._log(f'ALERT: {agent.key}: the configuration of the agent CLIs in {workdir} '
                          f'could not be moved after the turn: {exc} (advisory '
                          'GHSA-3xpr-v9h8-27jh)')
            refused = WorktreeConfigRefused(
                f'{agent.key}: the turn left configuration of the agent CLIs in its working '
                f'directory that could not be moved out of it: {exc}. Its result is not used: '
                'find which turn wrote it, with the loop stopped')
            refused.__cause__ = exc
            return refused
        return None

    def _sealed(self, agent, workdir, moved, when):
        if moved and self._log is not None:
            evidence, names = moved
            # Before a start the CLI of this turn does not load it; after a turn, the turn may
            # have written it and loaded it already.
            what = ('the CLI of the turn does not load it' if when == 'before the turn'
                    else 'the turn may have written it and loaded it')
            # No claim on what a push sends beyond its check: a push whose commit changes these
            # paths against the starts its step checked is refused (``_push_protected``).
            self._log(f'ALERT: {agent.key}: the configuration of the agent CLIs was in '
                      f'{workdir} {when}: {", ".join(names)}; moved to {evidence} as '
                      f'evidence; {what}; devloop refuses a push whose commit changes it '
                      '(advisory GHSA-3xpr-v9h8-27jh)')

    def _check_worktree(self, agent, workdir):
        """Just before each start of the CLI of ``agent`` in ``workdir``, its retry included and
        after any wait (advisory GHSA-3xpr-v9h8-27jh): nothing of ``CLI_CONFIG`` at its root.
        With ``seal`` (``Workspace.seal``) what a turn before left there is moved out as
        evidence, and an ``ALERT:`` line in the log says so. The turn is refused
        (``WorktreeConfigRefused``) if the move fails. For callers that omit ``seal``, the safe
        default is to refuse the turn whenever CLI configuration is present."""
        if self._seal is None:
            try:
                found = cli_config_in(workdir)
            except OSError as exc:  # listed: never taken for a CLI that could not start
                found = [f'{workdir} cannot be listed: {exc.strerror or exc}']
            if found:
                raise WorktreeConfigRefused(
                    f'{agent.key}: turn refused before it started, the working directory holds '
                    f'configuration of the agent CLIs that a turn would load: {", ".join(found)}')
            return
        try:
            moved = self._seal(workdir)
        except (WorkspaceError, OSError) as exc:
            raise WorktreeConfigRefused(
                f'{agent.key}: turn refused before it started: {exc}. devloop runs no turn over '
                'the configuration of the agent CLIs: remove it from the working directory with '
                'the loop stopped, and find which turn or commit left it') from exc
        self._sealed(agent, workdir, moved, 'before the turn')

    def _check_cli_state(self, agent):
        """Before a turn of ``agent`` (#517): when its CLI keeps memories to clear
        (``agentuser.cleared_for``), wait until no other turn of that CLI runs, so that no turn
        reads what another one leaves there, and remove them; a turn cancelled while it waits
        raises ``TurnCancelled`` (#521). Then refuse the turn (``CliStateRefused``) when a
        directory of the CLIs or the root of the home (#792) holds an entry that is not in the
        list of the code, or cannot be read. Otherwise the turn counts as running until it ends."""
        clear = cleared_for(agent.kind)
        cancel = getattr(self._local, 'cancel', None)
        with self._cli_idle:
            while clear and self._running.get(agent.kind, 0):
                if cancel is not None and cancel.is_set():
                    raise TurnCancelled(f'{agent.key}: turn cancelled before it started')
                self._cli_idle.wait(timeout=1)
            running = self._running.get(agent.kind, 0)
            try:
                problems = self.agent_user.cli_state(clear)
            except AgentUserError as exc:
                problems = [str(exc)]
            if problems:
                raise CliStateRefused(
                    f'{agent.key}: turn refused before it started, the directories of the CLIs '
                    f'or the root of the home of {self.agent_user.name} hold what devloop does '
                    'not admit: '
                    f'{"; ".join(problems)}. With the loop stopped, remove it as '
                    f'{self.agent_user.name} and find which turn or test wrote it, or add the '
                    'entry to the list with a PR (ops/host/migrate.md)')
            self._running[agent.kind] = running + 1

    def _started(self, agent, mode, prompt, schema_name, workdir, label, images=()):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        stem = self.log_dir / f'{time.strftime("%Y%m%dT%H%M%S")}-{label}-{agent.key}'
        logged = stem.with_suffix('.last.json')
        if self.agent_user is not None and agent.kind == 'agy':
            self._check_agy_bin(agent)
        if self.agent_user is None:
            return self._turn(agent, mode, prompt, schema_name, workdir, stem, logged,
                              schema_path(schema_name), images=images)
        # The agent user cannot read state_dir nor the pinned copy (#415): the schema and the
        # final message of codex pass through the shared directory. The schema is a new file
        # in a directory the agent user cannot write; the final message is written in a new
        # directory of the turn, and read back into the log without following links.
        shared = self.shared
        name = f'{stem.name}-{secrets.token_hex(6)}.schema.json'
        try:
            schema_file = shared.write(SCHEMAS, name, schema_path(schema_name).read_bytes())
        except OSError as exc:
            raise AgentError(f'{agent.key}: the schema of the turn in {shared.path}: '
                             f'{exc}') from exc
        try:
            turn_dir = shared.new_dir(TURNS, f'{stem.name}-')
        except OSError as exc:
            self._discard(SCHEMAS, schema_file)
            raise AgentError(f'{agent.key}: the directory of the turn in {shared.path}: '
                             f'{exc}') from exc
        collected = []

        def collect():
            """The final message, copied once into the log ``logged``, which is returned."""
            if collected:
                return logged
            collected.append(True)
            try:
                data = shared.read(TURNS, turn_dir.name, FINAL_MESSAGE)
            except OSError as exc:
                raise AgentError(f'{agent.key}: final message refused: {exc}') from exc
            if data is not None:
                logged.write_bytes(data)
            return logged

        try:
            return self._turn(agent, mode, prompt, schema_name, workdir, stem,
                              turn_dir / FINAL_MESSAGE, schema_file, collect, images=images)
        finally:
            try:
                collect()  # the final message of a turn that was stopped, as evidence
            except AgentError:
                pass
            self._discard(SCHEMAS, schema_file)
            self._discard(TURNS, turn_dir)

    def _check_agy_bin(self, agent):
        """Refuse the agy turn (``ToolChanged``) when the agent user's ``bin`` of agy's shell
        tool holds anything but the wrapper agy writes there, or cannot be read (#494)."""
        try:
            problems = self.agent_user.agy_bin_problems()
        except AgentUserError as exc:
            problems = [str(exc)]
        if problems:
            raise ToolChanged(f'{agent.key}: turn refused before it started, the shell tool of '
                              f'agy has changed: {"; ".join(problems)}. Remove what is not the '
                              'wrapper as the agent user, with the loop stopped, and find which '
                              'turn wrote it (ops/host/migrate.md)')

    def _discard(self, sub, path):
        """Remove ``path``, a file of ``SCHEMAS`` or a directory of ``TURNS``, from the shared
        directory; what the agent user created with a restrictive mode is opened first. Never
        raises."""
        try:
            if sub == SCHEMAS:
                self.shared.remove(sub, path.name)
                return
            try:
                self.shared.remove_dir(sub, path.name)
            except OSError:
                self.agent_user.release(path)
                self.shared.remove_dir(sub, path.name)
        except OSError:
            pass

    def _turn(self, agent, mode, prompt, schema_name, workdir, stem, out_file, schema_file,
              collect=None, images=()):
        prompt = turn_prompt(agent, mode, prompt)
        argv, stdin = build_command(agent, mode, prompt, schema_file=schema_file,
                                    out_file=out_file, images=images)
        cli = argv[0]
        # With the turn units of the host (ADR 0011, #742) the helper starts the turn: its argv
        # is made at each start (``launch``), with an id of its own.
        units = getattr(self.agent_user, 'units', None)
        command = argv
        if self.agent_user is not None and units is None:
            argv = self.agent_user.command(argv)
        prompt_file = stem.with_suffix('.prompt.md')
        prompt_file.write_text(prompt, encoding='utf-8')
        log = stem.with_suffix('.log')
        too_large = prompt_too_large(agent, prompt, stdin)
        if too_large:  # never started (#1122): the exec would fail with E2BIG
            log.write_text(f'$ {cli} ({mode})\n{too_large}\n', encoding='utf-8')
            raise PromptTooLarge(too_large, log)
        if self._on_turn:
            self._on_turn(agent, prompt_file)
        # The limits of this turn, to its end (#978, #980): those of now, or those its action
        # holds.
        limit, stall, env = self._limits()
        if self.agent_user is not None:  # git trusts the worktree of the turn, not ours (#500)
            env = self.agent_user.git_env(os.environ if env is None else env, workdir)
        kwargs = {'env': env} if env is not None else {}
        if agent.kind == 'claude':
            kwargs['env'] = {**(os.environ if env is None else env), **CLAUDE_TURN_ENV}
        # Its own process group: a timeout also stops the commands the CLI left in the background.
        run = self._run
        watched = run is subprocess.run and stall is not None
        if run is subprocess.run:
            run = run_in_group

        def launch():
            self._check_worktree(agent, workdir)  # each start, after any wait
            extra = dict(kwargs)
            if watched:  # each start its own watch: a pause before it is no inactivity
                extra.update(watch=stall.turn(agent.key, workdir),
                             watch_interval=stall.interval)
            if run is run_in_group and self.agent_user is not None:
                extra['kill'] = self.agent_user.kill_group  # its processes, not ours (#415)
            cancel = getattr(self._local, 'cancel', None)
            if run is run_in_group and cancel is not None:
                extra['cancel'] = cancel  # stopped once no longer needed (#521)
            timeout = limit  # the limit the turn starts with, to its end (#978)
            if units is None:
                with self._timed(timeout):
                    return run(argv, input=stdin, cwd=workdir, capture_output=True, text=True,
                               timeout=timeout, **extra)
            turn_id = units.new_id()
            unit_argv = units.command(turn_id, workdir, kwargs.get('env', os.environ),
                                      command)
            if run is run_in_group:
                # The unit is stopped through the helper: every process of its cgroup (#742).
                extra['kill'] = lambda _pgid: units.stop(turn_id)
                if 'watch' in extra:  # the processes of the unit, not those of sudo
                    extra['watch'] = units.watching(turn_id, extra['watch'])
            try:
                with self._timed(timeout):
                    done = run(unit_argv, input=stdin, cwd=workdir, capture_output=True,
                               text=True, timeout=timeout, **extra)
            finally:
                # The proof (ADR 0011, 1.3), before the check of the files of the worktree.
                units.prove_closed(turn_id, agent.key)
            stderr, outcome = split_outcome(done.stderr)
            done = subprocess.CompletedProcess(done.args, done.returncode, done.stdout, stderr)
            if outcome is not None and outcome.oom:
                error = TurnMemoryExceeded(f'{agent.key} {outcome.memory_text()}', log)
                error.partial_output = (done.stdout, done.stderr)  # in the log, below
                error.tail = output_tail(done.stdout, done.stderr, workdir, self._env)
                raise error
            return done

        def write_log(status, stdout, stderr):
            log.write_text(f'$ {cli} ({mode})\n{status}\n--- stdout\n{stdout}'
                           f'\n--- stderr\n{stderr}', encoding='utf-8')

        def stopped_log(status, stdout='', stderr=''):
            # The comment of a failed turn cites the log: it exists even when the turn did not
            # end on its own (issue #215). A log that cannot be written does not hide why the
            # turn failed.
            try:
                write_log(status, partial_text(stdout), partial_text(stderr))
            except OSError:
                pass

        if agent.kind == 'codex':
            codex_root = _codex_sessions_dir(env=env, agent_user=self.agent_user)
            codex_before = codex_session_paths(codex_root) if codex_root is not None else None
            turn_started = self._clock()
        else:
            codex_root = codex_before = turn_started = None
        retried = ''
        try:
            try:
                done = launch()
            except START_RETRY_ERRORS as exc:
                # A binary missing for a moment, as while a CLI updates itself (#218): once
                # more, in the same turn, after a pause.
                stopped_log(f'could not start: {exc}; retrying in {START_RETRY_SECONDS}s')
                self._sleep(START_RETRY_SECONDS)
                retried = ' (again, after one retry)'
                done = launch()
        except AgentError as exc:  # the stall check stopped the turn
            out, err = (partial_text(p) for p in (getattr(exc, 'partial_output', None)
                                                  or ('', '')))
            stopped_log(f'stopped: {exc}', out, err)
            self.last_command = public_command(agent.kind, out, workdir, self._env)
            exc.log = log
            raise
        except Cancelled as exc:  # no longer needed (#521): neither a failure nor a timeout
            out, err = (partial_text(p) for p in exc.partial_output)
            message = f'{agent.key} cancelled: its result is no longer needed'
            stopped_log(message, out, err)
            self.last_command = public_command(agent.kind, out, workdir, self._env)
            raise TurnCancelled(message, log) from None
        except subprocess.TimeoutExpired as exc:
            out, err = partial_text(exc.output), partial_text(exc.stderr)
            message = f'{agent.key} timed out after {limit}s'
            stopped_log(message, out, err)
            self.last_command = public_command(agent.kind, out, workdir, self._env)
            error = AgentError(message, log)
            error.tail = output_tail(out, err, workdir, self._env)
            error.timed_out = True
            raise error from exc
        except OSError as exc:
            stopped_log(f'could not start{retried}: {exc}')
            raise StartFailure(f'{agent.key} could not start{retried}: {exc}', log) from exc
        self.last_report = telemetry(agent.kind, done.stdout)
        self.last_quota, self.last_quota_status = turn_quota(
            agent.kind, done.stdout, read_at=iso(self._clock()), group=quota_group_of(agent),
            workdir=workdir, sessions_root=codex_root, known_before=codex_before,
            started_at=turn_started)
        self.last_command = public_command(agent.kind, done.stdout, workdir, self._env)
        write_log(f'exit {done.returncode}', done.stdout, done.stderr)
        if collect is not None:
            try:
                out_file = collect()  # the copy in the log, never the agent user's file
            except AgentError as exc:
                exc.log = log
                raise
        # Only the CLI's error messages, never the output of the agent's commands (#777).
        text = error_messages(agent.kind, done.stdout, done.stderr)
        stopped = no_output_reason(agent.kind, done.stdout, done.stderr)
        denied = denied_actions(agent.kind, done.stdout)
        denied = f'; denied_actions: {denied}' if denied else ''
        if done.returncode == 0 and stopped:
            # Not an empty result: the turn failed, for example on a permission it could not ask.
            message = f'{agent.key} stopped without output: {stopped}{denied}'
            permission = denied_permission(stopped)
            if permission:
                raise PermissionDenied(message, log, permission,
                                       denied_target(agent.kind, done.stdout, permission),
                                       denied_command(agent.kind, done.stdout, workdir,
                                                      self._env, permission=permission),
                                       denied_class(agent, mode, raw_denied_command(
                                           agent.kind, done.stdout, permission)))
            # No diagnostic of a denial, only agy's note of an empty run (#222).
            empty = stopped == 'no output' and empty_run(agent.kind, done.stdout, done.stderr)
            if empty:
                raise NoOutput(f'{agent.key} returned no output: {empty}', log)
            raise AgentError(message, log)
        if done.returncode != 0:
            message = f'{agent.key} exited with {done.returncode}'
            if stopped and stopped != 'no output':
                message += f': {stopped}'
            message += denied
            self._refused(agent, message, text, log, workdir)
            if left_no_output(agent.kind, done.stdout, out_file):
                reason, resets_at, unavail_kind = self._unavailable_outcome(
                    agent, done.returncode, text, self.last_quota)
                if reason:
                    raise ModelUnavailable(message, log, reason, resets_at, kind=unavail_kind)
            # A result or a parse error: the turn failed, but not for lack of a model (#121).
            raise AgentError(message, log)
        try:
            output = extract_output(agent.kind, done.stdout, out_file)
            # A field the output may lack is filled in before the check (#434): a review
            # without ``operator_reason`` is a ``decision``, not a failure of the tool.
            return validate(with_defaults(schema_name, output), load_schema(schema_name))
        except EnvelopeError as exc:
            # The envelope's raw message is in ``exc`` and the refusal quotes it, cleaned.
            self._refused(agent, f'{agent.key} returned an error{denied}', text, log, workdir)
            reason, resets_at, unavail_kind = self._unavailable_outcome(
                agent, None, text, self.last_quota)
            if reason:
                raise ModelUnavailable(str(exc), log, reason, resets_at,
                                       kind=unavail_kind) from exc
            if denied:
                raise EnvelopeError(f'{exc}{denied}', log) from exc
            exc.log = log
            raise
        except AgentError as exc:
            if denied:  # a denied action, not an empty run (#155): never ``NoOutput``
                raise AgentError(f'{exc}{denied}', log) from exc
            exc.log = log
            raise
        except (SchemaError, json.JSONDecodeError) as exc:
            raise AgentError(f'{agent.key} output does not match {schema_name}: {exc}', log) from exc
