"""Vigiora Add-on Kit. See README.md for what is stable."""
from .client import Client, RetryPolicy
from .config import ENV_NAMES, Settings
from .errors import AddonError, Forbidden, NotEnrolled, NotFound, Transient, Unauthorized
from .models import Enrolment, Event, PostedEvent, ServerConfig, StreamConfig

__version__ = "0.1.0"
__all__ = [
    "AddonError", "Client", "ENV_NAMES", "Enrolment", "Event", "Forbidden", "NotEnrolled", "NotFound", "PostedEvent",
    "RetryPolicy", "ServerConfig", "Settings", "StreamConfig", "Transient", "Unauthorized", "__version__",
]
