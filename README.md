# 受限字模导入器与本地排字幕机

这是一个**不读取系统字体、不执行包内代码**的声明式方格字模系统。虚拟画布默认
`16 × 6 = 96` 格；所有消耗都用整数记录。

## 发行与承诺边界

本实现选择 **“内容寻址的声明整包 + 新机沙箱排版”** 作为主发行方式，并在导入时额外
裁出旧机译字库：

- **导入/安装时兑现**
  - JSON、字段、ID、嵌套深度、包大小和操作数配额；
  - 所有引用都在包内，不访问系统字体或外部资源；
  - 依赖图、共享图元、循环/相互引用分析；
  - 每个字的静态展开 `work`、格数和包围盒上界；
  - 旧机整字集合 `classic_glyphs`，以及 `cut-classic` 裁出的自足包；
  - 内容哈希与准入令牌；包一改，旧令牌对当前修订立即失效。
- **排版/锁定时才可承诺**
  - 本场 `font_size`、`line_width` 和机器消耗切片；
  - 同一锁定版面中的相同条件只计算一次，结论写入 lock；
  - 新机在私有 stage 中按实际绘制消耗执行；
  - 字没画完、越界或递归，一律丢弃私有 stage，整字换成获准替代字；
  - 只有锁定结果中的 `promised_whole=true` 和顶层 `promise` 是对该场版面的承诺。

默认计量：

- 每次声明派发：`1 work`；
- 每画一个格：`1 work` 和 `1 cell_write`；
- 新机一次绘制切片：`work <= 32`、`cell_writes <= 12`；
- 旧机静态核算：`work <= 64`、`cell_writes <= 24`、墨迹不超过 `3 × 5`。

## 30 秒验收

```bash
cd /workspace

# 内置验收：导入两套包、排完整“启明学校”、自引用失效、恢复后收窄行宽
python3 -m subtitle_studio selftest

# 持久化 CLI 流程
STORE=/tmp/subtitle-acceptance
python3 -m subtitle_studio --store "$STORE" import packages/fangyuan.json
python3 -m subtitle_studio --store "$STORE" import packages/gewu.json

python3 -m subtitle_studio --store "$STORE" lock "启明学校" \
  --package fangyuan --line-width 16

LOCK_ID=lock_...   # 复制上一步输出的 lock id
python3 -m subtitle_studio --store "$STORE" canvas "$LOCK_ID"
```

`lock --format json` 会保存完整锁定结果；`canvas <lock_id> --format json`
可读回整数矩阵。锁定后的画布是快照，之后改包不会改写旧 lock。

## 验收人自己的两套包：Python API

```python
from subtitle_studio import FontStudio

studio = FontStudio(store_dir="/tmp/my-studio")
a = studio.import_path("packages/fangyuan.json")
b = studio.import_path("packages/gewu.json")

lock = studio.lock_layout(
    "启明学校",
    package_id=a["package_id"],
    font_size=5,
    line_width=16,
    mode="live",
)
canvas = studio.read_canvas(lock["lock_id"])
print(canvas.unicode_art)
print(canvas.matrix)
```

也可以直接导入自己的 dict：`studio.import_dict(my_package)`。
依赖、环和静态展开上界可用 `studio.analyze("fangyuan")` 或
`python3 -m subtitle_studio analyze fangyuan --format json` 查看。

### 自引用使旧准入失效

```python
import copy

old_admission = receipt["admission_id"]
bad = copy.deepcopy(raw_package)
bad["primitives"]["yong"].append({"op": "ref", "ref": "yong"})
new_receipt = studio.import_dict(bad)

assert "永" in new_receipt["rejected"]
try:
    studio.verify_admission(old_admission)
except Exception as exc:
    print("旧准入对当前包失效：", exc)
```

恢复原 dict 后重新导入，原内容哈希和准入结论可重新验证。

### 收窄行宽后重新作整字/替代决定

方圆包中 `永` 的条件是：

- `line_width >= 16`：7 个格的疏朗分支；
- `line_width <= 15`：13 次格写入的茂密窄行分支。

```python
wide = studio.lock_layout("永", package_id="fangyuan", line_width=16)
narrow = studio.lock_layout("永", package_id="fangyuan", line_width=15)

# 默认新机 cell_budget=12：第 13 次写入前停下，私有半个字被丢弃，
# 画布上只有完整的获准 '?'。
assert narrow["glyph_results"][0]["outcome"] == "substituted"

# 若该机切片放宽到 cell_budget=16/work_budget=40，同一窄行分支可整字提交。
whole = studio.lock_layout(
    "永", package_id="fangyuan", line_width=15,
    work_budget=40, cell_budget=16,
)
assert whole["glyph_results"][0]["outcome"] == "committed"
```

这说明排版端没有复用宽行的成功结论；每次锁定都按真实版面和实际消耗重算。

## 哪些字可承诺

```python
# 旧机：安装时静态保证所有分支的最坏上界
studio.promised_chars("fangyuan", mode="classic")

# 新机：针对本场 profile 实际沙箱试跑后承诺
studio.promised_chars(
    "fangyuan", mode="live",
    font_size=5, line_width=16,
)
```

示例包中的 `梦` 有一个仅在 `font_size >= 999` 选择的、引用十次 `bar3`
的重分支。它的静态最坏上界超过旧机政策，因此不在 classic cut；但在本场
`font_size=5` 下实际执行的是省分支，所以新机可以在排版时承诺整字。

裁出旧机译字库：

```bash
python3 -m subtitle_studio --store /tmp/sub cut-classic fangyuan /tmp/fangyuan-classic.json
python3 -m subtitle_studio --store /tmp/sub import /tmp/fangyuan-classic.json
```

## 声明式包格式

包是 UTF-8 JSON，没有 `eval`、脚本字段、插件路径或系统字体名。完整示例见
[`packages/fangyuan.json`](packages/fangyuan.json) 和
[`packages/gewu.json`](packages/gewu.json)。

```json
{
  "id": "my-pack",
  "fallback": "?",
  "glyphs": {
    "永": {"primitive": "yong", "advance": 4},
    "?": "ask"
  },
  "primitives": {
    "dot": [
      {"op": "square", "x": 1, "y": 0}
    ],
    "yong": [
      {
        "op": "branch",
        "cases": [
          {
            "when": {"line_width_lte": 15},
            "ops": [{"op": "ref", "ref": "yong_narrow"}]
          },
          {
            "otherwise": true,
            "ops": [{"op": "ref", "ref": "yong_wide"}]
          }
        ]
      }
    ]
  }
}
```

允许的图元操作只有三类：

1. **方块**
   - `{"op":"square","x":0,"y":0}`：一个格；
   - `{"op":"square","x":0,"y":0,"size":2}`：`2×2` 方块；
   - 也接受 `block/rect` 与 `"w"/"h"`。
2. **引用图元**
   - `{"op":"ref","ref":"dot","x":1,"y":2}`；
   - 同一图元被引用 N 次就会计量/绘制 N 次。
3. **条件分支**
   - 谓词可用 `font_size_gte`、`font_size_lte`、`line_width_gte`、
     `line_width_lte`；
   - 别名包括 `min_font_size`、`max_font_size`、`max_line_width`、`width` 等；
   - 条件对象是纯数据。相同规范条件在一次 lock 中只评估一次。

## 本地 JSON API（可选）

```bash
python3 -m subtitle_studio --store /tmp/sub serve --host 127.0.0.1 --port 8765
```

```bash
curl -X POST http://127.0.0.1:8765/api/packages/import \
  -H 'Content-Type: application/json' \
  --data-binary @packages/fangyuan.json

curl -X POST http://127.0.0.1:8765/api/layouts/lock \
  -H 'Content-Type: application/json' \
  -d '{"package_id":"fangyuan","text":"启明学校","line_width":16}'

curl http://127.0.0.1:8765/api/locks/<lock_id>/canvas

# 旧准入令牌是否仍对当前包修订有效；失效时返回 409
curl http://127.0.0.1:8765/api/admissions/<admission_id>/verify
```

## 测试

```bash
python3 -m unittest discover -s tests -v
```

所有测试均使用仓库内 JSON 包和内置声明式替代字；不会读取 `/usr/share/fonts`、
fontconfig 或任何系统字体。

## 值班通知牌：发牌与读牌

隔离演练期间，值班屏只露出一小块灯板，接收席没有排版员提交的字串，只能凭
“实读格 + 已知坏格 + 当天牌谱”恢复完整指令。本服务（`CardDesk` +
`ChannelController`）在既有排版/准入之上再加一层**发牌、读牌、门控**。

### 三方各自的本地资料

- **发布席 / 班前审批**：`approval_id`、字包精确修订、牌谱有效时段、可执行指令集。
  没有这张审批，供应商不能签发任何通道指令。
- **供应商（换字包）**：可随时更新演练**主题**字包，使 `content_hash` 变化；但其
  指令名、同名包或旧班次牌**不能**直接开通道。
- **门控岗**：只信本班签名牌 + 当前包修订 + 有效时段 + 现场实读；从不按供应商
  给的指令名开通道。回单分别给出“签发资格”与“现场可辨性”两套依据。
- **接收席**：手里只有灯板实读格、已知坏格、当天牌谱；从可读位图恢复指令。多条
  可能时宁可请求补读，也不凭“最像”的那条引导。

### 牌谱按“当前包、画幅、逐字替代结果”算真实亮格

`make_schedule(...)` 对每条指令执行当前包的真实图元，记录真正能亮的格。示例
字模包 `packages/drill_passage.json` 让 东/西/归位 三面牌第一行分别为
`110 / 101 / 001`，其余可观察格完全相同：

```python
from subtitle_studio import FontStudio, CardDesk, ChannelController

studio = FontStudio(store_dir="/tmp/drill")
studio.import_path("packages/drill_passage.json")
desk = CardDesk(studio, store_dir="/tmp/drill/cards")

sched = desk.make_schedule(
    shift="A", package_id="drill-passage",
    approval_id="approval-A-001",
    commands=[
        {"command_id": "east", "label": "改走东廊", "glyph_char": "东"},
        {"command_id": "west", "label": "改走西廊", "glyph_char": "西"},
        {"command_id": "home", "label": "归位",     "glyph_char": "归"},
    ],
)
assert sched.commands["east"]["board"][0] == [1, 1, 0]
assert sched.commands["west"]["board"][0] == [1, 0, 1]
assert sched.commands["home"]["board"][0] == [0, 0, 1]
```

只坏中间格时东/西仍可分；只剩第一格可读时读到 `1`，东、西都仍可能——读牌返回
`needs_reread` 并给出**真正能消除歧义**的补读格；若整窗都无法区分（例如供应商把
西的图元换成东的），则返回 `ambiguous` 且拒绝补读，门控不开。

### 两种运行方式（择一跑通）

- **`auxiliary`（常附备用码牌）**：备用码牌占用展位，用可读格把当前候选区编码成
  不同位；主牌歧义时门控直接对读码牌。码牌若自身也读不全，则拒绝而非猜测。
- **`single`（次次到场）**：主牌歧义时先请求补读；只有补读无法消除歧义时才盲发
  **续牌**（第二次到场才放行）。

### 门控与交接

```python
ctrl = ChannelController(desk, trusted_signer=desk.signer, current_shift="A")
main = desk.issue_main(sched.schedule_id, approval_id="approval-A-001", truth_command="east")
ctrl.deliver(main.card_id, note="东廊演练签发")
decision = ctrl.present(main.card_id)          # -> opened == "east"
decision["issuing_authority"]                  # 签名/修订/班次/时段
decision["onsite_distinguishability"]          # 实读格/候选/可辨性
hand = ctrl.handover(main.card_id, by="next_shift_lead")
# hand["seen"] / hand["guidance"] 读回当时实读格与实际引导
```

供应商换包后，旧牌与旧牌谱立即失效（`StaleCardScheduleError`，且门控回单给出
`package_revision_not_approved_for_this_shift`）；即便新包经本班审批，若两条可执行
指令仍渲染同形，主牌依旧 `ambiguous` 不能解除隔离。

### CLI / HTTP

```bash
python3 -m subtitle_studio --store /tmp/drill import packages/drill_passage.json
python3 -m subtitle_studio --store /tmp/drill card-schedule --shift A \
  --package drill-passage --commands-json commands.json --approval-id approval-A-001
python3 -m subtitle_studio --store /tmp/drill card-issue <schedule_id> \
  --approval-id approval-A-001 --truth east
python3 -m subtitle_studio --store /tmp/drill card-gate <card_id> --shift A
python3 -m subtitle_studio drill --mode auxiliary      # 端到端演练叙事
```

HTTP：`POST /api/cards/schedules`、`POST /api/cards/issue`、
`POST /api/cards/<id>/read`、`POST /api/cards/<id>/gate`、
`POST /api/cards/<id>/handover`、`GET /api/cards/<id>/journal`。
