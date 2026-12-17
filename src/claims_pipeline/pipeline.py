"""Orchestration: bronze -> silver -> gold, as two independent stages.

  bronze      input directories, read-only
  silver      <output>/silver/*.ndjson      clean, deduplicated, enriched
  quarantine  <output>/quarantine/*.ndjson  every rejected record + reason
  gold        <output>/gold/*.json          Goals 2-4
  report      <output>/_run_report.json     counts and data quality results

The gold stage reads silver back from storage, as a separate job would: it
never relies on what the silver stage kept in memory, so it can run on its own
(``--stage gold``) against any published silver. Each layer is written to a
staging folder and swapped in whole. Gold is published only if the quality
gate passes; quarantine is always written, since it is the evidence.
"""
from __future__ import annotations

import os
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Iterable

from . import quality, storage
from .metrics import build_gold
from .readers import discover_files, parse_file, to_claim, to_pharmacy, to_revert
from .silver import build_silver, load_silver

SILVER_TABLES = ("pharmacies", "claims", "reverts")


def run_silver(pharmacy_dirs: Iterable[str | Path], claim_dirs: Iterable[str | Path],
               revert_dirs: Iterable[str | Path], output: Path,
               workers: int | None = None) -> dict:
    """Bronze -> silver + quarantine. Returns the stage report."""
    # Pharmacies: one small file, parsed in the main process. Claims and reverts:
    # many files, parsed in parallel (JSON parsing is CPU-bound, so processes).
    pharmacies = [parse_file(str(p), to_pharmacy) for p in discover_files(pharmacy_dirs)]
    claim_files = [str(p) for p in discover_files(claim_dirs)]
    revert_files = [str(p) for p in discover_files(revert_dirs)]
    with ProcessPoolExecutor(max_workers=workers or os.cpu_count()) as pool:
        claims = list(pool.map(partial(parse_file, converter=to_claim), claim_files))
        reverts = list(pool.map(partial(parse_file, converter=to_revert), revert_files))

    silver = build_silver(pharmacies, claims, reverts)
    storage.publish_layer(output, "quarantine", {
        f"{entity}.ndjson": map(asdict, rows) for entity, rows in silver.quarantine.items()})
    storage.publish_layer(output, "silver", {
        f"{table}.ndjson": map(asdict, getattr(silver, table)) for table in SILVER_TABLES})
    return {
        "input_files": {"pharmacies": len(pharmacies), "claims": len(claim_files),
                        "reverts": len(revert_files)},
        "rows": {table: len(getattr(silver, table)) for table in SILVER_TABLES},
        "quarantine": silver.quarantine_summary(),
    }


def run_gold(output: Path, report: dict) -> None:
    """Silver (read from storage) -> gold, behind the quality gate."""
    silver_dir = output / "silver"
    missing = [t for t in SILVER_TABLES if not (silver_dir / f"{t}.ndjson").exists()]
    if missing:
        raise FileNotFoundError(f"Silver not found in {silver_dir} (missing {missing}). "
                                "Run the silver stage first.")
    silver = load_silver({t: storage.read_ndjson(silver_dir / f"{t}.ndjson")
                          for t in SILVER_TABLES})

    gold = build_gold(silver.claims)
    report["rows"] = {name: len(rows) for name, rows in gold.items()}
    report["checks"] = quality.run_checks(silver.claims, gold)
    quality.assert_passed(report["checks"])
    storage.publish_layer(output, "gold", {f"{name}.json": rows for name, rows in gold.items()})


def run(stage: str, output: str | Path, pharmacy_dirs: Iterable[str | Path] = (),
        claim_dirs: Iterable[str | Path] = (), revert_dirs: Iterable[str | Path] = (),
        workers: int | None = None) -> dict:
    """Run ``silver``, ``gold`` or ``all``; always writes ``_run_report.json``."""
    start = time.perf_counter()
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    report: dict = {"stage": stage, "status": "running"}
    try:
        if stage in ("silver", "all"):
            report["silver"] = run_silver(pharmacy_dirs, claim_dirs, revert_dirs, output, workers)
        if stage in ("gold", "all"):
            run_gold(output, report.setdefault("gold", {}))
        report["status"] = "success"
    except quality.DataQualityError:
        report["status"] = "failed_data_quality"
        raise
    except Exception as exc:
        report["status"] = f"failed: {type(exc).__name__}: {exc}"
        raise
    finally:
        report["duration_seconds"] = round(time.perf_counter() - start, 3)
        storage.write_json(output / "_run_report.json", report)
    return report
