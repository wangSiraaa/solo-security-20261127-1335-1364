"""哈希链防篡改与跨重启一致性测试（含物理改文件）。"""
from __future__ import annotations

import json
from pathlib import Path

from rdlib.log import AppendLog, ChainBrokenError
from tests.helpers import RoundDeskTestCase, T_MID


class LogTamperTests(RoundDeskTestCase):
    strategy = "item"

    def test_modifying_an_old_event_breaks_chain(self) -> None:
        self.seal_three()
        self.office.deliver("ORD-MS-1")
        log_path = self.office_root / "events.log"
        lines = log_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["data"]["title"] = "被篡改的标题"
        lines[0] = json.dumps(record, ensure_ascii=False,
                              separators=(",", ":"))
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(ChainBrokenError):
            AppendLog(log_path).replay()

    def test_deleting_an_event_breaks_sequence(self) -> None:
        self.seal_three()
        self.office.deliver("ORD-MS-1")
        log_path = self.office_root / "events.log"
        lines = log_path.read_text(encoding="utf-8").splitlines()
        del lines[1]
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(ChainBrokenError):
            AppendLog(log_path).replay()

    def test_preview_log_tamper_is_independently_detected(self) -> None:
        self.seal_three()
        preview_path = self.office_root / "events-preview.log"
        lines = preview_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["data"]["manuscript_id"] = "FAKE"
        lines[0] = json.dumps(record, ensure_ascii=False,
                              separators=(",", ":"))
        preview_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(ChainBrokenError):
            AppendLog(preview_path).replay()

    def test_desk_log_tamper_is_detected_after_restart(self) -> None:
        self.seal_three()
        token = self.office.deliver("ORD-MS-1")
        self.desk.ingest(token, "早两件之一")
        log_path = self.desk_root / "desk-events.log"
        lines = log_path.read_text(encoding="utf-8").splitlines()
        record = json.loads(lines[0])
        record["data"]["label"] = "另属后轮"  # 试图改写归属标注
        lines[0] = json.dumps(record, ensure_ascii=False,
                              separators=(",", ":"))
        log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        with self.assertRaises(ChainBrokenError):
            self.reopen_desk()

    def test_append_after_restart_continues_chain_not_reuses_seq(self) -> None:
        self.seal_three()
        self.office.set_clock(T_MID)
        self.office.deliver("ORD-MS-1")
        restarted = self.reopen_office()
        size_before = restarted.formal.size
        restarted.deliver("ORD-MS-2")
        events = restarted.formal.replay()
        seqs = [e.seq for e in events]
        self.assertEqual(len(seqs), len(set(seqs)))
        self.assertEqual(restarted.formal.size, size_before + 1)
        # 新事件的 prev_hash 必须接上重开前的尾哈希。
        self.assertEqual(events[-1].prev_hash, events[-2].entry_hash)
