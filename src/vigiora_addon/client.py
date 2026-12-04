"""The add-on client. Standard library only.

It speaks the protocol Vigiora Server 1.7.0 has today (the "HAL enrol protocol", paths under /api/hal/).
Add-on code should not depend on those paths: use the methods here, which will keep working when the server
gains a dedicated add-on API.
"""
from __future__ import annotations

import json
import logging
import os
import random
import signal
import socket
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator, Mapping

from .config import Settings
from .errors import CODE_ERRORS, AddonError, Forbidden, NotEnrolled, NotFound, RateLimited, Transient, Unauthorized
from .events import make_event_source
from .models import Enrolment, Event, PostedEvent, ServerConfig, StreamConfig
from .robot import Robot, RobotWatcher

log = logging.getLogger("vigiora_addon")
USER_AGENT = "vigiora-addon-kit/0.3"


@dataclass
class RetryPolicy:
    """Calls are retried on no connection, timeouts, 429 and 5xx, with exponential backoff and jitter."""

    attempts: int = 5
    base_sec: float = 1.0
    cap_sec: float = 30.0
    jitter: float = 0.25

    def delay(self, attempt: int) -> float:
        d = min(self.cap_sec, self.base_sec * (2 ** attempt))
        return d * (1 + random.uniform(-self.jitter, self.jitter))


class Client:
    """Enrol once, keep the token, read what the server assigned, post results.

    >>> client = Client.from_env("my-addon")
    >>> client.ensure_enrolled()
    >>> for camera_id in client.assignments():
    ...     client.post_event("hello", monitor_id=camera_id, payload={"n": 1})
    """

    def __init__(self, settings: Settings, *, retry: RetryPolicy | None = None, timeout: float = 15.0):
        self.settings = settings
        self.retry = retry or RetryPolicy()
        self.timeout = timeout
        self.token: str | None = settings.token or None
        self.token_id: int | None = None
        self.stopping = threading.Event()
        self._started = time.monotonic()
        self._progress: dict[str, Any] | None = None   # last start-up progress (sent with every heartbeat)
        self._last_progress_post = 0.0
        self._ssl = None if settings.verify_tls else ssl._create_unverified_context()  # noqa: SLF001 - opt-in for self-signed LAN servers

    @classmethod
    def from_env(cls, service_name: str = "", env: Mapping[str, str] | None = None, **kw: Any) -> "Client":
        """Settings from the environment. See vigiora_addon.config.ENV_NAMES for the names."""
        return cls(Settings.from_env(service_name, env), **kw)

    # ---- lifecycle ------------------------------------------------------

    def stop(self) -> None:
        """Ask everything running on this client (events(), sleep()) to finish."""
        self.stopping.set()

    close = stop

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def sleep(self, seconds: float) -> bool:
        """Sleeps, but wakes at once when stop() is called. True when the client is stopping."""
        return self.stopping.wait(seconds)

    def install_signal_handlers(self) -> None:
        """SIGTERM and SIGINT call stop(), so a container stops cleanly. Call it from the main thread."""
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, lambda *_: self.stop())

    # ---- token ----------------------------------------------------------

    @property
    def token_path(self) -> Path:
        return Path(self.settings.data_dir) / "token.json"

    def _load_token(self) -> bool:
        if self.token:
            return True
        try:
            d = json.loads(self.token_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        tok = d.get("token") if isinstance(d, dict) else None
        if not isinstance(tok, str) or not tok.startswith("hal_"):
            return False
        if d.get("server_url") and d["server_url"] != self.settings.url:
            log.warning("the stored token came from %s, not %s: enrolling again", d["server_url"], self.settings.url)
            return False
        self.token, self.token_id = tok, d.get("id")
        return True

    def _save_token(self, doc: dict[str, Any]) -> None:
        d = Path(self.settings.data_dir)
        d.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".token.")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(doc, f)
            os.replace(tmp, self.token_path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def forget_token(self) -> None:
        """Drops the saved token. Do it after a 401 "Invalid or revoked token", and enrol again only on purpose."""
        self.token = None
        try:
            self.token_path.unlink()
        except OSError:
            pass

    def enroll(self, *, monitor_id: int | None = None) -> Enrolment:
        """POST /api/hal/enroll with the enrolment key. Saves the token to <data dir>/token.json (mode 0600).
        `monitor_id` binds the token to one camera. Raises NotEnrolled when there is no key."""
        key = self.settings.enroll_key
        if not key:
            raise NotEnrolled()
        body: dict[str, Any] = {"enroll_key": key, "service_name": self.settings.service_name, "hostname": self.settings.hostname}
        mid = monitor_id if monitor_id is not None else self.settings.monitor_id
        if mid:
            body["monitor_id"] = int(mid)
        d = self._request("POST", "/api/hal/enroll", body, auth=False)
        tok = d.get("token")
        if not isinstance(tok, str) or not tok.startswith("hal_"):
            raise AddonError(200, "the enrol answer has no token")
        self.token, self.token_id = tok, d.get("id")
        self._save_token({"token": tok, "id": d.get("id"), "service_name": d.get("service_name"),
                          "server_url": self.settings.url, "enrolled_at": d.get("enrolled_at")})
        log.info("enrolled as %s (token id %s)", self.settings.service_name, self.token_id)
        return Enrolment(tok, d.get("id"), str(d.get("service_name") or ""), d.get("monitor_id"), d.get("enrolled_at"))

    def ensure_enrolled(self) -> None:
        """Uses the token from the environment or the data folder; enrols only when there is none."""
        if not self._load_token():
            self.enroll()

    # ---- the protocol ---------------------------------------------------

    def whoami(self) -> dict[str, Any]:
        d = self._request("GET", "/api/hal/whoami")
        if d.get("id"):
            self.token_id = d["id"]
        return d

    def assignments(self) -> list[int]:
        """The cameras an admin assigned to this add-on, ascending."""
        d = self._request("GET", "/api/hal/my-assignments")
        return sorted(int(m) for m in d.get("monitors") or [])

    def config(self) -> ServerConfig:
        """Service-wide settings (all values are strings) and the lifecycle state."""
        d = self._request("GET", "/api/hal/my-config")
        return ServerConfig(
            service_name=str(d.get("service_name") or self.settings.service_name),
            config={str(k): str(v) for k, v in (d.get("config") or {}).items()},
            desired_state=str(d.get("desired_state") or "running"),
            restart_requested_at=d.get("restart_requested_at"),
        )

    def camera_config(self) -> dict[int, dict[str, str]]:
        """Per-camera settings for the assigned cameras. {} on a server older than 1.6.10, which has no such endpoint."""
        try:
            d = self._request("GET", "/api/hal/my-monitor-config")
        except NotFound:
            return {}
        out: dict[int, dict[str, str]] = {}
        for k, v in (d.get("monitors") or {}).items():
            try:
                out[int(k)] = {str(a): str(b) for a, b in (v or {}).items()}
            except ValueError:
                continue
        return out

    def stream_config(self, monitor_id: int) -> StreamConfig:
        """How to read one assigned camera. Forbidden when the token is bound to another camera, NotFound if it is gone."""
        return StreamConfig.from_json(self._request("GET", f"/api/hal/stream-config?monitor_id={int(monitor_id)}"))

    def post_event(self, label: str, *, monitor_id: int | None = None, payload: Any = None,
                   detection: dict[str, Any] | None = None) -> PostedEvent:
        """POST /api/hal/events. The label is cut to 64 characters by the server and listed on the camera's card.

        `detection` (confidence, bbox, track_id, snapshot_jpeg...) is accepted by Vigiora Server 1.7.0 only for its own
        detection services (hal-objects, hal-license-plate, hal-face). From any other add-on it is a 400 error."""
        body: dict[str, Any] = {"label": label}
        if monitor_id is not None:
            body["monitor_id"] = int(monitor_id)
        if payload is not None:
            body["payload"] = payload
        if detection is not None:
            body["detection"] = detection
        d = self._request("POST", "/api/hal/events", body, timeout=30)
        return PostedEvent(bool(d.get("ok", True)), d.get("detection_id"))

    def post_metrics(self, *, extra: Any = None, **fields: float) -> None:
        """POST /api/hal/metrics. Every field is optional: cpu_percent, mem_percent, mem_used_mb, disk_percent,
        disk_used_gb, gpu_percent, gpu_mem_mb, uptime_sec, net_rx_bytes, net_tx_bytes. `extra` is any JSON."""
        body: dict[str, Any] = dict(fields)
        if extra is not None:
            body["extra"] = extra
        self._request("POST", "/api/hal/metrics", body)

    def heartbeat(self, extra: Any = None) -> None:
        """A metrics post with the add-on's uptime: the server shows the add-on as alive. Send one every 10 to 60 s.

        The last start-up progress (progress(), ready(), failed()) goes with it as extra.progress."""
        if self._progress is not None:
            if extra is None:
                extra = {}
            if isinstance(extra, dict):
                extra = {**extra, "progress": self._progress}
        self.post_metrics(uptime_sec=round(time.monotonic() - self._started, 1), extra=extra)

    # ---- start-up progress (shown on the add-on's card, with the time left) ---------------------------------

    def progress(self, stage: str, done: float | None = None, total: float | None = None, unit: str = "bytes",
                 eta_s: float | None = None, detail: str | None = None, *, force: bool = False) -> None:
        """Tell Vigiora what the add-on is doing before it is ready. stage: downloading_model, loading_model,
        warming_up or starting (see vigiora_addon.progress). Posts at most every 3 s unless the stage changes or
        force is set; a post that fails is logged, never raised (progress must not stop the start)."""
        from . import progress as _p
        p = _p.build(stage, done=done, total=total, unit=unit, eta_s=eta_s, detail=detail)
        self._set_progress(p, force=force)

    def ready(self) -> None:
        """The add-on works: the card switches to running."""
        stage = (self._progress or {}).get("stage", "starting")
        self._set_progress({"stage": stage, "ready": True}, force=True)

    def failed(self, message: str) -> None:
        """The start failed: the card shows the message with a Retry button at once."""
        from . import progress as _p
        stage = (self._progress or {}).get("stage", "starting")
        self._set_progress(_p.build(stage, error=message or "failed"), force=True)

    def report_progress(self, p: dict[str, Any]) -> None:
        """For helpers (vigiora_addon.progress.track_folder / download_model): a ready-made progress object."""
        self._set_progress(p)

    def _set_progress(self, p: dict[str, Any], force: bool = False) -> None:
        from .progress import NOT_READY_EVERY_S
        changed = self._progress is None or self._progress.get("stage") != p.get("stage")
        self._progress = p
        now = time.monotonic()
        if not (force or changed or now - self._last_progress_post >= NOT_READY_EVERY_S * 0.9):
            return
        self._last_progress_post = now
        try:
            self.heartbeat()
        except AddonError as e:
            log.warning("progress not posted: %s", e)

    def snapshot(self, monitor_id: int, width: int = 640) -> bytes:
        """One current JPEG frame of an assigned camera (GET /api/hal/frame, Vigiora Server 1.7.4 and later)."""
        return self._request_bytes(f"/api/hal/frame?monitor_id={int(monitor_id)}&width={int(width)}")

    # ---- robots ---------------------------------------------------------

    def robot(self, camera_id: int) -> Robot:
        """A Vigiora Robot assigned to this add-on. Needs `robot:control` in the manifest. See vigiora_addon.robot."""
        return Robot(self, camera_id)

    def robots(self) -> list[int]:
        """The assigned cameras that are Vigiora Robots this add-on may control."""
        from .errors import NotARobot, RobotOffline
        out = []
        for cid in self.assignments():
            try:
                self.robot(cid).state()
            except (NotARobot, NotFound, Forbidden):
                continue
            except RobotOffline:
                pass
            out.append(cid)
        return out

    def watch_robots(self, camera_ids: list[int] | None = None, interval: float = 2.0) -> RobotWatcher:
        """Iterate it for robot.* events (Wi-Fi motion started/ended, online/offline, job finished)."""
        return RobotWatcher(self, self.robots() if camera_ids is None else camera_ids, interval)

    # ---- events ---------------------------------------------------------

    def events(self, *, source: str = "auto", poll_interval: float | None = None, tick: bool = False) -> Iterator[Event]:
        """An iterator of Event objects, until stop() is called.

        Works today by polling assignments and settings and comparing: it yields addon.assignment_changed and
        addon.config_updated (each once at the start with data["initial"] true, then on every change).
        `tick=True` also yields Event("addon.tick") after each poll, a kit-local event for add-ons that act on a timer.
        `source="stream"` is planned (a server-sent stream) and raises NotImplementedError today; "auto" picks the
        best source the server offers, which is polling now."""
        return iter(make_event_source(self, source, poll_interval or self.settings.poll_sec, tick))

    # ---- http -----------------------------------------------------------

    def _once(self, method: str, path: str, body: Any, auth: bool, timeout: float, raw_ok: bool = False) -> tuple[int, Any]:
        headers = {"User-Agent": USER_AGENT, "Accept": "image/jpeg, application/json" if raw_ok else "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if auth:
            if not self.token:
                raise NotEnrolled("no token: call ensure_enrolled() first")
            headers["Authorization"] = f"Bearer {self.token}"
        req = urllib.request.Request(self.settings.url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl) as r:  # noqa: S310 - http(s) URL from settings
                status, raw = r.status, r.read()
                if raw_ok and status < 400 and not (r.headers.get("Content-Type") or "").startswith("application/json"):
                    return status, raw
        except urllib.error.HTTPError as e:
            status, raw = e.code, e.read()
        except (urllib.error.URLError, socket.timeout, ConnectionError, ssl.SSLError, OSError) as e:
            raise Transient(0, f"cannot reach {self.settings.url}: {getattr(e, 'reason', e)}") from e
        try:
            return status, json.loads(raw) if raw else {}
        except ValueError:
            return status, {"error": raw[:200].decode("utf-8", "replace")}

    def _request_bytes(self, path: str, timeout: float | None = None) -> bytes:
        d = self._request("GET", path, timeout=timeout, raw_ok=True)
        if not isinstance(d, (bytes, bytearray)):
            raise AddonError(200, "the answer is not an image")
        return bytes(d)

    @staticmethod
    def _error(status: int, d: Any) -> AddonError:
        """Builds the exception for an error answer: the /api/hal form {"error": "msg"} or the /api/v1 envelope
        {"error": {"code", "message", "details"}}."""
        e = d.get("error") if isinstance(d, dict) else None
        code, details = "", {}
        if isinstance(e, dict):
            code, msg, details = str(e.get("code") or ""), str(e.get("message") or e.get("code") or "error"), e.get("details") or {}
            if isinstance(d, dict) and "retry_after" in d and "retry_after" not in details:
                details = {**details, "retry_after": d["retry_after"]}
        else:
            msg = str(e or "error")
        if code in CODE_ERRORS:
            return CODE_ERRORS[code](status, msg, code, details)
        if status == 401:
            return Unauthorized(status, msg, code, details)
        if status == 403:
            return Forbidden(status, msg, code, details)
        if status == 404:
            return NotFound(status, msg, code, details)
        if status == 429:
            return RateLimited(status, msg, code, details)
        if status >= 500:
            return Transient(status, msg, code, details)
        return AddonError(status, msg, code, details)

    def _request(self, method: str, path: str, body: Any = None, *, auth: bool = True, timeout: float | None = None,
                 raw_ok: bool = False) -> Any:
        last: AddonError | None = None
        for attempt in range(self.retry.attempts):
            try:
                status, d = self._once(method, path, body, auth, timeout or self.timeout, raw_ok)
            except Transient as e:
                last = e
            else:
                if status < 400:
                    if isinstance(d, (bytes, bytearray)):
                        return d
                    return d if isinstance(d, dict) else {}
                err = self._error(status, d)
                if not isinstance(err, Transient):
                    raise err
                last = err
            if attempt + 1 < self.retry.attempts:
                wait = self.retry.delay(attempt)
                if isinstance(last, RateLimited):
                    wait = max(wait, last.retry_after)
                log.warning("%s %s failed (%s); retrying in %.1f s", method, path, last, wait)
                if self.sleep(wait):
                    break
        assert last is not None
        raise last
