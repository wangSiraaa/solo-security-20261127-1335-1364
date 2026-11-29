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

## 发行、凭据与履约（`issuance` / `fulfilment`）

上面的导入、锁定和画布读回是**制件**的真实来源。`issuance` 模块把这套真实排版接到
**实际发行**：从锁定结果生成可被承办方式消费的授权凭据，`fulfilment` 模块在其上完成
两段订单的领取、停牌、补看和结账。全程仍不读系统字体、不执行包内代码。

### 制件证据（真正“没用到”由执行轨迹核验）

`engine.execute_declaration` 现在会在真实执行时记录：

- `primitives_used`：本次成品**实际执行**过的图元；
- `branches`：每个条件分支**实际选中的 case**、以及**未选中的备用分支**（spare）。

```python
from subtitle_studio import FontStudio, IssuanceOffice

studio = FontStudio(store_dir="/tmp/my-studio")
studio.import_path("packages/gewu.json")
office = IssuanceOffice(studio)

lock = studio.lock_layout("永", package_id="gewu", line_width=16)
fab = office.fabricate(lock["lock_id"])
fab.primitives_used      # ('yong2', 'yong_wide2')   <- 实际画的
fab.spare_primitives     # ('yong_narrow2',)          <- 包内备用，未采用
fab.branch_for("永")     # selected_case / refs / spare_refs / cases

# 重新执行并核对：制件证据必须是真实可复现的
office.verify_fabrication(fab)["valid"]  # True
```

“没用到某图元”必须由真实制件核验，不能从文件名或展品文案声明：

```python
cred = office.issue_segment(fab, segment_id="s2")
office.assert_primitive_not_used(cred, "yong_narrow2")  # 重新执行后成立
office.assert_primitive_not_used(cred, "yong2")          # 抛错：确实用到了
```

### 供货方粒度

`ProviderRegistry` 默认把 `fangyuan` 记为整包署名单发行、`gewu` 记为可分段。
整包署名单**不能拆卖**，且必须原样署名：

```python
from subtitle_studio.errors import IndivisibleProductError, UnsignedIssuanceError

fy_fab = office.fabricate(studio.lock_layout("启明", package_id="fangyuan")["lock_id"])
office.issue_segment(fy_fab, segment_id="x")      # IndivisibleProductError
office.issue_whole([fy_fab])                       # UnsignedIssuanceError
cred = office.issue_whole([fy_fab], signature="provider-a/whole-set")
cred.terms["scope"]        # 'complete_signed_set'
cred.terms["indivisible"]  # True，并绑定整套 primitive_ids / glyph_ids
```

验收人可改写包、供货方与地点后重做：`ProviderRegistry({"gewu": "whole_set_signed"})`，
或 `registry.register("gewu", "segmentable")`。

### 封签与换屏窗口

同一现代展柜既能读整版封签也能读分段封签（`cabinet.reads_seal` 是硬件能力，与
`Hall.allowed_granularities` 的准入策略相互独立）。每厅、每段在一个换屏窗口内、
开屏前只能切一次**有效**封签；开屏后再切会被拒绝：

```python
fulfil.cut_seal(order_id, "s2", cabinet=cabinet)  # 第一次有效
fulfil.cut_seal(order_id, "s2", cabinet=cabinet)  # OneSealPerWindowError
```

### 停牌、补看与结账（选定的路线）

本实现选择**分别可兑现的领取件**路线（而非入场冻结整场凭据）。两段订单第一段已实际
领看、第二段及其回单在途时输入停牌：

```python
from subtitle_studio import FulfilmentOffice, Hall, Cabinet, SEGMENT
from subtitle_studio.issuance import SEGMENT, WHOLE_PAGE

hall = Hall("hall-east", "east-wing")
cabinet = Cabinet("cabinet-east", studio, hall)
fulfil = FulfilmentOffice(office)

order = fulfil.create_order(
    customer="ticket-0042", package_id="gewu", hall=hall, screening_id="screening-1",
    segments=[
        {"segment_id": "s1", "lock_id": s1_lock, "kind": SEGMENT},
        {"segment_id": "s2", "lock_id": s2_lock, "kind": SEGMENT},
    ],
)

fulfil.pickup(order.order_id, "s1", cabinet=cabinet)        # 第一段真实看毕
fulfil.begin_pickup(order.order_id, "s2")                    # 第二段回单在途
office.revocations.revoke("gewu", "yong_wide2")              # 第二段实际用笔被撤
res = fulfil.confirm_pickup(order.order_id, "s2", cabinet=cabinet)
res["backorder"]["make_up_able"]  # True —— 第二段成为可追补欠件

fulfil.request_makeup(order.order_id)   # viewed=['s1'], make_up_able=['s2']
settlement = fulfil.settle(order.order_id)
settlement["fulfilled"]                 # False —— 欠件存在时不算完整一场
settlement["viewed"]                    # ['s1'] —— 只按实际看过的部分结算
# 旧安排不会重开；已领的第一段不会被当作新交付重算
```

恢复许可后，欠件在**另一次**补看放映下兑现，原订单保持关闭：

```python
office.revocations.restore("gewu", "yong_wide2")
fulfil.redeem_backorder(order.order_id, "s2", cabinet=cabinet)["screening_id"]  # 'screening-1:makeup'
```

任何封签都不能让已撤用笔继续发给后来领件的人：封签即使早于撤牌，领取时仍按**当前**
撤牌状态拒绝（`RevokedStrokeError`/欠件）。

### 见证不能套到新件

“不受本次停牌影响”的见证绑定到具体 proof hash。把第一段重锁到实画会选那笔的窄行后，
旧见证对新件被拒：

```python
witness = fulfil.issue_witness(order.order_id, "s1", suspension_id="susp-yong")
narrow_fab = office.fabricate(studio.lock_layout("永", package_id="gewu", line_width=15)["lock_id"])
fulfil.validate_witness(witness, narrow_fab)  # WitnessMismatchError
```

### 展柜、墙展许可与地点

展柜由独立岗位管理实际挂点、签给该厅的范围与已领件客户。仅撤回展柜当日资格、或仅
地点不符，都不能继续观看；独立墙展许可可维持、降为已批准部分或整体撤回，重开后凭领件
单看到真实图片或停止观看决定：

```python
cabinet.apply_wall_permit(valid=False, approved_segments=["s1"])  # 'downgraded'
cabinet.reopen()   # 每张领件单：真实 image 或 {'decision': 'stopped'}
```

### CLI

```bash
python3 -m subtitle_studio --store /tmp/sub fabricate <lock_id>
python3 -m subtitle_studio --store /tmp/sub verify-fabrication <lock_id>
python3 -m subtitle_studio --store /tmp/sub issue <lock_id> --kind segment --segment-id s2
python3 -m subtitle_studio --store /tmp/sub issue <lock_id> --kind whole \
  --whole-set-signed --signature "provider-a/whole-set"
```

完整叙事：`python3 examples/run_issuance_demo.py`，以及
`python3 -m subtitle_studio selftest`（含 19 项验收检查）。
