# Preservation / single-page restoration review

Passed expectations: **9/9**

Each case was staged from a published ZIP into a fresh temporary directory and
verified by a new Python process using only files inside that staging directory.

| Case | Exit | Expected | Result | Break / layer |
|---|---:|---:|---|---|
| r01-restore-single-page-ok | 0 | 0 | PASS EXPECTATION | all layers pass |
| r02-basis-switched-to-yi-b2 | 2 | 2 | PASS EXPECTATION | issuance-spare-basis |
| r03-on-site-spare-withdrawn | 2 | 2 | PASS EXPECTATION | on-site-spare-stock |
| r04-reflowed-page-as-old-edition | 2 | 2 | PASS EXPECTATION | segment-register |
| r05-unentrusted-spare | 2 | 2 | PASS EXPECTATION | repair-record |
| r06-stale-set-after-rotation | 2 | 2 | PASS EXPECTATION | repair-record |
| r07-whole-item-receipt-only | 2 | 2 | PASS EXPECTATION | segment-register |
| r08-collection-two-repairs-ok | 0 | 0 | PASS EXPECTATION | all layers pass |
| r09-collection-stale-second-repair | 2 | 2 | PASS EXPECTATION | repair-record-2 |

## Verifier summaries

### r01-restore-single-page-ok

- expectation: passed
- summary: RESTORED: delivered bytes match the sealed whole item and the sealed per-page provenance; every repair used an entrusted, on-rack spare at its current authorised locator; and a physical retrieval reassembled to the original-edition digest.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), repair repair-record (authorised spare + current locator), retrieval retrieval-record

### r02-basis-switched-to-yi-b2

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at issuance-spare-basis. Still valid: 4 proof fragment(s) retained.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), repair repair-record (authorised spare + current locator), retrieval retrieval-record

### r03-on-site-spare-withdrawn

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at on-site-spare-stock. Still valid: 3 proof fragment(s) retained.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), retrieval retrieval-record

### r04-reflowed-page-as-old-edition

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at segment-register. Still valid: 2 proof fragment(s) retained.
- retained: repair repair-record (authorised spare + current locator), retrieval retrieval-record

### r05-unentrusted-spare

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at repair-record. Still valid: 3 proof fragment(s) retained.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), retrieval retrieval-record

### r06-stale-set-after-rotation

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at repair-record. Still valid: 3 proof fragment(s) retained.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), retrieval retrieval-record

### r07-whole-item-receipt-only

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at segment-register. Still valid: 1 proof fragment(s) retained.
- retained: whole-item existence (receipt + reconstructed bytes)

### r08-collection-two-repairs-ok

- expectation: passed
- summary: RESTORED: delivered bytes match the sealed whole item and the sealed per-page provenance; every repair used an entrusted, on-rack spare at its current authorised locator; and a physical retrieval reassembled to the original-edition digest.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), repair repair-record (authorised spare + current locator), repair repair-record-2 (authorised spare + current locator), retrieval retrieval-record-1, retrieval retrieval-record-2, retrieval retrieval-record-3

### r09-collection-stale-second-repair

- expectation: passed
- summary: NOT RESTORED: the display case may not be labelled as the deposited edition; first break at repair-record-2. Still valid: 6 proof fragment(s) retained.
- retained: whole-item existence (receipt + reconstructed bytes), sealed per-page provenance (segment register), repair repair-record (authorised spare + current locator), retrieval retrieval-record-1, retrieval retrieval-record-2, retrieval retrieval-record-3
