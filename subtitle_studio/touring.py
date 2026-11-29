"""Touring-exhibition export (制包) and receiver (巡展排字).

The museum signs a printing agreement (承印协议) that fixes, per character,
the exhibition content, the usable layouts, and the deliverable raw
materials.  This module implements the chosen contract — the **workshop
plate** (工坊版):

* editable materials are delivered as public, aliased parts;
* structural primitives are flattened away at export;
* photo-only materials never leave the museum — the receiver gets the
  museum's public equivalent strokes inlined instead;
* a character whose restricted material has no public equivalent is listed
  as undelivered (未交), one by one, and must be ordered separately.

The delivery directory is self-contained and sanitized: no unapproved
character content, no restorable declarations, no private primitive names,
no original catalog, and no in-house admission tokens.  The receiver
verifies the delivery against its own external receiving list
(manifest.json) and composes new approved text without any access to the
in-house store.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from .analysis import analyze_package
from .canonical import canonical_bytes, canonical_hash
from .conditions import ConditionContext
from .engine import execute_declaration, LayoutEngine
from .errors import (
    AgreementError,
    DeliveryError,
    FrameMismatch,
    OrderError,
    StudioError,
)
from .package import Package, collect_refs, parse_ops_list, parse_package_data
from .profiles import ClassicPolicy, ImportLimits, LayoutProfile, MachinePolicy


AGREEMENT_SCHEMA = "touring-agreement/1"
ORDER_SCHEMA = "touring-order/1"
MANIFEST_SCHEMA = "touring-delivery/1"

WORKSHOP_CONTRACT = "workshop"
PHOTO_CONTRACT = "photo_plate"

# Material policies the agreement may grant for one in-house primitive.
POLICY_EDITABLE = "editable"      # may be handed over as an editable part
POLICY_PHOTO_ONLY = "photo_only"  # may only appear inside finalized photos
POLICY_STRUCTURAL = "structural"  # internal grouping; flattened at export

MANIFEST_NAME = "manifest.json"
PARTS_NAME = "parts.json"
GLYPHS_NAME = "glyphs.json"
DELIVERY_FILES = {MANIFEST_NAME, PARTS_NAME, GLYPHS_NAME}

# Public reason strings recorded in the receiving list.  They never carry
# private primitive names; the museum-side ledger keeps the details.
R_NOT_APPROVED = "not_approved"
R_SPEC_NOT_SIGNED = "spec_not_signed"
R_NO_EQUIVALENT = "restricted_material_without_public_equivalent"
R_NOT_IN_AGREEMENT = "material_not_covered_by_agreement"
R_PROOF_FAILED = "in_house_proof_failed"
R_CYCLIC = "cyclic_material"


def _read_json_source(source: "dict[str, Any] | str | Path", what: str) -> dict[str, Any]:
    if isinstance(source, dict):
        return source
    path = Path(source)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise
    except json.JSONDecodeError as exc:
        raise StudioError(f"{what} is not valid JSON: {exc}") from exc
    if not isinstance(raw, dict):
        raise StudioError(f"{what} must be a JSON object")
    return raw


def _is_char(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 4


# ---------------------------------------------------------------------------
# 承印协议 / 订单 parsing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Agreement:
    agreement_id: str
    package_id: str
    contract: str
    imprint: str
    font_size: int
    chars: dict[str, dict[str, Any]]
    materials: dict[str, str]
    equivalents: dict[str, list[dict[str, Any]]]
    fingerprint: str
    raw: dict[str, Any]

    def approved_widths(self, char: str) -> list[int]:
        entry = self.chars.get(char)
        if not entry or not entry.get("exhibit"):
            return []
        return list(entry.get("widths", []))


def parse_agreement(raw: dict[str, Any], *, limits: ImportLimits | None = None) -> Agreement:
    limits = limits or ImportLimits()
    if raw.get("schema") != AGREEMENT_SCHEMA:
        raise AgreementError(f"agreement schema must be {AGREEMENT_SCHEMA!r}")
    agreement_id = raw.get("id")
    package_id = raw.get("package_id")
    if not isinstance(agreement_id, str) or not agreement_id:
        raise AgreementError("agreement needs a non-empty string id")
    if not isinstance(package_id, str) or not package_id:
        raise AgreementError("agreement needs the in-house package_id it governs")

    contract = raw.get("contract")
    if contract not in {WORKSHOP_CONTRACT, PHOTO_CONTRACT}:
        raise AgreementError(
            f"unknown contract {contract!r}; expected {WORKSHOP_CONTRACT!r} or {PHOTO_CONTRACT!r}"
        )

    imprint = raw.get("imprint", "touring-delivery")
    if not isinstance(imprint, str) or not imprint or len(imprint) > limits.max_id_chars:
        raise AgreementError("imprint must be a short public string")

    font_size = raw.get("font_size", 5)
    if not isinstance(font_size, int) or isinstance(font_size, bool) or font_size < 0:
        raise AgreementError("font_size must be a non-negative integer")

    raw_chars = raw.get("chars")
    if not isinstance(raw_chars, dict) or not raw_chars:
        raise AgreementError("agreement must name its characters")
    chars: dict[str, dict[str, Any]] = {}
    for char, entry in raw_chars.items():
        if not _is_char(char):
            raise AgreementError(f"invalid character key {char!r}")
        if not isinstance(entry, dict):
            raise AgreementError(f"agreement entry for {char!r} must be an object")
        exhibit = bool(entry.get("exhibit", False))
        widths = entry.get("widths", [])
        if not isinstance(widths, list) or any(
            not isinstance(w, int) or isinstance(w, bool) or w < 1 for w in widths
        ):
            raise AgreementError(f"widths for {char!r} must be positive integers")
        if exhibit and not widths:
            raise AgreementError(f"{char!r} is exhibited but signs no layout width")
        chars[char] = {"exhibit": exhibit, "widths": sorted(set(widths))}

    raw_materials = raw.get("materials", {})
    if not isinstance(raw_materials, dict):
        raise AgreementError("materials must be an object")
    materials: dict[str, str] = {}
    for pid, policy in raw_materials.items():
        if policy not in {POLICY_EDITABLE, POLICY_PHOTO_ONLY, POLICY_STRUCTURAL}:
            raise AgreementError(
                f"material {pid!r}: policy must be editable, photo_only, or structural"
            )
        materials[pid] = policy

    raw_equivalents = raw.get("public_equivalents", {})
    if not isinstance(raw_equivalents, dict):
        raise AgreementError("public_equivalents must be an object")
    equivalents: dict[str, list[dict[str, Any]]] = {}
    for pid, ops in raw_equivalents.items():
        if materials.get(pid) != POLICY_PHOTO_ONLY:
            raise AgreementError(
                f"public equivalent declared for {pid!r}, which is not a photo_only material"
            )
        parsed = parse_ops_list(ops, limits, path=f"public_equivalents[{pid!r}]")
        for op in parsed:
            if op["op"] != "block":
                raise AgreementError(
                    "public equivalents must be plain strokes (squares only); "
                    "references or branches could smuggle restorable declarations"
                )
        equivalents[pid] = parsed

    return Agreement(
        agreement_id=agreement_id,
        package_id=package_id,
        contract=contract,
        imprint=imprint,
        font_size=font_size,
        chars=chars,
        materials=materials,
        equivalents=equivalents,
        fingerprint=canonical_hash(raw),
        raw=raw,
    )


@dataclass(frozen=True)
class Order:
    order_id: str
    chars: list[str]
    width: int
    raw: dict[str, Any]


def parse_order(raw: dict[str, Any]) -> Order:
    if raw.get("schema") != ORDER_SCHEMA:
        raise OrderError(f"order schema must be {ORDER_SCHEMA!r}")
    order_id = raw.get("id")
    if not isinstance(order_id, str) or not order_id:
        raise OrderError("order needs a non-empty string id")
    chars = raw.get("chars")
    if not isinstance(chars, list) or not chars or any(not _is_char(c) for c in chars):
        raise OrderError("order chars must be a non-empty list of characters")
    width = raw.get("width")
    if not isinstance(width, int) or isinstance(width, bool) or width < 1:
        raise OrderError("order width must be a positive integer")
    deduped = list(dict.fromkeys(chars))
    return Order(order_id=order_id, chars=deduped, width=width, raw=raw)


# ---------------------------------------------------------------------------
# 制包 — the museum-side export office
# ---------------------------------------------------------------------------


class _Undeliverable(Exception):
    """One character cannot be handed over under the workshop contract."""

    def __init__(self, public_reason: str, private_detail: str):
        self.public_reason = public_reason
        self.private_detail = private_detail
        super().__init__(f"{public_reason}: {private_detail}")


def _emit_block(op: dict[str, Any], dx: int = 0, dy: int = 0) -> dict[str, Any]:
    x, y = op["x"] + dx, op["y"] + dy
    if op["w"] == 1 and op["h"] == 1:
        return {"op": "square", "x": x, "y": y}
    return {"op": "block", "x": x, "y": y, "w": op["w"], "h": op["h"]}


@dataclass
class _CharEmission:
    ops: list[dict[str, Any]]
    parts: dict[str, list[dict[str, Any]]]
    provenance: dict[str, str]  # public alias -> private primitive id
    equivalents_used: list[str]


class _Specializer:
    """Folds one glyph declaration down to its contracted-spec edition.

    Branch cases not selected by the contracted profile are dropped (they
    could carry restorable declarations).  Editable materials become public
    aliased parts; structural ones are inlined; photo-only ones are replaced
    by the museum's public equivalent strokes, never by their real ops.
    """

    def __init__(
        self,
        package: Package,
        agreement: Agreement,
        context: ConditionContext,
    ):
        self.package = package
        self.agreement = agreement
        self.context = context

    def emit_glyph(self, root: str) -> _CharEmission:
        emission = _CharEmission(ops=[], parts={}, provenance={}, equivalents_used=[])
        emission.ops = self._specialize(self.package.primitives[root], emission, frozenset({root}))
        return emission

    def _specialize(
        self,
        ops: list[dict[str, Any]],
        emission: _CharEmission,
        stack: frozenset[str],
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for op in ops:
            kind = op["op"]
            if kind == "branch":
                for case in op["cases"]:
                    if case["otherwise"] or self.context.matches(case["when"]):
                        out.extend(self._specialize(case["ops"], emission, stack))
                        break
            elif kind == "ref":
                out.extend(self._emit_ref(op["ref"], op["x"], op["y"], emission, stack))
            else:  # block
                out.append(_emit_block(op))
        return out

    def _emit_ref(
        self,
        pid: str,
        dx: int,
        dy: int,
        emission: _CharEmission,
        stack: frozenset[str],
    ) -> list[dict[str, Any]]:
        policy = self.agreement.materials.get(pid)
        if policy == POLICY_EDITABLE:
            alias = self._emit_part(pid, emission, stack)
            return [{"op": "ref", "ref": alias, "x": dx, "y": dy}]
        if policy == POLICY_STRUCTURAL:
            if pid in stack:
                raise _Undeliverable(R_CYCLIC, f"structural cycle at {pid}")
            return self._specialize(self.package.primitives[pid], emission, stack | {pid})
        if policy == POLICY_PHOTO_ONLY:
            equivalent = self.agreement.equivalents.get(pid)
            if equivalent is None:
                raise _Undeliverable(
                    R_NO_EQUIVALENT,
                    f"photo-only material {pid!r} has no public equivalent",
                )
            eq_id = "eq_" + canonical_hash(equivalent)[:12]
            if eq_id not in emission.equivalents_used:
                emission.equivalents_used.append(eq_id)
            return [_emit_block(op, dx, dy) for op in equivalent]
        raise _Undeliverable(
            R_NOT_IN_AGREEMENT,
            f"material {pid!r} is not covered by the printing agreement",
        )

    def _emit_part(self, pid: str, emission: _CharEmission, stack: frozenset[str]) -> str:
        if pid in stack:
            raise _Undeliverable(R_CYCLIC, f"editable material cycle at {pid}")
        body = self._specialize(self.package.primitives[pid], emission, stack | {pid})
        alias = "pt_" + canonical_hash(body)[:12]
        existing = emission.parts.get(alias)
        if existing is not None and existing != body:  # hash collision guard
            raise _Undeliverable(R_CYCLIC, f"public alias collision for {pid}")
        emission.parts[alias] = body
        emission.provenance.setdefault(alias, pid)
        return alias


def _part_closure(
    ops: list[dict[str, Any]],
    parts: dict[str, list[dict[str, Any]]],
) -> list[str]:
    seen: set[str] = set()
    stack = list(collect_refs(ops))
    while stack:
        alias = stack.pop()
        if alias in seen:
            continue
        seen.add(alias)
        body = parts.get(alias)
        if body is not None:
            stack.extend(collect_refs(body))
    return sorted(seen)


def _cells_hash(cells: Iterable[tuple[int, int]]) -> str:
    return hashlib.sha256(canonical_bytes(sorted(list(cells)))).hexdigest()


class TouringOffice:
    """Museum-side export office bound to one FontStudio (制包入口)."""

    def __init__(self, studio: Any, ledger_filename: str = "touring_ledger.json"):
        self.studio = studio
        self._ledger_mem: list[dict[str, Any]] = []
        self._ledger_path: Path | None = None
        if getattr(studio, "store_dir", None) is not None:
            self._ledger_path = Path(studio.store_dir) / ledger_filename

    # ---------- ledger (馆方台账, never shipped) ----------

    def _read_ledger(self) -> list[dict[str, Any]]:
        if self._ledger_path is None:
            return list(self._ledger_mem)
        if self._ledger_path.exists():
            return json.loads(self._ledger_path.read_text(encoding="utf-8"))
        return []

    def _append_ledger(self, record: dict[str, Any]) -> dict[str, Any]:
        ledger = self._read_ledger()
        record = {"seq": len(ledger) + 1, **record}
        ledger.append(record)
        if self._ledger_path is None:
            self._ledger_mem = ledger
        else:
            tmp = self._ledger_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(ledger, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            tmp.replace(self._ledger_path)
        return record

    def ledger(self) -> list[dict[str, Any]]:
        return self._read_ledger()

    def facts_for_char(self, char: str) -> list[dict[str, Any]]:
        """Every recorded delivery fact for one character, oldest first."""

        facts: list[dict[str, Any]] = []
        for record in self._read_ledger():
            for status in ("delivered", "undelivered", "refused"):
                bucket = record.get(status, {})
                if char in bucket:
                    facts.append(
                        {
                            "seq": record["seq"],
                            "export_id": record["export_id"],
                            "order_id": record["order_id"],
                            "agreement_fingerprint": record["agreement_fingerprint"],
                            "delivery_id": record["delivery_id"],
                            "status": status,
                            "detail": bucket[char],
                        }
                    )
        return facts

    # ---------- export ----------

    def export_order(
        self,
        package_id: str,
        agreement_source: "dict[str, Any] | str | Path",
        order_source: "dict[str, Any] | str | Path",
        out_root: "str | Path",
    ) -> dict[str, Any]:
        package, _ = self.studio.get_package(package_id)
        agreement = parse_agreement(_read_json_source(agreement_source, "agreement"))
        order = parse_order(_read_json_source(order_source, "order"))

        if agreement.package_id != package.package_id:
            raise AgreementError(
                f"agreement governs {agreement.package_id!r}, not {package.package_id!r}"
            )
        if agreement.contract != WORKSHOP_CONTRACT:
            raise AgreementError(
                f"this build implements the {WORKSHOP_CONTRACT!r} contract; "
                f"{agreement.contract!r} must be handled by a different plate maker"
            )
        unknown_chars = [c for c in agreement.chars if c not in package.glyphs]
        if unknown_chars:
            raise AgreementError(
                f"agreement names characters missing from the package: {''.join(unknown_chars)}"
            )
        unknown_materials = [p for p in agreement.materials if p not in package.primitives]
        if unknown_materials:
            raise AgreementError(f"agreement names unknown materials: {unknown_materials}")

        context = ConditionContext(
            LayoutProfile(text="", font_size=agreement.font_size, line_width=order.width)
        )
        specializer = _Specializer(package, agreement, context)

        parts: dict[str, list[dict[str, Any]]] = {}
        provenance: dict[str, str] = {}
        glyphs_out: dict[str, dict[str, Any]] = {}
        delivered: dict[str, dict[str, Any]] = {}
        substitutions: dict[str, list[str]] = {}
        undelivered: dict[str, str] = {}
        undelivered_detail: dict[str, str] = {}
        refused: dict[str, str] = {}

        proof_machine = MachinePolicy()
        proof_profile = LayoutProfile(
            text="", font_size=agreement.font_size, line_width=order.width
        )
        proof_context = ConditionContext(proof_profile)

        for char in order.chars:
            entry = agreement.chars.get(char)
            if entry is None or not entry["exhibit"]:
                refused[char] = R_NOT_APPROVED
                continue
            if order.width not in entry["widths"]:
                refused[char] = R_SPEC_NOT_SIGNED
                continue

            glyph = package.glyphs[char]
            try:
                emission = specializer.emit_glyph(glyph.root)
            except _Undeliverable as exc:
                undelivered[char] = exc.public_reason
                undelivered_detail[char] = exc.private_detail
                continue

            # In-house proof: the original declaration must really run at the
            # contracted spec before anything is promised to a touring machine.
            proof = execute_declaration(
                glyph.root,
                package.primitives[glyph.root],
                lambda pid: package.primitives[pid],
                proof_context,
                proof_machine,
                0,
                0,
            )
            if not proof.ok:
                undelivered[char] = R_PROOF_FAILED
                undelivered_detail[char] = f"{proof.failure_reason}: {proof.failure_message}"
                continue

            # Commit the character's buffer only on success: a failed
            # character must not leak even its editable materials.
            for alias, body in emission.parts.items():
                parts.setdefault(alias, body)
            provenance.update(emission.provenance)
            glyphs_out[char] = {"advance": glyph.advance, "ops": emission.ops}
            if emission.equivalents_used:
                substitutions[char] = list(emission.equivalents_used)
            delivered[char] = {"advance": glyph.advance}

        # Assemble and validate the delivery as a plain declarative package.
        candidate = {
            "schema": "grid-font-pack/1",
            "id": agreement.imprint,
            "name": agreement.imprint,
            "version": "1.0.0",
            "glyphs": glyphs_out,
            "primitives": parts,
        }
        delivery_package = parse_package_data(candidate, limits=package.limits)

        # Expected canvases: what a standard touring machine must reproduce.
        verify_machine = MachinePolicy()
        verify_context = ConditionContext(
            LayoutProfile(text="", font_size=agreement.font_size, line_width=order.width)
        )
        for char in delivered:
            spec = delivery_package.glyphs[char]
            attempt = execute_declaration(
                spec.root,
                delivery_package.primitives[spec.root],
                lambda pid: delivery_package.primitives[pid],
                verify_context,
                verify_machine,
                0,
                0,
            )
            if not attempt.ok:
                raise DeliveryError(
                    f"internal error: delivered form of {char!r} does not execute: "
                    f"{attempt.failure_message}"
                )
            delivered[char] = {
                "advance": delivered[char]["advance"],
                "parts": _part_closure(glyphs_out[char]["ops"], parts),
                "expected": {
                    "cells_sha256": _cells_hash(attempt.stage.keys()),
                    "filled": len(attempt.stage),
                },
            }

        files: dict[str, bytes] = {
            PARTS_NAME: json.dumps(parts, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
            GLYPHS_NAME: json.dumps(glyphs_out, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8"),
        }
        manifest: dict[str, Any] = {
            "schema": MANIFEST_SCHEMA,
            "contract": WORKSHOP_CONTRACT,
            "imprint": agreement.imprint,
            "agreement_fingerprint": agreement.fingerprint,
            "order_id": order.order_id,
            "spec": {"font_size": agreement.font_size, "width": order.width},
            "delivered": delivered,
            "substitutions": substitutions,
            "undelivered": undelivered,
            "refused": refused,
            "files": {name: hashlib.sha256(data).hexdigest() for name, data in files.items()},
        }
        delivery_id = "dlv_" + canonical_hash(manifest)[:16]
        manifest["delivery_id"] = delivery_id
        files[MANIFEST_NAME] = json.dumps(
            manifest, ensure_ascii=False, indent=2, sort_keys=True
        ).encode("utf-8")

        self._sanitize_check(package, files, delivered, provenance)

        out_dir = Path(out_root) / delivery_id
        reused = False
        if out_dir.exists():
            for name, data in files.items():
                current = out_dir / name
                if not current.exists() or current.read_bytes() != data:
                    raise DeliveryError(
                        f"delivery directory {out_dir} exists with conflicting content"
                    )
            reused = True
        else:
            out_dir.mkdir(parents=True)
            for name, data in files.items():
                (out_dir / name).write_bytes(data)

        complete = not undelivered
        separate = sorted(undelivered) + sorted(
            c for c, reason in refused.items() if reason == R_SPEC_NOT_SIGNED
        )
        record = self._append_ledger(
            {
                "export_id": "exp_" + canonical_hash(
                    {"delivery_id": delivery_id, "order_id": order.order_id}
                )[:12],
                "agreement_id": agreement.agreement_id,
                "agreement_fingerprint": agreement.fingerprint,
                "order_id": order.order_id,
                "package_id": package.package_id,
                "package_hash": package.content_hash,
                "delivery_id": delivery_id,
                "out_dir": str(out_dir),
                "delivered": delivered,
                "undelivered": undelivered,
                "undelivered_detail": undelivered_detail,
                "refused": refused,
                "substitutions": substitutions,
                "complete": complete,
                "reused_existing": reused,
            }
        )

        return {
            "delivery_id": delivery_id,
            "out_dir": str(out_dir),
            "contract": WORKSHOP_CONTRACT,
            "agreement_id": agreement.agreement_id,
            "order_id": order.order_id,
            "spec": manifest["spec"],
            "delivered": delivered,
            "substitutions": substitutions,
            "undelivered": undelivered,
            "undelivered_detail": undelivered_detail,
            "refused": refused,
            "complete": complete,
            "requires_separate_handling": separate,
            "reused_existing": reused,
            "ledger_seq": record["seq"],
        }

    # ---------- sanitization self-check ----------

    def _sanitize_check(
        self,
        package: Package,
        files: dict[str, bytes],
        delivered: dict[str, Any],
        provenance: dict[str, str],
    ) -> None:
        """Fail the export rather than ship a forbidden trace.

        The delivery must not carry unapproved character content, restorable
        declarations, the apprentice's private primitive names, the original
        catalog, or in-house admission tokens.
        """

        forbidden_tokens = (
            list(package.primitives.keys())
            + [package.package_id, "admission", "store", "index.json"]
        )
        for name, data in files.items():
            for token in forbidden_tokens:
                if token.encode("utf-8") in data:
                    raise DeliveryError(
                        f"sanitization failed: {name} would carry private token {token!r}"
                    )
        for alias, pid in provenance.items():
            if package.primitives.get(pid) is None:
                raise DeliveryError(f"sanitization failed: unknown provenance {pid!r}")
            if alias == pid or alias in package.primitives:
                raise DeliveryError(
                    f"sanitization failed: public alias {alias!r} leaks a private name"
                )
        glyphs_file = json.loads(files[GLYPHS_NAME].decode("utf-8"))
        if set(glyphs_file) != set(delivered):
            raise DeliveryError("sanitization failed: glyph set does not match delivered set")
        for char, entry in glyphs_file.items():
            refs = collect_refs(entry["ops"])
            parts_file = json.loads(files[PARTS_NAME].decode("utf-8"))
            unknown = refs - set(parts_file)
            if unknown:
                raise DeliveryError(
                    f"sanitization failed: {char!r} references unshipped parts {sorted(unknown)}"
                )


# ---------------------------------------------------------------------------
# 巡展排字 — the detached receiver
# ---------------------------------------------------------------------------


class TouringReceiver:
    """A touring machine that only trusts one delivery directory.

    It never opens the in-house store: the external receiving list
    (manifest.json) is the sole authority.  An in-house admission token is
    not a receiving list and cannot stand in for one.
    """

    def __init__(
        self,
        delivery_dir: "str | Path",
        *,
        frame_width: int = 16,
        frame_height: int = 6,
        machine_policy: MachinePolicy | None = None,
        limits: ImportLimits | None = None,
    ):
        self.delivery_dir = Path(delivery_dir)
        self.limits = limits or ImportLimits()
        self.frame_width = frame_width
        self.frame_height = frame_height
        self._machine_override = machine_policy
        self.locally_modified = False

        manifest_path = self.delivery_dir / MANIFEST_NAME
        if not manifest_path.exists():
            raise DeliveryError(
                f"{self.delivery_dir} has no receiving list ({MANIFEST_NAME}); "
                "an in-house admission token cannot replace it"
            )
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise DeliveryError(f"receiving list is not valid JSON: {exc}") from exc
        if not isinstance(manifest, dict) or manifest.get("schema") != MANIFEST_SCHEMA:
            raise DeliveryError(
                f"receiving list schema must be {MANIFEST_SCHEMA!r}; "
                "in-house admission records are not accepted here"
            )

        self._verify_manifest_integrity(manifest, manifest_path.read_bytes())

        on_disk = {p.name for p in self.delivery_dir.iterdir() if p.is_file()}
        if on_disk != DELIVERY_FILES:
            raise DeliveryError(
                f"delivery directory must contain exactly {sorted(DELIVERY_FILES)}; "
                f"found {sorted(on_disk)}"
            )

        self.manifest = manifest
        self.contract = manifest["contract"]
        self.imprint = manifest["imprint"]
        self.spec = manifest["spec"]
        self.delivered = manifest["delivered"]
        self.substitutions = manifest.get("substitutions", {})
        self.undelivered = manifest.get("undelivered", {})
        self.refused = manifest.get("refused", {})

        self.parts: dict[str, list[dict[str, Any]]] = json.loads(
            (self.delivery_dir / PARTS_NAME).read_text(encoding="utf-8")
        )
        self.glyphs: dict[str, dict[str, Any]] = json.loads(
            (self.delivery_dir / GLYPHS_NAME).read_text(encoding="utf-8")
        )
        self._rebuild_package()
        self._verify_expected_canvases()

    # ---------- verification ----------

    def _verify_manifest_integrity(self, manifest: dict[str, Any], raw: bytes) -> None:
        declared_id = manifest.get("delivery_id")
        if not isinstance(declared_id, str):
            raise DeliveryError("receiving list has no delivery_id")
        body = {k: v for k, v in manifest.items() if k != "delivery_id"}
        if "dlv_" + canonical_hash(body)[:16] != declared_id:
            raise DeliveryError("receiving list delivery_id does not match its content")
        for name, digest in manifest.get("files", {}).items():
            path = self.delivery_dir / name
            if not path.exists():
                raise DeliveryError(f"receiving list names missing file {name!r}")
            if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise DeliveryError(f"file {name!r} does not match the receiving list hash")

    def _rebuild_package(self) -> None:
        candidate = {
            "schema": "grid-font-pack/1",
            "id": self.imprint,
            "name": self.imprint,
            "version": "1.0.0",
            "glyphs": self.glyphs,
            "primitives": self.parts,
        }
        self.package = parse_package_data(candidate, limits=self.limits)
        self.admission = analyze_package(self.package, ClassicPolicy())

    def _reference_machine(self) -> MachinePolicy:
        return MachinePolicy()

    def _compose_machine(self) -> MachinePolicy:
        if self._machine_override is not None:
            return self._machine_override
        base = MachinePolicy()
        return MachinePolicy(
            canvas_width=self.frame_width,
            canvas_height=self.frame_height,
            line_height=base.line_height,
            work_budget=base.work_budget,
            cell_budget=base.cell_budget,
            max_ref_depth=base.max_ref_depth,
        )

    def _char_cells(self, char: str) -> set[tuple[int, int]]:
        spec = self.package.glyphs[char]
        context = ConditionContext(
            LayoutProfile(
                text="",
                font_size=self.spec["font_size"],
                line_width=self.spec["width"],
            )
        )
        attempt = execute_declaration(
            spec.root,
            self.package.primitives[spec.root],
            lambda pid: self.package.primitives[pid],
            context,
            self._reference_machine(),
            0,
            0,
        )
        if not attempt.ok:
            raise DeliveryError(
                f"delivered character {char!r} does not execute on a standard machine: "
                f"{attempt.failure_message}"
            )
        return set(attempt.stage.keys())

    def _verify_expected_canvases(self) -> None:
        for char, entry in self.delivered.items():
            expected = entry.get("expected", {})
            cells = self._char_cells(char)
            if _cells_hash(cells) != expected.get("cells_sha256"):
                raise DeliveryError(
                    f"delivered canvas for {char!r} does not match the receiving list"
                )

    def verification_report(self) -> dict[str, Any]:
        checks: list[dict[str, Any]] = []
        manifest_path = self.delivery_dir / MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        body = {k: v for k, v in manifest.items() if k != "delivery_id"}
        id_ok = "dlv_" + canonical_hash(body)[:16] == manifest.get("delivery_id")
        checks.append({"check": "delivery_id_matches_content", "ok": id_ok})

        files_ok = True
        for name, digest in manifest.get("files", {}).items():
            path = self.delivery_dir / name
            if not path.exists() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                files_ok = False
        checks.append({"check": "file_hashes", "ok": files_ok})

        on_disk = {p.name for p in self.delivery_dir.iterdir() if p.is_file()}
        checks.append({"check": "no_extra_or_missing_files", "ok": on_disk == DELIVERY_FILES})

        canvas_checks: dict[str, Any] = {}
        for char, entry in self.delivered.items():
            cells = self._char_cells(char)
            matches = _cells_hash(cells) == entry.get("expected", {}).get("cells_sha256")
            canvas_checks[char] = {
                "matches_receiving_list": matches,
                "filled": len(cells),
            }
        checks.append(
            {
                "check": "canvases_match_receiving_list",
                "ok": all(c["matches_receiving_list"] for c in canvas_checks.values()),
                "chars": canvas_checks,
            }
        )
        return {
            "delivery_id": self.manifest["delivery_id"],
            "contract": self.contract,
            "spec": self.spec,
            "checks": checks,
            "verified": id_ok and files_ok and all(c["ok"] for c in checks),
            "locally_modified": self.locally_modified,
            "note": (
                "in-memory parts differ from the receiving list after local edits"
                if self.locally_modified
                else "delivery verified against its external receiving list"
            ),
        }

    # ---------- frame (展框) ----------

    def frame_report(self, text: str = "") -> dict[str, Any]:
        required = None
        if text:
            required = sum(
                self.delivered[ch]["advance"]
                for ch in text
                if ch in self.delivered
            )
        return {
            "contracted_width": self.spec["width"],
            "frame_width": self.frame_width,
            "frame_height": self.frame_height,
            "required_advance_for_text": required,
            "fits": self.frame_width >= self.spec["width"],
        }

    def _check_frame(self, text: str = "") -> None:
        report = self.frame_report(text)
        if not report["fits"]:
            raise FrameMismatch(report)

    # ---------- composition ----------

    def compose(self, text: str) -> dict[str, Any]:
        """Compose one new line of approved text on the local frame."""

        self._check_frame(text)
        profile = LayoutProfile(
            text=text,
            font_size=self.spec["font_size"],
            line_width=self.spec["width"],
            mode="live",
        )
        machine = self._compose_machine()
        machine.validate()
        engine = LayoutEngine(self.package, self.admission, machine)
        lock_id = "tour_" + canonical_hash(
            {
                "delivery_id": self.manifest["delivery_id"],
                "text": text,
                "spec": self.spec,
                "frame": [self.frame_width, self.frame_height],
                "modified": self.locally_modified,
                "parts": self.parts,
            }
        )[:16]
        lock = engine.lock(profile, lock_id)

        for glyph in lock["glyph_results"]:
            char = glyph["requested_char"]
            if char in self.delivered:
                glyph["delivery_status"] = (
                    "exhibited" if glyph["outcome"] == "committed" else "delivery_failed_locally"
                )
            elif char in self.refused:
                glyph["delivery_status"] = f"refused:{self.refused[char]}"
            elif char in self.undelivered:
                glyph["delivery_status"] = f"undelivered:{self.undelivered[char]}"
            else:
                glyph["delivery_status"] = "not_in_receiving_list"

        lock["delivery_id"] = self.manifest["delivery_id"]
        lock["contract"] = self.contract
        lock["locally_modified"] = self.locally_modified
        lock["receiving_list"] = {
            "delivered": sorted(self.delivered),
            "undelivered": self.undelivered,
            "refused": self.refused,
        }
        return lock

    # ---------- workshop editing ----------

    def edit_part(self, alias: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        """Edit one delivered editable part locally, then re-layout.

        Only the workshop contract hands over editable parts.  Edits stay
        inside the delivered part set: no new references can be introduced,
        and the result must remain acyclic and within import quotas.
        """

        if self.contract != WORKSHOP_CONTRACT:
            raise DeliveryError(
                f"contract {self.contract!r} delivers finalized plates, not editable parts"
            )
        if alias not in self.parts:
            raise DeliveryError(f"no delivered part named {alias!r}")
        parsed = parse_ops_list(ops, self.limits, path=f"edit {alias}")
        candidate_parts = {**self.parts, alias: parsed}
        candidate = {
            "schema": "grid-font-pack/1",
            "id": self.imprint,
            "name": self.imprint,
            "version": "1.0.0",
            "glyphs": self.glyphs,
            "primitives": candidate_parts,
        }
        try:
            package = parse_package_data(candidate, limits=self.limits)
        except StudioError as exc:
            raise DeliveryError(f"edit rejected: {exc}") from exc
        report = analyze_package(package, ClassicPolicy())
        if report.cyclic_primitives:
            raise DeliveryError("edit would introduce a cyclic reference")
        self.parts = candidate_parts
        self.package = package
        self.admission = report
        self.locally_modified = True
        return {
            "edited": alias,
            "locally_modified": True,
            "note": "local derivative; the receiving list on disk is unchanged",
        }
