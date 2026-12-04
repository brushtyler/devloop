# ADR 0011: ogni turno in un'unità systemd temporanea, con un limite di memoria per turno

- **Stato:** approvato dall'operatore il 2026-12-02, accettando le raccomandazioni della [sezione 7](#7-decisioni-riservate-alloperatore), [con il comando `/devloop fix` sulla PR #783](https://github.com/brushtyler/devloop/pull/783#issuecomment-7355799762) e il merge. Il resto del documento è il registro della proposta: le alternative e l'analisi restano come scritte prima dell'approvazione. Fa eccezione `ProcSubset=`, da `pid` ad `all` nelle sezioni 1.1 e 1.6 e in D8, per [decisione dell'operatore su #810](https://github.com/brushtyler/devloop/issues/810#issuecomment-7383584250): con `pid` la sandbox di codex non parte nell'unità (modificata il 2026-12-03 da #810). Fa eccezione anche il `/tmp` del turno montato pure al suo percorso reale, nel passo 3.1: senza, la sandbox di codex non parte nell'unità; D8 non cambia (modificata il 2026-12-04 da #818).
- **Fase:** design (#747), per l'attuazione di #742.
- **Data:** 2026-12-02.
- **Base verificata:** `main` al commit b57702a.

## Contesto

- L'advisory GHSA-3xpr-v9h8-27jh riguarda la configurazione delle CLI degli agent che un turno lascia per i turni dopo. devloop la controlla **sui file**: checkout sparso senza `CLI_CONFIG`, controllo del `.git` del worktree e spostamento delle voci prima di ogni avvio e dopo ogni turno, sigillatura delle directory delle CLI nella home dell'utente degli agent ([reference](../devloop/reference.md#agent-user)).
- Quei controlli valgono **nel momento in cui girano**. La reference lo dichiara: l'isolamento dai processi che sopravvivono a un turno è fuori dal loro ambito. Il punto 2 dell'advisory, che #742 deve attuare, è proprio questo confine fra i turni.
- **Oggi un processo può sopravvivere al turno.**
  - Il turno parte con `sudo -n -E -u <utente> -- <argv>` (devloop/agentuser.py:371-373) in un gruppo di processi suo (`start_new_session`, devloop/workspace.py:118-136).
  - A un timeout, a uno stallo con `abort` o a un annullamento devloop uccide quel gruppo (devloop/agentuser.py:392-400, devloop/workspace.py:83-101).
  - Un discendente che apre una sessione sua (`setsid`) esce dal gruppo: il codice lo sa già e smette di aspettarne le pipe (devloop/workspace.py:96). Quel processo resta vivo, come l'utente degli agent, e può scrivere nel worktree o nella home **dopo** il controllo di fine turno e prima dell'avvio successivo.
  - `cron` e `at`, se l'host li ha e l'utente degli agent li può usare, avviano processi fuori da qualunque gruppo del turno, anche ore dopo.
  - I file della shell dell'utente degli agent (`~/.bashrc`, `~/.profile`, …) e gli altri file di avvio nella sua home non sono fra le voci sigillate: un turno che li scrive esegue comandi nei turni dopo, senza nessun processo superstite.
- **Il vincolo 5 dell'[ADR 0001](0001-prodotto-unico-fasi-su-tracker.md)** chiede la prova che i writer sono terminati, e dice che un timeout non è una prova. Un gruppo di processi ucciso non lo è: chi ne è uscito non riceve il segnale.
- **La memoria.** L'host è stretto di memoria (#746). Un turno, con i test che lancia, oggi non ha limiti: può prendere la memoria di tutto l'host, compresa quella del dispatcher, dei ruoli e degli altri turni con le [azioni in parallelo](../devloop/reference.md#parallel-actions).
- L'[ADR 0008](0008-pool-di-esecuzione.md#35-sicurezza-e-isolamento) propone l'isolamento per job di un pool futuro. Questo ADR è più piccolo: resta sull'host di oggi, con lo stesso utente degli agent, e chiude il confine fra i turni con il gestore di systemd. Non anticipa la scelta P4 dell'ADR 0008 e non la esclude.

Questo ADR **propone, con alternative e raccomandazioni, e non decide.** Non modifica codice né altri documenti, salvo l'indice degli ADR. L'attuazione resta in #742, dopo il merge dell'operatore.

## Metodo

- Ogni affermazione sullo stato attuale cita il codice nella forma file:riga, al commit b57702a.
- Il testo di #742 e di #728 non è stato riletto su GitHub: valgono il corpo di #747, la reference su `main` e il codice.
- Nessun dettaglio dell'host reale ([AGENTS.md](../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici)): i nomi dei parametri di `ops/params.env.example` (`$AGENT_USER`, `$STATE_DIR`, `$SERVICE_NAME`, `$AGENT_SUDOERS_FILE`, …) al posto dei valori. I parametri nuovi proposti qui hanno nomi provvisori, che l'attuazione può cambiare.
- Valgono le decisioni degli ADR in vigore, in particolare la precisazione di D4 dell'[ADR 0006](0006-devloop-su-altri-repository.md) (#426): codex senza sandbox mai. Ogni cambio all'ambiente dei turni passa una prova che la sandbox di codex si attiva ancora.

## 1. Il turno in un'unità temporanea

### 1.1 Cosa cambia

Ogni turno di un agent diventa un **servizio temporaneo del gestore di sistema** (`systemd-run`, unità *transient*), avviato come l'utente degli agent, con un nome che contiene il progetto e il turno (per esempio `devloop-turn-<progetto>-<id>.service`, nome del repository, non dell'host). Le proprietà dell'unità:

| Proprietà | Valore proposto | Perché |
|---|---|---|
| `User=`, `Group=` | `$AGENT_USER` e il suo gruppo | come oggi con sudo; fissati dall'helper (sezione 3), mai da devloop |
| `WorkingDirectory=` | il worktree del turno | come oggi |
| `InaccessiblePaths=` | le voci riservate alla configurazione delle CLI **fuori dal worktree** (sezione 1.2) | un turno non le legge né le scrive, qualunque cosa dicano i permessi |
| `BindPaths=` per `/tmp` e `/var/tmp` (D8) | due sottodirectory di una directory del turno **su disco**, sotto `$STATE_DIR`, creata dall'helper (sezione 3) e di proprietà dell'utente degli agent, montate come `/tmp` e `/var/tmp` dell'unità e rimosse dall'helper alla sua fine | ciò che un turno lascia in `/tmp` non arriva al turno dopo né agli altri turni in parallelo; il `/tmp` del turno non è memoria e non porta il turno verso `MemoryMax=` (sezione 2.1), come farebbe `PrivateTmp=yes` su un `/tmp` dell'host in tmpfs |
| `PrivatePIDs=yes` (systemd 257 o successivo) | sì | l'unità ha un namespace dei PID suo e un `/proc` suo, che mostra solo i processi dell'unità ([systemd.exec, `PrivatePIDs=`](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#PrivatePIDs=)). Tutti i turni girano come lo stesso utente degli agent: senza un `/proc` separato, un turno raggiunge il `/tmp` montato di un altro turno da `/proc/<pid>/root/tmp`, e la directory in cui lavora un suo processo (il worktree dell'altro turno, per esempio) da `/proc/<pid>/cwd`, qualunque siano i permessi delle directory che li contengono sull'host. Con `PrivatePIDs=yes` i processi degli altri turni non hanno una voce nel `/proc` dell'unità, e quei percorsi non esistono (sezione 1.6) |
| `ProtectProc=invisible`, `ProcSubset=all` | sì | protezione complementare del `/proc` dell'unità: nasconde i processi degli altri utenti. Da sola non basta: i processi dello stesso utente restano visibili, ed è per questo che serve `PrivatePIDs=yes`. `ProcSubset=all`, non `pid`: bwrap, la sandbox di codex, legge `/proc/sys` per creare il suo namespace utente, e con `pid` la sandbox non parte; le voci di sistema di `/proc` restano leggibili, i processi degli altri turni restano fuori per `PrivatePIDs=yes` (modificata il 2026-12-03 da #810) |
| `NoNewPrivileges=yes` | sì | `crontab`, `at`, `sudo` e ogni binario setuid o setgid non danno privilegi nel turno (sezione 1.4) |
| `KillMode=control-group`, `SendSIGKILL=yes`, `TimeoutStopSec=` breve | il default di systemd, scritto in modo esplicito | alla fine del turno ogni processo del cgroup riceve il segnale, anche chi ha aperto una sessione sua |
| `MemoryHigh=`, `MemoryMax=`, `MemorySwapMax=` | sezione 2 | limite di memoria per turno |
| `OOMPolicy=` | sezione 2.3 | cosa succede al superamento |
| `Slice=` | una slice di devloop (sezione 2.2) | tetto comune ai turni in parallelo |
| `PartOf=` | `$SERVICE_NAME` | fermare o riavviare il servizio di devloop ferma anche i suoi turni, come oggi fa il cgroup del servizio |
| `--pipe`, `--wait` | stdin, stdout e stderr del turno passano al dispatcher; l'uscita è quella del comando | il dispatcher legge il turno come oggi |
| `--collect` | no: l'helper legge `Result=` e poi rimuove l'unità | serve a riconoscere il superamento della memoria (sezione 2.3) |

Non si usano `PAMName=` né sessioni di logind: l'unità non avvia il gestore utente dell'utente degli agent (sezione 1.4).

### 1.2 Le voci riservate fuori dal worktree

Le CLI cercano la loro configurazione anche nelle directory sopra quella di lavoro (per agy fino alla radice del repository git, `config.AGY_FORBIDDEN_ARGS`). Oggi l'utente degli agent non scrive le directory che contengono i worktree, e le ACL gli negano il resto dello `state_dir` ([reference](../devloop/reference.md#agent-user)): la protezione dipende dai permessi dell'host, che `check-host.sh` e il controllo all'avvio verificano.

`InaccessiblePaths=` aggiunge un secondo strato, indipendente dai permessi, per:

- ogni voce di `CLI_CONFIG` (devloop/workspace.py) nelle directory antenate del worktree, da quella che lo contiene fino a `/`, con il prefisso `-` (una voce che non esiste si ignora);
- le directory dello `state_dir` diverse da `worktrees` e `agent-shared`, e la key_dir di devloop (`$DEVLOOP_KEY_DIR`): già negate dalle ACL, qui nascoste anche a un errore di ACL.

**Limite dichiarato.** `InaccessiblePaths=` agisce sulle voci che esistono quando l'unità parte. Una voce creata dopo, nelle antenate, non è coperta: resta il permesso di scrittura che l'utente degli agent non ha. Il worktree stesso non è nella lista: le sue voci di `CLI_CONFIG` restano al checkout sparso e al controllo prima di ogni avvio e dopo ogni turno, che con il cgroup chiuso (sezione 1.3) diventa definitivo.

### 1.3 Il cgroup chiuso a fine turno

- Il turno finisce quando esce il processo principale, per timeout, stallo o annullamento quando il dispatcher chiede all'helper di fermare l'unità (`systemctl stop`, al posto di `kill -KILL -- -<pgid>`).
- Systemd ferma l'unità e uccide **ogni processo del suo cgroup**. Un processo dell'utente degli agent non può spostarsi in un altro cgroup: il cgroup di un servizio di sistema è di root, e l'unità non ha `Delegate=`.
- **La prova.** Prima del controllo di fine turno sui file, il dispatcher verifica, tramite l'helper, che l'unità sia ferma e il suo cgroup vuoto (`ActiveState=inactive` o `failed`, nessun processo in `cgroup.procs`). Solo allora il controllo dei file vale per il turno dopo: nessuno scrive più. È la prova del vincolo 5 dell'ADR 0001 per i processi avviati nell'unità.
- **Se la prova manca** (un processo che non muore entro `TimeoutStopSec=`, per esempio bloccato in I/O), il worktree resta fermo: nessun turno nuovo vi parte, il risultato del turno non si pubblica, e l'escalation è critica, di classe `failure`, con il nome dell'unità. È una condizione dell'host, non dell'agent.
- **Alla partenza di `tick` e `run`** il dispatcher ferma, tramite l'helper, le unità di turno del suo progetto rimaste da un'esecuzione precedente (un dispatcher ucciso senza `PartOf=`, un riavvio dell'host fallito a metà), prima di riconciliare i turni incerti.

### 1.4 Ciò che il cgroup non copre: shell, `cron`, `at`

Il cgroup chiude i processi; non chiude ciò che un turno lascia **scritto** e che un altro programma esegue dopo, né i processi che un servizio diverso avvia per conto dell'utente degli agent.

- **File della shell e file di avvio nella home.** La home dell'utente degli agent è di root, `1770`, con lo sticky bit ([ops/README.md](../../ops/README.md#5-utente-degli-agent-e-cli)): l'utente vi crea voci nuove e scrive quelle sue. Fra queste, `~/.bashrc`, `~/.profile`, `~/.bash_profile`, `~/.bash_login`, `~/.bash_logout`, i file di altre shell, `~/.gitconfig` e `~/.config/git/` (hook e `core.fsmonitor` per il git dei turni dopo), i file di configurazione dei gestori di pacchetti (`~/.npmrc`, `~/.config/pip/`, …). Lo strumento di shell di una CLI può caricare i file della shell; il git e i test del turno dopo leggono gli altri.
  - **Proposta (D6):** estendere alla radice della home il modello delle directory delle CLI (#517): una lista delle voci ammesse con il loro tipo, controllata come l'utente degli agent prima di ogni turno; i file della shell e di avvio diventano segnaposto di root, sigillati da `setup-agent-user.sh` come `AGENT_CLI_SEALED`; una voce fuori lista rifiuta il turno con un'escalation `configuration` che la nomina, come oggi per le directory delle CLI. Le cache che le CLI e i test creano nella home vanno nella lista come scrivibili, oppure in una directory del turno (`XDG_CACHE_HOME` nell'ambiente isolato).
- **`cron`.** `crontab` è setgid: con `NoNewPrivileges=yes` non scrive la coda di cron dall'unità. Fuori dall'unità l'utente degli agent non esegue nulla. Come secondo strato, `$AGENT_USER` in `/etc/cron.deny` (o un `/etc/cron.allow` che non lo nomina), messo da `setup-agent-user.sh` e verificato da `check-host.sh`, che controlla anche che la coda non abbia già una crontab dell'utente degli agent.
- **`at`.** Come `cron`: `at` è setuid, bloccato da `NoNewPrivileges=yes`; `$AGENT_USER` in `/etc/at.deny` se `at` è installato; `check-host.sh` controlla che la coda non abbia lavori dell'utente degli agent. Un host senza `atd` non ha nulla da fare.
- **Gestore utente di systemd e timer utente.** `systemd-run --user` e i timer utente richiedono il gestore utente, che parte solo con una sessione di logind o con il *linger*. L'unità non apre sessioni (niente `PAMName=`), e attivare il linger per sé richiede, con la policy di default, un'autenticazione da amministratore fuori da una sessione attiva. `check-host.sh` verifica `Linger=no` per l'utente degli agent.
- **Memoria condivisa e code IPC.** Il `/tmp` del turno (D8) non copre `/dev/shm`. Proposta: un `/dev/shm` privato dell'unità, montato da `TemporaryFileSystem=/dev/shm:mode=1777` (scrivibile, perché la memoria condivisa POSIX e i semafori con nome, usati per esempio da `multiprocessing` nei test, vi creano i loro file), che sparisce con l'unità. In più, come protezione complementare, `PrivateIPC=yes` per gli oggetti IPC System V e le code di messaggi POSIX: da solo non basta, perché il namespace IPC non ha effetto sulla memoria condivisa POSIX, che resta nel `/dev/shm` dell'host ([systemd.exec, `PrivateIPC=`](https://www.freedesktop.org/software/systemd/man/latest/systemd.exec.html#PrivateIPC=)). `RemoveIPC=yes` no: con più turni in parallelo dello stesso utente toglierebbe gli oggetti degli altri.

### 1.5 Ciò che cambia per devloop

Per l'attuazione, non decisioni:

- il **controllo di stallo** e `devloop follow` leggono i processi del turno dal cgroup dell'unità, non più dal gruppo di processi del pid locale (che con `--pipe` è `systemd-run`);
- timeout, `abort` e annullamento fermano l'unità tramite l'helper; `AgentUser.kill_group` resta solo per ciò che non gira in un'unità (D2);
- l'**ambiente isolato** (`agents.isolated_env`) passa all'unità come argomenti dell'helper, con i nomi controllati su una lista del codice. L'ambiente di un'unità si legge con `systemctl show` da ogni utente dell'host: non deve contenere segreti. Oggi non ne contiene: le CLI tengono i login nella home, e il `gh` dei turni non ha credenziali;
- la serializzazione dei turni di agy e lo svuotamento delle sue memorie restano come sono.

### 1.6 Il `/proc` fra turni dello stesso utente

Precisazione chiesta dall'operatore dopo l'approvazione, [con il comando `/devloop fix` sulla PR #783](https://github.com/brushtyler/devloop/pull/783#issuecomment-7355995595). Non cambia le decisioni D0–D8: completa le proprietà dell'unità che le attuano.

- **Il problema.** Tutti i turni girano come l'utente degli agent. Il kernel concede `/proc/<pid>/root`, `/proc/<pid>/cwd` e `/proc/<pid>/fd/` di un processo con il controllo `PTRACE_MODE_READ_FSCREDS` ([proc_pid_root(5)](https://man7.org/linux/man-pages/man5/proc_pid_root.5.html)), che un processo dello stesso utente passa. Senza un `/proc` separato, un turno legge e scrive il `/tmp` montato di un turno in parallelo da `/proc/<pid>/root/tmp` (sia il `/tmp` di D8 sia uno di `PrivateTmp=`), e la directory di lavoro di un suo processo da `/proc/<pid>/cwd`, senza attraversare la directory madre di root del passo 3.1: i permessi delle directory dell'host non bastano.
- **Yama non basta.** `kernel.yama.ptrace_scope` limita l'attach (`PTRACE_MODE_ATTACH`), non gli accessi in modalità lettura a `/proc/<pid>/root`, `cwd` e `fd/`.
- **La correzione.** `PrivatePIDs=yes` (sezione 1.1): l'unità ha un namespace dei PID suo e un `/proc` montato per quel namespace, quindi i processi degli altri turni non vi compaiono e i loro `/proc/<pid>/root` e `/proc/<pid>/cwd` non sono raggiungibili. `ProtectProc=invisible` si aggiunge come protezione complementare, con `ProcSubset=all`: con `ProcSubset=pid` il `/proc` dell'unità non ha `/proc/sys`, che bwrap, la sandbox di codex, legge per il suo namespace utente, e la sandbox non parte; `ProcSubset=all` espone in lettura le voci di sistema di `/proc`, non i processi degli altri turni, e la prova avversaria del passo 3.7 resta quella ([decisione dell'operatore su #810](https://github.com/brushtyler/devloop/issues/810#issuecomment-7383584250), modificata il 2026-12-03 da #810). Il requisito è systemd 257 o successivo (passo 3.8).
- **Un effetto in più.** Il processo principale dell'unità è il PID 1 del suo namespace: quando esce, il kernel uccide gli altri processi del namespace. È un terzo strato accanto al cgroup; la prova di chiusura resta quella della sezione 1.3, sul cgroup.
- **L'utente di devloop** è un altro utente, senza `CAP_SYS_PTRACE`: il controllo di `/proc` gli nega già quei percorsi dei processi dei turni.
- **Limiti** (sezione 5, Q7 e Q8): i processi dell'utente degli agent fuori da un'unità, e i percorsi dell'host che l'utente degli agent raggiunge direttamente, come i worktree degli altri turni.

## 2. Limite di memoria per turno

### 2.1 I valori

- `MemoryHigh=`: sopra questa soglia il kernel rallenta il turno e recupera memoria; non lo ferma.
- `MemoryMax=`: sopra questa soglia l'OOM killer del kernel agisce **dentro il cgroup del turno**, non sull'host.
- `MemorySwapMax=`: senza un limite, un turno sopra `MemoryMax=` passa allo swap e rallenta tutto l'host, che è proprio il problema di #746.
- **Il `/tmp` del turno non conta nella memoria** (D8). Sta su disco, non in un tmpfs: i file che il turno e i suoi test vi scrivono, per esempio una cache dei test che cresce (#787), non occupano la memoria del turno e non lo portano verso `MemoryMax=`. La cache delle pagine di quei file conta nel cgroup come per ogni file che il turno legge o scrive, ma il kernel la recupera sotto `MemoryHigh=` e prima dell'OOM killer; le pagine di un tmpfs, con `TURN_SWAP_MAX=0`, no.

I valori si esprimono in byte con suffisso (`4G`) o in **percentuale della RAM fisica** (`40%`), che systemd accetta: la percentuale si adatta all'host e non ne rivela la dimensione.

| Parametro (nome provvisorio) | Default proposto | Significato |
|---|---|---|
| `TURN_MEMORY_HIGH` | `40%` | `MemoryHigh=` di ogni turno |
| `TURN_MEMORY_MAX` | `50%` | `MemoryMax=` di ogni turno |
| `TURN_SWAP_MAX` | `0` | `MemorySwapMax=` di ogni turno |
| `TURNS_MEMORY_MAX` | `75%` | `MemoryMax=` della slice di tutti i turni di devloop dell'host |

Dove stanno i valori (nei parametri dell'host o nella configurazione di devloop) è la decisione D3.

### 2.2 La slice comune

Con le [azioni in parallelo](../devloop/reference.md#parallel-actions) e con più progetti sullo stesso host, N turni hanno N volte `MemoryMax=`. Una slice di devloop (`devloop-turns.slice`, un file nuovo in `ops/host/`) contiene tutte le unità di turno dell'host, con un suo `MemoryMax=`: il dispatcher, i ruoli e il sistema tengono sempre la parte restante. Un superamento della slice fa agire l'OOM killer fra i turni della slice: si ferma il turno con il processo più grande, anche se il limite lo ha fatto superare un altro.

### 2.3 Il superamento

- **`OOMPolicy=`** (D5): con `stop` (il default dei servizi), quando l'OOM killer uccide un processo del turno systemd ferma tutta l'unità, con `Result=oom-kill`. Con `continue` muore solo quel processo, per esempio un worker dei test, e la CLI vede l'errore e prosegue.
- **Riconoscimento.** L'helper legge `Result=` dell'unità prima di rimuoverla e lo restituisce al dispatcher, che distingue `oom-kill` da un crash, da un timeout e da uno stallo.
- **Classe dell'errore** (D4). Oggi un crash o un timeout del turno è un `tool_failure`, non critico, che `/devloop retry` ripete ([guide](../devloop/guide.md)). Proposta: un turno fermato per memoria è un `tool_failure` con il motivo esplicito nell'escalation («superato il limite di memoria del turno») e il valore in vigore, senza dettagli dell'host.
- **Retry.** Nessun retry automatico e nessun modello di fallback: un altro modello non usa meno memoria, e lo stesso turno con lo stesso limite tende a fermarsi di nuovo. Il retry resta quello di oggi: `/devloop retry` dell'operatore o del supervisore, che il runbook del supervisore lega a un motivo (per esempio un turno in parallelo fermato dalla slice, o un limite alzato dall'operatore).
- **Lavoro del turno.** Come per un timeout: il lavoro del turno scaduto salvato come patch (#374) vale anche qui.
- **Budget.** Il turno fermato è un tentativo consumato, come un timeout (ADR 0004).
- **`MemoryHigh=` senza superamento.** Un turno rallentato può arrivare al timeout o allo stallo: resta quella classe, e il log del turno riporta gli eventi `high` di `memory.events` del cgroup, per distinguerlo.
- **Lo stesso per i test** (D2): un comando dei test fermato per memoria fallisce con lo stesso motivo nel log e nell'escalation dei test.

## 3. Il passo sull'host

Descritto, non eseguito. L'attuazione (#742) lo aggiunge a `ops/host/migrate.md`, in una sezione sua, con la procedura di [Ogni cambio con un passo sull'host](../../ops/host/migrate.md#ogni-cambio-con-un-passo-sullhost): devloop mergia la PR, ma non fa il pin automatico finché l'operatore non fa il passo e il pin a mano.

1. **Un helper di root** in `ops/host/` (nome provvisorio `turn-unit.sh`), installato come copia di root in un percorso di parametro (nome provvisorio `TURN_HELPER`), come le copie di `ops/` dei ruoli. È l'unico punto che parla con il gestore di systemd. Accetta solo:
   - `start`: il progetto, l'id del turno, il worktree (che deve stare sotto `$STATE_DIR/worktrees`), le variabili dell'ambiente isolato (nomi da una lista fissa), e un comando fra quelli che il sudoers degli agent ammette oggi: le tre CLI di `$AGENT_HOME/.local/bin` e `/usr/bin/bash -c <comando dei test>`;
   - `stop`, `status` (con `Result=` e il cgroup vuoto) e `sweep` (le unità rimaste del progetto), solo su unità del suo prefisso e del suo progetto.

   Utente, gruppo, limiti di memoria, slice, `PartOf=`, `InaccessiblePaths=` e le altre proprietà le fissa l'helper dai parametri, mai dagli argomenti.

   **Il `/tmp` del turno** (D8). Prima di avviare l'unità, `start` crea la directory del turno, con il nome dell'unità, sotto una directory di root dello `state_dir` (nome provvisorio `$STATE_DIR/turn-tmp`, `0700`, di root): dentro, le sottodirectory per `/tmp` e `/var/tmp`, di proprietà dell'utente degli agent e `0700`, che l'unità monta con `BindPaths=`. Con la directory madre di root e chiusa, né gli altri turni, che sono lo stesso utente, né l'utente di devloop la raggiungono dal percorso dell'host; nell'unità resta visibile come `/tmp` e `/var/tmp` e, per la sandbox di codex, al suo percorso reale: bwrap ricostruisce il socket del demone di codex (`/tmp/codex-daemon-<uid>`) da quel percorso, che l'utente degli agent non attraversa. L'unità copre `turn-tmp` con un tmpfs vuoto di root, con i soli punti di montaggio del turno e nessun dato, e vi monta di nuovo le due sottodirectory del turno: le directory degli altri turni non ci sono, e il `/tmp` resta su disco (modificata il 2026-12-04 da #818). Da sola la directory madre non chiude la strada di `/proc/<pid>/root` e `/proc/<pid>/cwd` fra turni dello stesso utente: la chiude `PrivatePIDs=yes` (sezione 1.6). L'helper la rimuove alla fine dell'unità, qualunque sia `Result=`, anche per un turno fermato per memoria o per timeout; `sweep` rimuove quelle rimaste senza un'unità attiva (un helper ucciso a metà).
2. **Il sudoers**: `$AGENT_SUDOERS_FILE` concede a `$DEVLOOP_USER` l'helper come root, **senza `SETENV`** (l'ambiente arriva come argomenti controllati, non attraverso sudo). La regola `($AGENT_USER)` di oggi resta solo per ciò che D2 lascia fuori dalle unità.
3. **La slice** `devloop-turns.slice` in `$SYSTEMD_DIR`, con `TURNS_MEMORY_MAX`, poi `systemctl daemon-reload`.
4. **I parametri nuovi** in `ops/params.env.example`, con i default della sezione 2.1 (o la decisione D3), applicati con [Applicare un parametro cambiato](../../ops/host/migrate.md#applicare-un-parametro-cambiato-740).
5. **`cron`, `at` e il linger** (sezione 1.4): `setup-agent-user.sh` mette `$AGENT_USER` nei file `deny`; `check-host.sh` verifica i file, le code vuote e `Linger=no`.
6. **La home** (D6): i segnaposto di root per i file della shell e di avvio, e la lista delle voci ammesse, in `setup-agent-user.sh` e `ops/lib.sh`, come per le directory delle CLI.
7. **La verifica**: `check-host.sh` avvia con l'helper un turno di prova per ogni CLI e un comando dei test, e verifica che partano, che la sandbox di codex si attivi, che un processo staccato con `setsid` non sopravviva all'unità, che `/tmp` non sia condiviso fra due unità e che la sua directory sparisca alla fine dell'unità, anche fermata per memoria, che un file creato in `/dev/shm` da un'unità non sia visibile da un'unità successiva né dall'host dopo la sua fine, che `crontab` e `at` siano rifiutati, e che un'allocazione oltre `TURN_MEMORY_MAX` dia `Result=oom-kill`. **La prova avversaria del `/proc`** (sezione 1.6): due unità concorrenti, ciascuna con un processo che lavora nel suo worktree di prova e un file marcatore nel suo `/tmp`, cercano i processi dell'altra nel proprio `/proc` e tentano di leggere e scrivere il `/tmp` e il worktree dell'altra attraverso `/proc/<pid>/root` e `/proc/<pid>/cwd`, con i PID dell'altra unità presi dal suo cgroup sull'host; l'esito atteso è il rifiuto di ogni tentativo, e il marcatore dell'altra unità resta intatto.
8. **La versione di systemd**: systemd 257 o successivo, per `PrivatePIDs=` (sezione 1.6). La [piattaforma verificata](../../ops/README.md#piattaforma-verificata) ha una versione che lo supporta; l'attuazione lo scrive fra i requisiti della piattaforma e del passo, e `check-host.sh` controlla la versione e segnala come errore una precedente. A ogni esecuzione, `check-host.sh` verifica anche che sotto la directory dei `/tmp` dei turni non restino directory di turni finiti, cioè senza un'unità attiva.

**Alternativa respinta: polkit.** Una regola polkit su `org.freedesktop.systemd1.manage-units` per le unità con il prefisso di devloop non controlla le proprietà dell'unità: `$DEVLOOP_USER` potrebbe avviare un'unità temporanea con `User=root`. L'helper invece fissa le proprietà.

**Alternativa respinta: gestore utente dell'utente degli agent** (`systemd-run --user` con il linger). Il linger è proprio ciò che permette processi dell'utente fuori dai turni (sezione 1.4), e `InaccessiblePaths=` in un'unità utente richiede gli user namespace non privilegiati.

## 4. Gli altri limiti di #728

Il corpo di #747 nomina altri limiti dichiarati in #728. Nessuno è un limite del confine dei processi fra i turni: restano a issue separate, salvo ciò che questo ADR cambia per loro. L'operatore ha confermato questa divisione in issue separate il 2026-12-02, [con il comando `/devloop fix` sulla PR #783](https://github.com/brushtyler/devloop/pull/783#issuecomment-7355799762).

| Limite | Qui o separato | Nota |
|---|---|---|
| Patch salvate prima del pin | Separato | Riguarda i dati che devloop conserva, non i processi del turno |
| Commit intermedi | Separato | Il controllo del push confronta i due estremi; un cambio aggiunto e tolto dentro l'intervallo non si vede ([reference](../devloop/reference.md#agent-user)). Il cgroup chiuso non lo cambia |
| Test e `[prepare]` che creano voci riservate | Separato, in parte toccato | Con D2 il comando dei test gira in un'unità e non lascia processi; le voci che crea nel worktree restano al controllo dei file. `[prepare]` gira come il dispatcher, fuori da questo ADR |
| Classe dell'errore | Separato, salvo la memoria | Questo ADR propone solo la classe del turno fermato per memoria (D4) e della prova di chiusura mancata (sezione 1.3); la classe dei rifiuti per la configurazione delle CLI resta all'issue che la tratta |

## 5. Rischi

| # | Rischio | Mitigazione |
|---|---|---|
| Q1 | La sandbox di codex non si attiva nell'unità (namespace di mount, namespace dei PID di `PrivatePIDs=`, `NoNewPrivileges=`) | La prova del passo 3.7 prima di ogni turno vero; se fallisce, il passo si ferma e torna all'operatore, come #426 |
| Q2 | L'helper di root diventa una superficie di privilegio | Argomenti chiusi, proprietà fissate dai parametri, comandi uguali a quelli del sudoers di oggi, test del parsing degli argomenti in `tests/` |
| Q3 | Un limite troppo basso ferma turni sani | Percentuali, `MemoryHigh=` sotto `MemoryMax=`, motivo esplicito nell'escalation, valore cambiabile con il passo dei parametri |
| Q4 | Turni orfani dopo un crash del dispatcher | `PartOf=$SERVICE_NAME` e `sweep` alla partenza di `tick` e `run` |
| Q5 | L'ambiente del turno è leggibile da `systemctl show` | Nessun segreto nell'ambiente isolato, verificato da un test sui nomi ammessi |
| Q6 | Versione di systemd dell'host senza una proprietà (`PrivatePIDs=`, che richiede systemd 257, `PrivateIPC=`, percentuali di `MemoryMax=`) | La [piattaforma verificata](../../ops/README.md#piattaforma-verificata) dichiara la versione minima; `check-host.sh` la controlla (passo 3.8) |
| Q7 | Un processo dell'utente degli agent **fuori da un'unità** sta nel namespace dei PID dell'host: vede i processi dei turni e, essendo lo stesso utente, ne raggiunge `/proc/<pid>/root` e `/proc/<pid>/cwd` (sezione 1.6) | Fuori dalle unità girano solo i comandi brevi che D2 lascia alla regola `($AGENT_USER)`: `--version` e i controlli all'avvio, comandi di devloop, non scritti dall'agent. Un turno non avvia processi fuori dalla sua unità: il cgroup non si lascia, `cron`, `at` e il gestore utente sono chiusi (sezione 1.4). Il limite resta: un eseguibile delle CLI alterato girerebbe anche in quei comandi brevi, ed è il motivo della sigillatura di `~/.local/bin` di oggi |
| Q8 | I **percorsi dell'host** che l'utente degli agent raggiunge direttamente restano condivisi fra i turni: i worktree degli altri turni (le ACL di `$STATE_DIR/worktrees` gli danno ogni worktree che vi si crea) e le directory dei turni in `agent-shared` | `PrivatePIDs=yes` chiude la strada di `/proc`, non questa: oggi la separazione fra i worktree di turni in parallelo non è un confine di sicurezza. Chiuderla (per esempio nascondendo nell'unità `$STATE_DIR/worktrees` e montando solo il worktree del turno) è un cambio da proporre all'operatore in #742, non deciso qui |
| Q9 | Con `PrivatePIDs=yes` la CLI o il comando dei test è il PID 1 del suo namespace: ignora i segnali senza un gestore inviati dall'interno, e raccoglie i processi orfani del turno | La prova del passo 3.7 per ogni CLI e per un comando dei test; `stop` dell'helper arriva dall'host, dove `SIGKILL` vale sempre. Se la prova mostra un problema, si torna all'operatore |

## 6. Piano

1. **Prova** (in #742 o in un'issue sua): l'helper e la slice su un host di prova, con le verifiche del passo 3.7. Se fallisce, si torna all'operatore.
2. **#742**: helper, sudoers, slice e parametri in `ops/host/`; devloop avvia i turni (e i test, secondo D2) con l'helper; prova di chiusura, `sweep`, riconoscimento di `oom-kill`; reference, guida e `migrate.md` aggiornati; la frase della reference sull'isolamento dai processi superstiti diventa la descrizione del nuovo confine.
3. **Home sigillata** (D6) e `cron`/`at`: nella stessa issue o in una sua, secondo la decisione.

## 7. Decisioni riservate all'operatore

Decise dall'operatore il 2026-12-02, accettando le raccomandazioni di questa sezione, [con il comando `/devloop fix` sulla PR #783](https://github.com/brushtyler/devloop/pull/783#issuecomment-7355799762) e il merge:

- **D0.** ADR approvato.
- **D1** (a), **D2** (b), **D3** (a) con i default raccomandati (i valori esatti restano parametri dell'host che l'operatore può cambiare), **D4** (a), **D5** (a), **D6** (a), **D7** (a).
- **D8** (b), la decisione nuova sul `/tmp` del turno, aggiunta con l'approvazione. Il requisito di D8 che la cartella non sia leggibile da altri turni, che sono lo stesso utente, lo attuano insieme la directory madre di root (passo 3.1) e `PrivatePIDs=yes`, con `ProtectProc=invisible` e `ProcSubset=all` (sezione 1.6, [precisazione dell'operatore](https://github.com/brushtyler/devloop/pull/783#issuecomment-7355995595); `ProcSubset=all` al posto di `pid` per la [decisione dell'operatore su #810](https://github.com/brushtyler/devloop/issues/810#issuecomment-7383584250), perché la sandbox di codex parta nell'unità): la decisione non cambia (modificata il 2026-12-03 da #810).

### Domande come proposte

Registro storico: le domande con le alternative e le raccomandazioni, come le poneva la versione proposta di questo ADR, prima delle decisioni qui sopra, più D8, che l'operatore ha posto e deciso con l'approvazione.

- **D0. Approvazione di questo ADR,** con il merge della sua PR.
- **D1. Come devloop avvia l'unità** (sezione 3).
  - Alternative: (a) helper di root con argomenti chiusi, tramite sudoers; (b) regola polkit su `manage-units` per il prefisso di devloop; (c) gestore utente dell'utente degli agent, con il linger.
  - Raccomandazione: **(a)**. (b) lascia a `$DEVLOOP_USER` la scelta di `User=`; (c) richiede il linger, che riapre la persistenza che si vuole chiudere.
- **D2. Cosa gira in un'unità** (sezioni 1.5 e 2.3).
  - Alternative: (a) solo i turni delle CLI; (b) i turni e il comando dei test; (c) ogni comando come l'utente degli agent, compresi `--version` e i controlli all'avvio.
  - Raccomandazione: **(b)**. Il comando dei test esegue codice scritto dall'agent e può lasciare processi come un turno; `--version` e i controlli all'avvio sono comandi di devloop, brevi, e restano con la regola `($AGENT_USER)` di oggi.
- **D3. Dove stanno i limiti di memoria e i loro default** (sezione 2.1).
  - Alternative: (a) parametri dell'host, letti dall'helper; (b) chiavi della configurazione di devloop (overlay o file di progetto), passate all'helper, con un tetto nei parametri dell'host; (c) valori fissi nell'helper.
  - Raccomandazione: **(a)**, con i default `TURN_MEMORY_HIGH=40%`, `TURN_MEMORY_MAX=50%`, `TURN_SWAP_MAX=0`, `TURNS_MEMORY_MAX=75%`. La memoria è una proprietà dell'host; un solo punto la decide, dal lato di root; il cambio è un passo dell'host come gli altri parametri. I valori esatti restano dell'operatore, che conosce l'host.
- **D4. Classe dell'errore di un turno fermato per memoria** (sezione 2.3).
  - Alternative: (a) `tool_failure` con il motivo esplicito, non critico; (b) una classe nuova non critica (`memory_limit`), con regole sue nei runbook dei ruoli; (c) una classe critica, che va sempre all'operatore.
  - Raccomandazione: **(a)**, senza retry automatico né modello di fallback. È il caso di un crash o di un timeout di oggi; il motivo nell'escalation basta al supervisore per decidere un retry. (b) se l'operatore vuole tenerli distinti nelle statistiche e nelle deleghe.
- **D5. `OOMPolicy=` dell'unità** (sezione 2.3).
  - Alternative: (a) `stop`, tutto il turno finisce; (b) `continue`, muore solo il processo ucciso e la CLI prosegue.
  - Raccomandazione: **(a)**. Un turno con un processo ucciso a metà lascia uno stato incerto e un risultato difficile da giudicare; con (a) la classe è chiara. (b) darebbe all'agent la possibilità di ridurre il parallelismo dei test, a costo di turni che pubblicano dopo un OOM.
- **D6. I file della shell e di avvio nella home dell'utente degli agent** (sezione 1.4).
  - Alternative: (a) lista delle voci ammesse alla radice della home e segnaposto di root sigillati, come per le directory delle CLI (#517); (b) `ReadOnlyPaths=` nell'unità per la home, con eccezioni per ciò che le CLI scrivono; (c) una home nuova per ogni turno, con i login copiati (come l'alternativa (c) della P4 dell'ADR 0008).
  - Raccomandazione: **(a)**. Riusa un meccanismo già verificato da devloop e da `check-host.sh`; (b) dipende dall'elenco, che cambia a ogni versione delle CLI, delle voci che scrivono (`~/.claude.json` sta alla radice della home); (c) è il lavoro dell'ADR 0008.
- **D7. `cron` e `at`** (sezione 1.4).
  - Alternative: (a) `NoNewPrivileges=yes` nell'unità, l'utente degli agent nei file `deny`, code vuote e `Linger=no` verificati da `check-host.sh`; (b) solo i file `deny`; (c) togliere `cron` e `at` dall'host.
  - Raccomandazione: **(a)**. Due strati indipendenti, nessun cambio per gli altri utenti dell'host; (c) tocca servizi che l'host può usare per altro.
- **D8. Dove sta il `/tmp` del turno** (sezioni 1.1 e 2.1).
  - Contesto: con `PrivateTmp=yes` systemd crea il `/tmp` privato dell'unità sotto il `/tmp` dell'host. Se il `/tmp` dell'host è un tmpfs, le sue pagine sono memoria e contano nel cgroup del turno: una cache dei test che cresce (per esempio quella di Jest, che ha riempito un `/tmp` tmpfs dell'host il 2026-12-02, #787) porta il turno verso `MemoryMax=` e lo fa fermare «per memoria», anche se il turno in sé non usa quella memoria.
  - Alternative: (a) `PrivateTmp=yes` come scritto, sul `/tmp` dell'host qualunque sia; (b) il `/tmp` del turno su disco, in una directory per turno sotto `$STATE_DIR` creata dall'helper di root, montata come `/tmp` (e `/var/tmp`) dell'unità con `BindPaths=` (o `TemporaryFileSystem=` + `BindPaths=`), di proprietà dell'utente degli agent e rimossa dall'helper alla fine dell'unità, anche quando il turno è fermato per memoria o per timeout; (c) un tmpfs per turno con un tetto (`TemporaryFileSystem=/tmp:size=…`), che conta comunque nella memoria del turno.
  - Raccomandazione: **(b)**. La memoria è la risorsa scarsa dell'host; il disco no. La cartella non deve essere leggibile da altri turni né dall'utente di devloop oltre al necessario, e `check-host.sh` verifica che non restino cartelle di turni finiti. La decisione assorbe il punto 1 di #787.

Restano valide tutte le decisioni riservate degli ADR in vigore.

## Precedenti

- [ADR 0001](0001-prodotto-unico-fasi-su-tracker.md): vincolo 5, nessun redispatch senza prova di terminazione.
- [ADR 0004](0004-passo-2-budget-stato-durevole.md): tentativi e budget per storia.
- [ADR 0006](0006-devloop-su-altri-repository.md): D4 e la precisazione di #426 (sandbox di codex).
- [ADR 0008](0008-pool-di-esecuzione.md): isolamento per job e prova di terminazione (sezione 3.5).
- #415, #438, #517: utente degli agent e sigillatura delle CLI.
- #374: lavoro di un turno scaduto salvato come patch.
- #728: limiti dichiarati dell'advisory GHSA-3xpr-v9h8-27jh; #742: il suo punto 2; #746: memoria dell'host; #787: il `/tmp` tmpfs dell'host riempito da una cache dei test (il suo punto 1 è D8).
- #747: richiesta di questo ADR.
