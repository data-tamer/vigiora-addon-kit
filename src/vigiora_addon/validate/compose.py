"""The compose rules on compose.yaml text. Port of compose.ts in the cloud's packages/addon-manifest.

The rules are an allow-list: a key, a value form or a mount source that is not listed here is refused. They are
written without reference to code in the Vigiora server repository (docs/addons/compose-rules.md) and tested with
the shared cases in tests/compose-cases.json, which the server and the cloud pass too. Keep the three in step.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

import yaml

from .manifest import PINNED_IMAGE_RE, is_rec
from .problems import Problem
from .yamlload import load_yaml, yaml_error_line

_TRUTHY = {"true", "yes", "on", "y", "1"}
#: Host paths a container must not see (the path itself, anything below it, or a parent of it).
SENSITIVE_HOST_PATHS = ("/var/run", "/run", "/var/lib/docker", "/proc", "/sys", "/etc", "/dev")
#: Home folders no add-on may mount; checked here too, not only on a server.
PROTECTED_HOME_PATHS = ("/home", "/root", "/Users")
#: The folder (relative to the compose file) where an add-on may keep writable files on a bind mount.
DATA_DIR = "data"
EXTRA_KEYS = ("cap_add", "devices", "security_opt", "volumes_from", "device_cgroup_rules")

_SERVICE_KEYS_ALL = frozenset((
    "image", "build", "command", "entrypoint", "environment", "restart", "depends_on", "healthcheck", "volumes", "tmpfs",
    "ports", "expose", "networks", "network_mode", "user", "working_dir", "labels", "stop_grace_period", "stop_signal",
    "init", "read_only", "mem_limit", "mem_reservation", "cpus", "pids_limit", "shm_size", "ulimits", "logging",
    "platform", "hostname", "deploy",
))
_SERVICE_KEYS_GPU = frozenset(("gpus", "runtime"))
_SERVICE_KEYS_PRIVILEGED = frozenset(("privileged", "cap_add", "devices", "security_opt", "volumes_from", "device_cgroup_rules"))
_SERVICE_KEYS_NEVER = {
    "provider": "runs a provider plug-in on the machine",
    "post_start": "runs commands outside the image's normal start",
    "pre_stop": "runs commands outside the image's normal stop",
    "develop": "is for development (it syncs host files into the container)",
    "label_file": "reads a file Vigiora does not check",
    "env_file": "reads a file Vigiora does not check; write the values under environment:",
    "extends": "pulls in settings from elsewhere; write them in the service",
    "pid": "shares a process namespace",
    "ipc": "shares an IPC namespace",
    "userns_mode": "changes the user namespace",
    "cgroup": "shares a cgroup namespace",
    "uts": "shares the host name namespace",
    "cgroup_parent": "places the container in another cgroup",
}
_HOST_NAMESPACE_KEYS = frozenset(("pid", "ipc", "userns_mode", "cgroup", "uts"))
_BUILD_KEYS = frozenset(("context", "dockerfile", "args", "target"))
_HEALTHCHECK_KEYS = frozenset(("test", "interval", "timeout", "retries", "start_period", "start_interval", "disable"))
_LOGGING_DRIVERS = frozenset(("json-file", "local"))
_LIMITS_KEYS = frozenset(("cpus", "memory", "pids"))
_GPU_DEVICE_KEYS = frozenset(("driver", "count", "device_ids", "capabilities"))
_PORT_LONG_KEYS = frozenset(("target", "published", "host_ip", "protocol", "mode", "name", "app_protocol"))
_MOUNT_LONG_KEYS = frozenset(("type", "source", "target", "read_only", "bind", "volume", "tmpfs", "consistency"))
_WINDOWS_DRIVE = re.compile(r"^[A-Za-z]:[\\/]")
_PATH_START = re.compile(r"^[./~\\]")
_HAS_SLASH = re.compile(r"[/\\]")
_INT = re.compile(r"^[+-]?[0-9]+$")
_VAR_IN_IMAGE = re.compile(r"\$\{?[A-Za-z_]")


def _truthy(v: Any) -> bool:
    """Docker accepts several spellings for true; so do we, in any case, as text or as a YAML boolean or 1."""
    if v is True:
        return True
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == 1
    return isinstance(v, str) and v.strip().lower() in _TRUTHY


def _is_host(v: Any) -> bool:
    return isinstance(v, str) and v.strip().lower() == "host"


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _num(v: float) -> str:
    """A number the way JavaScript writes it."""
    if isinstance(v, float):
        if math.isnan(v):
            return "NaN"
        if math.isinf(v):
            return "Infinity" if v > 0 else "-Infinity"
        if v.is_integer():
            return str(int(v))
    return str(v)


def _show(v: Any) -> str:
    """A value in a message: text as it is, anything else as compact JSON (as JSON.stringify does)."""
    if isinstance(v, str):
        return v
    if _is_num(v):
        return _num(v)
    return json.dumps(v, separators=(",", ":"), ensure_ascii=False, default=str)


def _keys(v: Any) -> list[str]:
    return sorted(v) if is_rec(v) else []


def _stringify_keys(v: Any) -> Any:
    """Mapping keys are text, as in the cloud (a YAML key `1:` or `true:` is the text "1" or "true")."""
    if isinstance(v, dict):
        return {_key_text(k): _stringify_keys(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_stringify_keys(x) for x in v]
    return v


def _key_text(k: Any) -> str:
    if isinstance(k, str):
        return k
    if k is True or k is False:
        return "true" if k else "false"
    if k is None:
        return "null"
    if _is_num(k):
        return _num(k)
    return str(k)


def _normalize_path(p: str) -> str:
    """Collapse `.`, `..` and repeated slashes. A relative path stays relative; `..` above its start is kept."""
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


def _outside_repo(compose_path: str, rel: str) -> bool:
    """Whether the relative path `rel`, read from the compose file at `compose_path`, leaves the repository."""
    slash = compose_path.rfind("/")
    d = "." if slash < 0 else compose_path[:slash]
    p = _normalize_path(f"{d}/{rel}")
    return p == ".." or p.startswith("../") or p.startswith("/")


def _windows_path(s: str) -> bool:
    return bool(_WINDOWS_DRIVE.match(s)) or "\\" in s


def _is_path_source(s: str) -> bool:
    """Compose reads a short-syntax source as a host path when it starts with ".", "/", "~", a drive or a backslash, or holds a slash."""
    return bool(_PATH_START.match(s)) or _windows_path(s) or bool(_HAS_SLASH.search(s))


def sensitive_source(source: str, protected: Iterable[str] = ()) -> str | None:
    """Why an absolute host path may never be mounted (or a relative one leaves the repository), or None.

    Never: the host root, a sensitive system path, a home folder or one of `protected` (the server's own data and
    recordings, which only a server knows), equal, below, or a parent of one, compared without regard to case.
    """
    s = source.strip()
    if s == "":
        return None
    if s.startswith("~"):
        return "a path in a home directory"
    n = _normalize_path(s)
    if not s.startswith("/"):
        return "a path outside the repository" if n == ".." or n.startswith("../") else None
    low = n.lower()
    if low == "/":
        return 'the host root "/"'
    for bad in SENSITIVE_HOST_PATHS:
        if low == bad or low.startswith(bad + "/"):
            return f'"{bad}" on the host'
        if bad.startswith(low + "/"):
            return f'"{n}", which contains "{bad}"'
    for raw in (*protected, *PROTECTED_HOME_PATHS):
        p = _normalize_path(raw).lower()
        if p in ("", "/"):
            continue
        if low == p or low.startswith(p + "/") or p.startswith(low + "/"):
            return "data of the server or of the people who use it"
    return None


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
        for k in _keys(v):
            if bad(k):
                out.append(f"{path}.{k}")
            _dollar_paths(v[k], f"{path}.{k}" if path else k, out)


def _parse(text: str) -> tuple[Any, str | None]:
    """The compose file as plain values (keys as text), or a problem sentence."""
    try:
        return _stringify_keys(load_yaml(text)), None
    except yaml.YAMLError as e:
        line = yaml_error_line(e)
        msg = (getattr(e, "problem", None) or str(e)).split("\n")[0]
        return None, f"The compose file is not valid YAML{f' (line {line})' if line else ''}: {msg}"
    except (ValueError, RecursionError) as e:
        return None, f"The compose file could not be read: {str(e).splitlines()[0] if str(e) else 'error'}"


# ---- Reviewer facts

def _non_empty(v: Any) -> bool:
    if isinstance(v, (list, dict)):
        return len(v) > 0
    return v is not None and v is not False and v != ""


@dataclass
class ComposeFacts:
    """What the compose file really asks for, read from the file whatever the manifest claims."""

    images: list[str] = field(default_factory=list)
    build_services: list[str] = field(default_factory=list)
    privileged: bool = False
    host_network: bool = False
    #: Which of cap_add, devices, security_opt, volumes_from, device_cgroup_rules are used, as "service: key".
    extras: list[str] = field(default_factory=list)
    #: Absolute host paths mounted into a container, as "service: /path".
    absolute_mounts: list[str] = field(default_factory=list)
    #: The file asks for a graphics card (`gpus`, `runtime`, or a device reservation).
    gpu: bool = False


def _fact_mount_source(v: Any) -> str:
    if isinstance(v, str):
        s = v.strip()
        if _WINDOWS_DRIVE.match(s):
            i = s.find(":", 2)
            return s if i < 0 else s[:i]
        i = s.find(":")
        return "" if i < 0 else s[:i]
    if is_rec(v) and v.get("type", "bind") == "bind" and isinstance(v.get("source"), str):
        return v["source"].strip()
    return ""


def _asks_for_gpu(svc: dict) -> bool:
    if "gpus" in svc or "runtime" in svc:
        return True
    d = svc.get("deploy")
    res = d.get("resources") if is_rec(d) else None
    rv = res.get("reservations") if is_rec(res) else None
    devices = rv.get("devices") if is_rec(rv) else None
    return isinstance(devices, list) and len(devices) > 0


def compose_facts(text: str) -> ComposeFacts:
    """Never raises; a file it cannot read gives an empty result."""
    try:
        data, problem = _parse(text)
    except Exception:  # noqa: BLE001 - mirrors the TypeScript catch-all
        return ComposeFacts()
    if problem or not is_rec(data) or not is_rec(data.get("services")):
        return ComposeFacts()
    f = ComposeFacts()
    for name in _keys(data["services"]):
        raw = data["services"][name]
        if not is_rec(raw):
            continue
        if isinstance(raw.get("image"), str):
            f.images.append(raw["image"])
        if "build" in raw and raw["build"] is not None and raw["build"] is not False:
            f.build_services.append(name)
        if _truthy(raw.get("privileged")):
            f.privileged = True
        if _is_host(raw.get("network_mode")):
            f.host_network = True
        if _asks_for_gpu(raw):
            f.gpu = True
        for k in EXTRA_KEYS:
            if _non_empty(raw.get(k)):
                f.extras.append(f"{name}: {k}")
        if isinstance(raw.get("volumes"), list):
            for v in raw["volumes"]:
                src = _fact_mount_source(v)
                if src.startswith("/"):
                    f.absolute_mounts.append(f"{name}: {src}")
    return f


# ---- The rules

def _published_ports(v: list, bad) -> list[float]:
    """The host ports a service publishes, reporting entries that cannot be read."""
    out: list[float] = []

    def rng(raw: str) -> None:
        s = raw.strip()
        i = s.find("-")
        lo, hi = (s[:i], s[i + 1:]) if i >= 0 else (s, s)
        a = int(lo) if _INT.match(lo) else None
        b = int(hi) if _INT.match(hi) else None
        if a is None or b is None or a < 1 or b > 65535 or a > b or b - a > 100:
            bad(f'the host port "{s}" could not be read.')
            return
        out.extend(range(a, b + 1))

    for e in v:
        if _is_num(e):
            bad(f'port {_num(e)} is published on a random host port; publish it as "{_num(e)}:{_num(e)}".')
        elif isinstance(e, str):
            s = e.strip()
            slash = s.find("/")
            if slash >= 0:
                s = s[:slash]
            if s.startswith("["):
                j = s.find("]:")
                if j < 0:
                    bad(f'the port "{s}" could not be read.')
                    continue
                s = s[j + 2:]
            parts = s.split(":")
            if len(parts) == 1:
                bad(f'port {s} is published on a random host port; publish it as "{s}:{s}".')
            elif len(parts) == 2:
                rng(parts[0])
            elif len(parts) == 3:
                rng(parts[1])
            else:
                bad(f'the port "{s}" could not be read.')
        elif is_rec(e):
            p = e.get("published")
            if _is_num(p):
                out.append(float(math.trunc(p)) if isinstance(p, float) and math.isfinite(p) else p)
            elif isinstance(p, str):
                rng(p)
            elif p is None:
                bad('a port without "published" goes to a random host port; set it.')
            else:
                bad("a port entry could not be read.")
        else:
            bad("a port entry could not be read.")
    return out


@dataclass
class _Mount:
    type: str
    source: str
    target: str
    read_only: bool


def _parse_short_mount(raw: str) -> _Mount | None:
    """Reads "source:target[:options]" or "target". A Windows drive ("C:\\x" or "C:/x") is kept whole as the source."""
    s = raw.strip()
    if _WINDOWS_DRIVE.match(s):
        i = s.find(":", 2)
        if i < 0:
            return _Mount("bind", s, "", False)
        src, rest = s[:i], s[i + 1:]
    else:
        i = s.find(":")
        if i < 0:
            return _Mount("volume", "", s, False)  # anonymous volume
        src, rest = s[:i], s[i + 1:]
    parts = rest.split(":")
    if len(parts) > 2 or parts[0] == "":
        return None
    ms = _Mount("", src, parts[0], False)
    if len(parts) == 2:
        for o in parts[1].split(","):
            t = o.strip()
            if t in ("ro", "readonly"):
                ms.read_only = True
            elif t not in ("rw", "z", "Z", "nocopy", "consistent", "cached", "delegated", ""):
                return None
    ms.type = "bind" if _is_path_source(src) else "volume"
    return ms


class _Rules:
    def __init__(self, manifest: dict, compose_path: str, protected: Iterable[str], services: dict) -> None:
        self.m = manifest
        self.run = manifest["run"]
        self.cp = compose_path
        self.protected = tuple(protected)
        self.services = services
        self.volumes: set[str] = set()
        self.networks: set[str] = set()
        self.problems: list[Problem] = []

    def add(self, path: str, message: str) -> None:
        self.problems.append(Problem(path, message))

    def outside(self, rel: str) -> bool:
        return _outside_repo(self.cp, rel)

    def top_level(self, root: dict) -> None:
        for k in _keys(root):
            if k in ("services", "volumes", "networks") or k.startswith("x-"):
                continue
            if k == "include":
                self.add(self.cp, 'The compose file uses "include:", which pulls in files Vigiora does not read. Put everything in this one file.')
            else:
                self.add(self.cp, f'The compose file has a top-level "{k}" section, which add-ons may not use. Only services, volumes and networks are allowed.')
        vols = root.get("volumes")
        if vols is not None:
            if not is_rec(vols):
                self.add(self.cp, 'The top-level "volumes:" must be a mapping of volume names.')
            for name in _keys(vols):
                self.volumes.add(name)
                where = f'{self.cp} (volume "{name}")'
                d = vols[name]
                if d is None:
                    continue
                if not is_rec(d):
                    self.add(where, f'Volume "{name}" must be empty or a mapping.')
                    continue
                for k in _keys(d):
                    if k != "labels":
                        self.add(where, f'Volume "{name}" sets "{k}". An add-on\'s volume may only have labels: the server creates it for the add-on alone.')
        nets = root.get("networks")
        if nets is not None:
            if not is_rec(nets):
                self.add(self.cp, 'The top-level "networks:" must be a mapping of network names.')
            for name in _keys(nets):
                self.networks.add(name)
                where = f'{self.cp} (network "{name}")'
                d = nets[name]
                if d is None:
                    continue
                if not is_rec(d):
                    self.add(where, f'Network "{name}" must be empty or a mapping.')
                    continue
                for k in _keys(d):
                    if k == "internal":
                        if not isinstance(d[k], bool):
                            self.add(where, f'Network "{name}": internal must be true or false.')
                    else:
                        self.add(where, f'Network "{name}" sets "{k}". An add-on\'s network may only set internal: the server creates a plain network for the add-on alone.')

    def service(self, name: str, raw: Any) -> bool:
        """Checks one service; returns whether it builds."""
        where = f'{self.cp} (service "{name}")'
        if not is_rec(raw):
            self.add(where, f'Service "{name}" must be a mapping.')
            return False
        svc = raw
        m, run = self.m, self.run
        gpu = (m.get("hardware") or {}).get("gpu") is not None
        for k in _keys(svc):
            if k in _SERVICE_KEYS_ALL:
                continue
            if k in _SERVICE_KEYS_GPU:
                if not gpu:
                    self.add(where, f'Service "{name}" uses "{k}", which is for graphics cards. Declare hardware.gpu in the manifest so the server checks the machine has one.')
            elif k in _SERVICE_KEYS_PRIVILEGED:
                if k == "privileged" and not _truthy(svc[k]):
                    continue
                if not run.get("privileged"):
                    if k == "privileged":
                        self.add(where, f'Service "{name}" sets "privileged" but the manifest says run.privileged is false.')
                    else:
                        self.add(where, f'Service "{name}" uses "{k}", which needs elevated access. Remove it, or declare run.privileged: true so the reviewer looks at it.')
            elif k in _SERVICE_KEYS_NEVER:
                why = _SERVICE_KEYS_NEVER[k]
                if k in _HOST_NAMESPACE_KEYS and _is_host(svc[k]):
                    self.add(where, f'Service "{name}" uses "{k}: host", which is not allowed.')
                elif k == "extends" and is_rec(svc[k]) and "file" in svc[k]:
                    self.add(where, f'Service "{name}" extends a service from another file, which Vigiora does not read.')
                else:
                    self.add(where, f'Service "{name}" uses "{k}", which is not allowed: it {why}.')
            else:
                self.add(where, f'Service "{name}" uses "{k}", which add-ons may not use. See the list of allowed keys in the add-on documentation.')

        # image and build
        image = svc.get("image")
        image_is_str = isinstance(image, str)
        has_build = "build" in svc and svc["build"] is not None and svc["build"] is not False
        if "image" in svc and image is not None and not image_is_str:
            self.add(where, f'The image of service "{name}" must be text.')
        if has_build:
            self.build(name, where, svc["build"])
            if "image" in svc:
                self.add(where, f'Service "{name}" has both "build:" and "image:". Remove "image:": the server names the image it builds.')
        if run.get("source") == "image":
            if has_build:
                self.add(where, f'Service "{name}" has a "build:" but the manifest says run.source is "image". Use pinned images only, or set run.source to "build".')
            declared = set(run.get("images") or [])
            if not image_is_str:
                if not has_build:
                    self.add(where, f'Service "{name}" has no "image:". With run.source "image" every service needs a digest-pinned image.')
            elif _VAR_IN_IMAGE.search(image):
                self.add(where, f'The image of service "{name}" uses a variable. Write the full image name with its @sha256 digest.')
            elif not PINNED_IMAGE_RE.fullmatch(image):
                self.add(where, f'The image "{image}" of service "{name}" is not pinned by digest (@sha256:...).')
            elif image not in declared:
                self.add(where, f'The image "{image}" is used here but is not listed in run.images of the manifest.')
        elif not has_build:
            if not image_is_str:
                self.add(where, f'Service "{name}" has neither "build:" nor "image:".')
            elif not PINNED_IMAGE_RE.fullmatch(image):
                self.add(where, f'The image "{image}" of service "{name}" is not pinned by digest. With run.source "build", an image without "build:" must be pinned (@sha256:...).')

        if is_rec(svc.get("healthcheck")):
            for k in _keys(svc["healthcheck"]):
                if k not in _HEALTHCHECK_KEYS:
                    self.add(where, f'The healthcheck of service "{name}" uses "{k}", which add-ons may not use.')
        if "logging" in svc:
            lg = svc["logging"]
            if not is_rec(lg):
                self.add(where, f'The logging of service "{name}" must be a mapping.')
            for k in _keys(lg):
                if k == "driver":
                    d = lg[k]
                    if not isinstance(d, str) or d.strip() not in _LOGGING_DRIVERS:
                        self.add(where, f'Service "{name}" logs with the driver {_show(d)}; only "json-file" and "local" are allowed (others send the logs off the machine).')
                elif k != "options":
                    self.add(where, f'The logging of service "{name}" uses "{k}", which add-ons may not use.')
        if "deploy" in svc:
            self.deploy(name, where, svc["deploy"], gpu)
        if "gpus" in svc and gpu:
            g = svc["gpus"]
            if g != "all":
                if not isinstance(g, list):
                    self.add(where, f'The gpus of service "{name}" must be "all" or a list of devices.')
                else:
                    for d in g:
                        self.gpu_device(name, where, d)
        if "runtime" in svc and gpu:
            r = svc["runtime"]
            if not isinstance(r, str) or r.strip() != "nvidia":
                self.add(where, f'Service "{name}" uses the container runtime {_show(r)}; only "nvidia" is allowed.')
        if isinstance(svc.get("volumes_from"), list):
            for x in svc["volumes_from"]:
                ref = x.strip() if isinstance(x, str) else ""
                if ref.endswith(":ro"):
                    ref = ref[:-3]
                if ref.endswith(":rw"):
                    ref = ref[:-3]
                if ref not in self.services:
                    self.add(where, f'Service "{name}" takes the volumes of "{ref}", which is not a service of this file.')
        self.network(name, where, svc)
        self.ports(name, where, svc.get("ports"))
        if svc.get("volumes") is not None:
            if not isinstance(svc["volumes"], list):
                self.add(where, f'The volumes of service "{name}" must be a list.')
            else:
                for e in svc["volumes"]:
                    self.mount(name, where, e)
        return has_build

    def build(self, name: str, where: str, b: Any) -> None:
        ctx = "."
        if isinstance(b, str):
            ctx = b
        elif is_rec(b):
            for k in _keys(b):
                if k not in _BUILD_KEYS:
                    self.add(where, f'The build of service "{name}" uses "{k}". A build may only set context, dockerfile, args and target.')
            if "context" in b:
                if not isinstance(b["context"], str):
                    self.add(where, f'The build context of service "{name}" must be text.')
                ctx = b["context"] if isinstance(b["context"], str) else ""
            if "dockerfile" in b:
                df = b["dockerfile"]
                t = df.strip() if isinstance(df, str) else ""
                if (not isinstance(df, str) or t == "" or t.startswith("/") or t.startswith("~") or _windows_path(t)
                        or self.outside(t if ctx == "" else f"{ctx}/{t}")):
                    self.add(where, f'The Dockerfile of service "{name}" must be a file inside the repository.')
            if b.get("args") is not None and not isinstance(b["args"], (list, dict)):
                self.add(where, f'The build args of service "{name}" must be a mapping or a list.')
        else:
            self.add(where, f'The build of service "{name}" must be a path or a mapping.')
            return
        t = ctx.strip()
        if t == "":
            self.add(where, f'The build context of service "{name}" is empty; use ".".')
        elif "://" in t or t.startswith("git@") or t.startswith("github.com/"):
            self.add(where, f'The build context of service "{name}" is a remote address; it must be a folder inside the repository.')
        elif t.startswith("/") or t.startswith("~") or _windows_path(t):
            self.add(where, f'The build context of service "{name}" is a path on the machine; it must be a folder inside the repository.')
        elif self.outside(t):
            self.add(where, f'The build context of service "{name}" is outside the repository; it must be a folder inside it.')

    def deploy(self, name: str, where: str, v: Any, gpu: bool) -> None:
        if not is_rec(v):
            self.add(where, f'The deploy section of service "{name}" must be a mapping.')
            return
        for k in _keys(v):
            if k != "resources":
                self.add(where, f'The deploy section of service "{name}" uses "{k}"; only resources (limits, and a GPU reservation) is allowed.')
        if "resources" not in v:
            return
        res = v["resources"]
        if not is_rec(res):
            self.add(where, f'The deploy.resources of service "{name}" must be a mapping.')
            return
        for k in _keys(res):
            if k == "limits":
                lim = res[k]
                if not is_rec(lim):
                    self.add(where, f'The deploy.resources.limits of service "{name}" must be a mapping.')
                for lk in _keys(lim):
                    if lk not in _LIMITS_KEYS:
                        self.add(where, f'The deploy.resources.limits of service "{name}" uses "{lk}"; only cpus, memory and pids are allowed.')
            elif k == "reservations":
                rv = res[k]
                if not is_rec(rv):
                    self.add(where, f'The deploy.resources.reservations of service "{name}" must be a mapping.')
                for rk in _keys(rv):
                    if rk != "devices":
                        self.add(where, f'The deploy.resources.reservations of service "{name}" uses "{rk}"; only a GPU device reservation is allowed.')
                    elif not gpu:
                        self.add(where, f'Service "{name}" reserves a graphics card. Declare hardware.gpu in the manifest so the server checks the machine has one.')
                    else:
                        lst = rv[rk]
                        if not isinstance(lst, list):
                            self.add(where, f'The device reservations of service "{name}" must be a list.')
                        else:
                            for dev in lst:
                                self.gpu_device(name, where, dev)
            else:
                self.add(where, f'The deploy.resources of service "{name}" uses "{k}"; only limits and reservations are allowed.')

    def gpu_device(self, name: str, where: str, v: Any) -> None:
        if not is_rec(v):
            self.add(where, f'A device reservation of service "{name}" must be a mapping.')
            return
        for k in _keys(v):
            if k not in _GPU_DEVICE_KEYS:
                self.add(where, f'A device reservation of service "{name}" uses "{k}"; only driver, count, device_ids and capabilities are allowed.')
        caps = v.get("capabilities")
        if not isinstance(caps, list) or len(caps) != 1 or caps[0] != "gpu":
            self.add(where, f'A device reservation of service "{name}" must have capabilities: [gpu], and nothing else.')
        if "driver" in v and v["driver"] != "nvidia":
            self.add(where, f'A device reservation of service "{name}" must use the driver "nvidia".')

    def network(self, name: str, where: str, svc: dict) -> None:
        net = self.run.get("network")
        if "network_mode" in svc:
            nm = svc["network_mode"]
            mode = nm.strip().lower() if isinstance(nm, str) else ""
            if not isinstance(nm, str):
                self.add(where, f'The network_mode of service "{name}" must be text.')
            elif mode in ("none", "bridge"):
                pass
            elif mode == "host":
                if net != "host":
                    self.add(where, f'Service "{name}" uses "network_mode: host" but the manifest says run.network is "{net}".')
            elif mode.startswith("service:"):
                if nm[len("service:"):].strip() not in self.services:
                    self.add(where, f'Service "{name}" joins the network of a service that is not in this file.')
            else:
                self.add(where, f'Service "{name}" uses "network_mode: {nm}", which would join another container\'s or another project\'s network.')
        v = svc.get("networks")
        if v is None:
            return
        if net in ("none", "host"):
            self.add(where, f'Service "{name}" lists networks, but run.network is "{net}": Vigiora sets the network itself.')
            return

        def check(n: str) -> None:
            if n != "default" and n not in self.networks:
                self.add(where, f'Service "{name}" joins the network "{n}", which is not declared under the top-level networks:.')

        if isinstance(v, list):
            for e in v:
                if not isinstance(e, str):
                    self.add(where, f'The networks of service "{name}" must be names.')
                else:
                    check(e)
        elif is_rec(v):
            for n in _keys(v):
                check(n)
                o = v[n]
                if o is None:
                    continue
                if not is_rec(o):
                    self.add(where, f'Service "{name}": the network "{n}" must be empty or a mapping.')
                else:
                    for k in _keys(o):
                        if k != "aliases":
                            self.add(where, f'Service "{name}" sets "{k}" on the network "{n}"; only aliases are allowed.')
        else:
            self.add(where, f'The networks of service "{name}" must be a list or a mapping.')

    def ports(self, name: str, where: str, v: Any) -> None:
        if v is None:
            return
        if not isinstance(v, list):
            self.add(where, f'The ports of service "{name}" must be a list.')
            return
        for e in v:
            if is_rec(e):
                for k in _keys(e):
                    if k not in _PORT_LONG_KEYS:
                        self.add(where, f'A port of service "{name}" uses "{k}", which add-ons may not use.')
        allowed = set(self.run.get("ports") or [])
        for hp in _published_ports(v, lambda msg: self.add(where, f'Service "{name}": {msg}')):
            if self.run.get("network") == "none":
                self.add(where, f'Service "{name}" publishes port {_num(hp)}, but run.network is none.')
            elif hp not in allowed:
                self.add(where, f'Service "{name}" publishes port {_num(hp)}, which is not listed in run.ports of the manifest.')

    def mount(self, name: str, where: str, e: Any) -> None:
        if isinstance(e, str):
            ms = _parse_short_mount(e)
            if ms is None:
                self.add(where, f'Service "{name}": the volume "{e}" could not be read (source:target[:ro]).')
                return
        elif is_rec(e):
            for k in _keys(e):
                if k not in _MOUNT_LONG_KEYS:
                    self.add(where, f'A volume of service "{name}" uses "{k}", which add-ons may not use.')
            ms = _Mount(
                e["type"] if isinstance(e.get("type"), str) else "",
                e["source"] if isinstance(e.get("source"), str) else "",
                e["target"] if isinstance(e.get("target"), str) else "",
                _truthy(e.get("read_only")),
            )
            if is_rec(e.get("bind")):
                for k in _keys(e["bind"]):
                    if k != "create_host_path":
                        self.add(where, f'A bind mount of service "{name}" sets "{k}", which add-ons may not use.')
            elif e.get("bind") is not None:
                self.add(where, f'A bind mount of service "{name}" has bind options that could not be read.')
            if is_rec(e.get("volume")):
                for k in _keys(e["volume"]):
                    if k != "nocopy":
                        self.add(where, f'A volume mount of service "{name}" sets "{k}", which add-ons may not use.')
        else:
            self.add(where, f'Service "{name}": a volume entry could not be read.')
            return
        src = ms.source.strip()
        if "docker.sock" in src.lower() or "docker.sock" in ms.target.lower():
            self.add(where, f'Service "{name}" mounts the Docker socket, which is not allowed.')
            return
        if ms.type == "tmpfs":
            return
        if ms.type == "volume":
            if src == "":
                return  # anonymous volume
            if _is_path_source(src):
                self.add(where, f'Service "{name}" mounts "{src}" as a volume; a volume source must be a volume name.')
            elif src not in self.volumes:
                self.add(where, f'Service "{name}" mounts the volume "{src}", which is not declared under the top-level volumes:. Declare it there (the server creates it for this add-on alone).')
            return
        if ms.type == "bind":
            self.bind_source(name, where, src, ms.read_only)
            return
        self.add(where, f'Service "{name}" uses a "{ms.type}" mount; only bind, volume and tmpfs are allowed.')

    def bind_source(self, name: str, where: str, src: str, read_only: bool) -> None:
        if src == "":
            self.add(where, f'Service "{name}" has a bind mount without a source.')
        elif _windows_path(src):
            self.add(where, f'Service "{name}" mounts the Windows path {src}, which is not allowed.')
        elif src.startswith("~"):
            self.add(where, f'Service "{name}" mounts {src}, a home directory, which is not allowed.')
        elif src.startswith("/"):
            why = sensitive_source(src, self.protected)
            if why:
                self.add(where, f'Service "{name}" mounts {why} ({src}), which is not allowed.')
            elif not self.run.get("privileged"):
                self.add(where, f'Service "{name}" mounts the host path {src}. A path on the machine needs run.privileged: true so the reviewer looks at it; use a named volume or a path in the repository instead.')
        elif self.outside(src):
            self.add(where, f'Service "{name}" mounts {src}, which is outside the repository.')
        else:
            rel = _normalize_path(src)
            if not read_only and rel != DATA_DIR and not rel.startswith(f"{DATA_DIR}/"):
                self.add(where, f'Service "{name}" mounts {src} writable. A folder of the repository is mounted read-only (add :ro); writable files go under ./{DATA_DIR}, or in a named volume.')


def check_compose(
    text: str, manifest: dict, compose_path: str, protected: Iterable[str] = ()
) -> tuple[list[Problem], ComposeFacts | None]:
    """The compose rules against the manifest the file belongs to.

    `compose_path` is used for the problem paths and to read relative paths. `protected` are host paths only a
    server knows (its data and recordings folders); the cloud and the kit leave them out, a server adds them.
    """
    data, problem = _parse(text)
    if problem:
        return [Problem(compose_path, problem)], None
    if not is_rec(data) or not is_rec(data.get("services")) or len(data["services"]) == 0:
        return [Problem(compose_path, 'The compose file must have a "services:" section with at least one service.')], None
    r = _Rules(manifest, compose_path, protected, data["services"])
    r.top_level(data)
    dollars: list[str] = []
    _dollar_paths(data, "", dollars)
    for p in dollars[:20]:
        r.add(f"{compose_path}{f' ({p})' if p else ''}",
              'The compose file uses a "$" variable. Variables are resolved on the server, so they could hide what runs. '
              'Write the real value (use "$$" for a literal dollar sign).')
    builds = 0
    for name in _keys(data["services"]):
        if r.service(name, data["services"][name]):
            builds += 1
    if r.run.get("source") == "build" and builds == 0:
        r.add(compose_path, 'The manifest says run.source is "build", so the compose file needs a service with a "build:" section.')
    return r.problems, compose_facts(text)
