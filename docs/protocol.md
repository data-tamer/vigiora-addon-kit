# The protocol the client speaks

This is what `Client` sends to Vigiora Server 1.7.0, so you can see what happens on the wire. You do not need it to write an add-on: use the client.

Everything is JSON over HTTP. Errors are `{"error": "message"}`. An add-on first enrols with the server's enrolment key and gets a token that starts with `hal_`. It sends the token as `Authorization: Bearer hal_...` on every other call. The token is valid until an admin revokes it.

| Client method | Request | Notes |
|---|---|---|
| `enroll()` | `POST /api/hal/enroll` `{enroll_key, service_name, hostname, monitor_id?}` | 400 missing field, 401 wrong key, 429 too many tries, 503 enrolment is off. Answer: `{token, id, service_name, monitor_id, enrolled_at}`. |
| `whoami()` | `GET /api/hal/whoami` | |
| `assignments()` | `GET /api/hal/my-assignments` | `{monitors: [ids]}`. A token bound to one camera gets it when nothing is assigned. |
| `config()` | `GET /api/hal/my-config` | `{service_name, config, desired_state, restart_requested_at}`. |
| `camera_config()` | `GET /api/hal/my-monitor-config` | `{service_name, monitors: {id: {key: value}}}`. 404 on a server older than 1.6.10. |
| `stream_config(id)` | `GET /api/hal/stream-config?monitor_id=` | 403 for a token bound to another camera, 404 unknown camera. |
| `post_event(...)` | `POST /api/hal/events` `{label, monitor_id?, payload?, detection?}` | At most 4 MB. `detection` only for Vigiora's own detection services. A `monitor_id` that does not exist is stored as none. |
| `post_metrics(...)`, `heartbeat()` | `POST /api/hal/metrics` | All fields optional. |

Robot calls (`Client.robot()`, kit 0.3.0) use the server's `/api/v1/cameras/{id}/robot/...` routes with the same add-on token, for robots assigned to the add-on when its manifest has `robot:control` (Vigiora Server 1.15.0, API 1.135.0). Their errors are the v1 envelope `{"error": {"code", "message", "details"}}`. See robot.md.

401 on any call after enrolment means the token is unknown or revoked. Do not retry in a loop.

## Why the paths say "hal"

The server grew this protocol for its own vision modules ("HAL"). Add-ons use it unchanged, so the paths and the `HAL_*` environment names stay. The kit hides them. When the server gets a dedicated add-on API, the client will use it and your code will not change.

## What the polling events are made of

`events()` calls `assignments()`, `config()` and `camera_config()` on every poll, compares them with the last answers, and yields `addon.assignment_changed` and `addon.config_updated` for what changed. A change reaches the add-on within one poll interval (30 seconds by default).

## Planned, not available

A server-sent event stream for add-ons, delivering the events an add-on lists in its manifest (such as `motion.started` or `camera.updated`) at once and without polling. The server does not have it, and its address and format are not decided. `events(source="stream")` raises `NotImplementedError` until then.

## Start-up progress (`extra.progress`)

Until it is ready, an add-on tells Vigiora what it is doing in the heartbeat (`POST /api/hal/metrics`), every 2 to
5 s, so the add-on's card can show the stage, a bar and the time left:

```json
{"extra": {"progress": {"stage": "downloading_model", "detail": "Depth Anything V2 Small",
                        "done": 1288490188, "total": 4724464025, "unit": "bytes", "eta_s": 180,
                        "ready": false}}}
```

- `stage`: `pulling` (sent by Vigiora itself while the image downloads), `downloading_model`, `loading_model`,
  `warming_up`, `starting`. An unknown code is shown as "starting".
- `detail`: optional, up to 80 characters, shown as is (a model or file name).
- `done`, `total`, `unit`: optional; `unit` is `bytes` (raw bytes, Vigiora formats them), `items` or `percent`.
- `eta_s`: optional, seconds left. Without it, Vigiora estimates from how `done` changes.
- `ready`: `true` once the add-on works; the card then shows it as running.
- `error`: optional; the start failed. The card shows it with Retry at once.

An add-on that never sends `progress` counts as running from its first heartbeat. With no change in `done`, `stage`
or `ready` for several minutes, Vigiora shows the start as failed.

With the kit: `client.progress(...)`, `client.ready()`, `client.failed("not enough GPU memory")`, and
`vigiora_addon.progress.download_model(client.report_progress, "org/model")` for a Hugging Face model.
