# Register-seal external review

Passed expectations: **12/12**

Each bundle was staged from a published ZIP into a fresh temp dir and verified
by a new process using only files inside that staging dir.

| Case | Exit | Decision | Failures | Result |
|---|---:|---|---|---|
| reg-01-pending-incomplete | 0 | pending | — | PASS |
| reg-02-not-recorded-deed | 0 | not-recorded | — | PASS |
| reg-03-omission-supplement | 0 | omission-supplement | — | PASS |
| reg-04-recorded-commitment | 0 | recorded | — | PASS |
| reg-05-omission-shard-route | 0 | omission-supplement | — | PASS |
| reg-05b-recorded-shard-route | 0 | recorded | — | PASS |
| reg-06-tamper-case-swap | 2 | omission-supplement | disposition-case-binding | PASS |
| reg-07-tamper-deed-over-receipt | 2 | omission-supplement | disposition-unsound, supplement-queue-missing | PASS |
| reg-08-tamper-late-recheck | 2 | pending | disposition-unsound, late-note-cannot-attest | PASS |
| reg-09-tamper-flipped-seal | 2 | None | signature-invalid | PASS |
| reg-10-tamper-dropped-entry | 2 | None | supersession-drops-entry | PASS |
| reg-11-tamper-scoped-forge | 2 | None | scoped-proof-invalid | PASS |

## Summaries

- **reg-01-pending-incomplete**: SOUND: register evidence verifies and the sound disposition is 'pending'.
- **reg-02-not-recorded-deed**: SOUND: register evidence verifies and the sound disposition is 'not-recorded'.
- **reg-03-omission-supplement**: SOUND: register evidence verifies and the sound disposition is 'omission-supplement'.
- **reg-04-recorded-commitment**: SOUND: register evidence verifies and the sound disposition is 'recorded'.
- **reg-05-omission-shard-route**: SOUND: register evidence verifies and the sound disposition is 'omission-supplement'.
- **reg-05b-recorded-shard-route**: SOUND: register evidence verifies and the sound disposition is 'recorded'.
- **reg-06-tamper-case-swap**: UNSOUND: omission-supplement — refusing the requested deed/supplement.
- **reg-07-tamper-deed-over-receipt**: UNSOUND: omission-supplement — refusing the requested deed/supplement.
- **reg-08-tamper-late-recheck**: UNSOUND: pending — refusing the requested deed/supplement.
- **reg-09-tamper-flipped-seal**: UNSOUND: evidence — refusing the requested deed/supplement.
- **reg-10-tamper-dropped-entry**: UNSOUND: evidence — refusing the requested deed/supplement.
- **reg-11-tamper-scoped-forge**: UNSOUND: evidence — refusing the requested deed/supplement.
