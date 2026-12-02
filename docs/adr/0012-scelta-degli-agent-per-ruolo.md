# ADR 0012: scelta degli agent per ruolo, un modello unico per implementer e reviewer

- **Stato:** proposto.
- **Fase:** design (#793). Nessuna modifica al codice.
- **Data:** 2026-12-02.
- **Base verificata:** `main` al commit e93b8d0.

## Contesto

Scegliere **chi** fa un lavoro passa oggi da meccanismi diversi, senza un modello comune:

| Cosa si sceglie | Per un'issue o una PR | Default del progetto | Cambio del default |
|---|---|---|---|
| Implementer | label `impl:<kind>` ([ADR 0005](0005-deleghe-e-ruoli-degli-agent.md#selezione-dellagent), D7, #407), label d'area di `[roles.implementers]` | `roles.implementer` | overlay e riavvio |
| Reviewer | nessun modo (#784 propone `/devloop reviewers set\|clear`) | `roles.reviewers` e `[review_policy]` | overlay e riavvio; i round aperti tengono i loro reviewer |
| Livello di review | label `reviews:2` (e `reviews:0`) | `[review_policy]` | overlay e riavvio |
| Supervisore, coordinatore, agent dell'host | — | `[roles.supervisor]`, `[roles.coordinator]` | comando dell'host `devloop role switch` (#753) |

Le conseguenze, viste il 2026-12-02 (#793):

- **Asimmetria.** L'implementer si sceglie con una label, i reviewer (secondo #784) con un comando: due modi per la stessa idea.
- **Nessuna label per il default.** Esiste `impl:agy`, non `impl:claude`: non si può dire «questa issue la fa l'implementer di default, anche se il default cambia».
- **Una label di un implementer non configurato** (`impl:codex` senza `codex-implementer`) manda l'issue all'operatore come `configuration` solo alla presa in carico; un agent appena aggiunto non ha la sua label finché qualcuno non la crea a mano.
- **Il default non si cambia a runtime.** Spostare il lavoro su un altro implementer o un altro reviewer richiede l'overlay e un riavvio, che aspetta la fine del turno in corso.
- **Vincoli nascosti.** Un `codex-implementer` è rifiutato finché codex fa il controllo di prontezza (`preflight`): la regola c'è, ma nessuna pagina la mostra accanto alla scelta.

Le indicazioni dell'operatore nell'issue (2026-12-02): simmetria fra implementer e reviewer; label visibili nelle liste e comandi flessibili, da valutare insieme; una label anche per il default; un comando `/devloop` per cambiare il default a runtime, senza overlay né riavvio; la documentazione aggiornata nella stessa serie di PR.

Questo ADR **propone, con alternative e raccomandazioni, e non decide.** Non modifica codice né altri documenti, salvo l'indice degli ADR. I criteri con cui il supervisore sceglie un agent per un lavoro restano ai runbook ([supervisore](../devloop/roles/supervisor.md)).

## Metodo

- Ogni affermazione sullo stato attuale cita il codice nella forma file:riga, al commit e93b8d0, o la sezione della documentazione su `main`.
- Il testo di #784 non è stato riletto su GitHub: vale la sua descrizione nel corpo di #793 (`/devloop reviewers set|clear`, scelta per round, sorte dei rilievi aperti di un reviewer escluso).
- Nessun dettaglio dell'host reale ([AGENTS.md](../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici)). I nomi nuovi (comandi, label, file dello `state_dir`, marker) sono provvisori: l'attuazione può cambiarli, non il loro significato.
- Valgono le decisioni degli ADR in vigore, in particolare D6, D7 e D8 dell'[ADR 0005](0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore): esclusione per agent effettivo, mai per chiave; selezione dell'implementer con label, mappa per area e default; quorum e fornitori.

## 1. I meccanismi di oggi

### 1.1 Implementer

- **La label.** `IMPLEMENTER_LABEL = 'impl:'` (devloop/config.py:563-565): `impl:<kind>` sceglie la chiave `<kind>-implementer`. Le label sono per **tipo** di agent, non per chiave.
- **La scelta.** `implementer_choice` (devloop/planning.py:439-480): la label `impl:` prevale, poi le label d'area di `[roles.implementers]` (devloop/config.py:1872-1892), poi `roles.implementer`. Due label `impl:`, una label di un implementer non configurato, o aree che portano a implementer diversi sono un problema per l'operatore.
- **Chi può metterla.** Una label conta solo finché l'issue la ha, e se il suo ultimo evento `labeled` viene da uno degli `admitters` (`label_admitters`, devloop/dispatcher.py:1000-1008): gli utenti fidati, e il supervisore sulle issue degli utenti fidati e delle app di devloop. Le label di implementer e di dipendenza del coordinatore non contano mai ([guida, «Labels from the supervisor»](../devloop/guide.md#labels-from-the-supervisor)).
- **Quando vale.** Alla presa in carico (devloop/dispatch_actions.py:675-701): la chiave scelta va nel record `request` del registro e nel marker della PR, e una label cambiata dopo non cambia l'implementer della PR aperta. Lì si controlla anche che l'implementer non sia lo stesso agent del `preflight` (devloop/dispatch_actions.py:679-682); ogni problema manda l'issue all'operatore come `configuration` (devloop/dispatch_actions.py:683-686).
- **All'avvio.** Le chiavi selezionabili sono il default, quelle della mappa per area e ogni `<kind>-implementer` configurato (devloop/config.py:2126-2128); il `preflight` non può essere una di esse (devloop/config.py:2141-2142).
- **Le label non le crea nessuno.** `devloop setup` crea le label `agent:*`, di priorità e di livello (`ensure_labels`, devloop/dispatcher.py:4947-4963): nessuna `impl:`.

### 1.2 Reviewer e livello

- **Il pool.** `roles.reviewers` (o `roles.reviewer`, un pool di uno), con chiavi da reviewer, senza ripetizioni e senza le chiavi che possono implementare (`_reviewer_pool`, devloop/config.py:1929-1950).
- **La scelta per PR.** `_select` (devloop/dispatch_merge.py:746-791): al livello 1 il reviewer registrato nella PR, poi il primo del pool, mai lo stesso agent dell'implementer; al livello 2 la prima coppia del pool, nell'ordine della configurazione, distinta e indipendente da tutti gli autori della PR (implementer, fixer, chi ha risolto conflitti). Con `provider_quorum` sceglie `_select_by_provider` (#409, [reference](../devloop/reference.md#reviewers-by-provider-and-the-third-reviewer)).
- **La ricevuta.** I reviewer richiesti e i loro profili sono campi vincolanti della ricevuta (`BINDING`, devloop/policy.py:68); il pool configurato, con modelli, argomenti, riserve e fornitori, entra nella versione della policy (devloop/policy.py:142-162), quindi cambiarlo invalida le approvazioni ([reference, «Review level and policy receipt»](../devloop/reference.md#review-level-and-policy-receipt)).
- **Nessuna scelta per una PR.** Non c'è label né comando che scelga o escluda un reviewer su una PR; un round aperto tiene i reviewer della sua ricevuta (`_round_reviewers`, devloop/dispatch_merge.py:879-886).
- **Il livello** si sceglie con le label `reviews:2` e `reviews:0` (devloop/policy.py:87, :104) di un utente fidato. Non sceglie un agent: sceglie quanti.
- **Gli altri revisori.** `review_policy.advisory_reviewer` (#369) e `review_policy.findings_reviewer` (#416) sono un agent ciascuno, fuori dalla versione della policy ([reference, «Findings-only reviewer»](../devloop/reference.md#findings-only-reviewer)); il `conclave` (#141) è una terna fissa (devloop/config.py:1956-1974).

### 1.3 Supervisore, coordinatore, agent dell'host

Sono sessioni di utenti di sistema, non turni di devloop. Si cambiano con un comando dell'host, `devloop role switch <ruolo> --cli … --model …` (#753): controlla la CLI per l'utente del ruolo, cambia l'overlay con una copia, riavvia il servizio, chiude e riapre la sessione ([ops/README.md, «Il cambio di CLI dei ruoli»](../../ops/README.md#il-cambio-di-cli-dei-ruoli-753); [guida, «Role setups of a project»](../devloop/guide.md#role-setups-of-a-project)).

### 1.4 Il cambio del default

- `roles`, `preflight`, `conclave` e `review_policy` sono chiavi di fiducia (`TRUST_KEYS`, devloop/config.py:2772-2775): un loro cambio si registra nel journal all'avvio.
- `devloop run` rilegge a ogni tick solo `LIVE_KEYS` (devloop/config.py:2825): i ruoli no. Ogni cambio di agent passa dall'overlay e da un riavvio.
- **Un precedente di comando di progetto:** `/devloop capacity` (#412), scritto sull'issue del riassunto giornaliero (`[report] issue`), cambia per un periodo `max_open_prs` o `max_parked_prs` senza toccare la configurazione; il dispatcher risponde con un record `supervision` ([guida, «Temporary capacity limits»](../devloop/guide.md#temporary-capacity-limits)).

## 2. Il modello proposto

Per ogni ruolo che devloop esegue in un turno, tre livelli, sempre nello stesso ordine:

1. **Gli agent ammessi** al ruolo: la configurazione, come oggi (`[agents.*]`, `roles.*`, `preflight`, `[review_policy]`). Li decide solo l'operatore, nell'overlay o nel file di progetto, con un riavvio. Nessuno dei livelli sotto li allarga.
2. **Il default del progetto:** quello configurato, oppure un **default a runtime** scelto fra gli ammessi con un comando `/devloop` (sezione 3.4), registrato nello stato durevole dello `state_dir`.
3. **La scelta per un'issue o una PR,** con un comando o una label (sezioni 3.1 e 3.2), fra gli ammessi.

Precedenza: la scelta per l'issue o la PR, poi (per l'implementer) la mappa per area, poi il default a runtime, poi quello configurato. Ogni scelta passa, **quando la si fa**, gli stessi controlli dei vincoli che oggi valgono alla presa in carico o al round (sezione 3.7), e di nuovo quando si applica.

| Ruolo | Ammessi (configurazione) | Default a runtime | Scelta per issue o PR |
|---|---|---|---|
| Implementer | `roles.implementer`, `[roles.implementers]`, ogni `<kind>-implementer` | sì | sì: issue, e PR per i fix (D9) |
| Reviewer | `roles.reviewers` | sì: sottoinsieme e ordine del pool | sì: issue (portata nella PR) e PR, per round |
| Livello di review | `[review_policy]` | no | sì, come oggi: `reviews:2`, `reviews:0` |
| Preflight, revisore consultivo, revisore dei soli rilievi, conclave | `preflight`, `review_policy.advisory_reviewer`, `review_policy.findings_reviewer`, `conclave` | da decidere (D11) | no |
| Supervisore, coordinatore, agent dell'host | `[roles.supervisor]`, `[roles.coordinator]`, sessione dell'host | no: `devloop role switch` resta il modo | no |

Supervisore, coordinatore e agent dell'host restano fuori dai comandi `/devloop`: cambiarli vuol dire chiudere e aprire una sessione di un utente di sistema, con una CLI che deve essere pronta per quell'utente, cosa che solo un comando dell'host può controllare. La guida li mostra comunque nella stessa tabella (sezione 3.8), con il loro comando.

## 3. I punti da decidere

### 3.1 La forma della scelta per un'issue o una PR (D1)

- **(a) Solo label.** Visibili nelle liste e filtrabili (`label:impl:codex`); ma una label deve esistere prima di usarla, non porta un motivo, e chi la toglie non lascia traccia nel thread.
- **(b) Solo comandi.** Flessibili, con un motivo, funzionano con un agent appena configurato; ma la scelta non si vede nelle liste, e le label `impl:` di oggi andrebbero migrate.
- **(c) Entrambi, con una sola fonte di verità.** Il **marker del dispatcher** è la scelta; comando e label sono due modi di chiederla:
  - un comando `/devloop agent …` (sezione 3.2) di chi può scegliere (sezione 3.6) è validato al tick successivo; se passa, il dispatcher scrive un record `agent-choice` sull'issue o sulla PR (ruolo, chiavi, chi, quando, motivo, fonte `command`) e **proietta** la scelta nelle label: aggiunge quella dell'agent scelto e toglie le altre dello stesso ruolo;
  - una label `impl:<kind>` o `rev:<kind>` messa a mano da chi può scegliere vale come lo stesso comando, senza motivo (fonte `label`): il dispatcher la valida e scrive il record allo stesso modo;
  - una scelta rifiutata (agent non ammesso, vincolo violato, autore senza titolo) ha una risposta con il motivo e non cambia il record; una label rifiutata il dispatcher la toglie, così le label mostrano sempre il record;
  - **conflitti:** vale l'evento più recente fra comandi e label (ora del commento o del `labeled`), e il dispatcher toglie le altre label dello stesso ruolo dicendolo nella risposta. Una label di chi può scegliere tolta a mano vale come `/devloop agent <ruolo> default`; una tolta da chi non può scegliere, il dispatcher la rimette;
  - **`devloop status`** mostra per ogni issue pronta e PR aperta l'implementer e i reviewer effettivi con la fonte (`command`, `label`, `area`, `runtime default`, `default`), e una riga per ogni label senza record o record senza label;
  - **migrazione:** le label `impl:` delle issue aperte al primo avvio valgono come scelte con fonte `label`, alle regole di oggi.

**Raccomandazione: (c).** Tiene la visibilità delle label e la flessibilità dei comandi; il record del dispatcher, scritto dalla sua identità, è l'unico che il dispatcher legge per decidere, come per gli altri marker ([protocollo](../devloop/protocol.md)). (a) lascia l'asimmetria con un agent nuovo; (b) toglie la vista nelle liste, che l'operatore ha chiesto.

### 3.2 La grammatica, comune ai ruoli (D2, D3)

**Il comando (D2).**

- (a) Un comando per ruolo: `/devloop implementer <agent> [motivo]`, `/devloop reviewers set|clear <agent…>` (#784).
- (b) Una forma unica: `/devloop agent <ruolo> <valore> [motivo]`, con `<ruolo>` fra `implementer` e `reviewers` (e quelli che D11 ammette), `<valore>` un agent, una lista separata da virgole senza spazi (`codex,claude`), oppure `default`, che toglie la scelta e torna al default del progetto. Il motivo continua anche nelle righe sotto.
- (c) Entrambe, con (a) come alias di (b).

**Raccomandazione: (b).** Una sola regola da ricordare e da documentare, la stessa per il default a runtime (sezione 3.4); `default` copre il `clear` di #784. `<valore>` è il **tipo** di agent (`codex`), che vale per la chiave `<kind>-<ruolo>`; la chiave intera (`codex-implementer`) è accettata come sinonimo. Una chiave che non segue `<kind>-<ruolo>` (per esempio `claude-findings`) non si sceglie per issue.

**Le label (D3).**

- Per tipo (`impl:codex`) o per chiave (`impl:codex-implementer`). **Raccomandazione: per tipo**, come oggi: con le chiavi per ruolo ([reference](../devloop/reference.md#the-implementer-app-and-the-keys-by-role)) un tipo identifica una sola chiave per ruolo, e le label restano corte nelle liste.
- I nomi dei reviewer: (a) `rev:<kind>`; (b) `review:<kind>`; (c) `reviewer:<kind>`. **Raccomandazione: (a) `rev:<kind>`**, corta come `impl:` e non confondibile con il livello `reviews:2`, da cui (b) differisce di una lettera. `impl:` resta com'è, senza migrazione.
- Più label `rev:` su una PR sono **un sottoinsieme ammesso**, nell'ordine del pool; il livello decide quanti ne servono (uno o due). Una scelta che lascia meno reviewer idonei di quanti il livello ne chiede è rifiutata subito (sezione 3.7).

### 3.3 Le label degli agent configurati (D4)

- (a) `devloop setup` crea, con `ensure_labels`, una label per ogni agent ammesso di ogni ruolo selezionabile, compresa quella del default (`impl:claude` oggi), con la descrizione dell'agent e del ruolo; `devloop status` avvisa delle label che mancano.
- (b) Il dispatcher le crea all'avvio di `tick` e `run`.
- (c) Nessuna creazione in anticipo: la proiezione del comando (sezione 3.1) crea la label la prima volta che serve.

**Raccomandazione: (a) e (c) insieme.** `setup` è già il comando che crea le label ([guida, «Usage»](../devloop/guide.md#usage)), e (c) copre un agent aggiunto dopo, senza passi a mano: un comando su un agent appena configurato funziona subito e crea la sua label. (b) scrive su GitHub a ogni avvio anche quando nulla è cambiato.

**Un agent tolto dalla configurazione.** La sua label **resta** nel repository: devloop non cancella label, che sono storia visibile (come le `tracking`, [guida](../devloop/guide.md#tracking-issues-in-use)); `setup` ne aggiorna la descrizione («agent non configurato»). Le issue e le PR aperte la cui scelta nomina quell'agent:

- `devloop status` le elenca, con una riga per ciascuna;
- alla presa in carico o al round, come oggi, la scelta non si applica e l'issue va all'operatore come `configuration`, con il motivo;
- un default a runtime che nomina quell'agent decade al riavvio (sezione 3.4).

### 3.4 Il default a runtime (D5, D6, D7)

**Dove si scrive il comando (D5).**

- (a) Un'issue fissa del progetto: quella del riassunto giornaliero (`[report] issue`), come `/devloop capacity`, con `/devloop agent <ruolo> <valore> [motivo]` (`default` torna a quello configurato). Senza `[report] issue` il comando non c'è.
- (b) Un comando dell'host, `devloop agent default <ruolo> <valore>`, come `devloop role switch`.
- (c) Entrambi, sullo stesso stato.

**Raccomandazione: (a).** È la richiesta dell'operatore (un comando `/devloop`); resta tracciato su GitHub con chi e perché; non serve l'accesso all'host; il precedente di `capacity` ne dà già lettura, risposta e regole. La stessa grammatica di 3.2: lo stesso comando, sull'issue fissa, vale per il progetto; su un'altra issue o PR vale per quella.

**Dove si registra.** Nello stato durevole dello `state_dir` (un file, per esempio `agent-defaults.json`, scritto in modo atomico come gli altri stati del dispatcher), con il valore, chi, quando, il commento che lo ha chiesto e **il default configurato che sostituisce**. Mai l'overlay: l'overlay resta dell'operatore e cambia solo con un riavvio. Il dispatcher lo legge a ogni tick, come `LIVE_KEYS`; la risposta sull'issue è un record del dispatcher, e il journal registra ogni cambio, come un cambio di chiave di fiducia.

**Al riavvio, con l'overlay (D6).**

- (a) Il default a runtime vale finché qualcuno non lo toglie, qualunque cosa dica l'overlay.
- (b) Decade quando il default configurato del ruolo non è più quello che sostituiva, o quando nomina un agent non più ammesso: la decisione più recente dell'operatore, nell'overlay, prevale. Il dispatcher lo dice nel log, nel journal e con un commento sull'issue fissa.
- (c) Decade a ogni riavvio.

**Raccomandazione: (b).** (a) nasconde una configurazione che l'operatore ha appena cambiato; (c) perde la scelta a ogni aggiornamento della copia fissata, che non è una decisione.

**La versione della policy e le approvazioni aperte (D7).**

- L'implementer non entra nella versione: cambiarlo non tocca nessuna approvazione, e le PR aperte tengono il loro (sezione 3.5).
- Per i reviewer: (a) la scelta a runtime, del progetto o della PR, entra nella versione, e ogni cambio invalida le approvazioni di tutte le PR aperte; (b) la versione resta quella degli **ammessi** (il pool configurato, come oggi); la scelta decide solo chi lavora nei round successivi, e la ricevuta di ogni round lega già i reviewer e i loro profili (`BINDING`, devloop/policy.py:68). Le approvazioni già date restano valide, perché vengono da reviewer che la policy ammette e la ricevuta le lega a chi le ha date.

**Raccomandazione: (b).** La garanzia di (a) c'è già nella ricevuta di ogni round, che resta immutata; (a) farebbe ripartire le review di ogni PR aperta per un cambio che non tocca nessuna regola. L'aggiunta o la rimozione di un agent dal pool resta un cambio di configurazione e quindi della versione, come oggi.

### 3.5 Quando la scelta vale (D9, D10)

- **Implementer di un'issue:** fissato alla presa in carico, come oggi; una scelta successiva non tocca la PR.
- **Implementer di una PR aperta (D9).** I round di correzione e le sync oggi li fa l'agent configurato sotto la chiave dell'implementer della PR.
  - (a) Mai: per cambiarlo si chiude la PR e l'issue riparte.
  - (b) Con `/devloop agent implementer <agent> <motivo>` sulla PR, solo dell'operatore, dal prossimo fix o sync, mai durante un turno. Il marker della PR registra il cambio; la selezione dei reviewer conta già tutti gli autori della PR (`_authors`, devloop/dispatch_merge.py:782), quindi i round dopo escludono il nuovo e il vecchio implementer.
  - (c) Come (b), anche per il supervisore.
  - **Raccomandazione: (b).** Copre il caso reale (un implementer senza quota con una PR a metà) senza buttare il lavoro; l'indipendenza dei reviewer resta per costruzione.
- **Reviewer:** per round, come propone #784. La scelta vale dal prossimo round; il round aperto tiene la sua ricevuta. Una scelta sull'issue passa alla PR alla sua apertura, nel marker.
- **I rilievi aperti di un reviewer escluso (D10).**
  - (a) Restano aperti, il fix li riceve come ogni altro rilievo aperto, e li chiude il quorum dei round successivi quando tutti i suoi reviewer li valutano `resolved` o `withdrawn`. È la regola che oggi vale solo per i rilievi del revisore dei soli rilievi (`_quorum_closures`, devloop/review.py:290-320), estesa ai rilievi di un reviewer escluso: oggi un rilievo lo chiude il suo autore.
  - (b) Si chiudono con l'esclusione.
  - (c) Restano aperti e solo l'operatore li chiude.
  - **Raccomandazione: (a).** Nessun rilievo si chiude perché chi l'ha scritto non lavora più sulla PR: sarebbe un modo di togliere un rilievo scomodo cambiando reviewer. (c) ferma la PR su ogni esclusione.

### 3.6 Fiducia (D8)

Oggi chi può mettere una label cambia secondo la label: priorità, utenti fidati, supervisore e coordinatore; implementer, utenti fidati e supervisore; dipendenze, non il coordinatore ([guida](../devloop/guide.md#labels-from-the-supervisor)). La scelta di un agent tocca la policy di fiducia (ADR 0005), quindi resta una decisione dell'operatore.

- (a) **Come oggi, esteso in modo simmetrico:** la scelta per un'issue (implementer, reviewer) dagli utenti fidati e dal supervisore, sulle issue dove le sue label contano (`label_admitters`); la scelta dei reviewer su una PR, il cambio di implementer di una PR aperta e il default a runtime solo dagli utenti fidati. Il coordinatore mai.
- (b) Solo gli utenti fidati, per tutto: anche la label `impl:` del supervisore smette di contare (cambia D7 dell'ADR 0005).
- (c) Come (a), più il default a runtime al supervisore con una delega (`[delegations] agents`, spenta per default), con durata massima e tetto giornaliero come `capacity`.

**Raccomandazione: (a).** Non toglie nulla di quanto D7 dell'ADR 0005 ha già concesso, e tiene all'operatore le scelte che cambiano chi giudica il lavoro (i reviewer di una PR) o tutto il progetto. (c) si può aggiungere dopo, con una sua issue, quando i runbook del supervisore ne avranno i criteri. Un comando di chi non può scegliere è ignorato e scritto nel log, come oggi per `capacity`; un autore non fidato non può mettere label.

### 3.7 I vincoli visibili

Una scelta è **rifiutata subito**, con il motivo nella risposta, se viola uno di questi vincoli; oggi alcuni si scoprono solo alla presa in carico:

| Vincolo | Dove è oggi | Per |
|---|---|---|
| La chiave serve il ruolo (`<kind>-<ruolo>`, o senza ruolo) | `_check_role`, all'avvio | tutti |
| L'agent è configurato | `implementer_choice` (devloop/planning.py:461-462), alla presa in carico | tutti |
| L'implementer non è lo stesso agent del `preflight` | devloop/dispatch_actions.py:679-682, alla presa in carico | implementer |
| Un reviewer non è lo stesso agent di un autore della PR | `_select` (devloop/dispatch_merge.py:771-773), al round | reviewer, e implementer di una PR aperta |
| Al livello 2, due reviewer distinti e indipendenti da ogni autore | devloop/dispatch_merge.py:785-791 | reviewer |
| Con `provider_quorum`, almeno un reviewer di un altro fornitore | `_select_by_provider` | reviewer |
| Con `fallback_provider_ban`, nessuna riserva di un reviewer sul fornitore di un autore | all'avvio e al turno ([reference](../devloop/reference.md#no-fallback-on-the-authors-provider)) | reviewer, implementer |
| Un agent che firma con un'app di ruolo non fa review | `signs_for_role` in `_select` | reviewer |

- **Un'unica funzione** valuta i vincoli per una scelta, con gli stessi dati che userà la presa in carico o il round; il comando, la label, il default a runtime, la presa in carico e la selezione dei reviewer la chiamano tutti.
- **Il controllo subito non sostituisce quello all'uso.** Alcuni dati cambiano dopo la scelta: gli autori di una PR (un fix, una sync), la memoria dei modelli non disponibili, la configurazione dopo un riavvio. Alla presa in carico e al round i controlli di oggi restano, con l'esito di oggi (`configuration` all'operatore).
- **Un default a runtime** che violerebbe un vincolo di avvio (per esempio un implementer uguale al `preflight`) è rifiutato come lo sarebbe nell'overlay.
- La guida mostra i vincoli accanto alla scelta, nella tabella della sezione 3.8.

### 3.8 Il piano

Le issue di attuazione, in ordine; ciascuna cita la sezione di questo ADR su `main` e aggiorna i documenti indicati nella stessa PR.

| Passo | Issue | Contenuto | Documenti |
|---|---|---|---|
| P12-1 | nuova | La funzione unica dei vincoli (3.7), usata alla presa in carico e al round al posto dei controlli sparsi, senza cambiare il comportamento; `devloop status` con l'implementer e i reviewer effettivi e la loro fonte (3.1) | [guida](../devloop/guide.md), sezione nuova «Choose who works on an issue or a PR», che sostituisce «Choosing the implementer», con la tabella unica dei ruoli; [reference](../devloop/reference.md) (`devloop status`) |
| P12-2 | nuova | Il comando `/devloop agent implementer` su un'issue, il record `agent-choice` e la proiezione nelle label `impl:`, i conflitti, la migrazione delle label di oggi (3.1, 3.2, 3.6) | guida, sezione nuova; [protocollo](../devloop/protocol.md) (il record e lo schema); reference (i testi delle risposte) |
| P12-3 | #784, riscritta secondo questo ADR | I reviewer per issue e per PR: `/devloop agent reviewers`, label `rev:<kind>`, scelta per round, rilievi aperti di un reviewer escluso (3.2, 3.5, D7, D10) | guida, sezione nuova e [«When the second reviewer starts»](../devloop/guide.md#when-the-second-reviewer-starts); reference, [«Review level and policy receipt»](../devloop/reference.md#review-level-and-policy-receipt) e [«Level 2: two independent reviewers»](../devloop/reference.md#level-2-two-independent-reviewers); protocollo |
| P12-4 | nuova | Le label degli agent ammessi in `devloop setup` e create alla prima proiezione; le label e le scelte di agent non più configurati in `devloop status` (3.3) | guida, «Usage» e sezione nuova; reference |
| P12-5 | nuova | Il default a runtime sull'issue del riassunto: comando, stato nello `state_dir`, regola al riavvio, journal (3.4, D5, D6) | guida, sezione nuova e [«Daily summary»](../devloop/guide.md#daily-summary); reference (il file dello `state_dir` e la sua pulizia); protocollo (il record di risposta); [runbook del supervisore](../devloop/roles/supervisor.md) (il comando c'è, non è suo) |
| P12-6 | nuova, dopo P12-2 | Il cambio di implementer di una PR aperta (3.5, D9) | guida, sezione nuova e [«Fix requested by the operator or the supervisor»](../devloop/guide.md#fix-requested-by-the-operator-or-the-supervisor); protocollo (il marker della PR) |
| P12-7 | nuova, solo se D11 è (b) | Il default a runtime per `preflight`, revisore consultivo e revisore dei soli rilievi | guida, [«Readiness check before implementation»](../devloop/guide.md#readiness-check-before-implementation) e sezione nuova; reference |

- **#784** non si attua nella sua forma di oggi (`/devloop reviewers set|clear`): diventa P12-3, con la grammatica e le regole decise qui. L'operatore ne aggiorna il testo, o la chiude a favore di una nuova che citi questo ADR.
- **La tabella della guida** («Choose who works on an issue or a PR») ha una riga per ruolo, compresi supervisore, coordinatore e agent dell'host con `devloop role switch`, e le colonne: agent ammessi (chiave di configurazione), scelta per issue o PR (comando e label), default a runtime (comando), chi può scegliere, quando vale, vincoli. Nasce con P12-1 e ogni passo successivo ne aggiorna la sua riga.
- I runbook del [supervisore](../devloop/roles/supervisor.md) e del [coordinatore](../devloop/roles/coordinator.md) si aggiornano nel passo che cambia ciò che possono fare (P12-2 per la label e il comando dell'implementer, P12-3 per i reviewer).
- Nessun passo richiede un passo dell'host salvo, se l'attuazione lo sceglie, una chiave nuova dell'overlay (P12-7 o la delega di D8 (c)): in quel caso la sua PR lo dichiara con una sezione di `ops/host/migrate.md`.

## 4. Decisioni riservate all'operatore

Nessuna è presa da questo documento. Le raccomandazioni sono quelle delle sezioni sopra.

- **D0. Approvazione di questo ADR,** con il merge della sua PR.
- **D1. La forma della scelta per un'issue o una PR** (3.1).
  - Alternative: (a) solo label; (b) solo comandi; (c) entrambi, con il record del dispatcher come unica fonte di verità e le label come sua proiezione.
  - Raccomandazione: **(c)**.
- **D2. La grammatica dei comandi** (3.2).
  - Alternative: (a) un comando per ruolo (`/devloop implementer`, `/devloop reviewers set|clear`); (b) la forma unica `/devloop agent <ruolo> <valore> [motivo]`, con `default` per tornare al default; (c) entrambe.
  - Raccomandazione: **(b)**, con il valore per tipo di agent e la chiave intera come sinonimo.
- **D3. I nomi delle label** (3.2).
  - Alternative: per tipo o per chiave; per i reviewer (a) `rev:<kind>`, (b) `review:<kind>`, (c) `reviewer:<kind>`.
  - Raccomandazione: **per tipo; `impl:<kind>` invariata e `rev:<kind>` (a)** per i reviewer.
- **D4. Le label degli agent configurati** (3.3).
  - Alternative: (a) create da `devloop setup`; (b) create all'avvio; (c) create alla prima proiezione.
  - Raccomandazione: **(a) e (c)**; la label di un agent tolto resta, con la descrizione aggiornata, e devloop non la cancella.
- **D5. Dove si cambia il default a runtime** (3.4).
  - Alternative: (a) comando `/devloop agent` sull'issue del riassunto (`[report] issue`); (b) comando dell'host; (c) entrambi.
  - Raccomandazione: **(a)**, con lo stato nello `state_dir`, mai nell'overlay.
- **D6. Il default a runtime al riavvio** (3.4).
  - Alternative: (a) vale finché non lo si toglie; (b) decade se il default configurato cambia o se l'agent non è più ammesso; (c) decade a ogni riavvio.
  - Raccomandazione: **(b)**.
- **D7. La versione della policy** (3.4).
  - Alternative: (a) la scelta dei reviewer entra nella versione e invalida le approvazioni aperte; (b) la versione resta quella del pool ammesso, e la ricevuta di ogni round lega i reviewer che hanno lavorato.
  - Raccomandazione: **(b)**.
- **D8. Chi può scegliere** (3.6).
  - Alternative: (a) per issue utenti fidati e supervisore (come D7 dell'ADR 0005), per PR e default a runtime solo utenti fidati, il coordinatore mai; (b) solo utenti fidati per tutto; (c) come (a), più il default a runtime al supervisore con una delega spenta per default.
  - Raccomandazione: **(a)**; (c) eventualmente in seguito, con una sua issue.
- **D9. L'implementer di una PR aperta** (3.5).
  - Alternative: (a) mai; (b) con un comando dell'operatore sulla PR, dal prossimo fix o sync; (c) come (b), anche il supervisore.
  - Raccomandazione: **(b)**.
- **D10. I rilievi aperti di un reviewer escluso** (3.5).
  - Alternative: (a) restano aperti e li chiude il quorum; (b) si chiudono con l'esclusione; (c) restano aperti e li chiude solo l'operatore.
  - Raccomandazione: **(a)**.
- **D11. I ruoli con un default a runtime** (sezione 2).
  - Alternative: (a) solo implementer e reviewer; (b) anche `preflight`, revisore consultivo e revisore dei soli rilievi; (c) anche il conclave.
  - Raccomandazione: **(a)** nel primo passo. Gli altri cambiano di rado, e per loro l'overlay con un riavvio resta proporzionato; (b) diventa P12-7 se l'operatore lo vuole. Supervisore, coordinatore e agent dell'host restano in ogni caso a `devloop role switch`.

Restano valide tutte le decisioni riservate degli ADR in vigore.

## Precedenti

- [ADR 0002](0002-ruoli-e-responsabilita.md): ruoli e responsabilità.
- [ADR 0005](0005-deleghe-e-ruoli-degli-agent.md): D6 (esclusione per agent effettivo), D7 (selezione dell'implementer), D8 (quorum e fornitori), P5-3, P5-5, P5-6, P5-8 (`capacity`).
- [ADR 0010](0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md): modello ed effort secondo il lavoro, una scelta dentro l'agent, non fra agent.
- #178 e #595: le label del supervisore e del coordinatore; #407: chiavi per ruolo e label `impl:`; #409, #410: fornitori; #412: `/devloop capacity`; #521: il secondo reviewer; #753: `devloop role switch`.
- #784: scelta dei reviewer per PR, assorbita da P12-3.
- #793: richiesta di questo ADR.
