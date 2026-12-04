import pytest

from vigiora_addon import progress as P


def test_build_checks_stage_and_unit_and_trims():
    p = P.build("downloading_model", done=10.7, total=100, detail="x" * 200, eta_s=12.4)
    assert p == {"stage": "downloading_model", "ready": False, "detail": "x" * 80, "unit": "bytes",
                 "done": 10, "total": 100, "eta_s": 12}
    with pytest.raises(ValueError):
        P.build("brewing")
    with pytest.raises(ValueError):
        P.build("starting", done=1, unit="parsecs")
    assert P.build("starting", error="e" * 500)["error"] == "e" * 200


def test_eta_from_rate():
    t = [0.0]
    e = P.Eta(clock=lambda: t[0])
    assert e.update(0, 100) is None
    t[0] = 10
    assert e.update(20, 100) == pytest.approx(40)       # 2 per second, 80 left
    t[0] = 20
    assert e.update(20, 100) == pytest.approx(80)       # slower on average: 1 per second


def test_track_folder_reports_bytes(tmp_path):
    seen = []
    with P.track_folder(seen.append, tmp_path / "m", 1000, detail="Depth", every_s=0.05):
        (tmp_path / "m").mkdir()
        (tmp_path / "m" / "a.incomplete").write_bytes(b"0" * 600)
        import time
        time.sleep(0.2)
    assert seen[0]["done"] == 0 and seen[0]["total"] == 1000 and seen[0]["detail"] == "Depth"
    assert seen[-1]["done"] == 600 and seen[-1]["stage"] == "downloading_model"


def test_client_sends_progress_with_heartbeats(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    c.progress("downloading_model", done=5, total=10, detail="Depth")
    c.progress("downloading_model", done=6, total=10)          # within 3 s, same stage: not posted
    c.progress("loading_model")                                # stage changed: posted
    c.heartbeat(extra={"cameras": 1})                          # carries the latest progress
    c.ready()
    c.failed("not enough GPU memory")
    bodies = [m["body"]["extra"]["progress"] for m in fake_vigiora.metrics]
    assert [b["stage"] for b in bodies] == ["downloading_model", "loading_model", "loading_model", "loading_model", "loading_model"]
    assert bodies[0]["done"] == 5 and fake_vigiora.metrics[2]["body"]["extra"]["cameras"] == 1
    assert bodies[3] == {"stage": "loading_model", "ready": True}
    assert bodies[4]["error"] == "not enough GPU memory" and bodies[4]["ready"] is False


def test_heartbeat_without_progress_is_unchanged(fake_vigiora, make_client):
    c = make_client()
    c.ensure_enrolled()
    c.heartbeat()
    assert "extra" not in fake_vigiora.metrics[0]["body"]


def test_download_model_retries_a_stalled_download_without_xet(monkeypatch, tmp_path):
    import subprocess
    import sys
    import types
    hub = types.ModuleType("huggingface_hub"); hub.constants = types.SimpleNamespace(HF_HUB_CACHE=str(tmp_path))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", hub.constants)
    monkeypatch.setattr(P, "hf_repo_bytes", lambda repo, rev=None: 1000)
    calls = []
    real = subprocess.Popen

    def fake_popen(args, env=None, **kw):
        calls.append(env.get("HF_HUB_DISABLE_XET"))
        if len(calls) == 1:   # first try: hangs with no bytes
            return real([sys.executable, "-c", "import time; time.sleep(30)"], **kw)
        folder = tmp_path / "models--org--m"; folder.mkdir(exist_ok=True); (folder / "w").write_bytes(b"0" * 1000)
        return real([sys.executable, "-c", f"print({str(folder)!r})"], **kw)

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    seen = []
    path = P.download_model(seen.append, "org/m", stall_s=0.3, every_s=0.1)
    assert path.endswith("models--org--m")
    assert calls == [None, "1"]                       # the retry runs without hf-xet
    assert any("retry 1" in s.get("detail", "") for s in seen)


def test_download_model_gives_up_after_attempts(monkeypatch, tmp_path):
    import subprocess
    import sys
    import types
    hub = types.ModuleType("huggingface_hub"); hub.constants = types.SimpleNamespace(HF_HUB_CACHE=str(tmp_path))
    monkeypatch.setitem(sys.modules, "huggingface_hub", hub)
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants", hub.constants)
    monkeypatch.setattr(P, "hf_repo_bytes", lambda repo, rev=None: 0)
    real = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda args, env=None, **kw: real([sys.executable, "-c", "import time; time.sleep(30)"], **kw))
    with pytest.raises(RuntimeError, match="no new bytes"):
        P.download_model(lambda p: None, "org/m", stall_s=0.2, every_s=0.05, attempts=2)
