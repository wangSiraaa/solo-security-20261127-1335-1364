from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.desk import (
    OPENED,
    PENDING,
    RECOVERED,
    DeskError,
    DispatchRejected,
    OpeningDesk,
)
from duty_tape.dispatch import DispatchError, issue_dispatch, verify_dispatch
from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
    write_tape,
)
from duty_tape.query import QueryEndpoint
from duty_tape.receiver import RecoveryTerminal
from duty_tape.reconcile import reconcile_lockers
from duty_tape.sealer import TestSealer

NOW = "2026-11-27T08:00:00+00:00"
LATER = "2026-11-27T20:00:00+00:00"

# Both sealed generations agree that paper key L1 is the physical body U7.
OLD_LOCKERS = """locker_id,locker_number,asset_id,location
L1,Z-901,U7,repair-bay-A
L2,Z-902,U9,north-wall
L3,Z-903,U12,south-wall
"""

NEW_LOCKERS = """locker_id,locker_number,asset_id,location
L1,A-101,U7,repair-bay-A
L2,B-207,U9,north-wall
L3,B-208,U12,south-wall
"""

# Only the newly issued generation is changed: the original paper key L1 now
# corresponds to a *different* physical body, U9.
SWAPPED_NEW_LOCKERS = """locker_id,locker_number,asset_id,location
L1,A-101,U9,repair-bay-A
L2,B-207,U10,north-wall
L3,B-208,U12,south-wall
"""

DUTY = """date,shift,person_id,locker_id
2026-11-27,day,p1,L1
2026-11-27,day,p2,L2
2026-11-27,night,p3,L3
"""


class DeskTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "desk"
        self.sealer = TestSealer()
        self.desk = OpeningDesk(self.root, sealer=self.sealer, clock=lambda: NOW)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def issue(
        self,
        *,
        new_body: str = NEW_LOCKERS,
        asset_ids=("U7",),
        modes=("offline_paper",),
        nonce: str,
        shift: str = "day",
    ):
        return issue_dispatch(
            self.sealer,
            duty_body=DUTY,
            old_lockers_body=OLD_LOCKERS,
            new_lockers_body=new_body,
            date="2026-11-27",
            shift=shift,
            asset_ids=asset_ids,
            modes=modes,
            nonce=nonce,
            issued_at=NOW,
        )

    def open_at_u7(self, credential, **overrides):
        kwargs = dict(
            asset_id="U7",
            observed_asset_id="U7",
            paper_key="L1",
            mode="offline_paper",
            holder="registrar-A",
            control_ok=True,
            control_address="cab-ctrl-U7",
            catalog_lockers_body=OLD_LOCKERS,
        )
        kwargs.update(overrides)
        return self.desk.request_open(credential, **kwargs)


class ReconciliationTests(DeskTestBase):
    def test_entity_approved_by_asset_not_by_reused_paper_number(self):
        result = reconcile_lockers(
            OLD_LOCKERS, NEW_LOCKERS, authorized={"L1", "L2"}
        )
        approved = {a["asset_id"]: a for a in result["approved"]}
        self.assertEqual(set(approved), {"U7", "U9"})
        self.assertEqual(approved["U7"]["expected_location"], "repair-bay-A")
        self.assertEqual(result["rejected"], [])

    def test_swapped_entity_same_paper_number_is_rejected(self):
        result = reconcile_lockers(
            OLD_LOCKERS, SWAPPED_NEW_LOCKERS, authorized={"L1", "L2"}
        )
        self.assertEqual(result["approved"], [])  # both authorized keys swapped
        reasons = {
            r.get("locker_id"): r for r in result["rejected"]
        }
        self.assertEqual(
            reasons["L1"]["reason"], "asset_reassigned_between_generations"
        )
        self.assertEqual(reasons["L1"]["old_asset_id"], "U7")
        self.assertEqual(reasons["L1"]["new_asset_id"], "U9")

    def test_unassigned_shift_is_out_of_scope_not_approved(self):
        result = reconcile_lockers(
            OLD_LOCKERS, NEW_LOCKERS, authorized={"L3"}
        )
        self.assertEqual([a["asset_id"] for a in result["approved"]], ["U12"])


class IssuanceTests(DeskTestBase):
    def test_issue_for_physical_u7(self):
        cred = self.issue(nonce="n-ok")
        payload = verify_dispatch(self.sealer, cred)
        self.assertEqual([e["asset_id"] for e in payload["entities"]], ["U7"])
        self.assertEqual(payload["entities"][0]["expected_location"], "repair-bay-A")
        self.assertEqual(payload["modes"], ["offline_paper"])

    def test_cannot_issue_u7_after_new_generation_swaps_the_body(self):
        with self.assertRaises(DispatchError) as ctx:
            self.issue(new_body=SWAPPED_NEW_LOCKERS, asset_ids=["U7"], nonce="n-bad")
        self.assertIn("reconciliation", str(ctx.exception))

    def test_unassigned_shift_has_no_authority(self):
        with self.assertRaises(DispatchError):
            self.issue(nonce="n-x", shift="evening")  # no such shift rows

    def test_tampered_credential_is_not_trusted(self):
        cred = self.issue(nonce="n-t")
        cred["entities"][0]["asset_id"] = "U9"
        with self.assertRaises(Exception):
            verify_dispatch(self.sealer, cred)


class OpeningDeskTests(DeskTestBase):
    def test_offline_ticket_then_late_receipt_opens_u7(self):
        cred = self.issue(nonce="n-offline")
        ticket = self.open_at_u7(cred)
        self.assertEqual(ticket["state"], PENDING)
        self.assertEqual(ticket["asset_id"], "U7")
        # A real, independently checkable ticket.
        self.desk.verify_ticket(ticket)

        opened = self.desk.deliver_receipt(
            ticket["ticket_id"], opened_asset_id="U7", controller_id="cab-ctrl-U7"
        )
        self.assertEqual(opened["state"], OPENED)
        self.assertTrue(self.desk.verify_ledger()["valid"])

    def test_one_shot_capability_cannot_be_taken_twice(self):
        cred = self.issue(nonce="n-once")
        ticket = self.open_at_u7(cred)
        self.desk.deliver_receipt(ticket["ticket_id"], opened_asset_id="U7")

        with self.assertRaises(DispatchRejected):
            self.open_at_u7(cred, holder="registrar-B")

    def test_pending_blocks_second_claimant_until_receipt(self):
        cred = self.issue(nonce="n-pend")
        first = self.open_at_u7(cred, holder="registrar-A")
        self.assertEqual(first["state"], PENDING)

        # No receipt yet: a second person may not claim the same capability.
        with self.assertRaises(DispatchRejected) as ctx:
            self.open_at_u7(cred, holder="registrar-B")
        self.assertIn("already pending", str(ctx.exception))

        # The delayed field receipt settles it for the first holder.
        opened = self.desk.deliver_receipt(first["ticket_id"], opened_asset_id="U7")
        self.assertEqual(opened["state"], OPENED)

    def test_u7_receipt_cannot_be_booked_as_u9(self):
        cred = self.issue(nonce="n-mix")
        ticket = self.open_at_u7(cred)
        with self.assertRaises(DispatchRejected) as ctx:
            self.desk.deliver_receipt(ticket["ticket_id"], opened_asset_id="U9")
        self.assertIn("refusing to book", str(ctx.exception))
        # The ticket is untouched and still pending.
        self.assertEqual(self.desk.ticket(ticket["ticket_id"])["state"], PENDING)

    def test_blocked_control_address_cannot_register_success(self):
        cred = self.issue(nonce="n-block")
        with self.assertRaises(DispatchRejected) as ctx:
            self.open_at_u7(cred, control_ok=False)
        self.assertIn("no live control address", str(ctx.exception))

        # Even a ticket issued while control was healthy cannot be turned into
        # a success once the local address is blocked.
        cred2 = self.issue(nonce="n-block-2")
        ticket = self.open_at_u7(cred2)
        with self.assertRaises(DispatchRejected):
            self.desk.register_success(ticket["ticket_id"], control_ok=False)
        self.assertEqual(self.desk.ticket(ticket["ticket_id"])["state"], PENDING)

    def test_inventory_read_that_disagrees_with_asset_is_refused(self):
        cred = self.issue(nonce="n-inv")
        with self.assertRaises(DispatchRejected) as ctx:
            self.open_at_u7(cred, observed_asset_id="U9")
        self.assertIn("inventory reads asset", str(ctx.exception))

    def test_desk_catalog_mapping_disagrees_after_remount(self):
        # Credential was minted when both generations agreed L1 == U7, but the
        # desk's mounted catalog now maps the same paper key to U9.
        cred = self.issue(nonce="n-remount")
        with self.assertRaises(DispatchRejected) as ctx:
            self.open_at_u7(cred, catalog_lockers_body=SWAPPED_NEW_LOCKERS)
        self.assertIn("mounted catalog maps", str(ctx.exception))

    def test_online_handoff_registers_by_asset_and_controller(self):
        cred = self.issue(
            nonce="n-online",
            modes=("online_handoff", "offline_paper"),
        )
        ticket = self.open_at_u7(cred, mode="online_handoff", control_address="cab-ctrl-U7")
        self.assertEqual(ticket["state"], PENDING)
        opened = self.desk.register_success(
            ticket["ticket_id"], control_ok=True, asset_id="U7"
        )
        self.assertEqual(opened["state"], OPENED)

    def test_success_registered_for_wrong_asset_is_refused(self):
        cred = self.issue(nonce="n-wrong-asset")
        ticket = self.open_at_u7(cred)
        with self.assertRaises(DispatchRejected):
            self.desk.register_success(ticket["ticket_id"], asset_id="U9")

    def test_mode_not_accepted_by_credential_is_refused(self):
        cred = self.issue(nonce="n-mode", modes=("offline_paper",))
        with self.assertRaises(DispatchRejected) as ctx:
            self.open_at_u7(cred, mode="online_handoff")
        self.assertIn("not accepted", str(ctx.exception))


class RecoveryAndReplacementTests(DeskTestBase):
    def test_pending_ticket_must_be_recovered_before_replacement(self):
        cred = self.issue(nonce="n-repair")
        ticket = self.open_at_u7(cred)  # U7 stays in the repair bay, no receipt

        # Registrar tries to hand the old paper name to another queued person on
        # a *different* body -> the capability may not be redirected.
        with self.assertRaises(DispatchRejected):
            self.desk.recover_pending(
                ticket["ticket_id"],
                replacement_asset_id="U9",
                replacement_nonce="n-repair-2",
            )

        result = self.desk.recover_pending(
            ticket["ticket_id"],
            replacement_asset_id="U7",
            replacement_nonce="n-repair-3",
        )
        self.assertEqual(result["recovered"]["state"], RECOVERED)
        self.assertEqual(result["replacement"]["asset_id"], "U7")
        self.assertEqual(result["replacement"]["state"], PENDING)
        self.assertEqual(self.desk.ticket(result["recovered"]["ticket_id"])["state"], RECOVERED)

        # The spent original capability cannot be replayed afterwards.
        with self.assertRaises(DispatchRejected):
            self.open_at_u7(cred, holder="registrar-C")

    def test_recovered_replacement_can_open_the_same_body(self):
        cred = self.issue(nonce="n-rep-ok")
        ticket = self.open_at_u7(cred)
        result = self.desk.recover_pending(
            ticket["ticket_id"],
            replacement_asset_id="U7",
            replacement_nonce="n-rep-new",
        )
        replacement = result["replacement"]
        opened = self.desk.deliver_receipt(
            replacement["ticket_id"], opened_asset_id="U7"
        )
        self.assertEqual(opened["state"], OPENED)

    def test_unknown_or_non_pending_ticket_cannot_be_recovered(self):
        with self.assertRaises(DeskError):
            self.desk.recover_pending("tkt-nope")

        cred = self.issue(nonce="n-after-open")
        ticket = self.open_at_u7(cred)
        self.desk.deliver_receipt(ticket["ticket_id"], opened_asset_id="U7")
        with self.assertRaises(DeskError):
            self.desk.recover_pending(ticket["ticket_id"])


class PromotionAndBoundaryTests(DeskTestBase):
    def test_two_dispatches_same_controller_but_distinct_bodies(self):
        # The same two-mode controller serves both the main and the backup body.
        main = self.issue(nonce="n-main", asset_ids=["U7"])
        backup = self.issue(nonce="n-backup2", asset_ids=["U9"])
        self.assertEqual(
            verify_dispatch(self.sealer, backup)["entities"][0]["asset_id"], "U9"
        )

        t_main = self.open_at_u7(main)
        self.desk.deliver_receipt(t_main["ticket_id"], opened_asset_id="U7")

        # A delayed U7 receipt can never be booked onto the backup ticket.
        t_backup = self.desk.request_open(
            backup,
            asset_id="U9",
            observed_asset_id="U9",
            paper_key="L2",
            mode="offline_paper",
            holder="registrar-A",
            control_ok=True,
            control_address="cab-ctrl-both",
            catalog_lockers_body=OLD_LOCKERS,
        )
        self.assertEqual(t_backup["asset_id"], "U9")
        with self.assertRaises(DispatchRejected):
            self.desk.deliver_receipt(t_backup["ticket_id"], opened_asset_id="U7")

    def test_desk_state_survives_reopen(self):
        cred = self.issue(nonce="n-restart")
        ticket = self.open_at_u7(cred)
        reopened = OpeningDesk(self.root, sealer=self.sealer, clock=lambda: NOW)
        self.assertEqual(reopened.ticket(ticket["ticket_id"])["state"], PENDING)
        reopened.deliver_receipt(ticket["ticket_id"], opened_asset_id="U7")
        again = OpeningDesk(self.root, sealer=self.sealer, clock=lambda: NOW)
        self.assertEqual(again.ticket(ticket["ticket_id"])["state"], OPENED)


class MountedCatalogBoundaryTests(unittest.TestCase):
    """The dispatch path must not promote the desk's mounted old catalog."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self.sealer = TestSealer()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _build(self, batch: str, lockers_body: str, gen: int):
        lockers = build_artifact(
            batch=batch,
            kind="lockers",
            generation=gen,
            body=lockers_body,
            issued_at=NOW,
        )
        duty = build_artifact(
            batch=batch,
            kind="duty",
            generation=gen,
            body=DUTY,
            issued_at=NOW,
            dependencies=[dependency_pin(lockers)],
        )
        for art in (lockers, duty):
            seal_artifact(art, self.sealer)
        return lockers, duty

    def _feed(self, root: Path, artifacts):
        term = RecoveryTerminal(root, sealer=self.sealer, clock=lambda: NOW)
        for art in artifacts:
            blob = "".join(
                json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)
            ).encode()
            res = term.feed_bytes(blob)
            assert not res["rejected"], res["rejected"]
        return root

    def test_dispatch_does_not_change_mounted_old_catalog(self):
        old_lockers, old_duty = self._build("B-OLD", OLD_LOCKERS, 1)
        new_lockers, new_duty = self._build("B-NEW", NEW_LOCKERS, 2)
        root = self._feed(self.base / "terminal", [old_lockers, old_duty])
        self._feed(root, [new_lockers, new_duty])

        # Pin the desk to the old generation exactly as the incident describes.
        RecoveryTerminal(root, sealer=self.sealer, clock=lambda: NOW).pin_kind(
            "lockers", old_lockers["digest"]
        )
        before = QueryEndpoint(root).person("p1", "2026-11-27")
        self.assertEqual(before["locker_number"], "Z-901")

        # A temporary dispatch credential for U7 is issued and opened.
        cred = issue_dispatch(
            self.sealer,
            duty_body=DUTY,
            old_lockers_body=OLD_LOCKERS,
            new_lockers_body=NEW_LOCKERS,
            date="2026-11-27",
            shift="day",
            asset_ids=["U7"],
            nonce="n-boundary",
            issued_at=NOW,
        )
        desk = OpeningDesk(self.base / "desk", sealer=self.sealer, clock=lambda: NOW)
        ticket = desk.request_open(
            cred,
            asset_id="U7",
            observed_asset_id="U7",
            paper_key="L1",
            mode="offline_paper",
            catalog_lockers_body=OLD_LOCKERS,
        )
        desk.deliver_receipt(ticket["ticket_id"], opened_asset_id="U7")

        # The unrelated query surface still serves the old pinned catalog; the
        # dispatch did not promote the desk's mounted directory to a new gen.
        after = QueryEndpoint(root).person("p1", "2026-11-27")
        self.assertEqual(after["locker_number"], "Z-901")
        status = RecoveryTerminal(root, sealer=self.sealer, clock=lambda: NOW).status()
        self.assertEqual(status["active"]["lockers"]["digest"], old_lockers["digest"])

    def test_swapped_new_generation_cannot_authorize_u7(self):
        # Only replace the newly issued generation: paper key L1 now points at
        # U9.  U7 may no longer be dispatched under that paper number.
        with self.assertRaises(DispatchError):
            issue_dispatch(
                self.sealer,
                duty_body=DUTY,
                old_lockers_body=OLD_LOCKERS,
                new_lockers_body=SWAPPED_NEW_LOCKERS,
                date="2026-11-27",
                shift="day",
                asset_ids=["U7"],
                nonce="n-swap",
                issued_at=NOW,
            )


class DispatchCliSmokeTest(unittest.TestCase):
    def test_issue_open_receipt_and_verify_via_cli(self):
        workspace = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            desk = root / "desk"
            cred = root / "cred.json"
            ex = workspace / "examples" / "dispatch"
            base = [sys.executable, "-m", "duty_tape"]

            def run(*args):
                proc = subprocess.run(
                    base + list(args),
                    cwd=workspace,
                    text=True,
                    capture_output=True,
                    check=False,
                )
                return proc

            issued = run(
                "dispatch", "--desk-root", str(desk), "issue",
                "--duty", str(ex / "duty.csv"),
                "--old-lockers", str(ex / "old_lockers.csv"),
                "--new-lockers", str(ex / "new_lockers.csv"),
                "--date", "2026-11-27", "--shift", "day",
                "--asset", "U7", "--out", str(cred), "--nonce", "cli-1",
            )
            self.assertEqual(issued.returncode, 0, issued.stderr + issued.stdout)

            opened = run(
                "dispatch", "--desk-root", str(desk), "open",
                "--credential", str(cred), "--asset", "U7",
                "--observed-asset", "U7", "--paper-key", "L1",
                "--catalog-lockers", str(ex / "old_lockers.csv"),
                "--holder", "registrar-A",
            )
            self.assertEqual(opened.returncode, 0, opened.stderr + opened.stdout)
            ticket = json.loads(opened.stdout)

            receipt = run(
                "dispatch", "--desk-root", str(desk), "receipt",
                "--ticket", ticket["ticket_id"], "--asset", "U7",
            )
            self.assertEqual(receipt.returncode, 0, receipt.stderr + receipt.stdout)
            self.assertEqual(json.loads(receipt.stdout)["state"], OPENED)

            # A second claimant is refused with exit code 2.
            second = run(
                "dispatch", "--desk-root", str(desk), "open",
                "--credential", str(cred), "--asset", "U7",
                "--observed-asset", "U7", "--paper-key", "L1",
                "--catalog-lockers", str(ex / "old_lockers.csv"),
                "--holder", "registrar-B",
            )
            self.assertEqual(second.returncode, 2)
            self.assertEqual(json.loads(second.stdout)["rejected"], [
                "dispatch cli-1 was already opened on asset 'U7'"
            ])

            status = run("dispatch", "--desk-root", str(desk), "status")
            self.assertTrue(json.loads(status.stdout)["ledger"]["valid"])


if __name__ == "__main__":
    unittest.main()
