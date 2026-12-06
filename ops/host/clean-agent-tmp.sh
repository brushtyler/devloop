#!/usr/bin/env bash
# Toglie dal /tmp condiviso dell'host le cache che i turni dell'utente degli agent e i loro test vi
# hanno lasciato (#787): le directory jest_* (la cache di Jest) e *-compile-cache* (le cache di
# compilazione di Node e V8) direttamente sotto /tmp, di AGENT_USER (AGENT_TMP_CACHES di
# ops/lib.sh). Nient'altro: non segue link, non tocca le voci di altri utenti né le altre di
# AGENT_USER, che check-host.sh segnala e l'operatore valuta.
# Lo esegue come root l'agent dell'host su richiesta dell'operatore, o l'operatore, con la
# procedura di ops/host/migrate.md, «Il /tmp condiviso e le cache degli agent (#787)»: nessuna
# automazione periodica. Prima di togliere qualcosa accerta che:
# - il progetto sia nella manutenzione dell'host (devloop --project <progetto> maintenance start);
# - il servizio del progetto sia fermo (inactive o failed);
# - nessun processo di AGENT_USER sia in corso: nessun turno, nessun comando dei test.
# AGENT_USER è di un solo progetto (ops_load_params si ferma se un'altra installazione dell'host lo
# usa), quindi la manutenzione e il servizio fermo di questo progetto bastano. Se una condizione
# manca o non si accerta si ferma con 1, senza togliere nulla.
# --dry-run: verifica le condizioni ed elenca le directory che toglierebbe, senza toglierne.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

usage() {
    say "Uso: sudo bash $0 --params FILE [--dry-run]"
    say
    say "  toglie da $SHARED_TMP le directory ${AGENT_TMP_CACHES[*]} dell'utente degli agent,"
    say '  con il progetto in manutenzione, il servizio fermo e nessun processo di quell'"'"'utente'
    say "$OPS_COMMON_HELP"
}

while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        *) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
    esac
done

ops_load_params
ops_check_platform
require_root
cd / || exit 1

step "Condizioni: manutenzione, servizio fermo, nessun processo di $AGENT_USER (#787)"
maintenance=$(ops_maintenance) || maintenance=''
if [ -n "$maintenance" ]; then
    ok "in manutenzione $(ops_maintenance_text "$maintenance")"
else
    fail "il progetto non è nella manutenzione dell'host: aprirla prima con devloop --project <progetto> maintenance start"
fi
state=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null) || true
case $state in
    inactive | failed) ok "$SERVICE_NAME è fermo ($state)" ;;
    *) fail "$SERVICE_NAME non è fermo (${state:-sconosciuto})" ;;
esac
if ! user_exists "$AGENT_USER"; then
    fail "$AGENT_USER non esiste: le sue directory in $SHARED_TMP non si distinguono"
else
    found=0
    pgrep -u "$AGENT_USER" >/dev/null 2>&1 || found=$?
    case $found in
        1) ok "nessun processo di $AGENT_USER in corso" ;;
        0) fail "processi di $AGENT_USER in corso (pgrep -u $AGENT_USER): un turno o un comando dei test; riprovare quando sono finiti" ;;
        *) fail "i processi di $AGENT_USER non si leggono (pgrep)" ;;
    esac
fi
if [ "$FAILURES" -gt 0 ]; then
    [ "$DRY_RUN" = 1 ] || die "condizioni non accertate ($FAILURES): nulla è stato tolto"
    say "  (--dry-run) condizioni non accertate ($FAILURES): senza --dry-run si fermerebbe qui"
fi

step "Cache di $AGENT_USER in $SHARED_TMP: ${AGENT_TMP_CACHES[*]}"
if ! user_exists "$AGENT_USER"; then
    say "  nessuna: $AGENT_USER non esiste"
elif ! mapfile -d '' caches < <(shared_tmp_dirs "$AGENT_USER") || ! wait "$!"; then
    die "le directory di $AGENT_USER in $SHARED_TMP non si leggono (find): nulla è stato tolto"
elif [ "${#caches[@]}" = 0 ]; then
    ok "nessuna cache di $AGENT_USER in $SHARED_TMP"
else
    # Le voci restano delimitate da NUL fino a rm: un nome con un a capo è una voce sola, non
    # anche un percorso relativo a / (R2-1 della PR #868). Ognuna si verifica di nuovo prima di
    # toglierla: una cache direttamente sotto SHARED_TMP, una directory e non un link, di
    # AGENT_USER. rm -rf toglie i link che trova dentro, non ciò a cui portano, e
    # --one-file-system non scende in un altro filesystem montato lì sotto.
    for entry in "${caches[@]}"; do
        shown=$(shared_tmp_shown "$entry")
        if ! shared_tmp_is_cache "$AGENT_USER" "$entry"; then
            fail "$shown non è più una cache di $AGENT_USER direttamente sotto $SHARED_TMP (una directory, non un link): non si toglie"
            continue
        fi
        shared_tmp_path "$entry"
        run rm -rf --one-file-system -- "$SHARED_TMP_PATH" || fail "$shown non si toglie del tutto"
    done
fi
usage_after=$(shared_tmp_usage) && say "  $SHARED_TMP: ${usage_after% *}, occupazione ${usage_after##* }%"

step 'Esito'
if [ "$FAILURES" -gt 0 ]; then
    say "  $FAILURES errori"
    exit 1
fi
if [ "$DRY_RUN" = 1 ]; then
    say '  fatto (--dry-run: niente tolto)'
else
    say '  fatto'
fi
