# 值班磁带发行与恢复终端

## 先回答问题

一卷恢复带尾部读坏时，**可以安全提前启用的是已经完整到达、并通过受托封条器回执核验的联系人缩写表 `contacts`**。

值班表 `duty` 不能单独按新柜号值班：它的发行头精确钉住了对应柜号表 `lockers` 的完整 SHA-256 摘要。若接收端只有旧代柜号表，即使新值班表本身已验签，也只能保存为“已验证但未挂载/被依赖阻塞”，查询端不会把它和旧柜号错误连接。

这里实现的是题目允许的第二种办法：**独立内容尽早挂载，依赖组到齐后整体切换**。已经验签、挂载、复制或写入审计链的部分交付，不会因为后来发现带尾错误而被回滚、删除或解释成“从未发出/复制过”。

## 可独立挂载边界

| 资料 | 边界 | 服务方式 |
|---|---|---|
| `contacts` 联系人缩写表 | 无依赖，可独立挂载 | 按 `person_id` 或姓名查缩写；缺尾时的救急资料 |
| `lockers` 柜号对应表 | 自身可验签/保存；作为值班依赖时必须与值班表精确成组 | 柜号 ID → 柜号文本 |
| `duty` 值班表 | 头中包含 `lockers` 的 `artifact_id/generation/batch/digest` | 只有本地存在同一摘要、未撤销且未被旧代锁阻止时，才与柜号表一起挂载 |

联系人表通过稳定的 `person_id` 与值班表连接，因此可以在不破坏旧值班组柜号依赖的情况下提前更新。值班表对柜号表使用**完整摘要钉死**，不是只比表名或代号，所以另一批次的同名柜号表不能混入本批值班。

## 磁带与回执格式

磁带是顺序 JSONL 小记录。每个表为一组：

1. `head`：批次、种类、代号、列、行数、正文哈希、依赖钉；
2. 若干 `line`：顺序到达的短文本 CSV 记录；
3. `receipt`：题内测试封条器对该制品摘要出具的 HMAC-SHA256 核验回执。

封条器实现见 `duty_tape/sealer.py`，默认使用公开测试密钥
`duty-tape-public-test-sealer-key-v1`。这只用于本题的公开测试回执；生产环境应把 HMAC 测试封条器替换成真正的受托签名设备/非对称签名。

恢复端在见到合法回执前不会把制品投入服务。改一条正文会导致正文哈希、制品摘要和回执全部对不上；把另一批次的完整同名制品整片换入虽然可能带有该批次的合法回执，但其摘要不等于本批值班表钉住的依赖，仍不能成本批依赖。也可以在 `feed --expected-batch BATCH` 时更早拒绝外批次记录。

## 状态目录

```text
state/
  tmp/
    staging/         # 未终验的分段重组，可随时删除
    feed-buffer.bin  # 最后一个不完整 JSON 行，也可删除后重发
  store/artifacts/   # 已验签制品和回执，提交事实
  catalogs/cat-*/    # 每次切换生成的不可变目录
  current -> ...     # 原子替换的符号链接，查询端只看这里
  pins.json          # 例如把 lockers 锁在旧摘要/旧代
  revocations.jsonl  # 合法撤销回执
  ledger.jsonl       # 哈希链、只追加的挂载/复制/撤销/清临时区事件
```

`tmp/` 随时可清空；已验签表在 `store/`，正式查询只经过原子切换后的 `current/`。审计账本是带 `prev_hash/event_hash` 的只追加哈希链，可用 `history --verify` 校验。

## 运行公开测试

无需第三方依赖：

```bash
python3 -m unittest discover -s tests -v
python3 demo.py
```

测试覆盖：

- 分段投入、任意字节边界、退出后重开；
- 带尾损坏后只提前启用联系人缩写表；
- 清空临时区不影响已挂载表；
- 修复后恢复正确完整卷并真正切换到新柜号；
- 另一批次同名记录/篡改记录不能作为本批依赖；
- 柜号目录锁旧代时，已验证新值班表保持阻塞；
- 完整且可切换的普通卷能挂上并返回缩写与新柜号；
- 复制事件和导出的副本在撤销后仍存在，撤销只对本终端后续读取产生效力。

## CLI 速览

从示例表发行一卷：

```bash
./duty-tape --root /tmp/duty-state issue \
  --batch B-2026-11-27 \
  --contacts examples/new/contacts.csv:3 \
  --lockers  examples/new/lockers.csv:2 \
  --duty     examples/new/duty.csv:7 \
  --out /tmp/full.jsonl
```

分段恢复时可反复执行 `feed`；每次命令结束都相当于关闭并重开程序，状态在磁盘上：

```bash
./duty-tape --root /tmp/duty-state feed --tape part-01.jsonl
./duty-tape --root /tmp/duty-state feed --tape part-02.jsonl
./duty-tape --root /tmp/duty-state status
```

真实查询端：

```bash
./duty-tape --root /tmp/duty-state query abbreviation 'Chen An'
./duty-tape --root /tmp/duty-state query person 'Chen An' --date 2026-11-27
./duty-tape --root /tmp/duty-state query duty 2026-11-27

# 可选 HTTP/JSON 查询端点
./duty-tape --root /tmp/duty-state serve --host 127.0.0.1 --port 8765
# /health, /v1/abbreviation?name=..., /v1/person?name=...&date=..., /v1/duty?date=...
```

记录带尾事故并清空临时区：

```bash
./duty-tape --root /tmp/duty-state tail-failed --note 'CRC error'
./duty-tape --root /tmp/duty-state clear-tmp
```

把柜号表锁在当前旧代：

```bash
OLD_DIGEST=$(./duty-tape --root /tmp/duty-old status |
  python3 -c 'import json,sys; print(json.load(sys.stdin)["active"]["lockers"]["digest"])')
./duty-tape --root /tmp/duty-old pin --kind lockers --digest "$OLD_DIGEST"
```

此后喂入正确新卷，`status.duty_readiness` 会说明新值班表缺少被钉住的精确柜号摘要或被旧代锁阻止；查询仍只返回旧柜号。新终端不设锁，或对操作上允许切换的终端执行 `unpin --kind lockers` 后，完整正确卷会原子挂载。

复制与撤销：

```bash
./duty-tape --root /tmp/duty-state export --kind contacts --to /tmp/desk-2/
./duty-tape --root /tmp/duty-state new-revocation \
  --artifact-digest sha256:... --reason leaked --out /tmp/rev.json
./duty-tape --root /tmp/duty-state revoke --file /tmp/rev.json
./duty-tape --root /tmp/duty-state history --verify
```

撤销令是后续效力控制和追加审计事件，不是历史橡皮擦：已复制到其他值班台的文件不会被本程序删除，`table_copied/external_notice` 事件也仍在哈希链账本中。

## 单一签票机上的公开队列（`duty_tape/ticketing.py`）

上面的磁带层解决「资料如何安全挂载与查询」。以下在其之上叠加一层**签票队列**，回答：只有一台签票机、排队公开可见，怎样让旁人从公开口查不出隔壁是否在办保密急件。

这条链路分三个角色，边界互不越权：

| 角色 | 类 | 职责 |
|---|---|---|
| 发行席 | `IssuingSeat` | 从**真正挂载**的签票资料受理本地办票委托，据**封签目录授权** `issue_authority` 生成自证实的送机件 `build_machine_job`；清楚报告「给了何种资格、真实出处」 |
| 授权 | `AuthorityStore` | 只保存经过签名核验、未撤销的授权；`basis.publicly_disclosable` 是决定公开/保密的**唯一**输入 |
| 排程机 | `Scheduler` | 独立掌握启用台数、可用拍、**已真正签出**的票；负责实际签发与约束公开界面 |

### 公开/保密从哪来

`build_machine_job` 把送机件的队列级别、急件资格、公开/保密判定全部取自**封签授权**，而不是申请人自报。整条送机件被 `TestSealer` 封签，交给排程机后 `verify_machine_job` 可独立复核；排程机在 `accept` 时再从内嵌的授权回执**重新推导**分类，与送机件声明不符即拒绝。因此把一件保密单改名、改标签放到公开队列会被拒。

### 公开口与世界不变性

排程机的公开规划**只由公开工单 + 公开设备状态**计算；保密工单排在其后，占用**剩余**机器拍，必要时顺延。于是对同一公开请求、同一设备状态：

- `public_status()` / `public_queue()` / `public_ticket()` 的排队状态、取票拍、回执字段，在保密件为 0 或任意多时**完全相同**；
- 机器拍被保密件占用**不会**被报成公开故障（`failed_beats` 只由真实 `fail_beat` 产生）；
- 同一公开事故可在「有/无私件」两种世界共同发生，公开面仍然一致；
- 公开口对「不存在的单」与「保密单」抛出**同一种** `VisibilityError`，无法区分；
- 工作人员用 `confidential_records(staff=True)` / `staff_ticket(...)` 私下查保密票。

### 预约与改约（已选定方案）

采用**预约**：受理时即给出可兑现的预约并**保留实际签票拍**。此后加入的保密件不会移动该公开时间（`test_public_reservation_is_never_moved_by_private_arrivals`）。只有**真实公开事故**发生在保留拍时，才通过 `reappoint_after_incident` 生成封签的**公开事故回单**改约；已实签的票不得改约，且不会把「本来答应第一拍」事后改写成「本来只答应迟取」。

### 单机与实签

每拍至多签 `machine_count` 张；提前做不出的票不算签发（只按保留拍当日 `run_beat` 签）。排程状态持久化，重开后继续办理已入队普通单。`commitment_report()` 把承诺分为：

- `still_redeemable`：**已实签**，预约仍有效；
- `incident_reappointment`：被**真实公开事故**打断、须用公开事故回单改约；
- `deferred_private`：只能留待的保密件（永不出现在公开面）。

日志/计划里的拍时间**不**替代实签；`commitment_report` 只认带真实回执的 `signed_beat`。

### 运行

```bash
python3 ticketing_demo.py
python3 -m unittest tests.test_ticketing -v
```

演示构造「同班三拍」：第一张公开单力争第 1 拍（赶得及当天首拍），第二张公开单只能在第 3 拍取；同班两张保密件须第 2 拍结束前实签。随后在两种世界上施加**完全相同的**第 3 拍设备事故，验证：第一张因已实签仍可兑现、第二张须公开事故回单改约、单机上第二张保密件只能留待。

由于单机每拍只签一张，A 占第 1 拍、C 占第 3 拍时，两张点名「第 2 拍结束前」的保密件同拍只能签一张，另一张落入 `deferred_private` —— 正是题目要求的「私件只能留待」。
