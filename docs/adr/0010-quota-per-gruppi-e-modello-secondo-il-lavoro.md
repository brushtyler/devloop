# ADR 0010: quota per gruppi di modelli e scelta di modello ed effort secondo il lavoro

- **Stato:** approvato dall'operatore con il merge di PR #775 (2026-12-02). Le decisioni riservate le ha prese l'operatore il 2026-12-02, secondo le raccomandazioni ([sotto](#decise-dalloperatore-il-2026-12-02)); le domande con le alternative restano come registro storico.
- **Fase:** design (#774). Nessuna modifica al codice.
- **Data:** 2026-12-02.
- **Base verificata:** `main` al commit 0ab2b5c.

## Contesto

devloop sceglie modello ed effort per agent, una volta per tutte, nella configurazione (devloop/config.toml, `[agents.*]`), e conosce la quota solo quando un turno fallisce. Due cose oggi non le vede:

1. **La quota è per gruppo di modelli, non per modello.** La memoria dei modelli non disponibili (#151) ricorda la coppia (chiave dell'agent, modello) (devloop/unavailability.py:68-71, :117-125). Quando un modello finisce la quota, devloop passa alla riserva successiva della catena anche se sta nello stesso gruppo: la riserva fallisce per lo stesso motivo, e solo allora la segna. Un turno perso, e nessuna riserva vera.
2. **Il costo di un lavoro non dipende dal lavoro.** Una correzione di una riga di documentazione e una PR di concorrenza sull'audit usano lo stesso modello con lo stesso effort. Per agy, la cui quota dura meno, si spreca proprio la risorsa che finisce per prima.

Questo ADR propone come dichiarare i gruppi di quota, come leggere l'uso, come scegliere modello ed effort secondo il lavoro per gli agent che lo abilitano, e il piano delle issue di attuazione. Le decisioni riservate all'operatore sono separate, come domande con le alternative e una raccomandazione; le sezioni 5 e 7 descrivono la proposta secondo le raccomandazioni, e dicono cosa cambia con le altre opzioni. L'operatore ha scelto le raccomandazioni il 2026-12-02 ([sezione 6](#decise-dalloperatore-il-2026-12-02)).

## Metodo

- **Codice letto** sul commit della base: avvio dei turni e telemetria (devloop/agents.py), catena delle riserve e controlli all'avvio (devloop/config.py), memoria dei modelli non disponibili (devloop/unavailability.py, devloop/dispatcher.py:3870-4100), scelta dei reviewer (devloop/dispatch_merge.py:746-895), ricevuta e versione della policy (devloop/policy.py), percorsi della policy di fiducia (devloop/supervision.py:221-233), schemi del preflight e della review (devloop/schemas/).
- **Decisioni lette:** ADR 0005, D7 (selezione dell'implementer) e D8 (fornitori, terzo reviewer, divieto dei fallback, reviewer di soli finding); ADR 0009, sezione 4.1 (dove va una decisione nuova).
- **Lavori in corso citati, non ancora su `main`:** #763 con la PR #768 (modello ed effort separati nel profilo di agy) e #761 (misura del costo dei test e avviso al supervisore). Il piano li tratta come dipendenze.
- **Dati di quota:** solo quelli della tabella della [sezione 2](#2-quello-che-risulta-oggi), ciascuno con la sua fonte. Nessun valore dell'account (percentuali, date di ricarica) e nessun dettaglio dell'host.

## 1. Forma: un ADR nuovo

L'ADR 0009 (sezione 4.1) chiede di riscrivere sul posto una decisione che cambia, e di scrivere un ADR nuovo per un cambio sostanziale. Qui la proposta è **un ADR nuovo, che non sostituisce l'ADR 0005 e non lo modifica**:

- **D7 dell'ADR 0005 non cambia.** Sceglie quale agent implementa (label `impl:<kind>`, mappa per area, default); questo ADR sceglie con quale modello lavora l'agent già scelto. Le due scelte si compongono senza toccarsi.
- **D8 non cambia**: l'operatore ha scelto la raccomandazione della [domanda D-B](#domande-riservate-alloperatore), opzione (c) ([sezione 6](#decise-dalloperatore-il-2026-12-02)). Le regole su fornitore, quorum e fallback si applicano ai modelli della scala per grado come si applicano oggi ai modelli di fallback.
- **L'ADR 0005 è già in attesa di una riscrittura** (ADR 0009, Q14): una riscrittura parziale qui la anticiperebbe a metà.
- I gruppi di quota e la scelta per lavoro sono una materia nuova, con decisioni proprie dell'operatore: un documento solo le rende leggibili insieme.

Scartata: riscrivere sul posto D7 e la parte delle riserve dell'ADR 0005. Mescolerebbe la scelta dell'agent con quella del modello, e anticiperebbe Q14.

## 2. Quello che risulta oggi

Verificato il 2026-12-02, e riportato nell'[issue #774](https://github.com/brushtyler/devloop/issues/774). La colonna "Fonte" dice da dove viene ciascun valore.

| CLI | Gruppi di quota | Finestre | Fonte dei gruppi e delle finestre | Dove si leggerebbe l'uso |
|---|---|---|---|---|
| Claude Code | uno solo: Opus e Sonnet insieme, per account | 5 ore e 7 giorni | l'evento `rate_limit_event` dell'output `stream-json` di claude: `unifiedWindows` con `five_hour` e `seven_day`, ciascuna con `utilization`, `resetsAt`, `status` | lo stesso evento, nell'output dei turni; compare solo con `--output-format stream-json --verbose` |
| Codex | uno solo (`limit_id: "codex"`): tutti i modelli, tutti gli utenti dello stesso account | settimanale | gli eventi `rate_limits` delle sessioni salvate dalla CLI (`$AGENT_HOME/.codex/sessions/`, un file JSONL per sessione): `primary.used_percent`, `window_minutes`, `resets_at` | gli stessi eventi; da verificare se arrivano anche sullo stdout di `codex exec --json` |
| agy | due: "Gemini" (Neon, Carbon, Hydrogen, gli Orchestrator) e "Claude e GPT" (i modelli Claude Opus e Sonnet di agy) | settimanale e 5 ore, per gruppo | la schermata di `/usage` nella sessione interattiva di agy: gruppi, modelli del gruppo, percentuale rimasta e tempo alla ricarica di ciascun limite | solo `/usage`, nella sessione interattiva; nessun sottocomando né output in `-p` |

Inoltre, dalla stessa schermata di `/usage` di agy: dentro un gruppo i modelli condividono i due limiti, e la quota si consuma in proporzione al costo dei token, quindi un modello più economico la fa durare di più. Il gruppo "Claude e GPT" di agy è separato dalla quota di Claude Code.

Come devloop lancia oggi i turni (devloop/agents.py:456-489):

- **claude** con `--output-format json` (devloop/agents.py:463-464), che non riporta `rate_limit_event`. La telemetria legge `total_cost_usd`, `usage` e `modelUsage` dall'envelope finale (devloop/agents.py:382-454).
- **codex** con `exec --json` (devloop/agents.py:479), di cui devloop legge già gli eventi per la telemetria (#133), e senza `--ephemeral`: la sessione resta in `$AGENT_HOME/.codex/sessions/`, che `devloop follow` legge.
- **agy** con `-p` e `--output-format json` (devloop/agents.py:484-485): l'envelope riporta `usage`, nulla della quota.

Come devloop tratta oggi l'indisponibilità:

- un turno conta come "modello non disponibile" quando l'output contiene uno degli `unavailable_patterns` (default `RESOURCE_EXHAUSTED`, `quota`, `429`, `model .* not available`, devloop/config.py:38) o un codice di `unavailable_exit_codes` (devloop/agents.py:333-352). Quota esaurita e modello ritirato sono lo stesso caso;
- la memoria ricorda la coppia (chiave, modello) fino al `Resets in` dell'errore, altrimenti per `fallback_memory_seconds`, e **solo per gli agent con `fallback_models`** (devloop/dispatcher.py:3886-3891). `claude-reviewer` e `codex-reviewer`, senza riserve, non sono mai ricordati;
- alla scelta di un nuovo round, un reviewer la cui catena è tutta ricordata si salta (devloop/dispatch_merge.py:846-852, :888-894), solo con `review_policy.provider_quorum` acceso (devloop/dispatch_merge.py:896-900).

## 3. Gruppi di quota

### 3.1 Dichiarazione

Ogni modello, dell'agent e di ciascuna riserva, appartiene a un **gruppo di quota**.

- **Chiave `quota_group`** sul modello dell'agent e su ogni voce di `fallback_models` (e su ogni voce della scala per grado, [sezione 5](#5-modello-ed-effort-secondo-il-lavoro)), facoltativa.
- **Default noti nel codice**, per `kind` e prefisso del modello, sul modello della tabella di prefissi dei fornitori (ADR 0005, D8, opzione (c)):

  | `kind` | Modelli | Gruppo di default |
  |---|---|---|
  | `claude` | tutti | `claude` |
  | `codex` | tutti | `codex` |
  | `agy` | `gemini-*` | `agy-gemini` |
  | `agy` | `claude-*`, `gpt-*` | `agy-claude-gpt` |

- **Un modello che la tabella non riconosce** e senza `quota_group` è un gruppo da solo, e l'avvio lo scrive nel log: il comportamento di oggi, che ricorda solo quel modello.
- **Il gruppo vale per tutte le chiavi dello stesso `kind`.** Sull'host gli agent dello stesso `kind` usano lo stesso login della CLI, quindi lo stesso account: `claude-implementer` e `claude-reviewer` consumano la stessa quota. Una chiave che usa un altro account lo dichiara con un `quota_group` diverso.

Scartato: il gruppo per agent. Le riserve di agy possono stare in due gruppi diversi, quindi il gruppo è del modello.

### 3.2 Quota e modello ritirato

Oggi un solo insieme di pattern decide "non disponibile". Serve distinguere il motivo:

- **quota**: `RESOURCE_EXHAUSTED`, `quota`, `429`, un `Resets in <durata>`, e per claude e codex lo stato della finestra letto dall'output ([sezione 4](#4-lettura-delluso));
- **modello**: `model .* not available`, un modello ritirato o sconosciuto (#763), un 404.

Una chiave nuova, `quota_patterns`, con quei default, separa il primo caso; `unavailable_patterns` resta l'insieme di tutti e due. Un'indisponibilità che nessun `quota_patterns` riconosce conta come **modello**: è il caso che costa meno sbagliare, un turno in più su una riserva dello stesso gruppo.

### 3.3 Comportamento

- **Una quota esaurita rende non disponibile l'intero gruppo**, fino alla ricarica annunciata o, senza annuncio, per `fallback_memory_seconds`. La memoria registra il gruppo accanto alle coppie (chiave, modello), nello stesso file e con lo stesso lock; un file scritto prima, senza gruppi, si legge come oggi.
- **Le riserve dello stesso gruppo si saltano quando il motivo è la quota**: il turno passa al primo modello della catena di un altro gruppo, oppure fallisce subito con `ModelsUnavailable`, senza consumare un tentativo.
- **Le riserve dello stesso gruppo restano valide per un modello ritirato** (#763): il motivo "modello" ricorda solo quel modello, come oggi.
- **La memoria dei gruppi vale per ogni agent**, anche senza `fallback_models`: un `claude-reviewer` senza quota si salta alla scelta del round successivo. Il salto del reviewer alla scelta di un nuovo round, oggi solo con `provider_quorum`, si estende ai reviewer il cui gruppo è ricordato senza quota, a ogni assetto, con la stessa regola: mai a metà round, e mai togliendo il proprietario di un finding aperto se un'alternativa lo tiene. Tocca la scelta dei reviewer (policy di fiducia, punto 4): l'operatore l'ha approvata come scritta il 2026-12-02 ([sezione 6](#decise-dalloperatore-il-2026-12-02)), e la PR che la attua la mergia lui.
- **`devloop fallback reset`** dimentica anche i gruppi della catena dell'agent; una forma nuova dimentica un gruppo per nome.
- **Controllo all'avvio:** se tutte le riserve di un agent stanno nel gruppo del suo modello, l'avvio lo scrive fra gli avvisi della partenza, sull'issue degli avvisi (`[run].alert_issue`) o nel log: "le riserve di `agy-reviewer` non sono una riserva contro la quota". Un avviso, non un arresto: le riserve restano utili per un modello ritirato. È il caso di `agy-reviewer` con il profilo di #768 (`gemini-4-neon`) e la riserva Hydrogen, tutti e due nel gruppo "Gemini" della tabella della [sezione 2](#2-quello-che-risulta-oggi).

## 4. Lettura dell'uso

### 4.1 Claude Code

- **Raccomandazione:** passare i turni di claude a `--output-format stream-json --verbose`, ricavare dall'evento finale `result` i campi che oggi dà l'envelope di `json` (risultato strutturato, costo, durata, `usage`, `modelUsage`), e dall'ultimo `rate_limit_event` del turno le finestre `five_hour` e `seven_day`.
- **Costo:** nessun turno in più. Cambiano la lettura dell'output (risultato, telemetria, permessi negati, assenza di output, `devloop follow`), con i test che oggi fissano l'envelope di `json`.
- **Fragilità:** media. L'evento non è documentato come contratto; se manca, l'uso del turno è "non riportato" e nulla si ferma.
- **Scartato:** un turno minimo dedicato alla lettura. Consuma quota per misurarla.

### 4.2 Codex

- **Prima verifica**, nell'issue di attuazione: se gli eventi `rate_limits` arrivano anche sullo stdout di `codex exec --json`, che devloop legge già.
- **Se sì**, la lettura sta nella telemetria di oggi, senza altro accesso.
- **Se no**, si legge il file JSONL della sessione del turno in `$AGENT_HOME/.codex/sessions/`, quello che `devloop follow` già trova, a turno finito, in sola lettura.
- **Limite noto:** il gruppo è dell'account, e l'uso comprende quello di altri utenti dello stesso account. È proprio il valore che serve: dice quanto resta.

### 4.3 agy

L'unica fonte è `/usage` nella sessione interattiva. Le strade, pesate su costo, fragilità e permessi, sono nella [domanda D-C](#domande-riservate-alloperatore). Qualunque si scelga, la memoria dei gruppi della [sezione 3](#3-gruppi-di-quota) vale anche senza lettura: alla prima quota esaurita l'intero gruppo "Gemini" si salta, con la ricarica che l'errore annuncia.

### 4.4 Registrazione

- **Nel record del turno**, accanto a `telemetry`, un campo `quota`: il gruppo, e per ciascuna finestra il nome, la percentuale usata, la ricarica (UTC) e lo stato, come la CLI li riporta. Assente quando la CLI non li riporta; mai un valore inventato. Sono percentuali e orari, senza dati dell'account né dell'host.
- **Lo stato dei gruppi** di ciascun progetto, l'ultima lettura per gruppo con la sua ora, in un file dello `state_dir`, come la memoria dei modelli non disponibili. La scelta del modello e gli avvisi leggono questo, non i record.

### 4.5 Soglie e avviso al supervisore

Con lo stesso meccanismo dell'avviso sul costo dei test di #761: un avviso per tipo e per gruppo in una finestra, sull'issue degli avvisi, per il supervisore, senza ping all'operatore e senza fermare la coda. Il supervisore lo giudica, secondo il suo runbook.

| Tipo | Soglia proposta | Quando |
|---|---|---|
| `quota_week` | 80% | l'uso della finestra settimanale di un gruppo supera la soglia |
| `quota_short` | 90% | l'uso della finestra di 5 ore supera la soglia |
| `quota_exhausted` | — | un gruppo è ricordato senza quota |
| `quota_stale` | — | la lettura di un gruppo che dovrebbe averne una manca da più di `max_age_hours` (agy, se si sceglie una lettura) |

Le soglie stanno in una tabella `[quota]` del file di progetto, ogni chiave facoltativa, come `[test_cost]`: `week_percent`, `short_percent`, `window_hours`, `max_age_hours`, e `shift_percent` della [sezione 5.4](#54-quota-rimasta).

## 5. Modello ed effort secondo il lavoro

Solo per gli agent che lo abilitano. Spento per default, per ogni agent: per claude e codex, con abbonamenti capienti, l'operatore può lasciarlo spento; per agy va acceso (indicazione dell'operatore nell'issue).

### 5.1 Gradi e scala per grado

- **Tre gradi:** `small`, `normal`, `large` (nelle label e nei record; nei documenti in italiano "piccolo", "normale", "grande").
- **`normal` è il profilo di oggi dell'agent:** `model`, `effort` e `fallback_models`. Un agent senza scala lavora sempre a `normal`, cioè come oggi.
- **La scala si dichiara nella configurazione dell'agent**, con una sottotabella per grado; la presenza della sottotabella abilita la scelta per quel grado:

  ```toml
  [agents.agy-reviewer.grades.small]
  model = "<un modello più economico dello stesso gruppo>"
  model_label = "..."
  effort = "high"
  provider = "google"
  # fallback_models = [...]   facoltativo; senza, quelli dell'agent
  ```

- **Vincoli, verificati all'avvio:** ogni modello della scala ha `effort` `high` o superiore, come le riserve (devloop/config.py:33); il grado `large` può alzare l'effort, `small` cambia il modello e non abbassa mai l'effort sotto `high`. Per agy, il modello e l'effort sono separati come nel profilo di #768. Ogni modello della scala dichiara il fornitore quando `provider_quorum` o `fallback_provider_ban` sono accesi, come le riserve.
- **La scala si appoggia al profilo di #768:** per agy il modello del grado è un nome senza livello, e l'effort è un campo a parte.
- **Versione della policy:** la scala di un reviewer entra nella versione della policy, come le sue riserve (devloop/policy.py:139-160), solo quando c'è: senza scala la versione non cambia. Accenderla annulla le approvazioni delle PR aperte, quindi si accende quando nessuna PR è vicina al merge.

### 5.2 Chi assegna il grado

- **Issue: il preflight.** Lo schema del preflight riceve `grade` (`small`, `normal`, `large`) e `grade_reason`. Senza preflight (spento per default) il grado di una issue è `normal`. Vale per l'implementer.
- **PR: il dispatcher, dal diff**, a ogni head, per i reviewer e per i fixer:
  - `small`: al più 40 righe cambiate in al più 3 file, nessuno dei percorsi della [sezione 5.3](#53-quando-il-grado-piccolo-non-vale), livello di review 1;
  - `large`: più di 400 righe cambiate, o più di 15 file;
  - `normal`: il resto.

  Le soglie sono una proposta, come costanti del codice con un test; si rivedono con i dati dei primi lavori.
- **Il grado di una PR non scende mai** fra un head e il successivo: sale se il diff cresce, e una salita cambia il profilo dei reviewer, quindi annulla le loro approvazioni (la ricevuta lega i profili, devloop/policy.py:64-68), com'è giusto per un diff cresciuto. Non scende, perché un'approvazione data con il modello più forte resta valida e un diff che si restringe non deve far cambiare reviewer a metà.
- **La label lo corregge:** `grade:small`, `grade:normal`, `grade:large`, su issue e PR, prevale sul preflight e sul diff. Le eccezioni della sezione 5.3 prevalgono sulla label. Chi può metterla è la [domanda D-G](#domande-riservate-alloperatore). Due label di grado vanno all'operatore come `configuration`, come due label `impl:`.

### 5.3 Quando il grado piccolo non vale

Se il grado può far scegliere un modello più leggero anche ai reviewer è la [domanda D-F](#domande-riservate-alloperatore). Con la raccomandazione, scelta dall'operatore (opzione (b)), il modello più leggero vale anche per i reviewer, solo per il grado `small`, e mai per le PR:

- **di livello di review 2** (percorsi sensibili, label del livello, livello precedente; devloop/policy.py:280-321);
- **con implicazioni di sicurezza:** un finding con `security: true` in un round qualunque della PR (devloop/schemas/review.json), oppure un preflight della issue che le dichiara (un campo `security` nuovo dello schema del preflight);
- **che toccano percorsi riservati all'operatore**: `operator_only_paths` con i file di istruzioni e la configurazione delle CLI (`MergePolicy.operator_only`, devloop/config.py:98-108);
- **che toccano la policy di fiducia:** i percorsi della regola e delle deleghe (devloop/supervision.py:221-230), un preflight che dichiara `trust_policy` diverso da `none`, o un reviewer che l'ha dichiarata toccata in un round della PR.

In questi casi il grado è almeno `normal` per tutti, implementer, fixer e reviewer, qualunque cosa dicano label e quota. devloop applica le eccezioni dal diff e dai record, senza affidarsi al giudizio di un agent. Con l'opzione (a) di D-F i reviewer lavorano sempre almeno a `normal`, e le eccezioni restano per implementer e fixer.

### 5.4 Quota rimasta

Se la quota rimasta sposta il grado è la [domanda D-H](#domande-riservate-alloperatore), e la soglia la domanda D-D. Con le raccomandazioni, scelte dall'operatore: solo per gli agent con la scala accesa, sotto una soglia della quota settimanale del loro gruppo anche i lavori `normal` passano al modello del grado `small`. Le eccezioni della sezione 5.3 restano. Con l'opzione (a) di D-H questa sezione non si attua.

- **Soglia proposta:** `shift_percent = 30`, cioè meno del 30% rimasto della finestra settimanale del gruppo, **e** la ricarica a più di 24 ore. A meno di un giorno dalla ricarica la quota rimasta basta, e risparmiarla non serve.
- **Senza una lettura valida** del gruppo (assente o più vecchia di `max_age_hours`) la quota non sposta il grado: si usa il grado del lavoro. Una lettura mancante non abbassa mai la forza della review.
- **Quota esaurita:** non è un grado, è la [sezione 3.3](#33-comportamento): riserve di un altro gruppo, o il reviewer successivo del pool.
- Il grado `large` non scende per la quota.
- **«Il grado di una PR non scende mai» ([sezione 5.2](#52-chi-assegna-il-grado)) vale anche per la quota.** La quota sposta il grado solo quando si decide al primo round della PR, e il grado deciso allora resta per la PR: a un head successivo una lettura nuova non lo abbassa né lo rialza. Il grado sale ancora solo per il diff, quando il grado dal diff supera quello del primo round. Così una lettura della quota che oscilla non cambia il profilo dei reviewer né annulla le approvazioni.

### 5.5 Registrazione

- **Nel record del turno:** il grado e la sua fonte (`label`, `preflight`, `diff`, `quota`, `default`), con i motivi (le eccezioni applicate, la lettura della quota usata, la soglia). Il modello e l'effort effettivi stanno già nel record e nel profilo.
- **Nel profilo** (devloop/policy.py:336-351): il modello ed effort del grado, cioè quelli con cui l'agent lavora davvero, come oggi un modello di fallback. La ricevuta della PR li lega attraverso i profili.
- **Nella ricevuta**, fra i motivi (che non si confrontano): il grado della PR e la sua fonte.
- **Nel `request` della issue e nel marker della PR:** il grado assegnato all'implementer, come la scelta dell'implementer di D7.

## 6. Decisioni riservate all'operatore

### Decise dall'operatore il 2026-12-02

Decise dall'operatore il 2026-12-02, con la [richiesta sulla PR #775](https://github.com/brushtyler/devloop/pull/775#issuecomment-7339557388): approva questo ADR e sceglie la raccomandazione per ogni domanda. L'approvazione è il merge della PR #775.

1. **D-A, indipendenza e quorum.** (c): controllo all'avvio e a runtime. Scartate: solo a runtime; solo all'avvio.
2. **D-B, riserva di `agy-reviewer` nel gruppo "Claude e GPT".** (c): nessuna riserva Claude per agy; D8 dell'ADR 0005 resta invariato. Scartate: D8 com'è con la riserva Claude; un'eccezione a D8 per i gruppi di quota.
3. **D-C, lettura della quota di agy.** (c), in due tempi: prima (a), nessuna lettura; poi lo script dell'host con l'utente degli agent, dopo il passo dell'host che fa l'onboarding senza consenso alla raccolta dei dati e rimette in sola lettura il `settings.json` di agy (Q10-8). Scartata: lo script con un utente già configurato, come quello dell'operatore.
4. **D-D, soglia della quota rimasta.** `shift_percent = 30` della finestra settimanale del gruppo, con la ricarica a più di 24 ore, nel file di progetto e rivedibile con i dati. Scartate: una soglia sola senza la condizione sulla ricarica; una soglia sul ritmo.
5. **D-E, forma.** Un ADR nuovo, questo, che non modifica l'ADR 0005. Scartata: riscrivere sul posto D7 e le riserve dell'ADR 0005.
6. **D-F, forza della review.** (b): il modello più leggero vale anche per i reviewer, solo per il grado `small`, con le eccezioni della [sezione 5.3](#53-quando-il-grado-piccolo-non-vale). Scartate: solo all'implementer e ai fixer; ai reviewer a ogni grado senza eccezioni.
7. **D-G, chi mette la label del grado.** (b): gli utenti fidati, il supervisore e il coordinatore, con le regole delle label `agent:ready` e di priorità. Scartate: solo gli utenti fidati; i ruoli che possono solo alzare il grado.
8. **D-H, la quota sposta il grado.** (b): sì, solo verso il basso e solo per gli agent con la scala accesa, con la soglia di D-D. Il grado deciso al primo round resta per la PR ([sezione 5.4](#54-quota-rimasta)). Scartate: no; in tutte e due le direzioni.
9. **Sezione 3.3, salto del reviewer senza quota a ogni assetto.** Approvato come scritto. È una scelta sulla scelta dei reviewer (policy di fiducia, punto 4): la PR che lo attua (Q10-1) la mergia l'operatore.

Restano **aperti**, e chi li incontra li tratta come decisioni dell'operatore ancora da prendere:

- se la scala di `agy-reviewer` sta in `devloop/config.toml` o nell'overlay, con quale modello leggero del gruppo "Gemini", e se aggiungere ad agy una riserva GPT con `provider = "openai"` (D-B, opzione (c); Q10-9);
- l'accensione della scala per ciascun agent: per agy con Q10-9, per claude e codex solo se l'operatore lo vuole.

### Indicazione dell'operatore nell'issue

Dal testo dell'[issue #774](https://github.com/brushtyler/devloop/issues/774): la scelta del modello in base al lavoro si abilita per agent, spenta per default; per agy va accesa. La proposta la segue ([sezione 5](#5-modello-ed-effort-secondo-il-lavoro)); tutto il resto è nelle domande qui sotto.

### Domande riservate all'operatore

Le domande come proposte, con le alternative e la raccomandazione: restano come registro storico. Le scelte sono [sopra](#decise-dalloperatore-il-2026-12-02).

**D-A. Indipendenza e quorum con il modello scelto PR per PR** (policy di fiducia, punto 4: quorum e scelta dei reviewer).

Con la scala, il modello di un reviewer e dell'implementer cambia da una PR all'altra. Oggi l'indipendenza è un confronto di profili: identità e `(kind, model, effort)` diversi (`independent`, devloop/policy.py:371-375); fra i reviewer anche gli argomenti (`distinct`, :365-368); per il reviewer di soli finding un modello di nome diverso (`another_model`, :378-383, #416); con `provider_quorum` il fornitore (devloop/config.py:596).

- (a) **Solo a runtime:** le regole si applicano ai profili effettivi del grado della PR, come oggi ai modelli di fallback. Una scala che produce un conflitto si scopre su una PR, che va all'operatore come `select_pool_provider`.
- (b) **Solo all'avvio:** ogni modello di ogni grado di un reviewer deve differire da ogni modello di ogni grado di ogni agent che può implementare; poi a runtime nessun controllo in più.
- (c) **Tutte e due:** (b) come rifiuto all'avvio, (a) come garanzia a runtime, perché gli autori effettivi (fixer, sync, riserve usate) si conoscono solo per PR.

**Raccomandazione: (c).** Il controllo all'avvio rende impossibile il caso più probabile: per esempio `claude-implementer` con Sonnet al grado `small` e `claude-reviewer` con Sonnet al grado `normal` sarebbero lo stesso modello, e `another_model` del reviewer di soli finding cadrebbe. Il controllo a runtime resta quello che garantisce la regola, come per il divieto dei fallback (ADR 0005, D8). La regola stessa non cambia: cambia solo su quali modelli si applica.

**D-B. Riserva di `agy-reviewer` nel gruppo "Claude e GPT" di agy e regola per fornitore (ADR 0005, D8).**

Una riserva in un altro gruppo di agy è una riserva vera contro la quota di "Gemini". Un modello Claude di agy, però, è dello stesso fornitore di `claude-implementer` e di `claude-reviewer`.

- (a) **D8 com'è:** la riserva Claude di agy è un fallback di un altro fornitore. Con `fallback_provider_ban` acceso l'avvio la rifiuta, perché claude può implementare (devloop/config.py:895-915); spento, su una PR di claude agy rivedrebbe con un modello Claude il codice di un modello Claude, che è il rischio che D8 vuole evitare.
- (b) **Un'eccezione a D8 per i gruppi di quota:** ammessa, e su una PR di claude esclusa a runtime. Serve allora solo sulle PR di codex, e richiede di riscrivere D8 sul posto nell'ADR 0005.
- (c) **Nessuna riserva Claude per agy.** La riserva contro la quota di "Gemini" è il pool: `claude-reviewer`, con la quota separata di Claude Code, già in ultima posizione (ADR 0005, D8), che la memoria dei gruppi della sezione 3.3 fa entrare al round successivo senza un turno perso. Se il gruppo "Claude e GPT" offre un modello GPT con un nome diverso da quello di `codex-reviewer`, può essere una riserva di agy con `provider = "openai"`, ammessa da D8 così com'è.

**Raccomandazione: (c).** Non cambia D8, non aggiunge un reviewer Claude che il pool ha già, e la riserva vera contro la quota esiste già nel pool con la memoria dei gruppi. Su una PR di codex, una riserva GPT di agy sarebbe dello stesso fornitore dell'autore: con `fallback_provider_ban` acceso il divieto la esclude, come qualunque fallback.

**D-C. La strada per leggere la quota di agy.**

- (a) **Nessuna lettura:** solo l'errore di quota, con la memoria dei gruppi e la ricarica annunciata. Costo nullo, nessuna fragilità nuova, nessun permesso. Lo spostamento del grado per la quota ([domanda D-H](#domande-riservate-alloperatore)) non varrebbe per agy, che è proprio l'agent per cui servirebbe.
- (b) **Uno script dell'host, con un utente già configurato con lo stesso account** (per esempio quello dell'operatore): apre agy in un terminale virtuale, manda `/usage`, legge lo schermo e scrive in un file letto da devloop le sole percentuali e ricariche per gruppo. Nessun onboarding nuovo, ma un ruolo di servizio che gira con l'utente dell'operatore: mescola i perimetri degli utenti di sistema.
- (c) **Uno script dell'host con l'utente degli agent**, dopo un passo dell'host che fa una volta l'onboarding della sessione interattiva (schema dei colori, **senza** consenso alla raccolta dei dati di interazione) e rimette in sola lettura il `settings.json` di agy. Lo script gira con un timer, non a ogni turno (una lettura ogni ora basta per una soglia settimanale), con un tempo massimo, e scrive in un file dello `state_dir` le percentuali e le ricariche per gruppo, con l'ora della lettura. devloop la usa solo se più recente di `max_age_hours`; altrimenti è (a), con l'avviso `quota_stale`.

Pesi: (b) e (c) sono fragili a ogni cambio dell'interfaccia di agy (testo dello schermo, tasti); il parser rifiuta ciò che non riconosce, e una lettura rifiutata vale come assente, mai come un valore. Nessuna delle due manda un prompt al modello, quindi non consuma quota. (c) tocca il `settings.json` degli agent, che oggi è in sola lettura per scelta: il passo dell'host lo rimette com'era e `check-host.sh` lo verifica.

**Raccomandazione: (c), in due tempi.** Prima (a), che non chiede nulla all'host e vale comunque (la memoria dei gruppi); poi (c), con il passo dell'host in una sezione di `ops/host/migrate.md` e lo script in `ops/host/`, che rende applicabile ad agy lo spostamento del grado per la quota, se l'operatore lo sceglie (D-H). Un guasto della lettura riporta ad (a), senza fermare nulla. Con l'opzione (a) di D-H la lettura serve solo agli avvisi della [sezione 4.5](#45-soglie-e-avviso-al-supervisore), e (a) di questa domanda basta.

**D-D. La soglia della quota rimasta**, se l'operatore sceglie l'opzione (b) di D-H: `shift_percent = 30` della finestra settimanale del gruppo, con la ricarica a più di 24 ore ([sezione 5.4](#54-quota-rimasta)). Alternative: una soglia sola senza la condizione sulla ricarica (più semplice, ma risparmia anche quando non serve); una soglia sul ritmo (quota rimasta contro tempo rimasto della finestra), più precisa e più difficile da verificare. **Raccomandazione:** la soglia proposta, nel file di progetto, rivedibile con i dati.

**D-E. La forma** ([sezione 1](#1-forma-un-adr-nuovo)): un ADR nuovo, che non modifica l'ADR 0005. **Raccomandazione:** questa.

**D-F. Forza della review: il grado può far scegliere un modello più leggero a un reviewer, o solo all'implementer?**

- (a) **Solo all'implementer e ai fixer.** I reviewer lavorano sempre almeno a `normal`: la forza della review non dipende mai dal grado. Per agy, che oggi fa solo review, la scala non farebbe risparmiare quota, cioè cadrebbe lo scopo per cui l'issue la chiede accesa.
- (b) **Anche ai reviewer, solo per il grado `small`, con le eccezioni della [sezione 5.3](#53-quando-il-grado-piccolo-non-vale):** mai sulle PR di livello di review 2, con implicazioni di sicurezza, che toccano `operator_only_paths` (compresi i file di istruzioni) o la policy di fiducia. Le eccezioni le applica devloop dal diff e dai record.
- (c) **Anche ai reviewer, a ogni grado, senza eccezioni proprie:** la scala vale per tutti come la dichiara la configurazione. Il risparmio più grande, ma una PR delicata e piccola potrebbe avere solo review leggere.

**Raccomandazione: (b).** Fa risparmiare quota proprio dove l'issue lo chiede (agy, che fa solo review), e lascia la review forte dove un errore costa di più. Le eccezioni non dipendono dal giudizio di un agent né dalla label. È una scelta sulla scelta dei reviewer (policy di fiducia, punto 4): la PR che la attua la mergia l'operatore.

**D-G. Chi può mettere o correggere la label del grado** (`grade:small`, `grade:normal`, `grade:large`, [sezione 5.2](#52-chi-assegna-il-grado)).

- (a) **Solo gli utenti fidati** (`trusted_users`).
- (b) **Gli utenti fidati, il supervisore e il coordinatore**, con le stesse regole delle label `agent:ready` e di priorità che i due ruoli già mettono ([guida](../devloop/guide.md#labels-from-the-supervisor)): quella del supervisore e del coordinatore conta solo su issue e PR di un utente fidato o di un'app di devloop.
- (c) **Come (b), ma i ruoli possono solo alzare il grado**; abbassarlo resta agli utenti fidati.

**Raccomandazione: (b).** Supervisore e coordinatore seguono già la coda e correggono le label di prontezza e di priorità; il grado è dello stesso tipo. Abbassare il grado non tocca i casi delicati, perché le eccezioni di D-F prevalgono sulla label. (c) aggiunge una regola in più per un rischio che le eccezioni coprono già.

**D-H. La quota rimasta sposta il grado?** ([sezione 5.4](#54-quota-rimasta))

- (a) **No.** Il grado dipende solo dal lavoro. La quota agisce solo con la memoria dei gruppi (quota esaurita, [sezione 3.3](#33-comportamento)) e con gli avvisi al supervisore ([sezione 4.5](#45-soglie-e-avviso-al-supervisore)).
- (b) **Sì, solo verso il basso e solo per gli agent con la scala accesa:** sotto una soglia della quota settimanale del gruppo (domanda D-D) i lavori `normal` passano al modello del grado `small`. Le eccezioni di D-F restano, `large` non scende, e senza una lettura valida la quota non sposta nulla.
- (c) **Sì, in tutte e due le direzioni:** con molta quota rimasta anche i lavori `small` salgono a `normal`. Consuma la quota che resta, e cambia il profilo dei reviewer secondo un valore dell'account invece che del lavoro.

**Raccomandazione: (b).** È quello che serve ad agy, la cui quota finisce per prima: rallenta il consumo prima che finisca, invece di scoprirlo con un errore. Per agy richiede una lettura della quota (D-C, opzione (c)); senza, si comporta come (a).

Restano valide tutte le decisioni riservate degli ADR 0001, 0002, 0005, 0006, 0008 e 0009.

## 7. Piano delle issue

Ogni passo è un'issue con una PR di dimensione rivedibile, aperta dopo l'approvazione di questo ADR, che ne cita la sezione. Le PR che toccano `devloop/config.py` o `devloop/config.toml` sono fra i percorsi delle deleghe (devloop/supervision.py:229-230): il merge delegato le rifiuta.

| Passo | Titolo | Contenuto | Dipende da | Passi dell'operatore |
|---|---|---|---|---|
| Q10-1 | feat(devloop): gruppi di quota e riserve di un altro gruppo | `quota_group` con i default della sezione 3.1; `quota_patterns`; memoria dei gruppi; salto delle riserve dello stesso gruppo per la quota; memoria per ogni agent; salto del reviewer senza quota a ogni assetto; `devloop fallback reset` dei gruppi; avviso all'avvio per le riserve tutte nello stesso gruppo; reference e protocollo | approvazione dell'ADR; #768 | Merge dell'operatore (scelta dei reviewer). Nessun passo sull'host: le chiavi nuove hanno default, e il file della memoria già scritto si legge |
| Q10-2 | feat(devloop): uso della quota di claude dai turni | `--output-format stream-json --verbose`, risultato dall'evento `result`, finestre dall'ultimo `rate_limit_event`; campo `quota` del record del turno e stato dei gruppi nello `state_dir`; test sugli output registrati | Q10-1 | — |
| Q10-3 | feat(devloop): uso della quota di codex dai turni | Verifica degli eventi `rate_limits` sullo stdout di `codex exec --json`; lettura da lì o dal file della sessione del turno; campo `quota` e stato dei gruppi | Q10-1 | — |
| Q10-4 | feat(devloop): soglie della quota e avviso al supervisore | `[quota]` nel file di progetto; avvisi `quota_week`, `quota_short`, `quota_exhausted`, `quota_stale` con il meccanismo di #761; runbook del supervisore | #761; Q10-2 o Q10-3 | — |
| Q10-5 | feat(devloop): grado del lavoro | `grade` e `security` nello schema e nel prompt del preflight; grado della PR dal diff; label `grade:*` con le regole scelte in D-G; eccezioni della sezione 5.3; grado che non scende; registrazione della sezione 5.5 | approvazione dell'ADR; D-F; D-G | Tocca `devloop/prompts/preflight.md`, fra i percorsi della policy di fiducia: merge dell'operatore. Le tre label si creano sul repository |
| Q10-6 | feat(devloop): modello ed effort per grado | Scala `[agents.<key>.grades.*]`, vincoli all'avvio della sezione 5.1; scelta del profilo per implementer, fixer e, secondo D-F, reviewer; versione della policy; controlli di D-A | Q10-5; #768; D-A; D-F | Merge dell'operatore (quorum e scelta dei reviewer) |
| Q10-7 | feat(devloop): la quota rimasta sposta il grado | Sezione 5.4 secondo D-H, con la soglia di D-D, solo con la scala accesa e con una lettura valida | Q10-4; Q10-6; D-H; D-D | — |
| Q10-8 | ops: lettura della quota di agy | Secondo D-C. Con (c): script in `ops/host/`, sezione di `ops/host/migrate.md` per l'onboarding senza consenso, la sola lettura del `settings.json` e il timer, controllo in `check-host.sh`; devloop legge il file con `max_age_hours` | Q10-1; Q10-4; D-C | Passo sull'host (`host_step`), con il loop fermo |
| Q10-9 | config: scala per grado di `agy-reviewer` | La scala di agy in `devloop/config.toml` (o nell'overlay, scelta dell'operatore), con il modello leggero del gruppo "Gemini"; riserve secondo D-B | Q10-6; Q10-1 | Si accende con nessuna PR vicina al merge (cambia la versione della policy) |

Ordine: Q10-1 subito, perché vale anche senza lettura e senza gradi. Q10-2, Q10-3 e Q10-5 sono indipendenti fra loro. Q10-6 segue Q10-5 e la decisione D-A; Q10-9 la accende per agy. Q10-4 aspetta #761. Q10-8 è il secondo tempo di D-C, opzione (c): fino al suo passo sull'host agy resta senza lettura. Q10-7 chiude (D-H, opzione (b)).

Passi riservati all'operatore, fuori dalle PR: il merge di questo ADR (`docs/adr/` è in `operator_only_paths`), le risposte alle domande da D-A a D-H (date il 2026-12-02, [sezione 6](#decise-dalloperatore-il-2026-12-02)), il merge di Q10-5 e Q10-6, il passo sull'host di Q10-8, e l'accensione della scala per ciascun agent (Q10-9, e per claude e codex solo se lo vuole).

## 8. Alternative scartate

- **Riscrivere sul posto D7 e le riserve dell'ADR 0005** ([sezione 1](#1-forma-un-adr-nuovo)).
- **Gruppo di quota per agent**: le riserve di agy stanno in due gruppi ([sezione 3.1](#31-dichiarazione)).
- **Tutte le indisponibilità come quota**: un modello ritirato renderebbe non disponibile un gruppo intero, e salterebbe riserve valide (#763).
- **Un turno minimo per leggere la quota di claude**: consuma la quota che misura ([sezione 4.1](#41-claude-code)).
- **Stimare la quota di agy dai token dei turni** (agy riporta `usage`): i limiti del gruppo non sono pubblicati, e l'uso fuori da devloop dello stesso account non si vede. Darebbe un numero senza fondamento.
- **Grado scelto dall'agent stesso nel turno**: il turno parte già con un modello, e un agent che sceglie la propria forza di review non è un controllo.
- **Grado che scende quando il diff si restringe**: cambierebbe i reviewer a metà, e un'approvazione data con il modello più forte resta valida ([sezione 5.2](#52-chi-assegna-il-grado)).
- **Effort sotto `high` per il grado piccolo**: contro il limite dell'operatore sull'effort delle review (#123) e delle riserve (devloop/config.py:33). Il risparmio viene dal modello.

Le alternative delle domande D-A–D-H che l'operatore non ha scelto sono nella [sezione 6](#decise-dalloperatore-il-2026-12-02).

## Precedenti

- [ADR 0005](0005-deleghe-e-ruoli-degli-agent.md#4-decisioni-riservate-alloperatore): D7 (selezione dell'implementer), D8 (fornitori, terzo reviewer, divieto dei fallback, reviewer di soli finding di #416), D10 (tutto spento per default).
- [ADR 0009](0009-documentazione-audit-e-limiti-di-crescita.md#41-dove-va-un-contenuto-nuovo): dove va una decisione nuova.
- #121 e #151: le riserve e la memoria dei modelli non disponibili.
- #763 e la PR #768: modello ed effort separati nel profilo di agy.
- #761: misure e avviso al supervisore sul costo dei test.
- #66: livello di review per complessità (chiusa): decideva il numero di review, non il modello.
- Il [ciclo degli ADR](README.md#ciclo-di-un-adr).
