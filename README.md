# PlateDoc — 画册来源凭单的发行制样与证据复核

A self-contained, dependency-free toolkit for a fictional teaching-plate studio
(教学纹样发行社). It provides **two local entry points** matching the brief:

| Entry point | Role | File |
|---|---|---|
| **发行制样** (issuance / sample production) | publisher issues signed editions and prints plates | `issued.py` |
| **证据复核** (evidence review) | commissioned inspector attributes loose pieces / reprints | `verify.py` |
| **课堂台** (classroom / student query) | evaluates a colour-discrimination session, issues or blocks | `classroom.py` |

An additional helper, `framer.py`, plays the **装帧师** (framer) who cuts pieces
with an ordinary image tool and assembles a *swap sheet* (换页清单).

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

# 4) 辨色课门: the classroom issues, blocks, or asks for remediation
python3 classroom.py show   --issuance out/issuance --pair pair_r0_top
python3 classroom.py query  --state out/class/state.json --student S001
python3 classroom.py teacher --state out/class/state.json

# full end-to-end demo (issuance → framer → review → adversarial → reissue)
python3 run_scenario.py

# self-checking test suite
python3 test_platedoc.py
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

## Colour-discrimination gate (辨色课门)

Edition attribution answers *which edition*. The colour-discrimination gate
answers a separate classroom question: **on the actual projector, can the
student still separate the two grey cells of a teaching pair — and may we
issue the exercise, or must the teacher remediate?**

Two facts are kept apart, as the brief demands:

* **contour / outline** (轮廓) — the shape of a teaching patch. The same
  outline recurs in adjacent class prints, but *the same outline does NOT imply
  the same sample colour*. A pair is therefore identified by its colour/grey
  relation, never by outline. Each pair also names the **adjacent candidate
  window** that shares the outline but not the colour.
* **sample colour relation** (样色) — the two cells' grey levels; this is what
  must survive projection.

### Publisher side (`issued.py`)

`issued.py` derives, **from the signed original geometry and the existing cut
pieces' ORIGINAL coordinates** (pass `--issuance-cut-ledger` to cross-check),
every true pair and writes:

* `discrimination_certificate.json` — per pair: true cell rects, legal sample
  rects, canonical grey levels (Rec. 601), required order, minimum displayed
  gap, adjacent candidate windows, and **per approved viewing config the
  order-preservation + difference bounds** (保序 / 差值界限). It also proves,
  against the actual plate, that each pair's sample rects really hold its
  canonical colours.
* `discrimination_reference.json` + `.sig` — the publisher-signed precise
  reference values (a withdrawn cell is *not* shipped).

Real projectors are non-linear, so a config carries an explicit measured
`display_map` (canonical grey → displayed grey); the registered class projector
drives a canonical 151/155 pair to **70/100** (gap 30, order kept), while a
crush profile drives it to **80/80** (blocked). The issuer self-checks that
every pair passes on the approved plain config and is blocked by the crush
profile.

### Classroom side (`classroom.py`)

Two methods, both returning either a qualified positive task (`issued`) or a
teacher-checkable remediation status (`blocked`):

* **Method 1 — issuance-time bounds.** Usable *only* if an on-site survey
  proves the calibration config truly covers the test region **and** the
  current session state (same session / device / version). A non-covering or
  stale survey blocks.
* **Method 2 — signed reference + ONE valid actual read.** Compared on the
  mathematical relation; guarantees only this device for this session. The
  read's nonce is bound to its session/device, so the same record **cannot be
  replayed for a different showing**.

Both methods **block** a pair squeezed to the same grey, block a reversed
order, block a withdrawn reference cell, and refuse a passing measurement
taken from the **wrong (adjacent) window**. The ticket ledger **preserves a
positive ticket** (正单) when a later bad substitute is refused, and records
the refusal. The student query (`classroom.py query`) returns *that student's
actual approved courseware for that session* — never merely the issuance list;
the teacher query lists remediation statuses.

See `run_scenario.py` step 8 for the full demonstrable flow.

## Reissue (只改保护范围)

Change **only** the protected scope/values in a spec and re-issue. The layout
and mark scheme are unchanged; the new print holds only the new fixed values
(with zero old-colour residue). See `spec_reissue.json` and
`run_scenario.py` steps 6–7.

```bash
python3 issued.py --out out/reissue --spec spec_reissue.json --editions 0,1,2,3
```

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
  colorgate.py   colour-discrimination pairs, bounds, 2-method gate, tickets
  layout.py      mark lattice registry + signed manifest (+ signed ref bundle)
  issue.py       stamp marks, persist approved plates
  verifylib.py   analysis engine (attribution / localisation / anti-guess)
  transforms.py  crop / 90° rotate / nearest-neighbour scale / bit merge
  iohelp.py      JSON/dir helpers + protected-colour guard
issued.py        ← 发行制样 entry point
verify.py        ← 证据复核 entry point
classroom.py     ← 课堂台 / student-query entry point (colour gate)
framer.py          装帧师 helper (cuts pieces + swap sheet)
run_scenario.py    full demonstrator
test_platedoc.py   test suite
spec_default.json / spec_reissue.json   publication specs
```
