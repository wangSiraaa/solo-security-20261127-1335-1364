"""Anonymous pre-class claim / ticket engine.

Domain (fictional teaching-plate studio), mapped to concrete mechanics
---------------------------------------------------------------------
* An **anonymous pass** (参观证) is a random handle plus a *readable
  eligibility* and a small **claim ledger**.  No real identity is ever stored.
* The plate is cut into a handful of canonical **claim regions** (see
  :mod:`platedoc.regions`).  A region's *role* (A / B / C / public) is a matter
  of **policy**, re-evaluated against the canonical original region, never
  against a file, a session, or an orientation.
* A restricted pair (default ``{"A","B"}``) is mutually exclusive per pass
  *before class*: one pass may hold at most one side of the pair.  The neutral
  piece ``C`` is always claimable.  At class the pair is revealed together.
* Claiming is **idempotent on the canonical region**: re-claiming on another
  machine, after a page reload, or after turning the piece by a right angle
  resolves to the *same* claim, allocates nothing new, and never revokes an
  unrelated neutral piece.
* A claim only *counts* once its small image was truly delivered
  (``confirm_delivery``).  An undelivered attempt can never be passed off as
  something the holder saw.
* The publisher may **revise the policy** (e.g. reclassify the previously
  public ``C`` into a new ``B``).  Historical deliveries are re-evaluated by
  the canonical original region they actually correspond to, under the current
  rules; the **earliest accepted claim wins** a conflict, so an A-holder can no
  longer read a piece that now genuinely covers B.
* After the class **closes**, even a previously eligible read is refused.

Everything is pure standard library and reuses the existing signer.
"""
from . import ed25519
from .common import canonical_bytes, sha256_hex

# Region roles are policy data, not hard-coded semantics.
DEFAULT_ROLES = {"A": "A", "B": "B", "C": "C"}
DEFAULT_EXCLUSIVE = (("A", "B"),)


class Policy:
    """Maps canonical claim-region ids to roles and declares exclusive pairs.

    ``roles``      region_id -> role label (e.g. ``"C" -> "B"`` after a
                   legitimate reclassification).
    ``exclusive``  iterable of role-pairs that may not co-exist on one pass
                   before class (default: A vs B).
    """

    def __init__(self, version, roles=None, exclusive=None):
        self.version = int(version)
        self.roles = dict(roles if roles is not None else DEFAULT_ROLES)
        self.exclusive = [tuple(p) for p in (exclusive
                                             if exclusive is not None
                                             else DEFAULT_EXCLUSIVE)]

    def role_of(self, region_id):
        return self.roles.get(region_id)

    def restricted_roles(self):
        s = set()
        for x, y in self.exclusive:
            s.add(x)
            s.add(y)
        return s

    def is_restricted(self, role):
        return role in self.restricted_roles()

    def conflicts(self, role_a, role_b):
        """True if the two roles belong to opposite sides of an exclusive pair."""
        for x, y in self.exclusive:
            if {role_a, role_b} == {x, y}:
                return True
        return False

    def to_dict(self):
        return {"version": self.version, "roles": dict(self.roles),
                "exclusive": [list(p) for p in self.exclusive]}

    def digest(self):
        return sha256_hex(canonical_bytes(self.to_dict()))


def reclassify(policy, region_id, new_role, version=None):
    """Return a new Policy that reassigns ``region_id`` to ``new_role``.

    The exclusive pairs are recomputed from the declared pairs (unchanged);
    only role membership moves.  Example: the moderator turns public ``C`` into
    a new ``B`` region -> ``reclassify(p, "C", "B", version=p.version+1)``.
    """
    roles = dict(policy.roles)
    roles[region_id] = new_role
    return Policy(policy.version + 1 if version is None else version,
                  roles=roles, exclusive=policy.exclusive)


class Claim:
    """One attempt/claim of one canonical region by one pass."""

    __slots__ = ("claim_id", "pass_id", "region_id", "canonical_range",
                 "edition", "role_at_claim", "policy_version", "delivered",
                 "created_seq", "source_sha256")

    def __init__(self, claim_id, pass_id, region_id, canonical_range, edition,
                 role_at_claim, policy_version, created_seq,
                 source_sha256=None):
        self.claim_id = claim_id
        self.pass_id = pass_id
        self.region_id = region_id
        self.canonical_range = list(canonical_range)
        self.edition = edition
        self.role_at_claim = role_at_claim
        self.policy_version = policy_version
        self.delivered = False
        self.created_seq = created_seq
        self.source_sha256 = source_sha256

    def to_dict(self):
        return {
            "claim_id": self.claim_id, "pass_id": self.pass_id,
            "region_id": self.region_id,
            "canonical_range": list(self.canonical_range),
            "edition": self.edition, "role_at_claim": self.role_at_claim,
            "policy_version": self.policy_version,
            "delivered": self.delivered, "created_seq": self.created_seq,
            "source_sha256": self.source_sha256,
        }


class Pass:
    """An anonymous visitor pass and its claim ledger."""

    __slots__ = ("pass_id", "eligible_roles", "claims", "signature",
                 "public_key")

    def __init__(self, pass_id, eligible_roles=None):
        self.pass_id = pass_id
        # default: ordinary eligible visitor may read every role
        self.eligible_roles = set(eligible_roles
                                  if eligible_roles is not None
                                  else {"A", "B", "C"})
        self.claims = {}          # claim_id -> Claim (insertion ordered)
        self.signature = None     # desk signature over the issued facts
        self.public_key = None

    def to_dict(self):
        return {
            "pass_id": self.pass_id,
            "eligible_roles": sorted(self.eligible_roles),
            "claims": [c.to_dict() for c in self.claims.values()],
        }


class ClaimEngine:
    """The ticket desk's source of truth for passes, claims and policy.

    ``class_state`` is one of ``"pre_class"``, ``"in_class"``, ``"closed"``.
    """

    def __init__(self, policy=None, token_seed=b"claim-desk", class_state=None):
        self.policy = policy or Policy(1)
        self.passes = {}
        self._by_key = {}         # (pass_id, region_id) -> claim_id
        self._seq = 0
        self._token_seed = token_seed
        self.class_state = class_state or _state("pre_class")

    # -- anonymous registration -------------------------------------------
    def _token(self, kind):
        self._seq += 1
        h = sha256_hex(self._token_seed + kind.encode()
                       + str(self._seq).encode())
        return "%s-%s" % (kind, h[:12])

    def register_pass(self, eligible_roles=None, key_seed=None,
                      pubkey_hex=None):
        """Mint an anonymous pass.  Optionally have the desk sign it."""
        pid = self._token("pass")
        p = Pass(pid, eligible_roles)
        if key_seed is not None:
            seed, pub = ed25519.keygen(key_seed)
            body = canonical_bytes(p.to_dict())
            p.signature = ed25519.sign(seed, pub, body).hex()
            p.public_key = pub.hex()
        self.passes[pid] = p
        return p

    def get_pass(self, pass_id):
        return self.passes.get(pass_id)

    # -- conflict logic ----------------------------------------------------
    def _role_now(self, claim):
        """The role of a claim's original region under the CURRENT policy."""
        return self.policy.role_of(claim.region_id)

    def _conflicts_with_prior(self, pass_id, role, created_seq):
        """Does `role` conflict with an earlier *delivered* claim of the pass?"""
        p = self.passes[pass_id]
        for c in p.claims.values():
            if not c.delivered or c.created_seq >= created_seq:
                continue
            other = self._role_now(c)
            if other is None:
                continue
            if self.policy.conflicts(role, other):
                return c
        return None

    def active_claims(self, pass_id):
        """Delivered claims that are *readable* under the current policy.

        A conflict is resolved first-come-wins: claims are replayed in creation
        order and a claim is accepted only if it does not conflict with an
        already-accepted earlier claim.  This makes a reclassified C (now B)
        lose to an earlier A, exactly as the class rule requires, while still
        letting the earlier legitimate claim be read.
        """
        p = self.passes.get(pass_id)
        if not p:
            return []
        accepted = []
        for c in sorted(p.claims.values(), key=lambda x: x.created_seq):
            if not c.delivered:
                continue
            role = self._role_now(c)
            if role is None:
                continue
            bad = False
            for a in accepted:
                if self.policy.conflicts(role, self._role_now(a)):
                    bad = True
                    break
            if not bad:
                accepted.append(c)
        return accepted

    # -- eligibility -------------------------------------------------------
    def _eligible(self, p, role):
        if role is None:
            return False
        if not self.policy.is_restricted(role):
            return True               # neutral / public: any pass may claim
        return role in p.eligible_roles

    # -- claim attempt -----------------------------------------------------
    def attempt_claim(self, pass_id, classified, source_sha256=None):
        """Attempt to claim the region a *classified* piece belongs to.

        ``classified`` is the dict returned by
        :func:`platedoc.regions.classify_piece`.  Returns a decision dict with
        ``status`` in ``{"already_claimed","denied","pending"}`` and, when a
        claim exists/holds, its ``claim``.

        Idempotency: the lookup key is ``(pass, canonical region)`` -- so a
        rotated copy on another machine returns the existing claim with
        ``already_claimed`` and allocates nothing.
        """
        p = self.passes.get(pass_id)
        if p is None:
            return {"status": "denied", "reason": "unknown pass"}
        if not classified.get("identifiable"):
            return {"status": "denied", "reason": "piece not identifiable"}
        members = classified.get("member_regions") or []
        if len(members) != 1:
            return {"status": "denied",
                    "reason": "piece must map to exactly one claim region",
                    "member_regions": members}
        region_id = members[0]

        key = (pass_id, region_id)
        if key in self._by_key:
            existing = p.claims[self._by_key[key]]
            return {"status": "already_claimed", "claim": existing,
                    "region_id": region_id}

        role = self.policy.role_of(region_id)
        if role is None:
            return {"status": "denied", "reason": "region not in policy",
                    "region_id": region_id}
        if not self._eligible(p, role):
            return {"status": "denied", "reason": "not eligible",
                    "region_id": region_id, "role": role}

        # pre-class: cannot hold both sides of the pair.  (At class the pair is
        # revealed together, so the exclusion is lifted.)
        if self.class_state.name == "pre_class":
            prior = self._conflicts_with_prior(pass_id, role, self._seq + 1)
            if prior is not None:
                return {"status": "denied", "reason": "exclusive_pair_conflict",
                        "region_id": region_id, "role": role,
                        "conflicts_with": prior.claim_id}

        cid = self._token("claim")
        claim = Claim(cid, pass_id, region_id,
                      classified["canonical_range"], classified.get("edition"),
                      role, self.policy.version, self._seq, source_sha256)
        p.claims[cid] = claim
        self._by_key[key] = cid
        return {"status": "pending", "claim": claim, "region_id": region_id}

    # -- delivery confirmation --------------------------------------------
    def confirm_delivery(self, claim_id):
        """Confirm the small image was actually sent.

        Only now does the attempt count as *claimed*.  A page that never
        really displayed must not call this.  Confirmation re-validates the
        exclusion rules, so two conflicting attempts cannot both be confirmed.
        """
        for p in self.passes.values():
            c = p.claims.get(claim_id)
            if c is None:
                continue
            if c.delivered:
                return {"status": "already_delivered", "claim": c}
            role = self._role_now(c)
            prior = self._conflicts_with_prior(p.pass_id, role, c.created_seq)
            if prior is not None:
                return {"status": "conflict", "claim": c,
                        "conflicts_with": prior.claim_id}
            c.delivered = True
            return {"status": "delivered", "claim": c}
        return {"status": "unknown_claim"}

    # -- reading -----------------------------------------------------------
    def read_claim(self, pass_id, claim_id):
        """Authorise a holder to read *their own* claimed piece.

        Returns ``{"authorized": bool, "page": ...}``.  When authorised the
        caller supplies the allowed small image via ``page`` (always from a
        claimable region); when not, the caller leaves an empty, contentless
        page.  Refused when: wrong owner, not delivered, class closed, not
        eligible, or the claim lost a conflict under the current policy.
        """
        p = self.passes.get(pass_id)
        if p is None:
            return {"authorized": False, "reason": "unknown pass"}
        c = p.claims.get(claim_id)
        if c is None or c.pass_id != pass_id:
            return {"authorized": False, "reason": "not the holder's claim"}
        if self.class_state.name == "closed":
            return {"authorized": False, "reason": "class closed"}
        if not c.delivered:
            return {"authorized": False, "reason": "not delivered"}
        role = self._role_now(c)
        if not self._eligible(p, role):
            return {"authorized": False, "reason": "not eligible"}
        if c not in self.active_claims(pass_id):
            return {"authorized": False, "reason": "lost conflict under policy",
                    "policy_version": self.policy.version}
        return {"authorized": True, "claim": c, "region_id": c.region_id,
                "canonical_range": list(c.canonical_range)}

    # -- policy revision ---------------------------------------------------
    def revise_policy(self, new_policy):
        """Install a new policy and re-evaluate historical deliveries.

        Returns a report of which delivered claims keep/lose read access, keyed
        by the *canonical original region* they actually correspond to.
        """
        old = self.policy
        self.policy = new_policy
        adjustments = []
        for p in self.passes.values():
            active_ids = {c.claim_id for c in self.active_claims(p.pass_id)}
            for c in p.claims.values():
                if not c.delivered:
                    continue
                before_role = old.role_of(c.region_id)
                after_role = new_policy.role_of(c.region_id)
                loss = c.claim_id not in active_ids
                if before_role != after_role or loss:
                    adjustments.append({
                        "pass_id": p.pass_id, "claim_id": c.claim_id,
                        "region_id": c.region_id,
                        "canonical_range": list(c.canonical_range),
                        "role_before": before_role, "role_after": after_role,
                        "readable": not loss,
                    })
        return {"from_version": old.version,
                "to_version": new_policy.version,
                "adjustments": adjustments}

    # -- class state -------------------------------------------------------
    def close_class(self):
        self.class_state = _state("closed")
        return {"status": "closed"}

    def open_class(self):
        self.class_state = _state("in_class")
        return {"status": "in_class"}


class _state:
    """Tiny class-state value object (name + helpers)."""
    __slots__ = ("name",)

    def __init__(self, name):
        self.name = name

    def __repr__(self):
        return "ClassState(%s)" % self.name
