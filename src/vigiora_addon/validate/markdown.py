"""Finds the images a Markdown file refers to (rule 7). The cloud parses CommonMark with GFM; this is a small
scanner that agrees with it on the cases that matter: inline images, reference images, code blocks and code spans
(which are skipped), and escaped marks."""
from __future__ import annotations

import re
from typing import NamedTuple
from urllib.parse import unquote


class ImageRef(NamedTuple):
    url: str
    #: Repository path under images/, or None when the address is not one the site will show.
    path: str | None


def resolve_image_path(from_file: str, url: str) -> str | None:
    """A relative image address as a repository path under images/ (lower case), else None."""
    raw = re.split(r"[?#]", url.strip(), maxsplit=1)[0]
    if not raw or re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", raw) or raw.startswith("//") or raw.startswith("/"):
        return None
    if re.search(r"%(?![0-9A-Fa-f]{2})", raw):
        return None
    try:
        decoded = unquote(raw, errors="strict")
    except UnicodeDecodeError:
        return None
    parts = from_file.rsplit("/", 1)[0].split("/") if "/" in from_file else []
    for seg in decoded.split("/"):
        if seg in ("", "."):
            continue
        if seg == "..":
            if not parts:
                return None
            parts.pop()
        else:
            parts.append(seg)
    path = "/".join(parts)
    return path.lower() if re.fullmatch(r"images/[^/]+", path, re.I) else None


_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")


def _strip_code(text: str) -> str:
    """Blank out fenced code blocks and inline code spans so images inside them are not counted."""
    out: list[str] = []
    fence: str | None = None
    for line in text.split("\n"):
        m = _FENCE.match(line)
        if fence is None and m:
            fence = m.group(1)
            out.append("")
        elif fence is not None:
            if m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) and line.strip() == m.group(1):
                fence = None
            out.append("")
        else:
            out.append(line)
    body = "\n".join(out)

    def blank(m: re.Match) -> str:
        return re.sub(r"[^\n]", " ", m.group(0))

    return re.sub(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", blank, body, flags=re.S)


_DEF = re.compile(r"^ {0,3}\[((?:[^\]\\]|\\.)+)\]:[ \t]*(?:<([^>\n]*)>|(\S+))", re.M)


def _norm(label: str) -> str:
    return re.sub(r"\s+", " ", label.strip()).lower()


def _balanced(s: str, i: int, open_c: str, close_c: str) -> int:
    """Index of the bracket closing the one at s[i], or -1. Honours backslash escapes and nesting."""
    depth = 0
    j = i
    while j < len(s):
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == open_c:
            depth += 1
        elif c == close_c:
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return -1


def markdown_images(file: str, text: str) -> list[ImageRef]:
    """Every image a Markdown file refers to (inline and reference style), in order."""
    body = _strip_code(text)
    defs: dict[str, str] = {}
    for m in _DEF.finditer(body):
        defs.setdefault(_norm(m.group(1)), m.group(2) if m.group(2) is not None else m.group(3))
    found: list[tuple[int, str]] = []
    i = 0
    while True:
        i = body.find("![", i)
        if i < 0:
            break
        bs = 0
        k = i - 1
        while k >= 0 and body[k] == "\\":
            bs += 1
            k -= 1
        if bs % 2 == 1:
            i += 2
            continue
        end = _balanced(body, i + 1, "[", "]")
        if end < 0:
            i += 2
            continue
        label = body[i + 2:end]
        rest = body[end + 1:]
        url: str | None = None
        if rest.startswith("("):
            close = _balanced(rest, 0, "(", ")")
            if close >= 0:
                inner = rest[1:close].strip()
                m = re.match(r"<([^>\n]*)>", inner) or re.match(r"(\S*)", inner)
                url = m.group(1) if m else ""
        else:
            m = re.match(r"\[([^\]]*)\]", rest)
            ref = _norm(m.group(1)) if m and m.group(1).strip() else _norm(label)
            if ref in defs:
                url = defs[ref]
        if url is not None:
            found.append((i, url))
        i = end + 1
    return [ImageRef(u, resolve_image_path(file, u)) for _, u in found]
