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

## 停柜令：词表释义、来源与接带柜控台

停柜令走独立的 `duty_tape/cabinet.py`，与值班目录互不干扰；`words` 与 `stop_order` 只是同一协议下可封签的另两种制品，接带端可以经同一代理收合法短格或逐对象表。

实现的是题目允许的**见证物理对象清单**办法（`METHOD = "witnessed-object-manifest"`）：

- **发令席**只依据**真正批准的柜号依赖**（已封签的 `lockers` 表摘要）和**该班生效过的释义**（已封签的 `words` 词表摘要）编制停柜令；签发时按该词表释义把短语（如"内侧"）解释成具体物理排，并**冻结到此为止亲眼见证的物理对象清单**。当前词表永远不参与改写已签纸单。
- 令内 `scope` 同时记录释义、来源钉（柜号/词表 artifact_id + digest + generation + batch）、**词表有效区间**（`valid_from`/`valid_to`）以及清单来源与见证人。释义的适用边界随令发行。
- **同一站同一天只允许一套操作台惯例/证明办法**：发令席按 `duty_date` 记账，拒绝同一天再签另一种惯例。历史纸单照常封存备查。

**接带柜控台**（`CabinetDesk`）：

- 收下封签件后先按封签核验，再在**本地可验证的工位布局**里按对象身份定位清单，核准**对应的物理排**（不是按编号猜排），并要求该排当前**可受控**且其控制口**支持所选合同**；随后更新柜台正常开放视图并留下可按原令查询的执行回执。
- 只在被证明的**那一排**执行。清单对象若**缺失、拆分到多排、或无法证明与现役件同一物**，一律**保留原令并报告待办**，不自动命令新排。
- 目标排若还放着**另一笔业务**的柜门，拒绝"捎带"截停，保持待办。
- 无已验证释义、或布局无法表示该释义、或该排控制口已撤下，同样只出待办回执，保留原令（`archive/` 内按原字节封存），绝不以相同编号去截停另一排。

**恢复旧柜号表后号码恰好仍叫 N2，并不能证明停柜令有同一范围**：范围来自冻结的对象清单，不来自编号；这是 `test_restored_old_table_reading_n2_does_not_retarget_scope` 的核心。

### 重放两段

1. **实物已移、旧词表仍在、临时台无法确认**：封签后有具名记录批准把原物从 N2 移到 N7，临时台只知道原先发来 N2 的逐对象表、无法确认 N7 里原物齐不齐 → 保留原令、出待办，**不**自动截停 N7。补齐 N7 的完整清单（且不夹带他业务件）后，从正常入口重放才执行 N7。
2. **实物仍在 N2、编号与封签均未动、旧词表校验失效**：发行席签过的具名清单仍可验证 → 停 N2（清单法不依赖旧词表回读）。

任一段证据不足都只出待办并保留旧令，等补到合法证据再从正常入口重办；N7 里仍属另一笔业务的柜门绝不会被一并截停。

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
- 复制事件和导出的副本在撤销后仍存在，撤销只对本终端后续读取产生效力；
- 停柜令：正单只停被证明的那一排并关闭夜间进柜；改词表有效区间后旧令无依据不能出单；撤掉控制口出待办；旧表恢复成 N2 不改变范围；两段重放；他业务柜门不被连带截停（见 `tests/test_cabinet.py`）。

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

## 停柜令 CLI 速览

```bash
# 1) 封签一份预设词表（old=旧馆内廊惯例）到一个单制品磁带
./duty-tape --root /tmp/st --seal-key-file /dev/null words-preset old \
  --out /tmp/words.jsonl --batch B-W --generation 1

# 2) 发令席批准已封签的柜号表与词表，并设定有效区间（有效边界随令发行）
./duty-tape --root /tmp/st stop-approve --artifact /tmp/words.jsonl \
  --valid-from 2026-11-01T00:00:00+00:00 --valid-to 2026-12-31T23:59:59+00:00
./duty-tape --root /tmp/st stop-approve --artifact /tmp/lockers.jsonl \
  --valid-from 2026-11-01T00:00:00+00:00 --valid-to 2026-12-31T23:59:59+00:00

# 3) 签发时解释“内侧”，冻结见证对象清单并封签
./duty-tape --root /tmp/st stop-issue \
  --business biz-A --word 内侧 \
  --fact-digest sha256:... --words-digest sha256:... \
  --duty-date 2026-11-29 --active-at 2026-11-29T08:00:00+00:00 \
  --layout /tmp/layout.json --objects '["o1"]' --witness officer-wang \
  --out /tmp/order.json

# 4) 接带柜控台装布局、收令执行、查正常开放视图与待办
./duty-tape --root /tmp/st stop-install-layout --rows /tmp/rows.json --rank /tmp/rank.json
./duty-tape --root /tmp/st stop-receive --order /tmp/order.json --verified-by alice
./duty-tape --root /tmp/st stop-status
./duty-tape --root /tmp/st stop-query 'stop:...'

# 证据不足时：保留原令、返回待办（退出码 3）；补齐后从正常入口重放
./duty-tape --root /tmp/st stop-replay --order /tmp/order.json
```

改动已批准词表的有效区间会让旧令当班无有效依据、`stop-issue` 拒绝出单；恢复区间后可再次出单。`stop-receive`/`stop-replay` 在执行为 `pending` 时退出码为 3。
