"""Witness clip ("双面见证夹") -- the serial-less same-sheet proof.

When a card carries no printed serial (``serial == 0``), the binder and the
receiver instead use a *witness clip*: a physical clamp that holds the sheet
while both faces are observed in one session, without the clip being opened in
between.  The physical clamp is outside this software; what this module models
is the *certificate* the pairing engine checks.

Rules enforced by `validate` (mirroring the brief):

  * the same clip must hold both faces of THIS bag's registration
    (``design_id`` / bag id), and both sides must be observed, front first;
  * the clip must be sealed at the start and never opened during observation;
  * a shift handover (换班交接) means the two observers changed mid-task: the
    observations must then all lie after the handover completes (otherwise a
    different pair of hands observed each side and the "same unopened clip by
    the same crew" claim is not proven);
  * after an interruption (中断) the certificate does NOT auto-continue: a
    certificate that was interrupted and then silently continued is rejected.
    A fresh certificate (new clip id / session) is required.

A certificate never names the edition by itself; it only attests the physical
same-sheet observation, which the pairing engine combines with the decoded
design and paper-relation checks.
"""
FORMAT = "platedoc-witness-clip-v1"


def make_clip(clip_id, session_id, design_id, bag_id,
              observations, handover=None, interrupted=False,
              continued_after_interrupt=False, clip_opened=False,
              sealed_at_start=True):
    """Assemble a witness certificate.

    ``observations``: ordered list of {'side':0/1,'order':n,'observer':str,
    't':int}.  This helper does not judge validity -- call `validate`.
    """
    return {
        "format": FORMAT,
        "clip_id": clip_id,
        "session_id": session_id,
        "design_id": design_id,
        "bag_id": bag_id,
        "observations": list(observations),
        "handover": handover,
        "interrupted": bool(interrupted),
        "continued_after_interrupt": bool(continued_after_interrupt),
        "clip_opened": bool(clip_opened),
        "sealed_at_start": bool(sealed_at_start),
    }


def validate(witness, bag_order=None, design_id=None, bag_id=None):
    """Return (ok, reason).  ``ok`` is False for every unproven claim."""
    if not witness or witness.get("format") != FORMAT:
        return False, "not a witness-clip certificate"

    if not witness.get("sealed_at_start"):
        return False, "clip was not sealed at the start of observation"
    if witness.get("clip_opened"):
        return False, "clip was opened during observation"

    # continuity: no auto-continuation after an interruption
    if witness.get("interrupted") and witness.get("continued_after_interrupt"):
        return False, ("certificate continued automatically after an"
                       " interruption; a fresh clip/session is required")

    # registration: the clip must belong to this bag / design
    if design_id is not None and witness.get("design_id") != design_id:
        return False, ("clip design %s does not match this bag's design %s"
                       % (witness.get("design_id"), design_id))
    if bag_id is not None and witness.get("bag_id") != bag_id:
        return False, ("clip bag %s does not match receiving bag %s"
                       % (witness.get("bag_id"), bag_id))
    if bag_order is not None and design_id is None:
        want = "c%d_e%d_q%d" % (bag_order["comp"], bag_order["edition"],
                                bag_order["qtype"])
        if witness.get("design_id") != want:
            return False, ("clip design %s != bag order design %s"
                           % (witness.get("design_id"), want))

    # observations: exactly front then back, both present, same session
    obs = witness.get("observations") or []
    sides = sorted(o.get("side") for o in obs)
    if sides != [0, 1]:
        return False, ("clip must observe exactly one front and one back,"
                       " got sides %s" % sides)
    order = [o.get("side") for o in sorted(obs, key=lambda o: o.get("order", 0))]
    if order != [0, 1]:
        return False, "clip observed the faces out of order (need front, back)"

    # shift handover: all observations must follow the completed handover
    ho = witness.get("handover")
    if ho:
        done_at = ho.get("to_at")
        if done_at is None:
            return False, "handover was started but never completed"
        if any(o.get("t", 0) < done_at for o in obs):
            return False, ("an observation happened before the handover"
                           " completed: different hands observed the two"
                           " faces inside one clip claim")

    return True, "ok"


def summary(witness):
    """A compact, JSON-friendly view of a certificate."""
    if not witness:
        return None
    obs = witness.get("observations") or []
    return {
        "clip_id": witness.get("clip_id"),
        "session_id": witness.get("session_id"),
        "design_id": witness.get("design_id"),
        "bag_id": witness.get("bag_id"),
        "sides": sorted(o.get("side") for o in obs),
        "handover": bool(witness.get("handover")),
        "interrupted": witness.get("interrupted"),
        "continued_after_interrupt": witness.get("continued_after_interrupt"),
        "clip_opened": witness.get("clip_opened"),
    }
