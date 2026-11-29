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

## 联系人表召回与封账（recall-registry）

资料员要召回已外借的联系人表时，召回子系统直接挂在上面两件真实制品上：

- 每张借单必须引用一次真实 `export` 的 `table_copied` 账本事件（含寄出目的地与副本摘要），登记处不凭空造副本；
- 每道召回令是与撤销令同一封条器验签的 `duty-tape.recall/v1` 回执，可选用 `revocation_ref`（撤销回执的 mac）与原终端上的撤销事实绑定。

采用题目允许的**第一种办法：一处中央登记处，转借前先登记**。登记处失联（`registry-contact --offline`）期间，新借单和一切转借/寄出都被拒绝并暂缓；退回与查询是本地事实，照常办理。恢复联系后转借自动恢复。

### 副本标识：封卷摘要 vs 交接号

- 封卷摘要（artifact digest）只回答“追的是哪一份内容”，召回令和按摘要查账都用它；
- 每次交接另发**本次交接号**（`H-000001`…），退回必须报自己的交接号，摘要不能替代交接号；
- 同一台两次领到同一内容产生两个交接号、算两份欠件，退一份不能消另一份；
- 另一批次的同名表是不同摘要，归还它不能结清原召回的欠件。

### 申请、寄出、签收是三件不同的事

转借分三个不可合并的事件，状态机为 `requested → in_transit → signed → returned`：

1. `handoff-request`：持有方提出转借申请（副本尚未动）；
2. `handoff-ship`：真正寄出，产生寄出记录（在途）；
3. `handoff-sign`：收方签收，持有方才变更。

未寄出不能签收，在途不能退回。收到召回时若件已在邮路上，可用 `handoff-in-transit` 一次登记，但仍落“申请+寄出”两条事件；之后收方照常签收，链路可一直向下一台延伸，每个节点都带 `root_handoff_no/parent_handoff_no` 可回溯。

签收被纠正用 `receipt-retract`（该件回到在途、去向未明），恢复用 `receipt-restore`；两者都只追加事件，不覆盖历史。

### 什么时候可以结案

`recall-close` 在封账点重算该摘要下全部交接节点：

- **全部 `returned`**：冻结一份截至封账点的快照到 `snapshots/<召回号>.json` 并结案，此后同内容的副本被冻结，退回/转借/新借单一律拒绝；
- **仍有 `signed/requested/in_transit` 节点**：拒绝结案并挂起（CLI 退出码 2），同时把“当时哪些已回、哪一件去向未明”追加落盘到 `snapshots/<召回号>-suspend-pending.json`；
- 结案后重送先前的回执既不能让欠件消失也不会平白增加——节点已是 `returned` 时再次退回会被拒绝，计数不变；
- 按召回号 `recall-query` 查账。原终端撤销该制品只影响终端自身的后续读取（查询面按原合同停用），登记处的召回账继续有效，因为它依据的是已封存的摘要和只追加交接事实，不依赖该制品当前是否挂载。

系统外的私下复制没有寄出/签收记录，不在本证明范围内（可继续用 `notice-copy` 留痕，但不能进入召回结案的计数）。

### 召回 CLI 速览

```bash
# 原终端真实导出一张联系人表，拿到 table_copied 事件序号
EXPORT=$(./duty-tape --root state export --kind contacts --to /tmp/desk-a/)
SEQ=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["event"]["seq"])' <<< "$EXPORT")
DIGEST=$(python3 -c 'import json,sys; print(json.load(sys.stdin)["digest"])' <<< "$EXPORT")

# 办理新借单（本地入口之一）：甲领一份
./duty-tape --root state loan-new --export-event "$SEQ" --to desk-A
# 甲转借乙：申请、寄出、签收分开办
./duty-tape --root state handoff-request --handoff-no H-000001 --to desk-B
./duty-tape --root state handoff-ship    --handoff-no H-000002
./duty-tape --root state handoff-sign    --handoff-no H-000002

# 资料员发召回令（可附 --revocation-file 绑定撤销回执）并开案
./duty-tape --root state new-recall --artifact-digest "$DIGEST" --reason withdrawn --out recall.json
./duty-tape --root state recall-open --file recall.json

# 封账：有欠件时退出码 2 并返回挂起报告；按召回号查账（本地入口之二）
./duty-tape --root state recall-close --recall-no RC-000001
./duty-tape --root state recall-query --recall-no RC-000001

# 各台交回自己的副本（报自己的交接号），再封账
./duty-tape --root state copy-return --handoff-no H-000002
./duty-tape --root state copy-return --handoff-no H-000001
./duty-tape --root state recall-close --recall-no RC-000001
./duty-tape --root state registry-verify   # 校验登记处只追加哈希链
```

登记处状态默认在 `<root>/recall-registry/`（`events.jsonl` 哈希链、`command-index.json` 幂等索引、`recalls/` 召回令、`snapshots/` 封账与挂起快照），可用 `--registry-root` 另行指定。所有写命令支持 `--command-id` 做客户端幂等：重传同一命令号只回放原事件，不会重复造交接号或欠件。

