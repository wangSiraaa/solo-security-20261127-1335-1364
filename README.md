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
- 复制事件和导出的副本在撤销后仍存在，撤销只对本终端后续读取产生效力；
- 单页摘页按位置证明来源（Merkle 位置见证），另一批次/另一位置/越权列/篡改/换依赖均被拒；
- 授权收窄后，旧宽包仍能证明窄范围且不泄露剩余列，索要被收窄的列判为委托不符；
- 离线核验无需整卷，整卷恢复后可反查摘页确实来自该卷，相似伪造卷反查失败；
- 断联无回签保持“可阅未证”，正常可达时两条路线均出认证判单；
- 调解席案件可持久化重开，读者视图只含获准列。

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

## 单页摘页与位置见证（调解席）

调解席常常只被准许看争议班次的**一页摘页**，且只准看受理单列出的字段。核心问题是：**这张页能不能被证明来自整卷中的那个真实位置，而不暴露其他行、其他列？**

`duty_tape/excerpt.py` 对真实卷的正文建立**两层 Merkle 承诺**：

- `column_leaf(name, value)`：单元格哈希；
- 每行数据把所有单元格（完整列序）链成 `row_root`；
- `volume_root` 按正文行序把每行 `row_root` 链成一棵树。

叶子来自真实正文，因此**另做一份“内容刚好相似”的审计专用目录无法重现 `volume_root`**。摘页只披露所请求列的叶子及其证明，调解席看不到其余单元格；签发时用受托封条器封住位置、可披露列上限、受理单号与依赖钉。于是：

- 换成另一批次的同文字摘页 → 批次/签名不符；
- 换成同班次另一行位置 → 证明的行位置不符；
- 取未授权列 → 签发端拒绝，或验签时判为委托不符；
- 柜号依赖摘要被换 → 依赖钉不符。

**离线成立**：`verify_excerpt_package` 不需要网络或整卷即可裁定。**反查**：`reverse_check_package` 用整卷正文重算承诺，证明摘页确实来自该真实卷，而伪造的“审计专用目录”过不了。

### 两条服务路线

本届同一台核验设备既能读**独立摘页包**，也能向发行席请求**最小回签**：

1. **离线包（默认）**：发行时把获准摘页与位置证明随包交付，审计离线成立。签发后授权收窄时，旧包仍可在**不给剩余列泄露**的前提下证明新范围（只披露 `request_columns` ∩ 现有授权），一旦请求超出当前授权即判为“内容或委托不符”。
2. **回签**：发案时由仍有授权的发行席在原卷对照实际位置，只签回当次准许列；断联时无回签，案件保持“摘页可阅但尚不能证明来源”，留件待补。

### 调解席裁定与读者视图

`duty_tape/mediation.py` 独立受理争议单，保存争议班次、受理时间与被准看的列，按当前核验合同把真实摘件接入，返回三种处置：

| 处置 | 含义 |
|---|---|
| `verified_source` / 已核为本案来源 | 位置与内容均成立；证据齐时出具正式判单（封条证书） |
| `readable_unproven` / 摘页可阅但尚不能证明来源 | 只有裸页、无位置见证，或断联未获回签 |
| `mismatch` / 内容或委托不符 | 换批次、换位置、篡改内容、依赖被换或越权取列 |

查决定的一方通过 `open_for_reader` 只打开其获准列，看到处置、原单与（如有）证书，**拿不到其他行或其他列**。一次失败的尝试不会抹掉已经签发的判单；读者视图仍保留上次已核结果。

### CLI

```bash
# 发行席：按班次位置签发离线摘页包（只含获准列）
./duty-tape --root state excerpt --tape vol.jsonl --batch B-2026-11-27 \
  --case CASE-4 --shift date=2026-11-27,shift=night \
  --columns date,shift,person_id,locker_id --out excerpt.json

# 独立离线核验
./duty-tape --root state excerpt-verify --package excerpt.json --case CASE-4 --batch B-2026-11-27

# 整卷恢复后反查该摘页确实来自本卷
./duty-tape --root state excerpt-reverse --tape vol.jsonl --package excerpt.json

# 调解席：受理 → 裁定 → 读者视图
./duty-tape --root state med-accept --case CASE-4 --batch B-2026-11-27 \
  --shift date=2026-11-27,shift=night --columns date,shift,person_id,locker_id \
  --source-digest sha256:... --positions 1
./duty-tape --root state med-decide --case CASE-4 --package excerpt.json
./duty-tape --root state med-shrink --case CASE-4 --columns date,shift
./duty-tape --root state med-open --case CASE-4

# 另一路线：发行席实时最小回签
./duty-tape --root state countersign --tape vol.jsonl --batch B-2026-11-27 \
  --case CASE-4 --shift date=2026-11-27,shift=night --columns shift --out signed.json
```

已有逐表封条但没有位置授权的旧卷，今天附一行并重签只会得到一个“现在签署、内容相似”的新包；`excerpt-reverse` 拿它对照真实旧卷时会失败，因此不得把今天附的一行当作旧位置证明。
