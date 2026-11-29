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

## 代班阅卷（在已验签值班数据之上）

`duty_tape.warrant` / `delegation` / `reading_room` / `service` 在原有值班磁带之上实现“临时代班人员开阅卷权”。它**复用同一套受托封条器**，但把“谁替谁、在哪个岗位、哪个班次、能办哪些事项、按哪一页版”封进一张可交给另一台机器的**代班凭单**（warrant）。

### 凭单只从真值班事实签发

发行席用 `delegation.verify_delegation_against_duty` 对**已验签的值班表**核对：原值班人是否真在该岗位该班次。核对以精确 `digest` 钉住那一卷（`shift_digest`），因此换卷后即使出现同名岗位，也仍指向原先那一卷。两行都写“夜班”也不算同一岗位——岗位按 `locker_id`（如甲库 `L1`）精确匹配。把发行源里的当班人改成陶，签发直接失败；已发凭单在阅卷入口复核时也会被拒。

### 两种代办业务，服务选定“开放代办”

| 模式 | 适用 | 能交付 | 不能交付 |
|---|---|---|---|
| `open` 开放代办 | 签发时还不知道案号，林到岗后再挑 | 刚登记的 C5 清点页；按事项类别 + “最多 1 件”封顶限制后来选择 | C9（逐案审批，开放凭单永远不够，只能登记待办） |
| `case_specific` 逐案代办 | 主管事前把案号交给发行席 | 主管已填 C9 的案号并签字的那一案 | 未列入白名单的当天临时 C5（只登记待办） |

`duty_tape/service.py` 把**开放代办**做成实际可运行的服务，受理这两笔单：有权案件交付，另一笔留下当事人可查回的欠件依据（`pending`）。

### 阅卷室有自己的一套事实

每间阅卷室拥有独立的案号、所属岗位、可查事项、本地入场记录（`rooms/<room_id>/cases.json` 与 `access.jsonl`）。`ReadingRoom.intake` 依次拒绝/挂起：

- 未知案号、错误代班人、未入场（`pending: awaiting_entry`）；
- 发行席无法确认原值班人（`rejected: duty_not_verified`）；
- 岗位不符——同一房间把 C4 登记成另一岗位的清点页也要挡住（`post_mismatch/current_post_mismatch`）；
- 事项类别越界——“能代办危品清点”不会变成“能读整套危品事故卷”；
- C9 未逐案审批（`pending: needs_custodian_approval`）；
- 超过“一案/一件”上限（`item_cap_reached`）。

接受、拒绝、待补全部写入该室**独立哈希链账本**，机器重开后当事人与主管可按同一张凭单、同一案号、同一页版查回判断与欠件依据。

### 明确页版与被改归的旧页

凭单可钉住“一个明确页版”（`page_pins`，含 `case_id/version/digest`）。选择的设计是：**已经承诺的历史页仍可在其所在的外室兑现，后续内容不随之开放**。

- 每页版本记录其生成时的岗位 `post_at_creation`；改归只移动案件的“当前岗位”，旧页字节原样留在外室。
- 无先前授权时，只有“当前版本 + 当前岗位 + 凭单岗位”三者一致的页才可披露；仅凭案号、同名岗位或“发过”二字都取不到旧页。
- 若该室此前**已实际授权**过该确切页版，则改归后仍可续取那一页（已承诺事实），但新岗位的 v2 等后续内容一律不再披露。
- 入场回执迟到算 `pending`（可再来），最终未打开也只留下 `awaiting_entry` 的待办痕迹。
- 撤销/失效时点由凭单 `valid_from/valid_until` 强制；账本事件是不可回滚的追加事实。

### 运行

```bash
python3 delegation_demo.py            # 全流程叙事演示
python3 -m unittest discover -s tests -v

# 服务（开放代办），所有状态在磁盘：
python3 -m duty_tape.service --root /tmp/del issue-batch \
  --batch B-2026-11-29 \
  --contacts examples/delegation/contacts.csv \
  --lockers  examples/delegation/lockers.csv \
  --duty     examples/delegation/duty.csv
python3 -m duty_tape.service --root /tmp/del issue-warrant \
  --duty-digest sha256:... --post L1 --shift night \
  --original p-guan --delegate p-lin \
  --item-class count_page --item-class approval_required \
  --allow-custodian-approval --warrant-id W-1 \
  --valid-from 2026-11-29T18:00:00+00:00 --valid-until 2026-11-30T06:00:00+00:00
python3 -m duty_tape.service --root /tmp/del register-case \
  --room L1 --case C5 --post L1 --item-class count_page --page-text 'C5 count page'
python3 -m duty_tape.service --root /tmp/del entry --room L1 --person-id p-lin
python3 -m duty_tape.service --root /tmp/del intake --room L1 \
  --warrant W-1 --person-id p-lin --case C5 --current
python3 -m duty_tape.service --root /tmp/del pending --room L1
```

整套流程只使用题内合成身份与公开测试封条器，不连接任何外部身份服务（新模块中无 `socket/requests/http/urllib/subprocess` 依赖）。
