# pm60_depth_lab

Offline Python 3.10+ CLI that replays displayed YES/NO depth for a decision.
It does not connect to an exchange, download data, or send orders.

Authoritative output is receipt time: a snapshot counts only if `received_utc` is
already known at `decision_utc + delay`, and not after expiry. The exchange-clock
CSV is a bias check. It is not a fill.

## Status

| status | meaning |
| --- | --- |
| full | displayed size inside the limit covers the requested quantity |
| partial | some, but not all, of the requested quantity is inside the limit |
| zero | the book is fresh and nothing is inside the limit (or the side is empty) |
| unknown | stale, missing receipt, no snapshot yet, broken delta, malformed, crossed, after expiry, or look-ahead |

`simulated_executable_qty` is blank for `unknown`. Do not coerce that blank to 0.
Stale quotes still show displayed size so they are not mistaken for an empty book.

Decimal text strips trailing zeros (`0.60` prints as `0.6`). Values are exact `Decimal` quotients, not binary floats.
YES asks are `1 - NO bid`. NO asks are `1 - YES bid`. Sells hit that side's bids.
Buy limits are ceilings. Sell limits are floors. Nothing here is a guaranteed fill.

## Acceptance case

Ticker `SYNTH-ACCEPT-20261229`, decision `2026-12-29T12:00:00Z` buy YES, limit `$0.96`,
expiry `13:00Z`. First snapshot received `12:00:00.500Z`: YES bids `0.94 x 20`,
NO bids `0.05 x 3` and `0.04 x 5`. Those NO bids are YES asks at `0.95 x 3` and `0.96 x 5`.

- 5 contracts at +1s: `3 @ 0.95` + `2 @ 0.96`, VWAP `0.954` (full).
- 10 contracts at +1s: only 8 inside the limit, VWAP `0.95625` (partial).
- 1 contract at +1s: `0.95` (full). 50 contracts: same 8 as the 10-lot (partial).
- A second snapshot is stamped exchange `+0.8s` and received at `+2s` (NO bids `0.03 x 50`, ask `0.97`). It does not change +1s.
- At +3s the ask is `0.97`, so size inside `$0.96` is zero.
- With the default 5s freshness, +10s is `unknown` / `stale_quote` (receipt age 8s), not zero liquidity. The stale book still shows 50 displayed.

## Windows PowerShell

From this directory, with Python 3.10+ on `PATH` as `py` or `python`:

```powershell
$env:PYTHONPATH = "src"
py -3 -m unittest discover -s tests -v
py -3 -m pm60_depth_lab `
  --snapshots tests/fixtures/all_snapshots.jsonl `
  --decisions tests/fixtures/all_decisions.jsonl `
  --out sample_output `
  --freshness-seconds 5 `
  --quantities 1,5,10,50 `
  --delays 1,3,10
```

If `py` is not installed:

```powershell
$env:PYTHONPATH = "src"
python -m unittest discover -s tests -v
python -m pm60_depth_lab --snapshots tests/fixtures/all_snapshots.jsonl --decisions tests/fixtures/all_decisions.jsonl --out sample_output --freshness-seconds 5 --quantities 1,5,10,50 --delays 1,3,10
```

No `pip install` is required. Dependencies are the standard library.
`--freshness-seconds none` turns staleness off. A `.parquet` path exits 3.
See OPTIONAL_PARQUET.md and LIMITATIONS.md.

## Outputs

- `sample_output/fills_receipt.csv` — only file that may be authoritative
- `sample_output/fills_exchange_diagnostic.csv` — exchange clock, not a fill
- `sample_output/quarantine.csv` — bad, untimed, duplicate, and delta rows
- `sample_output/coverage.csv` — per-expiry strike coverage
- `sample_output/acceptance_replay.json` — the 1/5/10/50 acceptance grid
- `sample_output/PROVENANCE.json` — hashes and an explicit synthetic-only flag

Exit codes: `0` ran, `2` bad arguments or missing file, `3` Parquet refused.

## Open decision

After a crossed, malformed, conflicting, or unsupported delta event, this build
drops the previous book until a complete snapshot with a strictly newer exchange
timestamp arrives. Keeping the last good book instead is the alternative. See
LIMITATIONS.md.
