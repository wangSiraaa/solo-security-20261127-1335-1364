"""Receiving room (收货室) and inventory (库) with bag-scoped authorization.

The school's receiving clerk ("收货员") works from a *bag order* (袋订单) that
names the card variant a bag should contain.  Receiving is a chain of custody:

  * `Bag`            -- one bag, its bag order, its sealed scans and any
                       receiving-duty certificate (值班代收证) / witness clip.
  * `ReceiveRoom`    -- proves each card is ONE physical sheet (via `cards`),
                       checks the bag-scoped AUTHORIZATION of whoever is
                       receiving, and only then commits stock to inventory
                       ("验过同一张实纸才点库").
  * `Inventory`      -- the warehouse ledger; a bag only enters it when the
                       sheet is proven same-sheet, in the expected bag, by an
                       authorized clerk, and passing inspection.

Two authorization facts are modelled because the brief calls them out:

  * an *acting receiver* with a scope limited to OTHER bags ("只获准处理另一袋
    的临时库员") must not be allowed to receive THIS bag -- the bag stays in the
    "pending delivery" column ("待送栏");
  * receiving duty can be delegated ("值班代收证"): a delegate may receive only
    the bags they are delegated for, within a validity window.

Nothing here trusts a filename or a photo's provenance string; only decoded
marks, signed designs and the explicit certificates are used.
"""
import time


# --- receiving-duty certificates -------------------------------------------
def duty_certificate(holder, bag_ids, valid_from, valid_to, delegator=None,
                     certificate_id=None):
    """A receiving-duty certificate (值班代收证) scoped to specific bags."""
    return {
        "format": "platedoc-duty-cert-v1",
        "certificate_id": certificate_id or ("duty_%s_%s" % (holder, bag_ids)),
        "holder": holder,
        "delegator": delegator,
        "bag_ids": sorted(bag_ids),
        "valid_from": valid_from,
        "valid_to": valid_to,
    }


def certificate_valid(cert, bag_id, holder, now):
    if not cert or cert.get("format") != "platedoc-duty-cert-v1":
        return False, "not a duty certificate"
    if cert.get("holder") != holder:
        return False, ("duty certificate is held by %s, not %s"
                       % (cert.get("holder"), holder))
    if bag_id not in (cert.get("bag_ids") or []):
        return False, "duty certificate does not cover bag %s" % bag_id
    if not (cert.get("valid_from") <= now <= cert.get("valid_to")):
        return False, ("duty certificate is outside its validity window"
                       " [%s, %s] (now %s)"
                       % (cert.get("valid_from"), cert.get("valid_to"), now))
    return True, "ok"


# --- bags -------------------------------------------------------------------
def make_bag(bag_id, order, scans, witness=None, duty=None, received_by=None,
             received_at=None):
    """Assemble a bag record.

    ``order``  : {'comp','edition','qtype'}  the bag's card order.  ``qtype``
                 may be ``None`` to accept any question type of that edition
                 (the publisher may redirect the back question type).
    ``scans``  : list of {'scan_id','img'|'png'} the photographs taken of it.
    """
    return {
        "bag_id": bag_id,
        "order": dict(order),
        "scans": list(scans),
        "witness": witness,
        "duty": duty,
        "received_by": received_by,
        "received_at": received_at,
    }


# --- inventory --------------------------------------------------------------
class Inventory:
    def __init__(self):
        self.stock = {}       # bag_id -> record (committed cards)
        self.pending = {}     # bag_id -> last failed reason (待送栏)

    def commit(self, record):
        self.stock[record["bag_id"]] = record
        self.pending.pop(record["bag_id"], None)

    def hold(self, bag_id, reason):
        self.pending[bag_id] = reason

    def is_stocked(self, bag_id):
        return bag_id in self.stock

    def snapshot(self):
        return {"stock": dict(self.stock), "pending": dict(self.pending)}


# --- receiving room ---------------------------------------------------------
class ReceiveRoom:
    def __init__(self, manifest, inventory=None):
        from . import cards
        self.cards = cards
        self.manifest = manifest
        self.inventory = inventory or Inventory()

    def receive(self, bag, acting_receiver, now=None, tol_pos=2):
        """Attempt to receive one bag into inventory.

        Returns a result dict; commits to inventory ONLY on full success
        (same sheet proven + bag order matched + authorized + inspection pass).
        Every failure leaves the bag in the pending column.
        """
        now = now if now is not None else bag.get("received_at")
        if now is None:
            now = time.time()
        res = {"bag_id": bag["bag_id"], "status": None, "committed": False,
               "reasons": []}

        # 1) prove it is ONE physical sheet
        pair = self.cards.pair_and_verify(
            bag["scans"], self.manifest, witness=bag.get("witness"),
            tol_pos=tol_pos)
        res["pair"] = {k: v for k, v in pair.items() if k != "faces"}
        if not pair.get("paired"):
            res["status"] = pair.get("status") or "unpaired_evidence"
            res["reasons"].extend(pair.get("reasons", []))
            self.inventory.hold(bag["bag_id"], res["status"])
            return res

        # 2) bag order (qtype None => any question type of the edition)
        order = bag["order"]
        if pair["comp"] != order["comp"] or pair["edition"] != order["edition"]:
            res["status"] = "wrong_variant"
            res["reasons"].append(
                "bag order c%d-e%d but card is c%d-e%d"
                % (order["comp"], order["edition"],
                   pair["comp"], pair["edition"]))
            self.inventory.hold(bag["bag_id"], res["status"])
            return res
        if order.get("qtype") is not None and pair["qtype"] != order["qtype"]:
            res["status"] = "wrong_variant"
            res["reasons"].append(
                "bag order q%d but card is q%d"
                % (order["qtype"], pair["qtype"]))
            self.inventory.hold(bag["bag_id"], res["status"])
            return res

        # 3) authorization: acting receiver may only receive bags in scope
        holder = acting_receiver.get("holder")
        scope = acting_receiver.get("scope")
        if scope is not None and bag["bag_id"] not in scope:
            res["status"] = "not_authorized"
            res["reasons"].append(
                "acting receiver %s is not authorized for bag %s (scope: %s);"
                " bag stays in the pending-delivery column"
                % (holder, bag["bag_id"], sorted(scope)))
            self.inventory.hold(bag["bag_id"], res["status"])
            return res

        # 4) delegated receiving duty certificate, if this is a delegate
        if acting_receiver.get("delegate"):
            ok, why = certificate_valid(bag.get("duty"), bag["bag_id"], holder,
                                        now)
            if not ok:
                res["status"] = "not_authorized"
                res["reasons"].append("duty certificate rejected: " + why)
                self.inventory.hold(bag["bag_id"], res["status"])
                return res

        # 5) inspection pass state ("过检状态")
        if bag.get("inspection") == "failed":
            res["status"] = "inspection_failed"
            res["reasons"].append("inspection failed; card not stocked")
            self.inventory.hold(bag["bag_id"], res["status"])
            return res

        # 6) issue a ticket and commit
        ticket = self.cards.issue_ticket({
            "bag_id": bag["bag_id"],
            "design_id": pair["design_id"],
            "serial": pair.get("serial", 0),
            "mode": pair.get("mode"),
            "session_id": (bag.get("witness") or {}).get("session_id")
            if pair.get("mode") == "witness" else None,
        }, self.manifest)
        record = {
            "bag_id": bag["bag_id"],
            "design_id": pair["design_id"],
            "comp": pair["comp"], "edition": pair["edition"],
            "qtype": pair["qtype"],
            "serial": pair.get("serial", 0),
            "mode": pair.get("mode"),
            "received_by": holder,
            "received_at": now,
            "front_scan": pair["front"]["scan_id"],
            "back_scan": pair["back"]["scan_id"],
            "ticket": ticket,
        }
        self.inventory.commit(record)
        res["status"] = "stocked"
        res["committed"] = True
        res["ticket"] = ticket
        return res


# --- proof storage ("收货员保存入库去向/袋内清点/值班代收证/过检状态") ---------
def bag_receipt(bag, result):
    """The receiver's saved receipt: destination, in-bag count, duty cert,
    inspection state, and the card ticket."""
    return {
        "bag_id": bag["bag_id"],
        "destination": "inventory",
        "in_bag_count": len(bag["scans"]) // 2,
        "duty_certificate": bag.get("duty"),
        "inspection": bag.get("inspection", "passed"),
        "status": result["status"],
        "committed": result["committed"],
        "ticket": result.get("ticket"),
        "reasons": result.get("reasons", []),
    }
