from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import continuation, controller
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"


class ContinuationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    def issue_trial(self, order_id):
        continuation.issue_artifact(self.store, self.state, order_id)
        continuation.duty_trial_boot(self.store, self.state, order_id)
        return self.reload()["continued_use"]["orders"][order_id]

    # -- C: paired, both evidence sources, local qualification ---------------
    def test_regular_terminal_C_runs(self):
        order = self.issue_trial("CU-C")
        self.assertEqual(order["actual_status"], "running")
        machine = self.reload()["continued_use"]["machines"]["C"]
        self.assertIsNotNone(continuation._joint_inventory(machine))
        self.assertTrue(any(e["type"] == "credential" for e in machine["evidence"]))
        self.assertTrue(machine["local_qualification"]["night_ops"])

    # -- A: in-place confirmed combination, cannot uninstall, still runs ------
    def test_terminal_A_continues_in_place(self):
        order = self.issue_trial("CU-A")
        self.assertEqual(order["actual_status"], "running")
        artifact = order["artifact"]
        self.assertTrue(artifact["confirmed_in_place"])
        reader = next(i for i in artifact["items"] if i["path"] == "components/reader.pack")
        self.assertEqual(reader["status"], "continue")
        self.assertFalse(artifact["old_supplier_approval_sufficient"])
        machine = self.reload()["continued_use"]["machines"]["A"]
        self.assertTrue(machine["cannot_uninstall"])
        self.assertTrue(machine["continuous_service_commitment"])

    # -- B: replaced part, new combination without joint record -> suspend ----
    def test_terminal_B_suspends_with_targeted_withdrawal(self):
        order = self.issue_trial("CU-B")
        self.assertEqual(order["actual_status"], "suspend")
        items = {i["path"]: i for i in order["artifact"]["items"]}
        self.assertEqual(items["components/reader.pack"]["status"], "withdraw")
        # targeted: the still-approved companions are not withdrawn
        self.assertEqual(items["components/fonts.pack"]["status"], "continue")
        self.assertEqual(items["system/core.bin"]["status"], "continue")

    # -- D: two individually certified parts, mis-paired -> quarantine --------
    def test_terminal_D_quarantine(self):
        order = self.issue_trial("CU-D")
        self.assertEqual(order["actual_status"], "quarantine")
        items = order["artifact"]["items"]
        self.assertTrue(all(i["status"] == "quarantine" for i in items))
        machine = self.reload()["continued_use"]["machines"]["D"]
        # both parts have their own credential
        self.assertEqual(len(machine["evidence"]), 2)
        self.assertTrue(all(e["type"] == "credential" for e in machine["evidence"]))

    # -- old approval cannot carry the promise alone ------------------------
    def test_withdrawing_independent_evidence_withdraws_item(self):
        continuation.issue_artifact(self.store, self.state, "CU-A")
        continuation.set_evidence(self.store, self.state, "CU-A", "EV-A-INV-0007", True)
        continuation.issue_artifact(self.store, self.state, "CU-A")
        order = self.reload()["continued_use"]["orders"]["CU-A"]
        self.assertEqual(order["artifact"]["decision"], "suspend")
        reader = next(i for i in order["artifact"]["items"] if i["path"] == "components/reader.pack")
        self.assertEqual(reader["status"], "withdraw")
        self.assertIsNotNone(reader["old_approval_id"])  # queryable
        self.assertFalse(order["artifact"]["old_supplier_approval_sufficient"])

    # -- trust-scope-only change blocks an otherwise healthy terminal -------
    def test_trust_scope_only_blocks_healthy_terminal(self):
        continuation.issue_artifact(self.store, self.state, "CU-C")
        continuation.duty_trial_boot(self.store, self.state, "CU-C")
        self.assertEqual(
            self.reload()["continued_use"]["orders"]["CU-C"]["actual_status"], "running"
        )
        continuation.set_trust(self.store, self.state, "C", False)
        continuation.duty_trial_boot(self.store, self.state, "CU-C")
        order = self.reload()["continued_use"]["orders"]["CU-C"]
        self.assertEqual(order["actual_status"], "suspend")
        # evidence and bytes did not change; only the local trust scope did
        self.assertTrue(order["trial"]["slot_valid"])
        self.assertFalse(order["trial"]["trusted"])

    # -- mid-way replacement: receipt scope and no history rewrite ----------
    def test_midway_replacement_scopes_signed_receipts(self):
        continuation.issue_artifact(self.store, self.state, "CU-A")
        continuation.duty_trial_boot(self.store, self.state, "CU-A")
        before = self.reload()["continued_use"]["machines"]["A"]
        old_evidence = [dict(e) for e in before["evidence"]]
        old_approvals = [dict(a) for a in before["old_approvals"]]

        continuation.replace_component(
            self.store, self.state, "A", "components/reader.pack",
            instance="B_READER_REPL", batch="BATCH-X",
        )
        rows = continuation.receipt_applicability(self.store.load(), "A")
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertFalse(row["whole_combination_operable"])
        self.assertEqual(row["withdrawn_paths"], ["components/reader.pack"])
        self.assertIn("components/fonts.pack", row["operable_paths"])
        self.assertNotIn("components/reader.pack", row["operable_paths"])

        # history is not rewritten: evidence and old approvals unchanged
        after = self.reload()["continued_use"]["machines"]["A"]
        self.assertEqual([e["evidence_id"] for e in after["evidence"]],
                         [e["evidence_id"] for e in old_evidence])
        self.assertEqual([a["approval_id"] for a in after["old_approvals"]],
                         [a["approval_id"] for a in old_approvals])

    # -- query exposes validated slot, credentials, actual status -----------
    def test_query_reports_slot_credentials_and_status(self):
        self.issue_trial("CU-D")
        view = continuation.query_order(self.store.load(), "CU-D")
        self.assertTrue(view["slot_validated"])
        self.assertEqual(view["actual_status"], "quarantine")
        self.assertEqual(len(view["independent_credentials"]), 2)
        self.assertFalse(view["old_supplier_approval_sufficient"])

    # -- library clerk's extra order shares the fixed maintenance window ----
    def test_extra_order_shares_window(self):
        continuation.issue_artifact(self.store, self.state, "CU-A")
        continuation.issue_artifact(self.store, self.state, "CU-A-ALT")
        cu = self.reload()["continued_use"]
        a = cu["orders"]["CU-A"]["artifact"]["maintenance_window"]
        alt = cu["orders"]["CU-A-ALT"]["artifact"]["maintenance_window"]
        self.assertEqual(a, alt)
        self.assertEqual(a["window_id"], "MW-NIGHT-1")


if __name__ == "__main__":
    unittest.main()
