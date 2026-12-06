"""The status report: the server's limits applied by build(), the rate meter, and the heartbeat carrying it."""
import json

from vigiora_addon import status as st


def test_build_good():
    s = st.build("working", cameras=6, rate=12.04, rate_unit="pictures", queue=3, model="yolo-world-l v2",
                 per_camera={12: 4, 15: 8})
    assert s == {"state": "working", "cameras": 6, "rate": 12.0, "rate_unit": "pictures", "queue": 3,
                 "model": "yolo-world-l v2", "per_camera": [{"camera_id": 12, "rate": 4.0}, {"camera_id": 15, "rate": 8.0}]}


def test_build_bounds_and_cleaning():
    s = st.build("<script>", cameras=10**9, rate=float("inf"), rate_unit="bitcoins", queue=-1,
                 model="<img src=x onerror=alert(1)>‮evil​\u0007 ok")
    assert s["state"] == "working" and "cameras" not in s and "rate" not in s and "queue" not in s
    assert not set(s["model"]) & set("<>=‮​\u0007") and len(s["model"]) <= st.MAX_MODEL
    for link in ("https://evil.example", "go www.evil.example", "me@evil.example"):
        assert st.clean_model(link) == ""
    assert st.build(rate=1e12, rate_unit="frames")["rate"] == st.MAX_RATE
    s = st.build(per_camera=[(i, 1) for i in range(1, 200)] + [(-1, 2), (True, 1)])
    assert len(s["per_camera"]) == st.MAX_PER_CAMERA
    assert len(json.dumps(s).encode()) <= st.MAX_BYTES


def test_rate_meter():
    now = [100.0]
    m = st.RateMeter(window=60, clock=lambda: now[0])
    now[0] = 160.0
    for _ in range(120):
        m.count(camera_id=1)
    m.count(60, camera_id=2)
    assert m.rate() == 3.0
    assert m.per_camera() == {1: 2.0, 2: 1.0}
    now[0] = 300.0
    assert m.rate() == 0.0 and m.per_camera() == {}


def test_heartbeat_carries_the_status(fake_vigiora, addon_client):
    addon_client.ensure_enrolled()
    addon_client.status("working", cameras=2, rate=1.5, rate_unit="pictures")
    addon_client.heartbeat(extra={"cameras": {"1": {"n": 1}}})
    body = fake_vigiora.metrics[-1]["body"]
    assert body["extra"]["status"] == {"state": "working", "cameras": 2, "rate": 1.5, "rate_unit": "pictures"}
    assert body["extra"]["cameras"] == {"1": {"n": 1}}
    addon_client.clear_status()
    addon_client.heartbeat()
    assert "extra" not in fake_vigiora.metrics[-1]["body"] or "status" not in fake_vigiora.metrics[-1]["body"]["extra"]
