"""Out-of-band view material + two coordination strategies.

Two independent ways the desk can keep the pre-class claim honest across two
browser terminals, per the brief:

Strategy 1 -- *scope lock* (single issuer)
    After a ticket is issued the desk **locks a still-redeemable pre-class
    scope** keyed by the *first* claimed block.  It then sends each terminal
    view-region material that is *consistent* with that scope.  The lock keeps
    the anonymous-authorization **version** and the set of **endpoints awaiting
    reconnection**; every later re-send must *continue* the same confirmation
    action (carry the same lock id + version) or it is refused.

Strategy 2 -- *two-terminal commit*
    Each terminal submits, per request, its **source** and a **real delivery
    promise**.  The desk records which regions the same anonymous pass has
    already sent, and when two requests collide it coordinates which of the two
    actual deliveries is allowed.  An audit reports, per terminal, whether it
    has *delivered* or is *still an attempt*.

Both strategies honour the same exclusion / idempotency / delivery rules from
:mod:`platedoc.claims`; neither ever lets a non-conflicting set of claims be
blocked, and both let all non-conflicting claims through.
"""
import time

from . import ed25519
from .common import canonical_bytes, sha256_hex
from . import regions as _regions


# ---------------------------------------------------------------------------
# Out-of-band, terminal-verifiable view material
# ---------------------------------------------------------------------------
def build_view_material(classified, policy, pass_id=None, lock=None,
                        issuer_seed=None):
    """Bundle edition + rotated coordinates + policy-constrained labels.

    ``classified`` comes from :func:`platedoc.regions.classify_piece`.  The
    result ties together:
      * the **edition** proved by readable marks (if any),
      * the **canonical original range** and the measured **rotation**, so a
        terminal can reconstruct rotated piece-frame coordinates,
      * the **claim-rule-constrained labels** the piece carries (the role of its
        canonical region under ``policy`` and whether it is restricted),
    and, when ``issuer_seed`` is given, is Ed25519-signed so an off-line
    terminal can verify it without calling the desk.

    ``lock`` (a :class:`ScopeLock`) optionally binds the material to the locked
    scope (its id + version), so a re-send can be recognised as continuing the
    same confirmation action.
    """
    region_ids = classified.get("member_regions") or []
    region_id = region_ids[0] if len(region_ids) == 1 else None
    role = policy.role_of(region_id) if region_id else None
    labels = {
        "region_id": region_id,
        "role": role,
        "restricted": bool(role and policy.is_restricted(role)),
        "policy_version": policy.version,
        "policy_digest": policy.digest(),
    }
    rect = classified.get("canonical_range")
    material = {
        "format": "platedoc-view-material-v1",
        "pass_id": pass_id,
        "edition": classified.get("edition"),
        "canonical_range": list(rect) if rect else None,
        "rotation_deg": classified.get("rotation_deg"),
        "scale": classified.get("scale"),
        "protected": bool(classified.get("protected")),
        "labels": labels,
        "piece_frame_corners": _piece_corners(classified),
        "scope_lock": ({"lock_id": lock.lock_id, "version": lock.version}
                       if lock is not None else None),
        "issued_at": int(time.time()),
    }
    if issuer_seed is not None:
        seed, pub = ed25519.keygen(issuer_seed)
        body = canonical_bytes(material)
        material["signature"] = ed25519.sign(seed, pub, body).hex()
        material["issuer_public_key"] = pub.hex()
    return material


def _piece_corners(classified):
    """Rotated piece-frame corners of the canonical range, if measurable.

    If the verifier recovered the full affine map we can express the canonical
    rectangle in the received piece's own (possibly turned) frame; otherwise we
    just echo the axis-aligned original range.
    """
    rect = classified.get("canonical_range")
    if rect is None:
        return None
    rot = classified.get("rotation_deg") or 0
    if rot % 360 == 0:
        return [[rect[0], rect[1]], [rect[2], rect[1]],
                [rect[2], rect[3]], [rect[0], rect[3]]]
    # report corners rotated about the rectangle centre by `rot`
    import math
    cx, cy = (rect[0] + rect[2]) / 2.0, (rect[1] + rect[3]) / 2.0
    th = math.radians(rot)
    cos, sin = math.cos(th), math.sin(th)
    out = []
    for (x, y) in ((rect[0], rect[1]), (rect[2], rect[1]),
                   (rect[2], rect[3]), (rect[0], rect[3])):
        dx, dy = x - cx, y - cy
        out.append([round(cx + cos * dx - sin * dy, 2),
                    round(cy + sin * dx + cos * dy, 2)])
    return out


def verify_view_material(material, public_key_hex=None):
    """Independently verify signed view material (no desk call needed)."""
    sig = material.get("signature")
    pub = public_key_hex or material.get("issuer_public_key")
    if not sig or not pub:
        return False, "missing signature/public key"
    body = {k: v for k, v in material.items()
            if k not in ("signature", "issuer_public_key")}
    try:
        ok = ed25519.verify(bytes.fromhex(pub), canonical_bytes(body),
                            bytes.fromhex(sig))
    except Exception as exc:                      # noqa: BLE001
        return False, "verify error: %s" % exc
    return ok, ("ok" if ok else "signature mismatch")


def verify_material_consistency(material, policy, region_rects=None):
    """Check the material's labels agree with current policy + public geometry."""
    region_id = material["labels"]["region_id"]
    rects = region_rects or _regions.CLAIM_REGION_RECTS
    if region_id is not None and region_id in rects:
        want = list(rects[region_id])
        if material["canonical_range"] != want:
            return False, "canonical_range does not match public region"
    role = material["labels"]["role"]
    if policy.role_of(region_id) != role:
        return False, "role does not match policy"
    if material["labels"]["restricted"] != bool(role and
                                                policy.is_restricted(role)):
        return False, "restricted flag inconsistent"
    return True, "consistent"


# ---------------------------------------------------------------------------
# Strategy 1: scope lock
# ---------------------------------------------------------------------------
class ScopeLock:
    """A pre-class scope locked by the first claimed block.

    Holds the anonymous-authorization ``version`` and the endpoints still
    ``awaiting_reconnection``.  Re-sends must reference the same lock id and a
    version that is not older than the lock's, so continuity is preserved.
    """

    def __init__(self, lock_id, pass_id, first_region_id, canonical_range,
                 policy_version, version=1):
        self.lock_id = lock_id
        self.pass_id = pass_id
        self.first_region_id = first_region_id
        self.canonical_range = list(canonical_range)
        self.policy_version = policy_version
        self.version = int(version)
        self.endpoints = {}          # endpoint_id -> "connected"/"pending"
        self.awaiting_reconnection = set()
        self.confirmed_resends = 0

    def attach_endpoint(self, endpoint_id):
        self.endpoints[endpoint_id] = "pending"
        self.awaiting_reconnection.add(endpoint_id)

    def mark_connected(self, endpoint_id):
        if endpoint_id in self.endpoints:
            self.endpoints[endpoint_id] = "connected"
            self.awaiting_reconnection.discard(endpoint_id)

    def bump_version(self):
        self.version += 1
        return self.version

    def to_dict(self):
        return {"lock_id": self.lock_id, "pass_id": self.pass_id,
                "first_region_id": self.first_region_id,
                "canonical_range": list(self.canonical_range),
                "policy_version": self.policy_version,
                "version": self.version,
                "endpoints": dict(self.endpoints),
                "awaiting_reconnection": sorted(self.awaiting_reconnection),
                "confirmed_resends": self.confirmed_resends}


def lock_scope(engine, pass_id, lock_id=None):
    """Lock a still-redeemable pre-class scope from the pass's first block."""
    p = engine.passes.get(pass_id)
    if p is None:
        raise KeyError("unknown pass")
    delivered = [c for c in p.claims.values() if c.delivered]
    if not delivered:
        raise ValueError("no delivered claim to lock scope on")
    first = min(delivered, key=lambda c: c.created_seq)
    lock_id = lock_id or ("lock-" + sha256_hex(
        (pass_id + first.claim_id).encode())[:12])
    return ScopeLock(lock_id, pass_id, first.region_id,
                     first.canonical_range, engine.policy.version)


def resend_under_lock(lock, material, end_lock_id, end_version):
    """A terminal re-sends; must *continue* the same confirmation action."""
    if material.get("scope_lock") is None:
        return {"accepted": False, "reason": "material not bound to a scope"}
    if material["scope_lock"]["lock_id"] != end_lock_id:
        return {"accepted": False, "reason": "lock id mismatch"}
    if end_lock_id != lock.lock_id:
        return {"accepted": False, "reason": "unknown lock"}
    if end_version < lock.version:
        return {"accepted": False,
                "reason": "stale authorization version (%d < %d)"
                          % (end_version, lock.version)}
    if material["scope_lock"]["version"] != end_version:
        return {"accepted": False,
                "reason": "material version does not match presented version"}
    lock.confirmed_resends += 1
    return {"accepted": True, "lock_id": lock.lock_id,
            "version": lock.version, "confirmed_resends": lock.confirmed_resends,
            "awaiting_reconnection": sorted(lock.awaiting_reconnection)}


# ---------------------------------------------------------------------------
# Strategy 2: two-terminal commit
# ---------------------------------------------------------------------------
class TwoTerminalCoordinator:
    """Coordinate two terminals submitting source + delivery promise.

    The desk records, per anonymous pass, which canonical regions have already
    been *sent* (delivered).  On simultaneous requests for conflicting regions
    it picks an order and allows only the consistent one; non-conflicting
    regions are all allowed.
    """

    def __init__(self, engine):
        self.engine = engine
        self.pending = {}     # request_id -> request
        self.log = []         # ordered decided requests
        self._seq = 0

    def submit(self, terminal_id, pass_id, classified, source_sha256,
               promise="deliver"):
        """Register a request.  Returns a request id + preliminary decision."""
        self._seq += 1
        rid = "req-%d" % self._seq
        region_ids = classified.get("member_regions") or []
        region_id = region_ids[0] if len(region_ids) == 1 else None
        req = {
            "request_id": rid, "seq": self._seq, "terminal_id": terminal_id,
            "pass_id": pass_id, "region_id": region_id,
            "canonical_range": classified.get("canonical_range"),
            "source_sha256": source_sha256, "promise": promise,
            "state": "attempt",     # attempt -> committed / rejected
            "reason": None,
        }
        self.pending[rid] = req
        self._decide(req, classified)
        return req

    def _delivered_roles(self, pass_id):
        p = self.engine.passes.get(pass_id)
        if not p:
            return []
        active = {c.claim_id for c in self.engine.active_claims(pass_id)}
        return [(c, self.engine.policy.role_of(c.region_id))
                for c in p.claims.values()
                if c.delivered and c.claim_id in active]

    def _decide(self, req, classified):
        if req["region_id"] is None:
            req["state"] = "rejected"
            req["reason"] = "piece not identifiable to one region"
            return
        role = self.engine.policy.role_of(req["region_id"])
        if role is None:
            req["state"] = "rejected"
            req["reason"] = "region not in policy"
            return
        p = self.engine.passes.get(req["pass_id"])
        if p is None or not self.engine._eligible(p, role):
            req["state"] = "rejected"
            req["reason"] = "not eligible"
            return
        # record of what this pass has already *sent* (region-level)
        for c, other_role in self._delivered_roles(req["pass_id"]):
            if c.region_id == req["region_id"]:
                req["state"] = "committed"
                req["reason"] = "already delivered (idempotent, no resend)"
                req["existing_claim"] = c.claim_id
                return
            if self.engine.class_state.name == "pre_class" and \
                    self.engine.policy.conflicts(role, other_role):
                req["state"] = "rejected"
                req["reason"] = ("conflicts with already-sent region %s "
                                 "(claim %s)" % (c.region_id, c.claim_id))
                return
        if req["promise"] != "deliver":
            req["state"] = "attempt"      # promise not to deliver: stays attempt
            req["reason"] = "delivery promised not to be made"
            return
        req["state"] = "committed"
        req["reason"] = "ok to deliver"

    def commit(self, request_id):
        """Actually perform a committed request's delivery via the engine."""
        req = self.pending.get(request_id)
        if req is None:
            return {"status": "unknown_request"}
        if req["state"] != "committed":
            return {"status": "not_committable", "reason": req["reason"]}
        if "existing_claim" in req:
            return {"status": "already_delivered",
                    "claim_id": req["existing_claim"]}
        p = self.engine.passes[req["pass_id"]]
        # re-run conflict check now (another terminal may have committed first)
        role = self.engine.policy.role_of(req["region_id"])
        if self.engine.class_state.name == "pre_class":
            prior = self.engine._conflicts_with_prior(
                req["pass_id"], role, self.engine._seq + 1)
            if prior is not None:
                req["state"] = "rejected"
                req["reason"] = ("lost race to conflicting claim %s"
                                 % prior.claim_id)
                self.log.append(req)
                return {"status": "rejected", "reason": req["reason"]}
        self.engine._seq += 1
        from .claims import Claim
        cid = self.engine._token("claim")
        claim = Claim(cid, req["pass_id"], req["region_id"],
                      req["canonical_range"], None, role,
                      self.engine.policy.version, self.engine._seq,
                      req["source_sha256"])
        claim.delivered = True
        p.claims[cid] = claim
        self.engine._by_key[(req["pass_id"], req["region_id"])] = cid
        req["state"] = "delivered"
        req["claim_id"] = cid
        self.log.append(req)
        return {"status": "delivered", "claim_id": cid}

    def audit_terminal(self, terminal_id, pass_id):
        """Per terminal: which of its regions are *delivered* vs *still an
        attempt* (or rejected), for the same anonymous pass."""
        out = {"terminal_id": terminal_id, "pass_id": pass_id,
               "delivered": [], "attempt": [], "rejected": []}
        for req in self.pending.values():
            if req["terminal_id"] != terminal_id or \
                    req["pass_id"] != pass_id:
                continue
            bucket = {"delivered": "delivered", "committed": "attempt",
                      "attempt": "attempt", "rejected": "rejected"}[req["state"]]
            out[bucket].append({"request_id": req["request_id"],
                                "region_id": req["region_id"],
                                "state": req["state"],
                                "reason": req["reason"]})
        return out

    def audit(self):
        """Global audit of every pending/decided request."""
        return [dict(r) for r in self.pending.values()]
