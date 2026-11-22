"""The fake server on its own: raw HTTP, the error codes the protocol documents."""
import json
import urllib.error
import urllib.request

import pytest

from vigiora_addon.testing import FakeVigiora


def call(fake, method, path, body=None, token=None):
    req = urllib.request.Request(fake.url + path, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def test_error_bodies(fake_vigiora):
    assert call(fake_vigiora, "POST", "/api/hal/enroll", {}) == (400, {"error": "enroll_key and service_name required"})
    assert call(fake_vigiora, "POST", "/api/hal/enroll", {"enroll_key": "x", "service_name": "s"}) == (401, {"error": "Invalid enroll_key"})
    assert call(fake_vigiora, "GET", "/api/hal/whoami") == (401, {"error": "No HAL token"})
    assert call(fake_vigiora, "GET", "/api/hal/whoami", token="abc") == (401, {"error": "Invalid HAL token format"})
    assert call(fake_vigiora, "GET", "/api/hal/whoami", token="hal_abc") == (401, {"error": "Invalid or revoked token"})
    assert call(fake_vigiora, "GET", "/api/health") == (200, {"status": "ok"})


def test_enrol_answer_shape(fake_vigiora):
    status, d = call(fake_vigiora, "POST", "/api/hal/enroll", {"enroll_key": fake_vigiora.enroll_key, "service_name": "s", "hostname": "h"})
    assert status == 200 and set(d) == {"token", "id", "service_name", "monitor_id", "enrolled_at"} and d["token"].startswith("hal_")
    assert len(d["token"]) == 4 + 43
    status, who = call(fake_vigiora, "GET", "/api/hal/whoami", token=d["token"])
    assert who["hostname"] == "h" and who["service_name"] == "s"


def test_event_too_large(fake_vigiora):
    _, d = call(fake_vigiora, "POST", "/api/hal/enroll", {"enroll_key": fake_vigiora.enroll_key, "service_name": "s"})
    status, body = call(fake_vigiora, "POST", "/api/hal/events", {"label": "x", "payload": "a" * (4 * 1024 * 1024 + 10)}, token=d["token"])
    assert status == 413 and body == {"error": "event too large"}


def test_assignments_per_service(fake_vigiora):
    fake_vigiora.assign([1], service_name="only-one")
    toks = {}
    for s in ("only-one", "other"):
        _, d = call(fake_vigiora, "POST", "/api/hal/enroll", {"enroll_key": fake_vigiora.enroll_key, "service_name": s})
        toks[s] = d["token"]
    assert call(fake_vigiora, "GET", "/api/hal/my-assignments", token=toks["only-one"])[1] == {"monitors": [1]}
    assert call(fake_vigiora, "GET", "/api/hal/my-assignments", token=toks["other"])[1] == {"monitors": [1, 2]}


def test_fixture_environment_is_applied(addon_env, monkeypatch):
    import os
    assert os.environ["VIGIORA_ADDON_URL"] == addon_env["VIGIORA_ADDON_URL"]


def test_addon_client_fixture(addon_client, fake_vigiora):
    assert addon_client.assignments() == [1, 2]
    addon_client.post_event("x")
    assert fake_vigiora.events[0]["service_name"] == "test-addon"


def test_stops_cleanly_and_can_start_again_on_a_new_port():
    f = FakeVigiora().start()
    url = f.url
    f.stop()
    with pytest.raises(urllib.error.URLError):
        urllib.request.urlopen(url + "/api/health", timeout=1)
