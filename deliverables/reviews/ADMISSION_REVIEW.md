# Event admission external review

Passed expectations: **18/18**

Each case was staged from a published admission ZIP into a fresh temporary
directory and verified by a new Python process using only the files inside
that staging directory. Both routes (A and B) are exercised, including
correctly-signed-but-invalid negatives that must be rejected.

| Case | Route | Exit | Expected | Result | Failure(s) |
|---|---|---:|---:|---|---|
| a01-happy-A | A | 0 | 0 | PASS EXPECTATION |  |
| a02-happy-B | B | 0 | 0 | PASS EXPECTATION |  |
| a03-duplicate-A | A | 0 | 0 | PASS EXPECTATION |  |
| a04-duplicate-B | B | 0 | 0 | PASS EXPECTATION |  |
| a05-category-closed-A | A | 0 | 0 | PASS EXPECTATION |  |
| a06-category-closed-B | B | 0 | 0 | PASS EXPECTATION |  |
| a07-swap-rejected-A | A | 0 | 0 | PASS EXPECTATION |  |
| a08-appeal-crossyear-A | A | 0 | 0 | PASS EXPECTATION |  |
| a09-appeal-crossyear-B | B | 0 | 0 | PASS EXPECTATION |  |
| a10-occupancy-break-B | B | 0 | 0 | PASS EXPECTATION |  |
| a11-withdrawal-A | A | 0 | 0 | PASS EXPECTATION |  |
| a12-withdrawal-B | B | 0 | 0 | PASS EXPECTATION |  |
| a90-negative-leak-handle | A | 2 | 2 | PASS EXPECTATION | private-handle-leak, qualification-extra-fields |
| a91-negative-extra-activity | A | 2 | 2 | PASS EXPECTATION | qualification-extra-fields |
| a92-negative-double-seat | A | 2 | 2 | PASS EXPECTATION | multiple-seats |
| a93-negative-closed-ticket | A | 2 | 2 | PASS EXPECTATION | closed-category-ticketed |
| a94-negative-decision-before-occupancy | A | 2 | 2 | PASS EXPECTATION | decision-before-occupancy |
| a95-negative-withdraw-after-ticket | A | 2 | 2 | PASS EXPECTATION | withdrawn-seat-ticketed |

## Summaries

### a01-happy-A

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a02-happy-B

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a03-duplicate-A

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a04-duplicate-B

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a05-category-closed-A

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a06-category-closed-B

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a07-swap-rejected-A

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a08-appeal-crossyear-A

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a09-appeal-crossyear-B

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a10-occupancy-break-B

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a11-withdrawal-A

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a12-withdrawal-B

- expectation: passed
- summary: VERIFIED: admission artifacts are signed by authorised desks; the event-limited qualification is grounded in a verified evidence bundle; one seat per exact version; re-issues and lost-receipt appeals fold to the existing seat; a closed category cannot be ticketed; and no stable registrant identifier links separate events.

### a90-negative-leak-handle

- expectation: passed
- summary: NOT VERIFIED (2 failure(s)); first: private-handle-leak.

### a91-negative-extra-activity

- expectation: passed
- summary: NOT VERIFIED (1 failure(s)); first: qualification-extra-fields.

### a92-negative-double-seat

- expectation: passed
- summary: NOT VERIFIED (1 failure(s)); first: multiple-seats.

### a93-negative-closed-ticket

- expectation: passed
- summary: NOT VERIFIED (1 failure(s)); first: closed-category-ticketed.

### a94-negative-decision-before-occupancy

- expectation: passed
- summary: NOT VERIFIED (1 failure(s)); first: decision-before-occupancy.

### a95-negative-withdraw-after-ticket

- expectation: passed
- summary: NOT VERIFIED (1 failure(s)); first: withdrawn-seat-ticketed.
