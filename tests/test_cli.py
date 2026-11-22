import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from vigiora_addon import Client, RetryPolicy
from vigiora_addon.cli import main

TEMPLATE_REPO = Path(__file__).resolve().parents[2] / "vigiora-addon-template"


@pytest.fixture
def new_addon(tmp_path):
    dst = tmp_path / "plate-counter"
    assert main(["new", str(dst)]) == 0
    return dst


def test_new_creates_a_valid_repository_with_the_names_changed(new_addon, capsys):
    assert (new_addon / "src" / "plate_counter" / "__main__.py").is_file()
    assert not (new_addon / "src" / "hello_addon").exists()
    manifest = (new_addon / "vigiora-addon.yaml").read_text()
    assert "id: plate-counter" in manifest and "name: Plate Counter" in manifest and "hello" not in manifest.split("summary:")[0]
    assert 'ADDON_ID = "plate-counter"' in (new_addon / "src/plate_counter/__main__.py").read_text()
    assert "hello-addon" not in (new_addon / "compose.yaml").read_text()
    assert (new_addon / "images" / "icon.png").read_bytes()[:4] == b"\x89PNG"
    assert main(["validate", str(new_addon)]) == 0
    assert "OK: plate-counter 0.1.0" in capsys.readouterr().out
    assert (new_addon / ".gitignore").is_file() and (new_addon / ".dockerignore").is_file()
    assert not (new_addon / "dot.gitignore").exists()


def test_new_refuses_a_bad_id_and_a_full_folder(tmp_path, capsys):
    assert main(["new", str(tmp_path / "X"), "--id", "X"]) == 2
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "f").write_text("x")
    assert main(["new", str(tmp_path / "full"), "--id", "fine-id"]) == 2
    assert "not empty" in capsys.readouterr().err


def test_new_with_name_and_id(tmp_path):
    assert main(["new", str(tmp_path / "d"), "--id", "gate-watch", "--name", "Gate Watch"]) == 0
    assert "name: Gate Watch" in (tmp_path / "d" / "vigiora-addon.yaml").read_text()


def test_validate_reports_every_problem_and_fails(new_addon, capsys):
    (new_addon / "images" / "icon.png").unlink()
    m = new_addon / "vigiora-addon.yaml"
    m.write_text(m.read_text().replace("version: 0.1.0", "version: one").replace("network: outbound", "network: lan"))
    assert main(["validate", str(new_addon)]) == 1
    out = capsys.readouterr().out
    assert "images/icon.png" in out and "version" in out and "run.network" in out and "3 problems" in out


def test_validate_json(new_addon, capsys):
    (new_addon / "compose.yaml").write_text((new_addon / "compose.yaml").read_text().replace("restart: unless-stopped", "restart: unless-stopped\n    privileged: true"))
    assert main(["validate", str(new_addon), "--json"]) == 1
    d = json.loads(capsys.readouterr().out)
    assert d["ok"] is False and "privileged" in d["problems"][0]["message"] and "the compose file sets privileged" in d["reviewer_flags"]


def test_validate_flags_paths_on_the_machine_and_graphics_cards_to_the_reviewer(new_addon, capsys):
    m = new_addon / "vigiora-addon.yaml"
    m.write_text(m.read_text().replace("privileged: false", "privileged: true").replace("  # gpu:", "  gpu: {required: true}\n  # gpu:", 1))
    c = new_addon / "compose.yaml"
    c.write_text(c.read_text().replace("restart: unless-stopped", "restart: unless-stopped\n    gpus: all").replace("      - addon-state:/data", "      - addon-state:/data\n      - /srv/plates:/plates"))
    assert main(["validate", str(new_addon), "--json"]) == 0
    flags = json.loads(capsys.readouterr().out)["reviewer_flags"]
    assert "compose: mounts /srv/plates" in flags and "compose: asks for a graphics card" in flags


def test_validate_warns_about_a_reserved_id(new_addon, capsys):
    m = new_addon / "vigiora-addon.yaml"
    m.write_text(m.read_text().replace("id: plate-counter", "id: hal-counter"))
    assert main(["validate", str(new_addon)]) == 0  # warnings do not fail the check
    assert "reserved" in capsys.readouterr().out


def test_validate_refuses_a_missing_dockerfile_and_an_unpinned_base_image(new_addon, capsys):
    df = new_addon / "Dockerfile"
    text = df.read_text()
    df.unlink()
    assert main(["validate", str(new_addon)]) == 1
    assert 'Dockerfile Dockerfile that service "plate-counter" builds is not in the repository' in capsys.readouterr().out
    df.write_text(text.replace("FROM python:3.12-slim-bookworm@sha256:", "FROM python:3.12-slim-bookworm\n#@sha256:"))
    assert main(["validate", str(new_addon)]) == 1
    assert "is not pinned by digest" in capsys.readouterr().out
    assert main(["validate", str(new_addon), "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["problems"][0]["path"] == "Dockerfile"


def test_validate_flags_privileged_for_the_reviewer(new_addon, capsys):
    m = new_addon / "vigiora-addon.yaml"
    m.write_text(m.read_text().replace("privileged: false", "privileged: true").replace("network: outbound", "network: host"))
    assert main(["validate", str(new_addon)]) == 0
    out = capsys.readouterr().out
    assert "run.privileged is true" in out and "run.network is host" in out


def test_validate_ignores_files_the_cloud_ignores(new_addon):
    (new_addon / "images" / "notes.svg").write_text("<svg/>")
    (new_addon / "src" / "big.bin").write_bytes(b"0" * 10_000_000)
    assert main(["validate", str(new_addon)]) == 0


def test_validate_missing_directory(tmp_path, capsys):
    assert main(["validate", str(tmp_path / "nope")]) == 2


def test_run_fake_prints_an_environment_that_works(tmp_path):
    p = subprocess.Popen([sys.executable, "-m", "vigiora_addon.cli", "run-fake", "--cameras", "3", "--service", "demo-addon"],
                         stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
    try:
        env = {}
        for line in p.stdout:
            m = re.match(r"export (\w+)=(.*)", line)
            if m:
                env[m[1]] = m[2]
            if line.startswith("Press Ctrl-C"):
                break
        assert env["VIGIORA_ADDON_URL"].startswith("http://127.0.0.1:") and env["VIGIORA_ADDON_SERVICE_NAME"] == "demo-addon"
        c = Client.from_env("x", env=env, retry=RetryPolicy(attempts=2, base_sec=0.05))
        c.ensure_enrolled()
        assert c.assignments() == [1, 2, 3]
        c.post_event("hello", monitor_id=1, payload={"n": 1})
        deadline = time.time() + 5
        seen = ""
        while time.time() < deadline and "label='hello'" not in seen:
            seen += p.stdout.readline()
        assert "event   demo-addon  camera=1  label='hello'" in seen
    finally:
        p.send_signal(signal.SIGINT)
        p.wait(timeout=10)


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and "vigiora-addon-kit 0.2.0" in capsys.readouterr().out


@pytest.mark.skipif(not TEMPLATE_REPO.is_dir(), reason="the template repository is not next to this one")
def test_bundled_template_is_the_template_repository():
    bundled = Path(__file__).resolve().parents[1] / "src" / "vigiora_addon" / "_template"
    skip = {".git", ".venv", "__pycache__", ".pytest_cache", ".vigiora-addon-data", "secrets"}
    def files(root):
        return {p.relative_to(root).as_posix().replace("dot.", ".") if p.parent == root else p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*")
                if p.is_file() and not (set(p.relative_to(root).parts) & skip) and not any(x.endswith(".egg-info") for x in p.relative_to(root).parts)}
    assert files(bundled) == files(TEMPLATE_REPO), "run: python tools/sync_template.py"
