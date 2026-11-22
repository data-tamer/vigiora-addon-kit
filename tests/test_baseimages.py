import json
import subprocess

from vigiora_addon.baseimages import check_base_images, docker_available
from vigiora_addon.cli import main

D = "a" * 64
IMG = f"python:3.12-slim-bookworm@sha256:{D}"
MANIFEST = {"run": {"source": "build", "compose": "compose.yaml"}}
FILES = {"compose.yaml": b"services:\n  app:\n    build: .\n", "Dockerfile": f"FROM {IMG}\nCOPY . /app\n".encode()}


class FakeDocker:
    """A scripted `docker`: local images by reference -> their OnBuild; pulls add `pullable` images."""

    def __init__(self, local=None, pullable=None, up=True):
        self.local = dict(local or {})
        self.pullable = dict(pullable or {})
        self.up = up
        self.calls = []

    def __call__(self, args, timeout):
        self.calls.append(args)
        cp = lambda rc, out="", err="": subprocess.CompletedProcess(args, rc, out, err)  # noqa: E731
        if args[1] == "version":
            return cp(0, "29.0") if self.up else cp(1, "", "daemon down")
        if args[1:3] == ["image", "inspect"]:
            ref = args[-1]
            return cp(0, json.dumps(self.local[ref])) if ref in self.local else cp(1, "", "No such image")
        if args[1] == "pull":
            ref = args[-1]
            if ref in self.pullable:
                self.local[ref] = self.pullable[ref]
                return cp(0)
            return cp(1, "", "manifest unknown")
        raise AssertionError(args)


def with_docker(monkeypatch):
    import vigiora_addon.baseimages as b

    monkeypatch.setattr(b.shutil, "which", lambda name: "/usr/bin/docker")


def test_without_docker_it_says_what_was_not_checked(monkeypatch):
    r = check_base_images(FILES, MANIFEST)
    assert r.problems == [] and r.not_checked == ["base images' ONBUILD"]


def test_an_image_without_onbuild_passes_and_one_with_it_is_a_problem_on_its_dockerfile(monkeypatch):
    with_docker(monkeypatch)
    ok = check_base_images(FILES, MANIFEST, run=FakeDocker(local={IMG: None}))
    assert ok.problems == [] and ok.not_checked == []
    assert check_base_images(FILES, MANIFEST, run=FakeDocker(local={IMG: []})).problems == []
    bad = check_base_images(FILES, MANIFEST, run=FakeDocker(local={IMG: ["RUN echo hi"]}))
    assert len(bad.problems) == 1 and bad.problems[0][0] == "Dockerfile" and IMG in bad.problems[0][1] and "ONBUILD" in bad.problems[0][1]


def test_an_image_not_on_this_machine_is_not_pulled_without_the_flag(monkeypatch):
    with_docker(monkeypatch)
    d = FakeDocker(pullable={IMG: None})
    r = check_base_images(FILES, MANIFEST, run=d)
    assert r.problems == [] and "--pull-bases" in r.not_checked[0]
    assert not any(c[1] == "pull" for c in d.calls)
    d = FakeDocker(pullable={IMG: ["RUN x"]})
    r = check_base_images(FILES, MANIFEST, pull=True, run=d)
    assert any(c[1] == "pull" for c in d.calls) and len(r.problems) == 1
    assert check_base_images(FILES, MANIFEST, pull=True, run=FakeDocker(pullable={IMG: None})).problems == []


def test_an_image_that_cannot_be_pulled_is_a_problem_not_a_pass(monkeypatch):
    with_docker(monkeypatch)
    r = check_base_images(FILES, MANIFEST, pull=True, run=FakeDocker())
    assert len(r.problems) == 1 and "could not be checked" in r.problems[0][1] and "manifest unknown" in r.problems[0][1]


def test_a_daemon_that_is_down_counts_as_no_docker(monkeypatch):
    with_docker(monkeypatch)
    assert docker_available(FakeDocker(up=False)) is False
    assert check_base_images(FILES, MANIFEST, run=FakeDocker(up=False)).not_checked == ["base images' ONBUILD"]


def test_only_build_add_ons_with_external_bases(monkeypatch):
    with_docker(monkeypatch)
    d = FakeDocker()
    assert check_base_images(FILES, {"run": {"source": "image", "compose": "compose.yaml"}}, run=d).problems == []
    files = {**FILES, "Dockerfile": b"FROM scratch\nCOPY . /app\n"}
    assert check_base_images(files, MANIFEST, run=d).not_checked == []
    assert d.calls == []


def test_the_cli_lists_it_as_not_checked_without_docker(tmp_path, capsys):
    dst = tmp_path / "a-b"
    assert main(["new", str(dst)]) == 0
    capsys.readouterr()
    assert main(["validate", str(dst)]) == 0
    assert "base images' ONBUILD" in capsys.readouterr().out
    assert main(["validate", str(dst), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["not_checked"] == ["base images' ONBUILD"]


def test_the_cli_fails_on_onbuild_and_accepts_pull_bases(tmp_path, capsys, monkeypatch):
    import vigiora_addon.baseimages as b

    dst = tmp_path / "a-b"
    assert main(["new", str(dst)]) == 0
    with_docker(monkeypatch)
    img = next(l.split()[1] for l in (dst / "Dockerfile").read_text().splitlines() if l.startswith("FROM "))
    d = FakeDocker(pullable={img: ["RUN echo x"]})
    monkeypatch.setattr(b, "_run", d)
    monkeypatch.setattr(b.check_base_images, "__defaults__", (False, d))
    capsys.readouterr()
    assert main(["validate", str(dst), "--pull-bases"]) == 1
    out = capsys.readouterr().out
    assert "problem  Dockerfile:" in out and "ONBUILD" in out
