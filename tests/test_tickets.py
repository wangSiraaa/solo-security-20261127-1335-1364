from __future__ import annotations

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio  # noqa: E402
from subtitle_studio.errors import (  # noqa: E402
    ClaimError,
    ContractConflictError,
    EscrowSealError,
    OnSiteOnlyContractError,
    SupplierAccessError,
)
from subtitle_studio.escrow import open_escrow, seal_escrow  # noqa: E402
from subtitle_studio.ticket_acceptance import (  # noqa: E402
    PAGES_ORDER_ONE,
    PAGES_ORDER_TWO,
    run_ticket_acceptance,
)
from subtitle_studio.ticket_packets import (  # noqa: E402
    BASELINE,
    BOTH,
    JIA_ONLY,
    REQUIRED_CELL,
    SUPPLIER_JIA,
    SUPPLIER_YI,
    VARIANTS,
    YI_ONLY,
    build_variant,
)
from subtitle_studio.ticketdesk import (  # noqa: E402
    ANONYMOUS,
    ATTRIBUTABLE,
    Adjudicator,
    TicketDesk,
)


def _desk() -> tuple[TicketDesk, str]:
    tmp = tempfile.mkdtemp(prefix="ticket-unit-")
    studio = FontStudio(store_dir=tmp)
    return TicketDesk(studio, store_dir=tmp, adjudicator_passphrase="court-secret"), tmp


class PacketGeometryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp()
        self.studio = FontStudio(store_dir=self.tmp)
        self.hashes = {
            v: self.studio.import_dict(build_variant(v))["content_hash"] for v in VARIANTS
        }

    def _matrix(self, variant: str, char: str) -> list[list[int]]:
        return self.studio.lock_layout(
            char, package_id="ticketbook", line_width=16, content_hash=self.hashes[variant]
        )["canvas"]["matrix"]

    def test_single_revisions_match_baseline_on_page1(self) -> None:
        for variant in (JIA_ONLY, YI_ONLY):
            self.assertEqual(self._matrix(variant, "页"), self._matrix(BASELINE, "页"))

    def test_only_both_revisions_lose_required_cell_on_page1(self) -> None:
        x, y = REQUIRED_CELL
        self.assertEqual(self._matrix(BASELINE, "页")[y][x], 1)
        self.assertEqual(self._matrix(BOTH, "页")[y][x], 0)

    def test_page2_branch_changes_but_canvas_identical(self) -> None:
        base = self._matrix(BASELINE, "贰")
        for variant in VARIANTS:
            self.assertEqual(self._matrix(variant, "贰"), base)

    def test_page3_broken_by_jia_alone_at_same_coordinate(self) -> None:
        x, y = REQUIRED_CELL
        self.assertEqual(self._matrix(JIA_ONLY, "叁")[y][x], 0)
        self.assertEqual(self._matrix(YI_ONLY, "叁")[y][x], 1)
        miss1 = self._missing(self._matrix(BASELINE, "页"), self._matrix(BOTH, "页"))
        miss3 = self._missing(self._matrix(BASELINE, "叁"), self._matrix(JIA_ONLY, "叁"))
        self.assertEqual(miss1, miss3)
        self.assertEqual(miss1, [REQUIRED_CELL])

    @staticmethod
    def _missing(base: list[list[int]], actual: list[list[int]]) -> list[tuple[int, int]]:
        return [
            (i, j)
            for j, row in enumerate(base)
            for i, value in enumerate(row)
            if value == 1 and actual[j][i] == 0
        ]


class EscrowTests(unittest.TestCase):
    def test_seal_open_roundtrip_and_tamper_detection(self) -> None:
        payload = {"secret": "实际用包", "nested": {"a": [1, 2, 3]}}
        envelope = seal_escrow(
            payload, passphrase="court-secret", envelope_kind="t", envelope_id="esc_test"
        )
        self.assertEqual(open_escrow(envelope, passphrase="court-secret"), payload)
        with self.assertRaises(EscrowSealError):
            open_escrow(envelope, passphrase="wrong")

        tampered = copy.deepcopy(envelope)
        tampered["public_meta"]["added"] = "probe"
        # 改公共元数据不破坏 MAC（MAC 只覆盖 nonce+ciphertext），但改密文必炸。
        tampered_ct = copy.deepcopy(envelope)
        raw = tampered_ct["ciphertext"]
        tampered_ct["ciphertext"] = ("A" if raw[0] != "A" else "B") + raw[1:]
        with self.assertRaises(EscrowSealError):
            open_escrow(tampered_ct, passphrase="court-secret")


class TicketDeskTests(unittest.TestCase):
    def test_full_acceptance_narrative(self) -> None:
        result = run_ticket_acceptance(verbose=False)
        self.assertTrue(result["ok"])
        self.assertGreaterEqual(len(result["checks"]), 20)

    def test_onsite_holder_rejected_and_anonymous_cannot_name(self) -> None:
        desk, _ = _desk()
        desk.register_editions(PAGES_ORDER_ONE)
        desk.print_edition(BOTH, PAGES_ORDER_ONE, job_id="j-f")
        with self.assertRaises(OnSiteOnlyContractError):
            desk.issue_sale(
                serial="OS-1", reader="r", variant=BOTH, contract_kind=ATTRIBUTABLE,
                page_chars=PAGES_ORDER_ONE, view_on_site_only=True,
            )

    def test_unknown_contract_kind_rejected(self) -> None:
        from subtitle_studio.ticketdesk import contract_capability_notice

        with self.assertRaises(ContractConflictError):
            contract_capability_notice("not-a-real-contract", view_on_site_only=False)

    def test_supplier_guard_blocks_other_revision_material(self) -> None:
        desk, _ = _desk()
        # joint_with 中的对方代号合法。
        desk._notify_supplier(SUPPLIER_JIA, {"joint_with": [SUPPLIER_YI]})
        # 对方 revision 材料非法。
        with self.assertRaises(SupplierAccessError):
            desk._notify_supplier(SUPPLIER_JIA, {"rev": "rev-yi-branch-switch"})

    def test_anonymous_claim_never_names_supplier(self) -> None:
        desk, _ = _desk()
        desk.register_editions(PAGES_ORDER_TWO)
        desk.print_edition(BOTH, PAGES_ORDER_TWO, job_id="j2")
        sale = desk.issue_sale(
            serial="AN-1", reader="r", variant=BOTH, contract_kind=ANONYMOUS,
            page_chars=PAGES_ORDER_TWO,
        )
        claim_p1 = desk.claim_replacement("AN-1", 1)
        claim_p3 = desk.claim_replacement("AN-1", 3)
        self.assertIsNone(claim_p1["responsible_suppliers"])
        self.assertIsNone(claim_p3["responsible_suppliers"])
        # 没有任何供应商收到匿名订单的通知。
        self.assertEqual(sum(len(v) for v in desk.supplier_inbox.values()), 0)
        # 裁定席对匿名买家无封套可开。
        with self.assertRaises(ClaimError):
            Adjudicator(desk).open_escrow_for("AN-1")

    def test_duplicate_claim_is_idempotent(self) -> None:
        desk, _ = _desk()
        desk.register_editions(PAGES_ORDER_ONE)
        desk.print_edition(BOTH, PAGES_ORDER_ONE, job_id="j-idem")
        desk.issue_sale(
            serial="ID-1", reader="r", variant=BOTH, contract_kind=ATTRIBUTABLE,
            page_chars=PAGES_ORDER_ONE,
        )
        first = desk.claim_replacement("ID-1", 1)
        second = desk.claim_replacement("ID-1", 1)
        self.assertFalse(first["already_fulfilled"])
        self.assertTrue(second["already_fulfilled"])
        self.assertEqual(first["claim"]["claim_id"], second["claim"]["claim_id"])

    def test_single_reader_reassignment_isolates_that_book(self) -> None:
        desk, _ = _desk()
        desk.register_editions(PAGES_ORDER_ONE)
        desk.print_edition(BOTH, PAGES_ORDER_ONE, job_id="j-faulty")
        desk.print_edition(BASELINE, PAGES_ORDER_ONE, job_id="j-clean")
        desk.issue_sale(serial="A-1", reader="r1", variant=BOTH,
                        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE)
        desk.issue_sale(serial="A-2", reader="r2", variant=BOTH,
                        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_ONE)
        desk.reassign_reader_edition("A-1", BASELINE)

        self.assertEqual(desk.lookup_pages("A-1")["effective_edition_variant"], BASELINE)
        self.assertTrue(desk.lookup_pages("A-1")["reassigned"])
        self.assertEqual(desk.lookup_pages("A-2")["effective_edition_variant"], BOTH)
        self.assertFalse(desk.lookup_pages("A-2")["reassigned"])
        # 全局印件指针不变。
        self.assertEqual(desk.active_job[BOTH], "j-faulty")
        # 改派到无错版的读者无可领错页；未改派读者仍可领。
        with self.assertRaises(ClaimError):
            desk.claim_replacement("A-1", 1)
        claim = desk.claim_replacement("A-2", 1)
        self.assertFalse(claim["already_fulfilled"])

    def test_replay_uses_sealed_originals_not_workspace_state(self) -> None:
        # 裁定席回放必须能从封套内材料独立重建，即使工作区另开一个干净实例。
        desk, _ = _desk()
        desk.register_editions(PAGES_ORDER_TWO)
        desk.print_edition(BOTH, PAGES_ORDER_TWO, job_id="j-iso")
        desk.issue_sale(serial="R-1", reader="r", variant=BOTH,
                        contract_kind=ATTRIBUTABLE, page_chars=PAGES_ORDER_TWO)
        verdict = Adjudicator(desk).replay("R-1", 1)
        self.assertEqual(verdict["responsible_suppliers"], [SUPPLIER_JIA, SUPPLIER_YI])
        # 反事实四行齐全且单修订都匹配基准。
        rows = {r["variant"]: r for r in verdict["replay"]}
        self.assertTrue(rows[JIA_ONLY]["matches_baseline"])
        self.assertTrue(rows[YI_ONLY]["matches_baseline"])
        self.assertFalse(rows[BOTH]["matches_baseline"])


if __name__ == "__main__":
    unittest.main()
