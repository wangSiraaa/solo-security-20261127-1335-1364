# 值班磁带发行与恢复终端

## 先回答问题

一卷恢复带尾部读坏时，**可以安全提前启用的是已经完整到达、并通过受托封条器回执核验的联系人缩写表 `contacts`**。

值班表 `duty` 不能单独按新柜号值班：它的发行头精确钉住了对应柜号表 `lockers` 的完整 SHA-256 摘要。若接收端只有旧代柜号表，即使新值班表本身已验签，也只能保存为“已验证但未挂载/被依赖阻塞”，查询端不会把它和旧柜号错误连接。

这里实现的是题目允许的第二种办法：**独立内容尽早挂载，依赖组到齐后整体切换**。已经验签、挂载、复制或写入审计链的部分交付，不会因为后来发现带尾错误而被回滚、删除或解释成“从未发出/复制过”。

## 演练环境隔离（发行 / 分段恢复 / 查询同路，权限不同）

题目第二段的“培训席读进一卷演练带”由 `duty_tape/environment.py` 实现：它**沿用真正的发行、分段恢复和查询**，另加一层演练环境，使得“两边编号相同又都有封条”也绝不能让演练带赋予营业权限，同时**不会把演练请求全挡回去**。

隔离分三层，任一层单独都足以区分环境：

| 层 | 机制 |
|---|---|
| 签名头 | 每个制品头与封条回执都绑定 `environment`（`production`/`exercise`），改环境会改变摘要与回执 |
| 终端 | 营业 `RecoveryTerminal` 拒收 exercise 制品；`ExerciseTerminal` 拒收 production 制品，且只挂载带有本地演练票据的制品，查询视图恒为 `production_authority=false` |
| 柜台 | `ProductionFrontDesk` 只从真实目录放行；演练票永远拒绝但可按号追查；错卷回执可查回但不开柜 |

### 训练主管窗口（本地状态）

`TrainingRegistry` 独立维护：本地可用读带机、对外柜口/输出口、已登记的练习柜口、设备绑定与两席计数、演练票据、待办队列。发行席单独走演练签发手续：

```bash
# 记录设备与输出口，登记练习柜口
./duty-tape --root prod training register-device new-reader --mark-output --addressed-storage
./duty-tape --root prod training register-port TRN-OUT-07 --bound-tail 07
./duty-tape --root prod training register-lockers --locker B1 --locker B2

# 整机隔离：把一台机连同出件口、收件授权固定划给训练，承诺两席
./duty-tape --root prod training bind new-reader --mode whole_machine \
  --port-id TRN-OUT-07 --expected-batch-prefix EX- \
  --practice-locker B1 --practice-locker B2 \
  --training-commission TC-1 --environment-source warehouse-1
```

也可改用**输出口隔离**（`--mode output_port`）：共享机加专用出件口；票据归属由出件口/卷标决定，不依赖旧票上的文字。

### 演练端与营业端

```bash
# 发行一卷 exercise 演练带（环境写进签名头），并按卷标输出
./duty-tape --root ex issue --environment exercise --batch EX-1 --mark 07 \
  --contacts c.csv:1 --lockers l.csv:1 --duty d.csv:1 --out ex.jsonl

# 真实恢复演练新目录，并签发只能在演练柜兑的训练通行件（票据号稳定）
./duty-tape --root ex --registry prod/training-registry.json exercise feed \
  --tape ex.jsonl --device-id new-reader --mark 07
./duty-tape --root ex --registry prod/training-registry.json training lookup 03

# 在演练柜签训练回单（编号保留，但退回原带或停用演练柜后不能签“已兑”）
./duty-tape --root ex --registry prod/training-registry.json exercise redeem 03 \
  --device-id new-reader --output-port TRN-OUT-07 --person tao

# 营业端：演练票被拒绝但可查；真实旧票 07 仍在真实目录兑付
./duty-tape --root prod front-desk present 03 --ticket
./duty-tape --root prod front-desk present 07 --origin-batch B-PROD
./duty-tape --root prod front-desk trace 07
```

关键行为（均有测试）：

- **同号同封条不授权营业**：演练卷可与营业卷柜号完全相同，营业端仍按真实封签目录决定；演练票在营业端永远 `opened=false`，并留下可按号查询的事故记录。
- **不是全挡回去**：正常演练交付会真正产生票据、真正在演练柜兑付并签发可校验的训练回单。
- **退回原训练带、只改授权**：发行席把同名 B2 的授权改成陶不在岗后，陶的旧受理号仍可查，但回单不能签（`authorization_changed`）。
- **停用独立演练柜**：票据受理号保留、可查，但不能签“已兑”（`exercise_locker_disabled`）。
- **短号 07 跨卷**：按来源卷/出件口判定，不按数字；营业真实 07 兑付、演练 07 拒绝、无来源信息时判为 `ambiguous_origin` 而不开柜。
- **整机两席承诺**：备用机调走、仅新机能运行时，超过两席的请求转为**真实待办**（`pending_task`，`infrastructure`），而不是假成功。
- **新机标记输出只到一半 + 换回旧备用机**：只依赖专用出件的路径受理；依赖消息来源的路径以“缺证”拒绝（`missing_source_evidence`）。
- **错卷签收**：用另一卷签收来营业会被查回（`another_roll_receipt`）且不能开柜。
- **重开**：教练可按号查到实际练过的柜口；营业用户继续用真实目录。

`python3 demo_training.py` 可完整重放以上剧本。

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
python3 demo_training.py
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
- **演练同号同封条不授权营业、演练端不是全拒、真值守旧票仍兑付**；
- **退回原训练带改授权后旧受理号不可签、停用演练柜保留受理号不可签“已兑”**；
- **短号 07 跨卷按来源判定、无来源判歧义不开柜**；
- **整机两席不足转真实待办、旧备用机+专用出件只受理专用路径**；
- **错卷签收回执可查回但不开柜、重开后教练可按号查练过的柜口**。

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
