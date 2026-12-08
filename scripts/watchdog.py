"""定時実行の見張り役（Claude の毎時の予定タスクから、毎時45分ごろに実行する）。

GitHub の定時実行（produce、毎時17分）が起動しなかったときだけ、手動で produce を起動し直す。
- produce が実行中・待機中なら何もしない
- 今の枠（毎時15分以降）に produce が起動していれば何もしない（品質チェックや重複で見送られた回も「起動した」扱い）
- 起動していなければ、台帳から「今1本作るべきか」（slot）を計算し、作るべきときだけ非公開で起動する

使い方: python3 scripts/watchdog.py [--dry-run]   （gh CLI と、main を取り込んだ作業コピーが必要）
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = "masakichi-1/keizai-shorts"
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from keizai_shorts.slots import JST, status  # noqa: E402


def gh(*args: str) -> str:
    return subprocess.run(["gh", "api", *args], check=True, capture_output=True, text=True).stdout


def main(dry_run: bool = False) -> int:
    now = datetime.now(timezone.utc)
    # 45分の実行時に「17分の定時実行」だけを見る。1時間前に自分が起動した回は数えない（数えると1枠飛ばしてしまう）
    since = (now - timedelta(minutes=35)).strftime("%Y-%m-%dT%H:%M:%SZ")
    runs = json.loads(gh(f"repos/{REPO}/actions/workflows/produce.yml/runs?per_page=20"))["workflow_runs"]
    active = [r for r in runs if r["status"] in ("queued", "in_progress", "waiting", "pending", "requested")]
    recent = [r for r in runs if r["created_at"] >= since]
    print(f"now={now.astimezone(JST):%Y-%m-%d %H:%M} JST")
    for r in recent:
        t = datetime.fromisoformat(r["created_at"].replace("Z", "+00:00")).astimezone(JST)
        print(f"recent: {t:%H:%M} {r['event']} {r['status']} {r['conclusion']} {r['html_url']}")
    if active:
        print("result=running（実行中なので何もしない）")
        return 0
    if any(r["event"] == "schedule" for r in recent):
        print("result=ok（定時実行は起動済み）")
        return 0
    if recent:
        print("result=ok（直近に手動実行あり）")
        return 0
    st = status(ROOT / "ledger")
    print("slot:", st)
    if not st["due"]:
        print("result=not_due（定時実行は起動していないが、今は作る枠ではない）")
        return 0
    if dry_run:
        print("result=would_dispatch")
        return 0
    gh("-X", "POST", f"repos/{REPO}/actions/workflows/produce.yml/dispatches",
       "-f", "ref=main", "-f", "inputs[mode]=private")
    print("result=dispatched（定時実行が起動していなかったので、非公開で起動し直した）")
    return 0


if __name__ == "__main__":
    sys.exit(main("--dry-run" in sys.argv))
