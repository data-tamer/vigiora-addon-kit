"""Vigiora Add-on Kit. See README.md for what is stable."""
from .client import Client, RetryPolicy
from .config import ENV_NAMES, Settings
from .errors import (AddonError, BatteryLow, Forbidden, NotAllowed, NotARobot, NotEnrolled, NotFound, RateLimited, RobotBusy,
                     RobotOffline, RobotUnsupported, Transient, Unauthorized)
from .models import Enrolment, Event, PostedEvent, ServerConfig, StreamConfig
from .robot import Robot, RobotJob, RobotState, RobotWatcher

__version__ = "0.3.0"
__all__ = [
    "AddonError", "BatteryLow", "Client", "NotARobot", "NotAllowed", "RateLimited", "Robot", "RobotBusy", "RobotJob",
    "RobotOffline", "RobotState", "RobotUnsupported", "RobotWatcher", "ENV_NAMES", "Enrolment", "Event", "Forbidden", "NotEnrolled", "NotFound", "PostedEvent",
    "RetryPolicy", "ServerConfig", "Settings", "StreamConfig", "Transient", "Unauthorized", "__version__",
]
