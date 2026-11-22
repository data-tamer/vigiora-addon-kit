"""Settings of a client, read from the environment.

Today's Vigiora Server installs runners with these variables: VIGIORA_URL, HAL_ENROLL_KEY_FILE (a file holding the
enrolment key) and RTSP_HOST. The kit reads those exactly, and reads the VIGIORA_ADDON_* names first when they are set.
"""
from __future__ import annotations

import os
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Mapping

#: setting -> environment names, first match wins. The first name is the preferred one for new add-ons.
ENV_NAMES: dict[str, tuple[str, ...]] = {
    "url": ("VIGIORA_ADDON_URL", "VIGIORA_URL"),
    "enroll_key": ("VIGIORA_ADDON_ENROLL_KEY", "HAL_ENROLL_KEY"),
    "enroll_key_file": ("VIGIORA_ADDON_ENROLL_KEY_FILE", "HAL_ENROLL_KEY_FILE"),
    "token": ("VIGIORA_ADDON_TOKEN", "HAL_TOKEN"),
    "service_name": ("VIGIORA_ADDON_SERVICE_NAME", "HAL_SERVICE_NAME"),
    "data_dir": ("VIGIORA_ADDON_DATA_DIR", "HAL_DATA_DIR"),
    "hostname": ("VIGIORA_ADDON_HOSTNAME", "HAL_HOSTNAME"),
    "monitor_id": ("VIGIORA_ADDON_MONITOR_ID", "HAL_MONITOR_ID"),
    "verify_tls": ("VIGIORA_ADDON_VERIFY_TLS", "VERIFY_TLS"),
    "rtsp_host": ("VIGIORA_ADDON_RTSP_HOST", "RTSP_HOST"),
    "poll_sec": ("VIGIORA_ADDON_POLL_SEC", "ASSIGNMENT_REFRESH_SEC"),
}
DEFAULT_URL = "http://127.0.0.1:8080"


def _first(env: Mapping[str, str], setting: str) -> str:
    for name in ENV_NAMES[setting]:
        v = env.get(name, "")
        if v != "":
            return v
    return ""


def _flag(v: str, default: bool) -> bool:
    if v == "":
        return default
    return v.strip().lower() not in ("0", "false", "no", "off")


def _float(v: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float(v)))
    except ValueError:
        return default


def default_data_dir() -> str:
    """/data in a container (the volume Vigiora mounts), else a folder next to where the add-on runs."""
    d = Path("/data")
    return str(d) if d.is_dir() and os.access(d, os.W_OK) else str(Path.cwd() / ".vigiora-addon-data")


@dataclass
class Settings:
    service_name: str
    url: str = DEFAULT_URL
    enroll_key: str = ""
    token: str = ""
    data_dir: str = field(default_factory=default_data_dir)
    hostname: str = field(default_factory=socket.gethostname)
    monitor_id: int | None = None
    verify_tls: bool = True
    rtsp_host: str = ""
    poll_sec: float = 30.0

    @classmethod
    def from_env(cls, service_name: str = "", env: Mapping[str, str] | None = None) -> "Settings":
        """`service_name` is the default; VIGIORA_ADDON_SERVICE_NAME (or HAL_SERVICE_NAME) overrides it."""
        e = os.environ if env is None else env
        key = _first(e, "enroll_key")
        key_file = _first(e, "enroll_key_file")
        if not key and key_file:
            try:
                key = Path(key_file).read_text(encoding="utf-8").strip()
            except OSError:
                key = ""
        try:
            monitor = int(_first(e, "monitor_id") or 0) or None
        except ValueError:
            monitor = None
        return cls(
            service_name=_first(e, "service_name") or service_name,
            url=(_first(e, "url") or DEFAULT_URL).rstrip("/"),
            enroll_key=key,
            token=_first(e, "token"),
            data_dir=_first(e, "data_dir") or default_data_dir(),
            hostname=_first(e, "hostname") or socket.gethostname(),
            monitor_id=monitor,
            verify_tls=_flag(_first(e, "verify_tls"), True),
            rtsp_host=_first(e, "rtsp_host"),
            poll_sec=_float(_first(e, "poll_sec"), 30.0, 0.05, 3600.0),
        )
