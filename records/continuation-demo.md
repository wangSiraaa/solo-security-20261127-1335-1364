# 续用演示：供货签章停用后，凭独立证据为已装终端出具续用件

本记录由 `scripts/continuation_demo.py` 实际执行生成。规程选择“在位续用边界”：以已确认的在位组合为续用边界，逐件延续并在换件时定向撤回；新组合不冒充原不停机许可。

## 自动核对点

- ✅ C 配对正确且两种独立证据齐备
- ✅ A 以确认的在位组合续用
- ✅ B 新组合挂起且换入件被定向撤回
- ✅ D 整体隔离
- ✅ old approval cannot carry continuation alone
- ✅ 库员另加单与 A 共用同一维修窗口
- ✅ 撤去独立证据后 A 的续用件撤回该件
- ✅ 信任范围变化使正常终端转为挂起
- ✅ 槽位本身仍校验通过，仅信任不覆盖

## 实际命令与输出

### 建立同一班次的三台已装终端与续用单

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/continuation/controller-state.json
```

### 核仓席为常规终端 C 编成续用件

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-C`

```text
📜 续用件 ART-CU-C-S0 已编成：机器 C，拟议结论=maintain
续用件: ART-CU-C-S0（单号 CU-C）
机器 C / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 维持运营
  - 依据: 独立合用盘验覆盖实际组合，可在位续用
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
  - components/reader.pack [continue] seal=retired batch=BATCH-ALPHA 独立证据=EV-C-INV-01, EV-C-CRED-READER 旧批准=OLD-C-reader.pack 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；由独立证据保全实际 digest，可在位续用
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
```

### 值班处在目标槽试启：维持运营

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-C`

```text
🔎 续用单 CU-C 目标槽试启结论：running
# 续用单 CU-C（机器 C / 目标槽 b）
- 续用件: ART-CU-C-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 维持运营（已试启）
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-C-INV-01 (inventory)
  - components/index.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-CRED-READER (credential)
  - system/core.bin: EV-C-INV-01 (inventory)
  - system/selftest.bin: EV-C-INV-01 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 目标槽试启合格，维持运营
```

### 核仓席为连续服务终端 A 编成续用件

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-A`

```text
📜 续用件 ART-CU-A-S0 已编成：机器 A，拟议结论=maintain
续用件: ART-CU-A-S0（单号 CU-A）
机器 A / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 维持运营
  - 依据: 独立合用盘验覆盖实际组合，可在位续用
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/reader.pack [continue] seal=retired batch=BATCH-ALPHA-OLD 独立证据=EV-A-INV-0007 旧批准=OLD-A-reader.pack 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；由独立证据保全实际 digest，可在位续用
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
```

### A 在位续用，无法卸下，维持运营

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-A`

```text
🔎 续用单 CU-A 目标槽试启结论：running
# 续用单 CU-A（机器 A / 目标槽 b）
- 续用件: ART-CU-A-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 维持运营（已试启）
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-A-INV-0007 (inventory)
  - components/index.pack: EV-A-INV-0007 (inventory)
  - components/reader.pack: EV-A-INV-0007 (inventory)
  - system/core.bin: EV-A-INV-0007 (inventory)
  - system/selftest.bin: EV-A-INV-0007 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 目标槽试启合格，维持运营
```

### 换件终端 B：新组合无合用记录

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-B`

```text
📜 续用件 ART-CU-B-S0 已编成：机器 B，拟议结论=suspend
续用件: ART-CU-B-S0（单号 CU-B）
机器 B / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 挂起
  - 依据: 换入件 components/reader.pack 组成的新组合没有合用记录，定向撤回换入件，服务挂起
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=B 目标槽 b 组合 sha256:6e550a4b59a87…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=B 目标槽 b 组合 sha256:6e550a4b59a87…；供货签章仍有效
  - components/reader.pack [withdraw] seal=retired batch=BATCH-X 独立证据=EV-B-CRED-READER 旧批准=OLD-B-reader.pack 适用范围=B 目标槽 b 组合 sha256:6e550a4b59a87…；换入件所在的新组合没有合用记录，定向撤回该件
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=B 目标槽 b 组合 sha256:6e550a4b59a87…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=B 目标槽 b 组合 sha256:6e550a4b59a87…；供货签章仍有效
```

### B 定向撤回换入件，服务挂起

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-B`

```text
🔎 续用单 CU-B 目标槽试启结论：suspend
# 续用单 CU-B（机器 B / 目标槽 b）
- 续用件: ART-CU-B-S0（拟议 挂起）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 挂起
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/reader.pack: EV-B-CRED-READER (credential)
- 原因:
  - 换入件 components/reader.pack 组成的新组合没有合用记录，定向撤回换入件，服务挂起
```

### 拼错组合终端 D：两件均单独有证

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-D`

```text
📜 续用件 ART-CU-D-S0 已编成：机器 D，拟议结论=quarantine
续用件: ART-CU-D-S0（单号 CU-D）
机器 D / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 隔离
  - 依据: 两件均单独有证，但实际拼接的组合批次不配对，整体隔离
逐件:
  - components/fonts.pack [quarantine] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=D 目标槽 b 组合 sha256:50f01d107abf8…；组合拼错/不配对，整体隔离
  - components/index.pack [quarantine] seal=active batch=BATCH-Y 独立证据=EV-D-CRED-INDEX 旧批准=无 适用范围=D 目标槽 b 组合 sha256:50f01d107abf8…；组合拼错/不配对，整体隔离
  - components/reader.pack [quarantine] seal=retired batch=BATCH-X 独立证据=EV-D-CRED-READER 旧批准=OLD-D-reader.pack 适用范围=D 目标槽 b 组合 sha256:50f01d107abf8…；组合拼错/不配对，整体隔离
  - system/core.bin [quarantine] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=D 目标槽 b 组合 sha256:50f01d107abf8…；组合拼错/不配对，整体隔离
  - system/selftest.bin [quarantine] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=D 目标槽 b 组合 sha256:50f01d107abf8…；组合拼错/不配对，整体隔离
```

### D 整体隔离

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-D`

```text
🔎 续用单 CU-D 目标槽试启结论：quarantine
# 续用单 CU-D（机器 D / 目标槽 b）
- 续用件: ART-CU-D-S0（拟议 隔离）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 隔离
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/index.pack: EV-D-CRED-INDEX (credential)
  - components/reader.pack: EV-D-CRED-READER (credential)
- 原因:
  - 两件均单独有证，但实际拼接的组合批次不配对，整体隔离
```

### 库员另加的续用单，固定同一维修窗口

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-A-ALT`

```text
📜 续用件 ART-CU-A-ALT-S0 已编成：机器 A，拟议结论=maintain
续用件: ART-CU-A-ALT-S0（单号 CU-A-ALT）
机器 A / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 维持运营
  - 依据: 独立合用盘验覆盖实际组合，可在位续用
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/reader.pack [continue] seal=retired batch=BATCH-ALPHA-OLD 独立证据=EV-A-INV-0007 旧批准=OLD-A-reader.pack 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；由独立证据保全实际 digest，可在位续用
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
```

### 另加单同样维持运营

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-A-ALT`

```text
🔎 续用单 CU-A-ALT 目标槽试启结论：running
# 续用单 CU-A-ALT（机器 A / 目标槽 b）
- 续用件: ART-CU-A-ALT-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 维持运营（已试启）
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-A-INV-0007 (inventory)
  - components/index.pack: EV-A-INV-0007 (inventory)
  - components/reader.pack: EV-A-INV-0007 (inventory)
  - system/core.bin: EV-A-INV-0007 (inventory)
  - system/selftest.bin: EV-A-INV-0007 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 目标槽试启合格，维持运营
```

### 固定窗口下撤去 A 所依据的独立盘验

`$ python3 -m museum_update --state-dir <state> continuation-disable-evidence CU-A EV-A-INV-0007`

```text
🧾 已撤去 CU-A 的独立证据 EV-A-INV-0007
```

### 续用件据此定向撤回该件

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-A`

```text
📜 续用件 ART-CU-A-S0 已编成：机器 A，拟议结论=suspend
续用件: ART-CU-A-S0（单号 CU-A）
机器 A / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 挂起
  - 依据: 独立证据缺失或被撤：components/reader.pack；旧供货批准不能独自承担续用
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/reader.pack [withdraw] seal=retired batch=BATCH-ALPHA-OLD 独立证据=无 旧批准=OLD-A-reader.pack 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；独立证据缺失或被撤；旧供货批准仅可查询，不足以续用
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=无 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
```

### A 由维持转为挂起

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-A`

```text
🔎 续用单 CU-A 目标槽试启结论：suspend
# 续用单 CU-A（机器 A / 目标槽 b）
- 续用件: ART-CU-A-S0（拟议 挂起）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 挂起
- 旧供货批准可独自续用: 否
- 独立凭据: 无
- 原因:
  - 独立证据缺失或被撤：components/reader.pack；旧供货批准不能独自承担续用
```

### 恢复凭件

`$ python3 -m museum_update --state-dir <state> continuation-restore-evidence CU-A EV-A-INV-0007`

```text
🧾 已恢复 CU-A 的独立证据 EV-A-INV-0007
```

### 只把 C 移出值班处本机维修信任范围

`$ python3 -m museum_update --state-dir <state> continuation-trust C --remove`

```text
🔐 值班处本机维修信任范围：C 移出
```

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-C`

```text
📜 续用件 ART-CU-C-S0 已编成：机器 C，拟议结论=maintain
续用件: ART-CU-C-S0（单号 CU-C）
机器 C / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 维持运营
  - 依据: 独立合用盘验覆盖实际组合，可在位续用
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
  - components/reader.pack [continue] seal=retired batch=BATCH-ALPHA 独立证据=EV-C-INV-01, EV-C-CRED-READER 旧批准=OLD-C-reader.pack 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；由独立证据保全实际 digest，可在位续用
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-C-INV-01 旧批准=无 适用范围=C 目标槽 b 组合 sha256:c168f6d09fc1b…；供货签章仍有效
```

### 原本能正常试启的 C 因信任范围变化不能取得接班

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-C`

```text
🔎 续用单 CU-C 目标槽试启结论：suspend
# 续用单 CU-C（机器 C / 目标槽 b）
- 续用件: ART-CU-C-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 挂起
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-C-INV-01 (inventory)
  - components/index.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-CRED-READER (credential)
  - system/core.bin: EV-C-INV-01 (inventory)
  - system/selftest.bin: EV-C-INV-01 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 值班处本机维修信任范围/夜间操作资格不覆盖该机，试启不能取得接班
```

### 恢复信任范围后 C 再次维持运营

`$ python3 -m museum_update --state-dir <state> continuation-trust C`

```text
🔐 值班处本机维修信任范围：C 加入
```

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-C`

```text
🔎 续用单 CU-C 目标槽试启结论：running
# 续用单 CU-C（机器 C / 目标槽 b）
- 续用件: ART-CU-C-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 维持运营（已试启）
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-C-INV-01 (inventory)
  - components/index.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-CRED-READER (credential)
  - system/core.bin: EV-C-INV-01 (inventory)
  - system/selftest.bin: EV-C-INV-01 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 目标槽试启合格，维持运营
```

`$ python3 -m museum_update --state-dir <state> continuation-issue CU-A`

```text
📜 续用件 ART-CU-A-S0 已编成：机器 A，拟议结论=maintain
续用件: ART-CU-A-S0（单号 CU-A）
机器 A / 目标槽 b / 维修窗口 MW-NIGHT-1
馆内公告: NOTICE-G6-CONT-01；旧供货批准足以单独续用: 否
拟议结论: 维持运营
  - 依据: 独立合用盘验覆盖实际组合，可在位续用
逐件:
  - components/fonts.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/index.pack [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - components/reader.pack [continue] seal=retired batch=BATCH-ALPHA-OLD 独立证据=EV-A-INV-0007 旧批准=OLD-A-reader.pack 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；由独立证据保全实际 digest，可在位续用
  - system/core.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
  - system/selftest.bin [continue] seal=active batch=BATCH-ALPHA 独立证据=EV-A-INV-0007 旧批准=无 适用范围=A 目标槽 b 组合 sha256:61846f8587020…；供货签章仍有效
```

### A 先取得一次 signed 试启回单

`$ python3 -m museum_update --state-dir <state> continuation-trial CU-A`

```text
🔎 续用单 CU-A 目标槽试启结论：running
# 续用单 CU-A（机器 A / 目标槽 b）
- 续用件: ART-CU-A-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 维持运营（已试启）
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-A-INV-0007 (inventory)
  - components/index.pack: EV-A-INV-0007 (inventory)
  - components/reader.pack: EV-A-INV-0007 (inventory)
  - system/core.bin: EV-A-INV-0007 (inventory)
  - system/selftest.bin: EV-A-INV-0007 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 目标槽试启合格，维持运营
```

### 同一班次中途替换 A 的一枚部件（不重写历史盘验）

`$ python3 -m museum_update --state-dir <state> continuation-replace A components/reader.pack --instance B_READER_REPL --batch BATCH-X`

```text
🔧 A 中途替换 components/reader.pack：sha256:b9eec89943a… → sha256:7fb871a4a2a…（历史盘验不重写）
```

### 哪些已签回单仍能据以操作

`$ python3 -m museum_update --state-dir <state> continuation-applicability A`

```text
# A 中途替换后已签回单的可操作性
- CT-A-0002（CU-A，班0，running）: 整组合授权失效；仅未变部件 components/fonts.pack, components/index.pack, system/core.bin, system/selftest.bin 仍可据以操作，变更部件 components/reader.pack 定向撤回
- CT-A-0005（CU-A-ALT，班0，running）: 整组合授权失效；仅未变部件 components/fonts.pack, components/index.pack, system/core.bin, system/selftest.bin 仍可据以操作，变更部件 components/reader.pack 定向撤回
- CT-A-0006（CU-A，班0，suspend）: 整组合授权失效；仅未变部件 components/fonts.pack, components/index.pack, system/core.bin, system/selftest.bin 仍可据以操作，变更部件 components/reader.pack 定向撤回
- CT-A-0009（CU-A，班0，running）: 整组合授权失效；仅未变部件 components/fonts.pack, components/index.pack, system/core.bin, system/selftest.bin 仍可据以操作，变更部件 components/reader.pack 定向撤回
```

### 凭单号查询 C 的槽位、凭据与运行状态

`$ python3 -m museum_update --state-dir <state> continuation-query CU-C`

```text
# 续用单 CU-C（机器 C / 目标槽 b）
- 续用件: ART-CU-C-S0（拟议 维持运营）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 维持运营（已试启）
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/fonts.pack: EV-C-INV-01 (inventory)
  - components/index.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-INV-01 (inventory)
  - components/reader.pack: EV-C-CRED-READER (credential)
  - system/core.bin: EV-C-INV-01 (inventory)
  - system/selftest.bin: EV-C-INV-01 (inventory)
- 原因:
  - 独立合用盘验覆盖实际组合，可在位续用
  - 目标槽试启合格，维持运营
```

### 凭单号查询 B 的槽位、凭据与挂起状态

`$ python3 -m museum_update --state-dir <state> continuation-query CU-B`

```text
# 续用单 CU-B（机器 B / 目标槽 b）
- 续用件: ART-CU-B-S0（拟议 挂起）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 挂起
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/reader.pack: EV-B-CRED-READER (credential)
- 原因:
  - 换入件 components/reader.pack 组成的新组合没有合用记录，定向撤回换入件，服务挂起
```

### 凭单号查询 D 的槽位、凭据与隔离状态

`$ python3 -m museum_update --state-dir <state> continuation-query CU-D`

```text
# 续用单 CU-D（机器 D / 目标槽 b）
- 续用件: ART-CU-D-S0（拟议 隔离）
- 已校验槽位: True；槽内字节与续用件范围一致
- 实际运行/隔离状态: 隔离
- 旧供货批准可独自续用: 否
- 独立凭据:
  - components/index.pack: EV-D-CRED-INDEX (credential)
  - components/reader.pack: EV-D-CRED-READER (credential)
- 原因:
  - 两件均单独有证，但实际拼接的组合批次不配对，整体隔离
```
