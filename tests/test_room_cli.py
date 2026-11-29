from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

WORKSPACE = Path(__file__).resolve().parents[1]

A_OLD = """person_id,name,abbr
p4,Zhou Ning,ZN-OLD
p6,Old Hand,OH
"""
A_URGENT = """person_id,name,abbr
p4,Zhou Ning,ZN
"""
B_OLD = """person_id,name,abbr
q1,Qin Hao,QH-OLD
q2,Ru Lan,RL
"""
B_ORD = """person_id,name,abbr
q1,Qin Hao,QH
"""


class SharedRoomCliNarrativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory()
        self.dir = Path(self._td.name)
        self.root = self.dir / "rx"
        self.cli = [sys.executable, "-m", "duty_tape", "--root", str(self.root)]

    def tearDown(self) -> None:
        self._td.cleanup()

    def cli_run(self, *args, expect=0):
        proc = subprocess.run(
            self.cli + list(args),
            cwd=WORKSPACE,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
        if proc.stdout.strip():
            return json.loads(proc.stdout)
        return None

    def issue(self, batch: str, csv_text: str, gen: int) -> str:
        csv_path = self.dir / f"{batch}.csv"
        csv_path.write_text(csv_text, encoding="utf-8")
        tape = self.dir / f"{batch}.jsonl"
        # Each issue uses its own throwaway terminal root.
        subprocess.run(
            [
                sys.executable, "-m", "duty_tape",
                "--root", str(self.dir / f"issuer-{batch}"),
                "issue", "--batch", batch,
                "--contacts", f"{csv_path}:{gen}",
                "--out", str(tape),
            ],
            cwd=WORKSPACE, check=True, capture_output=True,
        )
        return str(tape)

    def test_end_to_end(self):
        a_old = self.issue("B-A-OLD", A_OLD, 1)
        a_urg = self.issue("B-A-URG", A_URGENT, 4)
        b_old = self.issue("B-B-OLD", B_OLD, 1)
        b_ord = self.issue("B-B-ORD", B_ORD, 3)

        # --- Round 1: 4-slot shared disk --------------------------------
        self.cli_run("room", "configure", "--slots", "4", "--hold-seconds", "3600")
        self.cli_run("room", "seed", "--tenant", "A", "--tape", a_old)
        self.cli_run("room", "seed", "--tenant", "B", "--tape", b_old)

        g = self.cli_run(
            "room", "guarantee", "--tenant", "A", "--slots", "2",
            "--work-order", "a-urgent", "--tape", a_urg,
        )
        self.assertEqual(g["commitments"]["committed"], 2)

        # B's ordinary volume gets one line with a valid retention hold.
        b1 = self.cli_run(
            "room", "deliver", "--tenant", "B", "--work-order", "b-ord",
            "--tape", b_ord, "--count", "1",
        )
        self.assertTrue(b1["admitted"][0]["accepted"])
        self.assertEqual(b1["received_lines"], 1)
        self.assertIsNotNone(b1["hold_until"])

        # Another process reads occupancy + next resumable + deadline.
        status = self.cli_run("room", "status", "--tenant", "B")
        self.assertEqual(status["used_slots"], 1)
        detail = status["tenants"][0]["orders_detail"][0]
        self.assertEqual(detail["next_resume_index"], 1)
        self.assertEqual(detail["hold_until"], b1["hold_until"])

        # A's urgent contacts table is delivered through the original seal.
        a_full = self.cli_run(
            "room", "deliver", "--tenant", "A", "--work-order", "a-urgent",
            "--tape", a_urg,
        )
        self.assertTrue(a_full["complete"])
        self.assertTrue(a_full["mounted"])
        abbr = self.cli_run("room", "abbreviation", "--tenant", "A", "Zhou Ning")
        self.assertEqual(abbr["abbreviation"], "ZN")

        # Duplicate re-send does not cost another slot.
        used_before = self.cli_run("room", "status")["used_slots"]
        dupe = self.cli_run(
            "room", "deliver", "--tenant", "B", "--work-order", "b-ord",
            "--tape", b_ord, "--index", "0",
        )
        self.assertTrue(dupe["admitted"][0]["duplicate"])
        self.assertEqual(self.cli_run("room", "status")["used_slots"], used_before)

        # Withdraw only A's receipt: staged lines remain, query falls back.
        self.cli_run("room", "withdraw", "--tenant", "A", "--tape", a_urg)
        self.assertEqual(
            self.cli_run("room", "abbreviation", "--tenant", "A", "Zhou Ning")["abbreviation"],
            "ZN-OLD",
        )
        held = self.cli_run("room", "order", "--tenant", "A", "--work-order", "a-urgent")
        self.assertEqual(held["received_lines"], 2)

        # Restore the receipt: A reads the new abbreviation again.
        self.cli_run("room", "restore", "--tenant", "A", "--work-order", "a-urgent")
        self.assertEqual(
            self.cli_run("room", "abbreviation", "--tenant", "A", "Zhou Ning")["abbreviation"],
            "ZN",
        )

        # --- Round 2: only the disk changes, to 2 slots -----------------
        root2 = self.dir / "rx2"
        cli2 = [sys.executable, "-m", "duty_tape", "--root", str(root2)]

        def run2(*args, expect=0):
            proc = subprocess.run(
                cli2 + list(args), cwd=WORKSPACE, text=True,
                capture_output=True, check=False,
            )
            self.assertEqual(proc.returncode, expect, proc.stderr + proc.stdout)
            return json.loads(proc.stdout) if proc.stdout.strip() else None

        run2("room", "configure", "--slots", "2", "--hold-seconds", "3600")
        run2("room", "seed", "--tenant", "A", "--tape", a_old)
        run2("room", "seed", "--tenant", "B", "--tape", b_old)
        b1 = run2(
            "room", "deliver", "--tenant", "B", "--work-order", "b-ord",
            "--tape", b_ord, "--count", "1", "--hold", "non-returnable",
        )
        self.assertEqual(b1["hold_kind"], "non-returnable")

        # A fresh 2-slot guarantee cannot coexist with B's preserved line.
        refused = run2(
            "room", "guarantee", "--tenant", "A", "--slots", "2",
            "--work-order", "a-urgent", "--tape", a_urg, expect=1,
        )
        self.assertIn("shared staging disk", refused["error"])

        # B finishes through the normal resumption entry and mounts.
        resume = run2("room", "resume", "--tenant", "B", "--work-order", "b-ord", "--tape", b_ord)
        self.assertEqual(resume["next_resume_index"], 1)
        done = run2("room", "deliver", "--tenant", "B", "--work-order", "b-ord", "--tape", b_ord)
        self.assertTrue(done["complete"])
        self.assertTrue(done["mounted"])
        self.assertEqual(
            run2("room", "abbreviation", "--tenant", "B", "Qin Hao")["abbreviation"], "QH"
        )
        self.assertEqual(run2("room", "status")["used_slots"], 2)


if __name__ == "__main__":
    unittest.main()
