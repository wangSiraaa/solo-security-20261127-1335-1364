# 探头认证站 与 独立采样台（本地演练模拟）

六支采样探头被检修员插回任意槽位后，校准室如何在 **没有身份↔槽号总表**、
**拍数少于探头数**、且允许出现 **缺读格** 的条件下，认清每支实际在哪个槽，
并出具一份可以复核归属的读数单。

全部是虚构设备与消息校验（标准库 HMAC-SHA256），不接触真实硬件。
无第三方依赖，仅需 Python 3。

## 快速开始

```bash
python3 demo.py            # 逐条演示下面每个场景（计量认证侧）
python3 demo_handover.py   # 逐条演示仓库交割 / 更正侧
python3 -m tests.run_tests # 69 项自检（无 pytest 也可运行）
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
  station.py    按“轮次”跑计量的门面：每轮新会话 nonce、读值、归属、生效留验
  handover.py   仓库交割台：受控序列、更正、可撤准备签、回执/库存/审计
  scenarios.py  各演练场景的装配与“答案单”
  workshops.py  仓库侧的分步演练剧本（三步操作、换轮、撤许可、双路线）
tests/          自检
demo.py         端到端演示（计量侧）
demo_handover.py 端到端演示（仓库侧）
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

# 仓库交割台与计量更正（`handover.py` / `station.py`）

上半部分是“认证出读数单”，下半部分是“托盘能不能真的出库、出库后计量所又
更正了怎么办”。两者共用同一套 HMAC 校验与“只认签名记录”的原则。

## 关键对象

- **轮次 round**：每轮一个全新会话 nonce、一组读值、一次重建归属。同一支探头
  **上午、下午都读到相同数字**也各自成票；工票和留验都以 `(round, probe)` 为键，
  **绝不因显示读数相同而串批覆盖**（`test_same_reading_two_rounds_not_merged`）。
- **工票 ticket**：`legacy-pass`（旧曲线读为合格）/ `hold`（应留验）/ `pass`。
- **生效簿 effective book**：只追加的生效行。更正生效时追加新行，旧行原样保留
  （`test_effective_book_is_append_only`）。
- **交割号 delivery number**：实际交接发生的时点；买家签收本身就是“交接发生”，
  交割号是这个时点的承诺凭据。
- **装卸许可 permit**：更正一生效就**收回仍在等待的许可**，即便托盘尚未被叫号。

## 三步操作（`workshops.three_operation_workshop`）

1. **出库人员扫码**（`scan_by_receiver`，按角色独立登记；原始扫码永不因更正擦除）。
2. **计量所更正生效**（`compose_correction` 只是可发行更正件，`apply_correction`
   才使其“生效”——二者是两次独立操作，不自动合并）。
3. **客户最终确认**（`settle_handover`，必须买家本人签名，柜员不能单独闭环）。

对应结果：

- **首件**在更正前已实交：回执原样保留，只挂 `pending-notification`，
  **不重新扣库存**（`deductions` 只有两次实交记录）。
- **第二件**只被扫码、更正已生效：客户确认**够不到旧合格件**（许可已被收回）。
- **下一轮**碰巧也读同一个数：其合格仍有效，照常装车。

## 可发行更正件（`reissue_correction_report`）

沿用原会话的签验回单与真实槽归属，把 **独立标定修订**、**影响的轮次**、
**旧评价记录**编成一份带签名的更正件；未定名槽仍只留原始读数。更正不重跑归属，
只重评价值。

## 修订范围移动与恢复

- `move_correction_scope` 把修订范围移到另一轮：老轮次追加 `restore` 行使
  **第二件由停验变可交**，新轮次受影响托盘被收回许可。
- `restore_correction` 把更正工票**恢复原样**（追加 `restore` 行，历史不删）。

## 收回许可 / 托盘留仓

`withdraw_permit` 在**下一轮正单买家名下**收回装卸许可；托盘位置 `dock -> yard`，
仍留在仓内（`test_withdraw_permit_keeps_tray_in_warehouse`）。

## 凭托盘收条定位旧交割态

即便**原签收页在交割确认后遗失**，`locate_tray(tray_id)` 仍能由托盘收条反查
交割号与当前状态；`delivery_status(no)` 用老交割号也仍查得到（回执主体保留，
更正只加通知字段，不篡改回执）。

## 两种合法工作法，承接同一承诺

- **受控交割顺序 `controlled_delivery`**（不可撤）：窗口先叫号（`call_to_window`），
  贴标与实交在同一临界区完成，并在交接瞬间**再核对生效簿**；若更正已在叫号后
  生效，窗口即关闭。并发下要么完整实交、要么拒绝，无半态
  （`test_controlled_delivery_is_atomic_against_correction`）。
- **可撤准备签 `make_prep_label` / `gate_check` / `advisory_delivery`**（可撤）：
  柜面先贴可撤准备签；更正生效即回收场内准备签；车临出门时仓台逐笔验签。
  **撤签回执延误或重到都不会错放**——生效留验测试短路一切检查
  （`test_advisory_delayed_recall_receipt_still_refused_on_hold`）。

两条路线都共享 `settle_handover` 这一唯一交接口径；`贴纸 / 准备签不能当放行章`。

## 计量所改现用曲线 ≠ 仓库纸质草单的自动操作

`Station.override_curve` 只改“现用曲线”（今后的换算），**不会**自行改任何工票
评价，也**不会**收回许可；要让留验生效，必须另经 `compose_correction` +
`apply_correction`（`test_live_curve_change_is_not_an_automatic_handover_operation`）。

