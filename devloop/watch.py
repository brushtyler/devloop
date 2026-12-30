"""``devloop watch`` (#173): wakes the agent that supervises devloop when GitHub changes.

Every ``interval`` seconds a round reads the open PRs and issues and the comments written since
the previous round, compares them with the state of the latest successful round, and turns what
changed into lines ``HH:MM <type> #N <detail>`` (UTC):

- labels added and removed, on issues and PRs;
- a new head of a PR, and its CI turning ``pass`` or ``fail`` (``GitHub.checks``, as the
  dispatcher reads it), never ``pass`` while a workflow run of the head, a re-run included, is
  queued or running (#615);
- reviews with a verdict: devloop's from the valid ``review`` record in the conversation, written
  by the identity that may write it, or in the body of the native review of an agent with its
  own app (#325), reported with its verdict and round; a trusted user's native ``APPROVED`` or
  ``CHANGES_REQUESTED``;
- comments of trusted users and of devloop's apps, those a trusted user wrote in person marked
  ``operator comment``, or ``operator reply`` (#676) when the first line after the attribution
  header is a ``/devloop`` command or the issue or PR has ``agent:needs-operator`` (at the
  previous read or now; read from GitHub for one outside the open listings, closed or beyond
  their limit): the roles' wake-up wakes on a reply, not on every note; ledger records
  (#133) are left out. By author, never by text (#682): a comment of the supervisor's role app
  is a ``supervisor comment`` (only with ``[roles.supervisor]`` as a table; the ``coordinator
  comment`` left with the coordinator role, ADR 0013, step 5, #963), one of the app of the
  control plane (#937, with ``[apps.control-plane]``) a
  ``control-plane comment``, and the archive of a day of the daily summary, its ``report``
  record written by the dispatcher's identity, is a ``report``: the roles' wake-up skips its
  own comments and the routine ones;
- issues and PRs opened, closed or merged;
- an orphan prerequisite (#671): an issue with ``agent:ready`` blocked ("blocked by", as the
  dispatcher trusts it) by an open issue of the repository that has neither ``agent:ready`` nor
  ``agent:working``, nor an open PR (on its devloop branch, or on any branch that GitHub links to
  it), once per pair of issues while it stays so (``Watcher._orphans``). The baseline reads no dependency: the first
  round after it reports the orphans already there.

Trust follows AGENTS.md. An issue or PR counts if its author is in ``trusted_users`` or is one of
devloop's apps. Anyone else's produces only ``new <type> #N by an untrusted author (ignored)``
and nothing after it, except an issue that the dispatcher admits (#623): its latest
``agent:ready``, still there or replaced since, comes from one of the dispatcher's admitters for
its author (``Trust.ready_admitters``), a trusted user's always. While so its labels, closure and trusted comments are reported, never its title. The
coordinator's app, trusted for its issues, PRs and comments with ``[roles.coordinator]`` (#648),
left with the coordinator role (ADR 0013, step 5, #963): it is an author like any other. With
``[apps.control-plane]`` the app of the control plane (ADR 0013, point 2, #937) is trusted for
its issues, PRs and comments, and writes no record of devloop's: a provenance only, its issues admit only
with a trusted user's ``agent:ready``, as the dispatcher reads them, and none of its commands
counts there. Labels, heads, CI and closures of trusted objects are
reported whoever changed them; comments and reviews only when their author is trusted or one of
devloop's apps. A trusted comment on an
issue or PR outside the open listings (closed before the baseline) is reported too: its author
is read once; on an external issue the latest ``agent:ready`` is read again in each round
with a new trusted comment on it, since the admission can change while the issue stays closed.
The state records the trusted authors (``Trust.authors``): when they change (the app of the
control plane added with ``[apps.control-plane]``, or a state of a version that did not record
them), the
types and authors read for the issues and PRs outside the open listings are forgotten and read
again, and an open issue or PR whose author has become trusted is reported as ``<type> #N author
now trusted`` with its labels and title, its reviews as new.

Rounds compare states, so a change undone between two reads (a label added and removed) is not
seen. Comments and reviews have persistent ids: each one still there is seen.

Two modes. ``until_change`` (default) ends at the first round with news, printing its lines:
exit 0; with a ``timeout`` it exits with ``NOTHING_NEW`` once that many seconds passed since the
start (monotonic clock, failed rounds included) without news. Each ``gh`` call gets at most the
time left, and a round that ends after the timeout is dropped unsaved. ``exec`` keeps running
and, after each round with news, runs a command (``shlex.split``, no shell) with the lines on
its stdin, waiting for it to end: one at a time. The state is saved, atomically, before the
lines are printed or delivered, so a line is never repeated but an interruption in between
loses it.

Three consecutive failed rounds give one ``ERROR_LINE``, which counts as news; the state of the
latest successful round stays, and a successful round resets the count. Each failed round is
reported on stderr with the class of its error (``failure_class``), never with ``gh``'s output.
A round stopped by a limit of the GitHub API (#1159, ``github.GitHubRateLimited``, the wait of
``apilimit``) is not a failed round: ``LIMITED``, the state stays, and the next round starts at
the end of that wait. A round stopped in the middle of a paginated read leaves its checkpoint
(``apipages``, #1161, #1218): the next round asks the same reads, the comments since the
``since`` of the state of the latest complete round, so they start from the page that was
missing (#1219); a baseline stopped so keeps its ``since`` for the next attempt, of the same
process or of a new one (``BASELINE_SUFFIX``, next to the state file), for at most
``apipages.MAX_AGE``. The checkpoints are about the results of the reads:
the state, and so the delivery of the lines, moves only with a complete round.
"""

import json
import math
import re
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .apipages import MAX_AGE as PAGES_MAX_AGE
from .apps import (CONTROL_PLANE, COORDINATOR, DISPATCHER, IMPLEMENTER, MERGER, SUPERVISOR,
                   AppAuth, Identities, app_login, used)
from .dispatch_actions import ready_approval
from .dispatcher import label_admitters
from .github import GitHubError, GitHubNotFound, GitHubRateLimited, author_login
from .ledger import TITLES as ledger_titles
from .ledger import parse_branch
from .markdown import read_marker
from .config import Labels
from .planning import label_names
from .supervision import command_line

STATE_VERSION = 3
# In the state's ``closed``: an issue of an untrusted author, whose admission is read again.
EXTERNAL = 'external'
STATE_FILE = 'watch-state.json'
# Next to the state file, the ``since`` of a baseline that did not complete (#1219), so that the
# next attempt, of the same process or of a new one, asks the same read of the comments.
BASELINE_SUFFIX = '.baseline'
NOTHING_NEW = 3  # exit code of --until-change at --timeout
EXPIRED = object()  # a round that ended after the timeout
# A round stopped by the limit of the GitHub API (#1159): not a failed round, and the next one
# waits for the end of its wait (``Watcher.limited``).
LIMITED = object()
ERROR_ROUNDS = 3
ERROR_LINE = 'watch error: 3 consecutive rounds could not read GitHub, the last valid state is kept'
VERDICTS = ('APPROVED', 'CHANGES_REQUESTED')
# The titles of the ledger records in every language of the dispatcher's texts (#631): a record
# written before a change of ``language`` is still left out.
LEDGER_TITLES = ledger_titles
# Comments are read from this long before the previous round, against clock skew; their ids keep
# them from being reported twice.
COMMENT_MARGIN = timedelta(minutes=5)
MAX_COMMENT_IDS = 2000
MAX_CLOSED = 500
TITLE_LEN = 70
TEXT_LEN = 110
# The class of a failed read, from the message of its GitHubError (``gh``'s stderr, or the HTTP
# error of the app token), first match wins. Only the class is printed: no token, path or text.
FAILURE_CLASSES = (
    ('rate limit', re.compile(r'rate limit|HTTP 429', re.I)),
    ('authentication', re.compile(r'HTTP 401|bad credentials|requires authentication|'
                                  r'gh auth login|not logged in|authentication|'
                                  r'could not sign the app JWT', re.I)),
    ('permission', re.compile(r'HTTP 403|not accessible by integration', re.I)),
    ('not found', re.compile(r'HTTP 404|HTTP 410|could not resolve to an? ', re.I)),
    ('server error', re.compile(r'HTTP 5\d\d', re.I)),
    ('network', re.compile(r'timed out|error connecting|could not resolve host|no such host|'
                           r'connection (?:refused|reset)|dial tcp|tls handshake|'
                           r'urlopen error', re.I)),
    ('gh unavailable', re.compile(r'gh could not start', re.I)),
    # A `--json` field the installed `gh` does not know (#211).
    ('cli_version', re.compile(r'Unknown JSON field', re.I)),
)


def failure_class(exc):
    """What kind of failure ``exc`` is, for the ``round failed`` line: ``rate limit``,
    ``authentication``, ``permission``, ``not found``, ``server error``, ``network``,
    ``gh unavailable`` or ``cli_version`` for a GitHub error it recognises, else the name of its
    type."""
    if isinstance(exc, GitHubNotFound):
        return 'not found'
    if isinstance(exc, GitHubError):
        text = str(exc)
        for name, pattern in FAILURE_CLASSES:
            if pattern.search(text):
                return name
    return type(exc).__name__


class Trust:
    """Who counts for the watcher: ``users`` (``trusted_users``) and ``writers``, the app login
    of each actor that has one (agents and the dispatcher). The ``merger`` app (#201) only
    merges: it is never a writer, so its comments and records are not trusted. ``apps``, the
    logins whose issues, PRs and comments are trusted as devloop's: the writers' and the
    ``control_plane``'s (#937), the login of ``[apps.control-plane]``, a trusted provenance
    only, which is never a writer nor one of ``devloop``. The coordinator's (#648) left with the
    coordinator role (ADR 0013, step 5, #963).

    Who admits an issue as the dispatcher does (#623, ``ready_admitters``): ``supervisor``, the
    login of its identity (None without one), and ``devloop``, the logins of devloop's apps
    whose issues count as devloop's (``Dispatcher._devloop_logins``). They decide only which
    issues of authors outside the trusted ones are followed."""

    def __init__(self, users, writers, ready_label, *, supervisor=None, devloop=(),
                 operator_labels=Labels().operator(),
                 working_label='agent:working', branch_prefix='agent/issue-',
                 supervisor_app=False, control_plane=None):
        self.working_label = working_label
        self.branch_prefix = branch_prefix
        self.users = frozenset(users)
        self.writers = {actor: login for actor, login in dict(writers).items() if actor != MERGER}
        # The app of the control plane (ADR 0013, point 2, #937), with ``[apps.control-plane]``:
        # a trusted provenance, never a writer of devloop's records nor one of devloop's apps
        # (``devloop``), so it admits nothing.
        self.control_plane = control_plane
        self.apps = (frozenset(self.writers.values())
                     | frozenset(login for login in (control_plane,) if login))
        self.ready_label = ready_label
        self.supervisor = supervisor
        self.devloop = frozenset(devloop)
        # The labels that hand an issue or a PR to the operator (#676, ``Labels.operator``): a
        # comment of the operator on one is a reply.
        self.operator_labels = frozenset(operator_labels)
        # The role apps (#682): the login of each role that signs with an app of its own, the
        # supervisor's only with ``supervisor_app`` (``[roles.supervisor]`` as a table: without
        # it the supervisor signs with its agent's app, which the agents' turns share), the
        # control plane's with ``[apps.control-plane]`` (#937). Their comments are reported as
        # ``supervisor comment`` and ``control-plane comment``.
        self.roles = {login: role for role, login in ((SUPERVISOR, supervisor if supervisor_app
                                                        else None),
                                                       (CONTROL_PLANE, control_plane)) if login}

    @classmethod
    def from_config(cls, cfg):
        """The logins of the configured apps, the agents' and the dispatcher's, as the
        dispatcher derives them (``Identities.login``); not the ``merger``'s, which writes
        nothing, nor the supervisor's role app (#408) unless ``[roles.supervisor]`` is the
        supervisor actor that signs with it, nor the implementer's (#407) unless an agent
        declares it, nor the coordinator's (#528), whose role is retired (ADR 0013, step 5).
        Each agent key writes with the app it declares (``Config.app_of``). The identity of the
        supervisor, for ``ready_admitters``, as the dispatcher derives it
        (``Dispatcher._supervisor_login``), and with ``[apps.control-plane]`` the control
        plane's, a trusted author too (#937). Only slugs are needed: no private key is read."""
        identities = Identities(cfg.repo, {actor: AppAuth(app.app_id, app.slug, None, cfg.repo)
                                           for actor, app in cfg.apps.items()
                                           if actor not in (MERGER, COORDINATOR, CONTROL_PLANE)
                                           and (
                                               actor != SUPERVISOR
                                               or cfg.supervisor_actor is not None)
                                           and (actor != IMPLEMENTER or used(cfg, actor))})
        writers = {actor: identities.login(actor) for actor in identities.apps}
        # An agent key writes with the app it declares (#407): an implementer with the role app
        # ``implementer``, a reviewer with its agent's app.
        writers.update({key: identities.login(cfg.app_of(key)) for key in cfg.agents
                        if cfg.app_of(key) in identities.apps})
        if cfg.supervisor_actor is not None:
            supervisor = app_login(cfg.apps[SUPERVISOR].slug)
        else:
            supervisor = identities.login(cfg.app_of(cfg.supervisor)) if cfg.supervisor else None
        devloop = ({identities.login(cfg.app_of(actor)) for actor in (*cfg.agents, DISPATCHER)}
                   | {supervisor}) - {None}
        control_plane = cfg.apps.get(CONTROL_PLANE)
        return cls(cfg.trusted_users, writers, cfg.labels.ready, supervisor=supervisor,
                   devloop=devloop,
                   operator_labels=cfg.labels.operator(), working_label=cfg.labels.working,
                   branch_prefix=cfg.branch_prefix,
                   supervisor_app=cfg.supervisor_actor is not None,
                   control_plane=app_login(control_plane.slug) if control_plane else None)

    def ready_admitters(self, author):
        """The logins whose ``agent:ready`` admits an issue opened by ``author``, as the
        dispatcher reads them (``Dispatcher._admitters``): the trusted users, and the
        supervisor on issues of trusted users or of devloop's apps."""
        return (label_admitters(author, self.users, self.supervisor, self.devloop)
                if self.supervisor else set(self.users))

    def block_admitters(self, author):
        """The logins whose "blocked by" counts on an issue opened by ``author`` (#277, #671),
        as the dispatcher reads them (``Dispatcher._admitters``): the same as
        ``ready_admitters``."""
        return self.ready_admitters(author)

    def trusted(self, login):
        return bool(login) and (login in self.users or login in self.apps)

    @property
    def authors(self):
        """The trusted authors, sorted, as the state records them: what was read with others
        does not hold (#648)."""
        return sorted(self.users | self.apps)

    def wrote(self, login, actor):
        """Whether ``login`` may write records for ``actor``: its app, else a trusted user.
        Nobody writes records for the ``merger``."""
        if actor == MERGER:
            return False
        expected = self.writers.get(actor)
        return login == expected if expected else login in self.users


def clean(text, limit):
    """One line of at most ``limit`` characters, without control characters."""
    text = ''.join(' ' if unicodedata.category(ch).startswith('C') else ch for ch in text or '')
    text = ' '.join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + '…'


def first_line(body):
    """The first line of a comment that is not blank nor part of a quote (the AGENTS.md header
    is one)."""
    for line in (body or '').splitlines():
        line = line.strip()
        if line and not line.startswith('>'):
            return line
    return ''


def _stamp(moment):
    return moment.strftime('%Y-%m-%dT%H:%M:%SZ')


def _visible(entry):
    """Whether an issue or PR of the state is reported: a trusted author, or admitted."""
    return bool(entry.get('trusted') or entry.get('admitted'))


def _label_change(kind, number, old, new):
    added = sorted(set(new) - set(old))
    removed = sorted(set(old) - set(new))
    if not (added or removed):
        return []
    return [f'{kind} #{number} labels '
            + ' '.join([f'+{name}' for name in added] + [f'-{name}' for name in removed])]


def _labels(labels):
    return '[' + ','.join(labels) + ']'


def _review_lines(number, cur, known_reviews):
    """Lines for the native reviews of PR ``cur`` whose id is not among ``known_reviews``."""
    known = {review[0] for review in known_reviews}
    return [f'PR #{number} review by {login}: {verdict} @{cur["head"][:7]}'
            for rid, login, verdict in cur['reviews'] if rid not in known]


def _is_int(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _is_strings(value):
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _is_number(key):
    return isinstance(key, str) and key.isascii() and key.isdigit()


def _valid_entry(kind, entry):
    """Whether ``entry`` is an issue or PR as ``Watcher._read_prs`` and ``_read_issues`` write
    it, down to the types the comparison uses."""
    if not (isinstance(entry, dict) and isinstance(entry.get('trusted'), bool)
            and _is_strings(entry.get('labels'))):
        return False
    if entry['trusted']:
        if not isinstance(entry.get('title'), str):
            return False
        if kind == 'issues':
            return True
        reviews = entry.get('reviews')
        return (isinstance(entry.get('head'), str) and isinstance(entry.get('ci'), str)
                and isinstance(reviews, list)
                and all(isinstance(review, list) and len(review) == 3 and _is_int(review[0])
                        and isinstance(review[1], str) and isinstance(review[2], str)
                        for review in reviews))
    if kind == 'prs':
        return True
    admitted = entry.get('admitted')
    return isinstance(admitted, bool) and isinstance(entry.get('by'),
                                                     str if admitted else (str, type(None)))


def valid_state(state):
    """Whether ``state`` has the structure the watcher writes, down to the types of the items
    the comparison reads: a state that passes cannot make every round fail."""
    if not isinstance(state, dict) or state.get('version') != STATE_VERSION:
        return False
    prs, issues, closed, comments = (state.get(key)
                                     for key in ('prs', 'issues', 'closed', 'comments'))
    if not all(isinstance(part, dict) for part in (prs, issues, closed, comments)):
        return False
    if not all(_is_number(number) for part in (prs, issues, closed) for number in part):
        return False
    if not (all(_valid_entry('prs', entry) for entry in prs.values())
            and all(_valid_entry('issues', entry) for entry in issues.values())
            and all(kind in ('PR', 'issue', EXTERNAL, None) for kind in closed.values())):
        return False
    seen, since = comments.get('seen'), comments.get('since')
    if 'authors' in state and not _is_strings(state['authors']):
        return False
    orphans = state.get('orphans', [])
    if not (isinstance(orphans, list) and all(
            isinstance(pair, list) and len(pair) == 2 and all(_is_int(n) for n in pair)
            for pair in orphans)):
        return False
    if not (_is_int(comments.get('floor')) and isinstance(seen, list)
            and all(_is_int(cid) for cid in seen) and isinstance(since, str)):
        return False
    try:
        datetime.strptime(since, '%Y-%m-%dT%H:%M:%SZ')
    except ValueError:
        return False
    return True


def load_state(path):
    """The saved state, or None when it is missing or unusable (a new baseline replaces it)."""
    try:
        state = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return state if valid_state(state) else None


def load_baseline_since(path):
    """The ``since`` of a baseline that did not complete (``BASELINE_SUFFIX``, #1219), or None
    when it is missing or unusable."""
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        return datetime.strptime(data['since'], '%Y-%m-%dT%H:%M:%SZ').replace(
            tzinfo=timezone.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_state(path, state):
    """Write ``state`` atomically: a temporary file in the same directory, then a rename."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as fh:
            json.dump(state, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


class Watcher:
    """``gh`` reads GitHub (``github.GitHub``). ``exec_argv`` selects the ``exec`` mode; without
    it the watcher runs ``until_change``. ``clock`` is monotonic, ``now`` the UTC wall time of the
    lines and of the comment reads."""

    def __init__(self, gh, trust, state_path, *, interval=60, timeout=None, exec_argv=None,
                 run=subprocess.run, clock=time.monotonic, sleep=time.sleep,
                 now=lambda: datetime.now(timezone.utc), out=None, err=None):
        self.gh = gh
        self.trust = trust
        self.state_path = Path(state_path)
        self.interval = interval
        self.timeout = timeout
        self.exec_argv = exec_argv
        self._run = run
        self._clock = clock
        self._sleep = sleep
        self._now = now
        self._out = out or (lambda line: print(line, flush=True))
        self._err = err or (lambda line: print(line, file=sys.stderr, flush=True))
        self.state = None
        self._deadline = None
        # The seconds of the wait of the limit of the GitHub API that stopped the latest round
        # (#1159), when it returned ``LIMITED``.
        self.limited = 0
        # The time from which the baseline reads the comments, kept while it does not complete
        # (#1219), also in ``baseline_path`` for a new process: the next attempt asks the same
        # read, which resumes from its checkpoint.
        self._baseline_since = None
        self.baseline_path = self.state_path.with_name(self.state_path.name + BASELINE_SUFFIX)

    def time_left(self):
        """Seconds left before the ``timeout`` (None without one). ``github.GitHub`` bounds each
        ``gh`` call with it (``time_left``) and starts none once it is spent."""
        return None if self._deadline is None else self._deadline - self._clock()

    def _expired(self):
        left = self.time_left()
        return left is not None and left <= 0

    # Loop ----------------------------------------------------------------
    def run(self):
        """``until_change``: 0 at the first round with news, ``NOTHING_NEW`` at the timeout.
        ``exec``: runs until interrupted."""
        start = self._clock()
        self._deadline = start + self.timeout if self.timeout else None
        self.state = load_state(self.state_path)
        if self.state is None and self.state_path.exists():
            self._err('devloop watch: the state file is unreadable, a new baseline replaces it')
        failures = 0
        while True:
            lines = self.round()
            if lines is EXPIRED:
                return NOTHING_NEW
            pause = self.interval
            if lines is LIMITED:
                # Not a failed round (#1159): the next one after the wait of the limit.
                pause, lines = max(self.interval, math.ceil(self.limited)), []
            elif lines is None:
                failures += 1
                lines = [ERROR_LINE] if failures == ERROR_ROUNDS else []
            else:
                failures = 0
            if lines:
                stamp = self._now().strftime('%H:%M')
                lines = [f'{stamp} {line}' for line in lines]
                for line in lines:
                    self._out(line)
                if self.exec_argv is None:
                    return 0
                self._deliver(lines)
            elapsed = self._clock() - start
            if self.timeout and elapsed >= self.timeout:
                return NOTHING_NEW
            wait = pause if not self.timeout else min(pause, self.timeout - elapsed)
            self._sleep(max(wait, 0))

    def _deliver(self, lines):
        """Run the ``exec`` command once with ``lines`` on its stdin, waiting for it. A command
        that does not start or fails is reported; its lines are not delivered again."""
        try:
            done = self._run(self.exec_argv, input='\n'.join(lines) + '\n', text=True)
        except OSError as exc:
            self._err(f'devloop watch: the --exec command did not start: '
                      f'{exc.strerror or type(exc).__name__}')
            return
        if done.returncode != 0:
            self._err(f'devloop watch: the --exec command exited with {done.returncode}')

    def round(self, deliver=None):
        """One round: its lines (empty without news), None when it failed, ``EXPIRED`` when
        the timeout passed before it ended, ``LIMITED`` when a limit of the GitHub API stopped
        it (#1159), with the seconds of its wait in ``limited``. The state is saved before the
        lines are returned;
        a failed or expired round changes nothing, so what it read is reported by a later
        run. ``deliver`` (the stream of the events of ``devloop run``, #683), when given, gets
        the lines before the state is saved: an interruption in between repeats them at the
        next round instead of losing them."""
        started = self._now()
        summary = None
        try:
            if self.state is None:
                state, summary = self._baseline(started)
                lines = []
            else:
                lines, state = self._compare(started)
            if self._expired():
                return EXPIRED
            if deliver is not None and lines:
                deliver(lines)
            save_state(self.state_path, state)
        except (GitHubError, OSError, ValueError, KeyError, TypeError) as exc:
            if self._expired():
                return EXPIRED
            if isinstance(exc, GitHubRateLimited):
                # The state of the latest complete round stays: the next one reads again from
                # there, after the wait.
                self.limited = exc.left
                self._err(f'devloop watch: round stopped by the {exc.kind} limit of the GitHub '
                          f'API: next round in {max(self.interval, math.ceil(exc.left))}s')
                return LIMITED
            self._err(f'devloop watch: round failed ({failure_class(exc)})')
            return None
        self.state = state
        if summary:
            self._baseline_done()
            self._out(f'{started:%H:%M} {summary}')
        return lines

    # Reads -----------------------------------------------------------------
    def _read_prs(self):
        prs = {}
        # The issues with an open PR of a trusted author on their devloop branch (#671).
        self._pr_issues = set()
        for raw in self.gh.open_prs():
            trusted = self.trust.trusted((raw.get('author') or {}).get('login'))
            entry = {'trusted': trusted, 'labels': sorted(label_names(raw.get('labels') or []))}
            parsed = parse_branch(self.trust.branch_prefix, raw.get('headRefName') or '')
            if trusted and parsed is not None and not raw.get('isCrossRepository'):
                self._pr_issues.add(parsed[0])
            if trusted:
                head = raw['headRefOid']
                reviews = []
                for r in self.gh.pr_reviews(raw['number']):
                    record = self._native_record(r)
                    if record is not None:
                        reviews.append([r['id'], r['login'], record])
                    elif r.get('login') in self.trust.users and r.get('state') in VERDICTS:
                        reviews.append([r['id'], r['login'], r['state']])
                entry.update(title=clean(raw.get('title'), TITLE_LEN), head=head,
                             ci=self._ci(head), reviews=reviews)
            prs[str(raw['number'])] = entry
        return prs

    def _ci(self, head):
        """The CI of ``head`` as the dispatcher reads it (``GitHub.checks``), except that
        ``pass`` is ``pending`` while a workflow run of the head is queued or running (#615): a
        re-run of failed jobs is queued before its new jobs show among the check runs, and the
        checks of the head read meanwhile may all pass."""
        ci = self.gh.checks(head)[0]
        if ci == 'pass' and any(run.get('status') != 'completed'
                                for run in self.gh.workflow_runs(head)):
            return 'pending'
        return ci

    def _native_record(self, review):
        """``<verdict> round <n>`` of a native review that is the ``review`` record of an agent
        (#325), written by the identity that may write it; None for any other review."""
        record = read_marker(review.get('body') or '', 'review')
        if record is None or record['source'] != 'agent':
            return None
        actor = record.get('reviewer')
        if not (isinstance(actor, str) and self.trust.wrote(review.get('login'), actor)):
            return None
        return f'{record["verdict"]} round {record["round"]}'

    def _read_issues(self, previous):
        issues = {}
        for raw in self.gh.open_issues():
            number = str(raw['number'])
            trusted = self.trust.trusted(author_login(raw.get('author')))
            labels = sorted(label_names(raw.get('labels') or []))
            entry = {'trusted': trusted, 'labels': labels}
            if trusted:
                entry['title'] = clean(raw.get('title'), TITLE_LEN)
            else:
                entry.update(self._admission(number, labels, previous.get(number) or {}))
            issues[number] = entry
        return issues

    def _admission(self, number, labels, previous):
        """Whether an issue of an untrusted author is admitted (``_approved``), whether the
        label is still there or was replaced since (``agent:working``). A new ``agent:ready``
        changes the labels, so the events are read when the issue is first seen and whenever its
        labels differ from the previous read; a label removed and added again between two reads
        is not seen."""
        if 'admitted' in previous and previous.get('labels') == labels:
            return {'admitted': previous['admitted'], 'by': previous.get('by')}
        approved = self._approved(number)
        return {'admitted': bool(approved), 'by': approved[0] if approved else None}

    def _approved(self, number):
        """``(login, at)`` of whoever added the latest ``agent:ready`` of issue ``number`` when
        the dispatcher admits the issue with that label (#623), or None: a trusted user, or
        another of the dispatcher's admitters for the issue's author (``Trust.ready_admitters``).
        The author is read only for a label of the supervisor."""
        events = self.gh.labeled_events(int(number))
        labeled = [(e.get('label'), e.get('by'), e.get('at')) for e in events]
        roles = {self.trust.supervisor} - {None}
        latest = ready_approval(labeled, self.trust.ready_label, self.trust.users | roles)
        if latest is None or latest[0] in self.trust.users:
            return latest
        history = self.gh.issue_history(int(number))
        if latest[0] not in self.trust.ready_admitters(history.get('author')):
            return None
        return latest

    def _orphans(self, issues):
        """The orphan prerequisites (#671), as ``[blocked, blocker]`` pairs: for each visible
        open issue with ``agent:ready``, its trusted open blocks of the repository
        (``Trust.block_admitters``, as the dispatcher counts them) that have neither
        ``agent:ready`` nor ``agent:working``, nor an open PR of a trusted author, on their
        devloop branch or on any branch that GitHub links to them as closing them (``prs`` of
        ``issue_dependencies``). A block outside the open listing, or of another repository, is
        not judged."""
        home = (getattr(self.gh, 'repo', '') or '').lower()
        busy = {self.trust.ready_label, self.trust.working_label}
        found = []
        for number in sorted(issues, key=int):
            entry = issues[number]
            if not _visible(entry) or self.trust.ready_label not in entry['labels']:
                continue
            read = self.gh.issue_dependencies(int(number))
            admitters = self.trust.block_admitters(read.get('author'))
            added_by = {((e.get('repo') or '').lower(), e.get('number')): e.get('by')
                        for e in read.get('added') or []}
            for item in read.get('blocked_by') or []:
                repo, blocker = (item.get('repo') or '').lower(), item.get('number')
                if (item.get('state') != 'OPEN' or repo not in ('', home)
                        or not _is_int(blocker) or str(blocker) not in issues
                        or added_by.get((repo, blocker)) not in admitters):
                    continue
                if set(issues[str(blocker)]['labels']) & busy or blocker in self._pr_issues:
                    continue
                if any(isinstance(pr, dict) and self.trust.trusted(pr.get('author'))
                       for pr in item.get('prs') or ()):
                    continue  # an open PR on any branch, linked to it by GitHub
                pair = [int(number), blocker]
                if pair not in found:
                    found.append(pair)
        return found

    def _orphan_lines(self, old, orphans):
        """One line for each orphan prerequisite not in ``old`` (the pairs of the previous
        round): reported once per pair of issues, while it stays orphan."""
        known = [list(pair) for pair in old]
        return [f'issue #{blocked} orphan prerequisite #{blocker}: open, without '
                f'{self.trust.ready_label}, {self.trust.working_label} or an open PR'
                for blocked, blocker in orphans if [blocked, blocker] not in known]

    def _read_comments(self, since):
        return sorted(self.gh.comments_since(since), key=lambda c: c['id'])

    # Baseline and comparison -----------------------------------------------
    def _baseline(self, started):
        """The state of the first round. Its comments are read from ``COMMENT_MARGIN`` before
        it started or, after an attempt that did not complete (#1219), of this process or of an
        earlier one (``baseline_path``), from the time of that attempt, while younger than the
        checkpoints of the reads (``apipages.MAX_AGE``): the same read, which resumes from its
        checkpoint."""
        since = self._baseline_since or load_baseline_since(self.baseline_path)
        if (since is None or since > started
                or (started - since).total_seconds() > PAGES_MAX_AGE):
            since = started - COMMENT_MARGIN
        if since != self._baseline_since:
            # Before the reads: a new process after a stop in the middle of them asks the same.
            save_state(self.baseline_path, {'since': _stamp(since)})
        self._baseline_since = since
        prs = self._read_prs()
        issues = self._read_issues({})
        comments = self._read_comments(_stamp(since))
        seen = [c['id'] for c in comments]
        state = {'version': STATE_VERSION, 'prs': prs, 'issues': issues, 'closed': {},
                 'authors': self.trust.authors,
                 'comments': {'floor': max(seen, default=0), 'seen': [],
                              'since': _stamp(since)}}
        return state, f'watch baseline: {len(prs)} open PRs, {len(issues)} open issues'

    def _baseline_done(self):
        """The baseline complete, its state saved: the next one starts from its own time. A
        file that cannot be removed is reported; its ``since`` gets too old for a baseline
        after ``apipages.MAX_AGE``."""
        self._baseline_since = None
        try:
            self.baseline_path.unlink(missing_ok=True)
        except OSError as exc:
            self._err(f'devloop watch: the since of the baseline is not removed '
                      f'({failure_class(exc)})')

    def _compare(self, started):
        old = self.state
        prs = self._read_prs()
        issues = self._read_issues(old['issues'])
        comments = self._read_comments(old['comments']['since'])
        # Read with other trusted authors (#648), or by a version that did not record them: the
        # types and authors outside the listings are read again, those of the objects closed in
        # this round included, as the previous round's classification of them does not hold.
        authors = self.trust.authors
        same = old.get('authors') == authors
        closed = dict(old['closed']) if same else {}
        lines = []
        lines += self._pr_lines(old['prs'], prs)
        lines += self._issue_lines(old['issues'], issues)
        lines += self._closed_lines('PR', old['prs'], prs, closed if same else {})
        lines += self._closed_lines('issue', old['issues'], issues, closed if same else {})
        before = old if same else {'prs': {}, 'issues': {}}
        comment_lines, comment_state = self._comment_lines(old['comments'], comments,
                                                           before, prs, issues, closed)
        lines += comment_lines
        orphans = self._orphans(issues)
        lines += self._orphan_lines(old.get('orphans') or [], orphans)
        comment_state['since'] = _stamp(started - COMMENT_MARGIN)
        while len(closed) > MAX_CLOSED:
            closed.pop(min(closed, key=int))
        return lines, {'version': STATE_VERSION, 'prs': prs, 'issues': issues, 'closed': closed,
                       'authors': authors, 'comments': comment_state, 'orphans': orphans}

    def _pr_lines(self, old, new):
        lines = []
        for number, cur in new.items():
            prev = old.get(number)
            if prev is None:
                if not cur['trusted']:
                    lines.append(f'new PR #{number} by an untrusted author (ignored)')
                    continue
                # Opened since the previous round: its reviews are new too.
                lines.append(f'new PR #{number} {_labels(cur["labels"])} {cur["title"]}')
                lines += _review_lines(number, cur, ())
                continue
            if cur['trusted'] and not prev['trusted']:
                # Its author has become trusted (#648): reported as a new one would be.
                lines.append(f'PR #{number} author now trusted {_labels(cur["labels"])} '
                             f'{cur["title"]}')
                lines += _review_lines(number, cur, ())
                continue
            if not (cur['trusted'] and prev['trusted']):
                continue
            lines += _label_change('PR', number, prev['labels'], cur['labels'])
            if cur['head'] != prev.get('head'):
                lines.append(f'PR #{number} new head {cur["head"][:7]}')
            if (cur['ci'] in ('pass', 'fail')
                    and (cur['ci'], cur['head']) != (prev.get('ci'), prev.get('head'))):
                lines.append(f'PR #{number} CI {cur["ci"]} @{cur["head"][:7]}')
            lines += _review_lines(number, cur, prev.get('reviews') or ())
        return lines

    def _issue_lines(self, old, new):
        lines = []
        for number, cur in new.items():
            prev = old.get(number)
            if prev is None:
                if cur['trusted']:
                    lines.append(f'new issue #{number} {_labels(cur["labels"])} {cur["title"]}')
                elif cur.get('admitted'):
                    lines.append(f'new issue #{number} by an untrusted author, admitted with '
                                 f'{self.trust.ready_label} by {cur["by"]} '
                                 f'{_labels(cur["labels"])}')
                else:
                    lines.append(f'new issue #{number} by an untrusted author (ignored)')
                continue
            if not _visible(cur):
                continue
            if cur['trusted'] and not _visible(prev):
                # Its author has become trusted (#648): never reported, nor admitted.
                lines.append(f'issue #{number} author now trusted {_labels(cur["labels"])} '
                             f'{cur["title"]}')
            elif _visible(prev):
                lines += _label_change('issue', number, prev['labels'], cur['labels'])
            else:
                lines.append(f'issue #{number} admitted with {self.trust.ready_label} by '
                             f'{cur["by"]} {_labels(cur["labels"])}')
        return lines

    def _closed_lines(self, kind, old, new, closed):
        """Lines for the visible issues or PRs no longer open. One still open but beyond the
        listing's limit stays in the state as it was, marked ``carried``: its labels are those
        of an older read (``_labels_of``). Only GitHub's answer that the object does
        not exist (deleted, transferred) gives ``no longer open``; a failed read fails the
        round, so the next one asks again."""
        lines = []
        for number, prev in old.items():
            if number in new or not _visible(prev):
                continue
            try:
                if kind == 'PR':
                    outcome = (self.gh.pr_state(int(number)).get('state') or '').lower()
                else:
                    read = self.gh.issue_state(int(number))
                    outcome = (read.get('state') or '').lower()
                    if outcome == 'closed' and read.get('stateReason'):
                        outcome += f' ({read["stateReason"].lower()})'
            except GitHubNotFound:
                outcome = 'no longer open'  # deleted or transferred
            if outcome == 'open':
                new[number] = dict(prev, carried=True)
                continue
            title = f': {prev["title"]}' if prev.get('title') else ''
            lines.append(f'{kind} #{number} {outcome or "no longer open"}{title}')
            # An admitted external issue keeps its admission open to a later agent:ready.
            closed[number] = kind if prev.get('trusted') else EXTERNAL
        return lines

    def _comment_lines(self, previous, comments, old, prs, issues, closed):
        floor = previous['floor']
        seen = set(previous['seen'])
        approvals = {}  # admissions of closed external issues read in this round
        read = {}  # labels of the issues and PRs outside the listings read in this round
        lines = []
        for comment in comments:
            cid = comment['id']
            if cid <= floor or cid in seen:
                continue
            seen.add(cid)
            login = comment.get('login')
            if not self.trust.trusted(login):
                continue
            number = str(comment['number'])
            kind = self._object_kind(number, old, prs, issues, closed, approvals)
            if kind is None:
                continue  # an untrusted author's issue or PR, not admitted
            line = self._comment_line(kind, number, login, comment.get('body') or '',
                                      lambda: self._labels_of(number, old, prs, issues, read))
            if line:
                lines.append(line)
        kept = sorted(seen)
        if len(kept) > MAX_COMMENT_IDS:
            floor = max(floor, kept[-MAX_COMMENT_IDS - 1])
            kept = kept[-MAX_COMMENT_IDS:]
        return lines, {'floor': floor, 'seen': kept}

    def _object_kind(self, number, old, prs, issues, closed, approvals):
        """``PR`` or ``issue`` for a visible issue or PR, None otherwise. For one outside the
        open listings and the state (closed before the baseline, beyond the listing's limit)
        type and author are read once and remembered in ``closed``; the admission of an
        external issue is not, since a later ``agent:ready`` can grant or end it: it is read
        again, once per round (``approvals``)."""
        for kind, current, before in (('PR', prs, old['prs']), ('issue', issues, old['issues'])):
            entry = current.get(number) or before.get(number)
            if entry is not None:
                return kind if _visible(entry) else None
        if number not in closed:
            closed[number] = self._resolve(number)
        kind = closed[number]
        if kind != EXTERNAL:
            return kind
        if number not in approvals:
            approvals[number] = bool(self._approved(number))
        return 'issue' if approvals[number] else None

    def _labels_of(self, number, old, prs, issues, read):
        """The labels of issue or PR ``number`` (#676): those of the open listings now and at
        the previous read; for one outside the listings now (closed, beyond the listing's
        limit) also those GitHub gives now, read once per round (``read``) and never
        remembered, since they change after the close too. The labels of an entry kept in the
        state beyond the listing's limit (``carried``, ``_closed_lines``) are those of an older
        read and do not count. One GitHub no longer has has none from GitHub; a failed read
        fails the round, so the next one asks again."""
        current = prs.get(number) or issues.get(number)
        entries = [entry for entry in (current, old['prs'].get(number),
                                       old['issues'].get(number))
                   if entry is not None and not entry.get('carried')]
        labels = {name for entry in entries for name in entry.get('labels') or ()}
        if current is not None and not current.get('carried'):
            return labels
        if number not in read:
            try:
                read[number] = set(self.gh.issue_labels(int(number)))
            except GitHubNotFound:
                read[number] = set()  # deleted or transferred
        return labels | read[number]

    def _resolve(self, number):
        """``PR`` or ``issue`` for issue or PR ``number`` of a trusted author, ``EXTERNAL`` for
        an issue of an untrusted author (its admission is read apart), None for an untrusted
        author's PR or when it does not exist."""
        try:
            read = self.gh.issue_author(int(number))
        except GitHubNotFound:
            return None
        kind = 'PR' if read.get('pull_request') else 'issue'
        if self.trust.trusted(read.get('login')):
            return kind
        return EXTERNAL if kind == 'issue' else None

    def _comment_line(self, kind, number, login, body, labels=set):
        """``labels`` gives the labels of the issue or PR: it is called only for a comment of
        the operator in person that is no command, since it can read them from GitHub."""
        if (read_marker(body, 'ledger') is not None
                or first_line(body).startswith(LEDGER_TITLES)):
            return None  # the ledger (#133): recorded on GitHub, too frequent to report
        review = read_marker(body, 'review')
        if review is not None:
            own = review['source'] in ('ci', 'integrity')  # the dispatcher's (#820)
            actor = DISPATCHER if own else review.get('reviewer')
            if isinstance(actor, str) and self.trust.wrote(login, actor):
                who = review['source'] if own else actor
                return (f'{kind} #{number} review {who} {review["verdict"]} round '
                        f'{review["round"]} @{review["head_sha"][:7]}')
        text = clean(first_line(body), TEXT_LEN)
        # The archive of a day of the daily summary (#682, ``devloop report``): its ``report``
        # record, only from the dispatcher's identity, as ``devloop report`` reads it. Routine:
        # the roles' wake-up skips it. Anyone else's copy of it is a comment like the others.
        report = read_marker(body, 'report')
        if (report is not None and report['event'] == 'archive'
                and self.trust.wrote(login, DISPATCHER)):
            return f'{kind} #{number} report by {login}: {text}'
        role = self.trust.roles.get(login)
        if role:
            return f'{kind} #{number} {role} comment by {login}: {text}'
        operator = login in self.trust.users and not body.lstrip().startswith('> [!NOTE]')
        what = 'operator comment' if operator else 'comment'
        # A reply of the operator (#676): a ``/devloop`` command, read as the dispatcher reads
        # commands (``command_line``), or any comment on an issue or PR handed to the operator.
        if operator and (command_line(body).split()[:1] == ['/devloop']
                         or self.trust.operator_labels & set(labels())):
            what = 'operator reply'
        return f'{kind} #{number} {what} by {login}: {text}'


def parse_exec(command):
    """The argv of ``--exec``, split as a shell would but run without one."""
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f'--exec: {exc}') from exc
    if not argv:
        raise ValueError('--exec: empty command')
    return argv
