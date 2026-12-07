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
    from .sources.news import has_term

    text = f"{item.title} {item.summary}"
    best, best_n = None, 0
    for t in topics:
        n = sum(1 for k in t.get("keywords", []) if has_term(text, k))
        if n > best_n:
            best, best_n = t, n
    return best


ECON_TERMS = ["economy", "economic", "market", "markets", "stocks", "shares", "trade", "tariff", "tariffs",
              "sanction", "sanctions", "oil", "gas", "currency", "inflation", "budget", "investment", "investors",
              "GDP", "bank", "prices", "exports", "imports", "debt", "billion", "trillion",
              "経済", "市場", "株", "貿易", "関税", "制裁", "原油", "通貨", "物価", "投資", "予算", "輸出", "輸入"]


def economic_enough(item: NewsItem) -> bool:
    """世界情勢（選挙・外交など）は、経済への言及があるものだけ使う（選挙結果だけ・事件だけは除く）。"""
    from .sources.news import has_term

    if item.topic != "geopolitics":
        return True
    text = f"{item.title} {item.summary}"
    return any(has_term(text, k) for k in ECON_TERMS)


def by_key(topics: list[dict], key: str | None) -> dict | None:
    return next((t for t in topics if t["key"] == key), None)


def gdelt_queries(topics: list[dict], per_query: int = 4) -> dict[str, str]:
    """ジャンルの検索語を数個ずつまとめて、英語圏・日本語の見出し検索語を作る。

    GDELT は短い間隔で多く呼ぶと 429 で断られるので、1回の実行で叩く数を少なくする（32本→14本）。
    """
    q = {}
    for lang, field in (("english", "gdelt_en"), ("japanese", "gdelt_ja")):
        # GDELT の括弧は OR 専用なので、「(A OR B) (C OR D)」のような AND を含む式はまとめずに単独で投げる
        simple = [t for t in topics if t.get(field) and t[field].strip().count("(") <= 1]
        compound = [t for t in topics if t.get(field) and t[field].strip().count("(") > 1]
        for i in range(0, len(simple), per_query):
            ors = " OR ".join(_inner(t[field]) for t in simple[i:i + per_query])
            q[f"{lang}_{i // per_query}"] = f"({ors}) sourcelang:{lang}"
        for t in compound:
            q[f"{t['key']}_{lang}"] = f"{t[field]} sourcelang:{lang}"
    return q


def _inner(expr: str) -> str:
    e = expr.strip()
    return e[1:-1] if e.startswith("(") and e.endswith(")") else e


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
