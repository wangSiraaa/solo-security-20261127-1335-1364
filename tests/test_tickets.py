from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from museum_update import controller, tickets
from museum_update.errors import PowerCut
from museum_update.security import sha256_bytes
from museum_update.store import Store

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"

DIGEST_A = "sha256:archive-jia-content"
DIGEST_B = "sha256:archive-yi-content"
DIGEST_DUPLICATE = "sha256:same-public-text-other-item"


class TicketTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name) / "state")
        self.state = controller.initialize_state(self.store, force=True, package_dir=PACKAGE)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def reload(self):
        self.state = self.store.load()
        return self.state

    # --- 小工具 --------------------------------------------------------

    def open_bearer(self, machine="M2", archive_ref="ARC-JIA", digest=DIGEST_A, order_id=None):
        return tickets.open_ticket_order(
            self.store,
            self.state,
            machine,
            archive_ref=archive_ref,
            content_digest=digest,
            policy=tickets.BEARER,
            order_id=order_id,
        )["order_id"]

    def open_custodian(self, machine="M2", archive_ref="ARC-YI", digest=DIGEST_B,
                       holder="权利人乙", order_id=None):
        return tickets.open_ticket_order(
            self.store,
            self.state,
            machine,
            archive_ref=archive_ref,
            content_digest=digest,
            policy=tickets.CUSTODIAN,
            holder=holder,
            custodian_consent=True,
            order_id=order_id,
        )["order_id"]

    def print_and_pickup(self, order_id, *, taken=True, witness_unknown=False):
        ticket = tickets.print_ticket(self.store, self.state, order_id)
        _pickup, witness_secret = tickets.record_pickup(
            self.store,
            self.state,
            order_id,
            taken=taken,
            witness_known=not witness_unknown,
        )
        return ticket, witness_secret

    def bearer_claim(self, order_id, witness_secret):
        ticket = self.state["read_archive_tickets"][order_id]["ticket"]
        return {
            "kind": "bearer_paper",
            "paper_secret": ticket["paper_secret"],
            "witness_secret": witness_secret,
        }

    def custodian_claim(self, holder="权利人乙"):
        return {"kind": "custodian_holder", "holder": holder}


class BearerFlowTests(TicketTestBase):
    def test_bearer_keeps_no_name_and_witness_is_self_verifiable(self):
        # 不记名票开立时拒绝留姓名。
        with self.assertRaises(tickets.TicketError):
            tickets.open_ticket_order(
                self.store, self.state, "M2",
                archive_ref="ARC-X", content_digest=DIGEST_A,
                policy=tickets.BEARER, holder="某游客",
            )

        oid = self.open_bearer()
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)

        # 持久状态里没有姓名，只有纸秘/见证秘摘要。
        raw = json.loads(self.store.state_path.read_text(encoding="utf-8"))
        order_json = json.dumps(raw["read_archive_tickets"], ensure_ascii=False)
        self.assertNotIn("某游客", order_json)
        witness = raw["read_archive_tickets"][oid]["pickup"]["witness"]
        self.assertEqual(witness["kind"], "bearer_self_witness")
        self.assertIsNone(witness["named_subject"])
        self.assertNotIn(witness_secret, order_json)  # 自持秘密不落盘
        self.assertEqual(
            witness["witness_secret_hash"],
            sha256_bytes(witness_secret.encode("utf-8")),
        )
        # 设备签名可独立验证。
        self.assertTrue(tickets.verify_device_witness(self.state, witness))

    def test_bearer_handover_allows_exchange_then_rejects_second_live_ticket(self):
        oid = self.open_bearer()
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        claim = self.bearer_claim(oid, witness_secret)

        new_ticket = tickets.exchange_ticket(self.store, self.state, oid, claim=claim)
        self.reload()
        record = self.state["read_archive_tickets"][oid]
        old_no = record["exchanged_from"]
        self.assertEqual(record["ticket"]["ticket_no"], new_ticket["ticket_no"])
        self.assertTrue(record["ticket"]["valid"])
        # 旧号已经作废：任何时刻不存在两张有效票。
        self.assertEqual(old_no, ticket["ticket_no"])
        self.assertNotEqual(old_no, new_ticket["ticket_no"])

    def test_lost_bearer_paper_cannot_be_rebuilt_from_content_familiarity(self):
        oid = self.open_bearer()
        self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        # 纸丢了、自持见证也没了：只凭熟悉内容/纸号后几位/空口都不行。
        for bad_claim in (
            {"kind": "content_only", "content_digest": DIGEST_A},
            {"kind": "suffix_only", "ticket_suffix": "00001"},
            {"kind": "verbal"},
        ):
            with self.assertRaises(tickets.TicketError):
                tickets.issue_history_stub(self.store, self.state, oid, claim=bad_claim)
            with self.assertRaises(tickets.TicketError):
                tickets.exchange_ticket(self.store, self.state, oid, claim=bad_claim)

    def test_same_public_content_other_item_cannot_claim_yi_or_mint_redeemable_ticket(self):
        # 甲（bearer）与乙（custodian）是同一停电前窗口的两张单。
        jia = self.open_bearer(machine="M2", archive_ref="ARC-JIA", digest=DIGEST_A)
        yi = self.open_custodian(machine="M2", archive_ref="ARC-YI", digest=DIGEST_B)
        self.print_and_pickup(jia, taken=True)
        self.print_and_pickup(yi, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        # 另一件相同公开内容的持有人，拿 content_only 声明乙的取件。
        impostor = {"kind": "content_only", "content_digest": DIGEST_DUPLICATE}
        with self.assertRaises(tickets.TicketError):
            tickets.issue_history_stub(self.store, self.state, yi, claim=impostor)
        # 对甲也一样：相同文字不证明任何一方亲取。
        with self.assertRaises(tickets.TicketError):
            tickets.issue_history_stub(self.store, self.state, jia, claim=impostor)

        outlook = tickets.holder_outlook(self.state, yi, impostor)
        self.assertEqual(outlook["outlook"], "must_wait")
        self.assertIn("不构成持有者身份", outlook["reason"])


class CustodianFlowTests(TicketTestBase):
    def test_custodian_name_lives_only_in_cabinet_and_stub_is_non_redeemable(self):
        oid = self.open_custodian(holder="权利人乙")
        ticket, _ = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        raw = json.loads(self.store.state_path.read_text(encoding="utf-8"))
        order_blob = json.dumps(raw["read_archive_tickets"], ensure_ascii=False)
        self.assertNotIn("权利人乙", order_blob)            # 订单侧无姓名
        cabinet_blob = json.dumps(raw["custodian_cabinet"], ensure_ascii=False)
        self.assertIn("权利人乙", cabinet_blob)             # 实名只在受托柜

        # 本人遗失原纸：受托凭据 + 核销台确认，可补不新增兑付权的存根。
        stub = tickets.issue_history_stub(
            self.store, self.state, oid, claim=self.custodian_claim()
        )
        self.assertFalse(stub["grants_redemption"])
        view = tickets.query_order(self.state, oid)
        self.assertFalse(view["holder_name_visible"])
        self.assertEqual(view["original_delivery_fact"], tickets.PICKUP_CONFIRMED)

    def test_custodian_can_exchange_while_live_but_not_after_redemption(self):
        oid = self.open_custodian()
        ticket, _ = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        new_ticket = tickets.exchange_ticket(
            self.store, self.state, oid, claim=self.custodian_claim()
        )
        self.assertTrue(new_ticket["valid"])
        self.assertEqual(new_ticket["replaces"], ticket["ticket_no"])

        # 新号在另一窗口被核销后，不能再换发可兑付票；历史存根仍可补。
        tickets.receive_redeem_message(
            self.store, self.state, new_ticket["ticket_no"],
            result="redeemed", source_window="window-9",
        )
        with self.assertRaises(tickets.TicketError):
            tickets.exchange_ticket(self.store, self.state, oid, claim=self.custodian_claim())
        stub = tickets.issue_history_stub(
            self.store, self.state, oid, claim=self.custodian_claim()
        )
        self.assertFalse(stub["grants_redemption"])

    def test_transferable_bearer_order_never_gets_custodian_commitment(self):
        # 题面：这项承诺不能给不准封存关系的转让单。
        oid = self.open_bearer()
        self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        with self.assertRaises(tickets.TicketError):
            tickets.issue_history_stub(
                self.store, self.state, oid, claim=self.custodian_claim()
            )

    def test_withdrawn_consent_blocks_window_content_and_claim(self):
        oid = self.open_custodian()
        self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        release = tickets.window_content_release(
            self.state, oid, self.custodian_claim()
        )
        self.assertTrue(release["release_printed_content"])

        tickets.amend_custodian_scope(self.store, self.state, oid, consent=False)
        release2 = tickets.window_content_release(
            self.state, oid, self.custodian_claim()
        )
        self.assertFalse(release2["release_printed_content"])
        with self.assertRaises(tickets.TicketError):
            tickets.issue_history_stub(
                self.store, self.state, oid, claim=self.custodian_claim()
            )


class RedeemMessageTests(TicketTestBase):
    def test_holder_with_paper_first_run_late_message_before_and_after_reprocess(self):
        oid = self.open_bearer(order_id="RA-POWER-1")
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        # 第一次：纸已拿到、打印确认缺失、核销处未联通，但有合法取件见证。
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        claim = self.bearer_claim(oid, witness_secret)

        # 迟到消息在重办之前到达：旧号已核销，换号必须被拒。
        tickets.receive_redeem_message(
            self.store, self.state, ticket["ticket_no"],
            result="redeemed", source_window="window-7",
        )
        with self.assertRaises(tickets.TicketError):
            tickets.exchange_ticket(self.store, self.state, oid, claim=claim)
        # 历史存根不受影响，且原交事实不被核销消息改写。
        stub = tickets.issue_history_stub(self.store, self.state, oid, claim=claim)
        self.assertEqual(stub["pickup_fact"], tickets.PICKUP_CONFIRMED)

        # 同一消息重放（重办之后再到一次）必须幂等，不翻转状态。
        before = tickets.query_order(self.state, oid)
        tickets.receive_redeem_message(
            self.store, self.state, ticket["ticket_no"],
            result="redeemed", source_window="window-7",
        )
        after = tickets.query_order(self.state, oid)
        self.assertEqual(before["redeem_state"], after["redeem_state"])
        self.assertEqual(after["redeem_event_count"], 2)
        self.assertEqual(after["original_delivery_fact"], tickets.PICKUP_CONFIRMED)

    def test_lost_paper_second_run_message_timing_does_not_rewrite_delivery(self):
        oid = self.open_bearer(order_id="RA-POWER-2")
        ticket, _witness_secret = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        # 第二次：持卡者遗失原纸，没有自持见证，本来就只能等待。
        weak_claim = {"kind": "bearer_paper", "paper_secret": None, "witness_secret": None}
        outlook = tickets.holder_outlook(self.state, oid, weak_claim)
        self.assertEqual(outlook["outlook"], "must_wait")

        # 核销处在恢复前先推来取消消息，再恢复；历史交付仍是 confirmed_taken。
        tickets.receive_redeem_message(
            self.store, self.state, ticket["ticket_no"],
            result="cancelled", source_window="window-7",
        )
        view = tickets.query_order(self.state, oid)
        self.assertEqual(view["redeem_state"], "cancelled")
        self.assertEqual(view["original_delivery_fact"], tickets.PICKUP_CONFIRMED)
        with self.assertRaises(tickets.TicketError):
            tickets.exchange_ticket(self.store, self.state, oid, claim=weak_claim)

    def test_two_runs_same_order_never_have_two_valid_tickets(self):
        oid = self.open_bearer(order_id="RA-POWER-3")
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        claim = self.bearer_claim(oid, witness_secret)

        # 第一次重做：旧号先作废、新号生效。
        first = tickets.exchange_ticket(self.store, self.state, oid, claim=claim)
        self.reload()
        record = self.state["read_archive_tickets"][oid]
        self.assertEqual(record["exchanged_from"], ticket["ticket_no"])
        self.assertTrue(record["ticket"]["valid"])
        self.assertEqual(record["ticket"]["ticket_no"], first["ticket_no"])

        # 新纸被取走，重新登记自持见证（同一订单的第二次取件）。
        _pickup2, witness_secret2 = tickets.record_pickup(
            self.store, self.state, oid, taken=True
        )
        self.reload()
        record = self.state["read_archive_tickets"][oid]
        self.assertEqual(record["stage"], "exchanged")  # 阶段保留
        second_claim = {
            "kind": "bearer_paper",
            "paper_secret": record["ticket"]["paper_secret"],
            "witness_secret": witness_secret2,
        }

        # 第二次重做：新号再作废旧号、换出第三张；全程只有一张有效票。
        second = tickets.exchange_ticket(self.store, self.state, oid, claim=second_claim)
        record = self.state["read_archive_tickets"][oid]
        self.assertTrue(second["valid"])
        self.assertEqual(second["replaces"], first["ticket_no"])
        self.assertTrue(record["ticket"]["valid"])
        self.assertEqual(record["ticket"]["ticket_no"], second["ticket_no"])
        self.assertEqual(record["exchanged_from"], first["ticket_no"])


class PowerCutAndEvidenceTests(TicketTestBase):
    def test_power_cut_after_print_then_resume_uses_persisted_witness_only(self):
        oid = self.open_bearer()
        with self.assertRaises(PowerCut):
            tickets.print_ticket(
                self.store, self.state, oid, power_loss_after="printed"
            )
        # 重新上电：没有取件见证，未确认的出票日志不能被当成未取走。
        fresh = Store(self.store.root)
        state = fresh.load()
        resumed = tickets.resume_ticket_pending(fresh, state)
        self.assertIn(oid, resumed)
        view = tickets.query_order(state, oid)
        self.assertEqual(view["original_delivery_fact"], "no_witness")
        self.assertEqual(view["stage"], "handover_open")

    def test_power_cut_between_void_and_new_ticket_resumes_without_double_ticket(self):
        oid = self.open_bearer()
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        claim = self.bearer_claim(oid, witness_secret)

        with self.assertRaises(PowerCut):
            tickets.exchange_ticket(
                self.store, self.state, oid, claim=claim, power_loss_after="voided"
            )
        fresh = Store(self.store.root)
        state = fresh.load()
        record = state["read_archive_tickets"][oid]
        self.assertFalse(record["ticket"]["valid"])     # 旧号已作废落盘
        self.assertIsNone(record["exchanged_to"])       # 新号还没生成

        tickets.resume_ticket_pending(fresh, state)
        self.assertTrue(state["read_archive_tickets"][oid]["exchange_interrupted"])
        new_ticket = tickets.exchange_ticket(fresh, state, oid, claim=claim)
        record = fresh.load()["read_archive_tickets"][oid]
        self.assertTrue(record["ticket"]["valid"])
        self.assertEqual(record["ticket"]["ticket_no"], new_ticket["ticket_no"])
        self.assertEqual(record["exchanged_from"], ticket["ticket_no"])

    def test_amend_pickup_to_unknown_then_restore_changes_original_delivery(self):
        oid = self.open_bearer()
        _ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        self.assertEqual(
            tickets.query_order(self.state, oid)["original_delivery_fact"],
            tickets.PICKUP_CONFIRMED,
        )

        # 固定持卡人，只把当次取件从见证确知改为未知：原交认定随之变。
        tickets.amend_pickup_evidence(
            self.store, self.state, oid, witness_known=False
        )
        view = tickets.query_order(self.state, oid)
        self.assertEqual(view["original_delivery_fact"], tickets.PICKUP_UNKNOWN)
        claim = self.bearer_claim(oid, witness_secret)
        # 见证没了，原存根/换号依据消失。
        with self.assertRaises(tickets.TicketError):
            tickets.issue_history_stub(self.store, self.state, oid, claim=claim)

        # 恢复整个取件证据：重新生成自持见证，原交认定恢复。
        pickup, new_secret = tickets.amend_pickup_evidence(
            self.store, self.state, oid, witness_known=True, taken=True
        )
        self.assertEqual(pickup["fact"], tickets.PICKUP_CONFIRMED)
        restored_claim = self.bearer_claim(oid, new_secret)
        stub = tickets.issue_history_stub(
            self.store, self.state, oid, claim=restored_claim
        )
        self.assertFalse(stub["grants_redemption"])

    def test_amend_scope_only_does_not_release_printed_content(self):
        oid = self.open_custodian()
        self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")

        tickets.amend_custodian_scope(self.store, self.state, oid, consent=False)
        release = tickets.window_content_release(
            self.state, oid, self.custodian_claim()
        )
        self.assertFalse(release["release_printed_content"])
        # 重新许可后，原交事实仍可查，但窗口出内容资格恢复。
        tickets.amend_custodian_scope(self.store, self.state, oid, consent=True)
        release2 = tickets.window_content_release(
            self.state, oid, self.custodian_claim()
        )
        self.assertTrue(release2["release_printed_content"])
        view = tickets.query_order(self.state, oid)
        self.assertEqual(view["original_delivery_fact"], tickets.PICKUP_CONFIRMED)

    def test_real_install_boot_path_feeds_print_slot_and_generation(self):
        # 从真实安装/开机路径走：M2 升级到第六代后，新票必须落在 b 槽 gen6。
        controller.install_order(
            self.store,
            self.state,
            {
                "order_id": "TICKET-M2",
                "package_order_id": "ORD-G6-001",
                "machine": "M2",
                "package": str(PACKAGE),
                "target_slot": "b",
            },
        )
        controller.boot_machine(self.store, self.state, "M2", "pass")
        self.reload()
        oid = self.open_bearer(machine="M2")
        ticket, _ = self.print_and_pickup(oid, taken=True)
        self.assertEqual(ticket["slot"], "b")
        self.assertEqual(ticket["generation"], 6)
        view = tickets.query_order(self.state, oid)
        self.assertEqual(view["printed_slot"], "b")
        self.assertEqual(view["printed_generation"], 6)

    def test_machine_down_refuses_new_ticket_business(self):
        controller.boot_machine(self.store, self.state, "M3", "fail")
        self.reload()
        with self.assertRaises(tickets.TicketError):
            self.open_bearer(machine="M3")


class ExtraInvariantTests(TicketTestBase):
    def test_bearer_paper_is_transferable_to_any_presenter(self):
        # 纸票可转给他人：任何持有原纸秘+自持见证的人都能办，系统不查身份。
        oid = self.open_bearer()
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        transferee = {
            "kind": "bearer_paper",
            "paper_secret": ticket["paper_secret"],
            "witness_secret": witness_secret,
        }
        new_ticket = tickets.exchange_ticket(self.store, self.state, oid, claim=transferee)
        self.assertTrue(new_ticket["valid"])
        # 受让过程没有也不可能留下姓名。
        raw = json.loads(self.store.state_path.read_text(encoding="utf-8"))
        self.assertNotIn("named_holder", json.dumps(raw["read_archive_tickets"]))

    def test_bearer_exchange_blocked_once_old_number_redeemed_anywhere(self):
        oid = self.open_bearer()
        ticket, witness_secret = self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        tickets.receive_redeem_message(
            self.store, self.state, ticket["ticket_no"],
            result="cancelled", source_window="window-3",
        )
        claim = self.bearer_claim(oid, witness_secret)
        with self.assertRaises(tickets.TicketError):
            tickets.exchange_ticket(self.store, self.state, oid, claim=claim)
        # 但合法历史存根仍可凭自持见证取得。
        stub = tickets.issue_history_stub(self.store, self.state, oid, claim=claim)
        self.assertFalse(stub["grants_redemption"])

    def test_cancel_message_does_not_flip_back_to_redeemed_or_unredeemed(self):
        oid = self.open_custodian()
        ticket, _ = self.print_and_pickup(oid, taken=True)
        tickets.receive_redeem_message(
            self.store, self.state, ticket["ticket_no"],
            result="cancelled", source_window="w1",
        )
        # 后来一条 redeemed 消息也不能把已取消翻成已核销或未核销。
        tickets.receive_redeem_message(
            self.store, self.state, ticket["ticket_no"],
            result="redeemed", source_window="w2",
        )
        view = tickets.query_order(self.state, oid)
        self.assertEqual(view["redeem_state"], "cancelled")
        self.assertEqual(view["redeem_event_count"], 2)

    def test_pickup_not_taken_leaves_paper_at_window_and_allows_reprint_path(self):
        oid = self.open_bearer()
        ticket, secret = self.print_and_pickup(oid, taken=False)
        view = tickets.query_order(self.state, oid)
        self.assertEqual(view["original_delivery_fact"], tickets.PICKUP_NOT_TAKEN)
        # 未取走的纸仍由窗口持有；见证事实是 not_taken，接班材料可区分。
        material = tickets.handover_material(self.state, oid)
        self.assertEqual(material["pickup_fact"], tickets.PICKUP_NOT_TAKEN)
        self.assertEqual(material["witness_kind"], "bearer_self_witness")

    def test_stub_never_carries_redemption_right_even_repeated(self):
        oid = self.open_custodian()
        self.print_and_pickup(oid, taken=True)
        tickets.close_shift_for_handover(self.store, self.state, "M2")
        for _ in range(3):
            stub = tickets.issue_history_stub(
                self.store, self.state, oid, claim=self.custodian_claim()
            )
            self.assertFalse(stub["grants_redemption"])
        view = tickets.query_order(self.state, oid)
        self.assertEqual(len(view["stubs"]), 3)
        self.assertEqual(view["redeem_state"], "unredeemed")  # 存根不改变兑付权

    def test_power_cut_after_request_resumes_to_handover_without_printing(self):
        oid = self.open_bearer()
        with self.assertRaises(PowerCut):
            tickets.open_ticket_order(
                self.store, self.state, "M2",
                archive_ref="ARC-Z", content_digest=DIGEST_A,
                policy=tickets.BEARER, order_id="RA-REQ-CUT",
                power_loss_after="requested",
            )
        fresh = Store(self.store.root)
        state = fresh.load()
        resumed = tickets.resume_ticket_pending(fresh, state)
        self.assertIn("RA-REQ-CUT", resumed)
        record = state["read_archive_tickets"]["RA-REQ-CUT"]
        self.assertIsNone(record["ticket"])  # 从未打印
        self.assertEqual(record["stage"], "handover_open")


if __name__ == "__main__":
    unittest.main()
