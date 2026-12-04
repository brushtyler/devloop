# Architecture Decision Records

Questa directory contiene gli ADR del repository: le decisioni di progetto, con il contesto, le alternative e le scelte dell'operatore. `docs/adr/` è in `operator_only_paths` ([`devloop/config.toml`](../../devloop/config.toml)): una PR che la tocca la mergia solo l'operatore.

| ADR | Titolo |
|---|---|
| [0001](0001-prodotto-unico-fasi-su-tracker.md) | Un unico prodotto, con le fasi su issue e PR e il backend come porta |
| [0002](0002-ruoli-e-responsabilita.md) | Ruoli e responsabilità, e modalità di merge `off`, `strict` e `auto` |
| [0003](0003-struttura-della-documentazione.md) | Audit della documentazione e struttura di destinazione |
| [0004](0004-passo-2-budget-stato-durevole.md) | Piano del passo 2 dell'ADR 0001 (budget, prenotazione e stato durevole) |
| [0005](0005-deleghe-e-ruoli-degli-agent.md) | Deleghe al supervisore, implementer generico e pool dei reviewer |
| [0006](0006-devloop-su-altri-repository.md) | devloop su altri repository (parità con il motore locale) |
| [0007](0007-da-ssdlc-a-devloop.md) | Da ssdlc a devloop, motore SSDLC congelato e rinomina del repository |
| [0008](0008-pool-di-esecuzione.md) | Pool di esecuzione condiviso fra progetti (worker, budget comune, isolamento per job) |
| [0009](0009-documentazione-audit-e-limiti-di-crescita.md) | Secondo audit della documentazione di devloop e struttura con limiti di crescita |
| [0010](0010-quota-per-gruppi-e-modello-secondo-il-lavoro.md) | Quota per gruppi di modelli e scelta di modello ed effort secondo il lavoro |
| [0011](0011-turni-in-unita-systemd-temporanee.md) | Ogni turno in un'unità systemd temporanea, con un limite di memoria per turno |
| [0012](0012-scelta-degli-agent-per-ruolo.md) | Scelta degli agent per ruolo: un modello unico per implementer e reviewer |
| [0013](0013-assistente-dell-operatore-al-posto-del-coordinatore.md) | Meno livelli di ruolo: un assistente dell'operatore al posto del coordinatore |

## Quando serve un ADR, e com'è fatto

Le regole della [sezione 4.6 dell'ADR 0009](0009-documentazione-audit-e-limiti-di-crescita.md#46-quando-serve-un-adr-e-comè-fatto) valgono per gli ADR nuovi, dal 0013; quelli in vigore non si riscrivono per seguirle.

- **Un ADR solo per una decisione** difficile da tornare indietro, sorprendente senza il contesto e risultato di un compromesso reale fra alternative. Altrimenti basta la decisione dell'operatore sull'issue, un `/devloop approve <testo>`, o una riga della documentazione.
- **Prima la decisione e le sue conseguenze, poi l'analisi.** Le alternative scartate in una riga ciascuna, con il motivo.
- **Un limite doppio, in parole: soft 2.500, hard 3.000.** Gli ADR 0001-0012 hanno come tetto la loro dimensione del 2026-12-03, che può solo scendere. Li controlla `tests/test_adr_limits.py`.

## Ciclo di un ADR

1. **Proposta.** L'ADR nasce in una PR con lo stato "proposto". Le decisioni riservate all'operatore stanno in una sezione dedicata, ciascuna con le alternative e una raccomandazione, senza prenderle.
2. **Approvazione, prima del merge.** Quando l'operatore approva, **la stessa PR**, prima del merge, aggiorna:
   - lo stato in "approvato dall'operatore con il merge di PR #N (data)";
   - la sezione delle decisioni in "Decise dall'operatore il <data>", con la scelta fatta per ogni punto e, a parte, i punti che restano aperti.

   Il registro delle domande «come proposte» resta nel documento, breve: la domanda, le alternative e la scelta. Il modello è la sezione "Decisioni riservate all'operatore" dell'[ADR 0001](0001-prodotto-unico-fasi-su-tracker.md#decisioni-riservate-alloperatore).
3. **Merge.** Il merge dell'operatore (`operator_only_paths`) è l'approvazione: un ADR su `main` con lo stato "approvato" riporta le decisioni dell'operatore.
4. **Attuazione.** Le issue che attuano le decisioni **citano la sezione dell'ADR su `main`**, non commenti di PR, che il controllo di prontezza delle issue non legge. Il controllo di prontezza ([`devloop/prompts/preflight.md`](../../devloop/prompts/preflight.md)) tratta una decisione registrata come "Decisa dall'operatore" in un ADR su `main` come decisione dell'operatore per le issue che la citano; le decisioni ancora aperte nell'ADR restano lacune.
