# 验收演示：退休维护员旧签单的承认、交付与两种档案服务

本记录由 `scripts/archive_demo.py` 实际执行生成。所有结论来自 CLI 与持久 JSON。甲在退休前第 1 班于乙机以第五代签下读档单；原纸签名不参与任何判定。

## 自动核对点

- ✅ 重复交付被拒（退出码 2）
- ✅ OLD-A 当时已受理
- ✅ OLD-B 当时已受理并被共同接下
- ✅ OLD-RET 根本越权
- ✅ OLD-NEW 根本越权
- ✅ OLD-LOST 补受理后当时已受理
- ✅ OLD-A 已兑一次
- ✅ OLD-B 未兑且委托已撤
- ✅ OLD-B 的委托已撤回
- ✅ 未租第二家服务
- ✅ 原档保留到第 5 班

## 实际命令与输出

### 建立三台模拟机同一起点

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/archive-demo/controller-state.json
```

### 乙机在实际运行第五代（真实签名开机回执）

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --slot a --note 乙机第五代真机自检`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第五代运行中（未烧桥，可回退）** (`gen5_active`)
- 解释: M2 最终实际运行第 5 代。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=a, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M2-0002 班0 a槽 第5代 boot_self_check=pass (sig ba5bbd2788b5…)；乙机第五代真机自检

## 班次时间线
- 班0 #3 [boot_pass] 第 5 代在 a 槽自检通过（连续合格 1 次）。
```

### 进入第 1 班（甲仍在职：退休日班 3）

`$ python3 -m museum_update --state-dir <state> advance-shift --by 1`

```text
🕘 已前进到第 1 班。
馆内终端本地更新控制器
逻辑班点: 第 1 班 / 统一停用点: 第 3 班 / 剩余班数: 2

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  5代/pass@班0
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 当时现场按旧合同受理了 CARD-1042 读档

`$ python3 -m museum_update --state-dir <state> operate M2 --operation read-archive-card CARD-1042 --by staff-lin`

```text
🛠️ 已登记 M2 现场操作（field-ops-v5）: read-archive-card CARD-1042
```

### 同一档册里还有 CARD-1050 的读档（B 的那张）

`$ python3 -m museum_update --state-dir <state> operate M2 --operation read-archive-card CARD-1050 --by staff-lin`

```text
🛠️ 已登记 M2 现场操作（field-ops-v5）: read-archive-card CARD-1050
```

### 登记维护员甲：任职班 0–2，退休日班 3 当日起不得再签

`$ python3 -m museum_update --state-dir <state> maintainer-add --employee E-JIA --name 甲 --hired-shift 0 --retired-shift 3 --scope inputs/archive-scope-full.json`

```text
已登记维护员 甲（E-JIA）；退休日班 3 起不得再签。
```

### 登记甲的旧单 OLD-A（纸面签名甲）

`$ python3 -m museum_update --state-dir <state> order-add OLD-A --maintainer E-JIA --machine M2 --shift 1 --generation 5 --operation read-archive-card --card CARD-1042`

```text
已登记旧单 OLD-A；纸面签名 甲 只作记录，不作证明。
```

### 真实开机+现场受理+范围内 → 当时已受理

`$ python3 -m museum_update --state-dir <state> recognize OLD-A`

```text
旧单 OLD-A: 当时已受理（accepted_at_time）
  纸面签名 甲 是否证明: 否
```

### 登记 B 的旧单 OLD-B（同一完整档册里的另一份操作）

`$ python3 -m museum_update --state-dir <state> order-add OLD-B --maintainer E-JIA --machine M2 --shift 1 --generation 5 --operation read-archive-card --card CARD-1050`

```text
已登记旧单 OLD-B；纸面签名 甲 只作记录，不作证明。
```

### 一张写着甲、但签发在退休日当天（第 3 班）的单

`$ python3 -m museum_update --state-dir <state> order-add OLD-RET --maintainer E-JIA --machine M2 --shift 3 --generation 5 --operation read-archive-card --card CARD-1042`

```text
已登记旧单 OLD-RET；纸面签名 甲 只作记录，不作证明。
```

### 退休日起不得再签 → 根本越权

`$ python3 -m museum_update --state-dir <state> recognize OLD-RET`

```text
旧单 OLD-RET: 根本越权（ultra_vires）
  - signed_after_retirement: 退休日班 3 当日起不得再签；该单班点 3 在退休之后
  - no_acceptance_record: 第 3 班没有该操作/档案号的现场操作或柜台受理记录
  纸面签名 甲 是否证明: 否
```

### 甲在新台以第六代重发同内容单据

`$ python3 -m museum_update --state-dir <state> order-add OLD-NEW --maintainer E-JIA --machine M2 --shift 1 --generation 6 --operation read-archive-card --card CARD-1042 --origin new_terminal_resend`

```text
已登记旧单 OLD-NEW；纸面签名 甲 只作记录，不作证明。
```

### 新台重发不算旧单 → 根本越权

`$ python3 -m museum_update --state-dir <state> recognize OLD-NEW`

```text
旧单 OLD-NEW: 根本越权（ultra_vires）
  - new_terminal_resend: 甲在新台以第六代重发的同内容单据，不是原纸旧单，不得按旧单兑现
  - scope_generation: 代次 6 不在任职范围内
  - no_real_boot_receipt: 签发班点 1 及之前，M2 没有第 6 代的真实签名开机回执
  纸面签名 甲 是否证明: 否
```

### 一张没有当场受理记录的旧单

`$ python3 -m museum_update --state-dir <state> order-add OLD-LOST --maintainer E-JIA --machine M2 --shift 1 --generation 5 --operation read-archive-card --card CARD-1088`

```text
已登记旧单 OLD-LOST；纸面签名 甲 只作记录，不作证明。
```

### 缺现场受理/柜台记录 → 材料欠证

`$ python3 -m museum_update --state-dir <state> recognize OLD-LOST`

```text
旧单 OLD-LOST: 材料欠证（material_insufficient）
  - no_acceptance_record: 第 1 班没有该操作/档案号的现场操作或柜台受理记录
  纸面签名 甲 是否证明: 否
```

### 用实际柜台补登 CARD-1088 的当时受理记录

`$ python3 -m museum_update --state-dir <state> counter-add CR-1 --machine M2 --shift 1 --operation read-archive-card --card CARD-1088 --operator counter-desk`

```text
已补登柜台受理记录 CR-1。
```

### 补上受理记录后 → 当时已受理

`$ python3 -m museum_update --state-dir <state> recognize OLD-LOST`

```text
旧单 OLD-LOST: 当时已受理（accepted_at_time）
  纸面签名 甲 是否证明: 否
```

### 只收窄甲当前生效的工作范围（历史范围保留）

`$ python3 -m museum_update --state-dir <state> scope-set E-JIA --scope inputs/archive-scope-narrow.json --reason 只把当时任职的读档授权收窄为其它操作`

```text
已更新 E-JIA 的当前任职范围；历史范围已保留。
```

### 同一张 OLD-A 的承认随范围收窄而变化 → 根本越权

`$ python3 -m museum_update --state-dir <state> recognize OLD-A`

```text
旧单 OLD-A: 根本越权（ultra_vires）
  - scope_operation: 操作类型 'read-archive-card' 不在任职范围内
  纸面签名 甲 是否证明: 否
```

### 恢复原工作范围，供后续交付演示

`$ python3 -m museum_update --state-dir <state> scope-set E-JIA --scope inputs/archive-scope-full.json --reason 交接收窄演示完毕，恢复原范围`

```text
已更新 E-JIA 的当前任职范围；历史范围已保留。
```

### 恢复范围后 OLD-A 仍为当时已受理

`$ python3 -m museum_update --state-dir <state> recognize OLD-A`

```text
旧单 OLD-A: 当时已受理（accepted_at_time）
  纸面签名 甲 是否证明: 否
```

### 阅档室向当事人 P-A 签发持单委托

`$ python3 -m museum_update --state-dir <state> delegation-issue DG-A --order-id OLD-A --party P-A`

```text
已签发持单委托 DG-A → 当事人 P-A。
```

### 按委托交付 OLD-A

`$ python3 -m museum_update --state-dir <state> deliver OLD-A --by clerk-lin`

```text
已交付旧单 OLD-A（RED-OLD-A-001），出件人 clerk-lin。
```

### 已经兑过的单不能重复交件

`$ python3 -m museum_update --state-dir <state> deliver OLD-A --by clerk-lin`

```text
错误: 旧单 OLD-A 已经兑过，不能重复交件
```

### 给 OLD-B 的当事人 P-B 签委托

`$ python3 -m museum_update --state-dir <state> delegation-issue DG-B --order-id OLD-B --party P-B`

```text
已签发持单委托 DG-B → 当事人 P-B。
```

### 只撤回现任当事人的持单委托

`$ python3 -m museum_update --state-dir <state> delegation-revoke DG-B --reason 撤现任阅档室当事人委托`

```text
已撤回持单委托 DG-B；窗口不再交件，旧单合法性记录不变。
```

### 窗口不再交件

`$ python3 -m museum_update --state-dir <state> deliver OLD-B --by clerk-lin`

```text
错误: 旧单 OLD-B 没有仍有效的持单委托，窗口不交件
```

### 重开 OLD-B：合法性仍在，但未交付

`$ python3 -m museum_update --state-dir <state> order-query OLD-B`

```text
旧单 OLD-B: 当时已受理（accepted_at_time）
  受理依据: [{'source': 'field_operation', 'shift': 1, 'operator': 'staff-lin', 'contract': 'field-ops-v5', 'operation': 'read-archive-card CARD-1050'}]
  授权来源: ['original_volume']
  纸面签名 甲 是否证明: 否
  是否已兑: False；出件人: 无
```

### 为合法旧单出承认凭证

`$ python3 -m museum_update --state-dir <state> credential-issue OLD-LOST --by archive`

```text
已出具承认凭证 REC-OLD-LOST（证据摘要 sha256:9196d0b6a620a59e0f4e1c6322460030064ea1fc909d4a6312d4fe081d24eb55）。
```

### 重开凭证：签名有效，但纸面签名不作证明

`$ python3 -m museum_update --state-dir <state> receipt-query REC-OLD-LOST`

```text
receipt_id: REC-OLD-LOST
kind: recognition_credential
order_id: OLD-LOST
verdict: accepted_at_time
issued_at_shift: 1
issued_by: archive
signature_valid: True
claimed_signer: 甲
signature_is_proof: False
```

### 租用上门见证服务（唯一一套设备）

`$ python3 -m museum_update --state-dir <state> service-select witness --holder vendor-W`

```text
已租用 witness 档案服务（租约持有人 vendor-W）。
```

### 不能再租第二家：只能租一家

`$ python3 -m museum_update --state-dir <state> service-select controlled --holder vendor-C`

```text
错误: 已租用 witness 服务，不能再租 controlled；同一租约只有一套档案设备
```

### A 预约退休日（第 3 班）上门见证，要求整体交还

`$ python3 -m museum_update --state-dir <state> witness-book --holder A --for-shift 3`

```text
已为 A 预约第 3 班上门见证。
```

### 见证日逐单把甲当时授权迁入新名录（B 不能登记，未露面）

`$ python3 -m museum_update --state-dir <state> witness-migrate OLD-A OLD-LOST --by A`

```text
已逐单迁入新名录: ['OLD-A', 'OLD-LOST']。未露面的纸单日后不能凭已清理档案补验。
```

### 即时清理时不得保留旧档册作后备（只有一套设备）

`$ python3 -m museum_update --state-dir <state> witness-cleanup --immediate --retain-backup --by A`

```text
错误: 只有一套档案设备：选择即时清理时不得保留这份旧档册作后备
```

### 在见证且许可留档的前提下清理：原档保留到第 5 班供受控阅验

`$ python3 -m museum_update --state-dir <state> witness-cleanup --permit-retention-until 5 --by A`

```text
换班清理完成：retained（原档状态 intact）。
```

### 见证+许可留档，使两方案共同接得下 B 的晚来正单

`$ python3 -m museum_update --state-dir <state> common-accept OLD-B`

```text
在见证且许可留档前提下，旧单 OLD-B 被两方案共同接下：当时已受理。
  授权来源: ['original_volume']
```

### 不许可留档则同一张单接不下

`$ python3 -m museum_update --state-dir <state> common-accept OLD-B --no-retention`

```text
错误: 未许可留档：即时清理后原档已毁，未登记的晚来单无从核验
```

### 旧签单与阅档室交付的完整记录

`$ python3 -m museum_update --state-dir <state> archive-report`

```text

# 旧签单承认与阅档室交付记录

## 维护员与当前任职范围

- 甲（E-JIA）：任职班 0–2，退休日班 3；当前范围 {'card_prefixes': ['CARD-10'], 'generations': [5], 'machines': ['M2'], 'max_shift': 4, 'operations': ['read-archive-card']}

## 旧单结论（签名不当作证明）

- OLD-A：当时已受理（-）；纸面签名=甲；已兑，出件人 clerk-lin
- OLD-B：当时已受理（-）；纸面签名=甲；未兑
- OLD-LOST：当时已受理（-）；纸面签名=甲；未兑
- OLD-NEW：根本越权（new_terminal_resend, scope_generation, no_real_boot_receipt）；纸面签名=甲；未兑
- OLD-RET：根本越权（signed_after_retirement, no_acceptance_record）；纸面签名=甲；未兑

## 档案服务与设备

- 已选服务: witness
- 上门见证已预约: True；已迁入名录: ['OLD-A', 'OLD-LOST']
- 永久清除承诺: False；无限期留档: False
- 受控阅验留存期限: 5
- 原档册 VOL-1: 状态=intact，卷内档案号=['CARD-1042', 'CARD-1050', 'CARD-1088']

## 持单委托与已兑记录

- DG-A → P-A（单 OLD-A）：有效
- DG-B → P-B（单 OLD-B）：已撤回（撤现任阅档室当事人委托）
- RED-OLD-A-001：单 OLD-A，委托 DG-A，向 P-A 交付，出件人 clerk-lin，班 1
```
