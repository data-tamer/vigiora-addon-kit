# Vigiora Add-on Kit

Tools for people who write add-ons for [Vigiora](https://vigiora.com). One small Python package, `vigiora_addon`, with four parts:

- **`Client`**: enrols with a Vigiora server, reads the cameras and settings assigned to your add-on, posts results and a heartbeat. Standard library only.
- **`Client.events()`**: an iterator of things your add-on should react to (cameras assigned or removed, settings changed).
- **`vigiora_addon.testing`**: a fake Vigiora server and pytest fixtures, so you can run and test an add-on without a Vigiora install.
- **`vigiora-addon`**: a command line tool. `validate` runs the checks the Vigiora cloud runs when you submit an add-on. `run-fake` starts the fake server. `new` copies the [add-on template](https://github.com/data-tamer/vigiora-addon-template).

Licence: Apache-2.0. Python 3.10 or newer. The only dependency is PyYAML (for the manifest checks).

## Quick start

```sh
python3 -m venv .venv && . .venv/bin/activate
pip install -e .                      # from a checkout of this repository

vigiora-addon new my-addon            # a complete add-on to start from
cd my-addon
pip install -e '.[dev]'
pytest                                # runs it against the fake server
vigiora-addon validate .              # the cloud's checks
```

Or just the client:

```python
from vigiora_addon import Client

client = Client.from_env("my-addon")       # reads VIGIORA_URL, HAL_ENROLL_KEY_FILE, ... (see below)
client.install_signal_handlers()           # SIGTERM stops it cleanly
client.ensure_enrolled()                   # enrols once, keeps the token in the data folder

for ev in client.events(poll_interval=30):
    if ev.type == "addon.assignment_changed":
        print("my cameras:", ev.data["monitors"])
    elif ev.type == "addon.config_updated":
        print("settings:", ev.data["server"]["config"])
    client.heartbeat()
```

## What works today and what is planned

| | Status |
|---|---|
| Enrol, token, `whoami`, assignments, settings, per-camera settings, stream config, post events, post metrics | **Works today** against Vigiora Server 1.7.0. These use the server's current protocol, which its own runners use. |
| `events()` by polling: `addon.assignment_changed`, `addon.config_updated` | **Works today.** The kit compares what the server reports on each poll. |
| `events(source="stream")`, a server-sent event stream (motion, alerts, camera changes pushed at once) | **Planned.** The server has no such stream yet. Its address and format are not defined, so the kit does not guess them. `source="auto"` will use it when it exists. |
| Posting detections (boxes, confidence) with `post_event(detection=...)` | **Works today** from Vigiora Server 1.7.4 for add-ons whose manifest asks for `alerts:write`. Labels must start with one of the add-on's declared label prefixes. Pictures (`snapshot_jpeg`, `crop_jpeg`) are refused from add-ons, and the server limits how many detections an add-on can send per minute (HTTP 429). |
| Settings and views declared in the manifest, permission scopes | **Planned.** The cloud checks their shape. The server does not act on them yet. |
| Installing an add-on from a repository on the server | **Planned.** Today the server installs only Vigiora's own runners. |

The kit has been tested against its own fake server. The wire shapes follow the server's source at v1.7.0, but this kit has not yet been run against a live server.

## Environment

The kit reads the names Vigiora Server gives its runners today, and the `VIGIORA_ADDON_*` names first when they are set.

| Setting | Names (first one found wins) | Default |
|---|---|---|
| Server address | `VIGIORA_ADDON_URL`, `VIGIORA_URL` | `http://127.0.0.1:8080` |
| Enrolment key | `VIGIORA_ADDON_ENROLL_KEY`, `HAL_ENROLL_KEY` | none |
| File holding the key | `VIGIORA_ADDON_ENROLL_KEY_FILE`, `HAL_ENROLL_KEY_FILE` | none |
| A token you already have | `VIGIORA_ADDON_TOKEN`, `HAL_TOKEN` | none |
| Name on the server | `VIGIORA_ADDON_SERVICE_NAME`, `HAL_SERVICE_NAME` | what you pass to `from_env` |
| Data folder (token) | `VIGIORA_ADDON_DATA_DIR`, `HAL_DATA_DIR` | `/data` if it exists, else `./.vigiora-addon-data` |
| Host name shown on the server | `VIGIORA_ADDON_HOSTNAME`, `HAL_HOSTNAME` | the machine's name |
| Bind the token to one camera | `VIGIORA_ADDON_MONITOR_ID`, `HAL_MONITOR_ID` | none |
| Check TLS certificates | `VIGIORA_ADDON_VERIFY_TLS`, `VERIFY_TLS` | on |
| Replacement host for RTSP URLs | `VIGIORA_ADDON_RTSP_HOST`, `RTSP_HOST` | none |
| Seconds between polls | `VIGIORA_ADDON_POLL_SEC`, `ASSIGNMENT_REFRESH_SEC` | 30 |

## API reference

Everything below is imported from `vigiora_addon`.

### `Client`

```python
Client(settings: Settings, *, retry: RetryPolicy | None = None, timeout: float = 15.0)
Client.from_env(service_name="", env=None, **kw)   # env defaults to os.environ
```

| Method | Does |
|---|---|
| `ensure_enrolled()` | Uses a token from the environment or the data folder. Enrols only if there is none. |
| `enroll(monitor_id=None) -> Enrolment` | Always enrols, with the enrolment key. Saves `<data dir>/token.json` (mode 0600). |
| `forget_token()` | Deletes the saved token. Use it after a 401 "Invalid or revoked token". Enrol again only on purpose. |
| `whoami() -> dict` | What the server knows about this token. |
| `assignments() -> list[int]` | Camera ids assigned to the add-on, ascending. |
| `config() -> ServerConfig` | Service-wide settings (`config`, all strings), `desired_state` (`running` or `stopped`), `restart_requested_at`. |
| `camera_config() -> dict[int, dict[str, str]]` | Per-camera settings. `{}` on a server older than 1.6.10. |
| `stream_config(camera_id) -> StreamConfig` | How to read a camera. `rtsp_urls(host="")` lists RTSP addresses, best first. |
| `post_event(label, *, monitor_id=None, payload=None, detection=None) -> PostedEvent` | Posts a result. The label (cut to 64 characters) is listed on the camera's card. |
| `post_metrics(*, extra=None, **fields)` | Posts metrics. All fields are optional numbers: `cpu_percent`, `mem_percent`, `uptime_sec`, ... |
| `heartbeat(extra=None)` | A metrics post with the add-on's uptime. Send one every 10 to 60 seconds. |
| `events(*, source="auto", poll_interval=None, tick=False)` | An iterator of `Event`, until `stop()`. |
| `stop()` / `close()` | Ends `events()` and wakes any `sleep()`. Also called when a `with` block ends. |
| `sleep(seconds) -> bool` | Sleeps, but wakes when stopped. True if stopping. |
| `install_signal_handlers()` | SIGTERM and SIGINT call `stop()`. Call from the main thread. |
| `snapshot(camera_id, width=640) -> bytes` | A current JPEG frame of an assigned camera. |
| `robot(camera_id) -> Robot` | A Vigiora Robot: state, drive, stop, light, camera, Wi-Fi movement, room scan, patrol, Bluetooth jobs. Needs `robot:control`. See [docs/robot.md](docs/robot.md). |
| `robots() -> list[int]` | The assigned cameras that are robots this add-on may control. Snapshots need `streams:read`. |
| `watch_robots(camera_ids=None, interval=2.0)` | An iterator of `robot.*` events (Wi-Fi movement, online/offline, job finished). |

Failed calls are retried (no connection, timeout, 429, 5xx) with exponential backoff and jitter, 5 attempts by default (`RetryPolicy(attempts, base_sec, cap_sec, jitter)`). A retried POST can arrive twice if the first answer was lost. Errors, all subclasses of `AddonError` (which has `.status`, and `.code` and `.details` for `/api/v1` answers): `Unauthorized` (401), `Forbidden` (403), `NotFound` (404), `Transient` (retries ran out; `RateLimited` for 429), `NotEnrolled` (no token and no key). Robot calls add `NotAllowed`, `RobotBusy`, `RobotOffline`, `RobotUnsupported`, `BatteryLow` and `NotARobot` ([docs/robot.md](docs/robot.md#errors)).

### `Event`

`Event(type, data, at)`. The events the polling source yields:

| `type` | `data` |
|---|---|
| `addon.assignment_changed` | `monitors` (all assigned ids), `added`, `removed`, `initial` |
| `addon.config_updated` | `server` (`config`, `desired_state`, `restart_requested_at`), `cameras` (`{id: {key: value}}`), `changed` (`["server", "camera:83"]`), `initial` |
| `addon.tick` | `{}`. Only with `tick=True`; yielded after every poll. Not a server event. |

The first poll reports the current state with `initial: true`, so your add-on needs no separate start-up code.

### Testing

```python
from vigiora_addon.testing import FakeVigiora

with FakeVigiora(cameras=2) as fake:       # 127.0.0.1, free port
    env = fake.env(data_dir="/tmp/x")      # point your add-on at it
    ...
    fake.assign([1]); fake.set_config(GREETING="ciao"); fake.set_camera_config(1, prompts="car")
    fake.set_desired_state("stopped"); fake.request_restart(); fake.revoke_all_tokens()
    fake.fail_next(2, 503, "/api/hal/events")      # make the next calls fail
    fake.wait_for_events(3); fake.events; fake.metrics; fake.requests
    fake.add_robot(7); fake.set_wifi_motion(7, True); fake.allow_robot(False); fake.robot_log   # docs/robot.md
```

With the kit installed, pytest finds these fixtures by itself: `fake_vigiora` (a running server with two cameras), `addon_env` (the environment, also set with `monkeypatch`), `addon_client` (a client enrolled as `test-addon`).

The fake is a test double. It has the answers and error codes of Vigiora Server 1.7.0 for the endpoints the client uses, and nothing else: no database, no rate limit, no real video.

### Command line

```
vigiora-addon validate [dir] [--json]      exit 0 when the checks pass, 1 when they do not
vigiora-addon run-fake [--cameras N] [--port P] [--key K] [--service NAME] [--data-dir DIR]
vigiora-addon new <dir> [--id ID] [--name NAME]
```

`validate` prints every problem with the field and a plain sentence, then warnings (a reserved id) and what will be flagged to the reviewer (privileged mode, host networking, extra permissions, paths on the machine and graphics card access in the compose file). It cannot check that the id is yours or that the version is higher than your last approved one: only the cloud knows.

The checks are a port of the cloud's validator. `MIRRORS.md` says which commit, how agreement is tested, and where the two differ.

## What is stable

This is version 0.2.0. The package follows semantic versioning, and below 1.0 a minor version may still change things, with a note in `CHANGELOG.md`.

- **Stable:** the `Client` methods above, the environment names, the event types and their `data` keys, the `FakeVigiora` methods listed above, the three CLI commands.
- **Mirror, may change with the cloud:** `vigiora_addon.validate`. Function names are stable. Messages and rules follow the cloud.
- **Not stable:** `StreamEventSource` (planned), everything with a leading underscore, the layout of `token.json` beyond the `token` key.

## Development

```sh
pip install -e '.[dev]'
pytest
```

The tests include a parity test: every input from the cloud validator's own test suite goes through the Python port and the answers must match. To refresh the recorded inputs, see `MIRRORS.md`. `python tools/sync_template.py` copies the template repository into the package for `vigiora-addon new`.
