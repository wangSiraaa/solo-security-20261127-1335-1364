# 租用台边界：停在首启前的同一台机器、两种营业互不越界、真实失败、签收改挂、换机

机器停在首次启动之前，租客尚未到场且出租方无第二台可代测。验机营业可取得本机合格回执并提前承诺已验机，却不能再交付原封首启；首启营业可交原封，却不能出具本机成功实测证明。

## 自动核对点

- ✅ 未实测时拒绝按已验机交机
- ✅ 验机营业交机回单是已验机
- ✅ 已实测机器不能再按原封首启出租
- ✅ 首启营业交机回单是首次试启权
- ✅ 首启营业拒绝出具实测证明
- ✅ 无本端首启回执不得收款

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

持久状态: /workspace/state/rental-parked/controller-state.json
```

### 乙机写入并切到一次性试启，停在首次启动之前；只有这一台，无第二台可代测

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

### 安装席签发可移交封签

`$ python3 -m museum_update --state-dir <state> rental seal M2 --by install-desk`

```text
🔖 M2 已签发可移交试启封签 SEAL-M2-0001
   本机本次安装=INST-M2-0001 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=0a4a34d0c0a20c37…（可移交，绑定本机本安装本套内容）
```

### 验机营业先建见证交机单

`$ python3 -m museum_update --state-dir <state> rental order M2 --mode witnessed --customer guest-w --deposit 80 --rent 240`

```text
🧾 租用单 RL-0001（witnessed）建立，封签 SEAL-M2-0001
   客户=guest-w 定金=80.00（held）
```

### 尚未实测：不能按已验机交机，租金扣住

`$ python3 -m museum_update --state-dir <state> rental handover RL-0001`

```text
错误: 见证交机必须先有本机合格实测，才能交出可用机器
```

### 验机营业者取得本机合格回执

`$ python3 -m museum_update --state-dir <state> rental boot RL-0001 --result pass --experiencer lessor-op`

```text
⏻ RL-0001 首次试启=pass 经历者=lessor-op 回执=R-M2-0002
   订单状态=open 租金=uncollected
```

### 验机营业者提前承诺已验机（依据本机合格回执）

`$ python3 -m museum_update --state-dir <state> rental precommit RL-0001 --by lessor-op`

```text
📝 RL-0001 已提前承诺已验机（依据 R-M2-0002）
```

### 验机营业交机：回单是已验好的机器

`$ python3 -m museum_update --state-dir <state> rental handover RL-0001 --to guest-w`

```text
📤 RL-0001 交机给 guest-w；回单写明「verified_machine」
```

### 验机营业者不能再把已花掉的首启当原封首启交付

`$ python3 -m museum_update --state-dir <state> rental order M2 --mode sealed --customer guest-w --deposit 1 --rent 1`

```text
错误: M2 的首次试启机会已 consumed，不能按未开封出租
```

### 丙机写入并停在首启前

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

`$ python3 -m museum_update --state-dir <state> rental seal M3 --by install-desk`

```text
🔖 M3 已签发可移交试启封签 SEAL-M3-0002
   本机本次安装=INST-M3-0002 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=3c568abe9cc20ada…（可移交，绑定本机本安装本套内容）
```

### 首启营业：原封机会交租客

`$ python3 -m museum_update --state-dir <state> rental order M3 --mode sealed --customer tenant-y --deposit 90 --rent 280`

```text
🧾 租用单 RL-0002（sealed）建立，封签 SEAL-M3-0002
   客户=tenant-y 定金=90.00（held）
```

### 首启营业交原封（回单写明首次试启权）

`$ python3 -m museum_update --state-dir <state> rental handover RL-0002`

```text
📤 RL-0002 交机给 tenant-y；回单写明「first_trial_boot_right」
```

### 首启营业者不能出具本机成功实测证明

`$ python3 -m museum_update --state-dir <state> rental precommit RL-0002`

```text
错误: 只有见证交机（验机营业）能提前承诺已验机；完整首启营业不出具实测证明
```

### 未取得本端首启回执前，定金不能转为租金

`$ python3 -m museum_update --state-dir <state> rental settle RL-0002`

```text
错误: 租用单 RL-0002 尚无有效独立签收，不能收款
```
