# 验收演示：按组件字节摘要的召回、逐机逐槽处置、替机接线与门口服务

本记录由 `scripts/recall_demo.py` 实际执行生成。两个第六代小包都通过普通包核对，仅其中一个的 reader 字节被召回；所有结论均来自 CLI 与持久 JSON。

## 自动核对点

- ✅ 乙机 b 仅是备用槽（无试启、仍运行 a 槽）
- ✅ 甲机现役 b 命中召回而停用
- ✅ 乙机 b 备用槽已封存
- ✅ 丙机 b 安全副本不命中召回
- ✅ 可用机器清单不含停用的甲机
- ✅ 东门接线在丙机
- ✅ 西门仍在乙机
- ✅ 甲机 b 不再命中召回
- ✅ 东门留在原机甲机且继续服务
- ✅ 西门仍由乙机服务
- ✅ 东门撤线回到甲机且暂停
- ✅ 西门仍接乙机
- ✅ 重开后按召回号查询的接班记录逐字段一致
- ✅ 东门接班历史仍记录丙机接替
- ✅ 撤线后东门暂停、西门仍开

## 实际命令与输出

### 建立同一起点：甲机第六代已通过一次试启

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/recall/controller-state.json
```

### 第一个小包：普通包核对通过（reader 将被召回）

`$ python3 -m museum_update --state-dir <state> verify packages/gen6-recall`

```text
✅ 批准包核对通过: ORD-G6-RECALL-R7 第6代
   文件数=5 组件数=5
   整套摘要=sha256:9f6243bc8f47ef8457133ec6e87d36e2e72d3ef15b0718302dfdb63f3a7dabc2
```

### 第二个小包：普通包核对通过（reader 为安全版本）

`$ python3 -m museum_update --state-dir <state> verify packages/gen6-clean`

```text
✅ 批准包核对通过: ORD-G6-CLEAN 第6代
   文件数=5 组件数=5
   整套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
```

### 甲机从召回包写槽并试启

`$ python3 -m museum_update --state-dir <state> install /workspace/state/recall-orders/M1-recall.json`

```text
✅ 安装单 T-M1-RECALL 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已切为试启槽，等待开机自检  b:6代  b  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 甲机现役运行召回包字节

`$ python3 -m museum_update --state-dir <state> boot M1 --result pass --note 甲机从召回包启动`

```text
✅ 开机自检回执已记录。
# M1（甲机 / JIA-0001）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M1 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=b, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:9f6243bc8f47ef845…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 2
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M1-0001 班0 b槽 第6代 trial=pass (sig d08990bad2db…)；起点前已见到的甲机第一次试启合格回执
- R-M1-0002 班0 b槽 第6代 boot_self_check=pass (sig ecebf59d3848…)；甲机从召回包启动

## 班次时间线
- 班0 #2 [trial_pass] 甲机第六代第一次试启自检通过，已登记接班；回旧版的桥仍在。
- 班0 #3 [install_verified] 安装单 T-M1-RECALL 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 2 次）。
```

### 乙机只把召回包放进备用 b 槽（不切换）

`$ python3 -m museum_update --state-dir <state> install /workspace/state/recall-orders/M2-spare.json`

```text
✅ 安装单 T-M2-SPARE 已把第 6 代写入 b 备用槽（不切换、不试启）。
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  b  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 丙机备好经核验的安全副本（替机候选）

`$ python3 -m museum_update --state-dir <state> install /workspace/state/recall-orders/M3-substitute.json`

```text
✅ 安装单 T-M3-SAFE 已把第 6 代写入 b 备用槽（不切换、不试启）。
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  b  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 基准：东门接甲机 b 槽

`$ python3 -m museum_update --state-dir <state> door-assign east M1 --slot b`

```text
🚪 门 east 由 M1 b 槽值守（onsite-loan）
```

### 基准：西门接乙机 a 槽

`$ python3 -m museum_update --state-dir <state> door-assign west M2 --slot a`

```text
🚪 门 west 由 M2 a 槽值守（onsite-loan）
```

### 按 reader 的字节摘要发布召回（不按代次一刀切）

`$ python3 -m museum_update --state-dir <state> recall-issue RCL-READER-R7 --component reader --digest sha256:a1d211bd1fd30d2f9fc0591f7bda612415ac87134f56d7cdcc778225e7ceb0c0`

```text
📣 召回 RCL-READER-R7 已登记：组件 reader，1 个字节摘要（不按代次一刀切）。
   - sha256:a1d211bd1fd30d2f9fc0591f7bda612415ac87134f56d7cdcc778225e7ceb0c0
```

### 逐机逐槽处置：甲机在役停用、乙机备槽封存、丙机安全副本保留

`$ python3 -m museum_update --state-dir <state> recall-apply RCL-READER-R7`

```text
# 召回处置 RCL-READER-R7

- 被召回组件: reader
- 召回按字节摘要执行，不按代次一刀切：sha256:a1d211bd1fd30d2f9fc0591f7bda612415ac87134f56d7cdcc778225e7ceb0c0
- 当前班点: 第 0 班；本次已落盘

## 逐机逐槽处置

机器  槽     代次  来源          处置
----  -----  ----  ------------  ----
M1    a      5     gen5          不命中召回，保持原状
M1    b      6     gen6_package  停用在役组件：现役槽命中召回且无经核验的安全副本接替
  → M1 不可用：机器登记为 recalled_stopped
M2    a      5     gen5          不命中召回，保持原状
M2    b      6     gen6_package  封存备件：非现役槽命中召回，已就地封存，不得用于接替
  → M2 可用：现役系统可服务
M3    a      5     gen5          不命中召回，保持原状
M3    b      6     gen6_package  不命中召回，保持原状
  → M3 可用：现役系统可服务

## 门口服务

- 门 east: M1 b 槽 [6代] → 暂停，等待集中调借/交接
- 门 west: M2 a 槽 [5代] → 原机继续服务

可用机器清单: M2, M3
```

### 维修台把可用机器清单交给展厅

`$ python3 -m museum_update --state-dir <state> collect-usable RCL-READER-R7`

```text
📋 维修台移交召回 RCL-READER-R7 的可用机器清单（策略 onsite-shared-loan）
可用机器: M2, M3
  - 门 east: M3 (paused_until_handoff)
  - 门 west: M2 (served_by_original)
```

### 展厅按召回号查回维修台移交的可用机器清单

`$ python3 -m museum_update --state-dir <state> collection-query RCL-READER-R7`

```text
📋 召回 RCL-READER-R7 曾移交的可用机器清单（策略 onsite-shared-loan，班 0）
可用机器: M2, M3
  - 门 east: M3 (paused_until_handoff)
  - 门 west: M2 (served_by_original)
```

### 首轮：东门暂停、西门仍由乙机服务

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7`

```text
# 门口值守（按召回号 RCL-READER-R7）

- 门 east: 原机 M1；当前 M1 b 槽 [未服务] 暂停，等待集中调借/交接（首次 暂停，等待集中调借/交接，一致）
- 门 west: 原机 M2；当前 M2 a 槽 [在服务] 原机继续服务（首次 原机继续服务，一致）

最后一轮门口汇总: east=paused_needs_loan; west=served_by_original
```

### 经核验的替机丙机接线接东门

`$ python3 -m museum_update --state-dir <state> door-confirm east M3`

```text
✅ 门 east 交接确认：由 M3 b 槽接线接替。
```

### 替机接班后：东门由丙机服务、西门仍由乙机服务

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7`

```text
# 门口值守（按召回号 RCL-READER-R7）

- 门 east: 原机 M1；当前 M3 b 槽 [在服务] 替机（安全副本）接线接班，接线在 M3（首次 暂停，等待集中调借/交接，已变化）
    · 接班记录: 时间 2026-11-29T02:02:27+00:00 M1→M3（confirmed）
- 门 west: 原机 M2；当前 M2 a 槽 [在服务] 原机继续服务（首次 原机继续服务，一致）

最后一轮门口汇总: east=served_by_substitute; west=served_by_original
```

### 只把甲机在役字节换成未召回版本

`$ python3 -m museum_update --state-dir <state> swap-active M1 packages/gen6-clean`

```text
🔁 M1 现役 b 槽已换为经核验的第 6 代未召回字节。
```

### 东门应留在原机甲机

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7 --json`

```text
{
  "east": {
    "collection_summary": "east=served_by_original; west=served_by_original",
    "door": "east",
    "first_pass_status": "paused_needs_loan",
    "generation": 6,
    "home_machine": "M1",
    "home_slot": "b",
    "machine": "M1",
    "recall_id": "RCL-READER-R7",
    "replacement_from": null,
    "serving": true,
    "slot": "b",
    "standby_machine": null,
    "status": "served_by_original",
    "status_consistent": false,
    "status_text": "原机继续服务",
    "strategy": "onsite-loan",
    "takeover_history": [
      {
        "action": "confirmed",
        "at": "2026-11-29T02:02:27+00:00",
        "by": "exhibition-staff",
        "door": "east",
        "from_machine": "M1",
        "to_machine": "M3",
        "to_slot": "b"
      }
    ],
    "wired_machine": "M3",
    "wired_slot": "b"
  },
  "west": {
    "collection_summary": "east=served_by_original; west=served_by_original",
    "door": "west",
    "first_pass_status": "served_by_original",
    "generation": 5,
    "home_machine": "M2",
    "home_slot": "a",
    "machine": "M2",
    "recall_id": "RCL-READER-R7",
    "replacement_from": null,
    "serving": true,
    "slot": "a",
    "standby_machine": null,
    "status": "served_by_original",
    "status_consistent": true,
    "status_text": "原机继续服务",
    "strategy": "onsite-loan",
    "takeover_history": [],
    "wired_machine": "M2",
    "wired_slot": "a"
  }
}
```

### 恢复甲机的召回字节

`$ python3 -m museum_update --state-dir <state> swap-active M1 packages/gen6-recall`

```text
🔁 M1 现役 b 槽已换为经核验的第 6 代未召回字节。
```

### 只撤掉替机到东门的接线

`$ python3 -m museum_update --state-dir <state> door-unwire east`

```text
🔌 已撤除门 east 的替机接线（原接 M3）；当前 暂停，等待集中调借/交接
```

### 撤线后：东门须停、西门仍开

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7`

```text
# 门口值守（按召回号 RCL-READER-R7）

- 门 east: 原机 M1；当前 M1 b 槽 [未服务] 暂停，等待集中调借/交接（首次 暂停，等待集中调借/交接，一致）
    · 接班记录: 时间 2026-11-29T02:02:27+00:00 M1→M3（confirmed）
- 门 west: 原机 M2；当前 M2 a 槽 [在服务] 原机继续服务（首次 原机继续服务，一致）

最后一轮门口汇总: east=paused_needs_loan; west=served_by_original
```

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7 --json`

```text
{
  "east": {
    "collection_summary": "east=paused_needs_loan; west=served_by_original",
    "door": "east",
    "first_pass_status": "paused_needs_loan",
    "generation": 6,
    "home_machine": "M1",
    "home_slot": "b",
    "machine": "M1",
    "recall_id": "RCL-READER-R7",
    "replacement_from": null,
    "serving": false,
    "slot": "b",
    "standby_machine": null,
    "status": "paused_needs_loan",
    "status_consistent": true,
    "status_text": "暂停，等待集中调借/交接",
    "strategy": "onsite-loan",
    "takeover_history": [
      {
        "action": "confirmed",
        "at": "2026-11-29T02:02:27+00:00",
        "by": "exhibition-staff",
        "door": "east",
        "from_machine": "M1",
        "to_machine": "M3",
        "to_slot": "b"
      }
    ],
    "wired_machine": "M1",
    "wired_slot": "b"
  },
  "west": {
    "collection_summary": "east=paused_needs_loan; west=served_by_original",
    "door": "west",
    "first_pass_status": "served_by_original",
    "generation": 5,
    "home_machine": "M2",
    "home_slot": "a",
    "machine": "M2",
    "recall_id": "RCL-READER-R7",
    "replacement_from": null,
    "serving": true,
    "slot": "a",
    "standby_machine": null,
    "status": "served_by_original",
    "status_consistent": true,
    "status_text": "原机继续服务",
    "strategy": "onsite-loan",
    "takeover_history": [],
    "wired_machine": "M2",
    "wired_slot": "a"
  }
}
```

### 重开控制器后按同一召回号查询

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7`

```text
# 门口值守（按召回号 RCL-READER-R7）

- 门 east: 原机 M1；当前 M1 b 槽 [未服务] 暂停，等待集中调借/交接（首次 暂停，等待集中调借/交接，一致）
    · 接班记录: 时间 2026-11-29T02:02:27+00:00 M1→M3（confirmed）
- 门 west: 原机 M2；当前 M2 a 槽 [在服务] 原机继续服务（首次 原机继续服务，一致）

最后一轮门口汇总: east=paused_needs_loan; west=served_by_original
```

`$ python3 -m museum_update --state-dir <state> door-query RCL-READER-R7 --json`

```text
{
  "east": {
    "collection_summary": "east=paused_needs_loan; west=served_by_original",
    "door": "east",
    "first_pass_status": "paused_needs_loan",
    "generation": 6,
    "home_machine": "M1",
    "home_slot": "b",
    "machine": "M1",
    "recall_id": "RCL-READER-R7",
    "replacement_from": null,
    "serving": false,
    "slot": "b",
    "standby_machine": null,
    "status": "paused_needs_loan",
    "status_consistent": true,
    "status_text": "暂停，等待集中调借/交接",
    "strategy": "onsite-loan",
    "takeover_history": [
      {
        "action": "confirmed",
        "at": "2026-11-29T02:02:27+00:00",
        "by": "exhibition-staff",
        "door": "east",
        "from_machine": "M1",
        "to_machine": "M3",
        "to_slot": "b"
      }
    ],
    "wired_machine": "M1",
    "wired_slot": "b"
  },
  "west": {
    "collection_summary": "east=paused_needs_loan; west=served_by_original",
    "door": "west",
    "first_pass_status": "served_by_original",
    "generation": 5,
    "home_machine": "M2",
    "home_slot": "a",
    "machine": "M2",
    "recall_id": "RCL-READER-R7",
    "replacement_from": null,
    "serving": true,
    "slot": "a",
    "standby_machine": null,
    "status": "served_by_original",
    "status_consistent": true,
    "status_text": "原机继续服务",
    "strategy": "onsite-loan",
    "takeover_history": [],
    "wired_machine": "M2",
    "wired_slot": "a"
  }
}
```

### 按召回号查回逐机逐槽处置清单

`$ python3 -m museum_update --state-dir <state> recall-dispositions RCL-READER-R7`

```text
# 召回处置 RCL-READER-R7

- 被召回组件: reader
- 召回按字节摘要执行，不按代次一刀切：sha256:a1d211bd1fd30d2f9fc0591f7bda612415ac87134f56d7cdcc778225e7ceb0c0
- 当前班点: 第 0 班；本次为只读预览

## 逐机逐槽处置

机器  槽     代次  来源          处置
----  -----  ----  ------------  ----
M1    a      5     gen5          不命中召回，保持原状
M1    b      6     gen6_package  停用在役组件：现役槽命中召回且无经核验的安全副本接替
  → M1 不可用：机器登记为 recalled_stopped
M2    a      5     gen5          不命中召回，保持原状
M2    b      6     gen6_package  封存备件：非现役槽命中召回，已就地封存，不得用于接替
  → M2 可用：现役系统可服务
M3    a      5     gen5          不命中召回，保持原状
M3    b      6     gen6_package  不命中召回，保持原状
  → M3 可用：现役系统可服务

## 门口服务

- 门 east: M1 b 槽 [6代] → 暂停，等待集中调借/交接
- 门 west: M2 a 槽 [5代] → 原机继续服务

可用机器清单: M2, M3
```
