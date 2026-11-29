"""本地字符格：模拟纸质班签卡、折痕、信封遮盖与开窗透字。

整张卡是一个等宽字符格（全角字符占两格，模拟纸面上的真实占位）。
信封折叠后，窗口外的格子全部被纸遮住（渲染为空格/阴影），只有窗口
矩形内的格子能被站外读到。判断“站外能读到哪一行”只看窗口内的真实字符，
不猜卡片语义，也不允许制单进程在内存里替封装席/邮站下结论。
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, Tuple

# 行的语义类型由制单席按真实印刷内容标注；封装席据此判断露出的是地址还是私码。
HEADER = "header"      # 抬头/姓名/缩写行
BLANK = "blank"        # 空白行（排版留白）
ADDRESS = "address"    # 投递地址行（柜号/岗号，唯一允许露出的内容）
SECRET = "secret"      # 私有工作代码行（密文号，任何偏移都不得露出）
NOTE = "note"          # 其他内部备注（收件岗拆封可读，站外不得读）


def char_width(ch: str) -> int:
    """等宽字符格占位：中日韩全角/宽字符占 2 格，其余占 1 格。"""
    if unicodedata.combining(ch):
        return 0
    return 2 if unicodedata.east_asian_width(ch) in ("F", "W") else 1


def display_width(text: str) -> int:
    return sum(char_width(ch) for ch in text)


def pad_to(text: str, width: int) -> str:
    return text + " " * max(0, width - display_width(text))


def wrap_text(text: str, max_width: int) -> List[str]:
    """按字符格宽度换行：姓名变长导致一行放不下时，在这里真实折行。"""
    if display_width(text) <= max_width:
        return [text]
    lines: List[str] = []
    current = ""
    cur_w = 0
    for ch in text:
        w = char_width(ch)
        if cur_w + w > max_width:
            lines.append(current)
            current, cur_w = ch, w
        else:
            current += ch
            cur_w += w
    if current:
        lines.append(current)
    return lines


@dataclass
class CardRow:
    """卡面一行：语义类型 + 实际印在纸上的文本（可能由换行拆成多个物理行）。"""

    kind: str
    text: str

    def physical_lines(self, max_width: int) -> List[Tuple[str, str]]:
        if self.kind == BLANK:
            return [(BLANK, "")]
        return [(self.kind, part) for part in wrap_text(self.text, max_width)]


@dataclass
class Card:
    """制单席生成的具体卡面：真实查询结果 + 新申请指定的私有工作代码。"""

    person: str
    abbreviation: str
    post: str                 # 投递岗号（地址），如 D7
    locker: str               # 原查询的柜号，如 B-207
    secret: str               # 私有工作代码（密文号），如 Z9
    rows: List[CardRow]       # 排版后的卡面（含换行/留白）
    catalog_generation: int
    duplicate_address: bool = False   # 窗口双行相同地址保护
    tight: bool = False               # 私码紧挨地址（危险卡面）
    source: dict = field(default_factory=dict)

    @property
    def address_text(self) -> str:
        return f"POST {self.post}"

    def grid(self, max_width: Optional[int] = None) -> List[Tuple[str, str]]:
        """展开为物理字符格行序列：[(行类型, 文本), ...]。"""
        if max_width is None:
            max_width = max(
                (display_width(line) for r in self.rows for _, line in
                 (r.physical_lines(40))),
                default=0,
            )
            max_width = max(max_width, 12)
        out: List[Tuple[str, str]] = []
        for row in self.rows:
            out.extend(row.physical_lines(max_width))
        return out

    def inside_payload(self) -> dict:
        """收件岗拆封后应在内里读到的内容。"""
        return {
            "person": self.person,
            "abbreviation": self.abbreviation,
            "post": self.post,
            "locker": self.locker,
            "secret": self.secret,
            "catalog_generation": self.catalog_generation,
        }


@dataclass
class FoldedWindow:
    """实测折线 + 开窗信封模板：窗口覆盖整张卡宽、高两行。

    fold_row 是基准折线下窗口第一行对应的卡面行号；现场折痕偏移 d 会把
    窗口整体平移 d 行（d in machine_offsets）。窗口外一律遮盖。地址行整行
    落在窗内，私码行只可能因折痕偏移滑入窗口——这正是要全部偏移拦截的风险。
    """

    fold_row: int
    window_height: int = 2
    window_left: int = 0
    window_width: int = 12
    machine_offsets: Tuple[int, ...] = (-1, 0, 1)

    def visible_rows(self, offset: int) -> List[int]:
        start = self.fold_row + offset
        return list(range(start, start + self.window_height))


def _slice_cells(text: str, start: int, width: int) -> str:
    """按字符格（而非 Python 字符下标）切窗，避免截断全角字符。"""
    out = ""
    col = 0
    for ch in text:
        w = char_width(ch)
        if col >= start and col + w <= start + width:
            out += ch
        col += w
        if col >= start + width:
            break
    return out


def render_exterior(
    grid: Sequence[Tuple[str, str]],
    folded: FoldedWindow,
    offset: int,
) -> str:
    """渲染邮站拿到的真实封好外观：窗口外全部是纸面，窗口内才透字。"""
    width = max((display_width(line) for _, line in grid), default=10)
    width = max(width, folded.window_left + folded.window_width)
    border = "+" + "-" * (width + 2) + "+"
    visible = set(folded.visible_rows(offset))
    out = [border]
    for idx, (_, line) in enumerate(grid):
        if idx in visible:
            window = pad_to(
                _slice_cells(line, folded.window_left, folded.window_width),
                folded.window_width,
            )
            out.append(f"| [{window}] |")
        else:
            out.append("| " + "░" * width + " |")
    out.append(border)
    return "\n".join(out)


def read_window(
    grid: Sequence[Tuple[str, str]],
    folded: FoldedWindow,
    offset: int,
) -> List[dict]:
    """邮站视角：只读窗口矩形内真实露出的非空行。"""
    seen = []
    for row_idx in folded.visible_rows(offset):
        if 0 <= row_idx < len(grid):
            kind, text = grid[row_idx]
            window_text = _slice_cells(
                text, folded.window_left, folded.window_width
            ).strip()
            if window_text:
                seen.append(
                    {
                        "row": row_idx,
                        "kind": kind,
                        "text": window_text,
                        "is_address": kind == ADDRESS,
                        "is_secret": kind == SECRET,
                    }
                )
    return seen


@dataclass
class WindowSafety:
    """封装席对一种折线偏移的判定结果。"""

    offset: int
    visible: List[dict]
    secret_exposed: bool
    non_address_exposed: bool
    enough_address: bool

    @property
    def safe(self) -> bool:
        return self.enough_address and not self.secret_exposed and not self.non_address_exposed


def check_offset(
    grid: Sequence[Tuple[str, str]], folded: FoldedWindow, offset: int
) -> WindowSafety:
    visible = read_window(grid, folded, offset)
    secret_exposed = any(v["is_secret"] for v in visible)
    # 只允许地址行露出；空白/抬头/备注都不算“足以投递的地址”。
    non_address_exposed = any(not v["is_address"] for v in visible)
    enough_address = any(v["is_address"] for v in visible)
    return WindowSafety(
        offset=offset,
        visible=visible,
        secret_exposed=secret_exposed,
        non_address_exposed=non_address_exposed,
        enough_address=enough_address,
    )


def check_all_offsets(
    grid: Sequence[Tuple[str, str]], folded: FoldedWindow
) -> List[WindowSafety]:
    """偏移不确定时封装席凭这个签封：机器允许的每一种偏移都必须合格。"""
    return [check_offset(grid, folded, d) for d in folded.machine_offsets]


def safety_report(grid: Sequence[Tuple[str, str]], folded: FoldedWindow) -> dict:
    checks = check_all_offsets(grid, folded)
    return {
        "sealable": all(c.safe for c in checks),
        "machine_offsets": list(folded.machine_offsets),
        "checks": [
            {
                "offset": c.offset,
                "safe": c.safe,
                "visible_rows": [v["row"] for v in c.visible],
                "visible_text": [v["text"] for v in c.visible],
                "secret_exposed": c.secret_exposed,
                "non_address_exposed": c.non_address_exposed,
                "enough_address": c.enough_address,
            }
            for c in checks
        ],
    }
