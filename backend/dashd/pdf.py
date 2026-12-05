"""A tiny PDF writer for text tables: enough for a printable logbook, with no extra package on the Pi.

Uses the PDF base-14 Helvetica fonts (no embedding) with WinAnsi encoding, so accented
Latin letters print; anything else becomes '?'.
"""
from __future__ import annotations

import zlib

# Helvetica advance widths (1/1000 em) for printable ASCII 32..126, from the Adobe AFM.
_W = [278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278, 556, 556, 556, 556, 556, 556, 556,
      556, 556, 556, 278, 278, 584, 584, 584, 556, 1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833,
      722, 778, 667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556, 333, 556, 556, 500, 556,
      556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556, 556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334,
      260, 334, 584]
BOLD_EXTRA = 1.06  # Helvetica-Bold is a little wider; near enough for fitting text in columns


def text_width(s: str, size: float, bold: bool = False) -> float:
    w = sum(_W[ord(c) - 32] if 32 <= ord(c) <= 126 else 556 for c in s)
    return w * size / 1000 * (BOLD_EXTRA if bold else 1.0)


def fit(s: str, width: float, size: float, bold: bool = False) -> str:
    """Cut s to fit width, ending with an ellipsis if it was cut."""
    if text_width(s, size, bold) <= width:
        return s
    while s and text_width(s + "…", size, bold) > width:
        s = s[:-1]
    return s.rstrip() + "…"


def _esc(s: str) -> bytes:
    b = s.encode("cp1252", "replace")
    return b.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


class Pdf:
    """Pages of positioned text and lines. Coordinates in points, origin top-left (flipped for PDF)."""

    def __init__(self, width: float = 792, height: float = 612):  # US Letter landscape
        self.w, self.h = width, height
        self.pages: list[list[bytes]] = []
        self.page()

    def page(self) -> None:
        self.pages.append([])

    def text(self, x: float, y: float, s: str, size: float = 9, bold: bool = False, align: str = "left",
             gray: float = 0.0, page: int = -1) -> None:
        if align == "right":
            x -= text_width(s, size, bold)
        elif align == "center":
            x -= text_width(s, size, bold) / 2
        font = b"/F2" if bold else b"/F1"
        self.pages[page].append(b"BT %s %.1f Tf %.2f g %.2f %.2f Td (%s) Tj ET" %
                              (font, size, gray, x, self.h - y, _esc(s)))

    def line(self, x1: float, y1: float, x2: float, y2: float, width: float = 0.5, gray: float = 0.0) -> None:
        self.pages[-1].append(b"%.2f G %.2f w %.2f %.2f m %.2f %.2f l S" % (gray, width, x1, self.h - y1, x2, self.h - y2))

    def rect(self, x: float, y: float, w: float, h: float, gray: float) -> None:
        self.pages[-1].append(b"%.2f g %.2f %.2f %.2f %.2f re f" % (gray, x, self.h - y - h, w, h))

    def bytes(self) -> bytes:
        objs: list[bytes] = []

        def add(b: bytes) -> int:
            objs.append(b)
            return len(objs)

        catalog = add(b"")  # filled in below
        pages = add(b"")
        f1 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
        f2 = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>")
        kids = []
        for ops in self.pages:
            data = zlib.compress(b"\n".join(ops))
            content = add(b"<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream" % (len(data), data))
            kids.append(add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 %.0f %.0f] /Contents %d 0 R "
                            b"/Resources << /Font << /F1 %d 0 R /F2 %d 0 R >> >> >>" % (pages, self.w, self.h, content, f1, f2)))
        objs[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages
        objs[pages - 1] = b"<< /Type /Pages /Kids [%s] /Count %d >>" % (b" ".join(b"%d 0 R" % k for k in kids), len(kids))
        out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
        offsets = []
        for i, o in enumerate(objs, 1):
            offsets.append(len(out))
            out += b"%d 0 obj\n%s\nendobj\n" % (i, o)
        xref = len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
        out += b"".join(b"%010d 00000 n \n" % off for off in offsets)
        out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, catalog, xref)
        return bytes(out)
