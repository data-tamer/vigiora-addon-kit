"""validate_addon: rules 1, 2 and 5 to 7 on a repository's file set. Port of validate.ts.

Rules 3 and 4 (the id belongs to the submitter, the version is higher than the last approved one) need the
registry, so only the cloud can check them."""
from __future__ import annotations

import math
import re
from pathlib import Path

from . import limits as L
from .compose import check_compose, dockerfile_paths
from .imageinfo import image_info
from .manifest import COMPOSE_PATH_RE, parse_and_validate_manifest
from .markdown import markdown_images
from .problems import Problem, ValidationResult
from .yamlload import load_yaml

RepoFiles = dict[str, bytes]


def _text(b: bytes) -> str | None:
    try:
        return b.decode("utf-8-sig")  # like TextDecoder: strict, and a leading byte-order mark is dropped
    except UnicodeDecodeError:
        return None


def _kb(n: int) -> str:
    return f"{math.floor(n / 1024 + 0.5)} KB"


def compose_path_of(manifest_text: str) -> str:
    """The compose file path the manifest asks for, without full validation."""
    try:
        data = load_yaml(manifest_text)
        p = (data.get("run") or {}).get("compose") if isinstance(data, dict) and isinstance(data.get("run"), dict) else None
        if isinstance(p, str) and COMPOSE_PATH_RE.fullmatch(p):
            return p
    except Exception:  # noqa: BLE001
        pass
    return L.DEFAULT_COMPOSE_PATH


def normalize_image_keys(files: RepoFiles) -> tuple[RepoFiles, list[str]]:
    """Names under images/ are compared in lower case. Returns the files and the paths that then collide."""
    out: RepoFiles = {}
    collisions: list[str] = []
    for path, data in files.items():
        key = path.lower() if path.startswith("images/") else path
        if key in out:
            collisions.append(key)
        else:
            out[key] = data
    return out, collisions


def is_spec_path(path: str, compose_path: str = L.DEFAULT_COMPOSE_PATH) -> bool:
    """True when the spec reads this path."""
    if path in (L.MANIFEST_PATH, L.README_PATH, L.HOWTO_PATH, L.LICENSE_PATH, compose_path):
        return True
    return re.fullmatch(r"images/[^/]+\.(?:%s)" % "|".join(L.SCREENSHOT_EXTENSIONS), path, re.I) is not None


def validate_addon(raw_files: RepoFiles) -> ValidationResult:
    """All problems are returned, not only the first."""
    problems: list[Problem] = []

    def add(path: str, message: str) -> None:
        problems.append(Problem(path, message))

    files, collisions = normalize_image_keys(raw_files)
    for c in collisions:
        add(c, f"{c} exists twice with different capitals. Names under images/ are compared in lower case, so keep one.")

    # Rule 1: required files and their limits
    manifest_bytes = files.get(L.MANIFEST_PATH)
    manifest_text: str | None = None
    if manifest_bytes is None:
        add(L.MANIFEST_PATH, "The manifest vigiora-addon.yaml is missing from the repository root.")
    elif len(manifest_bytes) > L.MANIFEST_MAX_BYTES:
        add(L.MANIFEST_PATH, f"The manifest is {_kb(len(manifest_bytes))}; the limit is {_kb(L.MANIFEST_MAX_BYTES)}.")
    else:
        manifest_text = _text(manifest_bytes)
        if manifest_text is None:
            add(L.MANIFEST_PATH, "The manifest is not valid UTF-8 text.")

    markdown: dict[str, str] = {}
    for path in (L.README_PATH, L.HOWTO_PATH):
        b = files.get(path)
        if b is None:
            add(path, f"{path} is missing.")
        elif len(b) > L.MARKDOWN_MAX_BYTES:
            add(path, f"{path} is {_kb(len(b))}; the limit is {_kb(L.MARKDOWN_MAX_BYTES)}.")
        else:
            t = _text(b)
            if t is None:
                add(path, f"{path} is not valid UTF-8 text.")
            elif t.strip() == "":
                add(path, f"{path} is empty.")
            else:
                markdown[path] = t
    lic = files.get(L.LICENSE_PATH)
    if lic is None:
        add(L.LICENSE_PATH, "LICENSE is missing from the repository root.")
    elif len(lic) == 0:
        add(L.LICENSE_PATH, "LICENSE is empty.")
    elif len(lic) > L.LICENSE_MAX_BYTES:
        add(L.LICENSE_PATH, f"LICENSE is {_kb(len(lic))}; the limit is {_kb(L.LICENSE_MAX_BYTES)}.")

    # Images
    stored: set[str] = set()
    icon = files.get(L.ICON_PATH)
    if icon is None:
        add(L.ICON_PATH, "The icon images/icon.png is missing.")
    else:
        info = image_info(icon)
        if info is None or info.format != "png":
            add(L.ICON_PATH, "images/icon.png is not a PNG image.")
        else:
            if len(icon) > L.ICON_MAX_BYTES:
                add(L.ICON_PATH, f"The icon is {_kb(len(icon))}; the limit is {_kb(L.ICON_MAX_BYTES)}.")
            if info.width != info.height:
                add(L.ICON_PATH, f"The icon must be square (it is {info.width} x {info.height}).")
            elif info.width < L.ICON_MIN_PX or info.width > L.ICON_MAX_PX:
                add(L.ICON_PATH, f"The icon must be {L.ICON_MIN_PX} to {L.ICON_MAX_PX} pixels wide (it is {info.width}).")
            stored.add(L.ICON_PATH)
    shots = sorted(p for p in files if p.startswith("images/") and p != L.ICON_PATH)
    for p in shots:
        b = files[p]
        m = re.search(r"\.([a-z0-9]+)$", p, re.I)
        ext = m.group(1).lower() if m else None
        if not re.fullmatch(r"images/[^/]+", p) or not ext or ext not in L.SCREENSHOT_EXTENSIONS:
            add(p, f"{p} is not a stored image: screenshots are png, jpg, jpeg or webp files directly in images/.")
            continue
        info = image_info(b)
        if info is None or info.format != ("jpg" if ext == "jpeg" else ext):
            add(p, f"{p} is not a valid {ext.upper()} image.")
            continue
        if len(b) > L.SCREENSHOT_MAX_BYTES:
            add(p, f"{p} is {_kb(len(b))}; the limit for a screenshot is {_kb(L.SCREENSHOT_MAX_BYTES)}.")
        if max(info.width, info.height) > L.SCREENSHOT_MAX_SIDE_PX:
            add(p, f"{p} is {info.width} x {info.height}; its longest side must be at most {L.SCREENSHOT_MAX_SIDE_PX} pixels.")
        stored.add(p)
    if len(shots) > L.SCREENSHOT_MAX_COUNT:
        add("images", f"There are {len(shots)} screenshots; the limit is {L.SCREENSHOT_MAX_COUNT}.")

    # Rule 2: manifest
    if manifest_text is not None:
        m_problems, manifest = parse_and_validate_manifest(manifest_text)
    else:
        m_problems, manifest = [], None
    problems.extend(m_problems)

    # Rules 5 and 6: compose file
    if manifest is not None:
        cpath = manifest["run"]["compose"]
        c = files.get(cpath)
        if c is None:
            add(cpath, f"The compose file {cpath} named in run.compose is missing.")
        elif len(c) > L.COMPOSE_MAX_BYTES:
            add(cpath, f"{cpath} is {_kb(len(c))}; the limit is {_kb(L.COMPOSE_MAX_BYTES)}.")
        else:
            t = _text(c)
            if t is None:
                add(cpath, f"{cpath} is not valid UTF-8 text.")
            else:
                # The Dockerfiles a build service uses are read from the same file set (load_dir keeps them under their repository paths).
                def source(p: str) -> str | None:
                    b = files.get(p)
                    return None if b is None else b.decode("utf-8-sig", errors="replace")

                problems.extend(check_compose(t, manifest, cpath, (), source)[0])

    # Rule 7: images referenced from Markdown
    for file, t in markdown.items():
        for ref in markdown_images(file, t):
            if ref.path is None:
                add(file, f'The image "{ref.url}" is not from the repository\'s images/ folder; only images stored in images/ are shown.')
            elif ref.path not in stored:
                add(file, f'The image "{ref.url}" does not exist ({ref.path} is not in the repository).')

    return ValidationResult(ok=not problems, problems=problems, manifest=manifest)


def load_dir(root: str | Path) -> RepoFiles:
    """Reads the files the cloud reads from a repository directory (and nothing else)."""
    root = Path(root)
    manifest = root / L.MANIFEST_PATH
    cpath = L.DEFAULT_COMPOSE_PATH
    if manifest.is_file():
        try:
            cpath = compose_path_of(manifest.read_bytes().decode("utf-8-sig"))
        except UnicodeDecodeError:
            pass
    files: RepoFiles = {}
    for p in sorted(root.rglob("*")):
        if not p.is_file() or p.is_symlink():
            continue
        rel = p.relative_to(root).as_posix()
        if rel.startswith(".git/") or "/.git/" in rel:
            continue
        if is_spec_path(rel, cpath):
            files[rel] = p.read_bytes()
    # A build add-on is checked on its Dockerfiles too: the ones the compose file names (inside the repository, at most 8).
    cfile = files.get(cpath)
    if manifest.is_file() and cfile is not None:
        try:
            _, m = parse_and_validate_manifest(manifest.read_bytes().decode("utf-8-sig"))
            if m is not None and m["run"].get("source") == "build":
                for rel in dockerfile_paths(cfile.decode("utf-8-sig", errors="replace"), cpath)[: L.DOCKERFILE_MAX_COUNT]:
                    f = root / rel
                    if f.is_file() and not f.is_symlink() and not rel.startswith(".git/") and "/.git/" not in rel:
                        files[rel] = f.read_bytes()
        except UnicodeDecodeError:
            pass
    return files
