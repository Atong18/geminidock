"""Failures the engine reacts to differently."""


class GdockError(Exception):
    """Anything we can explain to the caller."""

    code = "error"


class BadRequest(GdockError):
    code = "bad_request"


class WindowUnavailable(GdockError):
    """No usable Gemini window right now (not installed, closed, page not loading)."""

    code = "window_unavailable"


class UserBusy(GdockError):
    """The person is using that window; try again later instead of getting in the way."""

    code = "user_busy"


class NeedsHuman(GdockError):
    """Only the person can clear this: sign-in, consent, confirmation card, wrong account."""

    code = "needs_human"


class UnsupportedLayout(GdockError):
    """This account is served a page we cannot type into."""

    code = "unsupported_layout"


class SendUncertain(GdockError):
    """Send was pressed but not confirmed. The caller must look for the message before sending again."""

    code = "send_uncertain"


class LeaseLost(GdockError):
    """Another worker took this task over."""

    code = "lease_lost"
