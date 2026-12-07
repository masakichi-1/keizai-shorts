import wave
from pathlib import Path

from keizai_shorts import qa
from keizai_shorts.config import find_font
from keizai_shorts.render import Segment, drawable


def test_text_checks_scores_and_thresholds():
    ok = qa.text_checks({"fit": {"score": 92}, "typos": [{"text": "a", "fix": "b", "severity": "low"}],
                         "thumbnail": {"score": 88, "misleading": False}})
    assert all(g.passed for g in ok) and len(ok) == 3
    bad = qa.text_checks({"fit": {"score": 50, "note": "別の会社の話"},
                          "typos": [{"text": "利上げを決定しした", "fix": "利上げを決定した", "severity": "high"}] * 2,
                          "thumbnail": {"score": 90, "misleading": True}})
    assert [g.passed for g in bad] == [False, False, False]
    assert "利上げを決定しした" in bad[1].detail


def test_text_checks_broken_reply_fails_safe():
    assert not any(g.passed for g in qa.text_checks("nonsense"))
    assert not any(g.passed for g in qa.text_checks({"typos": []}))


def test_emoji_is_removed_from_screen_only():
    f = find_font("")
    assert qa.missing_glyphs("円安😂", f) == ["😂"]
    assert drawable("円安やばい😂😂", f) == "円安やばい"


def _wav(path: Path, seconds: float, amp: int) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        n = int(24000 * seconds)
        w.writeframes(b"".join((amp if i % 2 else -amp).to_bytes(2, "little", signed=True) for i in range(n)))
    return path


def test_voice_checks(tmp_path):
    seg = Segment("news", tmp_path / "x.png", "日銀が政策金利を引き上げました", 1.6)
    good = _wav(tmp_path / "g.wav", 2.0, 3000)
    assert qa.voice_checks([seg], [good], [2.0], 10.0, 10.2, real_voice=True).passed
    # 15文字を0.3秒で読み終わる＝読み飛ばし
    assert not qa.voice_checks([seg], [good], [0.3], 10.0, 10.0, real_voice=True).passed
    silent = _wav(tmp_path / "s.wav", 2.0, 0)
    assert not qa.voice_checks([seg], [silent], [2.0], 10.0, 10.0, real_voice=True).passed
    # 映像と音声の長さが大きくずれる
    assert not qa.voice_checks([seg], [good], [2.0], 14.0, 10.0, real_voice=True).passed


def test_subtitle_checks(tmp_path):
    f = find_font("")
    ok = Segment("news", tmp_path / "x.png", "円安が進んだ", 1.6)
    assert qa.subtitle_checks([ok], f, []).passed
    tofu = Segment("reaction", tmp_path / "x.png", "", 2.2, screen_text="すごい😂")
    assert not qa.subtitle_checks([ok, tofu], f, ["長すぎる反応"]).passed
