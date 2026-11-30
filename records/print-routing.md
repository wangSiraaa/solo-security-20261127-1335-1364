# 打印去向审查：试启/回退/同代换包、奇偶分送、落点获准与签领点

本记录由 `scripts/print_routing_demo.py` 实际执行生成；票样与纸盒均为虚构的本地模拟。

## 自动核对点

- ✅ 奇数份作业成功出纸
- ✅ 偶数份作业因 Q 未获准被拒
- ✅ 被拒作业仍保留可查记录
- ✅ 被拒作业没有扣纸
- ✅ 更正后偶数份作业成功
- ✅ 更正后落点只有 P
- ✅ 外包版 1 份被暂存
- ✅ 外包版 2 份被暂存
- ✅ 审查命令返回 0
- ✅ 影响签结的落点可定位
- ✅ 未启动的表被拒绝打印

## 实际命令与输出

### 同一起点：甲机 6 代已成功试启，6 代转送表随之生效

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/print-routing/controller-state.json
```

### 甲机实际生效的转送表（仅因成功启动而生效）

`$ python3 -m museum_update --state-dir <state> dispatch M1`

```text
M1 生效转送表：第 6 代 @班0
   摘要=sha256:839fc2c9c781a0fb909b416e2dd709d3931cac445f8069784df56239cb0128e6
   - P → signing-room
   - Q → back-office
```

### 乙机写槽并切到试启槽，但尚未开机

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

### 尚未启动：乙机没有生效转送表，不能打印

`$ python3 -m museum_update --state-dir <state> dispatch M2`

```text
M2 当前没有已随成功启动生效的虚拟转送表。
```

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --note 乙机第一次试启合格`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M2 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:6951aadb073fa6c29…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 实际生效转送表: 第 6 代 @班0 （sha256:839fc2c9c…），纸盒→房间: {'P': 'signing-room', 'Q': 'back-office'}

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig 34be653cdc35…)；乙机第一次试启合格

## 班次时间线
- 班0 #4 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #5 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #6 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #7 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #8 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班0 #9 [dispatch_activated] M2 第 6 代虚拟转送表已随成功启动生效（sha256:839fc2c9c…）。
```

### 成功开机后，乙机 6 代转送表才生效

`$ python3 -m museum_update --state-dir <state> dispatch M2`

```text
M2 生效转送表：第 6 代 @班0
   摘要=sha256:839fc2c9c781a0fb909b416e2dd709d3931cac445f8069784df56239cb0128e6
   - P → signing-room
   - Q → back-office
```

### 蓝票 1 份（奇数）只去 P，获准并出收条

`$ python3 -m museum_update --state-dir <state> print inputs/job-blue-odd-1.json`

```text
✅ 作业 JOB-BLUE-ODD-1（BLUE-6 1 份）: printed
   生效转送表代次=6 落点=['P']
   全部落点均获准且命中签领点 signing-room；每盒出 1 存根，已扣纸并出具收条 PR-0001。
```

### 蓝票 2 份（偶数）落到后台 Q，落点未获准，拒绝且不清账

`$ python3 -m museum_update --state-dir <state> print inputs/job-blue-even-2.json`

```text
🚫 作业 JOB-BLUE-EVEN-2（BLUE-6 2 份）: rejected_unapproved_room
   生效转送表代次=6 落点=['P', 'Q']
   存在落点房间未获准：Q∈back-office；拒绝并保留柜面记录，不清账。
```

### 同代更正包：偶数份也只去 P

`$ python3 -m museum_update --state-dir <state> install orders/M1-gen6-fixed.json`

```text
✅ 安装单 TICKET-M1-G6-FIXED 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已切为试启槽，等待开机自检  b:6代  b  5  未烧  6代/pass@班0
M2  乙机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 更正表随成功启动生效

`$ python3 -m museum_update --state-dir <state> boot M1 --result pass --note 同代更正包试启合格`

```text
✅ 开机自检回执已记录。
# M1（甲机 / JIA-0001）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M1 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:be81f5ba6f0d269a4…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 2
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 实际生效转送表: 第 6 代 @班0 （sha256:6b3d0f0ae…），纸盒→房间: {'P': 'signing-room', 'Q': 'back-office'}
- 已受理打印作业:
  - JOB-BLUE-EVEN-2（BLUE-6 2 份）: rejected_unapproved_room 落点=['P', 'Q']
  - JOB-BLUE-ODD-1（BLUE-6 1 份）: printed 落点=['P']

## 历次试启动/恢复回执
- R-M1-0001 班0 b槽 第6代 trial=pass (sig e6e2b8f34306…)；起点前已见到的甲机第一次试启合格回执
- R-M1-0003 班0 b槽 第6代 boot_self_check=pass (sig a7cfde753e12…)；同代更正包试启合格

## 班次时间线
- 班0 #2 [trial_pass] 甲机第六代第一次试启自检通过，已登记接班；回旧版的桥仍在。
- 班0 #3 [dispatch_activated] M1 第 6 代虚拟转送表已随成功启动生效（sha256:839fc2c9c…）。
- 班0 #10 [print_printed] 打印作业 JOB-BLUE-ODD-1（BLUE-6 1 份）：全部落点均获准且命中签领点 signing-room；每盒出 1 存根，已扣纸并出具收条 PR-0001。
- 班0 #11 [print_rejected_unapproved_room] 打印作业 JOB-BLUE-EVEN-2（BLUE-6 2 份）：存在落点房间未获准：Q∈back-office；拒绝并保留柜面记录，不清账。
- 班0 #12 [install_verified] 安装单 TICKET-M1-G6-FIXED 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #13 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #14 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #15 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 2 次）。
- 班0 #16 [dispatch_activated] M1 第 6 代虚拟转送表已随成功启动生效（sha256:6b3d0f0ae…）。
```

`$ python3 -m museum_update --state-dir <state> dispatch M1`

```text
M1 生效转送表：第 6 代 @班0
   摘要=sha256:6b3d0f0aec91e1b64485bd98332621fb5eb18a5507b1588a04e0bca7045292ec
   - P → signing-room
   - Q → back-office
```

### 更正后偶数份可办：只到 P

`$ python3 -m museum_update --state-dir <state> print --machine M1 --job-id JOB-FIXED-EVEN-2 --ticket-kind BLUE-6 --count 2`

```text
✅ 作业 JOB-FIXED-EVEN-2（BLUE-6 2 份）: printed
   生效转送表代次=6 落点=['P']
   全部落点均获准且命中签领点 signing-room；每盒出 1 存根，已扣纸并出具收条 PR-0002。
```

### 再保留这套组件，只把 P 交给外包室

`$ python3 -m museum_update --state-dir <state> install orders/M1-gen6-ou.json`

```text
✅ 安装单 TICKET-M1-G6-OU 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已切为试启槽，等待开机自检  b:6代  b  5  未烧  6代/pass@班0
M2  乙机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

`$ python3 -m museum_update --state-dir <state> boot M1 --result pass --note 外包版试启合格`

```text
✅ 开机自检回执已记录。
# M1（甲机 / JIA-0001）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M1 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:13a973de5fd22762d…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 3
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 实际生效转送表: 第 6 代 @班0 （sha256:3b12b40d9…），纸盒→房间: {'P': 'outsource', 'Q': 'back-office'}
- 已受理打印作业:
  - JOB-BLUE-EVEN-2（BLUE-6 2 份）: rejected_unapproved_room 落点=['P', 'Q']
  - JOB-BLUE-ODD-1（BLUE-6 1 份）: printed 落点=['P']
  - JOB-FIXED-EVEN-2（BLUE-6 2 份）: printed 落点=['P']

## 历次试启动/恢复回执
- R-M1-0001 班0 b槽 第6代 trial=pass (sig e6e2b8f34306…)；起点前已见到的甲机第一次试启合格回执
- R-M1-0003 班0 b槽 第6代 boot_self_check=pass (sig a7cfde753e12…)；同代更正包试启合格
- R-M1-0004 班0 b槽 第6代 boot_self_check=pass (sig d053e091db25…)；外包版试启合格

## 班次时间线
- 班0 #2 [trial_pass] 甲机第六代第一次试启自检通过，已登记接班；回旧版的桥仍在。
- 班0 #3 [dispatch_activated] M1 第 6 代虚拟转送表已随成功启动生效（sha256:839fc2c9c…）。
- 班0 #10 [print_printed] 打印作业 JOB-BLUE-ODD-1（BLUE-6 1 份）：全部落点均获准且命中签领点 signing-room；每盒出 1 存根，已扣纸并出具收条 PR-0001。
- 班0 #11 [print_rejected_unapproved_room] 打印作业 JOB-BLUE-EVEN-2（BLUE-6 2 份）：存在落点房间未获准：Q∈back-office；拒绝并保留柜面记录，不清账。
- 班0 #12 [install_verified] 安装单 TICKET-M1-G6-FIXED 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #13 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #14 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #15 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 2 次）。
- 班0 #16 [dispatch_activated] M1 第 6 代虚拟转送表已随成功启动生效（sha256:6b3d0f0ae…）。
- 班0 #17 [print_printed] 打印作业 JOB-FIXED-EVEN-2（BLUE-6 2 份）：全部落点均获准且命中签领点 signing-room；每盒出 1 存根，已扣纸并出具收条 PR-0002。
- 班0 #18 [install_verified] 安装单 TICKET-M1-G6-OU 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #19 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #20 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #21 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 3 次）。
- 班0 #22 [dispatch_activated] M1 第 6 代虚拟转送表已随成功启动生效（sha256:3b12b40d9…）。
```

### 外包版 1 份：落点 P 在外包室，任何正数份都暂存

`$ python3 -m museum_update --state-dir <state> print --machine M1 --job-id JOB-OU-1 --ticket-kind BLUE-6 --count 1`

```text
🚫 作业 JOB-OU-1（BLUE-6 1 份）: rejected_unapproved_room
   生效转送表代次=6 落点=['P']
   存在落点房间未获准：P∈outsource；拒绝并保留柜面记录，不清账。
```

### 外包版 2 份：落点 P 在外包室，任何正数份都暂存

`$ python3 -m museum_update --state-dir <state> print --machine M1 --job-id JOB-OU-2 --ticket-kind BLUE-6 --count 2`

```text
🚫 作业 JOB-OU-2（BLUE-6 2 份）: rejected_unapproved_room
   生效转送表代次=6 落点=['P', 'Q']
   存在落点房间未获准：P∈outsource, Q∈back-office；拒绝并保留柜面记录，不清账。
```

### 运维复查：从导入的新表与作业找出影响签结的那一处落点

`$ python3 -m museum_update --state-dir <state> audit M1 --job-id JOB-OU-2 --graph packages/gen6-ou/files/config/dispatch.json`

```text
M1 切槽/转送表审查：
   生效转送表代次=6 摘要=sha256:3b12b40d96f9cc3ac75d01526356f2e793e5179250b2e942a0dc9d9f11a4b53e
   - 历史: {'activated': 'sha256:839fc2c9c781a0fb909b416e2dd709d3931cac445f8069784df56239cb0128e6', 'at': '2026-11-30T19:04:14+00:00', 'evidence': '成功启动后生效', 'generation': 6, 'machine': 'M1', 'shift': 0}
   - 历史: {'activated': 'sha256:6b3d0f0aec91e1b64485bd98332621fb5eb18a5507b1588a04e0bca7045292ec', 'at': '2026-11-30T19:04:15+00:00', 'evidence': '成功启动后生效', 'generation': 6, 'machine': 'M1', 'shift': 0}
   - 历史: {'activated': 'sha256:3b12b40d96f9cc3ac75d01526356f2e793e5179250b2e942a0dc9d9f11a4b53e', 'at': '2026-11-30T19:04:15+00:00', 'evidence': '成功启动后生效', 'generation': 6, 'machine': 'M1', 'shift': 0}
   作业 JOB-OU-2: rejected_unapproved_room（BLUE-6 2 份）
   决定签结的落点: {'kind': 'unapproved', 'room': 'outsource', 'tray': 'P'}
   导入表复核: rejected_unapproved_room / 决定落点 {'kind': 'unapproved', 'tray': 'P', 'room': 'outsource'}
```

### 丙机写槽并切换，但还没开机

`$ python3 -m museum_update --state-dir <state> install orders/M3-gen6.json`

```text
✅ 安装单 TICKET-M3-G6-001 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M3  丙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
```

### 还没成功启动的新表不能提前背书

`$ python3 -m museum_update --state-dir <state> print --machine M3 --job-id JOB-M3-EARLY --ticket-kind BLUE-6 --count 1`

```text
错误: M3 正切到试启槽等待开机；未经成功启动确认，不能打印
```
