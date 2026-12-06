from pathlib import Path

from PIL import Image

from keizai_shorts import visuals
from keizai_shorts.config import find_font
from keizai_shorts.gates import gate_assets
from keizai_shorts.render import Canvas, chunk_subtitles


def test_license_allowlist():
    assert visuals.license_ok("CC0")
    assert visuals.license_ok("Public domain")
    assert visuals.license_ok("CC BY-SA 4.0")
    assert visuals.license_ok("CC BY 2.0")
    assert not visuals.license_ok("CC BY-NC 2.0")
    assert not visuals.license_ok("CC BY-ND 4.0")
    assert not visuals.license_ok("Fair use")
    assert not visuals.license_ok("CC BY 4.0", restrictions="Personality rights warning")


class _Resp:
    def __init__(self, data=None, content=b""):
        self._d, self.content, self.status_code = data, content, 200

    def raise_for_status(self):
        pass

    def json(self):
        return self._d


def _png_bytes(tmp: Path, size=(1600, 900)) -> bytes:
    p = tmp / "x.png"
    Image.new("RGB", size, (10, 20, 30)).save(p)
    return p.read_bytes()


def _page(title, lic, restr="", w=1600, h=900, mime="image/jpeg"):
    return {"title": title, "index": 1, "imageinfo": [{
        "url": "https://upload.example/" + title, "thumburl": "https://upload.example/t/" + title,
        "descriptionurl": "https://commons.wikimedia.org/wiki/" + title, "width": w, "height": h, "mime": mime,
        "extmetadata": {"LicenseShortName": {"value": lic}, "Restrictions": {"value": restr},
                        "Artist": {"value": "<a>Someone</a>"}}}]}


def test_commons_search_filters(tmp_path, monkeypatch):
    pages = {"1": _page("File:a.jpg", "CC BY-NC 2.0"), "2": _page("File:b.jpg", "CC BY 4.0"),
             "3": _page("File:c.jpg", "CC0", restr="personality")}
    img = _png_bytes(tmp_path)
    monkeypatch.setattr(visuals.requests, "get",
                        lambda url, **k: _Resp({"query": {"pages": pages}}) if "api.php" in url else _Resp(content=img))
    out = visuals.commons_search("bank", tmp_path)
    assert [a.title for a in out] == ["b.jpg"] and out[0].author == "Someone"
    assert gate_assets(out).passed


def test_logo_allows_trademark_notice_only(tmp_path, monkeypatch):
    pages = {"1": _page("File:Kioxia logo.svg", "Public domain", restr="trademarked", mime="image/svg+xml")}
    img = _png_bytes(tmp_path, (400, 120))
    monkeypatch.setattr(visuals.requests, "get",
                        lambda url, **k: _Resp({"query": {"pages": pages}}) if "api.php" in url else _Resp(content=img))
    logo = visuals.logo_search("Kioxia", tmp_path)
    assert logo and logo.kind == "logo" and logo.license == "Public domain"
    pages["1"] = _page("File:Kioxia logo.svg", "Public domain", restr="personality rights")
    assert visuals.logo_search("Kioxia", tmp_path) is None


def test_name_card_fallback(tmp_path):
    a = visuals.name_card(tmp_path, "キオクシア", find_font())
    assert Path(a.path).exists() and a.license == "CC0"


def test_subtitles_max_two_lines():
    c = Canvas(find_font())
    text = "サンプル国の中央銀行は政策金利を0.25%引き上げて4.25%にすると発表し、利上げは3会合連続となった。物価上昇率は3.1%で、目標の2%を上回っている。"
    chunks = chunk_subtitles(c, text)
    assert "".join(chunks) == text
    assert all(len(c.wrap(x, 66, 1760)) <= 2 for x in chunks)


def test_portrait_allows_personality_notice_only(tmp_path, monkeypatch):
    pages = {"1": _page("File:Jane Example official portrait.jpg", "Public domain", restr="Personality rights",
                        w=1200, h=1500)}
    img = _png_bytes(tmp_path, (1200, 1500))
    monkeypatch.setattr(visuals.requests, "get",
                        lambda url, **k: _Resp({"query": {"pages": pages}}) if "api.php" in url else _Resp(content=img))
    pic = visuals.portrait_search("Jane Example", tmp_path)
    assert pic and pic.license == "Public domain"
    pages["1"] = _page("File:Jane Example official portrait.jpg", "CC BY-NC 2.0", w=1200, h=1500)
    assert visuals.portrait_search("Jane Example", tmp_path) is None


def test_people_must_appear_in_source():
    from keizai_shorts.models import NewsItem
    from keizai_shorts.pipeline import verified_people

    news = NewsItem(id="x", title="Statement by Chair Example", summary="", url="u", source_name="FRB",
                    region="overseas", published_at="2026-12-05T00:00:00+00:00")
    raw = {"people": [{"name_en": "Jane Example", "name_ja": "ジェーン・イグザンプル"},
                      {"name_en": "Former Person", "name_ja": "前任者"}]}
    assert [p["name_en"] for p in verified_people(raw, news)] == ["Jane Example"]


def test_shorten_pauses():
    from keizai_shorts.tts import shorten_pauses
    q = {"accent_phrases": [{"pause_mora": {"vowel_length": 0.35}}, {"pause_mora": None}], "pauseLengthScale": 1.0}
    shorten_pauses(q)
    assert q["accent_phrases"][0]["pause_mora"]["vowel_length"] <= 0.12 and q["pauseLengthScale"] < 1


def test_auto_highlights_only_existing_words():
    from keizai_shorts.render import auto_highlights
    t = "正直、妥当な判断。インフレ率3.1%はまだしつこすぎる。"
    hl = auto_highlights(t, ["インフレ率3.1%", "存在しない語"])
    assert "インフレ率3.1%" in hl and "存在しない語" not in hl and all(h in t for h in hl)
