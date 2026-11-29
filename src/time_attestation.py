"""重启纪元 · 带偏差时钟 · 到件时刻可证区间。

本模块回答题目中的核心问题：**重启后格号从零数，课室如何认出一册真正按时
抵达的图册？** 一张夹在两个开机纪元中的票面都写着同一格号（第 2 格），
同一个数字既可能落在课程前、也可能落在课程后；而两端时钟各自带启动号与
偏差范围。仅凭收到清单的“实际时刻”，能否求出可证区间、并据此判定按时？

模型（全部用 Fraction 精确运算，纯标准库）：

  - EpochTable：每个端点（SENDER / READER）一组开机记录，epoch 编号 +
    开机时刻的不确定区间。格号（计数器）在每次开机时归零，于是“第 2 格”
    在每个纪元里各出现一次 —— 必须靠纪元标签或开机记录才能拆分。
  - Ticket：发送机带启动号（epoch）与格号（counter）的票面，以及发送端
    时钟读数与偏差半宽；真实发送时刻是一个区间。
  - Receipt：接件端时钟读数与偏差；若校时口已把本轮钟差核准（附到开机号），
    则用窄残差给出到件区间，否则只能用宽的原始偏差。
  - 因果回条：一条“引用前一事件”的真实回条，说明被引用事件必先被对方见到。
    回条若登记在某个确定的控制格时刻，就把被引用事件的到件上界收紧到该格。
  - 开机下界：接件端不可能在本次开机之前收到任何东西，故到件下界 >= 开机下界。

可证区间 [lo, hi] 与截止相比给出三态：
  on_time  ：整个区间都早于截止（每一个可证到件时刻都早于截止）；
  late     ：整个区间都晚于（等于）截止；
  mixed    ：区间同时容许截止前后两个结果 —— 不得据以开放，须留待核实。

两路求证（均须处理 mixed 的歧义时刻）：
  路线 A（预先核准钟差）：花一格把本轮钟差核准并附到相应开机号，到件区间取窄。
  路线 B（回条因果排序）：在登记过的回条里记录哪一事件先被对方见到，最后合并
      前后约束（到件上界 <= 回条控制格；到件下界 >= 开机下界与回条因果）。
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Optional, Sequence

F = Fraction
INF = F(10**9)  # 表示“无上界”的哨兵（教具内所有时刻远小于此值）


def _f(x) -> F:
    return F(str(x))


# --------------------------------------------------------------------------
# 区间
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class Interval:
    lo: F
    hi: F

    def __post_init__(self) -> None:
        if self.hi < self.lo:
            raise ValueError(f"非法区间 [{self.lo}, {self.hi}]")

    def intersects(self, other: "Interval") -> bool:
        return not (self.hi < other.lo or other.hi < self.lo)

    def intersect(self, other: "Interval") -> Optional["Interval"]:
        lo, hi = max(self.lo, other.lo), min(self.hi, other.hi)
        return Interval(lo, hi) if lo <= hi else None

    def classify_deadline(self, deadline: F) -> str:
        """三态：全部严格早于截止 / 全部不早于截止 / 跨截止。"""
        if self.hi < deadline:
            return "on_time"
        if self.lo >= deadline:
            return "late"
        return "mixed"

    def relative_to(self, boundary: F) -> str:
        """相对某个时刻（如课程开始）落在之前 / 之后 / 跨越。"""
        if self.hi < boundary:
            return "before"
        if self.lo >= boundary:
            return "after"
        return "mixed"

    def as_floats(self) -> List[float]:
        return [float(self.lo), float(self.hi)]

    def __str__(self) -> str:  # 便于日志
        return f"[{self.lo}, {self.hi}]"


# --------------------------------------------------------------------------
# 开机纪元
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class BootWindow:
    endpoint: str
    epoch: int
    boot: Interval  # 开机时刻的不确定区间


class EpochTable:
    """每个端点的开机纪元表；格号在每次开机时归零。"""

    def __init__(self, boot_records: Dict[str, Sequence[dict]]):
        self.table: Dict[str, List[BootWindow]] = {}
        for endpoint, recs in boot_records.items():
            windows = [
                BootWindow(endpoint, int(r["epoch"]),
                           Interval(_f(r["boot_interval"][0]), _f(r["boot_interval"][1])))
                for r in recs
            ]
            windows.sort(key=lambda w: w.epoch)
            self.table[endpoint] = windows

    def windows(self, endpoint: str) -> List[BootWindow]:
        return self.table[endpoint]

    def boot(self, endpoint: str, epoch: int) -> BootWindow:
        for w in self.table[endpoint]:
            if w.epoch == epoch:
                return w
        raise KeyError(f"{endpoint} 无纪元 {epoch} 的开机记录")

    def presence_interval(self, endpoint: str, epoch: int) -> Interval:
        """该纪元可能处于运行状态的时刻范围。

        下界取该纪元开机最早时刻；上界取下一纪元开机的最晚时刻
        （下一次重启可能晚到其开机区间上界），末纪元无上界。
        """
        ws = self.table[endpoint]
        idx = next(i for i, w in enumerate(ws) if w.epoch == epoch)
        lo = ws[idx].boot.lo
        hi = ws[idx + 1].boot.hi if idx + 1 < len(ws) else INF
        return Interval(lo, hi)

    def feasible_epochs(self, endpoint: str, when: Interval) -> List[int]:
        """发送/收件区间可能落入的纪元（用于无标签票面的歧义判定）。"""
        return [
            w.epoch
            for w in self.table[endpoint]
            if self.presence_interval(endpoint, w.epoch).intersects(when)
        ]

    def restart_summary(self) -> dict:
        """保留的“发送机与读口重开”记载。"""
        return {
            endpoint: [
                {"epoch": w.epoch, "boot_interval_utc": w.boot.as_floats()}
                for w in ws
            ]
            for endpoint, ws in self.table.items()
        }


# --------------------------------------------------------------------------
# 票面（发送端）
# --------------------------------------------------------------------------
@dataclass
class Ticket:
    endpoint: str
    epoch: Optional[int]      # None = 票面未带启动号
    counter: int
    send_local: F             # 发送端时钟读数
    skew: F                   # 发送端时钟偏差半宽

    @property
    def send_interval(self) -> Interval:
        return Interval(self.send_local - self.skew, self.send_local + self.skew)


def classify_ticket(ticket: Ticket, epochs: EpochTable, course_start: F) -> dict:
    """判定一张票面的纪元归属与相对课程的位置。

    带启动号：信任标签，但须与本纪元开机时刻自洽（不得早于本次开机）。
    无启动号：用各纪元运行区间求可行纪元；多于一个即“同号歧义”。
    """
    si = ticket.send_interval
    out = {
        "counter": ticket.counter,
        "send_interval_utc": si.as_floats(),
        "course_relation": si.relative_to(course_start),
    }
    if ticket.epoch is not None:
        bw = epochs.boot(ticket.endpoint, ticket.epoch)
        consistent = si.hi >= bw.boot.lo  # 不可能早于本次开机发出
        out.update({
            "tagged_epoch": ticket.epoch,
            "epoch_consistent": consistent,
            "feasible_epochs": [ticket.epoch] if consistent else [],
            "status": "tagged_ok" if consistent else "epoch_inconsistent",
        })
    else:
        feas = epochs.feasible_epochs(ticket.endpoint, si)
        out["feasible_epochs"] = feas
        if len(feas) == 1:
            out["status"] = "resolved_by_boot_records"
            out["resolved_epoch"] = feas[0]
        elif len(feas) > 1:
            out["status"] = "ambiguous_epoch"       # 同号票面跨两个纪元
        else:
            out["status"] = "no_feasible_epoch"
    return out


# --------------------------------------------------------------------------
# 到件回执（接收端）
# --------------------------------------------------------------------------
@dataclass
class Receipt:
    reader_epoch: int
    local: F                       # 接收端时钟读数
    raw_skew: F                    # 未校时时的时钟偏差半宽
    certified_offset: Optional[F] = None   # 校时口核准的本轮钟差
    residual_skew: Optional[F] = None      # 核准后的残差半宽
    certified_epoch: Optional[int] = None  # 核准结果附到哪个开机号（纪元）

    def raw_interval(self) -> Interval:
        return Interval(self.local - self.raw_skew, self.local + self.raw_skew)

    def certified_interval(self) -> Optional[Interval]:
        if self.residual_skew is None:
            return None
        offset = self.certified_offset if self.certified_offset is not None else F(0)
        return Interval(self.local - offset - self.residual_skew,
                        self.local - offset + self.residual_skew)

    def certified_attached(self) -> bool:
        """核准结果须附到相应开机号（同一纪元）方可采信。"""
        return (
            self.residual_skew is not None
            and self.certified_epoch is not None
            and self.certified_epoch == self.reader_epoch
        )


def attest_arrival(
    receipt: Receipt,
    epochs: EpochTable,
    deadline: F,
    *,
    use_certified: bool,
    causal_upper: Optional[F] = None,
    sender_boot_consistent: bool = True,
) -> dict:
    """为一个到件求出可由接件方查验的可证区间。

    逐条记录每个边界的来源，便于接件方独立复核：
      - 原始/核准偏差 → 到件区间的初始上下界；
      - 开机记录     → 到件不可能早于本次开机（抬高下界）；
      - 因果回条     → 被引用事件的到件不可能晚于回条所在控制格（压低上界）。
    """
    bars: List[dict] = []
    if use_certified and receipt.certified_attached():
        iv = receipt.certified_interval()
        provenance = "certified_offset_attached"
        bars.append({"source": "certified_epoch", "epoch": receipt.certified_epoch})
    else:
        iv = receipt.raw_interval()
        provenance = "raw_skew"
        if use_certified:
            bars.append({"source": "certified_offset_not_attached_to_epoch",
                         "fallback": "raw_skew"})
    lo, hi = iv.lo, iv.hi
    bars.append({"source": provenance, "interval_utc": [lo, hi]})

    boot_lo = epochs.boot("READER", receipt.reader_epoch).boot.lo
    if boot_lo > lo:
        lo = boot_lo
        bars.append({"source": "reader_boot_lower_bound", "lo": float(boot_lo)})

    if causal_upper is not None and causal_upper < hi:
        hi = causal_upper
        bars.append({"source": "ack_causal_upper_bound", "hi": float(causal_upper)})

    if hi < lo:
        return {
            "status": "inconsistent",
            "provenance": provenance,
            "arrival_interval_utc": None,
            "deadline_class": "inconsistent",
            "verifiable": False,
            "bars": bars,
        }

    proof = Interval(lo, hi)
    cls = proof.classify_deadline(deadline)
    return {
        "status": "ok",
        "provenance": provenance,
        "arrival_interval_utc": proof.as_floats(),
        "deadline_class": cls,
        "verifiable": bool(sender_boot_consistent) and cls != "inconsistent",
        "bars": bars,
    }


# --------------------------------------------------------------------------
# 重放：打烊后抵达的旧纪元电文
# --------------------------------------------------------------------------
def check_replay(
    frame_epoch: int,
    reader_epoch: int,
    arrival: Interval,
    close_utc: F,
) -> dict:
    """旧纪元电文不得重新获准新课：纪元过期即拒；到件晚于打烊亦拒。"""
    reasons: List[str] = []
    if frame_epoch < reader_epoch:
        reasons.append(f"纪元过期：帧纪元 {frame_epoch} < 读口当前纪元 {reader_epoch}")
    if arrival.lo > close_utc:
        reasons.append(
            f"打烊后抵达：可证到件下界 {float(arrival.lo)} > 打烊 {float(close_utc)}"
        )
    return {
        "rejected_as_authorization": bool(reasons),
        "accepted_as_authorization": not reasons,
        "reasons": reasons,
    }


# --------------------------------------------------------------------------
# 开放判定（站台结合校时结论 + 课表 + 听众资格）
# --------------------------------------------------------------------------
def decide_access(
    page_attestations: Dict[str, dict],
    *,
    deadline: F,
    close_utc: F,
    open_utc: F,
    now_utc: F,
    student: dict,
    source_is_replay: bool = False,
) -> dict:
    """据可证到件区间 + 课表开放时刻 + 听众资格，决定能否开放目录。

    规则：
      - 只有**每一个**可证到件时刻都早于截止，才算真正按时；
      - 任一页 mixed（截止前后两可）→ 留待核实，不开放；
      - 任一页 late → 逾窗，不开放；
      - 全部按时但尚未到开放时刻 → 推后开放（不得把按时收件当作“现在可开”）；
      - 全部按时且已到开放时刻 → 现在可开；
      - 授权来源若是旧纪元重放 → 直接拒绝。
    """
    if source_is_replay:
        return {"status": "replay_rejected", "can_open": False, "open_at_utc": None,
                "reason": "新课不得由打烊后旧纪元电文重新获准"}
    if not student.get("on_roster", False):
        return {"status": "denied", "can_open": False, "open_at_utc": None,
                "reason": "学员不在课单上"}
    ent = student.get("entitlement") or {}
    if not ent.get("granted", False):
        return {"status": "denied", "can_open": False, "open_at_utc": None,
                "reason": "听众无该目录的资格"}

    classes = {name: a["deadline_class"] for name, a in page_attestations.items()}
    if any(c == "late" for c in classes.values()):
        return {"status": "deadline_missed", "can_open": False, "open_at_utc": None,
                "reason": "存在可证晚于截止的到件", "classes": classes}
    if any(c == "mixed" for c in classes.values()):
        return {"status": "hold_pending_verification", "can_open": False,
                "open_at_utc": None,
                "reason": "可证到件区间同时容许截止前后两个结果，留待核实",
                "classes": classes}
    if any(c == "inconsistent" for c in classes.values()):
        return {"status": "hold_pending_verification", "can_open": False,
                "open_at_utc": None, "reason": "证据自相矛盾，留待核实", "classes": classes}

    # 至此每一页都明确按时
    if now_utc < open_utc:
        return {"status": "on_time_defer_open", "can_open": False,
                "open_at_utc": float(open_utc),
                "reason": "到件明确按时，但尚未到本教室开放时刻，推后开放",
                "classes": classes}
    return {"status": "open_now", "can_open": True, "open_at_utc": float(now_utc),
            "reason": "全部到件可证按时且已到开放时刻", "classes": classes}
