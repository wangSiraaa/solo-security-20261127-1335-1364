# 换机另开一笔，核验两处原始业务记录

换机不重置已花掉的首次机会，也不重复计定金。原单与新单各保留完整记录且相互独立。

## 自动核对点

- ✅ 原单标记为已换机并指向新单
- ✅ 新单记录 replaces 原单
- ✅ 新单使用不同机器/封签/安装
- ✅ 定金只计一次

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

持久状态: /workspace/state/rental-swap/controller-state.json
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
   设备签名=c84fc28a841fe3b7…（可移交，绑定本机本安装本套内容）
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
M2  乙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
M3  丙机  第六代已切为试启槽，等待开机自检  a:5代  b  5  未烧  无记录
```

`$ python3 -m museum_update --state-dir <state> rental seal M3`

```text
🔖 M3 已签发可移交试启封签 SEAL-M3-0002
   本机本次安装=INST-M3-0002 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=97188160945dc41f…（可移交，绑定本机本安装本套内容）
```

### 原单：乙机完整首启

`$ python3 -m museum_update --state-dir <state> rental order M2 --mode sealed --customer tenant-s --deposit 100 --rent 300`

```text
🧾 租用单 RL-0001（sealed）建立，封签 SEAL-M2-0001
   客户=tenant-s 定金=100.00（held）
```

### 换机：另开一笔丙机租用单，原、新两处原始记录都保留

`$ python3 -m museum_update --state-dir <state> rental swap RL-0001 M3`

```text
🔄 RL-0001 换机另开 RL-0002（M3）；两笔原始记录均保留且已互验。
```

### 核验两处原始业务记录的对应关系与独立性

`$ python3 -m museum_update --state-dir <state> rental verify-swap RL-0001`

```text
✅ RL-0001 与换机新单的两处原始业务记录一致且相互独立
```

### 两笔记录并列可查

`$ python3 -m museum_update --state-dir <state> rental list`

```text
租用台
正式营业模式: sealed（product，班0）
已认列收入: 0.00  在库定金负债: 100.00

封签  机器  安装  状态    绑定本套摘要
----  ----  ----  ------  ------------
SEAL-M2-0001  M2  INST-M2-0001  sealed  sha256:c168f6d09fc1b…
SEAL-M3-0002  M3  INST-M3-0002  sealed  sha256:c168f6d09fc1b…

租用单  模式       状态       客户        定金/租金        首启  签收  收款
------  ---------  ---------  ----------  --------------  ----  ----  ----
RL-0001  sealed     swapped_out  tenant-s    100.00/300.00  -     -     -
RL-0002  sealed     open       tenant-s    100.00/300.00  -     -     -
```
