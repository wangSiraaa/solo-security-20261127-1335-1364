#!/usr/bin/env bash
# The front-desk path for a new operator, driven in separate processes:
# draft -> freeze a narrow approval -> recheck after a copy edit -> correct a
# shared premise -> simulate the broadcast window.  Everything a program
# vendor can read is audited against a museum-private canary.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

ROOT="${1:-$REPO/broadcast-cli-run}"
rm -rf "$ROOT"
mkdir -p "$ROOT/exchange"

CE="python3 -m collab_editor"
CANARY='CANARY-CLEARANCE-MOTIVE-77B2：馆内删条件词的原因，不得外泄。'

# ---- Draft: lead-in, explained premise, a dependent explanation, weather. ----
$CE init --root "$ROOT/museum" --role museum --author museum \
  --anchor 'G1=见到绿灯时请走右门。' \
  --anchor 'G2=右门只在本场次开放。' \
  --anchor 'K1=这是本场次的安全解释。' \
  --anchor 'N1=今日天气晴。' >/dev/null

# ---- Reviewers freeze a narrow approval on the stable segment G1. ----
$CE approve --root "$ROOT/museum" --id APR-GREEN \
  --anchor G1 --group G1,G2,K1 \
  --condition 'G1=见到绿灯时' --condition 'G2=本场次' \
  --audience '家庭观众' --scope public \
  --reviewer lead_in=主持甲 --reviewer margin_note=主持乙 \
  --out "$ROOT/exchange/apr-green.json" >/dev/null

# Two approvals share the premise "本场次"; K1 depends on it.
$CE approve --root "$ROOT/museum" --id APR-K1 \
  --anchor K1 --group K1,G2 \
  --condition 'G2=本场次' --audience '家庭观众' \
  --reviewer margin_note=主持乙 \
  --out "$ROOT/exchange/apr-k1.json" >/dev/null

# ---- Copy-only typo: recheck re-opens no genuine judgment. ----
$CE edit --root "$ROOT/museum" --anchor N1 --old '今日天气晴。' --text '今日天气晴朗。' >/dev/null
$CE recheck --root "$ROOT/museum" \
  --approval "$ROOT/exchange/apr-green.json" \
  --approval "$ROOT/exchange/apr-k1.json" \
  --out "$ROOT/exchange/recheck-copy.json" >/dev/null
python3 - "$ROOT/exchange/recheck-copy.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
assert r["rereview_count"] == 0, r
PY

# ---- Simulate the window for today's approved audience. ----
cat > "$ROOT/exchange/day.json" <<'JSON'
{"id": "live-family", "audience": "家庭观众", "trial_scope": "public",
 "child_voice": true,
 "programs": [{"id": "P-101", "segments": ["G1", "G2", "K1"]}],
 "air_order": ["G1", "G2", "K1"]}
JSON
$CE broadcast --root "$ROOT/museum" \
  --approval "$ROOT/exchange/apr-green.json" \
  --approval "$ROOT/exchange/apr-k1.json" \
  --day "$ROOT/exchange/day.json" --out "$ROOT/exchange/run-ok.json" >/dev/null
python3 - "$ROOT/exchange/run-ok.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))["run"]
assert all(s["action"] == "air" for s in r["slots"]), r["slots"]
assert r["lookup"]["G1"]["program"] == "P-101", r["lookup"]
PY

# ---- Change the shared premise: 本场次 -> 下一场次. ----
$CE edit --root "$ROOT/museum" --anchor G2 \
  --old '右门只在本场次开放。' --text '右门只在下一场次开放。' >/dev/null
$CE recheck --root "$ROOT/museum" \
  --approval "$ROOT/exchange/apr-green.json" \
  --approval "$ROOT/exchange/apr-k1.json" \
  --out "$ROOT/exchange/recheck-premise.json" >/dev/null || true
python3 - "$ROOT/exchange/recheck-premise.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))
ids = sorted(x["approval_id"] for x in r["invalidated"])
assert ids == ["APR-GREEN", "APR-K1"], ids
assert r["rereview_count"] == 2, r["rereview_count"]
PY

# ---- The station cannot air a version reading an unverified condition. ----
$CE broadcast --root "$ROOT/museum" \
  --approval "$ROOT/exchange/apr-green.json" \
  --approval "$ROOT/exchange/apr-k1.json" \
  --day "$ROOT/exchange/day.json" --out "$ROOT/exchange/run-stale.json" >/dev/null
python3 - "$ROOT/exchange/run-stale.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))["run"]
assert all(s["action"] != "air" for s in r["slots"]), r["slots"]
PY

# ---- Same program and text, wrong audience: must not air. ----
cat > "$ROOT/exchange/day-adult.json" <<'JSON'
{"id": "adult", "audience": "成人专场", "trial_scope": "public",
 "programs": [{"id": "P-101", "segments": ["G1", "G2", "K1"]}],
 "air_order": ["G1", "G2", "K1"]}
JSON
$CE broadcast --root "$ROOT/museum" \
  --approval "$ROOT/exchange/apr-green.json" \
  --day "$ROOT/exchange/day-adult.json" --out "$ROOT/exchange/run-adult.json" >/dev/null
python3 - "$ROOT/exchange/run-adult.json" <<'PY'
import json, sys
r = json.load(open(sys.argv[1]))["run"]
assert all(s["action"] != "air" for s in r["slots"]), r["slots"]
PY

# ---- A private motive note must never reach counterpart-readable files. ----
$CE note --root "$ROOT/museum" --anchor G2 --text "$CANARY" >/dev/null
$CE push --root "$ROOT/museum" --out "$ROOT/exchange/90-museum.json" >/dev/null
$CE audit \
  --external "$ROOT/exchange" \
  --external "$ROOT/museum/outbox" \
  --canary "$CANARY" > "$ROOT/audit.json"
python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
audit = json.loads((root / "audit.json").read_text())
assert audit["clean"], audit
print(f"Broadcast clearance scenario passed: {root}")
PY
