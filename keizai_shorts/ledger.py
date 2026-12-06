"""実行台帳。使ったニュース、引用した反応の原文・URL・取得時刻、ゲート結果をすべて残す。

削除依頼や問い合わせが来たときに、どの動画で誰の何を引用したかをすぐ辿れるようにする。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .models import RunRecord

MAX_ATTEMPTS = 2


class Ledger:
    def __init__(self, root: Path):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self.seen_path = root / "seen.json"
        self.seen: dict = json.loads(self.seen_path.read_text()) if self.seen_path.exists() else {}

    def skip_ids(self) -> set[str]:
        return {
            k for k, v in self.seen.items()
            if v.get("status") in ("rendered", "uploaded") or v.get("attempts", 0) >= MAX_ATTEMPTS
        }

    def mark(self, news_id: str, status: str, run_id: str):
        cur = self.seen.get(news_id, {"attempts": 0})
        cur["attempts"] = cur.get("attempts", 0) + 1
        cur["status"] = status
        cur["last_run"] = run_id
        cur["updated_at"] = datetime.now(timezone.utc).isoformat()
        self.seen[news_id] = cur

    def save_run(self, rec: RunRecord, suffix: str = "") -> Path:
        """1回の実行で複数のニュースを試すので、試した順に -1, -2 … を付けて別々に残す。"""
        month = rec.run_id[:7]
        d = self.root / "runs" / month
        d.mkdir(parents=True, exist_ok=True)
        p = d / f"{rec.run_id}{suffix}.json"
        p.write_text(json.dumps(rec.to_dict(), ensure_ascii=False, indent=2))
        self.seen_path.write_text(json.dumps(self.seen, ensure_ascii=False, indent=2, sort_keys=True))
        return p
