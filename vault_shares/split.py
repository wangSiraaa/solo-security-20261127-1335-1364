"""2-of-2 分片算法：灯箱透明片与双路编码格。

两种方案都满足：任意单片的每一格（视觉方案是每个像素对）在均匀随机性下与
密图独立；只有两片同时到场、由对应设备合成后才能还原说明。
"""

from __future__ import annotations

import hashlib
import json
import random
from typing import Sequence

from .grids import Grid, Share, ShareKind


# 视觉方案每个原格的两套像素对（1=有墨遮光，叠放取 OR）：
#   白格 -> 两片相同且互补构型，OR 后恰有一枚透光（整对仍可见为白）
#   黑格 -> 两片互补，OR 后两枚全遮光（整对变暗为黑）
# 任一单片取四个等概率像素对之一，与该格黑白无关，故单片不携带密图信息。
_WHITE_PAIRS = (((0, 1), (0, 1)), ((1, 0), (1, 0)))
_BLACK_PAIRS = (((0, 1), (1, 0)), ((1, 0), (0, 1)))


def commitment_of(grid: Grid) -> str:
    """馆方对密图的承诺：只认格内容，不认展示格式。"""

    body = json.dumps(grid.matrix, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(body).hexdigest()


def make_visual_pair(
    secret: Grid,
    mail_ids: Sequence[str],
    rng: random.Random,
) -> tuple[Share, Share]:
    """普通灯箱片：每格展成两枚横向小格，片宽翻倍，片高不变。"""

    rows_a: list[list[int]] = [[] for _ in range(secret.height)]
    rows_b: list[list[int]] = [[] for _ in range(secret.height)]
    for y in range(secret.height):
        for x in range(secret.width):
            choices = _BLACK_PAIRS if secret.cell(x, y) else _WHITE_PAIRS
            # 先按共享随机量选出整套，再拆给两片；直接解包外层元组会把像素对错位。
            pair_a, pair_b = choices[rng.randrange(2)]
            rows_a[y].extend(pair_a)
            rows_b[y].extend(pair_b)
    return (
        Share(ShareKind.VISUAL, 1, mail_ids[0], Grid.from_rows(rows_a)),
        Share(ShareKind.VISUAL, 2, mail_ids[1], Grid.from_rows(rows_b)),
    )


def make_digital_pair(
    secret: Grid,
    mail_ids: Sequence[str],
    rng: random.Random,
    permutation: Sequence[int] | None = None,
) -> tuple[Share, Share]:
    """原尺寸编码格：先按校准置换重排，再逐格 XOR 拆成两片。

    置换由馆方在校准时生成、只写入馆内合同与收件室校准包，不随片寄出；
    普通灯箱即使叠片也只能看到 3/4 有墨的均匀噪点。
    """

    n = secret.cells
    if permutation is None:
        permutation = list(range(n))
    if sorted(permutation) != list(range(n)):
        raise ValueError("permutation must be a permutation of all cells")

    flat = [secret.cell(x, y) for y in range(secret.height) for x in range(secret.width)]
    encoded = [flat[permutation[i]] for i in range(n)]
    part_a = [rng.randrange(2) for _ in range(n)]
    part_b = [a ^ e for a, e in zip(part_a, encoded)]
    return (
        Share(
            ShareKind.DIGITAL,
            1,
            mail_ids[0],
            Grid.from_rows(_reshape(part_a, secret.width, secret.height)),
        ),
        Share(
            ShareKind.DIGITAL,
            2,
            mail_ids[1],
            Grid.from_rows(_reshape(part_b, secret.width, secret.height)),
        ),
    )


def _reshape(flat: Sequence[int], width: int, height: int) -> list[list[int]]:
    return [list(flat[y * width:(y + 1) * width]) for y in range(height)]


def or_stack(first: Grid, second: Grid) -> Grid:
    """灯箱叠放：任一层有墨即遮光。"""

    _require_same_shape(first, second)
    return Grid.from_rows(
        [
            [a | b for a, b in zip(row_a, row_b)]
            for row_a, row_b in zip(first.matrix, second.matrix)
        ]
    )


def xor_combine(first: Grid, second: Grid) -> Grid:
    """双路读头逐格合成：两片分别读取后做 XOR。"""

    _require_same_shape(first, second)
    return Grid.from_rows(
        [
            [a ^ b for a, b in zip(row_a, row_b)]
            for row_a, row_b in zip(first.matrix, second.matrix)
        ]
    )


def decode_visual(first: Grid, second: Grid) -> Grid:
    """把灯箱叠合片按横向像素对读回原密图：一对里有遮光格即记为有墨。"""

    stacked = or_stack(first, second)
    if stacked.width % 2:
        raise ValueError("visual overlay width must be even")
    rows = []
    for row in stacked.matrix:
        # 黑格的两枚在叠放后都遮光（都为 1）；只要有一枚透光即读为白。
        decoded = [1 if row[2 * x] and row[2 * x + 1] else 0 for x in range(stacked.width // 2)]
        rows.append(decoded)
    return Grid.from_rows(rows)


def invert_permutation(permutation: Sequence[int]) -> list[int]:
    inverse = [0] * len(permutation)
    for i, p in enumerate(permutation):
        inverse[p] = i
    return inverse


def apply_inverse(grid: Grid, permutation: Sequence[int]) -> Grid:
    """双路读头按校准逆置换把编码格还原成原说明。"""

    n = grid.cells
    if len(permutation) != n:
        raise ValueError("permutation length does not match grid")
    flat = [grid.cell(x, y) for y in range(grid.height) for x in range(grid.width)]
    inverse = invert_permutation(permutation)
    restored = [flat[inverse[i]] for i in range(n)]
    return Grid.from_rows(_reshape(restored, grid.width, grid.height))


def _require_same_shape(first: Grid, second: Grid) -> None:
    if first.width != second.width or first.height != second.height:
        raise ValueError(
            f"shape mismatch: {first.width}x{first.height} vs {second.width}x{second.height}"
        )
