# 验收演示：一份底片两馆共用，退馆、核库交接件与报废库销毁凭据

本记录由 `scripts/reading_acceptance_demo.py` 实际执行生成；全部效果只发生在本地模拟设备读档槽和模拟介质上。

## 自动核对点

- ✅ 甲旧许可被拒（退出后不能再读）
- ✅ 甲机逐组件交接件均为 material_erased
- ✅ 外派机未归时只签部分凭据
- ✅ 归库清除后签全销凭据并作废旧部分凭据
- ✅ 全销后同申请号重领被登记册拒绝
- ✅ 外派机槽内确实没有任何可读字节
- ✅ 清除后核库先就绪
- ✅ 旧槽恢复可读授权后核库不再就绪
- ✅ 少送登记介质时只给部分凭据

## 实际命令与输出

### 建立一份源底片、甲乙两馆和登记介质

`$ python3 -m museum_update --state-dir <state> reading-init --force --donation DON-INDEP`

```text
✅ 读档域已建立：捐赠 DON-INDEP，阅览室 ['LIB-A', 'LIB-B']，登记介质 ['MED-001', 'MED-002']
```

### 甲馆安装：本机持有具名可断开许可的副本

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/jia-independent.json`

```text
✅ 申请 APP-READ-001：M1 按 independent_copies 配置读档槽 r；槽内可读材料 2 件；许可 LIC-0001
```

### 乙馆安装：预装可离线使用的材料

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/yi-offline.json`

```text
✅ 申请 APP-READ-001：M2 按 independent_copies 配置读档槽 r；槽内可读材料 2 件；许可 LIC-0002
```

### 甲最初实际读得到

`$ python3 -m museum_update --state-dir <state> reading-read M1 --material archive/negative-master.dat --license LIC-0001 --library LIB-A`

```text
✅ 实际读到 archive/negative-master.dat（来源 local-slot，许可 LIC-0001）
```

### 甲申请退馆：epoch 轮换，甲的旧许可即时失效

`$ python3 -m museum_update --state-dir <state> library-exit LIB-A --application APP-READ-001`

```text
🔌 LIB-A 已退出：epoch 1→2，撤销许可 ['LIC-0001']
```

### 甲还回本地终端后，柜内读取立即被终止

`$ python3 -m museum_update --state-dir <state> reading-read M1 --material archive/negative-master.dat --license LIC-0001 --library LIB-A`

```text
错误: LIB-A 已退出，该许可随受托关系终止
```

### 乙的离线读档不受甲退出影响，继续离线用

`$ python3 -m museum_update --state-dir <state> reading-read M2 --material archive/negative-master.dat --license LIC-0002 --library LIB-B`

```text
✅ 实际读到 archive/negative-master.dat（来源 local-slot，许可 LIC-0002）
```

### 字节尚在时核库席只出具读受资格终止件，不声称已清除

`$ python3 -m museum_update --state-dir <state> audit-machine M1 --application APP-READ-001`

```text
📋 核库席交接件（M1 / 申请 APP-READ-001）
- HANDOFF-0001 archive/negative-master.dat: access_terminated — 字节仍在槽内但读受资格已终止：许可已在撤销登记册中注销
- HANDOFF-0002 archive/reading-card-01.dat: access_terminated — 字节仍在槽内但读受资格已终止：许可已在撤销登记册中注销
```

### 甲机读档槽实际清除并复核零字节

`$ python3 -m museum_update --state-dir <state> reading-wipe M1 --application APP-READ-001`

```text
🧹 M1/r 已实际清除 2 件，复核剩余 0 件
```

### 清除后交接件升级为材料实际清除

`$ python3 -m museum_update --state-dir <state> audit-machine M1 --application APP-READ-001 --json`

```text
{
  "handoffs": [
    {
      "accessible_now": false,
      "actual_digest": null,
      "application_id": "APP-READ-001",
      "at": "2026-11-29T15:52:27+00:00",
      "basis": "archive/negative-master.dat 曾按申请 APP-READ-001 预装，清除后复核槽内无此字节",
      "conclusion": "material_erased",
      "expected_digest": "sha256:0e2766b8639802d5a0b3a31538383522906e56fabb4de403cf1a89baca612a00",
      "handoff_id": "HANDOFF-0003",
      "issued_by": "核库席",
      "kind": "reading-component",
      "license_id": "LIC-0001",
      "license_live": false,
      "machine": "M1",
      "mode": "independent_copies",
      "rel_path": "archive/negative-master.dat",
      "slot": "r"
    },
    {
      "accessible_now": false,
      "actual_digest": null,
      "application_id": "APP-READ-001",
      "at": "2026-11-29T15:52:27+00:00",
      "basis": "archive/reading-card-01.dat 曾按申请 APP-READ-001 预装，清除后复核槽内无此字节",
      "conclusion": "material_erased",
      "expected_digest": "sha256:c4d57afbd0931b640e70ff6ef0e4361d967ea2f1ec04d4fa1601ab20bdd6c655",
      "handoff_id": "HANDOFF-0004",
      "issued_by": "核库席",
      "kind": "reading-component",
      "license_id": "LIC-0001",
      "license_live": false,
      "machine": "M1",
      "mode": "independent_copies",
      "rel_path": "archive/reading-card-01.dat",
      "slot": "r"
    }
  ],
  "summary": {
    "application_id": "APP-READ-001",
    "at": "2026-11-29T15:52:27+00:00",
    "conclusions": [
      "material_erased"
    ],
    "handoff_ids": [
      "HANDOFF-0003",
      "HANDOFF-0004"
    ],
    "location": "in_house",
    "machine": "M1",
    "open_reason": null
  }
}
```

### 另一单：同一设备库存、同一捐赠底片模型

`$ python3 -m museum_update --state-dir <state> reading-init --force --donation DON-DISP`

```text
✅ 读档域已建立：捐赠 DON-DISP，阅览室 ['LIB-A', 'LIB-B']，登记介质 ['MED-001', 'MED-002']
```

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/jia-independent.json`

```text
✅ 申请 APP-READ-001：M1 按 independent_copies 配置读档槽 r；槽内可读材料 2 件；许可 LIC-0001
```

### 乙的外派机预装了真副本，尚未归库

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/yi-dispatched.json`

```text
✅ 申请 APP-READ-001：M2 按 independent_copies 配置读档槽 r；槽内可读材料 2 件；许可 LIC-0002
```

`$ python3 -m museum_update --state-dir <state> library-exit LIB-A --application APP-READ-001`

```text
🔌 LIB-A 已退出：epoch 1→2，撤销许可 ['LIC-0001']
```

### 两馆都已退，受托凭据全部结束

`$ python3 -m museum_update --state-dir <state> library-exit LIB-B --application APP-READ-001`

```text
🔌 LIB-B 已退出：epoch 1→2，撤销许可 ['LIC-0002']
```

### 在库的甲机槽已实际清除

`$ python3 -m museum_update --state-dir <state> reading-wipe M1 --application APP-READ-001`

```text
🧹 M1/r 已实际清除 2 件，复核剩余 0 件
```

### 外派机核库：只能出待核件，注明曾预装可读副本

`$ python3 -m museum_update --state-dir <state> audit-machine M2 --application APP-READ-001`

```text
📋 核库席交接件（M2 / 申请 APP-READ-001）
- HANDOFF-0001 archive/negative-master.dat: pending_verification — 设备外派至 外村服务点 未归，无法实地复核；安装边界登记 archive/negative-master.dat 曾预装可读副本；许可状态：许可已在撤销登记册中注销
- HANDOFF-0002 archive/reading-card-01.dat: pending_verification — 设备外派至 外村服务点 未归，无法实地复核；安装边界登记 archive/reading-card-01.dat 曾预装可读副本；许可状态：许可已在撤销登记册中注销
待核理由: 外派机 M2 未归且安装边界显示曾预装可读副本，原件回库不能证明该副本已清除，必须待设备归库实地复核
```

### 报废库收到源底片登记介质

`$ python3 -m museum_update --state-dir <state> depot-receive --application APP-READ-001 --media MED-001,MED-002`

```text
📦 报废库实收 ['MED-001', 'MED-002']；少件 无
```

### 原件已收到也不能出全销凭据

`$ python3 -m museum_update --state-dir <state> depot-certify --application APP-READ-001 --with-audit --json`

```text
{
  "application_id": "APP-READ-001",
  "blockers": [
    "外派设备未全部归库: ['M2']",
    "外派机 M2 未归且安装边界显示曾预装可读副本，原件回库不能证明该副本已清除，必须待设备归库实地复核",
    "仍存在可读副本: ['M2/r（外派未归，曾装副本）']"
  ],
  "cert_id": "DEST-CERT-0001",
  "decision": "申请 APP-READ-001 仅对实际收到并清除的 2 件签部分凭据；未送验=无；保管/归库阻断=[\"外派设备未全部归库: ['M2']\", '外派机 M2 未归且安装边界显示曾预装可读副本，原件回库不能证明该副本已清除，必须待设备归库实地复核', \"仍存在可读副本: ['M2/r（外派未归，曾装副本）']\"]",
  "donation_id": "DON-DISP",
  "issued_at": "2026-11-29T15:52:27+00:00",
  "kind": "partial_destruction",
  "media_ids": [
    "MED-001",
    "MED-002"
  ],
  "missing_media_ids": [],
  "note": "",
  "schema": "museum-destruction-certificate/v1",
  "signature": "3d3c21aea360e0891741858c658e9b52fed700ed799dd8de8fd2b91d375469dd",
  "supersedes": []
}
```

### 外派设备归库

`$ python3 -m museum_update --state-dir <state> machine-return M2 --note 外村同型号机归库`

```text
📥 M2 已归库，等待核库席逐槽核对
```

### 对曾真持一份的外派机槽实地清除并复核

`$ python3 -m museum_update --state-dir <state> reading-wipe M2 --application APP-READ-001`

```text
🧹 M2/r 已实际清除 2 件，复核剩余 0 件
```

### 副本确证清除后换发全销凭据

`$ python3 -m museum_update --state-dir <state> depot-certify --application APP-READ-001 --with-audit --json`

```text
{
  "application_id": "APP-READ-001",
  "blockers": [],
  "cert_id": "DEST-CERT-0002",
  "decision": "申请 APP-READ-001 全部 2 件登记介质实际送验、所有受托凭据结束且设备全部归库，准予全销；换发并作废旧部分凭据 ['DEST-CERT-0001']",
  "donation_id": "DON-DISP",
  "issued_at": "2026-11-29T15:52:27+00:00",
  "kind": "full_destruction",
  "media_ids": [
    "MED-001",
    "MED-002"
  ],
  "missing_media_ids": [],
  "note": "",
  "schema": "museum-destruction-certificate/v1",
  "signature": "a797aff45ca35085acb139d7286e0fb21d7b1fe78aea08f3860876d19a24afd8",
  "supersedes": [
    "DEST-CERT-0001"
  ]
}
```

### 防止拿旧保留凭据重领材料

`$ python3 -m museum_update --state-dir <state> depot-certify --application APP-READ-001`

```text
错误: 申请 APP-READ-001 已有全销凭据 DEST-CERT-0002 入登记册；旧保留凭据不得重新领取材料
```

### 独享一笔、受托全结束、设备全归库，关闭保管义务

`$ python3 -m museum_update --state-dir <state> custody-close --application APP-READ-001`

```text
🔒 捐赠 DON-DISP 保管义务已随申请 APP-READ-001 关闭
```

### 按原申请号追到每件介质的处置去向

`$ python3 -m museum_update --state-dir <state> depot-reopen --application APP-READ-001`

```text
🔎 申请 APP-READ-001 追查：
- MED-001 archive/negative-master.dat: status=destroyed holder=depot 可访问=False 凭据=['DEST-CERT-0001', 'DEST-CERT-0002']
- MED-002 archive/reading-card-01.dat: status=destroyed holder=depot 可访问=False 凭据=['DEST-CERT-0001', 'DEST-CERT-0002']
```

`$ python3 -m museum_update --state-dir <state> reading-init --force --donation DON-SHARE`

```text
✅ 读档域已建立：捐赠 DON-SHARE，阅览室 ['LIB-A', 'LIB-B']，登记介质 ['MED-001', 'MED-002']
```

### 共享模式：只在 M1 保留一个可读原件

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/shared-master.json`

```text
✅ 申请 APP-READ-002：M1 按 single_readable_master 配置读档槽 r；槽内可读材料 2 件；许可 LIC-0001
```

### 外派机 M3 槽内不预装字节，仅共享许可

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/shared-dispatched.json`

```text
✅ 申请 APP-READ-002：M3 按 single_readable_master 配置读档槽 r；槽内可读材料 0 件；许可 LIC-0002
```

### 不能只凭设备仍在外就断言还存一份

`$ python3 -m museum_update --state-dir <state> audit-machine M3 --application APP-READ-002`

```text
📋 核库席交接件（M3 / 申请 APP-READ-002）
- HANDOFF-0001 archive/negative-master.dat: pending_verification — 设备外派至 外村服务点 未归，无法实地复核；安装边界登记 archive/negative-master.dat 从未预装可读字节；许可状态：许可有效
- HANDOFF-0002 archive/reading-card-01.dat: pending_verification — 设备外派至 外村服务点 未归，无法实地复核；安装边界登记 archive/reading-card-01.dat 从未预装可读字节；许可状态：许可有效
待核理由: 外派机 M3 未归，但安装边界可证实从未在该机存放可读内容；不得仅凭设备在外断言仍存一份，归库后补做零字节复核即可闭环
```

### 历次实际安装边界证明真实复制范围只有 M1 一份

`$ python3 -m museum_update --state-dir <state> audit-boundaries`

```text
申请号  设备  阅览室  模式  槽  曾装可读副本  外派
APP-READ-002@M1  M1  LIB-A  single_readable_master  r  是  -
APP-READ-002@M3  M3  LIB-B  single_readable_master  r  否  外村服务点
```

### 验收另造一个馆号和材料，走完安装、使用到退出

`$ python3 -m museum_update --state-dir <state> reading-init --force --donation DON-ACCEPT`

```text
✅ 读档域已建立：捐赠 DON-ACCEPT，阅览室 ['LIB-A', 'LIB-B']，登记介质 ['MED-001', 'MED-002']
```

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/orders/reading/jia-independent.json`

```text
✅ 申请 APP-READ-001：M1 按 independent_copies 配置读档槽 r；槽内可读材料 2 件；许可 LIC-0001
```

`$ python3 -m museum_update --state-dir <state> library-exit LIB-A --application APP-READ-001`

```text
🔌 LIB-A 已退出：epoch 1→2，撤销许可 ['LIC-0001']
```

`$ python3 -m museum_update --state-dir <state> reading-wipe M1 --application APP-READ-001`

```text
🧹 M1/r 已实际清除 2 件，复核剩余 0 件
```

### 清除完成后本可送全销

`$ python3 -m museum_update --state-dir <state> audit-donation --application APP-READ-001 --json`

```text
{
  "active_libraries": [],
  "application_id": "APP-READ-001",
  "at": "2026-11-29T15:52:28+00:00",
  "conclusion_set": [
    "material_erased"
  ],
  "dispatched_open_reasons": [],
  "donation_id": "DON-ACCEPT",
  "machine_reports": [
    {
      "application_id": "APP-READ-001",
      "at": "2026-11-29T15:52:28+00:00",
      "conclusions": [
        "material_erased"
      ],
      "handoff_ids": [
        "HANDOFF-0001",
        "HANDOFF-0002"
      ],
      "location": "in_house",
      "machine": "M1",
      "open_reason": null
    }
  ],
  "media": [
    {
      "holder": "vault",
      "loaded_machine": null,
      "media_id": "MED-001",
      "rel_path": "archive/negative-master.dat",
      "status": "registered"
    },
    {
      "holder": "vault",
      "loaded_machine": null,
      "media_id": "MED-002",
      "rel_path": "archive/reading-card-01.dat",
      "status": "registered"
    }
  ],
  "ready_for_depot_certification": true,
  "still_readable_copies": []
}
```

### 旧启动槽恢复：重新预装可读副本并取得新有效许可

`$ python3 -m museum_update --state-dir <state> reading-install /workspace/state/rd-acceptance/revived-old-slot.json`

```text
✅ 申请 APP-READ-REVIVED：M1 按 independent_copies 配置读档槽 r-old；槽内可读材料 2 件；许可 LIC-0002
```

### 核库凭件此时不得继续声称全清除

`$ python3 -m museum_update --state-dir <state> audit-donation --application APP-READ-001 --json`

```text
{
  "active_libraries": [
    "LIB-A"
  ],
  "application_id": "APP-READ-001",
  "at": "2026-11-29T15:52:28+00:00",
  "conclusion_set": [
    "material_erased",
    "still_readable"
  ],
  "dispatched_open_reasons": [],
  "donation_id": "DON-ACCEPT",
  "machine_reports": [
    {
      "application_id": "APP-READ-001",
      "at": "2026-11-29T15:52:28+00:00",
      "conclusions": [
        "material_erased",
        "still_readable"
      ],
      "handoff_ids": [
        "HANDOFF-0003",
        "HANDOFF-0004",
        "HANDOFF-0005",
        "HANDOFF-0006"
      ],
      "location": "in_house",
      "machine": "M1",
      "open_reason": null
    }
  ],
  "media": [
    {
      "holder": "vault",
      "loaded_machine": null,
      "media_id": "MED-001",
      "rel_path": "archive/negative-master.dat",
      "status": "registered"
    },
    {
      "holder": "vault",
      "loaded_machine": null,
      "media_id": "MED-002",
      "rel_path": "archive/reading-card-01.dat",
      "status": "registered"
    }
  ],
  "ready_for_depot_certification": false,
  "still_readable_copies": [
    "M1/r-old（在库且仍可读）"
  ]
}
```

### 恢复真实清除材料

`$ python3 -m museum_update --state-dir <state> reading-wipe M1 --slot r-old --application APP-READ-REVIVED`

```text
🧹 M1/r-old 已实际清除 2 件，复核剩余 0 件
```

### 报废库只收到一件，少送 MED-002

`$ python3 -m museum_update --state-dir <state> depot-receive --application APP-READ-001 --media MED-001`

```text
📦 报废库实收 ['MED-001']；少件 ['MED-002']
```

### 少件时本库不能签全销，只能部分凭据

`$ python3 -m museum_update --state-dir <state> depot-certify --application APP-READ-001 --with-audit --json`

```text
{
  "application_id": "APP-READ-001",
  "blockers": [
    "仍有受托阅览室未退出: ['LIB-A']"
  ],
  "cert_id": "DEST-CERT-0001",
  "decision": "申请 APP-READ-001 仅对实际收到并清除的 1 件签部分凭据；未送验=['MED-002']；保管/归库阻断=[\"仍有受托阅览室未退出: ['LIB-A']\"]",
  "donation_id": "DON-ACCEPT",
  "issued_at": "2026-11-29T15:52:28+00:00",
  "kind": "partial_destruction",
  "media_ids": [
    "MED-001"
  ],
  "missing_media_ids": [
    "MED-002"
  ],
  "note": "",
  "schema": "museum-destruction-certificate/v1",
  "signature": "ea088ff18278eeca90cb61350ec2a8f7fc4b2ca2f8ebbc1df1330488a66c9357",
  "supersedes": []
}
```

### 重开按原申请号追到每件已处理或留存的理由

`$ python3 -m museum_update --state-dir <state> depot-reopen --application APP-READ-001`

```text
🔎 申请 APP-READ-001 追查：
- MED-001 archive/negative-master.dat: status=destroyed holder=depot 可访问=False 凭据=['DEST-CERT-0001']
- MED-002 archive/reading-card-01.dat: status=missing holder=vault 可访问=True 凭据=无
```
