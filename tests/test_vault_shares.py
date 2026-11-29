"""vault_shares 的验收测试：算法、设备、收件室、寄送边界与穷举安全。"""

from __future__ import annotations

import random
import unittest

from subtitle_studio import FontStudio

from vault_shares.devices import DualReader, LightBox, Status
from vault_shares.grids import Grid, ShareKind
from vault_shares.mailer import EnvelopeError, IssueLedger
from vault_shares.rooms import Room, RoomCapability, Verdict
from vault_shares.security import verify_single_share_indistinguishable
from vault_shares.split import (
    apply_inverse,
    commitment_of,
    decode_visual,
    make_digital_pair,
    make_visual_pair,
    or_stack,
    xor_combine,
)


SECRET_A = Grid.from_rows([[1, 0, 1], [0, 1, 0], [1, 0, 1]])
SECRET_B = Grid.from_rows([[1, 1, 0], [0, 1, 0], [0, 1, 1]])


class SplitAlgorithmTests(unittest.TestCase):
    def test_visual_pair_doubles_width_and_round_trips(self):
        for seed in range(50):
            with self.subTest(seed=seed):
                a, b = make_visual_pair(SECRET_A, ("a", "b"), random.Random(seed))
                self.assertEqual(a.kind, ShareKind.VISUAL)
                self.assertEqual(a.grid.width, 2 * SECRET_A.width)
                self.assertEqual(b.grid.width, 2 * SECRET_A.width)
                self.assertEqual(decode_visual(a.grid, b.grid).matrix, SECRET_A.matrix)

    def test_visual_overlay_semantics(self):
        a, b = make_visual_pair(SECRET_A, ("a", "b"), random.Random(0))
        stacked = or_stack(a.grid, b.grid)
        # 黑格整对全遮光，白格恰有一枚透光。
        for y in range(SECRET_A.height):
            for x in range(SECRET_A.width):
                pair = (stacked.cell(2 * x, y), stacked.cell(2 * x + 1, y))
                if SECRET_A.cell(x, y):
                    self.assertEqual(pair, (1, 1))
                else:
                    self.assertIn(pair, ((0, 1), (1, 0)))

    def test_digital_pair_keeps_size_and_round_trips(self):
        for seed in range(50):
            rng = random.Random(seed)
            perm = tuple(rng.sample(range(SECRET_A.cells), SECRET_A.cells))
            a, b = make_digital_pair(SECRET_A, ("a", "b"), rng, perm)
            self.assertEqual((a.grid.width, a.grid.height), (SECRET_A.width, SECRET_A.height))
            restored = apply_inverse(xor_combine(a.grid, b.grid), perm)
            self.assertEqual(restored.matrix, SECRET_A.matrix)

    def test_commitment_is_content_only(self):
        self.assertEqual(commitment_of(SECRET_A), commitment_of(Grid.from_rows(SECRET_A.matrix)))
        self.assertNotEqual(commitment_of(SECRET_A), commitment_of(SECRET_B))


class SingleShareSecurityTests(unittest.TestCase):
    def test_exhaustive_distribution_identical_on_two_small_images(self):
        tiny = verify_single_share_indistinguishable(
            Grid.from_rows([[1, 0], [0, 1]]),
            Grid.from_rows([[0, 0], [1, 1]]),
        )
        small = verify_single_share_indistinguishable(SECRET_A, SECRET_B)
        for report in (tiny, small):
            self.assertTrue(report["passed"])
            for kind in ("visual", "digital"):
                for seat in ("seat1", "seat2"):
                    self.assertTrue(report[kind][seat]["identical_distribution"])

    def test_catalog_never_reveals_content(self):
        ledger = IssueLedger()
        contract, e1, e2 = ledger.issue("O", SECRET_A, ShareKind.VISUAL, random.Random(1))
        for seat in (1, 2):
            for entry in ledger.catalogs[seat].entries():
                self.assertNotIn("matrix", entry.__dict__)
                self.assertNotIn("commitment", entry.__dict__)
                self.assertEqual(entry.state, "active")
        # 合同里只有承诺哈希，没有原稿矩阵。
        self.assertNotIn("matrix", contract.__dict__)
        self.assertEqual(contract.commitment, commitment_of(SECRET_A))


class DeviceTests(unittest.TestCase):
    def test_lightbox_requires_full_horizontal_pairs(self):
        a, b = make_visual_pair(SECRET_A, ("a", "b"), random.Random(2))
        wide = LightBox(6).read(a, b)
        self.assertEqual(wide.status, Status.DECODED)
        self.assertEqual(wide.grid.matrix, SECRET_A.matrix)

        narrow = LightBox(3).read(a, b)
        self.assertEqual(narrow.status, Status.INCOMPLETE_VIEWPORT)
        self.assertEqual(narrow.visible_width, 2)  # 奇数视口丢掉半个像素对

        # 断电不影响灯箱目验。
        dark = LightBox(6, powered=False).read(a, b)
        self.assertEqual(dark.status, Status.DECODED)

    def test_lightbox_only_sees_noise_photo_of_digital_shares(self):
        rng = random.Random(3)
        perm = tuple(rng.sample(range(SECRET_A.cells), SECRET_A.cells))
        a, b = make_digital_pair(SECRET_A, ("a", "b"), rng, perm)
        outcome = LightBox(6).read(a, b)
        self.assertEqual(outcome.status, Status.WRONG_MEDIUM)
        # 合影存在但不等于任何原说明，证明灯箱无法据此分辨内容。
        self.assertIsNotNone(outcome.grid)
        self.assertNotEqual(outcome.grid.matrix, SECRET_A.matrix)

    def test_dual_reader_needs_calibration(self):
        rng = random.Random(4)
        perm = tuple(rng.sample(range(SECRET_A.cells), SECRET_A.cells))
        a, b = make_digital_pair(SECRET_A, ("a", "b"), rng, perm)
        without = DualReader(3).read(a, b, order_id="O")
        self.assertEqual(without.status, Status.UNSUPPORTED)
        with_cal = DualReader(3, calibration={"O": perm}).read(a, b, order_id="O")
        self.assertEqual(with_cal.status, Status.DECODED)
        self.assertEqual(with_cal.grid.matrix, SECRET_A.matrix)


class RoomAndMailingTests(unittest.TestCase):
    def _issued(self):
        ledger = IssueLedger()
        visual = ledger.issue("V", SECRET_A, ShareKind.VISUAL, random.Random(5))
        digital = ledger.issue("D", SECRET_B, ShareKind.DIGITAL, random.Random(6))
        return ledger, visual, digital

    def _rooms(self, visual_contract, digital_contract):
        jia = Room("甲", RoomCapability(lightbox_width=6))
        yi = Room("乙", RoomCapability(reader_width=3))
        normal = Room("正常", RoomCapability(lightbox_width=6, reader_width=3))
        for room in (jia, yi, normal):
            room.install_contract(visual_contract)
            room.install_contract(digital_contract)
        return jia, yi, normal

    def test_station_capabilities_match_contract_promises(self):
        _, (vc, ve1, ve2), (dc, de1, de2) = self._issued()
        jia, yi, normal = self._rooms(vc, dc)

        self.assertTrue(jia.intake("V", (ve1, ve2)).signed)
        self.assertEqual(jia.intake("D", (de1, de2)).verdict, Verdict.WRONG_ROOM)
        self.assertTrue(yi.intake("D", (de1, de2)).signed)
        self.assertEqual(yi.intake("V", (ve1, ve2)).verdict, Verdict.WRONG_ROOM)
        self.assertTrue(normal.intake("V", (ve1, ve2)).signed)
        self.assertTrue(normal.intake("D", (de1, de2)).signed)

    def test_cross_order_second_share_rejected_sealed(self):
        ledger, (vc, ve1, ve2), (dc, de1, de2) = self._issued()
        _, _, xe2 = ledger.issue("X", SECRET_B, ShareKind.DIGITAL, random.Random(7))
        _, _, normal = self._rooms(vc, dc)
        receipt = normal.intake("D", (de1, xe2))
        self.assertEqual(receipt.verdict, Verdict.DISCREPANCY)
        self.assertIn("串单", receipt.reason)
        self.assertTrue(xe2.sealed)  # 对版失败，信封保持封口
        # 恢复正确两片即可签收。
        self.assertTrue(normal.intake("D", (de1, de2)).signed)

    def test_viewport_and_reader_changes_control_readable_edition(self):
        _, (vc, ve1, ve2), (dc, de1, de2) = self._issued()
        narrow = Room("窄", RoomCapability(lightbox_width=3, reader_width=3))
        narrow.install_contract(vc)
        narrow.install_contract(dc)
        cut = narrow.intake("V", (ve1, ve2))
        self.assertEqual(cut.verdict, Verdict.DISCREPANCY)
        self.assertIsNotNone(cut.visible_grid)  # 只带回截断的部分可见格
        self.assertTrue(narrow.intake("D", (de1, de2)).signed)  # 原尺寸片不受影响

    def test_reissue_revokes_old_edition_and_catalog_entries(self):
        ledger, (vc, ve1, ve2), _ = self._issued()
        new_contract, ne1, ne2 = ledger.reissue("V", random.Random(8))
        _, _, normal = self._rooms(vc, ledger.current_contract("D"))

        # 正常室仍持旧合同：新版片版次不符，不拆封。
        stale = normal.intake("V", (ne1, ne2))
        self.assertEqual(stale.verdict, Verdict.DISCREPANCY)
        self.assertIn("版", stale.reason)
        self.assertTrue(ne1.sealed and ne2.sealed)

        # 旧寄片号在两席目录中均已作废。
        for seat in (1, 2):
            old = [e for e in ledger.catalogs[seat].entries()
                   if e.order_id == "V" and e.edition == 1]
            self.assertTrue(old)
            self.assertTrue(all(e.state == "revoked" for e in old))

        normal.install_contract(new_contract)
        self.assertTrue(normal.intake("V", (ne1, ne2)).signed)

    def test_single_share_or_mislabelled_seat_is_discrepancy(self):
        _, (vc, ve1, ve2), _ = self._issued()
        _, _, normal = self._rooms(vc, vc)
        one = normal.intake("V", (ve1,))
        self.assertEqual(one.verdict, Verdict.DISCREPANCY)
        # 信封按席位标签路由；把第二片的标签伪造成第一席即对版失败且不拆封。
        from dataclasses import replace
        forged = replace(ve2, seat=1)
        mislabelled = normal.intake("V", (ve1, forged))
        self.assertEqual(mislabelled.verdict, Verdict.DISCREPANCY)
        self.assertTrue(forged.sealed)

    def test_envelope_cannot_be_reused_after_opening(self):
        _, (vc, ve1, ve2), _ = self._issued()
        _, _, normal = self._rooms(vc, vc)
        self.assertTrue(normal.intake("V", (ve1, ve2)).signed)
        # 原信封对象仍是 sealed（房间拿到的落封副本不回传给保管人）。
        self.assertTrue(ve1.sealed)
        with self.assertRaises(EnvelopeError):
            from vault_shares.mailer import open_envelope
            opened = open_envelope(ve1, vc, expected_seat=1)
            open_envelope(opened, vc, expected_seat=1)


class FontStudioIntegrationTests(unittest.TestCase):
    def test_locked_canvas_issuance_and_acceptance(self):
        studio = FontStudio()
        receipt = studio.import_path("packages/fangyuan.json")
        lock = studio.lock_layout("永", package_id=receipt["package_id"], line_width=4)
        secret = Grid.from_fontstudio_canvas(studio.read_canvas(lock["lock_id"]))

        ledger = IssueLedger()
        contract, e1, e2 = ledger.issue("FS", secret, ShareKind.VISUAL, random.Random(9))
        room = Room(
            "FontStudio 验收室",
            RoomCapability(lightbox_width=2 * secret.width, reader_width=secret.width),
        )
        room.install_contract(contract)
        signed = room.intake("FS", (e1, e2), power_on=False)
        self.assertTrue(signed.signed)
        self.assertEqual(Grid.from_dict(signed.visible_grid).matrix, secret.matrix)


if __name__ == "__main__":
    unittest.main()
