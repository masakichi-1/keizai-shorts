"""ジャンル分け・注目度順・影響の一言のゲート。"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from keizai_shorts import attention, gates, llm, topics
from keizai_shorts.models import NewsItem, Reaction, Script
from keizai_shorts.sources import gdelt
from keizai_shorts.sources import news as ns

CFG = json.loads((Path(__file__).parent.parent / "config" / "sources.json").read_text())
TOPICS = CFG["topics"]
NOW = datetime(2026, 12, 6, 12, tzinfo=timezone.utc)


def _n(id, title, summary="", hours=1, kind="press", src="a"):
    return NewsItem(id=id, title=title, summary=summary, url=f"https://x/{id}", source_name=src, region="overseas",
                    published_at=(NOW - timedelta(hours=hours)).isoformat(), source_kind=kind)


def test_sixteen_genres_with_labels_that_fit():
    keys = [t["key"] for t in TOPICS]
    assert len(keys) == 16 and len(set(keys)) == 16
    assert all(len(t["label"]) <= 8 for t in TOPICS)
    from keizai_shorts.charts import SERIES
    assert all(t["chart"] in SERIES for t in TOPICS if t["chart"])


def test_classify():
    assert topics.classify(_n("1", "Oil prices jump as OPEC extends cuts"), TOPICS)["key"] == "energy"
    assert topics.classify(_n("2", "新NISAの非課税枠、拡充へ"), TOPICS)["key"] == "fiscal"
    assert topics.classify(_n("3", "Pfizer wins FDA approval for obesity drug"), TOPICS)["key"] == "healthcare"
    assert topics.classify(_n("4", "Weather is nice today"), TOPICS) is None


def test_gdelt_queries_cover_all_genres_in_english_and_japanese():
    q = topics.gdelt_queries(TOPICS)
    assert len(q) <= 16  # 1回の実行で叩く数を少なく（429対策）
    assert all(v.endswith(("sourcelang:english", "sourcelang:japanese")) for v in q.values())
    joined = " ".join(q.values())
    for t in TOPICS:  # 全ジャンルの語がどこかに入っている
        assert t["gdelt_en"].strip("()").split(" OR ")[0] in joined


def test_ranked_by_attention_not_keywords():
    many = _n("hot", "Chipmaker shares soar after record AI demand", "9媒体が報道: a、b")
    few = _n("cold", "Central bank interest rate FOMC CPI inflation statement", "2媒体が報道: a、b")
    ranked = ns.pick_candidates([few, many], set(), CFG["priority_keywords"], [], 36, NOW)
    assert [n.id for n in ranked] == ["hot", "cold"]
    assert ranked[0].attention["outlets"] == 9


def test_hn_trend_and_cross_source_boost():
    a = _n("a", "Anthropic files for IPO", "2媒体が報道: x、y", src="x.com ほか1媒体（GDELT経由）")
    b = _n("b", "Tariff talks resume", "2媒体が報道: x、y", src="y.com ほか1媒体（GDELT経由）")
    ranked = ns.pick_candidates([b, a], set(), CFG["priority_keywords"], [], 36, NOW,
                                trending_titles=["Anthropic files for IPO at $X valuation"])
    assert ranked[0].id == "a"


def test_same_story_not_repeated():
    item = _n("x", "Nvidia CEO Jensen Huang unveils new AI chip roadmap", "3媒体が報道: a")
    assert ns.pick_candidates([item], set(), CFG["priority_keywords"], [], 36, NOW,
                              used_titles=["Jensen Huang unveils Nvidia AI chip roadmap"]) == []


def test_balance_penalty_is_small_tiebreaker():
    assert topics.balance_penalty("energy", ["energy", "energy", "fx"], 0.5) == 1.0
    assert topics.balance_penalty("", ["energy"], 0.5) == 0


def test_engagement_uses_likes():
    r = Reaction(id="1", platform="bluesky", lang="en", side="overseas", text="t", url="u", author="a",
                 posted_at="", fetched_at="", engagement=200)
    assert attention.engagement([r])["likes"] > attention.engagement([])["likes"]


def _script(impact):
    return Script(hook="h", news_points=["p"], key_figure=None, reactions=[], summary_line="s", title="t",
                  confidence=0.9, impact=impact)


def test_impact_gate():
    assert gates.gate_impact(_script("")).passed
    assert gates.gate_impact(_script("円相場への影響に注目が集まっている")).passed
    assert not gates.gate_impact(_script("株価は上がる")).passed
    assert not gates.gate_impact(_script("円安が進むのは確実との見方")).passed


def test_rumor_gate():
    n = _n("r", "Company said to weigh sale, sources say", kind="press")
    n.body_text = "a: Company weighing sale, sources say"
    s = Script(hook="売却を検討", news_points=["売却を検討している"], key_figure=None, reactions=[],
               summary_line="s", title="t", confidence=0.9)
    assert not gates.gate_rumor(n, s).passed
    s.news_points = ["売却を検討していると報じられている"]
    assert gates.gate_rumor(n, s).passed


def test_gdelt_cluster_requires_two_outlets():
    arts = [
        {"title": "Oil prices surge as OPEC extends output cuts", "domain": "a.com", "url": "1", "seendate": "20261206T100000Z"},
        {"title": "OPEC extends output cuts, oil prices surge", "domain": "b.com", "url": "2", "seendate": "20261206T100000Z"},
        {"title": "Local bakery wins award for croissants", "domain": "c.com", "url": "3", "seendate": "20261206T100000Z"},
    ]
    out = gdelt.to_news(gdelt.cluster(arts), 2)
    assert len(out) == 1 and out[0].source_kind == "press" and "2媒体" in out[0].summary


def test_script_prompt_formats():
    txt = llm.SCRIPT_PROMPT.format(n_over=1, n_jp=1, region="海外", source_name="x", source_text="x",
                                   reactions="x", topic_keys="energy, fx")
    assert '"impact"' in txt and "energy, fx" in txt


def test_gdelt_retries_on_429(monkeypatch):
    import requests
    calls = []

    class R:
        status_code = 429

    def fake(q, maxrecords=150):
        calls.append(q)
        if len(calls) < 2:
            raise requests.HTTPError(response=R())
        return [{"title": "x"}]

    monkeypatch.setattr(gdelt, "fetch", fake)
    monkeypatch.setattr(gdelt.time, "sleep", lambda s: None)
    assert gdelt._fetch_retry("q", 1) == [{"title": "x"}] and len(calls) == 2


def test_reaction_search_falls_back_to_broader_queries(monkeypatch):
    from keizai_shorts import pipeline
    from keizai_shorts.config import load_settings

    def mk(i, side, lang):
        return Reaction(id=f"{side}{i}", platform="bluesky", lang=lang, side=side, text=f"{side} opinion number {i} about this",
                        url="u", author="a", posted_at="", fetched_at="")

    class B:
        ready = True
        def search(self, q, lang, since, side):
            return [mk(i, side, lang) for i in range(10)] if q in ("Nvidia", "半導体") else []

    s = load_settings(mode="dry-run", offline=False, enable_hackernews=False)
    q = {"en_query": "Nvidia Blackwell delay", "ja_query": "エヌビディア 遅延", "en_more": ["Nvidia"], "ja_more": ["半導体"]}
    got = pipeline.collect_reactions(_n("n", "t"), q, s, B())
    assert sum(r.side == "overseas" for r in got) == 10 and sum(r.side == "jp" for r in got) == 10


def test_ascii_keywords_match_whole_words_only():
    assert topics.classify(_n("s", "Garth Brooks said he will tour again"), TOPICS) is None
    assert topics.classify(_n("a", "AI chip demand lifts shares"), TOPICS)["key"] == "tech"


def test_gemini_falls_back_to_lite_model(monkeypatch):
    calls = []

    class R:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text

        def raise_for_status(self):
            pass

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}

    def post(url, **k):
        calls.append(url)
        return R(429, "You exceeded your current quota") if "3.6" in url else R(200)

    monkeypatch.setattr(llm.requests, "post", post)
    g = llm.GeminiLLM("k", "gemini-3.6-flash")
    assert g._call("x", g.model) == {"ok": True}
    assert g._call("x", g.model) == {"ok": True}
    assert sum("3.6" in u for u in calls) == 1  # 上限に達したモデルは2回目から飛ばす


WIKI = """{{Current events|year=2026|month=12|day=6|content=
<!-- All news items below this line -->
'''Business and economy'''
*[[Nvidia]]
**Nvidia announces a [[United States dollar|US$]]5 billion investment in [[Japan]]ese chip plants. [https://www.reuters.com/x (Reuters)] [https://apnews.com/y (AP)]
*[[OPEC]] agrees to extend oil output cuts through March. [https://www.bbc.com/z (BBC News)]
'''Arts and culture'''
*Singer wins award at a festival held in the city tonight. [https://example.com/a (Variety)]
}}"""


def test_wikipedia_current_events_parse():
    from datetime import date
    from keizai_shorts.sources import wikinews
    items = wikinews.parse(WIKI, date(2026, 12, 6))
    assert len(items) == 2  # Sports の分類は取り込まない
    nv = items[0]
    assert nv.title.startswith("Nvidia announces a US$5 billion investment in Japanese chip plants")
    assert nv.region == "jp" and nv.url == "https://www.reuters.com/x" and "2媒体" in nv.summary
    assert "Wikipedia Current events" in nv.source_name and "Portal:Current_events/2026_December_6" in nv.body_text
    assert topics.classify(items[1], TOPICS)["key"] == "energy"
    from keizai_shorts import gates
    cfg = {"news_feeds": [], "wikipedia_current_events": {"enabled": True}}
    assert gates.gate_sources(nv, [], cfg).passed


def test_gemini_retries_broken_json(monkeypatch):
    outs = iter(['{"a": 1 "b": 2}', '{"a": 1}'])

    class R:
        status_code = 200
        text = ""

        def raise_for_status(self):
            pass

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": next(outs)}]}}]}

    monkeypatch.setattr(llm.requests, "post", lambda url, **k: R())
    assert llm.GeminiLLM("k", "m")._call("x", "m") == {"a": 1}


def test_wikipedia_title_keeps_abbreviations():
    from keizai_shorts.sources.wikinews import SENT_END
    assert SENT_END.split("The U.S. imposes new tariffs on steel. Markets fall.")[0] == \
        "The U.S. imposes new tariffs on steel."


def test_geopolitics_needs_economic_angle():
    def item(t):
        return NewsItem(id="x", title=t, summary="", url="u", source_name="s", region="overseas",
                        published_at="2026-12-07T00:00:00+00:00", source_kind="press", topic="geopolitics")
    assert not topics.economic_enough(item("Republican Turkish Party wins the election in Northern Cyprus"))
    assert topics.economic_enough(item("Election result sends Turkish markets lower"))


def test_bluesky_news_post_becomes_news_item():
    from datetime import datetime, timezone
    from keizai_shorts.sources import bsky_news
    now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    post = {"uri": "at://did:plc:x/app.bsky.feed.post/abc", "author": {"handle": "reuters.com", "displayName": "Reuters"},
            "record": {"text": "Oil jumps after OPEC+ cut", "createdAt": "2026-12-07T09:00:00Z", "langs": ["en"]},
            "embed": {"$type": "app.bsky.embed.external#view",
                      "external": {"uri": "https://www.reuters.com/oil", "title": "Oil prices jump after OPEC+ agrees deeper cuts",
                                   "description": "Brent rose 3%"}},
            "likeCount": 100, "repostCount": 20, "replyCount": 30, "quoteCount": 5}
    it = bsky_news.to_item(post, "overseas", now, 24)
    assert it.title.startswith("Oil prices jump") and it.url == "https://www.reuters.com/oil"
    assert it.social_uri.endswith("/abc") and it.social_count == 155 and it.source_kind == "press"
    old = {**post, "record": {**post["record"], "createdAt": "2026-12-05T09:00:00Z"}}
    assert bsky_news.to_item(old, "overseas", now, 24) is None
    nolink = {**post, "embed": None}
    assert bsky_news.to_item(nolink, "overseas", now, 24) is None


def test_replies_and_quotes_are_reactions(monkeypatch):
    from keizai_shorts.sources import reactions as rx
    b = rx.Bluesky("", "")
    b.jwt = "t"

    def fake(method, **p):
        mk = lambda k, langs, txt: {"uri": f"at://d/app.bsky.feed.post/{k}", "author": {"handle": "a.bsky.social"},
                                     "record": {"text": txt, "langs": langs, "createdAt": "2026-12-07T10:00:00Z"},
                                     "likeCount": 3}
        if method == "app.bsky.feed.getPostThread":
            return {"thread": {"replies": [{"post": mk("r1", ["en"], "This will hurt drivers")},
                                           {"post": mk("r2", ["ko"], "korean")}]}}
        return {"posts": [mk("q1", ["ja"], "ガソリン代が上がりそう")]}
    monkeypatch.setattr(b, "_get", fake)
    rs = b.replies_and_quotes("at://x")
    assert sorted((r.id, r.side) for r in rs) == [("bsky:q1", "jp"), ("bsky:r1", "overseas")]


def test_same_event_from_many_outlets_is_one_candidate():
    now = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
    mk = lambda i, t: NewsItem(id=f"n{i}", title=t, summary="", url="u", source_name=f"s{i}", region="overseas",
                               published_at="2026-12-07T10:00:00+00:00", source_kind="press", topic="corporate")
    items = [mk(1, "SpaceX, Tesla Stop Merger Talks"), mk(2, "Tesla and SpaceX Abandon Merger Talks"),
             mk(3, "SpaceX and Tesla terminate merger talks"), mk(4, "Oil prices jump after OPEC+ agrees deeper cuts")]
    got = ns.pick_candidates(items, set(), [], [], 36, now=now)
    titles = [it.title for it in got]
    assert len(got) == 2 and any("Oil" in t for t in titles)


def test_gemini_waits_and_retries_when_every_model_is_busy(monkeypatch):
    calls = []

    class R:
        def __init__(self, code, text):
            self.status_code, self.text = code, text

        def raise_for_status(self):
            pass

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}]}

    def post(url, **k):
        calls.append(url)
        return R(503, "overloaded") if len(calls) <= 6 else R(200, "")
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    g = llm.GeminiLLM("k", "a", fallbacks=("b",))
    assert g._call("x", "a") == {"ok": 1}


def test_same_story_with_different_wording():
    # 12/8: 同じ合併中止のニュースが媒体違いの見出しで2本アップロードされた
    used = ["Tesla, SpaceX suddenly end mega-merger talks over valuation deadlock"]
    for t in ["VIEW Tesla, SpaceX slam brakes on merger talks; Elon Musk's AI plans dented",
              "Tesla and SpaceX call off a merger — at least for now",
              "Tesla and SpaceX End Merger Talks After Reaching Impasse"]:
        assert ns.pick_candidates([_n("x", t, "3媒体が報道: a")], set(), CFG["priority_keywords"], [], 36, NOW,
                                  used_titles=used) == []


def test_different_events_are_not_merged():
    assert not attention.same_event("Tesla, SpaceX end merger talks", "Tesla shares jump after record deliveries")
    assert not attention.same_event("Fed holds interest rates steady, signals cuts later this year",
                                    "ECB holds interest rates steady as inflation cools")
