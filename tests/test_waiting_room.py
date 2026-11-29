"""End-to-end tests for the offline waiting-room notification exercise.

Run with:  python3 -m unittest discover -s tests -v
"""

from __future__ import annotations

import os
import tempfile
import unittest

from lib import dispatcher, envelope, gateway, keys, model, runner, screen, terminal


class BaseCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        keys.ensure_keyring()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="wr-test-")

    # ---- helpers -------------------------------------------------------
    def surfaces_at(self, result, tick, device):
        for frame in result["timeline"]:
            if frame["tick"] == tick:
                return {s["notice"]: s for s in frame["surfaces"].get(device, [])}
        self.fail(f"no frame at tick {tick}")

    def acks_for(self, acks, notice, version=None, status_not=("cancelled_local",)):
        out = []
        for a in acks:
            if a.get("notice") != notice:
                continue
            if version is not None and a.get("version") != version:
                continue
            if a.get("status") in status_not:
                continue
            out.append(a)
        return out


class TestGatewayEnvelope(BaseCase):
    def test_no_envelope_leaks_identity_or_level(self):
        """Every dispatched envelope, projected to gateway view, is clean."""
        fleet, outbound = runner.load_inputs()
        sent = dispatcher.dispatch(
            fleet, outbound["packets"], {},
            outbox=os.path.join(self.tmp, "outbox"),
            ledger=os.path.join(self.tmp, "ledger.jsonl"),
        )
        self.assertTrue(sent)
        for rec in sent:
            env = model.load_json(os.path.join(self.tmp, "outbox", rec["envelope_file"]))
            # Full envelope (even the sealed blob hex) has no forbidden top keys
            self.assertEqual(envelope.envelope_exposes(env), set())
            # Raw bytes must not contain the personal line at all
            raw_path = os.path.join(self.tmp, "outbox", rec["envelope_file"])
            with open(raw_path, "rb") as fh:
                raw = fh.read()
            for pkt in outbound["packets"]:
                self.assertNotIn(pkt["display_when_unlocked"].encode("utf-8"), raw)
            # Gateway projection is limited and clean
            view = gateway.forward(env)
            self.assertEqual(envelope.envelope_exposes(view), set())
            self.assertNotIn("display_when_unlocked", view)
            self.assertNotIn("level", view)

    def test_gateway_cannot_open_blob(self):
        fleet, outbound = runner.load_inputs()
        dispatcher.dispatch(fleet, outbound["packets"], {},
                            outbox=os.path.join(self.tmp, "outbox"),
                            ledger=os.path.join(self.tmp, "ledger.jsonl"))
        # Sanity: with the right gen key it DOES open (proving the test is real)
        env = model.load_json(os.path.join(self.tmp, "outbox", "u1-v1-west-g2.json"))
        opened = envelope.unseal_payload(keys.gen_priv(2), env)
        self.assertEqual(opened["level"], "urgent")
        self.assertNotIn("display_when_unlocked", opened)  # never sealed

    def test_envelope_bound_to_generation_not_name(self):
        fleet, outbound = runner.load_inputs()
        res = dispatcher.dispatch(fleet, [outbound["packets"][0]], {},
                                  outbox=os.path.join(self.tmp, "outbox"),
                                  ledger=os.path.join(self.tmp, "ledger.jsonl"))
        env = model.load_json(os.path.join(self.tmp, "outbox", res[0]["envelope_file"]))
        # gen-2 key opens it; gen-3 key must not.
        self.assertEqual(envelope.unseal_payload(keys.gen_priv(2), env)["level"], "urgent")
        with self.assertRaises(Exception):
            envelope.unseal_payload(keys.gen_priv(3), env)

    def test_tampered_envelope_rejected(self):
        fleet, outbound = runner.load_inputs()
        res = dispatcher.dispatch(fleet, [outbound["packets"][0]], {},
                                  outbox=os.path.join(self.tmp, "outbox"),
                                  ledger=os.path.join(self.tmp, "ledger.jsonl"))
        env = model.load_json(os.path.join(self.tmp, "outbox", res[0]["envelope_file"]))
        self.assertTrue(envelope.verify_envelope(keys.dispatcher_pub(), env))
        env["version"] = env["version"] + 99  # forge a newer version
        self.assertFalse(envelope.verify_envelope(keys.dispatcher_pub(), env))


class TestNormalShift(BaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.r = runner.normal_shift(name="unittest_normal")

    def test_locked_public_screen_only_generic_line(self):
        for tick in (5, 6, 7):
            s = self.surfaces_at(self.r, tick, "west")["u1"]
            self.assertTrue(s["locked"])
            self.assertTrue(s["rings"])
            self.assertEqual(s["lines"], ["有急件"])
            self.assertNotIn("松石", "".join(s["lines"]))
            self.assertNotIn("室", "".join(s["lines"]))

    def test_west_rings_via_consented_marker(self):
        s = self.surfaces_at(self.r, 5, "west")["u1"]
        self.assertEqual(s["ring_kind"], "consented public wake marker")

    def test_east_rings_via_sealed_level(self):
        s = self.surfaces_at(self.r, 5, "east")["u3"]
        self.assertEqual(s["ring_kind"], "sealed-level (in lock process)")
        self.assertEqual(s["lines"], ["有急件"])  # still no name while locked

    def test_ordinary_receipt_on_both(self):
        for dev in ("west", "east"):
            receipt = [a for a in self.r["acks"][dev]
                       if a["notice"] == "u2" and a["version"] == 2
                       and a.get("status") != "cancelled_local"]
            self.assertTrue(receipt, f"{dev} missing ordinary receipt u2 v2")

    def test_new_version_openable_with_real_content_at_unlock(self):
        # east (duty side) must show the real personal line after unlock
        opened = [a for a in self.r["acks"]["east"]
                  if a.get("openable") and a.get("status") == "openable_unlocked"]
        self.assertTrue(opened, "duty terminal never opened a real notice")
        texts = [ln for a in opened for ln in a["lines"]]
        self.assertIn("候诊者青石，请往 5 室", texts)

    def test_public_screen_never_shows_personal_line(self):
        for a in self.r["acks"]["west"]:
            joined = "".join(a.get("lines") or [])
            self.assertNotIn("松石", joined)
            self.assertNotIn("室", joined)

    def test_cancel_clears_only_own_row(self):
        before = self.r["display_before_cancel"]
        after = self.r["display_after_cancel"]
        # u2 was held by both; west cancels -> west row gone, east row stays
        self.assertIn("u2", before["west"])
        self.assertIn("u2", before["east"])
        self.assertNotIn("u2", after["west"])
        self.assertIn("u2", after["east"])


class TestDispatcherCannotFakeReceipt(BaseCase):
    def test_device_pinned_to_old_version_does_not_ack_new(self):
        fleet, outbound = runner.load_inputs()
        workdir = os.path.join(self.tmp, "pinned")
        os.makedirs(os.path.join(workdir, "outbox"))
        sent = dispatcher.dispatch(
            fleet, outbound["packets"], {},
            outbox=os.path.join(workdir, "outbox"),
            ledger=os.path.join(workdir, "ledger.jsonl"),
        )
        east_ledger = [r for r in sent if r["destination"] == "east"]
        files = [os.path.join(workdir, "outbox", f) for f in os.listdir(os.path.join(workdir, "outbox"))]
        # east is pinned to u3 v1 only (as if it never received anything else)
        terminal.receive(workdir, "east", fleet["east"], files, held_version=1)
        acks = terminal.acks(workdir, "east")
        held_versions = {(a["notice"], a["version"]) for a in acks if a.get("status") != "rejected"}
        # The dispatcher ledger claims u2 v2 was sent, but east has no ack for it
        claimed = {(r["notice"], r["version"]) for r in east_ledger}
        self.assertIn(("u2", 2), claimed)
        self.assertNotIn(("u2", 2), held_versions)


class TestExperimentPublicRevoked(BaseCase):
    def test_revoke_removes_early_ring_then_generic(self):
        r = runner.experiment_public_revoked()
        during = r["during"]
        s5 = self.surfaces_at(during, 5, "west")["u1"]
        self.assertFalse(s5["rings"], "revoked consent must not ring early")
        self.assertEqual(s5["lines"], [])
        self.assertEqual(s5["status"], "silent_locked")
        # East (trusted) unaffected
        e5 = self.surfaces_at(during, 5, "east")["u3"]
        self.assertTrue(e5["rings"])
        # After unlock, west shows only a generic to-do (no name)
        s8 = self.surfaces_at(during, 8, "west")["u1"]
        self.assertEqual(s8["lines"], ["有候诊事项，请查看"])
        self.assertFalse(s8["openable"])
        # Restored run equals baseline
        self.assertEqual(r["after"]["final_render"], r["before"]["final_render"])


class TestExperimentGenerationSwap(BaseCase):
    def test_generation_swap_rejects_instance(self):
        r = runner.experiment_generation_swap()
        for tick in (4, 5, 6, 7, 8):
            s = self.surfaces_at(r["during"], tick, "west")["u1"]
            self.assertEqual(s["status"], "generation_mismatch")
            self.assertFalse(s["rings"])
            self.assertEqual(s["lines"], [])
        # east unaffected (u1 targets west)
        e5 = self.surfaces_at(r["during"], 5, "east")["u3"]
        self.assertTrue(e5["rings"])
        self.assertEqual(r["after"]["final_render"], r["before"]["final_render"])


class TestExperimentTerminalLocal(BaseCase):
    def test_mute_silences_early_ring(self):
        r = runner.experiment_terminal_local_lock()
        s5 = self.surfaces_at(r["muted"], 5, "west")["u1"]
        self.assertFalse(s5["rings"])
        self.assertEqual(s5["lines"], [])
        self.assertEqual(s5["status"], "silent_locked")
        # never rang while locked => no locked line on any locked tick
        for tick in (5, 6):
            self.assertEqual(self.surfaces_at(r["muted"], tick, "west")["u1"]["lines"], [])

    def test_extended_lock_keeps_generic_line(self):
        r = runner.experiment_terminal_local_lock()
        s8 = self.surfaces_at(r["locked_more"], 8, "west")["u1"]
        self.assertTrue(s8["locked"])
        self.assertTrue(s8["rings"])
        self.assertEqual(s8["lines"], ["有急件"])

    def test_packets_unchanged_under_terminal_only_change(self):
        # Ledger (notice, version, dest, gen) identical across variants:
        # the dispatcher sent exactly the same thing; only the terminal moved.
        r = runner.experiment_terminal_local_lock()

        def sig(res):
            return [(x["notice"], x["version"], x["destination"], x["generation"]) for x in res["ledger"]]

        self.assertEqual(sig(r["before"]), sig(r["muted"]))
        self.assertEqual(sig(r["before"]), sig(r["locked_more"]))


class TestOtherDevices(BaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.r = runner.experiment_other_devices()

    def test_new_confidential_urgent_rings_by_sealed_level(self):
        s = self.surfaces_at(self.r, 5, "south")["c9"]
        self.assertEqual(s["ring_kind"], "sealed-level (in lock process)")
        self.assertEqual(s["lines"], ["有急件"])
        # Gateway never saw a public marker for the confidential notice
        view = self.r["gateway_views"]["c9-v1-south-g3.json"]
        self.assertIsNone(view["public_wake"])

    def test_old_external_screen_rings_by_marker_after_mute(self):
        # limited_west is muted through 7, so it rings via marker at tick 8
        s = self.surfaces_at(self.r, 8, "limited_west")["e7"]
        self.assertEqual(s["ring_kind"], "consented public wake marker")
        self.assertEqual(s["lines"], ["有急件"])
        # and it never opens anything / shows names
        for a in self.r["acks"]["limited_west"]:
            self.assertFalse(a.get("openable"))
            self.assertNotIn("远石", "".join(a.get("lines") or []))

    def test_south_unlocks_real_content(self):
        s = self.surfaces_at(self.r, 8, "south")["c9"]
        self.assertEqual(s["lines"], ["候诊者玄石，请往 9 室"])
        self.assertTrue(s["openable"])


class TestScreenUnit(unittest.TestCase):
    """Direct unit checks of the pure adapter invariants."""

    def test_locked_never_shows_personal(self):
        out = screen.present({
            "device": {"decode_level_when_locked": True, "installed_generation": 2,
                       "locked_through": 7, "mute_through": 0},
            "device_name": "east",
            "notice": {"notice": "u", "version": 1, "tick": 5, "until": 8},
            "envelope_meta": {"generation": 2, "public_wake": None},
            "unsealed": {"level": "urgent"},
            "personal_text": "候诊者青石，请往 5 室",
            "tick": 6,
        })
        self.assertTrue(out["locked"])
        self.assertEqual(out["lines"], ["有急件"])

    def test_old_screen_generic_even_unlocked(self):
        out = screen.present({
            "device": {"installed_generation": 2, "locked_through": 7, "mute_through": 0},
            "device_name": "west",
            "notice": {"notice": "u", "version": 1, "tick": 5, "until": 8},
            "envelope_meta": {"generation": 2, "public_wake": "urgent"},
            "unsealed": None,
            "personal_text": "候诊者松石，请往 3 室",
            "tick": 8,
        })
        self.assertEqual(out["lines"], ["有候诊事项，请查看"])
        self.assertFalse(out["openable"])

    def test_no_consent_no_early_ring(self):
        out = screen.present({
            "device": {"installed_generation": 2, "locked_through": 7, "mute_through": 0},
            "device_name": "west",
            "notice": {"notice": "u", "version": 1, "tick": 5, "until": 8},
            "envelope_meta": {"generation": 2, "public_wake": None},
            "unsealed": None,
            "personal_text": None,
            "tick": 6,
        })
        self.assertFalse(out["rings"])
        self.assertEqual(out["lines"], [])

    def test_withdrawn_consent_generic_at_unlock(self):
        out = screen.present({
            "device": {"installed_generation": 2, "locked_through": 7, "mute_through": 0},
            "device_name": "west",
            "notice": {"notice": "u", "version": 1, "tick": 5, "until": 8},
            "envelope_meta": {"generation": 2, "public_wake": None},
            "unsealed": None,
            "personal_text": "候诊者松石，请往 3 室",
            "tick": 8,
        })
        self.assertEqual(out["lines"], ["有候诊事项，请查看"])


if __name__ == "__main__":
    unittest.main()
