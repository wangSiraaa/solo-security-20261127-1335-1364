# PlateDoc — 画册来源凭单的发行制样与证据复核

A self-contained, dependency-free toolkit for a fictional teaching-plate studio
(教学纹样发行社). It provides **three local entry points**:

| Entry point | Role | File |
|---|---|---|
| **发行制样** (issuance / sample production) | publisher issues signed editions, prints plates, and registers permitted use | `issued.py` |
| **证据复核** (evidence review) | commissioned inspector attributes loose pieces / reprints | `verify.py` |
| **现场确认** (on-site confirmation) | classroom installer confirms experiment orders from live evidence | `field.py` |

An additional helper, `framer.py`, plays the **装帧师** (framer) who cuts pieces
with an ordinary image tool and assembles a *swap sheet* (换页清单).

Everything is pure Python 3 standard library (a hand-written PNG codec and a
hand-written Ed25519). No numpy/Pillow/OpenCV needed. Outputs are plain
8-bit RGB PNGs (chunks `IHDR/IDAT/IEND` only) that open in ImageMagick, GIMP,
libpng, browsers, etc.

## Quick start

```bash
# 1) 发行制样: issue a run (signed manifest + plates + usage registration)
python3 issued.py --out out/issuance --editions 0,1,2,3,4,5

# 2) 装帧师: cut two pieces from two different editions into one swap sheet
python3 framer.py --issuance out/issuance --out out/swap

# 3) 证据复核: attribute / localise / ask-for-another-sample, reprint
python3 verify.py --issuance out/issuance \
                  --sheet out/swap/swap_sheet.json \
                  --out out/review --reprint

# 4) 现场确认: confirm an experiment order at the bench
python3 field.py --issuance out/issuance --bench bench.json \
                 --order order.json --field field.png --out out/session

# full end-to-end demo (issuance → framer → review → adversarial → reissue)
python3 run_scenario.py

# bench acceptance demo (正反面 / 测区 / 课时回单, 16 beats)
python3 run_bench.py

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
  usage_registration.json  permitted face / zone orientations / face evidence
  usage_registration.sig   Ed25519 signature, bound to the manifest hash
  SAMPLE_INSTRUCTIONS.txt  where an inspector may cut (public text, NOT in PNG)
  ISSUE_REPORT.json        summary + checks
```

A verifier needs only **(a) the public layout spec** and **(b) the signed
edition manifest** — exactly the brief's "公开版式说明与发行方签过的版次清单".
A bench needs the **signed usage registration** of every run it may see.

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

## Bench use of transparent sheets (现场确认)

The plates are transparent-backed practice sheets: a flippable fixture
(可翻转夹具) accepts them **either face up**, and the design's left/right
column pair is exactly mirror-identical (左右两列镜像相同).  The second column
from the binding edge (装订边) is the blue *measurement* zone; its mirror
twin is observation-only.  Edition marks are deliberately **dihedral
invariant**: a photo of the back, even turned a right angle, still reads the
edition (背面照片再转个直角仍可能读出版次) — but reading the edition right
does **not** mean the head is connected right (版次认对却不等于测量头接对).

### What the station registers after truly signing a layout

`issued.py` now also emits a signed `usage_registration.json` (Ed25519,
bound to the manifest hash) recording, per issued layout:

* **允许从哪一面使用** — `allowed_face`: `front` | `back`
  (`--face`, or `"usage": {"allowed_face": ...}` in the spec);
* **各测区在原片的朝向** — the zone plan: each zone's rect, column from the
  binding edge, and its local frame/handedness in the original plate
  (mirror twins have handedness −1);
* **供现场确认正反面的依据** — face evidence: registered orientation-witness
  sites (scheme A, planted in the modifiable edge band 准改边), the
  protected-patch chirality reference (read-only use of the 辨色块), and the
  binding-clip reading convention (scheme B).

The protected colour-discrimination patches are never modified
(不得改动原有辨色块 — guarded by tests).

### What the installer proves (and what he may not use)

The classroom installer knows only today's bench, which hole holds the
measurement head, the course bookings and the occupied positions.  An
experiment order (实验开单) is confirmed only from **live pixel evidence**:

* the field image must be a live *partial* view — an old whole plate is
  refused (不得以旧整版替现场图);
* the edition must verify against a signed manifest **and** a signed usage
  registration the bench holds — a visually similar reissue (视图相似) that
  only permits the back face cannot run under the old permission;
* the face comes from the affine handedness of the decoded marks
  (sign det A), cross-checked by registered witnesses / protected-patch
  chirality / the binding clip — the publication's left/right notes or the
  photo's own labels never testify on their own
  (版面公布的左右关系或照片自身的标识不能独自替现场使用作证);
* the measured seat must match the registered fixture seat (≤ 2 px), and
  the head's fixture position, mapped through the *determined* face, must
  land in a `measure` zone — the mirror position is the observation zone
  and is refused (挡住误接);
* a crop with no decidable evidence gets an explicit supplementary
  observation request (明确的补观测请求: which mark blocks / witness sites /
  protected patches to cut next).

On success the installer signs a **class receipt (课时回单)** recording the
operable virtual measurement head (fixture → original coordinates) and the
original zone; `bench.run_measurement` then starts one synthetic
measurement on exactly that mapping.

### Two face-evidence schemes (定向见证)

* **Scheme A — resident edge witness.**  A small red/green/blue triangle
  (3-cell arms, so it never collides with the 7-cell edition marks) is
  planted in the modifiable edge band and registered per layout.  Later
  edge pieces are verified against the registered site **and** locked to
  the same sheet and the same installation (后来拍到的边件锁在同一片同一次安装):
  a different edition's witness, a shifted seat, or a stale installation id
  all refuse.
* **Scheme B — binding clip, no resident witness.**  At load time the
  dual-side-readable binding clip (双面可读的装订夹) and the plate
  registration independently provide this same original's front/back
  relation; the fixture's orientation and the clip's open/close state must
  be recorded and preserved (保住夹具的朝向和开合状态) — an open clip or a
  reading that contradicts the mark handedness refuses.

Both schemes feed the same verifiable front/back pieces; run the acceptance
with `python3 run_bench.py` (16 beats: front load + measurement, back-only
reissue refused, mirror position refused, rotated crop accepted,
observation request, edge lock, clip scheme, stale plate, occupied slot).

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
  layout.py      mark lattice registry + signed manifest
  issue.py       stamp marks (+ witnesses), persist approved plates
  verifylib.py   analysis engine (attribution / localisation / anti-guess)
  transforms.py  crop / 90° rotate / mirror / nearest-neighbour scale / bit merge
  zones.py       measurement-zone plan: binding edge, columns, mirror twins
  witness.py     orientation witnesses (定向见证): plant + chirality read
  faceproof.py   face from affine handedness / patch chirality / binding clip
  usereg.py      signed usage registration (允许面/测区朝向/正反依据)
  bench.py       installer confirmation, class receipt, synthetic measurement
  iohelp.py      JSON/dir helpers + protected-colour guard
issued.py        ← 发行制样 entry point
verify.py        ← 证据复核 entry point
field.py         ← 现场确认 entry point
framer.py          装帧师 helper (cuts pieces + swap sheet)
run_scenario.py    full demonstrator (issuance → review → reissue)
run_bench.py       bench acceptance demonstrator (16 beats)
test_platedoc.py   test suite (43 checks)
spec_default.json / spec_reissue.json   publication specs
```
