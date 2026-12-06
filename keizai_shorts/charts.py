"""ニュースに関連する実データのグラフを自前で描く（0円・APIキー不要）。

データは FRED（セントルイス連銀）の CSV ダウンロードから取る。米政府機関（FRB・BLS・BEA・財務省）が
元データの系列はパブリックドメイン。日本などの系列は OECD 由来で CC BY 4.0（出典表示が必要）。
グラフは自作の描画なので、表示するのは「数値と出典」だけになる。
"""
from __future__ import annotations

import csv
import io
import logging
import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import requests
from PIL import Image, ImageDraw, ImageFont

from .sources.news import UA
from .visuals import Asset

log = logging.getLogger(__name__)
FRED_CSV = "https://fred.stlouisfed.org/graph/fredgraph.csv"


@dataclass(frozen=True)
class Series:
    fred_id: str
    title: str
    unit: str
    origin: str  # 元データの提供者
    license: str


# LLM はこのキーの中から選ぶ（自由に系列IDを作らせない）
SERIES = {
    "us_policy_rate": Series("DFEDTARU", "米政策金利（FF金利誘導目標の上限）", "%", "FRB", "Public domain"),
    "us_cpi": Series("CPIAUCSL", "米消費者物価指数", "指数", "BLS", "Public domain"),
    "us_unemployment": Series("UNRATE", "米失業率", "%", "BLS", "Public domain"),
    "us_payrolls": Series("PAYEMS", "米非農業部門雇用者数", "千人", "BLS", "Public domain"),
    "us_10y": Series("DGS10", "米10年国債利回り", "%", "FRB", "Public domain"),
    "usd_jpy": Series("DEXJPUS", "ドル円相場", "円", "FRB", "Public domain"),
    "us_gdp": Series("GDPC1", "米実質GDP", "10億ドル", "BEA", "Public domain"),
    "ecb_deposit_rate": Series("ECBDFR", "ECB預金ファシリティ金利", "%", "ECB", "Public domain"),
    "jp_cpi": Series("JPNCPIALLMINMEI", "日本の消費者物価指数", "指数", "OECD", "CC BY 4.0"),
    "jp_10y": Series("IRLTLT01JPM156N", "日本の10年国債利回り", "%", "OECD", "CC BY 4.0"),
    "jp_unemployment": Series("LRUN64TTJPM156S", "日本の失業率", "%", "OECD", "CC BY 4.0"),
    "jp_short_rate": Series("IRSTCI01JPM156N", "日本の短期金利（コールレート）", "%", "OECD", "CC BY 4.0"),
    # 追加ジャンル用（いずれも米政府機関が元データのパブリックドメイン系列）
    "wti": Series("DCOILWTICO", "WTI原油価格", "ドル/バレル", "EIA", "Public domain"),
    "us_natgas": Series("DHHNGSP", "米天然ガス価格（ヘンリーハブ）", "ドル/MMBtu", "EIA", "Public domain"),
    "us_housing_starts": Series("HOUST", "米住宅着工件数（年率）", "千戸", "Census", "Public domain"),
    "us_trade_balance": Series("BOPGSTB", "米国の貿易収支（財・サービス）", "百万ドル", "Census/BEA", "Public domain"),
    "us_wages": Series("CES0500000003", "米平均時給", "ドル", "BLS", "Public domain"),
    "us_federal_debt": Series("GFDEBTN", "米連邦政府債務残高", "百万ドル", "財務省", "Public domain"),
}

KEYWORDS = [  # LLM が選ばなかったときの予備
    (("FOMC", "federal funds", "政策金利", "利上げ", "利下げ"), "us_policy_rate"),
    (("CPI", "consumer price", "物価"), "us_cpi"),
    (("unemployment", "失業"), "us_unemployment"),
    (("payroll", "employment situation", "雇用統計"), "us_payrolls"),
    (("yen", "円安", "円高", "為替"), "usd_jpy"),
    (("ECB", "deposit facility"), "ecb_deposit_rate"),
    (("日本銀行", "日銀", "国債"), "jp_10y"),
    (("crude", "原油", "WTI", "OPEC"), "wti"),
    (("natural gas", "天然ガス", "LNG"), "us_natgas"),
    (("housing starts", "住宅着工", "home building"), "us_housing_starts"),
    (("trade deficit", "trade balance", "貿易収支", "貿易赤字"), "us_trade_balance"),
    (("wage", "賃金", "時給"), "us_wages"),
    (("debt ceiling", "federal debt", "債務上限", "政府債務"), "us_federal_debt"),
]


# 国・地域のデータ。ニュースの本文にその国の話が出てこないときは使わない（ガンビアの選挙に米失業率、を防ぐ）
GLOBAL = {"wti", "us_natgas", "usd_jpy"}  # 世界の市場の値なので国を問わない
US_RE = re.compile(r"\b(U\.S\.|US|USA|United States|America|American|Fed|Federal Reserve|FOMC|Wall Street|Treasury|Washington)\b|米国|アメリカ|米連邦|FRB")
JP_RE = re.compile(r"\b(Japan|Japanese|Bank of Japan|BOJ|Tokyo)\b|日本|日銀|国内")
EU_RE = re.compile(r"\b(ECB|euro ?zone|European Central Bank)\b|欧州中銀|ユーロ圏")


def fits_region(key: str, text: str) -> bool:
    if key in GLOBAL:
        return True
    if key.startswith("us_"):
        return bool(US_RE.search(text))
    if key.startswith("jp_"):
        return bool(JP_RE.search(text))
    if key.startswith("ecb_"):
        return bool(EU_RE.search(text))
    return True


def choose_series(key: str | None, text: str, region: str) -> str | None:
    if key in SERIES and fits_region(key, text):
        return key
    low = text.lower()
    for words, k in KEYWORDS:
        if any(w.lower() in low for w in words):
            if region == "jp" and k == "us_policy_rate":
                k = "jp_short_rate"
            elif region == "jp" and k == "us_cpi":
                k = "jp_cpi"
            if fits_region(k, text):
                return k
    return None


def fetch_fred(fred_id: str, years: int = 5) -> list[tuple[str, float]]:
    start = (date.today() - timedelta(days=365 * years)).isoformat()
    r = requests.get(FRED_CSV, params={"id": fred_id, "cosd": start}, headers={"User-Agent": UA}, timeout=30)
    r.raise_for_status()
    rows = list(csv.reader(io.StringIO(r.text)))
    out = []
    for row in rows[1:]:
        if len(row) >= 2 and row[1] not in (".", ""):
            try:
                out.append((row[0], float(row[1])))
            except ValueError:
                continue
    return out


def render_chart(points: list[tuple[str, float]], s: Series, font_path: str, path: Path,
                 dark: bool = True) -> Path:
    """1600x900 の折れ線グラフ。最新値を大きく示す。"""
    W, H = 1600, 900
    bg, fg, grid, line = ((14, 22, 36), (235, 238, 245), (50, 62, 84), (255, 196, 40)) if dark else \
        ((248, 248, 252), (20, 24, 32), (210, 214, 224), (220, 40, 60))
    img = Image.new("RGB", (W, H), bg)
    d = ImageDraw.Draw(img)
    f_t, f_s, f_v = (ImageFont.truetype(font_path, n) for n in (52, 30, 72))
    d.text((70, 40), s.title, font=f_t, fill=fg)
    vals = [v for _, v in points]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.12 or 1
    lo, hi = lo - pad, hi + pad
    x0, y0, x1, y1 = 140, 150, W - 260, H - 120
    for k in range(5):
        y = y1 - (y1 - y0) * k / 4
        v = lo + (hi - lo) * k / 4
        d.line([x0, y, x1, y], fill=grid, width=2)
        d.text((40, y - 18), f"{v:,.1f}" if abs(v) < 1000 else f"{v:,.0f}", font=f_s, fill=fg)
    n = len(points)
    xy = [(x0 + (x1 - x0) * i / max(1, n - 1), y1 - (y1 - y0) * (v - lo) / (hi - lo)) for i, (_, v) in enumerate(points)]
    d.line(xy, fill=line, width=7, joint="curve")
    lx, ly = xy[-1]
    d.ellipse([lx - 12, ly - 12, lx + 12, ly + 12], fill=line)
    last = f"{vals[-1]:,.2f}".rstrip("0").rstrip(".") + (s.unit if s.unit in ("%", "円") else "")
    d.text((lx + 24, ly - 44), last, font=f_v, fill=line)
    for i in (0, n // 2, n - 1):
        d.text((xy[i][0] - 60, y1 + 20), points[i][0][:7], font=f_s, fill=fg)
    src = f"出典: FRED（{s.origin}）/ 系列 {s.fred_id}" if s.fred_id != "SAMPLE" else f"出典: {s.origin}"
    d.text((70, H - 56), src, font=f_s, fill=(150, 160, 180) if dark else fg)
    img.save(path)
    return path


def chart_asset(key: str, workdir: Path, font_path: str, points: list[tuple[str, float]] | None = None) -> Asset | None:
    s = SERIES[key]
    try:
        pts = points if points is not None else fetch_fred(s.fred_id)
    except Exception as exc:
        log.warning("FRED fetch failed %s: %s", s.fred_id, exc)
        return None
    if len(pts) < 5:
        return None
    path = render_chart(pts, s, font_path, workdir / f"chart_{s.fred_id}.png")
    return Asset(path=str(path), kind="chart", title=s.title,
                 source_url=f"https://fred.stlouisfed.org/series/{s.fred_id}",
                 author=f"{s.origin}（FRED経由）", license=s.license)
