# 受限字模导入器与本地排字幕机

这是一个**不读取系统字体、不执行包内代码**的声明式方格字模系统。虚拟画布默认
`16 × 6 = 96` 格；所有消耗都用整数记录。

> 除字模导入与排字幕外，本仓库还包含一套**样张追溯**业务（见文末
> “样张追溯：点阵记号、裁片与借阅转交簿”），用于从边角被裁的试听印样中
> 认定“哪几位获发人仍可能持有该样张”，并在借阅链不唯一时只存待查。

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

## 样张追溯：点阵记号、裁片与借阅转交簿

字幕社向获准审稿的几位客户各发一份带点阵识别记号的试听印样。锁版出件时，
印务把审稿人获配的记号排上页边。**真正交出的那页纸才是准绳**：窄行、字形替代
或原有墨点若把记号格挤出了纸格，就不能拿理想模板登记。每份签收物因此同时绑定
“实际交出的页”（一个 lock）、许可批次（一个 admission）与真正落纸的点阵。

追溯在 `subtitle_studio/proofs.py` 中实现，`FontStudio.proofs` 暴露同一套能力：

```python
studio.register_proof_sheet(
    "item_jia", "甲",
    lock_id=lock_id,             # 真正交出的页
    region=[0, 0, 4, 2],         # 页边 2×4 格；或直接给 pattern="1110/1000"
    expected_pattern=["0000", "0000"],  # 理想模板仅供比对
)
# 交付页与理想模板不符时：template_mismatch=True，但保留真实点阵。
```

### 一张扫描只能有一个平移

核查员拿到局部扫描，附阅读方向与可能的横向起始格集合；`?` 表示不可测。
**同一张扫描的各格必须共用同一平移**，不允许逐格各挑偏移：

```python
from subtitle_studio import match_positions

match_positions(["101"], ["11"], starts=[0, 1])   # -> []   无单一平移
match_positions(["1001"], ["1?0"], starts=[0])    # -> [{x:0,y:0,direction:'ltr'}]
match_positions(["1001"], ["10"], direction="rtl", starts=[3])
```

### 相容获发人、借阅链与核问对象

```python
studio.proofs.add_transfer("item_jia", "乙", "2026-01-01T10:00:00", seq=1, from_person="甲")
trace = studio.trace_scan("10", direction="ltr", starts=[0], at="2026-01-01T12:00:00")
```

判定规则：

- **只在所有仍相容的样张路径上，争议时刻的最后保管人都相同**，才向该人发核问单
  （`inquiry.status == "named"`，`public_recipients == [target]`）；
- 有路径不一致、无路径、或转交簿出现“并非当时持有人交出”的矛盾时，
  `status == "pending"`，**只存待查、不公示名单**（`public_recipients is None`）；
- 无任何相容页时 `status == "none"`。

题设三例（两人分头保管，甲 `1001`、乙 `0011`）：

| 场景 | 结果 |
| --- | --- |
| 来片 `10`，只认起点 0 | 仅甲相容，核问对象 = 甲 |
| 只把乙的纸页换成 `1011` | 两条路径都相容，搁置指名、进入待查 |
| 沿用最初两页，但甲在争议前已转给乙 | 页仍是甲那张，核问对象 = 乙（实际最后保管人） |

### 找回当时认领的那页

命中（`named`）的追溯会落成一份 claim。之后送来的别的稿样、残片与交接凭证，
仍用同一套业务追查，并且可凭 claim 找回当时认定所依赖的那一页：

```python
claim = studio.proofs.recall_claim(trace["claim_id"])
claim["target"]               # 核问对象
claim["pages"][0]["lock_id"]  # 当时认领的那页纸
claim["pages"][0]["admission_id"]
```

CLI：

```bash
python3 -m subtitle_studio --store /tmp/sub proof-register pjia 甲 \
  --lock "$LOCK_ID" --region '{"x0":0,"y0":0,"x1":4,"y1":2}'
python3 -m subtitle_studio --store /tmp/sub proof-transfer pjia 乙 2026-01-01T10:00:00 --seq 1 --from 甲
python3 -m subtitle_studio --store /tmp/sub proof-trace 10 --starts 0 --at 2026-01-01T12:00:00
python3 -m subtitle_studio --store /tmp/sub proof-pending
python3 -m subtitle_studio --store /tmp/sub proof-recall claim_trace_0001
```

本地 API：`GET /api/proofs`、`POST /api/proofs/items`、`POST /api/proofs/transfers`、
`POST /api/proofs/trace`、`GET /api/proofs/pending`、`GET /api/proofs/claims/<id>`。
全部为虚构资料；不读取系统字体。
