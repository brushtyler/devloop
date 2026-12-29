"""The ports the dispatcher reaches its tracker, its code review and its CI through (ADR 0001).

``Tracker`` holds the work units and their history, comments and labels; ``CodeReview`` the pull
requests and their reviews; ``CI`` the checks of a commit. Each port has only the methods the
dispatcher (with its ``Ledger`` and ``ensure_labels``) calls today, with their current names and
signatures, and returns data already normalized: PR authors in REST form (``author_login``), the
merge state as ``clean``, ``conflict`` or ``unknown``, checks as ``github.normalize_checks``
returns them and summarized by :func:`summarize_checks`.

``github.GitHub`` implements all three, and ``apps.Identities.github`` returns one for each
actor: those stay the concrete adapters. ``Backend`` is the three ports together, as the
dispatcher takes them. The ports raise ``github.GitHubError`` when the backend fails.

``Tracker.comment`` and ``Tracker.edit_comment`` tell three outcomes apart (#364, ADR 0001
"Porta del tracker"): success, failure (``github.GitHubError``: nothing was written) and
**uncertain** (``github.GitHubUncertain``, a ``GitHubError``: a timeout, a connection lost
after sending, a 5xx answer, so the write may have taken effect). :func:`reconcile_comment`
tells, by reading the comments back, whether an uncertain write took effect. The outbox of the
publications (``outbox.Outbox``, #385) calls it before any new POST when ``publication_outbox``
is on; without it the dispatcher handles an uncertain outcome as a failure, as it did before.

Where a method went, when it was not obvious:

- ``pr_comments``, ``label_events``, ``labeled_events`` and ``labelers`` are in ``Tracker``
  although they also read pull requests: comments and labels are tracker state, shared by issues
  and pull requests.
- ``edit_comment`` is in ``Tracker`` next to ``comment``: the ledger edits its own records.
- ``pr_reviews`` (the native reviews) is in ``CodeReview``, and ``check_runs`` in ``CI``. Since
  #325 the native review of an agent with its own app is its review record: the dispatcher
  reads it together with ``pr_comments``, in the order of their times.
- ``rerun_failed_jobs`` (#200) is in ``CI``: the dispatcher re-runs the failed jobs of a run
  whose failed test modules are not pertinent to the PR, with a token limited to
  ``actions: write``.
- ``dispatch_workflow`` and ``workflow_dispatch_runs`` (#882) are in ``CI``: with ``[ci]
  final_workflow`` the dispatcher runs the final part of the CI with ``workflow_dispatch``, with
  a token limited to ``actions: write``, on the head that meets the conditions of its promotion,
  and reads the runs of that workflow on the head.
- ``job_log`` (#300) is in ``CI``: the review and fix prompts summarize the CI of the head, with
  the final lines of ``scripts/run-tests.py`` read from the log of each job. ``job_rest_log``
  (#1109) is there too: when ``failed_log`` is empty or unreadable for a completed failed job,
  the dispatcher reads its plain-text log via REST and extracts the failed step from
  ``job_details``.
- ``job_details`` and ``check_annotations`` (#879) are in ``CI``: a CI failure whose every
  failed job never started or ran no step is a ``ci_infrastructure`` escalation instead of a
  round, with the annotations of those jobs. The ``ci`` finding that waits for the log of a
  failed step (#1055) reads in ``job_details`` the attempt of the run of the job too.
- ``workflow_run`` (#954) is in ``CI``: the grant-round of the app of the control plane on a
  ``round_limit`` reached on a failed CI applies only when a run its reason links is a failed
  run of the base branch whose commit fails every check that fails on the head of the PR.
- ``commit_date`` and ``required_checks`` (#263) are in ``CI``: a head without CI waits for it
  from its push, or its commit date, and as long as the base branch requires checks.
- ``merge_state`` is a ``CodeReview`` method: the adapter turns the mergeability of a PR, as
  ``open_prs`` reports it, into ``clean``, ``conflict`` or ``unknown``.
- ``pr_state`` and ``merge_pr`` (#172) are in ``CodeReview``: the merge of a ready PR re-reads
  it and merges it. ``pr_state`` keeps ``mergeable`` and ``mergeStateStatus`` as GitHub reports
  them, because the ``strict`` merge mode requires exactly ``MERGEABLE`` and ``CLEAN``.
  ``pr_commits`` (#788) is there too: a head without CI is waited for when an earlier commit of
  the same PR had checks or statuses.
  ``merge_pr`` runs on the dispatcher's ``merger``: the ``merger`` app when configured (#201),
  otherwise the local login.
- ``close_issue`` (#228) is in ``Tracker`` and ``merged_prs`` in ``CodeReview``: after a merge
  the dispatcher closes the PR's issue itself, and the planner never starts an issue that a
  merged devloop PR already resolved.
- ``find_pr`` (#362) is in ``CodeReview``: the dispatcher reads, in any state, the PR of a
  legacy turn imported from ``ledger-open-turns.json`` that is not among the open ones, to
  link the turn to the issue of its work.
- ``branch_prs`` (#384) is in ``CodeReview``: with ``attempt_identity``, before resuming an
  attempt without a recorded PR, the dispatcher looks on its branch for a PR already published
  for it, in any state; a retry that resumes the publication of an implementation (#1160)
  looks there for the PR already opened at the commit kept, open or closed since.
- ``commit_prs`` (#473) is in ``CodeReview``: with ``[pin] auto``, before an auto-pin the
  dispatcher reads the PRs merged by each new commit of the base branch, so that a merge it did
  not make that declares a step on the host holds the pin as one of its own.
- ``issue_dependencies`` (#277) is in ``Tracker``: the native "blocked by" dependencies between
  issues, which the planner reads to hold back an issue while a trusted block is open.
  ``issue_target`` and ``add_blocked_by`` (#672) are there too: the dispatcher adds a missing
  prerequisite named by its number as a "blocked by" of the issue, once it is an open issue of
  the repository. ``remove_blocked_by`` (#719) too: when GitHub refuses, with a 422
  that says it is already there (``GitHubDuplicate``), to add a block that the issue already has
  but that does not count, the dispatcher removes it and adds it again.
- ``repo_labels`` and ``rename_label`` (#248) are in ``Tracker`` next to ``ensure_label``:
  ``ensure_labels`` renames ``agent:needs-operator`` from its old name, and ``devloop status``
  reports when both names exist.
- ``GitHub.last_labeler`` is not in any port: the dispatcher no longer calls it.
- ``open_issue_numbers`` and ``comments_since`` (#656) are in ``Tracker``: the choice of the
  implementer of an issue (ADR 0012, P12-2, ``devloop/dispatch_choice.py``) reads the threads
  of every open issue at its first read, then the comments written since its previous read, for
  the ``/devloop agent`` commands. The ``watch`` command calls ``comments_since`` too. The
  coordinator's ``/devloop authorize``, which read them first, left with the coordinator role
  (ADR 0013, step 5, #962). The choice of the implementer reads also ``issues_updated_since``
  (in ``Tracker`` too): the open issues updated since its previous read, among them those whose
  ``impl:`` labels were added or removed. The choice
  of the reviewers of a PR (ADR 0012, P12-3) reads ``prs_updated_since``, the open PRs updated
  since then, and ``label_timeline``, the comments and the label events of a PR in the order of
  its timeline, which ``issue_history`` does not read for a PR.
- ``GitHub.open_issues``, ``issue_state``, ``issue_author`` and ``workflow_runs`` (#615) are not
  in any port: only the ``watch`` command (``devloop/watch.py``) calls them, not the dispatcher.
  Nor is ``issue_labels`` (#676), which the ``watch`` command alone calls too, nor
  ``labelled_numbers`` (#690), which only ``devloop status`` calls, for the tracking issues.
- ``GitHub.dated_comments``, ``search_prs`` and ``edit_issue_body`` are not in any port either:
  only the daily summary (``devloop/report.py``, #256) calls them, with ``issue_history``.
"""

import re
from typing import Protocol, runtime_checkable

_RUN_LINK = re.compile(r'/actions/runs/(\d+)')


@runtime_checkable
class Tracker(Protocol):
    """Work units (issues) with their history, the comments of issues and pull requests, labels."""

    # Reads ---------------------------------------------------------------
    def issues_with_label(self, label):
        """The open issues with ``label``, as ``{number, title, labels}``."""

    def open_issue_numbers(self):
        """The numbers of every open issue, pull requests excluded, without a limit on their
        count (#656)."""

    def issues_updated_since(self, since):
        """The numbers of the open issues, pull requests excluded, updated at ``since`` (ISO
        8601, UTC) or later: a label added or removed updates an issue (ADR 0012, P12-2)."""

    def prs_updated_since(self, since):
        """The numbers of the open pull requests updated at ``since`` (ISO 8601, UTC) or later:
        a ``rev:`` label added or removed updates a PR (ADR 0012, P12-3)."""

    def issue(self, number):
        """Issue ``number`` as ``{number, title, body, labels, comments, state}``."""

    def issue_history(self, number):
        """Title, body and who changed them: ``{title, body, author, last_edited_at, editor,
        labeled, unlabeled, label_events, timeline, renamed, complete}``, ``complete`` True
        only when every event was read (#483, see ``GitHub.issue_history``)."""

    def issue_comments(self, number):
        """The comments of an issue, oldest first, as ``{id, author: {login}, body,
        created_at, updated_at}`` (``created_at`` and ``updated_at``, the latest change, #472,
        in ISO 8601, UTC, as GitHub writes them)."""

    def pr_comments(self, number):
        """The conversation comments of a pull request, as :meth:`issue_comments`."""

    def comments_since(self, since):
        """The conversation comments of every issue and pull request created or edited at
        ``since`` (ISO 8601, UTC) or later, as ``{id, login, number, body, pull_request}``, the
        login in REST form (#656)."""

    def issue_dependencies(self, number):
        """The issues that block issue ``number`` and who added each block (#277): ``{author,
        blocked_by: [{repo, number, state, state_reason, prs}], added: [{repo, number, by,
        at}]}`` (``state_reason`` and ``prs``, its open linked PRs as ``{number, author}``,
        since #671; see ``GitHub.issue_dependencies``)."""

    def issue_target(self, number):
        """``{id, repo, number, state, pull_request}`` of issue or PR ``number`` (#672): the id
        the "blocked by" API takes, the repository and number it is in now (another for an
        issue transferred elsewhere), OPEN or CLOSED, and whether it is a PR.
        ``GitHubNotFound`` when it does not exist."""

    def labelers(self, number, label):
        """Logins of every ``labeled`` event of ``label`` on ``number``, oldest first."""

    def label_events(self, number, label):
        """The ``labeled`` and ``unlabeled`` events of ``label`` as ``{event, by, at}``."""

    def label_timeline(self, number):
        """The ``labeled`` and ``unlabeled`` events and the comments of issue or PR ``number``
        in the order of its timeline, as ``(event, label, login, at)`` and ``('comment', id,
        login, at)`` (ADR 0012, P12-3, see ``GitHub.label_timeline``)."""

    def labeled_events(self, number):
        """Every ``labeled`` event on ``number``, oldest first, as ``{label, by, at}``."""

    # Writes --------------------------------------------------------------
    def edit_labels(self, number, add=(), remove=()):
        """Add and remove labels; removing a label that is not there is not an error."""

    def comment(self, number, body):
        """Post a comment; returns its id, or None if unknown. Raises ``GitHubUncertain`` when
        the outcome is unknown (#364)."""

    def close_issue(self, number):
        """Close issue ``number`` as completed."""

    def add_blocked_by(self, number, issue_id):
        """Add to issue ``number`` the native "blocked by" of the issue with id ``issue_id``
        (``issue_target``, #672). Raises ``GitHubDuplicate`` only when GitHub refuses it as a
        block the issue already has, with a 422 that says so (#719)."""

    def remove_blocked_by(self, number, issue_id):
        """Remove from issue ``number`` the native "blocked by" of the issue with id
        ``issue_id`` (#719): the dispatcher replaces a block that does not count with its own."""

    def edit_comment(self, comment_id, body):
        """Replace the body of comment ``comment_id``. Raises ``GitHubUncertain`` when the
        outcome is unknown (#364)."""

    def ensure_label(self, name, color, description):
        """Create or update label ``name``."""

    def repo_labels(self):
        """The names of the repository's labels."""

    def rename_label(self, name, new_name, color, description):
        """Rename label ``name`` to ``new_name``, with that color and description: the issues
        and pull requests that have it keep it."""


@runtime_checkable
class CodeReview(Protocol):
    """Pull requests and their reviews."""

    def open_prs(self):
        """The open pull requests, with ``author`` in REST form (``author_login``)."""

    def merged_prs(self, branch):
        """The merged pull requests from head branch ``branch``, as :meth:`open_prs` with
        ``mergeCommit``."""

    def find_pr(self, number):
        """Pull request ``number`` in any state, as :meth:`open_prs` (the mergeability fields
        aside) with ``state`` and ``mergeCommit``, or None when ``number`` is an issue."""

    def commit_prs(self, sha):
        """The numbers of the merged pull requests GitHub associates with commit ``sha``."""

    def branch_prs(self, branch):
        """The pull requests from head branch ``branch`` in any state, as :meth:`open_prs`
        (the mergeability fields aside) with ``state`` and ``createdAt``."""

    def merge_state(self, pr):
        """``clean``, ``conflict`` or ``unknown`` for ``pr`` as :meth:`open_prs` returns it."""

    def pr_head(self, number):
        """The current head commit of PR ``number``, read fresh."""

    def pr_commits(self, number):
        """The SHAs of the commits of PR ``number``, oldest first (#788)."""

    def pr_state(self, number):
        """PR ``number`` as a merge needs it, read fresh: ``{state, headRefOid, mergeable,
        mergeStateStatus, labels, mergeCommit}``."""

    def merge_pr(self, number, head):
        """Merge PR ``number`` with a merge commit, only if its head is still ``head``."""

    def pr_reviews(self, number):
        """The native reviews of PR ``number``, oldest first, as ``{id, login, state, body,
        submitted_at}``: the body of an agent's review is its devloop record (#325)."""

    def create_pr(self, *, base, head, title, body):
        """``(number, url)`` of the new pull request."""

    def edit_pr_title(self, number, *, title):
        """Replace the title of PR ``number`` with ``title`` (#880), the one a fix gives.
        Raises ``GitHubUncertain`` when the outcome stays unknown, any other ``GitHubError``
        when the title was certainly not applied."""

    def edit_pr_body(self, number, body):
        """Replace the description of pull request ``number`` (#875: the declarations a fix
        changed, ``Dispatcher._rewrite_declarations``)."""

    def submit_review(self, number, *, commit, event, body):
        """A native review (APPROVE, REQUEST_CHANGES or COMMENT) on ``commit``."""


@runtime_checkable
class CI(Protocol):
    """The checks of a commit."""

    def checks(self, sha):
        """``summarize_checks(self.check_details(sha))``."""

    def check_details(self, sha):
        """Every check of ``sha`` as ``{name, bucket, link, conclusion, run_id, duration_s}``."""

    def check_runs(self, sha):
        """Every check run of ``sha``, superseded ones included, as ``{id, name, app_id, status,
        conclusion}``."""

    def failed_log(self, run_id, max_lines=80, job_id=None):
        """The last ``max_lines`` of the failed steps of run ``run_id`` (all of them with None),
        or only of its job ``job_id`` when given; raises ``LogUnreadable`` with the reason when
        the log cannot be read (#545)."""

    def job_log(self, job_id):
        """The whole log of GitHub Actions job ``job_id`` (#300), or None when unreadable."""

    def job_rest_log(self, job_id):
        """The plain-text log of GitHub Actions job ``job_id`` from the REST endpoint (#1109);
        raises ``LogUnreadable`` with the reason when the log cannot be read."""

    def job_details(self, job_id):
        """GitHub Actions job ``job_id`` as ``{id, status, conclusion, runner_id, runner_name,
        steps, run_attempt}`` (#879, #1055); raises ``GitHubError`` when it cannot be read."""

    def check_annotations(self, check_id):
        """The annotations of check run ``check_id`` as ``{level, title, message}`` (#879);
        raises ``GitHubError`` when they cannot be read."""

    def rerun_failed_jobs(self, run_id):
        """Re-run the failed jobs of run ``run_id`` (#200); raises ``GitHubError`` if refused."""

    def dispatch_workflow(self, workflow, ref):
        """Run the workflow of file ``workflow`` with ``workflow_dispatch`` on branch ``ref``
        (#882); raises ``GitHubError`` if refused or when its outcome is unknown."""

    def workflow_dispatch_runs(self, workflow, sha):
        """The runs of the workflow of file ``workflow`` started by ``workflow_dispatch`` on
        commit ``sha`` (#882), as ``{id, status, conclusion, html_url}``."""

    def workflow_run(self, run_id):
        """GitHub Actions run ``run_id`` as ``{id, head_branch, head_sha, event, status,
        conclusion}`` (#954); raises ``GitHubError`` when it cannot be read."""

    def workflow_head_runs(self, workflow, sha):
        """The runs of the workflow of file ``workflow`` on commit ``sha``, whatever their event
        (#1062), as ``{id, head_sha, event, status, conclusion, run_attempt, created_at,
        run_started_at}``."""

    def run_artifacts(self, run_id):
        """The artifacts of run ``run_id`` (#1062) as ``{id, name, size_in_bytes, expired,
        created_at, run_id, head_sha}``."""

    def artifact_zip(self, artifact_id):
        """The bytes of the zip archive of artifact ``artifact_id`` (#1062); raises
        ``GitHubError`` when it cannot be read."""

    def commit_date(self, sha):
        """The committer date of commit ``sha`` as ``YYYY-MM-DDTHH:MM:SSZ``, or None (#263)."""

    def required_checks(self, branch):
        """The names of the checks that the rulesets and the branch protection of ``branch``
        require, sorted (#263); empty when none does. Raises ``GitHubPlanUnavailable`` when
        none does because the plan of the repository has neither (#884), any other
        ``GitHubError`` when they cannot be read."""


@runtime_checkable
class Backend(Tracker, CodeReview, CI, Protocol):
    """The three ports together: what the dispatcher acts with, for itself and for each actor."""


PORTS = (Tracker, CodeReview, CI)


def port_methods(port):
    """The names of the methods ``port`` declares, in declaration order."""
    return [name for name, value in vars(port).items()
            if callable(value) and not name.startswith('_')]


def reconcile_comment(tracker, number, author, body, *, comment_id=None, marker=None,
                      exclude=()):
    """Whether a write on issue or PR ``number`` that raised ``github.GitHubUncertain`` took
    effect (#364): the comment that carries it, or None when the write was not published.

    Only a comment of ``author``, the login that wrote, counts: an identical comment of anyone
    else never does. ``author`` may also be a collection of logins, when the writer is known
    only as one of them (#385: the ambient ``gh`` login, one of the trusted users). A comment
    carries the write when its body is exactly ``body`` or, with a non-empty ``marker``,
    contains ``marker``. For a ``comment``, the oldest such comment is returned; for an
    ``edit_comment``, ``comment_id`` restricts the search to the edited comment. A comment whose
    id is in ``exclude`` never counts: the outbox (#385) passes the comments it already knows
    as the publication of another write.

    The answer is only as precise as what identifies the write: an identical body that
    ``author`` posted before also counts, and so does a marker that the comment carried before
    an edit. Give a ``marker`` unique to the write when either can happen. A failed read
    raises ``github.GitHubError``, and the outcome stays uncertain."""
    authors = {author} if isinstance(author, str) else set(author)
    excluded = set(exclude)
    for comment in tracker.issue_comments(number):
        if (comment.get('author') or {}).get('login') not in authors:
            continue
        if comment_id is not None and comment.get('id') != comment_id:
            continue
        if comment.get('id') is not None and comment.get('id') in excluded:
            continue
        text = comment.get('body') or ''
        if text == body or (marker and marker in text):
            return comment
    return None


def summarize_checks(checks):
    """``(state, failed_names, failed_run_ids)`` of checks in the form of ``CI.check_details``.

    ``state`` is pass, fail, pending or none; the run ids are those :meth:`CI.failed_log` reads,
    taken from the links of the failed checks."""
    if not checks:
        return 'none', [], []
    failed = [c for c in checks if c.get('bucket') == 'fail']
    if failed:
        run_ids = sorted({m.group(1) for c in failed if (m := _RUN_LINK.search(c.get('link') or ''))})
        return 'fail', [c['name'] for c in failed], run_ids
    if any(c.get('bucket') == 'pending' for c in checks):
        return 'pending', [], []
    return 'pass', [], []
