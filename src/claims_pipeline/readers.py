"""Bronze: find, parse and validate input files (Goal 1).

``parse_file`` is a pure function of one path, so files can be parsed in
parallel. Each raw object becomes a typed record or a reject with its reason.
Formats: JSON array, NDJSON (one object per line) and CSV.
"""
from __future__ import annotations

import csv
import json
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

EXTENSIONS = {".json", ".jsonl", ".ndjson", ".csv"}


@dataclass(frozen=True, slots=True)
class Pharmacy:
    npi: str
    chain: str


@dataclass(frozen=True, slots=True)
class Claim:
    id: str
    npi: str
    ndc: str
    price: float
    quantity: float
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class Revert:
    id: str
    claim_id: str
    timestamp: datetime


@dataclass(frozen=True, slots=True)
class Reject:
    """A record that did not reach silver, kept in the quarantine for audit."""
    source_file: str
    position: int          # index in the JSON array, NDJSON line or CSV row
    reason: str
    raw: Any               # the original content, whatever its shape


@dataclass(slots=True)
class ParseResult:
    path: str
    records: list[tuple[int, Any]] = field(default_factory=list)  # (position, record)
    rejects: list[Reject] = field(default_factory=list)


class InvalidJson(str):
    """An NDJSON line that is not valid JSON (keeps the raw text)."""


def discover_files(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for path in map(Path, paths):
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            files += [p for p in sorted(path.rglob("*"))
                      if p.is_file() and p.suffix.lower() in EXTENSIONS]
        else:
            raise FileNotFoundError(f"Input not found: {path}")
    return files


def iter_raw_objects(path: Path) -> Iterator[tuple[int, Any]]:
    if path.suffix.lower() == ".csv":
        with path.open(newline="", encoding="utf-8") as fh:
            yield from enumerate(csv.DictReader(fh))
        return
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("["):
        try:
            yield from enumerate(json.loads(text))
        except json.JSONDecodeError:
            yield 0, InvalidJson(text[:500])
        return
    for pos, line in enumerate(text.splitlines()):  # NDJSON
        if line.strip():
            try:
                yield pos, json.loads(line)
            except json.JSONDecodeError:
                yield pos, InvalidJson(line)


# Field validators: return the normalized value, or None when invalid.
def _text(value: Any) -> str | None:
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)  # ids that lost their quotes
    return value.strip() if isinstance(value, str) and value.strip() else None


def _positive(value: Any) -> float | None:
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            return None
    if isinstance(value, (int, float)) and not isinstance(value, bool) \
            and math.isfinite(value) and value > 0:
        return float(value)
    return None


def _timestamp(value: Any) -> datetime | None:
    """Naive UTC: offsets are converted to UTC, values without one are taken as
    UTC. Mixed formats then compare safely, and naive input is kept as is."""
    try:
        ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return ts.astimezone(timezone.utc).replace(tzinfo=None) if ts.tzinfo else ts


def _build(cls, obj: Any, fields: dict[str, Callable[[Any], Any]]):
    """Return a record of ``cls`` or the rejection reason (a string)."""
    if isinstance(obj, InvalidJson):
        return "invalid_json"
    if not isinstance(obj, dict):
        return "not_an_object"
    values = {name: check(obj.get(name)) for name, check in fields.items()}
    invalid = [name for name, value in values.items() if value is None]
    return "invalid_fields:" + ",".join(invalid) if invalid else cls(**values)


def to_pharmacy(obj: Any) -> Pharmacy | str:
    if isinstance(obj, dict) and "npi" not in obj and "id" in obj:  # spec calls it ``id``
        obj = {**obj, "npi": obj["id"]}
    return _build(Pharmacy, obj, {"npi": _text, "chain": _text})


def to_claim(obj: Any) -> Claim | str:
    return _build(Claim, obj, {"id": _text, "npi": _text, "ndc": _text, "price": _positive,
                               "quantity": _positive, "timestamp": _timestamp})


def to_revert(obj: Any) -> Revert | str:
    return _build(Revert, obj, {"id": _text, "claim_id": _text, "timestamp": _timestamp})


def parse_file(path: str, converter: Callable[[Any], Any]) -> ParseResult:
    result = ParseResult(path)
    for pos, obj in iter_raw_objects(Path(path)):
        record = converter(obj)
        if isinstance(record, str):
            result.rejects.append(Reject(path, pos, record, obj))
        else:
            result.records.append((pos, record))
    return result
