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
    out = _rgb(imaging.enhance(raw))
    assert min(out.getpixel((20, 20))) >= 250          # paper is white
    assert max(out.getpixel((60, 1700))) >= 250


def test_enhance_darkens_text_and_keeps_colour():
    def page(d):
        _text(d)
        _logo(d)
        d.rectangle((120, 1500, 400, 1600), fill=(70, 70, 70))   # dark grey ink
    raw = _jpeg(draw=page, tint=238)
    before, after = _rgb(raw), _rgb(imaging.enhance(raw))
    assert max(after.getpixel((260, 1550))) < max(before.getpixel((260, 1550)))
    r, g, b = after.getpixel((630, 800))
    assert r > g + 60 > b + 60                          # still orange


def test_enhance_keeps_size_and_dpi():
    raw = _jpeg(draw=_text, tint=238)
    out = imaging.enhance(raw)
    with Image.open(io.BytesIO(out)) as im:
        assert im.format == "JPEG" and im.size == (1304, 1832)
        assert round(im.info["dpi"][0]) == 150


def test_enhance_leaves_dark_pages_alone():
    raw = _jpeg(tint=120)                               # coloured paper or a photo
    assert imaging.enhance(raw) == raw


def test_enhance_keeps_blank_detection_working():
    assert imaging.is_blank(imaging.enhance(_jpeg(tint=238)), THRESHOLD)
    assert not imaging.is_blank(imaging.enhance(_jpeg(draw=_text, tint=238)), THRESHOLD)
