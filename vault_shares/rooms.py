"""收件室：收两片、对版拆封、选设备实读、按合同承诺签收或回缺件单。

收件室只持有合同与设备，不持有馆内发行台账；验收完全基于当场收到的两片
与设备实读结果，再与合同承诺哈希比对。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Sequence

from .devices import DualReader, LightBox, ReadingOutcome, Status
from .grids import Share, ShareKind
from .mailer import Contract, Envelope, EnvelopeError, open_envelope
from .split import commitment_of


class Verdict(str, Enum):
    ACCEPTED = "accepted"          # 实读说明与合同承诺一致，签回
    DISCREPANCY = "discrepancy"    # 串单/错版/能力不足/承诺不符，缺件回单
    WRONG_ROOM = "wrong_room"      # 本室没有合同要求的设备，现场无法交件


@dataclass(frozen=True)
class Receipt:
    order_id: str
    edition: int
    verdict: Verdict
    reason: str
    mail_ids: tuple[str, ...]
    decoded_commitment: str | None = None
    expected_commitment: str | None = None
    visible_grid: dict | None = None

    @property
    def signed(self) -> bool:
        return self.verdict is Verdict.ACCEPTED


@dataclass
class RoomCapability:
    lightbox_width: int | None = None   # None 表示没有灯箱
    reader_width: int | None = None     # None 表示没有双路读头


@dataclass
class Room:
    name: str
    capability: RoomCapability
    contracts: dict[str, Contract] = field(default_factory=dict)

    def install_contract(self, contract: Contract) -> None:
        self.contracts[contract.order_id] = contract

    def intake(
        self,
        order_id: str,
        envelopes: Sequence[Envelope],
        *,
        power_on: bool = False,
    ) -> Receipt:
        contract = self.contracts.get(order_id)
        if contract is None:
            return Receipt(order_id, -1, Verdict.DISCREPANCY, "本室没有该单合同，拒绝收件", tuple())
        if len(envelopes) != 2:
            return Receipt(
                order_id,
                contract.edition,
                Verdict.DISCREPANCY,
                f"要求两片同时到场，实际到 {len(envelopes)} 片，按缺件回单",
                tuple(e.mail_id for e in envelopes),
                expected_commitment=contract.commitment,
            )

        # 先按席位排好；拆封前的对版在 open_envelope 内完成，失败则信封不拆。
        seats = sorted(e.seat for e in envelopes)
        if seats != [1, 2]:
            return Receipt(
                order_id,
                contract.edition,
                Verdict.DISCREPANCY,
                f"要求第 1、2 席各一片，实际席位为 {seats}，按缺件/错席回单",
                tuple(e.mail_id for e in envelopes),
                expected_commitment=contract.commitment,
            )
        ordered = self._order_by_seat(envelopes)
        mail_ids: list[str] = []
        shares: list[Share] = []
        for expected_seat, envelope in ordered:
            mail_ids.append(envelope.mail_id)
            try:
                opened = open_envelope(envelope, contract, expected_seat=expected_seat)
            except EnvelopeError as exc:
                return Receipt(
                    order_id,
                    contract.edition,
                    Verdict.DISCREPANCY,
                    str(exc),
                    tuple(mail_ids),
                    expected_commitment=contract.commitment,
                )
            shares.append(opened._contents.share)

        outcome = self._read(contract, shares[0], shares[1], power_on=power_on)
        if outcome.status is Status.UNSUPPORTED:
            return Receipt(
                order_id,
                contract.edition,
                Verdict.WRONG_ROOM,
                outcome.detail,
                tuple(mail_ids),
                expected_commitment=contract.commitment,
            )
        if outcome.status is not Status.DECODED:
            return Receipt(
                order_id,
                contract.edition,
                Verdict.DISCREPANCY,
                outcome.detail,
                tuple(mail_ids),
                expected_commitment=contract.commitment,
                visible_grid=outcome.grid.to_dict() if outcome.grid else None,
            )

        decoded_commitment = commitment_of(outcome.grid)
        if decoded_commitment != contract.commitment:
            return Receipt(
                order_id,
                contract.edition,
                Verdict.DISCREPANCY,
                "实读格与合同承诺不符（片被调换或来自另一发行单），不能开箱",
                tuple(mail_ids),
                decoded_commitment=decoded_commitment,
                expected_commitment=contract.commitment,
                visible_grid=outcome.grid.to_dict(),
            )
        return Receipt(
            order_id,
            contract.edition,
            Verdict.ACCEPTED,
            "两片对版、设备实读、承诺一致，签收并准许开箱",
            tuple(mail_ids),
            decoded_commitment=decoded_commitment,
            expected_commitment=contract.commitment,
            visible_grid=outcome.grid.to_dict(),
        )

    def _order_by_seat(self, envelopes: Sequence[Envelope]) -> list[tuple[int, Envelope]]:
        by_seat = {e.seat: e for e in envelopes}
        return [(1, by_seat[1]), (2, by_seat[2])]

    def _read(
        self, contract: Contract, first: Share, second: Share, *, power_on: bool
    ) -> ReadingOutcome:
        if contract.kind is ShareKind.VISUAL:
            if self.capability.lightbox_width is None:
                return ReadingOutcome(Status.UNSUPPORTED, "本室没有灯箱，无法现场叠片目验")
            box = LightBox(self.capability.lightbox_width, powered=power_on)
            return box.read(first, second)

        if self.capability.reader_width is None:
            return ReadingOutcome(Status.UNSUPPORTED, "本室没有校准双路读头，无法逐格合成")
        reader = DualReader(
            self.capability.reader_width,
            calibration=(
                {contract.order_id: contract.permutation}
                if contract.permutation is not None
                else {}
            ),
        )
        return reader.read(first, second, order_id=contract.order_id)
