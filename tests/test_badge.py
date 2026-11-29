from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio, build_contract  # noqa: E402
from subtitle_studio.badge import (  # noqa: E402
    ACTIVE,
    SUPPLEMENTS,
    BadgeRegistry,
    FontBadgeRegistrar,
    GateService,
    MachineConfig,
    Shift,
    ShiftRoster,
    VenueAuthority,
    paint_supplement,
    read_supplement,
)
from subtitle_studio.badge_acceptance import run_badge_acceptance  # noqa: E402
from subtitle_studio.rotation import (  # noqa: E402
    CROSS_HALL_UNIQUE,
    PER_HALL_REUSE,
    FIXED,
    TOURING,
    Obligation,
    StationIssuer,
    SupplementAllocator,
    plan_rotation,
)

PACKAGES = ROOT / "packages"


def _pkg(name: str) -> dict:
    return json.loads((PACKAGES / f"{name}.json").read_text(encoding="utf-8"))


def _app(name: str, unit: str, holder: str, text: str) -> dict:
    return {
        "application_id": f"app-{name}-{holder}",
        "unit": unit,
        "holder": holder,
        "package": _pkg(name),
        "text": text,
        "size": {"font_size": 5, "line_width": 16},
    }


class BadgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_acceptance_narrative(self) -> None:
        result = run_badge_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 15)

    def test_supplement_is_read_from_pixels(self) -> None:
        matrix = [[0] * 7 for _ in range(6)]
        stamped = paint_supplement(matrix, SUPPLEMENTS["S-A"])
        self.assertEqual(read_supplement(stamped), SUPPLEMENTS["S-A"])
        # The code is two distinct masks; a mis-stamp cannot alias the other.
        self.assertNotEqual(read_supplement(paint_supplement(matrix, SUPPLEMENTS["S-B"])),
                            read_supplement(stamped))

    def test_full_hall_keeps_first_and_rejects_four_column_collision(self) -> None:
        registry = BadgeRegistry(build_contract("full_hall"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        jia = registrar.submit(_app("unit_jia", "甲单位", "甲一", "甲嘉"))
        self.assertTrue(jia["accepted"])
        yi = registrar.submit(_app("unit_yi", "乙单位", "乙一", "甲乙"))
        self.assertFalse(yi["accepted"])
        self.assertEqual(yi["reason"], "ambiguous_in_view")

    def test_primitive_name_does_not_rescue_a_collision(self) -> None:
        registry = BadgeRegistry(build_contract("full_hall"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        self.assertTrue(registrar.submit(_app("unit_jia", "甲单位", "甲一", "甲嘉"))["accepted"])
        # unit_ghost uses different primitive names but the same sampled strip.
        ghost = registrar.submit(_app("unit_ghost", "幻名单位", "幻一", "甲幻"))
        self.assertFalse(ghost["accepted"])
        self.assertEqual(ghost["reason"], "ambiguous_in_view")

    def test_branch_supplement_distinguishes_same_base(self) -> None:
        registry = BadgeRegistry(build_contract("branch"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        jia = registrar.submit(_app("unit_jia", "甲单位", "甲一", "甲嘉"),
                               supplement=SUPPLEMENTS["S-A"], scope="东厅")
        yi = registrar.submit(_app("unit_yi", "乙单位", "乙一", "甲乙"),
                              supplement=SUPPLEMENTS["S-B"], scope="东厅")
        self.assertTrue(jia["accepted"] and yi["accepted"])
        self.assertEqual(jia["record"]["view_bases"]["venue_machine"],
                         yi["record"]["view_bases"]["venue_machine"])

        auth = VenueAuthority()
        auth.authorize("甲一", "东厅")
        auth.authorize("乙一", "东厅")
        gate = GateService(registry, auth, MachineConfig(venue="东厅", view="venue_machine"))
        self.assertEqual(gate.verify(jia["face_matrix"])["unit"], "甲单位")
        self.assertEqual(gate.verify(yi["face_matrix"])["unit"], "乙单位")

    def test_revoked_watch_refuses_but_record_survives(self) -> None:
        registry = BadgeRegistry(build_contract("full_hall"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        jia = registrar.submit(_app("unit_jia", "甲单位", "甲一", "甲嘉"))
        auth = VenueAuthority()
        auth.authorize("甲一", "一号馆")
        gate = GateService(registry, auth, MachineConfig(venue="一号馆", view="venue_machine", contract_kind="full_hall"))
        self.assertEqual(gate.verify(jia["face_matrix"])["decision"], "accept")
        auth.revoke("甲一", "一号馆")
        verdict = gate.verify(jia["face_matrix"])
        self.assertEqual(verdict["decision"], "refuse")
        self.assertEqual(verdict["reason"], "not_authorized_at_venue")
        self.assertEqual(registry.get(jia["record"]["registration_id"]).status, ACTIVE)

    def test_gate_refuses_wrong_presenter(self) -> None:
        registry = BadgeRegistry(build_contract("full_hall"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        jia = registrar.submit(_app("unit_jia", "甲单位", "甲一", "甲嘉"))
        auth = VenueAuthority()
        auth.authorize("甲一", "一号馆")
        auth.authorize("乙一", "一号馆")
        gate = GateService(registry, auth, MachineConfig(venue="一号馆", view="venue_machine", contract_kind="full_hall"))
        verdict = gate.verify(jia["face_matrix"], presenter="乙一")
        self.assertEqual(verdict["decision"], "refuse")
        self.assertEqual(verdict["reason"], "holder_mismatch")
        self.assertEqual(verdict["recognised_unit"], "甲单位")

    def test_recovery_requires_confirmation(self) -> None:
        registry = BadgeRegistry(build_contract("branch"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        jia = registrar.submit(_app("unit_jia", "甲单位", "甲一", "甲嘉"),
                               supplement=SUPPLEMENTS["S-A"], scope="东厅")
        with self.assertRaises(Exception):
            registry.return_badge(jia["record"]["registration_id"], confirmation="nope")
        done = registry.return_badge(jia["record"]["registration_id"],
                                     confirmation="station_confirmed_return")
        self.assertEqual(done["status"], "returned")

    def test_rotation_reuses_codes_but_blocks_transfer_under_per_hall(self) -> None:
        contract = build_contract("branch")
        registry = BadgeRegistry(contract)
        registrar = FontBadgeRegistrar(self.studio, registry)
        alloc = SupplementAllocator(PER_HALL_REUSE)
        east = StationIssuer(registrar, registry, "东厅", alloc)
        west = StationIssuer(registrar, registry, "西厅", alloc)
        east_o = [
            Obligation("e-jia", "甲单位", "甲一", "东厅", FIXED, face=_app("unit_jia", "甲单位", "甲一", "甲嘉")),
            Obligation("e-bing", "丙单位", "丙一", "东厅", TOURING, face=_app("unit_bing", "丙单位", "丙一", "甲丙")),
        ]
        west_o = [Obligation("w-yi", "乙单位", "乙一", "西厅", FIXED, face=_app("unit_yi", "乙单位", "乙一", "甲乙"))]
        res = plan_rotation(east=east, west=west, east_obligations=east_o,
                            west_obligations=west_o, mode=PER_HALL_REUSE)
        self.assertIn("e-bing", res["east"]["issued"])
        self.assertIn("w-yi", res["west"]["issued"])
        self.assertTrue(set(res["east"]["used_codes"]) & set(res["west"]["used_codes"]))
        touring = east.issued["e-bing"]
        self.assertNotIn("西厅", registry.get(touring.registration_id).shared_to)

    def test_rotation_cross_hall_preserves_transfer(self) -> None:
        contract = build_contract("branch")
        registry = BadgeRegistry(contract)
        registrar = FontBadgeRegistrar(self.studio, registry)
        alloc = SupplementAllocator(CROSS_HALL_UNIQUE)
        east = StationIssuer(registrar, registry, "东厅", alloc)
        west = StationIssuer(registrar, registry, "西厅", alloc)
        east_o = [
            Obligation("e-jia", "甲单位", "甲一", "东厅", FIXED, face=_app("unit_jia", "甲单位", "甲一", "甲嘉")),
            Obligation("e-bing", "丙单位", "丙一", "东厅", TOURING, face=_app("unit_bing", "丙单位", "丙一", "甲丙")),
        ]
        west_o = [Obligation("w-yi", "乙单位", "乙一", "西厅", FIXED, face=_app("unit_yi", "乙单位", "乙一", "甲乙"))]
        plan_rotation(east=east, west=west, east_obligations=east_o,
                      west_obligations=west_o, mode=CROSS_HALL_UNIQUE)
        touring = east.issued["e-bing"]
        self.assertIn("西厅", registry.get(touring.registration_id).shared_to)

    def test_shortage_leaves_followable_stop_reason(self) -> None:
        contract = build_contract("branch")
        registry = BadgeRegistry(contract)
        registrar = FontBadgeRegistrar(self.studio, registry)
        issuer = StationIssuer(registrar, registry, "东厅", SupplementAllocator(PER_HALL_REUSE))
        obligations = [
            Obligation("a", "甲单位", "甲一", "东厅", FIXED, face=_app("unit_jia", "甲单位", "甲一", "甲嘉")),
            Obligation("b", "乙单位", "乙一", "东厅", FIXED, face=_app("unit_yi", "乙单位", "乙一", "甲乙")),
            Obligation("c", "丙单位", "丙一", "东厅", TOURING, face=_app("unit_bing", "丙单位", "丙一", "甲丙")),
        ]
        issuer.issue_all(obligations)
        self.assertEqual(set(issuer.issued), {"a", "b"})
        stop = issuer.deferred["c"]
        self.assertEqual(stop["reason"], "supplement_exhausted")
        self.assertTrue(stop["reference"].startswith("station:"))
        self.assertEqual(stop["followup"], "c")


    def test_substitution_and_space_are_judged_as_drawn(self) -> None:
        # A glyph that cannot finish under the machine slice is replaced by the
        # approved fallback.  Registration must store the *drawn* fallback, so
        # two different requested faces that both fall back collide.
        heavy = {
            "id": "heavy",
            "fallback": "?",
            "glyphs": {
                "甲": {"primitive": "many", "advance": 4},
                "嘉": {"primitive": "many", "advance": 4},
                "乙": {"primitive": "many", "advance": 4},
                "?": "ask",
            },
            "primitives": {
                "many": [{"op": "square", "x": i % 3, "y": i // 3} for i in range(24)],
                "ask": [{"op": "square", "x": 1, "y": 2}],
            },
        }
        registry = BadgeRegistry(build_contract("full_hall"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        a = registrar.submit(
            {"unit": "A", "holder": "a", "package": heavy, "text": "甲嘉",
             "size": {"font_size": 5, "line_width": 16}}
        )
        b = registrar.submit(
            {"unit": "B", "holder": "b", "package": heavy, "text": "甲乙",
             "size": {"font_size": 5, "line_width": 16}}
        )
        # Both faces are over-budget, so both render as the same fallback and
        # the second is rejected on the actual (substituted) strip.
        self.assertTrue(a["accepted"])
        self.assertTrue(all(g["outcome"] == "substituted" for g in a["font"]["actual_glyphs"]))
        self.assertFalse(b["accepted"])
        self.assertEqual(b["reason"], "ambiguous_in_view")

        # A space is a real 2-column advance; it changes the *full* face even
        # though the old-machine four columns (shared family mark) read alike.
        # Use isolated registries so the collision policy does not interfere.
        reg_s = BadgeRegistry(build_contract("full_hall"))
        spaced = FontBadgeRegistrar(self.studio, reg_s).submit(
            {"unit": "A", "holder": "a", "package": _pkg("unit_jia"), "text": "甲 嘉",
             "size": {"font_size": 5, "line_width": 16}}
        )
        reg_t = BadgeRegistry(build_contract("full_hall"))
        tight = FontBadgeRegistrar(self.studio, reg_t).submit(
            {"unit": "B", "holder": "b", "package": _pkg("unit_jia"), "text": "甲嘉",
             "size": {"font_size": 5, "line_width": 16}}
        )
        self.assertTrue(spaced["accepted"] and tight["accepted"])
        self.assertNotEqual(spaced["record"]["full_face"], tight["record"]["full_face"])

    def test_branch_empty_supplement_is_refused(self) -> None:
        registry = BadgeRegistry(build_contract("branch"))
        registrar = FontBadgeRegistrar(self.studio, registry)
        result = registrar.submit(
            _app("unit_jia", "甲单位", "甲一", "甲嘉"), supplement=(0, 0), scope="东厅"
        )
        self.assertFalse(result["accepted"])
        self.assertEqual(result["reason"], "supplement_required")


if __name__ == "__main__":
    unittest.main()
