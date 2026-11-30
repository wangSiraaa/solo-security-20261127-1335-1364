# 探头认证站 与 独立采样台（本地演练模拟）

六支采样探头被检修员插回任意槽位后，校准室如何在 **没有身份↔槽号总表**、
**拍数少于探头数**、且允许出现 **缺读格** 的条件下，认清每支实际在哪个槽，
并出具一份可以复核归属的读数单。

全部是虚构设备与消息校验（标准库 HMAC-SHA256），不接触真实硬件。
无第三方依赖，仅需 Python 3。

## 快速开始

```bash
python3 demo.py               # 探头认证站：逐条演示每个场景
python3 demo_hopperline.py    # 污染影响核算：隔离判定、两套架构、工坊与保管交接
python3 -m tests.run_tests    # 全部自检（无 pytest 也可运行）
```

## 总体结构

```
probestation/
  crypto.py     HMAC-SHA256、规范化编码、新鲜随机数
  entities.py   探头出厂身份材料 + 每场次的签验回单（不含槽名）
  rig.py        物理插槽、内部接线、独立采样台与签名记录、交接日志校验
  reconstruct.py 由“已校验拍”做约束重建（含可复核证据、歧义保留）
  plan.py       两路询问：预编并行计划 preplan / 在场点名器 rollcall
  calibrate.py  每支自己的分段标定曲线 + 读数单（未定名槽只留原始读数）
  scenarios.py  各演练场景的装配与“答案单”
hopperline/      污染影响核算（料斗输送网的隔离判定，见下文）
  model.py       角色密钥簿、签名信封、合格校验、不可变事实账本
  derive.py      路由重建、清洁窗、单袋裁决与全量版本化推导（单一事实来源）
  central.py     架构一：集中核算席，内容寻址版本 + 协调签收
  segmented.py   架构二：段拥有者自维边界，可验签停用范围，fail-closed
  workshop.py    独立教育工坊消费、课程委托领用、保管交接与“尚待发回”挂账
  scenarios.py   基线与各变更/退化场景的事实装配
tests/          自检（test_suite 探头站；test_hopperline 污染核算）
demo.py         探头站端到端演示
demo_hopperline.py  污染核算端到端演示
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

# 污染影响核算（`hopperline/`）：告示圈的不是“一条支路”

检测席把完成检测的陶土样分三格运到馆内教育工坊；乙线途中经过 **同一个可拆
料斗**，另两线各有旁道。问题是：一件已认证污染告示到达时，终点 **不能只停
触发袋自己**——凡 **实际进过同一料斗、且落在未被真实清洁回执切断的时间窗
内** 的别袋都要挂起。

```
python3 demo_hopperline.py
```

## 判定只认真实转运事实（不看名义标签）

- 探头编号与名义线路名 **不能** 决定某袋走过哪条支路；路由只由料斗/段拥有者
  各自 HMAC 签名的 `hopper_pass` / `bypass_pass` 事实重建（`derive.route_of`）。
  - 名义挂丙线（有旁道）却实际签名过斗的袋，仍按过斗算
    （`test_nominal_line_label_cannot_overrule_actual_route`）；
  - 两类事实都没有 → `UNKNOWN`，fail-closed，登记 **依据不足·尚待发回**。
- **“待清洁”登记不是清洁**：`clean_pending` 只标注空时间，不切断窗口；只有
  `clean_receipt` 真实回执把前后批隔开（`test_pending_clean_does_not_cut_window`）。
- 告示常事后补登（登记 seq 靠后），其生效清洁窗取 **触发袋实际过斗事件所在
  窗**，与登记时刻无关（`test_notice_window_uses_trigger_bag_not_registration_seq`）。
- 告示位置改到旁路、或来源换成真正另一轮时，隔离范围随实际证明改变
  （`test_notice_moved_to_bypass_clears_hopper_bags`、
  `test_notice_other_round_does_not_spread`）。

## 基线四袋（`scenarios.baseline_world`）

时间线：甲过斗 → 乙过斗 → 待清洁（不切断）→ 丙走物理旁路（凭单 V-丙）→
真实清洁回执 → 丁过斗 → 四袋实到 → 检测席就甲出具告示。

| 袋 | 实际路由 | 裁决 | 原因 |
|----|----------|------|------|
| 甲 | 料斗（窗0） | **挂起** | 触发袋，告示同窗 |
| 乙 | 料斗（窗0） | **挂起** | 同斗同窗的别袋被连带 |
| 丙 | 物理旁路 | 可交 | 旁路凭单，确定没过料斗 |
| 丁 | 料斗（窗1） | 可交 | 真实清洁回执切断，前后批隔开 |

独立去掉丁之前的清洁回执（保留待清洁登记）→ 丁也暂缓
（`clean_receipt_removed`）。

## 两套办理架构，对同一事实集裁决一致

1. **集中污染影响核算席**（`central.ImpactDesk`）：合格事实汇入不可变账本，
   每次变化从头重推全部受影响对象，产出 **内容寻址版本**；协调签收绑定具体
   版本哈希，旧版本签收不被静默改写（`test_versions_are_immutable…`）。
2. **段边界架构**（`segmented.SegmentMesh`）：每段拥有者在进、出、清洁时自维
   边界，向邻段传递可验签停用范围；终止传播只凭 **真实清洁回执** 或 **物理
   旁路凭单**。过站信号验签失败即 fail-closed，旧料不放行
   （`test_segmented_unconfirmed_handoff_blocks_release`）。

`test_architectures_agree_on_randomized_worlds` 对 60 个随机混合世界逐袋核对
两架构一致。

## 工坊与保管（`workshop.py`）

- 工坊按到货顺序消费版本化结论；非 CLEAR 袋即使持有效课程委托也拒领，且
  **不会被记成已领**（`test_affected_bag_claim_refused_and_not_faked_returned`）。
- 至少一笔同轮、材料匹配的委托成功安全领用（丁、丙各一笔）。
- 另一保管员登录后凭原告示查询，按路由证据分成可复核几组：**确定没过料斗**
  （仅物理旁路凭单）、**实际过斗但被清洁隔开**、受影响挂起、**依据不足·尚待
  发回**；后两类并为未回收件，绝不假装实物已收回，只有实物真正发回才能销账
  （`test_custodian_handover_lists_unrecovered`、
  `test_custodian_handover_marks_insufficient_grounds`）。
- 伪造（未登记密钥）与越权（工坊签料斗事实）信封在资格层被账本拒收留痕；
  合法签名但旁路缺凭单则进入账本并在业务层判 UNRESOLVED
  （`test_forged_and_overreaching_envelopes_rejected`、
  `test_missing_bypass_voucher_is_unresolved`）。
