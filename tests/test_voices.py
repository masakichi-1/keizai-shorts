from keizai_shorts.voices import NARRATOR, REACTION_VOICES, credit_line, reaction_voices


def test_neighbouring_reactions_use_different_voices():
    v = reaction_voices(10, "news-1")
    assert len(v) == 10 and all(a != b for a, b in zip(v, v[1:]))
    assert NARRATOR not in v and set(v) <= set(REACTION_VOICES)


def test_order_changes_per_video_but_is_stable():
    assert reaction_voices(3, "a") == reaction_voices(3, "a")
    starts = {reaction_voices(1, f"n{i}")[0] for i in range(30)}
    assert len(starts) > 1


def test_credit_lists_every_voice_once():
    line = credit_line(["春日部つむぎ", "冥鳴ひまり", "春日部つむぎ"])
    assert line == "VOICEVOX:青山龍星、VOICEVOX:春日部つむぎ、VOICEVOX:冥鳴ひまり"


def test_tts_resolves_voice_names(monkeypatch):
    from keizai_shorts import tts

    class R:
        ok = True

        def raise_for_status(self):
            pass

        def json(self):
            return [{"name": "春日部つむぎ", "styles": [{"name": "ノーマル", "id": 8}]},
                    {"name": "白上虎太郎", "styles": [{"name": "わーい", "id": 32}, {"name": "ふつう", "id": 12}]}]
    monkeypatch.setattr(tts.requests, "get", lambda url, **k: R())
    v = tts.VoiceVox("http://x", 13, allow_silent_fallback=True)
    assert v.speaker_for("春日部つむぎ") == 8 and v.speaker_for("白上虎太郎") == 12
    assert v.speaker_for("") == 13 and v.speaker_for("いない声") == 13
