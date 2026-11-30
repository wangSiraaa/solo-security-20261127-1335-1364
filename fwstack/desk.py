"""板边受理处：按事件服务合同与账位发接件凭据，调用解释器兑付，按原名回执销账。

受理处不自己跑固件，它只做受理与记账：

- 来源核准：观察口（运行模式）必须先按格登记预约，申请落在已登记的格内才受理；
- 账位：每级每格的正单保证是一格账位（slot 全局唯一），已应答没完成的保证
  跨格不回收，新来者领不走；同一保证不得重复出让；
- 凭据：受理结果发接件凭据（accepted / waitlisted / rejected）；
- 兑付：获准的单子交给解释器在课表上真实回放，按原名下的回执查清办完还是候补；
- 两种政策：static 各抢占路径的保证互不挪用（迟来的普通候补多等）；
  credit 用两格账位管理跨期占用与可归还的共享信用（普通补单可借紧急余量，
  紧急件到达即收回）。
"""
from __future__ import annotations

from dataclasses import dataclass

from .contract import ServiceContract
from .interpreter import ReplayResult, replay
from .model import HIGH, LOW

STATIC = "static"      # 静态留出互不挪用的保证
CREDIT = "credit"      # 两格账位 + 可归还的共享信用
POLICIES = (STATIC, CREDIT)

# 申请种类
REGULAR = "regular"    # 正单：占本等级本格基本份额
TOPUP = "topup"        # 普通补单：超出基本份额，只能获候补

# 凭据/回执状态
ACCEPTED = "accepted"
WAITLISTED = "waitlisted"
REJECTED = "rejected"
SERVED = "served"      # 办完
PENDING = "pending"    # 候补（待办）


@dataclass
class Request:
    name: str          # 原名：回执登记在它名下
    port: str          # 观察口（运行模式名）
    level: str         # high=紧急 / low=普通
    at: int            # 绝对到达时刻（us）
    kind: str = REGULAR


@dataclass
class Guarantee:
    """一份已许出的保证（账位上的一格）。翻页不回收，兑付完成才销账。"""
    slot: str
    level: str
    home_period: int
    request: str
    occupies_until: int          # 处理预算保留到该时刻（合同最坏响应上界）
    state: str = "promised"      # promised / fulfilled


@dataclass
class Token:
    """接件凭据。"""
    request: str
    status: str                  # accepted / waitlisted / rejected
    period: int
    slot: str | None = None      # 许出的账位（候补/拒绝为 None）
    credit: str | None = None    # 信用政策下抵押的紧急余量账位
    reason: str = ""


@dataclass
class Receipt:
    """原名下的回执：办完（served）还是候补（pending）。"""
    request: str
    state: str                   # served / pending
    detail: str
    arrival: int | None = None
    started: int | None = None
    finished: int | None = None
    response: int | None = None


class AcceptanceDesk:
    def __init__(self, cfg: dict, contract: ServiceContract,
                 policy: str = STATIC, base_dir: str = "."):
        if policy not in POLICIES:
            raise ValueError(f"未知受理政策 {policy!r}，可选 {POLICIES}")
        self.cfg = cfg
        self.contract = contract
        self.policy = policy
        self.base_dir = base_dir
        self.period = contract.period_us
        self.ports: dict[str, set[int]] = {}       # 观察口 -> 已登记预约的格号
        self.guarantees: list[Guarantee] = []
        self.tokens: dict[str, Token] = {}
        self.requests: dict[str, Request] = {}
        self.credits: dict[str, str] = {}          # 候补单名 -> 抵押的紧急余量账位
        self.replays: dict[str, ReplayResult] = {} # 观察口 -> 最近一次回放

    # ------------------------------------------------------------------ 登记
    def register_port(self, port: str, *periods: int) -> None:
        """观察口按格登记预约；只有落在已登记格内的申请才会被受理。"""
        if port not in self.cfg["modes"]:
            raise ValueError(
                f"观察口 {port!r} 不在交付配置的模式里，可选 {sorted(self.cfg['modes'])}"
            )
        self.ports.setdefault(port, set()).update(periods)

    # ------------------------------------------------------------------ 账位
    def _live(self, level: str, period: int) -> list[Guarantee]:
        """影响指定格的在途保证：本格新单 + 上一格跨过来的未还预算。"""
        out = []
        for g in self.guarantees:
            if g.level != level or g.state == "fulfilled":
                continue
            if g.home_period == period:
                out.append(g)
            elif g.home_period < period and g.occupies_until > period * self.period:
                out.append(g)                      # 跨期占用：预算还没还掉
        return out

    def _free_slots(self, level: str, period: int) -> int:
        bound = self.contract.level(level).arrivals_per_period
        return bound - len(self._live(level, period))

    def _new_slot(self, level: str, period: int) -> str:
        taken = {g.slot for g in self.guarantees}
        idx = 0
        while f"{level}#{idx}@p{period}" in taken:
            idx += 1
        return f"{level}#{idx}@p{period}"

    def _urgent_outstanding(self, period: int) -> bool:
        return bool(self._live(HIGH, period))

    # ------------------------------------------------------------------ 受理
    def submit(self, req: Request) -> Token:
        """受理一笔申请，发接件凭据。"""
        if req.name in self.tokens:
            raise ValueError(f"申请 {req.name!r} 已提交过，同一保证不得重复出让")
        p = req.at // self.period
        tok = self._admit(req, p)
        self.tokens[req.name] = tok
        self.requests[req.name] = req
        return tok

    def _admit(self, req: Request, p: int) -> Token:
        # 来源核准：观察口必须登记了该格的预约
        if p not in self.ports.get(req.port, set()):
            return Token(req.name, REJECTED, p,
                         reason=f"观察口 {req.port} 未登记第 {p} 格预约，来源未核准")
        if req.level not in (HIGH, LOW):
            return Token(req.name, REJECTED, p, reason=f"等级 {req.level!r} 非法")
        lc = self.contract.level(req.level)
        if req.kind == REGULAR:
            if self._free_slots(req.level, p) >= 1:
                slot = self._new_slot(req.level, p)
                self.guarantees.append(Guarantee(
                    slot, req.level, p, req.name, lc.occupies_until(req.at)))
                return Token(req.name, ACCEPTED, p, slot=slot,
                             reason=f"第 {p} 格 {req.level} 账位 {slot} 已许出，"
                                    f"预算保留至 {lc.occupies_until(req.at)}us")
            carries = [g for g in self._live(req.level, p)
                       if g.home_period < p]
            why = (f"（含上一格跨期占用 {', '.join(g.slot + ':' + g.request for g in carries)}）"
                   if carries else "")
            return Token(req.name, WAITLISTED, p,
                         reason=f"第 {p} 格 {req.level} 账位已许完{why}，挪到待办")
        if req.kind == TOPUP:
            if req.level != LOW:
                return Token(req.name, REJECTED, p,
                             reason="补单仅限普通等级，紧急件都有独立期限、按正单受理")
            if self._urgent_outstanding(p):
                return Token(req.name, WAITLISTED, p,
                             reason="观察口有未处理的紧急件，普通补单仅登记候补")
            if self.policy == CREDIT:
                collateral = self._lend_credit(p)
                if collateral is not None:
                    self.credits[req.name] = collateral
                    return Token(req.name, WAITLISTED, p, credit=collateral,
                                 reason=f"借紧急余量账位 {collateral} 的可归还信用，"
                                        "紧急件到达即收回")
            return Token(req.name, WAITLISTED, p,
                         reason="静态政策下各等级保证互不挪用，普通候补等本等级未来份额")
        return Token(req.name, REJECTED, p, reason=f"未知申请种类 {req.kind!r}")

    # ------------------------------------------------------------------ 信用
    def _lend_credit(self, p: int) -> str | None:
        """借出一格紧急余量作可归还信用；严格限制同一保证重复出让。

        借出后本格紧急账位必须仍留有余量（紧急件随时可能到达），且整格
        最坏占用加上补单处理后仍不超课表周期，否则不借。
        """
        hi = self.contract.level(HIGH)
        lo = self.contract.level(LOW)
        committed = len(self._live(HIGH, p)) + sum(
            1 for c in self.credits.values() if c.endswith(f"@p{p}"))
        if hi.arrivals_per_period - committed < 2:   # 借 1 格后至少还留 1 格
            return None
        if self.contract.period_load_us + lo.service_us > self.period:
            return None
        return f"credit:{self._new_slot(HIGH, p)}"

    def _reconcile_credit(self) -> None:
        """兑付前收回被紧急件挤占的信用（可归还：紧急正单优先）。"""
        hi = self.contract.level(HIGH)
        by_period: dict[int, list[str]] = {}
        for name, collateral in self.credits.items():
            p = int(collateral.rsplit("@p", 1)[1])
            by_period.setdefault(p, []).append(name)
        for p, names in by_period.items():
            while (len(self._live(HIGH, p)) + len(names)
                   > hi.arrivals_per_period - 1 and names):
                dropped = names.pop()                # 收回最新借出的一格
                del self.credits[dropped]
                tok = self.tokens[dropped]
                self.tokens[dropped] = Token(
                    tok.request, WAITLISTED, tok.period,
                    reason="紧急件领走了抵押的账位，信用已收回，补单回到待办")

    # ------------------------------------------------------------------ 兑付
    def _submittable(self) -> list[Request]:
        out = []
        for name, tok in self.tokens.items():
            if tok.status == ACCEPTED or (tok.status == WAITLISTED
                                          and name in self.credits):
                out.append(self.requests[name])
        return sorted(out, key=lambda r: (r.at, r.name))

    def run(self) -> dict[str, Receipt]:
        """把获准的单子交解释器在课表上兑付，按原名回执销账。"""
        self._reconcile_credit()
        receipts: dict[str, Receipt] = {}
        by_port: dict[str, list[Request]] = {}
        for req in self._submittable():
            by_port.setdefault(req.port, []).append(req)

        for port, reqs in by_port.items():
            events = [{"at": r.at, "level": r.level} for r in reqs]
            periods = max(r.at // self.period for r in reqs) + 1
            allow: dict[tuple[str, int], int] = {}
            for r in reqs:
                if r.name in self.credits:
                    key = (r.level, r.at // self.period)
                    allow[key] = allow.get(key, 0) + 1
            rep = replay(self.cfg, events, mode=port, periods=periods,
                         base_dir=self.base_dir, credit_allow=allow or None)
            self.replays[port] = rep
            for req, rec in zip(reqs, rep.records):
                tok = self.tokens[req.name]
                if rec.state == "served":
                    receipts[req.name] = Receipt(
                        req.name, SERVED,
                        f"凭据 {tok.slot or tok.credit} 兑付完成",
                        rec.arrival, rec.started, rec.finished, rec.response)
                    self._settle(req.name)
                else:
                    receipts[req.name] = Receipt(
                        req.name, PENDING,
                        f"已交解释器但未兑付（{rec.state}），留在待办",
                        rec.arrival)

        for name, tok in self.tokens.items():
            if name in receipts:
                continue
            req = self.requests[name]
            receipts[name] = Receipt(req.name, PENDING,
                                     f"未交解释器：{tok.reason}", req.at)
        return receipts

    def _settle(self, name: str) -> None:
        """兑付完成：销账，归还占用的账位与信用。"""
        for g in self.guarantees:
            if g.request == name:
                g.state = "fulfilled"
        self.credits.pop(name, None)

    # ------------------------------------------------------------------ 查账
    def carries_into(self, period: int) -> list[Guarantee]:
        """第 period 格开始时仍在途的保证（上一格末尾没消掉的积压）。"""
        return [g for g in self.guarantees
                if g.state != "fulfilled"
                and g.home_period < period
                and g.occupies_until > period * self.period]

    def ledger(self) -> list[str]:
        """人读账位清单。"""
        lines = []
        for g in self.guarantees:
            state = "已销账" if g.state == "fulfilled" else "在途"
            lines.append(f"  账位 {g.slot:18s} -> {g.request:8s} "
                         f"预算保留至 {g.occupies_until}us [{state}]")
        for name, collateral in self.credits.items():
            lines.append(f"  信用 {collateral:18s} -> {name:8s} [可归还]")
        return lines or ["  （账位全空）"]
