"""The Dockerfile rules for a `run.source: build` add-on (docs/addons/compose-rules.md, section 7).

A strict subset of the Dockerfile language. Nothing tries to follow BuildKit's parser; whatever lies outside the
subset is refused, so the server (Go), the cloud (TypeScript) and this port read every accepted file the same way.
The first rule is that the file is printable ASCII (plus tab, LF and CR before LF): every later rule reads ASCII
only and words are split on space and tab only.
Port of dockerfile.ts in the cloud's packages/addon-manifest; the shared cases in tests/compose-cases.json cover it.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .duration import parse_duration

#: The largest Dockerfile the rules read.
DOCKERFILE_MAX_BYTES = 256 * 1024

_DIGEST_REF = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\-/:]*@sha256:[a-f0-9]{64}")
_KEYWORD = re.compile(r"([A-Za-z]+)(?:[ \t]|$)")
#: A parser directive before the first instruction, in any case and spacing.
_DIRECTIVE = re.compile(r"#[ \t]*(syntax|escape|check)[ \t]*=", re.I)
_STAGE_NAME = re.compile(r"[a-z][a-z0-9_.-]{0,62}")
_PLATFORM = re.compile(r"[a-z0-9]+(/[a-z0-9._-]+){0,2}")
_CANONICAL_INT = re.compile(r"0|-?[1-9][0-9]*")
_SURROGATE = re.compile("[\ud800-\udfff]")
_CHOWN = re.compile(r"[A-Za-z0-9_.-]+(:[A-Za-z0-9_.-]+)?")
_KV = re.compile(r"[A-Za-z0-9_.-]+=")
_ARG = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(=|$)")
_CHMOD = re.compile(r"[0-7]{3,4}")
_FROM_REF = re.compile(r"[a-z0-9][a-z0-9_.-]*")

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
@dataclass
class DockerfileCheck:
    #: Sentences, for the Dockerfile's own path.
    problems: list[str] = field(default_factory=list)
    #: The external images its FROM lines name (pinned by digest), in order; not scratch, not stages.
    bases: list[str] = field(default_factory=list)
    #: The file as the checker read it, in order (stage, keyword, flags, args) for the differential tests.
    instructions: list[dict] = field(default_factory=list)


def _words(s: str) -> list[str]:
    """Words, split on space and tab only."""
    return [w for w in re.split(r"[ \t]+", s) if w]


def _cut(s: str, sep: str) -> tuple[str, str, bool]:
    i = s.find(sep)
    return (s, "", False) if i < 0 else (s[:i], s[i + len(sep):], True)


def _go_lower(s: str) -> str:
    """Go's strings.ToLower on what can be in an ASCII file (or a decoded JSON string)."""
    return s.replace("\u0130", "i").lower()


def _js_quote(s: str) -> str:
    return json.dumps(s, ensure_ascii=False, separators=(",", ":"))


def _shell_words(s: str) -> "list[str] | None":
    """ENV, LABEL and ARG words, as the Dockerfile splits them: spaces and tabs separate words outside quotes; "..." and
    '...' quote; a backslash outside single quotes takes the next character. None when a quote is not closed or a
    backslash ends the text."""
    out: list[str] = []
    cur: list[str] = []
    in_word = False
    quote = ""
    i, n = 0, len(s)
    while i < n:
        ch = s[i]
        if quote == "'":
            if ch == "'":
                quote = ""
            cur.append(ch)
        elif ch == "\\":
            if i + 1 >= n:
                return None
            cur.append(ch + s[i + 1])
            i += 1
            in_word = True
        elif quote == '"':
            if ch == '"':
                quote = ""
            cur.append(ch)
        elif ch in " \t":
            if in_word:
                out.append("".join(cur))
                cur = []
                in_word = False
        else:
            if ch in "\"'":
                quote = ch
            cur.append(ch)
            in_word = True
        i += 1
    if quote:
        return None
    if in_word:
        out.append("".join(cur))
    return out


def _ascii_problem(t: bytes) -> str:
    """The first byte outside the alphabet: printable ASCII, tab, LF, and CR only right before LF."""
    line = 1
    n = len(t)
    for i, b in enumerate(t):
        if b == 0x0A:
            line += 1
        elif b == 0x09 or 0x20 <= b <= 0x7E:
            continue
        elif b == 0x0D and i + 1 < n and t[i + 1] == 0x0A:
            continue
        elif b == 0x0D:
            return f"Line {line} has a carriage return (0x0D) that does not end the line; use LF or CRLF line ends."
        else:
            what = "a byte that is not ASCII (a letter with an accent, a special space, a byte order mark or other non-ASCII text)" if b >= 0x80 else "a control character"
            return f"Line {line} has {what} (byte 0x{b:02X}). A Dockerfile must be plain printable ASCII: letters, digits, punctuation, spaces, tabs and line ends only."
    return ""


def _flag_value_problem(name: str, val: str) -> str:
    def dur(minimum: float, min_text: str) -> str:
        d = parse_duration(val)
        if d is None or d < minimum:
            return f"HEALTHCHECK {name}={val}: write a duration with its unit (for example 30s) of at least {min_text}."
        return ""

    if name == "--chown":
        return "" if _CHOWN.fullmatch(val) else f"the flag --chown={val} must be a user, or user:group, of letters, digits, '_', '.' or '-'."
    if name == "--chmod":
        return "" if _CHMOD.fullmatch(val) else f"the flag --chmod={val} must be 3 or 4 octal digits (for example 0755)."
    if name == "--from":
        return "" if _FROM_REF.fullmatch(val) else f"the flag --from={val} must be the name or number of an earlier stage (lower-case letters, digits, '_', '.', '-')."
    if name in ("--interval", "--timeout", "--start-period"):
        return dur(5e9, "5s")
    if name == "--start-interval":
        return dur(1e9, "1s")
    if name == "--retries":
        if _CANONICAL_INT.fullmatch(val) and 1 <= int(val) <= 10:
            return ""
        return f"HEALTHCHECK --retries={val} must be a whole number from 1 to 10."
    return ""


def _source_problem(kw: str, src: str, from_stage: bool) -> str:
    """One COPY or ADD source: a path in the build context, or (COPY --from) in that stage; nothing names anything off the machine."""
    low = _go_lower(src)
    if src == "":
        return f"{kw} has an empty source."
    if "$" in src:
        return f"{kw} sources may not use variables ({src})."
    if "@" in src or "://" in src or src.startswith("//") or low.endswith(".git") or ".git#" in low or ":" in src or "\\" in src:
        return f"{kw} may only take files of the repository ({src} looks like a download, a Git repository or a remote path); it does not download (use RUN with a pinned download, which the reviewer reads)."
    if from_stage:
        return ""
    if src.startswith("/"):
        return f"{kw} source {src} is an absolute path; sources are paths inside the build context, written relative to it."
    if ".." in src.split("/"):
        return f'{kw} source {src} uses ".."; sources stay inside the build context.'
    return ""


def check_dockerfile(inp: "str | bytes") -> DockerfileCheck:
    """Applies the Dockerfile rules (the strict subset). A string is taken as its UTF-8 bytes."""
    c = DockerfileCheck()

    def fail(m: str) -> DockerfileCheck:
        c.problems.append(m)
        return c

    data = _SURROGATE.sub("\ufffd", inp).encode("utf-8") if isinstance(inp, str) else bytes(inp)
    if len(data) > DOCKERFILE_MAX_BYTES:
        return fail(f"The Dockerfile is larger than {DOCKERFILE_MAX_BYTES >> 10} KB.")
    ap = _ascii_problem(data)
    if ap:
        return fail(ap)
    text = data.decode("ascii")
    if "<<" in text:
        return fail('The Dockerfile contains "<<". Here-documents are not allowed (and "<<" is refused anywhere, also in quotes or comments, so every checker reads the file the same way): put the text in a file and COPY it.')
    raw = [l[:-1] if l.endswith("\r") else l for l in text.split("\n")]

    # Lines into instructions. A line continues on the next when its last character is a backslash; an empty line or a
    # comment inside a continued instruction is refused, and so is a backslash followed by spaces at the end of a line.
    insts: list[tuple[int, str]] = []
    cur, start, in_cont, seen_inst = "", 0, False, False
    for i, l in enumerate(raw):
        t = l.lstrip(" \t")
        if in_cont and (t == "" or t.startswith("#")):
            c.problems.append(f"Line {i + 1}: a blank line or a comment inside an instruction continued with \\ is not allowed.")
            continue
        if not in_cont:
            if t == "":
                continue
            if t.startswith("#"):
                if not seen_inst and _DIRECTIVE.match(t):
                    c.problems.append(f"Line {i + 1}: parser directives (# syntax=, # escape=, # check=) are not allowed.")
                continue
            start = i + 1
            seen_inst = True
        # The line's ending: exactly one backslash as its very last character continues it. Two or more backslashes, or a
        # backslash followed by spaces or tabs, are refused.
        trimmed = l.rstrip(" \t")
        n_back = len(trimmed) - len(trimmed.rstrip("\\"))
        if n_back >= 2:
            c.problems.append(f"Line {i + 1} ends with {n_back} backslashes; a line may end with at most one (which continues it on the next line).")
            insts.append((start, cur + l))
            cur, in_cont = "", False
            continue
        if trimmed.endswith("\\") and not l.endswith("\\"):
            c.problems.append(f"Line {i + 1}: a backslash that continues the line must be its last character (no spaces after it).")
        if l.endswith("\\"):
            cur += l[:-1]
            in_cont = True
            continue
        insts.append((start, cur + l))
        cur, in_cont = "", False
    if in_cont:
        c.problems.append("The last instruction ends with a backslash.")

    def add(line: int, msg: str) -> None:
        c.problems.append(f"Line {line}: {msg}")

    stages: list[str] = []  # names of the stages so far ("" unnamed)

    def is_earlier_stage(ref: str, before: int, by_index: bool) -> bool:
        """The first `before` stages, by name or (by_index) by number."""
        if before <= 0 or before > len(stages):
            return False
        if _CANONICAL_INT.fullmatch(ref):
            return by_index and 0 <= int(ref) < before
        return any(s != "" and s == ref for s in stages[:before])

    for line, itext in insts:
        body = itext.lstrip(" \t")
        m = _KEYWORD.match(body)
        if not m:
            add(line, f"{_js_quote((_words(body) or [''])[0])} is not an instruction.")
            continue
        kw = m.group(1).upper()
        if kw not in _INSTRUCTIONS:
            add(line, f"the instruction {kw} is not allowed.")
            continue
        if not stages and kw not in ("FROM", "ARG"):
            add(line, "only ARG may come before the first FROM.")
        # Flags: the leading words that start with "--". Each round takes one word off the front.
        args = _words(body[len(m.group(1)):])
        flags: dict[str, str] = {}
        while args and args[0].startswith("--"):
            tok = args[0]
            args = args[1:]
            if any(q in tok for q in "\"'`"):
                add(line, f"the flag {tok} contains a quote; flags may not be quoted.")
                continue
            name, val, has_val = _cut(tok, "=")
            known = name in _FLAGS.get(kw, {})
            want = _FLAGS[kw][name] if known else ""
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
                msg = _flag_value_problem(name, val)
                if msg:
                    add(line, msg)
        rest = " ".join(args)
        every = _words(body[len(m.group(1)):])
        c.instructions.append({"stage": len(stages) if kw == "FROM" else len(stages) - 1, "keyword": kw, "flags": every[: len(every) - len(args)], "args": rest})
        if kw == "FROM":
            p = flags.get("--platform")
            if p is not None and not _PLATFORM.fullmatch(p) and p not in ("$BUILDPLATFORM", "$TARGETPLATFORM", "${BUILDPLATFORM}", "${TARGETPLATFORM}"):
                add(line, f"FROM --platform={p}: the platform must be written out (for example linux/amd64) or be $BUILDPLATFORM or $TARGETPLATFORM.")
            name = ""
            if len(args) == 1:
                pass
            elif len(args) == 3 and args[1].lower() == "as":
                name = args[2]
                if not _STAGE_NAME.fullmatch(name):
                    add(line, f"the stage name {_js_quote(name)} must be lower-case letters, digits, '.', '_' or '-', starting with a letter.")
            else:
                add(line, "FROM must be written FROM <image> or FROM <image> AS <name>.")
            if args:
                ref = args[0]
                if "$" in ref:
                    add(line, f"FROM {ref} uses a variable; write the image out, pinned by digest (name@sha256:...).")
                elif ref == "scratch" or is_earlier_stage(ref, len(stages), False):
                    pass
                elif not _DIGEST_REF.fullmatch(ref):
                    add(line, f"the base image {ref} is not pinned by digest (@sha256:...). Pin it: docker buildx imagetools inspect {ref}")
                else:
                    c.bases.append(ref)
            stages.append(name)
        elif kw in ("COPY", "ADD"):
            frm = flags.get("--from")
            from_stage = frm is not None
            if from_stage and not is_earlier_stage(frm, len(stages) - 1, True):
                add(line, f"COPY --from={frm} must name an earlier stage of this Dockerfile (by its name or number); to copy from an image, add a stage FROM <image>@sha256:... AS <name>.")
            if rest.startswith("["):
                try:
                    v = json.loads(rest)
                except (ValueError, RecursionError):
                    v = None
                if not isinstance(v, list) or not all(x is None or isinstance(x, str) for x in v):
                    add(line, f'{kw} in the ["source", "destination"] form could not be read.')
                    continue
                lst = ["" if x is None else x for x in v]
            else:
                lst = args
            if len(lst) < 2:
                add(line, f"{kw} needs at least one source and a destination.")
                continue
            for src in lst[:-1]:
                msg = _source_problem(kw, src, from_stage)
                if msg:
                    add(line, msg)
        elif kw in ("ENV", "LABEL"):
            ws = _shell_words(rest)
            if ws is None or not ws:
                add(line, f"{kw} could not be read (a quote is not closed, or it is empty).")
            else:
                for w in ws:
                    if not _KV.match(w):
                        add(line, f"{kw} must be written as name=value pairs ({_js_quote(w)} is not one); the old form {kw} name value is not allowed.")
                        break
        elif kw == "ARG":
            ws = _shell_words(rest)
            if ws is None or not ws:
                add(line, "ARG could not be read (a quote is not closed, or it is empty).")
            else:
                for w in ws:
                    if not _ARG.match(w):
                        add(line, f"ARG takes names, or name=value ({_js_quote(w)} is neither).")
                        break
            for a in args:
                name = _cut(a, "=")[0]
                if name.upper().startswith("BUILDKIT_"):
                    add(line, f"the build argument {name} changes how BuildKit builds; it is not allowed.")
    if not stages:
        c.problems.append("The Dockerfile has no FROM line.")
    return c
