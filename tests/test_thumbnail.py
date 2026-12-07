from pathlib import Path

from PIL import Image

from keizai_shorts.config import find_font
from keizai_shorts.pipeline import _thumb_text
from keizai_shorts.thumbnail import _fit, pick_subject, render_thumbnail
from keizai_shorts.visuals import Asset


def test_thumbnail_is_1280x720_png(tmp_path):
    photo = tmp_path / "p.png"
    Image.new("RGB", (800, 600), (120, 120, 120)).save(photo)
    a = Asset(str(photo), "photo", "t", "u", "a", "CC0")
    for style in ("alert", "policy", "analysis", "unknown"):
        out = render_thumbnail(tmp_path / f"{style}.png", find_font(""), "日銀が利上げ決定", style, "海外の反応", "金融政策", a)
        im = Image.open(out)
        assert im.size == (1280, 720) and im.format == "PNG"
    assert out.stat().st_size < 2_000_000  # YouTube の上限 2MB


def test_thumbnail_lines_break_at_natural_points(tmp_path):
    from PIL import ImageDraw
    d = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    _, lines = _fit(d, find_font(""), "日経平均に異変", 680)
    assert lines in (["日経平均に異変"], ["日経平均に", "異変"])


def test_thumb_text_falls_back_to_short_hook():
    assert _thumb_text({"thumb_text": "これはサムネイルとしては長すぎる文字列です", "hook": "日銀が利上げ"}) == "日銀が利上げ"
    assert _thumb_text({"thumb_text": "FRBが重大決断"}) == "FRBが重大決断"


def test_one_subject_per_style():
    chart = Asset("c", "chart", "t", "u", "a", "CC0")
    photo = Asset("p", "photo", "t", "u", "a", "CC0")
    logo = Asset("l", "logo", "t", "u", "a", "CC0")
    assert pick_subject("alert", [photo], logo, chart) is chart
    assert pick_subject("policy", [photo], logo, chart) is photo
    assert pick_subject("analysis", [photo], logo, chart) is logo
