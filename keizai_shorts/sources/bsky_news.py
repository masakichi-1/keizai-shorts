"""報道機関の Bluesky 公式アカウントから、その日のニュースを集める。

- 見出し・リンク先（記事）・投稿時刻・反応数（いいね・リポスト・返信・引用）が取れる。
- 反応数がそのまま「注目度」になり、返信・引用はそのニュースへの反応として使える。
- GDELT が混雑で使えない日でも、Actions から安定して取れる取得元。
"""
from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta, timezone

from ..models import NewsItem

log = logging.getLogger(__name__)


def _count(p: dict) -> int:
    return sum(int(p.get(k) or 0) for k in ("likeCount", "repostCount", "replyCount", "quoteCount"))


def to_item(p: dict, region: str, now: datetime, max_age_hours: int) -> NewsItem | None:
    rec = p.get("record", {})
    if rec.get("reply"):
        return None
    ext = ((p.get("embed") or {}).get("external")
           or ((p.get("embed") or {}).get("media") or {}).get("external")
           or ((rec.get("embed") or {}).get("external")) or {})
    url = ext.get("uri", "")
    if not url.startswith("http"):
        return None  # 記事リンクのない投稿（宣伝・告知など）は使わない
    created = rec.get("createdAt", "")
    try:
        t = datetime.fromisoformat(created.replace("Z", "+00:00"))
    except ValueError:
        return None
    if now - t > timedelta(hours=max_age_hours):
        return None
    text = (rec.get("text") or "").strip()
    title = (ext.get("title") or text.split("\n")[0]).strip()[:160]
    if len(title) < 15:
        return None
    author = p.get("author", {})
    name = author.get("displayName") or author.get("handle", "")
    n = _count(p)
    desc = (ext.get("description") or "").strip()
    return NewsItem(
        id="bn-" + hashlib.sha1(url.encode()).hexdigest()[:10],
        title=title,
        summary=(desc or text)[:300],
        url=url,
        source_name=f"{name}（Bluesky公式アカウント）",
        region=region,
        published_at=t.astimezone(timezone.utc).isoformat(),
        source_kind="press",
        body_text="\n".join(x for x in (title, desc, text, f"出典: {name} {url}") if x),
        social_uri=p.get("uri", ""),
        social_count=n,
    )


def fetch_news(bsky, accounts: list[dict], max_age_hours: int = 24, now: datetime | None = None) -> list[NewsItem]:
    now = now or datetime.now(timezone.utc)
    if not (bsky and bsky.ready):
        return []
    items: list[NewsItem] = []
    for a in accounts:
        try:
            posts = bsky.author_posts(a["handle"])
        except Exception as exc:  # アカウント名の変更などで1つ落ちても続ける
            log.warning("bluesky news %s failed: %s", a["handle"], exc)
            continue
        got = [it for it in (to_item(p, a.get("region", "overseas"), now, max_age_hours) for p in posts) if it]
        log.info("bluesky news %s: %d items", a["handle"], len(got))
        items += got
    # 同じ記事を複数アカウントが出したら、反応が多い方だけ残す
    best: dict[str, NewsItem] = {}
    for it in items:
        if it.id not in best or it.social_count > best[it.id].social_count:
            best[it.id] = it
    return list(best.values())
