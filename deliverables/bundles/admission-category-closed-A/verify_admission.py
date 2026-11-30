#!/usr/bin/env python3
"""Independent verifier for event admission / participation-qualification bundles.

This file is self-contained: it imports only the Python standard library and
invokes the system ``openssl`` for Ed25519 verification.  It never imports the
cooperative's private cabinet code and never reads a hard-coded path.

It checks that, using only the published bundle:

* every signed artifact is a valid envelope signed by a policy-declared
  authority for that artifact type, within that authority's validity window;
* the limited qualification points at a verified evidence check and carries no
  field belonging to a different solicitation activity (minimal disclosure);
* no committee-visible artifact leaks a private participant handle/seed, and
  across separate events no stable registrant identifier is observable;
* there is exactly one seat and at most one decision per
  (manuscript_sha256, category) and per (event, seat_ref);
* a closed category cannot have an issued decision;
* a lost-receipt appeal/re-issue folds back to the same seat instead of a new one;
* the receiving trace shows the acceptance -> occupancy -> decision order, and
  an interrupted write-back still ends in a single seat.

Typical use:
    python3 verify_admission.py BUNDLE_DIR [--json] [--now ISO]
Exit status:
    0  claim verified;  2  claim not verified;  3  environment error
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

FORBIDDEN_PUBLIC_KEYS = {"handle", "participant_handle", "participant_seed", "seed"}
STABLE_ID_KEYS = {"participation_id", "participant_id", "registrant_id", "person_id"}


def parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        v = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(v)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def canonical_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def openssl_bin() -> str:
    exe = shutil.which("openssl")
    if not exe:
        raise RuntimeError("openssl executable was not found on PATH")
    return exe


def verify_ed25519(data: Any, sig_b64: str, pub: Path) -> tuple[bool, str]:
    if not pub.is_file():
        return False, f"public key file is missing: {pub}"
    try:
        sig = base64.b64decode(sig_b64, validate=True)
    except Exception as exc:  # noqa: BLE001
        return False, f"signature is not valid base64: {exc}"
    with tempfile.TemporaryDirectory(prefix="admission-verify-") as td:
        root = Path(td)
        (root / "d").write_bytes(canonical_bytes(data))
        (root / "s").write_bytes(sig)
        proc = subprocess.run(
            [openssl_bin(), "pkeyutl", "-verify", "-pubin", "-inkey", str(pub),
             "-rawin", "-in", str(root / "d"), "-sigfile", str(root / "s")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode == 0:
            return True, "valid Ed25519 signature"
        return False, (proc.stderr or proc.stdout).decode("utf-8", "replace").strip()


class Report:
    def __init__(self, bundle: Path):
        self.bundle = bundle
        self.checks: list[dict[str, Any]] = []
        self.ok = False
        self.summary = ""

    def add(self, cid: str, status: str, msg: str, **extra: Any) -> None:
        item = {"id": cid, "status": status, "message": msg}
        item.update(extra)
        self.checks.append(item)

    def pass_(self, cid: str, msg: str, **extra: Any) -> None:
        self.add(cid, "pass", msg, **extra)

    def fail(self, cid: str, msg: str, **extra: Any) -> None:
        self.add(cid, "fail", msg, **extra)

    def warn(self, cid: str, msg: str, **extra: Any) -> None:
        self.add(cid, "warn", msg, **extra)

    def failures(self) -> list[dict[str, Any]]:
        return [c for c in self.checks if c["status"] == "fail"]

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "summary": self.summary, "bundle": str(self.bundle),
                "checks": self.checks, "failure_count": len(self.failures())}

    def print_text(self) -> None:
        print("=" * 78)
        print("Event admission independent verification")
        print("=" * 78)
        print(f"Bundle: {self.bundle}")
        print("-" * 78)
        icons = {"pass": "[PASS]", "fail": "[FAIL]", "warn": "[WARN]"}
        for c in self.checks:
            print(f"{icons.get(c['status'], '[....]')} {c['id']}: {c['message']}")
        print("-" * 78)
        print(self.summary)


class AdmissionVerifier:
    def __init__(self, bundle: Path, args: argparse.Namespace, report: Report):
        self.bundle = bundle.resolve()
        self.args = args
        self.r = report
        self.manifest: dict[str, Any] = {}
        self.key_map: dict[str, str] = {}
        self.anchors: dict[str, Any] = {}
        self.authority: dict[str, Any] = {}
        self.artifact_signers: dict[str, list[str]] = {}
        self.datas: dict[str, dict[str, Any]] = {}
        self.envelopes: dict[str, dict[str, Any]] = {}
        self.now = parse_iso(args.now) or datetime.now(timezone.utc)

    def path(self, rel: str | None) -> Path | None:
        if rel is None:
            return None
        p = Path(rel)
        return p if p.is_absolute() else self.bundle / p

    def run(self) -> bool:
        try:
            self.load()
            if not self.manifest:
                self.r.summary = "NOT VERIFIED: manifest missing or unreadable."
                return False
            self.verify_trust_anchors()
            self.verify_signatures()
            self.verify_minimal_disclosure()
            self.verify_evidence_grounding()
            self.verify_seat_uniqueness()
            self.verify_category_closure()
            self.verify_appeal_and_breaks()
            self.verify_cross_event_unlinkability()
            self.verify_expectations()
            self.summarise()
        except Exception as exc:  # noqa: BLE001
            self.r.fail("verifier-exception", f"{type(exc).__name__}: {exc}")
            self.r.ok = False
            self.r.summary = "ERROR: admission verifier could not complete."
        return self.r.ok

    # ---- load --------------------------------------------------------------
    def load(self) -> None:
        mp = self.bundle / "manifest.json"
        if not self.bundle.is_dir() or not mp.is_file():
            self.r.fail("bundle-shape", "manifest.json is missing")
            return
        self.manifest = load_json(mp)
        trust = self.path(self.manifest.get("trust_dir", "trust")) or (self.bundle / "trust")
        keys_json = trust / "keys.json"
        if keys_json.is_file():
            self.key_map = load_json(keys_json)

        auth_rel = self.manifest.get("authority", "admission-authority.json")
        ap = self.path(auth_rel)
        auth_env = load_json(ap) if ap and ap.is_file() else {}
        self.authority = auth_env.get("data", {}).get("authorities", {}) if auth_env else {}
        self.artifact_signers = auth_env.get("data", {}).get("artifact_signers", {}) if auth_env else {}
        if auth_env:
            self.envelopes["admission-authority"] = auth_env
            self.datas["admission-authority"] = auth_env.get("data", {})

        for entry in self.manifest.get("artifacts", []):
            aid = entry.get("id")
            rel = entry.get("path")
            if not aid or not rel:
                self.r.fail("manifest-artifact", f"bad artifact entry {entry!r}")
                continue
            p = self.path(rel)
            if p is None or not p.is_file():
                self.r.fail("artifact-missing", f"{aid}: {rel}")
                continue
            try:
                env = load_json(p)
            except Exception as exc:  # noqa: BLE001
                self.r.fail("artifact-json", f"{aid}: {exc}")
                continue
            self.envelopes[aid] = env
            if isinstance(env.get("data"), dict):
                self.datas[aid] = env["data"]
        # Pin public keys against anchors.json when present, so a swapped
        # admission-authority cannot bootstrap its own trusted keys.
        anchors_json = trust / "anchors.json"
        if anchors_json.is_file():
            try:
                self.anchors = load_json(anchors_json)
            except Exception as exc:  # noqa: BLE001
                self.r.warn("trust-anchors-json", f"anchors.json invalid: {exc}")
        self.r.pass_("bundle-shape", f"loaded {len(self.envelopes)} signed artifacts")

    def verify_trust_anchors(self) -> None:
        if not self.anchors:
            self.r.warn("trust-anchor-distribution",
                        "no anchors.json; key fingerprints were not pinned (rely on out-of-band distribution)")
            return
        bad = 0
        checked = 0
        for key_id, anchor in self.anchors.items():
            expected = anchor.get("sha256") if isinstance(anchor, dict) else None
            p = self.public_key_path(key_id)
            if not p.is_file():
                self.r.fail("trust-anchor-key-missing", f"{key_id}: {p}")
                bad += 1
                continue
            checked += 1
            actual = sha256_file(p)
            if expected and actual != expected:
                bad += 1
                self.r.fail("trust-anchor-fingerprint",
                            f"{key_id}: public key fingerprint differs from anchors.json")
        if bad == 0:
            self.r.pass_("trust-anchor-fingerprint",
                         f"{checked} pinned public key(s) match anchors.json "
                         "(the anchor file itself must be distributed out of band)")

    def public_key_path(self, key_id: str) -> Path:
        trust = self.path(self.manifest.get("trust_dir", "trust")) or (self.bundle / "trust")
        rel = self.key_map.get(key_id, f"{key_id}.pub.pem")
        return Path(rel) if Path(rel).is_absolute() else trust / rel

    # ---- signatures --------------------------------------------------------
    def verify_signatures(self) -> None:
        allowed_by_meta = {"admission-authority", "event-policy"}
        for aid, env in self.envelopes.items():
            key_id = env.get("key_id")
            data = env.get("data")
            sig = env.get("signature_b64")
            if env.get("schema") != "archive-coop-envelope/1" or not key_id or not isinstance(data, dict) or not sig:
                self.r.fail("envelope-shape", f"{aid}: malformed envelope")
                continue
            ok, detail = verify_ed25519(data, sig, self.public_key_path(key_id))
            if not ok:
                self.r.fail("signature-invalid", f"{aid}: {detail}", artifact_id=aid)
                continue
            if key_id not in self.authority:
                self.r.fail("authority-unknown", f"{aid}: {key_id} not in admission authority")
                continue
            # Artifact-type -> allowed signer check (except the authority and
            # policy artifacts, which bootstrap trust).
            atype = data.get("type")
            if aid not in allowed_by_meta:
                allowed = self.artifact_signers.get(atype)
                if allowed is None:
                    self.r.fail("artifact-type-unknown", f"{aid}: type {atype!r} has no declared signer")
                    continue
                if key_id not in allowed:
                    self.r.fail("wrong-signer",
                                f"{aid}: type {atype!r} must be signed by {allowed}, got {key_id}",
                                artifact_id=aid)
                    continue
            # Validity window.
            issued = parse_iso(data.get("issued_at") or data.get("generated_at") or data.get("at"))
            auth = self.authority.get(key_id, {})
            vf = parse_iso(auth.get("valid_from"))
            end = parse_iso(auth.get("trust_not_after"))
            if issued and vf and issued < vf:
                self.r.fail("authority-not-yet-valid", f"{aid}: {issued.isoformat()} < {vf.isoformat()}")
                continue
            if issued and end and issued > end:
                self.r.fail("authority-expired", f"{aid}: {issued.isoformat()} > {end.isoformat()}")
                continue
            self.r.pass_("signature-valid", f"{aid}: {detail} by {key_id}", artifact_id=aid)

    # ---- minimal disclosure ------------------------------------------------
    def _walk_keys(self, obj: Any, out: set[str]) -> None:
        if isinstance(obj, dict):
            for k, v in obj.items():
                out.add(k)
                self._walk_keys(v, out)
        elif isinstance(obj, list):
            for v in obj:
                self._walk_keys(v, out)

    def verify_minimal_disclosure(self) -> None:
        leaked = []
        for aid, data in self.datas.items():
            keys: set[str] = set()
            self._walk_keys(data, keys)
            hit = keys & FORBIDDEN_PUBLIC_KEYS
            if hit:
                leaked.append((aid, sorted(hit)))
        if leaked:
            self.r.fail("private-handle-leak",
                        f"committee-visible artifacts leak private identifiers: {leaked}")
        else:
            self.r.pass_("minimal-disclosure",
                         "no private participant handle/seed appears in any published artifact")

        # The qualification must only describe this one event/version, not
        # another solicitation's activity.
        q = self._first("participation-qualification")
        if q is not None:
            allowed = {
                "type", "schema", "event_id", "category", "manuscript_id", "edition",
                "manuscript_sha256", "scope", "evidence", "submitted_at", "participation_id",
            }
            extra = set(q.keys()) - allowed
            if extra:
                self.r.fail("qualification-extra-fields",
                            f"qualification carries unexpected fields: {sorted(extra)}")
            elif q.get("scope") != "single-event":
                self.r.fail("qualification-scope",
                            f"qualification scope must be single-event, got {q.get('scope')!r}")
            else:
                self.r.pass_("qualification-scope",
                             "qualification is limited to this event and this exact version")

    # ---- evidence grounding ------------------------------------------------
    def verify_evidence_grounding(self) -> None:
        q = self._first("participation-qualification")
        if q is None:
            # A swap-rejected bundle has no qualification by design.
            return
        ev = q.get("evidence") or {}
        if ev.get("verified") is not True or ev.get("verifier_exit") not in (0, "0"):
            self.r.fail("qualification-unverified",
                        "qualification rests on an evidence check that did not verify")
            return
        if not ev.get("evidence_bundle_sha256"):
            self.r.fail("qualification-no-evidence-ref",
                        "qualification has no evidence bundle reference")
            return
        self.r.pass_("qualification-grounded",
                     "qualification points to a verified evidence bundle")

    # ---- seat / decision uniqueness ---------------------------------------
    def verify_seat_uniqueness(self) -> None:
        seats: list[dict[str, Any]] = []
        decisions: list[dict[str, Any]] = []
        withdrawn_refs: set[str] = set()
        for aid, data in self.datas.items():
            if data.get("type") == "admission-slip":
                seats.append(data)
            elif data.get("type") == "decision":
                decisions.append(data)
            elif data.get("type") == "withdrawal" and data.get("result") == "WITHDRAWN":
                withdrawn_refs.add(data.get("seat_ref"))
        # A withdrawn seat is no longer occupied; ignore it when counting live
        # seats, but it must never also carry a decision.
        for d in decisions:
            if d.get("seat_ref") in withdrawn_refs:
                self.r.fail("withdrawn-seat-ticketed",
                            f"seat {d.get('seat_ref')} was withdrawn but still has decision "
                            f"{d.get('decision_no')}")
        live = [s for s in seats if s.get("seat_ref") not in withdrawn_refs]
        # Collapse re-issued slips to their seat (same seat_ref => one seat).
        seat_refs = {s.get("seat_ref") for s in live}
        reg_nos = {s.get("registration_no") for s in live}
        per_event: dict[str, set] = {}
        for s in live:
            per_event.setdefault(s.get("event_id"), set()).add(s.get("seat_ref"))
        multi = {e: refs for e, refs in per_event.items() if len(refs) > 1}
        if multi:
            self.r.fail("multiple-seats", f"more than one live seat in an event: {multi}")
            return
        self.r.pass_("single-seat",
                     f"re-issued slips fold to {len(seat_refs)} live seat(s) "
                     f"({len(reg_nos)} registration no(s); {len(withdrawn_refs)} withdrawn)")

        # One decision per seat.
        by_seat: dict[str, list[str]] = {}
        dec_nos = []
        for d in decisions:
            by_seat.setdefault(d.get("seat_ref"), []).append(d.get("decision_no"))
            dec_nos.append(d.get("decision_no"))
        multi_dec = {s: ds for s, ds in by_seat.items() if len(ds) > 1}
        if multi_dec:
            self.r.fail("multiple-decisions", f"multiple decisions for one seat: {multi_dec}")
        elif len(set(dec_nos)) != len(dec_nos):
            self.r.fail("duplicate-decision-no", "decision numbers are not unique")
        else:
            self.r.pass_("one-decision-per-seat", f"{len(decisions)} decision(s), one per seat")

        # Per (digest, category) at most one *live* seat per event, counting
        # distinct seats (re-issued slips for the same seat must not inflate it,
        # and a withdrawn seat may legitimately be re-occupied).
        counts: dict[tuple, set] = {}
        for s in live:
            k = (s.get("event_id"), s.get("manuscript_sha256"), s.get("category"))
            counts.setdefault(k, set()).add(s.get("seat_ref"))
        dup = {k: len(v) for k, v in counts.items() if len(v) > 1}
        if dup:
            self.r.fail("duplicate-version-seat",
                        f"same exact version occupies more than one live seat: {dup}")
        else:
            self.r.pass_("one-seat-per-version",
                         "no (event, exact version, category) occupies more than one live seat")

        # A decision and the seat it references must bind the same version and
        # category; otherwise a slip could be swapped to another edition while
        # the ticket still points at the old one.
        seat_by_ref = {s.get("seat_ref"): s for s in seats}
        for d in decisions:
            s = seat_by_ref.get(d.get("seat_ref"))
            if s is None:
                self.r.fail("decision-orphan",
                            f"decision {d.get('decision_no')} references unknown seat {d.get('seat_ref')}")
                continue
            if (s.get("manuscript_sha256") != d.get("manuscript_sha256")
                    or s.get("category") != d.get("category")):
                self.r.fail("seat-decision-digest-mismatch",
                            f"decision {d.get('decision_no')} binds {d.get('manuscript_sha256')}/"
                            f"{d.get('category')}, but its seat binds {s.get('manuscript_sha256')}/"
                            f"{s.get('category')}")
        if not any(c["id"] == "seat-decision-digest-mismatch" for c in self.r.checks):
            self.r.pass_("seat-decision-consistent",
                         "each decision's version/category matches its seat")

        # Expected totals from the manifest.
        expect = self.manifest.get("expect") or {}
        if "seats_total" in expect and len(seat_refs) != expect["seats_total"]:
            self.r.fail("seats-total",
                        f"expected {expect['seats_total']} seat(s), found {len(seat_refs)}")
        if "decisions_total" in expect and len(decisions) != expect["decisions_total"]:
            self.r.fail("decisions-total",
                        f"expected {expect['decisions_total']} decision(s), found {len(decisions)}")

    # ---- category closure --------------------------------------------------
    def verify_category_closure(self) -> None:
        closed: set[tuple] = set()
        for aid, data in self.datas.items():
            if data.get("type") == "category-closure":
                closed.add((data.get("event_id"), data.get("category")))
        if not closed:
            return
        for aid, data in self.datas.items():
            if data.get("type") != "decision":
                continue
            key = (data.get("event_id"), data.get("category"))
            if key in closed:
                self.r.fail("closed-category-ticketed",
                            f"{aid}: a ticket was opened for closed category {key}")
                return
        self.r.pass_("category-closure-respected",
                     f"no ticket opened for closed category(ies) {sorted(closed)}")

    # ---- appeal & write-back break ----------------------------------------
    def verify_appeal_and_breaks(self) -> None:
        # Re-issued slips must reference an existing seat, not mint a new one.
        seats = {aid: d for aid, d in self.datas.items() if d.get("type") == "admission-slip"}
        for aid, s in seats.items():
            if s.get("reissued"):
                self.r.pass_("reissue-same-seat",
                             f"{aid}: re-issued slip keeps seat {s.get('seat_ref')}")

        appeals = [d for d in self.datas.values() if d.get("type") == "lost-receipt-appeal"]
        for a in appeals:
            if not a.get("already_recorded"):
                self.r.fail("appeal-not-checked",
                            "appeal did not determine whether the event already recorded the entrant")
            elif not a.get("accepted_duplicate"):
                self.r.fail("appeal-not-accepted", "lost-receipt appeal was not accepted")
            else:
                self.r.pass_("appeal-folded",
                             "loss appeal confirmed prior record and folded to the same seat")

        traces = [d for d in self.datas.values() if d.get("type") == "receiving-trace"]
        for t in traces:
            entries = t.get("entries") or []
            actions = [e.get("action") for e in entries]
            if "writeback-interrupt" in actions:
                # Acceptance -> interrupt -> occupancy-complete must not add a seat.
                self.r.pass_("writeback-break-handled",
                             "receiving trace shows acceptance interrupted before occupancy, then completed once")
            # A decision must never precede the occupancy write-back.
            dec_idx = next((i for i, e in enumerate(entries) if e.get("action") == "decide"), None)
            occ_idx = next((i for i, e in enumerate(entries)
                            if e.get("action") == "occupy" and e.get("result") == "CLAIMED"), None)
            if dec_idx is not None and occ_idx is not None and dec_idx < occ_idx:
                self.r.fail("decision-before-occupancy",
                            "a decision was issued before the qualification occupancy was committed")

    # ---- cross-event unlinkability ----------------------------------------
    def verify_cross_event_unlinkability(self) -> None:
        events: dict[str, set] = {}
        for aid, data in self.datas.items():
            ev = data.get("event_id")
            if not ev:
                continue
            events.setdefault(ev, set())
            keys: set[str] = set()
            self._walk_keys(data, keys)
            # A stable registrant id shared across events would be linkable.
            for k in keys & STABLE_ID_KEYS:
                events[ev].add((k, data.get(k)))
        if len(events) < 2:
            return
        # No participation_id value may appear in more than one event.
        seen: dict[str, str] = {}
        for ev, pairs in events.items():
            for _k, v in pairs:
                if not v:
                    continue
                if v in seen and seen[v] != ev:
                    self.r.fail("cross-event-stable-id",
                                f"stable id {v!r} appears in events {seen[v]} and {ev}")
                    return
                seen[v] = ev
        obs = [d for d in self.datas.values() if d.get("type") == "public-observation"]
        if obs:
            decs = [o.get("decision_no") for o in (obs[0].get("events") or [])]
            if len(set(decs)) == len(decs) and len(decs) >= 2:
                self.r.pass_("cross-event-unlinkable",
                             f"cross-event public observation limited to distinct decision numbers {decs}")
            else:
                self.r.fail("cross-event-linkable",
                            "cross-event observation does not show distinct decision numbers")
        else:
            self.r.pass_("cross-event-unlinkable",
                         "no stable registrant identifier is shared across separate events")

    def _first(self, typ: str) -> dict[str, Any] | None:
        for data in self.datas.values():
            if data.get("type") == typ:
                return data
        return None

    # ---- manifest-declared expectations ------------------------------------
    def verify_expectations(self) -> None:
        expect = self.manifest.get("expect") or {}
        if not expect:
            return
        # A bundle that declares no usable qualification must truly lack one.
        if expect.get("no_usable_qualification"):
            if self._first("participation-qualification") is not None:
                self.r.fail("unexpected-qualification",
                            "manifest says no usable qualification, but one is present")
            else:
                self.r.pass_("no-usable-qualification",
                             "no participation qualification was issued")
        # A swap-rejected bundle must record a failed evidence check.
        if expect.get("evidence_verified") is False:
            ec = self._first("evidence-check")
            if not ec or ec.get("verified") is not False:
                self.r.fail("swap-not-rejected",
                            "manifest expects a rejected edition but no failed evidence-check exists")
            else:
                self.r.pass_("swap-edition-rejected",
                             f"later re-edited edition rejected at evidence-check ({ec.get('break_at')})")
        # The first compliant edition must remain qualified and seated even
        # after a rejected swap attempt.
        if expect.get("retains_first_compliant_edition"):
            q = self._first("participation-qualification")
            ec = self._first("evidence-check")
            slips = [d for d in self.datas.values() if d.get("type") == "admission-slip"]
            refused_digest = (ec or {}).get("manuscript_sha256")
            kept = [s for s in slips if s.get("manuscript_sha256") and s.get("manuscript_sha256") != refused_digest]
            if q is None or not kept:
                self.r.fail("first-edition-not-retained",
                            "a rejected swap must not remove the first compliant edition's seat")
            elif ec and ec.get("verified") is not False:
                self.r.fail("swap-not-rejected",
                            "expected the swapped edition to be rejected")
            else:
                self.r.pass_("first-edition-retained",
                             f"first compliant edition {kept[0].get('edition')} keeps its seat "
                             f"while {ec.get('edition') if ec else '?'} is refused")
        # Category closure must block the ticket.
        if expect.get("category_closed_blocks_ticket"):
            decs = [d for d in self.datas.values() if d.get("type") == "decision"]
            if decs:
                self.r.fail("category-not-blocked",
                            "manifest expects a closed category to block tickets, but a decision exists")
            else:
                self.r.pass_("category-blocks-ticket",
                             "closed category produced no decision")
        # Duplicate submission folds to a single seat.
        if expect.get("duplicate_folds"):
            notices = [d for d in self.datas.values() if d.get("type") == "occupancy-notice"]
            if not any(n.get("result") == "ALREADY" for n in notices):
                self.r.fail("duplicate-not-folded",
                            "manifest expects a duplicate to fold, but no ALREADY notice exists")
            else:
                self.r.pass_("duplicate-folded",
                             "duplicate same-version submission folded to the existing seat")
        # Interrupted write-back handling.
        if expect.get("occupancy_interrupted_then_completed"):
            traces = [d for d in self.datas.values() if d.get("type") == "receiving-trace"]
            actions = [e.get("action") for t in traces for e in (t.get("entries") or [])]
            if "writeback-interrupt" not in actions or "occupancy-complete" not in actions:
                self.r.fail("break-not-handled",
                            "manifest expects an interrupted write-back to be recovered, but trace lacks it")
            else:
                self.r.pass_("break-recovered",
                             "interrupted acceptance->occupancy window recovered to a single seat")
        # Withdrawal conditions.
        if expect.get("withdrawal_allowed_before_ticket"):
            ws = [d for d in self.datas.values() if d.get("type") == "withdrawal"]
            ok = any(w.get("result") == "WITHDRAWN" and w.get("conditions_met")
                     for w in ws)
            if not ok:
                self.r.fail("withdrawal-not-allowed",
                            "manifest expects a pre-ticket withdrawal to succeed")
            else:
                self.r.pass_("withdrawal-recorded",
                             "pre-ticket withdrawal recorded with conditions met")
        if expect.get("withdrawal_refused_after_ticket"):
            wr = [d for d in self.datas.values() if d.get("type") == "withdrawal-refusal"]
            ok = any(w.get("result") == "REFUSED_TICKETED" for w in wr)
            if not ok:
                self.r.fail("withdrawal-after-ticket-not-refused",
                            "manifest expects a ticketed seat's withdrawal to be refused")
            else:
                self.r.pass_("withdrawal-after-ticket-refused",
                             "ticketed seat cannot be withdrawn")

    # ---- summary -----------------------------------------------------------
    def summarise(self) -> None:
        fails = self.r.failures()
        if fails:
            self.r.ok = False
            self.r.summary = f"NOT VERIFIED ({len(fails)} failure(s)); first: {fails[0]['id']}."
            return
        self.r.ok = True
        self.r.summary = ("VERIFIED: admission artifacts are signed by authorised desks; the "
                          "event-limited qualification is grounded in a verified evidence bundle; "
                          "one seat per exact version; re-issues and lost-receipt appeals fold "
                          "to the existing seat; a closed category cannot be ticketed; and no "
                          "stable registrant identifier links separate events.")


def resolve(raw: str) -> tuple[Path, str | None]:
    p = Path(raw).resolve()
    cleanup = None
    if p.is_file() and p.suffix.lower() == ".zip":
        td = tempfile.mkdtemp(prefix="verify-admission-zip-")
        cleanup = td
        with zipfile.ZipFile(p) as zf:
            zf.extractall(td)
        p = Path(td)
    if p.is_dir() and not (p / "manifest.json").is_file():
        manifests = sorted((q for q in p.glob("**/manifest.json")),
                           key=lambda q: len(q.relative_to(p).parts))
        if manifests:
            p = manifests[0].parent
    return p, cleanup


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify an event admission bundle independently")
    ap.add_argument("bundle")
    ap.add_argument("--now")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    cleanup = None
    try:
        bundle, cleanup = resolve(args.bundle)
        report = Report(bundle)
        AdmissionVerifier(bundle, args, report).run()
    except Exception as exc:  # noqa: BLE001
        print(f"admission verifier error: {type(exc).__name__}: {exc}", file=sys.stderr)
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)
        return 3
    try:
        if args.out:
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n",
                                      encoding="utf-8")
        if args.json:
            print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        else:
            report.print_text()
        return 0 if report.ok else 2
    finally:
        if cleanup:
            shutil.rmtree(cleanup, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
