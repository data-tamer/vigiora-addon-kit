"""The Dockerfile rules for a `run.source: build` add-on (docs/addons/compose-rules.md, section 7).

A strict subset of the Dockerfile language. Nothing tries to follow BuildKit's parser; whatever lies outside the
subset is refused, so the server (Go), the cloud (TypeScript) and this port read every accepted file the same way.
Port of dockerfile.ts in the cloud's packages/addon-manifest; the shared cases in tests/compose-cases.json cover it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

#: The largest Dockerfile the rules read.
DOCKERFILE_MAX_BYTES = 256 * 1024

_DIGEST_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/:]*@sha256:[a-f0-9]{64}")
_KEYWORD = re.compile(r"([A-Za-z]+)(?:[ \t]|$)")
#: A parser directive before the first instruction, in any case and spacing.
_DIRECTIVE = re.compile(r"#[ \t]*(syntax|escape|check)[ \t]*=", re.I)
_STAGE_NAME = re.compile(r"[a-z][a-z0-9_.-]{0,62}")
_PLATFORM = re.compile(r"[a-z0-9]+(/[a-z0-9._-]+){0,2}")
_CANONICAL_INT = re.compile(r"0|-?[1-9][0-9]*")
_AS = re.compile(r"[aA][sSſ]")

_INSTRUCTIONS = frozenset((
    "FROM", "RUN", "COPY", "ADD", "ENV", "ARG", "WORKDIR", "USER", "EXPOSE", "CMD", "ENTRYPOINT", "LABEL",
    "HEALTHCHECK", "STOPSIGNAL", "SHELL",
))
#: The flags each instruction may have: "=" says the flag needs a value, "" that it takes none.
_FLAGS = {
    "FROM": {"--platform": "="},
    "COPY": {"--from": "=", "--chown": "=", "--chmod": "=", "--link": ""},
    "ADD": {"--chown": "=", "--chmod": "=", "--link": ""},
    "HEALTHCHECK": {"--interval": "=", "--timeout": "=", "--start-period": "=", "--start-interval": "=", "--retries": "="},
}
#: Go's unicode.IsSpace (what strings.TrimSpace and strings.Fields use).
_GO_SPACE = frozenset(
    "\t\n\v\f\r \u0085      　" + "".join(chr(c) for c in range(0x2000, 0x200B))
)


@dataclass
class DockerfileCheck:
    #: Sentences, for the Dockerfile's own path.
    problems: list[str] = field(default_factory=list)


def _trim_space(s: str) -> str:
    a, b = 0, len(s)
    while a < b and s[a] in _GO_SPACE:
        a += 1
    while b > a and s[b - 1] in _GO_SPACE:
        b -= 1
    return s[a:b]


def _fields(s: str) -> list[str]:
    out: list[str] = []
    cur: list[str] = []
    for ch in s:
        if ch in _GO_SPACE:
            if cur:
                out.append("".join(cur))
            cur = []
        else:
            cur.append(ch)
    if cur:
        out.append("".join(cur))
    return out


def _cut(s: str, sep: str) -> tuple[str, str, bool]:
    i = s.find(sep)
    return (s, "", False) if i < 0 else (s[:i], s[i + len(sep):], True)


def _go_lower(s: str) -> str:
    """Go's strings.ToLower on the characters the checks look for (U+0130 lowers to a plain "i" there)."""
    return s.replace("İ", "i").lower()


def _js_quote(s: str) -> str:
    return json.dumps(s, ensure_ascii=False, separators=(",", ":"))


def check_dockerfile(inp: "str | bytes") -> DockerfileCheck:
    """Applies the Dockerfile rules (the strict subset). Bytes are checked as UTF-8 text; a string is taken as it is."""
    c = DockerfileCheck()

    def fail(m: str) -> DockerfileCheck:
        c.problems.append(m)
        return c

    too_big = f"The Dockerfile is larger than {DOCKERFILE_MAX_BYTES >> 10} KB."
    if isinstance(inp, str):
        if len(inp.encode("utf-8", "replace")) > DOCKERFILE_MAX_BYTES:
            return fail(too_big)
        text = inp
    else:
        if len(inp) > DOCKERFILE_MAX_BYTES:
            return fail(too_big)
        try:
            text = bytes(inp).decode("utf-8")  # strict; a leading byte order mark is kept
        except UnicodeDecodeError:
            return fail("The Dockerfile is not UTF-8 text.")
    if "﻿" in text:
        return fail("The Dockerfile has a byte order mark (BOM); save it as UTF-8 without one.")
    if "\x00" in text:
        return fail("The Dockerfile contains a NUL character.")
    if "<<" in text:
        return fail('The Dockerfile contains "<<". Here-documents are not allowed (and "<<" is refused anywhere, also in quotes or comments, so every checker reads the file the same way): put the text in a file and COPY it.')
    raw = text.split("\n")
    for i, l in enumerate(raw):
        if l.endswith("\r"):
            l = l[:-1]
        if "\r" in l:
            return fail(f"Line {i + 1} has a carriage return that does not end the line; use LF or CRLF line ends.")
        raw[i] = l

    # Lines into instructions. A line continues on the next when its last character is a backslash; a comment or
    # blank line inside a continued instruction is refused, and so is a backslash followed by spaces at the end of a line.
    insts: list[tuple[int, str]] = []
    cur, start, in_cont, seen_inst = "", 0, False, False
    for i, l in enumerate(raw):
        t = l.lstrip(" \t")
        if in_cont and (_trim_space(l) == "" or t.startswith("#")):
            c.problems.append(f"Line {i + 1}: a blank line or a comment inside an instruction continued with \\ is not allowed.")
            continue
        if not in_cont:
            if _trim_space(l) == "":
                continue
            if t.startswith("#"):
                if not seen_inst and _DIRECTIVE.match(t):
                    c.problems.append(f"Line {i + 1}: parser directives (# syntax=, # escape=, # check=) are not allowed.")
                continue
            start = i + 1
            seen_inst = True
        if l.rstrip(" \t").endswith("\\") and not l.endswith("\\"):
            c.problems.append(f"Line {i + 1}: a backslash that continues the line must be its last character (no spaces after it).")
        if l.endswith("\\"):
            cur += l[:-1]
            in_cont = True
            continue
        insts.append((start, cur + l))
        cur, in_cont = "", False
    if in_cont:
        c.problems.append("The last instruction ends with a backslash.")

    stages: list[str] = []  # names of the stages so far ("" unnamed)

    def add(line: int, msg: str) -> None:
        c.problems.append(f"Line {line}: {msg}")

    def is_earlier_stage(ref: str, before: int, by_index: bool) -> bool:
        """ref names one of the first `before` stages, by name or (by_index) by number."""
        if before <= 0:
            return False
        if _CANONICAL_INT.fullmatch(ref):
            n = int(ref)
            return by_index and 0 <= n < before
        return any(s != "" and s == ref for s in stages[:before])

    for line, text_ in insts:
        body = text_.lstrip(" \t")
        m = _KEYWORD.match(body)
        if not m:
            f0 = _fields(body)
            add(line, f"{_js_quote(f0[0] if f0 else '')} is not an instruction.")
            continue
        kw = m.group(1).upper()
        if kw not in _INSTRUCTIONS:
            add(line, f"the instruction {kw} is not allowed.")
            continue
        if not stages and kw not in ("FROM", "ARG"):
            add(line, "only ARG may come before the first FROM.")
        rest = body[len(m.group(1)):].lstrip(" \t")
        # Flags: the leading words that start with "--".
        flags: dict[str, str] = {}
        while True:
            f = _fields(rest)
            if not f or not f[0].startswith("--"):
                break
            tok = f[0]
            if not rest.startswith(tok):
                # Words separated by a space other than a blank or a tab cannot be told apart reliably.
                add(line, "the flags must be separated by plain spaces or tabs.")
                rest = ""
                break
            rest = rest[len(tok):].lstrip(" \t")
            if any(q in tok for q in ('"', "'", "`")):
                add(line, f"the flag {tok} contains a quote; flags may not be quoted.")
                continue
            name, val, has_val = _cut(tok, "=")
            allowed = _FLAGS.get(kw, {})
            known = name in allowed
            want = allowed.get(name, "")
            if kw == "RUN":
                add(line, f"RUN may not have flags ({tok}): no --mount, --network, --security or --device.")
            elif not known:
                add(line, f"{kw} does not allow the flag {name}.")
            elif want == "=" and (not has_val or val == ""):
                add(line, f"the flag {name} needs a value written {name}=<value>.")
            elif want == "" and has_val:
                add(line, f"the flag {name} takes no value.")
            elif name in flags:
                add(line, f"the flag {name} is given twice.")
            else:
                flags[name] = val
        if kw == "FROM":
            p = flags.get("--platform")
            if p is not None and not _PLATFORM.fullmatch(p) and p not in ("$BUILDPLATFORM", "$TARGETPLATFORM", "${BUILDPLATFORM}", "${TARGETPLATFORM}"):
                add(line, f"FROM --platform={p}: the platform must be written out (for example linux/amd64) or be $BUILDPLATFORM or $TARGETPLATFORM.")
            f = _fields(rest)
            name = ""
            if len(f) == 1:
                pass
            elif len(f) == 3 and _AS.fullmatch(f[1]):
                name = f[2]
                if not _STAGE_NAME.fullmatch(name):
                    add(line, f"the stage name {_js_quote(name)} must be lower-case letters, digits, '.', '_' or '-', starting with a letter.")
            else:
                add(line, "FROM must be written FROM <image> or FROM <image> AS <name>.")
            if f:
                ref = f[0]
                if "$" in ref:
                    add(line, f"FROM {ref} uses a variable; write the image out, pinned by digest (name@sha256:...).")
                elif ref == "scratch" or is_earlier_stage(ref, len(stages), False):
                    pass
                elif not _DIGEST_REF.fullmatch(ref):
                    add(line, f"the base image {ref} is not pinned by digest (@sha256:...). Pin it: docker buildx imagetools inspect {ref}")
            stages.append(name)
        elif kw == "COPY":
            frm = flags.get("--from")
            if frm is not None and not is_earlier_stage(frm, len(stages) - 1, True):
                add(line, f"COPY --from={frm} must name an earlier stage of this Dockerfile (by its name or number); to copy from an image, add a stage FROM <image>@sha256:... AS <name>.")
        elif kw == "ADD":
            src = rest
            if _trim_space(rest).startswith("["):
                lst: list[str] | None = None
                try:
                    v = json.loads(_trim_space(rest))
                    if isinstance(v, list) and all(isinstance(x, str) or x is None for x in v):
                        lst = ["" if x is None else x for x in v]
                except ValueError:
                    pass
                if lst is None:
                    add(line, 'ADD in the ["source", "destination"] form could not be read.')
                elif len(lst) > 1:
                    src = " ".join(lst[:-1])
            else:
                f = _fields(rest)
                if len(f) > 1:
                    src = " ".join(f[:-1])
            low = _go_lower(src)
            if "://" in low or "git@" in low or low.startswith("http:") or low.startswith("https:"):
                add(line, "ADD may only take files of the repository; it does not download (use RUN with a pinned download, which the reviewer reads).")
            elif "$" in src:
                add(line, "ADD sources may not use variables.")
        elif kw == "ARG":
            for a in _fields(rest):
                name = _cut(a, "=")[0]
                if name.upper().startswith("BUILDKIT_"):
                    add(line, f"the build argument {name} changes how BuildKit builds; it is not allowed.")
    if not stages:
        c.problems.append("The Dockerfile has no FROM line.")
    return c
