from __future__ import annotations

from pathlib import Path
from contextlib import redirect_stdout
import io
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from collation_room import (  # noqa: E402
    Archive,
    Codebook,
    ConflictDetected,
    Manual,
    evaluate_tape,
    find_shortest_conflict,
)
from collation_room.errors import FormatError  # noqa: E402
from collation_room.cli import main as cli_main  # noqa: E402

EXAMPLES = ROOT / "examples" / "collation"


def load(name: str, cls) -> object:
    import json

    return cls.from_dict(json.loads((EXAMPLES / name).read_text(encoding="utf-8")))


class CollationRoomTests(unittest.TestCase):
    def setUp(self) -> None:
        self.wide = load("wide_codebook.json", Codebook)
        self.narrow = load("narrow_codebook.json", Codebook)
        self.manual = load("season_manual.json", Manual)
        self.ppr_repair = load("season_manual_ppr_repair.json", Manual)
        self.ppr_store = load("season_manual_ppr_store.json", Manual)

    def test_sample_wide_plates_issue_expected_actions(self) -> None:
        stored = evaluate_tape("001", self.wide, self.manual)
        repaired = evaluate_tape("011", self.wide, self.manual)
        self.assertEqual(stored.decision, "issue")
        self.assertEqual(stored.actions, ["收存"])
        self.assertEqual(stored.accepted[0].symbols, ["Q", "R"])
        self.assertEqual(stored.accepted[0].segments, ["00", "1"])
        self.assertEqual(repaired.decision, "issue")
        self.assertEqual(repaired.actions, ["待修"])
        self.assertEqual(repaired.accepted[0].symbols, ["P", "R", "R"])

    def test_wide_manual_has_no_conflict_but_narrow_font_does(self) -> None:
        self.assertIsNone(find_shortest_conflict(self.wide, self.manual))
        witness = find_shortest_conflict(self.narrow, self.manual)
        self.assertIsNotNone(witness)
        self.assertEqual(witness.tape, "011")
        self.assertEqual({witness.first.action, witness.second.action}, {"收存", "待修"})
        combined = witness.first.segments + witness.second.segments
        self.assertEqual(sorted(combined), sorted(["01", "1", "0", "1", "1"]))
        self.assertEqual(
            sorted([witness.first.symbols, witness.second.symbols]),
            sorted([["Q", "R"], ["P", "R", "R"]]),
        )

    def test_wide_ppr_repair_conflicts_while_same_stamp_is_allowed(self) -> None:
        repair_witness = find_shortest_conflict(self.wide, self.ppr_repair)
        self.assertIsNotNone(repair_witness)
        self.assertEqual(repair_witness.tape, "001")
        self.assertEqual(
            sorted([repair_witness.first.action, repair_witness.second.action]),
            ["待修", "收存"],
        )

        same_stamp = evaluate_tape("001", self.wide, self.ppr_store)
        self.assertFalse(same_stamp.conflict)
        self.assertEqual(same_stamp.decision, "issue")
        self.assertEqual(same_stamp.actions, ["收存"])
        self.assertEqual(len(same_stamp.accepted), 2)
        self.assertIsNone(find_shortest_conflict(self.wide, self.ppr_store))

    def test_unspellable_and_unaccepted_tapes_are_returns(self) -> None:
        # 这份版单没有单位码，000 不能由 00/11 完整切出。
        no_unit = Codebook.from_mapping("no-unit", {"A": "00", "B": "11"})
        simple_manual = Manual.from_dict(
            {
                "name": "ab-manual",
                "start": "s",
                "finals": [{"state": "f", "action": "收存"}],
                "transitions": [{"from": "s", "symbol": "A", "to": "f"}],
            }
        )
        unspellable = evaluate_tape("000", no_unit, simple_manual)
        self.assertFalse(unspellable.spellable)
        self.assertEqual(unspellable.decision, "unspellable")
        self.assertEqual(unspellable.actions, [])

        # PP = 00 can be spelled, but this manual has no accepting path for it.
        no_accept = evaluate_tape("00", self.wide, self.manual)
        self.assertTrue(no_accept.spellable)
        self.assertEqual(no_accept.decision, "no_accepted_reading")
        self.assertEqual(no_accept.rejected[0].symbols, ["P", "P"])
        self.assertIsNone(no_accept.rejected[0].action)

    def test_cyclic_nfa_conflict_search_terminates_and_finds_shortest(self) -> None:
        codebook = Codebook.from_mapping("loop-font", {"A": "0", "B": "1"})
        manual = Manual.from_dict(
            {
                "name": "loop-manual",
                "start": "s",
                "finals": [
                    {"state": "x", "action": "X"},
                    {"state": "y", "action": "Y"},
                ],
                "transitions": [
                    {"from": "s", "symbol": "A", "to": ["s", "x"]},
                    {"from": "s", "symbol": "B", "to": "y"},
                    {"from": "x", "symbol": "A", "to": "s"},
                    {"from": "x", "symbol": "B", "to": ["x", "y"]},
                ],
            }
        )
        witness = find_shortest_conflict(codebook, manual)
        self.assertEqual(witness.tape, "01")
        self.assertEqual(
            sorted([witness.first.symbols, witness.second.symbols]),
            [["A", "B"], ["A", "B"]],
        )
        self.assertEqual({witness.first.action, witness.second.action}, {"X", "Y"})
        state_paths = [witness.first.states, witness.second.states]
        self.assertIn(["s", "x", "x"], state_paths)
        self.assertTrue(any(path[-1] == "y" for path in state_paths))
        self.assertTrue(witness.first.segments == witness.second.segments == ["0", "1"])

    def test_deterministic_manual_enumerates_each_segmentation(self) -> None:
        result = evaluate_tape("00", self.wide, self.ppr_store)
        # Q 与 PP 两种分字都存在；本手册均不接受 00，但都必须列给柜员复核。
        self.assertEqual(sorted(item.symbols for item in result.rejected), [["P", "P"], ["Q"]])

    def test_archive_activation_holds_conflict_and_rechecks_receipt_by_original_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Archive(tmp)
            record = archive.activate_cabinet("c-wide", self.wide, self.manual)
            self.assertEqual(record.status, "active")

            with self.assertRaises(ConflictDetected):
                archive.activate_cabinet("c-narrow", self.narrow, self.manual)
            held = archive.activate_cabinet("c-narrow", self.narrow, self.manual, allow_conflict=True)
            self.assertEqual(held.status, "conflict_held")

            result = evaluate_tape("011", self.wide, self.manual)
            receipt = archive.issue_receipt("c-wide", result, receipt_id="rcpt_fixed")
            self.assertEqual(receipt.action, "待修")
            rechecked = archive.recheck_receipt("rcpt_fixed")
            self.assertTrue(rechecked["same_decision"])
            self.assertTrue(rechecked["same_actions"])

            # A second process using the same files sees the same content hashes.
            reopened = Archive(tmp)
            self.assertEqual(reopened.get_receipt("rcpt_fixed").codebook_hash, record.codebook_hash)
            with self.assertRaises(Exception):
                reopened.get_cabinet("../escape")

    def test_content_hash_ignores_json_key_order(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Archive(tmp)
            first = archive.put_codebook(Codebook.from_mapping("same", {"A": "0", "B": "1"}))
            second = archive.put_codebook(Codebook.from_dict({"plates": {"B": "1", "A": "0"}, "name": "same"}))
            self.assertEqual(first["hash"], second["hash"])
            self.assertEqual(archive.list_codebooks(), [first])

    def test_reject_empty_codeword_and_duplicate_final_action(self) -> None:
        with self.assertRaises(FormatError):
            Codebook.from_mapping("bad", {"A": ""})
        with self.assertRaises(FormatError):
            Manual.from_dict(
                {
                    "name": "bad-manual",
                    "start": "s",
                    "finals": [
                        {"state": "f", "action": "一"},
                        {"state": "f", "action": "二"},
                    ],
                    "transitions": [],
                }
            )
        with self.assertRaises(FormatError):
            Manual.from_dict(
                {
                    "name": "unknown-final",
                    "start": "s",
                    "finals": [{"state": "ghost", "action": "收存"}],
                    "transitions": [],
                }
            )

    def test_bit_aliases_and_spell(self) -> None:
        codebook = Codebook.from_dict(
            {"name": "aliases", "plates": {"白": "白", "黑": "■", "双白": "□."}}
        )
        self.assertEqual(codebook.plates, {"双白": "00", "白": "0", "黑": "1"})
        self.assertEqual(codebook.spell(["双白", "黑"]), "001")

    def test_empty_tape_and_duplicate_codeword_paths(self) -> None:
        codebook = Codebook.from_mapping("dup", {"A": "0", "B": "0"})
        manual = Manual.from_dict(
            {
                "name": "dup-manual",
                "start": "s",
                "finals": [{"state": "f", "action": "收存"}],
                "transitions": [
                    {"from": "s", "symbol": "A", "to": "f"},
                    {"from": "s", "symbol": "B", "to": "f"},
                ],
            }
        )
        self.assertEqual(codebook.duplicate_codewords, ["A=B=0"])
        one_bit = evaluate_tape("0", codebook, manual)
        self.assertEqual(one_bit.decision, "issue")
        self.assertEqual(sorted(item.symbols for item in one_bit.accepted), [["A"], ["B"]])
        self.assertEqual(one_bit.actions, ["收存"])

        empty = evaluate_tape("", codebook, manual)
        self.assertTrue(empty.spellable)
        self.assertEqual(empty.decision, "no_accepted_reading")
        self.assertEqual(empty.rejected[0].symbols, [])
        self.assertEqual(empty.rejected[0].states, ["s"])

    def test_cli_activation_verify_and_held_cabinet(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = str(Path(tmp) / "store")

            def run_cli(*arguments: str) -> int:
                with redirect_stdout(io.StringIO()):
                    return cli_main(["--store", store, *arguments])

            self.assertEqual(
                run_cli(
                    "activate",
                    "wide",
                    "--codebook",
                    str(EXAMPLES / "wide_codebook.json"),
                    "--manual",
                    str(EXAMPLES / "season_manual.json"),
                ),
                0,
            )
            self.assertEqual(run_cli("--format", "text", "verify", "wide", "001", "--issue"), 0)
            self.assertEqual(
                run_cli(
                    "activate",
                    "narrow",
                    "--codebook",
                    str(EXAMPLES / "narrow_codebook.json"),
                    "--manual",
                    str(EXAMPLES / "season_manual.json"),
                    "--allow-conflict",
                ),
                0,
            )
            self.assertEqual(
                run_cli(
                    "check",
                    "--codebook",
                    str(EXAMPLES / "narrow_codebook.json"),
                    "--manual",
                    str(EXAMPLES / "season_manual.json"),
                ),
                2,
            )
            self.assertEqual(run_cli("list-cabinets"), 0)

    def test_dictionary_manual_transition_format(self) -> None:
        manual = Manual.from_dict(
            {
                "name": "dict-format",
                "start": "s",
                "finals": {"f": "收存"},
                "transitions": {"s": {"A": ["f"]}},
            }
        )
        self.assertEqual(manual.transitions[("s", "A")], frozenset({"f"}))
        self.assertEqual(manual.finals, {"f": "收存"})

    def test_duplicate_codeword_can_create_manual_conflict(self) -> None:
        codebook = Codebook.from_mapping("dup-conflict", {"A": "0", "B": "0"})
        manual = Manual.from_dict(
            {
                "name": "dup-conflict-manual",
                "start": "s",
                "finals": [
                    {"state": "x", "action": "X"},
                    {"state": "y", "action": "Y"},
                ],
                "transitions": [
                    {"from": "s", "symbol": "A", "to": "x"},
                    {"from": "s", "symbol": "B", "to": "y"},
                ],
            }
        )
        witness = find_shortest_conflict(codebook, manual)
        self.assertEqual(witness.tape, "0")
        self.assertEqual(sorted([witness.first.symbols, witness.second.symbols]), [["A"], ["B"]])
        self.assertEqual({witness.first.action, witness.second.action}, {"X", "Y"})

    def test_path_enumeration_cap_is_enforced(self) -> None:
        codebook = Codebook.from_mapping("branching", {"A": "0"})
        manual = Manual.from_dict(
            {
                "name": "branching-manual",
                "start": "s",
                "finals": [{"state": "f", "action": "收存"}],
                "transitions": [{"from": "s", "symbol": "A", "to": ["f", "d"]}],
            }
        )
        with self.assertRaises(ValueError):
            evaluate_tape("0", codebook, manual, max_paths=1)

    def test_nfa_multiple_state_paths_are_all_replayable(self) -> None:
        codebook = Codebook.from_mapping("nfa-font", {"A": "0"})
        manual = Manual.from_dict(
            {
                "name": "nfa-manual",
                "start": "s",
                "finals": [{"state": "f", "action": "收存"}],
                "transitions": [{"from": "s", "symbol": "A", "to": ["f", "dead"]}],
            }
        )
        result = evaluate_tape("0", codebook, manual)
        self.assertEqual(result.actions, ["收存"])
        self.assertEqual([item.states for item in result.accepted], [["s", "f"]])
        self.assertEqual([item.states for item in result.rejected], [["s", "dead"]])


if __name__ == "__main__":
    unittest.main()
