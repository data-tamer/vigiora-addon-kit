import time

import pytest

from vigiora_addon import (BatteryLow, NotAllowed, RateLimited, RobotBusy, RobotOffline, RobotUnsupported)
from vigiora_addon.robot import JOB_FINISHED, ROBOT_OFFLINE, ROBOT_ONLINE, WIFI_MOTION_ENDED, WIFI_MOTION_STARTED
from vigiora_addon.validate import validate_manifest_object

ROBOT = 7


@pytest.fixture
def robot(fake_vigiora, addon_client):
    fake_vigiora.add_robot(ROBOT)
    return addon_client.robot(ROBOT)


def test_state_reads_the_summary(robot):
    s = robot.state()
    assert s.online and s.firmware == "0.4.0" and not s.moving and not s.wifi_motion
    assert s.wifi_motion_score == 60.0 and s.driven_by is None


def test_robots_lists_only_assigned_robots(fake_vigiora, addon_client, robot):
    assert addon_client.robots() == [ROBOT]


def test_move_maps_forward_and_turn_to_tilt_and_pan(fake_vigiora, robot):
    robot.move(forward=0.5, turn=-2, ms=600)
    last = fake_vigiora.robot_log[-1]
    assert last["action"] == "ptz/actions/move"
    assert last["body"] == {"pan": -1.0, "tilt": 0.5, "duration_ms": 600}
    assert fake_vigiora.robot(ROBOT)["driven_by"] == "test-addon"
    with pytest.raises(ValueError):
        robot.drive(ms=6000)


def test_stop_light_camera_wifi_motion(fake_vigiora, robot):
    robot.drive(0.4)
    robot.stop()
    assert fake_vigiora.robot(ROBOT)["driven_by"] is None
    assert robot.light(True, level=80, seconds=20) == {"on": True, "level": 80, "remaining_s": 20}
    assert robot.camera(False)["paused_reason"] == "user"
    assert robot.set_wifi_motion(enabled=False)["enabled"] is False
    assert robot.sense(1)["result"]["wifi"]


def test_without_robot_access_it_is_not_allowed(fake_vigiora, robot):
    fake_vigiora.allow_robot(False)
    with pytest.raises(NotAllowed) as e:
        robot.drive()
    assert e.value.code == "not_allowed" and e.value.status == 403


def test_unassigned_robot_is_not_allowed(fake_vigiora, addon_client):
    fake_vigiora.add_robot(9, assign=False)
    with pytest.raises(NotAllowed):
        addon_client.robot(9).state()


def test_a_plain_camera_is_not_allowed_as_a_robot(addon_client):
    with pytest.raises(NotAllowed) as e:
        addon_client.robot(1).state()
    assert e.value.reason == "not_a_robot"


def test_other_v1_routes_are_not_allowed(addon_client):
    with pytest.raises(NotAllowed) as e:
        addon_client._request("GET", "/api/v1/cameras")
    assert e.value.reason == "not_robot_route"


def test_stop_by_someone_else_wins_for_a_few_seconds(fake_vigiora, robot):
    robot.drive(0.3)
    fake_vigiora.press_stop(ROBOT)
    with pytest.raises(RobotBusy) as e:
        robot.drive(0.3)
    assert e.value.reason == "stopped" and 0 < e.value.retry_after <= 3
    robot.stop()                                     # stops are never refused


def test_hold_move_sends_no_duration(fake_vigiora, robot):
    robot.move(forward=0.4, hold=True)
    assert fake_vigiora.robot_log[-1]["body"] == {"pan": 0.0, "tilt": 0.4, "hold": True}


def test_bluetooth_jobs_share_one_a_minute(fake_vigiora, addon_client, robot):
    addon_client.retry.attempts = 1
    fake_vigiora.job_seconds = 0.05
    robot.wait_job(robot.find_keyboards(), timeout=5, poll=0.05)
    with pytest.raises(RateLimited):
        robot.play_melody("C4:200")


def test_offline_robot(fake_vigiora, robot):
    fake_vigiora.set_robot(ROBOT, online=False)
    with pytest.raises(RobotOffline):
        robot.state()
    robot.stop()  # Stop always goes through


def test_moves_are_rate_limited(fake_vigiora, addon_client, robot):
    addon_client.retry.attempts = 1
    for _ in range(5):
        robot.turn(0.2, ms=100)
    with pytest.raises(RateLimited) as e:
        robot.turn(0.2, ms=100)
    assert 0 < e.value.retry_after <= 1


def test_melody_job_runs_and_finishes(fake_vigiora, robot):
    job = robot.play_melody("C4:300 E4:300")
    assert job.job_id and not job.finished
    with pytest.raises(RobotBusy) as e:
        robot.light(True)
    assert e.value.reason == "bluetooth" and e.value.job_id == job.job_id
    done = robot.wait_job(job, timeout=5, poll=0.05)
    assert done.status == "done" and done.result["events_sent"] == 4
    assert robot.state().online


def test_state_during_a_job_says_away(fake_vigiora, robot):
    fake_vigiora.job_seconds = 5
    robot.bluetooth_scan()
    s = robot.state()
    assert not s.online and s.bluetooth_away


def test_bluetooth_refusals(fake_vigiora, addon_client):
    fake_vigiora.add_robot(8, bluetooth=False)
    fake_vigiora.add_robot(9, low_battery=True)
    with pytest.raises(RobotUnsupported):
        addon_client.robot(8).bluetooth_scan()
    with pytest.raises(BatteryLow):
        addon_client.robot(9).play_melody("C4:200")


def test_snapshot_is_a_jpeg(robot):
    assert robot.snapshot()[:2] == b"\xff\xd8"


def test_watcher_yields_robot_events(fake_vigiora, addon_client, robot):
    w = addon_client.watch_robots(interval=0.01)
    assert w.poll_once() == []
    fake_vigiora.set_wifi_motion(ROBOT, True)
    ev = w.poll_once()
    assert [e.type for e in ev] == [WIFI_MOTION_STARTED] and ev[0].data["camera_id"] == ROBOT
    fake_vigiora.set_wifi_motion(ROBOT, False)
    assert [e.type for e in w.poll_once()] == [WIFI_MOTION_ENDED]
    job = robot.play_melody("C4:100")
    w.watch_job(ROBOT, job)
    assert [e.type for e in w.poll_once()] == [ROBOT_OFFLINE]
    time.sleep(0.4)
    assert sorted(e.type for e in w.poll_once()) == sorted([ROBOT_ONLINE, JOB_FINISHED])


def test_manifest_accepts_robot_control():
    m = {"permissions": {"scopes": ["robot:control"]}}
    probs = validate_manifest_object(m)
    assert not any("robot:control" in str(p) for p in probs)


def test_robot_state_body():
    from vigiora_addon.robot import RobotState
    b = {"model": "Vigiora Robot 01", "width_mm": 155, "camera_height_mm": 82, "measured": False}
    assert RobotState.from_json(1, {"online": True, "body": b}).body == b
    assert RobotState.from_json(1, {"online": True}).body is None
    assert RobotState.from_json(1, {"online": True, "body": "x"}).body is None
