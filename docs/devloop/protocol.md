# devloop: protocol

Markers and records devloop writes and reads, and the mechanics behind the steps of the
operator's [guide](guide.md). Configuration keys are in the [reference](reference.md); the
[index](../devloop.md) lists the three pages.

## Conflicts with `main`

With more than one PR open, merging one can put another in conflict with `main`. Before planning
a review or a promotion, the dispatcher reads each PR's merge state from GitHub (`mergeable` and
`mergeStateStatus`, in the same `gh pr list` call as the rest of the snapshot):

- **conflict** (`mergeable` CONFLICTING, or `DIRTY`): the PR is neither reviewed nor kept ready;
  the tick plans a `sync`. A verdict that asks for changes and is already recorded is applied
  first, and a PR in `agent:changes` goes to its fix, which finds the conflicts and runs the sync
  before it (see [Fixes start from the latest `main`](#fixes-start-from-the-latest-main));
- **unknown** (`UNKNOWN`, GitHub is still computing): nothing is planned for the PR until a later
  tick knows the state. A PR already in `agent:ready-to-merge` keeps its label meanwhile;
- any other state (`CLEAN`, `BLOCKED`, `BEHIND`, `UNSTABLE`, …) is not a conflict.

A sync runs in the PR worktree. The dispatcher starts `git merge --no-commit origin/main`; if
files are left in conflict, the PR's implementer gets a prompt that lists them, each with the
commits of `main` that changed it, and resolves them keeping the behaviour of both sides. The
agent edits the files only: the dispatcher then checks that the merge is still the one it started
(head unchanged, same `MERGE_HEAD`) and that no conflict marker (`<<<<<<<`, `>>>>>>>`) is left,
runs the test command (with the usual retry), commits the merge with the implementer's identity
and pushes it. Before the test command, after each attempt of the agent, the dispatcher records
the resolution in the index (`git add -A`, #662): a file the agent resolved by deleting it leaves
the index, so a file the tests create again is an untracked file, which `.gitignore` keeps out of
the commit. A file still unmerged after that fails the sync. The sync comment points out, as the
[generated files](reference.md#generated-files-in-the-commits) of a commit, the files `main`
removed that the resolution keeps (`restored`). A merge without local conflicts (GitHub's state was older than `main`) is
committed and pushed without an agent; a branch that already contains `origin/main` is left
alone until GitHub recomputes. As for any push, the merge must not differ from `main` under
`protected_paths`.

A sync writes no review record, so it does not consume a review round, and it runs even when no
round is left. The PR goes back to `agent:review`, also from `agent:ready-to-merge`, and the next
round reviews the new head as usual, also while its CI runs; that round counts against `max_review_rounds`,
except after an approval (see [Resync after approval](#resync-after-approval)). The sync
comment says so (#289): after conflicts the implementer resolved on a head that was not
approved, it says that the next review (or the review after the fix the sync started)
**counts**, which counted round it will be out of `max_review_rounds` and how many remain after
it, or, with none left, that the next review needs an operator's decision. After a merge
without conflicts of an approved head it says that the review of the new head does not count.
After conflicts the implementer resolved on an approved head (#458) it says which of the two
cases applies to the review: it starts even with no round left and does **not count** if it
approves, so the PR is ready again without a `round_limit` escalation; if it opens blocking
findings it **counts**, and the comment says which round it would be or, with none left, that
the PR goes to `round_limit`. Otherwise the review counts as it would have without the sync,
and the comment shows the round in the same way. A
sync that fails (the implementer is blocked, tests still fail, markers or unmerged files are left, the merge was
concluded or aborted by the agent, or the agent run failed) goes to `agent:needs-operator` with a
comment that lists the files in conflict and their commits.

### Fixes start from the latest `main`

CI runs on the PR's merge commit with `main` (`refs/pull/N/merge`), not on the branch: when
`main` advanced without conflicts, CI can fail for code that exists only on `main`, which a fix
on the branch would not see (#250). So before every fix (the answer to a review round or to a
CI round, and a [`/devloop fix`](guide.md#fix-requested-by-the-operator-or-the-supervisor)) the
dispatcher checks, in the fix worktree, whether the branch contains `origin/main`:

- **it does**: the fix runs as before;
- **it does not, and the merge has no conflicts**: the dispatcher commits the merge with the
  implementer's identity, as for a sync, checks that it does not differ from `main` under
  `protected_paths`, and starts the agent on top of it. The push carries the merge commit and the
  fix, also when the agent changed nothing. The ledger records the `sync` event with the merged
  base and the old and new heads, in the [fix register](#fix-register) (#355), and the fix
  comment says that the merge was done;
- **it does not, and the merge has conflicts**: the fix does not start. The usual sync runs
  instead (the implementer resolves the conflicts, tests, push), but the PR keeps its label
  (`agent:changes`, or `agent:review` for a `/devloop fix`), and the fix runs at the next tick on
  the synced head. The `sync` marker records the head it synced (`from`), so that the fix
  recognizes the synced head as its own; a sync that fails escalates as usual, and a
  supervisor's `/devloop retry` resumes the PR from the fix's label, so that the fix still runs.

The fix prompt tells the agent that the branch already contains the latest `origin/main`, so
that it does not try to fetch, merge or rebase it. The merge of the base writes no review
record, so, like a sync, it does not open nor consume a round: the review that follows the fix is
the next round, as for any fix.

### Resync after approval

A PR approved and then synced, for example because GitHub reported the mergeability as unknown
and another PR was merged before devloop could merge it, needs a new review of the new head
(#235). That review does **not** count against `max_review_rounds` when all of these hold:

- the latest round is complete and approved a head, the same for every reviewer;
- the new head differs from it only by merges of `origin/main`: walking back from the new head,
  each commit up to the approved one (at most 10) has two parents, the second a commit of
  `main`, and exactly the tree `git merge-tree --write-tree` writes, without conflicts, for those
  two parents. A merge whose conflicts the implementer resolved follows the rule of the next
  paragraph; a fix, or any other commit changes the PR's content, and the review counts as
  before;
- the review is not a `/devloop rereview`, and CI did not fail on the new head (a CI round
  counts).

The dispatcher checks this when it reads the PR; when git cannot tell (a missing commit), the
review counts. The review records `resync`, with the reason `resync_after_approval`, the
approved round and its head (`from`), and its comment says it does not count. Every later sync
after a new approval is free in the same way. The limit stays the same for the implementer's
changes: a request for changes in that round needs a fix, whose review is a round that counts,
so with no round left it goes to `agent:needs-operator` at once.

**Sync with conflicts after approval** (#458). A PR approved and waiting only for its merge (by
devloop, or by the operator) can conflict with a later merge into `main`; the implementer
resolves the conflicts in a [sync](#conflicts-with-main), and the new head needs a review. The
round limit stops fix cycles that do not converge, not syncs, so that review **starts even with
no round left** when, as above, the latest round is complete and approved a head, the same for
every reviewer, the review is not a `/devloop rereview` and CI did not fail on the new head, and:

- the new head differs from the approved one only by merges of `main` (each commit up to it,
  at most 10, has two parents, the second a commit of `main`);
- each of those merges whose tree is not the one git writes without conflicts is the head of a
  `sync` marker written by the implementer's identity: a merge someone else resolved may change
  anything, and its review counts as before.

The review records `resync` with the reason `resync_conflicts`, the approved round and its head
(`from`). It does not count against `max_review_rounds` **only if it approves**: the PR goes back
to `agent:ready-to-merge` (or to the operator's merge, as before) without a `round_limit`
escalation, and the round is listed among those that do not count, and in the total of
`devloop status`. If it opens blocking findings (a request for changes, a CI failure joining it,
or a request for the operator) it counts: with no round left the PR goes to `round_limit` (or to
the supervisor as `round_grantable`, with the [rounds delegation](guide.md#granting-a-review-round)),
as for any round beyond the limit; with rounds left the fix follows as usual. While the round
waits for its second reviewer at level 2 it does not count yet, unless a reviewer asked for the
operator, so that the other reviewer can join it. If `main` advances touching the PR before the
second reviewer, the round that [replaces it](reference.md#when-main-advances-during-a-round)
records `restarts` and the same `resync` too: it reviews the same change, and does not count
under the same condition (the same holds for the resyncs of #235 and #252).

The same holds when the head did not move at all (#252). Before promoting or merging, the
dispatcher recomputes the receipt; when `main` advanced touching a file of the PR (or the
check could not be verified, or the head no longer merges into it cleanly), it revokes the
approval with an "Approval not valid" comment ("Approvazione non valida" in Italian, in the
project's [language](reference.md#language-of-the-texts), #635), a `stale` event of the `devloop:policy:v1`
marker that lists the base checks (`bases`), and the PR goes back to review. The new review of
that **same head** does not count against `max_review_rounds` when:

- the latest round is complete and approved that head, the same for every reviewer;
- the latest policy record after it is a `stale` event on that head written by the dispatcher's
  identity (a marker anyone else writes is ignored), with at least one base check that is not
  `disjoint`. A revocation for anything else (level, reviewers, policy version, a missing
  approval) opens a round that counts;
- the review is not a `/devloop rereview`, and CI did not fail on the head.

The review records `resync` with the reason `base_changed`, the approved round and its head
(`from`), and its comment says it does not count; the revocation comment says so too. A new
commit of the implementer in the meantime changes the head, and its review counts as before.

**Known limit (#1240).** The CI that goes with the new review is the one already on that head:
the dispatcher reads the checks by commit, and the receipt binds the base, not the CI. A
`pull_request` run starts on the merge commit with the base of its push, and does not start
again when the base advances. So the approval on the new base can rest on the CI of the merge
with the old one, even when the base touched a file of the PR. How to attest the integration
with the current base is decided separately; `tests/test_devloop_base_revocation.py` documents
today's outcome.

## Failed agent turns

The escalation of a failed agent turn names its local log, `<time>-<label>-<agent>.log` in
`<state_dir>/logs`. The log exists for every turn, including one that timed out, was stopped as
stalled or could not start: it holds what the agent wrote on stdout and stderr until then. A
descendant that left the agent's process group and still holds its output open does not lose
what was read before it. For a timeout the comment also quotes the last lines of that output, at
most 10, each cut to 300 characters. Terminal escape sequences (colours, titles), raw or written
as `\u001b` in JSON events, are removed first. Private keys, tokens, the value assigned to a name
that looks secret (`DB_PASSWORD=…`, `"token": "…"`, whatever its length; a quoted value up to
its closing quote, spaces and escaped quotes included, also inside the JSON events of a CLI) and
the values of the agent's variables whose name looks secret (`KEY`, `TOKEN`, `SECRET`,
`PASSWORD`, `CREDENTIAL`) become `[REDACTED]`: such a value of 8 characters or more wherever it
appears, a shorter one, however short, as a whole word, even when that blanks a common word
(`1` in `ran 1 test`). Paths in the worktree become relative and any other absolute path
keeps only its last segment (`…/name`). The full output stays in the local log. A CLI that writes
its output only at the end may leave nothing to quote; claude runs with `--output-format
stream-json --verbose` (#1091), so an interrupted turn may leave partial JSON events on stdout,
cleaned in the same way. The
turn's [ledger record](#evidence-and-telemetry) keeps its duration and, when the CLI exposes it,
the last command it ran or started.

An implementation or a fix that times out (`agent_timeout_seconds`) may leave uncommitted work in
its worktree (#374). devloop never commits it. It saves it as evidence,
`timeout-<label>.diff` in `<state_dir>/logs` (`<label>` is the step's, such as
`issue-7-implement` or `pr-9-fix-r2`): a patch against the commit the turn started from, with
new files that git does not ignore, deleted files and binary files. The patch is handled as bytes
from the save to `git apply`, so line ends (CRLF) and text that is not UTF-8 come back unchanged;
only the copy in a prompt is decoded, with replacement characters. The escalation names that
file and lists its files with the lines added and removed. The retry of the same step (same
label) recreates the worktree, then, before the agent starts, the dispatcher applies the patch
with `git apply`, all or nothing, without staging it. A patch that does not apply as it is,
because the base moved since the turn (#475), is merged three ways (`git apply --3way`) in a
separate index, from the blobs it records, and applied only when that merge is clean. If it still
does not apply, for example because the base changed the same lines, the worktree stays as
created, and the prompt carries the patch
as text (at most 100,000 characters) with its files. Either way the prompt says that the
previous turn timed out, that its changes must be examined before going on, and to run the
targeted tests before any long suite. The patch is taken once: the file is renamed
`timeout-<label>.diff.used-<time>` and stays as evidence. The retention of the logs (`[gc] logs`,
off by default) never removes it while its issue or PR is in `agent:needs-operator` or
`agent:needs-supervisor` ([Cleanup of the state directory](guide.md#cleanup-of-the-state-directory)).
A turn of an implementation or a fix whose [unit](reference.md#turn-units) the kernel's OOM
killer stopped (`Result=oom-kill`, `agents.TurnMemoryExceeded`, ADR 0011) keeps
its uncommitted work in the same way: the same `timeout-<label>.diff`, the same escalation with
its files, and the same patch reapplied, or carried in the prompt, by the retry of the step,
whose prompt is the one of a timeout; the escalation itself is a `tool_failure` that says the
turn was stopped by the OOM killer and which limit made it act, the one of the turn, the one the
turns of the host share, none because the memory of the whole host ran out (#1233), or none
established (#1174, [reference](reference.md#turn-units)), and
that retry is never automatic.
A turn that fails otherwise, that was
stopped as stalled, or a sync (whose worktree holds a merge in progress) keeps nothing, and a
timeout without uncommitted work escalates as before.

An agent CLI that could not start because its executable is missing or not executable
(`FileNotFoundError`, `PermissionError`), as for the few seconds in which a CLI replaces itself
while it updates, is started once more after 30 seconds, in the same turn (#218). Only if it
fails again is the turn a failure: `<agent> could not start (again, after one retry)`, an
escalation of class `tool_failure` whatever the step, a [sync](#conflicts-with-main) with files
in conflict on sensitive paths included. Any other start error is not retried, and is a
`tool_failure` too. A turn whose command would get a prompt longer than the kernel accepts in
one argument (#1122, [agy permissions](reference.md#agy-permissions)) is not started at all:
`<agent> not started: its prompt is <n> bytes…`, a `tool_failure` that a retry with the same
prompt would repeat. Every CLI devloop runs now reads its prompt from standard input, agy too
(#1124), so none of their turns gets there. To keep turns
from depending on an update in progress, see the recommendation under
[Installation as a dedicated user](guide.md#installation-as-a-dedicated-user).

With an agent user, a turn whose directories of the CLIs (#517), or the root of whose home
(#792: the sealed files of the shell and of start-up, `HOME_SEALED`, and the entries of
`HOME_ALLOWED`), hold an entry that is not in the lists of the code (unknown, of another type, a
sealed entry that is not root's), or cannot be listed, is refused before its CLI starts, and is an escalation of class `configuration` to the
operator that names the entry, whatever the step, a sync included, also after other models of
the chain were tried ([Agent user](guide.md#agent-user)).

## Rounds

A round is one evaluation of a head: a CI failure, or the reviews of every reviewer the review
level requires (one at level 1, two at level 2), whatever the number of reviewers. The round
limit (`max_review_rounds`) is checked before every new round, whether a review or a CI failure,
so a PR whose head keeps moving cannot be reviewed indefinitely. Replaying a verdict that is
already recorded is not a new round, and neither is a sync with `main` nor the second review of
a round already open. A round that `main` advancing interrupted before it was complete does not
count either (see [When `main` advances](reference.md#when-main-advances-during-a-round)): the round that
replaces it counts once. Nor does the review of an approved head that only a sync without
conflicts moved, nor the new review of an approved head whose approval the base revoked, nor
the approving review of an approved head that a sync with conflicts the implementer resolved
moved, which also starts beyond the limit (see [Resync after approval](#resync-after-approval)). Round numbers stay progressive, because they also name the findings
(`round/reviewer/ID`), so the round shown as the limit (`round 4 of at most 4`, `round 4/4`) is
`max_review_rounds` plus the rounds that did not count. The rounds the supervisor granted to the
PR with `/devloop grant-round` (#405, [Granting a review round](guide.md#granting-a-review-round))
raise the limit of that PR only: it is `max_review_rounds` plus the rounds granted, counted from
the dispatcher's `supervision` records of the PR, plus the rounds that did not count. So do the
rounds a trusted user grants with the same command on a `round_limit` escalation to the operator
(#553, [Granting a review round on an escalation to the operator](guide.md#granting-a-review-round-on-an-escalation-to-the-operator)),
whose records carry `operator: true`: they count in the limit, not in the caps of the delegation.

**A fix without a commit on a failed CI** (#1088): a fix that makes no commit (nor a merge of the
base), when the only open blocking findings are `ci` findings and the CI of the head, read again
once the fix is recorded, still fails (its checks, or with `[ci] final_workflow` the run of its
final part, as the snapshot reads them), opens no round: no review of the same head starts, which
would only read the same failed CI, and the PR goes back to the operator with a `round_limit`
escalation that records the head and `agent:review` as the label to resume from
([Granting a review round on an escalation to the operator](guide.md#granting-a-review-round-on-an-escalation-to-the-operator)).
A round granted before it is not spent.

**Review after a `/devloop fix` on an approved head** (#536): the review round that answers a
[`/devloop fix`](guide.md#fix-requested-by-the-operator-or-the-supervisor) of a user in
`trusted_users` does not count against `max_review_rounds`, and starts also at the limit, when the
round the fix answers approved the head the fix ran on: a complete agent round of the quorum
with an `approve` verdict, every review of it with a valid policy receipt and on the `from` head
of every fix record that answers the round, no blocking finding left open. The quorum must have
approved before the request: every review of the round is published before the comment of every
`/devloop fix` the fix answers, a review comment earlier in the conversation, a native review
(#325) at a time earlier than the command's, not the same second. A command written while the
round was still under review, whose approval came after it, gives no exemption even when the fix
runs after the approval. The findings closed
count with the dispatcher's closures (`finding` records) already recorded at the request: those
whose comment comes before the comment of every `/devloop fix` the fix answers, since GitHub's
comment ids grow with time, on whatever head they were recorded. A closure recorded after the
request never reaches back to it, even on the same head (a fix without a commit leaves it as it
was); without the comment ids no closure counts. Every fix that answers that round must be one asked with the
command, and every request of it must come from a trusted user: two `/devloop fix` before a new
review answer one round, and the second ran on a head no review approved. The round's own
verdict does not matter. At most
`max_requested_fix_rounds` such rounds per PR do not count (2, a cap of the code the configuration
may only lower, [Configuration](reference.md#configuration)); beyond them they count. The round
still counts after a fix of the reviewers' findings, after a `/devloop fix` on a head with a
request for changes, open findings, a CI failure that voided its approval, a reviewer still
pending or a review without a receipt, after a fix on a head other than the approved one (a sync
in between, or a second `/devloop fix` before the review), and when the
command came from the supervisor's or the coordinator's identity. A CI failure of the corrected
head is a round of its own and counts, as before. A round that replaces such a review because the
base advanced (#160) does not count either, and the cap counts it once.

**One head, one round** (#352, #359): a CI failure on a head that already has a review round,
not yet answered by a fix, does not open a round of its own when that round asked for changes or
approved; it joins that round as a `ci` finding (see [Approval and CI](#approval-and-ci)). A
round where a reviewer asked for the operator keeps its escalation. A CI failure before any
review of the head is a round of its own.

A `round_limit` escalation lists the rounds that count, each with its reason (the first review,
a CI failure, a review after a fix, a review after a sync whose conflicts the implementer
resolved, a new review of the same head or of a new one; a round the CI failure of its head
joined adds `con la CI fallita dello stesso head`, and `che ne ha fatto decadere l'approvazione`
when the round had approved), then the rounds that do not count with theirs, among them the
review after a `/devloop fix` on an approved head with the logins of who asked it (#536; one
beyond `max_requested_fix_rounds` is among those that count, and says so), and recalls that a
trusted user can grant one more round to that PR with `/devloop grant-round <reason>` and the
operator more rounds to every PR by raising `max_review_rounds` (#289, #553). It records the
`head` of the PR, which that grant must still find, and the label it `resume`s from.
A `round_grantable` escalation (#405) has the same lists and says instead that the supervisor
may grant one more round with `/devloop grant-round <reason>`. A `budget_grantable` escalation
(#411) of a turn the budget refused records, besides the step and its key, the `story`, the
`extension` the supervisor may grant with `/devloop grant-budget <reason>`, and the `kind` and
`agent` of the refused turn. A `budget` escalation to the operator records the `category` and
the step a retry runs with its key; from #595 to #964 it recorded the `story`, `kind` and `agent`
of the refused turn too, for the extension the coordinator could grant on it.
`devloop status` shows the counted rounds of each PR on the limit, as `rounds=<counted>/<max>`,
with the rounds granted in `<max>` and `(+<n> granted)` after it when the supervisor granted some,
followed by `(+<n> not counted)` when some rounds did not count. It reads them from the thread
also for a PR stopped in `agent:needs-operator` (as after `round_limit`) or
`agent:needs-supervisor`, whose thread the tick does not read.

### Approval and CI

A review round starts while the CI of its head is pending (#271), or while a head just pushed has
no CI yet within the [window of a new head](reference.md#ci-of-a-new-head): the review record
then carries `ci: pending`, and no full suite runs locally in place of the CI. The CI of the
same head decides what the approval is worth:

- **CI passed.** The recorded approval is applied without a new review, as a replay: no new
  round, and the PR goes to `agent:ready-to-merge` if the other conditions of the promotion hold.
- **CI failed.** The approval does not count for the merge: the PR is never promoted and never
  merged on it (or its failed jobs are re-run once first, see
  [CI failures not pertinent to the PR](reference.md#ci-failures-not-pertinent-to-the-pr)).
  **One head, one round** (#359): the failure does not open a round of its own. The dispatcher
  adds a `ci` record to the round that approved, with the failed checks as its `ci` finding;
  the round's verdict becomes `request_changes`, the approval decays, and the PR goes to
  `agent:changes` for the fix, without a new round. The round still counts once against
  `max_review_rounds`. The trace stays: the `ci` record's note says that the CI failure voided
  the approval of its round, the `ci_round` event in the round's register carries
  `voided_approval: true`, and the round's reason in a `round_limit` escalation says so. The
  same holds when the CI of an approved head fails later, with the PR already in
  `agent:ready-to-merge`: the promotion's receipt is superseded, as for any round that does not
  approve.
- **No CI after the window.** When no CI is expected, with `local_tests` other than `full` the
  full suite runs locally before the promotion; if it fails, the PR goes to
  `agent:needs-operator`. When a CI is expected (#788,
  [CI of a new head](reference.md#ci-of-a-new-head)), `none` counts as pending, with any
  `local_tests`: the approval waits for it up to `[ci] required_timeout_minutes` from the push,
  then the PR is escalated as `ci_missing`.
- **Final part of the CI.** With `[ci] final_workflow` (#882,
  [Final part of the CI](reference.md#final-part-of-the-ci)), an approval whose head meets every
  other condition of its promotion does not promote it yet: the dispatcher runs that workflow
  with `workflow_dispatch`, once per head, and its run counts as part of the CI of the head.
  Running, the approval waits as with a CI pending; passed, the approval is applied without a
  new review; failed, it joins the round as a `ci` finding, as above. The same holds at level 0.
  The intent of the dispatch is a `final_ci` event of the journal of the turns, written before
  the dispatch is sent and never sent again for the same repository, PR, workflow and head.
- **Log of the failed step not available.** A CI failure becomes a `ci` finding only with the
  lines of the failed step of each failed GitHub Actions job (#1055, #1109,
  [The CI finding](reference.md#the-ci-finding)): when `gh run view --job --log-failed` is empty
  or cannot be read for a completed failed job, the dispatcher falls back to the single-job REST
  log endpoint using the job's step metadata (#1109). While one of the failed jobs still has no
  lines from either source, the finding waits and the
  dispatcher reads the logs again at each tick, up to `[ci] required_timeout_minutes` from the
  first read without them. That first read is a `ci_log_wait` event of the journal of the turns
  (repository, PR, head, run, `attempt`, `job` and time), written once per repository, PR, head, run
  and attempt, so that the wait survives a restart and does not start again when another job of
  the same attempt fails later without its log. The `attempt` is the `run_attempt` of the
  failed job, read with the API: a re-run from GitHub, of all the failed jobs or of some of
  them, is a new attempt, whose first read without the log writes a new event. When it cannot
  be read, the event of that job counts, else the latest event of the run, else a provisional
  event with `attempt: null` is written for the job; once its attempt is read, the event of
  that attempt is written with the time of the provisional one, so the wait does not start
  again. After it, the PR is escalated as `ci_infrastructure`, with
  `cause: ci_log_missing` and the ids of the failed jobs of the head (`jobs`) in the record.
  On that escalation a `/devloop fix <request>` of the supervisor (on an escalation of its own)
  or of a trusted user is a command: its `supervision` record, `applied`, gives the PR back
  the label of its step, and the next tick runs that fix (#1055).

A request for changes waits for the CI of its head in `agent:changes`, unless the head conflicts
with the base (#392): GitHub runs no CI on it, so the fix starts at once, with the review's
findings and no CI summary of that head, and the CI runs on the head the fix produces. Such a
head is never escalated as `ci_missing`.

A round that asks for changes while the CI is pending, or within the window, sends the PR to
`agent:changes`, and the fix waits for the CI of the same head. If that CI fails (after the
re-run of its failed jobs, when there is one), **one head, one round** (#352): the failure does
not open a round of its own. The dispatcher adds a `ci` record to the round that asked for
changes, with the failed checks as its `ci` finding; the round's register gets the `ci_round`
event, the round still counts once against `max_review_rounds`, and the one fix that follows
answers the reviewer's findings and the CI failure together. If that CI passes, or the window
ends without CI, the fix starts with the reviewer's findings; checks the base branch requires
and that never appeared are not escalated then: the fix pushes a new head, which gets its own
CI.

The same holds for a round still waiting for other reviewers when one of them already asked for
changes, or when every reviewer so far approved (#359): the failure joins it, and the round
waits for the others as before. A round where a reviewer asked for the operator, and none for
changes, does not take the failure: its `needs_operator` verdict keeps precedence and the PR
waits for the operator. A `needs_operator` for the trust policy (#434) counts here as the
`request_changes` or the approval it acts as. Nor does an approval already void, without a receipt or with a receipt
found stale after it (see [Resync after approval](#resync-after-approval)): the failure is a CI
round of its own, as before.

A CI already failed before the review is a CI round, as before: no review runs on that head.

## PR marker

A devloop PR is recognised by its branch, `agent/issue-<n>` (or, with `attempt_identity`, the
branch of a later [attempt](#attempt-identity), `agent/issue-<n>-attempt-<k>`), opened by a
trusted user. Its body
ends with a hidden marker that records the issue, implementer and reviewer: text may be edited
above it, but the marker must stay the last line. With `attempt_identity` on (#384) it also
records the [attempt](#attempt-identity) of the PR, which the journal must confirm.

Since #1061 the marker of a PR whose issue declares views in its section "Viste visive", with
`[visual_references]` on, also records `visual`, `{base, directory, index, views}`: the commit
the branch of the first turn of the implementation started from, the paths of the table at that
moment and the ids of the issue, kept in `<state_dir>/visual-references.json` for the retries
before the PR (written before the first turn, which does not start when the write fails) and
removed from there once the PR is opened. Its
fixes read the [visual references](reference.md#visual-references) there, whatever the overlay
and the branch say later; a PR without it gets none. Since #1062 its reviewers read the same
references there, beside the screenshots of the head from the CI, with `ci_workflow` and
`ci_artifact` in the table ([visual comparison](reference.md#visual-comparison-of-the-reviewers)).

Since P12-1 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#38-il-piano) the marker of
a new PR also records `implementer_choice`, `{source, scope}`: how the implementer was chosen at
the takeover (`source`: `command` or `label` for the [`agent-choice` record](#agent-choice-records)
in effect on the issue, written for a `/devloop agent implementer` command or an `impl:<kind>`
label, since P12-2; `runtime default` for the [runtime default](#agent-default-records) of the
project, since P12-5; `area` for an area label of `[roles.implementers]`, `default` for
`roles.implementer`) and the scope of that choice (`scope`: `issue` for the command and the
label, which hold for that issue only; `project` for the runtime default, the area map and the
default, which hold for the whole project). It is informative only: no receipt, approval
or check depends on it, and [`devloop status`](reference.md#implementer-and-reviewers-in-devloop-status)
shows it. A PR opened before P12-1 lacks it, and its source is shown as not available, never
deduced from the labels or the configuration of now.

Since P12-3 (#784) the marker of a PR opened while a set of reviewers was chosen on its issue
also records `reviewer_choice`, `{keys, source, scope, number}`: the keys of the set in effect on
the issue at the opening of the PR, the source of its record (`command` or `label`), the scope
`issue` and the number of the issue. It is how the choice of the issue passes to the PR: its
rounds choose their reviewers among the set until an [`agent-choice` record](#agent-choice-records)
of the reviewers on the PR replaces it. A later choice on the issue does not change it.

Since P12-6 (D9 (b)) the implementer of an open PR can change with a `/devloop agent implementer`
command of a trusted user on the PR. The marker, which only the implementer that opened the PR
writes, keeps that initial implementer and its `profile` unchanged: the change is recorded by
the dispatcher's [`agent-choice` record of the implementer](#agent-choice-records) on the PR,
which with the marker makes the record of the PR. The implementer in effect is that of the latest
change, or else that of the marker; the marker's profile stays among the authors of the PR.

Since Q10-5 of [ADR 0010](../adr/0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md#55-registrazione)
(#1103) the marker of a new PR also records `grade`, `{grade, source, reasons}`: the work grade
assigned to the implementer at the takeover (`grade` in `small`, `normal`, `large`; `source` in
`label`, `preflight`, `default`, and since #1105 `quota` when the quota of the implementer's group
shifted a `normal` issue to `small`; `reasons`, the structured list of inputs, section 5.3
exceptions and, with `quota`, the `{kind: "quota", group, window, used_percent, left_percent,
resets_at, read_at, threshold}` reading used, [Work grade](reference.md#the-quota-left-shifts-the-grade)).
PRs opened before #1103 lack it and stay valid.

## Readiness check records

The outcome is a comment on the issue, written with the checker's identity and header, whose
marker records the outcome and a hash of the title, the body and the trusted users' comments.
The hash leaves out devloop's own records and comments whose first line is a `/devloop`
command. A record is recognised by its provenance and its metadata together: it starts with the
attribution header, it is written by an identity allowed to write devloop records (an agent's or
the dispatcher's app, or a trusted user for an actor without an app), and it ends with a valid
devloop marker. Escalations, agents that stop (`Work blocked`, `Lavoro bloccato`) and the checks themselves
carry one. Any other trusted comment counts, even one that starts with the header: without
GitHub Apps devloop and the operator share a login, and the header alone would hide a
requirement the check never saw.

Since #270 the marker also records `base`, the commit of the base branch the check ran on, and
each gap its `repository_dependent` flag. A failed outcome with at least one such gap holds only
while the base branch stays at `base`; one whose gaps all concern the text holds for the hash
alone. A failed outcome also stops holding when the latest `labeled` event of `agent:ready`
comes after the check's comment (by GitHub's `created_at`, a later second) and one of the
issue's admitters wrote it. Records written before #270 lack both fields and are read as
before: their failure holds for the hash, the dependency is never inferred from the
descriptions, and the label added again repeats them too. A failure reused to block the issue
again keeps the `base` of its record.

Since #1103 (ADR 0010, Q10-5) `devloop/schemas/preflight.json` also requires `grade`
(`small`, `normal` or `large`), `grade_reason` (a string) and `security` (a boolean), recorded
in the `preflight` marker and preserved when a failed check is reused to re-block the issue.
Outputs written before #1103 get defaults (`normal`, `""`, `false`) via `schema.DEFAULTS`, and
existing `preflight` markers without those fields remain valid.

Since #1112 `devloop/schemas/preflight.json` also requires `merge_reserved` (a boolean) and
`merge_reserved_reason` (a string), defaulted to `false` and `""` via `schema.DEFAULTS` for
legacy outputs. The two fields are written in the `preflight` marker only when `merge_reserved`
is `true`: they are never a readiness gap and never change `ready`, so implementation proceeds
as usual while devloop enforces the reservation at promotion and merge even in `"auto"` and
`"strict"` modes. `merge_reserved_reason` is redacted as the other free texts of the record.

Since #472 the marker also records `trust_policy` (`none`, `covered` or `uncovered`) and
`trust_policy_reason`, the check's declaration on the trust policy. An `uncovered` outcome is
never ready: its first gap, of kind `operator_decision`, is written by devloop with the question
"Do you approve the change to the trust policy described here?" ("Approvi la modifica della
policy di fiducia descritta qui?" in Italian, the project's
[language](reference.md#language-of-the-texts) choosing, #632) followed by the reason, so the class
of the escalation is `operator_decision`. Records written before #472 lack both fields and are
read as `none`; a reused outcome keeps them.

Since #672 each gap also records `prerequisite` and `blocked_by`, the missing prerequisite it
waits for, and a failed outcome whose gaps all name one adds no label: see [Prerequisite
blocks](#prerequisite-blocks).

Since #1068 the marker also records `references`, the references the check cites for the
implementer (the library, the components or the conventions the project declares for the area
the issue touches), each on one line, and only when there is one: the field is missing otherwise,
as in the records written before. They are informative: never a gap, never part of `ready` or of
the hash. The comment shows them under "References for the implementer" ("Riferimenti per
l'implementer" in Italian), they are redacted as the other texts of the record, a reused outcome
keeps them, and the implementer gets those of the positive check that admits the issue in its
prompt ([reference](reference.md#evidence-of-a-blocking-finding), "The reuse"). A record whose `references` is not a list of texts
is not valid.

Since #1074 the hash of the request also binds the groups of
[conditional instructions](reference.md#conditional-instructions) the check got: they are frozen
at the first check of a request, in `<state_dir>/conditional-instructions.json` and not in the
marker, and the implementation of the same request gets the same groups, as do the turns on its
PR, which may add others (#1075). The record does not change: a new request takes a new
selection.

The dispatcher removes only a block that belongs to the check. The check owns
`agent:needs-operator` only if it added the label when the label was absent: its record keeps the
number of earlier `labeled` events of the label, and the dispatcher must have written the only
one since. The check loses the block, which then stays until a person removes it, if the label
was removed and applied again, if a comment starting with the attribution header, written by an
identity allowed to write devloop records, came after the check (another escalation, or
anything that may be one, marker or not; the dispatcher's [ledger records](#evidence-and-telemetry),
such as the turn of a recheck, and its [supervision traces](#supervision-trace), such as the
answer to a command that does not apply, and its `recheck`, (#483) `approve` and (#968)
`command-malformed` answers do not count, nor, since #468,
a comment of the supervisor's identity that carries neither a `notice` nor a `preflight`
marker), or if the attribution is uncertain. A comment from
anyone else, header or not, never touches the attribution. A label already present when the
check failed is never the check's.

A failed outcome on a block the check owns is routed again from its own class (#928), as a new
escalation would be: when it goes to the supervisor (`preflight_default` in merge mode `auto`,
under the conditions of any escalation to the supervisor), its record is not `blocked`, the
dispatcher writes a `notice` escalation with `to: supervisor` after it, adds
`agent:needs-supervisor` and then removes `agent:needs-operator`. Otherwise the record stays
`blocked` and the block stays with the operator.

A failed outcome whose gaps are all `tool_unavailable`, none `repository_dependent` nor with a
`prerequisite`, and with no split, records `class` `tool_failure` (#1184,
[Tools not available](guide.md#tools-not-available)): the record is never `blocked`, and the
dispatcher writes after it a `notice` escalation of class `tool_failure` with `step`
`preflight` and the `key` of the check's input (`base` and `request`), to the supervisor or to
the operator as `_supervised` routes it; routed to the supervisor, a block the check owned
goes. Its comment ends with how a retry runs the check again, not with the resume of a block
of the check. A record of class `tool_failure` is never reused (`preflight_state` is `run`):
once no label of an escalation holds the issue, the check runs again on the current base. An
outcome recorded before #1184 with the same gaps, reused (`preflight_block`), escalates the same
way, with the `base` of its record, or to the operator with no `step` when it has none. A block
someone else set keeps the outcome as it is, with no escalation.

On a request of a person (#468), `/devloop recheck` from a trusted user or `agent:ready` added
again by one of the issue's admitters, the check runs; the coordinator's `agent:ready` (#528)
counts no more since #963, nor its `/devloop recheck` since #964
([The coordinator](guide.md#the-coordinator)). The check runs, and owns the block it then records, if the
block is still the issue's latest: the label has one name only, the latest record is `blocked`
with `class` `operator_decision` or `preflight_default`, no `notice` of another class (or
without one) from an identity allowed to write devloop records came after it, and the label
events are those the record counted plus the dispatcher's one. Other text after the check does
not count here. The request is read when the check starts and kept for its outcome: the ledger
record of the check's turn spends a `/devloop recheck` before the outcome is recorded, while
the conditions above are read again when it is. A request on an issue in
`agent:needs-supervisor` never runs a check: it is refused, with the latest escalation after the
check as the reason, and every label stays. A request that fails these conditions runs no check: the `recheck_refused`
action logs the reason and answers on the issue with a dispatcher comment ending with a
`recheck` marker: `request` (`recheck` or `relabeled`), `by`, `reason` and, when an
`agent:ready` added again is pending, `labeled`, the time of its `labeled` event. The answer is a
devloop record, so it spends the `/devloop recheck` written before it; an `agent:ready` added
again counts as answered by a `recheck` record after the latest check with the time of its
label. The record leaves the readiness hash and the block's attribution as they are, and only
the dispatcher's identity writes it.

## Conclave records

The [conclave on a block](guide.md#conclave-on-a-block) (#141) works on two records.

**The block.** The `notice` of an agent that stopped (`event: blocked`) records, since #141, the
agent's key (`agent`), its reason (`reason`), the step (`step`: `implement`, `fix` or `sync`)
and the commit the step started from (`head`: the base commit of the branch for an
implementation, the PR's head for a fix or a sync). A notice without them, written before #141,
convenes no conclave. The durable reference of a block is `{kind: "blocked", comment, agent,
step}`, `comment` being the id of the notice's comment, or, for a review round whose verdict is
`needs_operator`, `{kind: "review", round, reviewer, head}` of the first `needs_operator` record
of the round for a decision (one for the trust policy is no block, #434). With `conclave` configured that record suspends the round: it is the block even
while the receipt of the round still waits for other reviewers.

**The conclave.** One dispatcher comment per block, edited as the conclave goes on, ending with a
`conclave` marker:

| Field | Content |
|---|---|
| `block` | the durable reference of the block, as above |
| `step` | `implement`, `fix` or `review` |
| `issue`, `issue_hash` | the issue and the hash of its request (title, body and trusted comments, as for the [readiness check](#readiness-check-records)) when the conclave opened |
| `commit`, `head` | the commit of the block, which every call checks out; on a PR its head when the conclave opened (null on an issue) |
| `diff_hash` | SHA-256 of the uncommitted changes of the agent that stopped, attached to the prompts: the tracked files as `git diff`, the new untracked files with their content (split at LF only, every other separator kept as it is) and the SHA-256 of their bytes |
| `proposal` | the proposer (`agent`), `state` (`pending`, `started`, `done`, `missing`), `missing` (the reason, when missing), the `resolution` and its `hash`, the reserved fields (`reserved`, `reserved_reason`, `operator_question`, `options`) and `profile`, the profile the contribution was given with (identity, kind, model, effort and arguments, a fallback model included; null until it is done) |
| `votes` | the two voters, each with `state` (also `waiting`, #605: unavailable, waiting for the operator's substitute vote, #945), `missing` (also the reason of a `waiting` vote), `vote` (`APPROVA`, `BLOCCA`), `reason`, the reserved fields, `profile` and `proposal_hash`, the hash of the text it voted on |
| `substitute` | since #605, absent or null without a substitute vote; else the wait for it, the operator's: `index` and `member` of the vote it replaces, `why` the member is missing, `deadline` (UTC, from the first unavailability plus `conclave_substitute_timeout_seconds`), `conclave` (the comment id the command names), `state` (`waiting`, `voted`, `expired`, `void`: a second member failed or the context changed), `last` (the latest comment id already read: only later commands count), `refused` (the latest five refused commands, `{comment, why}`, the supervisor's identity's among them, #945) and, once voted, `comment`, `by` (the login of the operator), `verdict` (`APPROVE`, `BLOCK`, `RESERVED`) and `at`, and `role` `operator`, the vote of a trusted user in person (#945, ADR 0013, point 1). The substituted vote records the operator's login, with `kind` `operator` and an empty model. A vote of the coordinator recorded before #965, which removed it, has no `role`, its login in `by` and its identity, kind, provider and model in the profile: it is still read and shown as such |
| `hash` | SHA-256 of the proposal's text: the content evaluated. The text is the proposer's with the names of the parameters in place of the host's values, redacted before the hash (#620, [Host details in the published texts](reference.md#host-details-in-the-published-texts)) |
| `stale` | why the frozen context stopped holding, `""` otherwise |
| `outcome` | `UNANIMOUS`, `BLOCKED` or `RESERVED`; `""` while the conclave is open |
| `resumed` | since #142, absent or null until a `UNANIMOUS` decision restarts the work, then `{evidence}`: the file of the dispatcher's logs with the uncommitted changes of the agent that stopped (`{file, bytes, sha256}`), or null when there were none |

A record is read back only from the dispatcher's identity and with a valid structure, and it must
hold together: `hash` is the hash of the recorded text, every vote was given on that hash, every
contribution done records its `profile`, the profiles distinct two by two by identity and by
`(kind, model, effort)` (the substitute vote excepted, #605), a `waiting` vote
only while `substitute` waits for it, the recorded outcome is the one its contributions give,
and only a `UNANIMOUS` one is `resumed`. A record that does not hold is logged and
left to the operator: the block gets no other conclave. Each call is also a ledger `turn` of kind
`conclave` ([Evidence and telemetry](#evidence-and-telemetry)).

**After the decision (#142).** The latest decision of an issue and its PR is the `UNANIMOUS`
record, among those that hold, with the greatest comment id (GitHub's comment ids grow with
time) on the thread of its block: `step` `implement` on the issue, `fix` or `review` on the PR,
with `issue` the issue's number. Its resolution reaches a prompt only while `issue_hash` is the
hash of the issue's request read now, `head`, when not null, is the head the step works on, and
no trusted user wrote `/devloop veto` after it on either thread. A step that ran with it records
the comment id of the record in `conclave`: in the `pr` marker of the implementation, in the
`fix` and `review` markers, and in the `notice` of an agent that stopped, which then convenes no
other conclave. The escalation of a veto (`class: conclave_veto`) records in its `notice` the
comment of the decision (`veto_of`) and of the veto (`veto`): it spends that veto, and a PR is
suspended once per decision. A `review` block whose record is `resumed`, on the PR's head and on
its latest round, is not replayed: the next review opens a new round, as after `/devloop
rereview`. Any `resumed` record of the dispatcher on the issue or on its PR, whether its
resolution still holds or not, makes the merge of that PR human: the snapshot plans it in mode
`off`, the `operator_merge` notice says why, and `_do_merge` checks it again before merging.

## Receipts

Every agent review, CI round and promotion records a **receipt** in its marker:

| Field | Content |
|---|---|
| `pr`, `base`, `head` | The PR, the base branch commit and the head the level was computed for |
| `policy` | The policy version: the SHA-256 of the loaded policy configuration, including key, app, kind, model, effort and `review_args` of every reviewer of the pool, the providers it declares and `provider_quorum` when on ([Reviewers by provider](reference.md#reviewers-by-provider-and-the-third-reviewer), #409), `fallback_provider_ban` when on ([No fallback on the authors' provider](reference.md#no-fallback-on-the-authors-provider), #410), `second_reviewer` when not `parallel` ([When the second reviewer starts](reference.md#when-the-second-reviewer-starts), #521), the grade scale of a reviewer of the pool, only when it has one ([Model and effort by grade](reference.md#model-and-effort-by-grade), ADR 0010, Q10-6, #1104), and, when there is one, the SHA-256 of the [project file](reference.md#project-file) (ADR 0006, R2) |
| `level`, `reasons` | The effective level and why: default, label with its author, sensitive paths, earlier level, and with level 0 enabled the `reviews:0` label with its author, time, whether it applied and the paths outside the allowlist. Since #1103 (ADR 0010, Q10-5) `reasons` also includes a `{kind: "grade", grade, source, reasons}` entry recording the PR's work grade, its source (`label`, `diff`, `default`) and reasons (diff metrics, labels, section 5.3 exceptions, previous acquired grade, and since #1105 one `{kind: "quota", group, window, used_percent, left_percent, resets_at, read_at, threshold}` per quota group whose low weekly quota shifts a `normal` PR to `small` for its agents with a scale: recorded at the first decision of the PR and carried by every later receipt and `fix`/`sync` marker while the grade stays `normal` without exceptions, [The quota left shifts the grade](reference.md#the-quota-left-shifts-the-grade)); the turn of such an agent records `{grade: "small", source: "quota", …}`; like the rest of `reasons`, it is not compared when checking approvals, and earlier receipts without it remain valid. Authenticated `fix` and `sync` markers (written by an implementer of the PR) carry the same `grade` record `{grade, source, reasons}` when a fix or conflict-resolution sync computes a grade, so the acquired PR grade is recovered across restarts independently of the optional ledger; earlier `fix` and `sync` markers without `grade` stay valid |
| `reviewers` | The reviewers the level requires, in order (none at level 0, or when the pool has not enough independent ones). At every configuration (#409, ADR 0010 section 3.3, #1090) an open or promoted round keeps the reviewers its receipt recorded while they still meet the rules, and only a new round chooses again (skipping reviewers whose quota group is remembered exhausted, or whose whole chain is remembered unavailable with `provider_quorum`, without dropping owners of open findings) |
| `profiles` | The identity and tuple `(kind, model, effort, review_args)` each required reviewer reviews with now, and its `provider` when declared (#409). Since #1104 (ADR 0010, Q10-6) the model and effort are those of the PR's work grade in the reviewer's scale, the configured ones without a scale: a rise of the grade that changes them voids the approvals ([Model and effort by grade](reference.md#model-and-effort-by-grade)). At level 1 the PR's recorded reviewer stays required even when it is no longer in the pool, so the policy version does not cover it: its profile does |
| `findings` | Only in the reviews of a round with a [findings-only review](#findings-only-reviews) (#416): its reviewer, never required and never compared when an approval is checked |
| `choice` | Only when a set of reviewers chosen for the PR or carried from its issue held for the round (ADR 0012, P12-3, [Agent choice records](#agent-choice-records)): `{keys, source, scope, number}`, the set the round chose its `reviewers` from; or, without one, when a runtime default of the reviewers of the project held (P12-5, [Agent default records](#agent-default-records)): `{keys, source, scope}` with `source` `runtime default` and `scope` `project`. Never compared when an approval is checked: the policy version stays that of the pool (D7 (b)). While the round reviews the PR's head, its promotion and the merge recompute the receipt with this set; a new round uses the set in effect. A reviewer with open findings outside `keys` and outside `reviewers` is left out of the round: the quorum closes its findings ([Findings and who closes them](#findings-and-who-closes-them)) |
| `second_reviewer` | Only with two required reviewers and `review_policy.second_reviewer` other than `parallel` (#521): `sequential` or `parallel_cancel`. The round reads its mode here: when the record of the first of `reviewers` does not approve (an `approve`, or a `needs_operator` for the trust policy without findings of its own, approves), the round is complete with that verdict and waits for no other reviewer ([When the second reviewer starts](reference.md#when-the-second-reviewer-starts)). The policy version covers it, so it is not compared apart |

Promotions and escalations for a pool without enough independent reviewers are dispatcher
comments with a `policy` marker, read only from the dispatcher's identity. Before promoting a
round the dispatcher recomputes the receipt. The approvals count only if each required reviewer
approved and the commit of base, the policy version, the level, the required reviewers and their
profiles (and the head) all match. A different commit of base is admitted only when the commits
of `main` in between left the PR's files alone (see
[When `main` advances](reference.md#when-main-advances-during-a-round)). When the base branch advanced
onto the PR's files, the policy or the
configuration of the pool or of a required reviewer (apps, models, efforts, `review_args`)
changed, or the level rose, the PR stays in
`agent:review`, a dispatcher comment says what changed, and the next tick runs a new review,
even of the same head. That review is a
round like any other: it may start while the CI runs, and its approval waits for the CI of the
same head (see [Approval and CI](#approval-and-ci)). Approvals recorded before receipts existed have none:
they are not promoted and need a new review; their rounds and open findings stay as they are. A
PR already in `agent:ready-to-merge` keeps its label until something sends it back to review.

## Merge directives and record

How devloop merges in the `"strict"` and `"auto"` [merge modes](guide.md#merge-modes):

- **Operator-only paths.** A PR whose full diff (the paths the review level reads: deletions and
  both sides of a rename included) touches `operator_only_paths` behaves as `"off"`, whatever the
  mode. The default is `docs/adr/`, `AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `AGENTS.override.md`;
  an entry is a directory prefix or a file relative to the root, as for `sensitive_paths`. The
  instruction files of the agent CLIs (`AGENTS.md`, `CLAUDE.md`, `GEMINI.md`,
  `AGENTS.override.md`, in any directory and in any case, as for level 0, #759) and the
  configuration of the CLIs (`.claude`, `.mcp.json`,
  `CLAUDE.local.md`, `.codex`, `.gemini`, `.agents`, `.agent`, `_agents`, `_agent` as the first
  component of the path) count as operator-only whatever the list says, an explicit one too
  (advisory GHSA-3xpr-v9h8-27jh).
- **Merge directives.** The same in `"strict"` and `"auto"`. A tick plans a merge only for a
  ready PR that meets them in its snapshot, and the merge reads them all again just before it
  runs, reviews, finding closures and policy records included (read again from the comments,
  with the same identity checks as the snapshot):
  - the PR is open and in `agent:ready-to-merge`, without `agent:needs-operator`,
    `agent:needs-supervisor` or `agent:merge-hold`, and no hold or release command waits to be
    applied. `agent:merge-hold` holds the merge whichever command set it: a `/devloop hold`, or
    a `/devloop hold-merge` (#1165), whose `hold` record, with `scope` `merge`, lets the
    reviews and the fixes of the PR go on ([Holding a merge](guide.md#holding-a-merge));
  - the head is the approved commit (at level 0, the promoted one), unchanged since the
    snapshot;
  - GitHub reports `mergeable` `MERGEABLE` and `mergeStateStatus` `CLEAN`;
  - CI is `pass`, or `none` when no CI is expected (#788): one rule for promotion and merge. A
    head without CI whose CI is expected (the base branch requires checks, a workflow runs on
    `pull_request` towards it, an earlier head of the PR had CI, or that evidence cannot be
    read; [CI of a new head](reference.md#ci-of-a-new-head)) is not merged: a ready PR goes
    back to `agent:review`, as with a CI running again, and past `[ci]
    required_timeout_minutes` from the push it is escalated as `ci_missing`;
  - no blocking finding is open, and the [acceptance map](#acceptance-criteria-coverage) holds;
  - the PR declares no actions of the operator (`operator_step`) that a trusted user has not
    confirmed with `/devloop operator-step done` ([Operator steps](guide.md#operator-steps),
    #762);
  - no explicit operator merge reservation holds from an already-authorized source (#1112,
    `devloop/mergereserve.py`): a cited ADR on `origin/<base_branch>` whose plan table or
    step-specific prose reserves the merge of the issue's step (or `#<issue>`), an authorized
    operator `/devloop approve` on the issue, the authorized issue text, the latest valid
    readiness check with `merge_reserved: true`, or any quorum review with
    `merge_reserved: true` (persisting across later approvals and base realignments). Technical
    approval of the diff (`verdict: "approve"`) does not override an explicit merge reservation.
    The check is re-run before `_do_merge` and `_delegated_merge`, fails closed when an
    authorized source cannot be read or the issue history is incomplete, and records a
    `merge_reserved` event with its sources and reasons in the dispatcher's ledger;
  - the conditions of the promotion: the receipt recomputed now matches the approvals of every
    reviewer the level requires (an earlier base is admitted as at promotion, see
    [When `main` advances](reference.md#when-main-advances-during-a-round)); at level 0, the checks of its
    promotion (level still 0, its labels, every expected check `success`, no standing
    `REQUEST_CHANGES`).

  When one is missing devloop does not merge, and the revocation already in place applies: a
  moved head, CI running again or failing, or a level 0 that no longer holds is revoked as on
  any tick of a ready PR; a receipt that no longer matches is recorded as `stale` and the PR goes
  back to `agent:review` for a new review; an open finding sends it to `agent:needs-operator`. A
  PR that is `BLOCKED`, `BEHIND` or `UNSTABLE` stays ready and waits. **No mode, and no agent,
  merges with CI not green, with blocking findings open or without the approvals required.**
- **Labels at the last moment.** The checks above take time. So, just before the merge call (and
  before the hold of the auto-pin of a [step on the host](guide.md#step-on-the-host)), devloop
  reads the labels of the PR again with the API (#519). It never reuses the read the tick or
  the merge started from, and applies the same label rules to the new read. An
  `agent:merge-hold` added a few seconds earlier, or another label that holds the merge, stops
  it: devloop does not merge and writes why in the log and in a "Merge not executed" comment
  ("Merge non eseguito" in Italian) on the PR, with the time of that read. In a [delegated
  merge](guide.md#delegated-merge) the dispatcher's `agent:needs-operator` of the
  `operator_merge` is the expected one, while `agent:merge-hold` refuses the command. The labels
  of the linked issue are not checked. The "Merged by devloop" section gives the time of that
  read.
- **How.** `gh pr merge --merge --match-head-commit <approved head>`: a merge commit, only if
  the head is still the approved one. It runs with the [merger app](reference.md#the-merger-app) when
  `[apps.merger]` is configured, with a token minted at that moment and limited to
  `contents=write` and `pull_requests=write`; without it, with the local `gh` login devloop runs
  with. No other GitHub App, the dispatcher's included, gets `contents=write`. The branch is
  kept. A merge that GitHub refuses goes to `agent:needs-operator` like any `gh` failure.
- **Slot.** A merge takes a slot of `max_actions_per_tick`. In `devloop tick` it runs alone,
  after the actions planned before it and before those planned after it
  ([Parallel actions](reference.md#parallel-actions)); in `devloop run` it runs in the
  [merge lane](guide.md#the-merge-lane), one merge at a time, alongside the actions on other numbers.
- **Record.** A `merged` marker of the dispatcher records the head, the receipt, the
  level and the mode, and in `merged_by` the login of the merger app when it merged (none with
  the local login). Its text, the section "Merged by devloop" ("Mergiata da devloop" in Italian:
  like every text of a promotion, of a merge and of a receipt it follows the project's
  [language](reference.md#language-of-the-texts), #634), says that devloop decided the
  merge and names who ran it: the merger app (its login without `[bot]`) or the local `gh`
  login. Since #338 they go in the comment of the promotion the merge concludes, which the
  dispatcher edits: the latest `promoted` record it signed, read just before the merge, for the
  merged head and with its [receipt](#pr-receipt), if any, still `current`. The section follows
  the text of the promotion and its receipt, with the policy receipt recomputed for the merge
  only when it reads differently from the promotion's, and the `merged` marker follows the
  `policy` and `receipt` ones. A promotion that devloop does not merge (the merge is the
  operator's, or a hold stops it) keeps its comment of promotion and receipt. Without such a
  comment, when the edited one would exceed the limit of GitHub or when the edit fails, the
  record is a comment of its own, as before #338. The [daily summary](#daily-summary) counts a
  `merged` record on the day GitHub reports for the merge of its PR, when known, not on the day
  of its comment. A [delegated merge](guide.md#delegated-merge) (#486) has the same record, with
  `delegation`: the command (`merge`), its author (`by`), the id of its comment (`comment`) and
  its `reason`; its section, "Merged by devloop on delegation of the supervisor" ("Mergiata da
  devloop su delega del supervisore"), quotes the reason. A [reserved merge of the
  coordinator](guide.md#the-reserved-merge-of-the-coordinator) (#529), removed by #964, had the
  same record, whose `delegation` also carried `role: coordinator`.

## Supervision trace

The trace of the commands of the [escalations to the supervisor](guide.md#escalations-to-the-supervisor)
and of the [escalations to the operator](guide.md#commands-on-escalations-to-the-operator):

**Trace.** Every command applied leaves a dispatcher comment with a `supervision` marker: the
command, its author, its reason, the id of the comment that carried it, the class and the outcome
(`applied`, `accepted`, `decided`, `escalated`, `refused`, `limit`, `granted` or `merged`), with the key
and the attempt for a retry, the defaults for an acceptance and, for a decision, its text (in
`reason`) and the gaps it answers. Until #964, with `[roles.coordinator]` (#528), a command of
the coordinator's identity outside its perimeter was answered as not applicable and spent by a
record whose command may be none of the supervisor's, such as `reconcile` or `veto`: a plain
lower-case word, and only with the outcome `refused`. Such a record is still read, and still
spends its command; devloop no longer writes it, since the perimeter is removed. With
`[delegations] control_plane` (#953), the `/devloop retry <reason>` of the app of the control
plane leaves the record of a trusted user's retry, its login in `by` and its reason in
`reason`, `applied` only after its `control_plane_unblock` event in the
[turn journal](#turn-journal); so does its `/devloop grant-round <reason>` (#954), the record of
a trusted user's grant, `granted`, and its `/devloop resume <reason>` (#954), a record whose
command is `resume`, outside the commands of the supervisor, `applied` when the item went back
to the state its escalation recorded; so do its `/devloop recheck <reason>`, as the command
`recheck` (`applied`, `limit` or `refused`, counted with the retries of the readiness check),
and its `/devloop fix <request>`, as the command `fix` with the request in `reason` (#976); any
other command of the app on an escalation is `refused`, with
the reason in the text, its `push`, `workflow` and `commit` too, recorded under those names.
With `[delegations] control_plane_decisions` (#1063) its `/devloop decide <text>` is a delegated
decision of the assistant, no command: it leaves no `supervision` record, and enters instead
the hash of the request of the issue, tagged apart from the decisions of the operator, so that
a new one runs the readiness check again ([The control plane
app](reference.md#the-control-plane-app)); without decisions the hash is the one of before. A new round asked by the supervisor with `/devloop rereview
<reason>` (#491) records the round without a verdict it replaces (`round`) and the reviewers of
its quorum that gave none (`reviewers`); `applied` and written after the latest review record of
the PR, it voids that round as the `/devloop rereview` of a trusted user does: the next review
opens a new round, which counts against `max_review_rounds`. While no review record follows it,
another `/devloop rereview` of the supervisor is `refused`. A round granted with `/devloop grant-round` (#405) carries the
analysis of the causes in `reason`, the `head` it was granted on, the rounds granted to the PR
with this one (`granted`), the cap of the PR (`cap`) and what remains (`left`), the grants of the
UTC day with this one (`daily`), the daily cap (`daily_cap`) and what remains (`daily_left`):
these records are what raises the round limit of the PR. The same figures go in a ledger
`event` `delegation_grant` with the `delegation` (`rounds`), its author and the id of the
command's comment, and, before both, a `grant` event in the
[turn journal](#turn-journal), which counts the grants of the day across every PR: the daily cap
is checked again and the event written in one step, so `daily` is the count with this grant and
never passes the cap; `granted`, `cap` and `left` count the rounds of the delegation only. A
round a trusted user grants with the same command on a `round_limit` escalation to the operator
(#553) has the class `round_limit`, `operator: true`, the `head` it was granted on and the rounds
granted this way to the PR with this one (`granted`), with no daily figures: it counts against no
cap of the delegation. Until #964 one from the coordinator's identity also carried `role:
coordinator`, its cap per PR (`cap`, 1) and what remains (`left`). Its ledger `event` `delegation_grant` has the
`delegation` `operator_rounds` and the same figures, and its `grant` event in the turn journal,
written first, the same delegation. An extension of the budget envelope granted with `/devloop grant-budget`
(#411) carries the analysis of the causes in `reason`, the `story`, the `extension` (`percent`,
and the `turns`, `role_turns`, `phase_turns` and `wall_seconds` it adds) and the same daily
figures; its ledger `event` `delegation_grant` has the `delegation` `budget`, and its `grant`
event in the turn journal, written first, also records the story, the extension and the text of
the command (`reason`), which from then on are part of the envelope of the story. Here the
ledger event comes before the `supervision` record, which spends the command: a dispatcher
stopped after the journal and before the record, or whose write failed there, finds, for the
story of any `budget_grantable` escalation of the thread, the `grant` of the item in the
journal that no `supervision` record of the thread carries. It completes that grant before any
other command, the latest one included, rebuilding the command from the journal (comment,
author, text): the ledger event only if absent and the record `granted`, without checking nor
extending the story again. The labels change and the step resumes only on an item still in
`agent:needs-supervisor` whose latest escalation is that `budget_grantable` one: an issue that a
merged devloop PR resolved meanwhile gets the records and then a `merged_issue` escalation,
without running its step, and an issue blocked by an open issue waits, with nothing written.
Anywhere else, for instance on an item that the `failure` escalation of a `GitHubError` while
the records were written handed to the operator, or behind a later escalation, only the records
are written, with `trace_only: true`, and the item stays where it is: such a record does not end
the operator's block. An extension the coordinator's identity granted before #964 (#595) has the
same record and ledger `event`, with `role: coordinator`. A temporary capacity limit
set with `/devloop capacity` (#412,
[Temporary capacity limits](guide.md#temporary-capacity-limits)) has its record on
`[report] issue`, with no class: the analysis of the causes in `reason`, the key (`setting`), the
`value`, the `configured` value, the `cap` of the key, the duration in `minutes`, its end
(`until`, counted from when the command was written) and the figures of the day (`daily`,
`daily_cap`, `daily_left`). The latest `granted` record of a key, until its `until`, is the limit
the dispatcher plans with; the same figures go in a ledger `event` `delegation_grant` with the
`delegation` `capacity`, after a `grant` event in the turn journal. With the delegation off the
command gets a `refused` record all the same, which spends it. The records of the coordinator's
identity, written before #964 (#595, #611), carry `role: coordinator`: their limits are no
longer in force; the others only with `[delegations] capacity` on. The latest grant of a key
replaces the earlier ones whatever its switch or role, so one not in force restores none of
them. A
[delegated merge](guide.md#delegated-merge) (#486, `/devloop merge <sha> <reason>`) has its
record on the PR, under the title "Merge delegated to the supervisor" ("Merge delegato al
supervisore" in Italian, the project's [language](reference.md#language-of-the-texts) choosing,
#633), once the merge ran: outcome
`merged`, with the `head`, the `opinion` of the advisory review, the delegated merges of the UTC
day with this one (`daily`), the cap of the day (`daily_cap`, extensions included) and what
remains (`daily_left`), after a `delegated_merge` event in the turn journal; a refusal is
`refused`, with why. An extension of their cap (`/devloop merge-budget <N> <until> <reason>`,
#941) has its record on `[report] issue`: `granted` with `N` in `value`, the UTC `day` and the
time (`since`, `YYYY-MM-DDTHH:MM:SSZ`) of the command, its expiry (`until`,
`YYYY-MM-DDTHH:MMZ`, or `YYYY-MM-DDTHH:MM:SSZ` when its seconds are not zero) and the `cap` with it, or `refused`; a `granted` record raises the cap from
`since` until `until`, when `until` is at most 7 days after `since`, and the cap with every
extension never goes beyond 3 times the default. A `granted` record written before #941, with no
`until`, counted only on its `day`. The same figures go in a ledger `event` `delegation_grant`
with the `delegation` `merge_budget`. A `/devloop merge` of the coordinator's identity (#529,
[The reserved merge of the coordinator](guide.md#the-reserved-merge-of-the-coordinator)) had,
until #964, the same records with `role: coordinator`, its own daily figures, a
`coordinator_merge` event in the turn journal and, when needed, the operator's `/devloop
approve` (`approval`) or the conclave decision (`conclave`); devloop writes none of them any
more. The record is
written before the labels change, so a
lost label change never runs a retry twice. A command that does not apply (#321) gets the same
record, `refused`, with the reason and how to resume in the comment: it spends the command, which
is answered once. The applied retries counted against the limit are those of both records, the
supervisor's and the operator's. A `/devloop retry`, `grant-round`, `decide` or
`accept-defaults` written after an escalation to the operator whose labels were changed by hand
before the tick (#915, [Commands on escalations to the operator](guide.md#commands-on-escalations-to-the-operator))
gets the same records: the snapshot plans it as the item's only `supervise` action, which applies
it on the same checks or answers it `refused`, the item keeping the labels set by hand. On an
escalation already closed (a `supervision` record `applied`, `accepted`, `decided` or `granted`,
or a `review`, `fix` or `sync` record, after it, or a `ci_infrastructure` escalation whose record
has `resumed`) the earliest such command not spent yet is answered `refused`. On that tick an
issue's `merged_issue` or `prerequisite_dropped` is not planned besides the command: a command
that runs the issue's step plans its own `prerequisite_dropped` instead.

**Escalation.** The `notice` marker of an escalation to the operator records, as one to the
supervisor does, the step that failed, the key of its input and, for a PR, the label a retry
resumes from, when the step is one a retry runs again (#321; `RETRY_STEPS`: `preflight`,
`implement`, `review`, `apply_review` since #1082, resuming from `agent:review`, `fix` and
`sync`). A supervisor's escalation handed to
the operator (`supervisor_escalated`, `supervisor_refused`) keeps them only for `tool_failure`,
`sync_failed`, `push_failed` (#645), `prerequisite` (#672), `ci_infrastructure` (#879) and `budget_grantable` (#411), whose step the operator may retry as on a `budget`
escalation: the key of a `preflight_default` or `merged_issue` escalation only routes it.
A `ci_infrastructure` escalation (#879) that resumed the PR by itself, because the CI of the
same head ran again, has its comment edited: its record gets `resumed`, the state of that CI
(`pending`, `pass` or `fail`), which concludes it; one with `cause: ci_log_missing` (#1055)
or `cause: ci_artifact_quota` (#1146: a failed job whose only failed step GitHub refused for the
artifact storage quota, with the ids of the failed jobs of the head in `jobs`) resumes it only when the CI is pending or passed, or failed with failed jobs other than its
`jobs`, as after a re-run. A record written after it that moves the PR
on concludes it too: a dispatcher `supervision` record `applied`, `accepted`, `decided` or
`granted` (a `/devloop retry` applied, for one), or a `review`, `fix` or `sync` record. A
concluded escalation no longer resumes the PR, so a label put back later on the same head is
never taken for its own.

## Dependency cycles

When ready issues are on a cycle of [native dependencies](guide.md#dependencies-between-issues)
(#277), the `dependency_cycle` action reports it on each issue of the queue on the cycle: a
dispatcher comment ("Dependency cycle", "Ciclo di dipendenze" in Italian) ending with a `cycle` marker that lists the issues of
the cycle (`#N`, sorted). The action reads the dependencies again first and writes nothing if
the cycle is gone. A `cycle` record counts only from the dispatcher's identity, and the same
cycle is reported once on each issue; another cycle on the same issue is reported again. The
record adds no label and blocks nothing by itself: the open blocks do.

## Dropped prerequisites

A trusted block whose issue was closed for a reason other than completed (`stateReason`
`NOT_PLANNED`, `DUPLICATE`, …; #671, [Dependencies between
issues](guide.md#dependencies-between-issues)) keeps blocking the ready issue: it never starts,
and a supervisor command that would run its step (a retry, or an extension of the budget
envelope) does not run. The `prerequisite_dropped` action, planned for a ready issue in neither
`agent:needs-operator` nor `agent:needs-supervisor`, and for an issue with such a command still
to apply, without taking a slot, reads the dependencies again and, if such a block is still
there, escalates the issue with an escalation comment of class `prerequisite_dropped` (critical:
`notice` marker with `critical` true and `to` `operator`, in every merge mode), which lists each
such prerequisite with its reason, removes `agent:ready` and `agent:needs-supervisor` and adds
`agent:needs-operator`. The new escalation spends the command: no `supervision` record is
written and no attempt counted. Its `notice` records no `step` nor `key`, so a `/devloop retry`
written on it is refused (`not_retryable`): the issue resumes when `agent:needs-operator` is
removed and `agent:ready` added again. A block removed or reopened since escalates nothing. A closure without a reason releases the block, as a completed one does. The orphan
prerequisites are only shown (`devloop status`, `devloop watch`): no record, no label. An
implementation that waits for [prerequisite blocks](#prerequisite-blocks) escalates the same way,
and loses `agent:working` too.

## Prerequisite blocks

When a failed readiness check names only missing prerequisites, each with the number of its
issue, or an implementer stops naming one (#672, [Missing
prerequisites](guide.md#missing-prerequisites)), the dispatcher adds them as native "blocked by"
of the issue (`Tracker.add_blocked_by`), in place of `agent:needs-operator` or of the `blocked`
escalation. First it writes a dispatcher comment ("Prerequisite added as \"blocked by\"",
"Prerequisito aggiunto come \"blocked by\"" in Italian) ending with a `prerequisite` marker:
`step` (`preflight` or `implement`) and `added`, the numbers of the issues it adds, at least
one; then the blocks. A prerequisite already among the "blocked by" of the issue stops the
dispatcher only when that block counts (#719): one that does not, of a login whose blocks are
ignored, goes in `replaced`, present only when not empty, a subset of `added` (records written
before #719 lack it), and when GitHub refuses to add it again with a 422 that says it is already there
(`GitHubDuplicate`; any other failure, a 422 for another cause included, propagates, and nothing
is removed) the dispatcher removes it
(`Tracker.remove_blocked_by`) and adds it again, so that the latest addition is its own. A block whose latest addition is the dispatcher's counts as trusted only
while a `prerequisite` record of the dispatcher on the blocked issue names it: without the
record it is ignored like any untrusted block. The records count the blocks against the caps of
the code: at most 3 of the dispatcher's blocks open together on one issue, at most 5 added in
all, those added again included; a record whose blocks were lost still counts. The record is a
devloop record: it leaves the readiness hash and the block's attribution as they are.

The record of the readiness check lists the issues added in `prerequisites`, never with
`blocked` nor `ready`, and its `class` is `prerequisite`; each gap records `prerequisite`, the
prerequisite in words, and `blocked_by`, the number of its issue or `0` (records written before
#672 lack both, and are read as naming none). Such a failed outcome does not hold once the issue
is checked again: the issue is not checked while a block is open, and when they are all closed
the check runs again. The record of an implementation is the wait: an issue in `agent:working`
whose latest `prerequisite` record of the dispatcher has no `basebroken` record of the dispatcher
after it, nor a `notice` other than one of the readiness check that restarts the implementation
(as for a wait for the base), waits, as one whose tests failed on the base too
([Base broken records](#base-broken-records)), until its blocks are closed, then starts again;
an escalation of that check keeps `agent:working` and the wait, and its retry or its decided gaps
resume it. A later `prerequisite` record ends a wait for the base in the same way.

Without the number of an issue, the escalation is of class `prerequisite`, non-critical: a
`notice` with `to` `supervisor`, the `step` and the `key` of its input in `"auto"`, or in `"off"`
and `"strict"` with `[merge] supervisor_escalations` (#917), under the conditions of the
routing of [Escalations to the supervisor](guide.md#escalations-to-the-supervisor), and the
supervisor's `/devloop retry` waits for the blocks it adds. Its key does not bind the `base`
(`UNBOUND_CLASSES` in `devloop/supervision.py`), since the merge of the prerequisite advances it.

## Authorization by the coordinator

Removed with the coordinator role (#962,
[Authorization by the coordinator](guide.md#authorization-by-the-coordinator)). The `authorize`
action, which recorded the coordinator's `/devloop authorize [priority:<p>]` (#607) with a
dispatcher comment ending with an `authorize` marker ("Work authorized by the coordinator", or
"`/devloop authorize` refused"; in Italian "Lavoro autorizzato dal coordinatore",
"`/devloop authorize` rifiutato"), and the label `agent:needs-coordinator` are gone: the
dispatcher no longer plans the action, reads the command or writes the record, and `authorize`
is no longer a kind of devloop record. A record already on an issue authorizes nothing; after a
readiness check that blocked the issue it counts as any other text devloop may have published,
and leaves the block to the operator ([readiness check records](#readiness-check-records)).

On an issue the supervisor opened (#943) its `agent:ready` admits the issue only with a readiness
check and with a comment of its identity written after the latest change of the title and the
body (`authorization.changed_since`; GitHub's times have one-second granularity: a change in the
same second counts as after), neither a record nor a `/devloop` command: its reason. The start of
the implementation counts it, as a `supervisor_authorization` event of the
[journal of the turns](#turn-journal), within its daily cap. A restart after a `basebroken`
record (#459) whose reason no longer holds is the `unauthorized` action, with no slot and no
readiness check, which only removes `agent:working`. The refusal past the cap is a comment of
the dispatcher with no marker ("Authorization of the supervisor refused", in Italian
"Autorizzazione del supervisore rifiutata").

## Agent choice records

Since P12-2 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#38-il-piano) the choice of
the implementer of one issue is the dispatcher's `agent-choice` record on the issue, the only data
the takeover reads for it ([The command `/devloop agent implementer`](reference.md#the-command-devloop-agent-implementer)).
The dispatcher writes one for each request it answers, oldest first, each in a comment
("Implementer of this issue: `<key>`", "Implementer of this issue: the default" or "Choice of
the implementer refused"; in Italian "Implementer di questa issue: …", "Scelta dell'implementer
rifiutata") that ends with an `agent-choice` marker:

| Field | Value |
|---|---|
| `role` | `implementer` |
| `key` | the key chosen (`codex-implementer`), `''` for the default; `''` in a refusal |
| `scope` | `issue`: the choice holds for this issue only (clarification 2 of the operator) |
| `issue` | the number of the issue |
| `by`, `at` | who made the request, and when: the time of the command or of the label event |
| `reason` | the reason of the command (the rest of its first line and the lines below, at most 2000 characters), `''` for a label |
| `source` | `command` for `/devloop agent implementer`, `label` for an `impl:<kind>` label |
| `comment` | with `source` `command`: the id of the comment of the command |
| `label`, `event` | with `source` `label`: the label and its event, `labeled` (a request for its agent) or `unlabeled` (the label of the choice in effect removed: the default) |
| `migrated` | optional, `true`: a label of before P12-2, which the issue had before the second the dispatcher first answered the choices, before any record |
| `outcome` | `chosen`, or `refused` (the record in effect does not change) |
| `refusal` | why a request is refused, in the project's language; `''` when chosen |

The record in effect is the latest `chosen` one; the `impl:` labels of the issue are its
projection (the label of its key, or none). A command is answered once, by the id of its comment;
a label event once, by its label, event, time and author, and only from the time of the latest
record on. Before the first record, the `impl:` labels the issue had before the second the
dispatcher first answered the choices (a time kept in `<state_dir>/agent-choice-start.json`),
each with its latest `labeled` event, are requests (the migration of the labels of before), and
so is every label event of that second or later, replayed in its order: GitHub's time, to the
second, does not tell whether it came before that first answer. The requests are answered in the order of the issue's timeline, comments
and label events together, which also orders a command and a label event of the same second. An
event of whoever may
not choose (anyone but the trusted users and the supervisor where its labels count) is never a
request. An `agent-choice` record counts only from the dispatcher's identity.

Since P12-3 (#784) the choice of the reviewers of one issue or one PR is an `agent-choice` record
with `role` `reviewers`, on that issue or PR, the only data the selection reads for it besides
the PR marker's `reviewer_choice` ([The command `/devloop agent reviewers`](reference.md#the-command-devloop-agent-reviewers)).
Its comment is titled "Reviewers of this issue: …", "Reviewers of this PR: …", "… the default",
"… a set pending" or "Choice of the reviewers refused" (in Italian "Reviewer di questa issue: …",
"Reviewer di questa PR: …", "Scelta dei reviewer rifiutata"):

| Field | Value |
|---|---|
| `role` | `reviewers` |
| `keys` | the whole set, in the order of the pool: chosen (`[]` for the default), or pending; `[]` in a refusal |
| `scope` | `issue`: the choice holds for this issue or PR only (clarification 2 of the operator) |
| `target`, `number` | `issue` or `pr`, and its number |
| `by`, `at` | who made the request, and when: the time of the command or of the label event |
| `reason` | the reason of the command, at most 2000 characters, `''` for a label |
| `source` | `command` for `/devloop agent reviewers`, `label` for a `rev:<kind>` label |
| `comment` | with `source` `command`: the id of the comment of the command |
| `label`, `event` | with `source` `label`: the label and its event, `labeled` (adds its reviewer) or `unlabeled` (removes it) |
| `outcome` | `chosen`; `pending` (only for a label: the set is not enough for the level yet, and the record in effect does not change); or `refused` (the record in effect does not change) |
| `refusal` | why a request is refused, in the project's language; `''` otherwise |
| `missing` | with `pending`: what the set lacks for the level, in the project's language; `''` otherwise |

The record in effect is the latest `chosen` one; on a PR without one, the set of the marker's
`reviewer_choice`. The set pending is that of the latest `pending` record, until a `chosen`
record or a command, even refused, closes it; a refused label leaves it. A label event changes
the set pending if there is one, else the set in effect. The `rev:` labels are the projection of
the set pending while there is one, else of the set in effect. A command is answered once, by
the id of its comment; a label event once, by its label, event, time and author, and only from
the time of the latest record on. The requests are answered in the order of the timeline of the
issue or the PR, comments and label events together, which also orders a command and a label
event of the same second. On an issue the trusted users and the supervisor where its
labels count may choose; on a PR only the trusted users. There are no `rev:` labels of before:
no migration.

Since P12-6 (D9 (b)) the change of the implementer of an open PR is an `agent-choice` record with
`role` `implementer` and `target` `pr`, on that PR, the record of the change
([The implementer of an open PR](reference.md#the-implementer-of-an-open-pr)). Its comment is
titled "Implementer of this PR: `<key>`" or "Change of the implementer of this PR refused" (in
Italian "Implementer di questa PR: …", "Cambio dell'implementer di questa PR rifiutato"):

| Field | Value |
|---|---|
| `role`, `target` | `implementer`, `pr` |
| `number` | the number of the PR |
| `key` | the implementer after the change (`codex-implementer`); with `default`, that of the PR marker; `''` in a refusal |
| `replaced`, `replaced_profile` | the implementer the change replaces, and its profile, as the [PR marker](#pr-marker) and the fix records keep theirs: as it writes now, or, for a key no longer configured, the latest profile a record of the PR keeps of that same implementer (the marker, when it is the marker's; a fix or a sync written while it was in effect; a change that replaced it); `null` when none is known, never the profile of another implementer. `''` and `null` in a refusal |
| `default` | `true` for `/devloop agent implementer default` |
| `scope` | `issue`: the change holds for this PR only (clarification 2 of the operator) |
| `by`, `at` | who wrote the command, and when |
| `comment` | the id of the comment of the command |
| `reason` | the reason of the command, at most 2000 characters |
| `source` | `command`: there are no `impl:` labels on a PR |
| `outcome` | `chosen`, or `refused` (the implementer in effect does not change) |
| `refusal` | why the command is refused, in the project's language; `''` when chosen |
| `note` | with `chosen`, why the next round of the PR would have no reviewer with the new implementer among the authors, in the project's language; `''` otherwise |

The implementer in effect is the `key` of the latest `chosen` record, or else that of the PR
marker. The profiles of every implementer of the PR stay: the initial one in the marker, those
of each fix and of each sync in their records, and that of each implementer replaced in the
record of its change; no record removes one. Each is an author of the PR, compared with every
reviewer at every level; a `chosen` record with `replaced_profile` `null` leaves the independence
of the reviewers unverifiable. A command is answered once, by the id of its comment, in the order
of the PR's timeline, among the choices of the reviewers of the PR: each is checked with what the
choices before it left; a command older than the latest record is refused. Only the commands of the
trusted users are answered; any other is ignored and only logged.

## Agent default records

Since P12-5 of [ADR 0012](../adr/0012-scelta-degli-agent-per-ruolo.md#34-il-default-a-runtime-d5-d6-d7)
a `/devloop agent implementer|reviewers` command on the issue of the
[daily summary](guide.md#daily-summary) (`[report] issue`) chooses the runtime default of the
whole project ([The runtime default of the project](reference.md#the-runtime-default-of-the-project)).
The dispatcher answers each command of a trusted user once, oldest first, and says when a runtime
default lapses, in a comment on that issue ("Implementer of the whole project: `<key>`",
"Reviewers of the whole project: …", "… the configured default", "Runtime default refused",
"Runtime default lapsed"; in Italian "Implementer di tutto il progetto: …", "Reviewer di tutto
il progetto: …", "Default a runtime rifiutato", "Default a runtime decaduto") that ends with an
`agent-default` marker:

| Field | Value |
|---|---|
| `role` | `implementer` or `reviewers`; in a refusal, the role the command named |
| `keys` | the runtime default chosen (one key for the implementer; the reviewers in the order of the pool), `[]` for the configured default and in a refusal; with `lapsed`, the runtime default that lapsed |
| `scope` | `project`: the runtime default holds for the whole project (clarification 2 of the operator) |
| `by`, `at` | who wrote the command, and when; with `lapsed`, those of the command that chose the runtime default |
| `comment` | the id of the comment of the command; with `lapsed`, of the command that chose it |
| `reason` | the reason of the command (at most 2000 characters); `''` with `lapsed` |
| `outcome` | `chosen`, `refused` (the runtime default does not change) or `lapsed` |
| `refusal` | why a command is refused, in the project's language; `''` otherwise |
| `cause` | only with `lapsed`: `default_changed`, `areas_changed` or `not_admitted` |

The record is the answer; the runtime default in force is the state in
`<state_dir>/agent-defaults.json`, which the dispatcher reads at each tick. A command is
answered once, by the id of its comment; a command older than the latest one that changed the
runtime default of its role is refused. Only the commands of the trusted users are answered;
any other is ignored and only logged. An `agent-default` record counts only from the
dispatcher's identity. A command on that issue is never a choice of the issue itself: no
`agent-choice` record is written there.

## Base broken records

When every failed test of an implementation or of a fix fails on the base commit of its branch
too ([Tests red on the base too](guide.md#tests-red-on-the-base-too), #459), the dispatcher writes
a comment ("Tests red on the base too", "Test rossi anche sulla base" in Italian) on the issue (implement) or on the PR (fix), ending
with a `basebroken` marker: `step` (`implement` or `fix`), `base` (the base commit, the merge
base of the branch with `origin/main`), `head` (the commit the step started from: the PR's head
for a fix), `count` (the failed tests) and `cases` (their identities, at most 30). A record
counts only from the dispatcher's identity, and only the latest one, while no notice of the
dispatcher follows it (an escalation, a block) other than one of the readiness check that
restarts the implementation: an escalation with `step` `preflight` or of class
`operator_decision` or `preflight_default`, or a handoff to the operator
(`supervisor_escalated`, `supervisor_refused`, `retry_limit`) of such an escalation to the
supervisor. Those keep `agent:working` and the wait, and their block holds the restart:

- an issue in `agent:working` without a PR whose latest record is of `implement` is not `stale`:
  it waits while `origin/main` is at `base`, then starts again as an implementation, unless
  `agent:needs-operator`, `agent:needs-supervisor` or a label of `blocked_labels` holds it; with
  `preflight`, through the readiness check of its current request, as a ready issue;
- a PR whose latest record is of `fix` on its current head runs no fix while `origin/main` is at
  `base`. A base that cannot be read keeps the wait.

When those failed tests pass in the CI of the base commit (all its checks concluded with
`success`; a `skipped` or `neutral` one does not count, #497), the dispatcher writes no
`basebroken` record: it escalates to the operator with class `host_tests` (critical), whose
`notice` marker adds `host_tests`: `step`, `base`, `ci` (the link to the checks of the base
commit), `count` and `cases`, as above. Nothing waits for `main`. While a `basebroken` record
holds, the dispatcher reads the CI of its `base` again at each tick: once green, the issue or the
PR escalates `host_tests` the same way, with the `count` and the `cases` of the record (the issue
unless one of the blocks above holds it).

Before writing the `basebroken` record or escalating `host_tests`, the dispatcher waits 5
seconds and runs once again only those failed tests, on the branch as it is, one module at a
time, each with its own time limit (#598). When they pass it writes neither a `basebroken`
record nor a `notice`: a `verification` record with `retried`, the tests, which its comment
calls unstable, follows the failed one, and the step goes on as after passing tests, that record
bound to its commit. When they fail, the record has `outcome` `fail` and the step escalates
`host_tests` or writes the `basebroken` record; the `host_tests` after a wait therefore follows a
failed retry too.

The alert of a [red CI on `main`](guide.md#red-ci-on-main) is a dispatcher comment on
`[run].alert_issue` without a record; with the outbox its publication covers `main_red:<sha>`, so
that an uncertain outcome is reconciled and not published twice.

## Daily summary

The [daily summary](guide.md#daily-summary) (#256) reads only records bound to identities: the
`ledger`, `merged` and `notice` (escalation) records the dispatcher signed, its
[`supervision`](#supervision-trace) records of `grant-round`, `grant-budget` and `capacity`
(#466: the grants of the supervisor of the day, with the caps left their figures record: `left`
of `cap` for the rounds of the PR, `daily_left` of `daily_cap` for the day) and of `merge` and
`merge-budget` (#486: the delegated merges, with `daily` of `daily_cap`, and the extensions of
their cap, with author, reason, `value`, `day` or `until`, and `cap`), the `review` records
of a configured reviewer written with its identity (a CI round with the dispatcher's), the `pin`
records the dispatcher signed (#453: the alert on `[run].alert_issue` of an auto-pin that did not
move `current`, with `sha`, `ref`, `at` and the `reason` the alert shows, never a path of the
host), the `conclave` records the dispatcher signed whose `substitute` is `voted` (#605: the
substitute votes of the operator since #945, on the day of their `at`, with the member
replaced, `by`, "operator, in person" with `role` `operator`, or the kind and model of the
vote's profile for a vote of the coordinator recorded before #965, and the `verdict`), and the `pr` marker of a PR opened by the implementer it names. It reads the comments of the repository,
not the native reviews: a round whose reviews are native reviews is counted from its
[round register](#round-register), once a review turn of it succeeded or its CI was recorded. The
records of a [fix register](#fix-register) are read one by one, and open no round. The
permissions denied per model (#479) are the `turn` records of the day with `denied_permission`,
counted by their `model`; a turn recorded before the field is not counted. On `[report] issue` it writes two kinds of
`report` record, both with the day (`YYYY-MM-DD`, UTC):

- `today`, at the end of the issue body: the day the body shows. It counts only when the
  dispatcher wrote the body last (its last editor, or its author if never edited): a body
  edited by anyone else shows no day, and no closed day is archived from it;
- `archive`, at the end of a dispatcher comment: the summary of a closed day. Only the first
  archive of each day that the dispatcher wrote counts; another identity's comment with the same
  marker is ignored. A publication edits the archive of a day instead of writing another, so a
  second run, or a run repeated after a failure, leaves one comment per day. `open` is `true`
  when a turn of the day was still open at the time: every publication then reconciles that
  archive with the records, until it is written with `open` `false`.

## Structured review

The reviewer returns JSON validated against [`devloop/schemas/review.json`](../../devloop/schemas/review.json):
`verdict` (`approve`, `request_changes`, `needs_operator`), blocking and non-blocking findings with
file, line, a suggested fix and `security`, the status of every earlier blocking finding
(`resolved`, `unresolved`, `withdrawn`), and since #1112 `merge_reserved` (a boolean) and
`merge_reserved_reason` (a string, defaulted to `false` and `""` for legacy outputs via
`schema.DEFAULTS`). `merge_reserved` separates **technical approval of the diff**
(`verdict: "approve"`) from **merge authorization**: a quorum reviewer that technically approves
a diff whose merge an authorized source reserves to the operator keeps `verdict: "approve"`
(still counting for the quorum and promoting to `agent:ready-to-merge`) and sets
`merge_reserved: true` with the cited source in `merge_reserved_reason` (redacted as other free
texts). Unlike `trust_policy` (#461), a later technical approval after a base realignment does
not clear `merge_reserved` (`review.merge_reserved_parts`); a `findings_only` review's
`merge_reserved` is ignored. A merge held until a condition is met, such as a new test on the
head, is a hold and not a reservation (#1185): the prompt asks for `merge_reserved: false` for
it, since it follows `/devloop release` on the exact head ([Holding a merge](guide.md#holding-a-merge)),
and for `merge_reserved: true` when the source is ambiguous. `security` (#405, ADR 0005, D5) is required: `true` on a
finding that concerns security, `false` otherwise, and the review prompt says what counts and to
choose `true` when in doubt. It is the reviewer's declaration, never the supervisor's. An open
blocking finding whose `security` is not `false`, a finding of a review written before the field
included, keeps a PR at the round limit with the operator: the supervisor may not
[grant it a round](guide.md#granting-a-review-round). The findings devloop writes itself, of a CI
failure and of the acceptance map, carry `security: false`; the published review marks a
security finding with *(security)* (*(sicurezza)* in Italian).

**Visual comparison skipped** (#1062). When the
[visual comparison](reference.md#visual-comparison-of-the-reviewers) of the head could not be
given to the reviewers, for every view or for some of them, devloop adds to the non-blocking
findings of each review of that action one of its own, `Visual comparison skipped`
(`Confronto visivo saltato` in Italian), with `file` empty, `line` 0, `security: false` and the
reason in `detail`; so it does to the review of a reviewer whose CLI failed with the images
attached, and that ran again without them. It is a note: it opens no finding, sends nothing to the fix and changes no
verdict. A structural visual difference the reviewer reports is a finding of the reviewer, blocking
as any other, and follows the same cycle in the next rounds.

**Evidence** (#481). A blocking finding also carries `evidence`, required by the schema of the
blocking findings only: what shows the defect, so that the implementer can verify it. That is
the scenario the reviewer reproduced (a test that fails, a command with its output, a concrete
input and the behaviour observed) or, for a defect that cannot be run, the precise reference to
the code and to the rule it violates (the issue, an ADR, a document) with the quotation. devloop
records a blocking finding whose `evidence` is empty, or only blanks, among the non-blocking
findings of the review, with `without_evidence: true`, and the `note` of the record names it: it
opens no finding and does not send the PR to the fix. A finding with `security: true` stays
blocking without evidence too: in doubt, the rule fails closed. The published review shows the
evidence of each finding (*Evidence:*, *Evidenza:* in Italian) and marks a demoted one
*(blocking without evidence: recorded as non-blocking)*; the fix prompt and the previous rounds of the next review show
it as `Evidence:`. The previous rounds, which the review and the advisory review read, also list
each review's assessments of the earlier findings and its findings demoted for lack of evidence
("Blocking findings without evidence"); the fix prompt shows, under each open finding, the
latest assessment of its owner (`Latest assessment by its owner`), with the new evidence that
answers a dispute. The findings devloop writes itself, of a CI failure and of the acceptance
map, stay blocking as before.

**The rules of a group** (#1076). The review prompt has an item for each group of
[conditional instructions](reference.md#conditional-instructions) active on the PR, and the
reviewer starts the title of each finding of that item with `Group <name>:`. A blocking one
stays blocking only when it names its `file` and a `line` greater than 0, and its `evidence`
cites the rule as `Citation: <document> "<text>"`, the text found literally in a rule that the
document, one the fragments of the group name, marks as
[verifiable](reference.md#verifiable-rules) on the base branch. devloop records any other among the non-blocking findings, with
`ungrounded_rule: true`, the `note` of the record names it, and the published review marks it
*(blocking without a verifiable rule of the group cited: recorded as non-blocking)*: it opens no
finding and does not send the PR to the fix. So is a finding of the item with `security: true`,
unlike one without evidence: a defect of security goes under the other items. devloop then
enforces consistency:

- `approve` with a blocking finding, or with one of the reviewer's own earlier findings
  unresolved, becomes `request_changes` (another owner's open finding does not change it: the
  dispatcher checks it before promoting);
- `request_changes` whose only blocking findings were demoted for lack of evidence (#481), or
  of a verifiable rule of a group cited (#1076), with
  none of the reviewer's own earlier findings left unresolved, becomes `unproven` (another
  owner's open finding does not keep the request for changes: the dispatcher checks it before
  promoting). `unproven` is a neutral verdict that devloop writes, never the reviewer: it does
  not send the PR to the fix, and it is no approval. The quorum counts only explicit
  approvals, so a round with an `unproven`, and no `needs_operator` or `request_changes`, is
  not approved: the PR stays in `agent:review` and the next tick plans a new review of the same
  head, a new round within the round limit (at the limit, the usual `round_limit`). Nor does it
  clear a `trust_policy` of its reviewer (#461), which needs an `approve`. Its native review is
  a `COMMENT`;
- `request_changes` with nothing else to fix becomes `needs_operator`;
- an earlier finding the reviewer does not assess stays open;
- `operator_reason` (#434) says why a reviewer asks for the operator: `trust_policy` or
  `decision`, `none` with the other verdicts. The record keeps it only with `needs_operator`, as
  `decision` when the reviewer gave none or `none`; a record without the field, written before
  #434, is a `decision`. A `trust_policy` with another verdict becomes `needs_operator`. The
  schema keeps the field required for the CLIs, but the runner fills it in (`none`) before
  checking an output that lacks it: such a review is a `decision`, not a failure of the tool. No
  `enum` of an output schema holds an empty string (#441): Gemini rejects the schema, and agy
  with it every turn that uses it.

**What devloop does with the verdict** (#434). Only a `needs_operator` for a `decision` stops the
loop: escalation `reviewer_decision`, the round suspended with a conclave. The escalation says
how to resume (#899): a `/devloop fix` when the decision needs a change of the code, a
`/devloop rereview` when it needs none, then `agent:review`; the same verdict applied again on
the same head, without a request for a new review, escalates `reviewer_decision` again and says
that the `/devloop rereview` is missing ([Resuming after a `needs_operator`
verdict](guide.md#resuming-after-a-needs_operator-verdict-without-code-changes)). A `needs_operator`
for the `trust_policy` acts as `request_changes` while blocking findings of its reviewer stay
open (opened in the review, or of its earlier rounds and not resolved), and otherwise as
`approve`: a round of such verdicts and approvals is approved, and with no open finding and CI
green the PR is promoted, then handed to the operator once for the review and the merge (see
[Changes to the trust policy](guide.md#changes-to-the-trust-policy)). A round with a `decision`
is a `needs_operator` round, whatever the other verdicts; the round limit, the CI joining a round
and the quorum read the same verdicts. Once a reviewer of the PR has given `trust_policy`, the
merge is the operator's: the snapshot plans the PR as mode `off`, the operator merge notice lists
the parts each reviewer named in its latest `trust_policy`, and the merge checks it again just
before. By the operator's decision of 2026-11-19 (#461, ADR 0005, D10) the `trust_policy` of a
reviewer no longer counts when the same reviewer approves the head of the latest round, every
blocking finding its `trust_policy` records left open (opened there, or carried unresolved) was
closed by a later review of its own, not by a `finding` record of the operator or the CI, and no
record of that round, a duplicate included, is a `trust_policy`. A reviewer missing from that
round, or a CI round, keeps it; one `trust_policy` in that round keeps every earlier one.

**Trust policy** (#399). The review prompt asks for `needs_operator` when the change touches the
trust policy and needs the operator for it, at every review level, with the parts touched in
`human_reason`, and to assess it again at every round on the whole diff of the PR against its
base, not only on the latest fix; the advisory review prompt asks instead for the opinion `dubbi`
(`contrario` when a check is weakened) and a first residual risk beginning with "Policy di
fiducia toccata:". Both carry the same closed list of five points and the same examples. Since
#447 a change to the policy needs the operator only when it goes beyond or against a decision of
the operator (or no decision covers it), weakens a check that no decision authorizes, or changes
the rule itself (the "Trust policy" section of the two prompts, or `NON_CRITICAL`): the operator
decides the policy, not every change that carries it out
([ADR 0002](../adr/0002-ruoli-e-responsabilita.md)). A faithful implementation of a decision
recorded in an ADR on `main`, which the issue cites and the reviewer cites in its review (file,
section and point), gets the technical verdict, `approve` or `request_changes`, and nothing in
the merge changes for it; without the citation, or with a deviation, it is `needs_operator` as
before. Since #472 the rule itself is only the "Trust policy" section of the two prompts and the
conditions that decide when a change needs the operator: a change to `NON_CRITICAL`, to a
`/devloop` command or to a condition of the merge that a decision names explicitly follows the
first point, and a decision of the operator on the issue counts. Since #483 that decision is a
command: a comment whose first line is `/devloop approve`, followed by the text of the decision;
an approval without it decides nothing. devloop lists the commands that count: written in
person by a trusted user (no attribution header), not by the supervisor's identity nor by an
app (one of devloop's or any `[bot]` login), after the latest change of the issue's title or
body (`lastEditedAt` and the `renamed` events) and before the first `labeled` event of
`agent:working` after it, each written (`created_at`) after the change and last changed
(`updated_at`) before the takeover, a bound in the same second excluded, a comment without both
times excluded too; a reviewer gets none when no such takeover follows the latest change. The
history of the issue is read in full, 100 events a page (`GitHub.issue_history`, whose
`complete` is True only when its last page says there is no other): a read that stops before
then admits no command. The prompts give each of them, as every comment of a trusted user, with
its permalink (`html_url`, read as `url`, #506), only when GitHub's read gives one of the form
`https://…#issuecomment-<id>`; the permalink enters neither the hash nor any record. Those
commands, by author, `created_at` and text, enter the hash of the
request, so a readiness check that relied on one is not reused once a change of the text, even
undone, drops it, nor once the command is rewritten. A `/devloop approve` of an app, one after
the attribution header, one not on the first line and one without a text are refused and
answered once, by the id of their comment, on an issue whose readiness check devloop reads: the
readiness check that runs next lists them in its comment, with the reason, and their ids in the
`refused` field of its `preflight` marker. When no check is planned for the issue (the command
of an app changes neither the hash of the request nor anything else), the `approve_refused`
action answers them with a dispatcher comment ending with an `approve` marker, `comments` being
the ids it answers. That answer is a devloop record that spends no `/devloop recheck` and
leaves the readiness hash and the block's attribution as they are; only the dispatcher's
identity writes it. One of an untrusted author is ignored. The prompts list what stays with the operator
whatever a decision prescribes (#483): the quorum and the choice of the reviewers, the checks
of `operator_only_paths` and `protected_paths`, the names of the labels of hold, of escalation
and of merge, `trusted_users` and the "Trust policy" section. All of it is described in [Changes to the trust policy](guide.md#changes-to-the-trust-policy). The rule
lives only in the prompts: the schema `advisory.json` does not change, `review.json` only gains
`operator_reason` (#434) for it, `preflight.json` gains `trust_policy` and
`trust_policy_reason` (#472, see [Readiness check records](#readiness-check-records)), and devloop
does not check in code whether a verdict should have been `needs_operator`. Its residual risks, accepted by the
operator, are listed in the guide: the attention of the reviewers at every round, a disguised
change, the local overlay, with a conclave the reserved perimeter its members recognise, and a
PR that changes the rule, judged with the prompts of the running installation.

Findings get stable ids (`R<round>-<n>`). The fix step answers each one (`fixed`, `disputed`,
`not_applicable`), and the next round sees those answers. The fix prompt asks the implementer
to verify the evidence of each finding first, running its scenario again or reading again the
code and the rule it cites, and to dispute (`disputed`) one whose evidence does not hold,
reporting in its `note` how it verified it, instead of changing the code; the review prompt asks
the reviewer who opened it to withdraw it (`withdrawn`) or to keep it `unresolved` with new
evidence in its `note` (#481). Since #786 the fix prompt also carries the decisions of the
operator on the issue and the comments of trusted users since the latest verdict, with the
selection of the review prompt (`operator_comments`, the reason of a `/devloop grant-round`
included; the comments of the `/devloop fix` it answers only among its requests) and, apart,
the reasons of the `/devloop grant-round` of the supervisor granted after
the latest verdict, read from the dispatcher's `supervision` records (#881, delegated
indications, never a decision of the operator; `PullRequest.round_grants`). A fix asked
with `/devloop fix` also gets the requests of the fixes asked with it that already ran since the
latest verdict (since the first fix, before any review), each with the answer of the implementer,
the `summary` its `fix` marker records with the requests since #874, marked as already handled:
their comments are not repeated among the comments of trusted users (#874). Since #876 the
review prompt shows that answer too, beside each request of a `/devloop fix` among the previous
rounds (`format_previous_rounds`), and gets, apart from the comments of trusted users, the notes
of the supervisor's identity written after the previous verdict (`context.supervisor_notes`,
`PullRequest.supervisor_notes`; delegated indications, never a decision of the operator): its
`/devloop` commands and the texts with a devloop record stay out. A decision of
the operator on the scope prevails over a finding that contradicts it, which the fix disputes
citing the decision instead of choosing in silence
([Where to write the indications for the implementer](guide.md#where-to-write-the-indications-for-the-implementer)).
Who closes a finding does not change. The review is published in readable
form, with the full record in a hidden base64 marker for the next tick: as the body of a native
GitHub review for an agent with an app of its own, as a comment for any other agent (see
[Where a review is published](#where-a-review-is-published)).

### Where a review is published

Since #325 each review is **one element** of the PR's timeline:

- **An agent with its own GitHub App** submits one native review on the reviewed commit, with
  its app: `APPROVE` or `REQUEST_CHANGES` mirrors the verdict for GitHub and branch protection,
  and its body is the whole review, header, readable text and `review` marker. For
  `needs_operator` the event mirrors the reviewer's technical outcome (#418): `REQUEST_CHANGES`
  while blocking findings of its own stay open (opened in this review, or of its earlier rounds
  and not resolved), otherwise `APPROVE`, never `COMMENT`. A `COMMENT` does not withdraw the
  same reviewer's earlier `REQUEST_CHANGES`, which would block the merge after the operator's
  decision. The body states the verdict and the event, and devloop still keeps the PR in
  `agent:needs-operator` for a decision, or goes on with the fix or the operator merge for the
  trust policy (#434): it reads the verdict from the record, never from the event. The
  neutral `unproven` (#481) is a `COMMENT`: it neither approves nor asks for changes, and an
  earlier `REQUEST_CHANGES` of the same reviewer stays until it approves. No review
  is dismissed, neither the reviewer's own nor another reviewer's. That native review is the record devloop reads, and no review comment is
  written. Its submission is required: a failure is tried again, up to three attempts in all,
  after a pause of 5 seconds and then 10. Before each new attempt the dispatcher reads the PR's
  reviews again, and a review with the same body already published by that app (an answer lost
  after GitHub accepted it) ends the retries. After the third failure the step escalates like
  any failed write (`failure`); the verdicts of other reviewers already published stay recorded.
  With the [publication outbox](#publication-outbox) an uncertain outcome the outbox could not
  settle ends the retries at once, and the step escalates the same way: only the outbox may send
  that review again (#385).
- **An agent without an app** publishes with the operator's `gh` login, which may also be the
  PR's author: it keeps the review comment, as before, and submits no native review.

devloop reads the review records from the PR's conversation and, among its comments in the order
of their times, from the native reviews whose body ends with a valid `review` marker (a pending
review, not published, is left out; a native review dismissed later stays a record). A native
review placed at the same second as a comment comes before it. A native review counts only as the
record of an agent with an app of its own, written with that app, and never by the PR's
implementer (see [Records bound to identities](#records-bound-to-identities)). Any other native
review stays out of the conversation, as before.

**Advisory review** (#369). The [advisory review](guide.md#advisory-review-for-the-operator) of a
PR in `agent:needs-operator` is always a native review of type `COMMENT`, with the identity of
the agent of `advisory_reviewer` (its app, or the ambient login without one), titled "Advisory
review: does not count for the quorum" ("Review consultiva: non conta per il quorum" in Italian,
the project's [language](reference.md#language-of-the-texts) choosing, #632). The agent answers
with JSON validated against
[`devloop/schemas/advisory.json`](../../devloop/schemas/advisory.json) (prompt
`devloop/prompts/advisory.md`, which names the titles in the same language); since #481 its
`unfounded` field lists the findings of the quorum whose evidence does not hold and the fixes
that were not needed, shown in the section "Findings without evidence or fixed without need"
("Finding senza evidenza o corretti senza necessità"). Its body ends with an `advisory` marker,
never a `review` one: `head`, `reviewer`, `outcome` (`done`) and `opinion` (`ok`, `dubbi`,
`contrario`, in every language). It is
never part of the PR's conversation as the review records see it, so it is no round, no verdict
and no finding. The dispatcher's summary of it ("Advisory review for the operator", "Review
consultiva per l'operatore" in Italian) ends with
an `advisory` marker too, with the same fields, or `outcome: failed` and `opinion: null` when
the turn failed: only the dispatcher's identity writes it, and it carries no text of the agent.
A head has its advisory review once it has that summary, written last. A published native
review with an `advisory` marker of that head, written by the identity of the configured agent,
stands for its turn: a head that has it without the summary gets the summary, and the receipt,
without a new turn.

**Compatibility.** The review comments published before #325 stay records, read with the same
rules as before: a PR opened during the change, with rounds of both forms, keeps every round and
every finding, and counts them as if all its rounds were comments.

**Length.** GitHub accepts at most 65 536 characters in the body of a comment or a review. A
longer review keeps its header and its marker whole, with every finding, and only its readable
text is cut, followed by a notice (`Text truncated`, `Testo troncato` in Italian). When header, notice and marker alone exceed
the limit, nothing is published and the step escalates (`failure`): no finding is dropped and no
other comment is written in its place. The same rule applies to the review comment of an agent
without an app.

### Acceptance criteria coverage

The acceptance criteria of an issue are the items of a checkbox list (`- [ ]`, `- [x]`) or of a
numbered list (`1.`, `1)`) in the first section whose Markdown heading is "Criteri di
accettazione" or "Acceptance criteria" (any level, case-insensitive, an ending colon allowed).
The section ends at the next heading of the same or a higher level. Indented lines continue the
item above them. The first-level items of the bullet lists (`-`, `*`, `+`) of the section are
criteria too (#878), beside the checkbox and numbered ones: a list item indented more than the
first-level item above it continues that item, at any indentation and also after a blank line,
when it is a bullet or the item above is a bullet; a checkbox or numbered item under another one
stays a criterion of its own, as before. A line of text that is not indented ends the list, and
text is not a criterion. Nothing inside a fenced code block
counts, neither items nor headings: as in CommonMark, a block opened by a fence of backticks or
tildes ends only at a line with the same character repeated at least as many times and nothing
else, so a `` ``` `` example inside a ` ```` ` block stays in the block. The dispatcher reads
the issue text when it starts each turn, and gives the criteria it found to the implementer, the
fixer and the reviewer.

Implementer and fixer return `acceptance_map` in their structured output
([`implement.json`](../../devloop/schemas/implement.json), [`fix.json`](../../devloop/schemas/fix.json)):
one entry per criterion, in the order of the issue, with `criterion`, `tests` (`file` and `name`
of each test that verifies it), `status` (`covered` or `not_covered`) and `reason`. The map of the
implementer is recorded in the PR marker and shown in the PR description; each fix records the
full map again in its `fix` marker and comment. The latest map holds: that of the latest fix
that carries one, otherwise that of the PR. A sync carries no map, so the previous one still
holds after it.

Implementer and fixer also return `host_step` (#462): empty, or the short text of a step the
operator makes on the host before the code is pinned, with a reference that names a section of
`ops/host/migrate.md` or a script of `ops/host/`, never free commands (#531; the reviewer
verifies that it exists on the head and describes the step). A
non-empty one is recorded in the PR marker (`host_step`) and shown in the PR description under
"Step on the host" ("Passo sull'host" in Italian); each fix records its declaration again in its `fix` marker (`host_step`, empty
when there is none), and the latest holds, as for the map. The reviewer receives it and checks
that it is there when the PR needs it (#473: a file in the `state_dir`, a required key or table of
the project file or of the overlay, a command run as root or on the service); a missing one is a
blocking finding, a superfluous one only a non-blocking finding. When devloop merges a PR whose
latest declaration is not empty, it holds the auto-pin instead of requesting it, and alerts the
operator; a PR with such a declaration merged by someone else holds it too, once devloop sees
its merge commit on the base branch, and an alert that failed is tried again at each tick
([Step on the host](guide.md#step-on-the-host)).

In the same way they return `operator_step` (#762): empty, or the short text of the actions the
operator must do on the repository, for a change that devloop does not publish or that the
project reserves to the operator (a path of `protected_paths`, such as a workflow under
`.github/`, another file reserved to the operator, a setting of the repository on GitHub). A
non-empty one is recorded in the PR marker (`operator_step`) and shown in the PR description
under "Operator steps" ("Azioni dell'operatore" in Italian); each fix records its declaration
again in its `fix` marker (`operator_step`, empty when there is none), and the latest holds. The
notice of a change not published shows it: for `protected_paths` after the paths, for an
implementer or a fixer that stops as `blocked` after its reason. The reviewer
receives it and checks that it is there when, and only when, the issue or the change needs such
an action; a missing one is a blocking finding, a superfluous one only a non-blocking finding.
It is only for what must happen before the merge for the merge to be safe (#1064): the
installation, the activation and the real verification of the code of the PR on the host come
after the merge and are a `host_step`; the reviewer reports such a step declared in
`operator_step` as a blocking finding, proposing to move it to `host_step`.
A criterion that asks for an action of the operator is met by the declaration: its entry is
`not_covered`, with a reason that refers to it. devloop does not merge a PR whose latest
declaration is not empty until a trusted user confirms it with `/devloop operator-step done`;
a later declaration with another text needs a new confirmation
([Operator steps](guide.md#operator-steps)).

A fix that changes or withdraws either declaration says so in its comment (#875), and devloop,
after publishing the `fix` record, rewrites in the PR description only the section of that
declaration and its own `pr` marker, with the implementer's identity
(`CodeReview.edit_pr_body`, outside the publication outbox: an edit repeated gives the same
description, but its `gh`, as that of every write, keeps the locks open and runs under its own
timeout); the PR is read again first, and its marker must still hold. The section is found in
any language devloop writes, not only the project's current one. The rewritten marker
carries the declaration of the fix, or no longer carries it when the fix withdrew it, and
`host_step_from` or `operator_step_from`, `{round, head}` of that fix. With `operator_step_from`
the declaration of the opening is no longer known: the confirmations written before the first
fix record that carries `operator_step` do not count, as that fix's change of the text already
voided them; while no such record is read (deleted, or of an author not recognised), no
confirmation counts at all (fail-closed). The fix records still rule what holds; the rewrite only
keeps the description in step. A rewrite that fails is logged, and the dispatcher comments on the
PR that the description was not updated and that the record of the fix holds.

The fixer also returns `merge_risk` (#825): empty, or the three items of the section "Merge
risk" of the PR description updated, when the fix changes the risk or answers a finding on the
section. devloop does not rewrite the description: a non-empty one is shown in the comment of
the fix and recorded in its `fix` marker (`merge_risk`, absent when empty), and the reviewers of
the next rounds receive it among the previous rounds, where the latest replaces the section of
the description.

In all three fields, `host_step`, `operator_step` and `merge_risk`, a text that without spaces
and line ends is empty or made only of quotes, such as `""`, is empty (#893): devloop makes it
the empty string when the turn returns, and reads it so in the records written before; no
other word, such as `-` or `none`, counts as empty
([reference](reference.md#evidence-of-a-blocking-finding)).

The fixer also returns `title` (#880): empty, or the new title of the PR. devloop applies it
before publishing the comment of the fix, notes it there and records it in the `fix` marker
(`title`, absent when empty, equal to the current title, refused by GitHub, or with an outcome
GitHub did not confirm, which the comment then says). The description stays as it is. A `fix` without the field keeps the title.

The reviewer receives the criteria and the latest map, and must verify them: a criterion without
real coverage, or with tests that do not actually verify it, is a blocking finding. A
`not_covered` criterion with a reason is left to the reviewer's judgement. Independently of the
verdict the reviewer proposes, `normalize_review()` adds a blocking finding, owned by that
reviewer, for:

- each `not_covered` criterion with an empty `reason`;
- a missing map when the issue has recognisable criteria (a PR opened before #134, for example):
  the next fix provides it;
- a map whose number of entries differs from the number of criteria.

So an `approve` with one of them becomes `request_changes`. An issue without recognisable
criteria expects an empty map (`[]`), declared as such in the PR description, and blocks
nothing; for it a missing map counts as an empty one.

An issue that has the section, but from which no criterion is recognised (only text, for
example), does not pass in silence (#878): the readiness check adds, on its own, a
`default_available` gap that says so, with the forms the criteria take and the default "the
items of the section, one per criterion" (in the project's language). A record of devloop of
`/devloop accept-defaults` or `/devloop decide` on that gap settles it, and the next check no
longer adds it; rewriting the section as a list settles it too. A positive check reused for the
same text, recorded before the gap existed, gets the gap too: it reads as failed and blocks the
issue again with the gap, without a new check, until the gap is settled. A PR already open keeps the map
it recorded: the reviews after #878 read the criteria of its issue again, and a fix gives the map
again when they no longer match.

The same check guards an approval already recorded, which a review recorded before #134 gave
without seeing a map. Before replaying an approval of the head from `agent:review`, and on every
tick of a PR in `agent:ready-to-merge` (not at level 0, which has no review), the snapshot reads
the issue text again and applies the rules above to the latest map. If one of them would add a
finding, the approval is neither replayed nor kept: a ready PR goes back to `agent:review` with an
"Approval suspended" comment ("Approvazione sospesa" in Italian) that lists why, and the PR
gets a new review, whose
`normalize_review()` adds the finding. That review is a new round: it counts against
`max_review_rounds` like any other, and at the limit the PR goes to `agent:needs-operator`. An issue
text changed by someone outside `trusted_users` cannot be checked: the approval does not hold, and
the new review escalates as for any untrusted change.

### Findings and who closes them

Every blocking finding has an owner, the reviewer that opened it, and its identity is the triple
`round/reviewer/ID`, for example `2/codex/R2-1`. The key is recorded in the review marker; a
review whose keys name another round or another owner is not accepted, and the PR goes to
`agent:needs-operator` (#110). A CI round is
a review of the reviewer `ci`. A round of the integrity check of the diff (#820) is a review
record of the dispatcher with `source` and `reviewer` `integrity`, verdict `request_changes`,
whose blocking findings carry also their `rule` and `fingerprint`, and for a rule that counts
lines `removed`, the identities of the lines of the base the hit removes (#986,
[Integrity check of the diff](reference.md#integrity-check-of-the-diff)); it counts against
`max_review_rounds` as a CI round, and its fix does not wait for the CI of the head. The tests
the check took as renamed in place (#857) are in the field `renamed_tests` of the review records
of the round, the integrity round's or else the reviewers', and at level 0, with no review, in
the `policy` record `promoted`: one `{path, line, old, new}` per rename, `line` of the head, and
the readable comment names them. A finding stays open until one
of these closes it:

| Who | How |
|---|---|
| The reviewer that opened it | `resolved` or `withdrawn` in one of its later reviews; never for a finding of a findings-only review (#416) |
| The reviewers of the quorum, for a finding of a findings-only review | `resolved` or `withdrawn` from every reviewer the receipt of a later round requires, in that round ([Findings-only reviews](#findings-only-reviews)) |
| The reviewers of the quorum, for a finding of a reviewer left out of the round | As for a finding of a findings-only review, when the receipt of the round records a set of reviewers chosen for the PR (`choice`) without its owner, and the owner is not among its `reviewers` (ADR 0012, P12-3, D10 (a)); its owner still closes it if it reviews again |
| The dispatcher, for a `ci` finding | Automatically, when CI passes on the PR's current head (the same commit that failed after a re-run, or a later one), in `agent:review` or still in `agent:changes` before the implementer starts |
| The dispatcher, for an `integrity` finding | `resolved`, when the [integrity check](reference.md#integrity-check-of-the-diff) of a new round, or of a level-0 promotion, no longer finds its hit on the head (#820) |
| A reviewer or the supervisor, for an `integrity` finding | `withdrawn` only, with a citation the dispatcher finds literally in the issue, in a `/devloop approve` of the operator or in an ADR on the base branch: the reviewer in its assessment of the finding, the supervisor with the `/devloop finding` command below (#820) |
| The operator | The `/devloop finding` command below |

Another reviewer's assessment does not close a finding: it is recorded in its review, with a
note, and the finding stays open. When every reviewer of a round approves but a finding of an
owner outside the round (CI, or an earlier reviewer) is still open, the round is not promoted:
the PR goes to `agent:needs-operator` with a comment that lists the open findings (`open_findings`).
The exception is a PR whose open findings are all `ci` findings while the CI of the approved head
is still running, has not appeared yet within the wait of a just pushed head, or has passed while
the review ran (#334): the CI can still close them, so the approval stays recorded and the PR
waits in `agent:review`. When the CI passes, the next tick closes its findings and the approval is applied without a new review; when it
fails, the failure joins the round that approved as a `ci` finding, without a round of its own,
and voids its approval (one head, one round, #359, see [Approval and CI](#approval-and-ci)). A `ci` finding whose head CI has already concluded without
passing goes to the operator. When a reviewer
of the round asks for changes, the fix receives every open finding, whoever owns it.
Once the operator has closed them, putting the PR back into `agent:review` applies the recorded
approval again, without a new review. The round count does not change.

The closures made by CI, by the integrity check and by the operator are dispatcher comments with
a `finding` marker, read only from the dispatcher's identity: each entry records the key,
`resolved` or `withdrawn`, who closed it (`ci`, `integrity` or `operator`, with the author), the
reason and the head. A closure by `integrity` closes only an integrity finding: `resolved` by
the dispatcher, or `withdrawn` with the reviewer or the supervisor as author and the verified
`citation` (`source` `issue`, `approve` or `adr`, the `path` of the ADR, the `quote`). A
withdrawal of a reviewer without a citation the dispatcher finds is answered by a dispatcher
comment without a marker, and the finding stays open. A closure by `coordinator` (with the
author, in the comment of the `supervision` record `closed` of its command) is one of the
coordinator recorded before #965 ([Closing findings as the
coordinator](#closing-findings-as-the-coordinator)): still read, it closes any finding but an
integrity one. A closed finding stays closed. When they close every finding of a request for changes, the PR
goes back to `agent:review` and the head gets a new review. The tick that records closures
does nothing else on that PR; the next tick continues with them.

#### Findings-only reviews

With `[review_policy] findings_reviewer` ([Findings-only reviewer](reference.md#findings-only-reviewer),
#416, ADR 0005, D8, integration of 2026-11-19; off by default) a level 2 round of a PR whose
implementer signs with the implementer app has one more review, by a reviewer of the same agent
with another model, outside the pool:

- The receipt of the round's reviews names it in `findings`, apart from `reviewers`; the round
  waits for it before its verdict counts, and its record has the round's number: it is not a
  round of its own and does not count against `max_review_rounds`.
- Its record carries `role: "findings"`, and its native review is always a `COMMENT`. Its
  verdict acts only through its blocking findings (`flow_verdict`): with some, a request for
  changes, and the fix receives them with the others; without, nothing. Its approval never
  counts for the quorum, and a `needs_operator` of its own neither stops the loop nor holds the
  merge for the trust policy.
- A finding it opens is closed by the quorum: in a later round in which every reviewer the
  round's receipt requires marks it `resolved` or `withdrawn`. Its own assessment closes
  nothing. A reviewer of the quorum that keeps it `unresolved` cannot approve: its approval is
  recorded as `request_changes`, as for a finding of its own. Its entry in `previous_findings`
  carries `findings_only: true`. The operator closes it as any other.
- Its review turns carry `role: "findings"` in the [round register](#round-register) (shown as
  "Ruolo: finding-only"), and in the [PR receipt](#pr-receipt) its verdicts carry `role` and are
  shown `(finding-only)`; a finding the quorum closed names those reviewers as who closed it.

#### Closing a finding as the operator

A user in `trusted_users` comments on the PR with a line:

```text
/devloop finding 2/codex/R2-1 resolved|withdrawn <reason>
```

The line can be anywhere in the comment, and a comment can hold more than one. The dispatcher
recognises it, as it recognises `/devloop rereview`, and records the closure with the author
and the reason; from then on the finding is closed. The reason is required. The supervisor's
identity may write the same line, as the first line after the attribution header, for an
integrity finding only, with `withdrawn` and a reason that holds a citation the dispatcher
finds (#820): the closure is by `integrity`, with its citation. Any other closure is the
operator's, never the supervisor's (ADR 0013, point 1, #945): on an escalation (an
`open_findings` one included) a `/devloop finding` of the supervisor's identity whose lines are
not all withdrawals of integrity findings is refused, with a `supervision` record `refused`
(`command: finding`) that spends it and says why. A command from
anyone outside `trusted_users`, malformed, or naming a finding that does not exist is ignored
and written to the dispatcher log; one naming a finding already closed has no effect. Text
devloop publishes is never a command. devloop reads the comments of a PR only while it is in
`agent:review`, `agent:changes` or `agent:ready-to-merge`: a command written while the PR is in
`agent:needs-operator` takes effect once the label is back.

#### Closing findings as the coordinator

The coordinator's closure of the findings of an `open_findings` escalation (#606) was removed
with the role (ADR 0013, point 1 and step 5, #965): the closure is the operator's. With the
perimeter of the coordinator's commands removed too (#964), a `/devloop finding` of the
coordinator's identity on an escalation is anyone else's, ignored and logged, and closes
nothing; so does the reader above.

The records the dispatcher wrote for it before stay valid: a `supervision` record with the
outcome `closed`, whose comment carries the `finding` record of the closures, each with
`by: coordinator`, the coordinator's login as author, the reason and the head. They still spend
the command they answered and still close their findings, so that none opens again.

#### Markers written before #110

Review markers written before finding keys existed are read with the rules of their time: the
rounds and the findings still open are kept, and each finding is attributed to the reviewer
recorded in the marker of the round that opened it (`ci` for CI rounds). From the first keyed
review on, only the owner, CI or the operator closes them. These rules cover only the markers
that precede the first keyed one: a later review marker without keys, or with keys on only some
findings, closes nothing, and its own findings stay open, attributed to its reviewer. When the owner cannot be
reconstructed (a review marker without a reviewer, or one that leaves open a finding whose
round is unknown), the PR goes to `agent:needs-operator` with a comment that lists the problem:
the review and the decision on the merge are up to a person.

Markers are control records, while the rest of each comment is text written by a model, and both
are published by the same account. So the dispatcher neutralizes HTML comments in all published
text, and reads a marker only from the block of marker lines that ends a comment, of the expected
kind and with a valid structure. That block is usually the last line alone; the comment of a
promotion carries its records there, one per line (see [PR receipt](#pr-receipt)). A marker
anywhere else is text, and a block with two markers of the same kind holds no record of that
kind. Text from an implementer or a reviewer cannot record a review, a fix or a PR link.

## Attribution

Every text devloop publishes starts with an attribution header. This section is the reference for
its format: [AGENTS.md](../../AGENTS.md) only tells the agents to add no header in devloop turns, and
keeps the Agent, Model and Reasoning Level header for texts an agent publishes outside devloop
with its own identity. The dispatcher composes the header in one place (`markdown.attribution`)
as a single `> [!NOTE]` block (#232). It opens with `Bot`, the name of the identity that
publishes, and `Version`, the version of devloop:

- text the dispatcher writes on its own, such as markers, escalations, CI rounds, merges, ledger
  records and closed findings, comes from a bot without AI: the block holds `Bot` and `Version`
  only;
- text of an AI agent (review, fix, implementation, readiness check, `Lavoro bloccato`) adds, in
  the same block, the agent with its CLI version, the model and the reasoning level.

```markdown
> [!NOTE]
> **Bot:** devloop dispatcher
> **Version:** 0123456789ab
```

```markdown
> [!NOTE]
> **Bot:** devloop codex-agent
> **Version:** 0123456789ab
> **Agent:** Codex (CLI v0.5.1)
> **Model:** GPT-5.5
> **Reasoning Level:** High
```

`Bot` is `devloop dispatcher` for the dispatcher and `devloop <key>-agent` for the agent
configured as `[agents.<key>]` (`devloop claude-agent`, `devloop codex-agent`, `devloop
agy-agent`); the merger, if it ever publishes texts, will be `devloop merger`. `Version` is the first 12 characters of the commit in the `pin.json` of the
[pinned copy](guide.md#run-from-a-pinned-installation) in use. Without a pinned copy, in development or
in the tests, it is the commit of the checkout devloop runs from, if that directory is the top
level of a git checkout, otherwise `non nota`. It is read once per process: a new pin starts a
new process.

The agent's values come from the configured agent: CLI version from its `--version`, model and
reasoning level as passed on the command line. A known version is cached for the life of the
process; a failed `--version` is retried at the next publication, and the header says `CLI non
noto` only for texts published while it keeps failing. When a turn ran on a
[fallback model](reference.md#fallback-models), the header names that model and its reasoning level, not the
configured ones. The agents add no header of their own to the text they return (summary,
findings, notes, PR body): the dispatcher would duplicate it.

Texts published before #232 carry the agent header alone, without `Bot` and `Version`; the
dispatcher's names `devloop dispatcher` as the agent and no model:

```markdown
> [!NOTE]
> **Agent:** devloop dispatcher
> **Model:** nessuno (testo generato dal dispatcher)
> **Reasoning Level:** n/a
```

All forms stay valid: devloop
recognizes its texts by the `> [!NOTE]` that opens every header, by the identity that wrote them
and, for records, by a valid marker, never by the header alone. A text with the `Bot` header from
an identity that may not write devloop records is no record. `operator_comments` leaves out texts
with any of these headers, and the `/devloop` commands are read on the first line after any of
them.

**What the reviewers read** (#389). The review prompt and the
[advisory](guide.md#advisory-review-for-the-operator) one are blind to the author: they name
neither the implementer's key nor its model, and tell the reviewer that it is not the author of
the change, which a separate session wrote, and that a `git log` or a commit trailer naming an
agent or a model does not change that. The texts they pass on, the issue body, the PR
description, the trusted users' comments, the notes of the supervisor (#876, shown without the
login of their author) and the implementer's responses and answers, lose
every attribution block (a `> [!NOTE]` followed only by `Bot`, `Version`, `Agent`, `Model` and
`Reasoning Level` lines, outside fenced code) and the markers that end them
(`markdown.without_attribution`). Everything else stays, technical text that names an agent or a
model included. The originals on GitHub, the PR's marker, the ledger and the commit trailers do
not change: devloop still reads the implementer from the marker to keep it out of the reviewers.

## Mentions of the operator

A comment that asks the operator for a decision (#593: an escalation to the operator, the
notice of an agent that stops as `blocked`, a `needs_operator` verdict, the round limit, a review level without enough reviewers, a refused
level 0, a block of the readiness check, a ready PR whose merge is the operator's, the alert of a
step on the host) ends its readable text with the line `For the operator: @login …` (`Per
l'operatore:` in Italian), with the logins of `operator_mentions`, before the block of markers,
which stays as it is: the records are read from the markers, never from that line. Without
`operator_mentions` the comment is the same as before, and the dispatcher's log says that nobody
was mentioned. The alerts on `[run].alert_issue` keep their text; with `[notify]` each is
followed by a notice on Telegram with only the number of the issue
([Notices to the operator](guide.md#notices-to-the-operator)).

## Records bound to identities

Records are bound to identities. A PR counts as a devloop PR with its marker only if it was opened
by the app of the implementer the marker names; a review counts only if its native review or its
comment was written by the app of the reviewer named in it, and never by the PR's implementer; a CI round and a finding
closure only from the dispatcher's app; a fix or a sync only from the app of an implementer of
the PR, the one its marker names or one a change of the implementer chose
([Agent choice records](#agent-choice-records), ADR 0012, P12-6). A readiness check
(`preflight`) counts only if written by the app of the configured agent it names, the checker:
the dispatcher sets the labels it implies, never the record. A `notice` counts only from the
dispatcher's app: the escalations and the operator-merge notices are its own; the `notice` of an
agent that stopped (`Lavoro bloccato`) is published with that agent's app and stays out of the
hash of the [readiness check](#readiness-check-records) like any text devloop published. Only
the [conclave](#conclave-records) reads it, and only when written by the app of the agent it
names. A `conclave` record counts only from the dispatcher's app. An `advisory` record (#369)
counts in a native review only from the identity of the agent of `advisory_reviewer`, and in a
comment only from the dispatcher's app. A `story` record (#363) counts only from the dispatcher's
app, and only when the [turn journal](#story-identity) confirms it. An `agent-choice` record
(ADR 0012, P12-2) counts only from the dispatcher's app. So does a `fix-ignored` record (#874),
the answer to the `/devloop fix` that do not run because a fix asked with it already ran on the
head: `comments`, the ids of the comments it answers, each once, and `head`; it spends no
command. So does a `command-malformed` record (#899), the answer to the comments of a trusted
user in person or of the supervisor's identity whose first line almost writes one of their
commands of a PR, such as `/devloop operator-step done`, `/devloop rereview` or `/devloop fix`,
or of an issue (#968), such as `/devloop decide` or `/devloop recheck`, on the thread where it
is written, without the form it accepts ([Commands almost in their form](guide.md#commands-almost-in-their-form)):
`comments`, the ids of the comments it answers, each once; it applies nothing, and the reader of
`/devloop reconcile` no longer answers a comment it names. On an issue it spends no `/devloop
recheck` and leaves the block's attribution to the readiness check as it is (#968). `trusted_users`
stays for people: it
decides who can start work with `agent:ready`, and it cannot contain bots. The only apps whose
labels count are the supervisor's, on the issues described in
[Labels from the supervisor](guide.md#labels-from-the-supervisor) (on an issue it opened, its
`agent:ready` only with its reason, #943). The coordinator's (#528, #595) left with the
coordinator role (ADR 0013, step 5, #963): its app is anyone else's.

For an agent with an app the review record is the body of its native review, which also mirrors
the verdict for GitHub and branch protection; for an agent without an app it is the review
comment (see [Where a review is published](#where-a-review-is-published)). The identity rule is
the same for both: the app of the reviewer named in the record, never the PR's implementer.

## Evidence and telemetry

The dispatcher records the evidence and the telemetry of every step for itself (#133), so that
they no longer have to be pieced together from markers and logs. Each record is a dispatcher
comment ending with a `ledger` marker, signed with the dispatcher's identity like its other
records (only that identity's records count), on the issue for the implementation and the
readiness check, on the PR for review, fix, sync and CI. The turns of a review round and its
`ci_round` event share one comment, the [round register](#round-register); the turns, the
`sync` and the local tests of a fix share another, the [fix register](#fix-register). The
[PR receipt](#pr-receipt) (#135) gathers them at the promotion. The readable part of a record,
before its marker, is in the project's [language](reference.md#language-of-the-texts) (#631):
Italian or English, English for any other language; the marker and its fields are the same in
every language, and only the marker is read. The titles below are the English ones; in Italian
they begin with `## Registro devloop`.

| Record | When | Content |
|---|---|---|
| `request` | The issue goes from `agent:ready` to `agent:working` | SHA-256 of title and body, author and time of the trusted `labeled` event of `agent:ready`, ids of the trusted comments given to the implementer, time of the takeover, the key of the implementer chosen for the issue (`implementer`, #407: the [`agent-choice` record](#agent-choice-records) in effect, the area map or the default, [the choice of the implementer](reference.md#the-implementer-app-and-the-keys-by-role)), and since #1103 (ADR 0010, Q10-5) the work grade assigned to the implementer (`grade`: `{grade, source, reasons}`). It is a snapshot **at the takeover**, not at the time of the label |
| `turn` | Every invocation of an agent CLI, retries, fallback models and failures included: implement, fix, sync with an agent, review, readiness check, conclave call, [advisory review](guide.md#advisory-review-for-the-operator) (`advisory`, on the PR, in a comment of its own) | Kind, agent, GitHub identity (none: the operator's `gh` login), configured model and effort (for a fallback, the fallback model and the model it replaces; for agy, which gets no `--effort`, the model by its name and the level its id ends with apart, `gemini-4-neon` and `high` for `gemini-4-neon-high`, and no effort for an id without one, whose level devloop does not know, #763), real model, start, end, duration, outcome (`success`, `failure`, `unavailable`, or `cancelled` for a review turn devloop stopped because the first reviewer of its round did not approve, with [`second_reviewer = "parallel_cancel"`](reference.md#when-the-second-reviewer-starts), #521), the error if any, telemetry, and the last command the turn ran or started when the CLI exposes it (`last_command`: only codex, from the `command_execution` items of `--json`; cleaned like the tail of a timeout, on one line, at most 200 characters; absent otherwise), also for a turn that timed out; for an agy turn stopped on a denied permission, the permission as agy names it (`denied_permission`, for example `command`; absent for any other turn) and the command line agy reports as denied (`denied_command`: from the last action of `denied_actions`, cleaned the same way; absent when agy does not report it, #479). With `attempt_identity` on, the id of the [attempt](#attempt-identity) the turn belongs to (`attempt`; absent for a turn of no attempt). Since #1103 (ADR 0010, Q10-5), `implement`, `review`, `fix` and `sync` turns also record `grade` (`{grade, source, reasons}`); since #1105 (Q10-7) the grade the agent of the turn works at: `small` with the source `quota` when the low weekly quota of its group shifted a `normal` work, with the quota reason of its group ([The quota left shifts the grade](reference.md#the-quota-left-shifts-the-grade)). Since #1091 (ADR 0010, section 4.4, Q10-2) and #1092 (Q10-3), when the CLI reports quota windows (claude's last `rate_limit_event`, or codex's last `rate_limits` on stdout or in its attributed session JSONL), `quota` records `{group, read_at, windows}`, each window holding only the available `status`, `used_percent`, `window_minutes` and `resets_at` (UTC); absent when the CLI reports none or the session is not attributable |
| `verification` | Every test command the dispatcher runs after a writing turn (none when the [local tests](reference.md#local-tests) select nothing), and the full suite it runs before a review of a head without CI, or before the promotion of an approval given while no CI was known; and the retry alone of the failed tests of a step that would escalate [`host_tests`](#base-broken-records) or wait as `base_broken` (#598); and every run of the step that [prepares a worktree](reference.md#preparing-the-worktree) (`[prepare] cmd`, #696), with kind `prepare`, in the register of a fix or in a record of its own (that of a reviewer's copy too: a round register holds only turns and events) | Command, outcome, duration, the tree hash before and after the test, and the commit (none before a review). A retry alone adds `retried`, the failed tests it ran again, which its comment calls unstable when it passed. A test that changed files of the worktree, such as a tracked bytecode it rewrote or a cache it created, adds `changed_by_tests`, those files (at most 30, the others counted in `changed_by_tests_omitted`, #627): its tree after is not the one before, so the commit stays null ([generated files](reference.md#generated-files-in-the-commits)). A failed run of Jest adds `failed_suites`, its failed suites read from the whole output, each once, relative to the repository when the path starts with the worktree, without the details of the host and redacted when published (at most 30 and 12000 characters with the marker, the others counted in `failed_suites_omitted`, #1201), `failed_suites_reported`, the failed suites of Jest's final `Test Suites:` line when it has one, and `failed_suites_completeness`: `complete` only with nothing left out and as many suites as that count, `unverifiable` without the count, `incomplete` otherwise ([The failed Jest suites](reference.md#local-tests)). `measures`, what the run cost (#761, [Cost of the local tests](reference.md#cost-of-the-local-tests)), relative values only: `peak_memory_pct` (the sampled peak of its processes, % of the RAM), `coverage` and `samples` of that sampling, `load_before`, `load_max` and `load_after` (one-minute load average per CPU), `mem_available_before_pct` and `mem_available_after_pct` (% of the RAM), `timeout`, `signal` (that terminated the shell, established), `child_signal` (that terminated another process of the tests, established, when a sample saw it), `shell_signal` (a hint of the shell) and `oom_kills` (the OOM kills of the kernel on the host during the run, of the tests or not), and since #1200 `wait_ms` (how long the command waited for the CPU before its start, not part of the duration) and `wait_expired` (how many of those waits reached their limit, [the CPU of the host](reference.md#the-cpu-of-the-host)), and since #1257 `disk_wait_ms` (how long a run of `[prepare] cmd` waited for its [disk space](reference.md#disk-space-of-the-preparations) before its start, not part of the duration; null for a test command); a value not measured is null, read "not reported". A step that runs several commands records them together: the highest peaks, the first signal, the OOM kills of all. Since #863 each run records `environment`, the fingerprint of what decides its outcome besides the tree, `command_print`, the SHA-256 of the command as it ran (the one compared, since `command` is published redacted), `devloop`, the version that ran it, and `cost_warnings`, the kinds of `[test_cost]` it exceeded, alerted or not, when there are any; a run of kind `prepare` records its `cost_warnings` too since #1257. A **reused verification** ([Reused verifications](reference.md#reused-verifications), `reuse_local_tests`) is one the dispatcher did not run again because the latest run of the same issue or PR with the same tree, command, `environment` and `devloop` is a `pass` without warnings of cost: outcome `pass`, duration 0, the same tree before and after, and `reused`, the reference to that run (`comment`, `section` in a register, `kind`, `attempt`, `at`); its comment says it was not run again. A `fail`, a run with a warning of cost, a time limit, a signal or an OOM kill, or one whose tree the tests changed is never reused |
| `event` | The CI of a head (`ci_round`): a failed CI round, the checks a review round saw whatever its verdict (`approve`, `request_changes` or `needs_operator`), or the passing checks read again just before the PR is promoted to `agent:ready-to-merge` (also at level 0); a sync without an agent, or the merge of `main` before a fix (`sync`) | For the CI, the head, the state (`fail`, `pass`, or `none` without checks), the review round (none at level 0) and each check with its outcome, the id of its GitHub Actions run (none for a commit status or a check outside Actions) and its duration in seconds (`duration_s`: none while it runs and for a commit status, #300). Every CI round also records `tests`, the [summary of the suite](reference.md#summary-of-the-ci-in-the-prompts) that the dispatcher reads for the review and fix prompts (read again from the job logs when a promotion records the round, for instance after a review that saw the CI pending): for each job whose log holds the final lines of `scripts/run-tests.py`, its name with `ran` and `slowest`, and for a job whose log could not be read, its name with `log: unavailable`; absent when no job has either, as always when the project declares no format of its CI logs (`[tests] ci_log_format`, ADR 0006, R5: no whole job log is read). The lines of the failed steps the prompts get (#873) are not recorded. The same checks read again for the same head and round are not recorded twice, a new run is. A failure that joined a round that had approved its head carries `voided_approval: true` (#359). For a sync, the merged base commit and the old and new heads |

**Telemetry** is what the CLI attests, not authenticated:

| CLI | Source | Fields |
|---|---|---|
| claude | `--output-format stream-json --verbose` (#1091, ADR 0010, section 4.1): the last `result` event (the same fields as `--output-format json`) | `total_cost_usd`, `duration_ms`, `num_turns`, `usage` (input, output, cache read and cache creation tokens); the real model is the list of the keys of `modelUsage`, with no main model chosen. From the last `rate_limit_event`, when present, `unifiedWindows` (`five_hour`, `seven_day`) gives the optional `quota` field (`group`, `read_at`, and per window only the available `status`, `used_percent` and `resets_at` in UTC); a missing or malformed event leaves `quota` absent and never fails the turn |
| codex | `codex exec --json`, which devloop now passes; and, when stdout carries no `rate_limits`, the turn's attributed session JSONL under `~/.codex/sessions` in read-only mode (#1092, ADR 0010, section 4.2) | input, output and cached input tokens, summed over the `turn.completed` events (input already includes the cached input). No cost, duration or model. From the last matching `rate_limits` snapshot (`limit_id` absent, null, empty or `"codex"`), `primary` and `secondary` give the optional `quota` field (`group`, `read_at`, and per window only the available `used_percent`, `window_minutes`, `resets_at` in UTC and optional `status`, with `10080` → `seven_day` and `300` → `five_hour`); missing, malformed or unattributable data leaves `quota` absent and never fails the turn |
| agy | `agy --input-format stream-json … --output-format stream-json` (the prompt on stdin, #1124), the top-level keys of the `result` of its last `result` event, the same as those of the envelope of `--output-format json` (#920; never those of the structured output `--json-schema` adds) | `duration_seconds` (as `duration_ms`), `num_turns`, and from `usage` the input, output, cache read and thinking tokens (`cache_read_tokens` as `cache_read_input_tokens`, `thinking_tokens` in its own field). Input **excludes** the cached input, which agy counts apart. `total_tokens` is not kept: in the envelopes observed it is input plus output. No cost or model |

agy's `usage` covers the **whole conversation**, not a single request: it is the turn's because
devloop starts a new conversation on every turn (a single message on stdin, never `-c`). A turn that continued a
conversation would have to subtract the previous envelope of the same conversation.

`thinking_tokens` is a field of its own, filled only by agy: claude counts its thinking inside
the output tokens, and codex's reasoning tokens are not read. Whether agy's `output_tokens`
already include the thinking is not established: in the envelopes observed `total_tokens` is
input plus output and the output is always larger than the thinking, which fits both readings.
So the thinking tokens are kept as reported, never added to the output nor subtracted from it.

The token counts of different CLIs do not mean the same thing: codex's input includes the cached
input, claude's and agy's do not. Compare them only within the same agent; the totals of the
[PR receipt](#pr-receipt) add up what each turn reports, whatever its agent.

A value that is not attested is `null`, never 0, and the comment shows `not reported` (`non
riportato` in Italian); the real
model stays `null` next to the configured one when the CLI attests none. An agy envelope that is
missing, not JSON or without `usage` leaves every field `null`, duration and turns included; a
duration that does not fit a finite number of milliseconds is `null`. Telemetry never makes a
turn fail.

**Turn persistence.** A turn's record is written before the CLI starts, as `open`; if that write
fails the turn does not start and the step escalates like any `gh` failure. When the CLI ends the
record is edited with end, duration, outcome and telemetry. An unexpected error of the
dispatcher while the turn runs (not an agent's failure, #381) closes it too, with outcome
`failure` and the exception as its error, before the error goes on. A turn left without that
closing write, because the dispatcher crashed or the edit failed, stays without end, outcome and
telemetry: the next tick logs `incomplete turn on #<n>` and marks the record `incomplete` (only
logs it with `--dry-run`). Where to look does not depend on labels, which change once a step
ends: before writing a turn's record the dispatcher records its intent in the
[turn journal](#turn-journal) of `state_dir`, which keeps the issue or PR until the turn has an
outcome and its record is closed. If the intent cannot be written, the turn does not start
either. The next tick checks every issue or PR the journal still holds, for example an issue
whose PR is already open or a PR escalated to `agent:needs-operator`, and then forgets it. In
case that trace is lost, it also looks at open devloop PRs not in
`agent:needs-operator` (or in it only for an [operator merge](guide.md#ready-prs-whose-merge-is-the-operators)),
issues in `agent:working` and issues waiting for a readiness check. While an issue or PR is
noted there, the [cleanup of the state directory](guide.md#cleanup-of-the-state-directory)
removes neither its worktrees nor its files in the logs.

**Tests and commits.** A passing test is bound to the commit created right after it only if the
tree is the same at three points: before the test, after the test and in the commit. The tree is
what the commit would contain (`git add -A`), computed on a copy of the index (in
`<state_dir>/dispatcher-tmp`, not in the system's `/tmp`, #787). If the test
changed files headed for the commit, or anything else differs, the commit stays `null`; the
attempts that failed, or that no commit followed, have commit `null` too.

**Earlier work.** PRs and issues started before these records have none of them. Missing data
is declared missing (`request` null, no turns), and is never reconstructed from the summaries
written by agents.

### Round register

Since #325 the review turns of a round and its `ci_round` event are not comments of their own:
the dispatcher writes **one comment per round** on the PR, `## devloop ledger: round <n>`,
ending with a `ledger` marker of type `round`. Its `records` hold every review turn of the round,
retries and fallback models included, of every reviewer, and the `ci_round` event of the round
(also of a CI failure round, and the one a promotion records later for that round), each in a
section of its own with its number (`section`) and the same content as a record of its own.
Together with the native reviews, a level-2 round leaves three elements in the PR's timeline:
two reviews and one register.

- **Persistence stays.** The register is created, or the turn's section added to it, before the
  CLI starts, with the turn `open`; if that write fails the turn does not start. When the CLI
  ends, the section is completed. A turn interrupted without that write stays `open` in the
  register, and the next tick marks only its section `incomplete`, as described above.
- **Writes are serialized.** Reviewers running in parallel (`max_parallel_actions` above 1) write
  the same comment: every write of a register (a new section, a closed turn, a turn marked
  incomplete) takes a lock of the dispatcher and reads the register again from GitHub right
  before editing it, so no update of the other reviewer is lost. The dispatcher edits only a
  register it signed; one written by any other identity is ignored, and a new one is created.
- **Reading.** A register is read as its records, one by one: the receipt, the CI already
  recorded, the open turns and the [daily summary](#daily-summary) see each turn and event as
  before. A reviewer of the same round in a later action joins the round's register.

A fix has a register of its own, the [fix register](#fix-register). The other records
(`request`, the `verification` of an implementation, of a sync and of the full suite before a
review, the turns of implement, sync, readiness check and conclave, the `sync` event of a sync
without an agent, the `ci_rerun` events, and the `ci_round` of a level-0 promotion, which has no
round) keep a comment each. The records written before #325, one comment per turn and per CI
round, stay valid and are read as before.

### Fix register

Since #355 a fix (the answer to a review round, or one asked with `/devloop fix`) writes **one
dispatcher comment** on the PR, `## devloop ledger: fix of round <n>` (`fix before any
review` for a fix asked before any review, round 0), ending with a `ledger` marker
of type `fix`. Its `records` hold, each in a section of its own with its number (`section`) and
the same content as a record of its own:

- every `turn` of the fix, retries after failed local tests and fallback models included;
- every `verification` of its local tests, the passing one bound to the commit of the fix with
  the same rule as before;
- the `sync` event of the merge of the base the dispatcher made before the fix (#250), when it
  made one, written once the merge is pushed with the fix.

With the implementer's "Fixes for round N" comment ("Correzioni per il round N" in Italian), which has another author and stays
apart, a fix leaves two elements in the PR's timeline instead of four. The rules of the
[round register](#round-register) apply: the register is created with the first turn, `open`,
before the CLI starts (if that write fails the turn does not start); every write re-reads it from
GitHub under the same lock; only a register the dispatcher signed is edited; a fix interrupted
before the closing write leaves its turn `open` in the register, and the next tick marks only
that section `incomplete`. Each fix has its own register: it never joins the register of the
round it answers, nor that of an earlier fix. Reads expand it into its records like a round's
register. The records of a fix written before #355, one comment per turn, verification and
`sync` event, stay valid and are read as before.

### Turn journal

Since #362 (ADR 0004, P2-2) the authority on the turns is a local journal,
`<state_dir>/turn-journal.jsonl`; the `turn` records on GitHub are its published projection, and
their format does not change. The journal is append-only, one JSON event per line, each with its
`sequence`, the hash of the event before it (`previous`) and its own (`sha256`):

- `intent`: a turn about to start, with its id (`turn-<n>-<8 hex digits>`), the issue or PR, the
  issue of its work, the repository, kind, agent, model and label. It is written and made durable
  (`fsync`) before the turn's record on GitHub, so before the CLI starts. If it cannot be written,
  the turn does not start and the step escalates like any `gh` failure.
- `outcome`, one per turn: `returned` (the CLI returned), `failed` (it failed, or its model was
  unavailable), `not_dispatched` (its record on GitHub could not be written: the CLI never
  started) or `uncertain`. The outcome is recorded before the record on GitHub is closed; if that
  edit fails, the journal keeps the issue or PR for the next tick. An edit that a limit of the
  GitHub API refuses while an implementation runs, and the `verification` of its tests refused
  the same way, are kept with its commit among the pushes kept (#1262): the next tick leaves
  that record open, and keeps the issue in the trace, until the publication of the commit,
  after the wait, writes both, once each, the verification bound to the commit as after a
  write that succeeded ([guide](guide.md#transient-errors-of-the-push)). A publication dropped
  without writing them leaves the record to a later tick, which marks it incomplete.
- `uncertain`: a turn left without an outcome, because the dispatcher stopped while it ran or the
  outcome could not be written. The next tick, with no action running on that issue or PR, records
  it so and logs `uncertain turn <id> on #<n>` (only logs it with `--dry-run`). The issue or PR
  stays in the journal's trace until a tick has checked its records on GitHub: a read that fails
  is tried again on the next tick. An uncertain turn is **never** run again automatically, and
  stays counted: nothing refunds it.
- `reconciled` and `refused`: see below. `unsettled` and `settled`: a record on GitHub left open
  after a failed edit, and the tick that checked it. `linked`: the issue of the work of a legacy
  turn (see the migration). `story`, `request` and `child`: the stories, with `story_identity`
  on (see [Story identity](#story-identity)). `attempt`, `attempt_pr` and `concluded`: the
  attempts, with `attempt_identity` on (see [Attempt identity](#attempt-identity)), and an
  intent of a turn of an attempt carries its id. `size_warning`: the operator was warned that
  the journal reached 80% of its limit (see below). `grant`: a grant of a delegation to the
  supervisor (#405), such as a round granted with `/devloop grant-round` or a temporary capacity
  limit set with `/devloop capacity` (#412, `delegation` `capacity`, with the number of
  `[report] issue`), with the `delegation`,
  the PR, the id of the command's comment and its author; written before the grant applies, the
  grants of a UTC day count against the daily cap, which is checked again under the journal's
  lock in the same step as the write: past the cap nothing is written and the grant does not
  apply ([Granting a review round](guide.md#granting-a-review-round)). A round granted on a
  `round_limit` escalation to the operator (#553) is a `grant` of the delegation
  `operator_rounds`, written once per command before it applies, which counts against no daily
  cap. The extension of a budget
  envelope (#411, `/devloop grant-budget`) is a `grant` of the delegation `budget` that also
  records the `story` and the `extension` it adds; one per story, ever, checked under the lock in
  the same step as the daily cap and the write, and from then on part of the envelope of that
  story ([Extending the budget envelope](guide.md#extending-the-budget-envelope)). The grant
  books the extension; the first turn of the story booked after it spends it (#466).
- `grant_lapsed` (#466): the extension of a story whose first turn after the grant was refused
  all the same, before any turn used it, with the `story`, the `comment` of the command, the
  issue or PR `number` and the `category` of the refusal. Written under the journal's lock in
  the same step as the refusal of the booking, never by a read-only check of the envelope; an
  extension a turn used never lapses. From then
  on the extension does not extend the envelope and the story keeps its one extension; the
  grant still counts against the daily cap of its day, and the same command never applies
  again.
- `delegated_merge` (#486): a merge delegated to the supervisor with `/devloop merge`, with the
  PR `number`, the id of the command's `comment`, its author (`by`) and the `head` it merges.
  Written once every condition holds and before the merge, under the journal's lock in the same
  step as the check of the daily cap of the delegated merges, a cap of its own: past it nothing
  is written and the merge does not run ([Delegated merge](guide.md#delegated-merge)). It never
  counts against the cap of the `grant` events.
- `coordinator_merge` (#529): a reserved merge of the coordinator, with the data of a
  `delegated_merge`, written until #964, which removed the reserved merge
  ([The reserved merge of the coordinator](guide.md#the-reserved-merge-of-the-coordinator)).
  devloop no longer writes it, and an event still in the journal counts against no cap.
- `supervisor_authorization` (#943): an issue the supervisor opened and started with its own
  `agent:ready`, with the issue `number`, the `hash` of its title
  and body (`authorization.text_hash`) and the supervisor's login (`by`). Written at the start
  of the implementation, after the readiness check, under the journal's lock in the same step
  as the check of the daily cap of the authorizations of the supervisor
  (`max_authorizations_per_day`): past it nothing is written, the issue does not start, and the
  dispatcher answers on the issue with the reason and removes `agent:ready` (or
  `agent:working`, on a restart after the wait for the base branch)
  ([Authorization by the supervisor](guide.md#authorization-by-the-supervisor)). The same issue
  and text is written once, whatever the day: a start again counts nothing. The events of the
  [publication outbox](#publication-outbox) start with `publication`.
- `control_plane_unblock` (#953, #954, #976, ADR 0013, point 3): an unblock of the app of the
  control plane, its `/devloop retry <reason>`, `/devloop resume <reason>`, `/devloop fix
  <request>` or `/devloop recheck <reason>` on a technical escalation to the operator, or its
  `/devloop grant-round <reason>` on a `round_limit` one of a technical cause that devloop
  verifies, with the `command` (`retry`, `resume`, `grant-round`, `fix` or `recheck`), the issue
  or PR `number`, the id of the command's `comment` and the app's login (`by`). A `/devloop fix`
  of the app counts as a fix request only with this event of its comment, and only with the
  request of the `supervision` record of the dispatcher that applied it (its `reason`): the
  comment edited after its admission is no fix request. Written once every other condition of
  the command holds and before it applies, under the journal's lock in the same step as the
  check of the two caps common to every unblock of the app, whatever its command, per issue or
  PR on every day (`max_unblocks_per_pr`) and per UTC day
  (`max_unblocks_per_day`): past either nothing is written, the command does not apply, and the
  dispatcher answers with the reason in a `supervision` record
  ([Retry of the control plane](guide.md#retry-of-the-control-plane)). The same comment is
  written once.
- `agent_default` (ADR 0012, P12-5): a change of the runtime default of the implementer or of
  the reviewers of the project ([Agent default records](#agent-default-records)), recorded as a
  change of a trust key: the `role`, the keys before and after (`old`, `new`; null for the
  configured default), the `change` (`chosen`, `cleared` or `lapsed`), the author (`by`) and the
  `comment` of the command that chose it, with `chosen` what the runtime default replaces
  (`replaces`, as in `agent-defaults.json`) and with `lapsed` its `cause`. It is written before
  the state: a command whose change cannot be written here is refused, and the runtime default
  stays as it was; a change written here for a command not answered yet is completed as
  recorded, without a second event. A runtime default lapses even when its event cannot be
  written: the log says so, and the entry stays marked as lapsed in `agent-defaults.json`, so
  that each tick, a restart included, tries the event again, and the comment of the lapse while
  it is not published, until both are recorded, without a second comment.
- `config` (ADR 0006, R2, trace T1 of K1): the configuration the dispatcher read, at each start
  of `tick` and `run` (`when: start`, before any tick: a start whose record cannot be written
  stops devloop) and at each reload of `run` whose hashes differ from the last `config` event
  (`when: reload`). It holds the SHA-256 of the local overlay (`overlay`) and of the
  [project file](reference.md#project-file) (`project`), null without the file, that of the
  effective configuration (`effective`, the canonical JSON of the composed files), and
  `changes`: the trust keys (`repo`, `trusted_users`, `[apps]`, `[merge]`, roles,
  `[review_policy]`, the agents, `[budget]`, `[delegations]`, `test_cmd`, the restrictions, …,
  each value by dotted key) whose value differs from the one the earlier `config` events
  recorded, each as `{key, old, new}`, null for a value not set. The first lists every trust
  key. A reload that does not load has `effective` null, no `changes` and its `error`. The
  values are those of the files: a trust key changed by a reload still waits for a restart.
- With the [budget envelope](reference.md#budget-envelope) on (`[budget] enabled`, #365), the
  intent of a turn charged to a story carries its booking, `budget`: `{story, role, phase,
  engine}` (the role is the kind of the turn, the engine the kind of the agent's CLI) and, when
  the agent has a declared rule for unknown usage, `usage_model` and, for
  `reserve_per_invocation`, `conservative_usage` (the reserve in `metered_usd` and
  `cli_estimate_usd`), and `envelope`, the limits of the story (`turns`, `role_turns`,
  `phase_turns`, `wall_seconds`, `started_at`, `deadline_at`, `metered_usd`,
  `cli_estimate_usd`): those of its first booking, which the later ones keep, across restarts and
  configuration changes. `started_at` is the time of that first booking, from which
  `wall_seconds` runs, not the takeover of the story (#396); a booking without it, from before,
  starts `wall_seconds` before its `deadline_at`. The
  check and the booking are one step under the journal's lock; a turn the
  envelope does not cover writes no intent. The `outcome` of every turn, a readiness check
  included, then carries `usage`: `{metered_usd, cli_estimate_usd}`, what its CLI reported, `null`
  where it reported nothing (today only claude's estimate). With the budget off neither field is
  written.

**Integrity.** Every read verifies the whole chain. An incomplete last line (a write cut short),
or a last line that is not JSON, is set aside in `turn-journal-tail-<sha256>.bin` and cut off: the
valid records before it stay. A hash that does not match, or an unreadable line before the last,
is an explicit error, never ignored: the journal is not used and no turn starts. Next to it,
`turn-journal-state.json` keeps the sequence and hash of the latest event; a snapshot without its
journal, or a journal shorter than it or off it (cut, replaced, rolled back) is refused (ADR 0001,
constraint 3). The chain is not keyed: it gives integrity, not provenance.

**Limit.** Since #397 the journal's file has a limit, `journal_max_mib` (64 MiB by default),
which bounds the bodies the [publication outbox](#publication-outbox) keeps in it too. Its size
is checked before the journal is loaded and before each event is appended. A journal beyond the
limit is not loaded, by the dispatcher nor by `devloop status` or `tick --dry-run`, and an event
that would take it beyond is refused whole, before a byte is written: an explicit `JournalError`,
handled like any journal that cannot be read or written, so no turn starts.
Nothing is removed, cut or replaced to stay under the limit: the events, the bodies, the snapshot
and the checks of the chain stay as they are. A journal that is already beyond the limit when
devloop starts (an older one, or a lowered limit) is kept as it is and refused the same way, until
the operator raises the limit: devloop has no compaction of its own. Before that, once the journal reaches 80% of the
limit, where nothing is refused yet, each tick of the dispatcher warns the operator, with the
current size: with `[run].alert_issue`, one alert per threshold, which the journal records
(`size_warning`) so that it is not repeated after a restart (a new limit is a new threshold); a
failed alert is tried again at the next tick. With `publication_outbox`, an alert with an
uncertain outcome is only reconciled, never sent again (see the outbox below). Without `[run].alert_issue` the warning is a line
of the log, `WARNING: the journal of the turns is <n> bytes, ...`, once per start of devloop while
the size stays beyond the threshold. Either way the turns go on as usual until the limit itself.

**Who writes it.** Only the dispatcher that holds `dispatcher.lock` writes the journal: it keeps
the chain in memory and appends to it. `devloop status` and `devloop tick --dry-run`, which run
beside it without the lock, read it without any effect on the files: they neither set aside a
tail nor import or remove `ledger-open-turns.json`, and what their planning would record (a
legacy turn linked to its work, a turn made uncertain) stays in their memory. Their ids of the
legacy turns not imported yet are their own. A record they appended would break the chain of the
running dispatcher at its next write, and with it the journal.

**Migration.** The journal replaces `<state_dir>/ledger-open-turns.json`. An existing file is
imported once, at the first read, as one legacy turn per issue or PR (`legacy-<n>-<8 hex
digits>`), explicitly `uncertain`, with its number and count and no outcome made up; then the
file is removed, and one that comes back is not imported again. The next tick checks those issues
and PRs on GitHub as before. Each legacy turn is then linked to the issue of its work (a `linked`
event), so that it stays part of that work after a restart: a number among the open PRs through
the dispatcher's map; with the block on, any other number by reading it on GitHub in any state
(`find_pr`), so also a PR closed while devloop was stopped. A devloop PR, recognised by its branch
and trusted author as in the snapshot, belongs to the work of its issue; an issue, or a PR devloop
does not recognise, to its own number only.

**Block on uncertain turns.** With `block_uncertain_turns = true` (off by default: ADR 0004, D8),
a turn whose work has uncertain turns not reconciled is refused before its intent, with an
escalation of class `uncertain_turn` that lists them and how to reconcile them. The work is the
repository and the issue: the issue and its devloop PRs, which the dispatcher recognises by
branch and marker. Every new turn of it is refused, whatever its kind, agent, model, reviewer or
round. A legacy turn blocks the issue or PR of its number and, when that number is a PR of a
work, its issue and the other PRs of the same issue, open or closed. Before a turn is admitted the
legacy turns not linked yet are linked; one whose number cannot be read on GitHub may be a PR of
any work, so it blocks every new turn, and the escalation says so, until a later read links it. A
turn that ended without a durable outcome (its write
failed), or that a tick could not record as `uncertain`, blocks the work in the same way: a retry
or a fallback of the same step is refused, and the turn becomes `uncertain`, to reconcile, at the
next tick. Turns still running in parallel actions never block. A conclave call refused this way
is not recorded as started: the conclave of that block ends with the `uncertain_turn` escalation
and the item stays with the operator. An [advisory review](guide.md#advisory-review-for-the-operator)
refused this way, before its checkout, escalates too, although its other failures never do: the
escalation's marker records the ids of the turns it lists (`turns`), and while every turn that
blocks the work is among those already escalated on the PR, the PR gets no advisory action; a
new blocking turn gets its own escalation, and after the reconciliation the review runs. With
the block off devloop behaves as before: the journal records the turns all the same.

**Reconciliation.** Only the operator decides the outcome of an uncertain turn. A user in
`trusted_users`, never the supervisor nor an agent, writes on the issue or PR of the turn, on the
issue of its work or on one of its open PRs, a comment whose first line, after the attribution
header, is the command alone:

```text
/devloop reconcile <turn id> <returned|failed|not_dispatched>
<the reason, mandatory, on the lines below>
```

The next tick records the outcome in the journal once, with author, comment, note and time,
whether or not the block is on. A second command for the same turn with the same outcome has no
effect; with a different outcome it is refused, like `INVOCATION_RECONCILED` in the local engine.
A command without the note, with another outcome, for an unknown turn or for one that is not
uncertain is refused too: the journal records the refusal and the dispatcher answers it once on
that thread. A command from outside `trusted_users` is only logged. Commands are read while their
turn waits for reconciliation, on each tick. No automatic evidence is accepted in its place: the
proof of termination comes with step 4 of ADR 0001. After the reconciliation the step resumes as
any escalation to the operator does.

### Story identity

Since #363 (ADR 0004, P2-3a, recommendation (b) of section 3.2) the journal can hold the
**stories**, the unit of the budget of step 2: an issue and, from step 3, its child issues. It is
off by default (`story_identity = false`, ADR 0004, D8): with it off devloop records no story and
behaves as before.

- **Identity.** At the takeover of an issue (`agent:ready` to `agent:working`) the journal
  records a `story` event: the id the dispatcher assigns (`story-<n>-<8 hex digits>`), the
  repository and number of the issue, its root, and the `hash` of the [`request`](#evidence-and-telemetry)
  record of that takeover, the snapshot of the text the readiness check judged ready and
  devloop runs. It is written before the record on GitHub: if it cannot be, no record is
  written and the step escalates like any `gh` failure.
- **Later requests.** A new takeover of the root writes a new `request` record, as before. When
  its hash differs from the story's last one (a trusted user changed the issue), the journal
  adds it with a `request` event: the story keeps its id, repository and root, and its earlier
  hashes. The same text adds nothing. A change by an untrusted author still stops devloop.
- **Root marker.** The comment of the `request` record of the root ends with the `ledger` marker
  followed by a `story` marker, `{story, repo, root, issue, hashes}`, with every hash recorded so
  far, oldest first, and a "Storia" section in its text. A marker missing because a write failed
  is written again at the next takeover, from the journal. The journal must confirm the root's
  latest marker too: its `hashes` must be a prefix of the story's. A marker behind the journal
  (a write that failed after the journal recorded the hash) is valid; one that diverges from it,
  or goes beyond it (a journal restored from before), contradicts it: an integrity error, and the
  step escalates without recording the new hash.
- **Children.** A child issue inherits the story **only** from a `story` marker the dispatcher
  wrote on it, `{story, repo, root, issue}` without hashes (D7). A story declared in the text of
  the issue, by an agent or by a user, the operator included, or in a marker written by any
  other identity, is not inherited: at its takeover that issue becomes the root of a story of its
  own. The marker is read only from the dispatcher's identity, and the journal must confirm it: a
  dispatcher's marker for another issue, of a story the journal does not hold, or of an issue
  that is neither the root nor a child of that story is an integrity error, and the step
  escalates. A child is taken over without a story of its own and is never made a root.
- **Writing the marker of a child.** The dispatcher has the function (`Ledger.mark_child`): it
  records a `child` event in the journal, then writes the marker on the issue. **No flow calls
  it yet**: which act authorizes the association of a child is decided with step 3 of ADR 0001,
  and until then no issue gets the marker of a child.

Issues taken over before, or with the identity off, have no marker and are handled as before.

After a rename of the repository (#540, ADR 0007) the stories, the attempts and the turns of
the journal, and the `story` markers, written under a former name listed in `repo_aliases` read
as the repository's: the journal confirms them under the new name, and the file is never
rewritten ([rename of the repository](reference.md#rename-of-the-repository)).

### Attempt identity

Since #384 (ADR 0004, P2-3b, recommendation (i) of section 3.2) the journal can hold the
**attempts** of each phase, with **one active attempt per phase**. It is off by default
(`attempt_identity = false`, ADR 0004, D8) and needs `story_identity = true`: with it off devloop
records no attempt and behaves as before.

- **Phase.** The triple (story, kind, approved upstream revision). The current flow has only the
  `implementation` phase of the root of a story, with a null revision: the phase stays the same
  across later requests and advances of the base branch. A child issue has no attempt of its own
  until step 3.
- **Identity.** An `attempt` event: the id the dispatcher assigns (`attempt-<n>-<8 hex digits>`),
  the phase, its number in the phase (`n`, from 1), the repository and issue it works on, and the
  key `(design, task)` of a unit generated by a plan (sha of the approved design, task id),
  foreseen in the format and null until the phases of step 3.
- **Opening.** The implementation opens its attempt after the `request` record and before its
  first turn. Retries, fallbacks, fixes, syncs and reviews are turns of the active attempt, not
  new attempts. An attempt whose PR was not opened yet (a failure before the PR) stays active, and
  the retry of the implementation resumes it.
- **One active attempt.** A new attempt of a phase is opened only once the previous one is
  concluded with a recorded outcome, and it consumes the same story budget. While the PR of the
  active attempt is open, a new one is refused (`AttemptActive`) before any turn, label or PR, and
  the step escalates. A merged issue is still never implemented again (#228), whichever attempt's
  branch the merged PR came from.
- **A PR not recorded.** An active attempt without a recorded PR is no proof that it has none:
  the write that records the PR may fail after the PR was opened. Before resuming it, the
  takeover looks on the attempt's branch, in any state, for the devloop PR whose marker names it:
  found, it is recorded, and concluded if no longer open, before a new attempt is opened. A PR of
  that branch opened since the attempt whose marker does not name it may be its PR with the field
  removed: the attempt is not resumed and the step escalates, so that no attempt gets two PRs.
- **Outcome.** A `concluded` event, once per attempt: `merged` or `closed` (its PR merged, or
  closed without merge), recorded by the tick that finds the PR no longer open (`find_pr`), or by
  the takeover that needs a new attempt; `abandoned`, with its reason, from an internal primitive
  (`TurnJournal.abandon`) that **no command and no flow calls yet**.
- **PR.** The PR of the attempt is recorded with an `attempt_pr` event, one per attempt, and its
  [marker](#pr-marker) carries `attempt`: `{attempt, story, phase, revision, n, design, task}`.
  Every field is required, the null ones included: a marker without one does not hold, and the
  PR is one whose marker was lost. The journal is the authority (D7): on each snapshot an attempt
  of a PR marker that the journal does not hold, of another issue, phase, number or key, of
  another PR, or already concluded (a PR reopened after it was merged or closed) does not hold.
  Nor does a marker without `attempt` on a PR the journal ties to an attempt: the attempt that
  has it as its PR, or an active attempt of its issue without a recorded PR (the field may have
  been removed). Such a PR gets no work, merge, conclave or advisory review, and is escalated
  (`attempt`); a turn on it is refused too.
- **Turns.** The intent of each turn of an attempt in the journal and its `turn` record on GitHub
  carry `attempt`, its id, with a "Tentativo" row in the text. A readiness check belongs to no
  attempt.

**One branch and one PR per attempt**, with the identity of the attempt in the branch name: the
first attempt keeps the branch of today (`branch_prefix` and the issue number, `agent/issue-<n>`),
attempt number `k` from the second on has `agent/issue-<n>-attempt-<k>`. A new attempt never
overwrites the branch of the previous one, and a closed PR is never reused. A PR of an attempt
branch is a devloop PR of issue `<n>` only with the marker of attempt `k`; the branch of today
holds the first attempt or a PR of none. Otherwise its marker does not hold, as when it is lost.
PRs opened before, or with the identity off, have no attempt in their marker: they are handled as
before, and their turns belong to no attempt.

### Publication outbox

Since #385 (ADR 0004, P2-4), with `publication_outbox = true` (off by default: ADR 0004, D8),
every comment, comment edit, native review and pull request devloop writes on GitHub passes
through an outbox (`devloop/outbox.py`): ledger records, agents' outputs (the implementer's pull
request, the native review of a reviewer with an app, the review comment of one without),
receipts and every other comment written with the dispatcher's or an agent's client. Without it
devloop publishes as before. The outbox keeps its events in the [turn journal](#turn-journal), in
the same hash chain; the turns ignore them:

- `publication`: a write about to be sent, its first attempt, with its id (`pub-<16 hex
  digits>`), `op` (`comment`, `edit`, `review` or `pr`), its arguments (the issue or PR, the
  comment of an edit, the commit and event of a review, the base, head and title of a pull
  request), the actor and permissions of its client, the **whole body**, the time and `held`
  (whether its `gh` holds the dispatcher lock, see below). It is
  durable before anything is sent, and nothing else is written before the send: if it cannot be
  written, nothing is sent, nothing is left for a restart to send, and the write fails like any
  `gh` failure.
- `publication_sending`: a later attempt about to be sent, with its time and `held`. From
  `publication` or
  here until an answer is recorded, the outcome is unknown.
- `publication_sent`, with the id of what was published (the comment's, the review's when known,
  the pull request's number) and how it was known (`response` or `reconciliation`);
  `publication_failed`, a failure reported to the caller, with its time, certain (final: GitHub
  wrote nothing) or `uncertain`; `publication_dropped`, never to be published, with why;
  `publication_signalled`, the operator was told of that drop (see below).

**No POST repeated on an uncertain outcome.** A write whose outcome is uncertain (a timeout, a
connection lost after sending, a 5xx answer: `GitHubUncertain`, #364; for a native review and a
pull request too, since #385) is reconciled: a comment
with `ports.reconcile_comment`, the comment of the same author (the app's login; for the ambient
`gh` login, one of `trusted_users`) with exactly that body, skipping the comments the outbox
already knows as another write's publication; an edit on the edited comment only; a review among
the PR's native reviews of the same author; a pull request among the open ones, from its head
branch, title and body. Found, the write is published. **Absence alone is no proof** while the
attempt may still take effect: a read counts as conclusive only when it starts 30 seconds after
a time the attempt is known to have ended (GitHub ends the requests it takes more than 10
seconds to serve). The time recorded before the send never counts: a pause of the process may
come between it and the send. In the process that sent it, that time is the end of the call,
measured once the call returned (its `gh` ended, killed at its timeout). For an attempt whose
end is unknown because the process stopped, it is when the restarted dispatcher first read the
journal, under the dispatcher lock, provided the attempt is `held`: devloop passes the lock to
the `gh` of each write, which keeps it open while it runs, so the lock is free only once that
`gh` has ended, also one that outlived the dispatcher that started it. The timeout of a `gh`
call that the dispatcher applies proves nothing after a stop: the parent that applied it is
gone. A `gh` still running after its dispatcher stopped therefore keeps the next one from
starting (`another dispatcher is running (lock held)`) until it ends; so that this never lasts
for ever, that `gh` runs under coreutils `timeout` (#397), a limit of its own that survives the
dispatcher: SIGTERM once the call's timeout (300 seconds) is spent, SIGKILL 5 seconds later. A
write stopped so is uncertain. Only with the outbox on does devloop pass the lock to `gh` (#397,
ADR 0004, D8): with it off, a dispatcher killed while a `gh` of its runs leaves the lock free,
and the next one starts at once, as before #385. An attempt not `held` has no proof of its end: it is never sent again,
only reconciled, and dropped if it is still absent 300 seconds (the timeout of a `gh` call)
plus 30 after the restart. The write that got the
uncertain answer waits for that moment and reads again; only a conclusive absence sends it once
more, at most two sends in all. Otherwise, or when GitHub cannot be read, the caller gets the
uncertain failure, as before the outbox; so does an error of the client that is not a `gh`
failure (an answer it cannot read), and the write is then only reconciled. A native review
whose outcome stays uncertain is not submitted again by the review's own retries: the outbox
settles it before any later write on the PR.

**Before every new write** on an issue or PR (on a comment for an edit, on a head branch for a
pull request), the writes about the same one still pending, and not running in another action,
are settled first; if one cannot be (GitHub not readable, or its absence not conclusive yet), the
new write is not sent and fails like any `gh` failure.

**What the caller was told holds.** A write whose caller was told it failed is never sent again:
at most a reconciliation finds it, published by an attempt already made. Its failure, like the
`publication_sent` of a write published, is an outcome devloop already acted on: if the journal
cannot take it, it is kept in memory and written before any later event of the journal, of the
outbox or of the turns (a turn's `not_dispatched` included), and no write is sent before it is.
A published comment whose confirmation is not durable yet keeps its id and issue in memory, so
that its edit waits for it too. If the process stops before the journal takes it, nothing
written after it is durable either, and the restart handles the write as cut short.

**Restart.** Each tick starts by writing what the journal could not take, then by settling every
pending write, before it reads GitHub. A write cut short by the stop, its caller gone with the
process, is reconciled: found, it is recorded as published; conclusively absent (30 seconds
after the restart read the journal, whatever time the write was recorded at), it is sent once
more if its `gh` held the dispatcher lock, dropped otherwise; until then it blocks the new
writes on the same issue, PR, comment or branch.
A write whose caller was already told it failed with an uncertain outcome is only
reconciled: found, it is recorded as published; conclusively absent, it is dropped, because its
step already handled it as not published. A pending edit followed by a later write on the same
comment is dropped: the later one was built from GitHub as it was. What cannot be settled is
logged (`publication <id> (... on #<n>) not settled`) and waits for the next tick.

**Dropped writes reach the operator** (#397). After settling, each tick reports the writes the
outbox dropped, here or in an action since: each is logged once per start of devloop
(`WARNING: publication <id> (... on #<n>) dropped, never published: <why>`), and with
`[run].alert_issue` the dispatcher publishes one alert there for those not reported yet, with
their id, operation, issue or PR, actor and reason, never their body, which stays in the journal.
The journal then records each as reported (`publication_signalled`): it is never reported
again, not even after a restart. A failed alert is tried again at the next tick. Without
`[run].alert_issue` the log alone reports them, at each start.

The alert is itself a write of the outbox, and its `publication` names what it reports, in
`covers`: the ids of the drops, or `journal_size:<threshold>` for the alert on the size of the
journal. So an alert whose outcome is uncertain is never followed by a second one about the same
drops or threshold: while it is pending they count as reported, also after a restart, and the
outbox only reconciles it. Once it is found published, the dispatcher writes the
`publication_signalled` of its drops, or the `size_warning` of its threshold, without sending
anything. Dropped in its turn, absent from GitHub, it covers nothing: the next alert reports its
drops again, and the dropped alert with them.

A reconciliation is as precise as the body: devloop's comments, reviews and pull requests carry
times, heads and digests, so two writes with the same body by the same author are not expected. The key applies at the next
start of devloop, like the other keys outside the reloaded ones; `devloop status` and `tick
--dry-run` never use the outbox.

## PR receipt

When a PR goes to `agent:ready-to-merge`, at level 1 or 2 and at level 0, the dispatcher writes
its **receipt** (#135): a comment for the operator who merges, bound to the approved head and to
the promotion, that tells what was asked, who did what with which model and at which cost, what
was verified on which commit, how the findings were closed and how the criteria are covered. It
is written only with a [ledger](#evidence-and-telemetry), before the label, in the comment of the
promotion itself (#338): one dispatcher comment holds the promotion ("Ready for merge") and
its receipt ("Receipt of PR #N"), and ends with the `policy` record of the promotion
followed by the `receipt` record, one marker per line. Their text follows the project's
[language](reference.md#language-of-the-texts) (#634): in Italian "Pronta per il merge" and
"Ricevuta della PR #N"; the content, its digest and the records are the same in every language,
and the advisory review of the head recognises the receipt by its title in either. The receipt
has two forms in it:

- the readable text, under the promotion's and with the dispatcher's [header](#attribution);
- a `receipt` marker, read like the other dispatcher records: only from the dispatcher's
  identity, only in the block of markers that ends the comment, only with a valid structure.
  It records the identity of the
  receipt (`pr`, `issue`, the approved `head`, `base`, the `policy` version, `level`, the number
  of the `promotion` on the PR and the SHA-256 `digest` of its content), the `totals`, the data
  declared `missing`, and `state` (`current` or `superseded`).

**Content.** It comes only from the dispatcher's ledger records and from the markers, never from
text written by agents: no summary, no finding title, no error text of a turn. The one part an
agent declared is the final acceptance map, which the dispatcher recorded in its markers: its
test references and reasons are kept as they are, in the content and in the digest, and shown
only as inert code spans (one line, `|` escaped), so no Markdown, link, mention or HTML of them
renders.

| Section | Source |
|---|---|
| Request | The latest `request` snapshot of the issue |
| Totals | Computed from the sections below (see after the table) |
| Turns | Every `turn` record of the issue (readiness checks, implementation) and of the PR (review, fix, sync): kind, agent, configured and real model, start, outcome, duration, input and output tokens, cost |
| CI and sync events | The `event` records of the PR (`ci_round`, `sync`) |
| Verifications on the approved head | The local `verification` records bound to that commit; every reused verification of the issue and of the PR (#863), the full suite before the promotion included, said not run again, with the comment, the section, the step, the attempt and the time of the run it reuses; and the latest `ci_round` of that head and of the approved round (none at level 0), with each check, its outcome and its duration |
| Rounds and verdicts | The `review` markers: each round with its head and the verdict of each reviewer (`ci` for a CI round) |
| Findings | Every blocking finding ever opened (`round/reviewer/ID`) and who closed it: its owner in a later round, `ci` or `operator` with the author (`finding` records). One closed under the rules [before #110](#markers-written-before-110) has no recorded closer |
| Policy | The policy receipt recomputed for the promotion: level, version, base, head, reasons, required reviewers |
| Acceptance criteria | The latest map: for each entry, the criterion as the issue text states it now (not quoted when someone outside `trusted_users` changed the text), the status, the tests it declares (`file` and `name`) and its reason |
| Merge reservation | Only when an explicit operator merge reservation holds (#1112): the list of reservations (`source`, `ref`, `reason`) from authorized sources, redacted before hashing (`redact.BOUND_FIELDS['receipt']`) and bound into the receipt's content, SHA-256 `digest` and `receipt` marker (`merge_reservations`), with reasons rendered as inert code spans. Absent when no reservation holds, leaving content and digest unchanged |
| Story budget | Only with the [budget envelope](reference.md#budget-envelope) on (#393): the state of the budget of the issue's story as the dispatcher's journal records it when the receipt is built, per dimension (see after the table) |

**Story budget** ("Budget of the story", "Budget della storia" in Italian): with `[budget]
enabled` the content has a `budget` key
and the receipt a section of its own, a table with what is consumed, reserved and available
against the cap of each dimension: the turns in total, per role and per kind of phase, the
dollars of each kind (`metered_usd`, `cli_estimate_usd`) and the time (seconds from the story's
start, with its deadline). Consumed: the turns with a confirmed outcome and the dollars the CLIs
reported; reserved: the turns without a confirmed outcome (running, uncertain or without outcome)
and the part of the reserves no reported cost covers. A dollar value no turn reports is
`not attested` (`non attestato` in Italian), never 0: consumed is `not attested` when no turn
reports one, `at least` (`almeno`) the known sum when some do, with the number of turns that
report none; available is `not attested` while one of them has no reserve either. An issue that belongs to no story says so. With the
budget off the content has no `budget` key and no section: content and digest are the ones
before #393.

**Totals:** the number of rounds (and of those that count against `max_review_rounds`) and of
turns, the summed duration of the turns, the known tokens (input, output, cache read, cache
creation, and the thinking tokens agy reports apart) and the known cost, the number of turns whose cost is not reported and of those with
no token reported. The duration of the verifications is apart: the local tests (ms) and the
checks of the CI on the approved head (s). A value no record attests is `null` in the marker and
`not reported` in the text (`non riportato` in Italian), never 0: a sum of values none of which
is known is `null`.

**Coherence.** Before the promotion the dispatcher builds the receipt and checks it against the
markers. A **contradiction** blocks the promotion: the PR goes to `agent:needs-operator` with an
escalation of class `receipt_conflict` (critical) that lists it, and neither the `promoted`
record nor the receipt is written. These are contradictions:

- the head of the policy receipt is not the approved head (the latest round's, or at level 0
  the promoted one);
- the latest `ci_round` the ledger records for the approved head and round has a state other
  than `pass` or `none`, while the promotion relies on a CI passed or absent;
- the request snapshot names another issue than the PR marker;
- a `fix` or `sync` turn on the PR was run by another agent than the implementer of the PR when
  it started (ADR 0012, P12-6, #834): the one the PR marker names, up to the first
  [change of the implementer](#agent-choice-records), then the one each change chose. A change
  holds from the next fix or sync and is answered at a tick, so the implementer it replaces
  counts up to the dispatcher's comment that answers it, and the one it chooses from its command
  (`at`); without the time of the answer, from the command. A turn without its start counts for
  any implementer of the PR. Or a `review` turn by any implementer of the PR.

**Missing data** does not block: a PR or issue started before #133 or #134 has no snapshot, no
turns, no turn of the implementation, no `ci_round` for the approved head, or no map, and the
criteria cannot be quoted from a text no longer trusted. The receipt lists what is missing
under "Missing historical data" ("Dati storici mancanti") (`missing`: `request`, `turns`,
`implement`, `ci`,
`acceptance_map`, `criteria`) and reconstructs none of it.

**Invalidation.** When the approval is revoked the receipt no longer holds, and its comment is
edited: a warning "Receipt superseded" ("Ricevuta superata" in Italian), in the language of the
moment, with the time and the reason goes before its first title,
and its marker gets `state: superseded`, `superseded_at` and `reason`; the `policy` record of
the promotion in the same comment stays as it is. This happens when a ready PR
is [revoked](#merge-directives-and-record) (a new head, CI running again, the acceptance map or
level 0 that no longer hold), when the recomputed policy receipt is `stale`, when a CI round
fails on a ready PR, when a sync moves the head of a ready PR, and with every escalation that
takes `agent:ready-to-merge` away (the round limit reached by a CI failure, open findings, a
failed action, a lost marker, the level that requires the operator). A new promotion first marks
every receipt still current, whatever revoked it, then writes a new comment, with the
promotion and a receipt with the next promotion number: only the latest promotion's receipt is
`current`. A failed edit at a revocation is logged and marked again at the next promotion; at
the promotion it stops the promotion before its comment and its label, as any `gh` failure.

**One comment per promotion** (#338). When promotion and receipt together exceed the 65 536
characters of a GitHub comment, they are written as two comments, the promotion and then the
receipt, as before #338. The comments written before #338 keep that form and are read as they
are: a promotion with its `policy` record, then a receipt with its `receipt` record, then, after
a merge, a comment of its own with the `merged` record. When devloop merges the PR, the
[`merged` record](#merge-directives-and-record) goes in the comment of the promotion.

**Advisory review** (#369). The opinion of the
[advisory review](guide.md#advisory-review-for-the-operator) of the approved head is a section
of its own, "Advisory review" ("Review consultiva" in Italian): the agent, the head and the
opinion (or that it failed), from
the dispatcher's `advisory` record, never the agent's text. It is in the content, and so in the
digest, only when the head has one: a receipt without it is the one before #369. After the
advisory review the dispatcher edits the current receipt of the same head in place: section,
digest and totals (with the `advisory` turn) recomputed from the ledger, while promotion,
policy record and state stay, and so does the text before the receipt's title. The title is
recognised in every language devloop has, so a receipt published before a change of `language`
is rewritten too, in the language of the moment (#634). A superseded
receipt, or one of another head, is left as it is. Without a current receipt the opinion stays in
the dispatcher's summary, and a later receipt of the same head carries it; no promotion is
written for it. The receipt is edited before the dispatcher's summary: an edit that fails leaves
the summary unwritten, and a later tick edits the receipt again, then writes the summary,
without a new turn. A receipt that cannot hold the section is logged and left as it is: the
summary tells the operator.
