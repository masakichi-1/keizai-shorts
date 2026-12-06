from keizai_shorts import charts
from keizai_shorts.config import find_font
from keizai_shorts.render import react_layers
from keizai_shorts.visuals import Asset


def test_choose_series_prefers_llm_key_and_region():
    assert charts.choose_series("usd_jpy", "", "jp") == "usd_jpy"
    assert charts.choose_series("made_up", "FOMC statement on the federal funds rate", "overseas") == "us_policy_rate"
    assert charts.choose_series(None, "日銀が政策金利を引き上げ", "jp") == "jp_short_rate"
    assert charts.choose_series(None, "人事のお知らせ", "jp") is None


def test_fred_csv_parse(monkeypatch):
    class R:
        text = "observation_date,UNRATE\n2026-01-01,4.1\n2026-02-01,.\n2026-03-01,4.2\n"
        def raise_for_status(self): pass
    monkeypatch.setattr(charts.requests, "get", lambda *a, **k: R())
    assert charts.fetch_fred("UNRATE") == [("2026-01-01", 4.1), ("2026-03-01", 4.2)]


def test_chart_asset_and_layers(tmp_path):
    pts = [(f"2026-{m:02d}-01", 3 + m * 0.1) for m in range(1, 10)]
    a = charts.chart_asset("us_unemployment", tmp_path, find_font(), points=pts)
    assert a.kind == "chart" and a.license == "Public domain" and "UNRATE" in a.source_url
    gen = Asset(path="g.png", kind="generated", title="g", source_url="", author="", license="CC0")
    photo = Asset(path="p.jpg", kind="photo", title="p", source_url="u", author="x", license="CC0")
    front, rear = react_layers([gen, photo], a, 0)
    assert front is a and rear.path != front.path and rear.kind == "photo"
    front, rear = react_layers([gen, photo], None, 0)
    assert front is photo and rear is gen


def test_country_charts_only_when_the_story_is_about_that_country():
    from keizai_shorts.charts import choose_series
    gambia = "Gambians vote amid high unemployment and a cost-of-living crisis."
    assert choose_series(None, gambia, "overseas") is None
    assert choose_series("us_unemployment", gambia, "overseas") is None
    assert choose_series(None, "US unemployment rises to 4.6%", "overseas") == "us_unemployment"
    assert choose_series(None, "OPEC agrees to extend crude output cuts", "overseas") == "wti"
