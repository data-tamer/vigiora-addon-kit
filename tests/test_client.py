import json
import os
import stat

import pytest

from vigiora_addon import (Client, Forbidden, NotEnrolled, NotFound, RetryPolicy, Settings, Transient, Unauthorized)
from vigiora_addon.models import StreamConfig


def test_enrols_and_saves_the_token(fake_vigiora, make_client, tmp_path):
    c = make_client(data_dir=tmp_path / "d")
    c.ensure_enrolled()
    assert c.token.startswith("hal_")
    saved = json.loads((tmp_path / "d" / "token.json").read_text())
    assert saved["token"] == c.token and saved["server_url"] == fake_vigiora.url
    assert stat.S_IMODE(os.stat(tmp_path / "d" / "token.json").st_mode) == 0o600
    assert fake_vigiora.tokens[0]["service_name"] == "test-addon"


def test_reuses_the_saved_token_instead_of_enrolling_again(fake_vigiora, make_client, tmp_path):
    a = make_client(data_dir=tmp_path / "d")
    a.ensure_enrolled()
    b = make_client(data_dir=tmp_path / "d")
    b.ensure_enrolled()
    assert b.token == a.token
    assert len(fake_vigiora.tokens) == 1


def test_enrols_again_when_the_token_came_from_another_server(fake_vigiora, make_client, tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "token.json").write_text(json.dumps({"token": "hal_old", "server_url": "http://elsewhere:1"}))
    c = make_client(data_dir=tmp_path / "d")
    c.ensure_enrolled()
    assert c.token != "hal_old" and len(fake_vigiora.tokens) == 1


def test_wrong_enrolment_key_is_unauthorized(make_client):
    c = make_client(VIGIORA_ADDON_ENROLL_KEY="nope")
    with pytest.raises(Unauthorized, match="Invalid enroll_key"):
        c.ensure_enrolled()


def test_no_key_and_no_token(make_client):
    c = make_client(VIGIORA_ADDON_ENROLL_KEY="")
    with pytest.raises(NotEnrolled):
        c.ensure_enrolled()


def test_enrolment_disabled_on_the_server_is_transient(fake_vigiora, make_client):
    fake_vigiora.enroll_enabled = False
    with pytest.raises(Transient):
        make_client().ensure_enrolled()


def test_enrol_bound_to_one_camera(fake_vigiora, make_client):
    c = make_client(VIGIORA_ADDON_MONITOR_ID="2")
    c.ensure_enrolled()
    assert fake_vigiora.tokens[0]["monitor_id"] == 2
    fake_vigiora.assign([])
    assert c.assignments() == [2]  # a token bound to a camera serves it when nothing is assigned
    with pytest.raises(Forbidden):
        c.stream_config(1)


def test_whoami_assignments_config(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    assert c.whoami()["service_name"] == "test-addon"
    assert c.assignments() == [1, 2]
    fake_vigiora.set_config(DETECT_FPS=3)
    fake_vigiora.set_desired_state("stopped")
    cfg = c.config()
    assert cfg.config == {"DETECT_FPS": "3"} and cfg.desired_state == "stopped" and not cfg.running


def test_camera_config_and_old_servers(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    fake_vigiora.set_camera_config(1, prompts="person, car")
    assert c.camera_config() == {1: {"prompts": "person, car"}, 2: {}}
    fake_vigiora.monitor_config = False
    assert c.camera_config() == {}


def test_stream_config(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    s = c.stream_config(1)
    assert s.name == "Camera 1" and s.go2rtc_stream == "cam1" and s.width == 1920
    assert s.rtsp_urls() == ["rtsp://127.0.0.1:8554/cam1_sub", "rtsp://127.0.0.1:8554/cam1"]
    assert s.rtsp_urls(host="gateway.local")[1] == "rtsp://gateway.local:8554/cam1"
    with pytest.raises(NotFound):
        c.stream_config(99)


def test_rtsp_urls_do_not_double_the_sub_suffix():
    s = StreamConfig(monitor_id=1, rtsp_url="rtsp://h:8554/cam1_sub")
    assert s.rtsp_urls() == ["rtsp://h:8554/cam1_sub"]


def test_post_event_and_metrics(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    r = c.post_event("hello", monitor_id=1, payload={"n": 1})
    assert r.ok and r.detection_id is None
    c.heartbeat(extra={"cameras": {}})
    c.post_metrics(cpu_percent=4.1)
    ev = fake_vigiora.events[0]["body"]
    assert (ev["label"], ev["monitor_id"], ev["payload"]) == ("hello", 1, {"n": 1})
    assert "uptime_sec" in fake_vigiora.metrics[0]["body"] and fake_vigiora.metrics[1]["body"] == {"cpu_percent": 4.1}


def test_unknown_camera_is_stored_without_one_and_label_is_cut(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    c.post_event("x" * 100, monitor_id=99)
    body = fake_vigiora.events[0]["body"]
    assert body["monitor_id"] is None and len(body["label"]) == 64


def test_detections_are_refused_for_an_ordinary_add_on(make_client):
    c = make_client()
    c.ensure_enrolled()
    from vigiora_addon import AddonError
    with pytest.raises(AddonError, match="does not report detections") as e:
        c.post_event("person", monitor_id=1, detection={"confidence": 0.9, "bbox": {"x": 0, "y": 0, "w": 1, "h": 1}})
    assert e.value.status == 400


def test_detections_work_for_a_vigiora_detection_service(fake_vigiora, make_client):
    c = make_client("hal-objects")
    c.ensure_enrolled()
    r = c.post_event("person", monitor_id=1, detection={"confidence": 0.9, "bbox": {"x": 0, "y": 0, "w": 1, "h": 1}})
    assert r.detection_id == 1


def test_revoked_token_is_unauthorized_and_can_be_forgotten(fake_vigiora, make_client, tmp_path):
    c = make_client(data_dir=tmp_path / "d")
    c.ensure_enrolled()
    fake_vigiora.revoke_all_tokens()
    with pytest.raises(Unauthorized, match="Invalid or revoked token"):
        c.assignments()
    c.forget_token()
    assert not (tmp_path / "d" / "token.json").exists()
    c.ensure_enrolled()
    assert c.assignments() == [1, 2]


def test_retries_a_server_error_then_succeeds(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    fake_vigiora.fail_next(2, 503, "/api/hal/my-assignments")
    assert c.assignments() == [1, 2]
    assert [s for m, p, s in fake_vigiora.requests if p.endswith("my-assignments")] == [503, 503, 200]


def test_gives_up_after_the_attempts(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    fake_vigiora.fail_next(5, 500, "/api/hal/whoami")
    with pytest.raises(Transient):
        c.whoami()
    assert len([1 for m, p, s in fake_vigiora.requests if p.endswith("whoami")]) == 3


def test_a_client_error_is_not_retried(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    fake_vigiora.fail_next(1, 400, "/api/hal/whoami")
    from vigiora_addon import AddonError
    with pytest.raises(AddonError) as e:
        c.whoami()
    assert e.value.status == 400 and not isinstance(e.value, Transient)
    assert len([1 for m, p, s in fake_vigiora.requests if p.endswith("whoami")]) == 1


def test_server_down_is_transient():
    c = Client(Settings(service_name="x", url="http://127.0.0.1:9", enroll_key="k"), retry=RetryPolicy(attempts=2, base_sec=0.01))
    with pytest.raises(Transient, match="cannot reach"):
        c.enroll()


def test_stop_interrupts_the_backoff_sleep():
    import time
    c = Client(Settings(service_name="x", url="http://127.0.0.1:9", enroll_key="k"), retry=RetryPolicy(attempts=5, base_sec=30))
    import threading
    threading.Timer(0.1, c.stop).start()
    t = time.monotonic()
    with pytest.raises(Transient):
        c.enroll()
    assert time.monotonic() - t < 2


def test_context_manager_stops():
    with Client(Settings(service_name="x")) as c:
        assert not c.stopping.is_set()
    assert c.stopping.is_set()
    assert c.sleep(5) is True


def test_environment_names(tmp_path):
    keyfile = tmp_path / "key"
    keyfile.write_text("from-file\n")
    legacy = Settings.from_env("svc", {"VIGIORA_URL": "http://a:1/", "HAL_ENROLL_KEY_FILE": str(keyfile), "RTSP_HOST": "127.0.0.1", "HAL_DATA_DIR": "/d"})
    assert (legacy.url, legacy.enroll_key, legacy.rtsp_host, legacy.data_dir, legacy.service_name) == ("http://a:1", "from-file", "127.0.0.1", "/d", "svc")
    new = Settings.from_env("svc", {"VIGIORA_URL": "http://a:1", "VIGIORA_ADDON_URL": "http://b:2", "HAL_ENROLL_KEY": "old",
                                    "VIGIORA_ADDON_ENROLL_KEY": "new", "VIGIORA_ADDON_SERVICE_NAME": "named", "VIGIORA_ADDON_VERIFY_TLS": "0"})
    assert (new.url, new.enroll_key, new.service_name, new.verify_tls) == ("http://b:2", "new", "named", False)
    assert Settings.from_env("svc", {}).url == "http://127.0.0.1:8080"
