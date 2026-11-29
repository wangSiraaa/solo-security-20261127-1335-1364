# 封存见证与借片窗口：从两馆封存到唯一借用件

本记录由 `scripts/witness_borrow_demo.py` 通过真实 CLI 实际执行生成。两台馆内离线控制器各自安装一种见证头；封存单以真实成功开机为根；借片窗口只凭可核对证据定先后。

## 自动核对点

- ✅ 第一对：钟头范围不交叠，证据可定甲在先，签发借用件
- ✅ 第一对：母版已借出，唯一借用件存在
- ✅ 第一对：收件顺序仅记录、不作证据
- ✅ 第二对：时间交叠，无交换消息时不能定序，保留双方申领
- ✅ 第二对：未决时母版留在库，未签出
- ✅ 放宽校准界限后，原本可发的第一对变为未决
- ✅ 地域不涵盖时仍可查先后（甲先），但不得签出母版
- ✅ 地域不符时母版留在库
- ✅ 接力头：两条未汇合链不能定序，未决
- ✅ 接力头：未决时母版留在库
- ✅ 接力头：可核对前序关系，签出实件且甲在先
- ✅ 撤去前序收条后，原本可发的第二对回到未决
- ✅ 回退后乙机拥有新的成功开机身份
- ✅ 第二入口：新底片在回退重启后仍可签发并借出
- ✅ 第二入口：乙馆的新开机身份被绑定
- ✅ 借用已生效后迟到的单保留申领、母版不重借
- ✅ 凭单号可查回借用件及其申领对

## 实际命令与输出

### 建立三台模拟机；甲机已有一次第六代成功开机身份

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/witness-borrow/controller-state.json
```

### M2 写入获准第六代并试启

`$ python3 -m museum_update --state-dir <state> install /workspace/state/order-M2-g6.json`

```text
✅ 安装单 TICKET-M2-G6 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --note 试启合格，进入工作状态`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M2 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig b939779b16af…)；试启合格，进入工作状态

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

### 开馆前甲、乙两馆都选用同一套钟头服务（漂移上限 1 刻度）

`$ python3 -m museum_update --state-dir <state> witness-install M1 --service clock --drift-bound 1 --json`

```text
{
  "calibration": {
    "trusted_at_local_tick": 0.0,
    "trusted_at_utc": "2026-11-29T05:02:58+00:00",
    "trusted_from_shift": 0
  },
  "drift_bound": 1.0,
  "drift_unit": "ticks",
  "installed_at": "2026-11-29T05:02:58+00:00",
  "machine": "M1",
  "relay_counter": 0,
  "service": "clock"
}
```

### 乙馆安装同型钟头

`$ python3 -m museum_update --state-dir <state> witness-install M2 --service clock --drift-bound 1 --json`

```text
{
  "calibration": {
    "trusted_at_local_tick": 0.0,
    "trusted_at_utc": "2026-11-29T05:02:58+00:00",
    "trusted_from_shift": 0
  },
  "drift_bound": 1.0,
  "drift_unit": "ticks",
  "installed_at": "2026-11-29T05:02:58+00:00",
  "machine": "M2",
  "relay_counter": 0,
  "service": "clock"
}
```

### 登记当期首展借约：涵盖甲、乙两馆

`$ python3 -m museum_update --state-dir <state> loan-register LOAN-A --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --territory 甲馆 --territory 乙馆`

```text
📜 已登记借约 LOAN-A，使用地域=['甲馆', '乙馆']
```

### 登记实际在库的唯一母版

`$ python3 -m museum_update --state-dir <state> master-register MASTER-A --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`

```text
🗄️ 已登记母版 MASTER-A（vault）
```

### 甲馆封存（本地刻度 11，可能时间 10–12）

`$ python3 -m museum_update --state-dir <state> seal M1 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --local-tick 11 --note 甲馆封存（本地刻度 11，可能时间 10–12）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M1-0001",
    "receipt_signature": "c34bd80821493b6ea8c66e514c77518e1e48637e08ae75ec8443544401d0e5d5",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 11.0,
    "kind": "clock",
    "possible_high": 12.0,
    "possible_low": 10.0,
    "possible_range": [
      10.0,
      12.0
    ]
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:58+00:00",
  "machine": "M1",
  "note": "甲馆封存（本地刻度 11，可能时间 10–12）",
  "schema": "museum-seal/v1",
  "seal_id": "S-2e2e517ee17d01a9",
  "service": "clock",
  "shift": 0,
  "signature": "9fb8b59883e2a040de3c4abe9e7f1895c29f489448b985adb47f93922f024321",
  "status": "sealed"
}
```

### 乙馆封存（本地刻度 21，可能时间 20–22）

`$ python3 -m museum_update --state-dir <state> seal M2 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --local-tick 21 --note 乙馆封存（本地刻度 21，可能时间 20–22）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M2-0002",
    "receipt_signature": "b939779b16afb11a58f1f80e6c78ae8bf20a6ad1e77a7a8e41611fd8f21e777c",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 21.0,
    "kind": "clock",
    "possible_high": 22.0,
    "possible_low": 20.0,
    "possible_range": [
      20.0,
      22.0
    ]
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:58+00:00",
  "machine": "M2",
  "note": "乙馆封存（本地刻度 21，可能时间 20–22）",
  "schema": "museum-seal/v1",
  "seal_id": "S-9645db9f2ccfab72",
  "service": "clock",
  "shift": 0,
  "signature": "f9d79a6327ff48f08c8d9878030898358bfb47265fc94cc4180aa36e7ce5fb22",
  "status": "sealed"
}
```

### 第一对：两馆之间没有人传过收条；收件先后为 乙→甲，但不作证据

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-A1 --seal-a S-2e2e517ee17d01a9 --seal-b S-9645db9f2ccfab72 --loan LOAN-A --master MASTER-A --venue 甲馆 --json --arrive 乙 --arrive 甲 --note 第一对：两馆之间没有人传过收条；收件先后为 乙→甲，但不作证据`

```text
{
  "arrival_order": [
    "乙",
    "甲"
  ],
  "arrival_order_is_evidence": false,
  "borrow_slip": {
    "early_machine": "M1",
    "early_seal": "S-2e2e517ee17d01a9",
    "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "issued_at": "2026-11-29T05:02:58+00:00",
    "late_machine": "M2",
    "late_seal": "S-9645db9f2ccfab72",
    "loan_id": "LOAN-A",
    "master_id": "MASTER-A",
    "ordering_reason": "A 的可信范围上界 12.0 < B 的下界 20.0",
    "pair_id": "PAIR-A1",
    "schema": "museum-borrow-slip/v1",
    "sequence": 1,
    "shift": 0,
    "signature": "f7c527c39f09d5fba656e3db57d078683586388c4a906cf933ae8dd39f3cc784",
    "slip_id": "BORROW-PAIR-A1",
    "unique": true,
    "venue": "甲馆"
  },
  "loan_id": "LOAN-A",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "甲馆",
    "loan_slip": "BORROW-PAIR-A1",
    "master_id": "MASTER-A",
    "status": "on_loan"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的可信范围上界 12.0 < B 的下界 20.0",
    "witness": "甲先"
  },
  "override": null,
  "pair_id": "PAIR-A1",
  "reason": "证据可定 M1 在先，母版在库且借约涵盖该地域，签发唯一借用件",
  "seals": [
    "S-2e2e517ee17d01a9",
    "S-9645db9f2ccfab72"
  ],
  "status": "issued",
  "venue": "甲馆"
}
```

### 另登记一份仍在库的母版，用于观察未决时母版是否留库

`$ python3 -m museum_update --state-dir <state> master-register MASTER-A2 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`

```text
🗄️ 已登记母版 MASTER-A2（vault）
```

### 甲馆封存（本地刻度 31.5，可能 30.5–32.5）

`$ python3 -m museum_update --state-dir <state> seal M1 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --local-tick 31.5 --note 甲馆封存（本地刻度 31.5，可能 30.5–32.5）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M1-0001",
    "receipt_signature": "c34bd80821493b6ea8c66e514c77518e1e48637e08ae75ec8443544401d0e5d5",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 31.5,
    "kind": "clock",
    "possible_high": 32.5,
    "possible_low": 30.5,
    "possible_range": [
      30.5,
      32.5
    ]
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:58+00:00",
  "machine": "M1",
  "note": "甲馆封存（本地刻度 31.5，可能 30.5–32.5）",
  "schema": "museum-seal/v1",
  "seal_id": "S-2841be98be08bcd4",
  "service": "clock",
  "shift": 0,
  "signature": "5f00c67da94c3faaca0c5fd0a37fec554454f58de1413944b7acb668d3440463",
  "status": "sealed"
}
```

### 乙馆封存（本地刻度 31.5；与甲时间范围交叠）

`$ python3 -m museum_update --state-dir <state> seal M2 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --local-tick 31.5 --note 乙馆封存（本地刻度 31.5；与甲时间范围交叠）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M2-0002",
    "receipt_signature": "b939779b16afb11a58f1f80e6c78ae8bf20a6ad1e77a7a8e41611fd8f21e777c",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 31.5,
    "kind": "clock",
    "possible_high": 32.5,
    "possible_low": 30.5,
    "possible_range": [
      30.5,
      32.5
    ]
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:58+00:00",
  "machine": "M2",
  "note": "乙馆封存（本地刻度 31.5；与甲时间范围交叠）",
  "schema": "museum-seal/v1",
  "seal_id": "S-a7602c8f68e6b48d",
  "service": "clock",
  "shift": 0,
  "signature": "08480a1efb3d6f233e2d16358e7e67484913f1152fa2c0a74ef6d7ad2c438cfc",
  "status": "sealed"
}
```

### 第二对：两馆时间范围都落在 30–33，双方都能查到未决及原因

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-A2 --seal-a S-2841be98be08bcd4 --seal-b S-a7602c8f68e6b48d --loan LOAN-A --master MASTER-A2 --venue 甲馆 --json --note 第二对：两馆时间范围都落在 30–33，双方都能查到未决及原因`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": null,
  "loan_id": "LOAN-A",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "vault",
    "loan_slip": null,
    "master_id": "MASTER-A2",
    "status": "in_vault"
  },
  "ordering": {
    "earlier": "undetermined",
    "reason": "时间范围交叠：A=[30.5,32.5] B=[30.5,32.5]，没有交换消息时不能凭钟头分出先后"
  },
  "override": null,
  "pair_id": "PAIR-A2",
  "reason": "时间范围交叠：A=[30.5,32.5] B=[30.5,32.5]，没有交换消息时不能凭钟头分出先后",
  "seals": [
    "S-2841be98be08bcd4",
    "S-a7602c8f68e6b48d"
  ],
  "status": "pending",
  "venue": "甲馆"
}
```

### 反事实一：仅放宽校准界限，使第一对两段时间交叠

`$ python3 -m museum_update --state-dir <state> pair-whatif S-2e2e517ee17d01a9 S-9645db9f2ccfab72 --clock-drift 6 --json`

```text
{
  "earlier": "undetermined",
  "reason": "时间范围交叠：A=[5.0,17.0] B=[15.0,27.0]，没有交换消息时不能凭钟头分出先后"
}
```

### 反事实二：保持原证据，另立一份不涵盖甲馆的当期借约

`$ python3 -m museum_update --state-dir <state> loan-register LOAN-A-NARROW --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --territory 乙馆`

```text
📜 已登记借约 LOAN-A-NARROW，使用地域=['乙馆']
```

### 同一对封存单、可定甲在先，但借约地域不涵盖甲馆

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-A3 --seal-a S-2e2e517ee17d01a9 --seal-b S-9645db9f2ccfab72 --loan LOAN-A-NARROW --master MASTER-A2 --venue 甲馆 --json --note 同一对封存单、可定甲在先，但借约地域不涵盖甲馆`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": null,
  "loan_id": "LOAN-A-NARROW",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "vault",
    "loan_slip": null,
    "master_id": "MASTER-A2",
    "status": "in_vault"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的可信范围上界 12.0 < B 的下界 20.0",
    "witness": "甲先"
  },
  "override": {
    "at": "2026-11-29T05:02:58+00:00",
    "by": "museum-contract",
    "kind": "territory_excluded",
    "master_left_in_vault": true,
    "reason": "借约使用地域 ['乙馆'] 不涵盖申领场馆 甲馆，可查先后但不得签出母版",
    "shift": 0,
    "testimony": {
      "earlier": "A",
      "reason": "A 的可信范围上界 12.0 < B 的下界 20.0",
      "witness": "甲先"
    }
  },
  "pair_id": "PAIR-A3",
  "reason": "借约使用地域 ['乙馆'] 不涵盖申领场馆 甲馆，可查先后但不得签出母版",
  "seals": [
    "S-2e2e517ee17d01a9",
    "S-9645db9f2ccfab72"
  ],
  "status": "pending",
  "venue": "甲馆"
}
```

### 另取干净状态演示接力头服务

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/witness-borrow-relay/controller-state.json
```

### M2 写入获准第六代并试启

`$ python3 -m museum_update --state-dir <state> install /workspace/state/order-M2-g6.json`

```text
✅ 安装单 TICKET-M2-G6 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --note 试启合格，进入工作状态`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M2 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig 4b4924354ba0…)；试启合格，进入工作状态

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

### 甲馆安装接力头（不签墙钟）

`$ python3 -m museum_update --state-dir <state> witness-install M1 --service relay`

```text
🔧 M1 已安装见证头: relay
```

### 乙馆安装同型接力头

`$ python3 -m museum_update --state-dir <state> witness-install M2 --service relay`

```text
🔧 M2 已安装见证头: relay
```

### 登记首展借约

`$ python3 -m museum_update --state-dir <state> loan-register LOAN-R --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --territory 甲馆 --territory 乙馆`

```text
📜 已登记借约 LOAN-R，使用地域=['甲馆', '乙馆']
```

### 登记在库母版

`$ python3 -m museum_update --state-dir <state> master-register MASTER-R --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa`

```text
🗄️ 已登记母版 MASTER-R（vault）
```

### 甲馆接力封存（链首）

`$ python3 -m museum_update --state-dir <state> seal M1 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --note 甲馆接力封存（链首）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M1-0001",
    "receipt_signature": "39553eb1d97aae279ee380a3ce55fe7a3364f09cd91cd814f688ce9977f9e647",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "chain_tail": null,
    "genesis": true,
    "kind": "relay",
    "prev_boot_receipt_id": null,
    "prev_digest": null,
    "prev_machine": null,
    "prev_seal_id": null,
    "relay_index": 1
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M1",
  "note": "甲馆接力封存（链首）",
  "schema": "museum-seal/v1",
  "seal_id": "S-be915e690b15a5ae",
  "service": "relay",
  "shift": 0,
  "signature": "bd112fd0028f9000885a3232a7548b3bfe8fe7e6c81d18637ecfb1c583acaff0",
  "status": "sealed"
}
```

### 乙馆接力封存（另一条链首，未读到甲）

`$ python3 -m museum_update --state-dir <state> seal M2 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --note 乙馆接力封存（另一条链首，未读到甲）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M2-0002",
    "receipt_signature": "4b4924354ba0c6e3bf5c868cdd73825b319c88f382a4df76b5586571da6581b8",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "chain_tail": null,
    "genesis": true,
    "kind": "relay",
    "prev_boot_receipt_id": null,
    "prev_digest": null,
    "prev_machine": null,
    "prev_seal_id": null,
    "relay_index": 1
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M2",
  "note": "乙馆接力封存（另一条链首，未读到甲）",
  "schema": "museum-seal/v1",
  "seal_id": "S-06de0d7dc2ddc358",
  "service": "relay",
  "shift": 0,
  "signature": "1b6b70d62f1a49d90a23a431b5fd16314ff73699f9ec03c1f160873dc28716bb",
  "status": "sealed"
}
```

### 第一对：两条从未汇合的链各走一步，不能比较

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-R1 --seal-a S-be915e690b15a5ae --seal-b S-06de0d7dc2ddc358 --loan LOAN-R --master MASTER-R --venue 甲馆 --json --note 第一对：两条从未汇合的链各走一步，不能比较`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": null,
  "loan_id": "LOAN-R",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "vault",
    "loan_slip": null,
    "master_id": "MASTER-R",
    "status": "in_vault"
  },
  "ordering": {
    "earlier": "undetermined",
    "reason": "两条接力链从未汇合，缺少可核对的前序关系，不能比较"
  },
  "override": null,
  "pair_id": "PAIR-R1",
  "reason": "两条接力链从未汇合，缺少可核对的前序关系，不能比较",
  "seals": [
    "S-be915e690b15a5ae",
    "S-06de0d7dc2ddc358"
  ],
  "status": "pending",
  "venue": "甲馆"
}
```

### 甲馆新封存（快递员取走实体收条）

`$ python3 -m museum_update --state-dir <state> seal M1 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --note 甲馆新封存（快递员取走实体收条）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M1-0001",
    "receipt_signature": "39553eb1d97aae279ee380a3ce55fe7a3364f09cd91cd814f688ce9977f9e647",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "chain_tail": null,
    "genesis": true,
    "kind": "relay",
    "prev_boot_receipt_id": null,
    "prev_digest": null,
    "prev_machine": null,
    "prev_seal_id": null,
    "relay_index": 2
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M1",
  "note": "甲馆新封存（快递员取走实体收条）",
  "schema": "museum-seal/v1",
  "seal_id": "S-ec7a650edf38b463",
  "service": "relay",
  "shift": 0,
  "signature": "488f9008a1480e44b141560792cacbfe6978315c72b813b917ed53a59a8d9937",
  "status": "sealed"
}
```

### 乙馆封存前先读到甲刚出的前一张收条

`$ python3 -m museum_update --state-dir <state> seal M2 --film sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa --json --previous-seal S-ec7a650edf38b463 --note 乙馆封存前先读到甲刚出的前一张收条`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M2-0002",
    "receipt_signature": "4b4924354ba0c6e3bf5c868cdd73825b319c88f382a4df76b5586571da6581b8",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "chain_tail": "S-ec7a650edf38b463",
    "genesis": false,
    "kind": "relay",
    "prev_boot_receipt_id": "R-M1-0001",
    "prev_digest": "sha256:ff31ae2cc4d8ed1654299e7801dd5387f8aba0d379641227657e7d7d1e4380b4",
    "prev_machine": "M1",
    "prev_seal_id": "S-ec7a650edf38b463",
    "relay_index": 2
  },
  "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M2",
  "note": "乙馆封存前先读到甲刚出的前一张收条",
  "schema": "museum-seal/v1",
  "seal_id": "S-fccc1906f0c561bf",
  "service": "relay",
  "shift": 0,
  "signature": "6cda969514f61fa4fe41d1259078498a4085f8c947a0faa71dc890b17d589f1f",
  "status": "sealed"
}
```

### 第二对：乙的封存员操作前实际拿到甲刚出的收条

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-R2 --seal-a S-ec7a650edf38b463 --seal-b S-fccc1906f0c561bf --loan LOAN-R --master MASTER-R --venue 甲馆 --json --note 第二对：乙的封存员操作前实际拿到甲刚出的收条`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": {
    "early_machine": "M1",
    "early_seal": "S-ec7a650edf38b463",
    "film_digest": "sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
    "issued_at": "2026-11-29T05:02:59+00:00",
    "late_machine": "M2",
    "late_seal": "S-fccc1906f0c561bf",
    "loan_id": "LOAN-R",
    "master_id": "MASTER-R",
    "ordering_reason": "A 的签收摘要被 B 读取（B 前序=S-ec7a650edf38b463）",
    "pair_id": "PAIR-R2",
    "schema": "museum-borrow-slip/v1",
    "sequence": 1,
    "shift": 0,
    "signature": "2b971a981f969670e462350d054281c9e678f88c1f752ec35e094b7daf89c18a",
    "slip_id": "BORROW-PAIR-R2",
    "unique": true,
    "venue": "甲馆"
  },
  "loan_id": "LOAN-R",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "甲馆",
    "loan_slip": "BORROW-PAIR-R2",
    "master_id": "MASTER-R",
    "status": "on_loan"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的签收摘要被 B 读取（B 前序=S-ec7a650edf38b463）",
    "witness": "甲先"
  },
  "override": null,
  "pair_id": "PAIR-R2",
  "reason": "证据可定 M1 在先，母版在库且借约涵盖该地域，签发唯一借用件",
  "seals": [
    "S-ec7a650edf38b463",
    "S-fccc1906f0c561bf"
  ],
  "status": "issued",
  "venue": "甲馆"
}
```

### 反事实三：撤去乙实际收到的前序收条

`$ python3 -m museum_update --state-dir <state> pair-whatif S-ec7a650edf38b463 S-fccc1906f0c561bf --drop-predecessor --json`

```text
{
  "earlier": "undetermined",
  "reason": "两条接力链从未汇合，缺少可核对的前序关系，不能比较"
}
```

### 第二入口：记录一次掉电（本地计数可能重头开始）

`$ python3 -m museum_update --state-dir <state> power-loss M1 --note 第二入口前掉电，本地计数可能重头开始`

```text
⚡ 已记录 M1 掉电（累计 1 次）；开机身份改由持久成功启动台账认定。
```

### 乙机回退重启，产生新的成功开机身份

`$ python3 -m museum_update --state-dir <state> boot M2 --result fail --note 回退重启：第六代自检失败，切回第五代`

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
  - 班0 b槽/第6代 回执 R-M2-0003: 回退重启：第六代自检失败，切回第五代

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig b939779b16af…)；试启合格，进入工作状态
- R-M2-0003 班0 b槽 第6代 boot_self_check=fail (sig 8dcdfd7321a1…)；回退重启：第六代自检失败，切回第五代
- R-M2-0004 班0 a槽 第5代 recovery_self_check=pass (sig e152d0776bbe…)；控制器切回旧槽后的恢复自检

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班0 #9 [witness_installed] M2 开馆前安装经校验的 clock 见证头（漂移上限 1.0 ticks）
- 班0 #13 [seal_issued] M2 用 clock 见证头为底片封存，绑定真实成功开机 R-M2-0002（第 1 次成功开机身份）。
- 班0 #18 [seal_issued] M2 用 clock 见证头为底片封存，绑定真实成功开机 R-M2-0002（第 1 次成功开机身份）。
- 班0 #23 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #24 [rollback_recovery] 满足有据可查的回退条件：已切回 a 槽第 5 代，恢复自检通过，服务保留。
```

### 甲馆为新底片封存（掉电后用持久成功启动台账认定身份）

`$ python3 -m museum_update --state-dir <state> seal M1 --film sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb --json --local-tick 5 --note 甲馆为新底片封存（掉电后用持久成功启动台账认定身份）`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M1-0001",
    "receipt_signature": "c34bd80821493b6ea8c66e514c77518e1e48637e08ae75ec8443544401d0e5d5",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 5.0,
    "kind": "clock",
    "possible_high": 6.0,
    "possible_low": 4.0,
    "possible_range": [
      4.0,
      6.0
    ]
  },
  "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M1",
  "note": "甲馆为新底片封存（掉电后用持久成功启动台账认定身份）",
  "schema": "museum-seal/v1",
  "seal_id": "S-ae959971f5c433c0",
  "service": "clock",
  "shift": 0,
  "signature": "567d5d0c7683202200b91df80580892b8bd8b433900d6279bf1fed36e0b2cd7f",
  "status": "sealed"
}
```

### 乙馆回退后为新底片封存（新开机身份）

`$ python3 -m museum_update --state-dir <state> seal M2 --film sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb --json --local-tick 15 --note 乙馆回退后为新底片封存（新开机身份）`

```text
{
  "boot": {
    "approved_components": [],
    "epoch": 3,
    "generation": 5,
    "package_set_digest": "sha256:c7a665b226ace8ac36faa10d43d39158eae680b576fa151361453cd0b42c4f80",
    "receipt_id": "R-M2-0004",
    "receipt_signature": "e152d0776bbe94cf242bef951afb0f66798462f0710a34322b0848797a9f1894",
    "slot": "a",
    "slot_set_digest": "sha256:c7a665b226ace8ac36faa10d43d39158eae680b576fa151361453cd0b42c4f80"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 15.0,
    "kind": "clock",
    "possible_high": 16.0,
    "possible_low": 14.0,
    "possible_range": [
      14.0,
      16.0
    ]
  },
  "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M2",
  "note": "乙馆回退后为新底片封存（新开机身份）",
  "schema": "museum-seal/v1",
  "seal_id": "S-f121a130db5b238d",
  "service": "clock",
  "shift": 0,
  "signature": "b93e0360dcdd60d1c21e22963d5b29005cd82f6940cfc6bec12f94c5130f24bd",
  "status": "sealed"
}
```

`$ python3 -m museum_update --state-dir <state> loan-register LOAN-B --film sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb --territory 甲馆 --territory 乙馆`

```text
📜 已登记借约 LOAN-B，使用地域=['甲馆', '乙馆']
```

### 登记新底片的在库母版

`$ python3 -m museum_update --state-dir <state> master-register MASTER-B --film sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`

```text
🗄️ 已登记母版 MASTER-B（vault）
```

### 新底片的一对：甲 4–6 与乙 14–16 不交叠

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-B1 --seal-a S-ae959971f5c433c0 --seal-b S-f121a130db5b238d --loan LOAN-B --master MASTER-B --venue 乙馆 --json --note 新底片的一对：甲 4–6 与乙 14–16 不交叠`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": {
    "early_machine": "M1",
    "early_seal": "S-ae959971f5c433c0",
    "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "issued_at": "2026-11-29T05:02:59+00:00",
    "late_machine": "M2",
    "late_seal": "S-f121a130db5b238d",
    "loan_id": "LOAN-B",
    "master_id": "MASTER-B",
    "ordering_reason": "A 的可信范围上界 6.0 < B 的下界 14.0",
    "pair_id": "PAIR-B1",
    "schema": "museum-borrow-slip/v1",
    "sequence": 2,
    "shift": 0,
    "signature": "c2772eaad19f6cbe6099345c2b22a19f3fb642db22ec35623474e5bcf0db87dd",
    "slip_id": "BORROW-PAIR-B1",
    "unique": true,
    "venue": "乙馆"
  },
  "loan_id": "LOAN-B",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "乙馆",
    "loan_slip": "BORROW-PAIR-B1",
    "master_id": "MASTER-B",
    "status": "on_loan"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的可信范围上界 6.0 < B 的下界 14.0",
    "witness": "甲先"
  },
  "override": null,
  "pair_id": "PAIR-B1",
  "reason": "证据可定 M1 在先，母版在库且借约涵盖该地域，签发唯一借用件",
  "seals": [
    "S-ae959971f5c433c0",
    "S-f121a130db5b238d"
  ],
  "status": "issued",
  "venue": "乙馆"
}
```

### 甲馆：为已借出的底片再送一张新封存

`$ python3 -m museum_update --state-dir <state> seal M1 --film sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb --json --local-tick 40 --note 甲馆：为已借出的底片再送一张新封存`

```text
{
  "boot": {
    "approved_components": [
      {
        "name": "core",
        "path": "system/core.bin",
        "role": "system"
      },
      {
        "name": "selftest",
        "path": "system/selftest.bin",
        "role": "system"
      },
      {
        "name": "reader",
        "path": "components/reader.pack",
        "role": "companion"
      },
      {
        "name": "archive-index",
        "path": "components/index.pack",
        "role": "companion"
      },
      {
        "name": "fonts",
        "path": "components/fonts.pack",
        "role": "companion"
      }
    ],
    "epoch": 1,
    "generation": 6,
    "package_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb",
    "receipt_id": "R-M1-0001",
    "receipt_signature": "c34bd80821493b6ea8c66e514c77518e1e48637e08ae75ec8443544401d0e5d5",
    "slot": "b",
    "slot_set_digest": "sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 40.0,
    "kind": "clock",
    "possible_high": 41.0,
    "possible_low": 39.0,
    "possible_range": [
      39.0,
      41.0
    ]
  },
  "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M1",
  "note": "甲馆：为已借出的底片再送一张新封存",
  "schema": "museum-seal/v1",
  "seal_id": "S-605e784927eab866",
  "service": "clock",
  "shift": 0,
  "signature": "dab7e49ae696b581873a65204d2d8f0895673c5339b6f6a7bbbff320bc6acda3",
  "status": "sealed"
}
```

### 乙馆：为已借出的底片再送一张新封存

`$ python3 -m museum_update --state-dir <state> seal M2 --film sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb --json --local-tick 50 --note 乙馆：为已借出的底片再送一张新封存`

```text
{
  "boot": {
    "approved_components": [],
    "epoch": 3,
    "generation": 5,
    "package_set_digest": "sha256:c7a665b226ace8ac36faa10d43d39158eae680b576fa151361453cd0b42c4f80",
    "receipt_id": "R-M2-0004",
    "receipt_signature": "e152d0776bbe94cf242bef951afb0f66798462f0710a34322b0848797a9f1894",
    "slot": "a",
    "slot_set_digest": "sha256:c7a665b226ace8ac36faa10d43d39158eae680b576fa151361453cd0b42c4f80"
  },
  "evidence": {
    "calibration": {
      "trusted_at_local_tick": 0.0,
      "trusted_at_utc": "2026-11-29T05:02:58+00:00",
      "trusted_from_shift": 0
    },
    "drift_bound": 1.0,
    "drift_unit": "ticks",
    "elapsed_ticks": 50.0,
    "kind": "clock",
    "possible_high": 51.0,
    "possible_low": 49.0,
    "possible_range": [
      49.0,
      51.0
    ]
  },
  "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
  "issued_at": "2026-11-29T05:02:59+00:00",
  "machine": "M2",
  "note": "乙馆：为已借出的底片再送一张新封存",
  "schema": "museum-seal/v1",
  "seal_id": "S-e55e0b57eeb603c9",
  "service": "clock",
  "shift": 0,
  "signature": "61710bf7abc367705fdea6807ce284d4eb3231551ab23ed2e988f22248eebe12",
  "status": "sealed"
}
```

### 迟到的另一对：母版已借出，登记后不得重复借出

`$ python3 -m museum_update --state-dir <state> pair-submit PAIR-B2 --seal-a S-605e784927eab866 --seal-b S-e55e0b57eeb603c9 --loan LOAN-B --master MASTER-B --venue 乙馆 --json --note 迟到的另一对：母版已借出，登记后不得重复借出`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": null,
  "loan_id": "LOAN-B",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "乙馆",
    "loan_slip": "BORROW-PAIR-B1",
    "master_id": "MASTER-B",
    "status": "on_loan"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的可信范围上界 41.0 < B 的下界 49.0",
    "witness": "甲先"
  },
  "override": null,
  "pair_id": "PAIR-B2",
  "reason": "母版 MASTER-B 已不在库，不能再次签出",
  "seals": [
    "S-605e784927eab866",
    "S-e55e0b57eeb603c9"
  ],
  "status": "pending",
  "venue": "乙馆"
}
```

### 出借馆凭本次单号 PAIR-B1 查回处理结果

`$ python3 -m museum_update --state-dir <state> lookup PAIR-B1 --json`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": {
    "early_machine": "M1",
    "early_seal": "S-ae959971f5c433c0",
    "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "issued_at": "2026-11-29T05:02:59+00:00",
    "late_machine": "M2",
    "late_seal": "S-f121a130db5b238d",
    "loan_id": "LOAN-B",
    "master_id": "MASTER-B",
    "ordering_reason": "A 的可信范围上界 6.0 < B 的下界 14.0",
    "pair_id": "PAIR-B1",
    "schema": "museum-borrow-slip/v1",
    "sequence": 2,
    "shift": 0,
    "signature": "c2772eaad19f6cbe6099345c2b22a19f3fb642db22ec35623474e5bcf0db87dd",
    "slip_id": "BORROW-PAIR-B1",
    "unique": true,
    "venue": "乙馆"
  },
  "kind": "pair",
  "loan_id": "LOAN-B",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "乙馆",
    "loan_slip": "BORROW-PAIR-B1",
    "master_id": "MASTER-B",
    "status": "on_loan"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的可信范围上界 6.0 < B 的下界 14.0",
    "witness": "甲先"
  },
  "override": null,
  "pair_id": "PAIR-B1",
  "reason": "证据可定 M1 在先，母版在库且借约涵盖该地域，签发唯一借用件",
  "seals": [
    "S-ae959971f5c433c0",
    "S-f121a130db5b238d"
  ],
  "status": "issued",
  "venue": "乙馆"
}
```

### 申请馆凭本次单号 PAIR-B1 查回处理结果

`$ python3 -m museum_update --state-dir <state> lookup PAIR-B1 --json`

```text
{
  "arrival_order": [],
  "arrival_order_is_evidence": false,
  "borrow_slip": {
    "early_machine": "M1",
    "early_seal": "S-ae959971f5c433c0",
    "film_digest": "sha256:bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
    "issued_at": "2026-11-29T05:02:59+00:00",
    "late_machine": "M2",
    "late_seal": "S-f121a130db5b238d",
    "loan_id": "LOAN-B",
    "master_id": "MASTER-B",
    "ordering_reason": "A 的可信范围上界 6.0 < B 的下界 14.0",
    "pair_id": "PAIR-B1",
    "schema": "museum-borrow-slip/v1",
    "sequence": 2,
    "shift": 0,
    "signature": "c2772eaad19f6cbe6099345c2b22a19f3fb642db22ec35623474e5bcf0db87dd",
    "slip_id": "BORROW-PAIR-B1",
    "unique": true,
    "venue": "乙馆"
  },
  "kind": "pair",
  "loan_id": "LOAN-B",
  "machines": [
    "M1",
    "M2"
  ],
  "master": {
    "holder": "乙馆",
    "loan_slip": "BORROW-PAIR-B1",
    "master_id": "MASTER-B",
    "status": "on_loan"
  },
  "ordering": {
    "earlier": "A",
    "reason": "A 的可信范围上界 6.0 < B 的下界 14.0",
    "witness": "甲先"
  },
  "override": null,
  "pair_id": "PAIR-B1",
  "reason": "证据可定 M1 在先，母版在库且借约涵盖该地域，签发唯一借用件",
  "seals": [
    "S-ae959971f5c433c0",
    "S-f121a130db5b238d"
  ],
  "status": "issued",
  "venue": "乙馆"
}
```

### 任一馆均可用申领对号查回第一对结果

`$ python3 -m museum_update --state-dir <state> pair-show PAIR-A1`

```text
✅ 申领对 PAIR-A1 状态=issued
   封存单: ['S-2e2e517ee17d01a9', 'S-9645db9f2ccfab72']
   收件顺序=['乙', '甲']（收件顺序不作先后证据）
   证据判定: A — A 的可信范围上界 12.0 < B 的下界 20.0
   母版: MASTER-A 状态=on_loan 持有=甲馆
   借用件: BORROW-PAIR-A1（唯一）
   结论: 证据可定 M1 在先，母版在库且借约涵盖该地域，签发唯一借用件
```
