"""End to end: real files in, three gold JSONs out, checked two independent ways."""
import importlib.util
import json
from pathlib import Path

from claims_pipeline import quality
from claims_pipeline.__main__ import main

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("reconcile", ROOT / "scripts/reconcile.py")
reconcile = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(reconcile)


def _args(bronze, out):
    return ["--pharmacies", str(bronze / "pharmacies"), "--claims", str(bronze / "claims"),
            "--reverts", str(bronze / "reverts"), "--output", str(out), "--workers", "2"]


def _load(path):
    return json.loads(Path(path).read_text())


def test_full_run(bronze, tmp_path):
    out = tmp_path / "out"
    assert main(_args(bronze, out)) == 0

    metrics = {(m["npi"], m["ndc"]): m for m in _load(out / "gold/metrics_by_npi_ndc.json")}
    assert metrics[("1", "A")] == {"npi": "1", "ndc": "A", "fills": 2, "reverted": 1,
                                   "avg_price": 5.0, "total_price": 10.0}
    assert _load(out / "gold/top_chains_by_ndc.json")[0] == {"ndc": "A", "chain": [
        {"name": "health", "avg_price": 5.0}, {"name": "saint", "avg_price": 6.0}]}
    assert _load(out / "_run_report.json")["status"] == "success"


def test_independent_sql_reconciliation_agrees(bronze, tmp_path):
    out = tmp_path / "out"
    main(_args(bronze, out))
    recon = ["--pharmacies", str(bronze / "pharmacies"), "--claims", str(bronze / "claims"),
             "--reverts", str(bronze / "reverts"), "--gold", str(out / "gold")]
    assert reconcile.main(recon) == 0

    path = out / "gold/metrics_by_npi_ndc.json"                   # tamper -> must fail
    rows = _load(path)
    rows[0]["total_price"] += 1
    path.write_text(json.dumps(rows))
    assert reconcile.main(recon) == 1


def test_gold_runs_on_its_own_from_published_silver(bronze, tmp_path):
    out = tmp_path / "out"
    assert main(["--stage", "silver", *_args(bronze, out)]) == 0
    assert (out / "silver/claims.ndjson").exists() and not (out / "gold").exists()
    assert main(["--stage", "gold", "--output", str(out)]) == 0     # no bronze needed
    assert (out / "gold/top_chains_by_ndc.json").exists()


def test_failed_quality_gate_blocks_gold(bronze, tmp_path, monkeypatch):
    monkeypatch.setattr(quality, "run_checks", lambda claims, gold: {"forced_failure": 1})
    out = tmp_path / "out"
    assert main(_args(bronze, out)) == 1
    assert not (out / "gold").exists()
    assert (out / "silver").exists() and (out / "quarantine").exists()
    assert _load(out / "_run_report.json")["status"] == "failed_data_quality"
