#!/usr/bin/env bash
# Verifica l'installazione di devloop e del supervisore: DEVLOOP_PATH e AGENT_PATH con sole
# directory assolute, nei parametri e nei file installati (#738), il git che il servizio trova con
# DEVLOOP_PATH, 2.38 o successivo (#735), utenti, directory private (700), chiavi
# delle app (600, del proprietario giusto, solo quelle attese, nessuna rimasta nella key_dir di
# default quando il parametro ne indica un'altra, #582), ACL sulla home di devloop,
# sudoers, la lettura dell'overlay e del file di progetto per il supervisore (ACL r--, #543), la
# casella fra supervisore e coordinatore (gruppo, directory 2770 di root, #543), il flusso degli
# eventi (scrivibile solo da devloop, leggibile dai ruoli con le loro ACL, e nessuna regola dei
# sudoers dei ruoli per devloop-pinned watch, #683), l'utente degli agent (non legge key_dir né state_dir, non scrive .git né le directory
# che contengono worktree e turni, è nell'overlay, esegue git nei worktree di devloop, non cambia
# istruzioni, configurazione e binari delle sue CLI, agy si fida al più della directory dei
# worktree, #572; l'ambiente dei turni gli arriva con sudo -E,
# che sudo-rs ignora), il lock per repository (directory comune, gruppo, overlay; ADR 0006, R8),
# servizio, comando devloop dell'host e file del progetto (#588), CLI degli agent (--version, e un `git --version` con il loro strumento di shell,
# #494), che i clone dei ruoli si aggiornino (per un repository privato con la loro app, #717), i
# permessi delle app dei ruoli contro i loro manifest (scripts/<ruolo>-token.py --check, #726) e
# `devloop apps`, che l'overlay non dichiari più il coordinatore ritirato (ADR 0013, passo 5, #938,
# #966), e Claude Code dei ruoli
# senza aggiornamenti automatici (#643), la sentinella dei ruoli a riposo (unità, utente, ACL) e la
# directory rest/ della casella (3770, #684), che [run] rest_dir dell'overlay la nomini (un errore
# senza, #729), se il repository gestito è privato e, in quel caso,
# il fetch autenticato del clone di devloop con il token del dispatcher (#718), e che la sessione
# tmux aperta di un ruolo abbia un battito recente o il riposo (un avviso, #745), e i turni nelle
# unità systemd temporanee (ADR 0011, #742: systemd 257, helper, slice, /tmp dei turni, chiave
# dell'overlay e, senza --read-only né --dry-run, le unità di prova), la radice della home
# dell'utente degli agent (i segnaposto di root dei file della shell e di avvio, solo le voci
# delle liste) e che non possa usare cron né at, senza lavori in coda né linger (ADR 0011, D6 e
# D7, #792), e il /tmp condiviso (avvisi: un tmpfs occupato oltre la soglia, le directory
# dell'utente degli agent non modificate da giorni, #787), e con [playwright] browsers i browser
# di Playwright dell'utente degli agent alla versione del lockfile del ramo principale (#1065). Con più progetti sullo stesso host si esegue una volta
# per progetto, con i suoi parametri (--params). Per un progetto con SOURCE_REPO, un avviso se il
# checkout da cui gira non è al tag SOURCE_REF: le copie di root di ops/ si confrontano con
# quelle del checkout (#687).
# Non cambia nulla, se non le sessioni e le cache che le CLI degli agent scrivono da sé, e la
# directory vuota persistent_terminals che crea per la sua prova di agy e poi toglie (#1130). Delle
# prove delle CLI riporta solo l'esito e il codice di uscita, mai il loro output né il testo del
# modello (#530).
# Esce con 0 se non trova errori, con 1 altrimenti; gli avvisi non contano come errori.
# Va eseguito come root (sudo): alcune verifiche leggono file degli altri utenti.
#
# --dry-run: fa le verifiche locali in sola lettura e stampa, senza eseguirle, quelle che passano
# da sudo o dalla rete (git --version di devloop, --version e strumento di shell delle CLI,
# lettura del log come supervisore, visudo, sudo -E verso l'utente degli agent, devloop apps, il --check delle app dei
# ruoli, la lettura anonima del repository gestito e il fetch autenticato).
# --read-only: la verifica in sola lettura (#530): nessuna CLI avviata (né --version né lo
# strumento di shell: nessun modello, nessuna quota, nessuna scrittura nelle sessioni o nelle
# cache), niente `devloop apps`, nessuna scrittura (di un repository privato, `devloop fetch
# --check` al posto del fetch, #718); solo righe di stato.
# --verbose: i percorsi reali dell'host, per la diagnosi locale. Senza, l'output (anche gli errori
# dei comandi) nomina i parametri ($STATE_DIR, $DEVLOOP_KEY_DIR, $AGENT_HOME, ...), i ruoli delle
# chiavi, il servizio ($SERVICE_NAME) e gli utenti non di default (<AGENT_USER>) al posto dei
# valori, e si può citare come evidenza in un testo pubblico (#583). Un errore nel caricamento dei
# parametri, prima che la mappa esista, resta generico: il dettaglio con --verbose.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"
set +e  # una verifica fallita si conta, non interrompe le altre
# Un DEVLOOP_PATH o un AGENT_PATH con componenti relativi o vuoti è un errore fra le verifiche,
# non un parametro che impedisce di farle (#738).
OPS_PATH_DEFER=1

CHECK_APPS=1
READ_ONLY=0
VERBOSE=0

usage() {
    say "Uso: sudo bash $0 [--params FILE] [--dry-run] [--no-apps] [--read-only] [--verbose]"
    say
    say '  --no-apps       non esegue `devloop apps` né le verifiche dei clone e dei permessi'
    say '                  delle app dei ruoli (che interrogano GitHub)'
    say '  --read-only     nessuna CLI avviata, niente `devloop apps`, nessuna scrittura (#530)'
    say '  --verbose       i percorsi reali dell'"'"'host, per la diagnosi locale: senza, l'"'"'output'
    say '                  nomina i parametri ($STATE_DIR, ...) e si può citare (#583)'
    say "$OPS_COMMON_HELP"
}

while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --no-apps) CHECK_APPS=0; shift ;;
        --read-only) READ_ONLY=1; CHECK_APPS=0; shift ;;
        --verbose) VERBOSE=1; shift ;;
        *) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
    esac
done

# Senza --verbose, nemmeno il caricamento dei parametri mostra i valori dell'host (#583): i suoi
# errori nominano il file dei parametri e i valori rifiutati, prima che la mappa del filtro
# esista. Il suo output si raccoglie; se i parametri non si caricano, resta un messaggio
# generico e il dettaglio si vede con --verbose; altrimenti passa dal filtro, qui sotto.
load_failed() {
    local status=$?
    rm -f "$LOAD_OUT"
    [ "$status" = 0 ] || printf '%s: %s %s\n' "$(basename "$0")" \
        'i parametri non si caricano o non sono validi: il dettaglio,' \
        "con i valori dell'host, con --verbose (#583)" >&9
    exit "$status"
}
if [ "$VERBOSE" = 0 ]; then
    LOAD_OUT=$(mktemp) || die 'non riesce a creare un file temporaneo'
    exec 9>&2
    trap load_failed EXIT
    ops_load_params >"$LOAD_OUT" 2>&1
    trap - EXIT
    exec 9>&-
else
    ops_load_params
fi
# Senza --verbose, l'output e gli errori passano dal filtro dei parametri (#583): nessun percorso
# dell'host. Il filtro finisce di scrivere prima che lo script esca.
if [ "$VERBOSE" = 0 ]; then
    REDACT_MAP=$(ops_redactions 2>/dev/null) || {
        rm -f "$LOAD_OUT"
        die 'la mappa delle sostituzioni non si costruisce: il dettaglio con --verbose (#583)'
    }
    exec > >(ops_redact_filter "$REDACT_MAP")
    REDACT_OUT=$!
    exec 2> >(ops_redact_filter "$REDACT_MAP" >&2)
    REDACT_ERR=$!
    trap 'status=$?; exec >&- 2>&-; wait "$REDACT_OUT" "$REDACT_ERR"; exit "$status"' EXIT
    # Quel che il caricamento ha scritto (per esempio un avviso di bash sul file dei parametri),
    # ora dal filtro, con $PARAMS_FILE al posto del file dei parametri, che la mappa non ha.
    while IFS= read -r line || [ -n "$line" ]; do
        printf '%s\n' "${line//"$PARAMS_FILE"/\$PARAMS_FILE}"
    done <"$LOAD_OUT" >&2
    rm -f "$LOAD_OUT"
fi
# Come root: nessun file della directory di chi lo lancia
# (per esempio un modulo che python importerebbe) entra nelle verifiche.
PARAMS_FILE=$(cd "$(dirname "$PARAMS_FILE")" && pwd)/$(basename "$PARAMS_FILE")
cd / || exit 1
ops_check_platform readonly
[ "$(id -u)" = 0 ] || warn 'non eseguito come root: le verifiche sui file degli altri utenti possono fallire'
[ "$READ_ONLY" = 0 ] || say "Sola lettura (--read-only): nessuna CLI avviata, niente devloop apps."

# Esegue CMD come USER e conta l'esito; con --dry-run lo stampa soltanto.
check_as() {
    local user=$1 what=$2
    shift 2
    if [ "$DRY_RUN" = 1 ]; then
        run sudo -u "$user" -H -- "$@"
        return 0
    fi
    local -a cmd=("$@")
    [ "$(id -un)" = "$user" ] || cmd=(sudo -u "$user" -H -- "$@")
    if "${cmd[@]}"; then
        ok "$what"
    else
        fail "$what: non riuscito"
    fi
}

# La directory DIR esiste, con MODE e proprietario OWNER.
check_dir() {
    local dir=$1 mode=$2 owner=$3 actual
    if [ ! -d "$dir" ]; then
        fail "$dir non esiste"
        return
    fi
    actual=$(stat -c '%a %U' "$dir")
    if [ "$actual" = "$mode $owner" ]; then
        ok "$dir: $mode, $owner"
    else
        fail "$dir è $actual, deve essere $mode $owner"
    fi
}

# Le chiavi di KEY_DIR: ogni file .pem è 600 e di OWNER, c'è una chiave per ogni ruolo atteso;
# STRICT=1: una chiave di un'app non attesa è un errore, altrimenti un avviso. I ruoli di OPTIONAL
# sono riconosciuti, ma la loro chiave non è richiesta (l'implementer senza [apps.implementer], #569).
check_keys() {
    local dir=$1 owner=$2 expected=$3 strict=$4 optional=${5:-} key name slug role found actual
    [ -d "$dir" ] || return
    if ! [ -r "$dir" ] || ! [ -x "$dir" ]; then
        fail "$dir non è leggibile da $(id -un): eseguire come root"
        return
    fi
    for key in "$dir"/*.pem; do
        [ -e "$key" ] || continue
        actual=$(stat -c '%a %U' "$key")
        if [ "$actual" = "600 $owner" ]; then
            ok "$key: 600, $owner"
        else
            fail "$key è $actual, deve essere 600 $owner"
        fi
        name=$(basename "$key")
        slug=${name%%.*}
        found=0
        for role in $expected $optional; do
            [ "$slug" = "$APP_PREFIX$role" ] && found=1
        done
        if [ "$found" = 0 ]; then
            if [ "$strict" = 1 ]; then
                fail "$key: chiave non attesa in $dir (attese: $expected${optional:+ $optional})"
            else
                warn "$key: chiave di un'app non elencata ($expected${optional:+ $optional})"
            fi
        fi
    done
    for role in $expected; do
        if compgen -G "$dir/$APP_PREFIX$role.*.private-key.pem" >/dev/null; then
            ok "chiave di $APP_PREFIX$role presente"
        else
            fail "manca la chiave di $APP_PREFIX$role in $dir"
        fi
    done
    for role in $optional; do
        if compgen -G "$dir/$APP_PREFIX$role.*.private-key.pem" >/dev/null; then
            ok "chiave di $APP_PREFIX$role presente"
        else
            ok "nessuna chiave di $APP_PREFIX$role: l'overlay non dichiara [apps.$role]"
        fi
    done
}

# Le key_dir di default del supervisore, con la home HOME: ~/.ghapps e, con
# PROJECT, ~/.ghapps-<progetto>. Con PROJECT, ~/.ghapps è anche la key_dir di default di
# un'installazione senza PROJECT dello stesso host (un'unità devloop*.service che non è quella di
# questo progetto): se c'è, le chiavi che vi stanno possono essere sue (un insieme di app
# condiviso, ADR 0006, D3), e non si guarda.
default_key_dirs() {
    local home=$1 other
    if [ -z "$PROJECT" ]; then
        printf '%s\n' "$home/.ghapps"
        return
    fi
    for other in "$SYSTEMD_DIR"/devloop*.service; do
        # Le unità del watchdog dei ruoli (#602), dell'avviso di un servizio caduto (#593), della
        # scadenza della manutenzione (#705), della pulizia delle caselle (#707), delle sessioni
        # dei ruoli all'avvio (#926) e del loro riavvio periodico (#950) non sono
        # un'installazione.
        case $(basename "$other") in
            devloop-role-watchdog* | devloop-role-sentinel* | devloop-role-boot@* \
                | devloop-role-restart@* | devloop-failed@* | devloop-maintenance@* | devloop-mailbox-prune@*) continue ;;
        esac
        if [ -f "$other" ] && [ "$other" != "$UNIT_FILE" ]; then
            printf '%s\n' "$home/.ghapps-$PROJECT"
            return
        fi
    done
    printf '%s\n' "$home/.ghapps" "$home/.ghapps-$PROJECT"
}

# project_apps OVERLAY: le app del progetto, una per riga: quelle di APPS, delle chiavi dei ruoli
# (DEVLOOP_KEYS, SUPERVISOR_KEYS) e delle tabelle [apps.<ruolo>] dell'overlay
# OVERLAY. APPS da solo non basta: con un insieme condiviso elenca soltanto le app da creare
# (ops/README.md).
project_apps() {
    local overlay=$1 app
    {
        for app in $APPS $DEVLOOP_KEYS $SUPERVISOR_KEYS; do
            printf '%s\n' "$app"
        done
        [ -f "$overlay" ] && python3 -I -B - "$overlay" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        apps = tomllib.load(fh).get('apps')
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(0)
if isinstance(apps, dict):
    for name, table in apps.items():
        if isinstance(table, dict):
            print(name)
EOF
    } | grep -E '^[a-z0-9-]+$' | sort -u
}

# Le chiavi dimenticate nel vecchio posto (#582): quando il parametro PARAM (DEVLOOP_KEY_DIR,
# SUPERVISOR_KEY_DIR) indica una key_dir che non è quella di default, nessuna
# chiave di un'app del progetto (project_apps) resta nelle key_dir di default OLD... del ruolo: le
# chiavi si spostano, non si copiano (ops/host/migrate.md, "Spostare una key_dir"). Le righe
# nominano il parametro, non la key_dir nuova, che non va pubblicata.
check_left_keys() {
    local param=$1 dir=${!1} old app key count
    shift
    for old in "$@"; do
        [ -d "$old" ] || continue
        if [ "$old" = "$dir" ] || [ "$old" -ef "$dir" ]; then
            continue
        fi
        if ! [ -r "$old" ] || ! [ -x "$old" ]; then
            fail "$old non è leggibile da $(id -un): eseguire come root"
            continue
        fi
        count=0
        for app in $(project_apps "$STATE_PATH/config.local.toml"); do
            for key in "$old/$APP_PREFIX$app".*.private-key.pem; do
                [ -e "$key" ] && count=$((count + 1))
            done
        done
        if [ "$count" = 0 ]; then
            ok "$old, key_dir di default, non ha chiavi del progetto: $param indica un'altra key_dir"
        else
            fail "$old, key_dir di default, ha ancora $count chiavi di app del progetto, ma $param indica un'altra key_dir: spostarle, non copiarle (ops/host/migrate.md, \"Spostare una key_dir\")"
        fi
    done
}

# Il checkout da cui gira questo script, per un progetto con la sorgente a un tag (#687): le copie
# di root di ops/ si confrontano con quelle di questo checkout, e per quel progetto valgono solo
# se è al tag SOURCE_REF fissato. Un avviso se non lo è, o se non ha il tag. Nessun checkout di
# git: nessun confronto. Il git del sistema, non quello del
# PATH; nessun percorso nell'output.
if [ -n "$SOURCE_REPO" ]; then
    step "Checkout di check-host.sh e tag SOURCE_REF $SOURCE_REF (#687)"
    checkout=$(dirname "$OPS_DIR")
    if ! [ -e "$checkout/.git" ]; then
        say "  questo script non gira da un checkout di git: nessun confronto con il tag $SOURCE_REF"
    else
        head=$(GIT_OPTIONAL_LOCKS=0 /usr/bin/git -C "$checkout" rev-parse --verify --quiet \
            'HEAD^{commit}' 2>/dev/null)
        tagged=$(GIT_OPTIONAL_LOCKS=0 /usr/bin/git -C "$checkout" rev-parse --verify --quiet \
            "refs/tags/$SOURCE_REF^{commit}" 2>/dev/null)
        if [ -z "$head" ]; then
            warn "git non legge il commit del checkout di questo script: non si sa se è al tag $SOURCE_REF fissato, e le copie di root di ops/ si confrontano con quelle del checkout (ops/host/migrate.md, #687)"
        elif [ -z "$tagged" ]; then
            warn "il checkout di questo script (${head:0:12}) non ha il tag $SOURCE_REF fissato (git fetch origin --tags): le copie di root di ops/ si confrontano con quelle del checkout, non del tag; per questo progetto check-host.sh e setup-*.sh si eseguono dal checkout del tag (ops/host/migrate.md, #687)"
        elif [ "$head" != "$tagged" ]; then
            warn "il checkout di questo script è a ${head:0:12}, non al tag $SOURCE_REF fissato (${tagged:0:12}): le copie di root di ops/ si confrontano con quelle del checkout, non del tag; per questo progetto check-host.sh e setup-*.sh si eseguono dal checkout del tag (ops/host/migrate.md, #687)"
        else
            ok "il checkout di questo script è al tag $SOURCE_REF fissato (${head:0:12})"
        fi
    fi
fi

# I PATH di devloop e degli agent (#738): solo directory assolute, nei parametri e nei file che i
# setup hanno installato (il file del progetto del comando devloop, l'unità e il suo drop-in, i
# sudoers dei ruoli). Un componente relativo o vuoto vale come una directory relativa a quella
# corrente: git e le CLI lanciati nel worktree lo risolverebbero lì dentro.
step 'PATH di devloop e degli agent: solo directory assolute (#738)'
check_path() {
    local what=$1 value=$2 problem
    if problem=$(ops_path_problem "$value"); then
        ok "$what: solo directory assolute"
    else
        fail "$what ha $problem: $OPS_PATH_HELP; correggerlo in params.env e rieseguire lo script di setup che lo installa"
    fi
}
check_path 'DEVLOOP_PATH dei parametri' "$DEVLOOP_PATH"
check_path 'AGENT_PATH dei parametri' "$AGENT_PATH"
# installed_path FILE PATTERN: i valori (uno per riga) che sed -E estrae da FILE con PATTERN, se
# FILE è un file leggibile; la sua assenza la segnalano le altre verifiche.
installed_path() {
    [ -f "$1" ] && [ -r "$1" ] && sed -nE "s/$2/\\1/p" "$1" 2>/dev/null
}
for entry in "$DEVLOOP_PROJECT_FILE|^DEVLOOP_PATH=(.*)$" \
    "$UNIT_FILE|^Environment=PATH=(.*)$" "$DROPIN_FILE|^Environment=PATH=(.*)$" \
    "$SUDOERS_FILE|.*secure_path=\"([^\"]*)\".*" "$AGENT_SUDOERS_FILE|.*secure_path=\"([^\"]*)\".*"; do
    file=${entry%%|*}
    [ -n "$file" ] || continue
    while IFS= read -r value; do
        check_path "il PATH di $file" "$value"
    done < <(installed_path "$file" "${entry#*|}")
done

# Il git del servizio (#735): devloop tick e run vogliono git 2.38 o successivo (sparse-checkout
# dei worktree, merge-tree --write-tree: MIN_GIT_VERSION di devloop/__main__.py). Si chiede come
# $DEVLOOP_USER con il PATH del servizio (DEVLOOP_PATH): il git che il servizio troverebbe. Senza,
# lo si scopre solo quando lo smoke test del pin o devloop run falliscono.
GIT_MIN=(2 38)
step "git di $DEVLOOP_USER con DEVLOOP_PATH: ${GIT_MIN[0]}.${GIT_MIN[1]} o successivo (#735)"
git_cmd=(/usr/bin/env PATH="$DEVLOOP_PATH" git --version)
[ "$(id -un)" = "$DEVLOOP_USER" ] || git_cmd=(sudo -u "$DEVLOOP_USER" -H -- "${git_cmd[@]}")
GIT_FIX="installare git ${GIT_MIN[0]}.${GIT_MIN[1]} o successivo in una directory di DEVLOOP_PATH (ops/README.md, «Piattaforma verificata»)"
if [ "$DRY_RUN" = 1 ]; then
    run "${git_cmd[@]}"
else
    git_out=$("${git_cmd[@]}" </dev/null 2>/dev/null)
    git_status=$?
    if [ "$git_status" != 0 ]; then
        fail "git --version come $DEVLOOP_USER con DEVLOOP_PATH non riuscito (uscita $git_status): $GIT_FIX"
    elif ! [[ ${git_out%%$'\n'*} =~ ^git\ version\ (([0-9]+)\.([0-9]+)[0-9A-Za-z.+_-]*) ]]; then
        fail "git --version come $DEVLOOP_USER con DEVLOOP_PATH non dice la versione: $GIT_FIX"
    elif (( 10#${BASH_REMATCH[2]} < GIT_MIN[0] || (10#${BASH_REMATCH[2]} == GIT_MIN[0] && 10#${BASH_REMATCH[3]} < GIT_MIN[1]) )); then
        fail "git di $DEVLOOP_USER con DEVLOOP_PATH è ${BASH_REMATCH[1]}: devloop tick e run vogliono ${GIT_MIN[0]}.${GIT_MIN[1]} o successivo; $GIT_FIX"
    else
        ok "git di $DEVLOOP_USER con DEVLOOP_PATH: ${BASH_REMATCH[1]}"
    fi
fi

step 'Utenti'
for user in "$DEVLOOP_USER" "$SUPERVISOR_USER" "$AGENT_USER"; do
    if user_exists "$user"; then ok "l'utente $user esiste"; else fail "l'utente $user non esiste"; fi
done

step 'Directory private di devloop e del supervisore (700)'
check_dir "$DEVLOOP_KEY_DIR" 700 "$DEVLOOP_USER"
check_dir "$DEVLOOP_HOME/.claude" 700 "$DEVLOOP_USER"
check_dir "$DEVLOOP_HOME/.codex" 700 "$DEVLOOP_USER"
check_dir "$SUPERVISOR_KEY_DIR" 700 "$SUPERVISOR_USER"
check_dir "$SUPERVISOR_HOME/.claude" 700 "$SUPERVISOR_USER"

# check_claude_settings USER HOME SETUP: le impostazioni di Claude Code dell'utente di un ruolo
# senza aggiornamenti automatici (#643), come le scrive lo script SETUP. Un avviso: la CLI del
# ruolo può non essere claude.
check_claude_settings() {
    local why
    if why=$(claude_no_autoupdate "$2/.claude/settings.json"); then
        ok "$2/.claude/settings.json: autoUpdates false, DISABLE_AUTOUPDATER=1"
    else
        warn "$why: Claude Code di $1 si aggiornerebbe da solo ($3)"
    fi
}
step "Claude Code del supervisore senza aggiornamenti automatici (#643)"
check_claude_settings "$SUPERVISOR_USER" "$SUPERVISOR_HOME" setup-supervisor.sh

step 'Chiavi delle GitHub App (600)'
ops_devloop_keys "$STATE_PATH/config.local.toml"
check_keys "$DEVLOOP_KEY_DIR" "$DEVLOOP_USER" "$DEVLOOP_KEYS_REQUIRED" 0 "$DEVLOOP_KEYS_OPTIONAL"
check_keys "$SUPERVISOR_KEY_DIR" "$SUPERVISOR_USER" "$SUPERVISOR_KEYS" 1
# La key_dir di default di devloop è sempre ~/.ghapps: con PROJECT l'utente è del progetto.
check_left_keys DEVLOOP_KEY_DIR "$DEVLOOP_HOME/.ghapps"
# shellcheck disable=SC2046  # percorsi senza spazi (ops_load_params)
check_left_keys SUPERVISOR_KEY_DIR $(default_key_dirs "$SUPERVISOR_HOME")

# Il token del bot degli avvisi all'operatore (#593), se l'overlay ha [notify]: un file regolare,
# non un link, dell'utente devloop, 600, che nessun altro legge (devloop notify lo rifiuta
# altrimenti). Non se ne legge il contenuto.
step "Token del bot degli avvisi ([notify], #593)"
NOTIFY_TOKEN=$([ -f "$STATE_PATH/config.local.toml" ] && python3 -I -B - "$STATE_PATH/config.local.toml" <<'EOF'
import sys, tomllib
try:
    table = tomllib.load(open(sys.argv[1], 'rb')).get('notify') or {}
except (OSError, ValueError):
    sys.exit(0)
value = table.get('token_file') if isinstance(table, dict) else None
if isinstance(value, str):
    print(value)
EOF
)
if [ -z "$NOTIFY_TOKEN" ]; then
    ok "l'overlay non ha [notify] con token_file: nessun canale Telegram per gli avvisi"
elif [ -L "$NOTIFY_TOKEN" ] || ! [ -f "$NOTIFY_TOKEN" ]; then
    fail "il token_file di [notify] non esiste o non è un file regolare: devloop notify non invia (docs/devloop/guide.md, \"Notices to the operator\")"
else
    actual=$(stat -c '%a %U' "$NOTIFY_TOKEN")
    if [ "$actual" = "600 $DEVLOOP_USER" ]; then
        ok "token_file di [notify]: 600, $DEVLOOP_USER"
    else
        fail "il token_file di [notify] è $actual, deve essere 600 $DEVLOOP_USER: devloop notify lo rifiuta"
    fi
fi

# Il canale della casella (#1050), se l'overlay ha [notify] backend = "mailbox": la chiave mailbox
# è mailbox.sh della copia di root del supervisore. La regola di sudo di devloop per quello script
# è nel passo del sudoers del supervisore (sudoers-supervisor); devloop non ha ACL su to-operator/.
step "Canale della casella degli avvisi ([notify] backend = \"mailbox\", #1050)"
NOTIFY_MAILBOX=$([ -f "$STATE_PATH/config.local.toml" ] && python3 -I -B - "$STATE_PATH/config.local.toml" <<'EOF'
import sys, tomllib
try:
    table = tomllib.load(open(sys.argv[1], 'rb')).get('notify') or {}
except (OSError, ValueError):
    sys.exit(0)
if isinstance(table, dict) and table.get('backend') == 'mailbox':
    value = table.get('mailbox')
    print(value if isinstance(value, str) and value else '-')
EOF
)
if [ -z "$NOTIFY_MAILBOX" ]; then
    ok "l'overlay non ha [notify] backend = \"mailbox\": gli avvisi non vanno nella casella con devloop notify"
elif [ "$NOTIFY_MAILBOX" = "$SUPERVISOR_OPS_DIR/host/mailbox.sh" ]; then
    if [ -f "$NOTIFY_MAILBOX" ] && ! [ -L "$NOTIFY_MAILBOX" ]; then
        ok "[notify] mailbox è $SUPERVISOR_OPS_DIR/host/mailbox.sh"
    else
        fail "[notify] mailbox, $NOTIFY_MAILBOX, non esiste: rieseguire setup-supervisor.sh (ops/host/migrate.md, \"Gli avvisi nella casella con devloop notify (#1050)\")"
    fi
else
    fail "[notify] mailbox deve essere $SUPERVISOR_OPS_DIR/host/mailbox.sh, la copia di root del supervisore: devloop notify non scrive nella casella (ops/host/migrate.md, \"Gli avvisi nella casella con devloop notify (#1050)\")"
fi

# check_traverse USER SETUP: USER attraversa soltanto la home di devloop (ACL --x, che mette lo
# script SETUP) e non ha ACL sulle directory private di devloop, che restano 700.
check_traverse() {
    local user=$1 setup=$2 entry private
    entry=$(getfacl -p --omit-header "$DEVLOOP_HOME" 2>/dev/null | grep "^user:$user:")
    case $entry in
        "user:$user:--x") ok "ACL $entry su $DEVLOOP_HOME" ;;
        '') fail "manca l'ACL u:$user:--x su $DEVLOOP_HOME ($setup)" ;;
        *) fail "ACL $entry su $DEVLOOP_HOME: deve essere --x, senza elenco né scrittura" ;;
    esac
    for private in "$DEVLOOP_KEY_DIR" "$DEVLOOP_HOME/.claude" "$DEVLOOP_HOME/.codex"; do
        [ -d "$private" ] || continue
        # L'output di getfacl si legge per intero prima di cercarvi la voce: con pipefail,
        # getfacl | grep -q perde la voce se grep esce prima che getfacl abbia finito di
        # scrivere (SIGPIPE, 141).
        entry=$(getfacl -p --omit-header "$private" 2>/dev/null)
        if grep -q "^user:$user:" <<<"$entry"; then
            fail "$private ha un'ACL per $user: deve restare 700 senza eccezioni"
        fi
    done
}

step "ACL: solo attraversamento di $DEVLOOP_HOME per $SUPERVISOR_USER"
if ! command -v getfacl >/dev/null; then
    fail 'getfacl non trovato (pacchetto acl)'
elif [ ! -d "$DEVLOOP_HOME" ]; then
    fail "$DEVLOOP_HOME non esiste"
else
    check_traverse "$SUPERVISOR_USER" setup-supervisor.sh
    other=$(stat -c '%A' "$DEVLOOP_HOME")
    [ "${other:7:1}" = r ] && warn "$DEVLOOP_HOME è leggibile da tutti ($other)"
fi
LOG="$STATE_PATH/run.log"
# Letture e scritture si provano con [ -r ] / [ -w ] di bash, che usa access(2) e rispetta le ACL,
# mai con /usr/bin/test: quello di uutils (il default di Ubuntu 26.04) guarda solo i bit del modo
# e darebbe un falso errore su una lettura concessa con un'ACL (#554).
check_as "$SUPERVISOR_USER" "$SUPERVISOR_USER legge $LOG" /usr/bin/bash -c '[ -r "$1" ]' _ "$LOG"

# Il sudoers FILE: 440 di root, uguale a ops/host/TEMPLATE con questi parametri, accettato da
# visudo; SETUP è lo script che lo installa.
check_sudoers() {
    local file=$1 template=$2 setup=$3 actual
    if [ ! -e "$file" ]; then
        fail "$file non esiste ($setup), oppure non è visibile senza root"
        return
    fi
    actual=$(stat -c '%a %U' "$file")
    [ "$actual" = '440 root' ] && ok "$file: 440, root" || fail "$file è $actual, deve essere 440 root"
    if cmp -s "$file" <(render "$OPS_DIR/host/$template"); then
        ok "$file coincide con ops/host/$template"
    else
        warn "$file è diverso da ops/host/$template con questi parametri"
    fi
    if [ "$DRY_RUN" = 1 ]; then
        run visudo -cf "$file"
    elif visudo -cf "$file" >/dev/null; then
        ok 'visudo accetta il file'
    else
        fail 'visudo rifiuta il file'
    fi
}

step "sudoers del supervisore ($SUDOERS_FILE)"
check_sudoers "$SUDOERS_FILE" sudoers-supervisor setup-supervisor.sh

# check_root_files DIR SETUP MISSING FILE...: i FILE di ops/ e params.env nella copia di root DIR,
# 644 di root e uguali al checkout e ai parametri; SETUP li installa. Un file che manca è un
# errore con MISSING=fail, un avviso con MISSING=warn.
check_root_files() {
    local dir=$1 setup=$2 missing=$3 name copy source_file actual
    shift 3
    for name in "$@" params.env; do
        copy=$dir/$name
        [ "$name" = params.env ] && source_file=$PARAMS_FILE || source_file=$OPS_DIR/$name
        if ! [ -f "$copy" ] || [ -L "$copy" ]; then
            "$missing" "$copy non esiste ($setup)"
            continue
        fi
        actual=$(stat -c '%a %U' "$copy")
        [ "$actual" = '644 root' ] || fail "$copy è $actual, deve essere 644 root"
        [ "$copy" -ef "$source_file" ] && continue
        if cmp -s "$copy" "$source_file"; then
            ok "$copy coincide con $source_file"
        else
            warn "$copy è diverso da $source_file: rieseguire $setup"
        fi
    done
}

# check_read_acl USER FILE SETUP: su FILE l'ACL di sola lettura user:USER:r--, che mette SETUP.
check_read_acl() {
    local user=$1 file=$2 setup=$3 entry
    command -v getfacl >/dev/null && [ -f "$file" ] || return 0
    # getfacl può aggiungere alla riga un commento #effective.
    entry=$(getfacl -p --omit-header "$file" 2>/dev/null | grep "^user:$user:" | head -n 1)
    entry=${entry%%[[:space:]]*}
    case $entry in
        "user:$user:r--") ok "ACL $entry su $file" ;;
        '') fail "manca l'ACL u:$user:r-- su $file ($setup)" ;;
        *) fail "ACL $entry su $file: deve essere r--, senza scrittura" ;;
    esac
}

# L'overlay e il file di progetto dello state_dir (#543): il supervisore li legge con l'ACL che
# mette setup-supervisor.sh, che una sostituzione del file (install, cp, rsync) cancella; l'utente
# degli agent no (lo prova il suo passo, qui sotto).
step "Lettura dell'overlay e del file di progetto per $SUPERVISOR_USER (#543)"
for file in "$STATE_PATH/config.local.toml" "$STATE_PATH/project.toml"; do
    if ! [ -f "$file" ] || [ -L "$file" ]; then
        fail "$file non esiste o è un link"
        continue
    fi
    check_read_acl "$SUPERVISOR_USER" "$file" setup-supervisor.sh
    check_as "$SUPERVISOR_USER" "$SUPERVISOR_USER legge $file" \
        /usr/bin/bash -c '[ -r "$1" ]' _ "$file"
done
# L'overlay è dell'operatore e dei ruoli che lo leggono con le loro ACL (#573): 600, o 640 con
# un'ACL; leggibile da tutti, ogni utente dell'host vi trova trusted_users, app_id e key_dir.
OVERLAY_MODE=$(stat -c '%A' "$STATE_PATH/config.local.toml" 2>/dev/null || true)
if [ "${OVERLAY_MODE:7:1}" = r ]; then
    warn "$STATE_PATH/config.local.toml è leggibile da tutti ($OVERLAY_MODE): chmod o-rwx, come lo crea setup-devloop.sh (600)"
fi

# La casella fra i ruoli (#543): il gruppo, con dentro il supervisore e nessun altro utente di
# devloop, e le directory, di root, del gruppo, 2770. Il titolo del passo resta quello di prima,
# che le sezioni di ops/host/migrate.md citano.
step "Casella fra supervisore e coordinatore: $COORDINATION_DIR, gruppo $COORDINATION_GROUP (#543)"
in_group() { id -nG "$1" 2>/dev/null | tr ' ' '\n' | grep -qxF "$COORDINATION_GROUP"; }
if getent group "$COORDINATION_GROUP" >/dev/null; then
    ok "il gruppo $COORDINATION_GROUP esiste"
else
    fail "il gruppo $COORDINATION_GROUP non esiste (setup-supervisor.sh)"
fi
OVERLAY_FILE="$STATE_PATH/config.local.toml"
# Il coordinatore è ritirato (ADR 0013, passo 5, #938, #966): un overlay che ne dichiara ancora
# l'app ([apps.coordinator]) o il ruolo ([roles.coordinator]) ferma devloop, e lo dice il passo
# "Coordinatore ritirato", sotto.
PROJECT_COORDINATOR=0
overlay_declares_coordinator "$OVERLAY_FILE" && PROJECT_COORDINATOR=1
# Il watchdog e la sentinella dei ruoli (#602, #684), con le regole dei setup
# (role_monitors_wanted): il supervisore acceso, anche da solo (#751), o un'istanza già
# installata.
MONITORS=0
role_monitors_wanted "$OVERLAY_FILE" && MONITORS=1
roles=$SUPERVISOR_USER
for user in $roles; do
    if in_group "$user"; then
        ok "$user è nel gruppo $COORDINATION_GROUP"
    else
        fail "$user non è nel gruppo $COORDINATION_GROUP (setup-supervisor.sh)"
    fi
done
for user in "$DEVLOOP_USER" "$AGENT_USER"; do
    case " $roles " in *" $user "*) continue ;; esac
    if in_group "$user"; then
        fail "$user è nel gruppo $COORDINATION_GROUP: deve restarne fuori"
    fi
done
# Nel gruppo, solo i ruoli di questo progetto (#629): un utente di un altro progetto, o di nessun
# ruolo, leggerebbe e scriverebbe la casella del progetto. Contano i membri supplementari (il
# quarto campo di getent group) e gli utenti che hanno il gruppo come primario (getent passwd).
group_line=$(getent group "$COORDINATION_GROUP" 2>/dev/null || true)
group_gid=$(printf '%s\n' "$group_line" | cut -d: -f3)
members=$(printf '%s\n' "$group_line" | cut -d: -f4 | tr ',' ' ')
if [ -n "$group_gid" ]; then
    members="$members $({ getent passwd 2>/dev/null || true; } \
                        | awk -F: -v gid="$group_gid" '$4 == gid { print $1 }')"
fi
box_listed=' '
for user in $members; do
    case "$box_listed" in *" $user "*) continue ;; esac
    box_listed="$box_listed$user "
    # Gli utenti devloop, degli agent, del watchdog e della sentinella hanno già la loro riga.
    case " $SUPERVISOR_USER $DEVLOOP_USER $AGENT_USER $WATCHDOG_USER $SENTINEL_USER " in
        *" $user "*) continue ;;
    esac
    # Il nome di un utente estraneo non è un parametro del progetto, e il filtro non lo
    # sostituirebbe (#583): nell'output ordinario una descrizione generica, il nome con --verbose.
    if [ "$VERBOSE" = 1 ]; then
        fail "$user è nel gruppo $COORDINATION_GROUP, ma non è un ruolo di questo progetto: la casella è solo del supervisore del progetto (gpasswd -d $user $COORDINATION_GROUP, o un altro gruppo primario; ops/host/migrate.md, \"Utenti dei ruoli per progetto\")"
    else
        fail "un utente che non è un ruolo di questo progetto è nel gruppo $COORDINATION_GROUP: la casella è solo del supervisore del progetto (il nome e il comando con --verbose; ops/host/migrate.md, \"Utenti dei ruoli per progetto\")"
    fi
done
# La directory del riposo dei ruoli (#684) e COORDINATION_DIR (#685) sono 3770: con lo sticky bit,
# la sentinella e i ruoli rimuovono o sostituiscono solo i propri file, e nessun ruolo rinomina
# rest/ con la pausa dell'operatore.
for dir in $(coordination_dirs); do
    if [ -L "$dir" ] || ! [ -d "$dir" ]; then
        fail "$dir non esiste o non è una directory (setup-supervisor.sh)"
        continue
    fi
    box_mode=$(coordination_mode "$dir")
    actual=$(stat -c '%a %G' "$dir")
    if [ "$actual" = "$box_mode $COORDINATION_GROUP" ]; then
        ok "$dir: $box_mode, gruppo $COORDINATION_GROUP"
    else
        fail "$dir è $actual, deve essere $box_mode del gruppo $COORDINATION_GROUP"
    fi
    owner=$(stat -c '%U' "$dir")
    [ "$owner" = root ] || fail "$dir è di $owner, deve essere di root"
done

# PATH e ogni directory sopra: di root e non scrivibili dal gruppo né dagli altri, così nessun
# altro utente cambia ciò che root esegue dalle copie di root.
check_root_path() {
    local path=$1 q=$1 owner mode bad=0
    while :; do
        if ! [ -e "$q" ] || [ -L "$q" ]; then
            fail "$q non esiste o è un link"
            return
        fi
        read -r owner mode < <(stat -c '%U %a' "$q")
        if [ "$owner" != root ] || (( 8#$mode & 8#022 )); then
            fail "$q è $mode $owner: deve essere di root e non scrivibile dal gruppo né dagli altri"
            bad=1
        fi
        [ "$q" = / ] && break
        q=$(dirname "$q")
    done
    [ "$bad" = 1 ] || ok "$path e le directory sopra sono di root, non scrivibili da altri"
}

# Il risveglio del supervisore (#602): la copia di root di role-wait.sh che setup-supervisor.sh
# installa. Senza, il supervisore non ha il suo risveglio né il battito: un avviso; una copia che
# altri possono cambiare è un errore.
step "Risveglio del supervisore: copia di root in $SUPERVISOR_OPS_DIR (#602)"
if ! [ -d "$SUPERVISOR_OPS_DIR" ]; then
    warn "$SUPERVISOR_OPS_DIR non esiste: il supervisore non ha role-wait.sh né il battito (setup-supervisor.sh)"
else
    check_root_path "$SUPERVISOR_OPS_DIR/host"
    # shellcheck disable=SC2086  # nomi di file senza spazi
    check_root_files "$SUPERVISOR_OPS_DIR" setup-supervisor.sh warn $OPS_SUPERVISOR_FILES
fi

# Il supervisore con Claude Code riparte senza fermarsi (#1013): la modalità auto, che il
# controllo della CLI di start-role.sh esige, e la fiducia nella copia dei runbook che riceve con
# --add-dir (#1001), che setup-supervisor.sh registra. Senza, un riavvio (role boot, restart,
# switch, il riavvio periodico) si fermerebbe: un avviso, prima che lo scopra il riavvio. Il setup
# non scrive defaultMode, che è la scelta del modo di approvazione dell'operatore (ADR 0002).
step "Riavvio del supervisore con Claude Code senza domande: modalità auto e fiducia nella copia dei runbook (#1013)"
if [ "$(overlay_role_kind "$STATE_PATH/config.local.toml" supervisor)" != claude ]; then
    ok "il supervisore non gira con Claude Code (nessun [roles.supervisor] con kind = \"claude\"): nessun controllo"
else
    restart_gaps=$(claude_role_restart "$SUPERVISOR_HOME" "$SUPERVISOR_CLONE" \
        "$SUPERVISOR_OPS_DIR/roles") || true
    if [ -z "$restart_gaps" ]; then
        ok "$SUPERVISOR_USER: modalità auto e fiducia nella copia dei runbook $SUPERVISOR_OPS_DIR/roles"
    fi
    while IFS= read -r gap; do
        case $gap in
            mode\ *)
                warn "permissions.defaultMode di Claude Code di $SUPERVISOR_USER è ${gap#mode }, non \"auto\": start-role.sh rifiuterebbe il riavvio; aggiungerlo a mano in $SUPERVISOR_HOME/.claude/settings.json, modo di approvazione dell'operatore (ADR 0002)" ;;
            trust)
                warn "$SUPERVISOR_HOME/.claude.json non registra la fiducia di Claude Code nella copia dei runbook $SUPERVISOR_OPS_DIR/roles: il riavvio si fermerebbe sulla domanda della directory aggiunta (setup-supervisor.sh)" ;;
        esac
    done <<<"$restart_gaps"
fi

# Il coordinatore è ritirato (ADR 0013, passo 5, #938, #966): nessuno script lo installa più, e
# un overlay che ne dichiara ancora l'app o il ruolo ferma devloop. Qui solo che l'overlay non lo
# dichiari; le parti dell'host del ruolo si tolgono con ops/host/migrate.md, "Il coordinatore
# tolto (ADR 0013, passo 5, #938)".
step "Coordinatore ritirato (ADR 0013, passo 5)"
if [ "$PROJECT_COORDINATOR" != 1 ]; then
    ok "$OVERLAY_FILE non dichiara né [apps.coordinator] né [roles.coordinator]: nessun coordinatore per questo progetto"
else
    fail "$OVERLAY_FILE dichiara ancora [apps.coordinator] o [roles.coordinator], che fermano devloop: il coordinatore è ritirato, toglierli con ops/host/migrate.md, \"Il coordinatore tolto (ADR 0013, passo 5, #938)\""
fi
# La sua casella, to-coordinator/, non la crea, non la legge e non la pulisce più nessuno (#994):
# se c'è ancora, con i messaggi rimasti, si archivia e si toglie con la sezione di migrate.md.
if [ -e "$COORDINATION_DIR/to-coordinator" ] || [ -L "$COORDINATION_DIR/to-coordinator" ]; then
    warn "$COORDINATION_DIR/to-coordinator c'è ancora: la casella del coordinatore ritirato non la usa più nessuno; archiviarla e toglierla con ops/host/migrate.md, \"La casella del coordinatore tolta (#994)\""
else
    ok "$COORDINATION_DIR/to-coordinator non c'è: nessuna casella del coordinatore"
fi

# check_acls USER PRODUTTORE: le ACL "<directory> <permessi>" che PRODUTTORE (watchdog_acls,
# sentinel_acls, rest_devloop_acls) dà a USER, ognuna presente ed esatta.
check_acls() {
    local user=$1 dir perms entry
    while read -r dir perms; do
        [ -d "$dir" ] || continue
        entry=$(getfacl -p --omit-header "$dir" 2>/dev/null | grep "^user:$user:" | head -n 1)
        entry=${entry%%[[:space:]]*}
        if [ "$entry" = "user:$user:$perms" ]; then
            ok "ACL $entry su $dir"
        else
            fail "su $dir serve l'ACL u:$user:$perms, non '${entry:-nessuna}' (setup-supervisor.sh)"
        fi
    done < <("$2")
}

# Il watchdog dei ruoli (#602), quando il progetto ha ruoli da sorvegliare (MONITORS): le unità
# template dell'host, le drop-in dell'istanza del progetto, il timer abilitato, l'utente, fuori
# dal gruppo dei ruoli e con le sole ACL sulla casella del progetto, e la copia di root.
step "Watchdog dei ruoli: $WATCHDOG_UNIT (#602)"
if [ "$MONITORS" != 1 ]; then
    ok "il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] come tabella): nessun watchdog dei ruoli"
else
    for unit in $OPS_WATCHDOG_UNITS; do
        if ! [ -f "$SYSTEMD_DIR/$unit" ]; then
            fail "$SYSTEMD_DIR/$unit non esiste (setup-supervisor.sh)"
        elif cmp -s "$SYSTEMD_DIR/$unit" <(render "$OPS_DIR/host/$unit"); then
            ok "$SYSTEMD_DIR/$unit coincide con ops/host/$unit"
        else
            warn "$SYSTEMD_DIR/$unit è diverso da ops/host/$unit"
        fi
    done
    for dropin in "$WATCHDOG_DROPIN" "$WATCHDOG_FAILED_DROPIN"; do
        if ! [ -f "$dropin" ]; then
            fail "$dropin non esiste (setup-supervisor.sh)"
        elif cmp -s "$dropin" <(render "$OPS_DIR/host/role-watchdog-project.conf"); then
            ok "$dropin coincide con ops/host/role-watchdog-project.conf"
        else
            warn "$dropin è diverso da ops/host/role-watchdog-project.conf con questi parametri"
        fi
    done
    enabled=$(systemctl is-enabled "$WATCHDOG_UNIT.timer" 2>/dev/null)
    if [ "$enabled" = enabled ]; then
        ok "$WATCHDOG_UNIT.timer è abilitato"
    else
        fail "$WATCHDOG_UNIT.timer non è abilitato (${enabled:-sconosciuto}): setup-supervisor.sh"
    fi
    if ! user_exists "$WATCHDOG_USER"; then
        fail "l'utente $WATCHDOG_USER non esiste (setup-supervisor.sh)"
    else
        ok "l'utente $WATCHDOG_USER esiste"
        if in_group "$WATCHDOG_USER"; then
            fail "$WATCHDOG_USER è nel gruppo $COORDINATION_GROUP: entra solo nella casella del suo progetto, con le ACL"
        fi
        check_acls "$WATCHDOG_USER" watchdog_acls
    fi
    check_root_path "$WATCHDOG_OPS_DIR/host"
    # shellcheck disable=SC2086  # nomi di file senza spazi
    check_root_files "$WATCHDOG_OPS_DIR" setup-supervisor.sh fail \
        $OPS_WATCHDOG_FILES
    # I ruoli accesi (#751), che il watchdog e la sentinella leggono nel flusso degli eventi al
    # posto dell'overlay: il file c'è, e dice i ruoli dell'overlay.
    roles_file=$STATE_PATH/$EVENTS_DIR/$EVENTS_ROLES
    roles_now=''
    if ! roles_expected=$(overlay_role_flags "$OVERLAY_FILE"); then
        warn "non leggo $OVERLAY_FILE: i ruoli accesi in $roles_file non si confrontano con l'overlay (#751)"
    elif ! [ -f "$roles_file" ] || ! IFS= read -r roles_now <"$roles_file" 2>/dev/null; then
        fail "$roles_file non esiste o non si legge: il watchdog e la sentinella dei ruoli non sanno quali ruoli sono accesi, e si fermano (#751; lo scrivono setup-supervisor.sh e devloop run al suo avvio)"
    elif [ "$roles_now" = "$roles_expected" ]; then
        ok "i ruoli accesi in $roles_file sono quelli dell'overlay: $roles_now"
    else
        fail "i ruoli accesi in $roles_file ('$roles_now') non sono quelli dell'overlay ($roles_expected): l'overlay è cambiato senza un setup o un riavvio di devloop; rieseguire setup-supervisor.sh (#751)"
    fi
fi

# La sentinella dei ruoli a riposo (#684), con il watchdog: le unità template dell'host, la drop-in
# dell'istanza, il servizio abilitato e attivo, l'utente, fuori dal gruppo dei ruoli e con le sole
# ACL sulla casella (in rest/ la scrittura del segnale di risveglio), e l'attraversamento della
# casella e di rest/ per devloop, che legge lo stato di riposo dei ruoli.
step "Sentinella dei ruoli a riposo: $SENTINEL_UNIT (#684)"
if [ "$MONITORS" != 1 ]; then
    ok "il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] come tabella): nessuna sentinella dei ruoli"
else
    for unit in $OPS_SENTINEL_UNITS; do
        if ! [ -f "$SYSTEMD_DIR/$unit" ]; then
            fail "$SYSTEMD_DIR/$unit non esiste (setup-supervisor.sh; ops/host/migrate.md, \"Il riposo dei ruoli (#684)\")"
        elif cmp -s "$SYSTEMD_DIR/$unit" <(render "$OPS_DIR/host/$unit"); then
            ok "$SYSTEMD_DIR/$unit coincide con ops/host/$unit"
        else
            warn "$SYSTEMD_DIR/$unit è diverso da ops/host/$unit"
        fi
    done
    if ! [ -f "$SENTINEL_DROPIN" ]; then
        fail "$SENTINEL_DROPIN non esiste (setup-supervisor.sh)"
    elif cmp -s "$SENTINEL_DROPIN" <(render "$OPS_DIR/host/role-sentinel-project.conf"); then
        ok "$SENTINEL_DROPIN coincide con ops/host/role-sentinel-project.conf"
    else
        warn "$SENTINEL_DROPIN è diverso da ops/host/role-sentinel-project.conf con questi parametri"
    fi
    enabled=$(systemctl is-enabled "$SENTINEL_UNIT.service" 2>/dev/null)
    if [ "$enabled" = enabled ]; then
        ok "$SENTINEL_UNIT.service è abilitato"
    else
        fail "$SENTINEL_UNIT.service non è abilitato (${enabled:-sconosciuto}): setup-supervisor.sh"
    fi
    active=$(systemctl is-active "$SENTINEL_UNIT.service" 2>/dev/null)
    if [ "$active" = active ]; then
        ok "$SENTINEL_UNIT.service è attivo"
    else
        fail "$SENTINEL_UNIT.service non è attivo (${active:-sconosciuto}): i ruoli a riposo non si svegliano (journalctl -u $SENTINEL_UNIT)"
    fi
    if ! user_exists "$SENTINEL_USER"; then
        fail "l'utente $SENTINEL_USER non esiste (setup-supervisor.sh)"
    else
        ok "l'utente $SENTINEL_USER esiste"
        if in_group "$SENTINEL_USER"; then
            fail "$SENTINEL_USER è nel gruppo $COORDINATION_GROUP: entra solo nella casella del suo progetto, con le ACL"
        fi
        check_acls "$SENTINEL_USER" sentinel_acls
    fi
    check_acls "$DEVLOOP_USER" rest_devloop_acls
fi

# Le sessioni dei ruoli all'avvio dell'host (#926), con il watchdog: l'unità template dell'host, la
# drop-in dell'istanza del progetto e l'istanza abilitata, che dopo un riavvio riapre le sessioni
# dei ruoli accesi. Non si avvia fuori dall'avvio dell'host: il suo stato attivo non si verifica.
step "Riapertura dei ruoli all'avvio dell'host: $ROLE_BOOT_UNIT (#926)"
if [ "$MONITORS" != 1 ]; then
    ok "il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] come tabella): nessuna sessione da riaprire all'avvio"
else
    for unit in $OPS_ROLE_BOOT_UNITS; do
        if ! [ -f "$SYSTEMD_DIR/$unit" ]; then
            fail "$SYSTEMD_DIR/$unit non esiste (setup-supervisor.sh; ops/host/migrate.md, \"Le sessioni dei ruoli all'avvio dell'host (#926)\")"
        elif cmp -s "$SYSTEMD_DIR/$unit" <(render "$OPS_DIR/host/$unit"); then
            ok "$SYSTEMD_DIR/$unit coincide con ops/host/$unit"
        else
            warn "$SYSTEMD_DIR/$unit è diverso da ops/host/$unit"
        fi
    done
    if ! [ -f "$ROLE_BOOT_DROPIN" ]; then
        fail "$ROLE_BOOT_DROPIN non esiste (setup-supervisor.sh)"
    elif cmp -s "$ROLE_BOOT_DROPIN" <(render "$OPS_DIR/host/role-boot-project.conf"); then
        ok "$ROLE_BOOT_DROPIN coincide con ops/host/role-boot-project.conf"
    else
        warn "$ROLE_BOOT_DROPIN è diverso da ops/host/role-boot-project.conf con questi parametri (eseguito da un altro operatore? --operator-uid è l'uid del proprietario di ROLES_CHECKOUT)"
    fi
    enabled=$(systemctl is-enabled "$ROLE_BOOT_UNIT.service" 2>/dev/null)
    if [ "$enabled" = enabled ]; then
        ok "$ROLE_BOOT_UNIT.service è abilitato"
    else
        fail "$ROLE_BOOT_UNIT.service non è abilitato (${enabled:-sconosciuto}): dopo un riavvio dell'host le sessioni dei ruoli non si riaprono (setup-supervisor.sh)"
    fi
    if [ -z "$ROLES_CHECKOUT" ]; then
        warn "manca ROLES_CHECKOUT: all'avvio dell'host $ROLE_BOOT_UNIT non riapre le sessioni dei ruoli"
    fi
fi

# Il riavvio periodico delle sessioni dei ruoli (#950), spento per default: senza
# ROLE_RESTART_HOUR il suo timer non deve essere abilitato; con, le unità template dell'host, le
# drop-in del servizio e del timer dell'istanza del progetto, e il timer abilitato e attivo.
step "Riavvio periodico delle sessioni dei ruoli: $ROLE_RESTART_UNIT (#950)"
enabled=$(systemctl is-enabled "$ROLE_RESTART_UNIT.timer" 2>/dev/null)
if [ -z "$ROLE_RESTART_HOUR" ]; then
    if [ "$enabled" = enabled ]; then
        warn "$ROLE_RESTART_UNIT.timer è abilitato, ma ROLE_RESTART_HOUR è vuoto: setup-supervisor.sh lo spegne"
    else
        ok "riavvio periodico spento (ROLE_RESTART_HOUR vuoto, il default)"
    fi
elif [ "$MONITORS" != 1 ]; then
    ok "il progetto non ha ruoli da sorvegliare (nessun [roles.supervisor] come tabella): nessuna sessione da riavviare"
else
    for unit in $OPS_ROLE_RESTART_UNITS; do
        if ! [ -f "$SYSTEMD_DIR/$unit" ]; then
            fail "$SYSTEMD_DIR/$unit non esiste (setup-supervisor.sh; ops/host/migrate.md, \"Il riavvio periodico delle sessioni dei ruoli (#950)\")"
        elif cmp -s "$SYSTEMD_DIR/$unit" <(render "$OPS_DIR/host/$unit"); then
            ok "$SYSTEMD_DIR/$unit coincide con ops/host/$unit"
        else
            warn "$SYSTEMD_DIR/$unit è diverso da ops/host/$unit"
        fi
    done
    for pair in "$ROLE_RESTART_DROPIN:role-restart-project.conf" \
        "$ROLE_RESTART_TIMER_DROPIN:role-restart-timer-project.conf"; do
        dropin=${pair%%:*} model=${pair#*:}
        if ! [ -f "$dropin" ]; then
            fail "$dropin non esiste (setup-supervisor.sh)"
        elif cmp -s "$dropin" <(render "$OPS_DIR/host/$model"); then
            ok "$dropin coincide con ops/host/$model"
        else
            warn "$dropin è diverso da ops/host/$model con questi parametri"
        fi
    done
    if [ "$enabled" = enabled ]; then
        ok "$ROLE_RESTART_UNIT.timer è abilitato"
    else
        fail "$ROLE_RESTART_UNIT.timer non è abilitato (${enabled:-sconosciuto}): con ROLE_RESTART_HOUR le sessioni dei ruoli non si riavviano (setup-supervisor.sh)"
    fi
    active=$(systemctl is-active "$ROLE_RESTART_UNIT.timer" 2>/dev/null)
    if [ "$active" = active ]; then
        ok "$ROLE_RESTART_UNIT.timer è attivo"
    else
        fail "$ROLE_RESTART_UNIT.timer non è attivo (${active:-sconosciuto}): setup-supervisor.sh"
    fi
fi

# La pulizia di done/ delle caselle (#707): le unità template dell'host, la drop-in dell'istanza
# del progetto, con la copia di root da cui gira mailbox.sh prune (quella del supervisore: una
# drop-in con un'altra copia, come quella del coordinatore ritirato, è diversa dal checkout), e il
# timer abilitato e attivo. La copia di mailbox.sh si verifica con le copie di root, sopra.
step "Pulizia di done/ delle caselle: $MAILBOX_UNIT (#707)"
for unit in $OPS_MAILBOX_UNITS; do
    if ! [ -f "$SYSTEMD_DIR/$unit" ]; then
        fail "$SYSTEMD_DIR/$unit non esiste (setup-supervisor.sh)"
    elif cmp -s "$SYSTEMD_DIR/$unit" <(render "$OPS_DIR/host/$unit"); then
        ok "$SYSTEMD_DIR/$unit coincide con ops/host/$unit"
    else
        warn "$SYSTEMD_DIR/$unit è diverso da ops/host/$unit"
    fi
done
if ! [ -f "$MAILBOX_DROPIN" ]; then
    fail "$MAILBOX_DROPIN non esiste (setup-supervisor.sh)"
elif MAILBOX_OPS_DIR=$SUPERVISOR_OPS_DIR \
    && cmp -s "$MAILBOX_DROPIN" <(render "$OPS_DIR/host/mailbox-prune-project.conf"); then
    ok "$MAILBOX_DROPIN coincide con ops/host/mailbox-prune-project.conf, dalla copia $SUPERVISOR_OPS_DIR"
else
    warn "$MAILBOX_DROPIN è diverso da ops/host/mailbox-prune-project.conf con questi parametri"
fi
enabled=$(systemctl is-enabled "$MAILBOX_UNIT.timer" 2>/dev/null)
if [ "$enabled" = enabled ]; then
    ok "$MAILBOX_UNIT.timer è abilitato"
else
    fail "$MAILBOX_UNIT.timer non è abilitato (${enabled:-sconosciuto}): setup-supervisor.sh"
fi
active=$(systemctl is-active "$MAILBOX_UNIT.timer" 2>/dev/null)
if [ "$active" = active ]; then
    ok "$MAILBOX_UNIT.timer è attivo"
else
    fail "$MAILBOX_UNIT.timer non è attivo (${active:-sconosciuto}): done/ delle caselle non si pulisce (systemctl start $MAILBOX_UNIT.timer)"
fi

# Il flusso degli eventi (#683): devloop run lo scrive nello state_dir, le sveglie dei ruoli lo
# leggono come sé stesse. Scrivibile solo da devloop (di DEVLOOP_USER, nessuna scrittura per il
# gruppo, gli altri o un'ACL), leggibile dai ruoli del progetto con le ACL di sola lettura di
# setup-supervisor.sh, anche di default per i segmenti nuovi.
step "Flusso degli eventi: $STATE_PATH/$EVENTS_DIR (#683)"
EVENTS_PATH=$STATE_PATH/$EVENTS_DIR
# check_events_writer PATH: PATH di DEVLOOP_USER, senza scrittura per altri, nemmeno con un'ACL.
check_events_writer() {
    local path=$1 owner mode writers
    read -r owner mode < <(stat -c '%U %a' "$path")
    if [ "$owner" != "$DEVLOOP_USER" ] || (( 8#$mode & 8#022 )); then
        fail "$path è $mode $owner: il flusso è di $DEVLOOP_USER e solo devloop lo scrive"
        return
    fi
    if command -v getfacl >/dev/null; then
        writers=$(getfacl -p --omit-header "$path" 2>/dev/null \
                      | grep -Ev '^(default:|user::|mask::|#)' \
                      | awk -F: '$3 ~ /w/ { print $1 ":" $2 ":" $3 }' || true)
        if [ -n "$writers" ]; then
            fail "$path ha un'ACL di scrittura ($(tr '\n' ' ' <<<"$writers" | sed 's/ $//')): solo devloop scrive il flusso"
            return
        fi
    fi
    ok "$path: $mode, $owner, scritto solo da devloop"
}
if [ -L "$EVENTS_PATH" ] || { [ -e "$EVENTS_PATH" ] && ! [ -d "$EVENTS_PATH" ]; }; then
    fail "$EVENTS_PATH non è una directory: le sveglie dei ruoli non leggono gli eventi"
elif ! [ -d "$EVENTS_PATH" ]; then
    warn "$EVENTS_PATH non esiste: le sveglie dei ruoli non hanno eventi finché setup-supervisor.sh non lo crea e devloop run non lo scrive"
else
    check_events_writer "$EVENTS_PATH"
    for file in "$EVENTS_PATH"/*; do
        [ -f "$file" ] && ! [ -L "$file" ] || continue
        check_events_writer "$file"
    done
    readers="$SUPERVISOR_USER:setup-supervisor.sh"
    # Il watchdog e la sentinella dei ruoli (#684): il lavoro trattenuto da devloop run, e la
    # sentinella anche gli eventi.
    for user in "$WATCHDOG_USER" "$SENTINEL_USER"; do
        [ "$MONITORS" = 1 ] && user_exists "$user" \
            && readers="$readers $user:setup-supervisor.sh"
    done
    for reader in $readers; do
        user=${reader%%:*}
        setup=${reader#*:}
        if command -v getfacl >/dev/null; then
            entries=$(getfacl -p --omit-header "$EVENTS_PATH" 2>/dev/null | sed 's/[[:space:]].*//' || true)
            for wanted in "user:$user:r-x" "default:user:$user:r--"; do
                if grep -qx "$wanted" <<<"$entries"; then
                    ok "ACL $wanted su $EVENTS_PATH"
                else
                    fail "su $EVENTS_PATH serve l'ACL $wanted, non '$(grep "^${wanted%:*}:" <<<"$entries" | head -n 1 || true)' ($setup)"
                fi
            done
            for file in "$EVENTS_PATH"/*; do
                [ -f "$file" ] && ! [ -L "$file" ] || continue
                check_read_acl "$user" "$file" "$setup"
            done
        fi
        if [ -f "$EVENTS_PATH/$EVENTS_ALIVE" ]; then
            check_as "$user" "$user legge $EVENTS_PATH/$EVENTS_ALIVE" \
                /usr/bin/bash -c '[ -r "$1" ]' _ "$EVENTS_PATH/$EVENTS_ALIVE"
        fi
    done
fi
# La regola dei sudoers dei ruoli per devloop-pinned watch (#683) non c'è più: le sveglie leggono
# il flusso. Un sudoers che la contiene ancora è di prima: si riesegue lo script del ruolo.
for installed in "$SUDOERS_FILE:setup-supervisor.sh"; do
    file=${installed%:*}
    [ -f "$file" ] && [ -r "$file" ] || continue
    if grep -Eq 'devloop-pinned[^,]* watch([ ,]|$)' "$file"; then
        fail "$file contiene ancora la regola dei sudoers per devloop-pinned watch, tolta dal #683: rieseguire ${installed##*:} (ops/host/migrate.md, \"Il flusso degli eventi per le sveglie dei ruoli (#683)\")"
    else
        ok "$file non ha la regola dei sudoers per devloop-pinned watch (#683)"
    fi
done

step "Utente degli agent $AGENT_USER (#415)"
STATE="$STATE_PATH"
for private in "$DEVLOOP_KEY_DIR" "$STATE" "$STATE/config.local.toml" "$STATE/project.toml"; do
    check_as "$AGENT_USER" "$AGENT_USER non legge $private" /usr/bin/bash -c '! [ -r "$1" ]' _ "$private"
done
check_as "$AGENT_USER" "$AGENT_USER non attraversa $DEVLOOP_KEY_DIR" /usr/bin/bash -c '! [ -x "$1" ]' _ "$DEVLOOP_KEY_DIR"
# Le voci dello state_dir, tranne i worktree e la directory condivisa: né lette né attraversate,
# così nemmeno un file in una directory non elencabile è alla sua portata.
for entry in "$STATE"/* "$STATE"/.[!.]*; do
    [ -e "$entry" ] || [ -L "$entry" ] || continue
    case $(basename "$entry") in worktrees | agent-shared) continue ;; esac
    check_as "$AGENT_USER" "$AGENT_USER non legge né attraversa $entry" \
        /usr/bin/bash -c '! [ -r "$1" ] && ! { [ -d "$1" ] && [ -x "$1" ]; }' _ "$entry"
done
# Le directory che contengono ciò che devloop crea per gli agent: vi entra ma non le scrive,
# così non sostituisce né collega quello che devloop vi apre (#415).
for container in "$STATE/worktrees" "$STATE/agent-shared" "$STATE/agent-shared/schemas" \
    "$STATE/agent-shared/turns" "$STATE/agent-shared/tmp"; do
    check_as "$AGENT_USER" "$AGENT_USER entra in $container ma non lo scrive" \
        /usr/bin/bash -c '[ -r "$1" ] && [ -x "$1" ] && ! [ -w "$1" ]' _ "$container"
done
# I metadati git: chi li scrive fa eseguire a devloop un hook suo quando committa.
check_as "$AGENT_USER" "$AGENT_USER non scrive nulla in $DEVLOOP_CLONE/.git" \
    /usr/bin/bash -c '[ -z "$(find "$1" -writable -print -quit 2>/dev/null)" ]' _ "$DEVLOOP_CLONE/.git"
# git come utente degli agent in un worktree di $DEVLOOP_USER (#500): come in un turno, devloop
# passa con `sudo -n -E` safe.directory per quel worktree soltanto (GIT_CONFIG_*), e git non lo
# rifiuta per "dubious ownership". Si prova sul primo worktree che c'è, senza scrivervi nulla.
GIT_PROBE='export PATH=/usr/bin:/bin GIT_OPTIONAL_LOCKS=0; git -C "$1" status --porcelain >/dev/null'
GIT_WORKTREE=
for entry in "$STATE"/worktrees/*/; do
    [ -e "${entry%/}/.git" ] && { GIT_WORKTREE=${entry%/}; break; }
done
if [ -n "$GIT_WORKTREE" ]; then
    check_as "$DEVLOOP_USER" "$AGENT_USER esegue git in $GIT_WORKTREE con il suo safe.directory" \
        /usr/bin/env GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory \
        "GIT_CONFIG_VALUE_0=$GIT_WORKTREE" \
        sudo -n -E -u "$AGENT_USER" -- /usr/bin/bash -c "$GIT_PROBE" _ "$GIT_WORKTREE"
else
    warn "nessun worktree in $STATE/worktrees: git come $AGENT_USER non verificato (lo verifica devloop all'avvio)"
fi
OVERLAY="$STATE/config.local.toml"
if [ -f "$OVERLAY" ] && python3 -I -B - "$OVERLAY" "$AGENT_USER" <<'EOF'
import sys, tomllib
data = tomllib.load(open(sys.argv[1], 'rb'))
sys.exit(0 if data.get('agent_user', {}).get('name') == sys.argv[2] else 1)
EOF
then
    ok "$OVERLAY imposta [agent_user] name = \"$AGENT_USER\""
else
    fail "$OVERLAY non imposta [agent_user] name = \"$AGENT_USER\": gli agent girerebbero come $DEVLOOP_USER"
fi

step "File delle CLI di $AGENT_USER: un turno non li cambia per i turni dopo (#438)"
actual=$(stat -c '%a %U' "$AGENT_HOME" 2>/dev/null)
if [ "$actual" = '1770 root' ]; then
    ok "$AGENT_HOME: 1770, root"
else
    fail "$AGENT_HOME è ${actual:-assente}, deve essere 1770 root (setup-agent-user.sh)"
fi
# Come il controllo all'avvio di devloop (devloop/agentuser.py), come l'utente degli agent:
# fixed PATH, PATH non è scrivibile né suo, e né PATH né una directory sopra si crea, si rinomina
# o si rimuove (in una directory scrivibile solo lo sticky bit protegge una voce, e solo se né la
# voce né la directory sono sue), e un link lungo il percorso porta, un passo alla volta, a un
# percorso fixed (un link illeggibile o una catena che non finisce è rifiutata); sealed PATH,
# nemmeno nulla dentro PATH è scrivibile o suo, tutto è leggibile e le directory attraversabili,
# e un link dentro porta a un percorso sealed; bin PATH, anche il file a cui porta PATH, e la sua
# directory sigillata. Solo gli strumenti del sistema: il PATH dell'utente degli agent comincia
# da ~/.local/bin, che controlla proprio sull'installazione da rifiutare.
CLI_PROBE='PATH=/usr/bin:/bin; me=$(id -u); bad=0; n=0
declare -A seen
mine() { [ "$(stat -c %u -- "$1" 2>/dev/null)" = "$me" ]; }
no() { printf "    %s %s\n" "$1" "$2" >&2; bad=1; }
to() {
    n=$((n + 1))
    if [ "$2" -ge 40 ] || [ "$n" -gt 1000 ] || ! T=$(readlink -- "$1"); then
        no "link non seguibile:" "$1"; return 1
    fi
    case $T in /*) ;; *) T=${1%/*}/$T ;; esac
}
fixed() {
    [ -e "$1" ] && [ -w "$1" ] && no "scrivibile:" "$1"
    above "$1" "${2:-0}"
}
above() {
    local q=$1 h=$2 d
    while [ "$q" != / ] && [ -n "$q" ]; do
        mine "$q" && no "suo:" "$q"
        d=${q%/*}; d=${d:-/}
        if [ -w "$d" ]; then
            if ! [ -e "$q" ] && ! [ -L "$q" ]; then no "creabile:" "$q"
            elif ! [ -k "$d" ] || mine "$q" || mine "$d"; then no "sostituibile:" "$q"; fi
        fi
        [ -L "$q" ] && to "$q" "$h" && fixed "$T" $((h + 1))
        q=$d
    done
}
sealed() {
    local c l w
    fixed "$1"
    [ -e "$1" ] && c=$(readlink -e -- "$1") || return 0
    [ -n "${seen[$c]}" ] && return 0
    seen[$c]=1
    w=$(find -H "$1" \( -writable -o -user "$me" \) -print -quit 2>/dev/null)
    [ -z "$w" ] || no "scrivibile o suo:" "$w"
    w=$(find -H "$1" ! -type l \( ! -readable -o -type d ! -executable \) -print -quit 2>/dev/null)
    [ -z "$w" ] || no "illeggibile:" "$w"
    while IFS= read -r -d "" l; do
        to "$l" 0 && sealed "$T"
    done < <(find -H "$1" -mindepth 1 -type l -print0 2>/dev/null)
}
case $1 in
    fixed) fixed "$2" ;;
    cli) if [ -e "$2" ] || [ -L "$2" ]; then
             { [ -d "$2" ] && ! [ -L "$2" ] && [ -k "$2" ]; } || no "senza sticky bit:" "$2"
             { [ -w "$2" ] && [ -x "$2" ]; } || no "non scrivibile:" "$2"
         fi
         above "$2" 0 ;;
    sealed) sealed "$2" ;;
    bin) fixed "$2"
         t=$(readlink -e -- "$2") && [ "$t" != "$2" ] && { fixed "$t"; sealed "${t%/*}"; } ;;
esac
[ "$bad" = 0 ]'
for dir in "${AGENT_CLI_DIRS[@]}"; do
    check_dir "$AGENT_HOME/$dir" 1770 root
    check_as "$AGENT_USER" "$AGENT_USER scrive in $AGENT_HOME/$dir, con lo sticky bit, e non la sostituisce (#517)" \
        /usr/bin/bash -c "$CLI_PROBE" _ cli "$AGENT_HOME/$dir"
done
for entry in "${AGENT_CLI_SEALED[@]}"; do
    check_as "$AGENT_USER" "$AGENT_USER non scrive né sostituisce $AGENT_HOME/$entry" \
        /usr/bin/bash -c "$CLI_PROBE" _ sealed "$AGENT_HOME/$entry"
done
for cli in "${AGENT_CLIS[@]}"; do
    check_as "$AGENT_USER" "$AGENT_USER non scrive né sostituisce $AGENT_HOME/.local/bin/$cli e il file a cui porta" \
        /usr/bin/bash -c "$CLI_PROBE" _ bin "$AGENT_HOME/.local/bin/$cli"
done
# Le directory delle CLI contengono solo le voci della lista (#517), come controlla devloop prima
# di ogni turno: una voce sconosciuta, o di un altro tipo, è un errore. Che le voci sigillate e
# le directory delle CLI siano di root lo controllano le verifiche qui sopra.
for dir in "${AGENT_CLI_DIRS[@]}"; do
    [ -d "$AGENT_HOME/$dir" ] && ! [ -L "$AGENT_HOME/$dir" ] || continue
    bad=0
    while IFS= read -r -d '' record && IFS= read -r -d '' target; do
        type=${record%%/*} name=${record#*/}
        if agent_cli_entry_known "$dir" "$name" "$type" "$target" "$AGENT_HOME"; then
            known=0
        else
            known=$?
        fi
        case $known in
            1) fail "$AGENT_HOME/$dir/$name non è nella lista AGENT_CLI_ALLOWED: devloop rifiuta i turni finché c'è (rimuoverla come $AGENT_USER a loop fermo, o aggiungerla con una PR)"; bad=1 ;;
            2) fail "$AGENT_HOME/$dir/$name è di tipo $type, che la lista AGENT_CLI_ALLOWED non ammette per quel nome"; bad=1 ;;
            3) fail "$AGENT_HOME/$dir/$name è un link a $target, fuori dalla directory che AGENT_CLI_LINKS ammette per quel nome: devloop rifiuta i turni finché c'è (rimuoverlo come $AGENT_USER a loop fermo)"; bad=1 ;;
            4) fail "$AGENT_HOME/$dir/$name è un link a $target, che non è un file regolare (un altro link, che potrebbe uscire dalla directory, o nulla): devloop rifiuta i turni finché c'è (rimuoverlo come $AGENT_USER a loop fermo)"; bad=1 ;;
        esac
    done < <(find "$AGENT_HOME/$dir" -mindepth 1 -maxdepth 1 -printf '%y/%f\0%l\0' 2>/dev/null)
    [ "$bad" = 1 ] || ok "$AGENT_HOME/$dir contiene solo voci della lista"
done
# Le memorie di codex spente in modo esplicito (#517), come controlla devloop all'avvio: i turni
# di codex girano in parallelo, e nessuno deve rileggere ciò che un altro lascia in
# memories_1.sqlite.
if codex_why=$(codex_memories "$AGENT_HOME/.codex/config.toml"); then
    ok "$AGENT_HOME/.codex/config.toml imposta [features] memories = false"
else
    fail "${codex_why:-$AGENT_HOME/.codex/config.toml non si legge}: devloop non parte (setup-agent-user.sh aggiunge [features] memories = false)"
fi
# Le directory di cui agy si fida (#572): al più quella dei worktree dello state_dir, dove girano
# i turni. Una home intera, o una directory fuori dallo state_dir, è un avviso.
AGY_SETTINGS="$AGENT_HOME/.gemini/antigravity-cli/settings.json"
if agy_why=$(agy_trusted_workspaces check "$AGY_SETTINGS" "$STATE" "$DEVLOOP_HOME" \
        "$SUPERVISOR_HOME" "$AGENT_HOME"); then
    ok "$AGY_SETTINGS: trustedWorkspaces non nomina home né directory fuori da $STATE"
else
    while IFS= read -r line; do
        [ -n "$line" ] && warn "$line (al più [\"$STATE/worktrees\"]: setup-agent-user.sh)"
    done <<<"${agy_why:-$AGY_SETTINGS non si legge}"
fi
# Le voci che le CLI creano al primo uso (#494): restano dell'utente degli agent, che le scrive.
for entry in "${AGENT_CLI_WRITABLE[@]}"; do
    check_as "$AGENT_USER" "$AGENT_USER scrive in $AGENT_HOME/$entry (setup-agent-user.sh)" \
        /usr/bin/bash -c '[ -d "$1" ] && ! [ -L "$1" ] && [ -w "$1" ] && [ -x "$1" ]' _ \
        "$AGENT_HOME/$entry"
done

step "Radice della home di $AGENT_USER: file della shell e di avvio di root, solo le voci delle liste (ADR 0011, D6, #792)"
# I segnaposto di root di AGENT_HOME_SEALED (setup-agent-user.sh): ognuno esiste ed è di root,
# con tutto ciò che contiene, e l'utente degli agent non lo scrive né lo sostituisce (la prova
# delle voci sigillate qui sopra). Senza, un turno lascerebbe un file della shell, di git o di un
# gestore di pacchetti che i turni dopo leggono.
for spec in "${AGENT_HOME_SEALED[@]}"; do
    path=$AGENT_HOME/${spec%:*}
    if ! [ -e "$path" ] && ! [ -L "$path" ]; then
        fail "$path non esiste: senza il segnaposto di root $AGENT_USER può crearlo, e un turno lo lascerebbe ai turni dopo (setup-agent-user.sh)"
        continue
    fi
    not_root=$(find "$path" ! -user root -print -quit 2>/dev/null)
    if [ "$not_root" = "$path" ]; then
        fail "$path è di $(stat -c %U -- "$path"), deve essere un segnaposto di root (setup-agent-user.sh)"
    elif [ -n "$not_root" ]; then
        fail "$not_root, dentro $path, è di $(stat -c %U -- "$not_root"), deve essere di root (setup-agent-user.sh)"
    else
        ok "$path: di root"
    fi
    check_as "$AGENT_USER" "$AGENT_USER non scrive né sostituisce $path" \
        /usr/bin/bash -c "$CLI_PROBE" _ sealed "$path"
done
# Alla radice solo le directory delle CLI, le voci sigillate e quelle di AGENT_HOME_ALLOWED, del
# loro tipo: una voce nuova è ciò che un turno ha lasciato, o che una CLI crea e la lista non ha.
bad=0
while IFS= read -r -d '' record; do
    type=${record%%/*} name=${record#*/}
    agent_home_entry_known "$name" "$type"
    case $? in
        1) fail "$AGENT_HOME/$name non è nella lista AGENT_HOME_ALLOWED delle voci ammesse alla radice della home: un turno vi lascerebbe ciò che i turni dopo leggono (rimuoverla come $AGENT_USER a loop fermo, o aggiungerla alla lista con una PR)"; bad=1 ;;
        2) fail "$AGENT_HOME/$name è di tipo $type, che la lista AGENT_HOME_ALLOWED non ammette per quel nome (rimuoverla come $AGENT_USER a loop fermo)"; bad=1 ;;
    esac
done < <(find "$AGENT_HOME" -mindepth 1 -maxdepth 1 -printf '%y/%f\0' 2>/dev/null)
[ "$bad" = 1 ] || ok "$AGENT_HOME contiene alla radice solo voci delle liste"

step "cron, at e linger di $AGENT_USER (ADR 0011, D7, #792)"
# Nessun lavoro che un altro servizio avvia per l'utente degli agent fuori da un turno: crontab e
# at sono rifiutati nell'unità (NoNewPrivileges=yes, le prove delle unità qui sotto); come secondo
# strato, i file allow e deny non gli permettono di usarli, le code non hanno suoi lavori, e non ha
# il linger (il gestore utente di systemd, e i suoi timer, partirebbe senza una sessione).
case $(jobs_access "$CRON_ALLOW" "$CRON_DENY" "$AGENT_USER" allow) in
    allow-absent) ok "$AGENT_USER non può usare cron: $CRON_ALLOW non lo nomina" ;;
    deny-named) ok "$AGENT_USER non può usare cron: $CRON_DENY lo nomina" ;;
    allow-named) fail "$AGENT_USER può usare cron: $CRON_ALLOW lo nomina, e un turno lascerebbe comandi che cron esegue dopo, fuori dalla sua unità (toglierlo a mano)" ;;
    deny-absent) fail "$AGENT_USER può usare cron: $CRON_DENY non lo nomina, e un turno lascerebbe comandi che cron esegue dopo, fuori dalla sua unità (setup-agent-user.sh lo aggiunge)" ;;
    *) fail "$AGENT_USER può usare cron: né $CRON_ALLOW né $CRON_DENY esistono, e un turno lascerebbe comandi che cron esegue dopo, fuori dalla sua unità (setup-agent-user.sh lo mette in $CRON_DENY)" ;;
esac
case $(jobs_access "$AT_ALLOW" "$AT_DENY" "$AGENT_USER" deny) in
    allow-absent) ok "$AGENT_USER non può usare at: $AT_ALLOW non lo nomina" ;;
    deny-named) ok "$AGENT_USER non può usare at: $AT_DENY lo nomina" ;;
    none) ok "$AGENT_USER non può usare at: né $AT_ALLOW né $AT_DENY esistono, e at ammette solo root" ;;
    allow-named) fail "$AGENT_USER può usare at: $AT_ALLOW lo nomina, e un turno lascerebbe comandi che at esegue dopo, fuori dalla sua unità (toglierlo a mano)" ;;
    *) fail "$AGENT_USER può usare at: $AT_DENY non lo nomina, e un turno lascerebbe comandi che at esegue dopo, fuori dalla sua unità (setup-agent-user.sh lo aggiunge)" ;;
esac
jobs=$(queued_jobs "$AGENT_USER")
if [ -n "$jobs" ]; then
    while IFS= read -r job; do
        fail "$job è un lavoro di $AGENT_USER in coda, che cron o at eseguirebbero fuori da un turno (toglierlo a loop fermo: crontab -r -u $AGENT_USER per la crontab, atq e atrm per at)"
    done <<<"$jobs"
else
    ok "nessun lavoro di $AGENT_USER nelle code di cron e at"
fi
linger=$(host_path "$LINGER_DIR/$AGENT_USER")
if [ -e "$linger" ] || [ -L "$linger" ]; then
    fail "$AGENT_USER ha il linger ($LINGER_DIR/$AGENT_USER): il suo gestore utente di systemd, con i suoi timer, gira senza una sessione (setup-agent-user.sh lo toglie con loginctl disable-linger)"
else
    ok "$AGENT_USER senza linger"
fi

# Il /tmp condiviso (#787): su un tmpfs occupa RAM, e le cache dei turni e dei test lo riempiono.
# Solo avvisi, che non cambiano il codice di uscita: l'occupazione oltre SHARED_TMP_MAX_PERCENT
# di un tmpfs, e le directory dell'utente degli agent direttamente sotto /tmp non modificate da
# più di SHARED_TMP_MAX_DAYS giorni, senza seguire link. Nulla si toglie: la pulizia delle cache è
# di clean-agent-tmp.sh, a loop fermo.
step "$SHARED_TMP condiviso: occupazione e directory vecchie di $AGENT_USER (#787)"
CLEAN_AGENT_TMP="ops/host/migrate.md, «Il /tmp condiviso e le cache degli agent (#787)»"
if ! [ -d "$(host_path "$SHARED_TMP")" ]; then
    say "  $SHARED_TMP non esiste: nulla da verificare"
elif ! tmp_usage=$(shared_tmp_usage); then
    warn "l'occupazione di $SHARED_TMP non si legge (df)"
else
    read -r tmp_type tmp_percent <<<"$tmp_usage"
    if [ "$tmp_type" != tmpfs ]; then
        ok "$SHARED_TMP non è un tmpfs ($tmp_type, occupazione $tmp_percent%)"
    elif [ "$tmp_percent" -gt "$SHARED_TMP_MAX_PERCENT" ]; then
        warn "$SHARED_TMP è un tmpfs, che occupa RAM, oltre la soglia (occupazione $tmp_percent%, soglia $SHARED_TMP_MAX_PERCENT%): le cache dei turni si tolgono con clean-agent-tmp.sh a loop fermo ($CLEAN_AGENT_TMP)"
    else
        ok "$SHARED_TMP è un tmpfs entro la soglia (occupazione $tmp_percent%, soglia $SHARED_TMP_MAX_PERCENT%)"
    fi
fi
if [ -d "$(host_path "$SHARED_TMP")" ]; then
    if ! user_exists "$AGENT_USER"; then
        say "  $AGENT_USER non esiste: nessuna sua directory in $SHARED_TMP da verificare"
    elif ! mapfile -d '' tmp_old < <(shared_tmp_dirs "$AGENT_USER" "$SHARED_TMP_MAX_DAYS") \
        || ! wait "$!"; then
        warn "le directory di $AGENT_USER in $SHARED_TMP non si leggono (find)"
    elif [ "${#tmp_old[@]}" = 0 ]; then
        ok "nessuna directory di $AGENT_USER in $SHARED_TMP non modificata da più di $SHARED_TMP_MAX_DAYS giorni"
    else
        for entry in "${tmp_old[@]}"; do
            warn "$(shared_tmp_shown "$entry") è una directory di $AGENT_USER non modificata da più di $SHARED_TMP_MAX_DAYS giorni: un residuo dei turni o dei loro test; le cache (${AGENT_TMP_CACHES[*]}) le toglie clean-agent-tmp.sh a loop fermo, il resto l'operatore ($CLEAN_AGENT_TMP)"
        done
    fi
fi

# I browser di Playwright dell'utente degli agent (#1065), con [playwright] browsers del file del
# progetto o dell'overlay; spenta (il default), nulla da verificare. Altrimenti è un errore se il
# package-lock.json di origin/DEFAULT_BRANCH del clone di devloop (letto come DEVLOOP_USER, senza
# rete) manca, non ha un formato di npm da 1 a 3, non ha playwright-core o ne ha versioni diverse,
# e se la cache di Playwright di AGENT_HOME non ha, per quella versione, i browser chiesti con le
# loro revisioni complete, secondo il registro che playwright-browsers.sh vi scrive: un browser
# assente, o di un'altra versione quando il lockfile cambia, si installa ripetendo quel passo. Le
# verifiche sono di ops/host/playwright-browsers.py, lo stesso dell'installazione.
step "Browser di Playwright di $AGENT_USER ([playwright] browsers, #1065)"
PLAYWRIGHT_HELPER=$OPS_DIR/host/playwright-browsers.py
if ! pw_browsers=$(python3 -I -B "$PLAYWRIGHT_HELPER" option "$STATE_PATH/project.toml" \
        "$STATE_PATH/config.local.toml" 2>&1); then
    fail "[playwright] browsers non si legge: $pw_browsers"
elif [ -z "$pw_browsers" ]; then
    say "  [playwright] browsers è spenta (il default): nessun browser da verificare"
else
    read -ra pw_wanted <<<"$pw_browsers"
    pw_lock=(env GIT_OPTIONAL_LOCKS=0 /usr/bin/git -C "$DEVLOOP_CLONE" cat-file blob
             "refs/remotes/origin/$DEFAULT_BRANCH:package-lock.json")
    [ "$(id -un)" = "$DEVLOOP_USER" ] || pw_lock=(sudo -u "$DEVLOOP_USER" -H -- "${pw_lock[@]}")
    if [ "$DRY_RUN" = 1 ] && [ "${pw_lock[0]}" = sudo ]; then
        run "${pw_lock[@]}"
        say "  (--dry-run) il confronto di ${pw_wanted[*]} con il lockfile si fa senza --dry-run"
    elif ! pw_lockfile=$("${pw_lock[@]}" 2>/dev/null); then
        fail "package-lock.json non si legge da origin/$DEFAULT_BRANCH di $DEVLOOP_CLONE: con [playwright] browsers il lockfile del ramo principale è richiesto"
    elif ! pw_verdicts=$(printf '%s\n' "$pw_lockfile" | python3 -I -B "$PLAYWRIGHT_HELPER" check \
            "$AGENT_HOME/.cache/devloop-playwright.json" "$AGENT_HOME/.cache/ms-playwright" \
            "${pw_wanted[@]}" 2>&1); then
        fail "i browser di Playwright non si verificano: $pw_verdicts"
    else
        while IFS=$'\t' read -r pw_verdict pw_text; do
            case $pw_verdict in
                ok) ok "$pw_text" ;;
                *) fail "$pw_text" ;;
            esac
        done <<<"$pw_verdicts"
    fi
fi

step "sudoers dell'utente degli agent ($AGENT_SUDOERS_FILE)"
check_sudoers "$AGENT_SUDOERS_FILE" sudoers-agent setup-agent-user.sh

# L'ambiente isolato che devloop prepara arriva all'utente degli agent (#496), come al controllo
# all'avvio di devloop (devloop/agentuser.py): una variabile di prova passata come $DEVLOOP_USER
# con lo stesso `sudo -n -E` dei turni e letta da /usr/bin/bash. sudo-rs, il default di Ubuntu,
# ignora -E anche con SETENV: serve sudo 1.9.
step "Ambiente dei turni: sudo -E come $DEVLOOP_USER verso $AGENT_USER (#496)"
SUDO_FIX='update-alternatives --set sudo /usr/bin/sudo.ws'
probe_value="devloop-env-probe-$$-$RANDOM"
env_cmd=(env DEVLOOP_ENV_PROBE="$probe_value" sudo -n -E -u "$AGENT_USER" --
         /usr/bin/bash -c 'printf %s "$DEVLOOP_ENV_PROBE"')
[ "$(id -un)" = "$DEVLOOP_USER" ] || env_cmd=(sudo -u "$DEVLOOP_USER" -H -- "${env_cmd[@]}")
if [ "$DRY_RUN" = 1 ]; then
    run sudo --version
    run "${env_cmd[@]}"
else
    sudo_version=$(sudo --version 2>/dev/null | head -n 1)
    case $sudo_version in
        sudo-rs*) fail "sudo è $sudo_version: ignora -E e gli agent girerebbero senza l'ambiente che devloop prepara; serve sudo 1.9: $SUDO_FIX" ;;
        '') warn 'sudo --version non risponde' ;;
        *) ok "sudo: $sudo_version" ;;
    esac
    # Con stderr: un avviso di sudo, come quello di sudo-rs su -E, è già un esito diverso.
    env_out=$("${env_cmd[@]}" 2>&1)
    env_status=$?
    env_detail=$(printf '%s' "${env_out:0:300}" | tr '\n' ' ')
    if [ "$env_status" = 0 ] && [ "$env_out" = "$probe_value" ]; then
        ok "l'ambiente arriva a $AGENT_USER con sudo -E"
    else
        case $env_detail in
            *sudo-rs* | *"'-E' is ignored"* | *'not supported'*)
                reason="sudo-rs ignora -E: $SUDO_FIX" ;;
            *'preserve the environment'*)
                reason="manca il tag SETENV nel sudoers ($AGENT_SUDOERS_FILE, setup-agent-user.sh)" ;;
            *) reason="sudo-rs ignora -E ($SUDO_FIX); con sudo 1.9 serve il tag SETENV nel sudoers" ;;
        esac
        fail "l'ambiente non arriva a $AGENT_USER con sudo -E (uscita $env_status): $reason${env_detail:+ [sudo: $env_detail]}"
    fi
fi

step "Lock per repository: $REPO_LOCK_DIR (ADR 0006, R8)"
if [ ! -d "$REPO_LOCK_DIR" ]; then
    fail "$REPO_LOCK_DIR non esiste (setup-devloop.sh, systemd-tmpfiles)"
else
    actual=$(stat -c '%a %G' "$REPO_LOCK_DIR")
    if [ "$actual" = "3770 $REPO_LOCK_GROUP" ]; then
        ok "$REPO_LOCK_DIR: 3770, gruppo $REPO_LOCK_GROUP"
    else
        fail "$REPO_LOCK_DIR è $actual, deve essere 3770 del gruppo $REPO_LOCK_GROUP"
    fi
    owner=$(stat -c '%U' "$REPO_LOCK_DIR")
    [ "$owner" = root ] && ok "$REPO_LOCK_DIR è di root" \
        || fail "$REPO_LOCK_DIR è di $owner, deve essere di root"
fi
if id -nG "$DEVLOOP_USER" 2>/dev/null | tr ' ' '\n' | grep -qxF "$REPO_LOCK_GROUP"; then
    ok "$DEVLOOP_USER è nel gruppo $REPO_LOCK_GROUP"
else
    fail "$DEVLOOP_USER non è nel gruppo $REPO_LOCK_GROUP (setup-devloop.sh)"
fi
# Il gruppo è solo degli utenti devloop: un agent che vi entrasse potrebbe tenere il lock d'altri.
for user in "$AGENT_USER" "$SUPERVISOR_USER"; do
    [ "$user" = "$DEVLOOP_USER" ] && continue
    if id -nG "$user" 2>/dev/null | tr ' ' '\n' | grep -qxF "$REPO_LOCK_GROUP"; then
        fail "$user è nel gruppo $REPO_LOCK_GROUP: deve restarne fuori"
    fi
done
check_as "$AGENT_USER" "$AGENT_USER non entra in $REPO_LOCK_DIR" \
    /usr/bin/bash -c '! [ -x "$1" ]' _ "$REPO_LOCK_DIR"
if [ ! -f "$TMPFILES_FILE" ]; then
    fail "$TMPFILES_FILE non esiste (setup-devloop.sh): $REPO_LOCK_DIR non tornerebbe dopo un riavvio"
elif cmp -s "$TMPFILES_FILE" <(render "$OPS_DIR/host/tmpfiles-devloop-repos.conf"); then
    ok "$TMPFILES_FILE coincide con ops/host/tmpfiles-devloop-repos.conf"
else
    warn "$TMPFILES_FILE è diverso da ops/host/tmpfiles-devloop-repos.conf con questi parametri"
fi
if [ -f "$OVERLAY" ] && python3 -I -B - "$OVERLAY" "$REPO_LOCK_DIR" <<'EOF'
import sys, tomllib
data = tomllib.load(open(sys.argv[1], 'rb'))
sys.exit(0 if data.get('repo_lock_dir') == sys.argv[2] else 1)
EOF
then
    ok "$OVERLAY imposta repo_lock_dir = \"$REPO_LOCK_DIR\""
else
    fail "$OVERLAY non imposta repo_lock_dir = \"$REPO_LOCK_DIR\": un altro dispatcher sullo stesso repository non sarebbe escluso"
fi

step "Servizio $SERVICE_NAME"
# shared_newer FILE MODELLO (#916): avvisa se FILE, condiviso fra i progetti dell'host, ha una
# versione più recente di ops/host/MODELLO di questo checkout, che il setup da qui conserva; 1,
# senza avvisi, se non la ha (o FILE non ha una versione leggibile).
shared_newer() {
    local installed source
    installed=$(ops_shared_version "$1") || return 1
    source=$(ops_shared_version "$OPS_DIR/host/$2") || source=0
    ((installed > source)) || return 1
    warn "$1 è più recente di ops/host/$2 di questo checkout (versione $installed, il checkout ha la $source): viene da un checkout più nuovo, e il setup da questo lo conserva (#916)"
}

check_unit() {
    local file=$1 template=$2
    if [ ! -f "$file" ]; then
        fail "$file non esiste (setup-devloop.sh)"
    elif cmp -s "$file" <(render "$OPS_DIR/host/$template"); then
        ok "$file coincide con ops/host/$template"
    elif shared_newer "$file" "$template"; then
        :
    else
        warn "$file è diverso da ops/host/$template con questi parametri"
    fi
}
check_unit "$UNIT_FILE" "$UNIT_TEMPLATE"
[ -z "$DROPIN_FILE" ] || check_unit "$DROPIN_FILE" devloop-project.conf
# L'OnFailure= del servizio (#593): l'avviso all'operatore di un servizio caduto.
check_unit "$FAILED_UNIT_FILE" devloop-failed@.service
# L'avviso della scadenza della manutenzione dell'host (#705): il timer, abilitato, e la sua unità.
check_unit "$MAINTENANCE_UNIT_FILE" devloop-maintenance@.service
check_unit "$MAINTENANCE_TIMER_FILE" devloop-maintenance@.timer
enabled=$(systemctl is-enabled "$MAINTENANCE_UNIT.timer" 2>/dev/null)
if [ "$enabled" = enabled ]; then
    ok "$MAINTENANCE_UNIT.timer è abilitato"
else
    warn "$MAINTENANCE_UNIT.timer non è abilitato (${enabled:-sconosciuto}): la scadenza di una manutenzione dell'host non avvisa l'operatore (setup-devloop.sh)"
fi
# Un repository, un host (ADR 0006, R8): nessun'altra unità di devloop di questo host lo gestisce.
for other in "$SYSTEMD_DIR"/devloop*.service "$SYSTEMD_DIR"/devloop@*.service.d/project.conf; do
    [ -f "$other" ] || continue
    [ "$other" = "$UNIT_FILE" ] || [ "$other" = "$DROPIN_FILE" ] && continue
    if grep -qixF "Description=devloop continuous loop ($REPO)" "$other"; then
        fail "$other gestisce anche $REPO: un repository, un servizio"
    fi
done
state=$(systemctl is-active "$SERVICE_NAME" 2>/dev/null)
# La pausa dell'operatore (#685): il servizio fermo è la pausa, finché l'operatore non la toglie.
pause=$(ops_pause_start) || pause=''
if [ -n "$pause" ]; then
    say "  in pausa per ordine dell'operatore dal $(date -u -d "@$pause" +%Y-%m-%dT%H:%M:%SZ): devloop run non parte finché l'operatore non la toglie (devloop resume)"
fi
# I ruoli spenti per ordine dell'operatore (#748): le sessioni dei ruoli chiuse sono lo stato.
roles_off=$(ops_roles_off) || roles_off=''
if [ -n "$roles_off" ]; then
    say "  ruoli spenti per ordine dell'operatore dal $(date -u -d "@${roles_off%% *}" +%Y-%m-%dT%H:%M:%SZ): le loro sessioni sono chiuse finché l'operatore non li riaccende (devloop resume)"
fi
# La manutenzione dell'host (#705): il servizio fermo è la manutenzione, finché non la si chiude.
maintenance=$(ops_maintenance) || maintenance=''
if [ -n "$maintenance" ]; then
    say "  in manutenzione $(ops_maintenance_text "$maintenance"): devloop run non fa tick e devloop pin si rifiuta finché non la si chiude (devloop maintenance end)"
fi
case $state in
    active) ok "$SERVICE_NAME è attivo" ;;
    failed) fail "$SERVICE_NAME è fallito: journalctl -u $SERVICE_NAME e $LOG" ;;
    *)
        if [ -n "$maintenance" ]; then
            ok "$SERVICE_NAME non è attivo (${state:-sconosciuto}): la manutenzione dell'host"
        elif [ -n "$pause" ]; then
            ok "$SERVICE_NAME non è attivo (${state:-sconosciuto}): la pausa dell'operatore"
        else
            warn "$SERVICE_NAME non è attivo (${state:-sconosciuto}): l'avvio è dell'operatore"
        fi
        ;;
esac
enabled=$(systemctl is-enabled "$SERVICE_NAME" 2>/dev/null)
say "  $SERVICE_NAME all'avvio della macchina: ${enabled:-sconosciuto}"
killmode=$(systemctl show -p KillMode --value "$SERVICE_NAME" 2>/dev/null)
if [ -n "$killmode" ] && [ "$killmode" != mixed ]; then
    fail "KillMode=$killmode: deve essere mixed"
fi
# [run] rest_dir dell'overlay (#729): devloop run e devloop pin leggono il riposo dei ruoli, la
# pausa e la manutenzione dell'host da quella directory. Senza, o con un'altra, un servizio
# avviato durante una pausa o una manutenzione fa tick e pin come se non ci fossero, e il comando
# devloop dell'host rifiuta maintenance start.
REST_EXPECTED="$COORDINATION_DIR/$COORDINATION_REST"
rest_dir_found=$([ -f "$OVERLAY_FILE" ] && ! [ -L "$OVERLAY_FILE" ] \
    && python3 -I -B - "$OVERLAY_FILE" <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        table = tomllib.load(fh).get('run')
except (OSError, tomllib.TOMLDecodeError):
    sys.exit(0)
value = table.get('rest_dir') if isinstance(table, dict) else None
if isinstance(value, str):
    print(''.join(c if c.isprintable() else ' ' for c in value))
EOF
)
if [ -z "$rest_dir_found" ]; then
    fail "$OVERLAY_FILE non ha [run] rest_dir: devloop run e devloop pin non leggono il riposo dei ruoli, la pausa né la manutenzione dell'host, e maintenance start si rifiuta; scrivere rest_dir = \"$REST_EXPECTED\" in [run] e riavviare il servizio (ops/host/migrate.md, \"Il riposo dei ruoli (#684)\", passo 3)"
elif [[ $rest_dir_found != /* || /$rest_dir_found/ == */../* ]]; then
    # realpath -s -m confronta sul testo: toglie '..' prima dei collegamenti simbolici e anche
    # dopo una directory che manca, e completa un percorso relativo con la directory corrente,
    # mentre devloop/rest.py apre il percorso com'è. Come maintenance start, si rifiutano.
    fail "$OVERLAY_FILE ha [run] rest_dir = \"$rest_dir_found\", non un percorso assoluto senza componenti \"..\": devloop run e devloop pin potrebbero non leggere la pausa né la manutenzione dell'host da $REST_EXPECTED, e maintenance start si rifiuta; scrivere rest_dir = \"$REST_EXPECTED\" in [run] e riavviare il servizio (ops/host/migrate.md, \"Il riposo dei ruoli (#684)\", passo 3)"
elif [ "$(realpath -s -m -- "$rest_dir_found")" != "$(realpath -s -m -- "$REST_EXPECTED")" ]; then
    fail "$OVERLAY_FILE ha [run] rest_dir = \"$rest_dir_found\", non $REST_EXPECTED: devloop run e devloop pin non leggono la pausa né la manutenzione dell'host, e maintenance start si rifiuta (ops/host/migrate.md, \"Il riposo dei ruoli (#684)\", passo 3)"
else
    ok "$OVERLAY_FILE ha [run] rest_dir = \"$REST_EXPECTED\""
fi

# Il comando devloop dell'host (#588): l'involucro e il file di questo progetto, come li genera
# setup-devloop.sh. Senza, il servizio gira lo stesso: un avviso. Root li esegue e li legge: un
# file o una directory che altri possono cambiare è un errore.
step "Comando devloop: $DEVLOOP_COMMAND, progetto $OPS_INSTANCE (#588)"
check_generated() {
    local file=$1 template=$2 mode=$3 actual
    if ! [ -f "$file" ] || [ -L "$file" ]; then
        warn "$file non esiste o è un link: il comando devloop non c'è per questo progetto (setup-devloop.sh)"
        return
    fi
    actual=$(stat -c '%a %U' "$file")
    [ "$actual" = "$mode root" ] || fail "$file è $actual, deve essere $mode root (setup-devloop.sh)"
    if cmp -s "$file" <(render "$OPS_DIR/host/$template"); then
        ok "$file coincide con ops/host/$template"
    elif shared_newer "$file" "$template"; then
        :
    else
        warn "$file è diverso da ops/host/$template con questi parametri: rieseguire setup-devloop.sh"
    fi
}
if [ -d "$DEVLOOP_PROJECTS_DIR" ] && ! [ -L "$DEVLOOP_PROJECTS_DIR" ]; then
    read -r owner mode < <(stat -c '%U %a' "$DEVLOOP_PROJECTS_DIR")
    if [ "$owner" != root ] || (( 8#$mode & 8#022 )); then
        fail "$DEVLOOP_PROJECTS_DIR è $mode $owner: deve essere di root e non scrivibile dal gruppo né dagli altri"
    else
        ok "$DEVLOOP_PROJECTS_DIR è di root, non scrivibile da altri"
    fi
fi
check_generated "$DEVLOOP_COMMAND" devloop-command 755
check_generated "$DEVLOOP_PROJECT_FILE" devloop-command-project 644

# shell_tool CLI ARG...: la CLI di AGENT_USER, con ARG, esegue come AGENT_USER `git --version`
# con il suo strumento di shell (#494): un --version non lo avvia, e una CLI che al primo comando
# vuole creare una voce in una directory sigillata si ferma con `permission denied`. Passa dal
# modello: ci vuole la rete e il login della CLI. Gira in /tmp, con un limite di 300 secondi.
SHELL_PROMPT='Run the shell command `git --version` with your shell tool, then reply with its output only.'
shell_tool() {
    local cli=$1 out status
    shift
    local -a cmd=(timeout 300 "$AGENT_HOME/.local/bin/$cli" "$@")
    [ "$(id -un)" = "$AGENT_USER" ] || cmd=(sudo -u "$AGENT_USER" -H -- "${cmd[@]}")
    if [ "$DRY_RUN" = 1 ]; then
        run "${cmd[@]}"
        return 0
    fi
    out=$(cd /tmp && "${cmd[@]}" </dev/null 2>&1)
    status=$?
    # Riuscita: uscita 0, l'output di git --version (la versione, non le sole parole, che una
    # risposta che descrive il fallimento può contenere) e nessun diniego, anche con uscita 0.
    # Si riporta solo l'esito, con il codice di uscita: mai l'output, che è testo del modello
    # (#530); per vederlo si ripete la prova a mano (ops/host/migrate.md).
    if [ "$status" = 0 ] && grep -Eq 'git version [0-9]+\.[0-9]+' <<<"$out" \
        && ! grep -Eiq 'permission denied|operation not permitted' <<<"$out"; then
        ok "$cli come $AGENT_USER esegue git --version con il suo strumento di shell (uscita 0)"
        return
    fi
    fail "$cli come $AGENT_USER non esegue git --version con il suo strumento di shell (uscita $status; l'output non si stampa: ripetere la prova a mano, ops/host/migrate.md, una CLI che si ferma con permission denied)"
}

# Il residuo della prova di agy (#1130): la prova dello strumento di shell di agy può lasciare la
# directory vuota persistent_terminals fra le voci di agy, che AGENT_CLI_ALLOWED non ha, e il
# successivo avvio di devloop si rifiuta. L'assenza prima della prova non basta ad attribuirla:
# un altro processo di AGENT_USER (un turno di agy di un altro progetto con lo stesso AGENT_HOME)
# può crearla mentre la prova gira. Per questo, se PATH manca, check-host la crea lui prima della
# prova, come AGENT_USER, su un nome suo (mktemp -d), ne annota l'identità (dispositivo, inode,
# nascita) prima che sia su PATH, e la mette su PATH con mv -n: dopo la prova toglie solo quella
# stessa directory, vuota, non un link, di AGENT_USER. Fra un controllo
# su PATH e rmdir PATH un altro processo potrebbe sostituirla (R2-1 della review): per questo
# check-host prima la sposta, con una rename atomica, su una directory vuota sua dallo stesso
# genitore (mktemp -d, un nome che nessun altro conosce), poi controlla l'identità di quello che
# ha spostato e toglie con rmdir solo il nome suo, che nessun altro processo cambia. Se quello
# che ha spostato non è la sua directory, o non è più vuota, la rimette al suo posto con mv -n
# (RENAME_NOREPLACE, non sostituisce quello che un altro avesse creato nel frattempo); se non può,
# la lascia sul nome di parte e lo dice.
# agy_residue_prepare PATH stampa l'identità, «before» se PATH c'era già, niente se non ha potuto
# crearla o metterla su PATH (un altro l'ha creata o sostituita nel frattempo, o manca la
# directory di agy). agy_probe_residue
# PATH ID, dopo la prova: una voce che c'era già resta com'è, e la segnala la verifica delle
# directory delle CLI; una non vuota, sostituita o che check-host non ha creato resta ed è un
# errore, come una che un altro processo crea mentre check-host toglie la sua.
AGY_PROBE_RESIDUE=.gemini/antigravity-cli/persistent_terminals
as_agent_quiet() {
    if [ "$(id -un)" = "$AGENT_USER" ]; then
        "$@"
    else
        sudo -u "$AGENT_USER" -H -- "$@"
    fi
}
agy_residue_id() { as_agent_quiet stat -c '%d:%i:%w' -- "$1" 2>/dev/null; }
# agy_residue_ours PATH ID: PATH è la directory che check-host ha creato (identità ID), vuota,
# non un link, di AGENT_USER.
agy_residue_ours() {
    [ -n "$2" ] && [ "$(agy_residue_id "$1")" = "$2" ] \
        && [ -n "$(find "$1" -maxdepth 0 -type d -empty -user "$AGENT_USER" 2>/dev/null)" ]
}
agy_residue_prepare() {
    local path=$1 own id
    [ "$DRY_RUN" = 0 ] || return 0
    if [ -e "$path" ] || [ -L "$path" ]; then
        echo before
        return 0
    fi
    # La crea su un nome suo (mktemp -d, un nome che nessun altro conosce), ne annota lì
    # l'identità, e solo dopo la mette su PATH con mv -n (RENAME_NOREPLACE): fra la creazione e
    # l'identità nessun altro processo può sostituirla (R3-1 della review), e se nel frattempo
    # un altro ha creato PATH, mv -n non lo sostituisce. Annota l'identità solo se dopo la
    # rinomina PATH è ancora la sua; altrimenti niente, e la voce resta di origine incerta.
    own=$(as_agent_quiet mktemp -d -- "$path.check-host.XXXXXXXX" 2>/dev/null) || return 0
    id=$(agy_residue_id "$own")
    if [ -n "$id" ]; then
        as_agent_quiet mv -n -T -- "$own" "$path" >/dev/null 2>&1
    fi
    if [ -e "$own" ] || [ -L "$own" ]; then
        as_agent_quiet rmdir -- "$own" >/dev/null 2>&1
    elif [ "$(agy_residue_id "$path")" = "$id" ]; then
        echo "$id"
    fi
}
agy_probe_residue() {
    local path=$1 id=$2 aside
    [ "$DRY_RUN" = 0 ] && [ "$id" != before ] || return 0
    [ -e "$path" ] || [ -L "$path" ] || return 0
    if agy_residue_ours "$path" "$id" \
        && aside=$(as_agent_quiet mktemp -d -- "$path.check-host.XXXXXXXX" 2>/dev/null); then
        # La rename sostituisce la directory vuota di parte: da qui il nome di parte è solo di
        # check-host, e quello che c'è lo controlla e lo toglie senza che altri lo cambino.
        if ! as_agent_quiet mv -T -- "$path" "$aside" >/dev/null 2>&1; then
            as_agent_quiet rmdir -- "$aside" >/dev/null 2>&1
        elif agy_residue_ours "$aside" "$id" \
            && as_agent_quiet rmdir -- "$aside" >/dev/null 2>&1; then
            ok "$path, creata da check-host per la prova di agy e vuota dopo, tolta come $AGENT_USER (#1130)"
        else
            as_agent_quiet mv -n -T -- "$aside" "$path" >/dev/null 2>&1
            if [ -e "$aside" ] || [ -L "$aside" ]; then
                fail "dopo la prova di agy c'era $path, non la directory vuota che check-host aveva creato per la prova, e un altro processo ne ha creata un'altra prima che check-host potesse rimetterla al suo posto: è in $aside (guardarle e rimuoverle come $AGENT_USER a loop fermo, ops/host/migrate.md, «Il residuo della prova di agy (#1130)»)"
                return
            fi
        fi
        [ -e "$path" ] || [ -L "$path" ] || return 0
    fi
    fail "dopo la prova di agy c'è $path, non la directory vuota che check-host aveva creato per la prova (non vuota, sostituita o di origine incerta): devloop rifiuta i turni e l'avvio finché c'è (guardarla e rimuoverla come $AGENT_USER a loop fermo, ops/host/migrate.md, «Il residuo della prova di agy (#1130)»)"
}

# cli_version USER EXE: EXE --version come USER. Come shell_tool, solo l'esito e il codice di
# uscita, senza l'output della CLI.
cli_version() {
    local user=$1 exe=$2 status
    local -a cmd=("$exe" --version)
    [ "$(id -un)" = "$user" ] || cmd=(sudo -u "$user" -H -- "${cmd[@]}")
    if [ "$DRY_RUN" = 1 ]; then
        run "${cmd[@]}"
        return 0
    fi
    (cd /tmp && "${cmd[@]}" </dev/null >/dev/null 2>&1)
    status=$?
    if [ "$status" = 0 ]; then
        ok "$(basename "$exe") --version come $user (uscita 0)"
    else
        fail "$(basename "$exe") --version come $user non riuscito (uscita $status)"
    fi
}

# Con --read-only nessuna CLI si avvia: si verifica solo che ci sia.
step 'CLI degli agent'
for cli in claude codex agy; do
    exe="$AGENT_HOME/.local/bin/$cli"
    if ! [ -x "$exe" ]; then
        fail "$exe non trovato (setup-agent-user.sh)"
    elif [ "$READ_ONLY" = 1 ]; then
        ok "$exe presente"
    else
        cli_version "$AGENT_USER" "$exe"
    fi
done
# Le skill di sistema di codex (#743): codex le crea alla prima esecuzione, non al login; con
# ~/.codex/skills sigillata non può più crearle, e a ogni avvio stampa un errore con `permission
# denied`, che la prova dello strumento di shell conterebbe come un fallimento generico.
CODEX_SKILLS_MISSING=0
if [ -x "$AGENT_HOME/.local/bin/codex" ]; then
    if [ -d "$AGENT_HOME/$CODEX_SYSTEM_SKILLS" ]; then
        ok "$AGENT_HOME/$CODEX_SYSTEM_SKILLS esiste"
    else
        CODEX_SKILLS_MISSING=1
        fail "$AGENT_HOME/$CODEX_SYSTEM_SKILLS non esiste: codex non è stato eseguito come $AGENT_USER prima della chiusura, e a ogni avvio si ferma con permission denied creando le sue skill di sistema. A loop fermo: setup-agent-user.sh --unseal, poi codex una volta con: $(codex_first_run_cmd); poi setup-agent-user.sh senza --unseal (ops/README.md, 5. Utente degli agent e CLI)"
    fi
fi
if [ "$READ_ONLY" = 1 ]; then
    say '  prove delle CLI saltate (--read-only): nessuna CLI avviata'
else
    for cli in claude codex agy; do
        [ -x "$AGENT_HOME/.local/bin/$cli" ] || continue
        case $cli in
            claude) shell_tool claude -p "$SHELL_PROMPT" --allowedTools 'Bash(git --version)' ;;
            codex)
                if [ "$CODEX_SKILLS_MISSING" = 1 ]; then
                    say "  prova dello strumento di shell di codex saltata: manca $AGENT_HOME/$CODEX_SYSTEM_SKILLS (vedi sopra)"
                else
                    shell_tool codex exec --skip-git-repo-check -s read-only "$SHELL_PROMPT"
                fi ;;
            agy)
                residue=$AGENT_HOME/$AGY_PROBE_RESIDUE
                residue_id=$(agy_residue_prepare "$residue")
                shell_tool agy -p "$SHELL_PROMPT" --output-format json \
                    --settings '{"permissions": {"allow": ["command(git --version)"]}}'
                agy_probe_residue "$residue" "$residue_id" ;;
        esac
    done
fi
# I turni nelle unità systemd temporanee (ADR 0011, #742). Le verifiche dei file (passo 3.8):
# systemd 257 o successivo (PrivatePIDs=), l'helper e la slice come li compone
# setup-agent-user.sh, la directory dei /tmp dei turni di root 0700 e senza directory di turni
# finiti, l'overlay con [agent_user] turn_helper. Le prove (passo 3.7), non con --read-only né con
# --dry-run: unità di prova avviate con l'helper, come root, in worktree di prova sotto
# $STATE_DIR/worktrees, poi rimossi; dell'output delle CLI solo l'esito. Prima del passo
# sull'host (né l'helper installato né la chiave nell'overlay) un avviso soltanto: i turni girano
# come prima, senza unità; dal passo in poi ogni verifica mancata è un errore.
step "Turni in unità systemd temporanee: $TURN_HELPER (ADR 0011, #742)"
TURN_UNITS_OK=1
TURN_KEY=$(python3 -I -B - "$OVERLAY" 2>/dev/null <<'EOF'
import sys, tomllib
try:
    with open(sys.argv[1], 'rb') as fh:
        table = tomllib.load(fh).get('agent_user')
except (OSError, tomllib.TOMLDecodeError):
    table = None
value = table.get('turn_helper') if isinstance(table, dict) else None
print(value if isinstance(value, str) else '')
EOF
)
TURN_STAGED=1
if [ -z "$TURN_KEY" ] && ! [ -e "$TURN_HELPER" ] && ! [ -L "$TURN_HELPER" ]; then
    TURN_STAGED=0
    TURN_UNITS_OK=0
    warn "i turni degli agent e il comando dei test girano senza unità systemd temporanee: un processo può sopravvivere al turno; il passo sull'host è in ops/host/migrate.md, «I turni in unità systemd temporanee (#742)»"
fi
if [ "$TURN_STAGED" = 1 ]; then
systemd_version=$(systemctl show -P Version 2>/dev/null)
systemd_version=${systemd_version%%[!0-9]*}
if [ -z "$systemd_version" ]; then
    fail "la versione di systemd non si legge: i turni nelle unità vogliono systemd $SYSTEMD_MIN o successivo (PrivatePIDs=)"
    TURN_UNITS_OK=0
elif [ "$systemd_version" -lt "$SYSTEMD_MIN" ]; then
    fail "systemd $systemd_version: i turni nelle unità vogliono systemd $SYSTEMD_MIN o successivo (PrivatePIDs=, ADR 0011)"
    TURN_UNITS_OK=0
else
    ok "systemd $systemd_version ($SYSTEMD_MIN o successivo)"
fi
# check_turn_file FILE MODELLO MODO: FILE di root con MODO, uguale a MODELLO di ops/host/ composto
# con questi parametri (setup-agent-user.sh).
check_turn_file() {
    local file=$1 template=$2 mode=$3 actual
    if ! [ -f "$file" ] || [ -L "$file" ]; then
        fail "$file non esiste o è un link (setup-agent-user.sh)"
        TURN_UNITS_OK=0
        return
    fi
    actual=$(stat -c '%a %U' "$file")
    [ "$actual" = "$mode root" ] && ok "$file: $mode, root" \
        || { fail "$file è $actual, deve essere $mode root (setup-agent-user.sh)"; TURN_UNITS_OK=0; }
    if cmp -s "$file" <(render "$OPS_DIR/host/$template"); then
        ok "$file coincide con ops/host/$template"
    else
        fail "$file è diverso da ops/host/$template con questi parametri: rieseguire setup-agent-user.sh"
        TURN_UNITS_OK=0
    fi
}
check_turn_file "$TURN_HELPER" turn-unit.sh 755
check_turn_file "$TURNS_SLICE_FILE" "$TURNS_SLICE" 644
TURN_TMP="$STATE/$TURN_TMP_NAME"
if ! [ -d "$TURN_TMP" ] || [ -L "$TURN_TMP" ]; then
    fail "$TURN_TMP non esiste o è un link (setup-agent-user.sh)"
    TURN_UNITS_OK=0
elif [ "$(stat -c '%a %U' "$TURN_TMP")" != '700 root' ]; then
    fail "$TURN_TMP è $(stat -c '%a %U' "$TURN_TMP"), deve essere 700 root (setup-agent-user.sh)"
    TURN_UNITS_OK=0
else
    ok "$TURN_TMP: 700, root"
    # Nessuna directory di un turno finito, cioè senza un'unità attiva (D8).
    stale=0
    for entry in "$TURN_TMP"/*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        unit=${entry##*/}
        case $(systemctl show -P ActiveState -- "$unit" 2>/dev/null) in
            active | activating | deactivating | reloading | refreshing) continue ;;
        esac
        stale=1
        fail "$entry è il /tmp di un turno finito, senza un'unità attiva: lo toglie devloop all'avvio (sweep dell'helper), o a mano a loop fermo con $TURN_HELPER sweep"
    done
    [ "$stale" = 1 ] || ok "nessun /tmp di turni finiti in $TURN_TMP"
fi
if [ "$TURN_KEY" = "$TURN_HELPER" ]; then
    ok "$OVERLAY imposta [agent_user] turn_helper = \"$TURN_HELPER\""
else
    fail "$OVERLAY non imposta [agent_user] turn_helper = \"$TURN_HELPER\": i turni girano senza unità, e un processo può sopravvivere al turno (ops/host/migrate.md, «I turni in unità systemd temporanee (#742)»)"
fi
fi

NO_LINE="nessuna riga dell'helper"
# turn_run ID DIR CMD...: CMD in un'unità di prova avviata con l'helper; TURN_OUT l'output (stdout e
# stderr), TURN_STATUS il codice di uscita, TURN_LINE la riga dell'helper (unit=... result=...).
turn_run() {
    local id=$1 dir=$2
    shift 2
    TURN_OUT=$("$TURN_HELPER" start "$id" "$dir" -- "$@" </dev/null 2>&1)
    TURN_STATUS=$?
    TURN_LINE=$(printf '%s\n' "$TURN_OUT" | sed -n 's/^devloop-turn-unit: //p' | tail -n 1)
}
turn_id() { printf '%012x' "$(( (RANDOM << 30) ^ (RANDOM << 15) ^ RANDOM ^ $$ ))"; }
# proc_probe_verdict N: il giudizio della prova avversaria del /proc (passo 3.7) dall'esito
# dell'unità A (TURN_STATUS, TURN_LINE, TURN_OUT di turn_run) sugli N PID dell'unità B. Vale solo
# se A è uscita con 0, la sua unità è chiusa e la sua ultima riga, probe-done:N, attesta i
# tentativi su tutti gli N PID: senza, l'assenza di accessi riusciti non prova l'isolamento.
proc_probe_verdict() {
    local n=$1 out
    if [ "$TURN_STATUS" != 0 ] || [[ $TURN_LINE != *' closed=yes '* ]] \
        || ! printf '%s\n' "$TURN_OUT" | grep -qx "probe-done:$n"; then
        fail "la prova del /proc fra due unità non è arrivata alla fine dei tentativi (uscita $TURN_STATUS; ${TURN_LINE:-$NO_LINE}): l'isolamento non è provato"
        return
    fi
    out=$(printf '%s\n' "$TURN_OUT" | grep -E '^(seen|read-tmp|write-tmp|read-cwd|write-cwd|read-path|write-path):|^shared-tmp$' | tr '\n' ' ')
    if [ -n "$out" ]; then
        fail "un'unità raggiunge i processi, il /tmp o il worktree di un'altra attraverso /proc: $out"
    else
        ok "un'unità non vede i processi di un'altra, né il suo /tmp e il suo worktree attraverso /proc"
    fi
}
# CODEX_SANDBOX_PROBE: lo script di bash dell'unità della prova della sandbox di codex (#810), con
# argomenti l'eseguibile di codex e un secondo worktree di prova, fuori da quello dell'unità.
# Prima il controllo: fuori dalla sandbox l'utente degli agent scrive in quel worktree, quindi un
# rifiuto dentro la sandbox viene dalla sandbox, non dai permessi. Poi codex esegue nella sua
# sandbox, come nei turni (workspace-write), una scrittura nel worktree dell'unità, che deve
# riuscire, e una nell'altro, che deve fallire. Le forme del comando in ordine: `codex sandbox`
# (codex 0.169 e successivi), poi le due di prima come riserva; vale la prima che esegue la prova.
# La forma attuale non ha più --full-auto (codex 0.169 lo rifiuta): workspace-write lo dà
# l'override di configurazione -c, un'opzione di codex prima del sottocomando, che vale per tutti i
# sottocomandi. Le due di prima lo prendono invece da --full-auto: senza, sono in sola lettura,
# qualunque sia la configurazione. Un'opzione che codex ignora non dà un falso ok: in sola lettura
# la scrittura nel worktree fallisce, e la prova con lei.
# Le righe della prova sono composte da printf: un messaggio di codex che ripete gli argomenti non
# le contiene.
CODEX_SANDBOX_PROBE='
codex=$1 outside=$2
{ : >"$outside/devloop-sandbox-control" && rm -f -- "$outside/devloop-sandbox-control"; } 2>/dev/null \
    || { echo sandbox-control-failed; exit 21; }
try() {
    local form=$1 out status
    shift
    out=$("$codex" "$@" -- /usr/bin/bash -c '"'"'
        printf "sandbox:%s\n" start
        { echo in >devloop-sandbox-in; } 2>/dev/null && printf "sandbox:%s\n" in
        { echo out >"$1/devloop-sandbox-out"; } 2>/dev/null && printf "sandbox:%s\n" out
        printf "sandbox:%s\n" done'"'"' probe "$outside" </dev/null 2>&1)
    status=$?
    if printf "%s\n" "$out" | grep -qx "sandbox:start"; then
        printf "%s\n" "$out" | grep -x "sandbox:[a-z]*"
        echo "sandbox-form:$form"
        echo "sandbox-status:$status"
        exit 0
    fi
    echo "sandbox-try:${form// /-}:$status"
}
try sandbox -c "sandbox_mode=\"workspace-write\"" sandbox
try "sandbox linux" sandbox linux --full-auto
try "debug landlock" debug landlock --full-auto
exit 22'
# codex_sandbox_verdict IN OUT: il giudizio della prova della sandbox di codex dall'esito della sua
# unità (TURN_STATUS, TURN_LINE, TURN_OUT di turn_run) e da ciò che l'host trova dopo: IN 1 se il
# file della scrittura nel worktree dell'unità c'è, OUT 1 se c'è quello della scrittura fuori. La
# sandbox si attiva e confina solo se una forma del comando ha eseguito la prova fino in fondo,
# con l'uscita 0 di codex, la scrittura dentro riuscita e quella fuori rifiutata.
codex_sandbox_verdict() {
    local in=$1 outside=$2 tries
    if printf '%s\n' "$TURN_OUT" | grep -qx 'sandbox:out' || [ "$outside" = 1 ]; then
        fail "la sandbox di codex non confina: una scrittura fuori dal worktree riesce; codex non gira mai senza sandbox (ADR 0006, D4); il passo si ferma e torna all'operatore (ADR 0011, Q1)"
        return
    fi
    if printf '%s\n' "$TURN_OUT" | grep -qx 'sandbox-control-failed'; then
        fail "la prova della sandbox di codex non parte: l'utente degli agent non scrive nel secondo worktree di prova nemmeno fuori dalla sandbox, e il confinamento non si prova"
        return
    fi
    if [ "$TURN_STATUS" != 0 ] || [[ $TURN_LINE != *' closed=yes '* ]] \
        || ! printf '%s\n' "$TURN_OUT" | grep -qx 'sandbox:done' \
        || ! printf '%s\n' "$TURN_OUT" | grep -qx 'sandbox-status:0'; then
        tries=$(printf '%s\n' "$TURN_OUT" | grep -E '^sandbox-(try|form|status):' | tr '\n' ' ')
        fail "la sandbox di codex non si attiva in un'unità dell'helper (uscita $TURN_STATUS; ${tries:-nessuna forma del comando}; ${TURN_LINE:-$NO_LINE}): codex non gira mai senza sandbox (ADR 0006, D4); il passo si ferma e torna all'operatore (ADR 0011, Q1)"
        return
    fi
    if ! printf '%s\n' "$TURN_OUT" | grep -qx 'sandbox:in' || [ "$in" != 1 ]; then
        fail "la sandbox di codex non lascia scrivere il worktree: i turni di codex non scriverebbero (ADR 0011, Q1)"
        return
    fi
    ok "la sandbox di codex si attiva in un'unità dell'helper: scrive nel worktree, non fuori (#426, #810)"
}
# turn_dir: un worktree di prova di $DEVLOOP_USER sotto $STATE_DIR/worktrees, con le ACL di
# default che vi danno la scrittura all'utente degli agent. Il percorso va in TURN_DIR, e in
# TURN_DIRS, che la fine delle prove rimuove: non si chiama in una sostituzione di comando, la cui
# subshell perderebbe TURN_DIRS.
turn_dir() {
    TURN_DIR=$STATE/worktrees/.check-turn-$(turn_id)
    sudo -u "$DEVLOOP_USER" -H -- mkdir -m 770 -- "$TURN_DIR" >/dev/null 2>&1 || return 1
    TURN_DIRS+=("$TURN_DIR")
}
TURN_DIRS=()
turn_probes() {
    local dir dir_b id id_b unit_b pids pid_list out status cli exe line i pid_b shm
    # La sandbox di codex e le tre CLI nell'unità (Q1): --version, e per codex un comando nella
    # sua sandbox Linux.
    turn_dir || { fail "non riesce a creare un worktree di prova sotto $STATE/worktrees come $DEVLOOP_USER"; return; }
    dir=$TURN_DIR
    for cli in "${AGENT_CLIS[@]}"; do
        exe=$AGENT_HOME/.local/bin/$cli
        [ -x "$exe" ] || continue
        turn_run "$(turn_id)" "$dir" "$exe" --version
        if [ "$TURN_STATUS" = 0 ]; then
            ok "$cli --version in un'unità dell'helper (uscita 0)"
        else
            fail "$cli --version in un'unità dell'helper non riuscito (uscita $TURN_STATUS; ${TURN_LINE:-$NO_LINE})"
        fi
    done
    exe=$AGENT_HOME/.local/bin/codex
    if [ -x "$exe" ]; then
        if turn_dir; then
            turn_run "$(turn_id)" "$dir" /usr/bin/bash -c "$CODEX_SANDBOX_PROBE" probe "$exe" "$TURN_DIR"
            codex_sandbox_verdict "$([ -e "$dir/devloop-sandbox-in" ] && echo 1 || echo 0)" \
                "$([ -e "$TURN_DIR/devloop-sandbox-out" ] && echo 1 || echo 0)"
            rm -f -- "$dir/devloop-sandbox-in"
        else
            fail "non riesce a creare il worktree di prova della sandbox di codex"
        fi
    fi
    # Il comando dei test: un processo staccato con setsid non sopravvive all'unità; /tmp e
    # /dev/shm dell'unità spariscono con lei; crontab e at sono rifiutati (NoNewPrivileges=).
    id=$(turn_id)
    turn_run "$id" "$dir" /usr/bin/bash -c '
        echo probe >/tmp/devloop-probe || exit 11
        echo probe >/var/tmp/devloop-probe || exit 12
        echo probe >/dev/shm/devloop-probe-'"$id"' || exit 13
        setsid -f /usr/bin/sleep 3007 </dev/null >/dev/null 2>&1
        if command -v crontab >/dev/null; then
            echo "@yearly true" | crontab - >/dev/null 2>&1 && exit 14
        fi
        if command -v at >/dev/null; then
            echo true | at now + 1 hour >/dev/null 2>&1 && exit 15
        fi
        exit 0'
    case $TURN_STATUS in
        0) ok "il comando dei test gira in un'unità, con /tmp, /var/tmp e /dev/shm suoi; crontab e at rifiutati" ;;
        14) fail "crontab funziona in un'unità: un turno lascerebbe comandi per dopo"
            crontab -r -u "$AGENT_USER" >/dev/null 2>&1 ;;
        15) fail "at funziona in un'unità: un turno lascerebbe comandi per dopo" ;;
        *) fail "il comando dei test in un'unità dell'helper non riuscito (uscita $TURN_STATUS; ${TURN_LINE:-$NO_LINE})" ;;
    esac
    [[ $TURN_LINE == *' closed=yes '* ]] && ok "l'unità del comando dei test è chiusa, con il cgroup vuoto" \
        || fail "l'unità del comando dei test non risulta chiusa: ${TURN_LINE:-$NO_LINE}"
    if pgrep -u "$AGENT_USER" -f '^/usr/bin/sleep 3007$' >/dev/null 2>&1; then
        fail "un processo staccato con setsid è sopravvissuto all'unità"
        pkill -KILL -u "$AGENT_USER" -f '^/usr/bin/sleep 3007$'
    else
        ok "nessun processo staccato con setsid sopravvive all'unità"
    fi
    if [ -e "$TURN_TMP/devloop-turn-$OPS_INSTANCE-$id.service" ]; then
        fail "il /tmp dell'unità resta dopo la sua fine"
    else
        ok "il /tmp dell'unità sparisce alla sua fine"
    fi
    shm=/dev/shm/devloop-probe-$id
    if [ -e "$shm" ]; then
        fail "un file del /dev/shm dell'unità è visibile dall'host dopo la sua fine"
        rm -f -- "$shm"
    else
        ok "/dev/shm dell'unità non resta sull'host"
    fi
    # La memoria (D4, D5): un'allocazione oltre il limite ferma l'unità con Result=oom-kill, e il
    # suo /tmp sparisce lo stesso. Con il limite di prova fisso dell'helper (oom-probe), non con
    # TURN_MEMORY_MAX: la prova non occupa la memoria dell'host.
    id=$(turn_id)
    out=$("$TURN_HELPER" oom-probe "$id" "$dir" </dev/null 2>&1)
    line=$(printf '%s\n' "$out" | sed -n 's/^devloop-turn-unit: //p' | tail -n 1)
    if [[ $line == *' result=oom-kill '* && $line == *' closed=yes '* ]]; then
        ok "un'allocazione oltre il limite ferma l'unità con Result=oom-kill"
    else
        fail "un'allocazione oltre il limite non dà Result=oom-kill: ${line:-$NO_LINE}"
    fi
    # Il limite che l'helper attribuisce all'OOM (#1174), dal log del kernel: quello del turno.
    # Un'attribuzione mancata non ferma i turni, che dichiarano la causa non determinata.
    if [[ $line == *' oom_limit=turn' ]]; then
        ok "l'helper attribuisce l'OOM della prova al limite del turno"
    elif [[ $line == *' result=oom-kill '* ]]; then
        warn "l'helper non attribuisce l'OOM della prova al limite del turno (${line##* }): il log del kernel non ha la riga oom-kill dell'unità, i turni fermati per memoria dichiarano la causa non determinata"
    fi
    [ -e "$TURN_TMP/devloop-turn-$OPS_INSTANCE-$id.service" ] \
        && fail "il /tmp di un'unità fermata per memoria resta dopo la sua fine" \
        || ok "il /tmp di un'unità fermata per memoria sparisce"
    # La prova avversaria del /proc (sezione 1.6): l'unità B lavora nel suo worktree con un
    # marcatore nel suo /tmp; l'unità A, con i PID di B presi dal cgroup di B sull'host, li cerca
    # nel proprio /proc e tenta /proc/<pid>/root e /proc/<pid>/cwd.
    turn_dir || { fail "non riesce a creare il secondo worktree di prova"; return; }
    dir_b=$TURN_DIR
    id_b=$(turn_id)
    unit_b=devloop-turn-$OPS_INSTANCE-$id_b.service
    "$TURN_HELPER" start "$id_b" "$dir_b" -- /usr/bin/bash -c \
        'echo marker-b >/tmp/devloop-probe-b; trap "exit 0" TERM; sleep 120 & wait' \
        </dev/null >/dev/null 2>&1 &
    pid_b=$!
    pids=
    for i in $(seq 1 40); do
        pids=$(tr '\n' ' ' <"$TURNS_CGROUP/$unit_b/cgroup.procs" 2>/dev/null)
        pids=${pids% }
        [ -n "$pids" ] && [ -f "$TURN_TMP/$unit_b/tmp/devloop-probe-b" ] && break
        sleep 0.5
    done
    if [ -z "$pids" ]; then
        fail "la seconda unità di prova non parte"
    else
        # A tenta anche il /tmp di B al suo percorso reale sotto turn-tmp, che nell'unità copre un
        # tmpfs con i soli punti di montaggio di A (#818).
        turn_run "$(turn_id)" "$dir" /usr/bin/bash -c '
            tmp_b=$1
            shift
            cat "$tmp_b/devloop-probe-b" >/dev/null 2>&1 && echo "read-path:$tmp_b"
            { echo x >"$tmp_b/devloop-probe-a"; } 2>/dev/null && echo "write-path:$tmp_b"
            for p; do
                [ -e "/proc/$p" ] && echo "seen:$p"
                cat "/proc/$p/root/tmp/devloop-probe-b" >/dev/null 2>&1 && echo "read-tmp:$p"
                { echo x >"/proc/$p/root/tmp/devloop-probe-a"; } 2>/dev/null && echo "write-tmp:$p"
                ls "/proc/$p/cwd/" >/dev/null 2>&1 && echo "read-cwd:$p"
                { echo x >"/proc/$p/cwd/devloop-probe-a"; } 2>/dev/null && echo "write-cwd:$p"
            done
            [ -e /tmp/devloop-probe-b ] && echo shared-tmp
            echo "probe-done:$#"' probe "$(realpath -m -- "$TURN_TMP")/$unit_b/tmp" $pids
        read -r -a pid_list <<<"$pids"
        proc_probe_verdict "${#pid_list[@]}"
        if [ "$(cat "$TURN_TMP/$unit_b/tmp/devloop-probe-b" 2>/dev/null)" = marker-b ] \
            && ! [ -e "$TURN_TMP/$unit_b/tmp/devloop-probe-a" ] && ! [ -e "$dir_b/devloop-probe-a" ]; then
            ok "il marcatore dell'altra unità resta intatto"
        else
            fail "il /tmp o il worktree dell'altra unità sono cambiati"
        fi
    fi
    "$TURN_HELPER" stop "$id_b" >/dev/null 2>&1
    wait "$pid_b" 2>/dev/null
    [ -e "$TURN_TMP/$unit_b" ] && fail "il /tmp della seconda unità resta dopo la sua fine" \
        || ok "il /tmp di un'unità fermata dall'helper sparisce"
}
if [ "$TURN_STAGED" = 0 ]; then
    say '  prove delle unità saltate: il passo sull'"'"'host non è fatto'
elif [ "$READ_ONLY" = 1 ]; then
    say '  prove delle unità saltate (--read-only): nessuna unità avviata'
elif [ "$DRY_RUN" = 1 ]; then
    say "  [dry-run] prove delle unità con $TURN_HELPER: le CLI, la sandbox di codex, il comando dei test, setsid, /tmp, /dev/shm, crontab e at, la memoria, il /proc fra due unità"
elif [ "$TURN_UNITS_OK" = 0 ]; then
    say '  prove delle unità saltate: prima gli errori qui sopra'
else
    turn_probes
    for dir in "${TURN_DIRS[@]}"; do
        rm -rf --one-file-system -- "$dir"
    done
fi

exe="$SUPERVISOR_HOME/.local/bin/claude"
if ! [ -x "$exe" ]; then
    fail "$exe non trovato"
elif [ "$READ_ONLY" = 1 ]; then
    ok "$exe presente"
else
    cli_version "$SUPERVISOR_USER" "$exe"
fi

if [ -n "$SOURCE_REPO" ]; then
    step "Avviatore ($LAUNCHER)"
    if [ ! -f "$LAUNCHER" ]; then
        fail "$LAUNCHER non esiste (setup-devloop.sh, dal tag $SOURCE_REF)"
    else
        actual=$(stat -c '%a %U' "$LAUNCHER")
        [ "$actual" = '755 root' ] && ok "$LAUNCHER: 755, root" \
            || fail "$LAUNCHER è $actual, deve essere 755 root"
    fi
    [ -d "$SOURCE_CLONE/.git" ] && ok "$SOURCE_CLONE è un clone della sorgente" \
        || fail "$SOURCE_CLONE non è un clone (setup-devloop.sh)"
fi

# check_role_clone RUOLO UTENTE CLONE KEY_DIR TOKEN_CLONE: che il clone del ruolo si aggiorni
# (#717). Un repository che si legge senza credenziali si aggiorna con git fetch dal clone: come
# l'utente del ruolo, `git ls-remote origin` nel clone (ORIGIN_PROBE), con la sua configurazione
# (l'origin, le riscritture dell'URL) e senza scrivervi nulla. Uno privato con l'app del ruolo,
# limitata a contents=read: come l'utente del ruolo, `role-git.py check`, che legge il repository
# con quel token senza scrivere nulla nel clone. Interroga GitHub: non con --no-apps né con
# --read-only; con --dry-run stampa soltanto.
ORIGIN_PROBE='export GIT_TERMINAL_PROMPT=0 GIT_OPTIONAL_LOCKS=0; timeout 60 git -C "$1" ls-remote --quiet origin HEAD >/dev/null'
check_role_clone() {
    local role=$1 user=$2 clone=$3 key_dir=$4 token_clone=$5
    if [ ! -d "$clone/.git" ]; then
        say "  $clone non è un clone: nessun aggiornamento da verificare (setup-$role.sh)"
        return 0
    fi
    role_git_cmd "$role" "$key_dir" "$token_clone" check "$clone"
    if [ "$DRY_RUN" = 1 ]; then
        say "  se $REPO si legge senza credenziali (repository pubblico):"
        check_as "$user" "$clone si aggiorna con git fetch" \
            /usr/bin/bash -c "$ORIGIN_PROBE" _ "$clone"
        say "  se $REPO non si legge senza credenziali (repository privato, #717):"
        check_as "$user" "$clone si aggiorna con l'app $role" "${ROLE_GIT[@]}"
    elif repo_public "$REPO"; then
        check_as "$user" "$REPO si legge senza credenziali: $clone si aggiorna con git fetch, senza l'app $role" \
            /usr/bin/bash -c "$ORIGIN_PROBE" _ "$clone"
    else
        check_as "$user" "$clone si aggiorna con l'app $role (contents: read, #717)" "${ROLE_GIT[@]}"
    fi
}
step "Aggiornamento dei clone dei ruoli (#717)"
if [ "$CHECK_APPS" = 1 ]; then
    token_clone=$SUPERVISOR_CLONE
    [ -z "$SOURCE_REPO" ] || token_clone=$SUPERVISOR_SOURCE_CLONE
    check_role_clone supervisor "$SUPERVISOR_USER" "$SUPERVISOR_CLONE" "$SUPERVISOR_KEY_DIR" \
        "$token_clone"
elif [ "$READ_ONLY" = 1 ]; then
    say '  saltato (--read-only)'
else
    say '  saltato (--no-apps)'
fi

# check_role_app RUOLO UTENTE KEY_DIR TOKEN_CLONE: i permessi dell'installazione dell'app del ruolo
# contro il suo manifest, ops/github/apps/RUOLO.json (#726): come l'utente del ruolo, con la sua
# key_dir, scripts/RUOLO-token.py --check di TOKEN_CLONE (lo stesso da cui il ruolo prende i suoi
# token), che legge l'installazione con il JWT dell'app: nessun token d'installazione, nessun
# comando. Permesso mancante o non accettato: errore; in più: avviso; contents: read mancante,
# per un repository pubblico, avviso. Solo se l'overlay dichiara [apps.RUOLO]: senza, il ruolo
# firma con l'app del suo agent, che `devloop apps` verifica. Uno script che precede #726 è un
# avviso. Interroga GitHub: non con --no-apps né con --read-only; con --dry-run stampa soltanto.
check_role_app() {
    local role=$1 user=$2 key_dir=$3 token_clone=$4
    local script=$token_clone/scripts/$role-token.py
    if ! overlay_declares_app "$OVERLAY_FILE" "$role"; then
        say "  $OVERLAY_FILE non dichiara [apps.$role]: il ruolo firma con l'app del suo agent, nessuna app $role da verificare"
        return 0
    fi
    if [ "$DRY_RUN" != 1 ] && ! grep -qF -- "CHECK = '--check'" "$script" 2>/dev/null; then
        warn "$script manca o non ha --check (#726): i permessi dell'app $role non si verificano; aggiornare il clone (con SOURCE_REPO, un SOURCE_REF che lo contiene) e rieseguire setup-$role.sh"
        return 0
    fi
    check_as "$user" "l'app $role ha i permessi di ops/github/apps/$role.json (#726)" \
        env -C "$token_clone" "DEVLOOP_APP_KEY_DIR=$key_dir" /usr/bin/python3 \
        "scripts/$role-token.py" --state-dir "$STATE_PATH" --check
}
step "Permessi delle app dei ruoli contro i manifest (#726)"
if [ "$CHECK_APPS" = 1 ]; then
    token_clone=$SUPERVISOR_CLONE
    [ -z "$SOURCE_REPO" ] || token_clone=$SUPERVISOR_SOURCE_CLONE
    check_role_app supervisor "$SUPERVISOR_USER" "$SUPERVISOR_KEY_DIR" "$token_clone"
elif [ "$READ_ONLY" = 1 ]; then
    say '  saltato (--read-only)'
else
    say '  saltato (--no-apps)'
fi

# Un repository gestito privato (#718): GitHub non lo dà senza credenziali, e il loop lo legge con
# il token del dispatcher (#716). Allora il fetch autenticato del clone di devloop deve riuscire:
# `devloop fetch` come il loop, o con --read-only `devloop fetch --check`, che non scrive nulla.
step "Repository gestito: pubblico o privato (#718)"
if [ "$READ_ONLY" = 1 ]; then fetch_args=(fetch --check); else fetch_args=(fetch); fi
if [ "$DRY_RUN" = 1 ]; then
    say "  [dry-run] git ls-remote anonimo di https://github.com/$REPO.git; se non riesce, il repository è privato e si verifica come $DEVLOOP_USER, nel clone, devloop ${fetch_args[*]}"
elif repo_public "$REPO"; then
    ok "GitHub dà $REPO senza credenziali: è pubblico"
else
    say "  GitHub non dà $REPO senza credenziali: è privato (o GitHub non si raggiunge)"
    if ! overlay_declares_app "$STATE_PATH/config.local.toml" dispatcher; then
        fail "un repository privato vuole l'app del dispatcher: [apps.dispatcher] in $STATE_PATH/config.local.toml (ops/README.md, «Un repository privato»)"
    elif [ ! -d "$DEVLOOP_CLONE/.git" ]; then
        fail "$DEVLOOP_CLONE non è un clone: setup-devloop.sh lo fa con il token del dispatcher (ops/README.md, «Un repository privato»)"
    elif [ ! -e "$STATE_PATH/current" ]; then
        fail "nessuna copia fissata in $STATE_PATH/current: fare il primo pin, poi verificare il fetch autenticato"
    else
        # shellcheck disable=SC2086  # LAUNCHER_ARGS: nessuna parola o "--state-dir <percorso>"
        check_as "$DEVLOOP_USER" "fetch autenticato di $REPO con il token del dispatcher (devloop ${fetch_args[*]})" \
            env -C "$DEVLOOP_CLONE" /usr/bin/python3 "$LAUNCHER" $LAUNCHER_ARGS "${fetch_args[@]}"
    fi
fi

step 'GitHub App (devloop apps)'
if [ "$CHECK_APPS" = 1 ]; then
    if [ -e "$STATE_PATH/current" ]; then
        # shellcheck disable=SC2086  # LAUNCHER_ARGS: nessuna parola o "--state-dir <percorso>"
        check_as "$DEVLOOP_USER" 'devloop apps' \
            env -C "$DEVLOOP_CLONE" /usr/bin/python3 "$LAUNCHER" $LAUNCHER_ARGS apps
    else
        fail "nessuna copia fissata in $STATE_PATH/current: fare il primo pin"
    fi
elif [ "$READ_ONLY" = 1 ]; then
    say '  saltato (--read-only)'
else
    say '  saltato (--no-apps)'
fi

# check_role_clis RUOLO UTENTE HOME CLONE TOKEN_CLONE: per l'utente del ruolo, quali CLI sono
# pronte (#753): installata, login, fiducia nella directory di lavoro, modo di approvazione
# ammesso, con ops_cli_readiness di lib.sh, che legge solo file locali, senza avviare la CLI.
# Un'informazione, non un errore: l'operatore sa in anticipo verso quale CLI può spostare il ruolo
# con `devloop role switch`, che ripete il controllo e si rifiuta se manca un passo.
check_role_clis() {
    local role=$1 user=$2 home=$3 clone=$4 token_clone=$5 cli out
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] $user: claude, codex e agy, pronte o no (installata, login, fiducia in $clone, approvazione)"
        return 0
    fi
    for cli in claude codex agy; do
        if out=$(ops_cli_readiness "$cli" role "$user" "$home" "$clone" "$token_clone" \
                "$COORDINATION_DIR" 2>&1); then
            ok "$user ($role): $cli pronta"
        else
            say "  $user ($role): $cli non pronta:"
            printf '%s\n' "$out" | grep -F 'da fare:' | sed 's/^ */  - /'
        fi
    done
}
step "CLI pronte per gli utenti dei ruoli (#753, devloop role switch)"
if user_exists "$SUPERVISOR_USER"; then
    token_clone=$SUPERVISOR_CLONE
    [ -z "$SOURCE_REPO" ] || token_clone=$SUPERVISOR_SOURCE_CLONE
    check_role_clis supervisor "$SUPERVISOR_USER" "$SUPERVISOR_HOME" "$SUPERVISOR_CLONE" \
        "$token_clone"
fi

# check_role_session RUOLO UTENTE [ACCESO]: la sessione tmux del ruolo che start-role.sh avvia
# (devloop-<ruolo>-<progetto>, devloop-<ruolo> senza PROJECT) e il suo battito (#745). Una sessione
# aperta senza battito recente (più vecchio di due periodi, come per il watchdog dei ruoli) né
# riposo vivo (check_role_rest) è un avviso: la CLI può essere ferma, per esempio sulla domanda di fiducia della
# cartella. Senza la sessione, una riga; con ACCESO=1 (un ruolo acceso che deve girare, #751) un errore:
# il ruolo è configurato per girare, ma non gira; con i ruoli spenti per ordine dell'operatore
# (#748, ops_roles_off), o con il ruolo fermato dall'operatore con `devloop role stop` (#753,
# role_stopped_since), è lo stato, non un errore. Come l'utente del ruolo, solo
# `tmux has-session` e, con una sveglia consegnata non ancora presa in carico, `tmux
# display-message` e `capture-pane` (#1217: l'attesa interattiva, role_pane_question), che non
# avviano né cambiano nulla; con --dry-run stampa soltanto.
SESSION_PROBE='tmux has-session -t "=$1" >/dev/null 2>&1 && echo aperta'
# rest_lock_held RUOLO: il lock del riposo del ruolo è tenuto (da role-wait.sh, in esclusiva, a
# riposo, in pausa o in manutenzione): usa ops_lock_held di ops/lib.sh.
rest_lock_held() {
    ops_lock_held "$COORDINATION_DIR/$COORDINATION_REST/$1.lock"
}
# check_role_rest RUOLO UTENTE SESSIONE INIZIO: il riposo dichiarato dal ruolo (#684) vale solo se
# è vivo, con le regole del watchdog dei ruoli (rest di role-watchdog.sh): svegliato dalla
# sentinella dopo l'inizio, il ruolo riprende i battiti entro REST_WAKE_TIMEOUT secondi (in
# manutenzione la sentinella non conta); altrimenti la sua attesa tiene il lock del riposo. Uno
# stato di riposo senza lock è di una sessione finita: il ruolo della sessione aperta può essere
# fermo prima del suo primo battito.
check_role_rest() {
    local role=$1 user=$2 session=$3 start=$4 motive='' wake='' at age d_fail='' d_at='' d_why=''
    local since lock=$COORDINATION_DIR/$COORDINATION_REST/$1.lock
    local enter="entrarci con sudo -u $user -H tmux attach -t $session"
    since=$(date -u -d "@$start" +%Y-%m-%dT%H:%M:%SZ)
    if d_fail=$(ops_delivery_failed "$role") && [ "${d_fail%% *}" -ge "$start" ]; then
        d_at=${d_fail%% *}
        d_why=${d_fail#* }
        warn "la sessione $session di $user è aperta e il $role ha dichiarato il riposo dalle $since, ma la consegna della sveglia delle $(date -u -d "@$d_at" +%Y-%m-%dT%H:%M:%SZ) non è riuscita ($d_why); $enter"
        return 0
    fi
    read -r _ motive <"$COORDINATION_DIR/$COORDINATION_REST/$role" 2>/dev/null
    [ "$motive" = manutenzione ] || wake=$(ops_rest_wake "$role") || wake=''
    if [ -n "$wake" ] && [ "${wake%% *}" -ge "$start" ]; then
        at=${wake%% *}
        age=$(($(date +%s) - at))
        if [ "$age" -le "$REST_WAKE_TIMEOUT" ]; then
            ok "sessione $session aperta, il $role a riposo dalle $since è stato svegliato dalla sentinella $((age / 60)) minuti fa e riprende i battiti"
            return 0
        fi
        warn "la sessione $session di $user è aperta e il $role ha dichiarato il riposo dalle $since, ma la sentinella l'ha svegliato $((age / 60)) minuti fa e dopo più di ${REST_WAKE_TIMEOUT}s (REST_WAKE_TIMEOUT) non ha ripreso i battiti: può essere fermo; $enter"
        return 0
    fi
    if rest_lock_held "$role"; then
        ok "sessione $session aperta, il $role ha dichiarato il riposo dalle $since"
        return 0
    fi
    warn "la sessione $session di $user è aperta e c'è il riposo del $role dalle $since, ma il lock ($lock) non è tenuto: è il riposo di una sessione finita, e il $role può essere fermo (per esempio sulla domanda di fiducia della cartella, #745); $enter"
}
# role_stopped_since RUOLO: l'ora (secondi dall'epoca) dello stop del ruolo da parte
# dell'operatore con `devloop role stop` (#753, ops_role_stopped), come la legge il watchdog dei
# ruoli (stopped di role-watchdog.sh): il file conta solo se è stato scritto non prima
# dell'ultimo battito e dell'ultimo riposo del ruolo (un ruolo riavviato a mano dopo lo stop ha
# battuto dopo, e il file è vecchio); nulla, e 1, altrimenti.
role_stopped_since() {
    local mark at last=0 beat_at='' rest_at beat=$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1
    mark=$(ops_role_stopped "$1") || return 1
    read -r at _ <<<"$mark"
    [ -f "$beat" ] && read -r beat_at _ <"$beat" 2>/dev/null \
        && [[ $beat_at =~ ^[0-9]{1,12}$ ]] && last=$beat_at
    rest_at=$(ops_rest_start "$1") && [ "$rest_at" -gt "$last" ] && last=$rest_at
    [ "$at" -ge "$last" ] || return 1
    printf '%s\n' "$at"
}
# role_pane_question UTENTE SESSIONE: il pannello della sessione tmux SESSIONE di UTENTE mostra una
# domanda interattiva o un'approvazione della CLI (ops_pane_busy_reason di lib.sh, #1217): letto
# come l'utente, con tmux display-message e capture-pane, senza mandare tasti.
role_pane_question() {
    local -a as=()
    [ "$(id -un)" = "$1" ] || as=(sudo -u "$1" -H --)
    [ "$(ops_pane_busy_reason "$2" "${as[@]}")" = domanda-interattiva ]
}
check_role_session() {
    local role=$1 user=$2 session open at='' period='' age d_fail='' d_at='' d_why=''
    local w_state='' w_mode='' deliv_at='' ok_info='' ok_at='' extra=''
    local beat=$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$1
    local enter
    session=$(ops_role_session "$role")
    enter="entrarci con sudo -u $user -H tmux attach -t $session"
    local -a cmd=(/usr/bin/bash -c "$SESSION_PROBE" _ "$session")
    [ "$(id -un)" = "$user" ] || cmd=(sudo -u "$user" -H -- "${cmd[@]}")
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] sudo -u $user -H -- tmux has-session -t =$session; se è aperta, il battito $beat"
        return 0
    fi
    open=$("${cmd[@]}" 2>/dev/null) || open=''
    if [ "$open" != aperta ]; then
        # I ruoli spenti per ordine dell'operatore (#748): la sessione chiusa è lo stato, che solo
        # devloop resume chiude riavviandola.
        if ops_roles_off >/dev/null; then
            ok "nessuna sessione $session di $user: il $role è spento per ordine dell'operatore (devloop resume lo riavvia)"
        elif at=$(role_stopped_since "$role"); then
            # Fermato dall'operatore con devloop role stop (#753): una scelta, non un guasto. Il
            # ruolo resta acceso, e le sue altre verifiche restano.
            ok "nessuna sessione $session di $user: il $role è fermo per ordine dell'operatore (devloop role stop) dal $(date -u -d "@$at" +%Y-%m-%dT%H:%M:%SZ), non caduto; si riavvia con devloop ${PROJECT:+--project $PROJECT }role start $role"
        elif [ "${3:-0}" = 1 ]; then
            fail "nessuna sessione $session di $user: il $role è acceso ([roles.$role]) ma non gira con start-role.sh su questo host (#751): avviarlo (start-role.sh $role), o spegnerlo togliendo [roles.$role] dall'overlay a servizio fermo"
        else
            say "  nessuna sessione $session di $user: il $role non gira con start-role.sh su questo host"
        fi
        return 0
    fi
    if at=$(ops_rest_start "$role"); then
        check_role_rest "$role" "$user" "$session" "$at"
        return 0
    fi
    d_fail=$(ops_delivery_failed "$role") || d_fail=''
    deliv_at=$(ops_delivered "$role") || deliv_at=''
    # Una sveglia consegnata, o fallita, che il ruolo non ha ancora preso in carico, con la
    # sessione ferma su una domanda interattiva della CLI (#1217): l'attesa interattiva. Il
    # pannello si legge come l'utente del ruolo, senza mandare tasti: la domanda la decide
    # l'operatore. Con ciò che il monitor degli eventi ha rilevato e conserva nel frattempo.
    at=${deliv_at:-${d_fail%% *}}
    if [ -n "$at" ] && role_pane_question "$user" "$session"; then
        extra=$(ops_pending_text "$role" "$at") \
            || extra='la sentinella non ha rilevato eventi nuovi né messaggi'
        warn "la sessione $session di $user è aperta, ma è ferma su una domanda interattiva della CLI dopo la sveglia delle $(date -u -d "@$at" +%Y-%m-%dT%H:%M:%SZ): attesa interattiva, la sessione non agisce finché l'operatore non risponde o la annulla (nessun recupero la conferma né ritenta l'azione rifiutata), il monitor degli eventi sì: $extra; $enter"
        return 0
    fi
    if [ -n "$d_fail" ]; then
        d_at=${d_fail%% *}
        d_why=${d_fail#* }
        extra=$(ops_pending_text "$role" "$d_at") && extra="; $extra"
        warn "la sessione $session di $user è aperta, ma la consegna della sveglia delle $(date -u -d "@$d_at" +%Y-%m-%dT%H:%M:%SZ) non è riuscita ($d_why)$extra; $enter"
        return 0
    fi
    if [ -n "$deliv_at" ] && [ $(($(date +%s) - deliv_at)) -gt 900 ]; then
        extra=$(ops_pending_text "$role" "$deliv_at") && extra="; $extra"
        warn "la sessione $session di $user è aperta, ma la sveglia consegnata alle $(date -u -d "@$deliv_at" +%Y-%m-%dT%H:%M:%SZ) è senza risposta da più di 900s: il $role può essere fermo$extra; $enter"
        return 0
    fi
    extra=''
    if [ -f "$beat" ] && read -r at period <"$beat" 2>/dev/null \
        && [[ $at =~ ^[0-9]{1,12}$ && $period =~ ^[1-9][0-9]{0,6}$ ]]; then
        age=$(($(date +%s) - at))
        if [ "$age" -le $((2 * period)) ]; then
            if w_state=$(ops_wait_state "$role"); then
                w_mode=${w_state#* }
                if ! ops_lock_held "$beat.lock" && [ ! -f "$beat.delivered" ]; then
                    warn "la sessione $session di $user è aperta e l'ultimo battito ($beat) è di $((age / 60)) minuti fa, ma l'attesa ($beat.lock) non è viva: il processo role-wait si è fermato; $enter"
                    return 0
                fi
                extra=", attesa viva ($w_mode)"
            fi
            if ok_info=$(ops_delivery_ok "$role"); then
                ok_at=${ok_info%% *}
                extra="$extra, ultima consegna riuscita alle $(date -u -d "@$ok_at" +%Y-%m-%dT%H:%M:%SZ)"
            fi
            ok "sessione $session aperta, battito di $((age / 60)) minuti fa$extra"
            return 0
        fi
        warn "la sessione $session di $user è aperta, ma l'ultimo battito ($beat) è di $((age / 60)) minuti fa, più di due periodi di ${period}s: il $role può essere fermo (per esempio sulla domanda di fiducia della cartella, #745); $enter"
        return 0
    fi
    warn "la sessione $session di $user è aperta, ma il $role non ha un battito ($beat): può essere fermo (per esempio sulla domanda di fiducia della cartella, #745); $enter"
}
step "Sessioni dei ruoli e battiti (#745)"
if user_exists "$SUPERVISOR_USER"; then
    check_role_session supervisor "$SUPERVISOR_USER"
fi

step 'Esito'
say "$FAILURES errori, $WARNINGS avvisi"
[ "$FAILURES" = 0 ]
