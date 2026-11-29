import io
import os
import random

from PIL import Image, ImageDraw

from ix500netscan import imaging

THRESHOLD = 0.0025


def _jpeg(draw=None, noise=0, tint=245, size=(1304, 1832)):
    im = Image.new("RGB", size, (tint, tint, tint - 5))
    if noise:
        rnd = random.Random(1)
        px = im.load()
        for _ in range(noise):
            x, y = rnd.randrange(size[0]), rnd.randrange(size[1])
            v = tint - rnd.randrange(25)
            px[x, y] = (v, v, v)
    if draw:
        draw(ImageDraw.Draw(im))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85, dpi=(150, 150))
    return buf.getvalue()


def _text(d):
    for i in range(30):
        d.text((120, 150 + i * 45), "Lorem ipsum dolor sit amet, consectetur " * 2, fill=(20, 20, 20))


def _shadow_edge(d):
    d.rectangle((0, 0, 30, 1832), fill=(90, 90, 90))   # dark border, ignored by margin


def test_blank_page_detected():
    assert imaging.is_blank(_jpeg(), THRESHOLD)
    assert imaging.is_blank(_jpeg(noise=20000), THRESHOLD)
    assert imaging.is_blank(_jpeg(draw=_shadow_edge), THRESHOLD)


def test_text_page_kept():
    assert not imaging.is_blank(_jpeg(draw=_text), THRESHOLD)


def test_single_mark_kept():
    def stamp(d):
        d.rectangle((500, 700, 760, 900), fill=(30, 30, 160))
    assert not imaging.is_blank(_jpeg(draw=stamp), THRESHOLD)


def test_filter_keeps_first_when_all_blank():
    pages = [_jpeg(), _jpeg()]
    assert imaging.filter_blank(pages, THRESHOLD) == pages[:1]
    text = _jpeg(draw=_text)
    assert imaging.filter_blank([text, _jpeg(), text], THRESHOLD) == [text, text]


def test_write_pdf_atomic(tmp_path):
    pages = [_jpeg(draw=_text), _jpeg(draw=_text)]
    p1 = imaging.write_pdf(pages, str(tmp_path), "scan_%Y.pdf")
    p2 = imaging.write_pdf(pages, str(tmp_path), "scan_%Y.pdf")
    assert p1 != p2 and p2.endswith("_2.pdf")
    data = open(p1, "rb").read()
    assert data.startswith(b"%PDF") and data.count(b"/Type /Page\n") + data.count(b"/Type /Page ") >= 0
    assert oct(os.stat(p1).st_mode & 0o777) == "0o644"
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".part")]


def _rgb(jpeg):
    return Image.open(io.BytesIO(jpeg)).convert("RGB")


def _logo(d):
    d.rectangle((500, 700, 760, 900), fill=(230, 110, 40))   # orange logo


def test_enhance_whitens_grey_paper():
    raw = _jpeg(draw=_text, tint=238)
    out = _rgb(imaging.postprocess(raw, enhance=True))
    assert min(out.getpixel((20, 20))) >= 250          # paper is white
    assert max(out.getpixel((60, 1700))) >= 250


def test_enhance_darkens_text_and_keeps_colour():
    def page(d):
        _text(d)
        _logo(d)
        d.rectangle((120, 1500, 400, 1600), fill=(70, 70, 70))   # dark grey ink
    raw = _jpeg(draw=page, tint=238)
    before, after = _rgb(raw), _rgb(imaging.postprocess(raw, enhance=True))
    assert max(after.getpixel((260, 1550))) < max(before.getpixel((260, 1550)))
    r, g, b = after.getpixel((630, 800))
    assert r > g + 60 > b + 60                          # still orange


def test_enhance_keeps_size_and_dpi():
    raw = _jpeg(draw=_text, tint=238)
    out = imaging.postprocess(raw, enhance=True)
    with Image.open(io.BytesIO(out)) as im:
        assert im.format == "JPEG" and im.size == (1304, 1832)
        assert round(im.info["dpi"][0]) == 150


def test_enhance_leaves_dark_pages_alone():
    raw = _jpeg(tint=120)                               # coloured paper or a photo
    assert imaging.postprocess(raw, enhance=True) == raw


def test_enhance_keeps_blank_detection_working():
    assert imaging.is_blank(imaging.postprocess(_jpeg(tint=238), enhance=True), THRESHOLD)
    assert not imaging.is_blank(imaging.postprocess(_jpeg(draw=_text, tint=238), enhance=True), THRESHOLD)


# --- cropping -------------------------------------------------------------

SCAN = (2608, 3688)        # full feeder width at 300 dpi


def _scan(paper=(2480, 3508), angle=0.0, offset=(0, 0), text=True):
    """Raw scan: grey scanner background with a slight gradient, a brighter sheet
    with a shadow along its edges, optionally rotated."""
    w, h = SCAN
    row = Image.new("L", (w, 1))
    row.putdata([241 - x * 6 // w for x in range(w)])
    bg = row.resize((w, h)).convert("RGB")
    pw, ph = paper
    sheet = Image.new("RGBA", (pw + 16, ph + 16), (0, 0, 0, 0))
    d = ImageDraw.Draw(sheet)
    d.rectangle((0, 0, pw + 15, ph + 15), fill=(200, 200, 200, 255))      # shadow
    d.rectangle((8, 8, pw + 7, ph + 7), fill=(247, 247, 245, 255))        # paper
    if text:
        for i in range(0, ph - 400, 90):
            d.text((200, 200 + i), "Lorem ipsum dolor sit amet " * 3, fill=(30, 30, 30, 255))
        d.rectangle((150, 120, pw - 150, 135), fill=(0, 0, 0, 255))      # ruler line
    sheet = sheet.rotate(angle, resample=Image.BICUBIC, expand=True)
    x0 = (w - sheet.width) // 2 + offset[0]
    y0 = 30 + offset[1]
    bg.paste(sheet, (x0, y0), sheet)
    buf = io.BytesIO()
    bg.save(buf, "JPEG", quality=90, dpi=(300, 300))
    return buf.getvalue()


def _size(jpeg):
    with Image.open(io.BytesIO(jpeg)) as im:
        return im.size


def _ruler_tilt(jpeg):
    """Vertical offset of the ruler line between its left and right end (pixels)."""
    im = _rgb(jpeg).convert("L")
    w, h = im.size
    def row_of(x):
        col = [im.getpixel((x, y)) for y in range(0, h // 4)]
        return min(range(len(col)), key=col.__getitem__)
    return abs(row_of(int(w * 0.2)) - row_of(int(w * 0.8)))


def test_crop_cuts_away_background_around_a4():
    out = imaging.postprocess(_scan(), crop=True)
    w, h = _size(out)
    assert abs(w - 2480) < 40 and abs(h - 3508) < 40


def test_crop_straightens_skewed_page():
    raw = _scan(angle=2.0)
    assert _ruler_tilt(raw) > 50
    out = imaging.postprocess(raw, crop=True)
    assert _ruler_tilt(out) <= 6
    w, h = _size(out)
    assert abs(w - 2480) < 80 and abs(h - 3508) < 80


def test_crop_narrow_receipt():
    out = imaging.postprocess(_scan(paper=(950, 3000), offset=(-300, 0)), crop=True)
    w, h = _size(out)
    assert abs(w - 950) < 40 and abs(h - 3000) < 40
    assert min(_rgb(out).getpixel((w // 2, 10))) > 230       # no shadow line at the top


def test_crop_keeps_resolution():
    with Image.open(io.BytesIO(imaging.postprocess(_scan(), crop=True))) as im:
        assert round(im.info["dpi"][0]) == 300


def test_crop_leaves_page_without_visible_background_alone():
    white = _jpeg(draw=_text, tint=255)                       # e.g. already processed
    assert imaging.postprocess(white, crop=True) == white


def test_crop_then_enhance_gives_white_page():
    out = _rgb(imaging.postprocess(_scan(angle=-1.5), crop=True, enhance=True))
    w, h = out.size
    for x, y in ((3, 3), (w - 4, 3), (3, h - 4), (w - 4, h - 4), (w // 2, h - 4)):
        assert min(out.getpixel((x, y))) >= 235, (x, y, out.getpixel((x, y)))


def test_postprocess_without_options_returns_input():
    raw = _scan()
    assert imaging.postprocess(raw) == raw


def test_postprocess_keeps_scanner_quality_level():
    raw = _scan(angle=1.0)
    out = imaging.postprocess(raw, crop=True, enhance=True)
    with Image.open(io.BytesIO(raw)) as a, Image.open(io.BytesIO(out)) as b:
        assert a.quantization == b.quantization
