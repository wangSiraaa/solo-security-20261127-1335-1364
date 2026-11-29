# 恢复成功轨迹后，仅把接收人的独立签收改到其他订单

一张客户签单不能对应两次实际收款。改挂后，租用台不能向原单划款。

## 自动核对点

- ✅ 原单不得划款
- ✅ 收入仍为 0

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

持久状态: /workspace/state/rental-signoff/controller-state.json
```

### 乙机停首启前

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
   设备签名=229bc6e71dd4860d…（可移交，绑定本机本安装本套内容）
```

`$ python3 -m museum_update --state-dir <state> rental order M2 --mode sealed --customer tenant-z --deposit 100 --rent 300`

```text
🧾 租用单 RL-0001（sealed）建立，封签 SEAL-M2-0001
   客户=tenant-z 定金=100.00（held）
```

`$ python3 -m museum_update --state-dir <state> rental handover RL-0001`

```text
📤 RL-0001 交机给 tenant-z；回单写明「first_trial_boot_right」
```

### 成功轨迹：本端首启合格

`$ python3 -m museum_update --state-dir <state> rental boot RL-0001 --result pass --experiencer tenant-z`

```text
⏻ RL-0001 首次试启=pass 经历者=tenant-z 回执=R-M2-0002
   订单状态=delivered 租金=uncollected
```

### 取得接收人独立签收 SO-0001，先不收款

`$ python3 -m museum_update --state-dir <state> rental signoff RL-0001 --signed-by tenant-z`

```text
✍️ 独立签收 SO-0001：tenant-z 对 R-M2-0002 签收
```

### 丙机停首启前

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

`$ python3 -m museum_update --state-dir <state> rental seal M3`

```text
🔖 M3 已签发可移交试启封签 SEAL-M3-0002
   本机本次安装=INST-M3-0002 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=1662bb0aba2ce763…（可移交，绑定本机本安装本套内容）
```

### 另建一笔丙机租用单作为改挂目标

`$ python3 -m museum_update --state-dir <state> rental order M3 --mode sealed --customer tenant-z2 --deposit 90 --rent 280`

```text
🧾 租用单 RL-0002（sealed）建立，封签 SEAL-M3-0002
   客户=tenant-z2 定金=90.00（held）
```

### 仅把接收人独立签收改挂到另一订单

`$ python3 -m museum_update --state-dir <state> rental reassign-signoff SO-0001 RL-0002`

```text
📎 签收 SO-0001 改挂到 RL-0002
```

### 原单不能凭已改挂的签收划款

`$ python3 -m museum_update --state-dir <state> rental settle RL-0001`

```text
错误: 签收已改挂到其他订单，租用台不能向原单划款
```
