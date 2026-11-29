"""Branch-side (分台) in-use duty paper, correction intake, and sign-back.

This module models the *branch* that has signed for a duty paper.  It keeps,
durably on disk:

* every signed-received paper version (its provenance), with exactly one
  *current base*,
* locally committed on-site contact seats and whether the current duty desk
  currently allows adjustment,
* corrections accepted from an ordinary correction intake,
* delivery style (``field_signed`` or ``whole_page``) and the external
  publication boundary,
* open conflicts awaiting an authorised person, and
* justified "not applicable" notices.

Exactly one paper per duty period is the *in-use true copy*.  Local contact
seats never silently revert to the issuance default on export or reopen, and a
signed-back whole page never silently overwrites a value the site committed
after the page's preparation snapshot.

Field authority
---------------
* ``time``         — issuing desk may correct; branch may also fill it locally,
* ``locker_id``    — issuing desk only,
* ``contact_slot`` — branch only, and may leave the locker only when the
  change order explicitly approved it for external transfer.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .canonical import sha256_text
from .correction import (
    BRANCH_FIELDS,
    CONTACT_FIELD,
    ISSUER_FIELDS,
    LOCKER_FIELD,
    PAPER_COLUMNS,
    TIME_FIELD,
    CorrectionError,
    canonical_value,
    parse_rows,
    render_rows,
    verify_correction,
)
from .protocol import verify_artifact
from .receiver import _atomic_write_json, _load_json, utc_now
from .sealer import ReceiptError, TestSealer

DELIVERY_MODES = ("field_signed", "whole_page")
PREPARED_SCHEMA = "duty-tape.prepared-external/v1"
SIGNBACK_SCHEMA = "duty-tape.signback/v1"


class BranchError(RuntimeError):
    pass


def _person_key(period: str, shift: Optional[str], person_id: str) -> str:
    return f"{period}\x1f{shift or ''}\x1f{person_id}"


def _row_from_paper(body: str, period: str, shift: Optional[str], person_id: str) -> Dict[str, str]:
    for row in parse_rows(body):
        if (
            row.get("date") == period
            and row.get("person_id") == person_id
            and (shift is None or row.get("shift") == shift)
        ):
            return row
    raise BranchError(
        f"paper has no row for period={period!r} shift={shift!r} person={person_id!r}"
    )


class BranchDesk:
    """A single branch's durable view over duty papers."""

    def __init__(
        self,
        root: str | os.PathLike[str],
        *,
        branch: str,
        sealer: TestSealer | None = None,
        clock=utc_now,
    ) -> None:
        self.root = Path(root)
        self.branch = branch
        self.sealer = sealer or TestSealer()
        self.clock = clock

        self.received_path = self.root / "received.json"
        self.local_path = self.root / "local.json"
        self.corrections_path = self.root / "corrections.json"
        self.conflicts_path = self.root / "conflicts.json"
        self.notices_path = self.root / "notices.json"
        self.publication_path = self.root / "publication.json"
        self.in_use_csv = self.root / "in_use.csv"
        self.in_use_meta = self.root / "in_use.json"

        self.root.mkdir(parents=True, exist_ok=True)
        for p, default in (
            (self.received_path, {"base_digest": None, "versions": []}),
            (self.local_path, {"revision": 0, "adjust_allowed": True, "overrides": {}}),
            (self.corrections_path, {"applied": []}),
            (self.conflicts_path, {"conflicts": []}),
            (self.notices_path, {"notices": []}),
            (self.publication_path, {"published_revision": None, "delivery": "whole_page", "prepared": []}),
        ):
            if not p.exists():
                _atomic_write_json(p, default)

        # Rebuild the in-use paper from durable facts so a reopen can never
        # silently fall back to the issuance default.
        self._rebuild_in_use()

    # ------------------------------------------------------------------ state

    def _received(self) -> Dict[str, Any]:
        return _load_json(self.received_path, {"base_digest": None, "versions": []})

    def _local(self) -> Dict[str, Any]:
        return _load_json(self.local_path, {"revision": 0, "adjust_allowed": True, "overrides": {}})

    def _corrections(self) -> Dict[str, Any]:
        return _load_json(self.corrections_path, {"applied": []})

    def _conflicts(self) -> Dict[str, Any]:
        return _load_json(self.conflicts_path, {"conflicts": []})

    def _notices(self) -> Dict[str, Any]:
        return _load_json(self.notices_path, {"notices": []})

    def _publication(self) -> Dict[str, Any]:
        return _load_json(
            self.publication_path,
            {"published_revision": None, "delivery": "whole_page", "prepared": []},
        )

    def _bump_revision(self) -> int:
        local = self._local()
        local["revision"] = int(local.get("revision", 0)) + 1
        _atomic_write_json(self.local_path, local)
        return local["revision"]

    # --------------------------------------------------------------- receive

    def receive_paper(self, artifact: Dict[str, Any]) -> Dict[str, Any]:
        """Record a newly signed-received paper; becomes the current base.

        If a base already exists for the same duty period we keep it only when
        the new paper is substantively the same paper (same digest).  A
        same-name paper with a different digest replaces the base only as an
        explicit reception, never implicitly through a correction.
        """
        verify_artifact(artifact, self.sealer)
        if artifact["header"]["kind"] != "duty":
            raise BranchError("a branch signs for a duty paper, not another kind")
        received = self._received()
        digest = artifact["digest"]
        versions = received.get("versions", [])
        if not any(v.get("digest") == digest for v in versions):
            versions.append(
                {
                    "digest": digest,
                    "artifact_id": artifact["artifact_id"],
                    "batch": artifact["header"]["batch"],
                    "generation": artifact["header"]["generation"],
                    "body": artifact["body"],
                    "received_at": self.clock(),
                }
            )
        received["versions"] = versions
        received["base_digest"] = digest
        # A fresh signed reception resets derived corrections but keeps local
        # contact seats: the site's committed seat survives paper re-receipt.
        _atomic_write_json(self.received_path, received)
        corr = self._corrections()
        corr["applied"] = []
        _atomic_write_json(self.corrections_path, corr)
        self._rebuild_in_use()
        return {
            "status": "received",
            "base_digest": digest,
            "signed_versions": len(versions),
            "in_use": self.in_use_summary(),
        }

    def base_version(self) -> Dict[str, Any]:
        received = self._received()
        digest = received.get("base_digest")
        if not digest:
            raise BranchError("no paper has been signed for at this branch")
        for v in received.get("versions", []):
            if v.get("digest") == digest:
                return v
        raise BranchError("base paper version is missing from the received set")

    # ------------------------------------------------------------- local seats

    def set_adjust_allowed(self, allowed: bool) -> Dict[str, Any]:
        local = self._local()
        local["adjust_allowed"] = bool(allowed)
        _atomic_write_json(self.local_path, local)
        return {"adjust_allowed": local["adjust_allowed"]}

    def _latest_issuer_commit(self, period: str, shift: Optional[str], person_id: str, field: str) -> Optional[Dict[str, Any]]:
        latest = None
        for rec in self._corrections().get("applied", []):
            if rec.get("period") != period or rec.get("person_id") != person_id:
                continue
            if shift is not None and rec.get("shift") != shift:
                continue
            if field not in rec.get("applied_to_in_use", []):
                continue
            if field not in rec.get("corrected", {}):
                continue
            latest = {
                "value": canonical_value(field, rec["corrected"][field]),
                "revision": rec.get("revision", 0),
                "change_id": rec.get("change_id"),
            }
        return latest

    def _commit_local(
        self,
        *,
        field: str,
        period: str,
        person_id: str,
        value: str,
        authority: str,
        shift: Optional[str],
    ) -> Dict[str, Any]:
        local = self._local()
        if not local.get("adjust_allowed", True):
            raise BranchError("the current duty desk does not allow adjustment")
        if not authority:
            raise BranchError("a local change needs an authority")
        base = self.base_version()
        row = _row_from_paper(base["body"], period, shift, person_id)

        norm = canonical_value(field, value)
        revision = self._bump_revision()
        local = self._local()
        key = _person_key(period, shift, person_id)
        overrides = local.setdefault("overrides", {}).setdefault(key, {})
        overrides[field] = {
            "value": norm,
            "revision": revision,
            "source": "local",
            "authority": authority,
            "committed_at": self.clock(),
            "base_value": row.get(field, ""),
        }
        _atomic_write_json(self.local_path, local)

        # If the issuing desk already has a genuine correction on this same
        # field with a different value, both parties legally own the field and
        # the disagreement must go to an authorised adjudicator.  We never
        # silently drop either value.
        issuer = self._latest_issuer_commit(period, shift, person_id, field)
        conflict = None
        if issuer is not None and issuer["value"] != norm:
            conflict = self._make_conflict(
                period, shift, person_id, field,
                left={"source": "issuer", "value": issuer["value"],
                      "change_id": issuer.get("change_id")},
                right={"source": "local", "value": norm, "revision": revision,
                       "authority": authority},
            )
            conflicts = self._conflicts()
            conflicts["conflicts"].append(conflict)
            _atomic_write_json(self.conflicts_path, conflicts)

        self._rebuild_in_use()
        result = {
            "status": "local_committed",
            "field": field,
            "value": norm,
            "revision": revision,
            "in_use": self.in_use_summary(period=period, person_id=person_id, shift=shift),
        }
        if conflict is not None:
            result["status"] = "conflict"
            result["needs_review"] = [field]
            result["conflicts"] = [conflict]
        return result

    def set_local_contact(
        self,
        *,
        period: str,
        person_id: str,
        value: str,
        authority: str,
        shift: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Commit an on-site contact seat, subject to the current policy."""
        return self._commit_local(
            field=CONTACT_FIELD, period=period, person_id=person_id,
            value=value, authority=authority, shift=shift,
        )

    def set_local_time(
        self,
        *,
        period: str,
        person_id: str,
        value: str,
        authority: str,
        shift: Optional[str] = None,
    ) -> Dict[str, Any]:
        """The site also holds authority to fill ``time``; commit it locally."""
        return self._commit_local(
            field=TIME_FIELD, period=period, person_id=person_id,
            value=value, authority=authority, shift=shift,
        )

    # ------------------------------------------------------- correction intake

    def intake_correction(
        self,
        handoff: Dict[str, Any],
        *,
        contract_allows: bool = True,
    ) -> Dict[str, Any]:
        """Ordinary correction intake.

        Returns one of an applied in-use paper, a reviewable conflict, or a
        justified not-applicable notice.
        """
        try:
            payload = verify_correction(handoff, self.sealer)
        except (ReceiptError, CorrectionError) as e:
            return self._not_applicable("invalid", f"handoff failed verification: {e}")

        base = self.base_version()
        original = payload.get("original", {})
        target = payload.get("target", {})

        # Provenance: the correction must pin exactly the paper this branch
        # signed for.  A substantively different same-name paper cannot amend
        # the in-use paper.
        if original.get("digest") != base["digest"]:
            return self._not_applicable(
                "provenance_mismatch",
                "correction references a different original paper than the one "
                "signed for at this branch",
                details={"correction_original": original.get("digest"), "base": base["digest"]},
            )

        # Applicability target.
        if target.get("branch") not in (None, self.branch):
            return self._not_applicable(
                "target_branch_mismatch",
                f"correction targets branch {target.get('branch')!r}, not {self.branch!r}",
            )
        period = target.get("period")
        shift = target.get("shift")
        person_id = target.get("person_id")
        try:
            row = _row_from_paper(base["body"], period, shift, person_id)
        except BranchError as e:
            return self._not_applicable("target_row_missing", str(e))

        if not contract_allows:
            return self._not_applicable(
                "contract_disallows",
                "the selected change order does not permit processing here",
            )

        corrected = payload["corrected"]
        approved = set(payload.get("approved_external", []))
        original_meaning = payload.get("original_meaning", {})
        key = _person_key(period, shift, person_id)

        # Stage issuer commits per field, detecting clashes with a conflicting
        # local commitment (both post-base, different values).
        local = self._local()
        overrides = local.get("overrides", {}).get(key, {})
        conflicts = self._conflicts()
        staged: Dict[str, Any] = {}
        new_conflicts: List[Dict[str, Any]] = []

        for field, value in corrected.items():
            value = canonical_value(field, value)
            issuer_commit = {"value": value, "source": "issuer", "change_id": payload["change_id"]}
            local_commit = overrides.get(field)
            if local_commit is not None and local_commit["value"] != value:
                conflict = self._make_conflict(
                    period, shift, person_id, field,
                    left={"source": "issuer", "value": value, "change_id": payload["change_id"]},
                    right={"source": "local", "value": local_commit["value"],
                           "revision": local_commit["revision"], "authority": local_commit.get("authority")},
                )
                new_conflicts.append(conflict)
            else:
                staged[field] = issuer_commit

        # Persist the correction record regardless, so provenance is auditable.
        corr = self._corrections()
        revision = self._bump_revision()
        corr["applied"].append(
            {
                "change_id": payload["change_id"],
                "revision": revision,
                "period": period,
                "shift": shift,
                "person_id": person_id,
                "corrected": corrected,
                "original_meaning": original_meaning,
                "approved_external": sorted(approved),
                "applied_to_in_use": sorted(staged),
                "conflicted": sorted({c["field"] for c in new_conflicts}),
                "row_original": {f: row.get(f, "") for f in corrected},
            }
        )
        _atomic_write_json(self.corrections_path, corr)

        if new_conflicts:
            conflicts["conflicts"].extend(new_conflicts)
            _atomic_write_json(self.conflicts_path, conflicts)

        self._rebuild_in_use()

        if new_conflicts:
            return {
                "status": "conflict",
                "change_id": payload["change_id"],
                "needs_review": [c["field"] for c in new_conflicts],
                "conflicts": new_conflicts,
                "applied_fields": sorted(staged),
                "in_use": self.in_use_summary(period=period, person_id=person_id, shift=shift),
            }
        return {
            "status": "applied",
            "change_id": payload["change_id"],
            "applied_fields": sorted(staged),
            "in_use": self.in_use_summary(period=period, person_id=person_id, shift=shift),
        }

    def _make_conflict(
        self,
        period: str,
        shift: Optional[str],
        person_id: str,
        field: str,
        *,
        left: Dict[str, Any],
        right: Dict[str, Any],
    ) -> Dict[str, Any]:
        return {
            "id": f"conflict-{period}-{person_id}-{field}-{len(self._conflicts().get('conflicts', [])) + 1}",
            "period": period,
            "shift": shift,
            "person_id": person_id,
            "field": field,
            "candidates": [left, right],
            "status": "open",
            "created_at": self.clock(),
        }

    def _not_applicable(self, reason: str, message: str, *, details: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        notices = self._notices()
        notice = {
            "reason": reason,
            "message": message,
            "details": details or {},
            "at": self.clock(),
        }
        notices["notices"].append(notice)
        _atomic_write_json(self.notices_path, notices)
        return {"status": "not_applicable", "reason": reason, "message": message, "details": details or {}}

    # --------------------------------------------------------------- conflicts

    def resolve_conflict(self, conflict_id: str, *, value: str, authority: str) -> Dict[str, Any]:
        conflicts = self._conflicts()
        target = None
        for c in conflicts["conflicts"]:
            if c["id"] == conflict_id:
                target = c
                break
        if target is None:
            raise BranchError(f"unknown conflict {conflict_id!r}")
        if target["status"] != "open":
            raise BranchError(f"conflict {conflict_id!r} is already {target['status']}")
        if not any(c["value"] == canonical_value(target["field"], value) for c in target["candidates"]):
            raise BranchError(
                f"resolution {value!r} is not one of the conflicting values "
                f"{[c['value'] for c in target['candidates']]}"
            )
        if not authority:
            raise BranchError("resolution needs an authority")
        target["status"] = "resolved"
        target["resolution"] = {
            "value": canonical_value(target["field"], value),
            "authority": authority,
            "resolved_at": self.clock(),
        }
        _atomic_write_json(self.conflicts_path, conflicts)
        self._rebuild_in_use()
        return {
            "status": "resolved",
            "conflict_id": conflict_id,
            "field": target["field"],
            "value": target["resolution"]["value"],
            "in_use": self.in_use_summary(
                period=target["period"], person_id=target["person_id"], shift=target["shift"]
            ),
        }

    def open_conflicts(self) -> List[Dict[str, Any]]:
        return [c for c in self._conflicts().get("conflicts", []) if c["status"] == "open"]

    # -------------------------------------------------------------- delivery

    def set_delivery(self, mode: str, *, period: Optional[str] = None) -> Dict[str, Any]:
        """Choose a delivery style; a branch may support both in general.

        If ``period`` is supplied, this pins that period's delivery.  Passing
        only ``mode`` sets the default for periods not yet pinned.
        """
        if mode not in DELIVERY_MODES:
            raise BranchError(f"unknown delivery mode {mode!r}")
        pub = self._publication()
        if period is None:
            pub["delivery"] = mode
        else:
            locks = pub.setdefault("period_delivery", {})
            existing = locks.get(period)
            if existing is not None and existing != mode:
                raise BranchError(
                    f"period {period!r} already uses {existing!r} as its in-use true "
                    f"copy; cannot switch to {mode!r}"
                )
            locks[period] = mode
            pub["delivery"] = mode
        _atomic_write_json(self.publication_path, pub)
        return {"delivery": pub.get("delivery"), "period": period,
                "period_delivery": pub.get("period_delivery", {})}

    def _assert_period_delivery(self, period: str) -> str:
        """Return the delivery mode for ``period``, locking it on first use.

        One duty period may only have one delivery style as its in-use true
        copy.  The first delivery operation on a period pins the choice.
        """
        pub = self._publication()
        locks = pub.setdefault("period_delivery", {})
        mode = locks.get(period)
        if mode is None:
            mode = pub.get("delivery", "whole_page")
            locks[period] = mode
            _atomic_write_json(self.publication_path, pub)
        return mode

    def prepare_external(
        self,
        *,
        period: str,
        person_id: str,
        approved_external: Sequence[str],
        change_id: Optional[str] = None,
        shift: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Mark the seen version and build the external, seal-verified view.

        This write is the *external publication boundary*: the prepared
        document records ``seen_revision`` so a sign-back can never smuggle a
        value registered after the site committed a newer one.  Only approved
        branch fields leave the locker.  Unapproved contact seats are never
        included.
        """
        base = self.base_version()
        _row_from_paper(base["body"], period, shift, person_id)
        approved = set(approved_external)
        mode = self._assert_period_delivery(period)
        if mode != "whole_page":
            raise BranchError(
                f"period {period!r} uses {mode!r} delivery as its in-use true copy; "
                "a whole-page external preparation is not the chosen style"
            )

        resolution = self._effective_for(period, shift, person_id)
        if resolution["has_open_conflict"]:
            raise BranchError(
                "cannot prepare an external version while a field is in open conflict: "
                + ", ".join(resolution["conflicted_fields"])
            )

        fields: Dict[str, Any] = {}
        for field, info in resolution["fields"].items():
            if field in ISSUER_FIELDS:
                fields[field] = {"value": info["value"], "revision": info["revision"]}
            elif field in BRANCH_FIELDS and field in approved:
                fields[field] = {"value": info["value"], "revision": info["revision"]}
            # Unapproved branch fields simply do not leave the locker.

        seen_revision = int(self._local().get("revision", 0))
        doc = {
            "schema": PREPARED_SCHEMA,
            "branch": self.branch,
            "base_digest": base["digest"],
            "period": period,
            "shift": shift,
            "person_id": person_id,
            "change_id": change_id,
            "seen_revision": seen_revision,
            "approved_external": sorted(approved),
            "fields": fields,
            "prepared_at": self.clock(),
        }
        sealed = self.sealer.seal(doc)

        pub = self._publication()
        pub["published_revision"] = seen_revision
        pub["prepared"].append(
            {
                "change_id": change_id,
                "period": period,
                "person_id": person_id,
                "shift": shift,
                "approved_external": sorted(approved),
                "seen_revision": seen_revision,
                "base_digest": base["digest"],
                "fields": fields,
            }
        )
        _atomic_write_json(self.publication_path, pub)
        return {"status": "prepared", "prepared": sealed}

    def _publication_boundary(self) -> Optional[int]:
        return self._publication().get("published_revision")

    def export_external(self, prepared: Dict[str, Any]) -> Dict[str, Any]:
        """Return only the approved, already-prepared external fields.

        This is the out-of-locker view; unapproved contact seats are absent by
        construction because they were never placed in ``prepared.fields``.
        """
        payload = self.sealer.verify(prepared)
        if payload.get("schema") != PREPARED_SCHEMA:
            raise BranchError("not a prepared external document")
        return {
            "branch": payload["branch"],
            "period": payload["period"],
            "person_id": payload["person_id"],
            "seen_revision": payload["seen_revision"],
            "approved_external": payload["approved_external"],
            "fields": payload["fields"],
        }

    # -------------------------------------------------------------- sign back

    def receive_signed_back(self, signed: Dict[str, Any]) -> Dict[str, Any]:
        """Merge a whole-page sign-back without clobbering newer local edits.

        For every field in the signed page we compare against the local
        revision snapshot it was prepared from.  If the site committed a
        different value after that snapshot, the signed value is stale: it is
        *not* applied, a re-sign conflict is raised, and the site's value is
        kept.  Non-conflicting fields (e.g. a time correction) are applied.
        """
        payload = self.sealer.verify(signed)
        if payload.get("schema") != SIGNBACK_SCHEMA:
            raise BranchError("not a whole-page sign-back")
        if payload.get("branch") not in (None, self.branch):
            return self._not_applicable(
                "target_branch_mismatch",
                f"signed-back page targets branch {payload.get('branch')!r}",
            )

        base = self.base_version()
        if payload.get("base_digest") != base["digest"]:
            return self._not_applicable(
                "provenance_mismatch",
                "signed-back page is for a different original paper",
            )

        period = payload["period"]
        shift = payload.get("shift")
        person_id = payload["person_id"]
        mode = self._assert_period_delivery(period)
        if mode != "whole_page":
            return self._not_applicable(
                "delivery_mismatch",
                f"period {period!r} uses {mode!r}, not a whole-page sign-back",
            )
        key = _person_key(period, shift, person_id)
        seen_revision = int(payload["seen_revision"])
        signed_fields = payload["fields"]

        local = self._local()
        overrides = local.get("overrides", {}).get(key, {})
        conflicts = self._conflicts()
        applied: List[str] = []
        stale: List[Dict[str, Any]] = []

        for field, info in signed_fields.items():
            value = canonical_value(field, info["value"])
            local_commit = overrides.get(field)
            # A local value committed after the preparation snapshot, with a
            # different value, wins and blocks the signed page for this field.
            if (
                local_commit is not None
                and int(local_commit["revision"]) > seen_revision
                and local_commit["value"] != value
            ):
                conflict = self._make_conflict(
                    period, shift, person_id, field,
                    left={"source": "signback", "value": value,
                          "seen_revision": seen_revision, "change_id": payload.get("change_id")},
                    right={"source": "local", "value": local_commit["value"],
                           "revision": local_commit["revision"], "authority": local_commit.get("authority")},
                )
                conflict["needs_resign"] = True
                conflict["resign_owner"] = "issuing-desk"
                conflicts["conflicts"].append(conflict)
                stale.append(conflict)
                continue
            # Otherwise the signed value applies; record it as an issuer commit
            # at a revision after the site's snapshot so the merge is monotone.
            revision = self._bump_revision()
            local = self._local()
            overrides = local.setdefault("overrides", {}).setdefault(key, {})
            overrides[field] = {
                "value": value,
                "revision": revision,
                "source": "signback",
                "change_id": payload.get("change_id"),
                "committed_at": self.clock(),
            }
            applied.append(field)

        _atomic_write_json(self.local_path, local)
        _atomic_write_json(self.conflicts_path, conflicts)
        self._rebuild_in_use()

        result: Dict[str, Any] = {
            "change_id": payload.get("change_id"),
            "applied_fields": applied,
            "stale_fields": [c["field"] for c in stale],
            "in_use": self.in_use_summary(period=period, person_id=person_id, shift=shift),
        }
        if stale:
            result["status"] = "partial_conflict"
            result["needs_resign"] = [
                {"field": c["field"], "owner": c["resign_owner"], "conflict_id": c["id"]}
                for c in stale
            ]
            result["conflicts"] = stale
        else:
            result["status"] = "applied"
        return result

    def sign_back(
        self,
        prepared: Dict[str, Any],
        *,
        overrides: Optional[Dict[str, str]] = None,
        signer: str = "issuing-desk",
        signed_at: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Issuing-desk side: sign the prepared page back to the branch.

        Issuer-owned fields may be overridden (e.g. the time correction).
        Branch-owned fields may only travel if they were approved for external
        transfer at preparation time.  Unapproved contact seats cannot be
        introduced here.
        """
        payload = self.sealer.verify(prepared)
        if payload.get("schema") != PREPARED_SCHEMA:
            raise BranchError("not a prepared external document")
        approved = set(payload.get("approved_external", []))
        fields = {k: dict(v) for k, v in payload["fields"].items()}

        for field, value in (overrides or {}).items():
            if field in BRANCH_FIELDS and field not in approved:
                raise BranchError(
                    f"branch field {field!r} was not approved to leave the locker"
                )
            if field in BRANCH_FIELDS:
                # The branch owns the value; the issuer carries it verbatim and
                # cannot substitute its own.
                if canonical_value(field, value) != fields[field]["value"]:
                    raise BranchError(
                        f"issuer cannot change branch-owned field {field!r}"
                    )
                continue
            if field not in ISSUER_FIELDS:
                raise BranchError(f"issuer cannot set field {field!r}")
            fields[field] = {
                "value": canonical_value(field, value),
                "revision": fields.get(field, {}).get("revision", payload["seen_revision"]),
                "set_by": "issuing-desk",
            }

        doc = {
            "schema": SIGNBACK_SCHEMA,
            "change_id": payload.get("change_id"),
            "branch": payload["branch"],
            "period": payload["period"],
            "shift": payload.get("shift"),
            "person_id": payload["person_id"],
            "base_digest": payload.get("base_digest"),
            "seen_revision": payload["seen_revision"],
            "fields": fields,
            "signer": signer,
            "signed_at": signed_at or self.clock(),
        }
        return self.sealer.seal(doc)

    # ---------------------------------------------------------- in-use paper

    def _effective_for(self, period: str, shift: Optional[str], person_id: str) -> Dict[str, Any]:
        """Compute effective field values from base + corrections + locals."""
        base = self.base_version()
        row = _row_from_paper(base["body"], period, shift, person_id)
        key = _person_key(period, shift, person_id)

        local = self._local()
        overrides = local.get("overrides", {}).get(key, {})
        corr = self._corrections()

        # Latest issuer correction per field for this person.
        issuer_commits: Dict[str, Dict[str, Any]] = {}
        for rec in corr.get("applied", []):
            if (
                rec.get("period") == period
                and rec.get("person_id") == person_id
                and (shift is None or rec.get("shift") == shift)
            ):
                for field, value in rec.get("corrected", {}).items():
                    if field in rec.get("applied_to_in_use", []):
                        issuer_commits[field] = {
                            "value": canonical_value(field, value),
                            "revision": rec.get("revision", 0),
                            "source": "issuer",
                            "change_id": rec.get("change_id"),
                        }

        # Resolutions from conflicts.
        resolutions: Dict[str, Dict[str, Any]] = {}
        conflicted_fields: List[str] = []
        for c in self._conflicts().get("conflicts", []):
            if c.get("period") != period or c.get("person_id") != person_id:
                continue
            if shift is not None and c.get("shift") != shift:
                continue
            if c["status"] == "open":
                conflicted_fields.append(c["field"])
            elif c["status"] == "resolved":
                resolutions[c["field"]] = c["resolution"]

        fields: Dict[str, Any] = {}
        all_fields = set(PAPER_COLUMNS) | set(overrides) | set(issuer_commits)
        for field in all_fields:
            base_val = row.get(field, "")
            issuer = issuer_commits.get(field)
            localc = overrides.get(field)
            chosen: Dict[str, Any]
            if field in resolutions:
                chosen = {
                    "value": resolutions[field]["value"],
                    "revision": max(
                        issuer["revision"] if issuer else 0,
                        localc["revision"] if localc else 0,
                    ),
                    "source": "resolution",
                    "resolved_by": resolutions[field].get("authority"),
                }
            elif issuer is not None and localc is not None and issuer["value"] != localc["value"]:
                # Open cross-source clash: keep the site's latest commitment as
                # the effective value, never silently reverting it.
                chosen = {
                    "value": localc["value"],
                    "revision": localc["revision"],
                    "source": "local",
                    "pending_conflict": True,
                    "correction_value": issuer["value"],
                }
            elif localc is not None:
                chosen = {
                    "value": localc["value"],
                    "revision": localc["revision"],
                    "source": localc.get("source", "local"),
                }
            elif issuer is not None:
                chosen = issuer
            else:
                chosen = {"value": base_val, "revision": 0, "source": "base"}
            fields[field] = chosen

        return {
            "row": row,
            "fields": fields,
            "has_open_conflict": bool(conflicted_fields),
            "conflicted_fields": conflicted_fields,
        }

    def _rebuild_in_use(self) -> None:
        received = self._received()
        if not received.get("base_digest"):
            return
        base = self.base_version()
        rows = parse_rows(base["body"])
        # Enumerate person keys seen in base + any overrides/corrections.
        keys: List[Tuple[str, Optional[str], str]] = []
        seen = set()
        for r in rows:
            k = (r.get("date", ""), r.get("shift") or None, r.get("person_id", ""))
            if k not in seen:
                seen.add(k)
                keys.append(k)
        for rec in self._corrections().get("applied", []):
            k = (rec["period"], rec.get("shift") or None, rec["person_id"])
            if k not in seen:
                seen.add(k)
                keys.append(k)

        out_rows: List[Dict[str, str]] = []
        meta: Dict[str, Any] = {"periods": {}, "generated_at": self.clock()}
        for period, shift, person_id in keys:
            eff = self._effective_for(period, shift, person_id)
            row = dict(eff["row"])
            for field, info in eff["fields"].items():
                row[field] = info["value"]
            out_rows.append(row)
            meta["periods"][_person_key(period, shift, person_id)] = {
                "period": period,
                "shift": shift,
                "person_id": person_id,
                "fields": {
                    f: {
                        "value": i["value"],
                        "source": i["source"],
                        "revision": i["revision"],
                        **({"pending_conflict": True, "correction_value": i["correction_value"]}
                           if i.get("pending_conflict") else {}),
                    }
                    for f, i in eff["fields"].items()
                },
                "conflicted_fields": eff["conflicted_fields"],
            }
        body = render_rows(out_rows)
        self.in_use_csv.write_text(body, encoding="utf-8")
        meta["body_sha256"] = sha256_text(body)
        meta["base_digest"] = base["digest"]
        _atomic_write_json(self.in_use_meta, meta)

    def in_use_paper(self) -> Dict[str, Any]:
        meta = _load_json(self.in_use_meta, None)
        if meta is None:
            raise BranchError("no in-use paper has been composed yet")
        text = self.in_use_csv.read_text(encoding="utf-8")
        if sha256_text(text) != meta.get("body_sha256"):
            raise BranchError("in-use paper failed its integrity check")
        return {"body": text, "rows": parse_rows(text), "meta": meta}

    def in_use_summary(
        self,
        *,
        period: Optional[str] = None,
        person_id: Optional[str] = None,
        shift: Optional[str] = None,
    ) -> Dict[str, Any]:
        paper = self.in_use_paper()
        fields_out: Dict[str, Any] = {}
        rows = paper["rows"]
        if period is None:
            return {"periods": paper["meta"]["periods"], "body_sha256": paper["meta"]["body_sha256"]}
        match = None
        for r in rows:
            if r.get("date") == period and r.get("person_id") == person_id and (
                shift is None or r.get("shift") == shift
            ):
                match = r
                break
        if match is None:
            raise BranchError("no in-use row for the requested person/period")
        for field in PAPER_COLUMNS:
            fields_out[field] = match.get(field, "")
        meta = paper["meta"]["periods"][_person_key(period, shift, person_id)]
        return {
            "period": period,
            "shift": shift,
            "person_id": person_id,
            "time": match.get(TIME_FIELD),
            "contact_slot": match.get(CONTACT_FIELD),
            "locker_id": match.get(LOCKER_FIELD),
            "fields": fields_out,
            "field_meta": meta["fields"],
            "conflicted_fields": meta["conflicted_fields"],
            "base_digest": paper["meta"]["base_digest"],
        }

    # --------------------------------------------------------------- status

    def status(self) -> Dict[str, Any]:
        received = self._received()
        pub = self._publication()
        result: Dict[str, Any] = {
            "branch": self.branch,
            "base_digest": received.get("base_digest"),
            "signed_versions": [
                {"digest": v["digest"], "generation": v["generation"], "batch": v["batch"]}
                for v in received.get("versions", [])
            ],
            "revision": self._local().get("revision", 0),
            "adjust_allowed": self._local().get("adjust_allowed", True),
            "delivery": pub.get("delivery"),
            "published_revision": pub.get("published_revision"),
            "open_conflicts": self.open_conflicts(),
            "notices": self._notices().get("notices", []),
            "applied_corrections": [
                {"change_id": r["change_id"], "applied_to_in_use": r["applied_to_in_use"],
                 "conflicted": r["conflicted"]}
                for r in self._corrections().get("applied", [])
            ],
        }
        if received.get("base_digest"):
            result["in_use"] = self.in_use_paper()["meta"]
        return result
