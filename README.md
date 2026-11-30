# fwstack — 完全离线的固件栈检查与装板工具

纯 Python 标准库实现，无任何外部依赖、无网络访问。装板员拿到的是一份可在本地
解释器回放的 JSON 配置；未获保证的程序/板卡组合会被明确指出具体缺口，且无法交付。

## 它解决什么问题

一份采样固件包含：

- **普通调用**：每个函数有独立栈帧 `frame`（字节）和自身执行时间 `work`（微秒）；
- **两种互斥运行模式**：模式专用函数只能从本模式入口到达；
- **高低两级中断**：只在 `region` 标记区间或 `irq on` 之后开放，高级可打断低级
  形成嵌套，调用者被打断时原帧保留；
- 板卡列出 **RAM 总量、保留区、采样周期、两级最晚响应时间**。

工具回答：**这份固件能安全装进哪块小板？用哪种栈接法？响应时间还兑不兑现？**

## 两种栈接法（模拟板都支持，配置里二选一）

| 接法 | 峰值构成 | 等待 | 内存代价 |
|---|---|---|---|
| `shared` 共享栈 | 最深前台帧 + 嵌套中断链 | 中断可在可证明的短封闭区间内被推迟 | 只需一段连续栈 |
| `isolated` 隔离栈 | 前台栈与中断栈分区，各自独立峰值 | 中断少等待，嵌套返回走独立栈 | 从固定内存切两个区，受保留区碎片约束 |

内存放置采用穷举搜索（栈区数 ≤ 2），能区分两种失败：
**总容量不足** 与 **总量够但被保留区切成碎片、没有足够大的连续块**。

## 静态分析给出的承诺

- 每个模式的前台栈峰值、前台执行时间、最长封闭区间 `W_L`；
- 每级中断处理峰值、高打断低的嵌套峰值、处理时间 `C_L`；
- 最坏响应上界：
  `R_L = W_L + Σ(更高优先级到达数 × 其处理时间) + C_L`
  （低级要计入高级在本周期内的全部到达，嵌套中断据此计入）；
- 每周期最少占用 ≤ 采样周期；
- 两种栈接法各自需要的总栈量与在空闲块中的具体放置地址。

静态峰值是**安全上界**；本地回放给出某条具体事件列的实测峰值，实测永远不超过上界。

## 目录

```
fwstack/            库代码（model/parser/analyzer/deliver/interpreter/handover/cli）
examples/
  programs/         三份固件描述：基线 / 仅移动开放点的推迟版 / 宽区间版
  boards/           板卡描述：NANO、NANO_P（外设预留）、NANO_F（纯碎片）、MID（紧响应）、
                    HANDOVER（容纳交班冻结区）、LOOSE（宽松响应，对照收尾越界）
  events_baseline.json  短事件列
  events_handover.json  交班验收事件列
  demo.py           三幕端到端演示
tests/              单元测试（含 11 个交班用例）
```

## 快速上手

```bash
# 静态分析（不绑板卡也可，只算栈与响应）
python3 -m fwstack.cli analyze examples/programs/sampler.fw \
    examples/boards/boards.fwboard:NANO

# 交付可回放配置（二选一栈接法）；有缺口时退出码 2 且不写文件
python3 -m fwstack.cli deliver examples/programs/sampler.fw \
    examples/boards/boards.fwboard:NANO --stack-model shared --out build/cfg.json

# 校验指纹：程序或板卡源文件一旦改动（含只移动开放中断点），旧配置立即失效
python3 -m fwstack.cli check build/cfg.json

# 本地解释器回放短事件列，取回采样记录
python3 -m fwstack.cli replay build/cfg.json examples/events_baseline.json --mode SAMPLE

# 一键三幕演示
python3 examples/demo.py

# 测试
python3 -m unittest discover -s tests
```

## 运行时交班（巡视 -> 抄录的模式切换）

报警仍在执行时能否切到抄录模式，不能只看模式名。`handover` 子命令先给出**静态交班
交付件**（边界、留存资源、在途事件归属依据），值班端再凭它核对本机当下的帧、剩余
时间与接班人模式许可，按真正跑出的结果办理。

- **允许切换的边界**：仅当无活动 high/low 中断、旧班前台已回到入口边界时切换才生效。
  低级中断保留调用者帧、又被高级中断暂停形成的嵌套状态在边界之外，此刻请求只能登记。
- **留存资源（两种收尾策略）**：
  - `drain` 排空旧班：旧班在途嵌套完全退栈、前台回边界后才开门；开门前先到的抄录
    请求被收存，开门后才受理。只需留存新班自身前台峰值。
  - `early` 先上抄录班：旧班调用帧连同嵌套中断链整链**冻结**在独立旧帧区，新班在另
    一段栈上先接新事件（可早办），物理上不得触碰冻结区；恢复旧链后归属仍是旧班。
    留存 = 旧班最深前台 + 嵌套中断链 + 新班前台（HANDOVER 板放得下，NANO 放不下）。
- **归属规则**：事件按“被受理（进入处理函数）时的在岗模式”记账，切换不改写已受理
  事件的归属；两级处理函数不属任何模式，归属取自被中断的前台上下文。两班对同一组
  事件各持一份可查留件（manifest）。
- **两道拦截**：
  1. 只移一个开放点 → 程序指纹失配，旧交付件立即失效，交班被拒（退出码 3）；
  2. 同源材料下若在途嵌套收尾实测超过显式给出的收尾承诺，判“超出切换交付件的承诺”；
  3. 接班人只获巡视（SAMPLE）许可时，到 CALIB 的抄录交付直接停止。

```bash
# 先交付一块能容纳冻结区的板卡配置
python3 -m fwstack.cli deliver examples/programs/sampler.fw \
    examples/boards/boards.fwboard:HANDOVER --stack-model shared --out build/handover.json

# 只看静态交班交付件（边界/留存/归属/许可）
python3 -m fwstack.cli handover build/handover.json \
    --from-mode SAMPLE --to-mode CALIB

# 带事件列实际回放交班：drain 排空旧班 / early 先上抄录班
python3 -m fwstack.cli handover build/handover.json examples/events_handover.json \
    --from-mode SAMPLE --to-mode CALIB --policy drain  --request-at 1600 --plan
python3 -m fwstack.cli handover build/handover.json examples/events_handover.json \
    --from-mode SAMPLE --to-mode CALIB --policy early  --request-at 1600 --plan

# 接班人只获巡视权限：抄录交付停止（退出码 3）
python3 -m fwstack.cli handover build/handover.json examples/events_handover.json \
    --from-mode SAMPLE --to-mode CALIB --license SAMPLE --plan
```

## 三幕演示对应关系

1. **正常入口装入并回放**：基线固件在 NANO 上两种接法都达标，交付共享栈配置，
   提交短事件列，取回每个事件的到达/启动/完成/延迟/响应与实测栈峰值。
2. **只移动开放中断点**：`sampler_late.fw` 的函数帧与 `work` 全部不变，仅把开放
   区间后移。旧配置指纹失配、回放被拒；重算后栈峰值不变，但封闭区间 950→1440us，
   high 最坏响应 1640us 超过 1400us，该组合被标记响应违约并禁止交付。
3. **恢复程序、仅给新外设留内存**：同一固件放到 NANO_P，响应承诺不变；共享栈仍
   放得下，隔离栈因保留区碎片放不下，缺口精确到栈区与空闲块尺寸。NANO_F 进一步
   演示“空闲总量够却纯因碎片失败”。

## 描述文件文法（节选）

```
program 名称 {
    mode 名称 entry 入口 ;
    irq high|low handler 函数 arrivals N per_period ;
    func 名称(frame N bytes, work N us) [: mode 名称] {
        call 函数 ;
        irq on|off high|low|all ;
        region 名称 open high, low { ... }
    }
}

board 名称 {
    ram N bytes ;
    reserve 名称 [起, 止) ;
    period N us ;
    deadline high|low N us ;
}
```

中断处理函数不能被前台直接 `call`（只能由硬件进入），也不能限定模式；
保留区重叠或越界、模式专用函数不可达等都会在解析期报错。
