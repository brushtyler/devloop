#!/usr/bin/env bash
# La sentinella dei ruoli a riposo di devloop (#684; ADR 0002, precisazione del 2026-11-26): il
# servizio devloop-role-sentinel@<progetto>, senza modello, senza chiavi GitHub e senza battiti
# per nessuno. Serve il solo supervisore (#991): il coordinatore è ritirato (ADR 0013, passo 5),
# e la sentinella non legge più il suo stato di riposo, la sua casella né run.log. Il supervisore
# che a fine turno non ha niente da fare entra in riposo (role-wait.sh --rest): scrive il suo
# stato di riposo COORDINATION_DIR/rest/supervisor e aspetta solo il segnale di questa sentinella.
# Mentre è a riposo, la sentinella guarda ciò che lo sveglierebbe e lo sveglia scrivendo il
# segnale COORDINATION_DIR/rest/supervisor.wake, "<ora> <motivo>", una volta per riposo:
#
# - un messaggio nella sua casella (to-supervisor/), senza leggerlo;
# - un evento del flusso degli eventi del progetto (#683) scritto dopo l'inizio del riposo, con il
#   filtro della sua sveglia (ops_role_event di lib.sh): ogni evento, tranne la routine. La
#   sentinella ha un cursore suo; il supervisore, svegliato, legge poi gli eventi dal flusso con il
#   suo cursore (role-wait.sh);
# - il servizio di devloop non attivo, a ogni cambio di stato, come la sveglia;
# - il lavoro con il supervisore a riposo (#684: il file hold nella directory del flusso, che
#   devloop run scrive con i controlli di prontezza e le implementazioni che trattiene o con una
#   coda non vuota), e devloop run aspetta che lo stato di riposo sia tolto prima di avviare un
#   controllo di prontezza o un'implementazione;
# - il controllo giornaliero (scelta R2), all'ora fissa UTC REST_DAILY_CHECK (default 00:30, dopo il
#   riepilogo giornaliero, ma senza dipenderne), se il riposo è cominciato prima dell'ultima
#   occorrenza di quell'ora: il supervisore torna a riposo se non ha niente da fare. Così l'attesa
#   a riposo dura al più un giorno.
#
# Fuori dal riposo (#1217) la sentinella resta il monitor degli eventi mentre il supervisore ha una
# sveglia consegnata che non ha ancora preso in carico (heartbeat/supervisor.delivered, #1003, o
# il fallimento della consegna, heartbeat/supervisor.delivery-failed, #1101): per esempio la
# sessione è ferma su una domanda interattiva della CLI, e nessuna sveglia è in attesa. Conta, con
# il filtro della sveglia, gli eventi del flusso scritti dopo la consegna (per numero, dopo l'ultimo
# che la sveglia ha letto, dal cursore che role-wait.sh scrive nella consegna; senza, per ora,
# compreso il secondo della consegna), e i messaggi della sua casella, e li registra in COORDINATION_DIR/rest/supervisor.pending, "<consegna> <dal> <eventi>
# <messaggi>", 644 (ops_pending di lib.sh), che il watchdog dei ruoli e check-host.sh mostrano.
# Non consuma nulla: gli eventi restano nel flusso dopo il cursore del supervisore, che li riceve
# tutti quando rilancia la sveglia; la sentinella non scrive nella sessione, non conferma domande
# e non ritenta azioni, e fuori dal riposo non scrive segnali di risveglio, che nessuno leggerebbe.
# Toglie il registro quando la consegna non c'è più (il ruolo ha rilanciato la sveglia: la presa in
# carico) o il ruolo è a riposo. In pausa, in manutenzione e con i ruoli spenti non conta eventi
# nuovi. Senza l'attraversamento di heartbeat/ (l'ACL di setup-supervisor.sh, #1217) lo dice una
# volta su stderr, e non registra nulla.
#
# Durante la pausa dell'operatore (#685: COORDINATION_DIR/rest/pause, di root, ops_pause_start)
# si ferma tutto, e la sentinella sveglia il supervisore in attesa solo per un messaggio nella sua
# casella o per un allarme: il servizio di devloop che torna attivo durante la pausa (non lo ha
# riavviato il resume dell'operatore). Non per gli eventi del flusso, il servizio fermo (lo ha
# fermato l'operatore), il lavoro trattenuto né il controllo giornaliero. La fine della pausa la
# vede role-wait.sh da sé.
#
# Con i ruoli spenti per ordine dell'operatore (#748: COORDINATION_DIR/rest/roles-off, di root,
# solo durante la pausa, ops_roles_off) la sentinella non scrive segnali di risveglio: le sessioni
# dei ruoli sono chiuse, e i messaggi restano nelle caselle, che i ruoli leggono alla ripresa.
#
# Durante la manutenzione dell'host (#705: COORDINATION_DIR/rest/maintenance, di root,
# ops_maintenance) la sentinella sveglia il supervisore in attesa solo per un messaggio nella sua
# casella: non per il servizio fermo, il flusso, il lavoro trattenuto né il controllo
# giornaliero. L'inizio, la scadenza e la fine della manutenzione li vede role-wait.sh da sé, e
# li dice al supervisore.
#
# Guarda il supervisore solo se è acceso (#751), con [roles.supervisor] come tabella. Non legge
# l'overlay: il flag lo rilegge a ogni giro dal file roles del flusso degli eventi
# (ops_enabled_roles), che scrivono devloop run al suo avvio e setup-supervisor.sh; un file che
# manca o non si legge è un errore dell'installazione (esce con 1), mai del ruolo spento. Il flag
# del coordinatore, ritirato (#991), non conta. Il supervisore spento non lo sveglia, e non tocca
# il suo stato di riposo né il suo segnale: lo dice nel journal, una volta, come informazione.
#
# Toglie il proprio segnale quando il ruolo non è più a riposo. A ogni giro, ogni POLL secondi, dà
# a systemd il segno di vita (systemd-notify WATCHDOG=1, WatchdogSec= dell'unità): una sentinella
# bloccata la riavvia systemd (Restart=on-failure), e il suo fallimento avvisa l'operatore con
# devloop notify (OnFailure=, devloop-role-sentinel-failed@<progetto>). Il watchdog dei ruoli
# (role-watchdog.sh) segnala la sentinella non attiva con un ruolo a riposo.
#
# Va eseguita come SENTINEL_USER, un utente di sistema del solo progetto, fuori dal gruppo dei
# ruoli, con le ACL di setup-supervisor.sh (sentinel_acls ed ensure_state_reader di lib.sh): sola
# lettura del flusso e delle caselle (e di run.log, che dal #991 non legge più) e, dal #1217,
# l'attraversamento di heartbeat/; le sole scritture sono il segnale di risveglio e il registro
# della presa in carico, in rest/. Dalla copia di root WATCHDOG_OPS_DIR, con i parametri del
# progetto; il suo stato (il cursore del flusso, l'ultimo stato del servizio) in STATE_DIRECTORY
# (StateDirectory= dell'unità). Il cursore di run.log di prima del #991 (log.cursor) resta lì,
# inutilizzato.
#
#   role-sentinel.sh [--params FILE] [--once]
#
# --once fa un solo giro ed esce (le prove). Esce con 1 su un errore dell'installazione, con 2 su
# un'opzione sbagliata.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"
set +e  # un comando che fallisce si gestisce qui, non ferma la sentinella

# Ogni quanti secondi fa un giro: la casella, il flusso, il servizio, il lavoro trattenuto e il
# controllo giornaliero.
POLL=5
# Il supervisore spento già detto nel journal (#751).
OFF_SAID=''

usage() {
    say "Uso: bash $0 [--params FILE] [--once]"
    say
    say '  --params FILE  i parametri del progetto (default: params.env accanto a questa copia)'
    say '  --once         un solo giro, poi esce'
    say
    say "STATE_DIRECTORY: dove tiene il suo stato (systemd lo imposta)."
}

ONCE=0
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --once) ONCE=1; shift ;;
        --params)
            [ $# -ge 2 ] || { usage >&2; exit 2; }
            PARAMS_FILE=$2
            shift 2
            ;;
        *) printf '%s: opzione sconosciuta: %s (vedi --help)\n' "$(basename "$0")" "$1" >&2; exit 2 ;;
    esac
done

ops_load_params
[ "$(id -un)" = "$SENTINEL_USER" ] || die "va eseguito come $SENTINEL_USER, la sentinella dei ruoli a riposo"
STATE=${STATE_DIRECTORY:-}
[ -n "$STATE" ] && [ -d "$STATE" ] && [ -w "$STATE" ] \
    || die "manca STATE_DIRECTORY, la directory del suo stato (StateDirectory= dell'unità $SENTINEL_UNIT)"
cd / || exit 1

REST_DIR=$COORDINATION_DIR/$COORDINATION_REST
STREAM=$STATE_PATH/$EVENTS_DIR
HOLD=$STREAM/$EVENTS_HOLD

# notify ARGOMENTI: systemd-notify, quando systemd lo aspetta (NOTIFY_SOCKET, Type=notify).
notify() {
    [ -n "${NOTIFY_SOCKET:-}" ] || return 0
    systemd-notify "$@" 2>/dev/null
}

# Gli eventi del flusso dopo il cursore della sentinella (STATE/stream.cursor, "<id> <numero>
# <inode> <posizione>": l'identità del flusso, l'ultimo evento letto, e dove riprendere nel
# segmento corrente se non è ruotato), una riga ciascuno: "<numero> <ora in secondi> <HH:MM>
# <riga>", con il numero dell'evento nel flusso (per la presa in carico, #1217). Come
# la sveglia dei ruoli (role-wait.sh, #689): il segmento corrente si legge da dove era rimasto
# solo se il file aperto è ancora quello del cursore e gli eventi continuano senza salti;
# altrimenti i due segmenti si leggono insieme e si controllano (gli inode dei file aperti contro
# quelli dei loro nomi, i numeri senza salti), e una rotazione che attraversa la lettura la fa
# ritentare. Il cursore non avanza mai oltre eventi ancora conservati che non ha dato; senza una
# lettura coerente non si tocca, e il giro dopo rilegge. Senza cursore la base alla fine, senza
# eventi; con il flusso sostituito, gli eventi conservati (il filtro sull'inizio del riposo scarta
# i vecchi). Solo righe intere. Esce con 2 se il flusso non si legge. Il cursore nuovo va in
# STATE/stream.cursor.next, e diventa STATE/stream.cursor solo alla fine del giro (commit_cursor,
# #1233): una sentinella fermata a metà giro (systemd, al WatchdogSec= dell'unità) rilegge al
# riavvio gli eventi di quel giro, e non perde il risveglio che avrebbero dato.
CURSOR=stream.cursor
CURSOR_NEXT=stream.cursor.next
read_events() {
    python3 -I -B - "$STREAM" "$STATE/$CURSOR" "$STATE/$CURSOR_NEXT" <<'EOF'
import calendar, contextlib, os, re, sys, time
directory, cursor_path = sys.argv[1], sys.argv[2]
# Dove scrive il cursore nuovo: CURSOR_NEXT, che il giro conferma alla sua fine (#1233).
next_path = sys.argv[3] if len(sys.argv) > 3 else cursor_path
LINE = re.compile(rb'(\d+) (\d{4}-\d\d-\d\dT(\d\d:\d\d):\d\dZ) (.*)')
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
            found.append((int(match.group(1)), match.group(2).decode(), match.group(3).decode(),
                          match.group(4).decode('utf-8', 'replace')))
    return found

def gapless(seq, found):
    """Gli eventi FOUND continuano SEQ senza salti."""
    for event in found:
        if event[0] != seq + 1:
            return False
        seq = event[0]
    return True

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
    non ne scrive: è una rotazione che la lettura non ha visto). Senza una lettura coerente esce
    senza toccare il cursore."""
    for _ in range(ATTEMPTS):
        read = read_kept()
        if read is not None and (not read[0] or gapless(read[0][0][0] - 1, read[0])):
            return read
    sys.exit(0)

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
    tmp = next_path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        fh.write(f'{identity} {seq} {inode} {offset}\n')
    os.replace(tmp, next_path)

try:
    if cursor is None:
        kept, inode, offset = read_coherent()
        save(kept[-1][0] if kept else 0, inode, offset)
        sys.exit(0)
    old_identity, seq, old_inode, old_offset = cursor
    found = None
    if old_identity == identity and old_inode:
        # Il segmento corrente non è ruotato dall'ultima lettura: si legge da dove era rimasta,
        # se il file aperto è quello del cursore e gli eventi nuovi continuano quelli già letti.
        fh = opened('events.log')
        if fh is not None:
            with fh:
                if (os.fstat(fh.fileno()).st_ino == old_inode
                        and os.fstat(fh.fileno()).st_size >= old_offset):
                    inode, offset, data = segment(fh, old_offset)
                    found = [event for event in parse(data) if event[0] > seq]
                    if not gapless(seq, found):
                        found = None  # un salto: si rilegge tutto
    if found is None:
        kept, inode, offset = read_coherent()
        if old_identity != identity or (kept and kept[-1][0] < seq):
            found = kept  # il flusso è stato sostituito
            seq = 0
        else:
            found = [event for event in kept if event[0] > seq]
        if found:
            seq = found[-1][0]
    elif found:
        seq = found[-1][0]
    save(seq, inode, offset)
except OSError:
    sys.exit(2)
for number, stamp, hhmm, text in found:
    at = calendar.timegm(time.strptime(stamp, '%Y-%m-%dT%H:%M:%SZ'))
    print(number, at, hhmm, text)
EOF
}

# L'ultima occorrenza dell'ora del controllo giornaliero (REST_DAILY_CHECK, UTC) non dopo NOW.
daily_check() {
    local now=$1 at
    at=$(date -u -d "$(date -u -d "@$now" +%F) $REST_DAILY_CHECK" +%s) || return 1
    [ "$at" -le "$now" ] || at=$((at - 86400))
    printf '%s\n' "$at"
}

# wake ROLE MOTIVO: il segnale di risveglio di ROLE, atomico, del proprietario la sentinella.
wake() {
    local role=$1 why=$2 tmp
    tmp=$(mktemp "$REST_DIR/.tmp-XXXXXX" 2>/dev/null) \
        || { say "errore: non scrivo in $REST_DIR (ACL di $SENTINEL_USER: setup-supervisor.sh)" >&2; return 1; }
    if printf '%s %s\n' "$NOW" "$why" >"$tmp" && chmod 644 "$tmp" \
        && mv -f "$tmp" "$REST_DIR/$role.wake"; then
        say "sveglio il $role: $why"
        return 0
    fi
    rm -f "$tmp"
    say "errore: non scrivo il segnale $REST_DIR/$role.wake" >&2
    return 1
}

# drop_pending ROLE: il registro della presa in carico di ROLE (#1217) non serve più.
drop_pending() {
    [ -e "$REST_DIR/$1.pending" ] || return 0
    rm -f "$REST_DIR/$1.pending" 2>/dev/null \
        || say "errore: non tolgo $REST_DIR/$1.pending" >&2
}

# pending ROLE EVENTI QUIETO: la presa in carico (#1217), con ROLE fuori dal riposo. Con una sveglia
# consegnata e non ripresa (o una consegna fallita), aggiunge al registro rest/ROLE.pending gli
# EVENTI di questo giro ("<numero> <ora> <HH:MM> <riga>") che svegliano ROLE, dopo l'ultimo letto
# dalla sveglia (il cursore di heartbeat/ROLE.delivered, ops_delivered_cursor) o, senza, dall'ora
# della consegna, compreso il suo secondo, e vi
# scrive i messaggi della sua casella; QUIETO non vuoto (la pausa, la manutenzione, i ruoli
# spenti) non conta eventi nuovi. Non tocca il cursore del ruolo né la sua sessione.
HEARTBEAT_SAID=0
pending() {
    local role=$1 events=$2 quiet=$3 file=$REST_DIR/$1.pending at fail old='' since='' count=0
    local o_at='' o_since='' o_count='' messages line tmp ev_seq ev_at hhmm text
    local cursor c_id after='' stream_id
    if ! [ -x "$COORDINATION_DIR/$COORDINATION_HEARTBEAT" ]; then
        [ "$HEARTBEAT_SAID" = 1 ] \
            || say "avviso: non attraverso $COORDINATION_DIR/$COORDINATION_HEARTBEAT (l'ACL di $SENTINEL_USER di setup-supervisor.sh, #1217): la sentinella non segue gli eventi di una sveglia consegnata e non ancora presa in carico" >&2
        HEARTBEAT_SAID=1
        return 0
    fi
    HEARTBEAT_SAID=0
    if at=$(ops_delivered "$role"); then
        # Nuovi gli eventi dopo l'ultimo che la sveglia ha letto, per numero, anche nello stesso
        # secondo della consegna; con il flusso sostituito dopo la consegna, tutti.
        if cursor=$(ops_delivered_cursor "$role"); then
            read -r c_id after <<<"$cursor"
            { read -r stream_id <"$STREAM/id"; } 2>/dev/null || stream_id=''
            [ "$stream_id" = "$c_id" ] || after=0
        fi
    elif fail=$(ops_delivery_failed "$role"); then
        at=${fail%% *}
    else
        drop_pending "$role"
        return 0
    fi
    if line=$(ops_pending "$role"); then
        old=$line
        read -r o_at o_since o_count _ <<<"$line"
        [ "$o_at" != "$at" ] || { since=$o_since; count=$o_count; }
    fi
    if [ -z "$quiet" ] && [ -n "$events" ]; then
        while read -r ev_seq ev_at hhmm text; do
            # Senza il cursore della consegna (il suo fallimento, che non ha dato nulla, o una
            # consegna di prima del #1217) per ora, compresi gli eventi dello stesso secondo.
            if [ -n "$after" ]; then
                [ "$ev_seq" -gt "$after" ] || continue
            else
                [ "$ev_at" -ge "$at" ] || continue
            fi
            ops_role_event "$role" "$text" && count=$((count + 1))
        done <<<"$events"
    fi
    messages=$(find "$COORDINATION_DIR/to-$role" -mindepth 1 -maxdepth 1 -type f ! -name '.*' \
                   2>/dev/null | wc -l)
    if [ "$count" = 0 ] && [ "$messages" = 0 ]; then
        drop_pending "$role"
        return 0
    fi
    line="$at ${since:-$NOW} $count $messages"
    [ "$line" != "$old" ] || return 0
    tmp=$(mktemp "$REST_DIR/.tmp-XXXXXX" 2>/dev/null) \
        || { say "errore: non scrivo in $REST_DIR (ACL di $SENTINEL_USER: setup-supervisor.sh)" >&2; return 1; }
    if printf '%s\n' "$line" >"$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$file"; then
        [ -n "$since" ] \
            || say "presa in carico: il $role non ha ancora ripreso la sveglia consegnata alle $(date -u -d "@$at" +%Y-%m-%dT%H:%M:%SZ), e ci sono $count eventi nuovi e $messages messaggi: li conservo per lui, senza toccare la sua sessione"
        return 0
    fi
    rm -f "$tmp"
    say "errore: non scrivo $file" >&2
    return 1
}

STREAM_FAILED=0
# Un giro: legge ciò che è nuovo, e sveglia il supervisore a riposo se lo riguarda.
round() {
    local role start events='' service last why wake_at at hhmm text
    local box count daily pause maintenance enabled off='' roles_off
    # I ruoli accesi (#751): senza, un errore dell'installazione.
    if ! enabled=$(ops_enabled_roles); then
        say "errore: non leggo i ruoli accesi del progetto in $STREAM/$EVENTS_ROLES (#751): è un errore dell'installazione, non dei ruoli spenti. Li scrivono devloop run al suo avvio e setup-supervisor.sh, che dà a $SENTINEL_USER la lettura del flusso degli eventi" >&2
        exit 1
    fi
    # Solo il supervisore: il flag del coordinatore, ritirato (#991), non conta.
    case " $enabled " in
        *' supervisor '*) enabled=supervisor ;;
        *) enabled='' off=supervisor ;;
    esac
    if [ "$off" != "$OFF_SAID" ]; then
        [ -n "$off" ] && say "informazione: il supervisor è spento (l'overlay non ha [roles.supervisor] come tabella): la sentinella non lo sveglia finché non torna acceso"
        OFF_SAID=$off
    fi
    NOW=$(date +%s)
    pause=$(ops_pause_start) || pause=''
    # I ruoli spenti per ordine dell'operatore (#748), solo durante la pausa.
    roles_off=$(ops_roles_off) || roles_off=''
    maintenance=$(ops_maintenance) || maintenance=''
    # Il cursore del flusso avanza a ogni giro: nuovo è ciò che è arrivato dal giro prima. Quello
    # di un giro interrotto prima della sua fine non conta (#1233).
    rm -f "$STATE/$CURSOR_NEXT"
    events=$(read_events)
    if [ $? -ne 0 ]; then
        [ "$STREAM_FAILED" = 1 ] \
            || say "avviso: non leggo il flusso degli eventi $STREAM (ACL di setup-supervisor.sh)" >&2
        STREAM_FAILED=1
        events=''
    else
        STREAM_FAILED=0
    fi
    service=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null)
    service=${service:-sconosciuto}
    last=$(cat "$STATE/service" 2>/dev/null || printf active)
    [ "$service" = "$last" ] || printf '%s\n' "$service" >"$STATE/service"
    daily=$(daily_check "$NOW")
    for role in $enabled; do
        if ! start=$(ops_rest_start "$role"); then
            # Il ruolo non è a riposo: il segnale di prima, se c'è, non serve più; resta la presa
            # in carico di una sveglia consegnata (#1217).
            [ -e "$REST_DIR/$role.wake" ] && rm -f "$REST_DIR/$role.wake" 2>/dev/null
            pending "$role" "$events" "$roles_off$pause$maintenance"
            continue
        fi
        # A riposo la sveglia l'ha rilanciata: la presa in carico di prima non serve più.
        drop_pending "$role"
        # Con i ruoli spenti (#748) nessuna sessione legge i segnali: nessuno, e i messaggi
        # restano nelle caselle fino alla ripresa.
        [ -n "$roles_off" ] && continue
        # Una volta per riposo: un segnale scritto dopo l'inizio c'è già.
        wake_at=$(ops_rest_wake "$role")
        [ -n "$wake_at" ] && [ "${wake_at%% *}" -ge "$start" ] && continue
        why=''
        box=$COORDINATION_DIR/to-$role
        count=$(find "$box" -mindepth 1 -maxdepth 1 -type f ! -name '.*' 2>/dev/null | wc -l)
        [ "$count" -gt 0 ] && why="casella: $count messaggi in $box"
        if [ -n "$maintenance" ]; then
            # La manutenzione dell'host (#705): solo la casella; i cambi della manutenzione li
            # vede role-wait.sh da sé.
            [ -n "$why" ] && wake "$role" "$why"
            continue
        fi
        if [ -n "$pause" ]; then
            # La pausa dell'operatore (#685): solo la casella e l'allarme.
            if [ -z "$why" ] && [ "$service" = active ] && [ "$service" != "$last" ]; then
                why="allarme: $SERVICE_NAME è di nuovo attivo durante la pausa dell'operatore, cominciata alle $(date -u -d "@$pause" +%Y-%m-%dT%H:%M:%SZ): non l'ha riavviato il resume dell'operatore"
            fi
            [ -n "$why" ] && wake "$role" "$why"
            continue
        fi
        if [ -z "$why" ] && [ -n "$events" ]; then
            while read -r _ at hhmm text; do
                [ "$at" -ge $((start - 1)) ] || continue
                if ops_role_event "$role" "$text"; then
                    why="evento: $hhmm $text"
                    break
                fi
            done <<<"$events"
        fi
        if [ -z "$why" ] && [ "$service" != active ] && [ "$service" != "$last" ]; then
            why="servizio: $SERVICE_NAME è $service"
        fi
        if [ -z "$why" ] && [ -f "$HOLD" ]; then
            text=$(head -c 300 "$HOLD" 2>/dev/null | head -n 1)
            why="lavoro: c'è lavoro con un ruolo a riposo, e devloop run non avvia un controllo di prontezza né un'implementazione finché i ruoli non escono dal riposo (${text:-lavoro})"
        fi
        if [ -z "$why" ] && [ -n "$daily" ] && [ "$start" -lt "$daily" ]; then
            why="controllo giornaliero delle $REST_DAILY_CHECK UTC"
        fi
        [ -n "$why" ] && wake "$role" "$why"
    done
    commit_cursor
}

# commit_cursor: il cursore del flusso letto in questo giro diventa quello della sentinella, ora
# che il giro ha usato i suoi eventi (#1233). Senza una lettura in questo giro non cambia nulla.
commit_cursor() {
    [ -e "$STATE/$CURSOR_NEXT" ] || return 0
    mv -f "$STATE/$CURSOR_NEXT" "$STATE/$CURSOR" \
        || say "errore: non aggiorno il cursore del flusso in $STATE: il giro dopo rilegge gli stessi eventi" >&2
}

notify --ready
say "sentinella dei ruoli a riposo del progetto $OPS_INSTANCE ($REPO): un giro ogni ${POLL}s"
while :; do
    notify WATCHDOG=1
    round
    [ "$ONCE" = 1 ] && exit 0
    sleep "$POLL"
done
