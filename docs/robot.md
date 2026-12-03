# Talk to a Vigiora Robot

An add-on can read a Vigiora Robot and send it commands: drive, stop, headlight, camera, room scan, Wi-Fi movement,
AI patrol and Bluetooth jobs (scan, find keyboards, play a melody on a Bluetooth MIDI piano). Everything goes
**through Vigiora**, never to the robot directly: Vigiora holds the robot's password, knows when it is away in a
Bluetooth job or on a patrol, and applies the safety rules.

It needs Vigiora Server 1.15.0 (API 1.135.0) or later.

## What the owner sees

1. Your manifest asks for `robot:control`:

   ```yaml
   permissions:
     scopes: [cameras:read, events:write, robot:control]
   ```

2. When the owner installs the add-on, Vigiora says plainly that it **can drive the robot and use its camera, light,
   sensors and Bluetooth**, and the owner must allow it.
3. The owner assigns the robot camera to the add-on, like any camera.
4. The add-on's page has a **Robot access** switch. Turning it off (or stopping, disabling or removing the add-on)
   stops the robot, and every command after that is `403 not_allowed`.
5. While your add-on drives, the robot's live view shows "Driven by <your add-on>" and a Stop button. Every command
   is written to an audit log on your add-on's page.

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
| `state() -> RobotState` | `GET /robot` | `online`, `firmware`, `moving`, `low_battery`, `battery_pct`, `light_on`, `camera_on`, `wifi_motion`, `wifi_motion_score`, `bluetooth_away`, `patrol_running`, `driven_by`, `raw` |
| `move(forward=, turn=, ms=)` | `POST /ptz/actions/move` | -1..1 each; `ms` 1 to 5000, then it stops by itself. A move sent while one runs is dropped (`coalesced`). |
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
| `snapshot(width=640)` | `GET /api/hal/frame` | a JPEG |

Routes are under `/api/v1/cameras/{camera_id}`.

## Bluetooth jobs

The robot cannot keep Wi-Fi, its camera and Bluetooth going together. For a Bluetooth job it restarts into a
Bluetooth-only mode, does the job and restarts back: it is **away for about 20 to 40 seconds**. Meanwhile `state()`
says `online=False, bluetooth_away=True` and other commands answer `409 robot_busy` (with `details["job_id"]`).
Only Bluetooth MIDI keyboards may be played. A melody is `"C4:300 E4:300 R:200 G4:600"` (note:milliseconds, `R` is a
rest), a built-in melody name from `bluetooth()["melodies"]`, or `notes=[{"n": 60, "v": 90, "ms": 300, "at": 0}]`.

## Errors

| Exception | Status / code | When |
|---|---|---|
| `NotAllowed` | 403 `not_allowed` | no `robot:control`, the robot is not assigned, or robot access is off |
| `RobotBusy` | 409 `robot_busy` | on a patrol or a route, or away in a Bluetooth job |
| `RobotOffline` | 423 `robot_offline` | switched off or out of Wi-Fi |
| `RobotUnsupported` | 409 `robot_unsupported`, `ble_unsupported`, `light_unsupported` | the robot's firmware lacks it |
| `BatteryLow` | 409 `battery_low` | charge it before a Bluetooth job |
| `NotARobot` | 409 `not_a_robot` | the camera is not a Vigiora Robot |
| `RateLimited` | 429 `rate_limited` | about 5 moves a second, 1 Bluetooth scan a minute; `.retry_after`. The client waits and retries first. |

Every exception has `.status`, `.code` and `.details`.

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
    fake.job_seconds = 0.3                     # how long a Bluetooth job keeps it away
    fake.robot(7); fake.robot_log              # its state, and every command your add-on sent
```

By hand: `vigiora-addon run-fake --robots 1 --motion-every 10` prints every robot command your add-on sends.
