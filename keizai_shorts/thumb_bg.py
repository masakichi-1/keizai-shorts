"""サムネの背景（帯より上）のバリエーション（12/9「サムネ一辺倒すぎる」を受けて）。

背景は「配置 × 模様 × 色」の組み合わせで、動画ごとに変える:
- 配置（写真があるとき）: full=全面の写真（従来） / split=左に模様・右に写真 /
  card=模様の上に白枠の写真を少し傾けて / blur=同じ写真のぼかしの上に白枠の写真
- 模様（写真の外・無地・ロゴの台紙）: burst=集中線 / stripes=斜めの縞 / dots=網点 /
  grid=方眼 / gradient=斜めのグラデーション
- 色: ニュースの雰囲気（alert=赤・黒系、policy=紺・紫系、analysis=青・緑など）の中から
文字の読みやすさのため、模様は低コントラストにする（文字は黄色い帯・白い札・黒い帯の上なので背景に左右されない）。
選び方はニュースごとに決まり（同じ動画を作り直しても同じ）、直近の動画と同じ配置・模様は避ける。
"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

TW, TH = 1280, 720
TOP_H = 452  # 黄色い帯の上端（thumbnail.BAND_TOP と同じ）

PALETTES = {
    #            地の色           模様の色
    "navy": ((12, 28, 70), (34, 70, 150)),
    "crimson": ((96, 8, 16), (170, 24, 36)),
    "charcoal": ((24, 26, 32), (62, 66, 78)),
    "emerald": ((6, 62, 52), (18, 120, 92)),
    "purple": ((42, 18, 80), (96, 52, 160)),
    "sky": ((18, 96, 170), (70, 160, 225)),
    "orange": ((170, 70, 8), (230, 128, 26)),
}
MOOD = {
    "alert": ("crimson", "charcoal", "orange"),
    "policy": ("navy", "purple", "charcoal", "emerald"),
    "analysis": ("navy", "emerald", "sky", "purple", "orange"),
}
PATTERNS = ("burst", "stripes", "dots", "grid", "gradient")
LAYOUTS = {  # 主役の種類ごとに使える配置
    "photo": ("full", "split", "card", "blur"),
    "person": ("full", "split", "card", "blur"),
    "chart": ("card", "split"),
    "logo": ("logo",),
    "none": ("plain",),
}


def _h(*parts: str) -> int:
    return int(hashlib.sha1("|".join(parts).encode()).hexdigest()[:8], 16)


def subject_kind(subject) -> str:
    if subject is None or not Path(subject.path).exists():
        return "none"
    if subject.kind == "logo":
        return "logo"
    if subject.kind == "chart":
        return "chart"
    return "person" if getattr(subject, "famous", False) else "photo"


def choose(seed: str, style: str, kind: str, recent: list[str] | None = None) -> str:
    """背景の種類を "配置/模様/色" で返す。直近の動画（recent）と同じ配置・模様・色はなるべく避ける。"""
    recent = [r for r in (recent or []) if r]
    used = [set(r.split("/")) for r in recent[:2]]
    last = set(recent[0].split("/")) if recent else set()
    layouts = LAYOUTS.get(kind, ("plain",))
    palettes = MOOD.get(style, MOOD["analysis"])
    best = None
    for lay in layouts:
        for pat in PATTERNS:
            for pal in palettes:
                penalty = 0
                for i, u in enumerate(used):
                    w = 3 if i == 0 else 1
                    penalty += w * ((lay in u and len(layouts) > 1) * 2 + (pat in u) * 2 + (pal in u))
                if pal in last:
                    penalty += 1
                score = (penalty, _h(seed, lay, pat, pal))
                if best is None or score < best[0]:
                    best = (score, f"{lay}/{pat}/{pal}")
    return best[1]


def recent_themes(ledger_dir: Path, n: int = 3) -> list[str]:
    """台帳から直近の動画の背景の種類を新しい順に。"""
    out = []
    for f in sorted((ledger_dir / "runs").glob("*/*.json"), reverse=True)[:200]:
        try:
            d = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        if d.get("thumbnail_theme"):
            out.append(d["thumbnail_theme"])
            if len(out) >= n:
                break
    return out


# ---------- 模様 ----------

def _mix(a, b, t):
    return tuple(int(x + (y - x) * t) for x, y in zip(a, b))


def pattern(name: str, palette: str, size: tuple[int, int] = (TW, TH)) -> Image.Image:
    base, acc = PALETTES.get(palette, PALETTES["navy"])
    w, h = size
    img = Image.new("RGB", size, base)
    d = ImageDraw.Draw(img)
    if name == "burst":  # 集中線（帯の上の中央から）
        cx, cy = w / 2, min(h, TOP_H) * 0.45
        r = math.hypot(w, h)
        n = 36
        for i in range(n):
            if i % 2:
                continue
            a0, a1 = 2 * math.pi * i / n, 2 * math.pi * (i + 1) / n
            d.polygon([(cx, cy), (cx + r * math.cos(a0), cy + r * math.sin(a0)),
                       (cx + r * math.cos(a1), cy + r * math.sin(a1))], fill=_mix(base, acc, 0.55))
        glow = Image.new("L", size, 0)
        ImageDraw.Draw(glow).ellipse([cx - 320, cy - 220, cx + 320, cy + 220], fill=150)
        img.paste(Image.new("RGB", size, _mix(acc, (255, 255, 255), 0.25)), (0, 0),
                  glow.filter(ImageFilter.GaussianBlur(120)))
    elif name == "stripes":  # 斜めの縞
        step = 70
        for x in range(-h, w + h, step * 2):
            d.polygon([(x, 0), (x + step, 0), (x + step - h, h), (x - h, h)], fill=_mix(base, acc, 0.45))
    elif name == "dots":  # 網点（右上ほど大きい）
        step = 34
        for yy in range(0, h + step, step):
            for xx in range(0, w + step, step):
                ox = step / 2 if (yy // step) % 2 else 0
                t = max(0.0, min(1.0, ((xx + ox) / w) * 0.7 + (1 - yy / h) * 0.5 - 0.15))
                rr = 2 + 11 * t
                d.ellipse([xx + ox - rr, yy - rr, xx + ox + rr, yy + rr], fill=_mix(base, acc, 0.85))
    elif name == "grid":  # 方眼（相場・データの雰囲気）
        for x in range(0, w, 40):
            d.line([(x, 0), (x, h)], fill=_mix(base, acc, 0.6 if x % 160 == 0 else 0.3), width=2 if x % 160 == 0 else 1)
        for y in range(0, h, 40):
            d.line([(0, y), (w, y)], fill=_mix(base, acc, 0.6 if y % 160 == 0 else 0.3), width=2 if y % 160 == 0 else 1)
    else:  # gradient: 斜めのグラデーション（左上が明るい）
        grad = Image.linear_gradient("L").rotate(45, expand=True).resize(size)
        img = Image.composite(Image.new("RGB", size, base), Image.new("RGB", size, _mix(acc, (255, 255, 255), 0.1)), grad)
    # 周辺を少し暗くして、中央の主役と白い札を立たせる
    vig = Image.radial_gradient("L").resize(size)
    return Image.composite(Image.eval(img, lambda v: int(v * 0.7)), img, vig.point(lambda v: min(255, int(v * 1.1))))


# ---------- 写真の置き方 ----------

def framed(im: Image.Image, box: tuple[int, int], angle: float, border: int = 12) -> Image.Image:
    """白枠つきの写真（影つき）を、少し傾けて RGBA で返す。"""
    card = Image.new("RGB", (im.width + 2 * border, im.height + 2 * border), (255, 255, 255))
    card.paste(im, (border, border))
    pad = 30
    out = Image.new("RGBA", (card.width + 2 * pad, card.height + 2 * pad), (0, 0, 0, 0))
    sh = Image.new("RGBA", out.size, (0, 0, 0, 0))
    ImageDraw.Draw(sh).rectangle([pad + 10, pad + 14, pad + card.width + 10, pad + card.height + 14], fill=(0, 0, 0, 150))
    out = Image.alpha_composite(out, sh.filter(ImageFilter.GaussianBlur(10)))
    out.paste(card, (pad, pad))
    return out.rotate(angle, expand=True, resample=Image.BICUBIC)


def slant_mask(size: tuple[int, int], x_top: int, x_bottom: int) -> Image.Image:
    """右側だけを見せる斜めの切り口のマスク。"""
    m = Image.new("L", size, 0)
    ImageDraw.Draw(m).polygon([(x_top, 0), (size[0], 0), (size[0], size[1]), (x_bottom, size[1])], fill=255)
    return m
