"""パイプライン全体で使うデータ構造。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class NewsItem:
    id: str
    title: str
    summary: str
    url: str
    source_name: str
    region: str  # "jp" or "overseas"
    published_at: str  # ISO 8601
    source_kind: str = "official"  # official / press / sample
    body_text: str = ""  # 事実確認用に取得した本文（画面には出さない）
    topic: str = ""  # ジャンル（config の topics の key）
    attention: dict = field(default_factory=dict)  # その日の注目度の内訳
    social_uri: str = ""  # Bluesky の報道投稿（返信・引用を反応として集める）
    social_count: int = 0  # その投稿のいいね・リポスト・返信・引用の合計
    related_social_uris: list = field(default_factory=list)  # 同じ出来事を伝えた他の報道投稿（その返信・引用も反応にする）

    def source_text(self) -> str:
        """事実確認の照合対象になるテキスト。"""
        return "\n".join(t for t in (self.title, self.summary, self.body_text) if t)


@dataclass
class Reaction:
    id: str
    platform: str  # bluesky / hackernews / hatena / sample
    lang: str  # "ja" / "en" など
    side: str  # "jp" (日本の反応) or "overseas" (海外の反応)
    text: str  # 取得したままの原文（改変禁止）
    url: str
    author: str  # 台帳にのみ保存。画面には出さない
    posted_at: str
    fetched_at: str
    translation_ja: str = ""  # LLMの翻訳（日本語原文なら空）
    stance: str = ""
    context_ok: bool = True
    highlights: list = field(default_factory=list)  # 画面で強調する語（表示文に含まれる語のみ）
    engagement: int = 0  # いいね＋リポスト数など（注目度の計算にだけ使う）
    point: str = ""  # この反応が触れている論点の短いラベル（画面のパネル上に出す）
    strong: bool = False  # 論点をはっきり突いた反応（少し長めに表示する）
    related: bool = False  # このニュースそのものではなく、同じ会社・テーマについての「関連する声」

    def display_author(self) -> str:
        labels = {
            "bluesky": "Blueskyユーザー",
            "hackernews": "Hacker Newsユーザー",
            "hatena": "はてなブックマークユーザー",
            "sample": "サンプル投稿",
        }
        base = labels.get(self.platform, self.platform)
        region = "日本" if self.side == "jp" else "海外"
        return f"{region}の{base}"


@dataclass
class Script:
    hook: str
    news_points: list[str]
    key_figure: dict[str, str] | None
    reactions: list[Reaction]
    summary_line: str
    title: str
    confidence: float
    usable: bool = True
    skip_reason: str = ""
    category: str = ""  # 左上のラベル（例: 利上げ）
    impact: str = ""  # 株価・為替・経済への影響の一言（断定・投資助言なし）
    thumb_text: str = ""  # サムネイルの大きな文字（5〜12字）
    thumb_style: str = "analysis"  # alert / policy / analysis
    point_summaries: list = field(default_factory=list)  # まとめで読む論点ごとの整理 [{"point", "line"}]
    subject_en: str = ""  # ニュースの中心の会社・組織（サムネの写真・ロゴを探す名前）
    thumb_lead: str = ""  # サムネの黄色い帯の1行目（何の話か。黒字）
    thumb_quotes: list = field(default_factory=list)  # サムネの白い札に出す反応の一言（実際の反応の文の一部だけ）


@dataclass
class GateResult:
    name: str
    passed: bool
    detail: str = ""


@dataclass
class RunRecord:
    run_id: str
    mode: str
    news: NewsItem | None = None
    script: Script | None = None
    gates: list[GateResult] = field(default_factory=list)
    status: str = "started"  # started / skipped / rendered / uploaded / failed
    skip_reason: str = ""
    video_path: str = ""
    youtube_video_id: str = ""
    thumbnail_path: str = ""
    number_fixes: list = field(default_factory=list)  # 出典にない数字のせいで外した・書き直した部分（台帳に残す）
    thumbnail_note: str = ""  # サムネイル設定の結果（設定済み / 失敗の理由）
    thumbnail_theme: str = ""  # サムネの背景の種類 "配置/模様/色"（次の動画で同じものを避ける）
    description: str = ""
    candidates: list[Reaction] = field(default_factory=list)
    assets: list = field(default_factory=list)  # 使った画像の出典・ライセンス
    audio: dict = field(default_factory=dict)  # BGMの生成パラメータとライセンス
    topic: str = ""  # ジャンル（config の topics の key）

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)
