from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from collab_editor.broadcast import build_run
from collab_editor.clearance import (
    make_approval,
    make_assurance,
    rebind_approval,
    recheck_approval,
    recheck_assurance,
    recheck_clearance,
    shared_conditions,
    to_clearance_set,
)
from collab_editor.privacy import scan_for_leaks
from collab_editor.workspace import Workspace


def doc_from(**anchors: str) -> dict:
    return {"anchors": [{"id": k, "text": v} for k, v in anchors.items()]}


class ClearanceTests(unittest.TestCase):
    def test_condition_deletion_invalidates_despite_identical_syllables(self) -> None:
        doc = doc_from(G1="见到绿灯时请走右门。")
        approval = make_approval(
            "APR", anchor="G1", doc=doc, conditions=[{"anchor": "G1", "token": "见到绿灯时"}],
            audience="家庭",
        )
        # Same syllables minus the condition word 时.
        self.assertEqual(recheck_approval(approval, doc_from(G1="见到绿灯请走右门。"))["result"],
                         "invalidated")
        # Restoring the word survives.
        self.assertEqual(recheck_approval(approval, doc)["result"], "survives")

    def test_unrelated_added_paragraph_keeps_approval(self) -> None:
        doc = doc_from(G1="见到绿灯时请走右门。", N1="今日天气晴。")
        approval = make_approval(
            "APR", anchor="G1", doc=doc, conditions=[{"anchor": "G1", "token": "见到绿灯时"}],
            audience="家庭",
        )
        changed = doc_from(G1="见到绿灯时请走右门。", N1="今日天气晴。\n新增无关段落。")
        self.assertEqual(recheck_approval(approval, changed)["result"], "survives")

    def test_unconditioned_segment_is_strict(self) -> None:
        doc = doc_from(D1="重复的提示句。", D2="重复的提示句。")
        approval = make_approval("APR", anchor="D1", doc=doc, audience="家庭")
        # Editing the twin D2 must not disturb D1's approval.
        self.assertEqual(
            recheck_approval(approval, doc_from(D1="重复的提示句。", D2="已改。"))["result"],
            "survives",
        )
        # Editing D1 itself invalidates the unconditioned segment.
        self.assertEqual(
            recheck_approval(approval, doc_from(D1="已改。", D2="重复的提示句。"))["result"],
            "invalidated",
        )

    def test_bracketed_note_outside_condition_is_copy_edit(self) -> None:
        doc = doc_from(P1="见到绿灯时（请留意脚下）请走右门。")
        loose = make_approval(
            "APR-L", anchor="P1", doc=doc,
            conditions=[{"anchor": "P1", "token": "见到绿灯时"}], audience="家庭",
        )
        pinned = make_approval(
            "APR-P", anchor="P1", doc=doc,
            conditions=[{"anchor": "P1", "token": "请留意脚下"}], audience="家庭",
        )
        after = doc_from(P1="见到绿灯时请走右门。")
        self.assertEqual(recheck_approval(loose, after)["result"], "survives")
        self.assertEqual(recheck_approval(pinned, after)["result"], "invalidated")

    def test_shared_premise_reopens_both_dependents(self) -> None:
        doc = doc_from(G1="见到绿灯时请走右门。", G2="右门只在本场次开放。",
                       K1="这是本场次的安全解释。")
        a1 = make_approval("APR-1", anchor="G1", doc=doc, group=["G1", "G2", "K1"],
                           conditions=[{"anchor": "G1", "token": "见到绿灯时"},
                                       {"anchor": "G2", "token": "本场次"}], audience="家庭")
        a2 = make_approval("APR-2", anchor="K1", doc=doc, group=["K1", "G2"],
                           conditions=[{"anchor": "G2", "token": "本场次"}], audience="家庭")
        shared = shared_conditions([a1, a2])
        self.assertEqual(shared[("G2", "本场次")], ["APR-1", "APR-2"])

        after = doc_from(G1="见到绿灯时请走右门。", G2="右门只在下一场次开放。",
                         K1="这是本场次的安全解释。")
        report = recheck_clearance([a1, a2], after)
        self.assertEqual(sorted(r["approval_id"] for r in report["invalidated"]),
                         ["APR-1", "APR-2"])
        self.assertEqual(report["rereview_count"], 2)

    def test_rebind_measures_from_accepted_copy(self) -> None:
        doc = doc_from(G1="见到绿灯时请走右门。")
        approval = make_approval(
            "APR", anchor="G1", doc=doc, conditions=[{"anchor": "G1", "token": "见到绿灯时"}],
            audience="家庭",
        )
        copy_edit = doc_from(G1="见到绿灯时请走右门！")
        self.assertEqual(recheck_approval(approval, copy_edit)["result"], "survives")
        rebound = rebind_approval(approval, copy_edit)
        self.assertEqual(rebound["reviewed"]["G1"], "见到绿灯时请走右门！")
        self.assertEqual(recheck_approval(rebound, copy_edit)["result"], "survives")

    def test_clearance_set_is_public_only(self) -> None:
        doc = doc_from(G1="见到绿灯时请走右门。")
        approval = make_approval(
            "APR", anchor="G1", doc=doc, conditions=[{"anchor": "G1", "token": "见到绿灯时"}],
            audience="家庭", reviewers={"lead_in": "主持甲"},
        )
        clearance = to_clearance_set([approval], clearance_id="CL-1")
        blob = json.dumps(clearance, ensure_ascii=False)
        self.assertIn("见到绿灯时", blob)
        self.assertNotIn("full_text", blob)
        self.assertNotIn("mixed", blob)


class BroadcastTests(unittest.TestCase):
    def _doc(self):
        return doc_from(G1="见到绿灯时请走右门。", G2="右门只在本场次开放。",
                        K1="这是本场次的安全解释。", X1="未核准段落。")

    def _approval(self):
        return make_approval(
            "APR", anchor="G1", doc=self._doc(), group=["G1", "G2", "K1"],
            conditions=[{"anchor": "G1", "token": "见到绿灯时"}], audience="家庭",
        )

    def test_approved_group_airs(self) -> None:
        day = {"audience": "家庭", "programs": [{"id": "P-1", "segments": ["G1", "G2", "K1"]}]}
        run = build_run(day=day, air_order=["G1", "G2", "K1"], doc=self._doc(),
                        approvals=[self._approval()])
        self.assertTrue(all(s["action"] == "air" for s in run["slots"]))
        self.assertEqual(run["lookup"]["G1"]["program"], "P-1")

    def test_wrong_audience_cannot_air(self) -> None:
        day = {"audience": "成人", "programs": [{"id": "P-1", "segments": ["G1", "G2", "K1"]}]}
        run = build_run(day=day, air_order=["G1", "G2", "K1"], doc=self._doc(),
                        approvals=[self._approval()])
        self.assertTrue(all(s["action"] == "blank" for s in run["slots"]))

    def test_segment_not_in_program_is_blank(self) -> None:
        day = {"audience": "家庭", "programs": [{"id": "P-1", "segments": ["G1"]}]}
        run = build_run(day=day, air_order=["X1"], doc=self._doc(),
                        approvals=[self._approval()])
        self.assertEqual(run["slots"][0]["action"], "blank")
        self.assertEqual(run["slots"][0]["reason"], "segment not in today's programs")

    def test_substitute_used_when_not_approved(self) -> None:
        day = {"audience": "成人", "programs": [{"id": "P-1", "segments": ["G1", "G2"]}]}
        subs = {"G2": {"audiences": ["成人"], "text": "备用稿。", "approval_id": "APR-B"}}
        run = build_run(day=day, air_order=["G1", "G2"], doc=self._doc(),
                        approvals=[self._approval()], substitutions=subs)
        self.assertEqual(run["slots"][0]["action"], "blank")
        self.assertEqual(run["slots"][1]["action"], "substitute")
        self.assertEqual(run["slots"][1]["text"], "备用稿。")


class WorkflowIntegrationTests(unittest.TestCase):
    def test_secret_pushes_clearance_but_not_motive(self) -> None:
        root = Path(tempfile.mkdtemp(prefix="collab-clear-"))
        museum = Workspace.init(root / "museum", role="museum", author="museum",
                                anchors=[("G1", "见到绿灯时请走右门。")])
        museum.deliver_to(root / "coop")
        canary = "CANARY-MOTIVE-请在七日内核验。"
        museum.add_private_note("G1", canary)
        museum.push(root / "exchange" / "packet.json", peer="coop")
        approval = make_approval(
            "APR", anchor="G1", doc=museum.doc,
            conditions=[{"anchor": "G1", "token": "见到绿灯时"}], audience="家庭",
        )
        (root / "exchange" / "clearance.json").write_text(
            json.dumps(to_clearance_set([approval]), ensure_ascii=False), encoding="utf-8"
        )
        findings = scan_for_leaks(
            [root / "coop", root / "exchange", root / "museum" / "outbox"], [canary]
        )
        self.assertEqual(findings, [])


if __name__ == "__main__":
    unittest.main()
