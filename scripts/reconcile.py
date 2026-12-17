"""Independent reconciliation of the gold outputs.

Recomputes goals 2, 3 and 4 straight from the raw (bronze) files with a second,
independent implementation - SQL on an in-memory SQLite database (stdlib
``sqlite3`` + its JSON functions) - and compares the result, row by row, with
the JSON files produced by the pipeline.

Nothing from ``claims_pipeline`` is imported: validation, scope filter,
deduplication (last write wins), revert matching and the aggregations are all
re-expressed in SQL. If two implementations written in different paradigms
agree, a logic error would have to be made twice, the same way, to go unnoticed.

Usage:
    python scripts/reconcile.py --pharmacies data/pharmacies --claims data/claims \
        --reverts data/reverts --gold output/gold [--report output/_reconciliation.json]

Exit code 0 when every row matches, 1 otherwise.
"""
from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from pathlib import Path

# Both sides round to 2 decimals; Python (round-half-even on the float) and SQLite
# (round-half-away) can disagree by 0.01 exactly at a half-cent boundary.
# On the official sample data the match is exact.
FLOAT_TOLERANCE = 0.01
EXTENSIONS = {".json", ".jsonl", ".ndjson", ".csv"}


# --------------------------------------------------------------------------- #
# Loading: raw text only, every rule lives in SQL
# --------------------------------------------------------------------------- #
def files_in(paths: list[str]) -> list[Path]:
    out: list[Path] = []
    for p in map(Path, paths):
        out += [p] if p.is_file() else sorted(
            f for f in p.rglob("*") if f.is_file() and f.suffix.lower() in EXTENSIONS)
    return out


def load_raw(db: sqlite3.Connection, table: str, paths: list[str]) -> None:
    """Store one row per raw record: (path, position, doc as JSON text)."""
    db.execute(f"CREATE TABLE {table} (path TEXT, pos INTEGER, doc TEXT)")
    for path in files_in(paths):
        text = path.read_text(encoding="utf-8").strip()
        if path.suffix.lower() == ".csv":
            rows = [(str(path), i, json.dumps(r))
                    for i, r in enumerate(csv.DictReader(text.splitlines()))]
            db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)", rows)
        elif text.startswith("["):
            # JSON array: let SQLite explode it (invalid files yield nothing)
            db.execute(f"INSERT INTO {table} SELECT ?, key, value FROM json_each(?) "
                       f"WHERE json_valid(?)", (str(path), text, text))
        else:  # NDJSON
            db.executemany(f"INSERT INTO {table} VALUES (?, ?, ?)",
                           [(str(path), i, line) for i, line in enumerate(text.splitlines())
                            if line.strip()])


def text_field(name: str) -> str:
    return (f"json_type(doc, '$.{name}') IN ('text', 'integer') "
            f"AND trim(json_extract(doc, '$.{name}')) <> ''")


def positive_number(name: str) -> str:
    return (f"json_type(doc, '$.{name}') IN ('integer', 'real') "
            f"AND json_extract(doc, '$.{name}') > 0")


def valid_timestamp(name: str = "timestamp") -> str:
    return (f"json_type(doc, '$.{name}') = 'text' "
            f"AND julianday(json_extract(doc, '$.{name}')) IS NOT NULL")


SQL = f"""
-- pharmacies: key may be called npi or id; first occurrence wins
CREATE TABLE pharmacies AS
SELECT npi, chain FROM (
    SELECT trim(coalesce(json_extract(doc, '$.npi'), json_extract(doc, '$.id'))) AS npi,
           trim(json_extract(doc, '$.chain')) AS chain,
           ROW_NUMBER() OVER (PARTITION BY trim(coalesce(json_extract(doc, '$.npi'),
                                                         json_extract(doc, '$.id')))
                              ORDER BY path, pos) AS rn
    FROM pharmacies_raw
    WHERE json_valid(doc)
)
WHERE rn = 1 AND npi <> '' AND chain <> '';

-- claims: schema validation -> scope -> last write wins by id
CREATE TABLE claims AS
SELECT id, npi, ndc, price, quantity FROM (
    SELECT trim(json_extract(doc, '$.id'))  AS id,
           trim(json_extract(doc, '$.npi')) AS npi,
           trim(json_extract(doc, '$.ndc')) AS ndc,
           json_extract(doc, '$.price')     AS price,
           json_extract(doc, '$.quantity')  AS quantity,
           ROW_NUMBER() OVER (PARTITION BY trim(json_extract(doc, '$.id'))
                              ORDER BY julianday(json_extract(doc, '$.timestamp')) DESC,
                                       path DESC, pos DESC) AS rn
    FROM claims_raw
    WHERE json_valid(doc) AND json_type(doc) = 'object'
      AND {text_field('id')} AND {text_field('npi')} AND {text_field('ndc')}
      AND {positive_number('price')} AND {positive_number('quantity')}
      AND {valid_timestamp()}
      AND trim(json_extract(doc, '$.npi')) IN (SELECT npi FROM pharmacies)
)
WHERE rn = 1;

-- reverts: schema validation -> last write wins by id -> must hit a claim
CREATE TABLE reverted_claims AS
SELECT DISTINCT claim_id FROM (
    SELECT trim(json_extract(doc, '$.claim_id')) AS claim_id,
           ROW_NUMBER() OVER (PARTITION BY trim(json_extract(doc, '$.id'))
                              ORDER BY julianday(json_extract(doc, '$.timestamp')) DESC,
                                       path DESC, pos DESC) AS rn
    FROM reverts_raw
    WHERE json_valid(doc) AND json_type(doc) = 'object'
      AND {text_field('id')} AND {text_field('claim_id')} AND {valid_timestamp()}
)
WHERE rn = 1 AND claim_id IN (SELECT id FROM claims);

CREATE TABLE claims_enriched AS
SELECT c.*, p.chain, c.price * 1.0 / c.quantity AS unit_price,
       (r.claim_id IS NOT NULL) AS is_reverted
FROM claims c
JOIN pharmacies p ON p.npi = c.npi
LEFT JOIN reverted_claims r ON r.claim_id = c.id;
"""

GOAL_2 = """
SELECT npi, ndc,
       COUNT(*)              AS fills,
       SUM(is_reverted)      AS reverted,
       ROUND(AVG(CASE WHEN NOT is_reverted THEN unit_price END), 2) AS avg_price,
       ROUND(COALESCE(SUM(CASE WHEN NOT is_reverted THEN price END), 0), 2) AS total_price
FROM claims_enriched
GROUP BY npi, ndc
ORDER BY npi, ndc
"""

GOAL_3 = """
SELECT ndc, chain, ROUND(avg_price, 2) AS avg_price FROM (
    SELECT ndc, chain, AVG(unit_price) AS avg_price,
           ROW_NUMBER() OVER (PARTITION BY ndc ORDER BY AVG(unit_price), chain) AS rn
    FROM claims_enriched
    WHERE NOT is_reverted
    GROUP BY ndc, chain
)
WHERE rn <= 2
ORDER BY ndc, rn
"""

GOAL_4 = """
SELECT ndc, CAST(quantity AS REAL) AS quantity FROM (
    SELECT ndc, quantity,
           ROW_NUMBER() OVER (PARTITION BY ndc ORDER BY COUNT(*) DESC, quantity) AS rn
    FROM claims_enriched
    GROUP BY ndc, quantity
)
WHERE rn <= 5
ORDER BY ndc, rn
"""


# --------------------------------------------------------------------------- #
# Comparison
# --------------------------------------------------------------------------- #
def close(a, b) -> bool:
    if a is None or b is None:
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= FLOAT_TOLERANCE + 1e-9
    return a == b


def compare(name: str, expected: dict, actual: dict) -> dict:
    """``expected`` = SQL result, ``actual`` = pipeline gold; both keyed by grain."""
    missing = sorted(set(expected) - set(actual))
    extra = sorted(set(actual) - set(expected))
    diffs = []
    for key in sorted(set(expected) & set(actual)):
        e, a = expected[key], actual[key]
        same = (len(e) == len(a) and all(close(x, y) for x, y in zip(e, a))) \
            if isinstance(e, list) else close(e, a)
        if not same:
            diffs.append({"key": key, "sql": e, "pipeline": a})
    return {"output": name, "rows_sql": len(expected), "rows_pipeline": len(actual),
            "missing_in_pipeline": missing[:10], "extra_in_pipeline": extra[:10],
            "value_mismatches": len(diffs), "examples": diffs[:5],
            "passed": not (missing or extra or diffs)}


def reconcile(pharmacies, claims, reverts, gold_dir) -> list[dict]:
    db = sqlite3.connect(":memory:")
    load_raw(db, "pharmacies_raw", pharmacies)
    load_raw(db, "claims_raw", claims)
    load_raw(db, "reverts_raw", reverts)
    db.executescript(SQL)

    gold = Path(gold_dir)
    load = lambda f: json.loads((gold / f).read_text())

    # Goal 2: key (npi, ndc) -> tuple of metrics
    sql2 = {(r[0], r[1]): r[2:] for r in db.execute(GOAL_2)}
    gold2 = {(m["npi"], m["ndc"]): (m["fills"], m["reverted"], m["avg_price"], m["total_price"])
             for m in load("metrics_by_npi_ndc.json")}
    results = [compare("metrics_by_npi_ndc", {k: list(v) for k, v in sql2.items()},
                       {k: list(v) for k, v in gold2.items()})]

    # Goal 3: key ndc -> [chain, price, chain, price]
    sql3: dict = {}
    for ndc, chain, price in db.execute(GOAL_3):
        sql3.setdefault(ndc, []).extend([chain, price])
    gold3 = {r["ndc"]: [x for c in r["chain"] for x in (c["name"], c["avg_price"])]
             for r in load("top_chains_by_ndc.json")}
    results.append(compare("top_chains_by_ndc", sql3, gold3))

    # Goal 4: key ndc -> [q1, q2, ...]
    sql4: dict = {}
    for ndc, quantity in db.execute(GOAL_4):
        sql4.setdefault(ndc, []).append(quantity)
    gold4 = {r["ndc"]: r["most_prescribed_quantity"]
             for r in load("most_prescribed_quantity_by_ndc.json")}
    results.append(compare("most_prescribed_quantity_by_ndc", sql4, gold4))
    return results


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--pharmacies", nargs="+", required=True)
    ap.add_argument("--claims", nargs="+", required=True)
    ap.add_argument("--reverts", nargs="+", required=True)
    ap.add_argument("--gold", required=True, help="Folder with the pipeline gold JSONs")
    ap.add_argument("--report", help="Optional path to write the result as JSON")
    args = ap.parse_args(argv)

    results = reconcile(args.pharmacies, args.claims, args.reverts, args.gold)
    for r in results:
        status = "OK  " if r["passed"] else "FAIL"
        print(f"{status} {r['output']:<34} rows sql={r['rows_sql']:<5} "
              f"pipeline={r['rows_pipeline']:<5} mismatches={r['value_mismatches']} "
              f"missing={len(r['missing_in_pipeline'])} extra={len(r['extra_in_pipeline'])}")
        for ex in r["examples"]:
            print(f"     {ex}")
    if args.report:
        Path(args.report).write_text(json.dumps(results, indent=2, default=str) + "\n")
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
