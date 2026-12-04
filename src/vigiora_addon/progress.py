"""Start-up progress: what the add-on is doing before it is ready, so Vigiora's card can show it and the time left.

It travels in the heartbeat the add-on already sends (POST /api/hal/metrics) as `extra.progress`:

    {"stage": "downloading_model", "detail": "Depth Anything V2 Small",
     "done": 1288490188, "total": 4724464025, "unit": "bytes", "eta_s": 180,
     "ready": false, "error": "not enough GPU memory"}

Every field but `stage` and `ready` is optional. Vigiora shows an unknown stage as "starting", estimates the time
left from how `done` changes when `eta_s` is missing, and shows `error` at once with a Retry button. Stage
"pulling" (the image download, before the add-on runs) is reported by Vigiora itself.

Use it through the client:

    client.progress("downloading_model", done=0, total=size, detail="Depth Anything V2 Small")
    ...
    client.ready()                         # or client.failed("not enough GPU memory")

or let `track_folder()` / `download_model()` report a download by itself.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

STAGES = ("pulling", "downloading_model", "loading_model", "warming_up", "starting")
UNITS = ("bytes", "items", "percent")
DETAIL_MAX = 80
ERROR_MAX = 200
NOT_READY_EVERY_S = 3.0          # how often to post while not ready (Vigiora accepts every 2 to 5 s)


def build(stage: str, *, done: float | None = None, total: float | None = None, unit: str = "bytes",
          eta_s: float | None = None, detail: str | None = None, ready: bool = False,
          error: str | None = None) -> dict[str, Any]:
    """The `extra.progress` object, checked. Raises ValueError for a stage or unit Vigiora does not know."""
    if stage not in STAGES:
        raise ValueError(f"stage must be one of {', '.join(STAGES)}, not {stage!r}")
    p: dict[str, Any] = {"stage": stage, "ready": bool(ready)}
    if detail:
        p["detail"] = str(detail)[:DETAIL_MAX]
    if done is not None or total is not None:
        if unit not in UNITS:
            raise ValueError(f"unit must be one of {', '.join(UNITS)}, not {unit!r}")
        p["unit"] = unit
        if done is not None:
            p["done"] = max(0, int(done)) if unit == "bytes" else max(0.0, float(done))
        if total is not None:
            p["total"] = max(0, int(total)) if unit == "bytes" else max(0.0, float(total))
    if eta_s is not None:
        p["eta_s"] = max(0, int(round(eta_s)))
    if error:
        p["error"] = str(error)[:ERROR_MAX]
    return p


class Eta:
    """Time left from how fast `done` grows (an average over the last ~30 s, so one slow moment does not jump)."""

    def __init__(self, window_s: float = 30.0, clock: Callable[[], float] = time.monotonic):
        self.window_s = window_s
        self.clock = clock
        self.samples: list[tuple[float, float]] = []

    def update(self, done: float, total: float | None) -> float | None:
        now = self.clock()
        self.samples.append((now, done))
        while len(self.samples) > 2 and now - self.samples[0][0] > self.window_s:
            self.samples.pop(0)
        if not total or len(self.samples) < 2:
            return None
        (t0, d0), (t1, d1) = self.samples[0], self.samples[-1]
        rate = (d1 - d0) / (t1 - t0) if t1 > t0 else 0.0
        if rate <= 0:
            return None
        return max(0.0, (total - done) / rate)


def folder_bytes(path: str | os.PathLike) -> int:
    """Bytes in a folder, partial downloads included (links are not followed, so a cache is not counted twice)."""
    n = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                st = os.lstat(os.path.join(root, f))
            except OSError:
                continue
            if not os.path.islink(os.path.join(root, f)):
                n += st.st_size
    return n


@contextmanager
def track_folder(report: Callable[[dict[str, Any]], None], folder: str | os.PathLike, total: int, *,
                 stage: str = "downloading_model", detail: str | None = None,
                 every_s: float = NOT_READY_EVERY_S) -> Iterator[None]:
    """While the block runs, report how full `folder` is against `total` bytes, with the time left.

    Works with any downloader that writes into a folder (Hugging Face, torch hub, curl). Bytes already there
    before the block count as done, so a resumed download starts its bar where it stopped."""
    folder = Path(folder)
    stop = threading.Event()
    eta = Eta()

    def once() -> None:
        done = min(folder_bytes(folder), total) if folder.exists() else 0
        report(build(stage, done=done, total=total, unit="bytes", eta_s=eta.update(done, total), detail=detail))

    def loop() -> None:
        while not stop.wait(every_s):
            try:
                once()
            except Exception:  # noqa: BLE001 - a report that fails must never break the download
                pass

    once()
    t = threading.Thread(target=loop, name="vigiora-progress", daemon=True)
    t.start()
    try:
        yield
    finally:
        stop.set()
        t.join(timeout=every_s + 1)


def hf_repo_bytes(repo_id: str, revision: str | None = None) -> int:
    """Total download size of a Hugging Face model (needs huggingface_hub)."""
    from huggingface_hub import HfApi  # optional dependency: only add-ons that use Hugging Face need it
    info = HfApi().model_info(repo_id, revision=revision, files_metadata=True)
    return sum(int(getattr(s, "size", 0) or 0) for s in (info.siblings or []))


_DOWNLOAD_SCRIPT = """
import json, sys
from huggingface_hub import snapshot_download
repo, rev, cache, pats = sys.argv[1], sys.argv[2] or None, sys.argv[3] or None, json.loads(sys.argv[4])
print(snapshot_download(repo, revision=rev, cache_dir=cache, allow_patterns=pats), flush=True)
"""
STALL_S = 60.0          # no new bytes for this long: the download is stuck (seen with hf-xet), cancel and retry
ATTEMPTS = 3


def download_model(report: Callable[[dict[str, Any]], None], repo_id: str, *, detail: str | None = None,
                   cache_dir: str | os.PathLike | None = None, revision: str | None = None,
                   allow_patterns: list[str] | None = None, stall_s: float = STALL_S, attempts: int = ATTEMPTS,
                   every_s: float = NOT_READY_EVERY_S) -> str:
    """Download a Hugging Face model, reporting bytes and the time left. Returns the local folder.

    The download runs in a child process, so a stuck one can be stopped: with no new bytes for `stall_s` it is
    cancelled and tried again, the retries without hf-xet (plain HTTP), and the card says so. Needs
    huggingface_hub (it comes with transformers). Already downloaded: returns at once."""
    import json
    import subprocess
    import sys
    from huggingface_hub.constants import HF_HUB_CACHE
    cache = Path(cache_dir or HF_HUB_CACHE)
    folder = cache / ("models--" + repo_id.replace("/", "--"))
    try:
        total = hf_repo_bytes(repo_id, revision)
    except Exception:  # noqa: BLE001 - offline or private: download without a total
        total = 0
    label = detail or repo_id.split("/")[-1]
    eta = Eta()
    last_err = ""
    for attempt in range(max(1, attempts)):
        env = dict(os.environ)
        if attempt > 0:
            env["HF_HUB_DISABLE_XET"] = "1"
        note = label if attempt == 0 else f"{label} (retry {attempt}, the download had stalled)"[:DETAIL_MAX]
        report(build("downloading_model", detail=note))          # the card shows each attempt at once
        proc = subprocess.Popen([sys.executable, "-c", _DOWNLOAD_SCRIPT, repo_id, revision or "",
                                 str(cache_dir or ""), json.dumps(allow_patterns)],
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        seen, since = -1, time.monotonic()
        while True:
            try:
                out, err = proc.communicate(timeout=every_s)
                break
            except subprocess.TimeoutExpired:
                pass
            done = folder_bytes(folder) if folder.exists() else 0
            if done != seen:
                seen, since = done, time.monotonic()
            if total:
                report(build("downloading_model", done=min(done, total), total=total, unit="bytes",
                             eta_s=eta.update(min(done, total), total), detail=note))
            else:
                report(build("downloading_model", detail=note))
            if time.monotonic() - since > stall_s:
                proc.kill()
                proc.communicate()
                out, err = "", f"no new bytes for {int(stall_s)} s"
                break
        if proc.returncode == 0 and out.strip():
            return out.strip().splitlines()[-1]
        last_err = (err or "").strip().splitlines()[-1:] or ["failed"]
        last_err = last_err[0][:150]
    raise RuntimeError(f"could not download {label}: {last_err}")
