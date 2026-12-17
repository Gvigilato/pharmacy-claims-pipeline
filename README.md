# Pharmacy Claims Pipeline

A medallion pipeline (**bronze → silver → gold**) for pharmacy claims. It reads the
pharmacy, claim and revert datasets, then produces:

| Goal | Gold output |
|---|---|
| 2. Metrics by `npi` + `ndc` | `gold/metrics_by_npi_ndc.json` |
| 3. Top 2 cheapest chains per drug | `gold/top_chains_by_ndc.json` |
| 4. Most prescribed quantities per drug | `gold/most_prescribed_quantity_by_ndc.json` |

It is pure Python 3.10+ with **no runtime dependencies** and no data processing
framework. `pytest` is only needed to run the tests.

## Quick start

```bash
git clone <this-repo> && cd pharmacy-claims-pipeline

# Option A: run straight from the source tree
PYTHONPATH=src python -m claims_pipeline \
    --pharmacies data/pharmacies \
    --claims     data/claims \
    --reverts    data/reverts \
    --output     output

# Option B: install it as a CLI (with test dependencies)
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
claims-pipeline --pharmacies data/pharmacies --claims data/claims --reverts data/reverts
```

On Windows (PowerShell):

```powershell
$env:PYTHONPATH = "src"
python -m claims_pipeline --pharmacies data/pharmacies --claims data/claims --reverts data/reverts --output output

# or, installed as a CLI
python -m venv .venv; .venv\Scripts\Activate.ps1
pip install -e ".[dev]"
claims-pipeline --pharmacies data/pharmacies --claims data/claims --reverts data/reverts
```

| Option | Default | Description |
|---|---|---|
| `--stage {all,silver,gold}` | `all` | `silver`: bronze → silver. `gold`: reads the published silver from `--output` and builds gold, with no bronze needed. |
| `--pharmacies DIR [DIR ...]` | — | Pharmacy dataset (CSV `chain,npi` or JSON `{id, chain}`) |
| `--claims DIR [DIR ...]` | — | Claim events (JSON array or NDJSON) |
| `--reverts DIR [DIR ...]` | — | Revert events (JSON array or NDJSON) |
| `--output DIR` | `output` | Root folder for every layer |
| `--workers N` | CPU count | Size of the process pool |

Every input option accepts **one or more** directories (or files), and directories
are scanned recursively. The command exits with `0` on success and `1` when the
data quality gate fails. In that case gold is not published; silver and the quarantine are.

### Output layout

```
output/
├── silver/                  clean, conformed and deduplicated records (NDJSON)
│   ├── pharmacies.ndjson
│   ├── claims.ndjson        + chain, unit_price, is_reverted, reverted_at
│   └── reverts.ndjson
├── quarantine/              every rejected record: source_file, position, reason, raw
│   ├── pharmacies.ndjson
│   ├── claims.ndjson
│   └── reverts.ndjson
├── gold/                    the three business outputs (JSON, format from the spec)
└── _run_report.json         row counts, quarantine by reason, data quality results
```

### Sample data

`data/` holds the **official sample files** sent with the exercise, already
uncompressed and committed byte-for-byte as delivered (`.gitattributes` turns off
line-ending conversion there). Nothing needs to be downloaded: clone and run the
Quick start.

| Folder | Files | Records |
|---|---|---|
| `data/pharmacies/` | 1 CSV | 17 pharmacies |
| `data/claims/` | 28 JSON | 27,076 claims |
| `data/reverts/` | 4 JSON | 308 reverts |

Running the Quick start command on it gives 22,988 claims in silver, 4,088
claims and 48 reverts in quarantine, and 170 / 10 / 10 rows in the three gold
outputs, with every quality check passing.

### Tests

```bash
pip install -e ".[dev]"   # or: pip install pytest
pytest
```

| File | What it covers |
|---|---|
| `test_readers.py` | Schema validation and the reason for each reject; JSON array and NDJSON parsing |
| `test_silver.py` | Scope, deduplication (last write wins), revert matching, enrichment, quarantine reasons |
| `test_gold.py` | Business rules of goals 2–4 against hand-computed values |
| `test_pipeline.py` | Full run through the CLI; gold built alone from published silver; the SQL reconciliation agrees and catches a wrong value; a failed quality gate blocks gold |

## Source data model

The three source datasets and how they relate. `chain` and `ndc` are attributes,
not tables: a chain groups pharmacies, and a drug is identified by its `ndc` on
each claim.

```mermaid
erDiagram
    PHARMACY |o--o{ CLAIM : "npi"
    CLAIM |o--o{ REVERT : "claim_id"

    PHARMACY {
        string npi PK "unique; first occurrence wins"
        string chain "a chain has 1..N pharmacies"
    }
    CLAIM {
        string id PK "event id; last write wins"
        string npi FK "should match a pharmacy"
        string ndc "drug"
        number quantity "> 0, may be fractional"
        number price "> 0, total for the claim"
        string timestamp "ISO-8601"
    }
    REVERT {
        string id PK "event id; last write wins"
        string claim_id FK "should match a claim"
        string timestamp "ISO-8601"
    }
```

| Relationship | Expected cardinality | Off-contract case and how it is handled | Official sample |
|---|---|---|---|
| chain → pharmacy | 1 : 1..N | — | 3 chains, 5–6 pharmacies each |
| pharmacy → claim | 1 : 0..N | — | every pharmacy has claims (710–3,250) |
| claim → pharmacy | N : 1 | `npi` not in the pharmacy dataset → `unknown_npi` | 4,085 claims from 3 unknown NPIs |
| claim → revert | 1 : 0..1 effective | more than one revert → counted once, `reverted_at` is the earliest | 3 claims with 2 reverts (same `id` redelivered) |
| revert → claim | N : 1 | claim missing or not in silver → `claim_not_found` | 45 reverts |
| `id` in claims / reverts | unique | repeated `id` → latest `timestamp` kept, others `duplicate_id_superseded` | 3 duplicate revert ids |
| `npi` in pharmacies | unique | repeated `npi` → first kept, others `duplicate_npi` | none |

In the diagram, `|o` means *zero or one*: a claim may point to an unknown
pharmacy and a revert to an unknown claim, so neither side is guaranteed. Those
rows are not dropped; they go to the retryable quarantine (see
[Quarantine reasons](#quarantine-reasons)).

## How the results are verified

Four independent layers, from cheapest to strongest:

1. **Nothing is dropped silently.** Every input record ends up in silver or in
   quarantine with a reason. On the official sample, 27,076 claims were read:
   22,988 reached silver and 4,088 went to quarantine (4,085 `unknown_npi`,
   3 `invalid_fields`).
2. **A data quality gate** (8 checks). Gold totals are reconciled against
   silver, and the gate checks grain, ordering and coverage. A failure blocks
   the publish.
3. **Unit and end-to-end tests** (21). The business rules are checked against
   hand-computed values, including edge cases.
4. **Independent reconciliation in SQL.** `scripts/reconcile.py` recomputes
   goals 2, 3 and 4 straight from the raw files, using SQLite (stdlib `sqlite3`
   and its JSON functions), and compares the result row by row with the gold
   JSONs. It imports nothing from the pipeline: validation, scope,
   deduplication, revert matching and the aggregations are written again in
   SQL. For a logic error to go unnoticed, it would have to be made twice, the
   same way, in two different paradigms.

```bash
python scripts/reconcile.py --pharmacies data/pharmacies --claims data/claims \
    --reverts data/reverts --gold output/gold
```

Result on the official sample data: all three outputs match exactly (170, 10
and 10 rows, 0 mismatches). As a sanity check, deliberately corrupting a gold
file makes it fail.

### Data observations (official sample)

* **Each pharmacy charges one fixed unit price per drug.** All 170
  pharmacy × drug pairs have exactly one unit price. Across the whole dataset
  there are only 8 distinct values, in two clusters: 0.3–2.9 and 676.1–884.6.
  `price` always equals `unit_price × quantity`, so the data is internally
  consistent. This is not a unit-versus-total mix-up.
* **This explains the large gaps in goal 3.** For drug `00002323401`, `saint`
  averages 1.79 and `health` averages 293.58. Inside `health`, one pharmacy
  charges 884.6 per unit while others charge 2.1–2.9. A chain average blends
  very different pharmacies. It answers the question as asked, but a
  pharmacy-level view (goal 2 already has it) is what spots the outliers.
* No claim needed price or quantity correction. The values above are reported
  as they are.

## Architecture

```
 bronze (input dirs, read-only)
   │  pharmacies ──► main process: parse + validate
   │  claims, reverts ──► process pool (one task per file): parse + validate
   ▼
 silver stage ── scope filter, last-write-wins dedup, revert matching, enrichment
   │              publish silver/ and quarantine/ (with reasons)
   ▼
 gold stage ──── reads silver/ from storage → goals 2, 3 and 4
   │              quality gate (8 checks) ── fail ──► gold not published, exit 1
   ▼
 publish gold/ + _run_report.json
```

```
src/claims_pipeline/
├── readers.py    # bronze: discovery, parsing, validation -> record or reject reason
├── silver.py     # silver: scope, dedup, revert matching, enrichment, quarantine
├── metrics.py    # gold: aggregations for goals 2-4 (pure functions)
├── quality.py    # data quality gate
├── storage.py    # JSON/NDJSON writing and atomic folder publishing
├── pipeline.py   # orchestration + run report
└── __main__.py   # CLI
```

**Design decisions**

* **Bronze is the raw input as delivered.** It is never modified. A record that
  fails validation stays traceable: its quarantine entry keeps `source_file`
  and `position`.
* **Parallel parsing.** Claims and reverts are parsed in a `ProcessPoolExecutor`,
  one task per file. `--workers` defaults to all cores, so 10 on the target
  instance. Processes are used because JSON parsing is CPU-bound and limited by
  the GIL. Pharmacies are a single small file, parsed in the main process.
* **Gold reads silver from storage, not from memory.** The two stages are
  independent jobs: gold only sees what silver published, exactly as it would
  in production, where the two rarely run in the same process. `--stage gold`
  rebuilds the business outputs from an existing silver without touching
  bronze. Keeping silver in memory would work here only because this is a
  small, full-recompute batch.
* **Write-audit-publish.** Gold goes through the quality gate before it is
  written. Every layer is written to a staging folder and swapped in whole, so
  a reader never sees a half-written layer. If the gate fails, the previous
  gold stays untouched. Re-runs on the same input give identical output.

### Data quality checks

Like dbt tests, each check counts failing rows. Every result goes to
`_run_report.json`.

* Grain of `metrics_by_npi_ndc` is unique, and `reverted ≤ fills`.
* Gold reconciles with silver: total `fills`, total `reverted` and `total_price`.
* The chain ranking has 1–2 entries, sorted by price.
* The quantity list has 1–5 unique values.
* Every drug in silver appears in goals 3 and 4.

Validity rules such as `price > 0` or unique ids are enforced while silver is
built, so the gate does not repeat them.

### Quarantine reasons

| Reason | Retryable | Meaning |
|---|---|---|
| `invalid_json` | no | Line or file is not valid JSON |
| `not_an_object` | no | Record is not a JSON object |
| `invalid_fields:<f1,f2>` | no | Field missing, empty, wrong type, non-positive number or bad timestamp |
| `duplicate_id_superseded` | no | Another event with the same `id` and a later `timestamp` was kept (last write wins) |
| `duplicate_npi` | no | Pharmacy listed more than once; the first occurrence is kept |
| `unknown_npi` | **yes** | Claim from a pharmacy that is not in the pharmacy dataset (yet) |
| `claim_not_found` | **yes** | Revert whose claim is not in silver (yet) |

*Retryable* rows are not bad data: they are valid events still waiting for the
data they depend on. Silver is rebuilt from bronze on every run, and bronze is
never deleted, so they enter silver automatically on the first run after the
missing pharmacy or claim arrives. The others are terminal and stay for audit.

## Assumptions and business rules

1. **Scope:** only claims whose `npi` exists in the pharmacy dataset reach silver.
2. **Validation:** a record is rejected if it is not an object, if a required field
   is missing or empty, if `price` or `quantity` is not a finite number `> 0`, or if
   `timestamp` is not ISO-8601. Numeric strings are coerced.
3. **Quantity** is treated as a number, not strictly an integer. The expected output
   of goal 4 contains values like `8.5`.
4. **Duplicates — last write wins.** Claims and reverts are deduplicated by `id`,
   keeping the event with the **latest `timestamp`**. Ties are broken by read order
   (files sorted by path, then position), and the last one read wins. The
   superseded versions go to quarantine as `duplicate_id_superseded`.
   - *Why:* the sample data has reverts that share an `id` but carry different
     timestamps (for example 2024-01-02 and 2024-05-01). We read the most recent
     one as the current state of the event, as a correction or replay from the
     source would be. The rule does not depend on file order, so the result is
     deterministic.
   - *Alternative considered:* keep the earliest timestamp, i.e. when the event
     first happened. On the sample data it changes no gold metric, because the
     duplicates point to the same `claim_id`. It would only change `reverted_at`
     in silver. Switching means flipping one comparison in `silver._last_write_wins`.
   - Pharmacies listed more than once keep their first occurrence
     (`duplicate_npi`), since that dataset carries no timestamp.
5. **Reverts invalidate claims.** A claim reverted more than once counts once, and
   `reverted_at` is its earliest revert.
   - `fills` counts every claim. `reverted` counts the reverted ones.
   - `avg_price` and `total_price` exclude reverted claims, since no money changed
     hands. If every claim in a group was reverted, `avg_price` is `null` and
     `total_price` is `0`.
6. **Average unit price** = mean of `price / quantity` per claim, rounded to 2 decimals.
7. **Goal 3** ranks chains by average unit price, cheapest first, using
   non-reverted claims. Ties are broken by chain name.
8. **Goal 4** returns up to 5 quantities per drug, most frequent first, with ties
   broken by smaller quantity. It considers every claim, reverted ones included,
   because a reverted claim was still prescribed.

## Streaming design (not implemented, on purpose)

The challenge says that pharmacies change rarely and that claims and reverts are
a stream of events. This solution handles the *content* of a stream: events are
redelivered, arrive out of order, and reverts arrive before their claim. The
deduplication, the order-independent tie-break and the retryable quarantine
cover those cases.

It runs as a **batch with full recompute**, though. Every run re-reads all of
bronze and rebuilds silver, which is correct and simple at this volume (~0.5s on
the sample data). It stops being the right model when bronze keeps growing. The
incremental version would change four things:

1. **Checkpoint.** Record each processed bronze file (path, size, mtime) and
   read only new or changed files on the next run.
2. **Persistent silver with a merge.** Keep silver as a state keyed by `id`
   (Iceberg or Delta with `MERGE` in production, or SQLite locally). Merge new
   events using the same last-write-wins key used today: `(timestamp, source
   path, position)`. Since that key is a total order, the result does not
   depend on arrival order.
3. **Retryable quarantine as views.** Derive `unknown_npi` and
   `claim_not_found` from the stored events instead of copying them, so they
   join silver as soon as the missing piece arrives.
4. **Bounded memory.** Parse files in batches, and compute gold by streaming
   silver with a cursor. Memory then holds only the aggregation groups, not the
   events.

The run would stay atomic: one transaction covers data, quarantine and
checkpoint, and is rolled back if a data quality check fails. Gold would keep
being recomputed from silver, which is cheap and needs no retraction logic.

I built and tested this version (see commit `2ba8822`: 8 extra tests, and
out-of-order batches give the same gold as a full refresh). I then took it out
to keep the solution proportional to the exercise. It added ~160 lines and a
storage layer for a volume that does not need one yet.

## Scaling notes

* **Storage format:** store silver as Parquet, partitioned by date, so reads
  are selective.
* **Incremental processing:** implement the streaming design above once bronze
  outgrows a full recompute.
* **Framework for gold:** compute goals 3 and 4 with Spark reading silver,
  which the challenge allows.
