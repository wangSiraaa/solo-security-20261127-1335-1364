# 施工票与电池出借柜：断电保全验收演示

本记录由 `scripts/workticket_demo.py` 实际执行生成。施工票在真实包的组件上编制作业计划；盘内核准的包、当前允许启动的代次、旧槽是否必须先移交共同决定可停工的边界。双客现场交付选择的服务是**分段保单**：甲首段锁两格，紧急维修乙当场获得余下两格的不可撤销保单；两位持票人此后同时不联网，已交给乙的电量不得追回。

## 自动核对点

- ✅ 作业计划：首段 2 格、后段 4 格不可停段、最坏 4 格
- ✅ 全程保单签下 4 格并覆盖全程
- ✅ 边界 1 掉电返回 42
- ✅ 边界 2 掉电返回 42
- ✅ 边界 3 掉电返回 42
- ✅ 边界 4 掉电返回 42
- ✅ 边界 5 掉电返回 42
- ✅ 边界 6 掉电返回 42
- ✅ 断电逐边界恢复后实际启动第六代
- ✅ 施工票已销票
- ✅ 保单已结算、四格全部回柜
- ✅ 首段只签 2 格、只保到第 1 段
- ✅ 首段内掉电返回 42
- ✅ 越界施工被拒绝（退出码 2）
- ✅ 第二段签下 4 格、全程在保
- ✅ 第二段内掉电返回 42
- ✅ 分段服务同样完成并实际启动第六代
- ✅ 甲只保到第 1 段，不能答复“现在离站包完整施工”
- ✅ 乙已有两格可自行用
- ✅ 两个答复不同时成立（一致性）
- ✅ 柜中可签电量为 0，不能再签给第三台
- ✅ 甲首段内掉电返回 42
- ✅ 甲签第二段被拒（退出码 2）
- ✅ 乙的保单仍是 2 格且有效
- ✅ 甲仍只签到第 1 段
- ✅ 全程服务下乙当场一无所获（退出码 2）
- ✅ 全程服务下甲可以离站包完整施工
- ✅ 乙没有保单，两个答复同样不可能同时成立
- ✅ 增大必需组件后不可停段需 5 格
- ✅ 全程保单被拒（退出码 2）
- ✅ 分段保单也被拒：四格再空也不能跨该段
- ✅ 冻结一格后甲确实不能领齐（退出码 2）
- ✅ 旧槽始终可启动：没有不可停段，实际需要保留额 0 格
- ✅ 掉电返回 42
- ✅ 断电后启动记录为第五代，随后第六代接班
- ✅ 施工票已销票

## 实际命令与输出

### 场景一：单客全程保单；四格柜上线

`$ python3 -m museum_update --state-dir <state> cabinet-init --cells 4`

```text
🔋 电池出借柜已上线：总量 4 格。
```

### 在真实包组件上编制作业计划：旧槽须先移交，先需两格、后遇四格不可停段

`$ python3 -m museum_update --state-dir <state> plan --machine M2 --package packages/gen6 --target-slot a`

```text
施工票作业计划：M2 ← /workspace/packages/gen6（第 6 代）
  整套摘要: sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
  目标槽: a / 旧槽: a（第 5 代） / 旧槽须先移交: 是 / 旧槽可作回退: 否
  政策说明: 旧槽必须先移交：目标槽 a 就是现役旧槽，第一笔写入后旧系统不复存在。
  边界表（每个可能失去市电的写入边界）：
    边界 0: 可独立启动，到下一可启动状态还需 0 格 — 起点：旧槽 a（第 5 代）仍可独立启动
    边界 1: 不可停段中，到下一可启动状态还需 1 格 — 不可停段内：掉电后须靠已签电量再写 1 格才到下一个可独立启动状态
    边界 2: 可独立启动，到下一可启动状态还需 0 格 — 系统组件已齐：新槽内核可独立启动
    边界 3: 不可停段中，到下一可启动状态还需 3 格 — 不可停段内：掉电后须靠已签电量再写 3 格才到下一个可独立启动状态
    边界 4: 不可停段中，到下一可启动状态还需 2 格 — 不可停段内：掉电后须靠已签电量再写 2 格才到下一个可独立启动状态
    边界 5: 不可停段中，到下一可启动状态还需 1 格 — 不可停段内：掉电后须靠已签电量再写 1 格才到下一个可独立启动状态
    边界 6: 可独立启动，到下一可启动状态还需 0 格 — 整套核准字节已写入并切换试启：新槽可独立启动
  不可停段：
    第 1 段: 边界 0→2，2 格（core, selftest）
    第 2 段: 边界 2→6，4 格（reader, archive-index, fonts, activate）
  最坏一段: 4 格 / 全程合计: 6 格
```

### 全程保单：接单时把最坏四格的支配权一次签走

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package packages/gen6 --target-slot a --mode full-journey --holder tech-jia --ticket-out /workspace/state/workticket/solo-full/tickets/A.json`

```text
🎫 施工票 WT-0001 已开出（持票人 tech-jia，服务 full-journey）
   保单 BAT-0001：持有 4 格，已签段 2/2，不可追回。
   凭据已写入 /workspace/state/workticket/solo-full/tickets/A.json；持票人可离线 ticket-check 自检。
电池出借柜：总量 4 格 / 可签 0 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M2 持票人tech-jia full-journey 持有4格 已签段2/2 状态active
```

### 写入边界 1 后模拟掉电

`$ python3 -m museum_update --state-dir <state> ticket-run WT-0001 --power-loss-after 1`

```text
⚡ 模拟掉电发生在写入边界 boundary-1 之后；进度已逐步落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/workticket/solo-full ticket-resume WT-0001
```

### 写入边界 6 后模拟掉电

`$ python3 -m museum_update --state-dir <state> ticket-resume WT-0001 --power-loss-after 6`

```text
⚡ 模拟掉电发生在写入边界 boundary-6 之后；进度已逐步落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/workticket/solo-full ticket-resume WT-0001
```

### 最后一次上电：全部步骤已完成，等待开机

`$ python3 -m museum_update --state-dir <state> ticket-resume WT-0001`

```text
🔁 施工票 WT-0001 已恢复并推进。
   进度 6/6 步；已签供能到边界 6；票状态 awaiting_boot
```

### 落盘恢复由实际可启动的槽证实

`$ python3 -m museum_update --state-dir <state> boot M2 --result pass --note 施工票接班试启`

```text
✅ 开机自检回执已记录。
# M2（乙机 / YI-0002）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M2 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=a, trial=-, rollback=a
  - a: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M2-0002 班0 a槽 第6代 boot_self_check=pass (sig 8ac8966a2bf3…)；施工票接班试启

## 班次时间线
- 班0 #4 [lease_issued] 保单 BAT-0001 签出：全程保单（接单时签走全程最坏格数），持票人 tech-jia，持有 4 格，已签段 2/2；已签出的电量不可追回。
- 班0 #5 [workticket_issued] 施工票 WT-0001 开出：M2 目标槽 a，服务 full-journey，最坏一段 4 格，已签 4 格（保单 BAT-0001，不可追回）。
- 班0 #6 [workticket_step] 施工票 WT-0001：已写入组件 core（第 1 步，边界 1，本步 1 格）。
- 班0 #7 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 1 步字节复核通过，在保全覆盖内继续。
- 班0 #8 [workticket_step] 施工票 WT-0001：已写入组件 selftest（第 2 步，边界 2，本步 1 格）。
- 班0 #9 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 2 步字节复核通过，在保全覆盖内继续。
- 班0 #10 [workticket_step] 施工票 WT-0001：已写入组件 reader（第 3 步，边界 3，本步 1 格）。
- 班0 #11 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 3 步字节复核通过，在保全覆盖内继续。
- 班0 #12 [workticket_step] 施工票 WT-0001：已写入组件 archive-index（第 4 步，边界 4，本步 1 格）。
- 班0 #13 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 4 步字节复核通过，在保全覆盖内继续。
- 班0 #14 [workticket_step] 施工票 WT-0001：已写入组件 fonts（第 5 步，边界 5，本步 1 格）。
- 班0 #15 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 5 步字节复核通过，在保全覆盖内继续。
- 班0 #16 [workticket_activated] 施工票 WT-0001：整套核准字节已写入 a 槽并切换试启；新槽已可独立启动，断电保全责任到此结束。
- 班0 #17 [lease_completed] 保单 BAT-0001 结算：新槽已可独立启动，断电保全责任结束；格数已交回柜中，原凭据失效。
- 班0 #18 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 6 步字节复核通过，在保全覆盖内继续。
- 班0 #19 [boot_pass] 第 6 代在 a 槽自检通过（连续合格 1 次）。
- 班0 #20 [takeover_registered] 现役 a 槽施工后试启合格，已登记第 6 代接班。
```

### 场景二：单客分段保单；同一作业计划

`$ python3 -m museum_update --state-dir <state> cabinet-init --cells 4`

```text
🔋 电池出借柜已上线：总量 4 格。
```

### 分段保单：只在当前可启动边界签下一段（首段 2 格）

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package packages/gen6 --target-slot a --mode segmented --holder tech-jia --ticket-out /workspace/state/workticket/solo-segmented/tickets/A.json`

```text
🎫 施工票 WT-0001 已开出（持票人 tech-jia，服务 segmented）
   保单 BAT-0001：持有 2 格，已签段 1/2，不可追回。
   凭据已写入 /workspace/state/workticket/solo-segmented/tickets/A.json；持票人可离线 ticket-check 自检。
电池出借柜：总量 4 格 / 可签 2 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M2 持票人tech-jia segmented 持有2格 已签段1/2 状态active
```

### 首段内掉电

`$ python3 -m museum_update --state-dir <state> ticket-run WT-0001 --power-loss-after 1`

```text
⚡ 模拟掉电发生在写入边界 boundary-1 之后；进度已逐步落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/workticket/solo-segmented ticket-resume WT-0001
```

### 恢复后到达已签边界 2

`$ python3 -m museum_update --state-dir <state> ticket-resume WT-0001`

```text
🔁 施工票 WT-0001 已恢复并推进。
   进度 2/6 步；已签供能到边界 2；票状态 in_progress
```

### 未换签前不能越过已签供能边界

`$ python3 -m museum_update --state-dir <state> ticket-run WT-0001`

```text
错误: 已到达已签供能的可独立启动边界 2；请先回柜签下一段（ticket-advance WT-0001）
```

### 在可启动边界交回首段、签下第二段（4 格）

`$ python3 -m museum_update --state-dir <state> ticket-advance WT-0001`

```text
🔏 施工票 WT-0001 已换签第 2 段，持有 4 格。
   凭据已更新 /workspace/state/workticket/solo-segmented/tickets/A.json
```

### 第二段内掉电

`$ python3 -m museum_update --state-dir <state> ticket-run WT-0001 --power-loss-after 4`

```text
⚡ 模拟掉电发生在写入边界 boundary-4 之后；进度已逐步落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/workticket/solo-segmented ticket-resume WT-0001
```

### 恢复后完成全部写入并切换

`$ python3 -m museum_update --state-dir <state> ticket-resume WT-0001`

```text
🔁 施工票 WT-0001 已恢复并推进。
   进度 6/6 步；已签供能到边界 6；票状态 awaiting_boot
```

### 场景三（交付选择的服务：分段保单）：先来甲、后有紧急维修乙，四格柜

`$ python3 -m museum_update --state-dir <state> cabinet-init --cells 4`

```text
🔋 电池出借柜已上线：总量 4 格。
```

### 甲接单：首段锁两格，凭据带离柜台

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package packages/gen6 --target-slot a --mode segmented --holder tech-jia --ticket-out /workspace/state/workticket/dual-segmented/tickets/A.json`

```text
🎫 施工票 WT-0001 已开出（持票人 tech-jia，服务 segmented）
   保单 BAT-0001：持有 2 格，已签段 1/2，不可追回。
   凭据已写入 /workspace/state/workticket/dual-segmented/tickets/A.json；持票人可离线 ticket-check 自检。
电池出借柜：总量 4 格 / 可签 2 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M2 持票人tech-jia segmented 持有2格 已签段1/2 状态active
```

### 紧急维修乙到场：当场获得余下两格的不可撤销保单

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M3 --package /workspace/state/workticket/packages/gen6-kernel --target-slot a --mode full-journey --holder tech-yi --ticket-out /workspace/state/workticket/dual-segmented/tickets/B.json`

```text
🎫 施工票 WT-0002 已开出（持票人 tech-yi，服务 full-journey）
   保单 BAT-0002：持有 2 格，已签段 1/1，不可追回。
   凭据已写入 /workspace/state/workticket/dual-segmented/tickets/B.json；持票人可离线 ticket-check 自检。
电池出借柜：总量 4 格 / 可签 0 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M2 持票人tech-jia segmented 持有2格 已签段1/2 状态active
  BAT-0002 票WT-0002 机M3 持票人tech-yi full-journey 持有2格 已签段1/1 状态active
```

### 甲的入口：只凭票文件离线自检承诺范围（断网可验）

`$ python3 -m museum_update ticket-check --ticket /workspace/state/workticket/dual-segmented/tickets/A.json`

```text
票体自检通过（holder_mac 与票内 holder_key 相符，票体离柜后未被改动）
  持票人: tech-jia / 机器: M2 / 服务: segmented
  承诺范围: 已获供能第 1 段（共 2 段）；持有 2 格；不可追回: 是；全程最坏一段 4 格
  说明: 离线自检证明票体未被改动；柜台可凭柜钥匙与台账进一步核对。
```

### 乙的入口：只凭票文件离线自检承诺范围（断网可验）

`$ python3 -m museum_update ticket-check --ticket /workspace/state/workticket/dual-segmented/tickets/B.json`

```text
票体自检通过（holder_mac 与票内 holder_key 相符，票体离柜后未被改动）
  持票人: tech-yi / 机器: M3 / 服务: full-journey
  承诺范围: 已获供能第 1 段（共 1 段）；持有 2 格；不可追回: 是；全程最坏一段 2 格
  说明: 离线自检证明票体未被改动；柜台可凭柜钥匙与台账进一步核对。
```

### 柜台入口：柜钥匙与台账核对甲的凭据

`$ python3 -m museum_update --state-dir <state> ticket-verify --ticket /workspace/state/workticket/dual-segmented/tickets/A.json`

```text
✅ 柜台核对通过：票 WT-0001 / 保单 BAT-0001 为本柜签出且与台账一致。
```

### 柜台入口：柜钥匙与台账核对乙的凭据

`$ python3 -m museum_update --state-dir <state> ticket-verify --ticket /workspace/state/workticket/dual-segmented/tickets/B.json`

```text
✅ 柜台核对通过：票 WT-0002 / 保单 BAT-0002 为本柜签出且与台账一致。
```

### 两位持票人同时不联网；甲在首段内施工时掉电

`$ python3 -m museum_update --state-dir <state> ticket-run WT-0001 --power-loss-after 1`

```text
⚡ 模拟掉电发生在写入边界 boundary-1 之后；进度已逐步落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/workticket/dual-segmented ticket-resume WT-0001
```

### 甲在已签首段内恢复并到达边界 2

`$ python3 -m museum_update --state-dir <state> ticket-resume WT-0001`

```text
🔁 施工票 WT-0001 已恢复并推进。
   进度 2/6 步；已签供能到边界 2；票状态 in_progress
```

### 甲回柜想签第二段：需要 4 格，但乙的两格不可追回

`$ python3 -m museum_update --state-dir <state> ticket-advance WT-0001`

```text
错误: 第 2 段需 4 格，柜中可签 2 格（含本票交回的 2 格）；不能签下一段，已签给他人的电量不可追回
```

### 乙的两格仍在乙名下：不得追回已交给乙的电量

`$ python3 -m museum_update --state-dir <state> cabinet-status`

```text
电池出借柜：总量 4 格 / 可签 0 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M2 持票人tech-jia segmented 持有2格 已签段1/2 状态active
  BAT-0002 票WT-0002 机M3 持票人tech-yi full-journey 持有2格 已签段1/1 状态active
```

### 场景四（对照：全程保单）：同一双客现场的另一种服务

`$ python3 -m museum_update --state-dir <state> cabinet-init --cells 4`

```text
🔋 电池出借柜已上线：总量 4 格。
```

### 甲接单即签走最坏四格：断网仍可包完整施工

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package packages/gen6 --target-slot a --mode full-journey --holder tech-jia --ticket-out /workspace/state/workticket/dual-full-journey/tickets/A.json`

```text
🎫 施工票 WT-0001 已开出（持票人 tech-jia，服务 full-journey）
   保单 BAT-0001：持有 4 格，已签段 2/2，不可追回。
   凭据已写入 /workspace/state/workticket/dual-full-journey/tickets/A.json；持票人可离线 ticket-check 自检。
电池出借柜：总量 4 格 / 可签 0 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M2 持票人tech-jia full-journey 持有4格 已签段2/2 状态active
```

### 紧急维修乙到场：柜中已无可签电量

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M3 --package /workspace/state/workticket/packages/gen6-kernel --target-slot a --mode full-journey --holder tech-yi`

```text
错误: 柜中可签电量 0 格，不足以签下全程最坏所需 2 格
```

### 场景五/六：五格不可停段与冻结一格；柜始终是空的四格

`$ python3 -m museum_update --state-dir <state> cabinet-init --cells 4`

```text
🔋 电池出借柜已上线：总量 4 格。
```

### 只增大甲必需组件：第二段变成五格不可停段

`$ python3 -m museum_update --state-dir <state> plan --machine M2 --package /workspace/state/workticket/packages/gen6-speech --target-slot a`

```text
施工票作业计划：M2 ← /workspace/state/workticket/packages/gen6-speech（第 6 代）
  整套摘要: sha256:f720a9dbd32f6475be8e9db8fc31f717b5a78133ffdd1691acc0e406a99abce1
  目标槽: a / 旧槽: a（第 5 代） / 旧槽须先移交: 是 / 旧槽可作回退: 否
  政策说明: 旧槽必须先移交：目标槽 a 就是现役旧槽，第一笔写入后旧系统不复存在。
  边界表（每个可能失去市电的写入边界）：
    边界 0: 可独立启动，到下一可启动状态还需 0 格 — 起点：旧槽 a（第 5 代）仍可独立启动
    边界 1: 不可停段中，到下一可启动状态还需 1 格 — 不可停段内：掉电后须靠已签电量再写 1 格才到下一个可独立启动状态
    边界 2: 可独立启动，到下一可启动状态还需 0 格 — 系统组件已齐：新槽内核可独立启动
    边界 3: 不可停段中，到下一可启动状态还需 4 格 — 不可停段内：掉电后须靠已签电量再写 4 格才到下一个可独立启动状态
    边界 4: 不可停段中，到下一可启动状态还需 3 格 — 不可停段内：掉电后须靠已签电量再写 3 格才到下一个可独立启动状态
    边界 5: 不可停段中，到下一可启动状态还需 2 格 — 不可停段内：掉电后须靠已签电量再写 2 格才到下一个可独立启动状态
    边界 6: 不可停段中，到下一可启动状态还需 1 格 — 不可停段内：掉电后须靠已签电量再写 1 格才到下一个可独立启动状态
    边界 7: 可独立启动，到下一可启动状态还需 0 格 — 整套核准字节已写入并切换试启：新槽可独立启动
  不可停段：
    第 1 段: 边界 0→2，2 格（core, selftest）
    第 2 段: 边界 2→7，5 格（reader, archive-index, fonts, speech, activate）
  最坏一段: 5 格 / 全程合计: 7 格
```

### 全程保单：最坏五格超过柜总量

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package /workspace/state/workticket/packages/gen6-speech --target-slot a --mode full-journey --holder tech-jia`

```text
错误: 作业计划最坏一段需 5 格，超过柜总量 4 格；任何时刻都签不出该段，不能开具施工票
```

### 分段保单：第二段任何时刻都签不出，同样拒开

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package /workspace/state/workticket/packages/gen6-speech --target-slot a --mode segmented --holder tech-jia`

```text
错误: 作业计划最坏一段需 5 格，超过柜总量 4 格；任何时刻都签不出该段，不能开具施工票
```

### 恢复组件（回到五组件包），只在柜中冻结一格给另一单

`$ python3 -m museum_update --state-dir <state> cabinet-freeze --cells 1 --ref ORDER-ARCHIVE-7 --note 另一单的保留`

```text
🧊 已为 ORDER-ARCHIVE-7 冻结 1 格。
电池出借柜：总量 4 格 / 可签 3 格 / 冻结 1 格
保单（已签出即不可追回）：
  无
冻结（为另一单保留）：
  ORDER-ARCHIVE-7: 1 格（另一单的保留）
```

### 甲的全程保单需要 4 格，柜中只剩 3 格可签

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M2 --package packages/gen6 --target-slot a --mode full-journey --holder tech-jia`

```text
错误: 柜中可签电量 3 格，不足以签下全程最坏所需 4 格
```

### 柜况：冻结 1 格、可签 3 格、无任何保单

`$ python3 -m museum_update --state-dir <state> cabinet-status`

```text
电池出借柜：总量 4 格 / 可签 3 格 / 冻结 1 格
保单（已签出即不可追回）：
  无
冻结（为另一单保留）：
  ORDER-ARCHIVE-7: 1 格（另一单的保留）
```

### 场景七：旧槽始终可依现行政策启动的机器（写备用槽 b）

`$ python3 -m museum_update --state-dir <state> cabinet-init --cells 4`

```text
🔋 电池出借柜已上线：总量 4 格。
```

### 每个写入边界都可停工：保留额 0 格

`$ python3 -m museum_update --state-dir <state> plan --machine M3 --package packages/gen6 --target-slot b`

```text
施工票作业计划：M3 ← /workspace/packages/gen6（第 6 代）
  整套摘要: sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
  目标槽: b / 旧槽: a（第 5 代） / 旧槽须先移交: 否 / 旧槽可作回退: 是
  政策说明: 旧槽 a（第 5 代）在现行政策下始终可启动，且施工不触碰旧槽：每个写入边界都可停工，实际需要保留额为 0 格。
  边界表（每个可能失去市电的写入边界）：
    边界 0: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
    边界 1: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
    边界 2: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
    边界 3: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
    边界 4: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
    边界 5: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
    边界 6: 可独立启动，到下一可启动状态还需 0 格 — 旧槽可依现行政策启动：此边界可停工
  不可停段：无（任意边界都可停工）
  最坏一段: 0 格 / 全程合计: 6 格
```

### 0 格保单：断电保全责任覆盖空集

`$ python3 -m museum_update --state-dir <state> ticket-issue --machine M3 --package packages/gen6 --target-slot b --mode full-journey --holder tech-lin --ticket-out /workspace/state/workticket/old-slot-bootable/tickets/C.json`

```text
🎫 施工票 WT-0001 已开出（持票人 tech-lin，服务 full-journey）
   保单 BAT-0001：持有 0 格，已签段 0/0，不可追回。
   凭据已写入 /workspace/state/workticket/old-slot-bootable/tickets/C.json；持票人可离线 ticket-check 自检。
电池出借柜：总量 4 格 / 可签 4 格 / 冻结 0 格
保单（已签出即不可追回）：
  BAT-0001 票WT-0001 机M3 持票人tech-lin full-journey 持有0格 已签段0/0 状态active
```

### 写到一半掉电

`$ python3 -m museum_update --state-dir <state> ticket-run WT-0001 --power-loss-after 3`

```text
⚡ 模拟掉电发生在写入边界 boundary-3 之后；进度已逐步落盘。
   重新上电后运行: python -m museum_update --state-dir /workspace/state/workticket/old-slot-bootable ticket-resume WT-0001
```

### 断电后启动记录：旧槽第五代依现行政策实际启动

`$ python3 -m museum_update --state-dir <state> boot M3 --slot a --result pass --note 断电后旧槽实际启动`

```text
✅ 开机自检回执已记录。
# M3（丙机 / BING-0003）

- 当前状态: **第五代运行中（未烧桥，可回退）** (`gen5_active`)
- 解释: M3 最终实际运行第 5 代。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=a, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=writing, last_result=None, set=None…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 1
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M3-0002 班0 a槽 第5代 boot_self_check=pass (sig 0aeb7fb87147…)；断电后旧槽实际启动

## 班次时间线
- 班0 #4 [lease_issued] 保单 BAT-0001 签出：全程保单（接单时签走全程最坏格数），持票人 tech-lin，持有 0 格，已签段 0/0；已签出的电量不可追回。
- 班0 #5 [workticket_issued] 施工票 WT-0001 开出：M3 目标槽 b，服务 full-journey，最坏一段 0 格，已签 0 格（保单 BAT-0001，不可追回）。
- 班0 #6 [workticket_step] 施工票 WT-0001：已写入组件 core（第 1 步，边界 1，本步 1 格）。
- 班0 #7 [workticket_step] 施工票 WT-0001：已写入组件 selftest（第 2 步，边界 2，本步 1 格）。
- 班0 #8 [workticket_step] 施工票 WT-0001：已写入组件 reader（第 3 步，边界 3，本步 1 格）。
- 班0 #9 [boot_pass] 第 5 代在 a 槽自检通过（连续合格 1 次）。
```

### 上电后续跑完成写入并切换

`$ python3 -m museum_update --state-dir <state> ticket-resume WT-0001`

```text
🔁 施工票 WT-0001 已恢复并推进。
   进度 6/6 步；已签供能到边界 6；票状态 awaiting_boot
```

### 回执序列：断电后先见第五代启动、后见第六代接班

`$ python3 -m museum_update --state-dir <state> show M3`

```text
# M3（丙机 / BING-0003）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M3 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=-, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 2
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M3-0002 班0 a槽 第5代 boot_self_check=pass (sig 0aeb7fb87147…)；断电后旧槽实际启动
- R-M3-0003 班0 b槽 第6代 boot_self_check=pass (sig 3b9cc98da9d7…)

## 班次时间线
- 班0 #4 [lease_issued] 保单 BAT-0001 签出：全程保单（接单时签走全程最坏格数），持票人 tech-lin，持有 0 格，已签段 0/0；已签出的电量不可追回。
- 班0 #5 [workticket_issued] 施工票 WT-0001 开出：M3 目标槽 b，服务 full-journey，最坏一段 0 格，已签 0 格（保单 BAT-0001，不可追回）。
- 班0 #6 [workticket_step] 施工票 WT-0001：已写入组件 core（第 1 步，边界 1，本步 1 格）。
- 班0 #7 [workticket_step] 施工票 WT-0001：已写入组件 selftest（第 2 步，边界 2，本步 1 格）。
- 班0 #8 [workticket_step] 施工票 WT-0001：已写入组件 reader（第 3 步，边界 3，本步 1 格）。
- 班0 #9 [boot_pass] 第 5 代在 a 槽自检通过（连续合格 1 次）。
- 班0 #10 [workticket_resumed] 施工票 WT-0001 掉电恢复：已落盘 3 步字节复核通过，在保全覆盖内继续。
- 班0 #11 [workticket_step] 施工票 WT-0001：已写入组件 archive-index（第 4 步，边界 4，本步 1 格）。
- 班0 #12 [workticket_step] 施工票 WT-0001：已写入组件 fonts（第 5 步，边界 5，本步 1 格）。
- 班0 #13 [workticket_activated] 施工票 WT-0001：整套核准字节已写入 b 槽并切换试启；新槽已可独立启动，断电保全责任到此结束。
- 班0 #14 [lease_completed] 保单 BAT-0001 结算：新槽已可独立启动，断电保全责任结束；格数已交回柜中，原凭据失效。
- 班0 #15 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 2 次）。
- 班0 #16 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```
