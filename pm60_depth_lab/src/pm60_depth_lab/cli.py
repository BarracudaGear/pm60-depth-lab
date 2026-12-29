"""CLI for pm60_depth_lab. Standard library only. No network."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from decimal import Decimal, InvalidOperation
from pathlib import Path

from pm60_depth_lab import __version__
from pm60_depth_lab.engine import (
    COLUMNS,
    COVERAGE_COLUMNS,
    QUARANTINE_COLUMNS,
    load_decisions,
    load_observations,
    replay,
    write_csv,
)


def _parse_decimal_list(raw: str, flag: str) -> list[Decimal]:
    values: list[Decimal] = []
    for part in raw.split(","):
        piece = part.strip()
        if not piece:
            continue
        try:
            number = Decimal(piece)
        except InvalidOperation as exc:
            raise argparse.ArgumentTypeError(f"{flag} has invalid decimal {piece}") from exc
        if not number.is_finite() or number <= 0:
            raise argparse.ArgumentTypeError(f"{flag} values must be positive: {piece}")
        values.append(number)
    if not values:
        raise argparse.ArgumentTypeError(f"{flag} is empty")
    return values


def _parse_delays(raw: str) -> list[Decimal]:
    values: list[Decimal] = []
    for part in raw.split(","):
        piece = part.strip()
        if not piece:
            continue
        try:
            number = Decimal(piece)
        except InvalidOperation as exc:
            raise argparse.ArgumentTypeError(f"--delays has invalid decimal {piece}") from exc
        if not number.is_finite() or number < 0:
            raise argparse.ArgumentTypeError(f"--delays must be >= 0: {piece}")
        values.append(number)
    if not values:
        raise argparse.ArgumentTypeError("--delays is empty")
    return values


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _count_records(path: Path) -> int:
    count = 0
    with path.open(encoding="utf-8-sig") as handle:
        for line in handle:
            text = line.strip()
            if text and not text.startswith("#"):
                count += 1
    return count


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pm60_depth_lab",
        description=(
            "Offline displayed-depth replay. Receipt time is authoritative. "
            "Exchange-clock output is a look-ahead diagnostic, not a fill."
        ),
    )
    parser.add_argument("--snapshots", required=True, help="JSONL complete snapshots")
    parser.add_argument("--decisions", required=True, help="JSONL decisions")
    parser.add_argument("--out", required=True, help="Directory for CSV and provenance")
    parser.add_argument(
        "--freshness-seconds",
        default="5",
        help="Receipt-age staleness threshold. Use 'none' to disable. Default 5.",
    )
    parser.add_argument("--quantities", default="1,5,10,50")
    parser.add_argument("--delays", default="1,3,10")
    parser.add_argument("--version", action="version", version=f"pm60_depth_lab {__version__}")
    return parser


def _freshness(raw: str) -> Decimal | None:
    if raw.strip().lower() in {"none", "off"}:
        return None
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("--freshness-seconds is not a decimal") from exc
    if not number.is_finite() or number < 0:
        raise argparse.ArgumentTypeError("--freshness-seconds must be >= 0")
    return number


def _write_acceptance_extract(path: Path, rows: list[dict[str, str]]) -> None:
    selected = [
        row
        for row in rows
        if row["decision_id"] == "ACCEPT-BUY-YES" and row["mode"] == "receipt_replay"
    ]
    payload = {
        "decision_id": "ACCEPT-BUY-YES",
        "mode": "receipt_replay",
        "note": "Simulated displayed depth only. fill_guarantee is none.",
        "rows": [
            {
                "quantity_requested": row["quantity_requested"],
                "delay_seconds": row["delay_seconds"],
                "status": row["status"],
                "reason": row["reason"],
                "simulated_executable_qty": row["simulated_executable_qty"],
                "vwap": row["vwap"],
                "vwap_cost": row["vwap_cost"],
                "sweep_legs": row["sweep_legs"],
                "best_price": row["best_price"],
                "displayed_qty_side": row["displayed_qty_side"],
                "displayed_qty_within_limit": row["displayed_qty_within_limit"],
                "executable_known": row["executable_known"],
                "authoritative": row["authoritative"],
                "quote_age_receipt_seconds": row["quote_age_receipt_seconds"],
                "actual_exchange_utc": row["actual_exchange_utc"],
                "actual_received_utc": row["actual_received_utc"],
            }
            for row in selected
        ],
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(argv)
        quantities = _parse_decimal_list(args.quantities, "--quantities")
        delays = _parse_delays(args.delays)
        freshness = _freshness(args.freshness_seconds)
    except (argparse.ArgumentTypeError, argparse.ArgumentError) as exc:
        print(str(exc), file=sys.stderr)
        return 2

    snapshots = Path(args.snapshots)
    decisions = Path(args.decisions)
    for path in (snapshots, decisions):
        if path.suffix.lower() == ".parquet":
            print("parquet_not_supported_convert_to_jsonl", file=sys.stderr)
            return 3
    for path in (snapshots, decisions):
        if not path.is_file():
            print(f"input_not_found: {path}", file=sys.stderr)
            return 2

    observations = load_observations(str(snapshots))
    decision_rows = load_decisions(str(decisions))
    result = replay(observations, decision_rows, quantities, delays, freshness)

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    fills_receipt = out / "fills_receipt.csv"
    fills_exchange = out / "fills_exchange_diagnostic.csv"
    quarantine_path = out / "quarantine.csv"
    coverage_path = out / "coverage.csv"
    extract_path = out / "acceptance_replay.json"
    provenance_path = out / "PROVENANCE.json"

    write_csv(str(fills_receipt), COLUMNS, (row for row in result.rows if row["mode"] == "receipt_replay"))
    write_csv(
        str(fills_exchange),
        COLUMNS,
        (row for row in result.rows if row["mode"] == "exchange_clock_diagnostic"),
    )
    write_csv(str(quarantine_path), QUARANTINE_COLUMNS, result.quarantine)
    write_csv(str(coverage_path), COVERAGE_COLUMNS, result.coverage)
    _write_acceptance_extract(extract_path, result.rows)

    outputs = [fills_receipt, fills_exchange, quarantine_path, coverage_path, extract_path]
    provenance = {
        "tool": "pm60_depth_lab",
        "version": __version__,
        "round": "PM60-round-2-synthetic-only",
        "external_downloads": False,
        "vendor_research": False,
        "live_trading": False,
        "credentials": False,
        "real_samples": [],
        "clock": {
            "authoritative": "receipt_replay",
            "diagnostic_only": "exchange_clock_diagnostic",
            "freshness_seconds": None if freshness is None else format(freshness, "f"),
            "freshness_clock": "receipt_age_for_receipt_replay__exchange_age_for_diagnostic",
            "stale_when": "age > freshness_seconds",
        },
        "inputs": [
            {
                "path": str(path),
                "sha256": _sha256(path),
                "records": _count_records(path),
                "kind": "synthetic_fixture",
            }
            for path in (snapshots, decisions)
        ],
        "outputs": [
            {"path": path.name, "sha256": _sha256(path)}
            for path in outputs
        ],
        "note": (
            "No real market sample qualified. Parser accepts JSONL snapshots only. "
            "Delta rows are rejected and break the book until a newer complete snapshot. "
            "Receipt times are never invented."
        ),
    }
    provenance_path.write_text(json.dumps(provenance, indent=2) + "\n", encoding="utf-8")
    # Hash the provenance body without its own hash, then append is unnecessary.
    # Record the provenance hash on stdout only.
    print(
        "wrote "
        f"receipt_rows={sum(row['mode'] == 'receipt_replay' for row in result.rows)} "
        f"quarantine={len(result.quarantine)} coverage={len(result.coverage)} "
        f"out={out}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
