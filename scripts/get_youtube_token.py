"""YouTube アップロード用のリフレッシュトークンを1回だけ取得するスクリプト（自分のPCで実行）。

使い方:
  python scripts/get_youtube_token.py --client-id XXX --client-secret YYY
ブラウザが開くので、動画を投稿するチャンネルの Google アカウントで許可する。
表示された YT_REFRESH_TOKEN を GitHub の Secrets に登録する（画面以外に保存しない）。
"""
from __future__ import annotations

import argparse
import http.server
import secrets
import threading
import urllib.parse
import webbrowser

import requests

SCOPE = "https://www.googleapis.com/auth/youtube.upload"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--client-id", required=True)
    ap.add_argument("--client-secret", required=True)
    ap.add_argument("--port", type=int, default=8765)
    a = ap.parse_args()

    redirect = f"http://127.0.0.1:{a.port}/"
    state = secrets.token_urlsafe(16)
    result: dict = {}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            result.update({k: v[0] for k, v in q.items()})
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write("認証が完了しました。このタブを閉じてターミナルに戻ってください。".encode())

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", a.port), H)
    t = threading.Thread(target=srv.handle_request)
    t.start()
    url = AUTH_URL + "?" + urllib.parse.urlencode({
        "client_id": a.client_id, "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "consent", "state": state,
    })
    print("ブラウザで次のURLを開いて許可してください:\n" + url)
    webbrowser.open(url)
    t.join()
    if result.get("state") != state or "code" not in result:
        raise SystemExit(f"認証に失敗しました: {result}")
    r = requests.post(TOKEN_URL, data={
        "code": result["code"], "client_id": a.client_id, "client_secret": a.client_secret,
        "redirect_uri": redirect, "grant_type": "authorization_code",
    }, timeout=30)
    r.raise_for_status()
    tok = r.json()
    if "refresh_token" not in tok:
        raise SystemExit("refresh_token が返りませんでした。Googleアカウントの権限を一度削除してから再実行してください。")
    print("\nYT_REFRESH_TOKEN=" + tok["refresh_token"])


if __name__ == "__main__":
    main()
