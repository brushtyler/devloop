# ADR 0009: secondo audit della documentazione di devloop e struttura con limiti di crescita

- **Stato:** proposto.
- **Fase:** design (#755).
- **Data:** 2026-12-01.
- **Base verificata:** `main` al commit a75e0d4.

## Contesto

- L'[ADR 0003](0003-struttura-della-documentazione.md) (#205, approvato il 2026-11-17) ha diviso `docs/devloop.md` in guida, reference e protocollo. Due settimane dopo la documentazione è di nuovo cresciuta per accumulo: ogni issue aggiunge un paragrafo, e raramente qualcuno riscrive o toglie quello che la stessa issue ha reso falso o inutile.
- La crescita, in parole, dalla nascita di ciascun file al commit a75e0d4:

| File | Nato con | Parole alla nascita | Parole oggi | Fattore | Byte oggi |
|---|---|---:|---:|---:|---:|
| `docs/devloop/guide.md` | 61df615 (2026-11-17) | 9.784 | 51.544 | ×5,3 | 333.859 |
| `docs/devloop/reference.md` | 61df615 (2026-11-17) | 8.221 | 36.302 | ×4,4 | 233.460 |
| `docs/devloop/protocol.md` | 61df615 (2026-11-17) | 5.350 | 27.177 | ×5,1 | 167.578 |
| `ops/README.md` | 074b4fe (2026-11-18) | 2.318 | 19.879 | ×8,6 | 146.696 |
| `ops/host/migrate.md` | 074b4fe (2026-11-18) | 701 | 39.535 | ×56 | 296.011 |
| `docs/devloop/quickstart.md` | a3e34c0 (2026-11-21) | 2.020 | 4.961 | ×2,5 | 35.586 |
| `docs/devloop/roles/coordinator.md` | 567bda1 (2026-11-22) | 499 | 9.153 | ×18 | 59.493 |
| `docs/devloop/roles/supervisor.md` | 567bda1 (2026-11-22) | 548 | 6.004 | ×11 | 39.466 |
| `docs/devloop/roles/host.md` | 567bda1 (2026-11-22) | 607 | 1.573 | ×2,6 | 10.021 |

- Gli effetti:
  - **per l'operatore** la guida non si legge più, e le procedure dell'host stanno in quattro posti (guida, `ops/README.md`, `ops/host/migrate.md`, guida rapida);
  - **per gli agent dei turni** la voce generica `"devloop/"` di `[docs.map]` mette la guida intera, 51.544 parole, fra i documenti di ogni modifica sotto `devloop/` (ops/host/ssdlc/project.toml:103);
  - **per i ruoli** il runbook intero è il primo messaggio di ogni sessione (ops/host/start-role.sh:226-254): il coordinatore parte con 59 KB di istruzioni, quasi metà del limite del kernel oltre il quale `start-role.sh` rifiuta di avviare la sessione (ops/host/start-role.sh:256-264, 128 KiB);
  - **per la coerenza** convivono frasi valide e superate, la stessa regola scritta in più posti con parole diverse, e descrizioni che presuppongono un solo assetto dei ruoli (#751).

Questo ADR contiene solo analisi e proposta: **non sposta e non riscrive nessun documento esistente**, salvo la sua riga nell'indice degli ADR. Le scelte che cambiano la sezione 2 dell'ADR 0003 sono dell'operatore: sono presentate come proposte, con le alternative, in [Decisioni riservate all'operatore](#decisioni-riservate-alloperatore). L'attuazione si fa dopo, con issue separate (sezione 5).

## Metodo

- **Perimetro.** I file di `docs/devloop/` e `docs/devloop/roles/`, `ops/README.md`, `ops/host/migrate.md`, `README.md` e `AGENTS.md`, come chiede l'issue; per contesto anche `docs/devloop.md`, `docs/development.md` e `docs/architecture.md`, che `[docs.map]` e i test legano agli altri. Gli ADR restano fuori dall'audit dei contenuti: sono registri di decisioni.
- **Verifica.** Ogni affermazione sul comportamento è confrontata con il codice del commit a75e0d4, aprendo file e riga: script di `ops/host/`, moduli di `devloop/`, `scripts/`, workflow e test. I riferimenti hanno la forma file:riga di quel commit. Le issue non sono state rilette su GitHub: valgono il testo di #755, il repository e i messaggi dei commit.
- **Lettura.** Letti per intero i tre runbook, l'inizio della guida e le sezioni di guida, reference, `ops/README.md` e `ops/host/migrate.md` citate qui sotto; il resto è stato esaminato per titoli, dimensioni e ricerche mirate (frasi di stato, numeri di issue, i termini di ciascuna regola in tutti i file). Gli elenchi delle sezioni 2.1-2.4 sono quindi **un campione verificato, non un censimento**: le regole della sezione 4 servono anche a trovare il resto.
- **Dettagli dell'host.** Alcuni passi citati contengono valori dell'installazione reale: qui si nominano con file e riga, senza riportarne il contenuto ([AGENTS.md](../../AGENTS.md#dettagli-dellhost-nei-testi-pubblici)).
- **Nomi.** C contraddizioni, S parti superate, D duplicati (sezione 2); Q passi del piano (sezione 5); P decisioni dell'operatore.
- **Pubblico.** **O** operatore; **H** agent dell'host; **R** ruoli (supervisore, coordinatore); **T** agent dei turni (implementer, reviewer, preflight, conclave); **S** sviluppatori di devloop, persone o agent.

## 1. Inventario

| File | Righe | Parole | Pubblico | Scopo | Chi lo legge in automatico |
|---|---:|---:|---|---|---|
| `README.md` | 68 | 729 | chi arriva, S | Presentazione, stato, direzione, indice | La sezione "Developing SSDLC" è fra le istruzioni dei prompt implement, preflight, review, advisory e conclave (`[prompts] instructions`, ops/host/ssdlc/project.toml:71). `tests/test_readme_structure.py` ne fissa la lunghezza (al più 120 righe) e alcune frasi |
| `AGENTS.md` | 112 | 1.994 | T, R, H, S | Regole per ogni agent: intestazione, autori non fidati, dettagli dell'host, identità GitHub e script dei token | `CLAUDE.md` lo include (`@AGENTS.md`): ogni sessione di Claude Code nel repository o in un suo worktree lo carica. È in `[prompts] instructions` e `fix_instructions` (project.toml:71-72), e in `[docs.map]` per `scripts/agent-token.py` e `scripts/supervisor-token.py` (project.toml:135-136). In `operator_only_paths` e `sensitive_paths` |
| `docs/devloop.md` | 29 | 264 | O, S | Indice delle pagine di `docs/devloop/` | Nessuno. `tests/test_doc_links.py` lo vuole sotto le 30 righe |
| `docs/devloop/guide.md` | 4.419 | 51.544 | dichiarato O e supervisore (guide.md:9); di fatto anche il coordinatore, che vi verifica i comandi (coordinator.md:121-125, :801-802), e T | Ciclo, label, comandi `/devloop`, escalation, merge, avvisi, uso, sorveglianza, installazione completa, pin, limiti | `[docs.map]`: `"devloop/"`, cioè ogni file di `devloop/`, e `scripts/devloop-pinned` (project.toml:103, :130). I messaggi e i commenti del codice ne citano le sezioni per titolo: devloop/notify.py:4, scripts/devloop-pinned:64, ops/host/check-host.sh:368, ops/lib.sh:1262, devloop/config.toml:3, :210, :222, :415, ops/host/config.local.toml.example:8 e :68. Sei ancore citate dagli ADR |
| `docs/devloop/reference.md` | 3.041 | 36.302 | O, T, S | Chiavi di configurazione, test locali, mappa, budget, agent e modelli, livelli di review, identità e app | `[docs.map]`: 21 chiavi, da `devloop/config.py` ai moduli `dispatch_*` e agli script dei token (project.toml:104-126, :135-136) |
| `docs/devloop/protocol.md` | 2.050 | 27.177 | T, S, R (che leggono i record) | Sync, round, marker e record, review strutturata, attribuzione, journal, evidenze | `[docs.map]`: 15 chiavi (project.toml:106, :113-127). Un'ancora citata dagli ADR |
| `docs/devloop/quickstart.md` | 609 | 4.961 | O, H | Un progetto nuovo dall'inizio al servizio attivo (ADR 0006, R9) | È fra gli input dell'agent dell'host (host.md:20-21); `tests/test_devloop_quickstart.py` ne carica gli esempi |
| `docs/devloop/roles/coordinator.md` | 815 | 9.153 | R | Runbook del coordinatore | Primo messaggio intero di ogni sessione (start-role.sh:207-254), con il limite del kernel (start-role.sh:256-264). I titoli "At startup", "Channel", "Watching" e "GitHub" sono chiavi del messaggio di avvio (start-role.sh:241-243), "Stopped roles" dei messaggi del watchdog (ops/host/role-watchdog.sh:489-493). `[tests.dir_modules]` lo lega a `test_ops` (project.toml:53). Quattro ancore citate dagli ADR |
| `docs/devloop/roles/supervisor.md` | 560 | 6.004 | R | Runbook del supervisore | Come il coordinatore. Quattro ancore citate dagli ADR |
| `docs/devloop/roles/host.md` | 156 | 1.573 | H | Runbook dell'agent dell'host | Primo messaggio della sessione `host` (start-role.sh:207). Un'ancora citata dagli ADR |
| `ops/README.md` | 1.966 | 19.879 | O, H | Installazione da una VM vuota, ruoli, migrazione, altro progetto, più progetti | Input dell'agent dell'host (host.md:20-21); i messaggi degli script ne citano i passi (start-role.sh:211, :219). Nessuna voce di `[docs.map]`: `ops/` ha solo `[tests.dir_modules]` (project.toml:52). Due ancore citate dagli ADR, in cinque link |
| `ops/host/migrate.md` | 4.846 | 39.535 | H, O | Spostare l'host, e un passo per ogni cambio con un passo sull'host (una sezione per issue) | Il `host_step` delle PR ne nomina le sezioni (devloop/prompts/implement.md:50, devloop/prompts/fix.md:62, devloop/prompts/review.md:52). Titoli di sezione citati dal codice (devloop/config.py:1774 e :2342, devloop/dispatcher.py:378 e :572, devloop/\_\_main\_\_.py:74 e :91, ops/lib.sh:1417, check-host.sh:260 e :734), dai test (tests/test_engine_removed.py:20, tests/test_devloop_repo_rename.py:233, tests/test_devloop_rest.py:310, tests/test_devloop_agent_user.py:1074) e dagli ADR (sette ancore); `devloop --project <progetto> maintenance start "<sezioni>"` registra i titoli eseguiti (ops/host/devloop-command:280-309) |
| `docs/development.md` | 128 | 1.199 | S | Test, test della documentazione, CI, mappa, controller fissato | `[docs.map]` per `scripts/run-tests.py` (project.toml:131); sezioni fissate da `tests/test_readme_structure.py` |
| `docs/architecture.md` | 208 | 2.278 | S | Componenti, porte e adattatori, confine di devloop | `[docs.map]` per `devloop/ports.py` e `devloop/github.py` (project.toml:128-129); titoli fissati da tests/test_doc_links.py:447-464 |

**Vincoli che una ristrutturazione deve rispettare.**

- **Test che leggono i documenti.** Nominano la guida 40 moduli di test, la reference 22, il protocollo 13, i runbook 10, `ops/host/migrate.md` 15, `ops/README.md` 6, la guida rapida 5. Molti cercano una sezione per titolo, con `plan_section()` di `tests/doc_contracts.py` o con `text.index('#### …')`: per esempio tests/test_devloop_pin.py:1454-1471, tests/test_devloop_reload.py:237, tests/test_devloop_continuous.py:1044-1052, tests/test_devloop_supervision.py:1237-1243, tests/test_devloop_watch.py:1883, tests/test_ops.py:2224. tests/test_doc_links.py:425-445 fissa i titoli di livello 2 di guida, reference e protocollo, e tests/test_devloop_docs.py:346-370 che le modalità di merge si descrivano una volta.
- **Ancore citate dagli ADR.** Gli ADR puntano a 6 ancore della guida, 1 del protocollo, 9 dei runbook, 7 di `ops/host/migrate.md` e 2 di `ops/README.md`. `tests/test_doc_links.py` le controlla anche negli ADR, e un ADR non si riscrive: sotto `docs/adr/` si aggiungono righe. Un'ancora che si sposta deve restare risolvibile: un titolo che resta, o un `<a id="…">` nella nuova sede, che il test accetta.
- **Titoli come chiavi.** I titoli di `ops/host/migrate.md` li nominano il `host_step` delle PR già mergiate, il codice, i test e la manutenzione dell'host. I titoli "At startup", "Channel", "Watching", "GitHub" e "Stopped roles" dei runbook li nominano gli script dell'host.
- **`[docs.map]` e `[prompts]` sono sull'host.** Dall'ADR 0006, R3 stanno nel file di progetto dello `state_dir` (`ops/host/ssdlc/project.toml` ne è l'esempio): cambiare una voce della mappa, o il nome della sezione del README in `[prompts] instructions`, è un passo sull'host.

## 2. Audit dei contenuti

### 2.1 Contraddizioni

Due testi dicono cose diverse sulla stessa regola. Per ciascuna, quale è giusta secondo il codice e la proposta.

| # | I testi | Il codice | Proposta |
|---|---|---|---|
| C1 | **Quando e come si fa un passo sull'host.** ops/host/migrate.md:1616-1618 e ops/README.md:1630-1631: la PR dice "che cosa fare **prima del merge**, con i comandi completi". guide.md:4291-4306, migrate.md:1667-1679 (la stessa sezione), ops/README.md:197-202 e i prompt (devloop/prompts/implement.md:50, devloop/prompts/fix.md:62, devloop/prompts/review.md:52): il `host_step` nomina una sezione o uno script, **mai comandi liberi**; devloop mergia, e l'agent dell'host esegue il passo **dopo il merge**, prima del pin | devloop/dispatch_merge.py:1239-1242 e :1373-1440: la PR si mergia, devloop trattiene il pin automatico e pubblica l'allarme. Giusti la guida, i prompt e migrate.md:1667-1679 | Riscrivere migrate.md:1616-1618 al presente (la PR dichiara il `host_step`; il passo si esegue dopo il merge, prima del pin); al posto di ops/README.md:1630-1631 un rimando. Sede unica della regola: "Ogni cambio con un passo sull'host" di `ops/host/migrate.md`, già indicata così da host.md:86 |
| C2 | **Il supervisore senza coordinatore** (#751). supervisor.md:27-28 e :90-97 (si parla solo con il coordinatore, interfaccia dell'operatore), :206-256 (il riposo aspetta la sentinella), :308-345 (il watchdog segnala i ruoli fermi): il runbook presuppone il coordinatore. ops/README.md:17 ("I quattro ruoli"), con il passo 10 "Coordinatore (facoltativo)", e quickstart.md:71 (l'esempio è senza coordinatore) lo danno per facoltativo | ops/host/check-host.sh:678-683 e :724-730: senza coordinatore non ci sono né il watchdog né la sentinella; ops/host/setup-supervisor.sh:141 installa al suo posto la pulizia della casella. Giusto il codice: il runbook descrive un solo assetto | Il runbook dice cosa cambia senza coordinatore (il canale con l'operatore, niente riposo, nessun watchdog), come deciso in #751. Le procedure di riposo, pausa, manutenzione e watchdog escono dal passo 10 "facoltativo" di `ops/README.md` (D2) |
| C3 | **L'identità del supervisore senza la sua app.** AGENTS.md:105, ultima frase: con `[roles.supervisor]` spenta il supervisore "firma con l'app dell'agent indicato in `roles.supervisor`". ops/README.md:55-58 e supervisor.md, "GitHub": la sessione parte solo con la tabella, e il supervisore usa la propria app | devloop/config.py:1898-1909 accetta ancora `roles.supervisor` come chiave di un agent; ops/host/start-role.sh:10-12 e :139-140 rifiutano di avviare la sessione senza la tabella. Giusti entrambi, ciascuno per sé: devloop riconosce un assetto che le procedure dell'host non avviano più | Una sede sola, "The supervisor app" della reference, che dica quali assetti devloop accetta e quali le procedure avviano; AGENTS.md rimanda. Se l'assetto senza tabella resti supportato è una scelta dell'operatore (#751) |
| C4 | **Valori dell'installazione reale nei documenti.** AGENTS.md:58-69 vieta nei testi pubblici i valori dell'installazione reale (percorsi assoluti dell'host, utenti dei ruoli, directory di stato e casella), salvo i default documentati. Riportano invece valori dell'installazione di questo repository: migrate.md:3-6 e :8-16 (fra questi il percorso del checkout dell'operatore, che non è un default), ops/README.md:130, supervisor.md:53-54 e :168-169, coordinator.md:66-68 e :211-213, host.md:36-37, guide.md:3062-3063, :3397 e :3417 | Il codice copre ciò che devloop pubblica (`devloop/redact.py`; reference, "Host details in the published texts") e l'output di `check-host.sh`, non i documenti del repository. Giusta la regola di AGENTS.md; molti di quei valori coincidono però con i default con `PROJECT=devloop` | Al posto dei valori, i nomi dei parametri di `ops/params.env.example`; il percorso del checkout dell'operatore si toglie comunque. Se i valori derivati dai default restino ammessi è la decisione P5 |
| C5 | **Gli stati del watchdog dei ruoli.** ops/README.md:1326: il watchdog vede ogni ruolo "in tre stati" (attivo, a riposo, fermo). supervisor.md:310-312 e coordinator.md:392-394: cinque stati, con "in pausa" e "in manutenzione" | ops/host/role-watchdog.sh:35 e :42: anche gli stati in pausa (#685) e in manutenzione (#705). Giusti i runbook | Gli stati del watchdog in una sede sola (la parte comune dei runbook o la reference, P6), che `ops/README.md` cita |

### 2.2 Parti superate

Testi che descrivono un comportamento cambiato o tolto, o come futuro qualcosa che c'è già.

| # | Dove | Cosa dice | Il codice o lo stato di `main` | Proposta |
|---|---|---|---|---|
| S1 | docs/development.md:87 | Il secondo job di `test.yml`, `Isolated A5 Recovery Benchmark`, "the operator removes it" | .github/workflows/test.yml:12-14 ha un solo job, `test`. La frase è fissata da tests/test_readme_structure.py:54 | Togliere la frase e la sua voce nel test |
| S2 | README.md:20 (seconda frase), guide.md:6-7 | L'uso su altri repository "is planned"; devloop "configured for this repository only" | La guida rapida (ADR 0006, R9), ops/README.md:1633-1818 ("Un altro progetto") e :1819 ("Più progetti sullo stesso host"), i progetti a un tag (#666, #687) | Scrivere lo stato di oggi; la prima frase di README.md:20 resta (la fissa tests/test_readme_structure.py:24-28) |
| S3 | README.md:51 | Elenca gli ADR 0001, 0002, 0003 e 0007 | `docs/adr/README.md` ne elenca otto | Un rimando all'indice degli ADR, che resta l'unico elenco |
| S4 | README.md:53, "Developing SSDLC" | Il nome del vecchio prodotto | Il prodotto è devloop (ADR 0007, R4), e docs/development.md:1 si intitola "Developing devloop". Il titolo è una chiave: `[prompts] instructions` (project.toml:71) e tests/test_readme_structure.py:44 | Decisione P7; la rinomina è un passo sull'host |
| S5 | supervisor.md:9-11, coordinator.md:9-11 | Una parte marcata "(from #N)" vale solo "until that code is merged and pinned" | Il codice delle parti marcate c'è: #593 (devloop/notify.py:1) a supervisor.md:118, coordinator.md:150 e host.md:132; #604 (devloop/\_\_main\_\_.py:1215) a coordinator.md:22 e :541; #607 (devloop/markdown.py:934) a coordinator.md:23; #595 (devloop/dispatcher.py:1913) a coordinator.md:27, :547-548 e :708-712; #690 (devloop/\_\_main\_\_.py:1008) a coordinator.md:625 | Togliere la convenzione e i marcatori. coordinator.md:708-710 ("with your own label from #595; until then, through the supervisor") descrive un caso che non esiste più |
| S6 | coordinator.md:213; coordinator.md:243-244 e supervisor.md:195-196; ops/README.md:175 | `coordinator-wait.sh`, "the wake-up of before"; "You no longer run `devloop watch` through sudo" | Il risveglio è `role-wait.sh` (#602, #683) | Descrivere solo il comando di oggi; `coordinator-wait.sh`, se resta, in una riga della reference |
| S7 | ops/README.md:1 e :6; guide.md:3392 | "ricreare l'installazione di devloop e del supervisore"; "l'installazione in uso dal 2026-11-18"; "The installation in use since 2026-11-16 (#185)" | L'installazione ha quattro ruoli e più progetti per host (#629, #643) | Titolo e apertura per ciò che la guida copre oggi, senza date |
| S8 | docs/devloop.md:26-29 | Come si è fatta la divisione del 2026-11-17 (#262, #273) | Storia | Togliere: sta nell'ADR 0003 e nella storia di git |
| S9 | guide.md:3420-3422 | "Until #563 the clone kept the path of before the rename" | Storia del solo host di questo repository | Togliere |

### 2.3 Duplicati

La stessa regola spiegata in più posti, con la proposta della sua sede unica. Altrove resta una frase con il rimando.

| # | Regola | Dove (file:righe) | Sede unica proposta |
|---|---|---|---|
| D1 | **Canale fra i ruoli e casella** (formato dei messaggi, `mailbox.sh`, `to-operator/`, pulizia di `done/`) | supervisor.md:43-116; coordinator.md:56-148; ops/README.md:134-195; host.md:31-53 | Parte comune dei runbook per ciò che un ruolo fa (P6); `ops/README.md` per l'installazione (gruppo, permessi, timer) |
| D2 | **Riposo, pausa, manutenzione, ruoli fermi** | supervisor.md:206-345; coordinator.md:266-430; guide.md:3066-3159; reference.md:367-408; ops/README.md:1220-1459, paragrafi dentro il passo 10 "Coordinatore (facoltativo)", a cui rimandano guide.md:3075, :3120 e :3148; migrate.md:633-966; host.md:80-104 | Reference per il comportamento di `devloop run` e le chiavi (`rest_dir`, `rest_wake_timeout`); `ops/README.md`, in una sezione sua fuori dal passo 10, per sentinella, watchdog e comandi dell'host; la parte comune dei runbook per ciò che fa il ruolo; nella guida un paragrafo per l'operatore. Le precisazioni dell'ADR 0002 restano il registro delle decisioni |
| D3 | **Avvisi all'operatore** (menzioni, `devloop notify`, Telegram, advisory) | guide.md:2516-2633; reference.md:277-316; supervisor.md:118-137; coordinator.md:150-174; host.md:130-138; migrate.md:4365-4464. La preparazione del bot è scritta due volte: guide.md:2587-2603 e migrate.md:4427-4458 | Guida: la tabella "cosa va dove"; reference: comando e chiavi; `ops/host/migrate.md`: la preparazione del canale; runbook: una riga ciascuno |
| D4 | **Dettagli dell'host fuori dai testi pubblici** | AGENTS.md:58-69; reference.md:2041-2111; guide.md:2627-2633; coordinator.md:171-174, :480-490 e :778-785; supervisor.md:135-137; host.md:123-131; migrate.md:3487-3569 | AGENTS.md per la regola; reference per i meccanismi (sostituzioni, `--allow-host-details`); runbook: solo il compito del ruolo |
| D5 | **Identità e token delle app dei ruoli** | AGENTS.md:75-112; reference.md:1867-2824 ("GitHub identities" e seguenti); supervisor.md:381-428; coordinator.md:432-494 e :512-519; ops/README.md:397-529. Stessa regola con parole diverse: AGENTS.md:105 e :107 descrivono in modo diverso i permessi in lettura dei due script, che nel codice coincidono (scripts/supervisor-token.py:83-85, scripts/coordinator-token.py:76-81) | Reference per permessi e script; AGENTS.md tiene le regole (permessi minimi, mai stampare il token, niente push) con il rimando |
| D6 | **Quando parte il secondo reviewer** | guide.md:831-849 e reference.md:1706-1745, con lo stesso titolo. Parole diverse: "without findings of its own" (guide.md:838-839) e "without blocking findings of its own" (reference.md:1716-1719) | Reference; nella guida una riga. La PR di attuazione verifica la formula sul codice (devloop/dispatch_actions.py:1084-1090) |
| D7 | **Utente degli agent** | guide.md:3501-3637; reference.md:2221-2428; ops/README.md:654-830; quickstart.md:431-469; migrate.md:1839-1957 | Reference per il comportamento; `ops/README.md` per l'installazione; migrate.md per l'attivazione su un host attivo |
| D8 | **Installazione e pin** | guide.md:3383-4375 (circa 1.000 righe: utente dedicato, CLI, avvio, pin, avviatore, sorgente, rilasci, più progetti, overlay, rollback, pin dopo un merge, passo sull'host); ops/README.md:350-1601 e :1633-1818; quickstart.md | Procedure in `ops/`, un percorso per l'installazione nuova e uno per il progetto nuovo; comportamento di pin, avviatore e overlay nella reference; nella guida un riassunto per l'operatore |
| D9 | **Coordinatore: perimetro dei comandi, autorizzazione, finding** | guide.md:670-737 e :2239-2410; protocol.md:769-801 e :1232-1260; coordinator.md:530-787 | ADR 0002 per i poteri; la tabella del perimetro in una sede (guida o reference, P3); il protocollo per i record; il runbook per i compiti |
| D10 | **Ruoli e avvio delle sessioni** | AGENTS.md:71-73; guide.md:2484-2514; ops/README.md:17-133; l'apertura dei tre runbook | ADR 0002 per i ruoli; `ops/README.md` per `start-role.sh` |
| D11 | **Passo sull'host** | guide.md:4289-4375; migrate.md:1614-1682; ops/README.md:197-202; host.md:80-104 e :115-118 | La procedura in migrate.md, "Ogni cambio con un passo sull'host"; il comportamento di devloop (pin trattenuto, allarme) nella reference |
| D12 | **Elenco degli ADR** | README.md:51; `docs/adr/README.md` | `docs/adr/README.md` (S3) |
| D13 | **Contribuire** | README.md:62-64 e docs/development.md:120-128, quasi identici | docs/development.md; nel README il rimando |

### 2.4 Storia nel testo

Testi che raccontano come ci si è arrivati invece di come funziona.

- **Conteggi.** Righe con "since #N", "until #N", "before #N", "used to", "no longer", "as before", "not yet" o gli equivalenti italiani, al commit a75e0d4: guida 72, reference 71, protocollo 76, `ops/host/migrate.md` 39, `ops/README.md` 16, coordinatore 18, supervisore 10. Righe con un numero di issue: guida 276, `ops/host/migrate.md` 261, reference 238, protocollo 195, `ops/README.md` 170, coordinatore 66, supervisore 40. Sono stime per eccesso: "no longer" descrive a volte uno stato presente.
- **Guida.** "as before" in circa 25 righe, che descrivono un comportamento rispetto a uno che il lettore non conosce (per esempio guide.md:42, :241, :505, :668, :794, :836, :1280, :1552, :2137, :2161, :3080, :3229, :4030, :4164); "Since #N" e "Until #N" (guide.md:131, :138, :257-259, :1428, :2178, :3068-3069, :3420, :3672, :4104, :4299).
- **Reference.** Per esempio reference.md:1714 ("as before #521") e :2225 ("as before").
- **Protocollo.** "Since #N the marker also records…; records written before #N lack…" (protocol.md:366-385, :579-587, :1019, :1076, :1483-1534, :1539, :1637, :1717, :1762, :1819). Qui la storia ha una funzione, dire come si leggono i record vecchi: la compatibilità resta, ma in una forma sola (campi facoltativi e loro lettura), separata dal comportamento presente.
- **Runbook.** I marcatori "(from #N)" (S5); "as before" e "no longer" (supervisor.md:182, :195, :256; coordinator.md:213, :243, :259, :323).
- **Procedure dell'host.** `ops/host/migrate.md` è per natura un registro, una sezione per issue; ma la regola permanente "Ogni cambio con un passo sull'host" racconta la propria storia (migrate.md:1667-1669, "Dal #462… Dal #531…"), e l'apertura (migrate.md:8-16) elenca i percorsi di prima. `ops/README.md` ospita migrazioni una tantum che sono già in `ops/host/migrate.md` (ops/README.md:1609-1631, R3 e R6).

**Dove va questo materiale.** Le ragioni di una scelta stanno negli ADR; come ci si è arrivati sta nelle PR, nei messaggi dei commit e nel diario del progetto; nei documenti resta il comportamento presente, e nel protocollo la compatibilità dei record.

## 3. Struttura proposta

Rivede, per la documentazione di devloop, la [sezione 2 dell'ADR 0003](0003-struttura-della-documentazione.md#2-struttura-di-destinazione). Resta la regola di un pubblico per pagina; si aggiungono **un limite indicativo di dimensione per file** e **una sede per ogni tipo di contenuto** (sezione 4.1).

| Pubblico | Documento | Contenuto | Limite indicativo | Oggi |
|---|---|---|---:|---:|
| Chi arriva | `README.md` | Cos'è, componenti, stato, direzione, indice | 120 righe (già nel test) | 68 righe |
| Ogni agent | `AGENTS.md` | Solo le regole che valgono per tutti gli agent, con i rimandi | 1.500 parole | 1.994 |
| Operatore | `docs/devloop/guide.md`, guida breve | Il ciclo, le label, i comandi `/devloop` in una tabella, cosa decide l'operatore, cosa fare a un'escalation o a un avviso, pausa e manutenzione dal suo lato. Ogni dettaglio è un rimando alla reference; niente installazione, chiavi o record | 10.000 parole (la dimensione di nascita) | 51.544 |
| Operatore, agent dei turni, sviluppatori | Reference di devloop, per aree (P3) | Ogni chiave e ogni comportamento, con default e vincoli | 8.000 parole per pagina | 36.302 in una pagina |
| Agent dei turni, sviluppatori | Protocollo (P3) | Marker e record presenti, e la loro compatibilità | 8.000 parole per pagina | 27.177 in una pagina |
| Operatore, agent dell'host | `ops/README.md` e `docs/devloop/quickstart.md` | **L'unico posto delle procedure dell'host**: installazione nuova, progetto nuovo, più progetti, servizi dei ruoli | 12.000 e 5.000 parole | 19.879 e 4.961 |
| Agent dell'host | `ops/host/migrate.md` | Solo passi sull'host, con uno schema fisso: perché, prima, comandi, verifica, rollback (P4) | 1.500 parole per sezione | 39.535 in tutto |
| Ruoli | Runbook: parte comune più parte del ruolo (P6) | Solo ciò che il ruolo deve fare, per assetto (con e senza coordinatore, #751); ogni spiegazione è un rimando | Primo messaggio composto: 32 KiB, un quarto del limite del kernel; parte del ruolo: 3.000 parole | 59 KB e 39 KB, ciascuno da solo |
| Decisioni | `docs/adr/` | Registri: si aggiungono precisazioni, non si riscrivono | Nessuno | — |

**Conseguenze.**

- **La mappa diventa precisa.** Con reference e protocollo per aree, le voci di `[docs.map]` puntano alla pagina dell'area del modulo, non a un file di 36.000 parole; la voce generica `"devloop/"` resta sulla guida, che diventa breve. `ops/` ottiene voci sue (gli script dell'host verso `ops/README.md` e i runbook), che oggi mancano.
- **Le procedure dell'host stanno in `ops/`.** L'agent dell'host legge `ops/`, `ops/README.md` e la guida rapida (host.md:18-24), ma oggi metà dell'installazione è nella guida (D8), e lì è anche la preparazione del canale degli avvisi (D3).
- **I runbook dicono cosa fare.** Le spiegazioni (perché un ruolo riposa, come funziona il flusso degli eventi) stanno nella reference; il runbook dice quando e con quale comando.

## 4. Regole contro il riaccumulo

### 4.1 Dove va un contenuto nuovo

| Contenuto | Sede | Non va in |
|---|---|---|
| Una chiave, un default, un comportamento di devloop | La pagina della reference della sua area | Guida, runbook |
| Un marker, un record, un campo nuovo e la lettura di quelli vecchi | Il protocollo | Guida |
| Cosa vede e cosa fa l'operatore | Un paragrafo della guida, con il rimando alla reference | — |
| Un'installazione o un servizio dell'host | `ops/README.md`, o la guida rapida per un progetto nuovo | Guida, reference |
| Un passo su un host già attivo | Una sezione nuova di `ops/host/migrate.md`, con lo schema fisso | `ops/README.md`, guida |
| Cosa fa un ruolo | Il suo runbook, o la parte comune se vale per tutti i ruoli | Guida |
| Una regola per tutti gli agent | `AGENTS.md` | Runbook, guida |
| Perché si è scelto così | Un ADR o una sua precisazione | Guida, reference, runbook |
| Come ci si è arrivati | PR, commit, diario del progetto | Ogni documento |

### 4.2 Riscrivere o togliere invece di aggiungere

1. **Una PR che cambia un comportamento descritto riscrive la frase che lo descrive**, al presente. Non aggiunge "as before", "since #N" o "no longer" accanto alla frase vecchia.
2. **Una PR che toglie un comportamento toglie il suo testo**, in tutte le sedi che lo citano.
3. **Niente testo per codice che non c'è.** Un documento descrive il codice del suo commit: niente "(from #N)" né "until #N lands".
4. **Una regola si scrive una volta.** Una PR che la tocca altrove mette un rimando; se trova una copia, la sostituisce con il rimando.
5. **Un file oltre il suo limite non cresce.** Una PR che lo porterebbe oltre sposta o condensa nella stessa PR, oppure è preceduta da un'issue di riordino.
6. **I numeri di issue sono riferimenti, non racconto**: "(#N)" accanto alla regola che l'issue ha introdotto, una volta.
7. **Nel protocollo la compatibilità dei record è una sottosezione** di ciascun record, non frasi sparse.

### 4.3 Controlli automatici possibili

- **Limiti di dimensione.** Un test della suite con una tabella file → limite (parole per i documenti, byte del primo messaggio composto per i runbook), che fallisce oltre il limite. Si parte con le dimensioni di oggi come tetti, che possono solo scendere: una PR che accorcia un file abbassa il suo tetto. Raggiunta la struttura della sezione 3, i tetti diventano i limiti della sua tabella.
- **Frasi di storia.** Un test che conta, per guida, reference, runbook e `ops/README.md`, le righe con le forme della sezione 2.4 ("since #N", "until #N", "as before", "no longer", "(from #N)", "dal #N", "come prima", "non più"), con un conteggio di partenza per file che può solo scendere; una riga nuova fallisce con file e riga. Esenti gli ADR, i titoli di `ops/host/migrate.md` e le sottosezioni di compatibilità del protocollo. `<!-- doc-links: ignore -->` resta lo strumento per un'eccezione rivista, come in `tests/test_doc_links.py`.
- **Una regola in una sede.** Per i duplicati della sezione 2.3, test come tests/test_devloop_docs.py:346-370, che oggi garantisce le modalità di merge descritte una volta sola: la sede ha il titolo, e le altre pagine non copiano le righe di tabella o le frasi che la distinguono.
- **Il runbook nel suo limite.** Un test che compone il primo messaggio di ogni ruolo come `start-role.sh` e verifica che resti sotto il limite della sezione 3, molto prima di quello del kernel.

## 5. Piano a passi

Ogni passo è un'issue con una PR di dimensione rivedibile, aperta dopo l'approvazione di questo ADR. In tutti i passi: le ancore citate dagli ADR restano risolvibili (titolo invariato, o `<a id="…">` nella nuova sede); i titoli di `ops/host/migrate.md` restano tutti; i test che leggono una sezione si aggiornano nella PR che la sposta; `[docs.map]` e `[prompts]` si cambiano nel file di progetto, con un passo sull'host.

| Passo | Titolo proposto | Perimetro | Dipende da | Review e passo sull'host |
|---|---|---|---|---|
| Q1 | test: limiti di dimensione e frasi di storia della documentazione | I due primi controlli della sezione 4.3, con i valori di oggi come tetti: da qui la documentazione non cresce senza una scelta | — | Livello 1; nessun passo |
| Q2 | docs: correzioni di fedeltà senza ristrutturare | C1, C5; S1 (con la sua voce in `tests/test_readme_structure.py`), S2, S3, S5-S9; D12, D13 | Q1 | Livello 1; nessun passo |
| Q3 | docs: nome della sezione di sviluppo del README | S4: il titolo nel README, `[prompts] instructions` dell'esempio `ops/host/ssdlc/project.toml`, il test che legge la sezione | P7 | Livello 1; passo sull'host (il file di progetto), con la sua sezione di `ops/host/migrate.md` |
| Q4 | docs: nomi dei parametri al posto dei valori dell'host | C4, secondo P5 | P5 | Livello 1; nessun passo |
| Q5 | ops: runbook con una parte comune, per assetto | D1, la parte dei ruoli di D2, C2 e C3 con #751: parte comune, parti dei ruoli, composizione in `start-role.sh`, test del limite. Restano i titoli usati da `start-role.sh` e dal watchdog e le ancore citate dagli ADR | #751, P6 | Livello 1; le sessioni prendono il runbook nuovo al loro riavvio |
| Q6 | docs: reference e protocollo per aree, e mappa | Divisione senza riscrivere, come I4 dell'ADR 0003; voci di `[docs.map]` per pagina e per `ops/`; tests/test_devloop_docs.py:38-80 e i test che leggono sezioni della reference | P3 | Livello 2 se tocca i commenti di `devloop/config.toml`; passo sull'host (la mappa) |
| Q7 | docs: guida dell'operatore breve | In due o tre PR per gruppi di sezioni: il contenuto di riferimento passa alla reference (D2, D3, D6, D9), l'installazione a `ops/` (Q8). Restano i titoli di livello 2 fissati da tests/test_doc_links.py:435-436; si aggiornano i test che cercano un titolo `####` della guida | Q6, Q8 | Livello 1 |
| Q8 | ops: procedure dell'host in un solo posto | D7, D8, D11; la preparazione degli avvisi solo in migrate.md (D3); ops/README.md:1609-1631 come rimandi; riposo, pausa, manutenzione e watchdog fuori dal passo 10 (D2); lo schema delle sezioni di migrate.md e, secondo P4, la riduzione dei passi vecchi | P4 | Livello 1; nessun passo |
| Q9 | docs: compatibilità dei record nel protocollo | Sezione 2.4, protocollo: le frasi "Since #N" diventano descrizione presente più sottosezioni di compatibilità | Q6 | Livello 1 |
| Q10 | docs: AGENTS.md entro il suo limite | D4, D5: le regole restano, i dettagli degli script passano alla reference | Q6 | `sensitive_paths` (livello 2) e `operator_only_paths`: merge dell'operatore |
| Q11 | test: limiti finali | I tetti di Q1 diventano i limiti della sezione 3; precisazione dell'ADR 0003 che rimanda a questo ADR | Q2-Q10 | Merge dell'operatore (`docs/adr/`) |

Ordine: Q1 subito, perché ferma la crescita mentre il resto procede. Q2, Q3 e Q4 sono indipendenti. Q6 precede Q7, perché la guida breve rimanda alle pagine della reference; Q8 procede accanto a Q7. Q5 aspetta la decisione di #751 sugli assetti. Q11 chiude.

## Decisioni riservate all'operatore

Ciascuna con le alternative e una raccomandazione; tutte da decidere con l'approvazione.

1. **P1, forma e approvazione.** (a) Questo ADR, approvato con il merge della sua PR, e all'approvazione una precisazione dell'ADR 0003 che rimanda qui; (b) una precisazione dell'ADR 0003 al posto di un ADR nuovo. Raccomandazione: (a), perché l'audit ha dimensioni e un piano suoi, e l'ADR 0003 resta il registro del primo. Da decidere.
2. **P2, i limiti.** (a) In parole per i documenti e in byte per il primo messaggio dei runbook, con i valori della sezione 3; (b) in righe, come il test del README. Raccomandazione: (a), perché le righe dipendono dall'a capo, partendo dai tetti di oggi (Q1). Da decidere, con i valori.
3. **P3, reference e protocollo.** (a) Pagine per area, ciascuna sotto il limite, con la mappa per pagina; (b) un file ciascuno, con un limite più alto e un indice. Raccomandazione: (a), perché la mappa dà a ogni turno solo la pagina dell'area del modulo. Da decidere, con la sede della tabella del perimetro del coordinatore (D9).
4. **P4, `ops/host/migrate.md`.** (a) I passi già applicati su ogni host servito restano con il loro titolo, ridotti a una riga con il rimando al testo intero al commit che lo conteneva; (b) tutto resta, e lo schema vale solo per le sezioni nuove; (c) un file per passo in una directory, che cambia il contratto del `host_step` (prompt, codice, test). Raccomandazione: (a), che tiene le chiavi e accorcia il file; un progetto fermo a un tag applica i passi dal checkout del suo tag (migrate.md:21-29), che ha il testo intero. Da decidere, con il criterio di "applicato su ogni host".
5. **P5, i valori dell'installazione di questo repository.** (a) Solo i nomi dei parametri, ovunque; (b) ammessi i valori che derivano dai default con `PROJECT=devloop`, tolti gli altri. Raccomandazione: (a), la regola di AGENTS.md senza eccezioni da interpretare. Da decidere.
6. **P6, i runbook.** (a) `start-role.sh` compone parte comune e parte del ruolo nel primo messaggio; (b) il runbook chiede di leggere la parte comune all'avvio; (c) i duplicati restano, con un test che li vuole identici. Raccomandazione: (a), una sede, e il ruolo riceve tutto come oggi. Da decidere, con #751 per gli assetti.
7. **P7, la sezione "Developing SSDLC".** (a) Rinominarla "Developing devloop", con il passo sull'host per `[prompts]`; (b) tenere il nome, che è una chiave. Raccomandazione: (a). Da decidere.
8. **P8, la storia.** (a) Fuori da guida, reference e runbook, nelle PR e nel diario, e nel protocollo solo come compatibilità; (b) una sezione "Cronologia" in fondo a ogni documento, come l'ADR 0003 ha fatto per i documenti di recupero. Raccomandazione: (a), perché una cronologia per documento ricresce come il testo. Da decidere.

Restano valide le decisioni riservate degli ADR 0001, 0002, 0003, 0006 e 0007; in particolare la lingua dei documenti (decisione 5 dell'ADR 0003) non cambia.

## Precedenti

- [ADR 0003](0003-struttura-della-documentazione.md): il primo audit, la struttura in guida, reference e protocollo, il piano I1-I10.
- [ADR 0002](0002-ruoli-e-responsabilita.md): i ruoli e le precisazioni su riposo, pausa e manutenzione, che restano registri.
- [ADR 0006](0006-devloop-su-altri-repository.md): file di progetto e overlay sull'host (R3, R6), guida rapida (R9).
- #203 e #204: la mappa codice → documenti, e il controllo di link, ancore e percorsi.
- #751: gli assetti dei ruoli, da cui dipendono C2, C3 e il passo Q5.
- Il [ciclo degli ADR](README.md#ciclo-di-un-adr).
