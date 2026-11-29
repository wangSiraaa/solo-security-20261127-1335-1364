# Weekly per-visitor recheck (both routes)

Overall: **PASS**

Each request is one visitor's scope. Both routes answer the same request;
they must agree, and must match the one sound disposition.

| Case | Return | Expected | Commitment-reuse | Secret-shard | Agree | Sound |
|---|---|---|---|---|---|---|
| CASE-A-2026-0001 | R-0001 | recorded | recorded | recorded | True | True |
| CASE-B-2026-0002 | R-0002 | recorded | recorded | recorded | True | True |
| CASE-C-2026-0003 | R-0003 | recorded | recorded | recorded | True | True |
| CASE-F-2026-0005 | R-0005 | omission-supplement | omission-supplement | omission-supplement | True | True |
| CASE-D-2026-0042 | — | not-recorded | not-recorded | not-recorded | True | True |

## Privacy scope

- Per-visitor public dispositions: 5
- Cross-visitor key/name/title leaks: 0

## Retiring a receiving station

- Retired station: `station-am-2026`
- Successor custodian: `trusted-seat-2026`
- Escrowed keys: 2
- Prior arrangement for R-0001 still resolves: True

Contributor R-0001's key (sealed at AM) remains reachable through the successor's escrowed shard after AM is retired.
