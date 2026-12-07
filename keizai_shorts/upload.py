"""YouTube Data API v3 への再開可能アップロード（追加ライブラリなし）。

注意: 2020年7月28日以降に作った未監査の API プロジェクトからのアップロードは、
公開設定に関わらず「非公開」にロックされる。公開で自動投稿するには Google の
API 監査（無料）を通す必要がある。
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

import requests

log = logging.getLogger(__name__)

TOKEN_URL = "https://oauth2.googleapis.com/token"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
CATEGORY_NEWS_POLITICS = "25"


def access_token(client_id: str, client_secret: str, refresh_token: str) -> str:
    r = requests.post(
        TOKEN_URL,
        data={"client_id": client_id, "client_secret": client_secret,
              "refresh_token": refresh_token, "grant_type": "refresh_token"},
        timeout=30,
    )
    if r.status_code != 200:
        raise RuntimeError(f"アクセストークン取得に失敗: {r.status_code} {r.text[:300]}")
    return r.json()["access_token"]


def build_metadata(title: str, description: str, tags: list[str], privacy: str) -> dict:
    return {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": tags[:15],
            "categoryId": CATEGORY_NEWS_POLITICS,
            "defaultLanguage": "ja",
            "defaultAudioLanguage": "ja",
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": False,
            # 図表とAI音声のみで、実在の人物・出来事に見える合成映像は使わない
            "containsSyntheticMedia": False,
        },
    }


THUMB_URL = "https://www.googleapis.com/upload/youtube/v3/thumbnails/set"


def set_thumbnail(video_id: str, png: Path, token: str) -> str:
    """サムネイルを設定する。失敗しても動画はそのまま（結果の文を返す）。
    カスタムサムネイルは、チャンネルの電話番号認証（または同等の機能利用）が済んでいないと 403 になる。"""
    try:
        r = requests.post(THUMB_URL, params={"videoId": video_id, "uploadType": "media"},
                          headers={"Authorization": f"Bearer {token}", "Content-Type": "image/png"},
                          data=png.read_bytes(), timeout=60)
    except requests.RequestException as exc:
        return f"失敗: {exc}"
    if r.status_code == 200:
        return "設定済み"
    if r.status_code == 403:
        return f"失敗(403): チャンネルでカスタムサムネイルが使えない可能性（電話番号認証が必要）: {r.text[:200]}"
    return f"失敗({r.status_code}): {r.text[:200]}"


def upload(video: Path, metadata: dict, token: str) -> dict:
    size = video.stat().st_size
    init = requests.post(
        UPLOAD_URL,
        params={"uploadType": "resumable", "part": "snippet,status"},
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(size),
            "X-Upload-Content-Type": "video/mp4",
        },
        data=json.dumps(metadata),
        timeout=60,
    )
    if init.status_code != 200:
        raise RuntimeError(f"アップロード開始に失敗: {init.status_code} {init.text[:500]}")
    location = init.headers["Location"]
    with video.open("rb") as f:
        r = requests.put(location, data=f, headers={"Content-Type": "video/mp4",
                                                     "Content-Length": str(size)}, timeout=600)
    if r.status_code not in (200, 201):
        raise RuntimeError(f"アップロードに失敗: {r.status_code} {r.text[:500]}")
    return r.json()
