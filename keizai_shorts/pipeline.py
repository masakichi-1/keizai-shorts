"""収集 → 台本 → 自動ゲート → 動画生成 → アップロード を1本分まわす。"""
from __future__ import annotations

import copy
import math
import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import attention, gates, qa
from . import topics as tp
from .config import DISCLAIMER, Settings, find_font
from .ledger import Ledger
from .llm import GeminiLLM, OfflineLLM
from .models import GateResult, NewsItem, Reaction, RunRecord, Script
from .audio import bgm_tempo, mix
from .render import assemble, build_segments, probe_duration
from .charts import Series, chart_asset, choose_series, render_chart
from .visuals import Asset, company_leaders, entity_image, generated_visual, logo_search, name_card, pick_assets, portrait_search
from .sources import bsky_news, gdelt, wikinews
from .sources import news as news_src
from .sources import reactions as rx
from .tts import VoiceVox
from .voices import REACTION_VOICES, credit_line, reaction_voices
from . import thumb_bg
from .thumbnail import pick_subject, render_thumbnail, style_of
from .upload import access_token, build_metadata, set_thumbnail, upload

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))
MAX_SECONDS = 600.0  # 目安は5分（ユーザー決定 12/8）。これは暴走防止の上限。短い回は見送らない


# ---------- 収集 ----------

def collect_reactions(news: NewsItem, queries: dict, s: Settings, bsky: rx.Bluesky | None) -> list[Reaction]:
    since = datetime.fromisoformat(news.published_at) - timedelta(hours=24)
    since_iso = since.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out: list[Reaction] = []

    def safe(fn, *a):
        try:
            return fn(*a)
        except Exception as exc:  # 1つのソースが落ちても続ける
            log.warning("reaction source failed: %s", exc)
            return []

    def tries(key: str) -> list[str]:
        more = queries.get(key.split("_")[0] + "_more") or []
        qs = [queries.get(key, "")] + [m for m in more if isinstance(m, str)]
        return [q.strip() for q in qs if q and q.strip()][:3]

    want = max(s.min_reactions_per_side, s.max_reactions_total) * 2  # 選別で減るので多めに集める
    if bsky and bsky.ready and (news.social_uri or news.related_social_uris):
        # 報道機関の投稿への返信・引用は、確実にそのニュースへの反応。同じ出来事を伝えた他社の投稿の分も集める
        for uri in [news.social_uri, *news.related_social_uris][:6]:
            if not uri:
                continue
            direct = safe(bsky.replies_and_quotes, uri)
            log.info("bluesky replies/quotes %s -> %d", uri.rsplit("/", 1)[-1], len(direct))
            out += direct
        out = rx.dedupe(out)
    if bsky and bsky.ready:
        for lang, side, key in (("en", "overseas", "en_query"), ("ja", "jp", "ja_query")):
            got: list[Reaction] = []
            for q in tries(key):  # 具体的な語から順に、足りなければ広い語で
                got = rx.dedupe(got + safe(bsky.search, q, lang, since_iso, side))
                log.info("bluesky %s %r -> %d", lang, q, len(got))
                if len(got) >= want:
                    break
            out += got
    if s.enable_hackernews:
        for q in tries("en_query"):
            hn = safe(rx.hackernews, q, int(since.timestamp()))
            log.info("hackernews %r -> %d", q, len(hn))
            out += hn
            if len(hn) >= want:
                break
    if s.enable_hatena:
        out += safe(rx.hatena, news.url)
    return rx.dedupe(out)


JP_CLAUSE = re.compile(r"日本(では|の人|の反応|国内)|国内(では|の反応)")


def one_sided_summary(line: str, reactions: list[Reaction]) -> str:
    """日本の反応を1件も使っていないのに「日本では〜、海外では〜」と書かれていたら、海外の部分だけ残す。
    直せない書き方ならそのまま返し、ゲート（反応の件数・配分）で止める。"""
    if not line or any(r.side == "jp" for r in reactions) or not JP_CLAUSE.search(line):
        return line
    parts = [p for p in re.split(r"(?<=[、。,])", line) if p.strip()]
    keep = [p for p in parts if not JP_CLAUSE.search(p)]
    if not keep or not any("海外" in p for p in keep):
        return line
    fixed = "".join(keep).strip().rstrip("、,")
    return fixed if fixed.endswith("。") else fixed + "。"


def enough_for(news: NewsItem, cands: list[Reaction], n: int) -> bool:
    jp = sum(r.side == "jp" for r in cands)
    ov = sum(r.side == "overseas" for r in cands)
    return jp >= n or ov >= n  # 片側だけでも作る（足りない側は入れない）


# ---------- 台本 ----------

def _thumb_text(raw: dict) -> str:
    from .thumbnail import thumb_text_ok
    for t in ((raw.get("thumb_text") or "").strip(), (raw.get("hook") or "").strip(), (raw.get("category") or "").strip()):
        if thumb_text_ok(t):
            return t
    return (raw.get("category") or raw.get("hook") or "")[:12]


POINT_MAX = 12
HOOK_MAX = 24  # gates.LIMITS["hook"] と同じ


def group_by_point(rs: list[Reaction]) -> list[Reaction]:
    """同じ論点の反応を続けて並べる（論点は最初に出てきた順、論点内はLLMの並び順のまま）。"""
    order: dict[str, int] = {}
    for r in rs:
        order.setdefault(r.point, len(order))
    return sorted(rs, key=lambda r: (r.related, order[r.point]))  # 関連する声は最後


def point_summaries(raw: dict, reactions: list[Reaction]) -> list[dict]:
    """論点ごとの整理。実際に使う反応に付いた論点のものだけ、反応の並び順で。"""
    order = list(dict.fromkeys(r.point for r in reactions if r.point))
    got = {}
    for it in raw.get("point_summaries") or []:
        if isinstance(it, dict) and isinstance(it.get("point"), str) and isinstance(it.get("line"), str):
            pt, line = it["point"].strip(), it["line"].strip()
            if pt in order and line and pt not in got:
                got[pt] = line
    return [{"point": pt, "line": got[pt]} for pt in order if pt in got]


def _subject_en(raw: dict) -> str:
    co = raw.get("company") if isinstance(raw.get("company"), dict) else {}
    name = (co.get("name_en") or "") or str(raw.get("main_subject_en") or "")
    return name.strip()[:80]


def _thumb_lead(raw: dict) -> str:
    lead = raw.get("thumb_lead")
    return lead.strip() if isinstance(lead, str) and 2 <= len(lead.strip()) <= 14 else ""


def thumb_quotes(raw: dict, reactions: list[Reaction]) -> list[str]:
    """サムネの白い札の一言。実際に使う反応の画面の文にそのまま含まれるものだけ（作文した「反応」は出さない）。"""
    shown = [r.translation_ja or r.text for r in reactions]
    out = []
    for q in raw.get("thumb_quotes") or []:
        if not isinstance(q, str):
            continue
        q = q.strip().strip("「」\"'")
        if 3 <= len(q) <= 16 and any(q in s for s in shown) and q not in out:
            out.append(q)
    return out[:2]


def to_script(raw: dict, cands: list[Reaction], news: NewsItem, s: Settings, topic: dict | None = None) -> Script:
    by_id = {r.id: r for r in cands}
    chosen: list[Reaction] = []
    for item in raw.get("reactions") or []:
        if not isinstance(item, dict):
            continue  # IDだけの文字列などは翻訳・文脈判定がないので使わない
        base = by_id.get(item.get("id"))
        if base is None:
            continue  # LLMが候補にないIDを作った場合は捨てる
        r = copy.deepcopy(base)
        r.translation_ja = "" if r.lang == "ja" else (item.get("translation_ja") or "").strip()
        r.stance = item.get("stance", "")
        r.context_ok = bool(item.get("context_ok", False))
        point = item.get("point")
        r.point = point.strip()[:POINT_MAX] if isinstance(point, str) else ""
        r.strong = item.get("strong") is True
        r.related = item.get("related") is True
        if r.related:  # 関連する声は必ず「関連：」の論点にまとめる（このニュースへの反応と混ぜない）
            r.point = r.point if r.point.startswith("関連") else ("関連：" + r.point if r.point else "関連する声")
        shown = r.translation_ja or r.text
        # 強調語は画面の文に実際に含まれる語だけ（引用文は変えない）
        r.highlights = [h for h in (item.get("highlights") or []) if isinstance(h, str) and h and h in shown][:3]
        if r.context_ok:
            chosen.append(r)
    per_side = {"jp": [], "overseas": []}
    for r in chosen:
        if len(per_side[r.side]) < s.max_reactions_per_side:
            per_side[r.side].append(r)
    # 件数が足りない側は入れない（片側だけの回にする）
    for side in ("jp", "overseas"):
        if len(per_side[side]) < s.min_reactions_per_side:
            per_side[side] = []
    # 合計は max_reactions_total 件まで。両側あるときは交互に取り、どちらも min 件以上は残す
    jp, ov = per_side["jp"], per_side["overseas"]
    total = s.max_reactions_total
    if len(jp) + len(ov) > total:
        if jp and ov:
            n_jp = min(len(jp), max(s.min_reactions_per_side, total - len(ov), total // 2))
            n_ov = min(len(ov), total - n_jp)
            jp, ov = jp[:n_jp], ov[:n_ov]
        else:
            jp, ov = jp[:total], ov[:total]
    reactions = group_by_point(jp) + group_by_point(ov)
    hook = (raw.get("hook") or "").strip()
    if len(hook) > HOOK_MAX:  # 見出しが長すぎるときは、サムネの2行（事実確認の対象）を見出しにする
        lead, main = _thumb_lead(raw), _thumb_text(raw)
        hook = next((h for h in (f"{lead}、{main}" if lead else "", main) if h and len(h) <= HOOK_MAX), hook)
    kf = raw.get("key_figure")
    return Script(
        hook=hook,
        news_points=[p.strip() for p in raw.get("news_points") or [] if isinstance(p, str) and p.strip()],
        key_figure=kf if isinstance(kf, dict) and kf.get("value") else None,
        reactions=reactions,
        summary_line=(raw.get("summary_line") or "").strip(),
        title=(raw.get("title") or "").strip(),
        confidence=float(raw.get("confidence") or 0),
        usable=bool(raw.get("usable", False)),
        skip_reason=raw.get("skip_reason", ""),
        # 左上の◆ラベルは話題の短いラベル（例: 利上げ）。ジャンル名（為替・ヘルスケア等）は出さない（12/8 ユーザー決定）
        category=(raw.get("category") or "").strip()[:8],
        impact=(raw.get("impact") or "").strip(),
        thumb_text=_thumb_text(raw),
        thumb_style=(raw.get("thumb_style") or "analysis").strip(),
        point_summaries=point_summaries(raw, reactions),
        thumb_lead=_thumb_lead(raw),
        subject_en=_subject_en(raw),
        thumb_quotes=thumb_quotes(raw, reactions),
    )


def drop_flagged_reactions(script: Script, verify: dict, min_per_side: int) -> tuple[Script, dict]:
    """ファクトチェックで「別の話題」「感想ではなく報道の転載」と判定された反応だけを外す。

    残りがその側で min_per_side 件未満なら、その側ごと外す（片側だけの回にする）。
    外した反応の判定は verify から除くので、残った反応だけでゲートを判定する。
    """
    rel = [r for r in verify.get("relevance") or [] if isinstance(r, dict)]
    # 論点ラベルが内容と合わない反応は、反応は残してラベルだけ消す
    bad_point = {r.get("id") for r in rel if r.get("point_ok") is False}
    for r in script.reactions:
        if r.id in bad_point:
            r.point, r.strong = "", False
    flagged = {r.get("id") for r in rel
               if not r.get("about_this_news") or r.get("personal_opinion") is False}
    if not flagged:
        return script, verify
    kept = [r for r in script.reactions if r.id not in flagged]
    for side in ("jp", "overseas"):
        if sum(r.side == side for r in kept) < min_per_side:
            kept = [r for r in kept if r.side != side]
    ids = {r.id for r in kept}
    log.info("dropped %d flagged reactions, %d kept", len(script.reactions) - len(kept), len(kept))
    v = dict(verify)
    v["relevance"] = [r for r in verify.get("relevance", []) if r.get("id") in ids]
    v["translations"] = [t for t in verify.get("translations", []) if t.get("id") in ids]
    return _with_reactions(script, kept), v


def _norm(x: str) -> str:
    return re.sub(r"\s+", "", x or "")


def remove_unsupported(script: Script, verify: dict, min_per_side: int) -> tuple[Script, dict]:
    """ファクトチェックで裏付けがないとされた「付け足しの部分」だけを外して、動画ごと止めずに済ませる。

    外すだけで、新しい文は作らない（まとめの一言だけは、誰が見ても正しい言い方に置き換える）。
    - 影響の一言 → 外す
    - ニュースの説明の一文 → 1文以上残るなら外す
    - まとめの一言 → 「〇〇ではさまざまな意見が出ている」に置き換える
    - 翻訳がずれた反応 → その側に min 件以上残るなら外す
    見出し（hook）やサムネの文字が裏付けなしなら、ここでは直さない（ゲートで止まる）。
    """
    from dataclasses import replace
    claims = [c for c in verify.get("claims") or [] if isinstance(c, dict)]
    bad = [_norm(c.get("text", "")) for c in claims if not c.get("supported")]
    if not bad and all(t.get("faithful", True) for t in verify.get("translations") or [] if isinstance(t, dict)):
        return script, verify

    _orig_texts = [*script.news_points, script.summary_line, script.impact, *(p["line"] for p in script.point_summaries)]

    def hit(text: str) -> bool:
        n = _norm(text)
        return bool(n) and any(b and (b in n or n in b) for b in bad)

    if script.impact and hit(script.impact):
        script = replace(script, impact="")
    points = [pt for pt in script.news_points if not hit(pt)]
    if points and len(points) < len(script.news_points):
        script = replace(script, news_points=points)
    if any(hit(p["line"]) for p in script.point_summaries):
        script = replace(script, point_summaries=[p for p in script.point_summaries if not hit(p["line"])])
    if hit(script.summary_line):
        sides = {r.side for r in script.reactions}
        who = "国内外" if sides == {"jp", "overseas"} else "日本" if sides == {"jp"} else "海外"
        script = replace(script, summary_line=f"{who}ではさまざまな意見が出ている")
    kf = script.key_figure or {}
    remaining = [script.hook, *script.news_points, script.summary_line, script.impact,
                 script.thumb_text, script.thumb_lead, script.title,
                 " ".join(str(kf.get(k, "")) for k in ("label", "value", "change"))]
    removed = [x for x in [*(set(_orig_texts) - set(remaining))] if x]
    # 外した文に対応する「裏付けなし」だけを消す。どの文とも結びつかないものは安全側で残す（ゲートで止まる）
    still = [c for c in claims if not c.get("supported") and not any(
        _norm(c.get("text", "")) and (_norm(c.get("text", "")) in _norm(x) or _norm(x) in _norm(c.get("text", "")))
        for x in removed)]
    unfaithful = {t.get("id") for t in verify.get("translations") or [] if isinstance(t, dict) and not t.get("faithful", True)}
    kept = [r for r in script.reactions if r.id not in unfaithful]
    ok_sides = all(sum(r.side == side for r in kept) >= min_per_side or not any(r.side == side for r in script.reactions)
                   for side in ("jp", "overseas"))
    v = dict(verify)
    v["claims"] = [c for c in claims if c.get("supported")] + still
    if unfaithful and ok_sides:
        script = _with_reactions(script, kept)
        v["translations"] = [t for t in verify.get("translations") or [] if isinstance(t, dict) and t.get("id") not in unfaithful]
    log.info("removed unsupported parts: %d claims left unsupported, %d reactions dropped",
             len(still), len(script.reactions) - len(kept) if unfaithful and ok_sides else 0)
    return script, v


NUMBER_FIX_FIELDS = ("hook", "title", "summary_line", "thumb_text", "thumb_lead", "category")


def drop_number_mismatches(script: Script, news: NewsItem, min_per_side: int,
                           removed: list[str] | None = None) -> Script:
    """数字が出典（翻訳なら原文）にない部分だけを外す。外したものは removed に「どこ: 文」で残す。

    - 翻訳に原文にない数字がある反応 → その側に min 件以上残るなら外す
    - ニュースの説明・論点ごとの整理・影響の一言・数字のボード → その部分だけ外す（説明は1文以上残す）
    - 見出し・サムネ等の外せない文は fix_number_fields で書き直す（直らなければゲートで止まる）
    """
    from dataclasses import replace
    from .gates import _source_numbers, numbers_in
    removed = removed if removed is not None else []
    src = _source_numbers(news.source_text())
    ok = lambda text: all(n in src for n in numbers_in(text))
    bad_r = {r.id for r in script.reactions if r.translation_ja
             and not all(n in _source_numbers(r.text) for n in numbers_in(r.translation_ja))}
    if bad_r:
        kept = [r for r in script.reactions if r.id not in bad_r]
        if all(sum(r.side == side for r in kept) >= min_per_side or not any(r.side == side for r in script.reactions)
               for side in ("jp", "overseas")):
            log.info("dropped %d reactions whose translation adds numbers", len(bad_r))
            removed += [f"反応 {r.id}: {r.translation_ja}" for r in script.reactions if r.id in bad_r]
            script = _with_reactions(script, kept)
    points = [pt for pt in script.news_points if ok(pt)]
    if points and len(points) < len(script.news_points):
        removed += [f"説明: {pt}" for pt in script.news_points if not ok(pt)]
        script = replace(script, news_points=points)
    removed += [f"論点の整理: {p['line']}" for p in script.point_summaries if not ok(p["line"])]
    script = replace(script, point_summaries=[p for p in script.point_summaries if ok(p["line"])])
    if script.impact and not ok(script.impact):
        removed.append(f"影響の一言: {script.impact}")
        script = replace(script, impact="")
    kf = script.key_figure
    if kf and not all(ok(str(kf.get(k, ""))) for k in ("label", "value", "change")):
        removed.append(f"数字のボード: {kf.get('label', '')} {kf.get('value', '')} {kf.get('change', '')}")
        script = replace(script, key_figure=None)
    return script


def fix_number_fields(script: Script, news: NewsItem, llm, removed: list[str]) -> Script:
    """外せない文（見出し・サムネ・まとめ等）に出典にない数字があれば、その数字を使わずに書き直してもらう（1回だけ）。"""
    from dataclasses import replace
    from .gates import _source_numbers, numbers_in
    src = _source_numbers(news.source_text())
    bad = {f: getattr(script, f) for f in NUMBER_FIX_FIELDS
           if getattr(script, f) and any(n not in src for n in numbers_in(getattr(script, f)))}
    if not bad or not hasattr(llm, "fix_numbers"):
        return script
    nums = sorted({n for t in bad.values() for n in numbers_in(t) if n not in src})
    try:
        fixed = llm.fix_numbers(bad, nums)
    except Exception as exc:
        log.warning("fix_numbers failed: %s", exc)
        return script
    changes = {}
    for f, old in bad.items():
        new = (fixed.get(f) or "").strip() if isinstance(fixed, dict) else ""
        if new and all(n in src for n in numbers_in(new)):
            changes[f] = new
            removed.append(f"{f} を書き直し: {old} → {new}")
    return replace(script, **changes) if changes else script


def _with_reactions(script: Script, reactions: list[Reaction]) -> Script:
    from dataclasses import replace
    quotes = [q for q in script.thumb_quotes if any(q in (r.translation_ja or r.text) for r in reactions)]
    points = {r.point for r in reactions}
    ps = [p for p in script.point_summaries if p["point"] in points]
    return replace(script, reactions=reactions, thumb_quotes=quotes, point_summaries=ps)


def verified_people(raw: dict, news: NewsItem, reactions: list[Reaction] | None = None) -> list[dict]:
    """LLMが挙げた人物のうち、出典の本文に名前（英語の姓、または日本語名）が実際に出てくる人だけ。

    「今の総裁は誰か」をAIの記憶に頼らず、発表文に書かれている人に限ることで、前任者の写真を使う事故を防ぐ。
    """
    text = news.source_text()
    low = text.lower()
    out = []
    for p in raw.get("people") or []:
        if not isinstance(p, dict):
            continue
        en = (p.get("name_en") or "").strip()
        ja = (p.get("name_ja") or "").strip()
        sur = en.split()[-1].lower() if en else ""
        in_source = (sur and len(sur) > 2 and sur in low) or (ja and ja in text)
        # 本文が取れなかったときなどは、使う反応の2件以上で名前が出ていれば中心人物とみなす（例: テスラの話でマスク氏）
        in_reactions = sum(1 for r in reactions or []
                           if (sur and len(sur) > 2 and sur in r.text.lower()) or (ja and ja in r.text)) >= 2
        if in_source or in_reactions:
            out.append(p)
    return out


def choose_assets(news: NewsItem, script: Script, raw: dict, workdir: Path, font: str, offline: bool) -> list[Asset]:
    """ニュースの話題ごとに画像を選ぶ（要点の数＋反応パート用に最大3枚）。"""
    kf = script.key_figure or {}

    def fallback(i: int) -> Asset:
        heads = [script.hook] + script.news_points + [script.summary_line]
        return generated_visual(workdir, f"visual_{i}", heads[0] if i == 0 else "", kf.get("label", "") if i == 0 else "",
                                kf.get("value", "") if i == 0 else "", font, f"{news.id}-{i}",
                                badge=kf.get("change", "") if i == 0 else "")

    want = min(3, max(2, len(script.news_points) + 1))
    if offline:
        return [fallback(i) for i in range(want)]
    queries = [q for q in raw.get("visual_queries", []) if isinstance(q, str) and q.strip()][:4]
    assets: list[Asset] = []
    # ニュースの中心人物（出典に名前が出てくる人だけ）の写真を最初に使う
    context = " ".join([news.title, news.source_text(), *(r.text for r in script.reactions)])
    people = verified_people(raw, news, script.reactions)[:1]
    leaders: set[str] = set()
    co = raw.get("company") if isinstance(raw.get("company"), dict) else {}
    if people and co.get("name_en"):
        try:
            leaders = company_leaders(co["name_en"])
        except Exception as exc:
            log.warning("company leaders lookup failed: %s", exc)
    for person in people:
        try:
            pic = portrait_search(person["name_en"], workdir, context, leaders)
        except Exception as exc:
            log.warning("portrait search failed: %s", exc)
            pic = None
        if pic:
            assets.append(pic)
    # ニュースの中心の会社・組織の代表画像（Wikidata に登録された画像。サムネの主役にも使う）
    subj = (co.get("name_en") or "").strip() or str(raw.get("main_subject_en") or "").strip()
    if subj:
        try:
            ent = entity_image(subj, workdir)
            if ent:
                assets.append(ent)
        except Exception as exc:
            log.warning("entity image failed: %s", exc)
    for a in pick_assets(queries, workdir, want - len(assets), fallback) if len(assets) < want else []:
        if a.kind != "generated" or not assets:
            assets.append(a)
    # 足りない分は自作の図（数値ボード）で補う
    i = len(assets)
    while len(assets) < want:
        assets.append(fallback(i))
        i += 1
    return assets


def choose_chart(raw: dict, news: NewsItem, workdir: Path, font: str, offline: bool,
                 topic: dict | None = None) -> Asset | None:
    """ニュースに関係する実データのグラフ（FRED）。オフラインではサンプル用の架空データを使う。"""
    if offline:
        smp = raw.get("chart_sample")
        if not smp:
            return None
        ser = Series("SAMPLE", smp["title"], smp.get("unit", ""), "架空のサンプルデータ", "CC0")
        path = render_chart([tuple(p) for p in smp["points"]], ser, font, workdir / "chart_sample.png")
        return Asset(path=str(path), kind="chart", title=ser.title, source_url="https://example.com/sample-data",
                     author="架空のサンプルデータ", license="CC0")
    # LLM の選択 → ジャンルの既定グラフ → キーワード の順
    key = choose_series(raw.get("chart_series") or (topic or {}).get("chart"), news.source_text(), news.region)
    return chart_asset(key, workdir, font) if key else None


def choose_logo(raw: dict, workdir: Path, font: str, offline: bool) -> Asset | None:
    """特定の企業のニュースなら、その企業のロゴ（無ければ社名カード）を右上に出す。"""
    co = raw.get("company") or {}
    if not isinstance(co, dict) or not (co.get("name_ja") or co.get("name_en")):
        return None
    if not offline:
        try:
            found = logo_search(co.get("name_en", ""), workdir)
            if found:
                return found
        except Exception as exc:
            log.warning("logo search failed: %s", exc)
    return name_card(workdir, co.get("name_ja") or co.get("name_en"), font)


NOTICE = [
    "■注意事項・著作権について",
    "・この動画は、経済ニュースとそれに対する反応を紹介・解説するものです。",
    "・ニュース記事の文章や写真は使わず、内容を独自に要約しています。記事の著作権は各報道機関・発表元に帰属します（出典は上に記載）。",
    "・紹介した反応は公開投稿の一部を引用したもので、世論全体を代表するものではありません。各投稿の著作権は投稿者に帰属し、内容は投稿者の意見であって当チャンネルの見解ではありません。",
    "・翻訳は意味を変えないように行っていますが、正確な内容は原文（上記リンク）をご確認ください。",
    "・ご自身の投稿の掲載をやめてほしい場合や、内容の誤りに気づいた場合は、コメントでお知らせください。確認のうえ削除・訂正します。",
    "・利用規約: https://masakichi-1.github.io/keizai-shorts-site/terms.html",
]


def build_description(news: NewsItem, script: Script, credit: str, assets: list[Asset] | None = None) -> str:
    src = ["■ニュースの出典", f"{news.source_name}: {news.url}"]
    wiki = re.search(r"https://en\.wikipedia\.org/wiki/Portal:\S+", news.body_text or "")
    if wiki:  # Wikipedia の本文は CC BY-SA。出来事の一覧として出典を明記する
        src.append(f"出来事の一覧: Wikipedia「Portal:Current events」（CC BY-SA 4.0） {wiki.group(0)}")
    lines = [script.summary_line, *([script.impact] if getattr(script, "impact", "") else []), "", *src, "",
             "■紹介した反応（引用元）"]
    for i, r in enumerate(script.reactions, 1):
        side = "日本" if r.side == "jp" else "海外"
        lines.append(f"{i}. [{side}] {r.url}")
    lines += [
        "",
        "■この動画について",
        "ニュースの要約・翻訳・構成にAIを使い、出典との自動照合を経て公開しています。"
        "反応は公開投稿から短く引用し、翻訳には原文を併記しています。",
        f"音声: {credit}",
        *(["", "■画像"] + [f"・{a.credit()}" for a in assets] if assets else []),
        "",
        *NOTICE,
        "",
        DISCLAIMER,
        "",
        "#経済ニュース" + (f" #{script.category.replace('・', '')}" if script.category else "") + "".join(t for side, t in (("overseas", " #海外の反応"), ("jp", " #日本の反応"))
                                  if any(r.side == side for r in script.reactions)),
    ]
    return "\n".join(lines)


# ---------- 実行 ----------

def run(s: Settings, fixture_path: Path | None = None) -> RunRecord:
    run_id = datetime.now(JST).strftime("%Y-%m-%dT%H%M%S")
    rec = RunRecord(run_id=run_id, mode=s.mode)
    ledger = Ledger(s.ledger_dir)
    sources_cfg = s.sources()
    banned = sources_cfg.get("banned_reaction_patterns", [])

    topics_cfg = sources_cfg.get("topics", [])
    pre: dict[str, tuple] = {}
    if s.offline:
        fx = json.loads(fixture_path.read_text(encoding="utf-8"))
        llm = OfflineLLM(fx)
        candidates_news = [NewsItem(**fx["news"])]
        fixed_reactions = [Reaction(**r) for r in fx["reactions"]]
        bsky = None
    else:
        llm = GeminiLLM(s.gemini_api_key, s.gemini_model, s.gemini_verify_model)
        fixed_reactions = None
        bsky = rx.Bluesky(s.bsky_handle, s.bsky_app_password) if s.bsky_handle else None
        candidates_news = rank_today(s, sources_cfg, topics_cfg, ledger, bsky=bsky)
        if not candidates_news:
            rec.status, rec.skip_reason = "skipped", "使える新しいニュースがない"
            ledger.save_run(rec)
            return rec
        # 上位候補は反応も集めて、SNS での盛り上がりを足して並べ直す
        for news in candidates_news:
            try:
                q = llm.search_queries(news)
                cands = collect_reactions(news, q, s, bsky)
            except Exception as exc:
                log.warning("reaction collection failed: %s", exc)
                q, cands = {}, []
            pre[news.id] = (q, cands)
            eng = attention.engagement(cands)
            news.attention = {**news.attention, "engagement": eng,
                              "final": round(news.attention.get("rank_score", 0) + eng["total"], 2)}
        candidates_news.sort(key=lambda n: n.attention.get("final", 0), reverse=True)

    for i, news in enumerate(candidates_news, 1):
        if not news.topic:
            t = tp.classify(news, topics_cfg)
            news.topic = t["key"] if t else ""
        rec = RunRecord(run_id=run_id, mode=s.mode, news=news, topic=news.topic)
        try:
            done = _attempt(s, rec, news, llm, bsky, fixed_reactions, banned, sources_cfg, pre.get(news.id))
        except Exception as exc:
            log.exception("attempt failed")
            rec.status, rec.skip_reason = "failed", f"{type(exc).__name__}: {exc}"
            done = False
        if not s.offline:
            ledger.mark(news.id, rec.status, run_id)
        ledger.save_run(rec, f"-{i}")
        if done:
            return rec
        log.info("skip %s: %s", news.title, rec.skip_reason)
    return rec


def rank_today(s: Settings, sources_cfg: dict, topics_cfg: list[dict], ledger: Ledger, top: int = 5,
               bsky: rx.Bluesky | None = None) -> list[NewsItem]:
    """その日のニュースを全ジャンルから集め、注目度の高い順に上位を返す。"""
    items = news_src.fetch_feeds(sources_cfg["news_feeds"])
    if sources_cfg.get("wikipedia_current_events", {}).get("enabled"):
        items += wikinews.fetch_news(days=2)
    bn = sources_cfg.get("bluesky_news", {})
    if bn.get("enabled"):
        items += bsky_news.fetch_news(bsky, bn.get("accounts", []), s.max_news_age_hours)
    gd = sources_cfg.get("gdelt", {})
    if gd.get("enabled"):
        queries = gd.get("queries") or (tp.gdelt_queries(topics_cfg) if topics_cfg else None)
        items += gdelt.fetch_news(queries, gd.get("min_outlets", 2), budget_seconds=gd.get("budget_seconds", 150))
    try:
        trending = rx.hn_front_page_titles()
    except Exception as exc:
        log.warning("HN front page failed: %s", exc)
        trending = []
    for it in items:
        t = tp.classify(it, topics_cfg)
        it.topic = t["key"] if t else ""
    # 一般報道は、どれかの経済ジャンルに当てはまるものだけ（事件・芸能などを除く）
    items = [it for it in items if it.source_kind != "press" or (it.topic and tp.economic_enough(it))]
    return news_src.pick_candidates(
        items, ledger.skip_ids(), sources_cfg["priority_keywords"], sources_cfg["skip_keywords"],
        s.max_news_age_hours, trending_titles=trending,
        used_titles=attention.recent_titles(s.ledger_dir),
    )[:top]


def _attempt(s, rec, news, llm, bsky, fixed_reactions, banned, sources_cfg, pre=None) -> bool:
    if news.source_kind == "official" and not news.body_text:
        news.body_text = news_src.fetch_body(news.url)
    elif news.social_uri and "記事本文:" not in news.body_text:
        # 報道機関の投稿は見出しと概要だけなので、読める記事なら本文も事実確認に使う（画面には出さない）
        body = news_src.fetch_body(news.url, max_chars=8000)
        if body:
            news.body_text += "\n記事本文:\n" + body

    if fixed_reactions is not None:
        raw_cands = fixed_reactions
    elif pre is not None:
        raw_cands = pre[1]
    else:
        raw_cands = collect_reactions(news, llm.search_queries(news), s, bsky)
    cands = gates.filter_candidates(raw_cands, banned)
    log.info("reactions for %r: %d collected, %d usable", news.title[:60], len(raw_cands), len(cands))
    cands = [r for r in cands if r.side == "jp"][:60] + [r for r in cands if r.side == "overseas"][:60]
    rec.candidates = cands
    if not enough_for(news, cands, s.min_reactions_per_side):
        rec.status = "skipped"
        rec.skip_reason = (f"反応候補が不足（日本{sum(r.side == 'jp' for r in cands)}件 / "
                           f"海外{sum(r.side == 'overseas' for r in cands)}件）")
        return False

    topics_cfg = sources_cfg.get("topics", [])
    raw = llm.write_script(news, cands, s.max_reactions_per_side, s.max_reactions_per_side,
                           topic_keys=", ".join(t["key"] for t in topics_cfg))
    if not news.topic and tp.by_key(topics_cfg, raw.get("topic")):
        news.topic = rec.topic = raw["topic"]
    topic = tp.by_key(topics_cfg, news.topic)
    script = to_script(raw, cands, news, s, topic)
    # 事実確認の前に直す（直す前の文を「裏付けなし」と判定されないように）
    script.summary_line = raw["summary_line"] = one_sided_summary(script.summary_line, script.reactions)
    if getattr(script, "impact", "") and not gates.gate_impact(script).passed:
        # 影響の一言は任意。断定っぽい言い方になったときは、動画ごと止めずにその一言だけ外す
        log.info("impact line dropped: %s", script.impact)
        script.impact = raw["impact"] = ""
    rec.script = script
    verify = llm.verify(news, raw, script.reactions)
    script, verify = drop_flagged_reactions(script, verify, s.min_reactions_per_side)
    script, verify = remove_unsupported(script, verify, s.min_reactions_per_side)
    script = drop_number_mismatches(script, news, s.min_reactions_per_side, rec.number_fixes)
    script = fix_number_fields(script, news, llm, rec.number_fixes)
    if rec.number_fixes:
        log.info("出典にない数字を含む部分を外した/直した: %s", rec.number_fixes)
    script.summary_line = one_sided_summary(script.summary_line, script.reactions)  # 外した反応で片側になった場合
    rec.script = script
    desc = build_description(news, script, s.voicevox_credit)
    rec.description = desc
    originals = {r.id: r.text for r in raw_cands}

    rec.gates = [
        gates.gate_usable(script, s.min_confidence),
        gates.gate_sources(news, script.reactions, sources_cfg),
        gates.gate_balance(news, script.reactions, s.min_reactions_per_side, script.summary_line),
        gates.gate_provenance(script.reactions),
        gates.gate_quote_fidelity(script.reactions, originals),
        gates.gate_context(script.reactions),
        gates.gate_numbers(script, news, script.reactions),
        gates.gate_no_advice(script, script.reactions, desc),
        gates.gate_rumor(news, script),
        gates.gate_impact(script),
        gates.gate_lengths(script, script.reactions),
        gates.gate_llm_verify(verify, s.min_confidence),
        gates.gate_disclaimer(desc),
        gates.gate_publish_mode(s.mode, news, s.offline),
    ]
    if all(g.passed for g in rec.gates):
        # 品質チェック（文面）: 題材と反応の一致・誤字・サムネ文字。動画を作る前に判定して無駄な描画を省く
        try:
            rec.gates += qa.text_checks(llm.qa(news, script))
        except Exception as exc:  # 採点できないときは安全側（アップロードしない）
            rec.gates.append(GateResult("品質: 文面の採点", False, f"採点できなかった: {exc}"))
    failed = [g for g in rec.gates if not g.passed]
    if failed:
        rec.status = "skipped"
        rec.skip_reason = " / ".join(f"{g.name}: {g.detail}" for g in failed)
        return False

    # ---- 動画生成 ----
    workdir = s.out_dir / rec.run_id
    workdir.mkdir(parents=True, exist_ok=True)
    font = find_font(s.font_path)
    tts = VoiceVox(s.voicevox_url, s.voicevox_speaker, allow_silent_fallback=(s.mode == "dry-run"))
    # 反応は投稿ごとに別の声で読む（エンジンにない声は使わない）。使った声はすべてクレジットに書く
    pool = [v for v in REACTION_VOICES if tts.has_voice(v)] if tts.available else []
    voices = reaction_voices(len(script.reactions), news.id, pool) if pool else []
    credit = credit_line(voices) if voices else s.voicevox_credit
    video = workdir / "video.mp4"
    assets = choose_assets(news, script, raw, workdir, font, s.offline)
    logo = choose_logo(raw, workdir, font, s.offline)
    chart = choose_chart(raw, news, workdir, font, s.offline, topic)
    credited = assets + ([logo] if logo else []) + ([chart] if chart else [])
    rec.assets = [a.to_dict() for a in credited]
    rec.gates.append(gates.gate_assets(credited))
    desc = build_description(news, script, credit, credited)
    rec.description = desc
    for narrate in (s.narrate_reactions, False):
        segs = build_segments(news, script, assets, workdir, font, narrate, credit,
                              sample=news.source_kind == "sample", logo=logo, chart=chart, voices=voices)
        wavs, durs, spoken = [], [], []
        beat = 60 / bgm_tempo(news.id, s.bgm_style) if s.enable_bgm else 0.25
        for i, seg in enumerate(segs):
            wav = workdir / f"seg_{i:02d}.wav"
            d = tts.synth(seg.narration, wav, voice=seg.voice)
            wavs.append(wav)
            spoken.append(d)
            # 場面の切り替えをBGMの拍に合わせる（効果音も拍の頭で鳴る）
            durs.append(math.ceil(max(seg.min_seconds, d + 0.15 + seg.extra_hold) / beat) * beat)
        if sum(durs) <= MAX_SECONDS:
            break
    if s.enable_bgm:
        voice_only = workdir / "video_voice.mp4"
        assemble(segs, wavs, durs, voice_only)
        rec.audio = mix(voice_only, video, [(g.kind, g.side) for g in segs], durs, seed=news.id,
                        style=s.bgm_style)
        total = probe_duration(video)
    else:
        total = assemble(segs, wavs, durs, video)
    rec.gates.append(GateResult("尺（暴走防止の上限）", total <= MAX_SECONDS + 0.5, f"{total:.1f}秒"))
    # 品質チェック（動画）: 字幕と声の崩れ
    rec.gates.append(qa.subtitle_checks(segs, font, [sg.screen_text for sg in segs if sg.overflow]))
    rec.gates.append(qa.voice_checks(segs, wavs, spoken, total, sum(durs), real_voice=tts.available))
    rec.gates.append(GateResult("音声", tts.available or s.mode == "dry-run",
                                "VOICEVOX" if tts.available else "無音で代用（dry-runのみ可）"))
    (workdir / "description.txt").write_text(desc, encoding="utf-8")
    rec.video_path = str(video)
    if not all(g.passed for g in rec.gates):
        rec.status = "skipped"
        rec.skip_reason = " / ".join(f"{g.name}: {g.detail}" for g in rec.gates if not g.passed)
        return False
    rec.status = "rendered"
    try:
        side = ("国内外の反応" if {r.side for r in script.reactions} == {"jp", "overseas"}
                else "日本の反応" if script.reactions and script.reactions[0].side == "jp" else "海外の反応")
        subject = pick_subject(script.thumb_style, assets, logo, chart)
        rec.thumbnail_theme = thumb_bg.choose(news.id, style_of(script.thumb_style), thumb_bg.subject_kind(subject),
                                              thumb_bg.recent_themes(s.ledger_dir))
        thumb = render_thumbnail(workdir / "thumbnail.png", font, script.thumb_text, script.thumb_style, side,
                                 "", subject, logo=logo, lead=script.thumb_lead, quotes=script.thumb_quotes,
                                 theme=rec.thumbnail_theme)
        rec.thumbnail_path = str(thumb)
    except Exception as exc:  # サムネイルがなくても動画は出す（YouTube の自動サムネになる）
        log.warning("thumbnail failed: %s", exc)
        rec.thumbnail_note = f"作成に失敗: {exc}"

    # ---- アップロード ----
    if s.mode == "dry-run":
        return True
    if not s.can_upload:
        rec.status, rec.skip_reason = "failed", "YouTube の認証情報（YT_*）が未設定"
        return False
    token = access_token(s.yt_client_id, s.yt_client_secret, s.yt_refresh_token)
    meta = build_metadata(script.title, desc, ["経済ニュース", "海外の反応", "日本の反応"], s.mode)
    res = upload(video, meta, token)
    rec.youtube_video_id = res.get("id", "")
    rec.status = "uploaded"
    if rec.thumbnail_path and rec.youtube_video_id:
        rec.thumbnail_note = set_thumbnail(rec.youtube_video_id, Path(rec.thumbnail_path), token)
        log.info("thumbnail: %s", rec.thumbnail_note)
    return True
