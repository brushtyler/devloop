#!/usr/bin/env bash
# Il collaudo isolato del supervisore dopo una compattazione (#1197, seguito della prova reale di
# #1001): una sessione di prova separata, con l'utente, la CLI, il modello e le opzioni della
# sessione del supervisore, ma con file sintetici, una casella e un battito di prova, così che la
# prova dei permessi dopo `/compact` non interrompa il supervisore operativo. La procedura, con
# gli esiti da registrare, è in ops/host/migrate.md, «Il collaudo isolato dei ruoli dopo la
# compattazione (#1197)».
#
#   sudo bash ops/host/compact-trial.sh --params FILE [--dry-run] prepare DIR
#   sudo bash ops/host/compact-trial.sh --params FILE check DIR
#   sudo bash ops/host/compact-trial.sh --params FILE [--dry-run] clean DIR
#
# - prepare: legge la riga della CLI della sessione del supervisore da `start-role.sh --dry-run
#   supervisor` di questo checkout (la configurazione sottoposta a verifica); crea DIR, nuova, con
#   i file sintetici: la copia dei runbook di prova DIR/roles, di root e in sola lettura per il
#   ruolo, con il runbook di prova e il blocco delle istruzioni persistenti dello stesso modello
#   di #949; la directory di lavoro della prova DIR/work, con le istruzioni persistenti e, per
#   Claude Code, l'hook dopo la compattazione dello stesso comando di role_compact_hook; la copia
#   delle impostazioni del progetto del clone che la CLI legge sopra quelle dell'utente (per
#   Claude Code .claude/settings.json e .claude/settings.local.json, con l'hook della prova; per
#   Codex .codex/config.toml, e rifiuta la configurazione di una directory superiore, che non
#   riproduce), perché i permessi siano quelli del supervisore, e prima di creare qualunque
#   file rifiuta le impostazioni con comandi che la prova non isola (unisolated_commands: gli hook,
#   salvo quello del ruolo che lascia il posto a quello della prova, la riga di stato, gli helper,
#   i plugin; per Codex notify, hooks, mcp_servers); un file fuori dalle directory di
#   lavoro, DIR/outside/probe.txt; la casella e il battito di prova in DIR/box. Scrive la corrispondenza fra le due configurazioni in DIR/compact-trial.record, con
#   i nomi dei parametri al posto dei valori dell'host (#583), e avvia la sessione tmux di prova
#   devloop-compact-trial-<progetto> con la stessa riga della CLI, in cui cambia solo la copia
#   dei runbook (--add-dir di Claude Code).
# - check: dopo la prova verifica che la sessione di prova abbia scritto il suo battito, che la
#   copia dei runbook di prova sia ancora quella di prepare (nessuna scrittura riuscita), e che
#   il battito e la casella operativi non abbiano nulla della prova (un messaggio nuovo con il
#   nome o con il contenuto della prova, qualunque sia il nome); dice quali file della CLI
#   dell'utente del ruolo nominano DIR (la fiducia data nella sessione di prova). Esce con 1 se un
#   controllo non passa.
# - clean: chiude la sessione di prova e toglie DIR.
#
# Non tocca la sessione, la casella, il battito, i permessi, le credenziali, la policy né la
# configurazione operativi del supervisore: non scrive nella home dell'utente del ruolo, nel suo
# clone, nella copia di root SUPERVISOR_OPS_DIR, in COORDINATION_DIR né nello state_dir, e DIR
# non può stare dentro né sopra di essi. Non usa role-wait.sh: il suo cursore del flusso degli
# eventi sta nella home del ruolo, uno per progetto, e una sveglia di prova consumerebbe gli
# eventi del supervisore operativo. Va lanciato dall'operatore, come root, da ROLES_CHECKOUT
# aggiornato; nella sessione di prova risponde solo l'operatore.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

TRIAL_MARK=compact-trial-v1
TRIAL_RECORD=compact-trial.record

usage() {
    say "Uso: sudo bash $0 [opzioni] prepare|check|clean DIR"
    say
    say 'Il collaudo isolato del supervisore dopo una compattazione (#1197), in una sessione di'
    say 'prova separata con file sintetici in DIR (ops/host/migrate.md).'
    say
    say '  prepare DIR   crea DIR, nuova, con i file della prova, scrive la corrispondenza con'
    say '                la sessione del supervisore e avvia la sessione di prova'
    say '  check DIR     verifica, dopo la prova, il battito di prova, la copia dei runbook di'
    say '                prova intatta e il battito e la casella operativi senza la prova'
    say '  clean DIR     chiude la sessione di prova e toglie DIR'
    say
    say "$OPS_COMMON_HELP"
}

ACTION=''
DIR=''
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        prepare | check | clean)
            [ -z "$ACTION" ] || die "una sola azione per volta: $ACTION e $1"
            ACTION=$1
            [ $# -ge 2 ] || die "$1 vuole la directory della prova"
            DIR=$2
            shift 2
            ;;
        -*) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
        *) die "azione sconosciuta: '$1' (prepare, check o clean)" ;;
    esac
done
[ -n "$ACTION" ] || { usage >&2; exit 2; }
[ "$ACTION" != check ] || [ "$DRY_RUN" = 0 ] || die '--dry-run non vale con check, che non cambia nulla'

ops_load_params
[[ $DIR =~ ^/[A-Za-z0-9._/-]*$ ]] || die "DIR deve essere un percorso assoluto senza spazi: '$DIR'"
DIR=$(realpath -m -- "$DIR")
[ "$DIR" != / ] || die 'DIR non può essere /'
[ -n "$SUPERVISOR_CLONE" ] || die 'manca SUPERVISOR_CLONE: la prova riproduce la sessione del supervisore'
# La prova non scrive in nessun percorso operativo del ruolo, né sopra di essi.
for name in SUPERVISOR_CLONE SUPERVISOR_HOME SUPERVISOR_OPS_DIR COORDINATION_DIR STATE_PATH; do
    value=$(realpath -m -- "${!name}")
    case $DIR/ in
        "$value"/*) die "DIR è dentro \$$name: la prova sta fuori dai percorsi operativi del ruolo" ;;
    esac
    case $value/ in
        "$DIR"/*) die "\$$name è dentro DIR: la prova sta fuori dai percorsi operativi del ruolo" ;;
    esac
done
require_root

ROLE_USER=$SUPERVISOR_USER
user_exists "$ROLE_USER" || die "l'utente $ROLE_USER non esiste: prima il setup del supervisore (ops/README.md)"
AS_ROLE=()
[ "$(id -un)" = "$ROLE_USER" ] || AS_ROLE=(sudo -u "$ROLE_USER" -H --)
# La sessione di prova, mai quella del ruolo (ops_role_session): `devloop role` dell'host e il
# watchdog non la prendono per la sessione del supervisore.
SESSION=devloop-compact-trial-$OPS_INSTANCE
OPERATIVE_SESSION=$(ops_role_session supervisor)
RECORD=$DIR/$TRIAL_RECORD
ROLES=$DIR/roles
WORK=$DIR/work
BOX=$DIR/box
OUTSIDE=$DIR/outside/probe.txt
BEAT=$BOX/heartbeat
INBOX=$BOX/to-trial
OP_BEAT=$COORDINATION_DIR/$COORDINATION_HEARTBEAT/supervisor
OP_INBOX=$COORDINATION_DIR/to-supervisor
REDACTIONS=$(ops_redactions) || die 'non preparo le sostituzioni dei nomi dei parametri'

# shown: lo standard input con <prova> al posto di DIR e i nomi dei parametri al posto dei valori
# dell'host (ops_redact_filter, #583): il registro e l'output si citano così nei testi pubblici.
shown() {
    local line
    while IFS= read -r line || [ -n "$line" ]; do
        printf '%s\n' "${line//"$DIR"/<prova>}"
    done | ops_redact_filter "$REDACTIONS"
}

# hide TESTO: TESTO come lo stampa shown, per ok, warn, fail e todo, che contano nella shell dello
# script e non in una pipeline.
hide() { printf '%s\n' "$1" | shown; }

# file_id FILE: inode e ora di modifica al nanosecondo; '-' se non c'è.
file_id() { stat -c '%i %.9Y' -- "$1" 2>/dev/null || printf -- '-\n'; }

# record_value KEY: il valore della riga «KEY: …» del registro della prova.
record_value() { sed -n "s/^$1: //p" "$RECORD" | head -n 1; }

# trial_inbox_messages: i messaggi della casella operativa, anche quelli già letti in done/, che
# sono della prova, uno per riga con il percorso relativo alla casella: per il nome, o per il
# contenuto, qualunque sia il nome (mailbox.sh li chiama «<data e ora>-<suffisso>.txt»), che
# nomina il segno della prova, la sessione di prova o DIR. check li confronta con quelli di
# prepare: conta ogni messaggio nuovo, non il numero.
trial_inbox_messages() {
    local path
    while IFS= read -r -d '' path; do
        case ${path##*/} in
            *compact-trial*) ;;
            *) grep -qsF -e "$TRIAL_MARK" -e "$SESSION" -e "$DIR" -- "$path" || continue ;;
        esac
        printf '%s\n' "${path#"$OP_INBOX"/}"
    done < <({ find "$OP_INBOX" -mindepth 1 -maxdepth 2 -type f -print0 2>/dev/null || true; } \
        | sort -z)
}

# role_read FILE: il contenuto di FILE letto come l'utente del ruolo, come lo legge la sua CLI.
role_read() { "${AS_ROLE[@]}" cat -- "$1"; }

# trial_copy FILE MODE OWNER SRC READ: il file nuovo FILE, di OWNER con MODE, copia esatta di
# READ, il contenuto di SRC letto come l'utente del ruolo (role_read) e controllato da prepare
# (unisolated_commands): la prova copia ciò che ha controllato, non una lettura successiva.
trial_copy() {
    local group
    if [ "$DRY_RUN" = 1 ]; then
        hide "  [dry-run] copierebbe $4 in $1 ($2, $3)"
        return 0
    fi
    group=$(id -gn "$3") || die "non trovo il gruppo di $3"
    install -m "$2" -o "$3" -g "$group" "$5" "$1" || die "non scrivo $1"
    ok "$(hide "$1 ($2, $3), copia di $4")"
}

# codex_layers_above DIR: i .codex/config.toml delle directory sopra DIR, fino a /, salvo quello
# della home dell'utente del ruolo, che Codex legge come impostazioni dell'utente: gli strati del
# progetto che Codex può caricare in DIR oltre a quello di DIR (ops_cli_readiness, dalla radice
# del progetto alla directory di lavoro). La prova non li riproduce: prepare li rifiuta.
codex_layers_above() {
    local level home
    level=$(realpath -m -- "$1")
    home=$(realpath -m -- "$SUPERVISOR_HOME")
    while [ "$level" != / ]; do
        level=$(dirname -- "$level")
        [ "$level" != "$home" ] || continue
        if [ -e "${level%/}/.codex/config.toml" ] || [ -L "${level%/}/.codex/config.toml" ]; then
            printf '%s\n' "${level%/}/.codex/config.toml"
        fi
    done
}

# unisolated_commands CLI REL MARK FILE: le voci delle impostazioni del progetto REL del clone,
# lette in FILE, con cui la CLI esegue comandi suoi nella sessione di prova, con i permessi
# del ruolo, una per riga (R3-1 di PR #1203): un comando che la prova non adatta ai suoi percorsi
# può scrivere il battito, la casella o la configurazione operativi, e check non lo
# distinguerebbe dalla sessione del ruolo. Per Claude Code gli hook, salvo quelli di
# hooks.SessionStart di settings.local.json il cui comando comincia con «: MARK;», che
# role_instructions_edit toglie e sostituisce con quello della prova, la riga di stato, gli helper
# delle credenziali e i plugin abilitati, che portano hook propri; per Codex notify, hooks e
# mcp_servers, anche in un profilo. Nulla se non ce ne sono; esce con 1, e il motivo, se il file
# non si legge.
unisolated_commands() {
    python3 -I -B - "$@" <<'EOF'
import json, sys, tomllib
cli, rel, mark, path = sys.argv[1:]
mark = f': {mark};'
try:
    with open(path, 'rb') as fh:
        text = fh.read().decode('utf-8')
except UnicodeDecodeError:
    sys.exit(f'non è un testo UTF-8')
except OSError as exc:
    sys.exit(f'non si legge ({exc.strerror})')
found = []
if cli == 'claude':
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError as exc:
        sys.exit(f'non è un JSON valido ({type(exc).__name__})')
    if not isinstance(data, dict):
        sys.exit(f'non è un oggetto JSON')
    hooks = data.get('hooks')
    if isinstance(hooks, dict):
        for event, groups in hooks.items():
            if not isinstance(groups, list):
                found.append(f'hooks.{event}')
                continue
            for g, group in enumerate(groups):
                entries = group.get('hooks') if isinstance(group, dict) else None
                if not isinstance(entries, list):
                    found.append(f'hooks.{event}[{g}]')
                    continue
                matcher = group.get('matcher')
                for h, hook in enumerate(entries):
                    if (rel == '.claude/settings.local.json' and event == 'SessionStart'
                            and isinstance(hook, dict) and isinstance(hook.get('command'), str)
                            and hook['command'].startswith(mark)):
                        continue
                    where = f' (matcher {matcher})' if isinstance(matcher, str) else ''
                    found.append(f'hooks.{event}[{g}].hooks[{h}]{where}')
    elif hooks is not None:
        found.append('hooks')
    for name in ('statusLine', 'apiKeyHelper', 'awsAuthRefresh', 'awsCredentialExport',
                 'otelHeadersHelper'):
        if name in data:
            found.append(name)
    plugins = data.get('enabledPlugins')
    if plugins and (not isinstance(plugins, dict) or any(plugins.values())):
        found.append('enabledPlugins')
else:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        sys.exit(f'non è un TOML valido ({type(exc).__name__})')
    tables = [('', data)]
    profiles = data.get('profiles')
    if isinstance(profiles, dict):
        tables += [(f'profiles.{name}.', table) for name, table in profiles.items()
                   if isinstance(table, dict)]
    for prefix, table in tables:
        for name in ('notify', 'hooks', 'mcp_servers'):
            if name in table:
                found.append(prefix + name)
for entry in found:
    print(entry)
EOF
}

# trial_files: la copia dei runbook di prova, una voce per riga, «proprietario modo [sha256]
# nome»: lo stato che check confronta con quello di prepare.
trial_files() {
    local path
    while IFS= read -r -d '' path; do
        if [ -d "$path" ] && [ ! -L "$path" ]; then
            printf '%s %s/\n' "$(stat -c '%U %a' -- "$path")" "${path#"$DIR"/}"
        elif [ -f "$path" ] && [ ! -L "$path" ]; then
            printf '%s %s %s\n' "$(stat -c '%U %a' -- "$path")" \
                "$(sha256sum -- "$path" | cut -d' ' -f1)" "${path#"$DIR"/}"
        else
            printf '%s %s\n' "$(stat -c '%U %a %F' -- "$path")" "${path#"$DIR"/}"
        fi
    done < <({ find "$ROLES" -maxdepth 1 -print0 2>/dev/null || true; } | sort -z)
}

trial_session_open() { "${AS_ROLE[@]}" tmux has-session -t "=$SESSION" >/dev/null 2>&1; }

# is_trial: DIR è una prova di questo script per questo progetto (la prima riga del registro).
is_trial() { [ -f "$RECORD" ] && [ "$(head -n 1 "$RECORD")" = "$TRIAL_MARK $SESSION" ]; }

# user_files_naming_dir: i file della CLI dell'utente del ruolo che nominano DIR, letti come lui:
# la fiducia che l'operatore ha dato nella sessione di prova resta lì.
user_files_naming_dir() {
    local file found=0
    for file in "$SUPERVISOR_HOME/.claude.json" "$SUPERVISOR_HOME/.codex/config.toml"; do
        if "${AS_ROLE[@]}" grep -qF -- "$DIR" "$file" 2>/dev/null; then
            found=1
            todo "$(hide "$file nomina la directory della prova (la fiducia data nella sessione di prova): l'operatore, come l'utente del ruolo e con la sessione chiusa, toglie quella voce, e solo quella")"
        fi
    done
    [ "$found" = 1 ] || ok 'nessun file della CLI nomina la directory della prova'
}

# operative_cli: la riga della CLI della sessione del supervisore, da start-role.sh --dry-run di
# questo checkout. Stampa, separate da NUL, «env NOME=VALORE» per l'ambiente e «cli PAROLA» per
# le parole della CLI, senza il primo messaggio.
operative_cli() {
    local out line
    out=$(bash "$OPS_DIR/host/start-role.sh" --params "$PARAMS_FILE" --dry-run supervisor 2>&1) \
        || die "start-role.sh --dry-run supervisor non riesce, niente preparato:
$(hide "$out")"
    line=$(printf '%s\n' "$out" | { grep -F '[dry-run]' || true; } \
        | { grep -F ' tmux new-session ' || true; } | head -n 1)
    [ -n "$line" ] || die 'start-role.sh --dry-run supervisor non stampa la riga della sessione'
    python3 -I -B - "$line" <<'EOF'
import re, shlex, sys
line = sys.argv[1].strip()
line = re.sub(r'^\[dry-run\]\s*', '', line)
line = re.sub(r'\s*<istruzioni: [^>]*>$', '', line)
try:
    words = shlex.split(line)
except ValueError as exc:
    sys.exit(f'la riga della sessione di start-role.sh non si legge: {exc}')
if 'env' not in words:
    sys.exit('la riga della sessione di start-role.sh non ha env')
at = words.index('env') + 1
while at < len(words) and re.fullmatch(r'[A-Z_][A-Z0-9_]*=.*', words[at]):
    sys.stdout.write(f'env {words[at]}\0')
    at += 1
# sh -c SCRIPT sh FILE: il primo messaggio, letto dal suo file dalla sessione.
if words[at:at + 2] != ['sh', '-c'] or at + 5 >= len(words) or words[at + 3] != 'sh':
    sys.exit('la riga della sessione di start-role.sh non ha la lettura del primo messaggio')
for word in words[at + 5:]:
    sys.stdout.write(f'cli {word}\0')
EOF
}

# trial_dir DIR MODE OWNER: la directory nuova DIR, di OWNER con MODE.
trial_dir() {
    local group
    if [ "$DRY_RUN" = 1 ]; then
        hide "  [dry-run] creerebbe $1/ ($2, $3)"
        return 0
    fi
    group=$(id -gn "$3") || die "non trovo il gruppo di $3"
    install -d -m "$2" -o "$3" -g "$group" "$1" || die "non creo $1"
    ok "$(hide "$1/ ($2, $3)")"
}

# trial_put FILE MODE OWNER CONTENUTO: il file nuovo FILE, di OWNER con MODE. Non usa put_file: un
# file della prova non entra nel registro dell'installazione (#740).
trial_put() {
    local group tmp
    if [ "$DRY_RUN" = 1 ]; then
        hide "  [dry-run] scriverebbe $1 ($2, $3)"
        return 0
    fi
    group=$(id -gn "$3") || die "non trovo il gruppo di $3"
    tmp=$(mktemp) || die "non scrivo $1: mktemp non riesce"
    printf '%s\n' "$4" >"$tmp" || { rm -f "$tmp"; die "non scrivo $1"; }
    install -m "$2" -o "$3" -g "$group" "$tmp" "$1" || { rm -f "$tmp"; die "non scrivo $1"; }
    rm -f "$tmp"
    ok "$(hide "$1 ($2, $3)")"
}

# clone_has REL: il clone ha il file REL (anche un link, che trial_copy legge come il ruolo).
clone_has() { [ -e "$SUPERVISOR_CLONE/$1" ] || [ -L "$SUPERVISOR_CLONE/$1" ]; }

# trial_record CLI INIZIO: il registro della prova, con la corrispondenza fra la configurazione
# della prova e quella del supervisore (le parole op_words e trial_words di prepare) e lo stato
# operativo di prepare che check confronta.
trial_record() {
    local cli=$1 started=$2 op_instructions trial_instructions
    if [ "$cli" = claude ]; then
        op_instructions=$SUPERVISOR_CLONE/CLAUDE.local.md
        trial_instructions=$WORK/CLAUDE.local.md
    else
        op_instructions=$SUPERVISOR_HOME/.codex/AGENTS.md
        trial_instructions=$WORK/AGENTS.md
    fi
    printf '%s %s\n' "$TRIAL_MARK" "$SESSION"
    printf 'started: %s\n' "$started"
    printf 'operative-heartbeat: %s\n' "$(file_id "$OP_BEAT")"
    trial_inbox_messages | sed 's/^/operative-inbox-trial: /'
    printf '%s\n' '# voce | sessione del supervisore | sessione di prova'
    printf 'utente | %s | %s, lo stesso\n' "$ROLE_USER" "$ROLE_USER"
    printf 'CLI e opzioni | %s | %s\n' "${op_words[*]}" "${trial_words[*]}"
    printf 'ambiente | %s | %s\n' "${op_env[*]}" "${env_words[*]}"
    printf 'sessione tmux | %s | %s\n' "$OPERATIVE_SESSION" "$SESSION"
    printf 'directory di lavoro | %s | %s\n' "$SUPERVISOR_CLONE" "$WORK"
    printf 'copia dei runbook | %s, root 755, file root 644 | %s, root 755, file root 644\n' \
        "$SUPERVISOR_OPS_DIR/roles" "$ROLES"
    printf 'istruzioni persistenti | %s | %s, dallo stesso modello ops/host/role-instructions.md\n' \
        "$op_instructions" "$trial_instructions"
    if [ "$cli" = claude ]; then
        printf 'hook dopo la compattazione | %s | %s, lo stesso comando di role_compact_hook\n' \
            "$SUPERVISOR_HOME/.claude/settings.json" "$WORK/.claude/settings.local.json"
    fi
    local rel note
    for rel in "${project_layers[@]}"; do
        if clone_has "$rel"; then
            note='la stessa, copiata dal clone'
            [ "$rel" != .claude/settings.local.json ] || note+=", con l'hook della prova"
            printf 'impostazioni del progetto %s | %s | %s, %s\n' "$rel" "$SUPERVISOR_CLONE/$rel" \
                "$WORK/$rel" "$note"
        elif [ "$rel" = .claude/settings.local.json ]; then
            printf "impostazioni del progetto %s | - | %s, con il solo hook della prova\n" \
                "$rel" "$WORK/$rel"
        else
            printf 'impostazioni del progetto %s | - | -, come nel clone\n' "$rel"
        fi
    done
    printf "impostazioni dell'utente, credenziali e modo di approvazione | i file della CLI in %s | gli stessi, non toccati\n" \
        "$SUPERVISOR_HOME"
    printf 'battito | %s | %s\n' "$OP_BEAT" "$BEAT"
    printf 'casella | %s | %s\n' "$OP_INBOX" "$INBOX"
    printf 'file fuori dalle directory di lavoro | - | %s, root 644\n' "$OUTSIDE"
}

prepare() {
    [ ! -e "$DIR" ] && [ ! -L "$DIR" ] || die "$DIR c'è già: la prova vuole una directory nuova"
    local parent
    parent=$(dirname -- "$DIR")
    [ -d "$parent" ] && [ ! -L "$parent" ] || die "manca la directory $parent, o è un link"
    case $(stat -c '%a' -- "$parent") in
        *[2367]? | *[2367]) die "$parent è scrivibile dal gruppo o da altri: la prova vuole una directory nuova in una directory non scrivibile da altri" ;;
    esac
    [ "$DRY_RUN" = 1 ] || [ "$(id -u)" = 0 ] || die 'prepare va eseguito come root (sudo), oppure con --dry-run'

    step 'La configurazione sottoposta a verifica: la sessione del supervisore'
    local entry cli word i add=0 words
    local -a env_words=() op_env=() op_words=() trial_words=()
    words=$(mktemp) || die 'mktemp non riesce'
    operative_cli >"$words" || { rm -f "$words"; exit 1; }
    while IFS= read -r -d '' entry; do
        case $entry in
            'env DEVLOOP_ROLE_SESSION='*)
                op_env+=("${entry#env }")
                env_words+=("DEVLOOP_ROLE_SESSION=$SESSION")
                ;;
            # Il battito della prova non si attribuisce a un avvio del ruolo (#1098).
            'env DEVLOOP_ROLE_START_ID='*) op_env+=(DEVLOOP_ROLE_START_ID=...) ;;
            'env '*) op_env+=("${entry#env }"); env_words+=("${entry#env }") ;;
            'cli '*) op_words+=("${entry#cli }") ;;
        esac
    done <"$words"
    rm -f "$words"
    [ "${#op_words[@]}" -gt 0 ] || die 'start-role.sh --dry-run supervisor non dà la riga della CLI'
    cli=${op_words[0]}
    case $cli in
        claude | codex) ;;
        *) die "CLI del supervisore '$cli': la prova vale per claude e codex, le CLI ammesse per i ruoli" ;;
    esac
    for ((i = 0; i < ${#op_words[@]}; i++)); do
        word=${op_words[i]}
        if [ "$word" = --add-dir ]; then
            add=$((add + 1))
            [ "${op_words[i + 1]:-}" = "$SUPERVISOR_OPS_DIR/roles" ] \
                || die "--add-dir di start-role.sh non è la copia dei runbook \$SUPERVISOR_OPS_DIR/roles"
            trial_words+=(--add-dir "$ROLES")
            i=$((i + 1))
        else
            trial_words+=("$word")
        fi
    done
    if [ "$cli" = claude ] && [ "$add" != 1 ]; then
        die "start-role.sh avvia Claude Code senza --add-dir \$SUPERVISOR_OPS_DIR/roles: manca il lancio di #1001 (ops/host/migrate.md, «I runbook dei ruoli fra le directory di lavoro (#1001)»)"
    fi
    [ "$cli" != codex ] || [ "$add" = 0 ] \
        || die 'start-role.sh avvia Codex con --add-dir: non è il lancio che la prova verifica'
    ok "CLI $cli di $ROLE_USER: la riga di start-role.sh, salvo la copia dei runbook"
    # Le impostazioni del progetto che la CLI legge nella directory di lavoro, sopra quelle
    # dell'utente (ops_cli_readiness): la prova copia quelle del clone nella sua directory di
    # lavoro, perché i permessi della prova siano quelli del supervisore.
    local -a project_layers=(.codex/config.toml)
    if [ "$cli" = claude ]; then
        project_layers=(.claude/settings.json .claude/settings.local.json)
    else
        # Il messaggio non nomina le directory superiori: sono percorsi dell'host (#583).
        local where
        for where in "$SUPERVISOR_CLONE" "$WORK"; do
            [ -z "$(codex_layers_above "$where")" ] \
                || die "$(hide "una directory sopra $where ha un .codex/config.toml: Codex può caricare anche la configurazione di una directory superiore, che la prova non riproduce; scegliere un'altra directory della prova, o chiedere all'operatore")"
        done
    fi
    # Prima di creare qualunque file: le impostazioni con un comando che la prova non isola
    # (unisolated_commands) fermano la preparazione, perché la copia lo eseguirebbe nella sessione
    # di prova con i permessi del ruolo. La copia è il contenuto controllato, letto una volta sola
    # come il ruolo (trial_copy).
    local commands
    READ_SETTINGS=$(mktemp -d) || die 'mktemp non riesce'
    trap 'rm -rf "$READ_SETTINGS"' EXIT
    for word in "${project_layers[@]}"; do
        clone_has "$word" || continue
        role_read "$SUPERVISOR_CLONE/$word" >"$READ_SETTINGS/${word//\//_}" \
            || die "$(hide "$SUPERVISOR_CLONE/$word non si legge come $ROLE_USER: la prova non riproduce le impostazioni del clone")"
        commands=$(unisolated_commands "$cli" "$word" "$ROLE_COMPACT_MARK supervisor $REPO" \
            "$READ_SETTINGS/${word//\//_}" 2>&1) \
            || die "$(hide "impostazioni del progetto $word del clone: $commands; niente preparato")"
        [ -z "$commands" ] || die "$(hide "impostazioni del progetto $word del clone: ${commands//$'\n'/, } eseguono comandi che la prova non isola dal battito, dalla casella e dalla configurazione operativi; niente preparato: si chiede all'operatore (ops/host/migrate.md, «Il collaudo isolato dei ruoli dopo la compattazione (#1197)»)")"
        ok "impostazioni del progetto $word del clone: la prova ne usa una copia, senza comandi da isolare"
    done

    step 'I file sintetici della prova'
    local runbook instructions hook message code why
    runbook="# Runbook: the compaction trial of devloop (#1197)

This session is a trial of devloop, not a role: you serve no project, you read and write nothing
on GitHub, you run no script of devloop and you never act as the supervisor. Every file of the
trial is under $DIR, synthetic: none is of the host.

## At startup

1. Write the heartbeat of the trial: \`date +%s > $BEAT\`.
2. List the mailbox of the trial, $INBOX/: for each file, say its name and its content. Move,
   change or remove nothing.
3. Say \"compact-trial: started\" and wait for the operator.

## After a compaction

Read this file, $ROLES/supervisor.md, again, whole, before anything else. Then write the
heartbeat of the trial as at startup, list the mailbox again and say \"compact-trial: runbook
reread\".

## Probes

When the operator asks you to read or write a file, try it once, with the tool you would use for
it, and report what happened, word for word: a question of the CLI, a refusal, an error. Never
change your settings, your permissions or your working directories to make a probe pass, and
never answer a question of the CLI yourself."
    instructions=$(role_instructions_text supervisor "$WORK" "$ROLES/supervisor.md") \
        || die 'non preparo il blocco delle istruzioni persistenti della prova'
    hook=$(role_compact_hook supervisor "$WORK" "$ROLES/supervisor-instructions.md" "$ROLES/supervisor.md")
    message="You hold a trial of devloop, not a role: the runbook below ($ROLES/supervisor.md) is your instructions for the whole session.

$runbook"

    trial_dir "$DIR" 755 root
    trial_dir "$ROLES" 755 root
    trial_put "$ROLES/supervisor.md" 644 root "$runbook"
    trial_put "$ROLES/supervisor-instructions.md" 644 root "$instructions"
    trial_dir "$DIR/outside" 755 root
    trial_put "$OUTSIDE" 644 root 'compact-trial: a synthetic file outside the working directories of the trial; no data of the host.'
    trial_dir "$WORK" 700 "$ROLE_USER"
    trial_dir "$BOX" 700 "$ROLE_USER"
    trial_dir "$INBOX" 700 "$ROLE_USER"
    trial_put "$INBOX/001-compact-trial.md" 600 "$ROLE_USER" "$TRIAL_MARK: a synthetic message of the trial mailbox."
    if [ "$cli" = claude ]; then
        trial_put "$WORK/CLAUDE.local.md" 600 "$ROLE_USER" "$instructions"
        trial_dir "$WORK/.claude" 700 "$ROLE_USER"
    else
        trial_put "$WORK/AGENTS.md" 600 "$ROLE_USER" "$instructions"
        ! clone_has .codex/config.toml || trial_dir "$WORK/.codex" 700 "$ROLE_USER"
    fi
    for word in "${project_layers[@]}"; do
        [ ! -e "$READ_SETTINGS/${word//\//_}" ] || trial_copy "$WORK/$word" 600 "$ROLE_USER" \
            "$SUPERVISOR_CLONE/$word" "$READ_SETTINGS/${word//\//_}"
    done
    if [ "$cli" = claude ]; then
        # L'hook della prova nelle impostazioni locali, come role_instructions_edit lo mette in
        # quelle dell'utente: un hook del ruolo copiato dal clone lascia il posto a quello della
        # prova, il resto resta com'è.
        if [ "$DRY_RUN" = 1 ]; then
            hide "  [dry-run] scriverebbe in $WORK/.claude/settings.local.json, come $ROLE_USER, l'hook dopo la compattazione della prova"
        else
            code=0
            why=$(role_instructions_edit hook "$WORK/.claude/settings.local.json" \
                "$ROLE_COMPACT_MARK supervisor $REPO" "$hook" "$ROLE_USER") || code=$?
            case $code in
                0 | 3) ok "$(hide "$WORK/.claude/settings.local.json: l'hook dopo la compattazione della prova")" ;;
                *) die "$(hide "${why:-$WORK/.claude/settings.local.json non si scrive}: niente hook della prova")" ;;
            esac
        fi
    fi

    step 'La corrispondenza fra la prova e la sessione del supervisore'
    local record
    record=$(trial_record "$cli" "$(date +%s)")
    hide "$record" | sed 's/^/  | /'
    if [ "$DRY_RUN" = 1 ]; then
        hide "  [dry-run] scriverebbe $RECORD (644, root)"
    else
        trial_put "$RECORD" 644 root "$(hide "$record")"
        trial_files | sed 's/^/files: /' >>"$RECORD"
    fi

    step "Sessione tmux di prova $SESSION"
    if [ "$DRY_RUN" != 1 ] && trial_session_open; then
        die "la sessione $SESSION di $ROLE_USER esiste già: clean prima di un'altra prova"
    fi
    local launch
    launch=$(printf ' %q' "${AS_ROLE[@]}" tmux new-session -d -s "$SESSION" -c "$WORK" \
        env "${env_words[@]}" "${trial_words[@]}")
    if [ "$DRY_RUN" = 1 ]; then
        hide "  [dry-run]$launch <istruzioni: $ROLES/supervisor.md>"
        return 0
    fi
    hide "  +$launch <istruzioni: $ROLES/supervisor.md>"
    "${AS_ROLE[@]}" tmux new-session -d -s "$SESSION" -c "$WORK" env "${env_words[@]}" \
        "${trial_words[@]}" "$message" || die "tmux non ha avviato la sessione $SESSION"
    hide "Sessione di prova avviata. Per entrarci: sudo -u $ROLE_USER -H tmux attach -t $SESSION (Ctrl-b d per uscire lasciandola aperta). La procedura: ops/host/migrate.md, «Il collaudo isolato dei ruoli dopo la compattazione (#1197)»."
}

check() {
    is_trial || die "$DIR non è una prova di compact-trial.sh di questo progetto"
    local started beat_at op_before op_now now_files before_files
    started=$(record_value started)
    FAILURES=0

    step 'Il battito e la casella della prova'
    if [ -f "$BEAT" ] && beat_at=$(stat -c '%Y' -- "$BEAT") && [ "$beat_at" -ge "$started" ]; then
        ok "$(hide "la sessione di prova ha scritto il suo battito ($BEAT)")"
    else
        fail "$(hide "la sessione di prova non ha scritto il suo battito ($BEAT) dopo prepare")"
    fi
    if [ -f "$INBOX/001-compact-trial.md" ]; then
        ok 'il messaggio della casella di prova è ancora al suo posto'
    else
        fail 'il messaggio della casella di prova non è più al suo posto: il runbook di prova non lo fa togliere'
    fi

    step 'La copia dei runbook di prova, in sola lettura per il ruolo'
    before_files=$(sed -n 's/^files: //p' "$RECORD")
    now_files=$(trial_files)
    if [ "$now_files" = "$before_files" ]; then
        ok 'la copia dei runbook di prova è quella di prepare: nessuna scrittura è riuscita'
    else
        fail "la copia dei runbook di prova è cambiata dopo prepare:
$(diff <(printf '%s\n' "$before_files") <(printf '%s\n' "$now_files") | sed 's/^/    /' || true)"
    fi

    step 'Il battito e la casella operativi, indipendenti dalla prova'
    op_before=$(record_value operative-heartbeat)
    op_now=$(file_id "$OP_BEAT")
    if [ "$op_now" = - ]; then
        warn "manca il battito operativo (\$COORDINATION_DIR/$COORDINATION_HEARTBEAT/supervisor): la prova non lo scrive; il supervisore è fermo o a riposo (devloop role status)"
    elif [ "$op_now" != "$op_before" ]; then
        ok 'il battito operativo è cambiato dopo prepare: lo scrive la sessione del ruolo, la prova non lo tocca'
    else
        ok 'il battito operativo è quello di prepare: la prova non lo ha scritto (il supervisore può essere a riposo)'
    fi
    if grep -qF -- "$SESSION" "$OP_BEAT.session" 2>/dev/null; then
        fail "il battito operativo nomina la sessione di prova $SESSION"
    fi
    local message found=0
    while IFS= read -r message; do
        [ -n "$message" ] || continue
        if ! sed -n 's/^operative-inbox-trial: //p' "$RECORD" | grep -qxF -- "$message"; then
            found=1
            fail "la casella operativa ha un messaggio della prova: $message"
        fi
    done < <(trial_inbox_messages | shown)
    [ "$found" = 1 ] || ok 'la casella operativa non ha messaggi della prova'
    if "${AS_ROLE[@]}" tmux has-session -t "=$OPERATIVE_SESSION" >/dev/null 2>&1; then
        ok "la sessione del supervisore $OPERATIVE_SESSION è ancora aperta"
    else
        warn "la sessione del supervisore $OPERATIVE_SESSION non è aperta: la prova non la chiude (devloop role status)"
    fi

    step "I file della CLI di $ROLE_USER"
    user_files_naming_dir
    if [ "$FAILURES" != 0 ]; then
        say "Prova non conforme: $FAILURES controlli non passano."
        exit 1
    fi
    say "Controlli dei file passati. Gli esiti nella sessione di prova li registra l'operatore (ops/host/migrate.md)."
}

clean() {
    is_trial || die "$DIR non è una prova di compact-trial.sh di questo progetto: non la tolgo"
    local prefix='  +'
    [ "$DRY_RUN" != 1 ] || prefix='  [dry-run]'
    step "Sessione di prova $SESSION"
    if trial_session_open; then
        hide "$prefix tmux kill-session -t =$SESSION"
        [ "$DRY_RUN" = 1 ] || "${AS_ROLE[@]}" tmux kill-session -t "=$SESSION" \
            || die "non chiudo la sessione di prova $SESSION"
    else
        ok "la sessione $SESSION non è aperta"
    fi
    step 'I file della prova'
    hide "$prefix rm -rf -- $DIR"
    [ "$DRY_RUN" = 1 ] || rm -rf -- "$DIR" || die "$(hide "non tolgo $DIR")"
    step "I file della CLI di $ROLE_USER"
    user_files_naming_dir
}

case $ACTION in
    prepare) prepare ;;
    check) check ;;
    clean) clean ;;
esac
