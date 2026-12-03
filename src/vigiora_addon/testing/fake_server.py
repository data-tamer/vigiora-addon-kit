"""A fake Vigiora server, in process, for running an add-on without a Vigiora install.

It implements the endpoints the client uses, with the answers and error codes of Vigiora Server 1.7.0 (see the
protocol notes in docs/protocol.md). It is a test double, not a copy of the server: there is no database, no
rate limit, and no real streams.

    with FakeVigiora(cameras=2) as fake:
        os.environ.update(fake.env())
        ...run the add-on...
        assert fake.events[0]["body"]["label"] == "hello"
"""
from __future__ import annotations

import base64
import json
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

#: Services whose events may carry a "detection" on Vigiora Server 1.7.0.
DETECTION_SERVICES = frozenset({"hal-objects", "hal-license-plate", "hal-face"})
MAX_EVENT_BODY = 4 * 1024 * 1024
#: A 1x1 JPEG, the fake's answer to GET /api/hal/frame.
TINY_JPEG = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/"
    "wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==")
_ROBOT_PATH = re.compile(r"^/api/v1/cameras/(\d+)/(robot(?:/.*)?|ptz/actions/(?:move|stop))$")
_V1 = "/api/v1/"
MOVE_RATE_PER_S = 5
BLE_JOBS_PER_MIN = 1
STOP_WINS_S = 3.0


def _new_robot(camera_id: int) -> dict[str, Any]:
    return {"camera_id": camera_id, "online": True, "firmware": "0.4.0", "moving": False, "low_battery": False,
            "battery_pct": None, "light": {"on": False, "level": 60, "remaining_s": 0},
            "camera_status": {"on": True, "paused_reason": None, "resolution": "640x480", "fps": 12},
            "wifi_motion": {"enabled": True, "valid": True, "motion": False, "score": 60.0, "baseline": 60.0, "threshold": 108.0,
                            "threshold_auto": True, "warming_up": False, "packets_per_s": 50, "rssi": -60},
            "bluetooth": True, "patrol_running": False, "driven_by": None, "driven_by_name": None,
            "reset": {"reason": "power_on"}, "busy_job": None, "stopped_by": None, "stopped_at": 0.0}
_PRIVATE = ("bluetooth", "busy_job", "stopped_by", "stopped_at")


def _iso(t: float | None = None) -> str:
    t = time.time() if t is None else t
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(t)) + f".{int(t * 1000) % 1000:03d}Z"


class FakeVigiora:
    def __init__(self, *, enroll_key: str = "fake-enroll-key", host: str = "127.0.0.1", port: int = 0,
                 cameras: int = 0, monitor_config: bool = True):
        self.enroll_key = enroll_key
        #: False answers my-monitor-config with 404, like a server older than 1.6.10.
        self.monitor_config = monitor_config
        #: Set to "" to get "503 Enrollment disabled on server".
        self.enroll_enabled = True
        self._lock = threading.RLock()
        self._cameras: dict[int, dict[str, Any]] = {}
        self._tokens: dict[str, dict[str, Any]] = {}
        self._assign: dict[str | None, list[int]] = {}
        self._config: dict[str | None, dict[str, str]] = {}
        self._camera_config: dict[int, dict[str, str]] = {}
        self._state: dict[str, dict[str, Any]] = {}
        self._events: list[dict[str, Any]] = []
        self._metrics: list[dict[str, Any]] = []
        self._requests: list[tuple[str, str, int]] = []
        self._fail: list[tuple[int, str | None]] = []
        self._cond = threading.Condition(self._lock)
        self._next_token_id = 1
        self._robots: dict[int, dict[str, Any]] = {}
        #: service name (None = every add-on) -> whether the owner allowed robot:control.
        self._robot_access: dict[str | None, bool] = {None: True}
        self._robot_log: list[dict[str, Any]] = []
        self._jobs: dict[str, dict[str, Any]] = {}
        self._rate: dict[tuple[str, str], list[float]] = {}
        #: How long a fake Bluetooth job keeps the robot away (the real one: 20-40 s).
        self.job_seconds = 0.3
        self._httpd = ThreadingHTTPServer((host, port), self._handler())
        self._httpd.daemon_threads = True
        self._thread: threading.Thread | None = None
        for i in range(1, cameras + 1):
            self.add_camera(i)
        if cameras:
            self.assign(list(range(1, cameras + 1)))

    # ---- running ----------------------------------------------------------

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def start(self) -> "FakeVigiora":
        if self._thread is None:
            self._thread = threading.Thread(target=self._httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            self._thread.start()
        return self

    def stop(self) -> None:
        if self._thread is not None:
            self._httpd.shutdown()
            self._thread.join(timeout=5)
            self._thread = None
        self._httpd.server_close()

    def __enter__(self) -> "FakeVigiora":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def env(self, data_dir: str | None = None, service_name: str | None = None) -> dict[str, str]:
        """Environment variables that point an add-on at this server (the VIGIORA_ADDON_* names)."""
        e = {"VIGIORA_ADDON_URL": self.url, "VIGIORA_ADDON_ENROLL_KEY": self.enroll_key, "VIGIORA_ADDON_POLL_SEC": "1"}
        if data_dir:
            e["VIGIORA_ADDON_DATA_DIR"] = data_dir
        if service_name:
            e["VIGIORA_ADDON_SERVICE_NAME"] = service_name
        return e

    # ---- scene: what an admin would do on the server --------------------------

    def add_camera(self, camera_id: int, name: str | None = None, **fields: Any) -> int:
        cam = {"monitor_id": camera_id, "name": name or f"Camera {camera_id}", "enabled": True, "width": 1920, "height": 1080,
               "fps": 15, "rtsp_url": f"rtsp://127.0.0.1:8554/cam{camera_id}", "sub_rtsp_url": f"rtsp://127.0.0.1:8554/cam{camera_id}",
               "go2rtc_stream": f"cam{camera_id}", "tags": [], "site": "Home"}
        cam.update(fields)
        with self._lock:
            self._cameras[camera_id] = cam
        return camera_id

    def add_robot(self, camera_id: int, name: str | None = None, *, assign: bool = True, **state: Any) -> int:
        """Adds a Vigiora Robot camera (and assigns it to every add-on unless assign=False). `state` overrides the
        robot's fields: online, moving, low_battery, battery_pct, bluetooth (False = a build without it)..."""
        self.add_camera(camera_id, name or f"Robot {camera_id}", body_type="robot")
        with self._lock:
            self._robots[camera_id] = {**_new_robot(camera_id), **state}
            if assign:
                cur = self._assign.get(None, [])
                self._assign[None] = sorted(set(cur) | {camera_id})
        return camera_id

    def robot(self, camera_id: int) -> dict[str, Any]:
        """The fake robot's live state (a copy)."""
        with self._lock:
            return json.loads(json.dumps(self._robots[camera_id]))

    def set_robot(self, camera_id: int, **state: Any) -> None:
        with self._cond:
            self._robots[camera_id].update(state)
            self._cond.notify_all()

    def set_wifi_motion(self, camera_id: int, motion: bool, score: float | None = None) -> None:
        """What a person walking past the robot does."""
        with self._cond:
            wm = self._robots[camera_id]["wifi_motion"]
            wm["motion"] = bool(motion)
            wm["score"] = score if score is not None else (180.0 if motion else 60.0)
            self._cond.notify_all()

    def press_stop(self, camera_id: int, by: str = "person") -> None:
        """A person (or another add-on) presses Stop: the robot stops, and add-on moves get 409 robot_busy
        (reason "stopped") for 3 s."""
        with self._cond:
            r = self._robots[camera_id]
            r.update(moving=False, driven_by=None, driven_by_name=None, stopped_by=by, stopped_at=time.monotonic())
            self._cond.notify_all()

    def allow_robot(self, allowed: bool = True, service_name: str | None = None) -> None:
        """The owner's "Robot access" switch for an add-on (or every add-on). Off: 403 not_allowed, and the robot stops."""
        with self._lock:
            self._robot_access[service_name] = allowed
            if not allowed:
                for r in self._robots.values():
                    r["moving"] = False
                    r["driven_by"] = None

    @property
    def robot_log(self) -> list[dict[str, Any]]:
        """Every robot command an add-on sent (the audit log): {service_name, camera_id, method, action, body, status}."""
        with self._lock:
            return list(self._robot_log)

    def remove_camera(self, camera_id: int) -> None:
        with self._lock:
            self._cameras.pop(camera_id, None)
            for k, v in self._assign.items():
                self._assign[k] = [m for m in v if m != camera_id]

    def assign(self, camera_ids: list[int], *, service_name: str | None = None) -> None:
        """Assigns cameras to every add-on, or to one service name."""
        with self._lock:
            self._assign[service_name] = sorted(set(camera_ids))

    def set_config(self, service_name: str | None = None, **values: Any) -> None:
        """Service-wide settings (the rows an admin sets with PUT /api/hal/config/{service}/{key}); values become strings."""
        with self._lock:
            self._config.setdefault(service_name, {}).update({k: str(v) for k, v in values.items()})

    def set_camera_config(self, camera_id: int, **values: Any) -> None:
        with self._lock:
            self._camera_config.setdefault(camera_id, {}).update({k: str(v) for k, v in values.items()})

    def set_desired_state(self, state: str, service_name: str | None = None) -> None:
        with self._lock:
            self._state.setdefault(service_name or "*", {})["desired_state"] = state

    def request_restart(self, service_name: str | None = None) -> None:
        with self._lock:
            self._state.setdefault(service_name or "*", {})["restart_requested_at"] = _iso()

    def revoke_all_tokens(self) -> None:
        with self._lock:
            for t in self._tokens.values():
                t["revoked"] = True

    def fail_next(self, count: int = 1, status: int = 503, path_prefix: str | None = None) -> None:
        """The next `count` requests (matching the path prefix, if given) get this status and an error body."""
        with self._lock:
            self._fail.extend([(status, path_prefix)] * count)

    # ---- what the add-on did ----------------------------------------------------

    @property
    def events(self) -> list[dict[str, Any]]:
        """Received events: {"token_id", "service_name", "body", "detection_id"}."""
        with self._lock:
            return list(self._events)

    @property
    def metrics(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._metrics)

    @property
    def requests(self) -> list[tuple[str, str, int]]:
        """Every request as (method, path, status)."""
        with self._lock:
            return list(self._requests)

    @property
    def tokens(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(t) for t in self._tokens.values()]

    def wait_for(self, predicate, timeout: float = 5.0) -> bool:
        """Waits until predicate(self) is true (checked whenever something is posted). False on timeout."""
        end = time.monotonic() + timeout
        with self._cond:
            while not predicate(self):
                left = end - time.monotonic()
                if left <= 0:
                    return False
                self._cond.wait(min(left, 0.05))
        return True

    def wait_for_events(self, n: int = 1, timeout: float = 5.0) -> bool:
        return self.wait_for(lambda f: len(f.events) >= n, timeout)

    # ---- http ---------------------------------------------------------------

    def _handler(self):
        fake = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a: Any) -> None:  # quiet
                pass

            def _send(self, status: int, body: Any = None, content_type: str = "application/json") -> None:
                raw = body if isinstance(body, bytes) else (b"" if body is None else json.dumps(body).encode())
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                with fake._cond:
                    fake._requests.append((self.command, self.path, status))
                    fake._cond.notify_all()

            def _json(self) -> Any:
                n = int(self.headers.get("Content-Length") or 0)
                if n > MAX_EVENT_BODY:
                    self.rfile.read(n)
                    raise OverflowError
                raw = self.rfile.read(n) if n else b""
                return json.loads(raw) if raw else {}

            def do_GET(self) -> None:
                self._dispatch()

            def do_POST(self) -> None:
                self._dispatch()

            def do_PATCH(self) -> None:
                self._dispatch()

            def _dispatch(self) -> None:
                u = urlsplit(self.path)
                with fake._lock:
                    for i, (status, prefix) in enumerate(fake._fail):
                        if prefix is None or u.path.startswith(prefix):
                            del fake._fail[i]
                            if self.command in ("POST", "PATCH"):
                                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                            return self._send(status, {"error": "Internal server error" if status >= 500 else "error"})
                try:
                    fake._route(self, self.command, u.path, parse_qs(u.query))
                except OverflowError:
                    self._send(413, {"error": "event too large"})
                except ValueError:
                    self._send(400, {"error": "invalid JSON"})

        return H

    def _auth(self, h: BaseHTTPRequestHandler) -> dict[str, Any] | None:
        a = h.headers.get("Authorization", "")
        if not a.lower().startswith("bearer "):
            h._send(401, {"error": "No HAL token"})  # type: ignore[attr-defined]
            return None
        tok = a[7:].strip()
        if not tok.startswith("hal_"):
            h._send(401, {"error": "Invalid HAL token format"})  # type: ignore[attr-defined]
            return None
        with self._lock:
            t = self._tokens.get(tok)
            if t is None or t["revoked"]:
                h._send(401, {"error": "Invalid or revoked token"})  # type: ignore[attr-defined]
                return None
            t["last_used_at"] = _iso()
            return t

    def _assigned(self, t: dict[str, Any]) -> list[int]:
        with self._lock:
            ids = self._assign.get(t["service_name"], self._assign.get(None, []))
            if not ids and t["monitor_id"] is not None:
                ids = [t["monitor_id"]]
            return sorted(i for i in ids if i in self._cameras) if ids else []

    def _route(self, h: Any, method: str, path: str, q: dict[str, list[str]]) -> None:
        if method == "GET" and path == "/api/health":
            return h._send(200, {"status": "ok"})
        if method == "POST" and path == "/api/hal/enroll":
            return self._enroll(h)
        m = _ROBOT_PATH.match(path)
        if m:
            return self._robot_route(h, method, int(m.group(1)), m.group(2))
        if path.startswith(_V1):
            # every other v1 route refuses an add-on token
            if self._auth(h) is None:
                return
            return self._v1_error(h, 403, "not_allowed", "add-ons may not use this route", reason="not_robot_route")
        if not path.startswith("/api/hal/"):
            return h._send(404, {"error": "Not found"})
        t = self._auth(h)
        if t is None:
            return
        name = path[len("/api/hal/"):]
        if method == "GET" and name == "whoami":
            return h._send(200, {k: t[k] for k in ("id", "service_name", "monitor_id", "hostname", "enrolled_at", "last_used_at")} | {"last_ip": "127.0.0.1"})
        if method == "GET" and name == "my-assignments":
            return h._send(200, {"monitors": self._assigned(t)})
        if method == "GET" and name == "my-config":
            with self._lock:
                cfg = {**self._config.get(None, {}), **self._config.get(t["service_name"], {})}
                st = {"desired_state": "running", "restart_requested_at": None, **self._state.get("*", {}), **self._state.get(t["service_name"], {})}
            return h._send(200, {"service_name": t["service_name"], "config": cfg, **st})
        if method == "GET" and name == "my-monitor-config":
            if not self.monitor_config:
                return h._send(404, {"error": "Not found"})
            with self._lock:
                mons = {str(i): dict(self._camera_config.get(i, {})) for i in self._assigned(t)}
            return h._send(200, {"service_name": t["service_name"], "monitors": mons})
        if method == "GET" and name == "stream-config":
            try:
                mid = int((q.get("monitor_id") or [""])[0])
            except ValueError:
                return h._send(400, {"error": "monitor_id required"})
            if t["monitor_id"] is not None and t["monitor_id"] != mid:
                return h._send(403, {"error": "Token not authorized for this monitor", "token_monitor_id": t["monitor_id"]})
            with self._lock:
                cam = self._cameras.get(mid)
            return h._send(200, dict(cam)) if cam else h._send(404, {"error": "Monitor not found"})
        if method == "GET" and name == "frame":
            try:
                mid = int((q.get("monitor_id") or [""])[0])
            except ValueError:
                return h._send(400, {"error": "monitor_id required"})
            if mid not in self._assigned(t):
                return h._send(403, {"error": "Token not assigned to this monitor"})
            return h._send(200, TINY_JPEG, "image/jpeg")
        if method == "POST" and name == "events":
            return self._post_event(h, t)
        if method == "POST" and name == "metrics":
            body = h._json()
            with self._cond:
                self._metrics.append({"token_id": t["id"], "service_name": t["service_name"], "body": body})
                self._cond.notify_all()
            return h._send(200, {"ok": True})
        return h._send(404, {"error": "Not found"})

    def _enroll(self, h: Any) -> None:
        if not self.enroll_enabled:
            h._json()
            return h._send(503, {"error": "Enrollment disabled on server"})
        body = h._json()
        if not isinstance(body, dict) or not body.get("enroll_key") or not body.get("service_name"):
            return h._send(400, {"error": "enroll_key and service_name required"})
        if not secrets.compare_digest(str(body["enroll_key"]), self.enroll_key):
            return h._send(401, {"error": "Invalid enroll_key"})
        token = "hal_" + base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
        with self._lock:
            tid = self._next_token_id
            self._next_token_id += 1
            rec = {"id": tid, "token": token, "service_name": str(body["service_name"])[:64], "monitor_id": body.get("monitor_id"),
                   "hostname": str(body.get("hostname") or "")[:128], "enrolled_at": _iso(), "last_used_at": None, "revoked": False}
            self._tokens[token] = rec
        h._send(200, {"token": token, "id": tid, "service_name": body["service_name"], "monitor_id": rec["monitor_id"], "enrolled_at": rec["enrolled_at"]})

    def _post_event(self, h: Any, t: dict[str, Any]) -> None:
        body = h._json()
        if not isinstance(body, dict):
            body = {}
        detection = body.get("detection")
        with self._lock:
            known = body.get("monitor_id") in self._cameras
        if detection is not None:
            if t["service_name"] not in DETECTION_SERVICES:
                return h._send(400, {"error": "this service does not report detections"})
            if not known:
                return h._send(400, {"error": "detection needs an existing monitor_id"})
            if body.get("monitor_id") not in self._assigned(t):
                return h._send(403, {"error": "Token not assigned to this monitor"})
        rec = {"token_id": t["id"], "service_name": t["service_name"], "detection_id": None,
               "body": {**body, "label": str(body.get("label") or "")[:64], "monitor_id": body.get("monitor_id") if known else None}}
        if detection is not None:
            rec["detection_id"] = len(self._events) + 1
        with self._cond:
            self._events.append(rec)
            self._cond.notify_all()
        out: dict[str, Any] = {"ok": True}
        if rec["detection_id"]:
            out["detection_id"] = rec["detection_id"]
        h._send(200, out)

    # ---- robots (API v1 routes, add-on token with robot:control) ---------------------------------

    def _v1_error(self, h: Any, status: int, code: str, msg: str, **details: Any) -> None:
        h._send(status, {"error": {"code": code, "message": msg, "details": details}})

    def _rate_ok(self, service: str, kind: str, per: float, limit: int) -> float:
        """0 when allowed, else the seconds to wait."""
        now = time.monotonic()
        with self._lock:
            q = [x for x in self._rate.get((service, kind), []) if now - x < per]
            if len(q) >= limit:
                self._rate[(service, kind)] = q
                return round(per - (now - q[0]), 2) or 0.01
            q.append(now)
            self._rate[(service, kind)] = q
        return 0

    def _finish_jobs(self) -> None:
        now = time.monotonic()
        with self._cond:
            for j in self._jobs.values():
                if j["status"] != "done" and now >= j["_done_at"]:
                    j["status"], j["finished_at"] = "done", _iso()
                    r = self._robots.get(j["_camera"])
                    if r is not None and r.get("busy_job") == j["job_id"]:
                        r["busy_job"], r["online"] = None, True
                    self._cond.notify_all()

    def _robot_route(self, h: Any, method: str, cid: int, action: str) -> None:
        t = self._auth(h)
        if t is None:
            return
        body: Any = h._json() if method in ("POST", "PATCH") else None
        if not isinstance(body, dict):
            body = {}
        self._finish_jobs()
        svc = t["service_name"]
        with self._lock:
            allowed = self._robot_access.get(svc, self._robot_access.get(None, True))
            r = self._robots.get(cid)
            cam = self._cameras.get(cid)
        log = {"service_name": svc, "camera_id": cid, "method": method, "action": action, "body": body}

        def done(status: int, out: Any = None, code: str = "", msg: str = "", **details: Any) -> None:
            with self._cond:
                self._robot_log.append({**log, "status": status})
                self._cond.notify_all()
            if status >= 400:
                return self._v1_error(h, status, code, msg, **details)
            h._send(status, out)

        if cam is None:
            return done(404, code="not_found", msg="camera not found")
        if not allowed:
            return done(403, code="not_allowed", msg="robot access is off for this add-on", reason="robot_access_off")
        if cid not in self._assigned(t):
            return done(403, code="not_allowed", msg="this camera is not assigned to the add-on", reason="not_assigned")
        if r is None:
            return done(403, code="not_allowed", msg="this camera is not a robot", reason="not_a_robot")
        if action in ("robot/actions/stop", "ptz/actions/stop") and method == "POST":
            with self._lock:
                r.update(moving=False, driven_by=None, driven_by_name=None)
            return done(200, {"status": "stopped"})
        if action == "robot" and method == "GET" and (r["online"] or r["busy_job"]):
            return done(200, {k: v for k, v in r.items() if k not in _PRIVATE}
                        | {"bluetooth_away": r["busy_job"] is not None, "online": r["online"] and not r["busy_job"]})
        if not action.startswith(("robot/jobs/", "robot/bluetooth")) and not (action == "robot/patrol" and method == "GET"):
            if r["busy_job"]:
                return done(409, code="robot_busy", msg="the robot is away in a Bluetooth job", reason="bluetooth", job_id=r["busy_job"])
            if not r["online"]:
                return done(423, code="robot_offline", msg="the robot is offline")
        if action == "ptz/actions/move" and method == "POST":
            if r["stopped_by"] and r["stopped_by"] != svc:
                left = STOP_WINS_S - (time.monotonic() - r["stopped_at"])
                if left > 0:
                    return done(409, code="robot_busy", msg="someone pressed Stop", reason="stopped", job_id="",
                                retry_after=round(left, 2))
            wait = self._rate_ok(svc, "move", 1.0, MOVE_RATE_PER_S)
            if wait:
                return done(429, code="rate_limited", msg="too many moves", retry_after=wait, retry_after_seconds=wait)
            if r["patrol_running"]:
                return done(409, code="robot_busy", msg="the robot is patrolling", reason="patrol", job_id="patrol")
            if body.get("hold"):
                if "duration_ms" in body:
                    return done(400, code="validation_error", msg="duration_ms is not allowed with hold", field="duration_ms")
            else:
                ms = body.get("duration_ms", 400)
                if not isinstance(ms, int) or not 1 <= ms <= 5000:
                    return done(400, code="validation_error", msg="duration_ms must be 1 to 5000", field="duration_ms")
            with self._lock:
                r["driven_by"], r["driven_by_name"] = svc, svc
            return done(200, {"status": "moved"})
        if action == "robot/light":
            return done(200, dict(r["light"]))
        if action == "robot/actions/light" and method == "POST":
            with self._lock:
                r["light"] = {"on": bool(body.get("on")), "level": int(body.get("level") or r["light"]["level"]),
                              "remaining_s": int(body.get("ttl_s") or 0) if body.get("on") else 0}
            return done(200, dict(r["light"]))
        if action == "robot/wifi-motion" and method == "GET":
            return done(200, dict(r["wifi_motion"]))
        if action == "robot/wifi-motion" and method == "PATCH":
            with self._lock:
                if "enabled" in body:
                    r["wifi_motion"]["enabled"] = bool(body["enabled"])
                if "threshold" in body:
                    r["wifi_motion"]["threshold_auto"] = not body["threshold"]
            return done(200, dict(r["wifi_motion"]))
        if action == "robot/actions/camera" and method == "POST":
            with self._lock:
                on = bool(body.get("on"))
                r["camera_status"] = {**r["camera_status"], "on": on, "paused_reason": None if on else "user"}
            return done(200, dict(r["camera_status"]))
        if action == "robot/actions/sense" and method == "POST":
            return done(200, {"taken_at": _iso(), "seconds": int(body.get("seconds") or 5), "took_ms": 10,
                              "result": {"wifi": [{"ssid": "FAKE_NET", "rssi": -60, "channel": 6}], "csi": dict(r["wifi_motion"])}})
        if action == "robot/bluetooth" and method == "GET":
            return done(200, {"low_battery": r["low_battery"], "available": r["bluetooth"], "keyboard": None,
                              "away": None, "melodies": ["ode-to-joy", "twinkle"], "restart": None})
        if action in ("robot/actions/bluetooth-scan", "robot/actions/find-keyboards", "robot/actions/play-melody") and method == "POST":
            if not r["bluetooth"]:
                return done(409, code="ble_unsupported", msg="this robot has no Bluetooth")
            if r["low_battery"]:
                return done(409, code="battery_low", msg="charge the robot first")
            if r["patrol_running"]:
                return done(409, code="robot_busy", msg="the robot is patrolling", reason="patrol", job_id="patrol")
            if action == "robot/actions/play-melody" and not body.get("melody") and not body.get("notes"):
                return done(400, code="validation_error", msg="melody or notes required", field="melody")
            wait = self._rate_ok(svc, "ble", 60.0, BLE_JOBS_PER_MIN)
            if wait:
                return done(429, code="rate_limited", msg="one Bluetooth job a minute", retry_after=wait, retry_after_seconds=wait)
            kind = action.rsplit("/", 1)[1].replace("-", "_")
            jid = f"job-{len(self._jobs) + 1}"
            result = {"bluetooth-scan": {"devices": [{"address": "aa:bb:cc:dd:ee:ff", "name": "FP-10", "rssi": -70}]},
                      "find-keyboards": {"keyboards": [{"address": "aa:bb:cc:dd:ee:ff", "name": "FP-10", "rssi": -70}]},
                      "play-melody": {"events_sent": 2 * len(str(body.get("melody", "")).split()) or 2 * len(body.get("notes") or []),
                                      "encrypted": True}}[action.rsplit("/", 1)[1]]
            with self._lock:
                self._jobs[jid] = {"job_id": jid, "kind": kind, "status": "running", "ready_after_s": 1, "started_at": _iso(),
                                   "finished_at": None, "result": result, "error": "",
                                   "_done_at": time.monotonic() + self.job_seconds, "_camera": cid}
                r["busy_job"], r["online"] = jid, False
            return done(202, {"job_id": jid, "ready_after_s": 1})
        if action.startswith("robot/jobs/") and method == "GET":
            j = self._jobs.get(action[len("robot/jobs/"):])
            if j is None:
                return done(404, code="not_found", msg="job not found")
            return done(200, {k: v for k, v in j.items() if not k.startswith("_")})
        if action == "robot/patrol" and method == "GET":
            return done(200, {"camera_id": cid, "running": r["patrol_running"]})
        if action == "robot/patrol/actions/start" and method == "POST":
            with self._lock:
                r["patrol_running"] = True
            return done(200, {"camera_id": cid, "running": True, "minutes": int(body.get("minutes") or 2), "goal": body.get("goal", "")})
        if action == "robot/patrol/actions/stop" and method == "POST":
            with self._lock:
                r["patrol_running"] = False
            return done(200, {"camera_id": cid, "running": False})
        return done(404, code="not_found", msg="Not found")
