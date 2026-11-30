#!/usr/bin/env bash
# Consent-excerpt scenario driven through the CLI in separate processes.
# Exercises one already-published excerpt and one contact-only unpublished draft,
# under both consent policies, plus the tamper trap.
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO"

ROOT="${1:-$REPO/consent-run}"
rm -rf "$ROOT"
mkdir -p "$ROOT/exchange"

FULL='北窗可留半扇，值夜人从楼后进'
SEGMENT='北窗可留半扇'
PREPARED='今夜北窗可留半扇。'
TAINTED='今夜北窗须留半扇。'
CANARY='CONSENT-CLI-CANARY：旁注其余部分不得外泄。'

CE="python3 -m collab_editor"

# Museum page: frame N1 starts with a placeholder line.
$CE init --root "$ROOT/museum" --role museum --author museum \
  --anchor "N1=待定台词。" --anchor "N2=另一句底稿。"

# --- Frozen policy: signature freezes a minimal excerpt + deadline. ---
$CE note --root "$ROOT/museum" --anchor N1 --text "$FULL" >"$ROOT/note-1.json"
NOTE1=$(python3 -c "import json;print(json.load(open('$ROOT/note-1.json'))['id'])")
$CE note --root "$ROOT/museum" --anchor N1 --text "$CANARY" >/dev/null

# Printing desk prepares its public line inside its own frame.
$CE edit --root "$ROOT/museum" --anchor N1 --old '待定台词。' --text "$PREPARED" >/dev/null

$CE consent --root "$ROOT/museum" --note "$NOTE1" --segment "$SEGMENT" \
  --frame F1 --session S-A --attribution '值班人' --attribution-mode suffix \
  --deadline '2030-01-01T00:00:00+00:00' --policy frozen >"$ROOT/consent-frozen.json"
CF=$(python3 -c "import json;print(json.load(open('$ROOT/consent-frozen.json'))['consent_id'])")

# Mint the frozen excerpt artifact and a real outgoing packet that authorizes it.
$CE excerpt --root "$ROOT/museum" --consent "$CF" --for-delivery \
  --out "$ROOT/excerpt-frozen.json" >/dev/null
$CE push --root "$ROOT/museum" --peer coop --out "$ROOT/exchange/frozen-packet.json" >/dev/null

# The real outgoing packet carries only the approved segment, never neighbours.
python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
packet = (root / "exchange/frozen-packet.json").read_text()
assert "值夜人" not in packet, "neighbour leaked into packet"
assert "CONSENT-CLI-CANARY" not in packet, "unauthorized footnote leaked into packet"
excerpt = json.loads((root / "excerpt-frozen.json").read_text())
assert excerpt["segment"] == "北窗可留半扇", excerpt
assert "值夜人" not in json.dumps(excerpt, ensure_ascii=False)
PY

# Print the already-published excerpt.
$CE print --root "$ROOT/museum" --consent "$CF" \
  --excerpt "$ROOT/excerpt-frozen.json" --packet "$ROOT/exchange/frozen-packet.json" \
  --frame F1 --anchor N1 --session S-A >"$ROOT/receipt-frozen.json"

python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
receipt = json.loads((root / "receipt-frozen.json").read_text())
assert receipt["printed_text"] == "北窗可留半扇（值班人）", receipt["printed_text"]
public = (root / "museum/public.txt").read_text()
assert "北窗可留半扇" in public
assert "值夜人从楼后进" not in public
private = json.loads((root / "museum/private/private.json").read_text())
assert private["annotations"][0]["text"] == "北窗可留半扇，值夜人从楼后进"
PY

# Trap: admin swaps the prepared half to 北窗须留半扇; consent still says 可.
CURRENT=$(python3 -c "import json;print(next(a['text'] for a in json.load(open('$ROOT/museum/doc.json'))['anchors'] if a['id']=='N1'))")
$CE edit --root "$ROOT/museum" --anchor N1 --old "$CURRENT" --text "今夜北窗须留半扇（值班人）。" >/dev/null
if $CE print --root "$ROOT/museum" --consent "$CF" \
     --excerpt "$ROOT/excerpt-frozen.json" --packet "$ROOT/exchange/frozen-packet.json" \
     --frame F1 --anchor N1 --session S-A >"$ROOT/trap.json" 2>"$ROOT/trap.err"; then
  echo "ERROR: tampered prepared half was printed" >&2; exit 1
fi
# "仍用原摘件": restore the prepared half and reprint with the original excerpt.
$CE edit --root "$ROOT/museum" --anchor N1 --old "今夜北窗须留半扇（值班人）。" --text "$CURRENT" >/dev/null
$CE print --root "$ROOT/museum" --consent "$CF" \
  --excerpt "$ROOT/excerpt-frozen.json" --packet "$ROOT/exchange/frozen-packet.json" \
  --frame F1 --anchor N1 --session S-A >"$ROOT/receipt-frozen-2.json"

# --- Reissue policy: a second, contact-only (unpublished) draft. ---
# Its frame line stays a placeholder, so the approved segment cannot appear
# publicly until a real print grant happens.  Here only contact is established.
$CE note --root "$ROOT/museum" --anchor N2 --text '灯下可留半盏，诵经人自侧门入' >"$ROOT/note-2.json"
NOTE2=$(python3 -c "import json;print(json.load(open('$ROOT/note-2.json'))['id'])")
$CE consent --root "$ROOT/museum" --note "$NOTE2" --segment '灯下可留半盏' \
  --frame F2 --session S-B --policy reissue >"$ROOT/consent-reissue.json"
CR=$(python3 -c "import json;print(json.load(open('$ROOT/consent-reissue.json'))['consent_id'])")

# Each real grant re-mints a narrow certificate; old evidence stays accessible.
$CE excerpt --root "$ROOT/museum" --consent "$CR" --for-delivery \
  --out "$ROOT/excerpt-reissue-1.json" >/dev/null
$CE excerpt --root "$ROOT/museum" --consent "$CR" --for-delivery \
  --out "$ROOT/excerpt-reissue-2.json" >/dev/null
$CE push --root "$ROOT/museum" --peer coop --out "$ROOT/exchange/reissue-packet.json" >/dev/null

python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
a = json.loads((root / "excerpt-reissue-1.json").read_text())
b = json.loads((root / "excerpt-reissue-2.json").read_text())
assert a["excerpt_id"] != b["excerpt_id"], "reissue should mint a new id"
assert a["segment"] == b["segment"] == "灯下可留半盏"
private = json.loads((root / "museum/private/private.json").read_text())
record = next(r for r in private["consents"].values() if r["policy"] == "reissue")
assert record["source_snapshot"]["text"] == "灯下可留半盏，诵经人自侧门入"
assert record["reissues"]
PY

# Unpublished draft stays unpublished: there is subsequent contact but no print.
python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
private = json.loads((root / "museum/private/private.json").read_text())
record = next(r for r in private["consents"].values() if r["policy"] == "reissue")
assert record["printed"] == [], "contact-only draft must not be marked printed"
public = (root / "museum/public.txt").read_text()
assert "灯下可留半盏" not in public, "unpublished draft leaked into public text"
# Revocation of a contact-only (never printed) consent is refused.
PY

# Privacy audit over every counterpart-readable location.
$CE audit \
  --external "$ROOT/museum/outbox" \
  --external "$ROOT/museum/reports" \
  --external "$ROOT/exchange" \
  --canary "$CANARY" >"$ROOT/audit.json"

python3 - "$ROOT" <<'PY'
import json, sys
from pathlib import Path
root = Path(sys.argv[1])
audit = json.loads((root / "audit.json").read_text())
assert audit["clean"], audit
print(f"Consent scenario passed: {root}")
PY
