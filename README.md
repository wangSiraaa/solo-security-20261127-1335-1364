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

## 一键运行

```bash
./scripts/demo.sh
```

它会：

1. 重新生成示例第六代包和批准摘要；
2. 运行 8 个单元测试；
3. 实际执行验收脚本并改写 `records/acceptance-demo.md`；
4. 用三台模拟机重放两种未来和一个提前烧桥反事实；
5. 生成 `records/summary.md`。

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

## 跨馆运送见证：字节正确不等于实物符合收货约定

控制器的摘要核验只能证明**内容没变**。更新材料隔夜送到另一馆、沿途还有只具备
整箱交接能力的接驳站时，一袋在某一程失去保护见证，即使 SHA-256 全部不变，也不能
再按收货约定直接领用。`museum_update/transport.py` 与 `museum_update/receiving.py`
把这条业务做成可持久化、可查询的本地模拟，安装流程通过“放行单”闸门强制接入：
安装单带 `release_note` 时，必须先通过值班库的运送见证/库位/合同检查，才允许写槽。

### 两种交运件与一条硬规则

- **整箱共同责任封交件（box_joint_seal）**：全箱一条封交见证链，整箱接驳站无需理解
  内袋；但任一程整箱见证缺失即**全箱所有袋**失去直接领用承诺，只能封存待验。
- **分袋封运链（per_bag_chain）**：每袋一条独立见证链，只承认**每一程都能登记分袋**
  的路线（含整箱接驳站的路线在发运时直接被拒）；某袋失证只封存该袋，完好子集可独立接收。
- **只有一套封装见证设备能上车**：车辆与设备一对一绑定，设备不能同时服务两趟在途件；
  每个见证事件都由该设备 HMAC 签名，撤见证 = 该程没有签名事件，而不是摘要变化。

### 值班库规则

- 夜到件必须经过的**唯一待验库位**被其他单占用时，实物按库房规则封存待验
  （`blocked_pending_location`），不能假定直接签收；库位释放后重新收取，完好袋才入场。
- 合同先取得**候选回单**（合法但不锁底盘）；组合只能在到货席凭完好见证与实际批准的
  装配规则**指定**给一家，底盘在指定时才锁定。
- 试启在签收前失败 → 释放预留，底盘未消耗、可改派；实际装机+试启合格后 `signoff`
  签收，袋转为 `consumed`。**已签收合同禁止作废**，不可能靠抹合同让已用底盘供第二方再领。
- 整箱封交若在封运时就指定了合同，另一馆后来审验再干净也无权拆走箱内底盘。
- `waybill` 汇总运输与值班库两侧追加事件，货主可查到每一袋的最终处置。

### 常用货运命令

```bash
# 发运侧：车辆/唯一设备、接驳站能力、路线、封交件
python3 -m museum_update freight-init --freight-dir state/freight --force
python3 -m museum_update register-vehicle --freight-dir state/freight --vehicle V1 --device D1
python3 -m museum_update register-station --freight-dir state/freight --station J1 --capability box
python3 -m museum_update register-route  --freight-dir state/freight --route R1 --stations J1,J2
python3 -m museum_update ship --freight-dir state/freight --config <consignment.json>
python3 -m museum_update handoff --freight-dir state/freight --consignment CN-1
# 故障注入：在一次合法交接撤见证（摘要不变，可装机范围改变）
python3 -m museum_update handoff --freight-dir state/freight --consignment CN-1 \
    --withdraw-scope box --reason "撤下整箱见证"
python3 -m museum_update arrive   --freight-dir state/freight --consignment CN-1
python3 -m museum_update evaluate --freight-dir state/freight --consignment CN-1

# 值班库：待验库位、装配规则、收货封存、合同候选/指定/签收、盘点与运单
python3 -m museum_update register-location --freight-dir state/freight --location Q-NIGHT
python3 -m museum_update occupy-location   --freight-dir state/freight --location Q-NIGHT --reference OTHER-7
python3 -m museum_update register-rule --freight-dir state/freight --rule RULE-MAIN \
    --machine M2 --roles chassis,main_only
python3 -m museum_update receive --freight-dir state/freight --consignment CN-1 --location Q-NIGHT
python3 -m museum_update book-contract --freight-dir state/freight --contract K1 \
    --customer C1 --machine M2 --rule RULE-MAIN --roles chassis,main_only
python3 -m museum_update designate --freight-dir state/freight --contract K1 \
    --consignment CN-1 --bags BAG-CHASSIS,BAG-MAIN
python3 -m museum_update make-release-note --freight-dir state/freight \
    --config <rn.json> --output orders/release.json
# 安装单 JSON 内增加 release_note 字段后，真实 install 即受见证闸门约束
python3 -m museum_update install --state-dir state/ctl orders/order-with-release.json
python3 -m museum_update boot --state-dir state/ctl M2 --result pass
python3 -m museum_update signoff --freight-dir state/freight --release-note RN-1
python3 -m museum_update inventory --freight-dir state/freight
python3 -m museum_update waybill   --freight-dir state/freight --consignment CN-1
```

端到端实跑（两趟业务、全部封存/改派/签收/盘点结论）由
`scripts/transport_witness_demo.py` 生成，记录在
[`records/transport-witness-demo.md`](records/transport-witness-demo.md)；
对应单元测试在 `tests/test_transport.py`（16 个）。批准包与实物袋由
`scripts/build_freight_packages.py` 生成到 `packages/gen6-{main,standby,spareslot}`
与 `staging/`（运行产物，已 gitignore）。
