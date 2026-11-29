# 运送见证端到端演示：交运件、可装机范围、待验库位与底盘唯一性

本记录由 `scripts/transport_witness_demo.py` 实际执行生成；所有判定均来自持久化的
`transport-state.json` / `receiving-state.json` / `controller-state.json` 与追加式 JSONL。

## 自动核对点

- ✅ 完好箱两袋均入场且签收后状态为 consumed
- ✅ A 箱四袋全部 sealed_hold（即使字节摘要未变）
- ✅ B1/B2 入场且 B3 封存
- ✅ B3 不能被任何放行单领用
- ✅ 封存袋装机以退出码 2 停止
- ✅ 库位占用时返回封存提示
- ✅ CN-RESTORED 三袋全部 blocked_pending_location
- ✅ 库位释放后恢复件三袋均按完好见证入场（库房规则恢复，而非假定签收）
- ✅ 两张候选回单均为 candidate 且底盘仍 admitted 未锁定
- ✅ 主机失败后底盘恢复 admitted 且可再指定
- ✅ 备用机合同 signed_off，底盘 consumed；主机合同未签收
- ✅ 抹除已签收合同被退出码 2 拒绝
- ✅ 整箱下第二馆拆领被退出码 2 拒绝
- ✅ 运行 A 的 CN-FIXED-A 底盘已消耗
- ✅ 两次固定发车各自的底盘都独立签收消耗，不存在二次领用

## 实际命令与输出


---

# 第一趟：新包完好到货、撤见证改范围、待验库位占用

### 初始化第一趟货运/值班库状态

`$ python3 -m museum_update freight-init --freight-dir /workspace/state/freight-trip1 --force`

```text
✅ 货运/值班库状态已初始化: /workspace/state/freight-trip1
```

`$ python3 -m museum_update register-vehicle --freight-dir /workspace/state/freight-trip1 --vehicle VEH-F1 --device DEV-F1`

```text
✅ 车辆 VEH-F1 绑定唯一上车见证设备 DEV-F1
```

`$ python3 -m museum_update register-station --freight-dir /workspace/state/freight-trip1 --station J1 --name 整箱接驳站 --capability box`

```text
✅ 接驳站 J1 能力=box
```

`$ python3 -m museum_update register-station --freight-dir /workspace/state/freight-trip1 --station J2 --name 分袋接驳站甲 --capability bag`

```text
✅ 接驳站 J2 能力=bag
```

`$ python3 -m museum_update register-station --freight-dir /workspace/state/freight-trip1 --station J3 --name 分袋接驳站乙 --capability bag`

```text
✅ 接驳站 J3 能力=bag
```

`$ python3 -m museum_update register-route --freight-dir /workspace/state/freight-trip1 --route R-BOX --stations J1,J2`

```text
✅ 路线 R-BOX: J1 -> J2
```

`$ python3 -m museum_update register-route --freight-dir /workspace/state/freight-trip1 --route R-BAG --stations J2,J3`

```text
✅ 路线 R-BAG: J2 -> J3
```

`$ python3 -m museum_update register-location --freight-dir /workspace/state/freight-trip1 --location Q-NIGHT --note 夜到件必须经过的唯一待验库位`

```text
✅ 值班库登记待验库位 Q-NIGHT
```

### 目的馆控制器（三台模拟机同一起点）

`$ python3 -m museum_update init --state-dir /workspace/state/ctl-trip1 --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/ctl-trip1/controller-state.json
```


## 1a 新包走一趟完好到货并真实装机

### 发运席核验批准字节、封装盘点并签整箱封交件

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip1 --config /workspace/state/freight-configs/healthy.json`

```text
✅ 发运席签发交运件 CN-HEALTHY（整箱共同责任封交件，2 袋，车 VEH-F1）
```

### 第 1 程 J1 整箱交接（整箱站无需理解内袋）

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-HEALTHY`

```text
✅ 第 1 程 J1 合法交接，见证已登记，盘点完整
```

### 第 2 程 J2 整箱交接

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-HEALTHY`

```text
✅ 第 2 程 J2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip1 --consignment CN-HEALTHY`

```text
🚚 交运件 CN-HEALTHY 抵达目的馆交接点
```

### 见证链完整 => 全袋可入场

`$ python3 -m museum_update evaluate --freight-dir /workspace/state/freight-trip1 --consignment CN-HEALTHY`

```text
交运件 CN-HEALTHY 可装机范围评估（仅按运送见证，与字节摘要无关）:
- BAG-H1: 可入场 — 整箱封交件全程共同责任见证完整，全箱可按封交承诺领用
- BAG-H2: 可入场 — 整箱封交件全程共同责任见证完整，全箱可按封交承诺领用
```

### 值班库实物复核摘要后收入可装库存

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip1 --consignment CN-HEALTHY --location Q-NIGHT`

```text
✅ 值班库收货：入场可装 ['BAG-H1', 'BAG-H2']；封存待验 无
```

`$ python3 -m museum_update make-release-note --freight-dir /workspace/state/freight-trip1 --config /workspace/state/freight-configs/rn-healthy.json --output /workspace/state/freight-configs/release-healthy.json`

```text
✅ 放行单（装机闸门凭据）已写出: /workspace/state/freight-configs/release-healthy.json
```

### 真实装机：放行单闸门通过后才允许核对写槽（摘要核验仍保留）

`$ python3 -m museum_update install --state-dir /workspace/state/ctl-trip1 /workspace/state/freight-configs/order-healthy.json`

```text
✅ 安装单 TICKET-M2-HEALTHY 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

`$ python3 -m museum_update boot --state-dir /workspace/state/ctl-trip1 M2 --result pass --note 完好到货后的实际试启`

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
- R-M2-0002 班0 b槽 第6代 boot_self_check=pass (sig 5a618e9660e1…)；完好到货后的实际试启

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-HEALTHY 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

### 试启合格后值班库签收，实物袋转为已消耗

`$ python3 -m museum_update signoff --freight-dir /workspace/state/freight-trip1 --release-note RN-HEALTHY`

```text
🖋️ 试启合格后签收完成，袋 ['BAG-H1', 'BAG-H2'] 已消耗，合同=None
```

### 货主凭运单查到每袋已入场、装机并消耗

`$ python3 -m museum_update waybill --freight-dir /workspace/state/freight-trip1 --consignment CN-HEALTHY`

```text
运单 CN-HEALTHY（box_joint_seal / VEH-F1 / R-BOX）状态=arrived
每一袋处置:
- BAG-H1 [chassis] 批准=ORD-G6-MAIN 运输=admitted 库房=consumed 库位=installable-inventory 合同=RELEASE-RN-HEALTHY 处置=consumed_after_trial
- BAG-H2 [main_only] 批准=ORD-G6-MAIN 运输=admitted 库房=consumed 库位=installable-inventory 合同=RELEASE-RN-HEALTHY 处置=consumed_after_trial
可查询时间线:
- [receiving/arrival_received] 值班库按实物见证收货：2 袋入场可装，0 袋封存待验。
- [receiving/release_note_issued] 值班库就 2 袋开放行单 RN-HEALTHY，装机单 TICKET-M2-HEALTHY 获准进入写槽。
- [transport/consignment_sealed] 发运席就 CN-HEALTHY 签发整箱共同责任封交件，封装 2 袋，盘点 2 件。
- [transport/handoff_witnessed] 交运件 CN-HEALTHY 在 J1 完成合法交接并登记见证，盘点 2 件。
- [transport/handoff_witnessed] 交运件 CN-HEALTHY 在 J2 完成合法交接并登记见证，盘点 2 件。
- [transport/consignment_arrived] 交运件 CN-HEALTHY 随VEH-F1 抵达目的馆交接点，等待值班库按实物见证判定。
```


## 1b 只撤下一程合法交接的见证：摘要不变，可装机范围改变

### 周五 A 箱四袋随箱封运，路线含整箱接驳站 J1

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip1 --config /workspace/state/freight-configs/friday-a.json`

```text
✅ 发运席签发交运件 CN-FRIDAY-A（整箱共同责任封交件，4 袋，车 VEH-F1）
```

### 合法交接但无签名见证（实物与摘要仍在）

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-A --withdraw-scope box --reason 撤下 J1 整箱交接见证`

```text
⚠️ 第 1 程 J1 完成交接，但对应保护见证已撤（无签名见证）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-A`

```text
✅ 第 2 程 J2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-A`

```text
🚚 交运件 CN-FRIDAY-A 抵达目的馆交接点
```

### 整箱共同责任 => 一袋失证即全箱失去直接领用承诺

`$ python3 -m museum_update evaluate --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-A`

```text
交运件 CN-FRIDAY-A 可装机范围评估（仅按运送见证，与字节摘要无关）:
- BAG-A1: 封存 — 整箱见证在第 1 程缺失；整箱接驳站不理解内袋，任一袋失去保护见证即丧失全箱直接领用承诺，只能封存待验
- BAG-A2: 封存 — 整箱见证在第 1 程缺失；整箱接驳站不理解内袋，任一袋失去保护见证即丧失全箱直接领用承诺，只能封存待验
- BAG-A3: 封存 — 整箱见证在第 1 程缺失；整箱接驳站不理解内袋，任一袋失去保护见证即丧失全箱直接领用承诺，只能封存待验
- BAG-A4: 封存 — 整箱见证在第 1 程缺失；整箱接驳站不理解内袋，任一袋失去保护见证即丧失全箱直接领用承诺，只能封存待验
```

### 值班库把四袋全部封存待验，无一入场

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-A --location Q-NIGHT`

```text
✅ 值班库收货：入场可装 无；封存待验 ['BAG-A1', 'BAG-A2', 'BAG-A3', 'BAG-A4']
```


## 1c 分袋路线：只承认完好子集，恰能组成独立批准的备用槽包

### 周五 B 走全程可分袋路线 R-BAG

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip1 --config /workspace/state/freight-configs/friday-b.json`

```text
✅ 发运席签发交运件 CN-FRIDAY-B（分袋封运链，3 袋，车 VEH-F1）
```

### 只撤 B3 的分袋见证，B1/B2 逐程见证完整

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-B --withdraw-scope bag --withdraw-bag BAG-B3 --reason B3 一袋失去保护见证`

```text
⚠️ 第 1 程 J2 完成交接，但对应保护见证已撤（无签名见证）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-B`

```text
✅ 第 2 程 J3 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-B`

```text
🚚 交运件 CN-FRIDAY-B 抵达目的馆交接点
```

### B1/B2 可独立接收；B3 封存

`$ python3 -m museum_update evaluate --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-B`

```text
交运件 CN-FRIDAY-B 可装机范围评估（仅按运送见证，与字节摘要无关）:
- BAG-B1: 可入场 — 分袋链每一程均有该袋的登记见证
- BAG-B2: 可入场 — 分袋链每一程均有该袋的登记见证
- BAG-B3: 封存 — 第 1 程站 J2 缺少该袋的登记见证
```

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip1 --consignment CN-FRIDAY-B --location Q-NIGHT`

```text
✅ 值班库收货：入场可装 ['BAG-B1', 'BAG-B2']；封存待验 ['BAG-B3']
```

`$ python3 -m museum_update register-rule --freight-dir /workspace/state/freight-trip1 --rule RULE-SPARE --machine M3 --roles chassis,spare_only`

```text
✅ 装配规则 RULE-SPARE（机 M3）要求角色 ['chassis', 'spare_only']
```

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip1 --contract K-SPARE --customer 备用槽客户 --machine M3 --rule RULE-SPARE --roles chassis,spare_only`

```text
📝 合同 K-SPARE 取得候选回单 CAND-0001；候选回单不锁定底盘
```

### 完好子集按实际批准规则组成备用槽包并指定

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip1 --contract K-SPARE --consignment CN-FRIDAY-B --bags BAG-B1,BAG-B2`

```text
🔒 组合 ['BAG-B1', 'BAG-B2'] 已指定给合同 K-SPARE（底盘此刻才锁定）
```

### 封存袋驱动的装机必须在写槽前被闸门拒绝

`$ python3 -m museum_update --state-dir /workspace/state/ctl-trip1 install /workspace/state/freight-configs/order-sealed.json`

```text

[stderr] 错误: 袋 BAG-B3 见证不完整或处于封存，不能装机
```


## 1d 恢复同一交运件但唯一待验库位被其他单占用

### 其他单先占用夜到件唯一待验库位

`$ python3 -m museum_update occupy-location --freight-dir /workspace/state/freight-trip1 --location Q-NIGHT --reference OTHER-NIGHT-ORDER-7`

```text
🚧 库位 Q-NIGHT 已被其他单 OTHER-NIGHT-ORDER-7 占用
```

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip1 --config /workspace/state/freight-configs/restored.json`

```text
✅ 发运席签发交运件 CN-RESTORED（分袋封运链，3 袋，车 VEH-F1）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-RESTORED`

```text
✅ 第 1 程 J2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip1 --consignment CN-RESTORED`

```text
✅ 第 2 程 J3 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip1 --consignment CN-RESTORED`

```text
🚚 交运件 CN-RESTORED 抵达目的馆交接点
```

### 库位被占 => 按库房规则实物封存待验，不能假定直接签收

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip1 --consignment CN-RESTORED --location Q-NIGHT`

```text
🚧 夜到件必须经过的唯一待验库位 Q-NIGHT 已被其他单 OTHER-NIGHT-ORDER-7 占用；按库房规则实物封存待验，不能假定直接签收
```

### 其他单处理完毕，释放库位

`$ python3 -m museum_update release-location --freight-dir /workspace/state/freight-trip1 --location Q-NIGHT`

```text
🔓 库位 Q-NIGHT 已释放
```

### 重新按库房规则收取：见证完好袋入场

`$ python3 -m museum_update reprocess --freight-dir /workspace/state/freight-trip1 --consignment CN-RESTORED`

```text
✅ 库位释放后重新收取完成（held=False）
```

### 第一趟结束时的实物盘点

`$ python3 -m museum_update inventory --freight-dir /workspace/state/freight-trip1`

```text
实物盘点：共 9 袋
- sealed_hold (4): ['BAG-A1', 'BAG-A2', 'BAG-A3', 'BAG-A4']
- admitted (3): ['BAG-B1', 'BAG-B2', 'BAG-B3']
- consumed (2): ['BAG-H1', 'BAG-H2']
待验库位占用:
- Q-NIGHT: 空闲
```


---

# 第二趟：一车三真实内袋、一只底盘、两份合同

`$ python3 -m museum_update freight-init --freight-dir /workspace/state/freight-trip2 --force`

```text
✅ 货运/值班库状态已初始化: /workspace/state/freight-trip2
```

`$ python3 -m museum_update register-vehicle --freight-dir /workspace/state/freight-trip2 --vehicle VEH-F2 --device DEV-F2`

```text
✅ 车辆 VEH-F2 绑定唯一上车见证设备 DEV-F2
```

`$ python3 -m museum_update register-station --freight-dir /workspace/state/freight-trip2 --station K1 --name 分袋接驳站甲 --capability bag`

```text
✅ 接驳站 K1 能力=bag
```

`$ python3 -m museum_update register-station --freight-dir /workspace/state/freight-trip2 --station K2 --name 分袋接驳站乙 --capability bag`

```text
✅ 接驳站 K2 能力=bag
```

`$ python3 -m museum_update register-route --freight-dir /workspace/state/freight-trip2 --route R-SPLIT --stations K1,K2`

```text
✅ 路线 R-SPLIT: K1 -> K2
```

`$ python3 -m museum_update register-route --freight-dir /workspace/state/freight-trip2 --route R-BOX2 --stations K1,K2`

```text
✅ 路线 R-BOX2: K1 -> K2
```

`$ python3 -m museum_update register-location --freight-dir /workspace/state/freight-trip2 --location Q-NIGHT2`

```text
✅ 值班库登记待验库位 Q-NIGHT2
```

### 第二趟：主机整包规则（需底盘+主机袋）

`$ python3 -m museum_update register-rule --freight-dir /workspace/state/freight-trip2 --rule RULE-MAIN --machine M2 --roles chassis,main_only`

```text
✅ 装配规则 RULE-MAIN（机 M2）要求角色 ['chassis', 'main_only']
```

### 备用机包规则（需同一底盘+备用机袋）

`$ python3 -m museum_update register-rule --freight-dir /workspace/state/freight-trip2 --rule RULE-STANDBY --machine M3 --roles chassis,standby_only`

```text
✅ 装配规则 RULE-STANDBY（机 M3）要求角色 ['chassis', 'standby_only']
```

`$ python3 -m museum_update init --state-dir /workspace/state/ctl-trip2-main --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/ctl-trip2-main/controller-state.json
```

`$ python3 -m museum_update init --state-dir /workspace/state/ctl-trip2-standby --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/ctl-trip2-standby/controller-state.json
```


## 2a 分袋链：组合在到货席、按实测结果才可指定给一家

### 同一辆车三只真实内袋，底盘只有一只

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/trip2-split.json`

```text
✅ 发运席签发交运件 CN-SPLIT3（分袋封运链，3 袋，车 VEH-F2）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-SPLIT3`

```text
✅ 第 1 程 K1 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-SPLIT3`

```text
✅ 第 2 程 K2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip2 --consignment CN-SPLIT3`

```text
🚚 交运件 CN-SPLIT3 抵达目的馆交接点
```

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip2 --consignment CN-SPLIT3 --location Q-NIGHT2`

```text
✅ 值班库收货：入场可装 ['BAG-CHASSIS', 'BAG-MAIN', 'BAG-STANDBY']；封存待验 无
```

### 两张候选回单在登记时同样合法

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip2 --contract K-MAIN --customer 主机客户 --machine M2 --rule RULE-MAIN --roles chassis,main_only`

```text
📝 合同 K-MAIN 取得候选回单 CAND-0001；候选回单不锁定底盘
```

### 候选回单不锁住底盘

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY --customer 备用机客户 --machine M3 --rule RULE-STANDBY --roles chassis,standby_only`

```text
📝 合同 K-STANDBY 取得候选回单 CAND-0002；候选回单不锁定底盘
```

### 先按主机实测前的候选指定主机组合

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip2 --contract K-MAIN --consignment CN-SPLIT3 --bags BAG-CHASSIS,BAG-MAIN`

```text
🔒 组合 ['BAG-CHASSIS', 'BAG-MAIN'] 已指定给合同 K-MAIN（底盘此刻才锁定）
```

`$ python3 -m museum_update make-release-note --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/rn-main.json --output /workspace/state/freight-configs/release-main.json`

```text
✅ 放行单（装机闸门凭据）已写出: /workspace/state/freight-configs/release-main.json
```

`$ python3 -m museum_update install --state-dir /workspace/state/ctl-trip2-main /workspace/state/freight-configs/order-main.json`

```text
✅ 安装单 TICKET-MAIN-TRIAL 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

### 主机试启失败（材料合格不等于接班）

`$ python3 -m museum_update boot --state-dir /workspace/state/ctl-trip2-main M2 --result fail --note 主机实测不合格`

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
  - 班0 b槽/第6代 回执 R-M2-0002: 主机实测不合格

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=fail (sig 693b09e2aac4…)；主机实测不合格
- R-M2-0003 班0 a槽 第5代 recovery_self_check=pass (sig 4febd4d6ac0e…)；控制器切回旧槽后的恢复自检

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-MAIN-TRIAL 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #7 [rollback_recovery] 满足有据可查的回退条件：已切回 a 槽第 5 代，恢复自检通过，服务保留。
```

### 未签收 => 释放预留，底盘未被消耗

`$ python3 -m museum_update release-failed-trial --freight-dir /workspace/state/freight-trip2 --contract K-MAIN`

```text
↩️ 合同 K-MAIN 试启失败（未签收），预留已释放，底盘可另行指定
```

### 改给备用机装：同一底盘此刻才锁定给备用机客户

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY --consignment CN-SPLIT3 --bags BAG-CHASSIS,BAG-STANDBY`

```text
🔒 组合 ['BAG-CHASSIS', 'BAG-STANDBY'] 已指定给合同 K-STANDBY（底盘此刻才锁定）
```

`$ python3 -m museum_update make-release-note --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/rn-standby.json --output /workspace/state/freight-configs/release-standby.json`

```text
✅ 放行单（装机闸门凭据）已写出: /workspace/state/freight-configs/release-standby.json
```

`$ python3 -m museum_update install --state-dir /workspace/state/ctl-trip2-standby /workspace/state/freight-configs/order-standby.json`

```text
✅ 安装单 TICKET-STANDBY-OK 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
```

`$ python3 -m museum_update boot --state-dir /workspace/state/ctl-trip2-standby M3 --result pass --note 备用机实测合格`

```text
✅ 开机自检回执已记录。
# M3（丙机 / BING-0003）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M3 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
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
- R-M3-0002 班0 b槽 第6代 boot_self_check=pass (sig c770e7a8df70…)；备用机实测合格

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-STANDBY-OK 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

### 只有备用机客户拿到实际试启合格结果并签收

`$ python3 -m museum_update signoff --freight-dir /workspace/state/freight-trip2 --release-note RN-STANDBY`

```text
🖋️ 试启合格后签收完成，袋 ['BAG-CHASSIS', 'BAG-STANDBY'] 已消耗，合同=K-STANDBY
```

### 第一次装机+实物盘点：底盘已消耗

`$ python3 -m museum_update inventory --freight-dir /workspace/state/freight-trip2`

```text
实物盘点：共 3 袋
- consumed (2): ['BAG-CHASSIS', 'BAG-STANDBY']
- admitted (1): ['BAG-MAIN']
待验库位占用:
- Q-NIGHT2: 空闲
```

### 已签收合同禁止作废，底盘不可能再供第二方

`$ python3 -m museum_update void-contract --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY --reason 试图事后抹合同`

```text

[stderr] 错误: 已签收合同不可抹除：不能靠事后删除合同让已用底盘供第二方再领
```

### 货主运单：每袋处置、合同归属与消耗全程可查

`$ python3 -m museum_update waybill --freight-dir /workspace/state/freight-trip2 --consignment CN-SPLIT3`

```text
运单 CN-SPLIT3（per_bag_chain / VEH-F2 / R-SPLIT）状态=arrived
每一袋处置:
- BAG-CHASSIS [chassis] 批准=ORD-G6-MAIN 运输=admitted 库房=consumed 库位=installable-inventory 合同=K-STANDBY 处置=consumed_after_trial
- BAG-MAIN [main_only] 批准=ORD-G6-MAIN 运输=admitted 库房=admitted 库位=installable-inventory 合同=- 处置=admitted
- BAG-STANDBY [standby_only] 批准=ORD-G6-STANDBY 运输=admitted 库房=consumed 库位=installable-inventory 合同=K-STANDBY 处置=consumed_after_trial
可查询时间线:
- [receiving/arrival_received] 值班库按实物见证收货：3 袋入场可装，0 袋封存待验。
- [transport/consignment_sealed] 发运席就 CN-SPLIT3 签发分袋封运链，封装 3 袋，盘点 3 件。
- [transport/handoff_witnessed] 交运件 CN-SPLIT3 在 K1 完成合法交接并登记见证，盘点 3 件。
- [receiving/combination_designated] 到货席依据分袋/实物见证把组合 ['BAG-CHASSIS', 'BAG-MAIN'] 指定给合同 K-MAIN；底盘此刻才被锁定。
- [transport/handoff_witnessed] 交运件 CN-SPLIT3 在 K2 完成合法交接并登记见证，盘点 3 件。
- [receiving/release_note_issued] 值班库就 2 袋开放行单 RN-MAIN，装机单 TICKET-MAIN-TRIAL 获准进入写槽。
- [transport/consignment_arrived] 交运件 CN-SPLIT3 随VEH-F2 抵达目的馆交接点，等待值班库按实物见证判定。
- [receiving/combination_designated] 到货席依据分袋/实物见证把组合 ['BAG-CHASSIS', 'BAG-STANDBY'] 指定给合同 K-STANDBY；底盘此刻才被锁定。
- [receiving/release_note_issued] 值班库就 2 袋开放行单 RN-STANDBY，装机单 TICKET-STANDBY-OK 获准进入写槽。
```


## 2b 整箱共同责任封运：保一馆完整可装权，另一馆无权拆底盘

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip2 --contract K-MAIN-BOX --customer 主机客户（整箱方案） --machine M2 --rule RULE-MAIN --roles chassis,main_only`

```text
📝 合同 K-MAIN-BOX 取得候选回单 CAND-0003；候选回单不锁定底盘
```

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY-BOX --customer 备用机客户（整箱方案） --machine M3 --rule RULE-STANDBY --roles chassis,standby_only`

```text
📝 合同 K-STANDBY-BOX 取得候选回单 CAND-0004；候选回单不锁定底盘
```

### 发运席签整箱封交件，把已验证组合按共同责任封给主机馆 K-MAIN-BOX

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/trip2-box.json`

```text
✅ 发运席签发交运件 CN-BOX3（整箱共同责任封交件，3 袋，车 VEH-F2）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-BOX3`

```text
✅ 第 1 程 K1 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-BOX3`

```text
✅ 第 2 程 K2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip2 --consignment CN-BOX3`

```text
🚚 交运件 CN-BOX3 抵达目的馆交接点
```

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip2 --consignment CN-BOX3 --location Q-NIGHT2`

```text
✅ 值班库收货：入场可装 ['BX-BAG-CHASSIS', 'BX-BAG-MAIN', 'BX-BAG-STANDBY']；封存待验 无
```

### 备用机馆后来审验没超标，也无权拆走整箱内底盘

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY-BOX --consignment CN-BOX3 --bags BX-BAG-CHASSIS,BX-BAG-STANDBY`

```text

[stderr] 错误: 整箱封交件已按共同责任封给 K-MAIN-BOX；K-STANDBY-BOX 即使审验没超标也无权拆走箱内底盘/内袋
```

### 封交指定的主机馆仍保有整箱完整可装的权利

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip2 --contract K-MAIN-BOX --consignment CN-BOX3 --bags BX-BAG-CHASSIS,BX-BAG-MAIN,BX-BAG-STANDBY`

```text
🔒 组合 ['BX-BAG-CHASSIS', 'BX-BAG-MAIN', 'BX-BAG-STANDBY'] 已指定给合同 K-MAIN-BOX（底盘此刻才锁定）
```


## 2c 固定发车、只更换一台目的机的装配准入：两次装机与盘点

### 固定发车记录 CN-FIXED-A：发运记录结构相同，仅目的机装配准入不同

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/CN-FIXED-A.json`

```text
✅ 发运席签发交运件 CN-FIXED-A（分袋封运链，3 袋，车 VEH-F2）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-A`

```text
✅ 第 1 程 K1 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-A`

```text
✅ 第 2 程 K2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-A`

```text
🚚 交运件 CN-FIXED-A 抵达目的馆交接点
```

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-A --location Q-NIGHT2`

```text
✅ 值班库收货：入场可装 ['FA-BAG-CHASSIS', 'FA-BAG-MAIN', 'FA-BAG-STANDBY']；封存待验 无
```

### 固定发车记录 CN-FIXED-B：发运记录结构相同，仅目的机装配准入不同

`$ python3 -m museum_update ship --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/CN-FIXED-B.json`

```text
✅ 发运席签发交运件 CN-FIXED-B（分袋封运链，3 袋，车 VEH-F2）
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-B`

```text
✅ 第 1 程 K1 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update handoff --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-B`

```text
✅ 第 2 程 K2 合法交接，见证已登记，盘点完整
```

`$ python3 -m museum_update arrive --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-B`

```text
🚚 交运件 CN-FIXED-B 抵达目的馆交接点
```

`$ python3 -m museum_update receive --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-B --location Q-NIGHT2`

```text
✅ 值班库收货：入场可装 ['FB-BAG-CHASSIS', 'FB-BAG-MAIN', 'FB-BAG-STANDBY']；封存待验 无
```

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip2 --contract K-MAIN-FIXED --customer 主机客户（固定发车） --machine M2 --rule RULE-MAIN --roles chassis,main_only`

```text
📝 合同 K-MAIN-FIXED 取得候选回单 CAND-0005；候选回单不锁定底盘
```

`$ python3 -m museum_update book-contract --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY-FIXED --customer 备用机客户（固定发车） --machine M3 --rule RULE-STANDBY --roles chassis,standby_only`

```text
📝 合同 K-STANDBY-FIXED 取得候选回单 CAND-0006；候选回单不锁定底盘
```

### 运行 A：只放行主机装配准入

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip2 --contract K-MAIN-FIXED --consignment CN-FIXED-A --bags FA-BAG-CHASSIS,FA-BAG-MAIN`

```text
🔒 组合 ['FA-BAG-CHASSIS', 'FA-BAG-MAIN'] 已指定给合同 K-MAIN-FIXED（底盘此刻才锁定）
```

`$ python3 -m museum_update make-release-note --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/rn-fixed-a.json --output /workspace/state/freight-configs/release-fixed-a.json`

```text
✅ 放行单（装机闸门凭据）已写出: /workspace/state/freight-configs/release-fixed-a.json
```

`$ python3 -m museum_update install --state-dir /workspace/state/ctl-trip2-main /workspace/state/freight-configs/order-fixed-a.json`

```text
✅ 安装单 TICKET-FIXED-A 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  5代/pass@班0
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
```

`$ python3 -m museum_update boot --state-dir /workspace/state/ctl-trip2-main M2 --result pass --note 运行 A 主机试启`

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
- 已经见到的失败:
  - 班0 b槽/第6代 回执 R-M2-0002: 主机实测不合格

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=fail (sig 693b09e2aac4…)；主机实测不合格
- R-M2-0003 班0 a槽 第5代 recovery_self_check=pass (sig 4febd4d6ac0e…)；控制器切回旧槽后的恢复自检
- R-M2-0004 班0 b槽 第6代 boot_self_check=pass (sig e1ad5bc35d4d…)；运行 A 主机试启

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-MAIN-TRIAL 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #7 [rollback_recovery] 满足有据可查的回退条件：已切回 a 槽第 5 代，恢复自检通过，服务保留。
- 班0 #8 [install_verified] 安装单 TICKET-FIXED-A 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #9 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #10 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #11 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #12 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
```

`$ python3 -m museum_update signoff --freight-dir /workspace/state/freight-trip2 --release-note RN-FIXED-A`

```text
🖋️ 试启合格后签收完成，袋 ['FA-BAG-CHASSIS', 'FA-BAG-MAIN'] 已消耗，合同=K-MAIN-FIXED
```

### 运行 A 后实物盘点

`$ python3 -m museum_update inventory --freight-dir /workspace/state/freight-trip2`

```text
实物盘点：共 12 袋
- consumed (4): ['BAG-CHASSIS', 'BAG-STANDBY', 'FA-BAG-CHASSIS', 'FA-BAG-MAIN']
- admitted (5): ['BAG-MAIN', 'FA-BAG-STANDBY', 'FB-BAG-CHASSIS', 'FB-BAG-MAIN', 'FB-BAG-STANDBY']
- reserved (3): ['BX-BAG-CHASSIS', 'BX-BAG-MAIN', 'BX-BAG-STANDBY']
待验库位占用:
- Q-NIGHT2: 空闲
```

### 运行 B：同份发运记录结构，仅更换为备用机装配准入

`$ python3 -m museum_update designate --freight-dir /workspace/state/freight-trip2 --contract K-STANDBY-FIXED --consignment CN-FIXED-B --bags FB-BAG-CHASSIS,FB-BAG-STANDBY`

```text
🔒 组合 ['FB-BAG-CHASSIS', 'FB-BAG-STANDBY'] 已指定给合同 K-STANDBY-FIXED（底盘此刻才锁定）
```

`$ python3 -m museum_update make-release-note --freight-dir /workspace/state/freight-trip2 --config /workspace/state/freight-configs/rn-fixed-b.json --output /workspace/state/freight-configs/release-fixed-b.json`

```text
✅ 放行单（装机闸门凭据）已写出: /workspace/state/freight-configs/release-fixed-b.json
```

`$ python3 -m museum_update install --state-dir /workspace/state/ctl-trip2-standby /workspace/state/freight-configs/order-fixed-b.json`

```text
✅ 安装单 TICKET-FIXED-B 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第六代已切为试启槽，等待开机自检  b:6代  b  5  未烧  6代/pass@班0
```

`$ python3 -m museum_update boot --state-dir /workspace/state/ctl-trip2-standby M3 --result pass --note 运行 B 备用机试启`

```text
✅ 开机自检回执已记录。
# M3（丙机 / BING-0003）

- 当前状态: **第六代已接班但未烧桥；后续失败仍可回退第五代** (`gen6_active_uncommitted`)
- 解释: M3 最近实际启动第 6 代且自检合格，但尚未烧桥；第 5 代仍可按条件回退。
- 班点: 第 0 班；距第 3 班停用点还有 3 个计数单位
- 启动槽: active=b, trial=b, rollback=a
  - a: 第5代, status=good, last_result=pass, set=sha256:c7a665b226ace8ac3…
  - b: 第6代, status=good, last_result=pass, set=sha256:c168f6d09fc1ba243…
- 最低可启动代次: 5（单调上升）；回旧版桥: 仍在
- 第 5 代在当前班点是否还能启动: 是
- 连续合格自检: 2
- 有据可查的回退条件:
  - 仅当 a 槽第五代摘要完好、自检为 good、最低代次 <=5，且未到第 3 班停用点时，才允许原地回退。
- 已经见到的失败: 无

## 历次试启动/恢复回执
- R-M3-0002 班0 b槽 第6代 boot_self_check=pass (sig c770e7a8df70…)；备用机实测合格
- R-M3-0003 班0 b槽 第6代 boot_self_check=pass (sig d14db917c0d5…)；运行 B 备用机试启

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-STANDBY-OK 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 1 次）。
- 班0 #7 [takeover_registered] 非现役 b 槽开机合格，已登记第 6 代接班；旧 a 槽保留为原地回退。
- 班0 #8 [install_verified] 安装单 TICKET-FIXED-B 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #9 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #10 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #11 [boot_pass] 第 6 代在 b 槽自检通过（连续合格 2 次）。
```

`$ python3 -m museum_update signoff --freight-dir /workspace/state/freight-trip2 --release-note RN-FIXED-B`

```text
🖋️ 试启合格后签收完成，袋 ['FB-BAG-CHASSIS', 'FB-BAG-STANDBY'] 已消耗，合同=K-STANDBY-FIXED
```

### 运行 B 后实物盘点：两次发车的底盘各自独立消耗

`$ python3 -m museum_update inventory --freight-dir /workspace/state/freight-trip2`

```text
实物盘点：共 12 袋
- consumed (6): ['BAG-CHASSIS', 'BAG-STANDBY', 'FA-BAG-CHASSIS', 'FA-BAG-MAIN', 'FB-BAG-CHASSIS', 'FB-BAG-STANDBY']
- admitted (3): ['BAG-MAIN', 'FA-BAG-STANDBY', 'FB-BAG-MAIN']
- reserved (3): ['BX-BAG-CHASSIS', 'BX-BAG-MAIN', 'BX-BAG-STANDBY']
待验库位占用:
- Q-NIGHT2: 空闲
```

`$ python3 -m museum_update waybill --freight-dir /workspace/state/freight-trip2 --consignment CN-FIXED-B`

```text
运单 CN-FIXED-B（per_bag_chain / VEH-F2 / R-SPLIT）状态=arrived
每一袋处置:
- FB-BAG-CHASSIS [chassis] 批准=ORD-G6-MAIN 运输=admitted 库房=consumed 库位=installable-inventory 合同=K-STANDBY-FIXED 处置=consumed_after_trial
- FB-BAG-MAIN [main_only] 批准=ORD-G6-MAIN 运输=admitted 库房=admitted 库位=installable-inventory 合同=- 处置=admitted
- FB-BAG-STANDBY [standby_only] 批准=ORD-G6-STANDBY 运输=admitted 库房=consumed 库位=installable-inventory 合同=K-STANDBY-FIXED 处置=consumed_after_trial
可查询时间线:
- [transport/consignment_sealed] 发运席就 CN-FIXED-B 签发分袋封运链，封装 3 袋，盘点 3 件。
- [receiving/arrival_received] 值班库按实物见证收货：3 袋入场可装，0 袋封存待验。
- [transport/handoff_witnessed] 交运件 CN-FIXED-B 在 K1 完成合法交接并登记见证，盘点 3 件。
- [transport/handoff_witnessed] 交运件 CN-FIXED-B 在 K2 完成合法交接并登记见证，盘点 3 件。
- [transport/consignment_arrived] 交运件 CN-FIXED-B 随VEH-F2 抵达目的馆交接点，等待值班库按实物见证判定。
- [receiving/combination_designated] 到货席依据分袋/实物见证把组合 ['FB-BAG-CHASSIS', 'FB-BAG-STANDBY'] 指定给合同 K-STANDBY-FIXED；底盘此刻才被锁定。
- [receiving/release_note_issued] 值班库就 2 袋开放行单 RN-FIXED-B，装机单 TICKET-FIXED-B 获准进入写槽。
```
