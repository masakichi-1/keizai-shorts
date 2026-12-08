"""無料で使える反応ソース（Bluesky / Hacker News / はてなブックマーク）。

X（旧Twitter）APIは従量課金、Redditの無料枠は非商用向けのため使わない。
取得した原文は改変せず、URL・取得時刻・投稿者とともに台帳へ保存する。
"""
from __future__ import annotations

import logging
import re
from datetime import datetime, timezone

import requests

from ..models import Reaction
from .news import UA, strip_html

log = logging.getLogger(__name__)
TIMEOUT = 20

URL_RE = re.compile(r"https?://|www\.", re.I)
MENTION_RE = re.compile(r"(^|\s)@[\w.\-]+")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
PHONE_RE = re.compile(r"\d{2,4}-\d{2,4}-\d{3,4}")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean_candidate(text: str, banned: list[str], min_len: int = 12, max_len: int = 260) -> bool:
    """引用候補にしてよいか（個人情報・リンク・暴言・長すぎる投稿を除外）。"""
    t = (text or "").strip()
    if not (min_len <= len(t) <= max_len):
        return False
    if URL_RE.search(t) or MENTION_RE.search(t) or EMAIL_RE.search(t) or PHONE_RE.search(t):
        return False
    low = t.lower()
    return not any(b.lower() in low for b in banned)


class Bluesky:
    """searchPosts は認証が必要。アプリパスワード（無料）で使う。"""

    def __init__(self, handle: str, app_password: str, host: str = "https://bsky.social"):
        self.host = host
        self.jwt = ""
        if handle and app_password:
            r = requests.post(
                f"{host}/xrpc/com.atproto.server.createSession",
                json={"identifier": handle, "password": app_password},
                timeout=TIMEOUT,
            )
            r.raise_for_status()
            self.jwt = r.json()["accessJwt"]

    @property
    def ready(self) -> bool:
        return bool(self.jwt)

    def search(self, query: str, lang: str, since_iso: str, side: str, limit: int = 100) -> list[Reaction]:
        if not self.ready or not query:
            return []
        r = requests.get(
            f"{self.host}/xrpc/app.bsky.feed.searchPosts",
            params={"q": query, "lang": lang, "since": since_iso, "sort": "top", "limit": limit},
            headers={"Authorization": f"Bearer {self.jwt}", "User-Agent": UA},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        out = []
        for p in r.json().get("posts", []):
            rec = p.get("record", {})
            if rec.get("reply"):  # 返信は文脈が切れやすいので除外
                continue
            handle = p.get("author", {}).get("handle", "")
            rkey = p.get("uri", "").rsplit("/", 1)[-1]
            out.append(
                Reaction(
                    id=f"bsky:{rkey}",
                    platform="bluesky",
                    lang=lang,
                    side=side,
                    text=rec.get("text", ""),
                    url=f"https://bsky.app/profile/{handle}/post/{rkey}",
                    author=handle,
                    posted_at=rec.get("createdAt", ""),
                    fetched_at=_now(),
                    engagement=int(p.get("likeCount") or 0) + int(p.get("repostCount") or 0),
                )
            )
        return out


    # ---- 報道機関の公式アカウントの投稿（ニュース取得）と、その投稿への返信・引用（反応） ----

    def _get(self, method: str, **params) -> dict:
        r = requests.get(f"{self.host}/xrpc/{method}", params=params,
                         headers={"Authorization": f"Bearer {self.jwt}", "User-Agent": UA}, timeout=TIMEOUT)
        r.raise_for_status()
        return r.json()

    def author_posts(self, actor: str, limit: int = 50) -> list[dict]:
        """アカウント本人の投稿（リポスト・返信を除く）。"""
        if not self.ready:
            return []
        feed = self._get("app.bsky.feed.getAuthorFeed", actor=actor, limit=limit, filter="posts_no_replies")
        return [it["post"] for it in feed.get("feed", []) if not it.get("reason") and it.get("post")]

    def _to_reaction(self, p: dict) -> Reaction | None:
        rec = p.get("record", {})
        langs = rec.get("langs") or []
        if "ja" in langs:
            lang, side = "ja", "jp"
        elif "en" in langs:
            lang, side = "en", "overseas"
        else:
            return None  # 海外の反応は英語圏のみ（ユーザー決定）
        handle = p.get("author", {}).get("handle", "")
        rkey = p.get("uri", "").rsplit("/", 1)[-1]
        return Reaction(
            id=f"bsky:{rkey}", platform="bluesky", lang=lang, side=side, text=rec.get("text", ""),
            url=f"https://bsky.app/profile/{handle}/post/{rkey}", author=handle,
            posted_at=rec.get("createdAt", ""), fetched_at=_now(),
            engagement=int(p.get("likeCount") or 0) + int(p.get("repostCount") or 0),
        )

    def replies_and_quotes(self, uri: str, limit: int = 100) -> list[Reaction]:
        """ニュース投稿への直接の返信と引用投稿（どちらもそのニュースへの反応）。"""
        if not self.ready or not uri:
            return []
        posts: list[dict] = []
        try:
            th = self._get("app.bsky.feed.getPostThread", uri=uri, depth=2, parentHeight=0)
            for r in (th.get("thread") or {}).get("replies", []) or []:
                if r.get("post"):
                    posts.append(r["post"])
                # 返信への返信も、多くはニュースそのものへの意見（話がずれたものは台本の段階で外す）
                posts += [rr["post"] for rr in r.get("replies", []) or [] if rr.get("post")]
        except Exception as exc:
            log.warning("bluesky thread failed: %s", exc)
        try:
            posts += self._get("app.bsky.feed.getQuotes", uri=uri, limit=limit).get("posts", [])
        except Exception as exc:
            log.warning("bluesky quotes failed: %s", exc)
        out = [r for r in (self._to_reaction(p) for p in posts) if r]
        return sorted(out, key=lambda r: r.engagement, reverse=True)


def hackernews(query: str, since_ts: int, limit: int = 40) -> list[Reaction]:
    if not query:
        return []
    r = requests.get(
        "https://hn.algolia.com/api/v1/search",
        params={"query": query, "tags": "comment", "numericFilters": f"created_at_i>{since_ts}",
                "hitsPerPage": limit},
        headers={"User-Agent": UA},
        timeout=TIMEOUT,
    )
    r.raise_for_status()
    out = []
    for h in r.json().get("hits", []):
        out.append(
            Reaction(
                id=f"hn:{h['objectID']}",
                platform="hackernews",
                lang="en",
                side="overseas",
                text=strip_html(h.get("comment_text", "")),
                url=f"https://news.ycombinator.com/item?id={h['objectID']}",
                author=h.get("author", ""),
                posted_at=h.get("created_at", ""),
                fetched_at=_now(),
            )
        )
    return out


def hatena(article_url: str) -> list[Reaction]:
    """記事URLに付いたはてなブックマークコメント。利用規約を確認してから ENABLE_HATENA=1 にする。"""
    r = requests.get(
        "https://b.hatena.ne.jp/entry/jsonlite/", params={"url": article_url},
        headers={"User-Agent": UA}, timeout=TIMEOUT,
    )
    if r.status_code != 200 or not r.text.strip() or r.text.strip() == "null":
        return []
    data = r.json() or {}
    eid = data.get("eid", "")
    out = []
    for b in data.get("bookmarks", []):
        c = (b.get("comment") or "").strip()
        if not c:
            continue
        user = b.get("user", "")
        out.append(
            Reaction(
                id=f"hatena:{eid}:{user}",
                platform="hatena",
                lang="ja",
                side="jp",
                text=c,
                url=f"https://b.hatena.ne.jp/{user}/",
                author=user,
                posted_at=b.get("timestamp", ""),
                fetched_at=_now(),
            )
        )
    return out


def dedupe(rs: list[Reaction]) -> list[Reaction]:
    seen_ids, seen_text, out = set(), set(), []
    for r in rs:
        key = re.sub(r"\W+", "", r.text.lower())[:60]
        if r.id in seen_ids or key in seen_text:
            continue
        seen_ids.add(r.id)
        seen_text.add(key)
        out.append(r)
    return out


def hn_front_page_titles() -> list[str]:
    """Hacker News のトップページの記事タイトル（話題性の判定にだけ使う）。"""
    r = requests.get("https://hn.algolia.com/api/v1/search", params={"tags": "front_page", "hitsPerPage": 60},
                     headers={"User-Agent": UA}, timeout=TIMEOUT)
    r.raise_for_status()
    return [h.get("title", "") for h in r.json().get("hits", [])]
