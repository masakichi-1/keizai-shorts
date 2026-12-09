"""アップロード済みの動画のサムネを、台帳の記録から作り直して設定する。

- 未設定（YouTube の回数制限 429 など）のものを、次の実行のついでに少しずつ付け直す（--pending）
- 主役の選び方を直したあと、過去の動画のサムネを作り直す（--video-id）
動画の素材（画像ファイル）は実行ごとに消えるので、主役（本人確認済みの人物・組織の代表画像・ロゴ）は取り直す。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from . import thumb_bg
from .thumbnail import pick_subject, render_thumbnail, style_of
from .visuals import Asset, _http_get, COMMONS_API, entity_image, license_ok, logo_search, strip_html, UA, PERSONALITY_ONLY

log = logging.getLogger(__name__)

SUBJECT_PROMPT = """次の経済ニュースの見出しで、中心にある会社・組織・機関・場所の英語の正式名を1つだけ答えてください。
人物名は不可。該当がなければ空文字。JSONだけを返す: {{"main_subject_en": ""}}
見出し: {title}
"""


def _commons_file(title: str, workdir: Path, famous: bool) -> Asset | None:
    """台帳に記録した Commons の画像を取り直す（ライセンスも確認し直す）。"""
    params = {"action": "query", "format": "json", "titles": "File:" + title,
              "prop": "imageinfo", "iiprop": "url|size|extmetadata|mime", "iiurlwidth": 1600}
    r = _http_get(COMMONS_API, params=params, headers={"User-Agent": UA}, timeout=20)
    r.raise_for_status()
    for pg in (r.json().get("query", {}).get("pages", {}) or {}).values():
        info = (pg.get("imageinfo") or [{}])[0]
        meta = info.get("extmetadata", {})
        lic = meta.get("LicenseShortName", {}).get("value", "")
        restr = strip_html(meta.get("Restrictions", {}).get("value", ""))
        if not license_ok(lic, "" if PERSONALITY_ONLY.match(restr or "") else restr):
            return None
        url = info.get("thumburl") or info.get("url")
        if not url:
            return None
        dest = workdir / ("re_" + str(abs(hash(title)))[:10] + ".jpg")
        img = _http_get(url, headers={"User-Agent": UA}, timeout=30)
        img.raise_for_status()
        dest.write_bytes(img.content)
        return Asset(str(dest), "photo", title, info.get("descriptionurl", url), "", lic, famous=famous)
    return None


def rebuild(rec: dict, workdir: Path, font: str, llm=None) -> Path:
    s = rec.get("script") or {}
    news = rec.get("news") or {}
    assets: list[Asset] = []
    for a in rec.get("assets") or []:
        if a.get("famous"):
            got = _commons_file(a["title"], workdir, famous=True)
            if got:
                assets.append(got)
                break
    subj = s.get("subject_en") or ""
    if not subj and llm is not None:
        try:
            subj = str(llm._call(SUBJECT_PROMPT.format(title=news.get("title", "")), llm.model, 0.0)
                       .get("main_subject_en") or "")
        except Exception as exc:
            log.warning("subject lookup failed: %s", exc)
    logo = None
    if subj:
        try:
            ent = entity_image(subj, workdir)
            if ent:
                assets.append(ent)
        except Exception as exc:
            log.warning("entity image failed: %s", exc)
        try:
            logo = logo_search(subj, workdir)
        except Exception as exc:
            log.warning("logo failed: %s", exc)
    sides = {r.get("side") for r in s.get("reactions") or []}
    side = "国内外の反応" if sides == {"jp", "overseas"} else "日本の反応" if sides == {"jp"} else "海外の反応"
    style = s.get("thumb_style") or "analysis"
    chosen = pick_subject(style, assets, logo, None)
    log.info("rethumb subject=%r (%s) logo=%s", subj, chosen.title if chosen else "無地", bool(logo))
    theme = rec.get("thumbnail_theme") or thumb_bg.choose(str(news.get("id") or news.get("title") or ""),
                                                          style_of(style), thumb_bg.subject_kind(chosen))
    rec["thumbnail_theme"] = theme
    return render_thumbnail(workdir / "thumbnail.png", font, s.get("thumb_text") or "", style, side, "",
                            chosen, logo=logo, theme=theme,
                            lead=s.get("thumb_lead") or "", quotes=s.get("thumb_quotes") or [])


def targets(ledger_dir: Path, video_id: str = "", pending: bool = False, limit: int = 2) -> list[Path]:
    out = []
    for f in sorted((ledger_dir / "runs").glob("*/*.json"), reverse=True):
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("status") != "uploaded" or not d.get("youtube_video_id"):
            continue
        if video_id and d["youtube_video_id"] == video_id:
            return [f]
        if pending and not video_id and str(d.get("thumbnail_note", "")).startswith("失敗"):
            out.append(f)
            if len(out) >= limit:
                break
    return out
