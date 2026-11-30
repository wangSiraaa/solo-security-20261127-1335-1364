# Admission mutation sequence

Overall: **PASS**

All operations ran in a fresh temporary lab using published ZIPs only.

| Step | Result | Exit | Failures | Summary |
|---|---|---:|---|---|
| 1-baseline-happy | PASS | 0 |  | VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events. |
| 2-edit-decision-no-resign | PASS | 2 | signature-invalid, seat-decision-digest-mismatch | NOT VERIFIED (2 failure(s)); first: signature-invalid. |
| 3-honest-resigned-second-seat | PASS | 2 | multiple-seats | NOT VERIFIED (1 failure(s)); first: multiple-seats. |
| 4-swap-slip-digest-cross-binding | PASS | 2 | seat-decision-digest-mismatch | NOT VERIFIED (1 failure(s)); first: seat-decision-digest-mismatch. |
