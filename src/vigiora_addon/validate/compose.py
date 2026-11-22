"""Rules 5 and 6 of add-on-manifest-v1.md on compose.yaml text. Port of compose.ts."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

import yaml

from .manifest import PINNED_IMAGE_RE, UNDEF, is_rec
from .problems import Problem
from .yamlload import load_yaml, yaml_error_line

_TRUTHY = {"true", "yes", "on", "y", "1"}
#: Host paths a container must not see (the path itself or anything below it).
SENSITIVE_HOST_PATHS = ("/var/run", "/run", "/var/lib/docker", "/proc", "/sys", "/etc", "/dev")
EXTRA_KEYS = ("cap_add", "devices", "security_opt", "volumes_from", "device_cgroup_rules")
_SOCK = re.compile(r"docker\.sock", re.I)


def _truthy(v: Any) -> bool:
    """Docker accepts several spellings for true; so do we, in any case, as text or as a YAML boolean or 1."""
    if v is True:
        return True
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == 1
    return isinstance(v, str) and v.strip().lower() in _TRUTHY


def _is_host(v: Any) -> bool:
    return isinstance(v, str) and v.strip().lower() == "host"


def _normalize_path(p: str) -> str:
    absolute = p.startswith("/")
    out: list[str] = []
    for seg in p.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if out and out[-1] != "..":
                out.pop()
            elif not absolute:
                out.append("..")
        else:
            out.append(seg)
    return ("/" if absolute else "") + "/".join(out)


def sensitive_source(source: str) -> str | None:
    """Why a host path used as a mount source is not allowed, or None."""
    s = source.strip()
    if s == "":
        return None
    if s.startswith("~"):
        return "a path in a home directory"
    n = _normalize_path(s)
    if not s.startswith("/"):
        return "a path outside the repository" if n == ".." or n.startswith("../") else None
    if n == "/":
        return 'the host root "/"'
    for bad in SENSITIVE_HOST_PATHS:
        if n == bad or n.startswith(bad + "/"):
            return f'"{bad}" on the host'
        if bad.startswith(n + "/"):
            return f'"{n}", which contains "{bad}"'
    return None


def _mount_sources(v: Any) -> list[str]:
    if isinstance(v, str):
        return [v.split(":")[0]]
    if is_rec(v):
        return [v["source"]] if isinstance(v.get("source"), str) else []
    return []


def _non_empty(v: Any) -> bool:
    if isinstance(v, list):
        return len(v) > 0
    if is_rec(v):
        return len(v) > 0
    return v is not None and v is not False and v != ""


def _env_files_outside_repo(v: Any) -> list[str]:
    items = [v] if isinstance(v, str) else v if isinstance(v, list) else []
    out = []
    for e in items:
        path = e if isinstance(e, str) else e.get("path") if is_rec(e) and isinstance(e.get("path"), str) else ""
        if path and (path.startswith("/") or path.startswith("~") or _normalize_path(path).startswith("..")):
            out.append(path)
    return out


def _dollar_paths(v: Any, path: str, out: list[str]) -> None:
    def bad(t: str) -> bool:
        return "$" in t.replace("$$", "")

    if isinstance(v, str):
        if bad(v):
            out.append(path)
    elif isinstance(v, list):
        for i, x in enumerate(v):
            _dollar_paths(x, f"{path}[{i}]", out)
    elif is_rec(v):
        for k, x in v.items():
            ks = str(k)
            if bad(ks):
                out.append(f"{path}.{ks}")
            _dollar_paths(x, f"{path}.{ks}" if path else ks, out)


@dataclass
class ComposeFacts:
    """What the compose file really asks for, read from the file whatever the manifest claims."""

    images: list[str] = field(default_factory=list)
    build_services: list[str] = field(default_factory=list)
    privileged: bool = False
    host_network: bool = False
    #: Which of cap_add, devices, security_opt, volumes_from, device_cgroup_rules, env_file (outside the repo) are used.
    extras: list[str] = field(default_factory=list)


def compose_facts(text: str) -> ComposeFacts:
    """Never raises; a file it cannot read gives an empty result."""
    try:
        data = load_yaml(text)
    except Exception:  # noqa: BLE001 - mirrors the TypeScript catch-all
        return ComposeFacts()
    if not is_rec(data) or not is_rec(data.get("services")):
        return ComposeFacts()
    f = ComposeFacts()
    for name, raw in data["services"].items():
        if not is_rec(raw):
            continue
        if isinstance(raw.get("image"), str):
            f.images.append(raw["image"])
        if raw.get("build") is not None and raw.get("build") is not False and "build" in raw:
            f.build_services.append(name)
        if _truthy(raw.get("privileged")):
            f.privileged = True
        if _is_host(raw.get("network_mode")):
            f.host_network = True
        for k in EXTRA_KEYS:
            if _non_empty(raw.get(k)):
                f.extras.append(f"{name}: {k}")
        if _env_files_outside_repo(raw.get("env_file")):
            f.extras.append(f"{name}: env_file")
    return f


def check_compose(text: str, manifest: dict, compose_path: str) -> tuple[list[Problem], ComposeFacts | None]:
    """Rules 5 and 6 against the manifest the file belongs to. `compose_path` is only used for the problem paths."""
    problems: list[Problem] = []

    def add(path: str, message: str) -> None:
        problems.append(Problem(path, message))

    try:
        data = load_yaml(text)
    except yaml.YAMLError as e:
        line = yaml_error_line(e)
        msg = (getattr(e, "problem", None) or str(e)).split("\n")[0]
        return [Problem(compose_path, f"The compose file is not valid YAML{f' (line {line})' if line else ''}: {msg}")], None
    except (ValueError, RecursionError) as e:
        return [Problem(compose_path, f"The compose file could not be read: {str(e).splitlines()[0] if str(e) else 'error'}")], None
    if not is_rec(data) or not is_rec(data.get("services")) or len(data["services"]) == 0:
        return [Problem(compose_path, 'The compose file must have a "services:" section with at least one service.')], None
    if "include" in data:
        add(compose_path, 'The compose file uses "include:", which pulls in files Vigiora does not read. Put everything in this one file.')

    dollars: list[str] = []
    _dollar_paths(data, "", dollars)
    for p in dollars[:20]:
        add(f"{compose_path}{f' ({p})' if p else ''}",
            'The compose file uses a "$" variable. Variables are resolved on the server, so they could hide what runs. '
            'Write the real value (use "$$" for a literal dollar sign).')

    run = manifest["run"]
    images: list[str] = []
    build_services: list[str] = []
    declared = set(run.get("images") or [])
    privileged_ok = run.get("privileged") is True

    for name, svc in data["services"].items():
        where = f'{compose_path} (service "{name}")'
        if not is_rec(svc):
            add(where, f'Service "{name}" must be a mapping.')
            continue
        image = svc.get("image", UNDEF)
        has_build = "build" in svc and svc["build"] is not None and svc["build"] is not False
        if has_build:
            build_services.append(name)
        if isinstance(image, str):
            images.append(image)
        if image is not UNDEF and not isinstance(image, str):
            add(where, f'The image of service "{name}" must be text.')

        if run.get("source") == "image":
            if has_build:
                add(where, f'Service "{name}" has a "build:" but the manifest says run.source is "image". Use pinned images only, or set run.source to "build".')
            if not isinstance(image, str):
                if not has_build:
                    add(where, f'Service "{name}" has no "image:". With run.source "image" every service needs a digest-pinned image.')
            elif re.search(r"\$\{?[A-Za-z_]", image):
                add(where, f'The image of service "{name}" uses a variable. Write the full image name with its @sha256 digest.')
            elif not PINNED_IMAGE_RE.fullmatch(image):
                add(where, f'The image "{image}" of service "{name}" is not pinned by digest (@sha256:...).')
            elif image not in declared:
                add(where, f'The image "{image}" is used here but is not listed in run.images of the manifest.')
        elif isinstance(image, str) and not has_build and not PINNED_IMAGE_RE.fullmatch(image):
            add(where, f'The image "{image}" of service "{name}" is not pinned by digest. With run.source "build", an image without "build:" must be pinned (@sha256:...).')

        if _is_host(svc.get("pid")):
            add(where, f'Service "{name}" uses "pid: host", which is not allowed.')
        if _is_host(svc.get("ipc")):
            add(where, f'Service "{name}" uses "ipc: host", which is not allowed.')
        if _is_host(svc.get("userns_mode")):
            add(where, f'Service "{name}" uses "userns_mode: host", which is not allowed.')
        if _truthy(svc.get("privileged")) and not privileged_ok:
            add(where, f'Service "{name}" sets "privileged" but the manifest says run.privileged is false.')
        if _is_host(svc.get("network_mode")) and run.get("network") != "host":
            add(where, f'Service "{name}" uses "network_mode: host" but the manifest says run.network is "{run.get("network")}".')
        ext = svc.get("extends")
        if is_rec(ext) and "file" in ext:
            add(where, f'Service "{name}" extends a service from another file, which Vigiora does not read.')
        if not privileged_ok:
            for k in EXTRA_KEYS:
                if _non_empty(svc.get(k)):
                    add(where, f'Service "{name}" uses "{k}", which needs elevated access. Remove it, or declare run.privileged: true so the reviewer looks at it.')
            if _env_files_outside_repo(svc.get("env_file")):
                add(where, f'Service "{name}" reads an "env_file" from outside the repository. Remove it, or declare run.privileged: true so the reviewer looks at it.')

        vols = svc.get("volumes") if isinstance(svc.get("volumes"), list) else []
        for v in vols:
            allp = _mount_sources(v) + ([v["target"]] if is_rec(v) and isinstance(v.get("target"), str) else [])
            if (isinstance(v, str) and _SOCK.search(v)) or any(_SOCK.search(x) for x in allp):
                add(where, f'Service "{name}" mounts the Docker socket, which is not allowed.')
                continue
            for src in _mount_sources(v):
                why = sensitive_source(src)
                if why:
                    add(where, f'Service "{name}" mounts {why} ({src}), which is not allowed.')

    vols_top = data.get("volumes")
    if is_rec(vols_top):
        for vname, d in vols_top.items():
            dev = d["driver_opts"].get("device") if is_rec(d) and is_rec(d.get("driver_opts")) else None
            if isinstance(dev, str):
                why = sensitive_source(dev) or ("the Docker socket" if _SOCK.search(dev) else None)
                if why:
                    add(f'{compose_path} (volume "{vname}")', f'Volume "{vname}" points at {why} ({dev}), which is not allowed.')

    if run.get("source") == "build" and not build_services:
        add(compose_path, 'The manifest says run.source is "build", so the compose file needs a service with a "build:" section.')
    facts = compose_facts(text)
    facts.images, facts.build_services = images, build_services
    return problems, facts
