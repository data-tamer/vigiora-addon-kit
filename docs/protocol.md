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
| `post_metrics(...)`, `heartbeat()` | `POST /api/hal/metrics` | All fields optional. At most 256 KB (Vigiora Server 1.19 and later). |
| `status(...)` | sent with every `heartbeat()` as `extra.status` | Optional. See "The status report" below. |

401 on any call after enrolment means the token is unknown or revoked. Do not retry in a loop.

## The status report

Vigiora measures what an add-on uses itself, from its container: processor (of one core and of the whole
computer), memory and its normal over 7 days, graphics memory (and the add-on's share of the card where the
NVIDIA driver gives it), disk space (image, data and model volumes) and network (own network only). It shows that on
the add-on's card. The numbers an add-on posts about itself (`cpu_percent`, `mem_percent` ...) are never shown as
what it uses.

What Vigiora cannot measure is what the add-on is doing. An add-on may say it in `extra.status` of its heartbeat
(Vigiora Server 1.19, API 1.193.0, and later; older servers ignore it):

```json
{"extra": {"status": {"state": "working", "cameras": 6, "rate": 12, "rate_unit": "pictures", "queue": 3,
                      "model": "yolo-world-l", "per_camera": [{"camera_id": 12, "rate": 4}, {"camera_id": 15, "rate": 8}]}}}
```

| Field | Values |
|---|---|
| `state` | `working`, `ready`, `idle`, `paused`, `loading_model`, `downloading_model`, `waiting_for_cameras` (anything else is `working`) |
| `cameras` | 0 to 1000 |
| `rate`, `rate_unit` | things a second, 0 to 100000; `pictures`, `frames`, `sounds`, `detections`, `requests`, `items` |
| `queue` | 0 to 1000000 |
| `model` | 48 characters: letters, digits, spaces and `. _ - + : ( ) /`; a name with `://`, `www.` or `@` is dropped |
| `per_camera` | up to 64 `{camera_id, rate}`; only the cameras assigned to the add-on are kept |

The whole report is at most 4 KB as sent; a larger one is dropped whole (the heartbeat still answers 200). The card
words the fields in the person's language; only the model name is shown as the add-on wrote it, as plain text.
`per_camera` rates split the processor use Vigiora measured between the cameras, and the card says "estimate".

With the kit:

```python
from vigiora_addon.status import RateMeter
meter = RateMeter()                       # rate a second over the last minute
meter.count(camera_id=cam)                # once per picture analysed
client.status("working", cameras=len(cams), rate=meter.rate(), rate_unit="pictures",
              queue=q.qsize(), model="yolo-world-l", per_camera=meter.per_camera())
client.heartbeat()                        # every 10 to 60 s, as before: the status goes with it
```

`vigiora_addon.status.build(...)` applies the same limits as the server, so what you send is what people see.

## Why the paths say "hal"

The server grew this protocol for its own vision modules ("HAL"). Add-ons use it unchanged, so the paths and the `HAL_*` environment names stay. The kit hides them. When the server gets a dedicated add-on API, the client will use it and your code will not change.

## What the polling events are made of

`events()` calls `assignments()`, `config()` and `camera_config()` on every poll, compares them with the last answers, and yields `addon.assignment_changed` and `addon.config_updated` for what changed. A change reaches the add-on within one poll interval (30 seconds by default).

## Planned, not available

A server-sent event stream for add-ons, delivering the events an add-on lists in its manifest (such as `motion.started` or `camera.updated`) at once and without polling. The server does not have it, and its address and format are not decided. `events(source="stream")` raises `NotImplementedError` until then.
