class StudioError(Exception):
    """Base class for expected studio errors."""


class PackageFormatError(StudioError):
    """A declarative package is not valid JSON or does not match the schema."""


class PackageQuotaError(StudioError):
    """The package exceeds the fixed import memory/shape quota."""


class UnknownPrimitiveError(PackageFormatError):
    """A reference points outside the package or to a missing primitive."""


class StaleAdmissionError(StudioError):
    """An admission token does not refer to the currently imported revision."""

    def __init__(self, admission_id: str, package_id: str, current_hash: str | None):
        self.admission_id = admission_id
        self.package_id = package_id
        self.current_hash = current_hash
        super().__init__(
            f"admission {admission_id} for {package_id} is not current "
            f"(current revision: {current_hash or 'none'})"
        )


class GlyphRenderError(StudioError):
    """Base class for failures that must discard an incomplete glyph."""


class BudgetExceeded(GlyphRenderError):
    def __init__(self, budget_name: str, limit: int, used: int):
        self.budget_name = budget_name
        self.limit = limit
        self.used = used
        super().__init__(f"{budget_name} budget exceeded: {used} > {limit}")


class CanvasOverflow(GlyphRenderError):
    def __init__(self, x: int, y: int, width: int, height: int):
        self.x = x
        self.y = y
        self.width = width
        self.height = height
        super().__init__(
            f"square reaches ({x}, {y}) outside {width}x{height} virtual canvas"
        )


class CycleDetected(GlyphRenderError):
    def __init__(self, primitive_id: str, chain: tuple[str, ...] = ()):
        self.primitive_id = primitive_id
        self.chain = chain
        super().__init__(f"cyclic primitive reference at {primitive_id}: {' -> '.join(chain)}")


class LayoutOverflow(StudioError):
    """The locked profile has no feasible canvas area for the text."""


# ---------- plate / archive / verification subsystem ----------


class ArchiveError(StudioError):
    """Base class for archive intake and enrollment errors."""


class WrongPlateError(ArchiveError):
    """A delivery receipt is bound to a different plate credential/version.

    Equal final pixels are not enough: two revisions can print the same
    matrix yet are different plate orders.
    """

    def __init__(self, order_id: str, delivery_id: str, expected: str, actual: str):
        self.order_id = order_id
        self.delivery_id = delivery_id
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"delivery {delivery_id} is bound to credential {actual}, "
            f"but order {order_id} expects {expected} (wrong plate/version)"
        )


class UnqualifiedPressError(ArchiveError):
    """The press is not qualified for the intake shift or its machine changed."""


class ExpiredCredentialError(ArchiveError):
    """An expired credential may still verify history but not enroll a new print."""


class DeliveryMismatchError(ArchiveError):
    """The delivered actual canvas does not match the plate credential."""


class ReopenNotAvailableError(StudioError):
    """The verifier may no longer lawfully reopen the private region."""


class DisclosureError(StudioError):
    """An attestation tried to expose a cell outside its disclosure class."""


class AttestationError(StudioError):
    """An attestation failed signature or scope verification."""
