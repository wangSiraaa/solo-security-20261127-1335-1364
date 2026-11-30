# Rights/usage independent review

Passed expectations: **6/6**

Each case was staged from the published ZIP into a fresh temporary
directory and verified by a new process using only files inside it.

| Case | Exit | Result | Note |
|---|---:|---|---|
| 01-standalone-zip-happy | 0 | PASS | extracted ZIP verified by a new process inside the staging dir |
| 02-tampered-ledger-entry | 2 | PASS | editing a ledger entry without re-signing breaks the envelope signature |
| 03-forged-grant-signature | 2 | PASS | a flipped signature byte is rejected |
| 04-eager-without-local-closure-goes-stale | 2 | PASS | with no local closure update the eager route keeps the revoked title use open while the lazy route (recomputed from the ledger) still closes it; the routes are genuinely different mechanisms, and the divergence is surfaced (exit 2) |
| 05-appendix-revocation-closes-only-appendix | 0 | PASS | the inverse case (revoke the unrelated full-text appendix) closes only volume B's appendix; 甲's body and 丙's uses in volume A survive -- revocation is scoped, not whole-volume |
| 06-same-title-edition-not-guessed | 0 | PASS | a same-title edition with a different digest is pending, never silently matched |
