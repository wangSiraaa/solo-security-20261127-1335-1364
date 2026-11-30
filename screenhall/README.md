# screenhall — 受保护显示寄存区的优先级反转教学分析台

纯 Python 标准库、全程离线，是 `fwstack` 的姊妹教具，**不改原固件一行代码**。
它回答一个经典问题：低级抄表员已经借走屏口上的受保护显示寄存区，一条高级急报
为什么会被一个根本不用该区的中级抄印一直挡在外面，以及怎样的占区合同才能兑现。

## 隐喻与术语对照

| 题目用语 | 实时调度术语 |
|---|---|
| 屏口（同一时刻只交一个持证作业） | 单处理器 CPU |
| 受保护的显示寄存区 / 显示位 | 互斥锁保护的共享资源，带地址区间 |
| 低级抄表员（持区完成两道工序） | 低优先级任务，临界区前后两段 |
| 高级急报（恰要从同处读） | 高优先级任务，请求同一资源被阻塞 |
| 中级抄印（不用该区却抢在前面） | 中优先级任务，造成无界优先级反转 |
| 拿区即按保护等级运行 | 优先级天花板协议 PCP |
| 按真正等待的急报临时提级 | 优先级继承协议 PIP |
| 正式页 | 任务真正渲染完成后才写出的输出 |
| 分析台 / 值守台 | 静态阻塞与可调度性核定 / 开机前核验与许可 |

## 为什么“把急报排第一”仍不能保证它完成

急报优先级再高，也要先拿到被低作业锁住的显示位才能读。无保护（naive）下：

1. 低作业 L 先入区，锁住显示位；
2. 中级 M 到达，凭更高本征级抢占 L（M 不用该区，照抢屏口）；
3. 高级 H 到达，抢到 CPU 后请求同一显示位，被仍持锁的 L 挡住；
4. L 想还锁却又排不赢 M，H 的完成时间被 M 的执行量无界推迟。

`examples/hall/three_job.json` 实测：naive 下 H 入区等待 5 拍、错过截止；
PIP 与 PCP 下 H 都在截止拍真正渲示，L 两道工序完整，M 也在自己规定时间完工。

## 两种可交付的占区合同（naive 不可交付）

- **PIP 优先级继承**：持有人平时按本征级运行，只有当**确有合格高等级请求真的在等**
  时才临时提级；等待者放弃、显示位归还、嵌套返回时按依赖图恢复原序。无高级等待者
  的开窗里不会产生高级提级。
- **PCP 优先级天花板**：每片显示位静态核定天花板（持证任务中的最高级），任务拿区
  即升到天花板，并做系统天花板准入检查；归还后随系统天花板下降自动恢复，天然防死锁。
- **naive 无保护**：合同报告明确标为不可交付——它给不出急报完成时间的上界。

阻塞只在**真实工序与开放点**计入：任务占区时刻按“自身已执行拍数”描述，阻塞期间
`executed` 不推进，因此抄到一半的数据不会被当成正式页。静态分析给出阻塞项
`B_i`（低等级持有的、天花板不低于 i 的最长临界区）与响应时间上界
`R_i = C_i + B_i + 高等级干扰`。

## 拒排条件：占区工序越过急报截止

`examples/hall/overrun.json` 把低作业的持锁段拉长到急报截止之后才释放。分析台判定
响应违约且“按同一条件不能排课”，三种合同回放都救不回急报。此时**原固件照旧，仅将
该课室从当前显示许可中除名，且不写正式页**（只落一份 `admitted=false` 的除名记录）。

## 目录与命令

```
screenhall/            库代码（model/loader/scheduler/analyzer/guard/cli）
examples/hall/         四间教室：三作业 / 延堂拒排 / 嵌套 / 无高级等待者
examples/hall_demo.py  三幕端到端演示
tests/test_screenhall.py  16 个单元测试
```

```bash
# 静态核定阻塞项、响应上界、三种合同与拒排条件（有缺口退出码 2）
python3 -m screenhall.cli analyze examples/hall/three_job.json

# 逐拍节拍，观察提级/阻塞/归还/恢复
python3 -m screenhall.cli trace examples/hall/three_job.json --protocol pip

# 值守台核验（屏口/读件人/预留内存/显示许可）后开机，签发许可与正式页
python3 -m screenhall.cli run examples/hall/three_job.json --protocol pip \
    --reserve 0x500:0x520 --license build/hall/license.json --page build/hall/page.json

# 演示与测试
python3 examples/hall_demo.py
python3 -m unittest discover -s tests
```

## 课室描述格式

```json
{
  "hall": "名称", "horizon": 开窗拍数,
  "regions": [{"name": "DISP", "start": "0x400", "size": 32,
               "users": ["urgent", "meter"]}],
  "jobs": [{"name": "L", "level": "meter", "release": 0, "deadline": 25,
            "compute": 8,
            "ops": [{"at": 1, "region": "DISP", "hold": 3}]}]
}
```

- `level`：`urgent`/`stamp`/`meter`（高/中/低）；
- `ops[].at` 是相对任务自身已执行拍数的加锁点，`hold` 是持锁拍数，
  不同显示区允许时间重叠以表达嵌套（按 LIFO 归还），同一把锁不得自重叠；
- 解析期即校验持证名单、占区越界、显示位重叠等，不合格描述直接拒收。
