"""Blank page detection, optional background cleanup and JPEG-to-PDF output."""
from __future__ import annotations

import io
import os
import time

import img2pdf
from PIL import Image, ImageFilter

SAMPLE_WIDTH = 400      # downscale before analysis
MARGIN = 0.06           # ignore borders (paper edges, shadows)
INK_DELTA = 60          # grey levels darker than the background that count as ink

PAPER_SHARE = 0.5       # the brightest half of the page is taken as paper
WHITE_GAP = 12          # white point sits this far below the paper level (folds, shadows)
INK_SHARE = 0.005       # darkest share of pixels used for the black point
MAX_BLACK = 50          # never lift the black point above this level
MIN_PAPER = 180         # darker "paper" is a photo or coloured sheet: leave it alone
JPEG_QUALITY = 90


def _sample(im: Image.Image, mode: str) -> Image.Image:
    """Downscaled copy without the page borders, for histogram analysis."""
    g = im.convert(mode)
    w, h = g.size
    if w > SAMPLE_WIDTH:
        g = g.resize((SAMPLE_WIDTH, max(1, h * SAMPLE_WIDTH // w)))
        w, h = g.size
    mx, my = int(w * MARGIN), int(h * MARGIN)
    return g.crop((mx, my, w - mx, h - my))


def _level_from_top(hist: list[int], share: float) -> int:
    """Brightest level such that at least `share` of all pixels are at or above it."""
    total, acc = sum(hist), 0
    for level in range(255, -1, -1):
        acc += hist[level]
        if acc >= total * share:
            return level
    return 0


def ink_ratio(jpeg: bytes) -> float:
    """Share of pixels that differ clearly from the paper background."""
    with Image.open(io.BytesIO(jpeg)) as im:
        im.draft("L", (SAMPLE_WIDTH * 2, SAMPLE_WIDTH * 3))   # fast JPEG downscale
        g = _sample(im, "L").filter(ImageFilter.MedianFilter(3))
    hist = g.histogram()
    total = sum(hist)
    background = _level_from_top(hist, PAPER_SHARE)
    cutoff = max(0, background - INK_DELTA)
    ink = sum(hist[:cutoff])
    return ink / total if total else 0.0


def enhance(jpeg: bytes, quality: int = JPEG_QUALITY) -> bytes:
    """Stretch the paper colour to white and lift the black point slightly.

    Levels are set per channel, so a yellowish or bluish paper tint goes away while
    logos and stamps keep their colour. Pages whose paper is dark are returned as is.
    The result is re-encoded as JPEG, so this step is not lossless.
    """
    with Image.open(io.BytesIO(jpeg)) as im:
        im.load()
        info = {k: im.info[k] for k in ("dpi", "icc_profile") if k in im.info}
        rgb = im.convert("RGB")
    sample = _sample(rgb, "RGB")
    if _level_from_top(sample.convert("L").histogram(), PAPER_SHARE) < MIN_PAPER:
        return jpeg
    luts = []
    for band in sample.split():
        hist = band.histogram()
        white = _level_from_top(hist, PAPER_SHARE) - WHITE_GAP
        black = min(_level_from_top(hist, 1 - INK_SHARE), MAX_BLACK)
        span = max(1, white - black)
        luts += [min(255, max(0, round((v - black) * 255 / span))) for v in range(256)]
    buf = io.BytesIO()
    rgb.point(luts).save(buf, "JPEG", quality=quality, **info)
    return buf.getvalue()


def is_blank(jpeg: bytes, threshold: float) -> bool:
    return ink_ratio(jpeg) < threshold


def filter_blank(pages: list[bytes], threshold: float) -> list[bytes]:
    """Drop blank pages; if everything looks blank, keep the first page."""
    kept = [p for p in pages if not is_blank(p, threshold)]
    if not kept and pages:
        kept = pages[:1]
    return kept


def unique_path(directory: str, template: str, when: float | None = None) -> str:
    name = time.strftime(template, time.localtime(when))
    base, ext = os.path.splitext(name)
    path = os.path.join(directory, name)
    n = 2
    while os.path.exists(path):
        path = os.path.join(directory, f"{base}_{n}{ext}")
        n += 1
    return path


def write_pdf(pages: list[bytes], directory: str, template: str, mode: int = 0o644) -> str:
    """Write pages as one PDF atomically (hidden temp file, then rename)."""
    if not pages:
        raise ValueError("no pages")
    target = unique_path(directory, template)
    tmp = os.path.join(directory, f".{os.path.basename(target)}.part")
    data = img2pdf.convert(pages)
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, mode)
    os.replace(tmp, target)
    return target
