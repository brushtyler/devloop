"""Thin wrapper over the `gh` CLI. All GitHub state devloop relies on goes through here.

Every call goes to GitHub through `gh api`, REST or GraphQL, which behaves the same across `gh`
versions and, alone among the commands of `gh`, prints the headers of the answers, where GitHub
declares the wait of a limit of its API (#1159): the reads that were porcelain commands (`issue
list/view`, `pr list/view`, `label list`) are GraphQL or REST queries that give the same fields,
and the merge and the labels are written with REST. Only the logs of GitHub Actions are read
with `gh run view`, which downloads and cuts them.

``GitHub`` is the concrete adapter of the ports of ``devloop.ports`` (``Tracker``,
``CodeReview`` and ``CI``); the dispatcher depends on the ports, not on this class.
"""

import json
import math
import os
import re
import subprocess
import sys
import threading
import time
from datetime import datetime
from urllib.parse import quote

from .apilimit import LENGTHENED, OPENED
from .apipages import Pages
from .ports import summarize_checks

_RUN_ID = re.compile(r'/actions/runs/(\d+)')
_JOB_ID = re.compile(r'/actions/runs/\d+/job/(\d+)')
# The text of an issue and its ``labeled`` and ``renamed`` events, read forwards one page at a
# time from ``$after`` (#483: every page, not only the latest 100 events).
_ISSUE_HISTORY = (
    'query($owner:String!,$name:String!,$number:Int!,$after:String){'
    'repository(owner:$owner,name:$name){'
    'issue(number:$number){title body author{__typename login} lastEditedAt '
    'editor{__typename login} '
    'timelineItems(itemTypes:[LABELED_EVENT,UNLABELED_EVENT,RENAMED_TITLE_EVENT,ISSUE_COMMENT],'
    'first:100,after:$after){'
    'pageInfo{hasNextPage endCursor} nodes{__typename '
    '... on LabeledEvent{createdAt actor{__typename login} label{name}} '
    '... on UnlabeledEvent{createdAt actor{__typename login} label{name}} '
    '... on RenamedTitleEvent{createdAt actor{__typename login}} '
    '... on IssueComment{databaseId createdAt author{__typename login}}}}}}}')
# The events of a label in ``GitHub.issue_history``, by their GraphQL type.
_LABEL_EVENTS = {'LabeledEvent': 'labeled', 'UnlabeledEvent': 'unlabeled'}
# A comment in the ``timeline`` of ``GitHub.issue_history``.
_COMMENT = 'comment'
# The most pages ``GitHub.issue_history`` reads (#483): far more than any issue has. Past them
# the read is incomplete.
_HISTORY_PAGES = 100
# Native dependencies of an issue (#277): the issues that block it, with their state and the
# reason of their closure (#671; GitHub allows at most 50 per issue) and the PRs GitHub links to
# them as closing them (#671, any branch: a closing keyword or the "Development" sidebar), and
# who added each "blocked by" (the timeline events, read backwards one page at a time, from
# ``$before``).
_ISSUE_DEPENDENCIES = (
    'query($owner:String!,$name:String!,$number:Int!,$before:String){'
    'repository(owner:$owner,name:$name){'
    'issue(number:$number){author{__typename login} '
    'blockedBy(first:50){nodes{number state stateReason repository{nameWithOwner} '
    'closedByPullRequestsReferences(first:20){nodes{number state author{__typename login}}}}} '
    'timelineItems(itemTypes:[BLOCKED_BY_ADDED_EVENT],last:100,before:$before){'
    'pageInfo{hasPreviousPage startCursor} nodes{__typename '
    '... on BlockedByAddedEvent{createdAt actor{__typename login} '
    'blockingIssue{number repository{nameWithOwner}}}}}}}}')
# The reads that were porcelain commands of `gh` (`gh issue list/view`, `gh pr list/view`),
# made with `gh api graphql` (#1159): only `gh api` prints the headers of the answers, where
# GitHub declares the wait of a limit. ``_porcelain`` gives their nodes the form the porcelain
# ``--json`` gave them: an author as ``_porcelain_author``, the labels as a list.
_AUTHOR = 'author{__typename login ... on User{id name}}'
_LABELS = 'labels(first:100){nodes{id name description color}}'
_PAGE = 'pageInfo{hasNextPage endCursor}'
_PR = f'number title body {_LABELS} headRefName headRefOid {_AUTHOR} isCrossRepository'
# The fields of a comment of `gh issue view --json comments`; its author a bare login, as there.
_ISSUE_COMMENT = ('id author{login} authorAssociation body createdAt includesCreatedEdit '
                  'isMinimized minimizedReason url viewerDidAuthor')
# GraphQL gives ``mergeStateStatus`` with this preview, as `gh` asks for it.
_MERGE_INFO = ('-H', 'Accept: application/vnd.github.merge-info-preview+json')


def _pr_list_query(states, fields, head=False):
    """The query of the PRs of the repository in ``states`` (GraphQL, comma separated), newest
    first as `gh pr list` lists them, with ``_PR`` and ``fields``; only those whose head is
    ``$head`` with ``head``."""
    branch = ',$head:String!' if head else ''
    return ('query($owner:String!,$name:String!,$first:Int!,$after:String' + branch + '){'
            'repository(owner:$owner,name:$name){'
            f'pullRequests(states:[{states}],{"headRefName:$head," if head else ""}'
            'first:$first,after:$after,orderBy:{field:CREATED_AT,direction:DESC}){'
            f'{_PAGE} nodes{{{_PR} {fields}}}}}}}}}')


def _issue_list_query(label=False):
    """The query of the open issues, newest first as `gh issue list` lists them, with
    ``$label`` only with ``label``."""
    labels = ',$label:String!' if label else ''
    return ('query($owner:String!,$name:String!,$first:Int!,$after:String' + labels + '){'
            'repository(owner:$owner,name:$name){'
            f'issues(states:[OPEN],{"labels:[$label]," if label else ""}'
            'first:$first,after:$after,orderBy:{field:CREATED_AT,direction:DESC}){'
            f'{_PAGE} nodes{{number title {_AUTHOR} {_LABELS}}}}}}}}}')


# An issue or a PR, as `gh issue view` reads either, with its comments one page at a time. Its
# ``state`` under an alias of its own for each kind: ``IssueState`` and ``PullRequestState`` are
# two types, which GraphQL does not merge under one name, even in fragments that exclude each
# other; ``issue`` gives it back as ``state``.
_ISSUE_STATES = (('Issue', 'issueState'), ('PullRequest', 'prState'))
_COMMENTS = f'comments(first:100,after:$after){{{_PAGE} nodes{{{_ISSUE_COMMENT}}}}}'
_ISSUE_VIEW = ('query($owner:String!,$name:String!,$number:Int!,$after:String){'
               'repository(owner:$owner,name:$name){issueOrPullRequest(number:$number){'
               + ''.join(f'... on {kind}{{number title body {alias}:state {_LABELS} '
                         f'{_COMMENTS}}} '
                         for kind, alias in _ISSUE_STATES) + '}}}')


def _pr_view_query(fields):
    """The query of a PR, as `gh pr view` reads it, with ``fields``."""
    return ('query($owner:String!,$name:String!,$number:Int!){'
            f'repository(owner:$owner,name:$name){{pullRequest(number:$number){{{fields}}}}}}}')


# The PRs a search finds, as `gh pr list --search` does.
_PR_SEARCH = ('query($q:String!,$first:Int!,$after:String){'
              'search(query:$q,type:ISSUE,first:$first,after:$after){'
              f'{_PAGE} nodes{{... on PullRequest{{number body {_AUTHOR} createdAt mergedAt}}}}'
              '}}')


def _porcelain_author(actor):
    """A GraphQL ``actor`` as `gh`'s porcelain ``--json`` reports an author (#1159): a user with
    its ``id`` and ``name``, any other actor (an app) as ``app/<slug>`` with ``is_bot``, which
    ``author_login`` reads as ``<slug>[bot]``; None for an author that no longer exists."""
    if not isinstance(actor, dict):
        return None
    if actor.get('__typename') == 'User':
        return {'id': actor.get('id'), 'is_bot': False, 'login': actor.get('login'),
                'name': actor.get('name')}
    return {'is_bot': True, 'login': f'app/{actor.get("login")}'}


def _porcelain(node):
    """A node of the GraphQL reads that replace the porcelain ones (#1159) in the form of their
    ``--json``: its ``author`` as ``_porcelain_author``, its ``labels`` as a list."""
    out = dict(node)
    if 'author' in out:
        out['author'] = _porcelain_author(out['author'])
    if 'labels' in out:
        out['labels'] = [label for label in ((out['labels'] or {}).get('nodes') or ()) if label]
    return out


FAILED_CONCLUSIONS = frozenset({'failure', 'timed_out', 'cancelled', 'action_required',
                                'startup_failure', 'stale'})
_FAILED_CONCLUSIONS = FAILED_CONCLUSIONS
_FAILED_STATUSES = {'failure', 'error'}
# The refusal of the artifact service of GitHub Actions when the storage quota of the account is
# hit (#1146), as the runner logs it in the failed upload step: an error annotation.
ARTIFACT_QUOTA = 'Failed to CreateArtifact: Artifact storage quota has been hit'
_ERROR_ANNOTATION = '##[error]'
# What `gh` reports for an issue or PR that does not exist (deleted, transferred): GraphQL for
# the queries of a PR and of an issue (``pullRequest``, ``issueOrPullRequest``), as for `gh pr
# view` and `gh issue view` before them (#1159), the HTTP status for a REST call.
_NOT_FOUND = re.compile(r'Could not resolve to an? (?:PullRequest|issue)\b|\(HTTP (?:404|410)\)')
# A failed write whose outcome is unknown (#364): GitHub answered 5xx, or the connection failed
# without proof that the request was never sent. An answer 4xx, and a failure before the
# connection opened (`dial tcp`: a name that does not resolve, a refused connection; gh's
# `error connecting to` for a name that does not resolve; a failed TLS handshake), are certain:
# nothing was written.
_HTTP_STATUS = re.compile(r'\bHTTP (\d{3})\b')
# GitHub's refusal of a block the issue already has (#719): a 422 (Unprocessable Entity) whose
# message, in `gh`'s stderr or in the body it prints, says the dependency is already there
# ("already ...", the validation code `already_exists`). GitHub answers 422 for other causes
# too (another failed validation, an endpoint spammed): none of them is a duplicate.
_UNPROCESSABLE = re.compile(r'\(HTTP 422\)')
_ALREADY = re.compile(r'\balready(?:\b|_exists\b)', re.IGNORECASE)
_NOT_SENT = re.compile(r'\bdial tcp\b|\berror connecting to\b|\bTLS handshake\b')
# GitHub's refusal of a feature the plan of the repository does not have (#884): a 403 whose
# message asks to upgrade, as for the rulesets and the branch protection of a private repository
# on the free plan. A 403 for any other cause (the permissions of the token) is not one.
_FORBIDDEN = re.compile(r'\(HTTP 403\)')
_PLAN = re.compile(r'Upgrade to GitHub Pro or make this repository public to enable this '
                   r'feature')
# A transient error of GitHub for a read (#1081), when `gh` reports no HTTP status: GitHub's
# "No server is currently available to service your request", or a connection refused or lost
# before the answer. A timeout of the call is not one: it already spent the time of the step.
_TRANSIENT = re.compile(r'No server is currently available to service your request'
                        r'|\bconnection refused\b|\bconnection reset\b|\bunexpected EOF\b'
                        r'|\bbroken pipe\b', re.IGNORECASE)
# The limits of the GitHub API (#1159, ``api_limit``), in `gh`'s stderr:
# the secondary one by its name (or the older "abuse detection"), the primary one by GitHub's
# "API rate limit exceeded" (REST) or "already exceeded" (GraphQL), or its type ``RATE_LIMITED``,
# or a 429 without a message. A 403 that names no limit is a refusal of a permission: no limit.
_SECONDARY_LIMIT = re.compile(r'\bsecondary rate limit|\babuse detection mechanism', re.I)
_PRIMARY_LIMIT = re.compile(r'\bAPI rate limit (?:already )?exceeded\b|\bRATE_LIMITED\b'
                            r'|\bHTTP 429\b', re.I)
# The wait an answer declares (#1159), in its headers: seconds, or the epoch of the reset once
# no call is left.
_RETRY_AFTER = re.compile(r'^\s*retry-after:\s*(\d+)\s*$', re.I | re.M)
_RATE_RESET = re.compile(r'^\s*x-ratelimit-reset:\s*(\d+)\s*$', re.I | re.M)
_RATE_REMAINING = re.compile(r'^\s*x-ratelimit-remaining:\s*(\d+)\s*$', re.I | re.M)
# The headers of an answer as `gh api --include` prints them before its body (#1159), for each
# page of a paginated read: the status line, then a ``Name: value`` line for each header, then
# an empty line. ``_HEADERS_AT`` finds the first, at the start of the output; ``_PAGE_HEADERS``
# those of the next pages, at the start of a line.
_HEADER_BLOCK = (r'HTTP/\d+(?:\.\d+)? \d{3}[^\r\n]*\r?\n'
                 r"(?:[!#$%&'*+\-.^_`|~0-9A-Za-z]+:[^\r\n]*\r?\n)*\r?\n")
_HEADERS_AT = re.compile(_HEADER_BLOCK)
_PAGE_HEADERS = re.compile(r'(?m)^' + _HEADER_BLOCK)
_HEADERS_AT_BYTES = re.compile(_HEADER_BLOCK.encode())
# The next page of a paginated REST answer (#1161), in its ``Link`` header, and the prefix of
# the addresses of the API that `gh api` takes as a path.
_LINK = re.compile(r'^\s*link:\s*(.*?)\s*$', re.I | re.M)
_LINK_NEXT = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')
_API_PREFIX = 'https://api.github.com/'
# The fields of a GitHub Actions job that ``CI.failed_log`` reads to keep its failed steps
# (#1159, ``localtests.failed_step_slices``).
_LOG_JOB = '{id, name, status, conclusion, steps}'
# The porcelain commands of `gh` that only read (#1081): any other one may write.
_PORCELAIN_READS = {('issue', 'list'), ('issue', 'view'), ('pr', 'list'), ('pr', 'view'),
                    ('label', 'list'), ('run', 'view')}
# The options of `gh api` that send fields: without ``-X`` they make the request a POST.
_API_FIELDS = {'-f', '-F', '--field', '--raw-field', '--input'}
# The exit codes of coreutils ``timeout`` once it stopped its command (#397): 124 after SIGTERM,
# 137 (128 + 9) after SIGKILL.
_TIMED_OUT = (124, 137)
# The temporary directory of devloop's `gh` (``GitHub.tmp_dir``, #545), in ``state_dir``.
GH_TMP_DIR = 'gh-tmp'


class GitHubError(RuntimeError):
    pass


class GitHubNotFound(GitHubError):
    """GitHub answered that the object asked for does not exist: an explicit result, unlike a
    failed call."""


class GitHubDuplicate(GitHubError):
    """GitHub refused to add a native "blocked by" the issue already has (#719): an answer 422
    (Unprocessable Entity) that says so, and nothing was written. ``add_blocked_by`` raises it
    only then: any other failure (a 422 for another cause, 403, 5xx, a timeout) proves no
    duplicate."""


class GitHubPlanUnavailable(GitHubError):
    """GitHub answered 403 because the plan of the repository does not have the feature asked
    for (#884): "Upgrade to GitHub Pro or make this repository public to enable this feature".
    An explicit answer, unlike a failed call or a 403 for the permissions of the token."""


class GitHubUncertain(GitHubError):
    """A ``comment``, ``edit_comment``, ``submit_review`` or ``create_pr`` whose outcome is
    unknown (#364, ADR 0001 "Porta del tracker"; the last two since #385, only for the outbox of
    the publications, ``GitHub.uncertain_publications``): a timeout, a
    connection lost after sending, a 5xx answer. Unlike any other ``GitHubError``, the write may
    have taken effect: ``ports.reconcile_comment`` tells whether a comment did, the outbox of
    the publications (``outbox.Outbox``) whether any of them did. Being a ``GitHubError``, it is
    handled as a failed write wherever nothing reconciles it."""


class GitHubRateLimited(GitHubError):
    """A call refused by a limit of the GitHub API (#1159, ``api_limit``), or not sent because
    the wait of that limit (``apilimit.Limits``) still runs for the identity of the client:
    nothing was written. ``kind`` is ``primary`` or ``secondary``, ``left`` the seconds of the
    wait still to go when it was raised. Never a refusal of a permission."""

    def __init__(self, message, kind=None, left=0):
        super().__init__(message)
        self.kind = kind
        self.left = left


def rate_limited(exc):
    """The ``GitHubRateLimited`` of ``exc`` or of the errors it was raised from, or None: a tick
    that failed for a limit of the GitHub API (#1159), whatever error the dispatcher made of
    it."""
    seen = set()
    while exc is not None and id(exc) not in seen:
        if isinstance(exc, GitHubRateLimited):
            return exc
        seen.add(id(exc))
        exc = exc.__cause__ or exc.__context__
    return None


def api_limit(text):
    """The limit of the GitHub API that refused a call whose `gh` reported ``text`` on stderr
    (#1159): ``secondary``, ``primary`` or None, a refusal of a permission (a 403 that names no
    limit) included."""
    if _SECONDARY_LIMIT.search(text):
        return 'secondary'
    if _PRIMARY_LIMIT.search(text):
        return 'primary'
    return None


def declared_wait(headers, now):
    """The end of the wait an answer of GitHub declares in its ``headers`` (#1159), an epoch,
    or None: its ``Retry-After`` seconds from ``now``, else its ``X-RateLimit-Reset`` when its
    ``X-RateLimit-Remaining`` is 0, as GitHub documents them. Every answer carries the reset of
    the hour: with calls still left it declares no wait (a secondary limit without
    ``Retry-After``)."""
    retry = _RETRY_AFTER.search(headers)
    if retry:
        return now + int(retry.group(1))
    remaining, reset = _RATE_REMAINING.search(headers), _RATE_RESET.search(headers)
    if remaining and reset and int(remaining.group(1)) == 0:
        return float(reset.group(1))
    return None


def split_headers(out, paginated=False):
    """``(body, headers)`` of the stdout ``out`` of a `gh api --include` (#1159): the output
    without the headers `gh` printed before each answer, as the callers parse it, and the
    headers of the last answer, the one that failed when the call failed ('' without any: `gh`
    got no answer). ``out`` may be bytes (``binary``): its headers are decoded. The headers of
    the first answer are looked for only at the start of the output; those of the next pages
    of a ``paginated`` read at the start of a line, where its pages (the JSON lines of its
    ``--jq``) never put an ``HTTP/`` line."""
    if isinstance(out, bytes):
        found = _HEADERS_AT_BYTES.match(out)
        if not found:
            return out, ''
        return out[found.end():], found.group(0).decode('utf-8', 'replace')
    found = _HEADERS_AT.match(out or '')
    if not found:
        return out, ''
    if not paginated:
        return out[found.end():], found.group(0)
    blocks = [m.group(0) for m in _PAGE_HEADERS.finditer(out)]
    return _PAGE_HEADERS.sub('', out), blocks[-1]


def next_page(headers):
    """The endpoint of the next page that the ``headers`` of a paginated REST answer link
    (``Link: <…>; rel="next"``, #1161), as `gh api` takes it, or None on the last page: a path
    for an address of ``api.github.com``, the whole address otherwise."""
    for link in _LINK.finditer(headers or ''):
        found = _LINK_NEXT.search(link.group(1))
        if found:
            url = found.group(1)
            return url[len(_API_PREFIX):] if url.startswith(_API_PREFIX) else url
    return None


def exhausted_reset(rate_limit):
    """The latest reset among the resources ``GET /rate_limit`` reports exhausted (#1159), an
    epoch, or None."""
    resources = rate_limit.get('resources') if isinstance(rate_limit, dict) else None
    resets = [r['reset'] for r in (resources.values() if isinstance(resources, dict) else ())
              if isinstance(r, dict) and r.get('remaining') == 0
              and isinstance(r.get('reset'), (int, float)) and not isinstance(r['reset'], bool)]
    return float(max(resets)) if resets else None


class LogUnreadable(GitHubError):
    """`gh` ran and could not read the failed log asked for (#545): expired, not yet available,
    a cache it cannot write. The message holds its stderr, cut. Unlike a timeout or no time
    left, it is an answer: the caller goes on without the log, and logs why."""


def _uncertain(stderr):
    """Whether a write that `gh` reported as failed with ``stderr`` may still have taken
    effect: an answer 5xx, or a transport failure not known to precede the request."""
    status = _HTTP_STATUS.search(stderr)
    if status:
        return int(status.group(1)) >= 500
    return not _NOT_SENT.search(stderr)


def _transient(stderr):
    """Whether a read that `gh` reported as failed with ``stderr`` failed for a transient error
    of GitHub (#1081): an answer 5xx, or ``_TRANSIENT`` without an HTTP status. Never an
    object that does not exist, nor any other answer 4xx."""
    if _NOT_FOUND.search(stderr):
        return False
    status = _HTTP_STATUS.search(stderr)
    if status:
        return 500 <= int(status.group(1)) <= 599
    return bool(_TRANSIENT.search(stderr))


def _endpoint_at(args):
    """The index of the endpoint of the `gh api` with ``args``: its first argument after
    ``api`` that is not an option; None without one."""
    return next((i for i, a in enumerate(args) if i > 0 and not a.startswith('-')), None)


def _endpoint(args):
    """The endpoint of the `gh api` with ``args`` (``_endpoint_at``), or None."""
    at = _endpoint_at(args)
    return args[at] if at is not None else None


def _graphql_data(output):
    """The ``data`` of the answer of `gh api graphql` printed as ``output``, ``{}`` without
    one; ``ValueError`` when ``output`` is not JSON."""
    raw = json.loads(output or 'null')
    data = raw.get('data') if isinstance(raw, dict) else None
    return data if isinstance(data, dict) else {}


def _resumable(done):
    """Whether a page of a paginated read that failed with ``done`` may give its answer at a
    new attempt (#1161): not sent or refused for a limit of the GitHub API, or failed for a
    transient error of GitHub (``_transient``). Any other answer (the object no longer exists,
    a query refused) would come again."""
    return getattr(done, 'limited', None) is not None or _transient(done.stderr or '')


def _read_only(args):
    """Whether the `gh` with ``args`` only reads (#1081): a porcelain command of
    ``_PORCELAIN_READS``, a ``gh api`` GET (no ``-X``, no field) or a GraphQL query. Any other
    call may write, ``write=False`` or not (a merge, a label, a workflow dispatched)."""
    if tuple(args[:2]) in _PORCELAIN_READS:
        return True
    if not args or args[0] != 'api' or any(a in ('-X', '--method') or a.startswith('--method=')
                                           for a in args):
        return False
    endpoint = _endpoint(args)
    if endpoint == 'graphql':
        queries = [value for flag, value in zip(args, args[1:])
                   if flag in ('-f', '--raw-field', '-F', '--field')
                   and value.startswith('query=')]
        return bool(queries) and all(not q[len('query='):].lstrip().startswith('mutation')
                                     for q in queries)
    return not any(a in _API_FIELDS for a in args)


def _attempts(attempts):
    """The note of the attempts a read made before its error (#1081), empty for one."""
    return f' ({attempts} attempts)' if attempts > 1 else ''


def _log_unreadable(call, done):
    """``LogUnreadable`` for a failed log read ``call`` whose `gh` exited with ``done``."""
    reason = ' '.join((done.stderr or '').split())[:300] or f'exit {done.returncode}'
    return LogUnreadable(f'{call}: {reason}{_attempts(getattr(done, "attempts", 1))}')


def _log_stderr(line):
    print(line, file=sys.stderr, flush=True)


def _without_host_details(text):
    """``redact.without_host_details`` of ``text``, for the log of a repeated read (#1081)."""
    from .redact import without_host_details  # redact imports this module
    return without_host_details(text)


def _login(who):
    return (who or {}).get('login')


def graphql_login(actor):
    """A GraphQL actor's login in REST form. GraphQL reports a GitHub App (``Bot``) as a bare
    ``<slug>``, indistinguishable from a user; REST and the trust checks use ``<slug>[bot]``."""
    login = _login(actor)
    if login and (actor or {}).get('__typename') == 'Bot' and not login.endswith('[bot]'):
        return login + '[bot]'
    return login


def dropped_block(state, reason):
    """Whether a "blocked by" whose issue is in ``state`` with ``reason`` (``stateReason``) was
    dropped (#671): closed for a reason GitHub gives that is not COMPLETED (NOT_PLANNED,
    DUPLICATE, ...). A closure without a readable reason releases the block, as a completed
    one does."""
    return (state == 'CLOSED' and isinstance(reason, str) and bool(reason)
            and reason.upper() != 'COMPLETED')


def author_login(author):
    """A login in REST form. `gh` porcelain reports an app as ``app/<slug>``; REST and the
    trust checks use ``<slug>[bot]``."""
    login = _login(author)
    if login and (author or {}).get('is_bot') and login.startswith('app/'):
        return login[len('app/'):] + '[bot]'
    return login


class GitHub:
    """The adapter of ``ports.Tracker``, ``ports.CodeReview`` and ``ports.CI`` on GitHub.

    ``token``, when given, is a callable returning the token every call runs with; otherwise
    the ambient ``gh`` login is used. ``time_left``, when given, is a callable returning the
    seconds the calls may still take (None: no limit): each call gets at most that long, and
    none starts once it is spent. It belongs to the thread that sets it: the wait of ``devloop
    run`` bounds its own reads, not those of the actions running meanwhile in other threads on
    the same client (#227)."""

    timeout = 300  # seconds, for each call
    # A write whose `gh` holds the dispatcher lock (``lock_fd``, #397) runs under ``timeout``
    # (coreutils), a limit of its own that does not die with the dispatcher: SIGTERM once the
    # call's timeout is spent, SIGKILL this many seconds later. The call's own timeout, applied
    # by this process, comes ``WRAPPED_GRACE`` seconds after that: killing ``timeout`` first
    # would leave its `gh` running, and holding the lock, with no limit.
    KILL_AFTER = 5
    WRAPPED_GRACE = KILL_AFTER + 10
    # The pauses, in seconds, before each repetition of a read that failed for a transient error
    # of GitHub (#1081): one repetition for each, within the time left (``time_left``).
    READ_RETRY_PAUSES = (5, 15)

    def __init__(self, repo, run=subprocess.run, token=None, time_left=None, tmp_dir=None,
                 log=None, sleep=time.sleep, limit=None):
        self.repo = repo
        # The wait on the limit of the GitHub API of the identity of this client
        # (``apilimit.Limit``, #1159), shared by the processes of the project, or None: then a
        # refusal for a limit is a failed call as any other.
        self.limit = limit
        # The checkpoints of the paginated REST and GraphQL reads of the same identity in the
        # same state_dir (``apipages.Pages``, #1161, #1218), with ``limit`` alone: its `gh api`
        # print the headers of the answers, where GitHub links the next REST page.
        self.pages = (Pages(limit.state_dir, limit.key, clock=limit.now)
                      if limit is not None else None)
        self._run = run
        self._token = token
        # Where the repetitions of the reads are recorded (#1081): devloop's log (``run.log``),
        # or stderr.
        self.log = log or _log_stderr
        self._sleep = sleep
        # The temporary directory of each `gh` (``TMPDIR``, #545), created with mode 700 at the
        # first call, or None for the system's: `gh` keeps there the cache of the logs it
        # downloads (``gh-cli-cache``), which in a ``/tmp`` shared with other users may be
        # theirs, and not writable.
        self.tmp_dir = tmp_dir
        self._local = threading.local()
        self.time_left = time_left
        # The descriptor of the dispatcher lock, set by devloop once it holds it, only with the
        # outbox of the publications on (``apps.Identities.hold``, #385, #397). The `gh` of each
        # write gets it open: no other dispatcher takes the lock while a `gh` of this one runs,
        # even one that outlived it, so the outbox (``outbox.Outbox``) knows that the attempts
        # a stop cut short had ended when the next dispatcher started. That `gh` runs under a
        # timeout of its own (``KILL_AFTER``): a `gh` stuck on the network never holds the lock
        # for ever.
        self.lock_fd = None
        # The descriptor of the repository lock (ADR 0006, R8), set with ``lock_fd`` when
        # devloop holds that lock too: the `gh` of each write keeps it open as well, so that no
        # dispatcher with another state_dir takes over the repository while a publication of
        # this one may still be running.
        self.repo_lock_fd = None
        # Whether a ``submit_review`` or ``create_pr`` whose outcome is unknown raises
        # ``GitHubUncertain`` (#385): only for the outbox of the publications, which reconciles
        # it; without it they fail as any failed write, as before it (#397, ADR 0004, D8).
        self.uncertain_publications = False

    @property
    def time_left(self):
        return getattr(self._local, 'time_left', None)

    @time_left.setter
    def time_left(self, value):
        self._local.time_left = value

    def _gh(self, *args, stdin=None, check=True, write=False, binary=False):
        """Run `gh` with ``args``. ``write``: the call is a ``comment``, ``edit_comment``,
        ``submit_review``, ``create_pr`` or ``edit_pr_title`` (#880), whose timeout or uncertain
        failure raises ``GitHubUncertain`` (#364, #385), and whose `gh`, with ``lock_fd`` set, holds the
        dispatcher lock open and runs under ``timeout`` (#397). ``binary`` (#1062): its stdout
        is returned as bytes, and its stderr decoded.

        A call that only reads (``_read_only``, never with ``write``) and fails for a transient
        error of GitHub (``_transient``: a 5xx answer, a connection refused or lost) is made
        again after each pause of ``READ_RETRY_PAUSES`` (#1081), only while the time left is
        longer than the pause; ``log`` records each repetition. Once they are over the failure
        is the one of a single attempt, with the number of attempts made: in the error raised,
        a repetition's timeout included, and in ``done.attempts`` for the callers that build
        their own (``check=False``).

        With ``limit`` (#1159), no call starts while the wait of a limit of the GitHub API runs
        for the identity of the client: its result is a failure that names the wait, never sent
        (``GitHubRateLimited`` with ``check``). A call refused for a limit (``api_limit``)
        opens or extends that wait, with the end GitHub declares when there is one, and raises
        ``GitHubRateLimited`` with ``check``; the first call that succeeds after the wait ends
        the episode. Each opening, extension and end is logged once, by the client that made
        it. The wait is asked again before each repetition of a read: one opened during its
        pause, by another client, stops it unsent.

        With ``pages`` (#1161), a paginated REST read (`gh api --paginate`) is read one page at
        a time, each page as any call, with a checkpoint after each (``_paged``)."""
        if (self.pages is not None and not write and not binary and '--paginate' in args
                and _read_only(args) and _endpoint(args) not in (None, 'graphql')):
            return self._paged(args, check)
        hold = self.limit.held() if self.limit is not None else None
        if hold is not None:
            return self._not_sent(args, hold, check, write, binary)
        reads = not write and _read_only(args)
        attempt = 1
        while True:
            try:
                done = self._attempt(args, stdin, write, binary)
            except GitHubError as exc:
                if attempt == 1:
                    raise
                # A repetition that times out, or finds no time left: its own error, with the
                # attempts made.
                raise type(exc)(f'{exc}{_attempts(attempt)}') from exc
            if done.returncode == 0 or not reads or not _transient(done.stderr or ''):
                break
            if attempt > len(self.READ_RETRY_PAUSES):
                break
            pause = self.READ_RETRY_PAUSES[attempt - 1]
            left = self.time_left() if self.time_left is not None else None
            # The call and its error without the details of the host; never the token, which
            # is in the environment.
            call = _without_host_details(' '.join(args[:3]))
            reason = _without_host_details(' '.join((done.stderr or '').split())[:300]
                                           or f'exit {done.returncode}')
            if left is not None and left <= pause:
                self.log(f'gh {call}: attempt {attempt} failed with a transient error of GitHub '
                         f'({reason}); not repeated: {max(0, int(left))}s left, the pause is '
                         f'{pause}s')
                break
            self.log(f'gh {call}: attempt {attempt} failed with a transient error of GitHub '
                     f'({reason}); attempt {attempt + 1} in {pause}s')
            self._sleep(pause)
            attempt += 1
            hold = self.limit.held() if self.limit is not None else None
            if hold is not None:
                return self._not_sent(args, hold, check, write, binary, attempts=attempt - 1)
        if attempt > 1:
            # For the callers that build their own error (``check=False``, ``failed_log``).
            done.attempts = attempt
        if self.limit is not None:
            self._limited(args, done)
        if check and done.returncode != 0:
            self._failed(args, done, write, attempts=attempt)
        return done

    def _not_sent(self, args, hold, check, write, binary, attempts=1):
        """The result of the call with ``args`` not sent because the wait ``hold`` of
        ``limit`` runs (#1159): a failure that names it, after the ``attempts`` already made
        (more than one: a read repeated after a transient error), raised with ``check``."""
        done = subprocess.CompletedProcess(
            ['gh', *args], 1, b'' if binary else '',
            f'devloop: not sent: {hold.describe()} ({int(math.ceil(hold.left))}s left)')
        done.limited, done.sent = hold, False
        if attempts > 1:
            done.attempts = attempts
        if check:
            self._failed(args, done, write, attempts=attempts)
        return done

    def _paged(self, args, check):
        """The paginated REST read with ``args`` (`gh api --paginate`, #1161), read one page at
        a time from the ``Link`` of each answer (``next_page``), each page a call of ``_gh``
        with the wait, the repetitions and the record of the limits of any call; its result
        the output of every page, in their order, as `gh api --paginate` gives it.

        After each page with a next one, the checkpoint of the logical read
        (``apipages.Checkpoint``: the repository, the identity of ``pages`` and ``args``) holds
        the pages read and the next one; the same read asked again, after an interruption or a
        restart, starts from there. A page that fails ends the read as a call that fails, with
        no partial result: the checkpoint stays for a failure that a new attempt may not have
        (``_resumable``, a timeout, no time left), and goes for any other. The read that
        reaches its last page drops it. A checkpoint that cannot be read or written is logged:
        the read goes on as without it."""
        query = [a for a in args if a != '--paginate']
        at = _endpoint_at(query)
        done, pages = self._read_pages(
            _without_host_details(' '.join(query[:2])), query, query[at],
            lambda endpoint: (*query[:at], endpoint, *query[at + 1:]),
            lambda done, pages: next_page(getattr(done, 'headers', '')))
        if done.returncode != 0:
            done.stdout = ''.join(pages) + (done.stdout or '')
            if check:
                self._failed(args, done, attempts=getattr(done, 'attempts', 1))
            return done
        done.stdout = ''.join(pages)
        return done

    def _read_pages(self, call, key, start, page, follow, parse=str):
        """The pages of a paginated read (``_paged``, ``_graphql_pages``): ``(done, pages)``,
        ``done`` the result of its last call (a failure when its returncode is not 0, the read
        stopped there) and ``pages`` what ``parse`` made of the output of each page read, in
        their order. ``start`` is the address of the first page, ``page(address)`` the
        arguments of the `gh` that reads the page at ``address`` and ``follow(done, pages)``
        the address of the page after ``pages``, None after the last; an address is a string.

        With ``pages`` (#1161, #1218) the checkpoint of the logical read (``key``, with the
        repository and the identity of ``pages``) holds the output of the pages read and the
        address of the next after each page with a next one, and the same read asked again
        starts from there. A page that fails drops it unless a new attempt may give its
        answer (``_resumable``, a timeout, no time left); the read that reaches its last page
        drops it. A checkpoint that cannot be read, written, or parsed again is logged: the read
        goes on as without it, from its first page when it cannot be resumed. ``call`` names
        the read in the log, without the details of the host."""
        checkpoint = self.pages.of(self.repo, key) if self.pages is not None else None
        saved = None
        if checkpoint is not None:
            try:
                saved = checkpoint.load()
            except OSError as exc:
                self.log(f'gh {call}: the checkpoint of the paginated read could not be read '
                         f'({type(exc).__name__}); read from the first page')
        outputs, pages, address = [], [], start
        if saved is not None:
            try:
                pages = [parse(output) for output in saved[0]]
                page(saved[1])
            except (ValueError, TypeError, RecursionError) as exc:
                self.log(f'gh {call}: the checkpoint of the paginated read could not be read '
                         f'({type(exc).__name__}); read from the first page')
                self._checkpoint(call, checkpoint.drop)
                saved, pages = None, []
            else:
                outputs, address = saved
                self.log(f'gh {call}: resumed from page {len(pages) + 1}, after the '
                         f'{len(pages)} pages of the checkpoint of {self.pages.identity}')
        recorded, failed = saved is not None, False
        while True:
            done = self._gh(*page(address), check=False)
            if done.returncode != 0:
                if checkpoint is not None and not _resumable(done):
                    self._checkpoint(call, checkpoint.drop)
                return done, pages
            outputs.append(done.stdout or '')
            pages.append(parse(outputs[-1]))
            address = follow(done, pages)
            if address is None:
                break
            if checkpoint is None:
                continue
            if not recorded:
                self._checkpoint(call, self.pages.prune)
            recorded = True
            if not failed:
                failed = not self._checkpoint(call, lambda: checkpoint.save(outputs, address))
        if recorded:
            self._checkpoint(call, checkpoint.drop)
        return done, pages

    def _checkpoint(self, call, action):
        """Run ``action`` on the checkpoints of ``pages`` (#1161): False, and logged, when the
        file cannot be written."""
        try:
            action()
        except OSError as exc:
            self.log(f'gh {call}: the checkpoint of the paginated read could not be recorded '
                     f'({type(exc).__name__})')
            return False
        return True

    def _limited(self, args, done):
        """The wait of ``limit`` after the call with ``args`` ended with ``done`` (#1159): ended
        by a success, opened or extended by a refusal for a limit of the GitHub API, which
        ``done.limited`` then names. A file of the waits that cannot be written is logged: the
        call ends as without ``limit``."""
        call = _without_host_details(' '.join(args[:3]))
        try:
            self._record_limit(call, done)
        except OSError as exc:
            self.log(f'gh {call}: the wait on the limit of the GitHub API could not be recorded '
                     f'({type(exc).__name__})')

    def _record_limit(self, call, done):
        if done.returncode == 0:
            ended = self.limit.resume()
            if ended is not None:
                self.log(f'gh {call}: calls resumed after {ended.describe()}')
            return
        # Only stderr, where `gh` writes GitHub's message: the stdout of a paginated read that
        # failed holds the pages already read, whose texts may name a limit.
        kind = api_limit(done.stderr or '')
        if kind is None:
            return
        # Another client may have opened the wait meanwhile: the same episode, which the end
        # this answer declares makes longer when later (``Limits.hit``), with no other call.
        held = self.limit.held()
        headers = getattr(done, 'headers', '')
        declared = declared_wait(headers, self.limit.now())
        if declared is None and held is None and kind == 'primary':
            declared = self._exhausted_reset()
        hold, change = self.limit.hit(kind, declared)
        if change is None and held is not None and hold.until > held.until:
            change = LENGTHENED
        done.limited = hold
        # One notice for the episode and its identity, at its opening, with the end expected
        # (#1263); an extension or a lengthening of the same episode is a line of diagnostics,
        # no notice.
        if change == OPENED:
            self.log(f'gh {call}: refused by the {kind} limit of the GitHub API; no call of '
                     f'{self.limit.key} until the end of the wait, {change}: {hold.describe()}')
        elif change is not None:
            self.log(f'gh {call}: diagnostics of the episode, no notice: refused again by the '
                     f'{kind} limit of the GitHub API, wait {change}: {hold.describe()}')

    def _exhausted_reset(self):
        """The end of the wait of a primary limit whose answer declared none (#1159): the
        reset of the resources exhausted, read from ``GET /rate_limit``, which counts in no
        limit, or None; a failed read of it declares nothing."""
        try:
            done = self._attempt(('api', 'rate_limit'), None, False, False)
            if done.returncode != 0:
                return None
            return exhausted_reset(json.loads(done.stdout or 'null'))
        except (GitHubError, ValueError):
            return None

    def _attempt(self, args, stdin, write, binary):
        """One run of the `gh` of ``_gh``, its result whatever its exit code. With ``limit``
        (#1159) a `gh api` runs with ``--include``: its stdout loses the headers of the
        answers (``split_headers``), and ``headers`` holds those of the last one, where GitHub
        declares the wait of a limit. Every read and write of the client is a `gh api`, the
        logs of GitHub Actions included (``failed_log``, ``job_log``): any other `gh` cannot
        print them ('')."""
        kwargs = {}
        self._time_left(args)  # no token is minted once the time is spent
        if self._token is not None:
            env = {k: v for k, v in os.environ.items() if k not in ('GITHUB_TOKEN', 'GH_TOKEN')}
            kwargs['env'] = dict(env, GH_TOKEN=self._token())
        if self.tmp_dir is not None:
            kwargs['env'] = dict(kwargs.get('env', os.environ), TMPDIR=self._tmp(args))
        held = write and self.lock_fd is not None
        if held:
            kwargs['pass_fds'] = tuple(fd for fd in (self.lock_fd, self.repo_lock_fd)
                                       if fd is not None)
        timeout = self.timeout
        left = self._time_left(args)  # what the mint of the token left
        if left is not None:
            timeout = min(timeout, left)
        command = ['gh', *args]
        included = self.limit is not None and bool(args) and args[0] == 'api'
        if included:
            # Last, so that the command reads as without it.
            command.append('--include')
        if held:
            command = ['timeout', '-k', str(self.KILL_AFTER), str(max(1, math.ceil(timeout))),
                       *command]
        try:
            done = self._run(command, input=stdin, capture_output=True, text=not binary,
                             timeout=timeout + self.WRAPPED_GRACE if held else timeout,
                             **kwargs)
        except subprocess.TimeoutExpired as exc:
            error = GitHubUncertain if write else GitHubError
            raise error(f'gh {" ".join(args[:3])}: timed out after {exc.timeout}s') from exc
        except OSError as exc:
            raise GitHubError(f'{command[0]} could not start: {exc}') from exc
        if held and (done.returncode in _TIMED_OUT or done.returncode < 0):
            # Stopped by its own timeout (124, 137 after SIGKILL), or killed: never an answer.
            raise GitHubUncertain(f'gh {" ".join(args[:3])}: timed out after '
                                  f'{max(1, math.ceil(timeout))}s (exit {done.returncode})')
        if binary and isinstance(done.stderr, bytes):
            done.stderr = done.stderr.decode('utf-8', 'replace')
        if included:
            done.stdout, done.headers = split_headers(done.stdout, '--paginate' in args)
        return done

    @staticmethod
    def _failed(args, done, write=False, attempts=1):
        """Raise the error of the `gh` with ``args`` that failed with ``done``, at the last of
        ``attempts`` (#1081: named when more than one)."""
        stderr = done.stderr or ''
        message = f'gh {" ".join(args[:3])}: {stderr.strip()[:500]}{_attempts(attempts)}'
        # A limit of the GitHub API (#1159): a call never sent, or a refusal, certain unless a
        # write's answer leaves its outcome unknown as before.
        hold = getattr(done, 'limited', None)
        if _NOT_FOUND.search(stderr):
            error = GitHubNotFound
        elif hold is not None and not (write and getattr(done, 'sent', True)
                                       and _uncertain(stderr)):
            raise GitHubRateLimited(message, hold.kind, hold.left)
        elif write and _uncertain(stderr):
            error = GitHubUncertain
        elif _FORBIDDEN.search(stderr) and _PLAN.search(stderr):
            error = GitHubPlanUnavailable
        else:
            error = GitHubError
        raise error(message)

    def _tmp(self, args):
        """``tmp_dir``, created if missing, with mode 700 (#545)."""
        tmp = os.fspath(self.tmp_dir)
        try:
            os.makedirs(tmp, mode=0o700, exist_ok=True)
            os.chmod(tmp, 0o700)
        except OSError as exc:
            raise GitHubError(f'gh {" ".join(args[:3])}: temporary directory {tmp}: '
                              f'{exc}') from exc
        return tmp

    def _time_left(self, args):
        left = self.time_left() if self.time_left is not None else None
        if left is not None and left <= 0:
            raise GitHubError(f'gh {" ".join(args[:3])}: no time left')
        return left

    def _json(self, *args):
        return json.loads(self._gh(*args).stdout or 'null')

    def _json_lines(self, *args):
        return [json.loads(line) for line in self._gh(*args).stdout.splitlines() if line.strip()]

    def _graphql(self, query, variables=(), repo=True, headers=()):
        """The ``data`` of the GraphQL ``query`` read with `gh api graphql` (#1159), with the
        ``variables`` (``(name, value)``: an int as a number, anything else as a string),
        ``$owner`` and ``$name`` of the repository with ``repo``, and the extra ``headers`` of
        `gh api` (``-H``)."""
        return _graphql_data(self._gh(*self._graphql_args(query, variables, repo,
                                                          headers)).stdout)

    def _graphql_args(self, query, variables, repo, headers):
        """The arguments of the `gh api graphql` of ``_graphql``."""
        args = ['api', 'graphql', '-f', f'query={query}']
        if repo:
            owner, name = self.repo.split('/', 1)
            variables = (('owner', owner), ('name', name), *variables)
        for key, value in variables:
            args += ['-F' if isinstance(value, int) else '-f', f'{key}={value}']
        return [*args, *headers]

    def _graphql_pages(self, name, query, variables, follow, scope=(), repo=True, headers=()):
        """The ``data`` of each page of the paginated GraphQL ``query`` (#1218), in the order
        read, as ``_graphql`` gives it: ``follow(pages)`` gives the variables of the
        pagination (``$first``, ``$after``, ``$before``) of the page after ``pages``, the
        ``data`` of those read (``[]`` for the first), and None after the last; ``variables``
        are those of every page. ``scope`` is what else tells the logical read from another
        with the same first page (the most nodes it reads), ``name`` the read in the log.

        Each page is a call of ``_gh``, with the wait, the repetitions and the record of the
        limits of any call, and with ``pages`` the read has the checkpoint of ``_read_pages``,
        its address the variables of the pagination of the next page: a read stopped by a
        limit, an error or a restart starts again from that page, in the same direction, with
        no page lost or read twice. A page that fails raises its error, never a partial
        result."""
        def page(address):
            paging = tuple((key, value) for key, value in json.loads(address))
            return self._graphql_args(query, (*variables, *paging), repo, headers)

        def address(paging):
            return None if paging is None else json.dumps([list(v) for v in paging])

        start = address(follow([]))
        done, pages = self._read_pages(f'api graphql ({name})', [*page(start), *scope], start,
                                       page, lambda done, pages: address(follow(pages)),
                                       parse=_graphql_data)
        if done.returncode != 0:
            self._failed(page(start), done, attempts=getattr(done, 'attempts', 1))
        return pages

    def _graphql_nodes(self, query, path, limit, variables=(), repo=True, headers=()):
        """The nodes of the connection at ``path`` (its keys from ``data``) of the GraphQL
        ``query``, read a page of at most 100 at a time from ``$after`` (``$first``), up to
        ``limit``, as the porcelain read it replaces gave them (``_porcelain``, #1159), with the
        checkpoint of ``_graphql_pages`` (#1218)."""
        def connection(data):
            for key in path:
                data = (data or {}).get(key)
            return data or {}

        def count(pages):
            return sum(1 for data in pages for node in connection(data).get('nodes') or ()
                       if node)

        def follow(pages):
            if not pages:
                return (('first', min(100, limit)),)
            info = connection(pages[-1]).get('pageInfo') or {}
            after, read = info.get('endCursor'), count(pages)
            if (read >= limit or info.get('hasNextPage') is not True or not after
                    or len(pages) >= _HISTORY_PAGES):
                return None
            return ('first', min(100, limit - read)), ('after', after)

        pages = self._graphql_pages(path[-1], query, variables, follow, (f'limit={limit}',),
                                    repo=repo, headers=headers)
        nodes = [_porcelain(node) for data in pages
                 for node in connection(data).get('nodes') or () if node]
        return nodes[:limit]

    # Reads ---------------------------------------------------------------
    def issues_with_label(self, label):
        """The open issues with ``label``, newest first, up to 200, as ``gh issue list``
        reported them: ``{number, title, labels, author}``. Read with `gh api graphql`, as every
        read that was a porcelain command (#1159), whose answers carry their headers."""
        return self._graphql_nodes(_issue_list_query(label=True), ('repository', 'issues'),
                                   200, (('label', label),))

    def issue(self, number):
        """Issue or PR ``number`` as ``gh issue view`` reported it: ``{number, title, body,
        labels, comments, state}``, every comment as there, its author a bare login. Raises
        ``GitHubNotFound`` when it does not exist. The comments are read 100 at a time, with
        the checkpoint of ``_graphql_pages`` (#1218); the rest is that of the first page."""
        def read(data):
            return (data.get('repository') or {}).get('issueOrPullRequest') or {}

        def follow(pages):
            if not pages:
                return ()
            info = (read(pages[-1]).get('comments') or {}).get('pageInfo') or {}
            after = info.get('endCursor')
            if info.get('hasNextPage') is not True or not after or len(pages) >= _HISTORY_PAGES:
                return None
            return (('after', after),)

        pages = [read(data) for data in self._graphql_pages(
            f'comments of #{int(number)}', _ISSUE_VIEW, (('number', int(number)),), follow)]
        issue = next((p for p in pages if p), {})
        comments = [c for p in pages for c in (p.get('comments') or {}).get('nodes') or () if c]
        issue = dict(issue)
        for _, alias in _ISSUE_STATES:  # the fragment of its kind holds it
            if alias in issue:
                issue['state'] = issue.pop(alias)
        return dict(_porcelain(issue), comments=comments)

    def open_issues(self, limit=300):
        """Every open issue (pull requests excluded), up to ``limit``, as ``gh issue list``
        reported it: ``{number, title, author, labels}``, with the author as ``author_login``
        reads it."""
        return self._graphql_nodes(_issue_list_query(), ('repository', 'issues'), limit)

    def open_issue_numbers(self):
        """The numbers of every open issue, pull requests excluded, read with REST page by page
        until the last, without a limit on their count (#656)."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/issues?state=open&per_page=100',
                                '--jq', '.[] | select(.pull_request == null) | .number')

    def issue_state(self, number):
        """``{state, stateReason}`` of issue ``number``, read fresh: ``state`` OPEN or CLOSED,
        ``stateReason`` (COMPLETED, NOT_PLANNED, ...) or None, both in upper case as `gh issue
        view` reports them. Read with REST: older `gh` (2.46 among them) has no ``stateReason``
        field in `gh issue view --json` (#211)."""
        raw = self._json('api', f'repos/{self.repo}/issues/{int(number)}',
                         '--jq', '{state, state_reason}') or {}
        return {'state': (raw.get('state') or '').upper() or None,
                'stateReason': (raw.get('state_reason') or '').upper() or None}

    def issue_author(self, number):
        """``{login, pull_request}`` of issue or PR ``number``, whatever its state: its author's
        login in REST form and whether it is a PR."""
        return self._json('api', f'repos/{self.repo}/issues/{int(number)}', '--jq',
                          '{login: .user.login, pull_request: (.pull_request != null)}')

    def issue_labels(self, number):
        """The names of the labels of issue or PR ``number``, whatever its state, read fresh
        (#676)."""
        return self._json('api', f'repos/{self.repo}/issues/{int(number)}',
                          '--jq', '[.labels[].name]') or []

    def labelled_numbers(self, label):
        """The numbers of the issues and PRs with ``label``, open or closed, read with REST page
        by page (#690): ``devloop status`` checks with it the label of the tracking issues in
        use, which may stay closed."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/issues?labels={quote(label, safe="")}'
                                '&state=all&per_page=100', '--jq', '.[].number')

    def issues_updated_since(self, since):
        """The numbers of the open issues, pull requests excluded, updated at ``since`` (ISO
        8601, UTC) or later, read with REST page by page: a label added or removed updates an
        issue, as a comment does (ADR 0012, P12-2)."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/issues?state=open&since={since}'
                                '&per_page=100',
                                '--jq', '.[] | select(.pull_request == null) | .number')

    def prs_updated_since(self, since):
        """The numbers of the open pull requests updated at ``since`` (ISO 8601, UTC) or later,
        read as :meth:`issues_updated_since`: a ``rev:`` label added or removed updates a PR
        (ADR 0012, P12-3), even when its labels end as they were."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/issues?state=open&since={since}'
                                '&per_page=100',
                                '--jq', '.[] | select(.pull_request != null) | .number')

    def comments_since(self, since):
        """Conversation comments of every issue and PR created or edited at ``since`` (ISO 8601,
        UTC) or later, as ``{id, login, number, body, pull_request}``, ``pull_request`` True
        for a comment of a PR (#656). Read with REST, so an app's login is ``<slug>[bot]``."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/issues/comments?since={since}&per_page=100',
                                '--jq', '.[] | {id, login: .user.login, body, '
                                        'number: (.issue_url | split("/") | last | tonumber), '
                                        'pull_request: (.html_url | test("/pull/"))}')

    def dated_comments(self, since=None, number=None):
        """Conversation comments with their creation time (#256), oldest first, as ``{id,
        login, number, body, created_at, url}``: of issue or PR ``number``, or of every issue
        and PR without it; with ``since`` (ISO 8601, UTC) only those created or edited at that
        time or later. Read with REST, so an app's login is ``<slug>[bot]``."""
        path = (f'repos/{self.repo}/issues/{int(number)}/comments' if number is not None
                else f'repos/{self.repo}/issues/comments')
        query = '?per_page=100' + (f'&since={since}' if since else '')
        return self._json_lines('api', '--paginate', path + query,
                                '--jq', '.[] | {id, login: .user.login, body, created_at, '
                                        'url: .html_url, '
                                        'number: (.issue_url | split("/") | last | tonumber)}')

    def search_prs(self, query):
        """The PRs, in any state, that the GitHub search ``query`` finds (#256), as ``{number,
        body, author, createdAt, mergedAt}``, with the author as ``author_login`` reads it."""
        prs = self._graphql_nodes(_PR_SEARCH, ('search',), 500,
                                  (('q', f'{query} repo:{self.repo} is:pr'),), repo=False)
        return [dict(raw, author={'login': author_login(raw.get('author'))}) for raw in prs]

    def edit_issue_body(self, number, body):
        """Replace the body of issue ``number`` (#256: the report issue)."""
        self._gh('api', '-X', 'PATCH', f'repos/{self.repo}/issues/{int(number)}',
                 '-F', 'body=@-', stdin=body)

    def issue_history(self, number):
        """Title, body and who changed them, with their history: ``{title, body, author,
        last_edited_at, editor, labeled, unlabeled, label_events, timeline, renamed,
        complete}``. ``labeled`` and ``unlabeled`` (the removals, ADR 0012, P12-2) are lists of
        ``(label, login, at)`` and ``renamed`` of ``(login, at)``, oldest first;
        ``label_events`` holds both as ``(event, label, login, at)``, ``event`` ``labeled`` or
        ``unlabeled``, in the order of the timeline, which also orders the events of the same
        second; ``timeline`` holds them with the comments, ``('comment', id, login, at)``, in
        that order, which also orders a comment and a label event of the same second. Logins
        are in REST form (``graphql_login``): an app is ``<slug>[bot]``.

        The events are read forwards, 100 at a time, up to the last page (#483). The text is
        the one of the last read, so it is never older than the events read before it.
        ``complete`` is True only when the last page read says there is no other. A page that
        says nothing about the next one, one that says there is another without its cursor, or
        more than ``_HISTORY_PAGES`` pages leave it False: what needs every event
        (``context.issue_decisions``) then admits nothing. A read stopped on a page resumes
        from it, with the checkpoint of ``_graphql_pages`` (#1218)."""
        def timeline(data):
            return data['repository']['issue']['timelineItems']

        def follow(pages):
            if not pages:
                return ()
            info = timeline(pages[-1]).get('pageInfo') or {}
            after = info.get('endCursor')
            if info.get('hasNextPage') is not True or not after or len(pages) >= _HISTORY_PAGES:
                return None
            return (('after', after),)

        pages = self._graphql_pages(f'timeline of #{int(number)}', _ISSUE_HISTORY,
                                    (('number', int(number)),), follow)
        issue = pages[-1]['repository']['issue']
        nodes = [n for data in pages for n in timeline(data)['nodes'] if n]
        complete = (timeline(pages[-1]).get('pageInfo') or {}).get('hasNextPage') is False
        return {
            'title': issue['title'], 'body': issue['body'] or '',
            'author': graphql_login(issue['author']), 'last_edited_at': issue['lastEditedAt'],
            'editor': graphql_login(issue['editor']),
            'labeled': [((n.get('label') or {}).get('name'), graphql_login(n['actor']),
                         n['createdAt'])
                        for n in nodes if n['__typename'] == 'LabeledEvent'],
            'unlabeled': [((n.get('label') or {}).get('name'), graphql_login(n['actor']),
                           n['createdAt'])
                          for n in nodes if n['__typename'] == 'UnlabeledEvent'],
            'label_events': [(_LABEL_EVENTS[n['__typename']], (n.get('label') or {}).get('name'),
                              graphql_login(n['actor']), n['createdAt'])
                             for n in nodes if n['__typename'] in _LABEL_EVENTS],
            'timeline': [(_LABEL_EVENTS[n['__typename']], (n.get('label') or {}).get('name'),
                          graphql_login(n['actor']), n['createdAt'])
                         if n['__typename'] in _LABEL_EVENTS
                         else (_COMMENT, n.get('databaseId'), graphql_login(n.get('author')),
                               n['createdAt'])
                         for n in nodes if n['__typename'] in (*_LABEL_EVENTS, 'IssueComment')],
            'renamed': [(graphql_login(n['actor']), n['createdAt'])
                        for n in nodes if n['__typename'] == 'RenamedTitleEvent'],
            'complete': complete,
        }

    def issue_dependencies(self, number):
        """The native "blocked by" dependencies of issue ``number`` (#277): ``{author,
        blocked_by, added}``. ``blocked_by`` lists the issues that block it now as ``{repo,
        number, state, state_reason}`` (``state`` OPEN or CLOSED, ``state_reason`` as GitHub
        gives it, such as COMPLETED or NOT_PLANNED, or None, #671; ``repo`` as
        ``owner/name``) and ``prs``, the open PRs that GitHub links to it as closing it, on any
        branch, as ``{number, author}`` (#671, the first 20); ``added`` the events that added a blocker, oldest first, as ``{repo,
        number, by, at}``. Logins are in REST form (``graphql_login``).

        The events are read backwards, 100 at a time, until every open blocker, and every
        dropped one (``dropped_block``), has its latest addition or the timeline is over: such a
        block missing from ``added`` has no event at all, it is never one cut off by a truncated
        read. ``author`` and ``blocked_by`` are those of the first read. A read stopped on a
        page resumes from it, backwards, with the checkpoint of ``_graphql_pages`` (#1218)."""
        def where(node):
            return (node.get('repository') or {}).get('nameWithOwner'), node.get('number')

        def added_on(read):
            return [n for n in read['timelineItems']['nodes']
                    if n.get('__typename') == 'BlockedByAddedEvent' and n.get('blockingIssue')]

        def first(reads):
            return next((read for read in reads if read), reads[-1])

        def follow(pages):
            if not pages:
                return ()
            reads = [data['repository']['issue'] for data in pages]
            found = {where(n['blockingIssue']) for read in reads for n in added_on(read)}
            missing = {where(n) for n in first(reads)['blockedBy']['nodes']
                       if n.get('state') == 'OPEN'
                       or dropped_block(n.get('state'), n.get('stateReason'))} - found
            info = reads[-1]['timelineItems'].get('pageInfo') or {}
            before = info.get('startCursor')
            if not missing or not info.get('hasPreviousPage') or not before:
                return None
            return (('before', before),)

        reads = [data['repository']['issue'] for data in self._graphql_pages(
            f'blocked-by events of #{int(number)}', _ISSUE_DEPENDENCIES,
            (('number', int(number)),), follow)]
        issue = first(reads)
        pages = [added_on(read) for read in reads]
        blocked_by = []
        for node in issue['blockedBy']['nodes']:
            repo, blocker = where(node)
            linked = (node.get('closedByPullRequestsReferences') or {}).get('nodes') or []
            blocked_by.append({'repo': repo, 'number': blocker, 'state': node.get('state'),
                               'state_reason': node.get('stateReason'),
                               'prs': [{'number': pr.get('number'),
                                        'author': graphql_login(pr.get('author'))}
                                       for pr in linked
                                       if isinstance(pr, dict) and pr.get('state') == 'OPEN']})
        added = []
        for page in reversed(pages):  # the oldest page was read last
            for node in page:
                repo, blocker = where(node['blockingIssue'])
                added.append({'repo': repo, 'number': blocker,
                              'by': graphql_login(node.get('actor')),
                              'at': node.get('createdAt')})
        return {'author': graphql_login(issue['author']), 'blocked_by': blocked_by,
                'added': added}

    def issue_target(self, number):
        """``{id, repo, number, state, pull_request}`` of issue or PR ``number`` of the
        repository (#672): its REST id, which the "blocked by" API takes, the repository
        (``owner/name``, or None when unknown) and the number it is in now, which differ from
        the ones asked for an issue transferred elsewhere, since GitHub follows the transfer,
        its state in upper case (OPEN or CLOSED) and whether it is a PR. ``GitHubNotFound``
        when it does not exist."""
        raw = self._json('api', f'repos/{self.repo}/issues/{int(number)}', '--jq',
                         '{id, number, repository_url, state, '
                         'pull_request: (.pull_request != null)}') or {}
        url = raw.get('repository_url') or ''
        repo = url.split('/repos/', 1)[1] if '/repos/' in url else None
        return {'id': raw.get('id'), 'repo': repo or None, 'number': raw.get('number'),
                'state': (raw.get('state') or '').upper() or None,
                'pull_request': bool(raw.get('pull_request'))}

    def add_blocked_by(self, number, issue_id):
        """Add to issue ``number`` the native "blocked by" of the issue whose REST id is
        ``issue_id`` (#672, ``issue_target``). Raises ``GitHubDuplicate`` only when GitHub
        refuses it as a block the issue already has: a 422 whose message, in the stderr or in
        the body, says so (#719); any other failure, a 422 for another cause included, raises
        its own error."""
        args = ('api', '-X', 'POST',
                f'repos/{self.repo}/issues/{int(number)}/dependencies/blocked_by',
                '-F', f'issue_id={int(issue_id)}')
        done = self._gh(*args, check=False)
        if done.returncode == 0:
            return
        stderr = done.stderr or ''
        if (_UNPROCESSABLE.search(stderr)
                and _ALREADY.search(stderr + '\n' + (done.stdout or ''))):
            raise GitHubDuplicate(f'gh {" ".join(args[:3])}: {stderr.strip()[:500]}')
        self._failed(args, done)

    def remove_blocked_by(self, number, issue_id):
        """Remove from issue ``number`` the native "blocked by" of the issue whose REST id is
        ``issue_id`` (#719)."""
        self._gh('api', '-X', 'DELETE',
                 f'repos/{self.repo}/issues/{int(number)}/dependencies/blocked_by/'
                 f'{int(issue_id)}')

    def labelers(self, number, label):
        """Logins of every ``labeled`` event of ``label`` on issue or PR ``number``, oldest
        first, including events of a label removed since."""
        done = self._gh('api', '--paginate', f'repos/{self.repo}/issues/{number}/events',
                        '--jq', f'.[] | select(.event == "labeled" and .label.name == {json.dumps(label)})'
                                ' | .actor.login')
        return done.stdout.split()

    def label_events(self, number, label):
        """The ``labeled`` and ``unlabeled`` events of ``label`` on issue or PR ``number``,
        oldest first, as ``{event, by, at}``."""
        select = (f'select((.event == "labeled" or .event == "unlabeled") '
                  f'and .label.name == {json.dumps(label)})')
        return self._json_lines('api', '--paginate', f'repos/{self.repo}/issues/{number}/events',
                                '--jq', f'.[] | {select} | '
                                        '{event, by: .actor.login, at: .created_at}')

    def label_timeline(self, number):
        """The ``labeled`` and ``unlabeled`` events and the comments of issue or PR ``number``
        in the order of its timeline, which also orders those of the same second, as the
        ``timeline`` of :meth:`issue_history` holds them: ``(event, label, login, at)``, a
        comment as ``('comment', id, login, at)``. Read with REST, so it serves a PR too (ADR
        0012, P12-3), and an app's login is ``<slug>[bot]``."""
        rows = self._json_lines(
            'api', '--paginate', f'repos/{self.repo}/issues/{int(number)}/timeline?per_page=100',
            '--jq', '.[] | select(.event == "labeled" or .event == "unlabeled" '
                    'or .event == "commented") | '
                    f'[(if .event == "commented" then {json.dumps(_COMMENT)} else .event end), '
                    '(if .event == "commented" then .id else .label.name end), '
                    '((.actor // .user // {}).login), .created_at]')
        return [tuple(row) for row in rows if isinstance(row, list) and len(row) == 4]

    def labeled_events(self, number):
        """Every ``labeled`` event on issue or PR ``number``, oldest first, as ``{label, by,
        at}``, including events of labels removed since."""
        return self._json_lines('api', '--paginate', f'repos/{self.repo}/issues/{number}/events',
                                '--jq', '.[] | select(.event == "labeled") | '
                                        '{label: .label.name, by: .actor.login, at: .created_at}')

    def last_labeler(self, number, label):
        """Login of whoever most recently added ``label`` to issue ``number``."""
        logins = self.labelers(number, label)
        return logins[-1] if logins else None

    def open_prs(self):
        """The open PRs, newest first, up to 200: ``{number, title, body, labels, headRefName,
        headRefOid, author, isCrossRepository, mergeable, mergeStateStatus}``, the author in REST
        form. Read with `gh api graphql` (#1159), as `gh pr list` read them."""
        prs = self._graphql_nodes(_pr_list_query('OPEN', 'mergeable mergeStateStatus'),
                                  ('repository', 'pullRequests'), 200, headers=_MERGE_INFO)
        return [dict(raw, author={'login': author_login(raw.get('author'))}) for raw in prs]

    def merged_prs(self, branch):
        """The merged PRs whose head branch is ``branch``, newest first, with the fields of
        :meth:`open_prs` (the mergeability ones aside) and ``mergeCommit`` (#228)."""
        prs = self._graphql_nodes(_pr_list_query('MERGED', 'mergeCommit{oid}', head=True),
                                  ('repository', 'pullRequests'), 20, (('head', branch),))
        return [dict(raw, author={'login': author_login(raw.get('author'))}) for raw in prs]

    def commit_prs(self, sha):
        """The numbers of the merged PRs that GitHub associates with commit ``sha`` (#473): for
        a commit of the base branch, the PR whose merge (a merge commit, a squash or the last
        commit of a rebase) brought it there."""
        prs = self._json('api', f'repos/{self.repo}/commits/{sha}/pulls') or []
        return [raw['number'] for raw in prs
                if isinstance(raw, dict) and raw.get('merged_at')
                and isinstance(raw.get('number'), int)]

    def branch_prs(self, branch):
        """The PRs whose head branch is ``branch``, in any state, newest first, with the fields
        of :meth:`open_prs` (the mergeability ones aside), ``state`` and ``createdAt`` (#384)."""
        prs = self._graphql_nodes(_pr_list_query('OPEN,CLOSED,MERGED', 'state createdAt',
                                                 head=True),
                                  ('repository', 'pullRequests'), 20, (('head', branch),))
        return [dict(raw, author={'login': author_login(raw.get('author'))}) for raw in prs]

    def find_pr(self, number):
        """PR ``number`` in any state, with the fields of :meth:`open_prs` (the mergeability
        ones aside), ``state`` and ``mergeCommit`` (``{oid}`` once merged, #473), or None when
        ``number`` is an issue (#362). Read with REST first, so that an issue is told from a PR
        without reading an error."""
        kind = self._json('api', f'repos/{self.repo}/issues/{int(number)}',
                          '--jq', '{pull_request: (.pull_request != null)}') or {}
        if not kind.get('pull_request'):
            return None
        raw = self._pr_view(number, f'{_PR} state mergeCommit{{oid}}')
        return dict(raw, author={'login': author_login(raw.get('author'))})

    def _pr_view(self, number, fields):
        """PR ``number`` with the GraphQL ``fields``, as `gh pr view --json` gave them
        (``_porcelain``, #1159). Raises ``GitHubNotFound`` when it does not exist."""
        data = self._graphql(_pr_view_query(fields), (('number', int(number)),),
                             headers=_MERGE_INFO if 'mergeStateStatus' in fields else ())
        return _porcelain((data.get('repository') or {}).get('pullRequest') or {})

    def merge_state(self, pr):
        """``clean``, ``conflict`` or ``unknown`` for ``pr`` as :meth:`open_prs` returns it."""
        return merge_state(pr.get('mergeable'), pr.get('mergeStateStatus'))

    def pr_comments(self, number):
        """Conversation comments, read with REST so that an app's login is ``<slug>[bot]``
        (`gh pr view` reports it as a bare ``<slug>``, indistinguishable from a user), with the
        time each was written (``created_at``) and last changed (``updated_at``, #472), ISO
        8601, UTC, and its permalink (``url``, ``html_url``, #506)."""
        return self._json_lines('api', '--paginate', f'repos/{self.repo}/issues/{number}/comments',
                                '--jq', '.[] | {id, author: {login: .user.login}, body, '
                                        'created_at, updated_at, url: .html_url}')

    def issue_comments(self, number):
        """An issue's comments, oldest first, read with REST as :meth:`pr_comments`."""
        return self.pr_comments(number)

    def pr_head(self, number):
        """The PR's current head commit, read fresh."""
        return self._json('api', f'repos/{self.repo}/pulls/{number}')['head']['sha']

    def pr_commits(self, number):
        """The SHAs of the commits of PR ``number``, oldest first (#788): GitHub lists up to
        250."""
        return [c['sha'] for c in self._json_lines(
            'api', '--paginate', f'repos/{self.repo}/pulls/{int(number)}/commits?per_page=100',
            '--jq', '.[] | {sha}')]

    def pr_state(self, number):
        """The PR as a merge needs it, read fresh: ``{state, headRefOid, mergeable,
        mergeStateStatus, labels, mergeCommit}`` (``mergeCommit``: ``{oid}`` once merged)."""
        return self._pr_view(number, f'state headRefOid mergeable mergeStateStatus {_LABELS} '
                                     'mergeCommit{oid}')

    def checks(self, sha):
        """``(state, failed_names, failed_run_ids)`` for commit ``sha``.

        ``state`` is pass, fail, pending or none. Both check runs (Actions) and commit statuses
        count.
        """
        return summarize_checks(self.check_details(sha))

    def check_details(self, sha):
        """Every check of commit ``sha`` as ``normalize_checks`` returns it: check runs and
        commit statuses, each with its outcome, its duration and, for a GitHub Actions run, its
        run id. Of the check runs with the same name and app (a re-run in another suite) only
        the most recent counts."""
        runs = self._json_lines('api', '--paginate', f'repos/{self.repo}/commits/{sha}/check-runs',
                                '--jq', '.check_runs[] | {id, name, app_id: .app.id, started_at, '
                                        'completed_at, status, conclusion, details_url}')
        combined = self._json('api', f'repos/{self.repo}/commits/{sha}/status?per_page=100')
        return normalize_checks(runs, combined or {})

    def check_runs(self, sha):
        """Every check run of commit ``sha``, superseded runs included, as ``{id, name, app_id,
        status, conclusion}``. Commit statuses are not check runs and are not listed."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/commits/{sha}/check-runs?filter=all'
                                '&per_page=100',
                                '--jq', '.check_runs[] | {id, name, app_id: .app.id, status, '
                                        'conclusion}')

    def workflow_runs(self, sha):
        """The GitHub Actions workflow runs of commit ``sha``, as ``{id, name, status,
        conclusion, run_attempt}`` (#615). A re-run of failed jobs makes its run ``queued``
        again at once, before its new jobs show among the check runs."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/actions/runs?head_sha={sha}&per_page=100',
                                '--jq', '.workflow_runs[] | {id, name, status, conclusion, '
                                        'run_attempt}')

    def workflow_run(self, run_id):
        """GitHub Actions run ``run_id`` as ``{id, head_branch, head_sha, event, status,
        conclusion}`` (#954): a run that the reason of a grant-round of the app of the control
        plane links as the evidence of a technical cause. Raises ``GitHubError`` when it cannot
        be read."""
        return self._json('api', f'repos/{self.repo}/actions/runs/{int(run_id)}',
                          '--jq', '{id, head_branch, head_sha, event, status, conclusion}')

    def pr_reviews(self, number):
        """The native reviews of PR ``number``, oldest first, as ``{id, login, state, body,
        submitted_at}`` (state: APPROVED, CHANGES_REQUESTED, COMMENTED, DISMISSED, PENDING;
        ``submitted_at``, ISO 8601 in UTC, is null for a pending review). The body is the
        record of a devloop review written by an agent with its own app (#325)."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/pulls/{number}/reviews?per_page=100',
                                '--jq', '.[] | {id, login: .user.login, state, body, '
                                        'submitted_at}')

    def failed_log(self, run_id, max_lines=80, job_id=None):
        """The last ``max_lines`` of the failed steps of run ``run_id`` (all of them with None),
        or only of its job ``job_id`` when given (#200). When `gh` cannot read the log it raises
        ``LogUnreadable``, with its stderr (#545).

        Each line as `gh run view --log-failed` printed it, after the name of its job and of
        its step, with a tab. Read with `gh api` (#1159), whose answers carry the wait of a
        limit of the GitHub API: the failed jobs (the job, or the jobs of the latest attempt of
        the run), then the REST log of each (``job_rest_log``), of which ``failed_step_slices``
        keeps the failed steps."""
        from .localtests import failed_step_slices  # localtests imports this module
        if job_id is not None:
            endpoint = f'repos/{self.repo}/actions/jobs/{int(job_id)}'
            jobs = [json.loads(self._log_read(endpoint, _LOG_JOB) or 'null')]
        else:
            endpoint = f'repos/{self.repo}/actions/runs/{int(run_id)}/jobs?per_page=100'
            jobs = [json.loads(line) for line in self._log_read(
                endpoint, f'.jobs[] | {_LOG_JOB}', paginate=True).splitlines() if line.strip()]
        lines = []
        for job in jobs:
            if (not isinstance(job, dict) or job.get('status') != 'completed'
                    or job.get('conclusion') not in FAILED_CONCLUSIONS):
                continue
            name = job.get('name') or ''
            lines.extend(f'{name}\t{step}\t{line}'
                         for step, line in failed_step_slices(self.job_rest_log(job['id']), job))
        return '\n'.join(lines if max_lines is None else lines[-max_lines:])

    def _log_read(self, endpoint, jq, paginate=False):
        """The stdout of the `gh api` GET of ``endpoint`` with the filter ``jq``, for a log of
        GitHub Actions; ``LogUnreadable`` with its stderr when `gh` cannot read it (#545)."""
        done = self._gh('api', *(('--paginate',) if paginate else ()), endpoint, '--jq', jq,
                        check=False)
        if done.returncode != 0:
            raise _log_unreadable(f'gh api {endpoint}', done)
        return done.stdout

    def job_log(self, job_id):
        """The whole log of GitHub Actions job ``job_id`` (#300), or None when `gh` cannot read
        it (expired, deleted, not yet available). The REST log (``job_rest_log``), read with
        `gh api` (#1159), whose answers carry the wait of a limit of the GitHub API."""
        try:
            return self.job_rest_log(job_id)
        except LogUnreadable:
            return None

    def job_rest_log(self, job_id):
        """The plain-text log of GitHub Actions job ``job_id`` from the REST endpoint
        ``GET /repos/<repo>/actions/jobs/<id>/logs`` (#1109). Raises ``LogUnreadable`` with its
        stderr when `gh` cannot read it."""
        endpoint = f'repos/{self.repo}/actions/jobs/{int(job_id)}/logs'
        done = self._gh('api', endpoint, check=False)
        if done.returncode != 0:
            raise _log_unreadable(f'gh api {endpoint}', done)
        return done.stdout

    def job_details(self, job_id):
        """GitHub Actions job ``job_id`` as the API reports it (#879): ``{id, status,
        conclusion, runner_id, runner_name, steps, run_attempt}``, each step with its ``status``
        and ``conclusion``; ``run_attempt`` is the attempt of its run the job ran in (#1055).
        Raises ``GitHubError`` when it cannot be read."""
        return self._json('api', f'repos/{self.repo}/actions/jobs/{int(job_id)}',
                          '--jq', '{id, status, conclusion, runner_id, runner_name, steps, '
                                  'run_attempt}')

    def check_annotations(self, check_id):
        """The annotations of check run ``check_id`` (#879), as ``{level, title, message}``:
        for a GitHub Actions job the check run is the job, and its annotations say why a job
        that never started failed, such as a block of the account. Needs ``checks: read``;
        raises ``GitHubError`` when they cannot be read."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/check-runs/{int(check_id)}/annotations'
                                '?per_page=100',
                                '--jq', '.[] | {level: .annotation_level, title, message}')

    def rerun_failed_jobs(self, run_id):
        """Re-run the failed jobs of GitHub Actions run ``run_id`` (#200). It needs ``actions:
        write``: without it GitHub answers 403 and this raises ``GitHubError``."""
        self._gh('api', '-X', 'POST',
                 f'repos/{self.repo}/actions/runs/{int(run_id)}/rerun-failed-jobs')

    def dispatch_workflow(self, workflow, ref):
        """Run the workflow of file ``workflow`` with ``workflow_dispatch`` on branch ``ref``
        (#882): GitHub runs it on the head of the branch. It needs ``actions: write``; a refusal
        raises ``GitHubError``, and so does an answer that never came, whose outcome is
        unknown."""
        self._gh('api', '-X', 'POST',
                 f'repos/{self.repo}/actions/workflows/{workflow}/dispatches', '-f', f'ref={ref}')

    def workflow_dispatch_runs(self, workflow, sha):
        """The runs of the workflow of file ``workflow`` started by ``workflow_dispatch`` on
        commit ``sha`` (#882), as ``{id, status, conclusion, html_url}``."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/actions/workflows/{workflow}/runs'
                                f'?head_sha={sha}&event=workflow_dispatch&per_page=100',
                                '--jq', '.workflow_runs[] | {id, status, conclusion, html_url}')

    def workflow_head_runs(self, workflow, sha):
        """The runs of the workflow of file ``workflow`` on commit ``sha``, whatever their event
        (#1062), as ``{id, head_sha, event, status, conclusion, run_attempt, created_at,
        run_started_at}``."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/actions/workflows/{workflow}/runs'
                                f'?head_sha={sha}&per_page=100',
                                '--jq', '.workflow_runs[] | {id, head_sha, event, status, '
                                        'conclusion, run_attempt, created_at, run_started_at}')

    def run_artifacts(self, run_id):
        """The artifacts of GitHub Actions run ``run_id`` (#1062), as ``{id, name,
        size_in_bytes, expired, created_at, run_id, head_sha}``, the last two of the run that
        uploaded each."""
        return self._json_lines('api', '--paginate',
                                f'repos/{self.repo}/actions/runs/{int(run_id)}/artifacts'
                                '?per_page=100',
                                '--jq', '.artifacts[] | {id, name, size_in_bytes, expired, '
                                        'created_at, run_id: .workflow_run.id, '
                                        'head_sha: .workflow_run.head_sha}')

    def artifact_zip(self, artifact_id):
        """The bytes of the zip archive of artifact ``artifact_id`` (#1062), never written to a
        file by `gh`. Raises ``GitHubError`` when it cannot be read."""
        return self._gh('api', f'repos/{self.repo}/actions/artifacts/{int(artifact_id)}/zip',
                        binary=True).stdout

    def commit_date(self, sha):
        """The committer date of commit ``sha``, as GitHub reports it (#263), or None."""
        found = self._json('api', f'repos/{self.repo}/commits/{sha}',
                           '--jq', '{date: .commit.committer.date}')
        return (found or {}).get('date')

    def required_checks(self, branch):
        """The names of the checks required on ``branch`` (#263): those of the
        ``required_status_checks`` rules of the rulesets that apply to it, and the contexts of
        its classic branch protection, sorted and without repetitions.

        A source that the plan of the repository does not have (#884) requires nothing: when
        neither requires a check and one of them is refused so, it raises
        ``GitHubPlanUnavailable``. Any other failure raises ``GitHubError``."""
        name = quote(branch)
        found, plan = set(), None
        try:
            rules = self._json_lines('api', '--paginate',
                                     f'repos/{self.repo}/rules/branches/{name}?per_page=100',
                                     '--jq', '.[] | select(.type == "required_status_checks") '
                                             '| .parameters.required_status_checks[] | {context}')
            found.update(rule['context'] for rule in rules if rule.get('context'))
        except GitHubPlanUnavailable as exc:
            plan = exc
        try:
            protection = self._json('api', f'repos/{self.repo}/branches/{name}', '--jq',
                                    '{contexts: .protection.required_status_checks.contexts}')
            found.update(c for c in (protection or {}).get('contexts') or () if c)
        except GitHubPlanUnavailable as exc:
            plan = plan or exc
        if plan is not None and not found:
            raise plan
        return sorted(found)

    # Writes --------------------------------------------------------------
    def edit_labels(self, number, add=(), remove=()):
        if add:
            args = ['api', '-X', 'POST', f'repos/{self.repo}/issues/{number}/labels']
            for label in add:
                args += ['-f', f'labels[]={label}']
            self._gh(*args)
        for label in remove:
            done = self._gh('api', '-X', 'DELETE',
                            f'repos/{self.repo}/issues/{number}/labels/{quote(label, safe="")}',
                            check=False)
            # Removing a label that is not there is a no-op, not an error.
            if done.returncode != 0 and 'Label does not exist' not in done.stdout + done.stderr:
                raise GitHubError(f'remove label {label} from #{number}: {done.stderr.strip()[:500]}')

    def comment(self, number, body):
        """Post a comment; returns its id, or None if the response does not carry one. Raises
        ``GitHubUncertain`` when the outcome is unknown (#364), any other ``GitHubError`` when
        the comment was certainly not posted."""
        done = self._gh('api', '-X', 'POST', f'repos/{self.repo}/issues/{number}/comments',
                        '-F', 'body=@-', stdin=body, write=True)
        try:
            created = json.loads(done.stdout or 'null')
        except json.JSONDecodeError:
            return None
        return created.get('id') if isinstance(created, dict) else None

    def close_issue(self, number):
        """Close issue ``number`` as completed (#228)."""
        self._gh('api', '-X', 'PATCH', f'repos/{self.repo}/issues/{int(number)}',
                 '-f', 'state=closed', '-f', 'state_reason=completed')

    def edit_comment(self, comment_id, body):
        """Replace the body of comment ``comment_id`` of an issue or a PR. Raises
        ``GitHubUncertain`` when the outcome is unknown (#364), any other ``GitHubError`` when
        the body was certainly not replaced."""
        self._gh('api', '-X', 'PATCH', f'repos/{self.repo}/issues/comments/{int(comment_id)}',
                 '-F', 'body=@-', stdin=body, write=True)

    def create_pr(self, *, base, head, title, body):
        """``(number, url)`` of the new PR. Labels are the dispatcher's job, not the author's.
        With ``uncertain_publications`` (the outbox of the publications, #385, #397) it raises
        ``GitHubUncertain`` when the outcome is unknown, any other ``GitHubError`` when the PR
        was certainly not opened; without it, any failure is a ``GitHubError``."""
        created = json.loads(self._gh(
            'api', '-X', 'POST', f'repos/{self.repo}/pulls', '-f', f'title={title}',
            '-f', f'head={head}', '-f', f'base={base}', '-F', 'body=@-', stdin=body,
            write=self.uncertain_publications).stdout)
        return created['number'], created['html_url']

    def edit_pr_title(self, number, *, title):
        """Replace the title of PR ``number`` with ``title`` (#880): it needs ``pull_requests:
        write``. Setting the same title again changes nothing, so a retry is harmless.

        Returns when the title is applied. When the outcome of the PATCH is unknown (a timeout,
        a connection lost after sending, a 5xx answer: GitHub may have applied it and lost the
        answer), it reads the title back: the same title is applied; another one gets the
        PATCH once more. It raises ``GitHubUncertain`` when the outcome stays unknown, any
        other ``GitHubError`` when the title was certainly not applied."""
        path = f'repos/{self.repo}/pulls/{int(number)}'
        try:
            self._gh('api', '-X', 'PATCH', path, '-f', f'title={title}', write=True)
            return
        except GitHubUncertain as exc:
            uncertain = exc
        try:
            current = (self._json('api', path) or {}).get('title')
        except GitHubError as exc:
            raise GitHubUncertain(f'{uncertain}; the title could not be read back: '
                                  f'{exc}') from exc
        if current == title:
            return
        try:
            self._gh('api', '-X', 'PATCH', path, '-f', f'title={title}', write=True)
        except GitHubError as exc:
            # The first PATCH may still take effect: the outcome stays unknown.
            raise GitHubUncertain(f'{uncertain}; retried: {exc}') from exc

    def edit_pr_body(self, number, body):
        """Replace the description of PR ``number`` (#875). An edit repeated gives the same
        description: it is not in the outbox of the publications. Its `gh`, as that of the
        other writes, holds the locks and runs under its own timeout (#397): no next dispatcher
        starts while it may still overwrite the description. Raises ``GitHubUncertain`` when
        the outcome is unknown, any other ``GitHubError`` when the description was certainly
        not replaced."""
        self._gh('api', '-X', 'PATCH', f'repos/{self.repo}/pulls/{int(number)}',
                 '-F', 'body=@-', stdin=body, write=True)

    def submit_review(self, number, *, commit, event, body):
        """A native PR review (APPROVE, REQUEST_CHANGES or COMMENT) on ``commit``. With
        ``uncertain_publications`` (#385, #397) it raises ``GitHubUncertain`` when the outcome
        is unknown, any other ``GitHubError`` when the review was certainly not submitted;
        without it, any failure is a ``GitHubError``."""
        self._gh('api', '-X', 'POST', f'repos/{self.repo}/pulls/{number}/reviews',
                 '-f', f'commit_id={commit}', '-f', f'event={event}', '-F', 'body=@-', stdin=body,
                 write=self.uncertain_publications)

    def merge_pr(self, number, head):
        """Merge PR ``number`` with a merge commit, only if its head is still ``head``. The
        branch is kept. With REST, as every write that was a porcelain command (#1159): only
        `gh api` prints the headers of the answer, where GitHub declares the wait of a limit;
        ``sha`` is what ``gh pr merge --match-head-commit`` asked for."""
        self._gh('api', '-X', 'PUT', f'repos/{self.repo}/pulls/{int(number)}/merge',
                 '-f', 'merge_method=merge', '-f', f'sha={head}')

    def ensure_label(self, name, color, description):
        """Create label ``name``, or update its color and description when it exists, as
        ``gh label create --force`` did: GitHub refuses a label that exists with a 422
        ``already_exists``. With REST (#1159)."""
        fields = ('-f', f'color={color}', '-f', f'description={description}')
        args = ('api', '-X', 'POST', f'repos/{self.repo}/labels', '-f', f'name={name}', *fields)
        done = self._gh(*args, check=False)
        if done.returncode == 0:
            return
        if not (_UNPROCESSABLE.search(done.stderr or '')
                and _ALREADY.search((done.stderr or '') + '\n' + (done.stdout or ''))):
            self._failed(args, done)
        self._gh('api', '-X', 'PATCH', f'repos/{self.repo}/labels/{quote(name, safe="")}',
                 *fields)

    def repo_labels(self):
        """The names of the repository's labels, read with REST page by page (#1159). Each as
        an object: `gh --jq` prints a bare string without its quotes, not as JSON."""
        labels = self._json_lines('api', '--paginate', f'repos/{self.repo}/labels?per_page=100',
                                  '--jq', '.[] | {name}')
        return [label.get('name') for label in labels]

    def rename_label(self, name, new_name, color, description):
        """Rename label ``name`` to ``new_name`` (#248): an edit, not a new label, so that the
        issues and pull requests that have it keep it. With REST (#1159)."""
        self._gh('api', '-X', 'PATCH', f'repos/{self.repo}/labels/{quote(name, safe="")}',
                 '-f', f'new_name={new_name}', '-f', f'color={color}',
                 '-f', f'description={description}')


def merge_state(mergeable, merge_state_status):
    """``conflict``, ``unknown`` or ``clean`` from a PR's ``mergeable`` and ``mergeStateStatus``.

    A conflict is ``mergeable`` CONFLICTING (``false`` in REST) or the state DIRTY. While GitHub
    is still computing (UNKNOWN, or a missing value) the state is ``unknown``, not a conflict.
    Other states (BLOCKED, BEHIND, UNSTABLE, ...) concern checks and rules, not conflicts.
    """
    if mergeable in ('CONFLICTING', False) or merge_state_status == 'DIRTY':
        return 'conflict'
    if mergeable in ('UNKNOWN', None) or merge_state_status in ('UNKNOWN', None):
        return 'unknown'
    return 'clean'


def _status_bucket(state):
    return 'fail' if state in _FAILED_STATUSES else 'pending' if state == 'pending' else 'pass'


def latest_check_runs(check_runs):
    """Only the most recent of the check runs with the same name and app: the one with the
    greatest ``started_at`` and, on a tie, the greatest ``id``. ``commits/<sha>/check-runs``
    returns the latest run of each suite, so a re-run in a new suite leaves the superseded run
    there too, possibly stuck ``in_progress``. The kept runs stay in their original order."""
    latest = {}
    for index, run in enumerate(check_runs):
        key = (run.get('name'), run.get('app_id'))
        rank = (run.get('started_at') or '', run.get('id') or 0)
        if key not in latest or rank >= latest[key][0]:
            latest[key] = (rank, index)
    kept = sorted(index for _, index in latest.values())
    return [check_runs[index] for index in kept]


def _instant(value):
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, TypeError, ValueError):
        return None


def run_seconds(run):
    """The whole seconds a completed check run took, from its ``started_at`` to its
    ``completed_at`` (#300), or None: still running, or a time missing or unreadable."""
    if run.get('status') != 'completed':
        return None
    start, end = _instant(run.get('started_at')), _instant(run.get('completed_at'))
    if start is None or end is None:
        return None
    return max(0, int((end - start).total_seconds()))


def workflow_run_state(runs):
    """``(state, run)`` of the most recent of ``runs``, as ``workflow_dispatch_runs`` returns
    them (#882): ``none`` (and None) without any, ``pending`` while it is not completed,
    ``fail`` when it completed with a conclusion that fails a check (``cancelled`` included),
    else ``pass``. A run re-run keeps its id and shows its latest attempt."""
    if not runs:
        return 'none', None
    run = max(runs, key=lambda r: r.get('id') or 0)
    if run.get('status') != 'completed':
        return 'pending', run
    return ('fail' if run.get('conclusion') in _FAILED_CONCLUSIONS else 'pass'), run


def job_id(link):
    """The GitHub Actions job of a check run, read from its link
    (``…/actions/runs/<run>/job/<job>``), or None (#200)."""
    found = _JOB_ID.search(link or '')
    return int(found.group(1)) if found else None


def _step_ran(step):
    """Whether a step of a GitHub Actions job ran: started, and not skipped. A step in a form
    not known counts as run."""
    if not isinstance(step, dict):
        return True
    return (step.get('status') not in ('queued', 'pending', 'waiting')
            and step.get('conclusion') != 'skipped')


def artifact_quota_hit(lines):
    """Whether ``lines``, every line of the failed step of a job (``step_log_lines``, not only
    those ``failed_step_lines`` shows: an error they leave out still counts), are
    the refusal of the artifact service of GitHub Actions, its storage quota hit (#1146): they
    have an error annotation of the runner (``##[error]``), and every one of them is that
    refusal (``ARTIFACT_QUOTA``). The phrase in another line, such as the output of a test, is
    not; a step that fails for its own command too ends with an error of its own
    (``Process completed with exit code 1.``), so neither is that step."""
    errors = _error_annotations(lines)
    return bool(errors) and all(error.startswith(ARTIFACT_QUOTA) for error in errors)


def artifact_quota_refused(lines):
    """Whether one of the error annotations of ``lines`` is the refusal of the artifact service
    (``artifact_quota_hit``), whatever the other ones say: a re-run of that job would meet the
    same quota (#1146)."""
    return any(error.startswith(ARTIFACT_QUOTA) for error in _error_annotations(lines))


def _error_annotations(lines):
    """The texts of the error annotations of the runner (``##[error]``) among ``lines``."""
    return [line.strip()[len(_ERROR_ANNOTATION):] for line in lines or ()
            if isinstance(line, str) and line.strip().startswith(_ERROR_ANNOTATION)]


def infrastructure_reason(conclusion, job, refused=False):
    """Why a failed check of conclusion ``conclusion`` failed for the infrastructure and not for
    the code (#879, the operator's decision on the issue): ``startup_failure``, its conclusion;
    ``no_steps``, a completed job that ran no step; ``no_runner``, a completed job that had no
    runner. ``job``: the GitHub Actions job of the check as ``GitHub.job_details`` reads it, or
    None when it was not read. None when nothing establishes it: a job not read, not completed,
    or that ran a step on a runner. A ``cancelled`` job counts only with one of these
    conditions, as any other.

    With ``refused``, when the whole log of the failed step of the job, not only the lines shown
    of it, is the refusal of the artifact service (``artifact_quota_hit``), also
    ``artifact_quota`` (#1146): a job whose steps ran, with a single failed step. Two failed
    steps, such as a red test and the upload after it, are not."""
    if conclusion == 'startup_failure':
        return 'startup_failure'
    if not isinstance(job, dict) or job.get('status') != 'completed':
        return None
    steps = job.get('steps')
    if isinstance(steps, list) and not any(_step_ran(step) for step in steps):
        return 'no_steps'
    if ('runner_id' in job and 'runner_name' in job and not job.get('runner_id')
            and not job.get('runner_name')):
        return 'no_runner'
    if (refused is True and isinstance(steps, list)
            and sum(1 for step in steps if isinstance(step, dict)
                    and step.get('conclusion') in _FAILED_CONCLUSIONS) == 1):
        return 'artifact_quota'
    return None


def normalize_checks(check_runs, combined_status):
    """Check runs and commit statuses as ``{name, bucket, link, conclusion, run_id,
    duration_s}`` (bucket: pass, fail, pending; conclusion: the run's conclusion, its status
    while it runs, or the status's state). ``run_id`` is the GitHub Actions run of a check run,
    read from its link: None for other check runs and for commit statuses. ``duration_s`` is
    what a completed check run took (:func:`run_seconds`, #300): None while it runs and for
    commit statuses, which have no duration.

    Of the check runs with the same name and app only the most recent counts
    (:func:`latest_check_runs`), as in GitHub's own rollup of a PR. Commit statuses are already
    one per context.

    ``combined_status`` is the response of ``commits/<sha>/status``. Its ``statuses`` list is
    paginated, so the aggregate ``state`` is authoritative: if it is worse than every listed
    status (a failing or pending context beyond the first page), it is added as its own entry.
    Without any status (``total_count`` 0) GitHub reports ``pending``, which means nothing here.
    """
    checks = []
    for run in latest_check_runs(check_runs):
        if run.get('status') != 'completed':
            bucket = 'pending'
        elif run.get('conclusion') in _FAILED_CONCLUSIONS:
            bucket = 'fail'
        else:
            bucket = 'pass'
        run_id = _RUN_ID.search(run.get('details_url') or '')
        checks.append({'name': run.get('name'), 'bucket': bucket, 'link': run.get('details_url'),
                       'conclusion': (run.get('conclusion') if run.get('status') == 'completed'
                                      else run.get('status')),
                       'run_id': int(run_id.group(1)) if run_id else None,
                       'duration_s': run_seconds(run)})
    statuses = combined_status.get('statuses') or []
    listed = [{'name': s.get('context'), 'bucket': _status_bucket(s.get('state')),
               'link': s.get('target_url'), 'conclusion': s.get('state'), 'run_id': None,
               'duration_s': None}
              for s in statuses]
    checks += listed
    if combined_status.get('total_count', len(statuses)):
        aggregate = _status_bucket(combined_status.get('state'))
        if aggregate != 'pass' and not any(c['bucket'] == aggregate for c in listed):
            checks.append({'name': 'commit status (aggregate)', 'bucket': aggregate, 'link': None,
                           'conclusion': combined_status.get('state'), 'run_id': None,
                           'duration_s': None})
    return checks
