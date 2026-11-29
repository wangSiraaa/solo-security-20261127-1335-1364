"""Badge acceptance narrative: registration, hall sales, rotation.

Run: python -m subtitle_studio badge-selftest
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

from .badge import (
    ACTIVE,
    SUPPLEMENTS,
    BadgeRegistry,
    FontBadgeRegistrar,
    GateService,
    MachineConfig,
    Shift,
    ShiftRoster,
    VenueAuthority,
    build_contract,
    sample_base,
)
from .rotation import (
    CROSS_HALL_UNIQUE,
    FIXED,
    PER_HALL_REUSE,
    TOURING,
    Obligation,
    StationIssuer,
    SupplementAllocator,
    plan_rotation,
)
from .studio import FontStudio

PACKAGE_DIR = Path(__file__).resolve().parent.parent / "packages"


def _step(checks: list[dict[str, Any]], name: str, detail: dict[str, Any]) -> None:
    checks.append({"step": name, "ok": True, **detail})


def _unit_package(name: str) -> dict[str, Any]:
    """Return a fresh package dict so acceptors can mutate primitives in-place."""

    return json.loads((PACKAGE_DIR / f"{name}.json").read_text(encoding="utf-8"))


_UNIT_TEXT = {"unit_jia": "甲嘉", "unit_yi": "甲乙", "unit_bing": "甲丙", "unit_ghost": "甲幻"}


def _app(name: str, unit: str, holder: str, text: str | None = None, views: Any = None) -> dict[str, Any]:
    return {
        "application_id": f"app-{name}-{holder}",
        "unit": unit,
        "holder": holder,
        "package": _unit_package(name),
        "text": text or _UNIT_TEXT[name],
        "size": {"font_size": 5, "line_width": 16},
        "views": views,
    }


def _face_from_result(result: dict[str, Any]) -> list[list[int]]:
    return result["face_matrix"]


def _strip(full: list[list[int]], columns: tuple[int, ...]) -> list[list[int]]:
    return [[int(row[c]) for c in columns] for row in full]


def _base_of(registry: BadgeRegistry, registration_id: str) -> Any:
    """Return the stored venue_machine base strip (tuple-of-tuples form)."""

    return registry.get(registration_id).view_bases["venue_machine"]


def _reach(registry: BadgeRegistry, registration_id: str, stations: list[str]) -> list[str]:
    rec = registry.get(registration_id)
    return [s for s in stations if rec.visible_at(s) and rec.status == ACTIVE]


def run_badge_acceptance(verbose: bool = True) -> dict[str, Any]:
    checks: list[dict[str, Any]] = []
    say = (lambda m: print(m)) if verbose else (lambda m: None)

    with tempfile.TemporaryDirectory(prefix="badge-acceptance-") as tmp:
        studio = FontStudio(store_dir=tmp)

        # ================================================================
        # PART 1. Single-unit registration + a real gate pass (full hall).
        # ================================================================
        hall = build_contract("full_hall", views=["old_machine", "venue_machine"])
        registry = BadgeRegistry(hall)
        registrar = FontBadgeRegistrar(studio, registry)

        jia_app = _app("unit_jia", "甲单位", "甲一")
        jia_reg = registrar.submit(jia_app)
        assert jia_reg["accepted"], jia_reg
        assert jia_reg["unique_in_requested_views"]
        jia_id = jia_reg["record"]["registration_id"]
        assert jia_reg["font"]["actual_glyphs"][0]["outcome"] == "committed"
        _step(
            checks,
            "accepted_jia_face_from_actual_readback",
            {"registration_id": jia_id, "view_uniqueness": jia_reg["view_uniqueness"]},
        )
        say(f"[ok] registered 甲 badge {jia_id} from actual grid")

        authority = VenueAuthority()
        authority.authorize("甲一", "一号馆")
        shifts = ShiftRoster()
        shifts.add(Shift("shift-jia-1", holder="甲一", venue="一号馆"))
        gate = GateService(
            registry,
            authority,
            MachineConfig(venue="一号馆", view="venue_machine", contract_kind="full_hall"),
            shifts,
        )
        jia_face = _face_from_result(jia_reg)
        pass_result = gate.verify(jia_face, shift_id="shift-jia-1")
        assert pass_result["decision"] == "accept", pass_result
        assert pass_result["holder"] == "甲一"
        _step(
            checks,
            "unconflicted_jia_passes_ordinary_station",
            {"venue": pass_result["venue"], "holder": pass_result["holder"]},
        )
        say("[ok] 甲 passes a normal station")

        # ================================================================
        # PART 2. Full-hall sale: register 乙, same four columns, must defer.
        # ================================================================
        yi_app = _app("unit_yi", "乙单位", "乙一")
        yi_result = registrar.submit(yi_app)
        assert not yi_result["accepted"], yi_result
        assert yi_result["reason"] == "ambiguous_in_view", yi_result
        assert yi_result["blocking_view"] in {"old_machine", "venue_machine"}
        _step(
            checks,
            "full_hall_rejects_yi_four_column_collision",
            {"reason": yi_result["reason"], "blocking_view": yi_result["blocking_view"]},
        )
        say("[ok] full-hall sale keeps old 甲 and defers 乙 (four columns collide)")

        old_pass = GateService(
            registry,
            authority,
            MachineConfig(venue="一号馆", view="old_machine", contract_kind="full_hall"),
        ).verify(jia_face)
        assert old_pass["decision"] == "accept", old_pass
        _step(checks, "old_machine_still_accepts_jia", {"holder": old_pass["holder"]})

        # ================================================================
        # PART 3. Branch sale: new machine gives both units distinct badges.
        # ================================================================
        branch = build_contract("branch", views=["venue_machine"])
        branch_registry = BadgeRegistry(branch)
        branch_registrar = FontBadgeRegistrar(studio, branch_registry)

        b_jia = branch_registrar.submit(jia_app, supplement=SUPPLEMENTS["S-A"], scope="东厅")
        b_yi = branch_registrar.submit(yi_app, supplement=SUPPLEMENTS["S-B"], scope="东厅")
        assert b_jia["accepted"] and b_yi["accepted"], (b_jia, b_yi)
        assert b_jia["record"]["supplement"] != b_yi["record"]["supplement"]
        assert (
            b_jia["record"]["view_bases"]["venue_machine"]
            == b_yi["record"]["view_bases"]["venue_machine"]
        )
        _step(
            checks,
            "branch_issues_distinguishable_jia_and_yi",
            {
                "jia": b_jia["record"]["registration_id"],
                "yi": b_yi["record"]["registration_id"],
                "base_identical": True,
            },
        )
        say("[ok] branch sale issues distinguishable 甲/乙 via venue supplements")

        branch_authority = VenueAuthority()
        branch_authority.authorize("甲一", "东厅")
        branch_authority.authorize("乙一", "东厅")
        east_gate = GateService(
            branch_registry,
            branch_authority,
            MachineConfig(venue="东厅", view="venue_machine", contract_kind="branch"),
        )
        jia_branch_pass = east_gate.verify(_face_from_result(b_jia))
        yi_branch_pass = east_gate.verify(_face_from_result(b_yi))
        assert jia_branch_pass["decision"] == "accept", jia_branch_pass
        assert yi_branch_pass["decision"] == "accept", yi_branch_pass
        assert jia_branch_pass["unit"] == "甲单位" and yi_branch_pass["unit"] == "乙单位"
        _step(
            checks,
            "branch_gate_distinguishes_units_by_supplement_pixels",
            {"jia_unit": jia_branch_pass["unit"], "yi_unit": yi_branch_pass["unit"]},
        )
        say("[ok] branch gate tells 甲 and 乙 apart by actual supplement pixels")

        try:
            GateService(
                branch_registry,
                branch_authority,
                MachineConfig(venue="东厅", view="old_machine", contract_kind="branch"),
            ).verify(_face_from_result(b_jia))
            raised = False
        except Exception:
            raised = True
        assert raised
        _step(checks, "old_machine_does_not_cash_branch_badges", {"raised": True})
        say("[ok] old machine does not cash branch badges")

        # ================================================================
        # PART 4. Primitive-name independence: different names, same strip.
        # ================================================================
        ghost_app = _app("unit_ghost", "幻名单位", "幻一")
        ghost_result = registrar.submit(ghost_app)
        assert not ghost_result["accepted"], ghost_result
        assert ghost_result["reason"] == "ambiguous_in_view"
        assert ghost_result["candidate"]["unit"] == "幻名单位"
        _step(
            checks,
            "primitive_name_ignored_actual_strip_collides",
            {"reason": ghost_result["reason"], "blocking_view": ghost_result["blocking_view"]},
        )
        say("[ok] differently named primitive still collides by actual strip")

        ghost_branch = branch_registrar.submit(
            ghost_app, supplement=SUPPLEMENTS["S-A"], scope="东厅"
        )
        assert not ghost_branch["accepted"], ghost_branch
        assert ghost_branch["reason"] == "ambiguous_in_view"
        _step(
            checks,
            "branch_same_base_same_supplement_still_collides",
            {"reason": ghost_branch["reason"]},
        )
        say("[ok] same base + same supplement is refused even under a new name")

        # ================================================================
        # PART 5. Revoke only 甲's watch authorization; record stays, gate refuses.
        # ================================================================
        restored_authority = VenueAuthority()
        restored_authority.authorize("甲一", "一号馆")
        restored_shifts = ShiftRoster()
        restored_shifts.add(Shift("shift-jia-1", holder="甲一", venue="一号馆"))
        restored_gate = GateService(
            registry,
            restored_authority,
            MachineConfig(venue="一号馆", view="venue_machine", contract_kind="full_hall"),
            restored_shifts,
        )
        still_ok = restored_gate.verify(jia_face, shift_id="shift-jia-1")
        assert still_ok["decision"] == "accept", still_ok

        restored_authority.revoke("甲一", "一号馆")
        refused = restored_gate.verify(jia_face, shift_id="shift-jia-1")
        assert refused["decision"] == "refuse", refused
        assert refused["reason"] == "not_authorized_at_venue", refused
        assert registry.get(jia_id).status == ACTIVE
        _step(
            checks,
            "revoke_watch_keeps_registration_but_gate_refuses",
            {"reason": refused["reason"], "record_status": registry.get(jia_id).status},
        )
        say("[ok] revoking watch authorization refuses the gate while keeping the record")

        # ================================================================
        # PART 6. Rotation: 甲 fixed at east, 乙 fixed at west, 丙 touring E->W.
        # ================================================================
        cross = _world(studio, CROSS_HALL_UNIQUE)
        c = cross["result"]
        assert set(c["east"]["issued"]) == {"obl-jia", "obl-bing"}, c["east"]
        assert set(c["west"]["issued"]) == {"obl-yi"}, c["west"]
        # The touring reservation avoids the destination's fixed-post code.
        assert c["reserved"]["obl-bing"] not in c["west_fixed_preview"], c
        assert c["reserved"]["obl-bing"] == "S-B"
        _step(
            checks,
            "cross_hall_unique_lands_fixed_and_touring",
            {
                "east_issued": sorted(c["east"]["issued"]),
                "west_issued": sorted(c["west"]["issued"]),
                "reserved": c["reserved"],
                "west_fixed": c["west_fixed_preview"],
            },
        )
        say("[ok] cross_hall_unique lands both fixed posts and reserves the touring code")

        touring = cross["issuers"]["east"].issued["obl-bing"]
        assert "西厅" in cross["registry"].get(touring.registration_id).shared_to
        west_original = cross["gates"]["west"].verify(touring.matrix, presenter="丙一")
        assert west_original["decision"] == "accept", west_original
        assert west_original["unit"] == "丙单位"
        _step(
            checks,
            "touring_original_badge_transfers_hall",
            {"at": "西厅", "holder": west_original["holder"], "unit": west_original["unit"]},
        )
        say("[ok] touring badge's original transfers to the other hall (CROSS_HALL_UNIQUE)")

        # ================================================================
        # PART 7. per_hall_reuse: both halls reuse codes, but no transfer.
        # ================================================================
        reuse = _world(studio, PER_HALL_REUSE)
        r = reuse["result"]
        assert set(r["east"]["issued"]) == {"obl-jia", "obl-bing"}, r["east"]
        assert set(r["west"]["issued"]) == {"obl-yi"}, r["west"]
        east_codes = set(r["east"]["used_codes"])
        west_codes = set(r["west"]["used_codes"])
        assert east_codes & west_codes, (east_codes, west_codes)
        re_touring = reuse["issuers"]["east"].issued["obl-bing"]
        assert "西厅" not in reuse["registry"].get(re_touring.registration_id).shared_to
        not_cashed = reuse["gates"]["west"].verify(re_touring.matrix, presenter="丙一")
        assert not_cashed["decision"] == "refuse", not_cashed
        assert not_cashed["reason"] == "unknown_badge_or_out_of_scope", not_cashed
        _step(
            checks,
            "per_hall_reuse_spends_shared_codes_but_blocks_transfer",
            {
                "east_codes": sorted(east_codes),
                "west_codes": sorted(west_codes),
                "west_verdict": not_cashed["reason"],
            },
        )
        say("[ok] per_hall_reuse reuses codes per hall but the touring badge cannot transfer")

        # ================================================================
        # PART 7b. A hall with more signed obligations than supplements: the
        # overflowing touring order must leave a followable stop reason.
        # ================================================================
        shortage = _shortage_world(studio)
        issued = shortage["issuer"].issued
        deferred = shortage["issuer"].deferred
        assert set(issued) == {"obl-a-fixed", "obl-b-fixed"}, issued
        assert "obl-c-touring" in deferred, deferred
        stop = deferred["obl-c-touring"]
        assert stop["reason"] == "supplement_exhausted"
        assert stop["followup"] == "obl-c-touring"
        assert stop["reference"].startswith("station:")
        _step(
            checks,
            "shortage_keeps_fixed_and_leaves_followup_for_touring",
            {"issued": sorted(issued), "deferred": sorted(deferred), "reference": stop["reference"]},
        )
        say("[ok] shortage keeps fixed posts and leaves a followable stop reason for touring")

        # ================================================================
        # PART 8. 丙 changes hall: not recovered vs recovered.
        # ================================================================
        rot_registry = cross["registry"]
        bing_badge = cross["issuers"]["east"].issued["obl-bing"]

        # (a) Old badge NOT recovered: it is still ACTIVE and recognized at its
        # origin as 丙 — never silently re-registered as another unit.
        not_rec = rot_registry.lookup(
            "venue_machine",
            _base_of(rot_registry, bing_badge.registration_id),
            contract_kind="branch",
            supplement=bing_badge.supplement,
            station="东厅",
        )
        assert any(x.registration_id == bing_badge.registration_id for x in not_rec)
        assert not_rec[0].status == ACTIVE
        assert not_rec[0].unit == "丙单位"
        east_bing_pass = cross["gates"]["east"].verify(bing_badge.matrix, presenter="丙一")
        assert east_bing_pass["decision"] == "accept" and east_bing_pass["unit"] == "丙单位"

        # A re-registration at the origin with the same supplement is refused
        # while the old badge is live (it would be ambiguous, not "another unit").
        live_dup = cross["registrar"].submit(
            _app("unit_bing", "丙单位", "丙一"),
            supplement=SUPPLEMENTS["S-B"],
            scope="东厅",
        )
        assert not live_dup["accepted"], live_dup
        assert live_dup["reason"] == "ambiguous_in_view", live_dup
        _step(
            checks,
            "not_recovered_old_badge_recognised_as_bing_not_another_unit",
            {"status": ACTIVE, "live_dup": live_dup["reason"]},
        )
        say("[ok] not-recovered: old 丙 still recognised as 丙; live duplicate is refused")

        # Without the readable supplement the gate cannot place the face, so it
        # is never mistaken for a co-resident unit (乙 at west).
        stripped = [row[:4] + [0, 0] + row[6:] for row in bing_badge.matrix]
        no_supp = cross["gates"]["west"].verify(stripped, presenter="丙一")
        assert no_supp["decision"] == "refuse", no_supp
        assert no_supp["reason"] == "unknown_badge_or_out_of_scope", no_supp
        _step(
            checks,
            "unreadable_supplement_never_mistaken_for_other_unit",
            {"reason": no_supp["reason"]},
        )
        say("[ok] a face without a readable supplement is refused, not matched to 乙")

        # (b) Old badge recovered with station confirmation, then reissued west.
        recovered = rot_registry.return_badge(
            bing_badge.registration_id, confirmation="station_confirmed_return"
        )
        assert recovered["status"] == "returned"
        after_return = cross["gates"]["west"].verify(bing_badge.matrix, presenter="丙一")
        assert after_return["decision"] == "refuse", after_return
        assert after_return["reason"] == "badge_not_active", after_return
        _step(
            checks,
            "recovered_badge_refused_as_not_active_not_another_unit",
            {"reason": after_return["reason"], "statuses": after_return.get("statuses")},
        )
        say("[ok] recovered badge is refused as not active, not confused with another unit")

        reissue = cross["registrar"].submit(
            _app("unit_bing", "丙单位", "丙一"),
            supplement=SUPPLEMENTS["S-B"],
            scope="西厅",
        )
        assert reissue["accepted"], reissue
        west_new = cross["gates"]["west"].verify(_face_from_result(reissue), presenter="丙一")
        assert west_new["decision"] == "accept", west_new
        assert west_new["unit"] == "丙单位"
        _step(
            checks,
            "reissued_bing_at_west_after_recovery",
            {"registration_id": reissue["record"]["registration_id"], "at": "西厅"},
        )
        say("[ok] 丙's post reissued at west after station-confirmed recovery")

        # ================================================================
        # PART 9. Other two badges: where they can cash.
        # ================================================================
        jia_id_rot = cross["issuers"]["east"].issued["obl-jia"].registration_id
        yi_id_rot = cross["issuers"]["west"].issued["obl-yi"].registration_id
        jia_reach = _reach(rot_registry, jia_id_rot, ["东厅", "西厅"])
        yi_reach = _reach(rot_registry, yi_id_rot, ["东厅", "西厅"])
        assert jia_reach == ["东厅"], jia_reach
        assert yi_reach == ["西厅"], yi_reach
        _step(
            checks,
            "other_badges_reach_bounded_by_scope_and_sharing",
            {"fixed_jia": jia_reach, "fixed_yi": yi_reach, "touring_shared": True},
        )
        say(f"[ok] reach: fixed 甲={jia_reach}, fixed 乙={yi_reach}")

        # ================================================================
        # PART 10. Acceptor mutates a primitive, registers a new unit, real face.
        # ================================================================
        custom = _unit_package("unit_jia")
        # Paint a cell that is empty in the original shared family mark, inside
        # the sampled base columns, so the *actual* four-column strip changes.
        custom["primitives"]["jia_family"].append({"op": "square", "x": 0, "y": 1})
        custom_app = {
            "application_id": "app-custom",
            "unit": "验收单位",
            "holder": "验收员",
            "package": custom,
            "text": "甲嘉",
            "size": {"font_size": 5, "line_width": 16},
            "views": ["old_machine", "venue_machine"],
        }
        custom_registry = BadgeRegistry(
            build_contract("full_hall", views=["old_machine", "venue_machine"])
        )
        custom_registrar = FontBadgeRegistrar(studio, custom_registry)
        custom_result = custom_registrar.submit(custom_app)
        assert custom_result["accepted"], custom_result
        altered = _strip(custom_result["record"]["full_face"], (0, 1, 2, 3))
        original = _strip(jia_reg["record"]["full_face"], (0, 1, 2, 3))
        assert altered != original
        custom_auth = VenueAuthority()
        custom_auth.authorize("验收员", "一号馆")
        custom_shifts = ShiftRoster()
        custom_shifts.add(Shift("s-custom", holder="验收员", venue="一号馆"))
        custom_gate = GateService(
            custom_registry,
            custom_auth,
            MachineConfig(venue="一号馆", view="venue_machine", contract_kind="full_hall"),
            custom_shifts,
        )
        custom_pass = custom_gate.verify(_face_from_result(custom_result), shift_id="s-custom")
        assert custom_pass["decision"] == "accept", custom_pass
        _step(
            checks,
            "acceptor_mutates_primitive_registers_and_verifies",
            {"holder": custom_pass["holder"], "unit": custom_pass["unit"]},
        )
        say("[ok] acceptor-mutated primitive issues and verifies a new unit")

    return {"ok": True, "checks": checks}


# ---------------------------------------------------------------------------
# world builders
# ---------------------------------------------------------------------------


def _obl(obligation_id: str, name: str, unit: str, holder: str, venue: str, post_type: str) -> Obligation:
    return Obligation(
        obligation_id=obligation_id,
        unit=unit,
        holder=holder,
        venue=venue,
        post_type=post_type,
        face=_app(name, unit, holder),
    )


def _world(studio: FontStudio, mode: str) -> dict[str, Any]:
    contract = build_contract("branch", views=["venue_machine"])
    registry = BadgeRegistry(contract)
    registrar = FontBadgeRegistrar(studio, registry)
    allocator = SupplementAllocator(mode)
    east = StationIssuer(registrar, registry, "东厅", allocator)
    west = StationIssuer(registrar, registry, "西厅", allocator)

    east_obligations = [
        _obl("obl-jia", "unit_jia", "甲单位", "甲一", "东厅", FIXED),
        _obl("obl-bing", "unit_bing", "丙单位", "丙一", "东厅", TOURING),
    ]
    west_obligations = [_obl("obl-yi", "unit_yi", "乙单位", "乙一", "西厅", FIXED)]

    result = plan_rotation(
        east=east,
        west=west,
        east_obligations=east_obligations,
        west_obligations=west_obligations,
        mode=mode,
    )

    authority = VenueAuthority()
    authority.authorize("甲一", "东厅")
    authority.authorize("乙一", "西厅")
    authority.authorize("丙一", "东厅")
    authority.authorize("丙一", "西厅")

    east_gate = GateService(
        registry, authority,
        MachineConfig(venue="东厅", view="venue_machine", contract_kind="branch"),
    )
    west_gate = GateService(
        registry, authority,
        MachineConfig(venue="西厅", view="venue_machine", contract_kind="branch"),
    )
    return {
        "mode": mode,
        "registry": registry,
        "registrar": registrar,
        "issuers": {"east": east, "west": west},
        "gates": {"east": east_gate, "west": west_gate},
        "authority": authority,
        "result": result,
    }


def _shortage_world(studio: FontStudio) -> dict[str, Any]:
    contract = build_contract("branch", views=["venue_machine"])
    registry = BadgeRegistry(contract)
    registrar = FontBadgeRegistrar(studio, registry)
    issuer = StationIssuer(registrar, registry, "东厅", SupplementAllocator(PER_HALL_REUSE))
    obligations = [
        _obl("obl-a-fixed", "unit_jia", "甲单位", "甲一", "东厅", FIXED),
        _obl("obl-b-fixed", "unit_yi", "乙单位", "乙一", "东厅", FIXED),
        _obl("obl-c-touring", "unit_bing", "丙单位", "丙一", "东厅", TOURING),
    ]
    issuer.issue_all(obligations)
    return {"issuer": issuer}


if __name__ == "__main__":
    result = run_badge_acceptance()
    print(f"PASS: {len(result['checks'])} badge acceptance checks")
