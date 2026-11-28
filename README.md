# 本地账户认证异常接管与人工协助排班

人脸复查等动作只是虚构认证器已经拍板的**终态标签**：本系统只接收设备
核好的事件并登记，不包含任何识别算法。系统分三层，回答同一个问题——
同一活动两处签到台都报了人脸复查待办时，客服怎样**只派一趟**能帮助
本人的支持。

## 目录结构

```
assist/
  identity.py     账户身份：账号号只在本发行域有效（发行域 + 账号）
  events.py       设备终态事件、来源回执、协助工单模型
  intake.py       接入层：回执对齐、去重、跨域拒绝、已办协助防重排
  scheduling.py   排班层：凭单模式 / 实时模式、名额台账、材料清单
  routing.py      路由层：距离、每班容量、语种、公示顺序、改派、改约
  pipeline.py     三层串联 + auth/、support/ 样本 JSON 加载
run_demo.py       样本端到端演示（两种排班路线各跑一遍）
tests/            40 个 unittest 用例
```

## 运行

```bash
python3 run_demo.py                       # 样本演示
python3 -m unittest discover -s tests     # 全部测试
```

## 规则到实现的映射

| 题目规则 | 实现位置 | 覆盖测试 |
| --- | --- | --- |
| 只接收设备核好的终态事件，不做识别 | `events.DeviceOutcome`、`intake.register_outcome` | `test_unknown_device_task_rejected` |
| 按各来源回执对齐设备任务号及本人协助意愿 | `IntakeService.ingest` | `test_no_willingness_record_only` |
| 两处设备迟到上传同一尝试/同一请求只处理一次 | 来源幂等键 `(origin, request_id)` + 同请求号并单 | `test_two_desks_same_request_merged_into_one_case`、`test_late_duplicate_receipt_from_same_origin_ignored`、样本 `J2` 并入 `M1` |
| 两个登录渠道同日共用一次主动申请的协助 | 每账户每日单个 OPEN 工单，后续请求号并入 | `test_two_login_channels_share_one_help_same_day` |
| 账号只在本发行域有效；换另域发行事件不派单 | `AccountId` 含发行域；`ingest` 比对事件归属 | `test_foreign_domain_event_rejects_order`、场景 B `test_foreign_domain_m2_not_dispatched`、`test_same_account_number_different_issuer_is_different_identity` |
| 已办协助后原设备的旧失败不得重排第二辆车 | 已办协助覆盖检查 + 旧失败防护（只盖住 `covers_request`） | `test_completed_help_covers_request_never_rerouted`、`test_stale_device_failure_does_not_revive_closed_request`、`test_late_old_failure_after_help_does_not_add_visit`（样本 `M0`/`April-closed`） |
| 凭单：限当天/限窗口/限名额，掉线可用，名额不得跨窗口转借 | `VoucherScheduler` + `QuotaLedger` | `test_offline_still_reserves_with_voucher`、`test_window_seats_cannot_be_lent_elsewhere`、`test_voucher_mode_cannot_borrow_seat_for_reschedule` |
| 实时：吸收当天改窗，仅确切本人申请占名额，离线不承诺 | `LiveScheduler` | `test_live_reserves_only_with_real_application`、`test_offline_cannot_promise_new_visit`、`test_live_absorbs_same_day_window_change` |
| 初始普通请求在两种服务中真实预约并给欠缺材料清单 | `missing_materials` + 两种 `submit` | `test_normal_request_books_and_returns_missing_materials` |
| 已取用名额与仅请求记录分栏 | `QuotaLedger._consumed` 与 `request_log` 分离 | `test_consumed_seats_distinct_from_request_log`、`test_delivered_seats_distinct_from_request_records` |
| 按距离、每班容量、翻译语种派已核实工单 | `Router._assign_one`、`SupportTeam` | `test_nearest_qualified_team_wins`、`test_visit_limit_enforced_per_shift` |
| 每站按公示顺序接件 | 按 `sequence` 排序建单与派单 | `test_station_published_order_is_fifo` |
| 换语种必须可实际改派 | `Router.reassign_language`（无合格余量则恢复原班次） | `test_language_reassign_must_be_actually_feasible` |
| 法语支援留给有真实申请的人 | 普通单仅 `zh` 队承接；语种单只在真实提交后建单 | `test_french_team_capacity_not_taken_by_normal_order`、`test_french_shift_goes_to_real_french_application` |
| 窗口外：只签普通单，法语单保留未协助 | 语种班次必须落在承诺窗口内 | `test_language_order_outside_window_stays_unassisted`、场景 C |
| 客户凭未派回单改约新合规时间 | `Router.reschedule`（换发新回单并重新派班） | `test_reschedule_unassigned_receipt_to_compliant_time`、`test_reschedule_with_unassigned_receipt` |

## 样本基线（与 `auth/`、`support/` 数据一致）

- `J` 立 `M1`，`J2`（17 分迟到副本）并入，**只占普通组 18 分一个班次**；
- `J3` 的 `M0` 已被 `April-closed` 覆盖，接入即关单，**绝不重排**；
- `W` 的 `M2` 立普通单 + 法语单；普通单签单待班（普通组唯一班次已给
  `M1`），法语单派法语组 20 分；
- 全样本恰好 **2 趟上门**，班次占用 `{普通组@18: 1, 法语组@20: 1}`。

三个题点变体均有端到端测试：跨域替换不派单（场景 B）、法语窗口后移
后保留未协助并可凭回单改约（场景 C）、迟到旧失败不增加第二辆车。
