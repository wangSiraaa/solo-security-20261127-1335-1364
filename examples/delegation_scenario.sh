#!/usr/bin/env bash
# Delegated half-sentence edit, driven through the CLI in separate processes so
# persistence and the verification gate are genuinely exercised.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

ROOT="${1:-$REPO/delegation-run}"
rm -rf "$ROOT"
mkdir -p "$ROOT/exchange"

PAGE='开灯关灯'
CANARY='DELEGATION-CLI-CANARY-77：馆内另半句旁注。'
CE="python3 -m collab_editor"

# Two byte-identical anchors; "开灯" appears on both.
$CE init --root "$ROOT/room" --role museum --author museum \
  --anchor "A1=$PAGE" --anchor "A2=$PAGE" >/dev/null

# Clerk opens the shift (opened page + staff schedule + shift-end clock).
$CE shift-open --root "$ROOT/room" --opened-page "blank-page-caselog" \
  --schedule '[{"author":"jiang","until":"2099-01-01T12:00:00+00:00"}]' \
  --shift-end "2099-01-01T18:00:00+00:00" >/dev/null

# Museum-private note on the FIRST half; it must never leave.
$CE note --root "$ROOT/room" --anchor A1 --text "$CANARY" >/dev/null

# Hand out the sample, then issue the permit against that exact sent sample.
$CE deliver --from "$ROOT/room" --to "$ROOT/jiang" \
  --packet "$ROOT/exchange/00-sample.json" >/dev/null
$CE permit-issue --root "$ROOT/room" --delegate jiang --anchor A2 --start 0 --end 2 \
  --base-sample "$ROOT/exchange/00-sample.json" > "$ROOT/permit.json"

# The delegate workspace speaks as jiang.
python3 - "$ROOT/jiang/collab.json" <<'PY'
import json, sys
p = sys.argv[1]
c = json.load(open(p)); c["author"] = "jiang"; json.dump(c, open(p, "w"), ensure_ascii=False, indent=2)
PY
$CE permit-accept --root "$ROOT/jiang" --permit "$ROOT/permit.json" >/dev/null

# Legal: change "开灯" -> "亮灯" inside the approved half on the second anchor.
$CE delegated-edit --root "$ROOT/jiang" --permit-id PMT-0001 --old "开灯" --text "亮灯" >/dev/null

# Illegal: reaching the other half is refused at the delegate's own desk.
if $CE delegated-edit --root "$ROOT/jiang" --permit-id PMT-0001 --old "关" --text "灭" >/dev/null 2>&1; then
  echo "FAIL: delegate escaped the approved half" >&2; exit 1
fi

$CE delegated-push --root "$ROOT/jiang" --permit-id PMT-0001 \
  --out "$ROOT/exchange/10-return.json" >/dev/null

# Not live until the desk verifies.
grep -q "$PAGE" "$ROOT/room/public.txt"
$CE verify-return --root "$ROOT/room" --packet "$ROOT/exchange/10-return.json" > "$ROOT/verdict.json"

python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
v = json.loads((root / "verdict.json").read_text())
assert v["status"] == "applied", v
anchors = {a["id"]: a["text"] for a in json.loads((root / "room/doc.json").read_text())["anchors"]}
assert anchors["A1"] == "开灯关灯", anchors   # first "开灯" untouched
assert anchors["A2"] == "亮灯关灯", anchors   # second "开灯" changed in place
print("Delegated return landed on the second phrase only.")
PY

# Privacy: the delegate side and every exchange file are clean.
$CE audit --external "$ROOT/jiang" --external "$ROOT/exchange" \
  --external "$ROOT/room/outbox" --canary "$CANARY" > "$ROOT/audit.json"

python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
audit = json.loads((root / "audit.json").read_text())
assert audit["clean"], audit
print(f"Delegation CLI scenario passed: {root}")
PY
