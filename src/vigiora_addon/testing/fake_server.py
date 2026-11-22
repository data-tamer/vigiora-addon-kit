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
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

#: Services whose events may carry a "detection" on Vigiora Server 1.7.0.
DETECTION_SERVICES = frozenset({"hal-objects", "hal-license-plate", "hal-face"})
MAX_EVENT_BODY = 4 * 1024 * 1024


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

            def _send(self, status: int, body: Any = None) -> None:
                raw = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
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

            def _dispatch(self) -> None:
                u = urlsplit(self.path)
                with fake._lock:
                    for i, (status, prefix) in enumerate(fake._fail):
                        if prefix is None or u.path.startswith(prefix):
                            del fake._fail[i]
                            if self.command == "POST":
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
