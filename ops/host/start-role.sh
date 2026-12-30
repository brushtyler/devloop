#!/usr/bin/env bash
# Avvia la sessione di un ruolo di devloop (ADR 0002, precisazione del 2026-11-22; #531): il
# supervisore o l'agent dell'host, ciascuno in una sessione tmux, con l'utente del ruolo, la CLI e
# il modello del ruolo, e il suo runbook (docs/devloop/roles/<ruolo>.md di questo checkout) come
# istruzioni iniziali; per il supervisore, prima del runbook, i valori dell'installazione per la
# casella fra i ruoli e il comando di risveglio (role-wait.sh, #602). Il coordinatore è ritirato
# (ADR 0013, passo 5, #966, #992): non si avvia più, e il primo messaggio del supervisore non lo
# nomina.
#
# - supervisor: CLI (kind) e modello dalla tabella [roles.supervisor] della configurazione di
#   devloop: devloop/config.toml di questo checkout con sopra l'overlay
#   <state_dir>/config.local.toml, come devloop li compone. Senza la tabella si ferma.
# - host: CLI e modello li sceglie l'operatore al lancio (--cli, --model); la sessione gira con
#   l'utente dell'operatore che lancia lo script con sudo, quello che ha sudo sull'host.
#
# Il supervisore parte dal suo clone del repository gestito, SUPERVISOR_CLONE (#621, #643);
# senza, lo script si ferma. Serve un solo progetto (ADR 0002, precisazione del 2026-11-24; #629), con un utente per
# insieme di app (#643): la sessione si chiama devloop-<ruolo>-<progetto> con PROJECT,
# devloop-<ruolo> senza, e il primo messaggio dice che il ruolo serve solo quel progetto.
#
# Non legge segreti: legge i parametri, la configurazione e il runbook, e avvia tmux. Scrive un
# solo file: il primo messaggio della sessione, nella home dell'utente del ruolo, suo e con modo
# 600 (mktemp), che la sessione legge e rimuove prima di avviare la CLI (#621). Il primo messaggio
# non passa dalla riga di comando di tmux, che rifiuta un comando oltre circa 16 KB; resta il
# limite del kernel per un argomento (128 KiB), che lo script controlla prima di avviare. Va lanciato
# dall'operatore, da un suo checkout aggiornato del branch principale.
#
# Il supervisore con Claude Code parte con CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1
# nell'ambiente (#746): Claude Code non ferma il suo risveglio quando la memoria scarseggia. Il
# supervisore con Claude Code ha fra le directory di lavoro la sola copia installata dei runbook
# dei ruoli (--add-dir <copia di root>/roles, #1001): la rilettura del runbook dopo una
# compattazione non si ferma sulla domanda delle letture fuori dalle directory di lavoro.
#
# Dopo l'avvio del supervisore aspetta che il ruolo sia partito davvero (#745): il
# primo battito in COORDINATION_DIR/heartbeat/<ruolo>, o il suo stato di riposo in
# COORDINATION_DIR/rest/<ruolo>, scritto da role-wait.sh dopo l'avvio, al più --startup-timeout
# secondi (300 per default). Una CLI ferma, per esempio sulla domanda di fiducia della cartella di
# Claude Code, non li scrive: allora non dice «Sessione avviata», ma esce con un errore, le ultime
# righe del pannello (tmux capture-pane) e il comando per entrare nella sessione, che resta aperta.
# Per host dichiara solo la creazione della sessione: l'agent dell'host non scrive battiti, e il
# suo avvio non si verifica.
#
# Prima di avviare il supervisore (#1169) verifica l'accesso effettivo della sessione nuova alla
# sua casella e al battito, nel contesto in cui nascerà: il server tmux già attivo dell'utente del
# ruolo, se c'è (con tmux run-shell), o il server nuovo. Con un accesso negato si ferma subito,
# senza avviare la sessione: se il processo del server non ha il gruppo della casella fra i ruoli,
# che l'utente ha ricevuto dopo l'avvio del server, con la differenza fra i gruppi configurati e
# quelli del processo; in ogni caso con il rimedio di ops/host/migrate.md.
#
# Con --check (#753) non avvia nulla: verifica che la CLI del ruolo (quella di [roles.<ruolo>], o
# quella di --cli) sia pronta per l'utente del ruolo, con ops_cli_readiness di ops/lib.sh
# (installata, login, fiducia nella directory di lavoro, modo di approvazione ammesso), e stampa
# il passo che manca; esce con 0 se è pronta, con 1 se no. Lo usa `devloop role` dell'host prima
# di cambiare qualcosa.

OPS_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
ROOT_DIR=$(cd "$OPS_DIR/.." && pwd)
# shellcheck source=../lib.sh
. "$OPS_DIR/lib.sh"

# Le CLI che un ruolo può usare: i kind degli agent di devloop (AGENT_KINDS di devloop/config.py).
ROLE_CLIS='claude codex agy'

usage() {
    say "Uso: sudo bash $0 [opzioni] supervisor"
    say "     sudo bash $0 [opzioni] host --cli claude|codex|agy --model MODELLO [--effort EFFORT]"
    say "     sudo bash $0 [opzioni] --check [--cli CLI] [--model MODELLO] [--effort EFFORT] [--provider FORNITORE] [--profile PROFILO] supervisor|host"
    say
    say 'Avvia la sessione tmux del ruolo, con il suo utente, la sua CLI, il suo modello e il suo'
    say 'effort (se configurato), e il runbook docs/devloop/roles/<ruolo>.md come istruzioni iniziali.'
    say
    say '  --cli CLI        per host: claude, codex o agy; con --check, la CLI da verificare'
    say "  --check          non avvia nulla: verifica compatibilità del profilo e prerequisiti"
    say "                   della CLI per l'utente del ruolo (installata, login, fiducia,"
    say '                   approvazione), senza usarla'
    say "  --check-helpers  solo per supervisor: come --check, verificando anche presenza e"
    say "                   accesso dell'utente del ruolo agli helper e ai percorsi operativi (#1098)"
    say '  --model MODELLO  per host o con --check: il modello della CLI'
    say '  --effort EFFORT  per host o con --check: il livello di effort della CLI (#1117)'
    say '  --provider FORNITORE'
    say '                   solo con --check per supervisor: il fornitore del profilo (#1117)'
    say '  --profile PROFILO'
    say '                   solo con --check per supervisor: il profilo predisposto in'
    say '                   [roles.supervisor.profiles.<PROFILO>] da verificare (#1118)'
    say '  --startup-timeout SECONDI'
    say '                   solo per supervisor: quanto aspettare il primo battito'
    say '                   del ruolo dopo l'"'"'avvio (default: 300)'
    say '  --verify-delivery'
    say '                   solo per supervisor: verifica sessione aperta, attesa viva'
    say '                   e consegna riuscita di una sveglia dopo il primo turno (#1101)'
    say
    say "$OPS_COMMON_HELP"
}

ROLE=''
CLI=''
MODEL=''
EFFORT=''
PROVIDER=''
PROFILE=''
STARTUP_TIMEOUT=''
TIMEOUT_GIVEN=0
VERIFY_DELIVERY=0
CHECK=0
CHECK_HELPERS=0
while [ $# -gt 0 ]; do
    case $1 in
        -h | --help) usage; exit 0 ;;
        --check) CHECK=1; shift ;;
        --check-helpers) CHECK=1; CHECK_HELPERS=1; shift ;;
        --verify-delivery) VERIFY_DELIVERY=1; shift ;;
        --startup-timeout)
            [ $# -ge 2 ] || die '--startup-timeout vuole un numero di secondi'
            STARTUP_TIMEOUT=$2
            TIMEOUT_GIVEN=1
            shift 2
            ;;
        --cli)
            [ $# -ge 2 ] || die '--cli vuole claude, codex o agy'
            CLI=$2
            shift 2
            ;;
        --model)
            [ $# -ge 2 ] || die '--model vuole il nome del modello'
            MODEL=$2
            shift 2
            ;;
        --effort)
            [ $# -ge 2 ] || die '--effort vuole un livello di effort'
            EFFORT=$2
            shift 2
            ;;
        --provider)
            [ $# -ge 2 ] || die '--provider vuole il nome del fornitore'
            PROVIDER=$2
            shift 2
            ;;
        --profile)
            [ $# -ge 2 ] || die '--profile vuole il nome del profilo predisposto'
            PROFILE=$2
            shift 2
            ;;
        supervisor | host)
            [ -z "$ROLE" ] || die "un solo ruolo per volta: $ROLE e $1"
            ROLE=$1
            shift
            ;;
        coordinator) die "il coordinatore è ritirato (ADR 0013, passo 5): non si avvia più" ;;
        -*) ops_common_arg "$@" || exit 2; shift "$OPS_SHIFT" ;;
        *) die "ruolo sconosciuto: '$1' (supervisor o host)" ;;
    esac
done
[ -n "$ROLE" ] || { usage >&2; exit 2; }
if [ "$CHECK" = 1 ]; then
    [ "$TIMEOUT_GIVEN" = 0 ] || die '--startup-timeout non vale con --check, che non avvia nulla'
    [ "$VERIFY_DELIVERY" = 0 ] || die '--verify-delivery non vale con --check, che non avvia nulla'
    if [ "$ROLE" = host ]; then
        [ "$CHECK_HELPERS" = 0 ] || die "--check-helpers vale solo per supervisor: l'agent dell'host non usa gli helper del supervisore"
        [ -z "$PROVIDER" ] || die "--provider non vale per host: l'agent dell'host non ha una tabella"
        [ -z "$PROFILE" ] || die "--profile non vale per host: l'agent dell'host non ha profili predisposti"
        [ -n "$CLI" ] || die "--check host vuole --cli claude|codex|agy"
    elif [ -n "$PROFILE" ]; then
        [[ $PROFILE =~ ^[a-z][a-z0-9_-]{0,31}$ ]] || die "nome di profilo predisposto non valido: '$PROFILE'"
        [ -z "$CLI$MODEL$EFFORT$PROVIDER" ] \
            || die '--profile non si combina con --cli, --model, --effort o --provider: verifica il profilo predisposto così come è definito in [roles.supervisor.profiles]'
    fi
elif [ "$ROLE" = host ]; then
    [ "$TIMEOUT_GIVEN" = 0 ] \
        || die "--startup-timeout vale solo per supervisor: l'agent dell'host non scrive battiti"
    [ "$VERIFY_DELIVERY" = 0 ] \
        || die "--verify-delivery vale solo per supervisor: l'agent dell'host non ha una sveglia"
    [ -z "$PROVIDER" ] || die "--provider non vale per host: l'agent dell'host non ha una tabella"
    [ -z "$PROFILE" ] || die "--profile non vale per host: l'agent dell'host non ha profili predisposti"
else
    [ -z "$PROFILE" ] || die '--profile vale solo con --check per supervisor: all'"'"'avvio si usa il profilo attivo di [roles.supervisor]'
    [ "$TIMEOUT_GIVEN" = 1 ] || STARTUP_TIMEOUT=300
    [[ $STARTUP_TIMEOUT =~ ^[1-9][0-9]{0,5}$ ]] \
        || die "--startup-timeout vuole un numero intero positivo di secondi: '$STARTUP_TIMEOUT'"
fi

ops_load_params
ops_check_platform

# role_table ROLE [WANT_PROFILE]: "kind model effort provider profile" della tabella [roles.ROLE]
# ("-" se effort, provider o profile mancano), oppure del profilo predisposto WANT_PROFILE in
# [roles.ROLE.profiles.WANT_PROFILE] (#1118), da devloop/config.toml di questo checkout con sopra
# l'overlay dello state_dir, tabella su tabella come devloop/config.py (_merge). Solo la libreria
# standard, con Python isolato: nessun file della directory corrente entra.
role_table() {
    python3 -I - "$ROOT_DIR/devloop/config.toml" "$STATE_PATH/config.local.toml" "$1" "${2:-}" <<'PY'
import re
import sys
import tomllib
from pathlib import Path

installation, overlay, role, want_profile = sys.argv[1:5]
PROFILE_NAME = re.compile(r'^[a-z][a-z0-9_-]{0,31}$')
PROFILE_KEYS = ('kind', 'provider', 'model', 'effort')
DEFAULT_PROVIDERS = {'claude': 'anthropic', 'codex': 'openai', 'agy': 'google'}


def deep_merge(base, over):
    for key, val in over.items():
        if isinstance(val, dict) and isinstance(base.get(key), dict):
            base[key] = deep_merge(dict(base[key]), val)
        else:
            base[key] = val
    return base


table = {}
for path in (installation, overlay):
    where = Path(path)
    if path == overlay and not where.exists():
        continue
    try:
        with where.open('rb') as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        sys.exit(f'non leggo {where}: {exc}')
    value = (data.get('roles') or {}).get(role)
    if value is None:
        continue
    if not isinstance(value, dict):
        sys.exit(f'{where}: roles.{role} non è una tabella: start-role.sh legge la CLI e il '
                 f'modello solo dalla tabella [roles.{role}] (kind, model)')
    table = deep_merge(table, value)
if not table:
    sys.exit(f'manca la tabella [roles.{role}] (in {overlay} o in {installation}): il ruolo '
             f'non è assegnato, e la sua CLI e il suo modello non sono configurati')
kind, model = table.get('kind'), table.get('model')
if not isinstance(kind, str) or not isinstance(model, str):
    sys.exit(f'[roles.{role}]: servono kind e model, come stringhe')
effort = ''
if 'effort' in table:
    raw_effort = table.get('effort')
    if not isinstance(raw_effort, str) or not raw_effort.strip():
        sys.exit(f'[roles.{role}]: effort deve essere una stringa non vuota')
    effort = raw_effort
provider = table.get('provider')
if provider is None:
    provider = ''
elif not isinstance(provider, str) or not provider.strip():
    sys.exit(f'[roles.{role}]: provider deve essere una stringa non vuota')

resolved_profiles = {}
explicit_keys = {}
raw_profiles = table.get('profiles')
if raw_profiles is not None:
    if not isinstance(raw_profiles, dict):
        sys.exit(f'[roles.{role}.profiles]: deve essere una tabella')
    for pname in sorted(raw_profiles):
        if not isinstance(pname, str) or not PROFILE_NAME.fullmatch(pname):
            sys.exit(f'[roles.{role}.profiles]: nome di profilo non valido ({pname!r})')
        ptable = raw_profiles[pname]
        if not isinstance(ptable, dict) or not ptable:
            sys.exit(f'[roles.{role}.profiles.{pname}]: deve essere una tabella non vuota')
        unknown = sorted(set(ptable) - set(PROFILE_KEYS))
        if unknown:
            sys.exit(f'[roles.{role}.profiles.{pname}]: chiave sconosciuta {unknown[0]!r}')
        for k, v in ptable.items():
            if not isinstance(v, str) or not v.strip():
                sys.exit(f'[roles.{role}.profiles.{pname}].{k}: deve essere una stringa non vuota')
        pk = ptable.get('kind', kind)
        if 'kind' in ptable and pk != kind and 'model' not in ptable:
            sys.exit(f'[roles.{role}.profiles.{pname}]: cambiare kind a {pk!r} richiede model')
        pm = ptable.get('model', model)
        if 'provider' in ptable:
            pp = ptable['provider']
        elif pk != kind:
            pp = DEFAULT_PROVIDERS.get(pk, provider)
        else:
            pp = provider
        pe = ptable.get('effort', '')
        resolved_profiles[pname] = (pk, pm, pe, pp)
        explicit_keys[pname] = frozenset(ptable)
    kinds = {kind} | {v[0] for v in resolved_profiles.values()}
    models = {model} | {v[1] for v in resolved_profiles.values()}
    providers_by_kind = {}
    if provider:
        providers_by_kind.setdefault(kind, set()).add(provider)
    for pk, _, _, pp in resolved_profiles.values():
        if pp:
            providers_by_kind.setdefault(pk, set()).add(pp)
    if len(kinds) > 1:
        for pname in sorted(resolved_profiles):
            if 'kind' not in explicit_keys[pname] or 'model' not in explicit_keys[pname]:
                sys.exit(f'[roles.{role}.profiles.{pname}]: deve dichiarare kind e model quando un altro profilo cambia CLI')
    elif len(models) > 1:
        for pname in sorted(resolved_profiles):
            if 'model' not in explicit_keys[pname]:
                sys.exit(f'[roles.{role}.profiles.{pname}]: deve dichiarare model quando un altro profilo cambia modello')
    for pname in sorted(resolved_profiles):
        if 'provider' in explicit_keys[pname]:
            continue
        pk, _, _, pp = resolved_profiles[pname]
        if len(providers_by_kind.get(pk, ())) > 1:
            sys.exit(f'[roles.{role}.profiles.{pname}]: deve dichiarare provider quando un altro profilo usa un fornitore diverso')
        default_provider = DEFAULT_PROVIDERS.get(pk, '')
        if len(kinds) > 1 and pp and default_provider and pp != default_provider:
            sys.exit(f'[roles.{role}.profiles.{pname}]: deve dichiarare provider quando un altro profilo cambia CLI e il fornitore {pp!r} non è il default {default_provider!r}')

if want_profile:
    if want_profile not in resolved_profiles:
        known = ', '.join(sorted(resolved_profiles)) or 'nessuno'
        sys.exit(f"profilo predisposto '{want_profile}' non definito in [roles.{role}.profiles] "
                 f"(configurati: {known})")
    pk, pm, pe, pp = resolved_profiles[want_profile]
    print(pk, pm, pe or '-', pp or '-', want_profile)
    sys.exit(0)

profile = ''
if 'profile' in table:
    raw_profile = table.get('profile')
    if not isinstance(raw_profile, str) or not PROFILE_NAME.fullmatch(raw_profile):
        sys.exit(f'[roles.{role}]: profile non valido ({raw_profile!r})')
    if raw_profile not in resolved_profiles:
        known = ', '.join(sorted(resolved_profiles)) or 'nessuno'
        sys.exit(f"[roles.{role}]: profile '{raw_profile}' non definito in [roles.{role}.profiles] "
                 f"(configurati: {known})")
    pk, pm, pe, pp = resolved_profiles[raw_profile]
    if (kind, model, effort, provider) != (pk, pm, pe, pp):
        sys.exit(f"[roles.{role}]: il profilo attivo non coincide con il profilo predisposto "
                 f"'{raw_profile}' in [roles.{role}.profiles.{raw_profile}]")
    profile = raw_profile
print(kind, model, effort or '-', provider or '-', profile or '-')
PY
}

step "Ruolo $ROLE"
REQ_ORIGIN='overlay [roles.supervisor]'
case $ROLE in
    supervisor)
        if [ "$CHECK" = 1 ] && [ -n "$PROFILE" ]; then
            table=$(role_table "$ROLE" "$PROFILE") || die "niente avviato"
            read -r CLI MODEL EFFORT PROVIDER PROFILE <<<"$table"
            [ "$EFFORT" != - ] || EFFORT=''
            [ "$PROVIDER" != - ] || PROVIDER=''
            REQ_ORIGIN="profilo predisposto '$PROFILE' (overlay [roles.$ROLE.profiles.$PROFILE])"
            ok "Profilo predisposto '$PROFILE' da verificare: CLI $CLI, modello $MODEL${EFFORT:+, effort $EFFORT}${PROVIDER:+, fornitore $PROVIDER}"
        elif [ "$CHECK" = 1 ] && { [ -n "$CLI" ] || [ -n "$MODEL" ] || [ -n "$EFFORT" ] || [ -n "$PROVIDER" ]; }; then
            # Profilo verso cui l'operatore vuole passare (#753, #1117): se manca --cli legge la
            # tabella corrente per verificare un cambio di modello o del solo effort.
            if [ -z "$CLI" ]; then
                table=$(role_table "$ROLE") || die "niente avviato"
                read -r t_cli t_model t_effort t_provider _ <<<"$table"
                [ "$t_effort" != - ] || t_effort=''
                [ "$t_provider" != - ] || t_provider=''
                CLI=$t_cli
                [ -n "$MODEL" ] || MODEL=$t_model
                [ -n "$EFFORT" ] || EFFORT=$t_effort
                [ -n "$PROVIDER" ] || PROVIDER=$t_provider
            fi
            REQ_ORIGIN='opzioni --check'
            ok "Profilo da verificare: CLI $CLI${MODEL:+, modello $MODEL}${EFFORT:+, effort $EFFORT}${PROVIDER:+, fornitore $PROVIDER}"
        else
            [ -z "$CLI" ] && [ -z "$MODEL" ] && [ -z "$EFFORT" ] && [ -z "$PROVIDER" ] \
                || die "--cli e --model valgono solo per host (con --effort e --provider anche per --check): il profilo di $ROLE è quello di [roles.$ROLE]"
            table=$(role_table "$ROLE") || die "niente avviato"
            read -r CLI MODEL EFFORT PROVIDER PROFILE <<<"$table"
            [ "$EFFORT" != - ] || EFFORT=''
            [ "$PROVIDER" != - ] || PROVIDER=''
            [ "$PROFILE" != - ] || PROFILE=''
            if [ -n "$PROFILE" ]; then
                REQ_ORIGIN="profilo predisposto '$PROFILE' (overlay [roles.$ROLE.profiles.$PROFILE])"
            fi
            ok "[roles.$ROLE]: CLI $CLI, modello $MODEL${EFFORT:+, effort $EFFORT}${PROFILE:+ (profilo predisposto: $PROFILE)}"
        fi
        # La sessione parte dal clone del repository gestito del ruolo: è la directory fidata
        # della CLI, la home non lo è (#621, decisione dell'operatore del 2026-11-24). I token
        # dell'app del ruolo si coniano dal clone che contiene gli script dei token (#565): lo
        # stesso clone o, con la sorgente a parte, il clone della sorgente che prepara lo script
        # di setup del ruolo (#571), con un cd.
        ROLE_USER=$SUPERVISOR_USER
        ROLE_HOME=$SUPERVISOR_HOME
        ROLE_DIR=$SUPERVISOR_CLONE
        ROLE_KEY_DIR=$SUPERVISOR_KEY_DIR
        TOKEN_CLONE=$SUPERVISOR_CLONE
        [ -z "$SOURCE_REPO" ] || TOKEN_CLONE=$SUPERVISOR_SOURCE_CLONE
        ;;
    host)
        [ -n "$CLI" ] && { [ -n "$MODEL" ] || [ "$CHECK" = 1 ]; } \
            || die "per host CLI e modello li sceglie l'operatore: --cli claude|codex|agy --model MODELLO"
        # L'utente dell'operatore che ha lanciato lo script con sudo: quello che ha sudo
        # sull'host. Mai root, mai l'utente di un altro ruolo.
        ROLE_USER=${SUDO_USER:-$(id -un)}
        [[ $ROLE_USER =~ ^[a-z_][a-z0-9_-]{0,31}$ ]] || die "utente dell'operatore non valido: '$ROLE_USER'"
        [ "$ROLE_USER" != root ] \
            || die "l'agent dell'host gira con l'utente dell'operatore, non come root: lanciare con sudo dal proprio utente"
        for var in DEVLOOP_USER AGENT_USER SUPERVISOR_USER; do
            [ "$ROLE_USER" != "${!var}" ] \
                || die "l'agent dell'host non gira come $ROLE_USER ($var): lanciare con sudo dall'utente dell'operatore"
        done
        ROLE_HOME=''
        ROLE_DIR=$ROOT_DIR
        TOKEN_CLONE=$ROOT_DIR
        REQ_ORIGIN='scelta operatore'
        ok "CLI $CLI${MODEL:+, modello $MODEL}${EFFORT:+, effort $EFFORT}, scelti dall'operatore"
        ;;
esac

# CLI, modello ed effort finiscono nella riga di comando della sessione: solo forme note e
# compatibili (#1117).
case " $ROLE_CLIS " in
    *" $CLI "*) ;;
    *) die "CLI sconosciuta: '$CLI' (claude, codex o agy)" ;;
esac
{ [ "$CHECK" = 1 ] && [ -z "$MODEL" ]; } || [[ $MODEL =~ ^[A-Za-z0-9][A-Za-z0-9._:/@-]*$ ]] \
    || die "modello non valido: '$MODEL'"
if [ "$CHECK" != 1 ]; then
    profile_who=launch
    [ "$ROLE" != host ] || profile_who=host
    if ! profile_err=$(ops_role_profile_validate "$CLI" "$MODEL" "$EFFORT" "$PROVIDER" "$profile_who"); then
        die "$profile_err"
    fi
fi

RUNBOOK=docs/devloop/roles/$ROLE.md
[ -f "$ROOT_DIR/$RUNBOOK" ] || die "manca il runbook $ROOT_DIR/$RUNBOOK"

step "Utente $ROLE_USER"
user_exists "$ROLE_USER" || die "l'utente $ROLE_USER non esiste: prima il setup del ruolo (ops/README.md)"
if [ -z "$ROLE_HOME" ]; then
    ROLE_HOME=$(getent passwd "$ROLE_USER" | cut -d: -f6) || true
    [[ $ROLE_HOME =~ ^/[A-Za-z0-9._/-]*$ ]] || die "non trovo la home di $ROLE_USER: '$ROLE_HOME'"
fi
[ -d "$ROLE_DIR" ] || die "manca la directory di lavoro $ROLE_DIR"
ok "$ROLE_USER, directory di lavoro $ROLE_DIR"
if [ "$CHECK" = 1 ]; then
    # I prerequisiti della CLI per l'utente del ruolo (#753) e la compatibilità del profilo
    # (#1117): nessuna sessione, nessun turno. Il perimetro del ruolo: la directory di lavoro, il
    # clone dei token, la casella fra i ruoli. Verifica anche l'accesso agli helper (#1098).
    step "Prerequisiti di $CLI per $ROLE_USER"
    WHO=role
    [ "$ROLE" != host ] || WHO=host
    PERIMETER=("$TOKEN_CLONE")
    [ "$ROLE" = host ] || PERIMETER+=("$COORDINATION_DIR")
    profile_ok=0
    if [ -n "$MODEL" ] || [ -n "$EFFORT" ] || [ -n "$PROVIDER" ]; then
        OPS_PROFILE_CHECK_FMT=todo ops_role_profile_validate "$CLI" "$MODEL" "$EFFORT" "$PROVIDER" "$WHO" || profile_ok=1
    fi
    cli_ok=0
    ops_cli_readiness "$CLI" "$WHO" "$ROLE_USER" "$ROLE_HOME" "$ROLE_DIR" "${PERIMETER[@]}" || cli_ok=1
    helpers_ok=0
    if [ "$ROLE" != host ]; then
        ops_role_helpers_ready "$ROLE" "$ROLE_USER" "$CHECK_HELPERS" "$TOKEN_CLONE" || helpers_ok=1
    fi
    if [ "$profile_ok" = 0 ] && [ "$CLI" != agy ]; then
        ops_cli_profile_inspect "$CLI" "$ROLE_HOME" "$ROLE_DIR" "$MODEL" "$EFFORT" "$REQ_ORIGIN"
    fi
    if [ "$profile_ok" = 0 ] && [ "$cli_ok" = 0 ] && [ "$helpers_ok" = 0 ]; then
        say "$CLI è pronta per il $ROLE ($ROLE_USER)."
        exit 0
    fi
    if [ "$profile_ok" != 0 ]; then
        say "profilo non supportato per il $ROLE ($ROLE_USER): verificare CLI, modello, effort e fornitore (ops/README.md, «Il cambio di CLI dei ruoli (#753)»)." >&2
    fi
    if [ "$helpers_ok" != 0 ]; then
        say "errore di accesso agli helper del $ROLE ($ROLE_USER): rieseguire setup-$ROLE.sh e verificare ACL e permessi (ops/README.md, «Il cambio di CLI dei ruoli (#753)»)." >&2
    fi
    say "$CLI non è pronta per il $ROLE ($ROLE_USER): fare i passi indicati (ops/README.md, «Preparare una CLI per un ruolo»)." >&2
    exit 1
fi
command -v tmux >/dev/null 2>&1 || die 'manca tmux: installarlo (apt-get install tmux)'

# Il runbook, intero, è il primo messaggio della sessione: le istruzioni del ruolo, valide per
# qualunque CLI. Per il supervisore, prima del runbook, i valori di questa installazione per la
# sua casella, la cartella dell'operatore e la sua sveglia (#543, #663), e l'avvio dalla sezione
# "At startup": una sessione nuova li segue senza istruzioni dell'operatore. Il coordinatore è
# ritirato (ADR 0013, passo 5, #992): il messaggio non lo nomina, né nomina la sua casella; il
# runbook dice che vale sempre la sua sezione "Without the coordinator". Anche i valori dei token
# della sua app (#565, #643: legge GitHub con la sua app): la key_dir e il clone da cui lancia lo
# script dei token, così il runbook non contiene percorsi di un host.
# Identificativo univoco di questo avvio (#1098, #1121): passato nell'ambiente della sessione,
# nell'ambiente tmux della sessione e (per Codex) in --start-id del comando di risveglio così
# arriva a role-wait.sh anche se la shell della CLI filtra le variabili d'ambiente. Non usa `date`
# per lasciare a STARTED il primo `date +%s` dello script.
START_ID="$$-${EPOCHSECONDS:-0}-${RANDOM:-0}"
CHANNEL=''
if [ "$ROLE" = supervisor ]; then
    WAKE_CMD="bash $SUPERVISOR_OPS_DIR/host/role-wait.sh --role supervisor"
    # Con Codex (#1101, #1121) la chiusura di un turno non risveglia automaticamente un comando in
    # background: role-wait.sh --deliver tmux --start-id <ID> stacca l'attesa, consegna alla
    # sessione tmux del solo progetto conservando sandbox e perimetro di approvazione, e propaga
    # l'identità dell'avvio anche se la shell della CLI filtra l'ambiente.
    [ "$CLI" != codex ] || WAKE_CMD="$WAKE_CMD --deliver tmux --start-id $START_ID"
    # Il riarmo esatto che start-role.sh stampa nel log locale quando l'attesa della sessione nuova
    # è armata male (#1170): il risveglio con l'identificativo di questo avvio, e con Codex in tmux.
    REARM_CMD=$WAKE_CMD
    [ "$CLI" = codex ] || REARM_CMD="$WAKE_CMD --start-id $START_ID"
    TOKENS=" For the section \"GitHub\": the key_dir of your app (DEVLOOP_APP_KEY_DIR) is $ROLE_KEY_DIR; you work in your clone $ROLE_DIR, and you run scripts/$ROLE-token.py from the clone $TOKEN_CLONE (cd there for each command)."
    CHANNEL="Values of this installation (ops/params.env), for the sections \"At startup\", \"Channel\" and \"Watching\" of the runbook: the state_dir of devloop is $STATE_PATH; the mailbox of the roles is $COORDINATION_DIR (group $COORDINATION_GROUP): your messages are in $COORDINATION_DIR/to-supervisor/, yours to the operator go in $COORDINATION_DIR/to-operator/; the script of the mailboxes (send, list, show, done) is bash $SUPERVISOR_OPS_DIR/host/mailbox.sh; your wake-up is $WAKE_CMD.$TOKENS Start now with the section \"At startup\".

"
fi
# Il supervisore è del progetto (ADR 0002, precisazione del 2026-11-24; #629): il primo messaggio
# lo dice, con il repository.
SCOPE=''
[ "$ROLE" = host ] \
    || SCOPE=" You serve only this project: you have no channel with the roles of other projects, on this host or elsewhere."
PROMPT="You hold the role \"$ROLE\" of devloop for $REPO.$SCOPE Your instructions are the runbook below ($RUNBOOK of the checkout $ROOT_DIR, started by ops/host/start-role.sh): follow it for the whole session.

$CHANNEL$(<"$ROOT_DIR/$RUNBOOK")"

# Il primo messaggio arriva alla CLI come un solo argomento, l'unico modo in cui le tre CLI
# ricevono il primo messaggio di una sessione interattiva: il kernel non accetta un argomento oltre
# MAX_ARG_STRLEN (32 pagine, 128 KiB con pagine di 4 KiB), terminatore compreso. Oltre, la CLI non
# partirebbe e la sessione si chiuderebbe subito: lo script si ferma prima, e lo dice.
PAGE_SIZE=$(getconf PAGESIZE 2>/dev/null) || PAGE_SIZE=4096
[[ $PAGE_SIZE =~ ^[0-9]+$ ]] || PAGE_SIZE=4096
PROMPT_BYTES=$(printf '%s' "$PROMPT" | wc -c)
[ "$PROMPT_BYTES" -lt $((32 * PAGE_SIZE)) ] \
    || die "il primo messaggio della sessione ($PROMPT_BYTES byte, con $RUNBOOK) supera il limite del kernel per un argomento ($((32 * PAGE_SIZE - 1)) byte): la CLI non partirebbe. Accorciare il runbook"

# La riga di comando della CLI, interattiva, con il modello: il primo messaggio la segue, come
# ultimo argomento, e lo aggiunge la sessione leggendolo dal suo file.
case $CLI in
    claude) COMMAND=(claude) ;;
    codex) COMMAND=(codex) ;;
    agy) COMMAND=(agy) ;;
esac
# Il supervisore con Claude Code (#1001): la copia installata dei runbook dei ruoli
# (<copia di root>/roles, di root e in sola lettura per il ruolo, #949), che le istruzioni
# persistenti gli chiedono di rileggere dopo una compattazione, è fra le directory di lavoro della
# sessione (--add-dir): la rilettura non si ferma sulla domanda delle letture fuori dalle
# directory di lavoro. Solo quella directory: le altre letture fuori restano soggette alle
# domande, le scritture restano negate dai permessi dei file, e nessun permesso si salta.
# L'opzione viene prima di --model, perché le sue directory sono una lista che altrimenti
# prenderebbe anche il primo messaggio. Codex non la usa: con la sua sandbox --add-dir rende la
# directory scrivibile, e le sue letture non si fermano su questa domanda; l'agent dell'host
# lavora nel checkout che contiene già i runbook. Senza la copia (il setup del ruolo di prima di
# #949), la sessione parte senza, e lo script lo dice.
if [ "$CLI" = claude ] && [ "$ROLE" != host ]; then
    RUNBOOKS_DIR=$SUPERVISOR_OPS_DIR/roles
    if [ -d "$RUNBOOKS_DIR" ]; then
        COMMAND+=(--add-dir "$RUNBOOKS_DIR")
    else
        warn "manca la copia installata dei runbook dei ruoli $RUNBOOKS_DIR: la sessione parte senza, e la rilettura del runbook si fermerà sulla domanda della CLI; rieseguire setup-$ROLE.sh (ops/README.md, «Le istruzioni persistenti dei ruoli (#949)»)"
    fi
fi
if [ "$CLI" = agy ] && [ -n "$EFFORT" ] && [[ $MODEL != *-"$EFFORT" ]]; then
    MODEL="$MODEL-$EFFORT"
fi
COMMAND+=(--model "$MODEL")
# Effort esplicito per progetto (#1117): passato per sessione sulle opzioni della CLI, così
# prevale sui file condivisi dell'utente (~/.claude/settings.json, ~/.codex/config.toml) senza
# modificarli e senza toccare gli altri progetti dello stesso utente (convenzioni di
# devloop/agents.py).
if [ -n "$EFFORT" ]; then
    case $CLI in
        claude) COMMAND+=(--effort "$EFFORT") ;;
        codex) COMMAND+=(-c "model_reasoning_effort=\"$EFFORT\"") ;;
    esac
fi
[ "$CLI" != agy ] || COMMAND+=(-i)
# Il supervisore con Codex (#753, finding R1-1 e R2-1 della PR #772): la sandbox e
# l'approvazione che il controllo dei prerequisiti verifica si impongono anche all'avvio, con le
# opzioni della CLI, che prevalgono su ogni file di configurazione (della home, del progetto, dei
# profili): un file che il controllo non vede non spegne la sandbox né le approvazioni.
# L'approvazione la decide ancora Auto-review (approvals_reviewer) della configurazione.
if [ "$CLI" = codex ] && [ "$ROLE" != host ]; then
    COMMAND+=(--sandbox workspace-write --ask-for-approval on-request)
fi

# Una sessione per ruolo e per progetto (#629): con PROJECT devloop-<ruolo>-<progetto>, così le
# sessioni dello stesso ruolo di due progetti dell'host hanno nomi distinti; senza PROJECT
# devloop-<ruolo>, come prima. L'installazione con PROJECT=devloop prende anch'essa il nome nuovo.
SESSION=$(ops_role_session "$ROLE")
# Come l'utente del ruolo (sudo -u … -H), o direttamente se lo script gira già come lui.
AS_ROLE=()
[ "$(id -un)" = "$ROLE_USER" ] || AS_ROLE=(sudo -u "$ROLE_USER" -H --)
# Il battito del ruolo, con il nome del parametro: lo script non stampa la casella dell'host.
BEAT_NAME="\$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$ROLE"
step "Sessione tmux $SESSION"
if [ "$DRY_RUN" != 1 ]; then
    if "${AS_ROLE[@]}" tmux has-session -t "=$SESSION" >/dev/null 2>&1; then
        die "la sessione $SESSION di $ROLE_USER esiste già: sudo -u $ROLE_USER -H tmux attach -t $SESSION"
    fi
    # La sessione con il nome di prima, senza il progetto, avviata prima di #629: è lo stesso
    # ruolo, e due sessioni del ruolo non girano insieme.
    if [ -n "$PROJECT" ] && "${AS_ROLE[@]}" tmux has-session -t "=devloop-$ROLE" >/dev/null 2>&1; then
        die "la sessione devloop-$ROLE di $ROLE_USER, con il nome di prima di #629, esiste già: chiuderla prima (sudo -u $ROLE_USER -H tmux kill-session -t =devloop-$ROLE), o entrarci (sudo -u $ROLE_USER -H tmux attach -t devloop-$ROLE)"
    fi
    # L'accesso effettivo della sessione nuova alla casella e al battito (#1169), nel contesto in
    # cui nascerà: il server tmux già attivo dell'utente del ruolo, se c'è, di cui eredita le
    # credenziali di quando è partito (ops_role_session_access, con tmux run-shell); senza, il
    # server nuovo, con i gruppi configurati. Un accesso negato si saprebbe solo al limite
    # dell'avvio: lo script si ferma prima di avviare la sessione. I gruppi del processo del server
    # confrontati con quelli configurati (ops_tmux_stale_groups) spiegano il diniego: senza il
    # gruppo della casella, che la configurazione dell'utente ha ricevuto dopo (un progetto
    # aggiunto allo stesso utente, #643), il rimedio è un server nuovo; con il gruppo, sono i
    # permessi della casella. Quando la sonda non dà esito, decide il confronto dei gruppi. Un
    # accesso concesso (per esempio da un'ACL) non si rifiuta per i gruppi. Lo script non cambia
    # permessi né sessioni; il testo ha solo nomi di parametri e numeri (#583).
    if [ "$ROLE" != host ]; then
        access_rc=0
        access=$(ops_role_session_access "$ROLE" "$ROLE_USER") || access_rc=$?
        stale_rc=1
        if [ "$access_rc" != 0 ]; then
            stale_rc=0
            stale=$(ops_tmux_stale_groups "$ROLE_USER" "$COORDINATION_GROUP") || stale_rc=$?
        fi
        denied=''
        [ -z "$access" ] || denied="
Accessi negati alla sessione nuova:
$access"
        if [ "$stale_rc" = 0 ]; then
            read -r stale_missing stale_extra stale_sessions <<<"$stale"
            die "il server tmux già attivo di \$SUPERVISOR_USER ha i gruppi di quando è partito: non ha \$COORDINATION_GROUP, il gruppo della casella fra i ruoli, che la configurazione dell'utente gli dà. La sessione nuova nascerebbe in quel server, e il $ROLE non leggerebbe la sua casella (\$COORDINATION_DIR/to-$ROLE) né scriverebbe il battito ($BEAT_NAME) fino al limite dell'avvio: niente avviato.$denied
Gruppi configurati che il processo del server non ha: $stale_missing, fra cui \$COORDINATION_GROUP; gruppi del processo non più configurati: $stale_extra; sessioni aperte nel server: $stale_sessions.
Rimedio: ops/host/migrate.md, «I gruppi del server tmux all'avvio del supervisore (#1169)»: il server esce con la sua ultima sessione, e il server nuovo che avvia start-role.sh ha i gruppi configurati."
        elif [ "$access_rc" = 1 ]; then
            if [ "$stale_rc" = 2 ]; then
                groups_note="I gruppi del processo del server tmux già attivo di \$SUPERVISOR_USER non si leggono: il diniego non si attribuisce ai gruppi."
            else
                groups_note="I gruppi non spiegano il diniego: il server tmux di \$SUPERVISOR_USER, se c'è, ha \$COORDINATION_GROUP, o la configurazione dell'utente non lo ha (lo dice start-role.sh --check-helpers)."
            fi
            die "la sessione nuova del $ROLE non leggerebbe la sua casella o non scriverebbe il battito ($BEAT_NAME) fino al limite dell'avvio: niente avviato.$denied
$groups_note
Rimedio: ops/host/migrate.md, «I gruppi del server tmux all'avvio del supervisore (#1169)», «Un accesso negato con i gruppi»: setup-$ROLE.sh rimette i permessi della casella fra i ruoli."
        elif [ "$access_rc" = 2 ] && [ "$stale_rc" = 2 ]; then
            warn "non verifico l'accesso della sessione nuova alla casella e al battito nel server tmux già attivo di \$SUPERVISOR_USER, né ne leggo i gruppi: la sessione nuova ne avrà le credenziali, non verificate (#1169)"
        fi
    fi
fi
# Il primo messaggio non passa dalla riga di comando di tmux, che rifiuta un comando oltre circa
# 16 KB (#621): lo scrive l'utente del ruolo in un file nuovo della sua home, con modo 600
# (mktemp), e la sessione lo legge, lo rimuove e lo passa alla CLI come ultimo argomento. Il
# testo è lo stesso di prima: $(cat) toglie i ritorni a capo finali, che il messaggio non ha.
FIRST=$ROLE_HOME/.devloop-start-role-$ROLE.XXXXXX
if [ "$DRY_RUN" != 1 ]; then
    # shellcheck disable=SC2016  # lo script di sh -c si espande nella sua shell
    FIRST=$(printf '%s' "$PROMPT" | "${AS_ROLE[@]}" sh -c \
        'f=$(mktemp "$1") || exit 1; cat > "$f" || { rm -f "$f"; exit 1; }; printf "%s\n" "$f"' \
        sh "$FIRST") || die "non scrivo il primo messaggio della sessione in $ROLE_HOME"
    [[ $FIRST == "$ROLE_HOME/.devloop-start-role-$ROLE."* ]] \
        || die "file del primo messaggio inatteso: '$FIRST'"
fi
# shellcheck disable=SC2016  # lo script si espande nella shell della sessione
READ_FIRST='first=$(cat "$1") && rm -f "$1" && shift && exec "$@" "$first"'
# L'ambiente della sessione: la CLI dalla home dell'utente del ruolo (~/.local/bin), poi dal
# sistema.
SESSION_ENV=("PATH=$ROLE_HOME/.local/bin:/usr/local/bin:/usr/bin:/bin")
# La sessione da cui vengono i processi (#753): la CLI e i suoi demoni, come `codex app-server`,
# la ereditano e la portano anche dopo la chiusura della sessione. `devloop role` dell'host la
# legge nel loro ambiente per terminare i processi residui di questo ruolo di questo progetto, e
# solo quelli: l'utente di un ruolo può servire più progetti.
SESSION_ENV+=("DEVLOOP_ROLE_SESSION=$SESSION")
# Identificativo univoco di questo avvio (#1098, #1121): ereditato da role-wait.sh e scritto in
# heartbeat/<ruolo>.session così la verifica dell'avvio attribuisce il battito alla nuova
# sessione.
if [ "$ROLE" != host ]; then
    SESSION_ENV+=("DEVLOOP_ROLE_START_ID=$START_ID")
fi
# Il supervisore con Claude Code (#746): quando la memoria dell'host scarseggia, Claude Code ferma
# i comandi in background della sessione, e nella sessione del supervisore quel comando è il
# risveglio (role-wait.sh), anche a riposo: fermarlo non libera memoria utile (è un ciclo di
# attesa minuscolo) e ferma il ruolo, che resta a riposo con il segnale della sentinella non letto.
# CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1, l'impostazione che Claude Code indica per questo
# caso, glielo impedisce. È sicuro: il suo runbook avvia in background solo il
# risveglio, e i lavori pesanti (test, build, agent) li esegue devloop run, non i ruoli. Non per
# l'agent dell'host, che non ha un risveglio e può avviare altri comandi in background, né per le
# altre CLI, che non la conoscono.
if [ "$CLI" = claude ] && [ "$ROLE" != host ]; then
    SESSION_ENV+=(CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1)
fi
LAUNCH=("${AS_ROLE[@]}" tmux new-session -d -s "$SESSION" -c "$ROLE_DIR"
        env "${SESSION_ENV[@]}"
        sh -c "$READ_FIRST" sh "$FIRST" "${COMMAND[@]}")
# Il comando, con il nome del runbook al posto del primo messaggio, che aggiunge la sessione.
if [ "$DRY_RUN" = 1 ]; then printf '  [dry-run]'; else printf '  +'; fi
printf ' %q' "${LAUNCH[@]}"
printf ' <istruzioni: %s>\n' "$RUNBOOK"
if [ "$DRY_RUN" = 1 ]; then
    if [ "$ROLE" != host ]; then
        say "  [dry-run] poi il primo battito del ruolo ($BEAT_NAME), al più ${STARTUP_TIMEOUT}s (--startup-timeout)"
        [ "$VERIFY_DELIVERY" = 0 ] \
            || say "  [dry-run] poi verifica sessione aperta, attesa viva e consegna riuscita (--verify-delivery)"
    fi
    exit 0
fi
# L'avvio: un battito o un riposo del ruolo valgono solo se scritti da qui in poi. L'ora del file
# ha la precisione del secondo: un battito o un riposo della sessione di prima, nello stesso
# secondo, la passerebbe. Valgono quindi solo se il file non è più quello di prima dell'avvio:
# role-wait.sh li scrive con un rename, che dà un inode nuovo, e l'ora di modifica cambia al
# nanosecondo (signal_id).
BEAT_FILE=$COORDINATION_DIR/$COORDINATION_HEARTBEAT/$ROLE
REST_FILE=$COORDINATION_DIR/$COORDINATION_REST/$ROLE
SESSION_MARK_FILE=$BEAT_FILE.session
# signal_id FILE: inode e ora di modifica al nanosecondo di FILE; nulla se non c'è.
signal_id() { stat -c '%i %y' -- "$1" 2>/dev/null || true; }
BEAT_BEFORE=$(signal_id "$BEAT_FILE")
REST_BEFORE=$(signal_id "$REST_FILE")
SESSION_MARK_BEFORE=$(signal_id "$SESSION_MARK_FILE")
WAIT_FILE_BEFORE=$(signal_id "$BEAT_FILE.wait")
STARTED=$(date +%s)
if ! "${LAUNCH[@]}"; then
    "${AS_ROLE[@]}" rm -f "$FIRST" || true
    die "tmux non ha avviato la sessione $SESSION"
fi
ATTACH="sudo -u $ROLE_USER -H tmux attach -t $SESSION"
if [ "$ROLE" = host ]; then
    say "Sessione tmux avviata; l'avvio dell'agent dell'host non si verifica (non scrive battiti). Per entrarci: $ATTACH"
    exit 0
fi
# Propaga identità di sessione e di avvio anche nell'ambiente tmux della sessione (#1121):
# role-wait.sh vi accede solo quando è provato dentro la stessa sessione tmux.
"${AS_ROLE[@]}" tmux set-environment -t "=$SESSION" DEVLOOP_ROLE_SESSION "$SESSION" >/dev/null 2>&1 || true
"${AS_ROLE[@]}" tmux set-environment -t "=$SESSION" DEVLOOP_ROLE_START_ID "$START_ID" >/dev/null 2>&1 || true

# beat_attributable [MIN_AT] [BEFORE_MARK]: richiede che role-wait.sh scriva un marker nuovo in
# heartbeat/<ruolo>.session (#1098, #1121) con lo stesso SESSION, lo stesso START_ID (mai '-') e
# ora non precedente a MIN_AT (default STARTED), così un helper residuo o un marker precedente non
# può essere attribuito alla nuova sessione.
SAW_FOREIGN_BEAT=0
beat_attributable() {
    local min_at=${1:-$STARTED} before_mark=${2:-$SESSION_MARK_BEFORE}
    local mark_id='' line='' m_at='' m_sess='' m_start=''
    mark_id=$(signal_id "$SESSION_MARK_FILE")
    if [ -z "$mark_id" ] || [ "$mark_id" = "$before_mark" ]; then
        SAW_FOREIGN_BEAT=1
        return 1
    fi
    if line=$(ops_beat_session "$ROLE"); then
        read -r m_at m_sess m_start <<<"$line"
        if [ "$m_at" -ge "$min_at" ] && [ "$m_sess" = "$SESSION" ] \
            && [ "$m_start" = "$START_ID" ]; then
            return 0
        fi
    fi
    SAW_FOREIGN_BEAT=1
    return 1
}

# wait_misarmed: la sessione nuova ha scritto un battito o un riposo suo (#1170), cioè un marker
# nuovo in heartbeat/<ruolo>.session con lo stesso SESSION e un'ora non precedente all'avvio, ma la
# sua attesa è armata male: senza l'identificativo dell'avvio ('-'), o, con Codex, in modalità
# stdout (heartbeat/<ruolo>.wait nuovo con modo "wait") invece che tmux. Stampa il motivo; 1 se
# l'attesa è armata bene, se il ruolo non ha scritto alcun battito o se il marker è di un'altra
# sessione o di un altro avvio.
wait_misarmed() {
    local line='' m_at='' m_sess='' m_start='' w_at='' w_mode='' id why=''
    id=$(signal_id "$SESSION_MARK_FILE")
    [ -n "$id" ] && [ "$id" != "$SESSION_MARK_BEFORE" ] || return 1
    line=$(ops_beat_session "$ROLE") || return 1
    read -r m_at m_sess m_start <<<"$line"
    [ "$m_at" -ge "$STARTED" ] && [ "$m_sess" = "$SESSION" ] || return 1
    # L'identificativo esplicito di un altro avvio è di un helper residuo, non della sessione
    # nuova: resta la diagnosi del battito non attribuibile.
    [ "$m_start" = "$START_ID" ] || [ "$m_start" = - ] || return 1
    [ "$m_start" != - ] || why="identificativo dell'avvio mancante ('-')"
    if [ "$CLI" = codex ]; then
        id=$(signal_id "$BEAT_FILE.wait")
        if [ -n "$id" ] && [ "$id" != "$WAIT_FILE_BEFORE" ] && line=$(ops_wait_state "$ROLE"); then
            read -r w_at w_mode <<<"$line"
            if [ "$w_at" -ge "$STARTED" ] && [ "$w_mode" = wait ]; then
                why="${why:+$why, }attesa in modalità stdout invece che tmux"
            fi
        fi
    fi
    [ -n "$why" ] || return 1
    printf '%s\n' "$why"
}

# report_misarmed: segnala subito nel log locale (#1170), una volta per motivo, l'attesa armata male
# di wait_misarmed, con il riarmo esatto; l'attesa dell'avvio continua, e un riarmo corretto nel
# frattempo la fa passare.
MISARMED=''
REARM_HINT="Riarmo: nella sessione ($ATTACH), chiudere l'attesa armata male e lanciare $REARM_CMD (ops/host/migrate.md, «L'attesa stdout del supervisore Codex all'avvio (#1170)»)."
report_misarmed() {
    local why
    why=$(wait_misarmed) || { MISARMED=''; return 0; }
    [ "$why" != "$MISARMED" ] || return 0
    MISARMED=$why
    warn "il $ROLE ha scritto un battito nuovo della sessione $SESSION ($BEAT_NAME), ma la sua attesa è armata male: $why. Le sveglie dopo il turno non le arrivano, e la verifica dell'avvio non la attribuisce alla sessione nuova: attendo ancora un riarmo corretto, al più fino a ${STARTUP_TIMEOUT}s dall'avvio. $REARM_HINT" >&2
}

# role_started: il ruolo è partito, cioè role-wait.sh ha scritto il suo battito ("<ora> <periodo>")
# o il suo stato di riposo ("<inizio> <motivo>": riposo, pausa, manutenzione) dopo l'avvio: un
# file diverso da quello di prima dell'avvio, con un'ora non precedente e attribuibile alla nuova
# sessione (#1098). Con --verify-delivery (o quando role-wait.sh ha scritto .wait) verifica anche
# che il lock dell'attesa sia vivo (#1101).
WAIT_ALIVE=0
SAW_BEAT=0
role_started() {
    local at='' period='' id
    WAIT_ALIVE=0
    id=$(signal_id "$BEAT_FILE")
    if [ -n "$id" ] && [ "$id" != "$BEAT_BEFORE" ] && [ -f "$BEAT_FILE" ] \
        && read -r at period <"$BEAT_FILE" 2>/dev/null \
        && [[ $at =~ ^[0-9]{1,12}$ ]] && [ "$at" -ge "$STARTED" ] \
        && beat_attributable; then
        SAW_BEAT=1
        if [ "$VERIFY_DELIVERY" = 1 ] || ops_wait_state "$ROLE" >/dev/null; then
            if ops_lock_held "$BEAT_FILE.lock"; then
                WAIT_ALIVE=1
                return 0
            fi
            return 1
        fi
        return 0
    fi
    id=$(signal_id "$REST_FILE")
    [ -n "$id" ] && [ "$id" != "$REST_BEFORE" ] || return 1
    if at=$(ops_rest_start "$ROLE") && [ "$at" -ge "$STARTED" ] && beat_attributable; then
        SAW_BEAT=1
        if [ "$VERIFY_DELIVERY" = 1 ] || [ -e "$REST_FILE.lock" ]; then
            if ops_lock_held "$REST_FILE.lock"; then
                WAIT_ALIVE=1
                return 0
            fi
            return 1
        fi
        return 0
    fi
    return 1
}

# startup_failed [MESSAGGIO]: il ruolo non è partito (o non ha superato la verifica della
# consegna) entro il limite. Le ultime righe del pannello, la domanda di fiducia della cartella
# se c'è, eventuali errori di accesso agli helper (#1098), il comando per entrare; la sessione
# resta aperta.
startup_failed() {
    local headline=${1:-} pane shown map helper_out='' helper_todo='' misarmed=''
    misarmed=$(wait_misarmed) || misarmed=''
    if [ -z "$headline" ]; then
        if [ -n "$misarmed" ] && [ "$SAW_BEAT" = 1 ]; then
            headline="il $ROLE ha scritto il primo battito della sessione $SESSION ($BEAT_NAME), ma la sua attesa è armata male ($misarmed) fino a ${STARTUP_TIMEOUT}s dall'avvio: la sessione $SESSION è aperta, ma l'attesa non le consegna le sveglie dopo il turno."
        elif [ -n "$misarmed" ]; then
            headline="il $ROLE non ha scritto un primo battito attribuibile alla nuova sessione $SESSION ($BEAT_NAME) entro ${STARTUP_TIMEOUT}s dall'avvio: ha scritto un battito nuovo della sessione, ma la sua attesa è armata male ($misarmed). La sessione $SESSION è aperta: non è un ruolo senza battito, è l'attesa da riarmare."
        elif [ "$SAW_BEAT" = 1 ]; then
            headline="la sessione $SESSION è aperta e il $ROLE ha scritto il primo battito ($BEAT_NAME), ma l'attesa del $ROLE non è viva entro ${STARTUP_TIMEOUT}s dall'avvio."
        elif [ "$SAW_FOREIGN_BEAT" = 1 ]; then
            headline="il $ROLE non ha scritto un primo battito attribuibile alla nuova sessione $SESSION ($BEAT_NAME) entro ${STARTUP_TIMEOUT}s dall'avvio (rilevato solo un battito senza identificativo della nuova sessione o di un avvio precedente): la sessione $SESSION è aperta, ma il ruolo non è partito."
        else
            headline="il $ROLE non ha scritto il primo battito ($BEAT_NAME) entro ${STARTUP_TIMEOUT}s dall'avvio: la sessione $SESSION è aperta, ma il ruolo non è partito."
        fi
    fi
    if helper_out=$(ops_role_helpers_ready "$ROLE" "$ROLE_USER" 0 "$TOKEN_CLONE"); then
        helper_todo=''
    else
        helper_todo=$(printf '%s\n' "$helper_out" | grep '^  da fare:' || true)
    fi
    pane=$("${AS_ROLE[@]}" tmux capture-pane -p -t "=$SESSION:" 2>/dev/null) || pane=''
    # Senza le righe vuote in fondo (un pannello è alto quanto il terminale), le ultime 20.
    pane=$(printf '%s\n' "$pane" | awk '{ line[NR] = $0; if ($0 ~ /[^[:space:]]/) last = NR }
        END { for (i = (last > 20 ? last - 19 : 1); i <= last; i++) print line[i] }')
    # Le righe stampate non aggiungono percorsi dell'host (#583): i valori dell'installazione con i
    # nomi dei parametri (ops_redact_filter, come check-host.sh), ogni altro percorso assoluto di
    # almeno due componenti oscurato, anche dopo i due punti (Config:/percorso), e il percorso di
    # ogni URI file:// (file:///percorso, file://host/percorso). Gli URL di rete restano: dopo
    # «://» viene l'host, non un percorso. Senza la mappa delle sostituzioni, nessuna riga.
    shown=''
    if [ -n "$pane" ]; then
        if map=$(ops_redactions 2>/dev/null) \
            && shown=$(printf '%s\n' "$pane" | ops_redact_filter "$map" 2>/dev/null); then
            shown=$(printf '%s\n' "$shown" | sed -E \
                -e "s#([Ff][Ii][Ll][Ee]://[^/[:space:]\$]*)/[^[:space:],;()<>]*#\\1<percorso dell'host>#g" \
                -e "s#(^|[^[:alnum:]_.~/\$-])/[^[:space:]/,;:()<>]+/[^[:space:],;:()<>]*#\\1<percorso dell'host>#g")
        else
            shown=''
        fi
    fi
    {
        say "$(basename "$0"): $headline"
        if [ -n "$misarmed" ]; then
            say "Attesa armata male: $misarmed. $REARM_HINT"
        fi
        if [ -n "$shown" ]; then
            say "Le ultime righe del pannello:"
            printf '%s\n' "$shown" | sed 's/^/    | /'
        elif [ -n "$pane" ]; then
            say "Le righe del pannello non si mostrano: la mappa delle sostituzioni dei percorsi dell'host non si costruisce (#583)."
        else
            say "Il pannello della sessione è vuoto."
        fi
        if [ -n "$helper_todo" ]; then
            say "Errore di accesso agli helper del $ROLE ($ROLE_USER):"
            printf '%s\n' "$helper_todo"
        fi
        if [[ ${pane,,} =~ (quick\ safety\ check|one\ you\ trust|trust\ this\ folder|trust\ the\ files|do\ you\ trust) ]]; then
            say "La CLI è ferma sulla domanda di fiducia della cartella di lavoro: entrare nella sessione e confermare la fiducia nella directory del ruolo."
            if [[ $pane == *'No, exit'* ]]; then
                say "Attenzione: l'opzione preselezionata è «No, exit»: un Invio senza scegliere l'altra chiude la sessione."
            else
                say "Attenzione: leggere l'opzione preselezionata prima di premere Invio."
            fi
        else
            say "Entrare nella sessione per vedere dove la CLI si è fermata (una sua domanda, un errore, il runbook non avviato)."
        fi
        say "Per entrarci: $ATTACH (Ctrl-b d per uscire lasciandola aperta). Per chiuderla: sudo -u $ROLE_USER -H tmux kill-session -t =$SESSION"
    } >&2
    exit 1
}

# verify_post_turn_delivery: con --verify-delivery (#1101), dopo che sessione aperta e attesa
# viva sono confermate, attende la fine del turno iniziale (pannello libero con lock dell'attesa
# ancora vivo), invia una sonda nella casella del supervisore e attende un'evidenza di consegna
# correlata alla sonda (heartbeat/ROLE.delivery-ok con probe=<nome> dopo la pubblicazione),
# archiviazione del messaggio e riarmo dell'attesa con lock vivo.
verify_post_turn_delivery() {
    local inbox=$COORDINATION_DIR/to-$ROLE tmp probe probe_name probe_at
    local beat_before rest_before delivery_ok_before session_mark_before
    local d_fail='' d_why='' d_ok='' ok_at='' ok_mode='' ok_tag='' busy=''
    local at='' period='' id saw_delivery=0 delivered_at=0 probe_gone=0
    [ -d "$inbox" ] && [ -w "$inbox" ] \
        || startup_failed "sessione $SESSION aperta e attesa viva, ma la casella del $ROLE non è scrivibile per la verifica della consegna."
    # Attende la fine del turno iniziale (pannello libero con lock dell'attesa ancora vivo) prima
    # di pubblicare la sonda, così la sonda non può essere presa in carico nel turno iniziale.
    while :; do
        if ! "${AS_ROLE[@]}" tmux has-session -t "=$SESSION" >/dev/null 2>&1; then
            die "la sessione $SESSION si è chiusa prima della verifica della consegna del $ROLE"
        fi
        if d_fail=$(ops_delivery_failed "$ROLE") && [ "${d_fail%% *}" -ge "$STARTED" ]; then
            startup_failed "sessione $SESSION aperta e attesa avviata, ma la consegna della sveglia non è riuscita (${d_fail#* })."
        fi
        report_misarmed
        if ! busy=$(ops_pane_busy_reason "$SESSION" "${AS_ROLE[@]}"); then
            if ops_lock_held "$BEAT_FILE.lock" || ops_lock_held "$REST_FILE.lock"; then
                break
            fi
            if [ "$(date +%s)" -ge "$DEADLINE" ]; then
                startup_failed "sessione $SESSION aperta e turno iniziale terminato, ma l'attesa del $ROLE non è viva entro ${STARTUP_TIMEOUT}s."
            fi
        elif [ "$(date +%s)" -ge "$DEADLINE" ]; then
            startup_failed "sessione $SESSION aperta e attesa viva, ma il turno iniziale è ancora occupato ($busy) entro ${STARTUP_TIMEOUT}s."
        fi
        sleep 0.2
    done
    beat_before=$(signal_id "$BEAT_FILE")
    rest_before=$(signal_id "$REST_FILE")
    delivery_ok_before=$(signal_id "$BEAT_FILE.delivery-ok")
    session_mark_before=$(signal_id "$SESSION_MARK_FILE")
    probe_at=$(date +%s)
    tmp=$(mktemp "$inbox/.tmp-probe-XXXXXX") \
        || startup_failed "sessione $SESSION aperta e attesa viva, ma non scrivo la sonda di verifica della consegna."
    probe_name="$(date -u +%Y%m%dT%H%M%SZ)-startup-probe-${tmp##*.tmp-probe-}.txt"
    probe="$inbox/$probe_name"
    if ! { printf 'Da: root (verifica avvio start-role.sh), progetto %s\n\nVerifica consegna sveglia dopo la fine del turno (#1101): archivia questo messaggio con mailbox.sh done %s e riarma %s.\n' \
        "$REPO" "$probe_name" "$WAKE_CMD" >"$tmp" \
        && chmod 640 "$tmp" && mv -f "$tmp" "$probe"; }; then
        rm -f "$tmp"
        startup_failed "sessione $SESSION aperta e attesa viva, ma non pubblico la sonda di verifica della consegna."
    fi
    say "  attesa viva; verifico la consegna di una sveglia dopo il turno (--verify-delivery)"
    while :; do
        if ! "${AS_ROLE[@]}" tmux has-session -t "=$SESSION" >/dev/null 2>&1; then
            rm -f "$probe" 2>/dev/null || true
            die "la sessione $SESSION si è chiusa durante la verifica della consegna del $ROLE"
        fi
        if d_fail=$(ops_delivery_failed "$ROLE") && [ "${d_fail%% *}" -ge "$probe_at" ]; then
            d_why=${d_fail#* }
            rm -f "$probe" 2>/dev/null || true
            startup_failed "sessione $SESSION aperta e attesa avviata, ma la consegna della sveglia non è riuscita ($d_why)."
        fi
        report_misarmed
        if [ "$saw_delivery" = 0 ]; then
            id=$(signal_id "$BEAT_FILE.delivery-ok")
            if [ -n "$id" ] && [ "$id" != "$delivery_ok_before" ] \
                && d_ok=$(ops_delivery_ok "$ROLE"); then
                read -r ok_at ok_mode ok_tag _ <<<"$d_ok"
                if [ "$ok_at" -ge "$probe_at" ] && [ "$ok_tag" = "probe=$probe_name" ]; then
                    if { [ "$CLI" = codex ] && [ "$ok_mode" = tmux ]; } \
                        || { [ "$CLI" != codex ] && [[ $ok_mode =~ ^(stdout|tmux)$ ]]; }; then
                        saw_delivery=1
                        delivered_at=$ok_at
                    fi
                fi
            fi
        fi
        if [ "$saw_delivery" = 1 ] && [ ! -e "$probe" ] && [ ! -f "$BEAT_FILE.delivered" ]; then
            id=$(signal_id "$BEAT_FILE")
            if [ -n "$id" ] && [ "$id" != "$beat_before" ] && [ -f "$BEAT_FILE" ] \
                && read -r at period <"$BEAT_FILE" 2>/dev/null \
                && [[ $at =~ ^[0-9]{1,12}$ ]] && [ "$at" -ge "$delivered_at" ] \
                && beat_attributable "$delivered_at" "$session_mark_before" \
                && ops_lock_held "$BEAT_FILE.lock"; then
                return 0
            fi
            id=$(signal_id "$REST_FILE")
            if [ -n "$id" ] && [ "$id" != "$rest_before" ] \
                && at=$(ops_rest_start "$ROLE") && [ "$at" -ge "$delivered_at" ] \
                && beat_attributable "$delivered_at" "$session_mark_before" \
                && ops_lock_held "$REST_FILE.lock"; then
                return 0
            fi
        fi
        if [ "$(date +%s)" -ge "$DEADLINE" ]; then
            probe_gone=0
            [ -e "$probe" ] || probe_gone=1
            rm -f "$probe" 2>/dev/null || true
            if [ "$saw_delivery" = 0 ] && [ "$probe_gone" = 1 ]; then
                startup_failed "sessione $SESSION aperta e attesa viva, ma la sonda è stata rimossa senza alcuna consegna registrata della sveglia (nessun risveglio post-turno dimostrato)."
            fi
            if [ "$saw_delivery" = 1 ] || [ -f "$BEAT_FILE.delivered" ]; then
                startup_failed "sessione $SESSION aperta e attesa viva, ma la verifica della consegna non è stata confermata entro ${STARTUP_TIMEOUT}s (sveglia consegnata ma non riarmata)."
            fi
            startup_failed "sessione $SESSION aperta e attesa viva, ma la verifica della consegna non è riuscita entro ${STARTUP_TIMEOUT}s (sonda non gestita)."
        fi
        sleep 0.2
    done
}

say "  attendo il primo battito del $ROLE ($BEAT_NAME), al più ${STARTUP_TIMEOUT}s (--startup-timeout)"
DEADLINE=$((STARTED + STARTUP_TIMEOUT))
until role_started; do
    "${AS_ROLE[@]}" tmux has-session -t "=$SESSION" >/dev/null 2>&1 \
        || die "la sessione $SESSION si è chiusa prima del primo battito del $ROLE: la CLI è uscita (per esempio con «No, exit» alla domanda di fiducia della cartella). Rilanciare start-role.sh"
    if d_fail=$(ops_delivery_failed "$ROLE") && [ "${d_fail%% *}" -ge "$STARTED" ]; then
        startup_failed "sessione $SESSION aperta, ma la consegna della sveglia non è riuscita (${d_fail#* })."
    fi
    report_misarmed
    [ "$(date +%s)" -lt "$DEADLINE" ] || startup_failed
    sleep 1
done
# Un'attesa con l'identificativo giusto ma, con Codex, in modalità stdout fa partire il ruolo: si
# segnala subito anche quella (#1170).
report_misarmed
if [ "$VERIFY_DELIVERY" = 1 ]; then
    verify_post_turn_delivery
    say "Sessione avviata: sessione $SESSION aperta, attesa viva, consegna riuscita. Per entrarci: $ATTACH"
elif [ "$WAIT_ALIVE" = 1 ]; then
    say "Sessione avviata: il $ROLE ha scritto il primo battito; sessione $SESSION aperta, attesa viva. Per entrarci: $ATTACH"
else
    say "Sessione avviata: il $ROLE ha scritto il primo battito. Per entrarci: $ATTACH"
fi
