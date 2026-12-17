import json
from datetime import datetime

from claims_pipeline.readers import (
    Claim, ParseResult, Pharmacy, discover_files, parse_file, to_claim, to_pharmacy, to_revert,
)
from claims_pipeline.silver import build_silver

from .conftest import claim


def _silver_from(bronze):
    parse = lambda sub, conv: [parse_file(str(p), conv) for p in discover_files([bronze / sub])]
    return build_silver(parse("pharmacies", to_pharmacy), parse("claims", to_claim),
                        parse("reverts", to_revert))


def test_scope_dedup_reverts_and_enrichment(bronze):
    silver = _silver_from(bronze)
    claims = {c.id: c for c in silver.claims}

    assert set(claims) == {"c1", "c2", "c3", "c4"}
    assert claims["c1"].price == 10                      # older duplicate lost
    assert claims["c3"].chain == "saint" and claims["c4"].unit_price == 3.0
    assert claims["c2"].is_reverted and claims["c2"].reverted_at == "2024-01-03T00:00:00"
    assert not claims["c1"].is_reverted
    assert sorted(r.id for r in silver.reverts) == ["r1", "r2"]


def test_every_rejected_record_has_a_reason(bronze):
    assert _silver_from(bronze).quarantine_summary() == {
        "pharmacies": {},
        "claims": {"unknown_npi": 1, "invalid_fields": 1, "invalid_json": 1,
                   "duplicate_id_superseded": 1},
        "reverts": {"claim_not_found": 1, "invalid_fields": 1},
    }


def _claims_silver(*claims):
    pharmacies = [ParseResult("p", records=[(0, Pharmacy("1", "health"))])]
    events = [ParseResult("c.json", records=list(enumerate(claims)))]
    return build_silver(pharmacies, events, [])


def test_last_write_wins_regardless_of_read_order():
    newer = Claim("c1", "1", "A", 20.0, 1.0, datetime(2024, 1, 5))
    older = Claim("c1", "1", "A", 10.0, 1.0, datetime(2024, 1, 1))
    silver = _claims_silver(newer, older)                # newer read first
    assert [c.price for c in silver.claims] == [20.0]
    [lost] = silver.quarantine["claims"]
    assert (lost.reason, lost.position, lost.raw["price"]) == \
        ("duplicate_id_superseded", 1, 10.0)


def test_dedup_runs_before_scope():
    """The latest version decides: if it points to an unknown pharmacy, the
    claim leaves silver; an older in-scope version must not win instead."""
    older = Claim("c1", "1", "A", 10.0, 1.0, datetime(2024, 1, 1))
    newer = Claim("c1", "999", "A", 20.0, 1.0, datetime(2024, 1, 5))
    silver = _claims_silver(older, newer)
    assert silver.claims == []
    reasons = {(r.reason, r.raw["npi"]) for r in silver.quarantine["claims"]}
    assert reasons == {("duplicate_id_superseded", "1"), ("unknown_npi", "999")}


def test_mixed_timezones_compare_in_utc(tmp_path):
    """Same id with and without an offset must not crash; UTC decides the winner."""
    (tmp_path / "p.csv").write_text("chain,npi\nhealth,1\n")
    (tmp_path / "c.json").write_text(json.dumps([
        claim("c1", price=10, timestamp="2024-01-01T12:00:00"),          # 12:00 UTC
        claim("c1", price=20, timestamp="2024-01-01T13:00:00+02:00"),    # 11:00 UTC
    ]))
    silver = build_silver([parse_file(str(tmp_path / "p.csv"), to_pharmacy)],
                          [parse_file(str(tmp_path / "c.json"), to_claim)], [])
    assert [(c.price, c.timestamp) for c in silver.claims] == [(10.0, "2024-01-01T12:00:00")]


def test_same_timestamp_keeps_last_read():
    ts = datetime(2024, 1, 1)
    silver = _claims_silver(Claim("c1", "1", "A", 10.0, 1.0, ts), Claim("c1", "1", "A", 30.0, 1.0, ts))
    assert [c.price for c in silver.claims] == [30.0]
