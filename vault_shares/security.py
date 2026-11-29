"""小片可穷举安全核对。

题面要求：单独拿到一片的保管人知道版式、寄片号和画布尺寸，却不能仅凭片
分辨两张等尺寸说明中的哪一张。这里用可穷举的小随机量做精确核对——

- 视觉片：逐格有 2 个等概率选择，N 格共 2^N 套随机选择，全部枚举；
- 数字片：固定校准置换，逐格 XOR 的随机比特共 N 枚，全部枚举。

判定标准：对任意两张同尺寸密图，单片在各自全部随机选择下出现的可见分布
（多重集）逐项相同，因此单片不携带任何区分两图的信息。
"""

from __future__ import annotations

from collections import Counter
from itertools import product
import random
from typing import Iterable

from .grids import Grid, Share, ShareKind
from .split import make_digital_pair, make_visual_pair


def _visual_share_distribution(secret: Grid, seat: int) -> Counter:
    choices = (0, 1)
    counter: Counter = Counter()
    for draws in product(choices, repeat=secret.cells):
        rng = random.Random()
        pair_a, pair_b = make_visual_pair(
            secret, ("a", "b"), _SeededSequence(draws)  # type: ignore[arg-type]
        )
        share = pair_a if seat == 1 else pair_b
        counter[share.grid.matrix] += 1
    return counter


def _digital_share_distribution(secret: Grid, seat: int, permutation: tuple[int, ...]) -> Counter:
    n = secret.cells
    counter: Counter = Counter()
    for bits in product((0, 1), repeat=n):
        pair_a, pair_b = make_digital_pair(
            secret, ("a", "b"), _SeededSequence(bits), permutation=permutation  # type: ignore[arg-type]
        )
        share = pair_a if seat == 1 else pair_b
        counter[share.grid.matrix] += 1
    return counter


class _SeededSequence:
    """把穷举出的选择序列伪装成 random.Random 的取号接口。"""

    def __init__(self, draws: Iterable[int]):
        self._it = iter(draws)

    def randrange(self, n: int) -> int:
        value = next(self._it)
        if n not in (2,):
            raise AssertionError("exhaustive harness only supports binary choices")
        return value

    def sample(self, population: range, k: int) -> list[int]:
        # 数字片的校准置换由调用方固定，发行流程不会走到这里。
        raise AssertionError("permutation must be fixed in exhaustive harness")


def verify_single_share_indistinguishable(first: Grid, second: Grid) -> dict:
    """两张等尺寸小图：核对两个席位、两种版式下的单片分布完全相同。"""

    if first.width != second.width or first.height != second.height:
        raise ValueError("the two secrets must share the same canvas size")

    result: dict[str, dict] = {"visual": {}, "digital": {}}
    for seat in (1, 2):
        dist_a = _visual_share_distribution(first, seat)
        dist_b = _visual_share_distribution(second, seat)
        result["visual"][f"seat{seat}"] = {
            "outcomes": sum(dist_a.values()),
            "distinct_views": len(dist_a),
            "identical_distribution": dist_a == dist_b,
        }

    permutation = tuple(range(first.cells))  # 固定校准置换，单独核对 XOR 分片
    for seat in (1, 2):
        dist_a = _digital_share_distribution(first, seat, permutation)
        dist_b = _digital_share_distribution(second, seat, permutation)
        result["digital"][f"seat{seat}"] = {
            "outcomes": sum(dist_a.values()),
            "distinct_views": len(dist_a),
            "identical_distribution": dist_a == dist_b,
        }

    result["passed"] = all(
        item["identical_distribution"]
        for section in result.values()
        if isinstance(section, dict)
        for item in section.values()
    )
    result["secret_size"] = f"{first.width}x{first.height}"
    return result
