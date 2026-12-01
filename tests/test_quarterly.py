"""Unit tests for the quarterly stable-marriage arbitration engine."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from quarterlib.engine import (  # noqa: E402
    HELD_NO_FEASIBLE,
    REJECTED_NOT_PERFECT,
    REJECTED_OBJECTIONS,
    SIGNED,
    SUSPENDED_EVIDENCE,
    Case,
    PrefDoc,
    arbitrate,
    enumerate_stable_matchings,
    find_objections,
    is_perfect_matching,
    resolve_effective_documents,
)
from quarterlib.season import SeasonRegistry, review_bundle  # noqa: E402

SEASON = "2026-Q4"
DEADLINE = "2026-11-30T17:00:00Z"


def make_doc(case_id, subject, kind, ranking, **kw):
    kw.setdefault("witnessed", True)
    kw.setdefault("signed", True)
    kw.setdefault("witnessed_at", "2026-11-28T10:00:00Z")
    return PrefDoc(
        doc_id=kw.pop("doc_id", f"{case_id}-{subject}-1"),
        season=kw.pop("season", SEASON), subject=subject, subject_kind=kind,
        ranking=tuple(ranking), deadline=DEADLINE, **kw)


def two_person_case(case_id="T1", x_pref=("乙", "甲")):
    case = Case(case_id=case_id, season=SEASON,
                owners=("甲", "乙"), seats=("X", "Y"), deadline=DEADLINE,
                proposed={"甲": "Y", "乙": "X"})
    case.docs = [
        make_doc(case_id, "甲", "owner", ("X", "Y")),
        make_doc(case_id, "乙", "owner", ("Y", "X")),
        make_doc(case_id, "X", "seat", x_pref),
        make_doc(case_id, "Y", "seat", ("甲", "乙")),
    ]
    return case


class EngineTests(unittest.TestCase):
    def test_perfect_matching_detection(self):
        case = two_person_case()
        self.assertTrue(is_perfect_matching({"甲": "Y", "乙": "X"}, case))
        self.assertFalse(is_perfect_matching({"甲": "Y"}, case))
        self.assertFalse(is_perfect_matching(
            {"甲": "Y", "乙": "Y"}, case))
        self.assertFalse(is_perfect_matching(None, case))

    def test_stable_two_person_signed(self):
        case = two_person_case()
        case.cabinet = {"X": ("乙",), "Y": ("甲", "乙")}
        report = arbitrate(case)
        self.assertEqual(report.status, SIGNED)
        self.assertEqual(report.objections, [])
        self.assertEqual(report.chosen, {"甲": "Y", "乙": "X"})
        self.assertEqual(report.lex_key, [1, 0])

    def test_mutual_objection_and_hold(self):
        # X actually prefers 甲 over 乙: proposal 甲→Y,乙→X is blocked by (甲,X).
        case = two_person_case(x_pref=("甲", "乙"))
        case.cabinet = {"X": ("乙",), "Y": ("甲", "乙")}
        report = arbitrate(case)
        self.assertEqual(len(report.objections), 1)
        obj = report.objections[0]
        self.assertEqual((obj.owner, obj.seat), ("甲", "X"))
        self.assertEqual(obj.owner_doc_id, "T1-甲-1")
        self.assertEqual(obj.seat_doc_id, "T1-X-1")
        # Unique stable matching pairs 甲 with X, which X cannot open for.
        self.assertEqual(report.stable_matchings, [{"甲": "X", "乙": "Y"}])
        self.assertEqual(report.status, HELD_NO_FEASIBLE)

    def test_cabinet_does_not_erase_objection_standing(self):
        # Even with an empty physical fit, objection enumeration on the
        # proposal still cites the sealed preferences.
        case = two_person_case(x_pref=("甲", "乙"))
        case.cabinet = {"X": ("乙",), "Y": ("乙",)}
        report = arbitrate(case)
        self.assertEqual(report.status, HELD_NO_FEASIBLE)
        self.assertEqual({(o.owner, o.seat) for o in report.objections},
                         {("甲", "X")})

    def test_rejected_sheet_but_alternative_signable(self):
        case = two_person_case(x_pref=("甲", "乙"))
        case.cabinet = {"X": ("甲", "乙"), "Y": ("甲", "乙")}
        report = arbitrate(case)
        self.assertEqual(report.status, REJECTED_OBJECTIONS)
        self.assertIsNone(report.chosen)

    def test_not_perfect_rejects_even_if_solution_space_exists(self):
        case = two_person_case()
        case.proposed = {"甲": "Y"}
        report = arbitrate(case)
        self.assertEqual(report.status, REJECTED_NOT_PERFECT)
        self.assertTrue(report.stable_matchings)

    def test_three_person_lexicographic_choice(self):
        owners = ("甲", "乙", "丙")
        case = Case(case_id="T3", season=SEASON, owners=owners,
                    seats=("X", "Y", "Z"), deadline=DEADLINE,
                    proposed={"甲": "Y", "乙": "X", "丙": "Z"})
        case.docs = [
            make_doc("T3", "甲", "owner", ("Y", "X", "Z")),
            make_doc("T3", "乙", "owner", ("X", "Y", "Z")),
            make_doc("T3", "丙", "owner", ("X", "Y", "Z")),
            make_doc("T3", "X", "seat", ("甲", "乙", "丙")),
            make_doc("T3", "Y", "seat", ("乙", "甲", "丙")),
            make_doc("T3", "Z", "seat", ("甲", "乙", "丙")),
        ]
        stable = enumerate_stable_matchings(
            case, resolve_effective_documents(case)[0])
        self.assertEqual(
            [s for _, s in stable],
            [{"甲": "X", "乙": "Y", "丙": "Z"},
             {"甲": "Y", "乙": "X", "丙": "Z"}],
        )
        case.cabinet = {"X": owners, "Y": owners, "Z": owners}
        report = arbitrate(case)
        self.assertEqual(report.status, SIGNED)
        self.assertEqual(report.chosen,
                         {"甲": "X", "乙": "Y", "丙": "Z"})
        self.assertEqual(report.lex_key, [0, 1, 2])

    def test_restriction_selects_second_stable_matching(self):
        owners = ("甲", "乙", "丙")
        case = Case(case_id="T4", season=SEASON, owners=owners,
                    seats=("X", "Y", "Z"), deadline=DEADLINE,
                    proposed={"甲": "Y", "乙": "X", "丙": "Z"},
                    cabinet={"X": ("乙", "丙"), "Y": owners, "Z": owners})
        case.docs = [
            make_doc("T4", "甲", "owner", ("Y", "X", "Z")),
            make_doc("T4", "乙", "owner", ("X", "Y", "Z")),
            make_doc("T4", "丙", "owner", ("X", "Y", "Z")),
            make_doc("T4", "X", "seat", ("甲", "乙", "丙")),
            make_doc("T4", "Y", "seat", ("乙", "甲", "丙")),
            make_doc("T4", "Z", "seat", ("甲", "乙", "丙")),
        ]
        report = arbitrate(case)
        self.assertEqual(report.status, SIGNED)
        self.assertEqual(report.chosen,
                         {"甲": "Y", "乙": "X", "丙": "Z"})


class EvidenceTests(unittest.TestCase):
    def test_ambiguous_twin_terminals_suspend(self):
        case = two_person_case()
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("Y", "X"), doc_id="T1-甲-2"))
        report = arbitrate(case)
        self.assertEqual(report.status, SUSPENDED_EVIDENCE)
        self.assertTrue(any("ambiguous-terminal" in d
                            for d in report.defects["甲"]))

    def test_explicit_supersession_resolves(self):
        case = two_person_case()
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("Y", "X"),
            doc_id="T1-甲-2", supersedes="T1-甲-1"))
        report = arbitrate(case)
        self.assertNotIn("甲", report.defects)
        self.assertEqual(report.effective_docs["甲"], "T1-甲-2")

    def test_one_replacement_may_close_both_ambiguous_branches(self):
        case = two_person_case()
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("Y", "X"), doc_id="T1-甲-b"))
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("X", "Y"),
            doc_id="T1-甲-c", supersedes="T1-甲-1"))
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("X", "Y"),
            doc_id="T1-甲-d", supersedes="T1-甲-b",
            supersedes_extra=("T1-甲-c",)))
        report = arbitrate(case)
        self.assertNotIn("甲", report.defects)
        self.assertEqual(report.effective_docs["甲"], "T1-甲-d")

    def test_invalid_replacement_cannot_supersede(self):
        case = two_person_case()
        # Late witness -> invalid, so the original remains the sole terminal.
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("Y", "X"),
            doc_id="T1-甲-2", supersedes="T1-甲-1",
            witnessed_at="2026-12-01T09:00:00Z"))
        report = arbitrate(case)
        self.assertEqual(report.status, SUSPENDED_EVIDENCE)
        self.assertTrue(any("witnessed-after-deadline" in d
                            for d in report.defects["甲"]))

    def test_unsigned_unwitnessed_and_incomplete_rankings(self):
        case = two_person_case()
        case.docs = [
            make_doc("T1", "甲", "owner", ("X",),
                     doc_id="T1-甲-bad", signed=False, witnessed=False),
            make_doc("T1", "乙", "owner", ("Y", "X")),
            make_doc("T1", "X", "seat", ("乙", "甲")),
            make_doc("T1", "Y", "seat", ("甲", "乙")),
        ]
        report = arbitrate(case)
        joined = " ".join(report.defects["甲"])
        self.assertIn("not-witnessed", joined)
        self.assertIn("not-signed", joined)
        self.assertIn("ranking-not-strict-complete", joined)

    def test_foreign_season_rejected(self):
        case = two_person_case()
        case.docs[0] = make_doc("T1", "甲", "owner", ("X", "Y"),
                                season="2026-Q3")
        report = arbitrate(case)
        self.assertEqual(report.status, SUSPENDED_EVIDENCE)
        self.assertTrue(any("foreign-season" in d
                            for d in report.defects["甲"]))

    def test_dangling_and_cross_subject_supersession(self):
        case = two_person_case()
        case.docs.append(make_doc(
            "T1", "甲", "owner", ("Y", "X"),
            doc_id="T1-甲-x", supersedes="T1-X-1"))
        report = arbitrate(case)
        self.assertTrue(any("cross-subject-supersession" in d
                            for d in report.defects["甲"]))


class RegistryTests(unittest.TestCase):
    def test_roundtrip_and_stranger_review(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            registry = SeasonRegistry(Path(tmp) / "registry")
            case = two_person_case("R1")
            case.cabinet = {"X": ("乙",), "Y": ("甲", "乙")}
            registry.open_case(case)
            entry = registry.add_restriction_sheet(
                "R1", "2026-12-01", case.cabinet)
            self.assertEqual(entry["report"]["status"], SIGNED)

            bundle = registry.export_bundle(
                "R1", Path(tmp) / "bundle")
            external = review_bundle(bundle)
            self.assertEqual(external.status, SIGNED)
            self.assertEqual(external.chosen,
                             {"甲": "Y", "乙": "X"})

    def test_plates_reclaimed_then_exchanged(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            registry = SeasonRegistry(Path(tmp) / "registry")
            owners = ("甲", "乙", "丙")
            case = Case(case_id="R2", season=SEASON, owners=owners,
                        seats=("X", "Y", "Z"), deadline=DEADLINE,
                        proposed={"甲": "Y", "乙": "X", "丙": "Z"},
                        cabinet={s: owners for s in ("X", "Y", "Z")})
            registry.open_case(case)
            for d in [
                make_doc("R2", "甲", "owner", ("Y", "X", "Z")),
                make_doc("R2", "乙", "owner", ("X", "Y", "Z")),
                make_doc("R2", "丙", "owner", ("X", "Y", "Z")),
                make_doc("R2", "X", "seat", ("甲", "乙", "丙")),
                make_doc("R2", "Y", "seat", ("乙", "甲", "丙")),
                make_doc("R2", "Z", "seat", ("甲", "乙", "丙")),
            ]:
                registry.seal_doc("R2", d)
            registry.add_restriction_sheet(
                "R2", "d1", {s: owners for s in ("X", "Y", "Z")})
            held_before = [p for p in case.plates.values()
                           if p.status == "held"]
            self.assertEqual(len(held_before), 3)

            registry.add_restriction_sheet(
                "R2", "d2",
                {"X": ("乙", "丙"), "Y": owners, "Z": owners})
            self.assertTrue(all(p.status == "reclaimed"
                                for p in held_before))
            bing = next(p for p in case.plates.values()
                        if p.owner == "丙" and p.status == "held")
            new_plate = registry.exchange("R2", bing.plate_id, "Z", "d3")
            self.assertEqual(new_plate.exchange_of, bing.plate_id)
            self.assertEqual(case.plates[bing.plate_id].status, "exchanged")

            trace = registry.trace("R2")
            self.assertEqual(len(trace["restriction_sheets"]), 2)

    def test_held_case_never_issues_plates(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            registry = SeasonRegistry(Path(tmp) / "registry")
            case = two_person_case("R3")
            case.cabinet = {"X": ("乙",), "Y": ("乙",)}
            registry.open_case(case)
            registry.add_restriction_sheet("R3", "d1", case.cabinet)
            self.assertEqual(case.plates, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
