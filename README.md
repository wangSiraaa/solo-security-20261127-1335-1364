## 值班电话回单：选择与实现

回答“换班后前台想给原来应答的人回拨”，本题要求接入一个本地模拟总机和受理台。这里实现的是题目给出的**第二种办法**：接通时只为每张单生成独立的接续凭件，并销去该单对原人的全局对应；后续由持原件者主动到总机更换可用端点。

### 为什么不能靠姓名/缩写/挂载去认人

值班磁带只回答“谁**有权**值这个岗”，不回答“这通电话**实际**是谁接的”。`contacts` 表与值班表里同名同缩写（本仓库测试用两位都叫 `Chen An`、缩写都为 `CA` 的 `pA`/`pB`）只是两条不同的 `person_id`。因此：

- 私有分机簿 `ExtensionBook` 只按 `person_id` 索引，姓名、缩写不参与查找；
- 总机 `CallbackSwitchboard.open_order` 需要显式传入 `answerer_person_id`（实际接通者），并用核准排班 `DutyRosterAuthority.is_entitled` 校验其当班权；
- 不是实际接通者，即便同一排班表里也有权，也不能代收别人的单。

### 交付模型：逐单接续凭件，跨单不可关联

总机在开单时生成一张**只属于该单**的随机凭件 `credential`，并把该单的路由记录（指向哪个私有分机）用这张凭件的派生密钥**加密**后落盘：

- `orders.json` 里没有 `person_id`、姓名、缩写，也没有明文分机；
- `routes/<order>.json` 是密文 + HMAC 标签，**总机自己**没有凭件也解不开；
- 同一人办两单时，两单各自用独立的随机密钥封装，明文上没有任何可拼回同人的字段。

因此“两单其实是否一直都属同一人”这个问题，柜员拿不到可关联证据：不是先看到完整归属再在导出时删字段，而是归属从一开始就没有交给柜员。`TellerView.receipt` 读取的 `teller_receipts.json` 只有 `order_id/status/claimed/reviewed_at`，且 `TellerView.linkage` 只能如实回答 `determinable=false`。

### 受理与投递的真实入口

- 受理台 `IntakeDesk.accept` 把客户补充材料登记到受理席（真正收件）；
- `IntakeDesk.hand_over(order_id, credential=...)` 才把材料交给凭件持有人：只有持原凭件者能解开该单密文路由，从而找到其私有分机。没有凭件（或凭件不对）时材料**留在受理席**，不产生对方签收；
- 实际收件人写入私有回执 `private_receipts.jsonl`（仅受理台可读），柜员和前台导出都看不到；
- 前台工单 `FrontDeskExport.work_order` 按白名单构造，`recipient_contact` 恒为 `null`，绝不含私人分机；
- 状态查询 `SelfServiceQuery.redeemable_status` 仅在**已投递**或**明确未取**（`mark_not_taken`）时才给出可兑现的实际状态；在此之前只报 `pending`，绝不把“有权领取”写成“已经领取”。

### 改投的批准与撤回边界

- **批准边界**：改投旧单必须出示该单**原始逐单凭件** (`reroute_with_credential`)。借别的单的凭件解不开本单密文，直接 `AccessDenied`；
- **撤回边界**：`revoke_credential` 之后该单不再接受凭件改投；`revoke_route` 只撤销当前受理端点而不发续接证明，材料停在受理席；
- 凭件确实遗失的单没有合法寻址方式，只能留单待办，不靠姓名/缩写/以往挂载去猜。

### 与题目验例的对应

1. **同缩写甲乙、实际接起、换班切乙**：`pA` 实际接起开单；排班切到 `pB` 后，乙能开自己的值班业务，但没有甲的凭件，`hand_over` 只能 `held_at_desk`；甲的专属附件实际交甲（`ext-A1`），乙不能代领。
2. **固定排班表、丙实际接起**：不改排班，改传 `answerer_person_id=pC`，材料改给丙（`ext-C1`）。
3. **撤销受理端点、不给续接证明**：`revoke_route` 后 `hand_over` 返回 `held_at_desk`，受理席留件、无私有回执；查询显示 `available=false` 且 `original_answerer` 仍是甲。
4. **同一甲两张单、旧设备报废、换合法新号**：一张凭件保留 → `reroute_with_credential` 合法改投到 `ext-A-NEW` 并交付；另一张凭件遗失 → 用第一张的凭件被 `AccessDenied` 拒绝，停在受理席。两张柜员回执无法拼回同人。

对应测试见 `tests/test_callback.py`，可运行 demo：

```bash
python3 demo_callback.py
```

回单相关 CLI（均需 `--callback-root` 与 `--extensions`，默认在 `./duty-terminal-state/callback`）：

```bash
# 当事人自行登记并核验私有分机
duty-tape ext-register --person-id p2 --endpoint-id ext-p2 --verify
# 总机按“当班权 + 实际接通者”开单（返回该单凭件与甲本人留存联）
duty-tape call-open --date 2026-11-27 --shift day --answerer p2
# 受理台收件、凭件交付、明确未取
duty-tape call-accept  <order> --description 'papers'
duty-tape call-handover <order> --credential <cred>
duty-tape call-decline  <order> --by intake-desk
# 本人凭件查询可兑现状态 / 改投 / 撤端点
duty-tape call-status  <order> --credential <cred> [--claim-note note.json]
duty-tape call-reroute <order> --credential <cred> --new-endpoint ext-new
duty-tape call-revoke-route <order> --reason 'endpoint withdrawn'
# 前台工单（无私人分机）与柜员回执/两单关联判定
duty-tape call-work-order     <order>
duty-tape call-teller-receipt <order> [--other <order2>]
```

---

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
- 回单：同名同缩写是不同人；换班切人后仍只交原应答人；固定排班表改给实际接起者；撤端点留件；旧单凭件保留/遗失的改投与不可关联柜员回执（`tests/test_callback.py`）。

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
