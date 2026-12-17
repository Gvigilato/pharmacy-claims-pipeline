from claims_pipeline.metrics import (
    metrics_by_npi_ndc, most_prescribed_quantities, top_chains_by_ndc,
)

from .conftest import silver_claim


def test_reverted_claims_count_in_fills_but_not_in_prices():
    claims = [silver_claim("a", price=10, quantity=2),                 # unit 5
              silver_claim("b", price=30, quantity=2),                 # unit 15
              silver_claim("c", price=8, quantity=1, reverted=True)]
    assert metrics_by_npi_ndc(claims) == [{"npi": "1", "ndc": "A", "fills": 3, "reverted": 1,
                                           "avg_price": 10.0, "total_price": 40.0}]


def test_avg_price_is_mean_of_unit_prices_and_null_when_all_reverted():
    [row] = metrics_by_npi_ndc([silver_claim("a", price=10, quantity=1),   # unit 10
                                silver_claim("b", price=20, quantity=10)])  # unit 2
    assert row["avg_price"] == 6.0                                    # not 30 / 11
    [row] = metrics_by_npi_ndc([silver_claim("a", reverted=True)])
    assert (row["avg_price"], row["total_price"]) == (None, 0)


def test_top_two_cheapest_chains_ignore_reverted_claims():
    claims = [silver_claim("a", chain="x", price=10, quantity=1),
              silver_claim("b", chain="y", price=4, quantity=1),
              silver_claim("c", chain="z", price=6, quantity=1),
              silver_claim("d", chain="z", price=8, quantity=1),      # z avg = 7
              silver_claim("e", chain="w", price=1, quantity=1, reverted=True)]
    assert top_chains_by_ndc(claims) == [{"ndc": "A", "chain": [
        {"name": "y", "avg_price": 4.0}, {"name": "z", "avg_price": 7.0}]}]


def test_top_five_quantities_by_frequency_including_reverted():
    quantities = [30, 30, 30, 8.5, 8.5, 2, 90, 60, 15]
    claims = [silver_claim(str(i), quantity=q, reverted=i == 0) for i, q in enumerate(quantities)]
    assert most_prescribed_quantities(claims) == [
        {"ndc": "A", "most_prescribed_quantity": [30.0, 8.5, 2.0, 15.0, 60.0]}]
