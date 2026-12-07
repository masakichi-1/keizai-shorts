"""その日の「注目度」でニュースを並べる。

注目度 = 報じた媒体の数（GDELT） + 他の取得元でも同じ話題が出ているか + Hacker News のトップに載っているか
       + 新しさ + （反応を集めたあと）Bluesky・HN での反応の量といいね数
ジャンルの偏りは小さな減点だけにして、注目度を優先する。同じ話題は48時間以内に繰り返さない。
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .models import NewsItem, Reaction
from .sources.gdelt import _sim, _tokens


def outlets(item: NewsItem) -> int:
    m = re.search(r"(\d+)媒体", item.summary)
    return int(m.group(1)) if m else 1


def cross_sources(item: NewsItem, items: list[NewsItem]) -> int:
    """同じ話題を出している“別の取得元”の数（公式発表と報道が両方あれば注目度が高い）。"""
    tk = _tokens(item.title)
    if len(tk) < 3:
        return 0
    names = {o.source_name.split(" ")[0] for o in items
             if o is not item and o.source_name != item.source_name and _sim(tk, _tokens(o.title)) >= 0.5}
    return len(names)


def hn_hits(item: NewsItem, trending_titles: list[str]) -> int:
    words = set(re.findall(r"[A-Za-z][A-Za-z0-9.-]{2,}", item.title))
    return sum(1 for t in trending_titles if len(words & set(re.findall(r"[A-Za-z][A-Za-z0-9.-]{2,}", t))) >= 2)


def pre_score(item: NewsItem, items: list[NewsItem], trending_titles: list[str], now: datetime,
              max_age_hours: int) -> dict:
    age_h = max(0.0, (now - datetime.fromisoformat(item.published_at)).total_seconds() / 3600)
    parts = {
        "outlets": float(outlets(item)),
        "cross_sources": 1.5 * cross_sources(item, items),
        "hn": 3.0 * hn_hits(item, trending_titles),
        "recency": round(2.0 * max(0.0, 1 - age_h / max_age_hours), 2),
        # 報道機関の Bluesky 投稿についた反応の数（対数。外れ値に引っ張られないように）
        "social": round(0.8 * math.log1p(getattr(item, "social_count", 0)), 2),
    }
    parts["total"] = round(sum(parts.values()), 2)
    return parts


def engagement(cands: list[Reaction]) -> dict:
    """反応の量（件数）といいね・リポスト数。外れ値に引っ張られないよう対数にする。"""
    n = len(cands)
    likes = sum(getattr(r, "engagement", 0) for r in cands)
    parts = {"reactions": round(min(n, 50) / 10, 2), "likes": round(math.log1p(likes), 2)}
    parts["total"] = round(parts["reactions"] + parts["likes"], 2)
    return parts


def recent_titles(ledger_dir: Path, hours: int = 48, now: datetime | None = None) -> list[str]:
    now = now or datetime.now(timezone.utc)
    out = []
    for f in sorted((ledger_dir / "runs").glob("*/*.json"), reverse=True)[:40]:
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        if d.get("status") not in ("rendered", "uploaded") or not d.get("news"):
            continue
        try:
            t = datetime.fromisoformat(d["news"]["published_at"])
        except Exception:
            continue
        if now - t <= timedelta(hours=hours):
            out.append(d["news"]["title"])
    return out


def same_story(item: NewsItem, titles: list[str], threshold: float = 0.6) -> bool:
    tk = _tokens(item.title)
    return len(tk) >= 3 and any(_sim(tk, _tokens(t)) >= threshold for t in titles)
