"""その日に何本目まで作ってよいかの判定（1日 DAILY_VIDEOS 本、既定10本）。

GitHub Actions の定時実行は数時間遅れたり飛ばされたりするので、6〜24時（JST）に毎時起動し、
「今の時刻までに出しておくべき本数」に届いていないときだけ1本作る。
遅れた分は次の起動で取り戻し、1日の本数は上限を超えない。
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
START_HOUR, END_HOUR = 6, 24  # 投稿する時間帯（JST）。終了時は含まない
DEFAULT_DAILY = 10


def daily_target() -> int:
    try:
        return max(0, int(os.environ.get("DAILY_VIDEOS") or DEFAULT_DAILY))
    except ValueError:
        return DEFAULT_DAILY


def allowed_by(now: datetime, target: int) -> int:
    """今の時刻までに出してよい本数（時間帯の中で均等に配る）。"""
    now = now.astimezone(JST)
    if not (START_HOUR <= now.hour < END_HOUR) or target <= 0:
        return 0
    minutes = (now.hour - START_HOUR) * 60 + now.minute
    window = (END_HOUR - START_HOUR) * 60
    return min(target, 1 + target * minutes // window)


def status(ledger_dir: Path, now: datetime | None = None, target: int | None = None) -> dict:
    now = (now or datetime.now(JST)).astimezone(JST)
    target = daily_target() if target is None else target
    today = now.strftime("%Y-%m-%d")
    done, tries = set(), set()
    for f in (ledger_dir / "runs").glob(f"{now.strftime('%Y-%m')}/*.json"):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        rid = d.get("run_id", "")
        # 試作（dry-run）はアップロードしないので、その日の本数にも試行回数にも数えない
        if not rid.startswith(today) or d.get("mode") == "dry-run":
            continue
        tries.add(rid)
        if d.get("status") in ("uploaded", "rendered"):
            done.add(rid)
    allowed = allowed_by(now, target)
    max_tries = target * 2 + 2  # 失敗続きの日に Actions の時間を使い切らないための上限
    due = len(done) < allowed and len(tries) < max_tries
    return {"target": target, "allowed": allowed, "done": len(done), "tries": len(tries), "due": due}
