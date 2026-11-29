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

# 档案室：保管承诺与件级处置（`duty_tape.archive`）

## 先回答问题

整本值班簿退回时，**只有“实物确实入库、被发行声明列为普通到期件、且当前没有任何有效长期委托”的那一页可以真正销毁**。在本批甲、乙加一份纵向比较摘件里：

- **甲**：普通保留已到期、没有有效委托 → 实际移出，只留摘要墓碑；普通借阅入口此后读不到内容。
- **乙**：持有仍有效的长期委托 → 不得销毁，保留可核来源，仍在普通架上可读。
- **摘件**：处置前按所选服务处理其出处，甲销毁后乙仍能独立回查，但不能据以恢复甲。
- **外部从未交来的东西**：只能登记为 `unknown`，处置证明绝不能写成“已移除”。

发行端的声明只是**外部主张**；档案端独立掌握实物入库与委托效力，因此可以拒绝、延后或锁入待拆区，而不是照单全收。

## 两条职责边界

| 侧 | 模块 | 掌握的事实 |
|---|---|---|
| 发行端 | `archive/issuer.py` | 正常出带时核定可保留原页、摘件由哪些原页（连页/版本/次序）产生、谁委托长期保管哪一部分；用封条器签封 `DispositionStatement` |
| 档案端 | `archive/vault.py` | 实物入库（accession）、当前哪些委托仍有效、每件本地件的实际状态与处置；可重开的本地目录 |

页码、班次相同但属不同人/不同代的材料，其摘要由 `PageRef`（含 owner、generation）与正文共同绑定，摘要不同，不会互相顶替。整表摘要在入库时记录，销毁后仍可凭墓碑查回；同摘要的多个复制物各有独立本地号，按各自是否实际交存分别处理（见 `copies_of`/`retained_copies`）。

## 二选一的出处服务

档案员只能选择一种服务，决定处置后哪些事实还能出证：

1. **独立证明 `independent_certificate`**：销毁前为摘件出具最小出处证明。乙方可见自己那一页的完整出处，甲只保留不可逆的定位符与摘要（无正文、无属主内容），足以证明曾有配对却不能恢复甲。甲销毁后乙的接班保管员凭该证明独立回查。
2. **受限整册 `restricted_vault`**：整册封签入受限库，普通借阅入口全部关闭，按次由有权人（如早上授权时段内的公证人）独立检查真实出处与配对次序。一旦该受限库也收到合法销毁令，封签标记 `broken`，不得再借整册为完整出处作证；独立页没有保留全次序。

角色读取控制：`public` 普通入口、`custodian` 保管员（可进出待拆区）、`successor` 接班保管员（仅限本属主页或证明本属主页的摘件）、`notary` 公证人（仅授权时段内整册见证）。

## 件级处置状态

`held`（普通架可读）、`quarantined`（仅保管员可找回的待拆区）、`destroyed`（物理移除、仅摘要墓碑）、`vaulted`（封入受限库）。处置证明写明每件本地件的实际结果（`destroyed/retained/quarantined/unknown`）、同内容仍有正当保留依据的副本，以及受影响摘件，并由封条器签封。

## 运行

```bash
python3 -m unittest discover -s tests -v   # 含 tests/test_archive.py
python3 demo_archive.py
```

CLI（子命令 `archive`，用 `--service` 选择出处服务）：

```bash
./duty-tape archive --root /tmp/archive-vault build-statement \
  --statement-id S-1 --retain-after 2026-11-29 \
  --page "duty-book-2026-11:7:day:jia:2:/path/jia.csv:2026-11-28" \
  --page "duty-book-2026-11:8:night:yi:2:/path/yi.csv:2027-12-31" \
  --out /tmp/stmt.json
./duty-tape archive --root /tmp/archive-vault consume --statement /tmp/stmt.json
./duty-tape archive --root /tmp/archive-vault register-mandate --mandate /tmp/yi-mandate.json
./duty-tape archive --root /tmp/archive-vault accession --accession-id ACC-1 --items /tmp/items.json
./duty-tape archive --root /tmp/archive-vault dispose \
  --statement-id S-1 --accession-id ACC-1 --digest sha256:... --today 2026-11-29
```

