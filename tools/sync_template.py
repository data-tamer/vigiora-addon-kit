"""Copies the template repository into src/vigiora_addon/_template, which `vigiora-addon new` hands out.

Usage: python tools/sync_template.py [path to vigiora-addon-template]   (default: ../vigiora-addon-template)
Run it after the template changes, then commit the result. tests/test_cli.py checks that the copy is valid.
"""
import shutil
import sys
from pathlib import Path

SKIP = {".git", ".venv", "__pycache__", ".pytest_cache", ".vigiora-addon-data", "secrets", "build", "dist"}

src = Path(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent.parent / "vigiora-addon-template")
dst = Path(__file__).resolve().parent.parent / "src" / "vigiora_addon" / "_template"
if not (src / "vigiora-addon.yaml").is_file():
    sys.exit(f"{src} does not look like the template repository")
if dst.exists():
    shutil.rmtree(dst)


def ignore(_dir, names):
    return [n for n in names if n in SKIP or n.endswith(".egg-info")]


shutil.copytree(src, dst, ignore=ignore)
# Wheels leave out dotfiles, so they travel as dot.<name> and `vigiora-addon new` renames them back.
for p in list(dst.iterdir()):
    if p.name.startswith(".") and p.is_file():
        p.rename(dst / ("dot" + p.name))
print(f"copied {src} -> {dst}")
