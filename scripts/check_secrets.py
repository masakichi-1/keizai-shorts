"""登録された Secrets が実際に使えるかだけを確かめる（値は一切表示しない）。

結果は GitHub Actions の注釈（::notice / ::error）に「OK / 未登録 / NG」で出す。
登録済みなのに使えないものがあるときだけ失敗にする。
"""
from __future__ import annotations

import os
import sys

import requests

T = 30


def gemini(key: str) -> str:
    model = os.environ.get("GEMINI_MODEL") or "gemini-3.6-flash"
    r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                      headers={"x-goog-api-key": key}, json={"contents": [{"parts": [{"text": "OK"}]}]}, timeout=60)
    if r.ok:
        return "OK"
    if r.status_code in (429, 503):  # キーは受け付けられている（無料枠の上限・混雑）。本番は予備モデルに切り替わる
        return f"OK（キーは有効。{model} は今 HTTP {r.status_code}: 無料枠の上限か混雑）"
    return f"NG (HTTP {r.status_code})"


def bluesky(handle: str, pw: str) -> str:
    r = requests.post("https://bsky.social/xrpc/com.atproto.server.createSession",
                      json={"identifier": handle.strip().lstrip("@"), "password": pw.strip()}, timeout=T)
    if r.ok:
        return "OK"
    hint = ""
    if r.status_code == 401:
        hint = "、ハンドルかアプリパスワードが違う"
        if len(pw.strip()) != 19 or pw.strip().count("-") != 3:
            hint += "（アプリパスワードの形 xxxx-xxxx-xxxx-xxxx ではない）"
        if "." not in handle:
            hint += "（ハンドルに .bsky.social などのドメインがない）"
    return f"NG (HTTP {r.status_code}{hint})"


def youtube(cid: str, sec: str, tok: str) -> str:
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid.strip(), "client_secret": sec.strip(), "refresh_token": tok.strip(),
        "grant_type": "refresh_token"}, timeout=T)
    if not r.ok:
        err = (r.json().get("error") if r.headers.get("content-type", "").startswith("application/json") else "") or ""
        return f"NG (HTTP {r.status_code} {err})"
    # 取れたトークンに動画アップロードの権限が付いているか
    scope = r.json().get("scope", "")
    if "youtube.upload" not in scope and "auth/youtube" not in scope:
        return "NG (トークンに youtube.upload の権限がない。Playground でスコープを入れ直して取り直す)"
    return "OK"


def main() -> int:
    e = os.environ.get
    checks = [
        ("GEMINI_API_KEY", [e("GEMINI_API_KEY")], gemini),
        ("BSKY_HANDLE / BSKY_APP_PASSWORD", [e("BSKY_HANDLE"), e("BSKY_APP_PASSWORD")], bluesky),
        ("YT_CLIENT_ID / YT_CLIENT_SECRET / YT_REFRESH_TOKEN",
         [e("YT_CLIENT_ID"), e("YT_CLIENT_SECRET"), e("YT_REFRESH_TOKEN")], youtube),
    ]
    bad = False
    for name, vals, fn in checks:
        if not any(vals):
            res = "未登録"
        elif not all(vals):
            names = [n.strip() for n in name.split("/")]
            res = "一部だけ登録: " + "、".join(f"{n}={'あり' if v else 'なし'}" for n, v in zip(names, vals))
        else:
            try:
                res = fn(*vals)
            except Exception as exc:
                res = f"NG ({type(exc).__name__})"
        level = "notice" if res.startswith(("OK", "未登録", "一部だけ")) else "error"
        bad |= level == "error"
        print(f"::{level} title={name}::{res}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
