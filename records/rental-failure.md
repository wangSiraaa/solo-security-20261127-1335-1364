# 真实试启失败：已验机库不得按合格出库，首启客户定金不得当成合格机收入

同一台机器停在首次启动前，令它真正试启失败。控制器的失败回退和最低代次约束不变。

## 自动核对点

- ✅ 已验机库没有乙机
- ✅ 失败订单未认列收入
- ✅ 租金被扣住
- ✅ 失败机器不得按合格出库
- ✅ 已交原封但未开封：定金仍是在库负债
- ✅ 首启失败后定金不得当成已交合格机收入
- ✅ 首启失败订单定金为退款待办

## 实际命令与输出

### 同一起点：甲机已试启，乙、丙机停在第五代

`$ python3 -m museum_update --state-dir <state> init --force`

```text
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录
M3  丙机  第五代运行中（未烧桥，可回退）  a:5代  -  5  未烧  无记录

持久状态: /workspace/state/rental-failure/controller-state.json
```

### 乙机停在首启前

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

`$ python3 -m museum_update --state-dir <state> rental seal M2`

```text
🔖 M2 已签发可移交试启封签 SEAL-M2-0001
   本机本次安装=INST-M2-0001 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=4d4e761ec236a603…（可移交，绑定本机本安装本套内容）
```

### 验机营业见证交机单

`$ python3 -m museum_update --state-dir <state> rental order M2 --mode witnessed --customer guest-f --deposit 80 --rent 240`

```text
🧾 租用单 RL-0001（witnessed）建立，封签 SEAL-M2-0001
   客户=guest-f 定金=80.00（held）
```

### 本机真实试启失败；控制器按原回退条件恢复第五代

`$ python3 -m museum_update --state-dir <state> rental boot RL-0001 --result fail --experiencer lessor-op --note 外设探针真实失败`

```text
⏻ RL-0001 首次试启=fail 经历者=lessor-op 回执=R-M2-0002
   订单状态=failed 租金=withheld
```

### 失败：定金转退款待办，未认列为收入

`$ python3 -m museum_update --state-dir <state> rental revenue`

```text
{
  "held_deposits": [],
  "held_total": 0,
  "recognized_by_lot": {},
  "recognized_total": 0.0
}
```

### 已验机库不得让失败机器按合格出库

`$ python3 -m museum_update --state-dir <state> rental handover RL-0001`

```text
错误: 租用单 RL-0001 状态 failed，不能交机
```

### 控制器记录：失败后已回到第五代

`$ python3 -m museum_update --state-dir <state> show M2`

```text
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
  - 班0 b槽/第6代 回执 R-M2-0002: 外设探针真实失败

## 历次试启动/恢复回执
- R-M2-0002 班0 b槽 第6代 boot_self_check=fail (sig 5a11fa62cda2…)；外设探针真实失败
- R-M2-0003 班0 a槽 第5代 recovery_self_check=pass (sig 5b2ff9a1b685…)；控制器切回旧槽后的恢复自检

## 班次时间线
- 班0 #3 [install_verified] 安装单 TICKET-M2-G6-001 的字节、代次、组件清单和批准摘要核对通过。
- 班0 #4 [slot_written] 第 6 代已写入 b 槽并逐文件复核；写文件不等于接班。
- 班0 #5 [slot_switched] 启动选择器已设为 b 槽一次性试启；尚需开机自检回执。
- 班0 #6 [seal_issued] 安装席为本机本次安装签发可移交试启封签 SEAL-M2-0001。
- 班0 #7 [rental_order_created] 租用单 RL-0001 建立：witnessed 模式，绑定封签 SEAL-M2-0001。
- 班0 #8 [boot_fail] 第 6 代在 b 槽自检失败；材料合格不等于可以登记接班。
- 班0 #9 [rollback_recovery] 满足有据可查的回退条件：已切回 a 槽第 5 代，恢复自检通过，服务保留。
- 班0 #10 [rental_first_boot_failed] 租用单 RL-0001 首次试启实测失败：扣住租金、定金不入账。
```

### 丙机停在首启前

`$ python3 -m museum_update --state-dir <state> install orders/M3-gen6.json`

```text
✅ 安装单 TICKET-M3-G6-001 已完成写槽和切换，当前阶段=awaiting_boot
馆内终端本地更新控制器
逻辑班点: 第 0 班 / 统一停用点: 第 3 班 / 剩余班数: 3

机器号  名称  当前状态  现役槽/代次  试启槽  最低代次  桥  最近实际开机
------  ----  --------  -----------  ------  --------  --  ------------
M1  甲机  第六代已接班但未烧桥；后续失败仍可回退第五代  b:6代  -  5  未烧  6代/pass@班0
M2  乙机  第六代自检失败，已原地恢复到第五代  a:5代  -  5  未烧  5代/pass@班0
M3  丙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
```

`$ python3 -m museum_update --state-dir <state> rental seal M3`

```text
🔖 M3 已签发可移交试启封签 SEAL-M3-0002
   本机本次安装=INST-M3-0002 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=1d76b01eb49f1309…（可移交，绑定本机本安装本套内容）
```

### 首启营业：定金先作在库负债

`$ python3 -m museum_update --state-dir <state> rental order M3 --mode sealed --customer tenant-f --deposit 90 --rent 280`

```text
🧾 租用单 RL-0002（sealed）建立，封签 SEAL-M3-0002
   客户=tenant-f 定金=90.00（held）
```

### 原封机会已交到租客接收端（尚未开封）

`$ python3 -m museum_update --state-dir <state> rental handover RL-0002`

```text
📤 RL-0002 交机给 tenant-f；回单写明「first_trial_boot_right」
```

### 租客端真实首启失败

`$ python3 -m museum_update --state-dir <state> rental boot RL-0002 --result fail --experiencer tenant-f --note 租客端真实首启失败`

```text
⏻ RL-0002 首次试启=fail 经历者=tenant-f 回执=R-M3-0004
   订单状态=failed 租金=withheld
```
