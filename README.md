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

# 制版凭据：从锁版出具版本化凭据，列出/校验/过期
python3 -m subtitle_studio --store "$STORE" issue-credential "$LOCK_ID" --press press_a
python3 -m subtitle_studio --store "$STORE" credentials
python3 -m subtitle_studio --store "$STORE" verify-credential plt_...
python3 -m subtitle_studio --store "$STORE" expire-credential plt_...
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

## 制版凭据、归档入册与受限查验

在已有的“导入 + 锁版”正常入口之上，本实现增加了三个协作部件，用来回答
“换季以后归档室还认得那一页吗”。所有部件都只操作声明式整数画布，不读系统
字体、不执行包内代码。

### 1. 制版凭据（`plate.py`）

对**一次真实锁定**出出具版本化凭据。它不是“最终矩阵”本身，而是
**实际画布 + 运行配置**的完整快照：

```python
from subtitle_studio import FontStudio

studio = FontStudio(store_dir="/tmp/studio")
studio.import_path("packages/fangyuan.json")

lock = studio.lock_layout("王", package_id="fangyuan", line_width=16)
cred = studio.issue_plate_credential(lock["lock_id"], press_id="press_a")
# cred["version"], cred["credential_id"], cred["matrix_hash"]
# cred["viewport"], cred["glyphs"]（逐字 whole / substituted）
```

凭据记录包修订（`package_hash`）、准入（`admission_id`）、实际运行配置
（字号/行宽/模式）、真实机器切片、视窗、矩阵哈希，以及每个字在确切位置的
`committed` / `substituted` 结论。`verify_plate_credential` 会重算身份哈希，
篡改即失败。

**版本按“血缘”（包 id + profile key）递增。** 修订后恰好印得像素相同的另一页
会得到新的 `version` 与不同 `credential_id`，并记录 `supersedes`。因此归档端
能分辨早期一页的整字、替代字、视窗大小，以及“修订后恰好印得一样”的另一页。

### 2. 归档端（`archive.py`）

维护受理班次、具备验收资格的印机、实印接收记录，以及正式入册：

```python
from subtitle_studio import Archive
archive = Archive("/tmp/archive")
machine = {"canvas_width": 16, "canvas_height": 6, "work_budget": 32, "cell_budget": 12}
archive.register_press("press_a", machine=machine)
archive.open_shift("shift_1", qualified_presses=["press_a"])

order = archive.open_plate_order(credential_id=cred["credential_id"], shift_id="shift_1")
delivery = archive.record_delivery(
    credential_id=cred["credential_id"], press_id="press_a",
    delivery_no="A-0001", actual_matrix=lock["canvas"]["matrix"], shift_id="shift_1",
)
enrollment = archive.enroll(order["order_id"], delivery["delivery_id"], plates=studio.plates)
```

入册会核对并拒绝：

- **错版**：实印回单绑定的凭据版本与制版单不符——哪怕两页矩阵像素完全相同，
  也按错版拒办（`WrongPlateError`）；
- **未获本班资格的机器**、或机器切片与凭据不符（`UnqualifiedPressError`）；
- **过期凭据**：`expire_plate_credential` 之后仍可 `verify_enrollment` 做历史
  查验，但不能代表印社又印过一张新件（`ExpiredCredentialError`）。

### 3. 受限查验服务（`verify.py`）

一张实印、一位有权看整页的核验人、一个可分区的档案库。所选设计：
**受理时保留可合法重开的全页来源，按需重开**，同时在实印时对每个获准区域
取得边界内可独立验证的局部凭件，对相邻私区只交不能回读原图的对应说明。

```python
from subtitle_studio import Verifier, Region, APPROVED, PRIVATE

regions = [Region("public_col", APPROVED, 0, 1), Region("private_seal", PRIVATE, 1, 16)]
verifier = Verifier(verifier_id="ver")
session = verifier.intake_witness(lock["canvas"]["matrix"], regions)

# 获准区域：可独立验证的实际凭件
att = verifier.serve_approved(session["handoff_id"])["attestations"]["public_col"]
verifier.verify_approved_attestation(att)

# 晚到的跨缝关联质疑：重开来源，只证明“哪一条曾跨缝”，不复制坊印
answer = verifier.challenge_linkage(session["handoff_id"])
# answer["crossings"], answer["minimal_proof"], private_cells_exposed=False
```

由于 `partition_page` 要求全页恰好一次覆盖，缝是明确的。`find_crossings`
只在“获准区↔私区”相邻且都着墨处报告缝坐标，从不带私区像素值。

**撤权之后**：`revoke_reopen` 后 `challenge_linkage` 返回
`proven=False, linkage_unprovable=True`，已签的正文局部凭件仍可公开，
但服务绝不会升级成“见证全页”，也不会从正文推断私区。
若一开始就未保留可重开来源（`retain_full_source=False` 或
`design="local_proofs"`），同样无法补出连笔。授权变化本身以
`authorization_evidence` 密封，归档端可事后审计“哪次授权何时被撤”。

两条路线（`design="reopen_source"` 与 `design="local_proofs"`）均实际可交；
后者只能证明实印时已签的正文局部件，不能办理晚到的跨缝关联质疑。
