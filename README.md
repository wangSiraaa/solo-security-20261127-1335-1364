# 联合登记处：离线接入身份政策审查与证书续发器

一个**完全离线**的工具：虚构机构向联合登记处提交已由模拟见证者核实的
配置记录，登记处按客户选定的一种政策审查并签发/续发长期接入证；入场端
只凭真实长证向合作方分配时间窗。无网络调用、无真实登录、无漏洞利用、
无外部探测——所有输入是本地 JSON，所有输出是本地 JSON 清单。

## 数据边界（五字段 + 业主目录）

配置记录只有五个字段，定义在 `jointregistry/model.py:Profile`：

| 题面字段 | 模型字段 | 基础数据 |
| --- | --- | --- |
| 本单位编号 | `unit` | `O` / `P` |
| 生效区间 | `validity`（半开整数区间 `[start, end)`） | 随见证回执到达 |
| 责任部门 | `department` | `A` / `B` |
| 允许的认证种类 | `accepted_kinds` | 本地实体凭证 / 电子工作牌 |
| 覆盖的产线 | `lines` | G/H、S/T |

实际产线标识由产线业主**另行提交**（`dispatch/accessible_points.json`
→ `Point`）；未在业主目录登记的点一律不受理（`UNKNOWN_POINT`）。

## 规则到代码的映射

| 题面规则 | 实现位置 | 验证情景 |
| --- | --- | --- |
| 能证明某台已正确启用身份配置的证据才足以为该线签长证 | `policy.py` 两条审查路线只认覆盖该点的回执/台账 | 全部情景 |
| 两个配置的字段不能拼成一份假想证明 | `Registry.prohibit_combined_proof` → `STITCHED`；孤儿回执 `ORPHAN_EVIDENCE` | `stitched_proof` |
| 缺报窗口内同一份证据转送到两处不算独立见证 | 回执按 `original` 归并为同一 `source`，同源即 `SAME_SOURCE` | `missing_window_forwarded`、`g_same_source_dual` |
| 临时证仅用于练习检查点，不给后续长接入 | `TempCert.long_access=False`；`Scheduler` 只查 `LongCert` | `practice_token_never_grants` |
| 双见证：同一时间段两个独立责任部门见到同一配置 | `DualWitnessReviewer` 按槽位求部门∩来源交集 | 基础数据 G/H/S |
| 双见证允许不交完整审查副本，只交回执 | 清单 `disclosure: receipts_only` | `test_dual_manifest_discloses_receipts_not_dossier` |
| 边界模糊的机台不能签长证 | 单部门 → `BOUNDARY_HAZY` 挂起，不猜测 | `midrun_change_hazy` |
| 检查员校对完整有效期日志，按比对换档位置签后半期证 | `InspectorReviewer` 逐换档段裁定，`未启用` 段挂起 | T 线、S 线 |
| 客户必须让检查员看见整段非公开合成台账 | `LogBook.released=False` → `LEDGER_NOT_RELEASED` | 模型守卫 |
| 日后争议只交范围证明及在案审计号 | `RangeProof(scope, audit_id)`，清单 `scope_proof_and_audit_id` | T 线断言 |
| 一笔订单按客户选定的一种政策办完 | `ReviewRequest.route` 二选一，引擎不混合两路 | 全部订单 |
| 不能凭唯一没变过的配置永久续发 | `Registry.renew` 强制新证据批次，否则 `STALE_EVIDENCE` | `no_perpetual_renewal` |
| 试运行中途换设置：长证只涵盖真实生效时段 | 按配置指纹把窗口切段，逐段独立裁定 | `midrun_change` |
| T 线备案全而无成对见证 | 双见证挂起乙方专属单；检查员路线受理后半班 [6,7) | `t_route_distinction` |
| G 一处独立见证为同源回执 → 改发备机 H，原回执保留 | `Registry.reissue_to_backup`，新证 `supersedes` 指向原单 | `g_same_source_dual` |
| 两张互不共享的接入期 | `Scheduler` 构造期断言 R/S 不相交 | `test_periods_must_be_disjoint` |
| 甲方任务 4–5 改 6–7 须改用 S 期并由 S 证覆盖 | `Scheduler.move_task` 校验所属期与覆盖长证 | `period_switch_s` |
| 验收换不同设备、部门及开工时段 | 三重变化全部满足才接受具名递补 | `substitution_guard` |
| 机器可读签发清单交接 | `out/issuance_*.json`、`out/dispatch_*.json` | `manifest` 命令 |

## 目录结构

```
jointregistry/
  intervals.py   半开整数区间、合并与缺口计算
  model.py       五字段配置、回执、台账、长证/临时证、裁定等数据模型
  store.py       五份基础 JSON 的加载器与练习 overlay 叠加
  policy.py      DualWitnessReviewer（双见证）/ InspectorReviewer（台账）
  registry.py    续发批次控制、拼接防护、练习临时证、备机改发、清单导出
  scheduler.py   入场端：R/S 接入期、可挪动时段、具名递补三重验收
  runner.py      情景执行器与端到端基础场景
  cli.py         命令行入口
exercises/       叠加情景（不改动已提交的基础记录）
tests/           21 条 unittest 规则断言
out/             运行后生成的机器可读清单（已 gitignore）
```

## 使用

```bash
# 端到端演示：两路政策分别跑基础数据，打印逐段裁定与入场分配
python3 -m jointregistry.cli demo

# 10 项练习情景（8 项登记处 + 2 项入场端），自动核对预期
python3 -m jointregistry.cli exercises

# 只生成机器可读清单到 out/
python3 -m jointregistry.cli manifest --out out/

# 单元测试
python3 -m unittest discover -s tests -v
```

## 基础数据上的结论（“还该给哪些产线发长期接入证？”）

- **双见证路线**：G、H 各持 R 期 [3,5) 长证；S 持 S 期 [6,7) 长证；
  T 线无成对独立见证，乙方专属单挂起；缺报窗口一律不签。
- **检查员台账路线**：G、H 同段出证；S、T 在 `未启用` 前半班挂起，
  按比对出的换档位置对后半班 [6,7) 签发 P 配置长证，争议时仅交
  范围证明与审计号（如 `登记T`）。
- **入场端**：甲方 calibration 在 R 期落 G；任务改到 6–7 时必须走
  S 期并由 S 点长证覆盖；乙方 T 线专属单仅在检查员路线下可分配。
