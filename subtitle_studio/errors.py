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


# ---------- screening / ticketing errors ----------


class ScreeningError(StudioError):
    """Base class for screening-desk (provisioning) errors."""


class ProgramNotPlayable(ScreeningError):
    """A program proof is not legal for a ticket.

    Typically a required-whole glyph was substituted, or a substitution
    happened at a position the commission did not explicitly permit.
    """

    def __init__(self, program_id: str, violations: list[dict[str, object]]):
        self.program_id = program_id
        self.violations = violations
        super().__init__(
            f"program {program_id} is not playable as a legal ticket: {violations}"
        )


class SlotUnavailable(ScreeningError):
    """A venue slot does not exist, is cancelled, or is held by another ticket."""

    def __init__(self, venue_id: str, slot_id: str, reason: str):
        self.venue_id = venue_id
        self.slot_id = slot_id
        self.reason = reason
        super().__init__(f"slot {venue_id}/{slot_id} unavailable: {reason}")


class TicketStateError(ScreeningError):
    """An operation is not legal for the ticket's current state."""

    def __init__(self, ticket_id: str, state: str, operation: str, detail: str = ""):
        self.ticket_id = ticket_id
        self.state = state
        self.operation = operation
        message = f"ticket {ticket_id} in state {state!r} cannot {operation}"
        if detail:
            message += f": {detail}"
        super().__init__(message)


class VenueOffline(ScreeningError):
    """An online-reserve ticket cannot start while its venue is disconnected.

    The show must wait; it may not self-start from an earlier application.
    """

    def __init__(self, ticket_id: str, venue_id: str):
        self.ticket_id = ticket_id
        self.venue_id = venue_id
        super().__init__(
            f"ticket {ticket_id}: venue {venue_id} is offline; an online-reserve "
            f"show must wait for the on-duty desk and may not self-start"
        )


class EntitlementConflict(ScreeningError):
    """A one-shot entitlement is already occupied by another venue or ticket."""

    def __init__(self, ticket_id: str, occupant_venue_id: str, start_id: str | None = None):
        self.ticket_id = ticket_id
        self.occupant_venue_id = occupant_venue_id
        self.start_id = start_id
        super().__init__(
            f"ticket {ticket_id}: one-shot entitlement already occupied by venue "
            f"{occupant_venue_id}"
            + (f" (start {start_id})" if start_id else "")
        )
