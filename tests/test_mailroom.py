"""纸质班签投送子系统测试。

覆盖题目要点：
- 字符格折/遮/透窗：站外只能读到地址行，私码在任何允许偏移下都不得露出；
- 双行相同地址保护一格偏移；私码紧挨地址的危险卡必须拒封并留住未用信封；
- 目录换代 D7->D8 后旧 D7 卡不得继续投递；恢复 D7 后邮站锁单仍拒收且不报已投；
- 预印密封封按岗冻结，未预印该岗的库存不能发本单；
- 已暴露给邮站的内容不会被事后重封抹去；
- 正式交件通过独立进程的 CLI 从磁盘读回（两席脱离制单进程）。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from duty_tape.mailroom import Mailroom
from duty_tape.mailroom.cardmaker import CardRequest
from duty_tape.mailroom.envelopes import (
    DELIVERED,
    REFUSED,
    REGISTERED,
    REJECTED,
    SEALED,
    PREPRINTED,
    WINDOW,
)
from duty_tape.mailroom.grid import (
    ADDRESS,
    SECRET,
    FoldedWindow,
    check_all_offsets,
    display_width,
    read_window,
    render_exterior,
    safety_report,
    wrap_text,
)
from duty_tape.protocol import (
    artifact_records,
    build_artifact,
    dependency_pin,
    seal_artifact,
)
from duty_tape.receiver import RecoveryTerminal
from duty_tape.sealer import TestSealer

CONTACTS = """person_id,name,abbr
p1,Lin Zhao,LZ
p2,Chen An,CA
p3,Wang Yi,WY
p4,Zhou Ning,ZN
p5,Bartholomew Henderson-Wentworth,BH
"""

LOCKERS = """locker_id,locker_number
L1,A-101
L2,B-207
"""

# p2(Chen An) -> L2 -> B-207 -> D7；p4 -> L1 -> A-101 -> D8
DUTY = """date,shift,person_id,locker_id
2026-11-29,day,p2,L2
2026-11-29,night,p4,L1
2026-11-29,late,p5,L2
"""

ROOT = Path(__file__).resolve().parents[1]


class TempCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()

    def tearDown(self) -> None:
        self._tempdir.cleanup()


class GridGeometryTests(TempCase):
    def test_width_and_wrapping_change_layout(self) -> None:
        self.assertEqual(display_width("POST D7"), 7)
        self.assertEqual(display_width("柜号"), 4)
        long_name = "NAME Bartholomew Henderson-Wentworth"
        parts = wrap_text(long_name, 12)
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(display_width(p) <= 12 for p in parts))

    def _grid(self, duplicate: bool, tight: bool):
        room = _room(self)
        req = CardRequest(
            person="Chen An", date="2026-11-29", secret="Z9",
            duplicate_address=duplicate, tight=tight,
        )
        doc = room.make_and_save_card(req)
        return [(r["kind"], r["text"]) for r in doc["grid"]], doc

    def test_double_address_survives_every_offset_and_never_shows_secret(self) -> None:
        grid, doc = self._grid(duplicate=True, tight=False)
        first_address = next(i for i, (k, _) in enumerate(grid) if k == ADDRESS)
        folded = FoldedWindow(fold_row=first_address)
        report = safety_report(grid, folded)
        self.assertTrue(report["sealable"], report)
        for check in report["checks"]:
            self.assertTrue(check["enough_address"])
            self.assertFalse(check["secret_exposed"])
            self.assertTrue(all("SECRET" not in t for t in check["visible_text"]))
        # 基准偏移下站外只读到 D7 地址，且两行相同。
        nominal = read_window(grid, folded, 0)
        self.assertEqual({v["text"] for v in nominal}, {"POST D7"})

    def test_tight_card_is_refused_because_offset_reveals_secret(self) -> None:
        grid, doc = self._grid(duplicate=False, tight=True)
        first_address = next(i for i, (k, _) in enumerate(grid) if k == ADDRESS)
        folded = FoldedWindow(fold_row=first_address)
        report = safety_report(grid, folded)
        self.assertFalse(report["sealable"])
        failing = [c for c in report["checks"] if not c["safe"]]
        self.assertTrue(any(c["secret_exposed"] for c in failing))
        # 真实渲染：+1 偏移时窗口里确实出现 SECRET 字样。
        rendered_plus = render_exterior(grid, folded, 1)
        self.assertIn("SECRET", rendered_plus)

    def test_window_only_masks_outside_rectangle(self) -> None:
        grid, _ = self._grid(duplicate=True, tight=False)
        folded = FoldedWindow(fold_row=next(i for i, (k, _) in enumerate(grid) if k == ADDRESS))
        outside = render_exterior(grid, folded, 0)
        # 私码行落在窗口外，渲染为遮盖阴影，站外读不到。
        secret_row = next(i for i, (k, _) in enumerate(grid) if k == SECRET)
        self.assertNotIn("Z9", [v["text"] for v in read_window(grid, folded, 0)])
        self.assertIn("░", outside)
        self.assertEqual(secret_row > max(folded.visible_rows(0)), True)


def _feed_mounted(tape_root: Path) -> None:
    sealer = TestSealer()
    now = "2026-11-29T08:00:00+00:00"
    contacts = build_artifact(batch="B-1", kind="contacts", generation=1,
                              body=CONTACTS, issued_at=now)
    lockers = build_artifact(batch="B-1", kind="lockers", generation=1,
                             body=LOCKERS, issued_at=now)
    duty = build_artifact(batch="B-1", kind="duty", generation=1,
                          body=DUTY, issued_at=now,
                          dependencies=[dependency_pin(lockers)])
    for art in (contacts, lockers, duty):
        seal_artifact(art, sealer)
    term = RecoveryTerminal(tape_root, sealer=sealer)
    for art in (contacts, lockers, duty):
        blob = "".join(json.dumps(r, sort_keys=True) + "\n" for r in artifact_records(art))
        result = term.feed_bytes(blob.encode("utf-8"))
        assert not result["rejected"], result["rejected"]
    term.activate(reason="mount for mailroom tests")


def _room(testcase: unittest.TestCase) -> Mailroom:
    mail_root = Path(testcase._tempdir.name) / "mail"
    tape_root = Path(testcase._tempdir.name) / "tape"
    _feed_mounted(tape_root)
    room = Mailroom(mail_root, tape_root)
    room.activate_post("D7", "opening of duty day")
    room.intake_window(4)
    return room


class EndToEndMailroomTests(TempCase):

    def test_s1_normal_d7_card_seals_registers_and_delivers_with_z9_inside(self) -> None:
        room = _room(self)
        doc = room.make_and_save_card(
            CardRequest(person="Chen An", date="2026-11-29", secret="Z9",
                        duplicate_address=True)
        )
        self.assertEqual(doc["post"], "D7")
        self.assertEqual(doc["locker"], "B-207")
        piece = room.seal(doc["card_id"], route=WINDOW)
        self.assertEqual(piece["status"], SEALED)
        # 实封外应只读 D7，绝无 Z9。
        self.assertEqual(piece["exterior_reads"], ["POST D7", "POST D7"])
        self.assertTrue(all(k == ADDRESS for k in piece["exterior_kinds"]))
        registered = room.register(piece["piece_id"])
        self.assertEqual(registered["status"], REGISTERED)
        self.assertTrue(registered["registration"].startswith("RG-"))
        delivered = room.receive(piece["piece_id"])
        self.assertEqual(delivered["status"], DELIVERED)
        # 收件岗在内读到 Z9 与原查询柜号。
        payload = delivered["received_payload"]
        self.assertEqual(payload["secret"], "Z9")
        self.assertEqual(payload["locker"], "B-207")
        self.assertEqual(payload["person"], "Chen An")
        self.assertTrue(room.store.verify_journal()["valid"])

    def test_s2_catalog_switch_to_d8_rejects_stale_d7_card_then_restore(self) -> None:
        room = _room(self)
        d7_doc = room.make_and_save_card(
            CardRequest(person="Chen An", date="2026-11-29", secret="Z9",
                        duplicate_address=True)
        )
        # 换代到 D8：只改启用目录的当班目标。
        room.activate_post("D8", "temporary reassignment")
        self.assertEqual(room.current_post(), "D8")
        # 旧 D7 工作卡不得继续按 D7 投递：签封直接拒封。
        stale = room.seal(d7_doc["card_id"], route=WINDOW)
        self.assertEqual(stale["status"], REFUSED)
        self.assertIn("D8", stale["refusal"])
        # 同期 D8 人员(p4 -> A-101)的新卡可以正常走。
        d8_doc = room.make_and_save_card(
            CardRequest(person="Zhou Ning", date="2026-11-29", secret="Z9",
                        duplicate_address=True)
        )
        self.assertEqual(d8_doc["post"], "D8")
        d8_piece = room.seal(d8_doc["card_id"], route=WINDOW)
        self.assertEqual(d8_piece["status"], SEALED)
        # 恢复 D7：换代链完整，D7 卡又可制发。
        room.activate_post("D7", "restore normal duty")
        history = room.catalog.verify_history()
        self.assertTrue(history["valid"])
        self.assertEqual(history["generations"], 3)
        fresh = room.make_and_save_card(
            CardRequest(person="Chen An", date="2026-11-29", secret="Z9",
                        duplicate_address=True)
        )
        self.assertEqual(room.seal(fresh["card_id"], route=WINDOW)["status"], SEALED)

    def test_s3_locked_d7_code_is_rejected_even_when_perfectly_sealed(self) -> None:
        room = _room(self)
        room.lock_post("D7", "mail station lockout")
        doc = room.make_and_save_card(
            CardRequest(person="Chen An", date="2026-11-29", secret="Z9",
                        duplicate_address=True)
        )
        piece = room.seal(doc["card_id"], route=WINDOW)
        self.assertEqual(piece["status"], SEALED)  # 密封本身合格
        outcome = room.register(piece["piece_id"])
        self.assertEqual(outcome["status"], REJECTED)
        self.assertNotIn("registration", outcome)  # 合格件也不得报已投
        # 拒收件不能被收件岗拆封。
        with self.assertRaises(RuntimeError):
            room.receive(piece["piece_id"])
        events = room.store.history({"mail_rejected", "mail_registered"})
        self.assertEqual([e["type"] for e in events], ["mail_rejected"])
        self.assertFalse(events[0]["registered"])

    def test_s4a_preprinted_envelopes_are_frozen_per_post(self) -> None:
        room = _room(self)
        # 库存里只剩 D7 预印封，现场受理临时 D8。
        room.intake_preprinted("D7", 2)
        room.activate_post("D8", "temporary D8 acceptance")
        doc = room.make_and_save_card(
            CardRequest(person="Zhou Ning", date="2026-11-29", secret="Z9")
        )
        # 预印路线：没有 D8 预印封，拒封；D7 预印封不能换岗。
        refused = room.seal(doc["card_id"], route=PREPRINTED)
        self.assertEqual(refused["status"], REFUSED)
        self.assertIn("预印", refused["refusal"])
        bound = [e for e in room.store.list_envelopes() if e["kind"] == PREPRINTED]
        self.assertTrue(all(e["bound_post"] == "D7" and e["status"] == "bound" for e in bound))
        # 选定的窗口路线有通用封，临时换岗照样能发；仍须双行地址保护偏移。
        d8_window_doc = room.make_and_save_card(
            CardRequest(person="Zhou Ning", date="2026-11-29", secret="Z9",
                        duplicate_address=True)
        )
        window_piece = room.seal(d8_window_doc["card_id"], route=WINDOW)
        self.assertEqual(window_piece["status"], SEALED)
        self.assertEqual(window_piece["exterior_reads"], ["POST D8", "POST D8"])

    def test_s4b_tight_d7_card_is_refused_and_unused_envelope_is_kept(self) -> None:
        room = _room(self)
        before = len(room.stock()["window_free"])
        doc = room.make_and_save_card(
            CardRequest(person="Chen An", date="2026-11-29", secret="Z9", tight=True)
        )
        piece = room.seal(doc["card_id"], route=WINDOW)
        self.assertEqual(piece["status"], REFUSED)
        self.assertIn("私码", piece["refusal"])
        # 未用信封被留住（held），没有被消耗成 used。
        stock = room.stock()
        self.assertEqual(len(stock["held_unused"]), 1)
        self.assertEqual(len(stock["used"]), 0)
        self.assertEqual(len(stock["window_free"]), before - 1)
        held = room.store.load_envelope(stock["held_unused"][0])
        self.assertNotIn("used_by_piece", held)

    def test_exposure_survives_reseal_and_journal_is_append_only(self) -> None:
        room = _room(self)
        result = room.expose_and_reseal("PC-LEGACY", ["SECRET Z9"], "window mis-fold")
        self.assertTrue(result["exposure_kept"])
        types = [e["type"] for e in result["events"]]
        self.assertEqual(types, ["secret_exposed", "resealed_after_exposure"])
        # 重放/再次重封不会删除第一条暴露事件。
        room.expose_and_reseal("PC-LEGACY", ["SECRET Z9"], "second note")
        exposed = room.store.history({"secret_exposed"})
        self.assertEqual(len(exposed), 2)
        self.assertTrue(all(e["erased"] is False for e in exposed))
        self.assertTrue(room.store.verify_journal()["valid"])

    def test_long_name_wraps_and_still_seals_safely(self) -> None:
        room = _room(self)
        doc = room.make_and_save_card(
            CardRequest(person="Bartholomew Henderson-Wentworth",
                        date="2026-11-29", secret="Z9", duplicate_address=True)
        )
        header_lines = [r for r in doc["grid"] if r["kind"] == "header"]
        self.assertGreaterEqual(len(header_lines), 2)  # 姓名确实折成多行
        piece = room.seal(doc["card_id"], route=WINDOW)
        self.assertEqual(piece["status"], SEALED)
        self.assertEqual(piece["exterior_reads"], ["POST D7", "POST D7"])


class CrossProcessCliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tempdir = tempfile.TemporaryDirectory()
        self.mail_root = Path(self._tempdir.name) / "mail"
        self.tape_root = Path(self._tempdir.name) / "tape"
        _feed_mounted(self.tape_root)

    def tearDown(self) -> None:
        self._tempdir.cleanup()

    def _run(self, *args: str) -> subprocess.CompletedProcess:
        cmd = [sys.executable, str(ROOT / "duty-mail"),
               "--mail-root", str(self.mail_root),
               "--tape-root", str(self.tape_root), *args]
        return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)

    def test_full_flow_across_separate_processes(self) -> None:
        def ok(cp: subprocess.CompletedProcess) -> dict:
            self.assertEqual(cp.returncode, 0, cp.stderr)
            return json.loads(cp.stdout)

        ok(self._run("activate-post", "--post", "D7", "--reason", "open"))
        ok(self._run("intake", "--kind", WINDOW, "--count", "2"))
        made = ok(self._run(
            "make-card", "--person", "Chen An", "--date", "2026-11-29",
            "--secret", "Z9", "--duplicate-address"))
        card_id = made["card_id"]
        # 预览在制单进程可见；下面的签封/登记/签收全部是新进程从磁盘读回。
        preview = ok(self._run("preview", "--card-id", card_id))
        self.assertIn("POST D7", preview["exterior_by_offset"]["0"])

        seal_cp = self._run("seal", "--card-id", card_id, "--route", WINDOW)
        sealed = ok(seal_cp)
        piece_id = sealed["piece_id"]
        self.assertEqual(sealed["exterior_reads"], ["POST D7", "POST D7"])

        registered = ok(self._run("register", "--piece-id", piece_id))
        self.assertEqual(registered["status"], "registered")
        delivered = ok(self._run("receive", "--piece-id", piece_id))
        self.assertEqual(delivered["status"], "delivered")
        self.assertEqual(delivered["received_payload"]["secret"], "Z9")

        journal = ok(self._run("journal"))
        self.assertTrue(journal["verify"]["valid"])
        event_types = {e["type"] for e in journal["events"]}
        self.assertIn("piece_sealed", event_types)
        self.assertIn("received_signed", event_types)

    def test_cli_refuses_tight_card_with_nonzero_exit_and_keeps_envelope(self) -> None:
        def silent_ok(*args: str) -> dict:
            cp = self._run(*args)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            return json.loads(cp.stdout)

        silent_ok("activate-post", "--post", "D7")
        silent_ok("intake", "--kind", WINDOW)
        made = silent_ok("make-card", "--person", "Chen An", "--date", "2026-11-29",
                         "--secret", "Z9", "--tight")
        seal_cp = self._run("seal", "--card-id", made["card_id"])
        self.assertEqual(seal_cp.returncode, 2)
        refused = json.loads(seal_cp.stdout)
        self.assertEqual(refused["status"], "refused")
        stock = silent_ok("stock")
        self.assertEqual(len(stock["held_unused"]), 1)
        self.assertEqual(stock["used"], [])


if __name__ == "__main__":
    unittest.main()
