"""Silver: scope filter, deduplication, revert matching and enrichment.

Everything that does not reach silver goes to the quarantine with a reason.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from typing import Iterable

from .readers import ParseResult, Pharmacy, Reject


@dataclass(frozen=True, slots=True)
class SilverClaim:
    id: str
    npi: str
    chain: str
    ndc: str
    price: float
    quantity: float
    unit_price: float
    timestamp: str
    is_reverted: bool
    reverted_at: str | None


@dataclass(frozen=True, slots=True)
class SilverRevert:
    id: str
    claim_id: str
    timestamp: str


@dataclass(slots=True)
class SilverData:
    pharmacies: list[Pharmacy]
    claims: list[SilverClaim]
    reverts: list[SilverRevert]
    quarantine: dict[str, list[Reject]] = field(default_factory=dict)

    def quarantine_summary(self) -> dict[str, dict[str, int]]:
        """Rejected records per entity and reason family (``invalid_fields:x`` -> ``invalid_fields``)."""
        return {entity: dict(Counter(r.reason.split(":")[0] for r in rows))
                for entity, rows in self.quarantine.items()}


def _flatten(results: Iterable[ParseResult], quarantine: list[Reject]) -> list[tuple]:
    """``[(source, position, record), ...]``; rejects go straight to quarantine."""
    rows = []
    for result in results:
        quarantine += result.rejects
        rows += [(result.path, pos, record) for pos, record in result.records]
    return rows


def _quarantine(source: str, pos: int, reason: str, record) -> Reject:
    raw = {k: v.isoformat() if hasattr(v, "isoformat") else v
           for k, v in asdict(record).items()}
    return Reject(source, pos, reason, raw)


def _last_write_wins(rows: list[tuple], quarantine: list[Reject]) -> dict:
    """Keep one event per ``id``: the one with the latest ``timestamp``.

    DECISION - last write wins. The official data has events that share an id
    but carry different timestamps; the most recent is treated as the current
    state of the event (a correction or a replay). Ties: the last one read wins
    (files sorted by path, then position), so the result is deterministic.
    Alternative: keep the earliest. On the sample data it changes no gold
    metric, only ``reverted_at`` in silver.
    """
    kept: dict[str, tuple] = {}
    for row in rows:                      # row = (source, position, record)
        current = kept.get(row[2].id)
        if current is not None:
            loser = current if row[2].timestamp >= current[2].timestamp else row
            quarantine.append(
                _quarantine(loser[0], loser[1], "duplicate_id_superseded", loser[2]))
            if loser is row:
                continue
        kept[row[2].id] = row
    return kept


def build_silver(pharmacy_results: Iterable[ParseResult],
                 claim_results: Iterable[ParseResult],
                 revert_results: Iterable[ParseResult]) -> SilverData:
    quarantine: dict[str, list[Reject]] = {"pharmacies": [], "claims": [], "reverts": []}

    # Pharmacies: one row per npi, first occurrence wins (no timestamp to compare).
    chain_of: dict[str, str] = {}
    for source, pos, ph in _flatten(pharmacy_results, quarantine["pharmacies"]):
        if ph.npi in chain_of:
            quarantine["pharmacies"].append(_quarantine(source, pos, "duplicate_npi", ph))
        else:
            chain_of[ph.npi] = ph.chain

    # Claims: one event per id first, then scope. The latest version is the
    # current state of the claim: if it points to an unknown pharmacy, the claim
    # leaves silver, and an older in-scope version must not take its place.
    claims = {}
    latest = _last_write_wins(_flatten(claim_results, quarantine["claims"]), quarantine["claims"])
    for cid, (source, pos, claim) in latest.items():
        if claim.npi in chain_of:
            claims[cid] = claim
        else:
            quarantine["claims"].append(_quarantine(source, pos, "unknown_npi", claim))

    # Reverts: one event per id, and it must point to a silver claim.
    reverted_at: dict[str, str] = {}
    reverts = _last_write_wins(_flatten(revert_results, quarantine["reverts"]),
                               quarantine["reverts"])
    for source, pos, rv in reverts.values():
        if rv.claim_id not in claims:
            quarantine["reverts"].append(_quarantine(source, pos, "claim_not_found", rv))
            continue
        ts = rv.timestamp.isoformat()  # several reverts on one claim: earliest wins
        if rv.claim_id not in reverted_at or ts < reverted_at[rv.claim_id]:
            reverted_at[rv.claim_id] = ts

    silver_claims = [
        SilverClaim(c.id, c.npi, chain_of[c.npi], c.ndc, c.price, c.quantity,
                    c.price / c.quantity, c.timestamp.isoformat(),
                    c.id in reverted_at, reverted_at.get(c.id))
        for c in claims.values()
    ]
    return SilverData(
        pharmacies=[Pharmacy(npi, chain) for npi, chain in chain_of.items()],
        claims=silver_claims,
        reverts=[SilverRevert(rv.id, rv.claim_id, rv.timestamp.isoformat())
                 for _, _, rv in reverts.values() if rv.claim_id in claims],
        quarantine=quarantine,
    )


def load_silver(rows: dict[str, list[dict]]) -> SilverData:
    """Rebuild typed silver records from rows read back from storage."""
    return SilverData(
        pharmacies=[Pharmacy(**r) for r in rows["pharmacies"]],
        claims=[SilverClaim(**r) for r in rows["claims"]],
        reverts=[SilverRevert(**r) for r in rows["reverts"]],
    )
