# 租用台正常订单：写入 → 交机 → 客户可用 → 实收租金

产品选定「完整首启交机」为正式营业。安装席先签发可移交封签，租用单带走尚完整的一次首启机会，租客在自己接收端开封取得首启回执后，定金才转为租金。第二笔演示见证交机：出租方事前用掉首启、交出已验好机器。

## 自动核对点

- ✅ 交机回单写的是首次试启权
- ✅ 首启回执经历者锁定为租客
- ✅ 正常订单已实收租金
- ✅ 定金已由 held 转为 converted
- ✅ 认列收入为 400（定金100+租金300）
- ✅ 在库负债清零
- ✅ 见证交机回单写明已验好的机器
- ✅ 见证方首启经历者不是客户
- ✅ 两笔合计认列收入 650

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

持久状态: /workspace/state/rental-happy/controller-state.json
```

### 产品宣布正式营业模式

`$ python3 -m museum_update --state-dir <state> rental mode sealed --by product --reason 产品正式选定完整首启交机`

```text
🏷️ 正式营业模式: sealed（由 product 宣布）
产品正式选定完整首启交机
```

### 第一笔：第六代写入 b 槽并切为一次性试启，停在首次启动之前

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

### 安装席签发可移交试启封签（绑定本机本次安装本套字节）

`$ python3 -m museum_update --state-dir <state> rental seal M2 --by install-desk`

```text
🔖 M2 已签发可移交试启封签 SEAL-M2-0001
   本机本次安装=INST-M2-0001 代次=6 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb
   设备签名=8d9f26d36b017a44…（可移交，绑定本机本安装本套内容）
```

### 建立完整首启租用单，定金先作在库负债

`$ python3 -m museum_update --state-dir <state> rental order M2 --mode sealed --customer tenant-001 --deposit 100 --rent 300`

```text
🧾 租用单 RL-0001（sealed）建立，封签 SEAL-M2-0001
   客户=tenant-001 定金=100.00（held）
```

### 交机前：定金为在库负债，未认列为收入

`$ python3 -m museum_update --state-dir <state> rental revenue`

```text
{
  "held_deposits": [
    {
      "amount": 100.0,
      "mode": "sealed",
      "rental_order_id": "RL-0001",
      "revenue": false,
      "status": "open"
    }
  ],
  "held_total": 100.0,
  "recognized_by_lot": {},
  "recognized_total": 0.0
}
```

### 交机：回单写明交付的是「首次试启权」，不是已验好的机器

`$ python3 -m museum_update --state-dir <state> rental handover RL-0001`

```text
📤 RL-0001 交机给 tenant-001；回单写明「first_trial_boot_right」
```

### 租客端首次真实开机通过，回执锁定经历者

`$ python3 -m museum_update --state-dir <state> rental boot RL-0001 --result pass --experiencer tenant-001 --note 租客在自己接收端执行首次真实开机`

```text
⏻ RL-0001 首次试启=pass 经历者=tenant-001 回执=R-M2-0002
   订单状态=delivered 租金=uncollected
```

### 接收人独立签收

`$ python3 -m museum_update --state-dir <state> rental signoff RL-0001 --signed-by tenant-001`

```text
✍️ 独立签收 SO-0001：tenant-001 对 R-M2-0002 签收
```

### 取得本端首启回执与独立签收后，定金转租金并实收

`$ python3 -m museum_update --state-dir <state> rental settle RL-0001`

```text
💰 RL-0001 实收 400.00 CNY （sealed_first_boot_rent，收款单 COL-0001）
```

### 全链路：安装 → 首启 → 签收 → 收款

`$ python3 -m museum_update --state-dir <state> rental audit RL-0001`

```text
# 租用单 RL-0001 全链路

- 营业模式: sealed（创建时正式模式=sealed）
- 状态: settled / settled
- 客户: tenant-001；定金 100.00（converted）；租金 300.00（collected）

## 1. 安装（写入）
- 安装 INST-M2-0001：M2 第6代 phase=awaiting_boot 安装序号=1
- 本套摘要: sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb

## 2. 试启封签（可移交）
- SEAL-M2-0001 state=consumed 本机=M2 序列号=YI-0002
- 绑定安装=INST-M2-0001 本套摘要=sha256:c168f6d09fc1ba24326da1b000bb264f02204193d784e0d68d77e3b29436e0eb 代次=6
- 签发班=0 由 install-desk；设备签名=8d9f26d36b017a44…

## 3. 第一次真实开机
- 回执 R-M2-0002：boot_self_check pass 班0 槽b 代次6
- 经历者(签名锁定)= tenant-001；本安装首启=INST-M2-0001

## 4. 接手者签收
- 签收 SO-0001：tenant-001 针对回执 R-M2-0002（独立=True）

## 5. 实际收款
- 收款 COL-0001：400.00 CNY（sealed_first_boot_rent）
```

### 实收后：定金已转租金，计入已认列收入

`$ python3 -m museum_update --state-dir <state> rental revenue`

```text
{
  "held_deposits": [],
  "held_total": 0,
  "recognized_by_lot": {
    "sealed_first_boot_rent": 400.0
  },
  "recognized_total": 400.0
}
```

### 第二笔：丙机停在首启前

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
   设备签名=8dd42aa5557ff775…（可移交，绑定本机本安装本套内容）
```

### 见证交机租用单：出租方在客户到场前用掉首次试启

`$ python3 -m museum_update --state-dir <state> rental order M3 --mode witnessed --customer guest-002 --deposit 50 --rent 200`

```text
🧾 租用单 RL-0002（witnessed）建立，封签 SEAL-M3-0002
   客户=guest-002 定金=50.00（held）
```

### 见证方实际用掉一次性首启，取得可信实测

`$ python3 -m museum_update --state-dir <state> rental boot RL-0002 --result pass --experiencer lessor-op --note 出租方在客户到场前实际试启`

```text
⏻ RL-0002 首次试启=pass 经历者=lessor-op 回执=R-M3-0003
   订单状态=open 租金=uncollected
```

### 回单写明交付的是「已验好的机器」

`$ python3 -m museum_update --state-dir <state> rental handover RL-0002`

```text
📤 RL-0002 交机给 guest-002；回单写明「verified_machine」
```

### 客户签收（首启由出租方经历）

`$ python3 -m museum_update --state-dir <state> rental signoff RL-0002 --signed-by guest-002`

```text
✍️ 独立签收 SO-0002：guest-002 对 R-M3-0003 签收
```

`$ python3 -m museum_update --state-dir <state> rental settle RL-0002`

```text
💰 RL-0002 实收 250.00 CNY （verified_machine_rent，收款单 COL-0002）
```

`$ python3 -m museum_update --state-dir <state> rental revenue`

```text
{
  "held_deposits": [],
  "held_total": 0,
  "recognized_by_lot": {
    "sealed_first_boot_rent": 400.0,
    "verified_machine_rent": 250.0
  },
  "recognized_total": 650.0
}
```
