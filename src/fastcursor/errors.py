"""Every error the app raises on purpose. The message is shown to the user as it is."""


class FastcursorError(Exception):
    """Base class."""


class Stopped(FastcursorError):
    """The user pressed Stop, or the app is closing."""


class Declined(FastcursorError):
    """The user answered No to a confirmation."""


class TargetNotFound(FastcursorError):
    """The step's target is not on the screen."""


class ActionFailed(FastcursorError):
    """The target exists, but the action did not work."""


class NotAnswering(ActionFailed):
    """A program is busy right now. The same try can work a moment later."""


class Blocked(FastcursorError):
    """A safety rule forbids the action. Never retried, never sent to Claude."""


class ProtectedApp(Blocked):
    """A protected game or launcher is running or in front."""


class NeedsHigherRights(Blocked):
    """The window belongs to a program with higher rights than this app."""


class RouteError(FastcursorError):
    """A route file is not valid."""


class ClaudeUnavailable(FastcursorError):
    """Claude cannot be called: no login, no CLI, or no connection."""


class ApiKeyPresent(ClaudeUnavailable):
    """An API key or another paid credential is set, so Claude must not be called."""


class LimitReached(ClaudeUnavailable):
    """The plan limit is reached, or the next call could be paid usage."""

    def __init__(self, message: str, resets_at: float | None = None):
        super().__init__(message)
        self.resets_at = resets_at
