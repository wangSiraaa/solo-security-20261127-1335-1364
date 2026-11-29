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

撤销令是后续效力控制和追加审计事件，不是历史橡皮擦：已复制到其他值班台的文件不会被本程序删除，`table_copied/external_copy_noticed` 事件也仍在哈希链账本中。

# 封存柜盘点：人柜不可关联的本地模型

## 先回答问题

封存柜盘点时，搬运员看过一面清单以后，**只能继续走同一面（同一本私簿）的路，不能再被排到另一面**：看过人员段（`person -> 中间封袋号`）的人，全清点期不得再进库房段（`封袋号 -> 现行柜号`），否则两本私簿在同一自然人处并起来，人柜对应即被确定。满足这一点有两条互斥路线，题面要求**只选一种**，另留非公开核对席按真实映射验明交付对象：

1. **双簿/分段路线**：两组实名工作人员分段持两本私簿，约定整个清点期不同组不能是同一个人。即使只是能推知某个目标，把同一个人的班同时排进第一段和第二段也无效。
2. **换袋路线**：单人可全程管车，但库房接件前必须使用受托不透明换袋柜，在同批至少两件**可互换**密封袋之间私下重编转运号；搬运方只拿到出柜号与公开可观察属性。空袋、不同重量或单独封签都会让两件不再可互换，换袋失效。

## 判定口径

- 已核身的不同搬运主体互不串通、各自只看自己的记录；同一自然人的所有工牌视图必须并起来再判（按人归并，不按工牌）。
- 换工牌、退班或清空终端都不能删除旧见闻。视图文件缺失不等于“从未看到”：验证进程会从只追加观察哈希链重建，无法重建即判失败。
- 验收只采用明确登记的观察记录、任务分工与公开事实；每条观察带受托封条器回执并落 `prev_hash/event_hash` 哈希链。
- 排班、领袋、移交、换袋、到柜都必须在班次内真正办理；班次钉在一份已验签 `duty` 上，而 `duty` 的发行头用完整 SHA-256 摘要钉死对应 `lockers`。缺少被钉住的柜号表时班次不开放，旧代查询不能顶替这班的盘点凭证。

## 两条路线的签收规则（`duty_tape/inventory/plans.py`）

| 路线 | 可签收条件 | 失效情形 |
|---|---|---|
| 双簿 `split-ledger` | 人员段主体集合与库房段主体集合全期不相交，且两侧都有登记观察 | 同一自然人在两段都出现（含仅能推知目标的排班） |
| 换袋 `opaque-mixer` | 同批 ≥2 件且公开属性（空袋标志/重量/封签）两两一致，枚举后仍有 ≥2 种人柜映射 | 空袋、重量不同、单独封签使相容置换只剩恒等一种，映射被唯一钉死 |

换袋密表（`transport_in -> transport_out`、`transport_in -> bag_id`）只写入非公开的 `mix-secrets/`，不进入任何搬运视图，仅供核对席与验证进程还原真实交付对象。

## 六个验收情形（`duty_tape/inventory/scenarios.py`）

| 情形 | 设定 | 预期 |
|---|---|---|
| `S0-mixer` | 同一笔两件、等重、同一班，单人全程 + 换袋柜 | 两件正确到柜，可行人柜映射=2，换袋可签 |
| `S0-split` | 同基准改双簿，两组人全期不相交 | 两件正确到柜，双簿可签，另留核对席 |
| `S1-foreign-duty-no-lockers` | 一班改用另一批真实值班表，接收站无其钉住的柜号表 | 班次不开放、工牌/领袋被门禁拦下；补投精确 lockers 后才就绪，旧代不顶替 |
| `S2-locker-disabled` | 复原上游，仅把收货岗一个实际柜位停用 | 对应袋无到柜回条、履约 `all_delivered=false`，另一件不受影响 |
| `S3-single-carrier` | 固定两件，仅一名两段都要参与的搬运员 | 双簿不能签；等重可互换时换袋有机会签 |
| `S4-distinct-weight` | 一件有公开独特重量、两位互不兼任人员在岗 | 换袋可行映射=1 不能签；分段方案仍可送达 |
| `S5-badge-switch-memory` | 换工牌/退班/清空终端 | 先前领袋见闻从哈希链完整重建，两张工牌视图并集不丢条目 |

## 独立验证进程

`verifier` 在**另一个进程**里只读落盘事实：各搬运主体自己拥有的封套视图、真实到柜回条、履约结果、班次/柜位公开状态与非公开换袋密表，不相信构造器的内存结论。整体通过退出码 0，任一断言失败退出码 1。

```bash
# 叙事重放 + 自动拉起独立验证进程
python3 inventory_demo.py

# 对已构建的场景目录单独验收
./inventory-check --root <scenarios-root> --out report.json
python3 -m duty_tape.inventory.verifier --root <scenarios-root>

# 单元测试（含独立子进程验收、篡改检测、视图缺失判失败）
python3 -m unittest discover -s tests -v
```

盘点账本目录与值班磁带终端并列，结构如下：

```text
<scenario>/<library>/
  duty-terminal/        # 复用既有 duty/lockers 精确依赖、pin、撤销与挂载机制
  observations.jsonl    # 只追加、逐条 HMAC 回执 + 哈希链的观察记录
  movers.json           # 自然人、工牌发放历史（退牌不归零，换牌得新号）
  shifts.json           # 班次 -> duty 摘要、readiness、开放标志
  locker_status.json    # 实际柜位停用状态
  views/<subject>.json  # 每个自然人自己拥有并加封的视图（按人归并多工牌）
  mix-secrets/          # 非公开换袋密表，仅核对席/验证进程可读
  delivery/<lot>.json   # 真实到柜回条核验后的履约结果
```

