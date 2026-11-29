"""现场数据代次、权威介质、服务合同与掉电交接的验收测试。

这些用例把题面里的隐喻固定为可执行事实：

- 程序代次 = 双槽里真实活动槽的代次（只读 :mod:`controller` 的持久状态）；
- 数据代次 = 权威介质上账簿的代次；两者分别记账；
- 客户签回单 = business-state 里带 HMAC 的 FULFILLED/DECLINED 记录；
- 唯一权威 = media/authority.json 原子指针；
- 掉电 = :class:`PowerCut`，重启后用**新的 Store 实例**从磁盘重建。
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from museum_update import business as biz
from museum_update import catalog as cat
from museum_update import controller
from museum_update.errors import CatalogError, PowerCut
from museum_update.media import Medium
from museum_update.store import Store

MEDIUM_V5 = biz.MEDIUM_V5
MEDIUM_V6 = biz.MEDIUM_V6

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = ROOT / "packages" / "gen6"


class BusinessTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.state_dir = Path(self.tmp.name) / "state"
        self.store = Store(self.state_dir)
        self.ctl = controller.initialize_state(
            self.store, force=True, package_dir=PACKAGE
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # -- 持久化重建（模拟重新上电）----------------------------------------

    def reload(self):
        """重新上电：新 Store、新业务状态，全部从磁盘读回。"""
        fresh = Store(self.state_dir)
        return fresh, fresh.load(), biz.BusinessStore(fresh).load()

    # -- 程序槽代次切换（走真实双槽状态机）--------------------------------

    def boot_gen6(self, machine: str = "M2") -> None:
        order = {
            "order_id": f"TICKET-{machine}-G6",
            "package_order_id": "ORD-G6-001",
            "machine": machine,
            "package": str(PACKAGE),
            "target_slot": "b",
        }
        controller.install_order(self.store, self.ctl, order)
        controller.boot_machine(self.store, self.ctl, machine, "pass")
        self.ctl = self.store.load()

    def rollback_to_gen5(self, machine: str = "M2") -> None:
        # 让六代自检失败，控制器按持久回退条件切回 a 槽五代。
        controller.boot_machine(self.store, self.ctl, machine, "fail", note="回退")
        self.ctl = self.store.load()

    def running_gen(self, machine: str) -> int:
        return biz.running_generation(self.store.load(), machine)

    # -- 常用目录 ----------------------------------------------------------

    def public_entry(self, cid="P1") -> cat.CatalogEntry:
        return cat.CatalogEntry(cid, f"展目-{cid}", cat.PUBLIC)

    def inlib_entry(self, cid="S1") -> cat.CatalogEntry:
        return cat.CatalogEntry(cid, f"馆内-{cid}", cat.IN_LIBRARY)


class EncodingTests(BusinessTestBase):
    def test_gen5_cannot_encode_in_library_and_never_downgrades_to_public(self):
        entries = [self.public_entry(), self.inlib_entry()]
        with self.assertRaises(CatalogError):
            cat.encode_ledger_g5(entries)
        # 不存在任何把 IN_LIBRARY 映射成 PUBLIC 的代码路径。
        payload6 = cat.encode_ledger_g6(entries)
        decoded = cat.decode_ledger(payload6)
        self.assertEqual(cat.find_entry(decoded, "S1").access, cat.IN_LIBRARY)

    def test_gen5_reader_seals_in_library_instead_of_guessing_public(self):
        payload6 = cat.encode_ledger_g6([self.public_entry(), self.inlib_entry()])
        viewed = cat.decode_for_reader(payload6, cat.GEN5)
        sealed = cat.find_entry(viewed, "S1")
        public = cat.find_entry(viewed, "P1")
        self.assertTrue(sealed.sealed)
        self.assertFalse(public.sealed)
        # 密封条目在五代判定里必须拒绝，而不是公开。
        decision = cat.decide_access(
            sealed,
            seat_class=cat.SEAT_IN_HOUSE,
            running_generation=cat.GEN5,
            medium_generation=cat.GEN6,
        )
        self.assertEqual(decision.result, cat.DENY)

    def test_gen5_ignores_custom_extensions(self):
        entry = cat.CatalogEntry(
            "X1", "X", cat.PUBLIC, {"loan_override": "IN_LIBRARY", "magic": True}
        )
        payload = cat.encode_ledger_g6([entry])
        viewed = cat.decode_for_reader(payload, cat.GEN5)
        self.assertEqual(viewed[0].extensions, {})  # 旧程序不读扩展

    def test_equivalent_v5_export_refused_once_in_library_exists(self):
        with self.assertRaises(CatalogError):
            cat.export_v5_equivalent([self.public_entry(), self.inlib_entry()])
        # 纯公开/不可外借时可以正常出五代等效簿。
        payload = cat.export_v5_equivalent(
            [self.public_entry(), cat.CatalogEntry("N1", "N", cat.NO_LOAN)]
        )
        self.assertEqual(payload["generation"], cat.GEN5)

    def test_lending_seat_cannot_read_in_library_even_on_gen6(self):
        decision = cat.decide_access(
            self.inlib_entry(),
            seat_class=cat.SEAT_LENDING,
            running_generation=cat.GEN6,
            medium_generation=cat.GEN6,
        )
        self.assertEqual(decision.result, cat.DENY)
        ok = cat.decide_access(
            self.inlib_entry(),
            seat_class=cat.SEAT_IN_HOUSE,
            running_generation=cat.GEN6,
            medium_generation=cat.GEN6,
        )
        self.assertEqual(ok.result, cat.ALLOW)


class PublicRoundTripTests(BusinessTestBase):
    """先用普通公开展目换版再恢复，签单取到同一目录内容。"""

    def test_public_item_survives_gen5_to_gen6_and_back(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry()],
        )
        # 五代起点下单，取得签回单与内容摘要。
        first = biz.place_order(
            self.store, bstate, order_id="O-PUB-1", machine_id="M2",
            catalog_id="P1", seat_id="T",
        )
        self.assertEqual(first["status"], biz.FULFILLED)
        digest_before = first["content_digest"]

        # 升六代并转正。
        self.boot_gen6("M2")
        biz.promote_authority(self.store, bstate, scheme=biz.NEW_LEDGER)
        # 六代当班，同一公开目录内容仍可凭有效签单取到。
        bstate2 = biz.BusinessStore(self.store).load()
        second = biz.place_order(
            self.store, bstate2, order_id="O-PUB-2", machine_id="M2",
            catalog_id="P1", seat_id="T",
        )
        self.assertEqual(second["status"], biz.FULFILLED)
        self.assertEqual(second["content_digest"], digest_before)
        self.assertEqual(second["authority_generation"], cat.GEN6)

        # 降回五代（程序槽回退），权威介质仍是六代：公开条目旧程序仍可读。
        self.rollback_to_gen5("M2")
        self.assertEqual(self.running_gen("M2"), cat.GEN5)
        view = biz.offline_view(
            self.store, biz.BusinessStore(self.store).load(),
            machine_id="M2", catalog_id="P1",
        )
        self.assertTrue(view["readable"])
        # 历史签回单不凭当前程序代号推定：第一张五代签单仍可查。
        hist = biz.get_order(biz.BusinessStore(self.store).load(), "O-PUB-1")
        self.assertEqual(hist["status"], biz.FULFILLED)
        self.assertEqual(hist["running_generation"], cat.GEN5)


class ContractTests(BusinessTestBase):
    def test_rollback_safe_keeps_v5_authority_and_declines_in_library(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.ROLLBACK_SAFE,
            initial_entries=[self.public_entry(), self.inlib_entry()],
        )
        # 兼容簿仍承载 S1 条目，但对五代程序密封不可读；P1 正常可读。
        v5_entries = Medium(self.store, biz.MEDIUM_V5).read_for(cat.GEN5, cat.GEN5)
        sealed_s1 = cat.find_entry(v5_entries, "S1")
        self.assertIsNotNone(sealed_s1)
        self.assertTrue(sealed_s1.sealed)
        self.assertFalse(cat.find_entry(v5_entries, "P1").sealed)

        # 公开业务照常承接。
        pub = biz.place_order(
            self.store, bstate, order_id="O-1", machine_id="M2",
            catalog_id="P1", seat_id="T",
        )
        self.assertEqual(pub["status"], biz.FULFILLED)
        # 馆内阅览必须明确未承接，且不能被写成已交。
        declined = biz.place_order(
            self.store, bstate, order_id="O-2", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(declined["status"], biz.DECLINED)
        self.assertNotIn("receipt_id", declined)

        # 保回退"转正"不切换权威，仍是五代兼容簿。
        biz.promote_authority(self.store, bstate, scheme=biz.ROLLBACK_SAFE)
        snap = biz.authority_snapshot(self.store)
        self.assertEqual(snap["medium_id"], MEDIUM_V5)
        self.assertFalse(snap["promoted"])

    def test_new_ledger_fulfills_in_library_on_gen6_and_blocks_old_seat(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry(), self.inlib_entry()],
        )
        self.boot_gen6("M2")
        biz.promote_authority(self.store, bstate, scheme=biz.NEW_LEDGER)
        snap = biz.authority_snapshot(self.store)
        self.assertEqual(snap["medium_id"], MEDIUM_V6)
        self.assertTrue(snap["promoted"])

        bstate = biz.BusinessStore(self.store).load()
        # 馆内席 S 确实读到。
        ok = biz.place_order(
            self.store, bstate, order_id="O-S", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(ok["status"], biz.FULFILLED)
        # 外借席 T 不能凭照旧制读到。
        bstate = biz.BusinessStore(self.store).load()
        deny = biz.place_order(
            self.store, bstate, order_id="O-T", machine_id="M2",
            catalog_id="S1", seat_id="T",
        )
        self.assertEqual(deny["status"], biz.DECLINED)

        # 不能签发五代无法表示的等效账簿。
        bstate = biz.BusinessStore(self.store).load()
        with self.assertRaises(CatalogError):
            biz.export_v5_equivalent(self.store, bstate)

    def test_new_ledger_old_gen5_slot_seals_in_library_after_promotion(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.inlib_entry()],
        )
        self.boot_gen6("M2")
        biz.promote_authority(self.store, bstate, scheme=biz.NEW_LEDGER)
        # 六代当班先兑现一笔馆内阅览，顾客已取得该权利。
        bstate = biz.BusinessStore(self.store).load()
        fulfilled = biz.place_order(
            self.store, bstate, order_id="O-S", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(fulfilled["status"], biz.FULFILLED)
        receipt_id = fulfilled["receipt_id"]

        # 旧槽回启（五代活动槽），权威已是六代介质。
        self.rollback_to_gen5("M2")
        bstate = biz.BusinessStore(self.store).load()
        view = biz.offline_view(
            self.store, bstate, machine_id="M2", catalog_id="S1"
        )
        self.assertTrue(view["sealed"])
        self.assertFalse(view["readable"])
        # 旧席再下单被拒绝，而不是被当成公开件放出。
        order = biz.place_order(
            self.store, bstate, order_id="O-OLD", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(order["status"], biz.DECLINED)
        # 已取到馆内阅览的顾客，其历史签单原样保留，旧席读不出内容不影响承诺。
        hist = biz.get_order(biz.BusinessStore(self.store).load(), "O-S")
        self.assertEqual(hist["receipt_id"], receipt_id)
        self.assertEqual(hist["status"], biz.FULFILLED)


class IndependentChangeTests(BusinessTestBase):
    """独立改变实启槽、独立改变客户席号，各办一次。"""

    def test_flip_active_slot_alone_changes_only_program_generation(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry(), self.inlib_entry()],
        )
        self.boot_gen6("M2")
        biz.promote_authority(self.store, bstate, scheme=biz.NEW_LEDGER)

        # 六代活动槽：S 可读馆内件。
        bstate = biz.BusinessStore(self.store).load()
        ok6 = biz.place_order(
            self.store, bstate, order_id="O-G6", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(ok6["status"], biz.FULFILLED)

        # 只把活动槽切回五代（不动客户席号、不动权威）。
        self.rollback_to_gen5("M2")
        self.assertEqual(self.running_gen("M2"), cat.GEN5)
        bstate = biz.BusinessStore(self.store).load()
        blocked = biz.place_order(
            self.store, bstate, order_id="O-G5", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(blocked["status"], biz.DECLINED)
        # 权威介质代次没有因为程序回退而改变。
        self.assertEqual(biz.authority_snapshot(self.store)["ledger_generation"], cat.GEN6)

    def test_reassign_seat_alone_changes_only_seat_class(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.inlib_entry()],
        )
        self.boot_gen6("M2")
        biz.promote_authority(self.store, bstate, scheme=biz.NEW_LEDGER)

        # 同一席号 S，先馆内身份可读。
        bstate = biz.BusinessStore(self.store).load()
        self.assertEqual(
            biz.place_order(self.store, bstate, order_id="O-A",
                            machine_id="M2", catalog_id="S1", seat_id="S")["status"],
            biz.FULFILLED,
        )
        # 只改席号身份为外借，活动槽与权威都不变：同一展目变为不可读。
        bstate = biz.BusinessStore(self.store).load()
        biz.reassign_seat(self.store, bstate, "S", cat.SEAT_LENDING)
        bstate = biz.BusinessStore(self.store).load()
        denied = biz.place_order(
            self.store, bstate, order_id="O-B", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(denied["status"], biz.DECLINED)
        self.assertEqual(self.running_gen("M2"), cat.GEN6)  # 程序代次未动


class TrialAndPowerTests(BusinessTestBase):
    """维护窗试启、转正前后掉电、双发/丢权防护。"""

    def _two_public_orders(self, bstate, prefix):
        return (
            biz.place_order(self.store, bstate, order_id=f"{prefix}-PUB-A",
                            machine_id="M2", catalog_id="P1", seat_id="T"),
            biz.place_order(
                self.store,
                biz.BusinessStore(self.store).load(),
                order_id=f"{prefix}-PUB-B",
                machine_id="M2", catalog_id="P1", seat_id="T"),
        )

    def test_trial_display_is_not_delivery_before_promotion(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry(), self.inlib_entry()],
        )
        self.boot_gen6("M2")
        biz.prepare_trial_ledger(self.store, bstate)
        bstate = biz.BusinessStore(self.store).load()
        # 试运行里新目录可读、S 能看到馆内件，但只是显示。
        display = biz.trial_read(
            self.store, bstate, machine_id="M2", catalog_id="S1", seat_id="S"
        )
        self.assertEqual(display["kind"], biz.TRIAL_DISPLAY)
        self.assertFalse(display["promoted"])
        # 转正前权威仍是五代簿：馆内阅览订单不能被确认真实出件。
        self.assertEqual(biz.authority_snapshot(self.store)["medium_id"], MEDIUM_V5)
        bstate = biz.BusinessStore(self.store).load()
        attempt = biz.place_order(
            self.store, bstate, order_id="O-TRIAL", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(attempt["status"], biz.DECLINED)
        # 没有任何 FULFILLED 馆内签单。
        self.assertNotIn("O-TRIAL", [
            o for o, r in bstate["orders"].items() if r.get("status") == biz.FULFILLED
        ])

    def test_power_loss_before_promotion_keeps_v5_authority(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry(), self.inlib_entry()],
        )
        self.boot_gen6("M2")
        # 在冻结旧簿之后、原子切换之前掉电。
        with self.assertRaises(PowerCut):
            biz.promote_authority(
                self.store, bstate, scheme=biz.NEW_LEDGER,
                power_loss_after=biz.PHASE_V5_FROZEN,
            )
        # 重新上电：权威指针仍是五代。
        fresh, _, bstate2 = self.reload()
        self.assertEqual(biz.authority_snapshot(fresh)["medium_id"], MEDIUM_V5)
        # 公开单旧台离线可办。
        pub = biz.place_order(
            fresh, bstate2, order_id="O-PUB", machine_id="M2",
            catalog_id="P1", seat_id="T",
        )
        self.assertEqual(pub["status"], biz.FULFILLED)
        # 六代未正式开业，馆内阅览不能声称已交。
        inlib = biz.place_order(
            fresh, biz.BusinessStore(fresh).load(), order_id="O-INLIB",
            machine_id="M2", catalog_id="S1", seat_id="S",
        )
        self.assertEqual(inlib["status"], biz.DECLINED)
        # 接续后才转正。
        biz.resume_promotion(fresh, biz.BusinessStore(fresh).load())
        self.assertEqual(biz.authority_snapshot(fresh)["medium_id"], MEDIUM_V6)

    def test_power_loss_after_promotion_preserves_fulfilled_rights_once(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry(), self.inlib_entry()],
        )
        self.boot_gen6("M2")
        biz.promote_authority(self.store, bstate, scheme=biz.NEW_LEDGER)
        bstate = biz.BusinessStore(self.store).load()
        # 先办成一笔馆内阅览。
        inlib = biz.place_order(
            self.store, bstate, order_id="O-INLIB", machine_id="M2",
            catalog_id="S1", seat_id="S",
        )
        self.assertEqual(inlib["status"], biz.FULFILLED)
        receipt_id = inlib["receipt_id"]

        # 转正之后掉电、旧槽回启五代。
        self.rollback_to_gen5("M2")
        fresh, _, bstate2 = self.reload()
        # 权威仍是六代，已兑现权利不丢。
        self.assertEqual(biz.authority_snapshot(fresh)["medium_id"], MEDIUM_V6)
        hist = biz.get_order(bstate2, "O-INLIB")
        self.assertEqual(hist["receipt_id"], receipt_id)
        # 重复提交同一单不双发。
        again = biz.place_order(
            fresh, biz.BusinessStore(fresh).load(), order_id="O-INLIB",
            machine_id="M2", catalog_id="S1", seat_id="S",
        )
        self.assertEqual(again["receipt_id"], receipt_id)
        # 旧五代席读不出馆内件（对顾客保证旧席不会看到它）。
        view = biz.offline_view(
            fresh, biz.BusinessStore(fresh).load(),
            machine_id="M2", catalog_id="S1",
        )
        self.assertTrue(view["sealed"])

    def test_two_identical_public_orders_distinguish_display_vs_delivery(self):
        bstate = biz.initialize_business(
            self.store, force=True, contract=biz.NEW_LEDGER,
            initial_entries=[self.public_entry()],
        )
        self.boot_gen6("M2")
        biz.prepare_trial_ledger(self.store, bstate)
        bstate = biz.BusinessStore(self.store).load()
        # 两份内容相同的公开试单：一份只试显示。
        biz.trial_read(self.store, bstate, machine_id="M2",
                       catalog_id="P1", seat_id="T")
        # 另一份走正常申请入口确已出件。
        bstate = biz.BusinessStore(self.store).load()
        delivered = biz.place_order(
            self.store, bstate, order_id="PUB-REAL", machine_id="M2",
            catalog_id="P1", seat_id="T",
        )
        self.assertEqual(delivered["status"], biz.FULFILLED)
        bstate = biz.BusinessStore(self.store).load()
        # 试显示不产生订单/签单，真实出件才有。
        self.assertNotIn("P1-TRIAL", bstate["orders"])
        self.assertIn("PUB-REAL", bstate["orders"])
        self.assertEqual(len(bstate["trial_reads"]), 1)

    def test_crash_at_every_transfer_phase_never_double_or_loses(self):
        for phase in (
            biz.PHASE_PREPARED,
            biz.PHASE_G6_WRITTEN,
            biz.PHASE_V5_FROZEN,
        ):
            with self.subTest(phase=phase):
                tmp = tempfile.TemporaryDirectory()
                try:
                    store = Store(Path(tmp.name) / "s")
                    ctl = controller.initialize_state(store, force=True, package_dir=PACKAGE)
                    bs = biz.initialize_business(
                        store, force=True, contract=biz.NEW_LEDGER,
                        initial_entries=[self.public_entry(), self.inlib_entry()],
                    )
                    order = {
                        "order_id": "T-G6", "package_order_id": "ORD-G6-001",
                        "machine": "M2", "package": str(PACKAGE), "target_slot": "b",
                    }
                    controller.install_order(store, ctl, order)
                    controller.boot_machine(store, ctl, "M2", "pass")
                    with self.assertRaises(PowerCut):
                        biz.promote_authority(
                            store, bs, scheme=biz.NEW_LEDGER,
                            power_loss_after=phase,
                        )
                    fresh = Store(store.root)
                    bs2 = biz.BusinessStore(fresh).load()
                    # 掉电点在转正前：权威必然还是五代。
                    self.assertEqual(
                        biz.authority_snapshot(fresh)["medium_id"], MEDIUM_V5
                    )
                    biz.resume_promotion(fresh, bs2)
                    self.assertEqual(
                        biz.authority_snapshot(fresh)["medium_id"], MEDIUM_V6
                    )
                    # 续跑幂等：再调一次不改变、不重复。
                    promo = biz.resume_promotion(
                        fresh, biz.BusinessStore(fresh).load()
                    )
                    self.assertEqual(promo["phase"], biz.PHASE_COMMITTED)
                finally:
                    tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
