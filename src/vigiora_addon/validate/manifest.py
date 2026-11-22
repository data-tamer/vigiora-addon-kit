"""Rule 2 of add-on-manifest-v1.md: the manifest's fields, values and ranges. Port of manifest.ts."""
from __future__ import annotations

import math
import re
from typing import Any
from urllib.parse import urlsplit

import yaml

from . import limits as L
from .problems import Problem
from .semver import is_semver
from .yamlload import load_yaml, yaml_error_line

ID_RE = re.compile(r"[a-z][a-z0-9-]{2,39}")
PINNED_IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9._\-/:]*@sha256:[a-f0-9]{64}")
COMPOSE_PATH_RE = re.compile(r"(?!/)(?!.*(?:^|/)\.\.?(?:/|$))[A-Za-z0-9._\-/]{1,100}\.ya?ml")
EVENT_RE = re.compile(r"[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+")
LABEL_RE = re.compile(r"[a-z][a-z0-9_-]{0,30}:")
LANGUAGE_RE = re.compile(r"[a-z]{2,3}(?:-[A-Za-z0-9]{2,8})*")
SPDX_RE = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9.+-]*(?: (?:AND|OR|WITH) [A-Za-z0-9][A-Za-z0-9.+-]*)*|LicenseRef-[A-Za-z0-9.-]+"
)

TOP_KEYS = (
    "manifest", "id", "name", "summary", "version", "author", "licence", "homepage", "categories", "languages",
    "vigiora", "hardware", "run", "permissions", "price", "events", "settings", "ui", "labels",
)


class _Undef:
    """Stands for JavaScript's `undefined`: a key that is not there (as opposed to a null value)."""

    def __repr__(self) -> str:
        return "UNDEF"


UNDEF = _Undef()


def is_rec(v: object) -> bool:
    return isinstance(v, dict)


def _is_num(v: object) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _g(o: dict, k: str) -> Any:
    return o.get(k, UNDEF)


class _Check:
    def __init__(self) -> None:
        self.problems: list[Problem] = []

    def add(self, path: str, message: str) -> None:
        self.problems.append(Problem(path, message))

    def obj(self, v: Any, path: str, required: bool = True) -> dict | None:
        if v is UNDEF:
            if required:
                self.add(path, f'"{path}" is required.')
            return None
        if not is_rec(v):
            self.add(path, f'"{path}" must be a mapping (key: value pairs).')
            return None
        return v

    def keys(self, o: dict, allowed: tuple[str, ...] | list[str], path: str) -> None:
        for k in o:
            if k not in allowed:
                full = f"{path}.{k}" if path else str(k)
                self.add(full, f'Unknown key "{full}". Allowed keys here: {", ".join(allowed)}.')

    def string(self, v: Any, path: str, *, min: int | None = None, max: int | None = None,
               required: bool = True, one_line: bool = False) -> str | None:
        if v is UNDEF or v is None:
            if required:
                self.add(path, f'"{path}" is required.')
            return None
        if not isinstance(v, str):
            self.add(path, f'"{path}" must be text.')
            return None
        n = len(v)
        if min is not None and n < min:
            self.add(path, f'"{path}" must be at least {min} characters (it has {n}).')
        elif max is not None and n > max:
            self.add(path, f'"{path}" must be at most {max} characters (it has {n}).')
        elif one_line and ("\r" in v or "\n" in v):
            self.add(path, f'"{path}" must be a single line.')
        else:
            return v
        return None

    def boolean(self, v: Any, path: str, required: bool = True) -> bool | None:
        if v is UNDEF:
            if required:
                self.add(path, f'"{path}" is required (true or false).')
            return None
        if not isinstance(v, bool):
            self.add(path, f'"{path}" must be true or false.')
            return None
        return v

    def num(self, v: Any, path: str, *, min: float | None = None, max: float | None = None,
            integer: bool = False, required: bool = False) -> float | None:
        if v is UNDEF:
            if required:
                self.add(path, f'"{path}" is required.')
            return None
        if not _is_num(v) or not math.isfinite(v):
            self.add(path, f'"{path}" must be a number.')
            return None
        if integer and v != int(v):
            self.add(path, f'"{path}" must be a whole number.')
        elif min is not None and v < min:
            self.add(path, f'"{path}" must be at least {_js(min)}.')
        elif max is not None and v > max:
            self.add(path, f'"{path}" must be at most {_js(max)}.')
        else:
            return v
        return None

    def list(self, v: Any, path: str, *, min: int | None = None, max: int | None = None,
             required: bool = False) -> list | None:
        if v is UNDEF:
            if required:
                self.add(path, f'"{path}" is required (a list).')
            return None
        if not isinstance(v, list):
            self.add(path, f'"{path}" must be a list.')
            return None
        if min is not None and len(v) < min:
            self.add(path, f'"{path}" needs at least {min} item{"" if min == 1 else "s"}.')
        elif max is not None and len(v) > max:
            self.add(path, f'"{path}" can have at most {max} items.')
        else:
            return v
        return None

    def enum_list(self, v: Any, path: str, allowed: tuple[str, ...], *, min: int | None = None,
                  max: int | None = None, required: bool = False) -> list[str] | None:
        lst = self.list(v, path, min=min, max=max, required=required)
        if lst is None:
            return None
        out: list[str] = []
        seen: set[str] = set()
        for i, x in enumerate(lst):
            if not isinstance(x, str) or x not in allowed:
                self.add(f"{path}[{i}]", f'"{_js_str(x)}" is not allowed in "{path}". Use one of: {", ".join(allowed)}.')
            elif x in seen:
                self.add(f"{path}[{i}]", f'"{x}" is listed twice in "{path}".')
            else:
                seen.add(x)
                out.append(x)
        return out

    def one_of(self, v: Any, path: str, allowed: tuple[str, ...], required: bool = True) -> str | None:
        if v is UNDEF:
            if required:
                self.add(path, f'"{path}" is required. Use one of: {", ".join(allowed)}.')
            return None
        if not isinstance(v, str) or v not in allowed:
            self.add(path, f'"{path}" must be one of: {", ".join(allowed)}.')
            return None
        return v

    def https_url(self, v: Any, path: str) -> None:
        if v is UNDEF:
            return
        if not isinstance(v, str):
            self.add(path, f'"{path}" must be text.')
            return
        ok = False
        try:
            u = urlsplit(v)
            ok = (
                u.scheme == "https" and bool(u.hostname) and len(v) <= 300 and not u.username and not u.password
                and not re.search(r"[\s\x00-\x1f]", v)
            )
        except ValueError:
            ok = False
        if not ok:
            self.add(path, f'"{path}" must be a plain https:// address.')


def _js(n: float) -> str:
    """A number as JavaScript prints it (0.5, 4, 100000)."""
    return str(int(n)) if float(n).is_integer() else str(n)


def _js_str(x: Any) -> str:
    if isinstance(x, bool):
        return "true" if x else "false"
    if x is None:
        return "null"
    if isinstance(x, float) and x.is_integer():
        return str(int(x))
    if isinstance(x, (list, dict)):
        return "[object Object]" if isinstance(x, dict) else ",".join(_js_str(i) for i in x)
    return str(x)


def _setting_fields(c: _Check, v: Any, path: str) -> None:
    lst = c.list(v, path, max=50)
    if lst is None:
        return
    keys: set[str] = set()
    for i, f in enumerate(lst):
        p = f"{path}[{i}]"
        o = c.obj(f, p)
        if o is None:
            continue
        c.keys(o, ["key", "type", "label", "help", "default", "min", "max", "choices"], p)
        key = c.string(_g(o, "key"), f"{p}.key")
        if key is not None:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", key):
                c.add(f"{p}.key", f'"{p}.key" must be lower-case letters, digits and underscores, starting with a letter (at most 40).')
            elif key in keys:
                c.add(f"{p}.key", f'The setting key "{key}" is used twice in "{path}".')
            keys.add(key)
        typ = c.one_of(_g(o, "type"), f"{p}.type", L.SETTING_TYPES)
        c.string(_g(o, "label"), f"{p}.label", min=1, max=80)
        c.string(_g(o, "help"), f"{p}.help", max=300, required=False)
        d = _g(o, "default")
        if d is not UNDEF:
            if typ == "number":
                ok = _is_num(d)
            elif typ == "switch":
                ok = isinstance(d, bool)
            elif typ == "list":
                ok = isinstance(d, list) and all(isinstance(x, str) for x in d)
            elif typ == "secret":
                ok = False
            else:
                ok = isinstance(d, str)
            if typ and not ok:
                c.add(f"{p}.default", "A secret setting cannot have a default." if typ == "secret"
                      else f'"{p}.default" does not match the setting type "{typ}".')
        if _g(o, "min") is not UNDEF or _g(o, "max") is not UNDEF:
            if typ != "number":
                c.add(f"{p}.min", '"min" and "max" are only for settings of type number.')
            mn = c.num(_g(o, "min"), f"{p}.min")
            mx = c.num(_g(o, "max"), f"{p}.max")
            if mn is not None and mx is not None and mn > mx:
                c.add(f"{p}.max", f'"{p}.max" must not be lower than "min".')
        if typ == "choice":
            ch = c.list(_g(o, "choices"), f"{p}.choices", min=1, max=50, required=True)
            for j, x in enumerate(ch or []):
                ok = isinstance(x, str) or (
                    is_rec(x) and isinstance(x.get("value"), str) and isinstance(x.get("label"), str)
                    and all(k in ("value", "label") for k in x)
                )
                if not ok:
                    c.add(f"{p}.choices[{j}]", "A choice is a text or {value, label}.")
        elif _g(o, "choices") is not UNDEF:
            c.add(f"{p}.choices", '"choices" is only for settings of type choice.')


def validate_manifest_object(data: Any) -> tuple[list[Problem], dict | None]:
    """Rule 2 on a parsed manifest: required fields, allowed values and ranges, no unknown keys."""
    c = _Check()
    m = c.obj(UNDEF if data is UNDEF else data, "manifest")
    if m is None:
        return c.problems, None
    c.keys(m, TOP_KEYS, "")

    mv = _g(m, "manifest")
    if not (_is_num(mv) and mv == 1):
        c.add("manifest", '"manifest" is required and must be 1 (the format version).' if mv is UNDEF
              else '"manifest" must be 1: this is the only format version.')
    id_ = c.string(_g(m, "id"), "id")
    if id_ is not None and not ID_RE.fullmatch(id_):
        c.add("id", '"id" must be 3 to 40 characters: lower-case letters, digits and hyphens, starting with a letter.')
    c.string(_g(m, "name"), "name", min=3, max=60, one_line=True)
    c.string(_g(m, "summary"), "summary", min=10, max=120, one_line=True)
    version = c.string(_g(m, "version"), "version")
    if version is not None and not is_semver(version):
        c.add("version", '"version" must be a semantic version such as 1.2.0.')
    author = c.obj(_g(m, "author"), "author")
    if author is not None:
        c.keys(author, ["name", "url"], "author")
        c.string(_g(author, "name"), "author.name", min=1, max=100, one_line=True)
        c.https_url(_g(author, "url"), "author.url")
    licence = c.string(_g(m, "licence"), "licence", min=1, max=100)
    if licence is not None and licence != "Proprietary" and not SPDX_RE.fullmatch(licence):
        c.add("licence", '"licence" must be an SPDX licence id (for example Apache-2.0 or MIT) or "Proprietary".')
    c.https_url(_g(m, "homepage"), "homepage")
    c.enum_list(_g(m, "categories"), "categories", L.CATEGORIES, min=1, max=3, required=True)
    langs = c.list(_g(m, "languages"), "languages", max=20)
    for i, lang in enumerate(langs or []):
        if not isinstance(lang, str) or not LANGUAGE_RE.fullmatch(lang):
            c.add(f"languages[{i}]", "A language is a code such as en, de or pt-BR.")

    v = c.obj(_g(m, "vigiora"), "vigiora")
    if v is not None:
        c.keys(v, ["min_version", "addon_api"], "vigiora")
        mn = c.string(_g(v, "min_version"), "vigiora.min_version")
        if mn is not None and not is_semver(mn):
            c.add("vigiora.min_version", '"vigiora.min_version" must be a semantic version such as 1.7.0.')
        api = _g(v, "addon_api")
        if api is UNDEF:
            c.add("vigiora.addon_api", '"vigiora.addon_api" is required.')
        elif not (_is_num(api) and api == L.SUPPORTED_ADDON_API):
            c.add("vigiora.addon_api", f'"vigiora.addon_api" must be {L.SUPPORTED_ADDON_API} (the only Add-on API version today).')

    hw = c.obj(_g(m, "hardware"), "hardware")
    if hw is not None:
        c.keys(hw, ["arch", "os", "cpu_min_cores", "ram_min_gb", "disk_min_gb", "gpu", "devices", "notes"], "hardware")
        c.enum_list(_g(hw, "arch"), "hardware.arch", L.ARCHES, min=1)
        c.enum_list(_g(hw, "os"), "hardware.os", L.OSES, min=1)
        c.num(_g(hw, "cpu_min_cores"), "hardware.cpu_min_cores", integer=True, min=1, max=256)
        c.num(_g(hw, "ram_min_gb"), "hardware.ram_min_gb", min=0.25, max=4096)
        c.num(_g(hw, "disk_min_gb"), "hardware.disk_min_gb", min=0.1, max=100000)
        gpu = c.obj(_g(hw, "gpu"), "hardware.gpu", False)
        if gpu is not None:
            c.keys(gpu, ["required", "vendor", "min_vram_gb"], "hardware.gpu")
            c.boolean(_g(gpu, "required"), "hardware.gpu.required")
            c.enum_list(_g(gpu, "vendor"), "hardware.gpu.vendor", L.GPU_VENDORS, min=1)
            c.num(_g(gpu, "min_vram_gb"), "hardware.gpu.min_vram_gb", min=0.5, max=1024)
        c.enum_list(_g(hw, "devices"), "hardware.devices", L.DEVICES)
        c.string(_g(hw, "notes"), "hardware.notes", max=300, required=False)

    run = c.obj(_g(m, "run"), "run")
    if run is not None:
        c.keys(run, ["kind", "compose", "source", "images", "privileged", "network", "ports"], "run")
        c.one_of(_g(run, "kind"), "run.kind", ("compose",))
        compose = c.string(_g(run, "compose"), "run.compose")
        if compose is not None and not COMPOSE_PATH_RE.fullmatch(compose):
            c.add("run.compose", '"run.compose" must be a relative path to a .yaml or .yml file inside the repository (no leading "/" and no "..").')
        source = c.one_of(_g(run, "source"), "run.source", L.RUN_SOURCES)
        images = c.list(_g(run, "images"), "run.images", max=20, required=source == "image")
        if images is not None and source == "image" and len(images) == 0:
            c.add("run.images", 'When "run.source" is image, "run.images" must list every image the compose file uses.')
        seen: list[Any] = []
        for i, x in enumerate(images or []):
            if not isinstance(x, str) or not PINNED_IMAGE_RE.fullmatch(x):
                c.add(f"run.images[{i}]", "Every image must be pinned by digest, like docker.io/you/name@sha256:<64 hex characters>.")
            elif x in seen:
                c.add(f"run.images[{i}]", f'The image "{x}" is listed twice.')
            seen.append(x)
        c.boolean(_g(run, "privileged"), "run.privileged")
        c.one_of(_g(run, "network"), "run.network", L.NETWORKS)
        ports = c.list(_g(run, "ports"), "run.ports", max=20)
        pseen: list[Any] = []
        for i, p in enumerate(ports or []):
            if not _is_num(p) or p != int(p) or p < 1 or p > 65535:
                c.add(f"run.ports[{i}]", "A port is a whole number from 1 to 65535.")
            elif p in pseen:
                c.add(f"run.ports[{i}]", f"Port {_js(p)} is listed twice.")
            pseen.append(p)

    perms = c.obj(_g(m, "permissions"), "permissions")
    if perms is not None:
        c.keys(perms, ["scopes"], "permissions")
        c.enum_list(_g(perms, "scopes"), "permissions.scopes", L.SCOPES, required=True)

    price = c.obj(_g(m, "price"), "price")
    if price is not None:
        c.keys(price, ["model", "amount_usd"], "price")
        model = c.one_of(_g(price, "model"), "price.model", L.PRICE_MODELS)
        amount = _g(price, "amount_usd")
        if model == "free":
            if amount is not UNDEF and not (_is_num(amount) and amount == 0):
                c.add("price.amount_usd", 'A free add-on has no price: remove "price.amount_usd" or set it to 0.')
        elif model:
            a = c.num(amount, "price.amount_usd", required=True, min=L.PRICE_MIN_USD, max=L.PRICE_MAX_USD)
            if a is not None and abs(a * 100 - round(a * 100)) > 1e-9:
                c.add("price.amount_usd", '"price.amount_usd" can have at most two decimals.')

    events = c.list(_g(m, "events"), "events", max=50)
    for i, e in enumerate(events or []):
        if not isinstance(e, str) or not EVENT_RE.fullmatch(e):
            c.add(f"events[{i}]", "An event name looks like motion.started (lower-case words joined by dots).")
    settings = c.obj(_g(m, "settings"), "settings", False)
    if settings is not None:
        c.keys(settings, ["server", "camera"], "settings")
        _setting_fields(c, _g(settings, "server"), "settings.server")
        _setting_fields(c, _g(settings, "camera"), "settings.camera")
    ui = c.obj(_g(m, "ui"), "ui", False)
    if ui is not None:
        c.keys(ui, ["views"], "ui")
        views = c.list(_g(ui, "views"), "ui.views", max=20)
        ids: set[str] = set()
        for i, x in enumerate(views or []):
            p = f"ui.views[{i}]"
            o = c.obj(x, p)
            if o is None:
                continue
            c.keys(o, ["id", "title", "place", "kind", "entry"], p)
            vid = c.string(_g(o, "id"), f"{p}.id")
            if vid is not None:
                if not re.fullmatch(r"[a-z][a-z0-9-]{0,39}", vid):
                    c.add(f"{p}.id", f'"{p}.id" must be lower-case letters, digits and hyphens, starting with a letter.')
                elif vid in ids:
                    c.add(f"{p}.id", f'The view id "{vid}" is used twice.')
                ids.add(vid)
            c.string(_g(o, "title"), f"{p}.title", min=1, max=60, one_line=True)
            place = c.string(_g(o, "place"), f"{p}.place")
            if place is not None and not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", place):
                c.add(f"{p}.place", f'"{p}.place" must be lower-case words joined by underscores.')
            c.one_of(_g(o, "kind"), f"{p}.kind", L.VIEW_KINDS)
            entry = c.string(_g(o, "entry"), f"{p}.entry", min=1, max=200)
            if entry is not None and (entry.startswith("/") or ".." in entry.split("/")):
                c.add(f"{p}.entry", f'"{p}.entry" must not start with "/" or contain "..".')
    labels = c.list(_g(m, "labels"), "labels", max=50)
    for i, lab in enumerate(labels or []):
        if not isinstance(lab, str) or not LABEL_RE.fullmatch(lab):
            c.add(f"labels[{i}]", "A label is a namespace ending with a colon, such as plate:.")

    return (c.problems, None) if c.problems else ([], data)


def parse_and_validate_manifest(text: str) -> tuple[list[Problem], dict | None]:
    """Parses the manifest's YAML (one document, duplicate keys refused) and validates it."""
    try:
        data = load_yaml(text)
    except yaml.YAMLError as e:
        line = yaml_error_line(e)
        msg = (getattr(e, "problem", None) or str(e)).split("\n")[0]
        return [Problem("vigiora-addon.yaml",
                        f"The manifest is not valid YAML{f' (line {line})' if line else ''}: {msg}")], None
    except (ValueError, RecursionError) as e:
        return [Problem("vigiora-addon.yaml", f"The manifest could not be read: {str(e).splitlines()[0] if str(e) else 'error'}")], None
    return validate_manifest_object(data)
