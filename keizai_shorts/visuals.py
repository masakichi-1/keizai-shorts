"""ニュースに合った画像を自動で選ぶ。

予算0円で、自動で使っても権利的に安全なものだけを使う:
1. Wikimedia Commons の画像のうち、商用利用・改変が許されたライセンス（CC0 / パブリックドメイン /
   CC BY / CC BY-SA）で、肖像権・商標などの「利用制限」表示がないもの
2. 見つからなければ、ニュースの数値から自前で描いた図（CC0）

報道機関の写真は使わない。使った画像は出典・作者・ライセンスを台帳と説明欄に記録する。
"""
from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import asdict, dataclass
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .sources.news import UA, strip_html

log = logging.getLogger(__name__)


def _http_get(url, **kw):
    """Wikimedia は短時間に引きすぎると 429 を返すので、少し待って最大3回やり直す。"""
    import time
    for i in range(3):
        r = requests.get(url, **kw)
        if getattr(r, "status_code", 200) != 429 or i == 2:
            return r
        time.sleep(5 * (i + 1))
    return r


COMMONS_API = "https://commons.wikimedia.org/w/api.php"

# 商用・改変OKのライセンスだけ許可する（NC=非営利、ND=改変禁止 は不可）
ALLOWED_LICENSE = re.compile(r"^(cc0|public domain|pd\b|pd-|cc[- ]by(-sa)?[- ]\d(\.\d)?)", re.I)
BLOCKED_LICENSE = re.compile(r"\b(nc|nd)\b|non-?commercial|no ?deriv|fair use", re.I)


@dataclass
class Asset:
    path: str
    kind: str  # photo / generated
    title: str
    source_url: str
    author: str
    license: str
    license_url: str = ""
    famous: bool = False  # 本人確認済みの有名人の写真（多くの言語版ウィキペディアに記事がある人）
    subject: bool = False  # ニュースの中心の会社・組織・場所の公式な代表画像（Wikidata の画像）。サムネの主役に使える

    def credit(self) -> str:
        if self.kind == "generated":
            return f"{self.title}（自作・CC0）"
        return f"{self.title} / {self.author} / {self.license} / {self.source_url}"

    def to_dict(self) -> dict:
        return asdict(self)


def license_ok(short_name: str, restrictions: str = "") -> bool:
    if restrictions.strip():  # 肖像権・商標などの注意書きがある画像は使わない
        return False
    s = (short_name or "").strip()
    return bool(ALLOWED_LICENSE.search(s)) and not BLOCKED_LICENSE.search(s)


def commons_search(query: str, workdir: Path, limit: int = 8) -> list[Asset]:
    params = {
        "action": "query", "format": "json", "generator": "search",
        "gsrsearch": f"{query} filetype:bitmap", "gsrnamespace": 6, "gsrlimit": limit,
        "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1920,
    }
    r = _http_get(COMMONS_API, params=params, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    pages = sorted((r.json().get("query", {}).get("pages", {}) or {}).values(), key=lambda p: p.get("index", 99))
    out = []
    for p in pages:
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        if not license_ok(lic, meta.get("Restrictions", {}).get("value", "")):
            continue
        if info.get("mime") not in ("image/jpeg", "image/png") or info.get("width", 0) < 1000:
            continue
        if info.get("width", 1) < info.get("height", 1):  # 横長の画像だけ
            continue
        url = info.get("thumburl") or info.get("url")
        dest = workdir / f"asset_{hashlib.sha1(url.encode()).hexdigest()[:10]}.jpg"
        try:
            img = _http_get(url, headers={"User-Agent": UA}, timeout=30)
            img.raise_for_status()
            dest.write_bytes(img.content)
            Image.open(dest).convert("RGB").save(dest, "JPEG", quality=92)
        except Exception as exc:
            log.warning("image download failed %s: %s", url, exc)
            continue
        out.append(Asset(
            path=str(dest), kind="photo",
            title=p.get("title", "").removeprefix("File:"),
            source_url=info.get("descriptionurl", url),
            author=strip_html(meta.get("Artist", {}).get("value", "")) or "不明",
            license=lic, license_url=meta.get("LicenseUrl", {}).get("value", ""),
        ))
    return out


def generated_visual(workdir: Path, name: str, headline: str, figure_label: str, figure_value: str,
                     font_path: str, seed: str, badge: str = "") -> Asset:
    """写真が見つからないときの自作の図（数値を大きく描いたボード）。"""
    W, H = 1600, 900
    h = int(hashlib.sha1(seed.encode()).hexdigest(), 16)
    hues = [((18, 52, 96), (40, 110, 180)), ((70, 20, 60), (180, 60, 120)), ((10, 70, 60), (30, 150, 120)),
            ((80, 50, 10), (200, 130, 30))]
    top, bottom = hues[h % len(hues)]
    img = Image.new("RGB", (W, H))
    d = ImageDraw.Draw(img)
    for y in range(H):
        t = y / H
        d.line([(0, y), (W, y)], fill=tuple(int(a + (b - a) * t) for a, b in zip(top, bottom)))
    # 情報のない装飾グラフは描かない。固定の薄いドット柄だけ
    dot = tuple(min(255, v + 18) for v in bottom)
    for y in range(30, H, 60):
        for x in range(30 + (y // 60 % 2) * 30, W, 60):
            d.ellipse([x - 3, y - 3, x + 3, y + 3], fill=dot)
    f_big = ImageFont.truetype(font_path, 200)
    f_mid = ImageFont.truetype(font_path, 64)
    if figure_value:
        w = d.textlength(figure_value, font=f_big)
        d.text(((W - w) / 2, 300), figure_value, font=f_big, fill=(255, 255, 255), stroke_width=6, stroke_fill=(0, 0, 0))
        w = d.textlength(figure_label, font=f_mid)
        d.text(((W - w) / 2, 190), figure_label, font=f_mid, fill=(255, 235, 120))
        if badge:  # 変化の大きさ（出典の数値で確認済みのものだけ）
            draw_badge(d, badge, (W // 2, 600), ImageFont.truetype(font_path, 64))
    elif headline:
        f = ImageFont.truetype(font_path, 110)
        w = d.textlength(headline[:12], font=f)
        d.text(((W - w) / 2, 360), headline[:12], font=f, fill=(255, 255, 255), stroke_width=5, stroke_fill=(0, 0, 0))
    path = workdir / f"{name}.png"
    img.save(path)
    return Asset(path=str(path), kind="generated", title=f"{figure_label or headline[:12]}の図",
                 source_url="", author="自作", license="CC0")


def draw_badge(d: ImageDraw.ImageDraw, text: str, center: tuple[int, int], font) -> None:
    w = d.textlength(text, font=font)
    cx, cy = center
    h = font.size + 36
    d.rounded_rectangle([cx - w / 2 - 40, cy - h / 2, cx + w / 2 + 40, cy + h / 2], h // 2,
                        fill=(230, 30, 60), outline=(255, 255, 255), width=5)
    d.text((cx - w / 2, cy - font.size / 2 - 6), text, font=font, fill=(255, 255, 255))


TRADEMARK_ONLY = re.compile(r"^\W*(trademark(ed)?|商標)[^.]*\.?\W*$", re.I | re.S)


WIKIDATA_API = "https://www.wikidata.org/w/api.php"


def wikidata_logo_title(company_en: str) -> str:
    """Wikidata の「ロゴ画像」(P154) に登録された Commons のファイル名。会社名の検索で最初に見つかった企業のもの。"""
    r = _http_get(WIKIDATA_API, params={"action": "wbsearchentities", "search": company_en, "language": "en",
                                           "type": "item", "limit": 5, "format": "json"},
                     headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    ids = [e.get("id") for e in (r.json() or {}).get("search", []) if e.get("id")]
    if not ids:
        return ""
    r = _http_get(WIKIDATA_API, params={"action": "wbgetentities", "ids": "|".join(ids), "props": "claims",
                                           "format": "json"}, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    ents = (r.json() or {}).get("entities", {})
    for i in ids:  # 検索順（一番それらしいもの）から
        for c in ents.get(i, {}).get("claims", {}).get("P154", []):
            v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(v, str) and v:
                return "File:" + v
    return ""


def _logo_title_ok(title: str, company_en: str, from_wikidata: bool) -> bool:
    if from_wikidata:
        return True
    low = title.lower()
    if company_en.split()[0].lower() not in low:
        return False
    # Commons のロゴは「Accenture.svg」のように logo と書かれていないことも多い
    return "logo" in low or low.endswith(".svg")


def logo_search(company_en: str, workdir: Path) -> Asset | None:
    """企業ロゴを Wikidata（ロゴ画像の登録）→ Wikimedia Commons の検索 の順で探す。

    ロゴは単純な図形として PD（PD-textlogo）や CC になっているものだけ使う。商標であること自体は、
    ニュースで「どの企業か」を示す目的なら問題にならないため、制限表示が「商標」だけのものは許可する。
    提携・推奨に見えないよう、動画では画面の隅に小さく出す。
    """
    if not company_en:
        return None
    iiprop = {"prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 800}
    tries: list[tuple[dict, bool]] = []
    try:
        wd = wikidata_logo_title(company_en)
    except Exception as exc:
        log.warning("wikidata logo lookup failed: %s", exc)
        wd = ""
    if wd:
        tries.append(({"action": "query", "format": "json", "titles": wd, **iiprop}, True))
    tries.append(({"action": "query", "format": "json", "generator": "search",
                   "gsrsearch": f'intitle:"{company_en}" logo', "gsrnamespace": 6, "gsrlimit": 8, **iiprop}, False))
    for params, from_wd in tries:
        r = _http_get(COMMONS_API, params=params, headers={"User-Agent": UA}, timeout=20)
        r.raise_for_status()
        pages = sorted((r.json().get("query", {}).get("pages", {}) or {}).values(), key=lambda p: p.get("index", 99))
        for p in pages:
            title = p.get("title", "")
            if not _logo_title_ok(title, company_en, from_wd):
                continue
            info = (p.get("imageinfo") or [{}])[0]
            meta = info.get("extmetadata", {})
            lic = meta.get("LicenseShortName", {}).get("value", "")
            restr = strip_html(meta.get("Restrictions", {}).get("value", ""))
            if not license_ok(lic, "" if TRADEMARK_ONLY.match(restr or "") else restr):
                continue
            url = info.get("thumburl") or info.get("url")
            if not url:
                continue
            dest = workdir / f"logo_{hashlib.sha1(url.encode()).hexdigest()[:10]}.png"
            try:
                img = _http_get(url, headers={"User-Agent": UA}, timeout=30)
                img.raise_for_status()
                dest.write_bytes(img.content)
                Image.open(dest).convert("RGBA").save(dest, "PNG")
            except Exception as exc:
                log.warning("logo download failed %s: %s", url, exc)
                continue
            return Asset(path=str(dest), kind="logo", title=title.removeprefix("File:"),
                         source_url=info.get("descriptionurl", url),
                         author=strip_html(meta.get("Artist", {}).get("value", "")) or "不明",
                         license=lic, license_url=meta.get("LicenseUrl", {}).get("value", ""))
    return None


PERSONALITY_ONLY = re.compile(r"^\W*(personality rights?|肖像権)[^.]*\.?\W*$", re.I | re.S)


GENERIC_DESC = {"american", "japanese", "british", "chinese", "german", "french", "korean", "canadian",
                "indian", "australian", "politician", "businessman", "businessperson", "businesswoman",
                "economist", "lawyer", "attorney", "banker", "executive", "former", "born", "official",
                "person", "people", "public", "servant", "manager", "member", "investment", "university",
                "japan", "china", "united", "states", "america", "kingdom", "britain", "england", "germany",
                "france", "korea", "canada", "india", "australia", "from", "with", "of the", "and the",
                "company", "corporation", "group", "chief", "president", "director", "founder", "officer"}


def identity_matches(description: str, context: str) -> bool:
    """Wikidata の人物説明（例: Chair of the Federal Reserve）に、ニュース本文にも出てくる固有の語があるか。

    同姓同名の別人（例: 企業幹部と同じ名前のテレビ司会者）の写真を使う事故を防ぐ。
    国籍・職業などのありふれた語だけの一致は数えない。
    """
    low = context.lower()
    words = re.findall(r"[a-z][a-z.&'-]{3,}", (description or "").lower())
    return any(w not in GENERIC_DESC and re.search(r"\b" + re.escape(w) + r"\b", low) for w in words)


FAMOUS_SITELINKS = 8  # この数以上の言語版ウィキペディアに記事がある人を「有名」とみなす


LINK_PROPS = ("P108", "P39", "P1830", "P463", "P488", "P1037", "P169")  # 勤務先・役職・所有・所属など
LEADER_PROPS = ("P169", "P112", "P488", "P1037")  # 企業の CEO・創業者・会長・経営者


def _wd(params: dict) -> dict:
    r = _http_get(WIKIDATA_API, params={**params, "format": "json"}, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    return r.json() or {}


def _claim_ids(ent: dict, props) -> list[str]:
    out = []
    for prop in props:
        for c in ent.get("claims", {}).get(prop, []):
            v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
            if isinstance(v, dict) and v.get("id"):
                out.append(v["id"])
    return out


def company_leaders(company_en: str) -> set[str]:
    """ニュースの企業の Wikidata に登録された CEO・創業者・会長の ID。"""
    if not company_en:
        return set()
    hits = _wd({"action": "wbsearchentities", "search": company_en, "language": "en", "type": "item", "limit": 3})
    ids = [e["id"] for e in hits.get("search", []) if e.get("id")]
    if not ids:
        return set()
    ents = _wd({"action": "wbgetentities", "ids": ids[0], "props": "claims"}).get("entities", {})
    return set(_claim_ids(ents.get(ids[0], {}), LEADER_PROPS))


def _linked_labels_match(ent: dict, context: str) -> bool:
    """人物の勤務先・役職・所有する会社などの名前が、ニュース本文に出てくるか（例: マスク → Tesla, SpaceX）。"""
    ids = list(dict.fromkeys(_claim_ids(ent, LINK_PROPS)))[:40]
    if not ids:
        return False
    ents = _wd({"action": "wbgetentities", "ids": "|".join(ids), "props": "labels", "languages": "en"})
    low = context.lower()
    for e in ents.get("entities", {}).values():
        label = (e.get("labels", {}).get("en", {}) or {}).get("value", "")
        if len(label) >= 3 and label.lower() not in GENERIC_DESC and \
                re.search(r"\b" + re.escape(label.lower()) + r"\b", low):
            return True
    return False


def wikidata_portrait_title(name_en: str, context: str, leaders: set[str] | None = None) -> tuple[str, bool]:
    """名前で Wikidata を引き、ニュースとつながりが確認できる人物の写真 (P18) のファイル名と「有名か」を返す。

    本人の確認は次のどれか（同姓同名の別人を避けるため、名前だけでは使わない）:
    - ニュースの企業の CEO・創業者・会長として登録されている
    - 人物の説明文（例: Chair of the Federal Reserve）の固有の語が本文に出てくる
    - 人物の勤務先・役職・所有する会社などの名前が本文に出てくる
    """
    hits = _wd({"action": "wbsearchentities", "search": name_en, "language": "en", "type": "item", "limit": 7})
    cands = [e for e in hits.get("search", []) if e.get("id")]
    if not cands:
        return "", False
    ents = _wd({"action": "wbgetentities", "ids": "|".join(e["id"] for e in cands),
                "props": "claims|sitelinks"}).get("entities", {})
    confirmed = []
    for e in cands:
        ent = ents.get(e["id"], {})
        if not ent.get("claims", {}).get("P18"):
            continue
        if (leaders and e["id"] in leaders) or identity_matches(e.get("description", ""), context) \
                or _linked_labels_match(ent, context):
            confirmed.append((e["id"], ent))
    if len(confirmed) != 1:  # 見つからない・候補が2人以上（どちらか分からない）なら使わない
        return "", False
    _, ent = confirmed[0]
    famous = len(ent.get("sitelinks") or {}) >= FAMOUS_SITELINKS
    for c in ent.get("claims", {}).get("P18", []):
        v = c.get("mainsnak", {}).get("datavalue", {}).get("value")
        if isinstance(v, str) and v:
            return "File:" + v, famous
    return "", False


def portrait_search(name_en: str, workdir: Path, context: str, leaders: set[str] | None = None) -> Asset | None:
    """ニュースに登場する公人（中央銀行総裁・議長・大臣など）の写真を探す。

    Commons を名前で検索すると同姓同名の別人が出るので、Wikidata で「ニュースの内容と説明が合う人物」が
    1人に決まったときだけ、その人物に登録された写真 (P18) を使う。
    商用可ライセンス（PD・CC0・CC BY/BY-SA）のものだけ。Commons の人物写真に付く「肖像権の注意」は、
    広告や推奨に使わない限り報道・解説での利用を妨げないため、その注意書きだけなら許可する。
    """
    if not name_en:
        return None
    try:
        title, famous = wikidata_portrait_title(name_en, context, leaders)
    except Exception as exc:
        log.warning("wikidata portrait lookup failed: %s", exc)
        return None
    if not title:
        log.warning("portrait skipped (identity not confirmed): %s", name_en)
        return None
    params = {"action": "query", "format": "json", "titles": title,
              "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1600}
    r = _http_get(COMMONS_API, params=params, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    for p in (r.json().get("query", {}).get("pages", {}) or {}).values():
        title = p.get("title", "")
        info = (p.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        restr = strip_html(meta.get("Restrictions", {}).get("value", ""))
        if not license_ok(lic, "" if PERSONALITY_ONLY.match(restr or "") else restr):
            continue
        if info.get("mime") not in ("image/jpeg", "image/png") or min(info.get("width", 0), info.get("height", 0)) < 600:
            continue
        url = info.get("thumburl") or info.get("url")
        dest = workdir / f"person_{hashlib.sha1(url.encode()).hexdigest()[:10]}.jpg"
        try:
            img = _http_get(url, headers={"User-Agent": UA}, timeout=30)
            img.raise_for_status()
            dest.write_bytes(img.content)
            Image.open(dest).convert("RGB").save(dest, "JPEG", quality=92)
        except Exception as exc:
            log.warning("portrait download failed %s: %s", url, exc)
            continue
        return Asset(path=str(dest), kind="photo", title=title.removeprefix("File:"),
                     source_url=info.get("descriptionurl", url),
                     author=strip_html(meta.get("Artist", {}).get("value", "")) or "不明",
                     license=lic, license_url=meta.get("LicenseUrl", {}).get("value", ""), famous=famous)
    return None


def entity_image(name_en: str, workdir: Path) -> Asset | None:
    """ニュースの中心の会社・組織・場所（例: Nvidia, Federal Reserve）の代表画像を Wikidata の「画像」(P18) から取る。

    全文検索の写真（教会・スーパーなど無関係なものが出やすい）と違い、その組織に登録された画像なので話題とずれない。
    人物は対象外（生年月日がある項目は使わない。人物の写真は本人確認つきの portrait_search で扱う）。
    """
    if not name_en:
        return None
    hits = _wd({"action": "wbsearchentities", "search": name_en, "language": "en", "type": "item", "limit": 3})
    ids = [e["id"] for e in hits.get("search", []) if e.get("id")]
    if not ids:
        return None
    ent = _wd({"action": "wbgetentities", "ids": ids[0], "props": "claims"}).get("entities", {}).get(ids[0], {})
    claims = ent.get("claims", {})
    if claims.get("P569"):  # 人物
        return None
    files = [c.get("mainsnak", {}).get("datavalue", {}).get("value") for c in claims.get("P18", [])]
    files = [f for f in files if isinstance(f, str) and f]
    if not files:
        return None
    params = {"action": "query", "format": "json", "titles": "File:" + files[0],
              "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1600}
    r = _http_get(COMMONS_API, params=params, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    for pg in (r.json().get("query", {}).get("pages", {}) or {}).values():
        info = (pg.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        restr = strip_html(meta.get("Restrictions", {}).get("value", ""))
        if not license_ok(lic, "" if (TRADEMARK_ONLY.match(restr or "") or PERSONALITY_ONLY.match(restr or "")) else restr):
            return None
        if info.get("mime") not in ("image/jpeg", "image/png") or min(info.get("width", 0), info.get("height", 0)) < 500:
            return None
        url = info.get("thumburl") or info.get("url")
        dest = workdir / f"entity_{hashlib.sha1(url.encode()).hexdigest()[:10]}.jpg"
        img = _http_get(url, headers={"User-Agent": UA}, timeout=30)
        img.raise_for_status()
        dest.write_bytes(img.content)
        Image.open(dest).convert("RGB").save(dest, "JPEG", quality=92)
        return Asset(path=str(dest), kind="photo", title=pg.get("title", "").removeprefix("File:"),
                     source_url=info.get("descriptionurl", url),
                     author=strip_html(meta.get("Artist", {}).get("value", "")) or "不明",
                     license=lic, license_url=meta.get("LicenseUrl", {}).get("value", ""), subject=True)
    return None


def name_card(workdir: Path, name: str, font_path: str) -> Asset:
    """安全なロゴが見つからないときの社名カード（自作）。"""
    f = ImageFont.truetype(font_path, 72)
    tmp = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    w = int(tmp.textlength(name, font=f)) + 80
    img = Image.new("RGBA", (max(w, 300), 130), (255, 255, 255, 255))
    ImageDraw.Draw(img).text((40, 22), name, font=f, fill=(20, 20, 24))
    path = workdir / "name_card.png"
    img.save(path)
    return Asset(path=str(path), kind="generated", title=f"{name}（社名表示）", source_url="", author="自作", license="CC0")


def pick_assets(queries: list[str], workdir: Path, want: int, fallback) -> list[Asset]:
    """検索語ごとに1枚ずつ、重複なく集める。足りなければ自作の図で埋める。"""
    picked, seen = [], set()
    for q in queries:
        if len(picked) >= want:
            break
        try:
            for a in commons_search(q, workdir):
                if a.source_url not in seen:
                    seen.add(a.source_url)
                    picked.append(a)
                    break
        except Exception as exc:
            log.warning("commons search failed %s: %s", q, exc)
    while len(picked) < 1:
        picked.append(fallback(len(picked)))
    return picked


# ---------- 描画用 ----------

def cover(img: Image.Image, size: tuple[int, int]) -> Image.Image:
    w, h = size
    s = max(w / img.width, h / img.height)
    im = img.resize((int(img.width * s) + 1, int(img.height * s) + 1), Image.LANCZOS)
    x, y = (im.width - w) // 2, (im.height - h) // 2
    return im.crop((x, y, x + w, y + h))


def contain(img: Image.Image, box: tuple[int, int]) -> Image.Image:
    bw, bh = box
    s = min(bw / img.width, bh / img.height)
    return img.resize((int(img.width * s), int(img.height * s)), Image.LANCZOS)


def backdrop(path: str, size: tuple[int, int], blur: int = 28, darken: float = 0.55) -> Image.Image:
    img = Image.open(path).convert("RGB")
    bg = cover(img, size).filter(ImageFilter.GaussianBlur(blur))
    return Image.eval(bg, lambda v: int(v * darken))
