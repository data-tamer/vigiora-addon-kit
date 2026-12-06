"""The optional status report: what the add-on is doing, in words people read.

Vigiora measures what an add-on uses itself (processor, memory, graphics memory, disk) and shows it on the
add-on's card. What it cannot measure is what the add-on is doing for the person, so an add-on may say it in
`extra.status` of its heartbeat and the card reads, for example: "Working · Cameras: 6 · 12 pictures a second ·
3 waiting · Model: yolo-world-l". Vigiora Server 1.19 (API 1.193.0) and later; older servers ignore it.

    from vigiora_addon.status import RateMeter
    meter = RateMeter()
    ...
    meter.count(camera_id=cam)                # once per picture analysed
    client.status("working", cameras=len(cams), rate=meter.rate(), rate_unit="pictures",
                  queue=q.qsize(), model="yolo-world-l", per_camera=meter.per_camera())

`build()` applies the same limits the server applies, so what you send is what is shown. The server cleans it
again and never uses it for resource numbers.
"""
from __future__ import annotations

import json
import math
import threading
import time
import unicodedata
from collections import deque
from typing import Any, Iterable

STATES = ("working", "ready", "idle", "paused", "loading_model", "downloading_model", "waiting_for_cameras")
UNITS = ("pictures", "frames", "sounds", "detections", "requests", "items")

MAX_BYTES = 4096      # a larger report is dropped whole by the server
MAX_MODEL = 48        # characters of the model name
MAX_CAMERAS = 1000
MAX_RATE = 100000.0
MAX_QUEUE = 1000000
MAX_PER_CAMERA = 64
_MODEL_EXTRA = set("._-+:()/")


def clean_model(name: str | None) -> str:
    """Letters, digits, spaces and . _ - + : ( ) / only, at most MAX_MODEL characters; a name that looks like a
    link (://, www., @) is dropped, as the server does."""
    if not name:
        return ""
    low = name.lower()
    if "://" in low or "www." in low or "@" in low:
        return ""
    out: list[str] = []
    for ch in name:
        if ch in " \t":
            if out and out[-1] != " ":
                out.append(" ")
            continue
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N") or ch in _MODEL_EXTRA:
            out.append(ch)
        if len(out) >= MAX_MODEL:
            break
    return "".join(out).strip()


def _num(x: Any, hi: float) -> float | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    if not math.isfinite(x) or x < 0:
        return None
    return min(float(x), hi)


def build(state: str = "working", *, cameras: int | None = None, rate: float | None = None, rate_unit: str = "items",
          queue: int | None = None, model: str | None = None,
          per_camera: Iterable[tuple[int, float]] | dict[int, float] | None = None) -> dict[str, Any]:
    """A status report within the server's limits. Unknown states become "working", unknown units "items";
    numbers out of range are left out; per_camera keeps 64 cameras."""
    s: dict[str, Any] = {"state": state if state in STATES else "working"}
    c = _num(cameras, MAX_CAMERAS)
    if c is not None and cameras is not None and cameras <= MAX_CAMERAS:
        s["cameras"] = int(c)
    r = _num(rate, MAX_RATE)
    if r is not None:
        s["rate"] = round(r, 1)
        s["rate_unit"] = rate_unit if rate_unit in UNITS else "items"
    q = _num(queue, MAX_QUEUE)
    if q is not None and queue is not None and queue <= MAX_QUEUE:
        s["queue"] = int(q)
    m = clean_model(model)
    if m:
        s["model"] = m
    if per_camera:
        items = per_camera.items() if isinstance(per_camera, dict) else per_camera
        pc = []
        for cam, cam_rate in items:
            rr = _num(cam_rate, MAX_RATE)
            if isinstance(cam, int) and not isinstance(cam, bool) and cam > 0 and rr is not None:
                pc.append({"camera_id": cam, "rate": round(rr, 1)})
            if len(pc) >= MAX_PER_CAMERA:
                break
        if pc:
            s["per_camera"] = pc
    # The whole report must stay under MAX_BYTES: drop the per-camera list first, then the model.
    for drop in ("per_camera", "model"):
        if len(json.dumps(s, separators=(",", ":")).encode()) <= MAX_BYTES:
            break
        s.pop(drop, None)
    return s


class RateMeter:
    """Counts things done and answers the rate a second over the last `window` seconds, also per camera.
    Thread-safe; at most `max_events` timestamps are kept."""

    def __init__(self, window: float = 60.0, max_events: int = 100000, clock=time.monotonic):
        self.window = window
        self._clock = clock
        self._events: deque[tuple[float, int | None]] = deque(maxlen=max_events)
        self._lock = threading.Lock()
        self._start = clock()

    def count(self, n: int = 1, camera_id: int | None = None) -> None:
        now = self._clock()
        with self._lock:
            for _ in range(max(0, int(n))):
                self._events.append((now, camera_id))

    def _recent(self) -> tuple[list[tuple[float, int | None]], float]:
        now = self._clock()
        with self._lock:
            while self._events and now - self._events[0][0] > self.window:
                self._events.popleft()
            span = min(self.window, max(now - self._start, 1e-9))
            return list(self._events), span

    def rate(self) -> float:
        ev, span = self._recent()
        return round(len(ev) / span, 1) if ev else 0.0

    def per_camera(self) -> dict[int, float]:
        ev, span = self._recent()
        by: dict[int, int] = {}
        for _, cam in ev:
            if cam is not None:
                by[cam] = by.get(cam, 0) + 1
        return {cam: round(n / span, 1) for cam, n in sorted(by.items())}
