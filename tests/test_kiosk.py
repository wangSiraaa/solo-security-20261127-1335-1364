from __future__ import annotations

import copy
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from subtitle_studio import FontStudio  # noqa: E402
from subtitle_studio.kiosk import (  # noqa: E402
    DeviceProfile,
    IN_PROGRAM_CHECK_PATH,
    InputEvent,
    Kiosk,
    PANEL_KEY_PATH,
    Photo,
    PhotoLibrary,
    PublicRegistry,
    Scope,
    TOUCH_VIEWFINDER_PATH,
    Viewport,
    application_hash,
)
from subtitle_studio.kiosk.errors import (  # noqa: E402
    DeviceConfigurationError,
    ProtectedPathClosed,
    RegistryRejected,
    ScopeRejected,
    UntrustedInput,
    VisibilityNotMet,
)
from subtitle_studio.kiosk.photos import Application  # noqa: E402

PACKAGES = ROOT / "packages"


def photo(photo_id: str, width: int, height: int = 5, *, salt: int = 1) -> Photo:
    matrix = tuple(
        tuple(((x * 3 + y * 5 + salt) % 9) + 1 for x in range(width))
        for y in range(height)
    )
    return Photo(photo_id=photo_id, matrix=matrix)


class KioskTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.studio = FontStudio(store_dir=self.tmp.name)
        self.studio.import_path(PACKAGES / "fangyuan.json")
        self.library = PhotoLibrary()
        self.registry = PublicRegistry(self.studio, self.library)
        self.panel = Kiosk.bootstrap(
            DeviceProfile.independent_panel(panel_width=10),
            store_dir=self.tmp.name,
            shared_registry=self.registry,
        )
        self.touch = Kiosk.bootstrap(
            DeviceProfile.touchscreen(panel_width=10, operator_band_columns=2),
            store_dir=self.tmp.name,
            shared_registry=self.registry,
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _app(self, kiosk: Kiosk, order: str, width: int, scope: Scope, *, salt: int = 1):
        p = photo(f"{order}-photo", width, salt=salt)
        c = photo(f"{order}-compare", width, salt=salt + 100)
        return kiosk.apply(order, p, "巡展公开用途", c, scope), p, c


class PhotoAndApplicationTests(KioskTestBase):
    def test_photo_identity_is_content_addressed(self) -> None:
        p1 = photo("p", 9, salt=1)
        p2 = photo("p", 9, salt=1)
        p3 = photo("p", 9, salt=2)
        self.assertEqual(p1.content_hash(), p2.content_hash())
        self.assertNotEqual(p1.content_hash(), p3.content_hash())

    def test_changing_one_cell_changes_application_hash(self) -> None:
        app, p, c = self._app(self.panel, "O1", 9, Scope.whole())
        mutated = Photo(
            photo_id=p.photo_id,
            # 只动最后一列（修补痕所在列）。
            matrix=tuple(
                tuple(99 if x == p.width - 1 else v for x, v in enumerate(row))
                for row in p.matrix
            ),
        )
        self.assertNotEqual(mutated.content_hash(), p.content_hash())
        swapped = Application(
            order_no="O1",
            photo_hash=mutated.content_hash(),
            purpose=app.purpose,
            comparison_hash=app.comparison_hash,
            scope=app.scope,
        )
        self.assertNotEqual(application_hash(swapped), application_hash(app))

    def test_comparison_must_be_a_different_image(self) -> None:
        p = photo("p", 5)
        with self.assertRaises(ValueError):
            Application(
                order_no="X",
                photo_hash=p.content_hash(),
                purpose="u",
                comparison_hash=p.content_hash(),
                scope=Scope.whole(),
            )

    def test_crop_is_independent_snapshot(self) -> None:
        p = photo("p", 9)
        crop = p.crop(1, 6, label="t")
        self.assertEqual((crop.width, crop.height), (5, p.height))
        self.assertNotEqual(crop.content_hash(), p.content_hash())


class DeviceContractTests(KioskTestBase):
    def test_touchscreen_viewfinder_excludes_operator_band(self) -> None:
        device = DeviceProfile.touchscreen(panel_width=10, operator_band_columns=2)
        self.assertEqual(device.viewfinder_width, 8)

    def test_band_cannot_consume_panel(self) -> None:
        with self.assertRaises(DeviceConfigurationError):
            DeviceProfile.touchscreen(panel_width=10, operator_band_columns=10)

    def test_in_program_check_is_never_trusted(self) -> None:
        app, _, _ = self._app(self.panel, "O", 5, Scope.whole())
        with self.assertRaises(UntrustedInput):
            self.panel.present_and_sign(app, InputEvent(IN_PROGRAM_CHECK_PATH))

    def test_closed_path_blocks_even_physical_key(self) -> None:
        closed = Kiosk.bootstrap(
            DeviceProfile.independent_panel(path_connected=False),
            store_dir=self.tmp.name,
            shared_registry=self.registry,
        )
        app, _, _ = self._app(closed, "O", 5, Scope.whole())
        with self.assertRaises(ProtectedPathClosed):
            closed.present_and_sign(app, InputEvent(PANEL_KEY_PATH))

    def test_foreign_input_path_rejected(self) -> None:
        app, _, _ = self._app(self.touch, "O", 5, Scope.whole())
        with self.assertRaises(UntrustedInput):
            # 实体键事件不能喂给触屏合同的取景框通路。
            self.touch.present_and_sign(app, InputEvent(PANEL_KEY_PATH))


class IndependentPanelContractTests(KioskTestBase):
    def test_full_frame_nine_columns_signed_and_delivered(self) -> None:
        app, p, _ = self._app(self.panel, "A", 9, Scope.whole())
        receipt = self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))
        entry = self.registry.deliver(receipt, app)
        self.assertEqual(entry.delivered_kind, "full_frame")
        self.assertEqual(entry.delivered_hash, p.content_hash())
        self.assertEqual(receipt.visible_columns, {"start": 0, "end": 9})
        self.assertTrue(receipt.font_lock["lock_id"].startswith("lock_"))

    def test_missing_one_column_cannot_evidence_full_consent(self) -> None:
        app, _, _ = self._app(self.panel, "A", 9, Scope.whole())
        pres = self.panel.present(app, main_panel_visible_width=8)
        with self.assertRaises(VisibilityNotMet):
            self.panel.sign(app, pres, InputEvent(PANEL_KEY_PATH))
        self.assertIsNone(self.registry.entry_for_order("A"))

    def test_partial_scope_rejected_by_panel(self) -> None:
        app, _, _ = self._app(self.panel, "A", 9, Scope.segment(1, 6))
        with self.assertRaises(ScopeRejected):
            self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))


class TouchscreenContractTests(KioskTestBase):
    def test_authorized_crop_delivered_original_held_back(self) -> None:
        app, p, _ = self._app(self.touch, "B", 9, Scope.segment(1, 6))
        pres = self.touch.present(app, viewport=Viewport(offset=1))
        self.assertEqual(pres.visible_photo_columns(p.content_hash()), (1, 9))
        receipt = self.touch.sign(app, pres, InputEvent(TOUCH_VIEWFINDER_PATH))
        entry = self.registry.deliver(receipt, app)
        self.assertEqual(entry.delivered_kind, "authorized_crop")
        self.assertEqual(entry.delivered_hash, p.crop(1, 6, label="consent-1-6").content_hash())
        self.assertNotEqual(entry.delivered_hash, p.content_hash())
        # 任何条目都不得收录乙的原件。
        self.assertTrue(all(e.delivered_hash != p.content_hash() for e in self.registry.entries()))

    def test_forced_full_frame_rejected_when_viewfinder_too_narrow(self) -> None:
        app, _, _ = self._app(self.touch, "B", 9, Scope.whole())
        pres = self.touch.present(app, viewport=Viewport(offset=0))  # 只见 0..8
        with self.assertRaises(VisibilityNotMet):
            self.touch.sign(app, pres, InputEvent(TOUCH_VIEWFINDER_PATH))

    def test_unseen_columns_cannot_be_consented(self) -> None:
        # 取景框停在偏移 4，只见 [4,9)，却想同意 [1,6)：列 1..3 没看过。
        app, _, _ = self._app(self.touch, "B", 9, Scope.segment(1, 6))
        pres = self.touch.present(app, viewport=Viewport(offset=4))
        with self.assertRaises(VisibilityNotMet):
            self.touch.sign(app, pres, InputEvent(TOUCH_VIEWFINDER_PATH))

    def test_five_column_full_frame_works_on_touchscreen(self) -> None:
        app, p, _ = self._app(self.touch, "C", 5, Scope.whole())
        receipt = self.touch.present_and_sign(app, InputEvent(TOUCH_VIEWFINDER_PATH))
        entry = self.registry.deliver(receipt, app)
        self.assertEqual(entry.delivered_hash, p.content_hash())

    def test_viewfinder_offset_outside_photo_rejected(self) -> None:
        app, _, _ = self._app(self.touch, "B", 9, Scope.segment(1, 6))
        with self.assertRaises(ValueError):
            self.touch.present(app, viewport=Viewport(offset=9))

    def test_photo_wider_than_panel_cannot_full_frame_consent(self) -> None:
        # 面板十列、照片十二列，且不准缩放/翻页：全幅签单必拒，不入册。
        app, _, _ = self._app(self.panel, "WIDE", 12, Scope.whole())
        with self.assertRaises(VisibilityNotMet):
            self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))
        self.assertIsNone(self.registry.entry_for_order("WIDE"))


class RegistryTests(KioskTestBase):
    def test_same_receipt_twice_is_idempotent(self) -> None:
        app, _, _ = self._app(self.panel, "C", 5, Scope.whole())
        receipt = self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))
        first = self.registry.deliver(receipt, app)
        second = self.registry.deliver(receipt, app)
        self.assertEqual(first.entry_id, second.entry_id)
        self.assertEqual(self.registry.accepted_count(), 1)
        self.assertEqual(
            [r.outcome for r in self.registry.audit_log()],
            ["accepted", "duplicate"],
        )

    def test_swapped_photo_replaying_old_receipt_is_rejected(self) -> None:
        app, p, c = self._app(self.panel, "C", 5, Scope.whole())
        receipt = self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))
        self.registry.deliver(receipt, app)
        before = self.registry.accepted_count()

        other = photo("C-prime", 5, salt=777)
        self.library.add(other)
        swapped = Application(
            order_no="C-SWAP",
            photo_hash=other.content_hash(),
            purpose=app.purpose,
            comparison_hash=app.comparison_hash,
            scope=app.scope,
        )
        with self.assertRaises(RegistryRejected):
            self.registry.deliver(receipt, swapped)
        self.assertEqual(self.registry.accepted_count(), before)

    def test_tampered_receipt_hash_is_rejected(self) -> None:
        app, _, _ = self._app(self.panel, "C", 5, Scope.whole())
        receipt = self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH)).to_dict()
        tampered = copy.deepcopy(receipt)
        tampered["purpose"] = "被偷偷改写的用途"
        with self.assertRaises(RegistryRejected):
            self.registry.deliver(tampered, app)
        self.assertEqual(self.registry.accepted_count(), 0)

    def test_same_order_second_distinct_receipt_rejected(self) -> None:
        app, _, _ = self._app(self.panel, "C", 5, Scope.whole())
        r1 = self.panel.present_and_sign(
            app, InputEvent(PANEL_KEY_PATH, session_nonce="s1")
        )
        r2 = self.panel.present_and_sign(
            app, InputEvent(PANEL_KEY_PATH, session_nonce="s2")
        )
        self.registry.deliver(r1, app)
        with self.assertRaises(RegistryRejected):
            self.registry.deliver(r2, app)
        self.assertEqual(self.registry.accepted_count(), 1)

    def test_receipt_number_replays_delivered_version(self) -> None:
        app, p, _ = self._app(self.touch, "B", 9, Scope.segment(1, 6))
        receipt = self.touch.present_and_sign(
            app, InputEvent(TOUCH_VIEWFINDER_PATH), viewport=Viewport(offset=1)
        )
        entry = self.registry.deliver(receipt, app)
        review = self.registry.verify_entry_from_receipt_number(entry)
        self.assertEqual(review["order_no"], "B")
        self.assertEqual(review["delivered_hash"], entry.delivered_hash)
        self.assertEqual(review["font_lock_id"], receipt.font_lock["lock_id"])


class FontStudioLockBindingTests(KioskTestBase):
    def test_receipt_pins_fontstudio_lock_and_canvas(self) -> None:
        from subtitle_studio.canonical import canonical_hash

        app, _, _ = self._app(self.panel, "A", 5, Scope.whole())
        receipt = self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))
        lock = self.studio.get_lock(receipt.font_lock["lock_id"])
        self.assertEqual(
            canonical_hash(lock["canvas"]["matrix"]),
            receipt.font_lock["canvas_hash"],
        )
        self.assertEqual(lock["package_id"], receipt.font_lock["package_id"])

    def test_exhibitor_custom_compliant_font_flows_through(self) -> None:
        custom = {
            "id": "exhibitor-pack",
            "fallback": "?",
            "glyphs": {"展": "zhan", "?": "ask"},
            "primitives": {
                "zhan": [
                    {"op": "square", "x": 0, "y": 0, "size": 3},
                    {"op": "square", "x": 1, "y": 2},
                ],
                "ask": [
                    {"op": "square", "x": 0, "y": 0},
                    {"op": "square", "x": 2, "y": 0},
                    {"op": "square", "x": 1, "y": 2},
                ],
            },
        }
        self.panel.import_program_font(custom)
        self.panel.use_program_font("exhibitor-pack")
        app, _, _ = self._app(self.panel, "A", 5, Scope.whole())
        receipt = self.panel.present_and_sign(app, InputEvent(PANEL_KEY_PATH))
        self.assertEqual(receipt.font_lock["package_id"], "exhibitor-pack")
        entry = self.registry.deliver(receipt, app)
        self.assertEqual(entry.font_lock_id, receipt.font_lock["lock_id"])


if __name__ == "__main__":
    unittest.main()
