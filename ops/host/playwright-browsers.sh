#!/usr/bin/env bash
# Installa per l'utente degli agent i browser di Playwright di [playwright] browsers (#1065), nella
# sua cache di Playwright (~/.cache/ms-playwright di AGENT_HOME, dove li cerca un turno, che ha
# quella HOME), alla versione di playwright-core del package-lock.json del ramo principale:
# quello di refs/remotes/origin/DEFAULT_BRANCH del clone di devloop, che devloop aggiorna a ogni
# fetch, letto come DEVLOOP_USER, senza rete. Gli agent girano senza rete, e i browser Playwright
# li scarica a parte: nel turno non si possono installare.
# Lo esegue come root l'agent dell'host, o l'operatore, con la procedura di ops/host/migrate.md,
# «I browser di Playwright dell'utente degli agent (#1065)»: la prima volta e quando check-host.sh
# segnala che il lockfile chiede un'altra versione. Con l'opzione spenta (il default) non fa nulla.
# I passi, come AGENT_USER, con AGENT_PATH, la rete dell'host e la HOME dell'utente:
# - npx --yes playwright@<versione> install <browser...>, che scarica i browser;
# - npx --yes playwright@<versione> install --dry-run <browser...>, che nomina le directory della
#   cache (le revisioni) di quella versione, scritte con la versione nel registro
#   ~/.cache/devloop-playwright.json, che check-host.sh confronta con il lockfile.
# La versione e il registro li calcola ops/host/playwright-browsers.py, lo stesso di check-host.sh:
# mai latest, e il lockfile deve avere una sola versione esatta di playwright-core.
# --dry-run: legge l'opzione e il lockfile e stampa, senza eseguirli, i comandi come AGENT_USER.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

usage() {
    say "Uso: sudo bash $0 --params FILE [--dry-run]"
    say
    say '  installa per l'"'"'utente degli agent i browser di Playwright di [playwright] browsers,'
    say '  alla versione di playwright-core del package-lock.json del ramo principale'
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
HELPER=$OPS_DIR/host/playwright-browsers.py
cd / || exit 1

step "Browser di Playwright di [playwright] browsers per $AGENT_USER (#1065)"
browsers=$(python3 -I -B "$HELPER" option "$STATE_PATH/project.toml" "$STATE_PATH/config.local.toml") \
    || die "[playwright] browsers non si legge dal file del progetto o dall'overlay"
if [ -z "$browsers" ]; then
    say "  [playwright] browsers è spenta (il default): nessun browser da installare"
    exit 0
fi
read -ra wanted <<<"$browsers"
user_exists "$AGENT_USER" || die "$AGENT_USER non esiste (setup-agent-user.sh)"
ok "browser richiesti: ${wanted[*]}"

step "Versione di playwright-core nel package-lock.json di origin/$DEFAULT_BRANCH"
# Il lockfile del ramo principale, come DEVLOOP_USER, che possiede il clone: git non legge come
# root un repository di un altro utente, e nulla si scrive nel clone. Si legge anche con --dry-run.
lock_cmd=(env GIT_OPTIONAL_LOCKS=0 /usr/bin/git -C "$DEVLOOP_CLONE" cat-file blob
          "refs/remotes/origin/$DEFAULT_BRANCH:package-lock.json")
[ "$(id -un)" = "$DEVLOOP_USER" ] || lock_cmd=(sudo -u "$DEVLOOP_USER" -H -- "${lock_cmd[@]}")
lockfile=$("${lock_cmd[@]}" 2>/dev/null) \
    || die "package-lock.json non si legge da origin/$DEFAULT_BRANCH di $DEVLOOP_CLONE: con [playwright] browsers è un errore"
version=$(printf '%s\n' "$lockfile" | python3 -I -B "$HELPER" version) \
    || die "nessuna versione di playwright-core da installare: nulla è stato installato"
ok "playwright-core $version"

step "Installazione nella cache di Playwright di $AGENT_USER"
cache=$AGENT_HOME/.cache/ms-playwright
registry=$AGENT_HOME/.cache/devloop-playwright.json
as_agent=(sudo -u "$AGENT_USER" -H -- env -u PLAYWRIGHT_BROWSERS_PATH -u XDG_CACHE_HOME
          PATH="$AGENT_PATH")
run "${as_agent[@]}" npx --yes "playwright@$version" install "${wanted[@]}" \
    || die "npx playwright@$version install ${wanted[*]} non è riuscito"
if [ "$DRY_RUN" = 1 ]; then
    run "${as_agent[@]}" npx --yes "playwright@$version" install --dry-run "${wanted[@]}"
    say "  [dry-run] il registro $registry, con la versione e le directory nominate dal comando qui sopra"
    step 'Esito'
    say '  fatto (--dry-run: niente installato)'
    exit 0
fi
dry=$("${as_agent[@]}" npx --yes "playwright@$version" install --dry-run "${wanted[@]}") \
    || die "npx playwright@$version install --dry-run non è riuscito: il registro non si scrive"
content=$(printf '%s\n' "$dry" | python3 -I -B "$HELPER" record "$cache" "$version" "${wanted[@]}") \
    || die "le directory dei browser non si ricavano: il registro non si scrive"
# Il registro lo scrive l'utente degli agent, nella sua cache, come i browser: nessun file di root
# nella sua home.
printf '%s\n' "$content" | sudo -u "$AGENT_USER" -H -- tee -- "$registry" >/dev/null \
    || die "il registro $registry non si scrive"
ok "registro scritto: $registry"

step 'Verifica, come check-host.sh'
verdicts=$(printf '%s\n' "$lockfile" \
    | python3 -I -B "$HELPER" check "$registry" "$cache" "${wanted[@]}") \
    || die 'la verifica non si esegue'
while IFS=$'\t' read -r verdict text; do
    case $verdict in
        ok) ok "$text" ;;
        *) fail "$text" ;;
    esac
done <<<"$verdicts"

step 'Esito'
if [ "$FAILURES" -gt 0 ]; then
    say "  $FAILURES errori"
    exit 1
fi
say '  fatto: resta la prova di avvio headless di ops/host/migrate.md'
