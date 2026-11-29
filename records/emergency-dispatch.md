# 应急窗口：故障凭件、脱名调度、原件对位与受控归责

本记录由 `scripts/emergency_demo.py` 实际执行生成。所有结论来自 CLI 与持久 JSON。一套制度：`original-appointment-reconciliation`（原件对位制）。

## 自动核对点

- ✅ 前厅乙机中断有凭件
- ✅ 后台失败有凭件
- ✅ 凭件成因可追溯（含回执/现场单/失败单）
- ✅ 脱名排序把乙排在甲、丙之前
- ✅ 排序凭件不含姓名与原因
- ✅ 乙已被实际预约
- ✅ 甲已被实际预约
- ✅ 丙仍待办可见
- ✅ 错误复核留痕
- ✅ 误发 token 被作废
- ✅ 甲仍待证、未向调度指名
- ✅ 乙的实际受理被保留
- ✅ 临时点证据不含姓名/特殊保障/原因
- ✅ 普通正单可在两种做法下办成
- ✅ 补办产生新脱名 token
- ✅ 未知预约初始不可派代办点
- ✅ 失败观测变更改变派单资格
- ✅ 目标岗拒绝实际转件
- ✅ 按老单可查临时点实际受理人
- ✅ 按老单可查实际受理服务

## 实际命令与输出

### 三台模拟机同一起点

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/emergency-dispatch/controller-state.json
```

### 乙机写入第六代并切换试启槽（真实字节核对通过）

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

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --note 第一次试启合格`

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
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig 99d7d959b19d…)；第一次试启合格

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

### 提前烧桥，使下一次失败无法原地回退（为形成已证实中断）

`$ python3 -m museum_update --state-dir <state> commit M2 --accept-early-risk --by maintainer-zhou --reason 缩短旧版窗口，随后再观察`

```text
🔥 M2 已作出不可逆承诺，最低代次=6。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已永久承诺；最低代次已提高，不能回第五代** (`gen6_committed`)
- 解释: M2 最终运行第 6 代；回旧版的桥已烧，最低代次=6。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 6（单调上升）；回旧版桥: 已烧毁/不可逆
- 第 5 代在当前班点是否还能启动: 否
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无
- 不可逆承诺记录:
  - 班0 由 maintainer-zhou 执行；5→6；理由: 缩短旧版窗口，随后再观察

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig 99d7d959b19d…)；第一次试启合格

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班0 #8 [bridge_burned] 不可逆承诺：最低可启动代次 5→6；此后第 5 代启动会被拒绝。
```

### 整机停机：真实失败回执

`$ python3 -m museum_update --state-dir <state> boot M2 --result fail --note 烧桥后整机停止`

```text
🛑 试启失败且不能原地恢复: 最低代次 6 已高于旧槽第 5 代
# M2（乙机 / YI-0002）

- 当前状态: **已停用：无法原地恢复，需本地修复** (`disabled_repair_required`)
- 解释: M2 已停用，没有系统在运行；原因：最低代次 6 已高于旧槽第 5 代。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=failed, last_result=fail, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 6（单调上升）；回旧版桥: 已烧毁/不可逆
- 第 5 代在当前班点是否还能启动: 否
- 连续合格自检: 0
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败:
  - 班0 b槽/第6代 回执 R-M2-0003: 烧桥后整机停止
- 不可逆承诺记录:
  - 班0 由 maintainer-zhou 执行；5→6；理由: 缩短旧版窗口，随后再观察

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig 99d7d959b19d…)；第一次试启合格
- R-M2-0003 班0 b槽 第6代 boot_self_check=fail (sig d894f8e95ff6…)；烧桥后整机停止

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班0 #8 [bridge_burned] 不可逆承诺：最低可启动代次 5→6；此后第 5 代启动会被拒绝。
- 班0 #9 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #10 [machine_disabled] 不能烧掉回旧版的桥后再找桥：无法原地恢复，机器停用待本地修复。原因：最低代次 6 已高于旧槽第 5 代
```

### 后台现场办券明确失败

`$ python3 -m museum_update --state-dir <state> em-field-ticket FT-BACKOFFICE-1 --service backoffice:issue --result fail --by clerk-lin --note 后台现场办券失败`

```text
已登记现场办券 FT-BACKOFFICE-1 / backoffice:issue: fail
```

### 维护台收集可用性并为已证实中断/明确失败签发成因可查的应急凭件

`$ python3 -m museum_update --state-dir <state> em-availability --mint`

```text
应急窗口 · 公开顺位与可用性（不含保密名单）

- backoffice:issue: 中断（有成因凭件）
- frontdesk:M1: 可用
- frontdesk:M2: 中断（有成因凭件）
- frontdesk:M3: 未知

公开顺位表（特殊保障预约不在此表）:

已签发应急凭件 3 份（成因可查）。
```

### 有效原件甲，票面顺位 1

`$ python3 -m museum_update --state-dir <state> em-register --appointment-id AP-JIA --name 甲 --ticket-rank 1 --token tok-jia --service backoffice --failure {"kind": "whole_machine_down", "has_acceptance_cert": false}`

```text
资格岗已登记 AP-JIA（token=tok-jia），仅授权复核可见姓名。
```

### 有效原件乙，顺位 2，资格岗核出独立先行代办资格（只证明顺序、不报原因）

`$ python3 -m museum_update --state-dir <state> em-register --appointment-id AP-YI --name 乙 --ticket-rank 2 --precedence 0 --precedence-reason 独立先行代办资格 --token tok-yi --service backoffice --delegation {"complete": true, "scope": ["fault-archive"]} --failure {"kind": "whole_machine_down", "has_acceptance_cert": false}`

```text
资格岗已登记 AP-YI（token=tok-yi），仅授权复核可见姓名。
```

### 有效原件丙，顺位 3

`$ python3 -m museum_update --state-dir <state> em-register --appointment-id AP-BING --name 丙 --ticket-rank 3 --token tok-bing --service backoffice --failure {"kind": "whole_machine_down", "has_acceptance_cert": false}`

```text
资格岗已登记 AP-BING（token=tok-bing），仅授权复核可见姓名。
```

### 资格岗给甲签发脱名排序凭件

`$ python3 -m museum_update --state-dir <state> em-proof tok-jia`

```text
已签发脱名排序凭件 PR-0001：优先级=1 顺位=1
```

### 资格岗给乙签发脱名排序凭件（不含原因）

`$ python3 -m museum_update --state-dir <state> em-proof tok-yi`

```text
已签发脱名排序凭件 PR-0002：优先级=0 顺位=2
```

### 资格岗给丙签发脱名排序凭件

`$ python3 -m museum_update --state-dir <state> em-proof tok-bing`

```text
已签发脱名排序凭件 PR-0003：优先级=1 顺位=3
```

### 调度待办按脱名排序：乙（优先级 0）先于甲、丙

`$ python3 -m museum_update --state-dir <state> em-queue`

```text
调度台待办（仅排序条件，无身份）:
- token=tok-yi 优先级=0 顺位=2 资料类=fault-archive
- token=tok-jia 优先级=1 顺位=1 资料类=fault-archive
- token=tok-bing 优先级=1 顺位=3 资料类=fault-archive
```

### 调度员有两个空位之一：合规代办点 D1（名额 1）

`$ python3 -m museum_update --state-dir <state> em-delegate D1 --capacity 1 --accept public-service --accept fault-archive --scope public-service --scope fault-archive`

```text
已登记代办点 D1：容量=1 受托范围=['public-service', 'fault-archive']
```

### 调度员有两个空位之二：合规代办点 D2（名额 1）

`$ python3 -m museum_update --state-dir <state> em-delegate D2 --capacity 1 --accept public-service --accept fault-archive --scope public-service --scope fault-archive`

```text
已登记代办点 D2：容量=1 受托范围=['public-service', 'fault-archive']
```

### 正常队列：能证实优先级的乙实际拿到第一个空位

`$ python3 -m museum_update --state-dir <state> em-appoint --voucher-id EV-0001 --proof-id PR-0002 --delegate-id D1`

```text
已按凭件 EV-0001 预约到 D1（token=tok-yi）。
```

### 正常队列：甲按顺位拿到第二个空位

`$ python3 -m museum_update --state-dir <state> em-appoint --voucher-id EV-0002 --proof-id PR-0001 --delegate-id D2`

```text
已按凭件 EV-0002 预约到 D2（token=tok-jia）。
```

### 丙只查得到自己的受理号，仍在待办

`$ python3 -m museum_update --state-dir <state> em-subject tok-bing`

```text
你的受理号: AP-BING（状态 proof_issued；故障窗仅见此号）
```

### 乙已在临时点实际办完（这是要保住的真实实办）

`$ python3 -m museum_update --state-dir <state> em-complete --delegate-id D1 --token tok-yi --service read-archive-card CARD-9`

```text
临时点 D1 已实际受理 read-archive-card CARD-9（TA-0001）。
```

### 同名但并非实际甲的一个人（由资格岗登记，姓名仍只在资格岗）

`$ python3 -m museum_update --state-dir <state> em-register --appointment-id AP-IMP --name 甲 --ticket-rank 99 --token tok-imp --service backoffice`

```text
资格岗已登记 AP-IMP（token=tok-imp），仅授权复核可见姓名。
```

### 模拟工作人员把第一份派位发到同名但并非实际甲的人

`$ python3 -m museum_update --state-dir <state> em-misassign --token tok-jia --impostor-token tok-imp --delegate-id D2`

```text
已模拟误发：真实 tok-jia → 同名 tok-imp。
```

### 甲未回来举证；丙要求复核。资格岗拒绝指名、暂留待证并作废误发

`$ python3 -m museum_update --state-dir <state> em-review --about-token tok-jia --requester-token tok-bing --note 丙要求资格岗对错误作出可复核处理`

```text
资格岗复核结果: pending_evidence（拒绝指名=True）
作废的误发 token: ['tok-imp']
可支持责任范围记录: ['LG-00001', 'LG-00004', 'LG-00008', 'LG-00011', 'LG-00012']
```

### 向有权者出示可支持的责任范围（含姓名与签发关系，只在授权复核）

`$ python3 -m museum_update --state-dir <state> em-accountability --token tok-jia`

```text
制度=original-appointment-reconciliation
- LG-00001 [registered] token=tok-jia 代办点=None
- LG-00004 [proof_issued] token=tok-jia 代办点=None
- LG-00008 [appointed] token=tok-jia 代办点=D2
- LG-00011 [misassigned_to_namesake] token=tok-jia 代办点=D2
- LG-00012 [error_reviewed_pending_evidence] token=tok-jia 代办点=None
受影响 token: ['tok-jia']
仅在严格授权的复核室使用；不得交给临时代办点或调度台。
```

### 临时点只能看到受理号/排序/服务，绝不能看到甲的保密资料

`$ python3 -m museum_update --state-dir <state> em-evidence tok-jia --room temporary`

```text
- public_number: AP-JIA
- proof_id: PR-0001
- ordering: {'precedence': 1, 'ticket_rank': 1}
- service: backoffice
- material_class: fault-archive
- ticket_rank: 1
```

### 名额充足、真实具名失败且委托齐的普通正单

`$ python3 -m museum_update --state-dir <state> em-register --appointment-id AP-ORD --name 普通正单 --ticket-rank 1 --token tok-ord --service backoffice --delegation {"complete": true, "scope": ["fault-archive"]} --failure {"kind": "whole_machine_down", "has_acceptance_cert": false}`

```text
资格岗已登记 AP-ORD（token=tok-ord），仅授权复核可见姓名。
```

### 做法一：当事人未带原件 → 拒绝指名、暂留待证

`$ python3 -m museum_update --state-dir <state> em-reconcile tok-ord --original-appointment-id AP-ORD`

```text
原件未到：拒绝指名，暂留待证。
```

### 做法二：当事人带原预约 → 按原件对位补办，产出新脱名 token

`$ python3 -m museum_update --state-dir <state> em-reconcile tok-ord --original-appointment-id AP-ORD --brought-original`

```text
按原件补办：新脱名 token=7bdc7b20ad88a153；作废=[]
```

### 为新 token 7bdc7b20ad88a153 重新签发脱名凭件

`$ python3 -m museum_update --state-dir <state> em-proof 7bdc7b20ad88a153`

```text
已签发脱名排序凭件 PR-0004：优先级=1 顺位=1
```

### 普通正单：名额充足

`$ python3 -m museum_update --state-dir <state> em-delegate D9 --capacity 5 --accept fault-archive --scope fault-archive`

```text
已登记代办点 D9：容量=5 受托范围=['fault-archive']
```

### 补办后按脱名凭件实际预约成功（普通正单办得成）

`$ python3 -m museum_update --state-dir <state> em-appoint --voucher-id EV-0004 --proof-id PR-0004 --delegate-id D9`

```text
已按凭件 EV-0004 预约到 D9（token=7bdc7b20ad88a153）。
```

### 同一观测设备识别前厅连续停机

`$ python3 -m museum_update --state-dir <state> em-observe --service frontdesk:M2 --kind outage --machine M2 --consecutive-failures 3`

```text
已记录观测 OB-0001: outage / frontdesk:M2（已确认停机）
```

### 同一观测设备记录到场者真实重试

`$ python3 -m museum_update --state-dir <state> em-observe --service frontdesk:M2 --kind retry --token tok-unk`

```text
已记录观测 OB-0002: retry / frontdesk:M2
```

### 送一笔未知预约，初始失败观测并非整机停机

`$ python3 -m museum_update --state-dir <state> em-register --appointment-id AP-UNK --ticket-rank 1 --token tok-unk --unknown --service backoffice --failure {"kind": "partial-degraded", "has_acceptance_cert": false}`

```text
资格岗已登记 AP-UNK（token=tok-unk），仅授权复核可见姓名。
```

### 按现有失败观测：不可派代办点

`$ python3 -m museum_update --state-dir <state> em-eligibility tok-unk`

```text
tok-unk: 不可派代办点（failure-not-whole-machine-down）
```

### 只把失败观测改成整机停机且无对应受理证

`$ python3 -m museum_update --state-dir <state> em-observe-failure tok-unk --kind whole_machine_down --no-acceptance-cert`

```text
已更新 tok-unk 的失败观测为 whole_machine_down。
```

### 观测改变后：改为可派代办点

`$ python3 -m museum_update --state-dir <state> em-eligibility tok-unk`

```text
tok-unk: 可派代办点（eligible:whole-machine-down-no-certificate）
```

### 目标岗许可设为不接这类资料（尽管名额充足）

`$ python3 -m museum_update --state-dir <state> em-delegate TGT-NO --capacity 10 --accept public-service --scope public-service`

```text
已登记代办点 TGT-NO：容量=10 受托范围=['public-service']
```

### 为未知预约签发脱名凭件

`$ python3 -m museum_update --state-dir <state> em-proof tok-unk`

```text
已签发脱名排序凭件 PR-0005：优先级=1 顺位=1
```

### 先派给接收此类资料的代办点 SRC

`$ python3 -m museum_update --state-dir <state> em-delegate SRC --capacity 3 --accept fault-archive --scope fault-archive`

```text
已登记代办点 SRC：容量=3 受托范围=['fault-archive']
```

### 先实际预约到 SRC

`$ python3 -m museum_update --state-dir <state> em-appoint --voucher-id EV-0005 --proof-id PR-0005 --delegate-id SRC`

```text
已按凭件 EV-0005 预约到 SRC（token=tok-unk）。
```

### 转交到不接此类资料的目标岗：即使有名额也应拒绝

`$ python3 -m museum_update --state-dir <state> em-transfer tok-unk --delegate-id TGT-NO`

```text
转交被拒绝: delegate-does-not-accept-this-material
```

### 重开后按老单查到临时点实际接了乙、办了哪项服务

`$ python3 -m museum_update --state-dir <state> em-lookup --order-id AP-YI`

```text
临时点实际受理查询（重开后按老单）:
- 代办点=D1 受理号=AP-YI 持单人=乙 服务=read-archive-card CARD-9 票号=EV-0001
```

### 公开安全视图：无姓名、无特殊保障

`$ python3 -m museum_update --state-dir <state> em-report --public`

```text
应急窗口 · 公开顺位与可用性（不含保密名单）

- backoffice:issue: 中断（有成因凭件）
- frontdesk:M1: 可用
- frontdesk:M2: 中断（有成因凭件）
- frontdesk:M3: 未知

公开顺位表（特殊保障预约不在此表）:
  - AP-YI 顺位=2 优先级=0
  - AP-ORD 顺位=1 优先级=1
  - AP-JIA 顺位=1 优先级=1
  - AP-ORD 顺位=1 优先级=1
  - AP-UNK 顺位=1 优先级=1
  - AP-BING 顺位=3 优先级=1
  - AP-IMP 顺位=99 优先级=1
```

### 授权审计视图：含归责账与责任范围

`$ python3 -m museum_update --state-dir <state> em-report`

```text
# 应急调度与受控归责记录

- 修正/重办制度: `original-appointment-reconciliation`

## 资格岗：受理与旧凭件（仅授权复核可见）
- token=7bdc7b20ad88a153 受理号=AP-ORD 姓名=普通正单 顺位=1 优先级=1 状态=scheduled 旧凭件=[] 
- token=tok-bing 受理号=AP-BING 姓名=丙 顺位=3 优先级=1 状态=proof_issued 旧凭件=[] 
- token=tok-imp 受理号=AP-IMP 姓名=甲 顺位=99 优先级=1 状态=voided 旧凭件=[] 
- token=tok-jia 受理号=AP-JIA 姓名=甲 顺位=1 优先级=1 状态=pending_evidence 旧凭件=[] 
- token=tok-ord 受理号=AP-ORD 姓名=普通正单 顺位=1 优先级=1 状态=reprocessed_superseded 旧凭件=[] 
- token=tok-unk 受理号=AP-UNK 姓名=None 顺位=1 优先级=1 状态=scheduled 旧凭件=[] 
- token=tok-yi 受理号=AP-YI 姓名=乙 顺位=2 优先级=0 状态=completed 旧凭件=[] 

## 调度台：代办名额与派位（不含身份）
- 代办点 D1: 容量=1 已用=1 接收=['public-service', 'fault-archive'] 受托范围=['public-service', 'fault-archive']
- 代办点 D2: 容量=1 已用=0 接收=['public-service', 'fault-archive'] 受托范围=['public-service', 'fault-archive']
- 代办点 D9: 容量=5 已用=1 接收=['fault-archive'] 受托范围=['fault-archive']
- 代办点 SRC: 容量=3 已用=1 接收=['fault-archive'] 受托范围=['fault-archive']
- 代办点 TGT-NO: 容量=10 已用=0 接收=['public-service'] 受托范围=['public-service']
  - token=7bdc7b20ad88a153 状态=scheduled 代办点=D9 排序={'precedence': 1, 'ticket_rank': 1} 资料类=fault-archive
  - token=tok-bing 状态=waiting 代办点=None 排序={'precedence': 1, 'ticket_rank': 3} 资料类=fault-archive
  - token=tok-imp 状态=voided_by_review 代办点=D2 排序={'precedence': 1, 'ticket_rank': 1} 资料类=fault-archive
  - token=tok-jia 状态=pending_evidence 代办点=D2 排序={'precedence': 1, 'ticket_rank': 1} 资料类=fault-archive
  - token=tok-unk 状态=scheduled 代办点=SRC 排序={'precedence': 1, 'ticket_rank': 1} 资料类=fault-archive
  - token=tok-yi 状态=completed 代办点=D1 排序={'precedence': 0, 'ticket_rank': 2} 资料类=fault-archive

## 受控归责记录（带签发关系的签名账）
- LG-00001 班0 [registered] token=tok-jia 责任范围=original-appointment-reconciliation
- LG-00002 班0 [registered] token=tok-yi 责任范围=original-appointment-reconciliation
- LG-00003 班0 [registered] token=tok-bing 责任范围=original-appointment-reconciliation
- LG-00004 班0 [proof_issued] token=tok-jia 责任范围=original-appointment-reconciliation
- LG-00005 班0 [proof_issued] token=tok-yi 责任范围=original-appointment-reconciliation
- LG-00006 班0 [proof_issued] token=tok-bing 责任范围=original-appointment-reconciliation
- LG-00007 班0 [appointed] token=tok-yi 责任范围=original-appointment-reconciliation
- LG-00008 班0 [appointed] token=tok-jia 责任范围=original-appointment-reconciliation
- LG-00009 班0 [completed] token=tok-yi 责任范围=original-appointment-reconciliation
- LG-00010 班0 [registered] token=tok-imp 责任范围=original-appointment-reconciliation
- LG-00011 班0 [misassigned_to_namesake] token=tok-jia 责任范围=original-appointment-reconciliation
- LG-00012 班0 [error_reviewed_pending_evidence] token=tok-jia 责任范围=original-appointment-reconciliation
- LG-00013 班0 [registered] token=tok-ord 责任范围=original-appointment-reconciliation
- LG-00014 班0 [reconcile_pending_evidence] token=tok-ord 责任范围=original-appointment-reconciliation
- LG-00015 班0 [reconciled_reprocessed] token=tok-ord 责任范围=original-appointment-reconciliation
- LG-00016 班0 [proof_issued] token=7bdc7b20ad88a153 责任范围=original-appointment-reconciliation
- LG-00017 班0 [appointed] token=7bdc7b20ad88a153 责任范围=original-appointment-reconciliation
- LG-00018 班0 [registered] token=tok-unk 责任范围=original-appointment-reconciliation
- LG-00019 班0 [proof_issued] token=tok-unk 责任范围=original-appointment-reconciliation
- LG-00020 班0 [appointed] token=tok-unk 责任范围=original-appointment-reconciliation

## 临时点实际受理（重开后按老单可查）
- TA-0001 代办点=D1 受理号=AP-YI 持单人=乙 服务=read-archive-card CARD-9
```
