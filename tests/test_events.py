import threading

import pytest

from vigiora_addon import Unauthorized
from vigiora_addon.events import ASSIGNMENT_CHANGED, CONFIG_UPDATED, TICK, PollingEventSource, StreamEventSource


@pytest.fixture
def source(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    return PollingEventSource(c, 0.01)


def test_first_poll_reports_the_current_state(source):
    a, b = source.poll_once()
    assert a.type == ASSIGNMENT_CHANGED and a.data == {"monitors": [1, 2], "added": [1, 2], "removed": [], "initial": True}
    assert b.type == CONFIG_UPDATED and b.data["initial"] and b.data["changed"] == ["server", "camera:1", "camera:2"]


def test_no_change_no_events(source):
    source.poll_once()
    assert source.poll_once() == []


def test_assignment_changes(fake_vigiora, source):
    source.poll_once()
    fake_vigiora.add_camera(3)
    fake_vigiora.assign([2, 3])
    (ev,) = [e for e in source.poll_once() if e.type == ASSIGNMENT_CHANGED]
    assert ev.data == {"monitors": [2, 3], "added": [3], "removed": [1], "initial": False}


def test_config_changes_say_what_changed(fake_vigiora, source):
    source.poll_once()
    fake_vigiora.set_config(GREETING="ciao")
    (ev,) = source.poll_once()
    assert ev.type == CONFIG_UPDATED and ev.data["changed"] == ["server"] and ev.data["server"]["config"] == {"GREETING": "ciao"}
    fake_vigiora.set_camera_config(2, greeting="hola")
    (ev,) = source.poll_once()
    assert ev.data["changed"] == ["camera:2"] and ev.data["cameras"][2] == {"greeting": "hola"}
    fake_vigiora.set_desired_state("stopped")
    (ev,) = source.poll_once()
    assert ev.data["server"]["desired_state"] == "stopped"
    fake_vigiora.request_restart()
    (ev,) = source.poll_once()
    assert ev.data["server"]["restart_requested_at"]


def test_events_iterator_with_tick_and_stop(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    seen = []
    for ev in c.events(poll_interval=0.01, tick=True):
        seen.append(ev.type)
        if seen.count(TICK) == 3:
            c.stop()
    assert seen[:3] == [ASSIGNMENT_CHANGED, CONFIG_UPDATED, TICK] and seen.count(ASSIGNMENT_CHANGED) == 1


def test_iterator_survives_a_server_hiccup(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    fake_vigiora.fail_next(6, 503, "/api/hal/my-assignments")  # more than one poll's retries
    types = []
    for ev in c.events(poll_interval=0.01):
        types.append(ev.type)
        c.stop()
    assert types[0] == ASSIGNMENT_CHANGED


def test_iterator_raises_when_the_token_is_revoked(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    fake_vigiora.revoke_all_tokens()
    with pytest.raises(Unauthorized):
        next(iter(c.events(poll_interval=0.01)))


def test_stop_from_another_thread_ends_the_iterator(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    threading.Timer(0.2, c.stop).start()
    assert len(list(c.events(poll_interval=0.01))) == 2  # the initial pair, then nothing


def test_stream_source_is_planned_not_available(make_client):
    c = make_client()
    with pytest.raises(NotImplementedError, match="planned"):
        c.events(source="stream")
    with pytest.raises(NotImplementedError):
        StreamEventSource(c)
    with pytest.raises(ValueError):
        c.events(source="carrier-pigeon")
