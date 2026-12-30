"""GitHub App identities: one app per agent, one for the dispatcher and an optional one for merges.

Each actor (``dispatcher``, ``merger`` or an agent key) may have a GitHub App. Its installation tokens are
minted per action with only the permissions that action needs, so a reviewer never holds a
token that can push. An actor without an app falls back to the ambient ``gh`` login, as before.

The supervisor's role app (``supervisor``, ADR 0005, P5-4) is only a login for devloop: its key
stays with the supervisor's system user, devloop never mints its tokens, and the supervisor gets
them with ``scripts/supervisor-token.py``.

The implementer's role app (``implementer``, ADR 0005, P5-3) is devloop's: every agent key that
declares it (``app = "implementer"``, only ``<kind>-implementer`` keys) commits, pushes, opens
PRs and writes the records of fixes and syncs with it. The dispatcher maps each agent key to
the app it declares (``Config.app_of``) before asking for a client here.

Tokens stay in this process: they reach ``gh`` and ``git`` through the environment of a single
command and are never given to the agent CLIs. With a ``redactor`` (#583, ``redact.Redactor``),
the text of every write of a client passes through it before the outbox and GitHub: the names of
the parameters in place of the host's paths and users. Only the standard library and the ``openssl``
binary are used (RS256 is not in the standard library).
"""

import base64
import calendar
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import weakref
from pathlib import Path

from .apilimit import AMBIENT
from .github import GitHub, GitHubError
from .ports import Backend
from .redact import RedactingClient

API = 'https://api.github.com'
DISPATCHER = 'dispatcher'
# The app that only merges (#201): never used for comments, labels or pushes, and not an agent.
MERGER = 'merger'
# The supervisor's role app (#408): its commands and labels count as the supervisor's with
# ``[roles.supervisor]`` as a table. devloop reads no key of it and never writes with it.
SUPERVISOR = 'supervisor'
# The implementer's role app (#407): commits, pushes, PRs and the records of fixes and syncs of
# every agent that declares it (``app = "implementer"``), whichever does the work.
IMPLEMENTER = 'implementer'
# The coordinator's role app (#528): its commands count, within the closed perimeter of the
# coordinator, only with ``[roles.coordinator]``. devloop reads no key of it and never writes
# with it.
COORDINATOR = 'coordinator'
# The app of the control plane (ADR 0013, point 2, #937): one app for every project, outside
# devloop, which a table ``[apps.control-plane]`` of the overlay of each project declares, off by
# default. devloop reads no key of it and never writes with it: its issues, PRs and comments are
# a trusted provenance for ``devloop watch``, never a request of the operator, and none of its
# commands counts. Its tokens come from ``scripts/control-plane-token.py``.
CONTROL_PLANE = 'control-plane'
# The apps devloop never acts with: their keys are with the users of their roles.
FOREIGN_APPS = (SUPERVISOR, COORDINATOR, CONTROL_PLANE)

# Permissions of the token minted for each kind of action (metadata: read is always implied).
IMPLEMENT = {'contents': 'write', 'pull_requests': 'write'}
REVIEW = {'contents': 'read', 'pull_requests': 'write'}
PR_COMMENT = {'pull_requests': 'write'}
ISSUE_COMMENT = {'issues': 'write'}
MERGE = {'contents': 'write', 'pull_requests': 'write'}  # only the merger's token (#201)
RERUN = {'actions': 'write'}  # only the dispatcher's, to re-run failed CI jobs (#200)
# Only the dispatcher's, to clone and fetch the managed repository, private too (#716).
FETCH = {'contents': 'read'}


def repo_url(repo):
    """The HTTPS URL of the GitHub repository ``repo`` (``owner/name``): the one devloop pushes
    to, fetches and clones from with an app token."""
    return f'https://github.com/{repo}.git'

_REFRESH_MARGIN = 300  # seconds of validity a cached token must still have
STEP_TIMEOUT = 30  # seconds, for each step of a token's mint (signature, HTTP request)


def step_timeout(time_left):
    """Seconds one step of a token's mint may take: ``STEP_TIMEOUT``, or less when ``time_left``
    (a callable returning the seconds left, None: no limit) says so. No step starts once the
    time is spent (#197: ``devloop watch --timeout`` bounds the mint of its token too)."""
    left = time_left() if time_left is not None else None
    if left is None:
        return STEP_TIMEOUT
    if left <= 0:
        raise GitHubError('app token: no time left')
    return min(STEP_TIMEOUT, left)


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def sign_rs256(key_path, data, run=subprocess.run, timeout=STEP_TIMEOUT):
    try:
        done = run(['openssl', 'dgst', '-sha256', '-sign', str(key_path)], input=data,
                   capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitHubError(f'openssl could not sign the app JWT: {exc}') from exc
    if done.returncode != 0:
        raise GitHubError(f'openssl could not sign the app JWT: {done.stderr.decode()[:300]}')
    return done.stdout


def http_json(method, path, auth, body=None, timeout=STEP_TIMEOUT, api=API):
    """``method`` on ``api + path``, its JSON answer. ``timeout`` bounds the whole request: name
    resolution, connection, the response's headers and body, of an error too. ``urlopen``'s own
    timeout applies to each socket operation only, so slow headers and a slow body could add up
    beyond it (#197): the request runs in a worker thread, awaited at most ``timeout`` seconds.
    With ``auth`` None the request carries no credentials."""
    headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
               'User-Agent': 'devloop'}
    if auth is not None:
        headers['Authorization'] = auth
    req = urllib.request.Request(
        api + path, method=method, data=json.dumps(body).encode() if body is not None else None,
        headers=headers)
    outcome = {}

    def fetch():
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                outcome['raw'] = resp.read()
        except urllib.error.HTTPError as exc:
            try:
                outcome['detail'] = exc.read().decode(errors='replace')[:300]
            except Exception:  # an error body that fails to arrive: the status is enough
                outcome['detail'] = ''
            outcome['error'] = exc
        except Exception as exc:  # re-raised by the caller, in its thread
            outcome['error'] = exc

    # A daemon thread: one still blocked after the timeout does not keep the process alive, and
    # its socket timeout ends it soon after.
    worker = threading.Thread(target=fetch, name='devloop-http', daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        raise GitHubError(f'{method} {path}: timed out after {timeout}s')
    exc = outcome.get('error')
    if isinstance(exc, urllib.error.HTTPError):
        raise GitHubError(f'{method} {path}: HTTP {exc.code}: {outcome["detail"]}') from exc
    if isinstance(exc, (urllib.error.URLError, OSError)):
        raise GitHubError(f'{method} {path}: {exc}') from exc
    if exc is not None:
        raise exc
    raw = outcome['raw']
    return json.loads(raw) if raw else None


def find_key(key_dir, slug):
    """The newest private key GitHub generated for ``slug`` (``<slug>.<date>.private-key.pem``).

    The key must not be readable by group or others."""
    keys = sorted(Path(key_dir).expanduser().glob(f'{slug}.*.private-key.pem'))
    if not keys:
        raise FileNotFoundError(f'no private key for {slug} in {key_dir}')
    key = keys[-1]
    if key.stat().st_mode & 0o077:
        raise PermissionError(f'{key} is readable by group or others (chmod 600)')
    return key


def used(cfg, actor):
    """Whether devloop acts with the app of ``[apps.<actor>]`` of ``cfg``: never the
    supervisor's (#408), the coordinator's (#528) nor the control plane's (#937); the
    implementer's (#407) only when an agent declares it."""
    if actor in FOREIGN_APPS:
        return False
    return actor != IMPLEMENTER or any(cfg.app_of(key) == IMPLEMENTER for key in cfg.agents)


def app_login(slug):
    """The bot login of the app ``slug``."""
    return f'{slug}[bot]'


class AppAuth:
    """One GitHub App installed on the repository."""

    def __init__(self, app_id, slug, key_path, repo, *, http=http_json, sign=sign_rs256,
                 clock=time.time):
        self.app_id = app_id
        self.slug = slug
        self.key_path = key_path
        self.repo = repo
        self._http = http
        self._sign = sign
        self._clock = clock
        self._installation = None
        self._user_id = None
        self._tokens = {}
        # Parallel actions (#176) ask for tokens from several threads: one mint per need.
        self._lock = threading.RLock()

    @property
    def login(self):
        return app_login(self.slug)

    def jwt(self, time_left=None):
        now = int(self._clock())
        head = _b64(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode())
        claims = _b64(json.dumps({'iat': now - 60, 'exp': now + 540, 'iss': str(self.app_id)}).encode())
        signing_input = f'{head}.{claims}'
        signature = self._sign(self.key_path, signing_input.encode(),
                               timeout=step_timeout(time_left))
        return f'{signing_input}.{_b64(signature)}'

    def installation_id(self, time_left=None):
        with self._lock:
            if self._installation is None:
                auth = f'Bearer {self.jwt(time_left)}'
                found = self._http('GET', f'/repos/{self.repo}/installation', auth,
                                   timeout=step_timeout(time_left))
                if found['app_id'] != self.app_id:
                    raise GitHubError(f'installation {found["id"]} belongs to app '
                                      f'{found["app_id"]}, not {self.app_id}')
                self._installation = found['id']
            return self._installation

    def token(self, permissions=None, time_left=None):
        """An installation token for this repository only, limited to ``permissions`` (all the
        installation's permissions when None). Reused while it has a few minutes left.
        ``time_left`` (see ``step_timeout``) bounds each step of a new mint."""
        with self._lock:
            return self._token(permissions, time_left)

    def _token(self, permissions, time_left):
        key = tuple(sorted((permissions or {}).items()))
        cached = self._tokens.get(key)
        if cached and cached[1] - self._clock() > _REFRESH_MARGIN:
            return cached[0]
        body = {'repositories': [self.repo.split('/', 1)[1]]}
        if permissions:
            body['permissions'] = dict(permissions)
        installation = self.installation_id(time_left)
        auth = f'Bearer {self.jwt(time_left)}'
        minted = self._http('POST', f'/app/installations/{installation}/access_tokens', auth,
                            body, timeout=step_timeout(time_left))
        expires = calendar.timegm(time.strptime(minted['expires_at'], '%Y-%m-%dT%H:%M:%SZ'))
        self._tokens[key] = (minted['token'], expires)
        return minted['token']

    def user_id(self, token):
        """The id of the app's bot user, for its noreply commit address (read with ``token``)."""
        with self._lock:
            if self._user_id is None:
                user = self._http('GET', f'/users/{self.login}', f'token {token}')
                self._user_id = user['id']
            return self._user_id

    def describe(self):
        """What GitHub says about the app and its installation, for ``devloop apps``."""
        app = self._http('GET', '/app', f'Bearer {self.jwt()}')
        if app['slug'] != self.slug:
            raise GitHubError(f'app {self.app_id} is {app["slug"]!r}, configured as {self.slug!r}')
        inst = self._http('GET', f'/app/installations/{self.installation_id()}', f'Bearer {self.jwt()}')
        return {'login': self.login, 'installation': inst['id'],
                'repository_selection': inst['repository_selection'],
                'permissions': inst['permissions']}

    def installation_permissions(self):
        """The id and the permissions of the app's installation on the repository, as GitHub
        grants them (those the owner accepted), read with the app's JWT alone: no installation
        token is minted (#726)."""
        found = self._http('GET', f'/repos/{self.repo}/installation', f'Bearer {self.jwt()}')
        if found['app_id'] != self.app_id:
            raise GitHubError(f'installation {found["id"]} belongs to app {found["app_id"]}, '
                              f'not {self.app_id}')
        return found['id'], dict(found.get('permissions') or {})


# The levels of a permission of a GitHub App, in order.
LEVELS = ('read', 'write', 'admin')
# The permission a role app needs only for a private managed repository (#717): its absence is
# a warning for a public one.
PRIVATE_ONLY = 'contents'


def _rank(level):
    return LEVELS.index(level) + 1 if level in LEVELS else 0


def repo_public(repo, http=http_json):
    """Whether GitHub gives ``repo`` without credentials: an anonymous ``GET /repos/{repo}``.
    False for a private repository, and when GitHub does not answer (as ``repo_public`` of
    ``ops/lib.sh``)."""
    try:
        found = http('GET', f'/repos/{repo}', None)
    except GitHubError:
        return False
    return isinstance(found, dict) and found.get('private') is False


def compare_permissions(manifest, installed, public):
    """``(errors, warnings)`` of the permissions ``installed`` on an installation against those
    of its ``manifest`` (#726): one the manifest asks for and the installation lacks, or has at
    a lower level (not granted, or not accepted by the owner), is an error; one the installation
    has above the manifest, or that the manifest does not ask for, a warning. ``contents``
    (``PRIVATE_ONLY``) missing is only a warning for a ``public`` repository."""
    errors, warnings = [], []
    for name, level in sorted(manifest.items()):
        has = installed.get(name)
        if _rank(has) >= _rank(level):
            continue
        what = (f'{name}={level} of the manifest is {"missing" if has is None else has} on the '
                'installation: not granted, or not accepted by the owner')
        if name == PRIVATE_ONLY and public:
            warnings.append(f'{what}; the repository is public, and the app needs it only for '
                            'a private one (#717)')
        else:
            errors.append(what)
    for name, has in sorted(installed.items()):
        if _rank(has) > _rank(manifest.get(name)):
            warnings.append(f'{name}={has} on the installation is more than the manifest '
                            f'({name}={manifest[name]})' if name in manifest else
                            f'{name}={has} on the installation is not in the manifest')
    return errors, warnings


def manifest_shown(manifest_path):
    """The path of a manifest of the role apps as ``--check`` writes it: relative to the clone
    of devloop it is in (``ops/github/apps/<role>.json``, or ``ops/github/control-plane.json``
    for the app of the control plane, #937), never a path of the host."""
    path = Path(manifest_path)
    try:
        return path.resolve().relative_to(Path(__file__).resolve().parent.parent).as_posix()
    except ValueError:
        return f'ops/github/apps/{path.name}'


def check_role_app(role, app, manifest_path, out=None, public=None):
    """``--check`` of the scripts of the role apps' tokens (#726): the permissions of the
    installation of ``app`` on its repository against those of ``manifest_path``
    (``ops/github/apps/<role>.json``), written on ``out`` (standard output by default). The
    installation is read with the app's JWT: no installation token is minted, none printed, no
    command run. 0 without errors, 1 otherwise; warnings do not count."""
    out = out if out is not None else sys.stdout
    public = public or repo_public
    manifest = json.loads(Path(manifest_path).read_text(encoding='utf-8'))['default_permissions']
    try:
        installation, installed = app.installation_permissions()
    except GitHubError as exc:
        out.write(f'{role}: error: the installation of {app.login} on {app.repo}: {exc}\n')
        return 1

    def show(perms):
        return ', '.join(f'{k}={v}' for k, v in sorted(perms.items())) or 'none'
    out.write(f'{role}: {app.login}, installation {installation} on {app.repo}: '
              f'{show(installed)}\n')
    out.write(f'{role}: manifest {manifest_shown(manifest_path)}: {show(manifest)}\n')
    lacking = _rank(installed.get(PRIVATE_ONLY)) < _rank(manifest.get(PRIVATE_ONLY))
    errors, warnings = compare_permissions(
        manifest, installed, lacking and public(app.repo, app._http))
    for line in errors:
        out.write(f'{role}: error: {line}\n')
    for line in warnings:
        out.write(f'{role}: warning: {line}\n')
    if not errors:
        out.write(f'{role}: the installation has the permissions the role needs\n')
    return 1 if errors else 0


class Identities:
    """Who acts on GitHub for each actor, with an app or with the ambient ``gh`` login."""

    def __init__(self, repo, apps, run=subprocess.run, tmp_dir=None, log=None, limits=None):
        self.repo = repo
        self.apps = dict(apps)
        self._run = run
        # The temporary directory of every client's `gh` (``GitHub.tmp_dir``, #545).
        self.tmp_dir = tmp_dir
        # Where every client records the repetitions of its reads (``GitHub.log``, #1081).
        self.log = log
        # The waits on the limit of the GitHub API of the project (``apilimit.Limits``, #1159):
        # each client gets the one of its identity, the slug of its app or the ambient login.
        self.limits = limits
        self._ambient = GitHub(repo, run=run, tmp_dir=tmp_dir, log=log,
                               limit=limits.of(AMBIENT) if limits is not None else None)
        self._lock_fd = None
        self._repo_lock_fd = None
        # The app clients already handed out (``build`` creates the dispatcher's and the
        # merger's before the lock is taken): ``hold`` gives them the lock too (#385, R4-1).
        self._clients = weakref.WeakSet()

    @classmethod
    def from_config(cls, cfg, run=subprocess.run, tmp_dir=None, log=None, limits=None):
        key_dir = os.environ.get('DEVLOOP_APP_KEY_DIR') or cfg.app_key_dir
        # Not the supervisor's app (#408): devloop never acts as the supervisor, and its key is
        # with the supervisor's system user, not in devloop's key_dir. Nor the implementer's
        # (#407) while no agent declares it: until the migration of the keys nothing signs with
        # it.
        apps = {actor: AppAuth(app.app_id, app.slug, find_key(key_dir, app.slug), cfg.repo)
                for actor, app in cfg.apps.items() if used(cfg, actor)}
        return cls(cfg.repo, apps, run=run, tmp_dir=tmp_dir, log=log, limits=limits)

    # The outbox of the publications (#385, ``outbox.Outbox``), set by devloop when
    # ``publication_outbox`` is on: the clients write their comments, native reviews and pull
    # requests through it, and their reviews and pull requests tell an uncertain outcome apart
    # (``GitHub.uncertain_publications``), the clients created before it included.
    _outbox = None
    # The redactor of the published texts (#583, ``redact.runtime``), set by devloop at the
    # start: the writes of every client pass through it, before the outbox.
    redactor = None

    @property
    def outbox(self):
        return self._outbox

    @outbox.setter
    def outbox(self, value):
        self._outbox = value
        for client in (self._ambient, *list(self._clients)):
            client.uncertain_publications = value is not None

    def hold(self, lock_fd, repo_lock_fd=None):
        """The dispatcher lock is held on ``lock_fd``: the `gh` of each write of the clients
        keeps it open while it runs (``GitHub.lock_fd``, #385), the clients created before
        this call included. devloop calls it only with the outbox on (#397). The repository
        lock (ADR 0006, R8), when devloop holds it on ``repo_lock_fd``, is kept open the same
        way (``GitHub.repo_lock_fd``)."""
        self._lock_fd = lock_fd
        self._repo_lock_fd = repo_lock_fd
        for client in (self._ambient, *list(self._clients)):
            client.lock_fd = lock_fd
            client.repo_lock_fd = repo_lock_fd

    def github(self, actor, permissions=None) -> Backend:
        """The client ``actor`` acts with: the ports, on GitHub, holding only ``permissions``;
        with an outbox, its ``comment``, ``edit_comment``, ``submit_review`` and ``create_pr``
        pass through it (#385). With a ``redactor`` (#583), the text of those writes passes
        through it first: the outbox records and reconciles the very body published."""
        client = self.direct(actor, permissions)
        if self.outbox is not None:
            client = self.outbox.client(client, actor, permissions)
        if self.redactor is not None:
            client = RedactingClient(client, self.redactor)
        return client

    def direct(self, actor, permissions=None) -> Backend:
        """The client of ``actor`` as ``github`` returns it, without the outbox."""
        app = self.apps.get(actor)
        if app is None:
            return self._ambient
        # The client's ``time_left`` (set by ``devloop watch``) bounds the mint of its token too.
        # The installation of each app has its own limit of the API (#1159).
        limit = self.limits.of(app.slug) if self.limits is not None else None
        client = GitHub(self.repo, run=self._run,
                        token=lambda: app.token(permissions, time_left=client.time_left),
                        tmp_dir=self.tmp_dir, log=self.log, limit=limit)
        client.lock_fd = self._lock_fd
        client.repo_lock_fd = self._repo_lock_fd
        client.uncertain_publications = self._outbox is not None
        self._clients.add(client)
        return client

    def login(self, actor):
        """The app's bot login, or None when the actor uses the ambient login."""
        app = self.apps.get(actor)
        return app.login if app else None

    def agent_logins(self):
        return {app.login for actor, app in self.apps.items()
                if actor not in (DISPATCHER, MERGER, *FOREIGN_APPS)}

    def merger(self) -> Backend:
        """The client merges run with (#201): the ``merger`` app, with a token limited to
        ``MERGE`` and minted when the merge runs, or the ambient ``gh`` login without it."""
        return self.github(MERGER, MERGE)

    def git_auth(self, actor, permissions):
        """Commit identity and push credentials for ``actor``, or None for the ambient ones."""
        app = self.apps.get(actor)
        if app is None:
            return None
        token = app.token(permissions)
        return {'name': app.login, 'email': f'{app.user_id(token)}+{app.login}@users.noreply.github.com',
                'url': repo_url(self.repo), 'token': token}

    def fetch_auth(self):
        """The credentials of the fetches of the managed repository (#716, ``Workspace``):
        ``{url, token}`` with a token of the dispatcher's app limited to ``FETCH``
        (``contents=read``), minted, or reused, at each call; None without the dispatcher's app,
        for the ambient ones."""
        app = self.apps.get(DISPATCHER)
        if app is None:
            return None
        return {'url': repo_url(self.repo), 'token': app.token(FETCH)}
