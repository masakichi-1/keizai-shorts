"""Wikipedia「Portal:Current events」（英語版）から、その日の出来事を集める。

- 編集者が報道を確認して載せた出来事で、各項目に出典（報道機関の記事）が付いている。
- 本文は CC BY-SA。台本は自分の言葉で要約し、説明欄に Wikipedia と出典を明記する。
- GDELT が混雑で使えない日でも、主要ニュースを安定して拾うための取得元。
"""
from __future__ import annotations

import hashlib
import logging
import re
from datetime import date, datetime, time, timedelta, timezone

import requests

from ..models import NewsItem
from .news import UA

log = logging.getLogger(__name__)
API = "https://en.wikipedia.org/w/api.php"
EXT_LINK = re.compile(r"\[(https?://[^\s\]]+)\s+\(?([^\]\)]+?)\)?\]")
SKIP_SECTIONS = {"Sports", "Arts and culture"}  # 経済と関係の薄い分類
# 文の区切り（"U.S." のような略語の後では切らない）
SENT_END = re.compile(r"(?<=[a-z0-9)\]][.!?])\s+(?=[A-Z\"'])")
JP_RE = re.compile(r"\b(Japan|Japanese|Tokyo|Nikkei|yen|Bank of Japan)\b")


def page_title(d: date) -> str:
    return f"Portal:Current events/{d.year}_{d.strftime('%B')}_{d.day}"


def fetch_wikitext(d: date) -> str:
    r = requests.get(API, params={"action": "parse", "page": page_title(d), "prop": "wikitext",
                                  "format": "json", "formatversion": 2},
                     headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    return (r.json().get("parse") or {}).get("wikitext", "")


def plain(text: str) -> str:
    """ウィキ記法を普通の文にする。"""
    t = EXT_LINK.sub("", text)
    t = re.sub(r"<ref[^>]*>.*?</ref>|<ref[^/]*/>", "", t, flags=re.S)
    t = re.sub(r"\{\{[^{}]*\}\}", "", t)
    t = re.sub(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]", r"\1", t)
    t = re.sub(r"'{2,}", "", t)
    t = re.sub(r"<[^>]+>", "", t)
    return re.sub(r"\s+", " ", t).strip()


def parse(wikitext: str, d: date) -> list[NewsItem]:
    """箇条書きの末端（出典リンクが付いた行）を1件のニュースにする。親の行は話題名として添える。"""
    out: list[NewsItem] = []
    section = ""
    stack: list[str] = []
    for raw in wikitext.splitlines():
        line = raw.strip()
        m = re.fullmatch(r"'''(.+?)'''", line)
        if m:
            section, stack = plain(m.group(1)), []
            continue
        if not line.startswith("*") or section in SKIP_SECTIONS:
            continue
        depth = len(line) - len(line.lstrip("*"))
        body = line.lstrip("*").strip()
        stack = stack[:depth - 1]
        links = EXT_LINK.findall(body)
        text = plain(body)
        if not links:
            stack.append(text)
            continue
        if len(text) < 30:
            continue
        sources = []
        for url, name in links:
            name = name.strip()
            if name and name not in [s for _, s in sources]:
                sources.append((url, name))
        context = " / ".join(s for s in stack if s)
        first = SENT_END.split(text)[0]
        names = [n for _, n in sources]
        nid = "wp-" + hashlib.sha1(text.encode()).hexdigest()[:10]
        out.append(NewsItem(
            id=nid,
            title=first[:160],
            summary=f"{len(sources)}媒体が報道: " + "、".join(names[:5]) + (f"（話題: {context}）" if context else ""),
            url=sources[0][0],
            source_name=f"{names[0]} ほか{len(names) - 1}媒体（Wikipedia Current events経由）" if len(names) > 1
            else f"{names[0]}（Wikipedia Current events経由）",
            region="jp" if JP_RE.search(text + " " + context) else "overseas",
            published_at=datetime.combine(d, time(12), tzinfo=timezone.utc).isoformat(),
            source_kind="press",
            body_text="\n".join([f"分類: {section}", f"話題: {context}" if context else "", text,
                                 "出典: " + "、".join(f"{n} {u}" for u, n in sources),
                                 f"https://en.wikipedia.org/wiki/{page_title(d).replace(' ', '_')}"]).strip(),
        ))
    return out


def fetch_news(days: int = 2, today: date | None = None) -> list[NewsItem]:
    today = today or datetime.now(timezone.utc).date()
    items: list[NewsItem] = []
    for i in range(days):
        d = today - timedelta(days=i)
        try:
            items += parse(fetch_wikitext(d), d)
        except Exception as exc:
            log.warning("Wikipedia current events %s failed: %s", d, exc)
    log.info("wikipedia current events: %d items", len(items))
    return items
