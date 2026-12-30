"""The host's details out of the texts published on GitHub (#583).

The repository is public, and a text published on GitHub stays readable in its revisions. The
output of the tests and of the commands that devloop quotes (a traceback of a ``host_tests``
escalation, the tail of a failed run, an agent's text) holds the paths of the host: the homes,
and with them the names of the roles' system users, the ``state_dir`` with its worktrees, the
key_dirs and the names of the key files. Before a text is published, ``Redactor.redact`` puts
the names of the parameters of ``ops/params.env`` in their place:

- every path of the map, longest first: the ``state_dir`` lies inside a home, and becomes
  ``$STATE_DIR``, never ``$DEVLOOP_HOME/...``. A path ends where a name does: ``/home/devloop``
  does not match ``/home/devloop-agent``. ``$HOME`` alone is never used: a traceback holds the
  homes of different users;
- the name of a role's user standing alone, as ``<DEVLOOP_USER>``: only a name that is not one
  of the documented defaults (``PUBLIC_USERS``, already in the public documentation, and
  common words of devloop's own texts), at least ``MIN_USER`` characters long, and not one of
  the GitHub logins of ``keep`` (the trusted users, whose names the records carry, and the
  logins of ``operator_mentions``, #593, whose mentions must reach them, and the owner and the
  name of the managed repository, ``repo``, #939);
- the name of a key file (``<slug>.<date>.private-key.pem``) as the role of its app, never the
  slug nor the date: ``<chiave dell'app implementer>``;
- the other names of the installation (``names`` of the map: ``SERVICE_NAME``), as
  ``$SERVICE_NAME``, standing alone or in a path or the name of a unit
  (``$SYSTEMD_DIR/$SERVICE_NAME.service``), under the same conditions as a user's;
- the name of a turn's unit (``devloop-turn-<project>-<id>``, #742), with the project and the
  id of the turn, as ``TURN_UNIT``, standing alone or in a path (#929);
- the project in the name of the other units of a project (``PROJECT_UNITS``: the instance of
  their templates, ``devloop-role-watchdog@<project>.timer``), as ``$PROJECT``: its default
  ``_default``, without ``PROJECT``, stays, as the default of the service does (#929). These
  two need no map: the schema of the names is ops'.

The records of the markers that end a body (``markdown.publishable``) are JSON in Base64, and
anyone decodes them (#620). Their free texts (``TEXT_FIELDS``: reasons, summaries, findings,
errors, the commands of a turn) pass through the same substitutions, whatever they hold, and the
marker is encoded again. Everything else stays as devloop wrote it: the identifiers and the
fields devloop compares when it reads a record back (heads, hashes, comment ids, classes, keys,
steps, agents, logins, the profiles of the receipts), which a name or a user of the host may
equal (``SERVICE_NAME=fix``, ``AGENT_USER=claude``). A marker with nothing to replace, of a kind
without free texts, or that does not decode, is the very same line.

The text of a conclave proposal is bound by its hash, which the votes and the ``/devloop vote``
commands cite (``BOUND_FIELDS``): the dispatcher redacts a new proposal before hashing it
(``redact_text``), so its record has nothing left to replace; a record whose proposal would
still change is not published (``BoundTextChanged``): its hashes are never computed again, and
no approval passes to a text other than the one voted.

The map comes from ops (``ops/host/setup-devloop.sh`` writes ``MAP_FILE`` in the ``state_dir``
from the resolved parameters, never reading a key) and devloop reads it at the start; the
runtime values of the dispatcher prevail for its ``state_dir`` and its key_dir, and its own
home and user and the agent user's fill what the map lacks. Without the map, those runtime
values alone are replaced.

``host_details`` is the last check of the role scripts that publish on their own
(``scripts/supervisor-token.py``, ``scripts/control-plane-token.py``): a body that still holds an
absolute path of the host or the name of a key file is refused, unless the caller passes
``ALLOW_OPTION``, whose every use is logged (``publication_check``).
"""

import base64
import binascii
import json
import os
import pwd
import re
import sys
from pathlib import Path

from .github import GitHubError
from .markdown import marker

# The map of the substitutions, in the state_dir, written by ops/host/setup-devloop.sh.
MAP_FILE = 'redactions.json'
# The names of the parameters (ops/params.env) a path or a user of the map may have.
NAME = re.compile(r'^[A-Z][A-Z0-9_]*$')
# The default names of the roles' users: public in the documentation, and words of devloop's
# own texts. Replacing them would rewrite every "devloop" of a comment.
PUBLIC_USERS = frozenset({'devloop', 'devloop-agent', 'supervisor', 'coordinator',
                          'role-watchdog', 'role-sentinel', 'root'})
MIN_USER = 3
# A key file GitHub generated for an app (``apps.find_key``).
KEY_FILE = re.compile(r'(?<![\w.-])([A-Za-z0-9][A-Za-z0-9-]*)\.\d{4}-\d{2}-\d{2}\.private-key'
                      r'\.pem\b')
# Where a path or a name stops: it does not go on with another character of a name.
_AFTER_PATH = r'(?![\w.-])'
_BEFORE = r'(?<![\w.-])'
# A user stands alone: not inside a name nor a path.
_BEFORE_USER = r'(?<![\w./-])'
_AFTER_USER = r'(?![\w/-])'
# Another name of the installation (``SERVICE_NAME``): alone, or a name of a path or of a unit
# (``/etc/systemd/system/<name>.service``), never a part of a longer name.
_BEFORE_NAME = r'(?<![\w.@-])'
_AFTER_NAME = r'(?![\w@-])'
# The unit of a turn (``ops/host/turn-unit.sh``: ``devloop-turn-<project>-<id>``, #742), with
# the project (``PROJECT``, or ``_default`` without it) and the id of the turn
# (``turnunit.TURN_ID``), alone or in a path; its suffix (``.service``) stays (#929).
_TURN_UNIT = re.compile(_BEFORE_NAME + r'devloop-turn-(?:_default|[a-z0-9][a-z0-9-]*)'
                        r'-[0-9a-f]{12}' + _AFTER_NAME)
TURN_UNIT = '<unità del turno>'
# The templates of ops whose instance is the project (``OPS_INSTANCE`` of ``ops/lib.sh``), but
# the service's (``SERVICE_NAME``): their instance becomes ``$PROJECT`` (#929), never
# ``_default`` nor an empty one (the template itself).
PROJECT_UNITS = ('devloop-failed', 'devloop-mailbox-prune', 'devloop-maintenance',
                 'devloop-role-boot', 'devloop-role-restart', 'devloop-role-sentinel',
                 'devloop-role-sentinel-failed',
                 'devloop-role-watchdog', 'devloop-role-watchdog-failed',
                 'devloop-role-watchdog-notify')
_PROJECT_UNIT = re.compile(_BEFORE_NAME + '(' + '|'.join(re.escape(u) for u in PROJECT_UNITS)
                           + r')@[a-z0-9][a-z0-9-]*' + _AFTER_NAME)
# A marker of a record (``markdown.marker``): its payload, JSON in Base64.
_MARKER = re.compile(r'<!-- devloop:(?P<kind>[a-z]+(?:-[a-z]+)*):v1 '
                     r'(?P<payload>[A-Za-z0-9+/=]+) -->')

# The free texts of the records of each kind of marker (#620), as paths of their fields: ``*``
# is every item of a list. Only these are redacted; every other field, and every kind not
# listed, stays as devloop wrote it.
_FINDING = ('title', 'detail', 'evidence', 'suggested_fix')
_GAP = ('description', 'proposed_default')
_CONTRIBUTION = ('missing', 'reserved_reason', 'operator_question', 'options.*')
# Of a ledger turn, verification or event, alone or as a section of a register (#325, #355).
_LEDGER = ('error', 'last_command', 'denied_command', 'command', 'reason',
           'grade.reasons.*.reason', 'reservations.*.reason', 'failed_suites.*')
# Of the record of a write: the PR, a fix, a sync.
_WRITE = ('acceptance_map.*.reason', 'host_step', 'operator_step', 'skipped_models.*.reason',
          'grade.reasons.*.reason')
TEXT_FIELDS = {
    'review': ('summary', 'human_reason', 'merge_reserved_reason', 'note', 'checks_performed.*',
               *(f'{group}.*.{field}' for group in ('blocking_findings', 'non_blocking_findings')
                 for field in _FINDING),
               'previous_findings.*.note', 'skipped_models.*.reason'),
    'fix': ('responses.*.note', 'requests.*.request', 'summary', 'merge_risk', 'title',
            *_WRITE),
    'pr': _WRITE,
    'sync': _WRITE,
    'preflight': ('split', 'trust_policy_reason', 'merge_reserved_reason', 'references.*',
                  'grade_reason', *(f'gaps.*.{field}' for field in _GAP)),
    'notice': ('reason',),
    'ledger': (*_LEDGER, *(f'records.*.{field}' for field in _LEDGER)),
    'hold': ('reason',),
    'supervision': ('reason', *(f'{group}.*.{field}' for group in ('defaults', 'gaps')
                                for field in _GAP)),
    'finding': ('closed.*.reason',),
    'recheck': ('reason',),
    'agent-choice': ('reason', 'refusal', 'missing'),
    'pin': ('reason',),
    'conclave': ('stale', *(f'proposal.{field}' for field in _CONTRIBUTION),
                 *(f'votes.*.{field}' for field in ('reason', *_CONTRIBUTION)),
                 'substitute.why', 'substitute.refused.*.why'),
}
# The free texts bound by a hash that other records and commands cite: never rewritten.
BOUND_FIELDS = {
    'conclave': ('proposal.resolution',),
    'receipt': ('merge_reservations.*.reason',),
}


class BoundTextChanged(GitHubError):
    """A record whose text bound by a hash (``BOUND_FIELDS``) still holds a value of the host:
    it is not published, and the write fails as any other (#620)."""

# The check of the role scripts (#583): an absolute path under one of these prefixes, with at
# least one name after it, or the name of a key file.
HOST_PREFIXES = ('/home/', '/etc/', '/var/lib/', '/usr/local/lib/', '/run/', '/root/')
_HOST_PATH = re.compile(r'(?<![\w.~/-])(?:' + '|'.join(re.escape(p) for p in HOST_PREFIXES)
                        + r')[\w.-]+')
_ANY_KEY_FILE = re.compile(r'[\w.-]*\.private-key\.pem\b')
ALLOW_OPTION = '--allow-host-details'
# Any absolute path (#873), for a text whose paths the redactor does not all know, such as the
# stderr of `gh`: a URL holds none, since its slashes follow a colon or another slash, and
# neither does a path already named by its parameter (``$STATE_DIR/...``).
_ANY_PATH = re.compile(r'(?<![\w.~/:$-])/[\w.@+-]+(?:/[\w.@+-]*)*')
HOST_PATH = '<host path>'
HOST_KEY_FILE = '<key file>'
# The workspace of a GitHub Actions runner (#1199), on a host other than the dispatcher's, whose
# paths no map knows: ``<work>/<name>/<name>``, the directory of the runner's work followed by
# the name of the repository twice. On Unix that directory is ``work`` (hosted runners,
# ``/home/runner/work``), ``_work`` (self-hosted, under the directory of the runner) or
# ``/__w`` (a job in a container); on Windows ``<drive>:\a`` (hosted runners, ``D:\a``) or a
# ``_work`` or ``work`` under the drive, with ``\``, ``\\`` (an escaped string) or ``/`` as the
# separator. A path already named by a parameter (``$GITHUB_WORKSPACE/...``,
# ``$DEVLOOP_HOME/...``) is not one.
_RUNNER_WORKSPACE = re.compile(
    r'(?:(?<![\w.~/:$-])/(?:[\w.@+-]+/)*?(?:_?work|__w)/(?P<unix>[\w.-]+)/(?P=unix)'
    r'|(?<![\w.~/:$\\-])[A-Za-z]:(?P<sep>\\{1,2}|/)'
    r'(?:a|(?:[\w.@+-]+(?P=sep))*?_?work)(?P=sep)(?P<win>[\w.-]+)(?P=sep)(?P=win))'
    + _AFTER_PATH)
RUNNER_WORKSPACE = '$GITHUB_WORKSPACE'


def without_runner_workspace(text):
    """``text``, a log of a CI run, with ``RUNNER_WORKSPACE`` in place of the absolute path of
    the workspace of the runner (#1199): the paths relative to the repository after it stay,
    ``$GITHUB_WORKSPACE/tests/test_x.py``. Anything else is returned as it is."""
    if not isinstance(text, str) or not text:
        return text
    return _RUNNER_WORKSPACE.sub(RUNNER_WORKSPACE, text)


def without_host_details(text, redactor=None):
    """``text`` without the details of the host (#873): the names of the parameters in place of
    the values ``redactor`` knows (``Redactor.redact_text``), when there is one, then
    ``HOST_PATH`` in place of any other absolute path, whatever its prefix, and
    ``HOST_KEY_FILE`` in place of the name of any other key file. For a text that devloop did
    not write, such as an error of `gh`, before it goes in a record or a comment."""
    if not isinstance(text, str) or not text:
        return text
    if redactor is not None:
        text = redactor.redact_text(text)
    return _ANY_KEY_FILE.sub(HOST_KEY_FILE, _ANY_PATH.sub(HOST_PATH, text))


def _absolute(value):
    """``value`` as a path worth replacing: absolute, with at least two names (never ``/`` nor
    ``/home`` alone, which would rewrite every path of a text), without a trailing slash."""
    if not isinstance(value, str) or not value.startswith('/'):
        return None
    value = value.rstrip('/')
    if value.count('/') < 2 or not all(value.split('/')[1:]):
        return None
    return value


class Redactor:
    """The substitutions of one installation: ``paths``, pairs ``(name, path)``; ``users``,
    pairs ``(name, user)``; ``roles``, the slugs of the apps mapped to their roles, and
    ``prefix``, the ``APP_PREFIX`` of ops that tells the role of the other slugs; ``keep``, the
    logins never replaced as users; ``names``, pairs ``(name, value)`` of the other names of
    the installation (``SERVICE_NAME``), under the conditions of the users."""

    def __init__(self, paths=(), users=(), roles=None, keep=(), prefix='', names=()):
        self.prefix = prefix if isinstance(prefix, str) else ''
        seen = {}
        for name, value in paths:
            value = _absolute(value)
            if value and NAME.match(name or '') and value not in seen:
                seen[value] = name
        self.paths = sorted(seen.items(), key=lambda item: (-len(item[0]), item[0]))
        kept = {k.lower() for k in keep if k}
        named = {}
        for name, user in users:
            if (isinstance(user, str) and NAME.match(name or '') and len(user) >= MIN_USER
                    and user not in PUBLIC_USERS and user.lower() not in kept
                    and re.fullmatch(r'[a-z_][a-z0-9_-]*', user) and user not in named):
                named[user] = name
        self.users = sorted(named.items(), key=lambda item: (-len(item[0]), item[0]))
        others = {}
        for name, value in names:
            if (isinstance(value, str) and NAME.match(name or '') and len(value) >= MIN_USER
                    and value not in PUBLIC_USERS and value.lower() not in kept
                    and re.fullmatch(r'[A-Za-z0-9_@-]+', value) and value not in others):
                others[value] = name
        self.names = sorted(others.items(), key=lambda item: (-len(item[0]), item[0]))
        self.roles = dict(roles or {})
        self._path_re = (re.compile(_BEFORE + '(' + '|'.join(re.escape(p) for p, _ in self.paths)
                                    + ')' + _AFTER_PATH) if self.paths else None)
        self._user_re = (re.compile(_BEFORE_USER + '('
                                    + '|'.join(re.escape(u) for u, _ in self.users)
                                    + ')' + _AFTER_USER) if self.users else None)
        self._name_re = (re.compile(_BEFORE_NAME + '('
                                    + '|'.join(re.escape(n) for n, _ in self.names)
                                    + ')' + _AFTER_NAME) if self.names else None)

    def redact(self, text):
        """``text`` with the names of the parameters in place of the host's values: the paths
        first, longest first, then the key files, then the other names, then the units of the
        turns and of the project, then the users standing alone. Its markers are never matched
        as text (a name could match inside their Base64): the free texts of their records are
        redacted (``_marker``). Anything else, None included, is returned as it is."""
        if not isinstance(text, str) or not text:
            return text
        out, end = [], 0
        for match in _MARKER.finditer(text):
            out += [self.redact_text(text[end:match.start()]), self._marker(match)]
            end = match.end()
        out.append(self.redact_text(text[end:]))
        return ''.join(out)

    def _marker(self, match):
        """The marker of ``match`` with the free texts of its record redacted (``TEXT_FIELDS``),
        encoded again: the very same line when nothing changes, its kind has none, or its
        payload does not decode to an object. ``BoundTextChanged`` when a text bound by a hash
        (``BOUND_FIELDS``) would change."""
        kind = match.group('kind')
        if kind not in TEXT_FIELDS and kind not in BOUND_FIELDS:
            return match.group(0)
        try:
            payload = json.loads(base64.b64decode(match.group('payload'), validate=True))
        except (binascii.Error, ValueError):
            return match.group(0)
        if not isinstance(payload, dict):
            return match.group(0)
        for path in BOUND_FIELDS.get(kind, ()):
            if _apply(payload, path.split('.'), self.redact_text) != payload:
                raise BoundTextChanged(
                    f'the {kind} record holds, in {path}, details of the host that a hash binds: '
                    'its hashes are not computed again, and the record is not updated')
        redacted = payload
        for path in TEXT_FIELDS.get(kind, ()):
            redacted = _apply(redacted, path.split('.'), self.redact_text)
        return match.group(0) if redacted == payload else marker(kind, redacted)

    def redact_text(self, text):
        """``redact`` of a text whose markers, if any, are text too: every substitution applies
        to all of it. The free texts of the records, and a new conclave proposal before its hash
        (#620)."""
        if not isinstance(text, str) or not text:
            return text
        if self._path_re is not None:
            names = dict(self.paths)
            text = self._path_re.sub(lambda m: '$' + names[m.group(1)], text)
        text = KEY_FILE.sub(self._key, text)
        if self._name_re is not None:
            names = dict(self.names)
            text = self._name_re.sub(lambda m: '$' + names[m.group(1)], text)
        text = _TURN_UNIT.sub(TURN_UNIT, text)
        text = _PROJECT_UNIT.sub(lambda m: m.group(1) + '@$PROJECT', text)
        if self._user_re is not None:
            users = dict(self.users)
            text = self._user_re.sub(lambda m: f'<{users[m.group(1)]}>', text)
        return text

    def _key(self, match):
        slug = match.group(1)
        role = self.roles.get(slug)
        if role is None and self.prefix and slug.startswith(self.prefix):
            role = slug[len(self.prefix):] or None
        return f"<chiave dell'app {role}>" if role else "<chiave di un'app>"

    @classmethod
    def from_map(cls, data, roles=None, keep=()):
        """The redactor of a map as ``MAP_FILE`` holds it: ``{"paths": {NAME: path},
        "users": {NAME: user}, "names": {NAME: value}, "app_prefix": APP_PREFIX}``. Anything
        else in it is ignored."""
        data = data if isinstance(data, dict) else {}
        paths = data.get('paths') if isinstance(data.get('paths'), dict) else {}
        users = data.get('users') if isinstance(data.get('users'), dict) else {}
        names = data.get('names') if isinstance(data.get('names'), dict) else {}
        return cls(paths.items(), users.items(), roles, keep, data.get('app_prefix', ''),
                   names.items())


def _apply(value, parts, redact):
    """``value`` with ``redact`` applied to the strings at the path ``parts`` (``TEXT_FIELDS``),
    a new object only where one changes: a field missing, or of another type, stays as it is."""
    if not parts:
        return redact(value) if isinstance(value, str) else value
    head, rest = parts[0], parts[1:]
    if head == '*':
        if not isinstance(value, list):
            return value
        return [_apply(item, rest, redact) for item in value]
    if not isinstance(value, dict) or head not in value:
        return value
    return dict(value, **{head: _apply(value[head], rest, redact)})


def read_map(path):
    """The map of ``path`` (``MAP_FILE``), or ``(None, reason)`` when it is missing or cannot be
    read: ``(data, '')`` otherwise. A link is not followed."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None, 'missing'
    except OSError as exc:
        return None, f'not readable: {exc.strerror or exc}'
    try:
        with os.fdopen(fd, 'rb') as fh:
            data = json.loads(fh.read().decode('utf-8'))
    except (OSError, ValueError) as exc:
        return None, f'not valid: {exc}'
    if not isinstance(data, dict):
        return None, 'not valid: not an object'
    return data, ''


def _home(user):
    try:
        return pwd.getpwnam(user).pw_dir
    except (KeyError, TypeError):
        return None


def runtime(cfg, state, log=None, uid=None):
    """The redactor of the dispatcher (#583): the map of ``state`` (``MAP_FILE``), with the
    runtime values prevailing for its ``state_dir`` (``state``, as given and resolved) and its
    key_dir (``$DEVLOOP_APP_KEY_DIR``, else ``apps.key_dir`` of ``cfg``), and its own user and
    home, the agent user's (``[agent_user] name``) and that user's home filling what the map
    lacks. The owner and the name of ``repo`` of ``cfg`` are kept as the trusted users are
    (#939). ``log`` takes a line about a map missing or not valid."""
    data, why = read_map(Path(state) / MAP_FILE)
    if data is None:
        data = {}
        if log is not None:
            log(f'redaction: {MAP_FILE} in state_dir {why}: only the runtime values of the '
                'dispatcher are replaced in the published texts (ops/host/setup-devloop.sh '
                'writes it)')
    paths = dict(data['paths']) if isinstance(data.get('paths'), dict) else {}
    users = dict(data['users']) if isinstance(data.get('users'), dict) else {}
    names = dict(data['names']) if isinstance(data.get('names'), dict) else {}
    # The runtime values prevail over the map's, as given and resolved (a link on the way).
    key_dir = os.environ.get('DEVLOOP_APP_KEY_DIR') or getattr(cfg, 'app_key_dir', '') or ''
    pairs = []
    for name, value in (('STATE_DIR', state), ('DEVLOOP_KEY_DIR', key_dir)):
        if value:
            path = Path(os.path.abspath(Path(value).expanduser()))
            pairs += [(name, str(path)), (name, str(path.resolve()))]
            paths.pop(name, None)
    try:
        me = pwd.getpwuid(os.getuid() if uid is None else uid)
    except KeyError:
        me = None
    if me is not None:
        users.setdefault('DEVLOOP_USER', me.pw_name)
        paths.setdefault('DEVLOOP_HOME', me.pw_dir)
    agent = getattr(getattr(cfg, 'agent_user', None), 'name', '') or ''
    if agent:
        users.setdefault('AGENT_USER', agent)
        if _home(agent):
            paths.setdefault('AGENT_HOME', _home(agent))
    roles = {app.slug: actor for actor, app in (getattr(cfg, 'apps', None) or {}).items()}
    # The owner and the name of the managed repository are not details of the host (#939),
    # even when a user or a name of the installation equals them (``PROJECT=foo``: the user
    # ``devloop-foo`` of the repository ``devloop-foo``).
    repo = getattr(cfg, 'repo', '')
    return Redactor(pairs + list(paths.items()), users.items(), roles,
                    keep=(*getattr(cfg, 'trusted_users', ()),
                          *getattr(cfg, 'operator_mentions', ()),
                          *(repo.split('/') if isinstance(repo, str) else ())),
                    prefix=data.get('app_prefix', ''),
                    names=names.items())


# The client that redacts ------------------------------------------------------
# The writes of the ports, with the arguments that carry text: what reaches GitHub.
WRITES = {'comment': ('body',), 'alert': ('body',), 'edit_comment': ('body',),
          'submit_review': ('body',), 'create_pr': ('title', 'body'),
          'edit_pr_title': ('title',), 'edit_issue_body': ('body',),
          'edit_pr_body': ('body',)}


class RedactingClient:
    """``client`` with the text of its writes (``WRITES``) passed through ``redactor`` before
    they reach it: before the outbox, which records and reconciles the very body published.
    Everything else reaches ``client`` as it is, attributes set included."""

    def __init__(self, client, redactor):
        object.__setattr__(self, '_client', client)
        object.__setattr__(self, '_redactor', redactor)

    def __getattr__(self, name):
        attr = getattr(self._client, name)
        if name not in WRITES or not callable(attr):
            return attr
        fields = WRITES[name]

        def write(*args, **kwargs):
            kwargs = {k: (self._redactor.redact(v) if k in fields else v)
                      for k, v in kwargs.items()}
            # ``comment(number, body)``, ``edit_comment(comment_id, body)``, ...: the body is
            # the second positional argument when it is given so.
            if 'body' in fields and len(args) >= 2:
                args = (args[0], self._redactor.redact(args[1]), *args[2:])
            return attr(*args, **kwargs)
        return write

    def __setattr__(self, name, value):
        setattr(self._client, name, value)  # ``time_left``, set by ``devloop watch``


# The check of the role scripts ------------------------------------------------
def host_details(text):
    """The host's details still in ``text``: each absolute path under ``HOST_PREFIXES`` and
    each name of a key file, once, in order. Empty when there is none."""
    found = []
    for match in [*_HOST_PATH.finditer(text or ''), *_ANY_KEY_FILE.finditer(text or '')]:
        if match.group(0) not in found:
            found.append(match.group(0))
    return found


# The options of ``gh`` that carry what a command publishes, as ``gh`` reads them: a text
# (``text``), a file whose content is the text, ``-`` for standard input (``file``), or a field
# of ``gh api`` (``field``: ``key=value``, whose value is read from a file with ``key=@file``
# and from standard input with ``key=@-``). The long forms take their value after ``=`` too,
# the short ones attached (``-bTEXT``).
_API_OPTIONS = {'--field': 'field', '-F': 'field', '--raw-field': 'text', '-f': 'text',
                '--input': 'file'}
_OTHER_OPTIONS = {'--body': 'text', '-b': 'text', '--title': 'text', '-t': 'text',
                  '--body-file': 'file', '-F': 'file', '--input': 'file'}


def _bodies(command, stdin):
    """The texts ``command`` (a ``gh`` command line) publishes (``_API_OPTIONS`` for ``gh
    api``, ``_OTHER_OPTIONS`` otherwise): the texts, titles and fields as given, the content of
    the files they name, and standard input (``stdin``, a callable returning it) where they read
    it."""
    api = len(command) > 1 and Path(command[0]).name == 'gh' and command[1] == 'api'
    options = _API_OPTIONS if api else _OTHER_OPTIONS
    found = []  # (kind, value)
    i = 0
    while i < len(command):
        arg = command[i]
        if arg in options:
            if i + 1 < len(command):
                found.append((options[arg], command[i + 1]))
            i += 2
            continue
        if arg.startswith('--') and '=' in arg and arg.split('=', 1)[0] in options:
            opt, value = arg.split('=', 1)
            found.append((options[opt], value))
        elif not arg.startswith('--') and len(arg) > 2 and arg[:2] in options:
            found.append((options[arg[:2]], arg[2:]))
        i += 1
    out = []
    for kind, value in found:
        if kind == 'field':
            key, sep, rest = value.partition('=')
            if not (sep and rest.startswith('@')):
                out.append(value)
                continue
            kind, value = 'file', rest[1:]
        if kind == 'text':
            out.append(value)
        elif value == '-':
            out.append(stdin())
        else:
            try:
                out.append(Path(value).read_text(encoding='utf-8', errors='replace'))
            except OSError:
                continue  # gh says it: nothing published
    return out


def allow_option(argv):
    """``(allow, argv)``: whether the options of ``argv``, before ``--``, hold
    ``ALLOW_OPTION``, and ``argv`` without it."""
    split = argv.index('--') if '--' in argv else len(argv)
    options = argv[:split]
    return ALLOW_OPTION in options, [a for a in options if a != ALLOW_OPTION] + argv[split:]


def publication_check(script, command, allow, stdin=None, err=None, log=None):
    """The last check of a role script (#583) before ``command`` runs: ``SystemExit`` when a
    text it publishes still holds a detail of the host (``host_details``), unless ``allow``
    (``ALLOW_OPTION``), whose use is written on ``err`` (default: standard error) and in the
    system log (``log``, default ``syslog``), with the command and what was found. Returns the
    text read from standard input, when the command reads its body there, to pass on to it;
    otherwise None."""
    read = {}

    def from_stdin():
        if 'text' not in read:
            read['text'] = (stdin or sys.stdin.read)()
        return read['text']
    found = []
    for text in _bodies(command, from_stdin):
        found += [d for d in host_details(text) if d not in found]
    if found and not allow:
        raise SystemExit(f'{script}: the text to publish still holds details of the host '
                         f'({len(found)}: absolute paths or key files): put the names of the '
                         'parameters in their place ($STATE_DIR, $DEVLOOP_KEY_DIR, '
                         '$AGENT_HOME, ...; AGENTS.md, "Dettagli dell\'host nei testi '
                         f'pubblici"), or pass {ALLOW_OPTION} to publish it anyway (logged)')
    if found:
        line = (f'{script}: {ALLOW_OPTION}: published with {len(found)} details of the host, '
                f'command {Path(command[0]).name} {" ".join(command[1:3])}')
        (err or sys.stderr).write(line + '\n')
        (log or _syslog)(line)
    return read.get('text')


def _syslog(line):
    try:
        import syslog
        syslog.openlog('devloop-publication', syslog.LOG_PID, syslog.LOG_AUTH)
        syslog.syslog(syslog.LOG_WARNING, line)
    except (ImportError, OSError):
        pass
