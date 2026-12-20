"""일본 별자리 운세를 가져와 한국어로 번역해 디스코드 채널에 '카드(임베드)'로 한 번 올리고 끝나는 스크립트.

PC를 켜 둘 필요가 없도록 GitHub Actions가 매일 정해진 시각에 이 파일을 한 번 실행합니다.
(내 컴퓨터에서 시험할 때는 `python run_once.py`)

- 평일(월~금): 朝日放送 おはよう朝日です
- 주말(토·일): テレビ朝日 グッド！モーニング
- 일본(JST)과 한국(KST)은 시차가 없어서 날짜 계산이 간단합니다.

필요한 환경변수 (GitHub에서는 Secrets에 저장)
  DISCORD_TOKEN      디스코드 봇 토큰
  CHANNEL_ID         글을 올릴 채널 ID
  GEMINI_API_KEY     Google Gemini API 키 (무료)
선택
  GEMINI_MODEL       쉼표로 여러 개 가능 (기본: gemini-3.6-flash,gemini-3.5-flash-lite)
  MAX_TRIES          운세가 아직 안 올라왔을 때 재시도 횟수 (기본 4)
  RETRY_MINUTES      재시도 간격(분) (기본 10)
  DEBUG_DUMP=1       가져온 페이지를 page_dump.txt / page_raw.html 로 저장 (문제 확인용)
"""

import datetime as dt
import json
import os
import re
import sys
import time
import zoneinfo

import requests
from bs4 import BeautifulSoup, NavigableString
from google import genai
from google.genai import types

KST = zoneinfo.ZoneInfo("Asia/Seoul")

WEEKDAY_URL = "https://www.asahi.co.jp/ohaasa/week/horoscope/"
WEEKEND_URL = "https://www.tv-asahi.co.jp/goodmorning/uranai/"
WEEKDAY_NAME = "아사히방송 · 오하아사 별자리 운세"
WEEKEND_NAME = "TV아사히 · 굿 모닝 고고 별자리 운세"

MODELS = [m.strip() for m in os.environ.get("GEMINI_MODEL", "gemini-3.6-flash,gemini-3.5-flash-lite").split(",") if m.strip()]
MAX_TRIES = int(os.environ.get("MAX_TRIES", 4))
RETRY_MINUTES = float(os.environ.get("RETRY_MINUTES", 10))

# ───────────────────────── 모양 설정 (여기만 고치면 디자인이 바뀝니다) ─────────────────────────
COLOR_HEADER = 0x9B59B6         # 맨 위 카드(제목/넘버원) 왼쪽 띠 색 (보라)
COLOR_TOP3 = 0xF1C40F           # 1~3위 카드 색 (금색)
COLOR_REST = 0x7289DA           # 4~12위 카드 색 (블루퍼플)
TITLE = "🔮 오늘의 별자리 운세"
RANK_ICONS = {1: "🥇", 2: "🥈", 3: "🥉"}   # 4위 이하는 아이콘 없이 "4위"로 표시
LAST_RANK_ICON = "💦"            # 꼴찌에 붙는 아이콘 (원치 않으면 "" 로)
SIGN_EMOJI = {
    "양자리": "♈", "황소자리": "♉", "쌍둥이자리": "♊", "게자리": "♋",
    "사자자리": "♌", "처녀자리": "♍", "천칭자리": "♎", "전갈자리": "♏",
    "사수자리": "♐", "염소자리": "♑", "물병자리": "♒", "물고기자리": "♓",
}
# 별점 아이콘: 항목 이름 -> (채워진 칸, 빈 칸). 지금은 채워진 칸 아이콘만 화면에 나옵니다
RATING_ICONS = {
    "금전운": ("🪙", "⚪"),
    "연애운": ("❤️", "🤍"),
    "직장운": ("🔷", "▫️"),
    "일운": ("🔷", "▫️"),
    "건강운": ("💚", "🤍"),
}
DEFAULT_RATING_ICON = ("⭐", "☆")
NUMBER_ONE_ICONS = {"전체운": "🌟", "금전운": "🪙", "연애운": "❤️", "직장운": "🔷", "일운": "🔷", "건강운": "💚"}
EXTRA_ICONS = {"럭키 컬러": "🎨", "행운의 열쇠": "🗝️", "럭키 아이템": "🍀"}  # 그 밖의 항목은 ✨
WEEKDAYS_KO = "월화수목금토일"
# ─────────────────────────────────────────────────────────────────────────────────────────

SIGNS = list(SIGN_EMOJI)  # 표준 12별자리 (한국어)

PROMPT = """아래는 일본 TV 방송사의 별자리 운세 페이지에서 가져온 텍스트입니다.
오늘 날짜는 {today} 입니다.

[별자리 이름 대응표 - 반드시 이대로 한국어로 바꾸세요]
おひつじ座/牡羊座=양자리, おうし座/牡牛座=황소자리, ふたご座/双子座=쌍둥이자리, かに座/蟹座=게자리,
しし座/獅子座=사자자리, おとめ座/乙女座=처녀자리, てんびん座/天秤座=천칭자리, さそり座/蠍座=전갈자리,
いて座/射手座=사수자리, やぎ座/山羊座=염소자리, みずがめ座/水瓶座=물병자리, うお座/魚座=물고기자리

[페이지는 보통 이런 구역으로 이루어져 있습니다]
(가) 순위 표: 1위~12위에 어떤 별자리가 들어가는지 (예: "1 かに座", "2 うお座" ...)
(나) 넘버원 표: 전체운/금전운/연애운/직장운/건강운 각각의 1위 별자리 (예: 全体運 かに座)
(다) 별자리별 상세: 별자리마다 기간(예: 3/21~4/19), 운세 본문, ラッキーカラー, 幸運のカギ 등
    ※ 상세는 순위순이 아니라 양자리부터 물고기자리 순서(별자리 순)로 나올 수 있습니다.
(구역 구성이 이와 다르면, 순위와 상세가 한 목록에 같이 있을 수 있습니다. 그때는 그 목록에서 둘 다 뽑으세요.)

[참고] 텍스트 중 `[img:파일명]` 은 페이지의 이미지 표시입니다. 운세 내용이 아니므로 번역에 넣지 마세요.

할 일:
1. 날짜는 월·일(그리고 요일)만 비교하세요. 페이지에 연도가 없는 것은 문제가 아닙니다.
   오늘 운세가 없으면(월·일이 다르거나 운세 내용이 없으면) match=false 로 하고 reason 에 한 줄로 이유를 쓰세요.
2. 오늘 운세가 있으면 match=true 로 하고 다음을 채우세요.
   - ranking: (가)의 순위 표 그대로. 12개, 순위(rank)와 별자리(sign)가 각각 중복 없이.
   - number_one: (나)의 넘버원 표. label 은 한국어(전체운, 금전운, 연애운, 직장운, 건강운), sign 은 별자리. 없으면 빈 배열.
   - details: (다)의 별자리별 상세 12개. 별자리마다 정확히 한 번씩.
       · period: 페이지의 기간 표기 그대로 (예: "3/21~4/19"), 없으면 빈 문자열
       · text: 운세 본문. 원문의 의미와 문장 수를 그대로 유지해 충실하게 번역하세요.
               의역·요약·추가·생략 금지. 말투는 부드러운 "~해요" 체.
       · extras: 본문 아래의 글자 항목들(ラッキーカラー → "럭키 컬러", 幸運のカギ → "행운의 열쇠" 등)을 label/value 쌍으로.
                 value 도 번역하세요(예: 紫 → 보라색, マナーブック → 매너북).
3. 순위는 반드시 (가)의 표에서 가져오고, 상세 내용은 반드시 같은 별자리의 (다) 블록에서 가져오세요.
   서로 다른 별자리의 내용을 섞지 마세요. 페이지에 없는 내용은 절대 지어내지 마세요.

[페이지 텍스트]
{page_text}
"""

_SIGN_ENUM = {"type": "string", "enum": SIGNS}
RESPONSE_SCHEMA = {
    "type": "object",
    "properties": {
        "match": {"type": "boolean"},
        "reason": {"type": "string"},
        "ranking": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"rank": {"type": "integer"}, "sign": _SIGN_ENUM},
                "required": ["rank", "sign"],
            },
        },
        "number_one": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"label": {"type": "string"}, "sign": _SIGN_ENUM},
                "required": ["label", "sign"],
            },
        },
        "details": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sign": _SIGN_ENUM,
                    "period": {"type": "string"},
                    "text": {"type": "string"},
                    "extras": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"label": {"type": "string"}, "value": {"type": "string"}},
                            "required": ["label", "value"],
                        },
                    },
                },
                "required": ["sign", "text"],
            },
        },
    },
    "required": ["match"],
}


# ───────────────────────────── 페이지 가져오기 ─────────────────────────────
def pick_source(now: dt.datetime) -> tuple[str, str]:
    """(URL, 출처 이름)"""
    if now.weekday() >= 5:
        return WEEKEND_URL, WEEKEND_NAME
    return WEEKDAY_URL, WEEKDAY_NAME


MIN_TEXT_CHARS = 500  # 이보다 짧으면 자바스크립트로 나중에 채워지는 페이지로 보고 브라우저로 다시 읽습니다
# 사이트가 "브라우저가 아닌 접속"을 거절(406/403)하는 일이 있어서, 평범한 크롬 브라우저처럼 접속합니다
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
BROWSER_HEADERS = {
    "User-Agent": UA,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ja,en-US;q=0.8,en;q=0.6",
}


def html_to_text(html: str) -> str:
    """HTML → 텍스트. 이미지는 [img:파일명] 표시로 남깁니다(별점 아이콘 판독용)."""
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "header", "footer", "nav"]):
        tag.decompose()
    for img in soup.find_all("img"):
        src = (img.get("src") or img.get("data-src") or "").split("?")[0]
        name = src.rsplit("/", 1)[-1]
        alt = (img.get("alt") or "").strip()
        mark = f"[img:{name}" + (f" alt={alt}" if alt else "") + "]"
        img.replace_with(NavigableString("\n" + mark + "\n"))
    lines = [ln.strip() for ln in soup.get_text("\n").splitlines()]
    return "\n".join(ln for ln in lines if ln)[:40000]


def render_html(url: str) -> str:
    """진짜 브라우저(Chromium)로 열어 자바스크립트가 채운 뒤의 HTML을 가져옵니다."""
    from playwright.sync_api import sync_playwright  # 필요할 때만 불러옵니다

    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            page = browser.new_page(user_agent=UA, locale="ja-JP", extra_http_headers={"Accept-Language": BROWSER_HEADERS["Accept-Language"]})
            # 광고·분석 스크립트가 계속 통신해서 "networkidle"(통신이 완전히 멈춤)이 오지 않는 페이지가 있어서,
            # 화면 뼈대가 뜨면(domcontentloaded) 곧바로 진행하고 통신이 잠잠해지는 건 잠깐만 기다립니다
            page.goto(url, wait_until="domcontentloaded", timeout=60000)
            try:
                page.wait_for_load_state("networkidle", timeout=15000)
            except Exception:
                pass
            page.wait_for_timeout(3000)
            # 아래쪽 카드(지연 로딩)도 불러오도록 끝까지 천천히 내립니다
            for _ in range(12):
                page.mouse.wheel(0, 2500)
                page.wait_for_timeout(500)
            page.wait_for_timeout(1500)
            return page.content()
        finally:
            browser.close()


def fetch_page(url: str) -> tuple[str, str]:
    """(원본 HTML, 정리된 텍스트). 일반 접속이 거절되거나 글자가 너무 적으면 진짜 브라우저로 다시 읽습니다."""
    html = text = ""
    try:
        resp = requests.get(url, headers=BROWSER_HEADERS, timeout=30)
        resp.raise_for_status()
        resp.encoding = resp.apparent_encoding
        html, text = resp.text, html_to_text(resp.text)
    except requests.RequestException as e:
        print(f"일반 접속이 거절되거나 실패했어요 ({e}) → 브라우저로 다시 읽습니다")
    if len(text) < MIN_TEXT_CHARS:
        if text:
            print(f"정적 HTML의 글자가 {len(text)}자뿐이라 브라우저로 다시 읽습니다")
            print("  (정적 HTML 앞부분)", text[:150].replace("\n", " / "))
        html = render_html(url)
        text = html_to_text(html)
    return html, text


# ───────────────────────────── Gemini 번역/정리 ─────────────────────────────
def validate(data: dict) -> None:
    """AI가 순위/별자리를 섞거나 중복시키지 않았는지 코드로 검사합니다."""
    ranking = data.get("ranking") or []
    ranks = sorted(r["rank"] for r in ranking)
    if ranks != list(range(1, 13)):
        raise ValueError(f"순위가 1~12위로 정확히 12개가 아니에요: {ranks}")
    if sorted(r["sign"] for r in ranking) != sorted(SIGNS):
        raise ValueError("순위표에 별자리가 중복되거나 빠졌어요")
    details = data.get("details") or []
    if sorted(d["sign"] for d in details) != sorted(SIGNS):
        raise ValueError("별자리별 상세가 12개 별자리에 한 번씩 있지 않아요")
    if any(not d["text"].strip() for d in details):
        raise ValueError("운세 본문이 빈 별자리가 있어요")


def ask_gemini(model: str, prompt: str, schema: dict) -> dict:
    client = genai.Client()  # GEMINI_API_KEY 환경변수를 자동으로 사용
    resp = client.models.generate_content(
        model=model,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=schema,
        ),
    )
    return json.loads(resp.text)


def call_gemini(model: str, page_text: str, today: str) -> dict:
    data = ask_gemini(model, PROMPT.format(today=today, page_text=page_text), RESPONSE_SCHEMA)
    if data.get("match"):
        validate(data)
    return data


# ───────────────────────────── 별점 아이콘 읽기 (따로, 검증하면서) ─────────────────────────────
RATING_LABELS = ["금전운", "연애운", "직장운", "건강운"]
RATING_LABEL_JP = ("金運", "金運", "恋愛運", "仕事運", "健康運")  # 페이지에 이 글자가 많이 보이면 별점이 있는 페이지

RATINGS_PROMPT = """아래는 일본 별자리 운세 페이지의 텍스트입니다.
`[img:파일명]` 또는 `[img:파일명 alt=...]` 은 페이지의 이미지입니다.

각 별자리의 상세 블록에는 金運(금전운)·恋愛運(연애운)·仕事運(직장운)·健康運(건강운) 같은 항목이 있고,
항목 이름(글자이거나 이미지 alt) 뒤에 코인·하트·다이아 같은 점수 아이콘이 여러 개 이어집니다.

할 일: 별자리 상세 블록마다, 그 안에 있는 항목마다 다음을 세어 ratings 에 담으세요.
- sign: 별자리 (おひつじ座=양자리, おうし座=황소자리, ふたご座=쌍둥이자리, かに座=게자리, しし座=사자자리,
        おとめ座=처녀자리, てんびん座=천칭자리, さそり座=전갈자리, いて座=사수자리, やぎ座=염소자리,
        みずがめ座=물병자리, うお座=물고기자리)
- label: 금전운 / 연애운 / 직장운 / 건강운 중 하나
- max: 그 항목 이름 바로 뒤에 이어지는 점수 아이콘의 전체 개수
- score: 그중 '켜진(채워진)' 아이콘의 개수. 켜진 아이콘은 왼쪽부터 이어지며, 파일명 차이
         (on/off, 색 있음/회색, full/empty 등)로 구분합니다. 모두 같은 파일이면 전부 켜진 것입니다.

규칙: 12개 별자리 모두, 그 별자리에 있는 항목을 빠짐없이 적으세요. 같은 항목이면 별자리가 달라도 max 는 같습니다.
다른 별자리의 아이콘을 섞어 세지 마세요. 페이지 맨 위의 순위 표/넘버원 표의 아이콘은 세지 마세요.

[페이지 텍스트]
{page_text}
"""

RATINGS_SCHEMA = {
    "type": "object",
    "properties": {
        "ratings": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sign": _SIGN_ENUM,
                    "label": {"type": "string", "enum": RATING_LABELS},
                    "score": {"type": "integer"},
                    "max": {"type": "integer"},
                },
                "required": ["sign", "label", "score", "max"],
            },
        }
    },
    "required": ["ratings"],
}


def icon_runs(page_text: str) -> int:
    """`[img:...]` 이미지가 3개 이상 연달아 나오는 덩어리 수 (코인·하트 같은 점수 아이콘 줄)"""
    runs = cur = 0
    for ln in page_text.splitlines():
        if ln.startswith("[img:"):
            cur += 1
        else:
            runs += cur >= 3
            cur = 0
    return runs + (cur >= 3)


def ratings_expected(page_text: str) -> bool:
    """페이지에 별점 항목이 별자리마다 있는 것처럼 보이는지 (항목 글자가 많거나, 아이콘 줄이 많을 때)"""
    labels = sum(page_text.count(w) for w in set(RATING_LABEL_JP))
    return labels >= 12 or icon_runs(page_text) >= 12


def validate_ratings(rows: list[dict]) -> None:
    if not rows:
        raise ValueError("별점이 비어 있어요")
    for r in rows:
        if not (1 <= r["max"] <= 10 and 0 <= r["score"] <= r["max"]):
            raise ValueError(f"별점 값이 이상해요: {r}")
    signs = {r["sign"] for r in rows}
    if signs != set(SIGNS):
        raise ValueError(f"별점이 없는 별자리가 있어요: {sorted(set(SIGNS) - signs)}")
    maxes: dict[str, set] = {}
    for r in rows:
        maxes.setdefault(r["label"], set()).add(r["max"])
    for label, ms in maxes.items():
        if len(ms) != 1:
            raise ValueError(f"{label}의 아이콘 개수가 별자리마다 달라요: {sorted(ms)}")
    seen = set()
    for r in rows:
        key = (r["sign"], r["label"])
        if key in seen:
            raise ValueError(f"별점이 중복됐어요: {key}")
        seen.add(key)


def fetch_ratings(page_text: str, tries_per_model: int = 2) -> list[dict] | None:
    """별점 줄을 돌려줍니다. 별점이 없는 페이지면 []. 읽기에 실패하면 None."""
    if not ratings_expected(page_text):
        print("별점 항목이 없는 페이지로 보여요 (건너뜀)")
        return []
    for model in MODELS:
        for attempt in range(1, tries_per_model + 1):
            try:
                rows = ask_gemini(model, RATINGS_PROMPT.format(page_text=page_text), RATINGS_SCHEMA)["ratings"]
                validate_ratings(rows)
                print(f"[{model}] 별점 읽기 성공 ({len(rows)}개 항목)")
                return rows
            except Exception as e:
                print(f"[{model}] 별점 읽기 실패 {attempt}/{tries_per_model}: {e}")
    return None


def translate(page_text: str, today: str) -> dict:
    """모델을 순서대로 시도합니다. 검증까지 통과한 결과만 돌려줍니다."""
    last_err = None
    for model in MODELS:
        try:
            data = call_gemini(model, page_text, today)
            print(f"[{model}] 사용")
            return data
        except Exception as e:
            print(f"[{model}] 실패: {e}")
            last_err = e
    raise RuntimeError(f"모든 모델이 실패했어요: {last_err}")


# ───────────────────────────── 디스코드 카드 만들기 ─────────────────────────────
def rating_line(r: dict) -> str | None:
    label, score, mx = r["label"], r["score"], r["max"]
    if not (1 <= mx <= 10 and 0 <= score <= mx):  # 이상한 값은 버립니다
        return None
    full, _empty = RATING_ICONS.get(label, DEFAULT_RATING_ICON)  # 빈 칸 아이콘은 쓰지 않고, 켜진 개수만 보여줍니다
    return f"**{label}**  {full * score if score else '–'}"


def sign_field(r: dict, it: dict, last_rank: int | None) -> dict:
    rank, sign = r["rank"], r["sign"]
    rank_label = f"{RANK_ICONS[rank]} {rank}위" if rank in RANK_ICONS else f"{rank}위"
    name = f"{rank_label}  ·  {SIGN_EMOJI.get(sign, '✨')}\ufe0f {sign}"
    if rank == last_rank and LAST_RANK_ICON:
        name += f"  {LAST_RANK_ICON}"

    lines = []
    if it.get("period"):
        lines.append(f"*({it['period']})*")
    lines.append(it["text"])

    # 운세 점수와 럭키 항목: 한 줄에 하나씩, 인용 블록(왼쪽 세로선)으로 묶어서 보여줍니다
    box = [f"> {t}" for t in (rating_line(x) for x in it.get("ratings", [])) if t]
    box += [f"> {EXTRA_ICONS.get(e['label'], '✨')} **{e['label']}**  {e['value']}" for e in it.get("extras", [])]
    if box:
        lines.append("")  # 본문과 한 칸 띄우기
        lines.extend(box)
    return {"name": name[:256], "value": "\n".join(lines)[:1024], "inline": False}


def embed_size(e: dict) -> int:
    n = len(e.get("title", "")) + len(e.get("description", "")) + len(e.get("footer", {}).get("text", ""))
    return n + sum(len(f["name"]) + len(f["value"]) for f in e.get("fields", []))


def build_embeds(data: dict, now: dt.datetime, url: str, source_name: str) -> list[dict]:
    """[헤더(넘버원)] + [1~3위] + [4~12위] 카드 목록"""
    date_str = f"{now.year}년 {now.month}월 {now.day}일 ({WEEKDAYS_KO[now.weekday()]})"
    header = {
        "title": TITLE,
        "url": url,
        "description": f"**{date_str}**\n순위가 높을수록 오늘 운이 좋은 별자리예요!",
        "color": COLOR_HEADER,
    }
    if data.get("number_one"):
        header["description"] += "\n\n🏆 **오늘의 넘버원**"
        header["fields"] = [
            {
                "name": f"{NUMBER_ONE_ICONS.get(n['label'], '✨')} {n['label']}",
                "value": f"{SIGN_EMOJI.get(n['sign'], '')}\ufe0f {n['sign']}",
                "inline": True,
            }
            for n in data["number_one"]
        ]

    detail_by_sign = {d["sign"]: d for d in data["details"]}
    ranking = sorted(data["ranking"], key=lambda x: x["rank"])
    last_rank = ranking[-1]["rank"] if ranking else None
    # 순위는 순위표에서, 내용은 같은 별자리의 상세에서 (섞이지 않음)
    fields = [sign_field(r, detail_by_sign[r["sign"]], last_rank) for r in ranking]

    top3 = {"title": "🏅 TOP 3", "color": COLOR_TOP3, "fields": fields[:3]}
    rest = {
        "title": "📋 4위 ~ 12위",
        "color": COLOR_REST,
        "fields": fields[3:],
        "footer": {"text": f"출처: {source_name}" + ("  ·  ⚠️ 별점 아이콘을 읽지 못했어요" if data.get("ratings_failed") else "")},
        "timestamp": now.isoformat(),
    }
    return [header, top3, rest]


def chunk_embeds(embeds: list[dict], limit: int = 5500) -> list[list[dict]]:
    """디스코드는 한 메시지에 카드 합계 6000자 제한이 있어서, 넘으면 메시지를 나눕니다."""
    chunks, cur, size = [], [], 0
    for e in embeds:
        n = embed_size(e)
        if cur and size + n > limit:
            chunks.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += n
    if cur:
        chunks.append(cur)
    return chunks


# ───────────────────────────── 디스코드로 보내기 ─────────────────────────────
def send_discord(payload: dict) -> None:
    channel_id = os.environ["CHANNEL_ID"].strip()
    headers = {"Authorization": f"Bot {os.environ['DISCORD_TOKEN'].strip()}"}
    url = f"https://discord.com/api/v10/channels/{channel_id}/messages"
    for _ in range(2):
        r = requests.post(url, headers=headers, json=payload, timeout=30)
        if r.status_code == 429:  # 너무 빨리 보냈을 때: 안내된 시간만큼 기다렸다 한 번 더
            time.sleep(float(r.json().get("retry_after", 2)) + 0.5)
            continue
        break
    if not r.ok:
        hint = {
            401: "봇 토큰이 틀렸어요 (DISCORD_TOKEN 확인)",
            403: "봇이 그 채널에 글을 쓸 권한이 없어요 (채널 권한 확인)",
            404: "채널을 찾을 수 없어요 (CHANNEL_ID 확인, 봇이 서버에 들어와 있는지 확인)",
        }.get(r.status_code, "")
        raise RuntimeError(f"디스코드 전송 실패 {r.status_code}: {hint} {r.text[:200]}")


# ───────────────────────────── 실행 ─────────────────────────────
def build_once() -> list[dict] | None:
    now = dt.datetime.now(KST)
    url, source_name = pick_source(now)
    today = f"{now.year}년 {now.month}월 {now.day}일 ({WEEKDAYS_KO[now.weekday()]}요일)"
    raw_html, page_text = fetch_page(url)
    print(f"페이지 텍스트 {len(page_text)}자 ({url})")
    if os.environ.get("DEBUG_DUMP"):
        with open("page_dump.txt", "w", encoding="utf-8") as f:
            f.write(f"URL: {url}\n글자수: {len(page_text)}\n\n{page_text}")
        with open("page_raw.html", "w", encoding="utf-8") as f:
            f.write(raw_html)
        print("page_dump.txt, page_raw.html 에 저장")
    data = translate(page_text, today)
    if not data.get("match"):
        print(f"오늘 운세 없음: {data.get('reason', '')}")
        return None
    ratings = fetch_ratings(page_text)
    if ratings is None:
        data["ratings_failed"] = True  # 운세 글은 올리되 카드에 알립니다
    else:
        by_sign = {d["sign"]: d for d in data["details"]}
        for r in ratings:
            by_sign[r["sign"]].setdefault("ratings", []).append(
                {"label": r["label"], "score": r["score"], "max": r["max"]}
            )
    return build_embeds(data, now, url, source_name)


def main() -> int:
    last_problem = "알 수 없는 문제"
    for attempt in range(1, MAX_TRIES + 1):
        print(f"--- 시도 {attempt}/{MAX_TRIES} ---")
        try:
            embeds = build_once()
            if embeds is not None:
                for chunk in chunk_embeds(embeds):
                    send_discord({"embeds": chunk})
                print("✅ 디스코드에 올렸어요")
                return 0
            last_problem = "아직 오늘 날짜의 운세가 올라오지 않았어요"
        except Exception as e:
            print(f"오류: {e}")
            last_problem = str(e)
        if attempt < MAX_TRIES:
            print(f"{RETRY_MINUTES:g}분 뒤 다시 시도합니다")
            time.sleep(RETRY_MINUTES * 60)

    # 끝까지 실패하면 채널에 알림을 남기고, 깃허브에는 '실패'로 표시합니다.
    try:
        send_discord({"content": f"⚠️ 오늘의 별자리 운세를 올리지 못했어요: {last_problem}"[:1900]})
    except Exception as e:
        print(f"알림 전송도 실패: {e}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
