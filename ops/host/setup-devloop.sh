#!/usr/bin/env bash
# Prepara l'host per devloop: pacchetti, utente dedicato, directory dei lock per repository,
# clone (di un repository privato con il token del dispatcher, dopo overlay e chiavi: #718),
# state_dir, overlay d'esempio, key_dir 700, impostazioni di Claude Code senza
# aggiornamenti automatici, unità systemd, il comando devloop dell'host con il file del progetto
# (#588). Con SOURCE_REPO anche il clone della sorgente
# dell'installazione e l'avviatore dal suo tag. Con PROJECT (ADR 0006, R8) prepara uno dei
# progetti dell'host: l'unità template devloop@.service e la drop-in della sua istanza.
# Idempotente: si può rieseguire, fa solo ciò che manca. Non scrive segreti e non avvia il
# servizio. L'utente degli agent e le sue CLI li prepara setup-agent-user.sh (#415); i login
# delle CLI, le chiavi delle app e il pin restano passi manuali (ops/README.md).
# Il comando devloop dell'host e le unità della manutenzione, comuni ai progetti dell'host, non si
# sostituiscono con una versione più vecchia di quella installata, salvo con --replace-newer
# (#916, put_shared_template di ops/lib.sh).

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

usage() {
    say "Uso: sudo bash $0 [--params FILE] [--replace-newer] [--dry-run] [--yes]"
    say
    say '  --replace-newer sostituisce il comando devloop e le unità della manutenzione,'
    say "                  comuni ai progetti dell'host, anche se quelli installati sono più"
    say '                  recenti di questo checkout o non hanno una versione leggibile (#916)'
    say "$OPS_COMMON_HELP"
}

while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --replace-newer) OPS_REPLACE_NEWER=1; shift ;;
        *) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
    esac
done

# Gli utenti dei ruoli, che si condividono fra i progetti di un insieme di app (#643), qui non si
# toccano: un overlay che non dichiara ancora l'app del ruolo è un avviso, non un arresto.
OPS_DEFER_ROLE_USERS=1
ops_load_params
ops_check_platform
require_root

PACKAGES='python3 git gh openssl acl nodejs npm ca-certificates curl sudo'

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
if user_exists "$DEVLOOP_USER"; then
    ok "l'utente $DEVLOOP_USER esiste"
else
    run useradd --create-home --home-dir "$DEVLOOP_HOME" --shell /bin/bash "$DEVLOOP_USER"
fi

step "Lock per repository: $REPO_LOCK_DIR, gruppo $REPO_LOCK_GROUP (ADR 0006, R8)"
# Una directory comune a tutti gli utenti devloop dell'host, e a nessun altro: il dispatcher vi
# prende il lock del suo repository, così due servizi sullo stesso repository non partono insieme.
if getent group "$REPO_LOCK_GROUP" >/dev/null; then
    ok "il gruppo $REPO_LOCK_GROUP esiste"
else
    run groupadd --system "$REPO_LOCK_GROUP"
fi
if id -nG "$DEVLOOP_USER" 2>/dev/null | tr ' ' '\n' | grep -qxF "$REPO_LOCK_GROUP"; then
    ok "$DEVLOOP_USER è nel gruppo $REPO_LOCK_GROUP"
else
    # Vale dal prossimo avvio del servizio.
    run usermod -aG "$REPO_LOCK_GROUP" "$DEVLOOP_USER"
fi
if [ -d "$REPO_LOCK_DIR" ] && [ "$(stat -c '%U %G' "$REPO_LOCK_DIR")" != "root $REPO_LOCK_GROUP" ] \
    && [ -n "$(find "$REPO_LOCK_DIR" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]; then
    # systemd-tmpfiles ne cambierebbe modo e proprietario: non si tocca una directory d'altri.
    die "$REPO_LOCK_DIR esiste già, non è vuota e non è di root:$REPO_LOCK_GROUP: scegliere un altro REPO_LOCK_DIR"
fi
if put_template "$TMPFILES_FILE" 644 root tmpfiles-devloop-repos.conf \
    || [ ! -d "$REPO_LOCK_DIR" ]; then
    run systemd-tmpfiles --create "$TMPFILES_FILE"
    [ "$DRY_RUN" = 1 ] || [ -d "$REPO_LOCK_DIR" ] \
        || die "systemd-tmpfiles non ha creato $REPO_LOCK_DIR: crearne a mano le directory superiori"
else
    ok "$REPO_LOCK_DIR esiste"
fi

step "Clone di $REPO"
# Un repository privato (#718) non si clona senza credenziali: lo clona `devloop clone` con il
# token del dispatcher, più avanti (token_clone), quando overlay e chiave ci sono. Vuole la
# sorgente a parte, da cui viene devloop, e uno state_dir fuori dal clone, che non esiste ancora.
PRIVATE_CLONE=0
PRIVATE_DOC="ops/README.md, «Un repository privato»"
if [ -d "$DEVLOOP_CLONE/.git" ]; then
    ok "$DEVLOOP_CLONE è già un clone (non lo aggiorna: devloop fissa le copie da origin)"
elif [ "$DRY_RUN" = 1 ]; then
    as_user "$DEVLOOP_USER" git clone "https://github.com/$REPO.git" "$DEVLOOP_CLONE"
    say "  se GitHub non dà $REPO senza credenziali (un repository privato), il clone lo fa invece devloop clone, con il token del dispatcher, dopo overlay e chiavi ($PRIVATE_DOC)"
elif repo_public "$REPO"; then
    as_user "$DEVLOOP_USER" git clone "https://github.com/$REPO.git" "$DEVLOOP_CLONE"
else
    [ -n "$SOURCE_REPO" ] \
        || die "GitHub non dà $REPO senza credenziali (privato, o GitHub non si raggiunge): un repository privato vuole la sorgente a parte, SOURCE_REPO ($PRIVATE_DOC)"
    [[ $STATE_DIR == /* ]] \
        || die "GitHub non dà $REPO senza credenziali (privato, o GitHub non si raggiunge): un repository privato vuole uno STATE_DIR assoluto, fuori dal clone ($PRIVATE_DOC)"
    PRIVATE_CLONE=1
    say "  GitHub non dà $REPO senza credenziali: è privato (o GitHub non si raggiunge). Il clone lo fa devloop clone con il token del dispatcher, dopo le chiavi (sotto)"
fi

if [ -n "$SOURCE_REPO" ]; then
    step "Sorgente dell'installazione: $SOURCE_REPO, avviatore dal tag $SOURCE_REF"
    if [ -d "$SOURCE_CLONE/.git" ]; then
        ok "$SOURCE_CLONE è già un clone (devloop pin lo aggiorna da origin)"
    else
        as_user "$DEVLOOP_USER" git clone "https://github.com/$SOURCE_REPO.git" "$SOURCE_CLONE"
    fi
    # L'avviatore sta fuori dalla copia fissata e dal repository gestito (ADR 0006, sezione 3.5):
    # di root, non scrivibile dall'utente devloop né dagli agent.
    ensure_dir "$LAUNCHER_DIR" 755 root
    if [ "$DRY_RUN" = 1 ]; then
        say "  [dry-run] installerebbe $LAUNCHER (mode 755, proprietario root): scripts/devloop-pinned del tag $SOURCE_REF di origin, in $SOURCE_CLONE"
    else
        # Il tag come è su origin, anche se il clone ne aveva uno locale con lo stesso nome.
        as_user "$DEVLOOP_USER" git -C "$SOURCE_CLONE" fetch --quiet --no-tags origin \
            "+refs/tags/$SOURCE_REF:refs/tags/$SOURCE_REF"
        if [ "$(id -un)" = "$DEVLOOP_USER" ]; then
            launcher=$(git -C "$SOURCE_CLONE" show "refs/tags/$SOURCE_REF:scripts/devloop-pinned") \
                || die "scripts/devloop-pinned non è nel tag $SOURCE_REF di $SOURCE_REPO"
            launcher_rev=$(git -C "$SOURCE_CLONE" rev-parse --verify "refs/tags/$SOURCE_REF^{commit}") \
                || launcher_rev=-
        else
            launcher=$(sudo -u "$DEVLOOP_USER" -H -- git -C "$SOURCE_CLONE" show \
                "refs/tags/$SOURCE_REF:scripts/devloop-pinned") \
                || die "scripts/devloop-pinned non è nel tag $SOURCE_REF di $SOURCE_REPO"
            launcher_rev=$(sudo -u "$DEVLOOP_USER" -H -- git -C "$SOURCE_CLONE" rev-parse \
                --verify "refs/tags/$SOURCE_REF^{commit}") || launcher_rev=-
        fi
        # Nel registro dell'installazione (#740), il commit del tag della sorgente.
        put_file "$LAUNCHER" 755 root "$launcher" "$SOURCE_REPO:scripts/devloop-pinned" \
            "$launcher_rev" || true
    fi
fi

step 'state_dir, log e overlay'
STATE=$STATE_PATH
# Lo state_dir è 750 e l'overlay 600 (#573): nessun altro utente dell'host li legge. I ruoli che
# li usano li raggiungono con le loro ACL: l'utente degli agent (setup-agent-user.sh), il
# supervisore (setup-supervisor.sh) e il coordinatore (setup-coordinator.sh).
if [ -d "$STATE" ]; then
    ok "$STATE esiste"
elif [[ $STATE_DIR == /* ]]; then
    # Fuori dal clone: le directory intermedie restano di root, lo state_dir è di devloop.
    ensure_dir "$STATE" 750 "$DEVLOOP_USER"
else
    # mkdir -p come utente devloop: anche le directory intermedie sono sue; -m vale per l'ultima.
    as_user "$DEVLOOP_USER" mkdir -p -m 750 "$STATE"
fi
if [ -f "$STATE/run.log" ]; then
    ok "$STATE/run.log esiste"
else
    # Lo crea l'utente devloop: systemd lo aprirebbe in append come root.
    as_user "$DEVLOOP_USER" touch "$STATE/run.log"
fi
if [ -f "$STATE/config.local.toml" ]; then
    ok "$STATE/config.local.toml esiste: è dell'operatore, non lo tocca"
else
    put_file "$STATE/config.local.toml" 600 "$DEVLOOP_USER" "$(<"$OPS_DIR/host/config.local.toml.example")" \
        "$OPS_DIR/host/config.local.toml.example" || true
fi
# Con l'avviatore che riceve lo state_dir (LAUNCHER_ARGS), devloop si ferma se l'overlay ne
# nomina un altro; con la sorgente a parte, l'overlay dice dove è il suo clone. Sempre, l'overlay
# nomina la directory dei lock per repository (ADR 0006, R8) e il repository gestito, che
# devloop/config.toml non ha più (ADR 0006, R6).
overlay_lines=("repo = \"$REPO\"" "repo_lock_dir = \"$REPO_LOCK_DIR\"")
if [ -n "$LAUNCHER_ARGS" ]; then
    overlay_lines+=("state_dir = \"$STATE_PATH\"" ${SOURCE_REPO:+"source = \"$SOURCE_CLONE\""})
fi
for line in "${overlay_lines[@]}"; do
    if [ -f "$STATE/config.local.toml" ] && grep -qxF "$line" "$STATE/config.local.toml"; then
        ok "l'overlay ha $line"
    else
        todo "scrivere $line in $STATE/config.local.toml"
    fi
done
# La mappa delle sostituzioni dei testi pubblicati (#583): i parametri risolti, nessuna chiave
# letta. devloop la legge all'avvio e nomina i parametri ($STATE_DIR, $AGENT_HOME, ...) al posto
# dei percorsi dell'host in ciò che pubblica; si riscrive a ogni esecuzione, come i parametri.
put_file "$STATE/$OPS_REDACT_FILE" 600 "$DEVLOOP_USER" "$(ops_redactions)" "$OPS_DIR/lib.sh" || true

step 'Directory private (700)'
ensure_dir "$DEVLOOP_KEY_DIR" 700 "$DEVLOOP_USER"
ensure_dir "$DEVLOOP_HOME/.claude" 700 "$DEVLOOP_USER"
ensure_dir "$DEVLOOP_HOME/.codex" 700 "$DEVLOOP_USER"
ensure_dir "$DEVLOOP_HOME/.local" 755 "$DEVLOOP_USER"
ensure_dir "$DEVLOOP_HOME/.local/bin" 755 "$DEVLOOP_USER"

step 'Claude Code senza aggiornamenti automatici'
SETTINGS="$DEVLOOP_HOME/.claude/settings.json"
if [ -f "$SETTINGS" ]; then
    if python3 - "$SETTINGS" <<'EOF'
import json, sys
data = json.load(open(sys.argv[1]))
sys.exit(0 if data.get('autoUpdates') is False
         and str(data.get('env', {}).get('DISABLE_AUTOUPDATER')) == '1' else 1)
EOF
    then
        ok "$SETTINGS spegne gli aggiornamenti automatici"
    else
        warn "$SETTINGS esiste ma non ha autoUpdates: false e env.DISABLE_AUTOUPDATER=\"1\": aggiungerli a mano"
    fi
else
    put_file "$SETTINGS" 600 "$DEVLOOP_USER" '{
  "autoUpdates": false,
  "env": {
    "DISABLE_AUTOUPDATER": "1"
  }
}' || true
fi

step 'CLI degli agent'
say "  le CLI e i loro login sono dell'utente $AGENT_USER (#415): setup-agent-user.sh"

step "Servizio $SERVICE_NAME"
# Con PROJECT (ADR 0006, R8) l'unità template, comune ai progetti, e la drop-in del progetto.
unit_changed=0
put_template "$UNIT_FILE" 644 root "$UNIT_TEMPLATE" && unit_changed=1
if [ -n "$DROPIN_FILE" ]; then
    ensure_dir "$(dirname "$DROPIN_FILE")" 755 root
    put_template "$DROPIN_FILE" 644 root devloop-project.conf && unit_changed=1
fi
# L'OnFailure= del servizio (#593): l'avviso all'operatore di un servizio caduto, con il comando
# devloop dell'host e [notify] dell'overlay. Template comune ai progetti dell'host.
put_template "$FAILED_UNIT_FILE" 644 root devloop-failed@.service && unit_changed=1
# L'avviso della scadenza della manutenzione dell'host (#705): il timer e la sua unità, template
# comuni ai progetti dell'host; l'istanza del progetto si abilita con il comando devloop, sotto.
# Una versione installata più recente di quella di questo checkout resta (#916).
put_shared_template "$MAINTENANCE_UNIT_FILE" 644 root devloop-maintenance@.service && unit_changed=1
put_shared_template "$MAINTENANCE_TIMER_FILE" 644 root devloop-maintenance@.timer && unit_changed=1
if [ "$unit_changed" = 1 ]; then
    run systemctl daemon-reload
fi
say "  il servizio non viene avviato né abilitato: lo fa l'operatore (ops/README.md)"

step "Comando devloop: $DEVLOOP_COMMAND, progetto $OPS_INSTANCE (#588)"
# L'involucro del launcher, comune ai progetti dell'host, e il file di questo progetto nella
# directory di root da cui l'involucro li elenca: con lo stesso utente, clone, PATH e avviatore
# dell'unità. Una directory che esiste già non si tocca: l'involucro e check-host.sh rifiutano
# una directory che non è di root o che altri possono scrivere.
if [ -d "$DEVLOOP_PROJECTS_DIR" ]; then
    ok "$DEVLOOP_PROJECTS_DIR esiste"
else
    run install -d -m 755 -o root -g root "$DEVLOOP_PROJECTS_DIR"
fi
put_template "$DEVLOOP_PROJECT_FILE" 644 root devloop-command-project || true
# Comune ai progetti dell'host: una versione installata più recente di questa resta (#916).
put_shared_template "$DEVLOOP_COMMAND" 755 root devloop-command || true
# Il timer dell'avviso della scadenza della manutenzione (#705), che esegue il comando devloop:
# abilitato, sopravvive a un riavvio; senza una manutenzione scaduta non fa nulla. Già abilitato
# (il link di systemctl enable in timers.target.wants/), non si tocca.
if [ -L "$SYSTEMD_DIR/timers.target.wants/$MAINTENANCE_UNIT.timer" ]; then
    ok "$MAINTENANCE_UNIT.timer è abilitato"
else
    run systemctl enable --now "$MAINTENANCE_UNIT.timer"
fi
say "  per togliere il progetto dal comando devloop: rimuovere $DEVLOOP_PROJECT_FILE e disabilitare $MAINTENANCE_UNIT.timer"

step 'Chiavi delle GitHub App'
# La chiave dell'implementer, con il default di DEVLOOP_KEYS, solo se l'overlay dichiara
# [apps.implementer] (#569).
ops_devloop_keys "$STATE_PATH/config.local.toml"
for role in $DEVLOOP_KEYS_REQUIRED; do
    if compgen -G "$DEVLOOP_KEY_DIR/$APP_PREFIX$role.*.private-key.pem" >/dev/null 2>&1; then
        ok "chiave di $APP_PREFIX$role presente"
    else
        todo "copiare la chiave di $APP_PREFIX$role in $DEVLOOP_KEY_DIR (mode 600, proprietario $DEVLOOP_USER)"
    fi
done
for role in $DEVLOOP_KEYS_OPTIONAL; do
    if compgen -G "$DEVLOOP_KEY_DIR/$APP_PREFIX$role.*.private-key.pem" >/dev/null 2>&1; then
        ok "chiave di $APP_PREFIX$role presente"
    else
        say "  la chiave di $APP_PREFIX$role serve solo con [apps.$role] nell'overlay: per ora non manca"
    fi
done

if [ "$PRIVATE_CLONE" = 1 ]; then
    step "Clone di $REPO, privato, con il token del dispatcher (#716, #718)"
    token_clone "$STATE/config.local.toml"
fi

step 'Fatto'
if [ -n "$SOURCE_REPO" ]; then
    say "Poi: chiavi, setup-agent-user.sh e login delle CLI, primo pin del tag $SOURCE_REF, ops/host/check-host.sh, avvio del servizio (ops/README.md)."
else
    say "Poi: chiavi, setup-agent-user.sh e login delle CLI, primo pin, ops/host/check-host.sh, avvio del servizio (ops/README.md)."
fi
