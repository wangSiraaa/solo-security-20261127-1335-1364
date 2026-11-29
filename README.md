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

## 模拟寄存室（`duty_tape.cloakroom`）

在已挂载的柜号目录上接出一间寄存室，把题面里的三层身份严格分开：

| 身份 | 含义 | 数据来源 |
|---|---|---|
| 门体号 `door_id`（甲 L1 / 乙 L2 / 旁排 L3） | 固定的物理门体，永不随卷变化 | 寄存室登记 |
| 门牌编号（01/02/03） | 门上对外编号，随新卷更换 | **每次实时读取当前挂载的 lockers 制品**，本地不另存可变副本 |
| 封袋号 `seal_id` | 实物封签，包装和姓名相同的两件寄存物靠它区分 | 兑付时在门内实物上实读 |

### 两种只能二选一的承诺（每张寄存单选一种，只兑付选定的那份）

- **`door_pinned` 原门不动**：封袋未经物主同意不得挪门；换牌后旧票仍解析到同一物理门体，即使该门现在显示别的编号。搬运席在没有 `owner_consent` 时接这种袋会被拒并记审计事件。
- **`address_stable` 旧号永久有效**：旧票上的对外柜号必须永远能领到原袋。换号时袋子付托给搬运席，留下 `entrust`/`receive` 两份封签与内容摘要证据，在新门验收**同一封袋**；旧编号地址无需对外更正。

甲乙两门交换编号时，同一袋的两份承诺无法同时兑现，纸票已交出也不能召回重印，所以合同按单选。兑付规则：

- 领件端永远先在解析出的门内**实读封签**，与订单封袋号不符（例如外观一样的 T 调包了 S）即拒付并写 `claim_refused_seal_mismatch`；改写单号换不掉袋号。
- 搬运途中（`with_mover`）、重号窗口未解除（同一物理编号同时贴在两扇门上）时，地址稳定单拒付；门不动单只认原门，不受重号影响。
- 补印把旧纸票核销（`void`）到同一封袋号，订单 `seal_id` 不变；成功兑付后纸票一次性 `consumed`，再次出示拒付。
- 贴签验收要求计划摘要等于**当前挂载**柜号表：恢复台仍 pin 旧代时，新卷即使已验签也只能准备、不能验收，并记 `relabel_acceptance_blocked`。

### 复位场景（对应题目末段）

1. 只锁旧柜号代：新卷可喂入并验证，但 `room accept` 被拒、物理门牌不变，门不动旧票仍在原门（显示旧号）兑付；
2. 恢复新代后把目的门读到的 S 换成外观一样的 T：兑付被封签检查拒绝，`room restore` 放回原袋后旧票才兑付；旁排 03 的正常单全程照办。

### 寄存室 CLI

```bash
# 寄存（--contract door_pinned | address_stable），打印带承诺的纸票
./duty-tape --root <state> room deposit --seal SEAL-S --owner 'Lin Zhao' \
  --description envelope --content cert-S --door L1 --contract door_pinned

# 换牌席：先准备、现场贴签后验收（挂载代不符会被拒）
./duty-tape --root <state> room prepare --door L1 --candidate-digest sha256:...
./duty-tape --root <state> room accept PL-0001

# 搬运席：地址稳定单的途中保管与到袋证据
./duty-tape --root <state> room entrust CK-0001
./duty-tape --root <state> room receive CST-0001

# 领件端：另一进程只凭纸票定位并一次性交出原袋
./duty-tape --root <state> room locate T-0001
./duty-tape --root <state> room claim T-0001
./duty-tape --root <state> room handovers
./duty-tape --root <state> room history --verify

# 补印核销、调包演练与恢复
./duty-tape --root <state> room reprint CK-0001 --reason wet
./duty-tape --root <state> room substitute --door L2 --decoy-seal SEAL-T --content cert-T
./duty-tape --root <state> room restore --door L2
```

寄存室状态在 `<root>/cloakroom/state.json`，审计事件在同目录 `ledger.jsonl`（与值班终端同款 `prev_hash/event_hash` 哈希链，可用 `room history --verify` 校验）。叙述性演示：`python3 cloakroom_demo.py`。
