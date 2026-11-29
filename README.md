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

---

## 巡馆徽：注册、验章与轮岗发行

在原有「导入 → 锁版 → 读回图格」之上，`subtitle_studio.badge` 与
`subtitle_studio.rotation` 提供了一层**徽面注册 / 门厅验章 / 轮岗发牌**。它只信
**实际读回的图格**，不信图元名，也不信设计稿预期。

### 设备合同决定读取区域

```python
from subtitle_studio import build_contract, BadgeRegistry, FontBadgeRegistrar

# 老机只读连续四列；新机额外读馆方核发的两列补记。
full_hall = build_contract("full_hall")      # old_machine + venue_machine
branch    = build_contract("branch")          # 仅新机，需补记
```

申请里列出的视图必须是该设备合同的子集——合同是登记时定下的读取区域，申请不能
靠“多列几个视图”扩大机器实际会读的范围。

### 按实际图格登记

```python
registry = BadgeRegistry(full_hall)
registrar = FontBadgeRegistrar(studio, registry)

result = registrar.submit({
    "unit": "甲单位", "holder": "甲一",
    "package": "packages/unit_jia.json",   # 或 dict / JSON 文本
    "text": "甲嘉",
    "size": {"font_size": 5, "line_width": 16},
    "views": ["old_machine", "venue_machine"],
})
assert result["accepted"]
result["record"]["view_bases"]["old_machine"]   # 实际四列
```

登记用的图格由 `lock_layout` + `read_canvas` 得来，**替代字与空格都按实画计入**。
因此两个图元名不同、但取样四列相同的包，会真的撞在一起：

```python
# unit_ghost 的图元名与 unit_jia 不同，取样四列却相同。
ghost = registrar.submit({... "package": "packages/unit_ghost.json", "text": "甲幻"})
assert ghost["accepted"] is False and ghost["reason"] == "ambiguous_in_view"
```

### 两种经营方式

**全馆定版**（`full_hall`）：只卖一张定版徽面。老机没有补记可分辨，所以任何读取
视图都必须全局唯一；后注册使旧牌歧义的申请会被拒（可暂缓），但**旧牌保留其效力**。

**分馆签发**（`branch`）：新机站可为合法相撞的单位分配本地补记。补记直接印在
第 4、5 列，并从像素读回：

```python
from subtitle_studio.badge import SUPPLEMENTS
a = registrar_branch.submit(jia_app, supplement=SUPPLEMENTS["S-A"], scope="东厅")
b = registrar_branch.submit(yi_app,  supplement=SUPPLEMENTS["S-B"], scope="东厅")
# 取样四列相同，靠补记像素区分。
```

牌离开该站编目范围（`scope`），或到老机门口，就不能当作全馆牌承认；老机合同里
根本没有 `venue_machine` 的补记视图，直接无法兑付分馆牌。

### 门厅验章服务

门厅持有**独立的单位值守授权**与**验章机设定**，从现场一张实际牌面 + 班次决定：

```python
from subtitle_studio.badge import GateService, MachineConfig, VenueAuthority, Shift, ShiftRoster

authority = VenueAuthority(); authority.authorize("甲一", "一号馆")
shifts = ShiftRoster(); shifts.add(Shift("s1", holder="甲一", venue="一号馆"))
gate = GateService(
    registry, authority,
    MachineConfig(venue="一号馆", view="venue_machine", contract_kind="full_hall"),
    shifts,
)
gate.verify(face_matrix, shift_id="s1")          # accept
authority.revoke("甲一", "一号馆")               # 只撤值守资格，注册记录仍在
gate.verify(face_matrix, shift_id="s1")          # refuse: not_authorized_at_venue
```

受理/拒办都会给出可查的归属与原因：`holder_mismatch`（拿别单位牌冒充）、
`not_authorized_at_venue`、`badge_not_active`（已回收）、`unknown_badge_or_out_of_scope`
（离开编目范围）、`ambiguous_badge` 等。把别单位的牌当通行证明会被 `holder_mismatch`
拒绝并回报它实际属于哪个单位。

### 轮岗发行：两厅、两补记、三张新徽

`subtitle_studio.rotation` 让两台相同新机的两个厅只认**同样两个**馆方补记，并提供
两种策略：

- `CROSS_HALL_UNIQUE`：预留一条跨厅唯一关系。巡馆单的**原牌**可换厅兑付；厅间可
  事先共享部分发行结果（`registry.share`）。
- `PER_HALL_REUSE`：按厅复用补记，优先让两个定点岗落袋；真正改厅的工单需要
  **独立换牌**，且旧牌须有 `station_confirmed_return` 才回收。

```python
from subtitle_studio.rotation import (
    SupplementAllocator, StationIssuer, Obligation, plan_rotation, FIXED, TOURING,
)

allocator = SupplementAllocator("cross_hall_unique")
east = StationIssuer(registrar, registry, "东厅", allocator)
west = StationIssuer(registrar, registry, "西厅", allocator)
plan_rotation(
    east=east, west=west, mode="cross_hall_unique",
    east_obligations=[... 甲定点, 丙巡馆 ...],
    west_obligations=[... 乙定点 ...],
)
```

规则落到实物上：

- 定点义务先于巡馆义务；补记短缺时巡馆单留下 `deferred[...]["reason"] ==
  "supplement_exhausted"`，并带客户可追办的 `followup` / `reference`——**绝不**
  发出一张无法区分的牌。
- 回收旧牌必须带 `confirmation="station_confirmed_return"`。
- 换班后核对三种情况：旧牌**未回收**时仍在原厅被认成原单位（不会被认成别人）；
  补记不可读时直接 `unknown_badge_or_out_of_scope`；旧牌**已交回**后为
  `badge_not_active`，而非被认成另一单位。

### 一键验收

```bash
python3 -m subtitle_studio badge-selftest          # 说明式验收叙事
python3 -m subtitle_studio badge-selftest --format json
./acceptance.sh                                     # 同时跑原验收与徽面验收
```

验收叙事还包含一节“验收人自改”：修改一个 `jia_family` 图元、另登一个单位、用真实
读回的牌面重新走一次发牌与验章。

### HTTP

```bash
python3 -m subtitle_studio --store /tmp/sub serve
# POST /api/badges/register   {unit, holder, package|package_id, text, size, views, supplement?, scope?}
# POST /api/badges/verify      {gate, matrix, shift_id?, presenter?}
# POST /api/badges/return      {registration_id, confirmation}
```

`/api/badges/verify` 只把一张实物牌面和一班次交给门厅；单位授权与机器设定由门厅
（`badge_gates`）独立持有。
