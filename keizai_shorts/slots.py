"""投稿枠（朝・夕）の判定。

GitHub Actions の定時実行は数時間遅れたり飛ばされたりするので、枠の時間帯に何度か起動し、
「この枠でまだ1本も出していない」ときだけ制作する。1日最大2本（朝1・夕1）は変わらない。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

JST = timezone(timedelta(hours=9))
# (名前, 開始時, 終了時) JST。終了時は含まない
SLOTS = (("morning", 6, 12), ("evening", 17, 24))
MAX_TRIES_PER_SLOT = 3  # 1つの枠で制作を試す回数の上限（Actions の無料枠を使い切らないため）


def current_slot(now: datetime | None = None) -> str | None:
    h = (now or datetime.now(JST)).astimezone(JST).hour
    for name, start, end in SLOTS:
        if start <= h < end:
            return name
    return None


def _slot_of(run_id: str) -> tuple[str, str | None]:
    """run_id（JSTの 2026-12-07T183012）→ (日付, 枠名)"""
    try:
        t = datetime.strptime(run_id[:17], "%Y-%m-%dT%H%M%S")
    except ValueError:
        return "", None
    return t.strftime("%Y-%m-%d"), current_slot(t.replace(tzinfo=JST))


def status(ledger_dir: Path, now: datetime | None = None) -> dict:
    now = (now or datetime.now(JST)).astimezone(JST)
    slot = current_slot(now)
    today = now.strftime("%Y-%m-%d")
    done, tries = False, set()
    for f in (ledger_dir / "runs").glob(f"{now.strftime('%Y-%m')}/*.json"):
        try:
            d = json.loads(f.read_text())
        except Exception:
            continue
        day, s = _slot_of(d.get("run_id", ""))
        if day != today or s != slot or slot is None:
            continue
        tries.add(d["run_id"])
        if d.get("status") in ("uploaded", "rendered"):
            done = True
    due = slot is not None and not done and len(tries) < MAX_TRIES_PER_SLOT
    return {"slot": slot, "done": done, "tries": len(tries), "due": due}
