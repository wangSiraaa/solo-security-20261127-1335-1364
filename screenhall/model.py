"""课室任务与受保护显示寄存区的数据模型（仅标准库）。

术语对照（题目隐喻 -> 实时调度术语）：
  屏口/持证作业        单处理器，任一时刻只允许一个任务占用
  显示寄存区/显示位    互斥锁保护的共享资源，带具体地址区间
  抄表员/急报/抄印     低/高/中三个固定优先级任务
  拿区即按保护等级运行  优先级天花板协议 PCP（Priority Ceiling Protocol）
  按真正等待者临时提级  优先级继承协议 PIP（Priority Inheritance Protocol）
  正式页              任务真正渲染完成后才允许写出的输出
"""
from __future__ import annotations

from dataclasses import dataclass, field

# 三个固定优先级：数字越大优先级越高（急报 > 抄印 > 抄表员）
URGENT = "urgent"        # 高级急报
STAMP = "stamp"          # 中级抄印
METER = "meter"          # 低级抄表员
PRIORITY_LEVELS = (URGENT, STAMP, METER)
PRIORITY_RANK = {URGENT: 3, STAMP: 2, METER: 1}
LEVEL_TITLE = {URGENT: "高级急报", STAMP: "中级抄印", METER: "低级抄表员"}

# 三种占区合同
NAIVE = "naive"          # 无保护：只按静态优先级抢屏口（必然出现优先级反转）
PIP = "pip"              # 优先级继承：持有人只在真有合格等待者时被提级
PCP = "pcp"              # 优先级天花板：拿区即按本区天花板运行
PROTOCOLS = (NAIVE, PIP, PCP)
PROTOCOL_TITLE = {
    NAIVE: "无保护（仅按静态优先级）",
    PIP: "优先级继承 PIP",
    PCP: "优先级天花板 PCP",
}


@dataclass
class DisplayRegion:
    """受保护的显示寄存区。

    holder 非空时该片刻度被锁；ceiling 是静态核定的天花板：
    所有会使用本区的任务中的最高优先级。
    """
    name: str
    start: int                       # 显示位起始地址
    size: int                        # 显示位宽度
    users: tuple[str, ...]           # 持证使用本区的任务等级
    holder: str | None = None        # 当前持有人（任务名），None=空闲
    holder_since: int | None = None  # 加锁时刻

    @property
    def end(self) -> int:
        return self.start + self.size

    @property
    def ceiling_rank(self) -> int:
        return max(PRIORITY_RANK[u] for u in self.users)

    def bit_range_label(self) -> str:
        """写清锁住/释放的是哪片显示位。"""
        return f"{self.name}[{self.start:#x},{self.end:#x})"


@dataclass
class LockOp:
    """一道占区工序：在相对时刻 at 对 region 加锁，持锁 hold 拍后释放。"""
    at: int
    region: str
    hold: int

    @property
    def release_at(self) -> int:
        return self.at + self.hold


@dataclass
class Job:
    """一笔教室任务。ops 按相对时刻排序，描述真实工序与开放点。"""
    name: str
    level: str                       # URGENT / STAMP / METER
    release: int                     # 到达（开窗）时刻
    deadline: int                    # 截止时刻（相对 0 点）
    compute: int                     # 总执行拍数（不含被阻塞的等待）
    ops: list[LockOp] = field(default_factory=list)
    note: str = ""

    @property
    def rank(self) -> int:
        return PRIORITY_RANK[self.level]

    def validate(self, regions: dict[str, DisplayRegion]) -> list[str]:
        problems: list[str] = []
        if self.level not in PRIORITY_LEVELS:
            problems.append(f"任务 {self.name} 等级 {self.level!r} 非法")
        if self.deadline < self.release:
            problems.append(f"任务 {self.name} 截止早于到达")
        if self.compute <= 0:
            problems.append(f"任务 {self.name} 执行量必须为正")
        for op in self.ops:
            if op.region not in regions:
                problems.append(f"任务 {self.name} 引用了不存在的显示区 {op.region!r}")
                continue
            if self.level not in regions[op.region].users:
                problems.append(
                    f"任务 {self.name}（{LEVEL_TITLE[self.level]}）不在显示区 "
                    f"{op.region} 的持证名单 {regions[op.region].users} 内"
                )
            if op.at < 0 or op.hold <= 0 or op.release_at > self.compute:
                problems.append(
                    f"任务 {self.name} 的占区工序 {op.region}@相对{op.at} 越出执行区间"
                )
        # 同一把锁不得自相重叠；不同显示区允许时间重叠（嵌套持锁，按 LIFO 归还）
        for a, b in zip(self.ops, self.ops[1:]):
            if b.at < a.release_at and a.region == b.region:
                problems.append(
                    f"任务 {self.name} 对同一显示区 {a.region} 的占区工序自相重叠"
                )
        return problems


@dataclass
class Hall:
    """一间课室：一片屏口（单 CPU）、若干显示寄存区、一笔笔任务。"""
    name: str
    regions: dict[str, DisplayRegion]
    jobs: dict[str, Job]
    horizon: int                     # 开窗时长（模拟最晚跑到这里）
    source_path: str | None = None

    def validate(self) -> list[str]:
        problems: list[str] = []
        # 显示区互不重叠：受保护显示位不能与别的受保护区或预留内存冲突
        ordered = sorted(self.regions.values(), key=lambda r: r.start)
        for a, b in zip(ordered, ordered[1:]):
            if a.end > b.start:
                problems.append(f"显示区 {a.name} 与 {b.name} 的显示位重叠")
        names = set()
        for job in self.jobs.values():
            if job.name in names:
                problems.append(f"任务名 {job.name} 重复")
            names.add(job.name)
            problems.extend(job.validate(self.regions))
        for region in self.regions.values():
            unknown = set(region.users) - set(PRIORITY_LEVELS)
            if unknown:
                problems.append(f"显示区 {region.name} 持证名单含未知等级 {sorted(unknown)}")
        return problems
