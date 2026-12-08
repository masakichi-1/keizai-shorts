"""公式機関などのRSSからニュース候補を集める。"""
from __future__ import annotations

import hashlib
import html
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import requests
from defusedxml import ElementTree as ET

from ..models import NewsItem

log = logging.getLogger(__name__)
UA = "keizai-shorts/0.1 (+automated news summary bot)"
TIMEOUT = 20


def strip_html(s: str) -> str:
    s = re.sub(r"(?is)<(script|style).*?</\1>", " ", s or "")
    s = re.sub(r"(?s)<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def _parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        d = parsedate_to_datetime(s)
    except (TypeError, ValueError):
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def _text(el, *names) -> str:
    for n in names:
        found = el.find(n)
        if found is not None:
            if found.text:
                return found.text.strip()
            href = found.get("href")
            if href:
                return href.strip()
    return ""


def parse_feed(xml_text: str, feed: dict) -> list[NewsItem]:
    """RSS 2.0 / RSS 1.0(RDF) / Atom をまとめて扱う。"""
    root = ET.fromstring(xml_text.encode("utf-8") if isinstance(xml_text, str) else xml_text)
    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "rss1": "http://purl.org/rss/1.0/",
        "dc": "http://purl.org/dc/elements/1.1/",
    }
    entries = (
        root.findall(".//item")
        or root.findall(".//rss1:item", ns)
        or root.findall(".//atom:entry", ns)
    )
    items: list[NewsItem] = []
    for e in entries:
        title = _text(e, "title", "{http://purl.org/rss/1.0/}title", "{http://www.w3.org/2005/Atom}title")
        link = _text(e, "link", "{http://purl.org/rss/1.0/}link", "{http://www.w3.org/2005/Atom}link")
        desc = _text(
            e, "description", "{http://purl.org/rss/1.0/}description",
            "{http://www.w3.org/2005/Atom}summary", "{http://www.w3.org/2005/Atom}content",
        )
        date = _parse_date(
            _text(e, "pubDate", "{http://purl.org/dc/elements/1.1/}date",
                  "{http://www.w3.org/2005/Atom}updated", "{http://www.w3.org/2005/Atom}published")
        )
        if not title or not link:
            continue
        nid = hashlib.sha1(link.encode()).hexdigest()[:12]
        items.append(
            NewsItem(
                id=nid,
                title=strip_html(title),
                summary=strip_html(desc)[:600],
                url=link,
                source_name=feed["name"],
                region=feed["region"],
                published_at=(date or datetime.now(timezone.utc)).isoformat(),
                source_kind=feed.get("kind", "official"),
            )
        )
    return items


def fetch_feeds(feeds: list[dict]) -> list[NewsItem]:
    out: list[NewsItem] = []
    for f in feeds:
        if not f.get("enabled"):
            continue
        try:
            r = requests.get(f["url"], headers={"User-Agent": UA}, timeout=TIMEOUT)
            r.raise_for_status()
            out.extend(parse_feed(r.content, f))
        except Exception as exc:  # 1つのフィードが落ちても全体は止めない
            log.warning("feed failed %s: %s", f["url"], exc)
    return out


def fetch_body(url: str, max_chars: int = 12000) -> str:
    """事実確認用に本文テキストを取る（公式ソースのみ。画面には使わない）。"""
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=TIMEOUT)
        r.raise_for_status()
        if "html" not in r.headers.get("content-type", "html"):
            return ""
        r.encoding = r.apparent_encoding or r.encoding
        return strip_html(r.text)[:max_chars]
    except Exception as exc:
        log.warning("body fetch failed %s: %s", url, exc)
        return ""


def has_term(text: str, term: str) -> bool:
    """英数字の語は単語として一致したときだけ（"AI" が "said" に当たらないように）。日本語は部分一致。"""
    t = term.lower()
    if re.fullmatch(r"[a-z0-9&.$%' -]+", t):
        return re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", text.lower()) is not None
    return t in text.lower()


def score(item: NewsItem, priority: list[str], skip: list[str]) -> float:
    text = f"{item.title} {item.summary}"
    if any(has_term(text, k) for k in skip):
        return -1
    return float(sum(1 for k in priority if has_term(text, k)))


def trend_score(item: NewsItem, trending_titles: list[str]) -> float:
    """話題性: 報じた媒体の数 ＋ Hacker News のトップ記事と重なるか。"""
    m = re.search(r"(\d+)媒体", item.summary)
    outlets = int(m.group(1)) if m else 0
    words = {w for w in re.findall(r"[A-Za-z][A-Za-z0-9.-]{2,}", item.title)}
    hn = sum(1 for t in trending_titles if len(words & set(re.findall(r"[A-Za-z][A-Za-z0-9.-]{2,}", t))) >= 2)
    return outlets * 0.5 + hn * 2


def pick_candidates(
    items: list[NewsItem], seen: set[str], priority: list[str], skip: list[str],
    max_age_hours: int, now: datetime | None = None, trending_titles: list[str] | None = None,
    topic_bonus=None, used_titles: list[str] | None = None,
) -> list[NewsItem]:
    """未使用・新しいものを、その日の注目度の高い順に並べる。

    経済キーワードは「経済ニュースかどうか」の判定と小さな加点に使い、並びは注目度（媒体数・話題性・新しさ）で決める。
    """
    from ..attention import pre_score, same_story

    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours)
    fresh = [it for it in items if datetime.fromisoformat(it.published_at) >= cutoff]
    scored = []
    for it in fresh:
        if it.id in seen or same_story(it, used_titles or []):
            continue
        kw = score(it, priority, skip)
        if kw < 0 or (kw == 0 and it.source_kind != "press"):
            continue
        att = pre_score(it, fresh, trending_titles or [], now, max_age_hours)
        s = att["total"] + 0.3 * kw
        if topic_bonus:
            s += topic_bonus(it)  # ジャンルの偏りを防ぐ小さな減点（負の値）
        it.attention = {**att, "keywords": kw, "rank_score": round(s, 2)}
        scored.append((s, it.published_at, it))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    # 同じ出来事を複数の媒体が出していたら、注目度がいちばん高い1件だけ残す（候補が同じ話題で埋まらないように）
    from ..attention import same_event
    out: list[NewsItem] = []
    for _, _, it in scored:
        twin = next((k for k in out if same_event(it.title, k.title, 0.5)), None)
        if twin is not None:
            # 同じ出来事の別の報道投稿は、反応を集める先として残す
            if it.social_uri and it.social_uri != twin.social_uri and it.social_uri not in twin.related_social_uris:
                twin.related_social_uris.append(it.social_uri)
            continue
        out.append(it)
    return out
