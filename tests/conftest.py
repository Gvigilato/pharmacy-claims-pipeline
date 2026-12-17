import json
from pathlib import Path

import pytest

from claims_pipeline.silver import SilverClaim

TS = "2024-01-01T00:00:00"


def claim(cid, npi="1", ndc="A", price=10.0, quantity=2, timestamp=TS):
    return {"id": cid, "npi": npi, "ndc": ndc, "price": price,
            "quantity": quantity, "timestamp": timestamp}


def silver_claim(cid, chain="health", ndc="A", price=10.0, quantity=2.0, reverted=False):
    return SilverClaim(cid, "1", chain, ndc, price, quantity, price / quantity, TS,
                       reverted, "2024-01-02T00:00:00" if reverted else None)


@pytest.fixture
def bronze(tmp_path: Path) -> Path:
    """Small landing zone with clean and dirty records.

    Pharmacies: npi 1 -> health, npi 2 -> saint.
    Valid claims in scope: c1, c2 (npi 1, ndc A), c3 (npi 2, ndc A), c4 (npi 2, ndc B).
    c2 is reverted twice (r1, r2); r3 points to a claim that does not exist.
    """
    for sub in ("pharmacies", "claims", "reverts"):
        (tmp_path / sub).mkdir()
    (tmp_path / "pharmacies/p.csv").write_text("chain,npi\nhealth,1\nsaint,2\n")
    (tmp_path / "claims/part-0.json").write_text(json.dumps([
        claim("c1", price=10, quantity=2),               # unit 5
        claim("c2", price=30, quantity=2),               # unit 15, reverted
        claim("c3", npi="2", price=12, quantity=2),      # unit 6
        claim("c9", npi="999"),                          # unknown pharmacy
        claim("bad", price="abc"),                       # invalid price
    ]))
    (tmp_path / "claims/part-1.ndjson").write_text("\n".join([   # stream-style file
        json.dumps(claim("c4", npi="2", ndc="B", price=9, quantity=3)),
        json.dumps(claim("c1", price=999, timestamp="2023-12-31T00:00:00")),  # older dup
        "{not json",
    ]))
    (tmp_path / "reverts/r.json").write_text(json.dumps([
        {"id": "r1", "claim_id": "c2", "timestamp": "2024-01-05T00:00:00"},
        {"id": "r2", "claim_id": "c2", "timestamp": "2024-01-03T00:00:00"},
        {"id": "r3", "claim_id": "nope", "timestamp": TS},
        {"id": "r4"},                                    # missing fields
    ]))
    return tmp_path
