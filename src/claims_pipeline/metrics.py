"""Gold: business aggregations over silver claims (Goals 2, 3 and 4).

Rules: reverted claims count in ``fills`` and ``reverted`` but not in prices
or in the chain ranking; average unit price = mean of ``price / quantity``;
quantities consider every claim (a reverted claim was still prescribed).
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from typing import Iterable

from .silver import SilverClaim

TOP_CHAINS = 2
TOP_QUANTITIES = 5


@dataclass(slots=True)
class _Acc:
    count: int = 0
    unit_price_sum: float = 0.0
    total_price: float = 0.0

    def add(self, claim: SilverClaim) -> None:
        self.count += 1
        self.unit_price_sum += claim.unit_price
        self.total_price += claim.price

    @property
    def avg_unit_price(self) -> float | None:
        return self.unit_price_sum / self.count if self.count else None


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def metrics_by_npi_ndc(claims: Iterable[SilverClaim]) -> list[dict]:
    fills: Counter = Counter()
    reverted: Counter = Counter()
    prices: dict[tuple[str, str], _Acc] = defaultdict(_Acc)

    for claim in claims:
        key = (claim.npi, claim.ndc)
        fills[key] += 1
        if claim.is_reverted:
            reverted[key] += 1
        else:
            prices[key].add(claim)

    output = []
    for npi, ndc in sorted(fills):
        acc = prices.get((npi, ndc), _Acc())
        output.append({
            "npi": npi,
            "ndc": ndc,
            "fills": fills[(npi, ndc)],
            "reverted": reverted[(npi, ndc)],
            "avg_price": _round(acc.avg_unit_price),
            "total_price": round(acc.total_price, 2),
        })
    return output


def top_chains_by_ndc(claims: Iterable[SilverClaim], top_n: int = TOP_CHAINS) -> list[dict]:
    groups: dict[str, dict[str, _Acc]] = defaultdict(lambda: defaultdict(_Acc))
    for claim in claims:
        if not claim.is_reverted:
            groups[claim.ndc][claim.chain].add(claim)

    output = []
    for ndc in sorted(groups):
        ranked = sorted(
            ((chain, acc.avg_unit_price) for chain, acc in groups[ndc].items()),
            key=lambda item: (item[1], item[0]),  # cheapest first, name breaks ties
        )
        output.append({
            "ndc": ndc,
            "chain": [{"name": c, "avg_price": _round(p)} for c, p in ranked[:top_n]],
        })
    return output


def most_prescribed_quantities(
    claims: Iterable[SilverClaim], top_n: int = TOP_QUANTITIES
) -> list[dict]:
    counts: dict[str, Counter] = defaultdict(Counter)
    for claim in claims:
        counts[claim.ndc][claim.quantity] += 1

    output = []
    for ndc in sorted(counts):
        ranked = sorted(counts[ndc].items(), key=lambda item: (-item[1], item[0]))
        output.append({
            "ndc": ndc,
            "most_prescribed_quantity": [float(q) for q, _ in ranked[:top_n]],
        })
    return output


def build_gold(claims: list[SilverClaim]) -> dict[str, list[dict]]:
    return {
        "metrics_by_npi_ndc": metrics_by_npi_ndc(claims),
        "top_chains_by_ndc": top_chains_by_ndc(claims),
        "most_prescribed_quantity_by_ndc": most_prescribed_quantities(claims),
    }
