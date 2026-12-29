# Optional Parquet dependency

This tool does not read Parquet. The verified input contract for this round is JSONL
complete snapshots plus a JSONL decision file. No vendor file was available to verify
a Parquet layout, so none is parsed.

If a later sample is actually Parquet, convert it offline to the JSONL contract and
replay that file. An optional converter may use `pyarrow` (or `pandas` with `pyarrow`);
do not add it to the default environment. Passing a `.parquet` path to the CLI exits
with code 3 and does not import a Parquet library.

Suggested columns after conversion (decimal values as strings, timestamps timezone-aware):

- ticker
- expiry_utc
- exchange_utc
- received_utc (null stays null — never invent a receipt time)
- sequence (null if the feed has none)
- update_type (`snapshot` only; delta rows are rejected)
- yes_bids / no_bids as JSON arrays of [price_dollars, quantity]
