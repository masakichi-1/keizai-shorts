"""YouTube サムネイル（1280x720 PNG）を作る。

見た目（12/8 改訂）: まとめ系チャンネル風。上に大きな写真、下に黄色い帯と2行の太字、帯の上に反応の一言の白い札。
帯より上の背景は動画ごとに変える（12/9、thumb_bg.py: 配置×模様×色、直近と同じものは避ける）。
方針（ネヘルさんのサムネイル7原則、2026-12-07。見た目以外は今も有効）:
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

from PIL import Image, ImageDraw, ImageFilter, ImageFont

from . import thumb_bg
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


def _logo_card(img_path: str, box: tuple[int, int], pad: int) -> Image.Image:
    """ロゴを白い角丸のカードに載せる（黒い文字のロゴでも暗い背景で読めるように）。"""
    im = Image.open(img_path).convert("RGBA")
    c = contain(im, (box[0] - 2 * pad, box[1] - 2 * pad))
    card = Image.new("RGBA", (c.width + 2 * pad, c.height + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(card).rounded_rectangle([0, 0, card.width - 1, card.height - 1], pad // 2, fill=(255, 255, 255, 255))
    card.paste(c, (pad, pad), c)
    return card


def _face_crop(im: Image.Image, size: tuple[int, int]) -> Image.Image:
    """人物写真は上寄りで切り抜く（顔が上の方にあることが多いので、頭が切れないように）。"""
    w, h = size
    scale = max(w / im.width, h / im.height)
    r = im.resize((max(w, int(im.width * scale)), max(h, int(im.height * scale))))
    x = (r.width - w) // 2
    y = int((r.height - h) * 0.2)
    return r.crop((x, y, x + w, y + h))


def _subject(img_path: str, style: str, bg: tuple[int, int, int], is_logo: bool = False,
             is_person: bool = False) -> Image.Image:
    """右側の主役（画像）。左端を背景色になじませる。"""
    w, h = TW - 520, TH
    im = Image.open(img_path).convert("RGB")
    if is_logo:
        canvas = Image.new("RGB", (w, h), bg)
        card = _logo_card(img_path, (w - 200, 360), 44)
        canvas.paste(card, ((w - card.width) // 2 + 60, (h - card.height) // 2), card)
        return canvas  # カードは白なのでフェードはかけない
    if style == "policy" or is_person:
        im = _face_crop(im, (w, h)) if is_person else cover(im, (w, h))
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


YELLOW = (255, 230, 0)
INK = (12, 12, 12)
RED = (225, 20, 30)
BLUE = (10, 70, 210)
BAND_TOP = 452  # 黄色い帯の上端（下 3分の1強）


def _photo(subject: Asset, size: tuple[int, int]) -> Image.Image:
    """写真を指定の大きさに切り抜く。人物は上寄りで切り、白黒寄りにして文字を立たせる。"""
    im = Image.open(subject.path).convert("RGB")
    if getattr(subject, "famous", False):
        im = _face_crop(im, size)
        im = Image.blend(im, im.convert("L").convert("RGB"), 0.55)  # 参考のように白黒寄りに
        return Image.eval(im, lambda v: int(v * 0.9))
    return cover(im, size)


def _background(subject: Asset | None, style: str, theme: str = "") -> Image.Image:
    """帯より上の背景。theme は thumb_bg.choose() の "配置/模様/色"（空なら従来の見た目）。"""
    lay, pat, pal = (theme.split("/") + ["", "", ""])[:3] if theme else ("", "", "")
    kind = thumb_bg.subject_kind(subject)
    if kind == "none":
        if pat:
            return thumb_bg.pattern(pat, pal)
        # 主役がないときは、濃紺のグラデーションの無地（無関係な写真を出すよりよい）
        img = Image.new("RGB", (TW, TH), (24, 26, 32))
        d = ImageDraw.Draw(img)
        for y in range(TH):
            k = y / TH
            d.line([(0, y), (TW, y)], fill=(int(10 + 20 * k), int(24 + 30 * k), int(70 + 60 * k)))
        return img
    if kind == "logo":
        img = thumb_bg.pattern(pat, pal) if pat else Image.new("RGB", (TW, TH), (245, 245, 247))
        card = _logo_card(subject.path, (760, 300), 30)
        img.paste(card, ((TW - card.width) // 2, max(30, (BAND_TOP - card.height) // 2 - 10)), card)
        return img
    if lay == "split":  # 左に模様、右に写真（斜めの切り口・白い線）
        img = thumb_bg.pattern(pat, pal)
        pw = 800
        ph = _photo(subject, (pw, TH)) if kind != "chart" else _chart_fit(subject, (pw, TH), pal)
        x0 = TW - pw
        mask = thumb_bg.slant_mask((pw, TH), 120, 0)
        img.paste(ph, (x0, 0), mask)
        ImageDraw.Draw(img).line([(x0 + 120, 0), (x0, TH)], fill=(255, 255, 255), width=10)
        return img
    if lay in ("card", "blur"):  # 白枠の写真を少し傾けて置く
        if lay == "blur" and kind != "chart":
            img = Image.eval(cover(Image.open(subject.path).convert("RGB"), (TW, TH))
                             .filter(ImageFilter.GaussianBlur(26)), lambda v: int(v * 0.6))
        else:
            img = thumb_bg.pattern(pat, pal)
        box = (640, 340)
        ph = _photo(subject, box) if kind != "chart" else contain(Image.open(subject.path).convert("RGB"), box)
        angle = (-3, 2.5, -2, 3)[thumb_bg._h(theme) % 4]
        card = thumb_bg.framed(ph, box, angle)
        img.paste(card, ((TW - card.width) // 2, max(0, (BAND_TOP - card.height) // 2 + 6)), card)
        return img
    # full（従来）: 全面の写真
    if kind == "chart":
        return cover(Image.open(subject.path).convert("RGB"), (TW, TH))
    im = _photo(subject, (TW, TH))
    if style == "policy" and kind != "person":
        im = Image.eval(im, lambda v: int(v * 0.85))
    return im


def _chart_fit(subject: Asset, size: tuple[int, int], pal: str) -> Image.Image:
    bg = thumb_bg.PALETTES.get(pal, thumb_bg.PALETTES["navy"])[0]
    canvas = Image.new("RGB", size, bg)
    c = contain(Image.open(subject.path).convert("RGB"), (size[0] - 140, size[1] - 300))
    canvas.paste(c, ((size[0] - c.width) // 2 + 60, max(20, (BAND_TOP - c.height) // 2)))
    return canvas


def _fit_line(d: ImageDraw.ImageDraw, font_path: str, text: str, max_w: int, start: int, low: int = 56):
    size = start
    while size > low:
        f = ImageFont.truetype(font_path, size)
        if d.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return ImageFont.truetype(font_path, low)


def _quote_tag(img: Image.Image, font_path: str, text: str, anchor: tuple[int, int], right: bool, angle: float):
    """反応の一言を白い札（黒枠・赤の太字）で、少し傾けて置く。"""
    f = ImageFont.truetype(font_path, 42)
    tmp = ImageDraw.Draw(img)
    w = int(tmp.textlength(text, font=f)) + 36
    h = 66
    tag = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    td = ImageDraw.Draw(tag)
    td.rectangle([0, 0, w - 1, h - 1], fill=(255, 255, 255, 255), outline=INK, width=4)
    td.text((18, 8), text, font=f, fill=RED, stroke_width=1, stroke_fill=RED)
    tag = tag.rotate(angle, expand=True, resample=Image.BICUBIC)
    x = anchor[0] - tag.width if right else anchor[0]
    img.paste(tag, (x, anchor[1] - tag.height), tag)


HEAVY_FONTS = ("/usr/share/fonts/opentype/noto/NotoSansCJK-Black.ttc",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc")


def heavy_font(fallback: str) -> str:
    """サムネの文字は一番太いフォント（スマホの一覧でも読めるように）。なければ通常のフォント。"""
    return next((p for p in HEAVY_FONTS if Path(p).exists()), fallback)


def render_thumbnail(out: Path, font_path: str, text: str, style: str, side_label: str, category: str,
                     subject: Asset | None, logo: Asset | None = None, lead: str = "",
                     quotes: list[str] | None = None, theme: str = "") -> Path:
    """まとめ系チャンネル風のサムネ: 上に大きな写真、下に黄色い帯と2行の太字（1行目は黒、2行目は赤か青）、
    帯の上に反応の一言の白い札。左上にチャンネルの帯（反応の側とジャンル）、企業ならロゴを右上に。
    theme は背景の種類（thumb_bg.choose()）。空なら従来の全面写真／無地。"""
    style = style_of(style)
    font_path = heavy_font(font_path)
    img = _background(subject, style, theme)
    # 企業のニュースは、主役がロゴでなくても右上にロゴを小さく入れる
    if logo is not None and logo.kind == "logo" and logo is not subject and Path(logo.path).exists():
        card = _logo_card(logo.path, (300, 110), 16)
        img.paste(card, (TW - card.width - 28, 28), card)
    d = ImageDraw.Draw(img)

    # 左上: チャンネルの帯（毎回同じ位置・同じ形）
    band_f = ImageFont.truetype(font_path, 36)
    label = side_label + (f"｜{category}" if category else "")
    bw = d.textlength(label, font=band_f)
    d.rectangle([0, 28, bw + 56, 88], fill=INK)
    d.text((28, 36), label, font=band_f, fill=(255, 255, 255))

    # 帯の上: 反応の一言（右と左に1枚ずつ、少し傾ける）
    for i, q in enumerate((quotes or [])[:2]):
        if i == 0:
            _quote_tag(img, font_path, q, (TW - 36, BAND_TOP + 6), right=True, angle=3)
        else:
            _quote_tag(img, font_path, q, (36, BAND_TOP + 6), right=False, angle=3)
    d = ImageDraw.Draw(img)

    # 下: 黄色い帯（黒枠）に2行の太字
    d.rectangle([18, BAND_TOP, TW - 18, TH - 18], fill=YELLOW, outline=INK, width=6)
    second = RED  # 参考のチャンネルと同じく2行目は赤
    lines = [(lead, INK), (text, second)] if lead else [(text, second)]
    max_w = TW - 100
    inner_top, inner_h = BAND_TOP + 6, TH - 24 - BAND_TOP - 6
    if len(lines) == 2:
        fonts = [_fit_line(d, font_path, s, max_w, 112) for s, _ in lines]
        size = min(f.size for f in fonts)  # 2行の大きさをそろえる
        fonts = [ImageFont.truetype(font_path, size) for _ in lines]
        gap = (inner_h - 2 * size) // 3
        ys = [inner_top + gap - 6, inner_top + 2 * gap + size - 6]
    else:
        fonts = [_fit_line(d, font_path, lines[0][0], max_w, 150)]
        ys = [inner_top + (inner_h - fonts[0].size) // 2 - 8]
    for (s, color), f, y in zip(lines, fonts, ys):
        w = d.textlength(s, font=f)
        d.text(((TW - w) / 2, y), s, font=f, fill=color, stroke_width=max(4, f.size // 18), stroke_fill=(255, 255, 255))
    img.save(out, "PNG", optimize=True)
    return out


def pick_subject(style: str, assets: list[Asset], logo: Asset | None, chart: Asset | None) -> Asset | None:
    """サムネの主役は1つ。ニュースとはっきり結びついたものだけを使う（12/8 改訂）:
    本人確認できた有名人 → ニュースの中心の会社・組織の代表画像（Wikidata）→ 企業ロゴ → グラフ → なし（無地）。
    画像検索で拾った写真（教会・スーパーなど話題とずれやすい）は主役にしない。社名カードも主役にしない。"""
    photos = [a for a in assets if a.kind != "generated"]
    famous = next((a for a in photos if getattr(a, "famous", False)), None)
    if famous is not None:
        return famous
    entity = next((a for a in photos if getattr(a, "subject", False)), None)
    if logo is not None and logo.kind != "logo":
        logo = None
    if style_of(style) == "alert" and chart is not None:
        return chart  # 急変はグラフが一番伝わる
    return next((a for a in (entity, logo, chart) if a is not None), None)


def thumb_text_ok(text: str) -> bool:
    return 4 <= len(text) <= 14
