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
    assert pick_subject("policy", [photo], logo, chart) is logo  # 検索の写真は主役にしない
    assert pick_subject("analysis", [photo], logo, chart) is logo


def test_company_logo_on_every_style(tmp_path):
    """企業のニュースは、主役がロゴでない型でも右上にロゴが入る。社名カードは主役にしない。"""
    logo_p = tmp_path / "logo.png"
    Image.new("RGBA", (400, 120), (160, 0, 255, 255)).save(logo_p)
    photo_p = tmp_path / "p.png"
    Image.new("RGB", (800, 600), (120, 120, 120)).save(photo_p)
    logo = Asset(str(logo_p), "logo", "Accenture.svg", "u", "a", "Public domain")
    photo = Asset(str(photo_p), "photo", "t", "u", "a", "CC0")
    assert pick_subject("analysis", [photo], logo, None) is logo
    card = Asset(str(logo_p), "generated", "社名", "", "自作", "CC0")
    assert pick_subject("analysis", [photo], card, None) is None  # 社名カード・検索の写真は主役にしない
    out = render_thumbnail(tmp_path / "p.png.out.png", find_font(""), "米州CEOを解任", "policy", "海外の反応", "企業",
                           photo, logo=logo)
    im = Image.open(out).convert("RGB")
    # 右上のロゴカードの中にロゴの色がある
    assert any(im.getpixel((x, y)) == (160, 0, 255) for x in range(950, 1250, 5) for y in range(50, 150, 5))


def test_famous_person_photo_is_the_subject(tmp_path):
    logo = Asset("l", "logo", "t", "u", "a", "CC0")
    chart = Asset("c", "chart", "t", "u", "a", "CC0")
    photo = Asset("p", "photo", "t", "u", "a", "CC0")
    face = Asset("f", "photo", "t", "u", "a", "CC0", famous=True)
    for style in ("alert", "policy", "analysis"):
        assert pick_subject(style, [photo, face], logo, chart) is face
    p = tmp_path / "face.jpg"
    Image.new("RGB", (900, 1200), (200, 170, 150)).save(p)
    out = render_thumbnail(tmp_path / "t.png", find_font(""), "社長が辞任", "analysis", "海外の反応", "企業",
                           Asset(str(p), "photo", "t", "u", "a", "CC0", famous=True), logo=None)
    assert Image.open(out).size == (1280, 720)


def test_search_photos_are_never_the_subject():
    """画像検索の写真（話題とずれやすい）は主役にしない。組織の代表画像・ロゴ・グラフの順。"""
    random_photo = Asset("p", "photo", "1959chapelexterior.JPG", "u", "a", "CC0")
    entity = Asset("e", "photo", "NVIDIA Headquarters.jpg", "u", "a", "CC0", subject=True)
    logo = Asset("l", "logo", "t", "u", "a", "CC0")
    chart = Asset("c", "chart", "t", "u", "a", "CC0")
    assert pick_subject("analysis", [random_photo], None, None) is None
    assert pick_subject("analysis", [random_photo, entity], logo, chart) is entity
    assert pick_subject("analysis", [random_photo], logo, chart) is logo
    assert pick_subject("alert", [random_photo, entity], logo, chart) is chart


def test_plain_background_when_no_subject(tmp_path):
    out = render_thumbnail(tmp_path / "t.png", find_font(""), "課金率はわずか2.9%", "analysis", "海外の反応", "",
                           None, lead="生成AIビジネス", quotes=["誰も買っていない"])
    im = Image.open(out).convert("RGB")
    assert im.getpixel((640, 100)) != (24, 26, 32)  # 無地のグラデーション


def test_background_themes_vary_and_render(tmp_path):
    from keizai_shorts import thumb_bg
    photo = tmp_path / "p.png"
    Image.new("RGB", (900, 600), (120, 140, 160)).save(photo)
    a = Asset(str(photo), "photo", "t", "u", "a", "CC0", subject=True)
    recent: list[str] = []
    seen = set()
    for i in range(6):
        t = thumb_bg.choose(f"news{i}", "analysis", "photo", recent)
        if recent:
            prev = recent[0].split("/")
            assert t.split("/")[0] != prev[0] and t.split("/")[1] != prev[1]  # 直前と同じ配置・模様は避ける
        recent.insert(0, t)
        seen.add(t.split("/")[0])
        out = render_thumbnail(tmp_path / f"{i}.png", find_font(""), "日銀が利上げ", "analysis", "海外の反応", "", a, theme=t)
        assert Image.open(out).size == (1280, 720)
    assert len(seen) >= 3
    assert thumb_bg.choose("x", "alert", "none").startswith("plain/")
    assert thumb_bg.choose("x", "alert", "none") == thumb_bg.choose("x", "alert", "none")  # 作り直しても同じ
    for pat in thumb_bg.PATTERNS:
        out = render_thumbnail(tmp_path / f"{pat}.png", find_font(""), "日銀が利上げ", "policy", "海外の反応", "", None,
                               theme=f"plain/{pat}/navy")
        assert out.stat().st_size < 2_000_000
