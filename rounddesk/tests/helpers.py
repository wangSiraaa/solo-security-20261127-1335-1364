"""共享测试夹具：在临时目录搭建发布处与公告席。"""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from rdlib.desk import AnnouncementDesk
from rdlib.office import PublishingOffice

# 约定时段（相对零点的秒偏移），所有场景都落在 day0 的窗内。
OFFICE_START, OFFICE_LEN = 4000, 10000   # 截止 14000
DESK_START, DESK_LEN = 5000, 12000       # 截止 17000
T_EARLY, T_MID, T_LATE = 6000, 9000, 12000
T_AFTER_CUTOFF = 15000


class RoundDeskTestCase(unittest.TestCase):
    strategy: str = "item"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="rounddesk-"))
        self.office_root = self.tmp / "office"
        self.desk_root = self.tmp / "desk"
        self.office = PublishingOffice.initialize(
            self.office_root, location="office-A",
            strategy=self.strategy,
            window_start=OFFICE_START, window_length=OFFICE_LEN,
            key_id="office-key-1", now=T_EARLY)
        self.desk = AnnouncementDesk.initialize(
            self.desk_root, location="desk-N",
            key_id="desk-key-1",
            window_start=DESK_START, window_length=DESK_LEN,
            trusted_offices={"office-key-1":
                             self.office_root / "verify.key"},
            now=T_EARLY)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ----------------------------- 场景装配 ------------------------------ #
    def seal_three(self) -> dict[str, dict]:
        """一轮内分时到达的三件稿；默认只批准前两件。"""
        specs = [
            ("MS-1", "晨稿", "早两件之一"),
            ("MS-2", "午稿", "早两件之二"),
            ("MS-3", "夜稿", "第三件，仍带待批预览"),
        ]
        items = {}
        for i, (mid, title, body) in enumerate(specs):
            self.office.set_clock(T_EARLY + i * 100)
            self.office.seal_manuscript(mid, title, "v1", body)
            self.office.prepare_order(f"ORD-{mid}", mid,
                                      f"loc-{mid.lower().replace('-', '')}",
                                      "hold")
            items[mid] = {"title": title, "body": body}
        self.office.set_clock(T_MID)
        self.office.grant_approval("MS-1")
        self.office.grant_approval("MS-2")
        # 第三件只做后台预览，始终不批准。
        self.office.enter_preview("MS-3")
        return items

    def reopen_office(self) -> PublishingOffice:
        """模拟停机再起：状态只靠日志重放恢复。"""
        return PublishingOffice(self.office_root)

    def reopen_desk(self) -> AnnouncementDesk:
        return AnnouncementDesk(self.desk_root)
