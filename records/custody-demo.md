# 底片柜双机联锁与借簿排程：实际命令与输出

本记录由 `scripts/custody_demo.py` 实际执行生成。状态全部来自 CLI 与持久 JSON。

## 自动核对点

- ✅ 联锁在 A(X)/B(Y) 时具备独立见证
- ✅ NEG-1042 领片单被分配且锁定两站
- ✅ B 切回 X 旧槽后联锁闭合
- ✅ staff-chen 的领片申请仍在借簿且未丢弃
- ✅ B 回到 Y 槽后联锁恢复

## 实际命令与输出

### 同一起点：甲机第六代已过一次试启

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/custody/controller-state.json
```

### 核验家族按摘要登记：X 与 Y 各自独立

`$ python3 -m museum_update --state-dir <state> family-list`

```text
- X: 1 个摘要
    sha256:2dcbb3ac212962a1e54185548e0cab69e02089756f9ef6a0012b57a8a09e5012
- Y: 1 个摘要
    sha256:df2ace4eec7b2f3d7840d99fbf67fbc07f1ee07a42bd647e1e2ba488c48cb6c0
```

### 进入第 1 班，各机开始实际开机

`$ python3 -m museum_update --state-dir <state> advance-shift --by 1`

```text
🕘 已前进到第 1 班。
馆内终端本地更新控制器
逻辑班点: 第 1 班 / 统一停用点: 第 3 班 / 剩余班数: 2

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### A 机接班（X 家族）

`$ python3 -m museum_update --state-dir <state> boot M1 --result pass --note A 甲机以 X 家族核验件试启合格`

```text
✅ 开机自检回执已记录。
# M1（甲机 / JIA-0001）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M1 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 1 班；距第 3 班停用点还有 2 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 2
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 当班票:
  - DT-M1-S0 班0 b槽 第6代 包=ORD-G6-001 家族=['X']
  - DT-M1-S1 班1 b槽 第6代 包=ORD-G6-001 家族=['X']

## 历次试启动/恢复回执
- R-M1-0001 班0 b槽 第6代 trial=pass (sig 255b1f0f3a5a…)；起点前已见到的甲机第一次试启合格回执
- R-M1-0002 班1 b槽 第6代 boot_self_check=pass (sig 3f3783690651…)；A 甲机以 X 家族核验件试启合格

## 班次时间线
- 班0 #2 [trial_pass] 甲机第六代第一次试启自检通过，已登记接班；回旧版的桥仍在。
- 班1 #4 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 2 次）。
- 班1 #5 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
```

### B 乙机写入第六代 b 槽（携带 Y 家族核验件）

`$ python3 -m museum_update --state-dir <state> install orders/M2-gen6.json`

```text
✅ 安装单 TICKET-M2-G6-001 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 1 班 / 统一停用点: 第 3 班 / 剩余班数: 2

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班1
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### B 机接班（Y 家族）

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --note B 乙机以 Y 家族核验件试启合格`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M2 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 1 班；距第 3 班停用点还有 2 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 当班票:
  - DT-M2-S1 班1 b槽 第6代 包=TICKET-M2-G6-001 家族=['Y']

## 历次试启动/恢复回执
- R-M2-0003 班1 b槽 第6代 boot_self_check=pass (sig ac27fddef08f…)；B 乙机以 Y 家族核验件试启合格

## 班次时间线
- 班1 #6 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班1 #7 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班1 #8 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班1 #9 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班1 #10 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班1 #11 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
```

### 两张当班票：包、核验件与家族均可追索

`$ python3 -m museum_update --state-dir <state> ticket-list`

```text
- DT-M1-S0 班0 M1 b槽 家族=['X'] 未登记件=无
- DT-M1-S1 班1 M1 b槽 家族=['X'] 未登记件=无
- DT-M2-S1 班1 M2 b槽 家族=['Y'] 未登记件=无
```

### A(X)+B(Y) 家族毫无交集 → 具备独立见证

`$ python3 -m museum_update --state-dir <state> interlock`

```text
班1 联锁判定: ✅ 具备独立见证，可开柜 — 两张当班票的核验家族毫无交集，具备独立见证
  witness M1 DT-M1-S1 家族=['X']
  witness M2 DT-M2-S1 家族=['Y']
```

### 借簿登记：staff-zhou 想借 NEG-1042，可达 A、B 两站

`$ python3 -m museum_update --state-dir <state> loan-add --borrower staff-zhou --negative NEG-1042 --start 1 --end 2 --machines M1 M2`

```text
📒 登记领片单 LOAN-0001: staff-zhou 借 NEG-1042 时段[1,2) 可达机位=['M1', 'M2']（登记序号 1）
```

### 两站空着且都在可达范围，且具备独立见证 → 这份底片可领

`$ python3 -m museum_update --state-dir <state> loans-plan`

```text
班1 批次排程（联锁: 具备独立见证）
  🔒 已锁定 LOAN-0001 借主=staff-zhou 底片=NEG-1042 机位=['M1', 'M2'] 时段[1, 2] 独立见证=True
```

### 归还底片后释放两站

`$ python3 -m museum_update --state-dir <state> loan-return LOAN-0001`

```text
↩️ 已归还 LOAN-0001，释放机位: M1, M2
```

### B 在同一班切回仍使用 X 的旧槽

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --slot a --note B 切回旧槽，旧槽仍用 X 核验件`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第五代运行中（未烧桥，可回退）** (`gen5_active`)
- 解释: M2 最终实际运行第 5 代。
- 班点: 第 1 班；距第 3 班停用点还有 2 个计数单位
- 启动槽: active=a, trial=-, rollback=b
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 2
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 当班票:
  - DT-M2-S1 班1 a槽 第5代 包=FACTORY-GEN5 家族=['X']

## 历次试启动/恢复回执
- R-M2-0003 班1 b槽 第6代 boot_self_check=pass (sig ac27fddef08f…)；B 乙机以 Y 家族核验件试启合格
- R-M2-0004 班1 a槽 第5代 boot_self_check=pass (sig cbe0ea9cfb4e…)；B 切回旧槽，旧槽仍用 X 核验件

## 班次时间线
- 班1 #6 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班1 #7 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班1 #8 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班1 #9 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班1 #10 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班1 #11 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
- 班1 #12 [boot_pass] 第 5 代在 a 槽自检通过（连续合格 2 次）。
- 班1 #13 [takeover_registered] 非现役 a 槽开机合格，已登记第 5 代接班；旧 b 槽保留为原地回退。
- 班1 #14 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
```

### 两站自检都通过，但家族同为 X → 联锁闭合

`$ python3 -m museum_update --state-dir <state> interlock`

```text
班1 联锁判定: ⛔ 联锁保持闭合 — 可用当班票的家族彼此有交集，不能作为独立见证
```

### B 显式回到携带 Y 的第六代槽，联锁恢复

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --slot b --note B 切回携带 Y 的第六代槽`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M2 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 1 班；距第 3 班停用点还有 2 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 3
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 当班票:
  - DT-M2-S1 班1 b槽 第6代 包=TICKET-M2-G6-001 家族=['Y']

## 历次试启动/恢复回执
- R-M2-0003 班1 b槽 第6代 boot_self_check=pass (sig ac27fddef08f…)；B 乙机以 Y 家族核验件试启合格
- R-M2-0004 班1 a槽 第5代 boot_self_check=pass (sig cbe0ea9cfb4e…)；B 切回旧槽，旧槽仍用 X 核验件
- R-M2-0005 班1 b槽 第6代 boot_self_check=pass (sig d9ca3a785238…)；B 切回携带 Y 的第六代槽

## 班次时间线
- 班1 #6 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班1 #7 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班1 #8 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班1 #9 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班1 #10 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班1 #11 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
- 班1 #12 [boot_pass] 第 5 代在 a 槽自检通过（连续合格 2 次）。
- 班1 #13 [takeover_registered] 非现役 a 槽开机合格，已登记第 5 代接班；旧 b 槽保留为原地回退。
- 班1 #14 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
- 班1 #15 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 3 次）。
- 班1 #16 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班1 #17 [duty_ticket] 已在本班实际接班后签当班票，登记本次开机所采用的包、通过自检的核验件与家族。
```

### B 回到 Y 后 A(X)+B(Y) 再次具备独立见证

`$ python3 -m museum_update --state-dir <state> interlock`

```text
班1 联锁判定: ✅ 具备独立见证，可开柜 — 两张当班票的核验家族毫无交集，具备独立见证
  witness M1 DT-M1-S1 家族=['X']
  witness M2 DT-M2-S1 家族=['Y']
```

### staff-lin 长时段借用两站

`$ python3 -m museum_update --state-dir <state> loan-add --borrower staff-lin --negative NEG-2001 --start 1 --end 3 --machines M1 M2`

```text
📒 登记领片单 LOAN-0002: staff-lin 借 NEG-2001 时段[1,3) 可达机位=['M1', 'M2']（登记序号 2）
```

### staff-lin 的整单锁定两站

`$ python3 -m museum_update --state-dir <state> loans-plan`

```text
班1 批次排程（联锁: 具备独立见证）
  🔒 已锁定 LOAN-0002 借主=staff-lin 底片=NEG-2001 机位=['M1', 'M2'] 时段[1, 3] 独立见证=True
```

### staff-chen 又登记一份需要同一时段的整单

`$ python3 -m museum_update --state-dir <state> loan-add --borrower staff-chen --negative NEG-3003 --start 1 --end 2 --machines M1 M2`

```text
📒 登记领片单 LOAN-0003: staff-chen 借 NEG-3003 时段[1,2) 可达机位=['M1', 'M2']（登记序号 3）
```

### B 本时段已被 staff-lin 借出（仍运行 Y），staff-chen 的申请保留在借簿

`$ python3 -m museum_update --state-dir <state> loans-plan`

```text
班1 批次排程（联锁: 具备独立见证）
  本班没有可整单排程的领片申请。
  暂缓（保留在借簿）: LOAN-0003 —— 机位 M1,M2 已被未归还的领片单占用（保留申请，待还片后重排）
```

### 底片柜保管总览：家族、机位占用、借簿

`$ python3 -m museum_update --state-dir <state> custody`

```text
# 底片柜保管总览（第 1 班）

## 核验家族（按摘要登记）
- **X**：1 个核验件摘要
  - `sha256:2dcbb3ac212962a1e54185548e0cab69e02089756f9ef6a0012b57a8a09e5012`
- **Y**：1 个核验件摘要
  - `sha256:df2ace4eec7b2f3d7840d99fbf67fbc07f1ee07a42bd647e1e2ba488c48cb6c0`

## 机位占用
- M1 被领片单 LOAN-0002 占用
- M2 被领片单 LOAN-0002 占用

## 借簿领片记录
- LOAN-0001 借主=staff-zhou 底片=NEG-1042 时段[1,2) 可达机位=M1,M2 状态=returned 锁定=M1,M2
- LOAN-0002 借主=staff-lin 底片=NEG-2001 时段[1,3) 可达机位=M1,M2 状态=committed 锁定=M1,M2
- LOAN-0003 借主=staff-chen 底片=NEG-3003 时段[1,2) 可达机位=M1,M2 状态=pending 锁定=-

## 本班联锁判定
- ✅ 具备独立见证：两张当班票的核验家族毫无交集，具备独立见证
  - witness M1 DT-M1-S1 家族=['X']
  - witness M2 DT-M2-S1 家族=['Y']
```
