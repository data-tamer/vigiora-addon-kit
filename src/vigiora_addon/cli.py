"""The vigiora-addon command: validate, run-fake, new."""
from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
from importlib import resources
from pathlib import Path

from . import __version__
from .validate import limits as L
from .validate import load_dir, validate_addon
from .validate.compose import check_compose
from .validate.manifest import ID_RE


def _flags(manifest: dict, compose_text: str | None) -> list[str]:
    """What the reviewer will look at, from the manifest and from the compose file."""
    run = manifest["run"]
    flags = []
    if run["privileged"]:
        flags.append("run.privileged is true")
    if run["network"] == "host":
        flags.append("run.network is host")
    if run.get("ports"):
        flags.append(f"it listens on port(s) {', '.join(str(p) for p in run['ports'])}")
    if compose_text is not None:
        _, facts = check_compose(compose_text, manifest, run["compose"])
        if facts:
            if facts.privileged and not run["privileged"]:
                flags.append("the compose file sets privileged")
            flags += [f"compose: {x}" for x in facts.extras]
            flags += [f"compose: mounts {x.split(': ', 1)[1]}" for x in facts.absolute_mounts]
            if facts.gpu:
                flags.append("compose: asks for a graphics card")
    return flags


def _warnings(root: Path, manifest: dict, compose_text: str | None) -> list[str]:
    out = []
    mid = manifest["id"]
    if mid in L.RESERVED_IDS or mid.startswith(L.RESERVED_PREFIXES):
        out.append(f'The id "{mid}" is reserved for Vigiora; only Vigiora staff can register it. Pick another id.')
    if compose_text is not None and manifest["run"]["source"] == "build":
        from .validate.yamlload import load_yaml
        try:
            services = load_yaml(compose_text).get("services", {})
        except Exception:  # noqa: BLE001 - already reported by the validator
            services = {}
        for name, svc in services.items():
            b = svc.get("build") if isinstance(svc, dict) else None
            if b in (None, False):
                continue
            ctx = b if isinstance(b, str) else (b.get("context", ".") if isinstance(b, dict) else ".")
            df = "Dockerfile" if not isinstance(b, dict) else b.get("dockerfile", "Dockerfile")
            cdir = (root / str(ctx)).resolve()
            if not cdir.is_dir() or not str(cdir).startswith(str(root.resolve())):
                out.append(f'Service "{name}": the build context "{ctx}" is not a folder in the repository.')
            elif not (cdir / str(df)).is_file():
                out.append(f'Service "{name}": there is no {df} in the build context "{ctx}".')
    return out


def cmd_validate(args: argparse.Namespace) -> int:
    root = Path(args.dir)
    if not root.is_dir():
        print(f"error: {root} is not a directory", file=sys.stderr)
        return 2
    result = validate_addon(load_dir(root))
    compose_text = None
    warnings: list[str] = []
    flags: list[str] = []
    if result.manifest:
        cp = root / result.manifest["run"]["compose"]
        compose_text = cp.read_text(encoding="utf-8-sig") if cp.is_file() else None
        warnings = _warnings(root, result.manifest, compose_text)
        flags = _flags(result.manifest, compose_text)
    if args.json:
        print(json.dumps({"ok": result.ok, "problems": [{"path": p.path, "message": p.message} for p in result.problems],
                          "warnings": warnings, "reviewer_flags": flags}, indent=2))
        return 0 if result.ok else 1
    print(f"Checking {root.resolve()}")
    for p in result.problems:
        print(f"  problem  {p.path}: {p.message}")
    for w in warnings:
        print(f"  warning  {w}")
    for f in flags:
        print(f"  flagged to the reviewer: {f}")
    if result.ok:
        m = result.manifest
        print(f"OK: {m['id']} {m['version']} passes the same checks the Vigiora cloud runs.")
        print("Not checked here: the id belongs to your account, and the version is higher than your last approved one.")
        return 0
    print(f"{len(result.problems)} problem{'s' if len(result.problems) != 1 else ''}. Fix them and run the check again.")
    return 1


def cmd_run_fake(args: argparse.Namespace) -> int:
    from .testing import FakeVigiora

    data_dir = args.data_dir or tempfile.mkdtemp(prefix="vigiora-addon-data-")
    fake = FakeVigiora(enroll_key=args.key, port=args.port, cameras=args.cameras)
    fake.start()
    env = fake.env(data_dir=data_dir, service_name=args.service)
    env.pop("VIGIORA_ADDON_POLL_SEC", None)
    print(f"Fake Vigiora server at {fake.url} with {args.cameras} camera(s), all assigned to every add-on.")
    print("Point your add-on at it:\n")
    for k, v in env.items():
        print(f"export {k}={v}")
    print("\nThe same, with the names today's Vigiora Server gives its runners: VIGIORA_URL, HAL_ENROLL_KEY, HAL_DATA_DIR.")
    print("Press Ctrl-C to stop. What the add-on posts is printed below.\n", flush=True)
    seen_e = seen_m = 0
    try:
        while True:
            ev, me = fake.events, fake.metrics
            for e in ev[seen_e:]:
                print(f"event   {e['service_name']}  camera={e['body'].get('monitor_id')}  label={e['body']['label']!r}  payload={json.dumps(e['body'].get('payload'))}", flush=True)
            for m in me[seen_m:]:
                print(f"metrics {m['service_name']}  {json.dumps(m['body'])}", flush=True)
            seen_e, seen_m = len(ev), len(me)
            time.sleep(0.3)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        fake.stop()
    return 0


_SUBST_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".toml", ".txt", ".cfg", ".ini", ""}


def _copy_template(src, dst: Path, subs: list[tuple[str, str]]) -> None:
    for item in src.iterdir():
        name = item.name
        if name.startswith("dot."):  # .gitignore travels as dot.gitignore: wheels drop dotfiles
            name = name[3:]
        for a, b in subs:
            name = name.replace(a, b)
        target = dst / name
        if item.is_dir():
            if item.name in ("__pycache__", ".pytest_cache"):
                continue
            target.mkdir(parents=True, exist_ok=True)
            _copy_template(item, target, subs)
        else:
            data = item.read_bytes()
            if Path(item.name).suffix in _SUBST_SUFFIXES or item.name in ("Dockerfile", "LICENSE", "dot.gitignore", "dot.dockerignore"):
                text = data.decode("utf-8")
                for a, b in subs:
                    text = text.replace(a, b)
                data = text.encode("utf-8")
            target.write_bytes(data)


def cmd_new(args: argparse.Namespace) -> int:
    dst = Path(args.dir)
    if dst.exists() and any(dst.iterdir()):
        print(f"error: {dst} is not empty", file=sys.stderr)
        return 2
    addon_id = args.id or re.sub(r"[^a-z0-9-]+", "-", dst.resolve().name.lower()).strip("-")
    if not ID_RE.fullmatch(addon_id):
        print(f'error: "{addon_id}" is not a valid add-on id (3 to 40 characters: lower-case letters, digits, hyphens, starting with a letter). Use --id.', file=sys.stderr)
        return 2
    name = args.name or addon_id.replace("-", " ").title()
    subs = [("hello-addon", addon_id), ("hello_addon", addon_id.replace("-", "_")), ("Hello Add-on", name)]
    dst.mkdir(parents=True, exist_ok=True)
    _copy_template(resources.files("vigiora_addon") / "_template", dst, subs)
    print(f"Created {dst} for the add-on {addon_id}.")
    print(f"Next: cd {dst} && vigiora-addon validate . && pip install -e . && pytest")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="vigiora-addon", description="Tools for Vigiora add-on authors.")
    p.add_argument("--version", action="version", version=f"vigiora-addon-kit {__version__}")
    sub = p.add_subparsers(dest="command", required=True)
    v = sub.add_parser("validate", help="run the checks the Vigiora cloud runs on a repository")
    v.add_argument("dir", nargs="?", default=".")
    v.add_argument("--json", action="store_true", help="machine-readable output")
    v.set_defaults(fn=cmd_validate)
    r = sub.add_parser("run-fake", help="start a fake Vigiora server and print the environment for your add-on")
    r.add_argument("--cameras", type=int, default=2)
    r.add_argument("--port", type=int, default=0, help="default: a free port")
    r.add_argument("--key", default="fake-enroll-key", help="the enrolment key the fake server accepts")
    r.add_argument("--service", default="", help="service name to put in the printed environment")
    r.add_argument("--data-dir", default="", help="where the add-on keeps its token (default: a new temporary folder)")
    r.set_defaults(fn=cmd_run_fake)
    n = sub.add_parser("new", help="create a new add-on repository from the template")
    n.add_argument("dir")
    n.add_argument("--id", default="", help="add-on id (default: from the folder name)")
    n.add_argument("--name", default="", help="display name (default: from the id)")
    n.set_defaults(fn=cmd_new)
    args = p.parse_args(argv)
    return args.fn(args)


if __name__ == "__main__":
    raise SystemExit(main())
