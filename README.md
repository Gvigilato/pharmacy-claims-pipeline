# Pharmacy Claims Pipeline

A medallion pipeline (**bronze → silver → gold**) for pharmacy claims. It reads the
pharmacy, claim and revert datasets, then produces:

| Goal | Gold output |
|---|---|
| 2. Metrics by `npi` + `ndc` | `gold/metrics_by_npi_ndc.json` |
| 3. Top 2 cheapest chains per drug | `gold/top_chains_by_ndc.json` |
| 4. Most prescribed quantities per drug | `gold/most_prescribed_quantity_by_ndc.json` |

Pure Python 3.10+, with **no runtime dependencies**. `pytest` is only needed for
the tests. The official sample data is already in `data/`, so a fresh clone runs
as is.

## Quick start

```bash
git clone <this-repo>
cd pharmacy-claims-pipeline
```

**Linux / macOS**

```bash
# Option A: run from the source tree, no installation
PYTHONPATH=src python3 -m claims_pipeline \
    --pharmacies data/pharmacies --claims data/claims --reverts data/reverts \
    --output output

# Option B: install as a CLI, with test dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
claims-pipeline --pharmacies data/pharmacies --claims data/claims --reverts data/reverts
```

**Windows (PowerShell)**

```powershell
# Option A: run from the source tree, no installation
$env:PYTHONPATH = "src"
python -m claims_pipeline --pharmacies data/pharmacies --claims data/claims --reverts data/reverts --output output

# Option B: install as a CLI, with test dependencies
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
claims-pipeline --pharmacies data/pharmacies --claims data/claims --reverts data/reverts
```

If `venv` is missing on Debian/Ubuntu, install `python3-venv`. If PowerShell
blocks `Activate.ps1`, run `Set-ExecutionPolicy -Scope Process Bypass` first.

| Option | Default | Description |
|---|---|---|
| `--stage {all,silver,gold}` | `all` | `silver`: bronze → silver. `gold`: builds gold from the silver already in `--output`, without bronze. |
| `--pharmacies DIR [DIR ...]` | — | Pharmacy dataset (CSV `chain,npi` or JSON `{id, chain}`) |
| `--claims DIR [DIR ...]` | — | Claim events (JSON array or NDJSON) |
| `--reverts DIR [DIR ...]` | — | Revert events (JSON array or NDJSON) |
| `--output DIR` | `output` | Root folder for every layer |
| `--workers N` | CPU count | Size of the process pool |

Inputs accept one or more directories or files; directories are scanned
recursively. Exit code is `0` on success and `1` when the quality gate fails, in
which case silver and quarantine are published but gold is not.

### Output

Every layer is stored as plain files on local disk, under `--output` (default
`output/`, relative to the directory the command runs from). The folder is
created by the first run, is not versioned (it is in `.gitignore`), and is
rebuilt on every run. The bronze input is only read from `data/`, never copied.

```
output/
├── silver/            clean, deduplicated records (NDJSON); claims gain chain, unit_price, is_reverted, reverted_at
├── quarantine/        every rejected record with source_file, position, reason and raw
├── gold/              the three business outputs (JSON)
└── _run_report.json   row counts, quarantine by reason, quality check results
```

### Tests

```bash
pip install -e ".[dev]"   # or: pip install pytest
pytest
```

| File | What it covers |
|---|---|
| `test_readers.py` | Schema validation, reject reasons, JSON array and NDJSON parsing |
| `test_silver.py` | Scope, deduplication, revert matching, enrichment, quarantine |
| `test_gold.py` | Goals 2–4 against hand-computed values |
| `test_pipeline.py` | CLI end to end, `--stage gold` alone, SQL reconciliation, quality gate blocking gold |

## Source data model

`chain` and `ndc` are attributes, not tables: a chain groups pharmacies, and a
drug is identified by the `ndc` on each claim.

```mermaid
erDiagram
    PHARMACY |o--o{ CLAIM : "npi"
    CLAIM |o--o{ REVERT : "claim_id"

    PHARMACY {
        string npi PK
        string chain
    }
    CLAIM {
        string id PK
        string npi FK
        string ndc
        number quantity "> 0, may be fractional"
        number price "> 0, total for the claim"
        string timestamp "ISO-8601"
    }
    REVERT {
        string id PK
        string claim_id FK
        string timestamp "ISO-8601"
    }
```

| Relationship | Expected | When the data breaks it | Official sample |
|---|---|---|---|
| chain → pharmacy | 1 : 1..N | — | 3 chains, 5–6 pharmacies each |
| pharmacy → claim | 1 : 0..N | — | 710–3,250 claims per pharmacy |
| claim → pharmacy | N : 1 | `npi` not registered → `unknown_npi` | 4,085 claims from 3 unknown NPIs |
| claim → revert | 1 : 0..1 (effective) | several reverts → counted once | 3 claims with 2 reverts |
| revert → claim | N : 1 | claim not in silver → `claim_not_found` | 45 reverts |

`|o` marks the side that may be missing: such rows go to the retryable
quarantine, not to the bin.

## Business rules

1. **Validation.** A record is rejected if it is not an object, a required field
   is missing or empty, `price` or `quantity` is not a finite number `> 0`, or
   `timestamp` is not ISO-8601. Numeric strings are coerced. `quantity` may be
   fractional (goal 4 expects values like `8.5`). Timestamps with an offset
   (`Z`, `+02:00`) are converted to UTC; those without one are taken as UTC, so
   mixed formats compare correctly. Silver stores them as UTC without a suffix.
2. **Scope.** Only claims whose `npi` is in the pharmacy dataset reach silver.
   It is checked after deduplication (rule 3), on the latest version of each
   claim: if that version points to an unknown pharmacy, the claim leaves silver
   instead of falling back to an older version.
3. **Duplicates: last write wins.** Claims and reverts are deduplicated by `id`,
   keeping the latest `timestamp`; ties go to the last one read (files sorted by
   path, then position), so the result does not depend on arrival order. The
   sample has reverts sharing an `id` with different timestamps; the most recent
   is taken as the current state of the event. Keeping the earliest instead
   changes no gold metric here (one comparison in `silver._last_write_wins`).
   Pharmacies have no timestamp, so the first occurrence of an `npi` is kept.
4. **Reverts.** A claim reverted more than once counts once, and `reverted_at` is
   its earliest revert. `fills` counts every claim and `reverted` the reverted
   ones. `avg_price` and `total_price` exclude reverted claims, since no money
   changed hands; if a whole group was reverted, `avg_price` is `null` and
   `total_price` is `0`.
5. **Average unit price** is the mean of `price / quantity` per claim, rounded to 2
   decimals.
6. **Goal 3** ranks chains by average unit price over non-reverted claims,
   cheapest first, ties by chain name.
7. **Goal 4** returns up to 5 quantities per drug, most frequent first, ties by
   smaller quantity. Reverted claims count, because they were still prescribed.

### Quarantine reasons

| Reason | Retryable | Meaning |
|---|---|---|
| `invalid_json` | no | Line or file is not valid JSON |
| `not_an_object` | no | Record is not a JSON object |
| `invalid_fields:<f1,f2>` | no | Field missing, empty, wrong type, non-positive or bad timestamp |
| `duplicate_id_superseded` | no | A later event with the same `id` was kept |
| `duplicate_npi` | no | Pharmacy listed more than once |
| `unknown_npi` | **yes** | Claim from a pharmacy not in the dataset (yet) |
| `claim_not_found` | **yes** | Revert whose claim is not in silver (yet) |

Retryable rows are valid events waiting for data they depend on. Silver is
rebuilt from bronze on every run, so they enter it on the first run after the
missing pharmacy or claim arrives.

## Verification

1. **Nothing is dropped silently.** Every input record ends up in silver or in
   quarantine with a reason.
2. **Quality gate.** Like dbt tests, each check counts failing rows, and any
   failure blocks the gold publish:
   * `metrics_by_npi_ndc` grain is unique and `reverted ≤ fills`;
   * gold `fills`, `reverted` and `total_price` reconcile with silver;
   * chain rankings have 1–2 entries sorted by price;
   * quantity lists have 1–5 unique values;
   * every drug in silver appears in goals 3 and 4.
3. **Tests** check the business rules against hand-computed values.
4. **Independent SQL reconciliation.** `scripts/reconcile.py` recomputes goals 2–4
   from the raw files with SQLite (stdlib) and compares them row by row with the
   gold JSONs. It imports nothing from the pipeline, so a logic error would have
   to be made twice, the same way, in two paradigms.

```bash
# python3 on Linux/macOS, python on Windows
python3 scripts/reconcile.py --pharmacies data/pharmacies --claims data/claims --reverts data/reverts --gold output/gold
```

**Results on the official sample** (17 pharmacies, 27,076 claims, 308 reverts):
22,988 claims in silver; 4,088 claims (4,085 `unknown_npi`, 3 `invalid_fields`)
and 48 reverts in quarantine; 170 / 10 / 10 gold rows; all quality checks pass,
and the SQL reconciliation matches with 0 mismatches.

### Data observations

* **Each pharmacy charges one fixed unit price per drug.** All 170 pharmacy ×
  drug pairs have a single unit price, and there are only 8 distinct values, in
  two clusters (0.3–2.9 and 676.1–884.6). `price` always equals
  `unit_price × quantity`, so this is not a unit-versus-total mix-up, and no
  value needed correction.
* **This explains the large gaps in goal 3.** For drug `00002323401`, `saint`
  averages 1.79 and `health` 293.58, because one `health` pharmacy charges 884.6
  while the others charge 2.1–2.9. A chain average answers the question as asked;
  goal 2's pharmacy-level view is what spots the outliers.

## Architecture

Two independent stages that communicate only through files on disk.

```mermaid
flowchart LR
    subgraph BRONZE["Bronze · data/ (read-only)"]
        direction TB
        P["pharmacies/*.csv"]
        C["claims/*.json"]
        R["reverts/*.json"]
    end

    subgraph SILVER_STAGE["Silver stage · --stage silver"]
        direction TB
        PARSE["Parse + validate<br/>pharmacies: main process<br/>claims, reverts: process pool, one task per file"]
        BUILD["Dedup (last write wins) → scope<br/>→ revert matching → enrichment"]
        PARSE --> BUILD
    end

    subgraph GOLD_STAGE["Gold stage · --stage gold"]
        direction TB
        AGG["Goals 2, 3 and 4"]
        GATE{"Quality gate<br/>8 checks"}
        AGG --> GATE
    end

    subgraph OUT["Local disk · output/ (generated, git-ignored)"]
        direction TB
        S[("silver/*.ndjson")]
        Q[("quarantine/*.ndjson")]
        G[("gold/*.json")]
        REP[("_run_report.json")]
    end

    P & C & R --> PARSE
    BUILD -- "valid records" --> S
    BUILD -- "rejects + reason" --> Q
    S -- "read back from disk" --> AGG
    GATE -- "pass" --> G
    GATE -- "fail: gold not published, exit 1" --> REP
    GATE -- "pass" --> REP
```

Every write to `output/` goes to a staging folder first and is then swapped in
(see *Write-audit-publish* below). `scripts/reconcile.py` sits outside this
flow: it reads `data/` and `output/gold/` and recomputes gold in SQLite.

```
src/claims_pipeline/
├── readers.py    # bronze: discovery, parsing, validation
├── silver.py     # scope, dedup, revert matching, enrichment, quarantine
├── metrics.py    # goals 2–4 (pure functions)
├── quality.py    # quality gate
├── storage.py    # JSON/NDJSON writing, atomic folder publish
├── pipeline.py   # orchestration and run report
└── __main__.py   # CLI
```

**Design decisions**

* **Bronze is never modified.** Quarantine entries keep `source_file` and
  `position`, so every reject is traceable.
* **Parallel parsing.** Claims and reverts are parsed in a
  `ProcessPoolExecutor`, one task per file: JSON parsing is CPU-bound, so
  processes avoid the GIL.
* **Gold reads silver from storage.** The stages are independent jobs, as in
  production, and `--stage gold` rebuilds gold without touching bronze.
* **Write-audit-publish.** Gold passes the quality gate before it is written.
  Each layer is written to a staging folder and swapped in whole, so readers
  never see a partial layer and a failed run leaves the previous gold intact.
  Re-runs on the same input give identical output.
  * *Known limitation:* the swap is not strictly atomic. It deletes the old
    folder and then renames the staging one, so for a moment the layer does not
    exist, and a crash in between leaves it missing until the next run. A reader
    may find no layer, never a half-written one. Making it atomic needs a
    pointer to versioned folders (e.g. `gold/v<run_id>/` plus a `CURRENT` file
    replaced with `os.replace`), or a table format such as Iceberg or Delta.

## Streaming and scaling

Claims and reverts are an event stream. The pipeline already handles its
content: redelivered events, out-of-order arrival and reverts before their
claim are covered by deduplication, the order-independent tie-break and the
retryable quarantine.

It runs as a **batch with full recompute**, which takes under a second on the
sample. When bronze outgrows that, the incremental version would:

1. **Checkpoint** processed bronze files (path, size, mtime) and read only new
   ones.
2. **Merge into a persistent silver** keyed by `id` (Iceberg or Delta `MERGE`,
   or SQLite locally), with the same last-write-wins key
   `(timestamp, source path, position)`. It is a total order, so the result is
   independent of arrival order.
3. **Derive the retryable quarantine as views** over stored events, so rows join
   silver as soon as the missing piece arrives.
4. **Bound memory** by parsing in batches and streaming silver into the gold
   aggregations.

One transaction would cover data, quarantine and checkpoint, rolled back if the
quality gate fails. Further steps: store silver as Parquet partitioned by date,
and compute goals 3 and 4 with Spark reading silver.
