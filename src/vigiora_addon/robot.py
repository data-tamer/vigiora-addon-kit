"""Talk to a Vigiora Robot through Vigiora.

An add-on never calls the robot itself: Vigiora owns the robot's password, its Bluetooth restarts and its patrols, so
every command goes through the server, which also applies the safety rules (Stop always wins, moves are capped, an
add-on that is turned off stops the robot). The add-on needs the `robot:control` permission in its manifest, which
the owner allows when installing it, and the robot camera must be assigned to it.

    robot = client.robot(camera_id)
    state = robot.state()                    # RobotState: online, moving, light, wifi motion...
    robot.light(True, seconds=20)
    robot.drive(forward=0.5, ms=600)         # forward half speed for 0.6 s, then it stops by itself
    robot.turn(0.6, ms=400)                  # turn right
    robot.stop()
    job = robot.play_melody("C4:300 E4:300 G4:600")
    print(robot.wait_job(job).status)        # the robot is away for ~20-40 s during a Bluetooth job

Paths: GET/POST /api/v1/cameras/{id}/robot/... with the add-on token (Vigiora Server 1.15.0, API 1.135.0, and later).
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterator

from .errors import AddonError, RobotBusy, RobotOffline
from .models import Event

if TYPE_CHECKING:
    from .client import Client

#: Event types yielded by RobotWatcher (and later by the server's add-on event stream, with the same names).
WIFI_MOTION_STARTED = "robot.wifi_motion.started"
WIFI_MOTION_ENDED = "robot.wifi_motion.ended"
ROBOT_ONLINE = "robot.online"
ROBOT_OFFLINE = "robot.offline"
JOB_FINISHED = "robot.job.finished"

MAX_MOVE_MS = 5000


def _clamp(v: float) -> float:
    return max(-1.0, min(1.0, float(v)))


@dataclass(frozen=True)
class RobotState:
    """GET /api/v1/cameras/{id}/robot: one summary of the robot. Fields the server does not send are None."""

    camera_id: int
    online: bool = False
    firmware: str = ""
    moving: bool = False
    low_battery: bool = False
    battery_pct: int | None = None
    light_on: bool = False
    camera_on: bool = True
    wifi_motion: bool = False
    wifi_motion_score: float | None = None
    bluetooth_away: bool = False
    patrol_running: bool = False
    #: The add-on id driving the robot now, or None, and its display name.
    driven_by: str | None = None
    driven_by_name: str = ""
    #: Why the robot last restarted (power_on, brownout, bluetooth_job...), when the server knows.
    reset_reason: str = ""
    #: The robot's size and camera position (firmware 0.5.0+), or None: model, width_mm, length_mm, height_mm,
    #: camera_height_mm, camera_ahead_mm, camera_hfov_deg (millimetres, degrees) and measured (False while the
    #: numbers are factory estimates). Use it to know what fits, what it can pass under and how far things are.
    body: dict[str, Any] | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_json(cls, camera_id: int, d: dict[str, Any]) -> "RobotState":
        light = d.get("light") if isinstance(d.get("light"), dict) else {}
        cam = d.get("camera_status") if isinstance(d.get("camera_status"), dict) else {}
        wm = d.get("wifi_motion") if isinstance(d.get("wifi_motion"), dict) else {}
        bp = d.get("battery_pct")
        return cls(
            camera_id=camera_id, online=bool(d.get("online")), firmware=str(d.get("firmware") or ""),
            moving=bool(d.get("moving")), low_battery=bool(d.get("low_battery")),
            battery_pct=int(bp) if isinstance(bp, (int, float)) else None,
            light_on=bool(light.get("on")), camera_on=bool(cam.get("on", True)),
            wifi_motion=bool(wm.get("motion")), wifi_motion_score=wm.get("score"),
            bluetooth_away=bool(d.get("bluetooth_away")), patrol_running=bool(d.get("patrol_running")),
            driven_by=d.get("driven_by") or None, driven_by_name=str(d.get("driven_by_name") or ""),
            reset_reason=str((d.get("reset") or {}).get("reason") or "") if isinstance(d.get("reset"), dict) else "",
            body=dict(d["body"]) if isinstance(d.get("body"), dict) else None, raw=d,
        )


@dataclass(frozen=True)
class RobotJob:
    """A Bluetooth job (scan, find keyboards, play melody). The robot restarts into Bluetooth for it and is away
    (offline) for `ready_after_s` seconds or so; then `status` becomes done or failed."""

    job_id: str
    kind: str = ""
    status: str = "queued"           # queued, running, done, failed
    ready_after_s: int = 0
    result: dict[str, Any] | None = None
    error: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def finished(self) -> bool:
        return self.status in ("done", "failed")

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "RobotJob":
        return cls(job_id=str(d.get("job_id") or ""), kind=str(d.get("kind") or ""), status=str(d.get("status") or "queued"),
                   ready_after_s=int(d.get("ready_after_s") or 0), result=d.get("result"), error=str(d.get("error") or ""), raw=d)


class Robot:
    """One robot camera assigned to the add-on. Get it with Client.robot(camera_id).

    Errors (all AddonError): NotAllowed (403, `.reason`: scope_missing, addon_disabled, robot_access_off,
    not_assigned, not_a_robot...), RobotBusy (409, `.reason` bluetooth / patrol / stopped, `.job_id`,
    `.retry_after`), RobotOffline (423), RobotUnsupported (409: the firmware has no such feature), BatteryLow (409),
    RateLimited (429: 5 moves a second, 1 Bluetooth job a minute; retried by the client first). Stops are never
    refused."""

    def __init__(self, client: "Client", camera_id: int):
        self.client = client
        self.camera_id = int(camera_id)
        self.base = f"/api/v1/cameras/{self.camera_id}/robot"

    def _call(self, method: str, path: str = "", body: Any = None, *, base: str | None = None, timeout: float | None = None) -> dict[str, Any]:
        return self.client._request(method, (self.base if base is None else base) + path, body, timeout=timeout)  # noqa: SLF001

    # ---- reading --------------------------------------------------------

    def state(self) -> RobotState:
        """Raises RobotOffline when Vigiora cannot reach the robot. During a Bluetooth job it answers with
        online=False and bluetooth_away=True."""
        return RobotState.from_json(self.camera_id, self._call("GET"))

    def wifi_motion(self) -> dict[str, Any]:
        """The Wi-Fi movement sensor: {enabled, valid, motion, score, baseline, threshold, warming_up, history...}.
        It senses people moving from how they disturb the Wi-Fi signal, only while the wheels are still."""
        return self._call("GET", "/wifi-motion")

    def set_wifi_motion(self, *, enabled: bool | None = None, threshold: float | None = None) -> dict[str, Any]:
        """threshold 0 = automatic (learnt from the quiet room)."""
        body: dict[str, Any] = {}
        if enabled is not None:
            body["enabled"] = bool(enabled)
        if threshold is not None:
            body["threshold"] = float(threshold)
        return self._call("PATCH", "/wifi-motion", body)

    def light_state(self) -> dict[str, Any]:
        return self._call("GET", "/light")

    def bluetooth(self) -> dict[str, Any]:
        """Bluetooth status: the saved keyboard, the last scan, built-in melody names, whether the robot is away."""
        return self._call("GET", "/bluetooth")

    def patrol_state(self) -> dict[str, Any]:
        return self._call("GET", "/patrol")

    def snapshot(self, width: int = 640) -> bytes:
        """A JPEG of what the robot sees now (GET /api/hal/frame, the same as for any assigned camera). Needs the
        streams:read scope too. A smaller width (e.g. 320) is quicker: good for driving several looks a second."""
        return self.client.snapshot(self.camera_id, width=width)

    # ---- moving ---------------------------------------------------------

    def move(self, *, forward: float = 0.0, turn: float = 0.0, ms: int = 400, hold: bool = False) -> dict[str, Any]:
        """Drive for `ms` milliseconds (1 to 5000), then stop by itself. forward -1..1 (negative = backwards),
        turn -1..1 (negative = left). Both together make a curve. A move sent while another runs is dropped
        (status "coalesced"). hold=True keeps moving until stop() or until the call is not repeated within about
        1.2 s (a dead-man): repeat it every ~400 ms. RobotBusy with reason "stopped" for a few seconds after
        someone else pressed Stop."""
        body: dict[str, Any] = {"pan": _clamp(turn), "tilt": _clamp(forward)}
        if hold:
            body["hold"] = True
        else:
            ms = int(ms)
            if not 1 <= ms <= MAX_MOVE_MS:
                raise ValueError(f"ms must be 1 to {MAX_MOVE_MS}")
            body["duration_ms"] = ms
        return self._call("POST", "/ptz/actions/move", body, base=f"/api/v1/cameras/{self.camera_id}")

    def drive(self, forward: float = 0.5, ms: int = 400) -> dict[str, Any]:
        return self.move(forward=forward, ms=ms)

    def turn(self, amount: float = 0.6, ms: int = 400) -> dict[str, Any]:
        """Turn on the spot: positive right, negative left."""
        return self.move(turn=amount, ms=ms)

    def stop(self) -> dict[str, Any]:
        """Stops the wheels and any route now. Always allowed, even while rate limited."""
        return self._call("POST", "/actions/stop", {})

    # ---- light, camera, sensing ----------------------------------------

    def light(self, on: bool = True, *, level: int | None = None, seconds: int | None = None) -> dict[str, Any]:
        """The headlight. level 1..120, seconds = switch off by itself after that long."""
        body: dict[str, Any] = {"on": bool(on)}
        if level is not None:
            body["level"] = int(level)
        if seconds is not None:
            body["ttl_s"] = int(seconds)
        return self._call("POST", "/actions/light", body)

    def camera(self, on: bool) -> dict[str, Any]:
        """Pause (False) or resume (True) the robot's camera. Pausing frees memory and power."""
        return self._call("POST", "/actions/camera", {"on": bool(on)})

    def sense(self, seconds: int = 5) -> dict[str, Any]:
        """A room scan: nearby Wi-Fi networks and a Wi-Fi movement window of `seconds`. Takes that long."""
        return self._call("POST", "/actions/sense", {"seconds": int(seconds)}, timeout=float(seconds) + 30)

    # ---- patrol ---------------------------------------------------------

    def patrol(self, minutes: int = 2, goal: str = "") -> dict[str, Any]:
        """An AI patrol: the robot drives around on its own, avoiding obstacles. Uses AI credits."""
        body: dict[str, Any] = {"minutes": int(minutes)}
        if goal:
            body["goal"] = goal
        return self._call("POST", "/patrol/actions/start", body)

    def stop_patrol(self) -> dict[str, Any]:
        return self._call("POST", "/patrol/actions/stop", {})

    # ---- Bluetooth jobs -------------------------------------------------

    def bluetooth_scan(self, seconds: int = 8) -> RobotJob:
        return RobotJob.from_json(self._call("POST", "/actions/bluetooth-scan", {"seconds": int(seconds)}))

    def find_keyboards(self, seconds: int = 8) -> RobotJob:
        """Looks for Bluetooth MIDI keyboards (pianos). Only these may be played."""
        return RobotJob.from_json(self._call("POST", "/actions/find-keyboards", {"seconds": int(seconds)}))

    def play_melody(self, melody: str = "", *, notes: list[dict[str, Any]] | None = None, keyboard_address: str = "",
                    keyboard_name: str = "", velocity: int | None = None) -> RobotJob:
        """Plays on a Bluetooth MIDI keyboard. `melody` is "C4:300 E4:300 R:200 G4:600" (note:ms, R = rest) or a
        built-in melody name; `notes` is [{"n": 60, "v": 90, "ms": 300, "at": 0}, ...]. Empty keyboard = the saved one."""
        body: dict[str, Any] = {}
        if melody:
            body["melody"] = melody
        if notes is not None:
            body["notes"] = notes
        if keyboard_address:
            body["keyboard_address"] = keyboard_address
        if keyboard_name:
            body["keyboard_name"] = keyboard_name
        if velocity is not None:
            body["velocity"] = int(velocity)
        return RobotJob.from_json(self._call("POST", "/actions/play-melody", body))

    def job(self, job_id: str | RobotJob) -> RobotJob:
        jid = job_id.job_id if isinstance(job_id, RobotJob) else str(job_id)
        return RobotJob.from_json(self._call("GET", f"/jobs/{jid}"))

    def wait_job(self, job_id: str | RobotJob, timeout: float = 120.0, poll: float = 2.0) -> RobotJob:
        """Waits until the job is done or failed. Raises TimeoutError. The robot is offline meanwhile."""
        end = time.monotonic() + timeout
        while True:
            j = self.job(job_id)
            if j.finished:
                return j
            if time.monotonic() >= end:
                raise TimeoutError(f"robot job {j.job_id} still {j.status} after {timeout:.0f} s")
            if self.client.sleep(poll):
                return j


class RobotWatcher:
    """Polls the robots' state and yields robot.* events for what changed (until the server's add-on event stream
    carries them, with the same names):

    robot.online / robot.offline       data: camera_id
    robot.wifi_motion.started / ended  data: camera_id, score
    robot.job.finished                 data: camera_id, job (RobotJob.raw), for jobs started through watch_job()
    """

    def __init__(self, client: "Client", camera_ids: list[int], interval: float = 2.0):
        self.client, self.interval = client, interval
        self.camera_ids = list(camera_ids)
        self._last: dict[int, RobotState] = {}
        self._jobs: dict[str, int] = {}

    def watch_job(self, camera_id: int, job: RobotJob | str) -> None:
        self._jobs[job.job_id if isinstance(job, RobotJob) else str(job)] = int(camera_id)

    def poll_once(self) -> list[Event]:
        out: list[Event] = []
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        for cid in self.camera_ids:
            r = self.client.robot(cid)
            try:
                s = r.state()
            except RobotOffline:
                s = RobotState(camera_id=cid, online=False)
            prev = self._last.get(cid)
            if prev is None or prev.online != s.online:
                if prev is not None or not s.online:
                    out.append(Event(ROBOT_ONLINE if s.online else ROBOT_OFFLINE, {"camera_id": cid}, now))
            if s.online and s.wifi_motion != (prev.wifi_motion if prev else False):
                out.append(Event(WIFI_MOTION_STARTED if s.wifi_motion else WIFI_MOTION_ENDED,
                                 {"camera_id": cid, "score": s.wifi_motion_score}, now))
            self._last[cid] = s
        for jid, cid in list(self._jobs.items()):
            try:
                j = self.client.robot(cid).job(jid)
            except (RobotBusy, RobotOffline):
                continue
            if j.finished:
                del self._jobs[jid]
                out.append(Event(JOB_FINISHED, {"camera_id": cid, "job": j.raw}, now))
        return out

    def __iter__(self) -> Iterator[Event]:
        while not self.client.stopping.is_set():
            try:
                yield from self.poll_once()
            except AddonError as e:
                if e.status == 401:
                    raise
            self.client.sleep(self.interval)
