"""信封、两席独立寄送目录、单一合同与馆内发行台账。

边界设计：
- 片身（Share.grid）不含任何标记；版次、寄片号、席位和“以片框标齐”的提示
  只印在信封外部，信封不拆就看不到片，拆封前先对版，串单/旧版整片拒收，
  保管人不会见到别单或别版的多余材料。
- 随件寄送目录只登记版式、寄片号、画布尺寸与版次，不含承诺、密图或校准量。
- 合同每单只有一份，收件室持有：承诺哈希、所需设备能力、（数字片的）校准
  置换；馆外复验只靠收到的两片 + 设备实读 + 合同承诺，不回馆内发行目录。
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import hashlib
import random
from typing import Sequence

from .grids import Grid, Share, ShareKind
from .split import commitment_of, make_digital_pair, make_visual_pair


class EnvelopeError(Exception):
    """拆封前对版失败：信封保持封口，按异常回单处理。"""


@dataclass(frozen=True)
class Mailer:
    """一片与其寄片号；封入信封后保管人只能摸到信封、看不到片。"""

    mail_id: str
    order_id: str
    edition: int
    seat: int
    share: Share


@dataclass(frozen=True)
class Envelope:
    order_id: str
    edition: int
    seat: int
    kind: ShareKind
    width: int
    height: int
    mail_id: str
    sealed: bool = True
    _contents: Mailer | None = field(default=None, repr=False, compare=False)

    @property
    def label(self) -> dict:
        """信封外可见的全部信息：路由、版式、尺寸、标齐提示。"""

        return {
            "order_id": self.order_id,
            "edition": self.edition,
            "seat": self.seat,
            "kind": self.kind.value,
            "canvas_width": self.width,
            "canvas_height": self.height,
            "mail_id": self.mail_id,
            "alignment": "frame" if self.kind is ShareKind.VISUAL else "dual_head",
        }


@dataclass(frozen=True)
class CatalogEntry:
    mail_id: str
    order_id: str
    edition: int
    seat: int
    kind: ShareKind
    width: int
    height: int
    state: str  # active / revoked


class MailingCatalog:
    """一席保管人的随件目录：只记版式、寄片号、画布尺寸与版次状态。"""

    def __init__(self, seat: int):
        self.seat = seat
        self._entries: dict[str, CatalogEntry] = {}

    def record(self, mailer: Mailer) -> None:
        if mailer.seat != self.seat:
            raise ValueError(f"catalog for seat {self.seat} refuses seat {mailer.seat} mailer")
        self._entries[mailer.mail_id] = CatalogEntry(
            mail_id=mailer.mail_id,
            order_id=mailer.order_id,
            edition=mailer.edition,
            seat=mailer.seat,
            kind=mailer.share.kind,
            width=mailer.share.grid.width,
            height=mailer.share.grid.height,
            state="active",
        )

    def revoke(self, mail_id: str) -> None:
        entry = self._entries[mail_id]
        self._entries[mail_id] = CatalogEntry(**{**entry.__dict__, "state": "revoked"})

    def lookup(self, mail_id: str) -> CatalogEntry:
        return self._entries[mail_id]

    def entries(self) -> list[CatalogEntry]:
        return [self._entries[k] for k in sorted(self._entries)]

    def __len__(self) -> int:
        return len(self._entries)


@dataclass(frozen=True)
class Contract:
    """一单一份的合同：收件室凭它验单，馆外拿不到原稿。"""

    order_id: str
    edition: int
    kind: ShareKind
    secret_width: int
    secret_height: int
    physical_width: int
    required_device: str  # lightbox / dual
    commitment: str
    mail_ids: tuple[str, str]
    permutation: tuple[int, ...] | None = None

    def expects_mail(self, mail_id: str, seat: int) -> bool:
        return seat in (1, 2) and self.mail_ids[seat - 1] == mail_id


def open_envelope(envelope: Envelope, contract: Contract, *, expected_seat: int) -> Mailer:
    """拆封前先对版；任何不符都拒收且保持封口，避免外泄多余材料。"""

    if not envelope.sealed or envelope._contents is None:
        raise EnvelopeError(f"{envelope.mail_id}: 信封已拆或为空，拒绝收件（信封不可复用）")
    if envelope.order_id != contract.order_id:
        raise EnvelopeError(
            f"串单：信封属 {envelope.order_id}，合同是 {contract.order_id}，原件退回不拆"
        )
    if envelope.edition != contract.edition:
        raise EnvelopeError(
            f"旧版/错版：信封第 {envelope.edition} 版，合同当前第 {contract.edition} 版，不拆封"
        )
    if envelope.seat != expected_seat:
        raise EnvelopeError(f"席位不符：信封标第 {envelope.seat} 席，该位应到第 {expected_seat} 席")
    if envelope.kind != contract.kind:
        raise EnvelopeError("版式与合同不一致")
    if not contract.expects_mail(envelope.mail_id, expected_seat):
        raise EnvelopeError("寄片号不在本单合同内")
    # 对版通过才落封：返回已拆封的新信封对象，原件保持封口，不能二次投递。
    return replace(envelope, sealed=False)


class IssueLedger:
    """馆内发行目录：密图原稿只留在馆内，馆外复验不得读取本台账。"""

    def __init__(self) -> None:
        self._secrets: dict[str, Grid] = {}
        self._contracts: dict[tuple[str, int], Contract] = {}
        self._mailers: dict[str, Mailer] = {}
        self._envelopes: dict[str, Envelope] = {}
        self.catalogs: dict[int, MailingCatalog] = {1: MailingCatalog(1), 2: MailingCatalog(2)}

    # ---- 首发 ----
    def issue(
        self,
        order_id: str,
        secret: Grid,
        kind: ShareKind,
        rng: random.Random,
    ) -> tuple[Contract, Envelope, Envelope]:
        if order_id in self._secrets:
            raise ValueError(f"order {order_id} already issued; use reissue()")
        self._secrets[order_id] = secret
        return self._mint(order_id, secret, kind, rng, edition=1)

    # ---- 重发：旧版作废，重新掷随机量，寄新片、出新合同版次 ----
    def reissue(
        self,
        order_id: str,
        rng: random.Random,
    ) -> tuple[Contract, Envelope, Envelope]:
        secret = self._secrets[order_id]
        old_edition = max(e for o, e in self._contracts if o == order_id)
        old = self._contracts[(order_id, old_edition)]
        kind = old.kind
        for mail_id in old.mail_ids:
            seat = self._mailers[mail_id].seat
            self.catalogs[seat].revoke(mail_id)
        return self._mint(order_id, secret, kind, rng, edition=old_edition + 1)

    def _mint(
        self,
        order_id: str,
        secret: Grid,
        kind: ShareKind,
        rng: random.Random,
        *,
        edition: int,
    ) -> tuple[Contract, Envelope, Envelope]:
        mail_ids = tuple(self._new_mail_id(order_id, edition, seat, rng) for seat in (1, 2))
        permutation: tuple[int, ...] | None = None
        if kind is ShareKind.VISUAL:
            share_a, share_b = make_visual_pair(secret, mail_ids, rng)
            required = "lightbox"
            physical_width = 2 * secret.width
        else:
            permutation = tuple(rng.sample(range(secret.cells), secret.cells))
            share_a, share_b = make_digital_pair(secret, mail_ids, rng, permutation)
            required = "dual"
            physical_width = secret.width

        mailers = (
            Mailer(mail_ids[0], order_id, edition, 1, share_a),
            Mailer(mail_ids[1], order_id, edition, 2, share_b),
        )
        for mailer in mailers:
            self._mailers[mailer.mail_id] = mailer
            self.catalogs[mailer.seat].record(mailer)

        contract = Contract(
            order_id=order_id,
            edition=edition,
            kind=kind,
            secret_width=secret.width,
            secret_height=secret.height,
            physical_width=physical_width,
            required_device=required,
            commitment=commitment_of(secret),
            mail_ids=mail_ids,
            permutation=permutation,
        )
        self._contracts[(order_id, edition)] = contract

        envelopes = tuple(self._seal(mailer) for mailer in mailers)
        for env in envelopes:
            self._envelopes[env.mail_id] = env
        return contract, envelopes[0], envelopes[1]

    def _seal(self, mailer: Mailer) -> Envelope:
        grid = mailer.share.grid
        return Envelope(
            order_id=mailer.order_id,
            edition=mailer.edition,
            seat=mailer.seat,
            kind=mailer.share.kind,
            width=grid.width,
            height=grid.height,
            mail_id=mailer.mail_id,
            sealed=True,
            _contents=mailer,
        )

    def _new_mail_id(self, order_id: str, edition: int, seat: int, rng: random.Random) -> str:
        nonce = f"{order_id}|{edition}|{seat}|{rng.getrandbits(64)}".encode("utf-8")
        return "mail_" + hashlib.sha256(nonce).hexdigest()[:12]

    # ---- 馆内查询（收件室不允许调用）----
    def current_contract(self, order_id: str) -> Contract:
        edition = max(e for o, e in self._contracts if o == order_id)
        return self._contracts[(order_id, edition)]

    def secret_for_audit(self, order_id: str) -> Grid:
        return self._secrets[order_id]
