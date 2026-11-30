#!/usr/bin/env bash
# Dual-audience theater flow driven entirely through the CLI in separate
# processes, so persistence and the booth's receipt boundary are genuinely
# exercised.  Proves: same public wording both groups; a rehearsal-exclusive
# role name that never reaches the public version; qualified 序言 anchors; a
# local withdrawal that does not spread; independently verifiable tickets; and
# a booth that only opens releases it actually received.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

ROOT="${1:-$REPO/theater-cli-run}"
rm -rf "$ROOT"
mkdir -p "$ROOT"

CE="python3 -m collab_editor"
NAME='CANARY-R0LE-CLI-77：林小满'

$CE theater-init --root "$ROOT/t" \
  --anchor "序言:public:开场：潮水退回桥下。" \
  --anchor "序言:rehearsal:排练序言：角色甲登场。" \
  --anchor "正文:public:第一幕：她走进来。" >/dev/null

# Shared wording both groups receive.
$CE theater-change --root "$ROOT/t" --anchor "public:正文" \
  --removed "她走进来。" --inserted "现在开场。" --target public >/dev/null

# Rehearsal-exclusive role identity.
$CE theater-role --root "$ROOT/t" --anchor "rehearsal:序言" \
  --name "$NAME" --removed "角色甲" >/dev/null

# Public dispatcher applies then locally withdraws a shared change.
EV=$($CE theater-change --root "$ROOT/t" --anchor "public:序言" \
  --removed "潮水退回桥下。" --inserted "潮水漫过桥下。" --target public \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
$CE theater-withdraw --root "$ROOT/t" --event "$EV" --target public >/dev/null

# Public text must never carry the role name; rehearsal text must.
$CE theater-text --root "$ROOT/t" --target public >"$ROOT/public.txt"
$CE theater-text --root "$ROOT/t" --target rehearsal >"$ROOT/rehearsal.txt"
python3 - "$ROOT" "$NAME" <<'PY'
import sys
from pathlib import Path
root = Path(sys.argv[1]); name = sys.argv[2]
pub = (root / "public.txt").read_text()
reh = (root / "rehearsal.txt").read_text()
assert name not in pub, pub
assert name in reh, reh
assert "现在开场。" in pub and "现在开场。" in reh
assert "潮水退回桥下。" in pub          # withdrawal reverted only the public copy
assert "潮水漫过桥下。" not in pub
assert "潮水漫过桥下。" in reh          # not spread to rehearsal
PY

# Tickets are independently verifiable.
$CE theater-ticket --root "$ROOT/t" --target public --out "$ROOT/public-ticket.json" >/dev/null
$CE theater-ticket --root "$ROOT/t" --target rehearsal --out "$ROOT/reh-ticket.json" >/dev/null
$CE theater-verify --ticket "$ROOT/public-ticket.json" >/dev/null
$CE theater-verify --ticket "$ROOT/reh-ticket.json" >/dev/null
python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
pub = json.loads((root / "public-ticket.json").read_text())
assert "rehearsal:" not in json.dumps(pub, ensure_ascii=False)
assert pub["consecutive_ids"] == [f"T-PUB-{i:04d}" for i in range(1, len(pub["events"]) + 1)]
PY

# The two schemes agree on playable text, but resumption cost differs.
$CE theater-schemes --root "$ROOT/t" >"$ROOT/schemes.json"
python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
s = json.loads((Path(sys.argv[1]) / "schemes.json").read_text())
assert s["schemes_agree"]["public"] and s["schemes_agree"]["rehearsal"], s
assert s["cost"]["scheme_b_costs_more_to_resume"], s["cost"]
PY

# Release + booth: only received releases can be programmed and recited.
REL=$($CE theater-release --root "$ROOT/t" --target public --label "公开首演切点" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["release_id"])')
$CE booth-init --root "$ROOT/booth" --name "公开朗诵台" >/dev/null
$CE booth-receive --root "$ROOT/booth" --theater "$ROOT/t" --release "$REL" >/dev/null
$CE booth-program --root "$ROOT/booth" --name "晚间场" --release "$REL" >/dev/null
$CE booth-recite --root "$ROOT/booth" --program "晚间场" >"$ROOT/recite.json"
python3 - "$ROOT" "$NAME" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1]); name = sys.argv[2]
rec = json.loads((root / "recite.json").read_text())
assert rec["verified"], rec
assert name not in rec["playable_text"]
assert rec["playable_text"] == (root / "public.txt").read_text().rstrip("\n")
PY

# Hand over both groups' daily directories, then audit the public one.
$CE theater-handover --root "$ROOT/t" >/dev/null
$CE theater-audit --root "$ROOT/t" --canary "$NAME" >"$ROOT/audit.json"
python3 - "$ROOT" "$NAME" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1]); name = sys.argv[2]
audit = json.loads((root / "audit.json").read_text())
assert audit["clean"], audit
pub_dir = root / "t" / "public"
assert name not in (pub_dir / "public.txt").read_text()
assert "rehearsal:" not in (pub_dir / "doc.json").read_text()
reh_dir = root / "t" / "rehearsal"
assert name in (reh_dir / "public.txt").read_text()
print(f"Theater CLI scenario passed: {root}")
PY
