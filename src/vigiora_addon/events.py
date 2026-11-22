"""Event sources for Client.events().

Works today: PollingEventSource, which compares what the server reports on each poll.
Planned, not available: StreamEventSource (a server-sent stream over the add-on token). Vigiora Server 1.7.0 has no
add-on event stream, and its URL and wire format are not defined yet, so nothing here guesses them. When the
server has one, Client.events(source="auto") will use it and add-on code will not change.
"""
from __future__ import annotations

import logging
import time
from typing import TYPE_CHECKING, Any, Iterator, Protocol

from .errors import AddonError, Unauthorized
from .models import Event

if TYPE_CHECKING:
    from .client import Client

log = logging.getLogger("vigiora_addon")

ASSIGNMENT_CHANGED = "addon.assignment_changed"
CONFIG_UPDATED = "addon.config_updated"
TICK = "addon.tick"


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class EventSource(Protocol):
    def __iter__(self) -> Iterator[Event]: ...


class PollingEventSource:
    """Polls my-assignments, my-config and my-monitor-config and yields an Event for each change.

    addon.assignment_changed  data: monitors (all assigned ids), added, removed, initial
    addon.config_updated      data: server {config, desired_state, restart_requested_at}, cameras {id: {key: value}},
                              changed (["server", "camera:83", ...]), initial
    addon.tick                data: {} (only when asked for)
    The first poll reports the current state with initial=true, so an add-on needs no separate start-up code.
    """

    def __init__(self, client: "Client", interval: float, tick: bool = False):
        self.client, self.interval, self.tick = client, interval, tick
        self._assigned: list[int] | None = None
        self._snapshot: dict[str, Any] | None = None

    def poll_once(self) -> list[Event]:
        """One pass: 3 requests, the events for what changed since the last pass. Raises AddonError."""
        c = self.client
        out: list[Event] = []
        assigned = c.assignments()
        if assigned != self._assigned:
            prev = self._assigned
            out.append(Event(ASSIGNMENT_CHANGED, {
                "monitors": assigned,
                "added": sorted(set(assigned) - set(prev or [])),
                "removed": sorted(set(prev or []) - set(assigned)),
                "initial": prev is None,
            }, _now()))
            self._assigned = assigned
        cfg = c.config()
        cams = c.camera_config()
        snap = {
            "server": {"config": cfg.config, "desired_state": cfg.desired_state, "restart_requested_at": cfg.restart_requested_at},
            "cameras": {k: cams[k] for k in sorted(cams)},
        }
        if snap != self._snapshot:
            old = self._snapshot
            changed = []
            if old is None or old["server"] != snap["server"]:
                changed.append("server")
            for k, v in snap["cameras"].items():
                if old is None or old["cameras"].get(k) != v:
                    changed.append(f"camera:{k}")
            for k in (old or {"cameras": {}})["cameras"]:
                if k not in snap["cameras"]:
                    changed.append(f"camera:{k}")
            out.append(Event(CONFIG_UPDATED, {**snap, "changed": changed, "initial": old is None}, _now()))
            self._snapshot = snap
        return out

    def __iter__(self) -> Iterator[Event]:
        c = self.client
        failures = 0
        while not c.stopping.is_set():
            try:
                events = self.poll_once()
                failures = 0
            except Unauthorized:
                raise
            except AddonError as e:
                failures += 1
                wait = min(c.retry.cap_sec, self.interval * (2 ** min(failures, 6)))
                log.warning("polling the server failed (%s); trying again in %.1f s", e, wait)
                c.sleep(wait)
                continue
            yield from events
            if self.tick:
                yield Event(TICK, {}, _now())
            c.sleep(self.interval)


class StreamEventSource:
    """PLANNED. A server-sent event stream over the add-on token, delivering the events the manifest subscribes to
    (motion.started, camera.updated, addon.config_updated...) at once and without polling. Not available on
    Vigiora Server 1.7.0; constructing it raises NotImplementedError."""

    def __init__(self, client: "Client", **_: Any):
        raise NotImplementedError("the add-on event stream is planned and not available on this server version; use source='poll'")


def make_event_source(client: "Client", source: str, interval: float, tick: bool) -> EventSource:
    if source in ("auto", "poll"):
        return PollingEventSource(client, interval, tick)
    if source == "stream":
        return StreamEventSource(client)
    raise ValueError(f"unknown event source {source!r}: use 'auto', 'poll' or 'stream'")
