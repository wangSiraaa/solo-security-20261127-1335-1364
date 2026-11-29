"""票册演示字模包与两家供货人的图元修订。

包完全是声明式数据（square/ref/branch），可以直接喂给
:meth:`subtitle_studio.FontStudio.import_dict`，不执行任何包内代码。

几何约定（关键格为馆方要求的 ``(0, 1)``，所有落点非负且包围盒不超过
3×5，因此四个修订都能通过经典准入）：

* 共享笔形 ``shared_stroke`` 基准只画关键格 (0,1)。
* 第 1 页两条分支：
    - X 分支：直接引用共享笔形（画出 (0,1)）；
    - Y 分支：基准下不引用共享笔形，只画固定方块 (0,1)。
* 甲（改共享笔形）把笔形改画到 (2,1)：
    - 同时把 X 分支改成只画固定 (0,1)（不再引用改形笔形），于是单甲时
      第 1 页与基准逐格一致；
    - 在 Y 分支引用改形笔形并平移 (-0? 见下) 到 (2,3)：单甲时 Y 不会被
      选中，无可见影响；合流被乙改道到 Y 后，关键格 (0,1) 无人覆盖。
* 乙（改分支选择）把宽行版面从 X 改道到 Y：
    - 单乙时 Y 只画固定 (0,1)，与基准 X 画布逐格一致；
    - 甲乙合流时走 Y，但甲已把 Y 的固定 (0,1) 换成对改形笔形的引用（落点
      (2,3)），两条路径都不再覆盖 (0,1)——联合影响才丢格。
* 第 2 页：乙换了分支谓词，但两个分支画同样的格，所有组合画布都等于基准
  （"因分支不同实际未受影响"）。
* 第 3 页（第二单才有）：直接引用共享笔形，无分支、无补偿。甲单独就把
  (0,1) 挪到 (2,1)，造成与第 1 页同坐标 (0,1) 的漏格；乙不碰第 3 页。
  只比成品缺格坐标无法区分第 1 页（联合责任）与第 3 页（甲单独责任）。
"""

from __future__ import annotations

import copy
from typing import Any

PACKAGE_ID = "ticketbook"

# 馆方要求必须存在的关键格；两张错页缺的是同一个坐标。
REQUIRED_CELL = (0, 1)
KEY_X, KEY_Y = REQUIRED_CELL
# 共享笔形改形后的落点；也是基准 Y 分支 x 平移后的落点。
MOVED_CELL = (2, 1)
MOVED_X, MOVED_Y = MOVED_CELL
# 合流后改形笔形在 Y 分支中的落点（关键格之外）。
JOINT_ESCAPE_CELL = (2, 3)

SUPPLIER_JIA = "supplier-jia"  # 甲：改共享笔形
SUPPLIER_YI = "supplier-yi"    # 乙：改分支选择

BASELINE = "H0"
JIA_ONLY = "H_A"
YI_ONLY = "H_B"
BOTH = "H_AB"
VARIANTS = (BASELINE, JIA_ONLY, YI_ONLY, BOTH)


def _square(x: int, y: int) -> dict[str, int]:
    return {"op": "square", "x": x, "y": y}


def baseline_package() -> dict[str, Any]:
    """基准包 H0：三个页面都完整，关键格 (1,1) 在场。"""

    primitives: dict[str, list[dict[str, Any]]] = {
        # 共享笔形：基准版只在 (1,1) 落一格。
        "shared_stroke": [_square(KEY_X, KEY_Y)],
        # 第 1 页 X 分支：直接引用共享笔形。
        "p1_case_x": [{"op": "ref", "ref": "shared_stroke"}],
        # 第 1 页 Y 分支（基准）：不引用共享笔形，只固定画关键格 (0,1)。
        "p1_case_y": [_square(KEY_X, KEY_Y)],
        # 基准分支条件：line_width=16 不命中 lte15，落到 otherwise 的 X。
        "p1": [
            {
                "op": "branch",
                "cases": [
                    {"when": {"line_width_lte": 15}, "ops": [{"op": "ref", "ref": "p1_case_y"}]},
                    {"otherwise": True, "ops": [{"op": "ref", "ref": "p1_case_x"}]},
                ],
            }
        ],
        # 第 2 页：两条分支画同样的格，换条件不改画布。
        "p2_wide": [_square(0, 0), _square(1, 0)],
        "p2_alt": [_square(0, 0), _square(1, 0)],
        "p2": [
            {
                "op": "branch",
                "cases": [
                    {"when": {"line_width_lte": 15}, "ops": [{"op": "ref", "ref": "p2_alt"}]},
                    {"otherwise": True, "ops": [{"op": "ref", "ref": "p2_wide"}]},
                ],
            }
        ],
        # 第 3 页：直接引用共享笔形，无分支、无补偿（第二单才排这一页）。
        "p3": [{"op": "ref", "ref": "shared_stroke"}],
        # 包内获准替代字，保证任何意外都能原子替换而不是半成品。
        "ask": [
            _square(0, 0),
            _square(1, 0),
            _square(2, 0),
            _square(2, 1),
            _square(1, 2),
            _square(1, 4),
        ],
    }
    return {
        "schema": "grid-font-pack/1",
        "id": PACKAGE_ID,
        "name": "启明票册字模包",
        "version": "1.0.0",
        "fallback": "?",
        "glyphs": {
            "页": {"primitive": "p1", "advance": 4},
            "贰": {"primitive": "p2", "advance": 4},
            "叁": {"primitive": "p3", "advance": 4},
            "?": {"primitive": "ask", "advance": 4},
        },
        "primitives": primitives,
    }


# ---------------------------------------------------------------------------
# 两笔修订。每笔都是纯数据补丁 + 变更声明；供应商只拥有自己那一笔。
# 补丁整体替换它在 touches 中声明的图元，不引入新 id、不碰 glyphs 映射。
# ---------------------------------------------------------------------------


def jia_revision() -> dict[str, Any]:
    """甲的修订（改共享笔形）。

    1. ``shared_stroke`` 改形：(0,1) 改落到 (2,1)；
    2. 第 1 页 X 分支改为只画固定 (0,1)，不再引用改形笔形——单甲时第 1 页
       与基准逐格一致；
    3. Y 分支从"固定 (0,1)"换成引用改形笔形并平移到 (2,3)：单甲时 Y 不被
       选中，无可见影响；两笔合流、乙改道 Y 后，Y 只在 (2,3) 落墨，关键格
       (0,1) 无人覆盖——这处替换正是联合丢格的关键；
    4. 第 3 页没有分支补偿，仍引用改形笔形，甲单独就让第 3 页丢掉 (0,1)。
    """

    return {
        "revision_id": "rev-jia-shared-stroke",
        "supplier": SUPPLIER_JIA,
        "summary": "共享笔形改形 (0,1)->(2,1)；第1页X分支固定补回(0,1)、Y分支改引用改形笔形落到(2,3)；第3页无补偿",
        "touches": {"primitives": ["shared_stroke", "p1_case_x", "p1_case_y"]},
        "patch": {
            "primitives": {
                "shared_stroke": [_square(MOVED_X, MOVED_Y)],
                "p1_case_x": [_square(KEY_X, KEY_Y)],
                "p1_case_y": [
                    # 改形笔形 (2,1) 经 (0,+2) 平移到 (2,3)，绕开关键格。
                    {"op": "ref", "ref": "shared_stroke", "x": 0, "y": JOINT_ESCAPE_CELL[1] - MOVED_Y},
                ],
            }
        },
    }


def yi_revision() -> dict[str, Any]:
    """乙的修订（改分支选择）。

    1. 第 1 页分支条件收窄到 line_width<=8：本单 line_width=16 不再命中，
       落到 otherwise 的 Y 分支（基准走 X）；
    2. 第 2 页谓词从 lte15 换成 font_size>=999（本场均假），仍走
       otherwise，画出的格与基准完全相同——不同条件的 lock，相同画布。
    """

    return {
        "revision_id": "rev-yi-branch-switch",
        "supplier": SUPPLIER_YI,
        "summary": "p1 分支选择改道（宽行走 p1_case_y）；p2 分支谓词改写，画布不变",
        "touches": {"primitives": ["p1", "p2"]},
        "patch": {
            "primitives": {
                "p1": [
                    {
                        "op": "branch",
                        "cases": [
                            {"when": {"line_width_lte": 8}, "ops": [{"op": "ref", "ref": "p1_case_x"}]},
                            {"otherwise": True, "ops": [{"op": "ref", "ref": "p1_case_y"}]},
                        ],
                    }
                ],
                "p2": [
                    {
                        "op": "branch",
                        "cases": [
                            {"when": {"font_size_gte": 999}, "ops": [{"op": "ref", "ref": "p2_alt"}]},
                            {"otherwise": True, "ops": [{"op": "ref", "ref": "p2_wide"}]},
                        ],
                    }
                ],
            }
        },
    }


def apply_revision(package: dict[str, Any], revision: dict[str, Any]) -> dict[str, Any]:
    """返回应用一笔修订后的新包 dict（不改输入）。"""

    merged = copy.deepcopy(package)
    patch = revision["patch"]
    touched = set(revision["touches"]["primitives"])
    for primitive_id, ops in patch.get("primitives", {}).items():
        if primitive_id not in touched:
            raise ValueError(f"revision {revision['revision_id']} patches undeclared primitive {primitive_id}")
        if primitive_id not in merged["primitives"]:
            raise ValueError(f"revision {revision['revision_id']} introduces new primitive {primitive_id}")
        merged["primitives"][primitive_id] = copy.deepcopy(ops)
    merged["version"] = f"{package['version']}+{revision['revision_id']}"
    return merged


def build_variant(which: str) -> dict[str, Any]:
    """构造四个内容修订之一的完整包 dict。"""

    package = baseline_package()
    if which == BASELINE:
        return package
    if which == JIA_ONLY:
        return apply_revision(package, jia_revision())
    if which == YI_ONLY:
        return apply_revision(package, yi_revision())
    if which == BOTH:
        # 两家先后递交：先甲的共享笔形，再乙的分支选择。两笔补丁作用于互不
        # 相交的图元键，最终内容哈希与递交顺序无关，但来路链保留先后。
        return apply_revision(apply_revision(package, jia_revision()), yi_revision())
    raise KeyError(f"unknown variant {which!r}; have {VARIANTS}")


def revision_chain(which: str) -> list[str]:
    """某个修订相对基准用到的 revision_id 列表（来路）。"""

    chains = {
        BASELINE: [],
        JIA_ONLY: ["rev-jia-shared-stroke"],
        YI_ONLY: ["rev-yi-branch-switch"],
        BOTH: ["rev-jia-shared-stroke", "rev-yi-branch-switch"],
    }
    return list(chains[which])
