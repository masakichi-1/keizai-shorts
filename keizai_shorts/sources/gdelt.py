"""一般報道の「見出し」を GDELT（無料・キー不要・出典表示で利用可）から集め、話題ごとにまとめる。

- 記事本文は取得しない。使うのは見出し・媒体名・URL だけで、台本は自分の言葉で書く。
- 2社以上の別々の媒体が同じ話題を報じているものだけを候補にする（誤報・噂の除外）。
- 事実確認は、集めた複数社の見出しに書かれている内容とだけ照合する。
"""
from __future__ import annotations

import hashlib
import logging
import re
import time
import unicodedata
from datetime import datetime, timezone

import requests

from ..models import NewsItem
from .news import UA

log = logging.getLogger(__name__)
API = "https://api.gdeltproject.org/api/v2/doc/doc"

DEFAULT_QUERIES = {
    "english": '(economy OR stocks OR "interest rate" OR earnings OR inflation OR tariff OR CEO OR "stock market" '
               'OR yen OR "central bank") sourcelang:english',
    "japanese": "(経済 OR 株価 OR 決算 OR 金利 OR 円安 OR 為替 OR 日銀 OR 関税) sourcelang:japanese",
}
STOP = set("the a an of to in on for and or with as at by from is are was were be its it this that after over says said "
           "will new amid how why what".split())


def fetch(query: str, timespan: str = "24h", maxrecords: int = 150) -> list[dict]:
    r = requests.get(API, params={"query": query, "mode": "artlist", "format": "json", "maxrecords": maxrecords,
                                  "timespan": timespan, "sort": "hybridrel"},
                     headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    if not r.text.strip().startswith("{"):
        return []
    return r.json().get("articles", [])


def _tokens(title: str) -> set[str]:
    t = unicodedata.normalize("NFKC", title).lower()
    words = {w for w in re.findall(r"[a-z0-9][a-z0-9.%$'-]+", t) if w not in STOP and len(w) > 2}
    # 日本語は2文字ずつの組（バイグラム）で比べる
    ja = re.sub(r"[^぀-ヿ一-鿿]", "", t)
    words |= {ja[i:i + 2] for i in range(len(ja) - 1)}
    return words


def _sim(a: set[str], b: set[str]) -> float:
    return len(a & b) / max(1, min(len(a), len(b)))


def cluster(articles: list[dict], threshold: float = 0.5) -> list[list[dict]]:
    clusters: list[tuple[set[str], list[dict]]] = []
    for a in articles:
        tk = _tokens(a.get("title", ""))
        if len(tk) < 3:
            continue
        for ctk, members in clusters:
            if _sim(tk, ctk) >= threshold:
                members.append(a)
                ctk |= tk
                break
        else:
            clusters.append((set(tk), [a]))
    return [m for _, m in clusters]


def _domain_name(d: str) -> str:
    return re.sub(r"^www\.", "", d or "")


def to_news(clusters: list[list[dict]], min_outlets: int = 2) -> list[NewsItem]:
    """2媒体以上が報じた話題だけ NewsItem にする。数が多い話題ほど重要とみなす。"""
    out = []
    for members in clusters:
        domains = []
        for a in members:
            d = _domain_name(a.get("domain", ""))
            if d and d not in domains:
                domains.append(d)
        if len(domains) < min_outlets:
            continue
        lead = members[0]
        heads = []
        for a in members[:8]:
            heads.append(f"{_domain_name(a.get('domain', ''))}: {a.get('title', '').strip()}")
        jp = sum(1 for a in members if (a.get("sourcecountry") or "").lower() == "japan")
        try:
            seen = datetime.strptime(lead.get("seendate", ""), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        except ValueError:
            seen = datetime.now(timezone.utc)
        nid = "gd-" + hashlib.sha1(" ".join(sorted(_tokens(lead.get("title", ""))))[:200].encode()).hexdigest()[:10]
        out.append(NewsItem(
            id=nid,
            title=lead.get("title", "").strip(),
            summary=f"{len(domains)}媒体が報道: " + "、".join(domains[:5]),
            url=lead.get("url", ""),
            source_name=f"{domains[0]} ほか{len(domains) - 1}媒体（GDELT経由）",
            region="jp" if jp * 2 >= len(members) else "overseas",
            published_at=seen.isoformat(),
            source_kind="press",
            body_text="\n".join(heads),  # 事実確認はこの見出し群とだけ照合する
        ))
    out.sort(key=lambda n: int(re.search(r"(\d+)媒体", n.summary).group(1)), reverse=True)
    return out


def _fetch_retry(q: str, pause: float) -> list[dict]:
    """429（呼びすぎ）のときは少し待って最大2回まで取り直す。"""
    for attempt in range(2):
        try:
            return fetch(q, maxrecords=150)
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 429 or attempt == 1:
                raise
            time.sleep(pause * 2)
    return []


def fetch_news(queries: dict | None = None, min_outlets: int = 2, pause: float = 8.0,
               budget_seconds: float = 300) -> list[NewsItem]:
    """GDELT は1リクエスト/5秒程度の利用を求めているので、間隔を空けて順に取る。"""
    arts, seen_urls = [], set()
    start = time.monotonic()
    for i, q in enumerate((queries or DEFAULT_QUERIES).values()):
        if time.monotonic() - start > budget_seconds:  # 混雑時に動画作りの時間を食いつぶさない
            log.warning("GDELT: time budget used up after %d queries", i)
            break
        if i and pause:
            time.sleep(pause)
        try:
            for a in _fetch_retry(q, pause):
                if a.get("url") not in seen_urls:
                    seen_urls.add(a.get("url"))
                    arts.append(a)
        except Exception as exc:
            log.warning("GDELT failed: %s", exc)
    return to_news(cluster(arts), min_outlets)
