# 需求逐条对照：题面陈述 → 实现机制 → 验证位置

| 题面要求 | 实现机制 | 验证位置 |
| --- | --- | --- |
| 历史存在证据与今天的发布事实是两套条件 | `manuscript-sealed`/`order-prepared` 与 `item-delivered`/`group-switched` 是不同事件类型；可读性只由后两者建立 | `test_sealed_and_preview_never_become_shelf_records` |
| 原稿可早已封存、可做两种合法发行准备 | `seal_manuscript` + 多个 `prepare_order(mode=hold/ready)`，均不产生在架记录 | `tests/test_office_scenarios.py` |
| 后台进入预览不能生成正式在架记录 | 预览写独立 `events-preview.log`；`enter_preview` 断言正式链尾哈希不变 | `test_sealed_and_preview_never_become_shelf_records`、CLI `preview` 输出 `formal_tail_unchanged` |
| 见证和编辑出单增设本轮投放动作，产出可验凭据 | `deliver`/`switch_group` 签发 `rounddesk-delivery/1` HMAC 信封，内嵌日志 `(seq, entry_hash, tail_hash)` 锚点 | `test_delivery_receipt_anchors_to_formal_log_entry`、验证器 `anchor` 子命令 |
| 哪些稿某轮已真实开放、哪些另一轮才投放 | 凭据含 `round_id` 与 `delivered_ts`；闭轮清单按策略依据重建 | `round_entries`、`close_round`、独立复核的 closure 检查 |
| 公告席有独立地点、接收范围、当天轮次钟、实见材料 | `AnnouncementDesk` 独立配置；`trusted_offices` 白名单；自有 `RoundSchedule`；受理要求实见正文摘要匹配 | `test_untrusted_office_receipt_is_rejected`、`test_body_mismatch_is_rejected_even_with_valid_receipt` |
| 公告标明本属本轮/另属后轮/无从确认 | 受理时按公告席本轮开窗/截止钟三区间分类 | `test_labels_current_later_unknown` |
| 同位置另一篇哪怕标题一样也不得抢位 | `LocationRegistry.reserve` 先占先得，冲突抛 `StoreError` | `test_same_location_squat_is_blocked_even_with_same_title` |
| 用一份已生效新公告验证观察员真打开稿件 | 公告信封 + 地点授权 + `observer-opened` 留痕，查看器 `open` 子命令取回正文 | `test_happy_path_ingest_announce_grant_open`、`handoff_demo.py` |
| 实际出柜移过本轮截点，版号/历史时间相同也降到下一轮 | 截止后 `_reject` 审计；跨轮重投生成新 `round_id`，摘要与版号不变 | `test_same_version_released_after_cutoff_keeps_history_but_new_round` |
| 用原投放单只让公告席失去查该地点的权，申请者取不到正文 | `revoke_location` 改授权状态；`open_for_observer` 拒绝但凭据仍可验真 | `test_revoke_location_keeps_receipt_valid_but_blocks_open` |
| 时点前后两次停机再起，前一轮开放不可重写 | 状态只由哈希链重放；无第二份权威状态；闭轮后写入被拒 | `test_two_restarts_preserve_opened_and_final_round_list`、`test_closed_round_cannot_be_rewritten_after_restart` |
| 清单可能很长，开放与持久化不一定同时完成 | 每条事件 fsync 后才更新可读状态（durable-before-visible）；组清单先原子 rename 再追加事件 | `AppendLog.append`、`switch_group` |
| 三件分时到稿，早两件可上架，第三件待批预览 | 夹具 `seal_three` 只批准前两件，第三件仅预览 | `tests/helpers.py` |
| 第一次中断在读者打开早两件后，第二次在闭轮公示前 | 演示时间线 9500 第一次重启、闭轮前第二次重启 | `run_demo.py` 时间线注释 |
| 设计 A：逐稿持久化可读状态，凭完整事件拉齐闭轮清单 | `item` 策略，`basis=item-event` | `ItemStrategyTests` |
| 设计 B：先冻结集合，一次切换整组可读，按集合重建轮次 | `group` 策略，`group-frozen` 不可读、`group-switched` 建组边界 | `GroupStrategyTests` |
| 区别：早两件是否必须凑组、清单依据逐稿事实还是组边界 | 两策略同一接口同一输入，`_expected_basis` 与专属用例对照 | 两个策略子类 |
| 轮内允许多批，不接受后台预演当公开 | item 多次 deliver；group 多次 switch；预览从不进正式链 | `test_multiple_batches_within_round_allowed`、`test_second_batch_group_switched_later_joins_same_round` |
| 交接端用临场短稿和独立查看进程展示实际错误不能发生 | 全子进程 `handoff_demo.py`，对 4 类负面用例断言退出码 3 | `scripts/handoff_demo.py`（11 项） |

## 轮次归属判定（公告席视角）

设公告席本轮开窗 `O`、截止 `C`，凭据上的投放时间 `t`：

* `O ≤ t < C` → `本属本轮`
* `t ≥ C` → `另属后轮`
* `t < O`（含更早轮次的旧凭据）→ `无从确认`

发布处自身的投放归属则由发布处钟在 `deliver/switch_group` 当场裁定，
越过截止的动作不会成功，只会留下拒绝审计，因此不存在“倒填轮次”。
