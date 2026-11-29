"""Partition-refresh e-ink panel simulator and the exhibition cabinet gate.

The virtual :class:`~subtitle_studio.canvas.VirtualCanvas` produced by
:meth:`FontStudio.lock_layout` is only an in-memory snapshot.  This module
moves those locked snapshots onto a *physical* bistable panel and adds the
operational protocol of a gallery change-over:

* a refresh is **partitioned** — one region is repainted while the rest of the
  panel keeps showing the previous round's ink;
* a power cut never blanks the panel, because e-ink holds its last frame with
  no power;
* each partition refresh returns a content-addressed receipt that is matched
  back against the real screen later, so a receipt arriving late can be told
  apart from the current round;
* the cabinet *door* only opens when the accepted evidence covers exactly what
  a visitor can actually see during every open slot — a private draft or an
  unverified region can never be unveiled.

Exactly one apparatus is installed per hall:

``flip``
    One opaque two-sided plate.  The back is pre-painted in private and the
    whole plate turns at the agreed beat, so the public never sees a partial
    refresh and may buy a *continuous* old-public display.  Once flipped, the
    back cannot be revealed again until every region on it has been verified.

``cover``
    A mechanical mask with two independently lockable windows.  Regions are
    covered first and verified under the mask; a client may buy the right to
    unveil one window early.  While the panel is still refreshing there is no
    guarantee that the full old public page stays continuously readable.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
import json

from .canonical import canonical_hash
from .errors import (
    GalleryError,
    GateSealedError,
    HardwareModeError,
    StaleReceiptError,
    WriteFailedError,
)
from .studio import FontStudio

FLIP = "flip"
COVER = "cover"
MODES = (FLIP, COVER)

LEFT = "left"
RIGHT = "right"
REGIONS = (LEFT, RIGHT)

# Back-of-house visibility labels.
VISIBLE = "visible"
COVERED = "covered"


def _clone(matrix: list[list[int]]) -> list[list[int]]:
    return [row[:] for row in matrix]


def _cells(matrix: list[list[int]]) -> set[tuple[int, int]]:
    return {(x, y) for y, row in enumerate(matrix) for x, v in enumerate(row) if v}


# ---------------------------------------------------------------------------
# Region geometry
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Region:
    """A rectangular partition of the panel, expressed in panel cells."""

    name: str
    x: int
    y: int
    width: int
    height: int

    def crop(self, matrix: list[list[int]]) -> list[list[int]]:
        return [
            row[self.x : self.x + self.width]
            for row in matrix[self.y : self.y + self.height]
        ]

    def local_to_panel(self, cells: set[tuple[int, int]]) -> set[tuple[int, int]]:
        return {(self.x + lx, self.y + ly) for lx, ly in cells}

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "x": self.x,
            "y": self.y,
            "width": self.width,
            "height": self.height,
        }


def split_regions(width: int, height: int) -> dict[str, Region]:
    """Cut a panel into a left and a right half-width region."""

    half = width // 2
    return {
        LEFT: Region(LEFT, 0, 0, half, height),
        RIGHT: Region(RIGHT, half, 0, width - half, height),
    }


# ---------------------------------------------------------------------------
# Refresh receipts
# ---------------------------------------------------------------------------

@dataclass
class RefreshReceipt:
    """The evidence returned by one partition refresh.

    A receipt is content-addressed by the region's actual post-refresh matrix
    and the round it belongs to.  Presenting an old receipt against a panel
    that has since moved on is detected with :meth:`matches` and rejected.
    """

    receipt_id: str
    region: str
    round_no: int
    lock_id: str
    matrix: list[list[int]]
    ink_cells: list[list[int]]
    write_failed: bool

    def fingerprint(self) -> str:
        return canonical_hash(
            {
                "region": self.region,
                "round": self.round_no,
                "lock_id": self.lock_id,
                "matrix": self.matrix,
            }
        )[:20]

    def matches(self, panel: "EInkPanel", region: str) -> bool:
        """True when this receipt still describes the screen's current ink."""

        current = panel.region_matrix(region)
        return (
            not self.write_failed
            and current == self.matrix
            and panel.round_no == self.round_no
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "receipt_id": self.receipt_id,
            "region": self.region,
            "round_no": self.round_no,
            "lock_id": self.lock_id,
            "matrix": self.matrix,
            "ink_cells": self.ink_cells,
            "write_failed": self.write_failed,
            "fingerprint": self.fingerprint(),
        }


# ---------------------------------------------------------------------------
# Physical panel
# ---------------------------------------------------------------------------

class EInkPanel:
    """A bistable, partition-refreshable panel with two physical configurations.

    The panel always keeps two independent frames, ``front`` and ``back``, as
    real e-ink sheets would.  In ``flip`` mode one of them physically faces the
    visitors; in ``cover`` mode the single front sheet is screened by the
    lockable windows.  Frames survive :meth:`power_cycle` unchanged.
    """

    def __init__(self, width: int, height: int, mode: str):
        if mode not in MODES:
            raise ValueError(f"hardware mode must be one of {MODES}")
        self.width = width
        self.height = height
        self.mode = mode
        self.regions = split_regions(width, height)
        blank = [[0 for _ in range(width)] for _ in range(height)]
        self.front: list[list[int]] = _clone(blank)
        self.back: list[list[int]] = _clone(blank)
        # Which sheet faces the visitor (flip only).
        self.facing: str = "front"
        # cover-only window state; a window starts closed.
        self.windows: dict[str, str] = {LEFT: "closed", RIGHT: "closed"}
        self.round_no: int = 0
        self.refreshing: bool = False
        self.event_log: list[dict[str, Any]] = []

    # ----- framing --------------------------------------------------------

    def _frame(self, which: str) -> list[list[int]]:
        return self.front if which == "front" else self.back

    def region_matrix(self, region_name: str, frame: str | None = None) -> list[list[int]]:
        if frame is None:
            frame = "back" if self.mode == FLIP and self.facing == "front" else "front"
        region = self.regions[region_name]
        return region.crop(self._frame(frame))

    def active_frame(self) -> str:
        """The frame visitors currently see (flip) or the only sheet (cover)."""

        return self.facing if self.mode == FLIP else "front"

    # ----- partition refresh ---------------------------------------------

    def begin_round(self) -> int:
        self.round_no += 1
        self.refreshing = True
        self.event_log.append({"event": "begin_round", "round": self.round_no})
        return self.round_no

    def refresh_region(
        self,
        region_name: str,
        matrix: list[list[int]],
        *,
        lock_id: str,
        frame: str | None = None,
        fail: bool = False,
    ) -> RefreshReceipt:
        """Repaint one partition.  Cells outside the partition keep their ink.

        With ``fail=True`` the new-round write is simulated as broken: the
        partition is left holding the previous round's ink and the returned
        receipt is marked ``write_failed`` so the gate can never accept it.
        """

        if region_name not in self.regions:
            raise GalleryError(f"unknown region {region_name!r}; have {REGIONS}")
        region = self.regions[region_name]
        if len(matrix) != region.height or any(len(row) != region.width for row in matrix):
            raise GalleryError(
                f"matrix for region {region_name!r} must be {region.width}x{region.height}"
            )

        target_frame = frame or ("back" if self.mode == FLIP else "front")
        sheet = self._frame(target_frame)
        before = region.crop(sheet)

        if fail:
            # A failed write changes nothing: the bistable cells keep old ink.
            landed = _clone(before)
            receipt = RefreshReceipt(
                receipt_id="rcpt_failed_" + canonical_hash(
                    {"region": region_name, "round": self.round_no, "lock_id": lock_id, "fail": True}
                )[:12],
                region=region_name,
                round_no=self.round_no,
                lock_id=lock_id,
                matrix=landed,
                ink_cells=sorted(c for c in (region.local_to_panel(_cells(landed)))),
                write_failed=True,
            )
            self.event_log.append(
                {"event": "write_failed", "region": region_name, "round": self.round_no, "lock_id": lock_id}
            )
            return receipt

        for ly in range(region.height):
            for lx in range(region.width):
                sheet[region.y + ly][region.x + lx] = matrix[ly][lx]
        landed = region.crop(sheet)
        receipt = RefreshReceipt(
            receipt_id="rcpt_" + canonical_hash(
                {"region": region_name, "round": self.round_no, "lock_id": lock_id, "matrix": landed}
            )[:16],
            region=region_name,
            round_no=self.round_no,
            lock_id=lock_id,
            matrix=landed,
            ink_cells=sorted(region.local_to_panel(_cells(landed))),
            write_failed=False,
        )
        self.event_log.append(
            {"event": "refresh", "region": region_name, "round": self.round_no, "frame": target_frame,
             "lock_id": lock_id, "receipt_id": receipt.receipt_id}
        )
        return receipt

    def end_round(self) -> None:
        self.refreshing = False
        self.event_log.append({"event": "end_round", "round": self.round_no})

    def power_cycle(self) -> dict[str, Any]:
        """Cut and restore power.  Every frame keeps its last ink."""

        before = {"front": _clone(self.front), "back": _clone(self.back)}
        self.refreshing = False
        self.event_log.append({"event": "power_cycle", "round": self.round_no})
        after = {"front": _clone(self.front), "back": _clone(self.back)}
        assert before == after
        return {"retained": True, "round_no": self.round_no, "facing": self.facing, "windows": dict(self.windows)}

    # ----- physical hand-over --------------------------------------------

    def flip(self) -> str:
        if self.mode != FLIP:
            raise HardwareModeError("flip is only available with the two-sided plate apparatus")
        self.facing = "back" if self.facing == "front" else "front"
        self.event_log.append({"event": "flip", "now_facing": self.facing, "round": self.round_no})
        return self.facing

    def cover_all(self) -> None:
        if self.mode != COVER:
            raise HardwareModeError("lockable windows are only available with the mask apparatus")
        self.windows = {LEFT: "closed", RIGHT: "closed"}
        self.event_log.append({"event": "cover_all", "round": self.round_no})

    def unveil_window(self, region_name: str) -> None:
        if self.mode != COVER:
            raise HardwareModeError("lockable windows are only available with the mask apparatus")
        if region_name not in self.windows:
            raise GalleryError(f"unknown window {region_name!r}")
        self.windows[region_name] = "open"
        self.event_log.append({"event": "unveil_window", "region": region_name, "round": self.round_no})

    # ----- what a visitor actually sees -----------------------------------

    def visible_view(self) -> dict[str, str]:
        """Visibility label per region during the current open slot."""

        if self.mode == FLIP:
            # The whole facing sheet is public at once; the other side is
            # physically hidden and may hold private, unverified work.
            return {LEFT: VISIBLE, RIGHT: VISIBLE}
        return {
            name: (VISIBLE if state == "open" else COVERED)
            for name, state in self.windows.items()
        }

    def visible_matrix(self) -> list[list[int]]:
        """The exact cells a visitor can read now; covered regions read blank."""

        view = self.visible_view()
        sheet = self._frame(self.active_frame())
        out = _clone(sheet)
        if self.mode == COVER:
            for name, state in self.windows.items():
                if state == "closed":
                    region = self.regions[name]
                    for ly in range(region.height):
                        for lx in range(region.width):
                            out[region.y + ly][region.x + lx] = 0
        return out

    def snapshot(self) -> dict[str, Any]:
        return {
            "width": self.width,
            "height": self.height,
            "mode": self.mode,
            "front": self.front,
            "back": self.back,
            "facing": self.facing,
            "windows": dict(self.windows),
            "round_no": self.round_no,
            "refreshing": self.refreshing,
            "regions": {name: region.to_dict() for name, region in self.regions.items()},
            "event_log": self.event_log,
        }

    @classmethod
    def restore(cls, data: dict[str, Any]) -> "EInkPanel":
        panel = cls(data["width"], data["height"], data["mode"])
        panel.front = data["front"]
        panel.back = data["back"]
        panel.facing = data["facing"]
        panel.windows = data["windows"]
        panel.round_no = data["round_no"]
        panel.refreshing = data["refreshing"]
        panel.event_log = list(data.get("event_log", []))
        return panel


# ---------------------------------------------------------------------------
# Change-over application
# ---------------------------------------------------------------------------

@dataclass
class RegionPlan:
    """One region of a change-over application.

    ``private_lock_id`` says where the private draft physically lives (the back
    sheet or the covered front).  ``residue_cells`` are the only cells at which
    leftover ink from the previous round is allowed to remain; everywhere else
    the final public lock must match exactly.
    """

    region: str
    private_lock_id: str
    final_lock_id: str
    residue_cells: list[tuple[int, int]] = field(default_factory=list)
    verified: bool = False
    verified_round: int | None = None
    receipt_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "region": self.region,
            "private_lock_id": self.private_lock_id,
            "final_lock_id": self.final_lock_id,
            "residue_cells": [list(cell) for cell in self.residue_cells],
            "verified": self.verified,
            "verified_round": self.verified_round,
            "receipt_id": self.receipt_id,
        }


class ExhibitionApplication:
    """The same on-site sheet, listing drafts, allowed residue and final copy."""

    def __init__(
        self,
        application_id: str,
        *,
        mode: str,
        plans: dict[str, RegionPlan],
        mandate: str = "standard",
    ):
        if mode not in MODES:
            raise ValueError(f"hardware mode must be one of {MODES}")
        if set(plans) != set(REGIONS):
            raise GalleryError(f"an application must carry both regions {REGIONS}")
        self.application_id = application_id
        self.mode = mode
        self.mandate = mandate
        self.plans = plans
        self.status = "filed"

    def to_dict(self) -> dict[str, Any]:
        return {
            "application_id": self.application_id,
            "mode": self.mode,
            "mandate": self.mandate,
            "status": self.status,
            "plans": {name: plan.to_dict() for name, plan in self.plans.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ExhibitionApplication":
        plans = {
            name: RegionPlan(
                region=item["region"],
                private_lock_id=item["private_lock_id"],
                final_lock_id=item["final_lock_id"],
                residue_cells=[tuple(cell) for cell in item["residue_cells"]],
                verified=item["verified"],
                verified_round=item["verified_round"],
                receipt_id=item["receipt_id"],
            )
            for name, item in data["plans"].items()
        }
        app = cls(data["application_id"], mode=data["mode"], plans=plans, mandate=data.get("mandate", "standard"))
        app.status = data["status"]
        return app


# ---------------------------------------------------------------------------
# Gallery cabinet
# ---------------------------------------------------------------------------

class GalleryHall:
    """Binds :class:`FontStudio` locks to a physical panel and a cabinet door.

    The hall owns one :class:`FontStudio` (the typesetting room), one
    :class:`EInkPanel` (the physical screen) and the gate logic that decides
    which unveiling receipts the door accepts.  State is persisted as plain
    JSON so a new shift can reopen the same hall and read back which face or
    window is actually outward.
    """

    def __init__(
        self,
        studio: FontStudio,
        *,
        mode: str,
        width: int = 16,
        height: int = 6,
        store_dir: str | Path | None = None,
        hall_id: str = "hall-1",
    ):
        if mode not in MODES:
            raise ValueError(f"hardware mode must be one of {MODES}")
        self.studio = studio
        self.mode = mode
        self.hall_id = hall_id
        self.panel = EInkPanel(width, height, mode)
        self.applications: dict[str, ExhibitionApplication] = {}
        self.current_application_id: str | None = None
        self.public_lock_id: str | None = None
        self.store_dir = Path(store_dir) if store_dir is not None else None
        if self.store_dir is not None:
            self.store_dir.mkdir(parents=True, exist_ok=True)
            self._load()

    # ----- persistence ----------------------------------------------------

    def _state_path(self) -> Path:
        assert self.store_dir is not None
        return self.store_dir / f"{self.hall_id}.json"

    def _save(self) -> None:
        if self.store_dir is None:
            return
        payload = {
            "hall_id": self.hall_id,
            "mode": self.mode,
            "current_application_id": self.current_application_id,
            "public_lock_id": self.public_lock_id,
            "panel": self.panel.snapshot(),
            "applications": {aid: app.to_dict() for aid, app in self.applications.items()},
        }
        tmp = self._state_path().with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self._state_path())

    def _load(self) -> None:
        path = self._state_path()
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        self.panel = EInkPanel.restore(data["panel"])
        self.applications = {
            aid: ExhibitionApplication.from_dict(item) for aid, item in data["applications"].items()
        }
        self.current_application_id = data["current_application_id"]
        self.public_lock_id = data.get("public_lock_id")

    @classmethod
    def reopen(cls, studio: FontStudio, store_dir: str | Path, hall_id: str = "hall-1") -> "GalleryHall":
        """Reopen a hall from its persisted state via the normal hand-over door."""

        path = Path(store_dir) / f"{hall_id}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        hall = cls(studio, mode=data["mode"], store_dir=store_dir, hall_id=hall_id)
        return hall

    # ----- lock helpers ---------------------------------------------------

    def lock_matrix(self, lock_id: str, region_name: str) -> list[list[int]]:
        """Crop a sealed FontStudio lock to one panel region."""

        canvas = self.studio.read_canvas(lock_id)
        return self.panel.regions[region_name].crop(canvas.matrix)

    def mount_initial_public(self, lock_id: str) -> None:
        """Install the first verified public page before the hall opens."""

        canvas = self.studio.read_canvas(lock_id)
        if canvas.width != self.panel.width or canvas.height != self.panel.height:
            raise GalleryError("initial public lock does not match the panel geometry")
        self.panel.front = _clone(canvas.matrix)
        if self.mode == FLIP:
            self.panel.back = _clone(canvas.matrix)
            self.panel.facing = "front"
        else:
            self.panel.windows = {LEFT: "open", RIGHT: "open"}
        self.public_lock_id = lock_id
        self._save()

    # ----- applications ---------------------------------------------------

    def file_application(
        self,
        application_id: str,
        plans: dict[str, RegionPlan],
        *,
        mandate: str = "standard",
    ) -> ExhibitionApplication:
        app = ExhibitionApplication(application_id, mode=self.mode, plans=plans, mandate=mandate)
        self.applications[application_id] = app
        self.current_application_id = application_id
        self._save()
        return app

    def _current(self) -> ExhibitionApplication:
        if self.current_application_id is None or self.current_application_id not in self.applications:
            raise GalleryError("no change-over application has been filed")
        return self.applications[self.current_application_id]

    # ----- verification ---------------------------------------------------

    def _check_residue(
        self,
        region_name: str,
        landed: list[list[int]],
        final_matrix: list[list[int]],
        allowed: set[tuple[int, int]],
        region: Region,
    ) -> None:
        """Every cell must either match the final lock or be allowed residue.

        An allowed residue cell may keep any previous-round ink (including ink
        the new public page no longer wants); any other cell that differs means
        an unverified private mark, such as an uncleaned extra glyph, and the
        door stays shut.
        """

        for ly in range(region.height):
            for lx in range(region.width):
                panel_cell = (region.x + lx, region.y + ly)
                if landed[ly][lx] == final_matrix[ly][lx] or panel_cell in allowed:
                    continue
                raise GateSealedError(
                    f"region {region_name!r} carries ink at {panel_cell} that is not on the "
                    f"final public lock and is not an allowed residue cell"
                )

    def verify_region(
        self,
        application_id: str,
        region_name: str,
        receipt: RefreshReceipt,
    ) -> dict[str, Any]:
        """Match a refresh receipt to the real screen and admit it as evidence.

        The gate independently re-reads the panel rather than trusting the
        receipt, so a late receipt from a previous round, a failed write, or an
        unverified extra cell (e.g. a private ``c``) all keep the door shut.
        """

        app = self.applications.get(application_id)
        if app is None:
            raise GalleryError(f"unknown application {application_id!r}")
        plan = app.plans[region_name]
        region = self.panel.regions[region_name]

        if receipt.write_failed:
            raise WriteFailedError(
                f"the round-{receipt.round_no} write of {region_name!r} failed; old ink is retained"
            )
        if receipt.round_no != self.panel.round_no:
            raise StaleReceiptError(
                f"receipt is from round {receipt.round_no} but the screen is on round {self.panel.round_no}"
            )
        if not receipt.matches(self.panel, region_name):
            raise StaleReceiptError(
                f"receipt {receipt.receipt_id} does not match the ink currently on {region_name!r}"
            )

        final_matrix = self.lock_matrix(plan.final_lock_id, region_name)
        self._check_residue(
            region_name,
            self.panel.region_matrix(region_name, frame=self._private_frame()),
            final_matrix,
            set(plan.residue_cells),
            region,
        )

        plan.verified = True
        plan.verified_round = self.panel.round_no
        plan.receipt_id = receipt.receipt_id
        self._save()
        return {
            "verified": True,
            "application_id": application_id,
            "region": region_name,
            "round_no": self.panel.round_no,
            "receipt_id": receipt.receipt_id,
        }

    def _private_frame(self) -> str:
        return "back" if self.mode == FLIP else "front"

    # ----- hand-over ------------------------------------------------------

    def open_for(self, application_id: str) -> dict[str, Any]:
        """Perform the physical hand-over the installed apparatus supports.

        The door only opens when the accepted evidence covers every cell a
        visitor will be able to see in the new open slot.
        """

        app = self.applications.get(application_id)
        if app is None:
            raise GalleryError(f"unknown application {application_id!r}")

        if self.mode == FLIP:
            return self._flip_handover(app)
        return self._cover_handover(app)

    def _flip_handover(self, app: ExhibitionApplication) -> dict[str, Any]:
        # The whole plate turns at once, so both regions must be verified:
        # after the flip there is no mask to hide an unverified back region.
        for name in REGIONS:
            if not app.plans[name].verified:
                raise GateSealedError(
                    f"cannot flip: region {name!r} is not verified and would be public immediately"
                )
        for name in REGIONS:
            plan = app.plans[name]
            region = self.panel.regions[name]
            on_back = self.panel.region_matrix(name, frame="back")
            final = self.lock_matrix(plan.final_lock_id, name)
            # Allowed residue may stay visible; anything else must equal the
            # final public lock, since the whole back sheet becomes public.
            self._check_residue(name, on_back, final, set(plan.residue_cells), region)
        self.panel.end_round()
        facing = self.panel.flip()
        app.status = "open"
        self._save()
        return {
            "opened": True,
            "apparatus": FLIP,
            "facing": facing,
            "visible_regions": [LEFT, RIGHT],
            "view": self.panel.visible_view(),
        }

    def _cover_handover(self, app: ExhibitionApplication) -> dict[str, Any]:
        self.panel.cover_all()
        # A standard change-over only opens when both regions are verified,
        # even though the apparatus could in principle unveil one window early.
        if app.mandate == "standard":
            for name in REGIONS:
                if not app.plans[name].verified:
                    raise GateSealedError(
                        f"standard change-over cannot open: region {name!r} is not verified"
                    )
        opened: list[str] = []
        for name in REGIONS:
            plan = app.plans[name]
            if not plan.verified:
                # A still-masked region may stay private; its window stays shut.
                continue
            region = self.panel.regions[name]
            on_front = self.panel.region_matrix(name, frame="front")
            final = self.lock_matrix(plan.final_lock_id, name)
            self._check_residue(name, on_front, final, set(plan.residue_cells), region)
            self.panel.unveil_window(name)
            opened.append(name)
        if not opened:
            raise GateSealedError("no region is verified; the door opens nothing")
        self.panel.end_round()
        app.status = "open"
        self._save()
        return {
            "opened": True,
            "apparatus": COVER,
            "unveiled_windows": opened,
            "windows": dict(self.panel.windows),
            "view": self.panel.visible_view(),
        }

    def close_hall(self, application_id: str) -> dict[str, Any]:
        """The standard change-over may close the hall between open slots."""

        app = self.applications.get(application_id)
        if app is None:
            raise GalleryError(f"unknown application {application_id!r}")
        if self.mode == COVER:
            self.panel.cover_all()
        app.status = "closed"
        self._save()
        return {"closed": True, "application_id": application_id, "view": self.panel.visible_view()}

    # ----- read-back for the next shift -----------------------------------

    def outward_state(self) -> dict[str, Any]:
        """Read back which face/window is actually outward after a reopen."""

        return {
            "hall_id": self.hall_id,
            "mode": self.mode,
            "round_no": self.panel.round_no,
            "refreshing": self.panel.refreshing,
            "active_frame": self.panel.active_frame(),
            "facing": self.panel.facing,
            "windows": dict(self.panel.windows),
            "visible_view": self.panel.visible_view(),
            "visible_matrix": self.panel.visible_matrix(),
            "current_application_id": self.current_application_id,
            "applications": {
                aid: {
                    "status": app.status,
                    "mandate": app.mandate,
                    "verified": {name: plan.verified for name, plan in app.plans.items()},
                }
                for aid, app in self.applications.items()
            },
        }

    def public_evidence(self, application_id: str) -> dict[str, Any]:
        """The evidence bundle the door accepted, covering every visible cell."""

        app = self.applications.get(application_id)
        if app is None:
            raise GalleryError(f"unknown application {application_id!r}")
        view = self.panel.visible_view()
        bundle: dict[str, Any] = {}
        for name, state in view.items():
            if state != VISIBLE:
                bundle[name] = {"visible": False, "state": state}
                continue
            plan = app.plans[name]
            bundle[name] = {
                "visible": True,
                "state": state,
                "final_lock_id": plan.final_lock_id,
                "receipt_id": plan.receipt_id,
                "verified_round": plan.verified_round,
                "matrix": self.panel.region_matrix(name, frame=self.panel.active_frame()),
            }
        return bundle
