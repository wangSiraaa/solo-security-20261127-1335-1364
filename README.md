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

---

# 读档退馆、核库交接件与报废库销毁凭据（模拟）

第二组域在同一份本地持久状态旁新增 `reading-state.json`、`reading-journal.jsonl`、
`reading-media/`（模拟登记介质字节）和 `readings/<机>/<槽>/`（模拟设备读档槽），
回答“报废库什么时候能给客户出具销毁凭件”。

## 术语与结论口径

| 题面说法 | 模拟实现 |
| --- | --- |
| 一份源底片、馆内读档字节 | 一笔捐赠 `donation` 下的若干登记介质 `MED-xxx`，逐件有 SHA-256 摘要 |
| 甲/乙阅览室 | `libraries` 里的具名受托方，各有单调递增的 `read_epoch` |
| 第六代终端 | `machines` 里的模拟设备，可读材料放在设备读档槽 |
| 具名可断开许可 | 绑定馆+设备、带 epoch 和设备 HMAC 签名的许可；对象本身不可变 |
| 核库席交接件 | 逐槽逐组件的 `access_terminated` / `material_erased` / `pending_verification` / `still_readable` |
| 报废库销毁凭据 | `full_destruction` / `partial_destruction` 凭据，或 `custody_hold` 暂存 |

**一切结论以本地实际可访问性为准**：文件存在、摘要与底片登记一致、且许可仍有效，
才算“读得到”。许可失效但字节还在，只能出读受资格终止件；清除后复核槽内零字节，
才能出材料实际清除件。

## 安装阶段两种可读资料边界

安装单见 [`orders/reading/`](orders/reading/)，`mode` 二选一：

1. **`independent_copies`（各馆独立持副本）**：每台终端槽内真复制一份字节，
   配具名、可断开许可。馆退出时 `read_epoch` 单调加一，旧许可立即失效——
   甲还回本地终端后柜内读取当场终止，乙的离线许可不受影响。
2. **`single_readable_master`（只保一个可读原件）**：只有一台设备放原件，
   其他终端槽内零字节，凭 `shared-on-site` 许可现场连原件读取。乙仍有有效
   使用权时，共享读件无法证明甲已单独撤读；两馆都退后，可凭原件和
   `audit-boundaries` 的历次安装边界证明真实复制只有一份。

许可对象签发后不可变，撤销状态由独立的 `revocations` 登记册维护，因此旧许可上的
设备签名始终可验，而失效原因由 epoch 轮换/登记册给出——退出后再出示旧保留凭据会被拒。

## 外派机与未返回设备的承诺

- 外派机未归时，核库席**无法实地复核**，只能依历次安装边界出 `pending_verification`
  待核件并写明理由：
  - 安装边界显示**曾预装可读副本**：原件回库也不能出全销凭据，必须等归库实地清除；
  - 安装边界可证实**从未存放可读内容**：不得只凭设备仍在外就断言还存一份，
    归库后零字节复核即闭环。
- 替换启动槽/分发时，控制器只承诺“安装那一刻”的不可变边界
  （`copy_present_at_install`、`ever_installed_digests`），后续擦除不改写历史。

## 报废库凭据规则

报废库独立于核库席，只相信：① 自己库位上实际收到且摘要相符的登记介质；
② 有效捐赠保管条件（受托馆全退出、外派设备全归库、无仍可读副本）。

- 一件实送介质都没有：`custody_hold` 暂存，不签证（退出码 4）；
- 少送介质或保管条件未满足：只对实收件签 `partial_destruction`，逐件清零并复核；
- 条件齐备后补送：换发 `full_destruction` 并作废旧部分凭据；
- 全销是终态：同一申请号再请求会被凭据登记册拒绝，旧凭据不能重领材料；
- `depot-reopen` 按原申请号追到每件介质“已处理/留存”的理由。

## 命令一览

```bash
export MUSEUM_STATE_DIR=/tmp/museum-reading
python3 -m museum_update reading-init --force
python3 -m museum_update reading-install orders/reading/jia-independent.json
python3 -m museum_update reading-read M1 \
  --material archive/negative-master.dat --license LIC-0001 --library LIB-A
python3 -m museum_update library-exit LIB-A --application APP-READ-001
python3 -m museum_update machine-dispatch M2 --to 外村服务点 --application APP-READ-001
python3 -m museum_update machine-return M2 --note "外村机归库"
python3 -m museum_update reading-wipe M2 --application APP-READ-001
python3 -m museum_update audit-machine M2 --application APP-READ-001
python3 -m museum_update audit-boundaries
python3 -m museum_update audit-donation --application APP-READ-001
python3 -m museum_update depot-receive --application APP-READ-001 --media MED-001,MED-002
python3 -m museum_update depot-certify --application APP-READ-001 --with-audit
python3 -m museum_update depot-reopen --application APP-READ-001
python3 -m museum_update custody-close --application APP-READ-001
```

实际端到端回放（甲先退乙离线用、外派机未归、共享模式、旧槽恢复授权、少送介质）
由 `scripts/reading_acceptance_demo.py` 执行，输出见
[`records/reading-acceptance.md`](records/reading-acceptance.md)，
对应单元测试在 `tests/test_reading.py`。

