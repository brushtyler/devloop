# shellcheck shell=bash
# Funzioni comuni agli script di ops/: parametri (params.env), --dry-run, conferme, piattaforma.
# Si include con `. "$OPS_DIR/lib.sh"`; non si esegue da solo.
#
# Regole per chi scrive uno script di ops/:
# - ogni azione che cambia qualcosa passa da `run`, `as_user` o `put_file`: con --dry-run la
#   stampano senza farla;
# - prima di agire si controlla lo stato (utente, directory, file): rieseguire non cambia nulla;
# - nessun segreto: gli script non leggono, non scrivono e non stampano chiavi o token.

set -euo pipefail

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
DRY_RUN=0
ASSUME_YES=0
PARAMS_FILE="$OPS_DIR/params.env"
OPS_SHIFT=1
FAILURES=0
WARNINGS=0
# --replace-newer di setup-devloop.sh (#916): put_shared_template sostituisce anche un file
# condiviso dell'host più recente di quello del checkout, o senza una versione leggibile.
OPS_REPLACE_NEWER=0

# La piattaforma su cui gli script sono stati verificati.
VERIFIED_ID=ubuntu
VERIFIED_VERSION=26.04
VERIFIED_ARCH=aarch64

# Lo state_dir di devloop, relativo al clone, che scripts/devloop-pinned usa senza --state-dir
# (.devloop dal #563; mai sotto .ssdlc/, la directory del vecchio motore SSDLC).
OPS_STATE_DIR=.devloop

# I segnaposto @NOME@ che `render` sostituisce nei file dichiarativi (unità, sudoers).
OPS_TEMPLATE_VARS='REPO DEVLOOP_USER SUPERVISOR_USER AGENT_USER DEVLOOP_HOME AGENT_HOME DEVLOOP_CLONE STATE_DIR STATE_PATH LAUNCHER_CMD DEVLOOP_PATH AGENT_PATH SERVICE_NAME REPO_LOCK_DIR REPO_LOCK_GROUP COORDINATION_DIR WATCHDOG_USER WATCHDOG_OPS_DIR SENTINEL_USER DEVLOOP_PROJECTS_DIR DEVLOOP_COMMAND OPS_INSTANCE MAINTENANCE_TIMEOUT MAINTENANCE_ACK_TIMEOUT MAILBOX_OPS_DIR SUPERVISOR_OPS_DIR ROLES_CHECKOUT DEVLOOP_KEY_DIR TURN_HELPER TURN_MEMORY_HIGH TURN_MEMORY_MAX TURN_SWAP_MAX TURNS_MEMORY_MAX ROLE_BOOT_UID ROLE_RESTART_HOUR'

# I turni nelle unità systemd temporanee (ADR 0011, #742): la slice di tutti i turni dell'host,
# in SYSTEMD_DIR, il suo cgroup, il prefisso delle unità del progetto (devloop-turn-<istanza>-) e
# la directory di root dei /tmp dei turni nello state_dir, come in host/turn-unit.sh.
TURNS_SLICE=devloop-turns.slice
TURNS_CGROUP=/sys/fs/cgroup/devloop.slice/devloop-turns.slice
TURN_TMP_NAME=turn-tmp
# La versione minima di systemd, per PrivatePIDs= (ADR 0011, passo 3.8).
SYSTEMD_MIN=257

# Il risveglio del supervisore (#602): setup-supervisor.sh copia questi file, con i parametri,
# nella directory di root SUPERVISOR_OPS_DIR, da cui il supervisore lo esegue. Con loro lo script
# delle caselle (#707).
OPS_SUPERVISOR_FILES='lib.sh host/role-wait.sh host/mailbox.sh'
# La pulizia di done/ delle caselle (#707): le unità template del timer
# devloop-mailbox-prune@<progetto>, in SYSTEMD_DIR una volta per host, e la drop-in dell'istanza
# (host/mailbox-prune-project.conf) con la copia di root da cui gira mailbox.sh prune, come root:
# quella del supervisore (setup-supervisor.sh). MAILBOX_OPS_DIR è quella copia, che
# ensure_mailbox_prune imposta prima di scrivere la drop-in.
OPS_MAILBOX_UNITS='devloop-mailbox-prune@.service devloop-mailbox-prune@.timer'
MAILBOX_OPS_DIR=''
# Il watchdog dei ruoli (#602): setup-supervisor.sh copia questi file, con
# i parametri del progetto, nella directory di root WATCHDOG_OPS_DIR, da cui lo esegue l'istanza
# devloop-role-watchdog@<progetto>; le unità template (OPS_WATCHDOG_UNITS) vanno in SYSTEMD_DIR,
# una volta per host, con una drop-in per istanza (host/role-watchdog-project.conf).
# Con il watchdog, dalla stessa copia, la sentinella dei ruoli a riposo (#684): l'istanza
# devloop-role-sentinel@<progetto>, con le sue unità template (OPS_SENTINEL_UNITS) e la sua
# drop-in (host/role-sentinel-project.conf). devloop-role-watchdog-notify@.service (#744) è
# l'unità di root che passa a devloop notify l'avviso all'operatore del watchdog: senza drop-in,
# con il comando devloop dell'host.
OPS_WATCHDOG_FILES='lib.sh host/role-watchdog.sh host/role-sentinel.sh'
OPS_WATCHDOG_UNITS='devloop-role-watchdog@.service devloop-role-watchdog@.timer devloop-role-watchdog-failed@.service devloop-role-watchdog-notify@.service'
OPS_SENTINEL_UNITS='devloop-role-sentinel@.service devloop-role-sentinel-failed@.service'
# Le sessioni dei ruoli all'avvio dell'host (#926): con il watchdog, l'istanza
# devloop-role-boot@<progetto>, di root, con la sua unità template (OPS_ROLE_BOOT_UNITS) e la sua
# drop-in (host/role-boot-project.conf), abilitata e non avviata: parte all'avvio dell'host, dopo
# il servizio del progetto, ed esegue `devloop --project <progetto> role boot`.
OPS_ROLE_BOOT_UNITS='devloop-role-boot@.service'
# Il riavvio periodico delle sessioni dei ruoli (#950), spento per default: con ROLE_RESTART_HOUR,
# l'istanza devloop-role-restart@<progetto>, di root, con le sue unità template
# (OPS_ROLE_RESTART_UNITS) e le drop-in del servizio (host/role-restart-project.conf) e del timer
# (host/role-restart-timer-project.conf); il timer, abilitato e avviato, la esegue una volta al
# giorno all'ora UTC ROLE_RESTART_HOUR: `devloop --project <progetto> role restart`.
OPS_ROLE_RESTART_UNITS='devloop-role-restart@.service devloop-role-restart@.timer'

# La casella fra i ruoli (#543): sotto COORDINATION_DIR una directory di messaggi per
# destinatario, ciascuna con la sua done/ per i messaggi letti. Tutte di root, del gruppo
# COORDINATION_GROUP (il supervisore, nessun altro), 2770; COORDINATION_DIR 3770 (#685: lo sticky
# bit, così un ruolo non rinomina né sostituisce le directory che contiene). to-coordinator/ del
# coordinatore ritirato non c'è più (ADR 0013, passo 5, #994): si toglie con ops/host/migrate.md,
# "La casella del coordinatore tolta (#994)".
COORDINATION_BOXES='to-supervisor'
# La cartella delle comunicazioni dei ruoli all'operatore (#663), accanto a to-supervisor/, con la
# sua done/ e gli stessi permessi: i ruoli ci scrivono, l'operatore la legge dalla sua shell.
# Non è fra COORDINATION_BOXES: il watchdog dei ruoli ci scrive solo l'avviso all'operatore
# (#744), senza elencarla (watchdog_acls).
COORDINATION_OPERATOR_BOX=to-operator
# L'utente lettore di to-operator/ (#955, ADR 0013, punto 8): COORDINATION_DIR/operator-reader, di
# root, il nome dell'utente di [mailbox] operator_reader dell'overlay, che setup-supervisor.sh vi
# pubblica (ensure_operator_reader) e mailbox.sh legge al posto dell'overlay. Senza il file,
# to-operator/ resta di root.
COORDINATION_OPERATOR_READER=operator-reader
# I battiti dei ruoli (#602): COORDINATION_DIR/heartbeat/<ruolo>, che role-wait.sh scrive a ogni
# avvio e il watchdog dei ruoli legge; la directory è come le caselle, senza done/.
COORDINATION_HEARTBEAT=heartbeat
# Il riposo dei ruoli (#684): COORDINATION_DIR/rest/, di root, del gruppo dei ruoli, 3770 (lo
# sticky bit: ognuno rimuove o sostituisce solo i suoi file). Dentro, di ciascun ruolo, lo stato
# di riposo <ruolo> ("<inizio> <motivo>", che role-wait.sh --rest scrive e role-wait.sh toglie),
# il file del suo lock <ruolo>.lock (tenuto con flock da role-wait.sh --rest mentre aspetta) e,
# della sentinella, il segnale di risveglio <ruolo>.wake ("<ora> <motivo>").
COORDINATION_REST=rest
# La pausa dell'operatore (#685), PAUSE_FILE di devloop/rest.py: rest/pause, "<inizio> pausa", che
# solo il comando devloop dell'host scrive, come root (pause), e toglie (resume). Conta solo il
# file di root (ops_pause_start): i ruoli scrivono in rest/, ma non aprono né chiudono la pausa.
REST_PAUSE=pause
# I ruoli spenti per ordine dell'operatore (#748): rest/roles-off, "<inizio> ruoli-spenti
# <ruoli>" (i ruoli di cui ha chiuso la sessione, "-" se nessuno), che solo il comando devloop
# dell'host scrive, come root (pause --roles-off), e toglie (resume). Vale solo con la pausa
# dell'operatore e solo il file di root (ops_roles_off), come la pausa. "<inizio>
# ruoli-in-chiusura <ruoli>" è il registro di una chiusura non finita del comando: non sono i
# ruoli spenti.
REST_ROLES_OFF=roles-off
# La manutenzione dell'host (#705), MAINTENANCE_FILE di devloop/rest.py: rest/maintenance,
# "<inizio> manutenzione <scadenza> <sezioni>" ("-" al posto della scadenza finché il servizio non
# è fermo), che solo il comando devloop dell'host crea, come root (maintenance start), e toglie
# (maintenance end). Conta solo il file di root (ops_maintenance), come per la pausa.
REST_MAINTENANCE=maintenance
# Il ruolo fermato dall'operatore (#753): rest/<ruolo>.stopped, "<ora> fermato <autore>", che solo
# il comando devloop dell'host scrive, come root (role stop), e toglie (role start, role switch,
# role enable, role disable). Conta solo il file di root (ops_role_stopped), come la pausa: il
# watchdog dei ruoli dice di un ruolo fermo che l'ha fermato l'operatore, invece che è caduto.
REST_STOPPED_SUFFIX=.stopped

# Il flusso degli eventi (#683), come devloop/events.py: la directory dello state_dir che devloop
# run scrive (DIRECTORY), con i segmenti, il segno di vita (ALIVE) e l'identità del flusso. I
# ruoli la leggono come sé stessi, con l'ACL di sola lettura che setup-supervisor.sh mette
# (ensure_events_acl).
EVENTS_DIR=events
EVENTS_ALIVE=alive
# Il lavoro con un ruolo a riposo (#684), HOLD_FILE di devloop/rest.py: devloop run lo scrive nella
# directory del flusso mentre un ruolo è a riposo e c'è lavoro, i controlli di prontezza e le
# implementazioni che non avvia o una coda non vuota ("<prima volta> <ruoli> <lavoro>", con
# "unknown" al posto dei ruoli se non legge il riposo), e lo toglie quando non c'è più. La
# sentinella sveglia i ruoli a riposo; il watchdog lo segnala dopo REST_WAKE_TIMEOUT.
EVENTS_HOLD=hold
# I ruoli accesi del progetto (#751, ROLES di devloop/events.py), "supervisor=on|off
# coordinator=on|off": il supervisore con [roles.supervisor] come tabella, il coordinatore con
# [roles.coordinator]. Li scrivono devloop run al suo avvio e setup-supervisor.sh
# (ensure_role_flags); li leggono il watchdog e la sentinella dei ruoli, che
# non leggono l'overlay (ops_enabled_roles).
EVENTS_ROLES=roles
# Il backend di [notify] (#1050, NOTIFY di devloop/events.py), "mailbox", "telegram" o "none": lo
# scrive devloop run al suo avvio; lo legge il watchdog dei ruoli, che non legge l'overlay
# (ops_notify_mailbox): con "mailbox" il suo avviso all'operatore va in to-operator/ con devloop
# notify, una volta, e non con la sua scrittura diretta.
EVENTS_NOTIFY=notify
# La coda dell'ultimo tick (#685, QUEUE_FILE di devloop/rest.py), "<da quando> <coda>": il
# watchdog dei ruoli la dice durante la pausa dell'operatore, perché il lavoro in attesa non si
# dimentichi.
EVENTS_QUEUE=queue

# Nella home dell'utente degli agent (#438), come CLI_DIRS, CLI_SEALED e CLIS di
# devloop/agentuser.py: le directory delle CLI, di root, del gruppo dell'utente degli agent e con
# lo sticky bit (1770, #517), dove l'utente degli agent crea e sostituisce le proprie voci ma non
# rinomina né rimuove quelle di root; ciò che porta istruzioni, configurazione, plugin o binari,
# dove non scrive nulla, con un segnaposto di root dove non esiste (un file se il nome ha
# un'estensione, altrimenti una directory); le CLI di ~/.local/bin. Un turno non cambia ciò che
# usano i turni dopo.
# ~/.gemini/config è di agy: config.json abilita i plugin, mcp_config.json elenca i server MCP che
# carica, projects i suoi progetti, tutti sigillati; resta dell'utente degli agent solo .migrated.
AGENT_CLI_DIRS=(.claude .codex .gemini .gemini/config .gemini/antigravity-cli)
AGENT_CLI_SEALED=(
    .claude/settings.json .claude/CLAUDE.md .claude/rules .claude/agents .claude/commands
    .claude/skills .claude/hooks .claude/output-styles .claude/plugins
    .codex/config.toml .codex/AGENTS.md .codex/AGENTS.override.md .codex/prompts
    .codex/rules .codex/skills .codex/packages .codex/plugins .codex/memories
    .gemini/settings.json .gemini/GEMINI.md .gemini/config/config.json
    .gemini/config/mcp_config.json .gemini/config/projects
    .gemini/antigravity-cli/settings.json
    .local
)
AGENT_CLIS=(claude codex agy)
# Le sole voci che le CLI possono tenere nelle directory di AGENT_CLI_DIRS (#517), oltre a quelle
# sigillate e alle directory delle CLI, di root: <directory>/<modello del nome>:<tipi>, come
# CLI_ALLOWED di devloop/agentuser.py (f un file, d una directory, l un link: solo una voce di
# AGENT_CLI_LINKS, con la sua regola). Una voce che manca qui si
# aggiunge con una PR, in entrambe le liste; l'overlay può solo toglierne ([agent_user]
# cli_denied).
AGENT_CLI_ALLOWED=(
    .claude/.credentials.json:f '.claude/.credentials.json.*:f' .claude/backups:d .claude/cache:d
    .claude/projects:d .claude/sessions:d .claude/todos:d .claude/shell-snapshots:d
    .claude/statsig:d .claude/plans:d .claude/file-history:d .claude/session-env:d
    .claude/debug:d .claude/ide:d .claude/paste-cache:d .claude/telemetry:d
    .claude/history.jsonl:f .claude/stats-cache.json:f .claude/.last-cleanup:f
    .codex/auth.json:f '.codex/.auth-*:f' .codex/auth.lock:f .codex/auth.json.lock:f
    .codex/.sandbox_migration:fd .codex/.sqlite-maintenance.lock:f .codex/cache:d
    '.codex/goals_1.sqlite*:f' .codex/installation_id:f '.codex/logs_2.sqlite*:f'
    '.codex/memories_1.sqlite*:f' .codex/models_cache.json:f '.codex/queue_1.sqlite*:f'
    .codex/sessions:d .codex/shell_snapshots:d '.codex/state_5.sqlite*:f'
    .codex/thread-writer-locks:d '.codex/thread_history_1.sqlite*:f' .codex/tmp:d
    .gemini/config/.migrated:f
    .gemini/antigravity-cli/antigravity-oauth-token:f .gemini/antigravity-cli/bin:d
    .gemini/antigravity-cli/brain:d .gemini/antigravity-cli/builtin:d
    .gemini/antigravity-cli/cache:d .gemini/antigravity-cli/cli.log:fl
    '.gemini/antigravity-cli/conversation_summaries.db*:f'
    .gemini/antigravity-cli/conversations:d .gemini/antigravity-cli/crashes:d
    .gemini/antigravity-cli/implicit:d .gemini/antigravity-cli/installation_id:f
    .gemini/antigravity-cli/jetbox_summaries_proto.pb:f
    '.gemini/antigravity-cli/jetbox_summaries_proto.pb.*.tmp:f'
    .gemini/antigravity-cli/jetski_state.pbtxt:f
    '.gemini/antigravity-cli/jetski_state.pbtxt.*.tmp:f'
    .gemini/antigravity-cli/last_check.timestamp:f .gemini/antigravity-cli/log:d
    .gemini/antigravity-cli/presence:d .gemini/antigravity-cli/updater:d
)
# Le voci di AGENT_CLI_ALLOWED che possono essere un link (#525), come CLI_LINKS di
# devloop/agentuser.py: <voce>:<directory accanto alla voce>. Il link deve portare a un file di
# quella directory, con il percorso relativo <directory>/<nome> (un solo nome, né . né ..), e
# quella voce deve essere un file regolare, non a sua volta un link che porti altrove; ogni altro
# link con quel nome è rifiutato. agy crea a ogni avvio cli.log -> log/cli-<data>.log.
AGENT_CLI_LINKS=(.gemini/antigravity-cli/cli.log:log)

# agent_cli_link_allowed TARGET INSIDE: il contenuto TARGET di un link di AGENT_CLI_LINKS porta a
# un file della directory INSIDE accanto al link: esattamente INSIDE/<nome>, relativo, <nome>
# né vuoto né . né .., come link_allowed di devloop/agentuser.py.
agent_cli_link_allowed() {
    local target=$1 inside=$2 rest
    case $target in
        "$inside"/*) rest=${target#"$inside"/} ;;
        *) return 1 ;;
    esac
    case $rest in
        '' | . | .. | */*) return 1 ;;
    esac
    return 0
}

# agent_cli_entry_known DIR NAME TYPE [TARGET HOME]: la voce NAME, di tipo TYPE (%y di find),
# della directory delle CLI DIR (relativa alla home) è nella lista, o è sigillata o una directory
# delle CLI; TARGET è il contenuto del link, quando TYPE è l, e HOME la home in cui si trova DIR.
# Torna 0 se è nota (sigillata e directory delle CLI: il proprietario lo controlla chi chiama), 1
# se manca dalla lista, 2 se è nella lista con un altro tipo, 3 se è un link ammesso per quel nome
# che porta fuori dalla sua directory, 4 se porta dentro la sua directory ma a una voce che non è
# un file regolare (un altro link, che potrebbe uscirne, o nulla; senza HOME non si verifica).
agent_cli_entry_known() {
    local dir=$1 name=$2 type=$3 target=${4-} home=${5-} entry pattern types link to matched=0
    for entry in "${AGENT_CLI_DIRS[@]}" "${AGENT_CLI_SEALED[@]}"; do
        [ "$entry" = "$dir/$name" ] && return 0
    done
    for entry in "${AGENT_CLI_ALLOWED[@]}"; do
        pattern=${entry%:*} types=${entry##*:}
        [ "${pattern%/*}" = "$dir" ] || continue
        # shellcheck disable=SC2254 # il modello del nome è un glob
        case $name in
            ${pattern##*/})
                matched=1
                case $types in
                    *"$type"*)
                        [ "$type" = l ] || return 0
                        for link in "${AGENT_CLI_LINKS[@]}"; do
                            [ "${link%:*}" = "$pattern" ] || continue
                            agent_cli_link_allowed "$target" "${link##*:}" || continue
                            to=$home/$dir/$target
                            [ -n "$home" ] && [ -f "$to" ] && ! [ -L "$to" ] && return 0
                            return 4
                        done
                        return 3 ;;
                esac ;;
        esac
    done
    return $((matched + 1))
}
# Le voci che le CLI creano al primo uso dentro AGENT_CLI_DIRS (#494), dove l'utente degli agent
# non crea nulla: setup-agent-user.sh le crea sue (700), come CLI_WRITABLE di
# devloop/agentuser.py. Una CLI che si ferma con `permission denied` su una voce nuova di una
# directory sigillata vuole una voce in più qui (ops/host/migrate.md).
AGENT_CLI_WRITABLE=(.gemini/antigravity-cli/bin)

# La radice della home dell'utente degli agent (ADR 0011, D6, #792), con lo stesso modello delle
# directory delle CLI (#517). La home è di root, 1770, con lo sticky bit: l'utente degli agent vi
# crea voci nuove, e un turno potrebbe lasciarvi ciò che la shell, git, i gestori di pacchetti o
# un altro programma eseguono nei turni dopo. Le voci di AGENT_HOME_SEALED (<nome>:<tipo>, f un
# file, d una directory) sono i file della shell e di avvio: di root e non scrivibili, con un
# segnaposto di root del loro tipo dove mancano (setup-agent-user.sh), che l'utente degli agent
# non crea, non scrive, non rinomina e non rimuove. ~/.config, sigillata intera, copre git
# (~/.config/git), pip, le shell che vi leggono i loro file e il gestore utente di systemd.
AGENT_HOME_SEALED=(
    .profile:f .bashrc:f .bash_profile:f .bash_login:f .bash_logout:f .bash_aliases:f
    .inputrc:f .zshenv:f .zprofile:f .zshrc:f .zlogin:f .zlogout:f .pam_environment:f
    .gitconfig:f .config:d .ssh:d .npmrc:f .yarnrc:f .yarnrc.yml:f .pip:d .pydistutils.cfg:f
    .curlrc:f .wgetrc:f
)
# Le sole altre voci ammesse alla radice della home, dell'utente degli agent (<modello del
# nome>:<tipi>, come AGENT_CLI_ALLOWED), oltre alle directory delle CLI, alle voci sigillate di
# AGENT_CLI_SEALED che vi stanno (~/.local) e a quelle di AGENT_HOME_SEALED: lo stato di Claude
# Code (~/.claude.json e i suoi temporanei), le cache delle CLI e dei test (~/.cache, ~/.npm) e
# le storie delle sessioni interattive dell'operatore. Una voce che manca qui si aggiunge con una
# PR, qui e in HOME_ALLOWED di devloop/agentuser.py (AGENT_HOME_SEALED con HOME_SEALED), che
# devloop controlla prima di ogni turno e rifiuta il turno per le altre; check-host.sh le segnala
# come errori, setup-agent-user.sh come cose da fare a mano.
AGENT_HOME_ALLOWED=(
    .claude.json:f '.claude.json.*:fd' .cache:d .npm:d .bash_history:f .lesshst:f
    .python_history:f .wget-hsts:f
)

# agent_home_sealed_names: i nomi di AGENT_HOME_SEALED, uno per riga.
agent_home_sealed_names() {
    local spec
    for spec in "${AGENT_HOME_SEALED[@]}"; do
        printf '%s\n' "${spec%:*}"
    done
}

# agent_home_entry_known NAME TYPE: la voce NAME, di tipo TYPE (%y di find), alla radice della
# home dell'utente degli agent è una directory delle CLI, una voce sigillata (di AGENT_CLI_SEALED
# o di AGENT_HOME_SEALED: il proprietario e il tipo li controlla chi chiama) o una voce di
# AGENT_HOME_ALLOWED del suo tipo. Torna 0 se è nota, 1 se manca dalle liste, 2 se è in
# AGENT_HOME_ALLOWED con un altro tipo (un link non è mai ammesso).
agent_home_entry_known() {
    local name=$1 type=$2 entry pattern types matched=0
    for entry in "${AGENT_CLI_DIRS[@]}" "${AGENT_CLI_SEALED[@]}" "${AGENT_HOME_SEALED[@]%:*}"; do
        [ "$entry" = "$name" ] && return 0
    done
    for entry in "${AGENT_HOME_ALLOWED[@]}"; do
        pattern=${entry%:*} types=${entry##*:}
        # shellcheck disable=SC2254 # il modello del nome è un glob
        case $name in
            $pattern)
                matched=1
                case $types in *"$type"*) return 0 ;; esac ;;
        esac
    done
    return $((matched + 1))
}

# I file di cron, di at e del linger di systemd-logind (ADR 0011, D7, #792), come li nominano i
# messaggi; sul disco sotto OPS_HOST_ROOT, vuota fuori dai test (host_path). cron e at leggono i
# loro file allow e deny come su Debian e Ubuntu: con il file allow solo chi vi è nominato può
# usarli; senza, tutti tranne chi è nominato nel file deny; senza nessuno dei due, cron tutti e at
# solo root. Le code: la crontab di un utente è un file con il suo nome (crontabs/ su Debian e
# Ubuntu, la directory stessa su altri sistemi), un lavoro di at un file dell'utente.
CRON_ALLOW=/etc/cron.allow
CRON_DENY=/etc/cron.deny
CRON_SPOOLS=(/var/spool/cron/crontabs /var/spool/cron)
AT_ALLOW=/etc/at.allow
AT_DENY=/etc/at.deny
AT_SPOOLS=(/var/spool/cron/atjobs /var/spool/at)
LINGER_DIR=/var/lib/systemd/linger

# host_path PATH: dove sta sul disco il file dell'host PATH (sotto OPS_HOST_ROOT nei test).
host_path() { printf '%s%s' "${OPS_HOST_ROOT:-}" "$1"; }

# ops_listed FILE USER: FILE nomina USER su una riga sua, esattamente: cron (in_file) e at
# (user_in_file) di Debian e Ubuntu tolgono solo l'a capo e confrontano il resto, quindi una riga
# con spazi, tab o un \r intorno al nome non lo nomina, né in un file allow né in un deny.
ops_listed() {
    [ -f "$1" ] && awk -v u="$2" '$0 == u { found = 1 } END { exit !found }' "$1"
}

# jobs_access ALLOW DENY USER DEFAULT: USER può usare cron o at secondo i file dell'host ALLOW e
# DENY, e DEFAULT (allow o deny) senza nessuno dei due. Stampa il motivo (allow-named: ALLOW lo
# nomina; allow-absent: ALLOW non lo nomina; deny-named: DENY lo nomina; deny-absent: DENY non lo
# nomina; none: nessuno dei due file). Torna 0 se USER non può usarli, 1 se può.
jobs_access() {
    local allow deny user=$3 default=$4
    allow=$(host_path "$1") deny=$(host_path "$2")
    if [ -e "$allow" ] || [ -L "$allow" ]; then
        if ops_listed "$allow" "$user"; then echo allow-named; return 1; fi
        echo allow-absent
        return 0
    fi
    if [ -e "$deny" ] || [ -L "$deny" ]; then
        if ops_listed "$deny" "$user"; then echo deny-named; return 0; fi
        echo deny-absent
        return 1
    fi
    echo none
    [ "$default" = deny ]
}

# queued_jobs USER: i file delle code di cron e at con lavori di USER, uno per riga, come li
# nominano i messaggi: la sua crontab, i suoi lavori di at.
queued_jobs() {
    local user=$1 dir on_disk job
    for dir in "${CRON_SPOOLS[@]}"; do
        on_disk=$(host_path "$dir/$user")
        if [ -f "$on_disk" ] || [ -L "$on_disk" ]; then
            printf '%s\n' "$dir/$user"
        fi
    done
    for dir in "${AT_SPOOLS[@]}"; do
        on_disk=$(host_path "$dir")
        [ -d "$on_disk" ] || continue
        while IFS= read -r -d '' job; do
            printf '%s\n' "$dir/${job##*/}"
        done < <(find "$on_disk" -mindepth 1 -maxdepth 1 -user "$user" ! -name '.*' -print0 \
            2>/dev/null)
    done
    return 0
}

# Il /tmp condiviso dell'host (#787): su un tmpfs occupa RAM, e i turni e i test che girano fuori
# da un'unità con il suo /tmp privato (ADR 0011, D8) vi lasciano le loro cache, senza limiti e
# senza pulizia. check-host.sh avvisa quando è un tmpfs occupato oltre SHARED_TMP_MAX_PERCENT, e
# per le directory dell'utente degli agent non modificate da più di SHARED_TMP_MAX_DAYS giorni;
# clean-agent-tmp.sh toglie le sue cache, le directory AGENT_TMP_CACHES. I messaggi nominano
# SHARED_TMP; sul disco sta sotto OPS_HOST_ROOT (host_path).
SHARED_TMP=/tmp
SHARED_TMP_MAX_PERCENT=80
SHARED_TMP_MAX_DAYS=7
AGENT_TMP_CACHES=('jest_*' '*-compile-cache*')

# shared_tmp_usage: "<tipo> <percentuale>" del filesystem di SHARED_TMP, come li dà df (la
# percentuale senza %); nulla, e 1, se df non risponde.
shared_tmp_usage() {
    local out
    out=$(df -P -T -- "$(host_path "$SHARED_TMP")" 2>/dev/null \
        | awk 'NR == 2 { sub(/%$/, "", $6); print $2, $6 }')
    [[ $out =~ ^[^[:space:]]+\ [0-9]+$ ]] || return 1
    printf '%s\n' "$out"
}

# AGENT_TMP_CACHE_NAMES: AGENT_TMP_CACHES come test di find, ( -name P1 -o -name P2 ... ).
AGENT_TMP_CACHE_NAMES=('(')
for _pattern in "${AGENT_TMP_CACHES[@]}"; do
    [ "${#AGENT_TMP_CACHE_NAMES[@]}" = 1 ] || AGENT_TMP_CACHE_NAMES+=(-o)
    AGENT_TMP_CACHE_NAMES+=(-name "$_pattern")
done
AGENT_TMP_CACHE_NAMES+=(')')
unset _pattern

# shared_tmp_dirs USER [DAYS]: le directory di USER direttamente sotto SHARED_TMP, mai un link né
# ciò a cui porta, come le nominano i messaggi, ciascuna terminata da NUL e in ordine: un nome può
# contenere un a capo, e una riga per voce ne farebbe più percorsi (R2-1 della PR #868). Con DAYS
# solo quelle non modificate da più di DAYS giorni, altrimenti solo le cache AGENT_TMP_CACHES.
# Nulla se SHARED_TMP non c'è; 1 se find non riesce a leggerla. Si legge con mapfile -d ''.
shared_tmp_dirs() {
    local user=$1 days=${2:-} dir entry
    local -a test=() found=()
    dir=$(host_path "$SHARED_TMP")
    [ -d "$dir" ] && ! [ -L "$dir" ] || return 0
    if [ -n "$days" ]; then
        test=(-mmin "+$((days * 1440))")
    else
        test=("${AGENT_TMP_CACHE_NAMES[@]}")
    fi
    mapfile -d '' found < <(find -P "$dir" -mindepth 1 -maxdepth 1 -type d -user "$user" \
        "${test[@]}" -print0 2>/dev/null)
    wait "$!" || return 1
    [ "${#found[@]}" -gt 0 ] || return 0
    while IFS= read -r -d '' entry; do
        printf '%s\0' "$SHARED_TMP/${entry##*/}"
    done < <(printf '%s\0' "${found[@]}" | LC_ALL=C sort -z)
}

# shared_tmp_path ENTRY: il percorso sul disco di ENTRY, una voce di shared_tmp_dirs, in
# SHARED_TMP_PATH. Non con $(host_path …): la sostituzione toglierebbe gli a capo finali del nome.
shared_tmp_path() { SHARED_TMP_PATH=${OPS_HOST_ROOT:-}$1; }

# shared_tmp_is_cache USER ENTRY: ENTRY, una voce di shared_tmp_dirs, è ancora una cache di USER
# da togliere: un nome AGENT_TMP_CACHES direttamente sotto SHARED_TMP (senza / né . o ..), una
# directory e non un link, di USER. clean-agent-tmp.sh lo verifica prima di ogni rm.
shared_tmp_is_cache() {
    local user=$1 entry=$2 name found
    [[ $entry == "$SHARED_TMP"/?* ]] || return 1
    name=${entry#"$SHARED_TMP"/}
    [[ $name != */* && $name != . && $name != .. ]] || return 1
    shared_tmp_path "$entry"
    [ -d "$SHARED_TMP_PATH" ] && ! [ -L "$SHARED_TMP_PATH" ] || return 1
    found=$(find -P "$SHARED_TMP_PATH" -maxdepth 0 -type d -user "$user" \
        "${AGENT_TMP_CACHE_NAMES[@]}" -printf x 2>/dev/null) || return 1
    [ "$found" = x ]
}

# shared_tmp_shown ENTRY: ENTRY per i messaggi, citata come la cita bash ($'…') se contiene un
# carattere di controllo, come un a capo, che altrimenti spezzerebbe la riga.
shared_tmp_shown() {
    if [[ $1 == *[[:cntrl:]]* ]]; then
        printf '%q' "$1"
    else
        printf '%s' "$1"
    fi
}

# Le skill di sistema di codex (#743): codex le installa in ~/.codex/skills/.system alla prima
# esecuzione vera (codex exec o una sessione), non al login. Con ~/.codex/skills sigillata non può
# più crearle, e a ogni avvio stampa un errore con `permission denied`. Va quindi eseguito una
# volta prima della chiusura: setup-agent-user.sh e check-host.sh lo segnalano con il comando.
CODEX_SYSTEM_SKILLS=.codex/skills/.system
# codex_first_run_cmd: il comando, come root, che esegue codex una volta come l'utente degli
# agent, nella sua home, senza scrivere nulla fuori dalle sue voci.
codex_first_run_cmd() {
    printf "sudo -iu %q %q exec --skip-git-repo-check -s read-only 'Reply with OK.'" \
        "$AGENT_USER" "$AGENT_HOME/.local/bin/codex"
}

# codex_memories FILE [DEST]: la configurazione di codex FILE spegne in modo esplicito le sue
# memorie (#517), con [features] memories = false, e nessun profilo ([profiles.<nome>.features])
# le riaccende, come codex_config_problems di devloop/agentuser.py: altrimenti codex
# rileggerebbe in un turno le memorie (memories_1.sqlite) che un altro vi ha lasciato. Torna 0
# se è così, 1 se non lo è (con il motivo su stdout). Con DEST, se manca solo la riga (anche
# FILE che non esiste), scrive in DEST FILE con la riga aggiunta (nella tabella [features], o in
# una nuova in fondo) e torna 3; una riga con un altro valore non la cambia: torna 1.
# Python isolato (-I) e senza bytecode (-B): gira come root da qualunque directory, e un modulo
# nella directory corrente non deve essere importato al posto di quello della libreria.
codex_memories() {
    python3 -I -B - "$@" <<'EOF'
import re, sys, tomllib
path, dest = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
LIMIT = 1 << 20


def no(why):
    print(f'{path} {why}')
    sys.exit(1)


def shown(value):
    return str(value).lower() if isinstance(value, bool) else repr(value)


def profiles(data):
    found = data.get('profiles')
    for name, profile in (found.items() if isinstance(found, dict) else ()):
        on = profile.get('features') if isinstance(profile, dict) else None
        if isinstance(on, dict) and 'memories' in on and on['memories'] is not False:
            no(f'imposta [profiles.{name}.features] memories = {shown(on["memories"])}')


try:
    with open(path, 'rb') as fh:
        raw = fh.read(LIMIT + 1)
except FileNotFoundError:
    if dest is None:
        no('non esiste')
    raw = b''
except OSError as exc:
    no(f'non si legge ({exc.strerror})')
if len(raw) > LIMIT:
    no(f'supera {LIMIT} byte')
try:
    text = raw.decode('utf-8')
    data = tomllib.loads(text)
except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
    no(f'non è un TOML valido ({exc})')
features = data.get('features')
if isinstance(features, dict) and 'memories' in features:
    if features['memories'] is not False:
        no(f'imposta [features] memories = {shown(features["memories"])}')
    profiles(data)
    sys.exit(0)
profiles(data)
if dest is None:
    no('non imposta [features] memories = false')
lines = text.splitlines(keepends=True)
header = re.compile(r'[ \t]*\[[ \t]*features[ \t]*\][ \t]*(#.*)?\r?\n?')
for i, line in enumerate(lines):
    if header.fullmatch(line):
        lines[i] = line if line.endswith('\n') else line + '\n'
        lines.insert(i + 1, 'memories = false\n')
        break
else:
    if lines:
        lines[-1] = lines[-1] if lines[-1].endswith('\n') else lines[-1] + '\n'
        lines.append('\n')
    lines += ['[features]\n', 'memories = false\n']
new = ''.join(lines)
try:
    written = tomllib.loads(new).get('features')
except tomllib.TOMLDecodeError:
    written = None
if not (isinstance(written, dict) and written.get('memories') is False):
    no('non imposta [features] memories = false, e la riga non si aggiunge da sola: '
       'aggiungerla a mano')
with open(dest, 'w', encoding='utf-8') as fh:
    fh.write(new)
sys.exit(3)
EOF
}

# agy_trusted_workspaces narrow FILE WORKTREES DEST
# agy_trusted_workspaces check FILE STATE [HOME...]
# trustedWorkspaces della configurazione di agy FILE (~/.gemini/antigravity-cli/settings.json,
# sigillata, #572): le directory di cui agy si fida. L'utente degli agent non ha un clone suo: i
# turni girano nei worktree dello state_dir, e basta la loro directory.
# Una voce sta dentro una directory solo se ci sta come è scritta e anche dove portano i suoi
# link: un link sotto i worktree che porta fuori non è dentro.
# narrow: se trustedWorkspaces manca, o nomina una directory fuori da WORKTREES, scrive in DEST
# FILE con trustedWorkspaces = [WORKTREES] e torna 3; un valore già dentro WORKTREES (anche una
# lista vuota) non lo tocca e torna 0. FILE che non esiste vale {}.
# check: stampa una riga per ogni voce che è o contiene una home (degli utenti del sistema o una
# di HOME), anche attraverso un link, o che è fuori dallo state_dir STATE, e torna 1 se ce n'è;
# FILE che non esiste, o senza trustedWorkspaces, torna 0.
# Torna 1 con il motivo su stdout anche se FILE non si legge o non è un oggetto JSON, o se
# trustedWorkspaces non è una lista di percorsi. Python isolato, come codex_memories.
agy_trusted_workspaces() {
    python3 -I -B - "$@" <<'EOF'
import json, os, pwd, sys
mode, path, base, rest = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
LIMIT = 1 << 20
KEY = 'trustedWorkspaces'


def no(why):
    print(f'{path} {why}')
    sys.exit(1)


def inside(entry, top):
    return entry == top or entry.startswith(top.rstrip('/') + '/')


def tops(directory):
    return {os.path.normpath(directory), os.path.realpath(directory)}


def within(entry, top):
    # entry sta sotto top come è scritta e anche dove portano i suoi link: una voce sotto i
    # worktree che è un link fuori non è più stretta (#572).
    return (any(inside(os.path.normpath(entry), t) for t in tops(top))
            and inside(os.path.realpath(entry), os.path.realpath(top)))


try:
    with open(path, 'rb') as fh:
        raw = fh.read(LIMIT + 1)
except FileNotFoundError:
    raw = b''
except OSError as exc:
    no(f'non si legge ({exc.strerror})')
if len(raw) > LIMIT:
    no(f'supera {LIMIT} byte')
try:
    data = json.loads(raw.decode('utf-8')) if raw.strip() else {}
except (UnicodeDecodeError, ValueError) as exc:
    no(f'non è un JSON valido ({exc})')
if not isinstance(data, dict):
    no('non è un oggetto JSON')
value = data.get(KEY)
if value is not None and not (isinstance(value, list)
                              and all(isinstance(e, str) for e in value)):
    no(f'imposta {KEY} a un valore che non è una lista di percorsi')
entries = value or []
if mode == 'check':
    homes = {p.pw_dir for p in pwd.getpwall() if p.pw_dir.startswith('/')}
    homes |= {h for h in rest if h.startswith('/')}
    homes = set().union(*(tops(h) for h in homes))
    bad = False
    for entry in entries:
        n = os.path.normpath(entry) if entry.startswith('/') else None
        real = os.path.realpath(entry) if n is not None else None
        # Dove porta la voce, per i casi in cui il problema sta lì: un link, o una voce che
        # passa da un link.
        led = f' (porta a {real})'
        held = sorted(h for h in homes if n is not None and inside(h, n))
        held_real = sorted(h for h in homes if real is not None and inside(h, real))
        if n is None:
            print(f'{path}: {KEY} nomina {entry!r}, che non è un percorso assoluto')
        elif held:
            print(f'{path}: {KEY} nomina {entry}, che è o contiene la home {held[0]}')
        elif held_real:
            print(f'{path}: {KEY} nomina {entry}{led}, che è o contiene la home '
                  f'{held_real[0]}')
        elif not any(inside(n, top) for top in tops(base)):
            print(f'{path}: {KEY} nomina {entry}, fuori dallo state_dir {base}')
        elif not within(entry, base):
            print(f'{path}: {KEY} nomina {entry}{led}, fuori dallo state_dir {base}')
        else:
            continue
        bad = True
    sys.exit(1 if bad else 0)
worktrees, dest = os.path.normpath(base), rest[0]
if value is not None and all(e.startswith('/') and within(e, base) for e in entries):
    sys.exit(0)
data[KEY] = [worktrees]
with open(dest, 'w', encoding='utf-8') as fh:
    fh.write(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
sys.exit(3)
EOF
}

# ops_cli_readiness CLI CHI UTENTE HOME DIRECTORY [PERIMETRO...] (#753): la CLI è pronta per
# l'utente di un ruolo (CHI role: supervisore o coordinatore; host: l'agent dell'host), con
# controlli locali, senza avviarla né consumare un turno di modello:
# - installata: un eseguibile CLI nel PATH della sessione di start-role.sh (~/.local/bin,
#   /usr/local/bin, /usr/bin, /bin);
# - login: claude ~/.claude/.credentials.json con claudeAiOauth, codex ~/.codex/auth.json con
#   tokens o OPENAI_API_KEY; se ne legge solo la forma, mai il valore, che non si stampa;
# - fiducia nella DIRECTORY di lavoro: claude projects[DIRECTORY].hasTrustDialogAccepted di
#   ~/.claude.json (la domanda di fiducia, #745), codex [projects."DIRECTORY"] trust_level =
#   "trusted" di ~/.codex/config.toml;
# - approvazione, i modi ammessi dall'operatore (ADR 0002, modificata il 2026-12-01 da #753):
#   claude la modalità auto (permissions.defaultMode = "auto", con le impostazioni dell'utente,
#   del progetto e locali della DIRECTORY, l'ultima che lo dice vince), mai bypassPermissions, e
#   additionalDirectories solo dentro il PERIMETRO; codex Auto-review con la sandbox attiva
#   (approval_policy = "on-request", approvals_reviewer = "auto_review", o "guardian_subagent"
#   nelle versioni che lo chiamano così, sandbox_mode = "workspace-write"), mai
#   danger-full-access né il bypass di approvazioni e sandbox, e [sandbox_workspace_write]
#   writable_roots solo dentro il PERIMETRO, nella configurazione che Codex carica nella
#   DIRECTORY: ~/.codex/config.toml, poi i .codex/config.toml del progetto dalla sua radice (la
#   directory più vicina con uno dei project_root_markers di ~/.codex/config.toml, per default
#   .git; con la lista vuota la DIRECTORY sola) alla DIRECTORY, che prevalgono, poi il profilo di
#   `profile`. start-role.sh impone comunque sandbox e approvazione all'avvio di codex per
#   supervisore e coordinatore, sopra ogni file.
# Il PERIMETRO sono le directory in cui il ruolo può scrivere: la directory di lavoro, il clone
# dei token, la casella fra i ruoli. agy non è ammessa per supervisore e coordinatore finché non è
# provata; per l'agent dell'host se ne verifica solo l'installazione. Stampa una riga per
# controllo, "  ok: …" o "  da fare: …" con il passo; torna 0 se la CLI è pronta, 1 se no.
# Python isolato, come codex_memories: gira come root e legge i file dell'utente.
ops_cli_readiness() {
    python3 -I -B - "$@" <<'EOF'
import json, os, sys, tomllib
cli, who, user, home, workdir, *perimeter = sys.argv[1:]
LIMIT = 1 << 20
missing = []


def ok(text):
    print(f'  ok: {text}')


def todo(text):
    missing.append(text)
    print(f'  da fare: {text}')


def load(path, kind):
    """The content of ``path`` (JSON or TOML), None if it does not exist; a str on an error."""
    try:
        with open(path, 'rb') as fh:
            raw = fh.read(LIMIT + 1)
    except FileNotFoundError:
        return None
    except OSError as exc:
        return f'non si legge ({exc.strerror})'
    if len(raw) > LIMIT:
        return f'supera {LIMIT} byte'
    try:
        text = raw.decode('utf-8')
        data = json.loads(text) if kind == 'json' else tomllib.loads(text)
    except (UnicodeDecodeError, ValueError) as exc:
        return f'non è un {kind.upper()} valido ({type(exc).__name__})'
    return data if isinstance(data, dict) else 'non è un oggetto'


def short(path):
    return '~' + path[len(home):] if path == home or path.startswith(home + '/') else path


def inside(path, tops):
    real = os.path.realpath(path)
    for top in tops:
        top = os.path.realpath(top).rstrip('/') or '/'
        if real == top or real.startswith(top + '/'):
            return True
    return False


as_user = f'sudo -iu {user}'
installed = None
for directory in (os.path.join(home, '.local/bin'), '/usr/local/bin', '/usr/bin', '/bin'):
    path = os.path.join(directory, cli)
    if os.path.isfile(path) and os.access(path, os.X_OK):
        installed = path
        break
if installed:
    ok(f'{cli} installata ({short(installed)})')
else:
    todo(f'installare {cli} per {user}, in ~/.local/bin o nel sistema (ops/README.md, '
         '"Preparare una CLI per un ruolo")')
if cli == 'agy':
    if who == 'role':
        todo('agy non è ammessa per supervisore e coordinatore finché non è provata (ADR 0002, '
             'decisioni riservate all\'operatore, modificata il 2026-12-01 da #753): scegliere '
             'claude o codex')
    else:
        ok('per agy login, fiducia e approvazione non si verificano in locale: controllarli '
           'nella sessione')
    sys.exit(1 if missing else 0)
roots = [workdir, *perimeter]
if cli == 'claude':
    creds = load(os.path.join(home, '.claude/.credentials.json'), 'json')
    oauth = creds.get('claudeAiOauth') if isinstance(creds, dict) else None
    if isinstance(oauth, dict) and any(isinstance(oauth.get(k), str) and oauth.get(k)
                                       for k in ('refreshToken', 'accessToken')):
        ok('login presente (~/.claude/.credentials.json)')
    else:
        todo(f'il login, interattivo: {as_user}, poi claude e /login (~/.claude/.credentials.json '
             f'{"manca" if creds is None else "non ha un login"})')
    state = load(os.path.join(home, '.claude.json'), 'json')
    projects = state.get('projects') if isinstance(state, dict) else None
    entry = {}
    if isinstance(projects, dict):
        for key in (workdir, os.path.realpath(workdir)):
            if isinstance(projects.get(key), dict):
                entry = projects[key]
                break
    if entry.get('hasTrustDialogAccepted') is True:
        ok(f'fiducia nella directory di lavoro {workdir}')
    else:
        todo(f'la fiducia nella directory di lavoro: {as_user}, poi cd {workdir} e claude, e '
             'confermare la domanda di fiducia della cartella (#745)')
    mode, problems = None, []
    for path in (os.path.join(home, '.claude/settings.json'),
                 os.path.join(workdir, '.claude/settings.json'),
                 os.path.join(workdir, '.claude/settings.local.json')):
        data = load(path, 'json')
        if data is None:
            continue
        if isinstance(data, str):
            problems.append(f'{short(path)} {data}')
            continue
        permissions = data.get('permissions')
        permissions = permissions if isinstance(permissions, dict) else {}
        if 'defaultMode' in permissions:
            mode = permissions['defaultMode']
            if mode == 'bypassPermissions':
                problems.append(f'{short(path)} imposta defaultMode = "bypassPermissions"')
        extra = permissions.get('additionalDirectories') or []
        for entry in (extra if isinstance(extra, list) else [extra]):
            if not isinstance(entry, str) or not entry.startswith('/') or not inside(entry, roots):
                problems.append(f'{short(path)} concede additionalDirectories fuori dal '
                                f'perimetro del ruolo: {entry!r}')
    if mode != 'auto':
        problems.insert(0, f'permissions.defaultMode è {json.dumps(mode)}, non "auto"')
    if problems:
        todo('il modo di approvazione: la modalità auto, permissions.defaultMode = "auto" in '
             '~/.claude/settings.json, senza bypassPermissions né directory fuori dal '
             'perimetro (' + '; '.join(problems) + ')')
    else:
        ok('modo di approvazione: la modalità auto')
else:
    auth = load(os.path.join(home, '.codex/auth.json'), 'json')
    if isinstance(auth, dict) and (isinstance(auth.get('tokens'), dict) and auth['tokens']
                                   or isinstance(auth.get('OPENAI_API_KEY'), str)
                                   and auth['OPENAI_API_KEY']):
        ok('login presente (~/.codex/auth.json)')
    else:
        todo(f'il login, interattivo: {as_user}, poi codex login (~/.codex/auth.json '
             f'{"manca" if auth is None else "non ha un login"})')
    config = load(os.path.join(home, '.codex/config.toml'), 'toml')
    if isinstance(config, str):
        todo(f'~/.codex/config.toml {config}: correggerlo')
        sys.exit(1)
    config = config or {}
    projects = config.get('projects')
    entry = {}
    if isinstance(projects, dict):
        for key in (workdir, os.path.realpath(workdir)):
            if isinstance(projects.get(key), dict):
                entry = projects[key]
                break
    if entry.get('trust_level') == 'trusted':
        ok(f'fiducia nella directory di lavoro {workdir}')
    else:
        todo(f'la fiducia nella directory di lavoro: in ~/.codex/config.toml, [projects."{workdir}"] '
             'trust_level = "trusted"')
    # The configuration Codex loads in the working directory, not only the home's: the
    # .codex/config.toml of the project, from its root (below; without one, the working
    # directory alone) down to the working directory, override the home's, the closest
    # last; then the profile of `profile` (#753, finding R1-1 of PR #772). The trust stays in the
    # home's file alone, where Codex reads it.
    origin = {}

    def merge(base, over, label):
        for key, value in over.items():
            if isinstance(value, dict) and isinstance(base.get(key), dict):
                base[key] = merge(dict(base[key]), value, None)
            else:
                base[key] = value
            if label:
                origin[key] = label
        return base

    effective = merge({}, config, '~/.codex/config.toml')
    # The root of the project as Codex finds it (finding R2-1 of PR #772): the nearest directory,
    # from the working directory up, with one of project_root_markers of the home's file (by
    # default .git); with an empty list, the working directory alone. A value Codex would not
    # take as a list of names is refused, rather than guessed.
    markers = config.get('project_root_markers', ['.git'])
    if not isinstance(markers, list) or not all(
            isinstance(m, str) and m and not m.startswith('/') for m in markers):
        todo(f'project_root_markers di ~/.codex/config.toml è {json.dumps(markers)}: una lista di '
             'nomi di file o directory (per default [".git"]), correggerlo')
        sys.exit(1)
    real_workdir = os.path.realpath(workdir)
    chain, directory = [], real_workdir
    while True:
        chain.append(directory)
        if not markers:
            break
        if any(os.path.lexists(os.path.join(directory, m)) for m in markers):
            break
        parent = os.path.dirname(directory)
        if parent == directory:
            chain = [real_workdir]
            break
        directory = parent
    project_files = []
    for directory in reversed(chain):
        if directory == os.path.realpath(home):
            continue
        path = os.path.join(directory, '.codex/config.toml')
        layer = load(path, 'toml')
        if layer is None:
            continue
        label = short(os.path.join(workdir, os.path.relpath(path, real_workdir))) \
            if directory == real_workdir else short(path)
        if isinstance(layer, str):
            todo(f'{label} {layer}: correggerlo')
            sys.exit(1)
        project_files.append(label)
        merge(effective, layer, label)
    profile = effective.get('profile')
    profiles = effective.get('profiles')
    if isinstance(profile, str) and isinstance(profiles, dict) \
            and isinstance(profiles.get(profile), dict):
        merge(effective, profiles[profile], f'il profilo {profile} di {origin.get("profiles")}')

    def source(key):
        return f' ({origin[key]})' if key in origin else ''

    problems = []
    if effective.get('approval_policy') != 'on-request':
        problems.append(f'approval_policy è {json.dumps(effective.get("approval_policy"))}, non '
                        f'"on-request"{source("approval_policy")}')
    if effective.get('approvals_reviewer') not in ('auto_review', 'guardian_subagent'):
        problems.append(f'approvals_reviewer è {json.dumps(effective.get("approvals_reviewer"))}, '
                        f'non "auto_review" (Auto-review){source("approvals_reviewer")}')
    if effective.get('sandbox_mode') != 'workspace-write':
        problems.append(f'sandbox_mode è {json.dumps(effective.get("sandbox_mode"))}, non '
                        f'"workspace-write"{source("sandbox_mode")}')
    for key, value in effective.items():
        if 'dangerously' in key and value:
            problems.append(f'{key} è attivo{source(key)}')
    write = effective.get('sandbox_workspace_write')
    write = write if isinstance(write, dict) else {}
    extra = write.get('writable_roots') or []
    for entry in (extra if isinstance(extra, list) else [extra]):
        if not isinstance(entry, str) or not entry.startswith('/') or not inside(entry, roots):
            problems.append(f'writable_roots concede la scrittura fuori dal perimetro del ruolo: '
                            f'{entry!r}{source("sandbox_workspace_write")}')
    where = '~/.codex/config.toml'
    if project_files:
        where += ', e in ' + ', '.join(project_files) + ' del progetto, che prevale,'
    if problems:
        todo(f'il modo di approvazione: Auto-review con la sandbox attiva, in {where} '
             'approval_policy = "on-request", approvals_reviewer = "auto_review" e sandbox_mode = '
             '"workspace-write", con [sandbox_workspace_write] writable_roots solo dentro il '
             'perimetro (' + '; '.join(problems) + ')')
    else:
        ok('modo di approvazione: Auto-review con la sandbox attiva'
           + (f' (con {", ".join(project_files)} del progetto)' if project_files else ''))
sys.exit(1 if missing else 0)
EOF
}

# ops_role_profile_validate CLI MODELLO EFFORT FORNITORE [CHI] (#1117): controlla la compatibilità
# del profilo del ruolo (CLI, modello, effort e fornitore) prima di cambiare stato o avviare la
# sessione. CHI è role (default, per --check del supervisore: rifiuta agy), host o launch (avvio
# diretto da tabella [roles.supervisor] già configurata). Con OPS_PROFILE_CHECK_FMT=todo stampa
# le righe "  da fare: ..." / "  ok: ..." come ops_cli_readiness; altrimenti il solo motivo su
# stdout. Torna 0 se compatibile, 1 se no. Python isolato, come ops_cli_readiness.
ops_role_profile_validate() {
    python3 -I -B - "$@" <<'EOF'
import os, re, sys
cli, model, effort, provider = sys.argv[1:5]
who = sys.argv[5] if len(sys.argv) > 5 else 'role'
fmt_todo = os.environ.get('OPS_PROFILE_CHECK_FMT') == 'todo'

CLI_EFFORTS = {
    'claude': ('low', 'medium', 'high', 'max'),
    'codex': ('minimal', 'low', 'medium', 'high', 'xhigh'),
    'agy': ('minimal', 'low', 'medium', 'high', 'xhigh', 'max'),
}
CLI_PROVIDERS = {'claude': 'anthropic', 'codex': 'openai'}
MODEL_PROVIDERS = (('claude-', 'anthropic'), ('gpt-', 'openai'), ('gemini-', 'google'))
KNOWN_PROVIDERS = frozenset(p for _, p in MODEL_PROVIDERS)
errors = []


def prefix_provider(name):
    low = name.lower()
    for pref, prov in MODEL_PROVIDERS:
        if low.startswith(pref):
            return prov
    return ''


def agy_suffix(name):
    for level in CLI_EFFORTS['agy']:
        if name.endswith('-' + level) and len(name) > len(level) + 1:
            return level
    return ''


if cli not in CLI_EFFORTS:
    errors.append(f"CLI sconosciuta: '{cli}' (claude, codex o agy)")
elif cli == 'agy' and who == 'role':
    errors.append("agy non è ammessa per il supervisore finché non è provata (ADR 0002): "
                  "scegliere claude o codex")

if model and not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}', model):
    errors.append(f"modello non valido: '{model}'")

norm_provider = provider.strip().lower() if provider else ''
if provider and not re.fullmatch(r'[a-z0-9][a-z0-9_-]{0,31}', norm_provider):
    errors.append(f"fornitore non valido: '{provider}'")

if cli in CLI_EFFORTS and model:
    cli_prov = CLI_PROVIDERS.get(cli, '')
    known = prefix_provider(model)
    if cli_prov and known and known != cli_prov:
        errors.append(f"profilo non supportato: il modello '{model}' appartiene al fornitore "
                      f"'{known}', non compatibile con la CLI '{cli}'")
    if norm_provider and known and known != norm_provider:
        errors.append(f"profilo non supportato: il modello '{model}' appartiene al fornitore "
                      f"'{known}', non a '{norm_provider}'")
    if cli_prov and norm_provider in KNOWN_PROVIDERS and norm_provider != cli_prov:
        errors.append(f"profilo non supportato: il fornitore '{norm_provider}' non è compatibile "
                      f"con la CLI '{cli}' (atteso '{cli_prov}')")
elif cli in CLI_EFFORTS and norm_provider:
    cli_prov = CLI_PROVIDERS.get(cli, '')
    if cli_prov and norm_provider in KNOWN_PROVIDERS and norm_provider != cli_prov:
        errors.append(f"profilo non supportato: il fornitore '{norm_provider}' non è compatibile "
                      f"con la CLI '{cli}' (atteso '{cli_prov}')")

if effort and cli in CLI_EFFORTS:
    allowed = CLI_EFFORTS[cli]
    if effort not in allowed:
        errors.append(f"profilo non supportato: effort '{effort}' non supportato da {cli} "
                      f"(ammessi: {', '.join(allowed)})")
    elif cli == 'agy' and model:
        suffix = agy_suffix(model)
        if suffix and suffix != effort:
            errors.append(f"profilo non supportato: effort '{effort}' contraddice il suffisso "
                          f"'{suffix}' del modello '{model}'")

if errors:
    for err in errors:
        print(f'  da fare: {err}' if fmt_todo else err)
    sys.exit(1)
if fmt_todo:
    parts = [f'CLI {cli}']
    if model:
        parts.append(f'modello {model}')
    if effort:
        parts.append(f'effort {effort}')
    if norm_provider:
        parts.append(f'fornitore {norm_provider}')
    print('  ok: profilo compatibile (' + ', '.join(parts) + ')')
sys.exit(0)
EOF
}

# ops_cli_profile_inspect CLI HOME WORKDIR [REQ_MODEL] [REQ_EFFORT] [REQ_ORIGIN] (#1117): legge
# la configurazione a strati della CLI (stessa precedenza di ops_cli_readiness) e stampa profilo
# richiesto, profilo effettivo previsto e origine della configurazione, indicando effort
# "sconosciuto" quando la CLI non lo attesta nei propri file e [roles.supervisor] non lo imposta.
# Python isolato, senza avviare la CLI né leggere credenziali.
ops_cli_profile_inspect() {
    python3 -I -B - "$@" <<'EOF'
import json, os, sys, tomllib
cli = sys.argv[1]
home = sys.argv[2] if len(sys.argv) > 2 else ''
workdir = sys.argv[3] if len(sys.argv) > 3 else ''
req_model = sys.argv[4] if len(sys.argv) > 4 else ''
req_effort = sys.argv[5] if len(sys.argv) > 5 else ''
req_origin = sys.argv[6] if len(sys.argv) > 6 and sys.argv[6] else 'overlay [roles.supervisor]'
LIMIT = 1 << 20


def load(path, kind):
    if not path:
        return None
    try:
        with open(path, 'rb') as fh:
            raw = fh.read(LIMIT + 1)
    except OSError:
        return None
    if len(raw) > LIMIT:
        return None
    try:
        text = raw.decode('utf-8')
        data = json.loads(text) if kind == 'json' else tomllib.loads(text)
    except (UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def short(path):
    if home and (path == home or path.startswith(home + '/')):
        return '~' + path[len(home):]
    return path


def cli_config_effort():
    if cli == 'claude':
        effort, src = '', ''
        paths = []
        if home:
            paths.append(os.path.join(home, '.claude/settings.json'))
        if workdir:
            paths.append(os.path.join(workdir, '.claude/settings.json'))
            paths.append(os.path.join(workdir, '.claude/settings.local.json'))
        for path in paths:
            data = load(path, 'json')
            if not isinstance(data, dict):
                continue
            val = data.get('effortLevel')
            if isinstance(val, str) and val.strip():
                effort, src = val.strip(), f'{short(path)} (effortLevel)'
            env = data.get('env')
            if isinstance(env, dict):
                ev = env.get('CLAUDE_CODE_EFFORT_LEVEL')
                if isinstance(ev, str) and ev.strip():
                    effort, src = ev.strip(), f'{short(path)} (env.CLAUDE_CODE_EFFORT_LEVEL)'
        return effort, src
    if cli == 'codex':
        config = load(os.path.join(home, '.codex/config.toml'), 'toml') if home else None
        config = config if isinstance(config, dict) else {}
        origin = {}

        def merge(base, over, label):
            for key, value in over.items():
                if isinstance(value, dict) and isinstance(base.get(key), dict):
                    base[key] = merge(dict(base[key]), value, None)
                else:
                    base[key] = value
                if label:
                    origin[key] = label
            return base

        effective = merge({}, config, '~/.codex/config.toml') if config else {}
        markers = config.get('project_root_markers', ['.git'])
        if workdir and isinstance(markers, list) and all(
                isinstance(m, str) and m and not m.startswith('/') for m in markers):
            real_workdir = os.path.realpath(workdir)
            chain, directory = [], real_workdir
            while True:
                chain.append(directory)
                if not markers or any(os.path.lexists(os.path.join(directory, m)) for m in markers):
                    break
                parent = os.path.dirname(directory)
                if parent == directory:
                    chain = [real_workdir]
                    break
                directory = parent
            real_home = os.path.realpath(home) if home else ''
            for directory in reversed(chain):
                if real_home and directory == real_home:
                    continue
                path = os.path.join(directory, '.codex/config.toml')
                layer = load(path, 'toml')
                if not isinstance(layer, dict):
                    continue
                label = short(os.path.join(workdir, os.path.relpath(path, real_workdir))) \
                    if directory == real_workdir else short(path)
                merge(effective, layer, label)
        profile = effective.get('profile')
        profiles = effective.get('profiles')
        if isinstance(profile, str) and isinstance(profiles, dict) \
                and isinstance(profiles.get(profile), dict):
            merge(effective, profiles[profile], f'profilo {profile} di {origin.get("profiles", "~/.codex/config.toml")}')
        val = effective.get('model_reasoning_effort')
        if isinstance(val, str) and val.strip():
            src = origin.get('model_reasoning_effort', '~/.codex/config.toml')
            return val.strip(), f'{src} (model_reasoning_effort)'
        return '', ''
    return '', ''


cfg_effort, cfg_src = cli_config_effort()
model_txt = req_model or 'non impostato'
req_effort_txt = req_effort or 'non impostato'
if req_effort:
    eff_effort = req_effort
    eff_origin = f'{req_origin} (opzione CLI all\'avvio)'
    if cfg_effort:
        eff_origin += f'; prevale su {cfg_src}'
elif cfg_effort:
    eff_effort = cfg_effort
    eff_origin = f'modello da {req_origin}; effort da {cfg_src}'
else:
    eff_effort = 'sconosciuto'
    eff_origin = f'modello da {req_origin}; effort non attestato dalla CLI'

print(f'  ok: profilo richiesto: CLI {cli}, modello {model_txt}, effort {req_effort_txt} '
      f'(origine: {req_origin})')
print(f'  ok: profilo effettivo previsto: CLI {cli}, modello {model_txt}, effort {eff_effort} '
      f'(origine: {eff_origin})')
EOF
}

# overlay_declares_app FILE ROLE: l'overlay FILE ha la tabella [apps.ROLE]. Un overlay che manca o
# non si legge non dichiara nulla.
overlay_declares_app() {
    [ -f "$1" ] && python3 -I -B - "$1" "$2" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        data = tomllib.load(fh)
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(1)
apps = data.get('apps')
sys.exit(0 if isinstance(apps, dict) and isinstance(apps.get(sys.argv[2]), dict) else 1)
EOF
}

# ops_devloop_keys OVERLAY: divide DEVLOOP_KEYS fra le chiavi richieste nella key_dir di devloop
# (DEVLOOP_KEYS_REQUIRED) e quelle soltanto riconosciute (DEVLOOP_KEYS_OPTIONAL), #569. Con il
# default, la chiave dell'implementer è richiesta solo se OVERLAY dichiara [apps.implementer]:
# un'installazione senza quell'app non la deve avere. Un DEVLOOP_KEYS di params.env le richiede
# tutte.
ops_devloop_keys() {
    local role
    DEVLOOP_KEYS_REQUIRED=$DEVLOOP_KEYS
    DEVLOOP_KEYS_OPTIONAL=
    if [ "$DEVLOOP_KEYS_EXPLICIT" = 0 ] && ! overlay_declares_app "$1" implementer; then
        DEVLOOP_KEYS_REQUIRED=
        for role in $DEVLOOP_KEYS; do
            if [ "$role" = implementer ]; then
                DEVLOOP_KEYS_OPTIONAL=$role
            else
                DEVLOOP_KEYS_REQUIRED="${DEVLOOP_KEYS_REQUIRED:+$DEVLOOP_KEYS_REQUIRED }$role"
            fi
        done
    fi
}

# I testi pubblicati nominano i parametri, non i percorsi dell'host (#583). I parametri che hanno
# per valore un percorso, sostituiti dal più lungo (STATE_DIR è STATE_PATH, lo state_dir risolto),
# e quelli che sono nomi di utenti dei ruoli, sostituiti solo da soli e solo se non sono i default
# documentati (OPS_PUBLIC_USERS, come PUBLIC_USERS di devloop/redact.py).
OPS_REDACT_PATHS='STATE_DIR DEVLOOP_KEY_DIR SUPERVISOR_KEY_DIR DEVLOOP_HOME AGENT_HOME SUPERVISOR_HOME COORDINATION_DIR SUPERVISOR_OPS_DIR WATCHDOG_OPS_DIR LAUNCHER_DIR REPO_LOCK_DIR SYSTEMD_DIR SUDOERS_FILE AGENT_SUDOERS_FILE TMPFILES_FILE DEVLOOP_PROJECTS_DIR DEVLOOP_COMMAND TURN_HELPER'
OPS_REDACT_USERS='DEVLOOP_USER AGENT_USER SUPERVISOR_USER WATCHDOG_USER SENTINEL_USER'
# Gli altri nomi dell'installazione, sostituiti da soli e nei nomi dei percorsi e delle unità
# ($SYSTEMD_DIR/$SERVICE_NAME.service), alle condizioni degli utenti.
OPS_REDACT_NAMES='SERVICE_NAME'
# La mappa delle sostituzioni che setup-devloop.sh scrive nello state_dir e devloop legge
# all'avvio (MAP_FILE di devloop/redact.py).
OPS_REDACT_FILE=redactions.json

# ops_redactions: la mappa delle sostituzioni dei parametri risolti (ops_load_params), in JSON:
# {"paths": {NOME: percorso}, "users": {NOME: utente}, "names": {NOME: valore}, "app_prefix":
# APP_PREFIX}. Nessuna chiave letta: solo i valori dei parametri.
ops_redactions() {
    local name value
    local -a args=("$APP_PREFIX")
    for name in $OPS_REDACT_PATHS; do
        value=${!name:-}
        [ "$name" = STATE_DIR ] && value=$STATE_PATH
        args+=("path:$name=$value")
    done
    for name in $OPS_REDACT_USERS; do
        args+=("user:$name=${!name:-}")
    done
    for name in $OPS_REDACT_NAMES; do
        args+=("name:$name=${!name:-}")
    done
    python3 -I -B - "${args[@]}" <<'EOF'
import json, sys
data = {'paths': {}, 'users': {}, 'names': {}, 'app_prefix': sys.argv[1]}
for arg in sys.argv[2:]:
    kind, _, rest = arg.partition(':')
    name, _, value = rest.partition('=')
    if value:
        data[{'path': 'paths', 'user': 'users', 'name': 'names'}[kind]][name] = value
print(json.dumps(data, indent=2))
EOF
}

# ops_redact_filter MAP: copia lo standard input sull'output, una riga alla volta, con i nomi dei
# parametri della mappa MAP (ops_redactions) al posto dei valori dell'host: i percorsi dal più
# lungo e fino alla fine di un nome ($STATE_DIR/worktrees/...), i file di chiave come ruolo
# dell'app (<chiave dell'app dispatcher>), gli altri nomi ($SERVICE_NAME, anche nel nome
# dell'unità), le unità dei turni (<unità del turno>) e il progetto nelle altre unità del
# progetto (devloop-role-watchdog@$PROJECT, #929), gli utenti da soli (<DEVLOOP_USER>). La
# stessa regola di devloop/redact.py, qui perché le copie di root dei ruoli hanno solo i file di ops/.
ops_redact_filter() {
    python3 -I -B -u -c '
import json, re, sys
data = json.loads(sys.argv[1])
prefix = data.get("app_prefix") or ""
public = {"devloop", "devloop-agent", "supervisor", "coordinator", "role-watchdog",
          "role-sentinel", "root"}
paths = {}
for name, value in data.get("paths", {}).items():
    value = value.rstrip("/")
    if value.startswith("/") and value.count("/") >= 2 and value not in paths:
        paths[value] = name
users = {}
for name, value in data.get("users", {}).items():
    if len(value) >= 3 and value not in public and value not in users:
        users[value] = name
names = {}
for name, value in data.get("names", {}).items():
    if len(value) >= 3 and value not in public and re.fullmatch(r"[A-Za-z0-9_@-]+", value) \
            and value not in names:
        names[value] = name
def alt(values):
    return "|".join(re.escape(v) for v in sorted(values, key=lambda v: (-len(v), v)))
path_re = re.compile(r"(?<![\w.-])(" + alt(paths) + r")(?![\w.-])") if paths else None
user_re = re.compile(r"(?<![\w./-])(" + alt(users) + r")(?![\w/-])") if users else None
name_re = re.compile(r"(?<![\w.@-])(" + alt(names) + r")(?![\w@-])") if names else None
key_re = re.compile(r"(?<![\w.-])([A-Za-z0-9][A-Za-z0-9-]*)\.\d{4}-\d{2}-\d{2}\.private-key\.pem\b")
turn_re = re.compile(r"(?<![\w.@-])devloop-turn-(?:_default|[a-z0-9][a-z0-9-]*)-[0-9a-f]{12}(?![\w@-])")
units = ("devloop-failed", "devloop-mailbox-prune", "devloop-maintenance", "devloop-role-boot",
         "devloop-role-restart", "devloop-role-sentinel", "devloop-role-sentinel-failed",
         "devloop-role-watchdog", "devloop-role-watchdog-failed", "devloop-role-watchdog-notify")
unit_re = re.compile(r"(?<![\w.@-])(" + "|".join(re.escape(u) for u in units)
                     + r")@[a-z0-9][a-z0-9-]*(?![\w@-])")
def key(m):
    slug = m.group(1)
    return ("<chiave dell\x27app %s>" % slug[len(prefix):]) if prefix and slug.startswith(prefix) \
        and len(slug) > len(prefix) else "<chiave di un\x27app>"
sys.stdin.reconfigure(errors="replace")
for line in sys.stdin:
    if path_re:
        line = path_re.sub(lambda m: "$" + paths[m.group(1)], line)
    line = key_re.sub(key, line)
    if name_re:
        line = name_re.sub(lambda m: "$" + names[m.group(1)], line)
    line = turn_re.sub("<unità del turno>", line)
    line = unit_re.sub(lambda m: m.group(1) + "@$PROJECT", line)
    if user_re:
        line = user_re.sub(lambda m: "<%s>" % users[m.group(1)], line)
    sys.stdout.write(line)
' "$1"
}

say() { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
ok() { printf '  ok: %s\n' "$*"; }
todo() { printf '  da fare a mano: %s\n' "$*"; }
warn() { WARNINGS=$((WARNINGS + 1)); printf '  ATTENZIONE: %s\n' "$*"; }
fail() { FAILURES=$((FAILURES + 1)); printf '  ERRORE: %s\n' "$*"; }
die() { printf '%s: %s\n' "$(basename "$0")" "$*" >&2; exit 1; }

# Le opzioni comuni a tutti gli script. Imposta OPS_SHIFT con il numero di argomenti usati;
# torna 1 su un'opzione sconosciuta.
ops_common_arg() {
    OPS_SHIFT=1
    case $1 in
        --dry-run) DRY_RUN=1 ;;
        --yes | -y) ASSUME_YES=1 ;;
        --params)
            [ $# -ge 2 ] || die '--params vuole un file'
            PARAMS_FILE=$2
            OPS_SHIFT=2
            ;;
        --params=*) PARAMS_FILE=${1#--params=} ;;
        *)
            printf '%s: opzione sconosciuta: %s (vedi --help)\n' "$(basename "$0")" "$1" >&2
            return 1
            ;;
    esac
}

OPS_COMMON_HELP='Opzioni comuni:
  --params FILE   i parametri (default: ops/params.env, da copiare da ops/params.env.example)
  --dry-run       stampa le azioni senza farle
  --yes           non chiede conferma su una piattaforma diversa da quella verificata
  -h, --help      questo aiuto'

_require_name() {
    [[ ${!1} =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "$1 non è un nome utente valido: '${!1}'"
}

_require_abs() {
    [[ ${!1} =~ ^/[A-Za-z0-9._/-]*$ ]] || die "$1 deve essere un percorso assoluto senza spazi: '${!1}'"
}

# ops_path_problem VALUE: niente, con 0, se ogni componente del PATH VALUE è un percorso assoluto;
# altrimenti il primo problema (un componente vuoto, o quello relativo), con 1 (#738). Un
# componente vuoto ('::', ':' iniziale o finale) vale come la directory corrente: git e le CLI
# lanciati nel worktree risolverebbero lì un eseguibile, anche uno versionato nel repository.
ops_path_problem() {
    local rest part
    case $1 in
        '' | :* | *: | *::*) printf '%s' "un componente vuoto ('::', ':' iniziale o finale)"; return 1 ;;
    esac
    rest=$1:
    while [ -n "$rest" ]; do
        part=${rest%%:*}
        rest=${rest#*:}
        [[ $part == /* ]] || { printf "il componente relativo '%s'" "$part"; return 1; }
    done
}

# OPS_PATH_HELP: come correggere un PATH rifiutato da ops_path_problem.
OPS_PATH_HELP="ogni componente deve essere una directory assoluta, perché git e le CLI lanciati nel worktree risolverebbero lì un componente relativo o vuoto (#738)"

# ops_refuse_command_project FILE: si ferma se FILE è il file di progetto del comando devloop
# (DEVLOOP_PROJECTS_DIR/params-<progetto>.env, da ops/host/devloop-command-project, #588), che
# ha lo stesso schema di nome dei parametri dell'installazione ma non è uno script di shell: il
# comando lo legge riga per riga, e caricarlo con '.' eseguirebbe i suoi valori con spazi (#785).
# Lo riconosce dalla prima riga del template, senza eseguirlo, e nomina il file giusto: con
# WATCHDOG_OPS_DIR nel file, anche la copia di root dei parametri del progetto.
ops_refuse_command_project() {
    local first='' line copy=''
    { IFS= read -r first <"$1"; } 2>/dev/null || true
    [[ $first == "# Un progetto del comando devloop dell'host (ops/host/devloop-command-project"* ]] \
        || return 0
    while IFS= read -r line || [ -n "$line" ]; do
        case $line in WATCHDOG_OPS_DIR=/*) copy=${line#*=} ;; esac
    done <"$1"
    [[ $copy =~ ^/[A-Za-z0-9._/-]*$ ]] && copy=", o la sua copia di root $copy/params.env" || copy=
    die "$1 è il file di progetto del comando devloop (ops/host/devloop-command-project, #588), che si legge e non si esegue: non sono i parametri dell'installazione. Passare a --params i parametri del progetto: ops/params.env del checkout o la sua copia per progetto (ops/params-<progetto>.env)$copy; mai DEVLOOP_PROJECTS_DIR/params-<progetto>.env (#785)"
}

# Legge params.env, completa i valori derivati e li controlla: finiscono in sudoers e in
# un'unità systemd, quindi si accettano solo forme note.
ops_load_params() {
    [ -f "$PARAMS_FILE" ] || die "manca $PARAMS_FILE: copiare ops/params.env.example in ops/params.env e adattarlo"
    ops_refuse_command_project "$PARAMS_FILE"
    set -a
    # shellcheck disable=SC1090
    . "$PARAMS_FILE"
    set +a
    : "${REPO:?REPO non impostato in $PARAMS_FILE}"
    : "${APP_PREFIX:?APP_PREFIX non impostato in $PARAMS_FILE}"
    # Più progetti sullo stesso host (ADR 0006, R8): con PROJECT i default sono del progetto,
    # con un utente di sistema per progetto (D6) e l'istanza devloop@<progetto> dell'unità
    # template. Senza, un solo progetto con devloop.service, come prima. Ogni valore scritto in
    # params.env vale anche con PROJECT: un host che passa all'istanza tiene così i suoi utenti,
    # i suoi clone e le sue key_dir (#563).
    : "${PROJECT:=}"
    if [ -n "$PROJECT" ]; then
        [[ $PROJECT =~ ^[a-z0-9]([a-z0-9-]{0,14}[a-z0-9])?$ ]] \
            || die "PROJECT ammette minuscole, cifre e '-' interni, al più 16 caratteri: '$PROJECT'"
        # Il suffisso -agent è dell'utente degli agent: con PROJECT=x-agent, devloop-x-agent
        # sarebbe l'utente degli agent del progetto x, e con PROJECT=agent devloop-agent quello
        # dell'installazione senza PROJECT. Così i nomi derivati non coincidono mai fra ruoli né
        # fra progetti.
        [[ $PROJECT != agent && $PROJECT != *-agent ]] \
            || die "PROJECT non può essere 'agent' né finire con '-agent': devloop-$PROJECT sarebbe l'utente degli agent di un altro progetto"
        : "${DEVLOOP_USER:=devloop-$PROJECT}"
        : "${AGENT_USER:=devloop-$PROJECT-agent}"
        : "${SERVICE_NAME:=devloop@$PROJECT}"
        : "${SUDOERS_FILE:=/etc/sudoers.d/devloop-supervisor-$PROJECT}"
        : "${AGENT_SUDOERS_FILE:=/etc/sudoers.d/devloop-agent-$PROJECT}"
        # Il supervisore ha un utente per ruolo e per insieme di app (ADR 0002,
        # precisazione del 2026-11-24 su #643, che precisa quella di #629): la chiave della loro
        # app vale per tutti i repository dell'insieme, e utenti per progetto dentro un insieme
        # proteggerebbero poco. Il nome di default viene dall'insieme (APP_SET), non dal
        # progetto; utente, home, key_dir (una sola copia della chiave) e login della CLI sono
        # dell'insieme. Restano del progetto la sessione, la casella con il suo gruppo, lo
        # state_dir, il clone e i sudoers. Un utente di ruolo si condivide solo fra progetti dello
        # stesso insieme (ops_check_host_users).
        if [ -z "${SUPERVISOR_USER:-}" ]; then
            : "${APP_SET:=${APP_PREFIX%-}}"
            [[ $APP_SET =~ ^[a-z0-9]([a-z0-9-]{0,18}[a-z0-9])?$ ]] \
                || die "APP_SET, il nome dell'insieme di app nei nomi degli utenti dei ruoli, ammette minuscole, cifre e '-' interni, al più 20 caratteri: '$APP_SET' (per default APP_PREFIX senza il '-' finale; scriverlo in params.env, uguale per tutti i progetti dell'insieme)"
            : "${SUPERVISOR_USER:=supervisor-$APP_SET}"
        fi
        : "${COORDINATION_GROUP:=devloop-roles-$PROJECT}"
        # L'helper dei turni (ADR 0011, #742): del progetto, con i suoi parametri.
        : "${TURN_HELPER:=/usr/local/sbin/devloop-turn-unit-$PROJECT}"
        # La key_dir del supervisore è dell'insieme, nella sua home (una sola copia della chiave);
        # il suo clone del repository gestito è del progetto.
        : "${SUPERVISOR_KEY_DIR:=${SUPERVISOR_HOME:-/home/$SUPERVISOR_USER}/.ghapps}"
        : "${SUPERVISOR_CLONE:=${SUPERVISOR_HOME:-/home/$SUPERVISOR_USER}/devloop-$PROJECT}"
        # Con SOURCE_REPO, il clone della sorgente da cui il supervisore conia i token della sua
        # app (#571), al tag SOURCE_REF del progetto.
        : "${SUPERVISOR_SOURCE_CLONE:=${SUPERVISOR_HOME:-/home/$SUPERVISOR_USER}/devloop-source-$PROJECT}"
        # La casella fra i ruoli (#543) è del progetto, come la sveglia del supervisore che la
        # legge.
        : "${COORDINATION_DIR:=/var/lib/devloop-coordination-$PROJECT}"
        # La copia di root del risveglio del supervisore e il watchdog dei ruoli (#602): del
        # progetto, con un utente del watchdog per progetto, che entra solo nella sua casella.
        : "${SUPERVISOR_OPS_DIR:=/usr/local/lib/devloop-supervisor-$PROJECT}"
        : "${WATCHDOG_OPS_DIR:=/usr/local/lib/devloop-role-watchdog-$PROJECT}"
        : "${WATCHDOG_USER:=role-watchdog-$PROJECT}"
        # La sentinella dei ruoli a riposo (#684): un utente per progetto, come il watchdog.
        : "${SENTINEL_USER:=role-sentinel-$PROJECT}"
        # L'avviatore della sorgente a parte, dal tag SOURCE_REF del progetto (#573): una
        # directory per progetto, così due progetti con tag diversi non si sovrascrivono a
        # turno lo stesso file.
        : "${LAUNCHER_DIR:=/usr/local/lib/devloop/$PROJECT}"
        [ "$SERVICE_NAME" = "devloop@$PROJECT" ] \
            || die "con PROJECT il servizio è l'istanza devloop@$PROJECT dell'unità template: '$SERVICE_NAME'"
    fi
    : "${DEVLOOP_USER:=devloop}"
    : "${SUPERVISOR_USER:=supervisor}"
    : "${AGENT_USER:=devloop-agent}"
    : "${DEFAULT_BRANCH:=main}"
    : "${GITHUB_OWNER_TYPE:=user}"
    : "${DEVLOOP_HOME:=/home/$DEVLOOP_USER}"
    : "${SUPERVISOR_HOME:=/home/$SUPERVISOR_USER}"
    : "${AGENT_HOME:=/home/$AGENT_USER}"
    : "${DEVLOOP_CLONE:=$DEVLOOP_HOME/${REPO#*/}}"
    : "${SUPERVISOR_CLONE:=$SUPERVISOR_HOME/${REPO#*/}}"
    : "${STATE_DIR:=$OPS_STATE_DIR}"
    : "${DEVLOOP_KEY_DIR:=$DEVLOOP_HOME/.ghapps}"
    : "${SUPERVISOR_KEY_DIR:=$SUPERVISOR_HOME/.ghapps}"
    # Un DEVLOOP_KEYS scritto in params.env è autorevole: ogni chiave elencata è richiesta. Il
    # default comprende implementer, ma la sua chiave è richiesta solo se l'overlay del progetto
    # dichiara [apps.implementer] (#569; ops_devloop_keys).
    DEVLOOP_KEYS_EXPLICIT=0
    [ -n "${DEVLOOP_KEYS:-}" ] && DEVLOOP_KEYS_EXPLICIT=1
    : "${DEVLOOP_KEYS:=dispatcher merger claude-agent codex-agent agy-agent implementer}"
    : "${SUPERVISOR_KEYS:=supervisor claude-agent}"
    : "${DEVLOOP_PATH:=$DEVLOOP_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin}"
    : "${AGENT_PATH:=$AGENT_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin}"
    : "${SERVICE_NAME:=devloop}"
    : "${SYSTEMD_DIR:=/etc/systemd/system}"
    : "${SUDOERS_FILE:=/etc/sudoers.d/devloop-supervisor}"
    : "${AGENT_SUDOERS_FILE:=/etc/sudoers.d/devloop-agent}"
    : "${APPS:=dispatcher merger claude-agent codex-agent agy-agent implementer supervisor}"
    : "${SOURCE_REPO:=}"
    : "${SOURCE_REF:=}"
    : "${SOURCE_CLONE:=$DEVLOOP_HOME/devloop-source}"
    : "${SUPERVISOR_SOURCE_CLONE:=$SUPERVISOR_HOME/devloop-source}"
    : "${LAUNCHER_DIR:=/usr/local/lib/devloop}"
    : "${REPO_LOCK_DIR:=/run/devloop/repos}"
    : "${REPO_LOCK_GROUP:=devloop-repos}"
    : "${TMPFILES_FILE:=/etc/tmpfiles.d/devloop-repos.conf}"
    : "${COORDINATION_DIR:=/var/lib/devloop-coordination}"
    : "${COORDINATION_GROUP:=devloop-roles}"
    : "${SUPERVISOR_OPS_DIR:=/usr/local/lib/devloop-supervisor}"
    : "${WATCHDOG_OPS_DIR:=/usr/local/lib/devloop-role-watchdog}"
    : "${WATCHDOG_USER:=role-watchdog}"
    : "${SENTINEL_USER:=role-sentinel}"
    # Il comando devloop dell'host (#588): l'involucro del launcher, e la directory di root con un
    # file per progetto da cui sceglie il progetto. Gli stessi per tutti i progetti dell'host.
    : "${DEVLOOP_PROJECTS_DIR:=/etc/devloop/projects}"
    : "${DEVLOOP_COMMAND:=/usr/local/bin/devloop}"
    # Il registro dell'installazione (#740): per ogni file che gli script installano, la
    # revisione del checkout da cui l'hanno installato (ops_record). Uno per host, di root.
    : "${INSTALL_RECORD:=/var/lib/devloop-install/installed.tsv}"
    # Il periodo del risveglio del supervisore (#602), un'ora.
    : "${ROLE_WAIT_PERIOD:=3600}"
    # Il riposo dei ruoli (#684): l'ora fissa UTC (HH:MM) del controllo giornaliero, a cui la
    # sentinella sveglia i ruoli a riposo; i secondi entro cui un ruolo svegliato toglie il suo
    # riposo, oltre cui anche il lavoro trattenuto da devloop run è un'anomalia per il watchdog; e
    # quelli oltre cui lo è un messaggio nella casella di un ruolo a riposo.
    : "${REST_DAILY_CHECK:=00:30}"
    : "${REST_WAKE_TIMEOUT:=300}"
    : "${REST_MAILBOX_AGE:=300}"
    # La manutenzione dell'host (#705): la sua durata, contata dallo stop del servizio (scelta
    # M2, due ore), e quanto `maintenance start` aspetta che i ruoli confermino di aspettare in
    # manutenzione prima di proseguire comunque. Il comando devloop li legge dal file del
    # progetto (devloop-command-project).
    : "${MAINTENANCE_TIMEOUT:=7200}"
    : "${MAINTENANCE_ACK_TIMEOUT:=300}"
    # I ruoli spenti per ordine dell'operatore (#748): il checkout di devloop dell'operatore da
    # cui `devloop resume` riavvia, come root, le sessioni dei ruoli spenti con
    # ops/host/start-role.sh. Vuoto: resume non le riavvia, e dice il comando per farlo.
    : "${ROLES_CHECKOUT:=}"
    # Il riavvio periodico delle sessioni dei ruoli (#950): l'ora UTC (0-23) del tentativo
    # giornaliero. Vuoto, il default: spento.
    : "${ROLE_RESTART_HOUR:=}"
    # La pulizia di done/ delle caselle (#707): i giorni oltre cui mailbox.sh prune toglie un
    # messaggio già letto (scelta dell'operatore: 30).
    : "${MAILBOX_DONE_DAYS:=30}"
    # I turni nelle unità systemd temporanee (ADR 0011, #742, decisione D3): l'helper di root che
    # le avvia, e i limiti di memoria di ogni turno e della slice di tutti i turni dell'host, in
    # percentuale della RAM fisica o in byte con suffisso. L'helper li legge dai segnaposto con cui
    # setup-agent-user.sh lo installa; TURNS_MEMORY_MAX va nella slice, una per host.
    : "${TURN_HELPER:=/usr/local/sbin/devloop-turn-unit}"
    : "${TURN_MEMORY_HIGH:=40%}"
    : "${TURN_MEMORY_MAX:=50%}"
    : "${TURN_SWAP_MAX:=0}"
    : "${TURNS_MEMORY_MAX:=75%}"
    TURNS_SLICE_FILE=$SYSTEMD_DIR/$TURNS_SLICE
    # Il nome del progetto nei nomi per progetto dei ruoli (#602): PROJECT, o _default senza
    # PROJECT. '_' non è ammesso in PROJECT, così l'installazione senza PROJECT non coincide mai
    # con un progetto (PROJECT=default compreso): unità, drop-in e stato restano distinti.
    OPS_INSTANCE=${PROJECT:-_default}
    # L'istanza del watchdog dei ruoli (#602).
    WATCHDOG_INSTANCE=$OPS_INSTANCE
    WATCHDOG_UNIT=devloop-role-watchdog@$WATCHDOG_INSTANCE
    WATCHDOG_DROPIN=$SYSTEMD_DIR/$WATCHDOG_UNIT.service.d/project.conf
    WATCHDOG_FAILED_DROPIN=$SYSTEMD_DIR/devloop-role-watchdog-failed@$WATCHDOG_INSTANCE.service.d/project.conf
    # L'unità di root che passa a devloop notify l'avviso all'operatore del watchdog (#744).
    WATCHDOG_NOTIFY_UNIT=devloop-role-watchdog-notify@$WATCHDOG_INSTANCE
    # La sentinella dei ruoli a riposo (#684), della stessa istanza.
    SENTINEL_UNIT=devloop-role-sentinel@$WATCHDOG_INSTANCE
    SENTINEL_DROPIN=$SYSTEMD_DIR/$SENTINEL_UNIT.service.d/project.conf
    # Le sessioni dei ruoli all'avvio dell'host (#926), della stessa istanza.
    ROLE_BOOT_UNIT=devloop-role-boot@$WATCHDOG_INSTANCE
    ROLE_BOOT_DROPIN=$SYSTEMD_DIR/$ROLE_BOOT_UNIT.service.d/project.conf
    # Il riavvio periodico delle sessioni dei ruoli (#950), della stessa istanza.
    ROLE_RESTART_UNIT=devloop-role-restart@$WATCHDOG_INSTANCE
    ROLE_RESTART_DROPIN=$SYSTEMD_DIR/$ROLE_RESTART_UNIT.service.d/project.conf
    ROLE_RESTART_TIMER_DROPIN=$SYSTEMD_DIR/$ROLE_RESTART_UNIT.timer.d/project.conf
    # La pulizia di done/ delle caselle (#707), della stessa istanza.
    MAILBOX_UNIT=devloop-mailbox-prune@$OPS_INSTANCE
    MAILBOX_DROPIN=$SYSTEMD_DIR/$MAILBOX_UNIT.service.d/project.conf
    # Il file del progetto per il comando devloop (#588), con il nome dell'istanza.
    DEVLOOP_PROJECT_FILE=$DEVLOOP_PROJECTS_DIR/params-$OPS_INSTANCE.env

    [[ $REPO =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$ ]] || die "REPO deve essere owner/nome: '$REPO'"
    [[ $APP_PREFIX =~ ^[a-z0-9-]*$ ]] || die "APP_PREFIX ammette solo minuscole, cifre e '-': '$APP_PREFIX'"
    [[ $DEFAULT_BRANCH =~ ^[A-Za-z0-9._/-]+$ ]] || die "DEFAULT_BRANCH non valido: '$DEFAULT_BRANCH'"
    [[ $GITHUB_OWNER_TYPE =~ ^(user|org)$ ]] || die "GITHUB_OWNER_TYPE deve essere user o org"
    # STATE_DIR: assoluto, oppure relativo al clone gestito, senza componenti "." o "..".
    [[ $STATE_DIR =~ ^/?[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)*$ ]] && ! [[ /$STATE_DIR/ =~ /\.\.?/ ]] \
        || die "STATE_DIR deve essere un percorso assoluto o relativo al clone, senza spazi né '.' o '..': '$STATE_DIR'"
    if [[ $STATE_DIR == /* ]]; then
        STATE_PATH=$STATE_DIR
    else
        STATE_PATH=$DEVLOOP_CLONE/$STATE_DIR
    fi
    # La sorgente dell'installazione (ADR 0006, R1): vuota, è il repository gestito, come per
    # devloop stesso. Altrimenti un clone a parte, e l'avviatore installato dal suo tag SOURCE_REF.
    if [ -n "$SOURCE_REPO" ]; then
        [[ $SOURCE_REPO =~ ^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$ ]] \
            || die "SOURCE_REPO deve essere owner/nome: '$SOURCE_REPO'"
        [ "${SOURCE_REPO,,}" != "${REPO,,}" ] \
            || die "SOURCE_REPO è il repository gestito: lasciarlo vuoto"
        [[ $SOURCE_REF =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] && [[ $SOURCE_REF != *..* ]] \
            || die "SOURCE_REF deve essere il tag di $SOURCE_REPO da cui installare l'avviatore: '$SOURCE_REF'"
        _require_abs SOURCE_CLONE
        _require_abs SUPERVISOR_SOURCE_CLONE
        _require_abs LAUNCHER_DIR
        LAUNCHER=$LAUNCHER_DIR/devloop-pinned
    else
        LAUNCHER=$DEVLOOP_CLONE/scripts/devloop-pinned
    fi
    # Il comando dell'avviatore, nell'unità, nel sudoers e nelle verifiche. Con lo state_dir di
    # default e senza sorgente a parte è quello di sempre; altrimenti riceve lo state_dir come
    # parametro e gira nel clone gestito.
    if [ -z "$SOURCE_REPO" ] && [ "$STATE_DIR" = "$OPS_STATE_DIR" ]; then
        LAUNCHER_ARGS=''
        LAUNCHER_CMD="/usr/bin/python3 $LAUNCHER"
    else
        LAUNCHER_ARGS="--state-dir $STATE_PATH"
        LAUNCHER_CMD="/usr/bin/env -C $DEVLOOP_CLONE /usr/bin/python3 $LAUNCHER $LAUNCHER_ARGS"
    fi
    # L'unità del servizio: devloop.service, oppure con PROJECT l'unità template devloop@.service
    # con i parametri del progetto in una drop-in della sua istanza.
    if [ -n "$PROJECT" ]; then
        UNIT_FILE=$SYSTEMD_DIR/devloop@.service
        UNIT_TEMPLATE=devloop@.service
        DROPIN_FILE=$SYSTEMD_DIR/$SERVICE_NAME.service.d/project.conf
    else
        [[ $SERVICE_NAME =~ ^[A-Za-z0-9_-]+$ ]] || die "SERVICE_NAME non valido: '$SERVICE_NAME'"
        UNIT_FILE=$SYSTEMD_DIR/$SERVICE_NAME.service
        UNIT_TEMPLATE=devloop.service
        DROPIN_FILE=''
    fi
    # L'unità dell'avviso di un servizio caduto (#593), l'OnFailure= del servizio: template,
    # comune ai progetti dell'host, con il progetto come istanza.
    FAILED_UNIT_FILE=$SYSTEMD_DIR/devloop-failed@.service
    # L'avviso della scadenza della manutenzione dell'host (#705): un timer e la sua unità,
    # template comuni ai progetti dell'host, con il progetto come istanza.
    MAINTENANCE_UNIT_FILE=$SYSTEMD_DIR/devloop-maintenance@.service
    MAINTENANCE_TIMER_FILE=$SYSTEMD_DIR/devloop-maintenance@.timer
    MAINTENANCE_UNIT=devloop-maintenance@$OPS_INSTANCE
    # La directory dei lock per repository (ADR 0006, R8): comune agli utenti devloop dell'host,
    # fuori dalle loro home e dagli state_dir, almeno due livelli sotto la radice.
    [[ $REPO_LOCK_DIR =~ ^/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+$ ]] && ! [[ $REPO_LOCK_DIR/ =~ /\.\.?/ ]] \
        || die "REPO_LOCK_DIR deve essere un percorso assoluto di almeno due livelli, senza spazi né '.' o '..': '$REPO_LOCK_DIR'"
    local inside
    for inside in "$DEVLOOP_HOME" "$STATE_PATH" "$DEVLOOP_CLONE"; do
        [[ $REPO_LOCK_DIR/ != "$inside"/* ]] && [[ $inside/ != "$REPO_LOCK_DIR"/* ]] \
            || die "REPO_LOCK_DIR non può stare dentro né contenere $inside: è comune a tutti i progetti dell'host"
    done
    [[ $DEVLOOP_PATH =~ ^[A-Za-z0-9._/:-]+$ ]] || die "DEVLOOP_PATH non valido: '$DEVLOOP_PATH'"
    [[ $AGENT_PATH =~ ^[A-Za-z0-9._/:-]+$ ]] || die "AGENT_PATH non valido: '$AGENT_PATH'"
    # Solo directory assolute (#738). check-host.sh imposta OPS_PATH_DEFER=1 e lo segnala come
    # errore fra le sue verifiche, invece di non partire.
    local path_var path_problem
    if [ "${OPS_PATH_DEFER:-0}" != 1 ]; then
        for path_var in DEVLOOP_PATH AGENT_PATH; do
            path_problem=$(ops_path_problem "${!path_var}") \
                || die "$path_var ha $path_problem: $OPS_PATH_HELP: '${!path_var}'"
        done
    fi
    local sudoers
    for sudoers in SUDOERS_FILE AGENT_SUDOERS_FILE; do
        [[ $(basename "${!sudoers}") =~ ^[A-Za-z0-9_-]+$ ]] \
            || die "il nome di $sudoers non può contenere '.' né '~' (sudo lo ignorerebbe)"
    done
    _require_name DEVLOOP_USER
    _require_name SUPERVISOR_USER
    _require_name AGENT_USER
    _require_name WATCHDOG_USER
    _require_name SENTINEL_USER
    _require_name REPO_LOCK_GROUP
    [ "$AGENT_USER" != "$DEVLOOP_USER" ] || die "AGENT_USER deve essere diverso da DEVLOOP_USER"
    [ "$AGENT_USER" != "$SUPERVISOR_USER" ] || die "AGENT_USER deve essere diverso da SUPERVISOR_USER"
    # Il watchdog dei ruoli (#602) entra solo nella casella del suo progetto: un utente suo.
    local role
    for role in DEVLOOP_USER SUPERVISOR_USER AGENT_USER; do
        [ "$WATCHDOG_USER" != "${!role}" ] || die "WATCHDOG_USER deve essere diverso da $role"
    done
    # La sentinella (#684) legge soltanto, e scrive solo il segnale di risveglio: un utente suo.
    for role in DEVLOOP_USER SUPERVISOR_USER AGENT_USER WATCHDOG_USER; do
        [ "$SENTINEL_USER" != "${!role}" ] || die "SENTINEL_USER deve essere diverso da $role"
    done
    local path
    for path in DEVLOOP_HOME SUPERVISOR_HOME AGENT_HOME DEVLOOP_CLONE \
        SUPERVISOR_CLONE DEVLOOP_KEY_DIR SUPERVISOR_KEY_DIR SYSTEMD_DIR \
        SUDOERS_FILE \
        AGENT_SUDOERS_FILE TMPFILES_FILE; do
        _require_abs "$path"
    done
    # La casella fra i ruoli (#543): di root, fuori dalle home e dallo
    # state_dir, con un gruppo suo (check-host.sh verifica che gli utenti devloop non ci siano).
    [[ $COORDINATION_DIR =~ ^/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+$ ]] \
        && ! [[ $COORDINATION_DIR/ =~ /\.\.?/ ]] \
        || die "COORDINATION_DIR deve essere un percorso assoluto di almeno due livelli, senza spazi né '.' o '..': '$COORDINATION_DIR'"
    for inside in "$DEVLOOP_HOME" "$SUPERVISOR_HOME" "$AGENT_HOME" \
        "$STATE_PATH" "$DEVLOOP_CLONE"; do
        [[ $COORDINATION_DIR/ != "$inside"/* ]] && [[ $inside/ != "$COORDINATION_DIR"/* ]] \
            || die "COORDINATION_DIR non può stare dentro né contenere $inside"
    done
    _require_name COORDINATION_GROUP
    # Le copie di root del risveglio del supervisore e del watchdog dei ruoli (#602) e il comando devloop con i file dei progetti (#588), che root esegue e
    # legge: fuori dalle home, dallo state_dir e dalla casella. Così il registro
    # dell'installazione (#740), che apply-params.sh legge come root.
    local copy
    for copy in SUPERVISOR_OPS_DIR WATCHDOG_OPS_DIR DEVLOOP_PROJECTS_DIR DEVLOOP_COMMAND \
        INSTALL_RECORD; do
        [[ ${!copy} =~ ^/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+$ ]] && ! [[ ${!copy}/ =~ /\.\.?/ ]] \
            || die "$copy deve essere un percorso assoluto di almeno due livelli, senza spazi né '.' o '..': '${!copy}'"
        for inside in "$DEVLOOP_HOME" "$SUPERVISOR_HOME" "$AGENT_HOME" \
            "$STATE_PATH" "$DEVLOOP_CLONE" "$COORDINATION_DIR"; do
            [[ ${!copy}/ != "$inside"/* ]] && [[ $inside/ != "${!copy}"/* ]] \
                || die "$copy non può stare dentro né contenere $inside"
        done
    done
    for copy in ROLE_WAIT_PERIOD REST_WAKE_TIMEOUT REST_MAILBOX_AGE MAINTENANCE_TIMEOUT \
        MAINTENANCE_ACK_TIMEOUT; do
        [[ ${!copy} =~ ^[1-9][0-9]{0,6}$ ]] \
            || die "$copy è un numero di secondi, da 1 a 9999999: '${!copy}'"
    done
    [[ $REST_DAILY_CHECK =~ ^([01][0-9]|2[0-3]):[0-5][0-9]$ ]] \
        || die "REST_DAILY_CHECK è un'ora UTC HH:MM: '$REST_DAILY_CHECK'"
    [[ $MAILBOX_DONE_DAYS =~ ^[1-9][0-9]{0,3}$ ]] \
        || die "MAILBOX_DONE_DAYS è un numero di giorni, da 1 a 9999: '$MAILBOX_DONE_DAYS'"
    [ -z "$ROLES_CHECKOUT" ] || { [[ $ROLES_CHECKOUT =~ ^/[A-Za-z0-9._/-]*$ ]] \
        && ! [[ $ROLES_CHECKOUT/ =~ /\.\.?/ ]]; } \
        || die "ROLES_CHECKOUT deve essere un percorso assoluto senza spazi né '.' o '..': '$ROLES_CHECKOUT'"
    # L'operatore di cui role boot (#926) accetta il checkout ROLES_CHECKOUT, nella drop-in della
    # sua unità: il proprietario di ROLES_CHECKOUT quando è l'operatore che esegue lo script con
    # sudo (SUDO_UID); altrimenti 0, e role boot accetta solo un checkout di root.
    ROLE_BOOT_UID=0
    local boot_owner
    if [ -n "$ROLES_CHECKOUT" ] && [[ ${SUDO_UID:-} =~ ^[1-9][0-9]{0,9}$ ]] \
        && boot_owner=$(stat -c %u -- "$ROLES_CHECKOUT" 2>/dev/null) \
        && [ "$boot_owner" = "$SUDO_UID" ]; then
        ROLE_BOOT_UID=$boot_owner
    fi
    # Il riavvio periodico (#950): vuoto (spento) o un'ora UTC da 0 a 23, che va nella drop-in del
    # suo timer (OnCalendar).
    [[ $ROLE_RESTART_HOUR =~ ^(|[0-9]|[01][0-9]|2[0-3])$ ]] \
        || die "ROLE_RESTART_HOUR è vuoto (riavvio periodico spento) o un'ora UTC da 0 a 23: '$ROLE_RESTART_HOUR'"
    # L'helper dei turni (ADR 0011, #742), che root esegue dal sudoers dell'utente devloop: fuori
    # dalle home, dallo state_dir e dal clone, come le copie di root qui sopra.
    [[ $TURN_HELPER =~ ^/[A-Za-z0-9._-]+(/[A-Za-z0-9._-]+)+$ ]] && ! [[ $TURN_HELPER/ =~ /\.\.?/ ]] \
        || die "TURN_HELPER deve essere un percorso assoluto di almeno due livelli, senza spazi né '.' o '..': '$TURN_HELPER'"
    for inside in "$DEVLOOP_HOME" "$SUPERVISOR_HOME" "$AGENT_HOME" \
        "$STATE_PATH" "$DEVLOOP_CLONE" "$COORDINATION_DIR"; do
        [[ $TURN_HELPER/ != "$inside"/* ]] || die "TURN_HELPER non può stare dentro $inside"
    done
    # I limiti di memoria dei turni (D3): una percentuale della RAM fisica, byte con un suffisso
    # K, M, G o T, o infinity, come li accetta systemd.
    for copy in TURN_MEMORY_HIGH TURN_MEMORY_MAX TURN_SWAP_MAX TURNS_MEMORY_MAX; do
        [[ ${!copy} =~ ^([0-9]{1,15}[KMGT]?|([1-9]?[0-9]|100)%|infinity)$ ]] \
            || die "$copy è una percentuale della RAM (40%), byte con suffisso (4G) o infinity: '${!copy}'"
    done
    ops_check_host_users
}

# Gli utenti delle altre installazioni di devloop dell'host (ADR 0006, R8), una riga
# "<utente> <ruolo> <file>" ciascuno (con supervisor, anche l'utente devloop di quell'installazione:
# "<utente> <ruolo> <file> <devloop>", #643), con ruolo devloop, agent o supervisor: dalle
# loro unità (User=) e dai loro sudoers (devloop-*: "<devloop> ALL=(<agent>) NOPASSWD:SETENV:" di
# sudoers-agent, "<supervisore> ALL=(<devloop>) NOPASSWD:" di sudoers-supervisor, #629). Salta i file di questa
# installazione e quelli che non può leggere: i sudoers sono di root, quindi senza root
# (--dry-run) legge solo le unità.
_ops_host_users() {
    local file dir role
    for file in "$SYSTEMD_DIR"/devloop*.service "$SYSTEMD_DIR"/devloop@*.service.d/project.conf; do
        [ -f "$file" ] && [ -r "$file" ] || continue
        [ "$file" = "$UNIT_FILE" ] || [ "$file" = "$DROPIN_FILE" ] && continue
        # Le unità del watchdog dei ruoli (#602), dell'avviso di un servizio caduto (#593), della
        # scadenza della manutenzione (#705), della pulizia delle caselle (#707), delle sessioni
        # dei ruoli all'avvio (#926) e del loro riavvio periodico (#950) non sono il servizio di
        # un progetto.
        case $(basename "$file") in
            devloop-role-watchdog* | devloop-role-sentinel* | devloop-role-boot@* \
                | devloop-role-restart@* | devloop-failed@* | devloop-maintenance@* | devloop-mailbox-prune@*) continue ;;
        esac
        sed -n "s|^User=\([a-z_][a-z0-9_-]*\)\$|\1 devloop $file|p" "$file"
    done
    # Il watchdog dei ruoli di un altro progetto (#602) e la sua sentinella (#684): i loro utenti
    # entrano solo nella casella di quel progetto.
    for file in "$SYSTEMD_DIR"/devloop-role-watchdog@*.service.d/project.conf; do
        [ -f "$file" ] && [ -r "$file" ] || continue
        [ "$file" = "$WATCHDOG_DROPIN" ] && continue
        sed -n "s|^User=\([a-z_][a-z0-9_-]*\)\$|\1 watchdog $file|p" "$file"
    done
    for file in "$SYSTEMD_DIR"/devloop-role-sentinel@*.service.d/project.conf; do
        [ -f "$file" ] && [ -r "$file" ] || continue
        [ "$file" = "$SENTINEL_DROPIN" ] && continue
        sed -n "s|^User=\([a-z_][a-z0-9_-]*\)\$|\1 sentinel $file|p" "$file"
    done
    for dir in $(printf '%s\n' "$(dirname "$SUDOERS_FILE")" "$(dirname "$AGENT_SUDOERS_FILE")" | sort -u); do
        for file in "$dir"/devloop-*; do
            [ -f "$file" ] && [ -r "$file" ] || continue
            [ "$file" = "$SUDOERS_FILE" ] || [ "$file" = "$AGENT_SUDOERS_FILE" ] && continue
            # Il sudoers del coordinatore ritirato (ADR 0013, passo 5) non dà ruoli: si toglie
            # con ops/host/migrate.md, "Il coordinatore tolto (ADR 0013, passo 5, #938)".
            case $(basename "$file") in devloop-coordinator*) continue ;; esac
            role=supervisor
            awk -v file="$file" -v role="$role" '
                $2 ~ /^ALL=[(][a-z_][a-z0-9_-]*[)]$/ && $1 ~ /^[a-z_][a-z0-9_-]*$/ \
                        && $3 ~ /^NOPASSWD:/ {
                    target = substr($2, 6, length($2) - 6)
                    if ($3 ~ /^NOPASSWD:SETENV:/) {
                        print $1 " devloop " file; print target " agent " file
                    } else if (target != "root") {
                        print $1 " " role " " file " " target; print target " devloop " file
                    }
                }' "$file"
        done
    done
}

# Le impostazioni di Claude Code degli utenti dei ruoli (~/.claude/settings.json): nessun
# aggiornamento automatico, che cambierebbe la CLI di una sessione in corso (#643).
CLAUDE_NO_AUTOUPDATE='{
  "autoUpdates": false,
  "env": {
    "DISABLE_AUTOUPDATER": "1"
  }
}'

# claude_no_autoupdate FILE: le impostazioni di Claude Code FILE hanno autoUpdates: false e
# DISABLE_AUTOUPDATER=1 in env. Torna 1, con il motivo su stdout, se non è così o non si leggono.
claude_no_autoupdate() {
    python3 -I -B - "$1" <<'EOF'
import json, sys
path = sys.argv[1]
try:
    with open(path, 'rb') as fh:
        data = json.loads(fh.read(1 << 20).decode('utf-8'))
except FileNotFoundError:
    print(f'{path} non esiste')
    sys.exit(1)
except (OSError, UnicodeDecodeError, ValueError) as exc:
    print(f'{path} non si legge come JSON ({exc})')
    sys.exit(1)
env = data.get('env') if isinstance(data, dict) else None
if not (isinstance(data, dict) and data.get('autoUpdates') is False
        and isinstance(env, dict) and env.get('DISABLE_AUTOUPDATER') == '1'):
    print(f'{path} non imposta autoUpdates: false e DISABLE_AUTOUPDATER=1')
    sys.exit(1)
EOF
}

# ensure_claude_no_autoupdate USER HOME: ~/.claude (700) e settings.json di Claude Code di USER
# senza aggiornamenti automatici (#643), come per il supervisore: lo scrive se manca; uno che c'è
# senza i due valori è un passo a mano, perché il file può avere altre impostazioni dell'operatore.
ensure_claude_no_autoupdate() {
    local user=$1 home=$2 settings=$2/.claude/settings.json why
    ensure_dir "$home/.claude" 700 "$user"
    if ! [ -f "$settings" ]; then
        put_file "$settings" 600 "$user" "$CLAUDE_NO_AUTOUPDATE" "$OPS_DIR/lib.sh" || true
    elif why=$(claude_no_autoupdate "$settings"); then
        ok "$settings: autoUpdates false, DISABLE_AUTOUPDATER=1"
    else
        todo "$why: aggiungere a mano \"autoUpdates\": false e \"env\": {\"DISABLE_AUTOUPDATER\": \"1\"}"
    fi
}

# claude_folder_trust FILE DIRECTORY [USER] (#925): la fiducia di Claude Code nella sola DIRECTORY,
# projects[DIRECTORY].hasTrustDialogAccepted = true nello stato di Claude Code FILE
# (~/.claude.json), come la registra la domanda di fiducia della cartella (#745). La chiave è il
# percorso reale della DIRECTORY, quello che la CLI vede come directory di lavoro; una voce già
# fidata con il percorso dato vale come ops_cli_readiness. Non tocca nient'altro: le altre chiavi
# del file e della voce restano com'erano, nessun'altra directory e nessun altro permesso. Torna 0
# se la fiducia c'era già, 3 se l'ha scritta (un file nuovo, 600, se FILE non c'era), 1 con il
# motivo su stdout se FILE non si scrive senza rischio (un link, non un file regolare, non un JSON
# con un oggetto, projects o la voce non oggetti): allora non lo cambia. Scrive in un temporaneo
# accanto, con il modo di FILE, e lo sostituisce. Python isolato; con USER, se lo script non gira
# già come USER, si esegue come USER (sudo -u USER -H), con i soli permessi del proprietario di FILE.
claude_folder_trust() {
    local runner=()
    [ -z "${3:-}" ] || [ "$(id -un)" = "$3" ] || runner=(sudo -u "$3" -H --)
    "${runner[@]}" python3 -I -B - "$1" "$2" <<'EOF'
import json, os, stat, sys, tempfile
path, workdir = sys.argv[1:]
LIMIT = 1 << 24
real = os.path.realpath(workdir)
try:
    info = os.lstat(path)
except FileNotFoundError:
    info = None
except OSError as exc:
    print(f'{path} non si legge ({exc.strerror})')
    sys.exit(1)
data, mode = {}, 0o600
if info is not None:
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        print(f'{path} non è un file regolare')
        sys.exit(1)
    mode = stat.S_IMODE(info.st_mode)
    try:
        with open(path, 'rb') as fh:
            raw = fh.read(LIMIT + 1)
    except OSError as exc:
        print(f'{path} non si legge ({exc.strerror})')
        sys.exit(1)
    if len(raw) > LIMIT:
        print(f'{path} supera {LIMIT} byte')
        sys.exit(1)
    try:
        data = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        print(f'{path} non è un JSON valido ({type(exc).__name__})')
        sys.exit(1)
    if not isinstance(data, dict):
        print(f'{path} non è un oggetto JSON')
        sys.exit(1)
projects = data.setdefault('projects', {})
if not isinstance(projects, dict):
    print(f'{path}: projects non è un oggetto')
    sys.exit(1)
for key in (workdir, real):
    entry = projects.get(key)
    if isinstance(entry, dict) and entry.get('hasTrustDialogAccepted') is True:
        sys.exit(0)
entry = projects.setdefault(real, {})
if not isinstance(entry, dict):
    print(f'{path}: projects["{real}"] non è un oggetto')
    sys.exit(1)
entry['hasTrustDialogAccepted'] = True
folder = os.path.dirname(os.path.abspath(path))
fd, tmp = tempfile.mkstemp(prefix='.claude.json.', dir=folder)
try:
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(json.dumps(data, indent=2, ensure_ascii=False) + '\n')
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, path)
except OSError as exc:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    print(f'{path} non si scrive ({exc.strerror})')
    sys.exit(1)
sys.exit(3)
EOF
}

# ensure_claude_folder_trust USER HOME DIRECTORY (#925): la fiducia di Claude Code di USER nella
# sola directory di lavoro del ruolo, una volta al setup, così una sessione riaperta all'avvio
# dell'host (role boot, #926) non si ferma sulla domanda di fiducia della cartella. Decisione
# dell'operatore su #925, punto 5: nessun'altra cartella e nessun altro permesso. Scrive
# HOME/.claude.json come USER (claude_folder_trust), mai come root nella sua home; ops_cli_readiness
# continua a verificarla. Un file che non si scrive senza rischio è un passo a mano.
ensure_claude_folder_trust() {
    local user=$1 file=$2/.claude.json dir=$3 why code=0
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] registrerebbe in $file, come $user, la fiducia di Claude Code nella sola directory $dir"
        return 0
    fi
    why=$(claude_folder_trust "$file" "$dir" "$user") || code=$?
    case $code in
        0) ok "$file: fiducia di Claude Code nella directory $dir" ;;
        3) say "  + fiducia di Claude Code nella directory $dir registrata in $file" ;;
        *) todo "${why:-$file non si aggiorna}: confermare la fiducia nella cartella come $user, con cd $dir e claude (#745)" ;;
    esac
}

# claude_role_restart HOME WORKDIR RUNBOOKS (#1013): Claude Code dell'utente di un ruolo, con la
# home HOME e la directory di lavoro WORKDIR, riparte senza fermarsi: la modalità auto
# (permissions.defaultMode = "auto", dalle impostazioni dell'utente, del progetto e locali di
# WORKDIR, l'ultima che lo dice vince, come ops_cli_readiness, che start-role.sh verifica prima
# dell'avvio) e la fiducia nella copia dei runbook RUNBOOKS, che start-role.sh passa con --add-dir
# (projects[RUNBOOKS].hasTrustDialogAccepted di HOME/.claude.json, come claude_folder_trust).
# Stampa una riga per mancanza, "mode VALORE" o "trust"; torna 0 senza mancanze, 1 altrimenti.
# Legge soltanto; Python isolato, come ops_cli_readiness: gira come root e legge i file dell'utente.
claude_role_restart() {
    python3 -I -B - "$@" <<'EOF'
import json, os, sys
home, workdir, runbooks = sys.argv[1:]
LIMIT = 1 << 24


def load(path):
    try:
        with open(path, 'rb') as fh:
            raw = fh.read(LIMIT + 1)
        data = json.loads(raw.decode('utf-8')) if len(raw) <= LIMIT else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


missing = []
mode = None
for path in (os.path.join(home, '.claude/settings.json'),
             os.path.join(workdir, '.claude/settings.json'),
             os.path.join(workdir, '.claude/settings.local.json')):
    permissions = (load(path) or {}).get('permissions')
    if isinstance(permissions, dict) and 'defaultMode' in permissions:
        mode = permissions['defaultMode']
if mode != 'auto':
    missing.append(f'mode {json.dumps(mode)}')
projects = (load(os.path.join(home, '.claude.json')) or {}).get('projects')
projects = projects if isinstance(projects, dict) else {}
if not any(isinstance(projects.get(key), dict)
           and projects[key].get('hasTrustDialogAccepted') is True
           for key in (runbooks, os.path.realpath(runbooks))):
    missing.append('trust')
print('\n'.join(missing))
sys.exit(1 if missing else 0)
EOF
}

# Le istruzioni persistenti dei ruoli (#949): il modello del blocco che il setup del ruolo mette
# nei file di istruzioni che la CLI ricarica sempre, e il segno dell'hook di Claude Code che lo
# rimette nel contesto dopo una compattazione, con il runbook.
ROLE_INSTRUCTIONS_MODEL=host/role-instructions.md
ROLE_COMPACT_MARK=devloop-role-compact
# L'intestazione degli import che il blocco di CLAUDE.local.md del clone aggiunge prima della sua
# riga di fine (role_agents_imports): con CLAUDE.local.md Claude Code smette di leggere da sé
# AGENTS.md e .claude/AGENTS.md, e gli import ve li rimettono (install_role_instructions).
ROLE_AGENTS_IMPORT='The instructions that Claude Code loaded before this file existed, and no
longer loads by itself, stay in force:'

# role_agents_imports DIR (#949): gli import (`@PERCORSO`, uno per riga, relativi a DIR, dal
# livello più lontano a DIR) degli AGENTS.md e .claude/AGENTS.md che Claude Code legge da sé nella
# directory di lavoro DIR e nelle sue superiori, fino alla radice, quando non trova le istruzioni
# sue (CLAUDE.md, .claude/CLAUDE.md, CLAUDE.local.md) e che smette di leggere quando il setup crea
# DIR/CLAUDE.local.md. Si importano quelli di ogni livello senza CLAUDE.md né .claude/CLAUDE.md
# (né, sopra DIR, CLAUDE.local.md; quello di DIR è del setup): così nessuna istruzione che la CLI
# caricava prima esce dal contesto, sia che legga AGENTS.md livello per livello sia che lo legga
# solo quando nell'intera catena non c'è nessun CLAUDE.md. Il percorso è relativo (`@AGENTS.md`,
# `@../.claude/AGENTS.md`) e quindi senza i nomi delle directory, né i loro spazi; DIR si risolve
# nel percorso reale, come la directory di lavoro della CLI. Nulla se non c'è nulla da importare.
role_agents_imports() {
    local level up='' name skip imports=''
    level=$(realpath -m -- "$1")
    while :; do
        skip=0
        for name in CLAUDE.md .claude/CLAUDE.md; do
            if [ -e "${level%/}/$name" ] || [ -L "${level%/}/$name" ]; then
                skip=1
            fi
        done
        if [ -n "$up" ] && { [ -e "${level%/}/CLAUDE.local.md" ] \
                || [ -L "${level%/}/CLAUDE.local.md" ]; }; then
            skip=1
        fi
        if [ "$skip" = 0 ]; then
            for name in .claude/AGENTS.md AGENTS.md; do
                if [ -e "${level%/}/$name" ] || [ -L "${level%/}/$name" ]; then
                    imports="@$up$name"$'\n'$imports
                fi
            done
        fi
        [ "$level" != / ] || break
        level=$(dirname -- "$level")
        up+=../
    done
    printf '%s' "$imports"
}

# role_instructions_text ROLE DIR RUNBOOK (#949): il blocco delle istruzioni persistenti del ruolo
# ROLE del progetto di REPO, dal modello ROLE_INSTRUCTIONS_MODEL, con la sua directory di lavoro
# DIR e la copia stabile del suo runbook RUNBOOK.
role_instructions_text() {
    local text
    text=$(<"$OPS_DIR/$ROLE_INSTRUCTIONS_MODEL") || return 1
    text=${text//@ROLE@/$1}
    text=${text//@REPO@/$REPO}
    text=${text//@ROLE_DIR@/$2}
    text=${text//@RUNBOOK@/$3}
    if [[ $text =~ @[A-Z_]+@ ]]; then
        printf '%s: segnaposto non risolto %s\n' "$ROLE_INSTRUCTIONS_MODEL" "${BASH_REMATCH[0]}" >&2
        return 1
    fi
    printf '%s\n' "$text"
}

# role_compact_hook ROLE DIR FILE...: il comando dell'hook SessionStart con matcher compact di
# Claude Code (#949) per il ruolo ROLE del progetto di REPO: stampa i FILE, che la CLI rimette nel
# contesto, solo nella sessione che lavora nella directory DIR (CLAUDE_PROJECT_DIR, il percorso
# reale), perché l'utente di un ruolo può servire più progetti; altrove non stampa nulla. Il primo
# comando, `: devloop-role-compact ROLE REPO;`, non fa nulla: è il segno con cui il setup ritrova
# l'hook che ha scritto.
role_compact_hook() {
    local role=$1 real file files=''
    real=$(realpath -m -- "$2")
    shift 2
    for file in "$@"; do
        files+=" $(printf '%q' "$file")"
    done
    printf ': %s %s %s; [ "$CLAUDE_PROJECT_DIR" = %q ] && cat --%s || :' \
        "$ROLE_COMPACT_MARK" "$role" "$REPO" "$real" "$files"
}

# role_instructions_edit MODE FILE KEY TEXT [USER] (#949): aggiunge a FILE la parte di devloop
# per KEY, lasciando com'è il resto del file. MODE:
# - block: TEXT è il blocco di role_instructions_text, dalla riga d'inizio alla riga di fine; un
#   blocco per KEY che c'è già (fra «<!-- devloop-role-instructions begin KEY » e
#   «<!-- devloop-role-instructions end KEY -->») si sostituisce, altrimenti TEXT si aggiunge in
#   fondo;
# - hook: FILE sono le impostazioni di Claude Code (settings.json) e TEXT il comando di
#   role_compact_hook; in hooks.SessionStart resta un solo gruppo con matcher compact e quel
#   comando, gli hook che cominciano con «: KEY;» si tolgono, ogni altro hook resta;
# - line: TEXT è una riga, che si aggiunge in fondo se FILE non la ha.
# Torna 0 se FILE era già così, 3 se l'ha scritto (un file nuovo, 600, se non c'era; la directory
# deve esserci), 1 con il motivo su stdout se FILE non si scrive senza rischio (un link, non un
# file regolare, non UTF-8, un JSON che non è un oggetto, un blocco a metà o ripetuto): allora non
# lo cambia. Scrive in un temporaneo accanto, con il modo di FILE, e lo sostituisce. Python
# isolato; con USER, se lo script non gira già come USER, si esegue come USER (sudo -u USER -H),
# come claude_folder_trust: mai come root nella home del ruolo.
role_instructions_edit() {
    local runner=()
    [ -z "${5:-}" ] || [ "$(id -un)" = "$5" ] || runner=(sudo -u "$5" -H --)
    "${runner[@]}" python3 -I -B - "$1" "$2" "$3" "$4" <<'EOF'
import json, os, stat, sys, tempfile
mode, path, key, text = sys.argv[1:]
LIMIT = 1 << 24


def fail(why):
    print(why)
    sys.exit(1)


try:
    info = os.lstat(path)
except FileNotFoundError:
    info = None
except OSError as exc:
    fail(f'{path} non si legge ({exc.strerror})')
raw, perms = b'', 0o600
if info is not None:
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        fail(f'{path} non è un file regolare')
    perms = stat.S_IMODE(info.st_mode)
    try:
        with open(path, 'rb') as fh:
            raw = fh.read(LIMIT + 1)
    except OSError as exc:
        fail(f'{path} non si legge ({exc.strerror})')
    if len(raw) > LIMIT:
        fail(f'{path} supera {LIMIT} byte')
try:
    old = raw.decode('utf-8')
except UnicodeDecodeError:
    fail(f'{path} non è un testo UTF-8')

if mode == 'block':
    begin = f'<!-- devloop-role-instructions begin {key} '
    end = f'<!-- devloop-role-instructions end {key} -->'
    lines = old.splitlines()
    starts = [i for i, line in enumerate(lines) if line.startswith(begin)]
    ends = [i for i, line in enumerate(lines) if line.rstrip() == end]
    if not starts and not ends:
        new = (old.rstrip('\n') + '\n\n' if old.strip() else '') + text + '\n'
    elif len(starts) == 1 and len(ends) == 1 and starts[0] < ends[0]:
        new = '\n'.join(lines[:starts[0]] + text.split('\n') + lines[ends[0] + 1:]) + '\n'
    else:
        fail(f'{path}: il blocco di devloop per {key} è a metà o ripetuto')
elif mode == 'hook':
    try:
        data = json.loads(old) if old.strip() else {}
    except ValueError as exc:
        fail(f'{path} non è un JSON valido ({type(exc).__name__})')
    if not isinstance(data, dict):
        fail(f'{path} non è un oggetto JSON')
    hooks = data.setdefault('hooks', {})
    if not isinstance(hooks, dict):
        fail(f'{path}: hooks non è un oggetto')
    groups = hooks.setdefault('SessionStart', [])
    if not isinstance(groups, list):
        fail(f'{path}: hooks.SessionStart non è una lista')
    ours = {'matcher': 'compact', 'hooks': [{'type': 'command', 'command': text}]}
    mark = f': {key};'

    def marked(hook):
        return (isinstance(hook, dict) and isinstance(hook.get('command'), str)
                and hook['command'].startswith(mark))

    found = [(g, h) for g, group in enumerate(groups)
             if isinstance(group, dict) and isinstance(group.get('hooks'), list)
             for h, hook in enumerate(group['hooks']) if marked(hook)]
    if len(found) == 1 and groups[found[0][0]] == ours:
        sys.exit(0)
    kept = []
    for group in groups:
        if isinstance(group, dict) and isinstance(group.get('hooks'), list) \
                and any(marked(hook) for hook in group['hooks']):
            rest = [hook for hook in group['hooks'] if not marked(hook)]
            if not rest:
                continue
            group = dict(group, hooks=rest)
        kept.append(group)
    hooks['SessionStart'] = kept + [ours]
    new = json.dumps(data, indent=2, ensure_ascii=False) + '\n'
elif mode == 'line':
    if text in old.splitlines():
        sys.exit(0)
    new = (old if not old or old.endswith('\n') else old + '\n') + text + '\n'
else:
    fail(f'modo sconosciuto: {mode}')

if new == old:
    sys.exit(0)
folder = os.path.dirname(os.path.abspath(path))
try:
    fd, tmp = tempfile.mkstemp(prefix='.' + os.path.basename(path) + '.', dir=folder)
except OSError as exc:
    fail(f'{path} non si scrive ({exc.strerror})')
try:
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(new)
        fh.flush()
        os.fsync(fh.fileno())
    os.chmod(tmp, perms)
    os.replace(tmp, path)
except OSError as exc:
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fail(f'{path} non si scrive ({exc.strerror})')
sys.exit(3)
EOF
}

# _role_instructions_put MODE FILE KEY TEXT USER WHAT: role_instructions_edit, con l'esito
# nell'output dello script; WHAT dice che cosa si scrive. Un FILE che non si scrive senza rischio
# è un passo a mano.
_role_instructions_put() {
    local why code=0
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] scriverebbe in $2, come $5, $6"
        return 0
    fi
    why=$(role_instructions_edit "$1" "$2" "$3" "$4" "$5") || code=$?
    case $code in
        0) ok "$2: $6" ;;
        3) say "  + $2: $6" ;;
        *) todo "${why:-$2 non si aggiorna}: aggiungere a mano $6 (ops/README.md, «Le istruzioni persistenti dei ruoli (#949)»)" ;;
    esac
}

# install_role_instructions ROLE USER HOME DIR INSTRUCTIONS RUNBOOK (#949): come USER, l'utente
# del ruolo ROLE, le istruzioni persistenti nei file che ciascuna CLI ammessa per il ruolo ricarica
# sempre, per tutte e due, perché l'operatore può spostare il ruolo dall'una all'altra:
# - Claude Code: il blocco del ruolo e del progetto in DIR/CLAUDE.local.md, il file locale della
#   directory di lavoro DIR (il clone), escluso da git con DIR/.git/info/exclude: CLAUDE.md e
#   AGENTS.md versionati restano come sono; e in HOME/.claude/settings.json l'hook SessionStart con
#   matcher compact che rimette nel contesto INSTRUCTIONS e RUNBOOK dopo una compattazione. Claude
#   Code legge da sé AGENTS.md e .claude/AGENTS.md di DIR e delle superiori solo se non trova
#   CLAUDE.md né CLAUDE.local.md: il blocco di CLAUDE.local.md li importa (role_agents_imports,
#   dopo ROLE_AGENTS_IMPORT), perché le istruzioni che la CLI caricava restino nel contesto;
# - Codex: lo stesso blocco in HOME/.codex/AGENTS.md, le istruzioni globali della CLI, che si
#   aggiungono a quelle del progetto: nella directory di lavoro Codex legge un solo file
#   (AGENTS.md, versionato). Codex non ha un hook di questo tipo: basta il blocco.
# Il resto di ogni file resta com'è; rieseguire non cambia nulla.
install_role_instructions() {
    local role=$1 user=$2 home=$3 dir=$4 instructions=$5 runbook=$6 text key
    key="$role $REPO"
    text=$(role_instructions_text "$role" "$dir" "$runbook") \
        || die "non riesco a comporre $ROLE_INSTRUCTIONS_MODEL"
    if [ -d "$dir" ] || [ "$DRY_RUN" = 1 ]; then
        local claude_text=$text imports
        imports=$(role_agents_imports "$dir")
        if [ -n "$imports" ]; then
            claude_text=${text%$'\n'*}$'\n\n'$ROLE_AGENTS_IMPORT$'\n\n'$imports$'\n'${text##*$'\n'}
        fi
        _role_instructions_put block "$dir/CLAUDE.local.md" "$key" "$claude_text" "$user" \
            "il blocco delle istruzioni persistenti di $key per Claude Code"
        if [ -d "$dir/.git/info" ] || [ "$DRY_RUN" = 1 ]; then
            _role_instructions_put line "$dir/.git/info/exclude" "$key" /CLAUDE.local.md "$user" \
                "/CLAUDE.local.md, fuori da git"
        fi
    else
        todo "$dir non c'è ancora: rieseguire questo script dopo il clone, per le istruzioni persistenti di Claude Code"
    fi
    [ -d "$home/.claude" ] || ensure_dir "$home/.claude" 700 "$user"
    _role_instructions_put hook "$home/.claude/settings.json" "$ROLE_COMPACT_MARK $key" \
        "$(role_compact_hook "$role" "$dir" "$instructions" "$runbook")" "$user" \
        "l'hook SessionStart (matcher compact) che rimette nel contesto le istruzioni e il runbook di $key"
    [ -d "$home/.codex" ] || ensure_dir "$home/.codex" 700 "$user"
    _role_instructions_put block "$home/.codex/AGENTS.md" "$key" "$text" "$user" \
        "il blocco delle istruzioni persistenti di $key per Codex"
    if [ -e "$home/.codex/AGENTS.override.md" ] || [ -L "$home/.codex/AGENTS.override.md" ]; then
        todo "$home/.codex/AGENTS.override.md c'è: Codex legge quello al posto di AGENTS.md; spostarvi a mano il blocco di $key, o toglierlo"
    fi
}

# ensure_role_instructions ROLE USER HOME DIR COPY (#949): le istruzioni persistenti del ruolo
# ROLE. Nella copia di root COPY del ruolo (SUPERVISOR_OPS_DIR), che il ruolo
# legge e non scrive, la copia stabile del suo runbook, COPY/roles/ROLE.md, da questo checkout come
# quello che start-role.sh gli dà, e il blocco delle istruzioni, COPY/roles/ROLE-instructions.md,
# che l'hook di Claude Code stampa; poi i file dell'utente del ruolo (install_role_instructions).
ensure_role_instructions() {
    local role=$1 user=$2 home=$3 dir=$4 copy=$5 text top
    top=$(cd "$OPS_DIR/.." && pwd)
    ensure_dir "$copy/roles" 755 root
    ops_copy_file "$top/docs/devloop/roles/$role.md" "$copy/roles/$role.md"
    text=$(role_instructions_text "$role" "$dir" "$copy/roles/$role.md") \
        || die "non riesco a comporre $ROLE_INSTRUCTIONS_MODEL"
    put_file "$copy/roles/$role-instructions.md" 644 root "$text" \
        "$OPS_DIR/$ROLE_INSTRUCTIONS_MODEL" || true
    install_role_instructions "$role" "$user" "$home" "$dir" \
        "$copy/roles/$role-instructions.md" "$copy/roles/$role.md"
}

# overlay_app_id FILE ROLE: l'app_id di [apps.ROLE] dell'overlay FILE, o nulla se l'overlay manca,
# non si legge o non dichiara quell'app.
overlay_app_id() {
    [ -f "$1" ] && [ -r "$1" ] && python3 -I -B - "$1" "$2" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        apps = tomllib.load(fh).get('apps')
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(0)
table = apps.get(sys.argv[2]) if isinstance(apps, dict) else None
value = table.get('app_id') if isinstance(table, dict) else None
if isinstance(value, int) and not isinstance(value, bool):
    print(value)
EOF
}

# _ops_unit_overlay USER: l'overlay dell'installazione dell'host il cui servizio gira come USER, dal
# log dell'unità (StandardOutput=append:<state_dir>/run.log), o nulla.
_ops_unit_overlay() {
    local file
    for file in "$SYSTEMD_DIR"/devloop*.service "$SYSTEMD_DIR"/devloop@*.service.d/project.conf; do
        [ -f "$file" ] && [ -r "$file" ] || continue
        case $(basename "$file") in
            devloop-role-watchdog* | devloop-role-sentinel* | devloop-role-boot@* \
                | devloop-role-restart@* | devloop-failed@* | devloop-maintenance@* \
                | devloop-mailbox-prune@*) continue ;;
        esac
        grep -qxF "User=$1" "$file" || continue
        sed -n 's|^StandardOutput=append:\(/.*\)/run\.log$|\1/config.local.toml|p' "$file" | head -n 1
        return
    done
}

# Rifiuta un utente di questa installazione che sull'host abbia già un ruolo in un'altra (ADR
# 0006, R8; D6): ogni progetto ha i suoi utenti devloop, degli agent e del watchdog, che non sono
# di nessun altro progetto né di un altro ruolo. Il supervisore è per insieme di app (ADR 0002,
# precisazione del 2026-11-24 su #643): lo stesso utente di ruolo, nello stesso ruolo, si ammette
# solo se l'overlay di questo progetto e quello dell'altro dichiarano lo stesso app_id per l'app
# del ruolo ([apps.supervisor]). Con app_id diversi si ferma; se un overlay non lo dichiara ancora
# (un progetto nuovo), si ferma anche, tranne con --dry-run o negli script che non toccano gli
# utenti dei ruoli (OPS_DEFER_ROLE_USERS=1), dove avvisa: setup-supervisor.sh e check-host.sh lo
# rifanno.
ops_check_host_users() {
    local user role file target var hint app mine theirs
    while read -r user role file target; do
        for var in DEVLOOP_USER AGENT_USER SUPERVISOR_USER WATCHDOG_USER SENTINEL_USER; do
            [ "${!var}" = "$user" ] || continue
            app=''
            case $var:$role in
                SUPERVISOR_USER:supervisor) app=supervisor ;;
            esac
            if [ -n "$app" ]; then
                mine=$(overlay_app_id "$STATE_PATH/config.local.toml" "$app" || true)
                theirs=''
                [ -z "$target" ] \
                    || theirs=$(overlay_app_id "$(_ops_unit_overlay "$target" || true)" "$app" || true)
                [ -n "$mine" ] && [ "$mine" = "$theirs" ] && continue
                if [ -n "$mine" ] && [ -n "$theirs" ]; then
                    die "$var '$user' è già l'utente $role di un'altra installazione di devloop dell'host ($file), di un altro insieme di app: app_id $theirs in [apps.$app] del suo overlay, $mine in quello di questo progetto. Un utente di ruolo si condivide solo fra progetti dello stesso insieme (#643): scegliere un altro $var"
                fi
                if [ "$DRY_RUN" = 1 ] || [ "${OPS_DEFER_ROLE_USERS:-0}" = 1 ]; then
                    warn "$var '$user' è già l'utente $role di un'altra installazione di devloop dell'host ($file): si condivide solo se i due overlay dichiarano lo stesso app_id in [apps.$app] (#643), e uno dei due non lo dichiara ancora. setup-$app.sh e check-host.sh si fermano finché non lo dichiarano"
                    continue
                fi
                die "$var '$user' è già l'utente $role di un'altra installazione di devloop dell'host ($file): si condivide solo fra progetti dello stesso insieme di app, con lo stesso app_id in [apps.$app] dei due overlay (#643), e uno dei due non lo dichiara. Scrivere [apps.$app] dell'insieme nell'overlay $STATE_PATH/config.local.toml, o scegliere un altro $var"
            fi
            hint=''
            case $var in
                SUPERVISOR_USER)
                    hint=' (il supervisore si condivide solo nello stesso ruolo, fra progetti dello stesso insieme di app, #643)' ;;
            esac
            die "$var '$user' è già l'utente $role di un'altra installazione di devloop dell'host ($file): ogni progetto ha i suoi utenti$hint"
        done
    done < <(_ops_host_users)
}

# Esegue un comando, o con --dry-run lo stampa soltanto.
run() {
    if [ "$DRY_RUN" = 1 ]; then
        printf '  [dry-run]'
        printf ' %q' "$@"
        printf '\n'
        return 0
    fi
    printf '  +'
    printf ' %q' "$@"
    printf '\n'
    "$@"
}

# Esegue un comando come USER (sudo -u USER -H), o direttamente se lo script gira già come USER.
as_user() {
    local user=$1
    shift
    if [ "$(id -un)" = "$user" ]; then
        run "$@"
    else
        run sudo -u "$user" -H -- "$@"
    fi
}

user_exists() { id -u "$1" >/dev/null 2>&1; }

# put_file DEST MODE OWNER CONTENUTO [ORIGINE [REVISIONE]]: scrive DEST solo se il contenuto è
# diverso. Con --dry-run stampa il contenuto che scriverebbe. Torna 0 se ha scritto (o
# scriverebbe), 1 se era già così. Se non riesce a scrivere ferma lo script con die: si chiama
# dentro `if` o con `|| true`, dove bash non applica errexit al corpo della funzione, quindi ogni
# errore va gestito qui. ORIGINE è il file del checkout da cui viene il contenuto (il modello di
# render; per default lo script che gira): DEST, scritto o già aggiornato, entra nel registro
# dell'installazione con la sua revisione (ops_record, #740), o con REVISIONE se data.
put_file() {
    local dest=$1 mode=$2 owner=$3 content=$4 source=${5:-} revision=${6:-} group tmp
    [ -n "$source" ] || source=$OPS_DIR/host/$(basename "$0")
    if [ -f "$dest" ] && cmp -s "$dest" <(printf '%s\n' "$content"); then
        ok "$dest è già aggiornato"
        ops_record "$dest" "$source" "$revision"
        return 1
    fi
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] scriverebbe $dest (mode $mode, proprietario $owner):"
        printf '%s\n' "$content" | sed 's/^/    | /'
        return 0
    fi
    group=$(id -gn "$owner") || die "non scrivo $dest: l'utente $owner non esiste"
    tmp=$(mktemp) || die "non scrivo $dest: mktemp non riesce"
    if ! printf '%s\n' "$content" >"$tmp"; then
        rm -f "$tmp"
        die "non scrivo $dest: non riesco a preparare il file temporaneo"
    fi
    if ! run install -m "$mode" -o "$owner" -g "$group" "$tmp" "$dest"; then
        rm -f "$tmp"
        die "install non riesce a scrivere $dest: setup interrotto"
    fi
    rm -f "$tmp"
    ops_record "$dest" "$source" "$revision"
    return 0
}

# put_template DEST MODE OWNER MODELLO: put_file di MODELLO di ops/host/ con i segnaposto
# sostituiti (render), registrato con il modello come origine (#740).
put_template() {
    local content
    content=$(render "$OPS_DIR/host/$4") || die "non riesco a comporre $4 per $1"
    put_file "$1" "$2" "$3" "$content" "$OPS_DIR/host/$4"
}

# La versione di un file condiviso fra i progetti dell'host (#916): il comando devloop dell'host
# (ops/host/devloop-command) e le due unità della manutenzione (devloop-maintenance@.service e
# .timer) hanno ciascuno la riga `# devloop-shared-version: N`, un intero positivo che parte da 1
# e cresce a ogni cambio del file. Il setup da un checkout più vecchio non li sostituisce.
OPS_SHARED_VERSION_RE='^# devloop-shared-version: ([1-9][0-9]{0,8})$'

# ops_shared_version FILE: la versione di FILE, dalla prima riga `# devloop-shared-version: `;
# 1, senza stampare nulla, se FILE non si legge, non ha la riga o la riga non è una versione.
ops_shared_version() {
    local line
    [ -f "$1" ] && [ -r "$1" ] || return 1
    line=$(grep -m 1 -e '^# devloop-shared-version: ' "$1" 2>/dev/null) || return 1
    [[ $line =~ $OPS_SHARED_VERSION_RE ]] || return 1
    printf '%s' "${BASH_REMATCH[1]}"
}

# put_shared_template DEST MODE OWNER MODELLO: put_template di un file condiviso fra i progetti
# dell'host (#916). Un DEST assente, o con una versione uguale o più vecchia di quella del
# MODELLO di questo checkout, si scrive come con put_template. Un DEST con una versione più
# recente, o senza una versione leggibile, si lascia com'è con un avviso, e torna 1 come un file
# già aggiornato; con --replace-newer (OPS_REPLACE_NEWER=1) si sostituisce, e l'output lo dice.
# Il verdetto è lo stesso con --dry-run.
put_shared_template() {
    local dest=$1 model=$4 installed source why
    if [ ! -e "$dest" ] && [ ! -L "$dest" ]; then
        put_template "$@"
        return
    fi
    source=$(ops_shared_version "$OPS_DIR/host/$model") || source=0
    if installed=$(ops_shared_version "$dest"); then
        if ((installed <= source)); then
            put_template "$@"
            return
        fi
        why="ha la versione $installed, più recente della $source di ops/host/$model di questo checkout"
    else
        why="non ha una versione leggibile (la riga # devloop-shared-version: N), ops/host/$model di questo checkout ha la $source"
    fi
    if [ "$OPS_REPLACE_NEWER" = 1 ]; then
        say "  $dest $why: lo sostituisce con quello di questo checkout (--replace-newer)"
        put_template "$@"
        return
    fi
    warn "$dest $why: lo lascia com'è e prosegue; per sostituirlo, --replace-newer (ops/host/migrate.md, «Le versioni dei file condivisi dell'host (#916)»)"
    return 1
}

# Il registro dell'installazione (#740), INSTALL_RECORD: una riga per file installato, con i campi
# separati da un tab: il file, la revisione (il commit del checkout) da cui è stato installato, o
# '-' se non si sa, il file d'origine (relativo al checkout, come ops/host/sudoers-agent, o un
# percorso assoluto fuori dal checkout, come il file dei parametri), lo sha256 del contenuto
# installato e l'ora UTC. apply-params.sh lo legge per rigenerare un file dalla sua revisione.

# ops_git ARG...: git sul checkout di questi script, in sola lettura (rev-parse e cat-file: niente
# indice, hook o fsmonitor), anche se il checkout è di un altro utente.
ops_git() {
    local top
    top=$(cd "$OPS_DIR/.." && pwd)
    env -u GIT_DIR -u GIT_WORK_TREE -u GIT_INDEX_FILE \
        git -c safe.directory="$top" -C "$top" "$@" 2>/dev/null
}

# ops_source_name FILE: FILE relativo al checkout di questi script, se ci sta dentro; altrimenti
# FILE com'è.
ops_source_name() {
    local top
    top=$(cd "$OPS_DIR/.." && pwd)
    case $1 in
        "$top"/*) printf '%s' "${1#"$top"/}" ;;
        *) printf '%s' "$1" ;;
    esac
}

# ops_source_revision FILE: il commit HEAD del checkout se FILE è nel checkout e uguale, byte per
# byte, alla sua versione in HEAD; altrimenti '-' (fuori dal checkout, non versionato, cambiato
# localmente, o un checkout che non è un repository git): mai una revisione presunta.
ops_source_revision() {
    local rel head
    rel=$(ops_source_name "$1")
    if [[ $rel != /* ]] && head=$(ops_git rev-parse --verify --quiet 'HEAD^{commit}') \
        && [ -f "$1" ] && cmp -s "$1" <(ops_git cat-file blob "$head:$rel"); then
        printf '%s' "$head"
    else
        printf -
    fi
}

# ops_record_lookup FILE: la riga del registro per FILE; 1 se non c'è.
ops_record_lookup() {
    [ -n "${INSTALL_RECORD:-}" ] && [ -f "$INSTALL_RECORD" ] || return 1
    awk -F '\t' -v dest="$1" '$1 == dest { line = $0 } END { if (line == "") exit 1; print line }' \
        "$INSTALL_RECORD"
}

# ops_record DEST ORIGINE [REVISIONE]: registra DEST, installato da ORIGINE alla REVISIONE (per
# default ops_source_revision di ORIGINE). Niente con --dry-run o senza INSTALL_RECORD. Una
# revisione che non si sa non sostituisce quella già registrata di un contenuto rimasto uguale.
ops_record() {
    local dest=$1 source=$2 revision=${3:-} sum old dir tmp
    [ "$DRY_RUN" != 1 ] && [ -n "${INSTALL_RECORD:-}" ] && [ -f "$dest" ] || return 0
    [ -n "$revision" ] || revision=$(ops_source_revision "$source")
    sum=$(sha256sum <"$dest") || die "non leggo $dest per il registro $INSTALL_RECORD"
    sum=${sum%% *}
    if [ "$revision" = - ] && old=$(ops_record_lookup "$dest") \
        && [ "$(printf '%s' "$old" | cut -f 4)" = "$sum" ]; then
        return 0
    fi
    dir=$(dirname "$INSTALL_RECORD")
    [ -d "$dir" ] || mkdir -p -m 755 "$dir" || die "non creo $dir per il registro dell'installazione"
    tmp=$(mktemp "$dir/.installed.XXXXXX") || die "non scrivo il registro $INSTALL_RECORD"
    if ! {
        if [ -f "$INSTALL_RECORD" ]; then
            awk -F '\t' -v dest="$dest" '$1 != dest' "$INSTALL_RECORD"
        fi
        printf '%s\t%s\t%s\t%s\t%s\n' "$dest" "$revision" "$(ops_source_name "$source")" "$sum" \
            "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    } >"$tmp" || ! chmod 644 "$tmp" || ! mv -f "$tmp" "$INSTALL_RECORD"; then
        rm -f "$tmp"
        die "non scrivo il registro $INSTALL_RECORD"
    fi
}

# ops_param_files: i file installati che dipendono dai parametri del progetto e che
# apply-params.sh rigenera (#740), una riga ciascuno con DEST, MODE e ORIGINE separati da un tab:
# il file del progetto del comando devloop, l'unità del servizio (la drop-in con PROJECT), i tre
# sudoers del progetto, dai loro modelli di ops/host/; e le copie di root dei parametri, con
# ORIGINE 'params'.
ops_param_files() {
    local dir
    printf '%s\t644\tops/host/devloop-command-project\n' "$DEVLOOP_PROJECT_FILE"
    if [ -n "$DROPIN_FILE" ]; then
        printf '%s\t644\tops/host/devloop-project.conf\n' "$DROPIN_FILE"
    else
        printf '%s\t644\tops/host/%s\n' "$UNIT_FILE" "$UNIT_TEMPLATE"
    fi
    printf '%s\t440\tops/host/sudoers-supervisor\n' "$SUDOERS_FILE"
    printf '%s\t440\tops/host/sudoers-agent\n' "$AGENT_SUDOERS_FILE"
    # I turni nelle unità systemd temporanee (ADR 0011, #742): l'helper, con i limiti di memoria
    # di ogni turno, e la slice di tutti i turni dell'host.
    printf '%s\t755\tops/host/turn-unit.sh\n' "$TURN_HELPER"
    printf '%s\t644\tops/host/%s\n' "$TURNS_SLICE_FILE" "$TURNS_SLICE"
    for dir in "$SUPERVISOR_OPS_DIR" "$WATCHDOG_OPS_DIR"; do
        printf '%s/params.env\t644\tparams\n' "$dir"
    done
}

# Una directory DIR di OWNER con MODE: la crea, o ne corregge modo e proprietario.
ensure_dir() {
    local dir=$1 mode=$2 owner=$3 group
    group=$(id -gn "$owner" 2>/dev/null || printf '%s' "$owner")
    if [ ! -d "$dir" ]; then
        run install -d -m "$mode" -o "$owner" -g "$group" "$dir"
    elif [ "$(stat -c '%a %U' "$dir")" = "$mode $owner" ]; then
        ok "$dir esiste ($mode, $owner)"
    else
        run chown "$owner:$group" "$dir"
        run chmod "$mode" "$dir"
    fi
}

# ensure_read_acl USER FILE: l'ACL di sola lettura u:USER:r-- su FILE (#554, #543), se manca;
# una più ampia la riduce a r--. Un FILE che non esiste, o che è un link, è un avviso: un file
# sostituito (install, cp, rsync) perde le ACL, e lo script si riesegue dopo averlo rimesso.
ensure_read_acl() {
    local user=$1 file=$2 entry
    if ! [ -f "$file" ] || [ -L "$file" ]; then
        warn "$file non esiste o è un link: crearlo (setup-devloop.sh), poi rieseguire questo script"
        return 0
    fi
    # getfacl può aggiungere alla riga un commento #effective.
    entry=$(getfacl -p --omit-header "$file" 2>/dev/null | grep "^user:$user:" | head -n 1 || true)
    entry=${entry%%[[:space:]]*}
    if [ "$entry" = "user:$user:r--" ]; then
        ok "ACL presente: $entry"
    else
        [ -z "$entry" ] || warn "ACL attuale $entry: la riduco a r--"
        run setfacl -m "u:$user:r--" "$file"
    fi
}

# ensure_traverse_acl USER DIR: l'ACL di solo attraversamento u:USER:--x sulla directory DIR
# (#573), se manca; una più ampia la riduce a --x. Serve a raggiungere per percorso i file di uno
# state_dir 750 (run.log, l'overlay con la sua ACL di sola lettura), senza elencarlo. Una DIR che
# non esiste, o che è un link, è un avviso: si crea (setup-devloop.sh), poi si riesegue lo script.
ensure_traverse_acl() {
    local user=$1 dir=$2 entry
    if ! [ -d "$dir" ] || [ -L "$dir" ]; then
        warn "$dir non esiste o è un link: crearlo (setup-devloop.sh), poi rieseguire questo script"
        return 0
    fi
    entry=$(getfacl -p --omit-header "$dir" 2>/dev/null | grep "^user:$user:" | head -n 1 || true)
    entry=${entry%%[[:space:]]*}
    if [ "$entry" = "user:$user:--x" ]; then
        ok "ACL presente: $entry"
    else
        [ -z "$entry" ] || warn "ACL attuale $entry: la riduco a --x"
        run setfacl -m "u:$user:--x" "$dir"
    fi
}

# ensure_events_acl USER: la lettura del flusso degli eventi del progetto (#683) per USER, il
# supervisore o il coordinatore, che la sveglia dei ruoli legge come sé stessa. La directory
# STATE_PATH/events, di DEVLOOP_USER, 750 (la crea, se manca: devloop run vi scrive); su di essa
# l'ACL u:USER:r-x, e l'ACL di default d:u:USER:r--, che ogni segmento nuovo eredita; su ogni file
# che c'è già u:USER:r--. Nessuna scrittura: una voce più ampia si riduce. L'attraversamento
# delle directory sopra (la home di devloop, lo state_dir) lo mettono gli script dei ruoli. Per
# progetto: l'utente di un ruolo condiviso fra più progetti la riceve sul flusso di ciascun
# progetto da setup-*.sh di quel progetto.
ensure_events_acl() {
    local user=$1 dir=$STATE_PATH/$EVENTS_DIR entries file
    if [ -L "$dir" ] || { [ -e "$dir" ] && ! [ -d "$dir" ]; }; then
        warn "$dir non è una directory: rimuoverlo come $DEVLOOP_USER, poi rieseguire questo script"
        return 0
    fi
    if ! [ -d "$STATE_PATH" ]; then
        warn "$STATE_PATH non esiste: crearlo (setup-devloop.sh), poi rieseguire questo script"
        return 0
    fi
    ensure_dir "$dir" 750 "$DEVLOOP_USER"
    # getfacl può aggiungere alle righe un commento #effective.
    entries=$(getfacl -p --omit-header "$dir" 2>/dev/null | sed 's/[[:space:]].*//' || true)
    if grep -qx "user:$user:r-x" <<<"$entries" && grep -qx "default:user:$user:r--" <<<"$entries"
    then
        ok "ACL presenti su $dir: user:$user:r-x, default:user:$user:r--"
    else
        run setfacl -m "u:$user:r-x,d:u:$user:r--" "$dir"
    fi
    for file in "$dir"/*; do
        [ -f "$file" ] && ! [ -L "$file" ] || continue
        ensure_read_acl "$user" "$file"
    done
}

# ops_enabled_roles: i ruoli accesi del progetto (#751), "supervisor", "coordinator", entrambi
# ("supervisor coordinator") o nessuno (una riga vuota), dal file EVENTS_ROLES che devloop run e
# gli script di setup dei ruoli scrivono nel flusso degli eventi. Il watchdog e la sentinella dei
# ruoli non leggono l'overlay, che ha i segreti del progetto. Nulla, e 1, se il file manca, non si
# legge o non ha la forma attesa: è un errore dell'installazione, mai dei ruoli spenti.
ops_enabled_roles() {
    local file=$STATE_PATH/$EVENTS_DIR/$EVENTS_ROLES line='' out=''
    [ -f "$file" ] || return 1
    IFS= read -r line <"$file" 2>/dev/null || return 1
    [[ $line =~ ^supervisor=(on|off)\ coordinator=(on|off)$ ]] || return 1
    if [ "${BASH_REMATCH[1]}" = on ]; then
        out=supervisor
    fi
    if [ "${BASH_REMATCH[2]}" = on ]; then
        out="${out:+$out }coordinator"
    fi
    printf '%s\n' "$out"
}

# ops_notify_mailbox: devloop run consegna gli avvisi all'operatore nella casella con devloop
# notify (#1050): il file EVENTS_NOTIFY del flusso degli eventi, un file regolare, dice "mailbox".
# Senza il file (una copia fissata di prima di #1050), o con un altro backend, 1.
ops_notify_mailbox() {
    local file=$STATE_PATH/$EVENTS_DIR/$EVENTS_NOTIFY line=''
    [ -f "$file" ] && ! [ -L "$file" ] || return 1
    IFS= read -r line <"$file" 2>/dev/null || return 1
    [ "$line" = mailbox ]
}

# ops_role_event ROLE LINE: LINE, una riga del flusso degli eventi, sveglia ROLE, il supervisore
# (docs/devloop/guide.md, "Waking the supervising agent"): ogni evento, tranne la routine. Un
# altro ruolo non ha eventi: il coordinatore è ritirato (ADR 0013, passo 5, #991). LINE può avere
# l'ora ("HH:MM ") davanti, come la stampa devloop watch: il filtro la salta. Il filtro della
# sveglia del supervisore (role-wait.sh, #602) e della sentinella dei ruoli a riposo
# (role-sentinel.sh, #684). La riga della base di devloop watch non è un evento.
ops_role_event() {
    local role=$1 line=$2
    [ "$role" = supervisor ] || return 1
    [[ $line =~ ^[0-9]{2}:[0-9]{2}\ (.*)$ ]] && line=${BASH_REMATCH[1]}
    [ -n "$line" ] || return 1
    [[ $line == 'watch baseline:'* ]] && return 1
    # La routine (#682), riconosciuta da devloop run per l'autore, mai per il testo: l'archivio
    # del riepilogo giornaliero ("report by") e i commenti del supervisore stesso.
    [[ $line =~ ^(PR|issue)\ \#[0-9]+\ (report|$role\ comment)\ by\  ]] && return 1
    return 0
}

# ops_rest_start ROLE: l'inizio (secondi dall'epoca) del riposo dichiarato di ROLE (#684), da
# COORDINATION_DIR/rest/ROLE ("<inizio> <motivo>"); nulla, e 1, se non è a riposo o lo stato non
# si legge.
ops_rest_start() {
    local at='' why=''
    [ -f "$COORDINATION_DIR/$COORDINATION_REST/$1" ] || return 1
    read -r at why <"$COORDINATION_DIR/$COORDINATION_REST/$1" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] || return 1
    printf '%s\n' "$at"
}

# ops_rest_wake ROLE: l'ora (secondi dall'epoca) del segnale di risveglio di ROLE che la
# sentinella ha scritto (COORDINATION_DIR/rest/ROLE.wake, "<ora> <motivo>"), e il motivo; nulla,
# e 1, se non c'è.
ops_rest_wake() {
    local at='' why=''
    [ -f "$COORDINATION_DIR/$COORDINATION_REST/$1.wake" ] || return 1
    read -r at why <"$COORDINATION_DIR/$COORDINATION_REST/$1.wake" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] || return 1
    printf '%s %s\n' "$at" "$why"
}

# ops_pause_start: l'inizio (secondi dall'epoca) della pausa dell'operatore (#685), da
# COORDINATION_DIR/rest/pause, un file regolare di root, non un link, "<inizio> pausa"; nulla, e
# 1, senza pausa. Il file di un altro utente non è una pausa, come per devloop (operator_pause di
# devloop/rest.py): i ruoli scrivono in rest/, ma la pausa la apre e la chiude solo l'operatore.
ops_pause_start() {
    local file=$COORDINATION_DIR/$COORDINATION_REST/$REST_PAUSE owner='' kind='' at='' why=''
    [ -f "$file" ] && ! [ -L "$file" ] || return 1
    read -r owner kind < <(stat -c '%u %F' -- "$file" 2>/dev/null) || return 1
    [ "$owner" = 0 ] && [ "$kind" = 'regular file' ] || return 1
    read -r at why <"$file" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [[ $why == pausa || $why == 'pausa '* ]] || return 1
    printf '%s\n' "$at"
}

# ops_roles_off: i ruoli spenti per ordine dell'operatore (#748), da COORDINATION_DIR/rest/roles-off,
# un file regolare di root, non un link, "<inizio> ruoli-spenti <ruoli>": stampa "<inizio>
# <ruoli>" ("-" se nessuna sessione era aperta); nulla, e 1, senza lo stato. Vale solo durante la
# pausa dell'operatore (ops_pause_start): senza la pausa, o con il file di un altro utente, i
# ruoli non sono spenti. Lo scrive e lo toglie solo il comando devloop dell'host, come root.
ops_roles_off() {
    local file=$COORDINATION_DIR/$COORDINATION_REST/$REST_ROLES_OFF owner='' kind=''
    local at='' word='' roles=''
    ops_pause_start >/dev/null || return 1
    [ -f "$file" ] && ! [ -L "$file" ] || return 1
    read -r owner kind < <(stat -c '%u %F' -- "$file" 2>/dev/null) || return 1
    [ "$owner" = 0 ] && [ "$kind" = 'regular file' ] || return 1
    read -r at word roles <"$file" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [ "$word" = ruoli-spenti ] \
        && [[ $roles =~ ^(-|(supervisor|coordinator)( (supervisor|coordinator))?)$ ]] || return 1
    printf '%s %s\n' "$at" "$roles"
}

# ops_maintenance: la manutenzione dell'host (#705), da COORDINATION_DIR/rest/maintenance, un file
# regolare di root, non un link, "<inizio> manutenzione <scadenza> <sezioni>": stampa "<inizio>
# <scadenza> <sezioni>", con "-" come scadenza finché il servizio non è fermo; nulla, e 1, senza
# manutenzione. Il file di un altro utente non è una manutenzione, come per devloop
# (host_maintenance di devloop/rest.py).
ops_maintenance() {
    local file=$COORDINATION_DIR/$COORDINATION_REST/$REST_MAINTENANCE owner='' kind=''
    local at='' word='' expiry='' sections=''
    [ -f "$file" ] && ! [ -L "$file" ] || return 1
    read -r owner kind < <(stat -c '%u %F' -- "$file" 2>/dev/null) || return 1
    [ "$owner" = 0 ] && [ "$kind" = 'regular file' ] || return 1
    read -r at word expiry sections <"$file" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [ "$word" = manutenzione ] && [[ $expiry =~ ^([0-9]{1,12}|-)$ ]] \
        && [ -n "$sections" ] || return 1
    printf '%s %s %s\n' "$at" "$expiry" "$sections"
}

# ops_role_stopped ROLE: il ruolo fermato dall'operatore con `devloop role stop` (#753), da
# COORDINATION_DIR/rest/ROLE.stopped, un file regolare di root, non un link, "<ora> fermato
# <autore>": stampa "<ora> <autore>"; nulla, e 1, senza il file. Il file di un altro utente, un
# ruolo compreso, non lo è.
ops_role_stopped() {
    local file=$COORDINATION_DIR/$COORDINATION_REST/$1$REST_STOPPED_SUFFIX owner='' kind=''
    local at='' word='' who=''
    [ -f "$file" ] && ! [ -L "$file" ] || return 1
    read -r owner kind < <(stat -c '%u %F' -- "$file" 2>/dev/null) || return 1
    [ "$owner" = 0 ] && [ "$kind" = 'regular file' ] || return 1
    read -r at word who <"$file" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [ "$word" = fermato ] && [[ $who =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] \
        || return 1
    printf '%s %s\n' "$at" "$who"
}

# ops_role_session ROLE: la sessione tmux del ruolo per questo progetto (#629, #1101):
# devloop-<ruolo>-<progetto> con PROJECT, devloop-<ruolo> senza.
ops_role_session() {
    printf 'devloop-%s%s\n' "$1" "${PROJECT:+-$PROJECT}"
}

# ops_lock_held FILE: il lock esclusivo su FILE è tenuto (da role-wait.sh con flock): un lock
# condiviso non si ottiene (#684, #1101). Apre FILE in sola lettura, senza crearlo.
ops_lock_held() {
    local fd held=1
    { exec {fd}<"$1"; } 2>/dev/null || return 1
    flock -n -s "$fd" || held=0
    exec {fd}<&-
    [ "$held" = 0 ]
}

# ops_wait_state ROLE: l'attesa normale dichiarata da ROLE (#1101), da
# COORDINATION_DIR/heartbeat/ROLE.wait ("<inizio> <modo>"): stampa "<inizio> <modo>"; nulla, e 1,
# se non c'è o non è valida.
ops_wait_state() {
    local at='' mode=''
    [ -f "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.wait" ] || return 1
    read -r at mode <"$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.wait" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [[ $mode =~ ^(wait|tmux)$ ]] || return 1
    printf '%s %s\n' "$at" "$mode"
}

# ops_delivery_ok ROLE: l'ultima consegna riuscita della sveglia di ROLE (#1101), da
# COORDINATION_DIR/heartbeat/ROLE.delivery-ok ("<ora>[ <modo>[ probe=<nome>]]"): stampa la riga
# validata ("<ora>" o "<ora> <resto>"); nulla, e 1, se non c'è o non è valida.
ops_delivery_ok() {
    local at='' rest=''
    [ -f "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivery-ok" ] || return 1
    read -r at rest <"$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivery-ok" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] || return 1
    if [ -n "$rest" ]; then
        printf '%s %s\n' "$at" "$rest"
    else
        printf '%s\n' "$at"
    fi
}

# ops_delivery_failed ROLE: l'ultimo fallimento della consegna della sveglia di ROLE (#1101), da
# COORDINATION_DIR/heartbeat/ROLE.delivery-failed ("<ora> <motivo>[ avvio=<avvio>]", l'avvio dal
# #1171, ops_delivery_start): stampa "<ora> <motivo>", senza l'avvio; nulla, e 1, se non c'è o non
# è valido.
ops_delivery_failed() {
    local at='' why=''
    [ -f "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivery-failed" ] || return 1
    read -r at why <"$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivery-failed" 2>/dev/null || return 1
    [[ $why =~ ^(.*[^\ ])\ +avvio=[A-Za-z0-9._-]+$ ]] && why=${BASH_REMATCH[1]}
    [[ $at =~ ^[0-9]{1,12}$ ]] && [ -n "$why" ] && [[ $why != avvio=* ]] || return 1
    printf '%s %s\n' "$at" "$why"
}

# ops_delivered ROLE: l'ora (secondi dall'epoca) della sveglia consegnata a ROLE e non ancora
# ripresa (#1003), da COORDINATION_DIR/heartbeat/ROLE.delivered ("<ora>[ cursore=<id>:<numero>]
# avvio=<avvio>"), che role-wait.sh scrive quando esce con le righe per il ruolo e toglie quando il
# ruolo la rilancia; nulla, e 1, se non c'è o non è valida. La leggono il watchdog dei ruoli,
# check-host.sh e la sentinella (#1217).
ops_delivered() {
    local at=''
    [ -f "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivered" ] || return 1
    read -r at _ <"$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivered" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] || return 1
    printf '%s\n' "$at"
}

# ops_delivered_cursor ROLE: il cursore del flusso della sveglia consegnata a ROLE (#1217), dal
# campo "cursore=<id>:<numero>" di heartbeat/ROLE.delivered (ops_delivered): l'identità del flusso
# e l'ultimo evento che la sveglia ha letto. Stampa "<id> <numero>"; nulla, e 1, senza il campo
# (una consegna di role-wait.sh di prima del #1217, o senza cursore).
ops_delivered_cursor() {
    local line=''
    [ -f "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivered" ] || return 1
    { IFS= read -r line || [ -n "$line" ]; } \
        <"$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.delivered" 2>/dev/null || return 1
    [[ $line =~ \ cursore=([0-9a-f]{1,64}):([0-9]{1,18})(\ |$) ]] || return 1
    printf '%s %s\n' "${BASH_REMATCH[1]}" "${BASH_REMATCH[2]}"
}

# ops_pending ROLE: ciò che la sentinella (role-sentinel.sh, #1217) ha rilevato per ROLE dopo una
# sveglia che il ruolo non ha ancora preso in carico, da COORDINATION_DIR/rest/ROLE.pending
# ("<consegna> <dal> <eventi> <messaggi>": l'ora della consegna, o del suo fallimento, a cui si
# riferisce; l'ora della prima rilevazione; gli eventi nuovi del flusso dopo la consegna; i
# messaggi nella casella all'ultimo giro): stampa i quattro campi; nulla, e 1, se non c'è o non è
# valido. Gli eventi restano nel flusso, dopo il cursore del ruolo: la sentinella li conta, non li
# consuma.
ops_pending() {
    local at='' since='' count='' messages=''
    [ -f "$COORDINATION_DIR/$COORDINATION_REST/$1.pending" ] || return 1
    read -r at since count messages <"$COORDINATION_DIR/$COORDINATION_REST/$1.pending" 2>/dev/null \
        || return 1
    [[ $at =~ ^[0-9]{1,12}$ && $since =~ ^[0-9]{1,12}$ && $count =~ ^[0-9]{1,9}$ \
        && $messages =~ ^[0-9]{1,9}$ ]] || return 1
    printf '%s %s %s %s\n' "$at" "$since" "$count" "$messages"
}

# ops_pending_text ROLE AT: il testo di ops_pending per la consegna delle AT, senza percorsi
# dell'host (finisce negli avvisi all'operatore); nulla, e 1, se la sentinella non ha rilevato
# nulla dopo quella consegna.
ops_pending_text() {
    local line at since count messages
    line=$(ops_pending "$1") || return 1
    read -r at since count messages <<<"$line"
    [ "$at" = "$2" ] || return 1
    printf 'la sentinella ha rilevato dalle %s %s eventi nuovi e %s messaggi nella casella, conservati finché la sessione non li prende in carico' \
        "$(date -u -d "@$since" +%Y-%m-%dT%H:%M:%SZ)" "$count" "$messages"
}

# ops_delivery_start ROLE KIND: l'avvio (START_ID di start-role.sh, #1121) con cui role-wait.sh ha
# registrato la consegna KIND della sveglia di ROLE (#1171), "delivered" o "delivery-failed", dal
# campo "avvio=<avvio>" in fondo alla riga di COORDINATION_DIR/heartbeat/ROLE.KIND: stampa
# l'avvio, "-" se il registro non lo ha (scritto prima di #1171, o da un'attesa senza un avvio
# noto); nulla, e 1, senza il registro.
ops_delivery_start() {
    local file=$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.$2 line=''
    [ -f "$file" ] || return 1
    { IFS= read -r line || [ -n "$line" ]; } <"$file" 2>/dev/null || return 1
    if [[ $line =~ \ avvio=([A-Za-z0-9._-]+)\ *$ ]]; then
        printf '%s\n' "${BASH_REMATCH[1]}"
    else
        printf -- '-\n'
    fi
}

# ops_delivery_current ROLE AT START: la consegna della sveglia di ROLE registrata alle AT con
# l'avvio START (ops_delivery_start) è dell'avvio attuale del ruolo (#1171), quello dell'ultimo
# battito o stato di riposo (ops_beat_session); torna 1 se è di un avvio precedente. Con i due
# avvii noti decide l'identità: un avvio diverso è una sessione precedente, anche se il suo
# registro è più recente (l'attesa staccata della sessione chiusa che registra il suo fallimento
# dopo l'avvio della nuova). Con un avvio non noto ("-": un registro di prima di #1171) decide
# l'ora: role-wait.sh toglie le consegne prima di scrivere il battito, e una consegna più vecchia
# dell'ultimo battito o riposo è di un'attesa a cui il ruolo ha già risposto. Senza il registro
# della sessione, dell'avvio attuale, come prima.
ops_delivery_current() {
    local line='' m_at='' m_sess='' m_start=''
    line=$(ops_beat_session "$1") || return 0
    read -r m_at m_sess m_start <<<"$line"
    if [ "$3" != - ] && [ "$m_start" != - ]; then
        [ "$3" = "$m_start" ]
        return
    fi
    [ "$2" -ge "$m_at" ]
}

# ops_beat_session ROLE: l'identità della sessione che ha scritto l'ultimo battito o stato di
# riposo di ROLE (#1098), da COORDINATION_DIR/heartbeat/ROLE.session ("<ora> <sessione> <avvio>"):
# stampa "<ora> <sessione> <avvio>"; nulla, e 1, se non c'è o non è valido.
ops_beat_session() {
    local at='' sess='' start_id=''
    [ -f "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.session" ] || return 1
    read -r at sess start_id <"$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1.session" 2>/dev/null \
        || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [[ $sess =~ ^[A-Za-z0-9._-]+$ ]] \
        && [[ $start_id =~ ^(-|[A-Za-z0-9._-]+)$ ]] || return 1
    printf '%s %s %s\n' "$at" "$sess" "$start_id"
}

# ops_access_expr KIND: l'espressione di bash che verifica, con il builtin `[` (che rispetta le
# ACL, #554, mai /usr/bin/test), l'accesso KIND al percorso "$1": file-r un file leggibile, dir-rx
# una directory leggibile, dir-wx una directory scrivibile. La usano ops_role_helpers_ready (#1098)
# e ops_role_session_access (#1169), ciascuna nel suo contesto. Torna 2 su un KIND sconosciuto.
ops_access_expr() {
    case $1 in
        file-r) printf '%s' '[ -f "$1" ] && [ -r "$1" ]' ;;
        dir-rx) printf '%s' '[ -d "$1" ] && [ -r "$1" ] && [ -x "$1" ]' ;;
        dir-wx) printf '%s' '[ -d "$1" ] && [ -w "$1" ] && [ -x "$1" ]' ;;
        *) return 2 ;;
    esac
}

# ops_role_helpers_ready ROLE USER [STRICT] [TOKEN_CLONE]: verifica che USER possa accedere agli
# helper e ai percorsi operativi di ROLE (#1098), usando il builtin `[` di bash come USER (che
# rispetta le ACL, #554, mai /usr/bin/test). Con STRICT=1 verifica anche la presenza di ogni
# helper; con STRICT=0 verifica quelli presenti su disco e quelli sotto SUPERVISOR_OPS_DIR se la
# directory esiste. Stampa solo nomi dei parametri, mai percorsi dell'host (#583). Torna 0 se
# tutto è accessibile, 1 altrimenti.
ops_role_helpers_ready() {
    local role=$1 user=$2 strict=${3:-0} token_clone=${4:-} failed=0
    local as_user=() check_ops=0
    [ "$role" = supervisor ] || return 0
    [ "$(id -un)" = "$user" ] || as_user=(sudo -u "$user" -H --)
    if [ "$strict" = 1 ] || [ -e "$SUPERVISOR_OPS_DIR" ]; then
        check_ops=1
    fi
    _ops_helper_probe() {
        local kind=$1 path=$2 label=$3 must=$4
        if [ "$must" != 1 ] && [ ! -e "$path" ]; then
            return 0
        fi
        case $kind in
            file-r)
                if "${as_user[@]}" /usr/bin/bash -c "$(ops_access_expr file-r)" _ "$path" 2>/dev/null; then
                    printf '  ok: %s accessibile a %s\n' "$label" "$user"
                else
                    printf '  da fare: accesso in lettura a %s per %s (setup-%s.sh o ACL)\n' \
                        "$label" "$user" "$role"
                    failed=1
                fi
                ;;
            dir-rx)
                if "${as_user[@]}" /usr/bin/bash -c "$(ops_access_expr dir-rx)" _ "$path" 2>/dev/null; then
                    printf '  ok: %s leggibile da %s\n' "$label" "$user"
                else
                    printf '  da fare: accesso in lettura alla directory %s per %s (setup-%s.sh o ACL)\n' \
                        "$label" "$user" "$role"
                    failed=1
                fi
                ;;
            dir-wx)
                if "${as_user[@]}" /usr/bin/bash -c "$(ops_access_expr dir-wx)" _ "$path" 2>/dev/null; then
                    printf '  ok: %s scrivibile da %s\n' "$label" "$user"
                else
                    printf '  da fare: accesso in scrittura alla directory %s per %s (setup-%s.sh o gruppo %s)\n' \
                        "$label" "$user" "$role" "$COORDINATION_GROUP"
                    failed=1
                fi
                ;;
        esac
    }
    _ops_helper_probe file-r "$SUPERVISOR_OPS_DIR/host/role-wait.sh" \
        '$SUPERVISOR_OPS_DIR/host/role-wait.sh' "$check_ops"
    _ops_helper_probe file-r "$SUPERVISOR_OPS_DIR/host/mailbox.sh" \
        '$SUPERVISOR_OPS_DIR/host/mailbox.sh' "$check_ops"
    _ops_helper_probe file-r "$SUPERVISOR_OPS_DIR/lib.sh" \
        '$SUPERVISOR_OPS_DIR/lib.sh' "$check_ops"
    _ops_helper_probe file-r "$SUPERVISOR_OPS_DIR/params.env" \
        '$SUPERVISOR_OPS_DIR/params.env' "$check_ops"
    _ops_helper_probe file-r "$STATE_PATH/config.local.toml" \
        '$STATE_PATH/config.local.toml' "$strict"
    _ops_helper_probe dir-rx "$STATE_PATH/$EVENTS_DIR" \
        "\$STATE_PATH/$EVENTS_DIR" "$strict"
    _ops_helper_probe dir-wx "$COORDINATION_DIR/$COORDINATION_HEARTBEAT" \
        "\$COORDINATION_DIR/$COORDINATION_HEARTBEAT" "$strict"
    _ops_helper_probe dir-wx "$COORDINATION_DIR/$COORDINATION_REST" \
        "\$COORDINATION_DIR/$COORDINATION_REST" "$strict"
    _ops_helper_probe dir-rx "$COORDINATION_DIR/to-supervisor" \
        '$COORDINATION_DIR/to-supervisor' "$strict"
    _ops_helper_probe dir-wx "$COORDINATION_DIR/to-operator" \
        '$COORDINATION_DIR/to-operator' "$strict"
    if [ -n "$token_clone" ]; then
        _ops_helper_probe file-r "$token_clone/scripts/supervisor-token.py" \
            '$SUPERVISOR_CLONE/scripts/supervisor-token.py' "$strict"
    fi
    return "$failed"
}

# ops_tmux_stale_groups USER GROUP: i gruppi del server tmux già attivo di USER (#1169). Una
# sessione nuova di USER nasce nel suo server tmux, se c'è, e ne eredita i gruppi: quelli di quando
# il server è partito, non quelli che la configurazione degli utenti dà a USER dopo (per esempio il
# gruppo della casella di un progetto aggiunto allo stesso utente, #643). La casella fra i ruoli è
# root:GROUP 2770 (ensure_coordination): senza GROUP il processo non legge la casella né scrive il
# battito. Confronta i gruppi configurati (id -G USER) con quelli del processo del server (Gid e
# Groups di /proc/<pid>/status, sotto OPS_HOST_ROOT nei test). Torna 0, e stampa "<mancanti> <in
# più> <sessioni>", quando GROUP è fra i gruppi configurati ma non fra quelli del processo:
# <mancanti> sono i gruppi configurati che il processo non ha, <in più> quelli del processo non più
# configurati, <sessioni> le sessioni aperte nel server. Torna 1 senza server, con GROUP nel
# processo o con GROUP fuori dalla configurazione (lo dice il controllo degli helper); 2 se i
# gruppi del processo non si leggono. Stampa solo numeri: né nomi né identificativi dell'host
# (#583).
ops_tmux_stale_groups() {
    local user=$1 group=$2 gid='' pid='' sessions='' status='' line='' real='' g
    local missing=0 extra=0 count=0
    local -a as_user=() configured=() process=()
    [ "$(id -un)" = "$user" ] || as_user=(sudo -u "$user" -H --)
    sessions=$("${as_user[@]}" tmux list-sessions -F '#{pid}' 2>/dev/null) || return 1
    pid=${sessions%%$'\n'*}
    [[ $pid =~ ^[1-9][0-9]{0,9}$ ]] || return 1
    count=$(printf '%s\n' "$sessions" | grep -c .) || count=0
    gid=$(getent group "$group" 2>/dev/null | cut -d: -f3) || gid=''
    [[ $gid =~ ^[0-9]+$ ]] || return 1
    read -ra configured <<<"$(id -G "$user" 2>/dev/null || true)"
    [[ " ${configured[*]} " == *" $gid "* ]] || return 1
    status=$(host_path "/proc/$pid/status")
    line=$(grep -m1 '^Gid:' "$status" 2>/dev/null) || return 2
    read -r _ real _ <<<"$line"
    [[ $real =~ ^[0-9]+$ ]] || return 2
    line=$(grep -m1 '^Groups:' "$status" 2>/dev/null) || return 2
    read -ra process <<<"${line#Groups:}"
    [[ " ${process[*]} " == *" $real "* ]] || process+=("$real")
    [[ " ${process[*]} " != *" $gid "* ]] || return 1
    for g in "${configured[@]}"; do
        [[ " ${process[*]} " == *" $g "* ]] || missing=$((missing + 1))
    done
    for g in "${process[@]}"; do
        [[ " ${configured[*]} " == *" $g "* ]] || extra=$((extra + 1))
    done
    printf '%s %s %s\n' "$missing" "$extra" "$count"
}

# ops_sh_quote S: S fra apici singoli, una parola sola per /bin/sh (anche con apici in S).
ops_sh_quote() {
    local q="'" s=$1
    printf "'%s'" "${s//$q/$q\\$q$q}"
}

# ops_role_session_access ROLE USER: l'accesso effettivo della sessione nuova di USER alla casella
# di ROLE ($COORDINATION_DIR/to-ROLE, in lettura) e alla directory del battito
# ($COORDINATION_DIR/$COORDINATION_HEARTBEAT, in scrittura) (#1169), verificato nel contesto in cui
# la sessione nascerà: nel server tmux già attivo di USER, se c'è, con tmux run-shell, che esegue
# la sonda in un processo figlio del server, con le sue credenziali (i gruppi di quando è partito,
# e le ACL); senza server, come USER con sudo, il contesto del server nuovo che start-role.sh
# avvierà. Le verifiche sono quelle di ops_access_expr, e ognuna ha un limite di durata
# (OPS_SESSION_PROBE_TIMEOUT, 10 secondi per default). Un percorso che non c'è non si verifica (lo
# dice il controllo degli helper). Non cambia permessi, gruppi né sessioni. Stampa una riga
# "  da fare:" per ogni accesso negato, con i nomi dei parametri, mai l'utente, i gruppi o i
# percorsi dell'host (#583). Torna 0 se gli accessi ci sono, 1 se uno è negato, 2 se una sonda non
# dà esito (run-shell senza risposta, oltre il limite, o un'uscita diversa da quella di `[`).
ops_role_session_access() {
    local role=$1 user=$2 limit=${OPS_SESSION_PROBE_TIMEOUT:-10} server=0 failed=0 unknown=0
    local where='nel server tmux nuovo, con i gruppi configurati'
    local -a as_user=()
    [ "$(id -un)" = "$user" ] || as_user=(sudo -u "$user" -H --)
    if "${as_user[@]}" tmux list-sessions -F '#{pid}' >/dev/null 2>&1; then
        server=1
        where='nel server tmux già attivo'
    fi
    _ops_session_probe() {
        local kind=$1 path=$2 label=$3 what=$4 expr command out rc=0
        [ -e "$path" ] || return 0
        expr=$(ops_access_expr "$kind")
        if [ "$server" = 1 ]; then
            # L'esito torna nell'output di run-shell: tmux non dà l'uscita del comando. tmux
            # espande i formati nel comando: ## vi è un #.
            command="/usr/bin/bash -c $(ops_sh_quote "$expr") _ $(ops_sh_quote "$path")"
            command+=' </dev/null >/dev/null 2>&1; echo "devloop-probe-rc=$?"'
            out=$(timeout "$limit" "${as_user[@]}" tmux run-shell "${command//#/##}" \
                </dev/null 2>/dev/null) || true
            if [[ $out =~ devloop-probe-rc=([0-9]+) ]]; then
                rc=${BASH_REMATCH[1]}
            else
                unknown=1
                return 0
            fi
        else
            timeout "$limit" "${as_user[@]}" /usr/bin/bash -c "$expr" _ "$path" </dev/null \
                >/dev/null 2>&1 || rc=$?
        fi
        [ "$rc" = 0 ] && return 0
        # Solo 1, l'esito di `[`, è un diniego: il limite (124), una shell che non parte (126,
        # 127) o un sudo rifiutato non dicono nulla dell'accesso.
        if [ "$rc" != 1 ]; then
            unknown=1
            return 0
        fi
        printf '  da fare: accesso in %s alla directory %s per la sessione nuova, %s\n' \
            "$what" "$label" "$where"
        failed=1
    }
    _ops_session_probe dir-rx "$COORDINATION_DIR/to-$role" "\$COORDINATION_DIR/to-$role" lettura
    _ops_session_probe dir-wx "$COORDINATION_DIR/$COORDINATION_HEARTBEAT" \
        "\$COORDINATION_DIR/$COORDINATION_HEARTBEAT" scrittura
    [ "$failed" = 0 ] || return 1
    [ "$unknown" = 0 ] || return 2
    return 0
}

# ops_pane_text_busy_reason TESTO: stampa il motivo se le ultime righe non vuote del pannello
# tmux mostrano una domanda interattiva/approvazione o un turno attivo, e torna 0; 1 se pronto
# (#1101). Dal #1217 anche la domanda dei permessi di Claude Code ("Do you want to proceed?").
ops_pane_text_busy_reason() {
    local tail='' lower=''
    tail=$(printf '%s\n' "$1" | awk 'NF { buf[n++] = $0 } END { s = n > 12 ? n - 12 : 0; for (i = s; i < n; i++) print buf[i] }')
    lower=${tail,,}
    if [[ $lower =~ (quick\ safety\ check|one\ you\ trust|trust\ this\ folder|trust\ the\ files|do\ you\ trust|would\ you\ like\ to\ run|do\ you\ want\ to\ proceed|press\ enter\ to\ confirm|allow\ once|approve\ this|yes,\ proceed|no,\ exit) ]]; then
        printf 'domanda-interattiva'
        return 0
    fi
    if [[ $lower =~ (esc\ to\ interrupt|ctrl\+c\ to\ interrupt|working\ \(|thinking\.\.\.|thinking…|running\ command) ]]; then
        printf 'turno-attivo'
        return 0
    fi
    return 1
}

# ops_pane_busy_reason SESSION [AS_USER_CMD...]: verifica se il pannello tmux di SESSION non è
# pronto a ricevere una sveglia (copy-mode, domanda interattiva/approvazione, turno attivo):
# stampa il motivo e torna 0; torna 1 se pronto (#1101).
ops_pane_busy_reason() {
    local session=$1 in_mode='' pane=''
    shift
    in_mode=$("$@" tmux display-message -p -t "=$session:" '#{pane_in_mode}' 2>/dev/null) \
        || { printf 'tmux'; return 0; }
    if [ "$in_mode" != 0 ]; then
        printf 'copy-mode'
        return 0
    fi
    pane=$("$@" tmux capture-pane -p -t "=$session:" 2>/dev/null) \
        || { printf 'tmux'; return 0; }
    ops_pane_text_busy_reason "$pane"
}

# ops_pane_wake_status TESTO TAG [PROMPT]: classifica il pannello tmux dopo l'invio di una sveglia
# marcata TAG (#1121), separando il contenuto della bozza dagli indicatori della CLI prima di
# classificare il turno con ops_pane_text_busy_reason:
# - accepted: dopo la sveglia marcata TAG (e fuori dal testo della bozza) compare un turno attivo
#   (ops_pane_text_busy_reason = turno-attivo), un nuovo prompt, oppure output dell'assistente;
# - busy:<motivo>: domanda interattiva/approvazione fuori dalla bozza (prima o dopo TAG), oppure
#   turno attivo non riferito a TAG (mai inviare Invio);
# - draft: TAG è ancora nella bozza di input del prompt corrente, senza conferma del turno dopo di
#   essa né domande interattive sul resto del pannello;
# - unchanged: il pannello non mostra né TAG né indicatori di sessione occupata.
ops_pane_wake_status() {
    local pane=$1 tag=$2 prompt=${3:-} parsed='' kind='' confirmed='' outside_count=0 after_count=0
    local outside='' after='' rest='' busy=''
    local -a parsed_lines=()
    parsed=$(python3 -I -B - "$pane" "$tag" "$prompt" <<'EOF'
import re, sys

pane, tag, prompt = sys.argv[1], sys.argv[2], sys.argv[3]
lines = [line.rstrip() for line in pane.splitlines() if line.strip()]
if not lines or not tag:
    print('absent')
    if lines:
        print('\n'.join(lines))
    sys.exit(0)

prompt_re = re.compile(r'^\s*(?:[│┃|]\s*)?[›>](?:\s|$)')
footer_re = re.compile(
    r'^\s*(?:[╰└╭┌╯┘╮┐─━═┄┈│┃|]+$'
    r'|\?\s*for shortcuts\b'
    r'|.*\bcontext left\b'
    r'|.*\b(?:shift\+tab|tab to queue|ctrl\+c to (?!interrupt\b))\b)',
    re.IGNORECASE,
)
box_sep_re = re.compile(r'^\s*[╰└╭┌╯┘╮┐─━═┄┈│┃|]+\s*$')
assistant_re = re.compile(r'^\s*[•●▪▸]\s+\S')
# Righe CLI di stato/dialogo: non sono mai footer passivi; nelle chiamate a 2 argomenti (senza
# PROMPT esplicito) delimitano anche la bozza multi-riga.
cli_status_re = re.compile(
    r'^\s*(?:[•●▪▸⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏*]\s+)?(?:working\s*\(|thinking(?:\.\.\.|…)|running\s+command\b)'
    r'|\b(?:esc\s+to\s+interrupt|ctrl\+c\s+to\s+interrupt)\b'
    r'|\b(?:quick\s+safety\s+check|one\s+you\s+trust|trust\s+this\s+folder|trust\s+the\s+files'
    r'|do\s+you\s+trust|would\s+you\s+like\s+to\s+run|do\s+you\s+want\s+to\s+proceed'
    r'|press\s+enter\s+to\s+confirm'
    r'|allow\s+once|approve\s+this|yes,\s*proceed|no,\s*exit)\b',
    re.IGNORECASE,
)

def compact(text):
    return re.sub(r'\s+', '', text)

def strip_box_edges(text):
    s = text.strip()
    s = re.sub(r'^[│┃|]\s*', '', s)
    s = re.sub(r'\s*[│┃|]$', '', s)
    return s

def line_candidates(raw, is_first):
    s = raw.strip()
    if is_first:
        s = re.sub(r'^(?:[│┃|]\s*)?[›>]\s*', '', s)
    cands = [s]
    s_l = re.sub(r'^[│┃|]\s*', '', s)
    s_r = re.sub(r'\s*[│┃|]$', '', s)
    s_lr = re.sub(r'\s*[│┃|]$', '', s_l)
    for cand in (s_l, s_r, s_lr):
        if cand not in cands:
            cands.append(cand)
    return cands

target_compact = compact(prompt) if prompt else ''
end = len(lines)
while end > 0 and footer_re.match(lines[end - 1]):
    candidate = lines[end - 1]
    if prompt_re.match(candidate) or tag in candidate or cli_status_re.search(candidate):
        break
    if target_compact:
        cand_compact = compact(strip_box_edges(candidate))
        if len(cand_compact) >= 8 and cand_compact in target_compact:
            break
    end -= 1
body = lines[:end]

def find_last_tag_span(chunk):
    tag_compact = compact(tag)
    if not tag_compact:
        return None
    parts = []
    spans = []
    offset = 0
    for idx, line in enumerate(chunk):
        piece = compact(strip_box_edges(line))
        parts.append(piece)
        spans.append((idx, offset, offset + len(piece)))
        offset += len(piece)
    joined = ''.join(parts)
    pos = joined.rfind(tag_compact)
    if pos < 0:
        return None
    end_pos = pos + len(tag_compact)
    start_line = end_line = None
    for idx, s, e in spans:
        if start_line is None and e > pos:
            start_line = idx
        if s < end_pos <= e:
            end_line = idx
            break
    if start_line is None or end_line is None:
        return None
    return start_line, end_line

span = find_last_tag_span(body)
if span is None:
    print('absent')
    if lines:
        print('\n'.join(lines))
    sys.exit(0)

tag_start, tag_end = span
wake_start = tag_start
if not prompt_re.match(body[wake_start]):
    prefix_target = ''
    if target_compact:
        tag_compact = compact(tag)
        t_idx = target_compact.find(tag_compact) if tag_compact else -1
        if t_idx > 0:
            prefix_target = target_compact[:t_idx]
    for back in range(tag_start - 1, max(-1, tag_start - 4), -1):
        if assistant_re.match(body[back]) or box_sep_re.match(body[back]):
            break
        if target_compact:
            matched_prefix = False
            for cand in line_candidates(body[back], bool(prompt_re.match(body[back]))):
                piece = compact(cand)
                if piece and piece in prefix_target:
                    matched_prefix = True
                    break
            if not matched_prefix:
                break
        elif cli_status_re.search(body[back]):
            break
        if prompt_re.match(body[back]):
            wake_start = back
            break

if target_compact:
    target = target_compact
    tag_compact = compact(tag)
    pos = -1
    wake_end = tag_end + 1
    for cand in line_candidates(body[wake_start], True):
        piece = compact(cand)
        if not piece:
            continue
        if target.startswith(piece):
            pos = len(piece)
            wake_end = wake_start + 1
            break
        idx = target.find(piece)
        if idx >= 0:
            pos = idx + len(piece)
            wake_end = wake_start + 1
            break
        if tag_compact and tag_compact in piece and tag_compact in target:
            p_idx = piece.find(tag_compact)
            t_idx = target.find(tag_compact)
            sub = piece[p_idx:]
            if target.startswith(sub, t_idx):
                pos = t_idx + len(sub)
                wake_end = wake_start + 1
                break
    if pos >= 0:
        while pos < len(target) and wake_end < len(body):
            matched = 0
            for cand in line_candidates(body[wake_end], False):
                piece = compact(cand)
                if piece and target.startswith(piece, pos):
                    matched = len(piece)
                    break
            if not matched:
                break
            pos += matched
            wake_end += 1
    if wake_end <= tag_end:
        wake_end = tag_end + 1
else:
    wake_end = tag_end + 1
    while wake_end < len(body):
        line = body[wake_end]
        if prompt_re.match(line) or assistant_re.match(line) or cli_status_re.search(line):
            break
        if box_sep_re.match(line):
            wake_end += 1
            break
        wake_end += 1

outside = lines[:wake_start] + ['›'] + lines[wake_end:]
after = body[wake_end:]
confirmed = 1 if any(prompt_re.match(line) or assistant_re.match(line) for line in after) else 0
print(f'found {confirmed} {len(outside)} {len(after)}')
if outside:
    print('\n'.join(outside))
if after:
    print('\n'.join(after))
EOF
    ) || return 1
    mapfile -t parsed_lines <<<"$parsed"
    read -r kind confirmed outside_count after_count <<<"${parsed_lines[0]:-}"
    case $kind in
        absent)
            if [ "${#parsed_lines[@]}" -gt 1 ]; then
                printf -v rest '%s\n' "${parsed_lines[@]:1}"
            fi
            if [ -n "$rest" ] && busy=$(ops_pane_text_busy_reason "$rest"); then
                printf 'busy:%s\n' "$busy"
            else
                printf 'unchanged\n'
            fi
            ;;
        found)
            if [ "$outside_count" -gt 0 ]; then
                printf -v outside '%s\n' "${parsed_lines[@]:1:$outside_count}"
            fi
            if [ -n "$outside" ] && busy=$(ops_pane_text_busy_reason "$outside") \
                && [ "$busy" != turno-attivo ]; then
                printf 'busy:%s\n' "$busy"
                return 0
            fi
            if [ "$after_count" -gt 0 ]; then
                printf -v after '%s\n' "${parsed_lines[@]:$((1 + outside_count)):$after_count}"
            fi
            if [ -n "$after" ] && busy=$(ops_pane_text_busy_reason "$after"); then
                if [ "$busy" = turno-attivo ]; then
                    printf 'accepted\n'
                else
                    printf 'busy:%s\n' "$busy"
                fi
            elif [ "$confirmed" = 1 ]; then
                printf 'accepted\n'
            else
                printf 'draft\n'
            fi
            ;;
        *)
            return 1
            ;;
    esac
}

# ops_roles_closing: i ruoli spenti (ops_roles_off) o in chiusura (ruoli-in-chiusura di
# `pause --roles-off`, #748, #1101): un file regolare di root, solo durante la pausa.
ops_roles_closing() {
    local file=$COORDINATION_DIR/$COORDINATION_REST/$REST_ROLES_OFF owner='' kind=''
    local at='' word='' roles=''
    ops_pause_start >/dev/null || return 1
    [ -f "$file" ] && ! [ -L "$file" ] || return 1
    read -r owner kind < <(stat -c '%u %F' -- "$file" 2>/dev/null) || return 1
    [ "$owner" = 0 ] && [ "$kind" = 'regular file' ] || return 1
    read -r at word roles <"$file" 2>/dev/null || return 1
    [[ $at =~ ^[0-9]{1,12}$ ]] && [[ $word =~ ^ruoli-(spenti|in-chiusura)$ ]] || return 1
    printf '%s %s\n' "$at" "$word"
}

# ops_maintenance_text "<inizio> <scadenza> <sezioni>": la manutenzione a parole, per le righe
# dei ruoli e del watchdog.
ops_maintenance_text() {
    local at expiry sections until
    read -r at expiry sections <<<"$1"
    if [ "$expiry" = - ]; then
        until='scadenza non ancora fissata: parte dallo stop del servizio'
    else
        until="scadenza $(date -u -d "@$expiry" +%Y-%m-%dT%H:%M:%SZ)"
    fi
    printf 'dal %s, sezioni: %s, %s' "$(date -u -d "@$at" +%Y-%m-%dT%H:%M:%SZ)" "$sections" "$until"
}

# coordination_dirs: le directory della casella, una per riga: COORDINATION_DIR, una directory di
# messaggi per destinatario (COORDINATION_BOXES e COORDINATION_OPERATOR_BOX, #663) con la sua
# done/, e quella dei battiti (#602, COORDINATION_HEARTBEAT).
coordination_dirs() {
    local box
    printf '%s\n' "$COORDINATION_DIR"
    for box in $COORDINATION_BOXES $COORDINATION_OPERATOR_BOX; do
        printf '%s\n' "$COORDINATION_DIR/$box" "$COORDINATION_DIR/$box/done"
    done
    printf '%s\n' "$COORDINATION_DIR/$COORDINATION_HEARTBEAT"
    printf '%s\n' "$COORDINATION_DIR/$COORDINATION_REST"
}

# coordination_mode DIR: il modo di una directory di coordination_dirs: 3770 per quella del
# riposo (#684) e per COORDINATION_DIR (#685), con lo sticky bit, 2770 per le altre. Lo sticky bit
# di COORDINATION_DIR impedisce a un ruolo di rinominare o sostituire le directory di root che
# contiene, rest/ con la pausa dell'operatore per prima.
coordination_mode() {
    if [ "$1" = "$COORDINATION_DIR/$COORDINATION_REST" ] || [ "$1" = "$COORDINATION_DIR" ]; then
        printf '3770'
    else
        printf '2770'
    fi
}

# ensure_coordination USER: la casella fra i ruoli (#543). Il gruppo COORDINATION_GROUP con dentro
# USER, e le directory di coordination_dirs, tutte root:COORDINATION_GROUP 2770 (3770 quella del
# riposo, #684, e COORDINATION_DIR, #685): il supervisore legge la sua casella e scrive
# all'operatore in to-operator/ (#663), nessun altro utente vi entra se non con le ACL
# del watchdog, della sentinella e di devloop. Una voce che è un link o un file al
# posto di una directory (la casella di prima, con un file per destinatario) ferma lo script.
ensure_coordination() {
    local user=$1 dir actual mode
    if getent group "$COORDINATION_GROUP" >/dev/null; then
        ok "il gruppo $COORDINATION_GROUP esiste"
    else
        run groupadd --system "$COORDINATION_GROUP"
    fi
    if id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qxF "$COORDINATION_GROUP"; then
        ok "$user è nel gruppo $COORDINATION_GROUP"
    else
        # Vale dalla prossima sessione dell'utente.
        run usermod -aG "$COORDINATION_GROUP" "$user"
    fi
    for dir in $(coordination_dirs); do
        if [ -L "$dir" ] || { [ -e "$dir" ] && ! [ -d "$dir" ]; }; then
            die "$dir non è una directory: la casella di prima va spostata (ops/host/migrate.md, \"Casella fra i ruoli e sveglia del coordinatore (#543)\"); niente cambiato da qui"
        fi
        mode=$(coordination_mode "$dir")
        if ! [ -d "$dir" ]; then
            run install -d -m "$mode" -o root -g "$COORDINATION_GROUP" "$dir"
            continue
        fi
        actual=$(stat -c '%a %U %G' "$dir")
        if [ "$actual" = "$mode root $COORDINATION_GROUP" ]; then
            ok "$dir: $mode, root, gruppo $COORDINATION_GROUP"
        else
            run chown "root:$COORDINATION_GROUP" "$dir"
            run chmod "$mode" "$dir"
        fi
    done
}

# ops_copy_file SRC DEST: DEST uguale a SRC byte per byte, 644 di root; lo riscrive solo se serve.
# Per le copie di root degli script dei ruoli (SUPERVISOR_OPS_DIR, WATCHDOG_OPS_DIR). DEST entra nel registro dell'installazione con la revisione di SRC (#740).
ops_copy_file() {
    local src=$1 dest=$2
    [ -f "$src" ] || die "manca $src"
    if [ -f "$dest" ] && ! [ -L "$dest" ] && cmp -s "$src" "$dest" \
        && [ "$(stat -c '%a %U' "$dest")" = '644 root' ]; then
        ok "$dest è già aggiornato"
        ops_record "$dest" "$src"
        return
    fi
    run install -m 644 -o root -g root "$src" "$dest" \
        || die "install non riesce a scrivere $dest: setup interrotto"
    ops_record "$dest" "$src"
}

# ops_root_copy DIR FILE...: in DIR, di root 755, i FILE di ops/ e i parametri (params.env).
ops_root_copy() {
    local dir=$1 name
    shift
    ensure_dir "$dir" 755 root
    ensure_dir "$dir/host" 755 root
    for name in "$@"; do
        ops_copy_file "$OPS_DIR/$name" "$dir/$name"
    done
    ops_copy_file "$PARAMS_FILE" "$dir/params.env"
}

# ensure_dir_acl USER DIR PERMS: sulla directory DIR l'ACL u:USER:PERMS (per esempio --x o -wx),
# se manca; una diversa la riporta a PERMS. Una DIR che non esiste, o che è un link, è un avviso.
ensure_dir_acl() {
    local user=$1 dir=$2 perms=$3 entry
    if ! [ -d "$dir" ] || [ -L "$dir" ]; then
        warn "$dir non esiste o è un link: crearlo, poi rieseguire questo script"
        return 0
    fi
    entry=$(getfacl -p --omit-header "$dir" 2>/dev/null | grep "^user:$user:" | head -n 1 || true)
    entry=${entry%%[[:space:]]*}
    if [ "$entry" = "user:$user:$perms" ]; then
        ok "ACL presente: $entry su $dir"
    else
        [ -z "$entry" ] || warn "ACL attuale $entry su $dir: la riporto a $perms"
        run setfacl -m "u:$user:$perms" "$dir"
    fi
}

# overlay_operator_reader FILE: [mailbox] operator_reader dell'overlay FILE (#955), o una riga
# vuota senza la chiave. Nulla, e 1, se FILE manca o non si legge, o il valore non è il nome di
# un utente diverso da root (lo stesso controllo di parse_mailbox di devloop/config.py).
overlay_operator_reader() {
    [ -f "$1" ] && python3 -I -B - "$1" <<'EOF'
import re, sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        data = tomllib.load(fh)
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(1)
table = data.get('mailbox', {})
if not isinstance(table, dict):
    sys.exit(1)
if 'operator_reader' not in table:
    print('')
    sys.exit(0)
value = table['operator_reader']
if (not isinstance(value, str) or value == 'root'
        or not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', value, re.ASCII)):
    sys.exit(1)
print(value)
EOF
}

# operator_reader_acls USER: le ACL dell'utente lettore USER di to-operator/ (#955), una
# "<directory> <permessi>" per riga, come watchdog_acls: l'attraversamento di COORDINATION_DIR,
# rwx su to-operator/ (elenca i messaggi, li legge per nome e li sposta) e -wx su
# to-operator/done/ (vi sposta i messaggi, senza elencarla).
operator_reader_acls() {
    local box=$COORDINATION_DIR/$COORDINATION_OPERATOR_BOX
    printf '%s --x\n' "$COORDINATION_DIR"
    printf '%s rwx\n' "$box"
    printf '%s -wx\n' "$box/done"
}

# ensure_operator_reader: l'utente lettore di to-operator/ (#955, ADR 0013, punto 8), da
# [mailbox] operator_reader dell'overlay dello state_dir. Con la chiave: il suo nome in
# COORDINATION_DIR/COORDINATION_OPERATOR_READER, di root, 644, che mailbox.sh legge al posto
# dell'overlay (l'utente lettore non legge l'overlay, che ha i segreti del progetto), le ACL di
# operator_reader_acls e la lettura dei messaggi di to-operator/, anche futuri (d:u:UTENTE:r--).
# Senza la chiave nulla cambia: niente file e niente ACL. Un utente lettore di prima, diverso da
# quello dell'overlay o tolto, perde il file e le sue ACL. Un overlay che non si legge, o un
# utente che non esiste o che è di devloop o di un ruolo, è un avviso, e nulla cambia.
ensure_operator_reader() {
    local overlay=$STATE_PATH/config.local.toml box=$COORDINATION_DIR/$COORDINATION_OPERATOR_BOX
    local file=$COORDINATION_DIR/$COORDINATION_OPERATOR_READER reader old='' dir perms msg tmp
    local entries
    if ! reader=$(overlay_operator_reader "$overlay"); then
        warn "non leggo [mailbox] operator_reader dell'overlay $overlay, o non è il nome di un utente: l'utente lettore di to-operator/ resta com'è (#955)"
        return 0
    fi
    case $reader in
        '') ;;
        "$DEVLOOP_USER" | "$SUPERVISOR_USER" | "$WATCHDOG_USER")
            warn "[mailbox] operator_reader dell'overlay è $reader, un utente di devloop o di un ruolo: l'utente lettore di to-operator/ è un altro (#955); niente cambiato"
            return 0
            ;;
        *)
            if ! user_exists "$reader"; then
                warn "l'utente lettore di to-operator/ $reader ([mailbox] operator_reader dell'overlay) non esiste: crearlo, poi rieseguire questo script (#955); niente cambiato"
                return 0
            fi
            ;;
    esac
    if [ -L "$file" ] || { [ -e "$file" ] && ! [ -f "$file" ]; }; then
        die "$file non è un file: rimuoverlo, poi rieseguire questo script (#955)"
    fi
    if [ -f "$file" ]; then
        IFS= read -r old <"$file" || true
    fi
    # L'utente lettore di prima, se non è più quello dell'overlay: il file, poi le sue ACL.
    if [ -n "$old" ] && [ "$old" != "$reader" ]; then
        run rm -f "$file"
        if user_exists "$old"; then
            while read -r dir perms; do
                [ -d "$dir" ] && ! [ -L "$dir" ] || continue
                run setfacl -x "u:$old" "$dir" || warn "non tolgo l'ACL di $old da $dir"
            done < <(operator_reader_acls)
            if [ -d "$box" ] && ! [ -L "$box" ]; then
                run setfacl -x "d:u:$old" "$box" || warn "non tolgo l'ACL di default di $old da $box"
                for msg in "$box"/*; do
                    [ -f "$msg" ] && ! [ -L "$msg" ] || continue
                    run setfacl -x "u:$old" "$msg" || warn "non tolgo l'ACL di $old da $msg"
                done
            fi
        fi
        say "  + l'utente lettore di to-operator/ non è più $old (#955)"
        old=''
    fi
    if [ -z "$reader" ]; then
        ok "nessun utente lettore di to-operator/ ([mailbox] operator_reader dell'overlay): la legge solo root"
        return 0
    fi
    if [ "$old" = "$reader" ]; then
        ok "$file nomina già l'utente lettore $reader"
    elif [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] scriverebbe $file (mode 644, di root): $reader"
    else
        tmp=$(mktemp "$COORDINATION_DIR/.$COORDINATION_OPERATOR_READER.XXXXXX") \
            || die "non scrivo $file: mktemp non riesce"
        if printf '%s\n' "$reader" >"$tmp" && chown root:root "$tmp" && chmod 644 "$tmp" \
            && mv -f "$tmp" "$file"; then
            say "  + l'utente lettore di to-operator/ in $file: $reader"
        else
            rm -f "$tmp"
            die "non scrivo $file: setup interrotto"
        fi
    fi
    while read -r dir perms; do
        ensure_dir_acl "$reader" "$dir" "$perms"
    done < <(operator_reader_acls)
    if [ -d "$box" ] && ! [ -L "$box" ]; then
        # getfacl può aggiungere alle righe un commento #effective.
        entries=$(getfacl -p --omit-header "$box" 2>/dev/null | sed 's/[[:space:]].*//' || true)
        if grep -qx "default:user:$reader:r--" <<<"$entries"; then
            ok "ACL presente: default:user:$reader:r-- su $box"
        else
            run setfacl -m "d:u:$reader:r--" "$box"
        fi
        for msg in "$box"/*; do
            [ -f "$msg" ] && ! [ -L "$msg" ] || continue
            ensure_read_acl "$reader" "$msg"
        done
    fi
}

# overlay_declares_coordinator FILE: l'overlay FILE dichiara il coordinatore del progetto (#571),
# con la sua app ([apps.coordinator]) o il suo ruolo ([roles.coordinator]).
overlay_declares_coordinator() {
    [ -f "$1" ] && python3 -I -B - "$1" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        data = tomllib.load(fh)
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(1)
declared = any(isinstance(data.get(table), dict) and 'coordinator' in data[table]
               for table in ('apps', 'roles'))
sys.exit(0 if declared else 1)
EOF
}

# overlay_role_flags FILE: i ruoli accesi nell'overlay FILE (#751), come li scrive devloop run nel
# flusso degli eventi (EVENTS_ROLES): "supervisor=on|off coordinator=on|off", il supervisore con
# [roles.supervisor] come tabella, il coordinatore con [roles.coordinator]. Nulla, e 1, se FILE
# manca o non si legge.
overlay_role_flags() {
    [ -f "$1" ] && python3 -I -B - "$1" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        data = tomllib.load(fh)
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(1)
roles = data.get('roles')
roles = roles if isinstance(roles, dict) else {}
print(' '.join(f"{role}={'on' if isinstance(roles.get(role), dict) else 'off'}"
               for role in ('supervisor', 'coordinator')))
EOF
}

# overlay_role_kind FILE ROLE (#1013): il kind della tabella [roles.ROLE] dell'overlay FILE (la
# CLI con cui start-role.sh avvia il ruolo), o nulla, e 1, se FILE manca, non si legge o non ha
# la tabella con un kind.
overlay_role_kind() {
    [ -f "$1" ] && python3 -I -B - "$1" "$2" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        data = tomllib.load(fh)
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(1)
roles = data.get('roles')
table = roles.get(sys.argv[2]) if isinstance(roles, dict) else None
kind = table.get('kind') if isinstance(table, dict) else None
if not isinstance(kind, str):
    sys.exit(1)
print(kind)
EOF
}

# role_monitors_wanted OVERLAY: il progetto ha l'istanza del watchdog e della sentinella dei ruoli
# (#602, #684): il supervisore acceso nell'overlay OVERLAY ([roles.supervisor] come tabella, #751:
# basta il solo supervisore), o un'istanza già installata (WATCHDOG_DROPIN), che si aggiorna
# anche quando nessun ruolo è più acceso, perché non resti la copia di prima.
role_monitors_wanted() {
    local flags
    if flags=$(overlay_role_flags "$1") && [[ $flags == 'supervisor=on '* ]]; then
        return 0
    fi
    [ -f "$WATCHDOG_DROPIN" ]
}

# ensure_role_flags: i ruoli accesi del progetto (#751) nel flusso degli eventi, il file
# EVENTS_ROLES di DEVLOOP_USER, 640, che il watchdog e la sentinella dei ruoli leggono con le ACL
# di sola lettura del flusso (anche di default) al posto dell'overlay: i flag dall'overlay dello
# state_dir (overlay_role_flags), scritti in un file temporaneo della stessa directory, che ne
# eredita le ACL di default, poi rinominato. devloop run li riscrive al suo avvio. Un overlay che
# non si legge è un avviso, e il file resta com'è.
ensure_role_flags() {
    local dir=$STATE_PATH/$EVENTS_DIR overlay=$STATE_PATH/config.local.toml file flags group tmp
    file=$dir/$EVENTS_ROLES
    if ! flags=$(overlay_role_flags "$overlay"); then
        warn "non leggo l'overlay $overlay: i ruoli accesi non si pubblicano in $file (#751); il watchdog e la sentinella dei ruoli si fermano finché devloop run non li scrive al suo avvio"
        return 0
    fi
    if [ -f "$file" ] && ! [ -L "$file" ] && [ "$(cat "$file" 2>/dev/null)" = "$flags" ]; then
        ok "i ruoli accesi in $file sono già quelli dell'overlay: $flags"
        return 0
    fi
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] scriverebbe $file (mode 640, proprietario $DEVLOOP_USER): $flags"
        return 0
    fi
    [ -d "$dir" ] && ! [ -L "$dir" ] || die "non scrivo $file: $dir non è una directory"
    group=$(id -gn "$DEVLOOP_USER") || die "non scrivo $file: l'utente $DEVLOOP_USER non esiste"
    tmp=$(mktemp "$dir/.$EVENTS_ROLES.XXXXXX") || die "non scrivo $file: mktemp non riesce"
    if printf '%s\n' "$flags" >"$tmp" && chown "$DEVLOOP_USER:$group" "$tmp" \
        && chmod 640 "$tmp" && mv -f "$tmp" "$file"; then
        say "  + i ruoli accesi in $file: $flags"
        return 0
    fi
    rm -f "$tmp"
    die "non scrivo $file: setup interrotto"
}

# Le ACL del watchdog dei ruoli (#602) sulla casella del suo progetto, una "<directory> <permessi>"
# per riga: l'attraversamento di COORDINATION_DIR, di heartbeat/ (legge i battiti, 664, senza
# elencarli) e di rest/ (lo stato di riposo, il lock e il segnale di risveglio, #684), e in
# to-supervisor/ la scrittura dei messaggi e, dal #684, l'elenco (i nomi e le
# ore dei messaggi in attesa di un ruolo a riposo; i messaggi, 640 del gruppo, non li legge); in
# to-operator/ (#744) solo la scrittura dell'avviso all'operatore, senza elencarla.
watchdog_acls() {
    local box
    printf '%s --x\n' "$COORDINATION_DIR" "$COORDINATION_DIR/$COORDINATION_HEARTBEAT" \
        "$COORDINATION_DIR/$COORDINATION_REST"
    for box in $COORDINATION_BOXES; do
        printf '%s rwx\n' "$COORDINATION_DIR/$box"
    done
    printf '%s -wx\n' "$COORDINATION_DIR/$COORDINATION_OPERATOR_BOX"
}

# Le ACL della sentinella dei ruoli a riposo (#684) sulla casella del suo progetto, come
# watchdog_acls: l'attraversamento di COORDINATION_DIR, in rest/ la scrittura del segnale di
# risveglio (senza elencare: legge per nome lo stato dei due ruoli; lo sticky bit le lascia
# rimuovere solo i suoi file) e l'elenco di to-supervisor/, senza scrittura. Dal #1217 anche
# l'attraversamento di heartbeat/, per leggere per nome la sveglia consegnata
# (heartbeat/supervisor.delivered, 664) e il fallimento della consegna, senza elencarli.
sentinel_acls() {
    local box
    printf '%s --x\n' "$COORDINATION_DIR" "$COORDINATION_DIR/$COORDINATION_HEARTBEAT"
    printf '%s -wx\n' "$COORDINATION_DIR/$COORDINATION_REST"
    for box in $COORDINATION_BOXES; do
        printf '%s r-x\n' "$COORDINATION_DIR/$box"
    done
}

# Le ACL di devloop sulla casella (#684): l'attraversamento di COORDINATION_DIR e di rest/, per
# leggere per nome lo stato di riposo dei ruoli ([run] rest_dir dell'overlay). Nessun'altra:
# nemmeno su to-operator/, dove gli avvisi di devloop notify (#1050) li pubblica root, con la
# regola di sudoers-supervisor per mailbox.sh send --to operator.
rest_devloop_acls() {
    printf '%s --x\n' "$COORDINATION_DIR" "$COORDINATION_DIR/$COORDINATION_REST"
}

# ensure_role_watchdog WANTED: il watchdog dei ruoli (#602). Le unità template
# devloop-role-watchdog@.service, @.timer e -failed@.service in SYSTEMD_DIR, una volta per host;
# con WANTED=1 (il progetto ha ruoli da sorvegliare, role_monitors_wanted: il solo supervisore
# basta, #751) anche l'utente WATCHDOG_USER, fuori dal gruppo dei ruoli, le sue ACL sulla casella
# del progetto, la copia di root WATCHDOG_OPS_DIR con i parametri, le drop-in dell'istanza, la
# sentinella, i ruoli accesi nel flusso degli eventi (ensure_role_flags, #751) e il timer
# abilitato e avviato. Con WANTED=0 lo dice e lascia l'istanza com'è.
ensure_role_watchdog() {
    local wanted=$1 unit changed=0 dropin line dir perms
    for unit in $OPS_WATCHDOG_UNITS; do
        put_template "$SYSTEMD_DIR/$unit" 644 root "$unit" && changed=1
    done
    if [ "$wanted" != 1 ]; then
        ok "il progetto non ha ancora ruoli da sorvegliare (nessun [roles.supervisor] come tabella): l'istanza $WATCHDOG_UNIT si prepara quando c'è (rieseguire setup-supervisor.sh)"
        [ "$changed" = 0 ] || run systemctl daemon-reload
        return 0
    fi
    if user_exists "$WATCHDOG_USER"; then
        ok "l'utente $WATCHDOG_USER esiste"
    else
        run useradd --system --user-group --no-create-home --home-dir / \
            --shell /usr/sbin/nologin "$WATCHDOG_USER"
    fi
    if id -nG "$WATCHDOG_USER" 2>/dev/null | tr ' ' '\n' | grep -qxF "$COORDINATION_GROUP"; then
        die "$WATCHDOG_USER è nel gruppo $COORDINATION_GROUP: il watchdog entra solo nella casella del suo progetto, con le ACL (gpasswd -d $WATCHDOG_USER $COORDINATION_GROUP)"
    fi
    while read -r dir perms; do
        ensure_dir_acl "$WATCHDOG_USER" "$dir" "$perms"
    done < <(watchdog_acls)
    # Il lavoro trattenuto da devloop run (#684), nella directory del flusso degli eventi: il
    # watchdog la legge, come i ruoli, con l'attraversamento della home di devloop e dello
    # state_dir.
    ensure_state_reader "$WATCHDOG_USER"
    ops_root_copy "$WATCHDOG_OPS_DIR" $OPS_WATCHDOG_FILES
    for dropin in "$WATCHDOG_DROPIN" "$WATCHDOG_FAILED_DROPIN"; do
        ensure_dir "$(dirname "$dropin")" 755 root
        put_template "$dropin" 644 root role-watchdog-project.conf && changed=1
    done
    ensure_role_sentinel
    [ "$SENTINEL_CHANGED" = 0 ] || changed=1
    ensure_role_boot
    [ "$ROLE_BOOT_CHANGED" = 0 ] || changed=1
    ensure_role_restart
    [ "$ROLE_RESTART_CHANGED" = 0 ] || changed=1
    # I ruoli accesi (#751), che il watchdog e la sentinella leggono al posto dell'overlay.
    ensure_role_flags
    [ "$changed" = 0 ] || run systemctl daemon-reload
    run systemctl enable --now "$WATCHDOG_UNIT.timer"
    run systemctl enable --now "$SENTINEL_UNIT.service"
    # Abilitata, non avviata: parte all'avvio dell'host (#926).
    if [ -L "$SYSTEMD_DIR/multi-user.target.wants/$ROLE_BOOT_UNIT.service" ]; then
        ok "$ROLE_BOOT_UNIT.service è abilitato"
    else
        run systemctl enable "$ROLE_BOOT_UNIT.service"
    fi
    # Il riavvio periodico (#950): il timer acceso solo con ROLE_RESTART_HOUR; senza, spento
    # anche se un setup di prima l'aveva acceso.
    if [ -n "$ROLE_RESTART_HOUR" ]; then
        run systemctl enable --now "$ROLE_RESTART_UNIT.timer"
    elif [ -L "$SYSTEMD_DIR/timers.target.wants/$ROLE_RESTART_UNIT.timer" ]; then
        run systemctl disable --now "$ROLE_RESTART_UNIT.timer"
    fi
}

# ensure_role_restart: il riavvio periodico delle sessioni dei ruoli (#950), spento per default.
# Con ROLE_RESTART_HOUR le unità template in SYSTEMD_DIR, una volta per host, e le drop-in del
# servizio (il comando, con l'operatore di cui role restart accetta il checkout, ROLE_BOOT_UID)
# e del timer (l'ora UTC) dell'istanza del progetto; senza, nulla. ROLE_RESTART_CHANGED=1 se ha
# scritto (o scriverebbe) un'unità o una drop-in.
ROLE_RESTART_CHANGED=0
ensure_role_restart() {
    local unit
    ROLE_RESTART_CHANGED=0
    if [ -z "$ROLE_RESTART_HOUR" ]; then
        ok "riavvio periodico delle sessioni dei ruoli spento (ROLE_RESTART_HOUR vuoto, il default; ops/host/migrate.md, \"Il riavvio periodico delle sessioni dei ruoli (#950)\")"
        return 0
    fi
    for unit in $OPS_ROLE_RESTART_UNITS; do
        put_template "$SYSTEMD_DIR/$unit" 644 root "$unit" && ROLE_RESTART_CHANGED=1
    done
    ensure_dir "$(dirname "$ROLE_RESTART_DROPIN")" 755 root
    put_template "$ROLE_RESTART_DROPIN" 644 root role-restart-project.conf && ROLE_RESTART_CHANGED=1
    ensure_dir "$(dirname "$ROLE_RESTART_TIMER_DROPIN")" 755 root
    put_template "$ROLE_RESTART_TIMER_DROPIN" 644 root role-restart-timer-project.conf \
        && ROLE_RESTART_CHANGED=1
    [ -n "$ROLES_CHECKOUT" ] \
        || warn "manca ROLES_CHECKOUT: $ROLE_RESTART_UNIT non riapre le sessioni che chiuderebbe, e non ne chiude nessuna"
    return 0
}

# ensure_role_boot: le sessioni dei ruoli all'avvio dell'host (#926), con il watchdog: l'unità
# template in SYSTEMD_DIR, una volta per host, e la drop-in dell'istanza del progetto, con
# l'operatore di cui role boot accetta il checkout (ROLE_BOOT_UID). Avvisa se il comando non
# potrà riaprire le sessioni: senza ROLES_CHECKOUT, o con un checkout né di root né
# dell'operatore che esegue lo script. ROLE_BOOT_CHANGED=1 se ha scritto (o scriverebbe)
# l'unità o la drop-in.
ROLE_BOOT_CHANGED=0
ensure_role_boot() {
    local unit
    ROLE_BOOT_CHANGED=0
    for unit in $OPS_ROLE_BOOT_UNITS; do
        put_template "$SYSTEMD_DIR/$unit" 644 root "$unit" && ROLE_BOOT_CHANGED=1
    done
    ensure_dir "$(dirname "$ROLE_BOOT_DROPIN")" 755 root
    put_template "$ROLE_BOOT_DROPIN" 644 root role-boot-project.conf && ROLE_BOOT_CHANGED=1
    if [ -z "$ROLES_CHECKOUT" ]; then
        warn "manca ROLES_CHECKOUT: all'avvio dell'host $ROLE_BOOT_UNIT non riapre le sessioni dei ruoli, e fallisce dicendo il comando per farlo (ops/host/migrate.md, \"Le sessioni dei ruoli all'avvio dell'host (#926)\")"
    elif [ "$ROLE_BOOT_UID" = 0 ] \
        && [ "$(stat -c %u -- "$ROLES_CHECKOUT" 2>/dev/null || true)" != 0 ]; then
        warn "ROLES_CHECKOUT ($ROLES_CHECKOUT) non c'è, o non è né di root né dell'operatore che esegue questo script con sudo: all'avvio dell'host $ROLE_BOOT_UNIT non vi esegue start-role.sh, e fallisce dicendo perché"
    fi
    return 0
}

# ensure_state_reader USER: USER legge il flusso degli eventi del progetto (#683) e run.log:
# l'attraversamento della home di devloop e dello state_dir, e le ACL di sola lettura del flusso.
ensure_state_reader() {
    local user=$1
    ensure_traverse_acl "$user" "$DEVLOOP_HOME"
    ensure_traverse_acl "$user" "$STATE_PATH"
    ensure_events_acl "$user"
}

# ensure_role_sentinel: la sentinella dei ruoli a riposo (#684), con il watchdog: le unità
# template in SYSTEMD_DIR, l'utente SENTINEL_USER fuori dal gruppo dei ruoli, le sue ACL sulla
# casella (sentinel_acls) e sullo state_dir (ensure_state_reader), la drop-in dell'istanza; e
# l'attraversamento della casella e di rest/ per devloop (rest_devloop_acls), che non avvia lavoro
# nuovo con un ruolo a riposo. SENTINEL_CHANGED=1 se ha scritto (o scriverebbe) un'unità o la
# drop-in.
SENTINEL_CHANGED=0
ensure_role_sentinel() {
    local unit dir perms
    SENTINEL_CHANGED=0
    for unit in $OPS_SENTINEL_UNITS; do
        put_template "$SYSTEMD_DIR/$unit" 644 root "$unit" && SENTINEL_CHANGED=1
    done
    if user_exists "$SENTINEL_USER"; then
        ok "l'utente $SENTINEL_USER esiste"
    else
        run useradd --system --user-group --no-create-home --home-dir / \
            --shell /usr/sbin/nologin "$SENTINEL_USER"
    fi
    if id -nG "$SENTINEL_USER" 2>/dev/null | tr ' ' '\n' | grep -qxF "$COORDINATION_GROUP"; then
        die "$SENTINEL_USER è nel gruppo $COORDINATION_GROUP: la sentinella entra solo nella casella del suo progetto, con le ACL (gpasswd -d $SENTINEL_USER $COORDINATION_GROUP)"
    fi
    while read -r dir perms; do
        ensure_dir_acl "$SENTINEL_USER" "$dir" "$perms"
    done < <(sentinel_acls)
    ensure_state_reader "$SENTINEL_USER"
    while read -r dir perms; do
        ensure_dir_acl "$DEVLOOP_USER" "$dir" "$perms"
    done < <(rest_devloop_acls)
    ensure_dir "$(dirname "$SENTINEL_DROPIN")" 755 root
    put_template "$SENTINEL_DROPIN" 644 root role-sentinel-project.conf && SENTINEL_CHANGED=1
    return 0
}

# ensure_mailbox_prune DIR: la pulizia di done/ delle caselle del progetto (#707). Le unità
# template devloop-mailbox-prune@.service e @.timer in SYSTEMD_DIR, una volta per host, la drop-in
# dell'istanza del progetto con la copia di root DIR (MAILBOX_OPS_DIR), da cui gira
# `mailbox.sh prune` come root, e il timer abilitato e avviato. Non è il watchdog dei ruoli, che
# rileva e non cambia nulla (ADR 0002).
ensure_mailbox_prune() {
    local unit changed=0
    MAILBOX_OPS_DIR=$1
    for unit in $OPS_MAILBOX_UNITS; do
        put_template "$SYSTEMD_DIR/$unit" 644 root "$unit" && changed=1
    done
    ensure_dir "$(dirname "$MAILBOX_DROPIN")" 755 root
    put_template "$MAILBOX_DROPIN" 644 root mailbox-prune-project.conf && changed=1
    [ "$changed" = 0 ] || run systemctl daemon-reload
    if [ -L "$SYSTEMD_DIR/timers.target.wants/$MAILBOX_UNIT.timer" ]; then
        ok "$MAILBOX_UNIT.timer è abilitato"
    else
        run systemctl enable --now "$MAILBOX_UNIT.timer"
    fi
}

# clone_origin DIR: l'URL dell'origin del clone DIR, letto da .git/config senza eseguire git nel
# clone d'altri; vuoto se non si legge. origin_slug URL: owner/nome di quell'URL di GitHub.
clone_origin() {
    awk '/^[[:space:]]*\[/ { inside = ($0 ~ /^[[:space:]]*\[remote "origin"\]/) }
         inside && /^[[:space:]]*url[[:space:]]*=/ { sub(/^[^=]*=[[:space:]]*/, ""); print; exit }' \
        "$1/.git/config" 2>/dev/null || true
}
origin_slug() { printf '%s' "$1" | sed -E 's#^.*github\.com[:/]##; s#/+$##; s#\.git$##'; }

# repo_public REPO: GitHub dà REPO senza credenziali (#718), a un git ls-remote anonimo: nessun
# file di configurazione di git (né di sistema, né dell'utente, né di un repository: gira in /),
# nessun helper delle credenziali, nessuna richiesta sul terminale, solo HTTPS, al più 60 secondi.
# Falso per un repository privato, e anche quando GitHub non si raggiunge. Non scrive nulla.
repo_public() {
    (cd / && env -u GIT_CONFIG_PARAMETERS -u GIT_CONFIG_COUNT -u GIT_DIR HOME=/nonexistent \
        XDG_CONFIG_HOME=/nonexistent GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
        GIT_TERMINAL_PROMPT=0 GIT_ASKPASS=false SSH_ASKPASS=false GIT_ALLOW_PROTOCOL=https \
        timeout 60 git ls-remote "https://github.com/$1.git" HEAD) </dev/null >/dev/null 2>&1
}

# token_clone OVERLAY: il clone del repository gestito privato in DEVLOOP_CLONE, come utente
# devloop, con `devloop clone` (#716): un token dell'app del dispatcher limitato a contents=read,
# con il codice del clone della sorgente (SOURCE_CLONE) e solo repo e [apps] di OVERLAY (#718).
# Solo quando OVERLAY dichiara [apps.dispatcher] e la key_dir di devloop ha la sua chiave;
# altrimenti è un passo a mano, che fa la prossima esecuzione dello script.
token_clone() {
    local overlay=$1 doc="ops/README.md, «Un repository privato»"
    if ! overlay_declares_app "$overlay" dispatcher; then
        todo "il clone di $REPO, privato: [apps.dispatcher] in $overlay e la chiave di ${APP_PREFIX}dispatcher in $DEVLOOP_KEY_DIR, poi rieseguire questo script ($doc)"
    elif ! compgen -G "$DEVLOOP_KEY_DIR/${APP_PREFIX}dispatcher.*.private-key.pem" >/dev/null 2>&1; then
        todo "il clone di $REPO, privato: la chiave di ${APP_PREFIX}dispatcher in $DEVLOOP_KEY_DIR, poi rieseguire questo script ($doc)"
    else
        as_user "$DEVLOOP_USER" /usr/bin/env -C "$SOURCE_CLONE" PYTHONPATH="$SOURCE_CLONE" \
            /usr/bin/python3 -P -m devloop --local-config "$overlay" clone "$DEVLOOP_CLONE"
    fi
}

# ensure_source_clone USER DIR: in DIR, di USER, un clone di SOURCE_REPO con il tag SOURCE_REF
# di origin estratto (#571). Da lì il supervisore di un progetto con la sorgente a parte lancia
# scripts/supervisor-token.py, che il repository gestito non contiene. Un clone di un altro repository ferma lo script; uno che c'è
# già passa al tag SOURCE_REF, che si riesegue lo script dopo averlo cambiato.
ensure_source_clone() {
    local user=$1 dir=$2 origin slug
    if [ -d "$dir/.git" ]; then
        origin=$(clone_origin "$dir")
        slug=$(origin_slug "$origin")
        [ "${slug,,}" = "${SOURCE_REPO,,}" ] \
            || die "$dir è un clone di '${origin:-origine sconosciuta}', non di $SOURCE_REPO: scegliere un altro percorso"
        ok "$dir è già un clone di $SOURCE_REPO"
    else
        as_user "$user" git clone --quiet "https://github.com/$SOURCE_REPO.git" "$dir"
    fi
    # Il tag come è su origin, anche se il clone ne aveva uno locale con lo stesso nome.
    as_user "$user" git -C "$dir" fetch --quiet --no-tags origin \
        "+refs/tags/$SOURCE_REF:refs/tags/$SOURCE_REF"
    as_user "$user" git -C "$dir" checkout --quiet --detach "refs/tags/$SOURCE_REF"
}

# role_git_cmd RUOLO KEY_DIR TOKEN_CLONE AZIONE CLONE: in ROLE_GIT il comando che fa AZIONE
# (clone, fetch o check di scripts/role-git.py) sul clone CLONE del ruolo con un token della sua
# app limitato a contents=read (#717): scripts/RUOLO-token.py di TOKEN_CLONE, con la key_dir del
# ruolo e lo state_dir del progetto, e un --perm contents=read esplicito, esegue role-git.py
# dello stesso clone, che passa il token solo nell'ambiente di git, come i fetch di devloop
# (#716). Si esegue come l'utente del ruolo.
role_git_cmd() {
    local role=$1 key_dir=$2 token_clone=$3 action=$4 clone=$5
    ROLE_GIT=(env -C "$token_clone" "DEVLOOP_APP_KEY_DIR=$key_dir" /usr/bin/python3
              "scripts/$role-token.py" --state-dir "$STATE_PATH" --perm contents=read --
              /usr/bin/python3 scripts/role-git.py "$action" "$clone")
}

# ensure_role_clone RUOLO UTENTE CLONE KEY_DIR TOKEN_CLONE PARAMETRO: in CLONE (il parametro
# PARAMETRO), di UTENTE, il clone di REPO da cui parte la sessione del ruolo (#643). Un clone già
# lì di un altro repository è di un altro progetto: si ferma. Un repository che si legge senza
# credenziali si clona come prima, senza token. Uno privato (#717) si clona, o con il clone già lì
# si aggiorna, con l'app del ruolo (role_git_cmd); finché mancano la chiave del ruolo o
# scripts/role-git.py in TOKEN_CLONE (senza SOURCE_REPO è il clone stesso), lo dice fra le cose da
# fare e si riesegue dopo. Con --dry-run non va in rete: stampa il clone senza credenziali e il
# comando con l'app, per un repository privato.
ensure_role_clone() {
    local role=$1 user=$2 clone=$3 key_dir=$4 token_clone=$5 param=$6 action=clone origin slug
    if [ -d "$clone/.git" ]; then
        # Un clone per progetto (ADR 0006, R8): uno di un altro repository è di un altro
        # progetto, e non si condivide. L'origin si legge dal file, senza eseguire git nel clone.
        origin=$(clone_origin "$clone")
        slug=$(origin_slug "$origin")
        [ "${slug,,}" = "${REPO,,}" ] \
            || die "$clone è un clone di '${origin:-origine sconosciuta}', non di $REPO: è di un altro progetto, scegliere un altro $param"
        ok "$clone è già un clone di $REPO"
        action=fetch
    fi
    role_git_cmd "$role" "$key_dir" "$token_clone" "$action" "$clone"
    if [ "$DRY_RUN" = 1 ]; then
        [ "$action" = fetch ] || as_user "$user" git clone "https://github.com/$REPO.git" "$clone"
        say "  se $REPO non si legge senza credenziali (repository privato, #717), il $action con l'app $role (contents: read):"
        as_user "$user" "${ROLE_GIT[@]}"
        return 0
    fi
    if repo_public "$REPO"; then
        [ "$action" = fetch ] || as_user "$user" git clone "https://github.com/$REPO.git" "$clone"
        return 0
    fi
    say "  $REPO non si legge senza credenziali: repository privato, il $action con l'app $role (contents: read, #717)"
    if [ ! -f "$token_clone/scripts/role-git.py" ]; then
        todo "$token_clone non ha scripts/role-git.py: senza SOURCE_REPO lo script dei token è nel clone del ruolo stesso, che per un repository privato non si fa senza; con SOURCE_REPO il tag SOURCE_REF è precedente a #717. Indicare in SOURCE_REPO e SOURCE_REF una sorgente di devloop che lo contiene (ops/README.md, \"Un altro progetto\"), poi rieseguire questo script"
        return 0
    fi
    if ! compgen -G "$key_dir/$APP_PREFIX$role.*.private-key.pem" >/dev/null 2>&1; then
        todo "copiare la chiave di $APP_PREFIX$role in $key_dir, poi rieseguire questo script: il $action di un repository privato si fa con la sua app (#717)"
        return 0
    fi
    as_user "$user" "${ROLE_GIT[@]}" \
        || warn "il $action di $REPO con l'app $APP_PREFIX$role non è riuscito: l'app ha contents: read ed è installata sul repository, e [apps.$role] è nell'overlay? Poi rieseguire questo script (#717)"
}

# Sostituisce i segnaposto @NOME@ di un file dichiarativo con i valori dei parametri.
render() {
    local text var
    text=$(<"$1")
    for var in $OPS_TEMPLATE_VARS; do
        text=${text//"@$var@"/"${!var}"}
    done
    if [[ $text =~ @[A-Z_]+@ ]]; then
        die "segnaposto non risolto in $1: ${BASH_REMATCH[0]}"
    fi
    printf '%s\n' "$text"
}

confirm() {
    local answer
    [ "$ASSUME_YES" = 1 ] && return 0
    [ -t 0 ] || die "$1: serve una conferma e non c'è un terminale; rieseguire con --yes"
    read -r -p "$1 [s/N] " answer
    [[ $answer =~ ^[sSyY] ]]
}

# Controlla /etc/os-release (OPS_OS_RELEASE nei test) e l'architettura. Su una piattaforma
# diversa da quella verificata avvisa e chiede conferma; non rifiuta.
ops_check_platform() {
    local file=${OPS_OS_RELEASE:-/etc/os-release} id='' version='' arch
    arch=${OPS_ARCH:-$(uname -m)}
    if [ -r "$file" ]; then
        # shellcheck disable=SC1090
        id=$(. "$file" && printf '%s' "${ID:-}")
        # shellcheck disable=SC1090
        version=$(. "$file" && printf '%s' "${VERSION_ID:-}")
    fi
    step 'Piattaforma'
    if [ "$id" = "$VERIFIED_ID" ] && [ "$version" = "$VERIFIED_VERSION" ] && [ "$arch" = "$VERIFIED_ARCH" ]; then
        ok "Ubuntu $version su $arch: piattaforma verificata"
        return 0
    fi
    warn "piattaforma non verificata: ${id:-sconosciuta} ${version:-?} su $arch (verificata: Ubuntu 26.04 LTS su aarch64)"
    if [ "$DRY_RUN" = 1 ] || [ "${1:-}" = readonly ]; then
        return 0
    fi
    confirm 'Continuare su una piattaforma non verificata?' || die "interrotto dall'operatore"
}

require_root() {
    [ "$DRY_RUN" = 1 ] || [ "$(id -u)" = 0 ] || die 'va eseguito come root (sudo), oppure con --dry-run'
}
