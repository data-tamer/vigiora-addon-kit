"""Errors the client raises. All derive from AddonError."""
from __future__ import annotations


class AddonError(Exception):
    """The server answered with an error, or could not be reached. `status` is 0 when there was no answer."""

    def __init__(self, status: int, message: str, code: str = "", details: dict | None = None):
        super().__init__(f"{status}: {message}" if status else message)
        self.status = status
        self.message = message
        #: The v1 error code (/api/v1 routes), such as "robot_busy". Empty for the /api/hal routes.
        self.code = code
        self.details: dict = details or {}


class Unauthorized(AddonError):
    """401: the token is unknown or revoked, or the enrolment key is wrong. Do not retry in a loop."""


class NotFound(AddonError):
    """404: the endpoint or the thing asked for does not exist (an older server, or an unknown camera)."""


class Forbidden(AddonError):
    """403: the token is not assigned to this camera."""


class Transient(AddonError):
    """Worth retrying: no connection, a timeout, 429 or a 5xx. Raised only after the retries ran out."""


class RateLimited(Transient):
    """429: too many commands (about 5 moves a second, 1 Bluetooth scan a minute per add-on). `retry_after` seconds."""

    @property
    def retry_after(self) -> float:
        try:
            return float(self.details.get("retry_after") or 1)
        except (TypeError, ValueError):
            return 1.0


class NotAllowed(Forbidden):
    """403 not_allowed: the manifest lacks robot:control, the robot is not assigned to the add-on, or the owner
    turned the add-on's robot access off."""


class RobotBusy(AddonError):
    """409 robot_busy: the robot is on a route, patrolling or in a Bluetooth job (`details["job_id"]`)."""


class RobotOffline(AddonError):
    """423 robot_offline: Vigiora cannot reach the robot (switched off, or away in a Bluetooth job)."""


class RobotUnsupported(AddonError):
    """409: the robot's firmware lacks the feature (robot_unsupported, ble_unsupported, light_unsupported)."""


class BatteryLow(AddonError):
    """409 battery_low: charge the robot first (Bluetooth jobs need a good battery)."""


class NotARobot(AddonError):
    """409 not_a_robot: the camera is not a Vigiora Robot."""


#: v1 error code -> exception class.
CODE_ERRORS: dict[str, type[AddonError]] = {
    "not_allowed": NotAllowed, "robot_busy": RobotBusy, "robot_offline": RobotOffline,
    "robot_unsupported": RobotUnsupported, "ble_unsupported": RobotUnsupported, "light_unsupported": RobotUnsupported,
    "battery_low": BatteryLow, "not_a_robot": NotARobot,
}


class NotEnrolled(AddonError):
    """There is no token and no enrolment key to get one with."""

    def __init__(self, message: str = "no stored token and no enrolment key (VIGIORA_ADDON_ENROLL_KEY or VIGIORA_ADDON_ENROLL_KEY_FILE)"):
        super().__init__(0, message)
