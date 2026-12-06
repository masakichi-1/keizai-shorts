from datetime import datetime, timezone

from keizai_shorts.sources import news as ns

RSS = """<?xml version="1.0"?><rss version="2.0"><channel>
<item><title>Federal Reserve issues FOMC statement</title><link>https://www.federalreserve.gov/a.htm</link>
<description>&lt;p&gt;The Committee decided to lower the interest rate&lt;/p&gt;</description>
<pubDate>Wed, 10 Dec 2026 19:00:00 GMT</pubDate></item>
<item><title>Job opening: economist</title><link>https://www.federalreserve.gov/b.htm</link>
<pubDate>Wed, 10 Dec 2026 18:00:00 GMT</pubDate></item>
</channel></rss>"""

RDF = """<?xml version="1.0"?><rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
 xmlns="http://purl.org/rss/1.0/" xmlns:dc="http://purl.org/dc/elements/1.1/">
<item><title>金融政策決定会合の結果</title><link>https://www.boj.or.jp/x.htm</link><dc:date>2026-12-10T12:00:00+09:00</dc:date></item>
</rdf:RDF>"""

FEED = {"name": "FRB", "region": "overseas", "kind": "official"}


def test_parse_rss2_and_pick():
    items = ns.parse_feed(RSS, FEED)
    assert len(items) == 2 and items[0].summary == "The Committee decided to lower the interest rate"
    now = datetime(2026, 12, 11, tzinfo=timezone.utc)
    picked = ns.pick_candidates(items, set(), ["interest rate", "FOMC"], ["job opening"], 36, now)
    assert [p.title for p in picked] == ["Federal Reserve issues FOMC statement"]
    assert ns.pick_candidates(items, {items[0].id}, ["FOMC"], [], 36, now) == []


def test_parse_rdf():
    items = ns.parse_feed(RDF, {"name": "日銀", "region": "jp"})
    assert items[0].title == "金融政策決定会合の結果"
    assert items[0].published_at.startswith("2026-12-10T12:00:00+09:00")


def test_strip_html():
    assert ns.strip_html("<p>a&amp;b</p><script>x</script>") == "a&b"
