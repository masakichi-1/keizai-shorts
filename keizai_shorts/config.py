"""環境変数から設定を読む。秘密情報は必ず環境変数（GitHub Secrets）で渡す。"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 公開モード。dry-run が既定で、public は明示的に指定したときだけ。
MODES = ("dry-run", "private", "unlisted", "public")

DISCLAIMER = (
    "※本動画は情報提供を目的としたもので、特定の金融商品の売買を勧めるものではありません。"
    "投資判断はご自身の責任で行ってください。内容の正確性は保証しません。"
)

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
    "/usr/share/fonts/opentype/ipafont-gothic/ipag.ttf",
    "/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc",
]


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    mode: str = "dry-run"
    offline: bool = False
    out_dir: Path = ROOT / "out"
    ledger_dir: Path = ROOT / "ledger"
    sources_file: Path = ROOT / "config" / "sources.json"

    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.6-flash"
    gemini_verify_model: str = ""  # 空なら gemini_model と同じ

    voicevox_url: str = "http://127.0.0.1:50021"
    voicevox_speaker: int = 13  # 青山龍星（クレジット表記が必要）
    voicevox_credit: str = "VOICEVOX:青山龍星"
    narrate_reactions: bool = True
    enable_bgm: bool = True
    bgm_style: str = "pop"  # pop / chip / skip

    bsky_handle: str = ""
    bsky_app_password: str = ""
    enable_hackernews: bool = True
    enable_hatena: bool = False  # 規約確認後に有効化する

    yt_client_id: str = ""
    yt_client_secret: str = ""
    yt_refresh_token: str = ""

    min_reactions_per_side: int = 3
    max_reactions_per_side: int = 40  # 上限。実際の件数は良い反応の数で決まる
    max_reactions_total: int = 40  # 1本あたり30〜40個が目安（尺は5分目安、ユーザー要望 12/8夜）。集まらなければある分だけ
    min_confidence: float = 0.75
    max_news_age_hours: int = 36
    font_path: str = ""
    extra: dict = field(default_factory=dict)

    @property
    def can_upload(self) -> bool:
        return bool(self.yt_client_id and self.yt_client_secret and self.yt_refresh_token)

    def sources(self) -> dict:
        return json.loads(self.sources_file.read_text(encoding="utf-8"))


def find_font(explicit: str = "") -> str:
    for p in ([explicit] if explicit else []) + FONT_CANDIDATES:
        if p and Path(p).exists():
            return p
    raise FileNotFoundError(
        "日本語フォントが見つかりません。fonts-noto-cjk を入れるか FONT_PATH を指定してください。"
    )


def load_settings(**overrides) -> Settings:
    e = os.environ.get
    s = Settings(
        mode=e("PUBLISH_MODE", "dry-run") or "dry-run",
        offline=_bool("OFFLINE", False),
        gemini_api_key=e("GEMINI_API_KEY", ""),
        gemini_model=e("GEMINI_MODEL", "") or "gemini-3.6-flash",
        gemini_verify_model=e("GEMINI_VERIFY_MODEL", ""),
        voicevox_url=e("VOICEVOX_URL", "") or "http://127.0.0.1:50021",
        voicevox_speaker=int(e("VOICEVOX_SPEAKER", "") or 13),
        voicevox_credit=e("VOICEVOX_CREDIT", "") or "VOICEVOX:青山龍星",
        narrate_reactions=_bool("NARRATE_REACTIONS", True),
        enable_bgm=_bool("ENABLE_BGM", True),
        bgm_style=e("BGM_STYLE", "") or "pop",
        bsky_handle=e("BSKY_HANDLE", "").strip().lstrip("@"),  # 貼り付け時の空白・改行・@を除く
        bsky_app_password=e("BSKY_APP_PASSWORD", "").strip(),
        enable_hackernews=_bool("ENABLE_HACKERNEWS", True),
        enable_hatena=_bool("ENABLE_HATENA", False),
        yt_client_id=e("YT_CLIENT_ID", ""),
        yt_client_secret=e("YT_CLIENT_SECRET", ""),
        yt_refresh_token=e("YT_REFRESH_TOKEN", ""),
        min_confidence=float(e("MIN_CONFIDENCE", "") or 0.75),
        font_path=e("FONT_PATH", ""),
    )
    for k, v in overrides.items():
        if v is not None:
            setattr(s, k, v)
    if s.mode not in MODES:
        raise ValueError(f"PUBLISH_MODE は {MODES} のいずれか: {s.mode}")
    return s
