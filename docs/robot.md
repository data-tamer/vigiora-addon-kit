# Talk to a Vigiora Robot

An add-on can read a Vigiora Robot and send it commands: drive, stop, headlight, camera, room scan, Wi-Fi movement,
AI patrol and Bluetooth jobs (scan, find keyboards, play a melody on a Bluetooth MIDI piano). Everything goes
**through Vigiora**, never to the robot directly: Vigiora holds the robot's password, knows when it is away in a
Bluetooth job or on a patrol, and applies the safety rules.

It needs Vigiora Server 1.15.0 (API 1.135.0) or later.

## What the owner sees

1. Your manifest asks for `robot:control`, plus `cameras:read` to list the assigned cameras and `streams:read` for
   snapshots:

   ```yaml
   permissions:
     scopes: [cameras:read, streams:read, events:write, robot:control]
   ```

2. When the owner installs the add-on, Vigiora says plainly that it **can drive the robot and use its camera, light,
   sensors and Bluetooth**, and the owner must allow it.
3. The owner assigns the robot camera to the add-on, like any camera.
4. The add-on's page has a **Robot access** switch. Turning it off (or stopping, revoking, suspending or removing
   the add-on) stops the robot if your add-on was driving it, and every command after that is `403 not_allowed`.
5. While your add-on drives, the robot's live view shows "Driven by <your add-on>" and a Stop button. Every command
   is written to an audit log on your add-on's page (commands and refusals; plain reads are not logged).
6. Only the robot routes below accept an add-on token. Any other `/api/v1` route answers `403 not_allowed`
   (reason `not_robot_route`).

## The code

```python
from vigiora_addon import Client, RobotBusy, RobotOffline

client = Client.from_env("my-addon")
client.ensure_enrolled()

for camera_id in client.robots():          # assigned cameras that are robots
    robot = client.robot(camera_id)
    s = robot.state()                       # RobotState
    print(s.online, s.firmware, s.moving, s.light_on, s.wifi_motion, s.driven_by)

    robot.light(True, level=80, seconds=20)  # off by itself after 20 s
    robot.drive(0.5, ms=600)                 # forward, half speed, 0.6 s, then it stops
    robot.turn(-0.6, ms=400)                 # left on the spot
    robot.move(forward=0.4, turn=0.3, ms=800)  # a curve
    robot.stop()                             # always allowed
    jpeg = robot.snapshot()

    job = robot.play_melody("C4:300 E4:300 G4:600")   # on the saved Bluetooth piano
    print(robot.wait_job(job).status)                  # done / failed
```

React to the robot with `client.watch_robots()`:

```python
for event in client.watch_robots(interval=2):
    if event.type == "robot.wifi_motion.started":
        client.robot(event.data["camera_id"]).light(True, seconds=20)
```

| Event | `data` |
|---|---|
| `robot.wifi_motion.started` / `robot.wifi_motion.ended` | `camera_id`, `score` |
| `robot.online` / `robot.offline` | `camera_id` |
| `robot.job.finished` | `camera_id`, `job` (for jobs given to `watch_job(camera_id, job)`) |

Today the kit makes these by polling the robot's state. When the server's add-on event stream exists they will come
from it, with the same names, and your code will not change.

## `Robot` methods

| Method | Route | Notes |
|---|---|---|
| `state() -> RobotState` | `GET /robot` | `online`, `firmware`, `moving`, `low_battery`, `battery_pct` (None unless the firmware reports it), `light_on`, `camera_on`, `wifi_motion`, `wifi_motion_score`, `bluetooth_away`, `patrol_running`, `driven_by`, `driven_by_name`, `reset_reason`, `body` (size and camera position: `width_mm`, `length_mm`, `height_mm`, `camera_height_mm`, `camera_ahead_mm`, `camera_hfov_deg`, `measured`; None before robot firmware 0.5.0), `raw` |
| `move(forward=, turn=, ms=, hold=False)` | `POST /ptz/actions/move` | -1..1 each; `ms` 1 to 5000, then it stops by itself. A move sent while one runs is dropped (`coalesced`). `hold=True`: keeps moving until `stop()` or until the call is not repeated within ~1.2 s; repeat it every ~400 ms. |
| `drive(forward, ms)`, `turn(amount, ms)` | same | shortcuts |
| `stop()` | `POST /robot/actions/stop` | stops the wheels and a route; always allowed |
| `light(on, level=, seconds=)`, `light_state()` | `/robot/actions/light`, `/robot/light` | level 1..120 |
| `camera(on)` | `POST /robot/actions/camera` | pause or resume the robot's camera |
| `wifi_motion()`, `set_wifi_motion(enabled=, threshold=)` | `/robot/wifi-motion` | senses people moving from the Wi-Fi signal, only while the wheels are still; threshold 0 = automatic |
| `sense(seconds)` | `POST /robot/actions/sense` | room scan: nearby Wi-Fi networks and a movement window |
| `patrol(minutes, goal)`, `stop_patrol()`, `patrol_state()` | `/robot/patrol...` | AI patrol; uses AI credits |
| `bluetooth()` | `GET /robot/bluetooth` | saved keyboard, last scan, built-in melodies |
| `bluetooth_scan()`, `find_keyboards()`, `play_melody(...)` | `POST /robot/actions/...` | a Bluetooth **job**, see below |
| `job(id)`, `wait_job(id, timeout)` | `GET /robot/jobs/{id}` | |
| `snapshot()` | `GET /api/hal/frame` | a JPEG; needs `streams:read` |

Routes are under `/api/v1/cameras/{camera_id}`.

## Bluetooth jobs

The robot cannot keep Wi-Fi, its camera and Bluetooth going together. For a Bluetooth job it restarts into a
Bluetooth-only mode, does the job and restarts back: it is **away for about 20 to 40 seconds**. Meanwhile `state()`
says `online=False, bluetooth_away=True`; `job()`, `bluetooth()`, `patrol_state()` and `stop()` keep working, and
every other call (even `light_state()` and `wifi_motion()`) answers `409 robot_busy` with reason `bluetooth` and the
job id.
Only Bluetooth MIDI keyboards may be played. A melody is `"C4:300 E4:300 R:200 G4:600"` (note:milliseconds, `R` is a
rest), a built-in melody name from `bluetooth()["melodies"]`, or `notes=[{"n": 60, "v": 90, "ms": 300, "at": 0}]`.

## Errors

| Exception | Status / code | When |
|---|---|---|
| `NotAllowed` | 403 `not_allowed` | `.reason`: `scope_missing` (no `robot:control`), `addon_disabled` (stopped, revoked, failed or suspended), `robot_access_off`, `not_assigned`, `not_a_robot`, `not_robot_route`, `not_an_addon` |
| `RobotBusy` | 409 `robot_busy` | `.reason`: `bluetooth` (away in a job; `.job_id`), `patrol` (`.job_id` is "patrol"), `stopped` (a person or another add-on pressed Stop in the last 3 s: moves are refused for `.retry_after` seconds; this is how Stop wins) |
| `RobotOffline` | 423 `robot_offline` | Vigiora has no fresh reading of the robot (about 30 s): switched off or out of Wi-Fi |
| `RobotUnsupported` | 409 `robot_unsupported`, `ble_unsupported`, `light_unsupported` | the robot's firmware lacks it |
| `BatteryLow` | 409 `battery_low` | charge it before a Bluetooth job |
| `RateLimited` | 429 `rate_limited` | more than 5 moves a second, or more than 1 Bluetooth job a minute (scan, find keyboards and play melody share it); `.retry_after`. The client waits and retries first. |
| `Unauthorized` | 401 `unauthenticated` | the token is unknown or revoked |

Every exception has `.status`, `.code` and `.details`. Stops are never refused, rate limited or blocked by busy or
offline.

## Being a good driver

- Send a move, then look (snapshot or state) before the next one. Short moves (300 to 800 ms) are safer than long ones.
- Call `stop()` when you are done, on errors, and when your add-on stops (`install_signal_handlers()` and a `finally`).
- Do not drive while `state().driven_by` is someone else, or while the owner is watching (`patrol_running`).
- Wi-Fi movement only works while the wheels are still; it needs about 5 s after the robot stops to settle.

## Testing without a robot

```python
from vigiora_addon.testing import FakeVigiora

with FakeVigiora(cameras=1) as fake:
    fake.add_robot(7)                          # assigned to every add-on, robot access allowed
    fake.set_wifi_motion(7, True)              # someone walks past
    fake.set_robot(7, online=False)            # switched off
    fake.allow_robot(False)                    # the owner turned robot access off
    fake.press_stop(7)                         # a person pressed Stop: moves get robot_busy "stopped" for 3 s
    fake.job_seconds = 0.3                     # how long a Bluetooth job keeps it away
    fake.robot(7); fake.robot_log              # its state, and every command your add-on sent
```

By hand: `vigiora-addon run-fake --robots 1 --motion-every 10` prints every robot command your add-on sends.
