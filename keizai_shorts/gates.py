"""人間レビューの代わりに置く自動安全ゲート。

1つでも落ちたら、その回は動画を作らず（またはアップロードせず）スキップする。
「迷ったら出さない」を原則にしている。
"""
from __future__ import annotations

import re
import unicodedata

from .config import DISCLAIMER
from .models import GateResult, NewsItem, Reaction, Script

ADVICE_PATTERNS = [
    r"買い推奨", r"売り推奨", r"今が買い", r"今こそ買", r"買うべき", r"売るべき", r"買い時", r"売り時",
    r"(必ず|確実に|絶対|簡単に)(儲|稼|増え)", r"爆上げ確定", r"(推奨|おすすめ|オススメ)銘柄", r"全力買い",
    r"損(は|を)しない", r"仕込(む|め|み時)", r"買い増し(しよう|すべき|推奨)", r"今すぐ(買|売)",
    r"\bbuy now\b", r"\bbuy the dip\b", r"\bstrong buy\b", r"\byou should (buy|sell)\b",
    r"\bguaranteed (return|profit)s?\b", r"\bcan'?t lose\b", r"\bto the moon\b", r"\bload up on\b",
]
ADVICE_RE = re.compile("|".join(ADVICE_PATTERNS), re.I)

NUM_RE = re.compile(r"\d+(?:\.\d+)?")
FRACTIONS = {"1/4": ".25", "1/2": ".5", "3/4": ".75", "1/8": ".125", "3/8": ".375", "5/8": ".625", "7/8": ".875"}

LIMITS = {"hook": 24, "news_point": 80, "summary_line": 60, "impact": 50, "title": 60, "translation": 140}

ALLOWED_PLATFORMS = {"bluesky", "hackernews", "hatena", "sample"}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKC", s or "")
    s = re.sub(r"(?<=\d),(?=\d{3})", "", s)  # 1,000 -> 1000
    # FRB等の「4-1/4 percent」表記を小数でも照合できるようにする
    def frac(m: re.Match) -> str:
        return f"{m.group(0)} {m.group(1)}{FRACTIONS[m.group(2)]}"
    s = re.sub(r"(\d+)[-\s](1/4|1/2|3/4|1/8|3/8|5/8|7/8)", frac, s)
    return s


GENERIC_ONE = re.compile(r"(?<![\d.,月年])1(?=日|つ)")  # 「1日23時間」「1つ」は数量の主張ではない（12月1日のような日付は残す）


def numbers_in(s: str) -> set[str]:
    out = set()
    for n in NUM_RE.findall(GENERIC_ONE.sub("", _norm(s))):
        out.add(n.rstrip("0").rstrip(".") if "." in n else n)
    return out


NUMBER_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
    "ninth": 9, "tenth": 10, "twice": 2, "double": 2, "half": 50, "quarter": 25,
    "一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
    # 月名（"Dec" → 12月 と訳される）
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
    "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
}


def _source_numbers(text: str) -> set[str]:
    nums = numbers_in(text)
    low = (text or "").lower()
    for w, v in NUMBER_WORDS.items():
        if (re.search(rf"\b{w}\b", low) if w.isascii() else w in low):
            nums.add(str(v))
    # 英語の million / billion を日本語の 万・億・兆 に直した数も認める（$300M → 3億ドル）
    extra = set()
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*(million|mln|mn|m|billion|bn|b|trillion|tn|t)\b", low):
        v, unit = float(m.group(1)), m.group(2)
        if unit in ("million", "mln", "mn", "m"):
            cands = (v * 100, v / 100)  # 万, 億
        elif unit in ("billion", "bn", "b"):
            cands = (v * 10, v / 1000)  # 億, 兆
        else:
            cands = (v, v * 10000)  # 兆, 億
        extra |= {f"{c:g}" for c in cands}
    # 0.25 と .25 の両表記、25ベーシスポイント=0.25% を同一視
    for n in nums:
        try:
            v = float(n)
        except ValueError:
            continue
        if v.is_integer() and 0 < v <= 100:
            extra.add(f"{v / 100:g}")  # 25bp -> 0.25
    return nums | extra


def has_investment_advice(text: str) -> bool:
    return bool(ADVICE_RE.search(unicodedata.normalize("NFKC", text or "")))


def script_texts(s: Script) -> list[str]:
    t = [s.hook, *s.news_points, s.summary_line, getattr(s, "impact", ""), s.title, s.category,
         getattr(s, "thumb_text", ""), getattr(s, "thumb_lead", ""),
         *(p.get("line", "") for p in getattr(s, "point_summaries", []) or [])]
    if s.key_figure:
        t += [s.key_figure.get("label", ""), s.key_figure.get("value", ""), s.key_figure.get("change", "")]
    return t


# ---- 個別ゲート ----

def gate_usable(s: Script, min_conf: float) -> GateResult:
    if not s.usable:
        return GateResult("LLMの自己判定", False, s.skip_reason or "usable=false")
    if s.confidence < min_conf:
        return GateResult("LLMの自己判定", False, f"confidence {s.confidence} < {min_conf}")
    return GateResult("LLMの自己判定", True, f"confidence {s.confidence}")


def gate_sources(news: NewsItem, reactions: list[Reaction], sources_cfg: dict) -> GateResult:
    enabled = {f["name"] for f in sources_cfg.get("news_feeds", []) if f.get("enabled")}
    press_ok = news.source_kind == "press" and (
        (sources_cfg.get("gdelt", {}).get("enabled") and "GDELT" in news.source_name)
        or (sources_cfg.get("wikipedia_current_events", {}).get("enabled") and "Wikipedia Current events" in news.source_name)
        or (sources_cfg.get("bluesky_news", {}).get("enabled") and "Bluesky公式アカウント" in news.source_name)
    )
    if news.source_kind != "sample" and news.source_name not in enabled and not press_ok:
        return GateResult("ソース許可リスト", False, f"許可されていないニュースソース: {news.source_name}")
    bad = [r.id for r in reactions if r.platform not in ALLOWED_PLATFORMS]
    if bad:
        return GateResult("ソース許可リスト", False, f"許可されていない反応ソース: {bad}")
    return GateResult("ソース許可リスト", True)


def gate_balance(news: NewsItem, reactions: list[Reaction], min_per_side: int, summary_line: str = "") -> GateResult:
    """片側だけでも可（ユーザー決定 2026-12-06: 日本の反応がなければ海外だけでよい）。
    ただし使う側はそれぞれ min_per_side 件以上の実在の投稿が必要で、ない側と比べる表現は禁止。"""
    jp = sum(1 for r in reactions if r.side == "jp")
    ov = sum(1 for r in reactions if r.side == "overseas")
    detail = f"日本{jp}件 / 海外{ov}件"
    if jp < min_per_side and ov < min_per_side:
        return GateResult("反応の件数・配分", False, f"どちらの反応も{min_per_side}件未満: {detail}")
    for n, name in ((jp, "日本"), (ov, "海外")):
        if 0 < n < min_per_side:
            return GateResult("反応の件数・配分", False, f"{name}の反応が中途半端（0件か{min_per_side}件以上）: {detail}")
    # 片側しかないのに「日本では〜、海外では〜」と比べていないか
    if jp == 0 and re.search(r"日本(では|の人|の反応|国内)|国内(では|の反応)", summary_line):
        return GateResult("反応の件数・配分", False, f"日本の反応がないのに日本の受け止めに触れている: {summary_line}")
    if ov == 0 and re.search(r"海外(では|の反応)", summary_line):
        return GateResult("反応の件数・配分", False, f"海外の反応がないのに海外の受け止めに触れている: {summary_line}")
    return GateResult("反応の件数・配分", True, detail)


def gate_provenance(reactions: list[Reaction]) -> GateResult:
    missing = []
    for r in reactions:
        need = [r.text, r.url, r.fetched_at, r.platform, r.author]
        if not all(need):
            missing.append(r.id)
        if r.lang != "ja" and not r.translation_ja:
            missing.append(f"{r.id}(翻訳なし)")
    if missing:
        return GateResult("出典・原文の保持", False, f"情報が欠けている反応: {missing}")
    return GateResult("出典・原文の保持", True, f"{len(reactions)}件すべて原文・URL・取得時刻あり")


def gate_quote_fidelity(reactions: list[Reaction], originals: dict[str, str]) -> GateResult:
    """画面に出す原文が、取得したテキストと1文字も違わないこと。"""
    changed = [r.id for r in reactions if originals.get(r.id) != r.text]
    if changed:
        return GateResult("引用の改変なし", False, f"原文が変わっている: {changed}")
    return GateResult("引用の改変なし", True)


def gate_context(reactions: list[Reaction]) -> GateResult:
    bad = [r.id for r in reactions if not r.context_ok]
    if bad:
        return GateResult("文脈の確認", False, f"文脈が不確かな反応が残っている: {bad}")
    return GateResult("文脈の確認", True)


def gate_numbers(s: Script, news: NewsItem, reactions: list[Reaction]) -> GateResult:
    """台本の数字はすべて出典にあること。翻訳の数字は原文にあること。"""
    src = _source_numbers(news.source_text())
    bad = []
    for t in script_texts(s):
        for n in numbers_in(t):
            if n not in src:
                bad.append(f"台本「{t}」の {n}")
    for r in reactions:
        if r.translation_ja:
            orig = _source_numbers(r.text)
            for n in numbers_in(r.translation_ja):
                if n not in orig:
                    bad.append(f"翻訳{r.id}の {n}")
    if bad:
        return GateResult("数値の照合", False, "; ".join(bad))
    return GateResult("数値の照合", True)


def gate_no_advice(s: Script, reactions: list[Reaction], description: str) -> GateResult:
    hits = [t for t in script_texts(s) + [description] if has_investment_advice(t)]
    hits += [r.id for r in reactions if has_investment_advice(r.text) or has_investment_advice(r.translation_ja)]
    if hits:
        return GateResult("投資助言の禁止", False, f"該当: {hits}")
    return GateResult("投資助言の禁止", True)


def gate_lengths(s: Script, reactions: list[Reaction]) -> GateResult:
    bad = []
    if not s.hook or len(s.hook) > LIMITS["hook"]:
        bad.append("hook")
    if not (1 <= len(s.news_points) <= 8) or any(len(p) > LIMITS["news_point"] for p in s.news_points):
        bad.append("news_points")
    if not s.summary_line or len(s.summary_line) > LIMITS["summary_line"]:
        bad.append("summary_line")
    if not s.title or len(s.title) > LIMITS["title"]:
        bad.append("title")
    if len(getattr(s, "impact", "")) > LIMITS["impact"]:
        bad.append("impact")
    if any(len(p.get("line", "")) > LIMITS["summary_line"] for p in getattr(s, "point_summaries", []) or []):
        bad.append("point_summaries")
    bad += [r.id for r in reactions if len(r.translation_ja) > LIMITS["translation"]]
    if bad:
        return GateResult("文字数", False, f"範囲外: {bad}")
    return GateResult("文字数", True)


def gate_llm_verify(v: dict, min_conf: float) -> GateResult:
    problems = []
    for c in v.get("claims", []):
        if not c.get("supported"):
            problems.append(f"裏付けなし: {c.get('text')}")
    for t in v.get("translations", []):
        if not t.get("faithful"):
            problems.append(f"翻訳ずれ: {t.get('id')} {t.get('note', '')}")
    for r in v.get("relevance", []):
        if not r.get("about_this_news"):
            problems.append(f"別の話題への反応: {r.get('id')} {r.get('note', '')}")
        elif r.get("personal_opinion") is False:
            problems.append(f"感想ではなく報道の転載: {r.get('id')} {r.get('note', '')}")
    if v.get("investment_advice"):
        problems.append("投資助言の疑い")
    if v.get("defamation_risk"):
        problems.append("名誉毀損の疑い")
    conf = float(v.get("confidence", 0))
    if conf < min_conf:
        problems.append(f"検証confidence {conf} < {min_conf}")
    if problems:
        return GateResult("LLMファクトチェック", False, "; ".join(problems))
    return GateResult("LLMファクトチェック", True, f"confidence {conf}" + (" (offline stub)" if v.get("_note") else ""))


def gate_disclaimer(description: str) -> GateResult:
    ok = DISCLAIMER in description
    return GateResult("免責表示", ok, "" if ok else "説明欄に免責文がない")


def gate_publish_mode(mode: str, news: NewsItem, offline: bool) -> GateResult:
    if (offline or news.source_kind == "sample") and mode != "dry-run":
        return GateResult("公開モード", False, "サンプル/オフラインデータはアップロードしない")
    return GateResult("公開モード", True, mode)


def filter_candidates(cands: list[Reaction], banned: list[str]) -> list[Reaction]:
    """LLMに渡す前に、投資助言・暴言・個人情報を含む候補を落とす。"""
    from .sources.reactions import clean_candidate

    return [r for r in cands if clean_candidate(r.text, banned) and not has_investment_advice(r.text)]


def gate_assets(assets) -> GateResult:
    """画像はすべて出典とライセンスが分かり、商用・改変OKのものだけ。"""
    from .visuals import license_ok

    bad = []
    for a in assets:
        if a.kind == "generated":
            continue
        if not (a.source_url and a.license and license_ok(a.license)):  # ロゴの商標表示は取得時に確認済み
            bad.append(a.title)
    if not assets:
        return GateResult("画像の権利", False, "画像がない")
    if bad:
        return GateResult("画像の権利", False, f"ライセンス不明・不可: {bad}")
    kinds = ", ".join(sorted({a.license for a in assets}))
    return GateResult("画像の権利", True, f"{len(assets)}枚（{kinds}）")


# could / may / plans to などは確定した報道でもよく出るので見ない（噂・関係者・検討中だけ）
RUMOR_RE = re.compile(r"reportedly|sources? (say|said|told)|people familiar|according to (people|sources)|"
                      r"considering|weighs|weighing|in talks|rumou?r|噂|観測|関係者|検討|方針を固め", re.I)
HEDGE_RE = re.compile(r"報じ|伝え|とされ|観測|可能性|関係者によると|との情報")  # 「検討」自体は噂の中身なので言い方の証拠にしない


def gate_rumor(news: NewsItem, s: Script) -> GateResult:
    """報道ベースの未確定情報（噂・検討中・関係者によると）を事実のように言い切っていないか。"""
    # 見出しと概要だけで判断する（記事本文には could / may がほぼ必ず出てくるため）
    if news.source_kind != "press" or not RUMOR_RE.search(f"{news.title} {news.summary}"):
        return GateResult("未確定情報の扱い", True)
    text = " ".join([s.hook, *s.news_points, s.summary_line, getattr(s, "impact", "")])
    if not HEDGE_RE.search(text):
        return GateResult("未確定情報の扱い", False, "見出しが未確定情報なのに台本が「〜と報じられている」等の言い方をしていない")
    return GateResult("未確定情報の扱い", True, "報道ベースの表現を確認")


PREDICT_RE = re.compile(r"(上がる|下がる|上昇する|下落する|急騰する|暴落する|値上がりする|値下がりする)")
CERTAIN_RE = re.compile(r"(確実|間違いない|必ず|絶対)")
IMPACT_HEDGE_RE = re.compile(r"(可能性|見方|注目|指摘|懸念|期待|警戒|との声|とみられ|思惑|影響が出るか)")


def gate_impact(s: Script) -> GateResult:
    """影響の一言が、値動きの予言・断定になっていないか（投資助言に近づけない）。"""
    text = unicodedata.normalize("NFKC", getattr(s, "impact", "") or "")
    if not text:
        return GateResult("影響の一言（断定なし）", True, "なし")
    if CERTAIN_RE.search(text) or (PREDICT_RE.search(text) and not IMPACT_HEDGE_RE.search(text)):
        return GateResult("影響の一言（断定なし）", False, f"値動きを断定している: {text}")
    if not IMPACT_HEDGE_RE.search(text):
        return GateResult("影響の一言（断定なし）", False, f"「〜が注目される」「〜の可能性」など断定しない言い方になっていない: {text}")
    return GateResult("影響の一言（断定なし）", True)
