#!/usr/bin/env bash
# Il watchdog dei ruoli di devloop (#602; ADR 0002, seconda precisazione del 2026-11-23, punto
# 6): controlla i battiti che role-wait.sh di supervisore e coordinatore scrive in
# COORDINATION_DIR/heartbeat/ e, quando un ruolo è fermo, lo dice all'altro nella casella e
# all'operatore. Rileva e non agisce: non ha chiavi GitHub, non avvia né ferma nulla.
#
# Lo esegue il timer devloop-role-watchdog@<progetto>.timer, ogni 5 minuti, con l'unità
# devloop-role-watchdog@<progetto>.service: come WATCHDOG_USER, un utente di sistema del solo
# progetto, che non è nel gruppo dei ruoli ma ha, con le ACL che mettono setup-supervisor.sh e
# setup-coordinator.sh, solo l'attraversamento di COORDINATION_DIR e di heartbeat/ e la scrittura
# in to-supervisor/ e to-coordinator/ della casella del suo progetto. Dalla copia di root in
# WATCHDOG_OPS_DIR, con i parametri del progetto copiati lì (params.env).
#
# Ogni ruolo è in uno di tre stati (#684; ADR 0002, precisazione del 2026-11-26):
# - attivo: battiti regolari, niente da fare;
# - a riposo: lo stato di riposo che il ruolo ha dichiarato (COORDINATION_DIR/rest/<ruolo>, che
#   role-wait.sh --rest scrive), la sentinella dei ruoli attiva (devloop-role-sentinel@<progetto>)
#   e il lock del ruolo tenuto (rest/<ruolo>.lock, con flock): un'informazione nel journal, non un
#   allarme, una volta per ingresso («a riposo dal …, coda vuota»). A riposo un ruolo non batte, e
#   il watchdog segnala solo le anomalie: la sentinella non attiva; il lock non tenuto (la sessione
#   è morta); il riposo dichiarato con del lavoro: la coda non
#   vuota (issue in coda, anche bloccate da prerequisiti, o in lavorazione, PR aperte) o un
#   controllo di prontezza o un'implementazione trattenuti, che devloop run scrive nel file hold
#   del flusso degli eventi, da più di REST_WAKE_TIMEOUT secondi, o un messaggio nella sua casella
#   da più di REST_MAILBOX_AGE secondi dal suo arrivo. Un ruolo a riposo con un'anomalia si
#   segnala come un ruolo fermo;
# - fermo: nessun riposo valido, e il battito manca o è più vecchio di due periodi (il periodo è
#   quello scritto nel battito, "<ora> <periodo>"); oppure (#746) un riposo, o una pausa, con il
#   segnale della sentinella (rest/<ruolo>.wake) scritto dopo il suo inizio e senza risposta da più
#   di REST_WAKE_TIMEOUT secondi: il risveglio del ruolo non gira (per esempio la CLI l'ha fermato
#   per la memoria), e il segnale non lo legge nessuno. Del segnale l'avviso dice solo il tipo
#   (casella, evento, …), non il motivo, che può contenere percorsi dell'host.
# Durante la pausa dell'operatore (#685: COORDINATION_DIR/rest/pause, di root, che scrive solo
# `devloop --project <progetto> pause`, ops_pause_start di lib.sh) un ruolo che aspetta con il suo
# stato e il suo lock è **in pausa**, non a riposo: il lavoro in attesa non è un'anomalia, le altre
# anomalie del riposo restano. Del progetto, una volta per pausa, un'informazione nel journal, «in
# pausa per ordine dell'operatore dal …», con il lavoro in attesa (le issue e le PR aperte della
# coda dell'ultimo tick, che devloop run scrive nel file queue del flusso degli eventi), perché la
# pausa non si dimentichi.
# Con i ruoli spenti per ordine dell'operatore (#748: COORDINATION_DIR/rest/roles-off, di root,
# che scrive solo `devloop --project <progetto> pause --roles-off` e che vale solo durante la
# pausa, ops_roles_off di lib.sh) ogni ruolo è **spento**: le sessioni chiuse, i lock non tenuti,
# i battiti vecchi, i segnali della sentinella e i messaggi nelle caselle non sono anomalie, né
# avvisi. Del progetto, una volta per stato, un'informazione nel journal, «ruoli spenti per ordine
# dell'operatore dal …»; li riaccende solo l'operatore, con `devloop resume`.
# Durante la manutenzione dell'host (#705: COORDINATION_DIR/rest/maintenance, di root, che crea
# solo `devloop --project <progetto> maintenance start`, ops_maintenance di lib.sh) un ruolo che
# aspetta in manutenzione (lo stato "<inizio> manutenzione" e il lock) è **in manutenzione**: il
# lavoro in attesa non è un'anomalia, né la sentinella non attiva o i suoi segnali (la sveglia
# legge da sé la casella); il lock non tenuto e il messaggio vecchio nella casella restano
# anomalie. Del progetto, una volta per manutenzione, un'informazione nel journal, «in
# manutenzione dal …, sezioni …, scadenza …»; alla scadenza, se nessuno l'ha chiusa, una volta,
# la riga "allarme all'operatore:" (l'avviso con devloop notify lo manda il timer
# devloop-maintenance@<progetto>.timer, come root, che sopravvive a un riavvio).
# Un ruolo fermato dall'operatore con `devloop role stop` (#753: COORDINATION_DIR/rest/<ruolo>.stopped,
# di root, ops_role_stopped di lib.sh) resta fermo, e si segnala come gli altri: il ruolo serve, e
# qualcuno deve riavviarlo. L'avviso dice però la causa, «fermato dall'operatore» con l'ora e
# l'autore, invece di un ruolo caduto; il file conta solo se è stato scritto non prima dell'ultimo
# battito e dell'ultimo riposo del ruolo.
# Controlla solo i ruoli accesi (#751): il supervisore con [roles.supervisor] come tabella, il
# coordinatore con [roles.coordinator]. Non legge l'overlay: i due flag li legge dal file roles del
# flusso degli eventi (ops_enabled_roles), che scrivono devloop run al suo avvio e
# setup-supervisor.sh o setup-coordinator.sh; un file che manca o non si legge è un errore
# dell'installazione (esce con 1), mai dei ruoli spenti. Un ruolo spento non lo valuta e non gli
# scrive: lo dice nel journal, una volta, come informazione («il coordinatore è spento»). Il suo
# stato di riposo, i battiti e la casella restano dove sono.
# Un ruolo fermo o in anomalia, con entrambi i ruoli accesi:
# - il supervisore, con il coordinatore attivo o a riposo: un messaggio in to-coordinator/ (il
#   coordinatore lo gestisce dal suo runbook, "Stopped roles"), nessun avviso all'operatore;
# - il coordinatore, con il supervisore attivo o a riposo: un messaggio in to-supervisor/ e un
#   avviso all'operatore;
# - entrambi: un avviso all'operatore, e un messaggio in entrambe le caselle, per il primo
#   ruolo che riparte.
# Con un solo ruolo acceso, fermo o in anomalia (#751): nessun ruolo acceso resta operativo, quindi
# un avviso all'operatore, e un messaggio nella sola casella di quel ruolo, per quando riparte.
# Un messaggio a un ruolo a riposo lo sveglia, attraverso la sentinella.
# Ogni avviso nomina il progetto. Lo stesso messaggio non si ripete finché lo stato non cambia: lo
# stato dell'ultimo controllo sta in STATE_DIRECTORY (StateDirectory= dell'unità).
# L'avviso all'operatore (#744) va, una volta per cambio di stato, in to-operator/ della casella
# (#663, che l'operatore e l'agent dell'host leggono come root; e una volta al primo controllo
# con il coordinatore già fermo per un watchdog di prima di #744) e nel journal di systemd (la riga
# "avviso all'operatore:"); e con `devloop notify` del progetto, quando l'overlay ha [notify]. Il
# watchdog non ha chiavi né token e non legge l'overlay: a ogni controllo riuscito tiene il file
# STATE_DIRECTORY/operator ("<da quando> <testo>") finché dura l'avviso (il coordinatore acceso
# fermo o in anomalia, o l'unico ruolo acceso), e lo toglie quando non c'è più. Lo legge l'unità
# devloop-role-watchdog-notify@<progetto> (l'OnSuccess= dell'unità del controllo), come root, con
# `devloop --project <progetto> watchdog alarm` (ops/host/devloop-command), che lo passa a
# `devloop notify` con la chiave roles-stopped:<progetto>:<da quando>: il canale lo ripete a ogni
# intervallo di [notify] finché il coordinatore resta fermo, come l'allarme della manutenzione;
# senza [notify] lo dice nel suo journal.
#
# Con DEVLOOP_WATCHDOG_MODE=failed (l'unità devloop-role-watchdog-failed@<progetto>.service,
# l'OnFailure= dell'unità del controllo) scrive invece che il watchdog è fallito, una volta finché
# un controllo non riesce di nuovo: nelle caselle dei ruoli accesi all'ultimo controllo che li ha
# letti (STATE_DIRECTORY/roles: quell'unità non legge le home), o in to-operator/ quando nessun
# ruolo è acceso o non li ha mai letti (#751).
#
# Esce con 0 dopo un controllo, anche con un ruolo fermo; con 1 se non legge i ruoli accesi o un
# battito o non scrive un messaggio o l'avviso all'operatore (l'unità fallisce, e il suo
# OnFailure= lo segnala); con 2 su un'opzione sbagliata.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"
set +e

usage() {
    say "Uso: bash $0 [--params FILE]"
    say
    say '  --params FILE  i parametri del progetto (default: params.env accanto a questa copia)'
    say
    say 'DEVLOOP_WATCHDOG_MODE=failed: segnala nelle caselle che il watchdog è fallito.'
    say "STATE_DIRECTORY: dove tiene lo stato dell'ultimo controllo (systemd lo imposta)."
}

while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --params)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            PARAMS_FILE=$2
            shift 2
            ;;
        *) printf '%s: opzione sconosciuta: %s (vedi --help)\n' "$(basename "$0")" "$1" >&2; exit 2 ;;
    esac
done
MODE=${DEVLOOP_WATCHDOG_MODE:-check}
case $MODE in check | failed) ;; *) die "DEVLOOP_WATCHDOG_MODE vuole check o failed: '$MODE'" ;; esac

ops_load_params
[ "$(id -un)" = "$WATCHDOG_USER" ] || die "va eseguito come $WATCHDOG_USER, il watchdog dei ruoli"
STATE=${STATE_DIRECTORY:-}
[ -n "$STATE" ] && [ -d "$STATE" ] && [ -w "$STATE" ] \
    || die "manca STATE_DIRECTORY, la directory del suo stato (StateDirectory= dell'unità $WATCHDOG_UNIT)"
cd / || exit 1

if [ -n "$PROJECT" ]; then
    WHO="progetto $PROJECT ($REPO)"
else
    WHO="progetto $REPO"
fi
BEATS=$COORDINATION_DIR/$COORDINATION_HEARTBEAT

# send BOX TESTO: un messaggio in COORDINATION_DIR/BOX, come lo scrivono i ruoli (i runbook,
# "Channel"): un file temporaneo che comincia con ".", poi una rinomina atomica.
send() {
    local dir=$COORDINATION_DIR/$1 text=$2 tmp
    tmp=$(mktemp "$dir/.tmp-XXXXXX" 2>/dev/null) \
        || { say "errore: non scrivo in $dir (ACL di $WATCHDOG_USER: setup-supervisor.sh, setup-coordinator.sh)" >&2; return 1; }
    if chmod 640 "$tmp" && printf '%s\n' "$text" >"$tmp" \
        && mv "$tmp" "$dir/$(date -u +%Y%m%dT%H%M%SZ)-watchdog-${tmp##*.tmp-}.txt"; then
        say "messaggio in $1/: $text"
        return 0
    fi
    rm -f "$tmp"
    say "errore: non scrivo in $dir" >&2
    return 1
}

# Il fallimento del watchdog (OnFailure=): una volta, nelle caselle dei ruoli accesi all'ultimo
# controllo che li ha letti (#751); in to-operator/ senza un ruolo acceso, o senza un controllo
# che li abbia letti.
if [ "$MODE" = failed ]; then
    if [ -e "$STATE/failed" ]; then
        say "watchdog fallito, già segnalato: nessun messaggio nuovo"
        exit 0
    fi
    text="watchdog dei ruoli, $WHO: il controllo dei battiti è fallito, i ruoli fermi non si segnalano. Vedere journalctl -u $WATCHDOG_UNIT.service e check-host.sh."
    enabled=''
    [ -f "$STATE/roles" ] && read -r enabled <"$STATE/roles" 2>/dev/null
    if [ -n "$enabled" ]; then
        for role in $enabled; do
            case $role in supervisor | coordinator) send "to-$role" "$text" || exit 1 ;; esac
        done
    else
        send "$COORDINATION_OPERATOR_BOX" "$text" || exit 1
        say "avviso all'operatore: $text (in $COORDINATION_OPERATOR_BOX/ e nel journal: nessun ruolo acceso noto)"
    fi
    : >"$STATE/failed"
    exit 0
fi

NOW=$(date +%s)
REST=$COORDINATION_DIR/$COORDINATION_REST
HOLD=$STATE_PATH/$EVENTS_DIR/$EVENTS_HOLD
QUEUE=$STATE_PATH/$EVENTS_DIR/$EVENTS_QUEUE
# Lo stato della sentinella, letto solo con un ruolo a riposo.
SENTINEL=''
# L'inizio della pausa dell'operatore (#685), vuoto senza pausa.
PAUSE=$(ops_pause_start) || PAUSE=''
# I ruoli spenti per ordine dell'operatore (#748), solo durante la pausa: "<inizio> <ruoli>",
# vuoto senza lo stato; il suo inizio e i ruoli di cui il comando ha chiuso la sessione.
ROLES_OFF=$(ops_roles_off) || ROLES_OFF=''
OFF_START='' OFF_ROLES=''
[ -z "$ROLES_OFF" ] || read -r OFF_START OFF_ROLES <<<"$ROLES_OFF"
# La manutenzione dell'host (#705), "<inizio> <scadenza> <sezioni>", vuota senza manutenzione; il
# suo inizio, e se è scaduta.
MAINT=$(ops_maintenance) || MAINT=''
MAINT_START='' MAINT_EXPIRED=0
if [ -n "$MAINT" ]; then
    read -r MAINT_START MAINT_EXPIRY _ <<<"$MAINT"
    [ "$MAINT_EXPIRY" != - ] && [ "$NOW" -ge "$MAINT_EXPIRY" ] && MAINT_EXPIRED=1
fi

# utc SECONDI: l'ora UTC di SECONDI dall'epoca.
utc() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

# waiting_work: il lavoro in attesa durante la pausa (#685), dalla coda dell'ultimo tick che
# devloop run scrive nel flusso degli eventi ("<da quando> <coda>").
waiting_work() {
    local at='' text=''
    if [ -f "$QUEUE" ] && read -r at text <"$QUEUE" 2>/dev/null && [[ $at =~ ^[0-9]{1,12}$ ]]
    then
        if [ -n "$text" ]; then
            printf 'lavoro in attesa: %s (la coda di devloop run dalle %s)' "$text" "$(utc "$at")"
        else
            printf 'nessun lavoro in attesa (la coda di devloop run è vuota dalle %s)' "$(utc "$at")"
        fi
    else
        printf 'lavoro in attesa non noto: devloop run non ha scritto %s' "$QUEUE"
    fi
}

# lock_held ROLE: il lock del riposo di ROLE è tenuto (da role-wait.sh --rest, in esclusiva): un
# lock condiviso non si ottiene. Il file si apre in sola lettura, senza crearlo.
lock_held() {
    local fd held=1
    # Fra graffe: la redirezione di stderr vale solo per l'apertura, non per il resto dello script.
    { exec {fd}<"$REST/$1.lock"; } 2>/dev/null || return 1
    flock -n -s "$fd" || held=0
    exec {fd}<&-
    [ "$held" = 0 ]
}

# wake_kind MOTIVO: il tipo del segnale della sentinella ("casella: …", "evento: …", "log: …", …),
# senza il resto (#746): il motivo può contenere percorsi dell'host (la casella, una riga di
# run.log) e il testo finisce nell'avviso all'operatore.
wake_kind() {
    case $1 in
        'casella:'*) printf 'casella' ;;
        'evento:'*) printf 'evento' ;;
        'log:'*) printf 'riga di run.log' ;;
        'servizio:'*) printf 'servizio' ;;
        'lavoro:'*) printf 'lavoro' ;;
        'allarme:'*) printf 'allarme' ;;
        'controllo giornaliero'*) printf 'controllo giornaliero' ;;
        *) printf 'segnale' ;;
    esac
}

# rest ROLE: se ROLE ha dichiarato il riposo, in BEAT_STATE riposo, anomalia o fermo, in BEAT_KEY
# la chiave dello stato (per non ripetere gli avvisi: l'inizio del riposo e le anomalie), in
# BEAT_WHY il perché; torna 1 se ROLE non è a riposo. Un ruolo svegliato dalla sentinella che dopo
# REST_WAKE_TIMEOUT secondi non ha ancora tolto il suo riposo è fermo (#746), non a riposo: il suo
# risveglio non gira (per esempio la CLI l'ha fermato per la memoria) e nessuno legge il segnale.
rest() {
    local role=$1 start wake at why oldest age text queue='coda vuota' anomalies=() name since
    local motive='' waits=0 woken=''
    start=$(ops_rest_start "$role") || return 1
    # In manutenzione (#705) la sveglia del ruolo legge da sé la casella e la manutenzione: la
    # sentinella e i suoi segnali non contano (un passo sull'host può riavviarla).
    read -r at motive <"$REST/$role" 2>/dev/null
    [ -n "$MAINT" ] && [ "$motive" = manutenzione ] && waits=1
    if [ "$waits" = 0 ]; then
        if [ -z "$SENTINEL" ]; then
            SENTINEL=$(systemctl is-active "$SENTINEL_UNIT.service" 2>/dev/null)
            SENTINEL=${SENTINEL:-sconosciuto}
        fi
        if [ "$SENTINEL" != active ]; then
            anomalies+=("sentinella:la sentinella $SENTINEL_UNIT non è attiva ($SENTINEL): nessuno sveglia il ruolo")
        fi
    fi
    wake=$(ops_rest_wake "$role")
    [ "$waits" = 1 ] && wake=''
    if [ -n "$wake" ] && [ "${wake%% *}" -ge "$start" ]; then
        at=${wake%% *}
        why=${wake#* }
        if [ $((NOW - at)) -gt "$REST_WAKE_TIMEOUT" ]; then
            woken="la sentinella l'ha svegliato alle $(utc "$at") ($(wake_kind "$why")), ma dopo più di ${REST_WAKE_TIMEOUT}s (REST_WAKE_TIMEOUT) non ha tolto il riposo né ripreso i battiti: il suo risveglio non gira, per esempio fermato dalla CLI per la memoria"
        fi
    else
        lock_held "$role" \
            || anomalies+=("lock:il riposo è dichiarato, ma il lock $REST/$role.lock non è tenuto: la sessione del ruolo non è viva")
        # Il file del lavoro con un ruolo a riposo, che devloop run scrive con un controllo di
        # prontezza o un'implementazione trattenuti o con la coda non vuota (anche solo di issue
        # bloccate da prerequisiti, che nessuna azione avvia): "<prima volta> <ruoli> <lavoro>".
        # In pausa (#685) il lavoro aspetta l'operatore, in manutenzione (#705) la sua fine: non è
        # un'anomalia.
        if [ -z "$PAUSE" ] && [ -z "$MAINT" ] && [ -f "$HOLD" ] \
            && read -r at why text <"$HOLD" 2>/dev/null \
            && [[ $at =~ ^[0-9]{1,12}$ ]]
        then
            queue="c'è lavoro dalle $(utc "$at") (${text:-lavoro}), la sentinella lo sveglia"
            [ $((NOW - at)) -gt "$REST_WAKE_TIMEOUT" ] \
                && anomalies+=("lavoro:c'è lavoro: ${text:-lavoro} dalle $(utc "$at"), da più di ${REST_WAKE_TIMEOUT}s (REST_WAKE_TIMEOUT)")
        fi
        oldest=$(find "$COORDINATION_DIR/to-$role" -mindepth 1 -maxdepth 1 -type f ! -name '.*' \
                     -printf '%T@\n' 2>/dev/null | sort -n | head -n 1)
        oldest=${oldest%%.*}
        if [ -n "$oldest" ]; then
            age=$((NOW - oldest))
            [ "$age" -gt "$REST_MAILBOX_AGE" ] \
                && anomalies+=("casella:un messaggio aspetta in to-$role/ da $((age / 60)) minuti, più di ${REST_MAILBOX_AGE}s (REST_MAILBOX_AGE)")
        fi
    fi
    if [ "$waits" = 1 ]; then
        name=manutenzione
        since="in manutenzione $(ops_maintenance_text "$MAINT")"
    elif [ -n "$PAUSE" ]; then
        name=pausa
        since="in pausa per ordine dell'operatore dal $(utc "$PAUSE")"
    else
        name=riposo
        since="a riposo dal $(utc "$start")"
    fi
    if [ -n "$woken" ]; then
        BEAT_STATE=fermo
        BEAT_KEY=fermo
        BEAT_WHY="$since, $woken"
        return 0
    fi
    if [ ${#anomalies[@]} -eq 0 ]; then
        BEAT_STATE=$name
        if [ "$waits" = 1 ]; then
            BEAT_KEY="manutenzione@$MAINT_START"
            BEAT_WHY=$since
        elif [ -n "$PAUSE" ]; then
            BEAT_KEY="pausa@$PAUSE"
            BEAT_WHY=$since
        else
            BEAT_KEY="riposo@$start"
            BEAT_WHY="$since, $queue"
        fi
        return 0
    fi
    BEAT_STATE=anomalia
    BEAT_KEY="anomalia@$start"
    BEAT_WHY="$since, ma"
    for text in "${anomalies[@]}"; do
        BEAT_KEY="$BEAT_KEY:${text%%:*}"
        BEAT_WHY="$BEAT_WHY ${text#*:};"
    done
    BEAT_WHY=${BEAT_WHY%;}
}

# beat ROLE: in BEAT_STATE ok o fermo, in BEAT_WHY il perché; torna 1 se il battito non si legge.
beat() {
    local file=$BEATS/$1 at='' period='' age
    BEAT_STATE=fermo
    if ! [ -e "$file" ]; then
        BEAT_WHY="nessun battito in $file"
        return 0
    fi
    if ! [ -f "$file" ] || ! read -r at period <"$file"; then
        say "errore: non leggo il battito $file (deve essere un file 664: role-wait.sh lo scrive così)" >&2
        return 1
    fi
    if ! [[ $at =~ ^[0-9]{1,12}$ && $period =~ ^[1-9][0-9]{0,6}$ ]]; then
        BEAT_WHY="battito illeggibile in $file: '$at $period'"
        return 0
    fi
    age=$((NOW - at))
    if [ "$age" -gt $((2 * period)) ]; then
        BEAT_WHY="ultimo battito $(date -u -d "@$at" +%Y-%m-%dT%H:%M:%SZ), $((age / 60)) minuti fa, più di due periodi di ${period}s"
        return 0
    fi
    BEAT_STATE=ok
    BEAT_WHY="battito di $((age / 60)) minuti fa"
}

# state ROLE: lo stato di ROLE, il riposo prima del battito: in BEAT_STATE attivo (ok), riposo,
# anomalia o fermo, in BEAT_KEY la chiave dello stato, in BEAT_WHY il perché; torna 1 se il
# battito non si legge.
state() {
    # I ruoli spenti per ordine dell'operatore (#748): sessioni chiuse, lock non tenuti, segnali e
    # messaggi senza risposta non sono anomalie; i messaggi si leggono alla ripresa.
    if [ -n "$ROLES_OFF" ]; then
        BEAT_STATE=spento
        BEAT_KEY="spento@$OFF_START"
        BEAT_WHY="spento per ordine dell'operatore dal $(utc "$OFF_START")"
        return 0
    fi
    if rest "$1"; then
        stopped "$1"
        return 0
    fi
    beat "$1" || return 1
    BEAT_KEY=$BEAT_STATE
    stopped "$1"
}

# stopped ROLE: ROLE fermo o in anomalia, fermato dall'operatore con `devloop role stop` (#753):
# il file di root rest/ROLE.stopped, scritto non prima dell'ultimo battito e dell'ultimo riposo
# del ruolo (un ruolo riavviato a mano dopo lo stop ha battuto dopo, e il file è vecchio). Il
# ruolo resta fermo, un'anomalia fuori dalla pausa: cambia solo la causa nell'avviso.
stopped() {
    local mark at who last=0 beat_at='' rest_at
    [ "$BEAT_STATE" = fermo ] || [ "$BEAT_STATE" = anomalia ] || return 0
    mark=$(ops_role_stopped "$1") || return 0
    read -r at who <<<"$mark"
    [ -f "$BEATS/$1" ] && read -r beat_at _ <"$BEATS/$1" 2>/dev/null \
        && [[ $beat_at =~ ^[0-9]{1,12}$ ]] && last=$beat_at
    rest_at=$(ops_rest_start "$1") && [ "$rest_at" -gt "$last" ] && last=$rest_at
    [ "$at" -ge "$last" ] || return 0
    BEAT_STATE=fermo
    BEAT_KEY="fermo@operatore-$at"
    BEAT_WHY="fermato dall'operatore con devloop role stop alle $(utc "$at") ($who), non caduto; lo riavvia l'operatore con devloop role start"
}

# I ruoli accesi (#751), dal flusso degli eventi: senza, un errore dell'installazione.
if ! ENABLED=$(ops_enabled_roles); then
    say "errore: non leggo i ruoli accesi del progetto in $STATE_PATH/$EVENTS_DIR/$EVENTS_ROLES (#751): è un errore dell'installazione, non dei ruoli spenti. Li scrivono devloop run al suo avvio e setup-supervisor.sh o setup-coordinator.sh, che danno a $WATCHDOG_USER la lettura del flusso degli eventi" >&2
    exit 1
fi
# Per il fallimento del watchdog, la cui unità non legge le home.
if ! { printf '%s\n' "$ENABLED" >"$STATE/roles.tmp" && mv -f "$STATE/roles.tmp" "$STATE/roles"; }
then
    say "errore: non salvo i ruoli accesi in $STATE" >&2
    exit 1
fi
SUPERVISOR_ON=0 COORDINATOR_ON=0
case " $ENABLED " in *' supervisor '*) SUPERVISOR_ON=1 ;; esac
case " $ENABLED " in *' coordinator '*) COORDINATOR_ON=1 ;; esac

if [ "$SUPERVISOR_ON" = 1 ]; then
    state supervisor || exit 1
    SUPERVISOR_STATE=$BEAT_STATE SUPERVISOR_KEY=$BEAT_KEY SUPERVISOR_WHY=$BEAT_WHY
else
    SUPERVISOR_STATE=spento SUPERVISOR_KEY=spento
    SUPERVISOR_WHY="l'overlay non ha [roles.supervisor] come tabella"
fi
if [ "$COORDINATOR_ON" = 1 ]; then
    state coordinator || exit 1
    COORDINATOR_STATE=$BEAT_STATE COORDINATOR_KEY=$BEAT_KEY COORDINATOR_WHY=$BEAT_WHY
else
    COORDINATOR_STATE=spento COORDINATOR_KEY=spento
    COORDINATOR_WHY="l'overlay non ha [roles.coordinator]"
fi
rm -f "$STATE/failed"

NEW="supervisor=$SUPERVISOR_KEY coordinator=$COORDINATOR_KEY"
# La pausa dell'operatore (#685) nello stato salvato, per dirla una volta per pausa.
[ -z "$PAUSE" ] || NEW="$NEW pause=$PAUSE"
# E i ruoli spenti (#748), per dirli una volta per stato.
[ -z "$ROLES_OFF" ] || NEW="$NEW roles-off=$OFF_START"
# E la manutenzione dell'host (#705), per dirla una volta al suo inizio e una alla scadenza.
if [ -n "$MAINT" ]; then
    NEW="$NEW maintenance=$MAINT_START"
    [ "$MAINT_EXPIRED" = 0 ] || NEW="$NEW:scaduta"
fi
OLD=$(cat "$STATE/last" 2>/dev/null || printf 'supervisor=ok coordinator=ok')
say "$WHO: supervisore $SUPERVISOR_STATE ($SUPERVISOR_WHY), coordinatore $COORDINATOR_STATE ($COORDINATOR_WHY)"

# bad KEY: lo stato di chiave KEY è da segnalare (fermo, anche dall'operatore, #753, o a riposo
# con un'anomalia).
bad() { [[ $1 == fermo || $1 == fermo@* || $1 == anomalia@* ]]; }
# alarms STATO: la parte da segnalare di uno stato salvato ("supervisor=… coordinator=…"): la
# chiave di ogni ruolo fermo o in anomalia, "ok" per gli altri. Un ruolo che entra in riposo, o
# ne esce, non ripete l'avviso dell'altro.
alarms() {
    local part out='' role key
    for part in $1; do
        role=${part%%=*}
        key=${part#*=}
        # La pausa (#685) non è un allarme.
        case $role in supervisor | coordinator) ;; *) continue ;; esac
        bad "$key" || key=ok
        out="$out $role=$key"
    done
    printf '%s' "${out# }"
}

# describe RUOLO STATO PERCHÉ: il ruolo fermo o in anomalia, per gli avvisi.
describe() {
    if [ "$2" = fermo ]; then
        printf 'il %s è fermo (%s)' "$1" "$3"
    else
        printf 'il %s è %s' "$1" "$3"
    fi
}

sup=0 coo=0
bad "$SUPERVISOR_KEY" && sup=1
bad "$COORDINATOR_KEY" && coo=1
# Il testo dell'avviso all'operatore, con il coordinatore fermo o in anomalia (#744), o con
# l'unico ruolo acceso fermo o in anomalia (#751): nessun ruolo acceso resta operativo. ONLY è
# quel ruolo, con un solo ruolo acceso.
text=''
ONLY=''
case $SUPERVISOR_ON$COORDINATOR_ON in
    10) ONLY=supervisor ;;
    01) ONLY=coordinator ;;
esac
if [ "$SUPERVISOR_ON$COORDINATOR_ON" = 11 ]; then
    case $sup$coo in
        01)
            text="watchdog dei ruoli, $WHO: $(describe coordinatore "$COORDINATOR_STATE" "$COORDINATOR_WHY")."
            ;;
        11)
            if [ "$SUPERVISOR_STATE $COORDINATOR_STATE" = 'fermo fermo' ]; then
                text="watchdog dei ruoli, $WHO: supervisore e coordinatore sono fermi (supervisore: $SUPERVISOR_WHY; coordinatore: $COORDINATOR_WHY)."
            else
                text="watchdog dei ruoli, $WHO: supervisore e coordinatore non sono attivi ($(describe supervisore "$SUPERVISOR_STATE" "$SUPERVISOR_WHY"); $(describe coordinatore "$COORDINATOR_STATE" "$COORDINATOR_WHY"))."
            fi
            ;;
    esac
elif [ "$ONLY" = supervisor ] && [ "$sup" = 1 ]; then
    text="watchdog dei ruoli, $WHO: $(describe supervisore "$SUPERVISOR_STATE" "$SUPERVISOR_WHY"), ed è l'unico ruolo acceso (il coordinatore è spento)."
elif [ "$ONLY" = coordinator ] && [ "$coo" = 1 ]; then
    text="watchdog dei ruoli, $WHO: $(describe coordinatore "$COORDINATOR_STATE" "$COORDINATOR_WHY"), ed è l'unico ruolo acceso (il supervisore è spento)."
fi
NEW_ALARMS=$(alarms "$NEW")
OLD_ALARMS=$(alarms "$OLD")

# operator TESTO: l'avviso all'operatore (#744), una volta per cambio di stato: in to-operator/
# della casella e nel journal (questa riga). devloop notify lo manda l'unità
# devloop-role-watchdog-notify@<progetto>, come root, dal file di operator_file; senza [notify]
# dell'overlay, che il watchdog non legge, l'avviso resta in to-operator/ e nel journal.
operator() {
    send "$COORDINATION_OPERATOR_BOX" "$1" || return 1
    say "avviso all'operatore: $1 (in $COORDINATION_OPERATOR_BOX/ e nel journal; con [notify] dell'overlay anche con devloop notify, dall'unità $WATCHDOG_NOTIFY_UNIT)"
}

# operator_file: l'avviso all'operatore per devloop notify (#744), STATE_DIRECTORY/operator,
# "<da quando> <testo>", riscritto a ogni controllo riuscito finché dura l'avviso (il
# coordinatore acceso fermo o in anomalia, o l'unico ruolo acceso, #751), e tolto quando non c'è
# più. "da quando" resta quello del cambio di stato degli
# allarmi: fa la chiave dell'avviso (roles-stopped:<progetto>:<da quando>), che devloop notify
# ripete a ogni intervallo di [notify]; un cambio di stato è un avviso nuovo, subito.
# Il file è anche il segno che l'avviso è già in to-operator/: senza il file e senza un cambio
# degli allarmi (lo stato salvato da un watchdog di prima di #744, con il coordinatore già fermo,
# o il file tolto a mano) l'avviso non vi è mai arrivato, e operator_file ve lo scrive, una volta.
operator_file() {
    local since='' tmp=$STATE/operator.tmp
    if [ -z "$text" ]; then
        rm -f "$STATE/operator" && return 0
        say "errore: non tolgo $STATE/operator" >&2
        return 1
    fi
    if [ "$NEW_ALARMS" = "$OLD_ALARMS" ] && [ -f "$STATE/operator" ]; then
        read -r since _ <"$STATE/operator" 2>/dev/null
        [[ $since =~ ^[0-9]{1,12}$ ]] || since=''
    fi
    if [ -z "$since" ]; then
        since=$NOW
        if [ "$NEW_ALARMS" = "$OLD_ALARMS" ]; then
            operator "$text" || return 1
        fi
    fi
    if printf '%s %s\n' "$since" "$text" >"$tmp" && mv -f "$tmp" "$STATE/operator"; then
        return 0
    fi
    rm -f "$tmp"
    say "errore: non scrivo l'avviso all'operatore in $STATE/operator" >&2
    return 1
}

if [ "$NEW" = "$OLD" ]; then
    operator_file || exit 1
    say "stato invariato: nessun avviso nuovo"
    exit 0
fi

# L'informazione del riposo (#684): nel journal, non un allarme, una volta per ingresso.
for role in supervisor coordinator; do
    if [ "$role" = supervisor ]; then
        key=$SUPERVISOR_KEY why=$SUPERVISOR_WHY name=supervisore
    else
        key=$COORDINATOR_KEY why=$COORDINATOR_WHY name=coordinatore
    fi
    if [[ $key == riposo@* ]] && [[ " $OLD " != *" $role=$key "* ]]; then
        say "informazione: $WHO: il $name è $why"
    fi
    # Il ruolo spento (#751): un'informazione, una volta finché resta spento.
    if [ "$key" = spento ] && [[ " $OLD " != *" $role=spento "* ]]; then
        say "informazione: $WHO: il $name è spento ($why): il watchdog non lo controlla e non gli scrive finché non torna acceso"
    fi
done
# La pausa dell'operatore (#685): un'informazione, una volta per pausa, con il lavoro in attesa.
if [ -n "$PAUSE" ] && [[ " $OLD " != *" pause=$PAUSE "* ]]; then
    say "informazione: $WHO: in pausa per ordine dell'operatore dal $(utc "$PAUSE"), $(waiting_work); la riprende solo l'operatore (devloop resume)"
fi
# I ruoli spenti (#748): un'informazione, una volta per stato.
if [ -n "$ROLES_OFF" ] && [[ " $OLD " != *" roles-off=$OFF_START "* ]]; then
    closed=${OFF_ROLES//-/nessuna}
    say "informazione: $WHO: ruoli spenti per ordine dell'operatore dal $(utc "$OFF_START") (sessioni chiuse: ${closed// /, }): sessioni chiuse e lock non tenuti non sono anomalie, e i messaggi nelle caselle si leggono alla ripresa; li riaccende solo l'operatore (devloop resume)"
fi
# La manutenzione dell'host (#705): un'informazione, non un allarme, una volta per manutenzione;
# alla scadenza, se nessuno l'ha chiusa, un allarme all'operatore, una volta. devloop notify lo
# manda il timer devloop-maintenance@<progetto>.timer (ops/host/devloop-maintenance@.timer, con
# `maintenance expired` di ops/host/devloop-command), come root, ogni 5 minuti e dopo un riavvio:
# il watchdog non ha chiavi né sudo.
if [ -n "$MAINT" ]; then
    if [[ " $OLD " != *" maintenance=$MAINT_START "* && " $OLD " != *" maintenance=$MAINT_START:"* ]]
    then
        say "informazione: $WHO: in manutenzione $(ops_maintenance_text "$MAINT"); devloop run non fa tick e devloop pin si rifiuta finché non la si chiude (devloop maintenance end)"
    fi
    if [ "$MAINT_EXPIRED" = 1 ] && [[ " $OLD " != *" maintenance=$MAINT_START:scaduta "* ]]; then
        say "allarme all'operatore: $WHO: la manutenzione dell'host $(ops_maintenance_text "$MAINT") è scaduta senza essere chiusa: devloop run e devloop pin restano fermi finché non la si chiude (devloop maintenance end); l'avviso parte con devloop notify dal timer $MAINTENANCE_UNIT.timer"
    fi
fi

if [ "$NEW_ALARMS" != "$OLD_ALARMS" ] && [ "$SUPERVISOR_ON$COORDINATOR_ON" != 11 ]; then
    # Un solo ruolo acceso, o nessuno (#751): l'avviso all'operatore, e il messaggio nella sola
    # casella del ruolo acceso, per quando riparte.
    if [ -n "$text" ]; then
        operator "$text" || exit 1
        send "to-$ONLY" "$text Vedere il runbook, \"Stopped roles\"." || exit 1
    else
        say "$WHO: nessun ruolo acceso è fermo o in anomalia"
    fi
elif [ "$NEW_ALARMS" != "$OLD_ALARMS" ]; then
    case $sup$coo in
        10)
            send to-coordinator "watchdog dei ruoli, $WHO: $(describe supervisore "$SUPERVISOR_STATE" "$SUPERVISOR_WHY"). Vedere il runbook, \"Stopped roles\"." \
                || exit 1
            ;;
        01)
            send to-supervisor "$text Vedere il runbook, \"Stopped roles\"." || exit 1
            operator "$text" || exit 1
            ;;
        11)
            operator "$text" || exit 1
            send to-coordinator "$text" && send to-supervisor "$text" || exit 1
            ;;
        *)
            say "$WHO: supervisore e coordinatore di nuovo attivi"
            ;;
    esac
fi
operator_file || exit 1
printf '%s\n' "$NEW" >"$STATE/last.tmp" && mv -f "$STATE/last.tmp" "$STATE/last" \
    || { say "errore: non salvo lo stato in $STATE" >&2; exit 1; }
exit 0
