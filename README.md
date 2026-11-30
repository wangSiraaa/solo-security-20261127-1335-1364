# PlateDoc — 画册来源凭单的发行制样与证据复核

A self-contained, dependency-free toolkit for a fictional teaching-plate studio
(教学纹样发行社). It provides **two local entry points** matching the brief:

| Entry point | Role | File |
|---|---|---|
| **发行制样** (issuance / sample production) | publisher issues signed editions and prints plates | `issued.py` |
| **证据复核** (evidence review) | commissioned inspector attributes loose pieces / reprints | `verify.py` |

An additional helper, `framer.py`, plays the **装帧师** (framer) who cuts pieces
with an ordinary image tool and assembles a *swap sheet* (换页清单).

A second, self-contained subsystem (same style, same coding, no new deps) adds
the **classroom symbol+warning delivery** flow: a blue colour-discrimination
*symbol figure* must reach a student **together with** its authorised warning
note at first glance. See [Lesson delivery](#lesson-delivery-symbol-figure--warning-note)
below.

Everything is pure Python 3 standard library (a hand-written PNG codec and a
hand-written Ed25519). No numpy/Pillow/OpenCV needed. Outputs are plain
8-bit RGB PNGs (chunks `IHDR/IDAT/IEND` only) that open in ImageMagick, GIMP,
libpng, browsers, etc.

## Quick start

```bash
# 1) 发行制样: issue a run (signed manifest + plate PNGs)
python3 issued.py --out out/issuance --editions 0,1,2,3,4,5

# 2) 装帧师: cut two pieces from two different editions into one swap sheet
python3 framer.py --issuance out/issuance --out out/swap

# 3) 证据复核: attribute / localise / ask-for-another-sample, reprint
python3 verify.py --issuance out/issuance \
                  --sheet out/swap/swap_sheet.json \
                  --out out/review --reprint

# full end-to-end demo (issuance → framer → review → adversarial → reissue)
python3 run_scenario.py

# self-checking test suite
python3 test_platedoc.py
```

### Lesson delivery (symbol figure + warning note)

```bash
# sign the publication order + build one teaching artifact at 4 cols x 12 rows
python3 lesson_issue.py --out out/lesson_issue --editions 0 \
                        --columns 4 --rows 12
# offline evidence review (works from the artifact alone)
python3 lesson_verify.py --artifact out/lesson_issue/artifact

# full classroom narrative demo (claim / old-note refusal / 3-col spill /
# legal re-layout gate / hand-drawn symbol / dual window / locked block /
# separate pieces / engineer duty)
python3 lesson_run.py

# self-checking test suite for this subsystem
python3 test_lesson.py
```

## What the publisher publishes

```
out/issuance/
  layout_spec.json         public geometry (no secrets)
  edition_manifest.json    per-edition tile maps (mark positions)
  edition_manifest.sig     Ed25519 signature over canonical manifest JSON
  publisher_pubkey.hex     publisher public key
  plates/plate_c{c}_e{e}.png   approved-edition plates (plain RGB PNG)
  plates/plates.sha256     hashes of approved plates
  SAMPLE_INSTRUCTIONS.txt  where an inspector may cut (public text, NOT in PNG)
  ISSUE_REPORT.json        summary + checks
```

A verifier needs only **(a) the public layout spec** and **(b) the signed
edition manifest** — exactly the brief's "公开版式说明与发行方签过的版次清单".

## Design

### Edition marks that survive rotation, scaling and colour merging

Each edition plants small square marks. A mark is an **8×8 grid of 4-px cells**
= one 32-px block, with three distinct corner **anchors**:

```
red(0,0)  ....  green(7,0)
   |   data cells  |
blue(0,7)  ....  light(7,7)
```

* The three anchor colours are far apart (L∞ ≥ 128), so **low-bit colour
  merging down to 2 bits/channel** cannot collapse them (1 bit is below the
  information floor and is documented as out of tolerance).
* The red→green and red→blue vectors, divided by 7 cells, form an **oriented
  cell basis**. A right-angle rotation rotates both vectors by the same rigid
  matrix; an integer nearest-neighbour zoom scales both by the same integer.
  So sampling cell *(i,j)* at `red + i·ex + j·ey` in *piece* pixels recovers
  the payload **whatever the rotation or integer scale** — no need to know the
  transform beforehand.
* Payload: `comp(4) | edition(6) | tile_index(12) | crc16(16)` (38 bits in 60
  data cells). The CRC-16 rejects damaged/merged reads, so the verifier never
  reports a corrupted mark as valid.

### Repeated patterns across editions

A *composition* (comp 0/1/2) has **fixed geometry and palette**; every edition
of that composition is **pixel-identical except for its marks**. This is the
"同一构图在各版反复出现 / 重复纹样" case: *the artwork cannot name an edition —
only a readable mark can.* Edition mark positions use a 3×3 lattice-phase
scheme, so editions of one composition have **pairwise-disjoint mark blocks**,
which lets a protected/ambiguous piece point at exactly which block to cut next.

### Protected colour-discrimination regions ("不能标的位置")

Some rectangles are fixed colour-teaching patches (subtle adjacent pairs). Their
values are **supplied by the publication spec** (`spec_default.json`) and must
never change within a run. Marks are **never placed on or next to** them, and
the protected colours are kept far (> tolerance) from every mark colour so a
protected pixel cannot be misread as an anchor or data cell.

### Localisation

From the decoded marks' block registry positions, an affine map
`original = A·piece + b` is fitted (A inverts both the rotation and the integer
zoom). It locates the whole piece's rectangle in the original plate to
**pixel accuracy** (verified 0-px error across all transforms in the tests).
For a protected piece (no marks allowed) the composition is fixed from the
palette and the approximate protected rectangle is reported from the public
geometry.

### Honest conclusions

The verifier's verdicts are:

* `attributed` — exactly one signed edition is proved by CRC-valid marks; it
  reports the edition and the original range, and (with `--reprint`) re-prints
  the clear illustration **from that edition's original plate** (pixel-exact).
* `undecidable` — no readable mark; it **does not** pick "the most similar"
  edition. It reports the composition (if fixable), an approximate range (for
  protected pieces), and **which block(s) to cut** to resolve the edition.
* `ambiguous_multiple_editions` — marks from two editions in one piece; request
  a clean sample.

## Reissue (只改保护范围)

Change **only** the protected scope/values in a spec and re-issue. The layout
and mark scheme are unchanged; the new print holds only the new fixed values
(with zero old-colour residue). See `spec_reissue.json` and
`run_scenario.py` steps 6–7.

```bash
python3 issued.py --out out/reissue --spec spec_reissue.json --editions 0,1,2,3
```

## Lesson delivery (symbol figure + warning note)

A fictional chemistry lesson uses a blue colour-discrimination **symbol figure**
whose two teal cells are only a few levels apart. Beside it must sit a warning
note — *do not confuse the readings* (不要混同读数) — because a reader who
ignores it will merge the readings. The note may **wrap** onto more lines and may
**move** to another position, but the student must see figure **and** note
*together* at first glance. The governing rule:

> If the warning spills off the page, **do not deliver — even if the figure is
> perfectly clear.** Delivery must wait for a legal re-layout that *actually*
> succeeds, and the lesson must not be reported as already taught in the
> meantime.

### The signed publication order (本次出版单)

`symbol.py` builds and Ed25519-signs a **publication order** binding, per
edition: the symbol figure, its **authorised warning text**, and the
**use-image region** (a cut that shows the blue patch *and* a complete edition
mark). Which note goes with which figure is looked up **this time** from the
order — never carried over from a previous lesson. An old-version *near-synonym*
note (`混同` → `混淆`) is a **different binding** and is refused.

### A self-contained teaching artifact (可交教学件)

`lesson.py` builds an artifact a receiver can check **offline from one complete
page** (no trip to the print room):

* **Version binding** — the figure's edition is recovered from the edition marks
  in the **real pixels** of the figure crop (rotation / integer zoom / multi-page
  cutting included), and the note must equal the order's note.
* **Co-visible range** — proven from the **page pixels** themselves. A warning
  can be detected on its page by an 8×8 bit-stamp derived from the exact note
  text; the figure by its thumbnail. If they are not on one page, the artifact
  is **not deliverable**.
* The artifact embeds the signed order + signature, so an offline verifier needs
  nothing else. Passing the record *now in force* (`--in-force-order`) makes a
  changed record reject the artifact.

### Classroom terminal, claims, and the re-layout gate

The **terminal** owns the viewport (number of columns), rotation keys (which
swap the visible columns/rows) and the **roster**. A registered student claims a
lesson **by lesson number**; the **client delivers by the actual screen's
visible range**. If the base layout spills:

* it renders the honest base (page 1 shows **only the figure**, the note spills
  to page 2) and is **not deliverable**;
* only a **publisher-approved legal re-layout** (re-position or integer-zoom
  shrink) may be applied, and it is delivered **only** once that re-layout
  actually makes figure+note co-visible on one page;
* if no legal re-layout fits the screen, the claim stays `pending_relayout` and
  the lesson is **never** marked taught.

Later, when the student reopens the lesson sheet, `retrieve` returns **exactly**
the artifact that was issued — even if the publication record changed since.

### Locked block vs separate pieces

* **Locked block** — the publisher locks note+figure into **one block**; on the
  client the *whole block* must fall inside the actual screen (`fits_screen`).
* **Separate pieces** — preserve each **original piece** *and* the in-edition
  relationship, and record the local layout so the client can do a legal
  re-layout. Before printing, `verify_combo` checks **every real piece** plus the
  **current co-visible range**.

### Hand-drawn symbol, dual window, and duty

* A newly **hand-drawn** blue symbol is ingested with its note; it has no edition
  mark, so its binding is by the **exact artwork hash** recorded in the signed
  order (a receiver recomputes the hash; a tampered drawing fails).
* A **dual-window** lesson has one lesson number, claims the figure by lesson
  number, and each window's note must be co-visible in its own window.
* The classroom's allowed zoom and figure+warning set equal the terminal's; the
  **engineer** names who bears the **version** vs **visibility** duty for a
  shrink/wrap (`engineer_duty_report`).

## Framing assumptions / limits

* Transform tolerance: rotations {0,90,180,270}°, integer zoom {1×,2×,3×},
  colour merge to ≥ 2 bits/channel. Non-integer scaling, arbitrary angles or
  lossy formats are **out of scope** (documented, not silently assumed).
* A piece must show at least one *complete* mark (all three anchor corners) to
  be attributable. A rectangle that only clips half a mark is correctly treated
  as insufficient, not guessed.
* The demo plate is 1248×992 px; editions are generated deterministically from a
  fixed publisher seed, so re-runs are reproducible.

## Files

```
platedoc/
  pngcodec.py    dependency-free PNG read/write (all colour types, Adam7)
  ed25519.py     pure-Python Ed25519 (RFC 8032), self-tested
  common.py      mark palette, CRC-16, colour pool
  mark.py        38-bit payload codec + tile rendering
  detect.py      anchor detection, rotation/scale-invariant sampling, affine
  content.py     plate compositions + protected colour patches
  layout.py      mark lattice registry + signed manifest
  issue.py       stamp marks, persist approved plates
  verifylib.py   analysis engine (attribution / localisation / anti-guess)
  transforms.py  crop / 90° rotate / nearest-neighbour scale / bit merge
  iohelp.py      JSON/dir helpers + protected-colour guard
  symbol.py      signed publication order: figure + authorised note + region
  lesson.py      classroom delivery: layout/co-visibility, artifacts,
                 roster/claims, legal re-layout gate, locked/separate, duty
issued.py        ← 发行制样 entry point
verify.py        ← 证据复核 entry point
framer.py          装帧师 helper (cuts pieces + swap sheet)
run_scenario.py    full demonstrator
test_platedoc.py   test suite (24 checks)
spec_default.json / spec_reissue.json   publication specs
lesson_issue.py    ← 发行制样 entry point (symbol+warning artifacts)
lesson_verify.py   ← 证据复核 entry point (offline artifact review)
lesson_run.py      classroom narrative demonstrator
test_lesson.py     lesson-delivery test suite (45 checks)
spec_lesson.json   lesson delivery spec (viewport / re-layout / duty)
```
