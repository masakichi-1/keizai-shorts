"""アップロード前の品質チェック（採点）。基準に届かない動画はアップロードしない。

5項目をそれぞれ 0〜100 点で採点し、1つでも合格点に届かなければ見送る（理由は台帳とログに残る）。

  1. 題材と反応の一致      … LLM が「反応がこのニュースへの感想として噛み合っているか」を採点
  2. 誤字・不自然な表現    … LLM が画面・読み上げの文を校正（重大な誤字は1件で大きく減点）
  3. サムネ文字とニュース  … LLM がサムネの文字・タイトルが出典と一致し、誤解させないかを採点
  4. 字幕の崩れ            … フォントにない文字（豆腐）、パネルからのはみ出し、空の字幕（機械的に判定）
  5. 声の崩れ              … 読み上げの長さが文字数に対して短すぎ・長すぎ、無音、映像と音声の長さのずれ（機械的に判定）

1〜3 は動画を作る前（文だけ）に、4〜5 は動画を作った後に判定する。
公開（public）にするかどうかは別（これまでどおり手動）。
"""
from __future__ import annotations

import array
import json
import re
import wave
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .models import GateResult, NewsItem, Script

PASS = {"fit": 70, "typos": 60, "thumbnail": 70, "subtitles": 70, "voice": 70}

QA_PROMPT = """あなたは経済ニュース動画の公開前チェック担当です。以下の動画の文面を読み、JSONだけを返してください。
厳しめに、しかし言いがかりはつけずに判定してください。

1. fit: 反応がこのニュースそのものへの感想・意見として噛み合っているか。各反応の「論点」ラベルが反応の中身と合っているか。
   0〜100点（全部噛み合っていれば90以上。ずれた反応が1件あれば70前後、複数なら50以下）。
2. typos: 画面に出る文・読み上げる文の誤字・脱字・文字化け・意味の通らない文・翻訳が途中で英語のまま、など。
   severity は high（視聴者が読めば明らかにおかしいと分かる）か low（少し不自然な程度）。
   反応の原文（original）は他人の投稿なので校正しない（translation_ja と台本の文だけを見る）。問題がなければ空配列。
3. thumbnail: サムネイルの文字（thumb_lead と thumb_text の2行）とタイトル（title）が、出典の事実と一致しているか。thumb_quotes（反応の一言）が反応の中身を歪めていないか。サムネの2行だけを読んだ人が、出来事の結論を逆や別の意味に受け取りそうなら（例: 合併中止なのに「企業合併」だけ）misleading=true にする。
   大げさ・誤解を招く・出典にないことを言っている場合は減点し、誤解を招くなら misleading=true。0〜100点。

出力: {{"fit": {{"score": 0, "note": ""}},
 "typos": [{{"text": "問題のある箇所", "fix": "直した形", "severity": "high"}}],
 "thumbnail": {{"score": 0, "misleading": false, "note": ""}}}}

出典（見出しと概要）:
<<<
{source}
>>>

動画の文面:
<<<
{script}
>>>
"""


def qa_payload(news: NewsItem, s: Script) -> tuple[str, str]:
    source = f"{news.title}\n{news.summary}\n{news.body_text[:3000]}"
    body = {
        "title": s.title, "thumb_text": s.thumb_text, "thumb_lead": s.thumb_lead, "thumb_quotes": s.thumb_quotes, "hook": s.hook, "news_points": s.news_points,
        "reactions": [{"original": r.text[:400], "translation_ja": r.translation_ja, "point": r.point}
                      for r in s.reactions],
        "summary_line": s.summary_line, "point_summaries": s.point_summaries, "impact": s.impact,
    }
    return source, json.dumps(body, ensure_ascii=False, indent=1)


def _score(v) -> int:
    try:
        return max(0, min(100, int(round(float(v)))))
    except (TypeError, ValueError):
        return 0


def text_checks(result: dict) -> list[GateResult]:
    """LLM の採点（1〜3）を合否にする。"""
    if not isinstance(result, dict) or not isinstance(result.get("fit"), dict):
        return [GateResult("品質: 文面の採点", False, "採点結果が読めなかった")]
    fit = result.get("fit") if isinstance(result.get("fit"), dict) else {}
    th = result.get("thumbnail") if isinstance(result.get("thumbnail"), dict) else {}
    typos = [t for t in result.get("typos") or [] if isinstance(t, dict)]
    high = [t for t in typos if t.get("severity") == "high"]
    low = [t for t in typos if t.get("severity") != "high"]
    typo_score = max(0, 100 - 25 * len(high) - 5 * len(low))
    fit_score = _score(fit.get("score"))
    th_score = 0 if th.get("misleading") is True else _score(th.get("score"))
    typo_note = " / ".join(f"「{t.get('text', '')}」→「{t.get('fix', '')}」" for t in high[:3])
    return [
        _gate("題材と反応の一致", fit_score, PASS["fit"], fit.get("note", "")),
        _gate("誤字・不自然な表現", typo_score, PASS["typos"],
              f"重大{len(high)}件・軽微{len(low)}件" + (f" {typo_note}" if typo_note else "")),
        _gate("サムネ文字とニュースの一致", th_score, PASS["thumbnail"],
              ("誤解を招く " if th.get("misleading") is True else "") + str(th.get("note", ""))),
    ]


def _gate(name: str, score: int, need: int, note: str) -> GateResult:
    return GateResult(f"品質: {name}", score >= need, f"{score}/100点（合格{need}）{(' ' + note) if note else ''}".strip())


# ---------- 字幕（機械的な判定） ----------

def missing_glyphs(text: str, font_path: str) -> list[str]:
    """フォントに字形がなく豆腐（□）になる文字。字形がない文字は .notdef と同じ絵になることで判定する。"""
    f = ImageFont.truetype(font_path, 40)

    def shape(ch: str) -> bytes:
        im = Image.new("L", (64, 64))
        ImageDraw.Draw(im).text((8, 4), ch, font=f, fill=255)
        return im.tobytes()

    notdef = shape("\U000F0000")  # 私用領域の文字は必ず字形がない
    out = []
    for ch in dict.fromkeys(text):
        if ch.isspace() or ord(ch) < 0x20:
            continue
        if shape(ch) == notdef:
            out.append(ch)
    return out


def subtitle_checks(segs, font_path: str, overflow: list[str]) -> GateResult:
    """segs の画面の文に、豆腐・空の字幕・パネルからのはみ出しがないか。"""
    problems = []
    texts = [getattr(sg, "screen_text", "") or sg.narration for sg in segs]
    tofu = missing_glyphs("".join(texts), font_path)
    if tofu:
        problems.append(f"表示できない文字 {''.join(tofu[:8])}")
    empty = [sg.kind for sg in segs if sg.kind in ("hook", "news", "summary") and not sg.narration.strip()]
    if empty:
        problems.append(f"空の字幕 {len(empty)}件")
    if overflow:
        problems.append(f"パネルからはみ出す反応 {len(overflow)}件")
    score = max(0, 100 - 35 * len(problems))
    return _gate("字幕の崩れ", score, PASS["subtitles"], " / ".join(problems))


# ---------- 声（機械的な判定） ----------

def wav_rms(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        if w.getsampwidth() != 2:
            return 1.0  # 想定外の形式は判定しない
        a = array.array("h", w.readframes(w.getnframes()))
    if not a:
        return 0.0
    return (sum(x * x for x in a[:: max(1, len(a) // 20000)]) / len(a[:: max(1, len(a) // 20000)])) ** 0.5


SPOKEN = re.compile(r"[^\s、。，．・：；？！「」『』（）()\[\]【】…—\-~〜!?,.:;\"'“”’]")


def voice_checks(segs, wavs: list[Path], durations: list[float], video_seconds: float, planned_seconds: float,
                 real_voice: bool) -> GateResult:
    """読み上げの長さが文字数に見合うか、無音でないか、映像と音声の長さが合うか。"""
    problems = []
    for sg, wav, d in zip(segs, wavs, durations):
        n = len(SPOKEN.findall(sg.narration))
        if not n or not real_voice:
            continue
        rate = n / max(d, 0.01)  # 1秒あたりの文字数（VOICEVOX 1.15倍速でおよそ 6〜10字）
        if rate > 16:
            problems.append(f"読み飛ばしの疑い（{sg.narration[:12]}… {rate:.0f}字/秒）")
        elif rate < 1.5 and d > 3:
            problems.append(f"間延び・崩れの疑い（{sg.narration[:12]}… {d:.1f}秒）")
        elif wav_rms(wav) < 30:
            problems.append(f"無音（{sg.narration[:12]}…）")
    if abs(video_seconds - planned_seconds) > 1.5:
        problems.append(f"映像と音声の長さのずれ {video_seconds - planned_seconds:+.1f}秒")
    score = max(0, 100 - 35 * len(problems))
    return _gate("声の崩れ", score, PASS["voice"], " / ".join(problems[:4]))
