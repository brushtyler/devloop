# ops: ricreare l'installazione di devloop e del supervisore

Questa guida porta una VM vuota fino a devloop e al suo supervisore attivi, spiega come
**migrare** l'installazione su un'altra macchina e come **riusarla per un altro progetto**. Gli
script sono parametrici (`params.env`) e idempotenti; i file dichiarativi descrivono
l'installazione in uso dal 2026-11-18.

**Nessun segreto nel repository.** Chiavi private delle GitHub App, token e login delle CLI degli
agent restano fuori: la guida spiega come ricrearli, e nessuno script li legge, li scrive o li
stampa.

Il funzionamento di devloop è descritto in [docs/devloop/guide.md](../docs/devloop/guide.md)
(in particolare *Run from a pinned installation*) e in
[docs/devloop/reference.md](../docs/devloop/reference.md) (*GitHub identities*); ruoli e
responsabilità in [ADR 0002](../docs/adr/0002-ruoli-e-responsabilita.md).

## I quattro ruoli

L'installazione separa i privilegi sull'host dall'esposizione a testo non controllato (issue, PR,
output degli agent), con i [quattro ruoli dell'ADR 0002](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-22-modello-a-quattro-ruoli-524-527).
Ogni ruolo agent ha un runbook, valido per qualunque CLI, con input, privilegi, compiti e
divieti:

| Ruolo | Utente sull'host | Privilegi | Runbook |
|---|---|---|---|
| **Operatore** | il suo | tutti: decisioni di persona, credenziali, login delle CLI, GitHub App; lancia l'agent dell'host | — |
| **Coordinatore** (ritirato, ADR 0013, passo 5) | nessuno: non si installa più (passo 10) | — | — |
| **Supervisore** | `supervisor` (`SUPERVISOR_USER`, passo 7; con `PROJECT`, `supervisor-<progetto>`) | la sua app; sull'host i comandi di `sudoers-supervisor` | [supervisor.md](../docs/devloop/roles/supervisor.md) |
| **Agent dell'host** | quello dell'operatore che lo lancia | `sudo` sull'host; nessuna scrittura su GitHub; legge solo procedure e script di `main`, mai issue, PR o output degli agent | [host.md](../docs/devloop/roles/host.md) |

devloop (dispatcher, preflight, implementer, reviewer) gira come `devloop` e `devloop-agent` e
non ha un runbook: le sue istruzioni sono i prompt di `devloop/prompts/`.

**Ruoli per progetto** ([ADR 0002, precisazione del
2026-11-24](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-ruoli-per-progetto-629)):
supervisore e coordinatore servono un solo progetto, anche quando l'host ne ha più di uno, e non
hanno nessun canale con i ruoli di altri progetti. Con `PROJECT` ciascuno ha la sua casella e la
sua sessione, e un utente per ruolo e per insieme di app (#643): i progetti dello stesso insieme
condividono l'utente del ruolo ([Più progetti sullo stesso host](#più-progetti-sullo-stesso-host)).

**Avvio di una sessione.** `ops/host/start-role.sh` avvia la sessione di un ruolo agent in tmux,
con l'utente del ruolo e il suo runbook come istruzioni iniziali. Resta lo strumento di base; per
avviare, fermare o spostare su un'altra CLI il supervisore la via raccomandata è il
comando dell'host `devloop --project <progetto> role` ([Il cambio di CLI dei
ruoli](#il-cambio-di-cli-dei-ruoli-753)), che lo usa dopo i controlli:

```bash
sudo bash ops/host/start-role.sh --dry-run supervisor     # stampa il comando senza avviarlo
sudo bash ops/host/start-role.sh supervisor
sudo bash ops/host/start-role.sh host --cli claude --model claude-opus-5-5
sudo -u supervisor -H tmux attach -t devloop-supervisor   # per entrare nella sessione
sudo -u supervisor -H tmux attach -t devloop-supervisor-devloop   # con PROJECT=devloop (#629)
sudo -u supervisor-widget -H tmux attach -t devloop-supervisor-widget   # con PROJECT=widget e gli utenti del #629
sudo -u supervisor-acme-devloop -H tmux attach -t devloop-supervisor-widget   # con l'insieme acme-devloop (#643)
```

- **Supervisore:** CLI e modello sono `kind` e `model` della tabella `[roles.supervisor]`, letta
  da `devloop/config.toml` del checkout con sopra l'overlay (`<state_dir>/config.local.toml`),
  come li compone devloop. Senza la tabella, o con `roles.supervisor` come chiave di un agent, lo
  script si ferma. La sessione gira con `SUPERVISOR_USER` nel suo clone (`SUPERVISOR_CLONE`): la
  directory fidata della CLI, mai la home (#621). Il primo messaggio gli dà la `key_dir` della
  sua app e il clone da cui conia i token (con la sorgente a parte, quello della sorgente, con un
  `cd`). Il coordinatore è ritirato (ADR 0013, passo 5): `start-role.sh` rifiuta il ruolo e si
  ferma.
- **Agent dell'host:** CLI e modello li sceglie l'operatore al lancio (`--cli`, `--model`). La
  sessione gira con l'utente dell'operatore che lancia lo script con `sudo` (`SUDO_USER`, quello
  che ha `sudo`), mai come root né come l'utente di un altro ruolo, nel checkout da cui parte lo
  script: va lanciato da un checkout di `main` aggiornato. Gli script di `ops/host/` per un
  progetto con `SOURCE_REF` li esegue invece dal checkout del tag del progetto ([Un altro
  progetto](#un-altro-progetto), #687).
- La CLI si cerca in `~/.local/bin` dell'utente del ruolo, poi in `/usr/local/bin`, `/usr/bin` e
  `/bin`, e parte interattiva con il modello e il runbook intero come primo messaggio:
  `claude --model <modello> <runbook>`, `codex --model <modello> <runbook>`,
  `agy --model <modello> -i <runbook>`. Il primo messaggio non passa dalla riga di comando di
  tmux, che rifiuta un comando oltre circa 16 KB (#621): lo script lo scrive in un file nuovo
  nella home dell'utente del ruolo (`~/.devloop-start-role-<ruolo>.XXXXXX`, suo, con modo 600) e
  la sessione lo legge, lo rimuove e lo passa alla CLI. Il limite di tmux non conta più; resta
  quello del kernel per un argomento (128 KiB con pagine di 4 KiB), l'unico modo in cui le CLI
  ricevono il primo messaggio di una sessione interattiva: oltre, lo script si ferma prima di
  avviare e lo dice.
- **Il runbook si rilegge senza domande (#1001).** Il supervisore con Claude Code parte con
  `claude --add-dir <SUPERVISOR_OPS_DIR>/roles --model <modello> <runbook>`: la copia installata
  dei runbook dei ruoli ([Le istruzioni persistenti dei
  ruoli](#le-istruzioni-persistenti-dei-ruoli-949)), che il ruolo rilegge dopo una compattazione,
  è fra le directory di lavoro della sessione, e la lettura non si ferma sulla domanda di Claude
  Code per le letture fuori dalle directory di lavoro («Allow this read outside the working
  directories?»). Solo quella directory: le altre letture fuori restano soggette alle domande,
  la copia resta di root e non scrivibile dall'utente del ruolo, e nessun permesso si salta.
  L'opzione precede `--model`, perché la sua lista di directory non prenda il primo messaggio.
  Claude Code chiede la fiducia anche per la directory aggiunta: la registra, una volta,
  `setup-supervisor.sh` per la sola copia dei runbook, come per il clone (#925), così un riavvio
  non si ferma sulla domanda «Is this a directory you created or one you trust?» (#1013).
  `check-host.sh` avvisa, per il supervisore con Claude Code, se manca quella fiducia o se
  `permissions.defaultMode` non è `"auto"`, che il controllo della CLI di `start-role.sh` esige
  e che il setup non scrive: è il modo di approvazione dell'operatore (ADR 0002).
  Senza la copia (un setup del ruolo di prima di #949) la sessione parte senza l'opzione, e lo
  script lo dice con un avviso: si riesegue `setup-supervisor.sh`. Codex non la riceve: nella sua
  sandbox `--add-dir` renderebbe la directory scrivibile, e `workspace-write` non chiede per le
  letture; l'agent dell'host nemmeno, perché lavora nel checkout che contiene i runbook. Il passo
  sull'host è in [host/migrate.md](host/migrate.md#i-runbook-dei-ruoli-fra-le-directory-di-lavoro-1001).
- **Il risveglio non si ferma per la memoria (#746).** Quando la memoria dell'host scarseggia,
  Claude Code ferma i comandi in background delle sue sessioni; in quella del supervisore quel
  comando è il risveglio (`role-wait.sh`), anche a riposo, e senza di esso il ruolo resta fermo
  con il segnale della sentinella non letto. Per il supervisore con Claude Code lo script avvia
  quindi la CLI con `CLAUDE_CODE_DISABLE_BG_SHELL_PRESSURE_REAP=1`
  nell'ambiente, l'impostazione che Claude Code indica per questo caso. È sicuro: il risveglio è
  un ciclo di attesa minuscolo, che fermato non libera memoria utile, e i runbook dei ruoli avviano
  in background solo il risveglio; i lavori pesanti (test, build, agent) li esegue `devloop run`,
  non i ruoli. Le altre CLI non la ricevono, né l'agent dell'host, che non ha un risveglio e può
  avviare altri comandi in background. Se il risveglio si ferma comunque, il ruolo lo riavvia da
  sé (i runbook, *Rest*), e il watchdog segnala come fermo il ruolo svegliato che non risponde.
- La sessione si chiama `devloop-<ruolo>-<progetto>` con `PROJECT`, `devloop-<ruolo>` senza
  (#629): le sessioni dello stesso ruolo di due progetti dell'host hanno nomi distinti, e
  ciascuna gira con l'utente del ruolo del suo progetto. Anche l'installazione con
  `PROJECT=devloop` prende il nome nuovo, `devloop-supervisor-devloop`, senza un parametro per tenere quello di prima. Se la sessione
  esiste già, lo script si ferma e dice come entrarci; con `PROJECT` si ferma anche se l'utente
  del ruolo ha ancora la sessione con il nome di prima (`devloop-<ruolo>`), e dice come
  chiuderla. Serve `tmux` sull'host (`apt-get install tmux`).
- **L'avvio si verifica (#745).** Per il supervisore, dopo aver creato la sessione,
  lo script aspetta che il ruolo sia partito davvero: il primo battito che `role-wait.sh` scrive
  in `$COORDINATION_DIR/heartbeat/<ruolo>`, o il suo stato di riposo in
  `$COORDINATION_DIR/rest/<ruolo>`, più recente dell'avvio, al più `--startup-timeout SECONDI`
  (300 per default). Più recente vuol dire anche un file diverso da quello di prima dell'avvio
  (inode e ora di modifica al nanosecondo): un battito della sessione precedente nello stesso
  secondo non basta. Solo allora dice «Sessione avviata». Se il limite scade, esce con un errore:
  le ultime righe del pannello (`tmux capture-pane`), il comando per entrare nella sessione, che
  resta aperta, e quello per chiuderla. Le righe del pannello passano dallo stesso filtro di
  `check-host.sh`: i valori dell'installazione diventano i nomi dei parametri, e ogni altro
  percorso assoluto `<percorso dell'host>`. Se nel pannello c'è la domanda di fiducia della cartella
  di Claude Code («Quick safety check: Is this a project you created or one you trust?»), lo dice,
  e ricorda che l'opzione preselezionata è «No, exit»: un Invio senza scegliere l'altra chiude la
  sessione. Se la sessione si chiude prima del battito (la CLI è uscita), lo script si ferma
  subito e lo dice. Nei messaggi il battito si nomina con il parametro, non con il percorso
  dell'host. La fiducia di Claude Code nella directory di lavoro la registra, una volta,
  `setup-supervisor.sh` (#925): `start-role.sh` non la scrive, e se manca
  (per esempio in un `~/.claude.json` che il setup non ha potuto aggiornare) la conferma resta
  all'operatore, nella sessione. Per `host` lo script dichiara solo la creazione della sessione tmux: l'agent
  dell'host non scrive battiti, e il suo avvio non si verifica (`--startup-timeout` non vale).
  `check-host.sh` segnala con un avviso un ruolo con la sessione tmux aperta ma senza battito
  recente (più vecchio di due periodi, come per il watchdog) né un riposo vivo, oppure (#1101)
  con una consegna della sveglia fallita (`heartbeat/supervisor.delivery-failed`), una sveglia
  consegnata senza risposta da più di 900 secondi o un'attesa normale il cui lock
  (`heartbeat/supervisor.lock`) non è più tenuto: con l'attesa viva distingue sessione aperta,
  attesa viva e ultima consegna riuscita. Per Codex (#1101, #1121), `start-role.sh` indica nel primo
  messaggio `role-wait.sh --role supervisor --deliver tmux --start-id <id>` (propagando l'ID di
  avvio anche nell'ambiente tmux della sessione, così resta attribuito anche se la shell della CLI
  filtra le variabili d'ambiente), che stacca l'attesa per la sola sessione del progetto, accorpa
  gli eventi ravvicinati, consegna al pannello solo quando è libero (mai su domande di approvazione
  o fiducia) e verifica dal pannello che il turno abbia accettato la sveglia senza lasciarla nella
  bozza di input (`bozza-non-inviata` / `turno-non-avviato` ripristinano il cursore e registrano
  `delivery-failed`); con `--verify-delivery` verifica all'avvio sessione aperta, battito
  attribuito alla nuova sessione, attesa viva e consegna riuscita di una sonda nella casella con
  riarmo attribuito. Come per il
  watchdog, il riposo vale solo se la sua attesa tiene il lock `$COORDINATION_DIR/rest/<ruolo>.lock`
  o, svegliato dalla sentinella, il ruolo riprende i battiti entro `REST_WAKE_TIMEOUT`; uno stato
  di riposo rimasto da una sessione finita non nasconde un ruolo fermo. La sessione del
  coordinatore, ritirato (ADR 0013, passo 5, #966), non si verifica più: un overlay che lo
  dichiara ancora è un errore di `check-host.sh` (passo 8). Un ruolo fermato dall'operatore con `devloop role stop` (#753) non è un errore (#819):
  `check-host.sh` legge lo stop `$COORDINATION_DIR/rest/<ruolo>.stopped` come il watchdog (di
  root, non più vecchio dell'ultimo battito e dell'ultimo riposo del ruolo) e, senza la sessione,
  dà una riga `ok` con l'ora dello stop e il comando che lo riavvia, `devloop --project <progetto>
  role start <ruolo>`; le altre verifiche del ruolo restano, perché lo stop non lo spegne.
- Per il supervisore il primo messaggio nomina il repository e dice che il ruolo serve solo quel
  progetto, senza canali con i ruoli di altri progetti (#629).
- Per il supervisore, prima del runbook, lo script passa i valori dell'installazione (lo
  `state_dir`, la casella, la sua cartella `to-supervisor/` e quella dell'operatore
  `to-operator/`, lo script delle caselle, la sua sveglia) e chiede di cominciare dalla sezione
  *At startup* del runbook: una sessione nuova, anche di un'altra CLI, li segue senza istruzioni
  dell'operatore. Il coordinatore è ritirato (ADR 0013, passo 5, #966): `start-role.sh` non lo
  avvia, e lo dice; da #992 il primo messaggio non nomina il coordinatore né `to-coordinator/`, e
  il runbook del supervisore applica sempre la sua sezione *Without the coordinator*.

**Canale fra supervisore e coordinatore** (#543). I runbook descrivono come si parlano, come
sorveglia ciascuno e cosa fa all'avvio:

- **su GitHub**, per ciò che va tracciato: `agent:needs-operator` con un commento, o un'issue con
  le sue prove. Anche lo stato del lavoro (cosa è in corso, cosa aspetta l'operatore) sta su
  GitHub, nel diario del progetto (#76 per devloop) e nelle issue, mai in un file locale;
- **la casella**, per gli avvisi rapidi, sempre disponibile anche senza GitHub:
  `COORDINATION_DIR` (`/var/lib/devloop-coordination`; con `PROJECT`,
  `/var/lib/devloop-coordination-<progetto>`), con `to-supervisor/` e `to-operator/` (#663),
  ciascuna con `done/`, tutte `root:devloop-roles` (`COORDINATION_GROUP`; con `PROJECT`,
  `devloop-roles-<progetto>`) 2770; `COORDINATION_DIR` stessa è 3770, con lo sticky bit (#685).
  `to-coordinator/` del coordinatore ritirato non c'è più: `mailbox.sh` la rifiuta, e i setup non
  la creano (#994, [host/migrate.md](host/migrate.md#la-casella-del-coordinatore-tolta-994)).
  Nel gruppo c'è solo il supervisore del progetto, non `devloop` né `devloop-agent` né i ruoli di altri progetti. Un file per messaggio, con un
  nome univoco (data e ora UTC più un suffisso casuale), pubblicato con una rinomina atomica da
  un file temporaneo che comincia con `.`; il destinatario lo legge, poi lo sposta in `done/` o
  lo rimuove. La casella serve solo per gli avvisi, non per lo stato. Lo script delle caselle
  `ops/host/mailbox.sh` (#707), nelle copie di root dei ruoli accanto a `role-wait.sh`, fa tutto
  questo: `send --to supervisor|operator` pubblica, con una riga di testa con chi
  scrive e il progetto, e rifiuta un testo con un token o una chiave; `list`, `show <id>` e
  `done <id>` sono dei ruoli, sulla propria casella (`show` non sposta: «leggi, agisci, poi
  sposta»), e dicono il proprietario del file, cioè chi l'ha scritto davvero; `prune`, come root,
  toglie dalle `done/` delle due caselle i messaggi più vecchi di `MAILBOX_DONE_DAYS` giorni (30),
  con il timer `devloop-mailbox-prune@<progetto>`, una volta al giorno, che installa
  `setup-supervisor.sh` e `check-host.sh` verifica. Su un host con i ruoli già installati lo si aggiunge come in
  [host/migrate.md](host/migrate.md#script-delle-caselle-e-pulizia-di-done-707);
- **la cartella dell'operatore** (#663), `to-operator/` della casella: i ruoli ci lasciano le
  comunicazioni per l'operatore che non vanno su GitHub (domande, scelte con le opzioni,
  segnalazioni), ciascuna con il ruolo, il progetto e l'issue o la PR a cui si riferisce. Ci
  scrive il coordinatore; il supervisore solo quando scrive all'operatore direttamente (il
  coordinatore non ha letto un suo messaggio da 15 minuti, o un'emergenza di sicurezza); il
  watchdog dei ruoli il suo avviso all'operatore, con il supervisore fermo (#744, #967). La legge
  solo l'operatore, dalla sua shell come root, che sposta i messaggi letti in `to-operator/done/`
  o li rimuove: `sudo bash <copia di root>/host/mailbox.sh read` li stampa e li sposta subito;
  nessun ruolo la legge (lo script rifiuta `list`, `show` e `read` di `to-operator/` a chi non è
  root), e il risveglio dei ruoli non la guarda. Su un host con i
  ruoli già installati la si aggiunge come in
  [host/migrate.md](host/migrate.md#cartella-to-operator-della-casella-663). Oltre all'operatore
  la legge e la archivia, con `list`, `show` e `done` dello script e nient'altro, l'**utente
  lettore** che l'operatore indica nell'overlay con `[mailbox] operator_reader` (#955, ADR 0013,
  punto 8: l'utente del piano di controllo); `setup-supervisor.sh` ne scrive il nome in
  `$COORDINATION_DIR/operator-reader` e gli dà le ACL su `to-operator/`, e senza la chiave nulla
  cambia ([host/migrate.md](host/migrate.md#lutente-lettore-di-to-operator-955));
- **la sorveglianza**: il supervisore segue il flusso continuo, il coordinatore solo i suoi
  eventi e un controllo periodico, ciascuno con il risveglio dei ruoli `ops/host/role-wait.sh
  --role supervisor|coordinator` (#602; il ramo del coordinatore resta finché le issue dei
  servizi condivisi non lo tolgono, passo 10), che a ogni avvio scrive il battito del ruolo in `heartbeat/` della casella. GitHub lo
  legge solo `devloop run`, che ne scrive gli eventi nel **flusso degli eventi** dello
  state_dir (#683, "Il flusso degli eventi" qui sotto); i risvegli lo leggono come utente del
  ruolo, con un'ACL di sola lettura, senza eseguire `devloop watch`;
- **il watchdog dei ruoli** (#602): il timer `devloop-role-watchdog@<progetto>`, ogni 5 minuti,
  controlla il battito del supervisore e, quando è fermo, lo dice all'operatore, in
  `to-operator/` e con `devloop notify`, e nella casella del supervisore (#967; passo 10,
  "Watchdog dei ruoli");
- **il riposo** (#684): a coda vuota un ruolo entra in riposo e non batte; lo sveglia la
  sentinella `devloop-role-sentinel@<progetto>`, e il loop non avvia lavoro nuovo finché un ruolo
  riposa (passo 10, "Il riposo dei ruoli");
- **la pausa** (#685): l'operatore ferma tutto, anche con issue e PR aperte, con `devloop
  --project <progetto> pause`, e lo fa ripartire con `resume`; i ruoli aspettano in pausa (passo
  10, "La pausa dell'operatore"), o con `pause --roles-off` hanno le sessioni chiuse, che `resume`
  riavvia (#748, passo 10, "I ruoli spenti per ordine dell'operatore");
- **il riavvio dell'host** (#926): l'unità `devloop-role-boot@<progetto>` riapre le sessioni dei
  ruoli accesi dopo il servizio, salvo la pausa, la manutenzione e un ruolo fermato dall'operatore
  (passo 10, "Le sessioni dei ruoli all'avvio dell'host");
- **il riavvio periodico** (#950, spento per default): con `ROLE_RESTART_HOUR` l'unità
  `devloop-role-restart@<progetto>` riavvia una volta al giorno le sole sessioni dei ruoli a
  riposo, e rinvia al giorno dopo un ruolo occupato (passo 10, "Il riavvio periodico delle
  sessioni dei ruoli");
- **la manutenzione dell'host** (#705): un passo sull'host si apre con `devloop --project
  <progetto> maintenance start "<sezioni>"` e si chiude con `maintenance end`; nel frattempo
  `devloop run` non fa tick, `devloop pin` si rifiuta e i ruoli aspettano in manutenzione (passo
  10, "La manutenzione dell'host");
- **l'avvio**: ogni ruolo rilegge la sua casella, il diario (#76) e il riepilogo (#316), poi
  riprende a sorvegliare.

**Passi sull'host.** Il `host_step` di una PR nomina una sezione di
[host/migrate.md](host/migrate.md) o uno script di `ops/host/`, mai comandi liberi, e il reviewer
verifica che esista e descriva il passo
([docs/devloop/guide.md](../docs/devloop/guide.md#step-on-the-host)). Dopo il merge, l'operatore
lancia l'agent dell'host, che esegue solo quella sezione o quello script, dalla versione su
`main`.

## Il cambio di CLI dei ruoli (#753)

Il supervisore può passare da una CLI a un'altra, per esempio da Claude Code a
Codex quando la quota di un fornitore sta finendo, con un comando dell'host, alle condizioni
dell'[ADR 0002, decisioni riservate all'operatore](../docs/adr/0002-ruoli-e-responsabilita.md#decisioni-riservate-alloperatore)
(modificata il 2026-12-01 da #753). Il comando lo esegue solo l'operatore, come root (`devloop`
si riesegue con `sudo`); nessun ruolo ha una regola di sudo per lui, e un ruolo non cambia mai la
propria CLI. L'app GitHub del ruolo non cambia: il ruolo firma sempre con la sua app, qualunque
CLI lo esegua. I ruoli interni di devloop (implementer, reviewer, controllo di prontezza,
advisory, conclave) restano fuori: si cambiano come un blocco unico di configurazione, per i
vincoli di indipendenza fra autori e reviewer.

```bash
devloop --project <progetto> role status
devloop --project <progetto> role switch supervisor --cli codex --model gpt-6.1-sol --effort high --dry-run
devloop --project <progetto> role switch supervisor --cli codex --model gpt-6.1-sol --effort high
devloop --project <progetto> role switch supervisor --model claude-sonnet-5-5
devloop --project <progetto> role switch supervisor --effort medium
devloop --project <progetto> role retry supervisor
devloop --project <progetto> role rollback supervisor
devloop --project <progetto> role switch host --cli codex --model gpt-6.1-sol
devloop --project <progetto> role stop supervisor
devloop --project <progetto> role start supervisor
```

Il coordinatore è ritirato ([ADR
0013](../docs/adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione),
passo 5): dal #992 il comando non lo conosce più. Un nome di ruolo `coordinator` è rifiutato,
con ogni sottocomando, con un messaggio che rimanda all'ADR, prima di cambiare qualcosa; `role
disable coordinator` e `role enable coordinator`, che lo spegnevano e lo riaccendevano (#751),
sono tolti, e `role disable` o `role enable` rispondono allo stesso modo. `role status`, `role
boot`, `role restart`, `pause --roles-off`, `resume` e `maintenance start` guardano il solo
supervisore, anche se l'overlay o il file del progetto nominano ancora il coordinatore; uno stato
dei ruoli spenti scritto prima (`ruoli-spenti supervisor coordinator`) vale ancora, e `resume`
riavvia solo il supervisore. Un coordinatore ancora acceso si spegne a mano, con [Il coordinatore
tolto (ADR 0013, passo 5, #938)](host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938).

`role boot` non è dell'operatore: lo esegue l'unità `devloop-role-boot@<progetto>` all'avvio
dell'host, per riaprire la sessione del supervisore (#926, passo 10, "Le sessioni dei ruoli
all'avvio dell'host"). Neanche `role restart`: lo esegue l'unità `devloop-role-restart@<progetto>`,
solo con `ROLE_RESTART_HOUR` (#950, passo 10, "Il riavvio periodico delle sessioni dei ruoli").

### Preparare una CLI per un ruolo

Prima di passare a una CLI, l'utente del ruolo (`SUPERVISOR_USER`) la prepara
una volta; se manca un passo, la sessione si ferma su una domanda o non riesce a lavorare. Il
comando li verifica in locale, senza avviare la CLI né consumare un turno di modello
(`ops_cli_readiness` di `ops/lib.sh`, con `start-role.sh --check`), e `check-host.sh` dice per ogni
utente di ruolo quali CLI sono pronte, così l'operatore sa in anticipo verso cosa può passare:

1. **Installata**, nel `PATH` della sessione di `start-role.sh`: `~/.local/bin` dell'utente,
   `/usr/local/bin`, `/usr/bin` o `/bin`.
2. **Il login**, interattivo e fatto dall'operatore: `sudo -iu <utente>`, poi `claude` e `/login`, o
   `codex login`. Il comando ne verifica solo la presenza (`~/.claude/.credentials.json`,
   `~/.codex/auth.json`), senza leggerne né stamparne i valori.
3. **La fiducia nella directory di lavoro** del ruolo, il suo clone (`SUPERVISOR_CLONE`): per
   Claude Code la risposta alla domanda di fiducia della cartella (#745; `~/.claude.json`,
   `hasTrustDialogAccepted`), che `setup-supervisor.sh` registra una volta per il solo clone del
   ruolo (#925), o che
   l'operatore conferma nella sessione; per Codex
   `[projects."<clone>"] trust_level = "trusted"` in `~/.codex/config.toml`.
4. **Un modo di approvazione ammesso**: la sessione approva da sola i comandi solo entro il
   perimetro del ruolo (il suo clone, la casella fra i ruoli, dove scrive anche in `to-operator/`
   ma non la legge, gli script dei token del ruolo e i comandi del suo runbook):
   - Claude Code: la modalità auto, `permissions.defaultMode = "auto"` in `~/.claude/settings.json`
     (le impostazioni del progetto e locali del clone, se ci sono, valgono sopra); mai
     `bypassPermissions`, e `additionalDirectories` solo dentro il perimetro;
   - Codex: Auto-review con la sandbox attiva, in `~/.codex/config.toml` (o nel profilo di
     `profile`): `approval_policy = "on-request"`, `approvals_reviewer = "auto_review"` e
     `sandbox_mode = "workspace-write"`, con `[sandbox_workspace_write] writable_roots` solo
     dentro il perimetro; mai `--dangerously-bypass-approvals-and-sandbox` né una configurazione
     che spenga la sandbox. Vale la configurazione che Codex carica nel clone: un
     `.codex/config.toml` del progetto, dalla sua radice (la directory più vicina con uno dei
     `project_root_markers` di `~/.codex/config.toml`, per default `.git`) al clone, prevale su
     quello della home, e il controllo lo legge. In più `start-role.sh` avvia codex per
     il supervisore con `--sandbox workspace-write --ask-for-approval on-request`,
     che prevalgono su ogni file;
   - agy non è ammessa per il supervisore finché non è provata: `role switch --cli agy`
     rifiuta. Per l'agent dell'host se ne verifica solo l'installazione.

### Le istruzioni persistenti dei ruoli (#949)

Le sessioni di supervisore e coordinatore durano a lungo, e la CLI compatta il loro contesto
quando si riempie: il runbook, letto una volta all'avvio come primo messaggio, resta solo come
riassunto. `setup-supervisor.sh` installa (il coordinatore è ritirato, #966), per ciascuna CLI
ammessa per i ruoli, anche quella che il ruolo non usa ancora (l'operatore può spostarlo dall'una
all'altra):

- nella copia di root del ruolo (`SUPERVISOR_OPS_DIR`), di root e in sola
  lettura per il ruolo, la **copia stabile del runbook**, `roles/<ruolo>.md`, dal checkout da cui
  gira il setup, e il **blocco delle istruzioni persistenti**, `roles/<ruolo>-instructions.md`,
  dal modello `ops/host/role-instructions.md`: le regole essenziali del ruolo, il percorso della
  copia e la regola «dopo una compattazione, o se non ricordi il runbook, rileggilo»;
- quel blocco, per ruolo e progetto, nel file di istruzioni che la CLI ricarica sempre, e, dove
  la CLI lo permette, un hook che lo rimette nel contesto dopo una compattazione:

| CLI | Istruzioni persistenti | Dopo la compattazione |
|---|---|---|
| Claude Code | `CLAUDE.local.md` del clone del ruolo, escluso da git con `.git/info/exclude` | hook `SessionStart` con `matcher` `compact` in `~/.claude/settings.json`: stampa il blocco e la copia del runbook, che la CLI rimette nel contesto |
| Codex | `~/.codex/AGENTS.md`, le istruzioni globali, che Codex aggiunge a quelle del progetto | nessun hook: basta il blocco |
| agy | non ammessa per i ruoli | — |

Il blocco si aggiunge in fondo al file o sostituisce quello dello stesso ruolo e progetto, fra le
righe
`<!-- devloop-role-instructions begin <ruolo> <repository> … -->` e
`<!-- devloop-role-instructions end <ruolo> <repository> -->`:
il resto del file resta com'è, e `CLAUDE.md` e `AGENTS.md` versionati del clone non cambiano.
Claude Code legge da sé `AGENTS.md` e `.claude/AGENTS.md` del clone e delle directory superiori
solo se non trova `CLAUDE.md` né `CLAUDE.local.md`: il blocco di `CLAUDE.local.md` importa quelli
di ogni livello, dal clone alla radice, che non ha `CLAUDE.md` né `.claude/CLAUDE.md` (né, sopra il
clone, `CLAUDE.local.md`), con un percorso relativo (`@AGENTS.md`, `@.claude/AGENTS.md`,
`@../AGENTS.md`, …), perché le istruzioni che la CLI caricava prima del setup restino nel
contesto; se poi un livello aggiunge `CLAUDE.md`, o toglie `AGENTS.md`, rieseguire il setup
aggiorna gli import.
Codex legge dal clone un solo file per directory, `AGENTS.md`, versionato: per questo il suo
blocco sta nelle istruzioni globali. Un utente di ruolo che serve più progetti ha un blocco e un
hook per progetto; l'hook stampa solo nella sessione che lavora nel clone del suo progetto
(`CLAUDE_PROJECT_DIR`), e il blocco dice a quale sessione si applica. L'hook di devloop si
riconosce dal comando, che comincia con
`: devloop-role-compact <ruolo> <repository>;`:
il setup lo sostituisce, e gli altri hook restano.
I file dell'utente del ruolo si scrivono come quell'utente, mai come root nella sua home; un file
che non si scrive senza rischio (un link, un JSON non valido, un blocco a metà) o un
`~/.codex/AGENTS.override.md`, che Codex legge al posto di `AGENTS.md`, è un passo a mano, che lo
script dice. La copia del runbook si aggiorna rieseguendo il setup del ruolo, come le altre copie
di root ([host/migrate.md](host/migrate.md#le-istruzioni-persistenti-dei-ruoli-949)). Cosa fa il
ruolo dopo una compattazione lo dice il suo runbook, nella sezione *After a compaction*.
Le restrizioni dei permessi dopo una compattazione si provano senza toccare la sessione del
ruolo, in una sessione di prova separata con file sintetici, una casella e un battito di prova,
preparata da `host/compact-trial.sh` ([host/migrate.md](host/migrate.md#il-collaudo-isolato-dei-ruoli-dopo-la-compattazione-1197)).

### Il cambio

`role switch <ruolo> [--cli <claude|codex>] [--model <modello>] [--effort <effort>] [--provider <fornitore>]`:

Con #1117 `[roles.supervisor]` accetta la chiave facoltativa `effort`, validata per CLI e per
progetto, senza modificare i file condivisi dell'utente del ruolo (`~/.claude/settings.json`,
`~/.codex/config.toml`): `claude` ammette `low`, `medium`, `high`, `max`; `codex` ammette
`minimal`, `low`, `medium`, `high`, `xhigh`. È possibile cambiare anche solo `--model` o solo
`--effort` sullo stesso fornitore (omettendo `--cli`, che resta quello attuale; cambiare CLI
richiede `--model`). `start-role.sh` passa l'effort per sessione sulle opzioni della CLI
(`--effort <effort>` per Claude Code, `-c model_reasoning_effort="<effort>"` per Codex), così due
progetti sullo stesso `SUPERVISOR_USER` possono usare effort diversi. Se `effort` manca
nell'overlay, la configurazione precedente resta compatibile.

1. prende il lock del progetto (`devloop-role-restart-<progetto>.lock`, #950, #1098) per
   serializzare il cambio con altri cambi, `pause`, `maintenance start`, `role stop` e `role
   restart`, e controlla i blocchi dell'operatore (rifiuta in manutenzione, con `pause --roles-off`
   e se il ruolo è fermato con `role stop`); controlla prima la compatibilità del profilo (CLI,
   modello, effort e fornitore), i prerequisiti della CLI nuova e l'accesso
   agli helper del ruolo per l'utente del ruolo (`start-role.sh --check`, #1098, #1117), e che i processi
   residui della CLI di prima siano attribuibili alla sessione del progetto; se manca qualcosa esce
   senza cambiare nulla, con il passo da fare;
2. salva una copia dell'overlay accanto a lui,
   `config.local.toml.role-<ora UTC>-<azione>-<ruolo>.bak`, con il suo proprietario, il suo modo e
   la sua ACL (#885, #1098), registra in modo durevole lo stato del cambio in
   `$COORDINATION_DIR/rest/supervisor.switch` (di root, 644, compresi `old_effort` e `new_effort`)
   e cambia sul posto `name`, `kind`, `provider` (per default `anthropic` per claude, `openai` per
   codex), `model` ed `effort` (se impostato; tolto se si cambia CLI senza `--effort`) di
   `[roles.<ruolo>]`; il resto dell'overlay, commenti compresi, non cambia, e la modifica si
   verifica rileggendolo. L'overlay nuovo si scrive in un temporaneo accanto, con il proprietario,
   il modo e l'ACL di quello di prima, comprese le voci che danno la lettura agli utenti dei ruoli
   (#885); se una delle tre copie non riesce, il comando esce senza modifiche;
3. riavvia il servizio del progetto come `systemctl stop` + `start`: lo stop aspetta che devloop
   finisca il tick e le azioni in corso, senza interromperle; poi controlla che sia attivo. Durante
   la pausa dell'operatore il servizio resta fermo, e legge l'overlay nuovo alla ripresa. Il
   dispatcher registra il cambio come cambio di chiavi di fiducia al riavvio;
4. chiude la sessione del ruolo e i processi residui della CLI di prima dell'utente del ruolo,
   come i demoni di Codex (`codex app-server`), che sopravvivono alla sessione;
5. avvia la sessione nuova con `start-role.sh`, aspettando il primo battito (#745) nuovo e
   attribuibile alla nuova sessione (`DEVLOOP_ROLE_START_ID` e `heartbeat/supervisor.session`,
   #1098), poi verifica la salute finale (overlay coerente, servizio attivo salvo pausa, sessione
   aperta e battito o riposo presente) e rimuove lo stato del cambio;
6. scrive l'esito, con i valori vecchi e nuovi e la copia, nell'output e nel journal
   (`journalctl -t devloop-role`).

`--dry-run` esegue i soli controlli, che non cambiano nulla, e mostra il **profilo richiesto**, il
**profilo effettivo previsto**, l'**origine della configurazione** (e `effort sconosciuto` quando
la CLI non lo attesta) e i passi senza eseguirli. Lo stesso fa `devloop --project <progetto> role
status` per la sessione attiva o al prossimo avvio, indicando `effort sconosciuto` quando la CLI
non attesta l'effort effettivo.

**Profili predisposti e selezione rapida (#1118).** Sopra l'effort per progetto di #1117,
`[roles.supervisor.profiles.<nome>]` conserva profili già predisposti per progetto (ad esempio
`ordinary` con `effort = "medium"` come profilo pilota del lavoro ordinario, restando una scelta di
configurazione, ed `escalation` con `effort = "high"` per le escalation che lo richiedono), mentre
`profile` in `[roles.supervisor]` registra il profilo predisposto attivo:

- la **definizione** resta separata dalla selezione: i profili si configurano in
  `[roles.supervisor.profiles.<nome>]` nell'overlay o con `devloop --project <progetto> role profile
  set supervisor <nome> [--cli ...] [--model ...] [--effort ...] [--provider ...] [--dry-run]` (che
  valida compatibilità e reversibilità — inclusa la stabilità del fornitore — salva la copia
  dell'overlay e non tocca la sessione attiva) e si elencano con `role profile list supervisor`;
- la **selezione rapida** usa `devloop --project <progetto> role select supervisor <nome> [--dry-run]`,
  che non accetta `--cli`, `--model`, `--effort` né `--provider` e riusa lo stesso percorso di cambio
  di `role switch` (lock per progetto, controlli di compatibilità e prerequisiti sull'intera
  configurazione candidata compresi tutti i profili predisposti, copia dell'overlay, stato durevole
  con `old_profile`/`new_profile` quando coinvolge un profilo predisposto, riavvio del servizio,
  chiusura dei soli processi del progetto, avvio verificato, `role retry` e `role rollback`);
- `role status`, `--dry-run` e `start-role.sh --check --profile <nome> supervisor` mostrano profilo
  richiesto, profilo effettivo e origine (`profilo predisposto '<nome>' (overlay
  [roles.supervisor.profiles.<nome>])`), oltre all'elenco dei profili predisposti configurati;
- i profili del preflight, dell'implementer e dei reviewer seguono le loro regole
  ([ADR 0010](../docs/adr/0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md), sezioni 5.1 e 6)
  e restano separati da quelli del supervisore.

I passi sull'host e la verifica sulle CLI reali sono in
[host/migrate.md, «Effort esplicito del supervisore per progetto
(#1117)»](host/migrate.md#effort-esplicito-del-supervisore-per-progetto-1117) e
[host/migrate.md, «Profili predisposti del supervisore e selezione rapida
(#1118)»](host/migrate.md#profili-predisposti-del-supervisore-e-selezione-rapida-1118).

**Processi residui.** Si terminano solo i processi attribuibili alla sessione del progetto: i suoi,
e quelli della CLI di prima dell'utente del ruolo venuti da lei. `start-role.sh` mette nell'ambiente
della sessione `DEVLOOP_ROLE_SESSION`, il suo nome, che la CLI e i suoi demoni ereditano e
conservano anche dopo la chiusura della sessione; il comando lo legge nell'ambiente di ogni
processo. Un utente di ruolo può servire più progetti dello stesso insieme di app (#643): i
processi venuti dalla sessione di un altro progetto restano, anche quando quella sessione è già
chiusa, e restano intatti anche i processi vivi dentro un'altra sessione tmux aperta (per esempio
una sessione di configurazione separata di un altro progetto sullo stesso utente, #1098). Invece un
processo della CLI senza la sessione da cui viene (avviato a mano fuori da tmux, o da una sessione
avviata prima di #753) ha un'appartenenza incerta: il comando rifiuta il cambio prima di modificare
overlay, servizio o sessioni, lasciando il processo intatto e dicendo l'intervento a mano.
Per `role switch host` si chiude solo la sessione dell'agent dell'host: i processi dell'utente
dell'operatore restano.

**L'agent dell'host.** `role switch host --cli <claude|codex|agy> --model <modello>` sostituisce
la sola sessione dell'agent dell'host, dell'utente dell'operatore che lancia `devloop` con `sudo`
(`SUDO_USER`, come `start-role.sh`), senza toccare overlay e servizio e senza aspettare battiti;
rifiuta se l'utente dell'operatore non si determina.

**Dopo un cambio** la sessione nuova non conosce la conversazione della precedente: riparte da *At
startup* del runbook, dalle caselle e da GitHub, dove sta lo stato del lavoro.

### Tornare alla CLI di prima

È un altro cambio: `role switch <ruolo> --cli <CLI di prima> --model <modello di prima>`. La CLI
di prima è già preparata, e la copia dell'overlay del cambio ne ha i valori. Ogni cambio salva la
sua copia; le copie restano nello state_dir finché l'operatore non le toglie.

### Recupero a mano dopo un cambio fallito

Un cambio fallito a metà non si ripristina da solo: il comando si ferma, esce con 2, lascia in
`$COORDINATION_DIR/rest/supervisor.switch` lo stato durevole (fase raggiunta, tentativi, contatore
dei retry, copia dell'overlay e diagnosi, #1098) e scrive nell'output e nel journal la copia
dell'overlay, i passi fatti e quello fallito; se a non partire è la sessione nuova, `start-role.sh`
la lascia aperta per la diagnosi (mostrando anche eventuali errori di accesso agli helper del ruolo)
e dice come entrarci.

**Vedere lo stato e riprendere dopo un'interruzione (#1098):**

- **`devloop --project <progetto> role status`** mostra, oltre a configurazione, sessione e stop,
  l'eventuale cambio interrotto o fallito: profilo di partenza e di destinazione, fase raggiunta,
  tentativi, retry usati (`0/1` o `1/1`), copia dell'overlay, motivo e comandi di ripresa;
- **`devloop --project <progetto> role retry supervisor`** consente **un solo retry esplicito** per
  cambio, riprendendo dalla fase raggiunta e riutilizzando il timeout di avvio di `start-role.sh`.
  Il contatore è durevole: interrompere e rilanciare `role switch`, `role start` o `role retry` non
  lo azzera. Esaurito il retry (`1/1`), il comando si ferma con diagnosi e percorso di ripristino
  esplicito, senza rollback automatico;
- **`devloop --project <progetto> role rollback supervisor`** ripristina l'overlay dalla copia
  conservata (con proprietario, modo e ACL), riavvia il servizio (salvo la pausa dell'operatore),
  chiude la sessione fallita e i soli processi attribuibili, avvia il profilo precedente e ne
  verifica la salute (overlay coerente, servizio attivo salvo pausa, sessione aperta e nuovo battito
  o riposo). Se fallisce anche il ripristino del profilo precedente, il comando registra lo stato e
  segnala esplicitamente che **entrambi i profili disponibili sono bloccati**, con le diagnosi di
  entrambi;
- **stop durante il recupero (`--clear-stop`)**: se l'operatore ha eseguito `role stop supervisor`
  mentre un cambio è ancora pendente, `role start` rifiuta comunque lo stato pendente senza azzerare
  i contatori e `role retry` / `role rollback` rispettano lo stop finché non viene revocato. Per
  revocare esplicitamente lo stop (togliendo `rest/supervisor.stopped` e chiudendo la misura
  temporanea `role-stop:supervisor`) e riprendere conservando stato e contatore del cambio, passare
  `--clear-stop` a `role retry supervisor --clear-stop` (se il retry è disponibile) oppure a `role
  rollback supervisor --clear-stop` (anche `role status` mostra il comando con `--clear-stop`).

Quando serve intervenire prima di `role retry` o `role rollback`:

- **il servizio non riparte** con l'overlay nuovo: leggere `run.log` dello state_dir e
  `journalctl -u devloop@<progetto>`; eseguire `role rollback supervisor` (oppure a mano, a
  servizio fermo, rimettere la copia conservando ACL e permessi, poi `systemctl start
  devloop@<progetto>` e `role start <ruolo>`);
- **la sessione o i processi non si chiudono**: chiuderli a mano (`sudo -u <utente> -H tmux
  kill-session -t =<sessione>`, `sudo kill <pid>`), poi `role retry supervisor` o `role rollback
  supervisor`;
- **la sessione nuova non parte** (o mancano permessi sugli helper): entrarci, verificare gli
  helper con `start-role.sh --params <parametri> --check-helpers supervisor`, correggere la causa,
  poi `role retry supervisor` (una volta) oppure `role rollback supervisor`.

Il passo sull'host per il recupero del cambio di profilo è in [host/migrate.md, «Ripristino del
supervisore se il cambio di profilo fallisce
(#1098)»](host/migrate.md#ripristino-del-supervisore-se-il-cambio-di-profilo-fallisce-1098).

### Fermare un ruolo e cambiare assetto

Sono due cose diverse:

- **`role stop <ruolo>`** ferma il ruolo senza toccare la configurazione: scrive come root
  `$COORDINATION_DIR/rest/<ruolo>.stopped` (con l'ora e l'autore) e chiude la sessione e i processi
  residui. Il ruolo resta acceso nell'overlay, quindi il progetto si aspetta che ci sia: il watchdog
  lo riporta **fermo**, con la causa «fermato dall'operatore» invece di un ruolo caduto, e avvisa
  l'altro ruolo come per ogni ruolo fermo (i runbook, *Stopped roles*). Fuori dalla pausa resta
  un'anomalia: il ruolo serve, e qualcuno deve riavviarlo con **`role start <ruolo>`**, che
  controlla i prerequisiti, toglie lo stop e avvia la sessione aspettando il primo battito.
  `check-host.sh` dice lo stop con una riga `ok`, non con l'errore della sessione che manca (#819).
- **Cambiare assetto**, cioè togliere il supervisore dal progetto o rimetterlo, è un cambio
  dell'overlay a mano, con il servizio fermo ([docs/devloop/guide.md, «Role setups of a
  project»](../docs/devloop/guide.md#role-setups-of-a-project)). `role disable coordinator` e
  `role enable coordinator`, che toglievano e rimettevano il coordinatore (#751), sono tolti con
  il ruolo (ADR 0013, passo 5, #992).

`role stop`, come `pause`, accetta `--reason "<motivo>"` e `--until "<fine>"` (una data
`AAAA-MM-GG` o una condizione scritta) e registra la misura temporanea nello `state_dir`; `role
start`, come `resume` (e `role retry --clear-stop` o `role rollback --clear-stop` durante un cambio
di profilo interrotto), chiude la registrazione. `devloop status` e il riepilogo la ricordano
finché resta, e una data passata porta un avviso all'operatore, mai un ripristino
([docs/devloop/guide.md, «Temporary measures»](../docs/devloop/guide.md#temporary-measures),
#838). Una misura `role-disable:coordinator` registrata prima di #992 si chiude a mano, con
`devloop measure close`.

Tutti i sottocomandi si rifiutano durante la manutenzione dell'host e con i ruoli spenti di
`pause --roles-off`. Il comando nuovo si installa con `setup-devloop.sh` ([host/migrate.md, «Il
cambio di CLI dei ruoli (#753)»](host/migrate.md#il-cambio-di-cli-dei-ruoli-753); per #992, [«I
comandi dei ruoli senza il coordinatore
(#992)»](host/migrate.md#i-comandi-dei-ruoli-senza-il-coordinatore-992)).

## Contenuto

```
ops/
  README.md                  questa guida
  params.env.example         i parametri: copiarlo in ops/params.env (locale: git lo ignora)
  lib.sh                     funzioni comuni agli script (parametri, --dry-run, conferme)
  host/
    setup-devloop.sh         pacchetti, utente devloop, clone, state_dir e log, overlay d'esempio,
                             key_dir e ~/.claude, ~/.codex 700, impostazioni di Claude Code, unità
    setup-agent-user.sh      utente degli agent (devloop-agent): home, file e binari delle CLI
                             di root, ACL su state_dir, worktree e sessioni, sudoers dell'avvio
                             degli agent; --unseal per installare e aggiornare le CLI
    setup-supervisor.sh      utente supervisor, ACL di attraversamento su /home/<devloop> e di
                             lettura su overlay, file di progetto e flusso degli eventi, casella
                             fra i ruoli, sudoers, clone, key_dir 700, impostazioni di Claude Code,
                             copia di root della sveglia e di mailbox.sh, la pulizia di done/
                             delle caselle (#707)
    setup-project.sh         un progetto con un solo comando: i quattro setup-*.sh nell'ordine,
                             prima tutti con --dry-run, poi con una sola conferma, e i passi a
                             mano rimasti in un solo blocco (#643)
    apply-params.sh          un parametro cambiato senza rieseguire i setup: rigenera solo i file
                             che dipendono dai parametri, dalla revisione registrata da cui sono
                             installati; --adopt registra quella di un file di prima (#740)
    role-wait.sh             il risveglio del solo supervisore (--role supervisor, #991): esce sui
                             eventi del flusso degli eventi, su un messaggio nella casella o
                             alla fine del periodo, e a ogni avvio scrive il battito del ruolo;
                             con --rest il riposo del ruolo, fino al segnale della sentinella
    mailbox.sh               le caselle fra i ruoli (#707): send, list, show, done per i ruoli,
                             read di to-operator/ e prune delle done/ per root
    devloop-mailbox-prune@.service, devloop-mailbox-prune@.timer  unità template della pulizia
                             di done/ delle caselle, una istanza per progetto, ogni giorno
    mailbox-prune-project.conf  drop-in di un progetto per l'istanza della pulizia (segnaposto)
    role-watchdog.sh         il watchdog dei ruoli: dai battiti e dal riposo, i ruoli fermi o
                             in anomalia nella casella e all'operatore
    devloop-role-watchdog@.service, devloop-role-watchdog@.timer,
    devloop-role-watchdog-failed@.service  unità template del watchdog, una istanza per
                             progetto, ogni 5 minuti; -failed@ è il suo OnFailure=
    devloop-role-watchdog-notify@.service  unità template di root, l'OnSuccess= del watchdog:
                             passa a devloop notify il suo avviso all'operatore (#744)
    role-watchdog-project.conf  drop-in di un progetto per le istanze del watchdog (segnaposto)
    role-sentinel.sh         la sentinella dei ruoli a riposo: sveglia solo il ruolo interessato
                             e, una volta al giorno, i ruoli a riposo (#684)
    devloop-role-sentinel@.service, devloop-role-sentinel-failed@.service  unità template
                             della sentinella, una istanza per progetto; -failed@ avvisa
                             l'operatore con devloop notify
    role-sentinel-project.conf  drop-in di un progetto per l'istanza della sentinella
    devloop-role-boot@.service  unità template di root delle sessioni dei ruoli all'avvio
                             dell'host, una istanza per progetto: devloop role boot (#926)
    role-boot-project.conf   drop-in di un progetto per l'istanza delle sessioni all'avvio
    devloop-role-restart@.service, devloop-role-restart@.timer  unità template di root del
                             riavvio periodico delle sessioni dei ruoli, una istanza per
                             progetto, spento per default: devloop role restart (#950)
    role-restart-project.conf, role-restart-timer-project.conf  drop-in di un progetto per il
                             servizio e per il timer (l'ora ROLE_RESTART_HOUR) del riavvio
    devloop.service          unità systemd (con segnaposto @NOME@)
    devloop@.service         unità template, per più progetti sullo stesso host (PROJECT)
    devloop-project.conf     drop-in di un progetto per devloop@<progetto> (con segnaposto)
    devloop-failed@.service  unità template dell'avviso all'operatore di un servizio caduto, l'
                             OnFailure= delle due unità del servizio: `devloop notify
                             --service-failed <progetto>` con il comando devloop (#593)
    devloop-maintenance@.service, devloop-maintenance@.timer  unità template dell'avviso della
                             scadenza della manutenzione dell'host, una istanza per progetto,
                             ogni 5 minuti: `maintenance expired` con il comando devloop (#705)
    tmpfiles-devloop-repos.conf  directory dei lock per repository, comune all'host
    devloop-command          il comando devloop dell'host: il launcher di un progetto come la
                             sua unità, scelto con --project (con segnaposto); pause e resume,
                             la pausa dell'operatore (#685), anche con i ruoli spenti (pause
                             --roles-off, #748); maintenance start e end, la
                             manutenzione dell'host (#705)
    devloop-command-project  il file di un progetto per il comando devloop (con segnaposto)
    sudoers-agent            sudoers con cui devloop avvia CLI e test come utente degli agent
    sudoers-supervisor       sudoers minimale del supervisore (con segnaposto @NOME@)
    config.local.toml.example  overlay di devloop, tutto commentato
    check-host.sh            verifica utenti, permessi (700/600), chiavi, ACL, sudoers, casella,
                             utente degli agent, che l'overlay non dichiari il coordinatore
                             ritirato, servizio, CLI e `devloop apps`; --read-only senza CLI
                             né scritture; avvisa per il /tmp condiviso (#787); con [playwright]
                             browsers, i browser di Playwright dell'utente degli agent (#1065)
    clean-agent-tmp.sh       toglie da /tmp le cache jest_* e *-compile-cache* dell'utente degli
                             agent, in manutenzione e a loop fermo (#787)
    playwright-browsers.sh   installa per l'utente degli agent i browser di [playwright] browsers
                             alla versione di playwright-core del lockfile del ramo principale
                             (#1065); playwright-browsers.py, la versione e le verifiche, comuni a
                             check-host.sh
    agy-usage.py             legge la quota di agy dalla schermata di /status (agy 1.6.6) o di
                             /usage, scelta con --command, in un terminale virtuale e senza
                             prompt al modello, e la registra nello state_dir (#1142, #1224);
                             devloop la usa solo con [quota] agy_reader
    start-role.sh            avvia in tmux la sessione del supervisore o dell'agent dell'host,
                             con il suo utente, CLI, modello e runbook
    migrate.md               cosa copiare dalla macchina vecchia e cosa ricreare, e la
                             configurazione di devloop nel suo file di progetto (ADR 0006, R3)
    devloop/project.toml     il file di progetto di devloop stesso, d'esempio: l'operatore lo
                             copia in <state_dir>/project.toml
    devloop/overlay.toml     le chiavi che l'overlay di devloop riceve con R3 (comandi di agy)
    devloop/check-equivalence.py  confronta la configurazione prima e dopo R3 su un host
  github/
    apps/<ruolo>.json        manifest delle GitHub App (flusso "manifest" di GitHub)
    create-apps.html         pagina statica che compone i manifest nel browser, dal prefisso
                             dell'insieme, dal repository e dal tipo di proprietario (#643)
    create-apps.sh           genera dai parametri una pagina HTML locale con gli stessi pulsanti
    ruleset-main.json        ruleset del branch principale
    tokens.md                nessun token personale: i ruoli usano le loro app (#643)
```

### Regole degli script

- **Parametri.** Leggono `ops/params.env` (o il file di `--params`). I valori finiscono in un
  sudoers e in un'unità systemd, quindi gli script accettano solo forme note (nomi utente, percorsi
  assoluti senza spazi, `owner/nome`) e si fermano su un valore diverso. `STATE_DIR` è
  `.devloop` del clone per default (dal #563; prima `.ssdlc/devloop`, dentro `.ssdlc/`, la
  directory di stato del vecchio motore SSDLC, che devloop non legge né scrive: un clone che ha
  ancora solo quella ferma il launcher, e si sposta con
  [host/migrate.md](host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563)); può essere un altro percorso relativo al clone o un
  percorso assoluto dell'host (per esempio `/var/lib/devloop/<progetto>`). Con un valore diverso
  dal default, o con `SOURCE_REPO`, unità, sudoers e verifiche chiamano il launcher con
  `--state-dir <percorso>` e con `env -C <clone>`, perché giri nel clone gestito, e l'overlay deve
  avere lo stesso `state_dir` ([docs/devloop/guide.md](../docs/devloop/guide.md#launcher)).
  Con `PROJECT` i parametri sono di uno dei progetti dell'host ([Più progetti sullo stesso
  host](#più-progetti-sullo-stesso-host)).
- **`--dry-run`.** Stampa ogni azione (`[dry-run] …`) e il contenuto dei file che scriverebbe,
  senza fare nulla. Le verifiche in sola lettura (un utente esiste, una directory ha già il modo
  giusto) si fanno lo stesso, così l'elenco mostra solo ciò che manca.
- **Idempotenti.** Ogni passo controlla lo stato prima di agire: un utente, un clone, un overlay o
  delle impostazioni già presenti non si toccano; directory e file con modo o contenuto diversi si
  correggono. Rieseguirli non cambia un'installazione già a posto.
- **Registro dell'installazione** (#740). Ogni file che installano (unità, drop-in, sudoers, file
  del comando `devloop`, copie di root di `ops/`, …), scritto o già aggiornato, entra nel registro
  `INSTALL_RECORD` (per default `/var/lib/devloop-install/installed.tsv`, di root, uno per host):
  una riga con il file, la revisione del checkout da cui è stato installato, il file d'origine
  (il modello di `ops/host/`, o lo script), lo sha256 del contenuto e l'ora. La revisione è il
  commit `HEAD` del checkout solo se il file d'origine è uguale alla sua versione in `HEAD`;
  altrimenti (un checkout cambiato localmente, o un file fuori dal checkout, come i parametri) è
  `-`: mai una revisione presunta. Con `--dry-run` non registrano nulla. Il registro serve a
  [un parametro cambiato](#un-parametro-cambiato-740).
- **Avvio.** Si avviano con `bash` (`sudo bash ops/host/setup-devloop.sh`), come il launcher di
  devloop con `python3`: non serve il bit di esecuzione.
- **Root.** `setup-*.sh` vanno eseguiti come root (`sudo`), tranne con `--dry-run`.
  `check-host.sh` non cambia nulla, salvo la directory vuota `persistent_terminals` che crea per
  la sua prova di agy e poi toglie ([#1130](host/migrate.md#il-residuo-della-prova-di-agy-1130)),
  ma senza root non legge i file degli altri utenti.
- **Piattaforma.** Controllano `/etc/os-release` e l'architettura: su una piattaforma diversa da
  quella verificata avvisano e chiedono conferma (`--yes` per non chiederla), non rifiutano.
- **Verifica.** Tutti superano `bash -n`; un test li esegue con `--dry-run`
  (`tests/test_ops*.py`). Prima di cambiarli si raccomanda anche
  [`shellcheck`](https://www.shellcheck.net/) (`shellcheck ops/lib.sh ops/host/*.sh ops/github/*.sh`),
  che non fa parte dei test perché non è disponibile offline.

## Piattaforma verificata

**Ubuntu 26.04 LTS su aarch64**, con `apt`, `systemd` e il Python 3 di sistema (3.14). Su altre
distribuzioni con `apt` e `systemd` gli script dovrebbero funzionare, ma non sono stati provati.

**Python 3.11 o successivo.** È la versione minima supportata di devloop (#736): su una versione
precedente devloop non è supportato. Il Python 3 di sistema della piattaforma verificata (3.14) la
soddisfa; su un'altra distribuzione conta il `python3` che trova il servizio.

**Git 2.38 o successivo.** Devloop usa `git merge-tree --write-tree` per verificare i merge
e `git sparse-checkout set --no-cone` con `extensions.worktreeConfig` per configurare ogni
worktree. Conta il git che trova il servizio: `check-host.sh` esegue `git --version` come
`DEVLOOP_USER` con il `PATH` del servizio (`DEVLOOP_PATH`) e segnala come errore una versione
precedente (#735).

**systemd 257 o successivo** (ADR 0011, #742). Ogni turno degli agent e il comando dei test
girano in un'unità systemd temporanea con `PrivatePIDs=`, che chiede systemd 257: `check-host.sh`
segnala come errore una versione precedente, e `setup-agent-user.sh` lo dice fra le cose da fare.
L'helper dei turni (`TURN_HELPER`, da `ops/host/turn-unit.sh`) e la slice `devloop-turns.slice`
li installa `setup-agent-user.sh`; l'overlay li usa con `[agent_user] turn_helper`
([ops/host/migrate.md, «I turni in unità systemd temporanee
(#742)»](host/migrate.md#i-turni-in-unità-systemd-temporanee-742)).

**`sudo` deve essere sudo 1.9, non sudo-rs** (#496). Ubuntu usa per default sudo-rs, che non
supporta `sudo -E`: stampa `sudo: preserving the entire environment is not supported, '-E' is
ignored` e avvia il comando con l'ambiente minimo, anche con il tag `SETENV` nel sudoers. Gli
agent girerebbero allora senza l'ambiente isolato che devloop prepara. La correzione, come root:

```bash
update-alternatives --set sudo /usr/bin/sudo.ws
sudo --version | head -n 1     # "Sudo version 1.9…", non "sudo-rs …"
```

devloop non parte con `[agent_user]` se l'ambiente non arriva all'utente degli agent, e
`check-host.sh` lo segnala come errore ([5. Utente degli agent e
CLI](#5-utente-degli-agent-e-cli)).

## Da una VM vuota a devloop e supervisore attivi

I comandi si eseguono da un clone di devloop (`brushtyler/devloop`) dell'operatore (per esempio
nella sua home), come utente con `sudo`. Dove compare `brushtyler/devloop`, `devloop` o
`supervisor`, valgono i valori di `params.env`. I percorsi `/home/devloop/devloop` e
`/home/supervisor/devloop` sono quelli dell'host che sviluppa questo repository dal #563, che vi
ha spostato i clone e lo `state_dir` e ha portato l'host all'istanza `devloop@devloop`
(`PROJECT=devloop` con gli utenti di prima, [host/migrate.md](host/migrate.md#percorsi-devloop-e-istanza-devloopdevloop-563)).
Gli esempi di questa guida restano quelli di un'installazione senza `PROJECT`
(`devloop.service`): su quell'host il servizio è `devloop@devloop`, e la casella ha il suffisso
`-devloop`.

**Il vecchio motore SSDLC.** Il tag `ssdlc-engine-final` e le directory `.ssdlc/` del vecchio
motore negli altri repository dell'operatore non c'entrano con questi script né con devloop:
nessuno script e nessun passo li tocca, e devloop non legge né scrive `.ssdlc/` (#563).

**Un solo script per gli script dell'host** (#643). I passi 4, 5 e 7 eseguono ciascuno il suo
`setup-*.sh`, prima con `--dry-run`. `setup-project.sh` li esegue tutti nell'ordine giusto
(`setup-devloop.sh`, `setup-agent-user.sh` e `setup-supervisor.sh`), prima tutti con
`--dry-run`, poi, con una sola conferma, le esecuzioni vere, e alla fine elenca in un solo blocco
i passi a mano rimasti (chiavi, login delle CLI, app, verifica, avvio):

```bash
sudo bash ops/host/setup-project.sh --params ops/params.env --dry-run   # solo il primo giro
sudo bash ops/host/setup-project.sh --params ops/params.env
```

Il coordinatore è ritirato (ADR 0013, passo 5, #966): il suo script di setup non c'è più, e
`setup-project.sh` rifiuta l'opzione che lo aggiungeva. Un `--dry-run` che fallisce ferma tutto
prima di cambiare qualcosa; un errore di un'esecuzione vera ferma gli script dopo. Gli script singoli restano, e fanno lo stesso. Dopo
una modifica dei parametri (per esempio `APPS`), che rende diverse le copie di root dei parametri
dei ruoli, si può rieseguire `setup-project.sh`, che però installa tutto dal checkout da cui gira:
un parametro che cambia solo il contenuto dei file si applica invece con `apply-params.sh`, dalla
revisione già installata ([Un parametro cambiato](#un-parametro-cambiato-740)). Rilanciato dentro una manutenzione dell'host
(#705), al posto dell'avvio del servizio e dei ruoli il blocco dice di chiuderla, finito il passo,
con `devloop --project <progetto> maintenance end`, che riavvia il servizio (#741). La [guida
rapida](../docs/devloop/quickstart.md) usa questo script.

### 1. Parametri

```bash
cp ops/params.env.example ops/params.env
$EDITOR ops/params.env               # REPO, APP_PREFIX, utenti e percorsi
```

GitHub accetta per una GitHub App un nome di al più 34 caratteri: `<APP_PREFIX><ruolo>` non li
supera per nessuna app di `APPS`. Con le app di default il ruolo più lungo è `claude-agent` (12
caratteri), quindi `APP_PREFIX` ne ha al più 22; `create-apps.sh`, anche con `--dry-run`, si ferma
prima di scrivere la pagina e nomina le app troppo lunghe (#573).

### 2. GitHub App

Ogni app ha un manifest in `ops/github/apps/`. Per tutte: `metadata: read`, webhook spento,
nessun evento, nessuna autorizzazione OAuth, app privata (installabile solo dall'account che la
possiede).

| App (`<APP_PREFIX><ruolo>`) | Permessi | Note |
|---|---|---|
| `dispatcher` | actions: write, checks: read, contents: read, issues: write, pull_requests: write, statuses: read | `actions: write` per rilanciare i job CI falliti non pertinenti (#200) |
| `merger` | contents: write, pull_requests: write | solo i merge (#201) |
| `claude-agent`, `codex-agent`, `agy-agent` | contents: write, issues: write, pull_requests: write, actions/checks/statuses: read | con l'ADR 0005, quando l'implementer è un'app a sé, i reviewer scendono a contents: read |
| `implementer` | contents: write, issues: write, pull_requests: write | **mai `workflows`**: senza quel permesso GitHub rifiuta i push che cambiano `.github/workflows/` |
| `supervisor` | issues: write, pull_requests: write, actions/checks/statuses/contents: read | **mai contents in scrittura**; `contents: read` solo per il clone di un repository gestito privato (#717); anche le letture passano dall'app, senza token personale (#643) |

L'app `coordinator` è ritirata con il suo ruolo (ADR 0013, passo 5, #966): il suo manifest non
c'è più, e `create-apps.sh` non la elenca.

**Quando serve `contents: read` alle app di ruolo** (#717). Il supervisore lavora in un clone del
repository gestito (`SUPERVISOR_CLONE`). Per un repository
pubblico, compreso quello di devloop, il clone si legge senza credenziali e il permesso non serve:
un insieme di app usato solo per repository pubblici può non averlo. Un insieme che serve un
repository **privato** deve averlo: `setup-supervisor.sh` clona e aggiorna il clone del ruolo
con un token della sua app limitato a `contents=read`, che `scripts/supervisor-token.py`
concede solo con un `--perm
contents=read` esplicito, mai per default e mai in scrittura. Il manifest è uno solo per tutti gli
insiemi, e lo dichiara. Con un insieme condiviso il permesso vale su tutti i repository
dell'insieme, ma è sola lettura.

Nessuna app ha `workflows` o permessi di amministrazione. I permessi che devloop chiede per ogni
azione sono in `devloop/apps.py` (`IMPLEMENT`, `REVIEW`, `PR_COMMENT`, `ISSUE_COMMENT`, `MERGE`,
`RERUN`); un test (`tests/test_ops_files.py`) controlla che i manifest li coprano.

**La pagina delle app** (#643) è [`github/create-apps.html`](github/create-apps.html): una pagina
statica del repository, che si apre nel browser del computer dell'operatore (scaricata dal
repository o da un suo clone), con la sessione GitHub del proprietario del repository. Compone
nel browser i manifest di `ops/github/apps/`, che contiene, da tre campi: il prefisso
dell'insieme, il repository di ritorno (il repository gestito) e il tipo di proprietario (`user`
o `org`). Mostra i valori da scrivere nei parametri (`APP_PREFIX`, `APPS`, `GITHUB_OWNER_TYPE`, e
il nome dell'insieme da cui vengono gli utenti dei ruoli), così che un errore di battitura non
crei app con nomi che `check-host.sh` e l'overlay non trovano. Per un insieme che esiste già si
segnano a mano le app che ha: la pagina crea solo le altre e le elenca in `APPS`. Non chiama
GitHub prima del clic su un pulsante, non legge credenziali e non usa altri file. Lo scambio del
`code` resta sull'host (punto 2): la risposta contiene la chiave privata, che va direttamente
nella `key_dir`.

`create-apps.sh` resta, per chi preferisce generare la pagina dai parametri sull'host:

```bash
bash ops/github/create-apps.sh --dry-run            # le app e i loro permessi
bash ops/github/create-apps.sh --out ~/create-apps.html
```

Le due pagine hanno un pulsante per app; vanno aperte nel browser con la sessione GitHub del
proprietario del repository (`GITHUB_OWNER_TYPE=org` per un'organizzazione). Per ciascuna app:

1. **Crea**: GitHub mostra la pagina di creazione già compilata dal manifest; confermare. Se il
   nome è già usato, l'app esiste già: saltarla. Dopo la creazione GitHub torna alla pagina del
   repository (il `redirect_url` del manifest) con un parametro `code` nell'indirizzo:
   `https://github.com/<repo>?code=<code>`.
2. **Completa lo scambio del `code`**, entro un'ora: il flusso manifest finisce solo con
   `POST /app-manifests/<code>/conversions`
   ([documentazione GitHub](https://docs.github.com/en/apps/sharing-github-apps/registering-a-github-app-from-a-manifest#3-you-exchange-the-temporary-code-to-retrieve-the-app-configuration)).
   Il `code` vale una volta sola. La risposta contiene **segreti** (`pem`, la chiave privata, e i
   segreti OAuth del client e del webhook): va scritta solo in una directory privata, mai stampata,
   mai copiata in issue, PR, log o nel repository. Dalla risposta servono soltanto `id`, `slug` e
   `pem`; il resto si cancella. Come utente con `sudo`, sulla macchina dove andrà la chiave:

   ```bash
   CODE='<code>'                                   # dall'indirizzo del passo 1
   work=$(mktemp -d)                               # mode 700
   ( umask 077
     curl -fsS -X POST -H 'Accept: application/vnd.github+json' \
         -o "$work/app.json" "https://api.github.com/app-manifests/$CODE/conversions"
     python3 - "$work" <<'EOF'
   import datetime, json, os, sys
   work = sys.argv[1]
   app = json.load(open(os.path.join(work, 'app.json')))
   name = f"{app['slug']}.{datetime.date.today()}.private-key.pem"
   with open(os.path.join(work, name), 'x') as f:
       f.write(app['pem'])
   print(f"app_id = {app['id']}  slug = {app['slug']}  chiave: {name}")
   EOF
   )
   ```

   Lo `slug` stampato deve essere `<APP_PREFIX><ruolo>`. La chiave
   `$work/<slug>.<data>.private-key.pem` va nella `key_dir` dell'utente che usa l'app (sezioni 4 e
   7 di questa guida), mode 600, per esempio
   `sudo install -o devloop -g devloop -m 600 "$work"/*.private-key.pem /home/devloop/.ghapps/`;
   poi `rm -rf "$work"`, che cancella anche `app.json` con gli altri segreti. L'endpoint non chiede
   autenticazione: non serve nessun token. Se il `code` è scaduto o già usato (risposta 404 o 422)
   e l'app risulta creata, la chiave si genera dalle sue impostazioni (punto 4).
3. **Installa**, solo dopo lo scambio: *Install App* → *Only select repositories* → solo il
   repository gestito.
4. **Chiave privata**: quella del punto 2. Solo se manca (scambio non riuscito, chiave persa o da
   ruotare): *Generate a private key* nelle impostazioni dell'app; il file scaricato,
   `<slug>.<data>.private-key.pem`, va nella `key_dir` dell'utente che usa l'app (sezioni 4 e 7),
   mode 600, e poi tolto dai Download. Le chiavi che non servono più si revocano lì.
5. **Configurazione**: `app_id` e `slug` (non segreti), con la `key_dir`, in `[apps]`
   dell'overlay locale dello `state_dir` del progetto (`config.local.toml`; per devloop dalle chiavi
   di [`devloop/overlay.toml`](host/devloop/overlay.toml)), non in `devloop/config.toml`, che da
   ADR 0006, R6 non ha identità di progetto (sezione 4). L'app `supervisor` è in
   `[apps.supervisor]` (ADR 0005, P5-4): devloop non ne legge la
   chiave, che sta solo nella `key_dir` del supervisore. `[apps.coordinator]` non va più
   nell'overlay: ferma devloop, con il coordinatore ritirato (passo 10). L'app `implementer` è
   in `[apps.implementer]` (ADR 0005, P5-3): la sua chiave sta nella `key_dir` di `devloop` (passo 4), che la legge quando una chiave
   `<agent>-implementer` di `[agents]` la dichiara.

**I permessi di un'app che esiste già** (#655): il manifest fa fede. Un'app creata a mano prima
dei manifest (#402), o da una loro versione più vecchia, può avere permessi che devloop e gli
script non usano; chi ha la sua chiave può però coniare un token con tutti i permessi
dell'installazione, senza passare da devloop né da `scripts/supervisor-token.py`: i limiti
degli script non bastano, conta quello che l'app possiede. Per ogni app dell'insieme creata così
(implementer, merger, dispatcher,
app degli agent, supervisore) si confrontano i permessi con `default_permissions` del suo
manifest in `ops/github/apps/`:

- **dove leggerli**: nelle impostazioni dell'app su GitHub (*Permissions & events* →
  *Repository permissions*, e nessun permesso di account o di organizzazione). Per le app di cui
  devloop legge la chiave (`dispatcher`, `merger`, le app degli agent, `implementer`) anche
  `python3 -m devloop apps`, che `check-host.sh` esegue, stampa i permessi dell'installazione;
  per `supervisor`, di cui devloop non legge la chiave, `--check` del suo script dei token
  (#726), che `check-host.sh` esegue come l'utente del ruolo, legge i permessi
  dell'installazione e li confronta con il manifest (passo 8);
- **un permesso in più** (che il manifest non ha, o in scrittura dove il manifest lo vuole in
  lettura) si toglie (*No access*) o si abbassa lì, poi *Save changes*: togliere o ridurre un
  permesso non chiede di riaccettare l'installazione;
- **un permesso che manca** si aggiunge allo stesso modo, ma va poi accettato nell'installazione
  del proprietario (*Install App* → l'installazione → *Review request*): finché non è accettato,
  un token che lo chiede fallisce.

Se una regola del branch principale limita chi può fare push o merge, aggiungere `merger` fra gli
ammessi.

### 3. Ruleset del branch principale

`ops/github/ruleset-main.json` è il ruleset attuale: niente cancellazione né force push; PR
obbligatoria, con merge `merge`, `squash` o `rebase`; check obbligatorio `Unit Tests (Python 3.12)`
di GitHub Actions (`integration_id` 15368); bypass solo per il ruolo admin (`actor_id` 5); si
applica al branch di default (`~DEFAULT_BRANCH`). Il check `Isolated A5 Recovery Benchmark`, il
replay gate del motore SSDLC, è uscito con il motore (ADR 0007, R1).

Lo applica l'operatore, con il proprio login `gh` di amministratore (non con il token del
supervisore). Per non crearne un doppione, si aggiorna quello che c'è:

```bash
REPO=brushtyler/devloop
id=$(gh api "repos/$REPO/rulesets" --jq '.[] | select(.name == "main") | .id')
if [ -z "$id" ]; then
    gh api -X POST "repos/$REPO/rulesets" --input ops/github/ruleset-main.json
else
    gh api -X PUT "repos/$REPO/rulesets/$id" --input ops/github/ruleset-main.json
fi
```

**Raccomandato:** chiedere una nuova approvazione dopo un push, così un commit aggiunto dopo
l'approvazione non entra senza una review. Il JSON non ammette commenti, quindi l'opzione è qui:
in `ruleset-main.json`, nella regola `pull_request`, impostare

```json
"required_approving_review_count": 1,
"dismiss_stale_reviews_on_push": true,
"require_last_push_approval": true
```

`dismiss_stale_reviews_on_push` e `require_last_push_approval` contano solo con almeno
un'approvazione obbligatoria. Prima di attivarle verificare che le approvazioni che servono
(quelle dei reviewer di devloop o dell'operatore) arrivino da identità che il ruleset conta.

Per un altro progetto: i nomi dei check obbligatori sono quelli dei job della sua CI.

### 4. Host di devloop

```bash
sudo bash ops/host/setup-devloop.sh --dry-run    # cosa farebbe
sudo bash ops/host/setup-devloop.sh
```

Installa i pacchetti che mancano (`python3`, `git`, `gh`, `openssl`, `acl`, `nodejs`, `npm`, …),
crea l'utente `devloop` e il suo clone (di un repository privato, solo dopo overlay e chiavi: [Un
repository privato](#un-repository-privato)), `state_dir` (750) con `run.log`, l'overlay d'esempio (600,
solo se non esiste), `~/.ghapps`, `~/.claude` e `~/.codex` con mode 700, `~/.claude/settings.json` con gli
aggiornamenti automatici spenti (solo se non esiste), e l'unità `devloop.service`. Non avvia il
servizio. Le CLI degli agent non sono di `devloop`: le prepara il passo 5.

Lo `state_dir` 750 e l'overlay 600 (#573) non sono leggibili dagli altri utenti dell'host
(l'overlay nomina `trusted_users`, `app_id` e `key_dir`): i ruoli che li usano li raggiungono con le
loro ACL, l'utente degli agent dal passo 5 e il supervisore dal passo 7 (il coordinatore è
ritirato, passo 10). Lo script non cambia uno `state_dir` o un overlay che esistono già; `check-host.sh` avvisa se
l'overlay è leggibile da tutti.

Prepara anche il **lock per repository** (ADR 0006, R8): il gruppo `REPO_LOCK_GROUP`
(`devloop-repos`), con dentro l'utente `devloop`, e la directory comune `REPO_LOCK_DIR`
(`/run/devloop/repos`, di root, mode 3770), che `systemd-tmpfiles` ricrea a ogni avvio da
`TMPFILES_FILE` (`/etc/tmpfiles.d/devloop-repos.conf`). Non usa una directory che esiste già, non
è vuota e non è di `root:<gruppo>`. L'overlay deve avere `repo_lock_dir` con lo stesso valore: lo
script lo ricorda finché manca ([Più progetti sullo stesso host](#più-progetti-sullo-stesso-host)).

Installa infine il **comando `devloop`** dell'host (#588): l'involucro del launcher
[`host/devloop-command`](host/devloop-command), in `DEVLOOP_COMMAND` (`/usr/local/bin/devloop`,
755 di root), e il file del progetto `params-<progetto>.env` (`params-_default.env` senza
`PROJECT`; 644 di root) nella directory di root `DEVLOOP_PROJECTS_DIR` (`/etc/devloop/projects`),
con l'utente, il clone, il `PATH` e il comando del launcher dell'unità
([`host/devloop-command-project`](host/devloop-command-project)); entrambi si riscrivono a ogni
esecuzione, salvo un comando installato più recente di quello del checkout (#916, [Un altro
progetto](#un-altro-progetto)). `devloop <sottocomando> [argomenti]` esegue il launcher del progetto come la sua
unità: come l'utente `devloop` (`sudo -u devloop -H`), nel clone, con la copia fissata del servizio e
lo `--state-dir` del progetto, e gli passa sottocomando e argomenti così come sono:

```bash
devloop status
devloop pin origin/main
devloop follow issue-<N>
devloop --project widget status     # con più progetti sull'host
```

Gira come root: un altro utente lo riesegue con `sudo`. Senza `--project` usa il solo progetto
installato; con più progetti si ferma e li elenca. Legge i file dei progetti riga per riga, senza
eseguirli, e rifiuta un file o una directory che non sono di root o che altri possono scrivere.
Per togliere un progetto dal comando si rimuove il suo file da `DEVLOOP_PROJECTS_DIR` e si
disabilita il suo timer `devloop-maintenance@<progetto>.timer` (#705). Non
sostituisce il sudoers del supervisore, che usa i comandi esatti del launcher (passo 7). Il comando ha solo tre sottocomandi suoi: `pause` e `resume`, la pausa dell'operatore
(#685, passo 10, "La pausa dell'operatore"), e `maintenance start "<sezioni>"` e `maintenance end`,
la manutenzione dell'host (#705, passo 10, "La manutenzione dell'host"), per cui il file del
progetto ha anche il nome del servizio (`SERVICE_NAME`), la casella fra i ruoli
(`COORDINATION_DIR`), lo state_dir con il lock dei pin (`STATE_PATH`), la durata della
manutenzione (`MAINTENANCE_TIMEOUT`) e l'attesa delle conferme dei ruoli
(`MAINTENANCE_ACK_TIMEOUT`), e per i ruoli spenti (`pause --roles-off`, #748) gli utenti dei ruoli
(`SUPERVISOR_USER`; un `COORDINATOR_USER` scritto prima di #994 si accetta e non si legge), la copia di root dei parametri (`WATCHDOG_OPS_DIR`) e il
checkout dell'operatore (`ROLES_CHECKOUT`), che usano anche `role` (#753), `role boot`, le
sessioni dei ruoli all'avvio dell'host (#926), e `role restart`, il loro riavvio periodico (#950);
ogni altro sottocomando è di devloop. Durante la
manutenzione il suo `pin` passa a devloop l'inizio della manutenzione: è il pin del passo
sull'host, l'unico che devloop accetta finché la manutenzione c'è.

Per devloop stesso servono anche il **file di progetto** e le chiavi che l'overlay riceve con l'ADR 0006,
R3 e R6: lo script non li crea. L'operatore copia [`devloop/project.toml`](host/devloop/project.toml) in
`<state_dir>/project.toml` (mode 600, utente `devloop`) e aggiunge all'overlay le chiavi di
[`devloop/overlay.toml`](host/devloop/overlay.toml): i comandi di agy e, da R6, `repo`,
`trusted_users` e l'insieme di app di devloop (`[apps]`), che `devloop/config.toml` non ha più.
Senza `repo` e `trusted_users` nell'overlay devloop non parte; senza file di progetto devloop non parte e il
primo pin fallisce ([migrate.md](host/migrate.md#configurazione-di-ssdlc-nel-suo-file-di-progetto)).
Su un host già in servizio l'ordine conta: vedi [Migrazione di R3 su un host
attivo](host/migrate.md#migrazione-di-r3-su-un-host-attivo).

Poi le **chiavi**: in `key_dir` di `devloop` (`/home/devloop/.ghapps`) quelle delle app che usa il
dispatcher (`DEVLOOP_KEYS`: `dispatcher`, `merger`, `claude-agent`, `codex-agent`, `agy-agent`,
`implementer`). Con il default di `DEVLOOP_KEYS`, la chiave di `implementer` è richiesta da
`setup-devloop.sh` e `check-host.sh` solo se l'overlay del progetto dichiara `[apps.implementer]`;
senza quella tabella è soltanto riconosciuta, e la sua assenza non è un errore (#569). Un
`DEVLOOP_KEYS` scritto in `params.env` è autorevole: ogni chiave che elenca è richiesta. Ogni
chiave si installa così:

```bash
sudo install -o devloop -g devloop -m 600 <slug>.<data>.private-key.pem /home/devloop/.ghapps/
```

La `key_dir` di ogni ruolo può avere un nome non di default (`DEVLOOP_KEY_DIR`,
`SUPERVISOR_KEY_DIR` di `params.env` e, per devloop, `key_dir` in `[apps]`
dell'overlay); per spostarla su un host in servizio, per esempio dopo che la sua posizione è
finita in un testo pubblico, vedi [host/migrate.md](host/migrate.md#spostare-una-key_dir-582).

### 5. Utente degli agent e CLI

Gli agent e i test non girano come `devloop`, che può leggere le chiavi delle app e lo
`state_dir`, ma come un utente proprio, `devloop-agent` (`AGENT_USER`, #415): il dispatcher li
avvia con `sudo -n -E -u devloop-agent`
([docs/devloop/guide.md](../docs/devloop/guide.md#agent-user)).

```bash
sudo bash ops/host/setup-agent-user.sh --dry-run
sudo bash ops/host/setup-agent-user.sh
```

Crea l'utente `devloop-agent` e rende di root ciò che i turni successivi usano (#438): con un
solo utente per implementer e reviewer, un turno non deve poter cambiare le istruzioni, la
configurazione o i binari delle CLI per i turni dopo, per esempio aggiungendo a
`~/.claude/CLAUDE.md` un'istruzione che fa approvare.

- la home di `devloop-agent` è di root, `1770`, del gruppo di `devloop-agent`, con lo sticky bit:
  `devloop-agent` vi crea le voci di stato e di cache delle CLI (per esempio `~/.claude.json`), ma
  non rinomina né rimuove quelle di root;
- `~/.claude`, `~/.codex`, `~/.gemini`, `~/.gemini/config` e `~/.gemini/antigravity-cli` sono
  come la home (#517):
  di root, del gruppo di `devloop-agent`, `1770`. Le CLI vi salvano i loro login con un file
  temporaneo e un `rename` (`.credentials.json` di claude, `auth.json` di codex con `auth.lock`),
  e vi creano lock, cache e temporanei; `devloop-agent` non vi rinomina né rimuove ciò che è di
  root, né le directory stesse. `~/.local` e `~/.local/bin` sono di root, del gruppo di
  `devloop-agent`, `755`, come vuole la sigillatura qui sotto (#680);
- ciò che porta istruzioni, configurazione, plugin o binari (`AGENT_CLI_SEALED` di `ops/lib.sh`,
  come in `devloop/agentuser.py`: `~/.claude/settings.json`, scritto senza aggiornamenti
  automatici, `~/.claude/CLAUDE.md`, `rules`, `agents`, `commands`, `skills`, `hooks`,
  `output-styles` e `plugins` di `~/.claude`, `~/.codex/config.toml`, `AGENTS.md`,
  `AGENTS.override.md`, `prompts`, `rules`, `skills`, `packages`, `plugins` e `memories` di
  `~/.codex`, `~/.gemini/settings.json`, `~/.gemini/GEMINI.md`, `config.json` (i plugin che agy
  abilita), `mcp_config.json` (i server MCP che agy carica) e `projects` di `~/.gemini/config`,
  `~/.gemini/antigravity-cli/settings.json` e tutto `~/.local`) diventa di root, del gruppo di
  `devloop-agent`, leggibile e attraversabile dal gruppo e senza scrittura per gruppo e altri
  (`chmod -R g+rX,go-w`): un `settings.json` 600 o una directory 700 restano leggibili da
  `devloop-agent`, che non li scrive e non ne cambia il modo. Ognuna che non esiste diventa un
  segnaposto di root (#517: un file vuoto se il nome ha un'estensione, `{}` per un `.json`,
  altrimenti una directory vuota), che `devloop-agent` non può creare né rinominare o rimuovere
  nelle directory con lo sticky bit. Un link che porta
  fuori da ciò che è sigillato (anche un eseguibile di `~/.local/bin` che porta fuori da
  `~/.local` e da `~/.codex/packages`), o una directory delle CLI che è un link, è segnalato da
  rendere di root a mano: `chown -h` cambia il link, non il file a cui porta;
- restano di `devloop-agent` le altre voci che le CLI creano nelle loro directory: credenziali,
  sessioni (`~/.claude/projects`, `~/.codex/sessions`, che lo script crea), cache, database e
  log. Le directory possono contenere solo le voci della lista del codice, con il loro tipo
  (#517: `AGENT_CLI_ALLOWED` di `ops/lib.sh`, come `CLI_ALLOWED` di `devloop/agentuser.py`; un
  link solo per `cli.log` di agy, e solo verso `log/<nome>` accanto a lui, un file regolare e
  non un altro link, #525:
  `AGENT_CLI_LINKS`, come `CLI_LINKS`), oltre a quelle sigillate e alle directory delle CLI, di root: devloop lo verifica all'avvio e
  prima di ogni turno, come `devloop-agent`, e una voce sconosciuta rifiuta il turno con
  un'escalation `configuration` che la nomina; `setup-agent-user.sh` e `check-host.sh` la
  segnalano. Una voce nuova di una CLI si aggiunge alla lista con una PR
  ([host/migrate.md](host/migrate.md#una-voce-sconosciuta-in-una-directory-delle-cli));
  `[agent_user] cli_denied` nell'overlay può solo togliere voci dalla lista. Le voci che una CLI
  crea al primo uso (`AGENT_CLI_WRITABLE` di `ops/lib.sh`, come `CLI_WRITABLE` di
  `devloop/agentuser.py`: `~/.gemini/antigravity-cli/bin`, dove agy scrive il wrapper del suo
  strumento di shell) le crea lo script, di `devloop-agent`, `700`; prima di ogni turno di agy
  devloop rifiuta il turno se `bin` contiene altro che il wrapper che agy vi scrive (#494). Ciò
  che vi resta scrivibile non porta istruzioni ai turni dopo: prima di ogni turno di agy, che
  non ha un interruttore noto, devloop rimuove le memorie che rileggerebbe in una sessione
  successiva (`brain`, `implicit`, `builtin`, `conversation_summaries.db*` e
  `jetbox_summaries_proto.pb*`), e i turni di agy girano uno alla volta anche con le azioni in
  parallelo, perché nessuno legga ciò che un altro vi scrive nel frattempo. Le memorie di codex
  (`memories_1.sqlite*`) sono invece spente: lo script scrive nel `~/.codex/config.toml`
  sigillato `[features] memories = false` in modo esplicito, così un cambio del default di
  codex non le riaccende (aggiunge la riga che manca, nella tabella `[features]` o in una nuova
  in fondo, e segnala da correggere a mano un valore diverso o un `config.toml` che è un link);
  devloop all'avvio, leggendolo come `devloop-agent`, e `check-host.sh` rifiutano un
  `config.toml` senza la riga, con `memories = true` o con un profilo
  (`[profiles.<nome>.features]`) che le riaccende. I turni di codex non svuotano nulla e girano
  in parallelo; `memories_1.sqlite*` resta fra le voci ammesse e `~/.codex/memories` è
  sigillata; devloop avvia ogni turno di Claude Code senza la memoria automatica di
  `~/.claude/projects` (`CLAUDE_CODE_DISABLE_AUTO_MEMORY=1` nell'ambiente e in `--settings`)
  e senza i server MCP di `~/.claude.json` (`--strict-mcp-config`). Con
  `--setting-sources user`, Claude ignora le impostazioni del progetto e il suo `CLAUDE.md`.
  Devloop rifiuta all'avvio `--settings`, `--setting-sources`, `--mcp-config`, `--plugin-dir`,
  `--plugin-url` e `--add-dir` nei `write_args` e nei `review_args` di un agent Claude.
  Rifiuta anche `--add-dir` nei `write_args` e nei `review_args` di agy.
- alla radice della home (ADR 0011, D6, #792), i file della shell e di avvio
  (`AGENT_HOME_SEALED` di `ops/lib.sh`: `~/.profile`, `~/.bashrc` e gli altri file di bash e zsh,
  `~/.inputrc`, `~/.pam_environment`, `~/.gitconfig`, tutta `~/.config`, `~/.ssh`, `~/.npmrc`,
  `~/.yarnrc`, `~/.yarnrc.yml`, `~/.pip`, `~/.pydistutils.cfg`, `~/.curlrc`, `~/.wgetrc`) sono
  sigillati come le voci delle CLI, con un segnaposto di root del loro tipo (un file o una
  directory vuoti) dove mancano: un turno non lascia alla shell, a git o a un gestore di pacchetti
  dei turni dopo un file da eseguire. Oltre a questi, alle directory delle CLI e a `~/.local`,
  la radice della home può contenere solo le voci di `AGENT_HOME_ALLOWED`, del loro tipo e di
  `devloop-agent`: `~/.claude.json` e i suoi temporanei, le cache `~/.cache` e `~/.npm`, le storie
  delle sessioni interattive. Lo script segnala le altre, con il comando per toglierle;
  `check-host.sh` le segnala come errori, e devloop, che prima di ogni turno legge la radice
  della home come `devloop-agent`, rifiuta il turno per una voce fuori dalle liste o un file
  della shell e di avvio che non è di root. Una voce nuova si aggiunge alla lista con una PR, in
  `ops/lib.sh` e in `devloop/agentuser.py`;
- `cron` e `at` (ADR 0011, D7, #792): `crontab` e `at` sono già rifiutati nell'unità del turno
  (`NoNewPrivileges=yes`); lo script, come secondo strato, mette `devloop-agent` in
  `/etc/cron.deny` (che crea se manca) e in `/etc/at.deny` se esiste (senza `/etc/at.allow` né
  `/etc/at.deny` `at` ammette solo root), gli toglie il linger (`loginctl disable-linger`), e
  segnala un `/etc/cron.allow` o `/etc/at.allow` che lo nomina e i suoi lavori in coda.

**Installare, aggiornare, fare un login.** A loop fermo, `--unseal` rende a `devloop-agent` le
directory delle CLI e `~/.local`; dopo l'installazione, il login o l'aggiornamento (e un avvio di
ogni CLI aggiornata, perché crei le sue voci), si riesegue lo script senza `--unseal`. Finché
non lo si fa, devloop non parte:

```bash
sudo bash ops/host/setup-agent-user.sh --unseal
# CLI e login come devloop-agent (tabella qui sotto)
sudo bash ops/host/setup-agent-user.sh
```

Poi le ACL:

- `devloop-agent` attraversa soltanto la home di `devloop` (`--x`) e lo `state_dir` (`--x`), e
  non ha accesso a nessuna voce dello `state_dir` (journal, log, overlay, copie fissate), né a
  quelle che vi si creeranno (ACL di default `d:u:devloop-agent:---`);
- `devloop-agent` entra in `state_dir/worktrees`, `state_dir/agent-shared/turns` e
  `state_dir/agent-shared/tmp` ma non li scrive, e scrive in ciò che devloop vi crea (i worktree,
  le directory dei turni e dei test; ACL di default anche per `devloop`); `agent-shared` e
  `agent-shared/schemas` sono di sola lettura, `agent-shared/gh-config` è scrivibile;
- i metadati git del clone (`.git`) restano di sola lettura per `devloop-agent`: chi li scrive
  può far eseguire a devloop un hook suo quando committa. Lo script toglie le ACL che una
  versione precedente dava a `devloop-agent` su `.git/worktrees`;
- `devloop` legge le sessioni di `devloop-agent` (`~/.claude/projects`, `~/.codex/sessions`), per
  il controllo di stallo e `devloop follow`.

Installa infine il **sudoers** `ops/host/sudoers-agent` in `/etc/sudoers.d/devloop-agent`, dopo
averlo validato con `visudo -c`: come `devloop-agent`, l'utente `devloop` può avviare solo le tre
CLI di `~devloop-agent/.local/bin`, `/usr/bin/bash` (il comando dei test) e `/usr/bin/kill` (il
gruppo di processi a un timeout), con l'ambiente che devloop prepara (`SETENV`) e senza terminale
(`!use_pty`). L'ambiente passa con `sudo -E`, che solo sudo 1.9 rispetta: con sudo-rs serve
`update-alternatives --set sudo /usr/bin/sudo.ws` ([Piattaforma verificata](#piattaforma-verificata)). Rieseguire lo script dopo aver copiato file nello `state_dir`
([host/migrate.md](host/migrate.md)): le ACL delle voci già presenti sono sue.

Poi l'**overlay** deve avere `[agent_user] name = "devloop-agent"` (lo script lo segnala se
manca; `check-host.sh` lo considera un errore; devloop, senza, avvisa una volta su
`[run].alert_issue` e continua). Su un host già in servizio i passi sono in [Attivazione
dell'utente degli agent](host/migrate.md#attivazione-dellutente-degli-agent-415). All'avvio di `tick` e `run` devloop verifica come
`devloop-agent` che non legga né attraversi `key_dir` e le voci private dello `state_dir`, che non
legga l'overlay, che non scriva nulla in `.git` né le directory che contengono worktree e turni,
che scriva nelle directory dei suoi turni, e che non possa scrivere, possedere, creare,
rinominare o rimuovere le directory delle CLI, i file e le directory elencati sopra, gli
eseguibili di `~/.local/bin` e il file a cui portano, con la sua directory, né ciò a cui porta un
link lungo questi percorsi o dentro di essi, e che possa leggerli; altrimenti non parte. Prima
ancora, anche con `[agent_user] check = false`, verifica che l'ambiente arrivi a
`devloop-agent`: una variabile di prova passata con lo stesso `sudo -n -E` dei turni e letta da
`/usr/bin/bash`; se non arriva non parte e dice perché (sudo-rs, con la correzione
`update-alternatives --set sudo /usr/bin/sudo.ws`, o `SETENV` mancante nel sudoers). Il
controllo, come quello di `check-host.sh`, usa solo gli strumenti del sistema (`/usr/bin`,
`/bin`), mai quelli di `~/.local/bin`.

Le **CLI** e i loro login non sono automatizzati: il login è interattivo e ogni fornitore ha il
suo installatore. Tutto come utente `devloop-agent` (`sudo -iu devloop-agent`), dopo
`setup-agent-user.sh --unseal`, con gli eseguibili in `~/.local/bin`, che è il primo elemento del
`secure_path` del sudoers; alla fine, `setup-agent-user.sh` senza `--unseal`:

| CLI | Installazione | Eseguibile |
|---|---|---|
| `claude` | `npm install -g --prefix ~/.local @anthropic-ai/claude-code` | `~/.local/bin/claude` |
| `codex` | installazione standalone del fornitore, in `~/.codex/packages/standalone` | raggiungibile come `~/.local/bin/codex` |
| `agy` | secondo le istruzioni del fornitore | `~/.local/bin/agy` |

Per ciascuna: login (`claude`, `codex`, `agy` avviati una volta in una sessione interattiva) e
verifica con `~/.local/bin/<cli> --version`. Dopo i login, prima di `setup-agent-user.sh` senza
`--unseal` (#572):

- **codex, una prima esecuzione (#743).** Dopo il login, codex si esegue una volta come
  `devloop-agent`: le sue skill di sistema (`~/.codex/skills/.system`) le crea alla prima
  esecuzione vera, non al login, e dopo la chiusura `~/.codex/skills` è di root e codex non può
  più crearle. Senza, a ogni avvio stampa un errore con `permission denied`, e
  `check-host.sh` fallisce:

  ```bash
  sudo -iu devloop-agent /home/devloop-agent/.local/bin/codex exec --skip-git-repo-check -s read-only 'Reply with OK.'
  ```

  `setup-agent-user.sh` senza `--unseal` segnala un `~/.codex/skills/.system` che manca, con
  questo comando, e `check-host.sh` lo dice con un errore suo: si riapre con `--unseal`, si
  esegue il comando e si richiude.
- **codex.** Il login interattivo lascia acceso un demone di `devloop-agent`
  (`codex app-server --listen unix://`) e cinque voci di `~/.codex` fuori da
  `AGENT_CLI_ALLOWED`: `app-server-control`, `app-server-daemon`, `version.json`, `.tmp` e
  `tui-thread-reference-capabilities`. Prima si ferma il demone, poi si tolgono le voci, come
  `devloop-agent`; la lista non si allarga:

  ```bash
  sudo pkill -u devloop-agent -f 'codex app-server'
  sudo -u devloop-agent rm -rf -- /home/devloop-agent/.codex/{app-server-control,app-server-daemon,version.json,.tmp,tui-thread-reference-capabilities}
  ```

  `setup-agent-user.sh` senza `--unseal` segnala i processi di `devloop-agent` ancora attivi
  (solo PID e nome) e le voci sconosciute, e stampa i comandi per fermarli e per toglierle; non
  li esegue.
- **agy.** Il login chiede di fidarsi della directory corrente, cioè la home di `devloop-agent`
  (`sudo -iu` parte da lì): si rifiuta. `devloop-agent` non ha un clone suo, i turni girano nei
  worktree dello `state_dir`. `setup-agent-user.sh` senza `--unseal` scrive in
  `trustedWorkspaces` di `~/.gemini/antigravity-cli/settings.json`, sigillato, al più la sola
  directory dei worktree (`<state_dir>/worktrees`), al posto di un valore più largo o che manca;
  un valore già più stretto (solo quella directory o directory dentro di essa, o una lista
  vuota) non lo tocca. `check-host.sh` avvisa se il valore contiene una home intera o una
  directory fuori dallo `state_dir`.

Gli aggiornamenti automatici restano spenti: devloop non deve avviare un turno mentre una CLI
sostituisce il proprio eseguibile. Per Claude Code, `~/.claude/settings.json` con
`"autoUpdates": false` e `"env": {"DISABLE_AUTOUPDATER": "1"}` (lo scrive `setup-agent-user.sh`), e il
launcher esporta `DISABLE_AUTOUPDATER=1`. Le CLI si aggiornano a mano con il loop fermo, fra
`--unseal` e la nuova esecuzione dello script senza
([docs/devloop/guide.md](../docs/devloop/guide.md#agent-clis)).

### 6. Overlay e primo pin

L'overlay `/home/devloop/devloop/.devloop/config.local.toml` contiene solo le chiavi che
l'operatore sovrascrive (merge mode, `[pin] auto`, `[run] alert_issue`, …); quello d'esempio è
tutto commentato. Su questo host ha anche `repo_lock_dir = "/run/devloop/repos"`. Accanto, il
file di progetto `/home/devloop/devloop/.devloop/project.toml`, copiato da
[`devloop/project.toml`](host/devloop/project.toml), e nell'overlay le chiavi di
[`devloop/overlay.toml`](host/devloop/overlay.toml) (vedi sopra). Poi il primo pin, che fa anche lo
smoke test. Lo esegue il devloop del clone, non il launcher: file di progetto e overlay si passano
a mano, prima del comando, perché dall'ADR 0006, R3 `devloop/config.toml` non ha `test_cmd`:

```bash
sudo -u devloop -H sh -c 'cd ~/devloop && python3 -m devloop \
    --project-config .devloop/project.toml \
    --local-config .devloop/config.local.toml pin origin/main'
```

### 7. Host del supervisore

```bash
sudo bash ops/host/setup-supervisor.sh --dry-run
sudo bash ops/host/setup-supervisor.sh
```

Crea l'utente `supervisor`, gli dà **solo l'attraversamento** della home di devloop
(`setfacl -m u:supervisor:--x /home/devloop`: raggiunge i log per percorso, ma non elenca la home,
e `~/.ghapps`, `~/.claude` e `~/.codex` di devloop restano 700) e dello `state_dir`, 750
(`setfacl -m u:supervisor:--x <state_dir>`, #573), gli dà la **lettura
dell'overlay e del file di progetto** dello `state_dir` con un'ACL, se manca (`setfacl -m
u:supervisor:r-- <state_dir>/config.local.toml` e `<state_dir>/project.toml`, #543: i due file
dell'operatore sono di solito 600, e `scripts/supervisor-token.py` legge l'overlay), gli dà la
**lettura del flusso degli eventi** del progetto (#683: crea `<state_dir>/events`, di devloop,
750, se manca, e `setfacl -m u:supervisor:r-x,d:u:supervisor:r--` sulla directory, `r--` sui
file che ci sono; "Il flusso degli eventi", passo 10), prepara la
**casella fra i ruoli** (il gruppo `devloop-roles` con dentro `supervisor`, e
`/var/lib/devloop-coordination` con `to-supervisor/`, `to-operator/` (#663) e
le loro `done/`, di root, del gruppo, 2770, e `heartbeat/` per i battiti dei ruoli, #602; [I quattro
ruoli](#i-quattro-ruoli)), installa il sudoers minimale dopo averlo validato con `visudo -c`,
installa la **copia di root del risveglio** `role-wait.sh` con `lib.sh` e i parametri in
`SUPERVISOR_OPS_DIR` (`/usr/local/lib/devloop-supervisor`, 755 e 644, di root; con `PROJECT`,
`-<progetto>`) e il **watchdog dei ruoli** (le unità template e, se il progetto ha ruoli da
sorvegliare, la sua istanza con la sentinella: il supervisore acceso, anche da solo (#751), o
un'istanza già installata, che si aggiorna; passo 10, "Watchdog dei ruoli", #602), clona il repository e
prepara `key_dir` e `~/.claude` (700), e registra una volta la fiducia di Claude Code nella sola
directory di lavoro del supervisore, il clone (`~/.claude.json`, come la risposta alla domanda di
fiducia della cartella; #925, passo 10, "La fiducia nel clone"). Un repository gestito che non si legge senza credenziali
(privato, #717) lo clona, e se il clone c'è già lo aggiorna, con un token dell'app `supervisor`
limitato a `contents=read` (`scripts/supervisor-token.py --perm contents=read`, che esegue
`scripts/role-git.py`): il token passa solo nell'ambiente di `git`, come nei fetch di devloop
(#716), e mai nella configurazione del clone. Serve la chiave dell'app nella `key_dir` del
supervisore e, senza `SOURCE_REPO`, un clone che c'è già (lo script dei token è nel clone stesso):
finché mancano, lo script lo dice fra le cose da fare e si riesegue dopo.
Con la sorgente a parte (`SOURCE_REPO`, [Un altro progetto](#un-altro-progetto)) il repository
gestito non contiene `scripts/supervisor-token.py`: lo script clona anche la sorgente, come
`supervisor`, in `SUPERVISOR_SOURCE_CLONE` (`/home/supervisor/devloop-source`; con `PROJECT`,
`~/devloop-source-<progetto>`) e la porta al tag `SOURCE_REF`, a ogni esecuzione (#571). Alla
fine stampa il comando con cui il supervisore conia i token della sua app, dal clone giusto, con
la sua `key_dir` (`DEVLOOP_APP_KEY_DIR`) e lo `state_dir` del progetto (`--state-dir`). Il
comando agisce sul `repo` dell'overlay di quello `state_dir`, che lo script gli passa in
`GH_REPO`, non sull'origin del clone (la sorgente); un `GH_REPO` del chiamante che indica un
altro repository è rifiutato.
Se al posto di `to-supervisor` o `to-operator` c'è un file (la casella di prima del #543) lo
script si ferma: si sposta prima, come in
[host/migrate.md](host/migrate.md#casella-fra-i-ruoli-e-sveglia-del-coordinatore-543).

**File sostituito.** Un `install -m 600`, un `cp` o un `rsync` che mette un file nuovo al posto
dell'overlay o del file di progetto ne toglie le ACL: il supervisore non li legge più, e la sua
app non firma. Dopo ogni sostituzione si riesegue `setup-supervisor.sh`, poi `check-host.sh`
([host/migrate.md](host/migrate.md#acl-delloverlay-e-del-file-di-progetto-543)).

Il **sudoers** (`ops/host/sudoers-supervisor`) permette:

- come `devloop`, solo `scripts/devloop-pinned` con `status`, `status *`, `report *`,
  `direction` (la direzione dell'operatore, in sola lettura, #604), `tick --dry-run`, `pin *` e
  `notify *` (#593) (con `Defaults>devloop always_set_home, secure_path=…`); nessun `watch`
  dal #683: la sveglia del supervisore legge il flusso degli eventi con la sua ACL; con uno
  `STATE_DIR` diverso dal default o con `SOURCE_REPO`, lo stesso comando dell'unità
  (`/usr/bin/env -C <clone> /usr/bin/python3 <avviatore> --state-dir <state_dir>`);
- come root, solo `systemctl start|stop|restart devloop` e `systemctl status devloop *`.

Nessun comando scrive sull'overlay di devloop. Per esempio:

```bash
sudo -u devloop /usr/bin/python3 /home/devloop/devloop/scripts/devloop-pinned status
sudo /usr/bin/systemctl restart devloop
tail -f /home/devloop/devloop/.devloop/run.log
```

Poi, a mano:

- **chiavi** in `key_dir` del supervisore (`/home/supervisor/.ghapps`, 600): solo `supervisor` e,
  finché P5-4 non è attivo, `claude-agent`. Con P5-4 attivo (`[roles.supervisor]` come tabella
  nell'overlay di devloop), le scritture del supervisore passano da
  `scripts/supervisor-token.py`, che conia un token dell'app `supervisor` con i soli permessi
  dell'azione (`issues` e `pull_requests`, e in sola lettura `actions`, `checks` e `statuses`;
  `contents` in sola lettura, solo con `--perm contents=read` e per il clone di un repository
  privato, #717),
  con `--state-dir` sullo `state_dir` di devloop
  (`/home/devloop/devloop/.devloop`), dal cui overlay legge `repo` e `[apps.supervisor]`
  (ADR 0006, R6); prima passano da `scripts/agent-token.py`, con
  l'attore `claude`, che non espone l'app `supervisor`;
- **nessun token personale** per `gh` (#643, scelta S2 dell'operatore): anche le **letture** del
  supervisore passano dalla sua app, con i soli permessi di lettura chiesti con `--perm`
  (`--perm issues=read --perm pull_requests=read`, e `actions=read`, `checks=read` o
  `statuses=read` per la CI) ([github/tokens.md](github/tokens.md));
  nessun passo sul sito, nessuna scadenza;
- **Claude Code** come utente `supervisor`, con lo stesso `npm install` del passo 5 e il login;
- gli strumenti del diario (`~/supervisor`) e la memoria di Claude Code non vengono dal
  repository: su una macchina nuova si copiano da quella vecchia ([host/migrate.md](host/migrate.md)).

### 8. Verifica

```bash
sudo bash ops/host/check-host.sh             # esce con 1 se trova errori
sudo bash ops/host/check-host.sh --no-apps   # senza interrogare GitHub
sudo bash ops/host/check-host.sh --verbose   # con i percorsi reali, per la diagnosi locale
```

Senza `--verbose` l'output, errori dei comandi compresi, nomina i parametri (`$STATE_DIR`,
`$DEVLOOP_KEY_DIR`, `$AGENT_HOME`, …), il ruolo dell'app al posto del nome di un file di chiave
(`<chiave dell'app dispatcher>`), il servizio non di default come `$SERVICE_NAME`, l'unità di
un turno come `<unità del turno>` e il progetto nelle altre unità del progetto come `$PROJECT`
(`devloop-role-watchdog@$PROJECT.timer`, #929) e gli utenti
non di default come `<AGENT_USER>`, al posto dei valori dell'host (#583): è l'output che si può
citare in un testo pubblico. Un errore nel caricamento dei parametri resta generico. Con
`--verbose` resta sull'host.

Verifica che `DEVLOOP_PATH` e `AGENT_PATH`, nei parametri e nei file installati (il file del
progetto del comando `devloop`, l'unità e il suo drop-in, i sudoers dei ruoli), abbiano solo
directory assolute: un componente relativo o vuoto (`::`, `:` iniziale o finale) è un errore, e
i setup lo rifiutano (#738). Verifica gli utenti; `key_dir`, `~/.claude` e `~/.codex` con mode 700 e il proprietario giusto;
ogni chiave `*.pem` con mode 600 e del suo utente, una chiave per app attesa e, nella `key_dir`
del supervisore, nessuna chiave in più; quando un parametro indica una `key_dir` non di default,
nessuna chiave di un'app del progetto rimasta nella `key_dir` di default del ruolo (`~/.ghapps`
e, con `PROJECT`, `~/.ghapps-<progetto>` del supervisore: un errore, #582,
[host/migrate.md](host/migrate.md#spostare-una-key_dir-582)); l'ACL `user:supervisor:--x` sulla home di devloop e
nessuna ACL per il supervisore sulle sue directory private; che il supervisore legga `run.log`;
i due sudoers (440, root, accettati da `visudo`, uguali a quelli generati); l'ACL
`user:supervisor:r--` sull'overlay e sul file di progetto, e che il supervisore li legga (#543:
un errore se un file sostituito l'ha persa); la casella (#543: il gruppo `devloop-roles`, con
dentro `supervisor`, e senza `devloop` né `devloop-agent`;
`/var/lib/devloop-coordination`, `to-supervisor/`, `to-operator/` (#663) e le
loro `done/`, di root,
del gruppo, 2770: un errore se manca; un `to-coordinator/` rimasto è un avviso, #994); che `devloop-agent` non
legga `key_dir`, lo `state_dir`, l'overlay e il file di progetto, non attraversi `key_dir`, non legga né attraversi le
altre voci dello `state_dir`, entri senza scriverle in `worktrees`, `agent-shared`,
`agent-shared/schemas`, `agent-shared/turns` e `agent-shared/tmp`, non scriva nulla in `.git`,
esegua git nel primo worktree di `worktrees` (avviato da `devloop` con `sudo -n -E` e il solo
`safe.directory` di quel worktree, come in un turno; senza worktree un avviso, #500),
e che l'overlay abbia `[agent_user] name = "devloop-agent"`; la home di `devloop-agent` (1770,
root) e, come `devloop-agent`, i file e i binari delle CLI, come il controllo all'avvio (#438);
le directory delle CLI (1770, root, scrivibili e con lo sticky bit) e che contengano solo le voci
della lista `AGENT_CLI_ALLOWED` (#517);
alla radice della home i segnaposto di root di `AGENT_HOME_SEALED`, che `devloop-agent` non
scrive né sostituisce, e solo le voci delle liste; che `devloop-agent` non possa usare `cron` né
`at` (i file allow e deny), senza lavori nelle loro code né linger (ADR 0011, D6 e D7, #792);
che `sudo` non sia sudo-rs e che l'ambiente arrivi a `devloop-agent` con `sudo -n -E` come
`devloop`, come il controllo all'avvio (#496; un errore con la correzione `update-alternatives
--set sudo /usr/bin/sudo.ws`, o con il `SETENV` mancante);
il lock per repository (la directory
di root, 3770, del gruppo `devloop-repos`; `devloop` nel gruppo, `devloop-agent` e il supervisore
fuori; `devloop-agent` che non vi entra; il file di `tmpfiles.d`; `repo_lock_dir` nell'overlay);
l'unità (uguale a quella generata, `KillMode=mixed`; con `PROJECT` l'unità template e la drop-in),
che nessun'altra unità di devloop dell'host gestisca lo stesso repository, e lo stato del
servizio; il comando `devloop` e il file del progetto (#588: uguali a quelli generati, 755 e 644 di
root, in una directory di root non scrivibile da altri; un avviso se mancano); che `devloop-agent` scriva le voci di `AGENT_CLI_WRITABLE`; `--version` di ogni CLI
come `devloop-agent` e, sempre come `devloop-agent`, un prompt che le fa eseguire `git --version`
con il loro strumento di shell (#494: passa dal modello, con la rete e il login della CLI; un
errore se non risponde con `git version` o se nell'output c'è un `permission denied`); che i
clone dei ruoli si aggiornino (#717: come l'utente del ruolo e senza scrivere nel clone; per un
repository pubblico, `git ls-remote origin` dal clone, con la sua configurazione; per uno privato,
che la sua app con `contents=read` legga il repository; non con `--no-apps`); i permessi delle
app dei ruoli contro i loro manifest (#726: per il supervisore, quando l'overlay ne dichiara
l'app, `[apps.supervisor]`; come l'utente del ruolo, con la sua `key_dir`,
`scripts/<ruolo>-token.py --check` dal clone da cui il ruolo prende i suoi token, che legge
l'installazione con il JWT dell'app, senza coniare token né eseguire comandi: un permesso di
`ops/github/apps/<ruolo>.json` che manca o che il proprietario
non ha accettato è un errore, uno in più un avviso; `contents: read` mancante è un avviso per un
repository pubblico, un errore per uno privato; uno script dei token senza `--check`, di prima di
#726, è un avviso; non con `--no-apps` né con `--read-only`); se il
repository gestito è pubblico o privato (#718: un `git ls-remote` anonimo) e, se è privato, che
l'overlay abbia `[apps.dispatcher]`, che il clone e la copia fissata ci siano e che il fetch del
clone con il token del dispatcher riesca, come `devloop` (`devloop fetch`; con `--read-only`
`devloop fetch --check`, che non scrive nulla: [Un repository privato](#un-repository-privato));
e `devloop apps`
(ogni app, la sua installazione e i suoi permessi). Con `--dry-run` stampa, senza eseguirle, le
verifiche che passano da `sudo` o dalla rete.

Delle prove delle CLI (`--version` e strumento di shell) lo script riporta **solo l'esito, con il
codice di uscita** (`ok: … (uscita 0)`, `ERRORE: … (uscita N; l'output non si stampa …)`), mai
l'output della CLI né il testo del modello (#530): chi esegue la verifica, anche un agent, non lo
legge. Per vederlo si ripete la prova a mano
([host/migrate.md](host/migrate.md#file-delle-cli-di-root-sullutente-degli-agent-438), passo 5).
Il coordinatore è ritirato (ADR 0013, passo 5, #966): del coordinatore lo script non verifica più
utente, `key_dir`, sudoers, copia di root, app né sessione. Se l'overlay del progetto lo dichiara
ancora (`[apps.coordinator]` o `[roles.coordinator]`) è un errore, perché ferma devloop, con il
rimando a [Il coordinatore tolto (ADR 0013, passo 5,
#938)](host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938); altrimenti lo dice in una
riga (`nessun coordinatore per questo progetto`), senza errore.

Poi, come in [docs/devloop/guide.md](../docs/devloop/guide.md#installation-as-a-dedicated-user),
con il comando `devloop` del passo 4:

```bash
devloop status
devloop tick --dry-run
```

### 9. Avvio

L'attivazione è dell'operatore: il loop spende le quote degli agent.

```bash
sudo systemctl start devloop
sudo systemctl enable devloop       # se deve ripartire al boot
sudo -u devloop -H tail -f /home/devloop/devloop/.devloop/run.log
```

L'unità (`ops/host/devloop.service`, o con `PROJECT` l'istanza dell'unità template
`ops/host/devloop@.service` con la drop-in del progetto, come `devloop@devloop` sull'host di
questo repository dal #563) ha: utente `devloop`,
`WorkingDirectory` sul clone, `PYTHONUNBUFFERED=1`, il `PATH` con `~/.local/bin` prima,
`ExecStart` sul launcher della copia fissata, stdout e stderr in append su `<state_dir>/run.log`,
`KillMode=mixed` (SIGTERM solo al processo principale: devloop smette di pianificare e aspetta le
azioni in corso, fino a `agent_timeout_seconds`), `TimeoutStopSec=4200`, `NotifyAccess=main`
(durante l'arresto devloop chiede più tempo a systemd, con `EXTEND_TIMEOUT_USEC`, finché aspetta
i turni in corso al segnale entro i loro limiti, mai oltre la fine del più lungo più 600
secondi: un `agent_timeout_seconds` più alto di 3600 non fa uccidere il loop a metà di un
turno, #978), `Restart=on-failure`
con `RestartSec=60`, e `RestartPreventExitStatus=4` (dopo l'allarme di tre tick falliti il loop
resta fermo, come descritto in *Continuous loop* della guida di devloop).

**Avvisi all'operatore (#593).** L'unità ha `OnFailure=devloop-failed@<progetto>.service`
(`_default` senza `PROJECT`): quando systemd la lascia nello stato failed (il codice 4, o il limite
dei riavvii), l'unità template `ops/host/devloop-failed@.service`, che `setup-devloop.sh`
installa una volta per host, esegue come root il comando devloop dell'host con `--project
<progetto> notify --service-failed <progetto>`: l'avviso parte sul canale di `[notify]`
dell'overlay del progetto, al più una volta per intervallo, o resta una riga nel journal senza
canale. Il canale (un bot Telegram, solo in uscita, con il token in un file 600 della key_dir di
`devloop`), `operator_mentions` e la prova `devloop notify --test` sono dell'operatore
([docs/devloop/guide.md](../docs/devloop/guide.md#notices-to-the-operator); su un host attivo
[migrate.md](host/migrate.md#avvisi-alloperatore-593)). Supervisore e coordinatore inviano con
`devloop-pinned notify`, che i loro sudoers ammettono; `check-host.sh` verifica l'unità e, con
`[notify]`, proprietario e permessi del file del token. Con `[notify] backend = "mailbox"` (#1050)
gli avvisi vanno invece in `to-operator/` della casella, mandati dall'utente `devloop` con
`mailbox.sh send --to operator` della copia di root del supervisore, come root con l'unica
regola di sudo che `sudoers-supervisor` gli dà per quel comando esatto (l'unico che lo script
gli ammette); `devloop` non ha permessi sulla casella, e il messaggio pubblicato è di root; il
watchdog dei ruoli non vi scrive più anche lui, salvo come ripiego
([migrate.md](host/migrate.md#gli-avvisi-nella-casella-con-devloop-notify-1050)).

### 10. Coordinatore (facoltativo)

**Ritirato** (ADR 0013, passo 5, #938, #966): un overlay con `[apps.coordinator]` o
`[roles.coordinator]` ferma l'avvio di devloop, e il coordinatore non si installa più: il suo
script di setup, il suo involucro della sveglia, il suo sudoers, lo script del token, il manifest
della sua app e il suo runbook sono tolti (#966). Un host che lo ha lo toglie con [Il coordinatore
tolto (ADR 0013, passo 5, #938)](host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938), e
`check-host.sh` verifica solo che l'overlay non lo dichiari più. Le sue funzioni sono del
supervisore o dell'operatore ([ADR
0013](../docs/adr/0013-devloop-senza-coordinatore-e-piano-di-controllo.md#1-le-funzioni-del-coordinatore-e-la-dismissione)).

Restano qui, finché le issue che ritirano i servizi condivisi non li tolgono, i servizi dei ruoli
che il coordinatore condivideva con il supervisore: il risveglio, il flusso degli eventi, il
watchdog e la sentinella, il riposo, la pausa, i ruoli spenti, le sessioni all'avvio e la
manutenzione dell'host. La pulizia di `done/` delle caselle gira dalla copia di root del
supervisore: una drop-in che gira ancora da quella del coordinatore è diversa dal checkout, un
avviso di `check-host.sh`, e `setup-supervisor.sh` la porta sulla sua. Dal #994 la casella del
coordinatore, `to-coordinator/`, non c'è più, e i suoi parametri (`COORDINATOR_USER`,
`COORDINATOR_OPS_DIR`, `COORDINATOR_WAIT_PERIOD`, `EVENTS_STALE_AFTER` e gli altri
`COORDINATOR_*`) non li legge nessuno script: una `to-coordinator/` rimasta è un avviso di
`check-host.sh`, e la si archivia e toglie, con la copia di root del coordinatore e le righe dei
suoi parametri, con [La casella del coordinatore tolta
(#994)](host/migrate.md#la-casella-del-coordinatore-tolta-994).

**`check-host.sh --read-only`** fa le verifiche del passo 8 senza avviare nessuna CLI (né
`--version` né lo strumento di shell: nessun modello, nessuna quota, nessuna scrittura nelle
sessioni o nelle cache delle CLI), senza `devloop apps` e senza scrivere nulla; stampa solo righe
di stato. Delle CLI verifica che ci siano. Gira dalla directory `/` e con Python isolato, così
nessun file della directory di chi lo lancia entra nelle verifiche.

**Il risveglio** (#543, #602). Il risveglio, `role-wait.sh`, serve il **solo supervisore**
(#991): il coordinatore è ritirato (ADR 0013, passo 5), e `--role coordinator` è un'opzione
sbagliata (esce con 2), come il suo filtro degli eventi, il tail di `run.log` e l'avviso del
flusso fermo, tolti con lui. Il supervisore lo esegue dalla sua copia di root, che
`setup-supervisor.sh` installa in `SUPERVISOR_OPS_DIR` (`/usr/local/lib/devloop-supervisor`; con
`PROJECT`, `/usr/local/lib/devloop-supervisor-<progetto>`): `bash
/usr/local/lib/devloop-supervisor/host/role-wait.sh --role supervisor`. Esce con 0 e una riga per
motivo al primo di questi: un messaggio in `to-supervisor/` della casella (`casella:`, subito,
senza consumarlo), un evento del flusso (`evento:`: ogni evento, non la riga della base di
`devloop watch` né la routine, sotto), un salto del flusso degli eventi (`flusso:`, sotto), il
servizio non attivo (`servizio:`, una volta per cambio di stato), o la fine del periodo
(`ROLE_WAIT_PERIOD`, 3600 secondi, o `--period`; `periodo:`). Legge la casella ogni secondo, il
flusso ogni 5 secondi e il servizio ogni minuto; non esegue nulla come `devloop`. Tiene il suo
stato (il cursore del flusso, l'ultimo stato del servizio, l'ultimo cambio della manutenzione) in
`~/.local/state/devloop-supervisor-wait/<progetto>/` (`_default` senza `PROJECT`).

**Il flusso degli eventi** (#683). GitHub lo legge solo `devloop run`: un suo thread, ogni 60
secondi, anche durante un'azione lunga, scrive gli eventi che `devloop watch` stamperebbe, con le
stesse distinzioni (label, `operator reply`, allarmi, la routine di #682), in
`<state_dir>/events/`: `events.log`, in sola aggiunta, una riga per evento con un numero
progressivo e l'ora UTC; `events.log.1`, il segmento precedente (la **rotazione** avviene a
**10 MiB**, e si conservano solo il segmento corrente e uno precedente); `alive`, il **segno di
vita**, l'ora dell'ultima lettura di GitHub riuscita, anche senza eventi; `id`, l'identità del
flusso. Il formato è nella
[reference](../docs/devloop/reference.md#the-stream-of-the-events). La directory e i file sono di
`devloop` (750 e 640): `setup-supervisor.sh` dà all'utente del ruolo
**un'ACL di sola lettura** (scelta dell'operatore su #683) sulla directory (`r-x`, con l'ACL di
default `r--` per i segmenti nuovi) e sui file, e l'attraversamento (`--x`) della home di devloop
e dello `state_dir`, nient'altro dello `state_dir`. L'ACL è per progetto: l'utente di un ruolo
condiviso fra più progetti (#643) la riceve sul flusso di ciascun progetto che serve,
dall'esecuzione di `setup-*.sh` di quel progetto. Il ruolo legge il flusso come sé stesso: le
sveglie non eseguono `devloop watch` come `devloop`, e i sudoers dei ruoli non hanno più la sua
regola. `check-host.sh` verifica che il flusso sia scrivibile solo da `devloop` e leggibile dai
ruoli del progetto, e che i sudoers dei ruoli non abbiano più la regola di `devloop-pinned watch`.

Ogni risveglio tiene il suo **cursore** (l'ultimo evento letto) nel suo stato, uno per ruolo e
per progetto: un ruolo non consuma gli eventi dell'altro, e un progetto non legge né sposta il
cursore di un altro. Il filtro su quali eventi svegliano chi resta nel risveglio. **Al primo
avvio** per un progetto, senza cursore, il risveglio crea la base alla fine del flusso e lo dice
in una riga (`flusso: base …`), senza svegliarsi. **Dopo la sostituzione del flusso** (un altro
`id`), o quando il cursore chiede eventi non più conservati, lo dice in una riga (`flusso: …`),
che sveglia il ruolo, e riprende dal primo evento ancora conservato: nessun evento si perde in
silenzio. Un flusso che non si legge (manca, o manca l'ACL) è un avviso su stderr, una volta.

Il risveglio non segnala il **flusso fermo** (`eventi fermi:`, il segno di vita troppo vecchio):
era della sveglia del coordinatore, ed è tolto con il suo ramo (#991), e il suo parametro
`EVENTS_STALE_AFTER` con #994. `devloop watch` interattivo resta su GitHub, con le sue opzioni e il suo file di stato: il
flusso serve solo la sveglia e la sentinella del supervisore.

**La routine non sveglia il supervisore** (#682). `devloop run` la riconosce per l'autore che
verifica, mai per il testo: l'archivio di un giorno del riepilogo giornaliero (`report by`, il
record `report` di `devloop report` scritto dall'identità del dispatcher; l'aggiornamento del
corpo dell'issue del riepilogo non è un evento) e i commenti della sua app di ruolo
(`supervisor comment`, solo con `[roles.supervisor]` come tabella). Il risveglio salta l'archivio
del riepilogo e i commenti del supervisore stesso. Restano risvegli, come prima, i commenti del
dispatcher sull'issue degli allarmi (i suoi avvisi), i commenti dell'operatore, le label e ogni
commento che devloop non attribuisce a un ruolo: un supervisore senza la sua app di ruolo firma
con l'app del suo agent, e i suoi commenti svegliano come prima.

A ogni avvio lo script scrive il **battito** del ruolo, `COORDINATION_DIR/heartbeat/<ruolo>`:
l'ora (secondi dall'epoca) e il periodo, 664 del gruppo dei ruoli. Un battito che non si scrive è
un avviso su stderr, non ferma il risveglio. Il primo messaggio di `start-role.sh` dà a ciascun
ruolo il comando di risveglio suo e dell'altro.

**Watchdog dei ruoli** (#602; ADR 0002, seconda precisazione del 2026-11-23, punto 6). Un timer
systemd per progetto, `devloop-role-watchdog@<progetto>.timer` (`_default` senza `PROJECT`, che
non coincide con nessun progetto), avvia ogni 5 minuti
`devloop-role-watchdog@<progetto>.service`, che esegue `role-watchdog.sh` dalla copia di root `WATCHDOG_OPS_DIR` (`/usr/local/lib/devloop-role-watchdog`; con `PROJECT`,
`-<progetto>`) con i parametri del progetto copiati lì. Controlla il solo supervisore (#967: il
coordinatore è ritirato, e il watchdog non lo controlla né gli scrive più, anche se il file dei
ruoli accesi lo dice ancora acceso). Il supervisore è fermo se il suo battito manca o è più
vecchio di due periodi (quello scritto nel battito), o a riposo con un'anomalia; allora nessun
altro ruolo lo gestisce, e il watchdog manda un avviso all'operatore e lascia un messaggio in
`to-supervisor/`, per quando riparte (il suo runbook, "Stopped roles").

**Le sveglie consegnate** (#1003). Un battito con il periodo di ore non basta: un supervisore
fermo dopo una sveglia, per esempio su una domanda interattiva della CLI, resterebbe «ok» fino a
due periodi. `role-wait.sh` registra ogni sveglia consegnata, cioè ogni sua uscita con 0 con le
righe per il ruolo, in `COORDINATION_DIR/heartbeat/<ruolo>.delivered` ("<ora>[
cursore=<id>:<numero>] avvio=<avvio>", 664, con l'avvio di `start-role.sh` della sua sessione dal
#1171 e, dal #1217, il suo cursore del flusso, per la sentinella), e lo toglie al suo avvio
successivo, con o senza `--rest`, prima del battito: il ruolo ha risposto rilanciando la sveglia.
La sveglia consegnata e la consegna fallita (`<ruolo>.delivery-failed`, "<ora> <motivo>
avvio=<avvio>") contano solo se sono dell'avvio dell'ultimo battito o riposo
(`<ruolo>.session`, #1171): quelle di una sessione precedente, o, per un registro senza l'avvio,
più vecchie dell'ultimo battito o riposo, non aprono un episodio sulla sessione nuova, e il
watchdog lo dice nel journal (`è di un avvio precedente del ruolo: non conta`). Su un host già
attivo: [host/migrate.md](host/migrate.md#le-sveglie-della-sessione-precedente-e-lavviso-unico-al-passaggio-alla-casella-1171). Un'uscita con un errore o per un segnale non è una sveglia consegnata. Fuori dal
riposo, qualunque sia il periodo, il watchdog vede **in anomalia**, e lo segnala come un ruolo
fermo, il supervisore con una sveglia consegnata senza risposta da più di **900** secondi, anche
con il battito già più vecchio di due periodi (l'avviso non cambia e non si ripete); e, con il
battito valido, quello con un messaggio in `to-supervisor/` da più di 900 secondi dal suo arrivo:
la sveglia legge la casella ogni secondo, e non gira. I controlli del riposo, della pausa e della
manutenzione restano i loro (300 secondi), e i ruoli spenti restano spenti. Il watchdog legge il
registro per nome, con l'attraversamento di `heartbeat/` che ha già: nessuna ACL nuova. Su un host
già attivo: [host/migrate.md](host/migrate.md#le-sveglie-consegnate-senza-risposta-1003).

L'avviso nomina il progetto, e lo stesso messaggio non si ripete finché lo stato non cambia (lo
stato sta in `/var/lib/devloop-role-watchdog/<progetto>`, `StateDirectory=`; la parte del
coordinatore di uno stato salvato prima di #967 non conta più). **L'avviso
all'operatore** (#744) va, una volta per cambio di stato, in `to-operator/` della casella (#663,
che l'operatore e l'agent dell'host leggono come root, `mailbox.sh read`; e una volta al primo
controllo con il supervisore già fermo per il watchdog di prima di #744, o di prima di #967, che
lo diceva al solo coordinatore) e nel journal
(`journalctl -u devloop-role-watchdog@<progetto>`, le righe `avviso all'operatore:`); e, con
`[notify]` nell'overlay, con `devloop notify` del progetto, ripetuto a ogni intervallo di
`[notify]` (900 secondi per default) finché il supervisore resta fermo. Il watchdog non ha chiavi
né token e non legge l'overlay: finché il supervisore è fermo o in anomalia tiene l'avviso nel
suo stato (il file `operator`, "<da quando> <testo>"), e lo toglie quando non lo è più. Dopo ogni
controllo riuscito l'`OnSuccess=` avvia `devloop-role-watchdog-notify@<progetto>.service`, che
come root esegue `devloop --project <progetto> watchdog alarm` (il comando `devloop` dell'host):
legge solo quel file, del watchdog, aperto senza seguire link e controllato sul descrittore aperto
(regolare, suo, con un solo nome, al più 4096 byte), e lo passa all'utente devloop del progetto con `devloop notify
--key roles-stopped:<progetto>:<da quando>`, come l'allarme della manutenzione; senza `[notify]`
scrive nel suo journal (`journalctl -u devloop-role-watchdog-notify@<progetto>`) che l'avviso è
solo in `to-operator/` e nel journal del watchdog. Con `[notify] backend = "mailbox"` (#1050), che
il watchdog legge dal file `notify` del flusso degli eventi scritto da `devloop run`, l'avviso va
in `to-operator/` una volta sola, con `devloop notify --require-channel`, e il watchdog non ve lo
scrive anche lui; quando `devloop notify` non lo consegna, o l'overlay non ha più `[notify]`,
l'unità esegue come il watchdog `role-watchdog.sh` di `WATCHDOG_OPS_DIR` con
`DEVLOOP_WATCHDOG_MODE=fallback`, la scrittura diretta di ripiego, una volta per avviso
([host/migrate.md](host/migrate.md#gli-avvisi-nella-casella-con-devloop-notify-1050)). Il testo è
quello dei messaggi ai ruoli, senza altri dettagli dell'host. Su un host già attivo:
[host/migrate.md](host/migrate.md#avviso-alloperatore-del-watchdog-dei-ruoli-744), e per il
watchdog del solo supervisore
[host/migrate.md](host/migrate.md#il-watchdog-del-solo-supervisore-967). Il timer rileva e non agisce: non ha chiavi GitHub e non avvia né ferma
nulla. Un controllo che fallisce (un battito che non si legge, un messaggio che non si scrive)
attiva l'`OnFailure=`, `devloop-role-watchdog-failed@<progetto>.service`, che lo scrive una volta
in `to-supervisor/` (in `to-operator/` con il supervisore spento o non noto).

L'unità gira come `WATCHDOG_USER` (`role-watchdog`; con `PROJECT`, `role-watchdog-<progetto>`), un
utente di sistema senza home né shell, **uno per progetto**, che **non** è nel gruppo dei ruoli:
entra solo nella casella del suo progetto, con le ACL che mettono gli script di setup (`--x` su
`COORDINATION_DIR`, `heartbeat/` e `rest/`, `rwx` su `to-supervisor/`, che fino al #684 era
`-wx`, e `-wx` su `to-operator/`, dal #744, senza elencarla; da #967 non scrive più in
`to-coordinator/`, e da #994 non ha più la sua ACL, che se ne va con la casella), e scrive solo
lì (`ReadWritePaths=`, con `ProtectSystem=strict`). Così le istanze di due progetti sullo stesso
host non leggono la casella dell'altro. `setup-supervisor.sh` installa le quattro unità template
in `SYSTEMD_DIR` (una volta per host) e, quando il progetto ha ruoli da sorvegliare (il
supervisore acceso, #751), l'utente, le ACL, la copia di root, le drop-in delle due istanze
(`ops/host/role-watchdog-project.conf`) e il timer abilitato e avviato (`systemctl enable
--now`). `check-host.sh` verifica la copia del supervisore e, con il watchdog del progetto, le
unità, le drop-in, il timer abilitato, l'utente fuori dal gruppo e le sue ACL sulla casella.

**I ruoli accesi** (#751; [guida](../docs/devloop/guide.md#role-setups-of-a-project)). Il
watchdog e la sentinella considerano solo i ruoli accesi: il supervisore con `[roles.supervisor]`
come tabella dell'overlay; il coordinatore, ritirato (ADR 0013, passo 5, #966), è sempre spento:
`[roles.coordinator]` e `[apps.coordinator]` fermano devloop e non restano nell'overlay
([host/migrate.md](host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938)). Il watchdog e
la sentinella non leggono l'overlay: leggono i due flag nel
file `roles` del flusso degli eventi (`<state_dir>/events/roles`, `supervisor=on|off
coordinator=on|off`, 640 di `devloop`, con le ACL di sola lettura del flusso), che `devloop run`
scrive al suo avvio e `setup-supervisor.sh` scrive dall'overlay, atomicamente, quando installano il watchdog. Un file che manca o non si legge è un **errore
dell'installazione**, mai dei ruoli spenti: il controllo del watchdog fallisce, e la sentinella
esce con 1. Di un ruolo spento non valutano niente e non gli scrivono niente: lo dicono una volta
nel journal, una riga `informazione: … è spento`; il suo stato di riposo, che `devloop run` non
conta più, resta dov'è. Il watchdog guarda il solo flag del supervisore (#967). Il supervisore
acceso, fermo o in anomalia: l'avviso va all'operatore (`to-operator/`, il journal, `devloop
notify`), e il messaggio in `to-supervisor/`. Il fallimento del watchdog va in `to-supervisor/`
con il supervisore acceso all'ultimo controllo riuscito (il watchdog ne tiene la lista nel suo
stato, il file `roles`: l'unità `-failed@` non legge le home), o in `to-operator/` senza. `start-role.sh` non avvia il coordinatore, e `check-host.sh` non ne verifica
utente, chiave, sudoers, clone, copia, app né sessione: un overlay che lo dichiara ancora è un
suo errore (passo 8). Con il watchdog, verifica che il file `roles` ci sia e dica i ruoli
dell'overlay. Il watchdog e la sentinella non richiedono il coordinatore: `setup-supervisor.sh`
li installa, e ne aggiorna le copie, con il solo supervisore acceso, e `check-host.sh` li
verifica. Si cambia l'assetto a servizio fermo: l'overlay, poi `setup-supervisor.sh`, l'avvio e
`check-host.sh`
([host/migrate.md](host/migrate.md#ruoli-accesi-per-progetto-751)).

**Il riposo dei ruoli** (#684; [ADR 0002, precisazione del
2026-11-26](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-26-il-riposo-dei-ruoli-684)).
A coda vuota ogni risveglio periodico di un ruolo rilegge dalla cache tutto il contesto della
sessione, senza trovare niente da fare. Un ruolo che a fine turno non ha niente da fare entra
quindi in **riposo**: lancia in background `role-wait.sh --role <ruolo> --rest` al posto della
sveglia normale, che prende il lock `COORDINATION_DIR/rest/<ruolo>.lock` (con `flock`: il lock
tenuto prova che la sessione è viva), scrive lo **stato di riposo** `rest/<ruolo>` ("<inizio>
riposo", 664), e non scrive battiti. Se la casella ha già un messaggio, o il flusso un evento per
il ruolo, non entra in riposo: è un risveglio come gli altri. Altrimenti aspetta solo il
**segnale della sentinella**, `rest/<ruolo>.wake`, scritto dopo l'inizio del riposo: non legge
GitHub né altro che possa bloccarsi, ed esce con una riga `sentinella: <motivo>`. Il ruolo
rilancia allora la sveglia normale, che toglie lo stato, scrive il battito e gli dà gli eventi dal
suo cursore. La directory `rest/` è di root, del gruppo dei ruoli, **3770**: con lo sticky bit
ognuno rimuove o sostituisce solo i suoi file. Se la CLI di un ruolo non regge l'attesa, il ruolo
usa la sveglia normale, come prima (la prova delle CLI è nel passo sull'host,
[host/migrate.md](host/migrate.md#il-riposo-dei-ruoli-684)).

La **sentinella** è un servizio per progetto, `devloop-role-sentinel@<progetto>.service`
(`ops/host/role-sentinel.sh`, dalla copia di root del watchdog, `WATCHDOG_OPS_DIR`), senza
modello, senza chiavi e senza battiti per nessuno, che serve il **solo supervisore** (#991): il
flag del coordinatore nel file dei ruoli accesi non conta, e il suo stato di riposo, la sua casella
e `run.log` non si leggono più. Un giro ogni 5 secondi: mentre il supervisore è a riposo lo
sveglia, con lo stesso filtro della sua sveglia, una volta per riposo: un messaggio nella sua
casella; un evento del flusso scritto dopo l'inizio del riposo (ogni evento, tranne la routine),
letto con un cursore della sentinella; il servizio di devloop non attivo (a ogni cambio di stato);
il **lavoro** che `devloop run` trova con il supervisore a riposo (sotto). La sentinella non legge
l'overlay, che ha i segreti del progetto. Il **controllo giornaliero**: all'ora fissa UTC
`REST_DAILY_CHECK` (default **00:30**, dopo l'ora consueta del riepilogo giornaliero, ma
indipendente dalla sua pubblicazione) sveglia il supervisore se il riposo è cominciato prima:
senza niente da fare, torna a riposo. L'attesa a riposo dura così al
più un giorno (`role-wait.sh --rest` stesso esce dopo 25 ore senza segnale). La sentinella toglie
il suo segnale quando il ruolo non è più a riposo. Contro il blocco, l'unità è `Type=notify` con
`WatchdogSec=120` (un segno di vita a ogni giro, `systemd-notify WATCHDOG=1`), `Restart=on-failure`
e `OnFailure=devloop-role-sentinel-failed@<progetto>.service`, che avvisa l'operatore con `devloop
notify --sentinel-failed <progetto>`, come per il servizio di devloop (#593). Il cursore del
flusso avanza solo alla fine di un giro (#1233): una sentinella riavviata da systemd a metà giro
rilegge gli eventi di quel giro, e gli eventi arrivati mentre era ferma la svegliano al riavvio;
il cursore del supervisore non cambia, e la sua sveglia li dà tutti. Gira come
`SENTINEL_USER` (`role-sentinel`; con `PROJECT`, `role-sentinel-<progetto>`), un utente di sistema
del solo progetto, fuori dal gruppo dei ruoli, con privilegi minimi: `--x` su `COORDINATION_DIR`
e, dal #1217, su `heartbeat/` (la sveglia consegnata, letta per nome),
`-wx` su `rest/` (la sola scrittura, il segnale di risveglio e il registro della presa in carico, `ReadWritePaths=` della drop-in
`ops/host/role-sentinel-project.conf`), `r-x` su `to-supervisor/`, la sola
lettura del flusso degli eventi e l'attraversamento della home di devloop e dello `state_dir` (la
lettura di `run.log` resta nelle ACL, inutilizzata dal #991; quella di `to-coordinator/` se ne va
con la casella, #994); il suo stato (il cursore del flusso, l'ultimo stato del servizio) in
`/var/lib/devloop-role-sentinel/<progetto>` (`StateDirectory=`). Su un host già attivo:
[host/migrate.md](host/migrate.md#la-sveglia-e-la-sentinella-del-solo-supervisore-991).

**Il monitor durante una domanda interattiva** (#1217). Dopo una sveglia consegnata la sessione
del supervisore può fermarsi su una domanda interattiva della CLI (per esempio il rifiuto di
un'azione da parte della revisione automatica dei permessi): nessuna sveglia aspetta, e il
watchdog lo vede solo dopo 900 secondi. Fuori dal riposo la sentinella resta allora il **monitor
degli eventi**: finché `heartbeat/supervisor.delivered` (o `heartbeat/supervisor.delivery-failed`)
c'è, conta, con il filtro della sveglia e il suo cursore, gli eventi scritti dopo la consegna, e i
messaggi della casella, e li registra in `rest/supervisor.pending` ("<consegna> <dal> <eventi>
<messaggi>", 644). Non consuma nulla: gli eventi restano nel flusso dopo il cursore del supervisore,
che li riceve tutti quando rilancia la sveglia (la **presa in carico**), e la sentinella toglie
allora il registro. Non scrive nella sessione, non conferma domande e non ritenta azioni rifiutate:
la domanda la decide l'operatore. Il watchdog aggiunge al perché di una sveglia senza risposta, o di
una consegna fallita, ciò che il monitor ha rilevato, e se la sentinella non è attiva, con la
chiave della consegna: l'avviso resta uno, anche quando i conteggi crescono; prima dei 900 secondi
lo dice solo nel journal. `check-host.sh`, con una sveglia non ancora presa in carico, legge il
pannello della sessione come l'utente del ruolo (`tmux display-message` e `capture-pane`, senza
tasti) e segnala l'**attesa interattiva**, con ciò che il monitor ha rilevato. Su un host già
attivo: [host/migrate.md](host/migrate.md#il-monitor-del-supervisore-durante-le-domande-interattive-1217).

**Il loop e il riposo.** Con `rest_dir` in `[run]` dell'overlay (il percorso di
`COORDINATION_DIR/rest`, letto da `DEVLOOP_USER` con l'attraversamento `--x` della casella e di
`rest/`), `devloop run` resta acceso ma **non avvia un controllo di prontezza né
un'implementazione mentre un ruolo è a riposo**: trattiene il lavoro e aspetta che lo stato di
riposo sia tolto; poi parte subito. Con un ruolo a riposo scrive il lavoro nel file `hold` del
flusso degli eventi (`<prima volta> <ruoli> <lavoro>`): le azioni trattenute e la coda, anche
quando nessuna azione può partire (un'issue bloccata da un prerequisito); su quel file la
sentinella sveglia i ruoli a riposo. Se un ruolo non si sveglia entro `rest_wake_timeout` secondi
(default **300**) dal primo rilevamento del lavoro, il lavoro resta fermo e l'operatore lo sa con
`devloop notify`, una volta. Se `devloop run` non legge `rest/` (manca, o manca la sua ACL) non lo
prende per un riposo assente: trattiene il lavoro, scrive `unknown` al posto dei ruoli e avvisa
l'operatore, una volta ([reference](../docs/devloop/reference.md#the-roles-at-rest)). Senza
`rest_dir` il loop non guarda il riposo, né la pausa e la manutenzione: per questo
`check-host.sh` segnala come errore un overlay senza `rest_dir`, e `maintenance start` si rifiuta
(#729).

**Il watchdog e il riposo.** Il watchdog vede ogni ruolo in tre stati: **attivo** (battiti
regolari); **a riposo** (lo stato di riposo, la sentinella attiva, il lock tenuto: una riga
`informazione:` nel journal, una volta per ingresso, «a riposo dal …, coda vuota», mai un allarme);
**fermo** (nessun riposo valido, e il battito manca o è più vecchio di due periodi: l'allarme di
prima; fuori dal riposo, una sveglia consegnata senza risposta da più di 900 secondi è
un'anomalia anche prima, #1003, «Le sveglie consegnate»). È **fermo**, non a riposo, anche il ruolo svegliato dalla sentinella (il segnale
`rest/<ruolo>.wake` scritto dopo l'inizio del riposo) che non toglie il riposo entro
`REST_WAKE_TIMEOUT` secondi dal segnale (#746): il suo risveglio non gira, per esempio perché la
CLI l'ha fermato per la memoria, e il segnale non lo legge nessuno. Il watchdog lo segnala come
ogni ruolo fermo, con l'avviso all'operatore (#744) quando è il coordinatore; del segnale dice
solo il tipo (casella, evento, riga di `run.log`, …), non il motivo, che può contenere percorsi
dell'host. A riposo segnala come un ruolo fermo anche le **anomalie**: la sentinella non attiva; il
lock non tenuto (la sessione è morta); il riposo dichiarato con del lavoro, cioè la coda
non vuota o il lavoro trattenuto, come li scrive `devloop run` nel file `hold`, da più di
`REST_WAKE_TIMEOUT` secondi, o un messaggio nella sua casella
da più di `REST_MAILBOX_AGE` secondi dal suo arrivo (entrambi default **300**, parametri di
`params.env`). Per questo il watchdog ha anche `--x` su `rest/`, `rwx` (non più `-wx`) sulle due
caselle (ne legge i nomi e le ore dei messaggi, non il contenuto) e la lettura del flusso degli
eventi, con l'unità che legge lo `state_dir` (`ProtectHome=read-only`). `setup-supervisor.sh`
prepara tutto con il watchdog; `check-host.sh` verifica la directory
`rest/` (3770), le unità e la drop-in della sentinella, il servizio abilitato e attivo, il suo
utente fuori dal gruppo e le ACL della sentinella e di devloop. Su un host già attivo:
[host/migrate.md](host/migrate.md#il-riposo-dei-ruoli-684).

**La pausa dell'operatore** (#685; [ADR 0002, precisazione del 2026-11-26 sulla
pausa](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-26-la-pausa-delloperatore-685)).
Il riposo vale solo quando non c'è niente da fare; la **pausa** ferma tutto anche con issue e PR
aperte, ed è il secondo motivo dello stesso meccanismo. La apre e la chiude **solo l'operatore**,
come root, con il comando `devloop` dell'host (passo 4): `devloop --project <progetto> pause`
per la pausa (il servizio fermo, i ruoli in pausa), `devloop --project <progetto> resume` per la
ripresa (il servizio riparte, i ruoli si svegliano).

`pause` scrive la pausa `COORDINATION_DIR/rest/pause` ("<inizio> pausa", 644 di root), poi ferma il
servizio con `systemctl stop`: `devloop run` finisce il tick e le azioni in corso, e a `SIGTERM` non
avvia altri tick. `resume` toglie la pausa, poi avvia il servizio. Conta solo il file di root: i
ruoli scrivono in `rest/`, ma un loro file `pause` non è una pausa, e quello di root non lo possono
togliere né sostituire (lo sticky bit di `rest/`), né rinominare `rest/` per farlo sparire (lo
sticky bit di `COORDINATION_DIR`, 3770 con #685: `pause` si ferma senza i due); una loro directory
`pause` al posto del file ferma `pause`, che chiede di toglierla. Nessun ruolo ha una regola di sudo
per il comando `devloop`. Mentre la pausa c'è, `devloop run` (con `rest_dir` nell'overlay) esce subito senza tick,
anche se qualcuno avvia il servizio (il supervisore può farlo, con il suo sudoers): solo `resume`
chiude la pausa. In pausa:

- **i ruoli** aspettano con lo stesso comando, lo stesso stato e la stessa sentinella del riposo, con
  il motivo `pausa`: `role-wait.sh`, con o senza `--rest`, scrive il battito, toglie lo stato di
  prima e, con la casella vuota, scrive lo stato `rest/<ruolo>` "<inizio> pausa", tiene il lock e
  aspetta, quanto dura la pausa; una sveglia normale o un riposo già in attesa entrano in pausa da
  sé, e un segnale della sentinella di prima non li sveglia. Esce con `sentinella: <motivo>`
  al segnale della sentinella, togliendo lo stato e scrivendo il battito, e con `ripresa:` quando
  l'operatore toglie la pausa;
- **la sentinella** sveglia il supervisore solo per un messaggio nella sua casella o per un suo
  allarme, il servizio di devloop di nuovo attivo durante la pausa (`allarme:`). Non per gli
  eventi del flusso, il servizio fermo, il lavoro trattenuto né il controllo giornaliero;
- **il watchdog dei ruoli** vede in **pausa** un ruolo che aspetta con il suo stato e il suo lock:
  il lavoro in attesa non è un'anomalia, le altre anomalie del riposo restano (la sentinella non
  attiva, il lock non tenuto, un messaggio vecchio nella casella), e il ruolo svegliato che non
  riprende è fermo (#746). Del progetto scrive nel journal, una volta per pausa, un'informazione, «in pausa per
  ordine dell'operatore dal …», con il lavoro in attesa: le issue e le PR della coda dell'ultimo
  tick, che `devloop run` scrive nel file `queue` del flusso degli eventi;
- **`check-host.sh`** dice la pausa, e il servizio fermo non è un avviso.

Su un host già attivo: [host/migrate.md](host/migrate.md#la-pausa-delloperatore-685).

**I ruoli spenti per ordine dell'operatore** (#748). In pausa la sessione del supervisore resta
aperta. Per un progetto senza lavoro che non deve tenere per giorni la sessione dell'agent,
l'operatore lo mette in pausa con i ruoli spenti, come root: `devloop --project <progetto> pause
--roles-off`, anche con una pausa già aperta, che resta; `pause` senza opzioni non cambia. Il
comando scrive la pausa e ferma il servizio come `pause`, poi aspetta al più 300 secondi che la
sessione aperta del supervisore (`devloop-supervisor-<progetto>`, dell'utente `SUPERVISOR_USER`)
aspetti in pausa (lo stato `pausa` della sua sveglia e il suo lock), ricontrollandola fino alla
conferma (un supervisore svegliato dalla sentinella si aspetta di nuovo), e la chiude con `tmux
kill-session`, ricontrollando la conferma subito prima; una sessione assente è già chiusa. Il
solo supervisore (#992, #993): il coordinatore è ritirato (ADR 0013, passo 5), e una sua sessione
rimasta sull'host non è del comando. Prima della prima chiusura scrive in
`COORDINATION_DIR/rest/roles-off` il registro della chiusura ("<inizio> ruoli-in-chiusura <ruoli>",
644 di root), che nessuno prende per i ruoli spenti; a chiusura completata lo stato ("<inizio>
ruoli-spenti <ruoli chiusi>"), che vale solo con la pausa e solo il file di root, come la pausa.
Senza la conferma di un ruolo, o con una sessione che non si chiude, la pausa resta, nessuna
chiusura forzata, e il comando esce con un errore che dice perché; il registro resta, e un nuovo
`pause --roles-off` o `resume` vi ritrovano le sessioni già chiuse. Si rifiuta durante la
manutenzione dell'host. Con i ruoli spenti:

- **il watchdog dei ruoli** vede ogni ruolo **spento**: sessioni chiuse, lock non tenuti, battiti
  vecchi, segnali della sentinella e messaggi nelle caselle non sono anomalie né avvisi; del
  progetto scrive nel journal, una volta per stato, «ruoli spenti per ordine dell'operatore dal …»;
- **la sentinella** non scrive segnali di risveglio: i messaggi restano nelle caselle, e i ruoli li
  leggono alla ripresa;
- **`check-host.sh`** dice lo stato, e la sessione chiusa non è un avviso né un errore.

`devloop --project <progetto> resume` chiude entrambe le modalità: con i ruoli spenti riavvia
prima, come root, la sessione del supervisore che `pause --roles-off` ha chiuso (uno stato scritto
prima di #992 che nomina anche il coordinatore vale ancora, e il coordinatore non riparte), con
`ops/host/start-role.sh` del
checkout dell'operatore (`ROLES_CHECKOUT` di `params.env`, di root o dell'operatore che esegue il
comando con sudo, non scrivibile dal gruppo né da altri) e i parametri della copia di root
`WATCHDOG_OPS_DIR/params.env`; `start-role.sh` aspetta il primo battito (#745), e i ruoli ripartono
in pausa, senza che nessuno segnali il loro avvio. Poi toglie lo stato e la pausa e avvia il
servizio, e i ruoli si svegliano con `ripresa:`. Se un ruolo non riparte (o `ROLES_CHECKOUT` manca),
`resume` finisce comunque la ripresa, lo dice con il comando per riprovare ed esce con 2. Come la
pausa, lo stato lo apre e lo chiude solo l'operatore: nessun ruolo ha una regola di sudo per il
comando `devloop`, e un file `roles-off` di un ruolo non conta e non riavvia nulla. Su un host già
attivo: [host/migrate.md](host/migrate.md#i-ruoli-spenti-per-ordine-delloperatore-748).

**Le sessioni dei ruoli all'avvio dell'host** (#926). Un riavvio dell'host chiude la sessione tmux
del supervisore; il servizio, la sentinella, il watchdog e i timer ripartono da soli. La riapre l'unità di
root `devloop-role-boot@<progetto>.service` (`_default` senza `PROJECT`), che
`setup-supervisor.sh` installa con il watchdog
(`ops/host/devloop-role-boot@.service`, una volta per host, e la drop-in del progetto
`ops/host/role-boot-project.conf`) e **abilita senza avviarla**: parte all'avvio dell'host, dopo
il servizio del progetto, ed esegue `devloop --project <progetto> role boot`. Il comando, come
`resume`:

- non fa nulla se il servizio del progetto non è abilitato, durante la manutenzione o la pausa
  (anche con i ruoli spenti), e per il supervisore fermato con `role stop`: in quei casi la
  sessione resta chiusa, come prima, e il comando dice nel journal come riaprirla;
- riapre, con `ops/host/start-role.sh` del checkout dell'operatore (`ROLES_CHECKOUT`) e i
  parametri della copia di root `WATCHDOG_OPS_DIR/params.env`, la sessione del supervisore acceso
  (`[roles.supervisor]` come tabella) se non è aperta, aspettando il primo battito
  (`--startup-timeout`, 300 secondi). Il solo supervisore (#992, #993): il coordinatore è ritirato
  (ADR 0013, passo 5), e le sue tabelle rimaste nell'overlay non si guardano. Gli avvii sono
  **uno per volta sull'intero host**: un progetto aspetta che l'altro abbia finito (il lock
  `/run/devloop-role-boot.lock`);
- accetta il checkout se è di root o dell'operatore che ha eseguito lo script di setup con sudo
  (il suo uid, `--operator-uid` della drop-in, al posto di `SUDO_UID`), e non scrivibile dal
  gruppo né da altri;
- se un ruolo non scrive il primo battito (la CLI ferma su una domanda, come la fiducia in una
  cartella nuova, o un login scaduto), **non riprova**: dice cosa fare (entrare nella sessione
  rimasta aperta, o chiuderla e `devloop --project <progetto> role start <ruolo>`) ed esce con 2,
  l'unità resta `failed` (`journalctl -u devloop-role-boot@<progetto>`), e il watchdog dei ruoli
  segnala il ruolo fermo come sempre. La domanda di fiducia di Claude Code nella directory di
  lavoro del ruolo non ferma il riavvio: la registra, una volta al setup, `setup-supervisor.sh`
  (#925), come quella nella copia dei runbook che il supervisore con Claude Code riceve con
  `--add-dir` (#1013).

`check-host.sh` verifica l'unità, la drop-in e che l'istanza sia abilitata. Su un host già attivo:
[host/migrate.md](host/migrate.md#le-sessioni-dei-ruoli-allavvio-dellhost-926).

**Il riavvio periodico delle sessioni dei ruoli** (#950), **spento per default**. Una sessione
lunga compatta il suo contesto molte volte (#949); l'operatore può farla riavviare una volta al
giorno, scrivendo in `params.env` `ROLE_RESTART_HOUR`, un'ora UTC da 0 a 23, e rieseguendo
`setup-supervisor.sh`, che installa le unità template
`ops/host/devloop-role-restart@.service` e `.timer`, una volta per host, le drop-in del progetto
per il servizio (`ops/host/role-restart-project.conf`, il comando) e per il timer
(`ops/host/role-restart-timer-project.conf`, l'ora), e abilita e avvia il timer
`devloop-role-restart@<progetto>.timer`; con `ROLE_RESTART_HOUR` di nuovo vuoto lo spegne
(`systemctl disable --now`). Il timer esegue, a quell'ora, `devloop --project <progetto> role
restart`, che:

- prende il lock dell'host di `role boot` (gli avvii restano uno per volta), poi il lock del
  riavvio del progetto (`/run/devloop-role-restart-<progetto>.lock`), che tiene fino alla
  riapertura della sessione: `pause`, `maintenance start` e `role stop` lo prendono prima di
  scrivere il loro blocco, e se un riavvio è in corso aspettano che finisca (al più 900 secondi,
  poi si rifiutano senza modifiche). Non riavvia nulla durante la manutenzione o la pausa (anche
  con i ruoli spenti), né il supervisore spento nell'overlay (senza `[roles.supervisor]` come
  tabella) o fermato con `role stop`, né una sessione chiusa: riavvia solo la sessione esistente
  del supervisore. Il solo supervisore (#992, #993): il coordinatore è ritirato (ADR 0013, passo
  5), e una sua sessione rimasta sull'host non si tocca;
- riavvia una sessione solo **a riposo**, il punto sicuro provato da uno stato verificabile: lo
  stato `riposo` in `rest/<ruolo>` con il lock della sua sveglia tenuto. Lo ricontrolla dopo aver
  fermato (`SIGSTOP`) i processi attribuibili alla sessione, fra cui la sveglia: fermi fino alla
  chiusura, non escono dal riposo fra il controllo e la chiusura. Un ruolo occupato, o con uno
  stato incerto (un altro stato, il lock non tenuto, `[roles.<ruolo>]` senza la CLI leggibile, un
  processo della sua CLI fuori dalla sessione senza la sessione da cui viene), o che si è svegliato
  prima di essere fermato, **si rinvia al tentativo del giorno dopo**, senza chiudere la sessione
  (i processi fermati ripartono);
- chiude la sessione e termina i soli processi attribuibili (quelli della sessione e quelli della
  sua CLI venuti da lei, come `role switch`), poi la riapre con `ops/host/start-role.sh` di
  `ROLES_CHECKOUT` e i parametri della copia di root, come `role boot`, aspettando il primo battito;
  senza un checkout utilizzabile non chiude nulla;
- se il ruolo non scrive il primo battito, **non riprova**: dice cosa fare ed esce con 2, l'unità
  resta `failed` (`journalctl -u devloop-role-restart@<progetto>`) e il watchdog dei ruoli segnala
  il ruolo fermo. La sessione nuova riparte da "At startup" del suo runbook: le caselle e lo stato
  su GitHub.

`check-host.sh` verifica che, spento, il timer non sia abilitato e, acceso, le unità, le due
drop-in e il timer abilitato e attivo. L'installazione e l'accensione:
[host/migrate.md](host/migrate.md#il-riavvio-periodico-delle-sessioni-dei-ruoli-950). Le unità e
le drop-in della riapertura all'avvio e del riavvio periodico senza il coordinatore, su un host
già attivo: [host/migrate.md](host/migrate.md#la-riapertura-e-il-riavvio-del-solo-supervisore-993).

**La manutenzione dell'host** (#705). Durante un passo sull'host (le sezioni di
[host/migrate.md](host/migrate.md)) i ruoli vedrebbero il servizio fermo o fallito senza sapere che
è voluto, e un avvio o un pin a metà dei passi romperebbe la procedura. La manutenzione è uno
stato, come la pausa, che accompagna una procedura dell'host: ha una scadenza e si chiude alla
fine. La apre e la chiude chi fa il passo, come root, con il comando `devloop` dell'host (passo 4):
l'agent dell'host, dentro una sezione di [host/migrate.md](host/migrate.md) che l'operatore gli
chiede, e l'operatore (#706, scelta M4; la regola in [host/migrate.md, "Ogni cambio con un passo
sull'host"](host/migrate.md#ogni-cambio-con-un-passo-sullhost); i compiti dei ruoli nei loro
runbook e nell'[ADR 0002, precisazione del
2026-11-27](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-27-la-manutenzione-dellhost-706)).

- **`devloop --project <progetto> maintenance start "<sezioni>"`** si rifiuta se c'è già una
  manutenzione o una pausa, e se l'overlay del progetto non ha `rest_dir` in `[run]`, o non lo ha
  uguale a `COORDINATION_DIR/rest` (#729): senza, `devloop run` e `devloop pin` non leggono la
  manutenzione, e un servizio avviato durante il passo (a mano, al riavvio della macchina, da un
  timer) farebbe tick e pin come se non ci fosse; il messaggio nomina la chiave, e
  `check-host.sh` segnala come errore un overlay senza. Altrimenti crea in modo esclusivo `COORDINATION_DIR/rest/maintenance` ("<inizio>
  manutenzione <scadenza> <sezioni>", 644 di root, con `-` al posto della scadenza finché il
  servizio non è fermo), poi ferma il servizio e scrive la scadenza, `MAINTENANCE_TIMEOUT` secondi
  (default **7200**, due ore) da quando il servizio è davvero fermo. Un pin già in corso (che tiene
  il lock dei pin, `pin.lock` dello state_dir) ha passato il controllo prima della manutenzione:
  `start` aspetta che finisca, al più 600 secondi, e `devloop pin` ricontrolla la manutenzione
  sotto quel lock, dopo il fetch e dopo lo smoke test, e si rifiuta prima di spostare la copia
  fissata; per questo il file del progetto ha anche lo state_dir (`STATE_PATH`). Se il pin non
  finisce entro quel tempo, `start` non riesce (codice 2): la manutenzione resta e il servizio
  resta fermo, ma il passo non comincia, perché quel pin può aver passato anche l'ultimo controllo;
  finito il pin, si chiude la manutenzione con `maintenance end` e si ripete `start`. Altrimenti dice quali
  ruoli aspettano già in manutenzione (lo stato e il lock tenuti dalla loro sveglia) e quali no,
  aspetta le loro conferme per al più `MAINTENANCE_ACK_TIMEOUT` secondi (default **300**), poi
  prosegue comunque e scrive nell'output e nel log di sistema (`logger -t devloop-maintenance`) chi
  non ha confermato: l'ok è una conferma, non una condizione di sicurezza.
- **L'avviso della scadenza** all'operatore, con `devloop notify`, non dipende da `start`: il timer
  `devloop-maintenance@<progetto>.timer` (`ops/host/devloop-maintenance@.timer`, con l'unità
  `devloop-maintenance@.service`), che `setup-devloop.sh` installa e abilita, esegue come root
  ogni 5 minuti, e due minuti dopo l'avvio della macchina, `devloop --project <progetto>
  maintenance expired`: senza una manutenzione scaduta non fa nulla; con una manutenzione scaduta
  e non chiusa manda l'avviso, con la chiave di quella manutenzione, al più una volta per
  intervallo di `[notify]`: un invio fallito si ritenta all'intervallo dopo, e l'avviso si ripete
  finché la manutenzione resta aperta. Sopravvive a un riavvio della macchina.
- **`devloop --project <progetto> maintenance end`** toglie la manutenzione e riavvia il servizio, salvo una pausa dell'operatore aperta nel frattempo, che vince: il
  servizio resta fermo fino al `resume`. Il `resume` di una pausa durante la manutenzione non
  riavvia il servizio: lo fa `maintenance end`. L'unità è `Type=simple`, e `systemctl start`
  riesce anche se il loop esce subito dopo: `maintenance end` aspetta 5 secondi e controlla
  `systemctl is-active` (#739). Con il servizio non attivo esce con 2, con la manutenzione già
  tolta, e rimanda a `run.log` dello `state_dir` e al journal dell'unità; scrive «avviato» solo
  con il servizio attivo.
- **Le difese** non dipendono dai ruoli: mentre `rest/maintenance` di root c'è, anche dopo la
  scadenza (scelta M5 (a): un tick o un pin su un passo a metà fanno più danni di un progetto
  fermo), `devloop run` (con `rest_dir` nell'overlay) non fa tick, anche se qualcuno avvia il
  servizio, e `devloop pin` si rifiuta, con un messaggio che nomina la manutenzione. Passa solo il
  pin del comando `devloop` dell'host, come root, il pin del passo: il comando dà a devloop
  l'inizio della manutenzione (`DEVLOOP_MAINTENANCE_PIN`), che i sudoers dei ruoli, che azzerano
  l'ambiente, non possono dare. Come per la pausa conta solo il file di root, e lo sticky bit di
  `rest/` e di `COORDINATION_DIR` impedisce a un ruolo di toglierlo.
- **I ruoli** ricevono ogni cambio una volta (scelta M1), senza messaggi nella casella: la loro
  sveglia (`role-wait.sh`, normale, a riposo o in pausa) esce con `manutenzione: iniziata …`
  (l'inizio, le sezioni, la scadenza), `manutenzione: in corso …` se la manutenzione c'era già al
  suo avvio (anche un ruolo appena ripartito lo sa prima di qualunque azione),
  `manutenzione: scadenza fissata …` quando `start` scrive la scadenza dopo lo stop del servizio,
  se il ruolo ha avuto l'inizio mentre il servizio si fermava («scadenza non ancora fissata»),
  `manutenzione: scaduta …` alla scadenza e `manutenzione: finita …` alla fine. Rilanciata durante
  la manutenzione, aspetta in manutenzione: lo stato `rest/<ruolo>` "<inizio> manutenzione" e il
  lock, senza battiti; sveglia solo per un messaggio nella casella, non per il servizio fermo o
  gli eventi del flusso.
- **La sentinella** sveglia un ruolo solo per un messaggio nella sua casella.
- **Il watchdog dei ruoli** vede **in manutenzione** un ruolo che aspetta con il suo stato e il suo
  lock: il lavoro in attesa, la sentinella non attiva e i suoi segnali non sono anomalie; il lock
  non tenuto e un messaggio vecchio nella casella sì. Del progetto scrive nel journal, una volta
  per manutenzione, un'informazione, «in manutenzione dal …, sezioni …, scadenza …», e alla
  scadenza, se nessuno l'ha chiusa, una volta, la riga `allarme all'operatore:` (l'avviso con
  `devloop notify` lo manda il timer `devloop-maintenance@<progetto>.timer`).
- **`check-host.sh`** controlla anche le due unità dell'avviso della scadenza e che il timer del
  progetto sia abilitato.
- **`check-host.sh`** dice la manutenzione, e il servizio fermo non è un avviso.

Un progetto con `SOURCE_REF` (#687) ha il comando e le sveglie del suo tag: finché il tag non
contiene #705, per quel progetto la manutenzione non c'è, e i passi sull'host si fanno come prima.
Su un host già attivo: [host/migrate.md](host/migrate.md#la-manutenzione-dellhost-705).

### Un repository privato

Il repository gestito può essere privato (#716, #718). devloop lo legge con l'app del dispatcher:
ogni fetch del loop e il primo clone (`devloop clone`) vanno all'URL HTTPS del repository con un
token di quell'app limitato a `contents: read`, solo nell'ambiente del comando, mai nella
configurazione del clone ([Clone and fetch of the managed
repository](../docs/devloop/reference.md#clone-and-fetch-of-the-managed-repository)). Gli agent
non cambiano: i loro worktree vengono dal clone del dispatcher, e restano senza credenziali di
rete.

**I permessi.** Nessuno nuovo per devloop: il manifest del dispatcher ha già `contents: read`
(passo 2). Le app si creano e si installano sul repository privato come su uno pubblico. L'app
`supervisor` deve avere `contents: read` per il clone del ruolo (sotto, e [Quando
serve `contents: read` alle app di ruolo](#2-github-app), #717): il manifest lo dichiara, e sulle
app già create si aggiunge dalle loro impostazioni.

**I parametri.** Un repository privato vuole la sorgente a parte (`SOURCE_REPO` e `SOURCE_REF`:
devloop viene dal clone della sorgente, pubblica) e uno `STATE_DIR` assoluto, fuori dal clone, che
nasce dopo lo `state_dir`. Senza, `setup-devloop.sh` si ferma e dice quale manca. I parametri della
[guida rapida](../docs/devloop/quickstart.md) li hanno già.

**L'ordine dei passi.** `setup-devloop.sh` chiede a GitHub, con un `git ls-remote` anonimo (senza
configurazione di git, helper delle credenziali né richieste sul terminale), se dà il repository
senza credenziali. Se lo dà, lo clona come sempre. Altrimenti il clone lo fa `devloop clone` con il
token del dispatcher, che vuole l'overlay e la chiave, assenti alla prima esecuzione:

1. la prima esecuzione di `setup-devloop.sh` (o di `setup-project.sh`) fa il resto, il clone della
   sorgente compreso, e lascia il clone del repository fra i passi a mano;
2. le app (passo 2), poi nell'overlay `repo` e `[apps.dispatcher]`, e la chiave del dispatcher
   nella `key_dir` di `devloop` (passo 4), come per un repository pubblico;
3. la seconda esecuzione di `setup-devloop.sh` (o di `setup-project.sh`, passo 5 della guida
   rapida) clona il repository come `devloop`, con `devloop clone` del clone della sorgente, che
   deve averlo (#716), e il solo overlay. Il clone ha `origin` all'URL HTTPS del repository e
   nessun token nella sua configurazione;
4. il primo pin, `check-host.sh` e l'avvio, come per un repository pubblico. `check-host.sh` dice
   che il repository è privato e verifica, come `devloop`, il fetch del clone con il token del
   dispatcher: `devloop fetch`, come il loop, o con `--read-only` `devloop fetch --check`, un
   `git ls-remote` che non scrive nulla. Senza `[apps.dispatcher]`, senza clone o senza copia
   fissata è un errore.

Con `--dry-run` nessuno dei due script chiede nulla a GitHub: `setup-devloop.sh` stampa il clone
di sempre e, sotto, come si clona un repository privato. Un repository pubblico che GitHub non
raggiunge (la rete assente) sembra privato: i messaggi lo dicono.

**I clone dei ruoli** (`SUPERVISOR_CLONE`, #717). `setup-supervisor.sh` fa la stessa domanda
anonima: un repository che si legge senza credenziali si clona come sempre; uno privato si
clona, e se il clone c'è già si aggiorna, come l'utente del ruolo con un token della sua app
limitato a `contents=read` (`scripts/supervisor-token.py --perm contents=read`, che esegue
`scripts/role-git.py`): il token passa solo nell'ambiente di `git`, mai nella configurazione del
clone. Servono:

- l'app del ruolo con `contents: read`, installata sul repository, e la sua tabella nell'overlay
  (`[apps.supervisor]`);
- la chiave dell'app nella `key_dir` del ruolo;
- `scripts/role-git.py` nel clone della sorgente del ruolo, quindi un `SOURCE_REF` che contiene
  #717 (lo script dei token viene da lì: un repository privato vuole già la sorgente a parte).

Finché ne manca uno, lo script lo dice fra le cose da fare (`setup-project.sh` le raccoglie e non
si ferma), e si riesegue quando è pronto; un clone o un aggiornamento con l'app che non riesce è un
avviso. `check-host.sh` verifica, come l'utente di ogni ruolo, che il suo clone si aggiorni.

**I limiti.**

- **I registri privati delle dipendenze** di `[prepare]` restano fuori: la preparazione dei
  worktree gira come l'utente degli agent, senza credenziali di rete.
- **La sorgente di devloop** resta pubblica: i suoi clone (`SOURCE_CLONE` e quelli dei ruoli) non
  cambiano.

## Un parametro cambiato (#740)

Su un host che segue `main` i setup girano a revisioni diverse, e rieseguire `setup-project.sh` per
un parametro cambiato installerebbe tutto dal checkout da cui gira: sudoers, copie di root di
`ops/` e comando condiviso dell'host potrebbero tornare indietro o andare avanti.
`ops/host/apply-params.sh` rigenera invece **solo i file che contengono i parametri**, ciascuno dal
modello della revisione da cui è stato installato, quella del [registro
dell'installazione](#regole-degli-script):

- il file del progetto del comando `devloop` (`DEVLOOP_PROJECTS_DIR/params-<progetto>.env`);
- l'unità del servizio (`devloop.service`) o, con `PROJECT`, la sua drop-in;
- i sudoers del progetto (`SUDOERS_FILE`, `AGENT_SUDOERS_FILE`), validati con `visudo -c` prima
  di scriverli;
- le copie di root dei parametri (`params.env` in `SUPERVISOR_OPS_DIR` e `WATCHDOG_OPS_DIR`), che
  diventano il file dei parametri nuovi.

Un file che non è installato si salta; quelli del coordinatore ritirato (ADR 0013, passo 5, #966)
non si aggiornano più. Come root, dal checkout dell'operatore, con il file dei parametri nuovi e quello con cui
i file sono installati, prima con `--dry-run`. I parametri di prima vanno in una **copia a parte**,
fatta prima di cambiare il parametro (per esempio `cp WATCHDOG_OPS_DIR/params.env <parametri di
prima>`), che resta per il rollback: lo script rifiuta come `--previous` una delle copie di root
`params.env`, che sostituisce con i parametri nuovi.

```bash
sudo bash ops/host/apply-params.sh --params ops/params.env --previous <parametri di prima> --dry-run
sudo bash ops/host/apply-params.sh --params ops/params.env --previous <parametri di prima>
```

Lo script fa tutte le verifiche prima di scrivere, e alla prima che non passa si ferma senza
cambiare nulla:

- **solo il contenuto dei file.** I parametri cambiati devono essere fra `DEVLOOP_PATH`,
  `AGENT_PATH`, `MAINTENANCE_TIMEOUT`, `MAINTENANCE_ACK_TIMEOUT`, `ROLES_CHECKOUT`,
  `ROLE_WAIT_PERIOD`, `REST_DAILY_CHECK`, `REST_WAKE_TIMEOUT`, `REST_MAILBOX_AGE` e
  `MAILBOX_DONE_DAYS` (confrontati dopo i default); un parametro del coordinatore ritirato
  (`COORDINATOR_*` ed `EVENTS_STALE_AFTER`, #994) cambiato o tolto non conta, perché nessuno
  script lo legge più. Un
  parametro che cambia una destinazione, un utente o un percorso dell'installazione (per esempio
  `SYSTEMD_DIR`, `DEVLOOP_PROJECTS_DIR`, `STATE_DIR`, `REPO` o gli utenti) vuole uno spostamento,
  una rimozione o un'altra migrazione, che lo script non fa: lo rifiuta, e il cambio si fa con il
  setup o con la sezione di [host/migrate.md](host/migrate.md) che lo descrive;
- **la revisione registrata.** Ogni file da rigenerare ha nel registro una revisione nota, il suo
  contenuto è ancora quello registrato (sha256: nessuna modifica a mano dopo l'installazione), e
  il modello di quella revisione, con i parametri di prima, lo riproduce byte per byte. Il modello
  si legge dal checkout (`git cat-file`), che deve avere quel commit (`git fetch`);
- **le copie dei parametri** sono uguali al file dei parametri di prima.

I file nuovi entrano nel registro con la stessa revisione. Lo script non riavvia nulla: con
l'unità o la drop-in cambiata esegue `systemctl daemon-reload` e dice di riavviare il servizio, e
con la copia dei parametri del watchdog cambiata di riavviare la sentinella; i sudoers valgono
subito, le sveglie dei ruoli e il watchdog leggono le copie dei parametri alla loro prossima
esecuzione. Sull'host in servizio il passo si fa dentro la manutenzione dell'host, con la procedura
di [host/migrate.md](host/migrate.md#applicare-un-parametro-cambiato-740).

**I file installati prima del registro** non hanno una revisione: lo script li rifiuta. Non la
deduce da `HEAD`, da `SOURCE_REF` o dal pin, perché i setup possono essere girati a revisioni
diverse. L'operatore la dà, file per file, con i parametri con cui il file è stato installato, e
lo script la registra **senza reinstallare il file**, solo se il modello di quella revisione, con
quei parametri, riproduce il file byte per byte; altrimenti si ferma e non registra nulla:

```bash
sudo bash ops/host/apply-params.sh --params <parametri del file> --adopt <file> --revision <commit> --dry-run
sudo bash ops/host/apply-params.sh --params <parametri del file> --adopt <file> --revision <commit>
```

Le copie dei parametri non vanno adottate: non vengono da una revisione. Rieseguire un setup
registra i file che installa, alla revisione del suo checkout.

## Migrazione su un'altra macchina

Vedi [host/migrate.md](host/migrate.md#spostare-linstallazione-su-un-altro-host-543), la
procedura per l'agent dell'host: utenti, chiavi, `state_dir`, file di progetto e overlay con le
loro ACL, casella fra i ruoli, ruoli, servizi, login delle CLI e verifica finale, cosa copiare e
cosa ricreare, in che ordine, senza mai due dispatcher attivi sullo stesso repository.

Un host già attivo prima del #438 fa una volta il passo di
[host/migrate.md](host/migrate.md#file-delle-cli-di-root-sullutente-degli-agent-438): file e
binari delle CLI di `devloop-agent` di root, prima del pin della copia che lo controlla.

### Migrazione di R3 su un host attivo

Il passaggio di un host in servizio alla copia di R3 (ADR 0006) è in [host/migrate.md](host/migrate.md#migrazione-di-r3-su-un-host-attivo):
file di progetto e chiavi dell'overlay **prima** che devloop prenda la copia nuova (prima del
merge della PR, o a loop fermo), `check-equivalence.py` eseguito **come root** dal checkout
dell'operatore, il significato dei codici di uscita (0 equivalente, 1 differenze, 2 un lato non si
carica) e come ripartire se il loop si è fermato.

### Identità nell'overlay (R6)

Con l'ADR 0006, R6, `repo`, `trusted_users` e `[apps]` lasciano `devloop/config.toml` per
l'overlay. L'overlay li riceve **prima** che devloop prenda la copia di R6: la copia di prima li
accetta con gli stessi valori, quella di R6 senza di essi non parte. `scripts/agent-token.py`
diventa un involucro di `devloop token` della copia fissata, e funziona dal pin della copia di
R6; il supervisore passa a `scripts/supervisor-token.py` lo `state_dir` di devloop con
`--state-dir`. I passi sono in [host/migrate.md](host/migrate.md#identità-di-ssdlc-nelloverlay).

Ogni PR che richiede un passo sull'host dice, nella descrizione e nella guida, **che cosa fare
prima del merge** ([host/migrate.md](host/migrate.md#ogni-cambio-con-un-passo-sullhost)).

## Un altro progetto

Per default devloop lavora sul repository che lo contiene: `pin` estrae devloop dallo stesso
repository di cui crea i worktree. Ci sono due strade. La prima, passo per passo con un esempio
di file di progetto e di overlay, è nella [guida rapida per un nuovo
progetto](../docs/devloop/quickstart.md) (ADR 0006, R9).

**Sorgente dell'installazione a parte** (ADR 0006, R1). Il repository gestito non contiene
devloop: `pin` prende il codice da un clone di devloop, a un suo tag
([docs/devloop/guide.md](../docs/devloop/guide.md#installation-source)). In `params.env`:
`REPO` del progetto, `SOURCE_REPO=brushtyler/devloop`, `SOURCE_REF` con il tag da fissare, e di
solito uno `STATE_DIR` assoluto. `setup-devloop.sh` clona la sorgente in `SOURCE_CLONE`
(`/home/devloop/devloop-source`) e installa l'avviatore dal tag `SOURCE_REF` in `LAUNCHER_DIR`
(`/usr/local/lib/devloop/devloop-pinned`, di root; con `PROJECT`
`/usr/local/lib/devloop/<progetto>/devloop-pinned`), fuori dalla copia fissata e dal clone gestito;
unità e sudoers lo chiamano con `--state-dir`. L'overlay nello `state_dir` ha `source`,
`state_dir` e le chiavi del progetto (`repo`, `trusted_users`, `base_branch`, `[apps]` con la
`key_dir` del progetto, …; ADR 0006, R6): lo script ricorda `source`, `state_dir` e `repo` finché
mancano. `[apps]` è l'insieme di app del progetto: per default quello del repository, creato
con il suo `APP_PREFIX` e installato solo lì, oppure un insieme condiviso ([Insieme di app per
repository o condiviso](#insieme-di-app-per-repository-o-condiviso)); le sessioni scrivono con `scripts/agent-token.py --state-dir <state_dir>`
del clone della sorgente, cioè con `devloop token` della copia fissata. I fatti del progetto (`test_cmd`, `[docs.map]`, …) stanno nel file di
progetto `project.toml` dello stesso `state_dir` (ADR 0006, R3). Il primo pin si fa dal clone
della sorgente, con il file di progetto e l'overlay prima del comando:

```bash
sudo -u devloop -H sh -c 'cd ~/widget && PYTHONPATH=~/devloop-source python3 -P -m devloop \
    --project-config /var/lib/devloop/widget/project.toml \
    --local-config /var/lib/devloop/widget/config.local.toml pin v1.2.0'
```

Il pin dopo un merge resta spento: un nuovo tag si fissa a mano, con il comando dell'host
(`devloop --project widget pin <tag>`, passo 4), che chiama l'avviatore con lo `--state-dir` del
progetto. I dati del progetto nei prompt (le istruzioni da leggere, il comando
di un solo modulo di test, le regole sugli ADR) stanno nella tabella `[prompts]` del file di
progetto (ADR 0006, R4, [docs/devloop/reference.md](../docs/devloop/reference.md#project-data-in-the-prompts)):
senza, i prompt tolgono le frasi che li citano. I test locali e la lettura della CI seguono
`[tests]` del file di progetto (R5): vale quanto sotto per `local_tests` e `ci_rerun_unrelated`.

**Un progetto con dipendenze da installare** (#696), per esempio un progetto npm con
`node_modules/` ignorato da git: ogni worktree nasce senza, e gli agent non hanno rete nei loro
turni. La tabella `[prepare]` del file di progetto ne dà il comando, che il dispatcher esegue
prima del primo turno di ogni worktree e di nuovo quando cambia un file di `inputs`
([docs/devloop/reference.md](../docs/devloop/reference.md#preparing-the-worktree), esempio nella
[guida rapida](../docs/devloop/quickstart.md#a-project-that-is-not-python)). Non serve alcun
passo sull'host:

- **utente e rete**: il comando gira come i test locali, cioè come l'utente degli agent
  (`AGENT_USER`), senza chiavi né token nell'ambiente, e con la stessa rete della verifica
  locale di oggi, che devloop non limita; una rete ristretta ai registri si configura sull'host,
  fuori da devloop. Un'installazione può eseguire gli script dei pacchetti e del repository,
  che un agent può aver scritto: dove il progetto lo permette, il comando usa le opzioni che non
  li eseguono (per npm `npm ci --ignore-scripts`);
- **cache**: una directory per progetto nella home dell'utente che esegue il comando,
  `~/.cache/devloop-prepare/<owner>_<repo>-<digest>` (il digest di `repo`, che distingue i
  progetti) di `AGENT_USER` (dell'utente di devloop senza utente
  degli agent), fuori dai worktree e dallo `state_dir`; il dispatcher la crea come quell'utente e
  la passa al comando in `DEVLOOP_PREPARE_CACHE` (per npm `--cache "$DEVLOOP_PREPARE_CACHE"`).
  È scrivibile anche nei turni degli agent, come la loro home: il gestore di pacchetti verifica
  ciò che ne prende con gli hash del file di lock (`npm ci`). Si può svuotare senza effetti oltre
  la lentezza, meglio a loop fermo: il passo successivo scarica di nuovo;
- **fallimento**: un comando che fallisce o supera `test_timeout_seconds` è un'escalation
  critica all'operatore, `prepare_failed`, con la fine del suo output, ripulita come quella dei
  test.

**Gli script di un progetto con `SOURCE_REF` dal checkout del suo tag** (#687). Per un progetto
con la sorgente a parte, ogni script di `ops/host/` (`setup-*.sh`, `check-host.sh`,
`start-role.sh`) e ogni sezione di [host/migrate.md](host/migrate.md) si eseguono da un checkout
dell'operatore al tag `SOURCE_REF` del progetto, mai da uno su `main`: gli script installano le
copie di root di `ops/` dei ruoli (`SUPERVISOR_OPS_DIR`, con `host/role-wait.sh` e `lib.sh`) dal checkout da cui girano, e da `main` il progetto avrebbe il
loop del tag con le sveglie di `main`. Una correzione di `ops/`, o una sezione di `migrate.md`
che dice "per ogni progetto dell'host", arrivata su `main` dopo il tag raggiunge il progetto
solo con il tag successivo, con la procedura di [Un progetto con la sorgente a un tag
nuovo](host/migrate.md#un-progetto-con-la-sorgente-a-un-tag-nuovo-666). `check-host.sh`
confronta le copie con quelle del checkout da cui gira, e con `SOURCE_REPO` avvisa quando quel
checkout non è al tag `SOURCE_REF` (o non ha il tag). Il repository di devloop, senza
`SOURCE_REPO`, resta su `main`.

**Il comando `devloop` dell'host e le unità della manutenzione, comuni ai progetti** (#916).
Sono uno per host: `setup-devloop.sh` non li sostituisce con una versione più vecchia di quella
installata. Ognuno ha la riga `# devloop-shared-version: N`, un intero che cresce a ogni cambio
del file; il setup confronta il numero installato con quello del suo checkout e, se l'installato
è più alto o non si legge, lascia il file, avvisa e prosegue, anche con `--dry-run`. Lo sostituisce
solo con `--replace-newer` (anche di `setup-project.sh`), che serve a togliere dall'host la
versione più recente, come in un rollback (#733). Un progetto a un tag più vecchio usa quindi il
comando più nuovo, e `check-host.sh` dal checkout del tag lo dice con un avviso. Un tag di prima di
#916 non ha questa protezione: non si esegue il setup da un tag più vecchio della copia
installata, o, se è stato eseguito, si riesegue subito dopo `setup-devloop.sh` dal checkout più
nuovo dell'host con `--replace-newer`, perché il setup del tag lascia i tre file senza la riga
della versione e senza l'opzione restano com'è
([host/migrate.md](host/migrate.md#le-versioni-dei-file-condivisi-dellhost-916)).

**devloop nel repository gestito**, come il repository di devloop stesso (il progetto devloop):

1. **Portare devloop nel repository** (con una PR, come ogni cambiamento):
   - `devloop/` (con i prompt, `devloop/prompts/`, e gli schemi, `devloop/schemas/`);
   - `core/`, che devloop importa per il budget;
   - `scripts/devloop-pinned` (il launcher), `scripts/agent-token.py` (le scritture delle
     sessioni con le app del progetto, attraverso `devloop token`) e
     `scripts/supervisor-token.py` (quelle del supervisore con la sua app);
   - i file che `review_policy.sensitive_path_lists` elenca, se il progetto ne ha (devloop non ne
     ha più da ADR 0007, R1): `pin` li estrae e rifiuta una copia in cui mancano;
   - `ops/`, per ricreare l'installazione;
   - le istruzioni per gli agent (per esempio un `AGENTS.md`): i prompt di `devloop/prompts/`
     chiedono di leggere quelle elencate in `[prompts]` del file di progetto (ADR 0006, R4),
     senza modificare i prompt.
2. **Configurare `devloop/config.toml`** ([docs/devloop/reference.md](../docs/devloop/reference.md)
   descrive ogni chiave):
   - `base_branch`, `branch_prefix`, `language`. `repo`, `trusted_users` e `[apps]` non stanno
     in `devloop/config.toml` ma nell'overlay dello `state_dir` sull'host (ADR 0006, R6);
   - `test_cmd` con la suite del progetto. `local_tests = "changed"` vuole una selezione in
     `[tests]` (oggi `selection = "python-unittest-modules"`, che presuppone i moduli
     `tests/test_*.py` di `unittest`, con le regole di nome del progetto come parametri); senza,
     vale `"full"`. `ci_rerun_unrelated` vuole anche `[tests] ci_log_format = "run-tests"` (le
     righe `FAILED MODULE` di `scripts/run-tests.py`); senza, è spento
     ([docs/devloop/reference.md](../docs/devloop/reference.md#local-tests));
   - nell'overlay, `[apps]`: `app_id` e `slug` delle app del progetto, e la `key_dir` del
     progetto. Le app sono, a scelta di chi installa, un insieme nuovo creato al passo 2 con un
     `APP_PREFIX` nuovo (il default), oppure un insieme condiviso con altri repository dello
     stesso proprietario sullo stesso host, con i limiti di [Insieme di app per repository o
     condiviso](#insieme-di-app-per-repository-o-condiviso);
   - `[roles]` e `[agents.*]`: implementer, reviewer, supervisore e modelli;
   - `protected_paths`, `review_policy.sensitive_paths` e `sensitive_path_lists`,
     `merge.operator_only_paths` e `[docs.map]`, con i percorsi del progetto;
   - i check della CI in `[review_policy.zero] checks`, se si usa il livello 0.
3. **Parametri**: un `ops/params.env` con `REPO`, `APP_PREFIX`, utenti e percorsi del progetto.
   Sulla stessa macchina di un altro progetto, con `PROJECT` ([Più progetti sullo stesso
   host](#più-progetti-sullo-stesso-host)): ogni dispatcher ha il suo utente, il suo clone, il suo
   `state_dir`, le sue chiavi e il suo servizio.
4. **GitHub**: app nuove dai manifest ([github/create-apps.html](github/create-apps.html) o
   `create-apps.sh`), installate solo sul nuovo repository, oppure le app di un insieme condiviso
   installate anche lì (sotto); un ruleset con i check della sua CI. Nessun token personale per i
   ruoli: leggono con le loro app (#643).
5. **Host**: i passi 4-9 sopra, con quei parametri (gli script dell'host con
   `setup-project.sh`).
6. **Label**: devloop lavora sulle issue con `agent:ready` e usa le label descritte nella sua
   guida; crearle sul nuovo repository se mancano.

### Insieme di app per repository o condiviso

L'insieme di GitHub App di un progetto si sceglie per progetto, da chi installa (ADR 0006, D3 e
la sua precisazione del 2026-11-23, #570):

- **insieme per repository**, il default di questa guida e della guida rapida: app nuove dai
  manifest con un `APP_PREFIX` proprio, installate solo su quel repository;
- **insieme condiviso**: lo stesso insieme di app installato su più repository, ammesso solo fra
  repository dello **stesso proprietario** serviti dallo **stesso host**. Un altro proprietario,
  o un altro host, vuole un insieme a parte.

Il repository di devloop, sorgente dell'installazione degli altri progetti, ha un insieme suo, non
condiviso con i progetti che serve; per gli altri repository di un operatore un insieme condiviso
fra loro è una scelta ragionevole. In entrambi i modi devloop conia ogni token d'installazione
limitato al solo repository del progetto. I limiti dell'insieme condiviso, da pesare prima di
sceglierlo:

- **la chiave vale per tutti i repository dell'installazione**: la stessa chiave privata sta
  nella `key_dir` di ogni progetto che usa l'insieme, e in quella del supervisore per la sua app.
  Chi la legge in un progetto, per un difetto dell'host o di
  devloop o per un accesso di root, conia token per tutti i repository dove l'app è installata:
  devloop limita i suoi token al repository del progetto, la chiave non ha limiti;
- **i permessi sono gli stessi ovunque**: un'app ha un solo insieme di permessi, e non si può
  dare a un repository meno di quanto serve a un altro con la stessa app;
- **un limite di richieste condiviso**: GitHub conta il limite orario delle richieste per
  installazione; più repository serviti dalla stessa installazione consumano lo stesso budget, e
  con molti progetti attivi il watch e i tick possono avvicinarsi al limite;
- **rotazione e revoca insieme**: una chiave compromessa si revoca per tutti i repository
  dell'insieme, e si fermano tutti i progetti finché la chiave nuova non è in ogni `key_dir`;
- **installazione allargata con un clic**: aggiungere un repository all'installazione dà subito
  all'app i suoi permessi anche lì, e un errore nella selezione dei repository vale per tutti i
  progetti dell'insieme;
- **registri meno distinti**: su GitHub le azioni di tutti i progetti portano lo stesso login
  (`<slug>[bot]`), e per capire da quale installazione di devloop viene un'azione serve guardare
  il repository;
- **mai fra host diversi**: una copia della chiave su un altro host moltiplica i posti da cui può
  uscire; resta anche "un repository, un host".

Con un insieme condiviso che esiste già:

1. nel file di parametri del progetto `APP_PREFIX` è il prefisso dell'insieme, qualunque sia il
   nome del repository: `setup-devloop.sh`, `setup-supervisor.sh` e `check-host.sh` cercano le chiavi di `<APP_PREFIX><ruolo>`;
2. nessuna app nuova per quelle che l'insieme ha già. Se al progetto ne serve una che manca (per
   esempio `merger`), nella pagina delle app ([github/create-apps.html](github/create-apps.html))
   si segnano quelle che l'insieme ha, e la pagina crea solo le altre e dà il valore di `APPS`;
   oppure `APPS` nel file di parametri elenca solo quelle, e `create-apps.sh` genera la pagina con
   i pulsanti di quelle sole;
3. ogni app si installa anche sul repository nuovo: nelle impostazioni dell'app su GitHub,
   l'installazione del proprietario → *Only select repositories* → aggiungere il repository,
   tenendo gli altri. Mai *All repositories*: `devloop apps` lo segnala con un avviso. `merger`
   solo sui repository dove il merge di devloop è acceso: con un insieme condiviso si sceglie per
   app su quali repository installarla;
4. le chiavi di devloop si copiano dalla `key_dir` di un progetto che usa già l'insieme nella
   `key_dir` del progetto nuovo, mode 600, del proprietario giusto, senza stamparle, con
   `sudo install -o <utente> -g <utente> -m 600`. Quelle del supervisore no: con `PROJECT` il suo
   utente e la sua `key_dir` sono dell'insieme (#643), e le chiavi ci sono già ([Più progetti sullo stesso host](#più-progetti-sullo-stesso-host));
5. nell'overlay, `[apps]` ha gli stessi `app_id` e `slug` degli altri progetti dell'insieme, con
   la `key_dir` del progetto. Una chiave ruotata va poi in ogni `key_dir` dell'insieme.

## Più progetti sullo stesso host

Un host può servire più progetti (ADR 0006, R8), ciascuno con **il suo utente di sistema** e il suo
utente degli agent (decisione D6), quindi con la sua home, il suo clone, il suo `state_dir`, la sua
`key_dir` con le chiavi del suo insieme di app (D3) e il suo servizio. Un progetto di terzi sta
sullo stesso host di devloop solo così, con utenti separati.

**Un repository, un host.** Ogni repository ha un solo dispatcher, su un solo host. Il lock per
repository lo garantisce sull'host: ogni dispatcher prende all'avvio, senza attendere, il lock del
suo repository in `REPO_LOCK_DIR`, e si ferma con `another dispatcher is running on <repo>` se un
altro, con un altro `state_dir` o un altro utente, lo tiene già
([docs/devloop/guide.md](../docs/devloop/guide.md#several-projects-on-one-host)). Fra host diversi
non c'è esclusione: lo stesso repository non va configurato su due host.

**Parametri.** Un file per progetto (per esempio `ops/params-widget.env`), passato a ogni script
con `--params`, con `PROJECT` (minuscole, cifre e `-` interni, al più 16 caratteri; non `agent` e
non `…-agent`, il suffisso dell'utente degli agent). Con `PROJECT` i default diventano del
progetto:

| Parametro | Default con `PROJECT=widget` |
|---|---|
| `DEVLOOP_USER`, `AGENT_USER` | `devloop-widget`, `devloop-widget-agent` |
| `DEVLOOP_HOME`, `AGENT_HOME`, `DEVLOOP_CLONE`, `DEVLOOP_KEY_DIR` | nella home dell'utente del progetto |
| `SERVICE_NAME` | `devloop@widget`, l'unica forma ammessa |
| `SUDOERS_FILE`, `AGENT_SUDOERS_FILE` | `/etc/sudoers.d/devloop-supervisor-widget`, `/etc/sudoers.d/devloop-agent-widget` |
| `APP_SET` | `APP_PREFIX` senza il `-` finale (con `APP_PREFIX=acme-devloop-`, `acme-devloop`): il nome dell'insieme di app, al più 20 caratteri, da cui vengono gli utenti dei ruoli (#643); uguale per tutti i progetti dell'insieme |
| `SUPERVISOR_USER` | `supervisor-acme-devloop` (`<ruolo>-<APP_SET>`): l'utente del ruolo, uno per insieme di app (#643, che precisa #629) |
| `SUPERVISOR_HOME` | `/home/supervisor-acme-devloop` |
| `COORDINATION_GROUP` | `devloop-roles-widget`: il gruppo della casella del progetto, con il suo supervisore (#629) |
| `SUPERVISOR_KEY_DIR` | `/home/supervisor-acme-devloop/.ghapps`: le chiavi dell'insieme, una sola copia per tutti i progetti dell'insieme |
| `SUPERVISOR_CLONE` | `/home/supervisor-acme-devloop/devloop-widget`: il clone del supervisore per il progetto |
| `SUPERVISOR_OPS_DIR` | `/usr/local/lib/devloop-supervisor-widget`: la copia di root del risveglio del supervisore (#602) |
| `WATCHDOG_USER`, `WATCHDOG_OPS_DIR` | `role-watchdog-widget`, `/usr/local/lib/devloop-role-watchdog-widget`: il watchdog dei ruoli del progetto, istanza `devloop-role-watchdog@widget`, che entra solo nella casella del progetto (#602) |
| `SENTINEL_USER` | `role-sentinel-widget`: la sentinella dei ruoli a riposo del progetto, istanza `devloop-role-sentinel@widget`, dalla copia del watchdog, che entra solo nella casella del progetto (#684) |
| `SUPERVISOR_SOURCE_CLONE` | con `SOURCE_REPO`, `/home/supervisor-acme-devloop/devloop-source-widget`: il clone della sorgente, al tag del progetto, da cui il supervisore conia i token della sua app (#571) |
| `LAUNCHER_DIR` | `/usr/local/lib/devloop/widget`: l'avviatore del tag `SOURCE_REF` del progetto, che nessun altro progetto sovrascrive (#573) |

`REPO_LOCK_DIR`, `REPO_LOCK_GROUP` e `TMPFILES_FILE` sono gli stessi per tutti i progetti
dell'host, come `DEVLOOP_COMMAND` e `DEVLOOP_PROJECTS_DIR`. Un `params.env` senza `PROJECT`
continua a installare `devloop.service` come prima.

**Comando `devloop`** (#588). Ogni `setup-devloop.sh` scrive il file del suo progetto,
`params-<progetto>.env`, in `DEVLOOP_PROJECTS_DIR` (passo 4): con più progetti il comando vuole
`--project` prima del sottocomando, e senza si ferma ed elenca i progetti installati.

```bash
devloop --project widget status
devloop --project widget pin origin/main
devloop --project=widget follow issue-12
```

Rimuovere `params-<progetto>.env` toglie il progetto dal comando, senza toccare il servizio.
Non sono i parametri dell'installazione: gli script di `ops/` vogliono `--params` con
`ops/params-<progetto>.env`, e rifiutano quel file prima di eseguirlo, con il nome di quello
giusto (#785).

**Ruoli per progetto, utenti per insieme di app** (#629, #643; ADR 0002, precisazioni del
2026-11-24 [sui ruoli per progetto](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-ruoli-per-progetto-629)
e [sugli utenti per insieme di app](../docs/adr/0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-utenti-dei-ruoli-per-insieme-di-app-643)).
Il supervisore serve un solo progetto (il coordinatore è ritirato, #966): per progetto restano la
sessione (`devloop-<ruolo>-<progetto>`), la casella con il suo gruppo, lo `state_dir`, il clone
del repository gestito, il sudoers e la copia di root. Nessun canale fra i ruoli di
progetti diversi, nemmeno sullo stesso host: un progetto usa un altro progetto come chiunque, con
un'issue sul suo repository, e ne segue i rilasci.

L'**utente** del ruolo invece è **per insieme di app**: con un insieme condiviso la chiave
dell'app supervisore vale per tutti i repository dell'insieme, e utenti distinti per progetto
dentro l'insieme proteggerebbero poco più della chiave condivisa. Sono dell'insieme l'utente, con
il nome di default `<ruolo>-<APP_SET>`, la `key_dir`, con una sola copia della chiave, e il login
della CLI (quindi una quota per insieme). Il costo del ruolo di un progetto nuovo in un insieme
esistente scende così quasi a zero: nessun utente nuovo, nessun login, nessuna chiave da copiare;
`setup-supervisor.sh` (o `setup-project.sh`) dà all'utente dell'insieme le ACL, la casella, il
sudoers e il clone del progetto nuovo.

**Il limite, dichiarato qui dove si sceglie l'insieme condiviso**: l'utente di un ruolo appartiene
ai gruppi delle caselle di tutti i progetti dell'insieme, e legge gli overlay di tutti. Che la
sessione di un progetto non legga la casella di un altro progetto dell'insieme resta una regola del
runbook, non un vincolo del sistema. Fra insiemi diversi la separazione resta del sistema, come
dal #629: gli utenti, le `key_dir` e i gruppi sono distinti. Il repository di devloop ha un
insieme suo e utenti suoi (`supervisor`, `coordinator`). Un host con utenti per progetto dello
stesso insieme li riunisce con
[host/migrate.md](host/migrate.md#utenti-dei-ruoli-per-insieme-di-app-643); uno con i ruoli
condivisi fra progetti di insiemi diversi li separa con
[host/migrate.md](host/migrate.md#utenti-dei-ruoli-per-progetto-629).

**Avviatore.** Con `SOURCE_REPO`, ogni progetto ha il suo avviatore, dal suo `SOURCE_REF`, in
`/usr/local/lib/devloop/<progetto>` (#573): prima era `/usr/local/lib/devloop` per tutti, e
l'ultimo `setup-devloop.sh` decideva l'avviatore di ogni progetto. Un progetto installato prima
tiene il percorso di prima scrivendo `LAUNCHER_DIR=/usr/local/lib/devloop` nei suoi parametri;
altrimenti, a servizio fermo, si rieseguono `setup-devloop.sh`, `setup-supervisor.sh` e
`check-host.sh` con i suoi parametri, che
installano l'avviatore nel nuovo percorso e vi portano unità e sudoers. L'host che sviluppa questo
repository non ha `SOURCE_REPO`: il suo avviatore resta quello del clone.

**Valori scritti.** Ogni parametro scritto in `params.env` vale anche con `PROJECT`, al posto del
suo default. Così l'host che sviluppa questo repository è passato all'istanza `devloop@devloop`
(#563) tenendo i suoi utenti (`DEVLOOP_USER=devloop`, `AGENT_USER=devloop-agent`,
`SUPERVISOR_USER=supervisor`, senza nuovi login delle CLI) e le sue `key_dir` (`~/.ghapps` di
`devloop` e `supervisor`), con `SUPERVISOR_CLONE=/home/supervisor/devloop`; il clone di devloop è
il default, `/home/devloop/devloop`, e la casella ha i default di `PROJECT` (l'esempio è in
[params.env.example](params.env.example)). Dal #629 tiene scritto anche il gruppo della casella,
`COORDINATION_GROUP=devloop-roles`: l'utente `supervisor` e il gruppo sono solo suoi, e gli altri
progetti dell'host hanno i loro.

**Utenti distinti.** I nomi derivati da `PROJECT` non coincidono mai con l'utente di un altro
ruolo o di un altro progetto. Ogni script lo verifica anche sull'host: legge gli utenti delle altre
installazioni di devloop dalle loro unità (`User=`) e dai loro sudoers (`devloop-*`; quelli del
coordinatore ritirato, `devloop-coordinator*`, si saltano: non danno ruoli, e si tolgono con
[host/migrate.md](host/migrate.md#il-coordinatore-tolto-adr-0013-passo-5-938)), e si ferma se uno
degli utenti del progetto (`DEVLOOP_USER`, `AGENT_USER`, `SUPERVISOR_USER`, `WATCHDOG_USER`,
`SENTINEL_USER`) vi ha già un ruolo. Il supervisore si condivide solo nello stesso ruolo e fra
progetti dello stesso insieme (#643): gli script lo verificano con lo stesso `app_id` in
`[apps.supervisor]` nell'overlay del progetto e in quello dell'altro (trovato dal log della sua
unità). Con `app_id` diversi si fermano sempre; finché uno dei due overlay non dichiara l'app del
ruolo, `setup-supervisor.sh` e `check-host.sh` si fermano, mentre un `--dry-run`,
`setup-devloop.sh` e `setup-agent-user.sh`, che non toccano gli utenti dei ruoli, avvisano
soltanto. I sudoers sono di root: senza root (`--dry-run`) la verifica legge solo le unità.
`check-host.sh` verifica anche che nel gruppo della casella non ci sia nessun utente oltre ai
ruoli del progetto. `setup-supervisor.sh` si ferma anche se `SUPERVISOR_CLONE` è già un clone di
un altro repository.

**Unità.** Con `PROJECT`, `setup-devloop.sh` installa l'unità template `devloop@.service`, comune
ai progetti, e i parametri del progetto (utente, clone, avviatore, log) nella drop-in
`devloop@<progetto>.service.d/project.conf`. Un'istanza senza drop-in non parte. Il supervisore ha
un sudoers per unità, con `systemctl start|stop|restart devloop@<progetto>` e lo stesso avviatore
dell'unità:

```bash
sudo bash ops/host/setup-project.sh --params ops/params-widget.env   # i quattro setup-*.sh
sudo bash ops/host/check-host.sh --params ops/params-widget.env
sudo systemctl start devloop@widget
sudo bash ops/host/start-role.sh --params ops/params-widget.env supervisor   # dopo il login dell'utente dell'insieme
```

**Lock per repository.** `setup-devloop.sh` aggiunge l'utente del progetto al gruppo
`devloop-repos` (vale dal prossimo avvio del servizio) e prepara la directory comune; l'overlay del
progetto ha `repo_lock_dir = "/run/devloop/repos"`. Il gruppo non dà accesso agli `state_dir`, e
gli utenti degli agent e il supervisore ne restano fuori. Un container di devloop (ADR 0006, R7)
monta la stessa directory dell'host.

**Verifica.** `check-host.sh` si esegue una volta per progetto, con i suoi parametri. Oltre alle
verifiche di sempre, controlla l'unità template e la drop-in del progetto, il lock per repository,
e che nessun'altra unità di devloop dell'host gestisca lo stesso repository.
