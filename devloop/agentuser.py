"""The system user agents and tests run as (issue #415).

With ``[agent_user] name`` set, the dispatcher starts every agent CLI (claude, codex, agy) and
the test command as that user, through ``sudo``, so that they cannot read what only the
dispatcher's user may: the private keys of the GitHub Apps (``key_dir``), ``state_dir`` (journal,
logs, registers) and the local overlay. Without it, agents run as the dispatcher's own user, as
before: the isolated environment (``agents.isolated_env``) then prevents only the accidental use
of credentials.

The mechanism, chosen by the operator on #415:

- ``sudo -n -E -u <user> -- <argv>``: ``-n`` never asks for a password (a missing rule fails at
  once), ``-E`` keeps the isolated environment devloop builds, which needs the ``SETENV`` tag in
  sudoers. The sudoers rule (``ops/host/sudoers-agent``) lists only the CLIs, ``BASH`` (the test
  command and the startup probe) and ``KILL``; ``!use_pty``, so that the command stays in the
  process group devloop started;
- a timeout or a stall stops the turn by killing its process group as the agent user
  (``kill_group``): the dispatcher's user cannot signal processes of another user;
- what the agents read or write besides their worktree (the codex final message, the schema of
  the turn, the empty ``gh`` config, the temporary directories of the tests) is in
  ``<state_dir>/agent-shared`` (``SharedDir``), a directory without secrets that the agent user
  enters but cannot write. The dispatcher creates there, opening every component without
  following links, the schemas (in ``schemas``, which the agent user cannot write either) and one
  new directory per turn or test run (in ``turns`` and ``tmp``): the only places of the shared
  directory the agent user writes. What it wrote is read back without following links, and only
  from a regular file with a single link;
- the git commands the dispatcher runs in a worktree take the repository metadata from where the
  dispatcher put them, never from what the worktree points to, and run no hook
  (``workspace.Workspace``); the agent user cannot write the repository's ``.git``;
- at startup ``check`` refuses to run when the agent user can read or enter ``key_dir``, or
  anything in ``state_dir`` but the worktrees and the shared directory (a directory it can enter
  without listing it is refused too: its files would be in reach), or can read the overlay; when
  it can write the repository's ``.git``, the worktrees directory or the fixed directories of the
  shared one; when it cannot write the directories made for its turns and test runs; and when
  git, run as the agent user with the environment of the turns, refuses a worktree of the
  dispatcher's user (#500), made by the dispatcher's git in a directory of its own, which the
  agent user only reads once that git is done. ``[agent_user] check = false`` turns it off, for development only.
  Before it, and also with ``check = false``, ``AgentUser.check_environment`` refuses a ``sudo``
  that does not pass the environment (sudo-rs, a rule without ``SETENV``, #496);
- the worktrees belong to the dispatcher's user: each turn and test run gets, in git's command
  scope (``GIT_CONFIG_*``), ``safe.directory`` for its own worktree and nothing else, never
  ``*`` (``AgentUser.git_env``, #500).

One user runs every agent, implementers and reviewers (#438): a turn must not change what the
turns after it use. The files of the CLIs that carry instructions or configuration, and the CLIs
themselves, belong to root (``ops/host/setup-agent-user.sh``); the agent user writes only its
credentials, sessions, caches and logs. ``check`` refuses an installation where the agent user
can write, own (an owner changes the mode), create, rename or remove any of them
(``cli_items``): the directories of the CLIs (``CLI_DIRS``), root's and sticky (#517), which it
writes but cannot rename nor own; what they hold that carries instructions or configuration and
``~/.local`` (``CLI_SEALED``: nothing writable in them, and a placeholder of root where one does
not exist, so that the agent user cannot create it), and each CLI in ``~/.local/bin`` with the
directory of the file it leads to (``CLIS``). The directories of the CLIs may hold only the
entries of ``CLI_ALLOWED``, of their type (a link only as ``CLI_LINKS`` allows, #525), besides
the sealed ones and the directories of the CLIs, of root: at the start (``check``) and before each turn (``AgentUser.cli_state``, from
``agents.AgentRunner``) anything else is refused, and a turn refused so is an escalation
``configuration`` that names the entry; ``[agent_user] cli_denied`` may only shorten the list.
Before each turn the root of the home is listed too (ADR 0011, D6, #792): the files of the shell
and of start-up root's (``HOME_SEALED``), and besides them only the entries of ``HOME_ALLOWED``.
Before each turn of agy, what it would read again as context in a later session
(``CLI_CLEARED``) is removed, and its turns run one at a time. The memories of codex are off
instead, and its turns run together: ``check`` refuses a ``~/.codex/config.toml`` without
``[features] memories = false`` (``codex_config_problems``). A directory above them that the
agent user can write protects
them only when it is sticky and neither it nor the entry is the agent user's: the home, which
the agent user writes, is root's and sticky. A link among them, or inside a sealed one, is
followed, and what it leads to must be protected the same way; the sealed files must stay
readable by the agent user. The probe runs only the system's tools, never those of the agent
user's PATH. What the CLIs create on their first use in their directories (``CLI_WRITABLE``,
#494: the ``bin`` of agy's shell tool) stays the agent user's, and ``check`` wants it writable;
before each agy turn the dispatcher reads it as the agent user and refuses the turn when it
holds anything but the wrapper agy writes there (``AgentUser.agy_bin_problems``). Every Claude
turn disables auto memory in the environment and in ``--settings``. It passes
``--setting-sources user``, so Claude skips the project's settings and ``CLAUDE.md``, and
``--strict-mcp-config`` to ignore the MCP servers of ``~/.claude.json``. Devloop refuses
``--settings``, ``--setting-sources``, ``--mcp-config``, ``--plugin-dir``, ``--plugin-url`` and
``--add-dir`` in Claude's ``write_args`` and ``review_args`` at startup.
"""

import base64
import binascii
import contextlib
import errno
import fnmatch
import hashlib
import os
import pwd
import secrets
import shutil
import stat
import subprocess
import tomllib
from pathlib import Path

from .turnunit import TurnUnits

SUDO = 'sudo'
# Absolute paths, as sudoers lists them: a ``bash`` or ``kill`` earlier in the agent user's PATH
# is never the one started.
BASH = '/usr/bin/bash'
KILL = '/usr/bin/kill'
# The variable of the startup check of the environment (#496), and the fix of the host where
# ``sudo`` is sudo-rs (the default of Ubuntu), which ignores ``-E``.
ENV_PROBE = 'DEVLOOP_ENV_PROBE'
SUDO_FIX = 'update-alternatives --set sudo /usr/bin/sudo.ws'
# In ``state_dir``: the only entries the agent user may reach besides the worktrees.
SHARED_DIR = 'agent-shared'
WORKTREES_DIR = 'worktrees'
# In the shared directory: the schemas the dispatcher writes, the directories of the turns (the
# codex final message) and of the test runs (TMPDIR), the empty ``gh`` config.
SCHEMAS = 'schemas'
TURNS = 'turns'
TMP = 'tmp'
GH_CONFIG = 'gh-config'
# In the agent user's home (#438): the directories of the CLIs, root's, of the agent user's
# group and sticky (#517, ``CLI_DIR_MODE``): the agent user creates and replaces its own entries
# there (credentials, locks, temporary files, caches), but never renames nor removes those of
# root, and the directories themselves stay where they are. In them, what carries instructions,
# configuration, plugins or extensions, and the installed CLIs, where nothing may be writable:
# each one that does not exist is a placeholder of root (``ops/host/setup-agent-user.sh``; a
# file when its name has a suffix, ``placeholder_is_file``), so the agent user cannot create
# it. The CLIs devloop starts from ``.local/bin``. ``.gemini/config`` is agy's: its
# ``config.json`` enables plugins, ``mcp_config.json`` lists the MCP servers agy loads and
# ``projects`` holds its projects, all three sealed; only ``.migrated`` stays the agent user's.
CLI_DIRS = ('.claude', '.codex', '.gemini', '.gemini/config', '.gemini/antigravity-cli')
CLI_DIR_MODE = 0o1770
CLI_SEALED = (
    '.claude/settings.json', '.claude/CLAUDE.md', '.claude/rules', '.claude/agents',
    '.claude/commands', '.claude/skills', '.claude/hooks', '.claude/output-styles',
    '.claude/plugins',
    '.codex/config.toml', '.codex/AGENTS.md', '.codex/AGENTS.override.md', '.codex/prompts',
    '.codex/rules', '.codex/skills', '.codex/packages', '.codex/plugins', '.codex/memories',
    '.gemini/settings.json', '.gemini/GEMINI.md', '.gemini/config/config.json',
    '.gemini/config/mcp_config.json', '.gemini/config/projects',
    '.gemini/antigravity-cli/settings.json',
    '.local')
CLIS = ('claude', 'codex', 'agy')
# The entries the agent user's CLIs may keep in ``CLI_DIRS`` (#517), besides the sealed ones of
# root and the directories of ``CLI_DIRS`` themselves: ``(<dir>/<pattern>, <types>)``, the
# pattern a shell pattern of the name (``fnmatch``), the types those of ``find -printf %y``
# (``f`` a regular file, ``d`` a directory, ``l`` a symbolic link: only an entry of
# ``CLI_LINKS``, under its rule). Before each turn, at the start and in
# ``ops/host/check-host.sh`` the directories may hold nothing else: an unknown entry refuses the
# turn (``AgentUser.cli_state``). ``[agent_user] cli_denied`` may only take entries away from
# this list; one more goes through a PR, here and in ``AGENT_CLI_ALLOWED`` of ``ops/lib.sh``.
CLI_ALLOWED = (
    # Claude Code: the login (saved with a temporary file and a rename), its backups and caches,
    # the sessions and what each session keeps for itself.
    ('.claude/.credentials.json', 'f'), ('.claude/.credentials.json.*', 'f'),
    ('.claude/backups', 'd'), ('.claude/cache', 'd'), ('.claude/projects', 'd'),
    ('.claude/sessions', 'd'), ('.claude/todos', 'd'), ('.claude/shell-snapshots', 'd'),
    ('.claude/statsig', 'd'), ('.claude/plans', 'd'), ('.claude/file-history', 'd'),
    ('.claude/session-env', 'd'), ('.claude/debug', 'd'), ('.claude/ide', 'd'),
    ('.claude/paste-cache', 'd'), ('.claude/telemetry', 'd'), ('.claude/history.jsonl', 'f'),
    ('.claude/stats-cache.json', 'f'),
    # The date of its periodic cleanup, which Claude Code (2.1.326) writes again at each start
    # (#525): a timestamp, neither instructions nor configuration.
    ('.claude/.last-cleanup', 'f'),
    # Codex: the login (a temporary .auth-* renamed over auth.json, with its locks), its
    # databases with their journals, sessions, caches and temporary files.
    ('.codex/auth.json', 'f'), ('.codex/.auth-*', 'f'), ('.codex/auth.lock', 'f'),
    ('.codex/auth.json.lock', 'f'), ('.codex/.sandbox_migration', 'fd'),
    ('.codex/.sqlite-maintenance.lock', 'f'), ('.codex/cache', 'd'),
    ('.codex/goals_1.sqlite*', 'f'), ('.codex/installation_id', 'f'),
    ('.codex/logs_2.sqlite*', 'f'), ('.codex/memories_1.sqlite*', 'f'),
    ('.codex/models_cache.json', 'f'), ('.codex/queue_1.sqlite*', 'f'),
    ('.codex/sessions', 'd'), ('.codex/shell_snapshots', 'd'), ('.codex/state_5.sqlite*', 'f'),
    ('.codex/thread-writer-locks', 'd'), ('.codex/thread_history_1.sqlite*', 'f'),
    ('.codex/tmp', 'd'),
    # agy's configuration: only the mark of its migration (the rest is sealed).
    ('.gemini/config/.migrated', 'f'),
    # agy: the login (rewritten in place), the wrapper of its shell tool (``AGY_BIN``), its
    # state, logs, caches and the temporary files of its summaries.
    ('.gemini/antigravity-cli/antigravity-oauth-token', 'f'),
    ('.gemini/antigravity-cli/bin', 'd'), ('.gemini/antigravity-cli/brain', 'd'),
    ('.gemini/antigravity-cli/builtin', 'd'), ('.gemini/antigravity-cli/cache', 'd'),
    ('.gemini/antigravity-cli/cli.log', 'fl'),
    ('.gemini/antigravity-cli/conversation_summaries.db*', 'f'),
    ('.gemini/antigravity-cli/conversations', 'd'), ('.gemini/antigravity-cli/crashes', 'd'),
    ('.gemini/antigravity-cli/implicit', 'd'),
    ('.gemini/antigravity-cli/installation_id', 'f'),
    ('.gemini/antigravity-cli/jetbox_summaries_proto.pb', 'f'),
    ('.gemini/antigravity-cli/jetbox_summaries_proto.pb.*.tmp', 'f'),
    ('.gemini/antigravity-cli/jetski_state.pbtxt', 'f'),
    ('.gemini/antigravity-cli/jetski_state.pbtxt.*.tmp', 'f'),
    ('.gemini/antigravity-cli/last_check.timestamp', 'f'), ('.gemini/antigravity-cli/log', 'd'),
    ('.gemini/antigravity-cli/presence', 'd'), ('.gemini/antigravity-cli/updater', 'd'))
# The entries of ``CLI_ALLOWED`` that may be a symbolic link (#525), each with the directory
# next to it the link must lead into: ``(<dir>/<name>, <inside>)``. The target must be
# ``<inside>/<file>``, relative, a single name in that directory (neither ``.`` nor ``..``, no
# other ``/``), and that entry a regular file, not a link again that could lead elsewhere
# (``_CLI_STATE_PROBE``); any other link with that name is refused (``link_allowed``). agy makes
# ``cli.log`` at each start a link to the log of the day, ``log/cli-<YYYYMMDD_HHMMSS>.log``;
# ``log`` is in the list only as a directory, never a link. Claude Code and codex make no link
# in their directories (the links of ``.codex/packages`` are sealed).
CLI_LINKS = (('.gemini/antigravity-cli/cli.log', 'log'),)
# The entries of ``CLI_ALLOWED`` a CLI may read again, in a later session, as context (#517):
# the memories, knowledge and summaries of agy, which has no known setting that turns them off.
# Before each turn of agy they are removed, as the agent user, and the turns of agy run one at a
# time, so that none reads what another one writes there meanwhile (``agents.AgentRunner``):
# agy starts them again empty. The memories of codex (``.codex/memories_1.sqlite*``) are off in
# its configuration instead (``CODEX_CONFIG``), and its turns run together; the auto memory of
# Claude Code, in ``.claude/projects``, is off in every claude turn (``agents``).
CLI_CLEARED = (
    '.gemini/antigravity-cli/brain', '.gemini/antigravity-cli/builtin',
    '.gemini/antigravity-cli/conversation_summaries.db*', '.gemini/antigravity-cli/implicit',
    '.gemini/antigravity-cli/jetbox_summaries_proto.pb',
    '.gemini/antigravity-cli/jetbox_summaries_proto.pb.*.tmp')
# The CLI each directory of ``CLI_DIRS`` belongs to: what ``CLI_CLEARED`` removes before its turns.
CLI_OF = {'.claude': 'claude', '.codex': 'codex', '.gemini': 'agy', '.gemini/config': 'agy',
          '.gemini/antigravity-cli': 'agy'}
# The entries the CLIs create on their first use inside the directories of ``CLI_DIRS``, where
# the agent user creates nothing (#494): ``ops/host/setup-agent-user.sh`` creates them as the
# agent user's, mode 700, and the startup check wants them writable. agy writes the wrapper of
# its shell tool, ``AGY_WRAPPER``, in ``AGY_BIN`` each time it starts it.
CLI_WRITABLE = ('.gemini/antigravity-cli/bin',)
# The root of the agent user's home (ADR 0011, D6, #792), with the model of ``CLI_DIRS``: the
# home is root's, 1770 and sticky, so the agent user creates new entries there, and a turn could
# leave one that the shell, git, a package manager or another program runs in the turns after
# it. The files of the shell and of start-up (``HOME_SEALED``, ``(<name>, <type>)``, ``~/.config``
# whole) are placeholders of root that ``ops/host/setup-agent-user.sh`` seals. Besides them, the
# directories of the CLIs and the sealed entries of ``CLI_SEALED`` at the root (``~/.local``),
# the root may hold only the entries of ``HOME_ALLOWED`` (``(<pattern>, <types>)``, as
# ``CLI_ALLOWED``, never a link): the state of Claude Code, the caches of the CLIs and of the
# tests, the histories of the operator's interactive sessions. Before each turn
# (``AgentUser.cli_state``, listed as ``HOME_ROOT``) and in ``ops/host/check-host.sh`` anything
# else is refused. The lists are ``AGENT_HOME_SEALED`` and ``AGENT_HOME_ALLOWED`` of
# ``ops/lib.sh``: one more entry goes through a PR, in both.
HOME_ROOT = '.'
HOME_SEALED = (
    ('.profile', 'f'), ('.bashrc', 'f'), ('.bash_profile', 'f'), ('.bash_login', 'f'),
    ('.bash_logout', 'f'), ('.bash_aliases', 'f'), ('.inputrc', 'f'), ('.zshenv', 'f'),
    ('.zprofile', 'f'), ('.zshrc', 'f'), ('.zlogin', 'f'), ('.zlogout', 'f'),
    ('.pam_environment', 'f'), ('.gitconfig', 'f'), ('.config', 'd'), ('.ssh', 'd'),
    ('.npmrc', 'f'), ('.yarnrc', 'f'), ('.yarnrc.yml', 'f'), ('.pip', 'd'),
    ('.pydistutils.cfg', 'f'), ('.curlrc', 'f'), ('.wgetrc', 'f'))
HOME_ALLOWED = (
    ('.claude.json', 'f'), ('.claude.json.*', 'fd'), ('.cache', 'd'), ('.npm', 'd'),
    ('.bash_history', 'f'), ('.lesshst', 'f'), ('.python_history', 'f'), ('.wget-hsts', 'f'))
# The configuration of codex in the agent user's home, sealed (#517): it turns off in so many
# words the memories codex would read again as context in a later session
# (``.codex/memories_1.sqlite*``), with ``[features] memories = false``, so that a change of
# the default of codex does not turn them on; no profile turns them on either.
# ``ops/host/setup-agent-user.sh`` writes it; ``check`` and ``ops/host/check-host.sh`` refuse a
# file without it (``codex_config_problems``). ``CODEX_CONFIG_LIMIT``: the largest file read.
CODEX_CONFIG = '.codex/config.toml'
CODEX_CONFIG_LIMIT = 1 << 20
AGY_BIN = '.gemini/antigravity-cli/bin'
AGY_WRAPPER = 'agentapi'
# The largest wrapper read back: the expected one is a few dozen bytes.
WRAPPER_LIMIT = 4096
# Each argument is ``<kind>:<path>``; prints, NUL-terminated, ``<problem>:<path>`` for each
# problem found: ``secret``, a path the user must neither read nor enter (r, x); ``list``, one it
# must not read (r); ``ro``, one it must enter but not write (e, w); ``tree``, one where nothing
# may be writable (w, the first path found); ``rw``, one it must write and enter (u); ``rd``,
# one it must read (n). #438: ``fixed``, one it must neither write (w) nor own (o: an owner
# changes the mode), nor create (c), nor rename or remove (m), and the same for every directory
# above it: in a directory it writes, only the sticky bit protects an entry, and only when
# neither the entry nor the directory is its own. A link among them is followed one step at a
# time, and what it leads to is fixed too; a link that cannot be read, or a chain of links that
# does not end, is refused (l). ``cli``, a directory of the CLIs (#517): when it exists, sticky
# and not a link (k), writable and enterable (u), and, like a fixed one, neither its own (o) nor created,
# renamed or removed above it. ``sealed``, a fixed one where nothing may be writable (w) or its
# own (o) either, the first path found, where everything must be readable and the directories
# enterable (n), and where a link leads to a sealed path. ``bin``, a fixed executable whose
# resolved file is fixed too, and sealed its directory. The tools come from the system's
# directories only: the agent user's PATH starts with ``~/.local/bin``, which it controls on
# the installation the probe must refuse.
_PROBE = r'''PATH=/usr/bin:/bin
out() { printf '%s:%s\0' "$1" "$2"; }
me=$(id -u)
declare -A seen
mine() { [ "$(stat -c %u -- "$1" 2>/dev/null)" = "$me" ]; }
to() {
    n=$((n + 1))
    if [ "$2" -ge 40 ] || [ "$n" -gt 1000 ] || ! T=$(readlink -- "$1"); then
        out l "$1"; return 1
    fi
    case $T in /*) ;; *) T=${1%/*}/$T ;; esac
}
fixed() {
    [ -e "$1" ] && [ -w "$1" ] && out w "$1"
    above "$1" "${2:-0}"
}
above() {
    local q=$1 h=$2 d
    while [ "$q" != / ] && [ -n "$q" ]; do
        mine "$q" && out o "$q"
        d=${q%/*}; d=${d:-/}
        if [ -w "$d" ]; then
            if ! [ -e "$q" ] && ! [ -L "$q" ]; then out c "$q"
            elif ! [ -k "$d" ] || mine "$q" || mine "$d"; then out m "$q"; fi
        fi
        [ -L "$q" ] && to "$q" "$h" && fixed "$T" $((h + 1))
        q=$d
    done
}
writable() { [ -e "$1" ] && find "$1" -writable -printf 'w:%p\0' -quit 2>/dev/null; }
sealed() {
    local c l
    fixed "$1"
    [ -e "$1" ] && c=$(readlink -e -- "$1") || return 0
    [ -n "${seen[$c]}" ] && return 0
    seen[$c]=1
    find -H "$1" -writable -printf 'w:%p\0' -quit 2>/dev/null
    find -H "$1" -user "$me" -printf 'o:%p\0' -quit 2>/dev/null
    find -H "$1" ! -type l \( ! -readable -o -type d ! -executable \) -printf 'n:%p\0' -quit \
        2>/dev/null
    while IFS= read -r -d '' l; do
        to "$l" 0 && sealed "$T"
    done < <(find -H "$1" -mindepth 1 -type l -print0 2>/dev/null)
}
for a; do
    k=${a%%:*}; p=${a#*:}; n=0
    case $k in
        secret) [ -r "$p" ] && out r "$p"; [ -d "$p" ] && [ -x "$p" ] && out x "$p" ;;
        list) [ -r "$p" ] && out r "$p" ;;
        ro) [ -w "$p" ] && out w "$p"; { [ -r "$p" ] && [ -x "$p" ]; } || out e "$p" ;;
        tree) writable "$p" ;;
        rw) { [ -w "$p" ] && [ -x "$p" ]; } || out u "$p" ;;
        rd) [ -r "$p" ] || out n "$p" ;;
        fixed) fixed "$p" ;;
        cli) if [ -e "$p" ] || [ -L "$p" ]; then
                 { [ -d "$p" ] && ! [ -L "$p" ] && [ -k "$p" ]; } || out k "$p"
                 { [ -w "$p" ] && [ -x "$p" ]; } || out u "$p"
             fi
             above "$p" 0 ;;
        sealed) sealed "$p" ;;
        bin) fixed "$p"
             t=$(readlink -f -- "$p" 2>/dev/null) && [ -e "$t" ] && [ "$t" != "$p" ] \
                 && { fixed "$t"; sealed "${t%/*}"; } ;;
    esac
done
true'''
# Run as the agent user in a worktree of the dispatcher's user (#500): git must not refuse it as
# of dubious ownership. The system's git; no optional lock, so nothing is written there.
_GIT_PROBE = ('export PATH=/usr/bin:/bin GIT_OPTIONAL_LOCKS=0; '
              'git -C "$1" status --porcelain >/dev/null')
_PROBLEMS = {'r': 'can read', 'x': 'can enter', 'w': 'can write', 'e': 'cannot enter',
             'u': 'cannot write', 'n': 'cannot read', 'c': 'can create', 'o': 'owns',
             'm': 'can rename or remove', 'l': 'cannot follow the link',
             'k': 'finds no sticky directory at'}
# A directory opened without following a link in its last component.
_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC


class AgentUserError(RuntimeError):
    """The agent user is unusable or does not isolate: devloop does not start."""


def with_git_config(env, pairs):
    """``env`` with ``pairs`` applied after the ``GIT_CONFIG_*`` entries it already has."""
    try:
        count = max(int(env.get('GIT_CONFIG_COUNT') or 0), 0)
    except ValueError:
        count = 0
    env = dict(env)
    for i, (key, value) in enumerate(pairs, start=count):
        env[f'GIT_CONFIG_KEY_{i}'] = key
        env[f'GIT_CONFIG_VALUE_{i}'] = value
    env['GIT_CONFIG_COUNT'] = str(count + len(pairs))
    return env


def trusted_paths(worktree):
    """The ``safe.directory`` values of ``worktree`` (#500): its absolute path and its real
    path, when different. A wildcard is refused (ValueError): git would trust every repository
    it covers."""
    found = []
    for path in (os.path.abspath(worktree), os.path.realpath(worktree)):
        if path == '*' or path.endswith('/*'):
            raise ValueError(f'safe.directory: {path!r} is a wildcard')
        if path not in found:
            found.append(path)
    return found


class AgentUser:
    """The system user ``name`` the agents run as. ``home``: its home directory (default: from
    the password database), where its CLIs keep their logins and session transcripts. ``run``
    runs the probes and the kills (``subprocess.run``). ``cli_denied``: the entries of
    ``CLI_ALLOWED`` the configuration takes away (``[agent_user] cli_denied``, #517).
    ``turn_helper``: the root helper of the turn units of the host (``[agent_user]
    turn_helper``, ADR 0011, #742), or '': with it the turns and the test command run in a
    transient systemd unit (``units``, a ``turnunit.TurnUnits``), not through ``sudo -u``."""

    # The owner of the sealed entries and of the directories of the CLIs (#517).
    root_uid = 0

    def __init__(self, name, home=None, run=subprocess.run, cli_denied=(), turn_helper=''):
        self.name = name
        self.cli_denied = tuple(cli_denied)
        if home is None:
            try:
                home = pwd.getpwnam(name).pw_dir
            except KeyError:
                raise AgentUserError(f'agent_user.name: no system user {name!r}') from None
        self.home = Path(home)
        self._run = run
        self.units = TurnUnits(turn_helper, self.home, run=run) if turn_helper else None

    def command(self, argv):
        """``argv`` run as the agent user, with the caller's environment."""
        return [SUDO, '-n', '-E', '-u', self.name, '--', *argv]

    def environment(self, env):
        """``env`` with the agent user's identity: its HOME, where its CLIs keep their logins."""
        return dict(env, HOME=str(self.home), USER=self.name, LOGNAME=self.name)

    @staticmethod
    def git_env(env, worktree):
        """``env`` for a turn or a test run in ``worktree`` (#500): git, as the agent user,
        trusts that worktree, which belongs to the dispatcher's user (``safe.directory`` in
        git's command scope, after the ``GIT_CONFIG_*`` entries ``env`` already has). Only that
        path, as given and resolved, never ``*`` nor a prefix that ends in ``/*``: in a linked
        worktree git checks the ownership of the worktree alone, not of the main checkout."""
        return with_git_config(env, [('safe.directory', p) for p in trusted_paths(worktree)])

    def shell(self, command):
        """The test command ``command`` run by ``BASH`` as the agent user."""
        return self.command([BASH, '-c', command])

    def kill_group(self, pgid):
        """Kill, as the agent user, every process of the process group ``pgid``: the turn or
        the test command and what it left in the background. Never raises: the caller kills
        what its own user may and waits for the rest."""
        try:
            self._run(self.command([KILL, '-KILL', '--', f'-{pgid}']), capture_output=True,
                      text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            pass

    def release(self, path):
        """Give the group class of every file the agent user created under ``path`` read,
        write and search: with the default ACLs of the shared directory and of the worktrees,
        the dispatcher's user can then remove them, also those created with a mode such as
        ``0700``. Skip symlinks, including a symlink passed as ``path``. Never raises."""
        # Recursive chmod skips links it encounters, but can dereference a command-line link.
        script = 'if [[ ! -L "$1" ]]; then chmod -R g+rwX -- "$1" 2>/dev/null; fi; true'
        try:
            self._run(self.command([BASH, '-c', script, 'release', str(path)]),
                      capture_output=True, text=True, timeout=300)
        except (OSError, subprocess.SubprocessError):
            pass

    def agy_bin_problems(self):
        """The problems of ``AGY_BIN`` in the agent user's home, read as that user
        (``wrapper_problems``, #494): agy writes it, so a turn could leave there, for the turns
        after it, a wrapper of agy's shell tool that runs something else, or another
        executable. Raises AgentUserError when it cannot be read."""
        argv = self.command([BASH, '-c', _WRAPPER_PROBE, 'wrapper', str(self.home / AGY_BIN),
                             AGY_WRAPPER, str(WRAPPER_LIMIT + 1)])
        env = self.environment({'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                'LC_ALL': 'C'})
        try:
            done = self._run(argv, capture_output=True, timeout=60, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'cannot run commands as {self.name}: {exc}') from exc
        if done.returncode != 0:
            detail = os.fsdecode(done.stderr or b'').strip()[:500]
            raise AgentUserError(f'cannot read {self.home / AGY_BIN} as {self.name} (exit '
                                 f'{done.returncode}): {detail or "no output"}')
        return wrapper_problems(self.home, done.stdout or b'')

    def cli_state(self, clear=()):
        """The problems of ``CLI_DIRS`` and of the root of the agent user's home (#517, #792),
        read as that user (``_CLI_STATE_PROBE``, ``cli_state_problems``): an entry neither in
        ``CLI_ALLOWED`` (less ``cli_denied``), nor, at the root, in ``HOME_ALLOWED``, nor a
        sealed one of root. Before reading them, the entries of ``clear``, patterns of
        ``CLI_CLEARED``, are removed. Raises AgentUserError when they cannot be listed or
        removed."""
        argv = self.command([BASH, '-c', _CLI_STATE_PROBE, 'cli-state', str(self.home),
                             *(f'x:{p}' for p in clear),
                             *(f'k:{entry}' for entry, _ in CLI_LINKS),
                             *(f'l:{d}' for d in (*CLI_DIRS, HOME_ROOT))])
        env = self.environment({'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                'LC_ALL': 'C'})
        try:
            done = self._run(argv, capture_output=True, timeout=120, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'cannot run commands as {self.name}: {exc}') from exc
        if done.returncode != 0:
            detail = os.fsdecode(done.stderr or b'').strip()[:500]
            raise AgentUserError(f'cannot list or clear the directories of the CLIs in '
                                 f'{self.home} as {self.name} (exit {done.returncode}): '
                                 f'{detail or "no output"}')
        stdout = done.stdout or b''
        if isinstance(stdout, str):
            stdout = os.fsencode(stdout)
        return cli_state_problems(self.home, stdout, self.cli_denied, self.root_uid)

    def codex_config(self):
        """The problems of ``CODEX_CONFIG`` in the agent user's home, read as that user, as
        codex reads it (``codex_config_problems``, #517). Raises AgentUserError when the
        command cannot run as the agent user."""
        path = self.home / CODEX_CONFIG
        argv = self.command([BASH, '-c', _CODEX_CONFIG_PROBE, 'codex-config', str(path),
                             str(CODEX_CONFIG_LIMIT + 1)])
        env = self.environment({'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                'LC_ALL': 'C'})
        try:
            done = self._run(argv, capture_output=True, timeout=60, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'cannot run commands as {self.name}: {exc}') from exc
        if done.returncode != 0:
            detail = os.fsdecode(done.stderr or b'').strip()[:500]
            return [f'{self.name} cannot read {path} (exit {done.returncode}): '
                    f'{detail or "no output"}; {CODEX_MEMORIES_FIX}']
        stdout = done.stdout or b''
        if isinstance(stdout, str):
            stdout = os.fsencode(stdout)
        return codex_config_problems(path, stdout)

    def check_environment(self):
        """Raise AgentUserError when the environment devloop passes with ``sudo -E`` does not
        reach the agent user (#496): a variable of ``ENV_PROBE``, with a random value, run
        through the same ``sudo`` as the turns and read by ``BASH``. sudo-rs ignores ``-E``
        and starts the command with a minimal environment, also with ``SETENV`` in sudoers;
        sudo 1.9 refuses ``-E`` without ``SETENV``. Either way the agents would run without
        the isolated environment (``agents.isolated_env``)."""
        value = secrets.token_hex(8)
        argv = self.command([BASH, '-c', f'printf %s "${ENV_PROBE}"'])
        env = self.environment({'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                'LC_ALL': 'C', ENV_PROBE: value})
        try:
            done = self._run(argv, capture_output=True, text=True, timeout=60, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'cannot run commands as {self.name}: {exc}') from exc
        detail = (done.stderr or '').strip()[:500]
        if done.returncode == 0 and (done.stdout or '') == value:
            return
        lowered = detail.lower()
        if 'sudo-rs' in lowered or "'-e' is ignored" in lowered or 'not supported' in lowered:
            reason = ('sudo is sudo-rs, which ignores -E: devloop needs sudo 1.9 '
                      f'({SUDO_FIX})')
        elif 'preserve the environment' in lowered:
            reason = ('the sudoers rule lacks the SETENV tag (ops/host/sudoers-agent, '
                      'ops/host/setup-agent-user.sh)')
        elif done.returncode != 0:
            raise AgentUserError(f'cannot run commands as {self.name} through sudo (exit '
                                 f'{done.returncode}): {detail or "no output"}')
        else:
            reason = (f'sudo drops it: sudo-rs ignores -E ({SUDO_FIX}), sudo 1.9 needs the '
                      'SETENV tag in sudoers (ops/host/sudoers-agent)')
        raise AgentUserError(f'the environment devloop prepares does not reach {self.name} '
                             f'through sudo -E, and the agents would run without it: {reason}'
                             + (f' [sudo: {detail}]' if detail else ''))

    def probe(self, items):
        """The problems the agent user has with ``items``, ``(kind, path)`` pairs (``_PROBE``),
        as ``(problem, path)`` pairs, ``problem`` a key of ``_PROBLEMS``. Raises AgentUserError
        when the probe cannot run as the agent user (no sudo rule, for example)."""
        argv = self.command([BASH, '-c', _PROBE, 'probe',
                             *(f'{kind}:{path}' for kind, path in items)])
        env = self.environment({'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                'LC_ALL': 'C'})
        try:
            done = self._run(argv, capture_output=True, text=True, timeout=120, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'cannot run commands as {self.name}: {exc}') from exc
        if done.returncode != 0:
            detail = (done.stderr or done.stdout or '').strip()[:500]
            raise AgentUserError(f'cannot run commands as {self.name} through sudo (exit '
                                 f'{done.returncode}): {detail or "no output"}')
        found = []
        for item in (done.stdout or '').split('\0'):
            problem, sep, path = item.partition(':')
            if sep and problem in _PROBLEMS:
                found.append((problem, path))
        return found

    def git_probe(self, worktree, env=None):
        """Why git, run as the agent user with ``env`` (default: a minimal one) as a turn gets
        it (:meth:`git_env`), refuses ``worktree``, a worktree of the dispatcher's user, or None
        when it works (#500). Raises AgentUserError when the command cannot run as the agent
        user at all."""
        if env is None:
            env = self.environment({'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
                                    'LC_ALL': 'C'})
        argv = self.command([BASH, '-c', _GIT_PROBE, 'git-probe', str(worktree)])
        try:
            done = self._run(argv, capture_output=True, text=True, timeout=120,
                             env=self.git_env(env, worktree))
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'cannot run commands as {self.name}: {exc}') from exc
        if done.returncode == 0:
            return None
        detail = ' '.join((done.stderr or done.stdout or '').split())[:500]
        return (f'{self.name} cannot run git in a worktree of the dispatcher\'s user '
                f'({detail or f"exit {done.returncode}"}): devloop gives each turn '
                'safe.directory for its worktree in GIT_CONFIG_*, which sudo must keep (-E, '
                'SETENV in ops/host/sudoers-agent)')


class UnsafeFile(OSError):
    """What the agent user left in the shared directory is not a regular file of its own."""


class SharedDir:
    """``path``, the shared directory (``<state_dir>/agent-shared``), as the dispatcher's user
    writes and reads it (#415). Its parent, ``state_dir``, is the dispatcher's; from there every
    component is opened without following a link (``O_NOFOLLOW``, relative to the directory
    opened before it), so that a link or a substitute in any component is refused, not
    followed. The agent user cannot write the shared directory nor its fixed subdirectories
    (``ops/host/setup-agent-user.sh``): what the dispatcher creates there, with an exclusive
    creation, cannot be replaced; the agent user writes only in the directories :meth:`new_dir`
    makes."""

    MAX_READ = 16 * 1024 * 1024

    def __init__(self, path):
        self.path = Path(path)

    @contextlib.contextmanager
    def _dir(self, *parts, create=False):
        """A descriptor of ``path/<parts>``; ``create``: make the missing directories, mode
        ``0755`` (the default ACL of their parent applies)."""
        if create:  # state_dir, the dispatcher's
            self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        try:
            for part in (self.path.name, *parts):
                if create:
                    try:
                        os.mkdir(part, 0o755, dir_fd=fd)
                    except FileExistsError:
                        pass
                inner = os.open(part, _DIR, dir_fd=fd)
                os.close(fd)
                fd = inner
            yield fd
        finally:
            os.close(fd)

    def ensure(self, name):
        """The fixed subdirectory ``name`` (``GH_CONFIG``, for example), created if missing."""
        with self._dir(name, create=True):
            pass
        return self.path / name

    def write(self, sub, name, data):
        """Create the new file ``sub/name`` with ``data`` (bytes), mode ``0644``: never an
        existing file nor a link."""
        with self._dir(sub, create=True) as fd:
            out = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
                          | os.O_CLOEXEC, 0o644, dir_fd=fd)
            with os.fdopen(out, 'wb') as handle:
                handle.write(data)
        return self.path / sub / name

    def new_dir(self, sub, prefix, mode=0o770):
        """A new directory ``sub/<prefix><random>``, mode ``0770``, so that the named entries of
        the default ACL of ``sub`` apply: the agent user writes there. With ``mode`` ``0700``,
        a directory of the dispatcher's user alone: the mask of the ACL it inherits is empty,
        and no named entry applies (#500)."""
        with self._dir(sub, create=True) as fd:
            for _ in range(100):
                name = f'{prefix}{secrets.token_hex(6)}'
                try:
                    os.mkdir(name, mode, dir_fd=fd)
                except FileExistsError:
                    continue
                inner = os.open(name, _DIR, dir_fd=fd)
                try:
                    os.fchmod(inner, mode)  # the umask applies without a default ACL
                finally:
                    os.close(inner)
                return self.path / sub / name
        raise FileExistsError(errno.EEXIST, f'no free name in {self.path / sub}')

    def read(self, sub, *names, limit=MAX_READ):
        """The bytes of the file ``sub/<names>``, or None when it does not exist. Raises
        UnsafeFile when it is not a regular file with a single link (a symbolic link, a hard
        link to another file, a FIFO) or is larger than ``limit``, OSError when a component is
        a link or not a directory."""
        *dirs, name = names
        try:
            with self._dir(sub, *dirs) as fd:
                try:
                    handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
                                     | os.O_CLOEXEC, dir_fd=fd)
                except FileNotFoundError:
                    return None
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise UnsafeFile(errno.ELOOP, 'a symbolic link', name) from None
                    raise
                with os.fdopen(handle, 'rb') as file:
                    info = os.fstat(file.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise UnsafeFile(errno.EPERM, 'not a regular file with a single link',
                                         name)
                    data = file.read(limit + 1)
        except FileNotFoundError:
            return None
        if len(data) > limit:
            raise UnsafeFile(errno.EFBIG, f'larger than {limit} bytes', name)
        return data

    def remove(self, sub, name):
        """Remove the file ``sub/name``, if any (a link itself, never its target)."""
        try:
            with self._dir(sub) as fd:
                os.unlink(name, dir_fd=fd)
        except FileNotFoundError:
            pass

    def remove_dir(self, sub, name):
        """Remove the directory ``sub/name`` and what it holds, without following links.
        Raises OSError when something cannot be removed (``AgentUser.release`` first)."""
        try:
            with self._dir(sub) as fd:
                shutil.rmtree(name, dir_fd=fd)
        except FileNotFoundError:
            pass


def agy_wrapper(home):
    """The wrapper of agy's shell tool in ``AGY_BIN`` of ``home`` (#494), as the current version
    of agy writes it each time it starts the tool; ``wrapper_problems`` accepts it also without
    its final newline."""
    return f'#!/bin/sh\nexec "{home}/.local/bin/agy" agentapi "$@"\n'.encode()


# Run as the agent user, on ``AGY_BIN``: NUL-terminated records, ``l:`` when it is a link,
# ``n:`` when it is not a directory, ``e:<type>:<name>`` for each entry (the type is find's
# ``%y``: ``f`` a regular file, ``l`` a link, ``d`` a directory), then ``c:<base64>``, the first
# bytes of ``AGY_WRAPPER`` when it is a regular file. Nothing when ``AGY_BIN`` does not exist; an
# exit status other than 0 when it cannot be listed or read. Only the system's tools, as for
# ``_PROBE``.
_WRAPPER_PROBE = r'''PATH=/usr/bin:/bin
set -o pipefail
d=$1 f=$1/$2
if [ -L "$d" ]; then printf 'l:\0'; exit 0; fi
[ -e "$d" ] || exit 0
if ! [ -d "$d" ]; then printf 'n:\0'; exit 0; fi
find "$d" -mindepth 1 -maxdepth 1 -printf 'e:%y:%f\0' || exit 1
if [ -f "$f" ] && ! [ -L "$f" ]; then
    printf 'c:'
    head -c "$3" -- "$f" | base64 -w0 || exit 1
    printf '\0'
fi'''


def _shown(name, width=80):
    """``name``, which the agent user chose, as a short quoted text."""
    text = repr(name)
    return text if len(text) <= width else text[:width - 3] + '...'


def wrapper_problems(home, records):
    """The problems of ``AGY_BIN`` in ``home`` from ``records``, the output of
    ``_WRAPPER_PROBE`` (bytes): none when it holds only ``AGY_WRAPPER`` with the content of
    ``agy_wrapper``, or holds nothing, or does not exist."""
    expected = agy_wrapper(home)
    where = Path(home) / AGY_BIN
    problems, entries, content = [], [], None
    for record in records.split(b'\0'):
        kind, _, rest = record.partition(b':')
        if kind == b'l':
            problems.append(f'{where} is a symbolic link')
        elif kind == b'n':
            problems.append(f'{where} is not a directory')
        elif kind == b'e':
            kind, _, name = rest.partition(b':')
            entries.append((kind.decode('ascii', 'replace'), os.fsdecode(name)))
        elif kind == b'c':
            try:
                content = base64.b64decode(rest, validate=True)
            except binascii.Error:
                content = None
    for kind, name in entries:
        if name != AGY_WRAPPER:
            problems.append(f'{where} holds {_shown(name)}, which agy does not write there')
        elif kind != 'f':
            problems.append(f'{where / name} is not a regular file (type {kind!r})')
        elif content is None:
            problems.append(f'{where / name} could not be read')
        elif content not in (expected, expected.rstrip(b'\n')):
            size = (f'more than {WRAPPER_LIMIT}' if len(content) > WRAPPER_LIMIT
                    else str(len(content)))
            digest = hashlib.sha256(content).hexdigest()[:16]
            problems.append(f'{where / name} is not the wrapper agy writes: {size} bytes, '
                            f'sha256 {digest}..., instead of {expected.decode()!r}')
    return problems


def placeholder_is_file(entry):
    """Whether the placeholder of root of the sealed ``entry`` (#517) is a file (a name with a
    suffix, such as ``CLAUDE.md`` or ``config.toml``) or a directory (``skills``, ``.local``),
    as ``ops/host/setup-agent-user.sh`` creates it."""
    return bool(Path(entry).suffix)


def allowed_entries(denied=()):
    """``CLI_ALLOWED`` without the entries of ``denied`` (#517), by directory: ``{<dir>:
    [(<pattern>, <types>)]}``. An entry of ``denied`` not in ``CLI_ALLOWED`` is a ValueError:
    the configuration may only take entries away, never add one."""
    known = dict(CLI_ALLOWED)
    unknown = [entry for entry in denied if entry not in known]
    if unknown:
        raise ValueError(f'not entries of the list of the code (CLI_ALLOWED of '
                         f'devloop/agentuser.py): {", ".join(map(repr, unknown))}; the '
                         'configuration may only take entries away, a new one goes through a PR')
    found = {d: [] for d in CLI_DIRS}
    for entry, types in CLI_ALLOWED:
        if entry not in denied:
            parent, _, pattern = entry.rpartition('/')
            found[parent].append((pattern, types))
    return found


def link_allowed(target, inside):
    """Whether ``target``, what a link of ``CLI_LINKS`` holds, leads to a file of ``inside``,
    the directory next to the link (#525): exactly ``<inside>/<name>``, relative, ``<name>``
    neither empty, ``.`` nor ``..``. An absolute path, a ``..``, another directory or a deeper
    path is refused."""
    parts = target.split('/')
    return len(parts) == 2 and parts[0] == inside and parts[1] not in ('', '.', '..')


def cleared_for(kind):
    """The patterns of ``CLI_CLEARED`` in the directories of the CLI ``kind`` (#517)."""
    return tuple(p for p in CLI_CLEARED if CLI_OF[p.rpartition('/')[0]] == kind)


# Run as the agent user (#517): at most ``$2`` bytes of ``$1``, the configuration of codex,
# with the system's tools only. A file that cannot be read is an exit status other than 0.
_CODEX_CONFIG_PROBE = r'''PATH=/usr/bin:/bin
head -c "$2" -- "$1"
'''
CODEX_MEMORIES_FIX = ('ops/host/setup-agent-user.sh writes [features] memories = false in it '
                      '(ops/host/migrate.md)')


def codex_config_problems(path, data):
    """The problems of ``data``, the bytes of ``path``, the configuration of codex of the agent
    user (#517): it must be TOML and set ``[features] memories = false``, and no profile of it
    (``[profiles.<name>.features]``) may set ``memories`` to anything else. Otherwise codex could
    read again, in a later turn, the memories a turn leaves in ``memories_1.sqlite``, also while
    another turn runs."""
    def refused(why):
        return [f'{path} {why}: codex would read again, in a later turn, the memories a turn '
                f'leaves in {CODEX_CONFIG.rpartition("/")[0]}/memories_1.sqlite; '
                f'{CODEX_MEMORIES_FIX}']
    if len(data) > CODEX_CONFIG_LIMIT:
        return refused(f'is larger than {CODEX_CONFIG_LIMIT} bytes')
    try:
        parsed = tomllib.loads(data.decode('utf-8'))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        return refused(f'is not valid TOML ({exc})')
    features = parsed.get('features')
    if not isinstance(features, dict) or 'memories' not in features:
        return refused('does not set [features] memories = false')
    if features['memories'] is not False:
        return refused(f'sets [features] memories = {features["memories"]!r}')
    profiles = parsed.get('profiles')
    problems = []
    for name, profile in (profiles.items() if isinstance(profiles, dict) else ()):
        on = profile.get('features') if isinstance(profile, dict) else None
        if isinstance(on, dict) and 'memories' in on and on['memories'] is not False:
            problems += refused(f'sets [profiles.{name}.features] memories = '
                                f'{on["memories"]!r}')
    return problems


# Run as the agent user (#517): ``$1`` the home, then ``x:<dir>/<pattern>``, the entries of
# ``<dir>`` whose name matches the pattern to remove first (``CLI_CLEARED``), ``k:<entry>``,
# the entries of ``CLI_LINKS``, and ``l:<dir>``, the directories to list (``l:.``, ``HOME_ROOT``,
# the root of the home, #792). NUL-terminated
# records: ``F:<entry>`` when ``<entry>`` is a symbolic link whose target, read next to it, is a
# regular file and not a link again (#525: no way out of its directory through another link),
# ``L:<dir>`` a link, ``M:<dir>`` missing,
# ``N:<dir>`` not a directory, otherwise ``D:<dir>`` and ``e:<type>:<uid>:<name>`` for each
# entry (``find``'s ``%y`` and ``%U``), followed by ``t:<target>`` when it is a symbolic link
# (``%l``, #525); ``E:`` at the end, when everything was read. An exit
# status other than 0 when an entry cannot be removed or a directory listed. Removing never
# follows a link; only the system's tools, as for ``_PROBE``.
_CLI_STATE_PROBE = r'''PATH=/usr/bin:/bin
h=$1; shift
for a; do
    k=${a%%:*} r=${a#*:}
    case $k in
        x) d=$h/${r%/*}
           if [ -d "$d" ] && ! [ -L "$d" ]; then
               find "$d" -mindepth 1 -maxdepth 1 -name "${r##*/}" -exec rm -rf -- {} + || exit 1
           fi ;;
        k) d=$h/$r
           if [ -L "$d" ]; then
               t=$(find "$d" -maxdepth 0 -printf '%l/') || exit 1
               t=${d%/*}/${t%/}
               if [ -f "$t" ] && ! [ -L "$t" ]; then printf 'F:%s\0' "$r"; fi
           fi ;;
        l) d=$h/$r
           if [ -L "$d" ]; then printf 'L:%s\0' "$r"
           elif ! [ -e "$d" ]; then printf 'M:%s\0' "$r"
           elif ! [ -d "$d" ]; then printf 'N:%s\0' "$r"
           else
               printf 'D:%s\0' "$r"
               find "$d" -mindepth 1 -maxdepth 1 -printf 'e:%y:%U:%f\0' \
                   -type l -printf 't:%l\0' || exit 1
           fi ;;
    esac
done
printf 'E:\0'
'''


def cli_state_problems(home, records, denied=(), root_uid=0):
    """The problems of ``CLI_DIRS`` in ``home`` from ``records``, the output of
    ``_CLI_STATE_PROBE`` (bytes, #517). Each directory must be listed, and hold only entries
    of ``allowed_entries(denied)`` of the right type, the sealed entries of ``CLI_SEALED``
    and the directories of ``CLI_DIRS``, these two of ``root_uid``. A symbolic link only as an
    entry of ``CLI_LINKS``, whose target, the ``t:`` record after it, ``link_allowed`` accepts
    and an ``F:`` record says is a regular file, not a link again (#525). The root of the home
    (``HOME_ROOT``, #792) must be listed too, and hold only what ``home_entry_problems``
    admits. Each problem names the entry."""
    home = Path(home)
    allowed = allowed_entries(denied)
    links = dict(CLI_LINKS)
    problems, listed, current, ended = [], set(), None, False
    listing = records.split(b'\0')
    regular = {os.fsdecode(r[2:]) for r in listing if r.startswith(b'F:')}
    for index, record in enumerate(listing):
        kind, _, rest = record.partition(b':')
        where = os.fsdecode(rest)
        if kind == b'E':
            ended = True
        elif kind in (b'L', b'M', b'N'):
            listed.add(where)
            problems.append(f'{home / where} is ' + {b'L': 'a symbolic link',
                                                      b'M': 'missing',
                                                      b'N': 'not a directory'}[kind])
        elif kind == b'D':
            listed.add(where)
            current = where if where in allowed or where == HOME_ROOT else None
        elif kind == b'e' and current == HOME_ROOT:
            problems += home_entry_problems(home, rest, root_uid)
        elif kind == b'e' and current is not None:
            fields = rest.split(b':', 2)
            if len(fields) != 3:
                problems.append(f'{home / current}: an entry could not be read')
                continue
            kind, uid, name = (os.fsdecode(f) for f in fields)
            entry = f'{current}/{name}'
            if entry in CLI_DIRS or entry in CLI_SEALED:
                if uid != str(root_uid):
                    what = 'directory of the CLIs' if entry in CLI_DIRS else 'sealed entry'
                    problems.append(f'{home / entry} is a {what} that is not root\'s (owner '
                                    f'{uid}): the agent user made it')
                elif entry in CLI_DIRS and kind != 'd':
                    problems.append(f'{home / entry} is not a directory (type {kind!r})')
                continue
            matched = [(pattern, types) for pattern, types in allowed[current]
                       if fnmatch.fnmatchcase(name, pattern)]
            if not matched:
                problems.append(f'{home / current} holds {_shown(name)} (type {kind!r}), '
                                'which is not in the list of the entries the CLIs may keep '
                                '(CLI_ALLOWED of devloop/agentuser.py)')
                continue
            fitting = [pattern for pattern, types in matched if kind in types]
            if not fitting:
                problems.append(f'{home / current} holds {_shown(name)} of type {kind!r}, '
                                f'where the list of the entries of the CLIs wants '
                                f'{matched[0][1]!r}')
            elif kind == 'l':
                # #525: a link only where CLI_LINKS allows it, to a file of its directory.
                target = None
                if index + 1 < len(listing) and listing[index + 1].startswith(b't:'):
                    target = os.fsdecode(listing[index + 1][2:])
                inside = links.get(f'{current}/{fitting[0]}')
                if target is None:
                    problems.append(f'{home / current} holds {_shown(name)}, a symbolic link '
                                    'whose target could not be read')
                elif inside is None or not link_allowed(target, inside):
                    problems.append(f'{home / current} holds {_shown(name)}, a symbolic link '
                                    f'to {_shown(target)}, which does not lead to a file of '
                                    f'{inside}/ next to it with a relative path (CLI_LINKS of '
                                    'devloop/agentuser.py)')
                elif f'{current}/{name}' not in regular:
                    problems.append(f'{home / current} holds {_shown(name)}, a symbolic link '
                                    f'to {_shown(target)}, which is not a regular file: a link '
                                    f'again, that could lead out of {inside}/, or missing '
                                    '(CLI_LINKS of devloop/agentuser.py)')
    for parent in (*CLI_DIRS, HOME_ROOT):
        if parent not in listed:
            problems.append(f'{home / parent} was not listed')
    if not ended:
        problems.append(f'the listing of the directories of the CLIs in {home} did not end')
    return problems


def home_entry_problems(home, record, root_uid=0):
    """The problems of an entry at the root of ``home`` (ADR 0011, D6, #792), from ``record``,
    ``<type>:<uid>:<name>`` of ``_CLI_STATE_PROBE``: a directory of the CLIs, a sealed entry of
    ``CLI_SEALED`` or of ``HOME_SEALED``, these of ``root_uid`` (a directory of the CLIs a
    directory), or an entry of ``HOME_ALLOWED`` of its type. As ``agent_home_entry_known`` of
    ``ops/lib.sh``, for ``ops/host/check-host.sh``."""
    fields = record.split(b':', 2)
    if len(fields) != 3:
        return [f'{home}: an entry could not be read']
    kind, uid, name = (os.fsdecode(f) for f in fields)
    dirs = {d for d in CLI_DIRS if '/' not in d}
    sealed = {e for e in CLI_SEALED if '/' not in e} | {n for n, _ in HOME_SEALED}
    if name in dirs or name in sealed:
        if uid != str(root_uid):
            what = 'directory of the CLIs' if name in dirs else 'sealed entry'
            return [f'{home / name} is a {what} that is not root\'s (owner {uid}): the agent '
                    'user made it, and the turns after it would read it '
                    '(ops/host/setup-agent-user.sh seals it)']
        if name in dirs and kind != 'd':
            return [f'{home / name} is not a directory (type {kind!r})']
        return []
    matched = [types for pattern, types in HOME_ALLOWED if fnmatch.fnmatchcase(name, pattern)]
    if not matched:
        return [f'{home} holds {_shown(name)} (type {kind!r}), which is not in the list of the '
                'entries admitted at the root of the home (HOME_ALLOWED of '
                'devloop/agentuser.py): a turn may have left it for the turns after it']
    if not any(kind in types for types in matched):
        return [f'{home} holds {_shown(name)} of type {kind!r}, where the list of the entries '
                f'admitted at the root of the home wants {matched[0]!r}']
    return []


def _entries(path):
    """``path`` itself and what it lists, as the dispatcher's user sees it."""
    path = Path(path)
    try:
        return [path, *sorted(path.iterdir())]
    except OSError:
        return [path]


def cli_items(home):
    """The probe items of the CLIs in ``home``, the agent user's home (#438): what a turn must
    not change for the turns after it, and what the CLIs must write (#494)."""
    home = Path(home)
    return ([('cli', home / d) for d in CLI_DIRS]
            + [('sealed', home / p) for p in CLI_SEALED]
            + [('bin', home / '.local' / 'bin' / cli) for cli in CLIS]
            + [('rw', home / p) for p in CLI_WRITABLE])


def _private(path, what=None):
    """Raise AgentUserError unless ``path`` (``what`` in it, when given) is a directory, or a
    regular file, of the dispatcher's user that no one else can reach: ``path`` neither a link
    nor open to the group class (the mask of its ACL, which bounds its named entries) or to the
    others."""
    try:
        info = os.lstat(path)
        inner = os.lstat(Path(path) / what) if what else info
    except OSError as exc:
        raise AgentUserError(f'the git probe in {path}: {exc}') from exc
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077):
        raise AgentUserError(f'the git probe in {path}: not a directory of the dispatcher\'s '
                             f'user alone (mode {stat.S_IMODE(info.st_mode):o}): another user '
                             'could change what its git commands read')
    if what and (not stat.S_ISREG(inner.st_mode) or inner.st_uid != os.geteuid()):
        raise AgentUserError(f'the git probe in {path}: {what} is not a file of the '
                             'dispatcher\'s user')


def _open_to_group(path):
    """Give the group class of ``path`` and of what it holds (with an ACL, its mask: the agent
    user's entry inherited from the shared directory) read and search, never write: what the
    git probe needs (#500). ``path`` last, so nothing in it is in reach before it is read-only."""
    for top, dirs, files in os.walk(path, topdown=False):
        for name in files:
            entry = os.path.join(top, name)
            info = os.lstat(entry)
            if stat.S_ISREG(info.st_mode):
                os.chmod(entry, 0o750 if info.st_mode & 0o100 else 0o640)
        for name in dirs:
            entry = os.path.join(top, name)
            if not os.path.islink(entry):
                os.chmod(entry, 0o750)
    os.chmod(path, 0o750)


def probe_worktree(path):
    """Make in ``path``, a new directory of the dispatcher's user alone (mode ``0700``), a
    repository ``main`` and a linked worktree of it, ``worktree``, laid out as the worktrees of
    devloop are, and return the worktree (#500). The git commands run as the dispatcher's user
    read no config the agent user can write: ``path`` is refused unless private, and checked
    again after ``git init``, with its ``.git/config``; no system or global config, no hook and
    no fsmonitor program (``core.fsmonitor=false`` on every command). Only then does the group
    class (the agent user's ACL entry) get read and search on it, never write. Raises
    AgentUserError when git fails or ``path`` is not private."""
    _private(path)
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, LC_ALL='C',
               GIT_AUTHOR_NAME='devloop', GIT_AUTHOR_EMAIL='devloop@localhost',
               GIT_COMMITTER_NAME='devloop', GIT_COMMITTER_EMAIL='devloop@localhost')
    main, worktree = Path(path) / 'main', Path(path) / 'worktree'
    git = ['git', '-c', f'core.hooksPath={os.devnull}', '-c', 'core.fsmonitor=false']
    for argv in ([*git, 'init', '-q', str(main)],
                 [*git, '-C', str(main), 'commit', '-q', '--allow-empty', '-m', 'probe'],
                 [*git, '-C', str(main), 'worktree', 'add', '-q', '--detach', str(worktree)]):
        try:
            done = subprocess.run(argv, capture_output=True, text=True, timeout=60, env=env)
        except (OSError, subprocess.SubprocessError) as exc:
            raise AgentUserError(f'the git probe in {path}: {exc}') from exc
        if done.returncode != 0:
            raise AgentUserError(f'the git probe in {path}: {" ".join(argv[5:])}: '
                                 f'{(done.stderr or done.stdout).strip()[:500]}')
        _private(path, 'main/.git/config')
    try:
        _open_to_group(path)
    except OSError as exc:
        raise AgentUserError(f'the git probe in {path}: {exc}') from exc
    return worktree


def check(agent_user, key_dir, state_dir, local_config=None, me=None, git_dir=None, env=None):
    """Refuse an agent user that does not isolate (#415). It must be another user than the
    dispatcher's (``me``, default: the effective user) and able to run through sudo. It must
    not read nor enter ``key_dir`` and any entry of ``state_dir`` but the worktrees and the
    shared directory (refusing to enter covers what they hold, also in a directory it could
    enter without listing it), nor read the keys, the overlay ``local_config`` and ``state_dir``
    itself (it only enters it). It must not write anything in ``git_dir`` (the repository's
    ``.git``), nor the worktrees directory and the fixed directories of the shared one, which
    it must enter; it must write the directories the dispatcher makes for its turns and test
    runs, and read the schemas. It must not write, own, create, rename nor remove the files of
    the CLIs in its home that later turns use (``cli_items``, #438), and must write the entries
    its CLIs create on their first use (``CLI_WRITABLE``, #494). The configuration of codex,
    read as the agent user, must turn its memories off (``codex_config_problems``, #517). Git,
    run as the agent user
    with ``env`` (the environment of the turns, default a minimal one) and the ``safe.directory``
    a turn gets, must work in a linked worktree of the dispatcher's user, made for the check in
    a directory of its own in the shared one (``probe_worktree``, #500); only when the probe
    above finds nothing, so that the agent user cannot write where the dispatcher's git runs.
    Raises AgentUserError, listing every problem."""
    me = me if me is not None else pwd.getpwuid(os.geteuid()).pw_name
    if agent_user.name == me:
        raise AgentUserError(f'agent_user.name: {me!r} is the dispatcher\'s own user: agents '
                             'need a user of their own')
    state = Path(state_dir)
    exempt = {state / WORKTREES_DIR, state / SHARED_DIR}
    items = [('list', state)]
    items += [('secret', p) for p in _entries(Path(key_dir).expanduser())]
    items += [('secret', p) for p in _entries(state)[1:] if p not in exempt]
    if local_config:
        items.append(('secret', Path(local_config)))
    if git_dir:
        items.append(('tree', Path(git_dir)))
    items += cli_items(agent_user.home)
    shared = SharedDir(state / SHARED_DIR)
    items += [('ro', state / WORKTREES_DIR), ('ro', shared.path)]
    made = []
    try:
        try:
            for sub in (SCHEMAS, TURNS, TMP):
                shared.ensure(sub)
                items.append(('ro', shared.path / sub))
            for sub in (TURNS, TMP):
                made.append((sub, shared.new_dir(sub, '.check-')))
                items.append(('rw', made[-1][1]))
            schema = shared.write(SCHEMAS, f'.check-{secrets.token_hex(6)}.json', b'{}\n')
            made.append((SCHEMAS, schema))
            items.append(('rd', schema))
        except OSError as exc:
            raise AgentUserError(f'the shared directory {shared.path}: {exc}') from exc
        found = agent_user.probe(items)
        unknown = agent_user.cli_state()  # only the entries of the list (#517)
        unknown += agent_user.codex_config()  # the memories of codex off (#517)
        refused = None
        # The git probe only where the agent user cannot write the shared directory: the
        # repository is made there by the dispatcher's user, in a directory of its own (#500).
        if not found:
            try:
                made.append((TMP, shared.new_dir(TMP, '.check-git-', mode=0o700)))
            except OSError as exc:
                raise AgentUserError(f'the shared directory {shared.path}: {exc}') from exc
            refused = agent_user.git_probe(probe_worktree(made[-1][1]), env)
    finally:
        for sub, path in made:
            try:
                if sub == SCHEMAS:
                    shared.remove(sub, path.name)
                else:
                    shared.remove_dir(sub, path.name)
            except OSError:
                pass
    problems = [f'{agent_user.name} {_PROBLEMS[problem]} {path}'
                for problem, path in dict.fromkeys(found)]
    problems += unknown
    if refused:
        problems.append(refused)
    if problems:
        raise AgentUserError('the agent user does not isolate: ' + '; '.join(problems)
                             + ' (ops/host/setup-agent-user.sh prepares the permissions; '
                               '[agent_user] check = false skips this check, in development only)')
