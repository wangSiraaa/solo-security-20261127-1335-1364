"""监督运行：把解释器回放、分析席合同与值班台裁决串成一个端到端流程。

两种证法只在事实从哪里来上有差别，值班台的裁决完全共用：

- firmware：FirmwareProbe 挂在解释器业务点上，写点要付两格采样预算，
  受理/提交可见、中间 work 节点未见、等待不耗预算；
- external：ExternalSupervisor 不碰函数，只从回放记录核对取件序号、
  真实到达与提交证物，未见状态与外部证物延迟由值班台在期限上裁决。
"""
from __future__ import annotations

from .contract import ACCEPT, SUBMIT, ProgressContract
from .interpreter import replay
from .supervisor import (
    DutyDesk,
    ExternalSupervisor,
    Fact,
    FirmwareProbe,
)

FIRMWARE = "firmware"
EXTERNAL = "external"


def _filter_withheld(facts: list[Fact], drop_evidence: set[str]) -> list[Fact]:
    return [f for f in facts
            if not (f.level in drop_evidence and f.kind == SUBMIT)]


def run_firmware(cfg: dict, contracts: ProgressContract, events: list[dict],
                 mode: str, base_dir: str = ".",
                 drop_evidence: set[str] | None = None,
                 desk: DutyDesk | None = None) -> tuple[DutyDesk, object]:
    """方案一：固件业务节点记账（预算内写点）。"""
    drop_evidence = drop_evidence or set()
    probe = FirmwareProbe(contracts)
    rep = replay(cfg, events, mode=mode, base_dir=base_dir,
                 progress=probe.progress, drop_evidence=drop_evidence)
    desk = desk or DutyDesk(contracts)
    desk.observer = probe
    for rec in rep.records:
        desk.issue(rec.level, rec.seq, rec.arrival)
    for fact in _filter_withheld(probe.facts, drop_evidence):
        desk.ingest(fact)
    return desk, rep


def run_external(cfg: dict, contracts: ProgressContract, events: list[dict],
                 mode: str, base_dir: str = ".",
                 drop_evidence: set[str] | None = None,
                 desk: DutyDesk | None = None) -> tuple[DutyDesk, object]:
    """方案二：独立监督台核对取件序号、真实到达与提交证物。"""
    drop_evidence = drop_evidence or set()
    watcher = ExternalSupervisor(contracts)
    rep = replay(cfg, events, mode=mode, base_dir=base_dir,
                 drop_evidence=drop_evidence)
    desk = desk or DutyDesk(contracts)
    desk.observer = watcher
    for rec in rep.records:
        desk.issue(rec.level, rec.seq, rec.arrival)
        if rec.started is not None:
            watcher.observe(rec.seq, rec.level, ACCEPT, rec.started,
                            f"{rec.level} 受理 #{rec.seq}")
        # 外部证物：仅在确实完成时才看得到最后写入点；被抽走的证物不产生事实，
        # 值班台只能在固定期限到期后把“未见”判成卡住。
        if (rec.finished is not None and rec.state != "evidence_withheld"
                and rec.level not in drop_evidence):
            watcher.observe(rec.seq, rec.level, SUBMIT, rec.finished,
                            f"{rec.level} 最后写入点 #{rec.seq}")
    for fact in watcher.facts:
        desk.ingest(fact)
    return desk, rep
