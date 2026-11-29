# 四格取证循环匣：前史匣 / 后果匣、受托说明、事故保单与清运交接

本记录由 scripts/forensics_demo.py 实际执行生成；证物只来自四格匣内的完整封件。

## 自动核对点

- ✅ 前史匣四格恰为换包/换组件/试启/失败
- ✅ 前史匣触发即封
- ✅ 前史匣不签恢复成功
- ✅ 前史匣可签两次准备先后
- ✅ 事后改合同返回退出码 2
- ✅ 断电返回 42
- ✅ 断电期间后果匣保持 open_collecting、未封
- ✅ 后果匣不含被覆盖的最早换包
- ✅ 后果匣含恢复自检成功封件
- ✅ 两项后续齐备后封匣
- ✅ 后果匣证实恢复成功
- ✅ 后果匣不替最早两项补发次序
- ✅ 错机器保单理赔命令仍正常返回
- ✅ 匹配保单单实付 19000
- ✅ 错机器保单拒赔且证据可验
- ✅ 清运封套独立验证 admissible=true

## 实际命令与输出

### 前史路线：建立同一起点

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/forensics-prehistory/controller-state.json
```

### 事前签订前史封存产品（失败后不可改、不可补签）

`$ python3 -m museum_update --state-dir <state> fbox contract M2 --product prehistory --by dev-a`

```text
🔒 事前封存合同已签：M2 路线=prehistory（触发即封三格前史+失败）；失败后不可改、不可补签。
```

### 真实安装：留下换包、换组件封件

`$ python3 -m museum_update --state-dir <state> install orders/M2-gen6.json`

```text
✅ 安装单 TICKET-M2-G6-001 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 失败瞬间封匣：三格前史 + 失败事件

`$ python3 -m museum_update --state-dir <state> boot M2 --result fail --note 第一次试启失败（事故触发）`

```text
↩️ 试启失败后已按持久回退条件恢复到旧槽，恢复自检通过。
# M2（乙机 / YI-0002）

- 当前状态: **第六代自检失败，已原地恢复到第五代** (`rolled_back_gen5`)
- 解释: M2 最终实际运行第 5 代（失败后已恢复）；尚未烧桥。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=a, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=failed, last_result=fail, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 0
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败:
  - 班0 b槽/第6代 回执 R-M2-0002: 第一次试启失败（事故触发）

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=fail (sig 508070610ad3…)；第一次试启失败（事故触发）
- R-M2-0003 班0 a槽 第5代 recovery_self_check=pass (sig 3d8e94a31399…)；控制器切回旧槽后的恢复自检

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #7 [rollback_selected] 已选择切回 a 槽第 5 代；恢复自检回执尚未留下。
- 班0 #8 [rollback_recovery] 满足有据可查的回退条件：已切回 a 槽第 5 代，恢复自检通过，服务保留。
```

### 查看四格匣：前史匣已封，后续回执进新匣

`$ python3 -m museum_update --state-dir <state> fbox boxes M2`

```text
匣 BOX-M2-001（M2）状态=sealed 写入次数=4
  格0: #1 package_change E-M2-00001 回执=-
  格1: #2 component_replace E-M2-00002 回执=-
  格2: #3 trial_boot E-M2-00003 回执=R-M2-0002
  格3: #4 boot_fail E-M2-00004 回执=R-M2-0002
匣 BOX-M2-002（M2）状态=live 写入次数=2
  格0: #5 rollback_select E-M2-00005 回执=-
  格1: #6 recovery_self_check E-M2-00006 回执=R-M2-0003
  格2: 空
  格3: 空
```

### 受托说明：可签准备动作次序，恢复项只能记未观察

`$ python3 -m museum_update --state-dir <state> fbox statement CASE-M2-001`

```text
📝 说明 STMT-0001 案号=CASE-M2-001 路线=prehistory：可签出
  - package_before_component: success
  - component_before_trial: success
  - recovery_to_allowed_slot: unobserved
```

### 看过结果后改合同：拒绝

`$ python3 -m museum_update --state-dir <state> fbox contract M2 --product consequence --by dev-late`

```text
错误: M2 已在事前签订 prehistory 封存合同；客户不得在看过后续结果后改合同
```

### 后果路线：建立同一起点

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/forensics-consequence/controller-state.json
```

### 事前签订后果封存产品

`$ python3 -m museum_update --state-dir <state> fbox contract M2 --product consequence --by dev-b`

```text
🔒 事前封存合同已签：M2 路线=consequence（保持取证至两项后续回执，较早准备会被覆盖）；失败后不可改、不可补签。
```

### 真实安装

`$ python3 -m museum_update --state-dir <state> install orders/M2-gen6.json`

```text
✅ 安装单 TICKET-M2-G6-001 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 失败并选择回退后真实断电：恢复自检回执尚未留下

`$ python3 -m museum_update --state-dir <state> boot M2 --result fail --power-loss-after rollback_selected`

```text
⚡ 模拟断电发生在 `rollback_selected`；回退选择已落盘，恢复自检回执尚未留下。
   临时电源恢复后运行: python -m museum_update --state-dir /workspace/state/forensics-consequence recover M2
```

### 断电时格内只有回退选择、没有恢复自检；最早换包已被覆盖

`$ python3 -m museum_update --state-dir <state> fbox boxes M2`

```text
匣 BOX-M2-001（M2）状态=live 写入次数=5
  格0: #5 rollback_select E-M2-00005 回执=-
  格1: #2 component_replace E-M2-00002 回执=-
  格2: #3 trial_boot E-M2-00003 回执=R-M2-0002
  格3: #4 boot_fail E-M2-00004 回执=R-M2-0002
  覆盖: 格0 旧封件 E-M2-00001 被循环覆写
```

### 临时电源恢复后补做恢复自检，留下成功回执（这才完成恢复业务）

`$ python3 -m museum_update --state-dir <state> recover M2`

```text
↩️ M2 恢复自检回执 R-M2-0003 已留下；只有该成功回执才能证明恢复到允许启动的槽。
```

### 受托说明：恢复=证实成功；最早两项次序=未观察（不补发次序证明）

`$ python3 -m museum_update --state-dir <state> fbox statement CASE-M2-001`

```text
📝 说明 STMT-0001 案号=CASE-M2-001 路线=consequence：可签出
  - package_before_component: unobserved
  - component_before_trial: unobserved
  - recovery_to_allowed_slot: success
  - recovery_receipt_id: R-M2-0003
```

### 事故席登记承保 M2 后果路线的保单（免赔 1000）

`$ python3 -m museum_update --state-dir <state> fbox policy POL-M2-C M2 --route consequence --deductible 1000 --limit 50000`

```text
🏦 事故席登记保单 POL-M2-C：承保 M2 的 consequence 路线，免赔=1000 限额=50000
```

### 另一张只承保 M3 的保单

`$ python3 -m museum_update --state-dir <state> fbox policy POL-M3-C M3 --route consequence`

```text
🏦 事故席登记保单 POL-M3-C：承保 M3 的 consequence 路线，免赔=0 限额=1000000
```

### 按约封存且原件可验：实付 19000

`$ python3 -m museum_update --state-dir <state> fbox claim CASE-M2-001 POL-M2-C --loss 20000`

```text
💼 赔案 CLAIM-0001：证据可验=True 状态=paid 实付=19000；按约封存、原件可验、机器与路线均匹配
```

### 换成只保 M3 的保单：证据仍可验，但赔款不能付

`$ python3 -m museum_update --state-dir <state> fbox claim CASE-M2-001 POL-M3-C --loss 20000`

```text
💼 赔案 CLAIM-0002：证据可验=True 状态=denied 实付=0；保单只承保 M3，本案机为 M2
```

### 下班清运：导出自带封件与封匣清单的独立封套

`$ python3 -m museum_update --state-dir <state> fbox clear CASE-M2-001 --json`

```text
{
  "box": {
    "allocations": [
      {
        "at": "2026-11-29T07:31:30+00:00",
        "machine": "M2",
        "reason": "收录 package_change"
      }
    ],
    "box_id": "BOX-M2-001",
    "capacity": 4,
    "cells": [
      {
        "cell": 0,
        "envelope": {
          "at": "2026-11-29T07:31:30+00:00",
          "envelope_id": "E-M2-00005",
          "kind": "rollback_select",
          "machine": "M2",
          "payload": {
            "failed_receipt_id": "R-M2-0002",
            "from_slot": "b",
            "reason": "旧槽完好且防回滚地板/停用班点仍允许旧代次",
            "to_generation": 5,
            "to_slot": "a"
          },
          "receipt_id": null,
          "schema": "museum-forensic-envelope/v1",
          "seal": "3b7c7e5884536a6c69c8eeb3be716b41a0d249cb75096a95def199c588c2c801",
          "seq": 5
        },
        "seq": 5
      },
      {
        "cell": 1,
        "envelope": {
          "at": "2026-11-29T07:31:30+00:00",
          "envelope_id": "E-M2-00006",
          "kind": "recovery_self_check",
          "machine": "M2",
          "payload": {
            "failed_receipt_id": "R-M2-0002",
            "generation": 5,
            "recovery_receipt_id": "R-M2-0003",
            "result": "pass",
            "shift": 0,
            "slot": "a"
          },
          "receipt_id": "R-M2-0003",
          "schema": "museum-forensic-envelope/v1",
          "seal": "2bbbe8ba3bf8c7ffd36417edd7d4ecda2ac5a12c3e04a6fd2e7ce112bf85ac31",
          "seq": 6
        },
        "seq": 6
      },
      {
        "cell": 2,
        "envelope": {
          "at": "2026-11-29T07:31:30+00:00",
          "envelope_id": "E-M2-00003",
          "kind": "trial_boot",
          "machine": "M2",
          "payload": {
            "generation": 6,
            "order_id": "TICKET-M2-G6-001",
            "result": "fail",
            "shift": 0,
            "slot": "b"
          },
          "receipt_id": "R-M2-0002",
          "schema": "museum-forensic-envelope/v1",
          "seal": "64a4cf25caaa822cff0523bce69ce23bb9e43dd598d0bb0d1e57e14af6c51887",
          "seq": 3
        },
        "seq": 3
      },
      {
        "cell": 3,
        "envelope": {
          "at": "2026-11-29T07:31:30+00:00",
          "envelope_id": "E-M2-00004",
          "kind": "boot_fail",
          "machine": "M2",
          "payload": {
            "generation": 6,
            "note": "",
            "order_id": "TICKET-M2-G6-001",
            "result": "fail",
            "shift": 0,
            "slot": "b"
          },
          "receipt_id": "R-M2-0002",
          "schema": "museum-forensic-envelope/v1",
          "seal": "fd75a47f2f5eec9d5ce2f9bb8b1ca69cfb7e78613c969241d3302f0eb1057aa3",
          "seq": 4
        },
        "seq": 4
      }
    ],
    "machine": "M2",
    "opened_at": "2026-11-29T07:31:30+00:00",
    "opened_reason": "收录 package_change",
    "overwrites": [
      {
        "at": "2026-11-29T07:31:30+00:00",
        "cell": 0,
        "overwritten_envelope_id": "E-M2-00001",
        "total_writes": 4
      },
      {
        "at": "2026-11-29T07:31:30+00:00",
        "cell": 1,
        "overwritten_envelope_id": "E-M2-00002",
        "total_writes": 5
      }
    ],
    "seal_manifest": {
      "box_id": "BOX-M2-001",
      "case_id": "CASE-M2-001",
      "cells": [
        {
          "cell": 0,
          "envelope_id": "E-M2-00005",
          "seq": 5
        },
        {
          "cell": 1,
          "envelope_id": "E-M2-00006",
          "seq": 6
        },
        {
          "cell": 2,
          "envelope_id": "E-M2-00003",
          "seq": 3
        },
        {
          "cell": 3,
          "envelope_id": "E-M2-00004",
          "seq": 4
        }
      ],
      "machine": "M2",
      "schema": "museum-forensic-box-seal/v1",
      "seal": "e4596a7b28b628ef3a3eb5b26e707f6afdd0d462b2c718156c0be67175537456",
      "sealed_at": "2026-11-29T07:31:30+00:00"
    },
    "sealed_case_id": "CASE-M2-001",
    "status": "sealed",
    "total_writes": 6,
    "write_cursor": 2
  },
  "bundle_digest": "sha256:dea532affdd0e014ec71cd7f3370e661c2ccd98e7d7d4dcdf4e32e4911d4522f",
  "case": {
    "box_id": "BOX-M2-001",
    "case_id": "CASE-M2-001",
    "machine": "M2",
    "opened_at": "2026-11-29T07:31:30+00:00",
    "product": "consequence",
    "sealed_at": "2026-11-29T07:31:30+00:00",
    "status": "sealed",
    "trigger_envelope_id": "E-M2-00004",
    "trigger_receipt_id": "R-M2-0002"
  },
  "exported_at": "2026-11-29T07:31:31+00:00",
  "schema": "museum-custody-bundle/v1"
}
```

### 另一进程独立验封：不读原机日志，逐封件与封匣清单验签

`$ python3 -m museum_update --state-dir <state> fbox verify-bundle /workspace/state/forensics-consequence/custody-bundle.json`

```text
{
  "admissible": true,
  "all_envelope_seals_ok": true,
  "box_manifest_ok": true,
  "box_status": "sealed",
  "bundle_digest_ok": true,
  "envelopes": [
    {
      "cell": 0,
      "envelope_id": "E-M2-00005",
      "kind": "rollback_select",
      "seal_ok": true
    },
    {
      "cell": 1,
      "envelope_id": "E-M2-00006",
      "kind": "recovery_self_check",
      "seal_ok": true
    },
    {
      "cell": 2,
      "envelope_id": "E-M2-00003",
      "kind": "trial_boot",
      "seal_ok": true
    },
    {
      "cell": 3,
      "envelope_id": "E-M2-00004",
      "kind": "boot_fail",
      "seal_ok": true
    }
  ],
  "machine_consistent": true
}
```

### 事实说明查询

`$ python3 -m museum_update --state-dir <state> fbox statements`

```text
STMT-0001 案=CASE-M2-001 路线=consequence 签出=True 事实={'component_before_trial': 'unobserved', 'package_before_component': 'unobserved', 'recovery_receipt_id': 'R-M2-0003', 'recovery_to_allowed_slot': 'success'}
```

### 已付/拒赔账查询（与说明分开）

`$ python3 -m museum_update --state-dir <state> fbox claims --json`

```text
[
  {
    "case_id": "CASE-M2-001",
    "claim_id": "CLAIM-0001",
    "evidence_verifiable": true,
    "filed_at": "2026-11-29T07:31:31+00:00",
    "filed_by": "claims-desk",
    "loss_amount": 20000,
    "machine_match": true,
    "paid_amount": 19000,
    "policy_id": "POL-M2-C",
    "reason": "按约封存、原件可验、机器与路线均匹配",
    "route_match": true,
    "status": "paid"
  },
  {
    "case_id": "CASE-M2-001",
    "claim_id": "CLAIM-0002",
    "evidence_verifiable": true,
    "filed_at": "2026-11-29T07:31:31+00:00",
    "filed_by": "claims-desk",
    "loss_amount": 20000,
    "machine_match": false,
    "paid_amount": 0,
    "policy_id": "POL-M3-C",
    "reason": "保单只承保 M3，本案机为 M2",
    "route_match": true,
    "status": "denied"
  }
]
```
