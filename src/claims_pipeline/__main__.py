"""CLI: ``python -m claims_pipeline --help``."""
from __future__ import annotations

import argparse
import logging
import os
import sys

from .pipeline import run
from .quality import DataQualityError


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="claims_pipeline",
                                description="Pharmacy claims pipeline (bronze -> silver -> gold).")
    p.add_argument("--stage", choices=("all", "silver", "gold"), default="all",
                   help="silver: bronze -> silver; gold: silver (from --output) -> gold.")
    p.add_argument("--pharmacies", nargs="+", default=[], metavar="DIR")
    p.add_argument("--claims", nargs="+", default=[], metavar="DIR")
    p.add_argument("--reverts", nargs="+", default=[], metavar="DIR")
    p.add_argument("--output", default="output", metavar="DIR")
    p.add_argument("--workers", type=int, default=os.cpu_count())
    args = p.parse_args(argv)
    if args.stage != "gold" and not (args.pharmacies and args.claims and args.reverts):
        p.error(f"--stage {args.stage} needs --pharmacies, --claims and --reverts")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        report = run(args.stage, args.output, args.pharmacies, args.claims, args.reverts,
                     args.workers)
    except DataQualityError as exc:
        logging.error("%s - gold not published; see %s/_run_report.json", exc, args.output)
        return 1
    for layer in ("silver", "gold"):
        if layer in report:
            logging.info("%s: %s", layer, report[layer])
    logging.info("%s in %.2fs -> %s", report["status"], report["duration_seconds"], args.output)
    return 0


if __name__ == "__main__":
    sys.exit(main())
