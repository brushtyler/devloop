#!/usr/bin/bash
# L'helper di root dei turni (ADR 0011, #742): avvia ogni turno delle CLI degli agent e il comando
# dei test in un'unità systemd temporanea, devloop-turn-<progetto>-<id>.service nella slice
# devloop-turns.slice, come l'utente degli agent. setup-agent-user.sh lo installa in TURN_HELPER
# (755, di root) sostituendo i segnaposto con i valori di params.env; il sudoers dell'utente
# degli agent lo concede all'utente devloop come root, senza SETENV.
#
# È l'unico punto che parla con il gestore di systemd, con argomenti chiusi:
#   start ID WORKTREE [--env NOME=VALORE]... -- COMANDO [ARG...]
#       ID: 12 cifre esadecimali; WORKTREE: una directory sotto $STATE_DIR/worktrees; NOME: della
#       lista ENV_NAMES (come ENV_NAMES di devloop/turnunit.py); COMANDO: una delle tre CLI di
#       ~/.local/bin dell'utente degli agent o /usr/bin/bash. Esce con il codice del comando, e
#       scrive per ultima su stderr la riga "devloop-turn-unit: unit=... result=... closed=...",
#       con Result=oom-kill anche "oom_limit=turn|turns|host|unknown" (oom_limit, #1174, #1233).
#   stop ID      ferma l'unità: ogni processo del suo cgroup riceve il segnale
#   status ID    stampa la riga dell'unità; 0 se è ferma con il cgroup vuoto, 1 altrimenti
#   sweep        ferma e toglie le unità del progetto rimaste, e i /tmp dei turni senza unità
#   plan ID WORKTREE ... -- COMANDO ...   come start, ma stampa il comando systemd-run (separato
#                                         da NUL) senza avviare nulla: per i test
#   oom-probe ID WORKTREE   la prova della memoria di check-host.sh, con un limite di prova fisso
# Utente, gruppo, limiti di memoria, slice, InaccessiblePaths= e le altre proprietà le fissa
# l'helper, dai parametri, mai dagli argomenti.
#
# L'unità non dipende dal servizio di devloop (#895): niente PartOf=, BindsTo= né ordinamenti.
# Uno stop del servizio (role disable/enable/switch, la manutenzione, la pausa) manda SIGTERM al
# solo dispatcher (KillMode=mixed), che aspetta la fine delle azioni in corso; con PartOf= lo
# stop arrivava subito anche ai turni, e la CLI finiva con 143. Le unità rimaste da un dispatcher
# ucciso le ferma lo sweep alla partenza di tick e run.

set -u
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH LC_ALL=C
umask 077

AGENT_USER='@AGENT_USER@'
AGENT_HOME='@AGENT_HOME@'
AGENT_PATH='@AGENT_PATH@'
STATE_PATH='@STATE_PATH@'
KEY_DIR='@DEVLOOP_KEY_DIR@'
INSTANCE='@OPS_INSTANCE@'
MEMORY_HIGH='@TURN_MEMORY_HIGH@'
MEMORY_MAX='@TURN_MEMORY_MAX@'
SWAP_MAX='@TURN_SWAP_MAX@'

PREFIX=devloop-turn-$INSTANCE-
SLICE=devloop-turns.slice
CGROUP=/sys/fs/cgroup/devloop.slice/$SLICE
MARKER=devloop-turn-unit:
STOP_TIMEOUT=10s
# La directory dei /tmp dei turni (D8): di root, 0700, nello state_dir.
TMP_NAME=turn-tmp
# Le voci della configurazione delle CLI (CLI_CONFIG di devloop/workspace.py), inaccessibili
# nell'unità nelle directory sopra il worktree.
CLI_CONFIG=(.claude .mcp.json CLAUDE.local.md .codex .gemini .agents .agent _agents _agent)
# Le variabili dell'ambiente isolato che passano all'unità (ENV_NAMES e ENV_PATTERNS di
# devloop/turnunit.py): l'ambiente di un'unità si legge con systemctl show, nessun segreto.
ENV_NAMES=(LANG LANGUAGE TZ TERM NO_COLOR GH_CONFIG_DIR GIT_ALLOW_PROTOCOL GIT_TERMINAL_PROMPT
           GIT_ASKPASS SSH_ASKPASS GIT_SSH_COMMAND GIT_CONFIG_COUNT DEVLOOP_APP_KEY_DIR
           PYTHONDONTWRITEBYTECODE BASH_DEFAULT_TIMEOUT_MS BASH_MAX_TIMEOUT_MS
           CLAUDE_CODE_DISABLE_AUTO_MEMORY DISABLE_AUTOUPDATER DEVLOOP_PREPARE_CACHE)

die() { printf 'turn-unit: %s\n' "$*" >&2; exit 2; }

valid_id() { [[ $1 =~ ^[0-9a-f]{12}$ ]] || die "id del turno non valido: '$1'"; }

env_allowed() {
    local name
    [[ $1 =~ ^LC_[A-Z]+$ || $1 =~ ^GIT_CONFIG_(KEY|VALUE)_[0-9]{1,3}$ ]] && return 0
    for name in "${ENV_NAMES[@]}"; do
        [ "$1" = "$name" ] && return 0
    done
    return 1
}

# quoted PATH: PATH come parola di una proprietà di systemd, fra virgolette, con '-' davanti
# (una voce che non esiste si ignora).
quoted() {
    local p=${1//\\/\\\\}
    p=${p//\"/\\\"}
    printf '"-%s"' "$p"
}

state_real() {
    [ -d "$STATE_PATH" ] && ! [ -L "$STATE_PATH" ] || die "$STATE_PATH non è una directory"
    realpath -e -- "$STATE_PATH" || die "$STATE_PATH non si risolve"
}

# plan_start ID WORKTREE [--env N=V]... -- COMANDO [ARG...]: compone UNIT, TMP_DIR e CMD.
plan_start() {
    [ $# -ge 4 ] || die 'start ID WORKTREE [--env NOME=VALORE]... -- COMANDO [ARG...]'
    local id=$1 workdir=$2 state worktrees group dir name entry p
    shift 2
    valid_id "$id"
    UNIT=$PREFIX$id.service
    state=$(state_real) || exit 2
    worktrees=$(realpath -e -- "$state/worktrees") || die 'la directory dei worktree non esiste'
    WORKDIR=$(realpath -e -- "$workdir" 2>/dev/null) || die "il worktree non esiste: '$workdir'"
    [[ $WORKDIR == "$worktrees"/* ]] && [ -d "$WORKDIR" ] \
        || die "il worktree non è una directory sotto \$STATE_DIR/worktrees: '$workdir'"
    group=$(id -gn -- "$AGENT_USER") || die "l'utente degli agent $AGENT_USER non esiste"
    local -a envs=()
    while [ $# -gt 0 ] && [ "$1" != -- ]; do
        [ "$1" = --env ] && [ $# -ge 2 ] || die "argomento non ammesso: '$1'"
        name=${2%%=*}
        [[ $2 == *=* ]] && env_allowed "$name" || die "variabile non ammessa: '$name'"
        [[ ${2#*=} != *[[:cntrl:]]* ]] || die "valore con caratteri di controllo: '$name'"
        envs+=("--setenv=$2")
        shift 2
    done
    [ "${1:-}" = -- ] && [ $# -ge 2 ] || die 'manca -- COMANDO'
    shift
    case $1 in
        "$AGENT_HOME/.local/bin/claude" | "$AGENT_HOME/.local/bin/codex" \
            | "$AGENT_HOME/.local/bin/agy" | /usr/bin/bash) ;;
        *) die "comando non ammesso: '$1'" ;;
    esac
    TMP_DIR=$state/$TMP_NAME/$UNIT
    # Le voci della configurazione delle CLI sopra il worktree, fino a /, e le voci dello
    # state_dir diverse dai worktree, dalla directory condivisa e dai /tmp dei turni, con la
    # key_dir di devloop: inaccessibili nell'unità, qualunque siano i permessi.
    local -a hidden=()
    dir=${WORKDIR%/*}
    while :; do
        for name in "${CLI_CONFIG[@]}"; do
            hidden+=(-p "InaccessiblePaths=$(quoted "${dir%/}/$name")")
        done
        [ -z "$dir" ] && break
        dir=${dir%/*}
    done
    for entry in "$state"/* "$state"/.[!.]* "$state"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        case ${entry##*/} in worktrees | agent-shared | "$TMP_NAME") continue ;; esac
        [[ $entry != *[[:cntrl:]]* ]] || die "una voce dello state_dir ha caratteri di controllo"
        hidden+=(-p "InaccessiblePaths=$(quoted "$entry")")
    done
    hidden+=(-p "InaccessiblePaths=$(quoted "$KEY_DIR")")
    [[ $TMP_DIR != *[[:space:]:\\]* ]] \
        || die "lo state_dir contiene spazi, ':' o '\\': i /tmp dei turni non si montano"
    # ProcSubset=all, non pid (#810): bwrap, la sandbox di codex, legge /proc/sys per il suo
    # namespace utente. I processi degli altri turni restano fuori dal /proc dell'unità per
    # PrivatePIDs=yes (ADR 0011, sezione 1.6).
    # Il /tmp e il /var/tmp del turno anche al loro percorso reale (#818): bwrap ricostruisce il
    # socket del demone di codex (/tmp/codex-daemon-<uid>) da quel percorso, e l'utente degli
    # agent non attraversa turn-tmp, di root e 0700. Nell'unità un tmpfs vuoto, di root e 0755,
    # copre turn-tmp: contiene solo i punti di montaggio del turno, nessun dato (il /tmp resta su
    # disco, D8), e le directory degli altri turni non ci sono. systemd risolve le sorgenti dei
    # bind fuori dai mount dell'unità, quindi il tmpfs non le copre.
    CMD=(systemd-run --quiet --wait --pipe --expand-environment=no --service-type=exec
         --unit="$UNIT" --slice="$SLICE" --uid="$AGENT_USER" --gid="$group"
         --working-directory="$WORKDIR"
         -p "Description=devloop turn $id"
         -p NoNewPrivileges=yes
         -p PrivatePIDs=yes -p ProtectProc=invisible -p ProcSubset=all
         -p PrivateIPC=yes -p TemporaryFileSystem=/dev/shm:mode=1777
         -p "BindPaths=$TMP_DIR/tmp:/tmp $TMP_DIR/var-tmp:/var/tmp"
         -p "TemporaryFileSystem=$state/$TMP_NAME:mode=0755"
         -p "BindPaths=$TMP_DIR/tmp:$TMP_DIR/tmp $TMP_DIR/var-tmp:$TMP_DIR/var-tmp"
         -p KillMode=control-group -p SendSIGKILL=yes -p "TimeoutStopSec=$STOP_TIMEOUT"
         -p MemoryAccounting=yes -p "MemoryHigh=$MEMORY_HIGH" -p "MemoryMax=$MEMORY_MAX"
         -p "MemorySwapMax=$SWAP_MAX" -p OOMPolicy=stop
         "${hidden[@]}"
         "--setenv=PATH=$AGENT_PATH" "--setenv=HOME=$AGENT_HOME"
         "--setenv=USER=$AGENT_USER" "--setenv=LOGNAME=$AGENT_USER"
         "${envs[@]}" -- "$@")
}

# open_tmp_root: la directory dei /tmp dei turni come directory corrente, verificata dopo
# esserci entrati: di root, 0700, non un link, al suo posto nello state_dir. Lo state_dir è
# dell'utente devloop: le operazioni dopo sono relative alla directory corrente, così una
# directory scambiata dopo il controllo non cambia dove l'helper crea o rimuove.
open_tmp_root() {
    local state root
    state=$(state_real) || exit 2
    root=$state/$TMP_NAME
    if ! [ -e "$root" ] && ! [ -L "$root" ]; then
        mkdir -m 0700 -- "$root" || die "non riesce a creare \$STATE_DIR/$TMP_NAME"
    fi
    cd -P -- "$root" 2>/dev/null || die "\$STATE_DIR/$TMP_NAME non si apre"
    [ "$(pwd -P)" = "$root" ] && [ "$(stat -c '%u %a' .)" = '0 700' ] \
        || die "\$STATE_DIR/$TMP_NAME non è una directory di root 0700 al suo posto"
}

# populated UNIT: il cgroup dell'unità ha ancora processi (anche nei sotto-cgroup).
populated() {
    local events=$CGROUP/$1/cgroup.events
    [ -d "$CGROUP/$1" ] || return 1
    ! grep -qx 'populated 0' "$events" 2>/dev/null
}

# outcome UNIT: "unit=... result=... closed=yes|no memory_max=...", fermando l'unità se è ancora
# attiva. closed=yes: l'unità è ferma (o non c'è più) e il suo cgroup è vuoto.
outcome() {
    local unit=$1 active result closed=no i
    active=$(systemctl show -P ActiveState -- "$unit" 2>/dev/null) || active=unknown
    case $active in
        inactive | failed | '') ;;
        *) systemctl stop -- "$unit" >/dev/null 2>&1
           active=$(systemctl show -P ActiveState -- "$unit" 2>/dev/null) || active=unknown ;;
    esac
    result=$(systemctl show -P Result -- "$unit" 2>/dev/null) || result=unknown
    for i in 1 2 3 4 5; do
        populated "$unit" || break
        sleep 1
    done
    case $active in
        inactive | failed) populated "$unit" || closed=yes ;;
    esac
    printf 'unit=%s result=%s closed=%s memory_max=%s' "$unit" "${result:-unknown}" "$closed" \
        "$MEMORY_MAX"
}

# oom_limit UNIT SINCE: il limite che ha fatto agire l'OOM killer su un processo dell'unità
# (#1174), dalla prima riga "oom-kill:" del log del kernel, dal secondo SINCE, il cui task_memcg è
# l'unità: turn, se il suo oom_memcg è l'unità (il MemoryMax= del turno, TURN_MEMORY_MAX); turns,
# se è la slice dei turni (il MemoryMax= comune, TURNS_MEMORY_MAX, ADR 0011, 2.2: il kernel ferma
# il turno con il processo più grande, anche se il limite lo ha fatto superare un altro); host,
# se la riga non ha oom_memcg ma global_oom, con constraint=CONSTRAINT_NONE (#1233): è finita la
# memoria dell'host intero, non un limite di un cgroup; unknown senza una riga dell'unità, con un
# altro limite (un'altra slice, un cpuset, una policy della memoria) o con un log che non si
# legge. Mai dalla sola coincidenza dei tempi: conta solo la riga il cui task_memcg è l'unità. Il
# journal scrive il log del kernel poco dopo: fino a tre letture, a un secondo l'una dall'altra.
# La riga resta nel journal dell'host: nel risultato va solo la parola.
oom_limit() {
    local unit=$1 since=$(($2 - 1)) rel=${CGROUP#/sys/fs/cgroup} line='' memcg='' i
    for i in 1 2 3; do
        line=$(journalctl -k -q -o cat --no-pager --since="@$since" 2>/dev/null \
            | grep -F -m 1 -e "task_memcg=$rel/$unit," -e "task_memcg=$rel/$unit/")
        [ -n "$line" ] && break
        [ "$i" -lt 3 ] && sleep 1
    done
    if [[ $line == *,oom_memcg=* ]]; then
        memcg=${line#*,oom_memcg=}
        memcg=${memcg%%,*}
    fi
    if [ -n "$memcg" ] && { [ "$memcg" = "$rel/$unit" ] || [[ $memcg == "$rel/$unit"/* ]]; }; then
        printf turn
    elif [ -n "$memcg" ] && [ "$memcg" = "$rel" ]; then
        printf turns
    elif [ -z "$memcg" ] && [[ $line == *oom-kill:constraint=CONSTRAINT_NONE,* ]] \
        && [[ $line == *,global_oom,task_memcg=* ]]; then
        printf host
    else
        printf unknown
    fi
}

remove_tmp() {
    # Relativo alla directory corrente, quella dei /tmp dei turni (open_tmp_root).
    [ -e "./$1" ] || [ -L "./$1" ] || return 0
    rm -r -f --one-file-system -- "./$1"
}

cmd_start() {
    plan_start "$@"
    open_tmp_root
    # Una directory del turno rimasta (un id ripetuto) si toglie prima.
    remove_tmp "$UNIT"
    mkdir -m 0700 -- "$UNIT" "$UNIT/tmp" "$UNIT/var-tmp" \
        || die "non riesce a creare il /tmp del turno"
    chown -h -- "$AGENT_USER:$(id -gn -- "$AGENT_USER")" "$UNIT/tmp" "$UNIT/var-tmp" \
        || die "non riesce a dare il /tmp del turno all'utente degli agent"
    local status line pid since
    since=$(date +%s)
    # Il turno finisce anche se l'helper riceve un segnale: l'unità si ferma, il /tmp si toglie.
    # systemd-run gira in background (con lo stdin del turno: <&0), perché wait si interrompe
    # al segnale, e poi si aspetta di nuovo fino alla sua fine.
    trap 'systemctl stop -- "$UNIT" >/dev/null 2>&1' HUP INT TERM
    "${CMD[@]}" <&0 &
    pid=$!
    while :; do
        wait "$pid"
        status=$?
        kill -0 "$pid" 2>/dev/null || break
    done
    trap - HUP INT TERM
    line=$(outcome "$UNIT")
    [[ $line == *' result=oom-kill '* ]] && line+=" oom_limit=$(oom_limit "$UNIT" "$since")"
    systemctl reset-failed -- "$UNIT" >/dev/null 2>&1
    remove_tmp "$UNIT"
    printf '\n%s %s\n' "$MARKER" "$line" >&2
    exit "$status"
}

cmd_stop() {
    [ $# -eq 1 ] || die 'stop ID'
    valid_id "$1"
    systemctl stop -- "$PREFIX$1.service" >/dev/null 2>&1
    exit 0
}

cmd_status() {
    [ $# -eq 1 ] || die 'status ID'
    valid_id "$1"
    local line
    line=$(outcome "$PREFIX$1.service")
    printf '%s %s\n' "$MARKER" "$line"
    [[ $line == *' closed=yes '* ]]
}

cmd_sweep() {
    [ $# -eq 0 ] || die 'sweep'
    local unit _ failed=0 line active listing code
    # L'elenco si legge prima, con il suo esito: un gestore che non risponde non è un elenco
    # vuoto, e senza l'elenco nessuna unità rimasta è provata ferma (ADR 0011, 1.3).
    listing=$(systemctl list-units --all --plain --no-legend --no-pager --type=service \
        -- "$PREFIX*.service" 2>/dev/null)
    code=$?
    if [ "$code" -ne 0 ]; then
        printf "turn-unit: systemctl list-units non elenca le unità del progetto (uscita %s)\n" \
            "$code" >&2
        exit 1
    fi
    while read -r unit _; do
        [[ $unit == "$PREFIX"*.service ]] || continue
        line=$(outcome "$unit")
        systemctl reset-failed -- "$unit" >/dev/null 2>&1
        printf '%s %s swept=yes\n' "$MARKER" "$line"
        [[ $line == *' closed=yes '* ]] || failed=1
    done <<< "$listing"
    open_tmp_root
    for unit in "$PREFIX"*.service; do
        [ -e "$unit" ] || [ -L "$unit" ] || continue
        active=$(systemctl show -P ActiveState -- "$unit" 2>/dev/null) || active=unknown
        case $active in
            inactive | failed)
                remove_tmp "$unit" && printf '%s unit=%s tmp=removed\n' "$MARKER" "$unit" ;;
        esac
    done
    exit "$failed"
}

cmd_plan() {
    plan_start "$@"
    printf '%s\0' "${CMD[@]}"
}

# oom-probe ID WORKTREE: la prova della memoria di check-host.sh (ADR 0011, passo 3.7): come
# start, con un limite di prova fisso, piccolo, al posto di quelli dei parametri, e un comando
# fisso che lo supera. Così la prova non occupa la memoria dell'host.
cmd_oom_probe() {
    [ $# -eq 2 ] || die 'oom-probe ID WORKTREE'
    MEMORY_HIGH=infinity
    MEMORY_MAX=64M
    SWAP_MAX=0
    cmd_start "$1" "$2" -- /usr/bin/bash -c \
        'x=$(head -c 268435456 /dev/zero | tr "\0" x); echo "${#x}"'
}

[ $# -ge 1 ] || die 'start|stop|status|sweep|plan|oom-probe ...'
action=$1
shift
case $action in
    start) cmd_start "$@" ;;
    stop) cmd_stop "$@" ;;
    status) cmd_status "$@" ;;
    sweep) cmd_sweep "$@" ;;
    plan) cmd_plan "$@" ;;
    oom-probe) cmd_oom_probe "$@" ;;
    *) die "azione non ammessa: '$action'" ;;
esac
