"""What the client returns. Plain dataclasses; unknown fields from the server are kept in `raw`."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit, urlunsplit


@dataclass(frozen=True)
class Enrolment:
    token: str
    id: int | None
    service_name: str
    monitor_id: int | None
    enrolled_at: str | None


@dataclass(frozen=True)
class ServerConfig:
    """GET /api/hal/my-config: the service-wide settings and the lifecycle state the admin chose."""

    service_name: str
    config: dict[str, str]
    #: "running" or "stopped". The server does not enforce it: a stopped add-on should just do no camera work.
    desired_state: str = "running"
    #: Changes when the admin presses Restart.
    restart_requested_at: str | None = None

    @property
    def running(self) -> bool:
        return self.desired_state != "stopped"


@dataclass(frozen=True)
class StreamConfig:
    """GET /api/hal/stream-config: how to read one camera. The URLs point at the server's go2rtc, never at the camera."""

    monitor_id: int
    name: str = ""
    enabled: bool = True
    width: int = 0
    height: int = 0
    fps: float = 0
    rtsp_url: str = ""
    sub_rtsp_url: str = ""
    go2rtc_stream: str = ""
    tags: list[str] = field(default_factory=list)
    site: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def rtsp_urls(self, host: str = "", prefer_sub: bool = True) -> list[str]:
        """Candidate RTSP URLs, best first: the low-resolution "<stream>_sub" sibling, then the main stream.
        `host` replaces the host (an add-on beside the server may read it on 127.0.0.1)."""
        base = self.sub_rtsp_url or self.rtsp_url
        if not base:
            return []
        parts = urlsplit(base)
        if host:
            parts = parts._replace(netloc=host if ":" in host else f"{host}:{parts.port or 8554}")
        name = parts.path.lstrip("/")
        urls = []
        if prefer_sub and name and not name.endswith("_sub"):
            urls.append(urlunsplit(parts._replace(path=f"/{name}_sub")))
        urls.append(urlunsplit(parts))
        return urls

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "StreamConfig":
        return cls(
            monitor_id=int(d.get("monitor_id") or 0), name=str(d.get("name") or ""), enabled=bool(d.get("enabled", True)),
            width=int(d.get("width") or 0), height=int(d.get("height") or 0), fps=float(d.get("fps") or 0),
            rtsp_url=str(d.get("rtsp_url") or ""), sub_rtsp_url=str(d.get("sub_rtsp_url") or ""),
            go2rtc_stream=str(d.get("go2rtc_stream") or ""), tags=list(d.get("tags") or []),
            site=str(d.get("site") or ""), raw=d,
        )


@dataclass(frozen=True)
class PostedEvent:
    ok: bool
    detection_id: int | None = None


@dataclass(frozen=True)
class Event:
    """Something the add-on should react to. `type` is a manifest event name such as addon.assignment_changed."""

    type: str
    data: dict[str, Any]
    at: str = ""
