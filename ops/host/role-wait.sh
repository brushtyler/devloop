#!/usr/bin/env bash
# Il risveglio dei ruoli di devloop (#602; ADR 0002, seconda precisazione del 2026-11-23, punto
# 6), generalizzazione della sveglia del coordinatore (#543): aspetta, come utente del
# supervisore, finché succede qualcosa che lo riguarda, lo stampa ed esce. La sessione del
# supervisore la avvia come comando in background, legge le righe quando esce, agisce e la
# riavvia (docs/devloop/roles/supervisor.md). Serve il solo supervisore (#991): il coordinatore è
# ritirato (ADR 0013, passo 5), e con lui la sua casella, il suo filtro degli eventi, il tail di
# run.log e l'avviso del flusso fermo della sua sveglia.
#
#   role-wait.sh --role supervisor [--period SECONDI] [--params FILE] [--rest]
#
# A ogni avvio scrive il battito del ruolo, COORDINATION_DIR/heartbeat/<ruolo>: l'ora (secondi
# dall'epoca) e il periodo, "<ora> <periodo>", 664 del gruppo dei ruoli. Il watchdog dei ruoli
# (role-watchdog.sh, il timer devloop-role-watchdog@<progetto>) lo legge: un battito più vecchio
# di due periodi è un ruolo fermo. Un battito che non si scrive è un avviso su stderr, non ferma
# il risveglio. Poi toglie lo stato di riposo del ruolo, se c'è (#684): il ruolo riprende i
# battiti.
#
# Registra anche le sveglie consegnate (#1003): a ogni uscita con 0, cioè con le righe che il
# ruolo deve leggere, scrive COORDINATION_DIR/heartbeat/<ruolo>.delivered,
# "<ora>[ cursore=<id>:<numero>] avvio=<avvio>" (il cursore del flusso dopo l'ultimo evento letto,
# #1217, se c'è; l'avvio di start-role.sh, #1171; "-" se non è noto), 664; a ogni
# avvio, con o senza --rest e prima del battito, lo toglie: il ruolo ha risposto rilanciando la
# sveglia. Il watchdog dei ruoli segnala una sveglia consegnata senza risposta da più di 900
# secondi, qualunque sia il periodo: la sessione si è fermata dopo averla ricevuta (per esempio su
# una domanda interattiva della CLI) e non la rilancia più. Un'uscita con un errore, o per un
# segnale (la sessione chiusa), non è una sveglia consegnata.
#
# Con --rest (#684; ADR 0002, precisazione del 2026-11-26) il ruolo entra in riposo, quando a fine
# turno non ha niente da fare: scrive lo stato di riposo COORDINATION_DIR/rest/<ruolo>, "<inizio>
# riposo", 664, e non scrive battiti. Se la sua casella ha già un messaggio, o il flusso un evento
# per lui dopo il suo cursore, non entra in riposo: toglie lo stato, scrive il battito e stampa le
# righe, come un risveglio qualunque. Altrimenti tiene con flock il lock
# COORDINATION_DIR/rest/<ruolo>.lock, che prova al watchdog che la sessione del ruolo è viva, e
# aspetta solo il segnale della sentinella dei ruoli a riposo (role-sentinel.sh),
# COORDINATION_DIR/rest/<ruolo>.wake, scritto dopo l'inizio del riposo: non legge GitHub, il
# flusso o la casella, e non fa niente che possa bloccarsi. Esce con 0 e la riga "sentinella:
# <motivo>" (casella, evento, servizio, lavoro trattenuto da devloop run, controllo
# giornaliero), lasciando lo stato: il ruolo lo toglie rilanciando role-wait.sh senza --rest,
# entro REST_WAKE_TIMEOUT secondi. Al più REST_MAX_WAIT secondi (25 ore) senza segnale, cioè con il
# controllo giornaliero della sentinella mancato, esce con "riposo:". Esce con "riposo:" anche se
# lo stato è stato tolto da altri, e con 1 se il lock è già tenuto (un'altra attesa a riposo del
# ruolo).
#
# La pausa dell'operatore (#685) è lo stesso stato con il motivo "pausa": la apre e la chiude solo
# l'operatore, con `devloop --project <progetto> pause` e `resume` (ops/host/devloop-command), che
# scrive e toglie, come root, COORDINATION_DIR/rest/pause e ferma e riavvia il servizio. Mentre la
# pausa c'è (ops_pause_start di lib.sh: conta solo il file di root), questo comando, con o senza
# --rest, scrive il battito, toglie lo stato di prima e, se la casella è vuota, aspetta in pausa:
# lo stato "<inizio> pausa", lo stesso lock, solo il segnale della sentinella (che in pausa sveglia
# solo per un messaggio nella casella o un suo allarme) e la fine della pausa. Una sveglia normale
# già in attesa entra in pausa da sé quando la pausa comincia, e così un riposo: il suo stato
# diventa "<inizio nuovo> pausa", e un segnale della sentinella scritto prima (un evento del
# riposo) non lo sveglia più. In pausa il limite di REST_MAX_WAIT non vale: l'attesa dura quanto
# la pausa. Al segnale toglie lo stato e scrive
# il battito prima di uscire con "sentinella: <motivo>": in pausa il ruolo non ha eventi da leggere
# con il suo cursore. Alla fine della pausa toglie lo stato, scrive il battito ed esce con
# "ripresa:", anche da un riposo durante il quale la pausa è cominciata. Un ruolo non apre né
# chiude la pausa: non scrive rest/pause, e il file di root non lo può togliere né rinominare, e
# così rest/ (lo sticky bit di rest/ e di COORDINATION_DIR).
#
# La manutenzione dell'host (#705) è lo stesso stato con il motivo "manutenzione": la apre e la
# chiude chi fa un passo sull'host, con `devloop --project <progetto> maintenance start
# "<sezioni>"` e `maintenance end` (ops/host/devloop-command), che crea e toglie, come root,
# COORDINATION_DIR/rest/maintenance (ops_maintenance di lib.sh: conta solo il file di root) e
# ferma e riavvia il servizio. Ogni cambio arriva al ruolo una volta (scelta M1), con o senza
# --rest e da qualunque attesa (normale, a riposo, in pausa): l'inizio, con "manutenzione:
# iniziata" (cominciata durante questa sveglia) o "manutenzione: in corso" (c'era già al suo
# avvio: anche un ruolo appena ripartito la sa prima di qualunque azione); la scadenza fissata
# dopo lo stop del servizio, con "manutenzione: scadenza fissata" (per il ruolo che ha avuto
# l'inizio mentre il servizio si fermava, "scadenza non ancora fissata"); la scadenza, con
# "manutenzione: scaduta"; la fine, con "manutenzione: finita". L'ultimo cambio avuto è nel suo
# stato (maintenance). Rilanciata durante la manutenzione, la sveglia aspetta in manutenzione: lo
# stato "<inizio> manutenzione" e il lock, che `maintenance start` e il watchdog leggono come la
# conferma del ruolo, senza battiti; sveglia solo per un messaggio nella casella, letta ogni
# secondo, o per un cambio: non per il servizio fermo o gli eventi del flusso.
#
# Si sveglia, ed esce con 0, su:
# - un messaggio nella casella del supervisore (to-supervisor/ di COORDINATION_DIR), letta ogni
#   secondo: lo segnala senza consumarlo; il supervisore lo legge, poi lo sposta in done/ o lo
#   rimuove;
# - un evento del flusso degli eventi del progetto (#683): la directory events/ dello state_dir,
#   che devloop run scrive a ogni lettura di GitHub, con le righe di devloop watch, e che il
#   supervisore legge come sé stesso, con l'ACL di sola lettura di setup-supervisor.sh, ogni
#   STREAM_POLL secondi. Il cursore, il numero dell'ultimo evento letto, è nello stato del
#   supervisore, uno per progetto: un progetto non consuma gli eventi di un altro progetto dello
#   stesso utente. Il supervisore si sveglia su ogni evento, tranne la routine (#682), che devloop
#   run riconosce per l'autore che verifica, mai per il testo: l'archivio del riepilogo
#   giornaliero ("report by", il record report di devloop report scritto dall'identità del
#   dispatcher; l'aggiornamento del corpo dell'issue del riepilogo non è un evento) e i suoi
#   commenti ("supervisor comment"), riconosciuti solo con la sua app, cioè con [roles.supervisor]
#   come tabella; senza, il supervisore firma con l'app del suo agent e i suoi commenti restano
#   "comment", che svegliano come prima;
# - il flusso che non si può seguire senza salti: sostituito (un'altra identità, il file id), o
#   con eventi dopo il cursore non più conservati (la rotazione a 10 MiB ne tiene due segmenti).
#   La riga lo dice e la sveglia riprende dal primo evento ancora conservato: nessun evento si
#   perde in silenzio. Senza cursore (il primo avvio per il progetto) la sveglia crea la base
#   alla fine del flusso e lo dice in una riga, senza svegliarsi;
# - il servizio non attivo (systemctl is-active), una volta per ogni cambio di stato;
# - la fine del periodo (--period; per default ROLE_WAIT_PERIOD, un'ora), senza eventi: il
#   controllo periodico.
#
# Ogni riga dice perché si è svegliata: "casella:", "evento:", "flusso:", "servizio:",
# "periodo:"; con --rest "sentinella:" o "riposo:"; in pausa "sentinella:" o "ripresa:"; con la
# manutenzione dell'host "manutenzione:". Esce con 2 su un'opzione sbagliata, anche su --role
# coordinator. Non esegue nulla come utente devloop, e non scrive nulla fuori dal battito, dal
# riposo del supervisore (lo stato e il lock) e dal suo stato, in
# ~/.local/state/devloop-supervisor-wait/<progetto>/ del suo utente (_default senza PROJECT): il
# cursore del flusso, l'ultimo stato del servizio e l'ultimo cambio della manutenzione. Va
# eseguito come l'utente del supervisore, dalla copia di root che setup-supervisor.sh
# (SUPERVISOR_OPS_DIR) installa, con i suoi parametri.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"
set +e  # un comando che fallisce si gestisce qui, non interrompe la sveglia

# Ogni quanti secondi si leggono la casella (POLL), il flusso (STREAM_POLL), il servizio
# (LOCAL_POLL) e lo stato della sessione tmux (SESSION_POLL).
POLL=1
STREAM_POLL=5
LOCAL_POLL=60
SESSION_POLL=2
# Tempi della consegna tmux (#1121): pausa tra testo letterale e Invio oltre la finestra di
# paste-burst di Codex, finestra massima di conferma del turno (limitata da DELIVERY_TIMEOUT),
# intervallo di poll, numero massimo di retry sicuri di Invio su bozza e poll tra retry.
DELIVER_ENTER_DELAY=0.8
DELIVER_CONFIRM_TIMEOUT=10
DELIVER_CONFIRM_POLL=0.2
DELIVER_ENTER_RETRIES=2
DELIVER_RETRY_POLLS=5
# Il riposo più lungo senza segnale della sentinella (#684): un giorno e un'ora, oltre il
# controllo giornaliero.
REST_MAX_WAIT=90000

usage() {
    say "Uso: bash $0 --role supervisor [--params FILE] [--period SECONDI] [--rest] [--deliver stdout|tmux] [--coalesce SECONDI] [--delivery-timeout SECONDI] [--start-id ID]"
    say
    say '  --role RUOLO      il ruolo che aspetta: supervisor, il solo servito (#991)'
    say '  --period SECONDI  il controllo periodico (default: ROLE_WAIT_PERIOD, 3600)'
    say '  --params FILE     i parametri (default: params.env accanto a questa copia)'
    say "  --rest            entra in riposo e aspetta solo il segnale della sentinella (#684)"
    say '  --deliver MODO    stdout (default) o tmux: stacca la sveglia e consegna alla sessione tmux del progetto (#1101)'
    say '  --coalesce SEC    finestra di accorpamento degli eventi ravvicinati (default: 3 con --deliver tmux, 0 con stdout)'
    say '  --delivery-timeout SEC  attesa massima se la sessione tmux è occupata (default: 120)'
    say "  --start-id ID     identificativo univoco dell'avvio passato da start-role.sh (#1121)"
}

ROLE=''
PERIOD=''
REST=0
DELIVER=stdout
COALESCE=''
DELIVERY_TIMEOUT=120
EXPLICIT_START_ID=''
START_ID_GIVEN=0
DETACHED_READY=''
TARGET_SESSION_ID=''
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --rest) REST=1; shift ;;
        --role)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            ROLE=$2
            shift 2
            ;;
        --period)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            PERIOD=$2
            shift 2
            ;;
        --params)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            PARAMS_FILE=$2
            shift 2
            ;;
        --deliver)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            DELIVER=$2
            shift 2
            ;;
        --coalesce)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            COALESCE=$2
            shift 2
            ;;
        --delivery-timeout)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            DELIVERY_TIMEOUT=$2
            shift 2
            ;;
        --start-id)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            EXPLICIT_START_ID=$2
            START_ID_GIVEN=1
            shift 2
            ;;
        --detached-child)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            DETACHED_READY=$2
            shift 2
            ;;
        --session-id)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            TARGET_SESSION_ID=$2
            shift 2
            ;;
        *) printf '%s: opzione sconosciuta: %s (vedi --help)\n' "$(basename "$0")" "$1" >&2; exit 2 ;;
    esac
done

# Il solo supervisore (#991): il coordinatore è ritirato (ADR 0013, passo 5).
case $ROLE in
    supervisor) INBOX=to-supervisor ROLE_NAME=supervisore ;;
    *) printf '%s: --role vuole supervisor (il coordinatore è ritirato, ADR 0013)\n' "$(basename "$0")" >&2; exit 2 ;;
esac
case $DELIVER in
    stdout | tmux) ;;
    *) printf '%s: --deliver vuole stdout o tmux: %s\n' "$(basename "$0")" "$DELIVER" >&2; exit 2 ;;
esac
if [ "$START_ID_GIVEN" = 1 ]; then
    [[ $EXPLICIT_START_ID =~ ^[A-Za-z0-9._-]+$ ]] && [ "$EXPLICIT_START_ID" != - ] \
        || { say "--start-id non valido: '$EXPLICIT_START_ID'" >&2; exit 2; }
fi
if [ -z "$COALESCE" ]; then
    if [ "$DELIVER" = tmux ]; then COALESCE=3; else COALESCE=0; fi
fi
[[ $COALESCE =~ ^[0-9]{1,2}$ ]] && [ "$COALESCE" -le 60 ] \
    || { say "--coalesce vuole un numero intero tra 0 e 60: '$COALESCE'" >&2; exit 2; }
[[ $DELIVERY_TIMEOUT =~ ^[1-9][0-9]{0,3}$ ]] && [ "$DELIVERY_TIMEOUT" -le 3600 ] \
    || { say "--delivery-timeout vuole un numero intero tra 1 e 3600: '$DELIVERY_TIMEOUT'" >&2; exit 2; }

DETACHED=0
READY_SENT=0
WAITED=0
[ -z "$DETACHED_READY" ] || DETACHED=1
if [ "$DETACHED" = 1 ]; then
    trap '' HUP
fi

ops_load_params
ROLE_USER=$SUPERVISOR_USER
: "${PERIOD:=$ROLE_WAIT_PERIOD}"
[[ $PERIOD =~ ^[1-9][0-9]{0,6}$ ]] || { say "--period vuole un numero di secondi: '$PERIOD'" >&2; exit 2; }
[ "$(id -un)" = "$ROLE_USER" ] || die "va eseguito come $ROLE_USER, il $ROLE_NAME"
TARGET_SESSION=$(ops_role_session "$ROLE")
cd / || exit 1

# Il battito (#602): prima di tutto, così anche un risveglio che poi si ferma su un errore dice
# che il ruolo è vivo. Atomico, da un file temporaneo che comincia con "." (il watchdog lo salta).
HEARTBEAT=$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$ROLE
WAIT_LOCK=$HEARTBEAT.lock
WAIT_STATE=$HEARTBEAT.wait
DELIVERED=$HEARTBEAT.delivered
DELIVERY_OK=$HEARTBEAT.delivery-ok
DELIVERY_FAILED=$HEARTBEAT.delivery-failed
BEAT_SESSION=$HEARTBEAT.session
WAIT_LOCK_FD=''

write_heartbeat_file() {
    local dest=$1 body=$2 tmp
    tmp=$(mktemp "$COORDINATION_DIR/$COORDINATION_HEARTBEAT/.tmp-XXXXXX" 2>/dev/null) || return 1
    if printf '%s\n' "$body" >"$tmp" && chmod 664 "$tmp" && mv -f "$tmp" "$dest"; then
        return 0
    fi
    rm -f "$tmp"
    return 1
}

ROLE_START_ID=-
PANE_SESSION=''

# pid_descends_from PID ANCESTOR: vero (0) se PID discende da ANCESTOR nella tabella /proc.
pid_descends_from() {
    local cur=$1 ancestor=$2 stat_line='' rest='' ppid='' depth=0
    [[ $ancestor =~ ^[1-9][0-9]*$ ]] || return 1
    while [[ $cur =~ ^[1-9][0-9]*$ ]] && [ "$depth" -lt 64 ]; do
        [ "$cur" = "$ancestor" ] && return 0
        [ "$cur" -le 1 ] && return 1
        [ -r "/proc/$cur/stat" ] || return 1
        stat_line=$(cat "/proc/$cur/stat" 2>/dev/null) || return 1
        rest=${stat_line##*) }
        read -r _ ppid _ <<<"$rest"
        [ "$ppid" != "$cur" ] || return 1
        cur=$ppid
        depth=$((depth + 1))
    done
    return 1
}

# resolve_role_identity: risolve l'identificativo dell'avvio (#1098, #1121) e l'eventuale sessione
# tmux del pannello corrente senza mai permettere a un helper esterno/residuo di appropriarsi
# dell'identità della nuova sessione:
# 1. --start-id esplicito (passato da start-role.sh nel comando di risveglio della sessione);
# 2. DEVLOOP_ROLE_START_ID nell'ambiente ereditato dal processo;
# 3. solo se il processo è provato dentro =$TARGET_SESSION (via TMUX_PANE o discendenza da
#    #{pane_pid}), DEVLOOP_ROLE_START_ID dall'ambiente tmux della sessione; altrimenti '-'.
resolve_role_identity() {
    local in_target=0 pane_pid='' env_line='' val=''
    PANE_SESSION=''
    if [ -n "${TMUX_PANE:-}" ] && command -v tmux >/dev/null 2>&1; then
        PANE_SESSION=$(tmux display-message -p -t "$TMUX_PANE" '#{session_name}' 2>/dev/null) || PANE_SESSION=''
    fi
    if [ -n "$EXPLICIT_START_ID" ]; then
        ROLE_START_ID=$EXPLICIT_START_ID
        return 0
    fi
    if [ -n "${DEVLOOP_ROLE_START_ID:-}" ]; then
        if [[ $DEVLOOP_ROLE_START_ID =~ ^[A-Za-z0-9._-]+$ ]] && [ "$DEVLOOP_ROLE_START_ID" != - ]; then
            ROLE_START_ID=$DEVLOOP_ROLE_START_ID
        else
            ROLE_START_ID=-
        fi
        return 0
    fi
    if [ "$DETACHED" = 0 ] && command -v tmux >/dev/null 2>&1; then
        if [ -n "${TMUX_PANE:-}" ]; then
            [ "$PANE_SESSION" = "$TARGET_SESSION" ] && in_target=1
        else
            pane_pid=$(tmux display-message -p -t "=$TARGET_SESSION:" '#{pane_pid}' 2>/dev/null) || pane_pid=''
            if [ -n "$pane_pid" ] && pid_descends_from "$$" "$pane_pid"; then
                in_target=1
            fi
        fi
        if [ "$in_target" = 1 ]; then
            env_line=$(tmux show-environment -t "=$TARGET_SESSION" DEVLOOP_ROLE_START_ID 2>/dev/null) || env_line=''
            if [[ $env_line == DEVLOOP_ROLE_START_ID=* ]]; then
                val=${env_line#DEVLOOP_ROLE_START_ID=}
                if [[ $val =~ ^[A-Za-z0-9._-]+$ ]] && [ "$val" != - ]; then
                    ROLE_START_ID=$val
                fi
            fi
        fi
    fi
}

record_beat_session() {
    local now=$1 sess=${DEVLOOP_ROLE_SESSION:-$TARGET_SESSION} start_id=${ROLE_START_ID:--}
    [[ $sess =~ ^[A-Za-z0-9._-]+$ ]] || sess=$TARGET_SESSION
    [[ $start_id =~ ^[A-Za-z0-9._-]+$ ]] || start_id=-
    write_heartbeat_file "$BEAT_SESSION" "$now $sess $start_id" 2>/dev/null || true
}

resolve_role_identity

beat() {
    local now
    now=$(date +%s)
    write_heartbeat_file "$HEARTBEAT" "$now $PERIOD" || return 1
    record_beat_session "$now"
}
beat_or_warn() {
    beat || printf 'role-wait: non scrivo il battito %s: il watchdog dei ruoli vedrà il %s fermo (setup-supervisor.sh)\n' \
        "$HEARTBEAT" "$ROLE_NAME" >&2
}
# Il riposo del ruolo (#684): lo stato, il lock e il segnale della sentinella.
REST_DIR=$COORDINATION_DIR/$COORDINATION_REST
REST_STATE=$REST_DIR/$ROLE
# Lo stato di riposo tolto: il ruolo riprende i battiti. Uno stato che non si toglie è un avviso:
# il watchdog vedrebbe il ruolo a riposo, e la sentinella lo sveglierebbe ancora.
end_rest() {
    [ -e "$REST_STATE" ] || return 0
    rm -f "$REST_STATE" 2>/dev/null \
        || printf 'role-wait: non tolgo lo stato di riposo %s (setup-supervisor.sh)\n' \
            "$REST_STATE" >&2
}
# Lo stato dell'attesa normale (#1101): scritto quando role-wait entra in attesa tenendo il lock
# esclusivo WAIT_LOCK, tolto all'uscita con consegna riuscita (woke) o alla chiusura intenzionale.
# Se il processo muore all'improvviso, WAIT_STATE resta senza lock: il watchdog lo segnala subito.
set_wait_state() {
    local mode=wait
    [ "$DELIVER" != tmux ] || mode=tmux
    write_heartbeat_file "$WAIT_STATE" "$(date +%s) $mode" 2>/dev/null || true
}
clear_wait_state() {
    [ -e "$WAIT_STATE" ] || return 0
    rm -f "$WAIT_STATE" 2>/dev/null || true
}
acquire_wait_lock() {
    local hb_dir=$COORDINATION_DIR/$COORDINATION_HEARTBEAT
    if [ ! -d "$hb_dir" ] || [ ! -w "$hb_dir" ]; then
        [ "$DELIVER" = tmux ] && fail_wait "non scrivo in $hb_dir: setup-$ROLE.sh"
        return 0
    fi
    if [ -z "$WAIT_LOCK_FD" ]; then
        # Fra graffe: la redirezione di stderr vale solo per l'apertura, non per il resto dello script.
        { exec {WAIT_LOCK_FD}>>"$WAIT_LOCK"; } 2>/dev/null \
            || { [ "$DELIVER" = tmux ] && fail_wait "non apro il lock $WAIT_LOCK"; return 0; }
        chmod 664 "$WAIT_LOCK" 2>/dev/null || true
        if ! flock -n "$WAIT_LOCK_FD"; then
            exec {WAIT_LOCK_FD}>&-
            WAIT_LOCK_FD=''
            [ "$DELIVER" = tmux ] && fail_wait "il lock $WAIT_LOCK è già tenuto: un'altra attesa del $ROLE_NAME è in corso"
            return 0
        fi
    fi
    set_wait_state
}
release_wait_lock() {
    clear_wait_state
    if [ -n "$WAIT_LOCK_FD" ]; then
        exec {WAIT_LOCK_FD}>&-
        WAIT_LOCK_FD=''
    fi
}
# Le sveglie consegnate (#1003) e gli esiti della consegna (#1101).
answered() {
    if [ -e "$DELIVERED" ]; then
        rm -f "$DELIVERED" 2>/dev/null \
            || printf 'role-wait: non tolgo la sveglia consegnata %s: il watchdog dei ruoli vedrà il %s senza risposta (setup-supervisor.sh)\n' \
                "$DELIVERED" "$ROLE_NAME" >&2
    fi
    [ ! -e "$DELIVERY_FAILED" ] || rm -f "$DELIVERY_FAILED" 2>/dev/null || true
}
# delivery_start: il campo dell'avvio delle consegne (#1171), "avvio=<avvio>", con l'avvio di
# resolve_role_identity ("-" se non è noto): il watchdog non attribuisce alla sessione nuova la
# consegna della sessione di prima (ops_delivery_current di lib.sh).
delivery_start() {
    local start_id=${ROLE_START_ID:--}
    [[ $start_id =~ ^[A-Za-z0-9._-]+$ ]] || start_id=-
    printf 'avvio=%s' "$start_id"
}
# delivery_cursor: il campo del cursore del flusso alla consegna (#1217), "cursore=<id>:<numero> ",
# dal cursore salvato prima delle righe: la sentinella conta come nuovi solo gli eventi dopo
# l'ultimo letto dalla sveglia, anche nello stesso secondo della consegna. Nulla senza cursore.
delivery_cursor() {
    local id='' seq=''
    read -r id seq _ <"$CURSOR" 2>/dev/null || return 0
    [[ $id =~ ^[0-9a-f]{1,64}$ && $seq =~ ^[0-9]{1,18}$ ]] || return 0
    printf 'cursore=%s:%s ' "$id" "$seq"
}
delivered() {
    write_heartbeat_file "$DELIVERED" "$(date +%s) $(delivery_cursor)$(delivery_start)" && return 0
    printf 'role-wait: non registro la sveglia consegnata %s: il watchdog dei ruoli non vedrà un %s che non risponde (setup-supervisor.sh)\n' \
        "$DELIVERED" "$ROLE_NAME" >&2
}
delivery_probe_tag() {
    local payload=$1 f='' name=''
    if [[ $payload =~ ([0-9]{8}T[0-9]{6}Z-startup-probe-[A-Za-z0-9_-]+\.txt) ]]; then
        printf 'probe=%s\n' "${BASH_REMATCH[1]}"
        return 0
    fi
    case $payload in
        *'casella: '*)
            for f in "$BOX"/*-startup-probe-*.txt; do
                [ -f "$f" ] || continue
                name=$(basename "$f")
                if [[ $name =~ ^[0-9]{8}T[0-9]{6}Z-startup-probe-[A-Za-z0-9_-]+\.txt$ ]]; then
                    printf 'probe=%s\n' "$name"
                    return 0
                fi
            done
            ;;
    esac
    return 1
}
record_delivery_ok() {
    local mode=${1:-tmux} payload=${2:-} tag='' body
    body="$(date +%s) $mode"
    if tag=$(delivery_probe_tag "$payload"); then
        body="$body $tag"
    fi
    write_heartbeat_file "$DELIVERY_OK" "$body" 2>/dev/null || true
}
record_delivery_failed() {
    local why=$1
    write_heartbeat_file "$DELIVERY_FAILED" "$(date +%s) $why $(delivery_start)" 2>/dev/null || true
}
signal_ready() {
    [ "$DETACHED" = 1 ] && [ "$READY_SENT" = 0 ] || return 0
    READY_SENT=1
    printf '%s\n' "$1" >"$DETACHED_READY.tmp" && mv -f "$DETACHED_READY.tmp" "$DETACHED_READY"
}
fail_wait() {
    if [ "$DETACHED" = 1 ] && [ "$READY_SENT" = 0 ]; then
        signal_ready "err $1"
        exit 1
    fi
    die "$1"
}
# L'uscita con 0 dopo le righe per il ruolo: la sveglia consegnata. Solo qui, non in una trap
# EXIT: un'uscita per un segnale (la sessione chiusa, SIGHUP; l'attesa fermata, SIGTERM) può
# arrivarci con $? a 0, senza righe stampate.
woke() {
    delivered
    clear_wait_state
    exit 0
}

if [ "$DELIVER" = stdout ]; then
    answered
    if [ "$REST" = 0 ]; then
        beat_or_warn
        end_rest
    fi
fi

BOX=$COORDINATION_DIR/$INBOX
[ -d "$BOX" ] && [ -r "$BOX" ] && [ -x "$BOX" ] \
    || fail_wait "non leggo la casella $BOX: setup-$ROLE.sh, poi una sessione nuova del $ROLE_NAME (il gruppo $COORDINATION_GROUP)"
# Il flusso degli eventi del progetto (#683), che devloop run scrive e il ruolo legge.
STREAM=$STATE_PATH/$EVENTS_DIR
# Lo stato per progetto: OPS_INSTANCE, il progetto o _default senza PROJECT, così il ruolo di più
# progetti (o un progetto "default") non mescola il suo stato, né il cursore del flusso, fra
# installazioni.
MINE=${HOME:?}/.local/state/devloop-$ROLE-wait/$OPS_INSTANCE
mkdir -p -m 700 "$MINE" || fail_wait "non creo $MINE"
SERVICE_SEEN=$MINE/service
CURSOR=$MINE/events.cursor
WAIT_META=$MINE/wait.meta
LAST_WAKE=$MINE/last-wake.txt
WAIT_LOG=$MINE/wait.log

# Identità della sessione tmux del solo progetto (#1101): "<session_id> <session_created>", solo
# se la sessione è aperta e il pannello non è morto.
session_identity() {
    local info dead='' sid='' created=''
    info=$(tmux display-message -p -t "=$TARGET_SESSION:" '#{pane_dead} #{session_id} #{session_created}' 2>/dev/null) || return 1
    read -r dead sid created <<<"$info"
    [ "$dead" = 0 ] && [ -n "$sid" ] && [ -n "$created" ] || return 1
    printf '%s %s\n' "$sid" "$created"
}

# cleanup_stale_waiter: se un'attesa staccata precedente apparteneva a una sessione tmux ormai
# sostituita (stesso progetto, identità tmux diversa), la termina prima di verificare i lock.
cleanup_stale_waiter() {
    local old_pid='' old_sid='' old_created='' owner='' i
    [ -f "$WAIT_META" ] || return 0
    read -r old_pid old_sid old_created <"$WAIT_META" 2>/dev/null || return 0
    [[ $old_pid =~ ^[1-9][0-9]*$ ]] || return 0
    [ "$old_sid $old_created" != "$TARGET_SESSION_ID" ] || return 0
    kill -0 "$old_pid" 2>/dev/null || return 0
    owner=$(stat -c %u "/proc/$old_pid" 2>/dev/null || true)
    [ "$owner" = "$(id -u)" ] || return 0
    if [ -r "/proc/$old_pid/cmdline" ] \
        && tr '\0' ' ' <"/proc/$old_pid/cmdline" 2>/dev/null | grep -qF 'role-wait.sh'; then
        kill -TERM "$old_pid" 2>/dev/null || true
        for i in 1 2 3 4 5 6 7 8 9 10; do
            ops_lock_held "$WAIT_LOCK" || ops_lock_held "$REST_STATE.lock" || break
            sleep 0.2
        done
    fi
}

if [ "$DELIVER" = tmux ] && [ "$DETACHED" = 0 ]; then
    if [ -n "${DEVLOOP_ROLE_SESSION:-}" ] && [ "$DEVLOOP_ROLE_SESSION" != "$TARGET_SESSION" ]; then
        die "isolamento fra progetti: DEVLOOP_ROLE_SESSION è '$DEVLOOP_ROLE_SESSION', ma questo progetto usa '$TARGET_SESSION'"
    fi
    if [ -n "$PANE_SESSION" ] && [ "$PANE_SESSION" != "$TARGET_SESSION" ]; then
        die "isolamento fra progetti: la sessione tmux corrente è '$PANE_SESSION', ma questo progetto usa '$TARGET_SESSION'"
    fi
    command -v tmux >/dev/null 2>&1 || die 'manca tmux: --deliver tmux richiede tmux'
    TARGET_SESSION_ID=$(session_identity) \
        || die "la sessione tmux $TARGET_SESSION non è aperta (o non raggiungibile dalla sandbox): non armo l'attesa"
    cleanup_stale_waiter
    if ops_lock_held "$WAIT_LOCK" || ops_lock_held "$REST_STATE.lock"; then
        die "un'altra attesa del $ROLE_NAME è già attiva per $TARGET_SESSION"
    fi
    answered
    if [ "$REST" = 0 ]; then
        beat_or_warn
        end_rest
    fi
fi

# Una riga del flusso che sveglia il ruolo: ops_role_event di lib.sh, lo stesso filtro della
# sentinella dei ruoli a riposo (#684).
role_event() {
    ops_role_event "$ROLE" "$1"
}

# Il contenuto atomico di FILE: TESTO.
save() {
    local file=$1 text=$2
    printf '%s' "$text" >"$file.tmp" && mv -f "$file.tmp" "$file"
}

# Gli eventi del flusso dopo il cursore (#683), una riga ciascuno: "E HH:MM <riga>". Prima delle
# righe, il cursore salvato, atomico, dopo l'ultimo evento letto (anche quelli che non svegliano
# il ruolo: il filtro è qui, non nel flusso). "N <testo>" è la base del primo avvio, che non
# sveglia; "W <testo>" un salto del flusso (sostituito, o eventi non più conservati), che
# sveglia. Il cursore è "<id> <numero> <inode> <posizione>": l'identità del flusso, l'ultimo
# evento letto, e dove riprendere nel segmento corrente se non è ruotato. Si leggono solo le
# righe intere (con il ritorno a capo): una riga che devloop sta scrivendo si legge al giro dopo.
# I due segmenti si leggono insieme e si controllano (gli inode dei loro nomi, i numeri senza
# salti): una rotazione che attraversa la lettura la fa ritentare, e il cursore non avanza mai
# oltre eventi ancora conservati che non ha letto (#689).
# Esce con 2 se il flusso non si legge (manca, o manca l'ACL).
read_stream() {
    python3 -I -B - "$STREAM" "$CURSOR" <<'EOF'
import contextlib, os, re, sys
directory, cursor_path = sys.argv[1], sys.argv[2]
LINE = re.compile(rb'(\d+) \d{4}-\d\d-\d\dT(\d\d:\d\d):\d\dZ (.*)')
# Le letture dei due segmenti tentate in un giro, se una rotazione le attraversa.
ATTEMPTS = 5

def opened(name):
    """Il segmento NAME aperto in lettura, o None se manca."""
    try:
        return open(os.path.join(directory, name), 'rb')
    except FileNotFoundError:
        return None

def segment(fh, start=0):
    """(inode, posizione dopo l'ultima riga intera, righe intere) del segmento aperto FH dal
    byte START; (0, 0, b'') se manca."""
    if fh is None:
        return 0, 0, b''
    inode = os.fstat(fh.fileno()).st_ino
    fh.seek(start)
    data = fh.read()
    end = data.rfind(b'\n') + 1
    return inode, start + end, data[:end]

def path_inode(name):
    try:
        return os.stat(os.path.join(directory, name)).st_ino
    except FileNotFoundError:
        return 0

def parse(data):
    found = []
    for raw in data.split(b'\n')[:-1]:
        match = LINE.fullmatch(raw)
        if match:
            found.append((int(match.group(1)), match.group(2).decode(),
                          match.group(3).decode('utf-8', 'replace')))
    return found

def holes(seq, found):
    """I salti dopo l'evento SEQ fra gli eventi letti: (da, a) dei numeri che mancano."""
    missing, expected = [], seq + 1
    for number, _, _ in found:
        if number > expected:
            missing.append((expected, number - 1))
        expected = number + 1
    return missing

def read_kept():
    """Gli eventi conservati, il segmento precedente poi il corrente, letti insieme: (eventi,
    inode e posizione del corrente), o None se una rotazione ha attraversato la lettura (i
    segmenti aperti non sono più quelli dei loro nomi). I due restano aperti fino al controllo,
    così nessuno dei loro inode si riusa nel frattempo."""
    with contextlib.ExitStack() as stack:
        handles = [opened(name) for name in ('events.log.1', 'events.log')]
        for fh in handles:
            if fh is not None:
                stack.enter_context(fh)
        previous, current = (segment(fh) for fh in handles)
        if (path_inode('events.log.1') != previous[0]
                or path_inode('events.log') != current[0]):
            return None
    return parse(previous[2]) + parse(current[2]), current[0], current[1]

def read_coherent():
    """read_kept, ritentata anche quando gli eventi letti hanno un salto fra loro (devloop run
    non ne scrive: è una rotazione che la lettura non ha visto). Senza una lettura coerente il
    giro esce senza toccare il cursore, e rilegge al giro dopo; un salto che resta a ogni
    tentativo lo dice il chiamante."""
    read = None
    for _ in range(ATTEMPTS):
        read = read_kept()
        if read is not None and not holes(read[0][0][0] - 1 if read[0] else 0, read[0]):
            return read
    if read is None:
        sys.exit(0)
    return read

try:
    with open(os.path.join(directory, 'id'), encoding='utf-8') as fh:
        identity = fh.read().strip()
except OSError:
    sys.exit(2)
if not re.fullmatch(r'[0-9a-f]{1,64}', identity):
    sys.exit(2)
cursor = None
try:
    with open(cursor_path, encoding='utf-8') as fh:
        parts = fh.read().split()
    if len(parts) == 4 and all(part.isdigit() for part in parts[1:]):
        cursor = (parts[0], int(parts[1]), int(parts[2]), int(parts[3]))
except OSError:
    pass

def save(seq, inode, offset):
    tmp = cursor_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(f'{identity} {seq} {inode} {offset}\n')
    os.replace(tmp, cursor_path)

out = []
try:
    if cursor is None:
        kept, inode, offset = read_coherent()
        last = kept[-1][0] if kept else 0
        save(last, inode, offset)
        print(f'N base alla fine del flusso {directory}, dopo l\'evento {last}: gli eventi già '
              'scritti non svegliano')
        sys.exit(0)
    old_identity, seq, old_inode, old_offset = cursor
    found = None
    if old_identity == identity and old_inode:
        # Il segmento corrente non è ruotato dall'ultima lettura: si legge da dove era rimasta,
        # se gli eventi nuovi continuano senza salti quelli già letti.
        fh = opened('events.log')
        if fh is not None:
            with fh:
                if (os.fstat(fh.fileno()).st_ino == old_inode
                        and os.fstat(fh.fileno()).st_size >= old_offset):
                    inode, offset, data = segment(fh, old_offset)
                    found = [event for event in parse(data) if event[0] > seq]
                    if holes(seq, found):
                        found = None  # un salto: si rilegge tutto
    if found is None:
        kept, inode, offset = read_coherent()
        if old_identity != identity or (kept and kept[-1][0] < seq):
            found = kept
            first = found[0][0] if found else None
            out.append('W il flusso degli eventi è stato sostituito: riprendo dal primo evento '
                       'conservato' + (f' ({first})' if first else ', nessuno per ora'))
            seq = (first - 1) if first else 0
        else:
            found = [event for event in kept if event[0] > seq]
        # Ogni salto ancora presente lo dice una riga: il primo sono gli eventi che la rotazione
        # ha già tolto, prima del primo conservato.
        for low, high in holes(seq, found):
            if found and high == found[0][0] - 1 and low == seq + 1:
                out.append(f'W gli eventi da {low} a {high} non sono più conservati (rotazione '
                           f'del flusso): riprendo dal primo conservato ({found[0][0]})')
            else:
                out.append(f'W gli eventi da {low} a {high} mancano dal flusso: riprendo da '
                           f'quelli che seguono')
    save(found[-1][0] if found else seq, inode, offset)
except OSError:
    sys.exit(2)
out += [f'E {at} {text}' for _, at, text in found]
if out:
    print('\n'.join(out))
EOF
}

STREAM_FAILED=0
# In EVENTS le righe del flusso che svegliano il ruolo; la base del primo avvio la stampa subito.
stream_events() {
    local out line
    out=$(read_stream)
    if [ $? -ne 0 ]; then
        if [ "$STREAM_FAILED" = 0 ]; then
            STREAM_FAILED=1
            printf 'role-wait: non leggo il flusso degli eventi %s: devloop run non l'"'"'ha ancora scritto, o manca l'"'"'ACL di sola lettura (setup-%s.sh)\n' \
                "$STREAM" "$ROLE" >&2
        fi
        return
    fi
    STREAM_FAILED=0
    while IFS= read -r line; do
        case $line in
            'N '*) say "flusso: ${line#N }" ;;
            'W '*) EVENTS+="flusso: ${line#W }"$'\n' ;;
            'E '*) role_event "${line#E }" && EVENTS+="evento: ${line#E }"$'\n' ;;
        esac
    done <<<"$out"
}

# In EVENTS, aggiunta, la riga dei messaggi della casella, se ce ne sono.
inbox_events() {
    local found=() name names=''
    while IFS= read -r -d '' name; do
        found+=("$name")
    done < <(find "$BOX" -mindepth 1 -maxdepth 1 -type f ! -name '.*' -printf '%f\0' 2>/dev/null \
                 | sort -z)
    if [ ${#found[@]} -gt 0 ]; then
        names=$(printf ' %s' "${found[@]}")
        EVENTS+="casella: ${#found[@]} messaggi in $BOX:$names"$'\n'
    fi
}

# In EVENTS la riga del servizio non attivo, una volta per ogni cambio di stato.
local_events() {
    local state last
    state=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null)
    state=${state:-sconosciuto}
    last=$(cat "$SERVICE_SEEN" 2>/dev/null || printf active)
    if [ "$state" != active ] && [ "$state" != "$last" ]; then
        EVENTS+="servizio: $SERVICE_NAME è $state"$'\n'
    fi
    [ "$state" = "$last" ] || save "$SERVICE_SEEN" "$state"
}

# L'ora UTC di SECONDI dall'epoca.
utc() { date -u -d "@$1" +%Y-%m-%dT%H:%M:%SZ; }

# La manutenzione dell'host (#705), prima della pausa e del riposo: ogni cambio una volta,
# MAINT_SEEN ("<inizio> <fase> <scadenza>", con la fase corso, scaduta o finita, e la scadenza
# che il ruolo ha avuto, "-" se non ancora fissata) dice qual è l'ultimo che il ruolo ha avuto.
MAINT_SEEN=$MINE/maintenance
LAUNCH=$(date +%s)

# Snapshot e ripristino dello stato locale (cursore, servizio, manutenzione) prima di leggere
# eventi per una consegna tmux (#1101): se la consegna fallisce (sessione chiusa o occupata), o
# se la pausa inizia durante l'accorpamento, nessun evento del flusso va perso.
SNAP_CURSOR_SET=0 SNAP_CURSOR=''
SNAP_SERVICE_SET=0 SNAP_SERVICE=''
SNAP_MAINT_SET=0 SNAP_MAINT=''
snapshot_state() {
    if [ -f "$CURSOR" ]; then
        SNAP_CURSOR_SET=1
        SNAP_CURSOR=$(cat "$CURSOR" 2>/dev/null || true)
    else
        SNAP_CURSOR_SET=0
        SNAP_CURSOR=''
    fi
    if [ -f "$SERVICE_SEEN" ]; then
        SNAP_SERVICE_SET=1
        SNAP_SERVICE=$(cat "$SERVICE_SEEN" 2>/dev/null || true)
    else
        SNAP_SERVICE_SET=0
        SNAP_SERVICE=''
    fi
    if [ -f "$MAINT_SEEN" ]; then
        SNAP_MAINT_SET=1
        SNAP_MAINT=$(cat "$MAINT_SEEN" 2>/dev/null || true)
    else
        SNAP_MAINT_SET=0
        SNAP_MAINT=''
    fi
}
restore_event_state() {
    if [ "$SNAP_CURSOR_SET" = 1 ]; then
        save "$CURSOR" "$SNAP_CURSOR"$'\n'
    else
        rm -f "$CURSOR" 2>/dev/null || true
    fi
    if [ "$SNAP_SERVICE_SET" = 1 ]; then
        save "$SERVICE_SEEN" "$SNAP_SERVICE"
    else
        rm -f "$SERVICE_SEEN" 2>/dev/null || true
    fi
}
restore_state() {
    restore_event_state
    if [ "$SNAP_MAINT_SET" = 1 ]; then
        save "$MAINT_SEEN" "$SNAP_MAINT"$'\n'
    else
        rm -f "$MAINT_SEEN" 2>/dev/null || true
    fi
}

# operator_stopped_now: l'operatore ha fermato il ruolo (`devloop role stop`, #753) o spento i
# ruoli (`pause --roles-off`, #748) dopo l'avvio di questa attesa.
operator_stopped_now() {
    local mark at='' last=$LAUNCH beat_at='' rest_at=''
    if ops_roles_closing >/dev/null; then
        return 0
    fi
    mark=$(ops_role_stopped "$ROLE") || return 1
    read -r at _ <<<"$mark"
    [ -f "$HEARTBEAT" ] && read -r beat_at _ <"$HEARTBEAT" 2>/dev/null \
        && [[ $beat_at =~ ^[0-9]{1,12}$ ]] && [ "$beat_at" -gt "$last" ] && last=$beat_at
    rest_at=$(ops_rest_start "$ROLE") && [ "$rest_at" -gt "$last" ] && last=$rest_at
    [ "$at" -ge "$last" ]
}

# check_detached_session: in modalità --deliver tmux staccata, verifica che la sessione tmux del
# progetto sia ancora la stessa e aperta. Una chiusura intenzionale dell'operatore esce pulita;
# una chiusura inattesa registra il fallimento della consegna ed esce con 1.
check_detached_session() {
    local cur=''
    [ "$DELIVER" = tmux ] && [ "$DETACHED" = 1 ] || return 0
    cur=$(session_identity) || cur=''
    if [ -n "$cur" ] && [ "$cur" = "$TARGET_SESSION_ID" ]; then
        return 0
    fi
    if operator_stopped_now; then
        release_wait_lock
        exit 0
    fi
    record_delivery_failed 'sessione-chiusa'
    release_wait_lock
    exit 1
}

# pane_busy_reason: delega a ops_pane_busy_reason di ops/lib.sh per la sessione del progetto.
# Non invia mai tasti o Invio in una finestra di approvazione o di fiducia (#1101).
pane_busy_reason() {
    ops_pane_busy_reason "$TARGET_SESSION"
}

format_tmux_prompt() {
    local payload=$1 wake_tag=${2:-} start_id=${ROLE_START_ID:--}
    python3 -I -B - "$OPS_INSTANCE" "$LAST_WAKE" "$payload" "$wake_tag" "$start_id" <<'EOF'
import re, sys
instance, path, text, wake_tag, start_id = sys.argv[1:6]
lines = [re.sub(r'[\x00-\x1f\x7f]+', ' ', line).strip() for line in text.splitlines()]
lines = [line for line in lines if line]
summary = ' | '.join(lines)
if len(summary) > 360:
    summary = summary[:357] + '...'
prefix = f'[devloop-wake progetto={instance}]'
if wake_tag:
    prefix = f'{prefix} {wake_tag}'
rearm = 'role-wait.sh --role supervisor --deliver tmux'
if start_id and start_id != '-':
    rearm = f'{rearm} --start-id {start_id}'
print(f'{prefix} {summary} (dettaglio: {path}). Agisci secondo il runbook e riarma {rearm}.')
EOF
}

# refresh_pending_into ACCUM: in attesa normale, raccoglie eventuali nuovi eventi del flusso e
# del servizio in ACCUM_OTHER e aggiorna la riga unica della casella in ACCUM_INBOX.
ACCUM_INBOX=''
ACCUM_OTHER=''
split_events() {
    local line
    ACCUM_INBOX=''
    ACCUM_OTHER=''
    while IFS= read -r line; do
        [ -n "$line" ] || continue
        case $line in
            'casella: '*) ACCUM_INBOX="$line"$'\n' ;;
            *) ACCUM_OTHER+="$line"$'\n' ;;
        esac
    done <<<"$1"
}
collect_inbox_only() {
    local EVENTS=''
    inbox_events
    [ -z "$EVENTS" ] || ACCUM_INBOX=$EVENTS
}
collect_more_normal_events() {
    local EVENTS=''
    collect_inbox_only
    stream_events
    [ -z "$EVENTS" ] || ACCUM_OTHER+=$EVENTS
    EVENTS=''
    local_events
    [ -z "$EVENTS" ] || ACCUM_OTHER+=$EVENTS
}

# maintenance_active_or_pending: vero (0) se la manutenzione è attiva o ha un cambio ancora da
# consegnare (cioè maintenance_check consegnerà un cambio o entrerà in maintenance_wait), senza
# modificare stato né consegnare nulla (#1101).
maintenance_active_or_pending() {
    local seen_start='' seen_phase='' seen_expiry=''
    if ops_maintenance >/dev/null; then
        return 0
    fi
    [ -f "$MAINT_SEEN" ] && read -r seen_start seen_phase seen_expiry <"$MAINT_SEEN" 2>/dev/null
    [ -n "$seen_start" ] && [ "$seen_phase" != finita ]
}

# clear_tmux_draft TAG PROMPT: prova a svuotare una bozza non inviata senza mai inviare Invio né
# toccare domande interattive o copy-mode (#1121). Aggiorna WAKE_STATUS; torna 0 quando la bozza
# non è più sul pannello, 1 altrimenti (WAKE_STATUS conserva lo stato rilevato).
clear_tmux_draft() {
    local tag=$1 prompt=$2 attempt
    [ "$WAKE_STATUS" = draft ] || return 0
    for attempt in 1 2 3; do
        if [ "$attempt" = 1 ]; then
            tmux send-keys -t "=$TARGET_SESSION:" C-u 2>/dev/null \
                || fail_tmux_delivery 'errore-tmux'
        else
            tmux send-keys -t "=$TARGET_SESSION:" BSpace 2>/dev/null \
                || fail_tmux_delivery 'errore-tmux'
            tmux send-keys -t "=$TARGET_SESSION:" C-u 2>/dev/null \
                || fail_tmux_delivery 'errore-tmux'
        fi
        sleep 0.1
        inspect_tmux_wake "$tag" "$prompt"
        case $WAKE_STATUS in
            draft) ;;
            accepted | busy:*) return 1 ;;
            *) return 0 ;;
        esac
    done
    return 1
}

# prepare_interrupt_abort TAG PROMPT PAYLOAD STOP_OK: prima di cedere a stop, manutenzione o pausa
# dopo l'invio del testo letterale (#1121), svuota l'eventuale bozza senza avviare il turno. Con
# TAG vuoto non fa nulla.
prepare_interrupt_abort() {
    local tag=$1 prompt=$2 payload=$3 stop_ok=${4:-0}
    [ -n "$tag" ] || return 0
    if clear_tmux_draft "$tag" "$prompt"; then
        return 0
    fi
    case $WAKE_STATUS in
        accepted)
            record_delivery_ok tmux "$payload"
            woke
            ;;
        busy:*)
            [ "$stop_ok" = 1 ] && return 0
            fail_tmux_delivery "sessione-occupata:${WAKE_STATUS#busy:}"
            ;;
        *)
            [ "$stop_ok" = 1 ] && return 0
            fail_tmux_delivery 'bozza-non-inviata'
            ;;
    esac
}

# check_delivery_interrupts TIPO [TAG PROMPT PAYLOAD]: ricontrolla sessione, stop dell'operatore,
# manutenzione e pausa durante l'accorpamento, l'attesa del pannello libero, prima di ogni Invio
# e durante la conferma (#1101, #1121). TIPO è normal, period, rest, pause_wake o maintenance. Con
# TAG valorizzato, prima di interrompere una sveglia già incollata nella bozza la svuota senza
# inviare Invio. Torna 0 se la consegna può proseguire, 1 se lo stato è stato ripristinato perché
# la manutenzione è scomparsa fra i due controlli, 2 se in pausa è stata scartata la parte
# ordinaria di una bozza mista (casella + eventi) e va reinviata la sola casella.
check_delivery_interrupts() {
    local kind=$1 tag=${2:-} prompt=${3:-} payload=${4:-} cur=''
    cur=$(session_identity) || cur=''
    if [ -z "$cur" ] || [ "$cur" != "$TARGET_SESSION_ID" ]; then
        restore_state
        if operator_stopped_now; then
            release_wait_lock
            exit 0
        fi
        record_delivery_failed 'sessione-chiusa'
        release_wait_lock
        exit 1
    fi
    if operator_stopped_now; then
        prepare_interrupt_abort "$tag" "$prompt" "$payload" 1
        restore_state
        release_wait_lock
        exit 0
    fi
    if [ "$kind" != maintenance ] && maintenance_active_or_pending; then
        prepare_interrupt_abort "$tag" "$prompt" "$payload" 0
        restore_event_state
        if maintenance_check; then
            maintenance_wait
        fi
        return 1
    fi
    if ops_pause_start >/dev/null; then
        case $kind in
            normal)
                if [ -z "$ACCUM_INBOX" ]; then
                    prepare_interrupt_abort "$tag" "$prompt" "$payload" 0
                    restore_state
                    rest_wait
                elif [ -n "$ACCUM_OTHER" ]; then
                    prepare_interrupt_abort "$tag" "$prompt" "$payload" 0
                    restore_event_state
                    ACCUM_OTHER=''
                    [ -z "$tag" ] || return 2
                fi
                ;;
            period | rest)
                prepare_interrupt_abort "$tag" "$prompt" "$payload" 0
                restore_state
                rest_wait
                ;;
        esac
    fi
    return 0
}

# fail_tmux_delivery MOTIVO: ripristina lo stato locale, registra delivery-failed, rilascia il
# lock ed esce con 1 (o con 0 se l'operatore ha fermato il ruolo).
fail_tmux_delivery() {
    local reason=$1
    restore_state
    if operator_stopped_now; then
        release_wait_lock
        exit 0
    fi
    record_delivery_failed "$reason"
    release_wait_lock
    exit 1
}

# inspect_tmux_wake TAG [PROMPT]: controlla che la sessione sia ancora la stessa e aperta, non in
# copy-mode, e imposta WAKE_STATUS con l'esito di ops_pane_wake_status per TAG (#1121). Esce
# tramite fail_tmux_delivery se la sessione è chiusa, in copy-mode o tmux fallisce.
WAKE_STATUS=''
inspect_tmux_wake() {
    local tag=$1 prompt=${2:-} cur='' in_mode='' pane=''
    cur=$(session_identity) || cur=''
    if [ -z "$cur" ] || [ "$cur" != "$TARGET_SESSION_ID" ]; then
        fail_tmux_delivery 'sessione-chiusa'
    fi
    in_mode=$(tmux display-message -p -t "=$TARGET_SESSION:" '#{pane_in_mode}' 2>/dev/null) \
        || fail_tmux_delivery 'errore-tmux'
    if [ "$in_mode" != 0 ]; then
        fail_tmux_delivery 'sessione-occupata:copy-mode'
    fi
    pane=$(tmux capture-pane -p -t "=$TARGET_SESSION:" 2>/dev/null) \
        || fail_tmux_delivery 'errore-tmux'
    WAKE_STATUS=$(ops_pane_wake_status "$pane" "$tag" "$prompt") || fail_tmux_delivery 'errore-tmux'
}

# deliver_to_tmux TESTO [TIPO]: consegna TESTO alla sessione tmux del progetto (#1101, #1121).
# Se la sessione è occupata aspetta fino a DELIVERY_TIMEOUT secondi (ricontrollando gli stati
# operativi e accorpando eventuali nuovi eventi normali); ricontrolla gli stati operativi e il
# pannello anche immediatamente prima dell'invio, prima di ogni Invio e durante la conferma. Dopo
# il testo letterale attende oltre la finestra di paste-burst di Codex prima di inviare Invio
# (solo se non è comparsa una domanda interattiva, copy-mode o pausa/manutenzione/stop), poi
# conferma dal pannello che il turno abbia davvero accettato la sveglia (ritentando Invio in
# sicurezza se il messaggio resta nella bozza e svuotando la bozza senza avviare il turno se uno
# stato operativo impedisce la consegna). Se la CLI non accetta il turno (bozza non inviata, turno
# non avviato, domanda interattiva o sessione chiusa), non registra delivery-ok, ripristina lo
# stato del cursore, registra heartbeat/supervisor.delivery-failed ed esce con 1.
deliver_to_tmux() {
    local payload=$1 kind=${2:-maintenance} deadline busy prompt tmp prev_payload
    local wake_tag wake_seq=0 confirm_limit confirm_deadline retries polls_since_enter
    local last_status rc redeliver
    if [ "$kind" = normal ]; then
        split_events "$payload"
    fi
    deadline=$((SECONDS + DELIVERY_TIMEOUT))
    while :; do
        check_delivery_interrupts "$kind" || return 0
        if [ "$kind" = normal ]; then
            payload="${ACCUM_INBOX}${ACCUM_OTHER}"
        fi
        if busy=$(pane_busy_reason); then
            if [ "$SECONDS" -ge "$deadline" ]; then
                fail_tmux_delivery "sessione-occupata:$busy"
            fi
            sleep "$POLL"
            check_delivery_interrupts "$kind" || return 0
            if [ "$kind" = normal ]; then
                if ops_pause_start >/dev/null; then
                    collect_inbox_only
                else
                    collect_more_normal_events
                fi
                payload="${ACCUM_INBOX}${ACCUM_OTHER}"
            fi
            continue
        fi
        wake_seq=$((wake_seq + 1))
        wake_tag="wake=$(date +%s)-${RANDOM:-0}-${wake_seq}"
        prev_payload=$payload
        prompt=$(format_tmux_prompt "$payload" "$wake_tag")
        check_delivery_interrupts "$kind" || return 0
        if [ "$kind" = normal ]; then
            payload="${ACCUM_INBOX}${ACCUM_OTHER}"
            [ "$payload" = "$prev_payload" ] || prompt=$(format_tmux_prompt "$payload" "$wake_tag")
        fi
        if busy=$(pane_busy_reason); then
            continue
        fi
        tmp=$(mktemp "$MINE/.last-wake-XXXXXX" 2>/dev/null)
        if [ -n "$tmp" ]; then
            chmod 600 "$tmp" 2>/dev/null || true
            printf '%s' "$payload" >"$tmp" && mv -f "$tmp" "$LAST_WAKE" || rm -f "$tmp"
        fi
        tmux send-keys -t "=$TARGET_SESSION:" -l -- "$prompt" 2>/dev/null \
            || fail_tmux_delivery 'errore-tmux'
        sleep "$DELIVER_ENTER_DELAY"
        inspect_tmux_wake "$wake_tag" "$prompt"
        case $WAKE_STATUS in
            accepted)
                record_delivery_ok tmux "$payload"
                woke
                ;;
            busy:*)
                fail_tmux_delivery "sessione-occupata:${WAKE_STATUS#busy:}"
                ;;
        esac
        check_delivery_interrupts "$kind" "$wake_tag" "$prompt" "$payload"
        rc=$?
        if [ "$rc" = 1 ]; then
            return 0
        elif [ "$rc" = 2 ]; then
            continue
        fi
        tmux send-keys -t "=$TARGET_SESSION:" Enter 2>/dev/null \
            || fail_tmux_delivery 'errore-tmux'
        confirm_limit=$DELIVER_CONFIRM_TIMEOUT
        [ "$DELIVERY_TIMEOUT" -lt "$confirm_limit" ] && confirm_limit=$DELIVERY_TIMEOUT
        confirm_deadline=$((SECONDS + confirm_limit))
        retries=0
        polls_since_enter=0
        last_status=$WAKE_STATUS
        redeliver=0
        while :; do
            sleep "$DELIVER_CONFIRM_POLL"
            polls_since_enter=$((polls_since_enter + 1))
            inspect_tmux_wake "$wake_tag" "$prompt"
            last_status=$WAKE_STATUS
            case $WAKE_STATUS in
                accepted)
                    record_delivery_ok tmux "$payload"
                    woke
                    ;;
                busy:*)
                    fail_tmux_delivery "sessione-occupata:${WAKE_STATUS#busy:}"
                    ;;
            esac
            check_delivery_interrupts "$kind" "$wake_tag" "$prompt" "$payload"
            rc=$?
            if [ "$rc" = 1 ]; then
                return 0
            elif [ "$rc" = 2 ]; then
                redeliver=1
                break
            fi
            if [ "$WAKE_STATUS" = draft ] \
                && [ "$retries" -lt "$DELIVER_ENTER_RETRIES" ] \
                && [ "$polls_since_enter" -ge "$DELIVER_RETRY_POLLS" ] \
                && [ "$SECONDS" -lt "$confirm_deadline" ]; then
                tmux send-keys -t "=$TARGET_SESSION:" Enter 2>/dev/null \
                    || fail_tmux_delivery 'errore-tmux'
                retries=$((retries + 1))
                polls_since_enter=0
                continue
            fi
            if [ "$SECONDS" -ge "$confirm_deadline" ]; then
                if [ "$last_status" = draft ]; then
                    fail_tmux_delivery 'bozza-non-inviata'
                fi
                fail_tmux_delivery 'turno-non-avviato'
            fi
        done
        [ "$redeliver" = 1 ] && continue
    done
}

# emit_wake TESTO [TIPO]: consegna una sveglia secondo la modalità attiva (stdout, consegna
# sincrona al genitore prima del segnale ready, o consegna tmux).
emit_wake() {
    local text=$1 kind=${2:-maintenance} evfile
    if [ "$DELIVER" = stdout ]; then
        [ "$WAITED" = 0 ] || record_delivery_ok stdout "$text"
        printf '%s' "$text"
        woke
    fi
    if [ "$DETACHED" = 0 ]; then
        printf '%s' "$text"
        woke
    fi
    if [ "$READY_SENT" = 0 ]; then
        evfile=$(mktemp "$MINE/.events-XXXXXX") || fail_wait "non scrivo gli eventi in $MINE"
        chmod 600 "$evfile" 2>/dev/null || true
        printf '%s' "$text" >"$evfile"
        delivered
        clear_wait_state
        signal_ready "events $evfile"
        exit 0
    fi
    deliver_to_tmux "$text" "$kind"
}

# rest_state MOTIVO: lo stato del ruolo, "<START> <MOTIVO>", atomico.
rest_state() {
    local tmp
    tmp=$(mktemp "$REST_DIR/.tmp-XXXXXX") || fail_wait "non scrivo lo stato di riposo in $REST_DIR"
    if ! { printf '%s %s\n' "$START" "$1" >"$tmp" && chmod 664 "$tmp" && mv -f "$tmp" "$REST_STATE"; }
    then
        rm -f "$tmp"
        fail_wait "non scrivo lo stato di riposo $REST_STATE"
    fi
    record_beat_session "$START"
}

# pause_signal "<ORA> <MOTIVO>": vero per un segnale della sentinella che sveglia anche in pausa
# (un messaggio, un allarme della pausa) scritto dopo l'inizio di questa attesa, FIRST_START,
# anche se prima dell'inizio nuovo della pausa cominciata durante il riposo: gli altri motivi del
# riposo (un evento, il servizio fermo, il lavoro, il controllo giornaliero) in pausa non
# svegliano.
pause_signal() {
    [ "${1%% *}" -ge "$FIRST_START" ] || return 1
    case ${1#* } in
        'casella: '* | 'allarme: '*) return 0 ;;
    esac
    return 1
}

# rest_wait: il riposo (#684) o, mentre la pausa dell'operatore c'è, la pausa (#685); non torna.
# Lo stato scritto prima di guardare casella e flusso, così un messaggio o un evento che arriva
# dopo lo vede la sentinella; ciò che c'è già è un risveglio qualunque. In pausa conta solo la
# casella: il flusso resta al cursore del ruolo.
rest_wait() {
    local motive=riposo wake wake_kind paused=0 pause_seen=0 next_session=0 reentered=0
    release_wait_lock
    [ -d "$REST_DIR" ] && [ -w "$REST_DIR" ] \
        || fail_wait "non scrivo in $REST_DIR: setup-$ROLE.sh (ops/host/migrate.md, \"Il riposo dei ruoli (#684)\"); senza, la sveglia normale"
    # Il lock prima di tutto: un'altra attesa a riposo del ruolo che lo tiene resta com'è.
    if [ -z "${LOCK_FD:-}" ]; then
        LOCK=$REST_STATE.lock
        exec {LOCK_FD}>>"$LOCK" || fail_wait "non apro il lock $LOCK"
        chmod 664 "$LOCK" 2>/dev/null
        flock -n "$LOCK_FD" \
            || fail_wait "il lock $LOCK è già tenuto: un'altra attesa a riposo del $ROLE_NAME è in corso"
    else
        reentered=1
    fi
    if [ "$DETACHED" = 1 ]; then
        save "$WAIT_META" "$$ $TARGET_SESSION_ID"$'\n'
    fi
    START=$(date +%s)
    FIRST_START=$START
    if ops_pause_start >/dev/null; then
        motive=pausa paused=1 pause_seen=1
        [ "$reentered" = 0 ] || START=$((START + 1))
    fi
    rest_state "$motive"
    EVENTS=''
    inbox_events
    [ "$paused" = 1 ] || stream_events
    if [ -n "$EVENTS" ]; then
        end_rest
        beat_or_warn
        if [ "$paused" = 1 ]; then
            emit_wake "$EVENTS" pause_wake
        else
            emit_wake "$EVENTS" rest
        fi
    fi
    if [ "$DETACHED" = 1 ]; then
        signal_ready "ok pid=$$, modalità $motive"
    fi
    WAITED=1
    SECONDS=0
    while :; do
        if [ "$SECONDS" -ge "$next_session" ]; then
            check_detached_session
            next_session=$((SECONDS + SESSION_POLL))
        fi
        snapshot_state
        # La manutenzione dell'host (#705) che comincia durante il riposo o la pausa.
        if maintenance_check; then
            maintenance_wait
        fi
        if ops_pause_start >/dev/null; then
            paused=1
            if [ "$pause_seen" = 0 ]; then
                # La pausa cominciata durante il riposo: lo stato dice "pausa", con un inizio
                # nuovo, un secondo avanti. Così un segnale della sentinella di prima (un evento
                # del riposo, anche se scritto nello stesso secondo, da un giro cominciato prima
                # della pausa) non sveglia il ruolo in pausa. Un messaggio o un allarme scritto
                # dopo l'inizio del riposo ma prima dell'inizio nuovo, invece, sveglia: la
                # sentinella non lo riscrive (il cursore del servizio è già avanti), e lo vede
                # pause_signal.
                pause_seen=1
                START=$(($(date +%s) + 1))
                rest_state pausa
            fi
        else
            paused=0
            if [ "$pause_seen" = 1 ]; then
                end_rest
                beat_or_warn
                emit_wake "ripresa: l'operatore ha tolto la pausa: il $ROLE_NAME riprende, con la sveglia normale"$'\n' rest
            fi
        fi
        if ! [ -e "$REST_STATE" ]; then
            emit_wake "riposo: lo stato $REST_STATE è stato tolto: il $ROLE_NAME riprende"$'\n' rest
        fi
        wake=$(ops_rest_wake "$ROLE")
        if [ -n "$wake" ] && { [ "${wake%% *}" -ge "$START" ] \
            || { [ "$paused" = 1 ] && pause_signal "$wake"; }; }; then
            # In pausa il ruolo non ha eventi da leggere: esce dalla pausa qui, e il suo
            # prossimo comando di attesa la riprende.
            if [ "$paused" = 1 ]; then
                end_rest
                beat_or_warn
            fi
            wake_kind=rest
            case ${wake#* } in
                'casella: '* | 'allarme: '*) wake_kind=pause_wake ;;
            esac
            emit_wake "sentinella: ${wake#* }"$'\n' "$wake_kind"
        fi
        # Il limite del riposo, solo fuori dalla pausa: in pausa svegliano il ruolo solo i
        # messaggi, gli allarmi della sentinella e la fine della pausa.
        if [ "$paused" = 0 ] && [ "$SECONDS" -ge "$REST_MAX_WAIT" ]; then
            emit_wake "riposo: nessun segnale della sentinella in ${REST_MAX_WAIT}s, il controllo giornaliero è mancato: il controllo periodico"$'\n' rest
        fi
        sleep "$POLL"
    done
}

# maintenance_exit FASE INIZIO RIGA [SCADENZA]: l'uscita su un cambio della manutenzione,
# salvato in MAINT_SEEN, con lo stato del ruolo tolto e il battito: il ruolo legge la riga, poi
# rilancia la sveglia.
maintenance_exit() {
    save "$MAINT_SEEN" "$2 $1 ${4:--}"$'\n'
    end_rest
    beat_or_warn
    emit_wake "manutenzione: $3"$'\n' maintenance
}

# maintenance_check: esce, con maintenance_exit, su un cambio della manutenzione che il ruolo non
# ha ancora avuto: l'inizio ("iniziata" se dopo l'avvio di questa sveglia, "in corso" se c'era
# già), la scadenza fissata dopo lo stop del servizio (l'inizio avuto con "scadenza non ancora
# fissata"), la scadenza, la fine. Vero (0) se la manutenzione c'è e il ruolo l'ha già avuta.
maintenance_check() {
    local m seen_start='' seen_phase='' seen_expiry='' start expiry rest
    # Il file manca finché il ruolo non ha visto una manutenzione: lo si legge solo se c'è, perché
    # l'errore di "<" va su stderr prima che "2>/dev/null" valga, a ogni giro dell'attesa (#711).
    [ -f "$MAINT_SEEN" ] && read -r seen_start seen_phase seen_expiry <"$MAINT_SEEN" 2>/dev/null
    if m=$(ops_maintenance); then
        read -r start expiry rest <<<"$m"
        if [ "$seen_start" != "$start" ]; then
            if [ "$start" -ge "$LAUNCH" ]; then
                maintenance_exit corso "$start" "iniziata: l'host è in manutenzione $(ops_maintenance_text "$m"); devloop run non fa tick e devloop pin si rifiuta finché non finisce: rilanciare la sveglia, che aspetta in manutenzione" "$expiry"
            fi
            maintenance_exit corso "$start" "in corso: l'host è in manutenzione $(ops_maintenance_text "$m"); devloop run non fa tick e devloop pin si rifiuta finché non finisce: rilanciare la sveglia, che aspetta in manutenzione" "$expiry"
        fi
        if [ "$expiry" != - ] && [ "$(date +%s)" -ge "$expiry" ] && [ "$seen_phase" != scaduta ]; then
            maintenance_exit scaduta "$start" "scaduta: la manutenzione dell'host $(ops_maintenance_text "$m") non è stata chiusa; devloop run e devloop pin restano fermi finché non la si chiude (maintenance end), e il timer devloop-maintenance avvisa l'operatore: rilanciare la sveglia, che aspetta in manutenzione" "$expiry"
        fi
        if [ "$seen_phase" = corso ] && [ "$seen_expiry" = - ] && [ "$expiry" != - ]; then
            maintenance_exit corso "$start" "scadenza fissata: il servizio è fermo, l'host è in manutenzione $(ops_maintenance_text "$m"): rilanciare la sveglia, che aspetta in manutenzione" "$expiry"
        fi
        return 0
    fi
    if [ -n "$seen_start" ] && [ "$seen_phase" != finita ]; then
        maintenance_exit finita "$seen_start" "finita: la manutenzione dell'host cominciata alle $(utc "$seen_start") è chiusa: il $ROLE_NAME riprende, con la sveglia normale"
    fi
    return 1
}

# maintenance_wait: l'attesa in manutenzione (#705); non torna. Lo stato "<inizio>
# manutenzione" e il lock del riposo, che `maintenance start` e il watchdog leggono come la
# conferma del ruolo; sveglia solo un messaggio nella casella, letta ogni secondo, o un cambio
# della manutenzione (la fine, la scadenza): non il servizio fermo, il flusso, né i segnali della
# sentinella.
maintenance_wait() {
    local next_session=0
    release_wait_lock
    [ -d "$REST_DIR" ] && [ -w "$REST_DIR" ] \
        || fail_wait "non scrivo in $REST_DIR: setup-$ROLE.sh (ops/host/migrate.md, \"Il riposo dei ruoli (#684)\")"
    if [ -z "${LOCK_FD:-}" ]; then
        LOCK=$REST_STATE.lock
        exec {LOCK_FD}>>"$LOCK" || fail_wait "non apro il lock $LOCK"
        chmod 664 "$LOCK" 2>/dev/null
        flock -n "$LOCK_FD" \
            || fail_wait "il lock $LOCK è già tenuto: un'altra attesa del $ROLE_NAME è in corso"
    fi
    if [ "$DETACHED" = 1 ]; then
        save "$WAIT_META" "$$ $TARGET_SESSION_ID"$'\n'
    fi
    START=$(date +%s)
    rest_state manutenzione
    EVENTS=''
    inbox_events
    if [ -n "$EVENTS" ]; then
        end_rest
        beat_or_warn
        emit_wake "$EVENTS" maintenance
    fi
    if [ "$DETACHED" = 1 ]; then
        signal_ready "ok pid=$$, modalità manutenzione"
    fi
    WAITED=1
    SECONDS=0
    while :; do
        if [ "$SECONDS" -ge "$next_session" ]; then
            check_detached_session
            next_session=$((SECONDS + SESSION_POLL))
        fi
        snapshot_state
        EVENTS=''
        inbox_events
        if [ -n "$EVENTS" ]; then
            end_rest
            beat_or_warn
            emit_wake "$EVENTS" maintenance
        fi
        maintenance_check || maintenance_exit finita "$START" "finita: il $ROLE_NAME riprende, con la sveglia normale"
        sleep "$POLL"
    done
}

# detach_and_wait: modalità --deliver tmux dal processo in primo piano (#1101). Se ci sono già
# eventi o messaggi pendenti (o cambi della manutenzione), li stampa subito senza staccare;
# altrimenti avvia il figlio staccato con setsid, aspetta il lock e lo stato pronti, e restituisce
# subito il controllo al turno della CLI.
detach_and_wait() {
    local ready child_pid i r_status='' r_rest='' rest_arg=() start_id_arg=() child_start_id=''
    # Controllo immediato prima di staccare: eventi già pendenti tornano subito nel turno corrente.
    if maintenance_check; then
        EVENTS=''
        inbox_events
        if [ -n "$EVENTS" ]; then
            end_rest
            beat_or_warn
            printf '%s' "$EVENTS"
            woke
        fi
    elif [ "$REST" = 1 ] || ops_pause_start >/dev/null; then
        EVENTS=''
        inbox_events
        if ! ops_pause_start >/dev/null; then
            stream_events
        fi
        if [ -n "$EVENTS" ]; then
            end_rest
            beat_or_warn
            printf '%s' "$EVENTS"
            woke
        fi
    else
        EVENTS=''
        inbox_events
        local_events
        stream_events
        if [ -n "$EVENTS" ]; then
            printf '%s' "$EVENTS"
            woke
        fi
    fi
    ready=$(mktemp "$MINE/.ready-XXXXXX") || die "non scrivo in $MINE"
    [ "$REST" = 0 ] || rest_arg=(--rest)
    if [ "$ROLE_START_ID" != - ]; then
        child_start_id=$ROLE_START_ID
        start_id_arg=(--start-id "$ROLE_START_ID")
    fi
    DEVLOOP_ROLE_SESSION=$TARGET_SESSION DEVLOOP_ROLE_START_ID="$child_start_id" setsid "${BASH:-bash}" "$0" \
        --role "$ROLE" --params "$PARAMS_FILE" --period "$PERIOD" \
        --deliver tmux --coalesce "$COALESCE" --delivery-timeout "$DELIVERY_TIMEOUT" \
        "${rest_arg[@]}" "${start_id_arg[@]}" --detached-child "$ready" --session-id "$TARGET_SESSION_ID" \
        </dev/null >/dev/null 2>>"$WAIT_LOG" &
    child_pid=$!
    for ((i = 0; i < 300; i++)); do
        if [ -s "$ready" ]; then
            read -r r_status r_rest <"$ready"
            rm -f "$ready"
            case $r_status in
                ok)
                    say "attesa: armata per la sessione $TARGET_SESSION ($r_rest)"
                    exit 0
                    ;;
                events)
                    cat "$r_rest"
                    rm -f "$r_rest"
                    exit 0
                    ;;
                err)
                    say "errore: $r_rest" >&2
                    exit 1
                    ;;
            esac
            die "risposta inattesa del processo di attesa: '$r_status $r_rest'"
        fi
        if ! kill -0 "$child_pid" 2>/dev/null; then
            rm -f "$ready"
            die "il processo di attesa per $TARGET_SESSION si è fermato prima di armarsi"
        fi
        sleep 0.05
    done
    rm -f "$ready"
    die "il processo di attesa per $TARGET_SESSION non si è armato entro 15s"
}

if [ "$DELIVER" = tmux ] && [ "$DETACHED" = 0 ]; then
    detach_and_wait
fi

if maintenance_check; then
    maintenance_wait
fi

# Con --rest, o durante la pausa dell'operatore (#685), l'attesa a riposo o in pausa.
if [ "$REST" = 1 ] || ops_pause_start >/dev/null; then
    rest_wait
fi

acquire_wait_lock
if [ "$DETACHED" = 1 ]; then
    save "$WAIT_META" "$$ $TARGET_SESSION_ID"$'\n'
    EVENTS=''
    inbox_events
    local_events
    stream_events
    if [ -n "$EVENTS" ]; then
        emit_wake "$EVENTS" normal
    fi
    signal_ready "ok pid=$$, modalità normale"
fi

SECONDS=0
next_local=0
next_stream=0
next_session=0
while :; do
    if [ "$SECONDS" -ge "$next_session" ]; then
        check_detached_session
        next_session=$((SECONDS + SESSION_POLL))
    fi
    snapshot_state
    # La manutenzione dell'host che comincia durante l'attesa (#705).
    if maintenance_check; then
        maintenance_wait
    fi
    EVENTS=''
    inbox_events
    # La pausa che comincia durante l'attesa (#685): con la casella vuota, l'attesa in pausa.
    if [ -z "$EVENTS" ] && ops_pause_start >/dev/null; then
        rest_wait
    fi
    if [ "$SECONDS" -ge "$next_local" ]; then
        local_events
        next_local=$((SECONDS + LOCAL_POLL))
    fi
    # Con un messaggio o una riga locale in modalità stdout la sveglia esce subito: il flusso
    # resta dopo il cursore, e lo legge il risveglio successivo.
    if [ -z "$EVENTS" ] && [ "$SECONDS" -ge "$next_stream" ]; then
        stream_events
        next_stream=$((SECONDS + STREAM_POLL))
    fi
    if [ -n "$EVENTS" ]; then
        if [ "$DELIVER" = tmux ] && [ "$COALESCE" -gt 0 ]; then
            split_events "$EVENTS"
            coalesce_aborted=0
            for ((c = 0; c < COALESCE; c++)); do
                sleep "$POLL"
                if ! check_delivery_interrupts normal; then
                    coalesce_aborted=1
                    break
                fi
                if ops_pause_start >/dev/null; then
                    collect_inbox_only
                else
                    collect_more_normal_events
                fi
                if ! check_delivery_interrupts normal; then
                    coalesce_aborted=1
                    break
                fi
            done
            [ "$coalesce_aborted" = 0 ] || continue
            EVENTS="${ACCUM_INBOX}${ACCUM_OTHER}"
        fi
        emit_wake "$EVENTS" normal
    fi
    if [ "$SECONDS" -ge "$PERIOD" ]; then
        emit_wake "periodo: ${PERIOD}s senza eventi del $ROLE_NAME: il controllo periodico"$'\n' period
    fi
    WAITED=1
    sleep "$POLL"
done
