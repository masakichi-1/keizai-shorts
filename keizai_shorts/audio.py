"""BGMと効果音を、このリポジトリのコードだけで毎回生成してミックスする。

外部の音源ファイルは一切使わない（Content ID の誤検知やライセンス違反を避けるため）。
生成される音はすべてこのコードの出力で、CC0 として扱う（AUDIO_LICENSE.md）。

- BGM: 明るめのループ（Karplus-Strong のはじき音アルペジオ＋ベース＋軽いドラム）。
  ニュースごとにテンポ・キー・コード進行を変え、毎回同じ曲にならないようにする。
- 効果音: タイトルの「ジャン」、場面転換の「シュッ」、反応カードの「ポン」、まとめの「チーン」。
- ミックス: ナレーションが鳴っている間は BGM を自動で下げる（サイドチェイン・ダッキング）。
"""
from __future__ import annotations

import hashlib
import subprocess
import wave
from pathlib import Path

import numpy as np

SR = 44100
NOTE_A4 = 440.0

def midi_hz(m: float) -> float:
    return NOTE_A4 * 2 ** ((m - 69) / 12)


def _env(n: int, attack: float, decay: float) -> np.ndarray:
    t = np.arange(n) / SR
    a = np.clip(t / max(attack, 1e-4), 0, 1)
    return a * np.exp(-t / max(decay, 1e-4))


def pluck(freq: float, seconds: float, rng: np.random.Generator, damping: float = 0.996) -> np.ndarray:
    """Karplus-Strong のはじき音（ウクレレ／ピチカート風）。周期ごとにまとめて計算する。"""
    n = int(seconds * SR)
    period = max(2, int(SR / freq))
    buf = rng.uniform(-1, 1, period)
    out = np.empty(n)
    pos = 0
    while pos < n:
        k = min(period, n - pos)
        out[pos:pos + k] = buf[:k]
        buf = damping * 0.5 * (buf + np.roll(buf, -1))
        pos += k
    return out * _env(n, 0.002, seconds * 0.6)


def tri(freq: float, seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return 2 * np.abs(2 * ((t * freq) % 1) - 1) - 1


def kick(seconds: float = 0.25) -> np.ndarray:
    n = int(seconds * SR)
    t = np.arange(n) / SR
    f = 50 + 90 * np.exp(-t * 30)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * np.exp(-t * 14)


def noise_hit(seconds: float, decay: float, rng: np.random.Generator, hp: bool = True) -> np.ndarray:
    n = int(seconds * SR)
    x = rng.uniform(-1, 1, n)
    if hp:
        x = np.diff(x, prepend=0)  # 1次ハイパス（ハイハット風）
    return x * np.exp(-np.arange(n) / SR / decay)


def _add(dst: np.ndarray, src: np.ndarray, at: int, gain: float):
    if at >= len(dst):
        return
    end = min(len(dst), at + len(src))
    dst[at:end] += gain * src[: end - at]


# ---------- 楽しげなBGM（3スタイル） ----------

STYLES = ("pop", "chip", "skip")
STYLE_NAMES = {"pop": "ポップ（四つ打ち・明るいシンセ）", "chip": "8bitゲーム風", "skip": "ウクレレ・スキップ"}
STYLE_TEMPO = {"pop": (138, 148), "chip": (150, 162), "skip": (120, 130)}
# 明るい長調の進行（1小節1コード、8小節）。(ルートの半音, 長三和音か)
PROGS = [
    [(0, 1), (7, 1), (9, 0), (4, 0), (5, 1), (0, 1), (5, 1), (7, 1)],  # カノン風
    [(0, 1), (5, 1), (7, 1), (0, 1), (0, 1), (5, 1), (7, 1), (7, 1)],  # I-IV-V-I
    [(5, 1), (7, 1), (4, 0), (9, 0), (5, 1), (7, 1), (0, 1), (0, 1)],  # 王道進行
    [(0, 1), (9, 0), (5, 1), (7, 1), (0, 1), (9, 0), (5, 1), (7, 1)],  # I-vi-IV-V
]
KEYS = [60, 62, 65, 67, 57]  # C D F G A（中央付近）
MAJOR_PENTA = [0, 2, 4, 7, 9]


def _lowpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    """FFTで一括ローパス（ループ不要で速い）。"""
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X *= 1 / np.sqrt(1 + (f / cutoff) ** 4)
    return np.fft.irfft(X, len(x))


def _highpass(x: np.ndarray, cutoff: float) -> np.ndarray:
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(len(x), 1 / SR)
    X *= 1 / np.sqrt(1 + (cutoff / np.maximum(f, 1)) ** 4)
    return np.fft.irfft(X, len(x))


def saw(freq: float, seconds: float, detune: float = 0.0, max_h: int = 40) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    f = freq * (1 + detune)
    out = np.zeros_like(t)
    for k in range(1, max(2, min(max_h, int(16000 / f)))):  # 帯域制限したノコギリ波
        out += np.sin(2 * np.pi * k * f * t + k) / k
    return out * 0.6


def pulse(freq: float, seconds: float, duty: float = 0.25, vibrato: float = 0.0) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    ph = np.cumsum(freq * (1 + vibrato * np.sin(2 * np.pi * 6 * t) * np.clip(t * 4 - 0.4, 0, 1))) / SR
    return np.where((ph % 1) < duty, 1.0, -1.0) * 0.5


def bell(freq: float, seconds: float) -> np.ndarray:
    t = np.arange(int(seconds * SR)) / SR
    return sum(a * np.sin(2 * np.pi * freq * r * t) * np.exp(-t * d)
               for r, a, d in [(1, 1.0, 4), (2.76, 0.4, 7), (5.4, 0.2, 11), (2.0, 0.25, 5)])


def snare(rng, seconds: float = 0.2) -> np.ndarray:
    n = int(seconds * SR)
    t = np.arange(n) / SR
    tone = np.sin(2 * np.pi * 190 * t) * np.exp(-t * 30)
    return (0.6 * _highpass(rng.uniform(-1, 1, n), 1200) * np.exp(-t * 22) + 0.5 * tone)


def clap(rng) -> np.ndarray:
    n = int(0.18 * SR)
    t = np.arange(n) / SR
    env = sum(np.exp(-np.clip(t - d, 0, None) * 60) * (t >= d) for d in (0, 0.01, 0.022)) + np.exp(-t * 18) * 0.5
    return _highpass(rng.uniform(-1, 1, n), 900) * env * 0.6


def hat(rng, open_: bool = False) -> np.ndarray:
    n = int((0.25 if open_ else 0.05) * SR)
    t = np.arange(n) / SR
    return _highpass(rng.uniform(-1, 1, n), 7000) * np.exp(-t * (12 if open_ else 70))


def tamb(rng) -> np.ndarray:
    n = int(0.12 * SR)
    t = np.arange(n) / SR
    jingle = sum(np.sin(2 * np.pi * f * t) for f in (5200, 6800, 8100)) * 0.2
    return (_highpass(rng.uniform(-1, 1, n), 5000) + jingle) * np.exp(-t * 35)


class Track:
    def __init__(self, n: int):
        self.L = np.zeros(n)
        self.R = np.zeros(n)

    def add(self, x: np.ndarray, t: float, gain: float, pan: float = 0.0):
        at = int(t * SR)
        if at >= len(self.L) or at < 0:
            return
        end = min(len(self.L), at + len(x))
        self.L[at:end] += gain * (1 - max(0.0, pan)) * x[: end - at]
        self.R[at:end] += gain * (1 + min(0.0, pan)) * x[: end - at]


def _melody(rng, prog, key: int, bars: int, steps_per_bar: int = 8) -> list[tuple[float, int, float]]:
    """覚えやすいよう AABA' 形式で、2小節のモチーフを繰り返すメロディを作る。(拍位置, MIDI, 長さ[拍])"""
    rhythms = [
        [1, 0, 1, 1, 0, 1, 1, 0], [1, 1, 0, 1, 1, 0, 1, 0], [1, 0, 1, 0, 1, 1, 1, 0],
        [1, 1, 1, 0, 1, 0, 1, 1], [0, 1, 1, 0, 1, 1, 0, 1],
    ]
    penta = [key + 12 + o + 12 * octv for octv in (0, 1) for o in MAJOR_PENTA]

    def motif(bar_chords):
        notes = []
        prev = rng.integers(2, 6)
        for b, (deg, major) in enumerate(bar_chords):
            r = rhythms[rng.integers(len(rhythms))]
            chord = {(key + 12 + deg + c) % 12 for c in (0, 4 if major else 3, 7)}
            for i, on in enumerate(r):
                if not on:
                    continue
                step = int(rng.choice([-2, -1, -1, 0, 1, 1, 2]))
                prev = int(np.clip(prev + step, 0, len(penta) - 1))
                if i in (0, 4):  # 強拍はコードトーンに寄せる
                    cand = [j for j in range(len(penta)) if penta[j] % 12 in chord]
                    if cand:
                        prev = min(cand, key=lambda j: abs(j - prev))
                nxt = next((k for k in range(i + 1, steps_per_bar) if r[k]), steps_per_bar)
                notes.append((b * 4 + i * 0.5, penta[prev], (nxt - i) * 0.5))
        return notes

    a = motif(prog[0:2])
    b_ = motif(prog[2:4])
    out = []
    for phrase, src in enumerate([a, a, b_, a]):
        base = phrase * 8
        for beat, m, d in src:
            out.append((base + beat, m, d))
    # 最後の小節は主音で終わらせる
    out = [x for x in out if x[0] < bars * 4 - 4] + [(bars * 4 - 4, key + 12, 2.0)]
    return out


def bgm_tempo(seed: str, style: str) -> int:
    h = int(hashlib.sha1((seed + style).encode()).hexdigest(), 16)
    lo, hi = STYLE_TEMPO[style]
    return lo + h % (hi - lo + 1)


def make_bgm(seconds: float, seed: str, style: str = "pop") -> tuple[np.ndarray, dict]:
    if style not in STYLES:
        style = "pop"
    h = int(hashlib.sha1((seed + style).encode()).hexdigest(), 16)
    rng = np.random.default_rng(h % (2**32))
    bpm = bgm_tempo(seed, style)
    beat = 60 / bpm
    key = KEYS[(h // 13) % len(KEYS)]
    prog8 = PROGS[(h // 97) % len(PROGS)]
    bars = 16
    prog = prog8 + prog8
    n_loop = int(bars * 4 * beat * SR)
    tr = Track(n_loop)
    swing = style == "skip"

    def pos(bar: int, beat_in_bar: float) -> float:
        whole, frac = divmod(beat_in_bar, 1)
        if swing and abs(frac - 0.5) < 1e-6:
            frac = 2 / 3
        return (bar * 4 + whole + frac) * beat

    # --- ドラム ---
    for bar in range(bars):
        fill = bar % 8 == 7
        for b in range(4):
            if style == "pop":
                tr.add(kick(), pos(bar, b), 0.9)
                tr.add(hat(rng, open_=True), pos(bar, b + 0.5), 0.18, 0.3)
                for q in (0, 0.25, 0.75):
                    tr.add(hat(rng), pos(bar, b + q), 0.12, -0.3)
                if b in (1, 3):
                    tr.add(clap(rng), pos(bar, b), 0.55)
            elif style == "chip":
                if b in (0, 2) or (b == 3 and bar % 2):
                    tr.add(tri(110, 0.12) * _env(int(0.12 * SR), 0.001, 0.04), pos(bar, b), 0.8)
                if b in (1, 3):
                    tr.add(hat(rng, open_=True) * 1.5, pos(bar, b), 0.35)
                tr.add(hat(rng), pos(bar, b + 0.5), 0.15)
            else:  # skip
                if b in (0, 2):
                    tr.add(kick(), pos(bar, b), 0.75)
                if b in (1, 3):
                    tr.add(clap(rng), pos(bar, b), 0.5)
                tr.add(tamb(rng), pos(bar, b + 0.5), 0.22, 0.4)
                tr.add(tamb(rng), pos(bar, b), 0.1, 0.4)
        if fill:  # 8小節ごとにフィル
            for k in range(4):
                tr.add(snare(rng), pos(bar, 3 + k * 0.25), 0.35 + k * 0.08)

    # --- コード・ベース ---
    pad = np.zeros(n_loop)
    for bar, (deg, major) in enumerate(prog):
        root = key - 12 + deg
        tones = [0, 4 if major else 3, 7]
        if style == "pop":
            for e in range(8):  # 8分のオクターブ跳ねベース
                m = root - 12 + (12 if e % 2 else 0)
                x = saw(midi_hz(m), beat * 0.45, max_h=12) * _env(int(beat * 0.45 * SR), 0.003, beat * 0.3)
                tr.add(_lowpass(x, 900), pos(bar, e * 0.5), 0.45)
            for v, det in ((0, -0.004), (0, 0.004)):
                for t_ in tones + [12]:
                    x = saw(midi_hz(key + deg + t_), 4 * beat, det, max_h=10)
                    at = int(pos(bar, 0) * SR)
                    pad[at:at + len(x)] += x[: max(0, min(len(x), n_loop - at))] * 0.12
        elif style == "chip":
            for e in range(8):
                m = root - 12 + (7 if e % 4 == 2 else 0) + (12 if e % 2 else 0)
                tr.add(tri(midi_hz(m), beat * 0.45) * 0.9, pos(bar, e * 0.5), 0.45)
            arp = [0, 1, 2, 1] * 4
            for k, idx in enumerate(arp):  # 16分のアルペジオ
                m = key + deg + tones[idx]
                x = pulse(midi_hz(m), beat * 0.22, 0.125) * _env(int(beat * 0.22 * SR), 0.001, 0.05)
                tr.add(x, pos(bar, k * 0.25), 0.12, -0.4)
        else:  # skip: ウクレレのストローク＋ピチカートのベース
            for b in range(4):
                for o in (0, 0.5):
                    for j, t_ in enumerate(tones + [12]):
                        x = pluck(midi_hz(key + deg + t_), beat * 0.6, rng)
                        tr.add(x, pos(bar, b + o) + j * 0.012, 0.22 if o == 0 else 0.15, -0.35)
                bm = root - 12 + (7 if b % 2 else 0)
                tr.add(pluck(midi_hz(bm), beat * 0.8, rng, 0.99) * 1.4, pos(bar, b), 0.5)
    if style == "pop":
        pad = _lowpass(pad, 2500)
        # キックに合わせて音量が沈む「ポンプ」効果
        ph = (np.arange(n_loop) / SR) % beat / beat
        pad *= 0.35 + 0.65 * np.clip(ph * 3, 0, 1)
        tr.add(pad, 0, 0.5, -0.2)
        tr.add(pad, 0.012, 0.5, 0.2)

    # --- メロディ ---
    mel = _melody(rng, prog8, key, 8)
    for loop_i in range(2):
        for b, m, d in mel:
            t0 = pos(0, b + loop_i * 32)
            dur = max(0.15, d * beat * 0.9)
            if style == "pop":
                x = pluck(midi_hz(m + 12), dur + 0.3, rng, 0.998) * 0.8 + bell(midi_hz(m + 12), dur + 0.3) * 0.25
            elif style == "chip":
                x = pulse(midi_hz(m + 12), dur, 0.25, vibrato=0.006) * _env(int(dur * SR), 0.002, dur * 2)
            else:
                x = bell(midi_hz(m + 24), dur + 0.4) * 0.6
            tr.add(x, t0, 0.5, 0.15)
            # 3/4拍遅れのエコー
            tr.add(x * 0.35, t0 + beat * 0.75, 0.5, -0.4)

    stereo = np.stack([tr.L, tr.R], axis=1)
    stereo = np.tanh(stereo / (np.max(np.abs(stereo)) + 1e-9) * 1.6)  # 軽いサチュレーション
    n = int(seconds * SR)
    reps = int(np.ceil(n / n_loop))
    out = np.tile(stereo, (reps, 1))[:n]
    fade = min(n, int(1.2 * SR))
    out[-fade:] *= np.linspace(1, 0, fade)[:, None]
    out /= max(1e-6, np.max(np.abs(out)))
    names = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
    return out * 0.85, {"style": style, "bpm": bpm, "key": names[key % 12], "progression": [d for d, _ in prog8]}


# ---------- 効果音 ----------

def sfx_pop(high: bool = False) -> np.ndarray:
    n = int(0.09 * SR)
    t = np.arange(n) / SR
    f0, f1 = (1300, 600) if high else (900, 420)
    f = f1 + (f0 - f1) * np.exp(-t * 45)
    return np.sin(2 * np.pi * np.cumsum(f) / SR) * _env(n, 0.001, 0.035)


def sfx_whoosh(rng: np.random.Generator, seconds: float = 0.35) -> np.ndarray:
    n = int(seconds * SR)
    x = rng.uniform(-1, 1, n)
    # カットオフを上げてから下げる1次ローパス（シュッという風切り音）
    cut = np.sin(np.linspace(0, np.pi, n)) * 0.35 + 0.02
    y = np.empty(n)
    acc = 0.0
    for i in range(n):
        acc += cut[i] * (x[i] - acc)
        y[i] = acc
    return y * np.sin(np.linspace(0, np.pi, n)) ** 2 * 2.2


def sfx_ding() -> np.ndarray:
    n = int(1.0 * SR)
    t = np.arange(n) / SR
    out = sum(a * np.sin(2 * np.pi * f * t) * np.exp(-t * d)
              for f, a, d in [(1318.5, 1.0, 3.5), (2637, 0.45, 5), (3955, 0.2, 7), (1975.5, 0.3, 4)])
    return out * _env(n, 0.002, 10)


def sfx_stab(root_midi: int = 60) -> np.ndarray:
    n = int(0.35 * SR)
    t = np.arange(n) / SR
    out = np.zeros(n)
    for m in (root_midi, root_midi + 4, root_midi + 7, root_midi + 12):
        out += np.sign(np.sin(2 * np.pi * midi_hz(m) * t)) * 0.25
    out = np.convolve(out, np.ones(8) / 8, mode="same")  # 角を丸める
    return out * _env(n, 0.003, 0.12)


def make_sfx(kinds: list[tuple[str, str]], starts: list[float], seconds: float, seed: str) -> np.ndarray:
    rng = np.random.default_rng(int(hashlib.sha1((seed + "sfx").encode()).hexdigest(), 16) % (2**32))
    track = np.zeros(int(seconds * SR))
    for (kind, side), t0 in zip(kinds, starts):
        at = int(t0 * SR)
        if kind == "hook":
            _add(track, sfx_whoosh(rng), at, 0.5)
            _add(track, sfx_stab(), at + int(0.12 * SR), 0.55)
        elif kind in ("news", "point"):
            _add(track, sfx_whoosh(rng, 0.3), at, 0.45)
        elif kind == "reaction":
            _add(track, sfx_pop(high=(side == "overseas")), at, 0.6)
        elif kind == "summary":
            _add(track, sfx_whoosh(rng, 0.3), at, 0.35)
            _add(track, sfx_ding(), at + int(0.15 * SR), 0.45)
    return track


def write_wav(path: Path, x: np.ndarray) -> Path:
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16)
    stereo = pcm if pcm.ndim == 2 else np.repeat(pcm[:, None], 2, axis=1)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes(stereo.tobytes())
    return path


def mix(video_in: Path, video_out: Path, kinds: list[tuple[str, str]], durations: list[float],
        seed: str, style: str = "pop", bgm_volume: float = 0.16, sfx_volume: float = 0.7) -> dict:
    """ナレーション入りの動画に BGM（ダッキングあり）と効果音を重ねる。映像は再エンコードしない。"""
    total = float(sum(durations))
    starts = list(np.cumsum([0.0] + durations[:-1]))
    bgm, info = make_bgm(total, seed, style)
    sfx = make_sfx(kinds, starts, total, seed)
    bgm_path = write_wav(video_out.parent / "bgm.wav", bgm)
    sfx_path = write_wav(video_out.parent / "sfx.wav", sfx)
    fc = (
        f"[1:a]volume={bgm_volume}[b];"
        "[0:a]asplit=2[v][key];"
        # 声がある間は BGM を約 -10dB 下げる
        "[b][key]sidechaincompress=threshold=0.015:ratio=10:attack=15:release=400:makeup=1[bd];"
        f"[2:a]volume={sfx_volume}[s];"
        "[v][bd][s]amix=inputs=3:normalize=0:duration=first,alimiter=limit=0.95[a]"
    )
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(video_in), "-i", str(bgm_path), "-i", str(sfx_path),
         "-filter_complex", fc, "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
         "-movflags", "+faststart", str(video_out)],
        check=True,
    )
    return {**info, "source": "generated-in-repo (CC0)", "bgm_volume": bgm_volume}
