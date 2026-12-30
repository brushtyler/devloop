"""The notices of the queue to the operator (#1051, child B of #1048): four conditions of the
dispatcher, told with ``devloop notify`` and the envelope of the mailbox (``notify.Notice``).

- **The stopped queue** (``QUEUE_STOPPED``): ready issues that may start (``startable``: not
  blocked by a label, an open prerequisite, a dependency cycle or a merged PR, and admitted) and
  no turn nor PR in progress (no action planned or running, no issue being worked on, no open
  PR), for ``[notify] queue_stopped_minutes`` (``config.QUEUE_STOPPED_MINUTES``, 2 hours). The
  condition holds from the first tick that sees it, in ticks not farther apart than the longer
  of the threshold and ``QueueNotices.gap`` (twice the wait of the loop between two ticks,
  ``gap_for``): a loop stopped longer (a pause, a restart) starts the count again, while the
  normal wait of the loop never does, however short the threshold.
- **The cap of the authorizations of the supervisor** (``AUTHORIZATION_CAP``): a ready issue
  the supervisor opened and authorized, refused because its authorizations of the UTC day
  reached ``[delegations] max_authorizations_per_day``. It lasts until the authorizations of
  the day are again below the cap in force (the operator raised it) or the UTC day ends; it
  unblocks by itself at midnight UTC. At most ``[notify] authorization_cap_notices_per_day``
  (``config.AUTHORIZATION_CAP_NOTICES``, 1) notices of activation and reopening per UTC day and
  project, however many issues are refused; the resolution is always sent, outside that limit
  (the default accepted on #1051).
- **The blocked backlog** (``QUEUE_BLOCKED``, #1127): no turn in progress nor ready issue that
  may start, while admitted work waits blocked (``blocked_backlog``): ready issues held by a
  label, a prerequisite, a dependency cycle or a merged PR, implementations that keep
  agent:working while they wait for their prerequisites or the base branch
  (``waiting_implementations``), issues escalated to the operator or to the supervisor, pull
  requests on hold. The notice names that work with its reasons, for the supervisor to split
  out the independent part or unblock it. It holds for the threshold of the stopped queue and
  with its count across the ticks (the default accepted on #1127); the pause of the operator
  and the maintenance of the host are no such block. At most one notice per UTC day for the
  same block (the same work with the same reasons): a reopening of that block on the same day
  is a new episode in the state, told by a line in the log alone, as its resolution. A block
  that changes while its episode is open ends that episode (its resolution) and opens a new one
  at once, told within the same limit. A block that the saturation of the queue tells is not
  told here too.
- **The saturation of the queue** (``QUEUE_SATURATED``, #1156), the only urgent condition
  (``URGENT``): admitted work that would start or move on without a common block, impeded by it
  (``saturation``): ready issues that ``max_parked_prs``, or ``max_open_prs`` held by PRs that
  do not move on, do not let start, and the PRs that wait on the same CI cause of their
  escalation (the artifact quota of #1146) or on a CI only in the queue of GitHub Actions. A PR
  whose CI runs is neither impeded nor movement, and a single start or restart does not end the
  block of the others: begun, it lasts while any work stays impeded by its cause. Each block is
  identified by the project and its cause (``CAUSES``: the limit, or the verified CI cause, a
  log missing kept apart as a cause to verify), with its own episode after
  ``queue_stopped_minutes``, counted as the stopped queue; at most one notice per UTC day for
  the same cause, and its activation and resolution are also lines of the stream of the events
  (``publish``), which wakes the supervisor. The pause and the maintenance end it. The action
  of a limit offers, after the remedies of the PRs that hold it, its temporary raise
  (``capacity_remedy``, #1180): ``/devloop capacity`` when the delegation is usable, else the
  hot change of the overlay reserved to the operator, and whether the raise alone is enough.

Each condition has **episodes**: an episode opens when the condition is told (its activation,
or its reopening when the previous episode of the same condition began on the same UTC day),
and closes with its resolution, a distinct event. While nothing changes nothing is sent again:
the age of the condition alone never repeats the notice. A reopening is a new episode in the
state also when the daily limit suppresses its notice. The state is ``STATE_FILE`` in the
state_dir, written at each change; one that cannot be read starts again, with a line in the
log. No condition mentions anyone nor uses an external channel: the notices are sent only
with ``[notify] backend = "mailbox"`` (``CHANNEL``); with another backend each event is a line
of the log alone, as the reminders of ``waits`` (#1052).
"""

import hashlib
import json
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .i18n import Catalog
from .notify import ACTIVATION, MAILBOX, REOPENING, RESOLUTION, Notice, tell
from .planning import full_hold, parked, pr_counts

STATE_FILE = 'queue-notices.json'
QUEUE_STOPPED = 'queue-stopped'
AUTHORIZATION_CAP = 'authorization-cap'
QUEUE_BLOCKED = 'queue-blocked'
QUEUE_SATURATED = 'queue-saturated'
# The conditions of the queue whose notices are urgent (#1156): the others are ordinary.
URGENT = frozenset({QUEUE_SATURATED})
# The causes of a saturation of the queue (#1156, ``saturation``): the capacity limits, and the
# CI causes of the ``ci_infrastructure`` escalations (``PullRequest.ci_block``), each the
# identity of its block. A log missing (``ci_log_missing``) is a cause still to verify, kept
# apart from the verified ones.
MAX_PARKED = 'max-parked-prs'
MAX_OPEN = 'max-open-prs'
CI_CAUSES = {'ci_artifact_quota': 'ci-artifact-quota', 'ci_infrastructure': 'ci-infrastructure',
             'ci_log_missing': 'ci-unverified'}
# A CI of the head that only waits in the queue of GitHub Actions, no check of it running
# (``ci_queued``): no movement, a cause of its own, read from the checks (#1156).
CI_QUEUED = 'ci-queued'
CAUSES = (MAX_PARKED, MAX_OPEN, *CI_CAUSES.values(), CI_QUEUED)
# The keys of the capacity limits of the causes, those ``/devloop capacity`` takes (#1180).
CAPACITY_KEYS = {MAX_PARKED: 'max_parked_prs', MAX_OPEN: 'max_open_prs'}
# The states of a check run that waits to start (``github.normalize_checks`` keeps the status of
# a check run not completed as its ``conclusion``): not ``in_progress``, nor the ``pending`` of a
# commit status, which may be running.
QUEUED = frozenset({'queued', 'waiting', 'requested'})
UNVERIFIED = frozenset({'ci-unverified'})
# The only backend of ``[notify]`` the notices are sent on (#1051: no external channel).
CHANNEL = MAILBOX
# How many issues a notice names.
SHOWN = 10
# The wait of ``devloop run`` between two ticks without news (``runloop.IDLE_TIMEOUT``, its
# default ``--idle-timeout``).
IDLE_TIMEOUT = 900

TEXTS = Catalog(
    en={
        'stopped_what': 'the queue: {count} ready issues ({issues}) and no turn nor PR in progress',
        'stopped_action': ('find why no ready issue starts (`devloop status`, the log of the '
                           'loop: a capacity limit, the roles at rest, a label) and remove the '
                           'cause'),
        'stopped_actor': 'the operator',
        'stopped_text': ('The queue is stopped since {since}: {count} ready issues ({issues}) '
                         'and no turn nor PR in progress for more than {minutes} minutes. '
                         'devloop does not know whether it starts again by itself: see '
                         '`devloop status` and the log of the loop.'),
        'stopped_resolved': ('The queue moves again: the stop that began at {since} is over '
                             '({why}).'),
        'why_active': 'a turn or a PR is in progress',
        'why_empty': 'no ready issue waits any more',
        'cap_what': ('the start of the ready issues opened and authorized by the supervisor '
                     '(refused: {issues})'),
        'cap_action': ('`{label}` of a trusted user on {issues}, or the operator raises the cap '
                       '(`[delegations] max_authorizations_per_day_until`)'),
        'cap_actor': 'a trusted user (`trusted_users`), or the operator for the cap',
        'cap_at': 'at midnight UTC ({at})',
        'cap_text': ('The authorizations of the supervisor of {day} (UTC) reached their daily '
                     'cap, {cap} (`[delegations] max_authorizations_per_day`): the ready issues '
                     'it authorized are refused ({issues}) and do not start. The count starts '
                     'again at midnight UTC; a trusted user may add `{label}` at any time. At '
                     'most {limit} such notices per UTC day.'),
        'cap_resolved': ('The cap of the authorizations of the supervisor no longer stops the '
                         'queue ({why}).'),
        'why_day': 'a new UTC day',
        'why_raised': 'the authorizations of the day are below the cap in force',
        'blocked_what': ('the queue: no turn in progress nor ready issue that may start, and '
                         '{count} admitted items blocked ({items})'),
        'blocked_action': ('examine the blocked work: split out the part that does not depend '
                           'on the block, or unblock it (the prerequisite, the decision, the '
                           'escalation, the hold)'),
        'blocked_actor': 'the supervisor, or the operator for a decision reserved to them',
        'blocked_text': ('No turn is in progress and no ready issue may start since {since}, '
                         'for more than {minutes} minutes, while {count} admitted items wait '
                         'blocked: {items}. Examine them to split out the independent work or '
                         'to unblock them; devloop changes no label, priority nor decision. At '
                         'most one such notice per UTC day for the same block.'),
        'blocked_resolved': ('The blocked backlog no longer stops the queue: the block that '
                             'began at {since} is over ({why}).'),
        'why_moving': 'a turn or a PR is in progress, or a ready issue may start',
        'why_no_backlog': 'no blocked work waits any more',
        'why_intentional': 'the pause of the operator or the maintenance of the host',
        'reason_label': '{detail}',
        'reason_blocked': 'blocked by {detail}',
        'reason_base': 'its implementation waits for the base branch to move past {detail}',
        'reason_cycle': 'dependency cycle {detail}',
        'reason_merged': 'resolved by the merged PR {detail}',
        'reason_escalated': 'escalated, {detail}',
        'reason_hold': 'on hold, {detail}',
        'reason_parked': 'waits for the merge of the operator',
        'why_saturated': 'the saturation of the queue tells it (`queue-saturated`)',
        'saturated_what': ('the queue: {count} admitted items impeded by {cause} ({items}); '
                           'held by {holders}'),
        'saturated_text': ('URGENT: since {since}, for more than {minutes} minutes, {count} '
                           'admitted items that would start or move on without a common block '
                           'are impeded: {items}. Cause ({verified}): {cause}, held by '
                           '{holders}. First next authorized action: {action} ({actor}). It '
                           'ends when {exit}. The independent work and the remedy of the cause '
                           'enter the queue by the policy in force (a `priority:high` issue '
                           'starts past `max_parked_prs`); devloop changes no limit, review, CI, '
                           'label nor decision. At most one such notice per UTC day for the same '
                           'block.'),
        'saturated_resolved': ('The saturation of the queue by {cause} that began at {since} is '
                               'over ({why}).'),
        'saturated_event': ('{notice} ({event}) urgent since {since}: {count} items impeded by '
                            '{cause} ({verified}): {items}; next: {action} ({actor}); ends when '
                            '{exit}'),
        'saturated_event_resolved': ('{notice} ({event}): the saturation by {cause} is over '
                                     '({why})'),
        'why_cleared': ('no work is impeded by that block any more, or the block no longer '
                        'stops it'),
        'verified': 'verified',
        'to_verify': 'to verify',
        'no_holders': 'no PR',
        'cause_max-parked-prs': 'the limit `max_parked_prs` ({held}/{limit} PRs parked)',
        'cause_max-open-prs': ('the limit `max_open_prs` ({held}/{limit} PRs open, held by PRs '
                               'that do not move on)'),
        'cause_ci-artifact-quota': ('the artifact storage quota of GitHub Actions (the refusal '
                                    'of the upload after the steps ran)'),
        'cause_ci-infrastructure': 'a CI that did not run for the infrastructure',
        'cause_ci-unverified': 'a CI failure whose log is missing',
        'cause_ci-queued': ('a CI that only waits in the queue of GitHub Actions, no check of '
                            'it running'),
        'action_max-parked-prs': ('merge or close the parked PRs, or answer their escalations '
                                  '(`devloop status`)'),
        'action_max-open-prs': ('answer the escalations of the PRs that hold the slots, or hand '
                                'them to the operator'),
        'action_ci-artifact-quota': ('free the artifact storage of GitHub Actions of the '
                                     'repository (old artifacts) or raise its quota, then '
                                     '`/devloop retry` on the PRs'),
        'action_ci-infrastructure': ('verify the runners of GitHub Actions, then `/devloop '
                                     'retry` on the PRs'),
        'action_ci-unverified': ('read the logs of the failed jobs to verify the cause, then '
                                 '`/devloop fix` with the log or `/devloop retry`'),
        'action_ci-queued': ('verify why the runs of GitHub Actions of the heads do not start '
                             '(the runners, the concurrency, the minutes of the account) and '
                             'remove the cause'),
        'actor_max-parked-prs': 'the operator',
        'actor_max-open-prs': 'the supervisor, or the operator for a decision reserved to them',
        'actor_ci-artifact-quota': 'the operator',
        'actor_ci-infrastructure': 'the operator',
        'actor_ci-unverified': 'the supervisor',
        'actor_ci-queued': 'the operator',
        'exit_capacity': ('no admitted work waits for the limit any more, or the limit no longer '
                          'stops it; a single start is not the end'),
        'exit_ci': ('no PR waits on that cause any more (its CI runs again) and no admitted '
                    'work waits for the slots it holds; a single restart is not the end'),
        'slots_max-parked-prs': ('the slots of the parked PRs (`max_parked_prs`, apart from those '
                                 'of the PRs in progress)'),
        'slots_max-open-prs': ('the slots of the PRs in progress (`max_open_prs`, apart from '
                               'those of the parked PRs; the PRs that hold them stay where they '
                               'are)'),
        'remedy_delegated': ('or a temporary raise of {slots}: `/devloop capacity {setting} '
                             '<value> <duration> <reason>` as the first line of a comment on '
                             'the issue of the summary #{issue}, the value from {low} to {cap} '
                             '(the cap of the delegation), the duration up to {hours}h from '
                             'when it is written, with the analysis of the causes in the '
                             'reason, within the daily cap of the grants ({grants}/{daily} '
                             'today){replaces}; at its end the next tick plans with the '
                             'configured value again; {effect}'),
        'remedy_operator': ('or, the delegation `capacity` not usable ({why}), a temporary raise '
                            'of {slots} reserved to the operator: `{setting}` in the overlay, '
                            'read again before each tick without a restart, to the least value '
                            'that lets the work start ({low} at least) and for a time fixed in '
                            'advance, then the previous value back at that time (the overlay '
                            'has no expiry of its own){prevails}; {effect}'),
        'replaces_grant': ', replacing the grant in force (`{setting}` = {value} until {until})',
        'prevails_grant': ('; the grant in force (`{setting}` = {value} until {until}) prevails '
                           'over the overlay, whatever its value: the change applies only at '
                           'the end of the grant, or once the operator turns `[delegations] '
                           'capacity` off, which revokes the grants of every key'),
        'remedy_actor': '{actor}; for the raise: {who}',
        'who_delegated': 'the supervisor or a trusted user',
        'who_operator': 'the operator',
        'unusable_off': '`[delegations] capacity` is off',
        'unusable_mode': 'the merge mode is `{mode}`, not `auto`',
        'unusable_cap': ('the least value that lets the work start, {low}, is over the cap of the '
                         'delegation, {cap}'),
        'unusable_daily': 'the grants of today reached the daily cap, {daily}',
        'unusable_grants': 'the grants of today cannot be read',
        'effect_enough': ('with it the impeded issues may start: no other limit nor block of the '
                          'queue stops them now'),
        'effect_short': 'alone it does not end the block: {others}',
        'bottleneck_max-open-prs': ('the slots of the PRs in progress are full too '
                                    '(`max_open_prs`, {held}/{limit})'),
        'bottleneck_cause': 'the queue is saturated by `{cause}` too, which no raise removes',
    },
    it={
        'stopped_what': ('la coda: {count} issue pronte ({issues}) e nessun turno né PR in '
                         'corso'),
        'stopped_action': ('trovare perché nessuna issue pronta parte (`devloop status`, il log '
                           'del ciclo: un limite di capacità, i ruoli a riposo, una label) e '
                           'togliere la causa'),
        'stopped_actor': 'l\'operatore',
        'stopped_text': ('La coda è ferma dalle {since}: {count} issue pronte ({issues}) e '
                         'nessun turno né PR in corso da più di {minutes} minuti. devloop non sa '
                         'se riparte da sola: vedere `devloop status` e il log del ciclo.'),
        'stopped_resolved': ('La coda si muove di nuovo: il fermo iniziato alle {since} è finito '
                             '({why}).'),
        'why_active': 'un turno o una PR è in corso',
        'why_empty': 'nessuna issue pronta aspetta più',
        'cap_what': ('l\'avvio delle issue pronte aperte e autorizzate dal supervisore '
                     '(rifiutate: {issues})'),
        'cap_action': ('`{label}` di un utente fidato su {issues}, oppure l\'operatore alza il '
                       'tetto (`[delegations] max_authorizations_per_day_until`)'),
        'cap_actor': 'un utente fidato (`trusted_users`), o l\'operatore per il tetto',
        'cap_at': 'alla mezzanotte UTC ({at})',
        'cap_text': ('Le autorizzazioni del supervisore del {day} (UTC) hanno raggiunto il '
                     'tetto giornaliero, {cap} (`[delegations] max_authorizations_per_day`): le '
                     'issue pronte che ha autorizzato sono rifiutate ({issues}) e non partono. '
                     'Il conteggio riparte alla mezzanotte UTC; un utente fidato può mettere '
                     '`{label}` in ogni momento. Al più {limit} avvisi così per giorno UTC.'),
        'cap_resolved': ('Il tetto delle autorizzazioni del supervisore non ferma più la coda '
                         '({why}).'),
        'why_day': 'un nuovo giorno UTC',
        'why_raised': 'le autorizzazioni del giorno sono sotto il tetto in vigore',
        'blocked_what': ('la coda: nessun turno in corso né issue pronta che possa partire, e '
                         '{count} lavori ammessi bloccati ({items})'),
        'blocked_action': ('esaminare il lavoro bloccato: scorporare la parte che non dipende '
                           'dal blocco, o sbloccarlo (il prerequisito, la decisione, '
                           'l\'escalation, la sospensione)'),
        'blocked_actor': 'il supervisore, o l\'operatore per una decisione a lui riservata',
        'blocked_text': ('Nessun turno è in corso e nessuna issue pronta può partire dalle '
                         '{since}, da più di {minutes} minuti, mentre {count} lavori ammessi '
                         'aspettano bloccati: {items}. Esaminarli per scorporare il lavoro '
                         'indipendente o sbloccarli; devloop non cambia label, priorità né '
                         'decisioni. Al più un avviso così per giorno UTC per lo stesso blocco.'),
        'blocked_resolved': ('L\'arretrato bloccato non ferma più la coda: il blocco iniziato '
                             'alle {since} è finito ({why}).'),
        'why_moving': 'un turno o una PR è in corso, o un\'issue pronta può partire',
        'why_no_backlog': 'nessun lavoro bloccato aspetta più',
        'why_intentional': 'la pausa dell\'operatore o la manutenzione dell\'host',
        'reason_label': '{detail}',
        'reason_blocked': 'bloccata da {detail}',
        'reason_base': ('la sua implementazione aspetta che il branch base superi {detail}'),
        'reason_cycle': 'ciclo di dipendenze {detail}',
        'reason_merged': 'risolta dalla PR fusa {detail}',
        'reason_escalated': 'in escalation, {detail}',
        'reason_hold': 'sospesa, {detail}',
        'reason_parked': 'aspetta il merge dell\'operatore',
        'why_saturated': 'lo dice la saturazione della coda (`queue-saturated`)',
        'saturated_what': ('la coda: {count} lavori ammessi impediti da {cause} ({items}); '
                           'tenuto da {holders}'),
        'saturated_text': ('URGENTE: dalle {since}, da più di {minutes} minuti, {count} lavori '
                           'ammessi che partirebbero o avanzerebbero senza un blocco comune sono '
                           'impediti: {items}. Causa ({verified}): {cause}, tenuto da {holders}. '
                           'Prima prossima azione autorizzata: {action} ({actor}). Finisce '
                           'quando {exit}. Il lavoro indipendente e il rimedio alla causa '
                           'entrano in coda secondo la policy in vigore (un\'issue '
                           '`priority:high` parte oltre `max_parked_prs`); devloop non cambia '
                           'limiti, review, CI, label né decisioni. Al più un avviso così per '
                           'giorno UTC per lo stesso blocco.'),
        'saturated_resolved': ('La saturazione della coda per {cause} iniziata alle {since} è '
                               'finita ({why}).'),
        'saturated_event': ('{notice} ({event}) urgente dalle {since}: {count} lavori impediti '
                            'da {cause} ({verified}): {items}; prossima azione: {action} '
                            '({actor}); finisce quando {exit}'),
        'saturated_event_resolved': ('{notice} ({event}): la saturazione per {cause} è finita '
                                     '({why})'),
        'why_cleared': ('nessun lavoro è più impedito da quel blocco, o il blocco non lo ferma '
                        'più'),
        'verified': 'verificata',
        'to_verify': 'da verificare',
        'no_holders': 'nessuna PR',
        'cause_max-parked-prs': 'il limite `max_parked_prs` ({held}/{limit} PR parcheggiate)',
        'cause_max-open-prs': ('il limite `max_open_prs` ({held}/{limit} PR aperte, tenute da PR '
                               'che non avanzano)'),
        'cause_ci-artifact-quota': ('la quota di archiviazione degli artefatti di GitHub Actions '
                                    '(il rifiuto del caricamento dopo i passi eseguiti)'),
        'cause_ci-infrastructure': 'una CI non eseguita per l\'infrastruttura',
        'cause_ci-unverified': 'un fallimento della CI senza il log',
        'cause_ci-queued': ('una CI soltanto in coda in GitHub Actions, senza nessun controllo '
                            'in esecuzione'),
        'action_max-parked-prs': ('fondere o chiudere le PR parcheggiate, o rispondere alle loro '
                                  'escalation (`devloop status`)'),
        'action_max-open-prs': ('rispondere alle escalation delle PR che tengono gli slot, o '
                                'passarle all\'operatore'),
        'action_ci-artifact-quota': ('liberare l\'archiviazione degli artefatti di GitHub '
                                     'Actions del repository (artefatti vecchi) o alzarne la '
                                     'quota, poi `/devloop retry` sulle PR'),
        'action_ci-infrastructure': ('verificare i runner di GitHub Actions, poi `/devloop '
                                     'retry` sulle PR'),
        'action_ci-unverified': ('leggere i log dei job falliti per verificare la causa, poi '
                                 '`/devloop fix` con il log o `/devloop retry`'),
        'action_ci-queued': ('verificare perché le esecuzioni di GitHub Actions delle head non '
                             'partono (i runner, la concorrenza, i minuti dell\'account) e '
                             'togliere la causa'),
        'actor_max-parked-prs': 'l\'operatore',
        'actor_max-open-prs': 'il supervisore, o l\'operatore per una decisione a lui riservata',
        'actor_ci-artifact-quota': 'l\'operatore',
        'actor_ci-infrastructure': 'l\'operatore',
        'actor_ci-unverified': 'il supervisore',
        'actor_ci-queued': 'l\'operatore',
        'exit_capacity': ('nessun lavoro ammesso aspetta più il limite, o il limite non lo ferma '
                          'più; una sola partenza non è la fine'),
        'exit_ci': ('nessuna PR aspetta più per quella causa (la sua CI riparte) e nessun lavoro '
                    'ammesso aspetta gli slot che tiene; una sola ripartenza non è la fine'),
        'slots_max-parked-prs': ('dei posti delle PR parcheggiate (`max_parked_prs`, distinti da '
                                 'quelli delle PR in corso)'),
        'slots_max-open-prs': ('dei posti delle PR in corso (`max_open_prs`, distinti da quelli '
                               'delle PR parcheggiate; le PR che li tengono restano dove sono)'),
        'remedy_delegated': ('oppure un aumento temporaneo {slots}: `/devloop capacity '
                             '{setting} <valore> <durata> <motivo>` come prima riga di un '
                             'commento sull\'issue del riepilogo #{issue}, il valore da {low} a '
                             '{cap} (il '
                             'tetto della delega), la durata fino a {hours}h da quando è '
                             'scritto, con l\'analisi delle cause nel motivo, entro il tetto '
                             'giornaliero delle concessioni ({grants}/{daily} oggi)'
                             '{replaces}; alla sua fine il tick successivo pianifica di nuovo '
                             'con il valore configurato; {effect}'),
        'remedy_operator': ('oppure, con la delega `capacity` non utilizzabile ({why}), un '
                            'aumento temporaneo {slots} riservato all\'operatore: `{setting}` '
                            'nell\'overlay, riletto prima di ogni tick senza riavvio, al valore '
                            'minimo che fa partire il lavoro (almeno {low}) e per un tempo '
                            'fissato prima, poi il valore precedente rimesso a quell\'ora '
                            '(l\'overlay non ha una scadenza propria){prevails}; {effect}'),
        'replaces_grant': (', che sostituisce la concessione in vigore (`{setting}` = {value} '
                           'fino a {until})'),
        'prevails_grant': ('; la concessione in vigore (`{setting}` = {value} fino a {until}) '
                           'prevale sull\'overlay, qualunque sia il suo valore: il cambio vale '
                           'solo alla fine della concessione, o dopo che l\'operatore spegne '
                           '`[delegations] capacity`, che revoca le concessioni di ogni chiave'),
        'remedy_actor': '{actor}; per l\'aumento: {who}',
        'who_delegated': 'il supervisore o un utente fidato',
        'who_operator': 'l\'operatore',
        'unusable_off': '`[delegations] capacity` è spenta',
        'unusable_mode': 'la modalità di merge è `{mode}`, non `auto`',
        'unusable_cap': ('il valore minimo che fa partire il lavoro, {low}, supera il tetto della '
                         'delega, {cap}'),
        'unusable_daily': 'le concessioni di oggi hanno raggiunto il tetto giornaliero, {daily}',
        'unusable_grants': 'le concessioni di oggi non si possono leggere',
        'effect_enough': ('con esso le issue impedite possono partire: nessun altro limite né '
                          'blocco della coda le ferma ora'),
        'effect_short': 'da solo non chiude il blocco: {others}',
        'bottleneck_max-open-prs': ('anche i posti delle PR in corso sono pieni '
                                    '(`max_open_prs`, {held}/{limit})'),
        'bottleneck_cause': ('la coda è saturata anche da `{cause}`, che nessun aumento '
                             'toglie'),
    })


def utc(seconds):
    """``seconds`` of the epoch as a UTC time, ``YYYY-MM-DDTHH:MM:SSZ``."""
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def day_of(seconds):
    """The UTC day of ``seconds``, ``YYYY-MM-DD``."""
    return utc(seconds)[:10]


def midnight_after(seconds):
    """The midnight UTC that ends the day of ``seconds``."""
    day = datetime.fromtimestamp(seconds, timezone.utc).date() + timedelta(days=1)
    return f'{day.isoformat()}T00:00:00Z'


def capped(refs):
    """``a, b (+N)``: ``refs`` joined, at most ``SHOWN`` of them named."""
    refs = list(refs)
    more = len(refs) - SHOWN
    return ', '.join(refs[:SHOWN]) + (f' (+{more})' if more > 0 else '')


def listed(numbers, prefix='#'):
    """``#a, #b``, at most ``SHOWN`` of them named; ``prefix`` before each number."""
    return capped(f'{prefix}{n}' for n in numbers)


def gap_for(idle_timeout):
    """The longest distance between two ticks of a loop that runs with ``idle_timeout``, the
    seconds of its wait without news: twice that wait, the time of a tick included. Two ticks
    farther apart mean a loop that stopped (a pause, a restart)."""
    return 2 * idle_timeout


# The distance between two ticks past which the stopped queue counts again, with the default
# wait of the loop (#1051): 30 minutes.
GAP_SECONDS = gap_for(IDLE_TIMEOUT)


def startable(snapshot, cfg):
    """The numbers of the ready issues of ``snapshot`` that nothing blocks: admitted, without a
    label that holds them (``blocked_labels``, the operator's, ``agent:working``,
    ``agent:needs-supervisor``), an open prerequisite, a dependency cycle or a merged PR."""
    lb = cfg.labels
    held = set(cfg.blocked_labels) | lb.operator() | {lb.working, lb.needs_supervisor}
    return sorted(issue['number'] for issue in snapshot.ready_issues
                  if issue.get('admitted', True) and not (set(issue.get('labels') or ()) & held)
                  and not issue.get('blocked_by') and not issue.get('cycle')
                  and not issue.get('merged'))


def hold_labels(labels, cfg):
    """The labels of ``labels`` that hold a PR or an escalated issue (#1127): an operator label,
    ``agent:merge-hold`` or ``agent:needs-supervisor``, sorted."""
    lb = cfg.labels
    return sorted(set(labels) & (lb.operator() | {lb.merge_hold, lb.needs_supervisor}))


def held_pr(pr, cfg):
    """Whether ``pr`` waits on hold, not in progress (#1127): ``hold_labels``, or ready for a
    merge devloop does not do (``planning.parked``)."""
    return bool(hold_labels(pr.labels, cfg)) or parked(pr, cfg)


def waiting_implementations(snapshot, cfg):
    """The implementations of ``snapshot`` that keep agent:working while they wait, with no turn
    of theirs (#1127, ``Snapshot.base_waits``), as ``{number: (reason, detail)}``: held by a
    label (``blocked_labels``, the operator's, ``agent:needs-supervisor``), or a wait that
    still holds, for their open prerequisites or for the base branch to move past the commit
    where their tests failed. Not one whose wait is over and that nothing holds: it starts
    again."""
    lb = cfg.labels
    held = set(cfg.blocked_labels) | lb.operator() | {lb.needs_supervisor}
    found = {}
    for number in snapshot.working_issues:
        wait = snapshot.base_waits.get(number)
        if wait is None:
            continue
        labels = sorted(set(wait.get('labels') or ()) & held)
        if labels:
            found[number] = ('label', ', '.join(labels))
        elif wait.get('holds'):
            found[number] = (('blocked', ', '.join(wait['blocked_by']))
                             if wait.get('blocked_by')
                             else ('base', str(wait.get('base') or '')[:12]))
    return found


def blocked_backlog(snapshot, cfg, escalated=None, waiting=None):
    """The admitted work of ``snapshot`` that waits blocked (#1127), as ``(subject, reason,
    detail)`` sorted by number, issues first, ``subject`` being ``issue-N`` or ``pr-N``: the
    ready issues admitted that ``startable`` leaves out, with the first reason that holds them
    (a label, an open prerequisite, a dependency cycle, a merged PR); the implementations that
    wait (``waiting``, those of ``waiting_implementations``); the issues of ``escalated``
    (number: its labels) without agent:ready nor a waiting implementation; the PRs on hold
    (``held_pr``). Not the ready issues not admitted: they are no backlog yet."""
    lb = cfg.labels
    held = set(cfg.blocked_labels) | lb.operator() | {lb.working, lb.needs_supervisor}
    items = []
    for issue in snapshot.ready_issues:
        if not issue.get('admitted', True):
            continue
        labels = sorted(set(issue.get('labels') or ()) & held)
        if labels:
            why = ('label', ', '.join(labels))
        elif issue.get('blocked_by'):
            why = ('blocked', ', '.join(issue['blocked_by']))
        elif issue.get('cycle'):
            why = ('cycle', ', '.join(issue['cycle']))
        elif issue.get('merged'):
            why = ('merged', ', '.join(f'#{n}' for n in issue['merged']))
        else:
            continue
        items.append((0, issue['number'], *why))
    ready = {issue['number'] for issue in snapshot.ready_issues}
    for number, why in (waiting or {}).items():
        if number not in ready:
            items.append((0, number, *why))
    named = ready | set(waiting or ())
    for number, labels in (escalated or {}).items():
        if number not in named:
            items.append((0, number, 'escalated', ', '.join(sorted(labels))))
    for pr in snapshot.prs:
        if held_pr(pr, cfg):
            labels = hold_labels(pr.labels, cfg)
            items.append((1, pr.number, *(('hold', ', '.join(labels)) if labels
                                          else ('parked', ''))))
    return [(f'{"pr" if kind else "issue"}-{number}', reason, detail)
            for kind, number, reason, detail in sorted(items)]


def described(items, t):
    """``#a (reason), PR #b (reason)``: the ``items`` of ``blocked_backlog``, at most ``SHOWN``
    of them named, in the texts ``t``."""
    def one(subject, reason, detail):
        kind, number = subject.split('-', 1)
        ref = f'PR #{number}' if kind == 'pr' else f'#{number}'
        return f'{ref} ({t("reason_" + reason, detail=detail)})'

    return capped(one(*item) for item in items)


def fingerprint(items):
    """The identity of a block (#1127): its work with its reasons, in any order."""
    text = '\n'.join(sorted('\t'.join(item) for item in items))
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:16]


def capacity_held(snapshot, cfg):
    """The ready issues of ``snapshot`` that ``startable`` lets start, without a PR open, that a
    capacity limit does not let start (#1156, as ``planning.plan`` applies them), as ``{number:
    limit}``: ``MAX_PARKED`` once ``max_parked_prs`` PRs are parked, but for a ``priority:high``
    issue, which starts past it (#274); ``MAX_OPEN`` when no slot of ``max_open_prs`` is free.
    Not those that a free slot only defers to a later tick: one of them starts. The PRs in full
    hold take neither limit, as in the plan (#1166)."""
    working, held, _ = pr_counts(snapshot, cfg)
    slots = cfg.max_open_prs - working
    parked_full = held >= cfg.max_parked_prs
    with_pr = {pr.issue for pr in snapshot.prs}
    may = set(startable(snapshot, cfg)) - with_pr
    found = {}
    for issue in snapshot.ready_issues:
        if issue['number'] not in may:
            continue
        if parked_full and issue.get('priority') != 'high':
            found[issue['number']] = MAX_PARKED
        elif slots <= 0:
            found[issue['number']] = MAX_OPEN
    return found


def ci_queued(pr):
    """Whether the CI of the head of ``pr`` only waits in the queue of GitHub Actions (#1156):
    its checks pending (``checks``), as the snapshot read them (``check_details``, read with a
    ledger), each check still pending in a state of ``QUEUED``, none running. False when they
    were not read: a CI not known is no block."""
    details = getattr(pr, 'check_details', None)
    if getattr(pr, 'checks', '') != 'pending' or not details:
        return False
    waiting = [c for c in details if c.get('bucket') == 'pending']
    return bool(waiting) and all(c.get('conclusion') in QUEUED for c in waiting)


def ci_block(pr):
    """The cause of ``CAUSES`` of the CI ``pr`` waits on, '' none: that of the escalation it
    still waits on (``PullRequest.ci_block``), else ``CI_QUEUED`` for a CI only queued
    (``ci_queued``). '' once its escalation resumes because its CI runs again
    (``PullRequest.ci_resumed``)."""
    if getattr(pr, 'ci_resumed', ''):
        return ''
    return CI_CAUSES.get(getattr(pr, 'ci_block', '') or '', '') or (CI_QUEUED if ci_queued(pr)
                                                                     else '')


def stuck(pr, cfg):
    """Whether ``pr``, one devloop works on (neither ``parked`` nor in ``full_hold``, which take
    no slot of ``max_open_prs``, #1166), does not move on (#1156): a label holds it
    (``hold_labels``) or it waits on a CI cause (``ci_block``); never once its escalation
    resumes because its CI runs again (``PullRequest.ci_resumed``)."""
    if parked(pr, cfg) or full_hold(pr, cfg) or getattr(pr, 'ci_resumed', ''):
        return False
    return bool(hold_labels(pr.labels, cfg) or ci_block(pr))


def saturation(snapshot, cfg, kept=()):
    """The common blocks that impede admitted work of ``snapshot`` (#1156), by their cause
    (``CAUSES``): ``{cause: {'issues', 'prs', 'held', 'limit', 'holders'}}``, numbers sorted.
    ``kept``: the causes whose block is already counted or open (``QueueNotices._kept``).

    - The ready issues that a capacity limit does not let start (``capacity_held``): by
      ``max_parked_prs``, held by the parked PRs; by ``max_open_prs`` only when the PRs that do
      not move on (``stuck``) hold the slots, so that without them one would start, never while
      the open PRs move on (a review, a fix, a CI). The cause is the CI cause the PRs that hold
      the limit all share, when they share one (``ci_block``), else the limit.
    - The PRs that wait on a CI cause (``ci_block``): the cause of their escalation, the artifact
      quota and the infrastructure verified, a log missing to verify; or a CI only in the queue
      of GitHub Actions (``ci_queued``), which does not move on.

    A block begins when it impedes a ready issue, or at least two PRs: a single PR that waits is
    its own escalation, not a saturation of the queue. Once begun (``kept``) it lasts while any
    work stays impeded by the same cause, a single PR too: a single start or restart does not
    end it. A PR whose CI runs is neither impeded nor movement: it does not end the block of the
    others; nor is one whose escalation resumes because its CI runs again.
    """
    held = capacity_held(snapshot, cfg)
    parked_prs = [pr for pr in snapshot.prs if parked(pr, cfg)]
    stuck_prs = [pr for pr in snapshot.prs if stuck(pr, cfg)]
    working = pr_counts(snapshot, cfg)[0]
    holders = {MAX_PARKED: parked_prs, MAX_OPEN: stuck_prs}
    counts = {MAX_PARKED: (len(parked_prs), cfg.max_parked_prs),
              MAX_OPEN: (working, cfg.max_open_prs)}
    blocks = {}

    def block(cause, limit):
        found = blocks.setdefault(cause, {'issues': [], 'prs': [], 'held': 0, 'limit': 0,
                                          'holders': set()})
        if limit and not found['limit']:
            found['held'], found['limit'] = counts[limit]
        return found

    for number, limit in sorted(held.items()):
        if limit == MAX_OPEN and cfg.max_open_prs - (working - len(stuck_prs)) <= 0:
            continue  # the open PRs move on: the issue waits for them, no block
        shared = {ci_block(pr) for pr in holders[limit]}
        cause = shared.pop() if len(shared) == 1 and '' not in shared else limit
        found = block(cause, limit)
        found['issues'].append(number)
        found['holders'] |= {pr.number for pr in holders[limit]}
    for pr in snapshot.prs:
        cause = ci_block(pr)
        # A PR parked waits for a person, not for its CI in the queue.
        if cause and not (cause == CI_QUEUED and parked(pr, cfg)):
            found = block(cause, None)
            found['prs'].append(pr.number)
            found['holders'].add(pr.number)
    return {cause: dict(found, prs=sorted(found['prs']), holders=sorted(found['holders']))
            for cause, found in blocks.items()
            if found['issues'] or len(found['prs']) >= 2 or cause in kept and found['prs']}


def capacity_remedy(cause, found, snapshot, cfg, blocks, grants, t, limits=None):
    """``(remedy, who)``, the temporary raise of the limit of ``cause`` (``CAPACITY_KEYS``) that
    saturates the queue (#1180), in the texts ``t``, for ``found``, its block of ``saturation``
    among ``blocks``, those of the tick, and who may take it. With ``[delegations] capacity``
    usable (on, with ``[report] issue``, merge mode ``auto``, the least value that lets the
    work start within ``capacity_cap``, and ``grants``, those of the UTC day in the journal,
    None not known, below ``max_grants_per_day``), ``/devloop capacity`` as
    ``_capacity_command`` takes it, to the supervisor or a trusted user; otherwise, with why, the
    hot change of the overlay reserved to the operator (#278), with its value back at a time
    fixed in advance. ``limits``: the grants in force (``Dispatcher._capacity``, ``{key: {value,
    until, ...}}``), which prevail over the overlay whatever its value: with one for the key the
    command replaces it, and the change of the overlay applies only at its end or once the
    operator turns the delegation off, which revokes it. Either says whether the raise alone
    ends the block: not while the slots of ``max_open_prs`` are full too, for
    ``max_parked_prs``, nor while another cause saturates the queue. Only a text: nothing is
    granted nor changed."""
    key = CAPACITY_KEYS[cause]
    grant = (limits or {}).get(key)
    held = ({} if grant is None else
            {'setting': key, 'value': grant['value'], 'until': grant['until']})
    rules = cfg.delegations
    cap = rules.capacity_cap(key)
    low = max(found['held'], found['limit']) + 1
    others = []
    working = pr_counts(snapshot, cfg)[0]
    if cause == MAX_PARKED and working >= cfg.max_open_prs:
        others.append(t('bottleneck_' + MAX_OPEN, held=working, limit=cfg.max_open_prs))
    others += [t('bottleneck_cause', cause=other) for other in CAUSES
               if other in blocks and other != cause]
    effect = t('effect_short', others='; '.join(others)) if others else t('effect_enough')
    why = (t('unusable_off') if not rules.capacity or not cfg.report.issue
           else t('unusable_mode', mode=cfg.merge.mode) if cfg.merge.mode != 'auto'
           else t('unusable_cap', low=low, cap=cap) if low > cap
           else t('unusable_grants') if grants is None
           else t('unusable_daily', daily=rules.max_grants_per_day)
           if grants >= rules.max_grants_per_day else '')
    slots = t('slots_' + cause)
    if why:
        return (t('remedy_operator', why=why, slots=slots, setting=key, low=low, effect=effect,
                  prevails=t('prevails_grant', **held) if held else ''),
                t('who_operator'))
    return (t('remedy_delegated', slots=slots, setting=key, issue=cfg.report.issue, low=low, cap=cap,
              hours=rules.capacity_max_hours, grants=grants, daily=rules.max_grants_per_day,
              effect=effect, replaces=t('replaces_grant', **held) if held else ''),
            t('who_delegated'))


def subjects(found):
    """``issue-N`` and ``pr-N`` of the work a block of ``saturation`` impedes."""
    return ([f'issue-{n}' for n in found['issues']] + [f'pr-{n}' for n in found['prs']])


def listed_work(found):
    """``#a, PR #b``: the work a block of ``saturation`` impedes, at most ``SHOWN`` named."""
    return capped([f'#{n}' for n in found['issues']] + [f'PR #{n}' for n in found['prs']])


class QueueNotices:
    """The three conditions of the queue of a project, with their state in ``state_dir`` (None:
    in memory only) and their notices through ``notifier`` (``notify.Notifier``, or None: only
    the lines of ``log``). ``clock`` is the wall clock. ``gap``: the distance between two ticks
    past which the loop counts as stopped and the stopped queue and the blocked backlog count
    again, when longer than their threshold (``gap_for`` of the wait of ``devloop run``). Safe
    for the threads of the
    continuous mode: a refusal of the cap comes from the worker of an implementation."""

    def __init__(self, state_dir, notifier=None, *, log=print, clock=time.time,
                 gap=GAP_SECONDS, publish=None):
        self.path = Path(state_dir) / STATE_FILE if state_dir is not None else None
        self.gap = gap
        # The events of the saturation of the queue for the stream of the events (#1156):
        # ``events.Producer.publish``, given by ``devloop run``; None, a line of the log alone.
        self.publish = publish
        self.notifier = notifier
        self.log = log
        self.clock = clock
        self._lock = threading.Lock()
        self._state = None

    # The stopped queue -----------------------------------------------------------------------
    def queue(self, snapshot, cfg, active):
        """At each tick, with its ``snapshot`` and whether a turn runs or is planned
        (``active``): the notice of the stopped queue after ``queue_stopped_minutes``, once per
        episode, and its resolution once the queue moves again."""
        now = self.clock()
        ready = startable(snapshot, cfg)
        busy = active or bool(snapshot.prs) or bool(snapshot.working_issues)
        threshold = cfg.notify.queue_stopped_minutes * 60
        t = TEXTS.texts(cfg.language)
        with self._lock:
            st = self._load()[QUEUE_STOPPED]
            if busy or not ready:
                if st.get('since') is None and not st.get('open'):
                    return
                episode, since = self._ended(st)
                self._save()
                if not episode:
                    return
                notice = Notice(condition=QUEUE_STOPPED, episode=episode, event=RESOLUTION,
                                urgent=False, since=since)
                text = t('stopped_resolved', since=utc(since),
                         why=t('why_active') if busy else t('why_empty'))
            else:
                since = self._lasts(st, now, threshold)
                if st.get('open') or now - since < threshold:
                    self._save()
                    return
                episode = str(int(since))
                event = REOPENING if st.get('day') == day_of(since) else ACTIVATION
                st.update(open=episode, open_since=since, day=day_of(since), event=event)
                self._save()
                issues = listed(ready)
                notice = Notice(condition=QUEUE_STOPPED, episode=episode, event=event,
                                urgent=False, since=since,
                                stopped=t('stopped_what', count=len(ready), issues=issues),
                                action=t('stopped_action'), actor=t('stopped_actor'))
                text = t('stopped_text', since=utc(since), count=len(ready), issues=issues,
                         minutes=cfg.notify.queue_stopped_minutes)
        self._send(notice, text)

    # The blocked backlog ---------------------------------------------------------------------
    def blocked(self, snapshot, cfg, active, escalated=dict, intentional=False):
        """At each tick (#1127), with its ``snapshot``, whether a turn runs or is planned
        (``active``), ``escalated``, a callable that reads the issues escalated to the operator
        or to the supervisor (number: labels; read only when nothing else moves) and whether
        the operator paused devloop or the host is in maintenance (``intentional``): the notice
        of the blocked backlog after ``queue_stopped_minutes``, once per episode and at most
        once per UTC day for the same block, and its resolution once told. A block that changes
        (other work or other reasons) while its episode is open keeps that episode (#1209): the
        same stop goes on, its work is updated in the state and in the log, with no resolution
        nor a new notice; an episode not told yet is told then, if its new block was not told
        today. The episode ends only when the condition does."""
        now = self.clock()
        waiting = waiting_implementations(snapshot, cfg)
        # A ready issue that a capacity limit does not let start is no movement (#1156).
        held = capacity_held(snapshot, cfg)
        moving = (active or any(n not in waiting for n in snapshot.working_issues)
                  or any(n not in held for n in startable(snapshot, cfg))
                  or any(not held_pr(pr, cfg) for pr in snapshot.prs))
        threshold = cfg.notify.queue_stopped_minutes * 60
        # A block the saturation of the queue tells, urgent (#1156), is not told twice.
        saturated = not (moving or intentional) and bool(
            saturation(snapshot, cfg, self._saturation_kept(now, threshold)))
        items = ([] if moving or intentional or saturated
                 else blocked_backlog(snapshot, cfg, escalated(), waiting))
        t = TEXTS.texts(cfg.language)
        out = []
        with self._lock:
            st = self._load()[QUEUE_BLOCKED]
            if not items:
                if st.get('since') is None and not st.get('open'):
                    return
                why = ('why_moving' if moving else 'why_intentional' if intentional
                       else 'why_saturated' if saturated else 'why_no_backlog')
                out += self._blocked_ended(st, t, why)
                st['since'] = st['seen'] = None
                self._save()
            else:
                since = self._lasts(st, now, threshold)
                block = fingerprint(items)
                if st.get('open'):
                    if st.get('block') != block:  # the same stop, with other work (#1209)
                        out += self._blocked_changed(st, t, cfg, items, block, now)
                elif now - since >= threshold:
                    out += self._blocked_opened(st, t, cfg, items, block, since, now)
                self._save()
        for notice, text in out:
            self._send(notice, text)

    def _blocked_ended(self, st, t, why):
        """The open episode of the blocked backlog of ``st`` closed (under the lock): its
        resolution, as a list, empty without an episode or when its block was not told."""
        told = st.get('told')
        episode, since = st.get('open'), st.get('open_since') or 0
        st.update(open='', told=False)
        if not episode:
            return []
        if not told:
            self.log(f'queue notices: {QUEUE_BLOCKED}:{episode} ({RESOLUTION}): not sent, its '
                     'block was not told')
            return []
        return [(Notice(condition=QUEUE_BLOCKED, episode=episode, event=RESOLUTION,
                        urgent=False, since=since),
                 t('blocked_resolved', since=utc(since), why=t(why)))]

    def _blocked_opened(self, st, t, cfg, items, block, since, now):
        """A new episode of the blocked backlog in ``st`` (under the lock), for the block
        ``items`` (``fingerprint`` ``block``) that lasts since ``since``: its activation or
        reopening, as a list, empty when that block was told today already."""
        episode = str(int(since))
        event = REOPENING if st.get('day') == day_of(since) else ACTIVATION
        st.update(open=episode, open_since=since, day=day_of(since), event=event, told=False)
        return self._blocked_told(st, t, cfg, items, block, now)

    def _blocked_changed(self, st, t, cfg, items, block, now):
        """The block of the open episode of ``st`` changed to ``items`` (``block``) while the
        condition lasts (under the lock, #1209): the same episode, its work updated in the state
        and in the log. Told already, it is neither told again nor resolved: a change of the
        list alone is no new notice. Not told yet (the daily limit held its block back), its
        notice goes now, within the same limit for the new block, as a list."""
        legacy = not isinstance(st.get('block'), str)  # a state written before the block
        if not legacy and not st.get('told'):
            return self._blocked_told(st, t, cfg, items, block, now)
        st.update(block=block, items=[subject for subject, _, _ in items])
        if not legacy:
            self.log(f'queue notices: {QUEUE_BLOCKED}:{st["open"]}: the blocked work changed, '
                     f'{len(items)} items ({described(items, t)}): the same episode, no notice '
                     'again')
        return []

    def _blocked_told(self, st, t, cfg, items, block, now):
        """The notice of the open episode of ``st`` (under the lock) for the block ``items``
        (``block``), recorded among the blocks told on the UTC day of ``now``: its activation or
        reopening, as a list, empty when that block was told today already."""
        episode, since = st['open'], st.get('open_since') or 0
        event = st.get('event') if st.get('event') in (ACTIVATION, REOPENING) else ACTIVATION
        today = day_of(now)
        told = st.get('told_blocks') if isinstance(st.get('told_blocks'), dict) else {}
        blocks = [b for b in told.get(today) or () if isinstance(b, str)]
        fresh = block not in blocks
        st.update(told=fresh, block=block, items=[subject for subject, _, _ in items],
                  told_blocks={today: blocks + [block] if fresh else blocks})
        if not fresh:
            self.log(f'queue notices: {QUEUE_BLOCKED}:{episode} ({event}): not sent, the same '
                     'block was told today already')
            return []
        listed_items = described(items, t)
        return [(Notice(condition=QUEUE_BLOCKED, episode=episode, event=event, urgent=False,
                        since=since,
                        stopped=t('blocked_what', count=len(items), items=listed_items),
                        action=t('blocked_action'), actor=t('blocked_actor')),
                 t('blocked_text', since=utc(since), count=len(items), items=listed_items,
                   minutes=cfg.notify.queue_stopped_minutes))]

    # The saturation of the queue -------------------------------------------------------------
    def saturated(self, snapshot, cfg, intentional=False, grants=None, limits=None):
        """At each tick (#1156), with its ``snapshot`` and whether the operator paused devloop or
        the host is in maintenance (``intentional``), and ``grants``, the grants of the
        delegations of the UTC day in the journal (None: not known), and ``limits``, the grants
        in force, which prevail over the overlay, for the temporary raise of a limit its notice
        names (``capacity_remedy``, #1180): for each common block of ``saturation``,
        its own episode, identified by the project and the cause, after
        ``queue_stopped_minutes``; one urgent notice per episode, at most once per UTC day for
        the same cause, in the mailbox and in the stream of the events (``publish``), and its
        resolution once told. The work of an open episode changes without a new episode nor a
        new start: a single start or restart is no end. An episode ends when its block impedes
        no work any more, or with the pause or the maintenance; an episode open at midnight is
        not told again. A block begun lasts while any work stays impeded by its cause
        (``saturation``, ``kept``). The lines of the stream that could not be written are
        written again at the next ticks, in their order (``_flush``)."""
        now = self.clock()
        threshold = cfg.notify.queue_stopped_minutes * 60
        t = TEXTS.texts(cfg.language)
        out = []
        with self._lock:
            st = self._load()[QUEUE_SATURATED]
            causes = st.get('causes') if isinstance(st.get('causes'), dict) else {}
            blocks = {} if intentional else saturation(snapshot, cfg,
                                                       self._kept(causes, now, threshold))
            if blocks or any(isinstance(sub, dict) and (sub.get('since') is not None
                                                        or sub.get('open'))
                             for sub in causes.values()):
                st['causes'] = causes
                for cause in CAUSES:
                    sub = causes.get(cause) if isinstance(causes.get(cause), dict) else {}
                    found = blocks.get(cause)
                    if found is None:
                        if sub.get('since') is None and not sub.get('open'):
                            continue
                        causes[cause] = sub
                        out += self._saturated_ended(sub, cause, t,
                                                     'why_intentional' if intentional
                                                     else 'why_cleared')
                        sub['since'] = sub['seen'] = None
                        continue
                    causes[cause] = sub
                    since = self._lasts(sub, now, threshold)
                    sub['items'] = subjects(found)  # the work changes, the episode stays
                    if sub.get('open'):
                        if sub.get('told'):  # told, and open on this UTC day too
                            self._told_today(st, cause, day_of(now))
                        continue
                    if now - since < threshold:
                        continue
                    remedy = (capacity_remedy(cause, found, snapshot, cfg, blocks, grants, t,
                                              limits)
                              if cause in CAPACITY_KEYS else None)
                    out += self._saturated_opened(st, sub, cause, found, since, now, t, cfg,
                                                  remedy)
                if self.publish is not None and out:
                    # Recorded before they are written: one that fails is written again.
                    st['unpublished'] = self._unpublished(st) + [line for _, _, line in out]
                self._save()
            pending = self.publish is not None and bool(self._unpublished(st))
        for notice, text, line in out:
            self._send(notice, text)
            if self.publish is None:
                self.log(f'queue notices: no stream of the events: {line}')
        if pending:
            self._flush()

    def _saturated_ended(self, sub, cause, t, why):
        """The open episode of the saturation by ``cause`` of ``sub`` closed (under the lock):
        its resolution, as a list, empty without an episode or when it was not told."""
        told = sub.get('told')
        episode, since = sub.get('open'), sub.get('open_since') or 0
        sub.update(open='', told=False)
        if not episode:
            return []
        if not told:
            self.log(f'queue notices: {QUEUE_SATURATED}:{episode} ({RESOLUTION}): not sent, '
                     'its block was not told')
            return []
        notice = Notice(condition=QUEUE_SATURATED, episode=episode, event=RESOLUTION,
                        urgent=True, since=since)
        return [(notice, t('saturated_resolved', cause=f'`{cause}`', since=utc(since),
                           why=t(why)),
                 t('saturated_event_resolved', notice=notice.key(), event=RESOLUTION, cause=cause,
                   why=t(why)))]

    def _saturated_opened(self, st, sub, cause, found, since, now, t, cfg, remedy=None):
        """A new episode of the saturation by ``cause`` in ``sub`` (under the lock), for the
        block ``found`` of ``saturation`` that lasts since ``since``: its activation or
        reopening, as a list, empty when that cause was told today already. ``remedy``: the
        ``(text, who)`` of ``capacity_remedy`` for a limit, an option after the first action."""
        episode = f'{cause}.{int(since)}'
        event = REOPENING if sub.get('day') == day_of(since) else ACTIVATION
        fresh = self._told_today(st, cause, day_of(now))
        sub.update(open=episode, open_since=since, day=day_of(since), event=event, told=fresh)
        if not fresh:
            self.log(f'queue notices: {QUEUE_SATURATED}:{episode} ({event}): not sent, the same '
                     'block was told today already')
            return []
        what = t('cause_' + cause, held=found['held'], limit=found['limit'])
        work = listed_work(found)
        holders = listed(found['holders'], 'PR #') if found['holders'] else t('no_holders')
        verified = t('to_verify' if cause in UNVERIFIED else 'verified')
        action, actor = t('action_' + cause), t('actor_' + cause)
        if remedy is not None:
            action = f'{action}; {remedy[0]}'
            if remedy[1] != actor:
                actor = t('remedy_actor', actor=actor, who=remedy[1])
        exit_ = t('exit_capacity' if cause in (MAX_PARKED, MAX_OPEN) else 'exit_ci')
        count = len(found['issues']) + len(found['prs'])
        notice = Notice(condition=QUEUE_SATURATED, episode=episode, event=event, urgent=True,
                        since=since,
                        stopped=t('saturated_what', count=count, cause=what, items=work,
                                  holders=holders),
                        action=action, actor=actor)
        text = t('saturated_text', since=utc(since), minutes=cfg.notify.queue_stopped_minutes,
                 count=count, items=work, verified=verified, cause=what, holders=holders,
                 action=action, actor=actor, exit=exit_)
        line = t('saturated_event', notice=notice.key(), event=event, since=utc(since),
                 count=count, cause=cause, verified=verified, items=work, action=action,
                 actor=actor, exit=exit_)
        return [(notice, text, line)]

    @staticmethod
    def _told_today(st, cause, today):
        """``cause`` recorded among the blocks of the saturation told or open on the UTC day
        ``today`` in ``st`` (under the lock), the other days left out: whether it was not yet."""
        told = st.get('told_causes') if isinstance(st.get('told_causes'), dict) else {}
        causes = [c for c in told.get(today) or () if isinstance(c, str)]
        fresh = cause not in causes
        st['told_causes'] = {today: causes + [cause] if fresh else causes}
        return fresh

    @staticmethod
    def _unpublished(st):
        """The lines of the stream of the saturation of ``st`` not written yet, oldest first
        (under the lock)."""
        lines = st.get('unpublished')
        return [line for line in lines if isinstance(line, str)] if isinstance(lines, list) else []

    def _flush(self):
        """The lines of the stream of the events not written yet (#1156, ``unpublished`` in the
        state), which the wake-up of the supervisor reads, written in their order through
        ``publish`` (``events.Producer.publish`` in ``devloop run``): an opening before its
        resolution. The first one that cannot be written (``publish`` gives False, or raises)
        stays with those after it, for the next tick; the notices of the mailbox are not sent
        again. A failure never stops the tick."""
        with self._lock:
            lines = self._unpublished(self._load()[QUEUE_SATURATED])
        written = 0
        for line in lines:
            try:
                ok = self.publish([line]) is not False
            except Exception as exc:  # an event never stops the tick
                self.log(f'queue notices: the event not written ({type(exc).__name__})')
                ok = False
            if not ok:
                self.log(f'queue notices: {len(lines) - written} events of the stream not '
                         'written: again at the next tick')
                break
            written += 1
        if written:
            with self._lock:
                st = self._load()[QUEUE_SATURATED]
                st['unpublished'] = self._unpublished(st)[written:]
                self._save()

    def _kept(self, causes, now, threshold):
        """The causes of ``causes``, the state of the saturation (under the lock), whose block
        is begun at ``now``: an episode open, or a count that goes on (``_lasts``: seen in ticks
        not farther apart than the longer of ``threshold`` and ``gap``). Their block lasts while
        any work stays impeded by them (``saturation``)."""
        gap = max(threshold, self.gap)
        kept = set()
        for cause, sub in causes.items():
            if not isinstance(sub, dict):
                continue
            seen = sub.get('seen')
            if (isinstance(sub.get('open'), str) and sub['open']
                    or isinstance(sub.get('since'), (int, float))
                    and isinstance(seen, (int, float)) and 0 <= now - seen <= gap):
                kept.add(cause)
        return kept

    def _saturation_kept(self, now, threshold):
        """``_kept`` of the state of the saturation, read under the lock."""
        with self._lock:
            st = self._load()[QUEUE_SATURATED]
            causes = st.get('causes') if isinstance(st.get('causes'), dict) else {}
            return self._kept(causes, now, threshold)

    def _lasts(self, st, now, threshold):
        """``now``, a tick that sees the condition of ``st`` (under the lock): the start of the
        condition, the first tick that saw it in ticks not farther apart than the longer of
        ``threshold`` and ``gap``. Only a stop of the loop longer than the threshold starts the
        count again, never the normal wait of the loop between two ticks (#1051)."""
        gap = max(threshold, self.gap)
        since, seen = st.get('since'), st.get('seen')
        if (not isinstance(since, (int, float)) or not isinstance(seen, (int, float))
                or not 0 <= now - seen <= gap):
            since = now  # the first tick that sees it, or one after a gap
        st['since'], st['seen'] = since, now
        return since

    @staticmethod
    def _ended(st):
        """The condition of ``st`` no longer holds (under the lock): its open episode, '' for
        none, and the start of that episode, both closed."""
        st['since'] = st['seen'] = None
        episode, since = st.get('open'), st.get('open_since') or 0
        st['open'] = ''
        return episode, since

    # The cap of the authorizations of the supervisor -----------------------------------------
    def cap_refused(self, number, cap, cfg):
        """Issue ``number`` refused because the authorizations of the supervisor of the UTC day
        reached ``cap``: the activation of the condition, or its reopening, within
        ``authorization_cap_notices_per_day``; while it lasts, only the issue added to it."""
        now = self.clock()
        day = day_of(now)
        t = TEXTS.texts(cfg.language)
        out = []
        with self._lock:
            st = self._load()[AUTHORIZATION_CAP]
            if st.get('open') and st.get('day') == day:
                refused = [n for n in st.get('refused') or () if isinstance(n, int)]
                if number not in refused:
                    st['refused'] = refused + [number]
                    self._save()
                self.log(f'queue notices: {AUTHORIZATION_CAP}: issue #{number} refused too, '
                         'in the episode already open: no notice again')
                return
            if st.get('open'):  # an episode of an earlier day: resolved first
                out.append(self._cap_resolution(st, t, 'why_day'))
            episode = str(int(now))
            event = REOPENING if st.get('day') == day else ACTIVATION
            notices = st.get('notices') if isinstance(st.get('notices'), dict) else {}
            sent = notices.get(day) if isinstance(notices.get(day), int) else 0
            limit = cfg.notify.authorization_cap_notices_per_day
            told = sent < limit
            # A reopening is a new episode also when the limit suppresses its notice.
            st.update(open=episode, open_since=now, day=day, event=event, told=told,
                      refused=[number],
                      notices={day: sent + 1 if told else sent})
            self._save()
        if told:
            issues = listed([number])
            label = cfg.labels.ready
            out.append((Notice(condition=AUTHORIZATION_CAP, episode=episode, event=event,
                               urgent=False, stopped=t('cap_what', issues=issues), since=now,
                               action=t('cap_action', label=label, issues=issues),
                               actor=t('cap_actor'), unblocks_itself=True,
                               unblocks_at=t('cap_at', at=midnight_after(now))),
                        t('cap_text', day=day, cap=cap, issues=issues, label=label,
                          limit=limit)))
        else:
            self.log(f'queue notices: {AUTHORIZATION_CAP}:{episode} ({event}): not sent, '
                     f'{sent} notices of the cap today already '
                     f'([notify] authorization_cap_notices_per_day = {limit})')
        for notice, text in out:
            self._send(notice, text)

    def cap_check(self, count, cap, cfg):
        """At each tick: the resolution of the open episode of the cap once the UTC day of its
        refusals is over or ``count``, the authorizations of the supervisor of today (None: not
        known), is below the ``cap`` in force. Always sent, outside the daily limit."""
        now = self.clock()
        t = TEXTS.texts(cfg.language)
        with self._lock:
            st = self._load()[AUTHORIZATION_CAP]
            if not st.get('open'):
                return
            if st.get('day') != day_of(now):
                why = 'why_day'
            elif isinstance(count, int) and count < cap:
                why = 'why_raised'
            else:
                return
            notice, text = self._cap_resolution(st, t, why)
            self._save()
        self._send(notice, text)

    @staticmethod
    def _cap_resolution(st, t, why):
        """The resolution of the open episode of the cap of ``st``, closed (under the lock)."""
        since, episode = st.get('open_since') or 0, st['open']
        st['open'], st['refused'] = '', []
        return (Notice(condition=AUTHORIZATION_CAP, episode=episode, event=RESOLUTION,
                       urgent=False, since=since, unblocks_itself=True),
                t('cap_resolved', why=t(why)))

    # The state and the notices ---------------------------------------------------------------
    def opened(self, condition):
        """The open episode of ``condition`` (#1120, ``sharednotice``): ``(episode, since,
        event, told)``, its identity, its start, its event (the activation for a state written
        before #1120) and whether its notice went (False when a daily limit suppressed it); None
        without one. The stopped queue has no limit, so its episode is always told; one of the
        cap or of the blocked backlog only with ``told`` recorded as true: before #1120 the cap
        did not record it, also when the limit suppressed a reopening, and an episode that does
        not say it counts as not told, never as a notice beyond the limit. The saturation of the
        queue (#1156) has an episode per cause: the one that began first. Only a read: nothing
        is written."""
        with self._lock:
            st = self._load().get(condition) or {}
            if condition == QUEUE_SATURATED:
                causes = st.get('causes') if isinstance(st.get('causes'), dict) else {}
                open_ = [sub for sub in causes.values() if isinstance(sub, dict)
                         and isinstance(sub.get('open'), str) and sub['open']]
                st = min(open_, key=lambda sub: (sub.get('open_since')
                                                 if isinstance(sub.get('open_since'),
                                                               (int, float)) else 0,
                                                 sub['open']), default={})
            episode = st.get('open')
            if not episode or not isinstance(episode, str):
                return None
            since = st.get('open_since')
            since = since if isinstance(since, (int, float)) and not isinstance(since, bool) else 0
            event = st.get('event') if st.get('event') in (ACTIVATION, REOPENING) else ACTIVATION
            return episode, since, event, condition == QUEUE_STOPPED or st.get('told') is True

    def _send(self, notice, text):
        self.log(f'queue notices: {notice.condition}:{notice.episode} ({notice.event})')
        if self.notifier is None:
            return
        # No external channel (#1051): with another backend the event is a line alone.
        tell(self.notifier, text, notice, self.log,
             f'queue notices: {notice.condition}:{notice.episode} ({notice.event})')

    def _load(self):
        """The state, read once (under the lock)."""
        if self._state is not None:
            return self._state
        state = {}
        if self.path is not None:
            try:
                state = json.loads(self.path.read_text(encoding='utf-8'))
                if not isinstance(state, dict):
                    raise ValueError('not an object')
            except FileNotFoundError:
                state = {}
            except (OSError, ValueError) as exc:
                self.log(f'queue notices: {STATE_FILE} is not readable '
                         f'({type(exc).__name__}): started again')
                state = {}
        for condition in (QUEUE_STOPPED, AUTHORIZATION_CAP, QUEUE_BLOCKED, QUEUE_SATURATED):
            if not isinstance(state.get(condition), dict):
                state[condition] = {}
        self._state = state
        return state

    def _save(self):
        """The state written whole (under the lock); a failure is a line in the log."""
        if self.path is None:
            return
        tmp = self.path.with_name(f'.{STATE_FILE}-{os.getpid()}')
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as fh:
                json.dump(self._state, fh, sort_keys=True)
                fh.write('\n')
            os.replace(tmp, self.path)
        except OSError as exc:
            self.log(f'queue notices: {STATE_FILE} not written '
                     f'({exc.strerror or type(exc).__name__})')
