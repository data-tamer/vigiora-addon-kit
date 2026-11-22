"""Errors the client raises. All derive from AddonError."""
from __future__ import annotations


class AddonError(Exception):
    """The server answered with an error, or could not be reached. `status` is 0 when there was no answer."""

    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}" if status else message)
        self.status = status
        self.message = message


class Unauthorized(AddonError):
    """401: the token is unknown or revoked, or the enrolment key is wrong. Do not retry in a loop."""


class NotFound(AddonError):
    """404: the endpoint or the thing asked for does not exist (an older server, or an unknown camera)."""


class Forbidden(AddonError):
    """403: the token is not assigned to this camera."""


class Transient(AddonError):
    """Worth retrying: no connection, a timeout, 429 or a 5xx. Raised only after the retries ran out."""


class NotEnrolled(AddonError):
    """There is no token and no enrolment key to get one with."""

    def __init__(self, message: str = "no stored token and no enrolment key (VIGIORA_ADDON_ENROLL_KEY or VIGIORA_ADDON_ENROLL_KEY_FILE)"):
        super().__init__(0, message)
