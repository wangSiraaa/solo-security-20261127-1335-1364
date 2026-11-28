# 夜班授权到班核验与校准件签收程序

一套完全离线运行的程序：从命令行导入机构人员材料与工位回报，按工单购买的路别
核验每条读数能否按持证人员具名交件，再依据校准室独立参考带组合真正可归档的
双人校准报告，并输出待补读数。仅依赖 Python 3.11 标准库。

## 1. 领域规则与实现位置

| 题面规则 | 实现 |
| --- | --- |
| 工位时钟是含两端的整数分钟区间 | `calib/intervals.py`：`Interval.minutes()` 含 `lo..hi`，`contains` 判整段覆盖 |
| 区间内**每分钟**都有资格才可具名 | `attestation._full_coverage` 返回任一缺失分钟即拒签（`NOT_QUALIFIED`） |
| 机构号码只在本册有效，禁止跨机构复用 | 名册与托管条目一律以 `(机构, 号码)` 索引；回执验封强制 `iss` 一致（`receipts.open_receipt`） |
| 资格可在夜班中途生效/结束 | 许可证 `[from, until_inclusive]` 即逐分钟资格；托管只收录原证实际覆盖的分钟 |
| 机构与适用仪器类必须一致 | 核验中分别比对回执 `iss` 与 `class`，不符给出 `ORG_MISMATCH` / `CLASS_MISMATCH` |
| 合成可信机构回执替身（成熟库可替换） | `calib/receipts.py`：HS256 密封信封，接口与 JWT 相似，替换为 JWS/X.509 不影响上层 |
| 持证核验结果绑定读数编号、人员、可覆盖分钟 | `models.Attestation`，逐单回执还把 `reading_id` 写进密封载荷并在验封后复核 |
| 双人报告：两人不同、两工位齐、误差各自不超阈 | `calib/reports.py` `build_reports` |
| 校准室另持独立参考带 | `lab/reference.json` → `ReferenceTape`，只在报告环节使用，与机构凭据完全隔离 |
| 工单可更换读数号、机构、参考带 | `ServiceOrder.reading_ids / issuer_override / reference_tape`（见 `tests` 中用例） |

## 2. 两条服务路别

夜班只购买一种服务，工单 `service` 二选一：

### 路别一 `shift_offline` —— 班前完整凭据（托管）

- 工单声明收件窗口（本题为 `[20, 32]` 含两端）与所购两位值班员；
- 班前由机构把两人在窗口内的**真实逐分钟资格**密封托管（`issue-escrow`）。
  原证不覆盖的分钟不进入托管表，因此托管期限既不能延后也**不能提前**；
- 机房断线不影响办理：校准室只信任班前信封，后续新读数照常核验；
- 班中到达的提前离岗消息对本路别**不生效**（`early_departure_binding=false`）。

### 路别二 `checked_each_reading` —— 逐单回查

- 不保留人员长期名册（`keep_roster=false`，置真会直接报错）；
- 每条读数由机构临时签发只绑定该读数编号的短期回执；
- 绑定提前离岗消息：第 24 分钟到达的消息把樊（东册/07）的资格末端截到 23，
  读数在其区间末端交件，此时已到达的消息一律采纳，故 K2 的 `[25,26]` 被拒；
- 机构失联（`issuer_online=false`）时新读数不拒签也不具名，状态为 `SUSPENDED` 挂起；
- 机构在线且未改班时，两条路别都能交正常件（测试
  `test_without_departure_message_normal_pair_is_archived` 佐证）。

## 3. 命令行用法

```bash
# 班前：密封托管所购值班员的逐分钟资格
python3 -m calib issue-escrow \
  --licences issuer/licences.json --keyring issuer/keyring.json \
  --orders lab/service_orders.json --measurements plant/measurements.json \
  --reference lab/reference.json --departures issuer/early_departure.json \
  --out issuer/escrow.json

# 班后：按全部工单核验，JSON 结果到 stdout，中文摘要到 stderr
python3 -m calib run \
  --licences issuer/licences.json --keyring issuer/keyring.json \
  --departures issuer/early_departure.json \
  --measurements plant/measurements.json --reference lab/reference.json \
  --orders lab/service_orders.json --escrow issuer/escrow.json
```

输出含三段：`attestations`（具名核验结果）、`reports`（可归档双人报告）、
`pending`（待补读数及原因码）。原因码包括 `NOT_QUALIFIED / OUTSIDE_WINDOW /
CLASS_MISMATCH / ORG_MISMATCH / SUSPENDED / THRESHOLD_EXCEEDED / UNPAIRED /
BAD_RECEIPT / NO_READING`。

## 4. 基线与两个改动（失效原因不同）

基线下 K1（柳，西册/07，A 点，观测 100）与 K2（樊，东册/07，B 点，观测 104）
各自区间每分钟都有资格，参考带 A=100±1、B=104±1，误差均为 0，组成报告
`R-K1-K2`。

1. **K2 区间上端 26→27（参考带不动）**：樊的资格止于 26（含），第 27 分钟无
   资格 → K2 为 `NOT_QUALIFIED`，K1 因失去搭档为 `UNPAIRED`，报告消失。
2. **恢复 K2 后把参考带 B 期望改为 108**：两人资格仍完整，但 K2 误差
   `|104-108|=4 > 1` → K2 为 `THRESHOLD_EXCEEDED`，报告同样消失，原因不同。

两个改动都在测试与演示中作用于**临时副本**，仓库内 `plant/`、`lab/`、
`issuer/` 的原始材料保持不动。复现：

```bash
python3 -m unittest -v          # 25 个用例，含两个改动的自动化断言
```

## 5. 目录结构

```
calib/
  intervals.py    含两端整数分钟区间
  models.py       许可证/离岗/读数/参考带/工单/核验结果 数据模型与 JSON 装载
  receipts.py     合成可信机构回执替身（HS256，可整体换成成熟凭据库）
  authority.py    机构侧：班前托管信封、逐单短期回执、离岗截断
  attestation.py  校准室侧两路核验
  reports.py      参考带阈值判定与双人双工位报告配对
  pipeline.py     编排：工单 → 核验 → 报告/待补
  cli.py          命令行（run / issue-escrow / make-keyring）
tests/test_calib.py  25 个 unittest 用例
issuer/keyring.json  两册各自的合成密钥（生产应替换为真实凭据基础设施）
```
