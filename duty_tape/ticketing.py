"""Public ticket queue over a simulated single signing machine.

This module layers a ticket queue on top of the signed duty tape.  The
issuance seat (发行席, ``IssuingSeat``) turns a locally accepted order into a
*self-verifying machine job* (送机件).  Its queue level, urgency and -- most
importantly -- its public/confidential classification come **only** from a
sealed authority record (封签目录授权).  An applicant can express scheduling
preferences but can never self-declare classification or urgency.

The scheduling service (排程机, ``Scheduler``) owns its own beats (拍), its
independently configured enabled-machine count and the tickets it has really
signed.  It is the *only* component that can create a ticket: a planned beat
is not a ticket, and a job that merely appears in the schedule has not been
signed.

Privacy contract
----------------
Public planning is computed from public jobs and public device state only.
Confidential jobs are placed afterwards into the *leftover* machine-beat
capacity and may be deferred.  Consequently, for the same public request and
the same device availability:

* the public queue status, the promised pickup beat and the readable public
  receipt fields are identical whether zero or many confidential tickets exist;
* a machine beat occupied by confidential work is never reported as a public
  device failure;
* a real device failure is a public event that can happen in both worlds;
* staff can still query confidential tickets privately.

Scheduling state is persisted to a JSON file so the queue survives a restart
and keeps serving already-queued ordinary orders.

Chosen arrangement: **reservation**.  On acceptance the desk gives a
redeemable appointment *and reserves an actual signing beat* for it.  A later
influx of confidential work can never move that public time.  Only a genuine
public device incident at the reserved beat may re-appoint a commitment, and
that re-appointment is documented by a public incident receipt.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence

from .canonical import canonical_bytes, sha256_bytes
from .sealer import ReceiptError, TestSealer

AUTHORITY_SCHEMA = "duty-tape.authority/v1"
JOB_SCHEMA = "duty-tape.machine-job/v1"
TICKET_SCHEMA = "duty-tape.ticket/v1"
INCIDENT_SCHEMA = "duty-tape.public-incident/v1"

CLASS_PUBLIC = "public"
CLASS_CONFIDENTIAL = "confidential"

_STATUS_RESERVED = "reserved"
_STATUS_FULFILLED = "fulfilled"
_STATUS_WAITLISTED = "waitlisted"
_STATUS_MISSED = "missed"


class TicketingError(RuntimeError):
    pass


class AuthorityError(TicketingError):
    pass


class JobRejected(TicketingError):
    pass


class VisibilityError(TicketingError):
    """Raised by the public port; must never reveal private existence."""


def _structural_digest(record: Dict[str, Any]) -> str:
    core = {k: v for k, v in record.items() if k not in ("digest", "receipt")}
    return sha256_bytes(canonical_bytes(core))


def _default_beat_clock(beat: int) -> str:
    return f"2026-11-29T09:{int(beat):02d}:00+00:00"


# --------------------------------------------------------------- authorities


def _authority_payload(
    *,
    subject: str,
    seat: str,
    shift_id: str,
    authorizations: Sequence[Dict[str, Any]],
    issued_at: str,
    confidential_permission: bool,
) -> Dict[str, Any]:
    return {
        "schema": AUTHORITY_SCHEMA,
        "subject": subject,
        "seat": seat,
        "shift_id": shift_id,
        "issued_at": issued_at,
        "confidential_permission": bool(confidential_permission),
        "authorizations": [dict(a) for a in authorizations],
    }


def issue_authority(
    sealer: TestSealer,
    *,
    subject: str,
    shift_id: str,
    authorizations: Sequence[Dict[str, Any]],
    issued_at: str,
    seat: str = "issuance",
    confidential_permission: bool = False,
) -> Dict[str, Any]:
    """Build and seal a catalog authorization (封签目录授权).

    Each authorization entry has the shape::

        {
          "workload": "public-storehouse",
          "basis": {
              "basis_id": "contract-17",
              "source": "sealed-catalog:contract-17",
              "publicly_disclosable": True,
          },
          "queue_level": 2,
          "urgent_eligible": False,
        }

    ``basis.publicly_disclosable`` is the *only* input that decides whether a
    resulting job is public or confidential.
    """
    payload = _authority_payload(
        subject=subject,
        seat=seat,
        shift_id=shift_id,
        authorizations=authorizations,
        issued_at=issued_at,
        confidential_permission=confidential_permission,
    )
    digest = sha256_bytes(canonical_bytes(payload))
    receipt = sealer.seal({**payload, "authority_digest": digest})
    return {**payload, "digest": digest, "receipt": receipt}


def verify_authority(record: Dict[str, Any], sealer: TestSealer) -> Dict[str, Any]:
    if not isinstance(record, dict) or record.get("schema") != AUTHORITY_SCHEMA:
        raise AuthorityError("not a sealed authority record")
    digest = _structural_digest(record)
    if record.get("digest") != digest:
        raise AuthorityError("authority digest mismatch")
    receipt = record.get("receipt")
    if not isinstance(receipt, dict):
        raise AuthorityError("authority has no receipt")
    try:
        verified = sealer.verify(receipt)
    except ReceiptError as e:
        raise AuthorityError(str(e)) from e
    if verified.get("authority_digest") != digest:
        raise AuthorityError("authority receipt is for a different digest")
    for field in ("subject", "shift_id", "seat"):
        if verified.get(field) != record.get(field):
            raise AuthorityError(f"authority receipt {field} mismatch")
    return {k: v for k, v in record.items() if k not in ("digest", "receipt")}


def authorization_for(authority: Dict[str, Any], workload: str) -> Dict[str, Any]:
    for entry in authority.get("authorizations", []):
        if entry.get("workload") == workload:
            return entry
    raise AuthorityError(f"no authorization for workload {workload!r}")


class AuthorityStore:
    """Holds sealed authorizations and answers *which* is active now.

    This stands in for the genuinely mounted sealed catalog.  Only verified,
    un-revoked records are ever returned; callers can therefore trust the
    classification derived from ``basis.publicly_disclosable``.
    """

    def __init__(self, sealer: TestSealer) -> None:
        self.sealer = sealer
        self._records: Dict[str, Dict[str, Any]] = {}
        self._revoked: set[str] = set()

    def add(self, record: Dict[str, Any]) -> str:
        verify_authority(record, self.sealer)
        self._records[record["digest"]] = record
        return record["digest"]

    def revoke(self, digest: str) -> None:
        self._revoked.add(digest)

    def get(self, digest: str) -> Dict[str, Any]:
        record = self._records.get(digest)
        if record is None:
            raise AuthorityError("unknown authority digest")
        if digest in self._revoked:
            raise AuthorityError("authority has been revoked")
        verify_authority(record, self.sealer)
        return record

    def active(self, *, subject: str, shift_id: str) -> Dict[str, Any]:
        candidates = self._active_candidates(subject=subject, shift_id=shift_id)
        if not candidates:
            raise AuthorityError(
                f"no active authority for subject {subject!r} in shift {shift_id!r}"
            )
        # Latest issued_at wins; digest breaks ties deterministically.
        return max(candidates, key=lambda r: (r.get("issued_at", ""), r["digest"]))

    def _active_candidates(self, *, subject: str, shift_id: str) -> List[Dict[str, Any]]:
        candidates = []
        for digest, record in self._records.items():
            if digest in self._revoked:
                continue
            if record.get("subject") != subject or record.get("shift_id") != shift_id:
                continue
            verify_authority(record, self.sealer)
            candidates.append(record)
        return candidates

    def active_for_workload(
        self, *, subject: str, shift_id: str, workload: str
    ) -> Dict[str, Any]:
        """Return the latest active authority that actually grants ``workload``."""
        candidates = [
            r
            for r in self._active_candidates(subject=subject, shift_id=shift_id)
            if any(
                a.get("workload") == workload for a in r.get("authorizations", [])
            )
        ]
        if not candidates:
            raise AuthorityError(
                f"no active authority grants workload {workload!r} to "
                f"subject {subject!r} in shift {shift_id!r}"
            )
        return max(candidates, key=lambda r: (r.get("issued_at", ""), r["digest"]))


# ---------------------------------------------------------- machine jobs


def build_machine_job(
    *,
    order_id: str,
    applicant: str,
    subject: str,
    shift_id: str,
    workload: str,
    authority: Dict[str, Any],
    desk: RecoveryTerminal,
    sealer: TestSealer,
    requested_beat: Optional[int],
    accept_late: bool,
    earliest: bool,
    waitlist: bool = False,
    wants_late: bool = False,
    fixed_beat: Optional[int] = None,
    deadline_beat: Optional[int] = None,
) -> Dict[str, Any]:
    """Create a self-verifying machine job (送机件).

    The issuing desk has already mounted the sealed duty material and checked
    the requested beat against the shift's approved urgency.  Everything the
    scheduler needs is embedded, and the whole record is sealed, so the job is
    sufficient to audit after hand-off without trusting the applicant.
    """
    entry = authorization_for(authority, workload)
    basis = entry.get("basis", {})
    publicly_disclosable = bool(basis.get("publicly_disclosable"))
    classification = CLASS_PUBLIC if publicly_disclosable else CLASS_CONFIDENTIAL
    if classification == CLASS_CONFIDENTIAL and not authority.get("confidential_permission"):
        # A confidential basis was selected without a confidential permission
        # -- refuse rather than silently misclassify.
        raise AuthorityError("confidential basis requires confidential_permission")

    urgent_eligible = bool(entry.get("urgent_eligible"))
    if earliest and not urgent_eligible:
        raise JobRejected("shift authorization does not permit urgent/earliest service")

    desk_manifest = desk.current_manifest()
    desk_active = {
        kind: {
            "artifact_id": art.get("artifact_id"),
            "digest": art.get("digest"),
            "batch": art.get("batch"),
            "generation": art.get("generation"),
        }
        for kind, art in sorted(desk_manifest.get("artifacts", {}).items())
    }

    job: Dict[str, Any] = {
        "schema": JOB_SCHEMA,
        "order_id": order_id,
        "applicant": applicant,
        "subject": subject,
        "shift_id": shift_id,
        "workload": workload,
        "authority_digest": authority["digest"],
        "authority_receipt": authority["receipt"],
        "desk_terminal": str(desk.root),
        "desk_active": desk_active,
        "classification": classification,
        "publicly_disclosable": publicly_disclosable,
        "queue_level": int(entry.get("queue_level", 0)),
        "urgent_eligible": urgent_eligible,
        "urgent_requested": bool(earliest),
        "requested_beat": requested_beat,
        "fixed_beat": fixed_beat,
        "deadline_beat": deadline_beat,
        "accept_late": bool(accept_late),
        "wants_late": bool(wants_late),
        "waitlist": bool(waitlist),
        "earliest": bool(earliest),
    }
    job["digest"] = _structural_digest(job)
    job["receipt"] = sealer.seal(
        {
            "schema": "duty-tape.machine-job.receipt/v1",
            "job_digest": job["digest"],
            "order_id": order_id,
            "classification": classification,
            "workload": workload,
            "shift_id": shift_id,
            "authority_digest": authority["digest"],
        }
    )
    return job


def verify_machine_job(job: Dict[str, Any], sealer: TestSealer) -> Dict[str, Any]:
    if not isinstance(job, dict) or job.get("schema") != JOB_SCHEMA:
        raise JobRejected("not a machine job")
    digest = _structural_digest(job)
    if job.get("digest") != digest:
        raise JobRejected("machine job digest mismatch")
    receipt = job.get("receipt")
    if not isinstance(receipt, dict):
        raise JobRejected("machine job has no receipt")
    try:
        verified = sealer.verify(receipt)
    except ReceiptError as e:
        raise JobRejected(str(e)) from e
    if verified.get("job_digest") != digest:
        raise JobRejected("machine job receipt is for a different digest")
    if verified.get("classification") != job.get("classification"):
        raise JobRejected("machine job classification mismatch")
    if verified.get("order_id") != job.get("order_id"):
        raise JobRejected("machine job order mismatch")
    return dict(job)


def authority_outcome(authority: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Describe what authority was granted and its real provenance."""
    out: List[Dict[str, Any]] = []
    for entry in authority.get("authorizations", []):
        basis = entry.get("basis", {})
        out.append(
            {
                "workload": entry.get("workload"),
                "queue_level": entry.get("queue_level"),
                "urgent_eligible": bool(entry.get("urgent_eligible")),
                "basis_id": basis.get("basis_id"),
                "basis_source": basis.get("source"),
                "publicly_disclosable": bool(basis.get("publicly_disclosable")),
                "classification": (
                    CLASS_PUBLIC
                    if basis.get("publicly_disclosable")
                    else CLASS_CONFIDENTIAL
                ),
            }
        )
    return out


class IssuingSeat:
    """The issuance seat: turns accepted orders into self-verifying jobs.

    It never decides classification itself; it looks the workload up in the
    sealed authority and reports the provenance so staff can audit ``what``
    qualification was granted and ``where`` it really came from.
    """

    def __init__(self, *, desk: RecoveryTerminal, authority_store: AuthorityStore) -> None:
        self.desk = desk
        self.authorities = authority_store

    def inspect(self, *, subject: str, shift_id: str) -> Dict[str, Any]:
        """Report every active qualification the seat holds for this shift.

        Shows *what* authority was granted across all active records and the
        real provenance (basis id/source + public/confidential classification)
        of each, so the seat can audit the hand-off before it is sent.
        """
        candidates = self.authorities._active_candidates(
            subject=subject, shift_id=shift_id
        )
        if not candidates:
            raise AuthorityError(
                f"no active authority for subject {subject!r} in shift {shift_id!r}"
            )
        latest = max(candidates, key=lambda r: (r.get("issued_at", ""), r["digest"]))
        seen: List[Dict[str, Any]] = []
        # Surface the newest record's view first, then any older extras.
        for record in sorted(candidates, key=lambda r: (r.get("issued_at", ""), r["digest"]), reverse=True):
            for entry in authority_outcome(record):
                entry = dict(entry)
                entry["authority_digest"] = record["digest"]
                seen.append(entry)
        return {
            "subject": subject,
            "shift_id": shift_id,
            "authority_digest": latest["digest"],
            "seat": latest.get("seat"),
            "confidential_permission": bool(latest.get("confidential_permission")),
            "authorizations": seen,
        }

    def issue_job(
        self,
        *,
        order_id: str,
        applicant: str,
        subject: str,
        shift_id: str,
        workload: str,
        requested_beat: Optional[int] = None,
        accept_late: bool = False,
        earliest: bool = False,
        waitlist: bool = False,
        wants_late: bool = False,
        fixed_beat: Optional[int] = None,
        deadline_beat: Optional[int] = None,
        authority: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        if authority is None:
            authority = self.authorities.active_for_workload(
                subject=subject, shift_id=shift_id, workload=workload
            )
        else:
            authority = self.authorities.get(authority["digest"])
        return build_machine_job(
            order_id=order_id,
            applicant=applicant,
            subject=subject,
            shift_id=shift_id,
            workload=workload,
            authority=authority,
            desk=self.desk,
            sealer=self.authorities.sealer,
            requested_beat=requested_beat,
            accept_late=accept_late,
            earliest=earliest,
            waitlist=waitlist,
            wants_late=wants_late,
            fixed_beat=fixed_beat,
            deadline_beat=deadline_beat,
        )


# ------------------------------------------------------------- scheduler


class Scheduler:
    """Independent scheduling service over one simulated signing machine.

    The scheduler trusts only:
      * its own configured ``machine_count`` and ``beats``;
      * the public device-failure calendar (a public fact);
      * the jobs the issuing seat handed over (each self-sealed).

    Public appointments are computed from public jobs alone.  Confidential
    jobs are placed into leftover capacity and may be deferred.  This is what
    makes the public surface invariant to the number of confidential jobs.
    """

    STATE_SCHEMA = "duty-tape.scheduler-state/v1"

    def __init__(
        self,
        path: str | os.PathLike[str],
        *,
        shift_id: str,
        beats: int,
        machine_count: int = 1,
        sealer: Optional[TestSealer] = None,
        beat_clock: Callable[[int], str] = _default_beat_clock,
    ) -> None:
        self.path = Path(path)
        self.sealer = sealer or TestSealer()
        self.beat_clock = beat_clock
        self._state: Dict[str, Any] = {
            "schema": self.STATE_SCHEMA,
            "shift_id": shift_id,
            "beats": int(beats),
            "machine_count": int(machine_count),
            "failed_beats": {},
            "processed_beats": [],
            "next_seq": 1,
            "records": {},
        }
        self._load()

    # ------------------------------------------------------------ persist

    def _load(self) -> None:
        if not self.path.exists():
            return
        with self.path.open("r", encoding="utf-8") as f:
            loaded = json.load(f)
        if loaded.get("schema") != self.STATE_SCHEMA:
            raise TicketingError("unknown scheduler state schema")
        self._state = loaded

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self._state, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    # ------------------------------------------------------------ helpers

    @property
    def beats(self) -> int:
        return int(self._state["beats"])

    @property
    def machine_count(self) -> int:
        return int(self._state["machine_count"])

    @property
    def failed_beats(self) -> Dict[str, str]:
        return dict(self._state["failed_beats"])

    def records(self) -> Dict[str, Dict[str, Any]]:
        return self._state["records"]

    def _is_failed(self, beat: int) -> bool:
        return str(beat) in self._state["failed_beats"]

    def _public_usage(self) -> Dict[int, int]:
        usage: Dict[int, int] = {}
        for rec in self.records().values():
            if rec["classification"] != CLASS_PUBLIC:
                continue
            beat = rec.get("reserved_beat")
            if beat is None or rec["status"] == _STATUS_FULFILLED:
                continue
            usage[int(beat)] = usage.get(int(beat), 0) + 1
        return usage

    def _private_usage(self) -> Dict[int, int]:
        usage: Dict[int, int] = {}
        for rec in self.records().values():
            if rec["classification"] != CLASS_CONFIDENTIAL:
                continue
            beat = rec.get("reserved_beat")
            if beat is None or rec["status"] == _STATUS_FULFILLED:
                continue
            usage[int(beat)] = usage.get(int(beat), 0) + 1
        return usage

    def _free_public_beat(self) -> Optional[int]:
        usage = self._public_usage()
        processed = set(self._state["processed_beats"])
        for beat in range(1, self.beats + 1):
            if beat in processed or self._is_failed(beat):
                continue
            if usage.get(beat, 0) < self.machine_count:
                return beat
        return None

    def _free_private_beat(self, *, deadline: Optional[int]) -> Optional[int]:
        usage_pub = self._public_usage()
        usage_priv = self._private_usage()
        processed = set(self._state["processed_beats"])
        limit = self.beats if deadline is None else min(self.beats, deadline)
        for beat in range(1, limit + 1):
            if beat in processed or self._is_failed(beat):
                continue
            leftover = self.machine_count - usage_pub.get(beat, 0)
            if usage_priv.get(beat, 0) < leftover:
                return beat
        return None

    # ---------------------------------------------------------- acceptance

    def accept(self, job: Dict[str, Any]) -> Dict[str, Any]:
        verified = verify_machine_job(job, self.sealer)
        order_id = verified["order_id"]
        if order_id in self.records():
            # Idempotent re-delivery of the same job is fine; a different job
            # under the same order id is a conflict.
            existing = self.records()[order_id]
            if existing.get("job_digest") != verified["digest"]:
                raise JobRejected(f"order {order_id!r} already accepted differently")
            return self._accept_view(existing)

        # Re-derive classification from the embedded, sealed authority record.
        # The job's own label must match the sealed provenance; a caller cannot
        # smuggle a confidential order onto the public queue by relabelling it.
        try:
            authority_payload = self.sealer.verify(job["authority_receipt"])
        except ReceiptError as e:
            raise JobRejected(f"unverifiable authority receipt: {e}") from e
        if authority_payload.get("authority_digest") != job.get("authority_digest"):
            raise JobRejected("authority receipt does not match job authority digest")
        entry = authorization_for(authority_payload, job.get("workload"))
        basis_public = bool(entry.get("basis", {}).get("publicly_disclosable"))
        derived = CLASS_PUBLIC if basis_public else CLASS_CONFIDENTIAL
        if derived != job.get("classification"):
            raise JobRejected("job classification contradicts sealed authority basis")

        classification = derived
        seq = int(self._state["next_seq"])
        self._state["next_seq"] = seq + 1

        record: Dict[str, Any] = {
            "order_id": order_id,
            "job_digest": verified["digest"],
            "classification": classification,
            "queue_level": int(job.get("queue_level", 0)),
            "urgent_requested": bool(job.get("urgent_requested")),
            "fixed_beat": job.get("fixed_beat"),
            "requested_beat": job.get("requested_beat"),
            "deadline_beat": job.get("deadline_beat"),
            "accept_seq": seq,
            "status": _STATUS_RESERVED,
            "reserved_beat": None,
            "signed_beat": None,
            "ticket": None,
            "public_incidents": [],
            "desk_terminal": job.get("desk_terminal"),
            "workload": job.get("workload"),
        }

        self.records()[order_id] = record
        if classification == CLASS_PUBLIC:
            beat = self._reserve_public(record)
            record["reserved_beat"] = beat
            record["status"] = _STATUS_RESERVED if beat is not None else _STATUS_WAITLISTED
            # A newly reserved public beat may displace private work, which
            # must yield and re-flow silently.
            self._replan_private()
        else:
            beat = self._reserve_private(record)
            record["reserved_beat"] = beat
            record["status"] = _STATUS_RESERVED if beat is not None else _STATUS_WAITLISTED

        self._save()
        return self._accept_view(record)

    def _accept_view(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        """Internal acknowledgement returned to the issuing desk (not public)."""
        return {
            "order_id": rec["order_id"],
            "classification": rec["classification"],
            "status": rec["status"],
            "reserved_beat": rec.get("reserved_beat"),
            "signed_beat": rec.get("signed_beat"),
        }

    def _reserve_public(self, record: Dict[str, Any]) -> Optional[int]:
        fixed = record.get("fixed_beat")
        processed = set(self._state["processed_beats"])
        if fixed is not None:
            usage = self._public_usage()
            if (
                1 <= int(fixed) <= self.beats
                and int(fixed) not in processed
                and not self._is_failed(int(fixed))
                and usage.get(int(fixed), 0) < self.machine_count
            ):
                return int(fixed)
            return None
        # First-fit in beat order; earlier reservations are never moved.
        return self._free_public_beat()

    def _reserve_private(self, record: Dict[str, Any]) -> Optional[int]:
        fixed = record.get("fixed_beat")
        deadline = record.get("deadline_beat")
        if fixed is not None:
            deadline = int(fixed) if deadline is None else min(int(deadline), int(fixed))
        return self._free_private_beat(deadline=None if deadline is None else int(deadline))

    def _replan_private(self) -> None:
        """Re-place un-signed private reservations into leftover capacity.

        Public reservations are computed first; private work must yield.  This
        movement is invisible on the public surface by construction.
        """
        for rec in self.records().values():
            if rec["classification"] != CLASS_CONFIDENTIAL:
                continue
            if rec["status"] == _STATUS_FULFILLED:
                continue
            rec["reserved_beat"] = None
            rec["status"] = _STATUS_WAITLISTED

        # Stable order so re-placement is deterministic.
        privs = sorted(
            (r for r in self.records().values() if r["classification"] == CLASS_CONFIDENTIAL
             and r["status"] != _STATUS_FULFILLED),
            key=lambda r: (r["accept_seq"]),
        )
        for rec in privs:
            beat = self._reserve_private(rec)
            rec["reserved_beat"] = beat
            rec["status"] = _STATUS_RESERVED if beat is not None else _STATUS_WAITLISTED

    # -------------------------------------------------------------- device

    def fail_beat(self, beat: int, *, reason: str = "device fault") -> Dict[str, Any]:
        """Record a genuine public device failure at a beat.

        A failure is a public fact: it is reported identically in every world
        and is never inferred from confidential machine occupancy.
        """
        if not (1 <= int(beat) <= self.beats):
            raise TicketingError(f"beat {beat} outside 1..{self.beats}")
        self._state["failed_beats"][str(int(beat))] = reason
        self._save()
        return {"beat": int(beat), "reason": reason}

    def repair_beat(self, beat: int) -> None:
        self._state["failed_beats"].pop(str(int(beat)), None)
        self._save()

    # ------------------------------------------------------------ signing

    def run_beat(self, beat: int) -> Dict[str, Any]:
        """Simulate the machine at one beat; only real signings make tickets.

        A beat signs at most ``machine_count`` jobs.  If the beat's machine is
        failed, nothing is signed -- no ticket can be fabricated from the
        schedule.
        """
        beat = int(beat)
        processed = self._state["processed_beats"]
        if beat in processed:
            return {"beat": beat, "already_processed": True, "signed": []}
        if not (1 <= beat <= self.beats):
            raise TicketingError(f"beat {beat} outside 1..{self.beats}")

        processed.append(beat)
        signed: List[Dict[str, Any]] = []

        due = [
            rec
            for rec in self.records().values()
            if rec.get("reserved_beat") == beat
            and rec["status"] == _STATUS_RESERVED
            and rec["signed_beat"] is None
        ]
        # Public work is served first so private load can never delay it.
        due.sort(key=lambda r: (r["classification"] != CLASS_PUBLIC, r["accept_seq"]))

        if self._is_failed(beat):
            for rec in due:
                if rec["classification"] == CLASS_PUBLIC:
                    rec["status"] = _STATUS_MISSED
                    rec["missed_reason"] = self._state["failed_beats"][str(beat)]
                else:
                    rec["status"] = _STATUS_WAITLISTED
                    rec["reserved_beat"] = None
        else:
            for rec in due[: self.machine_count]:
                rec["signed_beat"] = beat
                rec["status"] = _STATUS_FULFILLED
                rec["ticket"] = self._make_ticket(rec, beat)
                signed.append(
                    {"order_id": rec["order_id"], "classification": rec["classification"]}
                )
            for rec in due[self.machine_count :]:
                if rec["classification"] == CLASS_PUBLIC:
                    # Cannot be made early; it stays for a later beat.
                    rec["status"] = _STATUS_MISSED
                    rec["missed_reason"] = "insufficient machine capacity this beat"
                else:
                    rec["status"] = _STATUS_WAITLISTED
                    rec["reserved_beat"] = None

        # Private jobs whose deadline has now passed without a signature are
        # quietly deferred (never expiring a public surface fact).
        for rec in self.records().values():
            if rec["classification"] != CLASS_CONFIDENTIAL:
                continue
            if rec["status"] in (_STATUS_FULFILLED,):
                continue
            dl = rec.get("deadline_beat")
            if dl is not None and beat >= int(dl) and rec["signed_beat"] is None:
                rec["status"] = _STATUS_WAITLISTED
                rec["deferred"] = True

        self._save()
        return {"beat": beat, "failed": self._is_failed(beat), "signed": signed}

    def run_until(self, beat: int) -> List[Dict[str, Any]]:
        out = []
        for b in range(1, int(beat) + 1):
            out.append(self.run_beat(b))
        return out

    def _make_ticket(self, rec: Dict[str, Any], beat: int) -> Dict[str, Any]:
        issued_at = self.beat_clock(beat)
        core = {
            "schema": TICKET_SCHEMA,
            "order_id": rec["order_id"],
            "signed_beat": int(beat),
            "issued_at": issued_at,
            "workload": rec.get("workload"),
        }
        digest = sha256_bytes(canonical_bytes(core))
        ticket = dict(core)
        ticket["ticket_id"] = f"T-{digest.split(':', 1)[1][:12]}"
        ticket["digest"] = digest
        receipt = self.sealer.seal(
            {
                "schema": "duty-tape.ticket.receipt/v1",
                "ticket_id": ticket["ticket_id"],
                "order_id": rec["order_id"],
                "signed_beat": int(beat),
                "signed_at": issued_at,
            }
        )
        ticket["receipt"] = receipt
        return ticket

    # ------------------------------------------------------- re-appointment

    def _free_public_beat_excluding(self, order_id: str, *, after: int = 0) -> Optional[int]:
        usage = self._public_usage()
        rec = self.records().get(order_id)
        old = rec.get("reserved_beat") if rec else None
        processed = set(self._state["processed_beats"])
        for beat in range(max(1, after + 1), self.beats + 1):
            if beat in processed or self._is_failed(beat):
                continue
            held = usage.get(beat, 0) - (1 if old == beat else 0)
            if held < self.machine_count:
                return beat
        return None

    def reappoint_public(
        self, order_id: str, new_beat: int, *, incident_reason: str
    ) -> Dict[str, Any]:
        """Re-appoint a public commitment after a genuine public incident.

        Produces a sealed *public incident receipt* (公开事故回单) and moves the
        commitment to ``new_beat``.  This is the only way a public appointment
        may change; confidential load can never trigger it.
        """
        rec = self.records().get(order_id)
        if rec is None or rec["classification"] != CLASS_PUBLIC:
            raise VisibilityError("no such public order")
        if rec["status"] == _STATUS_FULFILLED:
            raise TicketingError("already-signed public ticket cannot be re-appointed")
        new_beat = int(new_beat)
        if not (1 <= new_beat <= self.beats):
            raise TicketingError(f"beat {new_beat} outside 1..{self.beats}")
        if new_beat in self._state["processed_beats"]:
            raise TicketingError(f"beat {new_beat} has already been processed")
        usage = self._public_usage()
        old = rec.get("reserved_beat")
        held = usage.get(new_beat, 0) - (1 if old == new_beat else 0)
        if self._is_failed(new_beat) or held >= self.machine_count:
            raise TicketingError("new appointment beat is unavailable")

        payload = {
            "schema": INCIDENT_SCHEMA,
            "order_id": order_id,
            "previous_beat": old,
            "new_beat": new_beat,
            "reason": incident_reason,
        }
        receipt = self.sealer.seal(payload)
        rec["public_incidents"].append({**payload, "receipt": receipt})
        rec["reserved_beat"] = new_beat
        rec["status"] = _STATUS_RESERVED
        rec.pop("missed_reason", None)
        # Private work must yield to the re-appointed public commitment.
        self._replan_private()
        self._save()
        return {
            "order_id": order_id,
            "new_beat": new_beat,
            "incident": rec["public_incidents"][-1],
        }

    def reappoint_after_incident(self, order_id: str, *, incident_reason: str) -> Dict[str, Any]:
        """Auto-pick the earliest still-available public beat and re-appoint.

        The replacement is chosen strictly after the disrupted beat, so a missed
        commitment is never silently moved *earlier* than the incident.
        """
        rec = self.records().get(order_id)
        if rec is None or rec["classification"] != CLASS_PUBLIC:
            raise VisibilityError("no such public order")
        previous = rec.get("reserved_beat")
        after = int(previous) if previous is not None else 0
        new_beat = self._free_public_beat_excluding(order_id, after=after)
        if new_beat is None:
            raise TicketingError("no public beat is available for re-appointment")
        return self.reappoint_public(order_id, new_beat, incident_reason=incident_reason)

    # -------------------------------------------------------- public surface

    def _ticket_public_fields(self, ticket: Dict[str, Any]) -> Dict[str, Any]:
        # Public receipt fields are a deterministic function of the order and
        # the signed beat, so they never vary with confidential load.
        return {
            "ticket_id": ticket["ticket_id"],
            "signed_beat": ticket["signed_beat"],
            "issued_at": ticket["issued_at"],
            "workload": ticket.get("workload"),
            "receipt": ticket["receipt"],
        }

    def _public_entry(self, rec: Dict[str, Any]) -> Dict[str, Any]:
        entry: Dict[str, Any] = {
            "order_id": rec["order_id"],
            "status": rec["status"],
            "promised_beat": rec.get("reserved_beat"),
            "signed_beat": rec.get("signed_beat"),
        }
        if rec.get("ticket"):
            entry["ticket"] = self._ticket_public_fields(rec["ticket"])
        if rec["status"] == _STATUS_MISSED:
            entry["needs_incident_reappointment"] = True
        return entry

    def public_incidents(self, order_id: str) -> List[Dict[str, Any]]:
        """Return the documented public incident receipts for one public order."""
        rec = self.records().get(order_id)
        if rec is None or rec["classification"] != CLASS_PUBLIC:
            raise VisibilityError("no such public order")
        return [
            {
                "previous_beat": inc["previous_beat"],
                "new_beat": inc["new_beat"],
                "reason": inc["reason"],
                "receipt": inc["receipt"],
            }
            for inc in rec.get("public_incidents", [])
        ]

    def public_queue(self) -> List[Dict[str, Any]]:
        """Public queue view: public jobs only, ordered by acceptance."""
        pubs = [
            r
            for r in self.records().values()
            if r["classification"] == CLASS_PUBLIC
        ]
        pubs.sort(key=lambda r: r["accept_seq"])
        return [self._public_entry(r) for r in pubs]

    def public_ticket(self, order_id: str) -> Dict[str, Any]:
        """Public pickup view.

        Raises the *same* :class:`VisibilityError` whether the order is unknown
        or confidential, so the public port cannot distinguish the two.
        """
        rec = self.records().get(order_id)
        if rec is None or rec["classification"] != CLASS_PUBLIC:
            raise VisibilityError("no such public order")
        if not rec.get("ticket"):
            raise VisibilityError("no issued ticket for this public order")
        return self._public_entry(rec)

    def public_status(self) -> Dict[str, Any]:
        """Public device/queue status, invariant to confidential load."""
        return {
            "beats": self.beats,
            "machine_count": self.machine_count,
            "failed_beats": {
                int(b): r for b, r in sorted(self.failed_beats.items(), key=lambda kv: int(kv[0]))
            },
            "queue": self.public_queue(),
        }

    # ---------------------------------------------------------- staff view

    def confidential_records(self, *, staff: bool = False) -> List[Dict[str, Any]]:
        if not staff:
            raise VisibilityError("staff access required")
        recs = [
            r
            for r in self.records().values()
            if r["classification"] == CLASS_CONFIDENTIAL
        ]
        recs.sort(key=lambda r: r["accept_seq"])
        return [
            {
                "order_id": r["order_id"],
                "status": r["status"],
                "planned_beat": r.get("reserved_beat"),
                "signed_beat": r.get("signed_beat"),
                "deadline_beat": r.get("deadline_beat"),
                "ticket": r.get("ticket"),
                "deferred": bool(r.get("deferred")),
            }
            for r in recs
        ]

    def staff_ticket(self, order_id: str, *, staff: bool = False) -> Dict[str, Any]:
        if not staff:
            raise VisibilityError("staff access required")
        rec = self.records().get(order_id)
        if rec is None or rec["classification"] != CLASS_CONFIDENTIAL:
            raise VisibilityError("no such confidential order")
        if not rec.get("ticket"):
            raise TicketingError("confidential order has no signed ticket")
        return rec["ticket"]

    # -------------------------------------------------------------- report

    def summary(self) -> Dict[str, Any]:
        return {
            "shift_id": self._state["shift_id"],
            "beats": self.beats,
            "machine_count": self.machine_count,
            "failed_beats": {int(b): r for b, r in self.failed_beats.items()},
            "processed_beats": list(self._state["processed_beats"]),
            "public": self.public_queue(),
            "confidential_count": sum(
                1 for r in self.records().values() if r["classification"] == CLASS_CONFIDENTIAL
            ),
        }

    def commitment_report(self) -> Dict[str, Any]:
        """Classify every commitment for the shift wrap-up (staff only).

        Buckets:
          * ``still_redeemable``: already really signed; the appointment stands;
          * ``incident_reappointment``: public commitments disrupted by a real
            public incident that must be re-appointed with an incident receipt;
          * ``deferred_private``: confidential work left for later; never a
            public fact.

        A predicted/logged beat is never treated as a signed ticket; only
        ``signed_beat`` with a real ticket qualifies.
        """
        result = {
            "still_redeemable": [],
            "incident_reappointment": [],
            "deferred_private": [],
        }
        for rec in sorted(self.records().values(), key=lambda r: r["accept_seq"]):
            if rec.get("ticket") and rec.get("signed_beat") is not None:
                result["still_redeemable"].append(
                    {
                        "order_id": rec["order_id"],
                        "classification": rec["classification"],
                        "signed_beat": rec["signed_beat"],
                        "ticket": rec["ticket"],
                    }
                )
                continue
            if rec["classification"] == CLASS_PUBLIC:
                if rec["status"] == _STATUS_MISSED:
                    result["incident_reappointment"].append(
                        {
                            "order_id": rec["order_id"],
                            "previous_beat": rec.get("reserved_beat"),
                            "reason": rec.get("missed_reason"),
                        }
                    )
                elif rec["status"] == _STATUS_WAITLISTED:
                    result["incident_reappointment"].append(
                        {
                            "order_id": rec["order_id"],
                            "previous_beat": None,
                            "reason": "no public capacity at acceptance",
                        }
                    )
            else:
                result["deferred_private"].append(
                    {
                        "order_id": rec["order_id"],
                        "status": rec["status"],
                        "planned_beat": rec.get("reserved_beat"),
                        "deadline_beat": rec.get("deadline_beat"),
                    }
                )
        return result

