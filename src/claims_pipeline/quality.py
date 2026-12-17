"""Data quality gate, run before anything is published.

Each check counts failing rows, like a dbt test. Gold is reconciled against
silver, so an aggregation bug cannot slip through silently.
"""
from __future__ import annotations

from collections import Counter

from .silver import SilverClaim


class DataQualityError(RuntimeError):
    pass


def _duplicates(values) -> int:
    return sum(n - 1 for n in Counter(values).values() if n > 1)


def run_checks(claims: list[SilverClaim], gold: dict[str, list[dict]]) -> dict[str, int]:
    """Return ``{check_name: failing_rows}``; every value must be 0."""
    metrics = gold["metrics_by_npi_ndc"]
    chains = gold["top_chains_by_ndc"]
    quantities = gold["most_prescribed_quantity_by_ndc"]
    active = [c for c in claims if not c.is_reverted]

    def unsorted(prices: list) -> bool:
        return any(a > b for a, b in zip(prices, prices[1:]))

    return {
        "metrics_grain_unique": _duplicates((m["npi"], m["ndc"]) for m in metrics),
        "metrics_reverted_le_fills": sum(m["reverted"] > m["fills"] for m in metrics),
        "fills_reconcile_with_silver": abs(sum(m["fills"] for m in metrics) - len(claims)),
        "reverted_reconcile_with_silver":
            abs(sum(m["reverted"] for m in metrics) - (len(claims) - len(active))),
        # rows are rounded to 2 decimals: allow half a cent of drift per row
        "total_price_reconcile_with_silver": int(
            abs(sum(m["total_price"] for m in metrics) - sum(c.price for c in active))
            > 0.005 * len(metrics) + 1e-6),
        "chains_1_to_2_sorted_by_price": sum(
            not 1 <= len(r["chain"]) <= 2 or unsorted([c["avg_price"] for c in r["chain"]])
            for r in chains),
        "quantities_1_to_5_unique": sum(
            not 1 <= len(q := r["most_prescribed_quantity"]) <= 5 or _duplicates(q) > 0
            for r in quantities),
        "ndc_coverage": len({r["ndc"] for r in chains} ^ {c.ndc for c in active})
                        + len({r["ndc"] for r in quantities} ^ {c.ndc for c in claims}),
    }


def assert_passed(results: dict[str, int]) -> None:
    failed = {name: n for name, n in results.items() if n}
    if failed:
        raise DataQualityError(f"Data quality checks failed: {failed}")
