"""Typed errors that cross port boundaries (port revision v0.2, ADR-0005).

Implementations may raise subclasses with more detail; callers catch these base types so that a
replacement implementation never changes error handling upstream.
"""

from __future__ import annotations

from wsp_core.redact import redact_url_secrets


class FetchError(Exception):
    """A download or metadata request failed and left no verified file behind (``Fetcher`` port).

    Its text never holds a secret: the value of a secret-named query parameter (``api_key=``, a
    token, a signature) in any string argument is masked here, once, for every subclass and every
    raise site (:func:`wsp_core.redact.redact_url_secrets`; the api.data.gov key was printed by 2,884
    log lines, trawl 2026-11-10). Attributes such as ``url`` keep the real value."""

    def __init__(self, *args: object) -> None:
        super().__init__(*(redact_url_secrets(a) if isinstance(a, str) else a for a in args))


class RobotsDisallowedError(FetchError):
    """The host's robots.txt does not allow this URL for us; never retried."""


class RobotsUnreachableError(RobotsDisallowedError):
    """The host's robots.txt could not be read (a 5xx, a 429, a timeout, a refused connection), so
    RFC 9309 2.3.1.3 disallows everything until it is read again, minutes later. A transient refusal:
    a scheduler retries it with backoff, never holds it as permanent (2026-11-05 deep dive: since
    2026-11-04 one robots.txt blip held a job a whole day). A subclass, so a caller that only asks
    "may I fetch this?" still catches it as :class:`RobotsDisallowedError`."""


class RedirectRefusedError(FetchError):
    """A redirect leads somewhere the caller's guard (:func:`wsp_core.redirects.redirect_guard`)
    refuses: another origin, or a host whose robots.txt disallows us. Raised before the redirect is
    followed, so nothing of the target is downloaded; not retried."""


class NotFoundError(FetchError):
    """Upstream answered 404 / 410: the resource does not exist (not a transient failure)."""

    def __init__(self, url: str, detail: str = "") -> None:
        super().__init__(f"not found: {url}" + (f" ({detail})" if detail else ""))
        self.url = url


class OwnerActionRequiredError(FetchError):
    """Only the owner can unblock this (a checksum to save from the daily manual page, a file to
    fetch by hand): retrying within minutes or hours learns nothing (2026-11-04 trawl, pattern 5).

    ``cause`` names the condition, one name for every source it holds up (``kiwix-checksum``): the
    orchestrator keeps one alert ``owner-action:<cause>`` listing them, not an alert, a dead-job
    report and a traceback for each, each day (254 of each a day on 2026-11-28, one cause).
    ``standing`` says in a sentence what the condition is and what ends it, for that alert."""

    def __init__(self, *args: object, cause: str = "owner-action", standing: str = "") -> None:
        super().__init__(*args)
        self.cause = cause
        self.standing = standing


class ChecksumMismatchError(FetchError):
    """Downloaded bytes do not match an upstream digest (PLAN §8.1). Nothing was renamed into place."""

    def __init__(self, url: str, algorithm: str, expected: str, actual: str) -> None:
        super().__init__(f"{algorithm} mismatch for {url}: expected {expected}, got {actual}")
        self.url = url
        self.algorithm = algorithm
        self.expected = expected
        self.actual = actual


class InvalidCursorError(ValueError):
    """A change-feed cursor this feed did not issue (foreign, malformed, or ahead of the feed)."""


class TranslationUnavailableError(Exception):
    """Machine translation cannot run now (ADR-0013): ``retry_after`` seconds when it may (the server
    is starting, the GPU is busy with an index build), None when it cannot at all (not installed)."""

    def __init__(self, message: str, *, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after
