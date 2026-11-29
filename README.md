# 值班磁带发行与恢复终端

本仓库包含两部分：

1. **值班磁带发行与恢复终端**（`duty_tape/receiver.py`、`query.py`、`protocol.py`）——
   带尾读坏时仍可安全启用独立内容、依赖组到齐后原子切换的恢复端。
2. **离线班史馆**（`duty_tape/museum.py`）——建在磁带协议之上的口述史展厅：
   版本化稿件、逐段同意范围、按已核准联系人与班表绑定署名/班次、单格隔夜定时匣
   与只追加的公共目录。

## 班史馆（离线口述史展厅）

馆方把每位供稿人的合成口述稿作为一件**已封签的 `manuscript` 制品**接收，一件制品
就是一个版本，逐行即逐段。展厅的机器**只用自己确实收到并验签的发布件**生成展页。

### 数据与信任边界

| 物件 | 作用 | 关键绑定 |
|---|---|---|
| `contacts` / `duty` 制品 | 已核准的联系人行与班表 | 由 `TestSealer` 验签 |
| `manuscript` 制品 | 一个稿件版本，逐行即逐段 | 头内含 `author_person_id/manuscript_id/version` |
| **同意件 consent** | 逐段公布范围、许可署名形式、有效期 | 签名，且钉死 `manuscript_digest` + 精确 `shift`（含 `occurrence` 与 `duty_digest`） |
| **订单 order** | 约定某稿某段在某班结束展示于某厅 | 签单时即校验绑定 |
| **隔夜定时匣 `TimedBox`** | 唯一开页通道，交件后不可联系、不可收回 | 收件时写签名回执；只在自身馆钟到点时开页 |
| **公共目录 `public/pages/`** | 访客可读的只追加展页 | 开过的页永不改写 |

### 三个“绝不承接”的边界

- **缩写可能撞车**：身份一律按 `person_id` 绑定。甲的同意件无法展出乙的稿，哪怕两人
  缩写都是 `AA`；伪造“自称甲、却用乙的密钥签”的同意件会因验签失败被拒。
- **同名新一轮夜班不继承**：同意件钉死 `shift.occurrence`（精确班次实例）与
  `shift.duty_digest`，同名同日期的新一轮是不同 `occurrence`，签单即被拒。
- **另一版稿子的同一句相同正文不继承**：同意件钉死 `manuscript_digest`。字节相同的
  正文只要是另一个版本（不同 digest），签单即被拒。

### 展厅署名策略

展厅登记 `signature_policy`（可选 `abbreviation` / `full_name`）。签单时可用的署名
形式 = *作者许可* ∩ *展厅策略*。若交集为空（例如甲只许缩写，而展厅只收“全名”），
**即使稿件与同意件都正确，也不能在该厅贴**。

### 两种展约与“最后一格”

- **先行封存/受托（`early_custody`）**：签单时即把开页凭据交给定时匣。凭据一旦交付，
  即使之后失联、收到停展指令，已受托的密约仍会准时开出约定段（匣无法被召回）。
- **候到最后一刻（`last_minute`）**：签单时保留停展权，仅在送件前取得**当时仍有效**的
  同意后才交凭据。停展指令在交件前下达则生效，没有访客页；同意件过期则送件被拒。

两种都是正常订单。定时匣容量 `capacity`（示例取 1，即“最后一格”）由 `TimedBox`
强制，订单本身不预占，**交付成功**才真正占用。

### “已交”凭什么是事实

- 后台界面记录的“已发送”只是本地意向，**不算匣已收下**。
- 唯一可采信的是**匣在收件时写下、带签名的回执日志**（`box/acks.jsonl`）。
- 早期一次交件情况不明（本地标记 `sent`、无回执）时：该单被视为**可能已占用该格、
  且不可撤回**；在核实前不得把同一格再许给另一张订单（`SlotUnclear`）。
- 核实方式：`reconcile()` 读取匣的回执日志——有签名回执则记 `received`（占用该格），
  无回执则记 `not_received`（该格可再许，且该副本可撤回）。
- 两处变更分别对应题面“匣收到 / 匣未收”，见 `tests/test_museum.py` 的
  `RebootAndSlotTests` 与 `demo_museum.py` 的 6a / 6b。

### 只追加的公共目录

展页由定时匣直接写入共享的 `public/pages/`，与馆方内存状态无关，因此**真实重开后
访客仍能读回当时展出的页面**。`request_redaction()` 只追加一条批注，绝不把已展出
内容改账成“从未公开”。

### 恢复联络后向作者交代

`explain_to_author(person_id)` 按**原订单**回报实际刊出的 `occurrence / gallery /
order / page / 签名 / 段落`，正是“据原单向作者说明实际已被哪些展位刊出”。

## 值班终端（原有部分）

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
python3 demo_museum.py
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

班史馆测试（`tests/test_museum.py`）另外覆盖：

- 基准单只公开指定第二段，永久内藏段不可下订、不进公共页；
- 同缩写换同意件不能展甲稿，伪造同意件验签失败；
- 只收“全名”的展厅拒绝只许缩写、稿件正确的作者；
- 同名新一轮夜班、另一版本同正文都不承接旧同意；
- 先行受托的密约在停展指令后仍开页，最后一刻订单被停展则无页；
- 恢复联络后按原单向作者说明实际刊出的展位；
- 真实重开后访客读回展页、批注不能改账；
- “匣收到 / 匣未收”两种变更：未核实前不重复授格、已收副本不可撤回。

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

撤销令是后续效力控制和追加审计事件，不是历史橡皮擦：已复制到其他值班台的文件不会被本程序删除，`table_copied/external_copy_noticed` 事件也仍在哈希链账本中。

## 班史馆 CLI 速览

班史馆相关状态、定时匣与公共目录默认放在 `--root` 下的 `box/` 与 `public/`，可用
`--box-root` / `--public-dir` 改动；`--slot-capacity` 控制开页格数（示例取 1）。

```bash
R=/tmp/museum
B="./duty-tape --root $R"

# 1) 安装已核准的联系人行与班表（两件均已封签的制品 JSON）
$B museum install-schedule --contacts contacts.json --duty duty.json

# 2) 登记展厅署名策略
$B museum register-gallery --gallery-id g --signature-policy abbreviation --signature-policy full_name

# 3) 展示机接收自己确实拿到的发布件（已封签稿件 JSON 或整卷 tape）
$B museum receive-release --release manuscript.json

# 4) 登记作者同意件（逐段范围、许可署名、有效期，钉死 digest + 精确班次）
$B museum register-consent --consent consent.json

# 5) 签单：choose early_custody 或 last_minute
$B museum place-order --order-id o1 --scheme early_custody \
  --manuscript-digest sha256:... --consent-id c-jia \
  --shift shift.json --gallery-id g --paragraph 1

# 6) 送件：--ack-lost 模拟“匣先收到、馆方未记确认即重开”；
#    --undelivered 模拟“后台显示已发送但匣实际没收到”
$B museum submit --order-id o1
$B museum reconcile --submission-id sub-...      # 依据匣回执日志核实

# 7) 馆钟到点后由匣开页，并从公共目录读回
$B museum open --now 2026-11-28T06:00:00+00:00
$B museum visitor --occurrence '2026-11-27/night#1'
$B museum author  --person-id p-jia
```

`python3 demo_museum.py` 用可运行叙事走完整段：基准单、缩写撞车、全名厅拒缩写、
受托失联仍开页 vs 停展无页、恢复联络后向作者交代，以及“匣收到 / 匣未收”两种
真实重开变更。
