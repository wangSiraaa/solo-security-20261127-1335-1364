"""共架偏差 与 配货许可（同一次偏差，两根量杆）。

这里把“基准架零点偏差”这件事单独建模，接在探头认证站之上：

* 同一基准架上取到的两件试件，各自的可能偏差里 **共用同一个未知零点**；
  两份读数都可信 **不** 等于两个误差可以各取自己的最坏值。
  同零点差 (b+d)-(a+d)=b-a 与 d 无关，所以两件之差恒等于标称差。
* 独立架各有自己的零点，换了架就不能再把偏差当成同一个，于是同样的
  单件区间也能拉出更大的差。

本模块只做三件事：

1. ``calibrate_shared`` —— 给共架的一对量杆做“同零点差”校验（甲=8、乙=9）。
2. ``CompoundLoans`` —— 检测间一次复核后封给“柜内隔离核定程序”的料：
   可共用的偏差范围、每个已批准组合的差量、授权界限。核定程序按
   **被选中的组合** 重建保证；对外拒绝查询未批准组合、拒绝倒推个件值。
3. ``PermitBook`` / ``issue_receipt`` —— 检测间停机前逐对核出的“允许组合 +
   差值界”台账，柜员只能拿台账里的组合、用真实存货做消耗式交割，并留一张
   独立核对过的配套回执。

**库存件号在本模型里 = 探头身份（P-A1…）或自定身份（Q-A…）**；所谓“可领取
件号”就是认证站能认回、曲线能换算的那些身份。于是“单根量杆的原始读数”
就等同于“某身份的原始读数”，柜面/客户都无权查阅。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Iterable, Mapping, Optional, Sequence, Tuple

# --------------------------------------------------------------------------
# 1. 同零点差校验（题目给的小整数一单：甲=8，乙=9，各自偏差 -1/0/1）
# --------------------------------------------------------------------------
SHARED_OFFSETS: Tuple[int, int, int] = (-1, 0, 1)


@dataclass(frozen=True)
class SharedRecal:
    """两根量杆在同一次未知零点下的量差结论。

    ``gap`` = 乙相对甲的量差 = 乙标称 − 甲标称。结论是：只要两件共架（共用
    同一未知零点 d），无论 d 取何值，两件之差恒为 ``gap``。因此授权 ``limit``
    以内的普通订单必须放行这一对。一旦拆到两个独立架，两件各带自己的 d，
    同样的单件偏差区间也可能拉出 ``independent_worst`` 的差。
    """

    name_a: int
    name_b: int
    offsets: Tuple[int, ...]
    gap: int
    limit: int

    @property
    def shared_diffs(self) -> Tuple[int, ...]:
        """共架时所有可能的量差（共同零点下恒为 gap）。"""
        return tuple((self.name_b + d) - (self.name_a + d) for d in self.offsets)

    @property
    def independent_diffs(self) -> Tuple[int, ...]:
        """各取自己的最坏值时的量差集合。"""
        return tuple(
            (self.name_b + db) - (self.name_a + da)
            for da in self.offsets
            for db in self.offsets
        )

    @property
    def independent_worst(self) -> int:
        return max(abs(x) for x in self.independent_diffs)

    def shared_authorized(self) -> bool:
        """共架：不管零点怎样，量差都在授权以内。"""
        return all(abs(d) <= self.limit for d in self.shared_diffs)

    def independent_authorized(self) -> bool:
        """独立：两误差各取最坏时仍在授权以内才算（通常否）。"""
        return all(abs(d) <= self.limit for d in self.independent_diffs)

    def as_dict(self) -> dict:
        return {
            "names": [self.name_a, self.name_b],
            "offsets": list(self.offsets),
            "shared_gap": self.gap,
            "limit": self.limit,
            "shared_diffs": list(self.shared_diffs),
            "independent_diffs": list(self.independent_diffs),
            "independent_worst": self.independent_worst,
            "shared_authorized": self.shared_authorized(),
            "independent_authorized": self.independent_authorized(),
        }


def calibrate_shared(
    name_a: int = 8,
    name_b: int = 9,
    offsets: Sequence[int] = SHARED_OFFSETS,
    limit: int = 1,
) -> SharedRecal:
    """同零点差：两件共用同一偏差时，量差恒为标称差。"""
    return SharedRecal(
        name_a=name_a,
        name_b=name_b,
        offsets=tuple(offsets),
        gap=name_b - name_a,
        limit=limit,
    )


# --------------------------------------------------------------------------
# 2. 一次复核封出的复合凭证（“可共用偏差范围 + 差量 + 授权”）
# --------------------------------------------------------------------------
class SealedKey:
    """隔离核定程序的一次性钥匙（仅在内部持有；绝不下发给柜面）。"""

    __slots__ = ("_tag",)

    def __init__(self, tag: str):
        self._tag = tag

    def __repr__(self) -> str:  # pragma: no cover - debug aid
        return "SealedKey(<内部核定料>)"


def _norm_pair(pair) -> Tuple[str, str]:
    a, b = pair
    if not (isinstance(a, str) and isinstance(b, str)) or a == b:
        raise ValueError(f"need two distinct named pieces, got {pair!r}")
    return (a, b) if a < b else (b, a)


class CompoundLoans:
    """一次复核后封给“柜内隔离核定程序”的可共用偏差范围 + 差量 + 授权。

    同一个共用零点差范围 ``[lo, hi]`` 适用于本轮全部已批准组合；每个组合只
    额外带一个名义差 ``gap``。因为 ``(b+d)-(a+d)`` 与 d 无关，差值保证只依赖
    ``gap``，与共用范围宽度无关——这正是“同一次偏差”的全部内容。

    对外（无钥匙）：

    * ``reconstruct`` 抛 ``PermissionError``：没有核定料无法自解释保证；
    * ``approve`` 只回答“是否在已批准集合内”，未批准组合得不到任何差量；
    * ``individual_value`` 永远拒绝：倒推不出任何单件原始值。
    """

    def __init__(
        self,
        *,
        bounds: Tuple[int, int],
        gaps: Mapping[Tuple[str, str], int],
        limit: int,
        key: Optional[SealedKey] = None,
    ):
        lo, hi = bounds
        if lo > hi:
            raise ValueError("bounds must be lo <= hi")
        if limit < 0:
            raise ValueError("limit must be >= 0")
        self._lo, self._hi = int(lo), int(hi)
        self._limit = int(limit)
        self._gaps: Dict[Tuple[str, str], int] = {}
        for pair, g in gaps.items():
            self._gaps[_norm_pair(pair)] = int(g)
        self._key = key if key is not None else SealedKey("sealed")

    # -- 公开只读面（安全，可给柜面）-------------------------------------
    @property
    def bounds(self) -> Tuple[int, int]:
        return (self._lo, self._hi)

    @property
    def limit(self) -> int:
        return self._limit

    def approve(self, pair) -> bool:
        try:
            return _norm_pair(pair) in self._gaps
        except ValueError:
            return False

    def approved_pairs(self) -> Tuple[Tuple[str, str], ...]:
        return tuple(sorted(self._gaps))

    # -- 隔离核定程序（持钥匙者）-----------------------------------------
    def reconstruct(self, pair, *, key: SealedKey) -> dict:
        """按被选中的组合重建保证：共享范围里同一次偏差相消，差恒为 gap。"""
        if key is not self._key:
            raise PermissionError("仅在柜内隔离核定程序中可用")
        norm = _norm_pair(pair)
        if norm not in self._gaps:
            raise PermissionError("组合未获批准")
        gap = self._gaps[norm]
        return {
            "pair": list(norm),
            "basis": "shared-offset-compound",
            "bounds": [self._lo, self._hi],
            "gap": gap,
            "worst_case_diff": abs(gap),
            "limit": self._limit,
            "authorized": abs(gap) <= self._limit,
        }

    def individual_value(self, piece_id: str):
        """永不提供单件原始值。"""
        raise PermissionError("柜面无权查阅单根量杆的原始读数")

    def advise(self, pair) -> None:
        """不提供未批准组合的任何核定材料。"""
        raise PermissionError("不提供未批准组合的核定材料")


# --------------------------------------------------------------------------
# 3. 逐对台账 + 消耗式领取
# --------------------------------------------------------------------------
class NotPermitted(Exception):
    """柜面请求的组合不在检测间台账内 / 行使条件不满足。"""


@dataclass(frozen=True)
class _PairPermit:
    pair: Tuple[str, str]
    diff_bound: int   # 共架同零点下差的最坏幅度 |gap|
    order_cap: int    # 台账承认的订单授权上限
    basis: str


class PermitBook:
    """检测间停机前逐对核出的“允许配货组合”台账（可核材料）。

    两条登记路径：

    * ``register_shared`` —— 逐对登记（每一对占用一次复核）：
      共架同零点，差恒为 ``gap``，要求 ``|gap| <= order_cap <= limit``。
      这条对应“消耗当班第二次复核来覆盖每个许可组合”。
    * ``register_compound`` —— 用一次复核封出的 :class:`CompoundLoans`
      覆盖本轮全部已批准组合；台账据此重建每对的差量。

    柜员只能：查台账里 **有** 的组合，按真实存货消耗式交割。
    台账不记录单件原始读数；组合之外一律拒答。
    """

    def __init__(self, instrument: str = "共架量差复核", reviews_cap: int = 2):
        self.instrument = instrument
        self._permits: Dict[Tuple[str, str], _PairPermit] = {}
        self._reviews_used = 0
        self._reviews_cap = int(reviews_cap)
        self._sealed: Optional[CompoundLoans] = None
        self._issued_serials: set = set()

    @staticmethod
    def _norm(pair) -> Tuple[str, str]:
        return _norm_pair(pair)

    @property
    def reviews_used(self) -> int:
        return self._reviews_used

    @property
    def reviews_left(self) -> int:
        return self._reviews_cap - self._reviews_used

    # -- 检测间（离线前）-------------------------------------------------
    def register_shared(self, pair, *, gap: int, order_cap: int, limit: int = 1) -> _PairPermit:
        """逐对登记一对共架件；占用一次复核。"""
        if self.reviews_left <= 0:
            raise NotPermitted("当班复核次数已用尽")
        norm = self._norm(pair)
        g, cap, lim = int(gap), int(order_cap), int(limit)
        if abs(g) > lim:
            raise NotPermitted(f"共架量差 {g} 超出承认界限 {lim}")
        if not (abs(g) <= cap <= lim):
            raise NotPermitted(f"订单授权上限 {cap} 须落在 [|gap|, {lim}]")
        permit = _PairPermit(norm, abs(g), cap, "shared-same-offset")
        self._permits[norm] = permit
        self._reviews_used += 1
        return permit

    def register_compound(self, loans: CompoundLoans, *, reviews: int = 1) -> Tuple[Tuple[str, str], ...]:
        """用一次复核封出的复合凭证覆盖本轮全部已批准组合。"""
        if self._sealed is not None:
            raise NotPermitted("本轮复合凭证已封定，不得重复登记")
        if self.reviews_left < int(reviews):
            raise NotPermitted("当班复核次数不足")
        self._sealed = loans
        self._reviews_used += int(reviews)
        for pair in loans.approved_pairs():
            rec = loans.reconstruct(pair, key=loans._key)  # noqa: SLF001
            if not rec["authorized"]:
                raise NotPermitted(f"组合 {pair} 无法给出保证")
            if pair in self._permits:
                raise NotPermitted(f"组合 {pair} 与既有逐对登记冲突")
            self._permits[pair] = _PairPermit(
                pair, int(rec["worst_case_diff"]), int(loans.limit), "sealed-compound"
            )
        return tuple(sorted(self._permits))

    def register_table(
        self, rows: Iterable[Tuple[Tuple[str, str], int, int]], *, limit: int = 1
    ) -> Tuple[Tuple[str, str], ...]:
        """检测间逐对核出差值保证、再用 **一次** 复核覆盖全部许可组合。

        ``rows`` 每项为 ``(pair, gap, order_cap)``，均为检测间逐对核出的结果。
        这一次登记 **只消耗一次** 复核，覆盖本表所有组合；这是“消耗当班第二次
        复核来覆盖每个许可组合”的那一路。
        """
        if self.reviews_left <= 0:
            raise NotPermitted("当班复核次数已用尽")
        staged: Dict[Tuple[str, str], _PairPermit] = {}
        for pair, gap, order_cap in rows:
            norm = self._norm(pair)
            g, cap, lim = int(gap), int(order_cap), int(limit)
            if abs(g) > lim:
                raise NotPermitted(f"组合 {norm} 量差 {g} 超出承认界限 {lim}")
            if not (abs(g) <= cap <= lim):
                raise NotPermitted(f"组合 {norm} 授权上限 {cap} 须落在 [|gap|, {lim}]")
            if norm in self._permits or norm in staged:
                raise NotPermitted(f"组合 {norm} 重复登记")
            staged[norm] = _PairPermit(norm, abs(g), cap, "shared-same-offset")
        # 整表一次复核成功后原子落账。
        self._permits.update(staged)
        self._reviews_used += 1
        return tuple(sorted(self._permits))

    # -- 柜面（只读，受控）-----------------------------------------------
    def permits(self, pair) -> bool:
        try:
            return self._norm(pair) in self._permits
        except ValueError:
            return False

    def allowed_pairs(self) -> Tuple[Tuple[str, str], ...]:
        return tuple(sorted(self._permits))

    def diff_bound_for(self, pair) -> int:
        norm = self._norm(pair)
        if norm not in self._permits:
            raise NotPermitted("组合未获许可")
        return self._permits[norm].diff_bound

    def basis_for(self, pair) -> str:
        norm = self._norm(pair)
        if norm not in self._permits:
            raise NotPermitted("组合未获许可")
        return self._permits[norm].basis

    def sealed_check(self, pair, *, key: SealedKey) -> dict:
        """柜内隔离核定程序：用封下的料按被选组合重建（不经单件读数）。"""
        if self._sealed is None:
            raise NotPermitted("本轮未封复合凭证")
        return self._sealed.reconstruct(pair, key=key)

    def sealed_key(self) -> SealedKey:
        """仅柜内隔离核定程序可取的钥匙（本模拟中由检测间一并移交）。"""
        if self._sealed is None:
            raise NotPermitted("本轮未封复合凭证")
        return self._sealed._key  # noqa: SLF001

    # -- 交割完整性 ------------------------------------------------------
    def validate_issue(
        self,
        pair,
        *,
        stock: Sequence[str],
        held: Sequence[str],
        grant: int,
    ) -> Tuple[str, str, str]:
        """柜员用真实存货办理交割；返回 (件号甲, 件号乙, serial)。

        * 组合须已许可；
        * 两件须都在真实存货里且都未被领走；
        * 所请授权 ``grant`` 须覆盖该对的差量最坏幅度（``diff_bound <= grant``），
          且不超过台账对该对的订单授权上限；
        * serial 只由本轮件号派生并登记占用，不能外部携带/重放。
        """
        norm = self._norm(pair)
        if norm not in self._permits:
            raise NotPermitted("组合未获许可")
        permit = self._permits[norm]
        grant = int(grant)
        if grant < permit.diff_bound:
            raise NotPermitted(f"授权 {grant} 不足以覆盖量差最坏幅度 {permit.diff_bound}")
        if grant > permit.order_cap:
            raise NotPermitted(f"授权 {grant} 超出台账承认上限 {permit.order_cap}")
        stock_set, held_set = set(stock), set(held)
        for pid in norm:
            if pid not in stock_set:
                raise NotPermitted(f"件号 {pid} 不在真实存货中")
            if pid in held_set:
                raise NotPermitted(f"件号 {pid} 已被领走")
        serial = f"SC-{norm[0]}+{norm[1]}-R{self._reviews_used}"
        if serial in self._issued_serials:
            raise NotPermitted("该对件已交割（serial 已占用）")
        self._issued_serials.add(serial)
        return norm[0], norm[1], serial


@dataclass
class Receipt:
    """配套回执：独立核对后签发。"""

    serial: str
    pair: Tuple[str, str]
    instrument: str
    basis: str
    grant: int
    recheck: dict
    review_tag: int = 0

    def as_dict(self) -> dict:
        return {
            "serial": self.serial,
            "pair": list(self.pair),
            "instrument": self.instrument,
            "basis": self.basis,
            "grant": self.grant,
            "review_tag": self.review_tag,
            "recheck": self.recheck,
        }


def issue_receipt(
    book: PermitBook,
    pair,
    *,
    stock: Sequence[str],
    held: Sequence[str],
    grant: int,
) -> Receipt:
    """柜面交割并留一张独立核对过的配套回执。"""
    norm = book._norm(pair)  # noqa: SLF001
    a, b, serial = book.validate_issue(
        pair, stock=stock, held=held, grant=grant
    )
    diff_bound = book.diff_bound_for(norm)
    basis = book.basis_for(norm)
    # 独立核对：回执里重建的“差量幅度 ≤ 授权 ≤ 台账上限”必须自洽，
    # 且两件确实取自真实存货、未被领走。
    permit = book._permits[norm]  # noqa: SLF001
    recheck = {
        "diff_bound_within_grant": diff_bound <= int(grant),
        "grant_within_cap": int(grant) <= permit.order_cap,
        "stock_ok": all(p in set(stock) for p in norm),
        "unheld": all(p not in set(held) for p in norm),
    }
    recheck["ok"] = all(recheck.values())
    return Receipt(serial, norm, book.instrument, basis, int(grant), recheck, book.reviews_used)


def verify_receipt(book: PermitBook, receipt: Receipt, *, stock: Sequence[str]) -> bool:
    """独立核对一张回执：只凭台账公开面与真实存货，不接触单件读数。

    检查项：
    * 组合仍在本轮台账内，且 basis 与台账一致；
    * 授权覆盖该对的差量最坏幅度，又不超过台账承认上限；
    * 两件都在真实存货里；
    * 回执自带的 recheck 全过，且 serial 形状与件号/复核序号对得上。
    """
    pair = receipt.pair
    if not book.permits(pair):
        return False
    if book.basis_for(pair) != receipt.basis:
        return False
    bound = book.diff_bound_for(pair)
    permit = book._permits[book._norm(pair)]  # noqa: SLF001
    if not (bound <= receipt.grant <= permit.order_cap):
        return False
    if not all(p in set(stock) for p in pair):
        return False
    if not receipt.recheck.get("ok"):
        return False
    expected = f"SC-{pair[0]}+{pair[1]}-R{receipt.review_tag}"
    return receipt.serial == expected
