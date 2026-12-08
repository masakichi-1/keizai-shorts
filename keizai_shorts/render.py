"""横型動画（1920x1080）の画面を作り、FFmpeg で組み立てる。

画面は2種類（動画編集スタイル仕様書に準拠）:
- ニュース紹介パート: ぼかして暗くした背景 + 中央に大きな画像 + 下部に黄色太字・黒縁の字幕（1〜2行、ナレーションと同期）
- 反応集パート: ぼかし背景 + 中央に画像 + 右上ラベル（左上のラベルは出さない: 12/8 ユーザー決定） + 青い太枠の白パネルにコメント1件

ズーム・回転・派手なトランジションは使わない。画像は visuals.py が選んだ権利的に安全なものだけ。
"""
from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .models import NewsItem, Script
from .visuals import Asset, backdrop, contain

W, H = 1920, 1080
MARGIN = 80

YELLOW = (255, 226, 0)
BLACK = (0, 0, 0)
INK = (17, 17, 20)
WHITE = (255, 255, 255)
PINK = (236, 46, 128)
BLUE = (24, 96, 230)    # 海外の反応
GREEN = (20, 150, 80)   # 国内の反応
MARKER = (255, 232, 60)  # 強調語のマーカー
KEY_TERMS = ["住宅ローン", "預金", "金利", "利上げ", "利下げ", "為替", "円安", "円高", "インフレ", "物価", "株価",
             "賃金", "雇用", "失業", "景気", "国債", "関税", "年金", "給料"]
SUB = (205, 205, 210)

IMG_BOX_NEWS = (1340, 754, 60)  # 幅, 高さ, 上端
IMG_BOX_REACT = (1340, 754, 120)
SUBTITLE_SIZE = 66
SUBTITLE_MAX_W = W - 2 * MARGIN
NO_LINE_START = set("、。，．・：；？！ー）」』】〉》”’,.!?)")


@dataclass
class Segment:
    kind: str  # hook / news / news_cont / reaction / summary
    image: Path
    narration: str
    min_seconds: float
    side: str = ""
    overlay: Path | None = None  # スライドイン＋フェードで重ねるパネル（透過PNG）
    voice: str = ""  # 読み上げの声（空ならナレーター）
    extra_hold: float = 0.0  # 読み終わった後に余分に見せる秒数（強い反応）
    screen_text: str = ""  # 画面に出す文（品質チェック用。空なら narration）
    overflow: bool = False  # 反応パネルに文が収まりきらなかった


_DRAWABLE: dict = {}


def drawable(text: str, font_path: str) -> str:
    """フォントに字形がない文字（絵文字など）を除く。豆腐（□）を出さないため。引用の原文は概要欄に残る。"""
    from .qa import missing_glyphs

    missing = _DRAWABLE.setdefault(font_path, {})
    todo = [ch for ch in set(text) if ch not in missing]
    if todo:
        bad = set(missing_glyphs("".join(todo), font_path))
        for ch in todo:
            missing[ch] = ch in bad
    out = "".join(ch for ch in text if not missing.get(ch))
    return re.sub(r"[ \t]{2,}", " ", out).strip()


def _date_jp(iso: str) -> str:
    try:
        return datetime.fromisoformat(iso).strftime("%Y/%m/%d")
    except ValueError:
        return ""


class Canvas:
    def __init__(self, font_path: str, base: Image.Image | None = None):
        self.font_path = font_path
        self.fake_bold = "bold" not in font_path.lower()
        self.img = base.copy() if base is not None else Image.new("RGB", (W, H), (20, 24, 32))
        self.d = ImageDraw.Draw(self.img)

    def font(self, size: int) -> ImageFont.FreeTypeFont:
        return ImageFont.truetype(self.font_path, size)

    def wrap(self, text: str, size: int, max_w: int) -> list[str]:
        f = self.font(size)
        lines, cur = [], ""
        # 英数字・数値（0.25% など）は途中で改行しない
        for tok in re.findall(r"[A-Za-z0-9.,%'+\-]+|\n|.", text):
            if tok == "\n":
                lines.append(cur)
                cur = ""
                continue
            parts = list(tok) if len(tok) > 1 and self.d.textlength(tok, font=f) > max_w else [tok]
            for p in parts:
                if self.d.textlength(cur + p, font=f) > max_w and cur:
                    if p in NO_LINE_START:  # 行頭禁則
                        cur += p
                        continue
                    lines.append(cur)
                    cur = p
                else:
                    cur += p
        if cur:
            lines.append(cur)
        return lines

    def text(self, xy, s: str, size: int, fill, stroke=None, stroke_w: int = 0, bold: bool = False):
        f = self.font(size)
        if bold and self.fake_bold and not stroke_w:  # 太字フォントがない環境では同色の縁で太らせる
            stroke, stroke_w = fill, max(1, size // 30)
        self.d.text(xy, s, font=f, fill=fill, stroke_width=stroke_w, stroke_fill=stroke)

    def save(self, path: Path) -> Path:
        self.img.save(path)
        return path


def chunk_subtitles(c: Canvas, text: str, size: int = SUBTITLE_SIZE, max_w: int = SUBTITLE_MAX_W,
                    max_lines: int = 2) -> list[str]:
    """字幕を1〜2行に収まる単位に分ける。文末→読点→文字数の順で区切る。"""
    out = []
    for sent in [x for x in re.split(r"(?<=[。！？!?])", text) if x.strip()]:
        if len(c.wrap(sent, size, max_w)) <= max_lines:
            out.append(sent)
            continue
        cur = ""
        for piece in re.split(r"(?<=[、，,])", sent):
            if len(c.wrap(cur + piece, size, max_w)) <= max_lines:
                cur += piece
            else:
                if cur:
                    out.append(cur)
                cur = piece
                while len(c.wrap(cur, size, max_w)) > max_lines:
                    lines = c.wrap(cur, size, max_w)
                    out.append("".join(lines[:max_lines]))
                    cur = "".join(lines[max_lines:])
        if cur:
            out.append(cur)
    return out


# ---------------- 共通パーツ ----------------

def base_frame(asset: Asset, box: tuple[int, int, int], rear: Asset | None = None) -> Image.Image:
    """ぼかし・暗くした背景 + 中央に大きな画像。rear を渡すと背景だけ別の素材にする。"""
    bg = backdrop((rear or asset).path, (W, H))
    bw, bh, top = box
    main = contain(Image.open(asset.path).convert("RGB"), (bw, bh))
    x = (W - main.width) // 2
    y = top + (bh - main.height) // 2
    shadow = Image.new("RGB", (main.width + 16, main.height + 16), (0, 0, 0))
    bg.paste(shadow, (x - 2, y + 6))
    bg.paste(main, (x, y))
    return bg


def logo_badge(c: Canvas, logo: Asset | None):
    """企業ロゴを右上に控えめに置く（どの企業の話かを示すだけ）。"""
    if logo is None:
        return
    im = Image.open(logo.path).convert("RGBA")
    im = contain(im, (300, 110)) if im.width else im
    pad = 16
    x1, y0 = W - 40, 130
    x0 = x1 - im.width - 2 * pad
    c.d.rounded_rectangle([x0, y0, x1, y0 + im.height + 2 * pad], 14, fill=WHITE)
    c.img.paste(im, (x0 + pad, y0 + pad), im)


def image_credit(c: Canvas, asset: Asset):
    if asset.kind == "generated":
        return
    if asset.kind == "chart":
        s = f"データ: {asset.author} / {asset.license}"
    else:
        s = f"画像: {asset.author[:40]} / {asset.license}（Wikimedia Commons）"
    f = c.font(22)
    w = c.d.textlength(s, font=f)
    c.d.rectangle([W - w - 30, H - 40, W, H], fill=(0, 0, 0))
    c.d.text((W - w - 15, H - 34), s, font=f, fill=SUB)


def right_label(c: Canvas, label: str):
    f = c.font(48)
    w = c.d.textlength(label, font=f)
    x1 = W - 40
    c.d.rounded_rectangle([x1 - w - 70, 22, x1, 104], 41, fill=WHITE, outline=INK, width=5)
    c.text((x1 - w - 35, 36), label, 48, INK, bold=True)


def subtitle(c: Canvas, text: str, bottom: int = H - 50):
    lines = c.wrap(text, SUBTITLE_SIZE, SUBTITLE_MAX_W)[:2]
    lh = int(SUBTITLE_SIZE * 1.3)
    y = bottom - lh * len(lines)
    f = c.font(SUBTITLE_SIZE)
    for ln in lines:
        w = c.d.textlength(ln, font=f)
        c.text(((W - w) / 2, y), ln, SUBTITLE_SIZE, YELLOW, stroke=BLACK, stroke_w=9)
        y += lh


def auto_highlights(text: str, given: list[str] | None = None, limit: int = 2) -> list[str]:
    """強調語: LLMが選んだ語（表示文に含まれるもの）＋数値（%など）＋経済の重要語。"""
    out = [g for g in (given or []) if g and g in text]
    for m in re.finditer(r"[0-9０-９]+(?:[.．][0-9０-９]+)?\s*(?:%|％|回|倍|円|ドル|bp)?", text):
        if len(m.group(0)) > 1 and len(out) < limit:
            out.append(m.group(0))
    for k in KEY_TERMS:
        if len(out) >= limit:
            break
        if k in text and not any(k in o or o in k for o in out):
            out.append(k)
    return out[:limit + 1]


def _mask(text: str, words: list[str]) -> list[bool]:
    m = [False] * len(text)
    for w in words:
        for hit in re.finditer(re.escape(w), text):
            for i in range(hit.start(), hit.end()):
                m[i] = True
    return m


def comment_panel(c: Canvas, text: str, sub: str = "", y_center: int = 500, border=BLUE,
                  highlights: list[str] | None = None, tag: str = "") -> bool:
    """白い長方形パネル + 色の太枠（海外=青、国内=緑）+ 黒の太字。重要語は黄色のマーカー。
    はみ出さないよう文字サイズを自動で下げる。"""
    max_w = W - 2 * MARGIN - 140
    for size in (80, 72, 64, 56, 50, 44):
        lines = c.wrap(text, size, max_w)
        if len(lines) <= 4:
            break
    overflow = len(lines) > 5
    lines = lines[:5]
    lh = int(size * 1.3)
    sub_lines = []
    for part in sub.split("\n") if sub else []:
        sub_lines += c.wrap(part, 30, max_w)
    sub_lines = sub_lines[:5]
    h = lh * len(lines) + (len(sub_lines) * 40 + 24 if sub_lines else 0) + 80
    f = c.font(size)
    widths = [c.d.textlength(ln, font=f) for ln in lines]
    box_w = min(W - 2 * MARGIN, int(max(widths + [700]) + 140))
    x0 = (W - box_w) // 2
    y0 = max(180 if tag else 120, min(H - 60 - h, y_center - h // 2))
    if tag:  # 論点の小見出し（パネルの左上にくっつける）
        tag = point_label(tag)
        tf = c.font(36)
        tw = int(c.d.textlength(tag, font=tf))
        c.d.rectangle([x0, y0 - 62, x0 + tw + 48, y0], fill=border)
        c.text((x0 + 24, y0 - 56), tag, 36, WHITE, bold=True)
    c.d.rectangle([x0 + 10, y0 + 10, x0 + box_w + 10, y0 + h + 10], fill=(0, 0, 0, 150))
    c.d.rectangle([x0, y0, x0 + box_w, y0 + h], fill=WHITE, outline=border, width=12)
    flat = "".join(lines)
    mask = _mask(flat, auto_highlights(flat, highlights))
    y, pos = y0 + 40, 0
    for ln in lines:
        x = x0 + 70
        i = 0
        while i < len(ln):  # 強調あり／なしの連続区間ごとに描く
            on = mask[pos + i]
            j = i
            while j < len(ln) and mask[pos + j] == on:
                j += 1
            run = ln[i:j]
            rw = c.d.textlength(run, font=f)
            if on:
                c.d.rectangle([x - 4, y + size * 0.45, x + rw + 4, y + size * 1.15], fill=MARKER)
            c.text((x, y), run, size, (200, 20, 40) if on else INK, bold=True)
            x += rw
            i = j
        pos += len(ln)
        y += lh
    if sub_lines:
        y += 14
        for ln in sub_lines:
            c.text((x0 + 70, y), ln, 30, (100, 100, 110))
            y += 40
    return overflow


# ---------------- 画面の組み立て ----------------

def point_label(point: str) -> str:
    """画面に出す論点の見出し。関連する声は「関連する声：〇〇」。"""
    if point.startswith("関連"):
        rest = point.removeprefix("関連：").removeprefix("関連する声").strip("：")
        return "関連する声" + (f"：{rest}" if rest else "")
    return "論点：" + point


def point_card(c: Canvas, point: str, color) -> None:
    """論点の区切りの見出し（中央に大きく）。"""
    text = point_label(point)
    size = 88
    f = c.font(size)
    while c.d.textlength(text, font=f) > W - 2 * MARGIN - 120 and size > 48:
        size -= 6
        f = c.font(size)
    w = int(c.d.textlength(text, font=f))
    x0, y0 = (W - w) // 2 - 60, H // 2 - size // 2 - 40
    c.d.rectangle([x0 + 10, y0 + 10, x0 + w + 130, y0 + size + 90], fill=(0, 0, 0, 150))
    c.d.rectangle([x0, y0, x0 + w + 120, y0 + size + 80], fill=color)
    c.text((x0 + 60, y0 + 30), text, size, (255, 255, 255), bold=True)


def react_layers(assets: list[Asset], chart: Asset | None, side_index: int) -> tuple[Asset, Asset]:
    """反応パートの (中央, 背景)。中央はグラフ（あれば）か写真、背景は中央と違う写真・図。"""
    photos = [a for a in assets if a.kind == "photo"]
    if chart:
        front = chart if side_index == 0 or not photos else photos[(side_index - 1) % len(photos)]
    else:
        front = photos[side_index % len(photos)] if photos else assets[(side_index + 1) % len(assets)]
    rear_pool = [a for a in photos + assets if a.path != front.path]
    rear = rear_pool[side_index % len(rear_pool)] if rear_pool else front
    return front, rear


def build_segments(news: NewsItem, script: Script, assets: list[Asset], workdir: Path, font_path: str,
                   narrate_reactions: bool, credit: str, sample: bool = False,
                   logo: Asset | None = None, chart: Asset | None = None,
                   voices: list[str] | None = None) -> list[Segment]:
    from .config import DISCLAIMER

    segs: list[Segment] = []
    cache: dict = {}
    n_assets = len(assets)

    def news_canvas(asset: Asset) -> Canvas:
        key = ("news", asset.path)
        if key not in cache:
            cache[key] = base_frame(asset, IMG_BOX_NEWS)
        c = Canvas(font_path, cache[key])
        image_credit(c, asset)
        logo_badge(c, logo)
        if sample:
            c.text((W - 260, H - 170), "SAMPLE", 52, (230, 60, 60), stroke=WHITE, stroke_w=3)
        return c

    def react_canvas(front: Asset, rear: Asset, label: str) -> Canvas:
        key = ("react", front.path, rear.path)
        if key not in cache:
            cache[key] = base_frame(front, IMG_BOX_REACT, rear=rear)
        c = Canvas(font_path, cache[key])
        right_label(c, label)
        image_credit(c, front)
        if sample:
            c.text((40, H - 90), "SAMPLE", 52, (230, 60, 60), stroke=WHITE, stroke_w=3)
        return c

    idx = 0

    def save(c: Canvas) -> Path:
        nonlocal idx
        p = workdir / f"{idx:02d}.png"
        idx += 1
        return c.save(p)

    probe = Canvas(font_path)
    # A. ニュース紹介パート（話題＝要点ごとに画像を切り替え、字幕はナレーション単位で同期）
    for chunk in chunk_subtitles(probe, script.hook):
        c = news_canvas(assets[0])
        subtitle(c, chunk)
        segs.append(Segment("hook" if not segs else "news_cont", save(c), chunk, 1.6))
    for i, point in enumerate(script.news_points):
        asset = assets[i % n_assets]
        for j, chunk in enumerate(chunk_subtitles(probe, point)):
            c = news_canvas(asset)
            subtitle(c, chunk)
            segs.append(Segment("news" if j == 0 else "news_cont", save(c), chunk, 1.6))

    # B. 反応集パート（1件ずつ、読み上げの長さで表示時間が決まる）
    sides = {"overseas": [r for r in script.reactions if r.side == "overseas"],
             "jp": [r for r in script.reactions if r.side == "jp"]}
    order = ["jp", "overseas"] if news.region == "jp" else ["overseas", "jp"]
    for si, side in enumerate(order):
        # 前（中央）はグラフか写真、後ろ（ぼかし）は別の素材にして、2層がはっきり違うようにする
        front, rear = react_layers(assets, chart, si)
        prev_point = None
        for k, r in enumerate(sides[side]):
            label = "国内の反応" if side == "jp" else "海外の反応"  # 件数（2/4 など）は出さない（ユーザー要望 12/7）
            point = getattr(r, "point", "")
            if point and point != prev_point:
                # 論点の区切り: 「まずは〇〇について」と見出しを出してから、その論点の反応を続ける
                c = react_canvas(front, rear, label)
                point_card(c, point, BLUE if side == "overseas" else GREEN)
                lead = "まずは" if prev_point is None else "続いて"
                said = (f"ここからは、{point.removeprefix('関連：')}についての関連する声です。"
                        if point.startswith("関連") else f"{lead}、{point}についての声です。")
                segs.append(Segment("point", save(c), said, 1.8, side,
                                    screen_text=point_label(point)))
            prev_point = point or prev_point
            c = react_canvas(front, rear, label)
            main = drawable(r.translation_ja or r.text, font_path)  # 絵文字などフォントにない文字は画面にだけ出さない
            sub = (f"原文: {r.text}\n" if r.translation_ja else "") + \
                f"— {r.display_author()}（{_date_jp(r.posted_at)}）　引用元URLは概要欄"
            # パネルは透過レイヤーに描き、動画化のときに軽くスライドイン＋フェードさせる
            layer = Canvas(font_path, Image.new("RGBA", (W, H), (0, 0, 0, 0)))
            over = comment_panel(layer, main, drawable(sub, font_path), border=BLUE if side == "overseas" else GREEN,
                          highlights=getattr(r, "highlights", []), tag=getattr(r, "point", ""))
            base_path = save(c)
            ov = workdir / f"{idx - 1:02d}_panel.png"
            layer.img.save(ov)
            seg = Segment("reaction", base_path, main if narrate_reactions else "",
                          max(2.2, len(main) / 9), r.side, overlay=ov, screen_text=main, overflow=over)
            if getattr(r, "strong", False):
                seg.extra_hold = 0.8
            if voices:
                seg.voice = voices[script.reactions.index(r) % len(voices)]
            segs.append(seg)

    # まとめ（ニュース紹介と同じ画面構成で、字幕にまとめの一言）
    chunks = chunk_subtitles(probe, script.summary_line)
    # 株価・為替・経済への影響の一言（断定なし）も、まとめに続けて字幕と読み上げで入れる
    # 論点ごとの整理（どの論点でどんな意見が多かったか）
    shown = [g.narration for g in segs if g.kind == "point"]
    shown = [next((ps["point"] for ps in getattr(script, "point_summaries", []) or [] if ps["point"] in n), n)
             for n in shown]
    for ps in sorted(getattr(script, "point_summaries", []) or [],
                     key=lambda p: shown.index(p["point"]) if p["point"] in shown else len(shown)):
        chunks += chunk_subtitles(probe, f"{ps['point']}：{ps['line']}")
    if getattr(script, "impact", ""):
        chunks += chunk_subtitles(probe, script.impact)
    for j, chunk in enumerate(chunks):
        c = news_canvas(assets[0])
        right_label(c, "まとめ")
        subtitle(c, chunk, bottom=H - 110)
        c.d.rectangle([0, H - 96, W, H - 40], fill=(0, 0, 0))
        c.d.text((40, H - 88), DISCLAIMER, font=c.font(24), fill=SUB)
        foot = f"音声: {credit}　出典: {news.source_name}"
        size = 20
        while size > 12 and c.d.textlength(foot, font=c.font(size)) > W - 80:  # 声が多いときは小さくして1行に収める
            size -= 1
        c.d.text((40, H - 60), foot, font=c.font(size), fill=SUB)
        segs.append(Segment("summary" if j == 0 else "news_cont", save(c), chunk, 2.5))
    return segs


def assemble(segments: list[Segment], audio: list[Path], durations: list[float], out: Path) -> float:
    """静止画＋音声のセグメントを作り、無劣化で連結する（ズームなし）。"""
    parts = []
    for i, (seg, wav, dur) in enumerate(zip(segments, audio, durations)):
        part = out.parent / f"part_{i:02d}.mp4"
        if seg.overlay:
            # 0.25秒で下から40px持ち上がりながらフェードイン（控えめな動き）
            inputs = ["-loop", "1", "-framerate", "30", "-i", str(seg.image),
                      "-loop", "1", "-framerate", "30", "-i", str(seg.overlay), "-i", str(wav)]
            fc = ("[1:v]format=rgba,fade=t=in:st=0:d=0.25:alpha=1[p];"
                  "[0:v][p]overlay=x=0:y='max(0,40-160*t)':format=auto[v];[2:a]apad[a]")
        else:
            inputs = ["-loop", "1", "-framerate", "30", "-i", str(seg.image), "-i", str(wav)]
            fc = "[0:v]null[v];[1:a]apad[a]"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", *inputs, "-filter_complex", fc, "-map", "[v]", "-map", "[a]",
             "-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", "veryfast", "-tune", "stillimage", "-crf", "20",
             "-pix_fmt", "yuv420p", "-r", "30", "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
             str(part)],
            check=True,
        )
        parts.append(part)
    lst = out.parent / "concat.txt"
    lst.write_text("".join(f"file '{p.name}'\n" for p in parts))
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                    "-c", "copy", "-movflags", "+faststart", str(out)], check=True)
    return probe_duration(out)


def probe_duration(path: Path) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                        "default=nw=1:nk=1", str(path)], capture_output=True, text=True, check=True)
    return float(r.stdout.strip())
