from keizai_shorts import gates
from keizai_shorts.config import DISCLAIMER
from keizai_shorts.models import NewsItem, Reaction, Script


def news(region="overseas", body="The policy rate was raised by 25 basis points to 4-1/4 percent. Inflation 3.1 percent."):
    return NewsItem(id="n1", title="t", summary="", url="https://x", source_name="FRB（米連邦準備制度理事会）",
                    region=region, published_at="2026-12-05T00:00:00+00:00", body_text=body)


def rx(i, side="overseas", lang="en", text="Third hike in a row, painful", tr="3回連続の利上げ、つらい"):
    return Reaction(id=f"r{i}", platform="bluesky", lang=lang, side=side, text=text, url="https://bsky.app/x",
                    author="a", posted_at="2026-12-05T00:00:00Z", fetched_at="2026-12-05T01:00:00Z",
                    translation_ja=tr if lang != "ja" else "")


def script(**kw):
    base = dict(hook="利上げ", news_points=["政策金利を0.25%引き上げ4.25%に"], key_figure={"label": "政策金利", "value": "4.25%"},
                reactions=[], summary_line="海外は慎重", title="タイトル", confidence=0.9)
    base.update(kw)
    return Script(**base)


def test_numbers_pass_with_fraction_and_bp():
    assert gates.gate_numbers(script(), news(), [rx(1)]).passed


def test_numbers_fail_when_invented():
    s = script(news_points=["政策金利を0.5%引き上げ"])
    r = gates.gate_numbers(s, news(), [])
    assert not r.passed and "0.5" in r.detail


def test_translation_number_must_be_in_original():
    r = gates.gate_numbers(script(), news(), [rx(1, text="Rates up again", tr="また5%上がった")])
    assert not r.passed


def test_investment_advice_detected():
    assert gates.has_investment_advice("今が買い時です")
    assert gates.has_investment_advice("Buy the dip now")
    assert gates.has_investment_advice("必ず儲かる")
    assert not gates.has_investment_advice("金利が上がると住宅ローンが重くなる")
    assert not gates.gate_no_advice(script(summary_line="おすすめ銘柄はこれ"), [], "").passed


def test_balance_overseas_only_is_allowed():
    rs = [rx(i) for i in range(3)]
    assert gates.gate_balance(news(), rs, 3, "海外では評価と不安が半々").passed
    assert not gates.gate_balance(news(), rs[:2], 3).passed  # 実在の反応が3件未満なら出さない
    # 日本の反応がないのに日本と比べるまとめは不可
    assert not gates.gate_balance(news(), rs, 3, "日本では冷静、海外では歓迎").passed
    rs += [rx(10 + i, side="jp", lang="ja", text="日本の反応です") for i in range(3)]
    assert gates.gate_balance(news(), rs, 3, "日本では冷静、海外では歓迎").passed


def test_balance_jp_news_overseas_optional_but_not_partial():
    jp = [rx(10 + i, side="jp", lang="ja", text="日本の反応です") for i in range(3)]
    assert gates.gate_balance(news("jp"), jp, 3).passed
    assert not gates.gate_balance(news("jp"), jp + [rx(1)], 3).passed
    assert not gates.gate_balance(news("jp"), jp, 3, "海外では様子見").passed


def test_quote_fidelity():
    r = rx(1)
    assert gates.gate_quote_fidelity([r], {"r1": r.text}).passed
    assert not gates.gate_quote_fidelity([r], {"r1": r.text + "!"}).passed


def test_provenance_requires_translation():
    assert not gates.gate_provenance([rx(1, tr="")]).passed


def test_llm_verify_any_problem_fails():
    ok = {"claims": [{"text": "a", "supported": True}], "translations": [], "confidence": 0.9}
    assert gates.gate_llm_verify(ok, 0.75).passed
    assert not gates.gate_llm_verify({**ok, "claims": [{"text": "a", "supported": False}]}, 0.75).passed
    assert not gates.gate_llm_verify({**ok, "investment_advice": True}, 0.75).passed
    assert not gates.gate_llm_verify({**ok, "confidence": 0.5}, 0.75).passed


def test_disclaimer_and_publish_mode():
    assert gates.gate_disclaimer("abc\n" + DISCLAIMER).passed
    assert not gates.gate_disclaimer("abc").passed
    n = news()
    n.source_kind = "sample"
    assert not gates.gate_publish_mode("private", n, False).passed
    assert gates.gate_publish_mode("dry-run", n, True).passed


def test_filter_candidates_drops_links_mentions_advice_abuse():
    cands = [
        rx(1, text="Good decision by the central bank today"),
        rx(2, text="see https://spam.example for more"),
        rx(3, text="@someone you are wrong about rates"),
        rx(4, text="buy the dip everyone, rates are peaking"),
        rx(5, text="短い"),
    ]
    out = gates.filter_candidates(cands, ["死ね"])
    assert [r.id for r in out] == ["r1"]


def test_month_names_count_as_numbers_in_translations():
    from keizai_shorts.gates import _source_numbers
    assert "12" in _source_numbers("expected to keep rates at 0% in Dec")


def test_llm_verify_rejects_off_topic_reactions():
    from keizai_shorts.gates import gate_llm_verify
    v = {"claims": [], "translations": [], "confidence": 0.9,
         "relevance": [{"id": "bsky:1", "about_this_news": False, "note": "スイス中銀の話"}]}
    assert not gate_llm_verify(v, 0.75).passed


def test_llm_verify_rejects_reposted_news_as_reactions():
    from keizai_shorts.gates import gate_llm_verify
    v = {"claims": [], "translations": [], "confidence": 0.9,
         "relevance": [{"id": "bsky:1", "about_this_news": True, "personal_opinion": False, "note": "見出しの転載"}]}
    assert not gate_llm_verify(v, 0.75).passed


def test_per_day_one_is_not_a_number_claim():
    from keizai_shorts.gates import numbers_in
    assert numbers_in("1日23時間の取引") == {"23"}
    assert numbers_in("12月1日に発表") == {"12", "1"}


def test_million_and_billion_match_oku_and_cho():
    from keizai_shorts.gates import _source_numbers
    src = _source_numbers("Officials plan to tap $300M TikTok settlement; Nvidia invests $5 billion; debt hits $1.2 trillion")
    assert {"3", "50", "1.2"} <= src


def test_rumor_gate_reads_only_headline_and_summary():
    from keizai_shorts.gates import gate_rumor
    from keizai_shorts.models import Script
    n = news()
    n.source_kind, n.title, n.summary = "press", "Tesla and SpaceX end merger talks", "The companies said on Monday"
    n.body_text = "Analysts said shares could fall and the deal may return."
    s = Script(hook="テスラとスペースXが合併交渉を打ち切り", news_points=["両社が発表した"], key_figure=None,
               reactions=[], summary_line="海外では驚きの声", title="t", confidence=0.9)
    assert gate_rumor(n, s).passed


def test_rumor_gate_ignores_could_and_plans():
    from keizai_shorts.gates import gate_rumor
    from keizai_shorts.models import Script
    n = news()
    n.source_kind, n.title, n.summary = "press", "It's called '23/5'", "The change could reshape trading and exchanges plan to extend hours"
    s = Script(hook="米国株の23時間取引", news_points=["取引時間が延びる"], key_figure=None,
               reactions=[], summary_line="海外では賛否", title="t", confidence=0.9)
    assert gate_rumor(n, s).passed
    n.summary = "The company is in talks to buy a rival, people familiar with the matter said"
    assert not gate_rumor(n, s).passed
