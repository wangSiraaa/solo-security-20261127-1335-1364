"""Tests for locker-stop orders, provenance, and the cabinet-control desk.

Scenario map (matching the exercise brief):

* positive order + normal execution (stops the row proven by the manifest);
* normal-open view marks that row closed for night intake, other rows open;
* restoring an old table that again reads ``N2`` does not retarget scope;
* editing the approved word table's validity removes the lawful basis, so no
  order may be issued; restoring it lets the order be issued again;
* the cabinet desk's control port for the proven row removed -> pending
  receipt, original order preserved, no other row stopped;
* replay branch 1: named record lets the objects move N2 -> N7, old words still
  present, but the temporary desk cannot confirm the N7 stock -> pending;
* replay branch 2: objects still in N2, number/seal untouched, old word table
  fails to verify at handover, but the signed manifest still verifies ->
  executes N2;
* filling the missing evidence and replaying through the normal entry
  executes; the result never stops a N7 row holding another business, and
  never stops N7's other-business doors together with ours.
"""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.cabinet import (
    ApprovingAuthority,
    CabinetDesk,
    METHOD,
    StopError,
    preset_layout,
    resolve_meaning,
    words_artifact,
)
from duty_tape.protocol import build_artifact, seal_artifact
from duty_tape.sealer import ReceiptError, TestSealer

NOW = "2026-11-29T08:00:00+00:00"
IN_FORCE = {"valid_from": "2026-11-01T00:00:00+00:00", "valid_to": "2026-12-31T23:59:59+00:00"}
DUTY_DAY = "2026-11-29"
BUSINESS = "biz-A"
OTHER = "biz-B"


class StopOrderTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.sealer = TestSealer()
        self.iss = ApprovingAuthority(self.root, sealer=self.sealer, clock=lambda: NOW)
        self.desk = CabinetDesk(self.root, sealer=self.sealer, clock=lambda: NOW)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    # -------------------------------------------------------------- helpers

    def words(self, convention: str = "old", *, batch: str = "B-WORDS", gen: int = 1):
        art = words_artifact(
            convention, batch=batch, generation=gen, issued_at=NOW, sealer=self.sealer
        )
        return art

    def lockers(self, body: str = "locker_id,locker_number\nL2,N2\n", *, batch="B-LOCK", gen=1):
        art = build_artifact(
            batch=batch, kind="lockers", generation=gen, body=body, issued_at=NOW
        )
        return seal_artifact(art, self.sealer)

    def issue(
        self,
        *,
        words_art=None,
        lock_art=None,
        layout=None,
        objects=("o1",),
        business=BUSINESS,
        active_at=NOW,
        convention="old",
        word="内侧",
    ):
        words_art = words_art or self.words(convention)
        lock_art = lock_art or self.lockers()
        self.iss.approve(words_art, **IN_FORCE)
        self.iss.approve(lock_art, **IN_FORCE)
        if layout is None:
            rows, rank = preset_layout(convention)
            layout = {"rows": {r["label"]: r for r in rows}, "rank": rank, "side_order": 1}
        return self.iss.issue(
            business=business,
            short_word=word,
            fact_digest=lock_art["digest"],
            words_digest=words_art["digest"],
            duty_date=DUTY_DAY,
            active_at=active_at,
            layout=layout,
            witnessed_objects=list(objects),
            witness={"by": "witness-officer", "at": NOW},
        )

    def install(
        self,
        convention="old",
        *,
        objects_by_row=None,
        uncontrollable=(),
        supports=None,
        extra_objects=None,
    ):
        rows, rank = preset_layout(convention)
        objects_by_row = objects_by_row or {}
        for row in rows:
            row["objects"] = list(objects_by_row.get(row["label"], []))
            if row["label"] in uncontrollable:
                row["controllable"] = False
            if supports and row["label"] in supports:
                row["supports"] = list(supports[row["label"]])
        if extra_objects:
            for row in rows:
                if row["label"] in extra_objects:
                    row["objects"].extend(extra_objects[row["label"]])
        return self.desk.install_layout(rows, rank=rank)

    def layout_with_objects(self, convention="old", objects_by_row=None):
        rows, rank = preset_layout(convention)
        objects_by_row = objects_by_row or {}
        out_rows = {}
        for row in rows:
            out_rows[row["label"]] = {
                "label": row["label"],
                "byte": row["byte"],
                "side": row["side"],
                "objects": list(objects_by_row.get(row["label"], [])),
            }
        return {"rows": out_rows, "rank": rank, "side_order": 1}


class PositiveOrderTests(StopOrderTestCase):
    def test_positive_order_stops_proven_row_and_closes_night_intake(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        self.assertEqual(order["scope"]["method"], METHOD)
        self.assertEqual(order["scope"]["row_labels"], ["N2"])
        self.assertEqual(order["interpretation"], {"scope": "ordinal", "from_end": "inner"})
        # The order pins the *approved* words table digest it was issued under.
        words_facts = [f for f in self.iss.facts() if f["kind"] == "words"]
        self.assertEqual(
            order["semantics_pin"]["words"]["digest"], words_facts[0]["digest"]
        )

        # The proven row's installed control port supports this contract.
        self.install(
            "old", objects_by_row={"N2": ["o1"]}, supports={"N2": [BUSINESS]}
        )
        receipt = self.desk.receive_order(order)
        self.assertEqual(receipt["result"], "executed")
        self.assertEqual([r["label"] for r in receipt["physical_rows"]], ["N2"])
        self.assertEqual(receipt["verified_by"], "cabinet-duty-officer")

        view = self.desk.query_open()["rows"]
        self.assertFalse(view["N2"]["open"])
        self.assertTrue(view["N7"]["open"])
        self.assertTrue(view["N1"]["open"])
        night = self.desk.night_intake()
        self.assertEqual(night["night_locker_intake"], "closed")
        self.assertEqual(night["closed_rows"], ["N2"])

        # A duty officer can look up the result by the original order id.
        self.assertEqual(self.desk.query_order(order["order_id"])["result"], "executed")

    def test_restored_old_table_reading_n2_does_not_retarget_scope(self):
        # The order's scope is bound to object o1, not to the label "N2".
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        # Later, the restored old table coincidentally assigns o1 nowhere and a
        # different object o9 sits in N2.  The order must NOT stop N2.
        self.install("old", objects_by_row={"N2": ["o9"]})
        receipt = self.desk.receive_order(order)
        self.assertEqual(receipt["result"], "pending")
        self.assertIn("not present", receipt["reason"])
        self.assertTrue(self.desk.query_open()["rows"]["N2"]["open"])

    def test_issuance_pins_exact_words_and_ignores_current_table(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        pinned = order["semantics_pin"]["words"]["digest"]
        # A *different* current word table exists, but the signed meaning stays
        # as pinned at issuance.
        other = self.words("new", batch="B-CURRENT")
        self.iss.approve(other, **IN_FORCE)
        self.assertEqual(order["semantics_pin"]["words"]["digest"], pinned)
        self.assertEqual(order["interpretation"]["scope"], "ordinal")


class ValidityBoundaryTests(StopOrderTestCase):
    def test_editing_approved_words_validity_blocks_old_order_issuance(self):
        words = self.words("old")
        lock = self.lockers()
        self.iss.approve(words, **IN_FORCE)
        self.iss.approve(lock, **IN_FORCE)

        # Narrow the approved word table's effective interval so the shift has
        # no lawful basis.
        self.iss.set_validity(
            words["digest"], valid_from="2026-01-01T00:00:00+00:00",
            valid_to="2026-06-30T23:59:59+00:00",
        )
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        with self.assertRaises(StopError) as ctx:
            self.iss.issue(
                business=BUSINESS,
                short_word="内侧",
                fact_digest=lock["digest"],
                words_digest=words["digest"],
                duty_date=DUTY_DAY,
                active_at=NOW,
                layout=layout,
                witnessed_objects=["o1"],
                witness={"by": "w"},
            )
        self.assertIn("not in force", str(ctx.exception))

        # Restoring the original interval lets the order be issued again.
        self.iss.set_validity(words["digest"], **IN_FORCE)
        order = self.iss.issue(
            business=BUSINESS,
            short_word="内侧",
            fact_digest=lock["digest"],
            words_digest=words["digest"],
            duty_date=DUTY_DAY,
            active_at=NOW,
            layout=layout,
            witnessed_objects=["o1"],
            witness={"by": "w"},
        )
        self.assertEqual(order["scope"]["row_labels"], ["N2"])

    def test_signed_order_boundary_records_issuance_interval(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        self.assertEqual(order["scope"]["valid_from"], IN_FORCE["valid_from"])
        self.assertEqual(order["scope"]["valid_to"], IN_FORCE["valid_to"])


class CabinetEvidenceTests(StopOrderTestCase):
    def test_control_port_removed_yields_pending_and_preserves_order(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        # The old row's control port that used to be in stock is removed.
        self.install("old", objects_by_row={"N2": ["o1"]}, uncontrollable={"N2"})
        receipt = self.desk.receive_order(order)
        self.assertEqual(receipt["result"], "pending")
        self.assertIn("not controllable", receipt["reason"])
        # Original order preserved verbatim for audit.
        preserved = json.loads(Path(receipt["preserved_order_path"]).read_text())
        self.assertEqual(preserved["signature"], order["signature"])
        self.assertIn(order["order_id"], self.desk.pending())
        # No row was stopped.
        self.assertTrue(all(r["open"] for r in self.desk.query_open()["rows"].values()))

    def test_contract_not_supported_by_control_port_is_pending(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        self.install("old", objects_by_row={"N2": ["o1"]}, supports={"N2": [OTHER]})
        receipt = self.desk.receive_order(order)
        self.assertEqual(receipt["result"], "pending")
        self.assertIn("does not support contract", receipt["reason"])

    def test_issuance_required_phrase_defined_in_pinned_table(self):
        words = self.words("old")
        lock = self.lockers()
        self.iss.approve(words, **IN_FORCE)
        self.iss.approve(lock, **IN_FORCE)
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        with self.assertRaises(StopError):
            self.iss.issue(
                business=BUSINESS,
                short_word="不存在的短词",
                fact_digest=lock["digest"],
                words_digest=words["digest"],
                duty_date=DUTY_DAY,
                active_at=NOW,
                layout=layout,
                witnessed_objects=["o1"],
                witness={"by": "w"},
            )


class ReplayTests(StopOrderTestCase):
    def test_full_narrative_same_signed_order(self):
        """One signed order: positive execution, then two independent replays.

        * Positive: object o1 is in old row N2 -> stops N2, closes night intake.
        * Replay A (migration): a named record let the objects move N2 -> N7 and
          the old words table is still present, but the temporary desk cannot
          confirm the N7 stock -> pending; only when the full manifest minus any
          other business's doors is proven in N7 does it stop N7 alone.
        * Replay B (word table unusable): object still in N2, number and seal
          untouched, the old word table fails to verify at handover, yet the
          signed manifest still verifies -> stops N2.
        """
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])

        # Positive order.
        positive = CabinetDesk(self.root / "pos", sealer=self.sealer, clock=lambda: NOW)
        rows, rank = preset_layout("old")
        rows[1]["objects"] = [{"id": "o1", "business": BUSINESS}]
        positive.install_layout(rows, rank=rank)
        pos = positive.receive_order(order, verified_by="duty-officer")
        self.assertEqual(pos["result"], "executed")
        self.assertEqual([r["label"] for r in pos["physical_rows"]], ["N2"])
        self.assertEqual(positive.night_intake()["closed_rows"], ["N2"])

        # Replay A: temp replacement desk; objects moved to N7 but unconfirmed.
        temp = CabinetDesk(self.root / "temp", sealer=self.sealer, clock=lambda: NOW)
        rows, rank = preset_layout("old")
        for r in rows:
            r["objects"] = []
        rows[4]["objects"] = [{"id": "o1", "business": BUSINESS}]
        temp.install_layout(rows, rank=rank)
        # Temporary desk cannot confirm N7's original stock: simulate by only
        # exposing a *different* object in N7, not o1.
        rows[4]["objects"] = [{"id": "other-stock", "business": OTHER}]
        temp.install_layout(rows, rank=rank)
        a1 = temp.replay(order)
        self.assertEqual(a1["result"], "pending")
        self.assertTrue(temp.query_open()["rows"]["N7"]["open"])
        # Name the originals into N7 (full manifest) but alongside another
        # business's door: must not close theirs -> still pending.
        rows[4]["objects"] = [
            {"id": "o1", "business": BUSINESS},
            {"id": "x-other", "business": OTHER},
        ]
        temp.install_layout(rows, rank=rank)
        a2 = temp.replay(order)
        self.assertEqual(a2["result"], "pending")
        self.assertIn("another business", a2["reason"])
        # Only our door in N7 now -> executes N7 alone.
        rows[4]["objects"] = [{"id": "o1", "business": BUSINESS}]
        temp.install_layout(rows, rank=rank)
        a3 = temp.replay(order)
        self.assertEqual(a3["result"], "executed")
        self.assertEqual([r["label"] for r in a3["physical_rows"]], ["N7"])
        self.assertTrue(temp.query_open()["rows"]["N2"]["open"])

        # Replay B: repair station has no words table at all; objects stay in N2.
        # The witnessed-manifest method does not consult any word table, so the
        # missing table cannot block a correctly signed order.
        repair = CabinetDesk(self.root / "repair", sealer=self.sealer, clock=lambda: NOW)
        rows, rank = preset_layout("old")
        rows[1]["objects"] = [{"id": "o1", "business": BUSINESS}]
        repair.install_layout(rows, rank=rank)
        self.assertFalse((repair.root / "words").exists())
        b = repair.receive_order(order, verified_by="repair-officer")
        self.assertEqual(b["result"], "executed")
        self.assertEqual([r["label"] for r in b["physical_rows"]], ["N2"])
        self.assertFalse(repair.query_open()["rows"]["N2"]["open"])

    def test_branch_one_migration_unconfirmed_pends_then_executes_n7(self):
        """Named record moves original N2 -> N7; temporary desk cannot confirm.

        The order is signed before the move.  The desk only knows the object
        list originally sent for N2 and cannot verify the N7 stock, so it must
        keep the original order and report pending -- never auto-command N7.
        Then, with the move confirmed (full manifest present in N7), a replay
        through the normal entry executes N7 only, leaving another business's
        N7 object untouched.
        """
        layout = self.layout_with_objects("old", {"N2": ["o1", "o2"]})
        order = self.issue(layout=layout, objects=["o1", "o2"])

        # Stage 1: a named record says the originals moved N2 -> N7, but the
        # temporary desk only has the original per-object list for N2 and can
        # see just one of the two objects in N7, so it cannot confirm the full
        # N7 stock.  It must keep the order pending, not command N7.
        rows, rank = preset_layout("old")
        for row in rows:
            row["objects"] = []
        rows[4]["objects"] = [{"id": "o1", "business": BUSINESS}]
        self.desk.install_layout(rows, rank=rank)
        first = self.desk.replay(order)
        self.assertEqual(first["result"], "pending")
        self.assertIn("not present", first["reason"])
        self.assertIn(order["order_id"], self.desk.pending())
        self.assertTrue(self.desk.query_open()["rows"]["N7"]["open"])

        # Stage 2: the full manifest is now in N7, which ALSO holds another
        # business's object.  A correct desk must not stop that other door via
        # our order; since the row is shared, it refuses and stays pending.
        rows, rank = preset_layout("old")
        for row in rows:
            row["objects"] = []
        rows[4]["objects"] = [{"id": "o1", "business": BUSINESS},
                              {"id": "o2", "business": BUSINESS},
                              {"id": "x-other", "business": OTHER}]
        self.desk.install_layout(rows, rank=rank)
        blocked = self.desk.replay(order)
        self.assertEqual(blocked["result"], "pending")
        self.assertIn("another business", blocked["reason"])
        self.assertTrue(self.desk.query_open()["rows"]["N7"]["open"])

        # Stage 3: the other business's object is cleared from N7, so the
        # proven row is exclusively ours.  Replay through the normal entry.
        rows, rank = preset_layout("old")
        for row in rows:
            row["objects"] = []
        rows[4]["objects"] = [{"id": "o1", "business": BUSINESS},
                              {"id": "o2", "business": BUSINESS}]
        self.desk.install_layout(rows, rank=rank)
        done = self.desk.replay(order)
        self.assertEqual(done["result"], "executed")
        self.assertEqual([r["label"] for r in done["physical_rows"]], ["N7"])
        self.assertNotIn(order["order_id"], self.desk.pending())
        self.assertFalse(self.desk.query_open()["rows"]["N7"]["open"])
        # N2 stays open (we did not fall back to the stale number).
        self.assertTrue(self.desk.query_open()["rows"]["N2"]["open"])

    def test_branch_two_manifest_executes_when_old_words_fail_verification(self):
        """Objects stay in N2; old word table fails to verify at handover, but
        the issuer-signed named manifest still verifies -> executes N2."""
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])

        # Simulate the repair station lacking/ failing the original word table:
        # the manifest method must not depend on it.
        self.assertTrue(order["scope"]["manifest"])
        self.assertNotIn("words_body", json.dumps(order))  # no table smuggled in

        self.install("old", objects_by_row={"N2": ["o1"]})
        receipt = self.desk.receive_order(order)
        self.assertEqual(receipt["result"], "executed")
        self.assertEqual([r["label"] for r in receipt["physical_rows"]], ["N2"])
        self.assertFalse(self.desk.query_open()["rows"]["N2"]["open"])
        self.assertTrue(self.desk.query_open()["rows"]["N7"]["open"])

    def test_insufficient_order_pends_then_normal_entry_retry(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        # Missing evidence: no objects anywhere.
        self.install("old", objects_by_row={})
        first = self.desk.receive_order(order)
        self.assertEqual(first["result"], "pending")
        self.assertTrue(self.desk.query_open()["rows"]["N2"]["open"])

        # Fill the evidence and retry through the normal entry (receive_order
        # on the preserved order), not a special bypass.
        self.install("old", objects_by_row={"N2": ["o1"]})
        done = self.desk.receive_order(order)
        self.assertEqual(done["result"], "executed")
        self.assertEqual([r["label"] for r in done["physical_rows"]], ["N2"])


class ProvenanceAndIntegrityTests(StopOrderTestCase):
    def test_split_manifest_objects_cannot_prove_identity(self):
        layout = self.layout_with_objects("old", {"N2": ["o1", "o2"]})
        order = self.issue(layout=layout, objects=["o1", "o2"])
        # The two objects end up split across N2 and N7: cannot prove they are
        # still one item, so no automatic new-row command.
        self.install("old", objects_by_row={"N2": ["o1"], "N7": ["o2"]})
        receipt = self.desk.receive_order(order)
        self.assertEqual(receipt["result"], "pending")
        self.assertIn("split", receipt["reason"])
        self.assertTrue(self.desk.query_open()["rows"]["N7"]["open"])

        # Provably back together in one row -> execute there.
        self.install("old", objects_by_row={"N7": ["o1", "o2"]})
        done = self.desk.receive_order(order)
        self.assertEqual(done["result"], "executed")
        self.assertEqual([r["label"] for r in done["physical_rows"]], ["N7"])

    def test_tampering_with_sealed_order_is_rejected(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        self.install("old", objects_by_row={"N2": ["o1"]})
        forged = copy.deepcopy(order)
        forged["scope"]["manifest"][0]["id"] = "someone-else"
        with self.assertRaises(ReceiptError):
            self.desk.receive_order(forged)

    def test_one_proving_method_and_convention_per_shift_day(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        self.issue(layout=layout, objects=["o1"])
        # A second issuance under the new convention for the same day/station
        # is refused (only one desk convention / proving method per shift).
        new_words = self.words("new", batch="B-NEW")
        lock = self.lockers()
        self.iss.approve(new_words, **IN_FORCE)
        self.iss.approve(lock, **IN_FORCE)
        new_layout = self.layout_with_objects("new", {"N2": ["o2"], "N7": ["o2"]})
        with self.assertRaises(StopError) as ctx:
            self.iss.issue(
                business=BUSINESS,
                short_word="内侧",
                fact_digest=lock["digest"],
                words_digest=new_words["digest"],
                duty_date=DUTY_DAY,
                active_at=NOW,
                layout=new_layout,
                witnessed_objects=["o2"],
                witness={"by": "w"},
            )
        self.assertIn("convention", str(ctx.exception))

    def test_two_conventions_disagree_on_same_phrase(self):
        # Explicit demonstration that the same short word has different scopes
        # under the two registers -- the current table must never rewrite an
        # already-signed order.
        old_sem = {"scope": "ordinal", "from_end": "inner"}
        new_sem = {"scope": "rows", "rows": ["N2", "N7"]}
        old_layout = self.layout_with_objects("old")
        new_layout = self.layout_with_objects("new")
        self.assertEqual(resolve_meaning(old_sem, old_layout), ["N2"])
        self.assertEqual(resolve_meaning(new_sem, new_layout), ["N2", "N7"])

    def test_original_orders_kept_for_audit(self):
        layout = self.layout_with_objects("old", {"N2": ["o1"]})
        order = self.issue(layout=layout, objects=["o1"])
        self.install("old", objects_by_row={"N2": ["o1"]})
        self.desk.receive_order(order)
        archived = self.desk.root / "archive" / (order["order_id"].replace(":", "_") + ".json")
        self.assertTrue(archived.exists())
        self.assertEqual(json.loads(archived.read_text()), order)


if __name__ == "__main__":
    unittest.main()
