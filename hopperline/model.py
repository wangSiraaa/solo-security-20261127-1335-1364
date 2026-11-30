"""领域模型与签名消息封装。

角色与密钥（均为本地虚构）：

* ``LAB``       检测席：验签、认槽、按实际曲线读值后，针对真实批次与
                处理位置出具可查污染告示；
* ``SEG_*``     各输送段拥有者：对本段的进、出事件签名；
* ``HOPPER``    可拆料斗拥有者：对“过料斗 / 走旁路”的实际经过以及真实
                清洁回执签名；“待清洁”登记不是回执，不具切断效力；
* ``WORKSHOP``  馆内独立教育工坊：按到货顺序消费告示，执行可查挂起 /
                领取；
* ``CUSTODIAN`` 保管人员：凭原告示查询未回收件，区分“确定没过料斗”与
                “未取得完整经过依据”的袋子。

任何判定都只接受 :class:`SignedEnvelope` 内、经对应角色密钥验签的载荷；
名义线路名与探头编号从不作为路由依据。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional, Tuple

from .crypto import mac, verify_mac

# ---------------------------------------------------------------------------
# 角色与固定拓扑
# ---------------------------------------------------------------------------

LAB = "LAB"                 # 检测席（告示出具方）
HOPPER_OWNER = "HOPPER"     # 可拆料斗拥有者
WORKSHOP_OWNER = "WORKSHOP"  # 独立教育工坊
CUSTODIAN = "CUSTODIAN"     # 保管人员

# 三条输送支路：乙线名义上经过共用料斗，甲、丙各有旁道。
# 名义标签只是名称；袋子实际走哪条路由签名转运事实决定。
LINE_JIA = "LINE_JIA"
LINE_YI = "LINE_YI"
LINE_BING = "LINE_BING"
NOMINAL_LINES = (LINE_JIA, LINE_YI, LINE_BING)

# 关键资源与处理位置
HOPPER = "HOPPER-H1"           # 同一个可拆料斗
BYPASS = "BYPASS-B1"           # 物理旁路（终止传播凭单所在地）
WORKSHOP = "WORKSHOP-W1"       # 教育工坊（终点）

# 事件类型
EVT_ARRIVAL = "arrival"                 # 实到回单（三格运抵工坊前的段交接）
EVT_TRANSFER = "transfer"               # 段内进/出
EVT_HOPPER_PASS = "hopper_pass"         # 实际过料斗
EVT_BYPASS_PASS = "bypass_pass"         # 实际走物理旁路（须有物理凭单）
EVT_CLEAN_PENDING = "clean_pending"     # “待清洁”登记：空时间，不切断
EVT_CLEAN_RECEIPT = "clean_receipt"     # 真实清洁回执：切断前后批
EVT_NOTICE = "contamination_notice"     # 污染告示


class Route(str, Enum):
    """袋子对关键资源的实际路由，只由签名事实推出。"""

    HOPPER = "hopper"
    BYPASS = "bypass"
    UNKNOWN = "unknown"      # 未取得完整经过依据


class Verdict(str, Enum):
    """核算结论。只有 CLEAR 允许领取；其余一律挂起。"""

    AFFECTED = "affected"        # 有证据证明落在污染窗内
    UNRESOLVED = "unresolved"    # 依据不足，fail-closed，尚待发回
    CLEAR = "clear"              # 旁路凭单或清洁后且无新告示，可领用


# ---------------------------------------------------------------------------
# 签名信封
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SignedEnvelope:
    """带角色签名的消息信封。

    ``signer`` 是签发角色名；验签时调用方必须同时核对该角色是否有权
    签发该类载荷（见 :func:`qualified_payload`），防止越权签名。
    """

    signer: str
    payload: Dict[str, Any]
    tag: str

    def as_dict(self) -> Dict[str, Any]:
        return {"signer": self.signer, "payload": self.payload, "tag": self.tag}


class KeyBook:
    """角色密钥簿：本地虚构密钥的登记与验签。"""

    def __init__(self) -> None:
        # 演示用固定密钥簿；真实系统中每方自持私钥。
        self._keys: Dict[str, bytes] = {}

    def issue(self, role: str) -> bytes:
        import secrets

        key = secrets.token_bytes(32)
        self._keys[role] = key
        return key

    def key_of(self, role: str) -> bytes:
        return self._keys[role]

    def knows(self, role: str) -> bool:
        return role in self._keys

    def sign(self, role: str, payload: Dict[str, Any]) -> SignedEnvelope:
        if role not in self._keys:
            raise KeyError(f"未登记角色 {role}，无权签名")
        return SignedEnvelope(signer=role, payload=dict(payload), tag=mac(self._keys[role], payload))

    def verify(self, env: SignedEnvelope) -> bool:
        key = self._keys.get(env.signer)
        if key is None:
            return False
        return verify_mac(key, env.payload, env.tag)


# 每类事件的法定签发方；越权签名的事实不具资格。
AUTHORIZED_SIGNERS: Dict[str, Tuple[str, ...]] = {
    EVT_ARRIVAL: (WORKSHOP_OWNER,),
    EVT_TRANSFER: ("SEG_JIA", "SEG_YI", "SEG_BING"),
    EVT_HOPPER_PASS: (HOPPER_OWNER,),
    EVT_BYPASS_PASS: (HOPPER_OWNER,),
    EVT_CLEAN_PENDING: (HOPPER_OWNER,),
    EVT_CLEAN_RECEIPT: (HOPPER_OWNER,),
    EVT_NOTICE: (LAB,),
}


def qualified(book: KeyBook, env: SignedEnvelope) -> bool:
    """信封是否“合格”：签名有效、角色已登记、且该角色有权签此类载荷。"""

    if not book.knows(env.signer) or not book.verify(env):
        return False
    kind = env.payload.get("kind")
    return env.signer in AUTHORIZED_SIGNERS.get(kind, ())


# ---------------------------------------------------------------------------
# 载荷构造助手（统一字段，便于规范化与复核）
# ---------------------------------------------------------------------------

def _bag_event(kind: str, bag_id: str, seq: int, location: str, **extra: Any) -> Dict[str, Any]:
    body = {"kind": kind, "bag_id": bag_id, "seq": seq, "location": location}
    body.update(extra)
    return body


def arrival(bag_id: str, seq: int, location: str = WORKSHOP, round_id: str = "R1") -> Dict[str, Any]:
    """实到回单载荷。"""

    return _bag_event(EVT_ARRIVAL, bag_id, seq, location, round_id=round_id)


def transfer(bag_id: str, seq: int, line: str, frm: str, to: str,
             round_id: str = "R1", probe_id: Optional[str] = None) -> Dict[str, Any]:
    """段内进/出载荷。``probe_id`` 仅作展示，从不参与路由判定。"""

    return _bag_event(EVT_TRANSFER, bag_id, seq, to, line=line, frm=frm,
                      round_id=round_id, probe_id=probe_id)


def hopper_pass(bag_id: str, seq: int, round_id: str = "R1",
                nominal_line: Optional[str] = None) -> Dict[str, Any]:
    """实际经过共用料斗的签名事实（料斗拥有者签发）。"""

    return _bag_event(EVT_HOPPER_PASS, bag_id, seq, HOPPER,
                      round_id=round_id, nominal_line=nominal_line)


def bypass_pass(bag_id: str, seq: int, round_id: str = "R1",
                voucher: Optional[str] = None) -> Dict[str, Any]:
    """实际走物理旁路；必须携带物理旁路凭单号。

    显式传 ``voucher=None`` 时载荷中保留 ``voucher: None``，用于演练
    “凭单不完整”的退化输入，资格校验之外由路由层判为依据不足。
    """

    return _bag_event(EVT_BYPASS_PASS, bag_id, seq, BYPASS,
                      round_id=round_id, voucher=voucher)


def clean_pending(seq: int, round_id: str = "R1") -> Dict[str, Any]:
    """“待清洁”登记：记录空时间，不是清洁，不切断窗口。"""

    return {"kind": EVT_CLEAN_PENDING, "seq": seq, "location": HOPPER, "round_id": round_id}


def clean_receipt(seq: int, round_id: str = "R1", receipt: Optional[str] = None) -> Dict[str, Any]:
    """真实清洁回执：料斗拥有者签发，切断其前后批。"""

    return {
        "kind": EVT_CLEAN_RECEIPT,
        "seq": seq,
        "location": HOPPER,
        "round_id": round_id,
        "receipt": receipt or f"CLEAN-{round_id}-{seq}",
    }


def notice(notice_id: str, round_id: str, bag_id: str, location: str, seq: int,
           batch_id: str) -> Dict[str, Any]:
    """检测席出具的污染告示：绑定真实批次与处理位置，可查。"""

    return {
        "kind": EVT_NOTICE,
        "notice_id": notice_id,
        "round_id": round_id,
        "bag_id": bag_id,
        "location": location,
        "seq": seq,
        "batch_id": batch_id,
    }


@dataclass(frozen=True)
class Fact:
    """经资格校验后的事实（保留原信封以便复核来源）。"""

    env: SignedEnvelope

    @property
    def payload(self) -> Dict[str, Any]:
        return self.env.payload

    @property
    def kind(self) -> str:
        return self.env.payload["kind"]

    @property
    def seq(self) -> int:
        return self.env.payload["seq"]


@dataclass
class Ledger:
    """不可变事实账本：只收录合格信封，按 ``seq`` 排序回放。"""

    book: KeyBook
    facts: list = field(default_factory=list)
    _rejected: list = field(default_factory=list)

    def ingest(self, env: SignedEnvelope) -> bool:
        """收录一条事实；不合格（坏签/越权/重号）则拒收并留痕。

        物理事实（转运/过斗/旁路/清洁/到货）的 ``(kind, seq)`` 必须唯一；
        污染告示允许检测席就同一处理位置、同一序号出具修订版本，以
        ``notice_id`` 区分版本，故告示按 ``notice_id`` 去重。
        """

        if not qualified(self.book, env):
            self._rejected.append(env)
            return False
        kind = env.payload.get("kind")
        if kind == EVT_NOTICE:
            nid = env.payload.get("notice_id")
            if any(f.kind == EVT_NOTICE and f.env.payload.get("notice_id") == nid
                   for f in self.facts):
                self._rejected.append(env)
                return False
        elif any(f.env.payload.get("seq") == env.payload.get("seq") and f.kind == kind
                 for f in self.facts):
            self._rejected.append(env)
            return False
        self.facts.append(Fact(env))
        self.facts.sort(key=lambda f: (f.seq, f.kind))
        return True

    @property
    def rejected(self) -> list:
        return list(self._rejected)

    def by_kind(self, kind: str) -> list:
        return [f for f in self.facts if f.kind == kind]

    def bag_facts(self, bag_id: str) -> list:
        return [f for f in self.facts if f.payload.get("bag_id") == bag_id]
