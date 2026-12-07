"""音声合成。VOICEVOX（無料・商用可、クレジット表記が必要）を使う。

VOICEVOX エンジンに繋がらないときは、dry-run に限り無音で代用する（読み上げ時間は文字数から推定）。
"""
from __future__ import annotations

import logging
import subprocess
import wave
from pathlib import Path

import requests

log = logging.getLogger(__name__)
CHARS_PER_SEC = 7.5


class TTSUnavailable(RuntimeError):
    pass


def wav_duration(path: Path) -> float:
    with wave.open(str(path), "rb") as w:
        return w.getnframes() / float(w.getframerate())


def silent_wav(path: Path, seconds: float) -> Path:
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "anullsrc=r=24000:cl=mono",
         "-t", f"{seconds:.2f}", str(path)],
        check=True,
    )
    return path


PAUSE_MAX = 0.12  # 読点などの間（秒）。既定の0.3秒前後はニュース動画には長い


def shorten_pauses(query: dict, max_pause: float = PAUSE_MAX, scale: float = 0.4) -> dict:
    """VOICEVOX の audio_query の句読点の間を短くする（エンジンの版によらず効く方法）。"""
    if "pauseLengthScale" in query:
        query["pauseLengthScale"] = scale
    for ap in query.get("accent_phrases", []):
        pm = ap.get("pause_mora")
        if pm and pm.get("vowel_length") is not None:
            pm["vowel_length"] = min(pm["vowel_length"] * scale, max_pause)
    return query


class VoiceVox:
    def __init__(self, url: str, speaker: int, allow_silent_fallback: bool):
        self.url = url.rstrip("/")
        self.speaker = speaker
        self.fallback = allow_silent_fallback
        self.available = self._ping()
        self.voices: dict[str, int] = self._speakers() if self.available else {}
        if not self.available and not self.fallback:
            raise TTSUnavailable(f"VOICEVOX エンジンに接続できません: {self.url}")
        if not self.available:
            log.warning("VOICEVOX なし: dry-run のため無音で代用します")

    def _ping(self) -> bool:
        try:
            return requests.get(f"{self.url}/version", timeout=3).ok
        except requests.RequestException:
            return False

    def _speakers(self) -> dict[str, int]:
        """キャラクター名 → 最初のスタイル（ノーマル）の ID。"""
        try:
            r = requests.get(f"{self.url}/speakers", timeout=10)
            r.raise_for_status()
        except requests.RequestException as exc:
            log.warning("VOICEVOX speakers failed: %s", exc)
            return {}
        out = {}
        for sp in r.json():
            styles = sp.get("styles") or []
            normal = next((st for st in styles if st.get("name") in ("ノーマル", "ふつう")), styles[0] if styles else None)
            if normal:
                out[sp.get("name", "")] = int(normal["id"])
        return out

    def speaker_for(self, voice: str) -> int:
        return self.voices.get(voice, self.speaker) if voice else self.speaker

    def has_voice(self, voice: str) -> bool:
        return voice in self.voices

    def synth(self, text: str, path: Path, speed: float = 1.15, voice: str = "") -> float:
        if not text.strip():
            return wav_duration(silent_wav(path, 0.3))
        if not self.available:
            return wav_duration(silent_wav(path, max(1.0, len(text) / CHARS_PER_SEC)))
        speaker = self.speaker_for(voice)
        q = requests.post(f"{self.url}/audio_query", params={"text": text, "speaker": speaker}, timeout=60)
        q.raise_for_status()
        query = q.json()
        shorten_pauses(query)
        query["speedScale"] = speed
        query["prePhonemeLength"] = 0.02
        query["postPhonemeLength"] = 0.06
        a = requests.post(f"{self.url}/synthesis", params={"speaker": speaker}, json=query, timeout=120)
        a.raise_for_status()
        path.write_bytes(a.content)
        return wav_duration(path)
