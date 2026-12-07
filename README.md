# keizai-shorts

経済ニュースの「国内外の反応」横型動画（16:9、約1分）を、**月0円・人手レビューなし**で自動制作するパイプラインのMVPです。

```
公式RSS ─▶ ニュース選定 ─▶ 反応収集（Bluesky / Hacker News / はてブ※）
                                   │
                    Gemini（無料枠）で台本・翻訳 ─▶ Gemini で出典と照合
                                   │
                          自動安全ゲート（12項目）── 1つでもNG ─▶ その回は出さない
                                   │
                VOICEVOX 音声 + Pillow/FFmpeg で 1920x1080 動画
                                   │
                YouTube へアップロード（既定は dry-run / 非公開）
```

## まず試す（ネット・APIキー不要）

```bash
sudo apt-get install ffmpeg fonts-noto-cjk   # macOS は brew install ffmpeg
pip install -e ".[dev]"
python -m keizai_shorts run --offline
pytest -q
```

`out/<日時>/video.mp4` に架空データ（SAMPLE 透かし入り）の動画ができます。サンプルデータはアップロードされません。

## 動画の構成（動画編集スタイル仕様書に準拠）

横型 1920x1080。尺は決めず、ニュースの中身と反応の数に合わせた長さになります（10分を超えるものだけ止める）。画面は2種類で、ズーム・回転・派手なトランジションは使いません。

**A. ニュース紹介パート**: 画像を拡大・ぼかし・暗くした背景 ＋ 中央に同じ画像を大きく ＋ 下部に黄色太字・黒縁の字幕（1〜2行）。字幕は1〜2行ごとに音声を分けて作るので、ナレーションと正確に同期します。要点（話題）が変わると画像も切り替わります。

**B. 反応集パート**: ぼかし背景 ＋ 中央に画像 ＋ 左上にピンクの「◆カテゴリ」＋ 右上に「国内の反応」「海外の反応」 ＋ 青い太枠の白パネルに黒の太字でコメントを1件ずつ。表示時間は読み上げの長さで決まります。

- 海外ニュース: 海外3〜4件＋日本3〜4件（どちらかが3件未満ならその回は作らない）
- 日本のニュース: 日本3〜4件、海外の反応が3件以上見つかれば追加
- 最後に「日本では〇〇、海外では△△」のまとめと免責表示

### 画像の自動選択（0円・権利的に安全なものだけ）

1. AIがニュースごとに英語の検索語を3つ考え、**Wikimedia Commons** から横長の画像を探す。使うのは CC0 / パブリックドメイン / CC BY / CC BY-SA だけで、非営利(NC)・改変禁止(ND)・肖像権などの注意書き付きは除外
2. 特定の企業のニュースなら、その企業の**ロゴ**を Commons から探して右上に小さく表示（PD・CCのもの。注意書きが「商標」だけのものは、どの企業かを示す目的なので許可）。見つからなければ社名カードを表示
3. 見つからない分は、ニュースの数値を大きく描いた自作の図（CC0）で埋める
4. 使った画像は出典・作者・ライセンスを画面右下・説明欄・台帳に記録

報道機関の写真や企業サイトからの画像の自動取得はしません。

### BGM・効果音

コードで毎回合成（外部音源なし、[AUDIO_LICENSE.md](AUDIO_LICENSE.md)）。`BGM_STYLE` で3種類から選べます: `pop`（四つ打ちの明るいポップ、138〜148BPM）/ `chip`（8bitゲーム風、150〜162BPM）/ `skip`（ウクレレのスキップ、120〜130BPM）。場面の切り替えはBGMの拍に合わせ、効果音も拍の頭で鳴ります。ナレーション中はBGMが自動で約10dB下がります。

### 声（VOICEVOX・無料）

ニュースとまとめはナレーター（青山龍星）、反応は投稿ごとに別の声（春日部つむぎ・冥鳴ひまり・玄野武宏・白上虎太郎・No.7・WhiteCUL を順番に。動画ごとに始まりを変える）で読みます。使った声はすべて「VOICEVOX:キャラ名」で画面と概要欄に書きます。政治の話題も扱うため、規約で政治・宗教目的の利用を禁じている声（ずんだもん等）は使っていません。声を足すときは `keizai_shorts/voices.py` を編集し、そのキャラクターの公式の利用規約を確認してください。

### サムネイル（1280×720 PNG）

`keizai_shorts/thumbnail.py` が毎回自動で作り、アップロード後に設定します。テーマ1つ・メイン文字5〜12字・色3色・主役1つ・帯とジャンルの位置は毎回同じ、の方針で、3つの型を使い分けます。

| 型 | 使う場面 | 見た目 |
|---|---|---|
| alert | 急騰・暴落・急変 | 黒背景・赤文字・チャート |
| policy | 政策・金融・政府 | 人物・建物の写真・白文字・黄色 |
| analysis | 企業・市場・その他 | 濃紺・白・青 |

サムネの文字も台本と同じゲート（数値の照合・投資助言の禁止・AIの事実確認）を通します。YouTube でカスタムサムネイルを使うには、チャンネルの電話番号認証（https://www.youtube.com/verify ）が必要です。未認証だと動画はそのまま上がり、サムネだけ自動のものになります（台帳の `thumbnail_note` に理由が残ります）。

## 人間レビューの代わりの自動ゲート

すべて `keizai_shorts/gates.py`。どれか1つでも落ちたら、その回は動画を出さず、理由を台帳に残します。

1. **LLMの自己判定**: 台本LLMが「自信がない」と言ったら出さない（confidence < 0.75）
2. **ソース許可リスト**: `config/sources.json` で有効にしたニュース元と、許可した反応ソースのみ
3. **反応の件数・配分**: 上記のルールを満たすこと
4. **出典・原文の保持**: 全反応に原文・URL・投稿者・取得時刻・（外国語なら）翻訳があること
5. **引用の改変なし**: 画面の原文が取得した原文と1文字も違わないこと
6. **文脈の確認**: 皮肉・別話題への返信などLLMが文脈不確かとした反応は使わない
7. **数値の照合**: 台本の数字がすべて出典本文にあること、翻訳の数字が原文にあること（LLMの数字の捏造を機械的に止める）
8. **投資助言の禁止**: 「買い時」「必ず儲かる」「buy the dip」等を台本・説明欄・反応から検出したらNG（反応候補の段階でも除外）
9. **文字数**: 見出し・要点・まとめ・翻訳の長さ
10. **LLMファクトチェック**: 別呼び出しのLLMが出典だけを根拠に全主張・全翻訳を検証。1つでも裏付けなし/意味のずれ/投資助言/名誉毀損の疑いがあればNG
11. **免責表示**: 説明欄と最終カードに免責文
12. **公開モード**: サンプル/オフラインデータは絶対にアップロードしない

加えて、反応候補は LLM に渡す前に **URL・@メンション・メールアドレス・電話番号・暴言・投資煽り** を含むものを除外します。

台帳（`ledger/`）に、毎回のニュース・引用した反応の原文/URL/投稿者/取得時刻・全ゲート結果を JSON で残し、GitHub Actions が自動でコミットします。削除依頼が来たらここから辿れます。

## ニュースの選び方（その日の注目度順）

1日2回（7:30 / 18:30 JST）、次の16ジャンルから国内外のニュースを集め、**その日いちばん話題になっているもの**から順に作ります。

| ジャンル（左上の◆ラベル） | 背景グラフの既定（実データ） |
|---|---|
| 日本経済 / 米国経済 / 為替 / 金融政策 | 日本10年国債 / 米失業率 / ドル円 / 米政策金利 |
| 暗号資産 / 世界情勢 / AI・半導体 / 企業・決算 | なし（写真・ロゴ・自作の数値ボード） |
| 資源・エネルギー / 不動産・住宅 / 貿易・関税 / 雇用・物価 | WTI原油 / 米住宅着工 / 米貿易収支 / 米CPI |
| 災害・気候・食料 / 税・財政 / 中国・新興国 / ヘルスケア | なし / 米政府債務 / なし / なし |

- 取得元: 公式発表（FRB・BLS・ECB・日銀・財務省）、企業ニュースルーム（NVIDIA・Apple）、一般報道の見出し（GDELT、**2媒体以上が報じた話題だけ**）、Hacker News のトップ記事。
- 注目度 = 報じた媒体の数 ＋ 別の取得元にも出ているか ＋ HN のトップに載っているか ＋ 新しさ ＋ Bluesky・HN の反応の量といいね数。
- ジャンルの偏りは「直近4回で同じジャンルが続いたら少し減点」だけ。注目度が優先です。同じ話題は48時間以内に繰り返しません。
- 報道ベースの未確定情報は「〜と報じられている」と言う（言っていなければ公開しない）。
- まとめで「株価・為替・経済への影響」を一言入れますが、「〜に注目が集まっている」「〜の可能性が指摘されている」の形に限り、値動きの断定・売買の推奨は自動で止めます。

## 本番運用のセットアップ（一度だけ）

必要な Secrets は5つ（YouTube に上げないなら最初の3つだけ）です。

| 名前 | 何か | 必須 |
|---|---|---|
| `GEMINI_API_KEY` | Gemini の APIキー | 必須 |
| `BSKY_HANDLE` | Bluesky のハンドル（例: `keizai-bot.bsky.social`） | 必須（反応の主な取得元） |
| `BSKY_APP_PASSWORD` | Bluesky のアプリパスワード | 必須 |
| `YT_CLIENT_ID` / `YT_CLIENT_SECRET` | Google Cloud の OAuth クライアント | YouTube に上げる場合 |
| `YT_REFRESH_TOKEN` | YouTube 投稿の許可トークン | YouTube に上げる場合 |

### Secrets の登録場所

1. GitHub でこのリポジトリを開き、上のタブの **Settings** を押す
2. 左のメニューの **Secrets and variables → Actions** を押す（直リンク: `https://github.com/<owner>/<repo>/settings/secrets/actions`）
3. **New repository secret** を押し、Name に上の名前、Secret に値を貼って **Add secret**
4. 公開モードなどの設定は同じ画面の **Variables** タブ → **New repository variable**

| Variable | 値 |
|---|---|
| `PUBLISH_MODE` | `dry-run` / `private` / `unlisted` / `public`（空なら YouTube の Secrets があれば `private`、なければ `dry-run`） |
| `GEMINI_MODEL` | 既定 `gemini-3.6-flash`。無料枠のモデル名が変わったら変更 |
| `ENABLE_HATENA` | はてブの利用規約を確認後に `true` |

### 1. Gemini の APIキー（無料）

1. https://aistudio.google.com/apikey を開き、Google アカウントでログイン
2. **Create API key**（APIキーを作成）を押し、表示されたキーをコピー
3. Secrets に `GEMINI_API_KEY` として登録

キーはチャットやファイルに貼らず、Secrets にだけ入れてください。

### 2. Bluesky のアプリパスワード（無料）

1. https://bsky.app でこのチャンネル用のアカウントを作る（個人アカウントとは分けるのがおすすめ）
2. 左メニューの **設定（Settings）→ プライバシーとセキュリティ（Privacy and security）→ アプリパスワード（App passwords）**
3. **アプリパスワードを追加** を押し、名前（例: `keizai-shorts`）を付けて作成。表示された `xxxx-xxxx-xxxx-xxxx` をコピー（一度しか表示されません）
4. Secrets に `BSKY_HANDLE`（例: `keizai-bot.bsky.social`、先頭の@は不要）と `BSKY_APP_PASSWORD` を登録

アプリパスワードは本当のパスワードではないので、漏れても設定画面から消せば無効になります。

### 3. YouTube（アップロードする場合）

**A. Google Cloud の準備**

1. https://console.cloud.google.com/ を開き、上部のプロジェクト選択 → **新しいプロジェクト**（名前は自由）
2. 左上メニュー → **API とサービス → ライブラリ** → 「YouTube Data API v3」を検索 → **有効にする**
3. **API とサービス → OAuth 同意画面**（Google Auth Platform）→ 対象を **外部** にして、アプリ名・メールを入れて作成
4. 同じ画面の **対象（Audience）** で **アプリを公開（本番環境）** にする。「テスト」のままだとトークンが7日で切れて自動投稿が止まります
5. **クライアント → クライアントを作成** → 種類 **ウェブアプリケーション** → 「承認済みのリダイレクト URI」に `https://developers.google.com/oauthplayground` を追加 → 作成
6. 表示されたクライアント ID とクライアント シークレットを Secrets の `YT_CLIENT_ID` / `YT_CLIENT_SECRET` に登録

**B. リフレッシュトークンを取る（PC にインストール不要）**

1. https://developers.google.com/oauthplayground を開く
2. 右上の歯車 → **Use your own OAuth credentials** にチェック → A-6 の ID とシークレットを入れる
3. 左の入力欄に `https://www.googleapis.com/auth/youtube.upload` と入れて **Authorize APIs**
4. 動画を投稿するチャンネルの Google アカウントを選んで許可（「確認されていないアプリ」と出たら **詳細 → 移動**）
5. **Exchange authorization code for tokens** を押し、表示された **Refresh token** を Secrets の `YT_REFRESH_TOKEN` に登録
6. 終わったら歯車の設定を外してページを閉じる

Python が使える場合は `python scripts/get_youtube_token.py --client-id ... --client-secret ...` でも取れます（このときは A-5 の種類を「デスクトップアプリ」に）。

**C. 自動で「公開」にするには**

2020年7月28日以降に作られた未監査のプロジェクトからアップロードした動画は非公開にロックされます。[YouTube API の監査申請フォーム](https://support.google.com/youtube/contact/yt_api_form)（無料）で申請し、通るまでは `private` で運用して YouTube Studio で公開に切り替えます。通ったら Variable `PUBLISH_MODE` を `public` にします。

### 鍵が漏れたときの作り直し（ローテーション）

値をチャットやファイルに貼ってしまったときは、次の順で作り直します（数分）。

1. **古いトークンを無効にする**: https://myaccount.google.com/permissions で「keizai-shorts」→ **アクセス権を削除**（それまでに発行したリフレッシュトークンがすべて無効になります）
2. **クライアント シークレットを作り直す**: https://console.cloud.google.com/auth/clients → keizai-shorts → **Add secret** で新しいシークレットを作り、GitHub の `YT_CLIENT_SECRET` を **Update secret** で上書き → 古いシークレットを無効化・削除
3. **リフレッシュトークンを取り直す**: 上の「B」と同じ手順（新しいシークレットを使う）で取り、`YT_REFRESH_TOKEN` を上書き
4. Gemini のキー: https://aistudio.google.com/apikey で古いキーを削除して新しく作り、`GEMINI_API_KEY` を上書き
5. Bluesky: 設定 → アプリパスワードで古いものを削除して新しく作り、`BSKY_APP_PASSWORD` を上書き

登録後は CI の `secrets-check` で、それぞれが使えるかを「OK / 未登録 / NG」だけで確認できます（値は表示されません）。

### 動作確認

**Actions → produce → Run workflow** で手動実行できます。最初は `PUBLISH_MODE=dry-run` のまま実行し、成果物（Artifacts）の動画を確認してください。

## 予算0円・完全自動にしたことによるトレードオフ

| 項目 | 0円での選択 | 失ったもの / 注意点 |
|---|---|---|
| 反応（海外） | Bluesky・Hacker News | X は API が従量課金（1投稿 $0.005）なので不使用。X ほど反応が集まらない話題が多い |
| 反応（日本） | Bluesky の日本語投稿（はてブは規約確認後に追加） | 日本語の反応が3件集まらずスキップになる回が多いはず。5ちゃんねるは転載禁止のため不使用 |
| Reddit | 不使用 | 無料枠は非商用向けで、収益化チャンネルは対象外になりうる |
| ニュース元 | FRB・BLS・ECB・日銀・財務省の公式RSS | 報道機関のRSS（NHK等）は規約確認まで無効。公式発表のない話題（企業ニュース等）は扱えない |
| LLM | Gemini API 無料枠 | 無料枠の入力は Google の製品改善に使われる（公開ニュースと公開投稿のみなので許容）。レート制限・モデル名の変更がありうる |
| 音声 | VOICEVOX（商用可・クレジット表記必須） | 説明欄と最終カードに `VOICEVOX:青山龍星` を自動表記。キャラクターごとの規約は要確認 |
| 実行環境 | GitHub Actions（非公開リポジトリは月2,000分まで無料） | 1回5〜8分 × 1日2回 ≒ 月300〜500分 |
| 人のレビューなし | 12項目の自動ゲート | 「迷ったら出さない」設計なので本数は日によって0本になる。誤りがゼロになる保証はない |
| 公開 | 既定は非公開アップロード | 自動公開には Google の API 監査が必要 |

## 構成

```
keizai_shorts/
  config.py          設定・免責文
  sources/news.py    公式RSS取得・候補選定
  sources/reactions.py  Bluesky / Hacker News / はてブ
  llm.py             Gemini（台本・検証）とオフライン用スタブ
  gates.py           自動安全ゲート
  tts.py             VOICEVOX
  render.py          カード画像と動画の合成
  audio.py           BGM・効果音の合成とミックス
  upload.py          YouTube 再開可能アップロード
  ledger.py          台帳
  pipeline.py        全体の流れ
config/sources.json  ニュース元・キーワード・NGワード
fixtures/            オフライン用の架空データ
scripts/get_youtube_token.py  OAuth トークン取得
.github/workflows/   ci（テスト＋サンプル動画）/ produce（1日2回の本番）
```

## 検討した動画ツール（2026-12時点）

| ツール | ライセンス / 費用 | 判断 |
|---|---|---|
| FFmpeg | LGPL/GPL・無料 | **採用済み**（合成・書き出し） |
| Remotion / Remotion Skills | 個人と従業員3人以下の会社は無料、それ以上は有料ライセンス | 保留。ヘッドレスChrome＋Nodeが必要でActionsの実行時間が数倍に。アニメーションを増やす段階で再検討 |
| GSAP / Motion / Lottie | 無料（MIT等） | Remotion を入れる場合に一緒に使う候補。今の静止カード＋ズームでは不要 |
| WhisperX | BSD-2・無料 | 不採用。台本の文章から音声を作っているので字幕の文面は既知で、音声認識は要らない。CPUでは遅い |
| Openverse（効果音・BGM） | 曲ごとにCCライセンスが違う | 不採用。自動選曲だと非商用(NC)曲の混入やContent IDの誤検知が起きうるため、BGM・効果音はコードで合成することにした |
| librosa | ISC・無料 | 不要。BGMを自前で合成しているのでテンポは最初から分かる |
| Manim | MIT・無料 | 将来グラフアニメーションを入れる候補 |
| Blender / Three.js / react-three-rapier / react-postprocessing / three.quarks / hairline / anatomy系 / Tweakpane | 無料 | 不採用。3D・製品分解・手動調整向けで、経済ニュースの反応集には合わない |

法的な整理は一般論です。収益化を始める前に、引用・金融商品取引法まわりは専門家への確認を推奨します。
