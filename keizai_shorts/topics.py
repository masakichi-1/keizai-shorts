"""取り扱うジャンル（config/sources.json の topics）。

ジャンルは、左上の◆ラベル・背景グラフの既定・GDELT の検索語を決める。
選ぶときは直近の回で多かったジャンルほど点数を下げ、偏らないようにする。
"""
from __future__ import annotations

import json
from pathlib import Path

from .models import NewsItem


def classify(item: NewsItem, topics: list[dict]) -> dict | None:
    """見出し＋要約に含まれるキーワードの数が最も多いジャンル。1つも当たらなければ None。"""
    text = f"{item.title} {item.summary}".lower()
    best, best_n = None, 0
    for t in topics:
        n = sum(1 for k in t.get("keywords", []) if k.lower() in text)
        if n > best_n:
            best, best_n = t, n
    return best


def by_key(topics: list[dict], key: str | None) -> dict | None:
    return next((t for t in topics if t["key"] == key), None)


def gdelt_queries(topics: list[dict]) -> dict[str, str]:
    """ジャンルごとに英語圏・日本語の見出し検索語を作る。"""
    q = {}
    for t in topics:
        if t.get("gdelt_en"):
            q[f"{t['key']}_en"] = f"{t['gdelt_en']} sourcelang:english"
        if t.get("gdelt_ja"):
            q[f"{t['key']}_ja"] = f"{t['gdelt_ja']} sourcelang:japanese"
    return q


def recent_topics(ledger_dir: Path, n: int) -> list[str]:
    """直近 n 回の制作済み（rendered/uploaded）のジャンル。新しい順。"""
    files = sorted((ledger_dir / "runs").glob("*/*.json"), reverse=True)
    out = []
    for f in files:
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        if d.get("status") in ("rendered", "uploaded") and d.get("topic"):
            out.append(d["topic"])
            if len(out) >= n:
                break
    return out


def balance_penalty(topic_key: str | None, recent: list[str], per_recent: float) -> float:
    if not topic_key:
        return 0.0
    return per_recent * recent.count(topic_key)
