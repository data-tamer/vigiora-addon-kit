"""The Dockerfile rules for a `run.source: build` add-on (docs/addons/compose-rules.md, section 7).

Every base image is pinned by digest, `scratch` or an earlier stage; only a digest-pinned `# syntax=` line; RUN may
only use tmpfs mounts and --network=none|default. Port of dockerfile.ts in the cloud's packages/addon-manifest;
the shared cases in tests/compose-cases.json cover it.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

#: The largest Dockerfile the rules read.
DOCKERFILE_MAX_BYTES = 256 * 1024

_DIRECTIVE = re.compile(r"#[ \t\n\f\r]*([A-Za-z_]+)[ \t\n\f\r]*=[ \t\n\f\r]*(.*)")
_HEREDOC = re.compile(r"<<(-?)([\"']?)([A-Za-z_][A-Za-z0-9_]*)([\"']?)")
_ARG_REF = re.compile(r"\$(?:\{([A-Za-z_][A-Za-z0-9_]*)\}|([A-Za-z_][A-Za-z0-9_]*))")
_DIGEST_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/:]*@sha256:[a-f0-9]{64}")
_INT = re.compile(r"[+-]?[0-9]+")


@dataclass
class DockerfileCheck:
    #: Sentences, for the Dockerfile's own path.
    problems: list[str] = field(default_factory=list)
    #: The build arguments a FROM line reads (the compose file must not set them in build.args).
    from_args: list[str] = field(default_factory=list)


def _cut(s: str, sep: str) -> tuple[str, str, bool]:
    i = s.find(sep)
    return (s, "", False) if i < 0 else (s[:i], s[i + len(sep):], True)


def check_dockerfile(text: str) -> DockerfileCheck:
    c = DockerfileCheck()
    if len(text.encode("utf-8", "surrogatepass")) > DOCKERFILE_MAX_BYTES:
        c.problems.append(f"The Dockerfile is larger than {DOCKERFILE_MAX_BYTES >> 10} KB.")
        return c
    lines = text.replace("\r\n", "\n").split("\n")

    # Parser directives: the leading lines of the form "# key=value".
    for l in lines:
        m = _DIRECTIVE.fullmatch(l.strip())
        if not m:
            break
        key = m.group(1).lower()
        if key == "syntax":
            if not _DIGEST_REF.fullmatch(m.group(2).strip()):
                c.problems.append('The "# syntax=" line names a build frontend that is not pinned by digest (@sha256:...); pin it or remove the line.')
        elif key in ("check", "escape"):
            c.problems.append(f'The parser directive "# {key}=" is not allowed.')

    insts: list[tuple[int, str]] = []
    cur = ""
    start = 0
    i = 0
    while i < len(lines):
        t = lines[i].strip()
        if t == "" or t.startswith("#"):
            i += 1
            continue
        if cur == "":
            start = i + 1
        if t.endswith("\\"):
            cur += t[:-1] + " "
            i += 1
            continue
        cur += t
        full, cur = cur, ""
        f = full.split()
        kw = f[0].upper() if f else ""
        if kw in ("RUN", "COPY", "ADD", "ONBUILD"):
            # Here-documents: their bodies are text, not instructions.
            for hd in _HEREDOC.finditer(full):
                word = hd.group(3)
                dash = hd.group(1) == "-"
                while i + 1 < len(lines):
                    i += 1
                    body = lines[i]
                    if dash:
                        body = body.lstrip("\t")
                    if body.rstrip(" \r") == word:
                        break
        insts.append((start, full))
        i += 1
    if cur != "":
        insts.append((start, cur))

    globals_: dict[str, str | None] = {}  # ARGs before the first FROM, with their default
    stages: list[str] = []
    froms = 0

    def add(line: int, msg: str) -> None:
        c.problems.append(f"Line {line}: {msg}")

    def is_stage(ref: str) -> bool:
        low = ref.lower()
        if any(s != "" and s == low for s in stages):
            return True
        if _INT.fullmatch(ref):
            n = int(ref)
            if 0 <= n < froms:
                return True
        return False

    def pinned_or_stage(ref: str) -> bool:
        return ref.lower() == "scratch" or is_stage(ref) or _DIGEST_REF.fullmatch(ref) is not None

    def check(line: int, text: str) -> None:
        nonlocal froms
        f = text.split()
        if not f:
            return
        kw = f[0].upper()
        args = f[1:]
        if kw == "ONBUILD":
            check(line, " ".join(args))
        elif kw == "ARG":
            for a in args:
                name, d, has_def = _cut(a, "=")
                if name.upper().startswith("BUILDKIT_"):
                    add(line, f"the build argument {name} changes how BuildKit builds; it is not allowed.")
                if froms == 0:
                    globals_[name] = d.strip("\"'") if has_def else None
        elif kw == "FROM":
            i = 0
            while i < len(args) and args[i].startswith("--"):
                if not args[i].startswith("--platform="):
                    add(line, f"FROM uses {args[i]}; only --platform is allowed.")
                i += 1
            if i >= len(args):
                add(line, "FROM names no image.")
                froms += 1
                stages.append("")
                return
            ref = args[i]
            if "$" in ref:
                resolved = True
                for m in _ARG_REF.finditer(ref):
                    name = m.group(1) or m.group(2) or ""
                    c.from_args.append(name)
                    d = globals_.get(name)
                    if d is None:
                        resolved = False

                def sub(m: re.Match) -> str:
                    d = globals_.get(m.group(1) or m.group(2) or "")
                    return d if d is not None else m.group(0)

                ref = _ARG_REF.sub(sub, ref)
                if not resolved or "$" in ref:
                    add(line, f"FROM {args[i]} uses a build argument without a pinned default; write the image with its @sha256 digest.")
                    ref = ""
            if ref != "" and not pinned_or_stage(ref):
                add(line, f"the base image {ref} is not pinned by digest (@sha256:...). Pin it: docker buildx imagetools inspect {ref}")
            name = ""
            if i + 2 < len(args) and args[i + 1].lower() == "as":
                name = args[i + 2].lower()
            froms += 1
            stages.append(name)
        elif kw == "RUN":
            for a in args:
                if not a.startswith("--"):
                    break
                k, v, _ = _cut(a, "=")
                if k == "--mount":
                    typ = "bind"
                    for kv in v.split(","):
                        mk, mv, _h = _cut(kv, "=")
                        key = mk.lower()
                        if key == "type":
                            typ = mv.lower()
                        elif key == "from" and not pinned_or_stage(mv):
                            add(line, f"RUN --mount takes files from {mv}, which is not pinned by digest.")
                    if typ == "tmpfs":
                        pass
                    elif typ == "cache":
                        add(line, "RUN --mount=type=cache is not allowed: build caches are shared by every build on the machine, other add-ons included.")
                    else:
                        add(line, f"RUN --mount=type={typ} is not allowed (only type=tmpfs).")
                elif k == "--network":
                    if v not in ("none", "default"):
                        add(line, f"RUN --network={v} is not allowed (only none or default).")
                else:
                    add(line, f"RUN {k} is not allowed.")
        elif kw in ("COPY", "ADD"):
            for a in args:
                if not a.startswith("--"):
                    break
                if a.startswith("--from=") and not pinned_or_stage(a[len("--from="):]):
                    add(line, f"{kw} --from={a[len('--from='):]} takes files from an image that is not pinned by digest.")

    for line, t in insts:
        check(line, t)
    if froms == 0:
        c.problems.append("The Dockerfile has no FROM line.")
    return c
