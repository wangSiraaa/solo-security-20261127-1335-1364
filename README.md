# 探头认证站 与 独立采样台（本地演练模拟）

六支采样探头被检修员插回任意槽位后，校准室如何在 **没有身份↔槽号总表**、
**拍数少于探头数**、且允许出现 **缺读格** 的条件下，认清每支实际在哪个槽，
并出具一份可以复核归属的读数单。

全部是虚构设备与消息校验（标准库 HMAC-SHA256），不接触真实硬件。
无第三方依赖，仅需 Python 3。

## 快速开始

```bash
python3 demo.py          # 逐条演示下面每个场景
python3 -m tests.run_tests   # 68 项自检（无 pytest 也可运行）
```

## 总体结构

```
probestation/
  crypto.py     HMAC-SHA256、规范化编码、新鲜随机数
  entities.py   探头出厂身份材料 + 每场次的签验回单（不含槽名）
  rig.py        物理插槽、内部接线、独立采样台与签名记录、交接日志校验
  reconstruct.py 由“已校验拍”做约束重建（含可复核证据、歧义保留）
  plan.py       两路询问：预编并行计划 preplan / 在场点名器 rollcall
  calibrate.py  每支自己的分段标定曲线 + 读数单 + 既往确认件三态
  issuance.py   单卡受理（实读/明确缺读）、覆盖凭证、订单策略与发卡
  ledger.py     纪律一：可恢复的顺序受理账 + 逐拍回单 + 收班对账
  segments.py   纪律二：局部原件分段 + 闭合程序拼接 + 冲突/迟到处理
  scenarios.py  各演练场景的装配与“答案单”
tests/          自检
demo.py         端到端演示
```

## 安全/物理模型（要点）

- **每拍**点名一组具名探头同时点亮各自触点。采样台另一侧 **只按物理槽记录
  响应位**，因而只知道 `落在此槽的探头 ∈ 本拍点名组`，不知道是谁。
- **缺读格**是显式的 `None`，由采样台连同本拍其它位一起签名。
- 内部接线 `ContactBus` **只** 供 `Rig.stimulate` 让触点真正响应；认证/重建
  程序只拿到 **已校验的签名记录**，从不读取接线。测试在记录完成后故意破坏
  接线，结果不变（`test_certify_never_touches_wiring`）。
- 采样记录带 **会话随机数** 签名；上一班的记录/回单因 nonce 不符被拒收
  （`test_stale_record_rejected`）。
- 每支探头的 **回单** 用其出厂密钥对 `(probe_id, 本次nonce, 挑战号)` 签名，
  只证明“该身份本场回答过”，**不带槽名**。

## 两层推理（关键设计）

1. **物理归属（响应位）**：针对 **实际点名组**（本场签名，绝不会错）：
   - 位=1 → 该槽的探头在点名组内；
   - 位=0 → 该槽的探头不在点名组内；
   - 缺读 → 跳过。
   因此 **缺读只会减少信息，永远不会制造矛盾**（`test_empty_domain_never_from_missing`）。

2. **定名（回单认证）**：要把某槽 **写出名字**，还要求该候选探头的身份在本场
   有至少一份 **有效回单**。旧回单只证明别场回答过，于是该槽保留物理归属却
   **失去定名依据**——读数单保持原始读数、不硬写名字
   （`test_stale_receipt_removes_naming_grounds`）。

身份从不依据槽序、床号或读数相像来推断，只依据“响应位 + 单槽单支 + 回单认证”。

## 并行 5 拍码（预算内全认回）

```
P-A1 00001   P-B2 00010   P-C3 01100
P-D4 10101   P-E5 11010   P-F6 11111
```

每列表示该探头在第 b 拍是否被点名。每列权重 3、两两码距 ≥ 2、5 拍 **少于**
6 支探头（逐个叫号必超预算）。第 b 拍点名组：

```
0:{D4,E5,F6}  1:{C3,E5,F6}  2:{C3,D4,F6}  3:{B2,E5,F6}  4:{A1,D4,F6}
```

**保证**：任一物理槽整轮 **至多缺读 1 格** 时，所有插入方式仍被唯一确定。
`verify_injectivity` 对 720 种插入 × 46656 种“每槽缺 0/1 格”模式做了穷举证明
（结果 `True`；该穷举约 90 秒，故默认测试不跑它，用较短证明+抽样覆盖）。

**超出承诺范围**（例如同一对槽连续丢两拍共同格）时不硬猜，保留 **可查歧义**：
相关槽不命名、在读数单中保留原始读数，并给出“可对调”的见证
（`sheet_with_checkable_ambiguity` 与 `swap_witnesses`）。

## 两路询问（任选其一）

- **预编并行计划 `PreplanStrategy`**：进场前把整套拍固定好（`preset_beats()`），
  现场只从带会话凭据的记录重建。封闭工位内不能临时追加。
- **在场点名器 `RollcallStrategy`**：每完成一拍（真实响应位 + 可信回单）后，
  只对 **仍分不清的槽** 追加一问，把余下次数用在发生缺读处；需点名器在线并
  保管前后问答关系。首拍全暗仍能在 5 拍内补问认回；全部 720 种插入均在 5 拍
  内完成（`test_rollcall_survives_full_dark_beat`、`test_rollcall_all_insertions_within_budget`）。

## 两个指定场景

- **场景A**（`scenario_a_unique_from_bijection`）：槽甲单独看仍符合 `P-B2` 与
  `P-E5` 两支；结合其它槽的可靠应答与“一支只能插一槽”，甲被唯一确定为
  `P-B2`。证据类型记为 `bijection`，并列出被排除候选及原因。
- **场景B**（`scenario_b_genuine_swap`）：`P-A1`（码 00001）与 `P-B2`（码 00010）
  仅靠第 3、4 拍区分；当甲、乙两槽恰好同时丢了这两拍，A1/B2 可在甲乙间
  真实对调——这是不可再分的真歧义。其余四槽仍能定名且与真实一致；读数单
  对甲、乙 **不写名字、不换算**，只留原始读数，并附“可对调”的两种完成见证。

## 退化与恢复检查

- 移去一格本次响应：保留该槽 **依据**（`drop_one_cell` → `grounds()`）。
- 改成上一班的旧回单：该探头失去定名依据，但物理归属仍在
  （`stale_receipt_run`；旧记录整体则整拍拒收）。
- 恢复认证材料，**仅替换校准室自己的分段曲线**：已认清的归属不变，实际签出的
  换算值改变（`curve_only_change`，`test_curve_change_keeps_attribution_changes_values`）。

## 读数单规则

`calibrate.issue_report`：仅对 **已定名** 的槽，用该身份自己的分段曲线换算
当天的小整数；**未定名的槽只保留原始读数、绝不挑一个名字**。
每行附证据（支撑拍与排除理由）以便复核归属。

## 已知边界

- 承诺仅在“每槽整轮至多缺 1 格”内成立；越界时输出可查歧义而非猜测，且
  **任何已写出的名字在穷举 720 种插入下都正确**（`test_beyond_guarantee_never_wrong_on_exhaustive_scan`）。
- 这是演练模拟：密钥、随机数与设备均为虚构，不作真实安全用途。

---

# 卡材质校验：覆盖受理与发卡

在已认证会话、探头归属成立之后，采样台为 **每张卡** 建立受理记录并交出
可验证的覆盖范围，发卡处再单独依订单策略决定是否交出牌卡。核心区分是
**“读到零” 与 “没读到”**：

| 情况 | 受理记录 | 是值吗 | 计入覆盖 | 受缺读配额约束 |
|------|----------|--------|----------|----------------|
| 真零 | `real(value=0)`（签名） | 是（可按上下限校验） | 是 | 否 |
| 明确缺读 | `missing(value=None)`（签名） | 否 | 是（已知空读） | 是 |
| 未证空档 | 无记录 | 否 | 否（**停发**） | — |

“第 3 次撤掉本轮声明、其余三条不变”得到的正是 **第 3 格未知空档**——它既不是
零，也不是明确缺读，卡不能发（`test_retracted_missing_declaration_leaves_unknown_gap`）。
材料完整但订单要求零缺读，则因 **缺读超配额** 停发（`test_full_material_but_zero_missing_order_withholds`）。
四次都有数（含真零）照常实发一张新单。

## 三个模块

- `issuance.CardAcceptance`：单卡受理。采样台 **复制并自签** 每次提交，
  受理后不可覆盖（`test_overwrite_of_accepted_observation_rejected`）；因此
  事后删掉采样台自己的列表也不改变证据（`test_deleting_bench_evidence_after_intake_does_not_retract`）。
  `coverage()` 交出 `covered_slots` 与 **分开列出的** `gaps`（未证空档），
  `real_zero_slots` 与 `missing_slots` 互不混淆。
- `issuance.CardIssuer`：**另一处** 持有订单缺读份数、阈值、实体卡库存。
  它只拿到一张 `CoverageReceipt`，先按 **预期的受理方密钥/名称** 验签，再依次
  过三道闸：**覆盖完整** → **实读全在限内（零也照验）** → **授权**（缺读不超配额、
  该单未发过、库存未空）。任一不过即止付（`incomplete-coverage` /
  `unsafe-value` / `over-allowance` / `already-discharged` / `no-stock` /
  `unauthenticated-receipt`）。受理侧无发卡权，发卡处无采样证据。

## 两条收班纪律（都必须交付“已明确缺读”的单、拒绝未知空档）

- **顺序受理账**（`ledger.IntakeLedger`）：逐拍把“实读或漏读”送入可恢复的
  顺序账，**拿到该拍回单才继续**；受理可达性由耐久预约快照保证，丢失的实时
  预约视图可 `resync_reservation()` 从快照重建；收班 `reconcile()` 核对预约
  与连续回单（缺回单、重复、越权、未复制证据均判断）。回单缺失的槽 → 未证空档
  （`test_intake_missing_receipt_yields_gap`）。
- **分段闭合**（`segments.SegmentClosure`）：采样 **不中断**，各台各留原件段与
  局部终止边界，收班由闭合程序拼接。只信任 **已终止且验签** 的整段；同一格
  两段相冲 → 不选赢家、记为未证；相同证据重叠 → 去重；封存后迟到重交一律拒绝、
  相同段幂等。整段物理证据齐备（拼接结果与采样台真值一致）才签封；对不上则拒签
  （`test_closure_lying_segment_refused`）。丢失/未终止段、迟到重交、同拍重叠均
  有专门测试。

两路都走同一发卡闸门：`issue_via_intake` / `issue_via_closure` 共用
`CardOrder`、`CardStock`、`CardIssuer`，因此同样的“已明确缺读”单能交付、
同样的“未知空档”被拒绝。

## 既往确认件三态

`calibrate.classify_confirmation` / `prior_statuses` 把既往确认件分成
**真零（`true_zero`）**、**缺读（`missing_read`）**、**未能确认
（`unconfirmed`）** 三种，绝不把真零当成空、也不把空当成零
（`test_prior_confirmations_distinguish_zero_missing_unconfirmed`）。
