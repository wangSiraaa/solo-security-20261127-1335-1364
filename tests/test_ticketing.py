from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer
from duty_tape.ticketing import (
    CLASS_CONFIDENTIAL,
    CLASS_PUBLIC,
    AuthorityError,
    AuthorityStore,
    IssuingSeat,
    JobRejected,
    Scheduler,
    TicketingError,
    VisibilityError,
    issue_authority,
    verify_machine_job,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


def _read(gen: str, name: str) -> str:
    return (EXAMPLES / gen / name).read_text(encoding="utf-8")


def mount_desk(root: Path, sealer: TestSealer, *, generation: str = "new", batch: str = "B-DESK") -> RecoveryTerminal:
    """Mount a real duty material group on a desk terminal."""
    gen = {"old": (1, 1, 1), "new": (3, 2, 7)}[generation]
    now = "2026-11-29T08:00:00+00:00"
    contacts = build_artifact(batch=batch, kind="contacts", generation=gen[0], body=_read(generation, "contacts.csv"), issued_at=now)
    lockers = build_artifact(batch=batch, kind="lockers", generation=gen[1], body=_read(generation, "lockers.csv"), issued_at=now)
    duty = build_artifact(batch=batch, kind="duty", generation=gen[2], body=_read(generation, "duty.csv"), issued_at=now, dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, sealer)
    term = RecoveryTerminal(root, sealer=sealer, clock=lambda: now)
    for art in (contacts, lockers, duty):
        blob = "".join(json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art)).encode()
        res = term.feed_bytes(blob)
        assert not res["rejected"], res["rejected"]
    return RecoveryTerminal(root, sealer=sealer, clock=lambda: now)


def public_basis(basis_id: str = "contract-17", publicly: bool = True) -> dict:
    return {
        "basis_id": basis_id,
        "source": f"sealed-catalog:{basis_id}",
        "publicly_disclosable": publicly,
    }


def authority(
    sealer: TestSealer,
    *,
    subject: str,
    shift: str,
    workload: str,
    publicly: bool = True,
    urgent: bool = False,
    confidential_permission: bool = False,
    queue_level: int = 1,
    basis_id: str = "contract-17",
) -> dict:
    return issue_authority(
        sealer,
        subject=subject,
        shift_id=shift,
        issued_at="2026-11-29T08:00:00+00:00",
        confidential_permission=confidential_permission,
        authorizations=[
            {
                "workload": workload,
                "basis": public_basis(basis_id, publicly),
                "queue_level": queue_level,
                "urgent_eligible": urgent,
            }
        ],
    )


class TicketingBase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.sealer = TestSealer()
        self.desk = mount_desk(self.dir / "desk", self.sealer)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def make_seat(self, authority_records=()) -> IssuingSeat:
        store = AuthorityStore(self.sealer)
        for rec in authority_records:
            store.add(rec)
        return IssuingSeat(desk=self.desk, authority_store=store)

    def scheduler(self, name: str, *, beats: int = 3, machine_count: int = 1) -> Scheduler:
        return Scheduler(
            self.dir / f"{name}.json",
            shift_id="S-1",
            beats=beats,
            machine_count=machine_count,
            sealer=self.sealer,
        )


class AuthorityAndIssuanceTests(TicketingBase):
    def test_classification_comes_from_sealed_basis_not_applicant(self):
        seat = self.make_seat([authority(self.sealer, subject="A", shift="S-1", workload="public-storehouse")])
        job = seat.issue_job(
            order_id="O-1", applicant="A", subject="A", shift_id="S-1",
            workload="public-storehouse",
        )
        self.assertEqual(job["classification"], CLASS_PUBLIC)
        self.assertTrue(job["publicly_disclosable"])

    def test_forged_classification_is_rejected(self):
        seat = self.make_seat([authority(self.sealer, subject="A", shift="S-1", workload="public-storehouse")])
        job = seat.issue_job(order_id="O-1", applicant="A", subject="A", shift_id="S-1", workload="public-storehouse")
        # Applicant flips the label and recomputes the structural digest; the
        # sealed receipt no longer matches and the scheduler refuses it.
        from duty_tape.ticketing import _structural_digest

        forged = dict(job)
        forged["classification"] = CLASS_CONFIDENTIAL
        forged["digest"] = _structural_digest(forged)
        with self.assertRaises(JobRejected):
            self.scheduler("f").accept(forged)

    def test_issuing_seat_reports_qualification_and_provenance(self):
        seat = self.make_seat([
            authority(self.sealer, subject="A", shift="S-1", workload="public-storehouse", queue_level=2, urgent=True, basis_id="contract-17"),
            authority(self.sealer, subject="A", shift="S-1", workload="confidential-storehouse", publicly=False, confidential_permission=True, basis_id="contract-17-sealed"),
        ])
        info = seat.inspect(subject="A", shift_id="S-1")
        by_workload = {e["workload"]: e for e in info["authorizations"]}
        self.assertEqual(by_workload["public-storehouse"]["queue_level"], 2)
        self.assertEqual(by_workload["public-storehouse"]["basis_id"], "contract-17")
        self.assertEqual(by_workload["public-storehouse"]["basis_source"], "sealed-catalog:contract-17")
        self.assertEqual(by_workload["public-storehouse"]["classification"], CLASS_PUBLIC)
        self.assertTrue(by_workload["public-storehouse"]["urgent_eligible"])
        # The confidential qualification is also visible to staff, with its
        # true provenance (not self-reported by an applicant).
        self.assertEqual(by_workload["confidential-storehouse"]["classification"], CLASS_CONFIDENTIAL)
        self.assertEqual(by_workload["confidential-storehouse"]["basis_id"], "contract-17-sealed")
        self.assertFalse(by_workload["confidential-storehouse"]["publicly_disclosable"])

    def test_machine_job_is_self_verifying_after_handoff(self):
        seat = self.make_seat([authority(self.sealer, subject="A", shift="S-1", workload="public-storehouse")])
        job = seat.issue_job(order_id="O-1", applicant="A", subject="A", shift_id="S-1", workload="public-storehouse")
        # Serialize as if handed to another machine, then verify independently.
        shipped = json.loads(json.dumps(job))
        self.assertEqual(verify_machine_job(shipped, self.sealer)["order_id"], "O-1")
        shipped["queue_level"] = 99
        with self.assertRaises(JobRejected):
            verify_machine_job(shipped, self.sealer)

    def test_urgent_requires_shift_eligibility(self):
        seat = self.make_seat([authority(self.sealer, subject="A", shift="S-1", workload="public-storehouse", urgent=False)])
        with self.assertRaises(JobRejected):
            seat.issue_job(order_id="O-1", applicant="A", subject="A", shift_id="S-1", workload="public-storehouse", earliest=True)

    def test_confidential_basis_without_permission_is_refused(self):
        seat = self.make_seat([
            authority(self.sealer, subject="A", shift="S-1", workload="public-storehouse", publicly=False, confidential_permission=False)
        ])
        with self.assertRaises(AuthorityError):
            seat.issue_job(order_id="O-1", applicant="A", subject="A", shift_id="S-1", workload="public-storehouse")


class SchedulingAndPrivacyTests(TicketingBase):
    def _public_job(self, seat, order_id="P", *, requested=1, accept_late=True, earliest=True, fixed=None):
        return seat.issue_job(
            order_id=order_id, applicant="member", subject="M", shift_id="S-1",
            workload="public-storehouse", requested_beat=requested,
            accept_late=accept_late, earliest=earliest, fixed_beat=fixed,
        )

    def _private_job(self, seat, order_id, *, deadline=None, fixed=None):
        return seat.issue_job(
            order_id=order_id, applicant="member", subject="M", shift_id="S-1",
            workload="confidential-storehouse", deadline_beat=deadline, fixed_beat=fixed,
        )

    def _privacy_fixture(self, with_private: bool) -> Scheduler:
        pub_auth = authority(self.sealer, subject="M", shift="S-1", workload="public-storehouse", urgent=True)
        priv_auth = authority(self.sealer, subject="M", shift="S-1", workload="confidential-storehouse", publicly=False, confidential_permission=True)
        seat = self.make_seat([pub_auth, priv_auth])
        sched = self.scheduler("with" if with_private else "without")
        sched.accept(self._public_job(seat, "A", requested=1, earliest=True, accept_late=True))
        if with_private:
            sched.accept(self._private_job(seat, "Q1", deadline=2))
            sched.accept(self._private_job(seat, "Q2", deadline=2))
        sched.accept(self._public_job(seat, "C", requested=3, earliest=False, accept_late=True, fixed=3))
        return sched

    def test_confidential_load_does_not_change_public_surface(self):
        without = self._privacy_fixture(with_private=False)
        with_priv = self._privacy_fixture(with_private=True)
        # Same public request + same device state => identical public surface,
        # both before and after a shared incident at beat 3.
        self.assertEqual(without.public_status(), with_priv.public_status())

        for sched in (without, with_priv):
            sched.run_beat(1)          # A really commits at beat 1
            sched.fail_beat(3, reason="beat-3 signing machine failed")
            sched.run_beat(2)
            sched.run_beat(3)

        self.assertEqual(without.public_status(), with_priv.public_status())
        self.assertEqual(
            without.public_ticket("A")["ticket"],
            with_priv.public_ticket("A")["ticket"],
        )

    def test_confidential_busy_is_not_a_public_fault(self):
        sched = self._privacy_fixture(with_private=True)
        sched.run_beat(2)  # signs one private job; Q2 cannot fit before deadline
        self.assertEqual(sched.public_status()["failed_beats"], {})

    def test_public_cannot_distinguish_confidential_from_unknown(self):
        sched = self._privacy_fixture(with_private=True)
        sched.run_beat(2)
        with self.assertRaises(VisibilityError) as unknown:
            sched.public_ticket("does-not-exist")
        with self.assertRaises(VisibilityError) as private_order:
            sched.public_ticket("Q1")
        self.assertEqual(str(unknown.exception), str(private_order.exception))
        self.assertNotIn("Q1", [r["order_id"] for r in sched.public_queue()])

    def test_staff_can_read_confidential_ticket(self):
        sched = self._privacy_fixture(with_private=True)
        sched.run_beat(2)
        tickets = [r for r in sched.confidential_records(staff=True) if r["ticket"]]
        self.assertTrue(tickets)
        order = tickets[0]["order_id"]
        self.assertIn("receipt", sched.staff_ticket(order, staff=True))
        with self.assertRaises(VisibilityError):
            sched.staff_ticket(order, staff=False)

    def test_one_ticket_per_beat_and_no_early_signing(self):
        seat = self.make_seat([authority(self.sealer, subject="M", shift="S-1", workload="public-storehouse", urgent=True)])
        sched = self.scheduler("cap", beats=3, machine_count=1)
        sched.accept(self._public_job(seat, "A", fixed=1))
        sched.accept(self._public_job(seat, "B", fixed=1))  # second waits
        res = sched.run_beat(1)
        self.assertEqual(len(res["signed"]), 1)
        # A job reserved for beat 3 is not signed early at beat 1.
        sched2 = self.scheduler("early", beats=3, machine_count=1)
        sched2.accept(self._public_job(seat, "Z", fixed=3, earliest=False))
        sched2.run_beat(1)
        with self.assertRaises(VisibilityError):
            sched2.public_ticket("Z")
        self.assertIsNone(sched2.public_queue()[0]["signed_beat"])

    def test_restart_continues_queued_public_orders(self):
        seat = self.make_seat([authority(self.sealer, subject="M", shift="S-1", workload="public-storehouse", urgent=True)])
        sched = self.scheduler("restart")
        sched.accept(self._public_job(seat, "A", fixed=1))
        # Reopen the process/scheduler from the same durable state.
        reopened = Scheduler(self.dir / "restart.json", shift_id="S-1", beats=3, machine_count=1, sealer=self.sealer)
        reopened.run_beat(1)
        self.assertIn("receipt", reopened.public_ticket("A")["ticket"])

    def test_public_reservation_is_never_moved_by_private_arrivals(self):
        pub_auth = authority(self.sealer, subject="M", shift="S-1", workload="public-storehouse", urgent=True)
        priv_auth = authority(self.sealer, subject="M", shift="S-1", workload="confidential-storehouse", publicly=False, confidential_permission=True)
        seat = self.make_seat([pub_auth, priv_auth])
        baseline = self.scheduler("base")
        baseline.accept(self._public_job(seat, "A", fixed=1))
        promised = baseline.public_queue()[0]["promised_beat"]

        sched = self.scheduler("moved")
        sched.accept(self._public_job(seat, "A", fixed=1))
        for i in range(3):
            sched.accept(self._private_job(seat, f"Q{i}", deadline=1))
        self.assertEqual(sched.public_queue()[0]["promised_beat"], promised)
        self.assertEqual(sched.public_queue(), baseline.public_queue())


class ShiftScenarioTests(TicketingBase):
    def _seat(self, *, confidential_permission=True):
        pub = authority(self.sealer, subject="Ashou", shift="S-NEW", workload="public-storehouse", urgent=True, basis_id="contract-17")
        priv = authority(self.sealer, subject="Ashou", shift="S-NEW", workload="confidential-storehouse", publicly=False,
                         confidential_permission=confidential_permission, basis_id="contract-17")
        return self.make_seat([pub, priv])

    def test_ashou_gets_a_real_signed_ticket_at_contract_beat(self):
        seat = self._seat()
        job = seat.issue_job(
            order_id="ASHOU-1", applicant="Ashou", subject="Ashou", shift_id="S-NEW",
            workload="public-storehouse", fixed_beat=2, earliest=True,
        )
        self.assertEqual(job["classification"], CLASS_PUBLIC)
        sched = Scheduler(self.dir / "ashou.json", shift_id="S-NEW", beats=3, machine_count=1, sealer=self.sealer)
        sched.accept(job)
        sched.run_beat(1)
        sched.run_beat(2)
        ticket = sched.public_ticket("ASHOU-1")["ticket"]
        self.assertEqual(ticket["signed_beat"], 2)
        self.assertIn("receipt", ticket)  # a real signature, not a schedule row

    def test_changing_only_basis_hides_order_from_public_queue(self):
        # Same workload name, but this *order's* issuance basis is non-public.
        public_rec = authority(
            self.sealer, subject="Ashou", shift="S-NEW",
            workload="public-storehouse", basis_id="contract-17",
        )
        secret_rec = authority(
            self.sealer, subject="Ashou", shift="S-NEW",
            workload="public-storehouse", publicly=False,
            confidential_permission=True, basis_id="contract-17-nondisclosable",
        )
        seat = self.make_seat([public_rec, secret_rec])

        a = seat.issue_job(
            order_id="ASHOU-PUBLIC", applicant="Ashou", subject="Ashou", shift_id="S-NEW",
            workload="public-storehouse", authority=public_rec,
        )
        # Only the basis differs for this one order; classification flips.
        s = seat.issue_job(
            order_id="ASHOU-SECRET", applicant="Ashou", subject="Ashou", shift_id="S-NEW",
            workload="public-storehouse", authority=secret_rec,
        )
        self.assertEqual(a["classification"], CLASS_PUBLIC)
        self.assertEqual(s["classification"], CLASS_CONFIDENTIAL)

        sched = Scheduler(self.dir / "hidden.json", shift_id="S-NEW", beats=3, machine_count=1, sealer=self.sealer)
        sched.accept(a)
        sched.accept(s)
        sched.run_beat(1)
        sched.run_beat(2)
        self.assertEqual([r["order_id"] for r in sched.public_queue()], ["ASHOU-PUBLIC"])
        with self.assertRaises(VisibilityError):
            sched.public_ticket("ASHOU-SECRET")
        # Staff can still handle the confidential order privately.
        self.assertIn("ASHOU-SECRET", [r["order_id"] for r in sched.confidential_records(staff=True)])

    def test_confidential_basis_without_permission_cannot_be_recorded(self):
        seat = self._seat(confidential_permission=False)
        with self.assertRaises(AuthorityError):
            seat.issue_job(order_id="X", applicant="Ashou", subject="Ashou", shift_id="S-NEW",
                           workload="confidential-storehouse")

    def test_restored_job_loses_service_and_cannot_fake_signing(self):
        seat = self._seat()
        job = seat.issue_job(
            order_id="ASHOU-2", applicant="Ashou", subject="Ashou", shift_id="S-NEW",
            workload="public-storehouse", fixed_beat=2, earliest=True,
        )
        sched = Scheduler(self.dir / "restore.json", shift_id="S-NEW", beats=3, machine_count=1, sealer=self.sealer)
        sched.accept(job)
        # "Restore the machine job": reopen state and re-deliver the sealed job.
        reopened = Scheduler(self.dir / "restore.json", shift_id="S-NEW", beats=3, machine_count=1, sealer=self.sealer)
        reopened.accept(json.loads(json.dumps(job)))
        # Only the simulated machine loses service at the original beat.
        reopened.fail_beat(2, reason="machine out of service at contract beat")
        reopened.run_beat(2)
        # Acceptance slip retained, but no ticket is fabricated from the schedule.
        self.assertTrue(any(r["order_id"] == "ASHOU-2" for r in reopened.public_queue()))
        with self.assertRaises(VisibilityError):
            reopened.public_ticket("ASHOU-2")
        self.assertEqual(reopened.commitment_report()["incident_reappointment"][0]["order_id"], "ASHOU-2")

    def test_three_beat_shift_with_and_without_private(self):
        pub_auth = authority(self.sealer, subject="M", shift="S-1", workload="public-storehouse", urgent=True)
        priv_auth = authority(self.sealer, subject="M", shift="S-1", workload="confidential-storehouse", publicly=False, confidential_permission=True)
        seat = self.make_seat([pub_auth, priv_auth])

        def build(with_private: bool) -> Scheduler:
            sched = Scheduler(
                self.dir / ("three-with.json" if with_private else "three-without.json"),
                shift_id="S-1", beats=3, machine_count=1, sealer=self.sealer,
            )
            # Public A prefers beat 1, also accepts beat 3 if it must know then.
            sched.accept(seat.issue_job(
                order_id="A", applicant="m", subject="M", shift_id="S-1",
                workload="public-storehouse", requested_beat=1, earliest=True, accept_late=True,
            ))
            if with_private:
                # Two confidential jobs must both be signed before end of beat 2.
                sched.accept(seat.issue_job(
                    order_id="Q1", applicant="m", subject="M", shift_id="S-1",
                    workload="confidential-storehouse", deadline_beat=2,
                ))
                sched.accept(seat.issue_job(
                    order_id="Q2", applicant="m", subject="M", shift_id="S-1",
                    workload="confidential-storehouse", deadline_beat=2,
                ))
            # New public customer whose compliant request only allows beat 3.
            sched.accept(seat.issue_job(
                order_id="C", applicant="m", subject="M", shift_id="S-1",
                workload="public-storehouse", requested_beat=3, earliest=False, accept_late=True, fixed_beat=3,
            ))
            return sched

        worlds = {False: build(False), True: build(True)}
        # Appointments are identical across worlds before any signing.
        self.assertEqual(
            worlds[False].public_status()["queue"], worlds[True].public_status()["queue"]
        )
        self.assertEqual(
            [r["promised_beat"] for r in worlds[False].public_queue()],
            [1, 3],
        )

        for sched in worlds.values():
            sched.run_beat(1)   # A really commits at beat 1
            sched.fail_beat(3, reason="beat-3 signing machine failed")  # same public incident
            sched.run_beat(2)
            sched.run_beat(3)

        # Public surface stays identical with or without confidential load.
        self.assertEqual(worlds[False].public_status(), worlds[True].public_status())

        for sched in worlds.values():
            report = sched.commitment_report()
            # A is already signed, so its explicit appointment still stands.
            redeemable = {r["order_id"] for r in report["still_redeemable"]}
            self.assertIn("A", redeemable)
            # C, allowed only at beat 3, was disrupted by the real incident.
            self.assertEqual([r["order_id"] for r in report["incident_reappointment"]], ["C"])
            # The first appointment is not rewritten as "only promised late".
            a = next(r for r in sched.public_queue() if r["order_id"] == "A")
            self.assertEqual(a["promised_beat"], 1)
            self.assertEqual(a["ticket"]["signed_beat"], 1)

        with_private = worlds[True]
        priv = with_private.commitment_report()["deferred_private"]
        # Only one of the two deadline-bound confidential jobs could be signed
        # before the end of beat 2 on a single machine; the other can only wait.
        self.assertEqual(len(priv), 1)
        self.assertEqual(priv[0]["order_id"], "Q2")
        # Q1 was actually signed by the machine before its deadline.
        signed_private = [r for r in with_private.confidential_records(staff=True) if r["ticket"]]
        self.assertEqual([r["order_id"] for r in signed_private], ["Q1"])
        self.assertEqual(signed_private[0]["signed_beat"], 2)

    def test_missed_public_can_be_reappointed_with_incident_receipt(self):
        seat = self.make_seat([authority(self.sealer, subject="M", shift="S-1", workload="public-storehouse", urgent=True)])
        sched = Scheduler(self.dir / "reappoint.json", shift_id="S-1", beats=4, machine_count=1, sealer=self.sealer)
        sched.accept(seat.issue_job(order_id="C", applicant="m", subject="M", shift_id="S-1",
                                    workload="public-storehouse", fixed_beat=2, earliest=False))
        sched.fail_beat(2)
        sched.run_beat(2)
        out = sched.reappoint_after_incident("C", incident_reason="beat-2 machine failure")
        self.assertEqual(out["new_beat"], 3)
        self.assertEqual(out["incident"]["previous_beat"], 2)
        self.assertIn("receipt", out["incident"])
        sched.run_beat(3)
        self.assertEqual(sched.public_ticket("C")["ticket"]["signed_beat"], 3)


if __name__ == "__main__":
    unittest.main()
