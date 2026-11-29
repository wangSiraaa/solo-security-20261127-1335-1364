"""Issuing-desk side of sealed evidence returns.

A return authorization is an ordinary sealed artifact (``kind="return_auth"``)
written to a tape and accepted through the normal issuing/recovery entry
points.  It is self-contained: the duty posts, delegations, witness
signatures and the issuing desk's own analysis all travel inside its sealed
body, so a different terminal can read it from a different tape and verify it
without trusting a side channel.

The issuing desk never decides the physical handover.  It explains which
witnesses can jointly cover a return and hands the custody post a sealed
authorization; the custody post re-runs the witness analysis independently.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .canonical import canonical_bytes, sha256_bytes
from .protocol import (
    Dependency,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from .receiver import utc_now
from .sealer import TestSealer
from .witness import (
    POLICY_ANTI_LOSS,
    POLICY_NORMAL,
    POLICIES,
    Analysis,
    Delegation,
    Post,
    Signature,
    analyze_return,
)

AUTH_SCHEMA = "duty-return.authorization/v1"
AUTH_KIND = "return_auth"


class ReturnDeskError(RuntimeError):
    pass


def return_id_for(slip: str, box_seal: str, shift: str, batch: str, policy: str) -> str:
    """Deterministic identifier for one return under one scope.

    Signature content is deliberately *not* part of the id: a re-submission
    of the same slip maps to the same id and is detected as such.
    """
    payload = {
        "slip": str(slip).strip(),
        "box_seal": str(box_seal).strip(),
        "shift": str(shift).strip(),
        "batch": str(batch).strip(),
        "policy": policy,
    }
    digest = sha256_bytes(canonical_bytes(payload)).split(":", 1)[1]
    return "RT-" + digest[:16]


def witness_digest(posts: Sequence[Post], delegations: Sequence[Delegation], signatures: Sequence[Signature]) -> str:
    payload = {
        "posts": [p.to_dict() for p in posts],
        "delegations": [d.to_dict() for d in delegations],
        "signatures": [s.to_dict() for s in signatures],
    }
    return sha256_bytes(canonical_bytes(payload))


@dataclass
class IssueResult:
    artifact: Dict[str, Any]
    body: Dict[str, Any]
    analysis: Analysis
    granted: bool
    resubmission: bool
    return_id: str

    def summary(self) -> Dict[str, Any]:
        return {
            "return_id": self.return_id,
            "artifact_id": self.artifact["artifact_id"],
            "digest": self.artifact["digest"],
            "generation": self.artifact["header"]["generation"],
            "granted": self.granted,
            "resubmission": self.resubmission,
            "analysis": self.analysis.to_dict(),
        }


class ReturnDesk:
    """The issuing desk: analyses witnesses and seals return authorizations."""

    def __init__(
        self,
        sealer: TestSealer,
        *,
        root: str | os.PathLike[str] | None = None,
        clock=utc_now,
    ) -> None:
        self.sealer = sealer
        self.clock = clock
        self.root = Path(root) if root is not None else None
        self._records: Dict[str, List[Dict[str, Any]]] = {}
        if self.root is not None:
            self.root.mkdir(parents=True, exist_ok=True)
            self.records_path = self.root / "issued-returns.jsonl"
            if self.records_path.exists():
                with self.records_path.open("r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        rec = json.loads(line)
                        self._records.setdefault(rec["return_id"], []).append(rec)
        else:
            self.records_path = None

    # ------------------------------------------------------------------ build

    def issue(
        self,
        *,
        slip: str,
        box_seal: str,
        shift: str,
        batch: str,
        policy: str = POLICY_NORMAL,
        posts: Sequence[Post | Dict[str, Any]],
        delegations: Sequence[Delegation | Dict[str, Any]] = (),
        signatures: Sequence[Signature | Dict[str, Any]],
        locker_id: str = "",
        field_seal: str = "",
        duty_artifact: Optional[Dict[str, Any]] = None,
        lockers_artifact: Optional[Dict[str, Any]] = None,
        now: Optional[str] = None,
    ) -> IssueResult:
        if policy not in POLICIES:
            raise ReturnDeskError(f"unknown policy: {policy}")

        post_objs = [p if isinstance(p, Post) else Post.from_dict(p) for p in posts]
        dlg_objs = [d if isinstance(d, Delegation) else Delegation.from_dict(d) for d in delegations]
        sig_objs = [s if isinstance(s, Signature) else Signature.from_dict(s) for s in signatures]

        analysis = analyze_return(
            sig_objs,
            posts=post_objs,
            delegations=dlg_objs,
            policy=policy,
            slip=slip,
            box_seal=box_seal,
            shift=shift,
            batch=batch,
        )
        granted = analysis.ok

        locations = sorted({s.location for s in sig_objs if s.location})
        requires_attestation = policy == POLICY_ANTI_LOSS and len(locations) > 1

        rid = return_id_for(slip, box_seal, shift, batch, policy)
        wdigest = witness_digest(post_objs, dlg_objs, sig_objs)

        # Detect a re-submission of an already-reviewed slip.
        prior = self._records.get(rid, [])
        resubmission = bool(prior)
        generation = (max(int(p["generation"]) for p in prior) + 1) if prior else 1
        supersedes = prior[-1]["witness_digest"] if prior and prior[-1]["witness_digest"] != wdigest else ""
        same_as_prior = bool(prior) and prior[-1]["witness_digest"] == wdigest

        issued_at = now or self.clock()
        duty_digest = duty_artifact["digest"] if duty_artifact else ""
        lockers_digest = lockers_artifact["digest"] if lockers_artifact else ""

        body: Dict[str, Any] = {
            "schema": AUTH_SCHEMA,
            "return_id": rid,
            "slip": str(slip).strip(),
            "box_seal": str(box_seal).strip(),
            "field_seal": str(field_seal).strip(),
            "shift": str(shift).strip(),
            "batch": str(batch).strip(),
            "locker_id": str(locker_id).strip(),
            "policy": policy,
            "posts": [p.to_dict() for p in post_objs],
            "delegations": [d.to_dict() for d in dlg_objs],
            "signatures": [s.to_dict() for s in sig_objs],
            "analysis": analysis.to_dict(),
            "granted": granted,
            "requires_attestation": requires_attestation,
            "witness_digest": wdigest,
            "duty_digest": duty_digest,
            "lockers_digest": lockers_digest,
            "issued_at": issued_at,
            "generation": generation,
            "resubmission": resubmission,
            "supersedes_witness_digest": supersedes,
        }
        body_text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))

        dependencies: List[Dependency] = []
        if lockers_artifact is not None:
            dependencies.append(dependency_pin(lockers_artifact))
        if duty_artifact is not None:
            dependencies.append(dependency_pin(duty_artifact))

        artifact = build_artifact(
            batch=batch,
            kind=AUTH_KIND,
            generation=generation,
            body=body_text,
            issued_at=issued_at,
            dependencies=dependencies,
            issuer="issuing-desk",
        )
        seal_artifact(artifact, self.sealer)

        record = {
            "return_id": rid,
            "generation": generation,
            "artifact_id": artifact["artifact_id"],
            "digest": artifact["digest"],
            "witness_digest": wdigest,
            "granted": granted,
            "policy": policy,
            "slip": body["slip"],
            "box_seal": body["box_seal"],
            "shift": body["shift"],
            "batch": body["batch"],
            "requires_attestation": requires_attestation,
            "issued_at": issued_at,
            "persons": analysis.persons,
            "signers": [
                {
                    "person_id": s.person_id,
                    "role": s.role,
                    "signer": s.signer,
                    "location": s.location,
                    "delegator_person_id": s.delegator_person_id,
                }
                for s in sig_objs
            ],
            "resubmission": resubmission,
            "same_as_prior": same_as_prior,
            "supersedes_witness_digest": supersedes,
        }
        self._records.setdefault(rid, []).append(record)
        if self.records_path is not None:
            with self.records_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
                f.flush()
                os.fsync(f.fileno())

        return IssueResult(
            artifact=artifact,
            body=body,
            analysis=analysis,
            granted=granted,
            resubmission=resubmission,
            return_id=rid,
        )

    # ---------------------------------------------------------------- explain

    def explain(
        self,
        *,
        slip: str,
        box_seal: str,
        shift: str,
        batch: str,
        policy: str = POLICY_NORMAL,
        posts: Sequence[Post | Dict[str, Any]],
        delegations: Sequence[Delegation | Dict[str, Any]] = (),
        signatures: Sequence[Signature | Dict[str, Any]],
    ) -> Dict[str, Any]:
        """Describe which witnesses together cover the return, and why not."""
        analysis = analyze_return(
            signatures,
            posts=posts,
            delegations=delegations,
            policy=policy,
            slip=slip,
            box_seal=box_seal,
            shift=shift,
            batch=batch,
        )
        result = analysis.to_dict()
        result["covering_witnesses"] = list(analysis.persons) if analysis.ok else []
        result["summary"] = self._summarize(analysis)
        return result

    @staticmethod
    def _summarize(analysis: Analysis) -> str:
        if analysis.ok:
            joined = ", ".join(analysis.persons)
            return f"{len(analysis.persons)} independent witness(es) cover the return: {joined}"
        return "return is not covered: " + ", ".join(analysis.reasons)

    # ---------------------------------------------------------------- records

    def records_for(self, person_id: str) -> List[Dict[str, Any]]:
        """Records the shift leader (or any witness) signed, self or proxy."""
        pid = str(person_id).strip()
        out: List[Dict[str, Any]] = []
        for rid, recs in self._records.items():
            for rec in recs:
                hit = any(
                    s.get("person_id") == pid or s.get("delegator_person_id") == pid
                    for s in rec.get("signers", [])
                )
                if hit:
                    out.append(dict(rec))
        out.sort(key=lambda r: (r.get("issued_at", ""), r.get("return_id", ""), r.get("generation", 1)))
        return out

    def record(self, return_id: str) -> List[Dict[str, Any]]:
        return list(self._records.get(return_id, []))

    # ----------------------------------------------------------- delegations

    @staticmethod
    def reassign_delegation(
        delegations: Sequence[Delegation | Dict[str, Any]],
        *,
        delegator_person_id: str,
        new_proxy_person_id: str,
        slip: str,
        shift: str,
        batch: str,
        box_seal: str = "",
        location: str = "",
        delegation_id: str = "",
    ) -> List[Delegation]:
        """Return a new delegation list with the old one deactivated.

        A temporarily reassigned post's previous delegation must never again
        support a return, so it is kept for audit but marked inactive.
        """
        out: List[Delegation] = []
        for d in delegations:
            obj = d if isinstance(d, Delegation) else Delegation.from_dict(d)
            out.append(obj)
        new_list: List[Delegation] = []
        for obj in out:
            if (
                obj.delegator_person_id == delegator_person_id
                and obj.slip == str(slip).strip()
                and obj.shift == str(shift).strip()
                and obj.batch == str(batch).strip()
                and obj.active
            ):
                new_list.append(
                    Delegation(
                        delegator_person_id=obj.delegator_person_id,
                        proxy_person_id=obj.proxy_person_id,
                        slip=obj.slip,
                        shift=obj.shift,
                        batch=obj.batch,
                        box_seal=obj.box_seal,
                        location=obj.location,
                        delegation_id=obj.delegation_id,
                        active=False,
                        revoked=False,
                    )
                )
            else:
                new_list.append(obj)
        new_list.append(
            Delegation(
                delegator_person_id=str(delegator_person_id).strip(),
                proxy_person_id=str(new_proxy_person_id).strip(),
                slip=str(slip).strip(),
                shift=str(shift).strip(),
                batch=str(batch).strip(),
                box_seal=str(box_seal).strip(),
                location=str(location).strip(),
                delegation_id=str(delegation_id).strip(),
                active=True,
                revoked=False,
            )
        )
        return new_list


# ---------------------------------------------------------------------------
# Authorization parsing / verification helpers
# ---------------------------------------------------------------------------
def parse_authorization(artifact: Dict[str, Any]) -> Dict[str, Any]:
    if artifact.get("header", {}).get("kind") != AUTH_KIND:
        raise ReturnDeskError("artifact is not a return authorization")
    body = json.loads(artifact["body"].strip())
    if body.get("schema") != AUTH_SCHEMA:
        raise ReturnDeskError("unexpected authorization schema")
    return body


def authorization_from_terminal(terminal, digest: str) -> Dict[str, Any]:
    """Read a return authorization that entered through the normal feed.

    The artifact is re-verified by the terminal before being handed back, so a
    record placed on a different tape is still checked against its receipt.
    """
    art = terminal.get_artifact(digest)
    if art is None:
        raise ReturnDeskError(f"authorization {digest} is not in the verified store")
    return art


def find_authorizations(terminal) -> List[Dict[str, Any]]:
    """Every verified return authorization the terminal currently holds."""
    out = []
    for art in terminal.verified_artifacts():
        if art["header"].get("kind") == AUTH_KIND:
            out.append(art)
    return out


def votes_from_body(body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """List the accepted witness votes in deterministic order.

    Each vote carries the natural-person id, its location and reference; the
    cross-location attestation consumes these.  Employee numbers are never
    used here.
    """
    sigs = [Signature.from_dict(s) for s in body.get("signatures", [])]
    posts = [Post.from_dict(p) for p in body.get("posts", [])]
    dlgs = [Delegation.from_dict(d) for d in body.get("delegations", [])]
    analysis = analyze_return(
        sigs,
        posts=posts,
        delegations=dlgs,
        policy=body.get("policy", POLICY_NORMAL),
        slip=body.get("slip", ""),
        box_seal=body.get("box_seal", ""),
        shift=body.get("shift", ""),
        batch=body.get("batch", ""),
    )
    post_by_name = {p.post: p for p in posts}
    votes: List[Dict[str, Any]] = []
    for seat, person in analysis.slots.items():
        for s in sigs:
            if s.signer != seat or s.person_id != person:
                continue
            if s.role == "self":
                post = post_by_name.get(seat)
                if post is None or post.person_id != s.person_id:
                    continue
                role_delegator = ""
            else:
                role_delegator = s.delegator_person_id
            votes.append(
                {
                    "person_id": s.person_id,
                    "location": s.location,
                    "signer": s.signer,
                    "role": s.role,
                    "delegator_person_id": role_delegator,
                }
            )
            break
    votes.sort(key=lambda v: (v["location"], v["person_id"], v["signer"]))
    for i, v in enumerate(votes):
        v["vote_index"] = i
    return votes
