"""Format and pixel size of PNG, JPEG and WebP files from their headers. Mirrors image-info.ts."""
from __future__ import annotations

import struct
from typing import NamedTuple


class ImageInfo(NamedTuple):
    format: str  # "png", "jpg" or "webp"
    width: int
    height: int


def _u16le(b: bytes, o: int) -> int:
    return b[o] | (b[o + 1] << 8)


def _u24le(b: bytes, o: int) -> int:
    return b[o] | (b[o + 1] << 8) | (b[o + 2] << 16)


def image_info(b: bytes) -> ImageInfo | None:
    """None when the bytes are not a PNG, JPEG or WebP."""
    if len(b) >= 24 and b[0] == 0x89 and b[1:4] == b"PNG" and b[12:16] == b"IHDR":
        w, h = struct.unpack(">II", b[16:24])
        return ImageInfo("png", w, h)
    if len(b) >= 4 and b[0] == 0xFF and b[1] == 0xD8:
        o = 2
        while o + 4 <= len(b):
            if b[o] != 0xFF:
                return None
            m = b[o + 1]
            if m == 0xFF:
                o += 1
                continue
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                o += 2
                continue
            ln = (b[o + 2] << 8) | b[o + 3]
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                if o + 9 > len(b):
                    return None
                return ImageInfo("jpg", (b[o + 7] << 8) | b[o + 8], (b[o + 5] << 8) | b[o + 6])  # width, height
            if ln < 2:
                return None
            o += 2 + ln
        return None
    if len(b) >= 30 and b[0:4] == b"RIFF" and b[8:12] == b"WEBP":
        kind = b[12:16]
        if kind == b"VP8X":
            return ImageInfo("webp", _u24le(b, 24) + 1, _u24le(b, 27) + 1)
        if kind == b"VP8 ":
            return ImageInfo("webp", _u16le(b, 26) & 0x3FFF, _u16le(b, 28) & 0x3FFF)
        if kind == b"VP8L" and b[20] == 0x2F:
            bits = b[21] | (b[22] << 8) | (b[23] << 16) | (b[24] << 24)
            return ImageInfo("webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
    return None
