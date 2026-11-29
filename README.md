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
- [`records/rental-happy.md`](records/rental-happy.md)：正常租用订单从写入、交机到客户可用并实收租金（含见证交机对照）；
- [`records/rental-invariants.md`](records/rental-invariants.md)：停在首启前的同一台机器、两种营业互不越界；
- [`records/rental-failure.md`](records/rental-failure.md)：真实试启失败时已验机库与首启定金都不按合格收入处理；
- [`records/rental-signoff-reassign.md`](records/rental-signoff-reassign.md)：签收改挂后原单不得划款；
- [`records/rental-swap.md`](records/rental-swap.md)：换机另开一笔并核验两处原始业务记录。

## 一键运行

```bash
./scripts/demo.sh
```

它会：

1. 重新生成示例第六代包和批准摘要；
2. 运行 8 个单元测试；
3. 实际执行验收脚本并改写 `records/acceptance-demo.md`；
4. 用三台模拟机重放两种未来和一个提前烧桥反事实；
5. 实际执行租用台演示并改写 `records/rental-*.md`；
6. 生成 `records/summary.md`。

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

## 租用台：试启封签与两种交机营业

这一层把机器的**首次试启权**和**已经验好的机器**分开，并提供两种互相冲突、
只能选一种作为正式营业的交机方式。它不改变上面的双槽、失败回退和最低代次约束，
只是把商业动作挂到真实的开机回执上。

### 关键概念

- **试启封签（trial-boot seal）**：安装席在机器**停在首次真实开机之前**签发，
  设备/租用台签名绑定 **本机 + 本序列号 + 本次安装 `install_id` + 本套
  `package_set_digest` + 代次**。它可移交（安装席 → 出租方 → 租客），
  换机或另一轮安装都不能顶替本机本轮的实测。
- **首次试启机会只花一次**：一次真实首启回执之后，机会立即被标记花掉；
  换客户、换机、回退槽都不会把它重置成“未开封”。
- **一次通过的回执不能补签成另一人亲历的首启**：回执里 `experiencer`
  由签名锁定，签收声明的经历者必须与之一致。

### 两种营业（产品选定一种）

| 模式 | 谁花掉首次试启 | 交机回单写什么 | 定金/租金 |
| --- | --- | --- | --- |
| `witnessed` 见证交机 | 出租方在客户到场**前**实际试启 | **已验好的机器**（`verified_machine`） | 实测合格才得可用机器；失败扣住租金 |
| `sealed` 完整首启交机 | 租客在自己的**接收端**开封 | **首次试启权**（`first_trial_boot_right`） | 取得本端首启回执后才把定金转为租金 |

两者互斥，不能从同一次花掉的首次机会得到两个结果：

- 验机营业可以取得本机合格回执、提前 `precommit` 已验机，但**不能再交付原封首启**；
- 首启营业可以交原封机会，但**不能出具本机成功实测证明**。

```bash
# 产品宣布正式营业模式（默认起点已是 sealed）
python3 -m museum_update rental mode witnessed --by product --reason "..."

# 安装席：在首启前签发可移交封签
python3 -m museum_update rental seal M2 --by install-desk

# 建单（sealed 需指定租客；witnessed 由出租方经历首启）
python3 -m museum_update rental order M2 --mode sealed --customer tenant-001 \
  --deposit 100 --rent 300

# 完整首启：先交原封回单，再由租客在自己接收端首启
python3 -m museum_update rental handover RL-0001
python3 -m museum_update rental boot RL-0001 --result pass --experiencer tenant-001
python3 -m museum_update rental signoff RL-0001 --signed-by tenant-001
python3 -m museum_update rental settle RL-0001     # 定金转租金并实收

# 见证交机：出租方先试启取得本机合格回执，才能交已验机
python3 -m museum_update rental boot RL-0002 --result pass --experiencer lessor-op
python3 -m museum_update rental precommit RL-0002 --by lessor-op
python3 -m museum_update rental handover RL-0002 --to guest-002
python3 -m museum_update rental signoff RL-0002 --signed-by guest-002
python3 -m museum_update rental settle RL-0002

# 可查：全链路 / 收入与在库负债 / 封签与租用单
python3 -m museum_update rental audit RL-0001
python3 -m museum_update rental revenue
python3 -m museum_update rental list

# 换机另开一笔，并核验两处原始业务记录
python3 -m museum_update rental swap RL-0001 M3
python3 -m museum_update rental verify-swap RL-0001
```

### 结算口径（不会把两种钱混在一起）

- `settle` 只在**本机合格首启回执 + 接收人独立签收**都齐备后才实收。
- 完整首启的**定金是在库负债**，直到租客本端取得首启回执才转为租金；
  它绝不会被读成“已交给客户一台合格机器”的收入。
- 真实试启失败时：验机营业的**已验机库不当合格出库**，首启客户的**定金
  不认列为收入**，租金被扣住，定金转退款待办；控制器仍按原条件回退第五代。
- **一张客户签单不能对应两次实际收款**：签收一旦改挂到别的订单，
  原单的 `settle` 会被拒绝（租用台不向原单划款）。
- 换机时原单转 `swapped_out` 并指向新单，新单记录 `replaces`；两单使用
  不同机器/封签/安装，定金只计一次。

这些边界都有单元测试（`tests/test_rental.py`）和实际执行记录
（`records/rental-*.md`），见下文“一键运行”。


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
