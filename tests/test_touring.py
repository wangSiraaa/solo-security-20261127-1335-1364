from __future__ import annotations

import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio, TouringOffice, TouringReceiver  # noqa: E402
from subtitle_studio.acceptance import run_touring_acceptance  # noqa: E402
from subtitle_studio.errors import (  # noqa: E402
    AgreementError,
    DeliveryError,
    FrameMismatch,
    OrderError,
)

PACKAGES = ROOT / "packages"
EXAMPLES = ROOT / "examples" / "touring"

PRIVATE_TOKENS = [
    "heng3",
    "dong_body",
    "dong_narrow",
    "dong_wide",
    "dong_flourish",
    "xi_body",
    "ye_pie",
    "ye_body",
    "lan_body",
    "lu_body",
    "wu_hook",
    "ask3",
    "dongxi",
    "admission",
]


def _load(name: str) -> dict:
    return json.loads((EXAMPLES / name).read_text(encoding="utf-8"))


class TouringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.studio = FontStudio(store_dir=self.root / "store")
        self.receipt = self.studio.import_path(PACKAGES / "dongxi.json")
        self.office = TouringOffice(self.studio)
        self.agreement = _load("agreement.dongxi.json")
        self.full_order = _load("order.full.json")
        self.out_root = self.root / "deliveries"
        self.report = self.office.export_order(
            "dongxi", self.agreement, self.full_order, self.out_root
        )
        self.delivery_dir = Path(self.report["out_dir"])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # ---------- helpers ----------

    def assert_sanitized(self, delivery_dir: Path, allowed_chars: set[str]) -> None:
        files = {p.name for p in delivery_dir.iterdir() if p.is_file()}
        self.assertEqual(files, {"manifest.json", "parts.json", "glyphs.json"})
        glyphs = json.loads((delivery_dir / "glyphs.json").read_text(encoding="utf-8"))
        self.assertEqual(set(glyphs), allowed_chars)
        for path in delivery_dir.iterdir():
            data = path.read_bytes()
            for token in PRIVATE_TOKENS:
                self.assertNotIn(token.encode("utf-8"), data, (path.name, token))

    # ---------- the built-in narrative ----------

    def test_touring_acceptance_narrative(self) -> None:
        result = run_touring_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 9)

    # ---------- 制包 ----------

    def test_full_order_delivers_dong_and_xi(self) -> None:
        self.assertTrue(self.report["complete"])
        self.assertEqual(set(self.report["delivered"]), {"东", "西"})
        self.assertEqual(self.report["undelivered"], {})
        self.assertEqual(self.report["spec"], {"font_size": 5, "width": 8})
        # 西's photo-only 夜-component was replaced by the public equivalent.
        self.assertEqual(len(self.report["substitutions"]["西"]), 1)
        self.assert_sanitized(self.delivery_dir, {"东", "西"})

    def test_shared_stroke_is_one_public_part(self) -> None:
        dong_parts = set(self.report["delivered"]["东"]["parts"])
        xi_parts = set(self.report["delivered"]["西"]["parts"])
        shared = dong_parts & xi_parts
        self.assertEqual(len(shared), 1)
        parts = json.loads((self.delivery_dir / "parts.json").read_text(encoding="utf-8"))
        self.assertEqual(len(parts), 3)  # dong body, xi body, the shared bar

    def test_unapproved_and_unsigned_specs_are_refused(self) -> None:
        spot = self.office.export_order(
            "dongxi", self.agreement, _load("order.spot-lan.json"), self.out_root
        )
        self.assertEqual(spot["delivered"], {})
        self.assertEqual(spot["refused"], {"岚": "not_approved"})
        wide = self.office.export_order(
            "dongxi", self.agreement, _load("order.wide.json"), self.out_root
        )
        self.assertEqual(wide["refused"], {"东": "spec_not_signed"})
        self.assertEqual(wide["requires_separate_handling"], ["东"])

    def test_order_needing_separate_handling(self) -> None:
        sep = self.office.export_order(
            "dongxi", self.agreement, _load("order.separate.json"), self.out_root
        )
        self.assertEqual(set(sep["delivered"]), {"东"})
        self.assertEqual(
            sep["undelivered"], {"露": "restricted_material_without_public_equivalent"}
        )
        self.assertFalse(sep["complete"])
        self.assertEqual(sep["requires_separate_handling"], ["露"])
        # 露's editable body must not leak into the partial delivery either.
        self.assert_sanitized(Path(sep["out_dir"]), {"东"})

    def test_photo_contract_is_a_different_plate_maker(self) -> None:
        photo = copy.deepcopy(self.agreement)
        photo["contract"] = "photo_plate"
        with self.assertRaises(AgreementError):
            self.office.export_order("dongxi", photo, self.full_order, self.out_root)

    def test_agreement_and_order_validation(self) -> None:
        bad = copy.deepcopy(self.agreement)
        bad["materials"]["heng3"] = "everything"
        with self.assertRaises(AgreementError):
            self.office.export_order("dongxi", bad, self.full_order, self.out_root)
        bad2 = copy.deepcopy(self.agreement)
        bad2["public_equivalents"]["ye_pie"] = [{"op": "ref", "ref": "ye_pie"}]
        with self.assertRaises(AgreementError):
            self.office.export_order("dongxi", bad2, self.full_order, self.out_root)
        with self.assertRaises(OrderError):
            self.office.export_order(
                "dongxi", self.agreement, {"schema": "touring-order/1", "chars": []}, self.out_root
            )

    # ---------- 巡展排字 ----------

    def test_receiver_verifies_and_composes_from_real_delivery(self) -> None:
        receiver = TouringReceiver(self.delivery_dir, frame_width=16)
        report = receiver.verification_report()
        self.assertTrue(report["verified"])
        lock = receiver.compose("东西")
        self.assertEqual(lock["canvas"]["filled_cells"], 21)
        self.assertTrue(all(g["outcome"] == "committed" for g in lock["glyph_results"]))
        self.assertTrue(all(g["delivery_status"] == "exhibited" for g in lock["glyph_results"]))
        # A new line of approved text, composed without the in-house store.
        reverse = receiver.compose("西东")
        self.assertEqual(reverse["glyph_results"][0]["requested_char"], "西")
        self.assertEqual(reverse["canvas"]["filled_cells"], 21)

    def test_receiver_refuses_unlisted_characters(self) -> None:
        receiver = TouringReceiver(self.delivery_dir)
        probe = receiver.compose("东岚")
        self.assertEqual(probe["glyph_results"][0]["delivery_status"], "exhibited")
        self.assertEqual(probe["glyph_results"][1]["delivery_status"], "not_in_receiving_list")
        self.assertEqual(probe["glyph_results"][1]["rendered_char"], "?")

    def test_tampered_delivery_is_rejected(self) -> None:
        parts_path = self.delivery_dir / "parts.json"
        parts = json.loads(parts_path.read_text(encoding="utf-8"))
        alias = self.report["delivered"]["东"]["parts"][0]
        parts[alias] = parts[alias][:1]
        parts_path.write_text(json.dumps(parts, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(DeliveryError):
            TouringReceiver(self.delivery_dir)

    def test_workshop_edit_shared_stroke_and_relayout(self) -> None:
        receiver = TouringReceiver(self.delivery_dir, frame_width=16)
        shared = set(self.report["delivered"]["东"]["parts"]) & set(
            self.report["delivered"]["西"]["parts"]
        )
        alias = shared.pop()
        before = receiver.compose("东西")["canvas"]["matrix"]
        receiver.edit_part(alias, [{"op": "square", "x": 0, "y": 0}, {"op": "square", "x": 1, "y": 0}])
        after = receiver.compose("东西")["canvas"]["matrix"]
        self.assertNotEqual(before, after)
        self.assertEqual(after[1][2], 0)  # 东's bar lost its third cell
        self.assertEqual(after[0][6], 0)  # 西's bar lost its third cell
        self.assertEqual(sum(sum(row) for row in after), 19)
        self.assertTrue(receiver.verification_report()["locally_modified"])

    def test_edit_part_stays_inside_the_delivery(self) -> None:
        receiver = TouringReceiver(self.delivery_dir)
        with self.assertRaises(DeliveryError):
            receiver.edit_part("pt_does_not_exist", [{"op": "square", "x": 0, "y": 0}])
        alias = self.report["delivered"]["东"]["parts"][0]
        with self.assertRaises(DeliveryError):
            receiver.edit_part(alias, [{"op": "ref", "ref": "smuggled"}])
        with self.assertRaises(DeliveryError):
            receiver.edit_part(alias, [{"op": "ref", "ref": alias}])

    def test_frame_narrowing_compares_contract_and_local(self) -> None:
        wide = TouringReceiver(self.delivery_dir, frame_width=16)
        self.assertTrue(wide.frame_report("东西")["fits"])
        narrow = TouringReceiver(self.delivery_dir, frame_width=7)
        report = narrow.frame_report("东西")
        self.assertEqual(report["contracted_width"], 8)
        self.assertEqual(report["frame_width"], 7)
        self.assertFalse(report["fits"])
        with self.assertRaises(FrameMismatch) as ctx:
            narrow.compose("东西")
        self.assertEqual(ctx.exception.report["contracted_width"], 8)
        self.assertEqual(ctx.exception.report["frame_width"], 7)

    # ---------- revocation / restoration ----------

    def test_revoke_xi_rebuild_and_restore(self) -> None:
        revoked = copy.deepcopy(self.agreement)
        revoked["chars"]["西"]["exhibit"] = False
        report2 = self.office.export_order("dongxi", revoked, self.full_order, self.out_root)
        self.assertEqual(set(report2["delivered"]), {"东"})
        self.assertEqual(report2["refused"], {"西": "not_approved"})
        self.assertNotEqual(report2["delivery_id"], self.report["delivery_id"])

        receiver2 = TouringReceiver(report2["out_dir"], frame_width=16)
        lock = receiver2.compose("东西")
        self.assertEqual(lock["glyph_results"][0]["delivery_status"], "exhibited")
        self.assertEqual(lock["glyph_results"][1]["delivery_status"], "refused:not_approved")

        # The old delivered fact stays queryable after the rebuild.
        facts = self.office.facts_for_char("西")
        self.assertEqual([f["status"] for f in facts], ["delivered", "refused"])
        self.assertEqual(facts[0]["delivery_id"], self.report["delivery_id"])

        # Restoring the authorization reproduces the original delivery id.
        report3 = self.office.export_order("dongxi", self.agreement, self.full_order, self.out_root)
        self.assertEqual(report3["delivery_id"], self.report["delivery_id"])
        self.assertTrue(report3["reused_existing"])
        self.assertEqual(
            [f["status"] for f in self.office.facts_for_char("西")],
            ["delivered", "refused", "delivered"],
        )

    # ---------- detachment & tokens ----------

    def test_receiver_is_detached_from_the_in_house_store(self) -> None:
        detached = self.root / "elsewhere" / self.delivery_dir.name
        detached.parent.mkdir()
        shutil.copytree(self.delivery_dir, detached)
        shutil.rmtree(self.root / "store")
        receiver = TouringReceiver(detached, frame_width=16)
        self.assertTrue(receiver.verification_report()["verified"])
        self.assertEqual(receiver.compose("东西")["canvas"]["filled_cells"], 21)

    def test_admission_token_is_not_a_receiving_list(self) -> None:
        admission_id = self.receipt["admission_id"]
        self.assertTrue(self.studio.verify_admission(admission_id)["valid"])
        # 岚 is classically admitted in-house, yet not deliverable externally.
        self.assertIn("岚", self.receipt["classic_glyphs"])
        manifest_text = (self.delivery_dir / "manifest.json").read_text(encoding="utf-8")
        self.assertNotIn("admission", manifest_text)

        fake = self.root / "fake"
        fake.mkdir()
        record = json.loads(
            (self.root / "store" / "admissions" / f"{admission_id}.json").read_text(encoding="utf-8")
        )
        (fake / "manifest.json").write_text(json.dumps(record), encoding="utf-8")
        with self.assertRaises(DeliveryError):
            TouringReceiver(fake)
        with self.assertRaises(DeliveryError):
            TouringReceiver(self.root / "does-not-exist")


if __name__ == "__main__":
    unittest.main()
