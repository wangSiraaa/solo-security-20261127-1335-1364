# 馆内终端双槽更新控制器（模拟）

这是一个零第三方依赖的 Python 3 本地控制器，用来演示虚构馆内终端的：

- A/B 双启动槽；
- 第六代更新包、批准 SHA-256 摘要、代次和配套组件清单核对；
- 写槽、一次性试启切换、模拟自检、签名回执和失败恢复；
- 单调上升的“最低可启动代次”；
- 掉电后从原子写入的持久 JSON / JSONL 日志继续；
- 按机器号解释最后到底启动了第五代、第六代，还是已停用；
- 三个逻辑班次后的第五代统一停用；
- 同一起点的“一直健康”和“首次成功后又失败”回放。
- 退休维护员旧签单的承认（任职范围 × 真实开机 × 现场受理）、阅档室按持单委托
  与已兑记录交付，以及上门见证/受控阅验两种互斥档案服务的建模。

## 先给结论：什么时候可以烧掉回旧版的桥？

**最稳妥的时机**是：

1. 实际字节逐文件符合发布方批准的摘要，且配套组件清单和整套摘要也一致；
2. 目标机已有匹配本机、本槽、本套字节的有效签名回执；
3. 建议至少再见到一次新班点的连续自检合格（即每台至少第二次合格回执）；
4. 最近一次自检不是失败，第五代回退槽仍完好，并且维护员已查看该机失败记录和剩余班次；
5. 这时再执行不可逆的 `commit`，把最低可启动代次从 `5` 提高到 `6`。

控制器也允许维护员在只有第一次合格回执时提前烧桥，但必须显式给
`--accept-early-risk --reason ...`，把资料室要求、剩余班次和风险判断记入审计。
如果提前烧桥后下一次自检失败，`min_boot_generation=6` 会拒绝第五代，机器无法原地回退。

已经实际生成的三机记录在：

- [`records/summary.md`](records/summary.md)：三种回放的结论表；
- [`records/acceptance-demo.md`](records/acceptance-demo.md)：正确切换、篡改组件中止、试启失败不接班、掉电续跑；
- [`records/replay-healthy.md`](records/replay-healthy.md)：以后一直健康；
- [`records/replay-flaky-wait.md`](records/replay-flaky-wait.md)：首次成功后失败，但暂不提前烧桥；
- [`records/whatif-flaky-burn-early.md`](records/whatif-flaky-burn-early.md)：同样失败未来中首次成功后立即烧桥的反事实。
- [`records/archive-demo.md`](records/archive-demo.md)：旧签单承认、阅档室交付、两种档案服务与 A/B 共同接下正单的实际执行记录。

## 一键运行

```bash
./scripts/demo.sh
```

它会：

1. 重新生成示例第六代包和批准摘要；
2. 运行全部单元测试；
3. 实际执行验收脚本并改写 `records/acceptance-demo.md`；
4. 用三台模拟机重放两种未来和一个提前烧桥反事实；
5. 生成 `records/summary.md`；
6. 实际执行旧签单承认与阅档室交付演示并改写 `records/archive-demo.md`。

只跑测试：

```bash
PYTHONPATH=. python3 -m unittest discover -s tests -v
```

## 常用入口

可以设置状态目录，避免每条命令重复 `--state-dir`：

```bash
export MUSEUM_STATE_DIR=/tmp/museum-lab
python3 scripts/build_package.py
python3 -m museum_update init --force
python3 -m museum_update status
```

也可以使用根目录包装脚本 `./mu`。若不设置环境变量，默认状态目录是 `./state`；
下文为了明确仍写出 `--state-dir`。注意全局参数要放在子命令前面：

```bash
python3 -m museum_update --state-dir /tmp/museum-lab status
```

### 1. 可改输入的安装入口

安装单是普通 JSON，例如 [`orders/M2-gen6.json`](orders/M2-gen6.json)：

```json
{
  "order_id": "TICKET-M2-G6-001",
  "package_order_id": "ORD-G6-001",
  "machine": "M2",
  "package": "packages/gen6",
  "target_slot": "b"
}
```

执行：

```bash
python3 -m museum_update --state-dir /tmp/museum-lab install orders/M2-gen6.json
```

顺序固定为：

1. 核对 `approval.json`、`manifest.json`、实际字节和配套组件；
2. 持久化安装单；
3. 写非现役 `b` 槽并复核摘要；
4. 把 `b` 设为一次性试启槽；
5. 等待 `boot` 回执。

**写完文件或完成切换都不算接班。** 只有试启自检 `pass` 后，第六代才成为现役系统；
此时仍未烧桥，后续失败还可回退。

### 2. 可改输入的开机入口

直接用参数：

```bash
python3 -m museum_update --state-dir /tmp/museum-lab boot M2 --result pass \
  --note "第二次班点自检"
python3 -m museum_update --state-dir /tmp/museum-lab boot M2 --result fail \
  --note "外设探针失败"
```

也可以修改 JSON 请求，例如 [`inputs/boot-m3.example.json`](inputs/boot-m3.example.json)：

```bash
python3 -m museum_update --state-dir /tmp/museum-lab \
  boot --input inputs/boot-m3.example.json
```

模拟设备会用每机持久保存的模拟设备密钥签发 HMAC 回执。也可用
`--receipt receipt.json` 提交外部回执；机器号、序列号、槽位、代次、整套摘要或签名
不匹配都会被拒绝。

失败时：

- 若 `min_boot_generation` 仍允许第五代、`a` 槽完好、且未到第 3 班停用点：
  自动切回 `a` 槽第五代并做恢复自检；
- 若已经烧桥，或已到第 3 班停用点：第五代启动会被策略拒绝，机器登记为停用待修。

### 3. 查机器和班次记录

```bash
# 三机总览
python3 -m museum_update --state-dir /tmp/museum-lab status

# 按机器号解释最终启动了什么（show / explain / records 是同一命令）
python3 -m museum_update --state-dir /tmp/museum-lab show M1
python3 -m museum_update --state-dir /tmp/museum-lab explain M2

# 全部班次记录，或只看一台
python3 -m museum_update --state-dir /tmp/museum-lab shifts
python3 -m museum_update --state-dir /tmp/museum-lab shifts M3

# 机器可读 JSON
python3 -m museum_update --state-dir /tmp/museum-lab shifts M3 --json
python3 -m museum_update --state-dir /tmp/museum-lab show M3 --json

# 全部 Markdown 报告
python3 -m museum_update --state-dir /tmp/museum-lab report > machine-records.md
```

### 4. 班次、停用点和不可逆承诺

```bash
python3 -m museum_update --state-dir /tmp/museum-lab advance-shift --by 1

# 建议策略：已有两次连续合格回执
python3 -m museum_update --state-dir /tmp/museum-lab commit M1 \
  --by maintainer-zhou \
  --reason "两张连续合格真机回执"

# 维护员显式选择提前承诺
python3 -m museum_update --state-dir /tmp/museum-lab commit M1 \
  --accept-early-risk \
  --by maintainer-zhao \
  --reason "资料室要求尽早终止第五代能力"

# 第 3 班后处理旧代次和滞留试装
python3 -m museum_update --state-dir /tmp/museum-lab reconcile
```

`commit` 会单调提高 `min_boot_generation`，没有提供任何降低它的命令。
到第 3 班后，第五代的普通开机请求会返回退出码 `3` 并记录 `boot_blocked`。
如果第六代获准、现役且最近自检合格，`reconcile` 会代维护员作出班点承诺，
避免“获准且能启动的新系统一直停在试装”。

### 5. 旧合同现场操作

第五代仍可运行时，现场操作按 `field-ops-v5` 登记：

```bash
python3 -m museum_update --state-dir /tmp/museum-lab operate M2 \
  --operation "read-archive-card CARD-1042" \
  --by staff-lin
```

机器已停用、最近开机失败/被阻止，或当前代次已被班点策略禁止时，操作会被拒绝。

## 掉电恢复

状态在每个关键阶段后原子写入：

```text
<state-dir>/controller-state.json
<state-dir>/journal.jsonl
<state-dir>/slots/<MACHINE>/<slot>/...
```

安装单阶段为 `verified -> written -> switched -> awaiting_boot`。可以故意在写槽后制造掉电：

```bash
python3 -m museum_update --state-dir /tmp/museum-power init --force
python3 -m museum_update --state-dir /tmp/museum-power \
  install orders/M2-gen6.json --power-loss-after written
# 退出码 42 是模拟掉电；此时安装单已持久化为 written

python3 -m museum_update --state-dir /tmp/museum-power resume M2
python3 -m museum_update --state-dir /tmp/museum-power boot M2 --result pass
```

真实实现中 `--power-loss-after` 是测试注入点；普通命令每次转换后也都落盘，
因此进程意外退出后同样可用 `resume` 接续。

## 旧签单：退休维护员的单还兑现不兑现？

维护员退休后，馆方凭什么继续兑现其任内的旧签单？答案不是"纸上有甲的名字"，
而是三组可以独立复核的事实。相关命令见 `records/archive-demo.md` 的实际输出。

### 承认：任职范围 × 真实开机 × 现场受理

一张旧单要成为"当时已受理"，必须同时满足：

1. **真实开机**：签发班点及之前，该终端真有该代次的签名开机回执。
   写槽、切换、纸面记录都不等于那一班真的开着。
2. **现场受理**：该读档操作有当场受理记录（`operate` 登记的 `field-ops-v5`
   现场操作，或 `counter-add` 在柜台补登的受理记录）。
3. **任职范围**：按**当前生效**的工作范围（操作类型、档案号段、机器、代次、
   班点上限）复核。范围可以事后收窄，收窄后原先的承认会重新计算。

结论分三种：

| 结论 | 代码 | 含义 |
| --- | --- | --- |
| 当时已受理 | `accepted_at_time` | 三组事实齐备且都在范围内 |
| 材料欠证 | `material_insufficient` | 缺真实开机、缺受理记录，或授权事实因原档清理而不可查 |
| 根本越权 | `ultra_vires` | 签发在退休日当天或之后、入职前、当前范围外，或在第六代新台重发同内容 |

原纸上的签名（`claimed_signer`）只作记录，`signature_is_proof` 恒为 `false`。

```bash
python3 -m museum_update maintainer-add --employee E-JIA --name 甲 \
  --hired-shift 0 --retired-shift 3 --scope inputs/archive-scope-full.json
python3 -m museum_update order-add OLD-A --maintainer E-JIA --machine M2 \
  --shift 1 --generation 5 --operation read-archive-card --card CARD-1042
python3 -m museum_update recognize OLD-A
```

甲在第六代新台重发的同内容单据用 `--origin new_terminal_resend`，一律判为越权；
退休日当天（`--shift` 等于 `retired_shift`）签的单同样越权。

用实际柜台补一笔当时受理记录，可把"材料欠证"补齐为"当时已受理"：

```bash
python3 -m museum_update counter-add CR-1 --machine M2 --shift 1 \
  --operation read-archive-card --card CARD-1088 --operator counter-desk
python3 -m museum_update recognize OLD-LOST
```

### 交付：承认合法 ≠ 能交件

阅档室按自己的**持单委托**和**已兑记录**办理实际交付。交件要求：旧单被承认为
合法、有仍有效的持单委托、且从未兑过。

```bash
python3 -m museum_update delegation-issue DG-A --order-id OLD-A --party P-A
python3 -m museum_update deliver OLD-A --by clerk-lin     # 兑一次
python3 -m museum_update order-query OLD-A                # 查受理依据/出件人/是否已兑
```

要停掉一张合法旧单的交付，只撤现任阅档室的当事人委托即可，窗口不再交件，而旧单
的合法性记录保持不变：

```bash
python3 -m museum_update delegation-revoke DG-B --reason "撤现任阅档室当事人委托"
```

为交接出具承认凭证（只承载可复核事实，供接班查回）：

```bash
python3 -m museum_update credential-issue OLD-LOST --by archive
python3 -m museum_update receipt-query REC-OLD-LOST
```

### 两种只能租一家的档案服务

- **上门见证**（`witness`）：退休日前逐单把当时的授权和签发事实迁入新名录，
  旧验核档随换班清理。未露面的纸单日后不能凭已清理档案补验。
- **受控阅验**（`controlled`）：在原档留存期限内，凭完整原档判定晚来的单，
  查清签发时人的权限。

馆里只能租一家，临时租约只有一套设备。库房不能既受永久清除约、又把同一原档留到
任意持单者归来；即时清理时也不得保留旧档册作后备；拆抄出去的散页不能核出当年授权。

```bash
python3 -m museum_update service-select witness --holder vendor-W
python3 -m museum_update witness-book --holder A --for-shift 3
python3 -m museum_update witness-migrate OLD-A OLD-LOST --by A
python3 -m museum_update witness-cleanup --permit-retention-until 5 --by A
```

`--immediate --retain-backup` 会被拒绝（一套设备不能既即时清理又留后备）。

### A、B 同组：两方案共同接得下的一张正单

A 已在退休日预约见证，要求当天整体交还与清理；B 在外地不能登记，只能明示同意在
受控场限期核验。A 所清理的是保存两份旧操作的同一个带原签的完整档册；B 未事先
登记，拆抄单页不能核出 B 的当年授权。**在有人见证且许可留档**的前提下，见证把 A
一类已登记授权留进新名录，许可留档让完整原档保留到留存期限，于是 B 一类晚来的单
也能被共同接下：

```bash
python3 -m museum_update common-accept OLD-B
# 缺见证或缺留档，同一张单就接不下：
python3 -m museum_update common-accept OLD-B --no-retention   # 退出码 2
```


## 手动复现三项首要验收

```bash
# 正确包
python3 -m museum_update verify packages/gen6

# 篡改一个配套组件
cp packages/gen6/files/components/reader.pack /tmp/reader.pack.bak
printf '\nUNAPPROVED\n' >> packages/gen6/files/components/reader.pack
python3 -m museum_update verify packages/gen6     # 非零退出
python3 -m museum_update install orders/M3-gen6.json  # 在写槽/切换前停止

# 恢复
cp /tmp/reader.pack.bak packages/gen6/files/components/reader.pack
python3 -m museum_update verify packages/gen6

# 材料合格，但只让试启失败
python3 -m museum_update install orders/M3-gen6.json
python3 -m museum_update boot M3 --result fail --note "injected failure"
python3 -m museum_update show M3
```

完整实际输出见 `records/acceptance-demo.md`。

## 发布包结构

```text
packages/gen6/
├── approval.json    # 发布方批准的 manifest/文件/组件/整套摘要
├── manifest.json    # 代次、单号、组件清单、文件摘要
└── files/
    ├── system/
    └── components/
```

可用下面的命令重新生成示例小文件和摘要：

```bash
python3 scripts/build_package.py
```

修改任意字节但不更新 `approval.json`，控制器都会以摘要不符拒绝。

## 边界说明

这里的 HMAC、设备密钥和“自检”都是本地模拟，用来把状态机和审计记录做完整；
它不是真实安全启动、TPM 或硬件 A/B 实现。真实系统还需要硬件信任根、
签名链、防回滚计数器和经过认证的自检结果。
