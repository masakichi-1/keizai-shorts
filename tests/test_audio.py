import numpy as np

from keizai_shorts import audio


def test_bgm_length_range_and_variation():
    for st in audio.STYLES:
        a, info_a = audio.make_bgm(12.0, "news-a", st)
        assert len(a) == int(12.0 * audio.SR) and np.max(np.abs(a)) <= 1.0 and info_a["style"] == st
    seen = {tuple(sorted(audio.make_bgm(4.0, f"n{i}")[1].items(), key=str)).__repr__() for i in range(12)}
    assert len(seen) > 1  # ニュースごとに曲が変わる


def test_sfx_placed_at_scene_starts():
    tr = audio.make_sfx([("hook", ""), ("reaction", "jp"), ("summary", "")], [0.0, 3.0, 6.0], 8.0, "x")
    rms = lambda t: np.sqrt(np.mean(tr[int(t * audio.SR): int((t + 0.1) * audio.SR)] ** 2))
    assert rms(3.0) > 0.01 and rms(2.5) < 1e-3 and rms(6.15) > 0.01
