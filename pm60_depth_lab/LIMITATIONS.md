# Limitations

- Synthetic fixtures only. No exchange client, credentials, downloads, or live orders.
- Displayed depth only. Hidden size, queue position, fees, and trade prints are not modeled.
- A row is a simulation. `fill_guarantee` is always `none`. `tradable_claim` is always `false`.
- Status is exactly `full`, `partial`, `zero`, or `unknown`. Stale, missing, broken, and look-ahead rows are `unknown`. They are not reported as zero liquidity. `simulated_executable_qty` is blank when unknown, including stale quotes that still show displayed size.
- Receipt time is never invented. A null `received_utc` is quarantined and cannot update the receipt-time book.
- Complete snapshots replace both sides. They are not merged with the previous book.
- Delta, diff, and incremental rows are not applied. A delta with no prior snapshot is `delta_without_baseline`. A delta after a snapshot breaks the book (`unsupported_delta`, or `broken_sequence` when continuity cannot be shown). Only a later complete snapshot with a strictly newer exchange timestamp resumes the book.
- Crossed books (best YES bid + best NO bid > 1), malformed levels, non-string decimals, naive timestamps, and conflicting duplicate snapshots are rejected.
- Asks are the opposite side's bids complemented to $1 (`ask = 1 - opposite_bid`). Bids are hit directly for sells. Buy limits are ceilings. Sell limits are floors. An omitted limit walks every displayed price; it is not treated as unknown.
- Prices must be in (0, 1). Quantities must be positive. Decimal arithmetic is used; JSON numbers are rejected.
- The exact expiry instant is included. Anything after expiry is `eval_after_expiry` or `observation_exchange_after_expiry` and is not a fill.
- Same-expiry strikes are counted together. Coverage does not mean those strikes can be filled independently.
- Freshness default is 5 seconds. Receipt replay stales on receipt age. The exchange-clock file stales on exchange age and is not authoritative. Look-ahead rows blank the simulated quantity.
- Parquet is not parsed. See OPTIONAL_PARQUET.md.
- Chosen break policy (open to the receiving team): a crossed, malformed, conflicting, or delta event invalidates the previous book until a newer snapshot. The alternative is to ignore the bad record and keep the last good book.
