"""読み上げの声の割り当て（すべて VOICEVOX の無料・商用可の声。使った声は全部クレジットに書く）。

- ニュースの読み上げ・まとめ: ナレーター1人（青山龍星）
- 反応: 投稿ごとに別の声。同じ声が続かないように回し、動画ごとに順番を変える
- 反応用の声は、各キャラクターの利用規約で「政治・宗教目的の利用禁止」などの縛りが強い声（ずんだもん等）を避けて選んだ。
  政治の話題のニュースや反応も扱うため。規約は変わることがあるので、追加・変更の前に公式の規約を確認する。
"""
from __future__ import annotations

import hashlib

NARRATOR = "青山龍星"
REACTION_VOICES = ["春日部つむぎ", "冥鳴ひまり", "玄野武宏", "白上虎太郎", "No.7", "WhiteCUL"]


def reaction_voices(n: int, seed: str, pool: list[str] | None = None) -> list[str]:
    """n件の反応に声を割り当てる。隣り合う反応は必ず別の声、ナレーターとも別。"""
    pool = list(pool or REACTION_VOICES)
    if not pool:
        return [NARRATOR] * n
    start = int(hashlib.sha1(seed.encode()).hexdigest(), 16) % len(pool)
    order = pool[start:] + pool[:start]
    return [order[i % len(order)] for i in range(n)]


def credit_line(voices: list[str]) -> str:
    used = list(dict.fromkeys([NARRATOR, *voices]))
    return "VOICEVOX:" + "、VOICEVOX:".join(used)
