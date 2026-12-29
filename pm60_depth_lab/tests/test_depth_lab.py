"""Acceptance and edge tests for the synthetic depth lab. No network."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pm60_depth_lab.engine import (  # noqa: E402
    STATUS_FULL,
    STATUS_PARTIAL,
    STATUS_UNKNOWN,
    STATUS_ZERO,
    load_decisions,
    load_observations,
    parse_observation,
    replay,
)

FIXTURES = ROOT / "tests" / "fixtures"
FRESH = Decimal("5")
QTYS = [Decimal(q) for q in ("1", "5", "10", "50")]
DELAYS = [Decimal(d) for d in ("1", "3", "10")]


def one(rows, **expected):
    found = [row for row in rows if all(row[key] == value for key, value in expected.items())]
    if len(found) != 1:
        raise AssertionError(f"expected 1 row for {expected}, found {len(found)}")
    return found[0]


class DepthLabTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.observations = load_observations(str(FIXTURES / "all_snapshots.jsonl"))
        cls.decisions = load_decisions(str(FIXTURES / "all_decisions.jsonl"))
        cls.result = replay(cls.observations, cls.decisions, QTYS, DELAYS, FRESH)
        cls.receipt = [row for row in cls.result.rows if row["mode"] == "receipt_replay"]
        cls.exchange = [row for row in cls.result.rows if row["mode"] == "exchange_clock_diagnostic"]

    def receipt_row(self, decision_id, quantity, delay="1"):
        return one(
            self.receipt,
            decision_id=decision_id,
            quantity_requested=quantity,
            delay_seconds=delay,
        )

    def test_statuses_are_explicit_and_unknown_is_not_zero(self):
        allowed = {STATUS_FULL, STATUS_PARTIAL, STATUS_ZERO, STATUS_UNKNOWN}
        for row in self.result.rows:
            self.assertIn(row["status"], allowed)
            self.assertEqual(row["fill_guarantee"], "none")
            self.assertEqual(row["tradable_claim"], "false")
            self.assertEqual(row["independence_assumption"], "false")
            self.assertEqual(row["simulation_disclaimer"].startswith("simulated_from_displayed_depth"), True)
            if row["status"] == STATUS_UNKNOWN:
                self.assertEqual(row["simulated_executable_qty"], "")
                self.assertEqual(row["executable_known"], "false")
                self.assertEqual(row["authoritative"], "false")
                self.assertNotEqual(row["reason"], "no_quantity_within_limit")
            if row["status"] == STATUS_ZERO:
                self.assertEqual(row["simulated_executable_qty"], "0")
                self.assertNotEqual(row["reason"], "stale_quote")
            if row["authoritative"] == "true":
                self.assertEqual(row["mode"], "receipt_replay")
                self.assertIn(row["status"], {STATUS_FULL, STATUS_PARTIAL, STATUS_ZERO})

    def test_acceptance_five_and_ten_at_plus_1s(self):
        five = self.receipt_row("ACCEPT-BUY-YES", "5")
        ten = self.receipt_row("ACCEPT-BUY-YES", "10")
        one_lot = self.receipt_row("ACCEPT-BUY-YES", "1")
        fifty = self.receipt_row("ACCEPT-BUY-YES", "50")

        self.assertEqual(five["status"], "full")
        self.assertEqual(five["sweep_legs"], "0.95x3+0.96x2")
        self.assertEqual(five["vwap"], "0.954")
        self.assertEqual(five["vwap_cost"], "4.77")
        self.assertEqual(five["simulated_executable_qty"], "5")
        self.assertEqual(five["displayed_qty_within_limit"], "8")
        self.assertEqual(five["displayed_qty_side"], "8")
        self.assertEqual(five["best_price"], "0.95")
        self.assertEqual(five["level_source"], "YES_asks_from_NO_bids_complement")
        self.assertEqual(five["observable_levels"], "0.95x3;0.96x5")
        self.assertEqual(five["yes_bids_observed"], "0.94x20")
        self.assertNotIn("0.94", five["sweep_legs"])
        self.assertNotIn("0.05", five["sweep_legs"])
        self.assertEqual(five["authoritative"], "true")
        self.assertEqual(five["look_ahead"], "false")
        self.assertEqual(five["quote_age_receipt_seconds"], "0.5")
        self.assertEqual(five["same_expiry_fresh_tickers"], "1")
        self.assertEqual(five["simultaneous_strike_coverage"], "false")

        self.assertEqual(ten["status"], "partial")
        self.assertEqual(ten["reason"], "insufficient_displayed_quantity")
        self.assertEqual(ten["sweep_legs"], "0.95x3+0.96x5")
        self.assertEqual(ten["vwap"], "0.95625")
        self.assertEqual(ten["vwap_cost"], "7.65")
        self.assertEqual(ten["simulated_executable_qty"], "8")

        self.assertEqual(one_lot["status"], "full")
        self.assertEqual(one_lot["vwap"], "0.95")
        self.assertEqual(one_lot["sweep_legs"], "0.95x1")
        self.assertEqual(fifty["status"], "partial")
        self.assertEqual(fifty["simulated_executable_qty"], "8")
        self.assertEqual(fifty["vwap"], "0.95625")

    def test_late_receipt_does_not_change_plus_1s(self):
        kept = [
            event
            for event in self.observations
            if not (event.ticker == "SYNTH-ACCEPT-20261229" and event.sequence == 2)
        ]
        decisions = [item for item in self.decisions if item.decision_id == "ACCEPT-BUY-YES"]
        without = replay(kept, decisions, QTYS, DELAYS, FRESH).rows
        for quantity in ("1", "5", "10", "50"):
            full_row = self.receipt_row("ACCEPT-BUY-YES", quantity)
            trimmed = one(
                without,
                mode="receipt_replay",
                quantity_requested=quantity,
                delay_seconds="1",
            )
            self.assertEqual(trimmed["vwap"], full_row["vwap"])
            self.assertEqual(trimmed["sweep_legs"], full_row["sweep_legs"])
            self.assertEqual(trimmed["status"], full_row["status"])
            self.assertEqual(trimmed["simulated_executable_qty"], full_row["simulated_executable_qty"])

    def test_exchange_clock_would_have_looked_ahead_at_plus_1s(self):
        biased = one(
            self.exchange,
            decision_id="ACCEPT-BUY-YES",
            quantity_requested="5",
            delay_seconds="1",
        )
        self.assertEqual(biased["look_ahead"], "true")
        self.assertEqual(biased["authoritative"], "false")
        self.assertEqual(biased["status"], "unknown")
        self.assertEqual(biased["best_price"], "0.97")
        self.assertEqual(biased["displayed_qty_side"], "50")
        self.assertEqual(biased["displayed_qty_within_limit"], "0")
        self.assertEqual(biased["simulated_executable_qty"], "")
        self.assertTrue(biased["reason"].startswith("lookahead_bias|"))
        self.assertNotEqual(biased["best_price"], self.receipt_row("ACCEPT-BUY-YES", "5")["best_price"])

    def test_plus_3s_is_zero_within_limit_after_replacement(self):
        row = self.receipt_row("ACCEPT-BUY-YES", "10", "3")
        self.assertEqual(row["status"], "zero")
        self.assertEqual(row["reason"], "no_quantity_within_limit")
        self.assertEqual(row["best_price"], "0.97")
        self.assertEqual(row["displayed_qty_side"], "50")
        self.assertEqual(row["displayed_qty_within_limit"], "0")
        self.assertEqual(row["simulated_executable_qty"], "0")
        self.assertEqual(row["executable_known"], "true")
        self.assertEqual(row["quote_age_receipt_seconds"], "1")
        self.assertEqual(row["quote_age_exchange_seconds"], "2.2")
        self.assertEqual(row["actual_received_utc"], "2026-12-29T12:00:02.000000+00:00")
        self.assertEqual(row["actual_exchange_utc"], "2026-12-29T12:00:00.800000+00:00")
        self.assertEqual(row["look_ahead"], "false")

    def test_plus_10s_is_stale_not_zero_liquidity(self):
        row = self.receipt_row("ACCEPT-BUY-YES", "10", "10")
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["reason"], "stale_quote")
        self.assertEqual(row["simulated_executable_qty"], "")
        self.assertEqual(row["displayed_qty_side"], "50")
        self.assertNotEqual(row["displayed_qty_side"], "0")
        self.assertEqual(row["best_price"], "0.97")
        self.assertEqual(row["quote_age_receipt_seconds"], "8")
        self.assertEqual(row["quote_age_exchange_seconds"], "9.2")
        self.assertEqual(row["authoritative"], "false")

    def test_mirrored_buy_no_uses_yes_bid_complement(self):
        five = self.receipt_row("MIRROR-BUY-NO", "5")
        ten = self.receipt_row("MIRROR-BUY-NO", "10")
        self.assertEqual(five["level_source"], "NO_asks_from_YES_bids_complement")
        self.assertEqual(five["status"], "full")
        self.assertEqual(five["sweep_legs"], "0.06x3+0.07x2")
        self.assertEqual(five["vwap"], "0.064")
        self.assertNotIn("0.02", five["sweep_legs"])
        self.assertNotIn("0.94", five["sweep_legs"])
        self.assertEqual(ten["status"], "partial")
        self.assertEqual(ten["simulated_executable_qty"], "8")
        self.assertEqual(ten["sweep_legs"], "0.06x3+0.07x5")
        self.assertEqual(ten["vwap"], "0.06625")

    def test_sell_yes_and_sell_no_respect_floors(self):
        sell_yes = self.receipt_row("SELL-YES", "5")
        self.assertEqual(sell_yes["level_source"], "YES_bids")
        self.assertEqual(sell_yes["status"], "full")
        self.assertEqual(sell_yes["sweep_legs"], "0.94x3+0.9x2")
        self.assertEqual(sell_yes["vwap"], "0.924")
        self.assertEqual(sell_yes["displayed_qty_within_limit"], "13")
        self.assertNotIn("0.89", sell_yes["sweep_legs"])

        sell_no = self.receipt_row("SELL-NO", "5")
        sell_no_10 = self.receipt_row("SELL-NO", "10")
        self.assertEqual(sell_no["level_source"], "NO_bids")
        self.assertEqual(sell_no["sweep_legs"], "0.05x3+0.04x2")
        self.assertEqual(sell_no["vwap"], "0.046")
        self.assertEqual(sell_no_10["status"], "partial")
        self.assertEqual(sell_no_10["simulated_executable_qty"], "8")
        self.assertEqual(sell_no_10["vwap"], "0.04375")
        self.assertEqual(sell_no_10["sweep_legs"], "0.05x3+0.04x5")
        self.assertNotIn("0.01", sell_no_10["sweep_legs"])

    def test_fractional_depth_and_unsorted_levels(self):
        row = self.receipt_row("FRAC-BUY-YES", "5")
        partial = self.receipt_row("FRAC-BUY-YES", "10")
        self.assertEqual(row["status"], "full")
        self.assertEqual(row["sweep_legs"], "0.95x2.5+0.96x2.5")
        self.assertEqual(row["vwap"], "0.955")
        self.assertEqual(partial["status"], "partial")
        self.assertEqual(partial["simulated_executable_qty"], "5")

    def test_inverted_yes_no_arithmetic(self):
        row = self.receipt_row("INVERT-BUY-YES", "5")
        self.assertEqual(row["vwap"], "0.6")
        self.assertEqual(row["sweep_legs"], "0.6x5")
        self.assertEqual(row["best_price"], "0.6")
        self.assertNotEqual(row["best_price"], "0.10")
        self.assertNotEqual(row["best_price"], "0.40")
        self.assertEqual(row["level_source"], "YES_asks_from_NO_bids_complement")

    def test_out_of_order_exchange_stamp_does_not_overwrite(self):
        early = self.receipt_row("OOO-BUY-YES", "5", "1")
        later = self.receipt_row("OOO-BUY-YES", "5", "3")
        self.assertEqual(early["best_price"], "0.9")
        self.assertEqual(early["displayed_qty_side"], "10")
        self.assertEqual(later["best_price"], "0.9")
        self.assertEqual(later["displayed_qty_side"], "10")
        self.assertIn("out_of_order_exchange_ignored", later["book_notes"])
        self.assertNotEqual(later["displayed_qty_side"], "100")
        self.assertNotEqual(later["displayed_qty_side"], "110")

    def test_missing_receipt_is_quarantined_and_not_invented(self):
        row = self.receipt_row("NORECEIPT-BUY-YES", "1")
        self.assertEqual(row["status"], "unknown")
        self.assertEqual(row["reason"], "missing_receipt_time")
        self.assertEqual(row["simulated_executable_qty"], "")
        self.assertEqual(row["actual_received_utc"], "")
        reasons = {item["reason"] for item in self.result.quarantine if item["ticker"] == "SYNTH-NORECEIPT-20261229"}
        self.assertIn("missing_receipt_time", reasons)
        biased = one(self.exchange, decision_id="NORECEIPT-BUY-YES", quantity_requested="1", delay_seconds="1")
        self.assertEqual(biased["look_ahead"], "true")
        self.assertEqual(biased["authoritative"], "false")
        self.assertEqual(biased["status"], "unknown")
        self.assertEqual(biased["best_price"], "0.95")

    def test_early_stamp_delivered_late_is_invisible_until_receipt(self):
        hidden = self.receipt_row("LATE-BUY-YES", "5", "1")
        still_hidden = self.receipt_row("LATE-BUY-YES", "5", "3")
        visible = self.receipt_row("LATE-BUY-YES", "5", "10")
        self.assertEqual(hidden["status"], "unknown")
        self.assertEqual(hidden["reason"], "no_snapshot_by_eval")
        self.assertEqual(hidden["simulated_executable_qty"], "")
        self.assertEqual(still_hidden["reason"], "no_snapshot_by_eval")
        self.assertEqual(visible["status"], "zero")
        self.assertEqual(visible["reason"], "no_quantity_within_limit")
        self.assertEqual(visible["best_price"], "0.6")
        self.assertEqual(visible["simulated_executable_qty"], "0")
        leaked = one(self.exchange, decision_id="LATE-BUY-YES", quantity_requested="5", delay_seconds="1")
        self.assertEqual(leaked["look_ahead"], "true")
        self.assertEqual(leaked["status"], "unknown")
        self.assertEqual(leaked["best_price"], "0.6")
        self.assertEqual(leaked["simulated_executable_qty"], "")

    def test_exact_expiry_boundary_and_one_microsecond_after(self):
        inside = self.receipt_row("EXPIRY-BOUND-BUY-YES", "5", "1")
        on_expiry = self.receipt_row("EXPIRY-BOUND-BUY-YES", "5", "3")
        after = self.receipt_row("EXPIRY-BOUND-BUY-YES", "5", "10")
        self.assertEqual(inside["status"], "full")
        self.assertEqual(on_expiry["status"], "full")
        self.assertEqual(on_expiry["eval_utc"], on_expiry["expiry_utc"])
        self.assertEqual(on_expiry["authoritative"], "true")
        self.assertEqual(after["status"], "unknown")
        self.assertEqual(after["reason"], "eval_after_expiry")
        self.assertEqual(after["simulated_executable_qty"], "")

        stamped_on = self.receipt_row("EXPIRY-ON-STAMP-BUY-YES", "1", "1")
        self.assertEqual(stamped_on["status"], "full")
        self.assertEqual(stamped_on["eval_utc"], stamped_on["expiry_utc"])
        self.assertEqual(stamped_on["actual_exchange_utc"], stamped_on["expiry_utc"])

        past_stamp = self.receipt_row("EXPIRY-AFTER-STAMP-BUY-YES", "1", "1")
        self.assertEqual(past_stamp["status"], "unknown")
        self.assertEqual(past_stamp["reason"], "observation_exchange_after_expiry")
        self.assertEqual(past_stamp["simulated_executable_qty"], "")

    def test_cross_strike_isolation_and_coverage(self):
        strike_b = self.receipt_row("STRIKE-B-BUY-YES", "10")
        strike_a = self.receipt_row("STRIKE-A-BUY-YES", "10")
        self.assertEqual(strike_b["status"], "partial")
        self.assertEqual(strike_b["simulated_executable_qty"], "1")
        self.assertEqual(strike_b["displayed_qty_within_limit"], "1")
        self.assertNotEqual(strike_b["simulated_executable_qty"], "100")
        self.assertNotEqual(strike_b["simulated_executable_qty"], "101")
        self.assertEqual(strike_a["status"], "full")
        self.assertEqual(strike_a["displayed_qty_within_limit"], "100")
        self.assertEqual(strike_a["same_expiry_fresh_tickers"], "2")
        self.assertEqual(strike_a["simultaneous_strike_coverage"], "true")
        self.assertEqual(strike_b["simultaneous_strike_coverage"], "true")
        coverage = [
            row
            for row in self.result.coverage
            if row["expiry_utc"] == "2026-12-29T14:00:00.000000+00:00"
            and row["eval_utc"] == "2026-12-29T12:00:01.000000+00:00"
        ]
        self.assertEqual(len(coverage), 1)
        self.assertEqual(coverage[0]["fresh_ticker_count"], "2")
        self.assertEqual(coverage[0]["simultaneous_strike_coverage"], "true")
        self.assertIn("SYNTH-STRIKE-A-20261229", coverage[0]["fresh_tickers"])
        self.assertIn("SYNTH-STRIKE-B-20261229", coverage[0]["fresh_tickers"])
        self.assertIn("independent", coverage[0]["warning"])
        accept_coverage = [
            row
            for row in self.result.coverage
            if row["expiry_utc"] == "2026-12-29T13:00:00.000000+00:00"
            and row["eval_utc"] == "2026-12-29T12:00:01.000000+00:00"
        ]
        self.assertEqual(accept_coverage[0]["fresh_ticker_count"], "1")
        self.assertEqual(accept_coverage[0]["simultaneous_strike_coverage"], "false")

    def test_crossed_conflict_numeric_and_naive_are_unknown(self):
        crossed = self.receipt_row("CROSSED-BUY-YES", "5")
        self.assertEqual(crossed["status"], "unknown")
        self.assertEqual(crossed["reason"], "crossed_book")
        self.assertEqual(crossed["simulated_executable_qty"], "")

        conflict = self.receipt_row("CONFLICT-BUY-YES", "5")
        self.assertEqual(conflict["reason"], "conflicting_duplicate")
        self.assertEqual(conflict["status"], "unknown")

        numeric = self.receipt_row("NUMERIC-BUY-YES", "5")
        self.assertIn("not_decimal_string", numeric["reason"])
        self.assertEqual(numeric["status"], "unknown")

        naive = self.receipt_row("NAIVE-BUY-YES", "5")
        self.assertEqual(naive["reason"], "exchange_utc_naive_timestamp")
        self.assertEqual(naive["status"], "unknown")

        quarantined = {item["reason"] for item in self.result.quarantine}
        self.assertIn("crossed_book", quarantined)
        self.assertIn("conflicting_duplicate", quarantined)
        self.assertIn("invalid_json", quarantined)
        self.assertIn("delta_not_applied", quarantined)

    def test_delta_without_baseline_then_resume_requires_fresh_snapshot(self):
        early = self.receipt_row("DELTA-BUY-YES", "5", "1")
        self.assertEqual(early["status"], "unknown")
        self.assertEqual(early["reason"], "delta_without_baseline")
        self.assertEqual(early["simulated_executable_qty"], "")

        mid = self.receipt_row("DELTA-BUY-YES", "50", "3")
        self.assertEqual(mid["status"], "partial")
        self.assertEqual(mid["simulated_executable_qty"], "20")
        self.assertEqual(mid["best_price"], "0.95")

        resumed = self.receipt_row("DELTA-BUY-YES", "5", "10")
        self.assertEqual(resumed["status"], "partial")
        self.assertEqual(resumed["simulated_executable_qty"], "4")
        self.assertEqual(resumed["displayed_qty_side"], "4")
        one_lot = self.receipt_row("DELTA-BUY-YES", "1", "10")
        self.assertEqual(one_lot["status"], "full")

        decisions = [item for item in self.decisions if item.decision_id == "DELTA-BUY-YES"]
        between = replay(self.observations, decisions, [Decimal("5")], [Decimal("5")], FRESH).rows
        broken = one(between, mode="receipt_replay", quantity_requested="5")
        self.assertEqual(broken["reason"], "unsupported_delta")
        self.assertEqual(broken["status"], "unknown")

    def test_snapshot_replaces_book_and_sequence_gap_is_not_a_delta_break(self):
        early = self.receipt_row("GAP-BUY-YES", "5", "1")
        replaced = self.receipt_row("GAP-BUY-YES", "10", "3")
        self.assertEqual(early["simulated_executable_qty"], "1")
        self.assertEqual(early["status"], "partial")
        self.assertEqual(replaced["displayed_qty_side"], "9")
        self.assertEqual(replaced["simulated_executable_qty"], "9")
        self.assertNotEqual(replaced["displayed_qty_side"], "10")
        self.assertIn("snapshot_sequence_gap", replaced["book_notes"])
        self.assertEqual(replaced["status"], "partial")

    def test_buy_ceiling_and_omitted_limit(self):
        ceiling = self.receipt_row("CEILING-BUY-YES", "5", "1")
        self.assertEqual(ceiling["status"], "zero")
        self.assertEqual(ceiling["reason"], "no_quantity_within_limit")
        self.assertEqual(ceiling["best_price"], "0.98")
        self.assertEqual(ceiling["displayed_qty_side"], "10")
        self.assertEqual(ceiling["simulated_executable_qty"], "0")

        no_limit = self.receipt_row("NOLIMIT-BUY-YES", "5", "1")
        self.assertEqual(no_limit["limit_dollars"], "")
        self.assertEqual(no_limit["status"], "full")
        self.assertEqual(no_limit["sweep_legs"], "0.95x3+0.99x2")
        self.assertEqual(no_limit["vwap"], "0.966")

    def test_inline_boundary_sequence_and_unsorted_direct(self):
        on_expiry = parse_observation(
            {
                "ticker": "SYNTH-INLINE-EXP",
                "expiry_utc": "2026-12-29T12:00:00+00:00",
                "exchange_utc": "2026-12-29T12:00:00+00:00",
                "received_utc": "2026-12-29T12:00:00+00:00",
                "sequence": 1,
                "yes_bids": [["0.90", "2"]],
                "no_bids": [["0.05", "2"]],
            },
            "inline",
            1,
        )
        result = replay(
            [on_expiry],
            [
                _decision(
                    "INLINE-ON",
                    "SYNTH-INLINE-EXP",
                    "2026-12-29T12:00:00+00:00",
                )
            ],
            [Decimal("1")],
            [Decimal("0")],
            FRESH,
        )
        row = one(result.rows, mode="receipt_replay")
        self.assertEqual(row["status"], "full")
        self.assertEqual(row["eval_utc"], row["expiry_utc"])

        late_receipt = parse_observation(
            {
                "ticker": "SYNTH-INLINE-EXP",
                "expiry_utc": "2026-12-29T12:00:00+00:00",
                "exchange_utc": "2026-12-29T11:59:59+00:00",
                "received_utc": "2026-12-29T12:00:00.000001+00:00",
                "sequence": 2,
                "yes_bids": [["0.90", "9"]],
                "no_bids": [["0.01", "9"]],
            },
            "inline",
            2,
        )
        held = replay(
            [on_expiry, late_receipt],
            [_decision("INLINE-ON", "SYNTH-INLINE-EXP", "2026-12-29T12:00:00+00:00")],
            [Decimal("1")],
            [Decimal("0")],
            None,
        )
        self.assertEqual(one(held.rows, mode="receipt_replay")["displayed_qty_side"], "2")

        baseline = parse_observation(
            {
                "ticker": "SYNTH-INLINE-DELTA",
                "expiry_utc": "2026-12-29T13:00:00+00:00",
                "exchange_utc": "2026-12-29T12:00:00+00:00",
                "received_utc": "2026-12-29T12:00:00+00:00",
                "sequence": 4,
                "yes_bids": [["0.90", "1"]],
                "no_bids": [["0.05", "3"]],
            },
            "inline",
            1,
        )
        gapped = parse_observation(
            {
                "ticker": "SYNTH-INLINE-DELTA",
                "expiry_utc": "2026-12-29T13:00:00+00:00",
                "exchange_utc": "2026-12-29T12:00:01+00:00",
                "received_utc": "2026-12-29T12:00:01+00:00",
                "sequence": 9,
                "update_type": "delta",
            },
            "inline",
            2,
        )
        stale_repair = parse_observation(
            {
                "ticker": "SYNTH-INLINE-DELTA",
                "expiry_utc": "2026-12-29T13:00:00+00:00",
                "exchange_utc": "2026-12-29T12:00:01+00:00",
                "received_utc": "2026-12-29T12:00:02+00:00",
                "sequence": 10,
                "yes_bids": [["0.90", "1"]],
                "no_bids": [["0.05", "8"]],
            },
            "inline",
            3,
        )
        fresh_repair = parse_observation(
            {
                "ticker": "SYNTH-INLINE-DELTA",
                "expiry_utc": "2026-12-29T13:00:00+00:00",
                "exchange_utc": "2026-12-29T12:00:03+00:00",
                "received_utc": "2026-12-29T12:00:03+00:00",
                "sequence": 11,
                "yes_bids": [["0.90", "1"]],
                "no_bids": [["0.05", "6"]],
            },
            "inline",
            4,
        )
        decision_delta = _decision("INLINE-DELTA", "SYNTH-INLINE-DELTA", "2026-12-29T12:00:00+00:00")
        gapped_result = replay([baseline, gapped], [decision_delta], [Decimal("1")], [Decimal("2")], None)
        self.assertEqual(one(gapped_result.rows, mode="receipt_replay")["reason"], "broken_sequence")
        not_fresh = replay(
            [baseline, gapped, stale_repair],
            [decision_delta],
            [Decimal("1")],
            [Decimal("2")],
            None,
        )
        blocked = one(not_fresh.rows, mode="receipt_replay")
        self.assertEqual(blocked["status"], "unknown")
        self.assertIn("stale_snapshot_after_break_ignored", blocked["book_notes"])
        repaired = replay(
            [baseline, gapped, fresh_repair],
            [decision_delta],
            [Decimal("1")],
            [Decimal("4")],
            None,
        )
        self.assertEqual(one(repaired.rows, mode="receipt_replay")["displayed_qty_side"], "6")
        self.assertEqual(one(repaired.rows, mode="receipt_replay")["status"], "full")

    def test_cli_writes_sample_and_refuses_parquet(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out"
            completed = subprocess.run(
                [
                    sys.executable,
                    "-m",
                    "pm60_depth_lab",
                    "--snapshots",
                    str(FIXTURES / "all_snapshots.jsonl"),
                    "--decisions",
                    str(FIXTURES / "all_decisions.jsonl"),
                    "--out",
                    str(out),
                    "--freshness-seconds",
                    "5",
                ],
                cwd=str(ROOT),
                env={**dict(**{k: v for k, v in __import__("os").environ.items()}), "PYTHONPATH": str(ROOT / "src")},
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            receipt = (out / "fills_receipt.csv").read_text(encoding="utf-8")
            self.assertIn("ACCEPT-BUY-YES", receipt)
            self.assertIn("0.954", receipt)
            self.assertIn("0.95625", receipt)
            provenance = json.loads((out / "PROVENANCE.json").read_text(encoding="utf-8"))
            self.assertFalse(provenance["external_downloads"])
            self.assertFalse(provenance["vendor_research"])
            self.assertEqual(provenance["real_samples"], [])
            extract = json.loads((out / "acceptance_replay.json").read_text(encoding="utf-8"))
            fives = [
                row
                for row in extract["rows"]
                if row["quantity_requested"] == "5" and row["delay_seconds"] == "1"
            ]
            tens = [
                row
                for row in extract["rows"]
                if row["quantity_requested"] == "10" and row["delay_seconds"] == "1"
            ]
            self.assertEqual(fives[0]["vwap"], "0.954")
            self.assertEqual(tens[0]["vwap"], "0.95625")
            self.assertEqual(tens[0]["status"], "partial")

        refused = subprocess.run(
            [
                sys.executable,
                "-m",
                "pm60_depth_lab",
                "--snapshots",
                "missing.parquet",
                "--decisions",
                str(FIXTURES / "all_decisions.jsonl"),
                "--out",
                str(ROOT / "sample_output"),
            ],
            cwd=str(ROOT),
            env={**{k: v for k, v in __import__("os").environ.items()}, "PYTHONPATH": str(ROOT / "src")},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(refused.returncode, 3)
        self.assertIn("parquet_not_supported", refused.stderr)


def _decision(decision_id, ticker, decision_utc):
    from pm60_depth_lab.engine import parse_decision

    return parse_decision(
        {
            "decision_id": decision_id,
            "ticker": ticker,
            "decision_utc": decision_utc,
            "side": "YES",
            "action": "buy",
            "limit_dollars": "0.96",
        },
        "inline",
        1,
    )


if __name__ == "__main__":
    unittest.main()
