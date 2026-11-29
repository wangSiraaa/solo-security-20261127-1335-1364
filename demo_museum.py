#!/usr/bin/env python3
"""Runnable narrative demo for the offline shift-history museum.

Run with:  python3 demo_museum.py

The demo walks through the exact situations from the commission:

1. baseline: author Jia's version V, paragraph two public only after the
   shift ends, paragraph one permanently internal -> visitor catalog shows
   only paragraph two;
2. an abbreviation collision cannot move an approval between contributors;
3. a full-name-only gallery cannot show an author who only permits an
   abbreviation;
4. early custody survives a stop order (already sealed) while a last-minute
   order is stopped and never opens;
5. after contact returns, the author is told which galleries actually
   published;
6. two approved orders share the last opening slot across a real reboot:
   one variation where the box received the copy, one where it did not.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from duty_tape.museum import (
    ABBREVIATION,
    FULL_NAME,
    PERMANENT_INTERNAL,
    PUBLIC_AFTER_SHIFT,
    SCHEME_EARLY,
    SCHEME_LAST_MINUTE,
    BindingError,
    ConsentError,
    Museum,
    SlotUnavailable,
    SlotUnclear,
    TimedBox,
)
from duty_tape.protocol import build_artifact, seal_artifact
from duty_tape.sealer import TestSealer

NOW = "2026-11-27T08:00:00+00:00"
NIGHT_END = "2026-11-28T06:00:00+00:00"

CONTACTS = """person_id,name,abbr
p-jia,Jia Author,AA
p-yi,Yi Author,AA
"""
LOCKERS = """locker_id,locker_number
L1,A-101
"""
DUTY = """date,shift,person_id,locker_id
2026-11-27,night,p-jia,L1
2026-11-27,night,p-yi,L1
2026-11-28,night,p-jia,L1
2026-11-28,night,p-yi,L1
2026-11-29,night,p-jia,L1
2026-11-29,night,p-yi,L1
"""

JIA_BODY = (
    "Jia: this first paragraph stays forever inside the museum.\n"
    "Jia: this second paragraph may go public after the shift ends.\n"
)
YI_BODY = (
    "Yi: this first paragraph stays forever inside the museum.\n"
    "Yi: this second paragraph may go public after the shift ends.\n"
)

SEALER = TestSealer()
JIA_SIGNER = TestSealer(b"jia-key")
YI_SIGNER = TestSealer(b"yi-key")


class World:
    """One museum + box + public catalog, reopenable from disk."""

    def __init__(self, base: Path):
        self.base = base
        self.state = base / "museum"
        self.box_root = base / "box"
        self.public = base / "public"
        self.contacts = self._artifact("contacts", 1, CONTACTS)
        self.lockers = self._artifact("lockers", 1, LOCKERS)
        self.duty = self._artifact("duty", 7, DUTY)
        self.reopen()

    def _artifact(self, kind, gen, body):
        art = build_artifact(
            batch="B-MUSEUM", kind=kind, generation=gen, body=body, issued_at=NOW
        )
        seal_artifact(art, SEALER)
        return art

    def reopen(self):
        """Rebuild both components from disk (a real close-and-open)."""
        box = TimedBox(
            self.box_root, public_dir=self.public, sealer=SEALER, capacity=1,
            clock=lambda: NOW,
        )
        self.museum = Museum(
            self.state, box=box, sealer=SEALER,
            signers={"p-jia": JIA_SIGNER, "p-yi": YI_SIGNER}, clock=lambda: NOW,
        )
        # Installing the schedule and registering galleries is idempotent.
        self.museum.install_schedule(self.contacts, self.duty)
        self.museum.register_gallery(
            "gallery-standard", signature_policy=[ABBREVIATION, FULL_NAME]
        )
        self.museum.register_gallery(
            "gallery-fullname-only", signature_policy=[FULL_NAME]
        )

    def manuscript(self, person, mid, version, body, gen=1):
        art = build_artifact(
            batch="B-MUSEUM", kind="manuscript", generation=gen, body=body,
            issued_at=NOW,
            extra_header={
                "manuscript": {
                    "author_person_id": person,
                    "manuscript_id": mid,
                    "version": version,
                }
            },
        )
        seal_artifact(art, SEALER)
        return art

    def shift(self, date="2026-11-27", occurrence=None, end=NIGHT_END):
        return {
            "date": date,
            "shift": "night",
            "occurrence": occurrence or f"{date}/night#1",
            "duty_digest": self.duty["digest"],
            "shift_end": end,
        }

    def consent(self, art, shift, cid, paragraphs, allowed, valid_until=None):
        person = art["header"]["manuscript"]["author_person_id"]
        signer = {"p-jia": JIA_SIGNER, "p-yi": YI_SIGNER}[person]
        return self.museum.make_consent(
            consent_id=cid,
            author_person_id=person,
            manuscript_digest=art["digest"],
            shift=shift,
            paragraphs=paragraphs,
            allowed_signatures=allowed,
            issued_at=NOW,
            valid_until=valid_until,
            signer=signer,
        )


def header(title):
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def show(label, value):
    print(f"{label}: {json.dumps(value, ensure_ascii=False)}")


def main() -> None:
    base = Path(tempfile.mkdtemp(prefix="museum-demo-"))
    print("demo state:", base)
    w = World(base)
    m = w.museum

    # 1. Baseline ---------------------------------------------------------
    header("1. Baseline: only the designated second paragraph is exhibit-able")
    jia_v = w.manuscript("p-jia", "m-jia", "V", JIA_BODY)
    m.receive_release(jia_v)
    shift1 = w.shift()
    jia_consent = w.consent(
        jia_v, shift1, "c-jia",
        paragraphs=[
            {"index": 0, "scope": PERMANENT_INTERNAL},
            {"index": 1, "scope": PUBLIC_AFTER_SHIFT},
        ],
        allowed=[ABBREVIATION],
    )
    m.register_consent(jia_consent)
    m.place_order(
        order_id="ord-jia", scheme=SCHEME_EARLY,
        manuscript_digest=jia_v["digest"], consent_id="c-jia",
        shift=shift1, gallery_id="gallery-standard", paragraphs=[1],
    )
    m.submit_order("ord-jia")
    m.open_due(NIGHT_END)
    visitor = m.visitor_page(shift1["occurrence"])
    show("visitor page count", len(visitor))
    show("visitor sees indices", [p["index"] for p in visitor[0]["paragraphs"]])
    show("visitor text", [p["text"] for p in visitor[0]["paragraphs"]])
    show("signature", visitor[0]["signature"])
    print("internal paragraph present in public page?",
          "first paragraph" in json.dumps(visitor, ensure_ascii=False))

    # 2. Abbreviation collision ------------------------------------------
    header("2. Same abbreviation cannot transfer an approval")
    yi_v = w.manuscript("p-yi", "m-yi", "V", YI_BODY)
    m.receive_release(yi_v)
    yi_consent = w.consent(
        yi_v, shift1, "c-yi",
        paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
        allowed=[ABBREVIATION],
    )
    m.register_consent(yi_consent)
    try:
        m.place_order(
            order_id="ord-swap", scheme=SCHEME_EARLY,
            manuscript_digest=jia_v["digest"], consent_id="c-yi",
            shift=shift1, gallery_id="gallery-standard", paragraphs=[1],
        )
    except BindingError as e:
        print("swap Yi's consent onto Jia's V -> rejected:", e)

    # 3. Full-name-only gallery ------------------------------------------
    header("3. Full-name-only gallery refuses an abbreviation-only author")
    try:
        m.place_order(
            order_id="ord-full", scheme=SCHEME_EARLY,
            manuscript_digest=jia_v["digest"], consent_id="c-jia",
            shift=shift1, gallery_id="gallery-fullname-only", paragraphs=[1],
        )
    except BindingError as e:
        print("Jia (abbr only) in full-name-only gallery -> rejected:", e)

    # 4. Early custody vs last-minute stop order --------------------------
    header("4. Early custody opens despite a stop order; last-minute stop blocks")
    w4 = World(base / "stop-order")
    m = w4.museum
    shift2 = w4.shift(date="2026-11-28", occurrence="2026-11-28/night#1")
    j2 = w4.manuscript("p-jia", "m-jia", "V", JIA_BODY)
    m.receive_release(j2)
    c2 = w4.consent(
        j2, shift2, "c2",
        paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
        allowed=[ABBREVIATION],
        valid_until=NIGHT_END,
    )
    m.register_consent(c2)
    m.place_order(
        order_id="ord-early", scheme=SCHEME_EARLY,
        manuscript_digest=j2["digest"], consent_id="c2", shift=shift2,
        gallery_id="gallery-standard", paragraphs=[1],
    )
    m.submit_order("ord-early")  # sealed and entrusted before contact loss

    y2 = w4.manuscript("p-yi", "m-yi", "V", YI_BODY)
    m.receive_release(y2)
    c3 = w4.consent(
        y2, shift2, "c3",
        paragraphs=[{"index": 1, "scope": PUBLIC_AFTER_SHIFT}],
        allowed=[ABBREVIATION],
        valid_until=NIGHT_END,
    )
    m.register_consent(c3)
    m.place_order(
        order_id="ord-late", scheme=SCHEME_LAST_MINUTE,
        manuscript_digest=y2["digest"], consent_id="c3", shift=shift2,
        gallery_id="gallery-standard", paragraphs=[1],
    )
    print("stop early ->", m.record_stop_order(
        order_id="ord-early", reason="authority halt", issued_at=NOW))
    print("stop late  ->", m.record_stop_order(
        order_id="ord-late", reason="authority halt", issued_at=NOW))
    try:
        m.submit_order("ord-late")
    except SlotUnavailable as e:
        print("submit stopped last-minute order -> rejected:", e)
    m.open_due(NIGHT_END)
    show("shift-2 pages", [p["order_id"] for p in m.visitor_page(shift2["occurrence"])])

    # 5. Explain to authors ----------------------------------------------
    header("5. After re-contact, each author learns what actually went up")
    show("Jia publications", m.explain_to_author("p-jia"))
    show("Yi publications", m.explain_to_author("p-yi"))
    # 6a. Last slot, real reboot, box RECEIVED variant --------------------
    header("6a. Two orders share the last slot; box received -> Jia published")
    w2base = base / "received"
    w2 = World(w2base)
    m2 = w2.museum
    shift3 = w2.shift(date="2026-11-29", occurrence="2026-11-29/night#1")
    a_v = w2.manuscript("p-jia", "m-jia", "V", JIA_BODY)
    b_v = w2.manuscript("p-yi", "m-yi", "V", YI_BODY)
    m2.receive_release(a_v)
    m2.receive_release(b_v)
    ca = w2.consent(a_v, shift3, "ca",
                    [{"index": 1, "scope": PUBLIC_AFTER_SHIFT}], [ABBREVIATION])
    cb = w2.consent(b_v, shift3, "cb",
                    [{"index": 1, "scope": PUBLIC_AFTER_SHIFT}], [ABBREVIATION])
    m2.register_consent(ca)
    m2.register_consent(cb)
    m2.place_order(order_id="ord-a", scheme=SCHEME_EARLY,
                   manuscript_digest=a_v["digest"], consent_id="ca", shift=shift3,
                   gallery_id="gallery-standard", paragraphs=[1])
    m2.place_order(order_id="ord-b", scheme=SCHEME_EARLY,
                   manuscript_digest=b_v["digest"], consent_id="cb", shift=shift3,
                   gallery_id="gallery-standard", paragraphs=[1])
    sub_a = m2.submit_order("ord-a", ack_lost=True)
    print("A local marker (box got it, museum rebooted):", sub_a["status"])
    w2.reopen()  # real reboot
    try:
        w2.museum.submit_order("ord-b")
    except SlotUnclear as e:
        print("grant same slot to B before verifying -> rejected:", e)
    print("A retractable?", w2.museum.is_retractable(sub_a["submission_id"]))
    resolved = w2.museum.reconcile(sub_a["submission_id"])
    print("reconciled A against box ack log ->", resolved["status"])
    try:
        w2.museum.submit_order("ord-b")
    except SlotUnavailable as e:
        print("slot now provably occupied; B -> rejected:", e)
    w2.museum.open_due(NIGHT_END)
    show("shift-3 visitor pages", [p["order_id"] for p in w2.museum.visitor_page(shift3["occurrence"])])
    show("Jia publications", w2.museum.explain_to_author("p-jia")["count"])
    show("Yi publications", w2.museum.explain_to_author("p-yi")["count"])

    # 6b. Last slot, real reboot, box NOT RECEIVED variant ----------------
    header("6b. Two orders share the last slot; box missed it -> Yi published")
    w3 = World(base / "not-received")
    m3 = w3.museum
    shift4 = w3.shift(date="2026-11-29", occurrence="2026-11-29/night#2")
    a3 = w3.manuscript("p-jia", "m-jia", "V", JIA_BODY)
    b3 = w3.manuscript("p-yi", "m-yi", "V", YI_BODY)
    m3.receive_release(a3)
    m3.receive_release(b3)
    ca3 = w3.consent(a3, shift4, "ca3",
                     [{"index": 1, "scope": PUBLIC_AFTER_SHIFT}], [ABBREVIATION])
    cb3 = w3.consent(b3, shift4, "cb3",
                     [{"index": 1, "scope": PUBLIC_AFTER_SHIFT}], [ABBREVIATION])
    m3.register_consent(ca3)
    m3.register_consent(cb3)
    m3.place_order(order_id="ord-a3", scheme=SCHEME_EARLY,
                   manuscript_digest=a3["digest"], consent_id="ca3", shift=shift4,
                   gallery_id="gallery-standard", paragraphs=[1])
    m3.place_order(order_id="ord-b3", scheme=SCHEME_EARLY,
                   manuscript_digest=b3["digest"], consent_id="cb3", shift=shift4,
                   gallery_id="gallery-standard", paragraphs=[1])
    sub_a3 = m3.submit_order("ord-a3", deliver=False)  # never reached the box
    print("A local marker (backend sent, box never got it):", sub_a3["status"])
    w3.reopen()  # real reboot
    try:
        w3.museum.submit_order("ord-b3")
    except SlotUnclear as e:
        print("grant same slot to B before verifying -> rejected:", e)
    print("A retractable before reconcile?", w3.museum.is_retractable(sub_a3["submission_id"]))
    resolved3 = w3.museum.reconcile(sub_a3["submission_id"])
    print("reconciled A against box ack log ->", resolved3["status"])
    print("A retractable after proving not received?",
          w3.museum.is_retractable(sub_a3["submission_id"]))
    sub_b3 = w3.museum.submit_order("ord-b3")
    print("B hand-over ->", sub_b3["status"])
    w3.museum.open_due(NIGHT_END)
    show("shift-4 visitor pages", [p["order_id"] for p in w3.museum.visitor_page(shift4["occurrence"])])
    show("Jia publications", w3.museum.explain_to_author("p-jia")["count"])
    show("Yi publications", w3.museum.explain_to_author("p-yi")["count"])

    print("\nAll museum demo steps completed.")
    print("Run `python3 -m unittest discover -s tests -v` for the assertions.")


if __name__ == "__main__":
    main()
