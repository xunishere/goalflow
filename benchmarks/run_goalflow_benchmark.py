#!/usr/bin/env python3
"""Run the GoalFlow structural-efficiency benchmark entirely offline."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from goalflow_efficiency import EfficiencyError, read_json, run_benchmark  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--cases",
        type=Path,
        default=ROOT / "tests" / "fixtures" / "efficiency" / "cases.json",
        help="bounded offline case document",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=ROOT / "benchmarks" / "baseline-handoff.json",
        help="controlled handoff baseline",
    )
    parser.add_argument("--output", type=Path, required=True, help="machine-readable benchmark output")
    return parser


def atomic_write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(encoded)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        result = run_benchmark(read_json(args.cases), read_json(args.baseline))
        atomic_write_json(args.output, result)
    except (EfficiencyError, OSError) as exc:
        print(f"goalflow efficiency benchmark failed: {exc}", file=sys.stderr)
        return 2
    summary = result["summary"]
    print(
        f"{result['status']}: {summary['passed']}/{summary['case_count']} cases; "
        f"tiers={summary['tier_counts']}; structural_digest={result['structural_digest']}"
    )
    return 0 if result["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
