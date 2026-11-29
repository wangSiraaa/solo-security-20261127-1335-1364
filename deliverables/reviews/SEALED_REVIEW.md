# Sealed intake / unsealing — external local-process review

Passed expectations: **9/9**

Each case was staged from a published ZIP into a fresh temporary directory and
verified by a new Python process using only files inside that staging directory.
The originally published front page was staged separately and passed via --page.

| Case | Exit | Expected | Break | Result |
|---|---:|---:|---|---|
| s01-public-intake-sealed | 0 | 0 |  | PASS |
| s02-public-intake-plaintext | 0 | 0 |  | PASS |
| s03-unseal-authorized-v1 | 0 | 0 |  | PASS |
| s04-unseal-authorized-plaintext | 0 | 0 |  | PASS |
| s05-backup-print-no-opening | 2 | 2 | opening | PASS |
| s06-backup-print-no-carrier | 2 | 2 | carrier-witness | PASS |
| s07-carrier-resealed-v2 | 2 | 2 | carrier-witness | PASS |
| s08-v2-bytes-v1-opening | 2 | 2 | opening | PASS |
| s09-page-swapped-vs-initial | 2 | 2 | public-page | PASS |

## Summaries

### s01-public-intake-sealed

- expectation: passed
- verifier: VERIFIED: public front page exposes a witnessed arrival date and an independent contest number with an opaque commitment, and no manuscript-selecting material.

### s02-public-intake-plaintext

- expectation: passed
- verifier: VERIFIED: public front page exposes a witnessed arrival date and an independent contest number with an opaque commitment, and no manuscript-selecting material.

### s03-unseal-authorized-v1

- expectation: passed
- verifier: VERIFIED: authorized opening binds the released bytes and the exact witnessed carrier to the originally published commitment and roster.

### s04-unseal-authorized-plaintext

- expectation: passed
- verifier: VERIFIED: authorized opening binds the released bytes and the exact witnessed carrier to the originally published commitment and roster.

### s05-backup-print-no-opening

- expectation: passed
- verifier: NOT VERIFIED (1 failure(s)); first break: opening.

### s06-backup-print-no-carrier

- expectation: passed
- verifier: NOT VERIFIED (1 failure(s)); first break: carrier-witness.

### s07-carrier-resealed-v2

- expectation: passed
- verifier: NOT VERIFIED (1 failure(s)); first break: carrier-witness.

### s08-v2-bytes-v1-opening

- expectation: passed
- verifier: NOT VERIFIED (1 failure(s)); first break: opening.

### s09-page-swapped-vs-initial

- expectation: passed
- verifier: NOT VERIFIED (2 failure(s)); first break: public-page.

