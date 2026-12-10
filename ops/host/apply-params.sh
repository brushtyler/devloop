#!/usr/bin/env bash
# Applica un parametro cambiato senza rieseguire i setup (#740). Rigenera solo i file installati
# che dipendono dai parametri (ops_param_files: il file del progetto del comando devloop, l'unità
# del servizio o la sua drop-in, i sudoers del progetto, le copie di root dei parametri), ciascuno
# dal modello della revisione da cui era stato installato, quella del registro dell'installazione
# (INSTALL_RECORD), non dal checkout da cui gira: nessun altro file torna indietro o va avanti.
#
# Si ferma prima di scrivere, senza cambiare nulla, se un parametro cambiato non è fra quelli che
# cambiano solo il contenuto dei file (APPLY_PARAMS_ALLOWED): un cambio di destinazioni, utenti o
# percorsi vuole uno spostamento, una rimozione o un'altra migrazione, che questo script non fa;
# se un file non ha la revisione nel registro, se è cambiato dopo l'installazione, o se il suo
# modello, con i parametri precedenti, non lo riproduce.
#
# Con --adopt registra la revisione di un file installato prima del registro, senza reinstallarlo:
# l'operatore dà la revisione e i parametri con cui era stato installato, e lo script la registra
# solo se il modello di quella revisione, con quei parametri, riproduce il file byte per byte.
# Non scrive segreti e non riavvia nulla: dice cosa riavviare.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

# I parametri che cambiano solo il contenuto dei file che lo script rigenera, mai una
# destinazione, un utente, un percorso dell'installazione o un'altra azione dei setup.
APPLY_PARAMS_ALLOWED='DEVLOOP_PATH AGENT_PATH MAINTENANCE_TIMEOUT MAINTENANCE_ACK_TIMEOUT ROLES_CHECKOUT ROLE_WAIT_PERIOD REST_DAILY_CHECK REST_WAKE_TIMEOUT REST_MAILBOX_AGE MAILBOX_DONE_DAYS TURN_MEMORY_HIGH TURN_MEMORY_MAX TURN_SWAP_MAX TURNS_MEMORY_MAX'
# I parametri del coordinatore ritirato (ADR 0013, passo 5, #966, #994): nessuno script li legge
# più, e toglierli dai parametri non cambia nessun file. Un loro cambio non conta.
APPLY_PARAMS_RETIRED='COORDINATOR_USER COORDINATOR_OPS_DIR COORDINATOR_WAIT_PERIOD EVENTS_STALE_AFTER COORDINATOR_HOME COORDINATOR_CLONE COORDINATOR_KEY_DIR COORDINATOR_KEYS COORDINATOR_SUDOERS_FILE COORDINATOR_SOURCE_CLONE'

usage() {
    say "Uso: sudo bash $0 --params NUOVI --previous PRECEDENTI [--dry-run] [--yes]"
    say "     sudo bash $0 --params PARAMETRI --adopt FILE --revision REVISIONE [--dry-run] [--yes]"
    say
    say '  --previous FILE    i parametri con cui sono installati i file, in una copia a parte che'
    say '                     resta per il rollback (non una copia di root params.env, che lo'
    say '                     script sostituisce): rigenera i file che dipendono dai parametri,'
    say '                     con i parametri di --params, dalla revisione registrata'
    say '  --adopt FILE       registra la revisione di FILE, già installato, senza reinstallarlo:'
    say '                     con --revision, il commit da cui era stato installato, e con i'
    say '                     parametri di --params, quelli con cui era stato installato'
    say '  --revision REV     il commit di --adopt, nel checkout da cui gira lo script'
    say
    say "  Parametri che si applicano: $APPLY_PARAMS_ALLOWED"
    say "$OPS_COMMON_HELP"
}

PREVIOUS=''
ADOPT=''
REVISION=''
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --previous) [ $# -ge 2 ] || die '--previous vuole un file'; PREVIOUS=$2; shift 2 ;;
        --adopt) [ $# -ge 2 ] || die '--adopt vuole un file'; ADOPT=$2; shift 2 ;;
        --revision) [ $# -ge 2 ] || die '--revision vuole un commit'; REVISION=$2; shift 2 ;;
        *) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
    esac
done
if [ -n "$ADOPT" ]; then
    [ -n "$REVISION" ] || die '--adopt vuole --revision: la revisione da cui il file era stato installato'
    [ -z "$PREVIOUS" ] || die '--adopt e --previous non vanno insieme: prima si adottano i file, poi si applicano i parametri'
else
    [ -z "$REVISION" ] || die '--revision vale solo con --adopt'
    [ -n "$PREVIOUS" ] || die '--previous vuole il file dei parametri con cui sono installati i file (vedi --help)'
    [ -f "$PREVIOUS" ] || die "manca $PREVIOUS"
    PREVIOUS=$(cd "$(dirname "$PREVIOUS")" && pwd)/$(basename "$PREVIOUS")
fi

OPS_DEFER_ROLE_USERS=1
ops_load_params
ops_check_platform
require_root
PARAMS_FILE=$(cd "$(dirname "$PARAMS_FILE")" && pwd)/$(basename "$PARAMS_FILE")

WORK=$(mktemp -d) || die 'non riesce a creare una directory temporanea'
trap 'rm -rf "$WORK"' EXIT

# _clean_lib PARAMETRI COMANDO: in una bash con l'ambiente pulito (i parametri già letti qui non
# fanno da default a quelli di PARAMETRI), lib.sh, i parametri PARAMETRI e poi COMANDO.
_clean_lib() {
    env -i PATH="$PATH" LC_ALL=C.UTF-8 OPS_DEFER_ROLE_USERS=1 \
        bash -c '. "$1"; PARAMS_FILE=$2; shift 2; eval "$1"' _ "$OPS_DIR/lib.sh" "$@" </dev/null
}

# params_values PARAMETRI: i valori risolti (ops_load_params) dei PARAMETRI, NOME=valore, uno per
# riga, ordinati: le variabili che ops_load_params definisce o completa.
params_values() {
    # shellcheck disable=SC2016  # si espande nella bash pulita
    _clean_lib "$1" 'before=$(compgen -v | sort)
ops_load_params >/dev/null
for name in $(comm -13 <(printf "%s\n" "$before") <(compgen -v | sort)); do
    case $name in BASH_* | FUNCNAME | PIPESTATUS | _ | before | name) continue ;; esac
    printf "%s=%q\n" "$name" "${!name}"
done'
}

# render_with PARAMETRI MODELLO: MODELLO con i segnaposto dei PARAMETRI (render di lib.sh).
render_with() {
    # shellcheck disable=SC2016  # si espande nella bash pulita
    _clean_lib "$1" 'ops_load_params >/dev/null; render "$2"' "$2"
}

# template_at REVISIONE ORIGINE: il file ORIGINE della REVISIONE del checkout, in un file
# temporaneo di cui stampa il percorso.
template_at() {
    local out
    out=$(mktemp "$WORK/template.XXXXXX")
    ops_git cat-file blob "$1:$2" >"$out" || return 1
    printf '%s' "$out"
}

# sum FILE: lo sha256 di FILE.
sum() {
    local value
    value=$(sha256sum <"$1") || return 1
    printf '%s' "${value%% *}"
}

# entry FILE: la riga di ops_param_files per FILE; 1 se FILE non è fra quelli.
entry() {
    ops_param_files | awk -F '\t' -v dest="$1" '$1 == dest { print; found = 1 } END { exit !found }'
}

# visudo_ok FILE: visudo accetta FILE come sudoers (con --dry-run non si controlla).
visudo_ok() {
    [ "$DRY_RUN" = 1 ] || visudo -cf "$1" >/dev/null
}

if [ -n "$ADOPT" ]; then
    step "Adozione di $ADOPT alla revisione $REVISION (#740)"
    line=$(entry "$ADOPT") \
        || die "$ADOPT non è un file che dipende dai parametri di $PARAMS_FILE: $(ops_param_files | cut -f 1 | tr '\n' ' ')"
    source=$(printf '%s' "$line" | cut -f 3)
    [ "$source" != params ] \
        || die "$ADOPT è una copia dei parametri: non viene da una revisione, e non serve adottarla"
    [ -f "$ADOPT" ] && ! [ -L "$ADOPT" ] || die "$ADOPT non esiste o è un link: niente registrato"
    commit=$(ops_git rev-parse --verify --quiet "$REVISION^{commit}") \
        || die "$REVISION non è un commit del checkout $(cd "$OPS_DIR/.." && pwd) (git fetch?): niente registrato"
    template=$(template_at "$commit" "$source") \
        || die "$source non c'è alla revisione $commit: niente registrato"
    render_with "$PARAMS_FILE" "$template" >"$WORK/adopted" \
        || die "il modello $source di $commit non si compone con $PARAMS_FILE: niente registrato"
    cmp -s "$ADOPT" "$WORK/adopted" \
        || die "$source della revisione $commit con i parametri $PARAMS_FILE non riproduce $ADOPT: niente registrato (un'altra revisione, o altri parametri)"
    ok "$source della revisione $commit con $PARAMS_FILE riproduce $ADOPT"
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] registrerebbe in $INSTALL_RECORD: $ADOPT alla revisione $commit, da $source"
        step 'Fatto (--dry-run: niente registrato)'
        exit 0
    fi
    confirm "Registrare $ADOPT alla revisione $commit?" || die "interrotto dall'operatore: niente registrato"
    ops_record "$ADOPT" "$source" "$commit"
    ok "registrato in $INSTALL_RECORD: $ADOPT alla revisione $commit"
    step 'Fatto'
    exit 0
fi

# I parametri precedenti restano dopo la scrittura, per il rollback: non possono essere una delle
# copie di root che lo script sostituisce con i parametri nuovi (né un link o un hard link a una).
while IFS=$'\t' read -r dest _ source; do
    [ "$source" = params ] && [ -e "$dest" ] || continue
    ! [ "$PREVIOUS" -ef "$dest" ] \
        || die "--previous $PREVIOUS è $dest, che lo script sostituisce con i parametri nuovi: il rollback non avrebbe più i parametri di prima. Usare una copia a parte (cp $dest <copia>; --previous <copia>): niente cambiato"
done < <(ops_param_files)

step "Parametri cambiati: da $PREVIOUS a $PARAMS_FILE"
params_values "$PREVIOUS" >"$WORK/previous" || die "non riesco a leggere i parametri $PREVIOUS"
params_values "$PARAMS_FILE" >"$WORK/new" || die "non riesco a leggere i parametri $PARAMS_FILE"
changed=$(diff "$WORK/previous" "$WORK/new" | sed -n 's/^[<>] \([A-Za-z_][A-Za-z0-9_]*\)=.*/\1/p' \
    | sort -u | grep -vxF PARAMS_FILE || true)
if [ -z "$changed" ]; then
    ok 'nessun parametro cambiato: niente da fare'
    step 'Fatto'
    exit 0
fi
refused=()
for name in $changed; do
    if [[ " $APPLY_PARAMS_ALLOWED " == *" $name "* ]]; then
        ok "$name cambiato"
    elif [[ " $APPLY_PARAMS_RETIRED " == *" $name "* ]]; then
        ok "$name cambiato: è del coordinatore ritirato, nessuno lo legge più"
    else
        refused+=("$name")
    fi
done
[ ${#refused[@]} -eq 0 ] \
    || die "cambiano ${refused[*]}: destinazioni, utenti o percorsi dell'installazione, che vogliono uno spostamento, una rimozione o un'altra migrazione (ops/host/migrate.md, «Applicare un parametro cambiato (#740)»); questo script cambia solo il contenuto dei file, per $APPLY_PARAMS_ALLOWED: niente cambiato"

step 'File che dipendono dai parametri'
# Tutte le verifiche prima di scrivere: un file che non si può rigenerare ferma tutto.
dests=()
modes=()
sources=()
revisions=()
contents=()
problems=0
while IFS=$'\t' read -r dest mode source; do
    if ! [ -e "$dest" ] && ! [ -L "$dest" ]; then
        ok "$dest non è installato: niente da fare"
        continue
    fi
    if ! [ -f "$dest" ] || [ -L "$dest" ]; then
        fail "$dest non è un file regolare"
        problems=$((problems + 1))
        continue
    fi
    if [ "$source" = params ]; then
        # Le copie di root dei parametri: il file dei parametri precedenti, byte per byte.
        if ! cmp -s "$dest" "$PREVIOUS"; then
            fail "$dest non è il file dei parametri precedenti $PREVIOUS: non lo sostituisco"
            problems=$((problems + 1))
            continue
        fi
        if cmp -s "$dest" "$PARAMS_FILE"; then
            ok "$dest ha già i parametri nuovi"
            continue
        fi
        dests+=("$dest"); modes+=("$mode"); sources+=(params); revisions+=(-)
        contents+=("$PARAMS_FILE")
        ok "$dest: la copia dei parametri nuovi"
        continue
    fi
    if ! record=$(ops_record_lookup "$dest"); then
        fail "$dest non ha la revisione nel registro $INSTALL_RECORD: adottarlo prima con --adopt (ops/host/migrate.md, «Applicare un parametro cambiato (#740)»)"
        problems=$((problems + 1))
        continue
    fi
    revision=$(printf '%s' "$record" | cut -f 2)
    recorded_source=$(printf '%s' "$record" | cut -f 3)
    recorded_sum=$(printf '%s' "$record" | cut -f 4)
    if [ "$revision" = - ] || [ -z "$revision" ]; then
        fail "$dest è stato installato da un checkout con $recorded_source cambiato o non versionato: la revisione non si sa; adottarlo con --adopt, o rieseguire il setup che lo installa"
        problems=$((problems + 1))
        continue
    fi
    if [ "$recorded_source" != "$source" ]; then
        fail "$dest è registrato da $recorded_source, non da $source"
        problems=$((problems + 1))
        continue
    fi
    if [ "$(sum "$dest")" != "$recorded_sum" ]; then
        fail "$dest è cambiato dopo l'installazione registrata (revisione $revision): non lo sovrascrivo"
        problems=$((problems + 1))
        continue
    fi
    if ! template=$(template_at "$revision" "$source"); then
        fail "$source della revisione $revision non c'è nel checkout $(cd "$OPS_DIR/.." && pwd) (git fetch?)"
        problems=$((problems + 1))
        continue
    fi
    if ! render_with "$PREVIOUS" "$template" >"$WORK/old" || ! cmp -s "$dest" "$WORK/old"; then
        fail "$source della revisione $revision con i parametri precedenti $PREVIOUS non riproduce $dest: i parametri precedenti non sono quelli installati"
        problems=$((problems + 1))
        continue
    fi
    new=$(mktemp "$WORK/new.XXXXXX")
    if ! render_with "$PARAMS_FILE" "$template" >"$new"; then
        fail "$source della revisione $revision non si compone con $PARAMS_FILE"
        problems=$((problems + 1))
        continue
    fi
    if cmp -s "$dest" "$new"; then
        ok "$dest non cambia con i parametri nuovi"
        continue
    fi
    if [ "$mode" = 440 ] && ! visudo_ok "$new"; then
        fail "visudo rifiuta $dest con i parametri nuovi"
        problems=$((problems + 1))
        continue
    fi
    dests+=("$dest"); modes+=("$mode"); sources+=("$source"); revisions+=("$revision")
    contents+=("$new")
    ok "$dest: da $source della revisione $revision, con i parametri nuovi"
done < <(ops_param_files)
[ "$problems" = 0 ] || die "$problems file non si possono rigenerare: niente cambiato"

if [ ${#dests[@]} -eq 0 ]; then
    ok 'nessun file cambia con i parametri nuovi'
    step 'Fatto'
    exit 0
fi

step "Scrittura di ${#dests[@]} file"
if [ "$DRY_RUN" != 1 ]; then
    confirm "Riscrivere ${#dests[@]} file per $REPO con i parametri $PARAMS_FILE?" \
        || die "interrotto dall'operatore: niente cambiato"
fi
unit_changed=0
sentinel_changed=0
for i in "${!dests[@]}"; do
    dest=${dests[$i]}
    if [ "${sources[$i]}" = params ]; then
        if [ "$DRY_RUN" = 1 ]; then
            say "  [dry-run] copierebbe $PARAMS_FILE in $dest (mode 644, proprietario root)"
        else
            ops_copy_file "$PARAMS_FILE" "$dest"
        fi
        [ "$dest" != "$WATCHDOG_OPS_DIR/params.env" ] || sentinel_changed=1
        continue
    fi
    put_file "$dest" "${modes[$i]}" root "$(<"${contents[$i]}")" "${sources[$i]}" \
        "${revisions[$i]}" || true
    case $dest in "$SYSTEMD_DIR"/*) unit_changed=1 ;; esac
done
if [ "$unit_changed" = 1 ]; then
    run systemctl daemon-reload
    todo "riavviare il servizio, che legge l'unità nuova solo all'avvio: systemctl restart $SERVICE_NAME (dentro una manutenzione, la riavvia maintenance end)"
fi
if [ "$sentinel_changed" = 1 ] && [ -f "$SENTINEL_DROPIN" ]; then
    todo "riavviare la sentinella dei ruoli, che legge i parametri solo all'avvio: systemctl restart $SENTINEL_UNIT.service"
fi
step 'Fatto'
