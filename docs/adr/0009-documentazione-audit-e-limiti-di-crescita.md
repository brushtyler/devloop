# ADR 0009: secondo audit della documentazione di devloop e struttura con limiti di crescita

- **Stato:** approvato dall'operatore con il merge della PR #756 (2026-12-01), modificato il 2026-12-02 da #789 con le decisioni P9-P13, il 2026-12-03 da #798 con la pagina `docs/self-hosting.md` e il suo limite doppio e il 2026-12-03 da #824 con le regole sugli ADR nuovi e il loro limite (sezione 4.6) ([sotto](#decisioni-riservate-alloperatore)); resta aperto il criterio di Q8 (P4) (modificata il 2026-12-03 da #824).
- **Sostituisce:** l'[ADR 0003](0003-struttura-della-documentazione.md), che all'approvazione riceve solo la riga di stato «superato dall'ADR 0009».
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
| [docs/devloop/roles/coordinator.md](https://github.com/brushtyler/devloop/blob/567bda1/docs/devloop/roles/coordinator.md) | 567bda1 (2026-11-22) | 499 | 9.153 | ×18 | 59.493 |
| `docs/devloop/roles/supervisor.md` | 567bda1 (2026-11-22) | 548 | 6.004 | ×11 | 39.466 |
| `docs/devloop/roles/host.md` | 567bda1 (2026-11-22) | 607 | 1.573 | ×2,6 | 10.021 |

- Gli effetti:
  - **per l'operatore** la guida non si legge più, e le procedure dell'host stanno in quattro posti (guida, `ops/README.md`, `ops/host/migrate.md`, guida rapida);
  - **per gli agent dei turni** la voce generica `"devloop/"` di `[docs.map]` mette la guida intera, 51.544 parole, fra i documenti di ogni modifica sotto `devloop/` (ops/host/ssdlc/project.toml:103);
  - **per i ruoli** il runbook intero è il primo messaggio di ogni sessione (ops/host/start-role.sh:226-254): il coordinatore parte con 59 KB di istruzioni, quasi metà del limite del kernel oltre il quale `start-role.sh` rifiuta di avviare la sessione (ops/host/start-role.sh:256-264, 128 KiB);
  - **per la coerenza** convivono frasi valide e superate, la stessa regola scritta in più posti con parole diverse, e descrizioni che presuppongono un solo assetto dei ruoli (#751).

Questo ADR contiene analisi, struttura e piano: **non sposta e non riscrive nessun documento esistente**, salvo la sua riga nell'indice degli ADR. **Sostituisce l'ADR 0003**: la sezione 3 descrive la struttura intera della documentazione, e riprende dall'ADR 0003 ciò che resta valido. Le scelte che spettano all'operatore sono in [Decisioni riservate all'operatore](#decisioni-riservate-alloperatore), decise il 2026-12-01, con l'approvazione dell'ADR nel merge della PR #756, il 2026-12-02 (P9-P13, con #789) e il 2026-12-02 e 2026-12-03 (#798) e il 2026-12-03 (#824, P15 e P16), salvo il criterio di Q8 (P4), ancora aperto (modificata il 2026-12-03 da #824). L'attuazione si fa dopo, con issue separate (sezione 5).

## Metodo

- **Perimetro.** I file di `docs/devloop/` e `docs/devloop/roles/`, `ops/README.md`, `ops/host/migrate.md`, `README.md` e `AGENTS.md`, come chiede l'issue; per contesto anche `docs/devloop.md`, `docs/development.md` e `docs/architecture.md`, che `[docs.map]` e i test legano agli altri. Degli ADR, la sezione 2.5 esamina quelli con molte precisazioni in coda: 0002, 0005 e 0006, oltre le 8.000 parole ciascuno.
- **Verifica.** Ogni affermazione sul comportamento è confrontata con il codice del commit a75e0d4, aprendo file e riga: script di `ops/host/`, moduli di `devloop/`, `scripts/`, workflow e test. I riferimenti hanno la forma file:riga di quel commit. Le issue non sono state rilette su GitHub: valgono il testo di #755, il repository e i messaggi dei commit.
- **Lettura.** Letti per intero i tre runbook, l'inizio della guida e le sezioni di guida, reference, `ops/README.md` e `ops/host/migrate.md` citate qui sotto; il resto è stato esaminato per titoli, dimensioni e ricerche mirate (frasi di stato, numeri di issue, i termini di ciascuna regola in tutti i file). Degli ADR, letti per intero l'ADR 0002 e le sezioni delle decisioni e la riga di stato degli ADR 0005 e 0006, con le parole contate per sezione. Gli elenchi delle sezioni 2.1-2.4 sono quindi **un campione verificato, non un censimento**: le regole della sezione 4 servono anche a trovare il resto.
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
| docs/devloop/roles/coordinator.md | 815 | 9.153 | R | Runbook del coordinatore | Primo messaggio intero di ogni sessione (start-role.sh:207-254), con il limite del kernel (start-role.sh:256-264). I titoli "At startup", "Channel", "Watching" e "GitHub" sono chiavi del messaggio di avvio (start-role.sh:241-243), "Stopped roles" dei messaggi del watchdog (ops/host/role-watchdog.sh:489-493). `[tests.dir_modules]` lo lega a `test_ops` (project.toml:53). Quattro ancore citate dagli ADR |
| `docs/devloop/roles/supervisor.md` | 560 | 6.004 | R | Runbook del supervisore | Come il coordinatore. Quattro ancore citate dagli ADR |
| `docs/devloop/roles/host.md` | 156 | 1.573 | H | Runbook dell'agent dell'host | Primo messaggio della sessione `host` (start-role.sh:207). Un'ancora citata dagli ADR |
| `ops/README.md` | 1.966 | 19.879 | O, H | Installazione da una VM vuota, ruoli, migrazione, altro progetto, più progetti | Input dell'agent dell'host (host.md:20-21); i messaggi degli script ne citano i passi (start-role.sh:211, :219). Nessuna voce di `[docs.map]`: `ops/` ha solo `[tests.dir_modules]` (project.toml:52). Due ancore citate dagli ADR, in cinque link |
| `ops/host/migrate.md` | 4.846 | 39.535 | H, O | Spostare l'host, e un passo per ogni cambio con un passo sull'host (una sezione per issue) | Il `host_step` delle PR ne nomina le sezioni (devloop/prompts/implement.md:50, devloop/prompts/fix.md:62, devloop/prompts/review.md:52). Titoli di sezione citati dal codice (devloop/config.py:1774 e :2342, devloop/dispatcher.py:378 e :572, devloop/\_\_main\_\_.py:74 e :91, ops/lib.sh:1417, check-host.sh:260 e :734), dai test (tests/test_engine_removed.py:20, tests/test_devloop_repo_rename.py:233, tests/test_devloop_rest.py:310, tests/test_devloop_agent_user.py:1074) e dagli ADR (sette ancore); `devloop --project <progetto> maintenance start "<sezioni>"` registra i titoli eseguiti (ops/host/devloop-command:280-309) |
| `docs/development.md` | 128 | 1.199 | S | Test, test della documentazione, CI, mappa, controller fissato | `[docs.map]` per `scripts/run-tests.py` (project.toml:131); sezioni fissate da `tests/test_readme_structure.py` |
| `docs/architecture.md` | 208 | 2.278 | S | Componenti, porte e adattatori, confine di devloop | `[docs.map]` per `devloop/ports.py` e `devloop/github.py` (project.toml:128-129); titoli fissati da tests/test_doc_links.py:447-464 |

**Vincoli che una ristrutturazione deve rispettare.**

- **Test che leggono i documenti.** Nominano la guida 40 moduli di test, la reference 22, il protocollo 13, i runbook 10, `ops/host/migrate.md` 15, `ops/README.md` 6, la guida rapida 5. Molti cercano una sezione per titolo, con `plan_section()` di `tests/doc_contracts.py` o con `text.index('#### …')`: per esempio tests/test_devloop_pin.py:1454-1471, tests/test_devloop_reload.py:237, tests/test_devloop_continuous.py:1044-1052, tests/test_devloop_supervision.py:1237-1243, tests/test_devloop_watch.py:1883, tests/test_ops.py:2224. tests/test_doc_links.py:425-445 fissa i titoli di livello 2 di guida, reference e protocollo, e tests/test_devloop_docs.py:346-370 che le modalità di merge si descrivano una volta.
- **Ancore citate dagli ADR.** Gli ADR puntano a 6 ancore della guida, 1 del protocollo, 9 dei runbook, 7 di `ops/host/migrate.md` e 2 di `ops/README.md`, e `tests/test_doc_links.py` le controlla anche negli ADR. Un'ancora che si sposta deve restare risolvibile: un titolo che resta, o un `<a id="…">` nella nuova sede, che il test accetta. È un vincolo da rispettare, non un motivo per non riscrivere: un ADR si può aggiornare nella stessa PR, che allora mergia l'operatore.
- **Ancore e testi degli ADR.** Le ancore delle precisazioni dell'ADR 0002 sono citate dalla guida, dalla reference, dalla guida rapida, dai tre runbook, da `ops/README.md`, da `ops/host/migrate.md`, dagli ADR 0004, 0005, 0006 e 0008 e dai test (tests/test_ops.py:2380, :12975, :13166-13168, :13196, :13275, :13319; tests/test_devloop_supervisor_own_prs.py). Leggono il testo degli ADR tests/test_ops.py:1236, :2410, :13151, :13165 e :13263, tests/test_devloop_coordinator_perimeter.py:586, tests/test_devloop_trust_policy.py:266, :460 e :551, tests/test_devloop_docs.py:321 e, per il ciclo degli ADR, tests/test_devloop_supervision.py:1068. Il controllo di prontezza riconosce una decisione dalla formula "Decise dall'operatore" di un ADR su `main` (tests/test_devloop_supervision.py:1060-1070).
- **Merge delle modifiche agli ADR.** `docs/adr/` è in `operator_only_paths` (devloop/config.py:73). Il merge delegato del supervisore vi accetta solo righe aggiunte (devloop/dispatch_merge.py:1807-1808): una PR che riscrive un ADR la mergia l'operatore.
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
| D2 | **Riposo, pausa, manutenzione, ruoli fermi** | supervisor.md:206-345; coordinator.md:266-430; guide.md:3066-3159; reference.md:367-408; ops/README.md:1220-1459, paragrafi dentro il passo 10 "Coordinatore (facoltativo)", a cui rimandano guide.md:3075, :3120 e :3148; migrate.md:633-966; host.md:80-104 | Reference per il comportamento di `devloop run` e le chiavi (`rest_dir`, `rest_wake_timeout`); `ops/README.md`, in una sezione sua fuori dal passo 10, per sentinella, watchdog e comandi dell'host; la parte comune dei runbook per ciò che fa il ruolo; nella guida un paragrafo per l'operatore. Le decisioni restano nell'ADR 0002, riscritto sul posto (sezione 2.5, Q13) |
| D3 | **Avvisi all'operatore** (menzioni, `devloop notify`, Telegram, advisory) | guide.md:2516-2633; reference.md:277-316; supervisor.md:118-137; coordinator.md:150-174; host.md:130-138; migrate.md:4365-4464. La preparazione del bot è scritta due volte: guide.md:2587-2603 e migrate.md:4427-4458 | Guida: la tabella "cosa va dove"; reference: comando e chiavi; `ops/host/migrate.md`: la preparazione del canale; runbook: una riga ciascuno |
| D4 | **Dettagli dell'host fuori dai testi pubblici** | AGENTS.md:58-69; reference.md:2041-2111; guide.md:2627-2633; coordinator.md:171-174, :480-490 e :778-785; supervisor.md:135-137; host.md:123-131; migrate.md:3487-3569 | AGENTS.md per la regola; reference per i meccanismi (sostituzioni, `--allow-host-details`); runbook: solo il compito del ruolo |
| D5 | **Identità e token delle app dei ruoli** | AGENTS.md:75-112; reference.md:1867-2824 ("GitHub identities" e seguenti); supervisor.md:381-428; coordinator.md:432-494 e :512-519; ops/README.md:397-529. Stessa regola con parole diverse: AGENTS.md:105 e :107 descrivono in modo diverso i permessi in lettura dei due script, che nel codice coincidono (scripts/supervisor-token.py:83-85, scripts/coordinator-token.py:76-81) | Reference per permessi e script; AGENTS.md tiene le regole (permessi minimi, mai stampare il token, niente push) con il rimando |
| D6 | **Quando parte il secondo reviewer** | guide.md:831-849 e reference.md:1706-1745, con lo stesso titolo. Parole diverse: "without findings of its own" (guide.md:838-839) e "without blocking findings of its own" (reference.md:1716-1719) | Reference; nella guida una riga. La PR di attuazione verifica la formula sul codice (devloop/dispatch_actions.py:1084-1090) |
| D7 | **Utente degli agent** | guide.md:3501-3637; reference.md:2221-2428; ops/README.md:654-830; quickstart.md:431-469; migrate.md:1839-1957 | Reference per il comportamento; `ops/README.md` per l'installazione; migrate.md per l'attivazione su un host attivo |
| D8 | **Installazione e pin** | guide.md:3383-4375 (circa 1.000 righe: utente dedicato, CLI, avvio, pin, avviatore, sorgente, rilasci, più progetti, overlay, rollback, pin dopo un merge, passo sull'host); ops/README.md:350-1601 e :1633-1818; quickstart.md | Procedure in `ops/`, un percorso per l'installazione nuova e uno per il progetto nuovo; comportamento di pin, avviatore e overlay nella reference; nella guida un riassunto per l'operatore |
| D9 | **Coordinatore: perimetro dei comandi, autorizzazione, finding** | guide.md:670-737 e :2239-2410; protocol.md:769-801 e :1232-1260; coordinator.md:530-787 | ADR 0002 per i poteri; la tabella del perimetro nella reference (P3); il protocollo per i record; il runbook per i compiti |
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

**Dove va questo materiale.** Le ragioni di una scelta stanno negli ADR; come ci si è arrivati sta nelle PR, nei messaggi dei commit e nel diario del progetto, e per un ADR nella riga «modificata il … da #NNN»; nei documenti resta il comportamento presente, e nel protocollo la compatibilità dei record.

### 2.5 ADR con precisazioni in coda

Un ADR approvato è cresciuto aggiungendo in coda una precisazione per ogni decisione successiva, invece di riscrivere la decisione che cambiava. Chi lo legge deve ricostruire quale testo vale. Le dimensioni, al commit a75e0d4 (gli ADR 0001-0008 non sono cambiati da allora):

| ADR | Parole | Precisazioni e integrazioni |
|---|---:|---:|
| 0001 | 2.797 | 0 |
| 0002 | 8.517 | 10 sezioni |
| 0003 | 4.917 | 0 |
| 0004 | 6.657 | 0 |
| 0005 | 12.274 | 8, dentro le decisioni D2, D6, D8 e D10 |
| 0006 | 11.481 | 2, dentro D3 e D4, ripetute nelle sezioni 3.6, 3.7 e 3.9 e nella riga di stato |
| 0007 | 930 | 1 |
| 0008 | 6.979 | proposto |

Le stime di lunghezza qui sotto contano le decisioni in vigore, i motivi che servono a leggerle e i vincoli che il codice cita; tolgono la riga di stato che elenca le precisazioni, le parti "Attuazione" (dove sta il codice: un rimando basta), le introduzioni con i link di ogni approvazione (che vanno nella riga «modificata il … da #NNN»), lo stato del momento ("oggi…") e i piani già eseguiti. Sono stime, da verificare nella PR che riscrive.

**ADR 0002, ruoli e responsabilità** (8.517 parole: la decisione del 2026-11-16, 1.549 parole fino a 0002:81, compresa la riga di stato di 290 parole che elenca le precisazioni, 0002:3; dieci precisazioni, 6.814 parole, 0002:82-329).

- **In vigore senza modifiche:** i principi 1-3 (0002:17-19), i primi due punti del principio 4 (0002:21-22), le modalità di merge e le direttive (0002:45-64), critico e non critico (0002:66-80).
- **Cambiate da precisazioni successive:**
  - **Principio 4**: sostituito dalla precisazione del 2026-11-22 (#524), scritta come quarto punto accanto a quello che sostituisce (0002:23-24).
  - **I ruoli** sono in due tabelle, quella originale (0002:28-36) e quella dei quattro ruoli (0002:90-95). La riga del coordinatore della prima è stata aggiornata con i rimandi a #594, #597, #624 e #691 (0002:31), quella del supervisore e la colonna "Attore oggi" descrivono il 2026-11-16 (0002:32-36: supervisore con `claude-agent`, mentre ha la sua app dalla precisazione di #643, 0002:251).
  - **Perimetro dei comandi del coordinatore**: l'elenco di #524 (0002:104-106) mette ancora `capacity` e `grant-budget` fra i riservati all'operatore; li sposta fra i delegati il punto 3 di #594 (0002:130), attuato da #595 (0002:137); `finding` lo aggiunge #606 (0002:204). L'elenco in vigore sta in tre sezioni.
  - **Merge riservato del coordinatore**: le condizioni di #524 (0002:108-112) sono precisate da #624 (0002:214-220: niente decisione PR per PR, merge dopo un conclave unanime, merge d'ufficio).
  - **Priorità del lavoro** (0002:38-43): il supervisore segue le priorità del coordinatore (#594, punto 2, 0002:129) e mette in lavorazione solo issue autorizzate (#597, punto 1, 0002:147-150).
  - **Lavoro fermo** (#597, punto 2, 0002:151-157): allargato alle issue senza stato da #691 (0002:263-274), giornaliero a riposo da #684 (0002:290).
  - **Risveglio e watchdog** (#597, punto 6, 0002:171-180): "Finché la #593 non c'è, il timer scrive solo nelle caselle" (0002:179), ma `devloop notify` c'è (S5); il watchdog "ha tre stati" (0002:291), con la pausa (0002:309) e la manutenzione di #705 ne ha cinque (C5).
  - **Utenti dei ruoli**: uno per ruolo e per progetto (#629, punto 5, 0002:234), poi uno per ruolo e per insieme di app (#643, punto 1, 0002:246).
  - **Riposo, pausa e manutenzione**: un solo meccanismo con tre motivi, scritto in tre precisazioni (0002:278-329), ciascuna con "completa" o "rimanda" alla precedente; #684 rimanda la pausa "a un'issue successiva" (0002:286).
  - **Testi superati dall'attuazione**: "Finché il coordinatore non ha la sua app e il suo utente…" (0002:116); "Questa precisazione non cambia il codice. Finché l'estensione del perimetro non è implementata…" (0002:135), attuata da #595 due righe dopo; "Finché le issue del piano non sono implementate, devloop si comporta come prima" (0002:202); la sezione "Piano" (0002:331-338: "Fino a quelle implementazioni devloop si comporta come in modalità `off`").
- **Riscritto:** una tabella dei ruoli, un elenco del perimetro del coordinatore, una sezione sul merge del coordinatore, una sull'attesa dei ruoli con i tre motivi, una sui ruoli per progetto e per insieme di app. Circa 3.500 parole, dalle 8.517 di oggi (−60%). Delle 6.814 parole delle precisazioni, circa 2.700 non sono decisioni: le parti "Attuazione" (1.099), le introduzioni con i link delle approvazioni (670), i motivi (492), il piano di #597 (160) e la riga di stato (290).

**ADR 0005, deleghe e ruoli degli agent** (12.274 parole: stato attuale del 2026-11-18, 1.819, 0005:31-120; proposte, 4.627, 0005:133-394; decisioni, 2.873, 0005:395-478; domande come proposte, 534, 0005:479-508; piano delle issue, 1.428, 0005:509-551).

- **In vigore senza modifiche:** D3 (tolleranza di budget, 0005:417), D4 (tetti, 0005:418-424), D5 (campo `security`, 0005:439), D7 (selezione dell'implementer, 0005:450), D9 (finestre, 0005:465), le regole comuni delle deleghe della sezione 3.1, che D2 e D3 citano per numero.
- **Cambiate da precisazioni successive:**
  - **D2, le deleghe**: si aggiungono il merge delegato (#486, 0005:403), la `rereview` del supervisore (#491, 0005:404-410) e il principio 4 nuovo (#524, 0005:411-416). L'attuazione di #491 descrive un rifiuto sulle PR dell'agent del supervisore che la stessa riga dice tolto dalla precisazione seguente (0005:410).
  - **Retry sulle PR dello stesso agent** (0005:440-441): l'opzione (a) è rivista da #524, e la riga lo dice in un sotto-punto; resta solo il tetto di 2 retry.
  - **Policy di fiducia** (0005:425-438): la decisione delle 21:50 sostituisce quella delle 16:40, nello stesso testo. La raccomandazione di un token non admin "per la sessione del supervisore: oggi usa il login dell'operatore" (0005:438) è superata dalle letture con l'app del supervisore (ADR 0002, #643, 0002:251).
  - **D6, identità** (0005:442-449): "il coordinatore oggi è l'operatore" (0005:446) è superato da #524, che ne fa un agent con la sua app (0005:414); #499 aggiunge la deroga per `preflight` e `conclave` (0005:449).
  - **D8, reviewer**: l'integrazione di #416 (0005:456-464) aggiunge il reviewer "finding-only".
  - **D10, attivazione** (0005:466-469): tre precisazioni, di cui due sulla policy di fiducia (#461, il vincolo di merge di un `trust_policy`; #472, l'attuazione fedele di una decisione) e una sull'ordine di attivazione (#486). Le due sulla fiducia non riguardano l'attivazione: stanno sotto D10 perché lì sono state aggiunte.
  - **Punti aperti superati**: "la creazione delle due app e i loro permessi" (0005:474), che ci sono, con i manifest in `ops/github/apps/implementer.json` e `ops/github/apps/supervisor.json`.
- **Riscritto:** le decisioni D2-D10 con le loro precisazioni fuse nel testo, la policy di fiducia in una sezione sua (con #461 e #472), le regole comuni della sezione 3.1; fuori lo stato del 2026-11-18, le alternative scartate delle proposte, le domande e il piano eseguito. Circa 5.000 parole, dalle 12.274 di oggi (−60%).

**ADR 0006, devloop su altri repository** (11.481 parole: riga di stato, 300, 0006:3; stato attuale al commit fba0bb8, 1.660, 0006:27-127; proposte, 5.447, 0006:128-429; piano, 1.283, 0006:452-491; decisioni, 1.321, 0006:492-536; domande come proposte, 668, 0006:537-568).

- **In vigore senza modifiche:** D1 (0006:497), D2 (0006:498-503), D5 (0006:523), D6 (0006:524).
- **Cambiate da precisazioni successive:**
  - **D3, insieme di app** (0006:504): "mai condiviso" è precisato da #570 (0006:505-520), che ammette l'insieme condiviso fra repository dello stesso proprietario sullo stesso host. La precisazione è ripetuta nella sezione 3.6 (0006:339) e nel rischio K6 (0006:427), dove "Escluso da D3: un insieme di app per repository, mai condiviso" precede "Dal 2026-11-23 … un insieme condiviso è ammesso".
  - **D4, container** (0006:521): "niente container per ora" (#426, 0006:522), ripetuto nella sezione 3.7 (0006:380), nella riga di stato, in R7 sospesa (0006:471, :480) e nei punti aperti barrati (0006:529-530).
  - **Ruoli per progetto**: la decisione di #629 e la sua precisazione di #643 stanno nell'ADR 0002; la sezione 3.8 le riassume (0006:402).
  - **Punti aperti già risolti dall'attuazione**: il nome e la posizione del file di progetto (0006:528), che è `<state_dir>/project.toml` (devloop/config.py:2396); l'esclusione per repository (0006:532), che è il lock per repository di R8, cioè L1 (devloop/apps.py:397-402).
- **Riscritto:** le decisioni D1-D6 con le precisazioni fuse nel testo, il modello dell'installazione e del file di progetto, i rischi accettati; fuori lo stato al commit fba0bb8, le alternative scartate, le domande e il piano eseguito. Circa 4.000 parole, dalle 11.481 di oggi (−65%).

**Il ciclo degli ADR.** Il punto 2 del [ciclo](README.md#ciclo-di-un-adr) tiene "le domande con le alternative … nel documento come registro storico", e gli ADR 0003, 0005 e 0006 le tengono in una sezione "Domande come proposte". Con la regola della sezione 4.1 la storia sta in git e nelle PR: il ciclo si riscrive nel passo Q12, e il registro resta, breve (sezione 4.6) (modificata il 2026-12-03 da #824). Il modello che il ciclo cita, l'ADR 0001, non ha quella sezione.

## 3. Struttura proposta

È la struttura intera della documentazione del repository: sostituisce l'ADR 0003 e la sua [struttura di destinazione](0003-struttura-della-documentazione.md#2-struttura-di-destinazione). Dall'ADR 0003 restano in vigore, ripresi qui:

- **un pubblico per pagina**: ogni documento ha un pubblico principale, e chi legge un documento solo non trova istruzioni per un altro pubblico;
- **la lingua dei documenti** (decisione 5 dell'ADR 0003): i documenti in inglese; gli ADR e `AGENTS.md` in italiano. Le procedure dell'host di `ops/`, nate dopo in italiano, restano come sono;
- **spostamenti minimi** (decisione 5 dell'ADR 0003, (a)): i file restano dove sono, e nasce solo ciò che la struttura richiede (le pagine per area di reference e protocollo, la parte comune dei runbook);
- **`docs/devloop.md` come indice** delle pagine di `docs/devloop/` (decisione 4), perché issue e PR chiuse lo citano;
- **i ruoli si descrivono nell'ADR 0002**, e gli altri documenti vi rimandano (decisione 4);
- **il README compatto** (decisione 2, nella forma compatta): la pagina di chi arriva, oltre che un indice, scritta con il criterio di stile della sezione 4.4, con un limite doppio in parole (sezione 4.5, P10) al posto delle 120 righe che tests/test_readme_structure.py fissa oggi (modificata il 2026-12-02 da #789).

Non restano: i nomi pubblici (decisione 3), che ha deciso l'ADR 0007; le righe sui documenti del motore SSDLC, usciti da `main` con l'ADR 0007, R1; il piano I1-I10, eseguito. Si aggiungono **un limite di dimensione per file** (P2), **una sede per ogni tipo di contenuto** (sezione 4.1) e **un criterio di stile per le pagine dell'operatore** (sezione 4.4, P9) (modificata il 2026-12-02 da #789).

| Pubblico | Documento | Contenuto | Limite | Oggi |
|---|---|---|---:|---:|
| Chi arriva | `README.md` | Cos'è devloop e perché (il problema che risolve, in poche righe); il disegno del ciclo; cosa controlla l'operatore (label e comandi principali in una tabella); avvio rapido, con il rimando alla guida rapida per un progetto nuovo; "quando qualcosa va storto" (escalation, `agent:needs-operator`, i comandi che sbloccano); stato e limiti; indice per pubblico. Niente storia (P8) (modificata il 2026-12-02 da #789) | Doppio, in parole (sezione 4.5): soft 1.500, hard 2.000 | 68 righe, 738 parole |
| Chi arriva, operatore | `docs/devloop.md` | Indice delle pagine di `docs/devloop/` | 30 righe (già nel test) | 29 righe |
| Ogni agent | `AGENTS.md` | Solo le regole che valgono per tutti gli agent, con i rimandi | 1.500 parole | 1.994 |
| Operatore | `docs/devloop/guide.md`, guida breve | Il ciclo, le label, i comandi `/devloop` in una tabella, cosa decide l'operatore, cosa fare a un'escalation o a un avviso, pausa e manutenzione dal suo lato. Ogni dettaglio è un rimando alla reference; niente installazione, chiavi o record. Scritta con il criterio di stile della sezione 4.4 (modificata il 2026-12-02 da #789) | 10.000 parole (la dimensione di nascita) | 51.544 |
| Operatore, agent dei turni, sviluppatori | Reference di devloop, per aree (P3) | Ogni chiave e ogni comportamento, con default e vincoli; la tabella del perimetro dei comandi del coordinatore (D9) | 8.000 parole per pagina | 36.302 in una pagina |
| Agent dei turni, sviluppatori | Protocollo, per aree (P3) | Marker e record presenti, e la loro compatibilità | 8.000 parole per pagina | 27.177 in una pagina |
| Operatore, agent dell'host | `ops/README.md` e `docs/devloop/quickstart.md` | **L'unico posto delle procedure dell'host**: installazione nuova, progetto nuovo, più progetti, servizi dei ruoli | 12.000 e 5.000 parole | 19.879 e 4.961 |
| Agent dell'host | `ops/host/migrate.md` | Solo passi sull'host, con uno schema fisso: perché, prima, comandi, verifica, rollback; i passi già applicati su ogni host servito ridotti a una riga con il rimando al commit che conteneva il testo intero (P4) | 1.500 parole per sezione | 39.535 in tutto |
| Ruoli | Runbook: parte comune più parte del ruolo, composte da `start-role.sh` nel primo messaggio (P6) | Solo ciò che il ruolo deve fare, per assetto (con e senza coordinatore, #751); ogni spiegazione è un rimando | Primo messaggio composto: 32 KiB, un quarto del limite del kernel; parte del ruolo: 3.000 parole | 59 KB e 39 KB, ciascuno da solo |
| Sviluppatori | `docs/development.md` e la sezione "Developing devloop" del README (P7) | Test, test della documentazione, CI, mappa, rimando a `docs/self-hosting.md` (modificata il 2026-12-03 da #798) | Il tetto di oggi (Q1) | 1.199 |
| Chi vuole capire il modello, sviluppatori | `docs/self-hosting.md` | Come devloop sviluppa sé stesso, al presente: chi fa cosa, controller fissato, pin dopo un merge, regole che una PR non può cambiare per sé, configurazione sull'host, passi sull'host e manutenzione, limiti; niente storia, solo il rimando agli ADR 0001, 0006 e 0007 (modificata il 2026-12-03 da #798) | Doppio, in parole (sezione 4.5): soft 1.500, hard 2.000 | nuova (#798) |
| Sviluppatori | `docs/architecture.md` | Componenti, porte e adattatori, confine di devloop | Il tetto di oggi (Q1) | 2.278 |
| Decisioni | `docs/adr/` | Le decisioni in vigore, con i motivi che servono a leggerle. Una decisione che cambia si riscrive sul posto, con una riga «modificata il … da #NNN»; un cambio sostanziale è un ADR nuovo che sostituisce il vecchio, marcato con la riga di stato «superato dall'ADR NNNN» (sezione 4.1). Un ADR solo per le decisioni con i tre criteri della sezione 4.6, con la decisione prima dell'analisi (modificata il 2026-12-03 da #824) | ADR nuovi: doppio, in parole: soft 2.500, hard 3.000 (sezione 4.6, P16). ADR 0001-0012: le dimensioni del 2026-12-03 come tetti, che possono solo scendere; la sezione 2.5 per quelli da riscrivere (modificata il 2026-12-03 da #824) | 8.517, 12.274 e 11.481 per gli ADR 0002, 0005 e 0006 |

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
| Perché si è scelto così | L'ADR in vigore che contiene la decisione, riscritto sul posto; un ADR nuovo se la decisione cambia in modo sostanziale. Una decisione senza i tre criteri della sezione 4.6 sta nella decisione dell'operatore sull'issue o in una riga della documentazione (modificata il 2026-12-03 da #824) | Guida, reference, runbook |
| Come ci si è arrivati | PR, commit, diario del progetto; per un ADR, la riga «modificata il … da #NNN» | Ogni documento |

**Gli ADR.** Un ADR contiene le decisioni in vigore, non la loro storia:

- **una decisione che cambia si riscrive sul posto**, al presente, con una riga «modificata il <data> da #NNN» accanto alla decisione; la storia sta in git e nelle PR. Non si aggiunge una precisazione in coda;
- **un cambio di una decisione sostanziale è un ADR nuovo**, che sostituisce il vecchio; il vecchio riceve solo la riga di stato «superato dall'ADR NNNN», e resta. Un ADR nuovo nasce solo con i criteri della sezione 4.6, e segue la sua forma (modificata il 2026-12-03 da #824);
- **le ancore** citate da altri ADR, dai documenti e dai test e controllate da `tests/test_doc_links.py` restano risolvibili (titolo invariato, `<a id="…">`, o i link aggiornati nella stessa PR): un vincolo da rispettare, non un motivo per non riscrivere.

### 4.2 Riscrivere o togliere invece di aggiungere

1. **Una PR che cambia un comportamento descritto riscrive la frase che lo descrive**, al presente. Non aggiunge "as before", "since #N" o "no longer" accanto alla frase vecchia.
2. **Una PR che toglie un comportamento toglie il suo testo**, in tutte le sedi che lo citano.
3. **Niente testo per codice che non c'è.** Un documento descrive il codice del suo commit: niente "(from #N)" né "until #N lands".
4. **Una regola si scrive una volta.** Una PR che la tocca altrove mette un rimando; se trova una copia, la sostituisce con il rimando.
5. **Un file oltre il suo limite non cresce.** Una PR che lo porterebbe oltre sposta o condensa nella stessa PR, oppure è preceduta da un'issue di riordino.
6. **I numeri di issue sono riferimenti, non racconto**: "(#N)" accanto alla regola che l'issue ha introdotto, una volta.
7. **Nel protocollo la compatibilità dei record è una sottosezione** di ciascun record, non frasi sparse.

Le regole 1-4 e 6 valgono anche per gli ADR: una PR che cambia una decisione riscrive la decisione, senza "dal #N", "fino a #N" o "come prima" nel testo; le sole tracce sono la riga «modificata il … da #NNN» e la riga di stato.

### 4.3 Controlli automatici possibili

- **Limiti di dimensione.** Un test della suite con una tabella file → limite (parole per i documenti, byte del primo messaggio composto per i runbook), che fallisce oltre il limite. Si parte con le dimensioni di oggi come tetti, che possono solo scendere: una PR che accorcia un file abbassa il suo tetto. Raggiunta la struttura della sezione 3, i tetti diventano i limiti della sua tabella.
- **Frasi di storia.** Un test che conta, per guida, reference, runbook, `ops/README.md` e gli ADR di `docs/adr/`, le righe con le forme della sezione 2.4 ("since #N", "until #N", "as before", "no longer", "(from #N)", "dal #N", "come prima", "non più"), e negli ADR i titoli "Precisazione del …", con un conteggio di partenza per file che può solo scendere; una riga nuova fallisce con file e riga. Esenti i titoli di `ops/host/migrate.md`, le sottosezioni di compatibilità del protocollo e, negli ADR, la riga di stato e le righe «modificata il … da #NNN». `<!-- doc-links: ignore -->` resta lo strumento per un'eccezione rivista, come in `tests/test_doc_links.py`.
- **Una regola in una sede.** Per i duplicati della sezione 2.3, test come tests/test_devloop_docs.py:346-370, che oggi garantisce le modalità di merge descritte una volta sola: la sede ha il titolo, e le altre pagine non copiano le righe di tabella o le frasi che la distinguono.
- **Il runbook nel suo limite.** Un test che compone il primo messaggio di ogni ruolo come `start-role.sh` e verifica che resti sotto il limite della sezione 3, molto prima di quello del kernel.

### 4.4 Come si legge una pagina dell'operatore

(modificata il 2026-12-02 da #789)

Le sezioni 3 e 4.1 dicono dove va un contenuto e quanto può crescere un documento; questo criterio dice come si legge. Oggi il README si apre con la storia del progetto, e la guida è ordinata per meccanismo ("The loop", "Merge modes", "Notices to the operator"), non per quello che l'operatore deve fare; nessuna pagina mostra il ciclo in un disegno.

Il criterio vale per il README e per ogni pagina di `docs/devloop/` rivolta all'operatore (P9), cioè con l'operatore fra i pubblici della sezione 3: la guida, la guida rapida (`docs/devloop/quickstart.md`) e le pagine della reference. Nella reference un titolo che nomina la chiave o il comando che il lettore cerca è già la sua domanda, e le tabelle restano complete, perché il dettaglio sta lì. Fuori dal perimetro restano solo le pagine di `docs/devloop/` senza l'operatore fra i pubblici (il protocollo e i runbook di `docs/devloop/roles/`) e i documenti fuori da `docs/devloop/`, che seguono le regole delle sezioni 4.1 e 4.2.

- **Prima a cosa serve, poi come funziona.** Ogni pagina si apre con due o tre frasi: per chi è, cosa permette di fare, cosa resta all'operatore.
- **Titoli come compiti o domande del lettore**: "Start work on an issue", "Unblock a PR", "What happens during a round?", "When something goes wrong"; non nomi di meccanismi. Un titolo che è una chiave (test, codice, ancore citate dagli ADR, sezione 1, vincoli) cambia solo con il suo `<a id="…">` o con i riferimenti aggiornati nella stessa PR.
- **L'esempio prima della regola.** Un comando o un caso concreto apre la sezione; le regole e le eccezioni seguono, o stanno nella reference.
- **Un disegno del ciclo** in Mermaid: testo nel repository, reso da GitHub, niente immagini binarie. Mostra `agent:ready` → implementer → reviewer → round di correzione → `agent:ready-to-merge` → merge, con i punti in cui decide l'operatore.
- **Tabelle brevi** per comandi, label e opzioni, con una riga di scopo ciascuna; il dettaglio sta nella reference.
- **Onestà sui limiti.** Cosa devloop non garantisce si dice in chiaro: per esempio, la review degli agent non sostituisce la decisione dell'operatore.
- **Niente storia**, anche nel README, come P8 già chiede per guida, reference e runbook.

Il criterio lo applicano la riscrittura del README (Q16) e la guida breve (Q7); la guida rapida e le pagine della reference lo seguono dalla prima PR che le riscrive (Q6 divide la reference senza riscriverla); ogni pagina nuova per l'operatore nasce così.

### 4.5 Il limite doppio del README

(modificata il 2026-12-02 da #789)

Il limite del README è in parole e doppio (P10): **spazio per essere chiari, non per essere prolissi**. Le parole si contano come nella sezione 1: sul file intero, tabelle e disegno compresi, come `wc -w`.

- **Hard limit.** Fa fallire la suite, come oggi le 120 righe di `tests/test_readme_structure.py`. Una PR che porterebbe il README oltre condensa nella stessa PR (sezione 4.2, regola 5).
- **Soft limit.** Non fa fallire la suite: superarlo è il segnale per una revisione di sintesi. Il meccanismo proposto:
  1. il test, oltre il soft limit, passa e scrive nel suo output una riga con il numero di parole e i due limiti (per esempio `README.md: 1.640 parole, oltre il soft limit di 1.500 (hard 2.000)`);
  2. la PR che porta il README oltre il soft limit, o che lo fa crescere quando è già oltre, lo dice nella descrizione e motiva il testo in più;
  3. il reviewer verifica che il testo in più serva alla chiarezza (un esempio, una riga di tabella, una risposta a una domanda frequente) e non ripeta la guida o la reference; se no, un finding chiede la sintesi. Una PR oltre il soft limit senza la motivazione nella descrizione riceve lo stesso finding.
- **I valori**: soft limit 1.500 parole, hard limit 2.000 ([P12](#decisioni-riservate-alloperatore)); si cambiano solo con una modifica di questo ADR, come gli altri limiti della sezione 3.
- **Gli altri documenti** ([P13](#decisioni-riservate-alloperatore)). Lo schema non vale per i tetti di Q1, che sono le dimensioni di oggi e possono solo scendere: restano singoli e bloccanti. Vale per i limiti finali di Q11: l'hard limit è il valore della sezione 3 e fa fallire la suite, il soft limit è l'80% di esso e fa scattare la revisione di sintesi con lo stesso meccanismo del README.
- **Gli ADR nuovi** hanno lo stesso limite doppio, con i valori della sezione 4.6 (P16) (modificata il 2026-12-03 da #824).

### 4.6 Quando serve un ADR, e com'è fatto

(modificata il 2026-12-03 da #824)

Ogni ADR costa la scrittura dell'agent, la review, il merge riservato all'operatore e la lettura dell'operatore, che è il collo di bottiglia. Le due regole valgono per gli ADR nuovi, dal 0013; quelli in vigore non si riscrivono per seguirle (P15).

**Quando serve un ADR.** Solo per una decisione che è insieme:

1. **difficile da tornare indietro**;
2. **sorprendente senza il contesto**: chi legge il codice o la documentazione si chiederebbe perché;
3. **il risultato di un compromesso reale** fra alternative.

Altrimenti basta la decisione dell'operatore sull'issue, un `/devloop approve <testo>` che i reviewer vedono, o una riga della documentazione nella sua sede (sezione 4.1). Un ADR che ha i tre criteri può essere di poche frasi.

**Com'è fatto un ADR.**

- **Prima la decisione e le sue conseguenze, poi l'analisi.** Chi legge solo l'inizio sa cosa è deciso e cosa cambia; contesto, metodo e verifica vengono dopo.
- **Un limite doppio, in parole: soft 2.500, hard 3.000** (P16), con il meccanismo della sezione 4.5: l'hard limit fa fallire la suite, il soft limit fa scattare la revisione di sintesi. Le parole si contano sul file intero, come `wc -w`.
- **Le alternative scartate in una riga ciascuna**, con il motivo.
- **Il registro delle domande «come proposte» resta, breve**: la domanda, le alternative e la scelta, senza ripetere l'analisi.

I tetti degli ADR 0001-0012 sono le loro dimensioni in parole al 2026-12-03, che possono solo scendere, come i tetti di Q1: una PR che riscrive sul posto una loro decisione resta sotto il tetto condensando nella stessa PR (sezione 4.2, regola 5), e una che li accorcia abbassa il tetto. Li controlla `tests/test_adr_limits.py`, che tratta come nuovo ogni ADR senza tetto.

## 5. Piano a passi

Ogni passo è un'issue con una PR di dimensione rivedibile, aperta dopo l'approvazione di questo ADR. In tutti i passi: le ancore citate dagli ADR restano risolvibili (titolo invariato, `<a id="…">` nella nuova sede, o il link dell'ADR aggiornato nella stessa PR, che allora mergia l'operatore); i titoli di `ops/host/migrate.md` restano tutti; i test che leggono una sezione si aggiornano nella PR che la sposta; `[docs.map]` e `[prompts]` si cambiano nel file di progetto, con un passo sull'host.

| Passo | Titolo proposto | Perimetro | Dipende da | Review e passo sull'host |
|---|---|---|---|---|
| Q1 | test: limiti di dimensione e frasi di storia della documentazione | I due primi controlli della sezione 4.3, con i valori di oggi come tetti: da qui la documentazione non cresce senza una scelta | — | Livello 1; nessun passo |
| Q2 | docs: correzioni di fedeltà senza ristrutturare | C1, C5; S1 (con la sua voce in `tests/test_readme_structure.py`), S2, S3, S5-S9; D12, D13 | Q1 | Livello 1; nessun passo |
| Q3 | docs: nome della sezione di sviluppo del README | S4: il titolo nel README, `[prompts] instructions` dell'esempio `ops/host/ssdlc/project.toml`, il test che legge la sezione | P7 | Livello 1; passo sull'host (il file di progetto), con la sua sezione di `ops/host/migrate.md` |
| Q4 | docs: nomi dei parametri al posto dei valori dell'host | C4, secondo P5 | P5 | Livello 1; nessun passo |
| Q5 | ops: runbook con una parte comune, per assetto | D1, la parte dei ruoli di D2, C2 e C3 con #751: parte comune, parti dei ruoli, composizione in `start-role.sh`, test del limite. Restano i titoli usati da `start-role.sh` e dal watchdog e le ancore citate dagli ADR | #751, P6 | Livello 1; le sessioni prendono il runbook nuovo al loro riavvio |
| Q6 | docs: reference e protocollo per aree, e mappa | Divisione senza riscrivere, come I4 dell'ADR 0003; voci di `[docs.map]` per pagina e per `ops/`; tests/test_devloop_docs.py:38-80 e i test che leggono sezioni della reference | P3 | Livello 2 se tocca i commenti di `devloop/config.toml`; passo sull'host (la mappa) |
| Q7 | docs: guida dell'operatore breve | In due o tre PR per gruppi di sezioni: il contenuto di riferimento passa alla reference (D2, D3, D6, D9), l'installazione a `ops/` (Q8). Il testo che resta segue il criterio di stile della sezione 4.4 (modificata il 2026-12-02 da #789). Restano i titoli di livello 2 fissati da tests/test_doc_links.py:435-436; si aggiornano i test che cercano un titolo `####` della guida | Q6, Q8 | Livello 1 |
| Q8 | ops: procedure dell'host in un solo posto | D7, D8, D11; la preparazione degli avvisi solo in migrate.md (D3); ops/README.md:1609-1631 come rimandi; riposo, pausa, manutenzione e watchdog fuori dal passo 10 (D2); lo schema delle sezioni di migrate.md e, secondo P4, la riduzione dei passi vecchi | P4 | Livello 1; nessun passo |
| Q9 | docs: compatibilità dei record nel protocollo | Sezione 2.4, protocollo: le frasi "Since #N" diventano descrizione presente più sottosezioni di compatibilità | Q6 | Livello 1 |
| Q10 | docs: AGENTS.md entro il suo limite | D4, D5: le regole restano, i dettagli degli script passano alla reference | Q6 | `sensitive_paths` (livello 2) e `operator_only_paths`: merge dell'operatore |
| Q11 | test: limiti finali | I tetti di Q1 diventano i limiti della sezione 3, doppi come quello del README (sezione 4.5, P13): l'hard limit è il valore della sezione 3, il soft limit l'80% di esso (modificata il 2026-12-02 da #789) | Q2-Q10 | Livello 1 |
| Q12 | docs(adr): ciclo degli ADR con la riscrittura sul posto | Il [ciclo](README.md#ciclo-di-un-adr) di `docs/adr/README.md` con la regola della sezione 4.1: le decisioni in vigore si riscrivono, con la riga «modificata il … da #NNN»; un ADR nuovo sostituisce il vecchio, che riceve la riga di stato. Il registro delle domande «come proposte» resta, breve, come nella sezione 4.6; negli ADR in vigore lo cambiano solo Q13-Q15 (sezione 2.5) (modificata il 2026-12-03 da #824). Resta la formula "Decise dall'operatore il <data>", che il controllo di prontezza riconosce (tests/test_devloop_supervision.py:1068-1070) | — | Merge dell'operatore (`docs/adr/`) |
| Q13 | docs(adr): ADR 0002 riscritto sul posto | Sezione 2.5: le decisioni in vigore al posto delle dieci precisazioni, con le ancore citate da documenti e test (sezione 1, vincoli) tenute con `<a id="…">` o aggiornate nella stessa PR; i test che leggono il testo (tests/test_ops.py, tests/test_devloop_coordinator_perimeter.py, tests/test_devloop_supervisor_own_prs.py) | Q12 | Merge dell'operatore (`docs/adr/`) |
| Q14 | docs(adr): ADR 0005 riscritto sul posto | Sezione 2.5: D2-D10 con le precisazioni fuse nel testo, la policy di fiducia in una sezione sua; le ancore citate (`#4-decisioni-riservate-alloperatore`, `#round-di-review`, `#capacità`, `#budget-dopo-365`); tests/test_devloop_trust_policy.py:266, :460 e :551 | Q12 | Merge dell'operatore (`docs/adr/`) |
| Q15 | docs(adr): ADR 0006 riscritto sul posto | Sezione 2.5: D1-D6 con le precisazioni fuse nel testo, i punti aperti già risolti chiusi; le ancore citate (`#38-più-progetti-sullo-stesso-host`, `#5-piano-delle-issue`); tests/test_ops.py:13165 | Q12 | Merge dell'operatore (`docs/adr/`) |
| Q16 | docs: README riscritto secondo il criterio di stile | Il README con il contenuto della sua riga nella sezione 3 e il criterio della sezione 4.4, entro il limite doppio della sezione 4.5; in `tests/test_readme_structure.py` il controllo delle 120 righe diventa il limite doppio in parole, e le frasi fissate si aggiornano al contenuto nuovo (la storia ssdlc → devloop esce dal README e resta nell'ADR 0007). Il titolo della sezione di sviluppo resta quello di `[prompts] instructions` (lo cambia solo Q3). Se Q2 non è ancora fatto, Q16 assorbe le sue parti sul README (S2, S3, D12, D13). L'implementer si sceglie con la label `impl:` della sua issue (P11) (modificata il 2026-12-02 da #789) | — | Livello 1; nessun passo |

**La riga di stato dell'ADR 0003.** All'approvazione di questo ADR l'ADR 0003 riceve solo la riga di stato «superato dall'ADR 0009», nessuna precisazione: nella PR che approva questo ADR o, se non c'è, nella prima PR del piano, che allora la mergia l'operatore.

Ordine: Q1 subito, perché ferma la crescita mentre il resto procede. Q2, Q3 e Q4 sono indipendenti. Q6 precede Q7, perché la guida breve rimanda alle pagine della reference; Q8 procede accanto a Q7. Q5 aspetta la decisione di #751 sugli assetti. Q12 è indipendente, e precede le riscritture degli ADR, Q13-Q15, che procedono accanto agli altri passi. Q16 è indipendente dagli altri passi (modificata il 2026-12-02 da #789). Q11 chiude.

## Decisioni riservate all'operatore

Decise dall'operatore il 2026-12-01, con la [richiesta sulla PR #756](https://github.com/brushtyler/devloop/pull/756#issuecomment-7318962406). Lo stato di questo ADR resta "proposto" fino al merge, che è l'approvazione.

1. **P1, forma.** Un ADR nuovo, questo, che **sostituisce l'ADR 0003**: la sezione 3 descrive la struttura intera, con ciò che dell'ADR 0003 resta valido. L'ADR 0003 non riceve precisazioni, solo la riga di stato «superato dall'ADR 0009», nella PR che approva questo ADR o nella prima del piano. Scartata: una precisazione dell'ADR 0003.
2. **P2, i limiti.** In parole per i documenti e in byte per il primo messaggio dei runbook, con i valori della sezione 3, partendo dai tetti di oggi (Q1). Scartato: i limiti in righe.
3. **P3, reference e protocollo.** Pagine per area, ciascuna sotto il limite, con la mappa per pagina. La tabella del perimetro dei comandi del coordinatore (D9) sta nella reference. Scartato: un file ciascuno con un indice.
4. **P4, `ops/host/migrate.md`.** I passi già applicati su ogni host servito restano con il loro titolo, ridotti a una riga con il rimando al commit che conteneva il testo intero; un progetto fermo a un tag applica i passi dal checkout del suo tag (migrate.md:21-29), che ha il testo intero. Scartati: tutto resta, con lo schema solo per le sezioni nuove; un file per passo, che cambierebbe il contratto del `host_step`.
5. **P5, i valori dell'installazione di questo repository.** Solo i nomi dei parametri, ovunque. Scartato: ammettere i valori che derivano dai default con `PROJECT=devloop`.
6. **P6, i runbook.** `start-role.sh` compone parte comune e parte del ruolo nel primo messaggio. Gli assetti dei ruoli restano a #751. Scartati: il runbook che chiede di leggere la parte comune; i duplicati con un test che li vuole identici.
7. **P7, la sezione "Developing SSDLC" del README.** Diventa "Developing devloop", con il passo sull'host per `[prompts]` (Q3). Scartato: tenere il nome.
8. **P8, la storia.** Fuori da guida, reference e runbook: nelle PR, nel diario e, per gli ADR, nella riga «modificata il … da #NNN»; nel protocollo solo come compatibilità dei record. Scartato: una sezione "Cronologia" in fondo a ogni documento.

Decise dall'operatore il 2026-12-02, con l'[issue #789](https://github.com/brushtyler/devloop/issues/789) (P9-P11) e con la [richiesta sulla PR #791](https://github.com/brushtyler/devloop/pull/791#issuecomment-7357539065) (P12, P13) (modificata il 2026-12-02 da #789):

9. **P9, il criterio di stile.** Entra in questo ADR, modificato sul posto (sezione 4.4), con il passo di riscrittura del README (Q16).
10. **P10, il limite del README.** In parole, con un soft limit che serve solo a far scattare la revisione e un hard limit che blocca (sezione 4.5): spazio per essere chiari, non per essere prolissi. Scartato: il limite in righe.
11. **P11, l'implementer della riscrittura del README.** Q16 è la prova di un implementer diverso per la documentazione, scelto con la label `impl:` sulla sua issue; l'esito decide se usarlo anche per Q7.

12. **P12, i valori del limite del README.** Soft limit 1.500 parole, hard limit 2.000 (sezione 4.5): il doppio del README di oggi (738 parole) per il contenuto che la sua riga nella sezione 3 chiede, e un margine di un terzo fra i due limiti. Scartati: soft 1.200 e hard 1.600, che rischiano la revisione già alla prima riscrittura; soft 2.000 e hard 3.000, che porterebbero il README a quasi un terzo della guida breve.
13. **P13, lo schema soft/hard per gli altri documenti.** Non vale per i tetti di Q1, che possono solo scendere; vale per i limiti finali di Q11, con l'hard limit uguale al valore della sezione 3 e il soft limit all'80% di esso (sezione 4.5). Scartati: lo schema solo per il README; un soft limit anche sotto i tetti di Q1, che segnalerebbe ogni PR.

Decise dall'operatore il 2026-12-02 e il 2026-12-03, con i commenti sull'issue #798 ([sede della pagina](https://github.com/brushtyler/devloop/issues/798#issuecomment-7362514786) e [limite doppio](https://github.com/brushtyler/devloop/issues/798#issuecomment-7379547393)) (modificata il 2026-12-03 da #798):

14. **Pagina sul self-hosting (`docs/self-hosting.md`).** Pagina nuova nella sezione 3, con limite doppio in parole come il README (sezione 4.5): soft limit 1.500 parole, hard limit 2.000, controllato dal test dei limiti di dimensione. La sezione "The pinned controller" di `docs/development.md` diventa un rimando alla pagina. Scartate: sezione dentro `docs/development.md`; soli rimandi senza testo nuovo.

Decise dall'operatore il 2026-12-03, con l'[issue #824](https://github.com/brushtyler/devloop/issues/824) (P15) e con la [richiesta sulla PR #831](https://github.com/brushtyler/devloop/pull/831#issuecomment-7394473654) (P16) (modificata il 2026-12-03 da #824):

15. **P15, quando serve un ADR e com'è fatto.** Le due regole della sezione 4.6, per gli ADR nuovi; gli ADR in vigore non si riscrivono per seguirle. Un test dei limiti per `docs/adr/` parte dalle dimensioni di oggi per quelli esistenti, che possono solo scendere.

16. **P16, i valori del limite degli ADR nuovi.** Soft limit 2.500 parole, hard limit 3.000 (sezione 4.6). Gli ADR recenti misurano 5.832 (0011), 6.196 (0010) e 6.847 (0012) parole, le loro sezioni delle decisioni 959, 2.023 e 1.095: l'hard limit tiene le decisioni con un'analisi breve, in circa metà di un ADR recente. Il soft limit non segue l'80% di P13, che vale per Q11. Scartati: soft 2.000 e hard 2.500, la proposta della PR; soft 1.200 e hard 1.500, che non tengono le sole decisioni dell'ADR 0010; soft 3.200 e hard 4.000, con poca spinta alla sintesi.

Resta **aperto**, e chi lo incontra lo tratta come decisione dell'operatore ancora da prendere (modificata il 2026-12-03 da #824):

- il criterio con cui Q8 stabilisce che un passo di `ops/host/migrate.md` è applicato su ogni host servito (P4).

Dell'ADR 0003 restano in vigore le decisioni riprese nella sezione 3. Restano valide le decisioni riservate degli ADR 0001, 0002, 0006 e 0007.

## Precedenti

- [ADR 0003](0003-struttura-della-documentazione.md): il primo audit, la struttura in guida, reference e protocollo, il piano I1-I10. Questo ADR lo sostituisce.
- [ADR 0002](0002-ruoli-e-responsabilita.md): i ruoli e le decisioni su riposo, pausa e manutenzione, da riscrivere sul posto (sezione 2.5, Q13).
- [ADR 0006](0006-devloop-su-altri-repository.md): file di progetto e overlay sull'host (R3, R6), guida rapida (R9).
- #203 e #204: la mappa codice → documenti, e il controllo di link, ancore e percorsi.
- #751: gli assetti dei ruoli, da cui dipendono C2, C3 e il passo Q5.
- Il [ciclo degli ADR](README.md#ciclo-di-un-adr).
