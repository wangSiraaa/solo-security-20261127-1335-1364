# 验收演示：数据代次、权威介质、服务合同与掉电交接

本记录由 scripts/catalog_acceptance.py 实际执行生成。程序槽代次与数据代次分别记账。

## 自动核对点

- ✅ 五代旧台读到馆内条目为密封不可读
- ✅ 馆内阅览被明确拒办且不降级公开
- ✅ 拒办留痕没有签回单号
- ✅ 交接后权威仍是五代兼容簿
- ✅ 等效五代簿被拒绝
- ✅ 试运行结果标记为仅显示、无签单
- ✅ 转正前权威仍是五代簿
- ✅ 转正前馆内订单被拒
- ✅ 仅试显示不产生订单
- ✅ 真实出件存在 FULFILLED 签单
- ✅ 掉电后权威仍是五代
- ✅ 接续后权威切到六代新制簿
- ✅ 馆内席 S 取得 FULFILLED 签单
- ✅ 外借席 T 被拒
- ✅ 改身份后馆内件被拒
- ✅ 旧台读到密封而非公开
- ✅ 旧席请求被拒
- ✅ 已兑现的 O-S 签单在回退后原样保留
- ✅ 重复单返回原签单、不双发
- ✅ 五代等效账簿继续被拒

## 实际命令与输出

### 路线一：建立控制器与双槽起点

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/catalog/rollback-safe/controller-state.json
```

### 保回退合同：五代兼容簿成为唯一权威，馆内条目以密封哨兵保留

`$ python3 -m museum_update --state-dir <state> catalog-init --force --contract ROLLBACK_SAFE --entry P1:PUBLIC:普通公开展目 --entry S1:IN_LIBRARY:仅馆内阅览`

```text
✅ 现场业务数据已初始化：合同=ROLLBACK_SAFE，唯一权威=五代兼容簿
   展目数=2；权威指针: /workspace/state/catalog/rollback-safe/media/authority.json
```

### 五代旧台离线读馆内条目

`$ python3 -m museum_update --state-dir <state> offline-view M2 S1`

```text
🔌 离线读取: M2（5代程序）拿走 medium-v5-compatible → S1 密封不可读（失败关闭）
```

### 公开业务旧台照常承接

`$ python3 -m museum_update --state-dir <state> order-place O-PUB M2 P1 T`

```text
✅ 订单 O-PUB 已兑现：BR-0001 P1 → T（5代程序/5代权威）
```

### 馆内阅览在保回退合同下必须明确未承接

`$ python3 -m museum_update --state-dir <state> order-place O-INLIB M2 S1 S`

```text
🚫 订单 O-INLIB 未承接: 保回退合同只承接五代可无损表达的业务；馆内阅览明确未承接（不降级为公开）
```

### 保回退交接不转出权威

`$ python3 -m museum_update --state-dir <state> promote ROLLBACK_SAFE`

```text
✅ 交接阶段=committed；当前唯一权威=medium-v5-compatible（5代）
```

### 不得签发含馆内权利的五代等效簿

`$ python3 -m museum_update --state-dir <state> export-v5`

```text
错误: 不能签发五代等效账簿：以下展目含第五代无法表示的馆内阅览权利: S1
```

### 路线二：重建干净起点

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/catalog/new-ledger/controller-state.json
```

### 新制合同：起点权威仍是五代兼容簿

`$ python3 -m museum_update --state-dir <state> catalog-init --force --contract NEW_LEDGER --entry P1:PUBLIC:普通公开展目 --entry S1:IN_LIBRARY:仅馆内阅览`

```text
✅ 现场业务数据已初始化：合同=NEW_LEDGER，唯一权威=五代兼容簿
   展目数=2；权威指针: /workspace/state/catalog/new-ledger/media/authority.json
```

### 六代写槽并切换试启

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

### 六代接班（程序代次=6，数据代次仍=5）

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass`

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
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig b7a6546c5b33…)

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

### 六代新制簿落盘供试运行，权威不切换

`$ python3 -m museum_update --state-dir <state> trial-prepare`

```text
🧪 六代新制簿已写出供试运行（权威未切换）: sha256:713f253bbfa0b4ff89e9304cf2112382a59d340b1a9985b93775c2c210df0355
```

### 试运行仅显示馆内件

`$ python3 -m museum_update --state-dir <state> trial-read M2 S1 S`

```text
🧪 试运行仅显示: S1 → S 判定=ALLOW（未转正，无签回单）
```

### 未转正时馆内阅览不能确认真实出件

`$ python3 -m museum_update --state-dir <state> order-place O-TRIAL M2 S1 S`

```text
🚫 订单 O-TRIAL 未承接: 权威介质访问判定拒绝：展目 S1 的状态 IN_LIBRARY 对当前程序代次密封不可读；失败关闭
```

### 公开件 A：仅试显示

`$ python3 -m museum_update --state-dir <state> trial-read M2 P1 T`

```text
🧪 试运行仅显示: P1 → T 判定=ALLOW（未转正，无签回单）
```

### 公开件 B：正常入口确已出件

`$ python3 -m museum_update --state-dir <state> order-place PUB-REAL M2 P1 T`

```text
✅ 订单 PUB-REAL 已兑现：BR-0002 P1 → T（6代程序/5代权威）
```

### 权威指针原子切换前掉电

`$ python3 -m museum_update --state-dir <state> promote NEW_LEDGER --power-loss-after v5_frozen`

```text
⚡ 模拟掉电发生在权威交接阶段 `v5_frozen` 之后；旧权威仍有效，进度已落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/catalog/new-ledger catalog-resume
```

### 重上电按持久阶段接续转正

`$ python3 -m museum_update --state-dir <state> catalog-resume`

```text
🔁 掉电恢复后交接阶段=committed；唯一权威=medium-v6-new-ledger（6代）
```

### 馆内席 S 确实读到馆内件

`$ python3 -m museum_update --state-dir <state> order-place O-S M2 S1 S`

```text
✅ 订单 O-S 已兑现：BR-0003 S1 → S（6代程序/6代权威）
```

### 外借席 T 不得读馆内件

`$ python3 -m museum_update --state-dir <state> order-place O-T M2 S1 T`

```text
🚫 订单 O-T 未承接: 权威介质访问判定拒绝：馆内阅览不得外带：外借席无权读取
```

### 只把席 S 改成外借身份

`$ python3 -m museum_update --state-dir <state> seat-reassign S LENDING`

```text
✅ 席位 S 现身份=LENDING（活动槽未改动）
```

### 改身份后同一展目不可读

`$ python3 -m museum_update --state-dir <state> order-place O-S2 M2 S1 S`

```text
🚫 订单 O-S2 未承接: 权威介质访问判定拒绝：馆内阅览不得外带：外借席无权读取
```

### 恢复席 S 的馆内身份

`$ python3 -m museum_update --state-dir <state> seat-reassign S IN_HOUSE`

```text
✅ 席位 S 现身份=IN_HOUSE（活动槽未改动）
```

### 六代自检失败，按回退条件切回五代活动槽

`$ python3 -m museum_update --state-dir <state> boot M2 --result fail`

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
  - 班0 b槽/第6代 回执 R-M2-0003: 自检失败

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig b7a6546c5b33…)
- R-M2-0003 班0 b槽 第6代 boot_self_check=fail (sig 70024db3976d…)
- R-M2-0004 班0 a槽 第5代 recovery_self_check=pass (sig 9494a9244980…)；控制器切回旧槽后的恢复自检

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班0 #8 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #9 [rollback_recovery] 满足有据可查的回退条件：已切回 a 槽第 5 代，恢复自检通过，服务保留。
```

### 五代旧台从六代权威介质读馆内件

`$ python3 -m museum_update --state-dir <state> offline-view M2 S1`

```text
🔌 离线读取: M2（5代程序）拿走 medium-v6-new-ledger → S1 密封不可读（失败关闭）
```

### 旧席不能输出馆内权利

`$ python3 -m museum_update --state-dir <state> order-place O-OLD M2 S1 S`

```text
🚫 订单 O-OLD 未承接: 权威介质访问判定拒绝：展目 S1 的状态 IN_LIBRARY 对当前程序代次密封不可读；失败关闭
```

### 重复提交同一单

`$ python3 -m museum_update --state-dir <state> order-place O-S M2 S1 S`

```text
✅ 订单 O-S 已兑现：BR-0003 S1 → S（6代程序/6代权威）
```

### 回退后仍不能签发五代等效账簿

`$ python3 -m museum_update --state-dir <state> export-v5`

```text
错误: 不能签发五代等效账簿：以下展目含第五代无法表示的馆内阅览权利: S1
```
