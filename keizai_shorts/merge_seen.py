"""台帳 seen.json の衝突を解く（同時に走った実行の記録を両方残す）。

使い方: python -m keizai_shorts.merge_seen a.json b.json > ledger/seen.json
同じニュースの記録が両方にあれば、updated_at が新しい方を使い、試行回数は大きい方を取る。
"""
from __future__ import annotations

import json
import sys


def merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        cur = out.get(k)
        if cur is None:
            out[k] = v
            continue
        newer = v if str(v.get("updated_at", "")) >= str(cur.get("updated_at", "")) else cur
        out[k] = {**newer, "attempts": max(int(cur.get("attempts", 0)), int(v.get("attempts", 0)))}
    return out


if __name__ == "__main__":
    a, b = (json.load(open(p, encoding="utf-8")) for p in sys.argv[1:3])
    print(json.dumps(merge(a, b), ensure_ascii=False, indent=2, sort_keys=True))
