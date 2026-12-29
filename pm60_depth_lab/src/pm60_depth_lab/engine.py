"""Receipt-time displayed-depth replay.

Complete snapshots replace the book. Deltas are never applied. Prices and sizes
stay Decimal. Timestamps are timezone-aware UTC. Nothing in this module claims
a guaranteed fill.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Iterable, TextIO

__all__ = [
    "COLUMNS",
    "COVERAGE_COLUMNS",
    "DISCLAIMER",
    "QUARANTINE_COLUMNS",
    "Decision",
    "Observation",
    "ReplayResult",
    "age_seconds",
    "format_decimal",
    "load_decisions",
    "load_observations",
    "parse_timestamp",
    "replay",
]

ONE = Decimal("1")
STATUS_FULL = "full"
STATUS_PARTIAL = "partial"
STATUS_ZERO = "zero"
STATUS_UNKNOWN = "unknown"
DISCLAIMER = "simulated_from_displayed_depth_not_a_guaranteed_fill"
COVERAGE_WARNING = "do_not_treat_strikes_as_independent_fill_capacity"
MODE_RECEIPT = "receipt_replay"
MODE_EXCHANGE = "exchange_clock_diagnostic"

COLUMNS = [
    "mode",
    "authoritative",
    "tradable_claim",
    "executable_known",
    "decision_id",
    "ticker",
    "expiry_utc",
    "decision_utc",
    "side",
    "action",
    "limit_dollars",
    "quantity_requested",
    "delay_seconds",
    "eval_utc",
    "actual_exchange_utc",
    "actual_received_utc",
    "quote_age_exchange_seconds",
    "quote_age_receipt_seconds",
    "freshness_seconds",
    "best_price",
    "best_price_within_limit",
    "displayed_qty_side",
    "displayed_qty_within_limit",
    "simulated_executable_qty",
    "vwap",
    "vwap_cost",
    "sweep_legs",
    "status",
    "reason",
    "fill_guarantee",
    "level_source",
    "observable_levels",
    "yes_bids_observed",
    "no_bids_observed",
    "look_ahead",
    "same_expiry_fresh_tickers",
    "simultaneous_strike_coverage",
    "independence_assumption",
    "snapshot_line",
    "book_notes",
    "simulation_disclaimer",
]

QUARANTINE_COLUMNS = ["source", "line_number", "ticker", "reason", "detail"]

COVERAGE_COLUMNS = [
    "expiry_utc",
    "eval_utc",
    "fresh_ticker_count",
    "fresh_tickers",
    "stale_tickers",
    "unusable_tickers",
    "simultaneous_strike_coverage",
    "warning",
]


def format_decimal(value: Decimal | None) -> str:
    if value is None:
        return ""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text if text else "0"


def parse_timestamp(value: object, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name}_missing_or_not_string")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f"{field_name}_unparseable") from exc
    if parsed.tzinfo is None:
        raise ValueError(f"{field_name}_naive_timestamp")
    return parsed.astimezone(timezone.utc)


def decimal_seconds(value: Decimal) -> timedelta:
    microseconds = (value * Decimal("1000000")).to_integral_value()
    return timedelta(microseconds=int(microseconds))


def age_seconds(later: datetime, earlier: datetime) -> Decimal:
    delta = later - earlier
    total_us = (
        delta.days * 86_400 * 1_000_000
        + delta.seconds * 1_000_000
        + delta.microseconds
    )
    return Decimal(total_us) / Decimal("1000000")


def _parse_decimal_string(raw: object, field_name: str) -> Decimal:
    if isinstance(raw, bool) or not isinstance(raw, str):
        raise ValueError(f"{field_name}_not_decimal_string")
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise ValueError(f"{field_name}_invalid_decimal") from exc
    if not number.is_finite():
        raise ValueError(f"{field_name}_not_finite")
    return number


def parse_levels(raw: object, field_name: str) -> tuple[tuple[Decimal, Decimal], ...]:
    if not isinstance(raw, list):
        raise ValueError(f"{field_name}_not_array")
    seen: dict[Decimal, Decimal] = {}
    levels: list[tuple[Decimal, Decimal]] = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError(f"{field_name}_level_shape")
        price = _parse_decimal_string(item[0], f"{field_name}_price")
        qty = _parse_decimal_string(item[1], f"{field_name}_qty")
        if price <= 0 or price >= 1:
            raise ValueError(f"{field_name}_price_out_of_range")
        if qty <= 0:
            raise ValueError(f"{field_name}_qty_not_positive")
        if price in seen:
            if seen[price] != qty:
                raise ValueError("conflicting_duplicate_level")
            raise ValueError("duplicate_level")
        seen[price] = qty
        levels.append((price, qty))
    return tuple(levels)


def _fmt_levels(levels: Iterable[tuple[Decimal, Decimal]]) -> str:
    return ";".join(f"{format_decimal(price)}x{format_decimal(qty)}" for price, qty in levels)


def _iso(value: datetime | None) -> str:
    if value is None:
        return ""
    return value.astimezone(timezone.utc).isoformat(timespec="microseconds")


def _bool(value: bool) -> str:
    return "true" if value else "false"


@dataclass(frozen=True)
class Observation:
    source: str
    line_number: int
    ticker: str | None
    expiry_utc: datetime | None
    exchange_utc: datetime | None
    received_utc: datetime | None
    sequence: int | None
    update_type: str
    yes_bids: tuple[tuple[Decimal, Decimal], ...]
    no_bids: tuple[tuple[Decimal, Decimal], ...]
    defects: tuple[str, ...]
    receipt_missing: bool


@dataclass(frozen=True)
class Decision:
    source: str
    line_number: int
    decision_id: str
    ticker: str | None
    decision_utc: datetime | None
    side: str | None
    action: str | None
    limit_dollars: Decimal | None
    issues: tuple[str, ...]


@dataclass(frozen=True)
class ResolvedBook:
    reason: str | None
    stale: bool
    usable: bool
    snapshot: Observation | None
    notes: tuple[str, ...]


@dataclass(frozen=True)
class ReplayResult:
    rows: list[dict[str, str]]
    quarantine: list[dict[str, str]]
    coverage: list[dict[str, str]]


def _blank_observation(source: str, line_number: int, defects: tuple[str, ...]) -> Observation:
    return Observation(
        source, line_number, None, None, None, None, None, "snapshot", (), (), defects, False
    )


def _parse_sequence(raw: object) -> tuple[int | None, str | None]:
    if raw is None:
        return None, None
    if isinstance(raw, bool) or not isinstance(raw, int):
        return None, "sequence_not_int"
    return raw, None


def parse_observation(obj: object, source: str, line_number: int) -> Observation:
    if not isinstance(obj, dict):
        return _blank_observation(source, line_number, ("malformed_not_object",))
    defects: list[str] = []
    ticker_raw = obj.get("ticker")
    ticker = ticker_raw.strip() if isinstance(ticker_raw, str) and ticker_raw.strip() else None
    if ticker is None:
        defects.append("ticker_missing")

    update_raw = obj.get("update_type", "snapshot")
    update_type = "snapshot"
    if update_raw is None:
        update_type = "snapshot"
    elif isinstance(update_raw, str) and update_raw.strip().lower() in {
        "snapshot",
        "delta",
        "diff",
        "incremental",
    }:
        update_type = update_raw.strip().lower()
        if update_type in {"diff", "incremental"}:
            update_type = "delta"
    else:
        defects.append("update_type_invalid")
    if any(key in obj for key in ("yes_bid_deltas", "no_bid_deltas", "delta_levels")):
        update_type = "delta"

    expiry = None
    exchange = None
    try:
        expiry = parse_timestamp(obj.get("expiry_utc"), "expiry_utc")
    except ValueError as exc:
        defects.append(str(exc))
    try:
        exchange = parse_timestamp(obj.get("exchange_utc"), "exchange_utc")
    except ValueError as exc:
        defects.append(str(exc))

    receipt_missing = False
    received = None
    if "received_utc" not in obj or obj.get("received_utc") is None:
        receipt_missing = True
    else:
        try:
            received = parse_timestamp(obj.get("received_utc"), "received_utc")
        except ValueError as exc:
            defects.append(str(exc))

    if "sequence" in obj:
        sequence, sequence_issue = _parse_sequence(obj.get("sequence"))
        if sequence_issue:
            defects.append(sequence_issue)
    else:
        sequence = None

    yes_bids: tuple[tuple[Decimal, Decimal], ...] = ()
    no_bids: tuple[tuple[Decimal, Decimal], ...] = ()
    if update_type == "snapshot":
        if "yes_bids" not in obj or "no_bids" not in obj:
            defects.append("incomplete_snapshot")
        else:
            try:
                yes_bids = parse_levels(obj.get("yes_bids"), "yes_bids")
            except ValueError as exc:
                defects.append(str(exc))
            try:
                no_bids = parse_levels(obj.get("no_bids"), "no_bids")
            except ValueError as exc:
                defects.append(str(exc))
            if yes_bids and no_bids and "crossed_book" not in defects:
                if max(price for price, _ in yes_bids) + max(price for price, _ in no_bids) > 1:
                    defects.append("crossed_book")
    return Observation(
        source,
        line_number,
        ticker,
        expiry,
        exchange,
        received,
        sequence,
        update_type,
        yes_bids,
        no_bids,
        tuple(dict.fromkeys(defects)),
        receipt_missing,
    )


def parse_decision(obj: object, source: str, line_number: int) -> Decision:
    if not isinstance(obj, dict):
        return Decision(
            source, line_number, f"line-{line_number}", None, None, None, None, None, ("malformed_not_object",)
        )
    issues: list[str] = []
    raw_id = obj.get("decision_id")
    if isinstance(raw_id, str) and raw_id.strip():
        decision_id = raw_id.strip()
    else:
        decision_id = f"line-{line_number}"
    ticker_raw = obj.get("ticker")
    ticker = ticker_raw.strip() if isinstance(ticker_raw, str) and ticker_raw.strip() else None
    if ticker is None:
        issues.append("ticker_missing")
    try:
        decision_utc = parse_timestamp(obj.get("decision_utc"), "decision_utc")
    except ValueError as exc:
        issues.append(str(exc))
        decision_utc = None
    side_raw = obj.get("side")
    side = side_raw.strip().upper() if isinstance(side_raw, str) else ""
    if side not in {"YES", "NO"}:
        issues.append("invalid_side")
        side = None
    action_raw = obj.get("action")
    action = action_raw.strip().lower() if isinstance(action_raw, str) else ""
    if action not in {"buy", "sell"}:
        issues.append("invalid_action")
        action = None
    limit_dollars: Decimal | None = None
    if "limit_dollars" in obj and obj.get("limit_dollars") is not None:
        try:
            limit_dollars = _parse_decimal_string(obj.get("limit_dollars"), "limit_dollars")
            if limit_dollars <= 0 or limit_dollars >= 1:
                issues.append("limit_out_of_range")
                limit_dollars = None
        except ValueError as exc:
            issues.append(str(exc))
    return Decision(
        source,
        line_number,
        decision_id,
        ticker,
        decision_utc,
        side,
        action,
        limit_dollars,
        tuple(dict.fromkeys(issues)),
    )


def _iter_jsonl(path: str) -> list[tuple[int, object | None, str | None]]:
    rows: list[tuple[int, object | None, str | None]] = []
    with open(path, encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, start=1):
            text = line.strip()
            if not text or text.startswith("#"):
                continue
            try:
                rows.append((line_number, json.loads(text), None))
            except json.JSONDecodeError:
                rows.append((line_number, None, "invalid_json"))
    return rows


def load_observations(path: str) -> list[Observation]:
    loaded: list[Observation] = []
    for line_number, obj, error in _iter_jsonl(path):
        if error:
            loaded.append(_blank_observation(path, line_number, (error,)))
        else:
            loaded.append(parse_observation(obj, path, line_number))
    return loaded


def load_decisions(path: str) -> list[Decision]:
    loaded: list[Decision] = []
    for line_number, obj, error in _iter_jsonl(path):
        if error:
            loaded.append(
                Decision(path, line_number, f"line-{line_number}", None, None, None, None, None, (error,))
            )
        else:
            loaded.append(parse_decision(obj, path, line_number))
    return loaded


def _priority_defect(defects: Iterable[str]) -> str:
    ordered = list(defects)
    for preferred in ("crossed_book", "conflicting_duplicate_level", "incomplete_snapshot"):
        if preferred in ordered:
            return preferred
    return ordered[0]


def _missing_reason(events: list[Observation], eval_utc: datetime, expiry: datetime) -> str:
    clean_untimed = [
        event
        for event in events
        if event.receipt_missing
        and not event.defects
        and event.update_type == "snapshot"
        and event.exchange_utc is not None
        and event.exchange_utc <= eval_utc
        and event.exchange_utc <= expiry
    ]
    if clean_untimed:
        return "missing_receipt_time"
    bad = [event for event in events if event.defects]
    if bad:
        return _priority_defect(bad[0].defects)
    return "no_snapshot_by_eval"


def resolve_book(
    events: list[Observation],
    eval_utc: datetime,
    expiry: datetime,
    mode: str,
    freshness: Decimal | None,
) -> ResolvedBook:
    """Select the book knowable at eval_utc.

    Receipt mode admits an observation only when received_utc is present and
    not after eval_utc or expiry. Exchange mode is diagnostic and keys off
    exchange_utc. A broken delta or a rejected snapshot stays broken until a
    later complete snapshot with a strictly newer exchange timestamp.
    """
    if mode == "receipt":
        visible = [
            event
            for event in events
            if event.received_utc is not None
            and event.received_utc <= eval_utc
            and event.received_utc <= expiry
        ]
        visible.sort(
            key=lambda event: (
                event.received_utc or datetime.min.replace(tzinfo=timezone.utc),
                event.exchange_utc or datetime.min.replace(tzinfo=timezone.utc),
                event.sequence if event.sequence is not None else -(10**18),
                event.line_number,
            )
        )
    else:
        visible = [
            event
            for event in events
            if event.exchange_utc is not None
            and event.exchange_utc <= eval_utc
            and event.exchange_utc <= expiry
        ]
        visible.sort(
            key=lambda event: (
                event.exchange_utc or datetime.min.replace(tzinfo=timezone.utc),
                event.sequence if event.sequence is not None else -(10**18),
                event.received_utc or datetime.min.replace(tzinfo=timezone.utc),
                event.line_number,
            )
        )

    applied: Observation | None = None
    broken: str | None = None
    break_exchange: datetime | None = None
    notes: list[str] = []
    ever_snapshot = False
    last_snapshot_sequence: int | None = None

    for event in visible:
        if event.defects:
            applied = None
            broken = _priority_defect(event.defects)
            if event.exchange_utc is not None:
                break_exchange = event.exchange_utc
            continue
        if event.update_type == "delta":
            applied = None
            if not ever_snapshot:
                broken = "delta_without_baseline"
            elif (
                event.sequence is None
                or last_snapshot_sequence is None
                or event.sequence != last_snapshot_sequence + 1
            ):
                broken = "broken_sequence"
            else:
                broken = "unsupported_delta"
            if event.exchange_utc is not None:
                break_exchange = event.exchange_utc
            continue
        if event.exchange_utc is None:
            applied = None
            broken = "exchange_utc_missing_or_not_string"
            continue
        if event.exchange_utc > expiry:
            applied = None
            broken = "observation_exchange_after_expiry"
            break_exchange = event.exchange_utc
            continue
        if broken is not None and break_exchange is not None and event.exchange_utc <= break_exchange:
            notes.append("stale_snapshot_after_break_ignored")
            continue
        if applied is not None:
            if event.exchange_utc < applied.exchange_utc:
                notes.append("out_of_order_exchange_ignored")
                continue
            if event.exchange_utc == applied.exchange_utc:
                same_book = (event.yes_bids, event.no_bids) == (applied.yes_bids, applied.no_bids)
                if same_book:
                    notes.append("duplicate_identical_ignored")
                    continue
                if (
                    event.sequence is not None
                    and applied.sequence is not None
                    and event.sequence < applied.sequence
                ):
                    notes.append("stale_sequence_ignored")
                    continue
                if event.sequence is None or applied.sequence is None or event.sequence == applied.sequence:
                    applied = None
                    broken = "conflicting_duplicate"
                    break_exchange = event.exchange_utc
                    continue
        if (
            ever_snapshot
            and last_snapshot_sequence is not None
            and event.sequence is not None
            and event.sequence > last_snapshot_sequence + 1
        ):
            notes.append("snapshot_sequence_gap")
        applied = event
        broken = None
        break_exchange = None
        ever_snapshot = True
        if event.sequence is not None:
            last_snapshot_sequence = event.sequence

    unique_notes = tuple(dict.fromkeys(notes))
    if broken:
        return ResolvedBook(broken, False, False, None, unique_notes)
    if applied is None:
        return ResolvedBook(_missing_reason(events, eval_utc, expiry), False, False, None, unique_notes)

    if mode == "receipt":
        assert applied.received_utc is not None
        age = age_seconds(eval_utc, applied.received_utc)
    else:
        assert applied.exchange_utc is not None
        age = age_seconds(eval_utc, applied.exchange_utc)
    if freshness is not None and age > freshness:
        return ResolvedBook("stale_quote", True, False, applied, unique_notes)
    return ResolvedBook(None, False, True, applied, unique_notes)


def trading_levels(
    snapshot: Observation, side: str, action: str
) -> tuple[tuple[tuple[Decimal, Decimal], ...], str]:
    """Asks are the opposite side's bids complemented to $1. Bids are used directly."""
    if action == "buy" and side == "YES":
        levels = tuple(sorted(((ONE - price, qty) for price, qty in snapshot.no_bids), key=lambda item: item[0]))
        return levels, "YES_asks_from_NO_bids_complement"
    if action == "sell" and side == "YES":
        levels = tuple(sorted(snapshot.yes_bids, key=lambda item: item[0], reverse=True))
        return levels, "YES_bids"
    if action == "buy" and side == "NO":
        levels = tuple(sorted(((ONE - price, qty) for price, qty in snapshot.yes_bids), key=lambda item: item[0]))
        return levels, "NO_asks_from_YES_bids_complement"
    if action == "sell" and side == "NO":
        levels = tuple(sorted(snapshot.no_bids, key=lambda item: item[0], reverse=True))
        return levels, "NO_bids"
    raise ValueError(f"unsupported side/action {side} {action}")


def _within_limit(
    levels: tuple[tuple[Decimal, Decimal], ...], action: str, limit: Decimal | None
) -> tuple[tuple[Decimal, Decimal], ...]:
    if limit is None:
        return levels
    if action == "buy":
        return tuple((price, qty) for price, qty in levels if price <= limit)
    return tuple((price, qty) for price, qty in levels if price >= limit)


def _sweep(
    levels: tuple[tuple[Decimal, Decimal], ...], quantity: Decimal
) -> tuple[Decimal, Decimal, Decimal | None, str]:
    remaining = quantity
    cost = Decimal("0")
    filled = Decimal("0")
    legs: list[str] = []
    for price, qty in levels:
        if remaining <= 0:
            break
        take = qty if qty <= remaining else remaining
        cost += take * price
        filled += take
        remaining -= take
        legs.append(f"{format_decimal(price)}x{format_decimal(take)}")
    vwap = (cost / filled) if filled > 0 else None
    return filled, cost, vwap, "+".join(legs)


def _events_for_ticker(observations: list[Observation], ticker: str) -> list[Observation]:
    return [event for event in observations if event.ticker == ticker]


def _expiry_for(events: list[Observation]) -> tuple[datetime | None, str | None]:
    expiries = {event.expiry_utc for event in events if event.expiry_utc is not None}
    if len(expiries) > 1:
        return None, "conflicting_expiry"
    if not expiries:
        return None, None
    return next(iter(expiries)), None


def _coverage_maps(
    observations: list[Observation],
    evals: list[tuple[datetime, datetime]],
    freshness: Decimal | None,
) -> dict[tuple[datetime, datetime], dict[str, str]]:
    by_expiry: dict[datetime, set[str]] = {}
    for event in observations:
        if event.ticker and event.expiry_utc is not None:
            by_expiry.setdefault(event.expiry_utc, set()).add(event.ticker)
    found: dict[tuple[datetime, datetime], dict[str, str]] = {}
    for expiry, eval_utc in evals:
        if eval_utc > expiry:
            continue
        fresh: list[str] = []
        stale: list[str] = []
        unusable: list[str] = []
        for ticker in sorted(by_expiry.get(expiry, set())):
            events = [
                event
                for event in observations
                if event.ticker == ticker and (event.expiry_utc is None or event.expiry_utc == expiry)
            ]
            resolved = resolve_book(events, eval_utc, expiry, "receipt", freshness)
            if resolved.usable:
                fresh.append(ticker)
            elif resolved.stale:
                stale.append(ticker)
            else:
                unusable.append(ticker)
        found[(expiry, eval_utc)] = {
            "expiry_utc": _iso(expiry),
            "eval_utc": _iso(eval_utc),
            "fresh_ticker_count": str(len(fresh)),
            "fresh_tickers": "|".join(fresh),
            "stale_tickers": "|".join(stale),
            "unusable_tickers": "|".join(unusable),
            "simultaneous_strike_coverage": _bool(len(fresh) >= 2),
            "warning": COVERAGE_WARNING,
        }
    return found


def _attach_coverage(row: dict[str, str], coverage: dict[str, str] | None) -> None:
    if coverage is None:
        row["same_expiry_fresh_tickers"] = ""
        row["simultaneous_strike_coverage"] = "false"
        return
    row["same_expiry_fresh_tickers"] = coverage["fresh_ticker_count"]
    row["simultaneous_strike_coverage"] = coverage["simultaneous_strike_coverage"]


def _base_row(
    decision: Decision,
    mode_label: str,
    quantity: Decimal,
    delay: Decimal,
    eval_utc: datetime | None,
    freshness: Decimal | None,
) -> dict[str, str]:
    return {
        "mode": mode_label,
        "authoritative": "false",
        "tradable_claim": "false",
        "executable_known": "false",
        "decision_id": decision.decision_id,
        "ticker": decision.ticker or "",
        "expiry_utc": "",
        "decision_utc": _iso(decision.decision_utc),
        "side": decision.side or "",
        "action": decision.action or "",
        "limit_dollars": format_decimal(decision.limit_dollars),
        "quantity_requested": format_decimal(quantity),
        "delay_seconds": format_decimal(delay),
        "eval_utc": _iso(eval_utc),
        "actual_exchange_utc": "",
        "actual_received_utc": "",
        "quote_age_exchange_seconds": "",
        "quote_age_receipt_seconds": "",
        "freshness_seconds": format_decimal(freshness),
        "best_price": "",
        "best_price_within_limit": "",
        "displayed_qty_side": "",
        "displayed_qty_within_limit": "",
        "simulated_executable_qty": "",
        "vwap": "",
        "vwap_cost": "",
        "sweep_legs": "",
        "status": STATUS_UNKNOWN,
        "reason": "",
        "fill_guarantee": "none",
        "level_source": "",
        "observable_levels": "none",
        "yes_bids_observed": "",
        "no_bids_observed": "",
        "look_ahead": "false",
        "same_expiry_fresh_tickers": "",
        "simultaneous_strike_coverage": "false",
        "independence_assumption": "false",
        "snapshot_line": "",
        "book_notes": "",
        "simulation_disclaimer": DISCLAIMER,
    }


def _apply_snapshot_fields(row: dict[str, str], snapshot: Observation, eval_utc: datetime) -> None:
    row["actual_exchange_utc"] = _iso(snapshot.exchange_utc)
    row["actual_received_utc"] = _iso(snapshot.received_utc)
    if snapshot.exchange_utc is not None:
        row["quote_age_exchange_seconds"] = format_decimal(age_seconds(eval_utc, snapshot.exchange_utc))
    if snapshot.received_utc is not None:
        row["quote_age_receipt_seconds"] = format_decimal(age_seconds(eval_utc, snapshot.received_utc))
    row["yes_bids_observed"] = _fmt_levels(snapshot.yes_bids)
    row["no_bids_observed"] = _fmt_levels(snapshot.no_bids)
    row["snapshot_line"] = str(snapshot.line_number)


def _finish_unknown(row: dict[str, str], reason: str, notes: tuple[str, ...] = ()) -> dict[str, str]:
    row["status"] = STATUS_UNKNOWN
    row["reason"] = reason
    row["executable_known"] = "false"
    row["authoritative"] = "false"
    row["simulated_executable_qty"] = ""
    row["vwap"] = ""
    row["vwap_cost"] = ""
    row["sweep_legs"] = ""
    if notes:
        row["book_notes"] = "|".join(notes)
    return row


def simulate_one(
    decision: Decision,
    events: list[Observation],
    expiry: datetime | None,
    quantity: Decimal,
    delay: Decimal,
    freshness: Decimal | None,
    mode: str,
    coverage: dict[str, str] | None,
) -> dict[str, str]:
    mode_label = MODE_RECEIPT if mode == "receipt" else MODE_EXCHANGE
    eval_utc = None
    if decision.decision_utc is not None:
        eval_utc = decision.decision_utc + decimal_seconds(delay)
    row = _base_row(decision, mode_label, quantity, delay, eval_utc, freshness)
    if expiry is not None:
        row["expiry_utc"] = _iso(expiry)
    _attach_coverage(row, coverage if eval_utc is not None and expiry is not None and eval_utc <= expiry else None)

    if decision.issues or decision.decision_utc is None or decision.side is None or decision.action is None:
        reason = decision.issues[0] if decision.issues else "invalid_decision"
        return _finish_unknown(row, reason)
    assert eval_utc is not None
    if expiry is None:
        if not events:
            return _finish_unknown(row, "no_snapshot_by_eval")
        return _finish_unknown(row, "no_snapshot_by_eval")
    if decision.decision_utc > expiry:
        return _finish_unknown(row, "decision_after_expiry")
    if eval_utc > expiry:
        return _finish_unknown(row, "eval_after_expiry")

    resolved = resolve_book(events, eval_utc, expiry, mode, freshness)
    if resolved.notes:
        row["book_notes"] = "|".join(resolved.notes)
    snapshot = resolved.snapshot
    look_ahead = False
    if snapshot is not None:
        _apply_snapshot_fields(row, snapshot, eval_utc)
        if snapshot.received_utc is None or snapshot.received_utc > eval_utc:
            look_ahead = True
    row["look_ahead"] = _bool(look_ahead)

    if resolved.stale and snapshot is not None:
        levels, source = trading_levels(snapshot, decision.side, decision.action)
        kept = _within_limit(levels, decision.action, decision.limit_dollars)
        side_qty = sum((qty for _, qty in levels), Decimal("0"))
        within_qty = sum((qty for _, qty in kept), Decimal("0"))
        row["level_source"] = source
        row["observable_levels"] = _fmt_levels(levels) if levels else "none"
        row["best_price"] = format_decimal(levels[0][0]) if levels else ""
        row["best_price_within_limit"] = format_decimal(kept[0][0]) if kept else ""
        row["displayed_qty_side"] = format_decimal(side_qty)
        row["displayed_qty_within_limit"] = format_decimal(within_qty)
        reason = "stale_quote"
        if look_ahead and mode == "exchange":
            reason = f"lookahead_bias|{reason}"
        return _finish_unknown(row, reason, resolved.notes)

    if not resolved.usable or snapshot is None:
        reason = resolved.reason or "no_snapshot_by_eval"
        if look_ahead and mode == "exchange":
            reason = f"lookahead_bias|{reason}"
        return _finish_unknown(row, reason, resolved.notes)

    levels, source = trading_levels(snapshot, decision.side, decision.action)
    kept = _within_limit(levels, decision.action, decision.limit_dollars)
    side_qty = sum((qty for _, qty in levels), Decimal("0"))
    within_qty = sum((qty for _, qty in kept), Decimal("0"))
    row["level_source"] = source
    row["observable_levels"] = _fmt_levels(levels) if levels else "none"
    row["best_price"] = format_decimal(levels[0][0]) if levels else ""
    row["best_price_within_limit"] = format_decimal(kept[0][0]) if kept else ""
    row["displayed_qty_side"] = format_decimal(side_qty)
    row["displayed_qty_within_limit"] = format_decimal(within_qty)

    if within_qty == 0:
        status = STATUS_ZERO
        reason = "no_displayed_liquidity" if side_qty == 0 else "no_quantity_within_limit"
        row["simulated_executable_qty"] = "0"
        row["executable_known"] = "true"
        row["status"] = status
        row["reason"] = reason
    else:
        filled, cost, vwap, legs = _sweep(kept, quantity)
        row["sweep_legs"] = legs
        row["vwap_cost"] = format_decimal(cost)
        row["vwap"] = format_decimal(vwap)
        row["simulated_executable_qty"] = format_decimal(filled)
        row["executable_known"] = "true"
        if filled == quantity:
            row["status"] = STATUS_FULL
            row["reason"] = "within_limit_displayed_depth"
        elif filled > 0:
            row["status"] = STATUS_PARTIAL
            row["reason"] = "insufficient_displayed_quantity"
        else:
            row["status"] = STATUS_ZERO
            row["reason"] = "no_quantity_within_limit"
            row["simulated_executable_qty"] = "0"
    if look_ahead and mode == "exchange":
        # Show the biased book above, but do not emit a fill statistic for it.
        row["reason"] = f"lookahead_bias|{row['reason']}"
        row["status"] = STATUS_UNKNOWN
        row["authoritative"] = "false"
        row["executable_known"] = "false"
        row["simulated_executable_qty"] = ""
        row["vwap"] = ""
        row["vwap_cost"] = ""
        row["sweep_legs"] = ""
    elif mode == "receipt" and row["status"] in {STATUS_FULL, STATUS_PARTIAL, STATUS_ZERO}:
        row["authoritative"] = "true"
    else:
        row["authoritative"] = "false"
        row["executable_known"] = "false"
    return row


def _quarantine(observations: list[Observation]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []

    def add(event: Observation, reason: str, detail: str) -> None:
        rows.append(
            {
                "source": event.source,
                "line_number": str(event.line_number),
                "ticker": event.ticker or "",
                "reason": reason,
                "detail": detail,
            }
        )

    for event in observations:
        if event.receipt_missing:
            add(event, "missing_receipt_time", "receipt time quarantined; not invented")
        for defect in event.defects:
            add(event, defect, "record rejected")
        if event.update_type == "delta":
            add(
                event,
                "delta_not_applied",
                "deltas unsupported; stream stays broken until a newer complete snapshot",
            )
        if (
            event.exchange_utc is not None
            and event.expiry_utc is not None
            and event.exchange_utc > event.expiry_utc
            and "observation_exchange_after_expiry" not in event.defects
        ):
            add(event, "observation_exchange_after_expiry", "exchange stamp after expiry")

    groups: dict[tuple[str | None, datetime | None, int | None], list[Observation]] = {}
    for event in observations:
        if event.defects or event.update_type != "snapshot" or event.exchange_utc is None:
            continue
        key = (event.ticker, event.exchange_utc, event.sequence)
        groups.setdefault(key, []).append(event)
    for group in groups.values():
        if len(group) < 2:
            continue
        contents = {(event.yes_bids, event.no_bids) for event in group}
        if len(contents) > 1:
            for event in group:
                add(event, "conflicting_duplicate", "same ticker exchange sequence with different books")
        else:
            for event in group[1:]:
                add(event, "duplicate_identical", "identical snapshot ignored")
    return rows


def replay(
    observations: list[Observation],
    decisions: list[Decision],
    quantities: list[Decimal],
    delays: list[Decimal],
    freshness: Decimal | None,
) -> ReplayResult:
    prepared: list[tuple[Decision, list[Observation], datetime | None]] = []
    eval_keys: list[tuple[datetime, datetime]] = []
    for decision in decisions:
        events = _events_for_ticker(observations, decision.ticker) if decision.ticker else []
        expiry, expiry_issue = _expiry_for(events)
        if expiry_issue and not decision.issues:
            decision = Decision(
                decision.source,
                decision.line_number,
                decision.decision_id,
                decision.ticker,
                decision.decision_utc,
                decision.side,
                decision.action,
                decision.limit_dollars,
                decision.issues + (expiry_issue,),
            )
        prepared.append((decision, events, expiry))
        if decision.decision_utc is not None and expiry is not None and not decision.issues:
            for delay in delays:
                eval_utc = decision.decision_utc + decimal_seconds(delay)
                if eval_utc <= expiry:
                    eval_keys.append((expiry, eval_utc))
    coverage_map = _coverage_maps(observations, sorted(set(eval_keys)), freshness)
    rows: list[dict[str, str]] = []
    for decision, events, expiry in prepared:
        for delay in delays:
            eval_utc = (
                decision.decision_utc + decimal_seconds(delay) if decision.decision_utc is not None else None
            )
            coverage = None
            if expiry is not None and eval_utc is not None:
                coverage = coverage_map.get((expiry, eval_utc))
            for quantity in quantities:
                for mode in ("receipt", "exchange"):
                    rows.append(
                        simulate_one(
                            decision, events, expiry, quantity, delay, freshness, mode, coverage
                        )
                    )
    coverage_rows = [coverage_map[key] for key in sorted(coverage_map)]
    return ReplayResult(rows, _quarantine(observations), coverage_rows)


def write_csv(path: str, columns: list[str], rows: Iterable[dict[str, str]]) -> None:
    import csv

    with open(path, "w", encoding="utf-8", newline="") as handle:
        _write_csv(handle, columns, rows)


def _write_csv(handle: TextIO, columns: list[str], rows: Iterable[dict[str, str]]) -> None:
    import csv

    writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n", extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow({column: row.get(column, "") for column in columns})
