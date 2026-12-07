"""YouTube サムネイル（1280x720 PNG）を作る。

方針（ネヘルさんのサムネイル7原則、2026-12-07）:
- テーマは1つ、主役は1つ、メイン文字は5〜12字、色は3色程度
- 毎回同じフォント・色・ロゴ位置（左上に「海外の反応」などの帯、左下にジャンル）
- 3パターンを使い分ける
  alert    : 急騰・暴落・急変 … 黒背景・赤文字・チャート
  policy   : 政策・金融・政府 … 人物・建物・国旗の写真を背景に、白文字＋黄色
  analysis : 企業・市場・その他 … 濃紺・白・青
- 文字は「気になる形」でよいが、ニュースの事実と一致させる（数値・投資助言のゲートを通す）
- 「海外経済メディアの高級感＋日本のニュース番組の分かりやすさ」: 余白を取り、飾りは最小限
"""
from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .visuals import Asset, contain, cover

TW, TH = 1280, 720
STYLES = {
    #            背景            メイン文字        アクセント
    "alert": ((12, 12, 14), (235, 45, 45), (255, 255, 255)),
    "policy": ((14, 16, 22), (255, 255, 255), (255, 210, 0)),
    "analysis": ((10, 24, 58), (255, 255, 255), (70, 160, 255)),
}
TEXT_BOX_W = 680  # 左側の文字の幅（右側は主役の画像）


def style_of(name: str) -> str:
    return name if name in STYLES else "analysis"


NATURAL_AFTER = set("、。！？はがをにでとものへやかな")


def _is_natural_break(a: str, b: str) -> bool:
    """助詞・句読点の後ろ、または文字の種類が変わるところ（漢字→カタカナなど）で区切る。"""
    if not a or not b or b[0] in "、。！？ー）」・":
        return False
    if a[-1] in NATURAL_AFTER:
        return True
    kind = lambda ch: ("alnum" if ch.isascii() and ch.isalnum() else "kata" if "ァ" <= ch <= "ヿ"
                       else "hira" if "ぁ" <= ch <= "ゟ" else "kanji")
    ka, kb = kind(a[-1]), kind(b[0])
    return ka != kb and not (ka == "kanji" and kb == "hira")


def _fit(d: ImageDraw.ImageDraw, font_path: str, text: str, max_w: int) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """幅に収まる一番大きい文字サイズで1〜2行にする。2行は自然な区切りを優先し、なければ均等に割る。"""
    sizes = list(range(150, 79, -6))
    for natural_only in (True, False):
        for size in sizes:
            f = ImageFont.truetype(font_path, size)
            if d.textlength(text, font=f) <= max_w:
                return f, [text]
            best = None
            for i in range(2, len(text) - 1):
                a, b = text[:i], text[i:]
                if natural_only and not _is_natural_break(a, b):
                    continue
                if b[0] in "、。！？ー）」":
                    continue
                wa, wb = d.textlength(a, font=f), d.textlength(b, font=f)
                if max(wa, wb) <= max_w and (best is None or abs(wa - wb) < best[0]):
                    best = (abs(wa - wb), [a, b])
            if best:
                return f, best[1]
        if natural_only:  # 自然な区切りで3行にできるなら、変な位置で2行に割るよりよい
            for size in sizes:
                f = ImageFont.truetype(font_path, size)
                best = None
                for i in range(1, len(text) - 1):
                    for j in range(i + 1, len(text)):
                        a, b, c = text[:i], text[i:j], text[j:]
                        if not (_is_natural_break(a, b + c) and _is_natural_break(b, c)):
                            continue
                        ws = [d.textlength(x, font=f) for x in (a, b, c)]
                        if max(ws) <= max_w and (best is None or max(ws) - min(ws) < best[0]):
                            best = (max(ws) - min(ws), [a, b, c])
                if best and size >= 96:
                    return f, best[1]
    return ImageFont.truetype(font_path, 80), [text]


def _subject(img_path: str, style: str, bg: tuple[int, int, int]) -> Image.Image:
    """右側の主役（画像）。左端を背景色になじませる。"""
    w, h = TW - 520, TH
    im = Image.open(img_path).convert("RGB")
    if style == "policy":
        im = cover(im, (w, h))
        im = Image.eval(im, lambda v: int(v * 0.8))
    else:
        canvas = Image.new("RGB", (w, h), bg)
        c = contain(im, (w - 60, h - 160))
        canvas.paste(c, ((w - c.width) // 2 + 20, (h - c.height) // 2))
        im = canvas
    # 左から右へ背景色→画像のグラデーション
    mask = Image.new("L", (w, h), 255)
    md = ImageDraw.Draw(mask)
    fade = 260
    for x in range(fade):
        md.line([(x, 0), (x, h)], fill=int(255 * x / fade))
    out = Image.new("RGB", (w, h), bg)
    out.paste(im, (0, 0), mask)
    return out


def render_thumbnail(out: Path, font_path: str, text: str, style: str, side_label: str, category: str,
                     subject: Asset | None) -> Path:
    style = style_of(style)
    bg, main, accent = STYLES[style]
    img = Image.new("RGB", (TW, TH), bg)
    if subject is not None and Path(subject.path).exists():
        img.paste(_subject(subject.path, style, bg), (520, 0))
    d = ImageDraw.Draw(img)

    # 左上: チャンネルの帯（毎回同じ位置・同じ形）
    band_f = ImageFont.truetype(font_path, 40)
    bw = d.textlength(side_label, font=band_f)
    d.rectangle([0, 40, bw + 80, 108], fill=accent if style != "alert" else main)
    d.text((40, 48), side_label, font=band_f, fill=(10, 10, 12) if style != "alert" else (255, 255, 255))

    # 中央左: メイン文字（大きく、黒縁）
    f, lines = _fit(d, font_path, text, TEXT_BOX_W)
    line_h = int(f.size * 1.18)
    top = (TH - line_h * len(lines)) // 2 + 10
    for i, line in enumerate(lines):
        d.text((56, top + i * line_h), line, font=f, fill=main, stroke_width=max(6, f.size // 14),
               stroke_fill=(0, 0, 0))
    # メイン文字の下にアクセントの線（ニュース番組のテロップ風）
    y = top + line_h * len(lines) + 6
    d.rectangle([60, y, 60 + min(TEXT_BOX_W, 260), y + 10], fill=accent)

    # 左下: ジャンル（毎回同じ位置）
    if category:
        cf = ImageFont.truetype(font_path, 38)
        d.text((60, TH - 92), "◆" + category, font=cf, fill=(235, 235, 240), stroke_width=4, stroke_fill=(0, 0, 0))
    img.save(out, "PNG", optimize=True)
    return out


def pick_subject(style: str, assets: list[Asset], logo: Asset | None, chart: Asset | None) -> Asset | None:
    """主役は1つ: 急変はチャート、政策は写真（人物・建物）、それ以外は企業ロゴ→写真→チャートの順。"""
    photos = [a for a in assets if a.kind != "generated"]
    order = {
        "alert": [chart, *photos, logo],
        "policy": [*photos, logo, chart],
        "analysis": [logo, *photos, chart],
    }[style_of(style)]
    return next((a for a in order if a is not None), assets[0] if assets else None)


def thumb_text_ok(text: str) -> bool:
    return 4 <= len(text) <= 14
