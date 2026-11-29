"""Locker-stop vocabulary, provenance, sealed orders, and the cabinet desk.

This module is deliberately separate from the duty-catalog machinery.  It
implements the locker-stop workflow from the exercise:

* an **issuing desk** pins the exact approved fact tables (``lockers`` and
  ``words``) that a shift actually ran under, interpret a short phrase such as
  "内侧" *at issuance time*, freeze the witnessed physical objects in scope, and
  seal an order carrying the interpretation and its validity boundary;
* a **cabinet-control desk** verifies the seal, resolves the frozen manifest
  against its own installed layout, checks the row really is controllable in
  the installed hardware, and only then stops the named row;
* an order that lacks verified semantics or cannot be proven in the installed
  layout is **preserved unchanged** and reported as a pending item.  It is
  never stopped on some other row merely because a number or label matches.

The implemented choice (the exercise asks for one) is the **witnessed physical
manifest** approach: the issuing desk freezes the object identities that were
seen in scope at signing time.  Execution is then proven by object provenance
in the receiving desk's own layout, so:

* restoring an old table until numbers again read ``N2`` proves nothing about
  the order's scope -- scope is the object manifest, not the row number;
* if the objects cannot be shown to have all moved together (e.g. to ``N7``),
  the order cannot auto-command that new row, and rows holding another
  business's objects are never stopped alongside it;
* the approved word table's validity interval gates *issuance*; a signed
  manifest still lets a desk execute even when the old word table fails to
  verify at handover.

The station may run only one desk convention per day; the issuing desk refuses
to seal a second convention for the same shift/day.  Original sealed orders are
archived byte-for-byte for later audit.
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from .canonical import sha256_bytes
from .protocol import build_artifact, seal_artifact, verify_artifact
from .receiver import _atomic_write_json, _load_json, utc_now
from .sealer import ReceiptError, TestSealer

STOP_SCHEMA = "duty-tape.stop-order/v1"
CONTROL_SCHEMA = "duty-tape.cabinet-control/v1"

# The exercise allows exactly one proving method per station-shift.  This
# implementation deploys the *witnessed physical-object manifest* method: the
# issuing desk freezes the object identities seen in scope, and the cabinet desk
# proves execution by object identity in its own installed layout.  The method
# needs no original word table at the repair station (branch 2 of the replay),
# and migration is honored only when the full manifest is provably in one row.
METHOD = "witnessed-object-manifest"

# Predefined desk conventions.  "old" is the museum's old register where
# "内侧" means the first row of the inner corridor; if row numbers later read
# N2 again that is coincidence, not proof of scope.  "new" gives the phrase a
# deliberately wider scope so tests can show two conventions disagree.
#
# ``rank`` is an ordered list of row groups from the inner side outwards.
PRESET_VOCABS: Dict[str, Dict[str, Any]] = {
    "old": {
        "convention": "museum-old-inner-corridor",
        "entries": {"内侧": {"scope": "ordinal", "from_end": "inner"}},
        "labels": ["N1", "N2", "N3", "N4", "N7"],
        "rank": [["N2", "N3"], ["N1"], ["N4", "N7"]],
        "sides": {"N1": "middle", "N2": "inner", "N3": "inner", "N4": "outer", "N7": "outer"},
    },
    "new": {
        "convention": "museum-new-explicit-rows",
        "entries": {"内侧": {"scope": "rows", "rows": ["N2", "N7"]}},
        "labels": ["N1", "N2", "N3", "N4", "N7"],
        "rank": [["N2", "N7"], ["N1"], ["N3", "N4"]],
        "sides": {"N1": "middle", "N2": "inner", "N3": "middle", "N4": "outer", "N7": "inner"},
    },
}


class StopError(ValueError):
    pass


# --------------------------------------------------------------------------
# word tables


def parse_words_body(body: str) -> Dict[str, Any]:
    """Parse the CSV body of a sealed ``words`` artifact.

    Columns: ``short_word,semantics[,convention,rank,labels]``.  ``semantics``
    is a JSON object.  ``rank`` (JSON list of groups, inner -> outer) and
    ``labels`` (JSON list, installation order) are optional metadata.
    """
    out: Dict[str, Any] = {"entries": {}, "rank": None, "labels": None, "convention": None}
    for row in csv.DictReader(io.StringIO(body)):
        word = (row.get("short_word") or "").strip()
        sem_s = (row.get("semantics") or "").strip()
        if not word or not sem_s:
            continue
        try:
            sem = json.loads(sem_s)
        except json.JSONDecodeError as e:
            raise StopError(f"bad semantics JSON for {word!r}: {e}") from e
        if not isinstance(sem, dict):
            raise StopError(f"semantics for {word!r} must be an object")
        out["entries"][word] = sem
        if row.get("rank"):
            out["rank"] = json.loads(row["rank"])
        if row.get("labels"):
            out["labels"] = json.loads(row["labels"])
        if row.get("convention"):
            out["convention"] = row["convention"].strip()
    return out


def preset_words_body(convention: str) -> str:
    if convention not in PRESET_VOCABS:
        raise StopError(f"unknown preset convention {convention!r}")
    p = PRESET_VOCABS[convention]
    rank_json = json.dumps(p["rank"], ensure_ascii=False, separators=(",", ":"))
    labels_json = json.dumps(p["labels"], ensure_ascii=False, separators=(",", ":"))
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(["short_word", "semantics", "convention", "rank", "labels"])
    for word, sem in p["entries"].items():
        writer.writerow(
            [
                word,
                json.dumps(sem, ensure_ascii=False, separators=(",", ":")),
                p["convention"],
                rank_json,
                labels_json,
            ]
        )
    return out.getvalue()


def preset_layout(convention: str) -> Tuple[List[Dict[str, Any]], List[List[str]]]:
    if convention not in PRESET_VOCABS:
        raise StopError(f"unknown preset convention {convention!r}")
    p = PRESET_VOCABS[convention]
    rows = [
        {"label": lab, "byte": i, "side": p["sides"].get(lab, "outer"), "controllable": True}
        for i, lab in enumerate(p["labels"])
    ]
    return rows, [list(g) for g in p["rank"]]


# --------------------------------------------------------------------------
# interpretation resolution (issuance-time)


def _flatten(rank: List[List[str]]) -> List[str]:
    out: List[str] = []
    for group in rank:
        out.extend(group)
    return out


def resolve_meaning(meaning: Dict[str, Any], layout: Dict[str, Any]) -> List[str]:
    """Turn an abstract interpretation into row labels using one layout.

    Only the meaning fixed at issuance and the layout handed in are used.  No
    word table is consulted here.
    """
    if not isinstance(meaning, dict):
        raise StopError("interpretation must be an object")
    scope = meaning.get("scope")
    row_labels = list(layout.get("rows", {}).keys())
    rank = [list(g) for g in layout.get("rank", [])]
    ordered = _flatten(rank) or row_labels
    so = -1 if int(layout.get("side_order", 1)) < 0 else 1

    if scope == "rows":
        names = meaning.get("rows") or meaning.get("row_labels") or []
        if not names:
            raise StopError("scope 'rows' needs 'rows'")
        missing = [n for n in names if n not in layout.get("rows", {})]
        if missing:
            raise StopError(f"layout has no named row(s) {missing}")
        targets = list(names)
    elif scope == "ordinal":
        from_end = meaning.get("from_end")
        if from_end not in ("inner", "outer"):
            raise StopError("scope 'ordinal' needs from_end inner/outer")
        seq = ordered if so > 0 else list(reversed(ordered))
        targets = [seq[0] if from_end == "inner" else seq[-1]]
    elif scope == "rank":
        corridor = meaning.get("corridor")
        which = meaning.get("rank")
        idx = {"inner": 0, "middle": 1, "outer": 2}.get(corridor)
        if idx is None or idx >= len(rank):
            raise StopError(f"layout cannot represent corridor {corridor!r}")
        group = rank[idx]
        if not group:
            raise StopError(f"corridor {corridor!r} has no rows")
        if which == "inner":
            targets = list(group)
        elif which == "outer":
            targets = list(group)
        elif which == "first":
            targets = [group[0]]
        elif which == "last":
            targets = [group[-1]]
        else:
            raise StopError(f"unknown rank {which!r}")
    elif scope == "identity":
        targets = list(meaning.get("row_labels") or [])
        if not targets:
            raise StopError("scope 'identity' needs row_labels")
        missing = [n for n in targets if n not in layout.get("rows", {})]
        if missing:
            raise StopError(f"layout has no named row(s) {missing}")
    else:
        raise StopError(f"unknown interpretation scope {scope!r}")

    seen: List[str] = []
    for t in targets:
        if t not in seen:
            seen.append(t)
    if not seen:
        raise StopError("interpretation resolved to no rows")
    return seen


# --------------------------------------------------------------------------
# cabinet-control desk


class CabinetDesk:
    """Local cabinet-control desk with an installed layout and row controls.

    The desk's behavior is simulated locally with named row status; nothing here
    drives real hardware.  All state is plain JSON under ``root/<desk>/``.
    """

    LAYOUT_SCHEMA = "duty-tape.cabinet-layout/v1"

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        desk: str = "cabinet",
        sealer: TestSealer | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root) / desk
        self.desk = desk
        self.clock = clock
        self.sealer = sealer or TestSealer()
        self.root.mkdir(parents=True, exist_ok=True)
        self._archive_dir = self.root / "archive"
        self._archive_dir.mkdir(exist_ok=True)
        self._layout_path = self.root / "layout.json"
        self._status_path = self.root / "status.json"
        self._pending_path = self.root / "pending.json"
        self._receipts_path = self.root / "receipts.jsonl"
        if not self._status_path.exists():
            _atomic_write_json(self._status_path, {})
        if not self._pending_path.exists():
            _atomic_write_json(self._pending_path, {})
        if not self._receipts_path.exists():
            self._receipts_path.touch()

    # ---------------------------------------------------------- layout / rows

    def install_layout(
        self,
        rows: Sequence[Dict[str, Any]],
        *,
        rank: Sequence[Sequence[str]] = (),
        side_order: int = 1,
        at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Persist the desk's actual installed row layout.

        Row fields: ``label``, ``byte``, ``side`` (inner/outer/middle),
        ``controllable``, ``supports`` (businesses whose control port exists in
        this row; omitted means all) and ``objects`` (a list of
        ``{"id", "business"?}`` physically present in the row).  Objects are the
        provenance anchors: execution proves the old manifest lives in exactly
        one controllable, contract-supporting row.
        """
        if not rows:
            raise StopError("layout needs at least one row")
        row_map: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            label = str(r["label"])
            if label in row_map:
                raise StopError(f"duplicate row label {label!r}")
            if r.get("side") not in ("inner", "outer", "middle"):
                raise StopError(f"row {label!r} needs side inner/outer/middle")
            objects = []
            for o in r.get("objects", []) or []:
                if isinstance(o, str):
                    objects.append({"id": o})
                elif isinstance(o, dict) and o.get("id"):
                    objects.append({"id": str(o["id"]), "business": o.get("business")})
                else:
                    raise StopError(f"row {label!r} has an object without an id")
            supports = r.get("supports")
            if supports is not None:
                if not isinstance(supports, (list, tuple, set)):
                    raise StopError(f"row {label!r} supports must be a list")
                supports = [str(x) for x in supports]
            row_map[label] = {
                "label": label,
                "byte": int(r.get("byte", len(row_map))),
                "side": r["side"],
                "controllable": bool(r.get("controllable", True)),
                "supports": supports,
                "objects": objects,
            }
        layout = {
            "schema": self.LAYOUT_SCHEMA,
            "installed_at": at or self.clock(),
            "side_order": -1 if int(side_order) < 0 else 1,
            "rows": row_map,
            "rank": [list(g) for g in rank],
        }
        _atomic_write_json(self._layout_path, layout)
        return layout

    def load_layout(self) -> Dict[str, Any]:
        layout = _load_json(self._layout_path, None)
        if layout is None:
            raise StopError("cabinet desk has no installed layout")
        return layout

    def set_controllable(self, label: str, controllable: bool) -> Dict[str, Any]:
        layout = self.load_layout()
        if label not in layout["rows"]:
            raise StopError(f"layout has no row {label!r}")
        layout["rows"][label]["controllable"] = bool(controllable)
        _atomic_write_json(self._layout_path, layout)
        return layout["rows"][label]

    def row_status(self) -> Dict[str, Any]:
        return _load_json(self._status_path, {})

    def pending(self) -> Dict[str, Any]:
        return _load_json(self._pending_path, {})

    def receipt_log(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for line in self._receipts_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    # ------------------------------------------------------------- receiving

    def _archive_path(self, order_id: str) -> Path:
        return self._archive_dir / (order_id.replace(":", "_") + ".json")

    def _append_receipt(self, receipt: Dict[str, Any]) -> None:
        with self._receipts_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(receipt, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def receive_order(
        self, order: Dict[str, Any], *, verified_by: str = "cabinet-duty-officer"
    ) -> Dict[str, Any]:
        """Accept a sealed stop order and try to execute it.

        The original sealed order is archived unchanged even when execution is
        pending.  ``verified_by`` is the named officer approving execution.
        """
        self._validate_order(order)
        order_id = order["order_id"]
        # Archive the exact sealed bytes before doing anything destructive.
        _atomic_write_json(self._archive_path(order_id), order)
        try:
            result = self._execute(order, verified_by=verified_by)
        except StopError as e:
            result = self._record_pending(order, str(e))
        self._append_receipt(result)
        if result["result"] == "executed":
            self._clear_pending(order_id)
        return result

    def _execute(self, order: Dict[str, Any], *, verified_by: str) -> Dict[str, Any]:
        layout = self.load_layout()
        manifest = order["scope"].get("manifest")
        witness = order["scope"].get("witness")
        if not isinstance(manifest, list) or not manifest:
            raise StopError("order has no witnessed object manifest")
        if not isinstance(witness, dict) or not witness.get("by"):
            raise StopError("order has no named witness for its manifest")
        manifest_ids = [str(o["id"] if isinstance(o, dict) else o) for o in manifest]
        if len(set(manifest_ids)) != len(manifest_ids):
            raise StopError("manifest contains duplicate object ids")

        # Locate every manifest object in the *installed* layout.  Missing,
        # duplicated across rows, or split objects mean the old list cannot be
        # proven equal to any single current item, so we refuse rather than
        # guess a row.
        row_of: Dict[str, str] = {}
        duplicated: set[str] = set()
        for label, row in layout["rows"].items():
            for obj in row.get("objects", []):
                oid = obj["id"]
                if oid in row_of and row_of[oid] != label:
                    duplicated.add(oid)
                row_of[oid] = label
        missing = [oid for oid in manifest_ids if oid not in row_of]
        if missing:
            raise StopError(f"manifest object(s) not present in installed layout: {missing}")
        if duplicated & set(manifest_ids):
            raise StopError(
                f"manifest object(s) appear in multiple rows: {sorted(duplicated & set(manifest_ids))}"
            )
        rows = {row_of[oid] for oid in manifest_ids}
        if len(rows) != 1:
            raise StopError(
                "manifest objects are split across rows; cannot prove they are one item"
            )
        target = rows.pop()
        row = layout["rows"][target]

        # The row may not carry another business's objects: stopping it would
        # also close their doors.
        foreign = [
            obj["id"]
            for obj in row.get("objects", [])
            if obj.get("business") and obj.get("business") != order.get("business")
        ]
        if foreign:
            raise StopError(
                f"row {target!r} also holds another business's objects {foreign}; refusing"
            )

        if not row.get("controllable", True):
            raise StopError(
                f"row {target!r} is not controllable in the installed hardware"
            )
        # The installed control port must support the contract this order is
        # for; otherwise there is no verified way to act on it here.
        supports = row.get("supports")
        if supports is not None and order.get("business") not in supports:
            raise StopError(
                f"row {target!r} control port does not support contract "
                f"{order.get('business')!r}"
            )

        status = self.row_status()
        entry = status.setdefault(target, {"blocked_for": []})
        if order["order_id"] not in entry["blocked_for"]:
            entry["blocked_for"].append(order["order_id"])
        _atomic_write_json(self._status_path, status)

        return {
            "schema": CONTROL_SCHEMA,
            "order_id": order["order_id"],
            "business": order.get("business"),
            "stop": order.get("stop"),
            "result": "executed",
            "physical_rows": [{"label": target, "byte": row["byte"]}],
            "manifest_objects": manifest_ids,
            "hardware_ack": "acknowledged",
            "verified_by": verified_by,
            "recorded_at": self.clock(),
            "scope": order["scope"],
        }

    def _record_pending(self, order: Dict[str, Any], reason: str) -> Dict[str, Any]:
        order_id = order["order_id"]
        pending = self.pending()
        pending[order_id] = {
            "order_id": order_id,
            "business": order.get("business"),
            "stop": order.get("stop"),
            "reason": reason,
            "preserved_order_path": str(self._archive_path(order_id)),
            "recorded_at": self.clock(),
        }
        _atomic_write_json(self._pending_path, pending)
        return {
            "schema": CONTROL_SCHEMA,
            "order_id": order_id,
            "business": order.get("business"),
            "stop": order.get("stop"),
            "result": "pending",
            "reason": reason,
            "physical_rows": [],
            "preserved_order_path": str(self._archive_path(order_id)),
            "recorded_at": self.clock(),
        }

    def _clear_pending(self, order_id: str) -> None:
        pending = self.pending()
        if order_id in pending:
            del pending[order_id]
            _atomic_write_json(self._pending_path, pending)

    # -------------------------------------------------------------- queries

    def query_open(self) -> Dict[str, Any]:
        """Ordinary "is this station open?" view, keyed by named physical row."""
        layout = self.load_layout()
        status = self.row_status()
        rows: Dict[str, Dict[str, Any]] = {}
        for label, row in layout["rows"].items():
            blocked = status.get(label, {}).get("blocked_for", [])
            rows[label] = {
                "byte": row["byte"],
                "controllable": row.get("controllable", True),
                "objects": [o["id"] for o in row.get("objects", [])],
                "open": not blocked,
                "blocked_for": list(blocked),
            }
        return {"rows": rows}

    def open_rows(self) -> List[str]:
        return [lab for lab, r in self.query_open()["rows"].items() if r["open"]]

    def night_intake(self) -> Dict[str, Any]:
        """The normal-open view used by the front desk for night intake."""
        rows = self.query_open()["rows"]
        closed = [lab for lab, r in rows.items() if not r["open"]]
        return {
            "night_locker_intake": "closed" if closed else "open",
            "closed_rows": closed,
            "open_rows": [lab for lab, r in rows.items() if r["open"]],
        }

    def replay(self, order: Dict[str, Any], *, verified_by: str = "cabinet-duty-officer") -> Dict[str, Any]:
        """Re-submit a preserved sealed order through the normal entry point.

        A pending order may be retried *unchanged* once the missing evidence
        (present/controllable rows, old word table, etc.) is supplied.  The
        original signature must still verify; we never re-interpret it.
        """
        self.verify_original(order)
        return self.receive_order(order, verified_by=verified_by)

    def verify_original(self, order: Dict[str, Any]) -> None:
        self._validate_order(order)

    def query_order(self, order_id: str) -> Dict[str, Any]:
        for rec in reversed(self.receipt_log()):
            if rec.get("order_id") == order_id:
                return rec
        pending = self.pending().get(order_id)
        if pending:
            return pending
        raise StopError(f"no receipt or pending record for {order_id!r}")

    def _validate_order(self, order: Dict[str, Any]) -> None:
        if order.get("schema") != STOP_SCHEMA:
            raise StopError("not a stop order")
        for key in (
            "order_id",
            "signed_at",
            "issuing_desk",
            "business",
            "duty_date",
            "active_at",
            "semantics_pin",
            "scope",
            "stop",
            "signature",
        ):
            if key not in order:
                raise StopError(f"stop order missing {key!r}")
        payload = {k: v for k, v in order.items() if k != "signature"}
        if order["signature"] != self.sealer.seal(payload):
            raise ReceiptError("stop order seal is invalid or was modified")


# --------------------------------------------------------------------------
# approving authority (issuing side)


class ApprovingAuthority:
    """The issuer's registry of **sealed** approved fact/word facts.

    Only facts that arrived as sealed artifacts (over the same proxy as the
    tapes) count.  Approving by digest means the issuing desk depends on a real,
    receipted table -- exactly like a duty table pins its lockers table.
    """

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        desk: str = "issuer",
        sealer: TestSealer | None = None,
        clock: Callable[[], str] = utc_now,
    ) -> None:
        self.root = Path(root) / desk
        self.desk = desk
        self.clock = clock
        self.sealer = sealer or TestSealer()
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "facts").mkdir(exist_ok=True)
        self._dispatch_path = self.root / "dispatches.jsonl"
        self._conventions_path = self.root / "conventions.json"
        if not self._dispatch_path.exists():
            self._dispatch_path.touch()
        if not self._conventions_path.exists():
            _atomic_write_json(self._conventions_path, {})

    # ---------------------------------------------------------- approval

    def approve(
        self,
        artifact: Dict[str, Any],
        *,
        valid_from: Optional[str] = None,
        valid_to: Optional[str] = None,
        approved_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        verify_artifact(artifact, self.sealer)
        kind = artifact["header"]["kind"]
        if kind not in ("lockers", "words"):
            raise StopError(f"cannot approve a {kind!r} artifact as a stop-order fact")
        fact = {
            "kind": kind,
            "digest": artifact["digest"],
            "artifact_id": artifact["artifact_id"],
            "generation": artifact["header"]["generation"],
            "batch": artifact["header"]["batch"],
            "body": artifact["body"],
            "valid_from": valid_from,
            "valid_to": valid_to,
            "approved_at": approved_at or self.clock(),
        }
        if kind == "words":
            fact["parsed"] = parse_words_body(artifact["body"])
        _atomic_write_json(self._fact_path(artifact["digest"]), fact)
        return fact

    def set_validity(
        self, digest: str, *, valid_from: Optional[str], valid_to: Optional[str]
    ) -> Dict[str, Any]:
        """Change the approved validity window of a fact.

        Used by the exercise to show that editing the approved issuance word
        table's interval can remove an old order's lawful basis for a shift.
        """
        fact = self._fact(digest, None)
        fact["valid_from"] = valid_from
        fact["valid_to"] = valid_to
        _atomic_write_json(self._fact_path(digest), fact)
        return fact

    def _fact_path(self, digest: str) -> Path:
        return self.root / "facts" / (digest.replace(":", "_") + ".json")

    def _fact(self, digest: str, kind: Optional[str]) -> Dict[str, Any]:
        fact = _load_json(self._fact_path(digest), None)
        if fact is None:
            raise StopError(f"no approved fact for digest {digest}")
        if kind is not None and fact["kind"] != kind:
            raise StopError(f"approved fact {digest} is {fact['kind']!r}, not {kind!r}")
        return fact

    def facts(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for p in sorted((self.root / "facts").glob("*.json")):
            fact = _load_json(p, None)
            if isinstance(fact, dict):
                out.append(fact)
        return out

    # ------------------------------------------------------------ issuance

    def _check_one_convention_per_day(
        self, duty_date: str, convention: str, method: str = METHOD
    ) -> None:
        reg = _load_json(self._conventions_path, {})
        existing = reg.get(duty_date)
        if existing and existing.get("method") != method:
            raise StopError(
                f"station already deployed proving method {existing.get('method')!r} "
                f"on {duty_date}; only one method may be deployed per shift"
            )
        if existing and existing.get("convention") != convention:
            raise StopError(
                f"station already issued under convention {existing.get('convention')!r} "
                f"on {duty_date}; cannot also issue under {convention!r}"
            )
        reg[duty_date] = {
            "convention": convention,
            "method": method,
            "recorded_at": self.clock(),
        }
        _atomic_write_json(self._conventions_path, reg)

    @staticmethod
    def _in_force(fact: Dict[str, Any], active_at: str) -> bool:
        vf, vt = fact.get("valid_from"), fact.get("valid_to")
        if vf and active_at < vf:
            return False
        if vt and active_at > vt:
            return False
        return True

    def issue(
        self,
        *,
        business: str,
        short_word: str,
        fact_digest: str,
        words_digest: str,
        duty_date: str,
        active_at: str,
        layout: Dict[str, Any],
        witnessed_objects: Sequence[Any],
        witness: Dict[str, Any],
        issuing_desk: str = "issuing-desk",
        extra: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Interpret at issuance time, freeze the witnessed manifest, and seal.

        Scope comes only from the approved ``fact_digest`` (a sealed lockers
        table) and the approved ``words_digest`` (the word table in force for
        that shift).  The current word table is never consulted.
        """
        fact = self._fact(fact_digest, "lockers")
        words = self._fact(words_digest, "words")
        if not self._in_force(words, active_at):
            raise StopError(
                "approved word table is not in force at the claimed shift time; "
                "the stop order cannot be issued"
            )
        if not self._in_force(fact, active_at):
            raise StopError(
                "approved locker fact is not in force at the claimed shift time; "
                "the stop order cannot be issued"
            )
        if not witness or not witness.get("by"):
            raise StopError("issuance requires a named witness for the object manifest")

        parsed = words.get("parsed") or {}
        convention = parsed.get("convention")
        if not convention:
            raise StopError("approved words table does not name a desk convention")
        pinned_sem = (parsed.get("entries") or {}).get(short_word)
        if pinned_sem is None:
            raise StopError(
                f"short word {short_word!r} is not defined by the pinned words "
                f"table {words['artifact_id']}"
            )

        # Interpretation is fixed now, under the pinned semantics, not later
        # under whatever table happens to be current.
        row_labels = resolve_meaning(pinned_sem, layout)

        manifest: List[Dict[str, Any]] = []
        seen: set[str] = set()
        for o in witnessed_objects:
            if isinstance(o, str):
                oid, obj_business = o, None
            elif isinstance(o, dict) and o.get("id"):
                oid, obj_business = str(o["id"]), o.get("business")
            else:
                raise StopError("witnessed_objects entries need an id")
            if oid in seen:
                raise StopError(f"duplicate witnessed object {oid!r}")
            seen.add(oid)
            item: Dict[str, Any] = {"id": oid}
            if obj_business:
                item["business"] = obj_business
            manifest.append(item)
        if not manifest:
            raise StopError("issuance requires at least one witnessed object")

        # If the issuer's copy of the layout records object placement, the
        # witnessed manifest must actually be in the rows the interpretation
        # names.  This keeps the manifest tied to the pinned semantics without
        # trusting any later word table.
        object_row: Dict[str, str] = {}
        for lab, row in (layout.get("rows") or {}).items():
            for obj in row.get("objects", []) or []:
                object_row[str(obj["id"] if isinstance(obj, dict) else obj)] = lab
        if object_row:
            allowed_rows = set(row_labels)
            stray = [o["id"] for o in manifest if object_row.get(o["id"]) not in allowed_rows]
            if stray:
                raise StopError(
                    f"witnessed object(s) {stray} are not in the interpreted rows {row_labels}"
                )

        # Only one desk convention may issue for a given station-shift day.
        self._check_one_convention_per_day(duty_date, convention)

        payload: Dict[str, Any] = {
            "schema": STOP_SCHEMA,
            "order_id": "",
            "business": business,
            "duty_date": duty_date,
            "active_at": active_at,
            "issuing_desk": issuing_desk,
            "signed_at": self.clock(),
            "semantics_pin": {
                "lockers": {
                    "artifact_id": fact["artifact_id"],
                    "digest": fact_digest,
                    "generation": fact["generation"],
                    "batch": fact["batch"],
                },
                "words": {
                    "artifact_id": words["artifact_id"],
                    "digest": words_digest,
                    "generation": words["generation"],
                    "batch": words["batch"],
                },
                "convention": convention,
            },
            "scope": {
                "basis": "approved-facts+approved-words+witnessed-manifest",
                "method": METHOD,
                "valid_from": words.get("valid_from"),
                "valid_to": words.get("valid_to"),
                "row_labels": row_labels,
                "manifest": manifest,
                "witness": dict(witness),
            },
            "stop": {
                "short_word": short_word,
                "expected_consequence": "night_locker_intake_closed",
                "target": "locker_rows",
                "interpretation": dict(pinned_sem),
            },
            "interpretation": dict(pinned_sem),
        }
        if extra:
            payload.update(extra)
        canonical = json.dumps(
            {k: v for k, v in payload.items() if k not in ("signed_at", "order_id")},
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        ).encode("utf-8")
        payload["order_id"] = "stop:" + sha256_bytes(canonical).split(":", 1)[1][:20]
        payload["signature"] = self.sealer.seal(
            {k: v for k, v in payload.items() if k != "signature"}
        )
        return payload

    def dispatch_order(self, order: Dict[str, Any], out: str | os.PathLike[str]) -> Path:
        p = Path(out)
        _atomic_write_json(p, order)
        return p

    def record_dispatch(self, order: Dict[str, Any], *, target: str) -> None:
        rec = {
            "order_id": order["order_id"],
            "business": order.get("business"),
            "dispatched_at": self.clock(),
            "target": target,
            "scope": order.get("scope"),
        }
        with self._dispatch_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def dispatches(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for line in self._dispatch_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                out.append(json.loads(line))
        return out

    # ------------------------------------------------------------ re-issue

    def verify_existing(self, order: Dict[str, Any]) -> Dict[str, Any]:
        """Validate an existing sealed order without reinterpreting it."""
        if order.get("schema") != STOP_SCHEMA:
            raise StopError("not a stop order")
        payload = {k: v for k, v in order.items() if k != "signature"}
        if order["signature"] != self.sealer.seal(payload):
            raise ReceiptError("original stop order seal is invalid")
        return order


# --------------------------------------------------------------------------
# convenience constructors


def words_artifact(
    convention: str,
    *,
    batch: str,
    generation: int,
    issued_at: str,
    sealer: TestSealer,
) -> Dict[str, Any]:
    art = build_artifact(
        batch=batch,
        kind="words",
        generation=generation,
        body=preset_words_body(convention),
        issued_at=issued_at,
    )
    return seal_artifact(art, sealer)
