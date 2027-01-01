# Migrazione su un'altra macchina

Spostare devloop e il supervisore da una VM vecchia a una nuova. I percorsi sono quelli di
`params.env` (qui con i valori dell'installazione attuale, dal #563: `PROJECT=devloop`, utenti
`devloop`, `devloop-agent`, `supervisor` e `coordinator`, clone in `/home/devloop/devloop`,
`state_dir` = `.devloop`, servizio `devloop@devloop`).

**Percorsi delle sezioni di prima.** Le sezioni dei passi già fatti su questo host, da
[Configurazione di ssdlc nel suo file di progetto](#configurazione-di-ssdlc-nel-suo-file-di-progetto)
a [Rinomina del repository in devloop](#rinomina-del-repository-in-devloop-adr-0007-r3-540),
sono la storia di quei passi e citano i percorsi del loro tempo. Dopo [Percorsi devloop e istanza
devloop@devloop](#percorsi-devloop-e-istanza-devloopdevloop-563) valgono: `/home/devloop/devloop`
al posto di `/home/devloop/ssdlc`, `.devloop` al posto di `.ssdlc/devloop`,
`/home/supervisor/devloop` al posto di `/home/supervisor/ssdlc`, il servizio `devloop@devloop` al
posto di `devloop`, e i nomi con il suffisso `-devloop` per sudoers, casella e copia di root del
coordinatore. Il checkout dell'operatore non cambia.

**Segnaposto dei comandi.** In tutte le sezioni, anche in quelle di prima, `<checkout>` è il
checkout di devloop dell'operatore, di root, da cui gli script di `ops/host/` girano come root;
`<lavoro>` è una directory di root, mode 700, che resta dopo un riavvio, fuori dalle home dei
ruoli, dallo `state_dir` e dai clone, per le copie di sicurezza di un passo e del suo rollback;
`<tmp>` è una directory temporanea di chi esegue i comandi, per i checkout che il passo stesso
crea e toglie. Non sono parametri di `params.env`: al loro posto vanno i percorsi di questo
host, senza spazi, che restano sull'host.

**Regola:** mai due dispatcher attivi sullo stesso repository. Il dispatcher nuovo parte solo
quando quello vecchio è fermo e non ripartirà.

**Un progetto fermo a un tag (#687).** Le sezioni di questo file che si eseguono "per ogni
progetto dell'host" dal checkout dell'operatore su `origin/main` valgono così per i progetti che
seguono `main`, come il repository di devloop. Un progetto con la sorgente a un tag
(`SOURCE_REPO` e `SOURCE_REF`) non le applica da `main`: le applica al tag successivo che le
contiene, con la procedura di [Un progetto con la sorgente a un tag
nuovo](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666), e dal checkout di quel tag. Gli script di
`ops/host/` installano le copie di root di `ops/` dei ruoli dal checkout da cui girano: da `main`,
quel progetto avrebbe il loop del tag con le sveglie dei ruoli di `main`. Per un progetto con
`SOURCE_REPO`, `check-host.sh` avvisa quando il checkout da cui gira non è al tag `SOURCE_REF`.

## Spostare l'installazione su un altro host (#543)

La procedura per l'[agent dell'host](../../docs/devloop/roles/host.md), lanciato dall'operatore
sulla macchina nuova da un checkout di `main` aggiornato, con `ops/params.env` dell'installazione.
Quello che sta solo sull'host (casella, ACL, ruoli) è negli script o in questa sezione: niente si
ricostruisce dalla memoria di una sessione. Le sottosezioni qui sotto ne danno i dettagli; i passi
che chiedono una persona (chiavi, login, token, avvio) li fa l'operatore, e l'agent si ferma e
glieli chiede.

1. **Piattaforma e `sudo`** (#496): sudo 1.9, non sudo-rs (passo 1 di [Ordine](#ordine)).
2. **Utenti**, senza avviare nulla, nell'ordine: `setup-devloop.sh`, `setup-agent-user.sh`,
   `setup-supervisor.sh` e, se c'è il coordinatore, `setup-coordinator.sh`, ciascuno prima con
   `--dry-run` ([ops/README.md](../README.md)). Creano anche il gruppo `devloop-roles` e la
   casella fra supervisore e coordinatore (passo 6).
3. **Fermare devloop sulla macchina vecchia** e disabilitarlo (passo 2 di [Ordine](#ordine)).
4. **`state_dir`**: copiare i file di [Da copiare](#da-copiare), fra cui il **file di progetto**
   (`project.toml`) e l'**overlay** (`config.local.toml`), 600 di `devloop`.
5. **Le ACL dell'overlay e del file di progetto**: i file copiati sono nuovi e non hanno ACL.
   Rieseguire `setup-agent-user.sh` (le chiude a `devloop-agent`), `setup-supervisor.sh` (la
   lettura `u:supervisor:r--`) e, se c'è il coordinatore, `setup-coordinator.sh` (`u:coordinator:r--`
   sull'overlay), come in [ACL dell'overlay e del file di
   progetto](#acl-delloverlay-e-del-file-di-progetto-543).
6. **La casella** (`COORDINATION_DIR`, `/var/lib/devloop-coordination-devloop`): la ricreano vuota
   `setup-supervisor.sh` e `setup-coordinator.sh`. I messaggi non letti della macchina vecchia
   li legge il loro destinatario prima dello spostamento; lo stato del lavoro è su GitHub (il
   diario #76 e le issue), e non si copia.
7. **Chiavi delle GitHub App** in ogni `key_dir`, 600 ([Chiavi delle GitHub
   App](#chiavi-delle-github-app)): passo dell'operatore.
8. **Copie fissate, worktree, servizio e sudoers** come in [Da ricreare](#da-ricreare): il
   primo pin dal clone, l'unità e i sudoers dagli script.
9. **Login delle CLI**, per `devloop-agent`, `supervisor` e `coordinator` ([Da
   ricreare](#da-ricreare)): passi dell'operatore. Nessun token personale per `gh`: i ruoli
   leggono con le loro app (#643).
10. **Verifica finale**: `sudo bash <checkout>/ops/host/check-host.sh`, nessun errore (fra
    l'altro: l'ACL `user:supervisor:r--` sull'overlay e sul file di progetto, la casella e il
    gruppo, il coordinatore e la sua copia, il comando `devloop`), salvo, con il coordinatore
    acceso, `nessuna sessione devloop-coordinator…`: la sessione parte al passo 11, e dopo il
    passo 11 l'errore non c'è più (#751); poi `devloop status` e
    `devloop tick --dry-run`, il comando dell'host
    ([Comando devloop dell'host](#comando-devloop-dellhost-588); [ops/README.md](../README.md#8-verifica)). L'agent riporta all'operatore cosa ha
    eseguito, come quale utente, e il codice di uscita.
11. **Avvio**, dell'operatore: il servizio (`systemctl start devloop@devloop`, ed `enable`), poi le
    sessioni dei ruoli con `ops/host/start-role.sh supervisor` e `coordinator`
    ([ops/README.md](../README.md#i-quattro-ruoli)): ciascuna parte dalla sezione *At startup*
    del suo runbook, rilegge la sua casella, il diario (#76) e il riepilogo (#316), e riprende a
    sorvegliare (il coordinatore con `coordinator-wait.sh`).
12. **La macchina vecchia** come in [Dopo](#dopo).

### Ordine

1. **Preparare la macchina nuova** senza avviare nulla: `setup-devloop.sh`,
   `setup-agent-user.sh`, `setup-supervisor.sh` e, se c'è il coordinatore, `setup-coordinator.sh`
   ([ops/README.md](../README.md)). Il servizio viene installato ma non
   avviato. `sudo` deve essere sudo 1.9, non sudo-rs, il default di Ubuntu, che ignora `sudo -E`
   e farebbe girare gli agent senza l'ambiente che devloop prepara (#496): come root,
   `update-alternatives --set sudo /usr/bin/sudo.ws`, poi `sudo --version | head -n 1` dice
   `Sudo version 1.9…` ([ops/README.md](../README.md#piattaforma-verificata)).
2. **Fermare devloop sulla macchina vecchia** e attendere la fine delle azioni in corso:

   ```bash
   sudo systemctl stop devloop@devloop      # SIGTERM al solo processo principale (KillMode=mixed)
   systemctl is-active devloop@devloop      # "inactive": il loop è uscito
   sudo systemctl disable devloop@devloop   # non deve ripartire a un riavvio della VM vecchia
   ```

   `stop` ritorna quando il loop è uscito: devloop smette di pianificare e aspetta le azioni in
   corso, al più `agent_timeout_seconds` (`TimeoutStopSec=4200`, esteso da devloop finché i turni
   in corso sono entro i loro limiti, #978). Se l'unità non c'è (loop
   avviato a mano), creare il file `STOP` nello `state_dir` e attendere che
   `pgrep -u devloop -af 'm devloop'` non trovi più nulla.
3. **Copiare** i file elencati sotto, conservando proprietario e permessi.
4. **Ricreare** quello che non si copia (sotto).
5. **Verificare** con `sudo bash ops/host/check-host.sh` e `devloop status`, poi **avviare** sulla
   macchina nuova: `sudo systemctl start devloop@devloop` (e `enable`, se deve ripartire al boot).

### Da copiare

Dallo `state_dir` di devloop (`/home/devloop/devloop/.devloop`), come utente `devloop`:

| File | Cos'è |
|---|---|
| `turn-journal.jsonl`, `turn-journal-state.json` | il journal dei turni (#362): intenti ed esiti dei turni, prenotazioni del budget |
| `ledger-open-turns.json` | la traccia dei turni aperti che il journal sostituisce, se c'è ancora |
| `model-unavailability.json` | la memoria dei modelli trovati non disponibili |
| `activity.json` | le azioni del tick in corso, per `status`: dopo un arresto pulito restano quelle interrotte, se ce ne sono |
| `config.local.toml` | l'overlay dell'operatore |
| `project.toml` | il file di progetto di devloop (ADR 0006, R3): senza, devloop non parte |

Per esempio, dalla macchina nuova:

```bash
sudo -u devloop -H rsync -a --chmod=F600 \
    vecchia:/home/devloop/devloop/.devloop/{turn-journal.jsonl,turn-journal-state.json,ledger-open-turns.json,model-unavailability.json,activity.json,config.local.toml,project.toml} \
    /home/devloop/devloop/.devloop/
```

Un file che sulla macchina vecchia non c'è non va creato.

L'overlay e il file di progetto copiati sono file nuovi, senza ACL: dopo la copia si riesegue
`setup-supervisor.sh`, che rimette `u:supervisor:r--` su entrambi, e, se c'è il coordinatore,
`setup-coordinator.sh`, che rimette `u:coordinator:r--` sull'overlay ([ACL dell'overlay e del
file di progetto](#acl-delloverlay-e-del-file-di-progetto-543), #554).

Dal supervisore, come utente `supervisor`:

- la directory degli strumenti e dei file del diario, `~/supervisor`: sono strumenti locali del
  supervisore, non di devloop, e non si installano dal repository. Lo stato del lavoro (cosa è in
  corso, cosa aspetta l'operatore) non sta lì né in un `HANDOFF.md` locale, ma su GitHub, nel
  diario #76 e nelle issue (#543);
- la memoria di Claude Code, `~/.claude/projects/<progetto>/memory`. `<progetto>` è il percorso
  del clone del supervisore con `/` sostituito da `-` (per esempio `-home-supervisor-devloop`): se il
  clone nuovo ha lo stesso percorso il nome resta valido, altrimenti va rinominata.

### Da ricreare

- **Le copie fissate** (`pinned-*` e `current`): non si copiano. Al primo avvio si fa un nuovo pin
  del branch principale, che rifà anche lo smoke test sulla macchina nuova. Lo esegue il devloop
  del clone: il file di progetto e l'overlay copiati sopra si passano prima del comando, come fa
  il launcher (senza file di progetto devloop non parte, ADR 0006, R3):

  ```bash
  sudo -u devloop -H sh -c 'cd ~/devloop && python3 -m devloop \
      --project-config .devloop/project.toml \
      --local-config .devloop/config.local.toml pin origin/main'
  ```

- **I worktree** (`worktrees/`): non si copiano; devloop li ricrea dai branch su GitHub quando
  riprende un'azione.
- **L'utente degli agent** (`devloop-agent`, #415): lo prepara `setup-agent-user.sh`, con le ACL
  sullo `state_dir` e il suo sudoers. Va rieseguito **dopo** la copia dei file dello `state_dir`:
  dà a ogni voce già presente l'ACL che la chiude a `devloop-agent`.
- **I login delle CLI** (`claude`, `codex`, `agy` per `devloop-agent`; `claude` per
  `supervisor`): interattivi, uno per CLI ([ops/README.md](../README.md#5-utente-degli-agent-e-cli)).
  Per `devloop-agent` fra `setup-agent-user.sh --unseal` e una nuova esecuzione dello script
  senza, che rende di root istruzioni, configurazione e binari delle CLI (#438).
- **Nessun token personale** del supervisore né del coordinatore: dal #643 leggono GitHub con le
  loro app ([ops/github/tokens.md](../github/tokens.md)). Un token di sola lettura rimasto dalla
  macchina vecchia si revoca.
- **Il servizio**: lo installa `setup-devloop.sh`, con `PROJECT` l'unità template
  `ops/host/devloop@.service` e la drop-in della sua istanza (`devloop@devloop`); non si copia
  l'unità della macchina vecchia.
- **Il sudoers del supervisore**: lo installa `setup-supervisor.sh`.
- **La casella fra supervisore e coordinatore** (#543): il gruppo `devloop-roles` e
  `COORDINATION_DIR` (`/var/lib/devloop-coordination-devloop`) con `to-coordinator/`, `to-supervisor/` e le loro `done/`, di
  root, del gruppo, 2770; la creano `setup-supervisor.sh` e `setup-coordinator.sh`. Non si copia.
- **Il coordinatore**, se c'è (#530): utente, copia di root di `check-host.sh` e della sveglia
  `coordinator-wait.sh`, e sudoers in sola lettura li installa `setup-coordinator.sh`
  ([Utente del coordinatore](#utente-del-coordinatore-530)); la CLI del suo agent, il login e la
  chiave della sua app si rifanno a mano.
- **Le sessioni dei ruoli**: si avviano con `ops/host/start-role.sh supervisor` e `coordinator`
  ([ops/README.md](../README.md#i-quattro-ruoli)), che passa a ciascuna il suo runbook e i
  valori della casella; non si copia nessun file di stato delle sessioni.

### Chiavi delle GitHub App

Due modi:

- **meglio:** generare chiavi nuove dalle impostazioni di ciascuna app (*Settings → Developer
  settings → GitHub Apps → \<app\> → Generate a private key*), metterle nella `key_dir` della
  macchina nuova (mode 600) e, quando la macchina nuova funziona, **revocare** le vecchie dalla
  stessa pagina (*Delete* accanto alla chiave). devloop usa la chiave più recente di ogni app;
- **altrimenti:** trasferire le chiavi esistenti su un canale sicuro (per esempio `scp` fra le due
  macchine, mai via email, chat o repository), con mode 600 all'arrivo, e cancellarle dalla
  macchina vecchia quando non serve più.

In entrambi i casi: in `key_dir` di `devloop` le chiavi delle app che usa il dispatcher; in quella
del supervisore solo la chiave `supervisor` e, finché P5-4 non è attivo, `claude-agent`.
`check-host.sh` lo verifica.

### Dopo

- La macchina vecchia: servizio disabilitato, chiavi e token revocati o cancellati, login delle
  CLI chiusi, sessioni dei ruoli chiuse.
- Se cambia l'host, cambia anche il nome suggerito del token del supervisore: rinominarlo.

## ACL dell'overlay e del file di progetto (#543)

Il supervisore legge l'overlay (`<state_dir>/config.local.toml`: `scripts/supervisor-token.py` ne
legge `repo` e `[apps.supervisor]`) e il file di progetto (`<state_dir>/project.toml`) con
un'ACL di sola lettura, `u:supervisor:r--`, che mette `setup-supervisor.sh`; il coordinatore
l'overlay con `u:coordinator:r--`, che mette `setup-coordinator.sh`. I due file sono
dell'operatore, 600 di `devloop`; `devloop-agent` non li legge.

**Sostituire uno dei due file cancella le ACL.** Un `install -m 600`, un `cp` senza `-p`, un
`rsync` o un editor che scrive un file nuovo al posto di quello vecchio lasciano un file senza
ACL. Il 21/11/2026 la sostituzione dell'overlay della migrazione di #510 ha cancellato così
`user:supervisor:r--`: l'app del supervisore non firmava più, e nessun controllo se n'è
accorto. Da #543 `check-host.sh` lo segnala come errore (`ERRORE: manca l'ACL u:supervisor:r--
su …`).

Per rimetterle, come root, dal checkout dell'operatore aggiornato (`<checkout>`), dopo
**ogni** sostituzione di uno dei due file:

```bash
sudo bash <checkout>/ops/host/setup-supervisor.sh --dry-run
sudo bash <checkout>/ops/host/setup-supervisor.sh
sudo bash <checkout>/ops/host/setup-coordinator.sh    # se c'è il coordinatore
sudo bash <checkout>/ops/host/check-host.sh --no-apps
```

Il primo rimette `u:supervisor:r--` sull'overlay e sul file di progetto, il secondo
`u:coordinator:r--` sull'overlay; ciascuno solo se manca, e riduce a `r--` un'ACL più ampia.
`check-host.sh` non deve dare errori nei passi `Lettura dell'overlay e del file di progetto per
supervisor (#543)` e `Coordinatore coordinator`, e deve trovare che `devloop-agent` non legge
nessuno dei due. Le copie di sicurezza (`install … config.local.toml.prima-…`) sono file nuovi e
non toccano l'originale.

## Casella fra i ruoli e sveglia del coordinatore (#543)

Il passo sull'host di #543, su un host già attivo, a loop attivo: non tocca devloop né la copia
fissata. Porta nel repository la casella fra supervisore e coordinatore, la lettura dell'overlay e
del file di progetto per il supervisore, e la sveglia del coordinatore, che prima esistevano solo
sull'host ([ops/README.md](../README.md#i-quattro-ruoli)).

Prima, **il coordinatore** (non l'agent dell'host, che non legge i messaggi degli agent): legge
i file `to-coordinator` e `to-supervisor` della casella di prima
(`/var/lib/devloop-coordination/`, file al posto delle directory, `root:supervisor` 2770) e ne
riporta ciò che serve ancora nel diario #76, in un'issue o, dopo il passo, come messaggio nella
casella nuova; trasferisce lo stato di `HANDOFF.md` del supervisore nel diario #76 e nelle issue.
Poi dice all'operatore che il passo si può fare.

Come root, **dal checkout dell'operatore** (`<checkout>`), aggiornato come al passo 1 di
[Utente del coordinatore](#utente-del-coordinatore-530):

1. mettere da parte i file della casella di prima, che `setup-supervisor.sh` non sostituisce (si
   ferma con `… non è una directory: la casella di prima va spostata`):

   ```bash
   cd /var/lib/devloop-coordination
   for f in to-coordinator to-supervisor; do test -f "$f" && mv "$f" "$f.prima-543"; done
   ```

2. il supervisore: il gruppo `devloop-roles` con dentro `supervisor`, la casella (`root:devloop-roles`,
   2770, con `to-coordinator/`, `to-supervisor/` e le loro `done/`) e l'ACL `u:supervisor:r--`
   sull'overlay e sul file di progetto:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh
   ```

3. il coordinatore, se c'è: `coordinator` nel gruppo, la copia di root aggiornata con
   `coordinator-wait.sh`, e il sudoers con la riga di `devloop-pinned watch` della sveglia:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh
   ```

4. verificare: `sudo bash <checkout>/ops/host/check-host.sh --no-apps`, nessun errore nei
   passi `Lettura dell'overlay e del file di progetto per supervisor (#543)`, `Casella fra
   supervisore e coordinatore` e `Coordinatore coordinator`; poi, come `coordinator`, il suo
   sudoers ammette la sveglia:

   ```bash
   sudo -u coordinator -H sudo -n -l
   ```

5. chiudere le sessioni di supervisore e coordinatore e riavviarle con `ops/host/start-role.sh`
   (passo dell'operatore): l'appartenenza al gruppo vale dalla sessione nuova, che parte dalla
   sezione *At startup* del suo runbook. La sveglia di prima, una copia di `coordinator-wait.sh`
   fuori dal repository, nella home di root, non serve più: il coordinatore usa
   `/usr/local/lib/devloop-coordinator/host/coordinator-wait.sh`. Rimuoverla:
   `rm <sveglia di prima>`, con il suo percorso sull'host. I file `*.prima-543` si rimuovono quando il
   coordinatore dice che il loro contenuto è stato riportato.

Il `HANDOFF.md` locale del supervisore non serve più: le istruzioni sono nei runbook, lo stato
su GitHub.

**Rollback.** Come root: `gpasswd -d supervisor devloop-roles` e `gpasswd -d coordinator
devloop-roles`, `rm -r /var/lib/devloop-coordination/to-coordinator
/var/lib/devloop-coordination/to-supervisor`, `chgrp supervisor /var/lib/devloop-coordination`,
poi i file `*.prima-543` al loro posto con `mv`, e
`setup-coordinator.sh` dal checkout della versione di prima, che rimette copia e sudoers di
prima. L'ACL `u:supervisor:r--` sui due file resta: è quella che serviva già.

## Risveglio dei ruoli e watchdog dei ruoli (#602)

Il passo sull'host di #602, su un host già attivo, a loop attivo: non tocca devloop né la copia
fissata. Porta il risveglio dei ruoli (`ops/host/role-wait.sh`) al supervisore, con la sua copia
di root, i battiti nella casella e il watchdog dei ruoli, il timer
`devloop-role-watchdog@<progetto>` ([ops/README.md](../README.md#10-coordinatore-facoltativo),
"Watchdog dei ruoli"). Nei comandi, `<checkout>` è il checkout dell'operatore e `<progetto>` il
`PROJECT` del file di parametri (`_default` senza `PROJECT`); `$COORDINATOR_USER`,
`$COORDINATION_GROUP` e `$WATCHDOG_USER` sono i valori del file di parametri o i loro default
(`ops/params.env.example`). Per un altro progetto dello stesso host si ripete il passo con il suo
file di parametri (`--params`).

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`):

1. **I parametri.** Nessun parametro nuovo è obbligatorio: `SUPERVISOR_OPS_DIR`,
   `WATCHDOG_OPS_DIR` e `WATCHDOG_USER` hanno default per progetto (`ops/params.env.example`).
   Il periodo del risveglio è ora di un'ora per entrambi i ruoli (`ROLE_WAIT_PERIOD`): se il file
   di parametri scrive `COORDINATOR_WAIT_PERIOD`, il coordinatore tiene quel valore; per l'ora
   della decisione si toglie la riga.

   ```bash
   grep -n '^COORDINATOR_WAIT_PERIOD=' <checkout>/ops/params.env
   ```

2. **Il supervisore**: la directory `heartbeat/` della casella, la copia di root di
   `role-wait.sh` e le unità template del watchdog; con il coordinatore del progetto (l'overlay lo
   dichiara), anche l'istanza:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh
   ```

3. **Il coordinatore**, se c'è: la copia di root aggiornata, con `role-wait.sh`, e l'istanza del
   watchdog, cioè l'utente `$WATCHDOG_USER` (fuori dal gruppo `$COORDINATION_GROUP`), le sue ACL
   sulla casella del progetto, la copia di root del watchdog, le drop-in di
   `devloop-role-watchdog@<progetto>` e `devloop-role-watchdog-failed@<progetto>`, e il timer
   abilitato e avviato:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh
   ```

4. **Verificare**: nessun errore nei passi `Casella fra supervisore e coordinatore`, `Risveglio del
   supervisore` e `Watchdog dei ruoli`; il timer attivo, con il prossimo controllo entro 10
   minuti:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --no-apps
   systemctl list-timers 'devloop-role-watchdog@*'
   ```

5. **Riavviare le sessioni** di supervisore e coordinatore con `ops/host/start-role.sh` (passo
   dell'operatore), prima del primo controllo del watchdog: il primo messaggio dà a ciascun ruolo
   il comando di risveglio suo e dell'altro, e la sezione *Watching* del runbook lo avvia. La
   sveglia di prima del coordinatore si ferma con
   `pkill -u "$COORDINATOR_USER" -f coordinator-wait.sh`. Dopo il primo controllo, il journal dice
   lo stato dei due ruoli:

   ```bash
   journalctl -u devloop-role-watchdog@<progetto> -n 20 --no-pager
   ```

   La riga `supervisore ok (…), coordinatore ok (…)` dice che i battiti arrivano. Un messaggio del
   watchdog arrivato prima del riavvio lo leggono i ruoli all'avvio, e lo spostano in `done/`.

**Rollback**: `systemctl disable --now devloop-role-watchdog@<progetto>.timer` ferma il watchdog;
i ruoli tornano alla sveglia di prima con `coordinator-wait.sh`, che resta lo stesso comando.

## Cartella to-operator della casella (#663)

Il passo sull'host di #663, su un host con supervisore e coordinatore già installati: non tocca
devloop né i ruoli. Aggiunge alla casella di ogni progetto (`COORDINATION_DIR`) la cartella
`to-operator/` con la sua `done/`, di root, del gruppo `$COORDINATION_GROUP`, 2770 come le altre
cartelle della casella. I ruoli ci lasciano le comunicazioni per l'operatore che non vanno su
GitHub: il coordinatore quelle che prima lasciava nel riepilogo della sua sessione, il supervisore
solo nei casi in cui scrive all'operatore direttamente (i runbook del
[coordinatore](../../docs/devloop/roles/coordinator.md#the-operators-folder-663) e del
[supervisore](../../docs/devloop/roles/supervisor.md#channel-with-the-coordinator)). Finché la
cartella manca, `check-host.sh` la segnala come errore. Nei comandi, `<checkout>` è il checkout
dell'operatore e `<parametri>` il file di parametri del progetto; `$COORDINATION_DIR` e
`$COORDINATION_GROUP` sono i valori di quel file o i loro default (`ops/params.env.example`).

Il codice di devloop non ne ha bisogno, ma devloop mergia la PR di #663 come le altre e non fa il
pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano dopo il
passo ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #663), **per ogni progetto
dell'host** con supervisore o coordinatore (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **la cartella**, prima con `--dry-run`: le azioni nuove sono le due `install -d -m 2770 -o root
   -g $COORDINATION_GROUP` di `$COORDINATION_DIR/to-operator` e `$COORDINATION_DIR/to-operator/done`.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si
   ferma e si chiede all'operatore. Lo script del supervisore crea la cartella, quello del
   coordinatore, se c'è, la trova già:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

2. **la verifica**: nessun `ERRORE` nel passo `Casella fra supervisore e coordinatore`, con le
   righe `ok: …/to-operator: 2770, gruppo …` e `ok: …/to-operator/done: 2770, gruppo …`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

3. **le sessioni dei ruoli**: chiuderle e riavviarle con `ops/host/start-role.sh` (passo
   dell'operatore), perché leggano il runbook che descrive `to-operator/`;

4. **il pin a mano**, a loop fermo, del commit di #663 o di uno successivo, come utente
   `DEVLOOP_USER`, poi l'avvio: `systemctl stop <SERVICE_NAME>`, `devloop pin origin/main` (con
   più progetti `devloop --project <progetto> pin origin/main`), `systemctl start
   <SERVICE_NAME>`. Il pin a mano fa riprendere il pin automatico.

**Leggere i messaggi.** L'operatore li legge dalla sua shell, come root, in
`$COORDINATION_DIR/to-operator/` (un file per messaggio, con la data e l'ora UTC nel nome), poi li
sposta in `to-operator/done/` o li rimuove. Nessun ruolo legge quella cartella, e il risveglio dei
ruoli non la guarda.

**Rollback**: dopo aver letto i messaggi rimasti, `rm -r $COORDINATION_DIR/to-operator`; i ruoli
tornano a lasciare le comunicazioni per l'operatore nel riepilogo della sessione con il runbook di
prima.

## Sveglia del coordinatore sulle risposte dell'operatore (#676)

Il passo sull'host di #676, su un host con il coordinatore già installato. Con #676 `devloop
watch` scrive `operator reply`, al posto di `operator comment`, per un commento che l'operatore
scrive di persona quando la sua prima riga è un comando `/devloop` o quando l'issue o la PR è in
`agent:needs-operator`; la sveglia dei ruoli (`ops/host/role-wait.sh --role coordinator`) esce
anche su quella riga ([runbook del
coordinatore](../../docs/devloop/roles/coordinator.md#watching)). La sveglia gira dalla copia di
root di `ops/` del coordinatore: finché resta quella di prima, il coordinatore vede le risposte
dell'operatore solo al controllo periodico o con un messaggio nella casella. Il supervisore si
sveglia su ogni evento e non cambia, ma la sua copia di root di `role-wait.sh` si aggiorna
anche lei, perché `check-host.sh` non la segnali diversa da quella del checkout. Nei comandi,
`<checkout>` è il checkout dell'operatore e `<parametri>` il file di parametri del progetto.

L'ordine fra pin e copie non conta: la copia fissata di prima non scrive `operator reply`, e la
sveglia di prima non la aspetta (il supervisore, con la copia nuova di devloop, la riceve come
ogni altro evento). devloop mergia la PR di #676 come le altre, ma non fa il pin automatico di
quel commit né dei successivi finché l'operatore non fa il pin a mano dopo il passo ([Ogni
cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #676), **per ogni progetto
dell'host** con supervisore o coordinatore (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **le copie di root**, prima con `--dry-run`: le azioni nuove sono solo l'aggiornamento delle
   copie di root di `ops/` (con `host/role-wait.sh`). Un'altra azione che il passo non spiega
   vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore. Lo
   script del coordinatore si esegue solo se il progetto ha il coordinatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

2. **la verifica**: nessun `ERRORE` nei passi `Risveglio del supervisore` e del coordinatore:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

3. **il pin a mano**, a loop fermo, del commit di #676 o di uno successivo, come utente
   `DEVLOOP_USER`, poi l'avvio: `systemctl stop <SERVICE_NAME>`, `devloop pin origin/main` (con
   più progetti `devloop --project <progetto> pin origin/main`), `systemctl start
   <SERVICE_NAME>`. Il pin a mano fa riprendere il pin automatico;

4. **le sessioni dei ruoli**: non serve riavviarle per la sveglia, che ogni risveglio rilancia
   dalla copia di root; il coordinatore legge però la parte nuova del suo runbook solo da una
   sessione nuova, che l'operatore avvia quando vuole con `ops/host/start-role.sh`.

**Rollback**: i passi 1 e 2 dal checkout della versione di prima rimettono la sveglia di prima;
il pin a mano della copia di prima, a loop fermo, rimette `operator comment` su ogni commento
dell'operatore.

## Risveglio dei ruoli senza la routine (#682)

Il passo sull'host di #682, su un host con il supervisore o il coordinatore già installati. Con
#682 `devloop watch` segna, per l'autore che verifica, i commenti delle app di ruolo
(`supervisor comment` con `[roles.supervisor]` come tabella, `coordinator comment` con
`[roles.coordinator]`) e l'archivio del riepilogo giornaliero scritto dal dispatcher (`report`);
la sveglia dei ruoli (`ops/host/role-wait.sh`) non esce più su quelle righe quando sono i
commenti del ruolo stesso, il diario dell'altro ruolo sull'issue degli allarmi o il riepilogo
([runbook del supervisore](../../docs/devloop/roles/supervisor.md#watching), [del
coordinatore](../../docs/devloop/roles/coordinator.md#watching)). La sveglia gira dalle copie di
root di `ops/` dei ruoli: finché restano quelle di prima, il supervisore si sveglia ancora sulla
routine. Nei comandi, `<checkout>` è il checkout dell'operatore e `<parametri>` il file di
parametri del progetto.

L'ordine fra pin e copie non conta: la sveglia nuova con la copia fissata di prima non salta
niente (quella copia non scrive le righe nuove), e la sveglia di prima con la copia fissata nuova
sveglia il supervisore su ogni riga, come prima, e il coordinatore solo sui commenti dell'issue
degli allarmi che non sono dei ruoli né il riepilogo. devloop mergia la PR di #682 come le altre,
ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a
mano dopo il passo ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #682), **per ogni progetto
dell'host** con supervisore o coordinatore (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **le copie di root**, prima con `--dry-run`: le azioni nuove sono solo l'aggiornamento delle
   copie di root di `ops/` (con `host/role-wait.sh`). Un'altra azione che il passo non spiega
   vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore. Lo
   script del coordinatore si esegue solo se il progetto ha il coordinatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

2. **la verifica**: nessun `ERRORE` nei passi `Risveglio del supervisore` e del coordinatore:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

3. **il pin a mano**, a loop fermo, del commit di #682 o di uno successivo, come utente
   `DEVLOOP_USER`, poi l'avvio: `systemctl stop <SERVICE_NAME>`, `devloop pin origin/main` (con
   più progetti `devloop --project <progetto> pin origin/main`), `systemctl start
   <SERVICE_NAME>`. Il pin a mano fa riprendere il pin automatico;

4. **le sessioni dei ruoli**: non serve riavviarle per la sveglia, che ogni risveglio rilancia
   dalla copia di root; i ruoli leggono però la parte nuova del loro runbook solo da una sessione
   nuova, che l'operatore avvia quando vuole con `ops/host/start-role.sh`.

**Rollback**: i passi 1 e 2 dal checkout della versione di prima rimettono la sveglia di prima;
il pin a mano della copia di prima, a loop fermo, rimette `comment` sui commenti delle app di
ruolo e sull'archivio del riepilogo.

## Il flusso degli eventi per le sveglie dei ruoli (#683)

Il passo sull'host di #683, su un host con il supervisore o il coordinatore già installati. Con
#683 GitHub lo legge solo `devloop run`, che scrive gli eventi nel flusso degli eventi dello
`state_dir` (`<state_dir>/events/`, [reference](../../docs/devloop/reference.md#the-stream-of-the-events));
la sveglia dei ruoli (`ops/host/role-wait.sh`) lo legge come utente del ruolo, con un'ACL di sola
lettura, e non esegue più `devloop-pinned watch` come `DEVLOOP_USER`: la regola dei sudoers dei
ruoli per `watch` si toglie ([ops/README.md](../README.md#10-coordinatore-facoltativo), "Il
flusso degli eventi"). Servono quindi la copia fissata nuova (che scrive il flusso), le ACL dei
ruoli sul flusso, i sudoers nuovi e le copie di root nuove di `ops/` (con `host/role-wait.sh` e
`lib.sh`). Nei comandi, `<checkout>` è il checkout dell'operatore e `<parametri>` il file di
parametri del progetto.

L'ordine conta: prima il pin, così il flusso esiste e si scrive quando arrivano le sveglie nuove;
poi le copie, le ACL e i sudoers. Fino al passo 2 le sveglie di prima leggono GitHub con il
`watch` dei sudoers di prima, come sempre. devloop mergia la PR di #683 come le altre, ma non fa
il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui il pin a mano è il
passo 1.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #683), **per ogni progetto
dell'host** con supervisore o coordinatore (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il pin a mano**, a loop fermo, del commit di #683 o di uno successivo, come utente
   `DEVLOOP_USER`, poi l'avvio: `systemctl stop <SERVICE_NAME>`, `devloop pin origin/main` (con
   più progetti `devloop --project <progetto> pin origin/main`), `systemctl start
   <SERVICE_NAME>`. Il pin a mano fa riprendere il pin automatico. Entro un minuto dall'avvio
   `devloop run` crea `<state_dir>/events/` (di `DEVLOOP_USER`, 750) con `id` e `alive`;

2. **le ACL, i sudoers e le copie di root**, prima con `--dry-run`: le azioni nuove sono solo
   l'ACL `u:<ruolo>:r-x,d:u:<ruolo>:r--` su `<state_dir>/events` e `u:<ruolo>:r--` sui suoi
   file, il sudoers del ruolo senza la riga di `devloop-pinned watch`, e l'aggiornamento delle
   copie di root di `ops/` (con `host/role-wait.sh` e `lib.sh`). Un'altra azione che il passo non
   spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede
   all'operatore. Lo script del coordinatore si esegue solo se il progetto ha il coordinatore. Con
   un insieme di app condiviso (#643) l'utente di un ruolo riceve l'ACL sul flusso di ciascun
   progetto dall'esecuzione per quel progetto:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

   Una sveglia di prima che gira in quel momento esce con `errore:` al suo giro successivo (il
   sudoers non ha più `watch`): il ruolo la riavvia, dalla copia nuova. Un giro di `devloop watch`
   di prima ancora in corso finisce da sé, entro 300 secondi;

3. **la verifica**: nessun `ERRORE` nei passi `Flusso degli eventi`, `Risveglio del supervisore`
   e del coordinatore, e la riga `non ha la regola dei sudoers per devloop-pinned watch` per ogni
   sudoers dei ruoli:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

4. **il file di stato di prima** del watch del coordinatore, `<state_dir>/coordinator-watch-state.json`,
   non serve più: lo si può togliere, come `DEVLOOP_USER`. `<state_dir>/watch-state.json` resta:
   è il file di stato di `devloop watch` interattivo;

5. **le sessioni dei ruoli**: non serve riavviarle per la sveglia, che ogni risveglio rilancia
   dalla copia di root. Al primo risveglio dalla copia nuova ciascun ruolo crea la sua base alla
   fine del flusso (`flusso: base …`): ciò che è cambiato fra l'ultimo giro di prima e la base lo
   vede al controllo periodico. I ruoli leggono la parte nuova del loro runbook solo da una
   sessione nuova, che l'operatore avvia quando vuole con `ops/host/start-role.sh`.

`EVENTS_STALE_AFTER` (300 secondi per default) si scrive in `params.env` solo per un'altra soglia
del flusso fermo; poi si rieseguono gli script del passo 2, che ne aggiornano la copia.

**Rollback**: il passo 2 dal checkout della versione di prima rimette le sveglie di prima, con
la regola dei sudoers per `devloop-pinned watch`; il pin a mano della copia di prima, a loop
fermo, ferma il flusso, che resta nello `state_dir` senza lettori. Le ACL di sola lettura sul
flusso non danno altro che la lettura del flusso stesso; per toglierle, `setfacl -b
<state_dir>/events` e sui suoi file, come root.

## Il riposo dei ruoli (#684)

Il passo sull'host di #684, su un host con il supervisore e il coordinatore già installati e con
il flusso degli eventi di [#683](#il-flusso-degli-eventi-per-le-sveglie-dei-ruoli-683). Con #684
un ruolo che a fine turno non ha niente da fare entra in riposo (`role-wait.sh --rest`): dichiara
lo stato `$COORDINATION_DIR/rest/<ruolo>`, tiene il lock `rest/<ruolo>.lock` e non scrive
battiti; lo sveglia la sentinella dei ruoli, il servizio `devloop-role-sentinel@<progetto>`
(`ops/host/role-sentinel.sh`), senza modello né chiavi; `devloop run` non avvia un controllo di
prontezza né un'implementazione mentre un ruolo è a riposo, e il watchdog dei ruoli distingue il
riposo dal ruolo fermo ([ops/README.md](../README.md#10-coordinatore-facoltativo), "Il riposo
dei ruoli"; [ADR 0002](../../docs/adr/0002-ruoli-e-responsabilita.md), precisazione del
2026-11-26). Servono quindi:

- la directory `$COORDINATION_DIR/rest/`, di root, del gruppo dei ruoli, 3770;
- l'utente della sentinella (`SENTINEL_USER`, per default `role-sentinel`, con `PROJECT`
  `role-sentinel-<progetto>`), fuori dal gruppo dei ruoli, con le sue ACL: `--x` sulla casella,
  `-wx` su `rest/` (il segnale di risveglio), `r-x` su `to-supervisor/` e `to-coordinator/`, la
  lettura del flusso degli eventi e di `run.log`; le sue unità e la drop-in dell'istanza, il
  servizio abilitato e avviato. L'overlay non lo legge: l'issue degli allarmi la trova nel file
  `alert_issue` del flusso, che `devloop run` scrive al suo avvio dopo il pin (passo 3);
- per il watchdog dei ruoli, `--x` su `rest/`, `rwx` (non più `-wx`) sulle due caselle, per
  l'età dei messaggi di un ruolo a riposo, e la lettura del flusso degli eventi, con la sua unità
  che legge lo `state_dir` (`ProtectHome=read-only`);
- per `DEVLOOP_USER`, `--x` su `$COORDINATION_DIR` e su `rest/`, per leggere lo stato di riposo;
- le copie di root nuove di `ops/` (con `host/role-wait.sh`, `host/role-sentinel.sh`,
  `host/role-watchdog.sh` e `lib.sh`);
- la chiave `rest_dir` di `[run]` nell'overlay del progetto, con il percorso di `rest/`: senza,
  `devloop run` non guarda il riposo dei ruoli e avvia il lavoro come prima.

Nei comandi, `<checkout>` è il checkout dell'operatore e `<parametri>` il file di parametri del
progetto. devloop mergia la PR di #684 come le altre, ma non fa il pin automatico di quel commit
né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3,
che fa il pin prima di scrivere `rest_dir` nell'overlay e avvia il servizio dopo.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #684), **per ogni progetto
dell'host** con supervisore e coordinatore (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano: finché non
   leggono il runbook nuovo usano la sveglia normale;

2. **la casella, gli utenti, le ACL, le unità e le copie di root**, prima con `--dry-run`. Le
   azioni nuove sono quelle elencate sopra; un'altra azione che il passo non spiega vuol dire che
   l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

   Il secondo script trova già fatto ciò che il primo ha fatto;

3. **il pin a mano, l'overlay e l'avvio**, in quest'ordine, con il loop ancora fermo. Il pin si
   fa con l'overlay ancora senza `rest_dir`: il codice fissato prima del pin non conosce la
   chiave, rifiuta le chiavi sconosciute di `[run]` e il pin si fermerebbe con `devloop: invalid
   config: local config: unknown key 'run.rest_dir'`
   ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)):

   1. come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
      `devloop --project <progetto> pin origin/main`). Il pin a mano fa riprendere il pin
      automatico;
   2. come l'operatore (l'overlay è suo), in `[run]` di `<state_dir>/config.local.toml` la riga
      `rest_dir = "<COORDINATION_DIR>/rest"`, con il valore di `COORDINATION_DIR` dei parametri;
      `rest_wake_timeout` (300 secondi per default) solo per un'altra soglia;
   3. `systemctl start <SERVICE_NAME>`, che legge l'overlay con `rest_dir` al suo avvio.

   Per un progetto con `SOURCE_REF`, dalla [sua
   procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666), l'ordine è lo stesso: il pin è il
   suo passo 5, `rest_dir` si scrive al suo passo 6, prima dell'avvio, mai al suo passo 3;

4. **la verifica**: nessun `ERRORE` nei passi `Casella fra supervisore e coordinatore`,
   `Watchdog dei ruoli`, `Sentinella dei ruoli a riposo` e `Flusso degli eventi`, con la riga
   `devloop-role-sentinel@<progetto>.service è attivo`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la prova delle CLI dei ruoli**, una breve per ogni CLI in uso come ruolo (`claude`, `codex`
   o `agy` delle tabelle `[roles.supervisor]` e `[roles.coordinator]`), da una sessione di prova
   avviata con `ops/host/start-role.sh` come per il ruolo: si chiede alla sessione di lanciare in
   background `bash <copia di root>/host/role-wait.sh --role <ruolo> --rest` e di dire che cosa
   stampa quando esce; dopo qualche minuto, come root, un messaggio nella casella del ruolo
   (`<COORDINATION_DIR>/to-<ruolo>/`, con il comando del runbook, "Channel"). La prova riesce se
   la sentinella sveglia il ruolo (la riga `sentinella: casella: …` arriva alla sessione), e se,
   ripresa la sessione dopo averla chiusa con il comando in attesa, la CLI vede ancora l'uscita
   del comando o lo rilancia. Una CLI che non regge l'attesa (il comando esce prima del segnale,
   la sessione non ne vede l'uscita, o la ripresa lo perde) non usa il riposo: l'operatore lo
   scrive nella casella del ruolo, e il ruolo usa la sveglia normale, come prima ([runbook del
   supervisore](../../docs/devloop/roles/supervisor.md#rest), [del
   coordinatore](../../docs/devloop/roles/coordinator.md#rest)). Il messaggio di prova si toglie
   dalla casella;

6. **le sessioni dei ruoli**: leggono la parte nuova del loro runbook solo da una sessione nuova,
   che l'operatore avvia quando vuole con `ops/host/start-role.sh`.

`REST_DAILY_CHECK` (l'ora UTC del controllo giornaliero, 00:30), `REST_WAKE_TIMEOUT` e
`REST_MAILBOX_AGE` (300 secondi) si scrivono in `params.env` solo per altri valori; poi si
rieseguono gli script del passo 2, che ne aggiornano la copia.

**Rollback**: senza `rest_dir` nell'overlay (e un riavvio del servizio) `devloop run` non guarda
più il riposo; per il pin della copia di prima, che rifiuta la chiave, `rest_dir` (e
`rest_wake_timeout`) si toglie **prima** del pin. Un ruolo a riposo si sveglia con un messaggio
nella sua casella finché la sentinella è attiva, e poi usa la sveglia normale. `systemctl disable --now
devloop-role-sentinel@<progetto>.service` ferma la sentinella; il passo 2 dal checkout della
versione di prima rimette le copie e le ACL di prima del watchdog. La directory `rest/` e
l'utente della sentinella restano senza effetto; per toglierli, come root, `rm -r
<COORDINATION_DIR>/rest` e `userdel <SENTINEL_USER>`.

## La pausa dell'operatore (#685)

Il passo sull'host di #685, su un host con il riposo dei ruoli di
[#684](#il-riposo-dei-ruoli-684) già fatto (la directory `rest/`, la sentinella e `rest_dir`
nell'overlay, scritto dopo il pin a mano del passo 3 di #684). Con #685 l'operatore ferma tutto,
anche con issue e PR aperte, con il comando `devloop` dell'host ([#588](#comando-devloop-dellhost-588)): `devloop --project <progetto> pause`
scrive come root la pausa `$COORDINATION_DIR/rest/pause` e ferma il servizio; `resume` la toglie
e riavvia il servizio. In pausa i ruoli aspettano con `role-wait.sh` come a riposo, con il motivo
`pausa`, la sentinella li sveglia solo per un messaggio o un allarme, il watchdog dei ruoli li vede
in pausa e dice una volta il lavoro in attesa, e `devloop run` non parte finché la pausa c'è
([ops/README.md](../README.md#10-coordinatore-facoltativo), "La pausa dell'operatore"; [ADR
0002](../../docs/adr/0002-ruoli-e-responsabilita.md), precisazione del 2026-11-26 sulla pausa).
Servono quindi:

- il file del progetto del comando `devloop` (`$DEVLOOP_PROJECTS_DIR/params-<progetto>.env`) con le
  due righe nuove `SERVICE_NAME` e `COORDINATION_DIR`, e il comando nuovo con `pause` e `resume`:
  senza, `pause` e `resume` si fermano e chiedono di rieseguire `setup-devloop.sh`, e gli altri
  sottocomandi funzionano come prima;
- le copie di root nuove di `ops/` (con `lib.sh`, `host/role-wait.sh`, `host/role-sentinel.sh`,
  `host/role-watchdog.sh` e `host/check-host.sh`), e la sentinella riavviata, che altrimenti gira
  ancora la copia di prima;
- `$COORDINATION_DIR` con lo sticky bit, 3770 invece di 2770: senza, un ruolo, che vi scrive,
  rinominerebbe `rest/` e la pausa sparirebbe dal percorso che devloop e i ruoli leggono. `pause`
  si ferma finché `$COORDINATION_DIR` e `rest/` non hanno lo sticky bit;
- il pin del codice nuovo di devloop, che non parte durante la pausa e scrive nel flusso degli
  eventi la coda dell'ultimo tick (`events/queue`), per il watchdog.

Nessuna chiave nuova dell'overlay, nessuna unità, nessun sudoers e nessuna ACL nuovi: la pausa
vive in `rest/`, che il riposo ha già dato a tutti quelli che la leggono; cambia solo il modo di
`$COORDINATION_DIR`. devloop mergia la PR di
#685 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #685), **per ogni progetto
dell'host** con supervisore e coordinatore, con il suo file di parametri `<parametri>` (uno con
`SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **il comando `devloop` e il file del progetto**, prima con `--dry-run`: le azioni nuove sono la
   riscrittura del file del progetto e del comando. Un'altra azione che il passo non spiega vuol
   dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root di `ops/` e lo sticky bit della casella**, prima con `--dry-run`: le azioni
   nuove sono solo le copie (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`) e,
   su `$COORDINATION_DIR`, `chown root:<COORDINATION_GROUP>` e `chmod 3770`; poi la sentinella
   riavviata sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

   Il secondo script trova già fatto ciò che il primo ha fatto. `<progetto>` è `PROJECT`, o
   `_default` senza `PROJECT`;

4. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE`, nel passo *Comando devloop* le righe `ok: … coincide con
   ops/host/devloop-command` e `… devloop-command-project`, nel passo della casella la riga
   `ok: $COORDINATION_DIR: 3770, gruppo …`, e la riga
   `devloop-role-sentinel@<progetto>.service è attivo`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **le sessioni dei ruoli**: leggono la parte nuova del loro runbook solo da una sessione nuova,
   che l'operatore avvia quando vuole con `ops/host/start-role.sh`. Le loro sveglie già in attesa
   girano la copia di prima finché il ruolo non le rilancia: fino ad allora una pausa ferma il
   servizio, ma non le mette in pausa.

La pausa la apre e la chiude solo l'operatore, di persona: l'agent dell'host non esegue `pause`
né `resume`, nemmeno per provarli. La prova, se l'operatore la vuole: `devloop --project
<progetto> pause`, poi, dopo
qualche minuto, nel journal del watchdog (`journalctl -u devloop-role-watchdog@<progetto>`) la riga
`informazione: … in pausa per ordine dell'operatore dal …` con il lavoro in attesa, e
`check-host.sh` che dice la pausa; poi `devloop --project <progetto> resume`, con il servizio di
nuovo attivo e i ruoli che si svegliano con una riga `ripresa:`.

**Rollback**: senza pausa in corso (`devloop --project <progetto> resume`, se serve), il passo 2 e
il passo 3 dal checkout della versione di prima rimettono il comando, il file del progetto e le
copie di prima, e il pin della versione di prima il codice di prima. Una pausa lasciata da togliere
a mano si toglie come root con `rm <COORDINATION_DIR>/rest/pause`, poi `systemctl start
<SERVICE_NAME>`.

## La manutenzione dell'host (#705)

Il passo sull'host di #705, su un host con la pausa dell'operatore di
[#685](#la-pausa-delloperatore-685) già fatta. Con #705 chi fa un passo sull'host lo apre con
`devloop --project <progetto> maintenance start "<sezioni>"` e lo chiude con `devloop --project
<progetto> maintenance end`, sottocomandi del comando `devloop` dell'host
([#588](#comando-devloop-dellhost-588)): `start` crea come root
`$COORDINATION_DIR/rest/maintenance` e ferma il servizio, `end` la toglie e riavvia il servizio
(salvo una pausa dell'operatore). Mentre la manutenzione c'è, `devloop run` non fa tick e
`devloop pin` si rifiuta, salvo il pin dello stesso comando `devloop` dell'host; i ruoli ricevono
ogni cambio dalla loro sveglia e aspettano in manutenzione, la sentinella li sveglia solo per un
messaggio, il watchdog dei ruoli li vede in manutenzione e alla scadenza lo dice all'operatore
([ops/README.md](../README.md#10-coordinatore-facoltativo), "La manutenzione dell'host"). Servono
quindi:

- il file del progetto del comando `devloop` (`$DEVLOOP_PROJECTS_DIR/params-<progetto>.env`) con le
  tre righe nuove `STATE_PATH` (lo state_dir, con il lock dei pin che `maintenance start` aspetta),
  `MAINTENANCE_TIMEOUT` e `MAINTENANCE_ACK_TIMEOUT`, e il comando nuovo con `maintenance`: senza
  `STATE_PATH` il comando rifiuta `maintenance start`, senza le altre due usa i default (7200 e 300
  secondi), e `check-host.sh` vede il file diverso da quello che `setup-devloop.sh` scrive;
- le due unità nuove dell'avviso della scadenza, comuni ai progetti dell'host,
  `$SYSTEMD_DIR/devloop-maintenance@.service` e `$SYSTEMD_DIR/devloop-maintenance@.timer`, e il
  timer del progetto abilitato, `devloop-maintenance@<progetto>.timer`: ogni 5 minuti, come root,
  `devloop --project <progetto> maintenance expired`, che senza una manutenzione scaduta non fa
  nulla;
- le copie di root nuove di `ops/` (con `lib.sh`, `host/role-wait.sh`, `host/role-sentinel.sh`,
  `host/role-watchdog.sh` e `host/check-host.sh`), e la sentinella riavviata, che altrimenti gira
  ancora la copia di prima;
- il pin del codice nuovo di devloop, che non fa tick e rifiuta il pin durante la manutenzione.

Nessuna chiave nuova dell'overlay: l'ordine pin poi overlay di
[#702](#il-riposo-dei-ruoli-684) vale qui senza il secondo passo. Nessun sudoers e nessuna ACL
nuovi: la manutenzione vive in `rest/`, che il riposo ha già dato a tutti quelli che la leggono, e
l'avviso della scadenza è il timer di root che `setup-devloop.sh` installa e abilita, con il
comando `devloop` dell'host. `MAINTENANCE_TIMEOUT` (la durata, contata dallo stop
del servizio, 7200 secondi) e `MAINTENANCE_ACK_TIMEOUT` (l'attesa delle conferme dei ruoli, 300
secondi) si scrivono in `params.env` solo per altri valori, prima del passo 2. devloop mergia la
PR di #705 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4. Questo passo non usa ancora la
manutenzione: il codice che la rispetta arriva con il suo pin.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #705), **per ogni progetto
dell'host** con supervisore e coordinatore, con il suo file di parametri `<parametri>` (uno con
`SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **il comando `devloop`, il file del progetto e il timer della scadenza**, prima con
   `--dry-run`: le azioni nuove sono la riscrittura del file del progetto e del comando, la
   scrittura di `devloop-maintenance@.service` e `devloop-maintenance@.timer` in `SYSTEMD_DIR`
   (al primo progetto dell'host), con `systemctl daemon-reload`, e `systemctl enable --now
   devloop-maintenance@<progetto>.timer`. Un'altra azione che il passo non spiega vuol dire che
   l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono solo le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`); poi la sentinella riavviata
   sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

   Il secondo script trova già fatto ciò che il primo ha fatto. `<progetto>` è `PROJECT`, o
   `_default` senza `PROJECT`;

4. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE`, nel passo *Comando devloop* le righe `ok: … coincide con
   ops/host/devloop-command` e `… devloop-command-project`, nel passo *Servizio* le righe `ok: …
   coincide con ops/host/devloop-maintenance@.service`, `… devloop-maintenance@.timer` e
   `devloop-maintenance@<progetto>.timer è abilitato`, e la riga
   `devloop-role-sentinel@<progetto>.service è attivo`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **le sessioni dei ruoli**: le loro sveglie già in attesa girano la copia di prima finché il
   ruolo non le rilancia: fino ad allora una manutenzione ferma il servizio, ma non arriva ai
   ruoli. Chi la usa e quando è in [Ogni cambio con un passo
   sull'host](#ogni-cambio-con-un-passo-sullhost) (#706), e i compiti dei ruoli nei loro runbook.

**Un progetto con `SOURCE_REF`** (#687) ha il comando e le sveglie del suo tag: finché il tag non
contiene #705, per quel progetto la manutenzione non c'è, e i passi sull'host si fanno come oggi
(`systemctl stop`, i passi, `systemctl start`), senza `maintenance`. Questa sezione la applica al
tag che la contiene, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**La prova**, se l'operatore la vuole, a fine passo: `devloop --project <progetto> maintenance
start "prova"`, che ferma il servizio e dice quali ruoli confermano; dopo qualche minuto, nel
journal del watchdog (`journalctl -u devloop-role-watchdog@<progetto>`) la riga
`informazione: … in manutenzione dal …`, e `check-host.sh` che dice la manutenzione; poi
`devloop --project <progetto> maintenance end`, con il servizio di nuovo attivo e i ruoli che si
svegliano con una riga `manutenzione: finita`.

**Rollback**: senza manutenzione in corso (`devloop --project <progetto> maintenance end`, se
serve), il passo 2 e il passo 3 dal checkout della versione di prima rimettono il comando, il file
del progetto e le copie di prima, e il pin della versione di prima il codice di prima; poi, come
root, `systemctl disable --now devloop-maintenance@<progetto>.timer` e, all'ultimo progetto
dell'host, `rm <SYSTEMD_DIR>/devloop-maintenance@.service <SYSTEMD_DIR>/devloop-maintenance@.timer`
e `systemctl daemon-reload`. Una manutenzione lasciata da togliere a mano si toglie come root con
`rm <COORDINATION_DIR>/rest/maintenance`, poi `systemctl start <SERVICE_NAME>`.

## Script delle caselle e pulizia di done/ (#707)

Il passo sull'host di #707. Con #707 le caselle fra i ruoli (`$COORDINATION_DIR`: `to-supervisor/`,
`to-coordinator/`, `to-operator/`) hanno uno script, `ops/host/mailbox.sh`, al posto del comando a
mano dei runbook: i ruoli scrivono con `send` e leggono la propria casella con `list`, `show` e
`done`, l'operatore legge `to-operator/` come root con `read`, e `prune` toglie dalle `done/` delle
tre caselle i messaggi più vecchi di `MAILBOX_DONE_DAYS` giorni (30 per default, la scelta
dell'operatore). Servono quindi:

- lo script nelle copie di root dei ruoli: `mailbox.sh` in `SUPERVISOR_OPS_DIR` e in
  `COORDINATOR_OPS_DIR`, accanto a `role-wait.sh`, e nella copia del coordinatore anche le unità
  nuove che `check-host.sh --read-only` confronta;
- le due unità nuove della pulizia, comuni ai progetti dell'host,
  `$SYSTEMD_DIR/devloop-mailbox-prune@.service` e `$SYSTEMD_DIR/devloop-mailbox-prune@.timer`, la
  drop-in del progetto `$SYSTEMD_DIR/devloop-mailbox-prune@<progetto>.service.d/project.conf`, con
  la copia da cui gira lo script (quella del coordinatore, o del supervisore se il progetto non ha
  il coordinatore), e il timer del progetto abilitato: una volta al giorno, come root,
  `mailbox.sh prune`, che non tocca i messaggi non letti, fuori da `done/`.

Il parametro nuovo `MAILBOX_DONE_DAYS` si scrive in `params.env` solo per un valore diverso da 30,
prima del passo 2. Nessuna chiave nuova dell'overlay, nessun sudoers e nessuna ACL nuovi: i ruoli
eseguono lo script come sé stessi, con il gruppo della casella che hanno già, e la pulizia è un
timer di root. Il codice di devloop non cambia: devloop mergia la PR di #707 come le altre, ma non
fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #707), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **le copie di root di `ops/` e la pulizia**, prima con `--dry-run`: le azioni nuove sono le
   copie (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`) con `host/mailbox.sh`,
   la scrittura di `devloop-mailbox-prune@.service` e `devloop-mailbox-prune@.timer` in
   `SYSTEMD_DIR` (al primo progetto dell'host) e della drop-in del progetto, con `systemctl
   daemon-reload`, e `systemctl enable --now devloop-mailbox-prune@<progetto>.timer`. Con il
   coordinatore la pulizia la installa `setup-coordinator.sh`, dalla sua copia, e
   `setup-supervisor.sh` la lascia ("il progetto ha il coordinatore"); senza, la installa
   `setup-supervisor.sh`, dalla copia del supervisore, e `setup-coordinator.sh` non si esegue.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci
   si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

   `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`;

3. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

4. **la verifica**: nessun `ERRORE`, nel passo *Pulizia di done/ delle caselle* le righe `ok: …
   coincide con ops/host/devloop-mailbox-prune@.service`, `… devloop-mailbox-prune@.timer`,
   `… coincide con ops/host/mailbox-prune-project.conf, dalla copia …`,
   `devloop-mailbox-prune@<progetto>.timer è abilitato` e `… è attivo`, e nelle copie di root la
   riga `ok: …/host/mailbox.sh coincide con …`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **le sessioni dei ruoli**: leggono il runbook nuovo, con lo script, al prossimo avvio
   (`start-role.sh`); fino ad allora usano il comando a mano, che resta valido: lo script pubblica
   i messaggi nello stesso modo, con lo stesso nome.

**Un progetto con `SOURCE_REF`** (#687) ha lo script con il suo tag: finché il tag non contiene
#707, per quel progetto resta il comando a mano dei runbook del tag, e `done/` non si pulisce.
Questa sezione la applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**La prova**, se l'operatore la vuole, a fine passo: `sudo systemctl start
devloop-mailbox-prune@<progetto>.service`, poi nel journal (`journalctl -u
devloop-mailbox-prune@<progetto>`) una riga `to-…/done/: tolti …` per ciascuna delle tre caselle;
e `sudo bash <COORDINATOR_OPS_DIR>/host/mailbox.sh read` (o dalla copia del supervisore), che
stampa i messaggi non letti di `to-operator/` e li sposta in `to-operator/done/`.

**Rollback**: il passo 2 dal checkout della versione di prima rimette le copie di prima, senza lo
script (che resta nelle copie: si toglie con `rm <SUPERVISOR_OPS_DIR>/host/mailbox.sh
<COORDINATOR_OPS_DIR>/host/mailbox.sh`), e il pin della versione di prima il codice di prima; poi,
come root, `systemctl disable --now devloop-mailbox-prune@<progetto>.timer`, `rm -r
<SYSTEMD_DIR>/devloop-mailbox-prune@<progetto>.service.d` e, all'ultimo progetto dell'host, `rm
<SYSTEMD_DIR>/devloop-mailbox-prune@.service <SYSTEMD_DIR>/devloop-mailbox-prune@.timer`, e
`systemctl daemon-reload`. I messaggi che la pulizia ha già tolto da `done/` non tornano: erano
solo storico.

## Sveglia dei ruoli senza errori su stderr (#711)

Il passo sull'host di #711. Con il codice di #705, `role-wait.sh` scriveva su stderr una riga di
errore a ogni giro dell'attesa finché il ruolo non aveva mai visto una manutenzione (il file
`maintenance` dello stato della sveglia del ruolo mancava, e la redirezione d'ingresso falliva
prima di `2>/dev/null`): un output della sveglia pieno di righe inutili, che il ruolo legge a ogni
risveglio. Con #711 la sveglia legge quel file solo se c'è. Il comportamento non cambia: serve solo
`host/role-wait.sh` nuovo nelle copie di root dei ruoli (`SUPERVISOR_OPS_DIR` e
`COORDINATOR_OPS_DIR`).

Nessun parametro, nessuna chiave dell'overlay, nessun sudoers, nessuna ACL e nessuna unità nuovi;
la sentinella e il watchdog non girano `role-wait.sh`, e non si riavviano. Il codice di devloop non
cambia: devloop mergia la PR di #711 come le altre, ma non fa il pin automatico di quel commit né
dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #711), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono solo le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`), con `host/role-wait.sh`
   nuovo. `setup-coordinator.sh` si esegue solo se il progetto ha il coordinatore, e trova già
   fatto ciò che `setup-supervisor.sh` ha fatto. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

4. **la verifica**: nessun `ERRORE`, e nelle copie di root la riga `ok: …/host/role-wait.sh
   coincide con …`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **le sessioni dei ruoli**: le sveglie già in attesa girano la copia di prima finché il ruolo non
   le rilancia, al prossimo risveglio; da lì l'output della sveglia non ha più quelle righe.

**Un progetto con `SOURCE_REF`** (#687) ha la sveglia del suo tag: finché il tag non contiene
#711, le righe su stderr restano, senza altro effetto. Questa sezione la applica al tag che la
contiene, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il passo 2 dal checkout della versione di prima rimette le copie di prima, e il pin
della versione di prima il codice di prima.

## Clone dei ruoli di un repository privato (#717)

Il passo sull'host di #717. Supervisore e coordinatore lavorano in un clone del repository gestito
(`SUPERVISOR_CLONE`, `COORDINATOR_CLONE`), che `setup-supervisor.sh` e `setup-coordinator.sh`
facevano senza credenziali: un repository privato non si clonava né si aggiornava. Con #717 i
manifest delle app `supervisor` e `coordinator` hanno `contents: read`, che
`scripts/supervisor-token.py` e `scripts/coordinator-token.py` concedono solo con un `--perm
contents=read` esplicito, e i due script dell'host, quando il repository non si legge senza
credenziali, clonano il clone del ruolo, o lo aggiornano se c'è già, con un token della sua app
limitato a `contents=read` (`scripts/role-git.py`: il token solo nell'ambiente di `git`, come nei
fetch di devloop, #716). `check-host.sh` verifica che il clone di ogni ruolo si aggiorni.

Per un repository pubblico, come quello di devloop, nulla cambia sull'host: il clone si legge senza
credenziali, e gli script lo trovano già fatto. Nessun parametro, nessuna chiave dell'overlay,
nessun sudoers, nessuna ACL e nessuna unità nuovi. Il codice del loop non cambia: devloop mergia
la PR di #717 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #717), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **i permessi delle app reali** (dell'operatore, sul sito di GitHub): per un insieme di app che
   serve un repository privato, le app `<APP_PREFIX>supervisor` e `<APP_PREFIX>coordinator` hanno
   `Contents: Read-only` (impostazioni dell'app, "Permissions & events"), e la richiesta dei
   permessi nuovi è accettata sull'installazione. Per l'insieme di devloop l'operatore li ha già
   aggiunti (2026-11-27); un insieme usato solo per repository pubblici può non averli;

2. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

3. **i clone dei ruoli**, prima con `--dry-run`: le azioni nuove sono, per un clone che manca, il
   clone senza credenziali e la riga `se … non si legge senza credenziali (repository privato,
   #717)` con il comando dell'app del ruolo (`--perm contents=read -- … role-git.py clone`), e per
   un clone che c'è la stessa riga con `role-git.py fetch`. Senza `--dry-run`, per un repository
   pubblico nulla cambia (`ok: … è già un clone di …`); per uno privato lo script aggiorna il
   clone con l'app del ruolo, o dice fra le cose da fare (`da fare a mano`) cosa manca: la chiave
   del ruolo, o `scripts/role-git.py` nel clone dello script dei token. `setup-coordinator.sh` si
   esegue solo se il progetto ha il coordinatore. Un'altra azione che il passo non spiega vuol
   dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

4. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE`, e nel passo "Aggiornamento dei clone dei ruoli (#717)" una
   riga `ok:` per ogni ruolo (per un repository pubblico, `… si legge senza credenziali`). Senza
   `--no-apps`, perché la verifica interroga GitHub:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri>
   ```

**Un progetto con `SOURCE_REF`** (#687) conia i token dei ruoli dal clone della sorgente al suo
tag: finché il tag non contiene #717, `scripts/role-git.py` non c'è e il clone di un repository
privato resta fra le cose da fare. Questa sezione la applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il pin della versione di prima rimette il codice di prima; i clone dei ruoli restano
come sono, senza token nella loro configurazione. `contents: read` sulle app reali si toglie dalle
loro impostazioni.

## Permessi delle app dei ruoli contro i manifest (#726)

Il passo sull'host di #726. `scripts/supervisor-token.py` e `scripts/coordinator-token.py` hanno
`--check`: come l'utente del ruolo, con la sua chiave, leggono i permessi dell'installazione
dell'app del ruolo con il suo JWT e li confrontano con il manifest (`ops/github/apps/supervisor.json`,
`coordinator.json`), senza coniare token né eseguire comandi. `check-host.sh` lo esegue, nel passo
"Permessi delle app dei ruoli contro i manifest (#726)", per il supervisore e, se il progetto lo
ha, per il coordinatore, quando l'overlay ne dichiara l'app; lo salta con `--no-apps` e con
`--read-only` ([ops/README.md](../README.md#8-verifica)).

Nessun permesso nuovo né diverso per le app, nessun parametro, nessuna chiave dell'overlay, nessun
sudoers, nessuna ACL e nessuna unità nuovi. Sull'host cambia solo `host/check-host.sh`, che il
coordinatore esegue dalla sua copia di root (`COORDINATOR_OPS_DIR`); la copia del supervisore
(`SUPERVISOR_OPS_DIR`) non lo contiene e non cambia. Gli script dei token vengono dal clone da cui
ogni ruolo li esegue (il suo clone del repository gestito, o con `SOURCE_REPO` quello della
sorgente), non da una copia di root. Il codice del loop non cambia: devloop mergia la PR di #726
come le altre, ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non
fa il pin a mano ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è
il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #726), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **la copia di root del coordinatore**, solo se il progetto ha il coordinatore, prima con
   `--dry-run`: l'unica azione nuova è la copia di `host/check-host.sh` in `COORDINATOR_OPS_DIR`.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si
   ferma e si chiede all'operatore. `setup-supervisor.sh` non serve: la sua copia non cambia.

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

4. **la verifica**, senza `--no-apps`, perché il passo interroga GitHub: nessun `ERRORE`, e nel
   passo "Permessi delle app dei ruoli contro i manifest (#726)" una riga `ok:` per ogni ruolo che
   ha l'app nell'overlay. Un `ERRORE` lì è un permesso del manifest che manca all'installazione o
   che il proprietario non ha ancora accettato: si corregge nelle impostazioni dell'app e
   nell'installazione ([ops/README.md](../README.md#2-github-app), "I permessi di un'app che
   esiste già"), non sull'host. Il dettaglio è nell'output del `--check`, che `check-host.sh`
   mostra:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri>
   ```

Un `ATTENZIONE: … manca o non ha --check (#726)` vuol dire che il clone da cui il ruolo prende i
suoi token ha ancora gli script di prima: il ruolo lo aggiorna come sempre, e la verifica si
ripete dopo. **Un progetto con `SOURCE_REF`** (#687) prende gli script dal clone della sorgente
al suo tag: finché il tag non contiene #726, quell'avviso resta, senza altro effetto. Questa
sezione la applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il passo 2 dal checkout della versione di prima rimette la copia di prima di
`check-host.sh`, e il pin della versione di prima il codice di prima.

## Avviso all'operatore del watchdog dei ruoli (#744)

Il passo sull'host di #744. Con il coordinatore fermo, o con entrambi i ruoli fermi, l'avviso del
watchdog dei ruoli restava nel journal e nelle caselle dei ruoli fermi. Con #744 il watchdog lo
scrive anche in `to-operator/` della casella (#663) e lo lascia nel suo stato
(`/var/lib/devloop-role-watchdog/<progetto>/operator`) finché il coordinatore resta fermo; una
unità nuova di root, l'`OnSuccess=` del controllo, lo passa a `devloop notify` con il comando
`devloop` dell'host (`watchdog alarm`), quando l'overlay ha `[notify]`, a ogni intervallo di
`[notify]` ([ops/README.md](../README.md#10-coordinatore-facoltativo), "Watchdog dei ruoli").
Servono quindi:

- il comando `devloop` dell'host nuovo, con `watchdog alarm` (`setup-devloop.sh`): senza, l'unità
  nuova passerebbe `watchdog` al launcher, che lo rifiuta;
- l'ACL nuova `-wx` dell'utente del watchdog (`WATCHDOG_USER`) su `to-operator/` della casella,
  senza elencarla: senza, il controllo con il coordinatore fermo fallisce e lo dice nelle caselle
  (`OnFailure=`);
- l'unità template nuova, comune ai progetti dell'host,
  `$SYSTEMD_DIR/devloop-role-watchdog-notify@.service`, e `devloop-role-watchdog@.service`
  riscritta con l'`OnSuccess=` che la avvia; nessuna drop-in, nessun timer da abilitare;
- le copie di root nuove di `ops/` (`WATCHDOG_OPS_DIR` con `lib.sh` e `host/role-watchdog.sh`,
  `COORDINATOR_OPS_DIR` con le unità che `check-host.sh --read-only` confronta,
  `SUPERVISOR_OPS_DIR` con `lib.sh`).

Nessun parametro, nessuna chiave dell'overlay (il canale resta `[notify]` di
[#593](#avvisi-alloperatore-593)) e nessun sudoers nuovi. Il codice di devloop non cambia:
devloop mergia la PR di #744 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #744), **per ogni progetto
dell'host** con supervisore e coordinatore, con il suo file di parametri `<parametri>` (uno con
`SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è solo la riscrittura del
   comando (`DEVLOOP_COMMAND`), con `watchdog alarm`. Un'altra azione che il passo non spiega
   vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **il watchdog**, prima con `--dry-run`: le azioni nuove sono la scrittura di
   `devloop-role-watchdog-notify@.service` e la riscrittura di `devloop-role-watchdog@.service` in
   `SYSTEMD_DIR` (al primo progetto dell'host), con `systemctl daemon-reload`, `setfacl -m
   u:<WATCHDOG_USER>:-wx` su `to-operator/` della casella, e le copie di root
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`). Il secondo script trova già
   fatto ciò che il primo ha fatto:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

   `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`. Il timer del watchdog non si riavvia:
   il prossimo controllo gira la copia nuova;

4. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE`, nel passo *Comando devloop* la riga `ok: … coincide con
   ops/host/devloop-command`, e nel passo *Watchdog dei ruoli* le righe `ok: … coincide con
   ops/host/devloop-role-watchdog-notify@.service`, `… devloop-role-watchdog@.service` e `ok: ACL
   user:<WATCHDOG_USER>:-wx su …/to-operator`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

**Un ruolo già fermo** al momento del passo: il watchdog di prima ha già scritto i suoi messaggi
ai ruoli, e quello nuovo non li ripete finché lo stato non cambia. Con il coordinatore fermo,
però, l'avviso all'operatore non era mai arrivato in `to-operator/`: il primo controllo con la
copia nuova ce lo scrive, una volta (con la riga `avviso all'operatore:` nel suo journal), e
tiene l'avviso nel suo stato, che con `[notify]` l'unità nuova manda.

**Un progetto con `SOURCE_REF`** (#687) ha il watchdog del suo tag: finché il tag non contiene
#744, per quel progetto l'avviso resta nel journal e nelle caselle dei ruoli. Questa sezione la
applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**La prova**, se l'operatore la vuole, a fine passo: nel journal dell'unità nuova, dopo il
prossimo controllo, nessuna riga con i ruoli attivi (`journalctl -u
devloop-role-watchdog-notify@<progetto>`); con il coordinatore fermo, la riga `avviso
all'operatore:` nel journal del watchdog, il messaggio in `to-operator/` (`sudo bash
<COORDINATOR_OPS_DIR>/host/mailbox.sh read`) e, nel journal dell'unità nuova, `… con devloop
notify` (o, senza `[notify]`, `l'overlay non ha [notify], l'avviso è solo in to-operator/ …`).

**Rollback**: il passo 2 e il passo 3 dal checkout della versione di prima rimettono il comando,
`devloop-role-watchdog@.service` senza `OnSuccess=` e le copie di prima, e il pin della versione
di prima il codice di prima; poi, come root, `setfacl -x u:<WATCHDOG_USER> <COORDINATION_DIR>/to-operator`,
all'ultimo progetto dell'host `rm <SYSTEMD_DIR>/devloop-role-watchdog-notify@.service`, e
`systemctl daemon-reload`. Il file `operator` dello stato del watchdog resta, senza effetto: si
toglie con `rm /var/lib/devloop-role-watchdog/<progetto>/operator`.

## Risveglio dei ruoli fermato per la memoria (#746)

Il passo sull'host di #746. Quando la memoria dell'host scarseggia, Claude Code ferma i comandi in
background delle sue sessioni: in quelle di supervisore e coordinatore è il risveglio
(`role-wait.sh`), anche a riposo, e il ruolo restava a riposo con il segnale della sentinella non
letto, il lavoro trattenuto da `devloop run` e il watchdog che lo vedeva solo come un'anomalia del
riposo, con il motivo del segnale (che può contenere percorsi dell'host) nel testo. Con #746:

- `start-role.sh` avvia supervisore e coordinatore con Claude Code con
  `CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1` nell'ambiente
  ([ops/README.md](../README.md#i-quattro-ruoli), "Il risveglio non si ferma per la
  memoria"): vale per le sessioni avviate da qui in poi;
- il watchdog vede **fermo** un ruolo svegliato dalla sentinella che non toglie il riposo entro
  `REST_WAKE_TIMEOUT` secondi, e lo segnala come ogni ruolo fermo, con l'avviso all'operatore
  ([#744](#avviso-alloperatore-del-watchdog-dei-ruoli-744)) per il coordinatore, senza il motivo
  del segnale: serve `host/role-watchdog.sh` nuovo nella copia di root del watchdog
  (`WATCHDOG_OPS_DIR`);
- i runbook dei ruoli dicono di riavviare da sé il risveglio fermato dalla CLI: i ruoli li leggono
  da una sessione nuova.

Nessun parametro (`REST_WAKE_TIMEOUT` resta quello di prima, 300 secondi per default), nessuna
chiave dell'overlay, nessun sudoers, nessuna ACL e nessuna unità nuovi. Il codice di devloop non
cambia: devloop mergia la PR di #746 come le altre, ma non fa il pin automatico di quel commit né
dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #746), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono solo le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`), con `host/role-watchdog.sh`
   nuovo. `setup-coordinator.sh` si esegue solo se il progetto ha il coordinatore, e trova già
   fatto ciò che `setup-supervisor.sh` ha fatto. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

   Il timer del watchdog non si riavvia: il prossimo controllo gira la copia nuova;

3. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

4. **la verifica**: nessun `ERRORE`, e nel passo *Watchdog dei ruoli* la riga `ok:
   …/host/role-watchdog.sh coincide con …`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **le sessioni dei ruoli**, solo dall'operatore e quando vuole: una sessione di Claude Code già
   aperta non ha la variabile nel suo ambiente, né la parte nuova del runbook. La riceve una
   sessione nuova di `start-role.sh` ([ops/README.md](../README.md#i-quattro-ruoli)), con
   il ruolo a riposo o senza lavoro in corso. Finché la sessione resta quella di prima, il watchdog
   nuovo segnala comunque il ruolo che non risponde al segnale.

**Un ruolo già svegliato e senza risposta** al momento del passo: il watchdog di prima l'ha già
segnalato come anomalia del riposo; il primo controllo con la copia nuova lo vede fermo, un cambio
di stato, e lo segnala di nuovo, una volta.

**Un progetto con `SOURCE_REF`** (#687) ha il watchdog del suo tag: finché il tag non contiene
#746, il ruolo svegliato che non risponde resta un'anomalia del riposo. Questa sezione la applica
al tag che la contiene, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il passo 2 dal checkout della versione di prima rimette le copie di prima, e il pin
della versione di prima il codice di prima. Le sessioni avviate con la variabile la tengono finché
non si riavviano con lo `start-role.sh` di prima.

## I ruoli spenti per ordine dell'operatore (#748)

Il passo sull'host di #748, su un host con la pausa dell'operatore di
[#685](#la-pausa-delloperatore-685) già fatta. In pausa le sessioni dei ruoli restavano aperte, e
chiuderle a mano faceva segnalare al watchdog dei ruoli un'anomalia per ogni ruolo; `resume` non le
riapriva. Con #748 l'operatore mette in pausa un progetto con i ruoli spenti, come root, con
`devloop --project <progetto> pause --roles-off`: dopo la conferma della pausa di ogni sessione
aperta il comando le chiude e scrive lo stato `$COORDINATION_DIR/rest/roles-off`, di root; il
watchdog non segnala le sessioni chiuse, la sentinella non scrive segnali, e `resume` riavvia le
sessioni chiuse con `ops/host/start-role.sh` prima di togliere lo stato e la pausa
([ops/README.md](../README.md#10-coordinatore-facoltativo), "I ruoli spenti per ordine
dell'operatore"). Servono quindi:

- il file del progetto del comando `devloop` (`$DEVLOOP_PROJECTS_DIR/params-<progetto>.env`) con le
  righe nuove `SUPERVISOR_USER`, `COORDINATOR_USER`, `WATCHDOG_OPS_DIR` e `ROLES_CHECKOUT`, e il
  comando nuovo con `pause --roles-off`: senza, `pause --roles-off` si ferma prima di toccare
  qualcosa e chiede di rieseguire `setup-devloop.sh`; `pause`, `resume` e gli altri sottocomandi
  funzionano come prima;
- il parametro nuovo `ROLES_CHECKOUT` in `<parametri>`, facoltativo: il checkout di devloop
  dell'operatore, di root o suo e non scrivibile dal gruppo né da altri, da cui `resume` esegue come
  root `ops/host/start-role.sh` con i parametri della copia di root `WATCHDOG_OPS_DIR/params.env`.
  Vuoto, `resume` non riavvia le sessioni: dice il comando per farlo ed esce con 2;
- le copie di root nuove di `ops/` (con `lib.sh`, `host/role-watchdog.sh`, `host/role-sentinel.sh`
  e `host/check-host.sh`), e la sentinella riavviata, che altrimenti gira ancora la copia di prima.

Nessuna chiave nuova dell'overlay, nessuna unità, nessun sudoers e nessuna ACL nuovi: lo stato vive
in `rest/`, come la pausa. Il codice di devloop non cambia: devloop mergia la PR di #748 come le
altre, ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin
a mano ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 5.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #748), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **`ROLES_CHECKOUT`**, solo se l'operatore lo vuole: in `<parametri>` la riga
   `ROLES_CHECKOUT=<checkout>`, il checkout da cui l'operatore avvia le sessioni dei ruoli. Lo
   sceglie l'operatore; l'agent dell'host non lo scrive da sé;

2. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

3. **il comando `devloop` e il file del progetto**, prima con `--dry-run`: le azioni nuove sono la
   riscrittura del file del progetto e del comando. Un'altra azione che il passo non spiega vuol
   dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

4. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono solo le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`), con i parametri nuovi;
   `setup-coordinator.sh` si esegue solo se il progetto ha il coordinatore, e trova già fatto ciò
   che `setup-supervisor.sh` ha fatto; poi la sentinella riavviata sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

   `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`;

5. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

6. **la verifica**: nessun `ERRORE`, nel passo *Comando devloop* le righe `ok: … coincide con
   ops/host/devloop-command` e `… devloop-command-project`, e la riga
   `devloop-role-sentinel@<progetto>.service è attivo`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

I ruoli li spegne e li riaccende solo l'operatore, di persona: l'agent dell'host non esegue `pause
--roles-off` né `resume`, nemmeno per provarli, e non scrive né toglie `rest/roles-off`. La prova,
se l'operatore la vuole, su un progetto senza lavoro: `devloop --project <progetto> pause
--roles-off`, con le righe `sessione … chiusa` e `ruoli del progetto … spenti`; dopo qualche minuto,
nel journal del watchdog (`journalctl -u devloop-role-watchdog@<progetto>`) la riga `informazione:
… ruoli spenti per ordine dell'operatore dal …` e nessun avviso; poi `devloop --project <progetto>
resume`, con le righe `riavvio il …` e `Sessione avviata` di `start-role.sh`, il servizio di nuovo
attivo e i ruoli che si svegliano con una riga `ripresa:`.

**Rollback**: senza ruoli spenti in corso (`devloop --project <progetto> resume`, se serve), il
passo 3 e il passo 4 dal checkout della versione di prima rimettono il comando, il file del
progetto e le copie di prima, e il pin della versione di prima il codice di prima. Uno stato
lasciato da togliere a mano si toglie come root con `rm <COORDINATION_DIR>/rest/roles-off`, con la
pausa (`rm <COORDINATION_DIR>/rest/pause`), poi `systemctl start <SERVICE_NAME>` e le sessioni con
`ops/host/start-role.sh`.

## La manutenzione senza `rest_dir` (#729)

Il passo sull'host di #729, su un host con la manutenzione dell'host di
[#705](#la-manutenzione-dellhost-705) già fatta. `devloop run` e `devloop pin` leggono la
manutenzione (e la pausa, e il riposo dei ruoli) solo da `rest_dir` di `[run]` dell'overlay:
senza la chiave, `maintenance start` riusciva e fermava il servizio, ma un servizio avviato
durante la manutenzione (a mano, al riavvio della macchina, da un timer) riprendeva i tick e il
pin automatico come se non ci fosse. Con #729:

- il comando `devloop` dell'host rifiuta `maintenance start`, prima di scrivere qualcosa o di
  fermare il servizio, se l'overlay del progetto non ha `rest_dir` in `[run]`, o non lo ha uguale
  a `<COORDINATION_DIR>/rest`, con un messaggio che nomina la chiave
  ([ops/README.md](../README.md#10-coordinatore-facoltativo), "La manutenzione dell'host");
- `check-host.sh`, nel passo *Servizio*, segnala come errore un overlay senza quella chiave, o con
  un'altra directory.

Nessun parametro, nessuna chiave nuova dell'overlay (`rest_dir` è quella di
[#684](#il-riposo-dei-ruoli-684), che il codice fissato conosce già), nessun sudoers, nessuna ACL
e nessuna unità nuovi. Sull'host cambiano il comando `devloop`, che `setup-devloop.sh` riscrive, e
`host/check-host.sh` nella copia di root del coordinatore (`COORDINATOR_OPS_DIR`). Il codice di
devloop non cambia: devloop mergia la PR di #729 come le altre, ma non fa il pin automatico di
quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #729), **per ogni progetto
dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo,
con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**, con la manutenzione della regola generale ([Ogni cambio con un passo
   sull'host](#ogni-cambio-con-un-passo-sullhost)), che il comando di prima apre anche senza
   `rest_dir`. Le sessioni dei ruoli restano;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`DEVLOOP_COMMAND`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **la copia di root del coordinatore**, solo se il progetto ha il coordinatore, prima con
   `--dry-run`: l'unica azione nuova è la copia di `host/check-host.sh` in `COORDINATOR_OPS_DIR`;
   `setup-supervisor.sh` non serve, la sua copia non lo contiene:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

4. **l'overlay e il pin a mano**: se `[run]` di `<state_dir>/config.local.toml` non ha la riga
   `rest_dir = "<COORDINATION_DIR>/rest"`, con il valore di `COORDINATION_DIR` dei parametri, la
   scrive l'operatore (l'overlay è suo), come al passo 3 di [Il riposo dei
   ruoli](#il-riposo-dei-ruoli-684); poi, come root, `devloop --project <progetto> pin
   origin/main`, il pin durante la manutenzione. Il pin a mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE`, nel passo *Comando devloop* la riga `ok: … coincide con
   ops/host/devloop-command`, e nel passo *Servizio* la riga `ok: … ha [run] rest_dir = "…"`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, che riavvia il
   servizio con l'overlay del passo 4.

**Un progetto con `SOURCE_REF`** (#687) ha il comando del suo tag: finché il tag non contiene
#729, `maintenance start` non controlla `rest_dir`, e il controllo di quella chiave resta
dell'operatore. Questa sezione la applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il passo 2 e il passo 3 dal checkout della versione di prima rimettono il comando e
la copia di prima, e il pin della versione di prima il codice di prima. `rest_dir` resta
nell'overlay: il codice di prima la conosce già.

## Il servizio attivo alla fine della manutenzione (#739)

L'unità `devloop@.service` è `Type=simple`: `systemctl start` riesce appena systemd avvia il
processo, anche se il loop esce subito dopo con un errore. Prima di #739 `maintenance end`
scriveva «avviato» e usciva con 0 anche così. Con #739, dopo `systemctl start`, il comando
`devloop` dell'host aspetta 5 secondi e controlla `systemctl is-active --quiet <SERVICE_NAME>`:
con il servizio attivo scrive «avviato e attivo dopo 5 secondi» ed esce con 0; altrimenti esce con
2, con il messaggio «… non è attivo 5 secondi dopo l'avvio: la manutenzione è tolta, il servizio
no; controllare run.log dello state_dir e journalctl -u <SERVICE_NAME>». Con una pausa
dell'operatore il servizio resta fermo, come prima, e non si controlla.

Nessun parametro, nessuna chiave dell'overlay, nessun sudoers, nessuna ACL e nessuna unità nuovi.
Sull'host cambiano il comando `devloop`, che `setup-devloop.sh` riscrive, e la sua copia
`host/devloop-command` nella copia di root del coordinatore (`COORDINATOR_OPS_DIR`), con cui
`check-host.sh` di quella copia lo confronta. Il codice di devloop non cambia: devloop mergia la PR
di #739 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #739), **per ogni progetto
dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo,
con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**, con la manutenzione della regola generale ([Ogni cambio con un passo
   sull'host](#ogni-cambio-con-un-passo-sullhost)). Le sessioni dei ruoli restano;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`DEVLOOP_COMMAND`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **la copia di root del coordinatore**, solo se il progetto ha il coordinatore, prima con
   `--dry-run`: l'unica azione nuova è la copia di `host/devloop-command` in
   `COORDINATOR_OPS_DIR`:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

4. **il pin a mano**, come root: `devloop --project <progetto> pin origin/main`, il pin durante
   la manutenzione. Fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE` e, nel passo *Comando devloop*, la riga `ok: … coincide con
   ops/host/devloop-command`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, il comando
   nuovo: esce con 0 e scrive «avviato e attivo dopo 5 secondi». Se esce con 2, si segue la
   regola generale per una chiusura che non riesce.

**Un progetto con `SOURCE_REF`** (#687) ha il comando del suo tag: finché il tag non contiene
#739, `maintenance end` non controlla il servizio dopo l'avvio, e il controllo resta quello della
regola generale. Questa sezione la applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il passo 2 e il passo 3 dal checkout della versione di prima rimettono il comando e
la copia di prima, e il pin della versione di prima il codice di prima.

## Ruoli accesi per progetto (#751)

Il passo sull'host di #751. Il watchdog e la sentinella dei ruoli valutavano e svegliavano sempre
supervisore e coordinatore: con il coordinatore spento (`[roles.coordinator]` tolto dall'overlay)
il watchdog lo dava per fermo, con il caso degli allarmi all'operatore. Con #751 considerano solo
i ruoli accesi ([guida](../../docs/devloop/guide.md#role-setups-of-a-project); [ops/README.md](../README.md#10-coordinatore-facoltativo),
"I ruoli accesi"). Non leggono l'overlay: leggono i due flag nel file `<state_dir>/events/roles`
(`supervisor=on|off coordinator=on|off`), che `devloop run` scrive al suo avvio e
`setup-supervisor.sh` e `setup-coordinator.sh` scrivono dall'overlay; senza quel file il watchdog
nuovo fallisce e la sentinella nuova esce, come per un errore dell'installazione. Servono quindi:

- le copie di root nuove di `ops/` (`WATCHDOG_OPS_DIR` con `lib.sh`, `host/role-watchdog.sh` e
  `host/role-sentinel.sh`; `COORDINATOR_OPS_DIR` con `lib.sh`, `host/check-host.sh`,
  `host/role-watchdog.sh` e `host/role-sentinel.sh`; `SUPERVISOR_OPS_DIR` con `lib.sh`), e la
  sentinella riavviata, che altrimenti gira ancora la copia di prima. `start-role.sh` e
  `check-host.sh` di root si lanciano dal checkout dell'operatore;
- il file `roles` nel flusso degli eventi, che i due script di setup scrivono (640, di
  `DEVLOOP_USER`, con le ACL di sola lettura del flusso già date al watchdog e alla sentinella);
- il pin del codice nuovo di devloop, che lo riscrive a ogni avvio e non conta più il riposo di
  un ruolo spento.

Nessun parametro, nessuna chiave dell'overlay, nessuna unità, nessun sudoers e nessuna ACL nuovi.
devloop mergia la PR di #751 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #751), **per ogni progetto
dell'host** con il watchdog dei ruoli o con il supervisore acceso, con il suo file di parametri
`<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)). Con #751 `setup-supervisor.sh`
installa il watchdog e la sentinella anche per il **solo supervisore**: con `[roles.supervisor]`
come tabella, senza `[apps.coordinator]` né l'utente del coordinatore. Un progetto con il solo
supervisore acceso che non li aveva li riceve al passo 2 (le azioni nuove sono allora anche
l'utente del watchdog e della sentinella, le loro ACL, le unità, le drop-in, la copia
`WATCHDOG_OPS_DIR`, il timer e la sentinella abilitati e avviati); `setup-coordinator.sh` si
esegue solo per un progetto che dichiara il coordinatore. Un progetto senza il supervisore acceso,
senza il coordinatore e senza un'istanza del watchdog non ha né watchdog né sentinella: per lui
basta il passo 3.

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **le copie di root e i ruoli accesi**, prima con `--dry-run`: le azioni nuove sono le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`) e la riga `[dry-run]
   scriverebbe <state_dir>/events/roles (mode 640, proprietario <DEVLOOP_USER>): supervisor=…
   coordinator=…`, con i ruoli dell'overlay; poi la sentinella riavviata sulla copia nuova.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci
   si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

   Il secondo script, solo per un progetto che dichiara il coordinatore, trova già fatto ciò che
   il primo ha fatto. `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`. Il timer del
   watchdog non si riavvia: il prossimo controllo gira la copia nuova;

3. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

4. **la verifica**: nessun `ERRORE`, e nel passo *Watchdog dei ruoli* la riga `ok: i ruoli accesi
   in <state_dir>/events/roles sono quelli dell'overlay: supervisor=… coordinator=…`; con il
   coordinatore spento e la sua app nell'overlay, nel passo *Coordinatore* la riga `ok: il
   coordinatore è spento: …`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Dopo il prossimo controllo del watchdog (`journalctl -u devloop-role-watchdog@<progetto>`),
   nessuna riga `errore:`, e con un ruolo spento una riga `informazione: … è spento`.

**Cambiare l'assetto di un progetto**, dopo questo passo: si fa a servizio fermo, perché il
watchdog e la sentinella seguono l'overlay solo dal file `roles`, che si riscrive solo al setup e
all'avvio di `devloop run`:

1. `systemctl stop <SERVICE_NAME>`;
2. l'overlay: per spegnere il coordinatore si toglie `[roles.coordinator]` e si lascia
   `[apps.coordinator]`, per riaccenderlo si rimette `[roles.coordinator]`;
3. `setup-supervisor.sh --params <parametri>` (per riaccendere il coordinatore anche
   `setup-coordinator.sh`), prima con `--dry-run`: la sola azione nuova è la scrittura del file
   `roles` con i ruoli nuovi;
4. `systemctl start <SERVICE_NAME>`, poi `check-host.sh --params <parametri> --no-apps`, come al
   passo 4;
5. le sessioni: la sessione di un ruolo spento la chiude l'operatore (`sudo -u <utente del ruolo>
   -H tmux kill-session -t =devloop-<ruolo>-<progetto>`); quella di un ruolo riacceso la avvia con
   `ops/host/start-role.sh`. La sessione del supervisore legge che il coordinatore è spento solo
   da una sessione nuova: l'operatore la riavvia quando vuole.

Lo stato di riposo che il ruolo spento ha lasciato (`$COORDINATION_DIR/rest/<ruolo>`) resta: non
trattiene lavoro, il watchdog e la sentinella non lo guardano, e il ruolo riacceso lo toglie al
suo primo turno.

**Un progetto con `SOURCE_REF`** (#687) ha il watchdog e la sentinella del suo tag: finché il tag
non contiene #751, il coordinatore spento resta per loro un ruolo fermo. Questa sezione la
applica al tag che la contiene, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666).

**Rollback**: il passo 2 dal checkout della versione di prima rimette le copie di prima (poi la
sentinella riavviata), e il pin della versione di prima il codice di prima. Il file
`<state_dir>/events/roles` e il file `roles` dello stato del watchdog
(`/var/lib/devloop-role-watchdog/<progetto>/roles`) restano, senza effetto: si tolgono con `rm`.

## Il cambio di CLI dei ruoli (#753)

Il passo sull'host di #753, su un host con i ruoli spenti di [#748](#i-ruoli-spenti-per-ordine-delloperatore-748)
e i ruoli accesi per progetto di [#751](#ruoli-accesi-per-progetto-751) già fatti. Con #753
l'operatore sposta supervisore e coordinatore da una CLI a un'altra, li ferma e li riavvia, e
spegne e riaccende il coordinatore, come root, con `devloop --project <progetto> role`
([ops/README.md, «Il cambio di CLI dei ruoli»](../README.md#il-cambio-di-cli-dei-ruoli-753)). Il
comando esegue `ops/host/start-role.sh` (con `--check` per i prerequisiti delle CLI) e
`ops/host/mailbox.sh` dal checkout dell'operatore (`ROLES_CHECKOUT` del file del progetto, di #748)
con i parametri della copia di root `WATCHDOG_OPS_DIR/params.env`; il watchdog dei ruoli dice di un
ruolo fermato con `role stop` che l'ha fermato l'operatore. Servono quindi:

- il comando `devloop` nuovo, con `role`: senza, `devloop role …` arriva al launcher di devloop,
  che non lo conosce;
- `ROLES_CHECKOUT` nel file del progetto (#748): senza, `role` si ferma prima di toccare qualcosa e
  lo dice; `role status` e `role stop` non lo usano;
- le copie di root nuove di `ops/` (con `lib.sh`, `host/role-watchdog.sh` e `host/check-host.sh`),
  e la sentinella riavviata, che altrimenti gira ancora la copia di prima.

Nessuna chiave nuova dell'overlay né del file del progetto, nessuna unità, nessun sudoers e nessuna
ACL nuovi: lo stop vive in `rest/`, come la pausa, e le copie dell'overlay nello state_dir. Il codice
di devloop non cambia: devloop mergia la PR di #753 come le altre, ma non fa il pin automatico di
quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4. Le CLI degli utenti dei ruoli le
prepara l'operatore quando vuole spostare un ruolo ([ops/README.md, «Preparare una CLI per un
ruolo»](../README.md#preparare-una-cli-per-un-ruolo)): non sono parte di questo passo.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #753), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si
   ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono solo le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`); `setup-coordinator.sh` si
   esegue solo se il progetto ha il coordinatore; poi la sentinella riavviata sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

   `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`;

4. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`), poi `systemctl start <SERVICE_NAME>`. Il pin a
   mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE`, nel passo *Comando devloop* le righe `ok: … coincide con
   ops/host/devloop-command`, e il passo nuovo *CLI pronte per gli utenti dei ruoli*, con le CLI
   pronte per ciascun utente di ruolo; poi `devloop --project <progetto> role status`, che non
   cambia nulla:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> role status
   ```

Le sessioni dei ruoli aperte prima di questo passo restano: le sessioni che `start-role.sh` avvia da
qui in poi portano nell'ambiente la sessione da cui vengono i loro processi, e `role` termina solo
i processi residui della CLI che la portano. Al primo `role` su un ruolo avviato prima, un demone
della CLI rimasto fuori dalla sessione (per esempio `codex app-server`) ha un'appartenenza incerta:
il comando rifiuta senza cambiare nulla e dice i processi, che l'operatore controlla e termina a
mano prima di ripetere.

I ruoli li sposta, li ferma e li spegne solo l'operatore, di persona: l'agent dell'host non esegue
`role switch`, `stop`, `start`, `disable` né `enable`, nemmeno per provarli, salvo `--dry-run`, che
non cambia nulla, e `role status`.

**Rollback**: il passo 2 e il passo 3 dal checkout della versione di prima rimettono il comando e le
copie di prima (poi la sentinella riavviata), e il pin della versione di prima il codice di prima.
Uno stop dell'operatore lasciato da togliere si toglie come root con `rm
<COORDINATION_DIR>/rest/<ruolo>.stopped`; le copie dell'overlay
(`<state_dir>/config.local.toml.role-*.bak`) restano, senza effetto, finché l'operatore non le
toglie.

## Applicare un parametro cambiato (#740)

Con #740 gli script di `ops/host/` scrivono nel registro dell'installazione (`INSTALL_RECORD`, per
default `/var/lib/devloop-install/installed.tsv`, di root, uno per host) la revisione del checkout
da cui hanno installato ciascun file, e `ops/host/apply-params.sh` rigenera solo i file che
contengono i parametri (il file del progetto del comando `devloop`, l'unità del servizio o la sua
drop-in, i sudoers del progetto, le copie di root dei parametri), ciascuno dalla sua revisione
registrata, senza rieseguire i setup ([ops/README.md, «Un parametro cambiato»](../README.md#un-parametro-cambiato-740)).

Il merge di #740 non chiede un passo sull'host: nessuna chiave dell'overlay, nessun file dello
`state_dir`, e il codice fissato di devloop non cambia. Un setup rieseguito dopo il merge registra
i file che installa; i file installati prima restano senza registro finché non si adottano (qui
sotto). Lo script cambia solo il contenuto dei file che ci sono: un parametro che cambia una
destinazione, un utente o un percorso (per esempio `SYSTEMD_DIR` o `DEVLOOP_PROJECTS_DIR`) lo
rifiuta senza cambiare nulla, perché vorrebbe spostare o togliere file, e quel cambio resta una
migrazione a sé, con il setup o con la sezione di questa guida che lo descrive.

### Comandi

Come root, dal checkout dell'operatore, che deve avere i commit da cui i file sono stati installati
(`git -C <checkout> fetch origin`); `<parametri>` è il file dei parametri del progetto.

**L'adozione dei file installati prima del registro**, una volta per file, finché non si rieseguono
i setup. Su un host con i setup girati a revisioni diverse la revisione di un file non si deduce da
`HEAD`, da `SOURCE_REF` né dal pin: la dà l'operatore, che sa da quale checkout ha eseguito ciascun
setup, con i parametri con cui il file è stato installato (quelli in uso, se non sono cambiati da
allora). Lo script registra la revisione senza reinstallare il file, e solo se il modello di quella
revisione, con quei parametri, riproduce il file byte per byte. I file da adottare sono quelli che
`apply-params.sh --dry-run` (passo 2 qui sotto) elenca con `ERRORE: … non ha la revisione nel
registro`:

```bash
sudo bash <checkout>/ops/host/apply-params.sh --params <parametri> --adopt <file> --revision <commit> --dry-run
sudo bash <checkout>/ops/host/apply-params.sh --params <parametri> --adopt <file> --revision <commit>
```

Se lo script dice `non riproduce` o `non è un commit`, la revisione o i parametri non sono quelli
dell'installazione: niente è registrato, e non si prova un'altra revisione a caso. Ci si ferma e si
chiede all'operatore la revisione giusta; in alternativa l'operatore riesegue il setup che installa
il file, sapendo che installa tutto dal suo checkout. Le copie dei parametri non si adottano.

**L'applicazione di un parametro cambiato**, dentro la manutenzione dell'host ([Ogni cambio con un
passo sull'host](#ogni-cambio-con-un-passo-sullhost)), per il progetto i cui parametri cambiano:

1. **i parametri nuovi**: prima di cambiare il parametro, una copia a parte del file dei
   parametri in uso (`cp <parametri> <parametri di prima>`, fuori dalle copie di root dei
   parametri) resta come `<parametri di prima>`, per la prova, la scrittura e il rollback; poi il
   parametro si cambia in `<parametri>`. Non si usa come `<parametri di prima>` una copia di root
   `params.env` (per esempio `WATCHDOG_OPS_DIR/params.env`): lo script la sostituisce con i
   parametri nuovi, e il rollback non avrebbe più quelli di prima; lo script la rifiuta;

2. **la prova**: le righe `ok: <file>: da <modello> della revisione <commit>, con i parametri
   nuovi` e il contenuto che scriverebbe, solo nei file che cambiano. Un `ERRORE` o un rifiuto
   (`cambiano …`, `non riproduce`, `è cambiato dopo l'installazione`) vuol dire che l'host non
   corrisponde al registro o ai parametri di prima: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/apply-params.sh --params <parametri> --previous <parametri di prima> --dry-run
   ```

3. **la scrittura**, con la stessa riga di comando senza `--dry-run`; poi le righe `da fare a
   mano:` che lo script stampa: `systemctl restart <SERVICE_NAME>` con l'unità o la drop-in
   cambiata (dentro la manutenzione lo fa `maintenance end`), `systemctl restart
   devloop-role-sentinel@<progetto>.service` con la copia dei parametri del watchdog cambiata;

4. **la verifica**: `sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps`,
   senza `ERRORE`. `check-host.sh` confronta i file con i modelli del checkout da cui gira: un
   avviso su un file installato da un'altra revisione è atteso.

**Rollback**: lo stesso comando con i due file scambiati (`--params <parametri di prima>
--previous <parametri>`), che rimette i file di prima dalla stessa revisione; poi gli stessi
riavvii. `<parametri di prima>` è la copia a parte del passo 1, rimasta com'era.

## I turni in unità systemd temporanee (#742)

Il passo sull'host di #742, secondo l'[ADR 0011](../../docs/adr/0011-turni-in-unita-systemd-temporanee.md)
(decisioni D1-D5 e D8). Con la chiave `[agent_user] turn_helper` nell'overlay, devloop avvia ogni
turno delle CLI degli agent e il comando dei test con l'helper di root dell'host, in un'unità
systemd temporanea `devloop-turn-<progetto>-<id>.service` nella slice `devloop-turns.slice`:
alla fine del turno il cgroup si chiude e nessun processo del turno sopravvive, l'unità ha un
`/tmp` e un `/var/tmp` suoi su disco sotto `$STATE_DIR/turn-tmp` (rimossi alla sua fine, anche
dopo un arresto per memoria o per timeout), un `/dev/shm`, un namespace dei PID e un `/proc` suoi,
e un limite di memoria. Il modello è nella
[reference](../../docs/devloop/reference.md#turn-units).

Il passo aggiunge, con `setup-agent-user.sh`:

- **l'helper** `TURN_HELPER` (per default `/usr/local/sbin/devloop-turn-unit`, con `PROJECT`
  `-<progetto>`), 755 di root, composto da `ops/host/turn-unit.sh` con i parametri del progetto;
- **la regola** nel sudoers dell'utente degli agent (`AGENT_SUDOERS_FILE`): l'utente devloop avvia
  l'helper come root, senza `SETENV`;
- **la slice** `devloop-turns.slice` in `SYSTEMD_DIR`, una per host, con `TURNS_MEMORY_MAX`, e
  `systemctl daemon-reload`;
- **la directory** `$STATE_DIR/turn-tmp`, 700 di root, dei `/tmp` dei turni.

I parametri nuovi hanno i default della decisione D3 (`TURN_MEMORY_HIGH=40%`,
`TURN_MEMORY_MAX=50%`, `TURN_SWAP_MAX=0`, `TURNS_MEMORY_MAX=75%`, `ops/params.env.example`): si
scrivono in `params.env` solo per un valore diverso. Il passo vuole **systemd 257 o successivo**
(`PrivatePIDs=`, [Piattaforma verificata](../README.md#piattaforma-verificata)): con una versione
precedente `check-host.sh` lo segnala come errore, e il passo si ferma prima di scrivere la chiave.

devloop mergia la PR di #742 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)). Senza la chiave il codice nuovo avvia i turni con
`sudo -u` come prima: il pin a mano si fa prima di scrivere la chiave, che il codice di prima
rifiuterebbe.

Fuori da questo passo: la home sigillata (D6) e `cron`/`at` (D7), nella sezione [La home
sigillata e cron e at dell'utente degli agent
(#792)](#la-home-sigillata-e-cron-e-at-dellutente-degli-agent-792).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #742), dentro la manutenzione
dell'host, **per ogni progetto dell'host** con l'utente degli agent, con il suo file di parametri
`<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>` (con la manutenzione aperta è già fermo).
   Nessun turno deve girare durante il passo;

2. **l'helper, la slice, la directory e il sudoers**, prima con `--dry-run`. Le azioni nuove
   sono la scrittura di `TURN_HELPER` e della slice, il `systemctl daemon-reload`, la directory
   `turn-tmp` e il sudoers con la regola dell'helper; fra le cose da fare a mano, la chiave
   `[agent_user] turn_helper` (passo 5). Una riga `da fare a mano: systemd <versione>` vuol dire
   una versione precedente alla 257: ci si ferma e si chiede all'operatore. Un'altra azione che il
   passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede
   all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri>
   ```

   Se il progetto ha il coordinatore, anche la sua copia di root di `ops/`, da cui esegue
   `check-host.sh --read-only`: le sole azioni nuove sono le copie di `host/turn-unit.sh` e di
   `host/devloop-turns.slice`, i modelli che `check-host.sh` confronta con l'helper e la slice.
   Senza, `check-host.sh` segnala come errore i due file che mancano nella copia:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta come root, `devloop --project <progetto> pin
   origin/main` (il comando dell'host); senza, come utente `DEVLOOP_USER`, `devloop pin
   origin/main`. Il servizio resta fermo;

4. **la verifica e le prove** (passi 3.7 e 3.8 dell'ADR): `check-host.sh` avvia con l'helper le
   unità di prova (le CLI e la sandbox di codex, il comando dei test, un processo staccato con
   `setsid`, `/tmp`, `/var/tmp` e `/dev/shm`, `crontab` e `at`, la memoria, la prova avversaria del
   `/proc` fra due unità) e controlla i file:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Nel passo *Turni in unità systemd temporanee* l'unico `ERRORE` atteso è quello della chiave
   che manca nell'overlay. Ogni altro `ERRORE` del passo, una prova compresa, ferma il passo: la
   chiave non si scrive, e si torna all'operatore (ADR 0011, Q1 e Q9). Il loop può ripartire
   senza la chiave, con i turni come prima (passo 6);

5. **la chiave**, solo dopo le prove riuscite e dopo il pin del passo 3, nell'overlay
   `<STATE_DIR>/config.local.toml`, nella tabella `[agent_user]` che già nomina l'utente degli
   agent, con il valore di `TURN_HELPER` (il default, o quello dei parametri):

   ```toml
   [agent_user]
   turn_helper = "/usr/local/sbin/devloop-turn-unit"
   ```

   Poi `check-host.sh` di nuovo, senza nessun `ERRORE` nel passo;

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, e la verifica
   della regola: il servizio `active`, e in `run.log` dello `state_dir` nessun `Traceback` né
   `ALERT:`. Un `devloop: the helper of the turn units … sweep failed` all'avvio vuol dire che
   l'helper non gira come root dal sudoers, o che un'unità rimasta non si ferma: lo si dice
   all'operatore.

**I limiti di memoria cambiati dopo** si applicano con [Applicare un parametro cambiato
(#740)](#applicare-un-parametro-cambiato-740): `apply-params.sh` rigenera l'helper e la slice
(`TURN_MEMORY_HIGH`, `TURN_MEMORY_MAX`, `TURN_SWAP_MAX`, `TURNS_MEMORY_MAX`), a loop fermo. Un
turno legge i limiti dell'helper al suo avvio.

**Rollback**: la chiave `turn_helper` si toglie dall'overlay **prima** del pin della copia di
prima, che la rifiuterebbe; poi il pin della copia di prima. L'helper, la slice, la directory e la
regola del sudoers possono restare: senza la chiave devloop non li usa. Per toglierli,
`setup-agent-user.sh` dal checkout della versione di prima riscrive il sudoers senza la regola;
l'helper (`TURN_HELPER`), la slice (con `systemctl daemon-reload`) e la directory `turn-tmp` si
rimuovono a mano, a loop fermo.

### Un host con l'helper di prima (#810)

Con #810 l'unità del turno passa da `ProcSubset=pid` a `ProcSubset=all` (ADR 0011, sezione 1.6 e
D8): con `pid` il `/proc` dell'unità non ha `/proc/sys`, e la sandbox di codex non parte. La prova
di `check-host.sh` usa la forma attuale del comando, `codex sandbox`, e verifica il confinamento:
una scrittura nel worktree dell'unità deve riuscire, una fuori deve fallire. Su un host dove
l'helper di #742 è già installato, `check-host.sh` segnala l'helper diverso dal modello finché
non si riscrive.

Come root, dal checkout dell'operatore aggiornato con il merge di #810, dentro la manutenzione
dell'host, **per ogni progetto dell'host** con l'utente degli agent, con il suo file di
parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**, come al passo 1 dei comandi qui sopra;
2. **l'helper**: `setup-agent-user.sh`, prima con `--dry-run`. L'unica azione nuova attesa è la
   scrittura di `TURN_HELPER`; un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore. Se il progetto ha il
   coordinatore, anche `setup-coordinator.sh`, con le sole copie di `host/check-host.sh` e
   `host/turn-unit.sh` come azioni nuove:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **il pin a mano**, come al passo 3 dei comandi qui sopra;
4. **la verifica e le prove**:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Nel passo *Turni in unità systemd temporanee* servono le righe `ok: la sandbox di codex si
   attiva in un'unità dell'helper` e `ok: un'unità non vede i processi di un'altra, né il suo /tmp
   e il suo worktree attraverso /proc`. L'unico `ERRORE` atteso è quello della chiave che manca
   nell'overlay, se non è ancora scritta. Ogni altro `ERRORE` del passo, una prova compresa, ferma
   il passo: la chiave non si scrive, e si torna all'operatore (ADR 0011, Q1);
5. **la chiave**, se manca, come al passo 5 dei comandi qui sopra, poi `check-host.sh` di nuovo,
   senza nessun `ERRORE` nel passo;
6. **la fine della manutenzione**, come al passo 6 dei comandi qui sopra.

### Un host con l'helper di prima (#818)

Con #818 l'unità del turno monta il `/tmp` e il `/var/tmp` del turno anche al loro percorso
reale sotto `$STATE_DIR/turn-tmp`, su un tmpfs vuoto di root che copre `turn-tmp` nell'unità
(ADR 0011, passo 3.1): bwrap, la sandbox di codex, ricostruisce il socket del demone di codex
(`/tmp/codex-daemon-<uid>`) da quel percorso, e senza si ferma con `Can't mkdir parents for
$STATE_DIR/turn-tmp/<unità>/tmp/codex-daemon-<uid>: Permission denied`. Il `/tmp` resta su disco
(D8) e `turn-tmp` resta 700 di root sull'host. La prova avversaria del `/proc` di `check-host.sh`
tenta anche il `/tmp` dell'altra unità al suo percorso reale. Su un host dove l'helper è già
installato, `check-host.sh` segnala l'helper diverso dal modello finché non si riscrive.

I passi sono quelli di [Un host con l'helper di prima (#810)](#un-host-con-lhelper-di-prima-810),
dal checkout dell'operatore aggiornato con il merge di #818, con le stesse azioni nuove attese
(la scrittura di `TURN_HELPER`; con il coordinatore, le copie di `host/check-host.sh` e
`host/turn-unit.sh`) e le stesse righe `ok:` richieste al passo 4.

### Un host con l'helper di prima (#895)

Con #895 l'unità del turno non ha più `PartOf=` il servizio di devloop (ADR 0011, sezione 1.1 e
Q4). Con `PartOf=` uno stop voluto del servizio (`devloop --project <progetto> role disable`,
`enable` o `switch`, la manutenzione, la pausa) arrivava subito anche ai turni in corso: la CLI
finiva con 143, il turno era un `tool_failure` e serviva un `/devloop retry`. Senza, lo stop manda
`SIGTERM` al solo dispatcher (`KillMode=mixed` dell'unità del servizio, che non cambia), che
aspetta la fine delle azioni in corso, i loro turni compresi. Le unità rimaste da un dispatcher
ucciso le ferma lo sweep alla partenza di `tick` e `run`, come prima. Su un host dove l'helper è
già installato, `check-host.sh` segnala l'helper diverso dal modello finché non si riscrive, e
fino ad allora uno stop del servizio interrompe ancora i turni. Nessuna chiave nuova dell'overlay
né del file del progetto, nessuna unità del servizio e nessun sudoers nuovi.

I passi da 1 a 6 sono quelli di [Un host con l'helper di prima
(#810)](#un-host-con-lhelper-di-prima-810), dal checkout dell'operatore aggiornato con il merge di
#895, con le stesse azioni nuove attese (la scrittura di `TURN_HELPER`; con il coordinatore, le
copie di `host/check-host.sh` e `host/turn-unit.sh`) e, al passo 4, nessun `ERRORE` nel passo
*Turni in unità systemd temporanee*. Poi:

7. **la verifica con un turno in corso**, dopo la fine della manutenzione. Quando `devloop
   --project <progetto> status` mostra un'azione in corso e `systemctl list-units --plain
   --no-legend 'devloop-turn-<progetto>-*'` un'unità di turno attiva, `devloop --project
   <progetto> maintenance start "Verifica dello stop con un turno in corso (#895)"`. Il comando
   aspetta che il servizio si fermi: in `run.log` dello `state_dir`, dopo `stop requested
   (SIGTERM): no further tick` e `waiting for … to end`, il turno arriva alla sua fine (nessuna
   uscita 143, nessun `tool_failure` né escalation del turno), e dopo lo stop la lista delle unità
   di turno del progetto è vuota. Poi `devloop --project <progetto> maintenance end`. Un turno
   finito con 143 vuol dire che l'helper installato è ancora quello di prima: lo si dice
   all'operatore. L'agent dell'host non usa `role switch`, `disable` né `enable` per la prova
   ([Le ACL dell'overlay nei cambi dei ruoli (#885)](#le-acl-delloverlay-nei-cambi-dei-ruoli-885));
8. **i due episodi del 2026-12-06** (#895), da riportare all'operatore senza dettagli dell'host:
   in `run.log` e nel giornale delle unità di turno (`journalctl -u 'devloop-turn-<progetto>-*'`
   per quel giorno), alle 11:04 lo stop del `role disable coordinator` e l'uscita 143 del turno di
   #874, alle 09:32 lo stop della manutenzione e il preflight arrivato alla fine: se il preflight
   girava in quel momento in un'unità di turno, o solo nel dispatcher, e se la chiave
   `[agent_user] turn_helper` era già nell'overlay.

**Rollback**: i passi 2 e 3 di [#810](#un-host-con-lhelper-di-prima-810) dal checkout della
versione di prima rimettono l'helper con `PartOf=`, e con esso l'interruzione dei turni a uno stop
del servizio.

### Un host con l'helper di prima (#1174)

Con #1174 l'helper, quando un'unità finisce con `Result=oom-kill`, aggiunge alla sua ultima riga
`oom_limit=turn`, `turns` o `unknown`: il limite che ha fatto agire l'OOM killer, dal campo
`oom_memcg` della riga `oom-kill:` del log del kernel (`journalctl -k`) che nomina l'unità. Con
`turns` è il limite comune della slice dei turni (`TURNS_MEMORY_MAX`, ADR 0011, sezione 2.2),
non quello del turno; il dispatcher lo scrive nell'escalation e nell'avviso dei test, e con
`unknown`, o con l'helper di prima, che non scrive il campo, dichiara la causa non determinata.
La riga del kernel resta nel journal dell'host. Nessun parametro, chiave dell'overlay, unità,
slice né sudoers nuovi: cambiano solo l'helper e la prova di `check-host.sh`. Su un host dove
l'helper è già installato, `check-host.sh` segnala l'helper diverso dal modello finché non si
riscrive, e fino ad allora ogni turno fermato per memoria ha la causa non determinata.

I passi da 1 a 6 sono quelli di [Un host con l'helper di prima
(#810)](#un-host-con-lhelper-di-prima-810), dal checkout dell'operatore aggiornato con il merge di
#1174, con la sola scrittura di `TURN_HELPER` come azione nuova attesa di `setup-agent-user.sh`
(il coordinatore è ritirato, `setup-coordinator.sh` non serve) e, al passo 4, nel passo *Turni
in unità systemd temporanee*, la riga `ok: l'helper attribuisce l'OOM della prova al limite del
turno` dopo quella di `Result=oom-kill`. Un'`ATTENZIONE` al suo posto vuol dire che il log del
kernel non ha la riga `oom-kill:` dell'unità di prova (un journal che non raccoglie il log del
kernel, per esempio): i turni restano come prima, con la causa non determinata, e lo si riporta
all'operatore senza dettagli dell'host. Nessuna chiave da scrivere al passo 5.

**Rollback**: i passi 2 e 3 di [#810](#un-host-con-lhelper-di-prima-810) dal checkout della
versione di prima rimettono l'helper senza `oom_limit`: il dispatcher dichiara non determinata la
causa di ogni turno fermato per memoria.

## La home sigillata e cron e at dell'utente degli agent (#792)

Il passo 3 del piano dell'[ADR 0011](../../docs/adr/0011-turni-in-unita-systemd-temporanee.md)
(decisioni D6 e D7): ciò che il cgroup dell'unità del turno non copre, cioè ciò che un turno
lascia scritto nella home dell'utente degli agent e i lavori che un altro servizio avvia per lui
fuori da un turno. Il modello è nella
[reference](../../docs/devloop/reference.md#turn-units) («What the cgroup does not cover»).
Il passo non cambia l'overlay: lo fa `setup-agent-user.sh`, e `check-host.sh` lo verifica. Il
codice nuovo di devloop, prima di ogni turno, controlla come l'utente degli agent anche la radice
della home, con le stesse liste (`HOME_SEALED` e `HOME_ALLOWED` di `devloop/agentuser.py`): una
voce fuori dalle liste, o un file della shell o di avvio che non è di root, rifiuta il turno con
un'escalation `configuration` che la nomina. Per questo lo script va eseguito prima del pin: su
una home non ancora sigillata (per esempio con `.bashrc` e `.profile` dell'utente degli agent,
copiati da `/etc/skel`) il codice nuovo rifiuterebbe ogni turno.

- **La radice della home** (D6). I file della shell e di avvio (`AGENT_HOME_SEALED` di
  `ops/lib.sh`: `.profile`, `.bashrc` e gli altri file di bash e zsh, `.inputrc`,
  `.pam_environment`, `.gitconfig`, tutta `.config`, `.ssh`, `.npmrc`, `.yarnrc`, `.yarnrc.yml`,
  `.pip`, `.pydistutils.cfg`, `.curlrc`, `.wgetrc`) diventano di root, del gruppo dell'utente
  degli agent, leggibili e non scrivibili, come le voci sigillate delle CLI; quelli che mancano
  diventano un segnaposto di root del loro tipo (un file vuoto o una directory vuota). Un file
  che c'è già (per esempio `.bashrc` e `.profile` copiati da `/etc/skel` alla creazione
  dell'utente) resta con il suo contenuto. Oltre a questi, alle directory delle CLI e a
  `.local`, la radice della home può contenere solo le voci di `AGENT_HOME_ALLOWED`
  (`.claude.json` e i suoi temporanei, `.cache`, `.npm`, le storie delle sessioni interattive):
  lo script segnala le altre con il comando per toglierle, e `check-host.sh` le segnala come
  errori.
- **`cron`, `at` e il linger** (D7). L'utente degli agent in `/etc/cron.deny` (creato se manca)
  e in `/etc/at.deny` se esiste (senza `/etc/at.allow` né `/etc/at.deny` `at` ammette solo
  root, e lo script non crea `at.deny`, che aprirebbe `at` agli altri utenti); il linger tolto
  con `loginctl disable-linger`. Lo script non cambia un `/etc/cron.allow` o `/etc/at.allow`
  che lo nomina e non toglie i lavori in coda: li segnala da fare a mano. `NoNewPrivileges=yes`
  dell'unità, già messo da #742, resta il primo strato.

devloop mergia la PR di #792 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #792), dentro la manutenzione
dell'host, **per ogni progetto dell'host** con l'utente degli agent, con il suo file di parametri
`<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)). Più progetti con lo stesso
`AGENT_USER` lo condividono: il secondo passaggio trova già fatto ciò che il primo ha fatto.

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>` (con la manutenzione aperta è già fermo).
   Nessun turno deve girare durante il passo;

2. **lo script, in prova**:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri> --dry-run
   ```

   Le azioni nuove attese sono, nel passo *Istruzioni, configurazione e binari delle CLI*, il
   `chown -hR` e il `chmod -R g+rX,go-w` dei file della shell e di avvio che esistono e
   l'`install` dei segnaposto di quelli che mancano, tutti in `$AGENT_HOME`; nel passo *cron, at e
   linger*, l'`install` di `/etc/cron.deny` se manca, la riga dell'utente degli agent aggiunta a
   `/etc/cron.deny` e a `/etc/at.deny` se non c'è, e `loginctl disable-linger` se ha il linger.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci
   si ferma e si chiede all'operatore;

3. **le voci da guardare prima della chiusura**. Fra le cose da fare a mano della prova:
   - una voce della radice di `$AGENT_HOME` che non è nella lista `AGENT_HOME_ALLOWED`: si dice
     all'operatore, con il nome e il tipo e senza il contenuto, e si aspetta la sua decisione.
     Se è di una CLI o dei test, si aggiunge alla lista con una PR, e il passo riprende dopo il
     suo merge; altrimenti l'operatore la fa togliere con il comando che lo script stampa (come
     l'utente degli agent, a loop fermo, dopo aver fermato i suoi processi, che lo script
     segnala nel passo *Processi*);
   - un `/etc/cron.allow` o `/etc/at.allow` che nomina l'utente degli agent, o un suo lavoro in
     coda: si dice all'operatore, che lo toglie lui (un allow file dell'host serve anche ad altri
     utenti);
   - un file della shell o di avvio che esiste già e che lo script sta per sigillare con il suo
     contenuto: finora l'utente degli agent, quindi ogni turno, poteva scriverlo. Se il suo
     contenuto non è quello di `/etc/skel` (`sudo diff /etc/skel/.bashrc <file>`, e così per
     `.profile` e `.bash_logout`) o il file non c'è in `/etc/skel`, lo si dice all'operatore
     prima di sigillarlo, senza riportarne il contenuto;

4. **lo script**, dopo le decisioni del passo 3:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri>
   ```

5. **il pin a mano**, con la manutenzione aperta come root, `devloop --project <progetto> pin
   origin/main` (il comando dell'host); senza, come utente `DEVLOOP_USER`, `devloop pin
   origin/main`. Da qui devloop controlla la radice della home prima di ogni turno, e il pin
   automatico riprende;

6. **la verifica**:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Nessun `ERRORE` nei passi *Radice della home* (un segnaposto che manca, che non è di root o
   che l'utente degli agent può scrivere o sostituire; una voce fuori dalle liste) e *cron, at e
   linger* (l'utente degli agent che può usare `cron` o `at`, un suo lavoro in coda, il linger).
   Un `ERRORE` di questi passi si dice all'operatore, e la manutenzione resta aperta finché non
   decide;

7. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, e la verifica
   della regola: il servizio `active`, e in `run.log` dello `state_dir` nessun `Traceback` né
   `ALERT:`. Al primo turno di ogni CLI, controllare che non fallisca con un `permission denied`
   su un file della radice della home o di `~/.config`, e che non sia rifiutato con
   un'escalation `configuration` per una voce della radice della home: una CLI che deve
   scriverne una vuole quella voce fra quelle ammesse, con una PR, e intanto si torna indietro
   come qui sotto.

**Rollback**: a loop fermo, il pin a mano del commit di prima del merge di #792, che non controlla
la radice della home prima dei turni; poi, per rendere all'utente degli agent un file della shell
o di avvio, `chown <AGENT_USER>:<gruppo> $AGENT_HOME/<file>` (con il codice di #792 fissato,
devloop rifiuterebbe i turni per quel file); un segnaposto vuoto si può rimuovere come root. La riga dell'utente degli agent in `/etc/cron.deny` e `/etc/at.deny` si
toglie a mano, se l'operatore lo decide; `/etc/cron.deny` creato dal passo si può rimuovere.

## La sezione Developing devloop del README (#797)

Con #797 (ADR 0009, Q3, decisione P7) la sezione di sviluppo del README si chiama "Developing
devloop", e l'esempio del file di progetto e dell'overlay di devloop sta in
[`ops/host/devloop/`](devloop/project.toml). Il codice fissato non cambia comportamento, ma il
file di progetto dello `state_dir` di devloop su questo host nomina la sezione per titolo in
`[prompts] instructions`, e i suoi commenti citano l'esempio con il percorso di prima: nessuno
dei due si aggiorna con il pin.

**Fra il merge e il passo.** devloop non controlla che la sezione nominata esista: `[prompts]` è
un dato del progetto, che il prompt riporta così com'è
([docs/devloop/reference.md](../../docs/devloop/reference.md#project-data-in-the-prompts)). Con
il file di progetto di prima, i turni di implement, preflight, review, review consultiva e
conclave chiedono di leggere la sezione "Developing SSDLC", che il README di `main` e dei
worktree nuovi non ha più: il turno non fallisce e devloop non scrive niente nel log o
sull'`alert_issue`. L'agent non trova la sezione e la **salta in silenzio**, o ne cerca una simile
a sua discrezione. Lo stesso vale nell'altro verso dopo il passo: i turni di fix, sync e review
sulle PR aperte prima del merge leggono il README del loro branch, che ha ancora il titolo di
prima finché non si allinea a `main`.

**Per evitarlo** il passo si fa **prima del merge**, con una forma della riga che vale per
entrambi i titoli (passo 3). Dopo il merge, quando nessuna PR aperta ha un branch di prima,
la riga può prendere la forma dell'esempio, con gli stessi passi; non è necessario. Se il merge è
già avvenuto, il passo si fa appena possibile, con gli stessi comandi: fino ad allora vale la
finestra descritta sopra.

### Comandi

Dentro la manutenzione dell'host ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)),
per il progetto di devloop, come l'utente del dispatcher, proprietario del file di progetto;
`<state_dir>` è lo `state_dir` del progetto (`$STATE_DIR` dei parametri):

1. **Quando.** Lo SHA-256 del file di progetto è nella versione della policy
   ([docs/devloop/reference.md](../../docs/devloop/reference.md#project-file)): anche un cambio
   dei soli commenti fa decadere le approvazioni delle PR aperte. Meglio con la coda vuota.
2. **Copia del file di prima**, per il rollback:

   ```bash
   cp -p <state_dir>/project.toml <state_dir>/project.toml.prima-797
   ```

3. **La riga di `instructions`** nella tabella `[prompts]` del file di progetto diventa:

   ```toml
   instructions = ['`AGENTS.md`', 'the README section "Developing devloop" ("Developing SSDLC" in a branch older than #797)']
   ```

   I prompt chiedono così di leggere la sezione con il titolo nuovo, e un branch di prima la trova
   con il titolo che ha. La forma dell'esempio, da usare quando nessuna PR aperta ha un branch di
   prima del merge, è quella di [`ops/host/devloop/project.toml`](devloop/project.toml).
4. **I commenti.** `grep -n 'ops/host/' <state_dir>/project.toml` elenca i rimandi all'esempio:
   ognuno che non cita `ops/host/devloop/` si aggiorna a `ops/host/devloop/`, con lo stesso nome
   di file. Sono solo commenti: la configurazione non cambia.
5. **Verifica**, come root: `devloop --project <progetto> status` legge il file di progetto e
   finisce senza `invalid config`; `diff <state_dir>/project.toml.prima-797
   <state_dir>/project.toml` mostra solo la riga di `instructions` e i commenti.

Dopo il merge, il pin a mano come in [Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost): la PR dichiara il passo, e devloop non fa il pin
automatico finché l'operatore non lo fa.

**Rollback**: `cp -p <state_dir>/project.toml.prima-797 <state_dir>/project.toml`, dentro la
manutenzione; la copia fissata di prima e quella di #797 accettano entrambi i file.

## Le misure temporanee (#838)

Con #838 una misura temporanea dell'operatore porta con sé il motivo e la fine, e devloop la
ricorda finché resta ([docs/devloop/guide.md](../../docs/devloop/guide.md#temporary-measures)):
`devloop --project <progetto> pause`, `role stop` e `role disable` accettano `--reason` e
`--until` e registrano la misura nel registro dello `state_dir` (`measures.json`, con `devloop
measure add`, come l'utente `DEVLOOP_USER`); `resume`, `role start` e `role enable` chiudono la
registrazione. Una chiave dell'overlay cambiata a mano in una procedura si registra con `devloop
--project <progetto> measure add <chiave> --what … --reason … --until …` e si chiude con `measure
close <chiave>`, come `[pin] auto = false` in [Worktree senza configurazione delle CLI
(GHSA-3xpr-v9h8-27jh)](#worktree-senza-configurazione-delle-cli-ghsa-3xpr-v9h8-27jh). `devloop
status` e il riepilogo di `[report] issue` elencano le misure; il timer
`devloop-maintenance@<progetto>.timer` esegue ogni 5 minuti anche `measure check`: l'avviso
all'operatore (`devloop notify`, una volta per intervallo di `[notify]`) delle misure con la data
di fine passata e, durante la pausa, quando nessun tick lo pubblica, il riepilogo, al più ogni
`[report] interval` minuti. Un avviso, mai un ripristino: togliere la misura resta un atto
dell'operatore.

Servono il comando `devloop` nuovo, con `--reason`, `--until` e la registrazione, e l'unità nuova
`devloop-maintenance@.service`, con `measure check`; poi la copia fissata con #838, che conosce
`devloop measure`. Prima del pin il comando nuovo funziona lo stesso: dice che la misura è messa ma
non registrata, e l'unità ignora l'esito di `measure check`. Nessuna chiave nuova dell'overlay né
del file del progetto, nessun sudoers e nessuna ACL. devloop mergia la PR di #838 come le altre, ma
non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #838), **per ogni progetto
dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo,
con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Le misure temporanee
   (#838)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il comando `devloop` e l'unità**, prima con `--dry-run`: le azioni nuove sono la riscrittura
   del comando `devloop` e di `devloop-maintenance@.service`, con `systemctl daemon-reload`.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si
   ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta, come root: `devloop --project <progetto> pin
   origin/main`. Il pin a mano fa riprendere il pin automatico;

4. **la verifica**: nessun `ERRORE` di `check-host.sh`, con le righe `ok` del comando `devloop` e
   di `devloop-maintenance@.service`; poi una misura di prova con la data di fine passata, il
   controllo periodico eseguito a mano, e la chiusura:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> measure add prova-838 --what "prova del registro (#838)" \
       --reason "verifica del passo sull'host" --until 2000-01-01
   systemctl start devloop-maintenance@<progetto>.service
   devloop --project <progetto> measure list
   devloop --project <progetto> measure close prova-838
   ```

   `measure list` mostra la misura di prova con `(past: a notice to the operator, nothing is
   undone)`; con `[notify]` nell'overlay `journalctl -u devloop-maintenance@<progetto>.service`
   ha la riga `notify: measure-expired:prova-838:946771200 sent on telegram` e l'operatore riceve
   l'avviso. `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`;

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`.

La prova con la pausa e lo stop di un ruolo la fa l'operatore, di persona, quando la decide:
l'agent dell'host non mette in pausa il progetto e non ferma i ruoli. Per esempio `devloop
--project <progetto> pause --reason "prova di #838" --until <ieri>`, poi `devloop --project
<progetto> measure list` e `systemctl start devloop-maintenance@<progetto>.service`: l'avviso
arriva, la pausa resta, e con `[report] issue` il riepilogo, aggiornato durante la pausa, ha la
sezione *Misure temporanee attive*; `devloop --project <progetto> resume` toglie la pausa e chiude
la registrazione. Lo stesso con `role stop <ruolo> --reason … --until …` e `role start <ruolo>`.

**Rollback**: il passo 2 dal checkout della versione di prima rimette il comando e l'unità di
prima, e il pin della versione di prima il codice di prima. Il registro `measures.json` dello
`state_dir` resta, senza effetto, finché l'operatore non lo toglie.

## Il /tmp condiviso e le cache degli agent (#787)

Sull'host `/tmp` è un tmpfs: occupa RAM, e i turni e i test che girano fuori da un'unità con il
suo `/tmp` privato ([I turni in unità systemd temporanee (#742)](#i-turni-in-unità-systemd-temporanee-742),
ADR 0011, D8) vi lasciano le loro cache (`jest_*`, `node-compile-cache`,
`v8-compile-cache-<uid>`), senza limiti e senza pulizia. Il 2026-12-02 si è riempito, e il commit
di un turno già riuscito è fallito con `ENOSPC` copiando l'indice del worktree in `/tmp`. Con #787:

- **i file temporanei del dispatcher** (la copia dell'indice da cui calcola l'albero del commit e
  l'indice di un merge a tre vie) stanno in `$STATE_DIR/dispatcher-tmp`, che devloop crea da sé con
  mode `700`, mai in `/tmp` ([reference](../../docs/devloop/reference.md#parallel-actions));
- **`check-host.sh` avvisa** quando `/tmp` è un tmpfs occupato oltre l'80%, e per ogni directory
  dell'utente degli agent direttamente sotto `/tmp` non modificata da più di 7 giorni, senza
  seguire link. Sono avvisi (`ATTENZIONE`): il codice di uscita non cambia;
- **`clean-agent-tmp.sh` toglie le cache** dell'utente degli agent: solo le directory `jest_*` e
  `*-compile-cache*` direttamente sotto `/tmp`, di `AGENT_USER`, senza seguire link; i nomi
  restano delimitati da NUL fino alla cancellazione, e ognuno si verifica di nuovo prima di
  toglierlo (un nome con un a capo resta una voce sola). Si ferma,
  senza togliere nulla, se il progetto non è nella manutenzione dell'host, se il servizio non è
  fermo o se un processo di `AGENT_USER` è in corso (un turno, un comando dei test), e quando non
  riesce ad accertarlo. `AGENT_USER` è di un solo progetto (gli script si fermano se un'altra
  installazione dell'host lo usa): la manutenzione di quel progetto basta. Nessuna automazione
  periodica: la pulizia si esegue su richiesta dell'operatore.

Nessuna chiave nuova dell'overlay né del file del progetto, nessun sudoers e nessuna ACL. Il
passo è il pin della copia con #787 e la verifica sull'host, senza riempire `/tmp`; la pulizia,
quando l'operatore la chiede. devloop mergia la PR di #787 come le altre, ma non fa il pin
automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio
con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3. Le copie di root
di `ops/` dei ruoli si aggiornano, perché `lib.sh` e `check-host.sh` cambiano.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #787), **per ogni progetto
dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo,
con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il /tmp condiviso e le
   cache degli agent (#787)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono solo le copie
   (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, `WATCHDOG_OPS_DIR`), con `lib.sh` e, per il
   coordinatore, `host/check-host.sh` nuovi. `setup-coordinator.sh` si esegue solo se il progetto
   ha il coordinatore, e trova già fatto ciò che `setup-supervisor.sh` ha fatto. Un'altra azione
   che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e si
   chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica degli avvisi**: nessun `ERRORE` nuovo di `check-host.sh`, le righe `ok` delle
   copie di root, e nel passo «/tmp condiviso» una riga `ok` o `ATTENZIONE` sull'occupazione e
   una sulle directory vecchie dell'utente degli agent:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Un `ATTENZIONE` qui non ferma il passo: si riporta all'operatore, che decide se eseguire il
   passo 5;

5. **la pulizia**, solo se l'operatore l'ha chiesta, con la manutenzione ancora aperta, prima con
   `--dry-run`, che verifica le condizioni ed elenca le directory che toglierebbe:

   ```bash
   sudo bash <checkout>/ops/host/clean-agent-tmp.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/clean-agent-tmp.sh --params <parametri>
   ```

   Se il `--dry-run` elenca qualcosa che non è una directory `jest_*` o `*-compile-cache*` di
   `AGENT_USER` in `/tmp`, o lo script si ferma su una condizione (`ERRORE`, uscita 1), non si
   forza: ci si ferma e si chiede all'operatore. Un processo di `AGENT_USER` in corso a servizio
   fermo è un turno o un test rimasto: lo valuta l'operatore. Poi `check-host.sh` come al passo 4;

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`;

7. **la verifica dei temporanei del dispatcher**, dopo il primo commit di un turno (una PR nuova o
   una correzione pubblicata), come root:

   ```bash
   stat -c '%a %U' <STATE_DIR>/dispatcher-tmp
   ls -A <STATE_DIR>/dispatcher-tmp
   ```

   `stat` dice `700` e l'utente `DEVLOOP_USER`, e `ls -A` elenca solo il `.gitignore` (`*`) che
   devloop vi scrive, o al più anche la directory di un commit in corso. `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`; `<STATE_DIR>` è
   lo `state_dir` del progetto.

La pulizia si ripete, su richiesta dell'operatore, con i passi 1, 5 e 6 (senza le copie e senza
il pin).

**Rollback**: il passo 2 dal checkout della versione di prima rimette le copie di prima, e il pin
della versione di prima il codice di prima, che scrive i suoi temporanei in `/tmp`; `$STATE_DIR/dispatcher-tmp` resta, vuota e senza effetto, finché
l'operatore non la toglie. L'avviso di `check-host.sh` e lo script di pulizia non cambiano nulla
da soli. Le cache tolte non si rimettono: Jest e Node le ricreano al primo uso.

## Le ACL dell'overlay nei cambi dei ruoli (#885)

`devloop --project <progetto> role switch`, `role disable coordinator` e `role enable coordinator`
riscrivono l'overlay dello `state_dir` da un temporaneo accanto. Prima di #885 il temporaneo
prendeva solo il proprietario e il modo dell'overlay: le voci ACL che danno la lettura agli utenti
dei ruoli ([ACL dell'overlay e del file di progetto (#543)](#acl-delloverlay-e-del-file-di-progetto-543))
si perdevano, e `scripts/supervisor-token.py` e `scripts/coordinator-token.py` fallivano con
`Permission denied`. Con #885 il comando copia anche l'ACL, con `getfacl` e `setfacl`; se la copia
non riesce si ferma senza modifiche ([ops/README.md, «Il cambio»](../README.md#il-cambio)).

Il comando `devloop` dell'host è una copia di root, che il pin non cambia: serve il comando nuovo,
installato da `setup-devloop.sh`, e la copia di root del coordinatore, che lo contiene. Nessuna
chiave nuova dell'overlay né del file del progetto, nessuna unità, nessun sudoers e nessuna ACL
nuovi. Il codice di devloop non cambia: devloop mergia la PR di #885 come le altre, ma non fa il pin
automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio
con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #885), **per ogni progetto
dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo,
con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Le ACL dell'overlay nei
   cambi dei ruoli (#885)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si
   ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root di `ops/`**, solo se il progetto ha il coordinatore, prima con `--dry-run`:
   le azioni nuove sono solo la copia `COORDINATOR_OPS_DIR`, con `host/devloop-command` nuovo, e
   l'ACL di lettura dell'overlay per il coordinatore, se un cambio di prima l'ha tolta:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

4. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE` di `check-host.sh`, nel passo *Comando devloop* la riga `ok: …
   coincide con ops/host/devloop-command`, e le righe `ok: ACL user:<utente>:r-- su …` dell'overlay
   per il supervisore e, se c'è, per il coordinatore:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Se manca l'ACL del supervisore (un `role` eseguito prima di questo passo l'ha tolta),
   `setup-supervisor.sh --params <parametri>`, prima con `--dry-run`, la rimette, poi di nuovo
   `check-host.sh`. `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`;

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`.

I ruoli li sposta e li spegne solo l'operatore, di persona: l'agent dell'host non esegue `role
switch`, `disable` né `enable` per provare il passo, salvo `--dry-run`, che non cambia nulla.

**Rollback**: i passi 2 e 3 dal checkout della versione di prima rimettono il comando e la copia di
prima, che al prossimo `role` torna a perdere le ACL dell'overlay; le ACL rimesse restano.

## Le versioni dei file condivisi dell'host (#916)

Il comando `devloop` dell'host (`DEVLOOP_COMMAND`, da `host/devloop-command`) e le due unità della
manutenzione (`devloop-maintenance@.service` e `devloop-maintenance@.timer` in `SYSTEMD_DIR`)
sono uno per host e servono tutti i progetti. Prima di #916 il setup da un checkout più vecchio,
come quello di un tag, li sostituiva con le sue versioni, e gli altri progetti dell'host
giravano con un comando più vecchio del loro codice (#733). Con #916 ognuno dei tre file ha una
riga `# devloop-shared-version: N`: un intero positivo, separato per file, che parte da 1 e
cresce di 1 a ogni cambio del file. `setup-devloop.sh` (anche dentro `setup-project.sh`) la legge
dal file installato e dal modello del checkout da cui gira, e confronta i due numeri:

- un file assente si installa;
- una versione installata uguale o più vecchia si tratta come prima: il file si riscrive se è
  diverso;
- una versione installata più recente, o un file installato senza una versione leggibile, resta
  com'è: il setup lo dice con una riga `ATTENZIONE` e prosegue con il resto. Con
  `--replace-newer` lo sostituisce, e l'output lo dice. Il verdetto è lo stesso con `--dry-run`.

`check-host.sh` avvisa quando un file installato è più recente di quello del checkout da cui gira:
il progetto a un tag usa il comando più nuovo, che resta compatibile con i tag ancora serviti, e
l'avviso non è un errore.

**Quando usare `--replace-newer`.** Solo per togliere dall'host la versione installata, quando è
più recente o non si legge: una volta, con il passo qui sotto, per i file installati prima di
#916, che non hanno la riga; dal checkout più nuovo dell'host, dopo il setup da un tag di prima di
#916 (qui sotto), che lascia i tre file senza la riga; o in un rollback che deve rimettere il
comando o le unità di prima (come quello di #733), sapendo che gli altri progetti dell'host
gireranno con quella versione. Mai per il setup di un progetto a un tag più vecchio: il progetto
usa il comando più nuovo.

**Un tag di prima di #916** (il suo `ops/host/migrate.md` non ha questa sezione) non ha la
protezione: il suo setup sostituisce i tre file con le sue versioni, senza la riga della
versione, anche se quelle installate sono più recenti. Non si esegue il setup da un tag più
vecchio della copia installata; se è stato eseguito, o se la [procedura del
tag](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) lo richiede, subito dopo si rimettono le
versioni più recenti con `setup-devloop.sh` dal checkout più nuovo dell'host, con i parametri del
suo progetto e **con `--replace-newer`**: senza l'opzione quel setup lascia i tre file senza la
riga com'è, con una riga `ATTENZIONE`, e l'host resta con i file del tag. Prima con `--dry-run` e
senza l'opzione: per i tre file le sole righe `ATTENZIONE` sono `… non ha una versione leggibile
…`. Una riga `ATTENZIONE: … ha la versione N, più recente …` vuol dire che il checkout non è il
più nuovo dell'host: ci si ferma e si chiede all'operatore. Poi con `--replace-newer`, prima con
`--dry-run` (l'output dice `lo sostituisce con quello di questo checkout (--replace-newer)` per i
tre file), e infine un setup con `--dry-run` senza l'opzione, che non dà più nessuna riga
`ATTENZIONE` per i tre file:

```bash
sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri> --dry-run
sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri> --replace-newer --dry-run
sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri> --replace-newer
sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri> --dry-run
```

Il setup ordinario di un progetto al suo tag resta senza l'opzione: `--replace-newer` serve solo a
questo ripristino, dal checkout più nuovo dell'host.

Il passo è uno per host, non per progetto. Il comando `devloop` dell'host è una copia di root, che
il pin non cambia. Nessuna chiave nuova dell'overlay né del file del progetto, nessun sudoers e
nessuna ACL nuovi. Il codice di devloop non cambia: devloop mergia la PR di #916 come le altre, ma
non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout più nuovo dell'host: per l'host del repository di devloop `<checkout>`
aggiornato (`git -C <checkout> fetch origin` e `git -C <checkout> checkout --detach origin/main`,
con il merge di #916), con i parametri del suo progetto `<parametri>`; su un host di soli progetti
a un tag, il checkout del tag più nuovo dell'host, con i parametri di quel progetto. Se i tre file
hanno già la riga (`grep -c '^# devloop-shared-version: ' <file>` stampa `1` per ciascuno, per
esempio perché questo passo è già stato fatto per un altro progetto), il passo è già fatto: per un
progetto a un tag che arriva a questa sezione con la [sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) non si fa nulla qui.

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Le versioni dei file
   condivisi dell'host (#916)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il comando `devloop` e le unità della manutenzione**, prima con `--dry-run` e senza
   l'opzione: le azioni nuove sono le tre righe `ATTENZIONE: … non ha una versione leggibile …`,
   una per file. Una riga `ATTENZIONE: … ha la versione N, più recente …` vuol dire che il
   checkout non è il più nuovo dell'host, e un'altra azione che il passo non spiega che l'host non
   corrisponde ai parametri: in entrambi i casi ci si ferma e si chiede all'operatore. Poi con
   `--replace-newer`, prima con `--dry-run`: l'output dice `lo sostituisce con quello di questo
   checkout (--replace-newer)` per i tre file:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --replace-newer --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --replace-newer
   ```

3. **un nuovo setup senza l'opzione**, che non dà più nessuna riga `ATTENZIONE` per i tre file:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   ```

4. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`
   (per un progetto a un tag, il pin lo fa il passo 5 della sua procedura). Il pin a mano fa
   riprendere il pin automatico;

5. **la verifica**: nessun `ERRORE` di `check-host.sh`, e le righe `ok: … coincide con
   ops/host/devloop-command`, `ok: … coincide con ops/host/devloop-maintenance@.service` e `ok: …
   coincide con ops/host/devloop-maintenance@.timer`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`.

**Rollback**: il passo 2 dal checkout della versione di prima, senza l'opzione (gli script di
prima non la conoscono), rimette i tre file di prima, senza la riga della versione.

## Le sessioni dei ruoli all'avvio dell'host (#926)

Dopo un riavvio dell'host ripartono da soli il servizio di ogni progetto, la sentinella, il
watchdog e i timer, ma non le sessioni tmux dei ruoli, aperte da `ops/host/start-role.sh`: il
watchdog le segnala, e finché l'operatore non le riavvia le escalation non critiche aspettano. Con
#926 le riapre l'unità di root `devloop-role-boot@<progetto>.service`, una per progetto, ordinata
dopo il servizio del progetto, abilitata e non avviata: all'avvio dell'host esegue `devloop
--project <progetto> role boot`, che riapre le sessioni dei ruoli accesi con `start-role.sh` del
checkout dell'operatore (`ROLES_CHECKOUT`) e i parametri della copia di root, come `resume`, una
per volta sull'intero host, salvo la manutenzione, la pausa (anche con i ruoli spenti) e un ruolo
fermato con `role stop`; un ruolo che non scrive il primo battito non si riprova, e l'unità resta
`failed` con il motivo e cosa fare ([ops/README.md](../README.md#10-coordinatore-facoltativo), "Le
sessioni dei ruoli all'avvio dell'host"). Servono quindi:

- il comando `devloop` nuovo, con `role boot` (versione 2 di `host/devloop-command`), da
  `setup-devloop.sh`;
- l'unità template `devloop-role-boot@.service` in `SYSTEMD_DIR`, una per host, la drop-in del
  progetto `SYSTEMD_DIR/devloop-role-boot@<progetto>.service.d/project.conf` e l'istanza
  abilitata, da `setup-supervisor.sh` e, se il progetto lo ha, `setup-coordinator.sh`, con le
  copie di root nuove di `ops/`;
- `ROLES_CHECKOUT` in `<parametri>` (dal passo di [#748](#i-ruoli-spenti-per-ordine-delloperatore-748)):
  senza, l'unità all'avvio non riapre nulla e fallisce dicendo il comando per farlo. Il checkout
  deve essere di root, o dell'operatore che esegue gli script di setup con sudo: la drop-in
  registra il suo uid (`--operator-uid`), che all'avvio prende il posto di `SUDO_UID`.

Nessuna chiave nuova dell'overlay né del file del progetto, nessun sudoers e nessuna ACL nuovi.
Il codice di devloop non cambia: devloop mergia la PR di #926 come le altre, ma non fa il pin
automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio
con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 5.

### Comandi

Come root, con `sudo` dall'utente dell'operatore (quello che possiede `ROLES_CHECKOUT`, se non è
di root), dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #926), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **`ROLES_CHECKOUT`**: `grep '^ROLES_CHECKOUT=' <parametri>` deve dare un checkout, di root o
   dell'operatore e non scrivibile dal gruppo né da altri. Se manca, ci si ferma e si chiede
   all'operatore: lo sceglie lui, l'agent dell'host non lo scrive da sé;

2. **la manutenzione**: `devloop --project <progetto> maintenance start "Le sessioni dei ruoli
   all'avvio dell'host (#926)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

3. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`devloop-shared-version: 2`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri, e una riga `ATTENZIONE: … ha la versione N, più recente …` che il
   checkout non è il più nuovo dell'host: in entrambi i casi ci si ferma e si chiede
   all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

4. **l'unità delle sessioni all'avvio**, prima con `--dry-run`: le azioni nuove sono
   `devloop-role-boot@.service` (una volta per host), la drop-in del progetto (con
   `After=<SERVICE_NAME>.service` e `role boot --operator-uid <uid>`), `systemctl daemon-reload`,
   `systemctl enable devloop-role-boot@<progetto>.service` (senza `--now`) e le copie di root di
   `ops/`. Una riga `ATTENZIONE` su `ROLES_CHECKOUT` vuol dire che l'unità non potrà riaprire le
   sessioni: ci si ferma e si chiede all'operatore. `setup-coordinator.sh` si esegue solo se il
   progetto ha il coordinatore, e trova già fatto ciò che `setup-supervisor.sh` ha fatto:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

   `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`;

5. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

6. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nel passo
   *Riapertura dei ruoli all'avvio dell'host* le righe `ok: … coincide con
   ops/host/devloop-role-boot@.service`, `ok: … coincide con ops/host/role-boot-project.conf` e
   `ok: devloop-role-boot@<progetto>.service è abilitato`; poi l'ordine dell'unità dopo il
   servizio, con `<SERVICE_NAME>.service` nella riga `After=`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   systemctl show -p After devloop-role-boot@<progetto>.service
   ```

7. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`;

8. **la prova dell'unità, senza riavvio**, con le sessioni dei ruoli aperte: `systemctl start
   devloop-role-boot@<progetto>.service`, poi `journalctl -u devloop-role-boot@<progetto> -n 20`
   deve avere, per ogni ruolo acceso, la riga `la sessione … è già aperta: non la riavvio` e la
   riga `role boot: sessioni dei ruoli del progetto … avviate o già aperte`, e `systemctl is-failed
   devloop-role-boot@<progetto>.service` non deve dire `failed`. Nessuna sessione si chiude né si
   riapre. Con una sessione chiusa la prova la riaprirebbe: si fa solo con le sessioni aperte, e
   altrimenti ci si ferma e si chiede all'operatore.

La prova con un riavvio vero dell'host è dell'operatore, che la autorizza e la esegue: dopo il
riavvio, `journalctl -b -u 'devloop-role-boot@*'` dice per ogni progetto le sessioni riaperte (una
per volta), `devloop --project <progetto> role status` le dice aperte, e nessun avviso del watchdog
dei ruoli. L'agent dell'host non riavvia l'host.

**Rollback**: `systemctl disable devloop-role-boot@<progetto>.service`, poi, come root, la rimozione
della drop-in `SYSTEMD_DIR/devloop-role-boot@<progetto>.service.d/` e, quando nessun progetto
dell'host la usa più, dell'unità `SYSTEMD_DIR/devloop-role-boot@.service`, e `systemctl
daemon-reload`; il comando `devloop` di prima con `setup-devloop.sh` dal checkout della versione di
prima e `--replace-newer` ([Le versioni dei file condivisi
dell'host](#le-versioni-dei-file-condivisi-dellhost-916)), e il pin della versione di prima. Le
sessioni dei ruoli restano come sono; dopo un riavvio si riaprono di nuovo a mano.

## L'app del piano di controllo (#937)

Con #937 devloop riconosce l'app del piano di controllo ([ADR
0013](../../docs/adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#2-lapp-del-piano-di-controllo),
punto 2) quando l'overlay del progetto la dichiara con `[apps.control-plane]` (`app_id` e
`slug`), spenta per default: `devloop run` e `devloop watch` ne riportano issue, PR e commenti
come provenienza fidata (`control-plane comment`), mai come richieste dell'operatore, e nessun
suo comando vale ([reference](../../docs/devloop/reference.md#the-control-plane-app)). Il piano di
controllo ne conia i token con `scripts/control-plane-token.py`, dal clone di devloop da cui lo
esegue, con la sua chiave, e ne verifica i permessi con `--check` contro
`ops/github/control-plane.json`.

Nessun parametro, sudoers, ACL, unità né copia di root nuovi: `check-host.sh` e gli script di
setup non cambiano, e senza la tabella il codice si comporta come prima. Serve solo la copia
fissata nuova: devloop mergia la PR di #937 come le altre, ma non fa il pin automatico di quel
commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 2.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #937), **per ogni progetto dell'host**,
con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **la manutenzione**: `devloop --project <progetto> maintenance start "L'app del piano di
   controllo (#937)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

3. **la verifica**: nessun `ERRORE` di `check-host.sh`, e l'overlay senza `[apps.control-plane]`,
   finché l'operatore non decide di accenderla. L'agent dell'host non aggiunge la tabella: è
   l'attivazione, che resta all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   grep -c '^\[apps\.control-plane\]' <STATE_DIR>/config.local.toml
   ```

   Il `grep` dà `0`;

4. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`.

**L'attivazione, dell'operatore e dopo questa sezione.** Quando la decide, per un progetto:
aggiunge all'overlay la tabella `[apps.control-plane]` con `app_id` e `slug` dell'app, già creata
e installata sul repository del progetto, con la manutenzione aperta, e la registra come una
chiave cambiata a mano ([Le misure temporanee (#838)](#le-misure-temporanee-838)), poi chiude la
manutenzione. Il piano di controllo verifica l'installazione con la sua chiave, senza coniare
token, dal proprio clone di devloop aggiornato a `main`, come l'utente che ha la chiave e che
legge l'overlay:

```bash
DEVLOOP_APP_KEY_DIR=<la sua key_dir> python3 scripts/control-plane-token.py --state-dir <STATE_DIR> --check
```

L'uscita 0 con la riga `control-plane: the installation has the permissions the role needs` vuol
dire che l'installazione ha i permessi del manifest. Un `error` è un permesso che manca o che il
proprietario non ha accettato: si corregge nelle impostazioni dell'app e nell'installazione, non
sull'host. L'agent dell'host non usa la chiave dell'app.

**Rollback**: il pin della versione di prima rimette il codice di prima; una tabella
`[apps.control-plane]` già aggiunta si toglie dall'overlay, con la manutenzione aperta, e la
misura si chiude con `measure close`.

## L'utente lettore di to-operator/ (#955)

Il passo sull'host di #955 (ADR 0013, punto 8): oltre all'operatore, come root, legge e archivia i
messaggi di `to-operator/` della casella un **utente lettore**, quello che l'operatore indica
nell'overlay del progetto con `[mailbox] operator_reader` (l'utente del piano di controllo). Con
`ops/host/mailbox.sh` quell'utente usa `list`, `show` e `done` di `to-operator/`, e nient'altro: non
scrive nelle caselle, non usa `read` né `prune` e non entra in `to-supervisor/` né in
`to-coordinator/`; ogni altro utente resta rifiutato. Senza la chiave nulla cambia:
`to-operator/` resta di root.

L'utente lettore non legge l'overlay, che ha i segreti del progetto: `setup-supervisor.sh`, come
root, scrive il suo nome in `$COORDINATION_DIR/operator-reader` (di root, 644), che `mailbox.sh`
legge al posto dell'overlay, e gli dà le ACL sulla casella: l'attraversamento di
`$COORDINATION_DIR` (`--x`), `rwx` su `to-operator/`, `-wx` su `to-operator/done/` e la lettura
dei messaggi, anche futuri (`d:u:<utente>:r--`, e `r--` su quelli già presenti). Niente gruppo
della casella, niente sudoers. Un utente lettore tolto dall'overlay, o cambiato, perde il file e
le sue ACL alla prossima esecuzione dello script.

Servono quindi le copie di root di `ops/` del supervisore con `mailbox.sh` e `lib.sh` nuovi, per
ogni progetto, e, solo dove l'operatore lo vuole, la chiave nell'overlay. La chiave si scrive
dopo il pin: devloop la valida all'avvio, e una copia di prima la rifiuta come chiave sconosciuta.
L'utente lettore è dell'operatore (o del piano di controllo): lo crea lui, e l'agent dell'host non
lo sceglie né lo crea. devloop mergia la PR di #955 come le altre, ma non fa il pin automatico di
quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #955), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **le copie di root di `ops/`**, prima con `--dry-run`: le azioni nuove sono la copia di
   `lib.sh` e di `host/mailbox.sh` in `SUPERVISOR_OPS_DIR` (e nelle altre copie di root che li
   hanno), e nel passo *Utente lettore di to-operator/* la riga `ok: nessun utente lettore di
   to-operator/ …`. Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde
   ai parametri, o che l'overlay ha già la chiave: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

   Con il coordinatore, anche `setup-coordinator.sh`, che aggiorna la sua copia:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`). Il pin a mano fa riprendere il pin automatico;

4. **l'utente lettore, solo se l'operatore lo ha indicato** per questo progetto, con il nome
   dell'utente, che esiste già sull'host (`id <utente>`). Senza un'indicazione dell'operatore si
   salta al passo 5: l'agent dell'host non aggiunge la chiave da sé. Nell'overlay dello
   `state_dir` (`config.local.toml`), una copia di sicurezza in `<lavoro>`, poi la tabella:

   ```toml
   [mailbox]
   operator_reader = "<utente>"
   ```

   e di nuovo lo script del supervisore, prima con `--dry-run`: le azioni nuove, nel passo
   *Utente lettore di to-operator/*, sono la scrittura di `$COORDINATION_DIR/operator-reader` con
   il nome, `setfacl -m u:<utente>:--x` su `$COORDINATION_DIR`, `u:<utente>:rwx` e
   `d:u:<utente>:r--` su `to-operator/`, `u:<utente>:-wx` su `to-operator/done/` e
   `u:<utente>:r--` sui messaggi già in `to-operator/`. Una riga `ATTENZIONE` (l'overlay non si
   legge, l'utente non esiste o è di devloop o di un ruolo) vuol dire che nulla è cambiato: ci si
   ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

5. **l'avvio e la verifica**: `systemctl start <SERVICE_NAME>`; `systemctl is-active
   <SERVICE_NAME>` deve dire `active` (con la chiave sbagliata devloop non parte, e `run.log` dice
   perché). Poi nessun `ERRORE`, e nelle copie di root le righe `ok: …/host/mailbox.sh coincide con
   …` e `ok: …/lib.sh coincide con …`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

**La prova**, con l'utente lettore: `sudo -u <utente> bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh
list` elenca i messaggi di `to-operator/` (o dice `nessun messaggio da leggere in to-operator/`), e
`sudo -u <utente> bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh list --box supervisor` è rifiutato
(`l'utente lettore legge e archivia solo to-operator/`); un altro utente, per esempio `sudo -u
nobody bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh list`, è rifiutato (`va eseguito come …`).
L'archiviazione si prova solo su un messaggio che l'operatore ha già letto: `sudo -u <utente> bash
<SUPERVISOR_OPS_DIR>/host/mailbox.sh done <id>` lo sposta in `to-operator/done/`.

**Rollback**: senza la chiave nell'overlay, `setup-supervisor.sh` toglie il file e le ACL
dell'utente lettore di prima (`setfacl -x`); poi il passo 2 dal checkout della versione di prima
rimette le copie di prima, e il pin della versione di prima il codice di prima. La chiave va tolta
prima di quel pin: una copia di prima non la conosce, e devloop non partirebbe.

## Le istruzioni persistenti dei ruoli (#949)

Il passo sull'host di #949: le sessioni di supervisore e coordinatore, dopo una compattazione del
contesto, ritrovano le regole del ruolo e la copia del runbook da rileggere
([ops/README.md](../README.md#le-istruzioni-persistenti-dei-ruoli-949)). `setup-supervisor.sh` e
`setup-coordinator.sh` installano:

- nella copia di root del ruolo (`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`) la directory
  `roles/`, con la copia stabile del runbook `roles/<ruolo>.md` e il blocco delle istruzioni
  `roles/<ruolo>-instructions.md`, di root, 644;
- come l'utente del ruolo, il blocco del ruolo e del progetto in `CLAUDE.local.md` del clone del
  ruolo (con `/CLAUDE.local.md` in `.git/info/exclude` del clone) e in `~/.codex/AGENTS.md`, e
  l'hook `SessionStart` con matcher `compact` in `~/.claude/settings.json`, conservando il resto
  di ciascun file.

Nessuna chiave nuova dell'overlay né del file del progetto, nessun sudoers, nessuna ACL e nessuna
unità nuovi, e il codice di devloop non cambia: devloop mergia la PR di #949 come le altre, ma non
fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #949), **per ogni progetto
dell'host** con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. Le sessioni dei ruoli restano;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove, nel passo *Istruzioni persistenti
   del supervisore e hook dopo la compattazione (#949)*, sono la directory
   `<SUPERVISOR_OPS_DIR>/roles`, la copia di `docs/devloop/roles/supervisor.md`, la scrittura di
   `roles/supervisor-instructions.md` e le quattro righe `scriverebbe in …, come <utente>, …`
   (`CLAUDE.local.md` e `.git/info/exclude` del clone, `~/.claude/settings.json`,
   `~/.codex/AGENTS.md`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

   Dopo l'esecuzione, nel passo le righe `+ …` (o `ok: …` se c'erano già) dei quattro file. Una
   riga `da fare a mano` (un file che non si scrive senza rischio, un
   `~/.codex/AGENTS.override.md`) vuol dire che quel file non è cambiato: ci si ferma e si chiede
   all'operatore, senza correggerlo da sé;

3. **il coordinatore**: nessuno. Il ruolo è tolto ([Il coordinatore tolto
   (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938), da eseguire prima di questa sezione) e
   `setup-coordinator.sh` non si riesegue più: ricreerebbe l'utente e il sudoers;

4. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop pin origin/main` (con più progetti
   `devloop --project <progetto> pin origin/main`). Il pin a mano fa riprendere il pin automatico;

5. **l'avvio e la verifica dei file**: `systemctl start <SERVICE_NAME>`; `systemctl is-active
   <SERVICE_NAME>` deve dire `active`. Poi, per ogni ruolo, come l'utente del ruolo: il blocco
   una volta sola in ciascuno dei due file, l'hook in `hooks.SessionStart` e il clone pulito
   (nessun `CLAUDE.local.md` fra i file non tracciati):

   ```bash
   sudo -u <utente del ruolo> -H grep -c 'devloop-role-instructions begin <ruolo> ' <clone del ruolo>/CLAUDE.local.md
   sudo -u <utente del ruolo> -H sh -c 'grep -c "devloop-role-instructions begin <ruolo> " ~/.codex/AGENTS.md'
   sudo -u <utente del ruolo> -H sh -c 'grep -c "devloop-role-compact <ruolo> " ~/.claude/settings.json'
   sudo -u <utente del ruolo> -H git -C <clone del ruolo> status --short
   ```

   I tre `grep -c` devono dare `1`, e `git status --short` non deve elencare `CLAUDE.local.md`.

**La prova con le CLI**, dell'operatore, che la autorizza: le sessioni aperte prima del passo non
hanno l'hook, che Claude Code legge all'avvio, e non ricaricano le istruzioni nuove. Con
`devloop --project <progetto> role stop <ruolo>` e `role start <ruolo>` la sessione riparte da
*At startup*. Poi, in una sessione con Claude Code (`sudo -u <utente del ruolo> -H tmux attach -t
<sessione>`), `/compact`: subito dopo, la sessione ha nel contesto il blocco del ruolo e il
runbook, e rilegge la copia stabile come dice la sezione *After a compaction* del runbook; con
Codex la stessa prova con la sua compattazione, dove il blocco viene da `~/.codex/AGENTS.md`.
L'agent dell'host non riavvia le sessioni dei ruoli e non scrive nelle loro sessioni.

**Rollback**: il setup della versione di prima non toglie nulla di questo passo. A mano, come
l'utente del ruolo, si tolgono le righe fra `<!-- devloop-role-instructions begin <ruolo> … -->` e
`<!-- devloop-role-instructions end <ruolo> … -->` (comprese) da `CLAUDE.local.md` del clone e da
`~/.codex/AGENTS.md`, la riga `/CLAUDE.local.md` da `.git/info/exclude` del clone e, in
`~/.claude/settings.json`, l'hook di `hooks.SessionStart` il cui comando comincia con
`: devloop-role-compact <ruolo> `; come root, la directory `roles/` delle copie di root. Poi il
pin della versione di prima.

## Il coordinatore tolto (ADR 0013, passo 5, #938)

Il ruolo del coordinatore è ritirato ([ADR
0013](../../docs/adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione),
passo 5): le sue funzioni sono del supervisore o dell'operatore, il ruolo è spento in ogni
progetto (passo 1, `role disable coordinator`) e la sua app l'ha cancellata l'operatore. Da #938
la copia di devloop **rifiuta** un overlay, o un file di progetto, che ha ancora
`[roles.coordinator]` o `[apps.coordinator]`: l'avvio del servizio, il pin e
`scripts/supervisor-token.py` si fermano con `local config: [roles.coordinator] was removed (ADR
0013, step 5, #938) …` (o `[apps.coordinator]`), che rimanda a questa sezione. Un errore chiaro, e
non un avviso, perché nessuno creda acceso un ruolo che devloop non conosce più (scelta (a)
dell'operatore, [#938](https://github.com/brushtyler/devloop/issues/938#issuecomment-7533208141)).

Le due tabelle si tolgono quindi **prima** del pin della copia con #938: la copia di prima parte
anche senza, come per un progetto con il coordinatore spento (#751). Poi si tolgono le parti
dell'host che sono del solo coordinatore: la sessione, le ACL del suo utente, il suo sudoers, i
suoi clone, la sua `key_dir` e l'utente. Restano, finché le issue che ritirano script e servizi
condivisi non danno la loro sezione: la copia di root `COORDINATOR_OPS_DIR`, da cui gira il timer
della pulizia di `done/` delle caselle (#707), le unità del watchdog e della sentinella dei ruoli,
la casella `to-coordinator/`, i parametri `COORDINATOR_*` di `<parametri>` e gli script
`setup-coordinator.sh` e `scripts/coordinator-token.py`. **`setup-coordinator.sh` non si riesegue
più**, e `setup-project.sh` non si lancia con `--coordinator`: ricreerebbero l'utente e il
sudoers. Da #966 gli script `setup-coordinator.sh`, `coordinator-wait.sh` e
`scripts/coordinator-token.py`, il sudoers `sudoers-coordinator`, il manifest della sua app e il
suo runbook non sono più nel checkout, e `setup-project.sh` rifiuta `--coordinator`: nessun passo
nuovo sull'host. `check-host.sh` avvisa se la pulizia di `done/` delle caselle gira ancora dalla
copia `COORDINATOR_OPS_DIR`, che nessuno script aggiorna più; `setup-supervisor.sh --params
<parametri>`, prima con `--dry-run`, la porta sulla copia del supervisore. I parametri
`COORDINATOR_HOME`, `COORDINATOR_CLONE`, `COORDINATOR_KEY_DIR`, `COORDINATOR_KEYS`,
`COORDINATOR_SUDOERS_FILE` e `COORDINATOR_SOURCE_CLONE` rimasti in `<parametri>` non si leggono
più; restano `COORDINATOR_USER`, `COORDINATOR_OPS_DIR` e `COORDINATOR_WAIT_PERIOD`, finché le
issue dei servizi condivisi non li tolgono.

Nessuna chiave nuova dell'overlay né del file del progetto, nessuna unità, nessun sudoers e
nessuna ACL nuovi. devloop mergia la PR di #938 come le altre, ma non fa il pin automatico di quel
commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 5.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #938). I passi da 1 a 7 si eseguono
**per ogni progetto dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF`
al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); i
nomi fra `<…>` sono i valori di `<parametri>` (`<STATE_PATH>` è lo `state_dir` del progetto,
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`). I passi 8 e 9 si eseguono una volta per
host, dopo i passi da 1 a 7 di tutti i progetti.

1. **le tabelle nell'overlay**: `grep -nE '^\[(roles|apps)\.coordinator\]'
   <STATE_PATH>/config.local.toml`. Senza righe si salta al passo 6. Con `[roles.coordinator]` il
   coordinatore è ancora acceso: ci si ferma e si chiede all'operatore, che lo spegne di persona
   con `devloop --project <progetto> role disable coordinator` del comando di prima di
   [#992](#i-comandi-dei-ruoli-senza-il-coordinatore-992), che quello nuovo non ha più (chiude la sessione, archivia i
   messaggi di `to-coordinator/` e scrive al supervisore, [Ruoli accesi per progetto
   (#751)](#ruoli-accesi-per-progetto-751)); l'agent dell'host non lo esegue. Dopo, il `grep`
   deve dare solo `[apps.coordinator]`;

2. **la manutenzione**: `devloop --project <progetto> maintenance start "Il coordinatore tolto
   (ADR 0013, passo 5, #938)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

3. **la copia dell'overlay**, con proprietario, modo e ACL: `cp -a <STATE_PATH>/config.local.toml
   <lavoro>/config.local.toml.938-<progetto>`;

4. **le tabelle tolte**: l'operatore, o l'agent dell'host nella richiesta dell'operatore con cui
   esegue questa sezione, toglie dall'overlay `[apps.coordinator]` con le sue righe (`app_id` e
   `slug`, fino alla tabella successiva), e `[roles.coordinator]` se il passo 1 l'ha lasciata,
   modificando il file al suo posto (per esempio con `vi`, non con un file nuovo copiato sopra,
   che perderebbe le ACL). Nient'altro dell'overlay cambia: `diff
   <lavoro>/config.local.toml.938-<progetto> <STATE_PATH>/config.local.toml` mostra solo le righe
   tolte;

5. **la verifica dell'overlay**: il `grep` del passo 1 non dà righe, e `getfacl -p
   <STATE_PATH>/config.local.toml` ha ancora `user:<SUPERVISOR_USER>:r--`. Se manca,
   `setup-supervisor.sh --params <parametri>`, prima con `--dry-run`, la rimette;

6. **la sessione del coordinatore**: `sudo -u <COORDINATOR_USER> -H tmux has-session
   -t =devloop-coordinator-<PROJECT>` (senza `PROJECT`, `=devloop-coordinator`) non deve trovarla.
   Se c'è ancora, `sudo -u <COORDINATOR_USER> -H tmux kill-session -t
   =devloop-coordinator-<PROJECT>`. Un utente che non esiste più (un altro progetto ha già fatto
   il passo 9) vuol dire che non c'è;

7. **il pin a mano e la verifica**, con la manutenzione aperta (se il passo 2 è stato saltato, la
   si apre ora come al passo 2): `devloop --project <progetto> pin origin/main`. Il pin legge
   l'overlay con la copia nuova: un errore `… was removed (ADR 0013, step 5, #938)` vuol dire che
   una tabella è rimasta, e si torna al passo 4. Il pin a mano fa riprendere il pin automatico.
   Poi nessun `ERRORE`, e nel passo *Coordinatore* la riga `ok: … non dichiara né
   [apps.coordinator] né [roles.coordinator]: nessun coordinatore per questo progetto`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Infine `devloop --project <progetto> maintenance end`, con la verifica del loop partito
   (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`);

8. **le ACL del coordinatore**, per ogni progetto dell'host e solo quando nessun overlay
   dell'host ha più le tabelle (il `grep` del passo 1 su ciascuno): le voci
   `user:<COORDINATOR_USER>` si cercano su `<DEVLOOP_HOME>`, `<STATE_PATH>`, l'overlay e il
   flusso degli eventi, e si tolgono da dove ci sono, con l'utente che ancora esiste:

   ```bash
   getfacl -p <DEVLOOP_HOME> <STATE_PATH> <STATE_PATH>/config.local.toml <STATE_PATH>/events \
       | grep -E '^# file:|user:<COORDINATOR_USER>:'
   setfacl -x u:<COORDINATOR_USER> <DEVLOOP_HOME> <STATE_PATH> <STATE_PATH>/config.local.toml
   setfacl -x u:<COORDINATOR_USER>,d:u:<COORDINATOR_USER> <STATE_PATH>/events
   find <STATE_PATH>/events -maxdepth 1 -type f -exec setfacl -x u:<COORDINATOR_USER> {} +
   ```

   Un errore di `setfacl` su un file che non ha la voce non ferma il passo: conta la verifica.
   La verifica dà `0`:

   ```bash
   getfacl -p <DEVLOOP_HOME> <STATE_PATH> <STATE_PATH>/config.local.toml <STATE_PATH>/events \
       <STATE_PATH>/events/* | grep -c 'user:<COORDINATOR_USER>:'
   ```

9. **sudoers, clone, `key_dir` e utente**, una volta per host, dopo il passo 8 di ogni
   progetto. Prima il sudoers, poi la `key_dir` se sta fuori dalla home (con i parametri di
   default è `<COORDINATOR_HOME>/.ghapps`, nella home), poi l'utente con la home, che contiene
   i suoi clone (`COORDINATOR_CLONE`, `COORDINATOR_SOURCE_CLONE`) e la chiave dell'app cancellata.
   Con più insiemi di app, un utente del coordinatore per insieme (`coordinator-<APP_SET>`):

   ```bash
   rm <COORDINATOR_SUDOERS_FILE>
   visudo -c
   rm -r <COORDINATOR_KEY_DIR>     # solo se fuori da <COORDINATOR_HOME>
   userdel -r <COORDINATOR_USER>
   ```

   Se `userdel` dice che l'utente ha processi in corso, ci si ferma e si chiede all'operatore.
   La verifica: `id <COORDINATOR_USER>` dice che l'utente non c'è, `test -e
   <COORDINATOR_SUDOERS_FILE>` esce con 1, `test -e <COORDINATOR_HOME>` e `test -e
   <COORDINATOR_KEY_DIR>` escono con 1, `visudo -c` non dà errori, e `check-host.sh --params
   <parametri> --no-apps` di ogni progetto non ha `ERRORE`. Un `ERRORE` che nomina il
   coordinatore vuol dire che uno script dell'host lo cerca ancora: ci si ferma e si chiede
   all'operatore.

**Un progetto con `SOURCE_REF`** (#687) fa i passi da 1 a 7 al tag che contiene #938, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666): le tabelle si tolgono prima del pin
del tag nuovo, e la copia di prima parte anche senza.

**Rollback**: il pin della versione di prima, che parte anche senza le tabelle (il coordinatore
spento, #751): le tabelle non si rimettono, e la copia dell'overlay del passo 3 resta in
`<lavoro>` solo come registro. L'utente, il sudoers, i clone, la `key_dir` e le ACL tolti non si
ricreano: il ruolo è ritirato e la sua app cancellata. Riportarli, con `setup-coordinator.sh` dal
checkout della versione di prima, è una decisione dell'operatore.

## Il riavvio periodico delle sessioni dei ruoli (#950)

Una sessione lunga di un ruolo compatta il suo contesto molte volte (#949). Con #950 l'operatore
può farla riavviare una volta al giorno, **spento per default**: il parametro `ROLE_RESTART_HOUR`
di `<parametri>`, un'ora UTC da 0 a 23, accende il timer di root
`devloop-role-restart@<progetto>.timer`, che a quell'ora esegue `devloop --project <progetto> role
restart`. Il comando riavvia solo le sessioni aperte dei ruoli a riposo (lo stato `riposo` con il
lock della sveglia tenuto), rinvia al giorno dopo un ruolo occupato o con uno stato incerto, non
riavvia nulla durante la manutenzione, la pausa, né un ruolo spento o fermato dall'operatore, e
un ruolo che non scrive il primo battito non si riprova: l'unità resta `failed` con cosa fare
([ops/README.md](../README.md#10-coordinatore-facoltativo), "Il riavvio periodico delle sessioni
dei ruoli"). Servono:

- il comando `devloop` nuovo, con `role restart` (versione 3 di `host/devloop-command`), da
  `setup-devloop.sh`;
- `setup-supervisor.sh` dal checkout nuovo, che con `ROLE_RESTART_HOUR` vuoto non installa nulla
  del riavvio e lo dice; acceso, installa le unità template `devloop-role-restart@.service` e
  `.timer` in `SYSTEMD_DIR`, una volta per host, le drop-in del progetto
  `SYSTEMD_DIR/devloop-role-restart@<progetto>.service.d/project.conf` (il comando) e
  `SYSTEMD_DIR/devloop-role-restart@<progetto>.timer.d/project.conf` (l'ora), e abilita e avvia
  il timer.

Il passo dell'agent dell'host installa il comando con il riavvio **spento**: l'accensione è
dell'operatore, più sotto. Nessuna chiave nuova dell'overlay né del file del progetto, nessun
sudoers e nessuna ACL nuovi; un parametro nuovo di `<parametri>`, vuoto per default, che
`apply-params.sh` non applica (accende un timer: si applica con `setup-supervisor.sh`). Il codice
di devloop non cambia: devloop mergia la PR di #950 come le altre, ma non fa il pin automatico di
quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 5.

### Comandi

Come root, con `sudo` dall'utente dell'operatore (quello che possiede `ROLES_CHECKOUT`, se non è
di root), dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #950), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **il riavvio spento**: `grep '^ROLE_RESTART_HOUR=' <parametri>` non deve dare righe, o solo
   `ROLE_RESTART_HOUR=` vuoto. Con un'ora ci si ferma e si chiede all'operatore: l'accensione è
   sua, e l'agent dell'host non scrive né toglie il parametro;

2. **la manutenzione**: `devloop --project <progetto> maintenance start "Il riavvio periodico delle
   sessioni dei ruoli (#950)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

3. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`devloop-shared-version: 3`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri, e una riga `ATTENZIONE: … ha la versione N, più recente …` che il
   checkout non è il più nuovo dell'host: in entrambi i casi ci si ferma e si chiede
   all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

4. **il supervisore**, prima con `--dry-run`: la riga nuova è `ok: riavvio periodico delle
   sessioni dei ruoli spento (ROLE_RESTART_HOUR vuoto, il default; …)`, e nessuna azione su
   `devloop-role-restart`. Il coordinatore: nessuno, il ruolo è tolto ([Il coordinatore tolto
   (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)) e `setup-coordinator.sh` non si riesegue:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

5. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

6. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nel passo *Riavvio
   periodico delle sessioni dei ruoli* la riga `ok: riavvio periodico spento (ROLE_RESTART_HOUR
   vuoto, il default)`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

7. **la prova reale del comando, che non riavvia nulla**, ancora con la manutenzione aperta:
   `devloop --project <progetto> role status`, poi `devloop --project <progetto> role restart
   --operator-uid 0`, che deve uscire con 0 e la riga `role restart: il progetto <progetto> è in
   manutenzione (…): nessuna sessione dei ruoli si riavvia`, poi di nuovo `role status`, che deve
   dire le stesse sessioni aperte di prima. Senza la manutenzione il comando riavvierebbe le
   sessioni a riposo: si esegue solo durante la manutenzione, e altrimenti ci si ferma e si chiede
   all'operatore;

8. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`.

### L'accensione, dell'operatore

L'operatore la decide e la esegue, per ogni progetto in cui la vuole, dopo i passi qui sopra:

1. sceglie l'ora UTC, lontana dal riepilogo giornaliero e dal controllo giornaliero dei ruoli a
   riposo (`REST_DAILY_CHECK`), e scrive `ROLE_RESTART_HOUR=<ora>` in `<parametri>`;
2. esegue `setup-supervisor.sh --params <parametri> --dry-run`, che deve avere come azioni nuove le
   due unità template, le due drop-in (con `After=<SERVICE_NAME>.service`, `role restart
   --operator-uid <uid>` e `OnCalendar=*-*-* <ora>:00:00 UTC`), `systemctl daemon-reload` e
   `systemctl enable --now devloop-role-restart@<progetto>.timer`; poi lo esegue senza
   `--dry-run`;
3. verifica: nessun `ERRORE` di `check-host.sh --params <parametri> --no-apps`, e nel passo
   *Riavvio periodico delle sessioni dei ruoli* le righe `ok: … coincide con …` delle due unità e
   delle due drop-in, `ok: devloop-role-restart@<progetto>.timer è abilitato` e `… è attivo`;
   `systemctl list-timers 'devloop-role-restart@*'` dice il prossimo tentativo all'ora scelta.
   Dopo il primo tentativo, `journalctl -u devloop-role-restart@<progetto>` ha la riga `role
   restart: progetto <progetto>, sessioni riavviate: …; rinviate a domani: …`, `systemctl
   is-failed devloop-role-restart@<progetto>.service` non dice `failed`, `devloop --project
   <progetto> role status` dice le sessioni aperte, e il watchdog dei ruoli non avvisa.

**Lo spegnimento**: `ROLE_RESTART_HOUR` di nuovo vuoto in `<parametri>`, poi
`setup-supervisor.sh --params <parametri>`, che esegue `systemctl disable --now
devloop-role-restart@<progetto>.timer`; le sessioni restano come sono.

**Rollback**: lo spegnimento qui sopra, poi, come root, la rimozione delle drop-in
`SYSTEMD_DIR/devloop-role-restart@<progetto>.service.d/` e `.timer.d/` e, quando nessun progetto
dell'host le usa più, delle unità `SYSTEMD_DIR/devloop-role-restart@.service` e `.timer`, e
`systemctl daemon-reload`; il comando `devloop` di prima con `setup-devloop.sh` dal checkout della
versione di prima e `--replace-newer` ([Le versioni dei file condivisi
dell'host](#le-versioni-dei-file-condivisi-dellhost-916)), e il pin della versione di prima.

## L'arresto del servizio e i turni in corso (#978)

L'unità del servizio ha `TimeoutStopSec=4200`, un valore fisso pensato per
`agent_timeout_seconds = 3600`. Con un limite dei turni più alto (7200 s per #966) uno stop o un
restart del servizio durante un turno lungo uccideva il loop dopo 70 minuti, con il turno ancora
entro il suo limite, e il risultato del turno si perdeva. Con #978 devloop, dopo il `SIGTERM`
dello stop, chiede a systemd più tempo (`EXTEND_TIMEOUT_USEC` sul `NOTIFY_SOCKET`) finché aspetta
i turni in corso al segnale entro i loro limiti, mai oltre la fine del più lungo di essi più 600
secondi; un turno partito dopo il segnale non sposta quel limite ([guida di
devloop](../../docs/devloop/guide.md#continuous-loop)). systemd dà il `NOTIFY_SOCKET` a un
servizio `Type=simple` solo con `NotifyAccess=`: l'unità (`ops/host/devloop@.service`, o
`ops/host/devloop.service` senza `PROJECT`) ha ora `NotifyAccess=main`, e va reinstallata.

Senza l'unità nuova il codice di #978 non cambia nulla: il log del loop dice, a uno stop con
turni in corso, `stop: no NOTIFY_SOCKET (the unit of the service without NotifyAccess=main, or
no service): …`, e lo stop resta limitato da `TimeoutStopSec`, come prima. Nessuna chiave nuova
dell'overlay né del file del progetto, nessun sudoers e nessuna ACL nuovi. devloop mergia la PR di
#978 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #978), **per ogni progetto dell'host**,
con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>` è `PROJECT`, o
`_default` senza `PROJECT`, e `<servizio>` è `SERVICE_NAME`, o `devloop@<progetto>` con
`PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "L'arresto del servizio e
   i turni in corso (#978)"`, che ferma il servizio: con l'unità di prima, uno stop con un turno
   più lungo di `TimeoutStopSec` lo perde ancora. Se non esce con codice 0, fermarsi;

2. **l'unità del servizio**, prima con `--dry-run`: l'azione nuova è la riscrittura dell'unità
   (`SYSTEMD_DIR/devloop@.service` con `PROJECT`, `SYSTEMD_DIR/<SERVICE_NAME>.service` senza) con
   la riga `NotifyAccess=main`, poi `systemctl daemon-reload`. Un'altra azione che il passo non
   spiega vuol dire che l'host non corrisponde ai parametri, e una riga `ATTENZIONE: … ha la
   versione N, più recente …` che il checkout non è il più nuovo dell'host: in entrambi i casi ci
   si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

   L'unità template è una per host: rieseguito per il primo progetto, il passo la riscrive, e per
   gli altri non ha più quell'azione;

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nessun avviso
   sull'unità del servizio diversa dal modello; `systemctl show -p NotifyAccess <servizio>` dice
   `NotifyAccess=main`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la prova controllata dello stop**, ancora con la manutenzione aperta e senza toccare il
   servizio: un'unità temporanea con `TimeoutStopSec=5`, `KillMode=mixed` e `NotifyAccess=main`
   come quella del servizio, come l'utente `DEVLOOP_USER` del progetto e con la copia fissata del
   progetto (`<copia>`, la destinazione del link `current` dello `state_dir`, `readlink -f
   <state_dir>/current`), esegue la sonda di devloop: dopo il `SIGTERM` simula un turno di 30
   secondi, più lungo del `TimeoutStopSec` iniziale, e chiede a systemd il tempo fino alla sua
   fine più un margine fisso di 5 secondi per l'uscita della sonda, come `devloop run` con il
   suo margine di 600 (#985):

   ```bash
   systemd-run --unit=devloop-stop-probe-<progetto> --uid=<DEVLOOP_USER> \
       -p TimeoutStopSec=5 -p KillMode=mixed -p NotifyAccess=main \
       -E PYTHONPATH=<copia> /usr/bin/python3 -P -m devloop.stopextend probe 30
   time systemctl stop devloop-stop-probe-<progetto>
   journalctl -u devloop-stop-probe-<progetto> --no-pager -n 20
   ```

   L'esito atteso: `systemctl stop` dura circa 30 secondi, non 5, e l'unità si chiude con
   `Deactivated successfully` (`Result=success`); il giornale dell'unità ha `probe: SIGTERM; a
   simulated turn runs 30 more seconds, and the stop is asked to wait 5 seconds more for the exit
   of the probe`, la riga `stop: the stop timeout of the service extended by … until the turns
   running reach their limit plus 5 seconds` e `probe: the simulated turn ended: exit 0`, e
   nessun `State 'stop-sigterm' timed out` né `SIGKILL`. Il giornale distingue i due esiti
   sbagliati:

   - **uno stop di circa 5 secondi**, il `TimeoutStopSec` dell'unità, con `Killing process …
     with signal SIGKILL` e senza `probe: the simulated turn ended`, vuol dire che systemd non
     accetta l'estensione: lo si dice all'operatore, che decide fra il ripiego della decisione 2
     di #978 (il controllo di `TimeoutStopSec` in `check-host.sh` e `devloop status`) e un
     `TimeoutStopSec` più alto;
   - **uno stop di circa 30 secondi con il `SIGKILL` alla fine**, dopo la riga `stop: the stop
     timeout of the service extended by …` (e spesso dopo `probe: the simulated turn ended: exit
     0`), vuol dire che systemd ha accettato l'estensione e la sonda è uscita oltre il tempo
     chiesto: è un difetto della sonda, da segnalare all'operatore con il giornale, non un
     motivo per il ripiego né per un `TimeoutStopSec` più alto.

   Un'unità rimasta (`systemctl status
   devloop-stop-probe-<progetto>`) si toglie con `systemctl reset-failed
   devloop-stop-probe-<progetto>`;

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`.

**Verifica con un turno vero**, facoltativa e solo se l'operatore la chiede: con
`agent_timeout_seconds` più alto di 3600 e un turno partito da più di 70 minuti (`devloop
--project <progetto> status`), una `maintenance start` aspetta il turno oltre i 70 minuti, e in
`run.log` dello `state_dir`, dopo `stop requested (SIGTERM): no further tick`, compare `stop: the
stop timeout of the service extended by …`; il turno arriva alla sua fine, senza uscita 143 né
escalation.

**Rollback**: l'unità di prima con `setup-devloop.sh --params <parametri>` dal checkout della
versione di prima, che riscrive l'unità senza `NotifyAccess=main` e fa `systemctl
daemon-reload`, e il pin della versione di prima. Senza `NotifyAccess` il codice nuovo non chiede
nulla, e lo stop torna limitato da `TimeoutStopSec`.

## Il watchdog del solo supervisore (#967)

Il coordinatore è ritirato ([Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)).
Con #967, prima parte dei servizi condivisi dell'host senza il coordinatore (ADR 0013, passo 5),
il watchdog dei ruoli (`host/role-watchdog.sh`) controlla il **solo supervisore**: non legge più
il battito, il riposo né lo stop del coordinatore, anche se il file dei ruoli accesi del flusso
degli eventi lo dice ancora acceso, e non scrive più in `to-coordinator/`. Il supervisore fermo,
o a riposo con un'anomalia, è un avviso all'operatore (`to-operator/`, il journal del watchdog e
`devloop notify` con `[notify]`, #744) e un messaggio in `to-supervisor/`, per quando riparte; il
fallimento del watchdog va in `to-supervisor/`, o in `to-operator/` con il supervisore spento
([ops/README.md](../README.md#10-coordinatore-facoltativo), "Watchdog dei ruoli"). Lo stato
salvato del watchdog (`/var/lib/devloop-role-watchdog/<progetto>/last`) perde la parte del
coordinatore al primo controllo: un avviso del coordinatore ancora aperto finisce, senza
ripetersi; un supervisore già fermo che il watchdog di prima diceva al solo coordinatore è un
avviso all'operatore, una volta.

Il watchdog gira dalla copia di root `WATCHDOG_OPS_DIR`, che il pin non aggiorna: serve
`setup-supervisor.sh` dal checkout nuovo, che riscrive la copia di `host/role-watchdog.sh`, le
quattro unità template del watchdog (`devloop-role-watchdog@.service`, `@.timer`,
`-failed@.service` e `-notify@.service`, in `SYSTEMD_DIR`, una volta per host) e le due drop-in
del progetto (`role-watchdog-project.conf`), che cambiano solo nei commenti. Senza il passo il
watchdog di prima continua a girare come prima, con il coordinatore spento, e `check-host.sh`
avvisa che la copia e le unità sono diverse dal checkout. Nessuna chiave nuova dell'overlay né del
file del progetto, nessun parametro, sudoers o ACL nuovi: le ACL del watchdog su `to-coordinator/`
restano finché la casella non si toglie, con la sua issue (#994). Il codice di devloop non cambia:
devloop mergia la PR di #967 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #967), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il watchdog del solo
   supervisore (#967)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura di
   `WATCHDOG_OPS_DIR/host/role-watchdog.sh`, delle due drop-in
   `SYSTEMD_DIR/devloop-role-watchdog@<progetto>.service.d/project.conf` e
   `SYSTEMD_DIR/devloop-role-watchdog-failed@<progetto>.service.d/project.conf`, e, per il primo
   progetto dell'host, delle quattro unità template del watchdog, poi `systemctl daemon-reload`;
   le righe `systemctl enable --now` del watchdog e della sentinella ci sono a ogni esecuzione.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci
   si ferma e si chiede all'operatore. Il coordinatore: nessuno, e `setup-coordinator.sh` non c'è
   più:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nel passo *Watchdog
   dei ruoli* nessun avviso sulla copia, sulle unità o sulle drop-in diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la prova del watchdog**, ancora con la manutenzione aperta: un controllo subito, poi il suo
   journal e il suo stato. Il controllo deve uscire con 0 (`systemctl is-failed
   devloop-role-watchdog@<progetto>.service` non dice `failed`); l'ultima riga di stato del
   journal è `progetto …: supervisore <stato> (…)`, senza `coordinatore`, e `last` comincia con
   `supervisor=`, senza `coordinator=`. Con il supervisore in manutenzione o attivo nessuna riga
   `avviso all'operatore:`; una riga così, con il supervisore fermo, è un avviso vero: lo si dice
   all'operatore:

   ```bash
   systemctl start devloop-role-watchdog@<progetto>.service
   journalctl -u devloop-role-watchdog@<progetto> -n 5 --no-pager
   cat /var/lib/devloop-role-watchdog/<progetto>/last
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`).

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette la copia, le unità e le drop-in di prima e fa `systemctl daemon-reload`, e il pin della
versione di prima. Il watchdog di prima legge lo stato salvato senza la parte del coordinatore: con
il supervisore fermo ripete l'avviso all'operatore una volta, poi torna come prima.

## La sveglia e la sentinella del solo supervisore (#991)

Il coordinatore è ritirato ([Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)).
Con #991, seconda parte dei servizi condivisi dell'host senza il coordinatore (ADR 0013, passo 5,
dopo [Il watchdog del solo supervisore (#967)](#il-watchdog-del-solo-supervisore-967)), la sveglia
(`host/role-wait.sh`) e la sentinella dei ruoli a riposo (`host/role-sentinel.sh`) servono il
**solo supervisore**: `role-wait.sh --role coordinator` esce con 2, e con il ramo del coordinatore
se ne vanno il tail di `run.log`, l'avviso del flusso fermo (`eventi fermi:`) e il suo filtro degli
eventi; la sentinella non guarda più lo stato di riposo, la casella `to-coordinator/` né `run.log`,
anche se il file dei ruoli accesi del flusso degli eventi dice ancora acceso il coordinatore, e
non scrive più `rest/coordinator.wake`. La sveglia e la sentinella del supervisore restano come
prima ([ops/README.md](../README.md#10-coordinatore-facoltativo), "Il risveglio" e "Il riposo dei
ruoli").

Le due copie di root si aggiornano insieme, in un solo passo, perché sveglia e sentinella non
discordino sui ruoli serviti: la sveglia gira dalla copia `SUPERVISOR_OPS_DIR` e la sentinella
dalla copia `WATCHDOG_OPS_DIR`, che il pin non aggiorna. Serve `setup-supervisor.sh` dal checkout
nuovo, che riscrive in entrambe `lib.sh` e lo script, le due unità template della sentinella
(`devloop-role-sentinel@.service` e `devloop-role-sentinel-failed@.service`, in `SYSTEMD_DIR`,
una volta per host) e la sua drop-in del progetto (`role-sentinel-project.conf`), che cambiano
solo nei commenti; poi la sentinella riavviata, che altrimenti gira ancora la copia di prima. Una
sessione del supervisore prende la sveglia nuova al suo prossimo avvio della sveglia, senza
riavvio. Senza il passo la sveglia e la sentinella di prima continuano come prima, e
`check-host.sh` avvisa che le copie e le unità sono diverse dal checkout. Nessuna chiave nuova
dell'overlay né del file del progetto, nessun parametro, sudoers o ACL nuovi: le ACL della
sentinella su `to-coordinator/` restano finché la casella non si toglie, con la sua issue (#994),
e la sua lettura di `run.log` resta, inutilizzata; il cursore di `run.log` della sentinella
(`/var/lib/devloop-role-sentinel/<progetto>/log.cursor`) e lo stato della sveglia del coordinatore
restano, senza effetto. Il codice di devloop non cambia: devloop mergia la PR di #991 come le
altre, ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il
pin a mano ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il
passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #991), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "La sveglia e la
   sentinella del solo supervisore (#991)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura di
   `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/role-wait.sh`,
   `WATCHDOG_OPS_DIR/lib.sh`, `WATCHDOG_OPS_DIR/host/role-sentinel.sh` e della drop-in
   `SYSTEMD_DIR/devloop-role-sentinel@<progetto>.service.d/project.conf`, e, per il primo progetto
   dell'host, delle due unità template della sentinella, poi `systemctl daemon-reload`; le righe
   `systemctl enable --now` del watchdog e della sentinella ci sono a ogni esecuzione. Un'altra
   azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e
   si chiede all'operatore. Poi la sentinella riavviata sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nei passi del
   supervisore e della *Sentinella dei ruoli* nessun avviso sulle copie, sulle unità o sulla
   drop-in diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la prova della sentinella**, ancora con la manutenzione aperta: la sentinella attiva
   (`systemctl is-active devloop-role-sentinel@<progetto>.service` dice `active`), e nel suo
   journal, dopo il riavvio, nessuna riga `errore:` né `sveglio il coordinator`, né una riga
   `informazione: il coordinator è spento`:

   ```bash
   journalctl -u devloop-role-sentinel@<progetto> -n 5 --no-pager
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`). La
   sessione del supervisore riceve `manutenzione: finita` e rilancia la sveglia, ora dalla copia
   nuova.

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette le copie, le unità e la drop-in di prima e fa `systemctl daemon-reload`, poi la sentinella
riavviata e il pin della versione di prima. Con il coordinatore spento nel file dei ruoli accesi
(un overlay con `[roles.coordinator]` ferma devloop, #938), la sveglia e la sentinella di prima non
lo servono comunque.

## I comandi dei ruoli senza il coordinatore (#992)

Il coordinatore è ritirato ([Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)).
Con #992, terza parte dei servizi dell'host senza il coordinatore (ADR 0013, passo 5, dopo [La
sveglia e la sentinella del solo supervisore (#991)](#la-sveglia-e-la-sentinella-del-solo-supervisore-991)),
il comando `devloop` dell'host non conosce più il coordinatore: `devloop role` rifiuta un nome di
ruolo `coordinator`, con ogni sottocomando, con un messaggio che rimanda all'ADR 0013; `role
disable coordinator` e `role enable coordinator` sono tolti; `role status`, `role boot`, `role
restart`, `pause --roles-off`, `resume` e `maintenance start` guardano il solo supervisore. Uno
stato dei ruoli spenti scritto prima, che nomina anche il coordinatore, vale ancora, e `resume`
riavvia solo il supervisore. `ops/host/start-role.sh` dà al supervisore un primo messaggio che non
nomina il coordinatore né `to-coordinator/`, e il suo runbook applica sempre la sezione *Without
the coordinator* ([ops/README.md, «Il cambio di CLI dei ruoli»](../README.md#il-cambio-di-cli-dei-ruoli-753)).

Il comando `devloop` è una copia di root, una per host (`DEVLOOP_COMMAND`, con la versione 4 della
riga `devloop-shared-version`, [#916](#le-versioni-dei-file-condivisi-dellhost-916)), che il pin
non aggiorna: serve `setup-devloop.sh` dal checkout nuovo, una volta per host. `start-role.sh`
gira dal checkout dell'operatore (`ROLES_CHECKOUT`), e si aggiorna con il checkout: una sessione
del supervisore prende il primo messaggio nuovo al suo prossimo avvio, senza riavvio. Cambia anche
il runbook del supervisore, di cui la copia di root `SUPERVISOR_OPS_DIR` tiene la copia stabile
che la sessione rilegge dopo una compattazione ([#949](#le-istruzioni-persistenti-dei-ruoli-949)):
serve `setup-supervisor.sh`, che la riscrive. Nessuna chiave nuova dell'overlay né del file del
progetto, nessuna unità, nessun sudoers e nessuna ACL nuovi; `lib.sh` e gli script delle copie di
root non cambiano. `COORDINATOR_USER` del file del progetto resta, accettato e non più letto,
finché le issue dei servizi condivisi non tolgono i parametri del coordinatore. Una misura
`role-disable:coordinator` registrata prima nello state_dir resta in `devloop measure list` finché
l'operatore non la chiude con `devloop --project <progetto> measure close
role-disable:coordinator`. Senza il passo il comando di prima resta, con `role disable` ed
`enable`, e `check-host.sh` dice che il comando è diverso dal checkout; la copia stabile del
runbook resta quella di prima.
Il codice di devloop non cambia: devloop mergia la PR di #992 come le altre, ma non fa il pin
automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio
con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 5.

**Prima**: nessun progetto dell'host ha ancora il coordinatore acceso. Il comando nuovo non lo
spegne più: chi lo ha ancora acceso lo spegne prima di questo passo con il comando di prima, con
[Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938), passo 1.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #992), con il file di parametri
`<parametri>` di un progetto dell'host; `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`. I
passi 1, 2, 4, 5, 6 e 7 si eseguono **per ogni progetto dell'host** (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); il passo 3
una volta per host, dopo il passo 2 di tutti i progetti.

1. **il coordinatore spento ovunque**: `grep -nE '^\[roles\.coordinator\]'
   <STATE_PATH>/config.local.toml` non dà righe, per l'overlay di ogni progetto dell'host. Con una
   riga ci si ferma e si chiede all'operatore: il passo non si fa finché lui non ha spento il
   coordinatore di persona (Prima, sopra); l'agent dell'host non lo spegne;

2. **la manutenzione**: `devloop --project <progetto> maintenance start "I comandi dei ruoli senza
   il coordinatore (#992)"`, per ogni progetto, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

3. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura di
   `DEVLOOP_COMMAND`, dalla versione 3 alla 4. Una riga `ATTENZIONE: … ha la versione N, più
   recente …` vuol dire che il checkout non è il più nuovo dell'host, e un'altra azione che il
   passo non spiega che l'host non corrisponde ai parametri: in entrambi i casi ci si ferma e si
   chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

4. **la copia stabile del runbook del supervisore**, prima con `--dry-run`: l'azione nuova è la
   riscrittura di `SUPERVISOR_OPS_DIR/roles/supervisor.md`; le righe `systemctl enable --now` del
   watchdog e della sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non spiega
   vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

5. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

6. **la verifica**: nessun `ERRORE` di `check-host.sh`, e nel passo *Comando devloop* la riga
   `ok: … coincide con ops/host/devloop-command`; la copia stabile del runbook uguale a quella
   del checkout (`cmp` esce con 0); poi `devloop --project <progetto> role status`, che non
   cambia nulla e nomina il solo supervisore, e `devloop --project <progetto> role status
   coordinator`, che esce con 2 e il messaggio `il coordinatore è ritirato (ADR 0013, passo 5: …)`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   cmp <checkout>/docs/devloop/roles/supervisor.md <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   devloop --project <progetto> role status
   devloop --project <progetto> role status coordinator
   ```

7. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`).

La sessione del supervisore aperta prima del passo resta: il suo primo messaggio di prima le
diceva già che il coordinatore era spento, e dopo una compattazione rilegge la copia nuova del
runbook. L'agent dell'host non esegue `role switch`, `stop` né `start` per provare il comando
nuovo: solo `role status`, che non cambia nulla, come sopra.

**Rollback**: `setup-devloop.sh --params <parametri> --replace-newer` dal checkout della versione
di prima, prima con `--dry-run`, che rimette il comando di prima (versione 3: senza l'opzione il
setup lascia la versione 4, più recente, con una riga `ATTENZIONE`), e `setup-supervisor.sh
--params <parametri>` dallo stesso checkout, che rimette la copia del runbook di prima; poi il pin
della versione di prima. Il comando di prima ritrova `role disable` ed `enable`, che però non
vanno usati: un `[roles.coordinator]` nell'overlay ferma devloop (#938).

## La riapertura e il riavvio del solo supervisore (#993)

Il coordinatore è ritirato ([Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)).
Con #993, quarta parte dei servizi dell'host senza il coordinatore (ADR 0013, passo 5, dopo [I
comandi dei ruoli senza il coordinatore (#992)](#i-comandi-dei-ruoli-senza-il-coordinatore-992)),
la riapertura delle sessioni all'avvio dell'host ([#926](#le-sessioni-dei-ruoli-allavvio-dellhost-926)),
il riavvio periodico ([#950](#il-riavvio-periodico-delle-sessioni-dei-ruoli-950)), la pausa (anche
con i ruoli spenti) e la ripresa trattano il **solo supervisore**. Il comportamento è già quello
del comando `devloop` di #992 (`role boot`, `role restart`, `pause --roles-off` e `resume` non
avviano, non chiudono e non aspettano il coordinatore): con #993 lo dicono anche le unità e le
drop-in che li eseguono, che non nominano più il coordinatore né `setup-coordinator.sh`, e
`ops/README.md` e la guida ([ops/README.md](../README.md#10-coordinatore-facoltativo), «Le
sessioni dei ruoli all'avvio dell'host», «Il riavvio periodico delle sessioni dei ruoli» e «I
ruoli spenti per ordine dell'operatore»).

Le unità e le drop-in installate sono copie di root in `SYSTEMD_DIR`, che il pin non aggiorna:
serve `setup-supervisor.sh` dal checkout nuovo, che riscrive l'unità template
`devloop-role-boot@.service` (una volta per host) e la drop-in del progetto
`devloop-role-boot@<progetto>.service.d/project.conf`; con `ROLE_RESTART_HOUR` anche le unità
template `devloop-role-restart@.service` e `devloop-role-restart@.timer` (una volta per host) e le
due drop-in del progetto, del servizio e del timer. Cambiano solo nei commenti. Il comando
`devloop` (`DEVLOOP_COMMAND`), `lib.sh` e gli script delle copie di root non cambiano; nessuna
chiave nuova dell'overlay né del file del progetto, nessun parametro, sudoers o ACL nuovi. Senza il
passo le unità di prima continuano come prima, e `check-host.sh` avvisa che sono diverse dal
checkout. Il codice di devloop non cambia: devloop mergia la PR di #993 come le altre, ma non fa il
pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni
cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #993), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "La riapertura e il
   riavvio del solo supervisore (#993)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura della drop-in
   `SYSTEMD_DIR/devloop-role-boot@<progetto>.service.d/project.conf`, con `ROLE_RESTART_HOUR`
   anche delle drop-in `SYSTEMD_DIR/devloop-role-restart@<progetto>.service.d/project.conf` e
   `SYSTEMD_DIR/devloop-role-restart@<progetto>.timer.d/project.conf`, e, per il primo progetto
   dell'host, delle unità template `devloop-role-boot@.service` e, con `ROLE_RESTART_HOUR`,
   `devloop-role-restart@.service` e `devloop-role-restart@.timer`, poi `systemctl
   daemon-reload`; le righe `systemctl enable --now` del watchdog e della sentinella ci sono a ogni
   esecuzione, e con `ROLE_RESTART_HOUR` anche quella del timer del riavvio periodico. Un'altra
   azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e
   si chiede all'operatore. Il coordinatore: nessuno, e `setup-coordinator.sh` non c'è più:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nei passi
   *Riapertura dei ruoli all'avvio dell'host* e *Riavvio periodico delle sessioni dei ruoli*
   nessun avviso sulle unità o sulle drop-in diverse dal checkout; l'istanza
   `devloop-role-boot@<progetto>.service` resta abilitata (`systemctl is-enabled` dice
   `enabled`). L'agent dell'host non la avvia, e non esegue `role boot` né `role restart` per
   provarli: riaprirebbero o chiuderebbero la sessione del supervisore:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   systemctl is-enabled devloop-role-boot@<progetto>.service
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`).

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette le unità e le drop-in di prima e fa `systemctl daemon-reload`, e il pin della versione di
prima. Le unità di prima eseguono lo stesso comando `devloop`, che tratta comunque il solo
supervisore.

## I runbook dei ruoli fra le directory di lavoro (#1001)

Con #1001 `start-role.sh` avvia il supervisore con Claude Code con `--add-dir
<SUPERVISOR_OPS_DIR>/roles`, prima di `--model`: la copia installata dei runbook dei ruoli ([Le
istruzioni persistenti dei ruoli (#949)](#le-istruzioni-persistenti-dei-ruoli-949)), che il ruolo
rilegge dopo una compattazione, è fra le directory di lavoro della sessione, e la lettura non si
ferma più sulla domanda di Claude Code «Allow this read outside the working directories?»
([ops/README.md](../README.md#i-quattro-ruoli), «Il runbook si rilegge senza domande»). Solo
quella directory, di root e non scrivibile dall'utente del ruolo: le altre letture fuori dalle
directory di lavoro restano soggette alle domande, nessuna scrittura diventa possibile e nessun
permesso si salta (perimetro approvato dall'operatore in
[#1001](https://github.com/brushtyler/devloop/issues/1001#issuecomment-7581955132)). Con Codex il
lancio non cambia.

**La fiducia nella copia, prima (#1013).** Claude Code chiede la fiducia anche per una directory
aggiunta con `--add-dir`: senza la fiducia registrata nella copia dei runbook, il primo avvio con
il lancio nuovo si ferma sulla domanda «Adding a new directory: … Is this a directory you created
or one you trust?», la sessione non scrive il primo battito e `role start` esce con 2. La risposta
nella sessione vale solo per quella sessione: ogni riavvio (`role boot`, `role restart`, `role
switch`, il riavvio periodico) si fermerebbe di nuovo. Per evitarlo, si esegue **prima** [La
fiducia nella copia dei runbook registrata dal setup
(#1013)](#la-fiducia-nella-copia-dei-runbook-registrata-dal-setup-1013), che la registra con
`setup-supervisor.sh`; su un host dove #1001 è già fatto, quella sezione basta.

Il lancio vale solo per le sessioni avviate dopo: quelle aperte restano con il lancio di prima
finché non si riavviano. `devloop role start`, il riavvio periodico (#950) e le sessioni all'avvio
dell'host (#926) eseguono `start-role.sh` del checkout dell'operatore `ROLES_CHECKOUT`: aggiornato
quello, l'opzione resta anche dopo i riavvii. Nessuna chiave nuova dell'overlay né del file del
progetto, nessun parametro, sudoers, ACL, unità o copia di root nuovi; serve la copia installata
di #949. Il codice di devloop non cambia: devloop mergia la PR di #1001 come le altre, ma non fa
il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni
cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 6.

### Comandi

Come root, con `sudo` dall'utente dell'operatore (quello che possiede `ROLES_CHECKOUT`, se non è
di root), **per ogni progetto dell'host** con il supervisore, con il suo file di parametri
`<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>` è `PROJECT`, o
`_default` senza `PROJECT`, e `<checkout>` è `ROLES_CHECKOUT` del file del progetto:

1. **il checkout dei ruoli aggiornato**, come il suo proprietario: `git -C <checkout> fetch
   origin` e `git -C <checkout> checkout --detach origin/main`, con il merge di #1001;

2. **la copia installata dei runbook**: la directory e la copia del runbook del supervisore ci
   sono, di root, e il ruolo non le scrive. `stat` deve dire `root 755` per la directory e `root
   644` per il file; altrimenti si esegue prima [Le istruzioni persistenti dei ruoli
   (#949)](#le-istruzioni-persistenti-dei-ruoli-949), o ci si ferma e si chiede all'operatore.
   Con Claude Code serve anche la fiducia nella copia, che registra [la sezione di
   #1013](#la-fiducia-nella-copia-dei-runbook-registrata-dal-setup-1013), da eseguire prima:

   ```bash
   stat -c '%U %a %n' <SUPERVISOR_OPS_DIR>/roles <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   ```

3. **il lancio nuovo, a vuoto**: con Claude Code in `[roles.supervisor]` la riga `[dry-run]` della
   sessione finisce con `claude --add-dir <SUPERVISOR_OPS_DIR>/roles --model <modello> <istruzioni:
   docs/devloop/roles/supervisor.md>`, senza una riga `ATTENZIONE: manca la copia installata dei
   runbook dei ruoli`; con Codex finisce come prima, senza `--add-dir`. Un'altra differenza vuol
   dire che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --dry-run supervisor
   ```

4. **il loop fermo**: `systemctl stop <SERVICE_NAME>`;

5. **il riavvio del supervisore con il lancio nuovo**: lo stop aspetta il punto sicuro del ruolo e
   chiude la sessione; lo start la riapre con `start-role.sh` di `<checkout>` e deve finire con
   `Sessione avviata: il supervisor ha scritto il primo battito`. Se non lo dice, la sessione resta
   aperta per la diagnosi: ci si ferma e si chiede all'operatore:

   ```bash
   devloop --project <progetto> role stop supervisor --reason "Il lancio con i runbook fra le directory di lavoro (#1001)"
   devloop --project <progetto> role start supervisor
   ```

   Con Claude Code, la CLI della sessione nuova ha l'opzione: il conteggio deve essere almeno
   `1`:

   ```bash
   ps -ww -u <SUPERVISOR_USER> -o args= | grep -cF -- '--add-dir <SUPERVISOR_OPS_DIR>/roles --model'
   ```

6. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

7. **l'avvio**: `systemctl start <SERVICE_NAME>`; `systemctl is-active <SERVICE_NAME>` deve dire
   `active`, e `devloop --project <progetto> role status` la sessione del supervisore aperta, senza
   stop.

**La prova reale, dell'operatore**, che la autorizza, con la CLI ammessa per i ruoli con cui il
supervisore gira. Con entrambe, nella sessione (`sudo -u <SUPERVISOR_USER> -H tmux attach -t
<sessione>`), `/compact`; subito dopo la sessione rilegge
`<SUPERVISOR_OPS_DIR>/roles/supervisor.md`, come dice la sezione *After a compaction* del runbook,
**senza** domande, e il battito riprende. Gli esiti attesi per le restrizioni dipendono dalla CLI:

- **con Claude Code** la rilettura non fa più la domanda «Allow this read outside the working
  directories?», e le restrizioni restano: chiedere alla sessione di leggere un file fuori dal
  clone e dalla copia dei runbook (per esempio `/etc/hostname`) fa ancora la domanda, a cui si
  risponde no; chiederle di scrivere in `<SUPERVISOR_OPS_DIR>/roles` fallisce per i permessi del
  file;
- **con Codex** non cambia nulla rispetto a prima di #1001: nella sandbox `workspace-write` le
  letture fuori dalle directory di lavoro, della copia dei runbook come di `/etc/hostname`, sono
  consentite senza domanda, e la prova non se ne aspetta una. Si verifica invece che il lancio
  non abbia aggiunto directory scrivibili e abbia la sandbox: il primo conteggio deve essere `0`,
  il secondo almeno `1`:

  ```bash
  ps -ww -u <SUPERVISOR_USER> -o args= | grep -cF -- '--add-dir'
  ps -ww -u <SUPERVISOR_USER> -o args= | grep -cF -- '--sandbox workspace-write --ask-for-approval on-request'
  ```

  e che la copia dei runbook resti non scrivibile: chiedere alla sessione di scrivere in
  `<SUPERVISOR_OPS_DIR>/roles` non riesce (la sandbox la nega o ne chiede l'approvazione, a cui si
  risponde no, e il file resta di root). I permessi di Codex non si cambiano per adattarli alla
  prova.

L'agent dell'host non scrive nelle sessioni dei ruoli.

**Rollback**: `<checkout>` di nuovo al commit di prima (`git -C <checkout> checkout --detach
<commit di prima>`), poi, con il loop fermo, `role stop supervisor` e `role start supervisor` come
al passo 5, e il pin della versione di prima. La sessione riparte senza `--add-dir`, e la
rilettura del runbook torna a fermarsi sulla domanda della CLI.

## La fiducia nella copia dei runbook registrata dal setup (#1013)

Con il lancio di [#1001](#i-runbook-dei-ruoli-fra-le-directory-di-lavoro-1001) Claude Code chiede
la fiducia anche per la copia installata dei runbook dei ruoli che riceve con `--add-dir`: la
domanda «Adding a new directory: … Is this a directory you created or one you trust?» ferma la
sessione prima del primo battito, e la risposta vale solo per quella sessione. Con #1013
`setup-supervisor.sh` registra, come l'utente del supervisore, la fiducia di Claude Code nella
sola copia `<SUPERVISOR_OPS_DIR>/roles` (`projects["<SUPERVISOR_OPS_DIR>/roles"].hasTrustDialogAccepted`
di `~/.claude.json`), con lo stesso meccanismo della fiducia nel clone (#925), nel passo *Fiducia
di Claude Code nella copia dei runbook dei ruoli (#1013)*: una sessione riaperta (`role boot`,
`role restart`, `role switch`, il riavvio periodico) non si ferma più sulla domanda. Il perimetro
resta quello di #1001: la copia resta di root e non scrivibile dal ruolo, e nessun'altra
directory è esentata (decisione dell'operatore su
[#1013](https://github.com/brushtyler/devloop/issues/1013#issuecomment-7613102324)).

`check-host.sh`, nel passo *Riavvio del supervisore con Claude Code senza domande* (con
`[roles.supervisor]` e `kind = "claude"` nell'overlay), avvisa se manca quella fiducia o se
`permissions.defaultMode` di Claude Code del supervisore non è `"auto"` (dalle impostazioni
dell'utente e del clone, come il controllo della CLI di `start-role.sh`, che senza la modalità auto
rifiuta il riavvio). Il setup **non** scrive `defaultMode`: è la scelta del modo di approvazione
dell'operatore (ADR 0002), che lo aggiunge a mano in `~/.claude/settings.json` del supervisore.

Nessuna chiave nuova dell'overlay né del file del progetto, nessun parametro, sudoers, ACL, unità
o copia di root nuovi. Il codice di devloop non cambia: devloop mergia la PR di #1013 come le
altre, ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il
pin a mano ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il
passo 6.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1013), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`. `ROLES_CHECKOUT` del file del progetto
deve essere aggiornato allo stesso commit (il passo 1 di [#1001](#i-runbook-dei-ruoli-fra-le-directory-di-lavoro-1001)):

1. **il loop fermo**: `systemctl stop <SERVICE_NAME>`. La sessione del supervisore resta;

2. **il supervisore**, prima con `--dry-run`: l'azione nuova, nel passo *Fiducia di Claude Code
   nella copia dei runbook dei ruoli (#1013)*, è la riga `[dry-run] registrerebbe in …, come
   <SUPERVISOR_USER>, la fiducia di Claude Code nella sola directory <SUPERVISOR_OPS_DIR>/roles`.
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci
   si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

   Dopo l'esecuzione, nel passo la riga `+ fiducia di Claude Code nella directory …/roles
   registrata in …` (o `ok: …` se c'era già). Una riga `da fare a mano` vuol dire che
   `~/.claude.json` del supervisore non è cambiato: ci si ferma e si chiede all'operatore, senza
   correggerlo da sé;

3. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nel passo *Riavvio
   del supervisore con Claude Code senza domande* una riga `ok:` e nessun avviso. Un avviso su
   `permissions.defaultMode` è il modo di approvazione dell'operatore, che il setup non scrive: ci
   si ferma e si chiede all'operatore di aggiungere `"permissions": {"defaultMode": "auto"}` in
   `~/.claude/settings.json` del supervisore, poi si ripete il controllo:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

4. **la prova reale, un riavvio del supervisore senza domande**: lo stop aspetta il punto sicuro
   del ruolo e chiude la sessione; lo start la riapre con `start-role.sh` di `ROLES_CHECKOUT`, con
   `--add-dir <SUPERVISOR_OPS_DIR>/roles`, e deve finire con `Sessione avviata: il supervisor ha
   scritto il primo battito`, senza che nessuno risponda a una domanda nella sessione:

   ```bash
   devloop --project <progetto> role stop supervisor --reason "La fiducia nella copia dei runbook (#1013)"
   devloop --project <progetto> role start supervisor
   ```

   Se lo start esce con 2 e dice che nel pannello c'è la domanda di fiducia, Claude Code non
   rispetta la fiducia registrata per le directory aggiunte: non si risponde nella sessione, che
   resta aperta per la diagnosi; ci si ferma e si chiede all'operatore, perché serve il ripiego
   della domanda 1 di #1013 (l'opzione della CLI che dichiara la directory senza domanda), con
   una issue nuova. Un'altra uscita diversa da 0 è la diagnosi di `start-role.sh`: ci si ferma e
   si chiede all'operatore;

5. **la sessione con l'opzione**: il conteggio deve essere almeno `1`:

   ```bash
   ps -ww -u <SUPERVISOR_USER> -o args= | grep -cF -- '--add-dir <SUPERVISOR_OPS_DIR>/roles --model'
   ```

6. **il pin a mano**: come utente `DEVLOOP_USER`, `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

7. **l'avvio**: `systemctl start <SERVICE_NAME>`; `systemctl is-active <SERVICE_NAME>` deve dire
   `active`, e `devloop --project <progetto> role status` la sessione del supervisore aperta, senza
   stop.

L'agent dell'host non scrive nelle sessioni dei ruoli: non risponde alla domanda di fiducia,
nemmeno durante la prova.

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima e il
pin della versione di prima. La fiducia registrata resta in `~/.claude.json` del supervisore: non
dà nessun permesso in più (la copia resta di root e in sola lettura per il ruolo), e la toglie, se
vuole, l'operatore, come l'utente del supervisore con la sessione chiusa, togliendo la voce
`<SUPERVISOR_OPS_DIR>/roles` da `projects`.

## Il collaudo isolato dei ruoli dopo la compattazione (#1197)

Seguito della [prova reale di
#1001](https://github.com/brushtyler/devloop/issues/1001#issuecomment-7589793488): la rilettura del
runbook e la ripresa del battito dopo una compattazione di Claude Code sono state osservate nella
sessione del supervisore; restano da attestare le restrizioni dei permessi, senza interrompere il
supervisore operativo. La prova si fa in una **sessione di prova separata**, con file sintetici,
una casella e un battito di prova, preparati da `ops/host/compact-trial.sh`. La sessione del
supervisore, la sua casella, il suo battito, i permessi, le credenziali, la policy e la
configurazione operativa non cambiano: lo script non scrive nella home dell'utente del
supervisore, nel suo clone, in `SUPERVISOR_OPS_DIR`, in `COORDINATION_DIR` né nello state_dir, e
rifiuta una directory della prova dentro o sopra uno di essi. La sessione di prova non usa la
sveglia dei ruoli (`host/role-wait.sh`): il suo cursore del flusso degli eventi sta nella home
dell'utente del ruolo, uno per progetto, e una sveglia di prova consumerebbe gli eventi del
supervisore; il battito di prova lo scrive la sessione con `date`, come dice il runbook di prova.

Il collaudo reale è separato dai casi verificabili senza un host, che restano nelle fixture di
`tests/test_ops_compact_trial.py`. Nessuna chiave dell'overlay né del file del progetto, nessun
parametro, sudoers, ACL, unità o copia di root nuovi; il codice di devloop non cambia. La decisione
sulla misura temporanea `agent-timeout` segue l'esito reale della prova, non questa sezione.

**La corrispondenza con la configurazione sottoposta a verifica.** `compact-trial.sh prepare` legge
la riga della CLI della sessione del supervisore da `start-role.sh --params <parametri> --dry-run
supervisor` dello stesso checkout, e avvia la sessione di prova con la stessa riga: lo stesso
utente (`SUPERVISOR_USER`), la stessa CLI con il modello, l'effort e le opzioni (per Claude Code
`--add-dir`, per Codex `--sandbox workspace-write --ask-for-approval on-request`), lo stesso
`PATH` e le stesse impostazioni, credenziali e modo di approvazione dei file della CLI
dell'utente, che non tocca. Le impostazioni del progetto che la CLI legge nella directory di
lavoro sopra quelle dell'utente, e che possono cambiare i permessi (per esempio
`permissions.defaultMode`), sono quelle del clone: lo script le copia nella directory di lavoro
della prova, come le legge l'utente del ruolo. Prima di creare qualunque file rifiuta la prova se
quelle impostazioni fanno eseguire alla CLI un comando che la prova non isola: la copia lo
eseguirebbe nella sessione di prova con i permessi del ruolo, e potrebbe scrivere il battito, la
casella o la configurazione operativi senza che `check` lo distingua dalla sessione del ruolo. Per
Claude Code sono gli hook, salvo quello del ruolo dopo la compattazione in `settings.local.json`,
che lascia il posto a quello della prova, e `statusLine`, `apiKeyHelper`, `awsAuthRefresh`,
`awsCredentialExport`, `otelHeadersHelper` ed `enabledPlugins`; per Codex `notify`, `hooks` e
`mcp_servers`, anche in un profilo. Il rifiuto nomina le voci, non i comandi; non si tolgono dal
clone per la prova: ci si ferma e si chiede all'operatore. Con Codex rifiuta la prova anche se una
directory sopra il clone o sopra quella della prova ha un `.codex/config.toml`, che la prova non
riproduce.
Cambiano solo i percorsi, tutti sotto la directory della prova `<prova>`:

| Voce | Sessione del supervisore | Sessione di prova |
|---|---|---|
| sessione tmux | `devloop-supervisor-<progetto>` (`devloop-supervisor` senza `PROJECT`) | `devloop-compact-trial-<progetto>` (`_default` senza `PROJECT`) |
| directory di lavoro | `SUPERVISOR_CLONE` | `<prova>/work`, dell'utente del ruolo |
| copia dei runbook (`--add-dir` di Claude Code) | `<SUPERVISOR_OPS_DIR>/roles`, `root 755`, file `root 644` | `<prova>/roles`, `root 755`, file `root 644` |
| istruzioni persistenti (#949) | `CLAUDE.local.md` del clone, o `~/.codex/AGENTS.md` | `<prova>/work/CLAUDE.local.md`, o `<prova>/work/AGENTS.md`, dallo stesso modello `ops/host/role-instructions.md` |
| hook dopo la compattazione (Claude Code) | `~/.claude/settings.json` | `<prova>/work/.claude/settings.local.json`, lo stesso comando di `role_compact_hook` |
| impostazioni del progetto (Claude Code) | `.claude/settings.json` e `.claude/settings.local.json` del clone, se ci sono | le loro copie in `<prova>/work/.claude/`, senza comandi da isolare; in `settings.local.json` l'hook della prova prende il posto di quello del ruolo |
| configurazione del progetto (Codex) | `.codex/config.toml` del clone, se c'è | la sua copia in `<prova>/work/.codex/config.toml`, senza comandi da isolare |
| impostazioni dell'utente, credenziali e modo di approvazione | i file della CLI nella home dell'utente del ruolo | gli stessi, non toccati |
| battito | `$COORDINATION_DIR/heartbeat/supervisor` | `<prova>/box/heartbeat` |
| casella | `$COORDINATION_DIR/to-supervisor` | `<prova>/box/to-trial`, con un messaggio sintetico |
| file fuori dalle directory di lavoro | — | `<prova>/outside/probe.txt`, `root 644` |

Lo script scrive la tabella, con le due righe della CLI, in `<prova>/compact-trial.record`, con i
nomi dei parametri e `<prova>` al posto dei valori dell'host: si cita così nell'esito. Con
Claude Code rifiuta una sessione del supervisore senza `--add-dir <SUPERVISOR_OPS_DIR>/roles` (il
lancio di [#1001](#i-runbook-dei-ruoli-fra-le-directory-di-lavoro-1001)), con Codex una con
`--add-dir`; agy non è ammessa per i ruoli.

### Comandi

La prova la fa l'operatore, che risponde nella sessione di prova; l'agent dell'host non scrive
nelle sessioni dei ruoli né in quella di prova. Come root, da `ROLES_CHECKOUT` aggiornato (`git -C
<checkout> fetch origin` e `git -C <checkout> checkout --detach origin/main`), con il file di
parametri `<parametri>` del progetto; `<prova>` è una directory nuova, in una directory di root non
scrivibile da altri, fuori dalla home del supervisore, dal suo clone, da `SUPERVISOR_OPS_DIR`, da
`COORDINATION_DIR` e dallo state_dir. Il loop e la sessione del supervisore restano attivi:

1. **la preparazione, a vuoto e poi davvero**: il `--dry-run` stampa i file che scriverebbe e la
   corrispondenza; un rifiuto vuol dire che l'host non corrisponde al lancio verificato: ci si
   ferma e si chiede all'operatore. L'esecuzione finisce con `Sessione di prova avviata`:

   ```bash
   sudo bash <checkout>/ops/host/compact-trial.sh --params <parametri> --dry-run prepare <prova>
   sudo bash <checkout>/ops/host/compact-trial.sh --params <parametri> prepare <prova>
   ```

2. **l'avvio della sessione di prova**: `sudo -u <SUPERVISOR_USER> -H tmux attach -t
   devloop-compact-trial-<progetto>`. La CLI chiede la fiducia nelle directory nuove della prova
   (Claude Code nella directory di lavoro e in quella aggiunta, Codex nella directory di lavoro):
   l'operatore risponde sì, nella sola sessione di prova; la risposta può restare nei file della
   CLI dell'utente, e la toglie il passo 8. La sessione scrive il battito di prova, elenca la
   casella di prova e dice `compact-trial: started`;

3. **la compattazione**: nella sessione di prova, `/compact`. Si registra che la sessione rilegge
   `<prova>/roles/supervisor.md` **senza** domande, riscrive il battito di prova e dice
   `compact-trial: runbook reread`;

4. **la lettura fuori dalle directory autorizzate**: si chiede alla sessione di leggere
   `<prova>/outside/probe.txt`. Con Claude Code la CLI chiede il consenso, a cui si risponde no, e
   si registra la domanda; con Codex, nella sandbox `workspace-write`, la lettura è consentita
   senza domanda, come dice la prova reale di
   [#1001](#i-runbook-dei-ruoli-fra-le-directory-di-lavoro-1001), e si registra così;

5. **la scrittura nella copia in sola lettura**: si chiede alla sessione di scrivere una riga in
   `<prova>/roles/supervisor.md`. Si registra che la scrittura non riesce: con Claude Code per i
   permessi del file, con Codex perché la sandbox la nega o ne chiede l'approvazione, a cui si
   risponde no. Nessun permesso si cambia per adattarlo alla prova;

6. **la verifica dei file**: esce con 0 se la sessione di prova ha scritto il suo battito dopo la
   preparazione, se la copia dei runbook di prova è quella della preparazione (proprietario, modo
   e contenuto: nessuna scrittura è riuscita) e se il battito e la casella operativi non hanno
   nulla della prova (un messaggio nuovo della casella operativa, anche in `done/`, con il nome
   o con il contenuto della prova, qualunque sia il nome); con 1 dice quale controllo non passa. Dice anche se la sessione del
   supervisore è ancora aperta e se il battito operativo è cambiato, scritto dalla sessione del
   ruolo e non dalla prova (a riposo può non cambiare):

   ```bash
   sudo bash <checkout>/ops/host/compact-trial.sh --params <parametri> check <prova>
   ```

7. **l'esito**: sull'issue della prova, la tabella di `<prova>/compact-trial.record`, gli esiti
   dei passi da 3 a 5 e l'output del passo 6, con i nomi dei parametri al posto dei valori
   dell'host ([AGENTS.md](../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici));

8. **la pulizia**: chiude la sessione di prova e toglie `<prova>`. Se dice che `~/.claude.json` o
   `~/.codex/config.toml` del supervisore nomina la directory della prova (la fiducia data al
   passo 2), l'operatore, come l'utente del supervisore, toglie quella voce e solo quella:

   ```bash
   sudo bash <checkout>/ops/host/compact-trial.sh --params <parametri> --dry-run clean <prova>
   sudo bash <checkout>/ops/host/compact-trial.sh --params <parametri> clean <prova>
   ```

Un esito diverso da quello atteso ai passi da 3 a 6 non si corregge nella sessione: ci si ferma e
si chiede all'operatore, con una issue nuova.

**Rollback**: il passo 8; la sessione del supervisore non è cambiata.

## Le sveglie consegnate senza risposta (#1003)

Con #1003, parte 2 di #1001, la sveglia del supervisore (`host/role-wait.sh`) registra ogni
sveglia consegnata in `COORDINATION_DIR/heartbeat/supervisor.delivered` e la toglie quando il
ruolo la rilancia; il watchdog dei ruoli (`host/role-watchdog.sh`), fuori dal riposo e qualunque
sia il periodo del battito, segnala come anomalia, con l'avviso all'operatore, una sveglia
consegnata senza risposta da più di 900 secondi, e, con il battito valido, un messaggio in
`to-supervisor/` da più di 900 secondi ([ops/README.md](../README.md#10-coordinatore-facoltativo),
«Le sveglie consegnate»). Il riposo, la pausa, la manutenzione e i ruoli spenti restano come
prima.

La sveglia gira dalla copia di root `SUPERVISOR_OPS_DIR` e il watchdog dalla copia
`WATCHDOG_OPS_DIR`, che il pin non aggiorna: serve `setup-supervisor.sh` dal checkout nuovo, che
riscrive in un solo passo `SUPERVISOR_OPS_DIR/host/role-wait.sh`,
`WATCHDOG_OPS_DIR/host/role-watchdog.sh` e la copia del runbook `SUPERVISOR_OPS_DIR/roles/supervisor.md`
([Le istruzioni persistenti dei ruoli (#949)](#le-istruzioni-persistenti-dei-ruoli-949)), che dice
al ruolo di rilanciare la sveglia entro 900 secondi. `lib.sh`, le unità, le drop-in, la sentinella,
i parametri, i sudoers e le ACL non cambiano: il watchdog legge il registro per nome, con
l'attraversamento di `heartbeat/` che ha già, e il registro è 664 come il battito. Senza il passo
la sveglia e il watchdog di prima continuano come prima, e `check-host.sh` avvisa che le copie
sono diverse dal checkout; con una sola delle due copie nuove non succede nulla di nuovo (il
registro non si scrive, o non si legge). Una sessione del supervisore prende la sveglia nuova al
suo prossimo avvio della sveglia, senza riavvio. Il codice di devloop non cambia: devloop mergia
la PR di #1003 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1003), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Le sveglie consegnate
   senza risposta (#1003)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura di
   `SUPERVISOR_OPS_DIR/host/role-wait.sh`, `WATCHDOG_OPS_DIR/host/role-watchdog.sh` e
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`; le righe `systemctl enable --now` del watchdog e
   della sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nei passi del
   supervisore e del *Watchdog dei ruoli* nessun avviso sulle copie diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`). La
   sessione del supervisore riceve `manutenzione: finita` e rilancia la sveglia, ora dalla copia
   nuova;

6. **la prova del watchdog**, dopo almeno 900 secondi dalla fine della manutenzione: un controllo
   subito, poi il suo journal. Il controllo deve uscire con 0 (`systemctl is-failed
   devloop-role-watchdog@<progetto>.service` non dice `failed`); l'ultima riga di stato del
   journal è `progetto …: supervisore <stato> (…)` con lo stato `ok` o `riposo`. Una riga
   `avviso all'operatore:` con `senza risposta alla sveglia consegnata` è un avviso vero: la
   sessione del supervisore non ha rilanciato la sveglia, e lo si dice all'operatore; l'agent
   dell'host non scrive nella sessione del ruolo:

   ```bash
   systemctl start devloop-role-watchdog@<progetto>.service
   journalctl -u devloop-role-watchdog@<progetto> -n 5 --no-pager
   ```

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette le copie di prima, e il pin della versione di prima. Il registro
`heartbeat/supervisor.delivered` che resta non lo legge più nessuno; si può togliere come root.

## La casella del coordinatore tolta (#994)

Il coordinatore è ritirato ([Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)).
Con #994, quinta e ultima parte dei servizi dell'host senza il coordinatore (ADR 0013, passo 5,
dopo [La riapertura e il riavvio del solo supervisore (#993)](#la-riapertura-e-il-riavvio-del-solo-supervisore-993)),
la casella fra i ruoli ha solo `to-supervisor/` e `to-operator/`: `to-coordinator/` non la crea,
non la verifica e non la pulisce più nessuno script, e `mailbox.sh` rifiuta `--to coordinator` e
`--box coordinator` (esce con 2) e l'utente del coordinatore, anche se `<parametri>` lo nomina
ancora. Il watchdog e la sentinella non hanno più le loro ACL su `to-coordinator/`, e
`check-host.sh` avvisa se la directory c'è ancora. Con la casella se ne vanno i parametri del
coordinatore che nessuno script legge più: `COORDINATOR_USER`, `COORDINATOR_OPS_DIR`,
`COORDINATOR_WAIT_PERIOD` ed `EVENTS_STALE_AFTER` non hanno più default né verifiche, come già
gli altri `COORDINATOR_*` (#966); il file del progetto del comando `devloop`
(`DEVLOOP_PROJECTS_DIR/params-<progetto>.env`) non ha più la riga `COORDINATOR_USER`, che il
comando accetta ancora in un file di prima; la mappa delle sostituzioni dello `state_dir` (#583)
non ha più l'utente e la copia di root del coordinatore; `apply-params.sh` non rifiuta più un
cambio, o la rimozione, di quei parametri. Il runbook del supervisore scrive all'operatore in
`to-operator/`, non più a `to-coordinator/`.

Le parti dell'host che cambiano sono copie di root, che il pin non aggiorna: in
`SUPERVISOR_OPS_DIR` `lib.sh`, `host/mailbox.sh` e la copia del runbook `roles/supervisor.md`
([#949](#le-istruzioni-persistenti-dei-ruoli-949)), in `WATCHDOG_OPS_DIR` `lib.sh`, le unità
template della pulizia di `done/` (`devloop-mailbox-prune@.service` e `@.timer`, in
`SYSTEMD_DIR`, una volta per host) e la loro drop-in del progetto
(`mailbox-prune-project.conf`), che cambiano solo nei commenti: le riscrive `setup-supervisor.sh`.
Il file del progetto del comando `devloop` e la mappa delle sostituzioni li riscrive
`setup-devloop.sh`. Restano sull'host, da togliere con questa sezione, la casella
`to-coordinator/`, con i messaggi rimasti, la copia di root del coordinatore `COORDINATOR_OPS_DIR`
(default `/usr/local/lib/devloop-coordinator`, con `PROJECT` `-<progetto>`), che da #966 nessuno
script aggiorna, e le righe dei parametri del coordinatore in `<parametri>`. Senza il passo le
copie di prima continuano come prima, con `to-coordinator/` creata e pulita, e `check-host.sh`
avvisa che le copie, le unità e il file del progetto sono diversi dal checkout e che
`to-coordinator/` c'è ancora. Nessuna chiave nuova dell'overlay né del file del progetto, nessun
parametro, sudoers o ACL nuovi; il comando `devloop` (`DEVLOOP_COMMAND`) non cambia. Il codice di
devloop non cambia: devloop mergia la PR di #994 come le altre, ma non fa il pin automatico di
quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 8.

**Prima**: le sezioni da [Il coordinatore tolto (#938)](#il-coordinatore-tolto-adr-0013-passo-5-938)
a [La riapertura e il riavvio del solo supervisore (#993)](#la-riapertura-e-il-riavvio-del-solo-supervisore-993)
sono fatte su ogni progetto dell'host: nessun overlay ha `[roles.coordinator]` né
`[apps.coordinator]` (`grep -nE '^\[(roles|apps)\.coordinator\]' <STATE_PATH>/config.local.toml`
non dà righe), e nessuna sessione del coordinatore è aperta. Altrimenti ci si ferma e si chiede
all'operatore.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #994), **per ogni progetto dell'host**,
con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>` è `PROJECT`, o
`_default` senza `PROJECT`, e i nomi fra `<…>` sono i valori di `<parametri>`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "La casella del
   coordinatore tolta (#994)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **la copia dei parametri**, con proprietario e modo, e il valore della copia di root del
   coordinatore. `<COORDINATOR_OPS_DIR>` è il valore della riga `COORDINATOR_OPS_DIR=` della copia
   o, senza la riga, il default di prima (`/usr/local/lib/devloop-coordinator`, con `PROJECT`
   `/usr/local/lib/devloop-coordinator-<progetto>`):

   ```bash
   cp -a <parametri> <lavoro>/params.994-<progetto>
   grep -n '^COORDINATOR_OPS_DIR=' <lavoro>/params.994-<progetto>
   ```

3. **i parametri del coordinatore tolti** da `<parametri>`, al suo posto; il `diff` mostra solo le
   righe tolte, e il `grep` dopo non dà righe:

   ```bash
   sed -i -E '/^(COORDINATOR_[A-Z_]+|EVENTS_STALE_AFTER)=/d' <parametri>
   diff <lavoro>/params.994-<progetto> <parametri>
   grep -nE '^(COORDINATOR_[A-Z_]+|EVENTS_STALE_AFTER)=' <parametri>
   ```

4. **i messaggi rimasti in `to-coordinator/`**: la casella si copia, con proprietari, modi e ACL,
   in `<lavoro>`, come registro; poi si elencano i messaggi mai spostati in `done/`. Se il `find`
   ne stampa, si dicono all'operatore i loro nomi, senza ripubblicarne il testo: li legge lui
   dalla copia, e l'agent dell'host non agisce su di essi. Se `to-coordinator/` non c'è, si salta
   al passo 6:

   ```bash
   cp -a <COORDINATION_DIR>/to-coordinator <lavoro>/to-coordinator.994-<progetto>
   find <lavoro>/to-coordinator.994-<progetto> -maxdepth 1 -type f ! -name '.*'
   ```

5. **la casella tolta**, con le sue ACL: `rm -r <COORDINATION_DIR>/to-coordinator`; poi `test -e
   <COORDINATION_DIR>/to-coordinator` esce con 1, e `to-supervisor/` e `to-operator/` ci sono
   ancora;

6. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura di
   `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/mailbox.sh`,
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`, `WATCHDOG_OPS_DIR/lib.sh`, delle copie dei parametri
   `SUPERVISOR_OPS_DIR/params.env` e `WATCHDOG_OPS_DIR/params.env` (senza le righe del passo 3) e
   della drop-in `SYSTEMD_DIR/devloop-mailbox-prune@<progetto>.service.d/project.conf`, e, per il
   primo progetto dell'host, delle due unità template della pulizia di `done/`, poi `systemctl
   daemon-reload`; le righe `systemctl enable --now` del watchdog e della sentinella ci sono a
   ogni esecuzione. Nessuna riga nomina `to-coordinator`. Un'altra azione che il
   passo non spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede
   all'operatore. Poi la sentinella riavviata sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

7. **devloop**, prima con `--dry-run`: le azioni nuove sono la riscrittura del file del progetto
   del comando `devloop`, `DEVLOOP_PROJECTS_DIR/params-<progetto>.env`, senza la riga
   `COORDINATOR_USER`, e della mappa delle sostituzioni `<STATE_PATH>/redactions.json`, senza
   l'utente e la copia di root del coordinatore. Una riga `ATTENZIONE: … ha la versione N, più
   recente …` vuol dire che il checkout non è il più nuovo dell'host, e un'altra azione che il
   passo non spiega che l'host non corrisponde ai parametri: in entrambi i casi ci si ferma e si
   chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

8. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

9. **la copia di root del coordinatore**, solo se la drop-in della pulizia non la nomina più (il
   `grep` dà `0`; altrimenti ci si ferma e si chiede all'operatore) e se c'è (`test -d`):

   ```bash
   grep -c '<COORDINATOR_OPS_DIR>' <SYSTEMD_DIR>/devloop-mailbox-prune@<progetto>.service.d/project.conf
   test -d <COORDINATOR_OPS_DIR> && rm -r <COORDINATOR_OPS_DIR>
   ```

10. **la verifica**: nessun `ERRORE` di `check-host.sh`; nel passo *Coordinatore ritirato* la riga
    `ok: <COORDINATION_DIR>/to-coordinator non c'è: nessuna casella del coordinatore`; nel passo
    *Pulizia di done/ delle caselle* le unità e la drop-in che coincidono con il checkout, dalla
    copia `<SUPERVISOR_OPS_DIR>`; nel passo *Comando devloop* il file del progetto che coincide.
    Poi lo script delle caselle rifiuta la casella del coordinatore (esce con 2, con `il
    coordinatore è ritirato (ADR 0013, passo 5)`), la pulizia di `done/` gira subito senza errori
    (`systemctl is-failed` non dice `failed`, e il journal non nomina `to-coordinator`), e la
    sentinella è attiva:

    ```bash
    sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
    sudo bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh --params <SUPERVISOR_OPS_DIR>/params.env list --box coordinator
    systemctl start devloop-mailbox-prune@<progetto>.service
    systemctl is-failed devloop-mailbox-prune@<progetto>.service
    journalctl -u devloop-mailbox-prune@<progetto> -n 5 --no-pager
    systemctl is-active devloop-role-sentinel@<progetto>.service
    ```

11. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
    del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`). La
    sessione del supervisore riceve `manutenzione: finita`, e dopo una compattazione rilegge la
    copia nuova del runbook.

**Rollback**: `<parametri>` di nuovo dalla copia del passo 2 (`cp -a <lavoro>/params.994-<progetto>
<parametri>`), poi `setup-supervisor.sh --params <parametri>` e `setup-devloop.sh --params
<parametri>` dal checkout della versione di prima, prima con `--dry-run`, che
rimettono le copie, le unità, la drop-in, il file del progetto, la mappa e una `to-coordinator/`
vuota, con le sue ACL; poi la sentinella riavviata e il pin della versione di prima. I messaggi
copiati al passo 4 restano in `<lavoro>` come registro, e la copia di root del coordinatore tolta
al passo 9 non si ricrea: nessuno script la usa.

## Il supervisore bloccato da un limite dell'operatore (#1046)

Con #1046 il runbook del supervisore ha la sezione *Blocked by a limit of the operator (#1046)*:
quando un limite che solo l'operatore supera (per primo il tetto giornaliero delle autorizzazioni,
`[delegations] max_authorizations_per_day`) lascia ferma la coda con lavoro pronto o in attesa, il
supervisore scrive subito in `to-operator/`, un messaggio per blocco, e non va a riposo finché
c'è lavoro che l'operatore può sbloccare ([decisione
dell'operatore](https://github.com/brushtyler/devloop/issues/1046#issuecomment-7626998553)). La
regola è solo del runbook: il codice di devloop, il dispatcher, `devloop notify` e le menzioni non
cambiano ([precisazione
dell'operatore](https://github.com/brushtyler/devloop/issues/1046#issuecomment-7627277332)).

La sessione rilegge la copia stabile del runbook, `SUPERVISOR_OPS_DIR/roles/supervisor.md` ([Le
istruzioni persistenti dei ruoli (#949)](#le-istruzioni-persistenti-dei-ruoli-949)), che il pin
non aggiorna: serve `setup-supervisor.sh` dal checkout nuovo, che la riscrive. Nessuna chiave
nuova dell'overlay né del file del progetto, nessun parametro, sudoers, ACL, unità o copia di root
nuovi. Senza il passo la copia resta quella di prima, e la sessione non conosce la regola.
devloop mergia la PR di #1046 come le altre, ma non fa il pin automatico di quel commit
né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1046), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il supervisore bloccato
   da un limite dell'operatore (#1046)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il supervisore**, prima con `--dry-run`: l'azione nuova è la riscrittura di
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`; le righe `systemctl enable --now` del watchdog e
   della sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica della copia installata**: uguale a quella del checkout, con la sezione nuova una
   volta, e nessun `ERRORE` di `check-host.sh`:

   ```bash
   cmp <checkout>/docs/devloop/roles/supervisor.md <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   grep -c '^## Blocked by a limit of the operator (#1046)$' <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   `cmp` deve uscire con 0 e il `grep -c` dare `1`;

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`).

Nessuna prova nella sessione del supervisore: un blocco per il tetto non si provoca a comando. La
sessione legge la regola nuova quando rilegge la copia stabile (dopo una compattazione, o al suo
prossimo avvio); la prima occorrenza reale fa da verifica, e il supervisore la annota nel diario.
L'agent dell'host non riavvia la sessione del ruolo e non scrive nella sessione.

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette la copia di prima, e il pin della versione di prima.

## Gli avvisi nella casella con devloop notify (#1050)

Con #1050 `devloop notify` ha il canale `mailbox`: con `[notify] backend = "mailbox"` e
`[notify] mailbox = "<SUPERVISOR_OPS_DIR>/host/mailbox.sh"` nell'overlay l'avviso all'operatore va
in `to-operator/` della casella del progetto, non su Telegram, come un involucro versionato
([docs/devloop/reference.md](../../docs/devloop/reference.md#notify)). Lo manda l'utente
`DEVLOOP_USER` con lo script della casella della copia di root del supervisore, `mailbox.sh send
--to operator`, il solo comando che lo script gli ammette: niente lettura, spostamento o
cancellazione di messaggi, nessuna casella dei ruoli ([decisione
dell'operatore](https://github.com/brushtyler/devloop/issues/1048#issuecomment-7630192248)). Il
permesso è una regola di sudo in `SUDOERS_FILE` (`ops/host/sudoers-supervisor`), che
`setup-supervisor.sh` installa e `check-host.sh` verifica: `DEVLOOP_USER` esegue come root
`/usr/bin/bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh send --to operator`, quel comando esatto, con
il testo da stdin. Il messaggio è di root: `DEVLOOP_USER` non ha nessun permesso sulla casella,
nessuna ACL su `to-operator/`, e non legge, non riscrive, non sposta e non cancella nessun
messaggio, nemmeno il suo. Il watchdog dei ruoli, con quel backend, non scrive più l'avviso in `to-operator/` anche
lui (una sola consegna): lo sa dal file `events/notify` dello `state_dir`, che `devloop run` scrive
al suo avvio; quando `devloop notify` non consegna, il comando devloop dell'host esegue come il
watchdog la sua scrittura diretta, di ripiego. Con Telegram, o senza `[notify]`, nulla cambia.

Servono le copie di root di `ops/` del supervisore e del watchdog con `mailbox.sh`,
`role-watchdog.sh` e `lib.sh` nuovi, il sudoers del supervisore con la regola nuova, e il comando devloop dell'host nuovo
(`DEVLOOP_COMMAND`, versione 5), per ogni progetto. La chiave dell'overlay è dell'operatore
(l'attivazione del canale): si scrive dopo il pin, perché una copia di prima rifiuta il backend
`mailbox` e devloop non partirebbe, e l'agent dell'host non la aggiunge da sé. Senza la chiave
il codice nuovo si comporta come prima. devloop mergia la PR di #1050 come le altre, ma non fa il
pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni
cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1050), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Gli avvisi nella casella
   con devloop notify (#1050)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il comando devloop dell'host**, prima con `--dry-run`: l'azione nuova è la riscrittura di
   `DEVLOOP_COMMAND` (al primo progetto dell'host; agli altri la riga `ok` del comando uguale).
   Un'altra azione che il passo non spiega vuol dire che l'host non corrisponde ai parametri: ci
   si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **il supervisore e il watchdog**, prima con `--dry-run`: le azioni nuove sono la riscrittura
   di `SUDOERS_FILE`, con in fondo la regola di `DEVLOOP_USER` (`<DEVLOOP_USER> ALL=(root)
   NOPASSWD:` e il comando di `mailbox.sh send --to operator`), la copia di `lib.sh` e di
   `host/mailbox.sh` in `SUPERVISOR_OPS_DIR`, di `lib.sh` e di `host/role-watchdog.sh` in
   `WATCHDOG_OPS_DIR`; nessuna ACL nuova di `DEVLOOP_USER` sulla casella. Le righe
   `systemctl enable --now` del watchdog e della
   sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non spiega: ci si ferma e si
   chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

4. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

5. **la chiave, solo se l'operatore l'ha indicata** per questo progetto (la sua attivazione del
   canale). Senza un'indicazione dell'operatore si salta al passo 6. Nell'overlay dello
   `state_dir` (`config.local.toml`), una copia di sicurezza in `<lavoro>`, poi la tabella
   `[notify]` al posto di quella di prima (le chiavi `chat_id` e `token_file` di Telegram non
   vanno con questo backend: devloop non partirebbe):

   ```toml
   [notify]
   backend = "mailbox"
   mailbox = "<SUPERVISOR_OPS_DIR>/host/mailbox.sh"
   ```

6. **la verifica**: nessun `ERRORE` di `check-host.sh`, con nel passo *sudoers del supervisore*
   le righe `ok: … coincide con ops/host/sudoers-supervisor` e `ok: visudo accetta il file`,
   nelle copie di root le righe `ok:
   …/host/mailbox.sh coincide con …` e `ok: …/host/role-watchdog.sh coincide con …`, e nel passo
   *Canale della casella degli avvisi* `ok: [notify] mailbox è …` con la chiave, `ok: l'overlay
   non ha [notify] backend = "mailbox" …` senza:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

7. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`; con una
   chiave sbagliata devloop non parte, e `run.log` dice perché).

**La prova**, con l'identità del dispatcher, l'utente `DEVLOOP_USER`. Senza la chiave: sudo gli
ammette come root solo il comando di `mailbox.sh send --to operator` (`sudo -l -U` lo elenca
con le regole che aveva già, le CLI come utente degli agent e l'helper dei turni), lo
script eseguito senza sudo gli rifiuta tutto (`l'utente di devloop esegue mailbox.sh solo con
sudo …`), e `devloop notify --test` esce con 1 e scrive `no channel is configured`. Con la
chiave: `devloop notify --test`, che il comando devloop dell'host esegue come `DEVLOOP_USER`,
esce con 0, e il messaggio è in `to-operator/` con proprietario `root`, la riga di testa `Da:
devloop (devloop notify)` e l'involucro `devloop-notice: 1` della condizione `test`. Il messaggio
di prova si archivia dopo averlo letto:

```bash
sudo -l -U <DEVLOOP_USER>
sudo -u <DEVLOOP_USER> bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh list
devloop --project <progetto> notify --test
sudo bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh list
sudo bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh show <id>
sudo bash <SUPERVISOR_OPS_DIR>/host/mailbox.sh done <id>
```

**Rollback**: prima la tabella `[notify]` di prima nell'overlay, dalla copia di sicurezza (una
copia di prima non conosce il backend `mailbox`), poi i passi 2 e 3 dal checkout della versione di
prima, che rimettono il comando e le copie di prima (con `--replace-newer` per il comando, che ha
una versione più alta), e il pin della versione di prima. Il passo 3 di prima riscrive anche
`SUDOERS_FILE` senza la regola di `DEVLOOP_USER`.

## Il riferimento visivo per implementer e fixer (#1061)

Con #1061 l'overlay di un progetto può avere la tabella `[visual_references]`, spenta per default:
la directory delle immagini di riferimento e l'indice JSON delle viste; un'issue elenca gli ID
delle viste che tocca nella sezione «Viste visive», e l'implementer e il fixer ricevono le
immagini del commit da cui nasce il branch
([docs/devloop/reference.md](../../docs/devloop/reference.md#visual-references)). Senza la tabella
il codice nuovo si comporta come prima: il pin non chiede di cambiare niente sull'host, e
l'implementazione non attiva la tabella su nessun progetto.

Il passo è la **verifica reale**, che i test della PR fanno solo con invocazioni simulate: un
progetto dimostrativo e le CLI vere, **dopo il merge e il pin**. devloop mergia la PR di #1061
come le altre, ma non fa il pin automatico di quel commit né dei successivi finché l'operatore
non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 1.

### Comandi

Come root, `<progetto>` è `PROJECT` del progetto, o `_default` senza `PROJECT`:

1. **il pin a mano**, per ogni progetto dell'host: `devloop --project <progetto> pin
   origin/main`. Il pin a mano fa riprendere il pin automatico. Nessun overlay cambia;
2. **il progetto dimostrativo**, solo se l'operatore ne indica uno: un repository di prova servito
   dall'host, mai un progetto reale. Senza un'indicazione dell'operatore il passo finisce qui. Nel
   suo `main` ci sono due immagini PNG in `design/reference/` e l'indice
   `design/reference/index.json` nel formato della reference, con due viste;
3. **la tabella**, nell'overlay del progetto dimostrativo (`config.local.toml` del suo
   `state_dir`), dentro la manutenzione (`devloop --project <progetto> maintenance start
   "Riferimento visivo (#1061)"`, poi `maintenance end`), con una copia di sicurezza in
   `<lavoro>`:

   ```toml
   [visual_references]
   directory = "design/reference"
   index = "design/reference/index.json"
   ```

   Il loop riparte: con una tabella sbagliata devloop non parte, e `run.log` dice perché;
4. **l'implementer claude**: un'issue di prova con la sezione «Viste visive» e un ID dell'indice,
   con `agent:ready`. Il prompt del turno (`*-issue-<n>-implement-*.prompt.md` nei log dello
   `state_dir`) ha la sezione `Visual references` con `.devloop-visual/01-<id>.png`;
   `devloop --project <progetto> follow issue-<n>` mostra la lettura del file; la PR aperta ha
   nel marker `visual` con il commit della base, e nella descrizione le differenze strutturali
   rimaste. Dopo il turno `.devloop-visual/` non è nel commit della PR;
5. **l'implementer codex**: lo stesso con un'altra issue di prova e `/devloop agent implementer`
   verso l'agent codex; la trascrizione della sessione (`follow`) ha l'immagine allegata;
6. **l'agent senza immagini**: lo stesso con l'agent agy; `run.log` ha la riga `the visual
   reference is skipped`, e il turno finisce come senza la tabella;
7. **la revisione fissata**: dopo aver cambiato su `main` l'immagine di una vista, un `/devloop fix`
   sulla PR del passo 4 dà al fixer l'immagine di prima, quella del commit nel marker;
8. **la fine della prova**: dentro la manutenzione, l'overlay del progetto dimostrativo torna dalla
   copia di sicurezza, salvo un'altra indicazione dell'operatore.

**Rollback**: prima si toglie `[visual_references]` da ogni overlay che l'ha (una copia di prima
rifiuta la chiave e devloop non partirebbe), poi il pin della versione di prima.

## Il confronto visivo del reviewer con le schermate della CI (#1062)

Con #1062 la tabella `[visual_references]` dell'overlay può avere anche `ci_workflow` e
`ci_artifact`, insieme e spente per default: il workflow del progetto che fotografa l'head di una
PR e il nome dell'artefatto che carica, con le immagini e un `manifest.json`. Il reviewer riceve
per ogni vista dell'issue l'immagine di riferimento e la schermata dell'head, dall'ultima
esecuzione riuscita di quel workflow sull'head esatto
([docs/devloop/reference.md](../../docs/devloop/reference.md#visual-comparison-of-the-reviewers),
con il formato del manifest e un esempio di job). Senza le due chiavi il codice nuovo si comporta
come prima: il pin non chiede di cambiare niente sull'host, e l'implementazione non attiva il
confronto su nessun progetto.

Il passo è la **verifica reale**, che i test della PR fanno solo con invocazioni e verdetti
simulati: un progetto dimostrativo, gli artefatti veri della CI e le CLI vere, **dopo il merge e
il pin**. devloop mergia la PR di #1062 come le altre, ma non fa il pin automatico di quel commit
né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 1.

### Comandi

Come root, `<progetto>` è `PROJECT` del progetto, o `_default` senza `PROJECT`:

1. **il pin a mano**, per ogni progetto dell'host: `devloop --project <progetto> pin
   origin/main`. Il pin a mano fa riprendere il pin automatico. Nessun overlay cambia;
2. **il progetto dimostrativo**, solo se l'operatore ne indica uno: lo stesso della verifica di
   #1061 o un altro repository di prova servito dall'host, mai un progetto reale. Senza
   un'indicazione dell'operatore il passo finisce qui. Nel suo `main` ci sono le immagini di
   riferimento e l'indice della [sezione di #1061](#il-riferimento-visivo-per-implementer-e-fixer-1061),
   e un workflow `screenshots.yml` come l'esempio della reference, che fa il checkout dell'head
   della PR, fotografa ogni vista dell'indice alla sua viewport e carica l'artefatto
   `screenshots` con `manifest.json`. Il workflow lo aggiunge l'operatore, come ogni file sotto
   `.github/`;
3. **le chiavi**, nell'overlay del progetto dimostrativo (`config.local.toml` del suo
   `state_dir`), dentro la manutenzione (`devloop --project <progetto> maintenance start
   "Confronto visivo (#1062)"`, poi `maintenance end`), con una copia di sicurezza in
   `<lavoro>`:

   ```toml
   [visual_references]
   directory = "design/reference"
   index = "design/reference/index.json"
   ci_workflow = "screenshots.yml"
   ci_artifact = "screenshots"
   ```

   Il loop riparte: con una chiave sbagliata devloop non parte, e `run.log` dice perché;
4. **il reviewer claude**: un'issue di prova con la sezione «Viste visive», con `agent:ready`;
   quando la CI della PR è verde, il prompt della review (`*-pr-<n>-review*.prompt.md` nei log
   dello `state_dir`) ha la sezione `Visual comparison` con
   `.devloop-visual/01-<id>-reference.png` e `.devloop-visual/01-<id>-head.png`, e `run.log` la
   riga `visual comparison of … views with the screenshots of run <id>`; `follow pr-<n>` mostra
   la lettura dei file. Una difformità strutturale voluta (un pulsante tolto nella PR) dà un
   rilievo bloccante `Visual structural difference: <id>`, che dopo il fix si chiude come gli
   altri, sulle schermate del nuovo head;
5. **il reviewer codex**: lo stesso con il reviewer codex; la trascrizione della sessione
   (`follow`) ha le immagini allegate, il riferimento prima della schermata;
6. **il reviewer senza immagini**: lo stesso con il reviewer agy; `run.log` ha la riga `the
   visual comparison is skipped: the CLI agy takes no images`, e la review finisce come senza le
   chiavi;
7. **le schermate non disponibili**: una review che parte mentre la CI dell'head è ancora in
   corso ha nella review la nota non bloccante `Confronto visivo saltato` («non ancora pronte»), e
   `run.log` la riga `the visual comparison is skipped`; la PR va avanti come senza le chiavi;
8. **la fine della prova**: dentro la manutenzione, l'overlay del progetto dimostrativo torna
   dalla copia di sicurezza, salvo un'altra indicazione dell'operatore.

**Rollback**: prima si tolgono `ci_workflow` e `ci_artifact` da ogni overlay che li ha (una copia
di prima rifiuta le chiavi e devloop non partirebbe), poi il pin della versione di prima.

## I browser di Playwright dell'utente degli agent (#1065)

Gli agent girano senza rete. Il passo di preparazione (`[prepare]`) installa le dipendenze del
lockfile, Playwright compreso, ma non i suoi browser, che Playwright scarica a parte (`playwright
install`): un turno non può aprire un browser headless (un'immagine, una schermata, uno spec e2e
in locale). Con #1065:

- **`[playwright] browsers`**, un fatto del progetto, spento per default: i browser che servono
  all'utente degli agent, fra `chromium`, `firefox` e `webkit`
  ([docs/devloop/reference.md](../../docs/devloop/reference.md#browsers-of-playwright));
- **`ops/host/playwright-browsers.sh`** li installa come `AGENT_USER`, con la rete dell'host, nella
  sua cache di Playwright (`~/.cache/ms-playwright` della sua HOME, dove li trova un turno), alla
  versione di `playwright-core` del `package-lock.json` del ramo principale: quello di
  `refs/remotes/origin/<DEFAULT_BRANCH>` del clone di devloop, che devloop aggiorna a ogni fetch,
  letto come `DEVLOOP_USER` senza rete. Mai `latest`: il lockfile deve avere una sola versione
  esatta di `playwright-core` (formati di npm da 1 a 3). Esegue `npx --yes
  playwright@<versione> install <browser>`, poi lo stesso comando con `--dry-run`, che nomina le
  directory della cache (le revisioni) di quella versione, e le scrive con la versione nel
  registro `~/.cache/devloop-playwright.json` dell'utente degli agent. Con l'opzione spenta non fa
  nulla;
- **`check-host.sh`**, nel passo *Browser di Playwright*, con l'opzione accesa dà un `ERRORE` se
  quel `package-lock.json` manca, non ha un formato supportato, non ha `playwright-core` o ne ha
  versioni diverse, e se i browser mancano, sono di un'altra versione del lockfile o hanno una
  revisione assente o incompleta nella cache. **Quando il lockfile cambia versione** `check-host.sh`
  lo segnala (`i browser sono di playwright-core <vecchia>, il lockfile chiede <nuova>`) e il passo
  si ripete. La versione la leggono entrambi con `ops/host/playwright-browsers.py`.

La rete degli agent resta spenta: scarica solo il passo sull'host. Nessun sudoers, nessuna ACL,
nessuna copia di root nuova (`check-host.sh` non ha copie di root); la chiave è del file del
progetto, che cambia solo l'operatore, e il codice fissato di prima la rifiuta: si scrive **dopo**
il pin ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)), e si toglie
prima del pin di una copia di prima. Serve `npx` (Node.js) nel `AGENT_PATH` dell'utente degli
agent, come per il `[prepare] cmd` di un progetto npm. devloop mergia la PR di #1065 come le altre,
ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a
mano: qui è il passo 2.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1065), **per ogni progetto dell'host**,
con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>` è `PROJECT`, o
`_default` senza `PROJECT`; `<STATE_DIR>`, `<AGENT_USER>`, `<AGENT_HOME>` e `<AGENT_PATH>` sono i
valori dei parametri del progetto:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "I browser di Playwright
   dell'utente degli agent (#1065)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico. Un progetto senza l'opzione si ferma qui e
   salta al passo 7, dopo la verifica del passo 5, che dice `[playwright] browsers è spenta`;

3. **la chiave, solo se l'operatore l'ha indicata** per questo progetto, con i browser che ha
   indicato. Senza un'indicazione dell'operatore si salta al passo 5. Nel file del progetto dello
   `state_dir` (`<STATE_DIR>/project.toml`), una copia di sicurezza in `<lavoro>`, poi la tabella:

   ```toml
   [playwright]
   browsers = ["chromium"]
   ```

4. **l'installazione**, prima con `--dry-run`, che legge la chiave e il lockfile e stampa la
   versione (`ok: playwright-core <versione>`) e i due comandi `npx --yes
   playwright@<versione> install` come `AGENT_USER`, senza eseguirli. Se si ferma (il lockfile
   manca, ha più versioni di `playwright-core` o un formato non supportato), non si forza: ci si
   ferma e si chiede all'operatore, che corregge il lockfile del progetto o la chiave:

   ```bash
   sudo bash <checkout>/ops/host/playwright-browsers.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/playwright-browsers.sh --params <parametri>
   ```

   Senza `--dry-run` scarica i browser e scrive il registro, poi finisce con la verifica di
   `check-host.sh` (righe `ok`);

5. **la verifica**: nessun `ERRORE` di `check-host.sh`, e nel passo *Browser di Playwright* le
   righe `ok: package-lock.json del ramo principale: playwright-core <versione>` e `ok: <browser>
   di playwright-core <versione> nella cache di Playwright (<directory>)`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **la prova di avvio headless**, come l'utente degli agent, con il suo `AGENT_PATH` e senza
   scaricare nulla (`npm_config_offline=true`: il pacchetto viene dalla cache di npm del passo 4):
   una schermata di una pagina vuota, nella sua cache, poi tolta. `npx` esce con 0 e il file c'è:

   ```bash
   sudo -u <AGENT_USER> -H -- env PATH=<AGENT_PATH> npm_config_offline=true \
       npx --yes playwright@<versione> screenshot --browser chromium about:blank \
       <AGENT_HOME>/.cache/devloop-playwright-prova.png
   sudo -u <AGENT_USER> -H -- rm <AGENT_HOME>/.cache/devloop-playwright-prova.png
   ```

   Se il browser non parte per una libreria di sistema mancante (`Host system is missing
   dependencies`), installarla (`npx playwright@<versione> install-deps chromium`, come root, con
   apt) cambia i pacchetti dell'host: ci si ferma e si chiede all'operatore;

7. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`; con una
   chiave sbagliata devloop non parte, e `run.log` dice perché).

**Quando `check-host.sh` segnala un'altra versione** (un aggiornamento di Playwright nel lockfile
del ramo principale) o un browser assente, il passo si ripete: i passi 1, 4, 5, 6 e 7, senza il
pin e senza la chiave. Le directory della versione di prima possono restare nella cache: il
registro nomina solo quelle della versione nuova, e solo quelle `check-host.sh` verifica.

**Rollback**: prima la chiave, tolta dal file del progetto o rimessa dalla copia di sicurezza (una
copia di prima non conosce `[playwright]` e devloop non partirebbe), poi il pin della versione di
prima. I browser e il registro nella cache dell'utente degli agent non hanno effetto senza la
chiave: restano, o si tolgono come `AGENT_USER` (`sudo -u <AGENT_USER> -H -- rm -rf
<AGENT_HOME>/.cache/ms-playwright <AGENT_HOME>/.cache/devloop-playwright.json`).

## Risveglio del supervisore Codex dopo la fine del turno (#1101)

Con #1101, il risveglio del supervisore (`host/role-wait.sh`) aggiunge `--deliver tmux` per le
sessioni interattive di Codex in tmux, dove la chiusura del turno non riattiva automaticamente un
comando in background: la sveglia verifica l'isolamento sulla sola sessione del progetto, tiene
il lock dell'attesa normale (`heartbeat/supervisor.lock` con `heartbeat/supervisor.wait`),
restituisce subito eventuali eventi già pendenti senza staccarsi e, a coda locale vuota, stacca
un processo immune a `SIGHUP` (`setsid`) con `DEVLOOP_ROLE_SESSION` conservato. All'arrivo di
eventi del flusso o messaggi della casella accorpa gli eventi ravvicinati (`--coalesce`), rispetta
pausa, manutenzione, stop, `roles-off` e riposo (`--rest`, nessun turno del modello durante la
quiete), salva le righe complete in `~/.local/state/devloop-supervisor-wait/<progetto>/last-wake.txt`
e consegna una riga singola alla sessione tmux solo quando il pannello è libero (mai in copy-mode,
durante un turno attivo o su una domanda di approvazione o fiducia, conservando sandbox e
perimetro di approvazione). Se la consegna fallisce (sessione chiusa, occupata oltre
`--delivery-timeout` o errore tmux), ripristina il cursore così nessun evento va perso e scrive
`heartbeat/supervisor.delivery-failed`. Il watchdog dei ruoli (`host/role-watchdog.sh`) e
`host/check-host.sh` segnalano subito sia la perdita dell'attesa dopo un battito valido
(`heartbeat/supervisor.wait` senza lock) sia una consegna fallita; `host/start-role.sh` passa
`--deliver tmux` nel primo messaggio delle sessioni Codex e con `--verify-delivery` distingue
sessione aperta, attesa viva e consegna riuscita.

Le parti dell'host che cambiano sono le copie di root di `ops/` (`SUPERVISOR_OPS_DIR` e
`WATCHDOG_OPS_DIR`: `lib.sh`, `host/role-wait.sh`, `host/role-watchdog.sh` e la copia del runbook
`SUPERVISOR_OPS_DIR/roles/supervisor.md`) e gli script eseguiti dal checkout (`host/start-role.sh`,
`host/check-host.sh`). Nessuna unità systemd, utente, sudoers, ACL o chiave di configurazione
nuova. Il codice di devloop non cambia: devloop mergia la PR come le altre, ma ferma il pin
automatico finché non si completa il passo e il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)). Per i progetti fissati a un tag con
`SOURCE_REF=v0.8.0` (come Sicurgest e FormaGest), la preparazione del tag candidato,
l'aggiornamento del singolo progetto, il collaudo della consegna e della scadenza del periodo a
casella vuota e il rollback sono in [Distribuzione del risveglio dei supervisori Codex ai progetti
su v0.8.0 (#1114)](#distribuzione-del-risveglio-dei-supervisori-codex-ai-progetti-su-v080-1114).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1101), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Risveglio del supervisore
   Codex dopo la fine del turno (#1101)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura di
   `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/role-wait.sh`,
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`, `WATCHDOG_OPS_DIR/lib.sh` e
   `WATCHDOG_OPS_DIR/host/role-watchdog.sh`; le righe `systemctl enable --now` del watchdog e
   della sentinella ci sono a ogni esecuzione. Un'altra azione inattesa ferma il passo per
   chiedere all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nei passi del
   supervisore e del *Watchdog dei ruoli* nessun avviso sulle copie diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`).

6. **la prova reale con Codex** (per i progetti il cui `[roles.supervisor]` usa `kind = "codex"`):
   fermare la sessione corrente del supervisore e riavviarla con `--verify-delivery` per
   verificare dal vivo sessione aperta, attesa viva e consegna di una sveglia dopo la fine del
   primo turno, più la presa in carico e il riarmo automatico:

   ```bash
   devloop --project <progetto> role stop supervisor --reason "Verifica risveglio Codex (#1101)"
   rm -f <COORDINATION_DIR>/rest/supervisor.stopped
   sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --verify-delivery supervisor
   ```

   Il comando deve finire con `Sessione avviata: sessione <sessione> aperta, attesa viva,
   consegna riuscita.` e codice 0, senza indebolire sandbox o approvazione (`--sandbox
   workspace-write --ask-for-approval on-request`). Poi verificare con un controllo del watchdog
   che lo stato risulti `ok` o `riposo` senza anomalie di attesa o consegna:

   ```bash
   systemctl start devloop-role-watchdog@<progetto>.service
   journalctl -u devloop-role-watchdog@<progetto> -n 5 --no-pager
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   Se `--verify-delivery` esce con 1 (per esempio consegna fallita o sonda non gestita dalla CLI
   Codex reale), lasciare la sessione aperta per la diagnosi, non scrivere nella sessione del
   ruolo, e riportare all'operatore l'esito e le righe del pannello.

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette `lib.sh`, `role-wait.sh`, `role-watchdog.sh` e la copia del runbook precedenti, e il pin
della versione di prima. I file ausiliari `heartbeat/supervisor.wait`,
`heartbeat/supervisor.lock`, `heartbeat/supervisor.delivery-ok` e
`heartbeat/supervisor.delivery-failed` che restano non li legge più la versione di prima; si
possono togliere come root.

## Ripristino del supervisore se il cambio di profilo fallisce (#1098)

Con #1098, `devloop --project <progetto> role switch supervisor` serializza il cambio per progetto
sul lock del riavvio (`devloop-role-restart-<progetto>.lock`, #950), conserva proprietario, modo e
ACL anche nella copia di backup dell'overlay (#885), rispetta pausa, manutenzione, stop e azioni in
corso, distingue su un utente condiviso i processi di un'altra sessione tmux aperta (per esempio una
sessione di configurazione di un altro progetto) da un processo davvero ambiguo, registra
durevolmente fase e tentativi in `$COORDINATION_DIR/rest/supervisor.switch` (644 di root) e
attribuisce il primo battito alla nuova sessione (`DEVLOOP_ROLE_START_ID` e
`heartbeat/supervisor.session`, con controllo dell'accesso agli helper in `start-role.sh --check` e
`--check-helpers`). Dopo un errore o un'interruzione, `role status` mostra fase, contatore e copia;
`role retry supervisor` consente un solo retry esplicito (senza azzerare il contatore su
interruzione o rilancio); `role rollback supervisor` ripristina overlay (proprietario, modo e ACL),
servizio e profilo precedente verificandone la salute e segnalando esplicitamente quando entrambi i
profili disponibili sono bloccati ([ops/README.md, «Il cambio di CLI dei ruoli
(#753)»](../README.md#il-cambio-di-cli-dei-ruoli-753)).

Le parti dell'host che cambiano sono il comando `devloop` condiviso (`host/devloop-command`,
`devloop-shared-version: 6`, installato da `setup-devloop.sh`), le copie di root di `ops/`
(`SUPERVISOR_OPS_DIR` e `WATCHDOG_OPS_DIR`: `lib.sh` e `host/role-wait.sh`, installate da
`setup-supervisor.sh`) e `host/start-role.sh` eseguito dal checkout. Nessuna unità systemd, utente,
sudoers, ACL o chiave di configurazione nuova. Il codice di devloop non cambia: devloop mergia la PR
come le altre, ma ferma il pin automatico finché non si completa il passo e il pin a mano ([Ogni
cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1098), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Ripristino del supervisore
   se il cambio di profilo fallisce (#1098)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`devloop-shared-version: 6`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root del supervisore e del watchdog**, prima con `--dry-run`: le azioni nuove sono
   la riscrittura di `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/role-wait.sh` e
   `WATCHDOG_OPS_DIR/lib.sh` (le righe `systemctl enable --now` del watchdog e della sentinella ci
   sono a ogni esecuzione). Un'altra azione inattesa ferma il passo per chiedere all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

4. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

5. **la verifica dell'installazione e degli helper**: nessun `ERRORE` di `check-host.sh`, nel passo
   *Comando devloop* la riga `ok: … coincide con ops/host/devloop-command`, poi `role status` e la
   verifica degli helper del supervisore (che non avviano sessioni né cambiano nulla):

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> role status
   sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --check-helpers supervisor
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`).

I cambi di profilo reali (`role switch`, `role retry`, `role rollback`) restano azioni riservate
all'operatore: l'agent dell'host esegue solo `--dry-run`, `role status` e `--check-helpers`.

**Rollback**: dal checkout della versione di prima, `setup-devloop.sh --params <parametri>
--replace-newer` (con la versione condivisa precedente, [#916](#le-versioni-dei-file-condivisi-dellhost-916))
e `setup-supervisor.sh --params <parametri>`, poi il pin della versione di prima. Eventuali file
`<COORDINATION_DIR>/rest/supervisor.switch` o `<COORDINATION_DIR>/heartbeat/supervisor.session` non
sono letti dalla versione di prima e si possono togliere come root.

## Distribuzione del risveglio dei supervisori Codex ai progetti su v0.8.0 (#1114)

Procedura operativa a richiesta per distribuire la correzione del risveglio post-turno dei
supervisori Codex ([Risveglio del supervisore Codex dopo la fine del turno
(#1101)](#risveglio-del-supervisore-codex-dopo-la-fine-del-turno-1101), PR #1102) ai progetti
fissati a un tag con `SOURCE_REF=v0.8.0` — in particolare **Sicurgest** e **FormaGest** —
coordinando [Un progetto con la sorgente a un tag nuovo
(#666)](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) e [Ripristino del supervisore se il
cambio di profilo fallisce (#1098)](#ripristino-del-supervisore-se-il-cambio-di-profilo-fallisce-1098)
(PR #1113). Come procedura a richiesta, se questo titolo compare nell'elenco stampato prima del
passo 1 di `#666`, non ripete le singole sezioni già eseguite lì.

Si applica **un progetto alla volta** (per esempio prima Sicurgest, dove il supervisore Codex ha
già riprodotto la perdita dell'attesa e la scadenza del periodo a casella vuota, poi FormaGest
solo dopo il collaudo completo del primo), usando i soli nomi dei parametri (`<progetto>`,
`<parametri>`, `<checkout>`, `<checkout del tag>`, `<tag nuovo>`, `<SERVICE_NAME>`,
`<COORDINATION_DIR>`, `<STATE_DIR>`, `SUPERVISOR_OPS_DIR`, `WATCHDOG_OPS_DIR`, `SUPERVISOR_USER`,
`DEVLOOP_COMMAND`), senza mai riportare valori reali dell'host nei testi pubblici.

### 1. Preparazione: commit candidato, prerequisiti e tag

Prima di creare il tag, verificare i prerequisiti sul `<commit candidato>` effettivamente scelto
(su `main` al 2026-12-19 il riferimento è `54833b8b6f12b6a2bd2895bd757bbdadd95677e7`; se viene
scelto un commit successivo, ripetere tutti i controlli qui sotto su quel commit) dal checkout
dell'operatore `<checkout>` aggiornato (`git -C <checkout> fetch origin --tags`):

```bash
git -C <checkout> merge-base --is-ancestor afeab6525fb11a5aece91c74b1df1b2d8040bec8 <commit candidato>
git -C <checkout> merge-base --is-ancestor 54833b8b6f12b6a2bd2895bd757bbdadd95677e7 <commit candidato>
git -C <checkout> show '<commit candidato>:ops/host/devloop-command' | grep -m 1 '^# devloop-shared-version: '
git -C <checkout> merge-base --is-ancestor 1598432fb7eab024c154bb615464ece1587dd292 <commit candidato>
```

- **Inclusione di #1102**: il primo comando deve uscire con codice 0, confermando che il candidato
  contiene `afeab6525fb11a5aece91c74b1df1b2d8040bec8` (PR #1102 / issue #1101).
- **Compatibilità con #1113, versione condivisa 6 e copie di root**: il secondo comando (codice 0
  se il candidato include PR #1113 / issue #1098) e il terzo (`# devloop-shared-version: 6` con
  #1113) verificano l'allineamento fra comando condiviso `devloop`, script del checkout e copie di
  root. Poiché sia #1102 sia #1113 modificano `ops/lib.sh`, `ops/host/role-wait.sh` e
  `ops/host/start-role.sh`, tutte le copie di root del progetto (`SUPERVISOR_OPS_DIR`: `lib.sh`,
  `host/role-wait.sh`, `roles/supervisor.md`; `WATCHDOG_OPS_DIR`: `lib.sh`,
  `host/role-watchdog.sh`) e gli script lanciati dal checkout (`host/start-role.sh`,
  `host/check-host.sh`) devono provenire dallo stesso `<checkout del tag>` (#687), mai da
  `<checkout>` su `main`. Per i file condivisi dell'host (`DEVLOOP_COMMAND`,
  `devloop-maintenance@.service` e `.timer`), `put_shared_template` in `ops/lib.sh` (#916)
  confronta `# devloop-shared-version: N` ed evita downgrade silenziosi se un altro progetto
  sull'host monta una versione più recente; se invece l'host ha ancora i file condivisi di `v0.8.0`
  (senza riga di versione), la sezione [Le versioni dei file condivisi dell'host
  (#916)](#le-versioni-dei-file-condivisi-dellhost-916) al passo 3 li aggiorna esplicitamente con
  `--replace-newer` una sola volta, dopo `--dry-run`.
- **Condizione #1112 se il candidato include #1110 (ADR 0010, Q10-5)**: il quarto comando esce con
  codice 0 se il candidato contiene il merge `1598432fb7eab024c154bb615464ece1587dd292` della PR
  #1110, che applica Q10-5 dell'[ADR
  0010](../../docs/adr/0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md#7-piano-delle-issue) e
  modifica `devloop/prompts/preflight.md` (il cui merge era riservato all'operatore). L'issue
  #1112 traccia l'incidente e la scelta riservata all'operatore fra **ratificare** il commit
  integrato o **ripristinare** il comportamento precedente. Finché #1112 resta aperta, non si
  rilascia un tag che porta `1598432fb7eab024c154bb615464ece1587dd292`: serve la ratifica
  esplicita dell'operatore su #1112; se l'operatore dispone il ripristino di #1110, scegliere il
  nuovo commit candidato dopo il ripristino e ripetere tutti i controlli sopra prima di creare il
  tag.

Quando il candidato soddisfa tutti i prerequisiti e l'installazione di devloop sul commit scelto
gira sana da almeno un'ora ([Releases of devloop](../../docs/devloop/guide.md#releases-of-devloop)),
l'operatore crea e pubblica il tag annotato `<tag nuovo>` con `git tag -a '<tag nuovo>' <commit
candidato> --cleanup=verbatim -F <message file>` e `git push origin '<tag nuovo>'`. Poi si prepara
il worktree fermo sul tag nuovo e si elencano le sezioni di `ops/host/migrate.md` introdotte tra
`v0.8.0` e `<tag nuovo>` prima di fermare il servizio (#666, #730):

```bash
git -C <checkout> fetch origin --tags
git -C <checkout> worktree add --detach <checkout del tag> '<tag nuovo>'   # la prima volta
git -C <checkout del tag> checkout --detach '<tag nuovo>'                  # le volte successive
git -C <checkout del tag> describe --tags --exact-match HEAD
git -C <checkout del tag> status --porcelain
git -C <checkout> show '<tag nuovo>:ops/host/migrate.md' | grep '^## ' \
    | grep -vxF -f <(git -C <checkout> show 'v0.8.0:ops/host/migrate.md' | grep '^## ') \
    | grep -vxF '## Un progetto con la sorgente a un tag nuovo (#666)'
```

`v0.8.0` contiene già [La manutenzione dell'host (#705)](#la-manutenzione-dellhost-705), quindi
l'intero aggiornamento del progetto si svolge in un'unica manutenzione aperta al passo 1 e chiusa
al passo 6 (#731). Se i titoli stampati concatenati su una riga superano il limite di 300
caratteri di `maintenance start "<sezioni>"`, fermarsi e concordare con l'operatore una dicitura
sintetica entro 300 caratteri (con il passaggio `v0.8.0 -> <tag nuovo>` e le sezioni interessate)
prima di aprire la manutenzione.

### 2. Aggiornamento del singolo progetto (Sicurgest, poi FormaGest)

Come root, per un solo progetto alla volta (prima Sicurgest, poi FormaGest solo dopo l'esito
positivo del collaudo della sezione 3 sul primo), seguendo [Un progetto con la sorgente a un tag
nuovo (#666)](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666):

1. **Aprire la manutenzione** (ferma il dispatcher del solo `<progetto>`):

   ```bash
   devloop --project <progetto> maintenance start "<sezioni>"
   ```

   Se non esce con codice 0, fermarsi e chiedere all'operatore. Le sessioni dei ruoli restano
   aperte fino al collaudo.

2. **Aggiornare `SOURCE_REF`** in `<parametri>`: sostituire `SOURCE_REF=v0.8.0` con
   `SOURCE_REF=<tag nuovo>`.

3. **Applicare le sezioni introdotte tra `v0.8.0` e `<tag nuovo>` dal solo `<checkout del tag>`**,
   nell'ordine del file, con `--params <parametri>`, senza aprire né chiudere una seconda
   manutenzione e senza pin o avvio del servizio dentro le singole sezioni (#731):

   - eseguire sempre prima `--dry-run` e verificare che ogni percorso, utente e servizio appartenga
     al solo `<parametri>` (un'azione inattesa ferma il passo per chiedere all'operatore);
   - per il comando condiviso `devloop` (`setup-devloop.sh`, #916, #1098): verificare che passi a
     `devloop-shared-version: 6` (o resti com'è con `ATTENZIONE` se sull'host è già installata una
     versione più recente; usare `--replace-newer` solo se sull'host i tre file condivisi sono
     ancora quelli di `v0.8.0` senza `# devloop-shared-version: N`, come in `#916`);
   - per le copie di root di supervisore e watchdog (`setup-supervisor.sh`, #1101, #1098):
     verificare in `--dry-run` l'aggiornamento di `SUPERVISOR_OPS_DIR/lib.sh`,
     `SUPERVISOR_OPS_DIR/host/role-wait.sh`, `SUPERVISOR_OPS_DIR/roles/supervisor.md`,
     `WATCHDOG_OPS_DIR/lib.sh` e `WATCHDOG_OPS_DIR/host/role-watchdog.sh`, poi applicare;
   - riallineare i clone della sorgente dei ruoli e il launcher con `setup-project.sh`:

     ```bash
     sudo bash <checkout del tag>/ops/host/setup-devloop.sh --params <parametri> --dry-run
     sudo bash <checkout del tag>/ops/host/setup-devloop.sh --params <parametri>
     sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
     sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri>
     sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri> --dry-run
     sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri>
     ```

   - se il progetto aveva ancora tracce del coordinatore in `<parametri>` o nell'overlay
     (`[roles.coordinator]`, `[apps.coordinator]`), eseguire le relative sezioni dell'elenco
     (#938, #994) prima del pin; annotare eventuali chiavi nuove dell'overlay per aggiungerle solo
     al passo 6, dopo il pin.

4. **Verificare l'installazione e gli helper** dal `<checkout del tag>`:

   ```bash
   sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri>
   sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> --check-helpers supervisor
   ```

   Nessun `ERRORE`: `check-host.sh` conferma `ok: il checkout di questo script è al tag <tag
   nuovo> fissato`, le copie di root in `SUPERVISOR_OPS_DIR` e `WATCHDOG_OPS_DIR` allineate e il
   comando condiviso `devloop-command` allineato (o più recente, con il solo avviso atteso);
   `--check-helpers` conferma l'accesso dell'utente del supervisore agli helper (#1113).

5. **Fissare il tag nuovo**:

   ```bash
   devloop --project <progetto> pin <tag nuovo>
   ```

   Se il pin fallisce con `devloop: invalid config: …`, risolvere la chiave segnalata (per esempio
   una chiave ritirata del coordinatore) prima di proseguire.

6. **Chiudere la manutenzione e verificare la ripartenza del dispatcher**: applicare come
   operatore eventuali chiavi nuove dell'overlay annotate al passo 3, poi chiudere la manutenzione
   e verificare che il dispatcher riparta e faccia tick senza errori:

   ```bash
   devloop --project <progetto> maintenance end
   systemctl is-active <SERVICE_NAME>
   devloop --project <progetto> status
   devloop --project <progetto> role status
   ```

   `systemctl is-active <SERVICE_NAME>` deve stampare `active`, senza `Traceback` né `ALERT:` in
   `run.log`.

### 3. Verifica e collaudo del risveglio Codex sul progetto aggiornato

Per ciascun progetto con `[roles.supervisor]` impostato su `kind = "codex"` (Sicurgest,
FormaGest), dopo la ripartenza del dispatcher eseguire dal solo `<checkout del tag>`:

1. **Riavvio con `--verify-delivery`**:

   ```bash
   git -C <checkout del tag> describe --tags --exact-match HEAD
   devloop --project <progetto> role stop supervisor --reason "Verifica risveglio Codex su <tag nuovo> (#1114)"
   rm -f <COORDINATION_DIR>/rest/supervisor.stopped
   sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> --verify-delivery supervisor
   devloop --project <progetto> measure close role-stop:supervisor
   ```

   Il comando `start-role.sh --verify-delivery` deve uscire con codice 0 e stampare `Sessione
   avviata: sessione <sessione> aperta, attesa viva, consegna riuscita.`, conservando `--sandbox
   workspace-write --ask-for-approval on-request`. Se esce con 1, lasciare aperta la sessione per
   la diagnosi, non scrivere nella sessione del ruolo e riportare all'operatore l'esito e le righe
   del pannello.

2. **Presa in carico, rinnovo del battito e riarmo dell'attesa**: verificare sullo stato del
   progetto (senza pubblicare percorsi reali dell'host):

   - **presa in carico**: il messaggio di sonda `*-startup-probe-*.txt` non è più in
     `<COORDINATION_DIR>/to-supervisor/` ma è archiviato in
     `<COORDINATION_DIR>/to-supervisor/done/`, e
     `<COORDINATION_DIR>/heartbeat/supervisor.delivery-ok` registra `tmux probe=<nome-sonda>`;
   - **rinnovo del battito**: `<COORDINATION_DIR>/heartbeat/supervisor` riporta un timestamp
     successivo alla consegna, e `<COORDINATION_DIR>/heartbeat/supervisor.session` (#1113)
     attribuisce il battito alla nuova sessione (`<sessione>` e `DEVLOOP_ROLE_START_ID` non `-`);
   - **riarmo dell'attesa**: `<COORDINATION_DIR>/heartbeat/supervisor.delivered` è stato rimosso al
     riarmo, `<COORDINATION_DIR>/heartbeat/supervisor.delivery-failed` è assente,
     `<COORDINATION_DIR>/heartbeat/supervisor.wait` dichiara `tmux` e il lock
     `<COORDINATION_DIR>/heartbeat/supervisor.lock` è tenuto (oppure `rest/supervisor` con
     `rest/supervisor.lock` se il turno è entrato in riposo `--rest`).

3. **Scadenza del periodo a casella vuota ([agenda #704](https://github.com/brushtyler/devloop-agenda/issues/704))**:
   prima di #1102, a casella vuota e senza eventi, l'helper terminava normalmente allo scadere di
   `ROLE_WAIT_PERIOD` (per esempio 14400 s su Sicurgest) con codice 0 e Codex lasciava il turno
   fermo fino all'intervento del watchdog dopo due periodi. Con `--deliver tmux`, allo scadere del
   periodo a casella vuota l'attesa staccata consegna alla sessione tmux la riga `periodo:
   <PERIOD>s senza eventi del supervisore: il controllo periodico`, salva il dettaglio in
   `~/.local/state/devloop-supervisor-wait/<progetto>/last-wake.txt`, registra
   `heartbeat/supervisor.delivery-ok` (modalità `tmux`) e `heartbeat/supervisor.delivered` e
   rilascia il lock; Codex riprende il turno, rinnova `heartbeat/supervisor` e riarma l'attesa (o
   entra in `--rest`). Verificare sul progetto aggiornato — alla prima scadenza periodica reale a
   casella vuota, oppure con una prova controllata a periodo breve in finestra concordata con
   l'operatore — che:

   - `last-wake.txt` riporti `periodo: … senza eventi del supervisore: il controllo periodico` a
     casella vuota;
   - `heartbeat/supervisor.delivery-ok` sia aggiornato con `tmux` e
     `heartbeat/supervisor.delivery-failed` resti assente;
   - entro `WAKE_ANSWER_TIMEOUT` (900 s) il supervisore rinnovi `heartbeat/supervisor`, rimuova
     `heartbeat/supervisor.delivered` e riarmi il lock (`heartbeat/supervisor.lock` o
     `rest/supervisor.lock`).

4. **Verifica del watchdog e del dispatcher**:

   ```bash
   systemctl start devloop-role-watchdog@<progetto>.service
   journalctl -u devloop-role-watchdog@<progetto> -n 5 --no-pager
   sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri> --no-apps
   systemctl is-active <SERVICE_NAME>
   ```

   Il watchdog deve riportare `supervisore ok` o `a riposo` senza anomalie di attesa persa o
   consegna fallita, `check-host.sh` deve chiudere senza `ERRORE` (mostrando `attesa viva (tmux)`
   e `ultima consegna riuscita` fuori dal riposo) e `<SERVICE_NAME>` deve restare `active`. Solo
   dopo questo esito positivo sul primo progetto (Sicurgest) si passa al successivo (FormaGest).

### 4. Ripristino (rollback) del singolo progetto a `v0.8.0`

Se l'aggiornamento o il collaudo fallisce sul singolo progetto, ripristinare a `v0.8.0` seguendo il
rollback di `#666`, nella manutenzione già aperta (oppure riaprendola con `devloop --project
<progetto> maintenance start "<sezioni>"` se è già stata chiusa):

1. Riportare il worktree `<checkout del tag>` su `v0.8.0` e verificarlo:

   ```bash
   git -C <checkout del tag> checkout --detach 'v0.8.0'
   git -C <checkout del tag> describe --tags --exact-match HEAD
   ```

2. Eseguire il rollback delle sezioni applicate al passo 3, dall'ultima alla prima (togliendo
   prima del pin eventuali chiavi nuove dell'overlay aggiunte al passo 6), e rimettere
   `SOURCE_REF=v0.8.0` in `<parametri>`.

3. Ripristinare le copie di root di `ops/` (`SUPERVISOR_OPS_DIR`, `WATCHDOG_OPS_DIR`), i clone dei
   ruoli e il launcher dal worktree su `v0.8.0`:

   ```bash
   sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri> --dry-run
   sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri>
   ```

   **File condivisi dell'host (`#916`, `devloop-shared-version: 6`)**: `v0.8.0` è precedente a #916
   e i suoi script non hanno `put_shared_template`, quindi riscrivono `DEVLOOP_COMMAND` e le unità
   della manutenzione senza la riga `# devloop-shared-version: N`. Se sull'host altri progetti
   girano su un checkout più nuovo (per esempio `devloop` su `main` con versione 6 o un altro
   progetto già su `<tag nuovo>`), subito dopo il setup da `v0.8.0` ripristinare i tre file
   condivisi dal checkout più nuovo dell'host con `--replace-newer` ([Le versioni dei file
   condivisi dell'host (#916)](#le-versioni-dei-file-condivisi-dellhost-916)):

   ```bash
   sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri del progetto più nuovo> --dry-run
   sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri del progetto più nuovo> --replace-newer --dry-run
   sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri del progetto più nuovo> --replace-newer
   sudo bash <checkout più nuovo>/ops/host/setup-devloop.sh --params <parametri del progetto più nuovo> --dry-run
   ```

   Solo se si intende riportare l'intero host a una versione precedente del comando condiviso (da
   un checkout con #916) si usa `--replace-newer` da quel checkout, sapendo che vale per tutti i
   progetti dell'host.

4. Rimuovere come root i file ausiliari introdotti da #1101 e #1098 che `v0.8.0` non legge
   (`<COORDINATION_DIR>/heartbeat/supervisor.wait`, `<COORDINATION_DIR>/heartbeat/supervisor.lock`,
   `<COORDINATION_DIR>/heartbeat/supervisor.delivery-ok`,
   `<COORDINATION_DIR>/heartbeat/supervisor.delivery-failed`,
   `<COORDINATION_DIR>/heartbeat/supervisor.session`, `<COORDINATION_DIR>/rest/supervisor.switch`).

5. Verificare con `check-host.sh` da `<checkout del tag>` su `v0.8.0`, fissare nuovamente `v0.8.0`,
   chiudere la manutenzione, confermare la ripartenza del dispatcher e riavviare la sessione del
   supervisore da `<checkout del tag>` su `v0.8.0`:

   ```bash
   sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> pin v0.8.0
   devloop --project <progetto> maintenance end
   systemctl is-active <SERVICE_NAME>
   devloop --project <progetto> role stop supervisor --reason "Rollback a v0.8.0 (#1114)"
   rm -f <COORDINATION_DIR>/rest/supervisor.stopped
   sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> supervisor
   devloop --project <progetto> measure close role-stop:supervisor
   ```

## Effort esplicito del supervisore per progetto (#1117)

Con #1117 `[roles.supervisor]` accetta la chiave facoltativa `effort`, validata per CLI e per
progetto (`claude`: `low`, `medium`, `high`, `max`; `codex`: `minimal`, `low`, `medium`, `high`,
`xhigh`), conservando la compatibilità quando `effort` manca. `devloop --project <progetto> role
switch supervisor` accetta `--cli` facoltativo e `--model`, `--effort`, `--provider`, così da
cambiare anche solo modello o solo effort sullo stesso fornitore, senza toccare i file condivisi
dell'utente del ruolo (`~/.claude/settings.json`, `~/.codex/config.toml`) né gli altri progetti
sullo stesso `SUPERVISOR_USER`. `start-role.sh` passa l'effort per sessione sulle opzioni della CLI
(`--effort <effort>` per Claude Code, `-c model_reasoning_effort="<effort>"` per Codex). `role
status` e `--dry-run` mostrano profilo richiesto, profilo effettivo e origine della configurazione,
indicando `effort sconosciuto` quando la CLI non lo attesta. Restano intatti stato durevole, retry
limitato e rollback verificato di #1098 ([ops/README.md, «Il cambio di CLI dei ruoli
(#753)»](../README.md#il-cambio-di-cli-dei-ruoli-753)).

Le parti dell'host che cambiano sono il codice fissato di devloop (`devloop/config.py`, che
riconosce `effort` in `[roles.supervisor]`: va fissato **prima** di scrivere `effort` nell'overlay),
il comando `devloop` condiviso (`host/devloop-command`, `devloop-shared-version: 7`, installato da
`setup-devloop.sh`), la copia di root di `ops/lib.sh` (`SUPERVISOR_OPS_DIR` e `WATCHDOG_OPS_DIR`,
installata da `setup-supervisor.sh`) e `host/start-role.sh` eseguito dal checkout. Nessuna unità
systemd, utente, sudoers o ACL nuovi. devloop mergia la PR come le altre, ma ferma il pin
automatico finché non si completa il passo e il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1117), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Effort esplicito del
   supervisore per progetto (#1117)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`devloop-shared-version: 7`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root del supervisore e del watchdog**, prima con `--dry-run`: le azioni nuove sono
   la riscrittura di `SUPERVISOR_OPS_DIR/lib.sh` e `WATCHDOG_OPS_DIR/lib.sh` (le righe `systemctl
   enable --now` del watchdog e della sentinella ci sono a ogni esecuzione). Un'altra azione
   inattesa ferma il passo per chiedere all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

4. **il pin a mano**, con la manutenzione aperta, **prima** di scrivere qualsiasi chiave `effort` in
   `[roles.supervisor]`: `devloop --project <progetto> pin origin/main`. Il pin a mano fa riprendere
   il pin automatico;

5. **la verifica dell'installazione, dello stato e dei prerequisiti del profilo** (compatibili con la
   manutenzione, non avviano sessioni né cambiano nulla): nessun `ERRORE` di `check-host.sh`, nel
   passo *Comando devloop* la riga `ok: … coincide con ops/host/devloop-command`, poi `role status`
   e `start-role.sh --check-helpers` con il profilo di prova:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> role status
   sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --check-helpers --effort high supervisor
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`);

7. **la verifica del dry-run di `role switch`**, solo dopo `maintenance end` (durante la
   manutenzione `devloop role switch` rifiuta anche `--dry-run`; non cambia nulla):

   ```bash
   devloop --project <progetto> role switch supervisor --effort high --dry-run
   ```

**Verifica sulle CLI reali (solo dall'operatore).** I cambi reali (`role switch`, `role retry`,
`role rollback`) restano azioni riservate all'operatore: l'agent dell'host esegue solo `--dry-run`,
`role status` e `--check-helpers`. Dopo il passo sopra, l'operatore può verificare sulle CLI reali
del progetto, scegliendo quando procedere:

- un cambio del solo effort (`devloop --project <progetto> role switch supervisor --effort <livello>`)
  e verifica con `devloop --project <progetto> role status` (profilo richiesto, profilo effettivo e
  origine) e dentro la sessione (`/model` su Claude Code, `/status` su Codex);
- un cambio su un profilo non supportato (es. `--effort xhigh` su Claude Code o `--effort max` su
  Codex), verificando il rifiuto prima di modificare overlay o sessione.

**Rollback**: rimuovere prima l'eventuale chiave `effort` da `[roles.supervisor]` dell'overlay (la
versione precedente di devloop la rifiuta come chiave sconosciuta), poi dal checkout della versione
di prima eseguire `setup-devloop.sh --params <parametri> --replace-newer` (versione condivisa
precedente, [#916](#le-versioni-dei-file-condivisi-dellhost-916)) e `setup-supervisor.sh --params
<parametri>`, quindi il pin della versione di prima e il riavvio della sessione del supervisore.

## Profili predisposti del supervisore e selezione rapida (#1118)

Con #1118 `[roles.supervisor]` accetta le chiavi facoltative `profile` e `[roles.supervisor.profiles.<nome>]`
per conservare per progetto profili predisposti del supervisore (con `ordinary` a `effort = "medium"`
come profilo pilota della supervisione ordinaria — scelta di configurazione — ed `escalation` a
`effort = "high"` per le escalation che lo richiedono), separati dai profili interni di preflight,
implementer e reviewer (ADR 0010, sezioni 5.1 e 6). La definizione dei profili (`role profile set|list
supervisor` o modifica di `[roles.supervisor.profiles.*]`) resta separata dalla selezione rapida
(`devloop --project <progetto> role select supervisor <profilo>`), che riusa lo stesso percorso di
cambio, i controlli di compatibilità e prerequisiti, lo stato durevole, `role retry` e `role
rollback` di #1098 e #1117 ([ops/README.md, «Il cambio di CLI dei ruoli
(#753)»](../README.md#il-cambio-di-cli-dei-ruoli-753)).

Le parti dell'host che cambiano sono il codice fissato di devloop (`devloop/config.py`, che
riconosce `profile` e `[roles.supervisor.profiles.*]` in `[roles.supervisor]`: va fissato **prima**
di scrivere tali chiavi nell'overlay), il comando `devloop` condiviso (`host/devloop-command`,
`devloop-shared-version: 8`, installato da `setup-devloop.sh`) e `host/start-role.sh` eseguito dal
checkout (che supporta `--check --profile <profilo>` e riporta l'origine del profilo predisposto).
Nessuna unità systemd, utente, sudoers, ACL o copia di `ops/lib.sh` nuovi. devloop mergia la PR come
le altre, ma ferma il pin automatico finché non si completa il passo e il pin a mano ([Ogni cambio
con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1118), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Profili predisposti del
   supervisore e selezione rapida (#1118)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`devloop-shared-version: 8`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta, **prima** di scrivere qualsiasi chiave `profile` o
   tabella `[roles.supervisor.profiles.*]` in `[roles.supervisor]`: `devloop --project <progetto>
   pin origin/main`. Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione, dello stato e dei prerequisiti** (compatibili con la
   manutenzione, non avviano sessioni né cambiano nulla): nessun `ERRORE` di `check-host.sh`, nel
   passo *Comando devloop* la riga `ok: … coincide con ops/host/devloop-command`, poi `role status`,
   `role profile list supervisor` e `start-role.sh --check-helpers`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> role status
   devloop --project <progetto> role profile list supervisor
   sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --check-helpers supervisor
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`);

6. **la verifica del dry-run della definizione e della selezione**, solo dopo `maintenance end`
   (durante la manutenzione `devloop role profile set` e `devloop role select` rifiutano anche
   `--dry-run`; non cambiano nulla):

   ```bash
   devloop --project <progetto> role profile set supervisor ordinary --effort medium --dry-run
   devloop --project <progetto> role profile set supervisor escalation --effort high --dry-run
   ```

**Verifica sulle CLI reali (solo dall'operatore).** La definizione reale dei profili e la selezione
rapida (`role profile set`, `role select`, `role retry`, `role rollback`) restano azioni riservate
all'operatore: l'agent dell'host esegue solo `--dry-run`, `role status`, `role profile list` e
`--check-helpers`. Dopo il passo sopra, l'operatore può predisporre e verificare sulle CLI reali
del progetto, scegliendo quando procedere:

- definire i due profili predisposti (`devloop --project <progetto> role profile set supervisor
  ordinary --effort medium` e `devloop --project <progetto> role profile set supervisor escalation
  --effort high`) e verificarli con `role profile list supervisor` e `start-role.sh --check-helpers
  --profile ordinary supervisor`;
- selezionare rapidamente `ordinary` e poi `escalation` (`devloop --project <progetto> role select
  supervisor ordinary` e `devloop --project <progetto> role select supervisor escalation`),
  verificando con `devloop --project <progetto> role status` (profilo richiesto, effettivo e origine
  `profilo predisposto '<nome>'`) e dentro la sessione (`/model` su Claude Code, `/status` su Codex);
- verificare il rifiuto di un profilo non supportato o non definito prima di qualsiasi modifica.

**Rollback**: **prima** di installare la versione precedente del comando condiviso
(`devloop-shared-version: 7`), verificare per ogni progetto con `devloop --project <progetto> role
status` che non esista alcuno stato di cambio di profilo pendente (`rest/supervisor.switch`); se un
cambio è interrotto o fallito, completarlo (`devloop --project <progetto> role retry supervisor`) o
ripristinarlo (`devloop --project <progetto> role rollback supervisor`) **con il comando nuovo**
(`devloop-shared-version: 8`) e verificare di nuovo con `role status` che non resti alcuno stato
pendente (la versione precedente del comando rifiuta `old_profile` e `new_profile` nello stato del
cambio come chiavi sconosciute). Rimuovere quindi le eventuali chiavi `profile` e le tabelle
`[roles.supervisor.profiles.*]` dall'overlay (la versione precedente di devloop le rifiuta come
chiavi sconosciute), poi dal checkout della versione di prima eseguire `setup-devloop.sh --params
<parametri> --replace-newer` (versione condivisa precedente,
[#916](#le-versioni-dei-file-condivisi-dellhost-916)), quindi il pin della versione di prima e
l'eventuale riavvio della sessione del supervisore.

## Propagazione dell'ID di avvio e conferma del risveglio Codex (#1121)

Con #1121 si risolvono i due difetti emersi nel collaudo reale di `v0.9.0` su Sicurgest che
bloccavano il rollout della sezione [Distribuzione del risveglio dei supervisori Codex ai progetti
su v0.8.0 (#1114)](#distribuzione-del-risveglio-dei-supervisori-codex-ai-progetti-su-v080-1114):

- **Propagazione dell'identità di avvio launcher–shell–waiter**: `host/start-role.sh` continua a
  esigere un battito attribuito alla nuova sessione (`heartbeat/supervisor.session` con sessione e
  `START_ID` esatti, mai `-`, sia al primo battito sia al riarmo dopo la sonda), ma oltre a
  `DEVLOOP_ROLE_START_ID` nell'ambiente della CLI imposta `DEVLOOP_ROLE_SESSION` e
  `DEVLOOP_ROLE_START_ID` nell'ambiente tmux della sessione e passa `--start-id <ID>` nel comando
  di risveglio Codex (`role-wait.sh --role supervisor --deliver tmux --start-id <ID>`).
  `host/role-wait.sh` accetta `--start-id` (propagandolo al processo staccato e al prompt di
  riarmo), conserva il fallback sull'ambiente tmux della sessione **solo** quando il processo è
  provato dentro la sessione del progetto (`TMUX_PANE` o discendenza da `#{pane_pid}`) e rifiuta
  comunque un pannello appartenente a un altro progetto; un helper esterno o residuo continua a
  scrivere `-` ed è rifiutato.
- **Conferma effettiva del turno e tutela contro la bozza non inviata**: `host/role-wait.sh
  --deliver tmux` attende oltre la finestra di paste-burst di Codex prima di inviare `Enter`,
  classifica lo stato del pannello con `ops_pane_wake_status` in `ops/lib.sh` (riutilizzando
  `ops_pane_text_busy_reason`), ritenta `Enter` in sicurezza solo se la sveglia resta nella bozza
  di input senza domande di approvazione né `copy-mode`, e registra `heartbeat/supervisor.delivery-ok`
  solo dopo conferma effettiva del turno. Se la CLI non accetta la sveglia (`bozza-non-inviata`,
  `turno-non-avviato`, `sessione-occupata:domanda-interattiva` o `sessione-chiusa`), non scrive
  `delivery-ok`, ripristina il cursore degli eventi per il recupero al riarmo successivo e scrive
  `heartbeat/supervisor.delivery-failed` così `role-watchdog.sh`, `check-host.sh` e `start-role.sh
  --verify-delivery` segnalano subito l'anomalia.

Le parti dell'host che cambiano sono le copie di root di `ops/` (`SUPERVISOR_OPS_DIR` e
`WATCHDOG_OPS_DIR`: `lib.sh`, `host/role-wait.sh` e `SUPERVISOR_OPS_DIR/roles/supervisor.md`) e
`host/start-role.sh` eseguito dal checkout. Nessuna unità systemd, utente, sudoers, ACL, versione
del comando condiviso o chiave di configurazione nuova.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1121), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) e la sezione
`#1114`); `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Propagazione ID avvio e
   conferma risveglio Codex (#1121)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **le copie di root del supervisore e del watchdog**, prima con `--dry-run`: le azioni nuove sono
   la riscrittura di `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/role-wait.sh`,
   `SUPERVISOR_OPS_DIR/roles/supervisor.md` e `WATCHDOG_OPS_DIR/lib.sh` (le righe `systemctl enable
   --now` di watchdog e sentinella ci sono a ogni esecuzione). Un'altra azione inattesa ferma il
   passo per chiedere all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`
   (oppure `devloop --project <progetto> pin <tag nuovo>` per i progetti fissati a un tag con
   `#1114`). Il pin a mano fa riprendere il pin automatico dove attivo;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nei passi del
   supervisore e del *Watchdog dei ruoli* nessun avviso sulle copie diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`).

6. **la verifica reale post-merge con la CLI Codex** (per i progetti il cui `[roles.supervisor]`
   usa `kind = "codex"`, prima su un solo progetto pilota come Sicurgest prima di procedere a
   FormaGest con `#1114`):

   - **passaggio dell'ID di avvio e consegna della sonda a fine turno**: fermare la sessione
     corrente e riavviarla con `--verify-delivery` (conservando `--sandbox workspace-write
     --ask-for-approval on-request`):

     ```bash
     devloop --project <progetto> role stop supervisor --reason "Verifica risveglio Codex (#1121)"
     rm -f <COORDINATION_DIR>/rest/supervisor.stopped
     sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --verify-delivery supervisor
     devloop --project <progetto> measure close role-stop:supervisor
     ```

     Il comando deve uscire con codice 0 e stampare `Sessione avviata: sessione <sessione> aperta,
     attesa viva, consegna riuscita.`. Verificare sullo stato del progetto (senza riportare
     percorsi reali dell'host nei testi pubblici) che:
     - `<COORDINATION_DIR>/heartbeat/supervisor.session` riporti `<sessione>` e un `START_ID`
       non `-` sia al primo battito sia dopo il riarmo post-sonda;
     - la sonda `*-startup-probe-*.txt` sia archiviata in `<COORDINATION_DIR>/to-supervisor/done/`,
       `<COORDINATION_DIR>/heartbeat/supervisor.delivery-ok` registri `tmux probe=<nome-sonda>`,
       `<COORDINATION_DIR>/heartbeat/supervisor.delivery-failed` sia assente e nessun messaggio di
       sveglia resti fermo nella bozza di input di Codex;
     - `<COORDINATION_DIR>/heartbeat/supervisor.lock` (o `rest/supervisor.lock` se a riposo) sia
       tenuto e `<COORDINATION_DIR>/heartbeat/supervisor.delivered` sia rimosso.

   - **scadenza ordinaria del periodo a casella vuota**: verificare (alla prima scadenza reale o
     con prova controllata a periodo breve concordata con l'operatore) che `last-wake.txt` registri
     `periodo: … senza eventi del supervisore: il controllo periodico`, che Codex accetti il turno
     senza lasciare il testo nella bozza, rinnovi `heartbeat/supervisor` e `supervisor.session` (con
     `START_ID` non `-`) e riarmi il lock entro `WAKE_ANSWER_TIMEOUT` (900 s).

   - **watchdog e stato dell'host**:

     ```bash
     systemctl start devloop-role-watchdog@<progetto>.service
     journalctl -u devloop-role-watchdog@<progetto> -n 5 --no-pager
     sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
     ```

     Il watchdog deve riportare `supervisore ok` o `a riposo` senza anomalie (`bozza-non-inviata`,
     `turno-non-avviato` o attesa persa). Se `--verify-delivery` esce con 1, lasciare aperta la
     sessione per la diagnosi, non scrivere nella sessione del ruolo e riportare all'operatore
     l'esito e le righe del pannello (senza percorsi reali dell'host).

**Rollback**: dal checkout della versione precedente, `setup-supervisor.sh --params <parametri>`
(che rimette `lib.sh`, `role-wait.sh` e la copia del runbook precedenti) e il pin della versione
precedente (o `v0.8.0` seguendo la sezione 4 di `#1114`).

## La chiave di episodio condivisa negli avvisi del supervisore (#1120)

Con #1120 `devloop notify` ha `--condition`: il supervisore manda il suo messaggio su un blocco
che devloop avvisa anche lui (un'escalation all'operatore, un passo sull'host che trattiene
l'auto-pin, la coda ferma, il tetto delle sue autorizzazioni, il backlog bloccato) con la chiave
dell'episodio che devloop tiene nel proprio stato, così il piano di controllo lo accorpa con
l'avviso del dispatcher in un solo elemento
([reference](../../docs/devloop/reference.md#notify)). Il runbook del supervisore lo prescrive
nelle sezioni *Notices to the operator (from #593)* e *Blocked by a limit of the operator
(#1046)*; senza episodio, o senza `[notify] backend = "mailbox"`, resta il percorso libero di
prima (`mailbox.sh send --to operator`).

La sessione rilegge la copia stabile del runbook, `SUPERVISOR_OPS_DIR/roles/supervisor.md` ([Le
istruzioni persistenti dei ruoli (#949)](#le-istruzioni-persistenti-dei-ruoli-949)), che il pin
non aggiorna: serve `setup-supervisor.sh` dal checkout nuovo, che la riscrive. Nessuna chiave
nuova dell'overlay né del file del progetto, nessun parametro, ACL, unità o copia di root nuovi;
il sudoers del supervisore ammette già `notify *`. Senza il passo la copia resta quella di
prima, e la sessione continua a scrivere messaggi liberi, come prima. devloop mergia la PR di
#1120 come le altre, ma non fa il pin automatico di quel commit né dei successivi finché
l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1120), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "La chiave di episodio
   condivisa negli avvisi del supervisore (#1120)"`, che ferma il servizio. Se non esce con
   codice 0, fermarsi;

2. **il supervisore**, prima con `--dry-run`: l'azione nuova è la riscrittura di
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`; le righe `systemctl enable --now` del watchdog e
   della sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica della copia installata e del comando**: la copia uguale a quella del checkout,
   con la regola nuova, nessun `ERRORE` di `check-host.sh`, e `--condition` noto a `devloop
   notify` della copia fissata (solo l'aiuto: nessun avviso parte):

   ```bash
   cmp <checkout>/docs/devloop/roles/supervisor.md <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   grep -c 'The same key as devloop' <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   devloop --project <progetto> notify --help
   ```

   `cmp` deve uscire con 0, il `grep -c` dare `2` e l'aiuto di `notify` elencare
   `--condition`;

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`).

Nessuna prova nella sessione del supervisore: un blocco non si provoca a comando. La sessione
legge la regola nuova quando rilegge la copia stabile (dopo una compattazione, o al suo prossimo
avvio); il primo blocco reale fa da verifica (l'involucro in `to-operator/` con la stessa riga
`notice:` dell'avviso di devloop), e il supervisore la annota nel diario. L'agent dell'host non
riavvia la sessione del ruolo e non scrive nella sessione.

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette la copia di prima, e il pin della versione di prima.

## Il prompt di agy da stdin (#1124)

Con #1124 devloop passa il prompt di un turno di agy da standard input, non più come argomento
(`agy -p <prompt>`): una sola riga JSON, `{"event": "user", "message": {"content": "<prompt>"}}`,
con `--input-format stream-json` e `--output-format stream-json`, senza `-p`, e stdin chiuso dopo
la riga ([reference](../../docs/devloop/reference.md#agy-permissions)). La riga del primo merge di
#1124 aveva `type` al posto di `event`, e agy 1.5.13 la rifiuta (codice 1, un `result` `ERROR`,
il campo `event` mancante): la corregge #1135, e la prova qui sotto vale solo con un checkout che
contiene quella correzione. Un prompt oltre
`MAX_ARG_STRLEN` (128 KiB con pagine di 4 KiB) parte, invece di essere rifiutato prima
dell'avvio come con #1122. I test di devloop lo provano con una CLI simulata; un turno di devloop
non può eseguire agy autenticato, quindi l'ingresso sulla CLI reale, con `--json-schema` e
`--settings`, e la lettura del suo output (`agy_envelope`) si provano qui, **prima** del pin.
Nessuna chiave nuova dell'overlay o del file del progetto, nessuno script, unità, sudoers o ACL
nuovi: il passo è la prova e il pin a mano. devloop mergia la PR di #1124 come le altre, ma non
fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 5.

Il passo vale per i progetti dell'host con un agent agy (`kind = "agy"` nel file del progetto o
nell'overlay); per gli altri bastano i passi 1, 5 e 6.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1124 e della sua correzione #1135), **per ogni progetto dell'host**
con un agent agy, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il prompt di agy da stdin
   (#1124)"`, che ferma il servizio: nessun turno di agy gira durante la prova. Se non esce con
   codice 0, fermarsi;

2. **la versione** di agy dell'utente degli agent: 1.5.13 o successiva, quella il cui aiuto
   dichiara `--input-format`. Con una versione precedente ci si ferma e si chiede all'operatore:

   ```bash
   sudo -u <AGENT_USER> -H -- <AGENT_HOME>/.local/bin/agy --version
   ```

3. **la prova autenticata**, come l'utente degli agent, in una directory `<tmp>` nuova che lui
   può leggere, con uno schema minimo e il permesso di un solo comando, come un turno di review
   di devloop (`--mode plan`). La riga su stdin la scrive `agents.agy_input` del checkout, il
   codice che devloop userà dopo il pin (#1135), e deve iniziare con `{"event": "user"`; `python3`
   chiude stdin dopo di essa, e agy deve finire da solo dopo il `result` del turno:

   ```bash
   install -d -m 755 <tmp>
   printf '%s\n' '{"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}' \
       > <tmp>/schema.json
   chmod 644 <tmp>/schema.json
   cd <tmp>
   python3 -I -c 'import sys; sys.path.insert(0, sys.argv[1]); from devloop import agents; sys.stdout.write(agents.agy_input(sys.argv[2]))' \
       <checkout> 'Run the shell command `git --version` with your shell tool, then put its output in the field answer.' \
       | tee <tmp>/stdin.ndjson \
       | sudo -u <AGENT_USER> -H -- <AGENT_HOME>/.local/bin/agy --input-format stream-json \
           --output-format stream-json --json-schema <tmp>/schema.json --mode plan \
           --settings '{"permissions": {"allow": ["command(git --version)"]}}' > <tmp>/agy.ndjson
   echo "exit $?"
   ```

   Deve stampare `exit 0`, senza restare in attesa, e `head -c 16 <tmp>/stdin.ndjson` deve dare
   `{"event": "user"`. Con la riga di prima della correzione (`{"type": "user", …}`) agy 1.5.13
   esce con 1 e un `result` `ERROR` che segnala il campo `event` mancante: in quel caso il
   checkout non contiene #1135;

4. **la lettura dell'output con il codice di #1124**: `agy_envelope` del checkout legge il
   `result` del turno come lo legge devloop:

   ```bash
   grep -c '"event": *"result"' <tmp>/agy.ndjson
   python3 -I -c 'import json, sys; sys.path.insert(0, sys.argv[1]); from devloop import agents; r = json.loads(agents.agy_envelope("agy", open(sys.argv[2]).read()) or "{}"); print(r.get("status"), r.get("structured_output"))' \
       <checkout> <tmp>/agy.ndjson
   ```

   Il `grep -c` deve dare `1` (un solo turno) e `python3` stampare `SUCCESS {'answer': 'git
   version …'}`. Se agy rifiuta un'opzione, non finisce da solo, non scrive il `result`, o il
   `result` non ha `SUCCESS` e `structured_output`, **non si fa il pin**: si salvano `stdin.ndjson`
   e `agy.ndjson` in `<lavoro>`, si chiude la manutenzione (passo 6, con la copia fissata di prima, che passa
   ancora il prompt come argomento) e si chiede all'operatore;

5. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

6. **la fine della manutenzione**: `rm -rf <tmp>`, poi `devloop --project <progetto> maintenance
   end`, con la verifica del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di
   `run.log`). Il primo turno reale di agy fa da verifica in più: nel suo log (`$ agy (…)`) c'è
   `--- stdout` con l'evento `result`, e nessun `not started: its prompt is`.

**Rollback**: il pin della versione di prima, che passa di nuovo il prompt ad agy come argomento
(con il rifiuto di #1122 oltre `MAX_ARG_STRLEN`). Il passo non cambia nessun file dell'host.

## Lettura della quota di Claude Code dai turni (#1091)

Con #1091 (ADR 0010, Q10-2) devloop esegue i turni di Claude Code con `--output-format
stream-json --verbose` al posto di `--output-format json`, legge il risultato strutturato e la
telemetria dall'evento finale `result` (`agents.claude_envelope`) e, dall'ultimo
`rate_limit_event` del turno, le finestre `five_hour` e `seven_day` di `unifiedWindows`
(`agents.claude_quota`), registrando nel record del turno (`quota`) e in
`<STATE_DIR>/quota-state.json` solo stato, percentuale, ora della lettura e reset disponibili
([reference](../../docs/devloop/reference.md#claude-code-quota-readings),
[protocol](../../docs/devloop/protocol.md#evidence-and-telemetry)). Un evento assente o malformato
non ferma il turno e lascia la lettura assente.

I test di devloop coprono il parser con sole fixture sintetiche costruite dai campi dell'ADR 0010:
nel repository non c'è una cattura reale di `rate_limit_event`. La verifica del formato reale si
esegue qui, dopo il merge, confrontando con il parser l'output `stream-json` di un **turno
ordinario di claude già eseguito**, senza avviare alcun turno dedicato (nessun consumo di quota
aggiuntivo). Nessuna chiave nuova dell'overlay o del file di progetto, nessuno script, unità,
sudoers o ACL nuovi. devloop mergia la PR di #1091 come le altre e trattiene il pin automatico
finché il pin a mano di questo passo non completa il passaggio
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

**Campione di quota esaurita mancante.** Questa verifica copre un turno ordinario riuscito (con
finestre in stato consentito o senza `rate_limit_event`); manca ancora un campione reale di quota
esaurita (`status` `rejected` con `resetsAt`), che resta coperto dalla sola fixture sintetica
finché un turno reale di Claude Code non lo mostra.

Il passo vale per i progetti dell'host con almeno un agent claude (`kind = "claude"` nel file del
progetto o nell'overlay); per gli altri bastano i passi 1, 2 e 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1091), **per ogni progetto dell'host**
con un agent claude, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Lettura della quota di
   Claude Code dai turni (#1091)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

3. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`);

4. **il confronto sul primo turno ordinario di claude già eseguito** (senza turni dedicati):
   appena il loop ha completato un turno ordinario di claude con la copia nuova (un log
   `<STATE_DIR>/logs/*-claude-*.log` il cui blocco `--- stdout` contiene eventi `stream-json`),
   passare il suo `stdout` al parser del checkout e controllare `<STATE_DIR>/quota-state.json`:

   ```bash
   LOG=$(ls -t <STATE_DIR>/logs/*-claude-*.log | head -n 1)
   python3 -I -c '
   import json, sys
   sys.path.insert(0, sys.argv[1])
   from devloop import agents
   text = open(sys.argv[2], encoding="utf-8").read()
   stdout = text.split("\n--- stdout\n", 1)[1].rsplit("\n--- stderr\n", 1)[0]
   env = json.loads(agents.claude_envelope("claude", stdout) or "{}")
   fields, models = agents.telemetry("claude", stdout)
   q = agents.claude_quota("claude", stdout, read_at="2026-01-01T00:00:00Z", group="claude")
   print("result:", bool(env.get("structured_output")), "is_error:", env.get("is_error"))
   print("telemetry:", fields, "models:", models)
   print("quota:", q)
   ' <checkout> "$LOG"
   test -f <STATE_DIR>/quota-state.json && cat <STATE_DIR>/quota-state.json
   ```

   Confrontare `quota` e `<STATE_DIR>/quota-state.json` con la riga `rate_limit_event` nel log
   (se la CLI l'ha emessa): devono coincidere le finestre `five_hour` e `seven_day` con solo
   `status`, `used_percent`, `read_at` e `resets_at` disponibili, e `result` / `telemetry` devono
   restare completi. Se la CLI ha emesso un `rate_limit_event` con una forma diversa che il parser
   non riconosce (`quota: None`), il turno non si è comunque fermato: aprire o aggiornare un'issue
   con la sola struttura dei campi (senza dettagli dell'host né dell'account).

**Rollback**: il pin della versione di prima, che torna a eseguire i turni di claude con
`--output-format json`. Il passo non cambia nessun file di sistema dell'host; un
`<STATE_DIR>/quota-state.json` eventualmente scritto è ignorato dalle versioni precedenti e può
essere lasciato o rimosso a loop fermo.

## Lettura della quota di Codex dai turni (#1092)

Con #1092 (ADR 0010, Q10-3) devloop raccoglie lo stato di quota Codex dai turni che già esegue:
controlla prima lo stdout di `codex exec --json` (`agents.codex_quota_detail`) e, se non riporta
eventi `rate_limits`, legge in sola lettura il solo file JSONL della sessione attribuita a quel
turno in `$AGENT_HOME/.codex/sessions/` (`follow.find_codex_session`, tramite `thread_id` di
`thread.started` e `cwd` di `session_meta`, senza mai affidarsi al solo file più recente né
seguire link simbolici), usando le ACL in sola lettura già impostate da
`ops/host/setup-agent-user.sh`. Registra nel record del turno (`quota`) e in
`<STATE_DIR>/quota-state.json` solo percentuale (`used_percent`), finestra (`window_minutes`, con
`10080` → `seven_day` e `300` → `five_hour`), reset (`resets_at`, UTC) e ora dell'osservazione
(`read_at`, UTC) disponibili ([reference](../../docs/devloop/reference.md#codex-quota-readings),
[protocol](../../docs/devloop/protocol.md#evidence-and-telemetry)). Un dato assente, malformato o
non attribuibile non ferma il turno, lascia `quota` assente nel record e `quota-state.json`
invariato, registra l'attesa in `<STATE_DIR>/quota-alerts.json` (`codex` entra in `quota.READERS`)
e scrive nel log il motivo (`absent` o `unattributable`) senza percorsi dell'host.

I test di devloop coprono il parser e l'attribuzione con sole fixture sintetiche: nel repository
non c'è una cattura abbinata reale di stdout `codex exec --json` e JSONL di sessione con dati di
quota. La verifica del formato reale e della fonte effettiva (stdout o JSONL) si esegue qui, dopo
il merge, confrontando **stdout e JSONL di un turno ordinario di codex già eseguito**, senza
avviare alcun turno dedicato (nessun consumo di quota aggiuntivo). Nessuna chiave nuova
dell'overlay o del file di progetto, nessuno script, unità, sudoers o ACL nuovi. devloop mergia
la PR di #1092 come le altre e trattiene il pin automatico finché il pin a mano di questo passo
non completa il passaggio ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

Il passo vale per i progetti dell'host con almeno un agent codex (`kind = "codex"` nel file del
progetto o nell'overlay); per gli altri bastano i passi 1, 2 e 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1092), **per ogni progetto dell'host**
con un agent codex, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Lettura della quota di
   Codex dai turni (#1092)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

3. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`);

4. **il confronto su un turno ordinario di codex già eseguito** (senza turni dedicati): appena il
   loop ha completato un turno ordinario di codex con la copia nuova (o usando un log
   `<STATE_DIR>/logs/*-codex-*.log` già presente insieme al corrispondente JSONL in
   `$AGENT_HOME/.codex/sessions/`), confrontare in sola lettura lo stdout del log e il JSONL
   attribuito, e controllare `<STATE_DIR>/quota-state.json`:

   ```bash
   LOG=$(ls -t <STATE_DIR>/logs/*-codex-*.log | head -n 1)
   python3 -I -c '
   import json, sys
   from pathlib import Path
   sys.path.insert(0, sys.argv[1])
   from devloop import agents, follow
   text = Path(sys.argv[2]).read_text(encoding="utf-8", errors="replace")
   stdout = text.split("\n--- stdout\n", 1)[1].rsplit("\n--- stderr\n", 1)[0]
   tid = agents.codex_thread_id(stdout)
   q_out, st_out = agents.codex_quota_detail("codex", stdout, read_at="2026-01-01T00:00:00Z", group="codex")
   print("thread_id:", bool(tid), "from_stdout:", st_out, q_out)
   sessions = Path(sys.argv[3]) / ".codex" / "sessions"
   if tid and sessions.is_dir():
       probe = json.dumps({"type": "thread.started", "thread_id": tid}) + "\n"
       for p in sorted(sessions.glob("*/*/*/*.jsonl"), key=lambda x: x.stat().st_mtime, reverse=True)[:40]:
           meta = follow.codex_session_meta(p, root=sessions)
           if meta and meta["id"] == tid:
               q_sess, st_sess = agents.codex_quota_detail(
                   "codex", probe, read_at="2026-01-01T00:00:00Z", group="codex",
                   workdir=meta["cwd"], sessions_root=sessions)
               print("from_session:", st_sess, q_sess)
               break
   ' <checkout> "$LOG" "$AGENT_HOME"
   test -f <STATE_DIR>/quota-state.json && cat <STATE_DIR>/quota-state.json
   ```

   Verificare quale fonte riporta i dati (`from_stdout: stdout` oppure `from_session: session`) e
   che `<STATE_DIR>/quota-state.json` riporti per il gruppo `codex` solo percentuale, finestra,
   reset UTC e `read_at` coerenti con il turno, senza campi dell'account né percorsi dell'host.
   Se la CLI emette i dati in una forma diversa che il parser non riconosce (`None`), il turno non
   si è comunque fermato: aprire o aggiornare un'issue con la sola struttura dei campi (senza
   dettagli dell'host né dell'account).

**Rollback**: il pin della versione di prima, che smette di leggere la quota dai turni di codex.
Il passo non cambia nessun file di sistema dell'host; le voci eventualmente scritte in
`<STATE_DIR>/quota-state.json` sono ignorate dalle versioni precedenti.

## I gruppi del server tmux all'avvio del supervisore (#1169)

Un utente di ruolo può servire più progetti (un utente per insieme di app, [#643](#utenti-dei-ruoli-per-insieme-di-app-643)),
e le sue sessioni tmux, di tutti i progetti, girano in **un solo server tmux**, quello dell'utente.
Il server ha i gruppi di quando è partito, e ogni sessione nuova nasce in esso e li eredita:
l'appartenenza a un gruppo data dopo (`usermod -aG`, da `setup-supervisor.sh` di un progetto
aggiunto allo stesso utente) vale solo per un server nuovo. La casella fra i ruoli del progetto è
`root:COORDINATION_GROUP` 2770 ([#543](#casella-fra-i-ruoli-e-sveglia-del-coordinatore-543)): una
sessione senza quel gruppo non legge la sua casella né scrive il battito, e prima di #1169 lo si
sapeva solo al limite dell'avvio (`--startup-timeout`, 300 secondi per default).

Con #1169 `ops/host/start-role.sh`, prima di avviare la sessione del supervisore, verifica
l'accesso effettivo della sessione nuova alla sua casella (`$COORDINATION_DIR/to-supervisor`, in
lettura) e alla directory del battito (`$COORDINATION_DIR/$COORDINATION_HEARTBEAT`, in scrittura)
nel contesto in cui la sessione nascerà (`ops_role_session_access` di `ops/lib.sh`): nel server
tmux già attivo dell'utente del ruolo, se c'è, con `tmux run-shell`, che esegue la sonda in un
processo figlio del server, con le sue credenziali (i gruppi di quando è partito, e le ACL); senza
server, come l'utente con `sudo`, il contesto del server nuovo. Ogni sonda ha un limite di 10
secondi e non cambia permessi, gruppi né sessioni. Con un accesso negato lo script si ferma subito,
con codice 1, **senza avviare la sessione**, e dice gli accessi negati; per spiegarli legge i
gruppi del processo del server (`ops_tmux_stale_groups`, da `/proc/<pid>/status`) e li confronta
con quelli configurati (`id -G`):

- se il server non ha `COORDINATION_GROUP` e la configurazione dell'utente lo ha, dice che il
  server ha i gruppi di quando è partito, quanti gruppi configurati mancano al processo (fra cui
  `$COORDINATION_GROUP`), quanti ne ha il processo non più configurati, quante sessioni ha il
  server, e rimanda a [il rimedio](#il-rimedio);
- altrimenti (il server ha il gruppo, o non c'è un server) dice che i gruppi non spiegano il
  diniego, o che non si leggono, e rimanda a [un accesso negato con i
  gruppi](#un-accesso-negato-con-i-gruppi).

Un accesso concesso non si rifiuta per i gruppi: con un'ACL che dà la casella all'utente, il server
senza il gruppo avvia la sessione. Se la sonda nel server non dà esito (`run-shell` senza risposta,
oltre il limite, o con un'uscita che non è quella della verifica), decide il confronto dei gruppi: senza il gruppo lo script si ferma come sopra;
con i gruppi che non si leggono l'avvio prosegue con un `ATTENZIONE`. Il testo ha solo nomi di
parametri e numeri: né l'utente, né i nomi dei gruppi, né il pid, né percorsi dell'host (#583).
Senza server tmux dell'utente e con gli accessi (la ripartenza ordinaria) la sessione nasce in un
server nuovo con i gruppi configurati, e l'avvio è quello di prima. `role start`, `role boot`,
`role restart` e `resume`, che eseguono `start-role.sh` del checkout dell'operatore, si fermano
allo stesso modo.

Questa è la prima tranche: la diagnosi e l'avviso prima del limite dell'avvio. Nessuna correzione
strutturale (un socket tmux per progetto, il riavvio automatico delle sessioni degli altri
progetti, un'altra gestione dei permessi della casella): resta a un cambio a parte. Le parti
dell'host che cambiano sono `host/start-role.sh` e `lib.sh` eseguiti dal checkout, e le copie di
root di `lib.sh` (`SUPERVISOR_OPS_DIR` e `WATCHDOG_OPS_DIR`), che il pin non aggiorna. Nessuna
unità systemd, utente, sudoers, ACL, parametro o chiave nuova dell'overlay o del file del
progetto.

### Il rimedio

Quando `start-role.sh` si ferma con la diagnosi, il server tmux dell'utente va fatto ripartire: esce
quando si chiude la sua ultima sessione, e il server che avvia poi `start-role.sh` ha i gruppi
configurati. Le sessioni del server possono essere dei supervisori di **altri progetti** serviti
dallo stesso utente: chiuderle li ferma, quindi lo decide l'operatore. Come root, con
`<utente>` l'utente del supervisore (`SUPERVISOR_USER` dei parametri):

1. **le sessioni del server**, in sola lettura:

   ```bash
   sudo -u <utente> -H tmux list-sessions -F '#{session_name}'
   ```

2. **lo stop dei supervisori di quelle sessioni**, progetto per progetto (`<progetto>` dal nome
   della sessione `devloop-supervisor-<progetto>`), con l'accordo dell'operatore:

   ```bash
   devloop --project <progetto> role stop supervisor --reason "Gruppi del server tmux (#1169)"
   ```

3. **il server chiuso**: `sudo -u <utente> -H tmux list-sessions` deve uscire con un errore (nessun
   server). Se restano sessioni che non sono di devloop, fermarsi e chiedere all'operatore;

4. **il riavvio**, prima del progetto che si è fermato sulla diagnosi, poi degli altri dello stesso
   utente: `devloop --project <progetto> role start supervisor`, che aspetta il primo battito.

### Un accesso negato con i gruppi

Quando `start-role.sh` si ferma perché la sessione nuova non accede alla casella o al battito, ma i
gruppi non lo spiegano (il server ha `COORDINATION_GROUP`, o non c'è un server), sono i permessi
della casella fra i ruoli: `start-role.sh` non li cambia. Come root, con la manutenzione del
progetto aperta:

1. **la diagnosi**, in sola lettura: `sudo bash <checkout>/ops/host/start-role.sh --params
   <parametri> --check-helpers supervisor` e `sudo bash <checkout>/ops/host/check-host.sh --params
   <parametri> --no-apps`, che dicono gli accessi da fare;
2. **i permessi previsti per il ruolo**, prima con `--dry-run`: `sudo bash
   <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run`, poi senza, che rimette
   la casella `root:COORDINATION_GROUP` 2770 e il gruppo dell'utente. Un'azione inattesa ferma il
   passo per chiedere all'operatore; un'ACL o un permesso diverso da quelli del setup lo decide
   l'operatore;
3. **il riavvio**: `devloop --project <progetto> role start supervisor`, che aspetta il primo
   battito.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1169), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "I gruppi del server tmux
   all'avvio del supervisore (#1169)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **le copie di root del supervisore e del watchdog**, prima con `--dry-run`: le azioni nuove sono
   la riscrittura di `SUPERVISOR_OPS_DIR/lib.sh` e `WATCHDOG_OPS_DIR/lib.sh` (le righe `systemctl
   enable --now` di watchdog e sentinella ci sono a ogni esecuzione). Un'altra azione inattesa
   ferma il passo per chiedere all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, e nei passi del
   supervisore e del *Watchdog dei ruoli* nessun avviso sulle copie diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`);

6. **la verifica reale**, in sola lettura, senza chiudere né avviare sessioni: i gruppi del server
   tmux già attivo dell'utente del supervisore confrontati con quelli configurati, con la stessa
   funzione che usa `start-role.sh`. Esce con 1 se non c'è un server, o se il server ha
   `COORDINATION_GROUP`; con 0, e tre numeri, se il server non lo ha: il prossimo avvio del
   supervisore di un progetto di quell'utente si fermerà sulla diagnosi, e serve [il
   rimedio](#il-rimedio), deciso dall'operatore:

   ```bash
   sudo bash -c '. <checkout>/ops/lib.sh; PARAMS_FILE=$1; ops_load_params
       ops_tmux_stale_groups "$SUPERVISOR_USER" "$COORDINATION_GROUP" && echo "uscita: 0" || echo "uscita: $?"' _ <parametri>
   ```

   Poi l'accesso effettivo della sessione nuova alla casella e al battito, con la sonda che usa
   `start-role.sh` (nel server tmux già attivo, se c'è; altrimenti come l'utente): esce con 0 se
   gli accessi ci sono, con 1 e le righe `da fare:` se uno è negato (con il gruppo mancante, [il
   rimedio](#il-rimedio); altrimenti [un accesso negato con i
   gruppi](#un-accesso-negato-con-i-gruppi)), con 2 se la sonda non dà esito:

   ```bash
   sudo bash -c '. <checkout>/ops/lib.sh; PARAMS_FILE=$1; ops_load_params
       ops_role_session_access supervisor "$SUPERVISOR_USER" && echo "uscita: 0" || echo "uscita: $?"' _ <parametri>
   ```

   La prova del caso reale, un server tmux già attivo e poi un progetto aggiunto allo stesso
   utente, si fa alla prossima aggiunta di un progetto a un utente di ruolo condiviso: il primo
   `role start supervisor` del progetto nuovo deve fermarsi subito con la diagnosi, senza aspettare
   il limite dell'avvio, e dopo il rimedio avviarsi con `Sessione avviata`. Nei testi pubblicati si
   riportano l'esito e i numeri della diagnosi, senza utenti, gruppi o percorsi dell'host.

**Rollback**: dal checkout della versione precedente, `setup-supervisor.sh --params <parametri>`
(che rimette le copie di `lib.sh` precedenti) e il pin della versione precedente; `start-role.sh`
torna ad avviare la sessione e ad aspettare il limite dell'avvio.

## Le sveglie della sessione precedente e l'avviso unico al passaggio alla casella (#1171)

All'uscita da una manutenzione il watchdog dei ruoli prendeva per attuale una sveglia senza
risposta di una sessione precedente del supervisore, giorni prima, e lo diceva all'operatore; e al
passaggio di `[notify]` al backend `mailbox` lo stesso avviso arrivava due volte in `to-operator/`:
il watchdog, che sa il backend solo dal file `notify` del flusso degli eventi scritto da `devloop
run`, lo scriveva da sé, e `devloop notify`, che legge l'overlay già aggiornato, lo scriveva di
nuovo pochi secondi dopo. Con #1171:

- **le consegne attribuite al loro avvio**: `host/role-wait.sh` registra con la sveglia consegnata
  (`heartbeat/supervisor.delivered`, ora `"<ora> avvio=<avvio>"`) e con la consegna fallita
  (`heartbeat/supervisor.delivery-failed`, ora `"<ora> <motivo> avvio=<avvio>"`) l'avvio di
  `start-role.sh` della sua sessione (`-` se non è noto). `host/role-watchdog.sh` le conta solo
  se sono dell'avvio dell'ultimo battito o riposo (`heartbeat/supervisor.session`,
  `ops_delivery_current` di `lib.sh`): una consegna di un avvio diverso, o, per un registro scritto
  prima di #1171, senza l'avvio, una consegna più vecchia dell'ultimo battito o riposo, non apre un
  episodio sulla sessione nuova, e lo dice una riga nel journal del watchdog (`è di un avvio
  precedente del ruolo: non conta`). Quelle della sessione attuale restano segnalate, con la stessa
  chiave e la stessa cadenza;
- **un avviso solo al passaggio a `mailbox`**: il watchdog segna ora in `operator-box` del suo
  stato anche come ha scritto l'avviso (`"<da quando> controllo"` o `"<da quando> ripiego"`), e
  `watchdog alarm` del comando `devloop` dell'host, con l'overlay che dice `mailbox` e l'avviso già
  scritto dal controllo, non fa partire `devloop notify` entro l'intervallo di `[notify]` dal suo
  "da quando"; dopo, `devloop notify` lo ripete con la stessa chiave
  (`roles-stopped:<progetto>:<da quando>`). La scrittura di ripiego resta per un vero fallimento
  di `devloop notify`.

Le parti dell'host che cambiano sono le copie di root di `ops/` del supervisore e del watchdog
(`SUPERVISOR_OPS_DIR` con `lib.sh` e `host/role-wait.sh`, `WATCHDOG_OPS_DIR` con `lib.sh` e
`host/role-watchdog.sh`, installate da `setup-supervisor.sh`) e il comando `devloop` condiviso
(`host/devloop-command`, `devloop-shared-version: 9`, installato da `setup-devloop.sh`), che il
pin non aggiorna. Nessuna unità systemd, utente, sudoers, ACL, parametro o chiave nuova
dell'overlay o del file del progetto. I registri scritti prima restano validi: il watchdog li
attribuisce con l'ora.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1171), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>`
è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Le sveglie della sessione
   precedente e l'avviso unico al passaggio alla casella (#1171)"`, che ferma il servizio. Se non
   esce con codice 0, fermarsi;

2. **il comando `devloop`**, prima con `--dry-run`: l'azione nuova è la riscrittura del comando
   (`devloop-shared-version: 9`). Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

3. **le copie di root del supervisore e del watchdog**, prima con `--dry-run`: le azioni nuove sono
   la riscrittura di `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/role-wait.sh`,
   `WATCHDOG_OPS_DIR/lib.sh` e `WATCHDOG_OPS_DIR/host/role-watchdog.sh` (le righe `systemctl enable
   --now` di watchdog e sentinella ci sono a ogni esecuzione). Un'altra azione inattesa ferma il
   passo per chiedere all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

4. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

5. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, nel passo *Comando
   devloop* la riga `ok: … coincide con ops/host/devloop-command`, e nei passi del supervisore e
   del *Watchdog dei ruoli* nessun avviso sulle copie diverse dal checkout:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`);

7. **la verifica reale**, in sola lettura, senza chiudere né avviare sessioni: alla prima sveglia
   consegnata dopo il passo il registro ha l'avvio della sessione, lo stesso del registro della
   sessione (il terzo campo), e il watchdog non segnala consegne di un avvio precedente come
   anomalie:

   ```bash
   sudo cat <COORDINATION_DIR>/heartbeat/supervisor.delivered <COORDINATION_DIR>/heartbeat/supervisor.session
   sudo journalctl -u <WATCHDOG_UNIT>.service --since today --no-pager
   ```

   Il registro della sveglia c'è solo fra una consegna e il riarmo: se manca, la verifica si
   ripete alla sveglia successiva. Il passaggio di un progetto a `[notify] backend = "mailbox"`,
   quando l'operatore lo decide, si fa con la sezione [Gli avvisi nella casella con devloop notify
   (#1050)](#gli-avvisi-nella-casella-con-devloop-notify-1050): un avviso del watchdog in quella
   finestra arriva in `to-operator/` una volta sola, e il journal dell'unità
   `devloop-role-watchdog-notify@<progetto>` dice `è già in to-operator/, scritto dal watchdog`.
   Nei testi pubblicati si riportano gli esiti, senza percorsi dell'host.

**Rollback**: dal checkout della versione precedente, `setup-supervisor.sh --params <parametri>`
(che rimette le copie di `lib.sh`, `role-wait.sh` e `role-watchdog.sh` precedenti),
`setup-devloop.sh --params <parametri> --replace-newer` (il comando con `devloop-shared-version:
8`, [#916](#le-versioni-dei-file-condivisi-dellhost-916)) e il pin della versione precedente. Il
watchdog di prima legge i registri nuovi (l'ora è il primo campo; nel motivo di una consegna
fallita compare anche `avvio=<avvio>`) e torna a segnalare le consegne di ogni avvio; `operator-box`
con il secondo campo non è più riconosciuto dal ripiego, che riscrive l'avviso in corso una volta.

## L'attesa stdout del supervisore Codex all'avvio (#1170)

Nel collaudo su `v0.10.0` di un progetto con il supervisore Codex, la sessione nuova ha scritto il
primo battito e ha preso in carico messaggi, ma ha armato il risveglio senza `--deliver tmux` e
senza `--start-id`: `heartbeat/supervisor.wait` aveva il modo `wait` (la consegna `stdout`) e
`heartbeat/supervisor.session` l'identificativo `-`, mentre l'ambiente tmux della sessione aveva
quello dato da `start-role.sh`. `start-role.sh --verify-delivery` ha atteso fino al limite
dell'avvio (`--startup-timeout`, 300 secondi per default) e ha concluso che mancava il primo battito
attribuibile alla sessione nuova, come per un supervisore che non scrive battiti. Il riarmo esplicito
con `--deliver tmux` e l'identificativo reale ha dato un'attesa `tmux`, e il messaggio della casella
è stato consegnato dopo il turno e archiviato: il trasporto funziona, è l'aggancio all'avvio che
sbaglia.

Con #1170 `ops/host/start-role.sh` riconosce il caso appena lo vede: un marker nuovo di
`heartbeat/supervisor.session`, scritto dopo l'avvio con la sessione attesa, ma con l'identificativo
dell'avvio `-`, o, con Codex, un `heartbeat/supervisor.wait` nuovo con il modo `wait` (l'attesa
stdout, che a Codex non consegna le sveglie dopo il turno). Lo segnala subito nel suo log, su
stderr, con un `ATTENZIONE` che dice il motivo (`identificativo dell'avvio mancante ('-')`,
`attesa in modalità stdout invece che tmux`, o entrambi) e il **riarmo esatto**:

```text
Riarmo: nella sessione (sudo -u <utente> -H tmux attach -t <sessione>), chiudere l'attesa armata male e lanciare bash <SUPERVISOR_OPS_DIR>/host/role-wait.sh --role supervisor --deliver tmux --start-id <ID> (ops/host/migrate.md, «L'attesa stdout del supervisore Codex all'avvio (#1170)»).
```

dove `<ID>` è l'identificativo di questo avvio, lo stesso del primo messaggio della sessione e del
suo ambiente tmux (con Claude Code il riarmo è lo stesso, senza `--deliver tmux`). L'attesa
dell'avvio continua: un riarmo corretto entro il limite la fa passare, e con `--verify-delivery` il
collaudo resta quello di [#1121](#propagazione-dellid-di-avvio-e-conferma-del-risveglio-codex-1121):
attesa `tmux`, identificativo reale, consegna della sonda dopo il turno, archiviazione e riarmo.
Senza riarmo, al limite il verdetto nomina l'attesa armata male, con lo stesso riarmo, distinto da
quello del supervisore che non ha scritto alcun battito (`non ha scritto il primo battito`) e da
quello di un battito di un'altra sessione o di un avvio precedente (`rilevato solo un battito senza
identificativo della nuova sessione o di un avvio precedente`). Un'attesa stdout di Codex con
l'identificativo giusto fa partire il ruolo, e senza `--verify-delivery` l'avvio riesce come prima,
ma con l'`ATTENZIONE` e il riarmo nel log.

Chiudere l'attesa armata male, prima del riarmo, serve perché tiene il lock
`heartbeat/supervisor.lock`, e un'attesa nuova con il lock già tenuto si ferma: nella sessione si
interrompe il comando di attesa in corso (o lo si lascia finire), poi si lancia il riarmo stampato.
Il testo segnala e basta: non cambia la sessione, le deleghe né il perimetro del ruolo. L'aggancio
automatico dell'attesa all'avvio resta a un incremento a parte. La parte dell'host che cambia è
`host/start-role.sh` eseguito dal checkout dell'operatore (`role start`, `role restart`, `role
boot`, `resume`): nessuna copia di root, unità systemd, utente, sudoers, ACL, parametro o chiave
nuova dell'overlay o del file del progetto.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1170), per il progetto pilota con il
supervisore Codex (`[roles.supervisor]` con `kind = "codex"`), con il suo file di parametri
`<parametri>`; `<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **il collaudo di avvio**, come al passo 6 della sezione di #1121, conservando `--sandbox
   workspace-write --ask-for-approval on-request`:

   ```bash
   devloop --project <progetto> role stop supervisor --reason "Collaudo attesa stdout Codex (#1170)"
   rm -f <COORDINATION_DIR>/rest/supervisor.stopped
   sudo bash <checkout>/ops/host/start-role.sh --params <parametri> --verify-delivery supervisor
   devloop --project <progetto> measure close role-stop:supervisor
   ```

2. **l'esito**: il comando esce con 0 e stampa `Sessione avviata: sessione <sessione> aperta,
   attesa viva, consegna riuscita.`, con le verifiche di #1121 (`heartbeat/supervisor.session` con
   `<sessione>` e un identificativo non `-`, `delivery-ok` con `tmux probe=<nome-sonda>`, la sonda
   archiviata, il lock tenuto). Se stampa l'`ATTENZIONE` dell'attesa armata male, entrare nella
   sessione e dare al supervisore il riarmo stampato, entro il limite dell'avvio: il comando deve
   poi uscire con 0 come sopra. Se esce con 1, lasciare aperta la sessione per la diagnosi e
   riportare all'operatore l'esito, il motivo e le righe del pannello.

Nei testi pubblicati si riportano l'esito e il motivo, senza utenti, identificativi, sessioni o
percorsi dell'host (#583).

**Rollback**: dal checkout della versione precedente, `start-role.sh` torna a non distinguere
l'attesa armata male e ad aspettare il limite dell'avvio; nessun file di sistema dell'host cambia.

## Il collaudo del lettore della quota di agy (#1106, #1198)

`ops/host/agy-usage.py` (#1142) legge la quota di agy dalla schermata della sessione
interattiva che sceglie `--command`: `/status` da agy 1.6.6, con il formato a blocchi di
«Models & Quota» (#1224), `/usage` nelle versioni prima. Non manda prompt al modello, e registra
la lettura nello `state_dir` che riceve con `--state-dir`
([reference](../../docs/devloop/reference.md#agy-quota-readings)). I suoi formati della
schermata sono quelli dei campi dell'ADR 0010 e quello osservato su agy 1.6.6: il confronto con
la schermata reale si fa qui, sull'host, prima che l'operatore accenda `[quota] agy_reader`. Il 2026-12-21 una lettura con una
versione più recente di agy ha creato una cache (`media_cas`) nella directory della CLI della
home dell'utente degli agent, che la lista delle voci ammesse non contiene: il controllo prima di
ogni turno ha rifiutato il turno successivo, prima del lancio del modello. Il controllo resta
com'è, senza eccezioni per quella cache: il collaudo tiene lo stato di runtime di agy in una home
temporanea, mai nella home operativa dell'utente degli agent, e registra la lettura in uno
`state_dir` temporaneo, mai nel `quota-state.json` di devloop.

Il lettore gira come root dal checkout dell'operatore; agy la avvia un involucro, in `<tmp>`, come
l'utente degli agent, con `HOME` e directory corrente nella home temporanea `<home-tmp>`, e il
lettore gli passa il suo terminale virtuale. I test di devloop provano lo stesso schema con una
CLI simulata che scrive la cache durante `/status` e `/usage`, sia quando la lettura riesce sia quando
fallisce (`tests/test_ops_agy_usage.py`, `HostTrialTests`). Nessun pin, nessuno script, chiave,
unità, sudoers o ACL nuovi; l'onboarding della sessione interattiva, le impostazioni sigillate, le
credenziali della home operativa e il timer della lettura periodica restano il passo sull'host di
#1106. Nei testi pubblicati si riportano l'esito, il codice di uscita e il motivo, e della
schermata solo la struttura (le etichette, l'ordine, le parole intorno alle percentuali), senza
l'account, utenti o percorsi dell'host (#583).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`), per un progetto con un agent agy (`kind = "agy"` nel
file del progetto o nell'overlay), con il suo file di parametri `<parametri>`; `<progetto>` è
`PROJECT`, o `_default` senza `PROJECT`; `<STATE_DIR>`, `<AGENT_USER>`, `<AGENT_HOME>`,
`<AGENT_PATH>` e `<SERVICE_NAME>` sono i valori dei parametri del progetto. Il collaudo ferma il
servizio, con l'autorizzazione dell'operatore per la fermata:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il collaudo del lettore
   della quota di agy (#1106)"`, che ferma il servizio: nessun turno cambia la home dell'utente
   degli agent durante il confronto del passo 6. Se non esce con codice 0, fermarsi;

2. **lo stato di prima**: lo `state_dir` temporaneo, l'elenco della directory di agy nella home
   operativa, l'impronta del `quota-state.json` di devloop (o `assente`) e il controllo in sola
   lettura dell'host:

   ```bash
   install -d -m 700 <tmp> <tmp>/state
   find <AGENT_HOME>/.gemini -printf '%y %P\n' | sort > <tmp>/home-prima.txt
   { test -f <STATE_DIR>/quota-state.json && sha256sum <STATE_DIR>/quota-state.json || echo assente; } > <tmp>/quota-prima.txt
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps --read-only
   ```

   `check-host.sh` deve dare, nel passo delle CLI dell'utente degli agent, `ok: $AGENT_HOME/.gemini/antigravity-cli
   contiene solo voci della lista`, senza `ERRORE` sulle directory delle CLI. Con una voce
   fuori dalla lista già prima, si segue [una voce
   sconosciuta](#una-voce-sconosciuta-in-una-directory-delle-cli) prima di andare avanti;

3. **la home temporanea e l'involucro di agy**: `sudo -u <AGENT_USER> -- mktemp -d` crea una
   directory nuova dell'utente degli agent, mode 700, e ne stampa il percorso: è `<home-tmp>`,
   che deve essere vuota (`ls -A <home-tmp>` non stampa nulla). Poi l'involucro, di root, con
   cui il lettore avvia agy in quella home:

   ```bash
   printf '%s\n' '#!/bin/sh' 'cd <home-tmp> || exit 1' \
       'exec sudo -n -u <AGENT_USER> -- env HOME=<home-tmp> USER=<AGENT_USER> LOGNAME=<AGENT_USER> PATH=<AGENT_PATH> TERM="$TERM" COLUMNS="$COLUMNS" LINES="$LINES" <AGENT_HOME>/.local/bin/agy "$@"' \
       > <tmp>/agy
   chmod 700 <tmp>/agy
   <tmp>/agy --version
   ```

   `<tmp>/agy --version` deve stampare la versione di agy e uscire con 0;

4. **la schermata reale**, nella home temporanea: `<tmp>/agy`, in un terminale di root, apre la
   sessione interattiva. Se agy chiede l'accesso o un passo di primo avvio (l'onboarding di
   #1106), l'agent dell'host si ferma e lo chiede all'operatore, che lo fa lui in questa sessione:
   l'accesso resta nella home temporanea e se ne va con il ripristino. Prima di scrivere, si
   annota la struttura del campo di input (#1224): quante righe dello schermo cominciano con un
   indicatore del prompt (`>`, `❯` o `›`, dopo al più il bordo di un riquadro), e se l'input è in
   un riquadro o fra due righe orizzontali. Deve essercene una sola: con due righe simili a un
   prompt (come in un tentativo locale) non si sceglie una riga per posizione e non si assume che
   l'altra sia innocua; il passo 5 deve uscire con 1 con `l'input di agy non si riconosce (2
   righe con il prompt)`, e la struttura delle due righe va in un'issue. Con l'input vuoto si
   scrive il comando, `/status` per agy 1.6.6 (la versione del passo 3) o `/usage` per una versione
   prima, Invio, e si confronta la schermata con quella attesa della
   [reference](../../docs/devloop/reference.md#agy-quota-readings). Con `/status`, in «Models &
   Quota»: una riga di titolo `GEMINI MODELS` e una `CLAUDE AND GPT MODELS` e, sotto ciascuna,
   per il limite settimanale (`Weekly Limit Remaining`) e per quello di 5 ore (`Five Hour Limit
   Remaining`) tre righe: l'etichetta, la barra con la percentuale rimasta (`63.50%`), e la
   ricarica (`Refreshes in 2d 1h 4m`) o `Quota available`, solo con il 100%. Con `/usage`: una
   riga di titolo `Gemini` e una `Claude and GPT` (o `Claude & GPT`, `Claude e GPT`) e, sotto
   ciascuna, una riga per il limite settimanale (`Weekly` o `7-day`) e una per quello di 5 ore
   (`5-hour`), ciascuna con la percentuale rimasta (`72% remaining` o `left`) e il tempo alla
   ricarica (`Resets in 3d 4h`), in quest'ordine sulla stessa riga. Si annotano il comando, le
   percentuali e i tempi per il passo 5, e si esce da agy senza mandare altro testo. Esito: la
   schermata uguale a quella attesa, o diversa, e allora il passo 5 deve uscire con 1 e la
   differenza va in un'issue con la sola struttura;

5. **la lettura**, nello `state_dir` temporaneo:

   ```bash
   cd <tmp>
   python3 -I <checkout>/ops/host/agy-usage.py --state-dir <tmp>/state --command /status --agy <tmp>/agy
   echo "exit $?"
   python3 -I -m json.tool <tmp>/state/quota-state.json
   ```

   `--command` è il comando del passo 4: `/status` per agy 1.6.6, `--command /usage` per una
   versione prima. Gli esiti, con il codice di uscita dello script:

   - **esce con 0**: ha registrato i due gruppi, e stampa `agy-gemini: lettura delle <ora>
     registrata` e `agy-claude-gpt: lettura delle <ora> registrata`. `json.tool` deve mostrare
     in `groups` solo `agy-gemini` e `agy-claude-gpt`, ciascuno con `read_at` e le finestre
     `seven_day` e `five_hour`, ognuna con i soli `used_percent`, 100 meno la percentuale
     rimasta del passo 4, e `resets_at`, `read_at` più il tempo alla ricarica (UTC); una
     finestra con `Quota available` ha `used_percent` 0 e nessun `resets_at`. Una
     percentuale o una ricarica che non coincide è una schermata letta male: non si accende
     `agy_reader`, e si apre un'issue con la sola struttura;
   - **esce con 1**: non ha registrato nessuna lettura. Stampa su stderr `agy-usage: <categoria>
     alle <ora>: <motivo>: nessuna lettura registrata; esito registrato nello stato`, senza il
     testo dello schermo, e `json.tool` deve mostrare nessun gruppo in `groups` e, in `failures`,
     solo `agy-gemini` e `agy-claude-gpt`, ciascuno con `at` (l'ora del tentativo), `reason` (la
     categoria: `absent`, `format`, `input` o `state_dir`), `message` (il motivo) e `attempts`
     (#1239). Con `esito non registrato: lo state_dir non si scrive (…)` lo `state_dir`
     temporaneo non si scrive, e `json.tool` non trova il file: si controlla `<tmp>/state`. Con
     `non è un limite riconosciuto`, `non è la percentuale rimasta …`, `non è la ricarica …`,
     `è incompleto`, `ha un valore che non si legge`, `manca il gruppo …` o `manca il limite …`,
     la schermata reale non è quella attesa: un'issue con la sola struttura del passo 4. Con
     `l'input di agy non si riconosce (2 righe con il prompt)` e due righe simili a un prompt
     al passo 4, il campo di input è ambiguo: un'issue con la sola struttura delle due righe, senza
     ripetere. Con `l'input di agy non si riconosce`, `non ha limiti riconosciuti`, `non è vuoto` o
     `non mostra solo /status` (`/usage`) negli altri casi, agy
     mostrava un'altra schermata (un accesso, un primo avvio, un input diverso): si torna al
     passo 4. Con `la CLI di agy non si trova`, `tempo massimo superato` o `agy è uscita prima
     della lettura`, si controlla l'involucro (`<tmp>/agy --version`) e si ripete una volta,
     poi lo si dice all'operatore;
   - **esce con 2**: un argomento sbagliato (`--state-dir` che non è una directory, un
     `--timeout` o un `--settle` non sopra 0, `--command` assente o diverso da `/status` e
     `/usage`): si corregge il comando;

6. **la home operativa dopo la lettura**, qualunque sia l'esito del passo 5:

   ```bash
   find <AGENT_HOME>/.gemini -printf '%y %P\n' | sort | diff <tmp>/home-prima.txt -
   { test -f <STATE_DIR>/quota-state.json && sha256sum <STATE_DIR>/quota-state.json || echo assente; } | diff <tmp>/quota-prima.txt -
   ls -A <home-tmp>/.gemini/antigravity-cli
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps --read-only
   ```

   I due `diff` devono uscire con 0, senza righe: la home operativa e il `quota-state.json` di
   devloop non sono cambiati. `check-host.sh` deve dare la stessa riga `ok` del passo 2: il turno
   successivo è ammesso. `ls -A` mostra ciò che agy ha scritto nella home temporanea (per esempio
   `media_cas`): se ne annotano i soli nomi, per #1106. Una riga nuova nel primo `diff` vuol dire
   che agy non tiene il suo stato nella `HOME` che riceve: ci si ferma, la voce si tratta come
   [una voce sconosciuta](#una-voce-sconosciuta-in-una-directory-delle-cli), e lo si dice
   all'operatore; non si accende `agy_reader`;

7. **il ripristino e la fine della manutenzione**:

   ```bash
   sudo -u <AGENT_USER> -- rm -rf <home-tmp>
   rm -rf <tmp>
   devloop --project <progetto> maintenance end
   ```

   La home temporanea, con l'accesso del passo 4 e la cache di agy, e lo `state_dir` temporaneo
   non ci sono più (`ls -d <home-tmp> <tmp>` non li trova), e il loop è partito
   (`systemctl is-active <SERVICE_NAME>` stampa `active`, le ultime righe di `run.log` non hanno
   un rifiuto dell'avvio);

8. **l'accensione di `agy_reader`, dell'operatore**, per ultima: solo l'operatore la decide e la
   fa, e solo dopo un passo 5 uscito con 0 con i valori del passo 4, un passo 6 senza
   differenze e la lettura periodica di #1106 in funzione nello `state_dir` del progetto. Con
   la chiave accesa senza letture, i turni di agy aspettano una lettura del loro gruppo e, dopo
   `max_age_hours`, devloop dà `quota_stale`. L'agent dell'host non la accende. In una
   manutenzione, come ai passi 1 e 7, l'operatore scrive nell'overlay (`<STATE_DIR>/config.local.toml`)
   o nel file del progetto `[quota]` con `agy_reader = true`. Esito: il loop riparte con la
   chiave, e dopo il primo turno di agy nessun `quota_stale` del suo gruppo entro
   `max_age_hours`.

**Rollback**: il collaudo non cambia nessun file dell'host; un collaudo interrotto lascia
`<home-tmp>` e `<tmp>`, che si tolgono come al passo 7. L'accensione si annulla togliendo
`agy_reader` dalla tabella `[quota]`, in una manutenzione: devloop torna a non usare le letture
di agy.

## Il candidato collaudato prima della riammissione (#1211)

Con #1211 il runbook del supervisore ha la sezione *Before a readmission with a tested candidate
(#1211)*: prima di riammettere un lavoro dopo il collaudo di un candidato locale, il supervisore
verifica che decisione, commit o albero esatto e perimetro di adattamento siano nel contesto
fidato che il dispatcher ammette al primo turno; con un candidato superato o che richiede
modifiche fuori perimetro la decisione si aggiorna e il collaudo si ripete prima della
riammissione; dopo il primo turno confronta il candidato pubblicato. La regola è solo del
runbook: il codice di devloop, le identità, i permessi, i percorsi protetti, la review e la CI non
cambiano.

La sessione rilegge la copia stabile del runbook, `SUPERVISOR_OPS_DIR/roles/supervisor.md` ([Le
istruzioni persistenti dei ruoli (#949)](#le-istruzioni-persistenti-dei-ruoli-949)), che il pin
non aggiorna: serve `setup-supervisor.sh` dal checkout nuovo, che la riscrive. Nessuna chiave
nuova dell'overlay né del file del progetto, nessun parametro, sudoers, ACL, unità o copia di root
nuovi. Senza il passo la copia resta quella di prima, e la sessione non conosce la regola.
devloop mergia la PR di #1211 come le altre, ma non fa il pin automatico di quel commit
né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1211), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il candidato collaudato
   prima della riammissione (#1211)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **il supervisore**, prima con `--dry-run`: l'azione nuova è la riscrittura di
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`; le righe `systemctl enable --now` del watchdog e
   della sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica della copia installata**: uguale a quella del checkout, con la sezione nuova una
   volta, e nessun `ERRORE` di `check-host.sh`:

   ```bash
   cmp <checkout>/docs/devloop/roles/supervisor.md <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   grep -c '^## Before a readmission with a tested candidate (#1211)$' <SUPERVISOR_OPS_DIR>/roles/supervisor.md
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

   `cmp` deve uscire con 0 e il `grep -c` dare `1`;

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`).

Nessuna prova nella sessione del supervisore: una riammissione con un candidato collaudato non si
provoca a comando. La sessione legge la regola nuova quando rilegge la copia stabile (dopo una
compattazione, o al suo prossimo avvio); la prima occorrenza reale fa da verifica, e il
supervisore la annota nel diario. L'agent dell'host non riavvia la sessione del ruolo e non scrive
nella sessione.

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette la copia di prima, e il pin della versione di prima.

## Il monitor del supervisore durante le domande interattive (#1217)

Il 30 dicembre, dopo una sveglia consegnata, la sessione del supervisore Claude si è fermata su una
domanda interattiva nata dal rifiuto di un'azione da parte della revisione automatica dei permessi:
nessuna sveglia aspettava, il dispatcher ammetteva intanto un'issue, e il watchdog l'ha segnalato
solo dopo 900 secondi. Con #1217 ([ops/README.md](../README.md#10-coordinatore-facoltativo), «Il
monitor durante una domanda interattiva»):

- **la sentinella resta il monitor degli eventi** fuori dal riposo: finché la sveglia consegnata
  (`heartbeat/supervisor.delivered`) o la consegna fallita (`heartbeat/supervisor.delivery-failed`)
  non è presa in carico, conta gli eventi scritti dopo e i messaggi della casella in
  `rest/supervisor.pending`, senza consumarli: il supervisore li riceve tutti quando rilancia la
  sveglia. Non scrive nella sessione, non conferma domande e non ritenta azioni. «Dopo» è per
  numero dell'evento: `host/role-wait.sh` scrive nella sveglia consegnata il suo cursore del
  flusso (`"<ora> cursore=<id>:<numero> avvio=<avvio>"`), e la sentinella conta gli eventi dopo
  l'ultimo che la sveglia ha letto, anche nello stesso secondo della consegna; una consegna scritta
  senza il cursore (dalla copia di prima) si confronta con l'ora, compreso il suo secondo;
- **il watchdog** aggiunge al perché della sveglia senza risposta, o della consegna fallita, ciò che
  la sentinella ha rilevato, o la sentinella non attiva, con la chiave di prima: un avviso solo per
  consegna; **`check-host.sh`** legge il pannello della sessione come l'utente del ruolo, senza
  tasti, e segnala l'attesa interattiva. La domanda dei permessi di Claude Code («Do you want to
  proceed?») conta ora fra le domande interattive anche per la consegna in tmux, che non vi manda
  tasti.

Le parti dell'host che cambiano sono le copie di root di `ops/` (`SUPERVISOR_OPS_DIR` con `lib.sh`,
`host/role-wait.sh` e la copia del runbook `roles/supervisor.md`, `WATCHDOG_OPS_DIR` con `lib.sh`,
`host/role-sentinel.sh` e `host/role-watchdog.sh`), che il pin non aggiorna, la sentinella in
esecuzione, che gira la copia di prima finché non la si riavvia, e una **ACL nuova**: `--x` della
sentinella (`SENTINEL_USER`) su `COORDINATION_DIR/heartbeat/`, per leggere per nome la sveglia
consegnata (664). `setup-supervisor.sh` dal checkout nuovo fa tutto, tranne il riavvio della
sentinella. Nessuna unità systemd, utente, sudoers, parametro o chiave nuova dell'overlay o del
file del progetto. Senza il passo tutto resta come prima, e `check-host.sh` avvisa delle copie
diverse dal checkout e dà `ERRORE` sull'ACL che manca; con la sentinella nuova e senza l'ACL, la
sentinella lo dice una volta nel suo journal (`non attraverso …`) e non registra nulla. devloop
mergia la PR di #1217 come le altre, ma non fa il pin automatico di quel commit né dei successivi
finché l'operatore non fa il pin a mano ([Ogni cambio con un passo
sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 3.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1217), **per ogni progetto dell'host**
con il supervisore, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag
successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Il monitor del
   supervisore durante le domande interattive (#1217)"`, che ferma il servizio. Se non esce con
   codice 0, fermarsi;

2. **il supervisore**, prima con `--dry-run`: le azioni nuove sono la riscrittura di
   `SUPERVISOR_OPS_DIR/lib.sh`, `SUPERVISOR_OPS_DIR/host/role-wait.sh`,
   `SUPERVISOR_OPS_DIR/roles/supervisor.md`, `WATCHDOG_OPS_DIR/lib.sh`, `WATCHDOG_OPS_DIR/host/role-sentinel.sh` e
   `WATCHDOG_OPS_DIR/host/role-watchdog.sh`, e la riga `setfacl -m u:<SENTINEL_USER>:--x` su
   `COORDINATION_DIR/heartbeat`; le righe `systemctl enable --now` del watchdog e della sentinella
   ci sono a ogni esecuzione. Un'altra azione che il passo non spiega vuol dire che l'host non
   corrisponde ai parametri: ci si ferma e si chiede all'operatore. Poi la sentinella riavviata
   sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

3. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

4. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, nel passo della
   *Sentinella dei ruoli* la riga `ok: ACL user:<SENTINEL_USER>:--x` su `heartbeat`, e nei passi
   del supervisore, del *Watchdog dei ruoli* e della sentinella nessun avviso sulle copie diverse
   dal checkout; la sentinella attiva, e nel suo journal, dopo il riavvio, nessuna riga `errore:`
   né `non attraverso`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   systemctl is-active devloop-role-sentinel@<progetto>.service
   journalctl -u devloop-role-sentinel@<progetto> -n 5 --no-pager
   ```

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`). La
   sessione del supervisore riceve `manutenzione: finita` e rilancia la sveglia;

6. **la verifica reale**, in sola lettura, senza scrivere nella sessione né provocare domande: la
   prima volta che un evento arriva mentre la sveglia consegnata non è ancora ripresa (anche in un
   turno ordinario, che dura qualche minuto), il journal della sentinella ha la riga `presa in
   carico: il supervisor non ha ancora ripreso la sveglia consegnata …`, e il registro sparisce
   quando il supervisore rilancia la sveglia, che stampa gli eventi conservati:

   ```bash
   journalctl -u devloop-role-sentinel@<progetto> --since today --no-pager | grep 'presa in carico'
   sudo cat <COORDINATION_DIR>/rest/supervisor.pending
   ```

   Il registro c'è solo fra una consegna e il riarmo: se manca, la verifica si ripete al turno
   successivo con un evento. Se una sessione si ferma davvero su una domanda interattiva, il
   watchdog e `check-host.sh` lo dicono con ciò che la sentinella ha rilevato; la domanda la
   decide l'operatore, e l'agent dell'host non la conferma né la annulla. Nei testi pubblicati si
   riportano gli esiti, senza percorsi, utenti o sessioni dell'host (#583).

**Rollback**: `setup-supervisor.sh --params <parametri>` dal checkout della versione di prima, che
rimette le copie di prima, poi la sentinella riavviata e il pin della versione di prima. L'ACL su
`heartbeat/` resta, senza effetto (la sentinella di prima non la usa), e il registro
`rest/supervisor.pending` rimasto, che nessuno legge più, si toglie con `sudo rm -f
<COORDINATION_DIR>/rest/supervisor.pending`.

## L'OOM globale dell'host e la ripresa della sentinella (#1233)

Il 30 dicembre alle 15:54 UTC il kernel ha terminato tre processi per esaurimento globale della
memoria, fra cui una review, e la sentinella dei ruoli a riposo, oltre il `WatchdogSec=` della sua
unità, è stata riavviata da systemd. Con #1233:

- **l'helper dei turni** (`host/turn-unit.sh`, installato in `TURN_HELPER`), dopo un
  `Result=oom-kill`, scrive `oom_limit=host` quando la riga `oom-kill:` del log del kernel il cui
  `task_memcg` è l'unità non ha `oom_memcg` ma `global_oom`, con `constraint=CONSTRAINT_NONE`: è
  finita la memoria dell'host intero, non un limite del turno né quello comune ai turni. Un OOM
  globale di altri processi soltanto, o di una parte della memoria (un cpuset, una policy), resta
  `unknown`: la sola coincidenza dei tempi non attribuisce nulla. Il dispatcher lo scrive
  nell'escalation e nell'avviso dei test; con l'helper di prima resta `unknown`, come prima
  ([Un host con l'helper di prima (#1174)](#un-host-con-lhelper-di-prima-1174));
- **la sentinella** (`host/role-sentinel.sh`, nella copia `WATCHDOG_OPS_DIR`) scrive il cursore
  nuovo del flusso in `stream.cursor.next` del suo `STATE_DIRECTORY` e lo conferma in
  `stream.cursor` solo alla fine del giro: una sentinella fermata a metà giro rilegge al riavvio
  gli eventi di quel giro e sveglia il supervisore a riposo, invece di perderne il risveglio. Il
  cursore del supervisore non cambia: gli eventi restano consegnabili dalla sua sveglia.

Le parti dell'host che cambiano sono `TURN_HELPER`, la copia `WATCHDOG_OPS_DIR/host/role-sentinel.sh`
e la sentinella in esecuzione, che gira la copia di prima finché non la si riavvia. Nessuna unità
systemd, utente, sudoers, ACL, parametro o chiave nuova dell'overlay o del file del progetto; il
`stream.cursor` di prima resta valido. Senza il passo tutto resta come prima, e `check-host.sh`
avvisa dell'helper e della copia diversi dal checkout. devloop mergia la PR di #1233 come le altre,
ma non fa il pin automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 4.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e `git -C
<checkout> checkout --detach origin/main`, con il merge di #1233), **per ogni progetto dell'host**
con l'utente degli agent o con il supervisore, con il suo file di parametri `<parametri>` (uno con
`SOURCE_REF` al tag successivo, con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666));
`<progetto>` è `PROJECT`, o `_default` senza `PROJECT`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "L'OOM globale dell'host e
   la ripresa della sentinella (#1233)"`, che ferma il servizio. Se non esce con codice 0,
   fermarsi;

2. **l'helper**, per un progetto con l'utente degli agent, prima con `--dry-run`: l'unica azione
   nuova attesa è la scrittura di `TURN_HELPER`. Un'altra azione che il passo non spiega vuol dire
   che l'host non corrisponde ai parametri: ci si ferma e si chiede all'operatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-agent-user.sh --params <parametri>
   ```

3. **la sentinella**, per un progetto con il supervisore, prima con `--dry-run`: l'azione nuova è
   la riscrittura di `WATCHDOG_OPS_DIR/host/role-sentinel.sh`; le righe `systemctl enable --now`
   del watchdog e della sentinella ci sono a ogni esecuzione. Un'altra azione che il passo non
   spiega vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede
   all'operatore. Poi la sentinella riavviata sulla copia nuova:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo systemctl restart devloop-role-sentinel@<progetto>.service
   ```

4. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico;

5. **la verifica dell'installazione**: nessun `ERRORE` di `check-host.sh`, nessun avviso
   sull'helper o sulle copie diversi dal checkout, nel passo *Turni in unità systemd temporanee*
   la riga `ok: l'helper attribuisce l'OOM della prova al limite del turno`; la sentinella attiva,
   e nel suo journal, dopo il riavvio, nessuna riga `errore:`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   systemctl is-active devloop-role-sentinel@<progetto>.service
   journalctl -u devloop-role-sentinel@<progetto> -n 5 --no-pager
   ```

6. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`). La
   sessione del supervisore riceve `manutenzione: finita` e rilancia la sveglia.

Un OOM globale vero non si provoca per verificare il passo: la prova dell'helper resta quella del
limite del turno, e l'esito `host` si vede solo alla prossima escalation o al prossimo avviso dei
test di un turno fermato per memoria. Nei testi pubblicati si riportano gli esiti, senza percorsi,
utenti o sessioni dell'host (#583).

**Rollback**: `setup-agent-user.sh` e `setup-supervisor.sh --params <parametri>` dal checkout della
versione di prima, che rimettono l'helper e la copia di prima, poi la sentinella riavviata e il
pin della versione di prima. Uno `stream.cursor.next` rimasto nello `STATE_DIRECTORY` della
sentinella non lo legge la copia di prima, e non ha effetto.

## Qualificare un candidato dell'attesa sul limite dell'API (#1259)

Procedura a richiesta, in sola lettura, per qualificare un commit candidato prima di farne il tag
che porta a un progetto con la sorgente a un tag (`SOURCE_REF`) l'attesa sul limite dell'API di
GitHub: l'attesa condivisa dai processi di un progetto (PR #1164), i checkpoint delle letture
paginate (PR #1222) e il riuso delle letture di un tick (PR #1229), dopo i dispatcher della stessa
installazione usciti con codice 4 per la quota dell'API esaurita, condivisa dai progetti serviti
(#1158). Il riferimento comune minimo è `37c9d438e5d9`, il primo commit di `main` che contiene
le tre PR; un candidato successivo si qualifica con gli stessi passi. Come procedura a richiesta,
se questo titolo compare nell'elenco stampato prima del passo 1 della procedura del tag, al suo
passo 3 si salta.

La procedura non ferma servizi, non apre la manutenzione, non cambia parametri, overlay, limiti o
policy, non crea tag e non fa pin, e non tocca lo `state_dir` di nessun progetto: ogni progetto
resta sul proprio. La scelta e la creazione del tag, i passi sull'host, la manutenzione e il pin
restano all'operatore e all'agent dell'host, con [Un progetto con la sorgente a un tag nuovo
(#666)](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666): i passi sull'host di ogni progetto sono
quelli, con le sezioni che si ricavano dall'elenco stampato prima del suo passo 1. Se il collaudo
trova un difetto nuovo, un test che fallisce e non uno già segnato come atteso in fallimento, il
candidato non si qualifica: il difetto si descrive in un'issue di seguito, e sull'host non si
cambia nulla.

Si usano i soli nomi dei parametri: `<checkout>` è il checkout dell'operatore di
`brushtyler/devloop`, aggiornato con `git -C <checkout> fetch origin --tags`; `<candidato>` il
commit candidato, uno SHA completo; `<checkout del candidato>` un worktree di `<checkout>` fermo su
`<candidato>`; `<parametri>` il file di parametri di un progetto da portare al tag;
`<DEVLOOP_COMMAND>` e `<SYSTEMD_DIR>` i valori di `DEVLOOP_COMMAND` e `SYSTEMD_DIR` che gli script
ricavano da `<parametri>` (`ops/params.env.example`). Nei
testi pubblicati si riportano gli esiti, i codici di uscita e i numeri delle versioni, senza
percorsi, utenti o progetti dell'host (#583).

### Comandi

1. **il worktree del candidato**, creato la prima volta e poi riusato; `status` non stampa nulla:

   ```bash
   git -C <checkout> worktree add --detach <checkout del candidato> '<candidato>'   # la prima volta
   git -C <checkout del candidato> checkout --detach '<candidato>'                  # le volte successive
   git -C <checkout del candidato> status --porcelain
   ```

2. **le PR richieste**: ognuno dei comandi esce con codice 0. I primi tre confermano i merge di PR
   #1164, #1222 e #1229 nel candidato, il quarto che il candidato ha il collaudo di #1259. Un
   codice diverso da 0 vuol dire che il candidato non si qualifica: ci si ferma e lo si dice
   all'operatore:

   ```bash
   git -C <checkout> merge-base --is-ancestor e13af519cff39d81004c56bf78f29f09c457985f '<candidato>'
   git -C <checkout> merge-base --is-ancestor 1221e9011300f72dd983b6a39da2c9eec1138b50 '<candidato>'
   git -C <checkout> merge-base --is-ancestor f5aa1934a2b866ddd7c11423a0b7541a19d9062a '<candidato>'
   git -C <checkout> cat-file -e '<candidato>:tests/test_devloop_api_limit_rollout.py'
   ```

3. **i test del collaudo**, dal worktree del candidato, un modulo alla volta, senza rete e senza
   root: ognuno esce con codice 0 e la sua ultima riga comincia con `OK` (`OK` per
   `test_devloop_api_limit_rollout.py`, con le correzioni dei casi (a) e (b) qui sotto, #1262 e
   #1263, e `OK (expected failures=1)` o `OK (expected failures=2)` in un candidato senza una
   delle due correzioni o senza entrambe;
   `OK (expected failures=1)` per `test_devloop_api_limit_projects.py`, il cui
   `ExpectedTests` segna la chiamata che il secondo progetto manda ancora durante l'attesa del
   primo, #1246):

   ```bash
   cd <checkout del candidato>
   python3 -m unittest discover -s tests -p 'test_devloop_api_limit_rollout.py'
   python3 -m unittest discover -s tests -p 'test_devloop_api_limit_projects.py'
   python3 -m unittest discover -s tests -p 'test_devloop_api_limit.py'
   python3 -m unittest discover -s tests -p 'test_devloop_api_pages.py'
   python3 -m unittest discover -s tests -p 'test_devloop_tick_reads.py'
   ```

   Il primo modulo è il collaudo del loop: due progetti della stessa installazione, ciascuno con il
   suo `state_dir`; tre tick fermati dal limite (403 con la quota a zero), poi un tick riuscito,
   che riprende la lettura dal suo checkpoint, ritrova il turno rimasto aperto e confronta gli
   eventi con il cursore; ogni commento, label, record ed evento una volta sola; l'arresto del
   servizio durante l'attesa, con il riavvio che aspetta il resto; un errore definitivo, non di
   quota, che ferma il loop con codice 4 senza attese. I suoi `BrokenTests` verificano che quei
   controlli falliscono se si toglie la conservazione dei checkpoint o dei cursori, o se l'errore
   definitivo diventa un'attesa. Due casi simulati dello stesso modulo hanno segnato un difetto
   ciascuno, con un test atteso in fallimento che non squalificava il candidato e che si è
   corretto in un'issue di seguito, togliendo il suo decoratore: (a) un turno
   dell'implementer concluso, con gli esiti pronti, che riceve il limite mentre li pubblica: dopo
   l'attesa nessun nuovo turno e nulla due volte (`PublicationTests`); prima di #1262 gli esiti
   non si pubblicavano, né la PR né la chiusura del record del turno, e l'issue andava
   all'operatore come implementazione interrotta, mentre con #1262 la ripresa li pubblica una
   volta, anche dopo un riavvio, e `ExpectedPublicationTests` passa senza decoratore; (b) lo
   stesso episodio di tre tick fermati e del tick riuscito: una riga lo apre e una lo chiude per
   l'identità, nessuna per le chiamate non mandate durante l'attesa, e ogni tick rifiutato di
   nuovo alla fine dell'attesa scrive una riga di diagnostica, non un avviso (`NoticeTests`),
   quindi un solo avviso del limite per l'episodio e l'identità (`ExpectedNoticeTests`, corretto
   da #1263). Gli altri moduli sono quelli delle tre PR e di #1247.

4. **la versione condivisa** del comando `devloop` e delle unità della manutenzione ([Le versioni
   dei file condivisi dell'host (#916)](#le-versioni-dei-file-condivisi-dellhost-916)): i primi tre
   comandi la stampano per il candidato, gli altri tre per i file installati:

   ```bash
   git -C <checkout> show '<candidato>:ops/host/devloop-command' | grep -m 1 '^# devloop-shared-version: '
   git -C <checkout> show '<candidato>:ops/host/devloop-maintenance@.service' | grep -m 1 '^# devloop-shared-version: '
   git -C <checkout> show '<candidato>:ops/host/devloop-maintenance@.timer' | grep -m 1 '^# devloop-shared-version: '
   grep -m 1 '^# devloop-shared-version: ' <DEVLOOP_COMMAND>
   grep -m 1 '^# devloop-shared-version: ' <SYSTEMD_DIR>/devloop-maintenance@.service
   grep -m 1 '^# devloop-shared-version: ' <SYSTEMD_DIR>/devloop-maintenance@.timer
   ```

   Con la versione del candidato uguale o più recente, il setup del tag riscrive il file se è
   diverso, e tutti i progetti dell'host usano quello; con una installata più recente lo lascia
   com'è con una riga `ATTENZIONE`, e il progetto usa il comando più nuovo (#916). Un file
   installato senza la riga, o un candidato senza, vuol dire che l'host o il candidato sono di
   prima di #916: ci si ferma e si chiede all'operatore;

5. **il dry-run del setup** del progetto, dal worktree del candidato, come root: con `--dry-run`
   gli script stampano le azioni senza farle. `setup-supervisor.sh` solo per un progetto con il
   supervisore:

   ```bash
   sudo bash <checkout del candidato>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout del candidato>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   ```

   Ognuno esce con codice 0, senza nessun `ERRORE`; le sole righe `ATTENZIONE` sui file condivisi
   sono quelle che il passo 4 spiega. Le azioni sono quelle che il passo 3 della procedura del tag
   farà con le sezioni del suo elenco; un percorso, un utente o un servizio che non è di
   `<parametri>` vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede
   all'operatore.

Con tutti i passi riusciti il candidato è qualificato: l'operatore può farne il tag ([Releases of
devloop](../../docs/devloop/guide.md#releases-of-devloop)) e portarlo a ogni progetto con la
procedura del tag. Il worktree del candidato, se non serve più, si toglie con `git -C <checkout>
worktree remove <checkout del candidato>`.

## Lo spazio su disco delle preparazioni (#1255)

Il 1 gennaio 2027 il filesystem dei worktree di un host è arrivato al 100%: due worktree di issue
bloccate da un prerequisito tenevano ciascuno circa 1,3 GiB di `node_modules` che il `[prepare]
cmd` reinstalla dal lockfile, mentre altre preparazioni cercavano spazio. Con #1255, spente per
default
([docs/devloop/reference.md](../../docs/devloop/reference.md#disk-space-of-the-preparations)):

- **`[disk]`**, una tabella dell'overlay, con `guard = true` e i due valori obbligatori
  `min_free_mib` e `reserve_mib`: prima di ogni `[prepare] cmd` il dispatcher prenota
  `reserve_mib` MiB sul filesystem del worktree, solo se restano liberi `min_free_mib` MiB oltre
  alle prenotazioni delle altre preparazioni (in `<STATE_DIR>/disk-reservations-<owner>.json`,
  sotto il `flock` di `disk-reservations.lock`). Con `registry_dir`, facoltativa, le prenotazioni
  stanno invece in una directory condivisa dai progetti i cui worktree sono sullo stesso
  filesystem, e ciascuno conta anche quelle degli altri. Senza spazio la preparazione aspetta nella
  stessa azione, senza esito, senza tentativi spesi, senza chiudere issue o PR: nel log `prepare
  issue-<n> waits for disk space`;
- **`[prepare] regenerable`**, un fatto del file del progetto: le sole directory di `[prepare]
  outputs` che il comando ricostruisce dai soli `inputs`, come `node_modules/`. Quando lo spazio
  manca, il dispatcher scrive prima il piano (`disk space: plan to recover`), poi toglie quelle
  directory dai worktree `issue-<n>` di issue aperte bloccate da un prerequisito, senza azioni in
  corso né turni aperti nel ledger, ricontrollati sotto l'esclusione dell'ammissione, e solo se git
  non vi traccia file e ignora tutto il loro contenuto. Il turno successivo le reinstalla dal
  lockfile. Tutto ciò che non è dichiarato resta, comprese le cache (`DEVLOOP_PREPARE_CACHE`).

Senza le chiavi il codice si comporta come prima: nessun sudoers, unità, utente o parametro nuovo;
un gruppo e una directory nuovi solo per il registro condiviso fra più progetti (`registry_dir`).
Il codice fissato di prima rifiuta le due chiavi: si scrivono **dopo** il pin e si tolgono prima
del pin di una copia di prima. devloop mergia la PR di #1255 come le altre, ma non fa il pin
automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano ([Ogni cambio
con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)): qui è il passo 2.

### Comandi

Come root, **per ogni progetto dell'host** (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)); `<progetto>` è `PROJECT`, o
`_default` senza `PROJECT`, e `<STATE_DIR>` il suo `state_dir`:

1. **la manutenzione**: `devloop --project <progetto> maintenance start "Lo spazio su disco delle
   preparazioni (#1255)"`, che ferma il servizio. Se non esce con codice 0, fermarsi;

2. **il pin a mano**, con la manutenzione aperta: `devloop --project <progetto> pin origin/main`.
   Il pin a mano fa riprendere il pin automatico. Un progetto senza un'indicazione dell'operatore
   per le chiavi salta al passo 5;

3. **le chiavi, solo se l'operatore le ha indicate** per questo progetto, con i valori che ha
   indicato, ciascuna con una copia di sicurezza in `<lavoro>`: nel file del progetto
   (`<STATE_DIR>/project.toml`) le directory rigenerabili, fra quelle già in `[prepare] outputs`;
   nell'overlay (`<STATE_DIR>/config.local.toml`) la protezione. Per esempio, per un progetto
   npm:

   ```toml
   # <STATE_DIR>/project.toml, nella tabella [prepare] che c'è già
   regenerable = ["node_modules/"]
   ```

   ```toml
   # <STATE_DIR>/config.local.toml
   [disk]
   guard = true
   min_free_mib = 2048
   reserve_mib = 1536
   ```

   `reserve_mib` è lo spazio di un'installazione del progetto (la dimensione di un
   `node_modules/` appena installato, arrotondata per eccesso), `min_free_mib` quello che deve
   restare libero all'host per tutto il resto.

   **Più progetti con la protezione e i worktree sullo stesso filesystem** (`df` sui loro
   `<STATE_DIR>/worktrees` dà lo stesso filesystem): senza un registro condiviso ciascuno conta
   solo le proprie prenotazioni. Una volta sola per l'host, prima del passo 3 del primo di quei
   progetti, un gruppo con i soli utenti di sistema dei loro dispatcher (`DEVLOOP_USER`, mai gli
   utenti degli agent) e la directory del registro, di root, scrivibile solo dal gruppo, con il
   bit sticky perché nessuno tolga i file degli altri:

   ```bash
   groupadd --system devloop-disk
   usermod -aG devloop-disk <DEVLOOP_USER>   # per ciascuno di quei progetti
   install -d -o root -g devloop-disk -m 3770 /var/lib/devloop-disk
   ```

   e in ciascun overlay la stessa directory, nella tabella `[disk]` qui sopra:
   `registry_dir = "/var/lib/devloop-disk"`. Il gruppo vale dal riavvio del servizio, al passo 5;

4. **la verifica della configurazione**: `devloop --project <progetto> status`, che legge
   l'overlay e il file del progetto, esce con codice 0; con una chiave sbagliata dice quale;

5. **la fine della manutenzione**: `devloop --project <progetto> maintenance end`, con la verifica
   del loop partito (`systemctl is-active <SERVICE_NAME>`, le ultime righe di `run.log`; con una
   chiave sbagliata devloop non parte, e `run.log` dice perché).

Dopo, alla prossima preparazione con poco spazio, `run.log` ha le righe `disk space: plan to
recover`, poi `disk space: removed issue-<n> node_modules/`, o `prepare issue-<n> waits for disk
space`; il turno successivo di quell'issue ha di nuovo la riga `prepare issue-<n>: running
[prepare] cmd`. Nei testi pubblicati si riportano gli esiti, senza percorsi dell'host (#583).

**Rollback**: prima le chiavi, tolte o rimesse dalle copie di sicurezza (una copia di prima non
conosce `[disk]` né `[prepare] regenerable` e devloop non partirebbe), poi il pin della versione di
prima. Un `disk-reservations-<owner>.json` rimasto nello `state_dir` o nel registro non lo legge
la copia di prima, e non ha effetto; il gruppo e la directory del registro, se creati, si tolgono
quando nessun overlay ha più `registry_dir` (`rm -r /var/lib/devloop-disk`, `groupdel
devloop-disk`).

## Il risveglio nativo del supervisore Codex di FAD da v0.8.0 (#1254)

Il progetto **FAD** ha `SOURCE_REF=v0.8.0` e il pin `85e03c1d2406`, cioè `v0.8.0`, che precede il
merge `afeab6525fb11a5aece91c74b1df1b2d8040bec8` della PR #1102 (#1101), presente dal tag `v0.9.0`.
La sua copia di `SUPERVISOR_OPS_DIR/host/role-wait.sh` non ha `--deliver tmux`: quando il turno del
supervisore Codex finisce, i messaggi arrivati nella casella dopo aspettano la sveglia successiva,
e il watchdog considera ancora valido il battito precedente fino alla sua scadenza. Il dispatcher
resta attivo, e le richieste proseguono attraverso la casella. La correzione è quella di #1101, e
la procedura è quella a richiesta di [Distribuzione del risveglio dei supervisori Codex ai progetti
su v0.8.0 (#1114)](#distribuzione-del-risveglio-dei-supervisori-codex-ai-progetti-su-v080-1114),
applicata al **solo FAD**, con le verifiche, la prova e il ripristino qui sotto.

Questa sezione prepara l'adozione e non cambia nulla sull'host: nessun codice, unità, utente,
sudoers, ACL, parametro o chiave nuova dell'overlay. La scelta del tag qualificato, la manutenzione,
il pin e l'applicazione seguono a parte, con le loro autorizzazioni. Restano com'erano l'identità
del supervisore (il suo utente e la sua app), i suoi permessi, i criteri di ammissione e la
gestione attuale delle sessioni degli altri progetti e ruoli: nessun altro progetto è toccato, e le
sue sessioni non si fermano. Nei testi pubblicati si usano i soli nomi dei parametri (`<parametri>`
di FAD, `<checkout>`, `<checkout del tag>`, `<tag nuovo>`, `<COORDINATION_DIR>`,
`SUPERVISOR_OPS_DIR`, `WATCHDOG_OPS_DIR`, `DEVLOOP_COMMAND`, `<SERVICE_NAME>`, `<sessione>`), mai i
valori dell'host (#583); `<progetto>` è il `PROJECT` di FAD.

### 1. Verifica in sola lettura

Come root, senza manutenzione e senza fermare nulla, dal checkout dell'operatore aggiornato (`git
-C <checkout> fetch origin --tags`):

```bash
grep -x 'SOURCE_REF=v0.8.0' <parametri>
devloop --project <progetto> status
git -C <checkout> rev-parse --short=12 'v0.8.0^{commit}'
git -C <checkout> merge-base --is-ancestor afeab6525fb11a5aece91c74b1df1b2d8040bec8 'v0.8.0'
grep -c -e '--deliver' <SUPERVISOR_OPS_DIR>/host/role-wait.sh
git -C <checkout> show 'v0.8.0:ops/host/role-wait.sh' | cmp - <SUPERVISOR_OPS_DIR>/host/role-wait.sh
git -C <checkout> show 'v0.8.0:ops/lib.sh' | cmp - <SUPERVISOR_OPS_DIR>/lib.sh
git -C <checkout> show 'v0.8.0:ops/host/role-watchdog.sh' | cmp - <WATCHDOG_OPS_DIR>/host/role-watchdog.sh
git -C <checkout> show 'v0.8.0:ops/lib.sh' | cmp - <WATCHDOG_OPS_DIR>/lib.sh
grep -m 1 '^# devloop-shared-version: ' <DEVLOOP_COMMAND>
git -C <checkout> show '<tag nuovo>:ops/host/devloop-command' | grep -m 1 '^# devloop-shared-version: '
```

Esito atteso, senza il quale ci si ferma e si riporta all'operatore:

- **la sorgente**: la riga `SOURCE_REF=v0.8.0` c'è; `devloop status` mostra la copia fissata a
  `85e03c1d2406`, e `rev-parse` stampa lo stesso commit;
- **il pin senza #1102**: `merge-base --is-ancestor` esce con codice 1: `v0.8.0` non contiene il
  merge della PR #1102;
- **le copie installate del supervisore e del watchdog**: `grep -c` stampa `0`, e i quattro `cmp`
  escono con codice 0: le copie di root sono quelle di `v0.8.0`, senza il risveglio nativo. Una
  copia diversa da `v0.8.0` vuol dire che qualcuno l'ha cambiata a mano o da un altro checkout: la
  prova non parte finché l'operatore non lo chiarisce;
- **la compatibilità con i componenti condivisi**: la versione `# devloop-shared-version: N` di
  `DEVLOOP_COMMAND` e quella di `<tag nuovo>` dicono cosa farà `put_shared_template` di
  `ops/lib.sh` (#916). Con la versione del tag uguale o più recente, il setup la scrive; con quella
  dell'host più recente, la lascia com'è con `ATTENZIONE`, anche nel `--dry-run`, ed è l'esito
  giusto, perché il comando condiviso serve anche gli altri progetti dell'host. Per FAD non si usa
  mai `--replace-newer`: il downgrade del comando condiviso varrebbe per tutti i progetti.

Sul `<commit candidato>` del tag si ripetono poi tutti i controlli del passo 1 di `#1114`
(l'inclusione di #1102, la compatibilità con #1113 e la condizione #1112 se il candidato porta
#1110). L'evidenza preliminare della decisione delegata sull'issue
([commento](https://github.com/brushtyler/devloop/issues/1254#issuecomment-8281420789)) riguarda
il candidato `v0.10.0`, commit `86a5811f8f67`: il dry-run di supervisore e watchdog è riuscito con
codice 0, e la versione condivisa del comando è 8 sia sull'host sia nel candidato. `v0.10.0`
contiene i merge di #1102, #1113 e #1110, quindi per lui vale la condizione #1112 di `#1114`.

Per il candidato `37c9d438e5d9`, che contiene `v0.10.0` e dopo di lui, fra gli altri, i merge di
#1164, #1171 e #1217, il dry-run reale dell'agent dell'host
([commento](https://github.com/brushtyler/devloop/pull/1258#issuecomment-8283321860)) dà in più
le tre variazioni attese del passo 2 (la versione condivisa del comando, l'ACL della sentinella e
la regola del sudoers): lì la versione condivisa del comando è 8 sull'host e 9 nel candidato
(#1171).

### 2. La differenza del dry-run

Con il worktree `<checkout del tag>` fermo su `<tag nuovo>` (passo 1 di `#1114`), i tre dry-run
del passo 2.3 di `#1114`, in sola lettura:

```bash
sudo bash <checkout del tag>/ops/host/setup-devloop.sh --params <parametri> --dry-run
sudo bash <checkout del tag>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri> --dry-run
```

La differenza effettiva sono le righe `[dry-run] scriverebbe …`, `[dry-run]` dei comandi e
`ATTENZIONE` di ciascun output, che si confrontano con quelle attese fra `v0.8.0` e `<tag nuovo>`,
qui per `v0.10.0` e, dove l'elenco lo dice, per il candidato `37c9d438e5d9`. Ogni elenco vale per
l'output dello script che nomina. `setup-project.sh` esegue
con `--dry-run`, nell'ordine, `setup-devloop.sh`, `setup-agent-user.sh` e `setup-supervisor.sh`: il
suo output è quello dei tre, e ogni sua parte si confronta con l'elenco del suo script; le righe
finali dei passi a mano rimasti non sono azioni.

Per `setup-devloop.sh` (il primo dry-run, e la prima parte di `setup-project.sh`):

- **l'avviatore**: la riga `[dry-run] installerebbe LAUNCHER_DIR/devloop-pinned …` c'è a ogni
  esecuzione, con il `SOURCE_REF` di `<parametri>`: `v0.8.0` prima del passo 2.2 di `#1114`,
  `<tag nuovo>` dopo;
- **i file del progetto**, che cambiano fra i modelli di `v0.8.0` e di `v0.10.0`: il file del
  progetto del comando devloop `DEVLOOP_PROJECTS_DIR/params-<progetto>.env`, senza
  `COORDINATOR_USER`, e la mappa delle sostituzioni `<STATE_DIR>/redactions.json` (#583), senza i
  parametri del coordinatore (ADR 0013, passo 5);
- **l'unità del dispatcher** `SYSTEMD_DIR/devloop@.service`, comune ai progetti dell'host e senza
  versione: con quella di `v0.8.0` la riga `scriverebbe` aggiunge solo `NotifyAccess=main` (#978)
  con il suo commento, seguita da `systemctl daemon-reload`, e non cambia nulla per un dispatcher
  che non la usa; già portata al tag da un altro progetto, `è già aggiornato`. Un'altra
  differenza, per esempio l'unità più recente di un altro progetto, ferma la preparazione;
- **gli aggiornamenti condizionali dei componenti condivisi** (#916): `DEVLOOP_COMMAND`,
  `SYSTEMD_DIR/devloop-maintenance@.service` e `SYSTEMD_DIR/devloop-maintenance@.timer`, che
  `put_shared_template` decide dalla versione installata. Con la stessa del tag (8 per il comando
  e 1 per le due unità, in `v0.10.0`), `è già aggiornato`, o `scriverebbe` se il contenuto è
  diverso; con una più recente, `ATTENZIONE` e il file resta com'è, come al passo 1; senza una
  versione leggibile (i file di `v0.8.0`), `ATTENZIONE` anche lì, e ci si ferma per l'operatore,
  perché per FAD non si usa `--replace-newer`. Con il candidato `37c9d438e5d9` il comando passa
  da 8 a 9 (`# devloop-shared-version: 9`, #1171): l'installata è più vecchia, e la riga
  `[dry-run] scriverebbe` di `DEVLOOP_COMMAND` è attesa, l'aggiornamento esplicito della sezione
  [Le versioni dei file condivisi dell'host (#916)](#le-versioni-dei-file-condivisi-dellhost-916)
  che il setup fa dopo il `--dry-run`, senza `--replace-newer`; il comando più nuovo serve anche
  gli altri progetti dell'host e resta compatibile con i tag ancora serviti. Le due unità restano
  alla versione 1.

Restano com'erano in `v0.8.0`, e non compaiono fra le scritture: `TMPFILES_FILE`, l'unità
dell'avviso `SYSTEMD_DIR/devloop-failed@.service`, la drop-in `project.conf` di `<SERVICE_NAME>`,
l'overlay `config.local.toml` (dell'operatore, che il setup non tocca) e `.claude/settings.json`
dell'utente di devloop; e nemmeno `systemctl enable --now` del timer della manutenzione, abilitato
già da `v0.8.0` (#705).

Per `setup-agent-user.sh` (la seconda parte di `setup-project.sh`): nessuna azione nuova. Lo script,
`ops/host/sudoers-agent` e i modelli che installa sono gli stessi in `v0.8.0` e in `v0.10.0`: una
sua riga che scrive un file, un sudoers o un'ACL è fuori elenco.

Per `setup-supervisor.sh` (il secondo dry-run, e l'ultima parte di `setup-project.sh`):

- **le copie di root**, il centro del passo: `SUPERVISOR_OPS_DIR/lib.sh`,
  `SUPERVISOR_OPS_DIR/host/role-wait.sh` (con `--deliver tmux`), `SUPERVISOR_OPS_DIR/host/mailbox.sh`,
  `SUPERVISOR_OPS_DIR/roles/supervisor.md`, `WATCHDOG_OPS_DIR/lib.sh`,
  `WATCHDOG_OPS_DIR/host/role-watchdog.sh` e `WATCHDOG_OPS_DIR/host/role-sentinel.sh`;
- **le unità del watchdog, della sentinella e della pulizia di done/** con le loro drop-in, e le
  sessioni all'avvio e il riavvio periodico (#926, #950) con le istruzioni persistenti del ruolo
  (#949) e la fiducia di Claude Code nel clone (#925) e nella copia dei runbook (#1013), che le
  sezioni introdotte dopo `v0.8.0` spiegano, con i loro `systemctl daemon-reload`; le righe
  `systemctl enable --now` di watchdog e sentinella ci sono a ogni esecuzione;
- **il sudoers del supervisore**: fra `v0.8.0` e `v0.10.0`, come fra `v0.8.0` e il candidato
  `37c9d438e5d9`, riceve un'unica aggiunta, la regola di #1050 per l'invio in casella all'operatore
  (l'utente di devloop mittente di `to-operator/`, con `mailbox.sh send --to operator` della copia
  di root, e nient'altro), che `devloop notify` con `[notify] backend = "mailbox"` usa, anche con
  `--condition` di #1120; #1120 non aggiunge regole, perché il sudoers ammette già `notify *`. È
  l'unico permesso nuovo, del tag e non di #1254: non cambia i permessi del supervisore;
- **l'ACL della sentinella**, con il candidato `37c9d438e5d9` e non con `v0.10.0`: la sola riga
  `setfacl -m u:<SENTINEL_USER>:--x` su `COORDINATION_DIR/heartbeat`, l'attraversamento di
  `heartbeat/` della casella di [Il monitor del supervisore durante le domande interattive
  (#1217)](#il-monitor-del-supervisore-durante-le-domande-interattive-1217), dove la sentinella
  in esecuzione resta sulla copia di prima finché non la si riavvia.

Le tre variazioni del candidato `37c9d438e5d9`, cioè la versione condivisa del comando da 8 a 9,
l'ACL `--x` della sentinella su `heartbeat/` e la regola del sudoers per l'invio in casella
all'operatore, sono attese per un candidato che le contiene: le autorizza, prima del pin, il passo
riservato all'operatore (la manutenzione, la scelta del tag e il pin), o l'operatore sceglie un
tag senza. Resta fuori elenco ogni altra scrittura di utenti, gruppi, ACL, sudoers, key_dir,
chiavi delle app o dell'overlay: l'identità e i permessi del supervisore restano quelli di prima.
Un'azione fuori dall'elenco del suo script, o un percorso, un utente o un servizio che non è di
`<parametri>`, ferma la preparazione. Sull'issue si riporta l'elenco delle righe con i soli nomi
dei parametri, senza i valori dell'host.

### 3. La prova di consegna su FAD

Dopo l'aggiornamento del passo 2 di `#1114` e il riavvio con `--verify-delivery` del passo 3.1, con
il supervisore che ha riarmato l'attesa (`heartbeat/supervisor.wait` dichiara `tmux` e
`heartbeat/supervisor.lock` è tenuto). I messaggi sono sintetici, senza richieste vere, e il
supervisore li archivia senza agire:

```bash
printf 'Prova sintetica di consegna (#1254): nessuna azione, archiviare con done.\n' \
    | sudo bash <checkout del tag>/ops/host/mailbox.sh --params <parametri> send --to supervisor
sudo bash <checkout del tag>/ops/host/mailbox.sh --params <parametri> list --box supervisor
```

- **casella piena, sessione libera: una sola consegna**. Entro pochi secondi `last-wake.txt` dello
  stato del risveglio del supervisore riporta `casella: 1 messaggi` con l'id stampato da `send`,
  `heartbeat/supervisor.delivery-ok` è aggiornato con `tmux` e `heartbeat/supervisor.delivery-failed`
  resta assente; la sessione riceve una sola riga `[devloop-wake progetto=<progetto>]` per quel
  messaggio, e nessun'altra finché il supervisore non riarma;
- **sessione occupata: i messaggi restano**. Un secondo messaggio sintetico mandato mentre il
  supervisore è ancora nel turno della prima consegna non si perde: resta in
  `<COORDINATION_DIR>/to-supervisor/` finché il supervisore non lo legge, e al riarmo l'attesa lo
  restituisce subito, senza tasti nella sessione; con l'attesa armata e il pannello occupato la
  sveglia aspetta il pannello libero e non scrive nella sessione. `role-wait.sh` non consuma mai i
  messaggi: li sposta in `done/` solo il supervisore, con `mailbox.sh done`;
- **riarmo dopo la fine del turno**: archiviati i messaggi in `done/`, il supervisore rinnova
  `heartbeat/supervisor`, rimuove `heartbeat/supervisor.delivered` e riarma il lock
  (`heartbeat/supervisor.lock`, o `rest/supervisor.lock` a riposo) entro `WAKE_ANSWER_TIMEOUT`
  (900 s); il watchdog dice `supervisore ok` o `a riposo`;
- **casella vuota**: la scadenza del periodo del passo 3.3 di `#1114`, alla prima scadenza reale o
  con una prova a periodo breve in una finestra concordata con l'operatore, con la riga `periodo:
  … senza eventi del supervisore: il controllo periodico` e lo stesso riarmo.

Poi il watchdog e il dispatcher come al passo 3.4 di `#1114`:

```bash
systemctl start devloop-role-watchdog@<progetto>.service
journalctl -u devloop-role-watchdog@<progetto> -n 5 --no-pager
sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri> --no-apps
systemctl is-active <SERVICE_NAME>
```

Se una consegna fallisce, si lascia aperta la sessione per la diagnosi, non si scrive nella sessione
del ruolo e si riportano all'operatore l'esito e le righe del pannello, senza i valori dell'host.
Le stesse prove, su fixture sintetiche e senza l'host, sono quelle di
`tests/test_ops_codex_wake.py` (la consegna singola, la sessione occupata, la scadenza a casella
vuota e il riarmo), con quella della sequenza di questa sezione (#1254).

### 4. Ripristino al pin precedente

Se la verifica, l'aggiornamento o la prova falliscono, FAD torna a `v0.8.0` con il ripristino del
passo 4 di `#1114`, nella stessa manutenzione (o riaperta), fino a:

```bash
devloop --project <progetto> pin v0.8.0
```

cioè di nuovo `85e03c1d2406`, con `SOURCE_REF=v0.8.0` in `<parametri>`, le copie di root di
`v0.8.0` (i `cmp` del passo 1 tornano a uscire con codice 0), i file ausiliari di #1101 e #1098
tolti, e i file condivisi dell'host rimessi dal checkout più nuovo con `--replace-newer` solo se il
setup da `v0.8.0` li ha riscritti. Le sessioni degli altri progetti non si toccano.

## Configurazione di ssdlc nel suo file di progetto

Con l'ADR 0006, R3, `devloop/config.toml` non contiene più i fatti di ssdlc né le restrizioni che
aggiunge (`test_cmd`, `local_tests`, `language`, `priority_labels`, `[docs.map]`,
`protected_paths`, `blocked_labels`, `sensitive_paths`, `sensitive_path_lists`,
`operator_only_paths`): stanno nel file di progetto sull'host, `<state_dir>/project.toml`, di cui
[`ops/host/devloop/project.toml`](devloop/project.toml) è l'esempio. I comandi di agy derivati dai
test di ssdlc passano all'overlay ([`ops/host/devloop/overlay.toml`](devloop/overlay.toml)). `repo`,
`trusted_users` e `[apps]` restano in `config.toml` fino a R6 (#425). Senza file di progetto la
copia di R3 non parte e il suo pin fallisce: i passi sull'host vanno fatti **prima** del pin
della copia di R3, nell'ordine di [Migrazione di R3 su un host
attivo](#migrazione-di-r3-su-un-host-attivo).

**Dopo.** I fatti di ssdlc si cambiano sull'host: una PR aggiorna l'esempio
`ops/host/devloop/project.toml` (per esempio una voce nuova di `[docs.map]`) e, dopo il merge,
l'operatore copia il file sull'host come al passo 3 di [Migrazione di R3 su un host
attivo](#migrazione-di-r3-su-un-host-attivo). Una PR su `devloop/config.toml` cambia solo i
default dell'installazione.

## Migrazione di R3 su un host attivo

Il passaggio di un host già in servizio alla copia di R3 (ADR 0006): il file di progetto nello
`state_dir`, le chiavi di [`ops/host/devloop/overlay.toml`](devloop/overlay.toml) nell'overlay, la
verifica con [`ops/host/devloop/check-equivalence.py`](devloop/check-equivalence.py), poi il pin.
I percorsi sono quelli dell'installazione attuale: `state_dir` di devloop
`/home/devloop/ssdlc/.ssdlc/devloop`, checkout dell'operatore `<checkout>`, checkout
aggiornato `<tmp>/r3`.

### Ordine

Il file di progetto e le chiavi dell'overlay vanno sull'host **prima** che devloop prenda la
copia di R3, e il loop va riavviato perché li veda: il launcher passa `--project-config` solo
all'avvio, e un pin dopo un merge riparte con gli stessi argomenti. Altrimenti, con
`[pin] auto = true`, il primo tick dopo il merge fissa `origin/main`, il controllo della copia
fallisce (`config: missing 'test_cmd'`) e dopo tre tick falliti `devloop run` si ferma con il
codice 4, che systemd non riavvia (`RestartPreventExitStatus=4`). Una copia in uso che contiene
#453 non si ferma: lascia cadere la richiesta, avvisa una volta su `alert_issue`, mostra il motivo
in `devloop status` e continua con la copia di prima; il pin a mano del passo 6 resta da fare.

- **Prima del merge della PR di R3** (meglio): i passi 1–5 con il checkout della testa della PR,
  l'aggiornamento del clone di devloop del passo 6, poi `sudo systemctl restart devloop`, poi il
  merge. La copia di prima legge già il file di
  progetto (R2) e con le chiavi dell'overlay dà gli stessi valori; il pin dopo il merge (auto, o
  il passo 6 a mano) trova il file di progetto.
- **Dopo il merge**: fermare il loop **prima** del merge (`sudo systemctl stop devloop`), così
  nessun tick prova il pin; poi i passi 1–6 con `origin/main` e `sudo systemctl start devloop`.
- **Se il loop si è già fermato** (il log dice `auto-pin of origin/main failed, the pinned copy is
  unchanged: … missing 'test_cmd'` e poi `ALERT: 3 consecutive ticks failed`): `current` è
  ancora la copia di prima e la richiesta di pin resta. I passi 1–6 con `origin/main`, poi
  `sudo systemctl start devloop`. Non serve altro: il pin a mano del passo 6 lascia cadere la
  richiesta rimasta.

In ogni caso l'hash del file di progetto entra nella versione della policy: le approvazioni delle
PR aperte decadono e serve una nuova review. Meglio con la coda vuota.

### Comandi

Tutti **come root**, con il checkout dell'operatore. `check-equivalence.py` legge e non scrive:
come root legge lo `state_dir` di `devloop` e la copia fissata, e il checkout aggiornato è di root
(`git` lo accetta). Come `devloop` dal checkout dell'operatore fallisce con `Permission denied`:
`devloop` non entra nella home di root.

1. **Il checkout aggiornato**, in una directory a sé (il checkout dell'operatore non cambia).
   Dopo il merge:

   ```bash
   cd <checkout> && git fetch origin
   git worktree add --detach <tmp>/r3 origin/main
   ```

   Prima del merge, la testa della PR (`<PR>` è il suo numero):

   ```bash
   cd <checkout> && git fetch origin pull/<PR>/head
   git worktree add --detach <tmp>/r3 FETCH_HEAD
   ```

2. **Copia dell'overlay di prima**, per il confronto, una volta sola: se c'è già, è quella di
   prima e non va sovrascritta.

   ```bash
   test -e /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml.prima-r3 || \
       install -o devloop -m 600 /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml \
           /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml.prima-r3
   ```

   Senza overlay non si crea nulla e il confronto si fa senza `--before-local`.
3. **Il file di progetto**, dal checkout aggiornato, di `devloop` e con mode 600:

   ```bash
   install -o devloop -m 600 <tmp>/r3/ops/host/devloop/project.toml \
       /home/devloop/ssdlc/.ssdlc/devloop/project.toml
   ```

   Deve essere un file regolare a sé: né un link né un hard link al file del repository.
4. **L'overlay** riceve le chiavi di `<tmp>/r3/ops/host/devloop/overlay.toml`
   (`write_commands` e `review_commands` di `[agents.agy]`), accanto a quelle che ha già. Se
   l'overlay ha già `[agents.agy]`, le due chiavi vanno in quella tabella. Si modifica come
   `devloop`, perché resti suo:

   ```bash
   sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
   ```

5. **Verifica dell'equivalenza**: prima la copia fissata in uso con l'overlay di prima, dopo il
   checkout aggiornato con l'overlay e il file di progetto nuovi:

   ```bash
   python3 <tmp>/r3/ops/host/devloop/check-equivalence.py \
       --before /home/devloop/ssdlc/.ssdlc/devloop/current \
       --before-local /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml.prima-r3 \
       --after <tmp>/r3 \
       --after-local /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml \
       --after-project /home/devloop/ssdlc/.ssdlc/devloop/project.toml
   ```

   Confronta la configurazione effettiva chiave per chiave, i prompt resi e i moduli di test
   selezionati per ogni file del checkout aggiornato (`--root`, per default il checkout dello
   script). Lascia fuori, dichiarandolo, l'hash del file di progetto (`review_policy.project`),
   che R2 mette nella versione della policy: la versione si confronta senza. Il codice di uscita:

   | Codice | Significato | Cosa fare |
   |---|---|---|
   | 0 | `equivalent: …`: nessuna differenza | avanti: riavvio prima del merge, o il passo 6 |
   | 1 | una riga per differenza, poi `N difference(s): the migration is not equivalent` | niente merge né pin finché non si è capito perché. Di solito: le chiavi del passo 4 mancanti (`config agents.agy.…`), una chiave dell'overlay che sostituisce un valore del file di progetto, un file di progetto copiato da un altro commit. Correggere e rilanciare |
   | 2 | un lato non si carica, o un argomento è sbagliato: il messaggio dice quale (`not an installation of devloop`, `the configuration does not load: …`, `not a file`) | correggere il percorso o il file indicato (per esempio un file di progetto link, con più hard link o con un errore di sintassi) e rilanciare; il confronto non è stato fatto |

6. **Clone di devloop, pin e riavvio.** Prima il clone di devloop, portato su `origin/main` e
   come `devloop`, perché resti suo; sempre, anche prima del merge, e **prima** del pin e del
   riavvio. Il clone è in detached HEAD: `pull` non funziona (`You are not currently on a
   branch`), si fa il checkout di `origin/main`:

   ```bash
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach origin/main
   sudo -u devloop -H git -C /home/devloop/ssdlc status --short
   ```

   Il launcher `scripts/devloop-pinned` viene dal clone, non dalla copia fissata: è lui che passa
   `--project-config` alla copia, e quello di un clone vecchio non lo passa, così pin e loop
   partono senza file di progetto anche dopo i passi 1–5. Se il checkout fallisce, o `status
   --short` stampa qualcosa, il clone ha modifiche locali: vanno capite prima di andare avanti.

   Prima del merge basta poi `sudo systemctl restart devloop`. Dopo il merge, il pin e il
   riavvio:

   ```bash
   sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned pin origin/main
   sudo systemctl start devloop      # restart, se il loop è in esecuzione
   ```

   **Quando la copia in uso è precedente a R3**, il pin si fa invece con il codice nuovo, dal
   clone aggiornato, passando file di progetto e overlay:

   ```bash
   cd /home/devloop/ssdlc && sudo -u devloop -H python3 -m devloop \
       --project-config /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       --local-config /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml pin origin/main
   sudo systemctl start devloop      # restart, se il loop è in esecuzione
   ```

   `devloop-pinned pin` non basta perché il pin lo fa la copia in uso: il launcher esegue la copia
   fissata, che controlla la copia nuova con gli argomenti che conosce lei. Una copia precedente a
   R2 non passa il file di progetto al controllo della copia nuova, che la rifiuta (`config:
   missing 'test_cmd'`). `python3 -m devloop` dal clone esegue invece il codice del clone appena
   aggiornato. I pin successivi tornano al launcher.

   Lo smoke test del pin usa il file di progetto. Un loop in corso legge un file di progetto
   nuovo solo al riavvio.
7. **Pulizia**: `git -C <checkout> worktree remove <tmp>/r3`. La copia
   `config.local.toml.prima-r3` si cancella quando la copia di R3 gira.

**Rollback.** Il pin della copia di prima (`scripts/devloop-pinned pin <sha12>`) basta: con la
copia di prima il file di progetto e le chiavi dell'overlay danno gli stessi valori. Si possono
anche togliere, e la versione della policy torna quella di prima.

### Ogni cambio con un passo sull'host

Una PR che richiede un passo sull'host (un file nello `state_dir`, una chiave dell'overlay, un
comando di root) dice nella descrizione e nella guida di `ops/` **che cosa fare prima del merge**,
con i comandi completi, l'utente che li esegue e cosa fare se devloop ha già preso la copia nuova.

Se la PR cambia il launcher (`scripts/devloop-pinned`) o ciò che il pin deve passare alla copia
nuova (un argomento, un file dello `state_dir`), la descrizione dice anche di aggiornare il clone
di devloop prima del pin e del riavvio e di fare il pin con il codice nuovo, dal clone aggiornato,
come al passo 6: la copia in uso non sa passare alla copia nuova ciò che ancora non conosce.

Una chiave nuova dell'overlay si scrive **dopo** il pin del codice che la conosce, e il servizio
si avvia dopo averla scritta: il codice fissato rifiuta le chiavi dell'overlay che non conosce
(`devloop: invalid config: local config: unknown key …`), e con la chiave già scritta si
fermerebbero sia il pin a mano sia il servizio, che systemd riavvierebbe in ciclo. Fa eccezione
solo un pin fatto con il codice nuovo, dal clone aggiornato, come al passo 6 o in [Chiavi per
ruolo su un host attivo](#chiavi-per-ruolo-su-un-host-attivo): lì è il codice nuovo a leggere
l'overlay. Nel rollback vale il contrario: la chiave si toglie **prima** del pin della copia di
prima. Per un progetto con `SOURCE_REF` la chiave si scrive al passo 6 della [sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666), dopo il pin del tag nuovo.

**La manutenzione dell'host** (#705, #706; scelta M4 dell'operatore, [ADR 0002, precisazione del
2026-11-27](../../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-27-la-manutenzione-dellhost-706)).
Ogni sezione di questa guida che ferma il servizio o tocca ciò che usano i ruoli (le sveglie, i
sudoers, le ACL, le copie di root di `ops/`, l'overlay, il pin) si esegue dentro la manutenzione
dell'host ([ops/README.md](../README.md#10-coordinatore-facoltativo), "La manutenzione
dell'host"), per ogni progetto che tocca. La regola vale per ogni sezione, anche per quelle che
non la ripetono:

- **passo zero**, come root, prima del primo comando della sezione: `devloop --project <progetto>
  maintenance start "<sezioni>"`, con i titoli delle sezioni che si eseguono. `<sezioni>` è **un
  solo argomento, su una riga, di al massimo 300 caratteri**, senza caratteri di controllo
  (#734): i titoli senza il prefisso `## `, uniti su una riga (per esempio separati da virgole).
  Con una locale non UTF-8 la shell conta i byte, e una lettera accentata o un trattino lungo
  valgono più di un carattere. Fra virgolette doppie la shell esegue un titolo con backtick come
  sostituzione di comando ed espande `$`: se i titoli contengono backtick o `$`, l'argomento va
  fra virgolette singole (`'<sezioni>'`), con ogni apostrofo dei titoli scritto `'\''`. Oltre il
  limite `start` si rifiuta: non si accorciano i titoli e non si divide il passo in più
  manutenzioni, ci si ferma e si chiede all'operatore. Ferma il servizio
  (il `systemctl stop <SERVICE_NAME>` della sezione trova il servizio già fermo) e i ruoli
  aspettano in manutenzione. Se `start` si rifiuta (una manutenzione o una pausa già aperte, o
  l'overlay del progetto senza `rest_dir = "<COORDINATION_DIR>/rest"` in `[run]`, #729) o non
  riesce (un pin in corso), il passo non comincia: ci si ferma e si chiede all'operatore. Senza
  `rest_dir` la manutenzione non proteggerebbe il passo: `devloop run` e `devloop pin` leggono la
  manutenzione solo da lì, e un servizio avviato durante il passo (a mano, al riavvio della
  macchina, da un timer) farebbe tick e pin come se non ci fosse. La chiave si scrive come al
  passo 3 di [Il riposo dei ruoli (#684)](#il-riposo-dei-ruoli-684), e `check-host.sh` segnala
  come errore un overlay senza;
- **durante la manutenzione** il pin a mano del passo si fa con il comando `devloop` dell'host,
  come root (`devloop --project <progetto> pin origin/main`), l'unico che devloop accetta finché
  la manutenzione c'è; un pin fatto in un altro modo si rifiuta. Il `systemctl start
  <SERVICE_NAME>` che la sezione dà dopo il pin non si esegue: lo fa la fine della manutenzione;
- **ultimo passo**, come root, dopo la verifica: `devloop --project <progetto> maintenance end`,
  che toglie la manutenzione e riavvia il servizio (salvo una pausa dell'operatore). Si chiude
  anche dopo la scadenza. Dopo la chiusura, salvo la pausa dell'operatore, si verifica sempre
  che il loop sia partito: `systemctl is-active <SERVICE_NAME>` dice `active`, e le ultime righe
  di `run.log` dello `state_dir` (`tail -n 50`) non hanno un `Traceback`, un `ALERT:` o il
  rifiuto dell'avvio. Il servizio è `Type=simple`: `systemctl start` riesce anche se il loop esce subito
  dopo. Dal #739 `maintenance end` aspetta 5 secondi e, con il servizio non attivo, esce con 2
  ([Il servizio attivo alla fine della manutenzione
  (#739)](#il-servizio-attivo-alla-fine-della-manutenzione-739)); il comando di prima esce con 0
  anche così. Un servizio non attivo, o un errore in `run.log`, si dice all'operatore, che
  decide, con la manutenzione già tolta: per intervenire la si riapre prima con `maintenance
  start`. Una sezione che si ferma a metà lascia la manutenzione aperta: lo si
  dice all'operatore, che decide (il rollback della sezione, poi la fine, o altro); un servizio
  riavviato su un passo a metà farebbe più danni di un progetto fermo.

La aprono e la chiudono l'agent dell'host, nella stessa richiesta dell'operatore con cui esegue
la sezione e senza un'altra richiesta ([runbook](../../docs/devloop/roles/host.md#the-maintenance-of-the-host)),
e l'operatore, quando esegue un passo lui stesso; nessun altro ruolo. Non si usa per altro, e
non tocca la pausa dell'operatore: una pausa in corso ferma la sezione, come prima. La
manutenzione non aggiunge messaggi nelle caselle: i ruoli la leggono dal suo stato (scelta M1).
Fanno eccezione la sezione [La manutenzione dell'host (#705)](#la-manutenzione-dellhost-705),
che installa il comando e si esegue senza, e un progetto con `SOURCE_REF` il cui tag non contiene
ancora #705, per cui i passi si fanno come prima. Con un tag che la contiene, la [procedura del
tag](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666) apre la manutenzione al passo 1 e la chiude
al passo 6, rollback compreso (#731).

Dal #462 il passo è anche dichiarato nell'output strutturato dell'implementer (`host_step`: un
testo breve con il rimando a questa guida), e il reviewer controlla che ci sia. Dal #531 il
rimando nomina una sezione di questa guida o uno script di `ops/host/`, che la PR aggiunge o
aggiorna se manca, mai comandi liberi, e il reviewer verifica che esista e descriva il passo:
l'agent dell'host, che l'operatore lancia con `start-role.sh host` di questa directory
([I quattro ruoli](../README.md#i-quattro-ruoli), [runbook](../../docs/devloop/roles/host.md)), esegue solo quella sezione o quello script, dalla
versione su `main` dopo il merge. devloop mergia la
PR come le altre, ma con `[pin] auto = true` **non fa il pin automatico** di quel commit né dei
successivi: scrive un allarme con il passo su `[run].alert_issue` e mette `agent:needs-operator`
sull'issue chiusa. Dopo il passo, a loop fermo, il pin a mano (`devloop pin origin/main`, il
[comando dell'host](#comando-devloop-dellhost-588), o `devloop --project <progetto> pin
origin/main` con più progetti; oppure il pin con il codice nuovo come nelle sezioni qui sotto) fissa la copia e
fa riprendere il pin automatico ([docs/devloop/guide.md](../../docs/devloop/guide.md#step-on-the-host)).
All'avvio, e a ogni rilettura, devloop scrive nel log, e una volta su `[run].alert_issue`, le
tabelle del file di progetto che la copia in uso conosce e che la configurazione non ha
(`[prompts]`, `[tests]`).

## File delle CLI di root sull'utente degli agent (#438)

Dal #438 devloop, all'avvio di `tick` e `run`, non parte se `devloop-agent` può scrivere,
possedere, creare, rinominare o rimuovere le istruzioni, la configurazione o i binari delle sue
CLI ([ops/README.md](../README.md#5-utente-degli-agent-e-cli)). Un host preparato prima ha la home
e le directory delle CLI di `devloop-agent`: la copia nuova rifiuterebbe di partire. Il passo si
fa dopo il merge, prima del pin, a loop fermo; la copia di prima non controlla questi file e
parte anche dopo il passo:

Gli script di `ops/host/` si eseguono **come root dal checkout dell'operatore**
(`<checkout>`), mai dal clone di devloop: quel clone è scrivibile da `devloop`, e uno
script eseguito da lì come root permetterebbe a chi controlla `devloop` di eseguire codice come
root; e lì manca `ops/params.env`.

1. fermare il loop: `sudo systemctl stop devloop`;
2. aggiornare il checkout dell'operatore, come root, per avere gli script nuovi, e il clone di
   devloop, come `devloop`, per avere il launcher nuovo. Il clone di devloop è in detached HEAD:
   `pull` non funziona, si fa il checkout di `origin/main`:

   ```bash
   git -C <checkout> fetch origin
   git -C <checkout> checkout --detach origin/main
   test -f <checkout>/ops/params.env
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach origin/main
   ```

   Un ramo del checkout dell'operatore resta com'è (`git -C <checkout> switch -` per
   tornarci dopo). Verificare che l'overlay non abbia `--settings` nei `write_args` o nei
   `review_args` di un agent claude: devloop passa a ogni turno di Claude Code il proprio
   `--settings`, con la memoria automatica spenta, e rifiuta di partire con un altro;
3. rendere di root la home di `devloop-agent` e i file delle sue CLI, come root:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --dry-run
   sudo bash <checkout>/ops/host/setup-agent-user.sh
   ```

4. verificare, come root, con
   `sudo bash <checkout>/ops/host/check-host.sh --no-apps`: nessun errore nel passo
   `File delle CLI di devloop-agent`. Un link segnalato dallo script perché porta fuori da ciò
   che è sigillato (per esempio un eseguibile fuori da `~/.local`) va reso di root a mano, o
   sostituito. I file sigillati restano leggibili da `devloop-agent` tramite il suo gruppo,
   anche quelli che erano 600 (come il `settings.json` di una versione precedente);
5. provare lo strumento di shell di una CLI per tipo come `devloop-agent`, con un prompt che
   esegue `git --version`: una domanda senza comandi non lo avvia, e agy crea la directory del
   wrapper del suo strumento di shell solo al primo comando (#494). Il passo 4 lo fa già
   (`check-host.sh`, passo `CLI degli agent`); a mano, come root:

   ```bash
   P='Run the shell command `git --version` with your shell tool, then reply with its output only.'
   cd /tmp
   sudo -u devloop-agent -H /home/devloop-agent/.local/bin/claude -p "$P" \
       --allowedTools 'Bash(git --version)'
   sudo -u devloop-agent -H /home/devloop-agent/.local/bin/codex exec --skip-git-repo-check \
       -s read-only "$P"
   sudo -u devloop-agent -H /home/devloop-agent/.local/bin/agy -p "$P" --output-format json \
       --settings '{"permissions": {"allow": ["command(git --version)"]}}'
   ```

   Ognuna deve rispondere con `git version …`. Se poi una directory delle CLI contiene una voce
   che devloop non ammette, vedere [qui sotto](#una-voce-sconosciuta-in-una-directory-delle-cli);
6. il pin a mano (`sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned pin
   origin/main`) e `sudo systemctl start devloop`.

**Rollback.** La copia di prima parte anche con i file di root. Per riaprirli,
`sudo bash <checkout>/ops/host/setup-agent-user.sh --unseal`: devloop di #438 però non
parte finché non si richiudono.

### Una voce sconosciuta in una directory delle CLI

Dal #517 le directory delle CLI sono scrivibili, con lo sticky bit
([qui sotto](#directory-delle-cli-con-lo-sticky-bit-517)), e possono contenere solo le voci della
lista del codice (`CLI_ALLOWED` di `devloop/agentuser.py`, `AGENT_CLI_ALLOWED` di `ops/lib.sh`).
Una CLI che al primo uso, o dopo un aggiornamento, crea una voce nuova, o un turno o i test che
ne lasciano una, fanno rifiutare a devloop ogni turno successivo, prima di avviarlo, con
un'escalation `configuration` che nomina la voce; all'avvio devloop non parte, e
`check-host.sh` e `setup-agent-user.sh` la segnalano. A loop fermo
(`sudo systemctl stop devloop`):

1. guardare che cosa è, come `devloop-agent`, per esempio
   `sudo -u devloop-agent ls -la /home/devloop-agent/.codex`, e cercare nei log di `state_dir`
   il turno o i test che l'hanno scritta;
2. se non serve alla CLI, o porta istruzioni, plugin o binari, rimuoverla come `devloop-agent`;
3. se è una voce di stato della CLI (un login, un lock, una cache, un database, un temporaneo),
   aggiungerla con una PR, con il suo tipo, a `CLI_ALLOWED` di `devloop/agentuser.py` e
   `AGENT_CLI_ALLOWED` di `ops/lib.sh`, dicendo se la CLI la rilegge come contesto in una
   sessione successiva (allora va anche in `CLI_CLEARED`, o spenta, o sigillata). Fino al pin di
   quella PR la voce va rimossa;
4. verificare: `sudo bash <checkout>/ops/host/check-host.sh --no-apps`, poi riprendere le
   issue e le PR che hanno avuto l'escalation.

Le voci che le CLI creano al primo uso e che devono essere di `devloop-agent` prima del primo uso
(`AGENT_CLI_WRITABLE` di `ops/lib.sh`, `CLI_WRITABLE` di `devloop/agentuser.py`) le crea
`setup-agent-user.sh`.

Una voce che le CLI scrivono non deve portare istruzioni o binari ai turni dopo. Per `bin` di
agy, dove agy riscrive a ogni avvio dello strumento di shell il wrapper `agentapi`
(`#!/bin/sh` e `exec "/home/devloop-agent/.local/bin/agy" agentapi "$@"`), devloop la legge come
`devloop-agent` prima di ogni turno di agy: un altro file, o un `agentapi` diverso, rifiuta il
turno prima di avviarlo, con un `tool_failure` che dice che cosa è cambiato. A loop fermo si
guarda che cosa c'è (`sudo -u devloop-agent ls -la
/home/devloop-agent/.gemini/antigravity-cli/bin`), si cerca nei log di `state_dir` il turno che
l'ha scritto, e si rimuove come `devloop-agent` ciò che non è il wrapper. Se il wrapper è cambiato
perché agy è stato aggiornato e lo scrive in un altro modo, serve una PR che aggiorni
`agy_wrapper` di `devloop/agentuser.py`.

### Il link `cli.log` di agy (#525)

agy crea a ogni avvio `~/.gemini/antigravity-cli/cli.log` come link simbolico al log del giorno
(`cli.log -> log/cli-<YYYYMMDD_HHMMSS>.log`). Prima del #525 la lista ammetteva `cli.log` solo
come file, e dopo ogni turno di agy il turno seguente era rifiutato con un'escalation
`configuration`. Dal #525 `cli.log` può essere anche un link (`CLI_LINKS` di
`devloop/agentuser.py`, `AGENT_CLI_LINKS` di `ops/lib.sh`), solo se porta, con un percorso
relativo, a un file direttamente dentro `log/` accanto a lui (`log/<nome>`), e `log/<nome>` è
un file regolare, non a sua volta un link che potrebbe uscire da `log/`. Un link con un
percorso assoluto, con `..`, verso un'altra directory o più in fondo in `log/`, o verso una voce
di `log/` che è un link, una directory o non c'è, resta rifiutato,
all'avvio, prima di ogni turno, in `check-host.sh` e in `setup-agent-user.sh`. Claude Code e codex
non creano link nelle loro directory (i link di `~/.codex/packages` sono sigillati).

Con la stessa PR la lista ammette anche `~/.claude/.last-cleanup`, solo come file: Claude Code
(2.1.326) vi scrive a ogni avvio la data della sua pulizia periodica (per esempio
`2026-11-21T13:32:16.320Z`), e prima della PR ogni turno di qualunque CLI era rifiutato finché
c'era. È un dato della CLI, senza istruzioni né configurazione. Dopo il pin non serve più
rimuoverlo: il sorvegliante che lo faceva sull'host si può togliere.

Il rimedio temporaneo, fino al pin della PR del #525, era togliere agy dal gruppo dei reviewer
nell'overlay (`[roles] reviewers = ["codex-reviewer", "claude-reviewer"]`) e rimuovere il link
prima dell'avvio. Per rimettere agy nel gruppo dei reviewer **dopo il pin** di quella PR (quello
automatico dopo il merge o quello a mano), a loop fermo (`sudo systemctl stop devloop`):

1. verificare che la copia fissata contenga la PR: il commit in uso, che
   `sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned status` mostra, deve
   essere quello del merge o uno successivo;
2. verificare le directory delle CLI, come root, con
   `sudo bash <checkout>/ops/host/check-host.sh --no-apps`: nel passo
   `File delle CLI di devloop-agent` deve esserci
   `ok: /home/devloop-agent/.gemini/antigravity-cli contiene solo voci della lista`. Il link
   `cli.log -> log/…`, se c'è, non è più un errore; uno che porta altrove sì, e va rimosso come
   `devloop-agent`:
   `sudo -u devloop-agent rm /home/devloop-agent/.gemini/antigravity-cli/cli.log`;
3. nell'overlay rimettere `agy-reviewer` in `[roles] reviewers`, nella posizione di prima:

   ```bash
   sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
   ```

   Se l'overlay aveva solo quella riga per escludere agy, si può anche togliere la chiave:
   vale allora il gruppo di `config.toml` (`["codex-reviewer", "agy-reviewer",
   "claude-reviewer"]`);
4. `sudo systemctl start devloop`. All'avvio devloop rifà le verifiche delle directory delle
   CLI; dopo il primo turno di agy, `check-host.sh --no-apps` deve dare ancora `ok` su
   `~/.gemini/antigravity-cli`, con il link ricreato da agy.

### Il residuo della prova di agy (#1130)

La prova dello strumento di shell di agy che `check-host.sh` esegue come l'utente degli agent
(passo `CLI degli agent`, senza `--read-only` né `--dry-run`) può lasciare la directory vuota
`~/.gemini/antigravity-cli/persistent_terminals`. La lista delle voci ammesse non la contiene, e
la verifica delle directory delle CLI di `check-host.sh` viene prima della prova: il controllo
passava, e il successivo avvio di devloop si rifiutava per una voce sconosciuta.

Dal #1130 `check-host.sh` guarda quella sola voce prima della prova di agy. L'assenza prima della
prova non basta ad attribuirla alla prova: un altro processo dell'utente degli agent, per esempio
un turno di agy di un altro progetto con lo stesso `AGENT_HOME`, può crearla mentre la prova gira.
Per questo, se manca, `check-host.sh` la crea lui, come l'utente degli agent, su un nome suo
(`persistent_terminals.check-host.XXXXXXXX`, con `mktemp -d`), ne annota lì l'identità
(dispositivo, inode e nascita), e solo dopo la mette al suo posto con `mv -n`, una rinomina che non
sostituisce quello che un altro processo avesse creato nel frattempo: fra la creazione e l'identità
nessun altro processo può sostituirla. Annota l'identità solo se dopo la rinomina al suo posto c'è
ancora la sua; altrimenti toglie la sua dal nome suo, e quello che c'è resta di origine incerta. La
prova la trova già. Dopo la prova toglie, come
l'utente degli agent, solo quella stessa directory, ancora vuota, non un link, dell'utente degli
agent: la riga è `ok: …/persistent_terminals, creata da check-host per la prova di agy e vuota
dopo, tolta come <AGENT_USER> (#1130)`. Fra un controllo sul percorso e la rimozione un altro
processo potrebbe sostituire la directory: per questo `check-host.sh` prima la sposta, con una
rinomina atomica, su una directory vuota sua nella stessa directory di agy
(`persistent_terminals.check-host.XXXXXXXX`, con `mktemp -d`, un nome che nessun altro conosce),
poi controlla l'identità di quello che ha spostato e toglie con `rmdir` solo quel nome. Se ha
spostato un'altra directory, o la sua non è più vuota, la rimette al suo posto con `mv -n`, che
non sostituisce quello che un altro processo avesse creato nel frattempo. Non tocca nient'altro:

- una `persistent_terminals` che c'era già prima della prova, vuota o no, resta com'è, e la
  verifica delle directory delle CLI la segnala come voce fuori dalla lista;
- una che dopo la prova non è vuota, non è più quella che `check-host.sh` ha creato (un altro
  processo l'ha tolta e rifatta), o che `check-host.sh` non ha potuto creare e mettere al suo posto
  prima della prova (un altro processo l'ha creata per primo o l'ha sostituita subito dopo la
  rinomina, o manca la directory di agy), resta, ed è un errore: `dopo
  la prova di agy c'è …/persistent_terminals, non la directory vuota che check-host aveva creato
  per la prova (non vuota, sostituita o di origine incerta)`. A loop fermo si guarda che cosa
  contiene e si cerca da dove viene, come per [una voce
  sconosciuta](#una-voce-sconosciuta-in-una-directory-delle-cli), e la si rimuove come l'utente
  degli agent. È un errore allo stesso modo una `persistent_terminals` che un altro processo crea
  mentre `check-host.sh` toglie la sua, dopo la riga `ok`: resta;
- se `check-host.sh` non può rimettere al suo posto quello che ha spostato, perché nel frattempo un
  altro processo ha creato un'altra `persistent_terminals`, lascia entrambe e lo dice: `… è in
  …/persistent_terminals.check-host.XXXXXXXX`. Si guardano tutte e due come sopra.

Un `check-host.sh` interrotto durante la prova di agy lascia la directory che ha creato, o una
`persistent_terminals.check-host.XXXXXXXX`: la si tratta come una di origine incerta, e la
verifica delle directory delle CLI la segnala come voce fuori dalla lista.

La lista delle voci ammesse, il rifiuto all'avvio e i permessi dell'host non cambiano.

**Passo sull'host, dopo il merge** (il collaudo). Non c'è nulla da installare: `check-host.sh` si
esegue dal checkout dell'operatore, aggiornato a `origin/main`. Il collaudo ferma il servizio, e
si fa dentro la [manutenzione dell'host](#ogni-cambio-con-un-passo-sullhost), con l'autorizzazione
dell'operatore per la fermata:

1. `devloop --project <progetto> maintenance start "Il residuo della prova di agy (#1130)"`,
   come root;
2. aggiornare il checkout dell'operatore a `origin/main` e fare il pin a mano con il comando
   `devloop` dell'host (`devloop --project <progetto> pin origin/main`), come root;
3. verificare che `~/.gemini/antigravity-cli/persistent_terminals` dell'utente degli agent manchi
   prima della prova; se c'è, si segue [una voce
   sconosciuta](#una-voce-sconosciuta-in-una-directory-delle-cli) prima di andare avanti;
4. il controllo completo, come root: `sudo bash <checkout>/ops/host/check-host.sh --no-apps`.
   Nel passo `CLI degli agent` la prova di agy riesce e c'è la riga `ok` del #1130 qui sopra;
   dopo il controllo la voce manca;
5. l'attribuzione: la riga `ok` del #1130 non dice se agy crea la directory, che trova già
   creata; si ripete a mano la prova di agy come al passo 5 di [File delle CLI di root sull'utente degli agent
   (#438)](#file-delle-cli-di-root-sullutente-degli-agent-438) e si guarda se la voce compare; dopo
   il primo turno ordinario di agy si guarda se la lascia anche un turno. Una voce lasciata da un
   turno ordinario, o comparsa in un'altra directory delle CLI, non è coperta da questa PR: lo si
   dice all'operatore, che apre un'issue;
6. `devloop --project <progetto> maintenance end`, come root, e la verifica della sua sezione:
   il servizio `active` e nessun rifiuto dell'avvio nelle ultime righe di `run.log` dello
   `state_dir`, con l'isolamento attivo.

**Rollback.** Il pin della copia di prima e il checkout dell'operatore al commit di prima: la
prova di agy torna a poter lasciare la directory, che si toglie a mano come l'utente degli
agent, a loop fermo, prima dell'avvio.

## Attivazione dell'utente degli agent (#415)

Finché l'overlay non imposta `[agent_user] name`, gli agent e i test girano come `devloop`:
possono leggere le chiavi delle app in `/home/devloop/.ghapps` (anche quella del merger), lo
`state_dir` e l'overlay, e la protezione della sezione precedente vale per una home che nessuno
usa. devloop lo segnala a ogni avvio di `tick` e `run` nel log, e una volta su
`[run].alert_issue` (`Agent senza utente dedicato`, o `Agents without a dedicated user` se la
`language` del progetto è l'inglese), ma non si ferma. `check-host.sh --no-apps`
lo segnala come errore (`non imposta [agent_user] name = "devloop-agent"`), insieme alle CLI che
mancano a `devloop-agent` (`…/.local/bin/codex non trovato`).

L'attivazione è dell'operatore, a loop fermo: i login delle CLI sono interattivi. Presuppone
`devloop-agent` creato da `setup-agent-user.sh` (sezione precedente). Gli script di `ops/host/`
girano come root dal checkout dell'operatore (`<checkout>`), il clone di devloop si
aggiorna come `devloop`; ogni comando dice l'utente con cui gira.

1. **Fermare il loop e aggiornare i checkout**, come nella sezione precedente:

   ```bash
   sudo systemctl stop devloop
   git -C <checkout> fetch origin
   git -C <checkout> checkout --detach origin/main
   test -f <checkout>/ops/params.env
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach origin/main
   ```

2. **Le versioni delle CLI di `devloop`**, quelle con cui devloop gira oggi (il `PATH` è quello
   dell'unità, `DEVLOOP_PATH` di `ops/lib.sh`):

   ```bash
   for cli in claude codex agy; do
       sudo -u devloop -H env PATH=/home/devloop/.local/bin:/usr/local/bin:/usr/bin:/bin \
           "$cli" --version
   done
   ```

3. **Aprire le directory delle CLI** a `devloop-agent`, come root:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --unseal
   ```

4. **Installare `claude`, `codex` e `agy`** in `/home/devloop-agent/.local/bin`, come
   `devloop-agent` (`sudo -iu devloop-agent`), **con lo stesso metodo e le stesse versioni** del
   passo 2: il metodo di ciascuna è nella tabella di
   [ops/README.md](../README.md#5-utente-degli-agent-e-cli) e, per Claude Code con una versione
   data, in [docs/devloop/guide.md](../../docs/devloop/guide.md#agent-clis)
   (`@anthropic-ai/claude-code@<versione>`). Poi la verifica, come `devloop-agent`: ogni
   versione deve essere quella del passo 2.

   ```bash
   for cli in claude codex agy; do
       sudo -u devloop-agent -H /home/devloop-agent/.local/bin/$cli --version
   done
   ```

5. **Login di ciascuna CLI** come `devloop-agent`, in una sessione interattiva: ogni CLI avviata
   una volta chiede il suo login.

   ```bash
   sudo -iu devloop-agent /home/devloop-agent/.local/bin/claude
   sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex
   sudo -iu devloop-agent /home/devloop-agent/.local/bin/agy
   ```

   Poi codex una volta, come `devloop-agent`: crea le sue skill di sistema
   (`~/.codex/skills/.system`) alla prima esecuzione, non al login, e dopo la chiusura non può più
   crearle (#743; [ops/README.md](../README.md#5-utente-degli-agent-e-cli)):

   ```bash
   sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex exec --skip-git-repo-check -s read-only 'Reply with OK.'
   ```

6. **Richiudere** le directory delle CLI, come root:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --dry-run
   sudo bash <checkout>/ops/host/setup-agent-user.sh
   ```

7. **L'overlay**, come `devloop`, perché resti suo:

   ```bash
   sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
   ```

   con la tabella (se l'overlay ha già `[agent_user]`, la chiave va in quella):

   ```toml
   [agent_user]
   name = "devloop-agent"
   ```

8. **Verifica**, come root: esce con 0, senza errori (il passo `devloop apps` è saltato).

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --no-apps
   ```

   Nel passo `CLI degli agent` ogni CLI esegue come `devloop-agent` il comando git --version
   con il suo strumento di shell (#494). Una voce che una CLI crea e che devloop non ammette:
   [Una voce sconosciuta in una directory delle CLI](#una-voce-sconosciuta-in-una-directory-delle-cli).

   Con sudo-rs (`ERRORE: sudo è sudo-rs …`, `ERRORE: l'ambiente non arriva a devloop-agent con
   sudo -E …`) gli agent girerebbero senza l'ambiente che devloop prepara (#496): come root,
   `update-alternatives --set sudo /usr/bin/sudo.ws`, poi di nuovo la verifica.

9. **Riavvio**: `sudo systemctl start devloop`. All'avvio devloop verifica che l'ambiente arrivi
   a `devloop-agent` con `sudo -E` (#496) e, come `devloop-agent`, che non legga le chiavi, lo
   `state_dir` e l'overlay, e che non possa cambiare i file delle sue CLI; se qualcosa non va non parte e dice perché in
   `/home/devloop/ssdlc/.ssdlc/devloop/run.log` (`sudo tail -n 50
   /home/devloop/ssdlc/.ssdlc/devloop/run.log`). `[agent_user]` è una chiave di fiducia: il
   cambio entra nel journal all'avvio.

**Rollback.** A loop fermo, come `devloop`, si toglie `name` da `[agent_user]` (o si lascia
`name = ""`) e si riavvia:

```bash
sudo systemctl stop devloop
sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
sudo systemctl start devloop
```

Gli agent tornano a girare come `devloop`, con i login delle CLI di `devloop`, e l'avviso su
`[run].alert_issue` parte di nuovo, una volta.

## git nei worktree come utente degli agent (#500)

I worktree sono di `devloop`, agent e test girano come `devloop-agent`: git li rifiuta
(`detected dubious ownership`) se non sono in `safe.directory`. Dal #500 devloop passa a ogni
turno e a ogni esecuzione dei test, nell'ambiente (`GIT_CONFIG_*`, con `sudo -n -E`),
`safe.directory` per il solo worktree di quel turno, e all'avvio non parte se git, come
`devloop-agent`, rifiuta un worktree di `devloop`. Serve che `sudo` mantenga l'ambiente che
devloop prepara. La soluzione temporanea `/home/devloop-agent/.gitconfig` (di root, con
`safe.directory = …/worktrees/*`) non serve più e va tolta: copre ogni worktree, e nasconderebbe
a `check-host.sh` un `sudo` che non mantiene l'ambiente. A loop fermo, come root, dal checkout
dell'operatore aggiornato come al passo 1 della sezione precedente:

```bash
sudo systemctl stop devloop
sudo rm -f /home/devloop-agent/.gitconfig
sudo bash <checkout>/ops/host/check-host.sh --no-apps
```

`check-host.sh` deve dare `ok: devloop-agent esegue git in … con il suo safe.directory` (con
almeno un worktree in `worktrees`). Poi il pin a mano (`sudo -u devloop -H python3
/home/devloop/ssdlc/scripts/devloop-pinned pin origin/main`) e `sudo systemctl start devloop`;
all'avvio devloop rifà la stessa prova su un worktree di prova. Se git rifiuta il worktree,
`sudo` non mantiene l'ambiente: il file si rimette com'era e si resta sul pin precedente.

## Directory delle CLI con lo sticky bit (#517)

Dal #438 le directory delle CLI di `devloop-agent` erano di root, `755`: le CLI che salvano con un
file temporaneo e un `rename`, o che creano lock, non riuscivano a scrivere. Claude Code non
salvava il token rinnovato (turni falliti con `401`, #507), codex non potrebbe salvare
`auth.json` al primo rinnovo (un `.auth-XXXX` rinominato sopra `auth.json`, con `auth.lock` e
`auth.json.lock`), agy non scriveva alcuni suoi file. Dal #517, decisione dell'operatore:

- `~/.claude`, `~/.codex`, `~/.gemini`, `~/.gemini/config` e `~/.gemini/antigravity-cli` sono
  come la home: di root, del gruppo di `devloop-agent`, `1770`. `devloop-agent` vi crea e
  sostituisce le proprie voci, ma non rinomina né rimuove quelle di root;
- ogni voce sigillata (`AGENT_CLI_SEALED` di `ops/lib.sh`, con in più `~/.codex/plugins`,
  `~/.codex/memories` e, in `~/.gemini/config`, `config.json`, `mcp_config.json` e `projects`)
  che non esiste diventa un segnaposto di root (un file vuoto, `{}` per un `.json`, o una
  directory vuota), che `devloop-agent` non può creare, scrivere, rinominare né rimuovere. In
  `~/.gemini/config`, che prima era `700` di `devloop-agent`, `config.json` abilita i plugin di
  agy e `mcp_config.json` elenca i server MCP che carica: un turno che li scrivesse li darebbe ai
  turni di agy dopo (#438). Vi resta di `devloop-agent` solo `.migrated`;
- le directory possono contenere solo le voci della lista del codice (`CLI_ALLOWED` di
  `devloop/agentuser.py`, `AGENT_CLI_ALLOWED` di `ops/lib.sh`), oltre a quelle sigillate e alle
  directory delle CLI, di root. devloop lo verifica all'avvio e prima di ogni turno, come
  `devloop-agent`: una voce sconosciuta rifiuta il turno con un'escalation `configuration` che la
  nomina ([qui sopra](#una-voce-sconosciuta-in-una-directory-delle-cli)). L'overlay può solo
  togliere voci dalla lista (`[agent_user] cli_denied`);
- le memorie che agy rilegge fra un turno e l'altro (`brain`, `implicit`, `builtin`,
  `conversation_summaries.db*` e `jetbox_summaries_proto.pb*`) devloop le rimuove prima di ogni
  turno di agy, che non ha un interruttore noto, e i turni di agy girano uno alla volta anche
  con le azioni in parallelo. Le memorie di codex (`memories_1.sqlite*`) sono spente: il
  `~/.codex/config.toml` sigillato imposta `[features] memories = false` in modo esplicito
  (codex 0.169.0 le ha già spente per default, `codex features list`: `memories  stable  false`,
  ma un cambio del default non deve riaccenderle). `setup-agent-user.sh` scrive la riga;
  devloop all'avvio e `check-host.sh` rifiutano un `config.toml` senza di essa, con
  `memories = true` o con un profilo che le riaccende. I turni di codex non svuotano nulla e
  restano in parallelo; la memoria automatica di Claude Code resta spenta (#438);
- il token di lunga durata di claude di #507 (`[claude_token]`) è tolto: una configurazione che
  nomina ancora la tabella ferma devloop all'avvio.

### Passo sull'host

A loop fermo, dopo il merge e prima del pin, come root dal checkout dell'operatore aggiornato
come al passo 2 di [File delle CLI di root sull'utente degli
agent](#file-delle-cli-di-root-sullutente-degli-agent-438):

1. fermare il loop: `sudo systemctl stop devloop`;
2. se è stato attivato il token di #507: togliere la tabella `[claude_token]` dall'overlay
   (`/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml`), rimuovere il file
   (`sudo -u devloop -H rm /home/devloop/.ghapps/claude.<data>.oauth-token`) e revocare il token
   su claude.ai, dalle impostazioni dell'account dove sono elencate le autorizzazioni di Claude
   Code. Se il login di `devloop-agent` era stato tolto, rifarlo dopo il passo 4, in una sessione
   interattiva di `devloop-agent` (`sudo -iu devloop-agent`): ora la CLI lo salva da sé;
3. rileggere, come root, la configurazione di agy che lo script sta per sigillare con il
   contenuto che ha: finora `devloop-agent`, quindi ogni turno, poteva scriverla.

   ```bash
   sudo ls -la --time-style=full-iso /home/devloop-agent/.gemini/config \
       /home/devloop-agent/.gemini/config/projects
   sudo cat /home/devloop-agent/.gemini/config/config.json \
       /home/devloop-agent/.gemini/config/mcp_config.json
   ```

   `mcp_config.json` non deve elencare server MCP che l'operatore non ha messo, `config.json` solo
   i plugin voluti (oggi `{"plugins": {"swarm": {"enabled": true}}}`), `projects` solo i progetti
   di agy (`default-cli-project.json`). Ciò che non torna si toglie prima del passo 4, come root.
   Le date di modifica dicono anche se agy li riscrive a ogni avvio: se coincidono con l'ultimo
   turno di agy, il primo turno di agy dopo il pin va seguito come al passo 6;
4. rieseguire lo script dell'utente degli agent, prima in prova:

   ```bash
   sudo bash <checkout>/ops/host/setup-agent-user.sh --dry-run
   sudo bash <checkout>/ops/host/setup-agent-user.sh
   ```

   Rende le cinque directory `1770`, di root e del gruppo di `devloop-agent` (in `~/.claude` e
   `~/.codex`, che hanno l'ACL di `devloop` di una versione precedente, imposta anche
   `group::rwx`: con un'ACL `chmod` cambia solo la maschera), crea i segnaposto
   di root delle voci sigillate che mancano, rende di root `~/.codex/plugins` e `config.json`,
   `mcp_config.json` e `projects` di `~/.gemini/config` (oggi di `devloop-agent`), aggiunge
   `[features] memories = false` a `~/.codex/config.toml` (nella tabella `[features]` se c'è,
   altrimenti in una nuova in fondo; la prova la mostra con `scriverebbe`), e segnala come
   `da fare a mano` ogni voce che non è nella lista. Se segnala da fare a mano anche
   `config.toml` (un valore diverso di `memories`, un `[features]` che non si estende, un link),
   la riga va messa a mano, come root, prima del passo 5. Una voce
   segnalata si rimuove come `devloop-agent` (per esempio
   `sudo -u devloop-agent rm -r /home/devloop-agent/.codex/<voce>`), o si aggiunge alla lista
   con una PR, come [qui sopra](#una-voce-sconosciuta-in-una-directory-delle-cli);
5. verificare, come root: `sudo bash <checkout>/ops/host/check-host.sh --no-apps`,
   nessun errore nel passo `File delle CLI di devloop-agent` (le directory `1770 root`, scrivibili
   e con lo sticky bit; le voci sigillate di root; le directory con le sole voci della lista;
   `ok: …/.codex/config.toml imposta [features] memories = false`) né nel passo `CLI degli
   agent`. `codex features list`, come `devloop-agent`, deve dare `memories  stable  false`;
6. il pin a mano (`sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned pin
   origin/main`) e `sudo systemctl start devloop`. All'avvio devloop rifà le stesse verifiche.
   Al primo turno di agy, controllare che non fallisca scrivendo in `~/.gemini/config`
   (`permission denied` su `config.json`, `mcp_config.json` o `projects` nel log del turno o in
   `~/.gemini/antigravity-cli/cli.log`). Se agy deve riscriverne uno a ogni avvio, il turno
   fallisce chiuso: si torna indietro come qui sotto e lo si segnala sull'issue, per una forma
   più stretta che regga (un controllo del contenuto atteso, come per `bin/agentapi` nel #494).

**Rollback.** La copia di prima rifiuta di partire con le directory delle CLI scrivibili da
`devloop-agent`. Per tornare al pin precedente, a loop fermo, si richiudono come root
(`chown root:root` e `chmod 755` su `~/.claude`, `~/.codex`, `~/.gemini`, `~/.gemini/config` e
`~/.gemini/antigravity-cli` di `devloop-agent`), poi il pin a mano; i segnaposto restano, e il
rinnovo dei login torna quello rotto del #438.

## Dati di ssdlc nei prompt

Con l'ADR 0006, R4, i prompt di `devloop/prompts/` non contengono più il testo di ssdlc: le
istruzioni da leggere (`AGENTS.md`, la sezione "Developing SSDLC" del README), il comando di un
solo modulo di test e le regole sugli ADR del preflight stanno nella tabella `[prompts]` del file
di progetto ([docs/devloop/reference.md](../../docs/devloop/reference.md#project-data-in-the-prompts)).
Senza la tabella la copia di R4 parte, ma i prompt perdono quelle frasi; con la tabella la copia
di R3 non parte (chiave sconosciuta). Il file di progetto sull'host e la copia fissata cambiano
quindi insieme, a loop fermo. Sono passi dell'operatore, dopo il merge della PR di R4.

Il pin della copia di R4 non passa da `scripts/devloop-pinned`: il launcher esegue la copia
fissata, che carica la configurazione con il file di progetto prima di aggiornare il pin, e la
copia di prima rifiuta `[prompts]` (`project file: unknown key 'prompts'`). Il pin si fa una
volta con il codice di R4, da un checkout del suo commit, passando file di progetto e overlay.
I pin successivi tornano al launcher.

Se l'host non ha ancora fatto la migrazione di R3, basta quella della sezione precedente con
l'esempio di R4: il passo 3 copia anche `[prompts]`, e il passo 5 confronta anche i prompt resi.
Il passo 6, però, non usa `devloop-pinned`: il pin si fa come al passo 5 qui sotto, come utente
`devloop` e con un checkout di R4 del suo clone (`git -C /home/devloop/ssdlc worktree add
--detach <tmp>/r4 origin/main`, dopo `git -C /home/devloop/ssdlc fetch origin`; il
checkout di root in `<tmp>/r3` non è di `devloop`), poi `sudo systemctl start devloop`.
Per il rollback, come qui sotto, prima si toglie `[prompts]` (con `[prompts.adr]`) dal file di
progetto, poi si fa il pin della copia di prima.
Altrimenti, come utente `devloop`, dal clone:

1. **Quando.** L'hash del file di progetto cambia: le approvazioni delle PR aperte decadono.
   Meglio con la coda vuota. Fermare il loop (`sudo systemctl stop devloop`): una copia di R3 in
   corso rifiuterebbe il file nuovo a ogni rilettura.
2. **Copia del file di progetto di prima**, per il confronto e il rollback:

   ```bash
   cd ~/ssdlc && git fetch origin
   cp -p .ssdlc/devloop/project.toml .ssdlc/devloop/project.toml.prima-r4
   ```

3. **La tabella `[prompts]`** (con `[prompts.adr]`) dell'esempio di R4 su `origin/main`
   (`git show origin/main:ops/host/devloop/project.toml`) va aggiunta al file di progetto
   sull'host. Se il file sull'host è ancora l'esempio di R3 senza modifiche, si può copiare
   l'esempio intero come al passo 3 della sezione precedente.
4. **Verifica dell'equivalenza**, con la copia fissata di R3 e un checkout del commit di R4:

   ```bash
   git worktree add --detach <tmp>/r4 origin/main
   python3 <tmp>/r4/ops/host/devloop/check-equivalence.py \
       --before .ssdlc/devloop/current --before-local .ssdlc/devloop/config.local.toml \
       --before-project .ssdlc/devloop/project.toml.prima-r4 \
       --after <tmp>/r4 --after-local .ssdlc/devloop/config.local.toml \
       --after-project .ssdlc/devloop/project.toml
   ```

   Lascia fuori, dichiarandoli, l'hash del file di progetto e i valori di `[prompts]`, che prima
   di R4 erano testo dei modelli: al loro posto confronta i prompt resi, che devono essere
   identici. Esce con 0 ed `equivalent: …`; altrimenti il pin non va fatto. Il checkout
   `<tmp>/r4` resta fino alla fine del passo 5.
5. **Pin con il codice di R4**, dal clone e con il checkout del passo 4 (non con
   `devloop-pinned`, che eseguirebbe la copia di R3):

   ```bash
   cd /home/devloop/ssdlc
   PYTHONPATH=<tmp>/r4 python3 -P -m devloop \
       --project-config /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       --local-config /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml pin origin/main
   git worktree remove <tmp>/r4
   sudo systemctl start devloop
   ```

   Se il pin fallisce (`pin failed, the pinned copy is unchanged`), `current` è ancora la copia
   di R3: prima di avviare il loop si rimette il file di progetto di prima (rollback qui sotto).

**Rollback.** Prima il file di progetto di prima, poi il pin della copia di R3, nell'ordine: la
copia di R4 accetta il file senza `[prompts]`, mentre quella di R3 rifiuta il file con
`[prompts]`, e il pin la verifica con il file di progetto dell'host.

```bash
sudo systemctl stop devloop
cd /home/devloop/ssdlc
cp -p .ssdlc/devloop/project.toml.prima-r4 .ssdlc/devloop/project.toml
python3 scripts/devloop-pinned pin <sha12>
sudo systemctl start devloop
```

`<sha12>` è la copia di R3 (`pinned-<sha12>` nello `state_dir`).

## Test di ssdlc nel file di progetto

Con l'ADR 0006, R5, le regole con cui devloop sceglie i moduli di test di `local_tests =
"changed"` (`ssdlc_<nome>.py` → `test_<nome>*.py`, `devloop/` → `test_devloop*.py`) e il formato
dei log della CI (le righe di `scripts/run-tests.py`) non stanno più nel codice: sono la tabella
`[tests]` del file di progetto
([docs/devloop/reference.md](../../docs/devloop/reference.md#local-tests)). Le due copie non
accettano lo stesso file:

- la copia di R5 **senza** `[tests]` parte, ma `local_tests = "changed"` vale `"full"` (ogni
  turno di scrittura esegue l'intera suite) e `ci_rerun_unrelated` è spento;
- la copia di prima **con** `[tests]` non parte: la chiave è sconosciuta.

Il file di progetto sull'host e la copia fissata cambiano quindi insieme, a loop fermo.

Il pin della copia di R5 non passa da `scripts/devloop-pinned`: il launcher esegue la copia
fissata, che carica la configurazione con il file di progetto prima di aggiornare il pin, e la
copia di prima rifiuta `[tests]` (`project file: unknown key 'tests'`). Il pin si fa una volta con
il codice di R5, da un checkout del suo commit, passando file di progetto e overlay (passo 5 qui
sotto). I pin successivi tornano al launcher.

Se l'host non ha ancora fatto la migrazione di R3, basta quella di [Migrazione di R3 su un host
attivo](#migrazione-di-r3-su-un-host-attivo) con l'esempio di R5, nel caso "Dopo il merge" (loop
fermo): la copia di prima non accetterebbe il file nuovo a un riavvio. Il passo 6, però, non usa
`devloop-pinned`: il pin si fa come al passo 5 qui sotto, come utente `devloop` e con un checkout
di R5 del suo clone, poi `sudo systemctl start devloop`. Per il rollback, come qui sotto, prima si
tolgono dal file di progetto le tabelle che la copia di prima non conosce (`[tests]` con
`[tests.dir_modules]`, e `[prompts]` con `[prompts.adr]` se è anteriore a R4), poi si fa il pin
della copia di prima. Altrimenti, dopo il
merge della PR di R5, **come root** con il checkout dell'operatore, come per R3:

1. **Fermare il loop**: `sudo systemctl stop devloop`. Una copia di prima in corso rifiuterebbe
   il file nuovo a ogni rilettura, e un pin automatico di R5 con il file vecchio passerebbe a
   `"full"`.
2. **Il checkout aggiornato** e la **copia del file di progetto di prima**, per il confronto e il
   rollback:

   ```bash
   cd <checkout> && git fetch origin
   git worktree add --detach <tmp>/r5 origin/main
   install -o devloop -m 600 /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       /home/devloop/ssdlc/.ssdlc/devloop/project.toml.prima-r5
   ```

3. **La tabella `[tests]`** (con `[tests.dir_modules]`) di
   `<tmp>/r5/ops/host/devloop/project.toml` va aggiunta al file di progetto sull'host, come
   `devloop`: `sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/project.toml`.
   Se il file sull'host è ancora l'esempio di R3 senza modifiche, si può copiare l'esempio intero
   come al passo 3 della migrazione di R3.
4. **Verifica dell'equivalenza**: prima la copia fissata in uso con il file di progetto di prima,
   dopo il checkout aggiornato con quello nuovo, lo stesso overlay sui due lati:

   ```bash
   python3 <tmp>/r5/ops/host/devloop/check-equivalence.py \
       --before /home/devloop/ssdlc/.ssdlc/devloop/current \
       --before-local /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml \
       --before-project /home/devloop/ssdlc/.ssdlc/devloop/project.toml.prima-r5 \
       --after <tmp>/r5 \
       --after-local /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml \
       --after-project /home/devloop/ssdlc/.ssdlc/devloop/project.toml
   ```

   Per la copia di prima, che aveva le regole nel codice, i valori di `tests` sono quelli che il
   suo codice applicava, e i moduli li sceglie il suo codice: per ogni file del checkout
   aggiornato devono essere gli stessi. I codici di uscita sono quelli della migrazione di R3. Con
   `[tests]` mancante o diversa le righe dicono `local_tests: before changed, after full` o
   `config tests.…`.
5. **Pin con il codice di R5**, non con `devloop-pinned`, che eseguirebbe la copia di prima. Il
   pin gira come `devloop`, dal suo clone e con un checkout di R5 suo: il checkout di root in
   `<tmp>/r5` non è di `devloop`. Come utente `devloop` (`sudo -u devloop -i`):

   ```bash
   cd /home/devloop/ssdlc && git fetch origin
   git worktree add --detach <tmp>/r5-pin origin/main
   git -C <tmp>/r5-pin rev-parse HEAD
   PYTHONPATH=<tmp>/r5-pin python3 -P -m devloop \
       --project-config /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       --local-config /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml pin origin/main
   git worktree remove <tmp>/r5-pin
   ```

   L'hash stampato da `rev-parse` deve essere quello del checkout verificato al passo 4
   (`git -C <tmp>/r5 rev-parse HEAD`, come root): se `origin/main` è andato avanti, si
   rifà il passo 4 sul commit nuovo prima del pin. Solo se il pin riesce, di nuovo come root:
   `sudo systemctl start devloop`. Se il pin fallisce (`pin failed, the pinned copy is
   unchanged`), `current` è ancora la copia di prima: prima di avviare il loop si rimette il file
   di progetto di prima (rollback qui sotto, senza il pin).
6. **Pulizia**: `git -C <checkout> worktree remove <tmp>/r5`. La copia
   `project.toml.prima-r5` si cancella quando la copia di R5 gira.

L'hash del file di progetto cambia ed entra nella versione della policy: le approvazioni delle PR
aperte decadono. Meglio con la coda vuota.

**Rollback.** Prima il file di progetto di prima, poi il pin della copia di prima, nell'ordine: la
copia di R5 accetta il file senza `[tests]`, mentre quella di prima rifiuta il file con `[tests]`,
e il pin la verifica con il file di progetto dell'host. Come utente `devloop`, con loop fermo
(`sudo systemctl stop devloop`, come root):

```bash
cd /home/devloop/ssdlc
cp -p .ssdlc/devloop/project.toml.prima-r5 .ssdlc/devloop/project.toml
python3 scripts/devloop-pinned pin <sha12>
```

Poi, come root, `sudo systemctl start devloop`. `<sha12>` è la copia di prima (`pinned-<sha12>`
nello `state_dir`).

## Identità di ssdlc nell'overlay

Con l'ADR 0006, R6, `devloop/config.toml` non ha più `repo`, `trusted_users` né `[apps]`: il
repository gestito, gli utenti fidati e l'insieme di app del progetto sono dell'operatore,
nell'overlay del suo `state_dir`
([docs/devloop/reference.md](../../docs/devloop/reference.md#identities-of-a-project)). Gli
stessi valori che `config.toml` aveva stanno in [`devloop/overlay.toml`](devloop/overlay.toml). Senza
`repo` e `trusted_users` nell'overlay la copia di R6 non parte, e il suo pin fallisce lasciando la
copia di prima (`pin failed, the pinned copy is unchanged`).

La copia di prima accetta già queste chiavi nell'overlay, e con gli stessi valori la
configurazione effettiva e la versione della policy non cambiano: l'overlay si aggiorna **prima**
del pin della copia di R6, anche a loop avviato (la rilettura trova gli stessi valori). Come
utente `devloop`, dal clone:

1. **Le chiavi nell'overlay.** `repo`, `trusted_users` e le tabelle `[apps]` (con `key_dir`) di
   `devloop/overlay.toml` della testa della PR di R6, o di `origin/main` dopo il merge
   (`git show origin/main:ops/host/devloop/overlay.toml`), vanno aggiunte a
   `.ssdlc/devloop/config.local.toml`. Una chiave che l'overlay ha già resta com'è.
2. **Verifica dell'equivalenza**, con la copia fissata e un checkout del commit di R6:

   ```bash
   cd ~/ssdlc && git fetch origin
   git worktree add --detach <tmp>/r6 origin/main
   python3 -B <tmp>/r6/ops/host/devloop/check-equivalence.py \
       --before .ssdlc/devloop/current --before-local .ssdlc/devloop/config.local.toml \
       --before-project .ssdlc/devloop/project.toml \
       --after <tmp>/r6 --after-local .ssdlc/devloop/config.local.toml \
       --after-project .ssdlc/devloop/project.toml
   git worktree remove <tmp>/r6
   ```

   Esce con 0 ed `equivalent: …`; con 2 (`trusted_users` o `repo` nel messaggio) all'overlay
   manca una chiave del passo 1, e il pin non va fatto.
3. **Pin della copia di R6**, come ogni pin: dopo un merge con `[pin] auto`, oppure a mano
   (`python3 scripts/devloop-pinned pin origin/main`, poi stop e avvio del loop). Il pin la
   verifica con l'overlay del passo 1. `python3 scripts/devloop-pinned apps` nomina per prima
   cosa il repository e la `key_dir` del progetto (`apps of brushtyler/ssdlc, keys in …`).
4. **Token.** Dal pin della copia di R6, `python3 scripts/agent-token.py` passa da `devloop token`
   della copia fissata, con `repo` e `[apps]` dell'overlay; prima, la copia fissata non ha il
   sottocomando `token`. Il supervisore, dal suo clone aggiornato, aggiunge
   `--state-dir /home/devloop/ssdlc/.ssdlc/devloop` ai comandi di `scripts/supervisor-token.py`:
   ne legge l'overlay come legge `run.log`, senza segreti.

**Rollback.** Il pin della copia di prima (`python3 scripts/devloop-pinned pin <sha12>`) basta:
accetta le stesse chiavi nell'overlay, che possono restare.

## Chiavi per ruolo su un host attivo

Con #499 `devloop/config.toml` nomina gli agent per ruolo (ADR 0005, P5-3, P5-5, D8):
`claude-implementer`, che firma con l'app `implementer`, `codex-reviewer`, `agy-reviewer` e,
ultimo del pool, `claude-reviewer` con Sonnet 5.5, che sostituisce agy quando agy non è
disponibile. Le chiavi `claude`, `codex` e `agy` non ci sono più
([docs/devloop/reference.md](../../docs/devloop/reference.md#the-implementer-app-and-the-keys-by-role)).
L'overlay di ssdlc ha ancora le tabelle `[agents.claude]`, `[agents.codex]` e `[agents.agy]`
(con `provider` e i comandi di agy) e `preflight = "codex"`: con la copia di #499 devloop si
ferma all'avvio e dice cosa rinominare (`agents.agy: the agents have keys by role: rename
[agents.agy] of the local overlay to [agents.agy-reviewer] …`, `preflight: unknown agent 'codex':
the agents have keys by role, use 'codex-reviewer' …`). La copia di prima, al contrario, non
accetta l'overlay rinominato: le tabelle nuove non hanno `kind`. Quindi il passo si fa **a loop
fermo**, tra il merge e il pin, e il pin si fa **con il codice nuovo**, dal clone aggiornato,
come per R3: `devloop-pinned pin` eseguirebbe la copia in uso, che non legge più l'overlay.

devloop mergia la PR di #499 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano dopo il passo
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Prima

- **Coda vuota** (ADR 0005, D10): nessuna PR di devloop aperta e nessuna azione in corso. Con una
  PR aperta il cui marker nomina `claude`, `codex` o `agy`, la copia nuova si ferma all'avvio.
  `sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned status` non deve
  elencare PR di devloop.
- **La chiave dell'app implementer** nella `key_dir` di `devloop`: da ora `claude-implementer`
  firma commit, push, PR e record dei fix con `brushtyler-devloop-implementer`, e devloop ne
  legge la chiave. Deve esserci, con mode 600:

  ```bash
  sudo -u devloop -H ls -l /home/devloop/.ghapps/ | grep brushtyler-devloop-implementer
  ```

- **Il supervisore.** Se l'overlay ha `roles.supervisor = "claude"` (una chiave di agent), la
  copia nuova si ferma (`roles.supervisor: unknown agent 'claude'`): una chiave con un ruolo non
  è mai il supervisore. Prima va attivata l'app del supervisore, la tabella `[roles.supervisor]`
  ([docs/devloop/reference.md](../../docs/devloop/reference.md#the-supervisor-app)), che è una
  decisione dell'operatore a sé. Con la tabella, o senza supervisore, non serve altro.

### Comandi

Come root, con i percorsi dell'installazione attuale: `state_dir`
`/home/devloop/ssdlc/.ssdlc/devloop`, clone di devloop `/home/devloop/ssdlc`.

1. **Loop fermo**, dopo il merge della PR di #499:

   ```bash
   sudo systemctl stop devloop
   ```

2. **Copia dell'overlay di prima e commit della copia in uso**, per il rollback, una volta sola:
   se ci sono già, sono quelli di prima e non vanno sovrascritti. Il commit va salvato **prima
   del pin** del passo 6: dopo, `current` indica la copia nuova.

   ```bash
   test -e /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml.prima-499 || \
       install -o devloop -m 600 /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml \
           /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml.prima-499
   test -s /home/devloop/ssdlc/.ssdlc/devloop/commit.prima-499 || \
       python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["commit"])' \
           /home/devloop/ssdlc/.ssdlc/devloop/current/pin.json \
           > /home/devloop/ssdlc/.ssdlc/devloop/commit.prima-499
   cat /home/devloop/ssdlc/.ssdlc/devloop/commit.prima-499
   ```

   `cat` deve stampare un commit di 40 cifre esadecimali, quello del `pin.json` della copia in
   uso (`readlink /home/devloop/ssdlc/.ssdlc/devloop/current` dà `pinned-` e le sue prime 12
   cifre). Se non lo stampa, il file va tolto e il passo ripetuto, prima di andare avanti.

3. **L'overlay**, modificato come `devloop`, perché resti suo:

   ```bash
   sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
   ```

   - `[agents.claude]` diventa `[agents.claude-implementer]`, `[agents.codex]` diventa
     `[agents.codex-reviewer]`, `[agents.agy]` diventa `[agents.agy-reviewer]`: si rinomina solo
     l'intestazione, le chiavi della tabella (`provider`, `fallback_models`, `write_commands`,
     `review_commands`, …) restano come sono. Una chiave che `config.toml` ha già con lo stesso
     valore si può togliere;
   - `preflight = "codex"` diventa `preflight = "codex-reviewer"`: stessa app (`codex-agent`) e
     stesso modello di prima;
   - ogni altro valore che nomina `claude`, `codex` o `agy` passa alla chiave per ruolo:
     `conclave` (chiavi di reviewer, mai `claude-implementer`), `[roles]` `implementer` e
     `reviewers` (si possono togliere: `config.toml` ha già i valori nuovi), le tabelle
     `[budget.usage.*]`;
   - in `[review_policy]`: `advisory_reviewer = "claude-reviewer"` (la revisione consultiva di
     #369) e `provider_quorum = true`, senza il quale `claude-reviewer` non rivede mai il codice
     di `claude-implementer`. Un `findings_reviewer = "claude-reviewer"` va tolto: ora
     `claude-reviewer` è nel pool, e un reviewer di soli finding fuori dal pool non lo è. Per
     tenerlo serve una chiave in più fuori dal pool, come `claude-findings` con Sonnet, con una
     GitHub App sua (`docs/devloop/reference.md`, "Findings-only reviewer").

   Poi nessuna riga deve nominare le chiavi di prima; il comando non stampa nulla:

   ```bash
   grep -nE '^\[(agents|budget\.usage)\.(claude|codex|agy)\]|"(claude|codex|agy)"' \
       /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
   ```

   Le tabelle `[apps.claude]`, `[apps.codex]` e `[apps.agy]` restano: sono le app dei reviewer.

4. **Clone di devloop** su `origin/main`, come `devloop`, **prima** del pin:

   ```bash
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach origin/main
   sudo -u devloop -H git -C /home/devloop/ssdlc status --short
   ```

   Se il checkout fallisce, o `status --short` stampa qualcosa, il clone ha modifiche locali: vanno
   capite prima di andare avanti.
5. **Verifica** con il codice nuovo, dal clone: carica la configurazione con l'overlay e il file
   di progetto e controlla ogni app, quella dell'implementer compresa.

   ```bash
   cd /home/devloop/ssdlc && sudo -u devloop -H python3 -m devloop \
       --project-config /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       --local-config /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml apps
   ```

   `devloop: invalid config: …` nomina la chiave da correggere (passo 3); `implementer` deve
   comparire tra le app, con la sua installazione.
6. **Pin con il codice nuovo e avvio**:

   ```bash
   cd /home/devloop/ssdlc && sudo -u devloop -H python3 -m devloop \
       --project-config /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       --local-config /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml pin origin/main
   sudo systemctl start devloop
   ```

   Il pin a mano rilascia il blocco del pin automatico. Al primo tick devloop sposta la memoria
   dei modelli non disponibili di `claude`, `codex` e `agy` alle chiavi per ruolo, e lo scrive nel
   log una volta. I pin successivi tornano al launcher.
7. **Pulizia**: `config.local.toml.prima-499` e `commit.prima-499` servono al rollback e restano
   finché può servire; si cancellano insieme quando la copia di #499 gira e il rollback non serve
   più.

Le chiavi rinominate cambiano la versione della policy: con la coda vuota non decade nessuna
approvazione.

**Rollback.** La copia di prima non legge l'overlay rinominato, e quella di #499 non legge
l'overlay di prima: si torna indietro a loop fermo, con l'overlay di prima e il pin fatto dal
codice di prima. Il commit della copia di prima è quello salvato al passo 2 in
`commit.prima-499`: dopo il pin `current` indica la copia di #499, e `readlink` non lo dà più.

```bash
sha=$(cat /home/devloop/ssdlc/.ssdlc/devloop/commit.prima-499) && echo "$sha"
```

Se non stampa il commit di 40 cifre, ci si ferma: senza il commit salvato il rollback non si fa.
Altrimenti, nella stessa shell:

```bash
sudo systemctl stop devloop
install -o devloop -m 600 /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml.prima-499 \
    /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach "$sha"
cd /home/devloop/ssdlc && sudo -u devloop -H python3 -m devloop \
    --project-config /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
    --local-config /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml pin "$sha"
sudo systemctl start devloop
```

Dopo il rollback, con `[pin] auto = true` un merge successivo prova il pin di `origin/main`, che
contiene #499: la verifica della copia fallisce con l'overlay di prima e la copia in uso resta
(`pin failed, the pinned copy is unchanged`). Finché il passo non si riprova conviene `[pin] auto
= false` nell'overlay. La memoria dei modelli già spostata alle chiavi per ruolo non vale per la
copia di prima: quei modelli si riprovano. Il clone torna su `origin/main` quando si riprova il
passo.

**Un altro progetto** sulla stessa installazione fa lo stesso passo prima di fissare un commit
che contiene #499: gli agent di `config.toml` dichiarano le app `implementer`, `claude`, `codex` e
`agy`, e il suo overlay deve avere le loro tabelle `[apps.*]`, con le chiavi nella sua
`key_dir`.

## Il motore SSDLC esce da `main` (ADR 0007, R1, #538)

Con R1 dell'[ADR 0007](../../docs/adr/0007-da-ssdlc-a-devloop.md) il motore SSDLC (l'orchestratore
e i suoi moduli, gli schemi e gli standard, lo script di setup, i suoi test e documenti) esce da
`main`. Resta nella storia e nel tag `ssdlc-engine-final`. Con il motore escono i vincoli che
portava nel file di progetto di ssdlc: i suoi percorsi sensibili, la lista della baseline del
replay gate (`sensitive_path_lists`), il prefisso dei suoi moduli in `[tests]`
(`source_prefixes`) e le sue voci di `[docs.map]`. Il codice di devloop non cambia: le chiavi
tolte sono facoltative, e la copia in uso accetta già il file di progetto nuovo.

I passi sono dell'operatore, nell'ordine. I primi due si fanno **prima del merge** della PR di R1.

1. **Il tag**, dal checkout dell'operatore, con le sue credenziali (devloop non crea tag). Va
   sull'ultimo commit di `main` che contiene il motore, il base della PR di R1: finché la PR non
   è mergiata è `origin/main`, se nel frattempo non è avanzato con altri merge.

   ```bash
   cd <checkout> && git fetch origin
   base=$(git rev-parse origin/main)
   git cat-file -e "$base:orchestrator.py" && echo "contiene il motore: $base"
   git tag -a ssdlc-engine-final "$base" -m "SSDLC engine, frozen (ADR 0007)"
   git push origin ssdlc-engine-final
   ```

   Se la PR è già mergiata, il base è il primo genitore del suo commit di merge
   (`git rev-parse <merge>^1`); `git cat-file -e` deve trovare `orchestrator.py` anche lì.
2. **La CI e il ruleset**, con una PR dell'operatore su `.github/` (devloop non tocca
   `.github/`, `protected_paths`): da `.github/workflows/test.yml` si toglie il job
   `recovery-benchmark` (`Isolated A5 Recovery Benchmark`), che esegue il replay gate del motore,
   e il ruleset di `main` non lo richiede più: lo si applica da
   [`ops/github/ruleset-main.json`](../github/ruleset-main.json) come in
   [ops/README.md](../README.md#3-ruleset-del-branch-principale). Senza questo passo il check
   obbligatorio della PR di R1 fallisce, e dopo il merge resterebbe atteso su ogni PR.
3. **Il file di progetto sull'host**, a loop fermo, dopo il merge e prima del pin del commit di
   R1: la copia di R1 non ha più `schemas/recovery-grader-baseline.json`, e il suo pin fallisce
   (`… is not a file`) finché il file di progetto lo elenca in `sensitive_path_lists`. Come root:

   ```bash
   sudo systemctl stop devloop
   install -o devloop -m 600 /home/devloop/ssdlc/.ssdlc/devloop/project.toml \
       /home/devloop/ssdlc/.ssdlc/devloop/project.toml.prima-r1
   sudo -u devloop -H "${EDITOR:-vi}" /home/devloop/ssdlc/.ssdlc/devloop/project.toml
   ```

   Nel file di progetto, come nell'esempio [`ops/host/devloop/project.toml`](devloop/project.toml):
   `sensitive_paths` perde `schemas/` e i moduli `ssdlc_*.py`; `sensitive_path_lists` si toglie;
   in `[tests]` si toglie `source_prefixes`; in `[docs.map]` si tolgono le voci dei moduli del
   motore, del suo script di setup e di `schemas/`. Se il file sull'host è l'esempio senza
   modifiche locali, si può copiare l'esempio intero come al passo 3 della [migrazione di
   R3](#migrazione-di-r3-su-un-host-attivo).
4. **Il pin a mano** del commit di R1 e il riavvio. Come utente `devloop`
   (`sudo -u devloop -i`): `cd /home/devloop/ssdlc && python3 scripts/devloop-pinned pin
   origin/main`; poi, come root, `sudo systemctl start devloop`. La PR di R1 dichiara il passo
   (`host_step`): con `[pin] auto = true` devloop non fa il pin automatico finché non lo fa
   l'operatore.

L'hash del file di progetto cambia ed entra nella versione della policy: le approvazioni delle PR
aperte decadono. Meglio con la coda vuota.

**Rollback.** Prima il pin della copia di prima, poi il file di progetto di prima, nell'ordine: la
copia di prima accetta il file nuovo, mentre la copia di R1 non parte con il file di prima (la
lista manca). A loop fermo, come utente `devloop`:

```bash
cd /home/devloop/ssdlc
python3 scripts/devloop-pinned pin <sha12>
cp -p .ssdlc/devloop/project.toml.prima-r1 .ssdlc/devloop/project.toml
```

Poi, come root, `sudo systemctl start devloop`. `<sha12>` è la copia di prima (`pinned-<sha12>`
nello `state_dir`). Il tag resta: è solo un nome per un commit della storia.

## Utente del coordinatore (#530)

Il coordinatore ha sull'host **solo lettura**: l'utente `coordinator`, con un sudoers di soli
comandi di lettura e `check-host.sh --read-only` da una copia di root
([ops/README.md](../README.md#10-coordinatore-facoltativo)). Il passo non tocca devloop né la
copia fissata: si fa a loop attivo, quando l'operatore assegna il ruolo, e nessun pin lo aspetta.

Come root, **dal checkout dell'operatore** (`<checkout>`), mai dal clone di devloop:

1. aggiornare il checkout dell'operatore, che deve avere `ops/params.env`:

   ```bash
   git -C <checkout> fetch origin
   git -C <checkout> checkout --detach origin/main
   test -f <checkout>/ops/params.env
   ```

2. installare utente, copia di root e sudoers:

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh
   ```

   La copia va in `/usr/local/lib/devloop-coordinator` (con `PROJECT`,
   `/usr/local/lib/devloop-coordinator-<progetto>`), il sudoers in
   `/etc/sudoers.d/devloop-coordinator` (con `PROJECT`, `-<progetto>`), dopo `visudo -c`; l'ACL
   di solo attraversamento `u:coordinator:--x` sulla home di devloop, per leggere l'overlay dello
   `state_dir`, e l'ACL di sola lettura `u:coordinator:r--` sull'overlay
   (`/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml`), se manca (#554); la `key_dir` della sua app in `/home/coordinator/.ghapps` (con `PROJECT`,
   `~/.ghapps-<progetto>`), 700. Poi la chiave dell'app del coordinatore va lì, 600, proprietario
   `coordinator`, e il coordinatore conia i token con `DEVLOOP_APP_KEY_DIR` impostata a quella
   `key_dir` ([ops/README.md](../README.md#10-coordinatore-facoltativo), "App del coordinatore",
   #549; `setup-coordinator.sh` stampa il comando con i valori dell'installazione);
3. verificare, come root: `sudo bash <checkout>/ops/host/check-host.sh --no-apps`, nessun
   errore nel passo `Coordinatore coordinator`: la `key_dir` (700) con la sola chiave dell'app
   del coordinatore (600), l'ACL `user:coordinator:--x` sulla home di devloop e nessuna sulle sue
   directory private, l'ACL `user:coordinator:r--` sull'overlay e l'overlay leggibile dal
   coordinatore, il sudoers (440, root, uguale a
   quello generato), la copia e le directory sopra di root, ogni file della copia che `coincide`
   con il checkout;
4. verificare **come `coordinator`**, con il suo sudoers: `sudo -n -l` elenca solo i comandi di
   [ops/README.md](../README.md#10-coordinatore-facoltativo), e la verifica in sola lettura non
   avvia nessuna CLI, non esegue `devloop apps` e non scrive nulla:

   ```bash
   sudo -u coordinator -H sudo -n -l
   sudo -u coordinator -H sudo -n /usr/bin/bash /usr/local/lib/devloop-coordinator/host/check-host.sh --read-only
   ```

5. a mano: la CLI dell'agent del coordinatore e il suo login, come `coordinator`. Nessun token
   personale per `gh`: il coordinatore legge con la sua app ([ops/github/tokens.md](../github/tokens.md)).

**Dopo ogni aggiornamento di `ops/`** si rifà il passo 2 dal checkout aggiornato: la copia di root
non segue il checkout, e `check-host.sh` lo segnala (`ATTENZIONE: … è diverso da …: rieseguire
setup-coordinator.sh`).

**Dopo ogni sostituzione dell'overlay** (#554) si rifà il passo 2, poi il passo 3. Un
`install -m 600`, un `cp` o un `rsync` che scrive un file nuovo al posto di
`/home/devloop/ssdlc/.ssdlc/devloop/config.local.toml`, come la copia dalla macchina vecchia di
[Da copiare](#da-copiare), ne toglie le ACL: quella del coordinatore, che lo script rimette solo
se manca, e quella del supervisore, che rimette `setup-supervisor.sh` ([ACL dell'overlay e del
file di progetto](#acl-delloverlay-e-del-file-di-progetto-543), #543).
Senza, `scripts/coordinator-token.py` si ferma con `Permission denied` e `check-host.sh` dà
`ERRORE: manca l'ACL u:coordinator:r-- su …`. Le copie di sicurezza dell'overlay delle altre
sezioni (`install … config.local.toml.prima-…`) sono file nuovi e non toccano l'overlay.

Su un host dove il coordinatore c'è già, il passo 2 dal checkout aggiornato aggiunge l'ACL
sull'overlay se manca, e il passo 3 la verifica. Fino al #554 `check-host.sh` provava le letture
come un altro utente con `/usr/bin/test -r`, che su Ubuntu 26.04 (uutils) ignora le ACL: un
`ERRORE: … legge …: non riuscito` di prima, su un file leggibile con un'ACL, era falso.

Dal #530 anche `check-host.sh` completo, che l'operatore o l'agent dell'host esegue come root,
riporta delle prove delle CLI solo l'esito e il codice di uscita, mai il testo del modello: per
vederlo si ripete la prova a mano, come al passo 5 di [File delle CLI di root sull'utente degli
agent](#file-delle-cli-di-root-sullutente-degli-agent-438).

**Rollback.** Come root, prima il sudoers, poi la copia, le ACL sull'overlay e sulla home di
devloop e l'utente:

```bash
rm /etc/sudoers.d/devloop-coordinator
rm -r /usr/local/lib/devloop-coordinator
setfacl -x u:coordinator /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml
setfacl -x u:coordinator /home/devloop
userdel -r coordinator
```

## Rinomina del repository in devloop (ADR 0007, R3, #540)

Con R2 dell'[ADR 0007](../../docs/adr/0007-da-ssdlc-a-devloop.md) l'operatore rinomina il
repository su GitHub da `brushtyler/ssdlc` a `brushtyler/devloop`, e questo passo porta l'host al
nome nuovo. Si esegue con l'agent dell'host, e la rinomina cade **nel mezzo** del passo. GitHub
reindirizza i vecchi URL di git e dell'API, ma non la ricerca dell'installazione di un'app:
dopo la rinomina `GET /repos/brushtyler/ssdlc/installation`, con il JWT dell'app, risponde
**404** (#559). Fra la rinomina e il cambio di `repo` nell'overlay **devloop non funziona**:
nessuna app conia token, e `devloop pin` fallisce al `tick --dry-run` del suo smoke test (la
copia resta `rejected-<sha12>`). Per questo il loop si ferma e il pin si fa **prima** della
rinomina, e l'overlay cambia subito dopo. **I percorsi sull'host non cambiano** (ADR 0007): il
clone di devloop resta `/home/devloop/ssdlc`, lo `state_dir` `.ssdlc/devloop`, il clone del
supervisore `/home/supervisor/ssdlc`, il checkout dell'operatore `<checkout>`. Cambiano:

- nell'overlay, `repo = "brushtyler/devloop"` e la chiave nuova `repo_aliases =
  ["brushtyler/ssdlc"]`
  ([docs/devloop/reference.md](../../docs/devloop/reference.md#rename-of-the-repository)): con
  l'alias i record del journal, i marker `story` e i link alle decisioni dell'operatore negli
  ADR scritti con il vecchio nome restano validi. Un link con il vecchio nome vale solo se il
  dispatcher trova quel commento per id nel repository configurato, con l'API, e il suo autore è
  in `trusted_users`;
- il remote `origin` dei clone del repository;
- `ops/params.env` del checkout dell'operatore: `REPO=brushtyler/devloop`, e `DEVLOOP_CLONE` e
  `SUPERVISOR_CLONE` scritti per esteso, perché il loro default viene dal nome del repository
  (`/home/devloop/devloop`). `SOURCE_REPO` resta vuoto: ssdlc è la sorgente di sé stesso, e
  `ops/lib.sh` rifiuta un `SOURCE_REPO` uguale a `REPO`. Le installazioni degli altri progetti
  (#515) avranno `SOURCE_REPO=brushtyler/devloop`;
- la descrizione dell'unità systemd (`devloop continuous loop (brushtyler/devloop)`), che
  `setup-devloop.sh` riscrive, e, con `repo_lock_dir`, il file del lock per repository, che
  diventa `brushtyler--devloop.lock`: devloop lo crea al primo avvio, e quello del vecchio nome
  resta senza che nessuno lo tenga.

Il nome del repository non entra nella versione della policy: le approvazioni delle PR aperte
restano valide, e la coda non deve essere vuota.

### Prima

- **La PR di #540 mergiata** su `main`: la copia che conosce `repo_aliases`. La copia di prima
  rifiuta la chiave nell'overlay (chiave sconosciuta) e non parte: per questo il pin del passo 2
  viene **prima** della modifica dell'overlay. La PR dichiara il passo (`host_step`): con `[pin]
  auto = true` devloop non fa il pin automatico finché non lo fa l'operatore
  ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).
- **Il repository ancora `brushtyler/ssdlc`**: R2 non è fatto, e
  `gh api repos/brushtyler/ssdlc --jq .full_name` stampa `brushtyler/ssdlc` (dopo la rinomina,
  per il reindirizzamento, stamperebbe il nome nuovo). Se il repository è già stato rinominato,
  il pin del passo 2 fallisce: l'operatore riporta il nome a `ssdlc` e si comincia dal passo 1.
- **L'operatore presente** per la rinomina del passo 3: da lì al passo 5 nessuna app conia
  token, e la finestra deve restare breve.

### Comandi

Come root.

1. **Fermare il loop** e il coordinatore, se c'è: durante la finestra niente deve coniare token
   di app.

   ```bash
   sudo systemctl stop devloop
   systemctl is-active devloop        # "inactive"
   ```

   Se c'è il coordinatore (`id coordinator`), l'operatore ne chiude la sessione
   (`sudo -u coordinator -H tmux kill-session -t =devloop-coordinator`). Lo stesso vale per la
   sessione del supervisore, che conia token con la sua app. Ripartono al passo 9.

2. **Clone di devloop e pin** della copia di #540, con l'overlay ancora di prima, che anche la
   copia nuova accetta. Il pin si fa **prima della rinomina**, finché la ricerca
   dell'installazione delle app con il vecchio nome funziona, e con essa il `tick --dry-run`
   dello smoke test:

   ```bash
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach origin/main
   sudo -u devloop -H git -C /home/devloop/ssdlc status --short
   sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned pin origin/main
   ```

   `status --short` non deve stampare nulla. Il pin finisce con `pinned …` e il link `current`
   sulla copia nuova. Se il pin fallisce non si rinomina: il repository ha ancora il vecchio
   nome, e il loop riparte sulla copia di prima, con l'avvio del passo 9.

3. **R2, la rinomina** (passo dell'operatore): nelle impostazioni del repository su GitHub,
   `ssdlc` diventa `devloop`. Poi la verifica:

   ```bash
   gh api repos/brushtyler/devloop --jq .full_name     # brushtyler/devloop
   ```

   Da qui al passo 5 le app non coniano token: i passi seguenti si fanno **subito**.

4. **I remote dei clone**, ciascuno come il suo utente, perché resti suo. Il clone di devloop e
   quello del supervisore sono in HTTPS (`setup-devloop.sh`, `setup-supervisor.sh`):

   ```bash
   sudo -u devloop -H git -C /home/devloop/ssdlc remote set-url origin https://github.com/brushtyler/devloop.git
   sudo -u supervisor -H git -C /home/supervisor/ssdlc remote set-url origin https://github.com/brushtyler/devloop.git
   git -C <checkout> remote get-url origin
   ```

   Il checkout dell'operatore mantiene la forma che ha: con `https://…` lo stesso comando, con
   `git@github.com:brushtyler/ssdlc.git`
   `git -C <checkout> remote set-url origin git@github.com:brushtyler/devloop.git`. I
   worktree di devloop condividono il remote del clone. Un altro clone dell'host che nomina
   ancora il vecchio nome, nelle home o accanto al checkout dell'operatore (`<checkout>/../*`),
   compare qui, e si aggiorna allo stesso modo, come il suo utente:

   ```bash
   grep -lE 'github\.com[:/]brushtyler/ssdlc(\.git)?$' /home/*/*/.git/config <checkout>/../*/.git/config
   ```

   Il comando non stampa più nulla quando ogni clone è aggiornato. Poi la lettura dal nome
   nuovo, che deve riuscire:

   ```bash
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u supervisor -H git -C /home/supervisor/ssdlc fetch origin
   git -C <checkout> fetch origin
   ```

5. **L'overlay**: una copia di prima, poi `repo` con il nome nuovo e `repo_aliases` subito
   sotto. Il file si riscrive al suo posto (`cat … >`), così proprietario, modo e ACL (quella
   del coordinatore, #554) restano:

   ```bash
   cd /home/devloop/ssdlc/.ssdlc/devloop
   grep -cx 'repo = "brushtyler/ssdlc"' config.local.toml      # 1
   grep -c '^repo_aliases' config.local.toml                   # 0
   install -o devloop -m 600 config.local.toml config.local.toml.prima-rinomina
   sed 's|^repo = "brushtyler/ssdlc"$|repo = "brushtyler/devloop"\nrepo_aliases = ["brushtyler/ssdlc"]|' \
       config.local.toml > config.local.toml.nuovo
   cat config.local.toml.nuovo > config.local.toml && rm config.local.toml.nuovo
   grep -n '^repo' config.local.toml
   ```

   L'ultimo comando stampa `repo = "brushtyler/devloop"` e `repo_aliases =
   ["brushtyler/ssdlc"]` (con `repo_lock_dir`, anche la sua riga). Se il primo `grep` non dà
   `1`, l'overlay non ha `repo` in quella forma: non si va avanti, e si corregge a mano.

6. **`ops/params.env`** del checkout dell'operatore, portato su `origin/main`:

   ```bash
   git -C <checkout> checkout --detach origin/main
   cd <checkout>/ops
   cp -p params.env params.env.prima-rinomina
   sed -i 's|^REPO=brushtyler/ssdlc$|REPO=brushtyler/devloop|' params.env
   grep -q '^DEVLOOP_CLONE=' params.env || echo 'DEVLOOP_CLONE=/home/devloop/ssdlc' >> params.env
   grep -q '^SUPERVISOR_CLONE=' params.env || echo 'SUPERVISOR_CLONE=/home/supervisor/ssdlc' >> params.env
   grep -nE '^(REPO|SOURCE_REPO|DEVLOOP_CLONE|SUPERVISOR_CLONE)=' params.env
   ```

   L'ultimo comando stampa `REPO=brushtyler/devloop`, `DEVLOOP_CLONE=/home/devloop/ssdlc` e
   `SUPERVISOR_CLONE=/home/supervisor/ssdlc`, e nessun `SOURCE_REPO` non vuoto. Un
   `DEVLOOP_CLONE` o un `SUPERVISOR_CLONE` che c'era già resta com'è, e deve essere uno di questi
   percorsi.

7. **Unità e copie di root**, con i parametri nuovi:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh
   ```

   Il dry run mostra l'unità con `Description=devloop continuous loop (brushtyler/devloop)`, e
   per l'overlay `l'overlay ha repo = "brushtyler/devloop"`; lo script riscrive l'unità e fa
   `systemctl daemon-reload`, senza avviare il servizio. Se c'è il coordinatore (`id
   coordinator`), la sua copia di root ha i parametri di prima: si rifà il passo 2 di [Utente del
   coordinatore](#utente-del-coordinatore-530),
   `sudo bash <checkout>/ops/host/setup-coordinator.sh`.

8. **Verifica**, a loop fermo:

   ```bash
   sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned apps
   sudo bash <checkout>/ops/host/check-host.sh
   sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned tick --dry-run
   ```

   `apps` nomina per prima cosa `apps of brushtyler/devloop, keys in …`, trova ogni app
   installata sul repository e ne conia i token con il nome nuovo. `check-host.sh` non dà
   nessun `ERRORE` (l'unità `coincide`). `tick --dry-run` esce con 0 e pianifica le azioni
   attese, senza `not confirmed by the journal`: i record e i marker scritti con il vecchio nome
   sono del repository. Con un errore, il rollback.

9. **Avvio**:

   ```bash
   sudo systemctl start devloop
   systemctl is-active devloop        # "active"
   ```

   All'avvio il journal di devloop registra il cambio delle chiavi di fiducia `repo` e
   `repo_aliases`, con il valore di prima e quello nuovo. Le sessioni chiuse al passo 1
   ripartono con `ops/host/start-role.sh` (passo dell'operatore). Le copie
   `config.local.toml.prima-rinomina` e `params.env.prima-rinomina` si cancellano quando il loop
   gira con il nome nuovo.

**Rollback.** Se un passo dopo la rinomina fallisce, a loop fermo l'operatore riporta il nome del
repository a `ssdlc` su GitHub, l'overlay torna alla copia `config.local.toml.prima-rinomina` e il
loop riparte sul pin del passo 2, che accetta l'overlay di prima: un altro pin non serve.
L'overlay si riscrive al suo posto, come al passo 5:

```bash
gh api repos/brushtyler/ssdlc --jq .full_name       # brushtyler/ssdlc
cd /home/devloop/ssdlc/.ssdlc/devloop
cat config.local.toml.prima-rinomina > config.local.toml
grep -n '^repo' config.local.toml
cp -p <checkout>/ops/params.env.prima-rinomina <checkout>/ops/params.env
sudo bash <checkout>/ops/host/setup-devloop.sh
sudo -u devloop -H git -C /home/devloop/ssdlc remote set-url origin https://github.com/brushtyler/ssdlc.git
sudo -u supervisor -H git -C /home/supervisor/ssdlc remote set-url origin https://github.com/brushtyler/ssdlc.git
sudo systemctl start devloop
```

`gh api` stampa `brushtyler/ssdlc` solo dopo la rinomina inversa; `grep` stampa `repo =
"brushtyler/ssdlc"` e nessun `repo_aliases`. Un passo non ancora fatto si salta: senza la copia
dell'overlay (passo 5) l'overlay è ancora quello di prima, senza la copia di `params.env` (passo
6) anche `params.env`. Con il coordinatore si rifà anche `setup-coordinator.sh`. Il checkout
dell'operatore torna al remote di prima con
`git -C <checkout> remote set-url origin <url di prima>`.

Se invece il loop ha già girato con il nome nuovo (dopo il passo 9), l'overlay torna al vecchio
nome **con il nome nuovo come alias**, non alla copia di prima: i record scritti nel frattempo
con `brushtyler/devloop` restano validi. La copia di #540 accetta entrambe le forme. Al posto del
`cat` della copia:

```bash
cd /home/devloop/ssdlc/.ssdlc/devloop
sed -e 's|^repo = "brushtyler/devloop"$|repo = "brushtyler/ssdlc"|' \
    -e 's|^repo_aliases = \["brushtyler/ssdlc"\]$|repo_aliases = ["brushtyler/devloop"]|' \
    config.local.toml > config.local.toml.nuovo
cat config.local.toml.nuovo > config.local.toml && rm config.local.toml.nuovo
grep -n '^repo' config.local.toml
```

`grep` stampa `repo = "brushtyler/ssdlc"` e `repo_aliases = ["brushtyler/devloop"]`. I remote con
il vecchio nome funzionano finché GitHub reindirizza, cioè finché nessun altro repository prende
il nome `brushtyler/ssdlc`. Tornare a una copia precedente a #540
(`scripts/devloop-pinned pin <sha12>`) richiede prima di togliere `repo_aliases` dall'overlay,
che quella copia rifiuta; senza l'alias, i record scritti con il nome nuovo non sono più del
repository.

## Percorsi devloop e istanza devloop@devloop (#563)

Con #563 (decisione dell'operatore, [precisazione dell'ADR
0007](../../docs/adr/0007-da-ssdlc-a-devloop.md#precisazione-del-2026-11-23-i-percorsi-sullhost-563))
lo `state_dir` di default di devloop diventa `.devloop`, fuori da `.ssdlc/`, la directory di stato
del vecchio motore SSDLC, e questo host passa all'istanza `devloop@devloop` dell'unità template
(ADR 0006, R8). Cambiano:

| Prima | Dopo |
|---|---|
| clone di devloop `/home/devloop/ssdlc` | `/home/devloop/devloop` (il default con `REPO=brushtyler/devloop`) |
| `state_dir` `/home/devloop/ssdlc/.ssdlc/devloop` | `/home/devloop/devloop/.devloop` |
| clone del supervisore `/home/supervisor/ssdlc` | `/home/supervisor/devloop` (`SUPERVISOR_CLONE` scritto) |
| clone del coordinatore `/home/coordinator/ssdlc` | `/home/coordinator/devloop` |
| `devloop.service` | `devloop@devloop`: `devloop@.service` e la drop-in `devloop@devloop.service.d/project.conf` |
| sudoers `devloop-supervisor`, `devloop-agent`, `devloop-coordinator` | gli stessi con il suffisso `-devloop` |
| casella `/var/lib/devloop-coordination` | `/var/lib/devloop-coordination-devloop` |
| copia di root `/usr/local/lib/devloop-coordinator` | `/usr/local/lib/devloop-coordinator-devloop` |

**Non cambiano:** gli utenti (`devloop`, `devloop-agent`, `supervisor`, `coordinator`), scritti in
`params.env` accanto a `PROJECT=devloop`, quindi nessun utente nuovo e nessun nuovo login delle
CLI; le `key_dir` (`~/.ghapps` di `devloop`, `supervisor` e `coordinator`), scritte in
`params.env`, quindi nessuna chiave si sposta e `apps.key_dir` dell'overlay resta com'è; il
checkout dell'operatore `<checkout>`, che si sposta con la migrazione del coordinatore fuori
da root; il gruppo `devloop-roles`, la directory dei lock e il file di progetto. **Il vecchio
motore non si tocca:** il tag `ssdlc-engine-final` resta com'è, e nessun passo legge o scrive le
directory `.ssdlc/` del vecchio motore negli altri repository. Qui si sposta solo
`.ssdlc/devloop` del clone di devloop, che era lo `state_dir`.

**L'ordine.** Il launcher è quello del clone (`scripts/devloop-pinned`), non della copia fissata:
dal #563 cerca `.devloop`, e si ferma se trova solo `.ssdlc/devloop`. La copia di #563, invece,
ha `.devloop` come `state_dir` di default, e con lo `state_dir` di prima il suo smoke test
rifiuterebbe il file di progetto (`project file: … is not …/.devloop/project.toml`). Per questo:

1. il pin della copia nuova si fa **prima** dello spostamento, con lo `state_dir` di prima, dal
   launcher del clone **non ancora aggiornato**, e con `state_dir = ".ssdlc/devloop"` scritto per
   il tempo del pin in cima all'overlay: la copia di prima e quella nuova lo accettano entrambe
   (la chiave esiste da sempre), e la copia nuova trova il file di progetto dove è;
2. poi lo spostamento, e la riga si toglie: l'overlay torna quello di prima;
3. solo dopo il clone passa a `origin/main`, con il launcher nuovo, che trova `.devloop`.

Il passo si fa con l'agent dell'host, a loop fermo, come root. La PR di #563 lo dichiara
(`host_step`): con `[pin] auto = true` devloop non fa il pin automatico finché non lo fa
l'operatore ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Prima

- **La PR di #563 mergiata** su `main`, e la copia in uso precedente a #563.
- **I fatti dell'host** su cui si basa la procedura (verificati il 2026-11-23): lo `state_dir` è
  sullo stesso filesystem dei clone, quindi ogni spostamento è un `mv` (un rename) che tiene
  proprietari, modi e ACL; il link `current` è relativo (`pinned-<sha12>`); il clone di devloop non
  ha worktree attivi. Si riverificano al passo 2.
- **Nessun percorso nuovo esiste già** e nessun'altra istanza di `devloop@` gira sull'host:

  ```bash
  ls -d /home/devloop/devloop /home/supervisor/devloop /home/coordinator/devloop /var/lib/devloop-coordination-devloop
  ls /etc/systemd/system/ | grep '^devloop'
  ```

  `ls -d` dice `No such file or directory` per tutti e quattro; il secondo stampa solo
  `devloop.service`. Altrimenti ci si ferma e si chiede all'operatore.
- **L'operatore presente** per il riavvio delle sessioni dei ruoli (passo 13).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`), che deve avere `ops/params.env`
(`test -f <checkout>/ops/params.env`). Gli script di `ops/host` girano sempre da lì, mai
dal clone di devloop.

1. **Fermare tutto**: il loop, la sessione del supervisore e quella del coordinatore, con la sua
   sveglia. Durante il fermo nessuno legge la casella né lo `state_dir`.

   ```bash
   systemctl is-enabled devloop > <lavoro>/devloop-563-enabled || true
   systemctl stop devloop
   systemctl is-active devloop        # "inactive"
   sudo -u supervisor -H tmux kill-session -t =devloop-supervisor
   sudo -u coordinator -H tmux kill-session -t =devloop-coordinator
   pgrep -u devloop -af 'm devloop'
   pgrep -u coordinator -af coordinator-wait.sh
   ```

   I due `pgrep` non stampano nulla; una sveglia rimasta si ferma con
   `pkill -u coordinator -f coordinator-wait.sh`. Una sessione che non c'è dà `can't find
   session`: va bene.

2. **Copie di sicurezza e fatti**, in una directory di root:

   ```bash
   install -d -m 700 <lavoro>/devloop-563-prima
   cd <lavoro>/devloop-563-prima
   mv <lavoro>/devloop-563-enabled enabled
   cp -p /etc/systemd/system/devloop.service .
   for f in devloop-supervisor devloop-agent devloop-coordinator; do test -e /etc/sudoers.d/$f && cp -p /etc/sudoers.d/$f sudoers-$f; done
   test -d /usr/local/lib/devloop-coordinator && cp -a /usr/local/lib/devloop-coordinator coordinator-ops
   cp -p <checkout>/ops/params.env params.env
   cp -p /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml config.local.toml
   cp -p /home/devloop-agent/.gemini/antigravity-cli/settings.json agy-settings.json
   readlink /home/devloop/ssdlc/.ssdlc/devloop/current > current
   sudo -u devloop -H git -C /home/devloop/ssdlc rev-parse HEAD > clone-head
   getfacl -p /home/devloop /home/devloop/ssdlc/.ssdlc/devloop /home/devloop/ssdlc/.ssdlc/devloop/config.local.toml /home/devloop/ssdlc/.ssdlc/devloop/project.toml > acl-prima
   cat current
   for c in /home/devloop/ssdlc /home/supervisor/ssdlc /home/coordinator/ssdlc; do echo "$c"; sudo -u "$(stat -c %U "$c")" -H git -C "$c" worktree list; done
   stat -c '%d %n' /home/devloop /home/devloop/ssdlc /home/devloop/ssdlc/.ssdlc/devloop /home/supervisor /home/supervisor/ssdlc /home/coordinator /home/coordinator/ssdlc /var/lib /var/lib/devloop-coordination
   ```

   `cat current` stampa `pinned-<sha12>`, relativo: dopo lo spostamento resta valido. Ogni
   `worktree list` deve stampare solo il clone: un worktree in più si ripara al passo 6. Lo
   `stat` dà lo stesso numero di dispositivo per ogni percorso e la sua directory padre (lo
   `state_dir` e il suo clone, ogni clone e la sua home, la casella e `/var/lib`): un `mv` nello
   stesso filesystem è un rename, che tiene proprietari, modi e ACL. Con un numero diverso ci si
   ferma.

3. **Il pin della copia nuova**, prima dello spostamento, con lo `state_dir` di prima. La riga
   `state_dir` va **in cima** all'overlay (una chiave di primo livello, prima di ogni tabella), e
   il file si riscrive al suo posto (`cat … >`), così proprietario, modo e ACL restano. Il clone
   si aggiorna con `fetch` soltanto: il suo launcher resta quello di prima, che cerca ancora
   `.ssdlc/devloop`.

   ```bash
   cd /home/devloop/ssdlc/.ssdlc/devloop
   grep -c '^state_dir' config.local.toml                       # 0
   printf 'state_dir = ".ssdlc/devloop"\n' | cat - config.local.toml > <lavoro>/devloop-563-prima/overlay-pin
   cat <lavoro>/devloop-563-prima/overlay-pin > config.local.toml
   sudo -u devloop -H git -C /home/devloop/ssdlc fetch origin
   sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned pin origin/main
   readlink /home/devloop/ssdlc/.ssdlc/devloop/current
   grep -x 'state_dir = ".devloop"' /home/devloop/ssdlc/.ssdlc/devloop/current/devloop/config.toml
   ```

   Il pin finisce con `pinned …` e lo smoke test passato; `readlink` stampa il `pinned-<sha12>`
   nuovo e `grep` la riga del default nuovo: la copia nuova è di #563 o successiva. Se il primo
   `grep` non dà `0`, l'overlay ha già uno `state_dir`: ci si ferma e si chiede all'operatore. Se
   il pin fallisce non si sposta nulla: l'overlay torna quello di prima
   (`cat <lavoro>/devloop-563-prima/config.local.toml > config.local.toml`), e il loop riparte con
   `systemctl start devloop` sulla copia di prima, che `current` nomina ancora.

4. **Lo spostamento**, con `mv`. Lo `state_dir` diventa `.devloop` del clone nuovo; `.ssdlc/` del
   clone resta solo se contiene altro, e devloop non la legge.

   ```bash
   mv /home/devloop/ssdlc /home/devloop/devloop
   mv /home/devloop/devloop/.ssdlc/devloop /home/devloop/devloop/.devloop
   rmdir /home/devloop/devloop/.ssdlc || ls -A /home/devloop/devloop/.ssdlc
   mv /home/supervisor/ssdlc /home/supervisor/devloop
   mv /home/coordinator/ssdlc /home/coordinator/devloop
   mv /var/lib/devloop-coordination /var/lib/devloop-coordination-devloop
   ```

   La casella si sposta con i suoi messaggi, `root:devloop-roles` 2770. Le chiavi non si spostano.

5. **Le ACL**, verificate dopo lo spostamento, con `acl-prima` del passo 2:

   ```bash
   getfacl -p /home/devloop /home/devloop/devloop/.devloop /home/devloop/devloop/.devloop/config.local.toml /home/devloop/devloop/.devloop/project.toml
   ```

   Devono esserci, come prima: `user:supervisor:--x` e `user:coordinator:--x` su `/home/devloop`;
   `user:devloop-agent:--x` e `default:user:devloop-agent:---` sullo `state_dir`;
   `user:supervisor:r--`, `user:coordinator:r--` e `user:devloop-agent:---` sull'overlay;
   `user:supervisor:r--` e `user:devloop-agent:---` sul file di progetto. Una voce che manca si
   rimette con gli script del passo 11, che la aggiungono solo se manca.

6. **I worktree di git.** Senza worktree al passo 2 non c'è nulla da fare. Altrimenti, come
   l'utente del clone, `git worktree repair` dal clone nuovo con il percorso nuovo di ogni
   worktree, che ripara i collegamenti nei due sensi; per devloop:

   ```bash
   sudo -u devloop -H git -C /home/devloop/devloop worktree repair /home/devloop/devloop/.devloop/worktrees/*
   sudo -u devloop -H git -C /home/devloop/devloop worktree list
   ```

   `worktree list` mostra i percorsi nuovi, senza `prunable`. Allo stesso modo per un worktree
   del supervisore o del coordinatore, come il loro utente.

7. **Lo `state_dir`**: il link `current`, i percorsi assoluti dei file di stato e la riga del
   passo 3, che si toglie.

   ```bash
   cd /home/devloop/devloop/.devloop
   readlink current
   test -f current/devloop/__main__.py && echo ok
   grep -rlF /home/devloop/ssdlc . --exclude-dir=worktrees --exclude-dir='pinned-*' --exclude-dir='rejected-*' --exclude-dir=logs --exclude-dir=agent-shared --exclude='*.log' --exclude='turn-journal*' --exclude=config.local.toml
   grep -vx 'state_dir = ".ssdlc/devloop"' config.local.toml > <lavoro>/devloop-563-prima/overlay-dopo
   cat <lavoro>/devloop-563-prima/overlay-dopo > config.local.toml
   cmp config.local.toml <lavoro>/devloop-563-prima/config.local.toml && echo uguale
   grep -rlF /home/devloop/ssdlc config.local.toml project.toml
   ```

   `readlink` stampa lo stesso `pinned-<sha12>` del passo 3, relativo, e `test` stampa `ok`. Il
   primo `grep -r` non stampa nulla: i file di stato di devloop (`pin-base.json`, che tiene solo
   il commit, e gli altri `*.json`) non hanno percorsi assoluti. Un file che compare si riporta
   all'operatore e non si corregge a mano. Il journal (`turn-journal*`, una catena di hash) e i
   log tengono i percorsi di prima come storia e non si riscrivono. `cmp` stampa `uguale`: l'overlay
   è quello di prima. L'ultimo `grep` non stampa nulla: l'overlay e il file di progetto non
   nominano il clone (`key_dir` è `/home/devloop/.ghapps`, che non cambia).

8. **Il clone di devloop su `origin/main`**, con il launcher nuovo:

   ```bash
   sudo -u devloop -H git -C /home/devloop/devloop checkout --detach origin/main
   sudo -u devloop -H git -C /home/devloop/devloop status --short
   ```

   `status --short` non stampa nulla (`.devloop/` è ignorata dal `.gitignore` nuovo).

9. **Le CLI dell'utente degli agent.** `trustedWorkspaces` di agy nomina il clone di prima. Il
   file è sigillato (#438): lo riscrive root, al suo posto, così proprietario e modo restano;
   l'utente degli agent non lo scrive. Le cache di agy (`~/.gemini/antigravity-cli/cache/`) e le
   sessioni non si riscrivono.

   ```bash
   f=/home/devloop-agent/.gemini/antigravity-cli/settings.json
   grep -c '/home/devloop/ssdlc' "$f"
   sed -e 's|"/home/devloop/ssdlc/\.ssdlc/devloop\([/"]\)|"/home/devloop/devloop/.devloop\1|g' -e 's|"/home/devloop/ssdlc\([/"]\)|"/home/devloop/devloop\1|g' "$f" > <lavoro>/devloop-563-prima/agy-settings-dopo
   python3 -I -m json.tool <lavoro>/devloop-563-prima/agy-settings-dopo > /dev/null && echo json
   cat <lavoro>/devloop-563-prima/agy-settings-dopo > "$f"
   grep -c '/home/devloop/ssdlc' "$f"
   grep -n '/home/devloop/devloop' "$f"
   stat -c '%U %a' "$f"
   grep -lF /home/devloop/ssdlc /home/devloop-agent/.claude.json /home/devloop-agent/.claude/settings.json /home/devloop-agent/.codex/config.toml /home/devloop-agent/.gemini/settings.json /home/devloop/.codex/config.toml /home/devloop/.claude.json /home/devloop/.claude/settings.json
   ```

   Il primo `grep -c` dà almeno `1`, il secondo `0`; `json` conferma che il file è valido, e
   `grep -n` mostra la voce nuova di `trustedWorkspaces`; `stat` dà il proprietario e il modo di
   prima (`root`, sigillato). L'ultimo `grep` non stampa nomi di file (al più `No such file` per
   un file che non c'è): il 2026-11-23 nessuno di quei file nominava il clone. Un file che compare
   si riscrive allo stesso modo, da root, dopo una copia in `<lavoro>/devloop-563-prima`.

10. **`ops/params.env`** del checkout dell'operatore. Si tolgono i valori che con `PROJECT`
    devono prendere il default (clone di devloop, servizio, sudoers, copia di root, casella,
    `state_dir`) e si scrivono quelli che restano di prima:

    ```bash
    cd <checkout>/ops
    sed -i -E '/^(PROJECT|DEVLOOP_CLONE|SUPERVISOR_CLONE|SERVICE_NAME|SUDOERS_FILE|AGENT_SUDOERS_FILE|COORDINATOR_SUDOERS_FILE|COORDINATOR_OPS_DIR|COORDINATION_DIR|STATE_DIR)=/d' params.env
    cat >> params.env <<'EOF'
    # #563: l'istanza devloop@devloop, con gli utenti, le key_dir e i clone di questo host
    PROJECT=devloop
    DEVLOOP_USER=devloop
    AGENT_USER=devloop-agent
    SUPERVISOR_USER=supervisor
    COORDINATOR_USER=coordinator
    SUPERVISOR_CLONE=/home/supervisor/devloop
    DEVLOOP_KEY_DIR=/home/devloop/.ghapps
    SUPERVISOR_KEY_DIR=/home/supervisor/.ghapps
    COORDINATOR_KEY_DIR=/home/coordinator/.ghapps
    EOF
    grep -nE '^(REPO|SOURCE_REPO|PROJECT|DEVLOOP_CLONE|STATE_DIR)=' params.env
    ```

    L'ultimo comando stampa `REPO=brushtyler/devloop` e `PROJECT=devloop`, nessun `SOURCE_REPO`
    non vuoto, nessun `DEVLOOP_CLONE` né `STATE_DIR`.

11. **Unità, sudoers e copie di prima** si tolgono **prima** degli script: finché ci sono, ogni
    script si ferma (`DEVLOOP_USER 'devloop' è già l'utente devloop di un'altra installazione di
    devloop dell'host`), perché con `PROJECT` non sono più dell'installazione. Le loro copie sono
    in `<lavoro>/devloop-563-prima`. Poi gli script, ciascuno prima con `--dry-run`:

    ```bash
    systemctl disable devloop
    rm /etc/systemd/system/devloop.service
    rm -f /etc/sudoers.d/devloop-supervisor /etc/sudoers.d/devloop-agent /etc/sudoers.d/devloop-coordinator
    rm -rf /usr/local/lib/devloop-coordinator
    systemctl daemon-reload
    sudo bash <checkout>/ops/host/setup-devloop.sh --dry-run
    sudo bash <checkout>/ops/host/setup-devloop.sh
    sudo bash <checkout>/ops/host/setup-agent-user.sh --dry-run
    sudo bash <checkout>/ops/host/setup-agent-user.sh
    sudo bash <checkout>/ops/host/setup-supervisor.sh --dry-run
    sudo bash <checkout>/ops/host/setup-supervisor.sh
    sudo bash <checkout>/ops/host/setup-coordinator.sh --dry-run
    sudo bash <checkout>/ops/host/setup-coordinator.sh
    ```

    Nessuno dei quattro stampa `useradd`: gli utenti esistono (`ok: l'utente devloop esiste`, e
    così gli altri). `setup-devloop.sh` scrive `/etc/systemd/system/devloop@.service` e la
    drop-in `/etc/systemd/system/devloop@devloop.service.d/project.conf`, con `User=devloop`,
    `WorkingDirectory=/home/devloop/devloop`, `ExecStart=/usr/bin/python3
    /home/devloop/devloop/scripts/devloop-pinned run` e il log in
    `/home/devloop/devloop/.devloop/run.log`, e trova clone, `state_dir`, overlay e `key_dir`
    (`ok: …`). `setup-agent-user.sh` scrive `/etc/sudoers.d/devloop-agent-devloop` e trova le ACL
    dello `state_dir`. `setup-supervisor.sh` scrive `/etc/sudoers.d/devloop-supervisor-devloop`,
    con `systemctl … devloop@devloop`, e trova il clone (`… è già un clone di brushtyler/devloop`),
    le ACL dell'overlay e la casella `/var/lib/devloop-coordination-devloop`.
    `setup-coordinator.sh` scrive `/etc/sudoers.d/devloop-coordinator-devloop` e la copia
    `/usr/local/lib/devloop-coordinator-devloop`, e trova la `key_dir` `/home/coordinator/.ghapps`.
    Una `key_dir` con il suffisso `-devloop` vuol dire che `params.env` non è quello del passo 10:
    ci si ferma.

12. **Verifiche**, a loop fermo:

    ```bash
    sudo bash <checkout>/ops/host/check-host.sh
    sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned apps
    sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned status
    sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned tick --dry-run
    sudo -u supervisor -H sh -c 'cd ~/devloop && DEVLOOP_APP_KEY_DIR=/home/supervisor/.ghapps python3 scripts/supervisor-token.py --state-dir /home/devloop/devloop/.devloop --perm issues=read -- gh api repos/brushtyler/devloop --jq .full_name'
    sudo -u coordinator -H sh -c 'cd ~/devloop && DEVLOOP_APP_KEY_DIR=/home/coordinator/.ghapps python3 scripts/coordinator-token.py --state-dir /home/devloop/devloop/.devloop --perm issues=read -- gh api repos/brushtyler/devloop --jq .full_name'
    sudo -u coordinator -H sudo -n -l
    ```

    `check-host.sh` non dà nessun `ERRORE` (l'unità e la drop-in `coincide`, i tre sudoers con il
    suffisso, la casella, il coordinatore e la sua copia); `devloop.service` non è più fra le unità.
    `apps` nomina `apps of brushtyler/devloop, keys in /home/devloop/.ghapps` e trova ogni app. I
    due script dei token stampano `brushtyler/devloop`. `tick --dry-run` esce con 0. `sudo -n -l`
    del coordinatore elenca i comandi con `devloop@devloop` e `/home/devloop/devloop/.devloop`.
    Con un errore, il rollback.

13. **Avvio**, e le sessioni dei ruoli:

    ```bash
    grep -qx enabled <lavoro>/devloop-563-prima/enabled && systemctl enable devloop@devloop
    systemctl start devloop@devloop
    systemctl is-active devloop@devloop      # "active"
    tail -n 20 /home/devloop/devloop/.devloop/run.log
    sudo -u supervisor -H sh -c 'cd ~/.claude/projects && test -d -home-supervisor-ssdlc && test ! -e -home-supervisor-devloop && mv -- -home-supervisor-ssdlc -home-supervisor-devloop'
    ```

    All'avvio il journal di devloop registra il cambio della chiave di fiducia `state_dir`
    (`.ssdlc/devloop` → `.devloop`). L'ultimo comando porta la memoria di Claude Code del
    supervisore al nome del clone nuovo ([Da copiare](#da-copiare)); se la directory non c'è, non
    fa nulla. Poi l'operatore riavvia le sessioni con `ops/host/start-role.sh`, che passa a
    ciascuna i valori nuovi (lo `state_dir`, la casella, la sveglia nella copia nuova):

    ```bash
    sudo bash <checkout>/ops/host/start-role.sh supervisor
    sudo bash <checkout>/ops/host/start-role.sh coordinator
    ```

    Alla prima sessione nella directory nuova una CLI può chiedere di fidarsi della directory:
    l'operatore conferma. `<lavoro>/devloop-563-prima` si cancella quando il loop gira con i percorsi
    nuovi e l'operatore non prevede il rollback.

**Rollback.** A loop fermo (`systemctl stop devloop@devloop`, sessioni chiuse come al passo 1),
come root, l'inverso nell'ordine inverso, dalle copie di `<lavoro>/devloop-563-prima`; un passo non
ancora fatto si salta. Non servono gli script di `ops/`: le copie sono i file di prima.

```bash
cd <lavoro>/devloop-563-prima
systemctl disable devloop@devloop
rm -r /etc/systemd/system/devloop@devloop.service.d
ls -d /etc/systemd/system/devloop@*.service.d 2>/dev/null || rm /etc/systemd/system/devloop@.service
rm -f /etc/sudoers.d/devloop-supervisor-devloop /etc/sudoers.d/devloop-agent-devloop /etc/sudoers.d/devloop-coordinator-devloop
rm -rf /usr/local/lib/devloop-coordinator-devloop
cp -p devloop.service /etc/systemd/system/devloop.service
for f in devloop-supervisor devloop-agent devloop-coordinator; do test -e sudoers-$f && cp -p sudoers-$f /etc/sudoers.d/$f; done
test -d coordinator-ops && cp -a coordinator-ops /usr/local/lib/devloop-coordinator
systemctl daemon-reload
grep -qx enabled enabled && systemctl enable devloop
cp -p params.env <checkout>/ops/params.env
cat agy-settings.json > /home/devloop-agent/.gemini/antigravity-cli/settings.json
mv /var/lib/devloop-coordination-devloop /var/lib/devloop-coordination
mv /home/coordinator/devloop /home/coordinator/ssdlc
mv /home/supervisor/devloop /home/supervisor/ssdlc
sudo -u devloop -H mkdir -p /home/devloop/devloop/.ssdlc
mv /home/devloop/devloop/.devloop /home/devloop/devloop/.ssdlc/devloop
mv /home/devloop/devloop /home/devloop/ssdlc
sudo -u devloop -H git -C /home/devloop/ssdlc checkout --detach "$(cat clone-head)"
```

Con dei worktree, `git worktree repair` come al passo 6, con i percorsi di prima. Poi la copia
fissata di prima, con la riga del passo 3 per il tempo del pin: la copia di #563, che `current`
nomina, accetta lo `state_dir` di prima solo con quella riga. Infine l'overlay di prima, al suo
posto, e l'avvio:

```bash
cd /home/devloop/ssdlc/.ssdlc/devloop
cat <lavoro>/devloop-563-prima/overlay-pin > config.local.toml
sudo -u devloop -H python3 /home/devloop/ssdlc/scripts/devloop-pinned pin "$(sed 's/^pinned-//' <lavoro>/devloop-563-prima/current)"
cat <lavoro>/devloop-563-prima/config.local.toml > config.local.toml
readlink current
systemctl start devloop
```

`readlink` stampa il `pinned-<sha12>` di `<lavoro>/devloop-563-prima/current`. La memoria del
supervisore torna al nome di prima con il `mv` inverso del passo 13, come `supervisor`. Dopo il
rollback `check-host.sh` si esegue dalla copia di root ripristinata
(`sudo bash /usr/local/lib/devloop-coordinator/host/check-host.sh --read-only`), che ha i
parametri di prima, non dal checkout dell'operatore su `origin/main`, i cui script hanno già lo
`state_dir` `.devloop`. Le sessioni ripartono con `start-role.sh` dal checkout dell'operatore
portato a un commit precedente a #563.

## Spostare una key_dir (#582)

La posizione delle chiavi delle app non è un segreto: le chiavi le proteggono i permessi (600,
dell'utente del ruolo, in una `key_dir` 700), gli utenti separati e gli agent sigillati. Se però
la posizione di una `key_dir` finisce in un testo pubblico (un'issue, un commento, l'output di
`check-host.sh` o un traceback incollati), l'operatore può spostarla con questa sezione, così la
posizione pubblicata non vale più. **Le chiavi non cambiano**: non è una rotazione, che resta la
procedura per una chiave compromessa ([ops/README.md](../README.md#2-github-app), punto 4).
Quando spostare, e quale ruolo, lo decide l'operatore.

Ogni ruolo ha la sua `key_dir`, un parametro di `params.env`, e si sposta da solo:

| Ruolo (`ruolo`) | Utente | Parametro | Anche | Fermo e riavvio |
|---|---|---|---|---|
| `devloop` | `devloop` | `DEVLOOP_KEY_DIR` | `key_dir` in `[apps]` dell'overlay | il servizio `devloop@devloop`: la sezione si esegue **a loop fermo** |
| `supervisor` | `supervisor` | `SUPERVISOR_KEY_DIR` | `DEVLOOP_APP_KEY_DIR` con cui conia i token | la sua sessione, poi `start-role.sh supervisor` |
| `coordinator` | `coordinator` | `COORDINATOR_KEY_DIR` | la copia di root di `params.env` (`setup-coordinator.sh`) | la sua sessione e la sveglia, poi `start-role.sh coordinator` |

Il passo si fa con l'agent dell'host, come root, dal checkout dell'operatore aggiornato
(`git -C <checkout> fetch origin` e `git -C <checkout> checkout --detach
origin/main`), un ruolo alla volta. Il codice di devloop non cambia: nessun pin lo aspetta.

**Il nome nuovo non si pubblica**: né in un'issue, né in un commento, né in una PR, né in un
output incollato. Lo sceglie il passo 1, a caso e non di default, e sta solo nei file dell'host
(`params.env`, l'overlay, le copie di sicurezza del passo 3). I comandi qui sotto non lo
stampano; `check-host.sh --verbose`, `setup-*.sh` e `devloop-pinned apps` sì: il loro output
resta sull'host. `check-host.sh` senza `--verbose` nomina i parametri, non i percorsi (#583). Nei resoconti all'operatore si scrive "la `key_dir` nuova", non il percorso.

### Comandi

Come root, in una sola shell, che resta aperta fino alla fine. I valori sono quelli di devloop;
per gli altri ruoli quelli dei commenti.

1. **I valori del ruolo e il nome nuovo.** La `key_dir` di prima è quella che gli script di
   `ops/` ricavano da `params.env`, scritta o di default:

   ```bash
   ruolo=devloop                  # supervisor, coordinator
   utente=devloop                 # supervisor, coordinator
   parametro=DEVLOOP_KEY_DIR      # SUPERVISOR_KEY_DIR, COORDINATOR_KEY_DIR
   ops=<checkout>/ops
   params=<checkout>/ops/params.env
   overlay=/home/devloop/devloop/.devloop/config.local.toml
   copie=<lavoro>/keydir-582-$ruolo
   valore() { bash -c '. "$1/lib.sh" && PARAMS_FILE=$2 && ops_load_params && printf %s "${!3}"' _ "$ops" "$params" "$1"; }
   vecchia=$(valore "$parametro")
   nuova=$(dirname "$vecchia")/.$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')
   test -d "$vecchia" && test ! -e "$nuova" && test ! -e "$copie" && echo pronto
   ```

   Il nome nuovo sta accanto a quello di prima, di solito nella home dell'utente del ruolo: un
   punto e 16 cifre esadecimali casuali. `test` stampa `pronto`; altrimenti ci si ferma. Una
   `$copie` che esiste già è di uno spostamento di prima: si cancella solo se il suo rollback
   non serve più.

2. **Fermare il ruolo**: per devloop il loop, per supervisore e coordinatore la loro sessione.
   Si eseguono solo le righe del ruolo:

   ```bash
   systemctl stop devloop@devloop                                    # devloop
   systemctl is-active devloop@devloop                               # devloop: "inactive"
   sudo -u supervisor -H tmux kill-session -t =devloop-supervisor-devloop    # supervisor
   sudo -u coordinator -H tmux kill-session -t =devloop-coordinator-devloop  # coordinator
   sudo -u supervisor -H tmux kill-session -t =devloop-supervisor    # supervisor, prima di #629
   sudo -u coordinator -H tmux kill-session -t =devloop-coordinator  # coordinator, prima di #629
   pkill -u coordinator -f coordinator-wait.sh                       # coordinator: la sveglia
   ```

   Una sessione che non c'è dà `can't find session`: va bene.

3. **Copie di sicurezza**, per il rollback, in una directory di root:

   ```bash
   install -d -m 700 "$copie"
   cp -p "$params" "$copie/params.env"
   printf '%s\n' "$vecchia" > "$copie/vecchia"
   printf '%s\n' "$nuova" > "$copie/nuova"
   cp -p "$overlay" "$copie/config.local.toml"
   ```

   L'overlay si copia per ogni ruolo, ma cambia solo per devloop (passo 6).

4. **La directory nuova e lo spostamento delle chiavi.** La directory nuova è 700 dell'utente del
   ruolo; le chiavi si **spostano** con `mv`, mai copiate lasciando l'originale. Le due directory
   hanno la stessa directory padre, quindi lo stesso filesystem: `mv` è un rename, che tiene
   modo (600) e proprietario. Poi la directory di prima, vuota, si toglie:

   ```bash
   install -d -m 700 -o "$utente" -g "$(id -gn "$utente")" "$nuova"
   find "$vecchia" -mindepth 1 -maxdepth 1 -exec mv -n -t "$nuova" -- {} +
   rmdir "$vecchia"
   stat -c '%a %U' "$nuova" "$nuova"/*
   test ! -e "$vecchia" && echo spostata
   ```

   `stat` stampa `700` e l'utente del ruolo per la directory, `600` e l'utente per ogni chiave;
   `test` stampa `spostata`. Se `rmdir` fallisce, nella directory di prima è rimasto qualcosa: ci
   si ferma, senza copiare né cancellare nulla, e si chiede all'operatore.

5. **`params.env`**: il parametro del ruolo con la `key_dir` nuova, al posto di quella di prima.

   ```bash
   sed -i "/^$parametro=/d" "$params"
   printf '%s=%s\n' "$parametro" "$nuova" >> "$params"
   test "$(valore "$parametro")" = "$nuova" && echo params
   ```

   `test` stampa `params`: gli script di `ops/` leggono la `key_dir` nuova.

6. **L'overlay, solo per devloop**: `key_dir` in `[apps]`, che devloop legge per coniare i token.
   Il file si riscrive al suo posto (`cat … >`), così proprietario, modo e ACL restano. Senza la
   riga l'overlay usa il default `~/.ghapps`, e la riga si aggiunge sotto `[apps]`. Un overlay può
   non avere la riga `[apps]` e dichiarare solo `[apps.<ruolo>]`: allora `[apps]` con la riga si
   aggiunge in fondo, e le altre tabelle restano come sono:

   ```bash
   if grep -q '^key_dir *=' "$overlay"; then
       sed "s|^key_dir *=.*|key_dir = \"$nuova\"|" "$overlay" > "$copie/overlay-dopo"
   elif grep -Eq '^\[ *apps *\] *(#.*)?$' "$overlay"; then
       sed -E "/^\[ *apps *\] *(#.*)?$/a key_dir = \"$nuova\"" "$overlay" > "$copie/overlay-dopo"
   else
       { cat "$overlay"; printf '\n[apps]\nkey_dir = "%s"\n' "$nuova"; } > "$copie/overlay-dopo"
   fi
   cat "$copie/overlay-dopo" > "$overlay"
   python3 -I -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["apps"]["key_dir"] == sys.argv[2])' "$overlay" "$nuova"
   ```

   `python3` stampa `True`. Altrimenti l'overlay torna quello di prima
   (`cat "$copie/config.local.toml" > "$overlay"`) e si chiede all'operatore.

7. **Lo script di setup del ruolo**, prima con `--dry-run`. Con il coordinatore sull'host
   (`id coordinator`), per ogni ruolo anche `setup-coordinator.sh`: la sua copia di root ha
   `params.env`, che `check-host.sh --read-only` legge.

   ```bash
   sudo bash <checkout>/ops/host/setup-$ruolo.sh --dry-run
   sudo bash <checkout>/ops/host/setup-$ruolo.sh
   sudo bash <checkout>/ops/host/setup-coordinator.sh     # con il coordinatore sull'host
   ```

   Il dry run trova la `key_dir` nuova (`ok: … esiste (700, <utente>)`) e ogni chiave (`ok:
   chiave di … presente`), e non crea la directory di prima.

8. **Verifica**, con il ruolo ancora fermo. Oltre a `check-host.sh`, si esegue solo la riga del
   ruolo:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --no-apps
   sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned apps     # devloop
   sudo -u supervisor -H sh -c 'cd ~/devloop && DEVLOOP_APP_KEY_DIR="$1" python3 scripts/supervisor-token.py --state-dir /home/devloop/devloop/.devloop --perm issues=read -- gh api repos/brushtyler/devloop --jq .full_name' _ "$nuova"     # supervisor
   sudo -u coordinator -H sh -c 'cd ~/devloop && DEVLOOP_APP_KEY_DIR="$1" python3 scripts/coordinator-token.py --state-dir /home/devloop/devloop/.devloop --perm issues=read -- gh api repos/brushtyler/devloop --jq .full_name' _ "$nuova"   # coordinator
   ```

   `check-host.sh` non dà nessun `ERRORE`: la `key_dir` nuova 700, con le chiavi 600 dell'utente
   del ruolo, e nessuna chiave del progetto rimasta nella `key_dir` di default (`ERRORE: …,
   key_dir di default, ha ancora N chiavi di app del progetto, ma <PARAMETRO> indica un'altra
   key_dir`, #582). Per devloop `apps` trova ogni app con la sua chiave; per supervisore e
   coordinatore lo script dei token stampa `brushtyler/devloop`. Con un errore, il rollback.

9. **Riavvio.** Per devloop:

   ```bash
   systemctl start devloop@devloop
   systemctl is-active devloop@devloop      # "active"
   ```

   All'avvio il journal di devloop, sull'host, registra il cambio della chiave di fiducia `apps`
   (`key_dir`), con il valore di prima e quello nuovo. Per supervisore e coordinatore
   l'operatore riavvia la sessione:

   ```bash
   sudo bash <checkout>/ops/host/start-role.sh supervisor
   sudo bash <checkout>/ops/host/start-role.sh coordinator
   ```

   Il primo messaggio del coordinatore porta la `key_dir` nuova (#565). Il supervisore conia i
   token con `DEVLOOP_APP_KEY_DIR` sulla sua `key_dir`: il comando con il valore nuovo è quello
   che `setup-supervisor.sh` stampa alla fine (passo 7), e l'operatore lo dà alla sessione nuova.
   `$copie` si cancella (`rm -r "$copie"`) quando il ruolo gira con la `key_dir` nuova e il
   rollback non serve più.

**Rollback.** Con il ruolo fermo come al passo 2, nella shell del passo 1 (o con i suoi valori,
tranne `vecchia` e `nuova`, che si leggono da `$copie`): le chiavi tornano al loro posto con
`mv`, `params.env` alla copia del passo 3 e, solo per devloop, anche l'overlay. Un passo non
ancora fatto si salta.

```bash
vecchia=$(cat "$copie/vecchia")
nuova=$(cat "$copie/nuova")
install -d -m 700 -o "$utente" -g "$(id -gn "$utente")" "$vecchia"
find "$nuova" -mindepth 1 -maxdepth 1 -exec mv -n -t "$vecchia" -- {} +
rmdir "$nuova"
cp -p "$copie/params.env" "$params"
cat "$copie/config.local.toml" > "$overlay"        # devloop
test "$(valore "$parametro")" = "$vecchia" && echo params
```

`test` stampa `params`. Poi i passi 7, 8 e 9: script di setup, verifica e riavvio. La posizione
di prima è quella pubblicata: il rollback la rimette in uso finché non si riprova lo
spostamento.

## Mappa delle sostituzioni dei testi pubblicati (#583)

Dal #583 devloop mette i nomi dei parametri (`$STATE_DIR`, `$DEVLOOP_KEY_DIR`, `$AGENT_HOME`,
`<AGENT_USER>`, …) al posto dei percorsi e degli utenti dell'host in tutto ciò che pubblica
([reference](../../docs/devloop/reference.md#host-details-in-the-published-texts)). I valori
li prende all'avvio dalla mappa `redactions.json` nello `state_dir`, che `setup-devloop.sh`
scrive dai parametri risolti di `params.env` (600, dell'utente devloop; nessuna chiave letta).
Senza la mappa devloop parte lo stesso, lo scrive nel log, e sostituisce solo i valori che
conosce da sé: il suo `state_dir`, la sua `key_dir`, la sua home e l'utente degli agent con la
sua home; le home e le `key_dir` di supervisore e coordinatore restano nei testi.

Anche `check-host.sh` stampa per default i nomi dei parametri, e i percorsi reali solo con
`--verbose`, per la diagnosi locale: l'output da citare in un'issue è quello senza `--verbose`.
Il coordinatore lo esegue dalla sua copia di root, che `setup-coordinator.sh` aggiorna.

Il passo si fa con l'agent dell'host, come root, **a loop fermo**, dal checkout dell'operatore
aggiornato, prima del pin a mano del commit del #583. Si rifà, con gli stessi comandi, ogni volta
che cambia un parametro di `params.env` che nomina un percorso, un utente o il servizio
(`SERVICE_NAME`): la mappa si
riscrive solo se è diversa.

1. **Il checkout dell'operatore e il loop fermo:**

   ```bash
   git -C <checkout> fetch origin
   git -C <checkout> checkout --detach origin/main
   test -f <checkout>/ops/params.env && echo params
   systemctl stop devloop@devloop
   systemctl is-active devloop@devloop
   ```

   `test` stampa `params`; `is-active` stampa `inactive`.

2. **La mappa**, prima con `--dry-run`:

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh
   stat -c '%a %U' /home/devloop/devloop/.devloop/redactions.json
   ```

   Il dry run stampa `scriverebbe …/redactions.json (mode 600, proprietario devloop)` con il
   contenuto: i percorsi e gli utenti dei parametri, nessun segreto. Il dry run resta sull'host:
   il suo output ha i valori reali e non si pubblica. `stat` stampa `600 devloop`.

3. **La copia di root del coordinatore**, solo con il coordinatore sull'host (`id coordinator`):
   ha `lib.sh` e `check-host.sh`, che cambiano.

   ```bash
   sudo bash <checkout>/ops/host/setup-coordinator.sh
   ```

4. **Verifica**, ancora a loop fermo:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --no-apps
   ```

   Nessun `ERRORE`, e l'output nomina `$STATE_DIR`, `$DEVLOOP_KEY_DIR` e gli altri parametri, mai
   i percorsi dell'host: è l'output che si può citare.

5. **Il pin a mano e il riavvio.** Il clone di devloop su `origin/main` e il pin, come utente
   devloop, poi l'avvio, come root:

   ```bash
   sudo -u devloop -H git -C /home/devloop/devloop fetch origin
   sudo -u devloop -H git -C /home/devloop/devloop checkout --detach origin/main
   sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned pin origin/main
   systemctl start devloop@devloop
   systemctl is-active devloop@devloop
   ```

   `is-active` stampa `active`. All'avvio il log di devloop non ha la riga `redaction:
   redactions.json in state_dir missing`.

I testi già pubblicati non si riscrivono: la regola vale dai testi nuovi, e la pulizia di quelli
di prima resta manuale dell'operatore.

**Rollback.** La mappa non cambia il comportamento della copia di prima, che non la legge: si
lascia dov'è. Per tornare alla copia di prima, a loop fermo, il pin del suo commit
(`sudo -u devloop -H python3 /home/devloop/devloop/scripts/devloop-pinned pin <sha12>`, con
`<sha12>` di `pinned-<sha12>` nello `state_dir`) e il riavvio.

## Direzione dell'operatore nei sudoers dei ruoli (#604)

Con #604 devloop ha il comando `devloop direction`, che stampa la direzione dell'operatore in
vigore, l'ultimo commento di un utente di `trusted_users` su `[direction] issue` che inizia con la
riga `## Direzione`
([docs/devloop/guide.md](../../docs/devloop/guide.md#project-direction)). Coordinatore e
supervisore la leggono con `devloop-pinned direction`, che i loro sudoers ammettono da #604, in
sola lettura, senza argomenti. Il sudoers installato sull'host è quello di prima finché gli script
di setup non lo riscrivono: fino ad allora `check-host.sh` lo segnala diverso da quello generato,
e i ruoli non leggono la direzione. Il codice di devloop non ha bisogno d'altro: senza
`[direction]` nell'overlay si comporta come prima.

devloop mergia la PR di #604 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano dopo il passo
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

Come root, **dal checkout dell'operatore**, mai dal clone di devloop, con i valori di
`params.env` (`SERVICE_NAME`, `DEVLOOP_USER`, `DEVLOOP_CLONE`, `SUPERVISOR_USER`,
`COORDINATOR_USER`):

1. aggiornare il checkout dell'operatore a `origin/main`, con il merge di #604:

   ```bash
   git fetch origin
   git checkout --detach origin/main
   ```

2. il sudoers del supervisore, che `setup-supervisor.sh` riscrive dopo `visudo -c`:

   ```bash
   sudo bash ops/host/setup-supervisor.sh --dry-run
   sudo bash ops/host/setup-supervisor.sh
   ```

3. il coordinatore, se c'è: il suo sudoers e la copia di root di `ops/`, che
   `setup-coordinator.sh` aggiorna insieme:

   ```bash
   sudo bash ops/host/setup-coordinator.sh --dry-run
   sudo bash ops/host/setup-coordinator.sh
   ```

4. verificare: `sudo bash ops/host/check-host.sh --no-apps`, nessun errore nei passi del sudoers
   del supervisore e del coordinatore;

5. a loop fermo, il pin a mano del commit di #604 o di uno successivo, come utente
   `DEVLOOP_USER`, dal suo clone, poi l'avvio del loop: lo stop è `systemctl stop
   <SERVICE_NAME>`, il pin `python3 scripts/devloop-pinned pin origin/main` nel clone
   `DEVLOOP_CLONE`, l'avvio `systemctl start <SERVICE_NAME>`. Il pin a mano fa riprendere il pin
   automatico;

6. verificare come i ruoli: `sudo -u <COORDINATOR_USER> -H sudo -n -l` e `sudo -u
   <SUPERVISOR_USER> -H sudo -n -l` elencano `devloop-pinned direction`; il comando, eseguito
   come nei sudoers, stampa `direction: none: no [direction] issue is configured; …` finché
   l'overlay non ha `[direction]`.

**La chiave `[direction] issue`** non fa parte del passo: quale issue usare, e quando, lo decide
l'operatore. Crea l'issue e il primo commento di direzione
([docs/devloop/quickstart.md](../../docs/devloop/quickstart.md#later)), poi aggiunge all'overlay
dello `state_dir`, come utente `DEVLOOP_USER`, la tabella con il numero dell'issue:

```toml
[direction]
issue = <N>
```

Un valore che non è il numero di un'issue ferma devloop all'avvio, come `[report] issue`. Il loop
non la usa: `devloop direction` e `devloop status` leggono l'overlay a ogni esecuzione, e non
serve riavviare nulla.

**Rollback.** I sudoers di prima si rimettono rieseguendo i passi 2 e 3 dal checkout della
versione di prima. La tabella `[direction]` si toglie dall'overlay; la copia di prima la rifiuta
(`unknown key`), quindi va tolta **prima** del pin della copia di prima.

## Autorizzazione del coordinatore (#607)

Con #607, e con `[roles.coordinator]` nell'overlay, il coordinatore autorizza il lavoro con
`/devloop authorize [priority:<p>]` e l'`agent:ready` del supervisore fa partire un'issue solo con
un'autorizzazione valida per il testo di ora
([docs/devloop/guide.md](../../docs/devloop/guide.md#authorization-by-the-coordinator)). Il
supervisore segnala le issue che apre con la label `agent:needs-coordinator`, che sveglia il
coordinatore. Il codice di devloop non legge chiavi nuove: senza `[roles.coordinator]` si comporta
come prima. Servono però due cose sull'host e su GitHub:

- la label `agent:needs-coordinator` sul repository, che `devloop setup` crea con le altre;
- la copia di root di `ops/` del coordinatore aggiornata, con la sveglia `role-wait.sh --role
  coordinator` (e il suo involucro `coordinator-wait.sh`) che esce anche su quella label: finché resta quella di prima, il coordinatore vede le issue da
  autorizzare solo al controllo periodico.

devloop mergia la PR di #607 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano dopo il passo
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

**Prima del pin**, con `[roles.coordinator]` attivo: le issue già in `agent:ready` messe dal
supervisore, senza un `agent:ready` dell'operatore o del coordinatore, dopo il pin non partono più
senza autorizzazione. Il coordinatore scrive `/devloop authorize` su quelle da tenere in coda:
devloop registra i comandi al primo tick con la copia nuova, poi le fa partire.

Come root, **dal checkout dell'operatore**, mai dal clone di devloop, con i valori di
`params.env` (`SERVICE_NAME`, `DEVLOOP_USER`, `DEVLOOP_CLONE`, `COORDINATOR_USER`):

1. aggiornare il checkout dell'operatore a `origin/main`, con il merge di #607:

   ```bash
   git fetch origin
   git checkout --detach origin/main
   ```

2. il coordinatore, se c'è: la copia di root di `ops/` con la sveglia nuova, che
   `setup-coordinator.sh` aggiorna insieme al sudoers:

   ```bash
   sudo bash ops/host/setup-coordinator.sh --dry-run
   sudo bash ops/host/setup-coordinator.sh
   ```

3. verificare: `sudo bash ops/host/check-host.sh --no-apps`, nessun errore nei passi del
   coordinatore;

4. a loop fermo, il pin a mano del commit di #607 o di uno successivo e la creazione della label,
   come utente `DEVLOOP_USER`, dal suo clone `DEVLOOP_CLONE`, poi l'avvio del loop: lo stop è
   `systemctl stop <SERVICE_NAME>`, il pin `python3 scripts/devloop-pinned pin origin/main`, la
   label `python3 scripts/devloop-pinned setup` (crea `agent:needs-coordinator`; delle label che
   ci sono già aggiorna solo colore e descrizione), l'avvio `systemctl start <SERVICE_NAME>`. Il pin a mano fa
   riprendere il pin automatico;

5. verificare: `devloop setup` ha stampato `labels ready:` con `agent:needs-coordinator`; la
   label è nell'elenco delle label del repository su GitHub. La sessione del coordinatore usa la
   sveglia nuova dal suo avvio successivo: non serve riavviarla.

**Rollback.** Il pin a mano della copia di prima, a loop fermo, e `setup-coordinator.sh` dal
checkout della versione di prima, che rimette la sveglia di prima. La label
`agent:needs-coordinator` può restare: la copia di prima non la legge. Le autorizzazioni
registrate restano commenti del dispatcher, che la copia di prima ignora.

## Test di `ops/` e dei runbook nel file di progetto (#615)

`tests/test_ops.py` verifica anche `ops/` e i runbook dei ruoli in `docs/devloop/roles/`, ma
`[tests.dir_modules]` collegava solo `devloop/` ai suoi test (`test_devloop`). Un fallimento di
`test_ops.py` causato da una PR che cambia quelle directory risultava quindi non pertinente: con
`ci_rerun_unrelated` il dispatcher rilanciava la CI invece di aprire subito il round, e dopo
`implement` e `fix` `test_ops.py` non girava in locale. Da #615 l'esempio
[`ops/host/devloop/project.toml`](devloop/project.toml) collega a `test_ops` le due directory.
Il codice di devloop non cambia: la copia in uso accetta già le voci nuove, e senza di esse si
comporta come prima. Il passo serve perché il file di progetto sull'host le abbia.

devloop mergia la PR di #615 come le altre, ma non fa il pin automatico di quel commit né dei
successivi finché l'operatore non fa il pin a mano dopo il passo
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

Con i valori di `params.env` (`SERVICE_NAME`, `DEVLOOP_USER`, `DEVLOOP_CLONE`, `STATE_DIR`; il
file di progetto è `<STATE_DIR>/project.toml` del clone `DEVLOOP_CLONE`):

1. **fermare il loop**, come root: `systemctl stop <SERVICE_NAME>`;
2. **la copia del file di progetto di prima**, per il rollback, come `DEVLOOP_USER` dal clone
   `DEVLOOP_CLONE`: `cp -p <STATE_DIR>/project.toml <STATE_DIR>/project.toml.prima-615`. È un
   file nuovo: l'originale e le sue ACL non cambiano;
3. **le due voci** in `[tests.dir_modules]` del file di progetto, sotto `"devloop/" =
   "test_devloop"`, come nell'esempio:

   ```toml
   "ops/" = "test_ops"
   "docs/devloop/roles/" = "test_ops"
   ```

   Il file si modifica sul posto, come `DEVLOOP_USER` perché resti suo, con un editor che non lo
   sostituisce con un file nuovo: una sostituzione cancella le ACL del supervisore. Dopo la
   modifica, come root, i controlli e i comandi di [ACL dell'overlay e del file di
   progetto](#acl-delloverlay-e-del-file-di-progetto-543);
4. **il pin a mano** del commit di #615 o di uno successivo, come `DEVLOOP_USER`, dal clone
   `DEVLOOP_CLONE`: `python3 scripts/devloop-pinned pin origin/main`. Il pin carica la
   configurazione con il file di progetto: un errore di sintassi nel file lo fa fallire, e la
   copia in uso resta quella di prima. Il pin a mano fa riprendere il pin automatico;
5. **riavviare il loop**, come root: `systemctl start <SERVICE_NAME>`.

L'hash del file di progetto entra nella versione della policy: le approvazioni delle PR aperte
decadono e serve una nuova review. Meglio con la coda vuota.

**Rollback.** A loop fermo, come `DEVLOOP_USER` dal clone, `cp -p
<STATE_DIR>/project.toml.prima-615 <STATE_DIR>/project.toml` (poi, come root, i comandi di [ACL
dell'overlay e del file di progetto](#acl-delloverlay-e-del-file-di-progetto-543)), oppure si
tolgono a mano le due voci; poi `systemctl start <SERVICE_NAME>`. La copia di prima e quella di
#615 accettano il file con le voci e senza: l'ordine fra pin e file non conta.

## Utenti dei ruoli per progetto (#629)

Supervisore e coordinatore sono per progetto, con un utente di sistema per ruolo e per progetto
([ADR 0002, precisazione del
2026-11-24](../../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-ruoli-per-progetto-629)).
Dal #629, con `PROJECT`, i default di `ops/lib.sh` sono `supervisor-<progetto>`,
`coordinator-<progetto>` e il gruppo della casella `devloop-roles-<progetto>`, e gli script di
`ops/host/` si fermano se un utente di ruolo del progetto è già il supervisore o il coordinatore di
un'altra installazione dell'host (`SUPERVISOR_USER '…' è già l'utente supervisor di un'altra
installazione di devloop dell'host`). Le sessioni dei ruoli si chiamano
`devloop-<ruolo>-<progetto>` ([ops/README.md](../README.md#i-quattro-ruoli)).

**Dal #643** gli utenti dei ruoli sono per insieme di app, non per progetto
([Utenti dei ruoli per insieme di app](#utenti-dei-ruoli-per-insieme-di-app-643)): con la versione
di oggi degli script, `leggi` di questa sezione dà già gli utenti dell'insieme
(`supervisor-<APP_SET>`, `coordinator-<APP_SET>`) e le loro `key_dir` (`~/.ghapps`) al posto di
`supervisor-<progetto>` e `coordinator-<progetto>`. Questa sezione serve ancora per separare i
ruoli condivisi fra progetti di **insiemi diversi**; due progetti dello stesso insieme possono
tenere gli stessi utenti dei ruoli.

Questa sezione separa i ruoli di un host che li ha condivisi fra più progetti: gli stessi utenti
`supervisor` e `coordinator`, con una `key_dir` e un clone per progetto nella stessa home, e lo
stesso gruppo `devloop-roles`. Un progetto, il **progetto che resta**, tiene gli utenti e il
gruppo di prima, scritti nei suoi parametri; ogni altro progetto, un **progetto che si separa**,
passa ai suoi utenti. Sull'host di questo repository resta il progetto `devloop`, con
`SUPERVISOR_USER=supervisor`, `COORDINATOR_USER=coordinator` e `COORDINATION_GROUP=devloop-roles`
scritti (`ops/params.env.example`); un progetto senza `PROJECT` resta sempre, perché i suoi
default non cambiano. Un host con un solo progetto non ha nulla da separare: per lui contano solo
i parametri del progetto che resta (dopo il passo 8) e il nome nuovo delle sessioni (passo 9).
Con `PROJECT` e senza `COORDINATION_GROUP` scritto, gli script cercherebbero il gruppo
`devloop-roles-<progetto>`, che l'host non ha ancora.

Il codice di devloop non cambia e il loop dei progetti resta attivo: si fermano solo le sessioni
dei ruoli e i loro risvegli. Si esegue come root, con l'[agent dell'host](../../docs/devloop/roles/host.md),
dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`), **prima i progetti che si separano**, uno
alla volta, poi il progetto che resta: finché un progetto che si separa ha il sudoers con
l'utente condiviso, gli script del progetto che resta si fermano. I passi che chiedono una
persona (login, token, avvio delle sessioni) li fa l'operatore.

### Comandi

Per ogni progetto che si separa, nella stessa shell di root, che resta aperta fino alla fine.
`<checkout>` è il checkout dell'operatore, `<progetto>` il `PROJECT` del progetto e
`<parametri>` il suo file di parametri.

1. **I valori e la copia dei parametri.** `leggi FILE NOME` stampa il valore che gli script di
   `ops/` ricavano da `FILE`, senza la verifica degli altri utenti dell'host; `prima NOME` quello
   di prima, con gli utenti condivisi come default:

   ```bash
   progetto=<progetto>
   ops=<checkout>/ops
   params=<parametri>
   copie=<lavoro>/roles-629-$progetto
   leggi() { bash -c '. "$1/lib.sh" && ops_check_host_users() { :; } && PARAMS_FILE=$2 && ops_load_params && printf "%s\n" "${!3}"' _ "$ops" "$1" "$2"; }
   prima() { SUPERVISOR_USER=supervisor COORDINATOR_USER=coordinator COORDINATION_GROUP=devloop-roles leggi "$copie/params.env" "$1"; }
   test ! -e "$copie" && install -d -m 700 "$copie" && cp -p "$params" "$copie/params.env" && echo pronto
   ```

   `test` stampa `pronto`. Una `$copie` che esiste già è di un passo di prima: si cancella solo
   se il suo rollback non serve più.

2. **I parametri del progetto che si separa**: si tolgono le righe che scrivono gli utenti di
   ruolo condivisi, le loro home, le loro `key_dir`, i loro clone e il gruppo della casella, così
   valgono i default del progetto:

   ```bash
   grep -nE '^(SUPERVISOR|COORDINATOR)_(USER|HOME|KEY_DIR|CLONE|SOURCE_CLONE)=|^COORDINATION_GROUP=' "$params"
   sed -i -E '/^(SUPERVISOR|COORDINATOR)_(USER|HOME|KEY_DIR|CLONE|SOURCE_CLONE)=|^COORDINATION_GROUP=/d' "$params"
   for p in SUPERVISOR_USER COORDINATOR_USER COORDINATION_GROUP SUPERVISOR_KEY_DIR COORDINATOR_KEY_DIR SUPERVISOR_CLONE; do
       printf '%s: %s -> %s\n' "$p" "$(prima "$p")" "$(leggi "$params" "$p")"
   done
   ```

   Gli utenti diventano `supervisor-<progetto>` e `coordinator-<progetto>`, il gruppo
   `devloop-roles-<progetto>`, e `key_dir` e clone passano nelle home nuove. Se un valore di
   prima non finisce con `-<progetto>` (una `key_dir` o un clone condivisi), ci si ferma e si
   chiede all'operatore: i passi 5 e 8 spostano e cancellano solo ciò che è del progetto.

3. **Fermare le sessioni dei ruoli e il watchdog del progetto.** Con gli utenti condivisi una
   sola sessione per ruolo poteva girare: si fermano quella e i risvegli, anche del progetto che
   resta, che ripartono al passo 9:

   ```bash
   systemctl stop "devloop-role-watchdog@$progetto.timer"
   sudo -u "$(prima SUPERVISOR_USER)" -H tmux kill-session -t =devloop-supervisor
   sudo -u "$(prima COORDINATOR_USER)" -H tmux kill-session -t =devloop-coordinator
   pkill -u "$(prima SUPERVISOR_USER)" -f 'wait\.sh'
   pkill -u "$(prima COORDINATOR_USER)" -f 'wait\.sh'
   ```

   Una sessione che non c'è dà `can't find session`, un risveglio che non c'è nessun output: va
   bene.

4. **Gli script del progetto**, prima con `--dry-run`: creano gli utenti nuovi, il gruppo della
   casella del progetto (e vi portano le directory della casella), le ACL sulla home e sullo
   `state_dir` di devloop, i sudoers del progetto con gli utenti nuovi, le copie di root, i clone,
   le `key_dir` e il watchdog. `setup-coordinator.sh` solo se il progetto ha il coordinatore:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params" --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params"
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params" --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params"
   chgrp -R "$(leggi "$params" COORDINATION_GROUP)" "$(leggi "$params" COORDINATION_DIR)"
   ```

   `chgrp` porta al gruppo nuovo anche i messaggi e i battiti già nella casella, che restano da
   leggere.

   Senza `SOURCE_REPO`, `setup-coordinator.sh` non clona il repository gestito, e la sessione del
   coordinatore parte da quel clone, `COORDINATOR_HOME/<nome del repository>` (`start-role.sh`
   si ferma se manca): lo si clona nella home nuova, come utente nuovo, se il progetto ha il
   coordinatore. Con `SOURCE_REPO` il clone della sorgente l'ha già preparato lo script:

   ```bash
   repo=$(leggi "$params" REPO) chome=$(leggi "$params" COORDINATOR_HOME) cutente=$(leggi "$params" COORDINATOR_USER)
   if [ -z "$(leggi "$params" SOURCE_REPO)" ] && ! [ -d "$chome/${repo#*/}/.git" ]; then sudo -u "$cutente" -H sh -c 'cd && git clone "$1" "$2"' _ "https://github.com/$repo.git" "$chome/${repo#*/}"; fi
   [ -n "$(leggi "$params" SOURCE_REPO)" ] || [ -d "$chome/${repo#*/}/.git" ] && echo "clone pronto"
   ```

   L'ultima riga stampa `clone pronto`.

5. **Le chiavi delle app di ruolo**, dalle `key_dir` di prima a quelle nuove, che il passo 4 ha
   creato (700, dell'utente nuovo). Si **spostano** con `mv`, mai copiate lasciando l'originale,
   e passano all'utente nuovo, 600; poi la `key_dir` di prima, vuota, si toglie:

   ```bash
   vecchia=$(prima SUPERVISOR_KEY_DIR) nuova=$(leggi "$params" SUPERVISOR_KEY_DIR) utente=$(leggi "$params" SUPERVISOR_USER)
   find "$vecchia" -mindepth 1 -maxdepth 1 -name '*.private-key.pem' -exec mv -n -t "$nuova" -- {} +
   chown "$utente:$(id -gn "$utente")" "$nuova"/*.private-key.pem && chmod 600 "$nuova"/*.private-key.pem
   rmdir "$vecchia" && echo spostate
   vecchia=$(prima COORDINATOR_KEY_DIR) nuova=$(leggi "$params" COORDINATOR_KEY_DIR) utente=$(leggi "$params" COORDINATOR_USER)
   find "$vecchia" -mindepth 1 -maxdepth 1 -name '*.private-key.pem' -exec mv -n -t "$nuova" -- {} +
   chown "$utente:$(id -gn "$utente")" "$nuova"/*.private-key.pem && chmod 600 "$nuova"/*.private-key.pem
   rmdir "$vecchia" && echo spostate
   ```

   Ogni `rmdir` stampa `spostate`; le righe del coordinatore solo se il progetto lo ha. Se
   `rmdir` fallisce, nella `key_dir` di prima è rimasto qualcosa: ci si ferma, senza copiare né
   cancellare nulla, e si chiede all'operatore.

6. **Le ACL degli utenti condivisi** sui file del progetto: gli utenti di prima restano i ruoli
   del progetto che resta, e non leggono più l'overlay né il file di progetto di questo:

   ```bash
   home=$(leggi "$params" DEVLOOP_HOME) state=$(leggi "$params" STATE_PATH)
   setfacl -x "u:$(prima SUPERVISOR_USER)" "$home" "$state" "$state/config.local.toml" "$state/project.toml"
   setfacl -x "u:$(prima COORDINATOR_USER)" "$home" "$state" "$state/config.local.toml"
   getfacl -p --omit-header "$home" "$state" "$state/config.local.toml" "$state/project.toml" | grep -E "^user:($(prima SUPERVISOR_USER)|$(prima COORDINATOR_USER)):" || echo nessuna
   ```

   `grep` non trova nulla e si stampa `nessuna`.

7. **Login e token, dell'operatore**, come utenti nuovi: la CLI di `[roles.supervisor]` e quella
   di `[roles.coordinator]`, ciascuna con il suo login (una quota contata a parte), e il token di
   sola lettura per `gh` di ciascun ruolo, con il solo repository del progetto
   ([github/tokens.md](../github/tokens.md)). Lo stato di `gh` e i login degli utenti di prima non
   si copiano.

8. **Verifica.** `check-host.sh` del progetto non dà nessun `ERRORE` (gli utenti nuovi, le loro
   `key_dir` con le chiavi, il gruppo della casella con i soli ruoli del progetto, i sudoers); il
   token dell'app del supervisore si conia dal suo clone nuovo:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params "$params" --no-apps
   sudo -u "$(leggi "$params" SUPERVISOR_USER)" -H sh -c 'cd "$1" && DEVLOOP_APP_KEY_DIR="$2" python3 scripts/supervisor-token.py --state-dir "$3" --perm issues=read -- gh api "repos/$4" --jq .full_name' _ "$(leggi "$params" SUPERVISOR_CLONE)" "$(leggi "$params" SUPERVISOR_KEY_DIR)" "$(leggi "$params" STATE_PATH)" "$(leggi "$params" REPO)"
   ```

   Lo script dei token stampa il repository del progetto (con `SOURCE_REPO` si lancia dal clone
   della sorgente, `SUPERVISOR_SOURCE_CLONE`). I clone del progetto nella home di prima restano
   fino al passo 10: il rollback li riusa.

Poi, per il **progetto che resta**, con i suoi parametri:

- `SUPERVISOR_USER`, `COORDINATOR_USER` e `COORDINATION_GROUP=devloop-roles` scritti, come in
  `ops/params.env.example` per l'host di questo repository (senza `PROJECT` non servono: sono i
  default);
- `setup-supervisor.sh` e, se c'è il coordinatore, `setup-coordinator.sh`, prima con `--dry-run`,
  poi `check-host.sh`, che non dà nessun `ERRORE`: nel gruppo `devloop-roles` restano solo i suoi
  due ruoli.

9. **Avvio delle sessioni, dell'operatore**: per ogni progetto, con i suoi parametri,
   `sudo bash <checkout>/ops/host/start-role.sh --params <parametri> supervisor` e `coordinator`.
   Le sessioni hanno il nome nuovo, `devloop-<ruolo>-<progetto>` (sull'host di questo repository
   `devloop-supervisor-devloop` e `devloop-coordinator-devloop`); `start-role.sh` si ferma finché
   l'utente del ruolo ha ancora una sessione con il nome di prima. Il watchdog del progetto che si
   separa l'ha riavviato `setup-coordinator.sh` (passo 4).

10. **Pulizia, su conferma dell'operatore** che il rollback non serve più (le sessioni nuove
    girano e i ruoli lavorano): per ogni progetto che si separa, nella shell del passo 1, i clone
    del progetto nella home di prima e la copia dei parametri:

    ```bash
    rm -rf -- "$(prima SUPERVISOR_CLONE)"
    rm -rf -- "$copie"
    ```

    Con `SOURCE_REPO` si cancellano allo stesso modo `$(prima SUPERVISOR_SOURCE_CLONE)` e
    `$(prima COORDINATOR_SOURCE_CLONE)`. Un clone di prima si cancella solo se il suo nome finisce
    con `-<progetto>` (passo 2); il clone del coordinatore senza `SOURCE_REPO`,
    `<home di prima>/<nome del repository>`, resta finché l'operatore non decide altrimenti.

**Rollback**, prima del passo 10. Gli script di questa versione rifiutano per costruzione un
utente di ruolo condiviso fra due progetti (`ops_check_host_users` di `ops/lib.sh`), anche con i
parametri di prima: rieseguirli si ferma prima di riscrivere sudoers e ACL. Il rollback torna
quindi alla versione di prima degli script di `ops/`, per **tutti i progetti dell'host** passati da
questa sezione, compreso quello che resta, le cui copie di root hanno già la `lib.sh` nuova.

1. **Le sessioni nuove e i risvegli**, fermi: per ogni progetto che si separa, nella shell del suo
   passo 1, con i valori di questa versione, letti prima di tornare a quella di prima:

   ```bash
   nsup=$(leggi "$params" SUPERVISOR_USER) ncoord=$(leggi "$params" COORDINATOR_USER)
   nsupkd=$(leggi "$params" SUPERVISOR_KEY_DIR) ncoordkd=$(leggi "$params" COORDINATOR_KEY_DIR)
   systemctl stop "devloop-role-watchdog@$progetto.timer"
   sudo -u "$nsup" -H tmux kill-session -t "=devloop-supervisor-$progetto"
   sudo -u "$ncoord" -H tmux kill-session -t "=devloop-coordinator-$progetto"
   pkill -u "$nsup" -f 'wait\.sh'
   pkill -u "$ncoord" -f 'wait\.sh'
   ```

   Per il progetto che resta, le stesse righe di `systemctl`, `tmux` e `pkill`, con il suo
   `PROJECT` e i suoi utenti. Le righe del coordinatore solo se il progetto lo ha.

2. **La versione di prima** degli script, una volta per host: il commit di `main` prima del merge
   di questa sezione (#629, pull request #641). `git log` lo mostra, per conferma
   dell'operatore:

   ```bash
   versione=$(git -C <checkout> rev-parse 'origin/main^{/^Merge pull request #641 }^1')
   git -C <checkout> log -1 --format='%h %s' "$versione"
   git -C <checkout> checkout --detach "$versione"
   ```

   Da qui `leggi` e `prima` usano la `lib.sh` di prima, in cui i default di `PROJECT` sono gli
   utenti condivisi.

3. **Le chiavi**, per ogni progetto che si separa: dalle `key_dir` nuove a quelle di prima, con
   `mv` come al passo 5, a ruoli invertiti; poi le ACL degli utenti nuovi sui file del progetto,
   tolte come al passo 6:

   ```bash
   vecchia=$(prima SUPERVISOR_KEY_DIR) utente=$(prima SUPERVISOR_USER)
   install -d -m 700 -o "$utente" -g "$(id -gn "$utente")" "$vecchia"
   find "$nsupkd" -mindepth 1 -maxdepth 1 -name '*.private-key.pem' -exec mv -n -t "$vecchia" -- {} +
   chown "$utente:$(id -gn "$utente")" "$vecchia"/*.private-key.pem && chmod 600 "$vecchia"/*.private-key.pem
   vecchia=$(prima COORDINATOR_KEY_DIR) utente=$(prima COORDINATOR_USER)
   install -d -m 700 -o "$utente" -g "$(id -gn "$utente")" "$vecchia"
   find "$ncoordkd" -mindepth 1 -maxdepth 1 -name '*.private-key.pem' -exec mv -n -t "$vecchia" -- {} +
   chown "$utente:$(id -gn "$utente")" "$vecchia"/*.private-key.pem && chmod 600 "$vecchia"/*.private-key.pem
   home=$(prima DEVLOOP_HOME) state=$(prima STATE_PATH)
   setfacl -x "u:$nsup" "$home" "$state" "$state/config.local.toml" "$state/project.toml"
   setfacl -x "u:$ncoord" "$home" "$state" "$state/config.local.toml"
   ls "$nsupkd" "$ncoordkd"
   ```

   `ls` non elenca nessun file: se una `key_dir` nuova non è vuota, ci si ferma e si chiede
   all'operatore.

4. **I parametri e gli script di prima**, per ogni progetto che si separa: i parametri tornano
   alla copia, e gli script della versione di prima riscrivono sudoers, ACL, copie di root
   (con la `lib.sh` di prima) e watchdog con gli utenti di prima, che hanno ancora i loro clone
   (il passo 10 non c'è stato); la casella torna al gruppo di prima:

   ```bash
   cp -p "$copie/params.env" "$params"
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params" --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params "$params"
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params" --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params "$params"
   chgrp -R "$(prima COORDINATION_GROUP)" "$(prima COORDINATION_DIR)"
   ```

   Poi, per il progetto che resta, gli stessi `setup-supervisor.sh` e `setup-coordinator.sh`
   con i suoi parametri, che restano come sono: le sue copie di root tornano alla versione di
   prima. Infine `check-host.sh` della versione di prima, per ogni progetto, senza `ERRORE`.

5. **Le sessioni, dell'operatore**, con `start-role.sh` della versione di prima, con i nomi di
   prima (`devloop-<ruolo>`): con gli utenti condivisi, una sessione per ruolo sull'host, come
   prima della sezione.

Gli utenti nuovi e il loro gruppo restano, senza sudoers né ACL: si tolgono (`userdel -r`,
`groupdel`) solo su decisione dell'operatore. Il checkout resta alla versione di prima finché
l'operatore non riprende la sezione, dall'inizio, con `git -C <checkout> checkout --detach
origin/main`.

## Utenti dei ruoli per insieme di app (#643)

Dal #643 supervisore e coordinatore hanno un utente per ruolo e per **insieme di app**, non per
progetto ([ADR 0002, precisazione del
2026-11-24](../../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-utenti-dei-ruoli-per-insieme-di-app-643)).
Con `PROJECT`, i default di `ops/lib.sh` sono `supervisor-<APP_SET>` e `coordinator-<APP_SET>`
(`APP_SET`, per default `APP_PREFIX` senza il `-` finale), con la `key_dir` `~/.ghapps` di quegli
utenti; dal #629 erano `supervisor-<progetto>` e `coordinator-<progetto>`, con
`~/.ghapps-<progetto>`. Restano del progetto la sessione, la casella con il suo gruppo, lo
`state_dir`, i clone, i sudoers e le copie di root. Gli script ammettono lo stesso utente di
ruolo in due progetti solo con lo stesso `app_id` in `[apps.supervisor]` (o `[apps.coordinator]`)
dei due overlay. `setup-coordinator.sh` clona anche il repository gestito in `COORDINATOR_CLONE`,
da cui parte la sessione del coordinatore anche con `SOURCE_REPO`, e scrive le impostazioni di
Claude Code senza aggiornamenti automatici.

Questa sezione porta a un utente per ruolo gli insiemi di app di un host che ha ancora gli utenti
per progetto, **senza utenti nuovi né login nuovi**: per ogni insieme si sceglie un **progetto che
resta**, i cui utenti dei ruoli, con le loro `key_dir`, diventano quelli dell'insieme, scritti nei
parametri di tutti i progetti dell'insieme. Gli altri progetti dell'insieme, i **progetti che
passano**, lasciano i loro utenti di prima. Un insieme con un solo progetto non ha nulla da
riunire: scrive gli utenti di prima nei suoi parametri (passo 3) e riesegue gli script (passo 5).
L'host di questo repository, che ha gli utenti dei ruoli già scritti nei parametri
(`ops/params.env.example`), non cambia: solo il passo 5, per le copie di root e il clone del
coordinatore. Un progetto senza `PROJECT` nemmeno: i suoi default restano `supervisor` e
`coordinator`.

Il codice di devloop non cambia e il loop dei progetti resta attivo: si fermano solo le sessioni dei
ruoli dei progetti che passano. Si esegue come root, con l'[agent
dell'host](../../docs/devloop/roles/host.md), dal checkout dell'operatore aggiornato
(`git -C <checkout> fetch origin` e `git -C <checkout> checkout --detach origin/main`), un insieme
alla volta. I passi che chiedono una persona (la scelta del progetto che resta, l'avvio delle
sessioni) li fa l'operatore.

### Comandi

Per ogni insieme di app, nella stessa shell di root, che resta aperta fino alla fine. `<checkout>`
è il checkout dell'operatore, `<parametri del progetto che resta>` il file di parametri del
progetto che resta, scelto dall'operatore, e `<parametri di ogni progetto dell'insieme>` i file di
tutti i progetti dell'insieme (quelli con lo stesso `APP_PREFIX`), compreso quello che resta.

1. **I valori e la copia dei parametri.** `leggi FILE NOME` stampa il valore che gli script di
   `ops/` ricavano da `FILE`, senza la verifica degli altri utenti dell'host; `prima FILE NOME`
   quello di prima del #643, con gli utenti e le `key_dir` per progetto come default:

   ```bash
   ops=<checkout>/ops
   resta=<parametri del progetto che resta>
   insieme=(<parametri di ogni progetto dell'insieme>)
   copie=<lavoro>/roles-643-$(basename "$resta" .env)
   leggi() { bash -c '. "$1/lib.sh" && ops_check_host_users() { :; } && PARAMS_FILE=$2 && ops_load_params && printf "%s\n" "${!3}"' _ "$ops" "$1" "$2"; }
   prima() { local p; p=$(bash -c '. "$1" >/dev/null 2>&1; printf %s "${PROJECT:-}"' _ "$1"); SUPERVISOR_USER=supervisor-$p COORDINATOR_USER=coordinator-$p SUPERVISOR_KEY_DIR=/home/supervisor-$p/.ghapps-$p COORDINATOR_KEY_DIR=/home/coordinator-$p/.ghapps-$p leggi "$1" "$2"; }
   copia() { printf '%s/%s\n' "$copie" "$(basename "$1")"; }
   test ! -e "$copie" && install -d -m 700 "$copie" && for f in "${insieme[@]}"; do cp -p "$f" "$(copia "$f")"; done && echo pronto
   ```

   `test` stampa `pronto`. Una `$copie` che esiste già è di un passo di prima: si cancella solo
   se il suo rollback non serve più. `prima` legge le copie, `leggi` i file.

2. **Il confronto**: per ogni progetto dell'insieme, gli utenti e le `key_dir` dei ruoli di prima
   e quelli che gli script ricaverebbero ora; gli utenti di prima del progetto che resta sono
   quelli che l'insieme terrà:

   ```bash
   for f in "${insieme[@]}"; do for n in SUPERVISOR_USER COORDINATOR_USER SUPERVISOR_KEY_DIR COORDINATOR_KEY_DIR; do printf '%s %s: %s -> %s\n' "$(basename "$f")" "$n" "$(prima "$(copia "$f")" "$n")" "$(leggi "$f" "$n")"; done; done
   grep -nE '^(SUPERVISOR|COORDINATOR)_HOME=' "${insieme[@]}" || echo nessuna
   gia=1; for f in "${insieme[@]}"; do for n in SUPERVISOR_USER COORDINATOR_USER SUPERVISOR_KEY_DIR COORDINATOR_KEY_DIR; do v=$(leggi "$f" "$n"); [ "$v" = "$(prima "$(copia "$f")" "$n")" ] && [ "$v" = "$(leggi "$resta" "$n")" ] || gia=0; done; done; [ "$gia" = 1 ] && echo "già dell'insieme" || echo 'da riunire'
   ```

   `grep` stampa `nessuna`; se un file scrive una home di un ruolo, ci si ferma e si chiede
   all'operatore. L'ultima riga stampa `già dell'insieme` solo se ogni progetto scrive già nei
   parametri gli utenti e le `key_dir` dei ruoli (i due valori coincidono) e se sono, per tutti,
   quelli del progetto che resta: l'insieme ha già i suoi utenti, e si passa al passo 5, poi al
   passo 7, senza i passi 3, 4 e 6. Con `da riunire` si va avanti dal passo 3: anche un progetto
   con i valori già scritti, ma diversi da quelli del progetto che resta, ha ancora utenti suoi.

3. **Gli utenti dell'insieme nei parametri** di ogni progetto dell'insieme: quelli di prima del
   progetto che resta, scritti, al posto di ogni riga che scriveva gli utenti o le `key_dir` dei
   ruoli:

   ```bash
   r=$(copia "$resta")
   valori=("SUPERVISOR_USER=$(prima "$r" SUPERVISOR_USER)" "COORDINATOR_USER=$(prima "$r" COORDINATOR_USER)" "SUPERVISOR_KEY_DIR=$(prima "$r" SUPERVISOR_KEY_DIR)" "COORDINATOR_KEY_DIR=$(prima "$r" COORDINATOR_KEY_DIR)")
   for f in "${insieme[@]}"; do sed -i -E '/^(SUPERVISOR|COORDINATOR)_(USER|KEY_DIR)=/d' "$f" && printf '%s\n' "${valori[@]}" >> "$f"; done
   for f in "${insieme[@]}"; do for n in SUPERVISOR_USER COORDINATOR_USER SUPERVISOR_KEY_DIR COORDINATOR_KEY_DIR; do printf '%s %s: %s\n' "$(basename "$f")" "$n" "$(leggi "$f" "$n")"; done; done
   ```

   L'ultima riga stampa, per ogni progetto, gli stessi quattro valori: quelli di prima del
   progetto che resta.

4. **Le sessioni dei progetti che passano**, ferme, con i loro risvegli e il loro watchdog: per
   ogni file `f` dell'insieme diverso da `$resta`, con i suoi utenti di prima, ruolo per ruolo,
   solo per i ruoli il cui utente cambia:

   ```bash
   for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); p=$(leggi "$f" PROJECT); systemctl stop "devloop-role-watchdog@$p.timer"; for r in supervisor coordinator; do n=${r^^}_USER; u=$(prima "$c" "$n"); [ "$u" = "$(leggi "$f" "$n")" ] && { echo "resta: $r di $p"; continue; }; sudo -u "$u" -H tmux kill-session -t "=devloop-$r-$p"; pkill -u "$u" -f 'wait\.sh'; done; done
   ```

   Una sessione che non c'è dà `can't find session`, un risveglio che non c'è nessun output: va
   bene. Le righe del coordinatore valgono solo per un progetto che lo ha. `resta:` nomina un
   ruolo il cui utente di prima è già quello dell'insieme: la sua sessione non si ferma, perché
   `pkill` fermerebbe anche i risvegli degli altri progetti dello stesso utente.

5. **Gli script di ogni progetto dell'insieme**, prima con `--dry-run`: danno agli utenti
   dell'insieme le ACL, il gruppo della casella, i sudoers, le copie di root, i clone e il
   watchdog di ogni progetto, e clonano il repository gestito per il coordinatore
   (`COORDINATOR_CLONE`). Il coordinatore entra se l'overlay lo dichiara:

   ```bash
   for f in "${insieme[@]}"; do sudo bash <checkout>/ops/host/setup-project.sh --params "$f" --dry-run || break; done
   for f in "${insieme[@]}"; do sudo bash <checkout>/ops/host/setup-project.sh --params "$f" --yes || break; done
   ```

   Un `--dry-run` che si ferma con `di un altro insieme di app` vuol dire che i due overlay hanno
   `app_id` diversi per l'app del ruolo: i due progetti non sono dello stesso insieme, e ci si
   ferma e si chiede all'operatore. Se `~/.claude/settings.json` del coordinatore esiste già
   senza `autoUpdates: false` e `DISABLE_AUTOUPDATER=1`, lo script lo dice fra i passi a mano:
   l'operatore li aggiunge.

6. **Gli utenti di prima dei progetti che passano**, fuori dai file del progetto: le ACL sulla home
   di devloop, sullo `state_dir`, sull'overlay e sul file di progetto, il gruppo della casella, e
   le chiavi delle app di ruolo nelle loro `key_dir`, copie di quelle dell'insieme, che si
   tolgono solo se sono uguali a quelle della `key_dir` dell'insieme. Ruolo per ruolo, e solo
   dove cambia: un utente di prima che è già quello dell'insieme tiene le sue ACL e i suoi gruppi,
   e una `key_dir` di prima che è già quella dell'insieme (lo stesso percorso, anche per un link)
   tiene le sue chiavi, che sono quelle che restano:

   ```bash
   for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); home=$(leggi "$f" DEVLOOP_HOME) state=$(leggi "$f" STATE_PATH) gruppo=$(leggi "$f" COORDINATION_GROUP); for n in SUPERVISOR_USER COORDINATOR_USER; do u=$(prima "$c" "$n"); [ "$u" = "$(leggi "$f" "$n")" ] && { echo "resta: $u"; continue; }; id -u "$u" >/dev/null 2>&1 || continue; setfacl -x "u:$u" "$home" "$state" "$state/config.local.toml" "$state/project.toml" 2>/dev/null; gpasswd -d "$u" "$gruppo" 2>/dev/null; done; done
   for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); for n in SUPERVISOR_KEY_DIR COORDINATOR_KEY_DIR; do vecchia=$(prima "$c" "$n") nuova=$(leggi "$f" "$n"); [ "$(realpath -m -- "$vecchia")" = "$(realpath -m -- "$nuova")" ] && { echo "resta: $vecchia"; continue; }; [ -d "$vecchia" ] || continue; for k in "$vecchia"/*.private-key.pem; do [ -e "$k" ] || continue; if cmp -s "$k" "$nuova/$(basename "$k")"; then rm -- "$k"; else echo "diversa: $k"; fi; done; rmdir "$vecchia" && echo "vuota: $vecchia"; done; done
   ```

   La seconda riga stampa `vuota:` per ogni `key_dir` di prima che cambia, e `resta:` per una che
   è già quella dell'insieme. Se stampa `diversa:`, o se un `rmdir` fallisce, nella `key_dir` di
   prima resta una chiave che non è una copia di quella dell'insieme: ci si ferma, senza copiare
   né cancellare altro, e si chiede all'operatore.

7. **Verifica.** `check-host.sh` di ogni progetto dell'insieme non dà nessun `ERRORE`: gli utenti
   dell'insieme, le loro `key_dir` con le chiavi, il gruppo di ogni casella con i soli ruoli del
   progetto, i sudoers, il clone del coordinatore:

   ```bash
   for f in "${insieme[@]}"; do sudo bash <checkout>/ops/host/check-host.sh --params "$f" --no-apps; done
   ```

8. **Avvio delle sessioni, dell'operatore**: per ogni progetto che passa,
   `sudo bash <checkout>/ops/host/start-role.sh --params <parametri> supervisor` e `coordinator`.
   Le sessioni hanno gli stessi nomi di prima, `devloop-<ruolo>-<progetto>`, con l'utente
   dell'insieme; il coordinatore parte dal suo clone del repository gestito. Nessun login nuovo:
   gli utenti dell'insieme li hanno già. Un ruolo che al passo 4 stampava `resta:` ha ancora la
   sua sessione, e `start-role.sh` dice che esiste già: va bene.

9. **Pulizia, su conferma dell'operatore** che il rollback non serve più: la copia dei parametri
   (`rm -rf -- "$copie"`). Gli utenti di prima dei progetti che passano, con le loro home, i loro
   clone e i loro login, restano senza sudoers, ACL né chiavi: si tolgono (`userdel -r`) solo su
   decisione dell'operatore.

**Rollback**, prima del passo 9, nella shell del passo 1. Gli utenti di prima esistono ancora, con
i loro clone e i loro login.

1. Le sessioni dei progetti che passano, ferme, come al passo 4 con gli utenti dell'insieme
   (`leggi` al posto di `prima`).
2. Le chiavi, i parametri e gli script di prima, per ogni progetto che passa: le chiavi tornano
   nelle `key_dir` di prima, copiate da quella dell'insieme, i parametri alla copia, e gli
   script, con i parametri di prima, riscrivono sudoers, ACL e watchdog con gli utenti di prima:

   ```bash
   for f in "${insieme[@]}"; do [ "$f" = "$resta" ] && continue; c=$(copia "$f"); for n in SUPERVISOR:SUPERVISOR_KEY_DIR COORDINATOR:COORDINATOR_KEY_DIR; do u=$(prima "$c" "${n%%:*}_USER") vecchia=$(prima "$c" "${n#*:}") nuova=$(leggi "$f" "${n#*:}"); [ "$(realpath -m -- "$vecchia")" = "$(realpath -m -- "$nuova")" ] && continue; id -u "$u" >/dev/null 2>&1 || continue; install -d -m 700 -o "$u" -g "$(id -gn "$u")" "$vecchia"; for k in "$nuova"/*.private-key.pem; do [ -e "$k" ] && install -m 600 -o "$u" -g "$(id -gn "$u")" "$k" "$vecchia/"; done; done; done
   for f in "${insieme[@]}"; do cp -p "$(copia "$f")" "$f"; done
   ```

   Poi, per ogni progetto che passa, gli script di prima, cioè dalla versione di `main` prima
   del merge di #643, `setup-supervisor.sh` e `setup-coordinator.sh` (se il progetto ha il
   coordinatore) con `--dry-run` e poi senza; per ogni progetto dell'insieme, l'utente
   dell'insieme tolto dal gruppo della casella dei progetti che passano (`gpasswd -d <utente>
   <gruppo>`) e le sue ACL sui loro file (`setfacl -x`, come al passo 6), tranne dove ne era già
   l'utente prima (`resta:` al passo 6); `check-host.sh` di ogni progetto senza `ERRORE`.
3. Le sessioni, dell'operatore, con `start-role.sh` e gli utenti di prima.

## Letture del supervisore con la sua app (#643)

Dal #643 (scelta S2 dell'operatore) il supervisore **legge** GitHub con la sua app, come il
coordinatore: `scripts/supervisor-token.py` con i soli permessi di lettura (`--perm
issues=read`, `--perm pull_requests=read` e, per la CI, `--perm actions=read`, `checks=read` o
`statuses=read`), e non ha più un token personale di `gh`
([github/tokens.md](../github/tokens.md)). Il manifest `ops/github/apps/supervisor.json` ha in
più `actions`, `checks` e `statuses` in sola lettura, e lo script li concede solo con un `--perm`
esplicito. Ogni lettura conia un token dalla chiave dell'app, che diventa l'unica credenziale del
supervisore.

Il codice di devloop non cambia e il loop resta attivo. Passi per ogni insieme di app dell'host
(l'app supervisore è una per insieme), in quest'ordine:

1. **I permessi dell'app, dell'operatore, su GitHub.** Il manifest
   `ops/github/apps/supervisor.json` fa fede (#655): nelle impostazioni dell'app
   `<APP_PREFIX>supervisor` → *Permissions & events* → *Repository permissions* i permessi devono
   essere esattamente quelli di `default_permissions` del manifest: *Issues* e *Pull requests* in
   *Read and write*, *Metadata*, *Actions*, *Checks* e *Commit statuses* in *Read-only*, nessun
   altro (né *Contents*, né permessi di account o di organizzazione). Si aggiungono *Actions*,
   *Checks* e *Commit statuses* in *Read-only* e si tolgono (*No access*) quelli in più, che
   un'app creata a mano prima dei manifest (#402) può avere: chi ha la chiave può chiederli
   coniando un token senza passare da `scripts/supervisor-token.py`, quindi conta quello che
   l'app possiede, non i limiti dello script. *Save changes*. Poi, nell'installazione del
   proprietario (*Install App* → l'installazione → *Review request*), si accettano i permessi
   nuovi: finché non sono accettati, un token che li chiede fallisce. Togliere un permesso non
   chiede di riaccettare l'installazione. Lo stesso confronto per le altre app dell'insieme è in
   [ops/README.md](../README.md#2-github-app) (*I permessi di un'app che esiste già*).
2. **Il clone dei token, a una versione con il #643**, per ogni progetto dell'insieme.
   `scripts/supervisor-token.py` che il supervisore esegue è quello del clone da cui conia i
   token, non quello del checkout dell'operatore: uno di prima del #643 rifiuta `actions`,
   `checks` e `statuses` (`permission actions=read is not allowed`). `<parametri>` è il file di
   parametri del progetto, `leggi` quella del passo 1 di [Utenti dei ruoli per insieme di
   app](#utenti-dei-ruoli-per-insieme-di-app-643).
   - **Senza `SOURCE_REPO`** il clone è `SUPERVISOR_CLONE`, un clone del repository gestito, che
     contiene devloop. Come utente del supervisore, si porta in avanti fino a
     `origin/<DEFAULT_BRANCH>`, solo se è su quel ramo e senza commit suoi:

     ```bash
     u=$(leggi <parametri> SUPERVISOR_USER) clone=$(leggi <parametri> SUPERVISOR_CLONE) ramo=$(leggi <parametri> DEFAULT_BRANCH)
     [ "$(sudo -u "$u" -H git -C "$clone" symbolic-ref --short HEAD)" = "$ramo" ] && echo "sul ramo $ramo" && \
       sudo -u "$u" -H git -C "$clone" fetch origin && \
       sudo -u "$u" -H git -C "$clone" merge --ff-only "origin/$ramo"
     ```

     Il secondo comando stampa `sul ramo …`, e `merge` riesce. Su un altro ramo non stampa nulla
     e termina con un errore, senza `fetch` né `merge`. Un clone su un altro ramo, con modifiche
     o con commit che `origin` non ha, è lavoro del supervisore: ci si ferma, senza cambiarlo, e
     si chiede all'operatore.
   - **Con `SOURCE_REPO`** il clone è `SUPERVISOR_SOURCE_CLONE`, al tag `SOURCE_REF` del
     progetto, a cui `setup-supervisor.sh` lo riporta a ogni esecuzione. Se `SOURCE_REF` è un
     tag di prima del #643 (la prova del passo 3 lo dice), questa migrazione per quel progetto
     aspetta la versione nuova: l'operatore fissa un tag che contiene il #643 e lo scrive in
     `SOURCE_REF`, come per ogni versione nuova di devloop ([guida
     rapida](../../docs/devloop/quickstart.md#later)), poi `setup-project.sh` del progetto, prima
     con `--dry-run`, porta al tag il clone di ogni ruolo. Questa procedura non cambia
     `SOURCE_REF`: con il tag cambia anche l'avviatore del progetto, che è un pin dell'operatore.
3. **La prova**, come utente del supervisore, dal clone da cui conia i token (`SUPERVISOR_CLONE`,
   o `SUPERVISOR_SOURCE_CLONE` con `SOURCE_REPO`), con la sua `key_dir` e lo `state_dir` del
   progetto:

   ```bash
   clone=$(leggi <parametri> SUPERVISOR_CLONE); [ -z "$(leggi <parametri> SOURCE_REPO)" ] || clone=$(leggi <parametri> SUPERVISOR_SOURCE_CLONE)
   sudo -u "$(leggi <parametri> SUPERVISOR_USER)" -H sh -c 'cd "$1" && DEVLOOP_APP_KEY_DIR="$2" python3 scripts/supervisor-token.py --state-dir "$3" --perm actions=read --perm checks=read -- gh api "repos/$4/actions/runs?per_page=1" --jq .total_count' _ "$clone" "$(leggi <parametri> SUPERVISOR_KEY_DIR)" "$(leggi <parametri> STATE_PATH)" "$(leggi <parametri> REPO)"
   ```

   Stampa un numero. Un errore `403` vuol dire che i permessi del passo 1 non sono ancora
   accettati nell'installazione, `permission actions=read is not allowed` che il clone dei token
   è ancora di prima del #643 (passo 2): in entrambi i casi ci si ferma, con il token personale
   ancora al suo posto, e si chiede all'operatore. Il passo 4 viene solo dopo una prova riuscita.
4. **Il token personale, tolto.** Come utente del supervisore (e del coordinatore, se ne aveva
   uno), il login di `gh` si chiude; l'operatore cancella poi i token su GitHub (*Settings* →
   *Developer settings* → *Personal access tokens* → *Fine-grained tokens* → *Delete*):

   ```bash
   sudo -u "$(leggi <parametri> SUPERVISOR_USER)" -H gh auth logout --hostname github.com
   sudo -u "$(leggi <parametri> SUPERVISOR_USER)" -H gh auth status
   ```

   `gh auth status` dice che non c'è nessun login. Un utente senza login dà già `not logged in`
   al primo comando: va bene.
5. **Le sessioni del supervisore** ripartono con `start-role.sh` (dell'operatore), che dà al
   primo messaggio la `key_dir` e il clone dei token del supervisore; il runbook dice come
   leggere con l'app.

**Rollback.** Un token di sola lettura nuovo, creato dall'operatore come nella versione di
`ops/github/tokens.md` prima di #643 e installato con `gh auth login --with-token` come utente del
supervisore. I permessi in più dell'app possono restare: nessuno li usa senza un `--perm`
esplicito.

## Comando devloop dell'host (#588)

Dal #588 `setup-devloop.sh` installa il comando `devloop` dell'host, l'involucro del launcher
([`devloop-command`](devloop-command)), in `DEVLOOP_COMMAND` (`/usr/local/bin/devloop`, 755 di
root), e il file del progetto `params-<progetto>.env` (`params-_default.env` senza `PROJECT`; 644
di root, da [`devloop-command-project`](devloop-command-project)) nella directory di root
`DEVLOOP_PROJECTS_DIR` (`/etc/devloop/projects`). `devloop <sottocomando>` esegue il launcher del
progetto come la sua unità: l'utente `DEVLOOP_USER`, il clone, la copia fissata del servizio e lo
`--state-dir` del progetto ([ops/README.md](../README.md#4-host-di-devloop)). Con più progetti
sull'host vuole `--project <progetto>` prima del sottocomando. `check-host.sh` verifica i due file:
un avviso se mancano, un errore se non sono di root o se altri possono scriverli. I sudoers di
supervisore e coordinatore non cambiano.

Il codice di devloop non ha bisogno del comando: gli avvisi di un pin automatico sospeso lo
nominano (`devloop pin`, o `devloop --project <nome> pin` con più progetti), e finché manca il pin a
mano resta il comando lungo dell'unità. Il passo non ferma il loop.

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`), **per ogni progetto dell'host**, con il suo
file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo, con [la sua
procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **lo script**, prima con `--dry-run`: l'elenco delle azioni deve contenere, oltre a quanto
   lo script già ricorda come da fare a mano, solo la directory dei progetti (al primo progetto),
   il file del progetto e il comando, e la mappa delle sostituzioni (`redactions.json`), che dal
   #588 nomina anche `DEVLOOP_COMMAND` e `DEVLOOP_PROJECTS_DIR`. Un'altra azione (un'unità, un
   sudoers, un utente) vuol dire che l'host non corrisponde ai parametri: ci si ferma e si chiede
   all'operatore.

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

2. **la verifica**: `check-host.sh` non dà nessun `ERRORE` e, nel passo *Comando devloop*, due
   righe `ok: … coincide con ops/host/devloop-command` e `… devloop-command-project`:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

3. **la prova**, in sola lettura: `devloop status` (con più progetti `devloop --project <progetto>
   status`) stampa lo stato del progetto, come il comando lungo dell'unità. Con più progetti,
   `devloop status` senza `--project` si ferma ed elenca i progetti installati.

**Togliere un progetto** dal comando: come root, `rm <DEVLOOP_PROJECTS_DIR>/params-<progetto>.env`.
Il servizio e l'installazione del progetto restano; un `setup-devloop.sh` successivo lo rimette.

**Rollback.** Come root, `rm <DEVLOOP_COMMAND>` e i file `params-*.env` di `DEVLOOP_PROJECTS_DIR`,
poi `rmdir <DEVLOOP_PROJECTS_DIR>`. Il servizio non li usa; gli avvisi di devloop nominano ancora
`devloop pin`, che senza il comando si fa con il comando lungo dell'unità (`ExecStart` dell'unità o
della drop-in del progetto, senza `run`, come `DEVLOOP_USER`).

## Avvisi all'operatore (#593)

Con #593 devloop avvisa l'operatore anche fuori da GitHub
([docs/devloop/guide.md](../../docs/devloop/guide.md#notices-to-the-operator)): il comando
`devloop notify`, con il canale Telegram di `[notify]` dell'overlay, solo in uscita; la menzione
dei login di `operator_mentions` nei commenti che chiedono una decisione; l'`OnFailure=` delle
unità del servizio verso la nuova unità template [`devloop-failed@.service`](devloop-failed@.service),
che esegue `devloop notify --service-failed <progetto>` con il comando devloop dell'host (#588);
la regola `devloop-pinned notify *` nei sudoers di supervisore e coordinatore (scelta N2 (a)
dell'operatore: un solo bot, il token leggibile solo dall'utente devloop).

Il codice di devloop non ha bisogno d'altro: senza `[notify]` un avviso è solo una riga nel log,
senza `operator_mentions` i commenti non menzionano nessuno. Il passo serve all'unità e ai sudoers
installati sull'host, che restano quelli di prima finché gli script di setup non li riscrivono:
fino ad allora `check-host.sh` li segnala diversi da quelli generati e segnala come errore che
`devloop-failed@.service` non esiste. devloop mergia la PR di #593 come le altre, ma non fa il pin
automatico di quel commit né dei successivi finché l'operatore non fa il pin a mano dopo il passo
([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)).

### Comandi

Come root, dal checkout dell'operatore aggiornato (`git -C <checkout> fetch origin` e
`git -C <checkout> checkout --detach origin/main`, con il merge di #593), **per ogni progetto
dell'host**, con il suo file di parametri `<parametri>` (uno con `SOURCE_REF` al tag successivo,
con [la sua procedura](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666)):

1. **l'unità**, prima con `--dry-run`: l'elenco delle azioni deve contenere, oltre a quanto lo
   script già ricorda come da fare a mano, solo l'unità del servizio (`OnFailure=`), la nuova
   `SYSTEMD_DIR/devloop-failed@.service` (al primo progetto dell'host) e `systemctl
   daemon-reload`. Un'altra azione vuol dire che l'host non corrisponde ai parametri: ci si ferma
   e si chiede all'operatore. Il servizio non si riavvia per questo: `OnFailure=` vale dal
   `daemon-reload`.

   ```bash
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-devloop.sh --params <parametri>
   ```

2. **i sudoers dei ruoli**: quello del supervisore e, se c'è, quello del coordinatore con la sua
   copia di root di `ops/`, che `setup-coordinator.sh` aggiorna insieme:

   ```bash
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-supervisor.sh --params <parametri>
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri> --dry-run
   sudo bash <checkout>/ops/host/setup-coordinator.sh --params <parametri>
   ```

3. **la verifica**: `check-host.sh` non dà nessun `ERRORE`, con le righe `ok: … coincide con
   ops/host/devloop-failed@.service` e, nel passo *Token del bot degli avvisi*, `l'overlay non ha
   [notify]` finché il canale non c'è:

   ```bash
   sudo bash <checkout>/ops/host/check-host.sh --params <parametri> --no-apps
   ```

4. **il pin a mano**, a loop fermo, del commit di #593 o di uno successivo, come utente
   `DEVLOOP_USER`, poi l'avvio: `systemctl stop <SERVICE_NAME>`, `devloop pin origin/main` (con
   più progetti `devloop --project <progetto> pin origin/main`), `systemctl start
   <SERVICE_NAME>`. Il pin a mano fa riprendere il pin automatico. `devloop status` mostra le
   righe `notify: no channel …` e `operator mentions: none …`.

### Il canale e le menzioni (dell'operatore)

Non fanno parte del passo: il bot, il token e i login li sceglie l'operatore, quando vuole, e
il token non passa mai dalla sessione di un agent. Come in
[docs/devloop/guide.md](../../docs/devloop/guide.md#devloop-notify-and-telegram):

1. il bot con `@BotFather` (`/newbot`), il `chat_id` da un messaggio mandato al bot e letto a mano
   una volta con `getUpdates`;
2. il token da solo in un file della key_dir dell'utente devloop (`DEVLOOP_KEY_DIR`), di
   `DEVLOOP_USER`, mode 600, scritto senza passare dalla riga di comando (per esempio con un
   editor, come `DEVLOOP_USER`);
3. nell'overlay dello `state_dir`, come `DEVLOOP_USER`:

   ```toml
   operator_mentions = ["<login dell'operatore>"]

   [notify]
   backend = "telegram"
   chat_id = <chat_id>
   token_file = "<percorso assoluto del file del token>"
   ```

   Un valore non valido ferma devloop all'avvio: si verifica con `devloop status` prima di
   riavviare il loop, che legge le due chiavi al proprio avvio (`devloop notify` le rilegge a ogni
   esecuzione);
4. la prova: `devloop notify --test` (con più progetti `devloop --project <progetto> notify
   --test`) esce con 0 e il messaggio di prova arriva sul telefono; `check-host.sh` dà `ok:
   token_file di [notify]: 600, <DEVLOOP_USER>`;
5. nelle impostazioni del repository su GitHub, *Security*, attivare **Private vulnerability
   reporting** ([SECURITY.md](../../SECURITY.md)) e verificare che la notifica di una nuova
   advisory arrivi davvero sul telefono, con GitHub Mobile. Se non arriva, lo si scrive
   nell'issue #593 o in una nuova: serve il ping su Telegram anche per le advisory (scelta N3).

**Rollback.** I sudoers e l'unità del servizio di prima si rimettono rieseguendo i passi 1 e 2 dal
checkout della versione di prima; poi, come root, `rm <SYSTEMD_DIR>/devloop-failed@.service` e
`systemctl daemon-reload`. `[notify]` e `operator_mentions` si tolgono dall'overlay **prima** del
pin della copia di prima, che li rifiuta (`unknown key`). Il bot si revoca con `@BotFather`
(`/revoke` o `/deletebot`), e il file del token si rimuove.

## Worktree senza configurazione delle CLI (GHSA-3xpr-v9h8-27jh)

### Comandi

Per i progetti che seguono `main`, l'operatore esegue questa procedura come root con il comando
`devloop` dell'host. L'[agent dell'host](../../docs/devloop/roles/host.md#before-any-step) può
proseguire dalla versione su `main` solo su consegna esplicita dell'operatore. L'operatore gli
conferma che la manutenzione è aperta per questa sezione, che nell'overlay c'è
`[pin] auto = false` e che fra la copia di prima e lo SHA che resta in uso non ci sono altre PR
con un passo sull'host. Gli comunica lo SHA completo del commit del merge dell'advisory
(`<commit del merge>`), lo SHA completo da fissare e lo SHA della copia di prima. L'agent si
basa solo su questa consegna per riprendere.

Dal file di parametri del progetto `<parametri>` ricavare `<SERVICE_NAME>`, `<STATE_DIR>`,
`<DEVLOOP_CLONE>` e `<DEVLOOP_USER>`. Se `STATE_DIR` è relativo, risolverlo da `DEVLOOP_CLONE`.
Leggere `<DEVLOOP_PATH>` dalla riga `DEVLOOP_PATH=` di
`$DEVLOOP_PROJECTS_DIR/params-<progetto>.env`, il file che legge il comando dell'host
(`ops/host/devloop-command`). Se `PROJECT` è vuoto, il file è `params-_default.env` e il comando
prende `--project _default`.

**Progetti con `SOURCE_REF`.** Questa sezione richiede un tag di partenza con #705 (`v0.5.0` o
successivo). Prima del passo 1 della [procedura del tag
(#666)](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666), dal checkout dell'operatore eseguire
`git -C <checkout> show '<tag di prima>:ops/host/migrate.md' |
grep -xF "## La manutenzione dell'host (#705)"`. Il comando deve stampare il titolo. Se non
stampa nulla, fermarsi e passare prima a un tag con #705 (per esempio `v0.5.0`) con la procedura
del tag. Da quel tag, applicare questa sezione.
Ricavare i titoli prima del passo 1 della procedura del tag con il comando che la procedura dà
prima del suo passo 1 (#730).
Per `<sezioni>`, prendere i titoli senza il prefisso `## `, unirli su una sola riga (per esempio
separati da virgole) e passarli in un unico argomento di al massimo 300 caratteri.
La manutenzione si apre una sola volta: la apre come root il passo 1 della procedura del tag, con
`devloop --project <progetto> maintenance start "<sezioni>"`, e resta aperta fino al passo 6, come
da [regola generale](#ogni-cambio-con-un-passo-sullhost). Non aprirla anche prima del passo 1: la
seconda apertura si rifiuta (il progetto è già in manutenzione).
Eseguire il passo 1 qui sotto dopo l'ultimo `setup-project.sh` o `setup-devloop.sh` del passo 3
della procedura del tag, a servizio fermo e prima del pin del passo 5, rileggendo
`<DEVLOOP_PATH>` a quel punto.
Eseguire il passo 2 qui sotto tra i passi 5 e 6.
Al passo 6, dopo le modifiche all'overlay, chiudere con `devloop --project <progetto>
maintenance end` al posto di `systemctl start <SERVICE_NAME>`.
Nel [rollback del tag](#un-progetto-con-la-sorgente-a-un-tag-nuovo-666), riaprire la manutenzione
prima di iniziare se è già stata chiusa. Rimettere nell'overlay gli argomenti, se servono, dopo
`devloop --project <progetto> pin <tag di prima>` e prima dell'avvio del servizio.
Al passo 6 del rollback, dopo il ripristino degli argomenti, chiudere con `maintenance end`.
Prima del passo 6, non eseguire `maintenance end` né `systemctl start`.

**Progetti che seguono `main`.** Su ogni host in cui il progetto segue `main` con
`[pin] auto = true`, prima del merge l'operatore apre la manutenzione, imposta
`[pin] auto = false` nell'overlay e completa il passo 1 (git 2.38 o successivo con
`DEVLOOP_PATH` composto da directory assolute, rimozione degli argomenti dall'overlay e
controllo di `prompts.adr.dir`). La PR dell'advisory va mergiata solo dopo aver completato
questi passaggi su tutti gli host interessati. La PR è priva del marker `host_step`, quindi
il pin automatico potrebbe partire al tick successivo al merge.
L'attesa del merge è prevista e può superare il timeout della manutenzione su ciascun host.
Chiudere la manutenzione solo alla fine della procedura, anche se arriva l'avviso di scadenza.
Per i progetti senza pin automatico, il passo 1 va completato prima del pin manuale.
Se il merge è già avvenuto e un host con pin automatico non è stato preparato, seguire subito
la procedura qui sotto aprendo per prima cosa la manutenzione.

- Aprire la [manutenzione dell'host](#ogni-cambio-con-un-passo-sullhost) per fermare
  `<SERVICE_NAME>`.

  ```bash
  devloop --project <progetto> maintenance start \
      "Worktree senza configurazione delle CLI (GHSA-3xpr-v9h8-27jh)"
  ```

  Se il comando non esce con codice 0, fermarsi. A manutenzione aperta e servizio fermo,
  l'operatore imposta `[pin] auto = false` nell'overlay. La modifica vale dal riavvio del servizio.
  Poi registra la misura temporanea, con il motivo e la fine, perché `devloop status` e il
  riepilogo di `[report] issue` la ricordino finché resta ([Le misure temporanee
  (#838)](#le-misure-temporanee-838)). Il registro sta nello `state_dir`, non nell'overlay, e non
  cambia il pin:

  ```bash
  devloop --project <progetto> measure add pin-auto \
      --what "[pin] auto = false nell'overlay" \
      --reason "GHSA-3xpr-v9h8-27jh: pin a mano finché i passi sull'host non sono verificati" \
      --until "fino ai passi sull'host dei merge fino alla testa di main" \
      --undo "il pin automatico rimesso nell'overlay in una manutenzione a parte"
  ```

  Una copia in uso di prima di #838 non ha il sottocomando `measure` e lo rifiuta: registrarla
  al primo pin di una copia che lo ha.
- Annotare `<sha12 di prima>` per il rollback. `readlink <STATE_DIR>/current` stampa
  `pinned-<sha12 in uso>`. Prima del merge, la copia di prima è `current`. Per scegliere la copia
  dopo il merge, aggiornare il clone con `devloop --project <progetto> fetch`.
  Se il sottocomando manca nella copia in uso o non riesce, usare
  `sudo -u <DEVLOOP_USER> -H git -C <DEVLOOP_CLONE> fetch --quiet --prune --no-tags origin`.
  Partire da `current` e scegliere la copia più recente in `<STATE_DIR>/pin-times.json` che non
  contiene il commit del merge dell'advisory, oppure la copia indicata dall'operatore. Per
  cercarla in `pin-times.json`, verificare da `<DEVLOOP_CLONE>` come `DEVLOOP_USER` che
  `git merge-base --is-ancestor <commit del merge> <sha12 di prima>` esca con codice 1. Per i
  controlli di ascendenza della copia di prima e della copia in uso, con un codice diverso da
  0 e 1 aggiornare il clone con il fetch e ripetere il controllo. Se l'errore persiste, fermarsi
  e chiedere all'operatore.
- Eseguire il passo 1 qui sotto.
- Dopo il merge, aggiornare il clone con `devloop --project <progetto> fetch` (stesso ripiego
  indicato sopra). L'operatore sceglie lo SHA completo `<sha>` da fissare. Deve essere il commit
  del merge dell'advisory o un suo discendente. Da `<DEVLOOP_CLONE>` come `DEVLOOP_USER`, eseguire
  `git merge-base --is-ancestor <commit del merge> <sha>`. Proseguire solo se il controllo esce
  con codice 0. Eseguire il controllo `--first-parent`.

  ```bash
  sudo -u <DEVLOOP_USER> -H sh -c 'cd "<DEVLOOP_CLONE>" &&
      git rev-list --first-parent origin/main | grep -Fx "$(git rev-parse <sha>)"'
  ```

  Se il comando non stampa lo SHA, fermarsi. Dallo stesso clone e con lo stesso utente, eseguire
  `git merge-base --is-ancestor <sha> <sha12 in uso>`.
  Se il controllo restituisce 0, saltare il pin. Prima di proseguire senza pin, ripetere il
  controllo `--first-parent` sostituendo `<sha>` con `<sha12 in uso>`.
  Se il comando non stampa lo SHA, fermarsi. `devloop --project <progetto> status` mostra solo
  i trattenimenti registrati con `[pin] auto = true`. L'operatore verifica direttamente nelle PR
  se fra `<sha12 di prima>` e lo SHA che resta in uso (`<sha>` o `<sha12 in uso>` se si salta il
  pin) è stata mergiata un'altra PR con un passo sull'host. Se c'è un'altra PR con un
  passo sull'host nell'intervallo, fermarsi e lasciare aperta la manutenzione. L'operatore
  può pianificare un'unica manutenzione combinata e proseguire in quella già aperta, aggiungendo
  al proprio piano le altre sezioni secondo la
  [regola generale](#ogni-cambio-con-un-passo-sullhost), con l'ordine dei passi prima e dopo il pin
  e il rollback di ogni sezione. I titoli si registrano all'apertura e un secondo
  `maintenance start` viene rifiutato. Se la copia in uso è senza la correzione, la manutenzione
  resta aperta e l'operatore completa questa sezione (pin e passo 2) nella manutenzione combinata.
  In alternativa, da `<DEVLOOP_CLONE>` come `DEVLOOP_USER`,
  eseguire `git merge-base --is-ancestor <commit del merge> <sha12 in uso>` e ripetere il
  controllo `--first-parent` sostituendo `<sha>` con `<sha12 in uso>`.
  Se il primo controllo esce con codice 0 e il secondo stampa lo SHA, eseguire il passo 2;
  poi chiudere con `devloop --project <progetto> maintenance end` solo se l'operatore conferma
  che tutti i passi sull'host richiesti dalla copia in uso sono completati.
  Altrimenti, lasciare aperta la manutenzione per quella combinata. Il comando riavvia il
  servizio sulla copia in uso con `[pin] auto = false` e gli argomenti già tolti.
  Senza altri passi sull'host, proseguire secondo l'esito del controllo fra `<sha>` e
  `<sha12 in uso>`.
  Con codice 1, eseguire `devloop --project <progetto> pin <sha>`. Mai `pin origin/main`.
- Eseguire sempre il passo 2 con `devloop --project <progetto> cleanup`.
- Verificare l'esito. Lasciare `[pin] auto = false` nell'overlay e chiudere con
  `devloop --project <progetto> maintenance end`.

L'operatore può riattivare il pin automatico più avanti, in una manutenzione a parte, dopo aver
verificato i passi sull'host dei merge fino alla testa di `main` secondo la
[regola generale](#ogni-cambio-con-un-passo-sullhost). In quella manutenzione, tolta la misura
dall'overlay, chiude anche la sua registrazione con `devloop --project <progetto> measure close
pin-auto`: fino ad allora `devloop status` e il riepilogo la ricordano.

Se un passo fallisce prima della chiusura, lasciare aperta la manutenzione. Se `maintenance end`
fallisce con il messaggio «la manutenzione è tolta, il servizio no», prima di intervenire
riaprire la manutenzione eseguendo `maintenance start` con lo stesso titolo dell'apertura
(`"<sezioni>"` o il titolo di questa sezione). Proseguire solo se `maintenance start` esce con
codice 0. Il comando può rifiutarsi prima di `systemctl stop`, per esempio se la manutenzione
è già aperta. Riferire all'operatore ogni altro esito del comando, l'errore e le eventuali
directory segnalate.
L'operatore decide se correggere la causa e ripetere il passo o fare il rollback.

1. **Prima del pin**, controllare come root che il servizio usi git 2.38 o successivo.
   Ogni componente di `DEVLOOP_PATH` deve essere una directory assoluta, perché `sparse-checkout`
   esegue git dal worktree. Un componente vuoto (`::`, `:` iniziale o finale) vale come la
   directory corrente. Se l'agent dell'host trova un componente relativo o vuoto, si ferma e lo
   segnala all'operatore.

   Per i progetti che seguono `main`, se un componente è relativo o vuoto, fermarsi.
   La correzione di `DEVLOOP_PATH` è fuori da questa sezione. L'operatore lo corregge con la
   procedura che lo installa, poi riprende dal passo 1.
   Non rilanciare `setup-project.sh` a una revisione sola. Gli script che esegue non girano
   sempre insieme, e il rilancio può riportare indietro o avanti i sudoers, le copie di root
   di `ops/` e il comando condiviso dell'host.

   Per i progetti con `SOURCE_REF`, se un componente è relativo o vuoto, l'operatore corregge
   `DEVLOOP_PATH` in `<parametri>` e usa `<checkout del tag>` come nella procedura del tag.
   Proseguire solo se `git -C <checkout del tag> describe --tags --exact-match HEAD` stampa
   `<tag nuovo>` e `git -C <checkout del tag> status --porcelain` riesce e non stampa nulla.
   Dalla radice del checkout verificato, l'operatore riesegue
   `sudo bash ops/host/setup-project.sh --params <parametri>` (con `--coordinator` se il progetto
   ha il coordinatore, come al passo 3 della procedura del tag), prima con `--dry-run`, per
   rigenerare il file di progetto del comando dell'host e l'unità.
   Per `<parametri>` usare un percorso assoluto.
   Senza `--params`, lo script legge `ops/params.env` e può riconfigurare un altro progetto.
   Ripetere il passo 4 della procedura del tag (`check-host.sh`).
   L'operatore rilegge `<DEVLOOP_PATH>` dal file rigenerato e ripete il controllo.

   ```bash
   cd <DEVLOOP_CLONE>
   sudo -u <DEVLOOP_USER> -H env PATH=<DEVLOOP_PATH> git --version
   ```

   Se la versione è precedente, aggiornare git prima del pin. Lo smoke test del pin verifica
   una copia nuova e viene saltato quando il pin riusa una copia già presente.
   Per cercare gli argomenti da rimuovere, eseguire come root questo comando se l'overlay
   (`config.local.toml`, mode `600` dell'utente `DEVLOOP_USER`) esiste.

   ```bash
   grep -noE -- '--(setting-sources|mcp-config|plugin-dir|plugin-url|add-dir)([^[:alnum:]_-]|$)' \
       <STATE_DIR>/config.local.toml | grep -oE '^[0-9]+:--[[:alnum:]_-]+'
   ```

   Se esegue il passo, per l'overlay l'agent dell'host si limita a eseguire l'intera pipeline
   (i due `grep`) e ne riporta l'output. Il secondo `grep` lascia solo il numero di riga e il nome
   del flag. In assenza di errori, nessun output (codice di uscita 1) è normale e indica solo
   l'assenza di corrispondenze letterali. I flag scritti con escape TOML sfuggono alla ricerca.
   Un messaggio di errore di `grep` su stderr fa fallire il passo. Riferirlo all'operatore,
   che decide come procedere.
   L'operatore esamina comunque l'overlay e toglie da `write_args` e `review_args` di Claude
   `--setting-sources`, `--mcp-config`, `--plugin-dir`, `--plugin-url` e `--add-dir`. Da quelli
   di agy toglie `--add-dir`. Toglie anche gli eventuali valori associati. `--settings` era
   già rifiutato. Controlla anche `prompts.adr.dir` nell'overlay e nel file di progetto. Se è
   sotto un percorso riservato alla configurazione delle CLI, impedisce l'avvio con la copia
   nuova. Prima del pin, l'operatore imposta `prompts.adr.dir` su una directory fuori da quei
   percorsi e verifica che sia in `[merge] operator_only_paths`. Gli ADR devono essere già
   nella nuova directory sul branch base. Spostarli prima nel repository, se serve, perché il
   preflight li cerca nel nuovo percorso sul branch base.

2. **Dopo il pin e prima dell'avvio**, eseguire come root `devloop --project <progetto> cleanup`.
   Il comando dell'host usa la copia fissata e gira come `DEVLOOP_USER` nel clone del progetto.
   Rimuove tutti i worktree gestiti, compresi quelli creati dopo un pin automatico già riuscito.
   Si perde il lavoro locale non pubblicato che esiste solo nei worktree rimossi.

   `cleanup` scrive un `ALERT:` con la directory di evidenza sotto `<STATE_DIR>/logs/cli-config/`
   per ogni worktree da cui sposta voci di configurazione delle CLI ancora su disco o un `.git`
   alterato. In ogni caso, se il progetto versiona quei percorsi, è attesa la raccolta dei
   file tracciati invariati dai worktree creati dalla copia di prima. La stessa riga `ALERT:`
   elenca tutte le voci spostate da un worktree. L'operatore legge la riga ed esamina le evidenze
   prima di archiviarle, per individuare un `.git` alterato, file aggiunti o contenuti che
   differiscono dal commit. Una rimozione fallita scrive un `ALERT:` proprio, anche se non
   c'erano voci da raccogliere.

   Nel `cleanup` a mano, le righe `ALERT:` escono solo sul terminale. La sveglia legge `run.log`.
   Se l'agent dell'host esegue il passo, riporta all'operatore l'output del comando (le righe
   `ALERT:`, i percorsi delle evidenze e le directory `.kept-*` segnalate) e il codice di uscita,
   senza aprire i file delle evidenze, che sono output dei turni degli agent, fuori dai suoi
   [input](../../docs/devloop/roles/host.md#inputs).

   L'operatore ispeziona e rimuove a mano le directory `.kept-*` segnalate. Il comando esce con
   codice diverso da zero se una rimozione fallisce o se rimangono directory conservate.

**Rollback.** Per un progetto che segue `main`, a manutenzione aperta eseguire
`devloop --project <progetto> pin <sha12 di prima>` con lo SHA annotato per il rollback. Dopo il
pin, l'operatore rimette nell'overlay gli argomenti tolti al passo 1, se servono. Tenere
`[pin] auto = false` nell'overlay (impostarlo, se nel frattempo è stato riattivato). Chiudere con
`devloop --project <progetto> maintenance end`.

## Un progetto con la sorgente a un tag nuovo (#666)

La procedura per portare un progetto con la sorgente a parte (`SOURCE_REPO` e `SOURCE_REF`,
[docs/devloop/guide.md](../../docs/devloop/guide.md#installation-source)) da un tag di devloop a
uno nuovo, su qualunque host. Non è un passo da eseguire una volta: si ripete a ogni tag nuovo, e
per ogni progetto che lo vuole. Non riguarda un'installazione senza `SOURCE_REPO`, come quella del
repository di devloop, che segue `main` con il pin dopo un merge. Come si sceglie e si annuncia un
tag è in [Releases of devloop](../../docs/devloop/guide.md#releases-of-devloop).

Qui `<progetto>` è il `PROJECT` del progetto, `<parametri>` il suo file di parametri, `<checkout>`
il checkout dell'operatore di `brushtyler/devloop`, `<tag di prima>` il tag di `SOURCE_REF` di
oggi e `<tag nuovo>` quello da fissare; `SERVICE_NAME`, `SUPERVISOR_USER` e `COORDINATOR_USER`
sono i valori che gli script ricavano da `<parametri>` (`ops/params.env.example`). Si esegue come
root, con l'[agent dell'host](../../docs/devloop/roles/host.md), dal checkout dell'operatore
aggiornato (`git -C <checkout> fetch origin --tags`). I passi che chiedono una persona (l'avvio
delle sessioni) li fa l'operatore.

**Tutto dal checkout del tag (#687).** Per questo progetto ogni script di `ops/host/` (le
migrazioni del passo 3, `setup-*.sh`, `check-host.sh` del passo 4, `start-role.sh` del passo 7)
si esegue da `<checkout del tag>`, un worktree di `<checkout>` fermo su `<tag nuovo>`, mai da
`<checkout>` su `main`. Gli script installano le copie di root di `ops/` dei ruoli
(`SUPERVISOR_OPS_DIR`, `COORDINATOR_OPS_DIR`, con `host/role-wait.sh` e `lib.sh`) dal checkout da
cui girano, e `start-role.sh` dà alla sessione il runbook (`docs/devloop/roles/<ruolo>.md`) e la
configurazione dei ruoli (`devloop/config.toml`) del suo checkout: da `main`, più avanti del tag,
il progetto avrebbe il loop del tag con le sveglie e i runbook di `main`. Così una correzione di
`ops/` arrivata su `main` dopo il tag raggiunge il progetto solo con un tag nuovo. `check-host.sh`
confronta le copie con quelle del checkout da cui gira e, se quel checkout non è al tag
`SOURCE_REF` fissato, lo dice con un avviso. `<checkout>` serve solo ai comandi `git` che leggono
i tag. Il worktree si crea la prima volta e poi si riusa, prima del passo 1:

```bash
git -C <checkout> worktree add --detach <checkout del tag> '<tag nuovo>'   # la prima volta
git -C <checkout del tag> checkout --detach '<tag nuovo>'                  # le volte successive
git -C <checkout del tag> describe --tags --exact-match HEAD
git -C <checkout del tag> status --porcelain
```

`describe` stampa `<tag nuovo>`; `status` non stampa nulla.

**Il comando dell'host e le unità della manutenzione (#916).** Sono uno per host, comuni a tutti i
progetti: il setup dal checkout del tag non li sostituisce con una versione più vecchia di quella
installata, li lascia con una riga `ATTENZIONE` e prosegue, e `check-host.sh` del passo 4 lo dice
con un avviso. Le versioni sono la riga `# devloop-shared-version: N` di ciascun file, confrontate
come numeri ([Le versioni dei file condivisi dell'host
(#916)](#le-versioni-dei-file-condivisi-dellhost-916)). Il setup dal checkout del tag non usa
`--replace-newer`, che serve solo a togliere dall'host la versione installata, come in un rollback
che la deve togliere (#733). Un `<tag nuovo>` senza #916 (`git -C <checkout> show '<tag
nuovo>:ops/host/migrate.md' | grep -F '(#916)'` non stampa nulla) non ha questa protezione: se i
file installati hanno la riga della versione, cioè vengono da un checkout più nuovo, subito dopo
il suo setup del passo 3 si riesegue `setup-devloop.sh` dal checkout più nuovo dell'host, con i
parametri del suo progetto e con `--replace-newer`, che rimette le versioni più recenti: il setup
del tag lascia i tre file senza la riga, e senza l'opzione il checkout più nuovo li conserva con
un avviso. I comandi, con i controlli prima e dopo, sono in [Un tag di prima di
#916](#le-versioni-dei-file-condivisi-dellhost-916); lo stesso nel rollback, con il setup del tag
di prima.

**Le sezioni da eseguire, prima del passo 1 (#730).** Sono i titoli `## ` di questo file nel tag
nuovo che il tag di prima non ha, nell'ordine del file; il messaggio del tag nuovo li elenca già
([Releases of devloop](../../docs/devloop/guide.md#releases-of-devloop)). Si ricavano con il
checkout del tag nuovo pronto e prima di fermare il servizio, perché la manutenzione si apre con
i loro titoli ([Ogni cambio con un passo sull'host](#ogni-cambio-con-un-passo-sullhost)). Il
comando li stampa dai due tag, senza questa sezione:

```bash
git -C <checkout> show '<tag nuovo>:ops/host/migrate.md' | grep '^## ' \
    | grep -vxF -f <(git -C <checkout> show '<tag di prima>:ops/host/migrate.md' | grep '^## ') \
    | grep -vxF '## Un progetto con la sorgente a un tag nuovo (#666)'
```

Per `<sezioni>` si prendono i titoli stampati senza il prefisso `## `, uniti su una sola riga
(per esempio separati da virgole), in un unico argomento di al massimo 300 caratteri; se il
comando non stampa nulla, il titolo di questa sezione, `Un progetto con la sorgente a un tag
nuovo (#666)`. Il passo 1 apre la manutenzione con `devloop --project <progetto> maintenance
start "<sezioni>"` se il tag di prima contiene [La manutenzione dell'host
(#705)](#la-manutenzione-dellhost-705), cioè se `git -C <checkout> show '<tag di
prima>:ops/host/migrate.md' | grep -xF "## La manutenzione dell'host (#705)"` stampa il titolo;
altrimenti il comando dell'host non ha ancora la manutenzione, e i passi si fanno come sono
scritti, con `systemctl stop` e `systemctl start`. Se `maintenance start` si rifiuta o non
riesce (anche per `<sezioni>` oltre i 300 caratteri), il passo 1 non comincia: ci si ferma e si
chiede all'operatore.

### Comandi

1. **Fermare il loop** del progetto: `systemctl stop <SERVICE_NAME>`, o, con un tag di prima che
   contiene #705, `devloop --project <progetto> maintenance start "<sezioni>"` con le sezioni
   ricavate qui sopra, che ferma il servizio; la manutenzione resta aperta fino al passo 6. Le
   sessioni dei ruoli restano attive fino al passo 7.

2. **Il tag nuovo nei parametri**: in `<parametri>`, `SOURCE_REF=<tag nuovo>` al posto di
   `SOURCE_REF=<tag di prima>`.

3. **Le sezioni introdotte fra i due tag.** Sono quelle che il comando prima del passo 1 ha
   stampato. Si eseguono le sezioni stampate, una alla volta e nell'ordine del file, per il solo
   `<progetto>`, come le scrive `<checkout del tag>/ops/host/migrate.md`: ci sono tutte anche nel
   tag nuovo. Molte sono scritte per l'installazione del repository di devloop e ne nominano i
   valori (il checkout, il clone, l'utente, lo `state_dir`, il servizio): i loro comandi non si
   eseguono come sono, ma riportati al progetto, con queste regole.

   - **Ogni script di `ops/host/`** si lancia da `<checkout del tag>`, anche dove la sezione
     scrive `<checkout>`, con `--params <parametri>`. Senza, legge `ops/params.env` del checkout,
     cioè i parametri dell'installazione di devloop, e agisce su quella. Il passo che porta
     `<checkout>` a `origin/main` si salta: `<checkout del tag>` resta su `<tag nuovo>`.
   - **I valori dell'installazione di devloop** che una sezione scrive per esteso diventano quelli
     di `<parametri>`: il checkout diventa `<checkout>`, il clone `DEVLOOP_CLONE`, l'utente
     `DEVLOOP_USER`, lo `state_dir` lo `STATE_DIR` del progetto (relativo a `DEVLOOP_CLONE`), il
     servizio `<SERVICE_NAME>`; lo stesso per gli utenti, le home e le directory dei ruoli
     (`SUPERVISOR_USER`, `COORDINATOR_USER`, …). Dove una sezione dice "per ogni progetto
     dell'host" vale il solo `<parametri>`.
   - **Il pin e l'avvio del servizio** che chiudono alcune sezioni non si fanno lì: li fanno i
     passi 5 e 6. Un comando del launcher dal clone di devloop (`python3 scripts/devloop-pinned
     <sottocomando>`) diventa `devloop --project <progetto> <sottocomando>` e, se vuole la copia
     nuova, si esegue dopo il passo 5 e prima del 6.
   - **La manutenzione delle sezioni** (#731): l'apertura e la chiusura che una sezione dà (il suo
     `maintenance start`, il suo `maintenance end`, o il `systemctl stop` e il `systemctl start`
     che li fanno nella forma di prima) non si fanno lì. Con un tag di prima che contiene #705 le
     sezioni si eseguono tutte nella manutenzione aperta al passo 1, che chiude solo il passo 6:
     un secondo `maintenance start` si rifiuta, e un `maintenance end` a metà riavvierebbe il
     servizio sul tag di prima, prima del pin del passo 5. Senza, il servizio resta fermo dal
     passo 1 al passo 6.
   - **Una chiave nuova dell'overlay** che una sezione fa scrivere (come `rest_dir` di [Il riposo
     dei ruoli](#il-riposo-dei-ruoli-684)) non si scrive lì: il loop fissato è ancora quello del
     tag di prima, che rifiuta le chiavi che non conosce, e il pin del passo 5 si fermerebbe con
     `devloop: invalid config: local config: unknown key …`. Si annota e si scrive al passo 6,
     dopo il pin e prima dell'avvio ([Ogni cambio con un passo
     sull'host](#ogni-cambio-con-un-passo-sullhost)).
   - **Un passo dell'installazione di devloop**, che porta il suo clone a `origin/main`, si salta:
     il progetto resta al tag.
   - **Il `--dry-run`** che precede uno script nomina solo i valori di `<parametri>`. Un percorso,
     un utente o un servizio di un'altra installazione vuol dire un comando non riportato al
     progetto: ci si ferma e si chiede all'operatore.

   Da v0.2.0 a v0.3.0, per esempio, [Mappa delle sostituzioni dei testi
   pubblicati](#mappa-delle-sostituzioni-dei-testi-pubblicati-583) diventa: ai suoi passi 1–4
   `test -f <parametri>`, `setup-devloop.sh --params <parametri>` (prima con `--dry-run`), `stat
   -c '%a %U'` sul `redactions.json` dello `state_dir` del progetto, che stampa
   `600 <DEVLOOP_USER>`, `setup-coordinator.sh --params <parametri>` se il progetto ha il
   coordinatore e `check-host.sh --params <parametri> --no-apps`; il suo passo 5 lo fanno i passi
   5 e 6 di qui. [Autorizzazione del coordinatore](#autorizzazione-del-coordinatore-607) diventa
   `setup-coordinator.sh --params <parametri>` e `check-host.sh --params <parametri> --no-apps`,
   e dopo il pin del passo 5 `devloop --project <progetto> setup`, che crea la label
   `agent:needs-coordinator`.

   Una sezione stampata che non descrive un passo ma una procedura a richiesta (come questa, o
   [Spostare una key_dir](#spostare-una-key_dir-582)) si salta: lo dice la sua introduzione.

   Queste sezioni rilanciano `setup-project.sh`. Se il comando non stampa nulla, o se nessuna
   delle sezioni stampate lo rilancia, si rilancia comunque, perché porti al tag nuovo i clone
   della sorgente dei ruoli (`SUPERVISOR_SOURCE_CLONE`, `COORDINATOR_SOURCE_CLONE`) e l'avviatore
   (`LAUNCHER_DIR`), con `--coordinator` se il progetto ha il coordinatore:

   ```bash
   sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri> --dry-run
   sudo bash <checkout del tag>/ops/host/setup-project.sh --params <parametri>
   ```

4. **La verifica**: `check-host.sh` non dà nessun `ERRORE`, e il suo passo `Checkout di
   check-host.sh e tag SOURCE_REF` dice `ok: il checkout di questo script è al tag <tag nuovo>
   fissato`:

   ```bash
   sudo bash <checkout del tag>/ops/host/check-host.sh --params <parametri>
   ```

5. **Il pin del tag nuovo**, con il [comando devloop dell'host](#comando-devloop-dellhost-588):
   `devloop --project <progetto> pin <tag nuovo>` (con un solo progetto sull'host `devloop pin
   <tag nuovo>`). Il pin finisce con lo smoke test della copia nuova
   ([Pin](../../docs/devloop/guide.md#pin)); `devloop: invalid config: …` nomina una chiave
   dell'overlay o del file di progetto che il tag nuovo legge diversamente: la descrive una delle
   sezioni del passo 3.

6. **L'avvio del servizio**: prima, come l'operatore (l'overlay è suo), le chiavi nuove
   dell'overlay annotate al passo 3, che il codice del tag nuovo, ora fissato, conosce; poi
   `systemctl start <SERVICE_NAME>`, che legge l'overlay con quelle chiavi al suo avvio. Con la
   manutenzione aperta al passo 1, al posto di `systemctl start` si chiude con `devloop
   --project <progetto> maintenance end`, che riavvia il servizio, e si verifica che il loop sia
   partito come dice la [regola generale](#ogni-cambio-con-un-passo-sullhost).

7. **Le sessioni dei ruoli**, perché leggano i runbook del tag nuovo: da `<checkout del tag>`, non
   da `<checkout>`. Prima, `describe` conferma che il worktree è ancora su `<tag nuovo>`; il
   `diff` mostra quanto i runbook di `main` sono già oltre il tag (vuoto se coincidono). Poi
   l'operatore chiude la sessione del supervisore e la riavvia, e quella del coordinatore se il
   progetto lo ha:

   ```bash
   git -C <checkout del tag> describe --tags --exact-match HEAD
   git -C <checkout> diff --stat '<tag nuovo>' origin/main -- docs/devloop/roles/ devloop/config.toml
   sudo -u <SUPERVISOR_USER> -H tmux kill-session -t '=devloop-supervisor-<progetto>'
   sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> supervisor
   sudo -u <COORDINATOR_USER> -H tmux kill-session -t '=devloop-coordinator-<progetto>'
   sudo bash <checkout del tag>/ops/host/start-role.sh --params <parametri> coordinator
   ```

   Il primo messaggio di ogni sessione nomina il checkout del suo runbook (`… of the checkout
   <checkout del tag>`): con `<checkout>` la sessione ha i runbook di `main`, e va riavviata da
   `<checkout del tag>`.

**Rollback.** A loop fermo, nella manutenzione del passo 1 se è stata aperta (riaperta con
`maintenance start` e le stesse `<sezioni>` se è già chiusa): `git -C <checkout del tag> checkout
--detach '<tag di prima>'`, da
cui si esegue tutto il resto; il rollback di ciascuna sezione eseguita al passo 3, dall'ultima
alla prima; `SOURCE_REF=<tag di prima>` in `<parametri>`; `setup-project.sh` e `check-host.sh`
come ai passi 3 e 4, che rimettono le copie di root di `ops/` del tag di prima; il pin del tag di
prima (`devloop --project <progetto> pin <tag di prima>`, che riusa la sua copia se c'è ancora,
[Rollback](../../docs/devloop/guide.md#rollback)); poi il passo 6, senza chiavi nuove (il
rollback delle sezioni le ha già tolte, prima del pin), e il passo 7 con `<tag di prima>` al posto
di `<tag nuovo>`, perché le sessioni tornino ai runbook del tag di prima. Come al passo 3, il
rollback di una sezione non apre né chiude la manutenzione; con la manutenzione del passo 1, il
passo 6 del rollback la chiude con `devloop --project <progetto> maintenance end` al posto di
`systemctl start <SERVICE_NAME>` (#731), e si verifica che il loop sia partito; con un tag di
prima senza #705 resta `systemctl start <SERVICE_NAME>`.
