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


def _wd_mock(pages, img, search, claims):
    def get(url, **k):
        if "wikidata" in url:
            prm = k.get("params", {})
            if prm.get("action") == "wbsearchentities":
                return _Resp({"search": search})
            return _Resp({"entities": {i: {"claims": c, "sitelinks": c.get("_sitelinks", {})} for i, c in claims.items()}})
        if "api.php" in url:
            return _Resp({"query": {"pages": pages}})
        return _Resp(content=img)
    return get


def test_portrait_allows_personality_notice_only(tmp_path, monkeypatch):
    pages = {"1": _page("File:Jane Example official portrait.jpg", "Public domain", restr="Personality rights",
                        w=1200, h=1500)}
    img = _png_bytes(tmp_path, (1200, 1500))
    search = [{"id": "Q1", "description": "Chair of the Federal Reserve"}]
    claims = {"Q1": {"P18": [{"mainsnak": {"datavalue": {"value": "Jane Example official portrait.jpg"}}}]}}
    claims["Q1"]["_sitelinks"] = {f"w{i}": {} for i in range(12)}
    monkeypatch.setattr(visuals.requests, "get", _wd_mock(pages, img, search, claims))
    ctx = "The Federal Reserve chair Jane Example said..."
    pic = visuals.portrait_search("Jane Example", tmp_path, ctx)
    assert pic and pic.license == "Public domain" and pic.famous
    pages["1"] = _page("File:Jane Example official portrait.jpg", "CC BY-NC 2.0", w=1200, h=1500)
    assert visuals.portrait_search("Jane Example", tmp_path, ctx) is None


def test_portrait_skips_namesake(tmp_path, monkeypatch):
    """同姓同名の別人（説明がニュースと合わない人）の写真は使わない。"""
    pages = {"1": _page("File:John Walsh.jpg", "CC BY 2.0", w=1200, h=1500)}
    img = _png_bytes(tmp_path, (1200, 1500))
    search = [{"id": "Q1", "description": "American television personality and victim advocate"}]
    claims = {"Q1": {"P18": [{"mainsnak": {"datavalue": {"value": "John Walsh.jpg"}}}]}}
    monkeypatch.setattr(visuals.requests, "get", _wd_mock(pages, img, search, claims))
    ctx = "Accenture on Monday fired John Walsh, its CEO for the Americas, after an independent review."
    assert visuals.portrait_search("John Walsh", tmp_path, ctx) is None


def test_identity_matches():
    assert visuals.identity_matches("Governor of the Bank of Japan", "BOJ: the Bank of Japan kept rates")
    assert not visuals.identity_matches("American businessman", "an American businessman was fired")
    assert not visuals.identity_matches("", "anything")


def test_logo_from_wikidata_without_logo_in_title(tmp_path, monkeypatch):
    pages = {"1": _page("File:Accenture.svg", "Public domain", restr="trademarked", mime="image/svg+xml")}
    img = _png_bytes(tmp_path, (400, 120))
    search = [{"id": "Q338825", "description": "Irish multinational professional services company"}]
    claims = {"Q338825": {"P154": [{"mainsnak": {"datavalue": {"value": "Accenture.svg"}}}]}}
    monkeypatch.setattr(visuals.requests, "get", _wd_mock(pages, img, search, claims))
    logo = visuals.logo_search("Accenture", tmp_path)
    assert logo and logo.kind == "logo" and logo.title == "Accenture.svg"


def test_logo_title_rule():
    assert visuals._logo_title_ok("File:Accenture.svg", "Accenture", False)
    assert visuals._logo_title_ok("File:Kioxia logo.png", "Kioxia", False)
    assert not visuals._logo_title_ok("File:Accenture office.jpg", "Accenture", False)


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


def test_portrait_confirmed_by_company_leader(tmp_path, monkeypatch):
    """説明文がありふれた語だけでも、ニュースの企業の CEO として登録されていれば本人とみなす。"""
    pages = {"1": _page("File:Elon Musk.jpg", "CC BY 2.0", w=1200, h=1500)}
    img = _png_bytes(tmp_path, (1200, 1500))
    search = [{"id": "Q317521", "description": "businessman and investor (born 1971)"}]
    claims = {"Q317521": {"P18": [{"mainsnak": {"datavalue": {"value": "Elon Musk.jpg"}}}]}}
    monkeypatch.setattr(visuals.requests, "get", _wd_mock(pages, img, search, claims))
    ctx = "Tesla and SpaceX end merger talks after failing to agree on valuation terms"
    assert visuals.portrait_search("Elon Musk", tmp_path, ctx) is None  # 名前と説明だけでは使わない
    assert visuals.portrait_search("Elon Musk", tmp_path, ctx, leaders={"Q317521"}) is not None


def test_entity_image_uses_registered_image_not_people(tmp_path, monkeypatch):
    pages = {"1": _page("File:NVIDIA Headquarters.jpg", "CC BY-SA 4.0", w=1600, h=900)}
    img = _png_bytes(tmp_path)
    search = [{"id": "Q182477", "description": "American technology company"}]
    claims = {"Q182477": {"P18": [{"mainsnak": {"datavalue": {"value": "NVIDIA Headquarters.jpg"}}}]}}
    monkeypatch.setattr(visuals.requests, "get", _wd_mock(pages, img, search, claims))
    a = visuals.entity_image("Nvidia", tmp_path)
    assert a and a.subject and a.title == "NVIDIA Headquarters.jpg"
    claims["Q182477"]["P569"] = [{"mainsnak": {}}]  # 人物の項目は使わない
    assert visuals.entity_image("Nvidia", tmp_path) is None


def test_rethumb_targets_pending(tmp_path):
    import json
    from keizai_shorts.rethumb import targets
    d = tmp_path / "runs" / "2026-12"
    d.mkdir(parents=True)
    (d / "a.json").write_text(json.dumps({"status": "uploaded", "youtube_video_id": "A", "thumbnail_note": "失敗(429): x"}))
    (d / "b.json").write_text(json.dumps({"status": "uploaded", "youtube_video_id": "B", "thumbnail_note": "設定済み"}))
    assert [p.name for p in targets(tmp_path, pending=True)] == ["a.json"]
    assert [p.name for p in targets(tmp_path, video_id="B")] == ["b.json"]
