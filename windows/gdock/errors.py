"""Failures the engine reacts to differently."""


class GdockError(Exception):
    """Anything we can explain to the caller."""

    code = "error"


class BadRequest(GdockError):
    code = "bad_request"


class WindowUnavailable(GdockError):
    """No usable Gemini window right now (not installed, closed, page not loading)."""

    code = "window_unavailable"


class WindowStuck(WindowUnavailable):
    """The window is there but does not do what it is told. Loading its page anew may help."""


class WindowBusy(WindowUnavailable):
    """Another task is using the window. Nothing is wrong with it."""


class UserBusy(GdockError):
    """The person is using that window; try again later instead of getting in the way."""

    code = "user_busy"


class ScreenLocked(GdockError):
    """The computer is locked, so no page is painted. That is nobody's fault and ends by itself."""

    code = "screen_locked"


class NeedsHuman(GdockError):
    """Only the person can clear this: sign-in, consent, confirmation card, wrong account."""

    code = "needs_human"


class AccountBlocked(NeedsHuman):
    """As above, and it stops every task on this account: not signed in, or a dialog in the way."""


class AccountChanged(GdockError):
    """The account that was chosen for a task may not be used any more: someone else signed in, or it was switched off."""


class NoModel(AccountBlocked):
    """None of the required models can be chosen on this account."""

    def __init__(self, text: str, locked: list[str] | None = None):
        super().__init__(text)
        self.locked = locked or []


class NoTaskMode(AccountBlocked):
    """The account works, but only for mode=chat."""


class UnsupportedLayout(GdockError):
    """This account is served a page we cannot type into."""

    code = "unsupported_layout"


class SendUncertain(GdockError):
    """Send was pressed but not confirmed. The caller must look for the message before sending again."""

    code = "send_uncertain"


class NoAnswer(GdockError):
    """Gemini has the message and does nothing with it: the page hangs, or all it says is that something went wrong."""

    code = "no_answer"


class LeaseLost(GdockError):
    """Another worker took this task over."""

    code = "lease_lost"
