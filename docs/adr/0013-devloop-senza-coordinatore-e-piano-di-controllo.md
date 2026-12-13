# ADR 0013: devloop senza coordinatore, e l'interfaccia verso un piano di controllo esterno

- **Stato:** approvato dall'operatore con il merge. Le decisioni sono quelle prese con l'operatore nella revisione punto per punto della PR #860 (2026-12-04/05), chiusa senza merge, e riportate nell'issue #865, con la [precisazione del punto 3.5](https://github.com/brushtyler/devloop/issues/865#issuecomment-7455177834). Sostituisce #813.
- **Fase:** design (#865). Nessuna modifica al codice.
- **Data:** 2026-12-06.
- **Base verificata:** `main` al commit ce4451a.

## Decisione in breve

devloop deve essere **completo per un progetto e un operatore anche senza il piano di controllo** (criterio deciso dall'operatore il 2026-12-05):

- **Sta in devloop** ciò che è per progetto e agisce con i comandi di devloop: dispatcher, implementer, reviewer, controllo di prontezza, conclave, **supervisore** con il suo runtime, la casella `to-operator/`, `devloop notify`, `devloop status`, i comandi `/devloop` e i tetti.
- **Sta nel piano di controllo**, un progetto privato a parte con un suo ADR, ciò che attraversa progetti o host, o agisce con l'autorità dell'operatore o con root: assistente, agenda, osservatore ed esecutore per host.

Le conseguenze:

1. **Il coordinatore si toglie.** Le sue funzioni per progetto passano al supervisore, entro deleghe e tetti; due tornano all'operatore; una si toglie (punto 1).
2. **Il supervisore riceve una parte operativa in più**: l'autorizzazione delle issue, il merge delle PR fedeli a una decisione dell'operatore anche sui percorsi della regola di fiducia, ciascuno con un tetto giornaliero (punti 1 e 1b).
3. **devloop offre al piano di controllo un'interfaccia stabile**: `devloop status --json`, le classi di escalation come contratto, un perimetro chiuso di sblocchi tecnici con l'app del piano di controllo (punti 2, 3 e «Interfaccia stabile»).

## Decise dall'operatore il 2026-12-05

I numeri sono quelli della revisione della PR #860. I punti 5, 6, 9, 11 e 12, e le condizioni del punto 4, sono dell'ADR del piano di controllo e non stanno qui.

### 0. Cosa modifica

Questo ADR modifica la tabella dei ruoli e il modello a quattro ruoli dell'[ADR 0002](0002-ruoli-e-responsabilita.md#precisazione-del-2026-11-22-modello-a-quattro-ruoli-524-527) e le precisazioni sul coordinatore: #594, #597, #624, #691, le parti del coordinatore di #684, #685 e #706. Modifica #629 solo dove riguarda il coordinatore. Dove queste dicono «il coordinatore», vale quanto segue.

### 1. Le funzioni del coordinatore e la dismissione

| Funzione | Va a | Delega e tetto |
|---|---|---|
| Autorizzazione delle issue (#607) | supervisore | Le issue che apre il supervisore vanno in coda se coerenti con la direzione del progetto (caso 1 della regola dei tre casi, punto 1c), con il motivo in un commento; quelle sulla policy di fiducia o sui poteri di un ruolo restano all'operatore (#595). Tetto: **10 autorizzazioni per giorno UTC**. `/devloop authorize` e `agent:needs-coordinator` si tolgono. |
| Default del controllo di prontezza (`accept-defaults`, `decide`) | supervisore | Come oggi. |
| Round di review in più (`grant-round`) | supervisore | Con `[delegations] rounds`, entro i suoi tetti. |
| Merge riservato | supervisore | Punto 1b. Tetto: **10 merge per giorno UTC**, uno solo per tutti i merge del supervisore. |
| Label di priorità | supervisore | Come nell'assetto senza coordinatore (#751); quella dell'operatore vince. |
| Controllo periodico (lavoro fermo, #691) | supervisore | La chiusura delle issue finite o superate è già sua. |
| Verifica periodica dei testi pubblicati | si toglie | Resta quella del supervisore sul flusso e la sostituzione nel codice (#583). |
| `capacity`, `grant-budget` | supervisore | `[delegations]`, tetti di D3 e D4 dell'[ADR 0005](0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore). |
| `finding` su `open_findings`, voto sostitutivo nel conclave | operatore | Toccano l'esito della review. |

**Tetti.** Vale per tutti i tetti di questo ADR:

- sono costanti nel codice;
- l'overlay li può abbassare, senza scadenza;
- solo l'operatore li alza, nell'overlay, con una **scadenza obbligatoria di al massimo 7 giorni** e fino a un **limite rigido di 3 volte il default**;
- alla scadenza tornano al default da soli;
- `devloop status` e il riepilogo mostrano l'aumento attivo e la sua fine.

**Dismissione.**

1. Subito, `devloop role disable` del coordinatore in ogni progetto: un passo sull'host, senza codice.
2. Poi un'issue toglie dal codice `[roles.coordinator]`, il suo perimetro, `/devloop authorize`, `agent:needs-coordinator`, lo script del token del coordinatore, runbook, script e unità del ruolo, con una sezione di `ops/host/migrate.md`.
3. L'app del coordinatore la cancella l'operatore.

### 1b. Le PR che attuano fedelmente decisioni dell'operatore

**I (a).** Il merge delegato del supervisore (`/devloop merge`, [guida, «Delegated merge»](../devloop/guide.md#delegated-merge)) si estende alle PR che toccano i percorsi della regola di fiducia (`TRUST_RULE_PATHS`) quando sono **fedeli** a una decisione dell'operatore citata dall'issue. Una PR è fedele quando ogni reviewer del quorum ha `operator_reason` `decision` o `none`, mai `trust_policy`, e la review consultiva ha il parere `ok`. È un **allentamento esplicito** dell'`/devloop approve` per issue, limitato alle PR fedeli, con cinque limiti:

1. i percorsi della regola di fiducia sono ammessi solo se la PR è fedele;
2. i file delle deleghe (`DELEGATION_PATHS`) e `devloop/supervision.py` restano esclusi;
3. gli `operator_only_paths` restano all'operatore;
4. dopo un conclave il merge resta all'operatore;
5. un solo tetto giornaliero (10) per tutti i merge del supervisore.

Restano all'operatore le PR che approvano un ADR e il merge contro un verdetto negativo.

Il merge delegato di oggi, com'è: **non** esclude `docs/adr/` in blocco, ma vi ammette solo righe aggiunte, ciascun blocco con il link a un commento di un utente fidato; esclude invece la PR che dichiara un passo sull'host (`host_step`). La PR #860 lo descriveva in modo diverso: questa è la correzione.

**II (a).** Una sezione «Decisa dall'operatore» di un ADR su `main`, citata dall'issue, arriva ai reviewer come arriva già al controllo di prontezza ([indice degli ADR, «Ciclo di un ADR»](README.md#ciclo-di-un-adr), punto 4).

### 1c. La direzione di ogni progetto

Ogni progetto ha la sua `[direction] issue`, con la **regola dei tre casi** nel runbook del supervisore; di questa l'ADR usa il caso 1 (un lavoro coerente con la direzione del progetto) e il caso 3 (operativo: un'escalation che il supervisore sta già trattando), e il testo della regola lo scrive il passo 4 del piano. Le issue di direzione: devloop #864 (attiva dal 2026-12-05); formagest #109; sandbox quando riparte.

La direzione la traducono in priorità il supervisore, nel suo progetto, e il piano di controllo. La guida oggi dice «il coordinatore» e va aggiornata.

### 2. L'app del piano di controllo

- **Una sola app per tutti i progetti**: un'eccezione dichiarata agli insiemi di app per progetto dell'[ADR 0006](0006-devloop-su-altri-repository.md#36-identità). È installata sui repository dei progetti e devloop la riconosce con una chiave dell'overlay di ogni progetto.
- **Permessi.** Scrittura: `issues`, `pull_requests`. Lettura, solo con un `--perm` esplicito: `actions`, `checks`, `statuses`, `contents` (necessario per i repository privati). Mai `contents` o `actions` in scrittura.
- **Token.** Un suo script, come `scripts/supervisor-token.py`, non `scripts/agent-token.py`.
- **Fiducia.** In `AGENTS.md` sta fra le app di ruolo fidate come provenienza, mai come richieste dell'operatore.
- **Precisazione del 2026-12-13: le decisioni delegate dell'assistente** (#1063, [decisione dell'operatore](https://github.com/brushtyler/devloop/issues/1063#issuecomment-7680910459), una modifica della policy di fiducia approvata nei limiti di questi punti). L'operatore delega all'assistente, il piano di controllo, le decisioni che non sono di direzione, con un canale riconosciuto da devloop, distinto dal `/devloop approve` dell'operatore:
  1. il comando è `/devloop decide <testo>` dell'app del piano di controllo su un'issue, attivo solo con la chiave `[delegations] control_plane_decisions` dell'overlay, spenta per default;
  2. il testo della decisione arriva ai prompt del controllo di prontezza, dell'implementer e dei reviewer in una sezione propria, «Decisioni delegate dell'assistente»;
  3. chiude le lacune `operator_decision` e `default_available` solo fuori dalla policy di fiducia; le lacune con `trust_policy` diverso da `none`, e fiducia, ADR, spese e credenziali, restano al `/devloop approve` dell'operatore;
  4. un reviewer non può chiedere la conferma dell'operatore per una decisione delegata nel suo perimetro; può segnalare che la decisione esce dal perimetro, e in quel caso la questione torna all'operatore.

  **Attuazione** ([guida](../devloop/guide.md#delegated-decisions-of-the-assistant)): vale con i limiti di tempo del `/devloop approve` ed entra nell'hash della richiesta, che ripete il controllo di prontezza; non è mai una decisione dell'operatore.

### 3. Gli sblocchi tecnici dell'app del piano di controllo

Un perimetro chiuso, **spento per default**: `/devloop grant-round`, `/devloop fix`, `/devloop retry`, `/devloop recheck` e un comando nuovo, **`/devloop resume <motivo>`**, ammessi solo su un'escalation di causa tecnica verificata, con il motivo nel comando. Inoltre:

1. **Tetti:** 3 sblocchi per PR, poi la PR va all'operatore; 10 per progetto per giorno UTC; con la regola dei tetti del punto 1.
2. **`/devloop resume`** vale solo sulle classi di escalation tecniche (strumento, `gh` o `git`, sync, `inconsistent`, ambiente come il disco pieno), mai su un verdetto `needs_operator` di un reviewer, sulla policy di fiducia, sui merge dell'operatore o su testi cambiati da autori non fidati. Lo stato successivo lo sceglie devloop da quello registrato, non il comando.
3. **«Rosso anche sulla base»** vale come motivo solo con il link alla run rossa su `main`.
4. **Fuori perimetro:** push, merge, abilitare o lanciare workflow, `accept-defaults` su domande di prodotto, commit dal lato dell'operatore.
5. **Finché il perimetro non è nel codice**, gli sblocchi tecnici restano dell'operatore, che può farli eseguire all'agent dell'host con il proprio login e riceverne il resoconto ([decisione dell'operatore](https://github.com/brushtyler/devloop/issues/865#issuecomment-7455177834)).

### 4. Decisioni dell'operatore eseguite su sua approvazione puntuale

In `AGENTS.md`, la regola «Push e merge restano azioni dell'operatore» diventa: push e merge sono **decisioni** dell'operatore, eseguite da lui o, su sua approvazione puntuale e verificabile, da un esecutore senza modello del piano di controllo con la sua credenziale. Vale per il merge a uno `sha`, il `/devloop approve` con il testo approvato, `/devloop operator-step done` e `agent:ready`. Lo stesso vale per il `/devloop approve` «in persona». Le condizioni dell'approvazione stanno nell'ADR del piano di controllo.

### 7. Messaggi del piano di controllo ai supervisori

Un commento con l'app del piano di controllo sull'issue o sulla PR; la casella fra i ruoli solo per ciò che non va pubblicato. Sono informazioni o richieste, mai decisioni. Inoltre:

1. niente suggerimenti su un'escalation che il supervisore sta già trattando (caso 3 della regola dei tre casi);
2. un messaggio per argomento: il seguito sostituisce il precedente e lo dice;
3. nel runbook del supervisore: mai modificare il corpo di un'issue già in coda; le correzioni passano da `/devloop decide` o dall'operatore.

### 8. La casella `to-operator/`

Una regola per ogni casella: si legge, si agisce, si archivia con `done`, mai si rimuove. `done` è ammesso all'operatore e a un utente lettore indicato nell'overlay (quello del piano di controllo). Una riga nella tabella dei canali della guida.

### Interfaccia stabile verso il piano di controllo

L'interfaccia è fatta di tre parti:

- `devloop status --json`;
- le classi di escalation, documentate come contratto;
- i comandi del punto 3.

Un cambiamento incompatibile di una di queste è una modifica di questo ADR.

## Conseguenze

- **devloop non ha più il coordinatore**: per progetto restano dispatcher, controllo di prontezza, implementer, reviewer, conclave e supervisore; l'operatore decide.
- **Il supervisore ha più autonomia e più tetti**: ogni nuova delega ha un tetto giornaliero nel codice, che l'operatore alza solo a scadenza.
- **La regola di fiducia si allenta solo per le PR fedeli**: i file che fissano deleghe e condizioni del merge, e gli ADR da approvare, restano all'operatore.
- **Un progetto senza piano di controllo perde solo ciò che attraversa progetti e host**: gli sblocchi tecnici li fa l'operatore, come oggi.
- **Un cambiamento incompatibile dell'interfaccia** passa da una modifica di questo ADR, cioè da un merge dell'operatore.

## Contesto

La PR #860 (#813) proponeva di riordinare i ruoli tenendo in devloop anche il lavoro che attraversa progetti e host. Nella revisione con l'operatore, il 2026-12-04/05, quel lavoro è andato a un progetto privato a parte, il piano di controllo, con un suo ADR. Al coordinatore restavano funzioni per progetto che il supervisore già fa o può fare entro deleghe e tetti (#751 ha già un assetto senza coordinatore per le label di priorità), e funzioni fra progetti che passano al piano di controllo.

## Alternative scartate

- **Il disegno della PR #860**, con il piano di controllo dentro devloop: scartato perché mette in devloop ciò che attraversa progetti e host o agisce con l'autorità dell'operatore o con root.
- **Tenere il coordinatore come ruolo per progetto**: scartato, le sue funzioni per progetto le fa il supervisore con i suoi tetti, quelle fra progetti il piano di controllo.
- **Tetti che l'overlay alza liberamente**: scartato, un aumento resta dell'operatore, a scadenza e fino a 3 volte il default.
- **Un'app del piano di controllo per progetto**: scartata, il piano di controllo attraversa i progetti; l'eccezione all'ADR 0006 è dichiarata.
- **Il merge delegato esteso a ogni PR sui percorsi della regola di fiducia**: scartato, solo le PR fedeli, con i cinque limiti del punto 1b.

## Domande come proposte

Il registro completo della proposta è la PR #860 con la sua revisione; qui restano le domande e le scelte.

| Domanda | Scelta |
|---|---|
| Dove sta ciò che attraversa progetti o host? | Nel piano di controllo, fuori da devloop. |
| Chi prende le funzioni del coordinatore? | Il supervisore, salvo `finding` e voto sostitutivo (operatore) e la verifica periodica dei testi (si toglie). |
| Come si alzano i tetti? | Solo l'operatore, nell'overlay, a scadenza (≤ 7 giorni), fino a 3 volte il default. |
| Il merge delegato tocca la regola di fiducia? | Solo per le PR fedeli, con cinque limiti. |
| Gli sblocchi tecnici prima del perimetro nel codice? | Restano dell'operatore, che può farli eseguire all'agent dell'host con il proprio login. |

## Piano

| Passo | Perimetro | Punti | Dipende da |
|---|---|---|---|
| 1 | `devloop role disable` del coordinatore in ogni progetto: un passo sull'host, nessun codice | 1 | — |
| 2 | Deleghe al supervisore nel codice: autorizzazione, merge delegato esteso, decisioni degli ADR ai reviewer, tetti con aumento a scadenza | 1, 1b | — |
| 3 | Perimetro dell'app del piano di controllo: riconoscimento, `/devloop resume`, tetti, utente lettore di `to-operator/`, `devloop status --json` | 2, 3, 8, interfaccia stabile | 2 (tetti) |
| 4 | Runbook del supervisore: regola dei tre casi, direzione, messaggi del piano di controllo; riga dei canali nella guida | 1c, 7, 8 | — |
| 5 | Rimozione del coordinatore dal codice e dall'host, con la sezione di `ops/host/migrate.md` e il rimando a questo ADR nell'ADR 0002 | 1 | 2 |

## Fuori perimetro

- Il disegno del piano di controllo (assistente, agenda, osservatore, esecutore, approvazioni, più host): l'ADR 0001 del suo progetto, con i punti 5, 6, 9, 11 e 12 e le condizioni del punto 4.
- La throughput: è nella direzione di devloop (#864, tema 3), non in questo ADR.

## Precedenti

#813, PR #860, #864; [ADR 0002](0002-ruoli-e-responsabilita.md), [ADR 0005](0005-deleghe-e-ruoli-degli-agent.md), [ADR 0006](0006-devloop-su-altri-repository.md), [ADR 0009](0009-documentazione-audit-e-limiti-di-crescita.md#46-quando-serve-un-adr-e-comè-fatto); #486, #583, #595, #607, #691, #751.
