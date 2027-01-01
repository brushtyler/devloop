"""Git worktrees for agent work. The main checkout's working tree is never touched."""

import base64
import errno
import fnmatch
import hashlib
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import nullcontext
from pathlib import Path

from .agentuser import BASH, SHARED_DIR, TMP, SharedDir, with_git_config
from .localtests import command_output_tail, failed_cases, failed_suites, prepared_output
from .testcost import SAMPLE_SECONDS, Meter
from .turnunit import split_outcome

# The opening and closing lines git writes around a conflict (`=======` alone also underlines
# Markdown and reST headings, so it is not a reliable sign).
_CONFLICT_MARKER = re.compile(rb'^(?:<{7}|>{7})(?: |\r?$)', re.MULTILINE)
# The directory of the dispatcher's own temporary files (#787), in ``state_dir``, mode 700: the
# copy of the index of :meth:`Workspace.tree` and the index of a three-way merge. Never the
# system's ``/tmp``, which a tmpfs shared with other users may have filled: the commit of a turn
# that succeeded does not depend on its space.
DISPATCHER_TMP_DIR = 'dispatcher-tmp'


class WorkspaceError(RuntimeError):
    pass


class _WorktreeUnregistered(WorkspaceError):
    """No metadata entry points to this worktree."""


# What git reports of a push that failed for a transient error of the remote (#645): a 5xx answer
# of the server or a connection lost on the way, the push's own time limit included. A push is
# repeated as it is, so trying once more cannot do what the first attempt would not have done.
_PUSH_TRANSIENT = re.compile(
    r'Internal Server Error|Bad Gateway|Service Unavailable|Gateway Time-?out'
    r'|(?:HTTP|returned error:)\s*50[0-4]\b'
    r'|Could not resolve host|Connection (?:reset|refused|timed out)|Failed to connect'
    r'|Operation timed out|remote end hung up unexpectedly|early EOF|unexpected disconnect'
    r'|Empty reply from server|Recv failure|SSL_ERROR_SYSCALL|GnuTLS recv error'
    r'|TLS connection was non-properly terminated|timed out after \d+s', re.IGNORECASE)
# A refusal of the remote, which a second attempt would only repeat: it prevails over any sign of
# a transient error in the same message. Permissions, the rules of the branch, a conflict.
_PUSH_REFUSED = re.compile(
    r'\bGH0\d\d\b|protected branch|rule violation|hook declined|denied|\b40[13]\b'
    r'|non-fast-forward|fetch first|stale info|refusing to push', re.IGNORECASE)


class TransientPushError(WorkspaceError):
    """A push that failed for a transient error of the remote (#645, ``transient_push``): a 5xx
    answer or a connection lost. Any other failure of a push stays a ``WorkspaceError``."""


class PrepareFailed(WorkspaceError):
    """The step that prepares a worktree (``[prepare] cmd``, #696) failed or timed out: a
    critical escalation to the operator (``prepare_failed``). ``tail``: the end of its output,
    for the escalation, which cleans it as it cleans the output of the tests."""

    def __init__(self, message, tail=''):
        super().__init__(message)
        self.tail = tail


def transient_push(message):
    """Whether ``message``, the error of a failed ``git push``, is a transient error of the remote
    (#645): a 5xx answer (``Internal Server Error``, ``Bad Gateway``, ``Service Unavailable``) or
    a connection lost, and no refusal (permissions, the rules of the branch, a conflict)."""
    text = str(message or '')
    return bool(_PUSH_TRANSIENT.search(text)) and not _PUSH_REFUSED.search(text)


def partial_text(data):
    """Output that ``communicate()`` collected before a timeout: bytes even in text mode."""
    if isinstance(data, bytes):
        return data.decode('utf-8', 'replace').replace('\r\n', '\n')
    return data or ''


def _kill_group(proc, kill=None):
    """Kill the process group of ``proc`` and return what it wrote. ``kill(pgid)``, if given,
    kills it first as another user (``agentuser.AgentUser.kill_group``, #415): the processes of
    a command started as the agent user are not this user's to signal."""
    if kill is not None:
        kill(proc.pid)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    try:
        return proc.communicate(timeout=5)
    except subprocess.TimeoutExpired as exc:
        # A descendant that left the group (its own session) still holds the pipes: stop
        # waiting, but keep what was read so far (issue #215).
        for pipe in (proc.stdin, proc.stdout, proc.stderr):
            if pipe:
                pipe.close()
        proc.wait()
        return partial_text(exc.output), partial_text(exc.stderr)


class Cancelled(Exception):
    """The command of ``run_in_group`` was stopped because its ``cancel`` event was set (#521);
    ``partial_output`` is what it wrote until then, ``(stdout, stderr)``."""

    def __init__(self, partial_output):
        super().__init__('cancelled')
        self.partial_output = partial_output


# How often ``run_in_group`` checks its ``cancel`` event, in seconds.
CANCEL_POLL_SECONDS = 1.0


def run_in_group(argv, *, timeout=None, input=None, watch=None, watch_interval=30.0, kill=None,
                 cancel=None, **kwargs):
    """Like ``subprocess.run(..., capture_output=True, text=True)``, but the command gets its own
    process group, and a timeout kills the whole group: the test runner's workers, or the
    background commands an agent CLI started, do not outlive it. ``kill(pgid)``, if given,
    kills the group too, as another user: the agent user's processes (#415).

    ``watch(pid)``, if given, is called every ``watch_interval`` seconds while the command runs;
    an exception it raises kills the whole group and propagates, with what the command wrote
    until then in its ``partial_output`` attribute, ``(stdout, stderr)``.

    ``cancel`` (a ``threading.Event``), if given, is checked every ``CANCEL_POLL_SECONDS``
    while the command runs (#521): once set, the whole group is killed and ``Cancelled`` is
    raised, with what the command wrote until then."""
    kwargs.pop('capture_output', None)
    kwargs.pop('text', None)
    proc = subprocess.Popen(argv, stdin=subprocess.PIPE if input is not None else None,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            start_new_session=True, **kwargs)
    deadline = None if timeout is None else time.monotonic() + timeout
    watched = None if watch is None else time.monotonic() + watch_interval
    while True:
        now = time.monotonic()
        wait = None if deadline is None else max(0.0, deadline - now)
        if watch is not None:
            until = max(0.0, watched - now)
            wait = until if wait is None else min(wait, until)
        if cancel is not None:
            wait = CANCEL_POLL_SECONDS if wait is None else min(wait, CANCEL_POLL_SECONDS)
        try:
            # Retrying communicate() after its timeout loses no output and keeps writing the
            # input given to the first call; passing input again raises ValueError.
            pending, input = input, None
            out, err = proc.communicate(input=pending, timeout=wait)
            break
        except subprocess.TimeoutExpired:
            if ((watch is None and cancel is None)
                    or (deadline is not None and time.monotonic() >= deadline)):
                out, err = _kill_group(proc, kill)
                raise subprocess.TimeoutExpired(argv, timeout, output=out, stderr=err) from None
        if cancel is not None and cancel.is_set():
            raise Cancelled(_kill_group(proc, kill))
        if watch is None or time.monotonic() < watched:
            continue
        watched = time.monotonic() + watch_interval
        try:
            watch(proc.pid)
        except BaseException as exc:
            partial = _kill_group(proc, kill)
            try:
                exc.partial_output = partial
            except AttributeError:
                pass
            raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


# A new file beyond this size is shown in a pending diff by its size and hash only (#141).
MAX_NEW_FILE = 256 * 1024


def _new_file_diff(root, name):
    """New file ``name`` of worktree ``root``, not tracked, as a diff that adds it (#141): its
    lines when it is UTF-8 text up to ``MAX_NEW_FILE`` bytes, otherwise its size only; the
    target of a symbolic link. The sha256 of the exact bytes is always in the header, so two
    contents differ in the text, and so in its hash, even where the lines look alike. Lines are
    split at LF only, as git does: CR, U+2028 and every other separator stay in the line where
    the file has them. Deterministic: the same content gives the same text."""
    path = root / name
    head = f'diff --git a/{name} b/{name}\nnew file, not tracked'
    tail = f'\n--- /dev/null\n+++ b/{name}\n'
    try:
        if path.is_symlink():
            target = os.readlink(path)
            digest = hashlib.sha256(os.fsencode(target)).hexdigest()
            return (head + f', symbolic link, sha256 {digest}' + tail
                    + f'@@ -0,0 +1 @@\n+{target}\n\\ No newline at end of file\n')
        data = path.read_bytes()
    except OSError as exc:
        return head + tail + f'(not readable: {type(exc).__name__})\n'
    head += f', {len(data)} bytes, sha256 {hashlib.sha256(data).hexdigest()}' + tail
    try:
        text = data.decode('utf-8') if b'\0' not in data and len(data) <= MAX_NEW_FILE else None
    except UnicodeDecodeError:
        text = None
    if text is None:
        return head + f'(binary or larger than {MAX_NEW_FILE} bytes)\n'
    if not text:
        return head + '(empty)\n'
    lines = text.split('\n')
    last = lines.pop()  # '' when the file ends with LF
    body = ''.join(f'+{line}\n' for line in lines)
    if last:
        lines.append(last)
        body += f'+{last}\n\\ No newline at end of file\n'
    return head + f'@@ -0,0 +1,{len(lines)} @@\n' + body


def git_config_env(pairs):
    """``GIT_CONFIG_*`` variables that apply ``pairs`` on top of every config file, in order
    (an empty value resets multi-valued keys such as ``credential.helper``)."""
    env = {'GIT_CONFIG_COUNT': str(len(pairs))}
    for i, (key, value) in enumerate(pairs):
        env[f'GIT_CONFIG_KEY_{i}'] = key
        env[f'GIT_CONFIG_VALUE_{i}'] = value
    return env


# Set beside the variables of ``app_auth_env``: `git -c` settings inherited from a parent git
# are applied after GIT_CONFIG_*, so they are dropped.
APP_AUTH_UNSET = ('GIT_CONFIG_PARAMETERS',)
# The pattern of the URL rewrites that could send a command with the app token elsewhere.
_REWRITES = r'^url\..*\.(push)?insteadof$'


def app_auth_env(url, token):
    """The environment of one git command that talks to ``url`` over HTTPS with ``token`` only
    (#716: push, fetch and clone), with ``APP_AUTH_UNSET`` removed: the token travels in this
    environment, never in a config file or on the command line. No other credential can take
    part: only the HTTPS transport is allowed, and credential helpers, askpass programs, SSH and
    preconfigured authentication headers are disabled. URL rewrites are refused apart
    (``rewrite_of``)."""
    basic = base64.b64encode(f'x-access-token:{token}'.encode()).decode()
    # Git applies the http.<url>.* entries of the most specific URL that matches and drops the
    # others, whatever their order. Keyed on the exact URL, the reset and the header win over
    # every config file (a tie goes to the later entry, and these come last); a less specific key
    # would lose to, say, a repository-level http.<this url>.extraHeader. Credential helpers are
    # reset by the plain key: git applies every matching credential.* entry in order.
    env = git_config_env([
        ('credential.helper', ''),
        (f'http.{url}.extraHeader', ''),
        (f'http.{url}.extraHeader', f'AUTHORIZATION: basic {basic}')])
    env.update({'GIT_TERMINAL_PROMPT': '0', 'GIT_ASKPASS': 'false', 'SSH_ASKPASS': 'false',
                'GIT_ALLOW_PROTOCOL': 'https', 'GIT_SSH_COMMAND': 'false'})
    return env


def rewrite_of(config, url):
    """The key of the ``url.<base>.insteadOf`` or ``pushInsteadOf`` rule of ``config`` (the
    output of ``git config --null --get-regexp _REWRITES``) that matches ``url``, or None: such
    a rule could send the command elsewhere, for example over SSH with a personal key."""
    for entry in config.split('\0'):
        key, _, prefix = entry.partition('\n')
        if prefix and url.startswith(prefix):
            return key
    return None


def clone(url, token, dest, run=subprocess.run, timeout=1800):
    """Clone ``url`` into ``dest`` (which must not exist, or be empty) over HTTPS with ``token``
    only, as the fetches of the workspace (#716, ``app_auth_env``): the token is never written
    in the clone's config, which keeps ``url`` as ``origin``, nor on the command line. Raises
    WorkspaceError when a URL rewrite of the configuration of git matches ``url``, or the clone
    fails."""
    # Absolute before the command runs in its parent: a relative DEST would be resolved twice.
    dest = Path(dest).absolute()
    where = dest.parent if dest.parent.is_dir() else Path.cwd()
    _app_git('clone', ['clone', '--quiet', '--', url, str(dest)], url, token, where, run,
             timeout)


def fetch_clone(url, token, path, run=subprocess.run, timeout=1800):
    """Fetch the branches of ``url`` into the remote branches of ``origin`` of the clone
    ``path``, over HTTPS with ``token`` only, as :func:`clone` (#717: the clone of a role of a
    private managed repository): the token is never written in the clone's config. Raises
    WorkspaceError when a URL rewrite of the configuration of git, the clone's included, matches
    ``url``, or the fetch fails."""
    _app_git('fetch', ['fetch', '--quiet', url, '+refs/heads/*:refs/remotes/origin/*'], url,
             token, Path(path).absolute(), run, timeout)


def reach(url, token, path, run=subprocess.run, timeout=300):
    """Whether ``url`` reads with ``token`` only, as :func:`fetch_clone` would, from the clone
    ``path`` (its config included), without writing anything there: ``git ls-remote`` of the
    head of ``url`` (#717, the check of the host). Raises WorkspaceError as
    :func:`fetch_clone`."""
    _app_git('ls-remote', ['ls-remote', '--quiet', '--exit-code', url, 'HEAD'], url, token,
             Path(path).absolute(), run, timeout)


def _app_git(what, args, url, token, where, run, timeout):
    """``git args`` in ``where`` with ``token`` only (``app_auth_env``), after the refusal of
    the URL rewrites of the configuration of git that match ``url`` (``rewrite_of``). Raises
    WorkspaceError, named after ``what``, when one matches or git fails."""
    env = {k: v for k, v in os.environ.items() if k not in APP_AUTH_UNSET}
    try:
        found = run(['git', 'config', '--null', '--get-regexp', _REWRITES], cwd=where,
                    capture_output=True, text=True, timeout=60, env=env)
        key = rewrite_of(found.stdout or '', url)
        if key:
            raise WorkspaceError(f'git config {key} rewrites {url}: refusing to {what} with '
                                 'credentials other than the app token')
        done = run(['git', *args], cwd=where, capture_output=True, text=True, timeout=timeout,
                   env=dict(env, **app_auth_env(url, token)))
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(f'git {what}: timed out after {exc.timeout}s') from exc
    except OSError as exc:
        raise WorkspaceError(f'git could not start: {exc}') from exc
    if done.returncode != 0:
        raise WorkspaceError(f'git {what} {url}: {done.stderr.strip()[:500]}')


# Applied to every git command the dispatcher runs in a worktree (#415), over every config file:
# no hook and no fsmonitor program runs, whatever a config says.
WORKTREE_GIT_CONFIG = (('core.hooksPath', os.devnull), ('core.fsmonitor', 'false'))

# In the environment of the local tests and of the agents' turns (#660): Python writes no
# bytecode, so a project that tracks its __pycache__/ does not see it rewritten in the commit. A
# project that is not Python ignores it.
NO_BYTECODE = {'PYTHONDONTWRITEBYTECODE': '1'}

# The variable that gives the step that prepares a worktree its cache (#696, ``run_prepare``).
PREPARE_CACHE_ENV = 'DEVLOOP_PREPARE_CACHE'


def _identity_env(author):
    """Variables that make ``author`` (``{name, email}``) both author and committer of one git
    command, or None for the ambient identity."""
    if not author:
        return None
    return {'GIT_AUTHOR_NAME': author['name'], 'GIT_AUTHOR_EMAIL': author['email'],
            'GIT_COMMITTER_NAME': author['name'], 'GIT_COMMITTER_EMAIL': author['email']}


# What the agent CLIs load from the root of their working directory as configuration that runs
# commands or changes the session (advisory GHSA-3xpr-v9h8-27jh): claude's settings, MCP
# servers and local instructions, codex's project configuration, the settings of Gemini and the
# customization roots of agy. A worktree of devloop never has them on disk: it is created as a
# sparse checkout that leaves them out (``SPARSE_PATTERNS``), so that the files stay in the
# repository and in its commits, unchanged, and the checkout does not write them. What a turn
# writes there is moved out of the worktree after the turn and before the next start
# (``Workspace.seal``), never pushed (``Dispatcher._protected_changes``), and a PR that changes
# them is merged by the operator (``config.MergePolicy.operator_only``). The instruction files
# (``INSTRUCTION_FILES``) are not here: they are text for the model, never run, and their
# changes are the operator's to merge too.
CLI_CONFIG = ('.claude', '.mcp.json', 'CLAUDE.local.md', '.codex', '.gemini', '.agents', '.agent',
              '_agents', '_agent')
# The instruction files of the agent CLIs (advisory GHSA-3xpr-v9h8-27jh), which the CLIs load
# by themselves from the directories they work in: one is any file of these names, at any depth,
# the name compared without case (``instruction_file``, #759). A PR that changes one is the
# operator's to merge (``config.MergePolicy.operator_only``), and the turns that judge or fix a
# PR find them as they are in its base (``Workspace.base_instructions``): a PR does not
# instruct its own reviewers.
INSTRUCTION_FILES = ('AGENTS.md', 'CLAUDE.md', 'GEMINI.md', 'AGENTS.override.md')
_INSTRUCTION_NAMES = frozenset(name.lower() for name in INSTRUCTION_FILES)
# The patterns of the sparse checkout of every worktree (``git sparse-checkout set --no-cone``):
# everything but ``CLI_CONFIG`` at the root, whatever its type (no trailing slash: a file and a
# link are left out too).
SPARSE_PATTERNS = ('/*', *(f'!/{name}' for name in CLI_CONFIG))
# ``git add -A`` of the dispatcher, without ``CLI_CONFIG``: in a sparse checkout git refuses, with
# an error, to stage a new file a turn wrote there, and never commits one.
ADD_ALL = ('add', '-A', '--', ':(top)', *(f':(exclude,top){name}' for name in CLI_CONFIG))
# Where ``Workspace.seal`` moves what it finds, in the dispatcher's logs.
CLI_CONFIG_EVIDENCE = 'cli-config'
KEPT_WORKTREE = '*.kept-*'


def parse_numstat(text):
    """Parse ``git ... --numstat -z`` output into ``[(path, added, removed)]``; ``None`` counts
    for a binary file (``-``)."""
    stats = []
    for entry in text.split('\0'):
        added, sep1, rest = entry.partition('\t')
        removed, sep2, name = rest.partition('\t')
        if sep1 and sep2 and name:
            stats.append((name, None if added == '-' else int(added),
                          None if removed == '-' else int(removed)))
    return stats


def _real_directory(path):
    """Whether the entry ``path`` itself is a directory, never a link to one (#1255)."""
    try:
        return stat.S_ISDIR(os.lstat(path).st_mode)
    except OSError:
        return False


def _move_entry(source, target):
    """Move ``source``, the entry itself whatever its type, never what a link leads to, to
    ``target``: renamed, or, on another filesystem, copied (links as links) and removed."""
    try:
        os.rename(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
    if os.path.isdir(source) and not os.path.islink(source):
        shutil.copytree(source, target, symlinks=True)
        shutil.rmtree(source)
    else:
        shutil.copy2(source, target, follow_symlinks=False)
        os.unlink(source)


def cli_config_path(path):
    """Whether ``path``, relative to the root, is under ``CLI_CONFIG``: its first component, of
    any type, exactly. A name such as ``.agents~examples`` is not: it is a path of the
    repository like any other (a diff of a PR, the merge of the coordinator)."""
    return path.strip('/').split('/', 1)[0] in CLI_CONFIG


def instruction_file(path):
    """Whether ``path``, relative to the root, is an instruction file of the agent CLIs (#759):
    its last component is a name of ``INSTRUCTION_FILES``, compared without case, in any
    directory."""
    return path.strip('/').rsplit('/', 1)[-1].lower() in _INSTRUCTION_NAMES


def cli_config_in(root):
    """The entries of ``CLI_CONFIG`` at the root of ``root``, whatever their type (a link, a
    file, a directory), sorted. A missing root holds none."""
    try:
        names = set(os.listdir(root))
    except FileNotFoundError:
        return []
    return sorted(name for name in CLI_CONFIG if name in names)


# git commands that update state shared by every worktree of the repository (remote-tracking
# refs, the list of worktrees): parallel actions (#176) run them one at a time.
# ``sparse-checkout`` writes ``extensions.worktreeConfig`` to the configuration of the repository.
_SHARED_GIT = ('fetch', 'worktree', 'sparse-checkout')
# git commands that only read the repository: the only ones a read-only workspace runs (#260),
# ``merge-tree`` included because the objects it writes go out of the repository.
_READ_GIT = ('rev-parse', 'rev-list', 'diff', 'diff-tree', 'cat-file', 'merge-base', 'log',
             'ls-files', 'ls-tree', 'status', 'merge-tree')


class Workspace:
    """``private_tmp``: each run of the test command gets a temporary directory of its own
    (``TMPDIR``), removed afterwards, so that test runs of parallel actions (#176) do not share
    one.

    ``agent_user`` (``agentuser.AgentUser``, #415), if given, runs the test command as that user,
    and kills it as that user on a timeout; its private temporary directories are then new
    directories of ``<state_dir>/agent-shared/tmp`` (``agentuser.SharedDir.new_dir``), which
    that user can write.

    The git commands run in a worktree (``cwd`` in :attr:`root`) never take the repository
    from the worktree itself (#415): what an agent can change there, the ``.git`` file of the
    worktree included, could point git to a configuration or a hook of its own, which the
    dispatcher's user would then run. ``GIT_DIR``, ``GIT_COMMON_DIR`` and ``GIT_WORK_TREE`` are
    set to the metadata of the repository (:meth:`common_dir`) the dispatcher created with
    ``git worktree add``, and ``WORKTREE_GIT_CONFIG`` turns hooks and fsmonitor off.

    ``fetch_auth`` (#716), if given, returns the credentials of the fetches of the managed
    repository, ``{url, token}`` (``Identities.fetch_auth``: a token of the dispatcher's app
    limited to ``contents=read``), or None for the ambient ones: every fetch then goes to ``url``
    with that token only (``app_auth_env``), into the remote branches of ``origin``."""

    def __init__(self, repo_root, state_dir, base_branch, run=subprocess.run, test_env=None,
                 private_tmp=False, agent_user=None, fetch_auth=None):
        self.repo_root = Path(repo_root)
        self.root = self.repo_root / state_dir / 'worktrees'
        self.base_branch = base_branch
        self._run = run
        self._test_env = test_env
        self.private_tmp = private_tmp
        self.agent_user = agent_user
        self.fetch_auth = fetch_auth
        self._shared_dir = SharedDir(self.root.parent / SHARED_DIR)
        self._shared = threading.RLock()
        self._read_only = None
        self._common = None
        # The identities of the failed tests of the latest run in each worktree (#459,
        # ``failed_cases``), read from its whole output.
        self._failed = {}
        # The failed Jest suites of the latest run in each worktree (#1201, ``failed_suites``).
        self._suites = {}
        # The fingerprint with which each worktree was last prepared (#696, ``prepare_stamp``),
        # forgotten when the worktree is created again or removed.
        self._prepared = {}
        # The measures of the latest command run in each worktree (#761, ``measures``).
        self._measures = {}

    @property
    def test_env(self):
        """The environment of the test command and of the agent turns, before the
        ``safe.directory`` of a worktree (#500); None: the dispatcher's own."""
        return self._test_env

    @property
    def shared_lock(self):
        """The lock held by the git commands of ``_SHARED_GIT``; the fetch of a pin that runs
        while actions run holds it too (#301)."""
        return self._shared

    def read_only(self, objects):
        """From now on write nothing to the repository (#260), for ``tick --dry-run``, which
        runs without the dispatcher's lock while a dispatcher may run. ``fetch`` is skipped, so
        the remote branches are those last fetched; the objects git writes (``merge-tree``) go to
        ``objects``, a directory of the caller, with those of the repository as alternates;
        optional locks are off (``status`` and ``diff`` do not refresh the index); any other
        command that writes raises WorkspaceError."""
        common = Path(self._git('rev-parse', '--git-common-dir').strip())
        self._read_only = {'GIT_OBJECT_DIRECTORY': str(objects),
                           'GIT_ALTERNATE_OBJECT_DIRECTORIES':
                               str((self.repo_root / common).resolve() / 'objects'),
                           'GIT_OPTIONAL_LOCKS': '0'}

    def common_dir(self):
        """The git directory shared by the worktrees of the repository: ``<repo_root>/.git``,
        or, when the repository root is itself a linked worktree, the common directory its
        ``.git`` file leads to. The repository root is the operator's, never an agent's."""
        if self._common is None:
            dot = self.repo_root / '.git'
            common = dot
            try:
                if dot.is_file():
                    text = dot.read_text(encoding='utf-8').strip()
                    if text.startswith('gitdir:'):
                        own = self.repo_root / text[len('gitdir:'):].strip()
                        try:
                            common = own / (own / 'commondir').read_text(encoding='utf-8').strip()
                        except FileNotFoundError:
                            common = own
            except OSError:
                pass
            self._common = Path(os.path.realpath(common))
        return self._common

    def _worktree_git_dir(self, common, work):
        """The metadata of the worktree ``work`` in ``<common>/worktrees``: the entry whose
        ``gitdir`` file, written by ``git worktree add``, names ``<work>/.git`` by absolute path
        or relative to that entry. An exact match is required (advisory GHSA-3xpr-v9h8-27jh).
        Raises WorkspaceError unless exactly one entry matches and its ``commondir`` leads to
        ``common``: git reads the refs from there whatever ``GIT_COMMON_DIR`` says."""
        # Resolve the parent, leaving the .git entry itself independent of what a turn put there.
        want = os.path.join(os.path.realpath(work), '.git')
        meta = common / 'worktrees'
        try:
            entries = list(meta.iterdir())
        except FileNotFoundError:
            entries = []
        except OSError as exc:
            raise WorkspaceError(f'the git metadata of {work}: {exc}') from exc
        matches = []
        for entry in entries:
            try:
                named = (entry / 'gitdir').read_text(encoding='utf-8').rstrip('\r\n')
            except (FileNotFoundError, NotADirectoryError):
                continue
            except (OSError, UnicodeError) as exc:
                raise WorkspaceError(f'the git metadata of {work}: {exc}') from exc
            if not named:
                continue
            if '\0' in named:
                raise WorkspaceError(f'the git metadata of {work}: invalid gitdir in {entry}')
            dot = entry / named
            if os.path.normpath(os.path.join(os.path.realpath(dot.parent), dot.name)) == want:
                matches.append(entry)
        if not matches:
            raise _WorktreeUnregistered(f'no git metadata entry points to {want}')
        if len(matches) != 1:
            raise WorkspaceError(f'multiple git metadata entries point to {want}')
        found, = matches
        try:
            target = (found / 'commondir').read_text(encoding='utf-8').strip()
        except (OSError, UnicodeError) as exc:
            raise WorkspaceError(f'the git metadata of {work}: {exc}') from exc
        if not target or '\0' in target or Path(os.path.realpath(found / target)) != common:
            raise WorkspaceError(f'the git metadata of {work} were altered: {found}/commondir '
                                 f'leads to {target!r}, not to {common}; refusing to run git')
        return found

    def _worktree_env(self, cwd):
        """The git variables of a command run in ``cwd`` (#415): None outside :attr:`root`,
        otherwise ``GIT_DIR``, ``GIT_COMMON_DIR`` and ``GIT_WORK_TREE`` of the worktree that
        holds ``cwd``. The worktree is named as a child of the real path of :attr:`root`: a
        link an agent left in its place is not followed."""
        try:
            rel = Path(os.path.abspath(cwd)).relative_to(os.path.abspath(self.root))
        except ValueError:
            return None
        if not rel.parts:
            return None
        work = Path(os.path.realpath(self.root)) / rel.parts[0]
        if work.is_symlink():
            raise WorkspaceError(f'the worktree path {work} is a symbolic link')
        common = self.common_dir()
        return {'GIT_DIR': str(self._worktree_git_dir(common, work)),
                'GIT_COMMON_DIR': str(common), 'GIT_WORK_TREE': str(work)}

    def _git(self, *args, cwd=None, check=True, stdin=None, env=None, unset=(), binary=False):
        return self._git_run(*args, cwd=cwd, check=check, stdin=stdin, env=env,
                             unset=unset, binary=binary).stdout

    def _git_run(self, *args, cwd=None, check=True, stdin=None, env=None, unset=(),
                 binary=False):
        """The completed git command, stdout and stderr included. ``binary``: ``stdin`` and
        stdout are bytes, neither decoded nor with their line ends translated (a patch, #374);
        stderr is decoded all the same, for the messages."""
        if self._read_only is not None:
            if args[0] == 'fetch':
                return subprocess.CompletedProcess(['git', *args], 0, '', '')
            if args[0] not in _READ_GIT:
                raise WorkspaceError(f'git {args[0]}: not run, the workspace is read-only')
            env = dict(env or {}, **self._read_only)
        trusted = self._worktree_env(cwd) if cwd is not None else None
        if trusted is not None:
            env = dict(env or {}, **trusted)
        kwargs = {}
        if env or unset:
            inherited = {k: v for k, v in os.environ.items() if k not in unset}
            kwargs['env'] = dict(inherited, **(env or {}))
            if trusted is not None:
                kwargs['env'] = with_git_config(kwargs['env'], WORKTREE_GIT_CONFIG)
        try:
            with self._shared if args[:1] and args[0] in _SHARED_GIT else nullcontext():
                if binary:
                    done = self._run(['git', *args], cwd=cwd or self.repo_root, input=stdin,
                                     capture_output=True, timeout=600, **kwargs)
                    done.stderr = done.stderr.decode('utf-8', 'replace')
                else:
                    done = self._run(['git', *args], cwd=cwd or self.repo_root, input=stdin,
                                     capture_output=True, text=True, timeout=600, **kwargs)
        except subprocess.TimeoutExpired as exc:
            raise WorkspaceError(f'git {" ".join(args[:2])}: timed out after {exc.timeout}s') from exc
        except OSError as exc:
            raise WorkspaceError(f'git could not start: {exc}') from exc
        if check and done.returncode != 0:
            raise WorkspaceError(f'git {" ".join(args[:2])}: {done.stderr.strip()[:500]}')
        return done

    def _fetch(self, *refs):
        """Fetch the base branch of the managed repository, and the refspecs ``refs``, into the
        remote branches of ``origin``. With :attr:`fetch_auth` (#716) the fetch goes to its URL
        with its token only (``app_auth_env``), after the same refusal of URL rewrites as a push;
        a token that cannot be had fails the fetch, as a fetch that fails, with a message that
        says so. Nothing in a read-only workspace: the remote branches are those last fetched."""
        if self._read_only is not None:
            return
        auth = self._fetch_credentials('git fetch')
        if not auth:
            self._git('fetch', 'origin', self.base_branch, *refs)
            return
        url = auth['url']
        self._git('fetch', url,
                  f'+refs/heads/{self.base_branch}:refs/remotes/origin/{self.base_branch}', *refs,
                  env=app_auth_env(url, auth['token']), unset=APP_AUTH_UNSET)

    def _fetch_credentials(self, what):
        """The credentials of :attr:`fetch_auth`, ``{url, token}``, after the refusal of the URL
        rewrites that match ``url``; None without them, for ``origin`` and the ambient ones. A
        token that cannot be had raises WorkspaceError, with ``what`` and a message that says
        so."""
        try:
            auth = self.fetch_auth() if self.fetch_auth is not None else None
        except Exception as exc:  # whatever the mint raised: the fetch fails, as on git's errors
            raise WorkspaceError(f'{what}: no token of the dispatcher app to fetch '
                                 f'{self.base_branch}: {exc}') from exc
        if auth:
            self._refuse_rewrites(None, auth['url'], 'fetch')
        return auth or None

    def fetch_base(self, check=False):
        """``devloop fetch`` (#718): the fetch of the base branch as the loop makes it
        (``_fetch``), with the same credentials and defences. With ``check`` nothing is written:
        ``git ls-remote --exit-code`` of the base branch instead, which fails when the branch is
        not there. Without :attr:`fetch_auth`, ``origin`` with the ambient credentials. Raises
        WorkspaceError."""
        if not check:
            self._fetch()
            return
        auth = self._fetch_credentials('git ls-remote')
        if not auth:
            self._git('ls-remote', '--exit-code', 'origin', f'refs/heads/{self.base_branch}')
            return
        url = auth['url']
        self._git('ls-remote', '--exit-code', url, f'refs/heads/{self.base_branch}',
                  env=app_auth_env(url, auth['token']), unset=APP_AUTH_UNSET)

    def path(self, name):
        return self.root / name

    @staticmethod
    def _open_owned_directory(path, info):
        """Add owner permissions to a dispatcher-owned directory, using its lstat result."""
        mode = stat.S_IMODE(info.st_mode)
        if (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and mode & stat.S_IRWXU != stat.S_IRWXU):
            os.chmod(path, mode | stat.S_IRWXU)
            return True
        return False

    def _rmtree(self, path, ignore_errors=False):
        """Remove ``path``, opening restrictive permissions when removal fails.

        With an agent user (#415), ``AgentUser.release`` opens the group class. Otherwise,
        give the dispatcher owner permissions on directories that block deletion.
        """
        retried = set()

        def open_directory(candidate):
            return self._open_owned_directory(candidate, candidate.lstat())

        def retry(func, name, exc):
            entry = Path(name)
            if func is os.rmdir and isinstance(exc, FileNotFoundError) and entry in retried:
                # The outer walk can still have an rmdir pending for this subtree.
                return
            if not isinstance(exc, PermissionError):
                raise exc
            if func in (os.unlink, os.rmdir):
                open_directory(entry.parent)
                if func is os.rmdir:
                    open_directory(entry)
                func(name)
                return
            if (func is os.lstat and entry.parent not in retried
                    and open_directory(entry.parent)):
                retried.add(entry.parent)
                # A failed lstat leaves no pending rmdir for this entry in the outer walk.
                if stat.S_ISDIR(entry.lstat().st_mode):
                    shutil.rmtree(entry, **rmtree_options)
                else:
                    os.unlink(entry)
                return
            if (func in (os.open, os.scandir) and entry not in retried
                    and open_directory(entry)):
                retried.add(entry)
                shutil.rmtree(entry, **rmtree_options)
                return
            raise exc

        try:
            if self.agent_user is None:
                if sys.version_info >= (3, 12):
                    rmtree_options = {'onexc': retry}
                else:
                    rmtree_options = {
                        'onerror': lambda func, name, exc_info: retry(func, name, exc_info[1]),
                    }
                shutil.rmtree(path, **rmtree_options)
            else:
                shutil.rmtree(path)
            return
        except OSError:
            if self.agent_user is None and not ignore_errors:
                raise
        if self.agent_user is not None:
            self.agent_user.release(path)
        shutil.rmtree(path, ignore_errors=ignore_errors)

    def temp_dir(self, prefix):
        """A new temporary directory of the dispatcher (#787), removed when its ``with`` ends:
        in ``<state_dir>/dispatcher-tmp`` (``DISPATCHER_TMP_DIR``), created if missing with mode
        700, never in the system's ``/tmp``. A ``.gitignore`` of ``*`` in it keeps its files out
        of ``git add -A`` when ``state_dir`` lies in a work tree that does not ignore it: the
        index copied there must not end up in the tree it computes. Raises OSError."""
        tmp = self.root.parent / DISPATCHER_TMP_DIR
        tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(tmp, 0o700)
        ignore = tmp / '.gitignore'
        if not ignore.is_file() or ignore.is_symlink():
            ignore.unlink(missing_ok=True)
            ignore.write_text('*\n')
        return tempfile.TemporaryDirectory(prefix=prefix, dir=tmp)

    def _agent_tmp(self):
        """A new private temporary directory the agent user can write (#415), in
        ``<state_dir>/agent-shared/tmp`` (``SharedDir.new_dir``: no link followed, mode
        ``0770``, so that the named entries of its default ACL apply)."""
        try:
            return str(self._shared_dir.new_dir(TMP, 'devloop-tests-'))
        except OSError as exc:
            raise WorkspaceError(f'the temporary directory of the tests in '
                                 f'{self._shared_dir.path}: {exc}') from exc

    def _remove_agent_tmp(self, tmp):
        """Remove the directory of :meth:`_agent_tmp`, without following links; what the agent
        user created with a restrictive mode is opened first. Never raises."""
        name = Path(tmp).name
        try:
            self._shared_dir.remove_dir(TMP, name)
        except OSError:
            self.agent_user.release(tmp)
            try:
                self._shared_dir.remove_dir(TMP, name)
            except OSError:
                pass

    # Called with each evidence or removal ``ALERT:`` (advisory GHSA-3xpr-v9h8-27jh): the log
    # of the tick, set by ``devloop``.
    alert = None

    def _fresh(self, path):
        self.forget_prepared(path)
        self._discard(path, 'replaced')
        self._git('worktree', 'prune')
        path.parent.mkdir(parents=True, exist_ok=True)

    def _evidence_dir(self, path):
        """A new directory ``<state_dir>/logs/cli-config/<worktree>-<time>-<random>/`` for what
        is moved out of the worktree ``path`` as evidence. Raises OSError."""
        stamp = time.strftime('%Y%m%dT%H%M%S')
        evidence = self.root.parent / 'logs' / CLI_CONFIG_EVIDENCE
        evidence.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix=f'{Path(path).name}-{stamp}-', dir=evidence))

    def _move_evidence(self, source, target):
        """Open permissions for evidence collection, then move the entry itself."""
        info = source.lstat()
        if not stat.S_ISLNK(info.st_mode):
            if self.agent_user is not None:
                self.agent_user.release(source)
            else:
                self._open_owned_directory(source, info)
        _move_entry(source, target)

    def _keep_evidence(self, path, what):
        """Keep configuration on disk and an altered ``.git`` before removing or replacing
        ``path`` (advisory GHSA-3xpr-v9h8-27jh). If collection is incomplete or the identity of
        the worktree is uncertain, move the directory aside in its own parent. Return the
        verified metadata path and the path moved aside, either of which can be None."""
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            return None, None
        if not stat.S_ISDIR(mode):
            # A link at the worktree position is removed as a link by _discard.
            return None, None
        found, errors, git_dir = [], [], None
        try:
            found = cli_config_in(path)
        except OSError as exc:
            errors.append(f'cannot list the directory: {exc}')
        try:
            git_dir = self._worktree_git_dir(self.common_dir(), path)
        except _WorktreeUnregistered as exc:
            # An orphan with no .git entry has no identity to preserve.
            if os.path.lexists(path / '.git'):
                errors.append(f'uncertain .git identity: {exc}')
        except WorkspaceError as exc:
            errors.append(f'uncertain .git identity: {exc}')
        else:
            gitfile = self._gitfile_altered(path, git_dir)
            if gitfile and gitfile != 'missing':
                found.append('.git')
        if found:
            try:
                evidence = self._evidence_dir(path)
            except OSError as exc:
                errors.append(f'cannot create the evidence directory for {", ".join(found)}: '
                              f'{exc}')
            else:
                moved = []
                for name in found:
                    try:
                        self._move_evidence(path / name, evidence / name)
                    except OSError as exc:
                        errors.append(f'{name}: {exc}')
                    else:
                        moved.append(name)
                if moved:
                    self._alert(f'ALERT: the worktree {path} held {", ".join(moved)}; moved to '
                                f'{evidence} as evidence before it is {what} '
                                '(advisory GHSA-3xpr-v9h8-27jh)')
        if errors:
            stamp = time.strftime('%Y%m%dT%H%M%S')
            kept = Path(tempfile.mkdtemp(prefix=f'{path.name}.kept-{stamp}-', dir=path.parent))
            try:
                path.rename(kept)
            except OSError:
                kept.rmdir()
                raise
            try:
                # The worktrees root is read-only to the agent user. Clear the retained ACL mask.
                os.chmod(kept, 0o700)
            except OSError as exc:
                errors.append(f'cannot set mode 0700 on {kept}: {exc}')
            self._alert(f'ALERT: incomplete evidence collection for {path}: {"; ".join(errors)}. '
                        f'The worktree directory is kept at {kept} (advisory GHSA-3xpr-v9h8-27jh)')
            return None, kept
        return git_dir, None

    def _discard(self, path, what):
        """Collect evidence, then remove the worktree entry without following a root link.
        Return the retained path if the directory was moved aside."""
        git_dir, kept = self._keep_evidence(path, what)
        if kept is not None:
            return kept
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            return
        if not stat.S_ISDIR(mode):
            path.unlink()
            return
        if git_dir is None:
            self._rmtree(path)  # an orphan with no registration for git to remove
        else:
            if not os.path.lexists(path / '.git'):
                # Git validates the link even for a forced removal. Restore the trusted pointer
                # after collecting the original, so Git can remove its own registration.
                self._restore_gitfile(path, git_dir)
            done = self._git_run('worktree', 'remove', '--force', str(path), check=False)
            if os.path.lexists(path):
                # A single --force deliberately leaves locked worktrees in place.
                if done.returncode != 0 and (git_dir / 'locked').exists():
                    raise WorkspaceError(f'git worktree remove: {done.stderr.strip()[:500]}')
                self._rmtree(path)

    def _alert(self, line):
        if self.alert is not None:
            self.alert(line)

    def _add(self, path, *how):
        """Create the worktree ``path`` with ``git worktree add --force <how...>`` (its branch or
        ``--detach``, then the commit), as a sparse checkout without ``CLI_CONFIG``: the files of
        the commit are written to disk only after the patterns are set, so that those paths are
        never there, not even for a moment."""
        *opts, commit = how
        self._git('worktree', 'add', '--force', '--no-checkout', *opts, str(path), commit)
        self._sparse(path)
        self._git('checkout', '--quiet', cwd=path)

    def _sparse(self, path):
        """Set the sparse checkout of the worktree ``path`` (``SPARSE_PATTERNS``), in its own
        configuration (``extensions.worktreeConfig``, which ``git sparse-checkout`` turns on in
        the repository): the other worktrees and the checkout of the repository are untouched.
        A tracked file under ``CLI_CONFIG`` that is on disk and unchanged is removed from it;
        one that is changed stays, for :meth:`seal`."""
        self._git('sparse-checkout', 'set', '--no-cone', '--', *SPARSE_PATTERNS, cwd=path)

    def seal(self, path):
        """Before a turn in ``path``, and after it: nothing of ``CLI_CONFIG`` at its root. In a
        worktree of devloop its ``.git`` file must lead to its metadata
        (:meth:`_gitfile_altered`): one a turn removed or changed would let a CLI take a
        directory above for the root of the project, the checkout of the repository among them.
        An altered one is moved straight to a new directory
        ``<state_dir>/logs/cli-config/<worktree>-<time>-<random>/`` as evidence, never kept in
        the worktree under another name, and the ``.git`` file is written again. Then the sparse
        checkout is set again (:meth:`_sparse`; it also covers a worktree created before it),
        and what is still there of ``CLI_CONFIG``, which a turn before wrote or changed, is
        moved there too, without following links. An entry that cannot be renamed (another
        filesystem, for example) is copied there, links as links, and removed. Returns the
        evidence directory and the names moved, or None when nothing was there. Raises
        WorkspaceError when an entry cannot be moved, the altered ``.git`` included, which then
        stays where it is for the next seal to find, or when one is still there afterwards,
        with what was moved and what was left: the turn is then refused."""
        path = Path(path)
        env = self._worktree_env(path)
        root = (env is not None and path.is_dir()
                and os.path.realpath(path) == os.path.realpath(env['GIT_WORK_TREE']))
        gitfile = root and self._gitfile_altered(path, env['GIT_DIR'])
        evidence, moved = None, []
        if gitfile:
            changed, taken = gitfile != 'missing', False
            try:
                evidence = self._evidence_dir(path)
                if changed:
                    # Moved before the new one is written: an error leaves it as ``.git``,
                    # where the next seal finds it again.
                    self._move_evidence(gitfile, evidence / '.git')
                    taken = True
                self._restore_gitfile(path, env['GIT_DIR'])
            except OSError as exc:
                where = f' to {evidence}' if evidence else ''
                raise WorkspaceError(
                    f'the .git file of {path}, removed or changed, could not be moved{where} and '
                    f'written again: {exc}; moved: {".git (changed)" if taken else "none"}; '
                    f'left: {".git" if changed and not taken else "none"}') from exc
            moved.append('.git (changed, written again)' if changed
                         else '.git (missing, written again)')
        if env is not None and path.is_dir():
            self._sparse(path)
        found = cli_config_in(path)
        if not found and not moved:
            return None
        try:
            if evidence is None:
                evidence = self._evidence_dir(path)
            for name in found:
                self._move_evidence(path / name, evidence / name)
                moved.append(name)
        except OSError as exc:
            left = [name for name in found if name not in moved]
            where = f' to {evidence}' if evidence else ''
            raise WorkspaceError(f'the configuration of the agent CLIs in {path} could not be '
                                 f'moved{where}: {exc}; moved: {", ".join(moved) or "none"}; '
                                 f'left: {", ".join(left)}') from exc
        if env is not None and found:
            # A tracked file a turn wrote again lost its skip-worktree bit: set it back, so
            # that the move is no deletion for git.
            self._sparse(path)
        left = cli_config_in(path)
        if left:
            raise WorkspaceError(f'the configuration of the agent CLIs is still in {path} after '
                                 f'it was moved to {evidence}: {", ".join(left)}')
        return evidence, moved

    # The largest ``.git`` file :meth:`_gitfile_altered` reads: git writes one line; a larger
    # one is altered, whatever it holds.
    GITFILE_LIMIT = 64 * 1024

    @classmethod
    def _gitfile_altered(cls, path, git_dir):
        """``False`` when the dispatcher's UID owns the regular ``.git`` file of ``path``, of
        at most :attr:`GITFILE_LIMIT` bytes, all of it UTF-8, that git reads as a gitfile
        (``gitdir: <path>``, then only line ends, as ``read_gitfile_gently`` of git takes it)
        and whose path leads to its metadata ``git_dir`` as git resolves it: the path as written
        must exist, every component of it, before its real path is compared, so that no
        normalisation of a ``..`` after a missing component accepts what git refuses. A NUL, an
        error of encoding or of format is an alteration. ``'missing'`` when there is none;
        otherwise the path of the altered entry, whatever its type."""
        dot = path / '.git'
        try:
            fd = os.open(dot, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, 'O_NONBLOCK', 0))
        except FileNotFoundError:
            return 'missing'
        except OSError:  # a link, or something that cannot be read
            return dot
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                return dot
            data = b''
            while len(data) <= cls.GITFILE_LIMIT:
                chunk = os.read(fd, cls.GITFILE_LIMIT + 1 - len(data))
                if not chunk:
                    break
                data += chunk
        except OSError:
            return dot
        finally:
            os.close(fd)
        if len(data) > cls.GITFILE_LIMIT:
            return dot
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError:
            return dot
        prefix = 'gitdir: '
        target = text[len(prefix):].rstrip('\r\n')
        if not text.startswith(prefix) or not target or any(c in target for c in '\0\r\n'):
            return dot
        # Relative to the directory of the file, as git takes it; joined, never normalised.
        named = os.path.join(path, target)
        try:
            if os.path.isdir(named) and os.path.realpath(named) == os.path.realpath(git_dir):
                return False
        except (OSError, ValueError):
            pass
        return dot

    @staticmethod
    def _restore_gitfile(path, git_dir):
        """Write again the ``.git`` file of the worktree ``path``, leading to ``git_dir``, over
        none: :meth:`seal` moved an altered one out first. Raises OSError."""
        # As git writes it: mode 0666 less the umask, or as the default ACL of the worktrees
        # says, so that the agent user reads it (``mkstemp`` would give 0600).
        tmp = path / f'.git.new-{os.getpid()}-{threading.get_ident()}'
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                out.write(f'gitdir: {git_dir}\n')
            os.replace(tmp, path / '.git')
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def new_branch(self, name, branch):
        """A worktree on ``branch`` reset to the latest remote base branch."""
        self._fetch()
        path = self.path(name)
        self._fresh(path)
        self._add(path, '-B', branch, f'origin/{self.base_branch}')
        return path

    def existing_branch(self, name, branch):
        """A worktree on ``branch`` at its pushed head."""
        self._fetch(f'+refs/heads/{branch}:refs/remotes/origin/{branch}')
        path = self.path(name)
        self._fresh(path)
        self._add(path, '-B', branch, f'origin/{branch}')
        return path

    def base_copy(self, name):
        """A disposable worktree detached at the latest remote base branch, for a read-only
        turn such as the readiness check; removed with :meth:`remove`."""
        self._fetch()
        path = self.path(name)
        self._fresh(path)
        self._add(path, '--detach', f'origin/{self.base_branch}')
        return path

    def base_head(self):
        """The commit of the latest remote base branch: the base an issue's step starts from,
        part of the key of the supervisor's retries (#182)."""
        self._fetch()
        return self._git('rev-parse', f'origin/{self.base_branch}').strip()

    def commit_copy(self, name, commit, branch=None):
        """A disposable worktree detached at ``commit``, for a read-only turn of the conclave
        (#141); removed with :meth:`remove`. ``branch``: the PR branch to fetch with the base,
        where the commit is."""
        refs = [f'+refs/heads/{branch}:refs/remotes/origin/{branch}'] if branch else []
        self._fetch(*refs)
        path = self.path(name)
        self._fresh(path)
        self._add(path, '--detach', commit)
        return path

    def pending_diff(self, name, commit):
        """What worktree ``name`` holds beyond ``commit`` (#141): ``git diff`` of the tracked
        files against it, then each new file git does not ignore, in name order, as a diff
        that adds it with its content (``_new_file_diff``): the members cannot read it in the
        checkout of the commit, and a change to it changes the diff and its hash. ``''`` when
        the worktree does not exist; nothing is written to it."""
        path = self.path(name)
        if not path.is_dir():
            return ''
        diff = self._git('diff', '--no-color', commit, cwd=path)
        new = [n for n in self._git('ls-files', '--others', '--exclude-standard', '-z',
                                    cwd=path).split('\0') if n]
        for new_name in sorted(new):
            if diff and not diff.endswith('\n'):
                diff += '\n'
            diff += _new_file_diff(path, new_name)
        return diff

    def save_evidence(self, name, text):
        """Write ``text`` as file ``name`` of the dispatcher's logs (``<state_dir>/logs``, next to
        the worktrees), and return its path: the uncommitted changes of an agent that stopped,
        kept as evidence when a conclave restarts its step from the published commit (#142).
        Bytes are written as they are (a patch, #374), a string in UTF-8."""
        logs = self.root.parent / 'logs'
        logs.mkdir(parents=True, exist_ok=True)
        path = logs / name
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding='utf-8')
        return path

    def keep_work(self, path, commit, name):
        """Save the uncommitted work a writing turn left in ``path`` when it timed out (#374):
        everything ``git add -A`` would stage, new files included, as a patch against ``commit``
        that ``git apply`` takes (binary files included), written as evidence ``name``
        (:meth:`save_evidence`). Nothing is committed, and the index of ``path`` is untouched.
        The patch stays bytes from here to :meth:`apply_work`, never decoded: line ends (CRLF)
        and text that is not UTF-8 come back as they were. Returns ``(file, stats)``, ``stats``
        the ``(path, added, removed)`` of each file (``None`` counts for a binary one), or None
        when the worktree holds nothing beyond ``commit``."""
        tree = self.tree(path)
        if tree == self.commit_tree(path, commit):
            return None
        patch = self._git('diff', '--binary', '--full-index', '--no-color', '--no-renames',
                          '--no-ext-diff', '--no-textconv', '--src-prefix=a/', '--dst-prefix=b/',
                          commit, tree, cwd=path, binary=True)
        return self.save_evidence(name, patch), self.patch_stats(path, patch)

    def patch_stats(self, path, patch):
        """The ``(path, added, removed)`` of each file of ``patch`` (bytes), as ``git apply
        --numstat`` reads it in ``path`` without applying it; ``None`` counts for a binary
        file. A path that is not UTF-8 is shown with replacement characters."""
        out = self._git('apply', '--numstat', '-z', '-', cwd=path, stdin=patch, binary=True)
        return parse_numstat(out.decode('utf-8', 'replace'))

    def take_work(self, name):
        """The patch :meth:`keep_work` saved as ``name`` for the retry of its step (#374), as
        bytes, or None. It is taken once: the file is renamed ``<name>.used-<time>``, so that a
        later run of the step does not apply it again, and stays in the logs as evidence."""
        path = self.root.parent / 'logs' / name
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return None
        path.rename(path.with_name(f'{name}.used-{time.strftime("%Y%m%dT%H%M%S")}'))
        return data

    def apply_work(self, path, patch):
        """``(applied, error)``: apply ``patch`` (:meth:`keep_work`, bytes) to the worktree
        ``path``, without staging or committing anything. ``git apply`` applies all of it or
        nothing. A patch that does not apply as it is, because the base moved since it was
        saved (#475), is merged three ways (``git apply --3way``) in a separate index, from the
        blobs it records: when the merge is clean its result is applied to ``path``, otherwise
        nothing is, and the error is the one of the plain ``git apply``."""
        done = self._git_run('apply', '--whitespace=nowarn', '-', cwd=path, stdin=patch,
                             check=False, binary=True)
        out = done.stdout.decode('utf-8', 'replace')
        error = (done.stderr.strip() or out.strip())[:500]
        if done.returncode == 0:
            return True, error
        merged = self._three_way(path, patch)
        if merged is None:
            return False, error
        again = self._git_run('apply', '--whitespace=nowarn', '-', cwd=path, stdin=merged,
                              check=False, binary=True)
        return (True, '') if again.returncode == 0 else (False, error)

    def _three_way(self, path, patch):
        """``patch`` merged three ways onto the HEAD of ``path`` (#475), as a patch against it
        that ``git apply`` takes, or None when the merge leaves conflicts or fails. The merge
        runs in a temporary index: neither the worktree nor its index is touched."""
        with self.temp_dir('devloop-3way-') as tmp:
            env = {'GIT_INDEX_FILE': str(Path(tmp) / 'index')}
            if self._git_run('read-tree', 'HEAD', cwd=path, env=env,
                             check=False).returncode != 0:
                return None
            if self._git_run('apply', '--3way', '--cached', '--whitespace=nowarn', '-',
                             cwd=path, stdin=patch, env=env, check=False,
                             binary=True).returncode != 0:
                return None
            done = self._git_run('diff', '--cached', '--binary', '--full-index', '--no-color',
                                 '--no-renames', '--no-ext-diff', '--no-textconv',
                                 '--src-prefix=a/', '--dst-prefix=b/', 'HEAD', cwd=path,
                                 env=env, check=False, binary=True)
            return done.stdout if done.returncode == 0 and done.stdout else None

    def review_copy(self, path, reviewer=None):
        """``(name, path)`` of a disposable worktree for a reviewer, detached at the HEAD of
        ``path`` and sharing its refs, so that ``origin/<base>`` resolves. What the reviewer and
        its tests write lands in the copy, which is removed with :meth:`remove`, not in
        ``path``. ``reviewer``: the key of the reviewer, for a copy of its own when several
        review the same worktree at once (#176)."""
        name = f'{Path(path).name}-review' + (f'-{reviewer}' if reviewer else '')
        copy = self.path(name)
        self._fresh(copy)
        self._add(copy, '--detach', self.head(path))
        return name, copy

    def base_instructions(self, path, head=None, saved=None):
        """Before a turn that judges or fixes a PR in the worktree ``path`` (#759): every
        instruction file of the agent CLIs (``instruction_file``), at any depth, as it is in the
        base commit of the branch, the merge base of ``head`` (by default HEAD) with
        ``origin/<base>``, in the index and on disk (:meth:`_set_instructions`): the CLIs load
        the instructions of the base, and a change of the PR to them stays data of its diff. One
        that the base has as a link is written on disk as a file with the content its link leads
        to in the base itself, since the target may be a file the PR changes; one whose link
        leads out of the base, or nowhere, is left off the disk. ``saved``: what to set back
        after the turn (:meth:`saved_instructions`), by default the index of now. Returns what
        :meth:`head_instructions` takes after the turn: ``head``, ``saved`` and the instruction
        files on disk as the turn finds them (:meth:`_instructions_on_disk`)."""
        head = head or self.head(path)
        saved = self.saved_instructions(path) if saved is None else saved
        base = self.branch_base(path, head)
        entries = self._commit_instructions(path, base)
        self._set_instructions(path, entries)
        self._resolve_links(path, base, sorted(name for name, (mode, _) in entries.items()
                                               if mode == '120000'))
        return head, saved, self._instructions_on_disk(path)

    def head_instructions(self, path, state):
        """After the turn :meth:`base_instructions` prepared (``state``): the instruction files
        the turn changed, wrote or removed on disk (in name order), those git ignores and those
        of a repository nested in the worktree included,
        then every instruction file of ``path`` set back as the turn found it (``saved``), in
        the index and on disk, whatever the turn did. The commits the turn made on ``head`` that
        touch an instruction file are taken back first, their changes left in the index and on
        disk (:meth:`_recompose`): no commit after the turn holds the version of the base."""
        head, saved, before = state
        after = self._instructions_on_disk(path)
        changed = sorted(name for name in set(before) | set(after)
                         if before.get(name) != after.get(name))
        self._recompose(path, head)
        self._set_instructions(path, saved)
        return changed

    def _instructions_on_disk(self, path):
        """``{name: what}`` of the instruction files of ``path`` that the index has or that are
        on disk, those git ignores and those of a nested repository too
        (:meth:`_listed_instructions`), but none under ``CLI_CONFIG``: a link with its target, a
        file with its executable bit and the SHA-256 of its content, read without following a
        link, ``elsewhere`` beyond a link in its path, ``unreadable`` with the error of its
        read, or ``other`` with its type. One that is missing is left out. Read from the disk,
        not the index: valid in the middle of a merge too."""
        root = os.path.realpath(path)
        found = {}
        for name in self._listed_instructions(path):
            target = os.path.join(root, name)
            if os.path.realpath(os.path.dirname(target)) != os.path.dirname(target):
                found[name] = ('elsewhere',)
                continue
            try:
                info = os.lstat(target)
                if stat.S_ISLNK(info.st_mode):
                    found[name] = ('link', os.readlink(target))
                elif stat.S_ISREG(info.st_mode):
                    digest = hashlib.sha256()
                    fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    with os.fdopen(fd, 'rb') as handle:
                        for chunk in iter(lambda: handle.read(1 << 16), b''):
                            digest.update(chunk)
                    found[name] = ('file', bool(info.st_mode & 0o111), digest.hexdigest())
                else:
                    found[name] = ('other', stat.S_IFMT(info.st_mode))
            except FileNotFoundError:
                continue
            except OSError as exc:
                found[name] = ('unreadable', exc.errno)
        return found

    def _listed_instructions(self, path):
        """The instruction files of the index of ``path`` and the new files on disk, those git
        ignores too, but none under ``CLI_CONFIG``, which the sparse checkout leaves out: the
        union of :meth:`_instruction_inventory`."""
        listed, nested = self._instruction_inventory(path)
        return listed | nested

    def _instruction_inventory(self, path):
        """``(listed, nested)``: the instruction files of ``path`` that git lists, those of the
        index and the new files on disk, those it ignores too; and those on disk in a repository
        nested in the worktree, which git lists as one entry without its files: a new one
        (``ls-files --others``, ignored or not) or a submodule of the index. None under
        ``CLI_CONFIG``, which the sparse checkout leaves out."""
        listed, nested = set(), set()
        for line in self._git('ls-files', '-s', '-z', cwd=path).split('\0'):
            info, _, name = line.partition('\t')
            if not name or cli_config_path(name):
                continue
            if info.split()[:1] == ['160000']:
                nested |= self._nested_instructions(path, name)
            elif instruction_file(name):
                listed.add(name)
        for name in self._git('ls-files', '-z', '--others', cwd=path).split('\0'):
            if not name or cli_config_path(name):
                continue
            if name.endswith('/'):
                nested |= self._nested_instructions(path, name)
            elif instruction_file(name):
                listed.add(name)
        return listed, nested

    @staticmethod
    def _nested_instructions(path, directory):
        """The instruction files on disk under ``directory`` of the worktree ``path``, a
        repository nested in it, at any depth, its own nested ones included: files, links and
        entries of any other type, read without following a link, and none in a ``.git``
        directory. Nothing when a link in the path of ``directory`` leads elsewhere."""
        root = os.path.realpath(path)
        top = os.path.join(root, directory.strip('/'))
        if os.path.realpath(top) != top:
            return set()
        found = set()
        for current, dirs, files in os.walk(top):
            for entry in dirs + files:
                if instruction_file(entry):
                    found.add(os.path.relpath(os.path.join(current, entry), root))
            dirs[:] = [entry for entry in dirs if entry != '.git']
        return found

    def saved_instructions(self, path):
        """``{name: (mode, object)}`` of the instruction files in the index of ``path`` (stage
        0), but none under ``CLI_CONFIG``: what :meth:`head_instructions` sets back, a merge in
        progress included (a sync), whose index may hold a version that HEAD does not."""
        saved = {}
        for line in self._git('ls-files', '-s', '-z', cwd=path).split('\0'):
            info, _, name = line.partition('\t')
            fields = info.split()
            if (len(fields) == 3 and fields[2] == '0' and instruction_file(name)
                    and not cli_config_path(name)):
                saved[name] = (fields[0], fields[1])
        return saved

    def _commit_instructions(self, path, commit):
        """``{name: (mode, object)}`` of the instruction files of ``commit``, but none under
        ``CLI_CONFIG``."""
        entries = {}
        for line in self._git('ls-tree', '-r', '-z', commit, cwd=path).split('\0'):
            info, _, name = line.partition('\t')
            fields = info.split()
            if (len(fields) == 3 and fields[1] == 'blob' and instruction_file(name)
                    and not cli_config_path(name)):
                entries[name] = (fields[0], fields[2])
        return entries

    def _recompose(self, path, head):
        """Take back the commits made on ``head`` in ``path`` when one of them touches an
        instruction file (#759): HEAD goes back to ``head``, and what they committed stays in
        the index and on disk, for the commit of the dispatcher. Nothing during a merge (a
        sync, which fails anyway when HEAD moved) or when HEAD is still ``head``."""
        if self.head(path) == head or self.merge_head(path) is not None:
            return
        out = self._git('log', '-m', '--format=', '--name-only', '-z', '--no-renames',
                        f'{head}..HEAD', cwd=path)
        if any(instruction_file(name.strip('\n')) for name in out.split('\0')
               if name.strip('\n')):
            self._git('reset', '-q', '--soft', head, cwd=path)

    def _set_instructions(self, path, entries):
        """Set every instruction file of the worktree ``path`` as ``entries`` (``{name: (mode,
        object)}``) has it, in the index and on disk: those of ``entries``, of the index and the
        new files, those git ignores too, but none under ``CLI_CONFIG``, which the sparse
        checkout leaves out, and those of a repository nested in it. One that ``entries`` lacks
        leaves the index and the disk; on disk only a file or a link is removed, and none that a
        link in its path leads elsewhere."""
        listed, nested = self._instruction_inventory(path)
        current = listed | nested
        if entries:
            names = sorted(entries)
            self._git('update-index', '-z', '--index-info', cwd=path,
                      stdin=''.join(f'{entries[name][0]} {entries[name][1]}\t{name}\0'
                                    for name in names))
            self._git('checkout-index', '-f', '-z', '--stdin', cwd=path,
                      stdin=''.join(f'{name}\0' for name in names))
        gone = sorted(current - set(entries))
        # Those of a nested repository are never in the index, and git refuses a path in a
        # submodule.
        indexed = [name for name in gone if name in listed]
        if indexed:
            self._git('rm', '-q', '-f', '--cached', '--ignore-unmatch', '--', *indexed,
                      cwd=path, env={'GIT_LITERAL_PATHSPECS': '1'})
        for name in gone:
            self._unlink_instruction(path, name)

    @staticmethod
    def _unlink_instruction(path, name):
        """Remove the file or link ``name`` of the worktree ``path``, unless a link in its path
        leads elsewhere. Whether it was there to remove."""
        root = os.path.realpath(path)
        target = os.path.join(root, name)
        if os.path.realpath(os.path.dirname(target)) != os.path.dirname(target):
            return False
        if os.path.islink(target) or os.path.isfile(target):
            os.unlink(target)
            return True
        return False

    def _resolve_links(self, path, commit, names):
        """Write on disk, in the worktree ``path``, each instruction file of ``names``, a link in
        ``commit``, as a file with the content its link leads to in ``commit`` itself (``git
        cat-file --follow-symlinks``), or leave it off the disk when the link leads out of
        ``commit``, to a directory or nowhere. The index keeps the link."""
        root = os.path.realpath(path)
        for name in names:
            out = self._git('cat-file', '--batch', '--follow-symlinks', cwd=path,
                            stdin=f'{commit}:{name}\n'.encode('utf-8'), binary=True)
            header, _, rest = out.partition(b'\n')
            fields = header.split()
            if not self._unlink_instruction(path, name):
                continue
            if len(fields) == 3 and fields[1] == b'blob':
                fd = os.open(os.path.join(root, name),
                             os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
                with os.fdopen(fd, 'wb') as handle:
                    handle.write(rest[:int(fields[2])])

    def pristine(self, path, head, outputs=()):
        """Whether ``path`` is still at commit ``head``, with no change and no new file, not
        even an ignored one. ``outputs``: what the step that prepares a worktree produces
        (#696, ``[prepare] outputs``): a new file git ignores under one of them is admitted;
        a tracked file changed, or a new file git does not ignore, under them too, is not."""
        if self.head(path) != head:
            return False
        out = self._git('status', '--porcelain', '-z', '--ignored', '--untracked-files=all',
                        cwd=path)
        return all(entry.startswith('!! ') and prepared_output(entry[3:], outputs)
                   for entry in out.split('\0') if entry)

    def remove(self, name):
        """Remove worktree ``name`` after collecting evidence. Return None on removal, or a
        short description if moved aside or cleanup fails. A failure must not fail a step."""
        path = self.path(name)
        kept = None
        try:
            if self._read_only is not None:
                raise WorkspaceError('the workspace is read-only')
            self.forget_prepared(path)
            kept = self._discard(path, 'removed')
            self._git('worktree', 'prune', check=False)
            if os.path.lexists(path):
                raise WorkspaceError('it is still on disk')
        except (OSError, WorkspaceError, UnicodeError) as exc:
            result = (f'moved aside to {kept} (cleanup failed: {exc})' if kept is not None else
                      f'could not be removed: {exc}')
            self._alert(f'ALERT: worktree {path} {result}')
            return result
        return f'moved aside to {kept}' if kept is not None else None

    def names(self):
        if not self.root.exists():
            return []
        # The moved directories are evidence and must survive another cleanup.
        return sorted(p.name for p in self.root.iterdir()
                      if not p.match(KEPT_WORKTREE))

    def kept_paths(self):
        """The retained worktree directories that need the operator's inspection."""
        return sorted(path for path in self.root.glob(KEPT_WORKTREE)
                      if stat.S_ISDIR(path.lstat().st_mode))

    def head(self, path):
        return self._git('rev-parse', 'HEAD', cwd=path).strip()

    def has_changes(self, path):
        """Whether ``commit_all`` would commit a different tree, leaving the real index alone."""
        return self.tree(path) != self.commit_tree(path, 'HEAD')

    def diff_stat(self, path):
        return self._git('diff', '--stat', f'origin/{self.base_branch}...HEAD', cwd=path)

    def changed_files(self, path, since=None, until='HEAD'):
        """Paths added, changed or deleted from commit ``since`` to commit ``until`` (by default
        HEAD), or, without ``since``, on the branch of ``until`` with respect to the base
        branch: the difference of the two trees."""
        span = f'{since}..{until}' if since else f'origin/{self.base_branch}...{until}'
        # -z: without it git quotes unusual names ("\303\251", tabs, newlines), which would hide
        # them from a prefix check.
        out = self._git('diff', '--name-only', '-z', '--no-renames', span, cwd=path)
        return [name for name in out.split('\0') if name]

    def branch_base(self, path, commit):
        """The merge base of ``commit`` with ``origin/<base>`` as last fetched. Saved with a push
        kept for a retry (advisory GHSA-3xpr-v9h8-27jh), so the checks compare the same trees."""
        return self._git('merge-base', commit, f'origin/{self.base_branch}', cwd=path).strip()

    def binary_files(self, path, since, until='HEAD'):
        """The paths added or changed from ``since`` to ``until`` whose content git sees as
        binary (#627): ``-`` for the lines of ``--numstat``. Deleted files are excluded."""
        out = self._git('diff', '--numstat', '-z', '--no-renames', '--diff-filter=d',
                        f'{since}..{until}', cwd=path)
        return [name for name, added, removed in parse_numstat(out)
                if added is None and removed is None]

    def worktree_changes(self, path):
        """Every path in which the content of ``path`` now differs from its merge base with
        ``origin/<base>`` (#169): the branch's commits, the index, unstaged changes and new files
        git does not ignore, deleted files included."""
        base = self._git('merge-base', 'HEAD', f'origin/{self.base_branch}', cwd=path).strip()
        tracked = self._git('diff', '--name-only', '-z', '--no-renames', base, cwd=path)
        new = self._git('ls-files', '--others', '--exclude-standard', '-z', cwd=path)
        return sorted({name for name in (tracked + '\0' + new).split('\0') if name})

    def missing_files(self, path, names):
        """The ``names`` (relative paths) that are not a regular file in the worktree ``path``:
        absent, a directory or a symlink (#210)."""
        root = Path(path)
        return [name for name in names
                if (root / name).is_symlink() or not (root / name).is_file()]

    def test_modules(self, path):
        """The names of the ``tests/test_*.py`` files in ``path``."""
        tests = Path(path) / 'tests'
        return sorted(p.name for p in tests.glob('test_*.py') if p.is_file())

    def review_diff(self, branch):
        """``(base, head, changes)`` for the review policy: the latest base branch commit, the
        pushed head of ``branch``, and every path of the branch's full diff against the base
        (from their merge base, as GitHub shows it).

        ``changes`` holds one ``{path, links}`` per path: added, modified and deleted files,
        and both the old and the new path of a rename (renames are not detected). ``links``
        holds the target of the path on each side of the diff where it is a symlink."""
        self._fetch(f'+refs/heads/{branch}:refs/remotes/origin/{branch}')
        base = self._git('rev-parse', f'origin/{self.base_branch}^{{commit}}').strip()
        head = self._git('rev-parse', f'origin/{branch}^{{commit}}').strip()
        out = self._git('diff', '--raw', '-z', '--no-renames', '--no-abbrev', '--no-ext-diff',
                        f'{base}...{head}')
        fields = out.split('\0')
        changes, i = [], 0
        while i < len(fields):
            meta = fields[i]
            if not meta.startswith(':'):
                i += 1
                continue
            old_mode, new_mode, old_sha, new_sha, status = meta[1:].split()[:5]
            # Renames and copies (not requested, but possible) carry two paths.
            count = 2 if status[:1] in ('R', 'C') else 1
            paths = [p for p in fields[i + 1:i + 1 + count] if p]
            i += 1 + count
            links = [self._git('cat-file', 'blob', sha)
                     for mode, sha in ((old_mode, old_sha), (new_mode, new_sha))
                     if mode == '120000' and sha.strip('0')]
            changes += [{'path': p, 'links': links} for p in paths]
        return base, head, changes

    def diff_numstat(self, base, head):
        """Line statistics of the diff from ``base`` to ``head`` (from their merge base, as
        ``review_diff``), for PR grading (ADR 0010, section 5.2): ``[(path, added, removed)]``
        with ``None`` for binary files, without rename detection."""
        out = self._git('diff', '--numstat', '-z', '--no-renames', '--no-ext-diff',
                        '--no-textconv', f'{base}...{head}')
        return parse_numstat(out)

    def diff_blocks(self, base, head, prefix):
        """The changes under ``prefix`` of the diff from ``base`` to ``head`` (from their merge
        base, as ``review_diff``), for a delegated merge (#486): one ``{path, blocks, removed,
        binary, other, added}`` per file, ``blocks`` the text of each run of consecutive added
        lines (a hunk of ``--unified=0`` with no line removed), ``removed`` whether a line was
        removed or changed, or the file deleted, ``binary`` a file git shows as binary,
        ``other`` a change of mode or a path git quotes, ``added`` a file the diff creates
        (#886). Raises WorkspaceError when git cannot tell."""
        out = self._git('diff', '--unified=0', '--no-renames', '--no-ext-diff', '--no-color',
                        '--no-textconv', f'{base}...{head}', '--', prefix)
        files, entry, in_hunk = [], None, False
        for line in out.splitlines():
            if line.startswith('diff --git '):
                rest = line[len('diff --git '):]
                entry = {'path': rest, 'blocks': [], 'removed': False, 'binary': False,
                         'other': True, 'added': False}
                if rest.startswith('a/') and len(rest) % 2 == 1:
                    half = (len(rest) - 1) // 2  # 'a/<path> b/<path>', the same path twice
                    old, new = rest[2:half], rest[half + 3:]
                    if old == new and rest[half:half + 3] == ' b/':
                        entry.update(path=new, other=False)
                files.append(entry)
                in_hunk = False
            elif entry is None:
                continue
            elif line.startswith('@@'):
                in_hunk = True
                entry['blocks'].append('')
            elif in_hunk and line.startswith('+'):
                entry['blocks'][-1] += line[1:] + '\n'
            elif in_hunk and line.startswith('-'):
                entry['removed'] = True
            elif in_hunk:
                continue  # '\ No newline at end of file'
            elif line.startswith('deleted file mode'):
                entry['removed'] = True
            elif line.startswith('new file mode'):
                entry['added'] = True  # a new file (#886)
                if line.split()[-1] != '100644':
                    entry['other'] = True  # a new file that is no plain file
            elif line.startswith(('old mode', 'new mode')):
                entry['other'] = True  # a mode changed
            elif line.startswith(('Binary files', 'GIT binary patch')):
                entry['binary'] = True
        for entry in files:
            entry['blocks'] = [b for b in entry['blocks'] if b]
        return files

    def integrity_diff(self, base, head):
        """The text of the diff from ``base`` to ``head`` (from their merge base, as
        ``review_diff``), with no context line, for the integrity check (#820): only the lines
        the PR adds or removes."""
        return self._git('diff', '--unified=0', '--no-renames', '--no-ext-diff', '--no-color',
                         '--no-textconv', f'{base}...{head}')

    def diff_texts(self, base, head, path):
        """``(old, new)``: the text of ``path`` at the merge base of ``base`` and ``head`` (the
        side ``diff_blocks`` compares from) and at ``head``, each None when it has no such file
        or git cannot read it, for a delegated merge (#944). Raises WorkspaceError when the
        merge base cannot be found."""
        fork = self._git('merge-base', base, head).strip()

        def text(commit):
            out = self._git_run('cat-file', 'blob', f'{commit}:{path}', check=False)
            return out.stdout if out.returncode == 0 else None
        return text(fork), text(head)

    def commit_entry(self, commit, path):
        """``(mode, type)`` of the entry ``path`` of the tree of ``commit``, the entry itself
        and never what a link leads to (mode ``120000``), or None when it has none: the
        reference images (#1061)."""
        out = self._git('ls-tree', '-z', '--full-tree', commit, '--', path)
        for entry in out.split('\0'):
            info, _, name = entry.partition('\t')
            if name == path:
                mode, kind = info.split()[:2]
                return mode, kind
        return None

    def commit_blob(self, commit, path):
        """The bytes of the file ``path`` of ``commit``, or None when git cannot read it: the
        reference images and their index (#1061)."""
        out = self._git_run('cat-file', 'blob', f'{commit}:{path}', check=False, binary=True)
        return out.stdout if out.returncode == 0 else None

    def base_text(self, path):
        """The text of ``path`` on the base branch as last fetched, or None when it has no such
        file: the ADRs a citation of the integrity check names (#820). Raises WorkspaceError when
        git cannot read the base branch or the blob (#1112)."""
        ref = f'origin/{self.base_branch}'
        entry = self.commit_entry(ref, path)
        if entry is None or entry[1] != 'blob':
            return None
        return self._git('cat-file', 'blob', f'{ref}:{path}')

    def base_workflows(self):
        """``{path: text}`` of the GitHub Actions workflows (``.github/workflows/*.yml`` and
        ``*.yaml``) of the base branch as last fetched (#788): empty without any. Raises
        WorkspaceError when they cannot be listed or read."""
        ref = f'origin/{self.base_branch}'
        listed = self._git('ls-tree', '-z', ref, '--', '.github/workflows/')
        files = {}
        for entry in listed.split('\0'):
            info, _, path = entry.partition('\t')
            if info.split()[1:2] == ['blob'] and path.endswith(('.yml', '.yaml')):
                files[path] = self._git('cat-file', 'blob', f'{ref}:{path}')
        return files

    def base_paths(self, old, new):
        """Every path that a commit of the base branch after ``old``, up to ``new``, changed
        (#160): the union over each commit of the first-parent chain of ``new`` back to ``old``
        on its own, so a change later reverted still counts, with both the old and the new path
        of a rename and a merge compared with its first parent, i.e. the net diff it brought to
        the base. The commits of a merged branch are not walked (#179): those that merged the
        base into it would bring back changes the old base already had. Raises WorkspaceError
        when it cannot be listed, e.g. ``old`` is not an ancestor of ``new`` (the base branch was
        rewritten) or a commit is missing."""
        if self._git_run('merge-base', '--is-ancestor', old, new, check=False).returncode:
            raise WorkspaceError(f'{old[:12]} is not an ancestor of {new[:12]}')
        touched = set()
        for line in self._git('rev-list', '--first-parent', '--parents',
                              f'{old}..{new}').splitlines():
            commit, *parents = line.split()
            # A root commit (unrelated history merged in) adds every path it has.
            span = parents[:1] + [commit] if parents else ['--root', '--no-commit-id', commit]
            out = self._git('diff-tree', '-r', '--name-only', '-z', '--no-renames', *span)
            touched.update(name for name in out.split('\0') if name)
        return sorted(touched)

    def first_parents(self, commit, limit):
        """``(sha, subject)`` of the first-parent chain of ``commit``, ``commit`` first, at most
        ``limit`` commits (#459): on the base branch, one per merge or direct push."""
        out = self._git('log', '--first-parent', f'--max-count={int(limit)}', '--format=%H%x00%s',
                        commit)
        return [tuple(line.split('\0', 1)) for line in out.splitlines() if '\0' in line]

    def merge_check(self, base, head):
        """``(clean, files)``: whether ``head`` merges into ``base`` without conflicts, computed
        by git on these two exact commits without touching any worktree (#160), and the files
        git reports in conflict. Disjoint paths do not imply a clean merge: a directory the base
        renamed, where the PR adds a file, is a conflict on the file's location. Raises
        WorkspaceError when git cannot tell (a missing commit, a git without ``merge-tree
        --write-tree``)."""
        _, clean, files = self._merge_tree(base, head)
        return clean, files

    def _merge_tree(self, base, head):
        """``(tree, clean, files)`` of :meth:`merge_check`, with the tree git wrote."""
        for commit in (base, head):
            if self._git_run('rev-parse', '-q', '--verify', f'{commit}^{{commit}}',
                             check=False).returncode:
                raise WorkspaceError(f'{commit[:12]} is not a known commit')
        done = self._git_run('merge-tree', '--write-tree', '--no-messages', '--name-only', '-z',
                             base, head, check=False)
        # The tree written first, then the files in conflict. Exit status 1 means conflicts
        # only with a tree written: git also exits 1 on some errors.
        tree, *rest = done.stdout.split('\0')
        if done.returncode not in (0, 1) or not re.fullmatch(r'[0-9a-f]{40,64}', tree):
            raise WorkspaceError(f'git merge-tree: {done.stderr.strip()[:500]}')
        return tree, done.returncode == 0, sorted({name for name in rest if name})

    def clean_resync(self, branch, head, approved, limit=10):
        """Whether ``head`` differs from ``approved`` only by merges of the base branch that git
        concludes without conflicts (#235): walking back from ``head``, every commit up to
        ``approved`` (at most ``limit``) has exactly two parents, the second a commit of
        ``origin/<base>``, and the very tree ``git merge-tree --write-tree`` writes, without
        conflicts, for its two parents. A merge whose conflicts someone resolved, or any other
        commit, is not. Fetches ``branch`` and the base first. Raises WorkspaceError when git
        cannot tell."""
        return self.resync_merges(branch, head, approved, limit) == []

    def resync_merges(self, branch, head, approved, limit=10):
        """The merges between ``approved`` and ``head`` whose tree git does not write by itself
        (conflicts someone resolved, #458), newest first, when ``head`` differs from
        ``approved`` only by merges of the base branch: walking back from ``head``, every
        commit up to ``approved`` (at most ``limit``) has exactly two parents, the second a
        commit of ``origin/<base>``. ``[]``: every merge is the one git concludes without
        conflicts (``clean_resync``). None when ``head`` is ``approved``, another commit is in
        between, or ``approved`` is not reached. Fetches ``branch`` and the base first. Raises
        WorkspaceError when git cannot tell."""
        self._fetch(f'+refs/heads/{branch}:refs/remotes/origin/{branch}')
        base = f'origin/{self.base_branch}'
        commit, resolved = head, []
        for _ in range(limit):
            if commit == approved:
                return resolved if commit != head else None
            line = self._git('rev-list', '--parents', '-n1', commit).split()
            if len(line) != 3:
                return None
            first, merged = line[1:]
            if self._git_run('merge-base', '--is-ancestor', merged, base,
                             check=False).returncode:
                return None
            tree, clean, _ = self._merge_tree(first, merged)
            if not clean or tree != self._git('rev-parse', f'{commit}^{{tree}}').strip():
                resolved.append(commit)
            commit = first
        return None

    def contains_base(self, path):
        """Whether the branch in ``path`` already contains ``origin/<base>`` as last fetched."""
        return self._git('rev-list', '--count', f'HEAD..origin/{self.base_branch}',
                         cwd=path).strip() == '0'

    def start_merge(self, path, author=None):
        """Merge ``origin/<base>`` into the branch in ``path`` without committing.

        Returns None when the branch already contains the base (nothing to merge), otherwise
        the files left in conflict (possibly none). The merge stays in progress, with
        ``MERGE_HEAD`` set, so that :meth:`commit_all` concludes it with a merge commit.
        ``author`` (``{name, email}``) is the identity git requires even to start a merge, as
        in :meth:`commit_all`."""
        base = f'origin/{self.base_branch}'
        if self.contains_base(path):
            return None
        target = self._git('rev-parse', base, cwd=path).strip()
        # Exit status 1 means conflicts: the outcome is read from MERGE_HEAD and the index.
        done = self._git_run('merge', '--no-commit', '--no-ff', target, cwd=path, check=False,
                             env=_identity_env(author))
        if self.merge_head(path) != target:
            detail = (done.stderr.strip() or done.stdout.strip())[:500]
            raise WorkspaceError(f'git merge {base}: the merge did not start'
                                 + (f': {detail}' if detail else ''))
        return self._unmerged(path)

    def _unmerged(self, path):
        """The paths of the index of ``path`` still unmerged (in conflict)."""
        out = self._git('diff', '--name-only', '-z', '--diff-filter=U', cwd=path)
        return sorted({name for name in out.split('\0') if name})

    def cli_config_conflict(self, path, name):
        """Whether merge conflict ``name`` touches CLI configuration (GHSA-3xpr-v9h8-27jh)."""
        if cli_config_path(name):
            return True
        stem, sep, side = name.rpartition('~')
        if stem not in CLI_CONFIG or not sep or not side or '/' in side:
            return False
        # Git renames one side of a file/directory conflict. A literal name from either tree
        # (such as .agents~examples) is an ordinary path. Resolve it in the tree so gitlinks
        # count even when the linked commit is absent from this repository.
        return all(self._git_run('rev-parse', '--verify', '--quiet', f'{rev}:{name}', cwd=path,
                                 check=False).returncode != 0 for rev in ('HEAD', 'MERGE_HEAD'))

    def merge_head(self, path):
        """The commit being merged into ``path``, or None when no merge is in progress."""
        return self._git('rev-parse', '-q', '--verify', 'MERGE_HEAD', cwd=path,
                         check=False).strip() or None

    def stage_merge(self, path):
        """Register in the index of ``path`` the resolution the agent left in the worktree,
        when a merge is in progress (#662): everything ``git add -A`` stages, so that a file the
        agent deleted leaves the index. A file the local tests create again afterwards is then
        an untracked file, which ``.gitignore`` excludes from the commit, and no longer an
        unmerged path that ``git add -A`` would put back. Returns None without a merge in
        progress, otherwise the paths still unmerged after it."""
        if self.merge_head(path) is None:
            return None
        self._git(*ADD_ALL, cwd=path)
        return self._unmerged(path)

    def restored_files(self, path, since, until):
        """The paths that ``origin/<base>`` deleted in its commits not reachable from ``since``
        and that commit ``until`` still has, while the base does not (#662): files the base
        removed and the branch puts back, for instance a conflict resolved by keeping the
        branch's version of a file the base took out of the index."""
        base = f'origin/{self.base_branch}'
        out = self._git('log', '--diff-filter=D', '--name-only', '-z', '--no-renames',
                        '--format=', f'{since}..{base}', cwd=path)
        deleted = {name.strip('\n') for name in out.split('\0')} - {''}
        if not deleted:
            return []
        out = self._git('diff', '--name-only', '-z', '--no-renames', '--diff-filter=A', base,
                        until, cwd=path)
        return sorted(deleted & {name for name in out.split('\0') if name})

    def base_commits(self, path, name, limit=5):
        """``<short sha> <subject>`` of the base-branch commits, not yet on the branch, that
        changed ``name``: the ones that brought the conflict."""
        out = self._git('log', f'-n{limit}', '--format=%h %s', f'HEAD..origin/{self.base_branch}',
                        '--', name, cwd=path)
        return [line for line in out.splitlines() if line.strip()]

    def conflict_markers(self, path, names):
        """The files among ``names`` that still contain conflict markers."""
        left = []
        for name in names:
            try:
                data = (Path(path) / name).read_bytes()
            except (FileNotFoundError, IsADirectoryError):
                continue  # resolved by deleting it
            if _CONFLICT_MARKER.search(data):
                left.append(name)
        return left

    def tree(self, path):
        """The tree :meth:`commit_all` would commit now in ``path``: everything ``git add -A``
        stages, written from a copy of the index, so that the real index, a merge in progress
        included, stays as it is. The copy keeps the modification time of the index: git reads
        again the files racily clean against it (#627, R3-1), and a copy with a later time would
        take a same-size change made in the tick of the index for unchanged. The copy is in
        :meth:`temp_dir`, not in the system's ``/tmp`` (#787)."""
        index = Path(path) / self._git('rev-parse', '--git-path', 'index', cwd=path).strip()
        with self.temp_dir('devloop-index-') as tmp:
            copy = Path(tmp) / 'index'
            if index.exists():
                shutil.copy2(index, copy)
            env = {'GIT_INDEX_FILE': str(copy)}
            if not index.exists():
                self._git('read-tree', 'HEAD', cwd=path, env=env)
            self._git(*ADD_ALL, cwd=path, env=env)
            return self._git('write-tree', cwd=path, env=env).strip()

    def commit_tree(self, path, commit):
        """The tree of ``commit``."""
        return self._git('rev-parse', f'{commit}^{{tree}}', cwd=path).strip()

    def tree_changes(self, path, old, new):
        """The paths whose content differs between the trees ``old`` and ``new`` (#627): the
        files a test command changed, given :meth:`tree` before and after it."""
        out = self._git('diff-tree', '-r', '--name-only', '-z', '--no-renames', old, new,
                        cwd=path)
        return sorted(name for name in out.split('\0') if name)

    def commit_all(self, path, message, author=None):
        """Commit everything; ``author`` (``{name, email}``) is both author and committer."""
        self._git(*ADD_ALL, cwd=path)
        self._git('commit', '-F', '-', cwd=path, stdin=message, env=_identity_env(author))
        return self.head(path)

    def push(self, path, branch, *, replace=False, auth=None, commit=None, lease=None):
        """Push ``commit``, by default HEAD; ``replace`` overwrites a stale devloop branch left
        by an earlier attempt. The dispatcher passes the commit its checks verified (advisory
        GHSA-3xpr-v9h8-27jh), so that what it pushes is that commit whatever HEAD is.
        ``lease``: the commit the branch must still be at on the remote, '' for a branch that
        must not exist (``--force-with-lease``, #1160), read before with :meth:`remote_head`: a
        branch that moved meanwhile is not overwritten, and the push fails.

        With ``auth`` (``{url, token}``) the push goes over HTTPS with that token only, and the
        token travels in the environment of this one command, never in a config file or on the
        command line. No other credential can take part: URL rewrites are refused, only the
        HTTPS transport is allowed, and credential helpers, askpass programs and preconfigured
        authentication headers are disabled (``app_auth_env``, the same of the fetches, #716).

        A push that fails for a transient error of the remote (``transient_push``, #645) raises
        ``TransientPushError``; any other failure a ``WorkspaceError``."""
        remote, env, unset = self._push_remote(path, auth)
        force = ([f'--force-with-lease=refs/heads/{branch}:{lease}'] if lease is not None
                 else ['--force'] if replace else [])
        try:
            self._git('push', *force, remote, f'{commit or "HEAD"}:refs/heads/{branch}',
                      cwd=path, env=env, unset=unset)
        except WorkspaceError as exc:
            if transient_push(exc):
                raise TransientPushError(str(exc)) from exc
            raise

    def remote_head(self, path, branch, *, auth=None):
        """The commit of ``branch`` on the remote of the pushes, read from worktree ``path``
        with the credentials of a push (``auth``, :meth:`push`), '' when the remote has no such
        branch (#1160). A transient error of the remote raises ``TransientPushError``, any other
        failure a ``WorkspaceError``."""
        remote, env, unset = self._push_remote(path, auth)
        ref = f'refs/heads/{branch}'
        try:
            out = self._git('ls-remote', remote, ref, cwd=path, env=env, unset=unset)
        except WorkspaceError as exc:
            if transient_push(exc):
                raise TransientPushError(str(exc)) from exc
            raise
        for line in out.splitlines():
            sha, _, name = line.partition('\t')
            if name.strip() == ref:
                return sha.strip()
        return ''

    def _push_remote(self, path, auth):
        """``(remote, env, unset)`` of a git command that talks to the remote of the pushes:
        ``origin``, or with ``auth`` its URL with that token only, after the refusal of the URL
        rewrites that match it."""
        if not auth:
            return 'origin', None, ()
        remote = auth['url']
        self._refuse_rewrites(path, remote)
        return remote, app_auth_env(remote, auth['token']), APP_AUTH_UNSET

    def _refuse_rewrites(self, path, url, action='push'):
        """A ``url.<base>.insteadOf`` or ``pushInsteadOf`` rule matching ``url`` could send the
        push, or the fetch (#716), elsewhere, for example over SSH with a personal key."""
        out = self._git('config', '--null', '--get-regexp', _REWRITES, cwd=path, check=False)
        key = rewrite_of(out, url)
        if key:
            raise WorkspaceError(f'git config {key} rewrites {url}: refusing to {action} with '
                                 'credentials other than the app token')

    def run_tests(self, path, command, timeout):
        """``(passed, output_tail)`` for the project test command in ``path``. With an agent
        user (#415) the command runs as that user, and git trusts ``path``, which belongs to the
        dispatcher's user (#500, ``AgentUser.git_env``). The identities of the failed tests,
        read from the whole output, are kept for ``failed_cases`` (#459). Python writes no
        bytecode (``NO_BYTECODE``, #660). The tail is ``command_output_tail``: each line cut, and
        at most its lines and characters, the failures first (#1122). The failed Jest suites,
        read from the whole output too, are kept for ``failed_suites`` (#1201)."""
        self._failed[str(path)] = None
        self._suites[str(path)] = None
        done = self._run_command(path, command, timeout)
        if done is None:
            return False, f'Test command timed out after {timeout}s'
        output = (done.stdout + '\n' + done.stderr).strip()
        tail = command_output_tail(output)
        self._failed[str(path)] = [] if done.returncode == 0 else failed_cases(output)
        if done.returncode != 0:
            self._suites[str(path)] = failed_suites(output, path)
        return done.returncode == 0, tail

    def prepare_stamp(self, path, command, inputs):
        """The fingerprint of the step that prepares ``path`` (#696): the SHA-256 of
        ``command`` and of the content of each of ``inputs``, relative paths in the worktree. A
        file that is missing, a link or anything but a regular file counts as such, read
        without following a link and without waiting on a pipe: what an agent left there is
        only hashed, never opened beyond its own entry."""
        digest = hashlib.sha256(command.encode('utf-8'))
        for name in inputs:
            digest.update(b'\0' + name.encode('utf-8') + b'\0')
            try:
                fd = os.open(Path(path) / name,
                             os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError as exc:
                digest.update(f'missing:{exc.errno}'.encode())
                continue
            with os.fdopen(fd, 'rb') as fh:
                if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                    digest.update(b'not a regular file')
                    continue
                digest.update(b'file:' + hashlib.sha256(fh.read()).hexdigest().encode())
        return digest.hexdigest()

    def prepared(self, path):
        """The ``prepare_stamp`` with which ``path`` was last prepared (#696), or None: never
        since the worktree was created."""
        return self._prepared.get(str(path))

    def mark_prepared(self, path, stamp):
        """Record that the step prepared ``path`` with the fingerprint ``stamp`` (#696)."""
        self._prepared[str(path)] = stamp

    def forget_prepared(self, path):
        """Forget that ``path`` was prepared (#696): the next turn or test there runs the step
        again. When the worktree is created again or removed, and after any removal of its
        regenerable directories (#1255), even a partial one."""
        self._prepared.pop(str(path), None)

    def regenerable_dirs(self, path, patterns):
        """The directories of worktree ``path`` that ``patterns`` (``[prepare] regenerable``,
        #1255) name and that may be removed, relative and ending in ``/``, sorted. Read only.
        A ``*`` matches within one segment; every segment must be a directory itself, never a
        link, so that nothing outside the worktree is named. A directory is kept out when git
        tracks a file under it, or when anything under it is not ignored by git (``git status
        --ignored`` shows only ``!!`` there), or when it lies under another one listed."""
        root = Path(path)
        found = []
        for pattern in patterns:
            level = [()]
            for part in pattern.rstrip('/').split('/'):
                deeper = []
                for parts in level:
                    base = root.joinpath(*parts)
                    if '*' in part:
                        try:
                            names = sorted(n for n in os.listdir(base)
                                           if fnmatch.fnmatchcase(n, part))
                        except OSError:
                            names = []
                    else:
                        names = [part]
                    deeper += [parts + (name,) for name in names
                               if _real_directory(base / name)]
                level = deeper
            found += ['/'.join(parts) + '/' for parts in level]
        found = sorted(set(found))
        found = [d for d in found if not any(d != o and d.startswith(o) for o in found)]
        return [d for d in found if self._only_ignored(path, d)]

    def _only_ignored(self, path, rel):
        """Whether directory ``rel`` of worktree ``path`` holds something and only what git
        ignores: no tracked file, no file git would add."""
        if self._git('ls-files', '-z', '--', rel, cwd=path):
            return False
        out = self._git('status', '--porcelain', '-z', '--ignored', '--untracked-files=normal',
                        '--', rel, cwd=path)
        entries = [entry for entry in out.split('\0') if entry]
        return bool(entries) and all(entry.startswith('!! ') for entry in entries)

    def remove_regenerable(self, path, rel):
        """Remove the directory ``rel`` of worktree ``path``, one of ``regenerable_dirs``
        (#1255), checked again to be a directory and not a link right before. The worktree is
        then no longer prepared (``forget_prepared``), even when the removal fails half way.
        Raises WorkspaceError or OSError."""
        try:
            if self._read_only is not None:
                raise WorkspaceError('the workspace is read-only')
            target = Path(path) / rel.rstrip('/')
            if not _real_directory(target):
                raise WorkspaceError(f'{rel} is no longer a directory of {Path(path).name}')
            self._rmtree(target)
        finally:
            self.forget_prepared(path)

    def run_prepare(self, path, command, timeout, cache):
        """``(passed, output_tail)`` of the step that prepares ``path`` (#696), as the test
        command runs (``run_tests``): the same user and environment, with ``timeout``. Its cache
        is ``cache``, a directory of the user that runs it, outside the worktrees and the
        ``state_dir``, which the command gets as ``DEVLOOP_PREPARE_CACHE`` and which is created,
        as that user, before it runs."""
        script = 'mkdir -p -- "$DEVLOOP_PREPARE_CACHE" && ' + command
        done = self._run_command(path, script, timeout, {PREPARE_CACHE_ENV: str(cache)})
        if done is None:
            return False, f'Prepare command timed out after {timeout}s'
        output = (done.stdout + '\n' + done.stderr).strip()
        return done.returncode == 0, command_output_tail(output)

    def prepare_cache(self, project):
        """The cache of the step that prepares the worktrees of ``project`` (#696):
        ``<HOME>/.cache/devloop-prepare/<owner>_<repo>-<digest>`` of the user that runs it,
        the agent user's HOME with one, outside the worktrees and the ``state_dir``. The
        digest, of ``project`` as it is, keeps apart two projects whose names differ only in
        what the readable part replaces with ``_`` (``a_b/c`` and ``a/b_c``). Emptying it costs
        only time."""
        if self.agent_user is not None:
            home = Path(self.agent_user.home)
        else:
            env = os.environ if self._test_env is None else self._test_env
            home = Path(env.get('HOME') or Path.home())
        readable = re.sub(r'[^\w.-]', '_', project)
        digest = hashlib.sha256(project.encode()).hexdigest()[:12]
        return home / '.cache' / 'devloop-prepare' / f'{readable}-{digest}'

    def _run_command(self, path, command, timeout, extra=None):
        """The completed ``bash -c command`` in ``path``, as the project's commands run (#415):
        as the agent user with one, git trusting ``path``, Python writing no bytecode, a
        private temporary directory with ``private_tmp``; ``extra`` variables over the
        environment. None when it timed out: its whole process group is killed."""
        env = dict(os.environ if self._test_env is None else self._test_env, **NO_BYTECODE,
                   **(extra or {}))
        run = run_in_group if self._run is subprocess.run else self._run
        argv = ['bash', '-c', command]
        user = self.agent_user
        if user is not None:
            env = user.git_env(os.environ if env is None else env, path)
        kwargs = {'env': env} if env is not None else {}
        # With the turn units of the host (ADR 0011, D2, #742) the command runs in a unit of
        # its own, with a private /tmp: no temporary directory of the tests is needed.
        units = getattr(user, 'units', None)
        turn_id = None
        if units is not None:
            turn_id = units.new_id()
            argv = units.command(turn_id, path, env, [BASH, '-c', command])
            if run is run_in_group:
                kwargs['kill'] = lambda _pgid: units.stop(turn_id)
        elif user is not None:
            argv = user.shell(command)
            if run is run_in_group:
                kwargs['kill'] = user.kill_group
        tmp = None
        if self.private_tmp and units is None:
            tmp = (self._agent_tmp() if user is not None
                   else tempfile.mkdtemp(prefix='devloop-tests-'))
            kwargs['env'] = dict(os.environ if env is None else env, TMPDIR=tmp)
        # Its cost (#761): the tree of the command is sampled while it runs, by run_in_group
        # only; any other runner gives the host before and after, and no sample.
        self._measures[str(path)] = None
        meter = Meter(unit=units is not None)
        if run is run_in_group:
            sample = meter.sample if units is None else units.watching(turn_id, meter.sample)
            kwargs.update(watch=sample, watch_interval=SAMPLE_SECONDS)
        done, timed_out = None, False
        try:
            try:
                done = run(argv, cwd=path, capture_output=True, text=True, timeout=timeout,
                           **kwargs)
            except subprocess.TimeoutExpired:
                timed_out = True
                return None
            finally:
                if units is not None:
                    # The proof (ADR 0011, 1.3): no process of the command writes any more.
                    units.prove_closed(turn_id, 'the command')
        finally:
            self._measures[str(path)] = meter.finish(getattr(done, 'returncode', None),
                                                     timeout=timed_out)
            if tmp is not None and user is not None:
                self._remove_agent_tmp(tmp)
            elif tmp is not None:
                shutil.rmtree(tmp, ignore_errors=True)
        if units is not None:
            stderr, outcome = split_outcome(done.stderr)
            if outcome is not None and outcome.oom:
                # Stopped for memory (ADR 0011, D2): it fails with the reason in its output.
                stderr += f'\ndevloop: the command was {outcome.memory_text()}\n'
                # The OOM kill of this command, not of the host (#847).
                measures = self._measures.get(str(path))
                if measures is not None:
                    measures['unit_oom'] = True
                    measures['unit_oom_limit'] = outcome.limit  # which limit (#1174)
            code =done.returncode or (1 if outcome is not None and outcome.oom else 0)
            done = subprocess.CompletedProcess(done.args, code, done.stdout, stderr)
        return done

    def measures(self, path):
        """The measures of the latest test or prepare command in ``path`` (#761,
        ``testcost.Meter``), or None: none ran."""
        return self._measures.get(str(path))

    def failed_cases(self, path):
        """The identities of the tests that failed in the latest ``run_tests`` in ``path``
        (#459, ``localtests.failed_cases``): ``[]`` when it passed, None when they cannot be
        told (a timeout, an output without them, no run)."""
        return self._failed.get(str(path))

    def failed_suites(self, path):
        """The failed Jest suites of the latest ``run_tests`` in ``path`` (#1201,
        ``localtests.failed_suites``), relative to the repository, so that those of the base
        copy and of the branch compare; None when it passed, timed out, had none, or no run."""
        return self._suites.get(str(path))

    def merge_base_copy(self, path):
        """``(name, copy, commit)``: a disposable worktree detached at ``commit``, the merge base
        of the HEAD of ``path`` with ``origin/<base>``, the base commit of the branch, for its
        failed tests (#459); removed with :meth:`remove`."""
        commit = self._git('merge-base', 'HEAD', f'origin/{self.base_branch}', cwd=path).strip()
        name = f'{Path(path).name}-base'
        copy = self.path(name)
        self._fresh(copy)
        self._add(copy, '--detach', commit)
        return name, copy, commit
