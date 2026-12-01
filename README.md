# PlateDoc — 画册来源凭单的发行制样与证据复核

A self-contained, dependency-free toolkit for a fictional teaching-plate studio
(教学纹样发行社). It provides **two local entry points** matching the brief:

| Entry point | Role | File |
|---|---|---|
| **发行制样** (issuance / sample production) | publisher issues signed editions and prints plates | `issued.py` |
| **证据复核** (evidence review) | commissioned inspector attributes loose pieces / reprints | `verify.py` |
| **匿名售票席** (pre-class claim desk) | anonymous passes claim fixed pieces before class | `ticket_desk.py` |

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

# full end-to-end demo (issuance → framer → review → adversarial → reissue)
python3 run_scenario.py

# pre-class anonymous claim demo (A⊕B exclusion, C neutral, delivery gate,
# policy revision, both coordination strategies, two-terminal cross-check)
python3 ticket_desk.py --issuance out/issuance --out out/claims

# self-checking test suite
python3 test_platedoc.py        # includes the claim subsystem (test_claims.py)
python3 test_claims.py          # claim subsystem alone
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

## Pre-class claims (课前领件 / 匿名售票席)

`ticket_desk.py` layers an **anonymous claim desk** over the same signed
manifest + public spec. A visitor holds an *anonymous pass* (random handle +
readable eligibility + a claim ledger; no real identity is stored). The plate
is cut into canonical **claim regions** (`platedoc/regions.py`):

| Region | Location (original px) | Role |
|---|---|---|
| `A` | mark-rich area | restricted pair side |
| `B` | mark-rich area | restricted pair side |
| `C` | protected colour patch | neutral (always claimable) |

The region of a received piece is recovered **by canonical original range**,
using the same rotation / integer-zoom-invariant verifier — so a piece viewed on
another machine, after a page reload, or turned by a right angle resolves to the
*same* claim (`platedoc/claims.py`).

Guarantees exercised by the demo and `test_claims.py`:

* **A ⊕ B pre-class, C neutral** — one pass cannot hold both A and B before
  class; C is always claimable. At class the pair is revealed together.
* **Idempotent on the canonical region** — re-claiming elsewhere / reloaded /
  rotated allocates nothing new and never revokes an unrelated neutral C.
* **Delivery gate** — a claim only counts after its small image was truly sent
  (`confirm_delivery`); an undisplayed page can never be passed off as seen.
* **Policy revision** — the publisher may reclassify (e.g. C → new B) with
  `claims.reclassify`; historical deliveries are re-evaluated by the canonical
  original region they actually cover, first-accepted-wins, so an A-holder can
  no longer read a piece now genuinely covering B, while a fresh eligible
  holder can.
* **Class closure** — after the class closes, even a valid delivered claim is
  refused.
* **Only the holder reads their own delivered piece**, addressed by pass id.

Two coordination strategies (`platedoc/coordination.py`):

1. **Scope lock** — after issue, lock a still-redeemable pre-class scope keyed
   by the first claimed block; retain the authorization *version* and the
   endpoints *awaiting reconnection*; every re-send must continue the same
   confirmation action (same lock id + non-stale version) or is refused.
2. **Two-terminal commit** — each terminal submits *source* + a *delivery
   promise*; the desk records which regions the same pass already sent and, on
   simultaneous conflicting requests, coordinates which of the two real
   deliveries goes through. An audit reports per terminal what was *delivered*
   vs *still an attempt*.

Out-of-band **view material** (`coordination.build_view_material`) bundles the
proved edition, the canonical range, the measured rotation and the
policy-constrained labels into an Ed25519-signed blob a terminal can verify
**offline** (`verify_view_material`) and cross-check against the public geometry
(`verify_material_consistency`).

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
  regions.py     canonical claim regions + rotation-invariant identification
  claims.py      anonymous passes, claim ledger, policy revision, class state
  coordination.py  signed view material + scope lock + two-terminal commit
issued.py        ← 发行制样 entry point
verify.py        ← 证据复核 entry point
ticket_desk.py   ← 课前领件 / anonymous claim desk entry point
framer.py          装帧师 helper (cuts pieces + swap sheet)
run_scenario.py    full demonstrator
test_platedoc.py   test suite (24 checks + claim subsystem)
test_claims.py     pre-class claim / ticket test suite
spec_default.json / spec_reissue.json   publication specs
```
