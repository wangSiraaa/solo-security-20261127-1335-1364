"""Exercise/production isolation, practice tickets, and counter admission.

Each test maps to one scene from the training drill:

* a sealed exercise volume with the *same locker numbers* as production must
  never become production authority (and the exercise side must not be a
  blanket refuse-all);
* a ticket can be cashed at a practice counter while the real B2 is untouched;
* re-issuing a volume without the practising person cannot sign their receipt;
* disabling a practice locker keeps the acceptance number but cannot sign;
* a short-number collision (07) is resolved by roll/port origin, never digits;
* a borrowed machine queues a real pending task instead of faking a seat;
* partial marked output continues along the dedicated exit, while a
  message-source-dependent attempt is refused for missing evidence;
* an accidental receipt from another roll is discoverable but opens nothing;
* the real original slip still pays at the business counter throughout.
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.environment import (
    ExerciseTerminal,
    ProductionFrontDesk,
    TrainingRegistry,
    build_exercise_batch,
)
from duty_tape.protocol import (
    ENV_EXERCISE,
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

SEALER = TestSealer()
NOW = "2026-11-29T08:00:00+00:00"

REAL_CONTACTS = "person_id,name,abbr\nliu,Liu Yan,LY\ntao,Tao Lian,TL\nchen,Chen An,CA\n"
REAL_LOCKERS = "locker_id,locker_number\nB1,A-101\nB2,B-207\n"
REAL_DUTY = (
    "date,shift,person_id,locker_id\n"
    "2026-11-29,day,liu,B2\n"
    "2026-11-29,night,chen,B1\n"
)

EX_CONTACTS = REAL_CONTACTS
EX_LOCKERS = REAL_LOCKERS  # deliberately identical numbers
EX_DUTY = (
    "date,shift,person_id,locker_id\n"
    "2026-11-29,day,tao,B2\n"
    "2026-11-29,night,chen,B1\n"
)


def records_blob(artifacts, *, mark=None):
    return "".join(
        json.dumps(r, ensure_ascii=False) + "\n"
        for a in artifacts
        for r in artifact_records(a, mark=mark)
    ).encode("utf-8")


def production_batch(batch: str = "B-PROD"):
    c = build_artifact(batch=batch, kind="contacts", generation=1, body=REAL_CONTACTS, issued_at=NOW)
    l = build_artifact(batch=batch, kind="lockers", generation=1, body=REAL_LOCKERS, issued_at=NOW)
    d = build_artifact(
        batch=batch, kind="duty", generation=1, body=REAL_DUTY, issued_at=NOW,
        dependencies=[dependency_pin(l)],
    )
    for a in (c, l, d):
        seal_artifact(a, SEALER)
    return [c, l, d]


def exercise_batch(duty_body: str = EX_DUTY, batch: str = "EX-2026-11-29", *, gen: int = 1):
    return build_exercise_batch(
        batch=batch,
        contacts_body=EX_CONTACTS,
        lockers_body=EX_LOCKERS,
        duty_body=duty_body,
        issued_at=NOW,
        sealer=SEALER,
        contacts_gen=gen,
        lockers_gen=gen,
        duty_gen=gen,
    )


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.td = Path(self._td.name)
        self.prod_root = self.td / "prod"
        self.reg_path = self.td / "registry.json"
        self.ex_root = self.td / "exercise"

        # Real business volume is already serving.
        self.prod = RecoveryTerminal(self.prod_root, sealer=SEALER)
        res = self.prod.feed_bytes(records_blob(production_batch()))
        self.assertFalse(res["rejected"], res["rejected"])

        self.registry = TrainingRegistry(self.reg_path, sealer=SEALER, clock=lambda: NOW)
        self.registry.register_device("new-reader", mark_output=True, addressed_storage=True)
        self.registry.register_device("old-drive", tail_characterization="short=07")
        self.registry.register_output_port("TRN-OUT-07", bound_tail="07")
        self.registry.register_practice_lockers(["B1", "B2"])
        self.registry.bind_whole_machine(
            "new-reader",
            delivery_capability=2,
            capability_source="issuance_desk",
            training_commission="TC-1",
            environment_source="warehouse-1",
            expected_batch_prefix="EX-",
            allowed_lockers=["B1", "B2"],
            output_port="TRN-OUT-07",
        )
        self.front = ProductionFrontDesk(
            self.prod_root, sealer=SEALER, training_registry=self.registry
        )
        self.slip = self.front.issue_slip(
            "07", locker_id="B2", person_id="liu", batch="B-PROD", date="2026-11-29"
        )

    def tearDown(self) -> None:
        self._td.cleanup()

    def ex(self) -> ExerciseTerminal:
        return ExerciseTerminal(self.ex_root, sealer=SEALER, registry=self.registry)

    def feed_exercise(self, terminal, artifacts, **kw):
        kw.setdefault("device_id", "new-reader")
        return terminal.feed_bytes(records_blob(artifacts, mark="07"), **kw)

    def ticket_number(self, kind):
        for payload in self.registry.status()["tickets"].values():
            if payload["kind"] == kind:
                return payload["ticket_number"]
        raise AssertionError(f"no {kind} ticket")


class IsolationTests(Base):
    def test_same_numbers_and_valid_seals_do_not_grant_production_authority(self):
        ex = self.ex()
        result = self.feed_exercise(ex, exercise_batch())
        self.assertTrue(result["accepted"], result)
        self.assertTrue(result["exercised"])
        self.assertFalse(result["production_authority"])

        # Exercise view is populated with the same numbers but no authority.
        view = ex.view()
        self.assertEqual(view["environment"], ENV_EXERCISE)
        self.assertFalse(view["production_authority"])
        self.assertIn("duty", view["artifacts"])

        # Production still decides from the real roster: Liu (not Tao) at B2.
        real = self.front.open_locker("B2", date="2026-11-29")
        self.assertTrue(real["opened"])
        self.assertEqual(real["person_id"], "liu")

        # Wrong person on the same real locker is refused.
        self.assertFalse(
            self.front.open_locker("B2", date="2026-11-29", person_id="tao")["opened"]
        )

    def test_exercise_terminal_rejects_production_artifact(self):
        ex = self.ex()
        result = ex.feed_bytes(records_blob(production_batch()), device_id="new-reader")
        self.assertFalse(result["exercised"])
        self.assertTrue(result["rejected"])
        self.assertTrue(any("production artifact" in r["error"] for r in result["rejected"]))

    def test_production_terminal_rejects_exercise_artifact(self):
        term = RecoveryTerminal(self.td / "fresh-prod", sealer=SEALER)
        result = term.feed_bytes(records_blob(exercise_batch()))
        self.assertTrue(result["rejected"])
        self.assertTrue(any("exercise" in r["error"] for r in result["rejected"]))

    def test_exercise_is_not_a_blanket_refusal(self):
        """A legitimate training delivery must actually be delivered."""
        ex = self.ex()
        result = self.feed_exercise(ex, exercise_batch())
        self.assertTrue(result["exercised"])
        self.assertEqual(len(result["delivered"]), 3)
        duty_ticket = self.ticket_number("duty")
        redeem = ex.redeem(
            duty_ticket, device_id="new-reader", output_port="TRN-OUT-07",
            person_id="tao", date="2026-11-29",
        )
        self.assertTrue(redeem["redeemed"], redeem)
        # Narrowed to Tao's own assignment (B2), not the whole volume.
        self.assertEqual(redeem["opened_lockers"], ["B-207"])
        self.assertFalse(redeem["production_authority"])


class TicketCashingTests(Base):
    def test_tao_cashes_training_receipt_but_production_b2_does_not_accept_it(self):
        ex = self.ex()
        self.feed_exercise(ex, exercise_batch())
        duty_ticket = self.ticket_number("duty")

        redeem = ex.redeem(
            duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao"
        )
        self.assertTrue(redeem["redeemed"])
        self.assertTrue(redeem["receipt_valid"])
        self.assertIn("B-207", redeem["locker_numbers"])

        # The same ticket at the business counter is refused and traceable.
        refused = self.front.present_ticket(duty_ticket)
        self.assertFalse(refused["opened"])
        self.assertFalse(refused["allowed"])
        self.assertTrue(refused["traceable"])

        # The real Liu B2 slip still pays at production.
        paid = self.front.present_slip("07", origin_batch="B-PROD")
        self.assertTrue(paid["opened"])
        self.assertEqual(paid["person_id"], "liu")


class ReissueTests(Base):
    def test_reissue_without_tao_cannot_sign_taos_receipt(self):
        ex = self.ex()
        self.feed_exercise(ex, exercise_batch())
        tao_ticket = self.ticket_number("duty")
        self.assertTrue(
            ex.redeem(tao_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao")["redeemed"]
        )

        # Recover the original training tape, then issue a new shift where Tao
        # is not on duty at B2 (Liu takes it), keeping local counter settings.
        new_duty = (
            "date,shift,person_id,locker_id\n"
            "2026-11-29,day,liu,B2\n"
            "2026-11-29,night,chen,B1\n"
        )
        reissued = exercise_batch(duty_body=new_duty, batch="EX-2026-11-29-B", gen=2)
        result = self.feed_exercise(ex, reissued)
        self.assertTrue(result["exercised"], result)

        # The same accepted number can no longer sign Tao's practice receipt:
        # the active exercise roster no longer assigns Tao to B2.
        refused = ex.redeem(
            tao_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao"
        )
        self.assertFalse(refused["redeemed"])
        self.assertEqual(refused["kind"], "authorization")
        self.assertEqual(refused["reason"], "authorization_changed")
        # The acceptance number is retained and still lookable up.
        self.assertEqual(refused["ticket_number"], tao_ticket)
        self.assertIn(tao_ticket, self.registry.status()["tickets"])

    def test_disable_exercise_locker_keeps_number_but_cannot_sign_redeemed(self):
        ex = self.ex()
        original = exercise_batch()
        self.feed_exercise(ex, original)
        duty_ticket = self.ticket_number("duty")
        self.assertTrue(
            ex.redeem(duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao")["redeemed"]
        )

        # Recover the original training tape, then switch off only the
        # independent exercise locker B2 (do not change the authorization).
        self.feed_exercise(ex, original)
        self.registry.disable_exercise_locker("B2")

        refused = ex.redeem(
            duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao"
        )
        self.assertFalse(refused["redeemed"])
        self.assertEqual(refused["reason"], "exercise_locker_disabled")
        # Acceptance number is retained and the coach can still look it up.
        self.assertEqual(refused["ticket_number"], duty_ticket)
        info = self.registry.lookup(duty_ticket)
        self.assertTrue(info["disabled"])
        self.assertTrue(info["redeemed"])  # prior successful redemption is a fact

        # Production is unaffected: the real slip still pays.
        self.assertTrue(self.front.present_slip("07", origin_batch="B-PROD")["opened"])


class ShortNumberCollisionTests(Base):
    def test_short_07_on_both_rolls_is_resolved_by_origin_not_digits(self):
        # Exercise roll produces its own ticket 07.
        ex = self.ex()
        ex.feed_bytes(
            records_blob(exercise_batch(), mark="07"),
            device_id="new-reader",
            options={"issue_ticket": True, "output_port": "TRN-OUT-07"},
        )
        # Force an exercise ticket numbered 07 for the collision.
        # (The registry's first ticket is 01; generate a dedicated 07.)
        payload = {
            "schema": "duty-tape.exercise-ticket/v1",
            "environment": ENV_EXERCISE,
            "production_authority": False,
            "ticket_number": "07",
            "artifact_digest": "sha256:" + "0" * 64,
            "artifact_id": "duty-g1-exercise07",
            "kind": "duty",
            "batch": "EX-2026-11-29",
            "assignments": [
                {"person_id": "tao", "locker_id": "B2", "locker_number": "B-207",
                 "date": "2026-11-29", "shift": "day"}
            ],
            "locker_ids": ["B2"],
            "locker_numbers": ["B-207"],
            "issued_at": NOW,
            "device_id": "new-reader",
            "output_port": "TRN-OUT-07",
            "offline_valid": False,
        }
        from duty_tape.environment import seal_ticket

        self.registry.record_ticket(seal_ticket(SEALER, payload))

        # Same digits, two origins: production pays the real slip, exercise
        # ticket is refused.
        prod = self.front.present_slip("07", origin_batch="B-PROD")
        self.assertTrue(prod["opened"])
        self.assertEqual(prod["person_id"], "liu")

        ex_at_prod = self.front.present_slip("07", origin_batch="EX-2026-11-29")
        self.assertFalse(ex_at_prod["opened"])
        self.assertFalse(ex_at_prod["allowed"])

        # Without an origin the digits are ambiguous and nothing opens.
        ambiguous = self.front.present_slip("07")
        self.assertFalse(ambiguous["opened"])
        self.assertEqual(ambiguous["reason"], "ambiguous_origin")
        # ...and the incident is traceable.
        self.assertTrue(self.front.trace("07")["incidents"])


class BorrowedDeviceTests(Base):
    def test_whole_machine_borrowed_overnight_queues_real_pending_task(self):
        """Only the new machine is available; if two seats cannot be held,
        real work is queued rather than faked."""
        # First seat used by a normal delivery.
        ex = self.ex()
        self.feed_exercise(ex, exercise_batch())
        self.assertEqual(self.registry.device("new-reader")["sessions_used"], 1)

        # Second seat still available -> second delivery works.
        second = ExerciseTerminal(self.td / "exercise-2", sealer=SEALER, registry=self.registry)
        ok = self.feed_exercise(second, exercise_batch(batch="EX-2026-11-29-2"))
        self.assertTrue(ok["accepted"])
        self.assertIsNone(ok["pending_task"])

        # Third session cannot hold the two-seat promise: queue, do not fake.
        third = ExerciseTerminal(self.td / "exercise-3", sealer=SEALER, registry=self.registry)
        blocked = self.feed_exercise(third, exercise_batch(batch="EX-2026-11-29-3"))
        self.assertFalse(blocked["accepted"])
        self.assertEqual(blocked["kind"], "infrastructure")
        self.assertIsNotNone(blocked["pending_task"])
        self.assertEqual(len(self.registry.pending_tasks()), 1)

        # The real slip is unaffected.
        self.assertTrue(self.front.present_slip("07", origin_batch="B-PROD")["opened"])

    def test_exercise_out_of_scope_locker_is_refused_not_silently_delivered(self):
        # Shrink the practice scope to B2 only; the volume also touches B1.
        reg = TrainingRegistry(self.td / "reg-scope.json", sealer=SEALER, clock=lambda: NOW)
        reg.register_device("r", mark_output=True)
        reg.register_practice_lockers(["B2"])
        reg.bind_whole_machine("r", delivery_capability=2, expected_batch_prefix="EX-",
                               allowed_lockers=["B2"])
        ex = ExerciseTerminal(self.td / "ex-scope", sealer=SEALER, registry=reg)
        res = ex.feed_bytes(records_blob(exercise_batch()), device_id="r")
        # The duty/lockers touching B1 are refused; nothing out-of-scope is ticketed.
        self.assertTrue(res["rejected"])
        for t in reg.status()["tickets"].values():
            self.assertTrue(set(t["locker_ids"]) <= {"B2"})

    def test_borrowed_old_drive_with_swapped_port_partial_marked_output(self):
        """Old spare + already-dedicated exercise output are swapped back.

        The new machine's marked-output ticket arrives only half.  The path
        that depends only on the dedicated exit is honoured; the path that
        depends on the message source is refused for missing evidence.
        """
        ex = self.ex()
        self.feed_exercise(ex, exercise_batch())
        duty_ticket = self.ticket_number("duty")

        # The old drive has no readable message source (no mark output).
        self.registry.bind_output_port(
            "old-drive",
            "TRN-OUT-07",
            delivery_capability=2,
            capability_source="issuance_desk",
            training_commission="TC-1",
            environment_source="warehouse-1",
            expected_batch_prefix="EX-",
            allowed_lockers=["B1", "B2"],
        )

        # Dedicated-exit only: honoured.
        dedicated = ex.redeem(
            duty_ticket,
            device_id="old-drive",
            output_port="TRN-OUT-07",
            rely_on="dedicated_exit",
            person_id="tao",
        )
        self.assertTrue(dedicated["redeemed"], dedicated)

        # Path depending on the message source: refused for missing evidence.
        by_source = ex.redeem(
            duty_ticket,
            device_id="old-drive",
            output_port="TRN-OUT-07",
            rely_on="message_source",
            person_id="tao",
        )
        self.assertFalse(by_source["redeemed"])
        self.assertEqual(by_source["kind"], "evidence")
        self.assertEqual(by_source["reason"], "missing_source_evidence")

        # Production original slip still pays.
        self.assertTrue(self.front.present_slip("07", origin_batch="B-PROD")["opened"])


class WrongRollReceiptTests(Base):
    def test_slip_receipted_on_another_roll_is_traceable_but_opens_nothing(self):
        # A production slip 08 belongs to roll B-PROD but a receipt from another
        # roll is (mis)presented.
        self.front.issue_slip("08", locker_id="B2", person_id="liu", batch="B-PROD", date="2026-11-29")
        refused = self.front.present_slip("08", origin_batch="B-OTHER-ROLL")
        self.assertFalse(refused["opened"])
        self.assertEqual(refused["reason"], "another_roll_receipt")
        self.assertTrue(refused["traceable"])

        trace = self.front.trace("08")
        self.assertTrue(any(i["reason"] == "another_roll_receipt" for i in trace["incidents"]))
        # Correct roll still works.
        self.assertTrue(self.front.present_slip("08", origin_batch="B-PROD")["opened"])

    def test_exercise_output_port_cannot_pay_at_business(self):
        refused = self.front.present_slip("07", origin_port="TRN-OUT-07")
        self.assertFalse(refused["opened"])
        self.assertEqual(refused["reason"], "exercise_output_port_not_production")


class ReopenAndLookupTests(Base):
    def test_reopen_retains_trained_lockers_and_real_catalog(self):
        ex = self.ex()
        self.feed_exercise(ex, exercise_batch())
        duty_ticket = self.ticket_number("duty")
        ex.redeem(duty_ticket, device_id="new-reader", output_port="TRN-OUT-07", person_id="tao")

        # Reopen both terminals from disk.
        reopened_ex = ExerciseTerminal(self.ex_root, sealer=SEALER, registry=self.registry)
        self.assertIn("duty", reopened_ex.view()["artifacts"])
        self.assertFalse(reopened_ex.view()["production_authority"])

        info = self.registry.lookup(duty_ticket)
        self.assertEqual(set(info["locker_ids"]), {"B1", "B2"})
        self.assertTrue(info["redeemed"])

        # Production continues on its real catalog, untouched.
        reopened_front = ProductionFrontDesk(
            self.prod_root, sealer=SEALER, training_registry=self.registry
        )
        self.assertTrue(reopened_front.present_slip("07", origin_batch="B-PROD")["opened"])
        self.assertFalse(reopened_front.present_ticket(duty_ticket)["opened"])


class OutputPortStrategyTests(Base):
    """The alternative strategy: dedicate the output port, not the machine."""

    def test_output_port_isolation_keeps_machine_shared_but_output_scoped(self):
        reg = TrainingRegistry(self.td / "reg-port.json", sealer=SEALER, clock=lambda: NOW)
        # One shared machine with addressed storage; the exercise run is
        # isolated by its dedicated output port.
        reg.register_device("shared-reader", mark_output=True, addressed_storage=True)
        reg.register_output_port("OUT-EX", bound_tail="07")
        reg.register_practice_lockers(["B1", "B2"])
        reg.bind_output_port(
            "shared-reader", "OUT-EX", delivery_capability=2,
            expected_batch_prefix="EX-", allowed_lockers=["B1", "B2"],
        )
        ex = ExerciseTerminal(self.td / "ex-port", sealer=SEALER, registry=reg)
        res = ex.feed_bytes(records_blob(exercise_batch(), mark="07"), device_id="shared-reader")
        self.assertTrue(res["exercised"], res)
        duty_ticket = next(t["ticket_number"] for t in reg.status()["tickets"].values() if t["kind"] == "duty")

        # Redemption along the dedicated exit succeeds; wrong port is refused.
        ok = ex.redeem(duty_ticket, device_id="shared-reader", output_port="OUT-EX", person_id="tao")
        self.assertTrue(ok["redeemed"])
        wrong = ex.redeem(duty_ticket, device_id="shared-reader", output_port="business-out", person_id="tao")
        self.assertFalse(wrong["redeemed"])
        self.assertEqual(wrong["reason"], "output_port_not_dedicated")

    def test_business_query_port_still_decides_from_real_catalog(self):
        """Another business user queries via the original port and opens the
        real locker, while the exercise mount remains separate."""
        ex = self.ex()
        self.feed_exercise(ex, exercise_batch())
        # Exercise view has Tao at B2 with the same numbers...
        self.assertTrue(any(a["person_id"] == "tao" and a["locker_id"] == "B2" for a in ex.active_assignments()))
        # ...but the original business query port still reports Liu at B2.
        from duty_tape.query import QueryEndpoint

        business = QueryEndpoint(self.prod_root)
        roster = business.duty_roster("2026-11-29")
        b2 = [r for r in roster if r["locker_id"] == "B2"][0]
        self.assertEqual(b2["locker_number"], "B-207")
        self.assertEqual(b2["person_id"], "liu")
        self.assertTrue(self.front.open_locker("B2", date="2026-11-29", person_id="liu")["opened"])
        self.assertFalse(self.front.open_locker("B2", date="2026-11-29", person_id="tao")["opened"])


if __name__ == "__main__":
    unittest.main()
