"""可核对的轮次钟。

发布处与公告席各持一只钟：它们有各自的地点标识、每日开放窗口与
“当天轮次序号”。钟只给出机构当前认定的时间，外部事件的归属轮次
一律以**受理该事件的机构自己的钟**为准——公告席不会拿发布处的钟
去裁定自己的轮次，反之亦然。

时间用整数 Unix 秒模拟，避免浮点/字符串解析带来的歧义；测试可以
显式拨钟，不需要真的等待。
"""
from __future__ import annotations

from dataclasses import dataclass

_SECONDS_PER_DAY = 86400


@dataclass
class ManualClock:
    """可手动拨动的机构钟。"""

    now: int = 0

    def advance(self, seconds: int) -> int:
        if seconds < 0:
            raise ValueError("时钟只能向前拨")
        self.now += seconds
        return self.now

    def set(self, unix_seconds: int) -> int:
        if unix_seconds < self.now:
            raise ValueError("时钟不可回拨：历史行为不可被重写")
        self.now = unix_seconds
        return self.now


@dataclass(frozen=True)
class RoundSchedule:
    """每天一轮的约定时段定义。

    ``window_start`` / ``window_length`` 是相对每日零点的秒偏移；
    截止钟 = 当天零点 + window_start + window_length。
    截止之后到达的事件归属**下一轮**（次日同时段），永不回算。
    """

    location: str
    window_start: int
    window_length: int

    def day_origin(self, ts: int) -> int:
        return (ts // _SECONDS_PER_DAY) * _SECONDS_PER_DAY

    def window_open(self, ts: int) -> int:
        return self.day_origin(ts) + self.window_start

    def cutoff(self, ts: int) -> int:
        return self.window_open(ts) + self.window_length

    def round_id(self, ts: int) -> str:
        """该机构在 ``ts`` 时刻所处的当天轮次标识。"""
        day_index = ts // _SECONDS_PER_DAY
        return f"{self.location}/day{day_index:05d}"

    def next_round_id(self, ts: int) -> str:
        day_index = ts // _SECONDS_PER_DAY + 1
        return f"{self.location}/day{day_index:05d}"

    def classify(self, ts: int) -> tuple[str, str]:
        """返回 ``(轮次标识, 归属判定)``。

        判定取值：``in-window``（本轮）/ ``after-cutoff``（已落入后轮）/
        ``before-window``（当天尚未开窗，按次日轮处理）。
        """
        rid = self.round_id(ts)
        if ts < self.window_open(ts):
            return self.next_round_id(ts), "before-window"
        if ts >= self.cutoff(ts):
            return self.next_round_id(ts), "after-cutoff"
        return rid, "in-window"
