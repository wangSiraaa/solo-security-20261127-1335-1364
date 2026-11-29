# Scoped trust-correction flow

Overall: **PASS**

All runs used only published ZIPs and signed gazettes staged into a fresh temporary directory. Each on-site run re-verified every old record page.

## Pre-trip registration (one review the day before)

- material form completed: **review-basis-detail**

| Material form | Survives gazette A-6 | Survives gazette B-9 | Both |
|---|---|---|---|
| raw-copies | PASS | PASS | PASS |
| review-basis-detail | PASS | PASS | PASS |

Chosen: **review-basis-detail** — Only one set can be reviewed the day before the trip; the signed basis detail is the fixed package shipped, and it is accepted by the receiving policy alongside raw historical copies.

## Three on-site checks the next afternoon (same fixed package)

| Check | Correction(s) | Signatures rechecked | Struck | Retained | Verdict |
|---|---|---:|---|---|---|
| check-1-A6 | GAZ-2026-0901-A6: seat station-a-2023 interval 2025-06-06..2025-06-06 struck 1 basis/bases; other dates/seats unchanged | 3 | ['station-a-2023@2025-06-06'] | ['station-b-2023@2025-06-09'] | PASS |
| check-2-B9 | GAZ-2026-0902-B9: seat station-b-2023 interval 2025-06-09..2025-06-09 struck 1 basis/bases; other dates/seats unchanged | 3 | ['station-b-2023@2025-06-09'] | ['station-a-2023@2025-06-06'] | PASS |
| check-3-A6-and-B9 | GAZ-2026-0901-A6: seat station-a-2023 interval 2025-06-06..2025-06-06 struck 1 basis/bases; other dates/seats unchanged, GAZ-2026-0902-B9: seat station-b-2023 interval 2025-06-09..2025-06-09 struck 1 basis/bases; other dates/seats unchanged | 3 | ['station-a-2023@2025-06-06', 'station-b-2023@2025-06-09'] | [] | FAIL |

## Decision

- complete before departure: **review-basis-detail**
- A single fixed package must survive two plausible future gazette versions; the review seat can only re-examine one set the day before, so we ship its signed source-by-source detail (which names A-6 and B-9). Raw historical copies are also accepted but were not the one set reviewed in time.

- device: For every arriving gazette the device re-verifies every old record page signature, then applies the correction ONLY to its (seat, work-date interval). It never voids all receipts of an institution by name, and sources that derive from the same struck basis collapse into one basis.
