# 练习情景叠加层说明

`exercises.json` 不修改 `registry/`、`audit/`、`dispatch/` 下已提交的五份
基础记录，而是以 **overlay（叠加层）** 方式向内存记录库追加虚构机构的配置、
回执、台账和产线目录。每条叠加回执都带 `batch`（证据批次），续发时新批次
是强制要求。

## registry_exercises 字段

| 字段 | 含义 |
| --- | --- |
| `overlay.points` | 产线业主另行提交的真实产线标识（未登记的点不受理） |
| `overlay.profiles` | 五字段配置：单位、生效区间、责任部门、认证种类、覆盖产线 |
| `overlay.receipts` | 模拟见证回执；`original` 为源回执号，同源转送的副本共用它 |
| `overlay.logs` | 保密检查员可见的整段非公开合成台账与在案审计号 |
| `orders[].route` | `dual_witness`（双见证取交集）或 `inspector_log`（完整台账） |
| `orders[].batch` | 证据批次；续发沿用旧批次将被 `STALE_EVIDENCE` 拒绝 |
| `orders[].stitch_profiles` | 显式拼接两个配置字段的假想证明，直接 `STITCHED` 拒绝 |
| `orders[].reissue_from` / `supersedes_order` | 同源失败后改发备机，原回执保留 |
| `orders[].renew_order` | 对既有长证发起续发 |
| `expect_segments` | 逐段预期（中途换设置时各段独立裁定） |
| `practice_tokens` | 练习检查点临时证，入场端永远不可用 |

## dispatch_exercises 字段

入场端具名递补：`from_point → to_point`、新旧窗口。验收要求设备、责任部门
（业主）、开工时段三项全部变化，且目标点在新窗口所属接入期（R/S）持有覆盖
该窗口的真实长证；任一条件不满足即拒绝并列出未通过项。
