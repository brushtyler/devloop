#!/usr/bin/env bash
# Prepara l'utente degli agent (#415): l'utente di sistema con cui devloop avvia le CLI degli
# agent e i test, che non legge le chiavi delle app né lo state_dir. Crea l'utente, le sue
# directory delle CLI, le ACL (attraversamento della home di devloop; scrittura solo dentro i
# worktree e nelle directory che devloop crea per i turni e i test, mai in .git né nelle
# directory che le contengono; nessun accesso al resto dello state_dir; sessioni leggibili da
# devloop) e il sudoers che permette a devloop di avviare solo le CLI, bash e kill come
# quell'utente.
# Un solo utente esegue implementer e reviewer (#438): la sua home e le directory delle CLI
# (AGENT_CLI_DIRS di ops/lib.sh) diventano di root, del suo gruppo e con lo sticky bit (1770,
# #517), e i file che portano istruzioni, configurazione, plugin o binari (AGENT_CLI_SEALED,
# ~/.local compreso) di root e non scrivibili, con un segnaposto di root dove mancano: un turno
# non li cambia per i turni dopo. L'utente degli agent crea e sostituisce nelle directory delle
# CLI solo le proprie voci (credenziali, lock, sessioni, cache e log), e devloop ammette solo
# quelle della lista AGENT_CLI_ALLOWED: lo script segnala le altre. Crea sue le voci che le CLI
# creano al primo uso (AGENT_CLI_WRITABLE). Senza --unseal limita trustedWorkspaces di agy alla
# directory dei worktree, e segnala i processi attivi dell'utente degli agent (il demone che il
# login di codex lascia acceso) con il comando per fermarli e quello per togliere le voci
# sconosciute (#572). --unseal rende all'utente degli agent le directory delle CLI, per installarle, aggiornarle
# o fare un login a loop fermo; devloop non parte finché lo script non viene rieseguito senza.
# Installa anche l'helper di root dei turni (TURN_HELPER, da turn-unit.sh), la slice
# devloop-turns.slice e la directory dei /tmp dei turni (ADR 0011, #742). Alla radice della home
# rende di root, con un segnaposto dove mancano, i file della shell e di avvio
# (AGENT_HOME_SEALED), e segnala le voci che non sono nelle liste (ADR 0011, D6, #792); mette
# l'utente degli agent nei file deny di cron e di at, gli toglie il linger e segnala i suoi
# lavori in coda (D7, #792).
# Idempotente: si può rieseguire, fa solo ciò che manca. Non scrive segreti. Le CLI, i loro
# login e la chiave [agent_user] nell'overlay restano passi manuali (ops/README.md).
# Va eseguito dopo setup-devloop.sh, e di nuovo dopo aver copiato file nello state_dir.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

UNSEAL=0

usage() {
    say "Uso: sudo bash $0 [--params FILE] [--dry-run] [--yes] [--unseal]"
    say
    say "  --unseal        rende all'utente degli agent le directory delle sue CLI, per installarle,"
    say "                  aggiornarle o fare un login a loop fermo; poi si riesegue senza"
    say "$OPS_COMMON_HELP"
}

while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --unseal) UNSEAL=1; shift ;;
        *) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
    esac
done

# Gli utenti dei ruoli qui non si toccano (#643; setup-devloop.sh).
OPS_DEFER_ROLE_USERS=1
ops_load_params
ops_check_platform
require_root

STATE="$STATE_PATH"

# acl_entry PATH ENTRY: la riga ENTRY (per esempio user:x:--x o default:user:x:rwx) nell'ACL
# di PATH, o niente. getfacl può aggiungere alla riga un commento #effective.
acl_entry() {
    getfacl -p --omit-header "$1" 2>/dev/null | grep -E -- "^$2([[:space:]]|\$)" || true
}

# ensure_acl PATH SPEC ENTRY...: applica `setfacl -m SPEC` a PATH se manca una delle righe ENTRY.
ensure_acl() {
    local path=$1 spec=$2 entry missing=0
    shift 2
    for entry in "$@"; do
        [ -n "$(acl_entry "$path" "$entry")" ] || missing=1
    done
    if [ "$missing" = 0 ]; then
        ok "ACL di $path: $*"
    else
        run setfacl -m "$spec" "$path"
    fi
}

step "Utente $DEVLOOP_USER"
if user_exists "$DEVLOOP_USER" && [ -d "$DEVLOOP_HOME" ]; then
    ok "l'utente $DEVLOOP_USER e $DEVLOOP_HOME esistono"
elif [ "$DRY_RUN" = 1 ]; then
    warn "l'utente $DEVLOOP_USER o $DEVLOOP_HOME non esiste ancora: eseguire prima setup-devloop.sh"
else
    die "l'utente $DEVLOOP_USER o $DEVLOOP_HOME non esiste: eseguire prima setup-devloop.sh"
fi

step "Utente $AGENT_USER"
if user_exists "$AGENT_USER"; then
    ok "l'utente $AGENT_USER esiste"
else
    run useradd --create-home --home-dir "$AGENT_HOME" --shell /bin/bash "$AGENT_USER"
fi

AGENT_GROUP=$(id -gn "$AGENT_USER" 2>/dev/null || printf '%s' "$AGENT_USER")

# owned PATH MODE OWNER GROUP: la directory PATH con MODE, di OWNER:GROUP; la crea se manca.
owned() {
    local path=$1 mode=$2 owner=$3 group=$4
    if [ ! -d "$path" ]; then
        run install -d -m "$mode" -o "$owner" -g "$group" "$path"
    elif [ "$(stat -c '%a %U %G' "$path")" = "$mode $owner $group" ]; then
        ok "$path: $mode, $owner:$group"
    else
        run chown "$owner:$group" "$path"
        run chmod "$mode" "$path"
    fi
}

step "Home di $AGENT_USER: di root, sticky (#438)"
# L'utente degli agent vi crea le voci di stato e di cache delle CLI, ma non rinomina né rimuove
# quelle di root: le directory delle CLI e ~/.local.
owned "$AGENT_HOME" 1770 root "$AGENT_GROUP"

if [ "$UNSEAL" = 1 ]; then
    step "Directory delle CLI aperte a $AGENT_USER (--unseal)"
    for entry in "${AGENT_CLI_DIRS[@]}" .local; do
        if [ -e "$AGENT_HOME/$entry" ]; then
            run chown -hR "$AGENT_USER:$AGENT_GROUP" "$AGENT_HOME/$entry"
        else
            run install -d -m 755 -o "$AGENT_USER" -g "$AGENT_GROUP" "$AGENT_HOME/$entry"
        fi
    done
    [ -d "$AGENT_HOME/.local/bin" ] \
        || run install -d -m 755 -o "$AGENT_USER" -g "$AGENT_GROUP" "$AGENT_HOME/.local/bin"
    warn "$AGENT_USER può ora cambiare istruzioni, configurazione e binari delle CLI: devloop non parte finché non si riesegue lo script senza --unseal"
else
    step "Directory delle CLI di $AGENT_USER: di root, sticky (#517)"
    # Come la home: vi crea e sostituisce le proprie voci (credenziali salvate con un file
    # temporaneo e un rename, lock, cache), ma non rinomina né rimuove quelle di root, né le
    # directory stesse. Ciò che non deve creare (un file di istruzioni, un agent, una skill, un
    # hook) è un segnaposto di root, qui sotto; ciò che non è nella lista AGENT_CLI_ALLOWED
    # devloop lo rifiuta prima di ogni turno.
    for dir in "${AGENT_CLI_DIRS[@]}"; do
        owned "$AGENT_HOME/$dir" 1770 root "$AGENT_GROUP"
        # Con un'ACL (quella che una versione precedente dava a ~/.claude e ~/.codex per
        # $DEVLOOP_USER, quando erano 755) chmod cambia la maschera, non la voce del gruppo, che
        # resterebbe r-x: il gruppo dell'utente degli agent deve poter scrivere.
        ensure_acl "$AGENT_HOME/$dir" "g::rwx" "group::rwx"
    done
    step "~/.local di $AGENT_USER: di root (#438)"
    # Del gruppo dell'utente degli agent, come la sigillatura qui sotto vuole .local e ciò che
    # contiene (#680): con un altro gruppo i due passi si annullerebbero a ogni esecuzione.
    for dir in .local .local/bin; do
        owned "$AGENT_HOME/$dir" 755 root "$AGENT_GROUP"
    done
fi

step "Voci che le CLI creano al primo uso: di $AGENT_USER (#494)"
# Le voci che una CLI crea al primo uso (AGENT_CLI_WRITABLE di ops/lib.sh, per agy la directory
# del wrapper del suo strumento di shell) le crea lo script, sue, anche se dal #517 l'utente
# degli agent potrebbe crearle da sé. devloop controlla ciò che vi scrive prima di ogni turno di
# agy.
for entry in "${AGENT_CLI_WRITABLE[@]}"; do
    if [ -L "$AGENT_HOME/$entry" ]; then
        todo "$AGENT_HOME/$entry è un link: sostituirlo con una directory di $AGENT_USER"
    else
        owned "$AGENT_HOME/$entry" 700 "$AGENT_USER" "$AGENT_GROUP"
    fi
done

step "Sessioni di $AGENT_USER"
# ~/.claude/projects e ~/.codex/sessions: le sessioni restano dell'utente degli agent, come i
# login e le altre voci che le CLI creano; devloop le legge (stallo, devloop follow).
for dir in "$AGENT_HOME/.claude/projects" "$AGENT_HOME/.codex/sessions"; do
    if [ -d "$dir" ]; then
        ok "$dir esiste"
    else
        run install -d -m 750 -o "$AGENT_USER" -g "$AGENT_GROUP" "$dir"
    fi
done

step 'Claude Code senza aggiornamenti automatici'
SETTINGS="$AGENT_HOME/.claude/settings.json"
if [ -f "$SETTINGS" ]; then
    ok "$SETTINGS esiste: verificare a mano autoUpdates: false e DISABLE_AUTOUPDATER=1"
else
    put_file "$SETTINGS" 644 root '{
  "autoUpdates": false,
  "env": {
    "DISABLE_AUTOUPDATER": "1"
  }
}' || true
fi

if [ "$UNSEAL" != 1 ]; then
    step "Istruzioni, configurazione e binari delle CLI: di root, leggibili, non scrivibili (#438)"
    # Del gruppo dell'utente degli agent, che li legge e attraversa (un settings.json 600 o una
    # directory 700 di una versione precedente restano leggibili) ma non li scrive né ne cambia
    # il modo: solo il proprietario, root, può.
    # unsealed PATH: qualcosa in PATH non è di root:AGENT_GROUP, o è scrivibile da gruppo o
    # altri, o non è leggibile (una directory attraversabile) dal gruppo. Senza il gruppo (in
    # --dry-run, prima di creare l'utente) tutto va sigillato.
    unsealed() {
        getent group "$AGENT_GROUP" >/dev/null || return 0
        [ -n "$(find "$1" \( ! -user root -o ! -group "$AGENT_GROUP" \
            -o \( ! -type l \( -perm /022 -o ! -perm -040 \) \) \
            -o \( -type d ! -perm -010 \) \) -print -quit 2>/dev/null)" ]
    }
    # placeholder ENTRY [TYPE]: il segnaposto di root della voce sigillata ENTRY che non esiste
    # (#517), perché nelle directory delle CLI e nella home, scrivibili, l'utente degli agent non
    # possa crearla: un file vuoto se il nome ha un'estensione ({} per un .json, che la CLI
    # legge), altrimenti una directory vuota; con TYPE (f o d, di AGENT_HOME_SEALED, #792) quel
    # tipo. Di root e del gruppo dell'utente degli agent, che lo legge ma non lo scrive, e non lo
    # rinomina né lo rimuove (sticky bit). Il file entra nel registro dell'installazione (#740)
    # con il suo modello, o con questo script se è vuoto.
    placeholder() {
        local path=$AGENT_HOME/$1 name=${1##*/} type=${2:-} source=/dev/null origin
        if [ -z "$type" ]; then
            case $name in ?*.*) type=f ;; *) type=d ;; esac
        fi
        case $type in
            f)
                origin=$OPS_DIR/host/setup-agent-user.sh
                case $name in
                    *.json) source=$OPS_DIR/host/placeholder.json; origin=$source ;;
                esac
                run install -m 644 -o root -g "$AGENT_GROUP" "$source" "$path"
                ops_record "$path" "$origin" ;;
            *) run install -d -m 755 -o root -g "$AGENT_GROUP" "$path" ;;
        esac
    }
    # Le voci sigillate delle directory delle CLI e, dal #792, i file della shell e di avvio
    # della radice della home (AGENT_HOME_SEALED, con il loro tipo).
    SEALED=("${AGENT_CLI_SEALED[@]}")
    declare -A SEALED_TYPE=()
    for spec in "${AGENT_HOME_SEALED[@]}"; do
        SEALED+=("${spec%:*}")
        SEALED_TYPE[${spec%:*}]=${spec##*:}
    done
    for entry in "${SEALED[@]}"; do
        path="$AGENT_HOME/$entry"
        if ! [ -e "$path" ] && ! [ -L "$path" ]; then
            placeholder "$entry" "${SEALED_TYPE[$entry]:-}"
        elif unsealed "$path"; then
            run chown -hR "root:$AGENT_GROUP" "$path"
            # chmod segue un link dato come argomento: il target si controlla qui sotto.
            [ -L "$path" ] || run chmod -R g+rX,go-w "$path"
        else
            ok "$path: di root, leggibile da $AGENT_USER, non scrivibile"
        fi
    done
    # Un link che porta fuori da ciò che è sigillato (anche un eseguibile di ~/.local/bin, una
    # directory delle CLI o un file di istruzioni): il controllo all'avvio segue i link e
    # rifiuta un target che l'utente degli agent può cambiare, che va quindi reso di root a mano.
    home_real=$(readlink -f -- "$AGENT_HOME" 2>/dev/null || printf '%s' "$AGENT_HOME")
    sealed_target() {
        local entry
        for entry in "${SEALED[@]}"; do
            case $1 in "$home_real/$entry" | "$home_real/$entry/"*) return 0 ;; esac
        done
        return 1
    }
    # Le directory delle CLI stesse (non ciò che contengono: sessioni e stato restano
    # dell'utente degli agent) e tutto ciò che è sigillato.
    for dir in "${AGENT_CLI_DIRS[@]}"; do
        [ -L "$AGENT_HOME/$dir" ] \
            && todo "$AGENT_HOME/$dir è un link: sostituirlo con una directory di root"
    done
    for entry in "${SEALED[@]}"; do
        path="$AGENT_HOME/$entry"
        [ -e "$path" ] || [ -L "$path" ] || continue
        while IFS= read -r -d '' link; do
            target=$(readlink -f -- "$link") || target='(irrisolvibile)'
            sealed_target "$target" \
                || todo "$link porta a $target: renderlo di root, leggibile e non scrivibile da $AGENT_USER, o sostituire il link"
        done < <(find "$path" -type l -print0 2>/dev/null)
    done

    step "codex senza memorie: [features] memories = false in ~/.codex/config.toml (#517)"
    # Le memorie di codex (memories_1.sqlite) restano spente in modo esplicito, così un cambio
    # del default di codex non le riaccende: un turno non rilegge ciò che un altro vi lascia, e i
    # turni di codex girano in parallelo. devloop e check-host.sh rifiutano un config.toml senza
    # la riga, o che la imposta a un altro valore: lo script aggiunge la riga che manca, non ne
    # cambia una che c'è.
    CODEX_CONFIG="$AGENT_HOME/.codex/config.toml"
    if [ -L "$CODEX_CONFIG" ]; then
        todo "$CODEX_CONFIG è un link: impostare a mano [features] memories = false nel file a cui porta"
    else
        codex_new=$(mktemp)
        codex_status=0
        codex_why=$(codex_memories "$CODEX_CONFIG" "$codex_new") || codex_status=$?
        case $codex_status in
            0) ok "$CODEX_CONFIG imposta [features] memories = false" ;;
            3) codex_mode=$(stat -c %a "$CODEX_CONFIG" 2>/dev/null) || codex_mode=644
               if [ "$DRY_RUN" = 1 ]; then
                   say "  [dry-run] scriverebbe $CODEX_CONFIG (mode $codex_mode, proprietario root):"
                   sed 's/^/    | /' "$codex_new"
               else
                   run install -m "$codex_mode" -o root -g "$AGENT_GROUP" "$codex_new" "$CODEX_CONFIG"
                   # Nel registro (#740), con codex_memories di lib.sh, che compone il file.
                   ops_record "$CODEX_CONFIG" "$OPS_DIR/lib.sh"
               fi ;;
            *) todo "${codex_why:-$CODEX_CONFIG non si legge}: impostare a mano [features] memories = false; devloop non parte finché manca" ;;
        esac
        rm -f "$codex_new"
    fi

    step "codex: le skill di sistema in ~/$CODEX_SYSTEM_SKILLS (#743)"
    # codex le crea alla prima esecuzione, non al login: dopo la chiusura ~/.codex/skills è di
    # root e codex non può più crearle. Lo script lo segnala con i passi, non esegue codex.
    if ! [ -x "$AGENT_HOME/.local/bin/codex" ]; then
        ok "codex non è installato: nessuna skill di sistema da controllare"
    elif [ -d "$AGENT_HOME/$CODEX_SYSTEM_SKILLS" ]; then
        ok "$AGENT_HOME/$CODEX_SYSTEM_SKILLS esiste"
    else
        todo "$AGENT_HOME/$CODEX_SYSTEM_SKILLS non c'è: codex crea le sue skill di sistema alla prima esecuzione, non al login, e con ~/.codex/skills chiusa non può più crearle (a ogni avvio un errore con permission denied, e check-host.sh fallisce). A loop fermo: rieseguire lo script con --unseal, eseguire codex una volta come $AGENT_USER con: $(codex_first_run_cmd); poi rieseguire lo script senza --unseal"
    fi

    step "agy: trustedWorkspaces al più la directory dei worktree (#572)"
    # Il login interattivo di agy chiede di fidarsi della directory corrente, la home
    # dell'utente degli agent, che va rifiutata: l'utente degli agent non ha un clone suo, e i
    # turni girano nei worktree dello state_dir. Lo script scrive nel settings.json sigillato
    # al più quella directory, al posto di un valore più largo o che manca; un valore già più
    # stretto non lo tocca.
    AGY_SETTINGS="$AGENT_HOME/.gemini/antigravity-cli/settings.json"
    AGY_WORKTREES="$STATE/worktrees"
    if [ -L "$AGY_SETTINGS" ]; then
        todo "$AGY_SETTINGS è un link: impostare a mano trustedWorkspaces al più a [\"$AGY_WORKTREES\"] nel file a cui porta"
    else
        agy_new=$(mktemp)
        agy_status=0
        agy_why=$(agy_trusted_workspaces narrow "$AGY_SETTINGS" "$AGY_WORKTREES" "$agy_new") \
            || agy_status=$?
        case $agy_status in
            0) ok "$AGY_SETTINGS: trustedWorkspaces non nomina nulla fuori da $AGY_WORKTREES" ;;
            3) agy_mode=$(stat -c %a "$AGY_SETTINGS" 2>/dev/null) || agy_mode=644
               if [ "$DRY_RUN" = 1 ]; then
                   say "  [dry-run] scriverebbe $AGY_SETTINGS (mode $agy_mode, proprietario root):"
                   sed 's/^/    | /' "$agy_new"
               else
                   run install -m "$agy_mode" -o root -g "$AGENT_GROUP" "$agy_new" "$AGY_SETTINGS"
                   # Nel registro (#740), con agy_trusted_workspaces di lib.sh, che compone il file.
                   ops_record "$AGY_SETTINGS" "$OPS_DIR/lib.sh"
               fi ;;
            *) todo "${agy_why:-$AGY_SETTINGS non si legge}: impostare a mano trustedWorkspaces al più a [\"$AGY_WORKTREES\"]" ;;
        esac
        rm -f "$agy_new"
    fi

    step "Processi di $AGENT_USER (#572)"
    # A loop fermo nessun processo dell'utente degli agent resta acceso. Il login interattivo di
    # codex lascia acceso il suo demone (`codex app-server`), che crea voci fuori dalla lista
    # qui sotto e le ricrea finché gira: va fermato prima di toglierle. Lo script lo segnala e
    # stampa il comando, non lo esegue. Solo PID e nome: la riga di comando non si stampa.
    agent_procs=$(pgrep -l -u "$AGENT_USER" 2>/dev/null) || agent_procs=
    if [ -n "$agent_procs" ]; then
        agent_pids=$(printf '%s\n' "$agent_procs" | awk '{print $1}' | tr '\n' ' ')
        todo "processi attivi di $AGENT_USER: $(printf '%s\n' "$agent_procs" | tr '\n' ',' | sed 's/,$//; s/,/, /g') (il login di codex lascia acceso il demone codex app-server): fermarli, a loop fermo, con: sudo kill ${agent_pids% }; poi togliere le voci segnalate qui sotto e rieseguire lo script"
    else
        ok "nessun processo di $AGENT_USER attivo"
    fi

    step "Voci delle directory delle CLI: solo quelle della lista (#517)"
    # devloop rifiuta ogni turno finché una directory delle CLI contiene una voce che non è
    # nella lista (AGENT_CLI_ALLOWED), né sigillata né una directory delle CLI: lo script la
    # segnala, non la rimuove, e stampa il comando per toglierle (#572).
    unknown=0
    remove=()
    for dir in "${AGENT_CLI_DIRS[@]}"; do
        [ -d "$AGENT_HOME/$dir" ] && ! [ -L "$AGENT_HOME/$dir" ] || continue
        while IFS= read -r -d '' record && IFS= read -r -d '' target; do
            type=${record%%/*} name=${record#*/}
            if agent_cli_entry_known "$dir" "$name" "$type" "$target" "$AGENT_HOME"; then
                continue
            else
                known=$?
            fi
            unknown=1
            remove+=("$AGENT_HOME/$dir/$name")
            if [ "$known" = 4 ]; then
                todo "$AGENT_HOME/$dir/$name è un link a $target, che non è un file regolare (un altro link, che potrebbe uscire dalla directory, o nulla): rimuoverlo come $AGENT_USER, a loop fermo"
            elif [ "$known" = 3 ]; then
                todo "$AGENT_HOME/$dir/$name è un link a $target, fuori dalla directory che AGENT_CLI_LINKS ammette per quel nome: rimuoverlo come $AGENT_USER, a loop fermo"
            elif [ "$known" = 2 ]; then
                todo "$AGENT_HOME/$dir/$name è di tipo $type, che la lista AGENT_CLI_ALLOWED non ammette per quel nome: rimuoverla come $AGENT_USER, a loop fermo"
            else
                todo "$AGENT_HOME/$dir/$name non è nella lista AGENT_CLI_ALLOWED: rimuoverla come $AGENT_USER, a loop fermo, o aggiungerla alla lista con una PR (ops/host/migrate.md)"
            fi
        done < <(find "$AGENT_HOME/$dir" -mindepth 1 -maxdepth 1 -printf '%y/%f\0%l\0' 2>/dev/null)
    done
    if [ "$unknown" = 1 ]; then
        remove_cmd="sudo -u $(printf '%q' "$AGENT_USER") rm -rf --"
        for path in "${remove[@]}"; do
            remove_cmd+=" $(printf '%q' "$path")"
        done
        todo "per togliere queste voci come $AGENT_USER, a loop fermo e dopo aver fermato i suoi processi: $remove_cmd"
    else
        ok "le directory delle CLI contengono solo voci della lista"
    fi

    step "Voci della radice di $AGENT_HOME: solo quelle delle liste (ADR 0011, D6, #792)"
    # Le directory delle CLI, le voci sigillate e quelle di AGENT_HOME_ALLOWED: check-host.sh
    # segnala le altre come errori. Lo script le segnala, non le rimuove, e stampa il comando per
    # toglierle, come per le directory delle CLI.
    remove=()
    while IFS= read -r -d '' record; do
        type=${record%%/*} name=${record#*/}
        if agent_home_entry_known "$name" "$type"; then
            continue
        else
            known=$?
        fi
        remove+=("$AGENT_HOME/$name")
        if [ "$known" = 2 ]; then
            todo "$AGENT_HOME/$name è di tipo $type, che la lista AGENT_HOME_ALLOWED non ammette per quel nome: rimuoverla come $AGENT_USER, a loop fermo"
        else
            todo "$AGENT_HOME/$name non è nella lista AGENT_HOME_ALLOWED: un turno vi lascerebbe ciò che i turni dopo leggono; rimuoverla come $AGENT_USER, a loop fermo, o aggiungerla alla lista con una PR (ops/host/migrate.md)"
        fi
    done < <(find "$AGENT_HOME" -mindepth 1 -maxdepth 1 -printf '%y/%f\0' 2>/dev/null)
    if [ "${#remove[@]}" -gt 0 ]; then
        remove_cmd="sudo -u $(printf '%q' "$AGENT_USER") rm -rf --"
        for path in "${remove[@]}"; do
            remove_cmd+=" $(printf '%q' "$path")"
        done
        todo "per togliere queste voci come $AGENT_USER, a loop fermo e dopo aver fermato i suoi processi: $remove_cmd"
    else
        ok "la radice di $AGENT_HOME contiene solo voci delle liste"
    fi
fi

step "cron, at e linger di $AGENT_USER (ADR 0011, D7, #792)"
# Un turno non lascia lavori che un altro servizio avvia dopo, fuori dalla sua unità: crontab e at
# sono rifiutati nell'unità (NoNewPrivileges=yes); qui, come secondo strato, l'utente degli agent
# nei file deny, nessun suo lavoro in coda e nessun linger (con il linger il gestore utente di
# systemd, e i suoi timer, partirebbe senza una sessione). Lo script non cambia un file allow che
# lo nomina e non toglie i lavori in coda: li segnala.
# deny_user FILE: aggiunge l'utente degli agent, su una riga sua, al file deny FILE, che crea se
# manca.
deny_user() {
    local file=$1 on_disk
    on_disk=$(host_path "$file")
    if ops_listed "$on_disk" "$AGENT_USER"; then
        ok "$file nomina $AGENT_USER"
        return
    fi
    if [ -L "$on_disk" ] || { [ -e "$on_disk" ] && ! [ -f "$on_disk" ]; }; then
        todo "$file non è un file regolare: aggiungervi a mano $AGENT_USER, su una riga sua"
        return
    fi
    [ -e "$on_disk" ] || run install -m 644 -o root -g root /dev/null "$on_disk"
    # Su una riga sua, anche se il file non finisce con un a capo.
    run sh -c '[ -z "$(tail -c 1 "$2")" ] || echo >>"$2"; printf "%s\n" "$1" >>"$2"' _ \
        "$AGENT_USER" "$on_disk"
}
access=$(jobs_access "$CRON_ALLOW" "$CRON_DENY" "$AGENT_USER" allow) || true
case $access in
    allow-absent) ok "$CRON_ALLOW non nomina $AGENT_USER: non può usare cron" ;;
    allow-named) todo "$CRON_ALLOW nomina $AGENT_USER: toglierlo a mano, perché non possa usare cron" ;;
    *) deny_user "$CRON_DENY" ;;
esac
access=$(jobs_access "$AT_ALLOW" "$AT_DENY" "$AGENT_USER" deny) || true
case $access in
    allow-absent) ok "$AT_ALLOW non nomina $AGENT_USER: non può usare at" ;;
    allow-named) todo "$AT_ALLOW nomina $AGENT_USER: toglierlo a mano, perché non possa usare at" ;;
    none) ok "né $AT_ALLOW né $AT_DENY: at ammette solo root" ;;
    *) deny_user "$AT_DENY" ;;
esac
jobs=$(queued_jobs "$AGENT_USER") || true
if [ -n "$jobs" ]; then
    todo "lavori di $AGENT_USER in coda: $(printf '%s\n' "$jobs" | paste -sd ' '); toglierli a loop fermo (crontab -r -u $AGENT_USER per la crontab, atq e atrm per i lavori di at)"
else
    ok "nessun lavoro di $AGENT_USER nelle code di cron e at"
fi
linger=$(host_path "$LINGER_DIR/$AGENT_USER")
if [ -e "$linger" ] || [ -L "$linger" ]; then
    run loginctl disable-linger "$AGENT_USER"
else
    ok "$AGENT_USER senza linger"
fi

step "Sessioni di $AGENT_USER leggibili da $DEVLOOP_USER"
ensure_acl "$AGENT_HOME" "u:$DEVLOOP_USER:--x" "user:$DEVLOOP_USER:--x"
for dir in "$AGENT_HOME/.claude" "$AGENT_HOME/.codex"; do
    ensure_acl "$dir" "u:$DEVLOOP_USER:--x" "user:$DEVLOOP_USER:--x"
done
for dir in "$AGENT_HOME/.claude/projects" "$AGENT_HOME/.codex/sessions"; do
    ensure_acl "$dir" "u:$DEVLOOP_USER:r-x,d:u:$DEVLOOP_USER:r-x,d:u:$AGENT_USER:rwx" \
        "user:$DEVLOOP_USER:r-x" "default:user:$DEVLOOP_USER:r-x"
done

step "Accesso di $AGENT_USER al clone di devloop"
# Solo attraversamento della home di devloop: ~/.ghapps, ~/.claude e ~/.codex restano 700.
ensure_acl "$DEVLOOP_HOME" "u:$AGENT_USER:--x" "user:$AGENT_USER:--x"
# I metadati git del clone (.git, .git/worktrees/<nome> compresi) restano solo leggibili: chi li
# scrive può far eseguire a devloop un hook o una configurazione sua quando committa in un
# worktree. Le ACL che una versione precedente dava qui all'utente degli agent si tolgono.
GIT_WORKTREES="$DEVLOOP_CLONE/.git/worktrees"
if [ -d "$GIT_WORKTREES" ] \
    && getfacl -R -p "$GIT_WORKTREES" 2>/dev/null | grep -qE "^(default:)?user:$AGENT_USER:"; then
    run setfacl -R -b "$GIT_WORKTREES"
else
    ok "nessuna ACL di $AGENT_USER in $GIT_WORKTREES"
fi

step "state_dir: dentro i worktree e le directory dei turni sì, il resto no"
for dir in worktrees agent-shared agent-shared/schemas agent-shared/turns agent-shared/tmp \
    agent-shared/gh-config; do
    [ -d "$STATE/$dir" ] || as_user "$DEVLOOP_USER" mkdir -p "$STATE/$dir"
done
# Lo state_dir: solo attraversamento, e nessun accesso alle voci che vi si creeranno.
ensure_acl "$STATE" "u:$AGENT_USER:--x,d:u:$AGENT_USER:---" \
    "user:$AGENT_USER:--x" "default:user:$AGENT_USER:---"
# acl_container DIR: l'utente degli agent entra in DIR ma non lo scrive, così non sostituisce
# né collega ciò che devloop vi crea; scrive in ciò che vi si creerà (un worktree, la directory
# di un turno o dei test), che devloop può poi rimuovere.
acl_container() {
    ensure_acl "$1" "u:$AGENT_USER:r-x,d:u:$AGENT_USER:rwx,d:u:$DEVLOOP_USER:rwx" \
        "user:$AGENT_USER:r-x" "default:user:$AGENT_USER:rwx" "default:user:$DEVLOOP_USER:rwx"
}
acl_container "$STATE/worktrees"
# La directory condivisa e gli schemi: solo lettura, anche ciò che vi si creerà.
for dir in agent-shared agent-shared/schemas; do
    ensure_acl "$STATE/$dir" "u:$AGENT_USER:r-x,d:u:$AGENT_USER:r-x" \
        "user:$AGENT_USER:r-x" "default:user:$AGENT_USER:r-x"
done
acl_container "$STATE/agent-shared/turns"
acl_container "$STATE/agent-shared/tmp"
# La configurazione vuota di gh: devloop non la legge né la scrive.
ensure_acl "$STATE/agent-shared/gh-config" \
    "u:$AGENT_USER:rwx,d:u:$AGENT_USER:rwx,d:u:$DEVLOOP_USER:rwx" \
    "user:$AGENT_USER:rwx" "default:user:$AGENT_USER:rwx" "default:user:$DEVLOOP_USER:rwx"
# Le voci già presenti (journal, log, overlay, copie fissate, …): nessun accesso.
if [ -d "$STATE" ]; then
    for entry in "$STATE"/* "$STATE"/.[!.]*; do
        [ -e "$entry" ] || continue
        case $(basename "$entry") in worktrees | agent-shared) continue ;; esac
        [ -L "$entry" ] && continue  # current: la copia a cui punta ha la sua voce
        ensure_acl "$entry" "u:$AGENT_USER:---" "user:$AGENT_USER:---"
    done
fi

step "Turni in unità systemd temporanee (ADR 0011, #742)"
# L'helper di root che avvia ogni turno e il comando dei test in un'unità temporanea, con i
# limiti di memoria dei parametri; la slice di tutti i turni dell'host; la directory di root dei
# /tmp dei turni nello state_dir. devloop lo usa con [agent_user] turn_helper nell'overlay.
systemd_version=
if [ "$DRY_RUN" != 1 ]; then
    systemd_version=$(systemctl --version 2>/dev/null | awk 'NR == 1 { print $2 }')
    systemd_version=${systemd_version%%[!0-9]*}
fi
if [ "$DRY_RUN" = 1 ]; then
    say "  [dry-run] la versione di systemd ($SYSTEMD_MIN o successivo) si legge senza --dry-run"
elif [ -z "$systemd_version" ]; then
    todo "la versione di systemd non si legge: i turni nelle unità vogliono systemd $SYSTEMD_MIN o successivo (PrivatePIDs=)"
elif [ "$systemd_version" -lt "$SYSTEMD_MIN" ]; then
    todo "systemd $systemd_version: i turni nelle unità vogliono systemd $SYSTEMD_MIN o successivo (PrivatePIDs=); non impostare [agent_user] turn_helper su questo host"
else
    ok "systemd $systemd_version"
fi
helper_dir=$(dirname "$TURN_HELPER")
[ -d "$helper_dir" ] || run install -d -m 755 -o root -g root "$helper_dir"
put_template "$TURN_HELPER" 755 root turn-unit.sh || true
if put_template "$TURNS_SLICE_FILE" 644 root "$TURNS_SLICE"; then
    run systemctl daemon-reload
fi
owned "$STATE/$TURN_TMP_NAME" 700 root root

step "sudoers dell'utente degli agent ($AGENT_SUDOERS_FILE)"
SUDOERS=$(render "$OPS_DIR/host/sudoers-agent")
if [ "$DRY_RUN" != 1 ]; then
    candidate=$(mktemp)
    printf '%s\n' "$SUDOERS" >"$candidate"
    if ! visudo -cf "$candidate" >/dev/null; then
        rm -f "$candidate"
        die "visudo rifiuta il sudoers generato: niente installato"
    fi
    rm -f "$candidate"
fi
put_file "$AGENT_SUDOERS_FILE" 440 root "$SUDOERS" "$OPS_DIR/host/sudoers-agent" || true

step 'CLI degli agent (passi manuali, ops/README.md)'
for cli in "${AGENT_CLIS[@]}"; do
    if [ -x "$AGENT_HOME/.local/bin/$cli" ]; then
        ok "$AGENT_HOME/.local/bin/$cli presente"
    else
        todo "con --unseal, installare $cli come $AGENT_USER, con l'eseguibile in $AGENT_HOME/.local/bin/$cli, e fare il login; poi rieseguire senza --unseal"
    fi
done

step 'Overlay di devloop'
OVERLAY="$STATE/config.local.toml"
if [ -f "$OVERLAY" ] && python3 - "$OVERLAY" "$AGENT_USER" <<'EOF'
import sys, tomllib
data = tomllib.load(open(sys.argv[1], 'rb'))
sys.exit(0 if data.get('agent_user', {}).get('name') == sys.argv[2] else 1)
EOF
then
    ok "$OVERLAY imposta [agent_user] name = \"$AGENT_USER\""
else
    todo "impostare [agent_user] name = \"$AGENT_USER\" in $OVERLAY, poi riavviare devloop"
fi
if [ -f "$OVERLAY" ] && python3 -I -B - "$OVERLAY" "$TURN_HELPER" <<'EOF'
import sys, tomllib
data = tomllib.load(open(sys.argv[1], 'rb'))
sys.exit(0 if data.get('agent_user', {}).get('turn_helper') == sys.argv[2] else 1)
EOF
then
    ok "$OVERLAY imposta [agent_user] turn_helper = \"$TURN_HELPER\""
else
    todo "impostare [agent_user] turn_helper = \"$TURN_HELPER\" in $OVERLAY dopo ops/host/check-host.sh senza errori (ops/host/migrate.md, «I turni in unità systemd temporanee (#742)»), poi riavviare devloop"
fi

step 'Fatto'
if [ "$UNSEAL" = 1 ]; then
    say "Poi: CLI e login come $AGENT_USER, e di nuovo questo script senza --unseal prima di avviare devloop (ops/README.md)."
else
    say "Poi: CLI e login come $AGENT_USER (con --unseal), l'overlay, ops/host/check-host.sh, riavvio del servizio (ops/README.md)."
fi
