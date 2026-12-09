<!-- devloop-role-instructions begin @ROLE@ @REPO@ (#949): written by ops/host/setup-@ROLE@.sh; a rerun of it replaces this block, the rest of the file stays -->
## devloop: the role @ROLE@ for @REPO@

These lines apply only to the session of the role "@ROLE@" of devloop for @REPO@, started by
ops/host/start-role.sh in the working directory @ROLE_DIR@. Any other session ignores them.

- Your instructions are the runbook of your role, the first message of your session. Its stable
  copy, installed by the setup of your role, is @RUNBOOK@.
- After a compaction of your context, or whenever you do not remember the runbook exactly (its
  rules, exceptions and formats), read that copy again, whole, before your next action: a summary
  of it is not enough. Then go on as its section "After a compaction" says.
- You serve only @REPO@. Never use a command or take a decision that the runbook reserves to the
  operator, never change your own CLI, never push, never merge outside devloop, never print a
  token, never publish a detail of the host (the section "Prohibitions" of the runbook).
<!-- devloop-role-instructions end @ROLE@ @REPO@ -->
