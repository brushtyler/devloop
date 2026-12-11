#!/usr/bin/env bash
# Prepara l'host per il supervisore di devloop: utente, ACL di solo attraversamento sulla home
# di devloop (per leggere i log) e di sola lettura sull'overlay e sul file di progetto dello
# state_dir (#543) e sul flusso degli eventi del progetto (#683), che la sveglia legge come utente
# del supervisore, la casella fra i ruoli (#543, senza to-coordinator/ dal #994) con l'utente lettore di
# to-operator/ dell'overlay, se c'è (#955), sudoers minimale, la copia
# di root del risveglio role-wait.sh e dello script delle caselle mailbox.sh (#707), il watchdog
# dei ruoli (#602), il timer della pulizia di done/ delle caselle (#707), clone (per un repository privato, con un token della sua app limitato a
# contents=read, e aggiornato se c'è già, #717),
# key_dir 700, impostazioni di Claude Code senza aggiornamenti automatici, le istruzioni
# persistenti del ruolo per Claude Code e Codex con l'hook di Claude Code dopo una compattazione
# (#949); con SOURCE_REPO anche un
# clone della sorgente al tag SOURCE_REF, da cui lanciare scripts/supervisor-token.py (#571).
# Idempotente: si può rieseguire, fa solo ciò che manca. Non scrive segreti. Claude Code, il suo
# login e la chiave dell'app restano passi manuali (ops/README.md); nessun token personale di gh:
# il supervisore legge GitHub con la sua app (#643). L'utente è dell'insieme di app (#643): con
# più progetti dello stesso insieme si esegue per ciascun progetto, con i suoi parametri.
# Va eseguito dopo setup-devloop.sh.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

usage() {
    say "Uso: sudo bash $0 [--params FILE] [--dry-run] [--yes]"
    say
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

PACKAGES='python3 git gh openssl acl nodejs npm sudo'

step 'Pacchetti di sistema'
missing=()
for pkg in $PACKAGES; do
    if dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q 'install ok installed'; then
        ok "$pkg installato"
    else
        missing+=("$pkg")
    fi
done
if [ ${#missing[@]} -gt 0 ]; then
    run apt-get update
    run apt-get install -y --no-install-recommends "${missing[@]}"
fi

step "Utente $DEVLOOP_USER"
if user_exists "$DEVLOOP_USER" && [ -d "$DEVLOOP_HOME" ]; then
    ok "l'utente $DEVLOOP_USER e $DEVLOOP_HOME esistono"
elif [ "$DRY_RUN" = 1 ]; then
    warn "l'utente $DEVLOOP_USER o $DEVLOOP_HOME non esiste ancora: eseguire prima setup-devloop.sh"
else
    die "l'utente $DEVLOOP_USER o $DEVLOOP_HOME non esiste: eseguire prima setup-devloop.sh"
fi

step "Utente $SUPERVISOR_USER"
if user_exists "$SUPERVISOR_USER"; then
    ok "l'utente $SUPERVISOR_USER esiste"
else
    run useradd --create-home --home-dir "$SUPERVISOR_HOME" --shell /bin/bash "$SUPERVISOR_USER"
fi

step "Accesso ai log: ACL u:$SUPERVISOR_USER:--x su $DEVLOOP_HOME"
# Solo attraversamento: il supervisore raggiunge i log per percorso, senza poter elencare la
# home di devloop. ~/.ghapps, ~/.claude e ~/.codex di devloop restano 700.
acl_entry=''
if [ -d "$DEVLOOP_HOME" ]; then
    acl_entry=$(getfacl -p --omit-header "$DEVLOOP_HOME" 2>/dev/null | grep "^user:$SUPERVISOR_USER:" || true)
fi
if [ "$acl_entry" = "user:$SUPERVISOR_USER:--x" ]; then
    ok "ACL presente: $acl_entry"
else
    [ -z "$acl_entry" ] || warn "ACL attuale $acl_entry: la riduco a --x"
    run setfacl -m "u:$SUPERVISOR_USER:--x" "$DEVLOOP_HOME"
fi
for private in .ghapps .claude .codex; do
    dir="$DEVLOOP_HOME/$private"
    if [ -d "$dir" ] && [ "$(stat -c '%a' "$dir")" != 700 ]; then
        warn "$dir non è 700: rieseguire setup-devloop.sh"
    fi
done

# L'overlay e il file di progetto dello state_dir (#543): scripts/supervisor-token.py legge repo e
# [apps.supervisor] dall'overlay, e il supervisore legge la configurazione del progetto. Sono
# dell'operatore, 600: il supervisore li legge con un'ACL di sola lettura, che si aggiunge se
# manca. Un file sostituito (install, cp, rsync) perde l'ACL: si riesegue questo script.
# Lo state_dir è 750 (#573): il supervisore lo attraversa, senza elencarlo, per raggiungere
# run.log e i due file.
step "Accesso allo state_dir: ACL u:$SUPERVISOR_USER:--x su $STATE_PATH"
ensure_traverse_acl "$SUPERVISOR_USER" "$STATE_PATH"
for file in "$STATE_PATH/config.local.toml" "$STATE_PATH/project.toml"; do
    step "Lettura di $(basename "$file"): ACL u:$SUPERVISOR_USER:r-- su $file"
    ensure_read_acl "$SUPERVISOR_USER" "$file"
done
# Il flusso degli eventi del progetto (#683), che la sveglia del supervisore legge come sé
# stessa al posto di devloop watch: sola lettura sulla directory e sui segmenti, anche futuri.
step "Lettura del flusso degli eventi: ACL u:$SUPERVISOR_USER:r-x e d:u:$SUPERVISOR_USER:r-- su $STATE_PATH/$EVENTS_DIR (#683)"
ensure_events_acl "$SUPERVISOR_USER"

step "Casella fra supervisore e coordinatore: $COORDINATION_DIR, gruppo $COORDINATION_GROUP (#543)"
ensure_coordination "$SUPERVISOR_USER"

# L'utente lettore di to-operator/ (#955, ADR 0013, punto 8): con [mailbox] operator_reader
# nell'overlay, il suo nome nella casella e le sue ACL; senza, nulla.
step "Utente lettore di to-operator/ ([mailbox] operator_reader dell'overlay, #955)"
ensure_operator_reader

step "sudoers del supervisore ($SUDOERS_FILE)"
SUDOERS=$(render "$OPS_DIR/host/sudoers-supervisor")
if [ "$DRY_RUN" != 1 ]; then
    candidate=$(mktemp)
    printf '%s\n' "$SUDOERS" >"$candidate"
    if ! visudo -cf "$candidate" >/dev/null; then
        rm -f "$candidate"
        die "visudo rifiuta il sudoers generato: niente installato"
    fi
    rm -f "$candidate"
fi
put_file "$SUDOERS_FILE" 440 root "$SUDOERS" "$OPS_DIR/host/sudoers-supervisor" || true

# Il risveglio del supervisore (#602): una copia di root di role-wait.sh, con i file che legge e i
# parametri, fuori dal clone e dalle home, da cui il supervisore lo esegue come suo utente. Con
# lui lo script delle caselle, mailbox.sh (#707).
step "Copia di root di role-wait.sh e mailbox.sh ($SUPERVISOR_OPS_DIR)"
# shellcheck disable=SC2086  # nomi di file senza spazi
ops_root_copy "$SUPERVISOR_OPS_DIR" $OPS_SUPERVISOR_FILES

# Il watchdog dei ruoli (#602): le unità template, una volta per host, e l'istanza del progetto
# quando il progetto ha ruoli da sorvegliare (role_monitors_wanted): il supervisore acceso, anche
# da solo (#751), o un'istanza già installata, che si aggiorna.
step "Watchdog dei ruoli ($WATCHDOG_UNIT, #602)"
MONITORS=0
role_monitors_wanted "$STATE_PATH/config.local.toml" && MONITORS=1
ensure_role_watchdog "$MONITORS"

# La pulizia di done/ delle caselle (#707): il timer del progetto, dalla copia del supervisore (il
# coordinatore, che la installava dalla sua, è ritirato: ADR 0013, passo 5, #966).
step "Pulizia di done/ delle caselle ($MAILBOX_UNIT, #707)"
ensure_mailbox_prune "$SUPERVISOR_OPS_DIR"

# Il repository gestito di un progetto con la sorgente a parte non contiene devloop, quindi
# nemmeno scripts/supervisor-token.py (#571): il supervisore lo lancia da un clone della
# sorgente, al tag SOURCE_REF del progetto. Prima del clone del repository gestito, che per un
# repository privato si fa con quello script (#717).
TOKEN_CLONE=$SUPERVISOR_CLONE
if [ -n "$SOURCE_REPO" ]; then
    step "Clone di $SOURCE_REPO al tag $SOURCE_REF per $SUPERVISOR_USER (i token della sua app)"
    ensure_source_clone "$SUPERVISOR_USER" "$SUPERVISOR_SOURCE_CLONE"
    TOKEN_CLONE=$SUPERVISOR_SOURCE_CLONE
fi

# Un clone per progetto (ADR 0006, R8); per un repository privato con l'app del supervisore,
# limitata a contents=read (#717).
step "Clone di $REPO per $SUPERVISOR_USER"
ensure_role_clone supervisor "$SUPERVISOR_USER" "$SUPERVISOR_CLONE" "$SUPERVISOR_KEY_DIR" \
    "$TOKEN_CLONE" SUPERVISOR_CLONE

step 'Directory private (700)'
ensure_dir "$SUPERVISOR_KEY_DIR" 700 "$SUPERVISOR_USER"
ensure_dir "$SUPERVISOR_HOME/.local" 755 "$SUPERVISOR_USER"
ensure_dir "$SUPERVISOR_HOME/.local/bin" 755 "$SUPERVISOR_USER"

step 'Claude Code senza aggiornamenti automatici, con la fiducia nel clone (#925)'
ensure_claude_no_autoupdate "$SUPERVISOR_USER" "$SUPERVISOR_HOME"
# La fiducia nella sola directory di lavoro della sessione, il clone, una volta qui: una sessione
# riaperta all'avvio dell'host non si ferma sulla domanda di fiducia della cartella (#925).
ensure_claude_folder_trust "$SUPERVISOR_USER" "$SUPERVISOR_HOME" "$SUPERVISOR_CLONE"
if [ -x "$SUPERVISOR_HOME/.local/bin/claude" ]; then
    ok "$SUPERVISOR_HOME/.local/bin/claude presente"
else
    todo "installare Claude Code come $SUPERVISOR_USER in $SUPERVISOR_HOME/.local/bin/claude e fare il login"
fi

# Le istruzioni persistenti del ruolo (#949): la copia stabile del runbook e il blocco del ruolo e
# del progetto nei file di istruzioni che Claude Code e Codex ricaricano sempre, più l'hook di
# Claude Code che li rimette nel contesto dopo una compattazione.
step 'Istruzioni persistenti del supervisore e hook dopo la compattazione (#949)'
ensure_role_instructions supervisor "$SUPERVISOR_USER" "$SUPERVISOR_HOME" "$SUPERVISOR_CLONE" \
    "$SUPERVISOR_OPS_DIR"

# La copia installata dei runbook dei ruoli è fra le directory di lavoro della sessione con Claude
# Code (--add-dir di start-role.sh, #1001): la fiducia nella sola copia, una volta qui, come per
# il clone (#925), così una sessione riaperta non si ferma sulla domanda di fiducia della directory
# aggiunta (#1013). La copia resta di root e non scrivibile dal ruolo; nessun'altra directory. Il
# setup non scrive permissions.defaultMode: è il modo di approvazione dell'operatore (ADR 0002), e
# check-host.sh lo segnala soltanto.
step 'Fiducia di Claude Code nella copia dei runbook dei ruoli (#1013)'
ensure_claude_folder_trust "$SUPERVISOR_USER" "$SUPERVISOR_HOME" "$SUPERVISOR_OPS_DIR/roles"

# Il supervisore legge e scrive GitHub con i token della sua app (#643, scelta S2): nessun token
# personale di gh. Con un insieme di app condiviso, la key_dir è dell'utente dell'insieme, una per
# tutti i progetti dell'insieme.
step 'Chiavi (passi manuali)'
for role in $SUPERVISOR_KEYS; do
    if compgen -G "$SUPERVISOR_KEY_DIR/$APP_PREFIX$role.*.private-key.pem" >/dev/null 2>&1; then
        ok "chiave di $APP_PREFIX$role presente"
    else
        todo "copiare la chiave di $APP_PREFIX$role in $SUPERVISOR_KEY_DIR (mode 600, proprietario $SUPERVISOR_USER)"
    fi
done
# key_dir di [apps] nell'overlay è quella di devloop: il supervisore indica la propria (#571).
say "  i token della sua app si coniano come $SUPERVISOR_USER, dal clone $TOKEN_CLONE, con la sua key_dir e lo state_dir del progetto:"
say "  DEVLOOP_APP_KEY_DIR=$SUPERVISOR_KEY_DIR python3 scripts/supervisor-token.py --state-dir $STATE_PATH -- <comando>"
say "  anche le letture, con i soli permessi di lettura (per esempio --perm issues=read --perm pull_requests=read): nessun token personale di gh (#643)"

step 'Fatto'
say "Poi: ops/host/check-host.sh per verificare utenti, permessi, ACL, sudoers e servizio."
say "Il supervisore aspetta i suoi eventi con il risveglio dei ruoli (#602):"
say "  bash $SUPERVISOR_OPS_DIR/host/role-wait.sh --role supervisor"
say "e scrive e legge le caselle con (#707):"
say "  bash $SUPERVISOR_OPS_DIR/host/mailbox.sh send --to operator"
