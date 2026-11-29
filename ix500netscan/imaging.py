"""Blank page detection, optional cropping and background cleanup, JPEG-to-PDF output."""
from __future__ import annotations

import io
import math
import os
import time

import img2pdf
from PIL import Image, ImageChops, ImageFilter, JpegImagePlugin

SAMPLE_WIDTH = 400      # downscale before analysis
MARGIN = 0.06           # ignore borders (paper edges, shadows)
INK_DELTA = 60          # grey levels darker than the background that count as ink

PAPER_SHARE = 0.5       # the brightest half of the page is taken as paper
WHITE_GAP = 12          # white point sits this far below the paper level (folds, shadows)
INK_SHARE = 0.005       # darkest share of pixels used for the black point
MAX_BLACK = 50          # never lift the black point above this level
MIN_PAPER = 180         # darker "paper" is a photo or coloured sheet: leave it alone
JPEG_QUALITY = 90       # only for input without quantization tables

CROP_STEP = 4           # analyse sheet edges at 1/4 resolution
CROP_BG_ROWS = 4        # top rows (analysis scale) that show the bare scanner background
CROP_MAX_BACKGROUND = 250   # brighter "background" means there is none to detect
CROP_DELTA = 5          # grey levels that set the sheet apart from the background
CROP_MIN_POINTS = 20
CROP_ANGLE_AGREE = 0.4  # degrees; at least two edges must agree on the skew
CROP_MAX_ANGLE = 5.0
CROP_MIN_ANGLE = 0.1
CROP_INSET = 4          # analysis pixels (about 1.4 mm) cut inside the edge: removes the shadow line
CROP_MIN_AREA = 0.02    # smaller "sheets" are noise: leave the page alone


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


def _enhance(rgb: Image.Image) -> Image.Image | None:
    """Stretch the paper colour to white and lift the black point slightly.

    Levels are set per channel, so a yellowish or bluish paper tint goes away while
    logos and stamps keep their colour. Returns None for pages whose paper is dark.
    """
    sample = _sample(rgb, "RGB")
    if _level_from_top(sample.convert("L").histogram(), PAPER_SHARE) < MIN_PAPER:
        return None
    luts = []
    for band in sample.split():
        hist = band.histogram()
        white = _level_from_top(hist, PAPER_SHARE) - WHITE_GAP
        black = min(_level_from_top(hist, 1 - INK_SHARE), MAX_BLACK)
        span = max(1, white - black)
        luts += [min(255, max(0, round((v - black) * 255 / span))) for v in range(256)]
    return rgb.point(luts)


def _median(values: list[int], share: float = 0.5) -> int:
    values = sorted(values)
    return values[min(len(values) - 1, int(len(values) * share))]


def _paper_mask(g: Image.Image) -> Image.Image | None:
    """Mask of everything that differs from the scanner background.

    The scanner starts reading shortly before the sheet arrives, so the top rows show
    the bare background; its brightness varies across the width but not along it.
    """
    w, h = g.size
    if h < 4 * CROP_BG_ROWS:
        return None
    top = g.crop((0, 0, w, CROP_BG_ROWS)).load()
    bg = Image.new("L", (w, 1))
    row = bg.load()
    for x in range(w):
        row[x, 0] = _median([top[x, y] for y in range(CROP_BG_ROWS)])
    if _median(list(row[x, 0] for x in range(w))) >= CROP_MAX_BACKGROUND:
        return None                       # no grey background visible: nothing to cut
    diff = ImageChops.difference(g.filter(ImageFilter.BoxBlur(2)), bg.resize((w, h)))
    mask = diff.point(lambda v: 255 if v >= CROP_DELTA else 0)
    mask = mask.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.MinFilter(9))   # fill gaps
    return mask.filter(ImageFilter.MinFilter(5)).filter(ImageFilter.MaxFilter(5))   # drop specks


def _extents(mask: Image.Image, rows: bool) -> list[tuple[int, int, int]]:
    """(position, first, last) of the mask per row (rows=True) or per column."""
    w, h = mask.size
    out = []
    for i in range(h if rows else w):
        box = mask.crop((0, i, w, i + 1) if rows else (i, 0, i + 1, h)).getbbox()
        if box:
            out.append((i, box[0], box[2] - 1) if rows else (i, box[1], box[3] - 1))
    return out


def _fit_angle(points: list[tuple[int, int]]) -> tuple[float, int] | None:
    """Robust line fit along one edge; returns (slope in degrees, inliers)."""
    for _ in range(3):
        n = len(points)
        if n < CROP_MIN_POINTS:
            return None
        mp = sum(p for p, _ in points) / n
        mq = sum(q for _, q in points) / n
        spp = sum((p - mp) ** 2 for p, _ in points)
        if not spp:
            return None
        b = sum((p - mp) * (q - mq) for p, q in points) / spp
        a = mq - b * mp
        res = sorted(abs(q - a - b * p) for p, q in points)
        limit = max(1.5, 2 * res[int(n * 0.7)])
        points = [(p, q) for p, q in points if abs(q - a - b * p) <= limit]
    return math.degrees(math.atan(b)), len(points)


def _skew(mask: Image.Image) -> float:
    """Rotation (degrees, counter-clockwise) that straightens the sheet, or 0.0."""
    w, h = mask.size
    rows, cols = _extents(mask, rows=True), _extents(mask, rows=False)
    edges = [  # (points, sign): left/right edges give x(y), top/bottom give y(x)
        ([(y, x) for y, x, _ in rows if 1 < x], -1),
        ([(y, x) for y, _, x in rows if x < w - 2], -1),
        ([(x, y) for x, y, _ in cols if 1 < y], 1),
        ([(x, y) for x, _, y in cols if y < h - 2], 1),
    ]
    angles = []
    for points, sign in edges:
        fit = _fit_angle(points)
        if fit:
            angles.append(sign * fit[0])
    best: list[float] = []
    for a in angles:
        agree = [b for b in angles if abs(b - a) <= CROP_ANGLE_AGREE]
        if len(agree) > len(best):
            best = agree
    if len(best) < 2:
        return 0.0
    angle = sorted(best)[len(best) // 2]
    return angle if abs(angle) <= CROP_MAX_ANGLE else 0.0


def _crop(rgb: Image.Image) -> Image.Image | None:
    """Straighten the sheet and cut away the scanner background around it.

    Returns None when no sheet edge can be found reliably.
    """
    step = CROP_STEP
    g = rgb.convert("L").reduce(step)
    mask = _paper_mask(g)
    if mask is None:
        return None
    angle = _skew(mask)
    if abs(angle) < CROP_MIN_ANGLE:
        angle = 0.0
    if angle:
        inside = Image.new("L", mask.size, 255).rotate(angle, fillcolor=0)
        mask = ImageChops.multiply(mask.rotate(angle, fillcolor=0), inside)
    rows, cols = _extents(mask, rows=True), _extents(mask, rows=False)
    if len(rows) < CROP_MIN_POINTS or len(cols) < CROP_MIN_POINTS:
        return None
    w, h = mask.size
    # outer edge per row/column; a generous quantile ignores stains and torn corners
    left = _median([a for _, a, _ in rows], 0.2) + CROP_INSET
    right = _median([b for _, _, b in rows], 0.8) + 1 - CROP_INSET
    top = _median([a for _, a, _ in cols], 0.2) + CROP_INSET
    bottom = _median([b for _, _, b in cols], 0.8) + 1 - CROP_INSET
    if (right - left) * (bottom - top) < CROP_MIN_AREA * w * h or right <= left or bottom <= top:
        return None
    if not angle and left <= CROP_INSET and top <= CROP_INSET \
            and right >= w - CROP_INSET and bottom >= h - CROP_INSET:
        return None                       # sheet fills the whole scan
    if angle:
        rgb = rgb.rotate(angle, resample=Image.BICUBIC, fillcolor=(255, 255, 255))
    fw, fh = rgb.size
    sx, sy = fw / w, fh / h
    return rgb.crop((round(left * sx), round(top * sy),
                     min(fw, round(right * sx)), min(fh, round(bottom * sy))))


def postprocess(jpeg: bytes, crop: bool = False, enhance: bool = False) -> bytes:
    """Optionally crop/straighten and whiten a scanned page.

    Decodes and re-encodes once, with the scanner's own quantization tables and chroma
    subsampling, so the result keeps the scanner's quality level instead of growing.
    Returns the input unchanged when no step applies.
    """
    if not (crop or enhance):
        return jpeg
    with Image.open(io.BytesIO(jpeg)) as im:
        im.load()
        info = {k: im.info[k] for k in ("dpi", "icc_profile") if k in im.info}
        quantization = getattr(im, "quantization", None)
        if quantization:
            info.update(qtables=quantization, subsampling=JpegImagePlugin.get_sampling(im))
        else:
            info.update(quality=JPEG_QUALITY)
        rgb = im.convert("RGB")
    changed = False
    for wanted, step in ((crop, _crop), (enhance, _enhance)):
        if wanted:
            result = step(rgb)
            if result is not None:
                rgb, changed = result, True
    if not changed:
        return jpeg
    buf = io.BytesIO()
    rgb.save(buf, "JPEG", **info)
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
