"""Text width in points, read from the Times New Roman font files. Stdlib only.

Why this exists: the CV template pushes "Location | Dates" to the right margin with spaces, not a
tab stop. To copy that without adding formatting, the Tailor must know how many spaces fill the
gap, which means knowing how wide each piece of text is. We read the advance widths straight
from the TrueType file (tables: head, hhea, hmtx, cmap format 4).

If the font file is missing (e.g. on Linux without MS fonts) we fall back to an average width.
That is good enough to avoid wrapping; the soffice page check still catches overflow.
"""
from __future__ import annotations

import struct
from functools import lru_cache
from pathlib import Path

_FONT_DIRS = [
    Path("/System/Library/Fonts/Supplemental"),       # macOS
    Path("/Library/Fonts"),
    Path("/usr/share/fonts/truetype/msttcorefonts"),  # Linux, ttf-mscorefonts
    Path("C:/Windows/Fonts"),
]
_FILES = {
    (False, False): "Times New Roman.ttf",
    (True, False): "Times New Roman Bold.ttf",
    (False, True): "Times New Roman Italic.ttf",
    (True, True): "Times New Roman Bold Italic.ttf",
}
_WIN_FILES = {(False, False): "times.ttf", (True, False): "timesbd.ttf",
              (False, True): "timesi.ttf", (True, True): "timesbi.ttf"}
_FALLBACK_EM = 0.5        # average glyph width as a fraction of the font size


class _Font:
    """Just enough of a TrueType parser to map a character to its advance width."""

    def __init__(self, data: bytes):
        num_tables = struct.unpack(">H", data[4:6])[0]
        tables = {}
        for i in range(num_tables):
            tag, _, off, length = struct.unpack(">4sIII", data[12 + 16 * i: 28 + 16 * i])
            tables[tag.decode("latin-1")] = (off, length)
        head = tables["head"][0]
        self.units_per_em = struct.unpack(">H", data[head + 18: head + 20])[0]
        hhea = tables["hhea"][0]
        n_metrics = struct.unpack(">H", data[hhea + 34: hhea + 36])[0]
        hmtx = tables["hmtx"][0]
        self.advances = [struct.unpack(">H", data[hmtx + 4 * i: hmtx + 4 * i + 2])[0] for i in range(n_metrics)]
        self.cmap = self._read_cmap(data, tables["cmap"][0])

    @staticmethod
    def _read_cmap(data: bytes, cmap: int) -> dict[int, int]:
        n = struct.unpack(">H", data[cmap + 2: cmap + 4])[0]
        for i in range(n):
            platform, encoding, off = struct.unpack(">HHI", data[cmap + 4 + 8 * i: cmap + 12 + 8 * i])
            sub = cmap + off
            if platform == 3 and encoding == 1 and struct.unpack(">H", data[sub: sub + 2])[0] == 4:
                return _Font._format4(data, sub)
        return {}

    @staticmethod
    def _format4(data: bytes, sub: int) -> dict[int, int]:
        seg2 = struct.unpack(">H", data[sub + 6: sub + 8])[0]
        seg = seg2 // 2
        ends_at = sub + 14
        starts_at = ends_at + seg2 + 2
        deltas_at = starts_at + seg2
        ranges_at = deltas_at + seg2
        out = {}
        for s in range(seg):
            end = struct.unpack(">H", data[ends_at + 2 * s: ends_at + 2 * s + 2])[0]
            start = struct.unpack(">H", data[starts_at + 2 * s: starts_at + 2 * s + 2])[0]
            delta = struct.unpack(">h", data[deltas_at + 2 * s: deltas_at + 2 * s + 2])[0]
            roff = struct.unpack(">H", data[ranges_at + 2 * s: ranges_at + 2 * s + 2])[0]
            for c in range(start, min(end, 0xFFFE) + 1):
                if roff == 0:
                    g = (c + delta) & 0xFFFF
                else:
                    at = ranges_at + 2 * s + roff + 2 * (c - start)
                    g = struct.unpack(">H", data[at: at + 2])[0]
                    g = (g + delta) & 0xFFFF if g else 0
                out[c] = g
        return out

    def width(self, text: str, size_pt: float) -> float:
        units = 0
        for ch in text:
            g = self.cmap.get(ord(ch), 0)
            units += self.advances[min(g, len(self.advances) - 1)]
        return units * size_pt / self.units_per_em


@lru_cache(maxsize=None)
def _font(bold: bool, italic: bool) -> _Font | None:
    for d in _FONT_DIRS:
        for name in (_FILES[(bold, italic)], _WIN_FILES[(bold, italic)]):
            if (d / name).exists():
                return _Font((d / name).read_bytes())
    return None


def text_width(text: str, size_pt: float, bold: bool = False, italic: bool = False) -> float:
    """Width of `text` in points, in Times New Roman at `size_pt`."""
    font = _font(bool(bold), bool(italic))
    if font is None:
        return len(text) * size_pt * _FALLBACK_EM
    return font.width(text, size_pt)


def have_real_metrics() -> bool:
    return _font(False, False) is not None
