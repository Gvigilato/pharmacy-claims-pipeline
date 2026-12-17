import json

import pytest

from claims_pipeline.readers import Pharmacy, parse_file, to_claim, to_pharmacy

from .conftest import claim


def test_valid_claim_is_typed_and_coerced():
    c = to_claim(claim("c1", price="10.5", quantity=3))
    assert (c.price, c.quantity) == (10.5, 3.0)


@pytest.mark.parametrize("patch, reason", [
    ({"price": "abc"}, "invalid_fields:price"),
    ({"price": -1}, "invalid_fields:price"),
    ({"quantity": 0}, "invalid_fields:quantity"),
    ({"npi": None}, "invalid_fields:npi"),
    ({"timestamp": "yesterday"}, "invalid_fields:timestamp"),
    ({"ndc": "", "price": None}, "invalid_fields:ndc,price"),
])
def test_invalid_claim_reasons(patch, reason):
    assert to_claim({**claim("c1"), **patch}) == reason


def test_pharmacy_key_can_be_npi_or_id():
    assert to_pharmacy({"id": "1", "chain": "x"}) == to_pharmacy({"npi": "1", "chain": "x"}) \
        == Pharmacy("1", "x")


def test_json_array_and_ndjson_keep_positions_and_reject_bad_lines(tmp_path):
    (tmp_path / "a.json").write_text(json.dumps([claim("c1"), "garbage"]))
    (tmp_path / "b.ndjson").write_text(json.dumps(claim("c2")) + "\n{broken\n")
    a = parse_file(str(tmp_path / "a.json"), to_claim)
    b = parse_file(str(tmp_path / "b.ndjson"), to_claim)
    assert [pos for pos, _ in a.records] == [0] and a.rejects[0].reason == "not_an_object"
    assert len(b.records) == 1 and (b.rejects[0].position, b.rejects[0].reason) == \
        (1, "invalid_json")
