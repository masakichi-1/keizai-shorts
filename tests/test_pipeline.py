import json
import shutil
from pathlib import Path

import pytest

from keizai_shorts.config import ROOT, load_settings
from keizai_shorts.models import NewsItem, Reaction
from keizai_shorts.pipeline import build_description, run, to_script

FIXTURE = ROOT / "fixtures" / "sample_run.json"


def _cands():
    fx = json.loads(FIXTURE.read_text())
    return NewsItem(**fx["news"]), [Reaction(**r) for r in fx["reactions"]], fx["script"]


def test_to_script_ignores_unknown_ids_and_out_of_context():
    news, cands, raw = _cands()
    raw = dict(raw, reactions=raw["reactions"] + [{"id": "made-up", "context_ok": True},
                                                   {"id": "sample:ov4", "translation_ja": "x", "context_ok": False}])
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    ids = [r.id for r in sc.reactions]
    assert "made-up" not in ids and "sample:ov4" not in ids
    # 原文は候補のまま
    assert all(r.text == next(c.text for c in cands if c.id == r.id) for r in sc.reactions)


def test_jp_news_drops_partial_overseas():
    news, cands, raw = _cands()
    news.region = "jp"
    raw = dict(raw, reactions=[r for r in raw["reactions"] if r["id"] != "sample:ov2" and r["id"] != "sample:ov3"])
    sc = to_script(raw, cands, news, load_settings(offline=True))
    assert all(r.side == "jp" for r in sc.reactions)


def test_description_lists_every_source():
    news, cands, raw = _cands()
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    d = build_description(news, sc, s.voicevox_credit)
    assert news.url in d and all(r.url in d for r in sc.reactions) and "VOICEVOX" in d
    assert "著作権は投稿者に帰属" in d and "削除・訂正" in d and len(d) < 5000


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg required")
def test_offline_end_to_end(tmp_path: Path):
    s = load_settings(offline=True, mode="dry-run", out_dir=tmp_path / "out", ledger_dir=tmp_path / "ledger",
                      voicevox_url="http://127.0.0.1:9")
    rec = run(s, FIXTURE)
    assert rec.status == "rendered", rec.skip_reason
    assert Path(rec.video_path).stat().st_size > 10_000
    assert all(g.passed for g in rec.gates)
    ids = {r.id for r in rec.script.reactions}
    assert "sample:ov4" not in ids and "sample:jp4" not in ids  # 投資助言の反応は除外
    assert list((tmp_path / "ledger" / "runs").rglob("*.json"))


def test_offline_refuses_upload(tmp_path: Path):
    s = load_settings(offline=True, mode="private", out_dir=tmp_path / "out", ledger_dir=tmp_path / "ledger")
    rec = run(s, FIXTURE)
    assert rec.status == "skipped" and "公開モード" in rec.skip_reason


def test_wrap_keeps_numbers_together():
    from keizai_shorts.config import find_font
    from keizai_shorts.render import Canvas
    c = Canvas(find_font())
    text = "サンプル国の中央銀行が政策金利を0.25%引き上げた"
    for w in range(400, 1100, 20):
        lines = c.wrap(text, 58, w)
        assert "".join(lines) == text
        assert not any(l.endswith("0.") or l.startswith("25%") for l in lines)


def test_missing_japanese_side_makes_overseas_only_video():
    news, cands, raw = _cands()
    raw = dict(raw, reactions=[r for r in raw["reactions"] if r["id"].startswith("sample:ov")],
               summary_line="海外ではローンへの不安と評価が半々")
    sc = to_script(raw, [c for c in cands if c.side == "overseas"], news, load_settings(offline=True))
    assert sc.reactions and all(r.side == "overseas" for r in sc.reactions)
    d = build_description(news, sc, "VOICEVOX:x")
    assert "#海外の反応" in d and "#日本の反応" not in d


def test_flagged_reactions_are_dropped_not_the_whole_video():
    from keizai_shorts.models import Reaction, Script
    from keizai_shorts.pipeline import drop_flagged_reactions

    def r(i, side):
        return Reaction(id=f"{side}{i}", platform="bluesky", lang="en", side=side, text="t", url="u",
                        author="a", posted_at="", fetched_at="")

    rs = [r(i, "overseas") for i in range(4)] + [r(i, "jp") for i in range(3)]
    s = Script(hook="h", news_points=["p"], key_figure=None, reactions=rs, summary_line="s", title="t", confidence=0.9)
    v = {"relevance": [{"id": "overseas0", "about_this_news": True, "personal_opinion": False},
                       {"id": "jp0", "about_this_news": False}] +
                      [{"id": x.id, "about_this_news": True, "personal_opinion": True} for x in rs[1:4] + rs[5:]],
         "translations": [], "claims": [], "confidence": 0.9}
    s2, v2 = drop_flagged_reactions(s, v, 3)
    assert [x.id for x in s2.reactions] == ["overseas1", "overseas2", "overseas3"]  # 日本は2件に減ったので側ごと外す
    from keizai_shorts.gates import gate_llm_verify
    assert gate_llm_verify(v2, 0.75).passed


def test_daily_videos_spread_over_the_day(tmp_path):
    import json
    from datetime import datetime
    from keizai_shorts.slots import JST, status

    runs = tmp_path / "runs" / "2026-12"
    runs.mkdir(parents=True)
    at = lambda h, m=10: datetime(2026, 12, 8, h, m, tzinfo=JST)
    assert status(tmp_path, at(5), 10)["due"] is False  # 時間帯の外
    assert status(tmp_path, at(6), 10) == {"target": 10, "allowed": 1, "done": 0, "tries": 0, "due": True}
    (runs / "2026-12-08T010255-1.json").write_text(json.dumps({"run_id": "2026-12-08T010255", "mode": "dry-run",
                                                                "status": "rendered"}))
    assert status(tmp_path, at(6), 10)["done"] == 0  # 試作は数えない
    (runs / "2026-12-08T061001-1.json").write_text(json.dumps({"run_id": "2026-12-08T061001", "status": "uploaded"}))
    assert status(tmp_path, at(7), 10)["due"] is False  # 均等に配るので、まだ2本目は早い
    assert status(tmp_path, at(8), 10)["due"] is True
    # cron が遅れて夜まで動かなくても、残りを取り戻せる（ただし1日の本数は超えない）
    assert status(tmp_path, at(23), 10)["allowed"] == 10
    for k in range(9):
        rid = f"2026-12-08T23{k:02d}01"
        (runs / f"{rid}-1.json").write_text(json.dumps({"run_id": rid, "status": "uploaded"}))
    assert status(tmp_path, at(23, 50), 10)["due"] is False
    # 失敗が続いた日は試行回数の上限で止まる
    assert status(tmp_path, at(12), 2)["due"] is False


def test_up_to_forty_reactions_split_between_sides():
    news, _, raw = _cands()
    mk = lambda side, i: Reaction(id=f"{side}{i}", platform="bluesky", lang="ja" if side == "jp" else "en",
                                  side=side, text=f"反応 {side} {i} についての意見です", url="u", author="a",
                                  posted_at="", fetched_at="")
    cands = [mk("jp", i) for i in range(26)] + [mk("overseas", i) for i in range(26)]
    raw = dict(raw, reactions=[{"id": c.id, "translation_ja": "訳", "context_ok": True} for c in cands])
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    assert len(sc.reactions) == s.max_reactions_total == 40
    assert sum(r.side == "jp" for r in sc.reactions) == 20


def test_one_sided_summary_drops_the_japan_clause():
    from keizai_shorts.pipeline import one_sided_summary
    ov = [Reaction(id="o", platform="bluesky", lang="en", side="overseas", text="t", url="u", author="a",
                   posted_at="", fetched_at="")]
    line = "日本では突然の発表に驚く声があり、海外では先行きを不安視する声が多い。"
    assert one_sided_summary(line, ov) == "海外では先行きを不安視する声が多い。"
    assert one_sided_summary("海外では歓迎する声が多い。", ov) == "海外では歓迎する声が多い。"
    jp = [Reaction(id="j", platform="bluesky", lang="ja", side="jp", text="t", url="u", author="a",
                   posted_at="", fetched_at="")]
    assert one_sided_summary(line, ov + jp) == line


def test_to_script_skips_bare_id_strings_and_groups_points():
    news, cands, raw = _cands()
    items = [dict(it) for it in raw["reactions"]]
    ov = [it for it in items if it["id"].startswith("sample:ov")]
    if len(ov) >= 3:
        ov[0]["point"], ov[1]["point"], ov[2]["point"] = "費用", "予算権", "費用"
        ov[1]["strong"] = True
    raw = dict(raw, reactions=["sample:ov1"] + items)  # IDだけの文字列が混ざっても落ちない
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    pts = [r.point for r in sc.reactions if r.side == "overseas" and r.point]
    if len(ov) >= 3 and len(pts) >= 3:
        # 同じ論点は続けて並ぶ
        assert pts[:3] == ["費用", "費用", "予算権"]
        assert any(r.strong for r in sc.reactions)


def test_bad_point_label_is_cleared_not_dropped():
    from keizai_shorts.pipeline import drop_flagged_reactions
    news, cands, raw = _cands()
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    r0 = sc.reactions[0]
    r0.point, r0.strong = "関係ない論点", True
    v = {"relevance": [{"id": r0.id, "about_this_news": True, "personal_opinion": True, "point_ok": False}, "junk"]}
    sc2, _ = drop_flagged_reactions(sc, v, s.min_reactions_per_side)
    assert r0.id in [r.id for r in sc2.reactions] and r0.point == "" and not r0.strong


def test_thumb_quotes_must_be_real_reaction_text():
    from keizai_shorts.pipeline import thumb_quotes
    r = Reaction(id="a", platform="bluesky", lang="en", side="overseas", text="This was unexpected",
                 url="u", author="x", posted_at="", fetched_at="", translation_ja="これは予想外だった")
    raw = {"thumb_quotes": ["これは予想外", "円安止まらん", 3, "「これは予想外」"]}
    assert thumb_quotes(raw, [r]) == ["これは予想外"]


def test_unsupported_extras_are_removed_not_the_video():
    from keizai_shorts.gates import gate_llm_verify
    from keizai_shorts.pipeline import remove_unsupported
    news, cands, raw = _cands()
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    sc.impact = "テスラ株への影響が注目されている"
    sc.news_points = ["両社が交渉を打ち切った", "価格面で合意できなかったと伝えられている"]
    bad_r = sc.reactions[0]
    v = {"claims": [{"text": "テスラ株への影響が注目されている", "supported": False},
                    {"text": "価格面で合意できなかったと伝えられている。", "supported": False},
                    {"text": sc.summary_line, "supported": False},
                    {"text": "両社が交渉を打ち切った", "supported": True}],
         "translations": [{"id": bad_r.id, "faithful": False}], "confidence": 0.9}
    sc2, v2 = remove_unsupported(sc, v, 1)
    assert sc2.impact == "" and sc2.news_points == ["両社が交渉を打ち切った"]
    assert "さまざまな意見" in sc2.summary_line
    assert bad_r.id not in [r.id for r in sc2.reactions]
    assert gate_llm_verify(v2, 0.5).passed
    # 見出しが裏付けなしなら直さない
    v3 = {"claims": [{"text": sc.hook, "supported": False}], "translations": [], "confidence": 0.9}
    _, v4 = remove_unsupported(sc, v3, 1)
    assert not gate_llm_verify(v4, 0.5).passed


def test_point_cards_and_point_summaries():
    from keizai_shorts.config import find_font
    from keizai_shorts.render import build_segments
    from keizai_shorts.visuals import name_card
    import tempfile
    news, cands, raw = _cands()
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    assert {p["point"] for p in sc.point_summaries} == {"物価への影響", "住宅ローン"}
    with tempfile.TemporaryDirectory() as d:
        a = name_card(Path(d), "テスト", find_font(""))
        segs = build_segments(news, sc, [a], Path(d), find_font(""), True, "VOICEVOX")
    kinds = [g.kind for g in segs]
    points = [g.narration for g in segs if g.kind == "point"]
    assert points and points[0].startswith("まずは") and all(p.startswith("続いて") for p in points[1:2] if "物価" not in p)
    # 論点ごとの整理がまとめで読まれる
    assert any("住宅ローン：" in g.narration for g in segs if g.kind in ("summary", "news_cont"))
    assert kinds.index("point") < kinds.index("reaction")


def test_merge_seen_keeps_both_runs():
    from keizai_shorts.merge_seen import merge
    a = {"x": {"attempts": 1, "status": "skipped", "updated_at": "2026-12-08T10:00"}, "y": {"attempts": 1}}
    b = {"x": {"attempts": 2, "status": "uploaded", "updated_at": "2026-12-08T11:00"}, "z": {"attempts": 1}}
    m = merge(a, b)
    assert set(m) == {"x", "y", "z"} and m["x"]["status"] == "uploaded" and m["x"]["attempts"] == 2


def test_number_mismatch_drops_only_the_part():
    from keizai_shorts.pipeline import drop_number_mismatches
    news, cands, raw = _cands()
    s = load_settings(offline=True)
    sc = to_script(raw, cands, news, s)
    sc.news_points = sc.news_points + ["市場では0.99%の利上げが確実視されている"]
    r = next(r for r in sc.reactions if r.translation_ja)
    r.translation_ja += " 777"
    sc2 = drop_number_mismatches(sc, news, 1)
    assert all("0.99" not in p for p in sc2.news_points) and r.id not in [x.id for x in sc2.reactions]


def test_long_hook_falls_back_to_thumbnail_lines():
    news, cands, raw = _cands()
    raw = dict(raw, hook="これはとても長すぎる見出しで二十四文字を軽く超えてしまう文章です", thumb_lead="日銀", thumb_text="利上げを決定")
    sc = to_script(raw, cands, news, load_settings(offline=True))
    assert sc.hook == "日銀、利上げを決定"


def test_related_voices_go_last_under_their_own_heading():
    from keizai_shorts.render import point_label
    news, cands, raw = _cands()
    items = [dict(it) for it in raw["reactions"]]
    items[0]["related"] = True
    items[0]["point"] = "エヌビディア株"
    sc = to_script(dict(raw, reactions=items), cands, news, load_settings(offline=True))
    r = next(x for x in sc.reactions if x.id == items[0]["id"])
    assert r.related and r.point == "関連：エヌビディア株"
    same_side = [x for x in sc.reactions if x.side == r.side]
    assert same_side[-1].id == r.id
    assert point_label(r.point) == "関連する声：エヌビディア株" and point_label("住宅ローン") == "論点：住宅ローン"


def test_number_fixes_are_logged_and_headline_rewritten():
    from keizai_shorts.gates import gate_numbers
    from keizai_shorts.pipeline import drop_number_mismatches, fix_number_fields
    news, cands, raw = _cands()
    sc = to_script(raw, cands, news, load_settings(offline=True))
    sc.key_figure = {"label": "政策金利", "value": "8.76%", "change": "+0.25%"}
    sc.hook = "政策金利を9.87%に"
    removed: list[str] = []
    sc = drop_number_mismatches(sc, news, 1, removed)
    assert sc.key_figure is None and any("数字のボード" in x for x in removed)

    class FakeLLM:
        def fix_numbers(self, fields, numbers):
            assert "9.87" in numbers
            return {k: "政策金利を引き上げ" for k in fields}

    sc = fix_number_fields(sc, news, FakeLLM(), removed)
    assert sc.hook == "政策金利を引き上げ" and any("hook を書き直し" in x for x in removed)
    assert gate_numbers(sc, news, sc.reactions).passed
