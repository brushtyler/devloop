# ADR 0013: meno livelli di ruolo, un assistente dell'operatore al posto del coordinatore

- **Stato:** proposto (#813). Il modello e la tabella «Chi decide» sono dell'operatore (corpo di #813, 2026-12-03); i punti della [sezione 2](#2-decisioni-riservate-alloperatore) restano a lui.
- **Fase:** design. Nessuna modifica al codice né al comportamento.
- **Data:** 2026-12-04. **Base verificata:** `main` al commit 24a127f.
- **Modifica**, solo con l'approvazione: la tabella dei ruoli e dei quattro ruoli dell'[ADR 0002](0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-22-modello-a-quattro-ruoli-524-527) e le sue precisazioni sul coordinatore (#594, #597, #624, #691, e le parti del coordinatore di #684, #685 e #706). Le altre decisioni riservate degli ADR in vigore restano.

## 1. La decisione e le sue conseguenze

**Il modello**, deciso dall'operatore il 2026-12-03:

| Ruolo | Quanti | Compito |
|---|---|---|
| Assistente dell'operatore | uno per operatore, per tutti i progetti e gli host | La vista dell'operatore: segue issue, PR, escalation e `to-operator/`, riassume, prepara decisioni e testi, fa gli sblocchi tecnici autorizzati, chiede l'agent dell'host quando serve un passo. Senza root. |
| Agent dell'host | uno per host, occasionale | Come oggi: un passo di `ops/host/migrate.md` o uno script di `ops/host/` su `main`, come root, contesto pulito, nessuna sorveglianza. |
| Supervisore | uno per progetto | Come oggi, più la parte operativa del coordinatore. |
| Coordinatore | nessuno | Lo sostituisce l'assistente: un livello in meno. |

**Chi decide:** l'**operatore** la direzione (ADR, policy di fiducia, direzione di ogni progetto, ciò che se ne discosta); l'**assistente** l'interpretazione della direzione per tutti i progetti, citando ADR, decisioni dell'operatore e direzione del progetto; il **supervisore** l'operatività del suo progetto (coda, priorità, ordine, autorizzazione delle issue, default del controllo di prontezza, round, merge delle PR che attuano fedelmente decisioni già prese).

**La regola dei tre casi**, per assistente e supervisore:

1. **coerente con la direzione:** si agisce e lo si riporta dopo, nel riassunto;
2. **contro la direzione, o oltre:** decide l'operatore;
3. **direzione non chiara:** se può cambiare la direzione, parere dell'operatore con le opzioni pronte; se è solo operativa, decide il supervisore e scrive il motivo.

Assistente e supervisore agiscono con la loro identità, dentro deleghe che devloop riconosce, mai a nome dell'operatore.

**Conseguenze, con le raccomandazioni accettate:**

- il coordinatore si spegne con il comando che già esiste, `devloop role disable` (#753): il progetto passa all'assetto [senza coordinatore](../devloop/roles/supervisor.md#without-the-coordinator-751), poi l'apparato si toglie (punto 1);
- il supervisore mergia anche le PR sulla policy di fiducia che attuano fedelmente una decisione dell'operatore, alle condizioni oggi del merge riservato del coordinatore (punto 1b);
- l'assistente ha una sua app e un suo utente di sistema senza root; legge `to-operator/` di ogni progetto e la chiude con `done` (punti 2, 4, 8);
- nessun apparato nuovo di sorveglianza: l'assistente lo avvia l'operatore (punto 9).

## 2. Decisioni riservate all'operatore

### 1. Le funzioni del coordinatore e la sua dismissione

| Funzione | Va a | Delega e tetto |
|---|---|---|
| Autorizzazione delle issue (#607, `/devloop authorize`) | supervisore | Le issue che apre il supervisore vanno in coda se sono coerenti con la direzione (caso 1), con il motivo in un commento; quelle che toccano la policy di fiducia o i poteri di un ruolo restano all'operatore, come oggi (#595). `/devloop authorize` e `agent:needs-coordinator` si tolgono. |
| Merge riservato, con il tetto giornaliero | supervisore | Punto 1b. Il tetto di 10 merge per giorno UTC resta, una costante che l'overlay può solo abbassare. |
| Label di priorità | supervisore | Le mette già nell'assetto senza coordinatore (#751); quella dell'operatore vince. |
| Controllo periodico (lavoro fermo, issue senza stato di #691) | supervisore, al controllo giornaliero del riposo | La chiusura delle issue finite o superate è già sua (#691, punto 3). |
| Verifica dei testi pubblicati (dettagli dell'host) | si toglie come controllo periodico | Resta quella del supervisore sul flusso degli eventi e la sostituzione dei valori nel codice (#583); l'assistente segnala ciò che vede. |
| `capacity`, `grant-budget` | supervisore | `[delegations] capacity` e `budget`, con i tetti di D3 e D4 dell'[ADR 0005](0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore). |
| `finding` su `open_findings`, voto sostitutivo nel conclave | operatore | Toccano l'esito della review: non passano a un ruolo di progetto. |

Alternative scartate: tutte le funzioni all'assistente, perché ne farebbe un coordinatore di tutti i progetti, con un perimetro in più in devloop; l'autorizzazione all'assistente, perché tiene la doppia chiave al prezzo di un'identità in più nel dispatcher.

**Dismissione**, in due tempi: subito `devloop role disable` per il coordinatore di ogni progetto, senza codice nuovo; poi un'issue che toglie l'app dal riconoscimento di devloop (`[roles.coordinator]`, il perimetro dei comandi, `/devloop authorize`, `agent:needs-coordinator`), `scripts/coordinator-token.py`, il runbook, gli script e le unità del ruolo (`setup-coordinator.sh`, `coordinator-wait.sh`, `sudoers-coordinator`, gli stati del coordinatore nel watchdog e nella sentinella), con una sezione di `ops/host/migrate.md` che toglie l'utente, i sudoers e `to-coordinator/`. L'app su GitHub la cancella l'operatore.

### 1b. Le PR che attuano fedelmente decisioni dell'operatore

Oggi il merge delegato esclude i percorsi della policy di fiducia, `docs/adr/` e il passo sull'host ([guida](../devloop/guide.md#delegated-merge)), e le PR #812 e #814, che attuavano una decisione dell'operatore, sono andate a lui.

- **(a) Raccomandata.** Il merge delegato del supervisore si estende alle condizioni del [merge riservato del coordinatore](0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-24-merge-riservato-del-coordinatore-624), verificate dal dispatcher sullo `sha`: quorum, CI, mappa di accettazione, nessun finding aperto; ogni reviewer del quorum con `operator_reason` `decision` o `none`, mai `trust_policy`; review consultiva `ok` (non `dubbi`, sui percorsi della policy di fiducia); una decisione dell'operatore che l'issue cita (punto «Decisioni ai reviewer» sotto). Una PR è **fedele** quando i reviewer dichiarano la modifica coperta da quella decisione; **va oltre** quando un reviewer dà `trust_policy` o la consultiva `contrario`, e torna all'operatore. Un passo sull'host non la esclude: il pin aspetta comunque l'operatore.
- (b) Tutto resta all'operatore: è il collo di bottiglia del 2026-12-03.
- (c) Basta il quorum: nessuna verifica della fedeltà.

Restano all'operatore, in ogni caso, le PR che approvano un ADR (il merge è l'approvazione, [ciclo](README.md#ciclo-di-un-adr)) e il merge contro un verdetto negativo.

**Decisioni ai reviewer.** Oggi i reviewer vedono solo i `/devloop approve <testo>` dell'operatore scritti prima della presa in carico (`issue_decisions`, `devloop/context.py`).

- **(a) Raccomandata.** Una sezione «Decisa dall'operatore» di un ADR su `main`, citata dall'issue, arriva ai reviewer come già arriva al controllo di prontezza: una decisione presa nel riassunto diventa una riga di ADR o un `/devloop approve`, mai un'interpretazione.
- (b) La direzione nei prompt: scartata, contraddice #604 (la direzione non entra nei prompt).
- (c) Un «sì» dell'operatore nel riassunto: devloop non può attribuirlo né verificarlo.

### 1c. La direzione di ogni progetto

**Raccomandata:** `[direction] issue` configurata per ogni progetto ([guida](../devloop/guide.md#project-direction)), con il commento `## Direzione` dell'operatore. Su questo progetto oggi manca: senza, il caso 1 non ha riferimento e ogni scelta non operativa va all'operatore. La regola dei tre casi entra nei runbook dell'assistente e del supervisore. Scartata: una direzione unica per tutti i progetti, che mescola progetti indipendenti (#629).

### 2. L'identità dell'assistente su GitHub

- **(a) Raccomandata.** Un'app sua, installata sui repository dei progetti dell'operatore, con `issues` e `pull_requests` in scrittura e letture solo con un `--perm` esplicito, come l'app del supervisore. Le sue issue e i suoi commenti sono proposte: fidati come provenienza, mai richieste dell'operatore ([AGENTS.md](../../AGENTS.md#contenuti-di-autori-non-fidati)).
- (b) Il login dell'operatore: scartata, confonde le sue decisioni con i testi di un agent, cioè il rischio che #524 ha separato.
- (c) Nessuna scrittura: l'operatore ricopia ogni testo, e resta il collo di bottiglia.

Le decisioni dell'operatore in persona restano distinte come oggi: `/devloop approve` solo da `trusted_users`, i commenti senza intestazione (un agent la mette sempre), i merge riservati con il suo login.

### 3. Gli sblocchi tecnici

L'operatore ha autorizzato il 2026-12-02 `grant-round`, `fix`, `retry` e `resume` su rilievi tecnici verificati; oggi li dà la sessione di root con il suo login.

- **(a) Raccomandata.** Un perimetro chiuso per l'app dell'assistente, come quello del coordinatore: quei quattro comandi, solo su escalation di causa tecnica verificata (strumento caduto, errore transitorio, test rossi anche sulla base), entro i tetti di `[delegations]`, con il motivo nel comando; spento per default. Ogni uso va nel riassunto, con il link.
- (b) L'assistente chiede al supervisore del progetto, che ha già `retry`, `fix` e, con `[delegations] rounds`, `grant-round`: nessun perimetro nuovo, ma non copre le escalation all'operatore. Vale finché (a) non c'è.
- (c) Con il login dell'operatore: scartata (punto 2).

### 4. L'identità sull'host, con un solo host

**Raccomandata:** un utente di sistema dedicato (un parametro nuovo, accanto a quelli dei ruoli), senza root, con un sudoers che ammette solo la lettura e `done` di `to-operator/` di ogni progetto (con `mailbox.sh`) e `devloop status` in lettura; la chiave della sua app nella sua `key_dir`; il suo login della CLI. Niente overlay, chiavi, home o caselle degli altri ruoli. Scartati: l'utente dell'operatore, che ha `sudo` (il problema di oggi), e l'utente di un ruolo di progetto, che è per un insieme di app.

### 5. Più host, quando ci saranno

Il disegno non lo impedisce se l'assistente legge solo attraverso `mailbox.sh` e `devloop status`. Non si costruisce ora:

- **(a) Raccomandata.** Un repository privato di comunicazioni: un relay per host, senza modello, vi pubblica `to-operator/` e un riassunto di stato, e porta nelle caselle locali i messaggi dell'assistente. I ruoli restano sulla casella locale.
- (b) Pull via SSH con un comando forzato: una porta in ingresso e una chiave per ogni host.
- (c) Un assistente per host: l'operatore torna a leggere N riassunti.

### 6. Come l'assistente chiede l'agent dell'host

**Raccomandata:** l'assistente prepara la richiesta (host, progetto, sezione di `ops/host/migrate.md`, stato visto, decisioni da prendere) e la dà all'operatore, che avvia l'agent dell'host con la sua istruzione. L'agent dell'host riparte da `main` e dall'istruzione, mai dal contesto dell'assistente. Scartato: l'assistente che avvia l'agent dell'host, cioè root avviato da una sessione esposta a testi di agent (#597, punto 5).

### 7. I messaggi dell'assistente ai supervisori

**Raccomandata:** un commento con la sua app sull'issue o sulla PR, tracciato (principio 2 dell'ADR 0002) e valido su ogni host; la casella del progetto (`mailbox.sh send`, in sola scrittura) solo per ciò che non va pubblicato (dettagli dell'host, vulnerabilità). Sono informazioni o richieste, mai decisioni dell'operatore: il supervisore le valuta con la regola dei tre casi. Scartato: solo la casella, che non si vede su GitHub e con più host chiede il relay.

### 8. La coda `to-operator/`

**Raccomandata:** la regola di ogni casella, leggi, agisci, poi `done`, mai rimuovere (oggi [ops/README.md](../../ops/README.md#10-coordinatore-facoltativo) ammette la rimozione); la legge l'assistente per l'operatore, e la chiude con `done` dopo averla riportata nel riassunto; l'operatore quando vuole. Una riga nella [tabella dei canali](../devloop/guide.md#notices-to-the-operator) della guida. Scartato: l'assistente che legge senza `done`, che lascia all'operatore lo stesso lavoro.

### 9. La sessione dell'assistente

- **(a) Raccomandata.** La avvia l'operatore quando vuole un riassunto, come l'agent dell'host. L'urgente non dipende da lei: arriva già con `devloop notify` e le menzioni.
- (b) Sempre accesa con la sua sveglia: chiede sentinella, battiti e watchdog, l'apparato che il punto 10 limita.

**Memoria:** lo stato su GitHub e `done/` di `to-operator/`, più un file di note nella sua home, riscritto (non accodato) a fine sessione: decisioni in attesa, richieste aperte, data dell'ultimo riassunto.

### 10. Un obiettivo di throughput

**Raccomandato:** almeno metà delle PR mergiate in 7 giorni sul ciclo che serve ogni progetto, come indicatore del riassunto, non come blocco. **L'apparato nuovo** intorno ai ruoli entra solo per un incidente reale, citato nell'issue con il conto dei passi sull'host che porta.

### 11. Come l'assistente scrive issue e prepara decisioni

Nel suo runbook (spunti da [mattpocock/skills](https://github.com/mattpocock/skills), MIT, senza copiarne il testo):

- **Issue come contratto di comportamento:** comportamento attuale e voluto, criteri di accettazione verificabili, fuori perimetro; il comportamento, non la procedura, con pochi riferimenti file:riga.
- **Prima di aprire un'issue:** il lavoro non è già fatto o in corso, e l'idea non è già scartata. **Raccomandato** come registro: una label sulle issue chiuse come scartate o rinviate, con il motivo nel commento di chiusura. Scartata: una pagina, che cresce (ADR 0009).
- **Le domande all'operatore come frontiera:** solo decisioni con i presupposti già presi, numerate, ciascuna con la risposta raccomandata, in modo che «sì» la accetti. Le questioni operative non entrano.
- **Misura e retrospettiva**, ogni settimana: round per PR, escalation, tempo al merge, quota del punto 10. Un rilievo che ritorna diventa un controllo deterministico o una regola di `AGENTS.md`, non solo un'istruzione ai reviewer.

## 3. Piano

Poche issue, dopo l'approvazione, che citano questo ADR su `main`:

1. **Il runbook dell'assistente** (punti 1c, 3, 6-11) e la regola dei tre casi nel runbook del supervisore. Passo sull'host: nessuno.
2. **La coda `to-operator/` e i canali**: la regola in `ops/README.md` e la riga nella guida (punto 8). Passo sull'host: nessuno.
3. **L'avvio e l'utente** dell'assistente (punto 4, 9): l'avvio come per l'agent dell'host, l'utente, il sudoers, `mailbox.sh` che ammette `done` di `to-operator/` a quell'utente. Passo sull'host: una sezione nuova di `ops/host/migrate.md`; l'app la crea l'operatore.
4. **Le deleghe nel codice**: il merge delegato esteso e le decisioni degli ADR ai reviewer (punto 1b), l'autorizzazione al supervisore (punto 1), il perimetro dell'assistente (punto 3). Passo sull'host: la chiave dell'assistente nell'overlay, in una sezione di `ops/host/migrate.md`.
5. **La dismissione del coordinatore** (punto 1), dopo la 4. Passo sull'host: `role disable` prima, poi una sezione di `ops/host/migrate.md`.
6. **Il runbook dell'agent dell'host**: niente più lavoro da assistente, le richieste arrivano dall'operatore (punto 6). Passo sull'host: nessuno.

Le issue 1, 2 e 6 sono indipendenti; la 3 precede la 4.

## 4. Contesto

Delle 36 PR mergiate dal 2026-11-30 al 2026-12-03 circa 16 (45%) erano apparato intorno ai ruoli, circa 10 (28%) ADR e documentazione, circa 8 (22%) il ciclo che serve ogni progetto. Ogni PR dell'apparato porta un passo sull'host: dieci in sospeso il 2026-12-03.

Lo stesso giorno:

- il coordinatore era fermo da due giorni, senza calo del throughput: il supervisore lo ha coperto;
- `to-operator/` aveva 26 messaggi non letti in due giorni, la casella del coordinatore 13;
- la sessione dell'agent dell'host faceva da assistente dell'operatore, un lavoro che nessun documento definisce e che contraddice il suo [runbook](../devloop/roles/host.md#channel-watching-and-startup), da root, la sessione più esposta ai testi di ruoli e agent;
- `to-operator/` non ha una regola per chi la legge, e la guida non la nomina fra i canali.

## Precedenti

- [ADR 0002](0002-ruoli-e-responsabilita.md): ruoli, coordinatore e agent dell'host, che questo ADR modifica.
- [ADR 0005](0005-deleghe-e-ruoli-degli-agent.md): deleghe al supervisore e loro tetti.
- [ADR 0009, sezione 4.6](0009-documentazione-audit-e-limiti-di-crescita.md#46-quando-serve-un-adr-e-comè-fatto): forma e limite di questo ADR.
- #604 (direzione), #607 (autorizzazione), #751 (assetto senza coordinatore), #753 (`role disable`).
