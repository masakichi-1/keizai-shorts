"""使い方:
  python -m keizai_shorts run                 # 本番（環境変数で設定、PUBLISH_MODE 既定は dry-run）
  python -m keizai_shorts run --offline       # ネットなしでサンプル動画を1本作る
  python -m keizai_shorts slot                # 今の時刻に1本作るべきか（1日 DAILY_VIDEOS 本）
"""
from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .config import ROOT, load_settings
from .pipeline import run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="keizai_shorts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="1本分の制作を実行")
    r.add_argument("--offline", action="store_true", help="サンプルデータで動かす（アップロードしない）")
    r.add_argument("--fixture", type=Path, default=ROOT / "fixtures" / "sample_run.json")
    r.add_argument("--mode", choices=["dry-run", "private", "unlisted", "public"])
    r.add_argument("--out", type=Path)
    r.add_argument("--ledger", type=Path)
    sl = sub.add_parser("slot", help="今の投稿枠で制作するべきか（due=true/false を出力）")
    sl.add_argument("--ledger", type=Path, default=ROOT / "ledger")
    th = sub.add_parser("thumbnail", help="アップロード済みの動画にサムネイルを設定し直す")
    th.add_argument("--video-id", required=True)
    th.add_argument("--png", type=Path, required=True)
    args = ap.parse_args(argv)

    if args.cmd == "thumbnail":
        import os
        from .upload import access_token, set_thumbnail
        token = access_token(os.environ["YT_CLIENT_ID"], os.environ["YT_CLIENT_SECRET"], os.environ["YT_REFRESH_TOKEN"])
        note = set_thumbnail(args.video_id, args.png, token)
        print(f"thumbnail: {note}")
        return 0 if note == "設定済み" else 1

    if args.cmd == "slot":
        from .slots import status
        st = status(args.ledger)
        print(f"target={st['target']} allowed={st['allowed']} done={st['done']} tries={st['tries']}")
        print(f"due={'true' if st['due'] else 'false'}")
        return 0

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    s = load_settings(
        mode=args.mode,
        offline=True if args.offline else None,
        out_dir=args.out,
        ledger_dir=args.ledger,
    )
    rec = run(s, args.fixture if s.offline else None)
    print(f"status={rec.status} mode={rec.mode}")
    if rec.news:
        print(f"news={rec.news.title}")
    for g in rec.gates:
        print(f"  [{'OK' if g.passed else 'NG'}] {g.name} {g.detail}")
    if rec.skip_reason:
        print(f"skip_reason={rec.skip_reason}")
    if rec.video_path:
        print(f"video={rec.video_path}")
    if rec.youtube_video_id:
        print(f"youtube=https://youtu.be/{rec.youtube_video_id}")
    return 0 if rec.status in ("rendered", "uploaded", "skipped") else 1


if __name__ == "__main__":
    sys.exit(main())
