"""Write files and publish a layer folder atomically (staging folder + rename)."""
from __future__ import annotations

import json
import shutil
from pathlib import Path


def write_json(path: Path, data) -> None:
    path.write_text(json.dumps(data, indent=4, default=str) + "\n", encoding="utf-8")


def write_ndjson(path: Path, rows) -> None:
    with path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, separators=(",", ":"), default=str) + "\n")


def read_ndjson(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def publish_layer(root: Path, layer: str, files: dict[str, object]) -> None:
    """Write ``{filename: data}`` to ``root/layer``; ``.ndjson`` names get one row per line.

    Readers never see a half-written layer, and re-runs replace it whole.
    """
    final, staging = root / layer, root / f".{layer}.tmp"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    for name, data in files.items():
        (write_ndjson if name.endswith(".ndjson") else write_json)(staging / name, data)
    shutil.rmtree(final, ignore_errors=True)
    staging.rename(final)
