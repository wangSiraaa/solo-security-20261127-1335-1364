#!/usr/bin/env python3
"""读档—退出—核库—报废库凭据的端到端验收。

通过真实 CLI 在独立的本地模拟状态目录上重放题面全部情形，并把命令、输出和
自动核对点写入 records/reading-acceptance.md。所有“读得到/已清除”结论都由
本地介质的实际可访问性（文件存在 + 摘要一致 + 许可有效）核对。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from demo_lib import Recorder  # noqa: E402

BASE = ROOT / "state"
OUT = ROOT / "records" / "reading-acceptance.md"
ORDERS = ROOT / "orders" / "reading"


def load_reading(state_dir: Path) -> dict:
    return json.loads((state_dir / "reading-state.json").read_text(encoding="utf-8"))


def license_for(state_dir: Path, machine: str, slot: str = "r") -> str:
    return load_reading(state_dir)["machines"][machine]["reading_slots"][slot]["license_id"]


def main() -> int:
    rec = Recorder(
        "验收演示：一份底片两馆共用，退馆、核库交接件与报废库销毁凭据",
        "本记录由 `scripts/reading_acceptance_demo.py` 实际执行生成；"
        "全部效果只发生在本地模拟设备读档槽和模拟介质上。",
    )
    dirs = {name: BASE / name for name in (
        "rd-independent", "rd-dispatched", "rd-shared", "rd-acceptance",
    )}
    for d in dirs.values():
        shutil.rmtree(d, ignore_errors=True)

    # -- 情形 1：独立副本，甲先退、乙持真凭据继续离线用 -----------------------
    sd = dirs["rd-independent"]
    rec.run(["reading-init", "--force", "--donation", "DON-INDEP"], state_dir=sd,
            note="建立一份源底片、甲乙两馆和登记介质")
    rec.run(["reading-install", str(ORDERS / "jia-independent.json")], state_dir=sd,
            note="甲馆安装：本机持有具名可断开许可的副本")
    rec.run(["reading-install", str(ORDERS / "yi-offline.json")], state_dir=sd,
            note="乙馆安装：预装可离线使用的材料")
    lic_a = license_for(sd, "M1")
    lic_b = license_for(sd, "M2")
    rec.run(["reading-read", "M1", "--material", "archive/negative-master.dat",
             "--license", lic_a, "--library", "LIB-A"], state_dir=sd, note="甲最初实际读得到")
    rec.run(["library-exit", "LIB-A", "--application", "APP-READ-001"], state_dir=sd,
            note="甲申请退馆：epoch 轮换，甲的旧许可即时失效")
    rejected = rec.run(
        ["reading-read", "M1", "--material", "archive/negative-master.dat",
         "--license", lic_a, "--library", "LIB-A"],
        state_dir=sd, expect=2, note="甲还回本地终端后，柜内读取立即被终止",
    )
    rec.check("甲旧许可被拒（退出后不能再读）", rejected.returncode == 2)
    rec.run(["reading-read", "M2", "--material", "archive/negative-master.dat",
             "--license", lic_b, "--library", "LIB-B"], state_dir=sd,
            note="乙的离线读档不受甲退出影响，继续离线用")
    rec.run(["audit-machine", "M1", "--application", "APP-READ-001"], state_dir=sd,
            note="字节尚在时核库席只出具读受资格终止件，不声称已清除")
    rec.run(["reading-wipe", "M1", "--application", "APP-READ-001"], state_dir=sd,
            note="甲机读档槽实际清除并复核零字节")
    audited = rec.run(["audit-machine", "M1", "--application", "APP-READ-001", "--json"],
                      state_dir=sd, note="清除后交接件升级为材料实际清除")
    conclusions = {h["conclusion"] for h in json.loads(audited.stdout)["handoffs"]}
    rec.check("甲机逐组件交接件均为 material_erased", conclusions == {"material_erased"})

    # -- 情形 2：两馆已退，外派同型号机未归 -----------------------------------
    sd = dirs["rd-dispatched"]
    rec.run(["reading-init", "--force", "--donation", "DON-DISP"], state_dir=sd,
            note="另一单：同一设备库存、同一捐赠底片模型")
    rec.run(["reading-install", str(ORDERS / "jia-independent.json")], state_dir=sd)
    rec.run(["reading-install", str(ORDERS / "yi-dispatched.json")], state_dir=sd,
            note="乙的外派机预装了真副本，尚未归库")
    rec.run(["library-exit", "LIB-A", "--application", "APP-READ-001"], state_dir=sd)
    rec.run(["library-exit", "LIB-B", "--application", "APP-READ-001"], state_dir=sd,
            note="两馆都已退，受托凭据全部结束")
    rec.run(["reading-wipe", "M1", "--application", "APP-READ-001"], state_dir=sd,
            note="在库的甲机槽已实际清除")
    rec.run(["audit-machine", "M2", "--application", "APP-READ-001"], state_dir=sd,
            note="外派机核库：只能出待核件，注明曾预装可读副本")
    rec.run(["depot-receive", "--application", "APP-READ-001", "--media", "MED-001,MED-002"],
            state_dir=sd, note="报废库收到源底片登记介质")
    partial = rec.run(["depot-certify", "--application", "APP-READ-001", "--with-audit", "--json"],
                      state_dir=sd, note="原件已收到也不能出全销凭据")
    rec.check("外派机未归时只签部分凭据",
              json.loads(partial.stdout)["kind"] == "partial_destruction")
    rec.run(["machine-return", "M2", "--note", "外村同型号机归库"], state_dir=sd,
            note="外派设备归库")
    rec.run(["reading-wipe", "M2", "--application", "APP-READ-001"], state_dir=sd,
            note="对曾真持一份的外派机槽实地清除并复核")
    full = rec.run(["depot-certify", "--application", "APP-READ-001", "--with-audit", "--json"],
                   state_dir=sd, note="副本确证清除后换发全销凭据")
    full_cert = json.loads(full.stdout)
    rec.check("归库清除后签全销凭据并作废旧部分凭据",
              full_cert["kind"] == "full_destruction" and bool(full_cert["supersedes"]))
    replay = rec.run(["depot-certify", "--application", "APP-READ-001"],
                     state_dir=sd, expect=2, note="防止拿旧保留凭据重领材料")
    rec.check("全销后同申请号重领被登记册拒绝", replay.returncode == 2)
    rec.run(["custody-close", "--application", "APP-READ-001"], state_dir=sd,
            note="独享一笔、受托全结束、设备全归库，关闭保管义务")
    rec.run(["depot-reopen", "--application", "APP-READ-001"], state_dir=sd,
            note="按原申请号追到每件介质的处置去向")

    # -- 情形 3：共享模式 + 从未存放可读内容的外派机 ---------------------------
    sd = dirs["rd-shared"]
    rec.run(["reading-init", "--force", "--donation", "DON-SHARE"], state_dir=sd)
    rec.run(["reading-install", str(ORDERS / "shared-master.json")], state_dir=sd,
            note="共享模式：只在 M1 保留一个可读原件")
    rec.run(["reading-install", str(ORDERS / "shared-dispatched.json")], state_dir=sd,
            note="外派机 M3 槽内不预装字节，仅共享许可")
    state = load_reading(sd)
    rec.check("外派机槽内确实没有任何可读字节",
              not (sd / "readings" / "M3" / "r").exists())
    rec.run(["audit-machine", "M3", "--application", "APP-READ-002"], state_dir=sd,
            note="不能只凭设备仍在外就断言还存一份")
    rec.run(["audit-boundaries"], state_dir=sd,
            note="历次实际安装边界证明真实复制范围只有 M1 一份")

    # -- 情形 4：验收另造馆号和材料，旧槽恢复授权 + 少送介质 --------------------
    sd = dirs["rd-acceptance"]
    rec.run(["reading-init", "--force", "--donation", "DON-ACCEPT"], state_dir=sd,
            note="验收另造一个馆号和材料，走完安装、使用到退出")
    rec.run(["reading-install", str(ORDERS / "jia-independent.json")], state_dir=sd)
    rec.run(["library-exit", "LIB-A", "--application", "APP-READ-001"], state_dir=sd)
    rec.run(["reading-wipe", "M1", "--application", "APP-READ-001"], state_dir=sd)
    ready_before = rec.run(["audit-donation", "--application", "APP-READ-001", "--json"],
                           state_dir=sd, note="清除完成后本可送全销")
    rec.check("清除后核库先就绪",
              json.loads(ready_before.stdout)["ready_for_depot_certification"] is True)

    # 证件形成前，把先前未结束的旧启动槽从不可读恢复为仍有可读授权。
    # 运行期订单写到状态目录，不污染源码自带的 orders/reading 样例。
    revived_order = sd / "revived-old-slot.json"
    revived_order.write_text(json.dumps({
        "application_id": "APP-READ-REVIVED",
        "machine": "M1",
        "library": "LIB-A",
        "mode": "independent_copies",
        "slot": "r-old",
    }, ensure_ascii=False), encoding="utf-8")
    state = load_reading(sd)
    state["libraries"]["LIB-A"]["status"] = "active"
    state["libraries"]["LIB-A"]["read_epoch"] += 1
    (sd / "reading-state.json").write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    rec.run(["reading-install", str(revived_order)], state_dir=sd,
            note="旧启动槽恢复：重新预装可读副本并取得新有效许可")
    not_ready = rec.run(["audit-donation", "--application", "APP-READ-001", "--json"],
                        state_dir=sd, note="核库凭件此时不得继续声称全清除")
    rec.check("旧槽恢复可读授权后核库不再就绪",
              json.loads(not_ready.stdout)["ready_for_depot_certification"] is False)

    # 恢复真实清除后，报废库少送一件登记介质。
    rec.run(["reading-wipe", "M1", "--slot", "r-old", "--application", "APP-READ-REVIVED"],
            state_dir=sd, note="恢复真实清除材料")
    rec.run(["depot-receive", "--application", "APP-READ-001", "--media", "MED-001"],
            state_dir=sd, note="报废库只收到一件，少送 MED-002")
    partial2 = rec.run(["depot-certify", "--application", "APP-READ-001", "--with-audit", "--json"],
                       state_dir=sd, note="少件时本库不能签全销，只能部分凭据")
    rec.check("少送登记介质时只给部分凭据",
              json.loads(partial2.stdout)["kind"] == "partial_destruction"
              and json.loads(partial2.stdout)["missing_media_ids"] == ["MED-002"])
    rec.run(["depot-reopen", "--application", "APP-READ-001"], state_dir=sd,
            note="重开按原申请号追到每件已处理或留存的理由")

    rec.write(OUT)
    print(f"reading acceptance transcript written: {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
