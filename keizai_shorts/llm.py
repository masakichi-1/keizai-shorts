"""LLM呼び出し。予算0円のため Gemini API の無料枠を使う。

OfflineLLM はネット接続なしの動作確認・テスト用。翻訳はサンプルデータに入っている値を使い、
事実確認は決定的チェック（gates.py）だけに任せる。本番では必ず GeminiLLM を使う。
"""
from __future__ import annotations

import json
import logging
import re
import time

import requests

from .models import NewsItem, Reaction

log = logging.getLogger(__name__)

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def _reactions_block(rs: list[Reaction]) -> str:
    return "\n".join(
        json.dumps({"id": r.id, "side": r.side, "lang": r.lang, "text": r.text}, ensure_ascii=False)
        for r in rs
    )


QUERY_PROMPT = """あなたは経済ニュースのリサーチャーです。次のニュースについて、SNSで一般の人の反応を探すための短い検索語を作ってください。
- en_query: 英語の検索語（2〜3語、固有名詞中心。例: "Nvidia earnings"）
- ja_query: 日本語の検索語（1〜2語。例: "エヌビディア 決算"）
- en_more: 見つからないとき用の、少し広い英語の検索語を2つ（1〜2語）。必ずこのニュースの中心の固有名詞（企業・人物・国・中央銀行・地名）を含める。例: ["Nvidia", "Jensen Huang"]、["RBA", "Reserve Bank of Australia"]。"interest rates" のような一般語だけの検索語は、別の国や別の会社の話ばかり出るので禁止
- ja_more: 同じく日本語で2つ（例: ["エヌビディア", "ジェンスン・フアン"]、["豪中銀", "オーストラリア 利上げ"]）
SNSの検索は全部の語を含む投稿しか出ないので、語は少なく、普通の人が投稿で使う言い方にする。
JSONだけを返す: {{"en_query": "...", "ja_query": "...", "en_more": ["...", "..."], "ja_more": ["...", "..."]}}

ニュース: {title}
要約: {summary}
"""

SCRIPT_PROMPT = """あなたは経済ニュースの「国内外の反応」横型動画（16:9）の構成作家です。尺は5分くらいが目安です。水増しや同じ内容の繰り返しはせず、背景の説明・反応の数・論点ごとの整理で自然に長さを出してください（良い反応が少ない日は短くてよい）。
以下のルールを必ず守り、JSONだけを返してください。

ルール:
1. ニュースの説明は「出典テキスト」に書かれている事実だけを使い、自分の言葉で要約する（文の丸写し禁止）。出典にない数字・固有名詞・推測は書かない。
2. 投資助言をしない（「買い」「売り」「今が買い時」「儲かる」「おすすめ銘柄」などの表現や、それに類する誘導を禁止）。
3. 反応は候補の中から選ぶ。side="overseas" から最大 {n_over} 件、side="jp" から最大 {n_jp} 件、合計で30〜40件を目安に選ぶ（両側あれば半々くらい）。数を埋めるために質の低い投稿を入れず、内容のある良いものだけを選ぶ（片側の候補しかなければ片側だけでよい）。
   選んだ反応の原文は絶対に書き換えない。英語などは意味を変えずに自然な日本語へ翻訳する（translation_ja）。日本語の反応は translation_ja を空にする。
4. 皮肉・冗談・別の話題への返信など、本題への意見として文脈が確かでないものは context_ok=false にする（使われない）。
   **このニュースそのもの（同じ国・同じ会社・同じ出来事）についての投稿だけ**を選ぶ。似た話題でも別の国の中央銀行、別の会社、別の選挙などについての投稿は context_ok=false。
   ニュースの見出しを流しただけの投稿（【速報】・bot・報道機関の告知）や、AIの回答を貼っただけの投稿は「反応」ではないので選ばない。
   例外: このニュースそのものへの反応が15件に満たないときだけ、**同じ会社・同じ中心テーマ（例: エヌビディア株、日銀の金融政策、円相場）**についての投稿を related=true として追加してよい（合計30〜40件の目安まで）。
   related の反応は point を「関連：〇〇」（例: 関連：エヌビディア株）にして、このニュースへの反応とは別の論点にまとめ、後ろに並べる。別の会社・別の国・別のテーマは related でも不可。
5. 個人攻撃・差別・誹謗中傷・誤情報を含む反応は選ばない。賛否の比率を恣意的に偏らせない。
6. summary_line は、両側の反応があるときは国内外の受け止め方の違いを一言で（例:「日本では〇〇、海外では△△」）。片側の反応しかない場合はその側の傾向だけを一言で書き、もう一方（ない側）には触れない。断定的な予測や投資判断は書かない。
   title も同様に、片側しかないときは「国内外の反応」と書かず「海外の反応」などにする。
7. 出典が報道の見出しの場合、複数社の見出しに共通して書かれている事実だけを使う。「関係者によると」「検討」「噂」など未確定の情報は、必ず「〜と報じられている」「〜を検討していると伝えられている」のように報道ベースで書き、断定しない。企業経営者などの発言は短く要約し、誰の発言かと出典を明記する。
8. 日本の反応が無い・少ない場合でも、海外の反応が3件以上あれば usable=true のまま、海外の反応だけで作る（片側だけで正しい）。
9. impact は株価・為替・景気への影響の一言。出典か反応で裏付けられる範囲で、「〜が注目されている」「〜との見方がある」「〜の可能性が指摘されている」など断定しない言い方にする。値上がり・値下がりの予言、売買の推奨、特定銘柄の推奨はしない。裏付けがなければ空文字。
10. 少しでも事実関係に自信がない、または反応が本題とずれている場合は usable=false にして skip_reason を書く。
11. confidence は0〜1で、事実の正確さと反応の適切さへの自信。
12. ニュース部分（hook と news_points）は簡潔に。次の2つは**出典テキストに書かれている場合だけ**入れる（なければ書かない。記憶で補わない）:
   - 規模や背景が分かる一言（金額・人数・これまでの経緯など）
   - 批判や問題を指摘されている当事者（政府・中央銀行・企業など）自身の説明や言い分（「〇〇側は〜と説明している」）。一方の主張だけにならないようにするため。
13. 反応は、感情的な悪口だけのものより、理由や根拠を述べている意見を優先する。賛成・擁護・中立の意見が候補にあれば入れる（無い場合に無理に作らない・数合わせで質の低いものを入れない）。
14. 各反応に point（その反応が触れている論点の短いラベル、4〜10字。例: 議会の予算権、物価への影響、経営の透明性）を付ける。同じ論点の反応には同じ point を使い、論点ごとにまとまるように並べる。論点の数は3〜6個くらい。
   論点をはっきり突いていて印象に残る反応（1〜3件）は strong=true にする（少し長く表示される）。
15. summary_line はニュースの言い直しにせず、「反応が集中した論点」を1〜2個挙げて整理する（例:「海外では議会の予算権と費用の妥当性に意見が集中」）。

出力JSONの形:
{{"usable": true, "skip_reason": "",
 "category": "話題の短いラベル（6字以内、例: 利上げ、雇用統計）",
 "hook": "冒頭3秒の見出し（20字以内、疑問形可、煽りすぎない）",
 "news_points": ["何が起きたかを説明する文1（40字以内）", "文2（40字以内）"]（3〜8文。何が起きたか→背景・これまでの経緯→当事者の説明→今後の予定、の順。出典に書かれている範囲だけ）,
 "key_figure": {{"label": "数値の名前（例: 政策金利）", "value": "出典にある数値（例: 4.25%）", "change": "出典で確認できる変化だけ（例: +0.25%（3会合連続））。前回値や連続回数が出典に書かれていなければ空文字"}} または null,
 "reactions": [{{"id": "候補のid", "translation_ja": "翻訳（日本語原文なら空）", "stance": "positive|negative|neutral|mixed", "context_ok": true, "point": "論点ラベル（4〜10字。related なら「関連：〇〇」）", "related": false, "strong": false, "highlights": ["画面に出す文（翻訳、日本語原文ならその原文）にそのまま含まれる重要語を1〜2個（例: 住宅ローン更新、インフレ率3.1%）"]}}],
 "summary_line": "まとめの一言（45字以内）。反応が集中した論点を整理する",
 "point_summaries": [{{"point": "reactions で使った論点ラベル", "line": "その論点でどんな意見が多かったかの要約（45字以内。選んだ反応で裏付けられることだけ。賛否が分かれていればそう書く）"}}]（論点ごとに1つ、反応の並び順と同じ順）,
 "impact": "株価・為替・経済への影響の一言（40字以内、断定しない。裏付けがなければ空文字）",
 "topic": "ジャンル。次から1つ: {topic_keys}",
 "title": "YouTubeタイトル（40字以内、ハッシュタグは付けない）",
 "thumb_text": "サムネイルの大きな文字（5〜12字）。動画で一番大きな話題を1つだけ。説明文ではなく見る理由になる短い言葉にする（例: 日経平均に異変 / FRBが重大決断 / 円安はどこまで？）。結論を全部書かなくてよいが、出典の事実と一致させ、誤解・煽り・投資の勧めになる表現は禁止。数字を入れるなら出典にある数字だけ",
 "thumb_lead": "サムネイルの黄色い帯の1行目（4〜12字）。何の話かが分かる主語（例: テスラとスペースX / 日銀 / ドル円）。thumb_text が2行目になる。出典の事実だけ。2行を続けて読んだだけで出来事の結論（決定・中止・上昇・下落など）が正しく伝わること（例: 合併を中止したのに「テスラとスペースX / 企業合併」は逆の意味になるので不可→「合併交渉を打ち切り」）",
 "thumb_quotes": ["サムネイルの白い札に出す反応の一言を1〜2個（4〜14字）。選んだ反応の画面に出す文（翻訳、日本語原文ならその原文）から**そのまま抜き出した部分**だけ。言い換え・作文は禁止（例: これは予想外 / 円安止まらんな）"],
 "thumb_style": "サムネイルの型。alert（株価・為替などの急騰・暴落・急変）/ policy（政策・金融政策・政府・中央銀行・選挙）/ analysis（企業・市場・その他）から1つ",
 "people": [{{"name_ja": "出典テキストか反応に名前が出てくる中心人物（例: 日銀総裁、FRB議長、有名企業の社長・CEO）の日本語名", "name_en": "英語名（姓名）", "role": "肩書き"}}]（出典にも反応にも名前がなければ空配列。記憶で補わない）,
 "main_subject_en": "ニュースの中心にある会社・組織・機関・場所の英語の正式名を1つ（例: Nvidia / The New York Times / Federal Reserve / Bank of Japan / OpenAI）。人物名は入れない。サムネの写真に使う",
 "company": {{"name_ja": "特定の企業のニュースならその社名（例: キオクシア）", "name_en": "英語の正式名（例: Kioxia）"}} または null,
 "chart_series": "背景グラフにする実データの系列。次から1つ選ぶ（合うものがなければ null）: us_policy_rate, us_cpi, us_unemployment, us_payrolls, us_10y, usd_jpy, us_gdp, ecb_deposit_rate, jp_cpi, jp_10y, jp_unemployment, jp_short_rate, wti, us_natgas, us_housing_starts, us_trade_balance, us_wages, us_federal_debt",
 "visual_queries": ["Wikimedia Commons で画像を探す英語の検索語を3つ（話題の順。例: Federal Reserve Eccles Building / Japanese yen banknotes / Tokyo Stock Exchange。建物・紙幣・街並み・グラフなど。個人の顔写真や報道写真になりそうな語は避ける）"],
 "confidence": 0.0}}

ニュースの出どころ: {region}
出典名: {source_name}
出典テキスト:
<<<
{source_text}
>>>

反応候補（1行1件のJSON）:
<<<
{reactions}
>>>
"""

VERIFY_PROMPT = """あなたは厳格なファクトチェッカーです。以下の動画台本を、出典テキストだけを根拠に検証し、JSONだけを返してください。

チェック項目:
- claims: 台本の hook / news_points / key_figure / summary_line / point_summaries / impact / thumb_lead / thumb_text に含まれる事実の主張それぞれについて、出典テキストで裏付けられるか（supported）。意見・感想の要約（summary_line や point_summaries の「〜という声」など）は、反応一覧で裏付けられれば supported とする。
- translations: 各反応の翻訳が原文の意味を変えていないか（faithful）。誇張・付け足し・省略による意味の変化があれば false。
- relevance: 各反応が、このニュースそのもの（同じ国・同じ会社・同じ出来事）についての投稿か（about_this_news）。似た話題でも別の国・別の会社・別の出来事についての投稿なら false。
  ただし related=true の反応は「関連する声」として出すので、同じ会社・同じ中心テーマについての投稿なら about_this_news=true とする（別の会社・別の国・別のテーマなら false）。
  あわせて、一般の人の感想・意見か（personal_opinion）。台本の point（論点ラベル）がその反応の内容と合っているか（point_ok）。
  ニュースの要約・見出し・関係者の発言の引用を流しただけの投稿、報道機関やbotの投稿なら false。
- investment_advice: 台本全体が特定の金融商品の売買を勧める内容を含むなら true。
- defamation_risk: 個人・企業への断定的な中傷や事実でない批判を含むなら true。
- confidence: 検証結果への自信（0〜1）。

出力: {{"claims": [{{"text": "...", "supported": true, "evidence": "出典の該当箇所"}}],
 "translations": [{{"id": "...", "faithful": true, "note": ""}}],
 "relevance": [{{"id": "...", "about_this_news": true, "personal_opinion": true, "point_ok": true, "note": ""}}],
 "investment_advice": false, "defamation_risk": false, "confidence": 0.0}}

出典テキスト:
<<<
{source_text}
>>>

台本:
<<<
{script}
>>>

反応（原文と翻訳）:
<<<
{reactions}
>>>
"""


FIX_NUMBERS_PROMPT = """次の動画用の文には、出典で確認できない数字（{numbers}）が入っています。
それぞれの文を、これらの数字を一切使わずに、意味と長さがほぼ同じ自然な日本語に書き直してください。
新しい数字や事実は足さないでください。同じキーのJSONだけを返してください。

{fields}
"""


def _extract_json(text: str) -> dict:
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1)
    start, end = text.find("{"), text.rfind("}")
    return json.loads(text[start : end + 1])


class GeminiLLM:
    name = "gemini"

    # 混雑（503）や無料枠の上限（429）のときに順に切り替える予備のモデル。無料枠はモデルごとに別枠。
    FALLBACKS = ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite")

    def __init__(self, api_key: str, model: str, verify_model: str = "", fallbacks: tuple[str, ...] | None = None):
        if not api_key:
            raise ValueError("GEMINI_API_KEY が未設定です（Google AI Studio で無料発行できます）")
        self.api_key = api_key
        self.model = model
        self.verify_model = verify_model or model
        self.fallbacks = tuple(fallbacks if fallbacks is not None else self.FALLBACKS)
        self.dead: set[str] = set()  # この実行中に上限に達したモデル（以後は飛ばす）
        self.pause_between_rounds = 60.0  # 全モデルが混雑のとき、もう一巡する前に待つ秒数

    def _call(self, prompt: str, model: str, temperature: float = 0.4) -> dict:
        body = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
        }
        last = None
        chain = [m for m in dict.fromkeys((model, *self.fallbacks)) if m not in self.dead]
        # 混雑（503）は数分で戻ることが多いので、全モデルが駄目なら少し待ってもう一巡する
        for m in chain + [None] + chain:
            if m is None:
                time.sleep(self.pause_between_rounds)
                continue
            if m in self.dead:
                continue
            for attempt in range(3):
                try:
                    r = requests.post(API.format(model=m), params={"key": self.api_key}, json=body, timeout=90)
                except requests.Timeout:
                    last = f"{m}: timeout"
                    break  # 遅いモデルは待たずに次へ
                if r.status_code in (429, 500, 503):
                    last = f"{m}: {r.status_code} {r.text[:200]}"
                    if r.status_code == 429 and "quota" in r.text.lower():
                        self.dead.add(m)  # 1日の上限。今日はもう使わない
                        break
                    time.sleep(15 * (attempt + 1))
                    continue
                r.raise_for_status()
                data = r.json()
                try:
                    parts = data["candidates"][0]["content"]["parts"]
                    return _extract_json("".join(p.get("text", "") for p in parts))
                except (KeyError, IndexError, ValueError) as exc:  # 壊れたJSON・空の応答はもう一度
                    last = f"{m}: 応答を読めない ({type(exc).__name__}: {exc})"
                    continue
        raise RuntimeError(f"Gemini API が応答しません: {last}")

    def search_queries(self, news: NewsItem) -> dict:
        return self._call(QUERY_PROMPT.format(title=news.title, summary=news.summary), self.model, 0.2)

    def write_script(self, news: NewsItem, candidates: list[Reaction], n_over: int, n_jp: int,
                     topic_keys: str = "") -> dict:
        prompt = SCRIPT_PROMPT.format(
            n_over=n_over, n_jp=n_jp, topic_keys=topic_keys or "（指定なし）",
            region="日本" if news.region == "jp" else "海外",
            source_name=news.source_name,
            source_text=news.source_text()[:8000],
            reactions=_reactions_block(candidates),
        )
        return self._call(prompt, self.model, 0.5)

    def verify(self, news: NewsItem, script: dict, reactions: list[Reaction]) -> dict:
        rs = "\n".join(
            json.dumps({"id": r.id, "original": r.text, "translation_ja": r.translation_ja, "point": r.point,
                        "related": r.related}, ensure_ascii=False)
            for r in reactions
        )
        prompt = VERIFY_PROMPT.format(
            source_text=news.source_text()[:8000],
            script=json.dumps(script, ensure_ascii=False, indent=1),
            reactions=rs,
        )
        return self._call(prompt, self.verify_model, 0.0)


    def fix_numbers(self, fields: dict, numbers: list[str]) -> dict:
        """出典にない数字を使わずに、同じ意味の短い文に書き直してもらう。"""
        prompt = FIX_NUMBERS_PROMPT.format(numbers="、".join(numbers),
                                           fields=json.dumps(fields, ensure_ascii=False, indent=1))
        return self._call(prompt, self.model, 0.2)

    def qa(self, news: NewsItem, script) -> dict:
        from .qa import QA_PROMPT, qa_payload
        source, body = qa_payload(news, script)
        return self._call(QA_PROMPT.format(source=source, script=body), self.verify_model, 0.0)


class OfflineLLM:
    """ネットなしの動作確認用。サンプルデータに埋め込んだ台本と翻訳を返す。"""

    name = "offline"

    def __init__(self, fixture: dict):
        self.fixture = fixture

    def search_queries(self, news: NewsItem) -> dict:
        return self.fixture.get("queries", {"en_query": "", "ja_query": ""})

    def write_script(self, news, candidates, n_over, n_jp, topic_keys="") -> dict:
        return self.fixture["script"]

    def verify(self, news, script, reactions) -> dict:
        # 本番の LLM 検証の代わりに「すべて裏付けあり」を返す。決定的チェックは gates.py が別途行う。
        return {
            "claims": [], "translations": [{"id": r.id, "faithful": True} for r in reactions],
            "investment_advice": False, "defamation_risk": False, "confidence": 1.0,
            "_note": "offline stub",
        }

    def qa(self, news, script) -> dict:
        return self.fixture.get("qa", {"fit": {"score": 95, "note": "offline stub"}, "typos": [],
                                       "thumbnail": {"score": 95, "misleading": False, "note": "offline stub"}})
