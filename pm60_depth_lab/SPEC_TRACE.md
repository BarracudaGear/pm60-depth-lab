# Spec trace (synthetic round)

| requirement | where |
| --- | --- |
| full / partial / zero / unknown | `engine.py` status; `test_statuses_are_explicit_and_unknown_is_not_zero` |
| no invented receipt times | null `received_utc` quarantined; `test_missing_receipt_is_quarantined_and_not_invented` |
| no look-ahead | receipt filter `received_utc <= eval`; `test_late_receipt_does_not_change_plus_1s` |
| quote stamped early, delivered late | acceptance snapshot 2; `SYNTH-LATE-20261229` |
| insufficient size | acceptance 10 and 50; sell and mirror partials |
| inverted YES/NO | complement, not the raw bid; `test_inverted_yes_no_arithmetic` |
| cross-strike isolation | `SYNTH-STRIKE-A/B`; coverage warning |
| delta without baseline | `SYNTH-DELTA` at +1s; later fresh snapshot resumes |
| exact expiry boundary | delay landing on expiry is included; +1 microsecond exchange stamp is not |
| five and ten contract outputs | `sample_output/acceptance_replay.json` |
| exchange clock separate | `fills_exchange_diagnostic.csv`, `authoritative=false` |

No real sample was verified, so there is no vendor parser and `real_samples` is empty.
