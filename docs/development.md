# Developing devloop

This guide is for anyone who changes this repository, people or agents. It covers the test suite,
the documentation tests, the CI, and the rule that keeps documents in step with the code. For how
devloop runs on its own code, see [How devloop develops itself](self-hosting.md). Agents also follow
[AGENTS.md](../AGENTS.md).

## Setup

devloop (`devloop/`) and `core/` use only the Python standard library, and the tests run without
installing anything. The local SSDLC engine, which needed the requirements of a
`requirements.txt`, left `main` with R1 of [ADR 0007](adr/0007-da-ssdlc-a-devloop.md) and stays
in the tag `ssdlc-engine-final`.

## Running the tests

### The whole suite

```bash
python3 scripts/run-tests.py          # what CI runs
python3 scripts/run-tests.py -j 4     # with 4 worker processes
python3 scripts/run-tests.py test_a.py test_b.py   # only these modules, in parallel
```

`scripts/run-tests.py` runs exactly the tests of `python3 -m unittest discover -s tests`, split
across parallel worker processes. `-j N` sets how many (default: the CPUs the process may run on,
its affinity, #1200; devloop's local tests give it `-j` from the CPUs free at their start). With module
names (`test_<name>.py`) it runs, in the same way, only the tests of
`python3 -m unittest discover -s tests -p <name>` for each of them, and imports no other module:
devloop's local tests run a selection of more than one module like this (#1182), only with a
runner that declares it with the line `ACCEPTS_MODULES = True`: a copy of the runner without it
gets the modules one at a time. The modules
are split slowest first, using the durations of the previous run, kept in
`.devloop/test-durations.json` (ignored by git, like the whole `.devloop/`, #563). A module that took more than 60 seconds in the
previous local run or, when that file has no entry for it, in the versioned `tests/durations.json`
(module and seconds from a full run; a fresh checkout such as CI has only this one) is split by test
class across the processes; a module in neither file stays whole; a module with
`setUpModule`/`tearDownModule` or a custom suite stays whole, and output and failures are still
reported per module. Before starting, it runs `git update-index -q --refresh` once if the root is a
git repository, so the tests' `git status` calls do not rehash every file of a fresh checkout; a
failure there is only reported. The summary at the end gives the total, the slowest
modules, any `stderr` written by a module (such as soft-limit warnings from passing tests, under a
`MODULE STDERR` line) and the output of every failed module, each under a `FAILED MODULE` line;
the exit code is non-zero when a test failed or a worker did not finish.

### A single module

```bash
python3 -m unittest discover -s tests -p 'test_name.py'
```

This form works for every module. `python3 -m unittest tests.test_name` needs `PYTHONPATH=tests`
for the modules that import helpers from `tests/` (`doc_contracts`, `helpers/`, `test_devloop`).
devloop runs a local selection of a single module the same way, and one of more modules with
`scripts/run-tests.py` and their names (see [Local tests](devloop/reference.md#local-tests)).

### Imports in a test file

A test file does not change `sys.path` and does not use `# noqa`: the integrity check of devloop
refuses an added `# noqa`. The modules of `tests/` (the helpers of `helpers/`, `doc_contracts`,
other test modules such as `test_devloop`) are imported directly, at the top of the file, because
`discover`, and so `scripts/run-tests.py`, puts `tests/` first on `sys.path`. The only exceptions
are `tests/test_devloop.py` and `tests/test_devloop_boundary.py`: the CI also runs them as
qualified modules (`python3 -m unittest tests.test_devloop tests.test_devloop_boundary`), where
`tests/` is not on `sys.path`, so they may add it, with the comment that explains why.
`tests/test_test_imports.py` fails when a file of `tests/` has a `# noqa` for E402, or adds to
`sys.path` outside those two files (#960).

### The processes a test stops

A test that checks that a timeout, an abort or a cancellation stopped a process, or a whole
process group, uses `wait_gone` and `wait_group_gone` of `tests/helpers/processes.py`, not
`os.kill(pid, 0)`. Signal 0 still finds a zombie, a process that has ended but is not reaped
yet. In the turn unit of the local tests, the PID 1 of the namespace is `scripts/run-tests.py`,
which adopts the orphans of the tests and reaps the ended ones only once a second, so the zombie
can stay for that time (#1186). The helpers count a zombie as ended, and fail on a process that
is still running. `tests/test_test_processes.py` reproduces that PID 1 with a child subreaper,
without a unit.

The runner reaps those orphans while the suite runs (#1213): without it, a long suite in the
turn unit kept every ended orphan as a zombie until its end, more than a thousand in a sync.
Once a second it looks at its first ended child without reaping it (`waitid` with `WNOWAIT`)
and reaps it only when it is not one of its workers, whose exit status stays with the thread that
waits for it; a worker is started and recorded under the same lock, so one that ends at once is
never taken for an orphan, and the reaper looks, checks and reaps under that lock too, so a worker
waited for and removed by its thread in between is not waited for again. A process still running is left alone, and a check of
`tests/helpers/processes.py` still fails on it. The summary gives the count apart from the tests,
before the `Slowest:` line (`Reaped N processes adopted by the runner, not its workers`), and
their CPU time joins the time of the reaped children of the runner (`cutime` and `cstime` of its
`/proc/<pid>/stat`), as for any reaped child. `tests/test_run_tests.py` runs the runner as a child subreaper on tests
that leave ended orphans, and one still running after a cancellation, and runs the reaper on a
worker removed by its thread while the reaper looks at it.

### The tests of `ops/`

The tests of `ops/` are split by topic into modules `tests/test_ops_*.py`, each under 3 minutes
when run alone (#977): the single module they came from is gone since #1030. The constants, the
functions and the base classes `OpsTestCase`, `DevloopCommandCase` (the devloop command of the
host) and `CheckHostCase` (`check-host.sh`) they share are in `tests/helpers/ops.py`.

A new test of `ops/` that runs Bash derives from one of these bases, directly or through a base
of its module (such as `WakeUpCase` of `tests/test_ops_wait.py`), and does not add a
`skipIf(BASH is None, …)` of its own, on the class or on a method: `OpsTestCase` already skips
when Bash is not installed, and its subclasses inherit the skip. The integrity check of devloop
reports every skip a PR adds (`skip_added`), even a redundant one, and the PR loses a round of
fixes. `tests/test_ops_bash_skip.py` fails when a module `tests/test_ops_*.py` repeats that skip
on a subclass of `OpsTestCase` (#1237).

devloop runs every `tests/test_ops*.py` module locally
for a change under `ops/` or `docs/devloop/roles/` (`[tests.dir_modules]`); by hand, run the one
of the part you changed:

| Module | What of `ops/` it covers | Run it for a change to |
|---|---|---|
| `tests/test_ops_files.py` | The layout of `ops/` (files, `bash -n`, no secrets), the manifests of `ops/github/apps/` and `ops/github/create-apps.html`, the declarative files (units, sudoers, templates), `put_file` and `put_shared_template` of `ops/lib.sh`, the versions of the files shared by the projects of the host, `ops/host/clean-agent-tmp.sh` and the fakes of the host of `OpsTestCase` | A file added to or removed from `ops/`, a manifest, a unit or template, `ops/lib.sh`, `ops/host/clean-agent-tmp.sh`, `tests/helpers/ops.py` |
| `tests/test_ops_migrate_guides.py` | The guides of migration of `ops/host/migrate.md` for R3 on an active host, the paths of devloop and the instance `devloop@devloop` (#563), the move of a key_dir (#582), the steps as root (#490) and the users of the roles per set of apps with the reads of the supervisor (#643), with the paths and the scripts they cite | Those sections of `ops/host/migrate.md`, a path or script of `ops/` or `scripts/` they cite |
| `tests/test_ops_upgrade_guides.py` | The guides of upgrade of `ops/host/migrate.md`: the worktrees without the configuration of the CLIs (GHSA-3xpr-v9h8-27jh), a project with the source at a new tag (#666) with the releases of devloop in the guide, and the retired coordinator (ADR 0013, step 5), with what `ops/README.md`, the guide, the quickstart and the reference say of them | Those sections of `ops/host/migrate.md`, the steps of `ops/README.md` and the parts of `docs/devloop/` they check, a script of `ops/` that could run the files of the coordinator again |
| `tests/test_ops_setup_roles.py` | The setup of the roles with `--dry-run`: `ops/host/setup-devloop.sh`, `ops/host/setup-supervisor.sh` with the wake-up, the watchdog and the monitors of the roles, and `ops/host/setup-agent-user.sh` with the home and the files of the CLIs of the agent user | Those three scripts, `ops/lib.sh` where they read the parameters |
| `tests/test_ops_setup_project.py` | The setup of a project with `--dry-run`: `ops/github/create-apps.sh`, the platform, the `state_dir` and the other parameters of `ops/lib.sh`, the separate source and its launcher, the directory of the repository locks, the paths and the users of a project, the clones of the roles of a private repository, the project devloop of this host (#563) and `ops/host/setup-project.sh` | `ops/github/create-apps.sh`, `ops/host/setup-project.sh`, `ops/lib.sh` where it resolves the parameters, the paths and the clones of a project |
| `tests/test_ops_command_pause.py` | The devloop command of the host, `ops/host/devloop-command` with `ops/host/devloop-command-project`: the choice of the project and the launcher it runs, the pause of the operator and the resume (#685), the maintenance of the host with its expiry and its units (#705), and the roles off by order of the operator (#748) | `ops/host/devloop-command`, `ops/host/devloop-command-project`, the units and the sudoers of the maintenance, `DevloopCommandCase` of `tests/helpers/ops.py` |
| `tests/test_ops_command_role.py` | `devloop role` of the devloop command of the host: the switch of the CLI of a role, its stop and start (#753), the sessions of the roles at the boot of the host (#926) and their periodic restart (#950), with their units and the guides that name the supervisor alone | `ops/host/devloop-command`, `ops/host/devloop-command-project`, `ops/host/devloop-role-boot@.service`, `ops/host/devloop-role-restart@.service` and `.timer` with their drop-ins, `DevloopCommandCase` of `tests/helpers/ops.py` |
| `tests/test_ops_check_host.py` | `ops/host/check-host.sh`: the units of the turns of the host and their probes (#742), the sessions of the roles and their heartbeats (#745), the managed repository (#718) and the clones of the roles (#717), the role apps (#726), the stream of the events, the shared files, the devloop command and the file of the project, and the git of the service (#735) | `ops/host/check-host.sh`, `ops/lib.sh` where it checks the host, `CheckHostCase` of `tests/helpers/ops.py` |
| `tests/test_ops_check_host_clis.py` | `ops/host/check-host.sh`: the CLIs of the roles and of the agent user, with their files, their configuration and their probes, and the agent user: the root of its home (#792), cron and at, its jobs and the shared `/tmp` (#787) | `ops/host/check-host.sh`, `ops/lib.sh` where it checks the agent user, `CheckHostCase` of `tests/helpers/ops.py` |
| `tests/test_ops_check_host_roles.py` | `ops/host/check-host.sh`: the check in read only (#530) and the output without the paths of the host unless `--verbose` (#583), the retired coordinator, and the wake-up, the watchdog, the cleanup of the mailboxes (#707), the monitors, the boot (#926), the periodic restart (#950) and the sentinel (#684) of the roles | `ops/host/check-host.sh`, `ops/lib.sh` where it checks the services of the roles, `CheckHostCase` of `tests/helpers/ops.py` |
| `tests/test_ops_check_host_keys.py` | `ops/host/check-host.sh`: the keys left in a default key_dir (#582), the mailbox and its group (#543), `sudo` and its environment, the keys of the apps with their key_dirs and the ACLs, the service and its units, the paths and the `rest_dir` of the overlay, the repository locks, the projects of a host and the separate source | `ops/host/check-host.sh`, `ops/lib.sh` where it checks the keys, `sudo`, the mailbox and the service, `CheckHostCase` of `tests/helpers/ops.py` |
| `tests/test_ops_wait.py` | `ops/host/role-wait.sh`, the wake-up of the supervisor (#602, #991) with its mailbox, the stream of the events and its cursor (#683), and `ops/host/role-sentinel.sh`, the sentinel of the supervisor at rest (#684) | `ops/host/role-wait.sh`, `ops/host/role-sentinel.sh`, `ops/lib.sh` where they read the parameters and the state of rest |
| `tests/test_ops_mailbox.py` | `ops/host/mailbox.sh`, the script of the mailboxes of the roles (#707) with its prune service and timer, and `ensure_operator_reader` of `ops/lib.sh`, the reader of `to-operator/` (#955) with its section of `ops/host/migrate.md` | `ops/host/mailbox.sh`, `ops/host/devloop-mailbox-prune@.service` and `.timer` with their drop-in, `ops/lib.sh` where it gives `to-operator/` its reader |
| `tests/test_ops_watchdog.py` | `ops/host/role-watchdog.sh`, the watchdog of the supervisor (#602): its notices to the operator and to the mailbox of the supervisor with the alarm of `devloop-role-watchdog-notify@.service` (#744), the rest, the pause, the roles off and the maintenance of the operator, the flags of the roles turned on that the setup publishes (#751) with `ensure_role_flags` of `ops/lib.sh`, and the instances of two projects of the same host | `ops/host/role-watchdog.sh`, `ops/host/role-watchdog-project.conf`, the `watchdog alarm` of the devloop command of the host, `ops/lib.sh` where it publishes the flags of the roles turned on |
| `tests/test_ops_start_role.py` | `ops/host/start-role.sh`, the session of a role in tmux with the CLI and the model of its table (#531): its first message, its start awaited by the heartbeat or the rest (#745), the agent of the host and the sessions of two projects of the same host; and `ops_cli_readiness` of `ops/lib.sh` (#753), whether a CLI is ready for the user of a role, with the trust of Claude Code in its working directory (`ensure_claude_folder_trust`, #745) | `ops/host/start-role.sh`, `ops/lib.sh` where it checks the readiness of the CLIs or trusts the working directory of a role |
| `tests/test_ops_runbooks.py` | The persistent instructions of the roles: `install_role_instructions` of `ops/lib.sh` (#949), the block of the role and of the project in the files of instructions of the CLIs and the hook of Claude Code after a compaction; and the runbooks of the roles in `docs/devloop/roles/` (#531), with the guides, the sections of `ops/host/migrate.md` and the other documents that cite them | A runbook of `docs/devloop/roles/`, `ops/lib.sh` where it installs the instructions of the roles, `ops/README.md` and the sections of `ops/host/migrate.md` on the roles, a file of `ops/` or `docs/devloop/roles/` the other modules do not cover |
| `tests/test_ops_notify_mailbox.py` | The mailbox channel of `devloop notify` on the host (#1050): `ops/host/mailbox.sh` with devloop's user as a sender of `to-operator/` alone, through the rule of sudo of `ops/host/sudoers-supervisor` and without permissions of its own on the mailbox, the envelope written end to end with the script, and the watchdog of the roles with a single delivery, its fallback and Telegram as before; not part of the split of the tests of `ops/` (#977) | `ops/host/mailbox.sh`, `ops/host/sudoers-supervisor`, `ops/host/role-watchdog.sh`, the `watchdog alarm` of the devloop command of the host, `devloop/notify.py` |
| `tests/test_ops_playwright.py` | The browsers of Playwright of the agent user (#1065): `ops/host/playwright-browsers.py` (the version of `playwright-core` from the lockfile, the registry and the verdicts on the cache), the step of `ops/host/check-host.sh` with `[playwright] browsers`, `ops/host/playwright-browsers.sh` with `--dry-run` and its section of `ops/host/migrate.md`; not part of the split of the tests of `ops/` (#977) | `ops/host/playwright-browsers.py`, `ops/host/playwright-browsers.sh`, the step of the browsers of Playwright of `ops/host/check-host.sh` |
| `tests/test_ops_codex_wake.py` | Post-turn wake delivery for the Codex supervisor (#1101, #1114): `ops/host/role-wait.sh --deliver tmux` (detachment, pending events, coalescing, rest-to-active transition, pause/maintenance/stop/roles-off, isolation across two projects on the same user, busy/closed session handling, empty-mailbox period expiry, cursor preservation and recovery), lost-wait and failed-delivery detection in `ops/host/role-watchdog.sh` and `ops/host/check-host.sh`, `ops/host/start-role.sh --verify-delivery` with the wait armed as stdout or without the start identifier reported at once with the exact re-arm (#1170), and the migration sections (including `v0.8.0` tag rollout and its trial on FAD with synthetic messages: single delivery, busy session, re-arm, and the expected difference of its dry-runs against what `ops/host/setup-devloop.sh` writes, #1254) and runbook; not part of the split of the tests of `ops/` (#977) | `ops/host/role-wait.sh`, `ops/host/role-watchdog.sh`, `ops/host/check-host.sh`, `ops/host/start-role.sh`, `ops/lib.sh`, `docs/devloop/roles/supervisor.md`, `ops/host/migrate.md` |
| `tests/test_ops_role_switch_recovery.py` | Recovery and isolation for `devloop role switch` (#1098): backup and restore preserving owner, mode and ACL, per-project serialization via `restart_lock`, operator blocks (pause, maintenance, stop, roles-off, in-progress actions), shared-user separate config session vs truly ambiguous process, attributed new heartbeat and helper-access checks (`ops/host/start-role.sh`, `ops/host/role-wait.sh`, `ops/lib.sh`), durable switch state, single explicit retry (`role retry`), verified rollback (`role rollback`) and both-profiles-blocked reporting, plus docs and migration section; not part of the split of the tests of `ops/` (#977) | `ops/host/devloop-command`, `ops/host/start-role.sh`, `ops/host/role-wait.sh`, `ops/lib.sh`, `ops/README.md`, `ops/host/migrate.md` |
| `tests/test_ops_supervisor_effort.py` | Per-project explicit supervisor effort in `devloop role switch|status|retry|rollback` and `ops/host/start-role.sh` (#1117): model-only and effort-only switches, profile compatibility checks, requested/effective profile and config-origin reporting (including unknown effective effort when unattested by the CLI), two projects sharing the same supervisor user and isolated retry/rollback, plus docs and migration section; not part of the split of the tests of `ops/` (#977) | `devloop/config.py`, `ops/host/devloop-command`, `ops/host/start-role.sh`, `ops/lib.sh`, `ops/README.md`, `ops/host/migrate.md`, `docs/devloop/reference.md`, `docs/devloop/guide.md` |
| `tests/test_ops_supervisor_profiles.py` | Per-project preset supervisor profiles (`ordinary`, `escalation`) and quick selection in `devloop role profile|select|status|retry|rollback` and `ops/host/start-role.sh` (#1118): separate profile definition vs quick selection, selection of both presets and custom configurations, unsupported profiles refused before mutation, requested/effective/origin diagnostics, two projects sharing the same supervisor user, isolated retry/rollback of the selected project alone, plus docs and migration section; not part of the split of the tests of `ops/` (#977) | `devloop/config.py`, `ops/host/devloop-command`, `ops/host/start-role.sh`, `ops/README.md`, `ops/host/migrate.md`, `ops/host/config.local.toml.example`, `docs/devloop/reference.md`, `docs/devloop/guide.md` |
| `tests/test_ops_tmux_groups.py` | The stop of `ops/host/start-role.sh` before the start of the supervisor when the new session would not access its mailbox or heartbeat, probed in the context it will be born in (`ops_role_session_access` of `ops/lib.sh`, with `tmux run-shell` in the tmux server the role user already has, #1169): the difference between the configured groups and those of the process (`ops_tmux_stale_groups`) when the server lacks the group of the mailbox, the remedy of the permissions when it has it or there is no server, an access granted despite stale groups, the probe without result, the remedies of `ops/host/migrate.md`, no value of the host in the texts, and the ordinary restart; it reuses the host of `StartRoleCase` of `tests/test_ops_start_role.py`; not part of the split of the tests of `ops/` (#977) | `ops/host/start-role.sh`, `ops/lib.sh` where it probes the access of the new session of a role and reads the groups of its tmux server |
| `tests/test_ops_compact_trial.py` | The isolated trial of the roles after a compaction (#1197): `ops/host/compact-trial.sh`, whose trial session has the user, the CLI, the model and the options that `ops/host/start-role.sh --dry-run supervisor` gives, with its own read-only copy of the runbooks, persistent instructions from the model of #949, the hook of `role_compact_hook`, a synthetic file outside, a mailbox and a heartbeat of the trial; the record of the correspondence without the values of the host, the refusal of a trial inside or above the operative paths or without the launch of #1001, `--dry-run`, the check after the trial (the heartbeat of the trial, the copy intact, the heartbeat and the mailbox of the role without the trial), the cleanup, and its section of `ops/host/migrate.md`; the real trial stays out of the fixtures; it reuses the host of `StartRoleCase` of `tests/test_ops_start_role.py`; not part of the split of the tests of `ops/` (#977) | `ops/host/compact-trial.sh`, `ops/host/start-role.sh`, `ops/lib.sh` where it writes the persistent instructions and the hook of the roles, the section of `ops/host/migrate.md` on the trial |
| `tests/test_ops_watchdog_restart.py` | The watchdog of the roles at a restart of the supervisor (#1171), on a fixture of the restart: the start of `start-role.sh` recorded by `ops/host/role-wait.sh` with a wake delivered and a failed delivery, the wakes and failures of the session of before that open no episode on the new one, in the normal wait and at rest, those of the current session still told with their key, and the switch to the backend `mailbox` before `devloop run` publishes it, with one write in `to-operator/`, the same key after the interval of `[notify]` and the fallback after a real failure; it reuses the helpers of `RoleWatchdogTests` of `tests/test_ops_watchdog.py` and `WakeUpCase` of `tests/test_ops_wait.py`; not part of the split of the tests of `ops/` (#977) | `ops/host/role-watchdog.sh`, `ops/host/role-wait.sh` where it records the deliveries, the `watchdog alarm` of the devloop command of the host, `ops/lib.sh` where it reads the deliveries and their start |
| `tests/test_ops_interactive_wait.py` | The monitor of the supervisor kept active during an interactive question (#1217): the sequence of a wake delivered, an interactive question of the CLI, new events, the question cancelled and the resume, with `ops/host/role-sentinel.sh` that records the events and the messages after a delivery not yet taken in charge in `rest/supervisor.pending` without consuming them, `ops/host/role-wait.sh` that gives them all at the resume, `ops/host/role-watchdog.sh` that tells the active monitor from the session with one notice per delivery, `ops/host/check-host.sh` that reads the interactive wait on the pane, and no key sent to the session; a failed delivery, the sentinel not active, the pause, the rest and `heartbeat/` out of reach of the sentinel; it reuses `CheckHostCase` of `tests/helpers/ops.py`, through `RolesFixture`, a base without tests; not part of the split of the tests of `ops/` (#977) | `ops/host/role-sentinel.sh`, `ops/host/role-watchdog.sh`, `ops/host/check-host.sh` where it checks the sessions of the roles, `ops/lib.sh` where it reads the deliveries, the record of the sentinel and the pane of a session |
| `tests/test_ops_sentinel_restart.py` | The surveillance of the supervisor at rest across a restart of the sentinel and of the watchdog (#1233): the events written while `ops/host/role-sentinel.sh` was down wake the supervisor at rest after its restart, a round stopped in its middle (a `SIGKILL` of its process group, as systemd at the `WatchdogSec=`) loses no wake, since its cursor advances only at the end of the round, the events stay deliverable from the cursor of the supervisor by `ops/host/role-wait.sh`, and `ops/host/role-watchdog.sh` tells the sentinel not active during its restart, sees the rest again after it, and loses no notice when a check of its own is stopped before it saves its state; it reuses `RolesFixture` of `tests/test_ops_interactive_wait.py`; not part of the split of the tests of `ops/` (#977) | `ops/host/role-sentinel.sh` where it reads and confirms its cursor, `ops/host/role-watchdog.sh` where it checks the sentinel and saves its state, `ops/host/role-wait.sh` where it gives the events of its cursor |
| `tests/test_ops_agy_residue.py` | The residue of the probe of agy in `ops/host/check-host.sh` (#1130): absent before the probe, the empty directory `persistent_terminals` is created by check-host as the agent user on a name of its own, its identity recorded there and put in place with `mv -n`, and, still the same and empty after the probe, moved aside with an atomic rename, checked there and removed; what was there before, what the probe leaves not empty, and what another process creates or replaces during the probe, between check-host's creation and its record of the identity, or between its last check and its rmdir (a concurrent process independent of the fake CLI, with shims of `stat`, `mv` and `rmdir` that pause) stays for the isolation check, put back with `mv -n` when check-host moved it, and `--dry-run` and `--read-only` create or remove nothing; not part of the split of the tests of `ops/` (#977) | `ops/host/check-host.sh` where it probes agy, the section of `ops/host/migrate.md` on the residue of the probe of agy |
| `tests/test_ops_tmp_names.py` | The filters of the lines of `ops/host/check-host.sh` in the tests, independent of the random name of the temporary directory (#1220): the tests of `tests/test_ops_check_host_keys.py` on sudo and on a key run unchanged on a directory whose name contains `sudo` or `sudoers` (`tmp_prefix` of `OpsTestCase`); not part of the split of the tests of `ops/` (#977) | `tests/helpers/ops.py` where it creates the temporary directory or filters the errors of check-host, the filters of the lines in `tests/test_ops_check_host_keys.py` |
| `tests/test_ops_maintenance_rewrite.py` | The rewrite of the maintenance of the host under a wait that reads it (#1235): an empty file, the instant of the truncation of `Path.write_text`, is no maintenance for `ops_maintenance` of `ops/lib.sh`, and the file rewritten by `write_maintenance` of `tests/helpers/ops.py`, a temporary renamed over it as `put_maintenance` of `ops/host/devloop-command` does, is never missed by a reader in a loop; not part of the split of the tests of `ops/` (#977) | `write_maintenance` and `host_maintenance` of `tests/helpers/ops.py`, `ops_maintenance` of `ops/lib.sh`, `put_maintenance` of `ops/host/devloop-command` |
| `tests/test_ops_bash_skip.py` | That no module `tests/test_ops_*.py` repeats the `skipIf(BASH is None, …)` of `OpsTestCase` on a class that derives from it, through the bases of the same module and those imported from `tests/helpers/ops.py` and the other modules, or on a method of such a class (#1237); not part of the split of the tests of `ops/` (#977) | A test class of `ops/` or its skip, `OpsTestCase` of `tests/helpers/ops.py` |
| `tests/test_ops_candidate_guide.py` | The section of `ops/host/migrate.md` that qualifies a candidate of the wait on the limit of the API before a tag (#1259): the names of the parameters only and no value of a host, read-only commands with the dry-run of `ops/host/setup-devloop.sh` and `ops/host/setup-supervisor.sh`, the PRs it needs and the reference commit, the modules of the tests of the check (`tests/test_devloop_api_limit_rollout.py` first), with the expected failures of the first two as the section names them, the link to the procedure of the tag (#666), and its commands run as they are on a candidate in a temporary repository; not part of the split of the tests of `ops/` (#977) | That section of `ops/host/migrate.md`, the modules of tests it runs, the scripts it runs with `--dry-run` |
| `tests/test_ops_apply_params.py` | The install record of `ops/lib.sh` and `ops/host/apply-params.sh` (#740) | `ops/host/apply-params.sh`, the setup scripts that record what they install |
| `tests/test_ops_inventory.py` | That the modules split from the single module of the tests of `ops/`, and no other, define exactly the test methods of `tests/fixtures/ops-tests-inventory.txt`, those of that module before the split: a method moved to another class or module is the same, one removed, renamed or added fails it | Any change to those modules |

### The engine is not on `main`

The engine's checks (the isolated recovery gate, the Docker smoke tests, the test of the writer
gate holder) left with it (ADR 0007, R1). `tests/test_engine_removed.py` checks that no file of
the engine is left, that no test imports it, and that `devloop/`, `core/`, `ops/` and `scripts/`
name no path of it; the engine's paths are listed once, in `tests/helpers/engine.py`.

## Documentation tests

Three kinds of test read the documentation. All are part of the suite and run like any other
module.

- **Links** (`tests/test_doc_links.py`): relative links, anchors and repository paths cited in
  `README.md`, `AGENTS.md` and every page under `docs/` must resolve. An anchor must match a
  heading of the target page, with GitHub's slugs. A path in inline code is checked when it starts
  with `devloop/`, `scripts/`, `core/`, `docs/` or `tests/`, or names a `*.py` file at the root.
  External links and fenced code blocks are skipped; to skip an intentional example, put
  `<!-- doc-links: ignore -->` on the line before it. The ADRs are records of their time: in
  `docs/adr/` a link or a path that names the engine that left `main` (ADR 0007, R1) is history,
  not a broken reference; anywhere else it is broken. The allow-list of known broken references is
  empty, and adding an entry needs a review.
- **Contracts** (helpers in `tests/doc_contracts.py`, used by several `test_*.py` modules): a
  contract checks that the documentation states a real limit or non-guarantee of the system. It
  matches normalized phrases (case, inline code and emphasis markers and whitespace do not count),
  not exact formatting. `user_facing_docs()` is the README plus every page under `docs/` reachable
  from it through relative links, so a contract keeps passing when a page moves, as long as it
  stays linked; a page that nothing links does not count. `plan_section()` reads one section of a
  page, for a check bound to that section.
- **Sizes**, in words as `wc -w` counts them ([ADR 0009](adr/0009-documentazione-audit-e-limiti-di-crescita.md#45-il-limite-doppio-del-readme)):
  `tests/test_readme_structure.py` for the README and `docs/self-hosting.md`, and
  `tests/test_adr_limits.py` for the ADRs. A document over its soft limit passes with a warning
  line, over its hard limit fails. A new ADR has the dual limit of
  [section 4.6](adr/0009-documentazione-audit-e-limiti-di-crescita.md#46-quando-serve-un-adr-e-comè-fatto);
  the ADRs 0001-0012 have their size of 2026-12-03 as a ceiling, which a PR can only lower.

When you move or rename a page, keep it reachable from the README and keep the phrases its
contracts require; `tests/test_readme_structure.py` fails when a page under `docs/` or
`docs/devloop/` is not reachable.

## CI

Two workflows run on pushes to `main` and on pull requests against it:

| Workflow | Runs | When |
|---|---|---|
| `.github/workflows/test.yml` | The whole suite with `scripts/run-tests.py`, and checks that it ran as many tests as the discover finds. Its job `Unit Tests (Python 3.12)` is the check the ruleset of `main` requires (`ops/github/ruleset-main.json`). The job `Unit Tests (Python 3.11)` runs the same suite on the minimum supported version, and the ruleset does not require it. Another job, `Isolated A5 Recovery Benchmark`, ran the engine's recovery gate: it left with the engine (ADR 0007, R1), and the operator removes it from the workflow and from the required checks | Always |
| `.github/workflows/devloop.yml` | `python3 -m unittest -v tests.test_devloop tests.test_devloop_boundary` on Python 3.12, **without** installing the requirements: devloop must keep working with the standard library alone | Only when the change touches `devloop/`, `tests/test_devloop*.py` or the workflow itself |

The minimum supported version is Python 3.11 (#736): the code must keep working on it, for
example `shutil.rmtree` with `onerror` where 3.12 added `onexc`. `test.yml` runs the suite on
Python 3.12 and on Python 3.11, with the job `Unit Tests (Python 3.11)`, which the ruleset of
`main` does not require; `devloop.yml` stays on Python 3.12.

The devloop workflow is fast feedback, not a replacement: the whole suite, devloop tests
included, still runs in `test.yml`. devloop never pushes changes under `.github/`
(`protected_paths`, see [GitHub identities](devloop/reference.md#github-identities)): a workflow
pushed to a branch would run in CI before anyone reviewed it, so changes to the workflows are the
operator's. A CI failure in modules unrelated to the PR may be re-run once instead of becoming a
round (see [CI failures not pertinent to the PR](devloop/reference.md#ci-failures-not-pertinent-to-the-pr)).

## Documents follow the code

`[docs.map]` (#203) maps code paths to the documents that describe them. Since ADR 0006, R3 it is
in devloop's own [project file](devloop/reference.md#project-file), on the host: its example in
the repository is `ops/host/devloop/project.toml`, which a PR changes and the operator copies to the
host. A key is a directory ending in `/` (every file under it) or a single file; the entries that
cover a file add up. The rule for a change:

- **Who changes a mapped file updates its documents** when the behaviour they describe changes, in
  the same PR. devloop lists the mapped documents in the implement and fix prompts.
- **A reviewer reports a documented behaviour changed without its document as a blocking finding.**
- A file that no entry covers asks for no document.

Its format, checks and prompts are in [Documentation map](devloop/reference.md#documentation-map).

## The pinned controller

devloop develops itself from a pinned, read-only copy of one commit of `origin`, never from the
checkout it modifies. See [How devloop develops itself](self-hosting.md) for the pinned controller,
automatic pins after merges, review and path safeguards, host configuration, and limits.

## Contributing

- Agents contributing to this repository follow [AGENTS.md](../AGENTS.md).
- [devloop](devloop/guide.md) dispatches issues labelled `agent:ready` to an implementer agent and
  an independent reviewer agent, up to a PR that a human merges (devloop merges only when the
  operator enables a merge mode). Its markers and records are described in the
  [protocol](devloop/protocol.md).
- The structure of the documentation is decided in
  [ADR 0003](adr/0003-struttura-della-documentazione.md).
