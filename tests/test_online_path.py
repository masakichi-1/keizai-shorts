"""ネットワークとLLMをモックして、本番経路（offline=False）を通す。"""
import json
import shutil
from datetime import datetime, timezone

import pytest

from keizai_shorts import llm as llm_mod
from keizai_shorts import pipeline
from keizai_shorts.config import load_settings
from keizai_shorts.models import NewsItem, Reaction
from keizai_shorts.upload import build_metadata


def _news():
    return NewsItem(id="boj1", title="日本銀行、政策金利を0.75%に引き上げ", summary="日本銀行は政策金利を0.75%に引き上げると発表した。",
                    url="https://www.boj.or.jp/x.htm", source_name="日本銀行", region="jp",
                    published_at=datetime.now(timezone.utc).isoformat(), body_text="物価上昇率は2%を上回って推移している。")


def _reactions():
    now = datetime.now(timezone.utc).isoformat()
    texts = ["ついに0.75%か。住宅ローンが心配になってきた", "預金金利が少しでも上がるならありがたい", "円安が落ち着くかどうかが気になるところ",
             "企業の設備投資に影響が出ないといいけど"]
    return [Reaction(id=f"bsky:{i}", platform="bluesky", lang="ja", side="jp", text=t, url=f"https://bsky.app/p/{i}",
                     author=f"u{i}", posted_at=now, fetched_at=now) for i, t in enumerate(texts)]


def _no_network(monkeypatch):
    monkeypatch.setattr(pipeline.gdelt, "fetch_news", lambda *a, **k: [])
    monkeypatch.setattr(pipeline.rx, "hn_front_page_titles", lambda: [])


class FakeLLM:
    def __init__(self, *a, **k):
        pass

    def search_queries(self, news):
        return {"en_query": "BOJ rate hike", "ja_query": "日銀 利上げ"}

    def write_script(self, news, cands, a, b, topic_keys=""):
        return {"usable": True, "hook": "日銀が0.75%へ利上げ", "news_points": ["日本銀行が政策金利を0.75%に引き上げた"],
                "key_figure": {"label": "政策金利", "value": "0.75%"},
                "reactions": [{"id": r.id, "translation_ja": "", "stance": "neutral", "context_ok": True} for r in cands[:3]],
                "summary_line": "日本ではローンへの不安と預金への期待が交錯", "title": "日銀が利上げ 日本の反応", "confidence": 0.9}

    def verify(self, news, script, reactions):
        return {"claims": [{"text": "x", "supported": True}], "translations": [], "confidence": 0.9}

    def qa(self, news, script):
        return {"fit": {"score": 90}, "typos": [], "thumbnail": {"score": 90, "misleading": False}}


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")
def test_online_path_dry_run(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "GeminiLLM", FakeLLM)
    monkeypatch.setattr(pipeline.news_src, "fetch_feeds", lambda feeds: [_news()])
    monkeypatch.setattr(pipeline.news_src, "fetch_body", lambda url: "")
    monkeypatch.setattr(pipeline, "collect_reactions", lambda *a: _reactions())
    _no_network(monkeypatch)
    s = load_settings(mode="dry-run", offline=False, out_dir=tmp_path / "o", ledger_dir=tmp_path / "l",
                      gemini_api_key="x", voicevox_url="http://127.0.0.1:9")
    rec = pipeline.run(s)
    assert rec.status == "rendered", rec.skip_reason
    assert rec.topic == "monetary" and rec.script.category != "金融政策"  # ジャンル名は出さない
    assert rec.news.attention.get("final") is not None
    seen = json.loads((tmp_path / "l" / "seen.json").read_text())
    assert seen["boj1"]["status"] == "rendered"
    # 2回目は同じニュースを使わない
    rec2 = pipeline.run(s)
    assert rec2.status == "skipped"


def test_online_path_skips_when_no_reactions(tmp_path, monkeypatch):
    monkeypatch.setattr(pipeline, "GeminiLLM", FakeLLM)
    monkeypatch.setattr(pipeline.news_src, "fetch_feeds", lambda feeds: [_news()])
    monkeypatch.setattr(pipeline.news_src, "fetch_body", lambda url: "")
    monkeypatch.setattr(pipeline, "collect_reactions", lambda *a: _reactions()[:1])
    _no_network(monkeypatch)
    s = load_settings(mode="private", offline=False, out_dir=tmp_path / "o", ledger_dir=tmp_path / "l", gemini_api_key="x")
    rec = pipeline.run(s)
    assert rec.status == "skipped" and "反応候補が不足" in rec.skip_reason


def test_gemini_call_parses_json(monkeypatch):
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": "```json\n{\"en_query\": \"a\", \"ja_query\": \"b\"}\n```"}]}}]}
    monkeypatch.setattr(llm_mod.requests, "post", lambda *a, **k: R())
    g = llm_mod.GeminiLLM("key", "m")
    assert g.search_queries(_news()) == {"en_query": "a", "ja_query": "b"}


def test_upload_metadata():
    m = build_metadata("t" * 200, "d", ["a"], "private")
    assert len(m["snippet"]["title"]) == 100 and m["status"]["privacyStatus"] == "private"
    assert m["status"]["selfDeclaredMadeForKids"] is False
