"""Turns the recorder's JSON-lines output into tests/parity/corpus.json.gz (deduplicated, blobs by hash)."""
import base64, gzip, hashlib, json, sys
from pathlib import Path

out_dir, dest = Path(sys.argv[1]), Path(sys.argv[2])
blobs: dict[str, str] = {}
repos, seen = [], set()
for line in (out_dir / "calls.jsonl").read_text().split("\n"):
    if not line:
        continue
    c = json.loads(line)
    files = {}
    for path, b64 in c["files"].items():
        h = hashlib.sha256(base64.b64decode(b64)).hexdigest()
        blobs.setdefault(h, b64)
        files[path] = h
    key = json.dumps(files, sort_keys=True)
    if key in seen:
        continue
    seen.add(key)
    repos.append({"files": files, "ok": c["ok"], "problems": c["problems"]})
units: dict[str, list] = {}
useen = set()
for line in (out_dir / "units.jsonl").read_text().split("\n"):
    if not line:
        continue
    u = json.loads(line)
    k = json.dumps([u["kind"], u["input"]], sort_keys=True)
    if k in useen:
        continue
    useen.add(k)
    units.setdefault(u["kind"], []).append({"input": u["input"], "output": u["output"]})
commit = (out_dir / "commit.txt").read_text().strip()
corpus = {"source": {"repository": "vigiora-cloud", "package": "packages/addon-manifest", "commit": commit},
          "blobs": blobs, "repos": repos, "units": units}
dest.parent.mkdir(parents=True, exist_ok=True)
with gzip.GzipFile(dest, "wb", mtime=0) as f:
    f.write(json.dumps(corpus, sort_keys=True).encode())
print(f"{len(repos)} repositories, {sum(len(v) for v in units.values())} unit cases, {len(blobs)} blobs -> {dest}")
