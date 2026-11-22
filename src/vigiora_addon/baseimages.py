"""ONBUILD in the base images of a build add-on, checked with the local Docker.

An image's config can carry ONBUILD instructions, which BuildKit runs at the start of any build FROM that image, outside
the Dockerfile subset the rules allow. The Vigiora server checks every external FROM image before it builds, and the
cloud review reads the registries; this module does the same with Docker on the author's machine, only when Docker is
there. `docker buildx imagetools inspect --raw` lists the platforms of an image but cannot read a config blob, so the
config comes from `docker image inspect` (the platform of this machine): the image must be on this machine, which
`--pull-bases` allows the check to do.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable

from .validate.compose import dockerfile_paths
from .validate.dockerfile import check_dockerfile

Run = Callable[..., "subprocess.CompletedProcess[str]"]


@dataclass
class BaseImageResult:
    problems: list[tuple[str, str]]  # (Dockerfile path, sentence)
    #: What could not be checked here, as short phrases for the "Not checked here" line.
    not_checked: list[str]


def _run(args: list[str], timeout: int) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)


def docker_available(run: Run = _run) -> bool:
    if shutil.which("docker") is None:
        return False
    try:
        return run(["docker", "version", "--format", "{{.Server.Version}}"], timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _onbuild(run: Run, image: str) -> tuple[str, str]:
    """('ok'|'onbuild'|'absent'|'unreadable', detail) for an image that may be on this machine."""
    try:
        r = run(["docker", "image", "inspect", "-f", "{{json .Config.OnBuild}}", image], timeout=60)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "unreadable", str(e)
    if r.returncode != 0:
        return "absent", (r.stderr or "").strip()
    try:
        v = json.loads(r.stdout.strip() or "null")
    except ValueError:
        return "unreadable", "docker printed something that is not JSON"
    if v is None or v == []:
        return "ok", ""
    return ("onbuild", "") if isinstance(v, list) else ("unreadable", "OnBuild has an unexpected shape")


def check_base_images(files: dict[str, bytes], manifest: dict, pull: bool = False, run: Run = _run) -> BaseImageResult:
    """The ONBUILD problems of a build add-on's base images; run only after the Dockerfile rules accepted the files."""
    res = BaseImageResult([], [])
    if manifest["run"].get("source") != "build":
        return res
    compose = files.get(manifest["run"]["compose"])
    if compose is None:
        return res
    first: dict[str, str] = {}
    for path in dockerfile_paths(compose.decode("utf-8", "replace"), manifest["run"]["compose"]):
        data = files.get(path)
        if data is None:
            continue
        for image in check_dockerfile(data).bases:
            first.setdefault(image, path)
    if not first:
        return res
    if not docker_available(run):
        res.not_checked.append("base images' ONBUILD")
        return res
    for image, path in first.items():
        state, detail = _onbuild(run, image)
        if state == "absent" and pull:
            try:
                p = run(["docker", "pull", "--quiet", image], timeout=900)
            except (OSError, subprocess.TimeoutExpired) as e:
                state, detail = "unreadable", str(e)
            else:
                state, detail = ("unreadable", (p.stderr or "").strip()) if p.returncode != 0 else _onbuild(run, image)
        if state == "ok":
            continue
        where = f"The base image {image}"
        if state == "onbuild":
            res.problems.append((path, f"{where} has ONBUILD instructions. They run at the start of any build from it, outside what the Dockerfile rules and the reviewer read. Use a base image without ONBUILD."))
        elif state == "absent":
            res.not_checked.append(f"base images' ONBUILD ({image} is not on this machine; run with --pull-bases to pull it)")
        else:
            res.problems.append((path, f"{where} could not be checked for ONBUILD instructions ({detail or 'unreadable'}). An image that cannot be read is not accepted."))
    return res
