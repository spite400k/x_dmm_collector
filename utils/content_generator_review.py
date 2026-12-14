# utils/content_generator.py

import os
import random
import re
import time
import logging
from typing import List, Dict
from urllib.parse import urlparse
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import InvalidSessionIdException, WebDriverException
from bs4 import BeautifulSoup

from openai_api.client import get_client
from openai_api.config import OPENAI_MODEL
from openai_api.usage import log_openai_usage
from openai_api.content_generator import extract_synopsis_from_soup
from utils.copy_framework_ab import (
    assigned_portal_copy_field,
    format_product_context_block,
    portal_copy_prompt_section,
)
from utils.chromedriver import chromedriver_path
from utils.dmm_review_scraper import get_doujin_reviews, get_video_reviews
from utils.screenshot import save_debug_files

client = get_client()

SUMMARY_MAX_CHARS_FOR_AI = 4000
AGE_GATE_SYNOPSIS_MARKERS = (
    "アダルトサイトとなります",
    "18歳未満の方のアクセスは固くお断り",
)

# Selenium タイムアウト（ハング時にジョブ全体を止めない）
PAGE_LOAD_TIMEOUT_SEC = 20
SCRIPT_TIMEOUT_SEC = 30
COMMAND_TIMEOUT_SEC = 30


# =========================
# 🚀 Driver生成（バッチ単位で1回だけ使う）
# =========================
def create_driver() -> webdriver.Chrome:
    options = Options()
    options.add_argument("--headless=new")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-images")
    options.page_load_strategy = "eager"

    service = Service(chromedriver_path())
    driver = webdriver.Chrome(service=service, options=options)
    driver.set_page_load_timeout(PAGE_LOAD_TIMEOUT_SEC)
    driver.set_script_timeout(SCRIPT_TIMEOUT_SEC)
    # chromedriver HTTP 読み取り（renderer 無応答時の既定 120s を短縮）
    try:
        driver.command_executor.set_timeout(COMMAND_TIMEOUT_SEC)
    except Exception:
        logging.debug("command_executor.set_timeout をスキップ", exc_info=True)

    return driver


def is_driver_alive(driver) -> bool:
    try:
        _ = driver.current_url
        return True
    except (InvalidSessionIdException, WebDriverException):
        return False


def quit_driver_safe(driver) -> None:
    if driver is None:
        return
    try:
        driver.quit()
    except (InvalidSessionIdException, WebDriverException, OSError):
        pass


def ensure_driver_alive(driver):
    """セッション切れ時は driver を再作成して返す。"""
    if driver is not None and is_driver_alive(driver):
        return driver
    logging.warning("Chrome セッション切れ → driver を再作成します")
    quit_driver_safe(driver)
    return create_driver()


def is_age_check_url(url: str | None) -> bool:
    """path / host で判定する。rurl クエリに video.dmm が含まれても年齢確認ページとみなす。"""
    parsed = urlparse(url or "")
    path = (parsed.path or "").lower()
    host = (parsed.hostname or "").lower()
    return "age_check" in path or "age_check" in host


def is_video_dmm_host(url: str | None) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host == "video.dmm.co.jp" or host.endswith(".video.dmm.co.jp")


def is_book_dmm_host(url: str | None) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host == "book.dmm.co.jp" or host.endswith(".book.dmm.co.jp")


def is_doujin_digital_floor(service: str, floor: str) -> bool:
    """同人デジタル（通常 / BL / TL）。らぶカル含む #review_anchor 経路。"""
    return service == "doujin" and str(floor or "").startswith("digital_doujin")


def is_age_gate_synopsis(text: str | None) -> bool:
    t = text or ""
    return any(marker in t for marker in AGE_GATE_SYNOPSIS_MARKERS)


def usable_saved_summary(text: str | None) -> str | None:
    """再利用できるあらすじだけ返す。空・年齢確認定型文は未取得扱い。"""
    t = (text or "").strip()
    if not t or is_age_gate_synopsis(t):
        return None
    return t


def _format_genres(genres) -> str:
    if genres is None:
        return ""
    if isinstance(genres, str):
        return genres.strip()
    names = []
    for g in genres:
        if isinstance(g, str) and g.strip():
            names.append(g.strip())
        elif isinstance(g, dict):
            name = str(g.get("name") or "").strip()
            if name:
                names.append(name)
    return " / ".join(names)


def build_fallback_synopsis(
    *,
    auto_summary: str | None = None,
    title: str | None = None,
    genres=None,
) -> str | None:
    """スクレイプ失敗時の入力。auto_summary・タイトル・ジャンルを結合する。"""
    parts = []
    t = (title or "").strip()
    if t:
        parts.append(f"タイトル: {t}")
    genre_text = _format_genres(genres)
    if genre_text:
        parts.append(f"ジャンル: {genre_text}")
    summary = usable_saved_summary(auto_summary)
    if summary:
        parts.append(summary)
    if not parts:
        return None
    return "\n".join(parts)


def apply_age_check_cookie(driver) -> None:
    try:
        driver.add_cookie(
            {
                "name": "age_check_done",
                "value": "1",
                "path": "/",
                "domain": ".dmm.co.jp",
            }
        )
    except Exception:
        logging.debug("age_check_done cookie 設定をスキップ", exc_info=True)


def handle_safe_mode(driver) -> bool:
    """年齢確認を突破する。ゲート無し/成功は True、ゲート上でクリック失敗は False。"""
    current_url = driver.current_url or ""
    logging.info("現在URL: %s", current_url)
    logging.info("title: %s", driver.title)

    selectors = [
        (By.XPATH, "//a[contains(normalize-space(.),'18歳以上なので進む')]"),
        (By.XPATH, "//a[contains(@href,'declared=yes')]"),
        (By.XPATH, "//button[.//span[normalize-space(text())='はい']]"),
        (By.XPATH, "//button[normalize-space(text())='はい']"),
        (By.XPATH, "//a[normalize-space(text())='はい']"),
        (By.LINK_TEXT, "はい"),
        (By.XPATH, "//input[@type='submit' and (@value='はい' or @name='yes')]"),
    ]

    on_age_check = is_age_check_url(current_url)
    if not on_age_check:
        # 商品ページの「参考になりましたか？ はい」は触らない。
        # 年齢確認モーダル固有のリンクだけを探す。
        try:
            age_only = selectors[:2]
            for by, selector in age_only:
                if driver.find_elements(by, selector):
                    on_age_check = True
                    break
        except Exception:
            pass
        if not on_age_check:
            return True

    clicked = False
    for by, selector in selectors:
        try:
            yes_button = WebDriverWait(driver, 3).until(
                EC.element_to_be_clickable((by, selector))
            )
            driver.execute_script("arguments[0].click();", yes_button)
            clicked = True
            logging.info("✅ セーフモード突破クリック")
            break
        except Exception:
            continue

    if not clicked:
        logging.warning("⚠ 年齢確認の「はい」ボタンを検出できませんでした")
        return False

    try:
        WebDriverWait(driver, 10).until(lambda d: not is_age_check_url(d.current_url))
        logging.info("✅ 年齢確認ページ離脱: %s", driver.current_url)
    except Exception:
        logging.warning("⚠ 年齢確認ページ離脱を確認できませんでした: %s", driver.current_url)

    apply_age_check_cookie(driver)
    return True


        
# =========================
# 🔍 レビューURL構築
# =========================
def build_review_url(product_url: str, service: str, floor: str) -> str:
    if is_doujin_digital_floor(service, floor):
        # return product_url.rstrip("/") + "/review/"
        return product_url + "#review_anchor"
    else:
        if product_url.endswith("/"):
            return product_url + "#review"
        return product_url + "#review"



# =========================
# 📝 レビュー取得
# =========================
def scrape_review_comments(product_url: str, driver, service: str, floor: str, max_reviews=20):

    review_url = build_review_url(product_url, service, floor )
    logging.info(f"🔍 レビューURL: {review_url}")

    try:
        if is_doujin_digital_floor(service, floor):
            driver.get(review_url)
            if not handle_safe_mode(driver) or is_age_check_url(driver.current_url):
                logging.warning(
                    "⚠ 年齢確認を突破できないためレビュー取得をスキップ: %s",
                    product_url,
                )
                return []
            try:
                WebDriverWait(driver, 8).until(
                    EC.presence_of_element_located(
                        (By.CSS_SELECTOR, "#review_anchor")
                    )
                )
            except Exception:
                pass
            return get_doujin_reviews(driver, product_url, max_reviews)

        # video / comic: Cookie 用に video.dmm 経由
        driver.get("https://video.dmm.co.jp/")
        if not handle_safe_mode(driver) or is_age_check_url(driver.current_url):
            logging.warning(
                "⚠ 年齢確認を突破できないためレビュー取得をスキップ: %s",
                product_url,
            )
            return []
        apply_age_check_cookie(driver)

        driver.get(review_url)
        if not handle_safe_mode(driver) or is_age_check_url(driver.current_url):
            logging.warning(
                "⚠ 年齢確認を突破できないためレビュー取得をスキップ: %s",
                product_url,
            )
            return []

        try:
            rev = WebDriverWait(driver, 12).until(
                EC.presence_of_element_located((By.ID, "review"))
            )
            driver.execute_script(
                "arguments[0].scrollIntoView({block: 'center', behavior: 'instant'});",
                rev,
            )
            WebDriverWait(driver, 5).until(
                lambda d: d.execute_script("return document.readyState") == "complete"
            )
            driver.execute_script("window.scrollBy(0, 600);")
        except Exception:
            driver.execute_script("window.scrollTo(0, 2000);")

    except InvalidSessionIdException:
        raise
    except Exception as e:
        logging.warning(f"[Review Page Error] {product_url} → {e}")
        return []

    return get_video_reviews(driver, product_url, max_reviews)


# =========================
# 📖 あらすじ取得
# =========================
def scrape_doujin_synopsis(driver, product_url: str) -> str:
    """レビュー取得済みの driver から同人あらすじを取得（別 Chrome 起動不要）。"""
    base_url = product_url.split("#")[0]
    current = (driver.current_url or "").split("#")[0]
    if base_url and base_url not in current:
        driver.get(base_url)
        if not handle_safe_mode(driver) or is_age_check_url(driver.current_url):
            logging.warning(
                "⚠ 年齢確認ページのため同人あらすじ取得を中止: %s",
                driver.current_url,
            )
            return ""
        try:
            WebDriverWait(driver, 12).until(
                EC.presence_of_element_located((By.TAG_NAME, "body"))
            )
        except Exception:
            pass

    if is_age_check_url(driver.current_url):
        logging.warning(
            "⚠ 年齢確認ページのため同人あらすじ取得を中止: %s", driver.current_url
        )
        return ""

    soup = BeautifulSoup(driver.page_source, "html.parser")
    synopsis = extract_synopsis_from_soup(soup, base_url or driver.current_url)
    if synopsis and not is_age_gate_synopsis(synopsis):
        return synopsis

    for selector in ("motion.div.productDetail", "div.mg-b20.lh4"):
        el = soup.select_one(selector)
        if el:
            text = el.get_text(separator="\n").strip()
            if len(text) >= 40 and not is_age_gate_synopsis(text):
                return text
    return ""


def _summary_text_content(driver, el) -> str:
    try:
        raw = driver.execute_script(
            "return (arguments[0].textContent || '').trim();", el
        )
        return (raw or "").strip()
    except Exception:
        return ""


def _try_video_dmm_synopsis_block(driver) -> str:
    """
    video.dmm（ビデオ videoa 等）: あらすじは <p> ではなく <br> 区切りの div に入っている。
    参考: summary_snos00168_*.html — 「特集」h2 直前の兄弟 div。
    """
    if not is_video_dmm_host(driver.current_url) or is_age_check_url(driver.current_url):
        return ""
    xpaths = (
        "//h2[contains(@class,'font-bold')][normalize-space(.)='特集']/parent::div/preceding-sibling::div[1]",
        "//h2[normalize-space(.)='特集']/parent::div/preceding-sibling::div[1]",
    )
    for xp in xpaths:
        try:
            els = driver.find_elements(By.XPATH, xp)
            if not els:
                continue
            t = _summary_text_content(driver, els[0])
            t = re.sub(r"\s+", " ", t).strip()
            if len(t) >= 40 and not is_age_gate_synopsis(t):
                return t
        except Exception:
            continue

    try:
        meta = driver.find_element(By.CSS_SELECTOR, 'meta[name="description"]')
        t = (meta.get_attribute("content") or "").strip()
        if len(t) >= 40 and not is_age_gate_synopsis(t):
            return t
    except Exception:
        pass
    return ""


def _try_comic_synopsis_block(driver) -> str:
    """
    book.dmm.co.jp (floor=comic) のあらすじ取得。
    meta description は約200文字で切れるため、折りたたみ本文 / JSON-LD を優先する。
    """
    current_url = driver.current_url or ""
    if not is_book_dmm_host(current_url) or is_age_check_url(current_url):
        return ""

    try:
        toggle = driver.find_element(
            By.CSS_SELECTOR, '[data-testid="detail-toggle-button"]'
        )
        container = toggle.find_element(By.XPATH, "./..")
        for paragraph in container.find_elements(By.TAG_NAME, "p"):
            t = re.sub(r"\s+", " ", _summary_text_content(driver, paragraph)).strip()
            if len(t) >= 40 and not is_age_gate_synopsis(t):
                return t
    except Exception:
        pass

    soup = BeautifulSoup(driver.page_source, "html.parser")
    synopsis = extract_synopsis_from_soup(soup, current_url)
    if synopsis and not is_age_gate_synopsis(synopsis):
        return synopsis

    return ""


def scrape_product_summary(product_url: str, driver) -> str:
    try:
        driver.get(product_url)
        if not handle_safe_mode(driver) or is_age_check_url(driver.current_url):
            logging.warning(
                "⚠ 年齢確認ページのためあらすじ取得を中止: %s", driver.current_url
            )
            return ""
        wait = WebDriverWait(driver, 15)

        wait.until(
            lambda d: d.find_elements(By.CSS_SELECTOR, 'meta[name="description"]')
            or d.find_elements(By.TAG_NAME, "h1")
        )

        synopsis = _try_video_dmm_synopsis_block(driver)
        if synopsis:
            logging.info("あらすじ取得成功（video.dmm: 特集直前 / meta.description）")
            return synopsis

        synopsis = _try_comic_synopsis_block(driver)
        if synopsis:
            logging.info("あらすじ取得成功（book.dmm: 見出し近傍 / meta.description）")
            return synopsis

        # フォールバック: 最長ブロック（.text は clip で欠けるので textContent）
        divs = driver.find_elements(By.XPATH, "//div")
        best_text = ""
        max_len = 0
        min_len = 80
        for div in divs:
            text = _summary_text_content(driver, div)
            text = re.sub(r"\s+", " ", text).strip()
            if (
                len(text) > min_len
                and not is_age_gate_synopsis(text)
                and "※この商品" not in text
                and "特集" not in text
                and "動作環境" not in text
                and "サンプル画像" not in text
            ):
                if len(text) > max_len:
                    max_len = len(text)
                    best_text = text

        if best_text:
            logging.info("あらすじ取得成功（最長 div ヒューリスティック）")
            return best_text

        logging.warning("⚠ あらすじ候補なし")
        return ""

    except Exception as e:
        logging.warning(f"[Summary Error] {product_url} → {e}")
        return ""




# =========================
# 🤖 AIレビュー分析
# =========================
# =========================
# 🎯 ジャンル別軸定義
# =========================
GENRE_AXIS_MAP = {
    "manga": ("作画完成度", "演出・没入感"),
    "lightnovel": ("世界観構築", "読みやすさ・テンポ"),
    "novel": ("深さ・専門性", "実用性・再現性"),
    "photobook": ("ビジュアルインパクト", "コンセプト完成度"),
}
# =========================
# 📊 総合スコア算出
# =========================
def calculate_total_score(scores: Dict) -> float:
    base_total = (
        scores["content_score"] * 0.25 +
        scores["emotion_score"] * 0.20 +
        scores["attraction_score"] * 0.15 +
        scores["genre_axis1_score"] * 0.20 +
        scores["genre_axis2_score"] * 0.20
    )
    return round(base_total, 1)

# 全文再生成は、保存件数から 5 件以上、または 2 倍以上増えたときだけ行う
REVIEW_REGEN_MIN_DELTA = 5


def review_count_warrants_regeneration(saved_count, current_count) -> bool:
    """保存済み件数に対し、AI 全文を作り直すだけの増加か。"""
    try:
        saved = int(saved_count or 0)
    except (TypeError, ValueError):
        saved = 0
    try:
        current = int(current_count or 0)
    except (TypeError, ValueError):
        current = 0
    if current <= saved:
        return False
    if saved <= 0:
        return True
    if current - saved >= REVIEW_REGEN_MIN_DELTA:
        return True
    return current >= saved * 2


def adjust_score(ai_score, review_avg, review_count):
    if review_avg is None:
        return ai_score

    # 信頼度（最大1.0）
    confidence = min(review_count / 50, 1.0)

    # レビュー平均を100点換算（例: 5点満点）
    review_score_100 = (review_avg / 5.0) * 100

    # AI 70% + レビュー30%（信頼度で変動）
    final = ai_score * (1 - 0.3 * confidence) + review_score_100 * (0.3 * confidence)

    return round(final, 1)

# =========================
# 🎯 ジャンル別スコア設定
# =========================
def getGenreConfig(genre_type):

    default_config = {
        "axes": [
            {"key": "axis1", "label": "基本評価", "weight": 0.5},
            {"key": "axis2", "label": "満足度", "weight": 0.5},
        ],
        "score_type": "standard",
        "review_bias_factor": 1.0,
    }

    switcher = {

        # =========================
        # 🎬 動画（素人）
        # =========================
        "digital_videoc": {
            "axes": [
                {"key": "realism", "label": "リアル感", "weight": 0.6},
                {"key": "excitement", "label": "興奮度", "weight": 0.4},
            ],
            "score_type": "video_amateur",
            "review_bias_factor": 1.2,  # レビュー影響強め
        },

        # =========================
        # 🎬 動画（女優・企画）
        # =========================
        "digital_videoa": {
            "axes": [
                {"key": "actress", "label": "女優魅力", "weight": 0.5},
                {"key": "production", "label": "作品クオリティ", "weight": 0.5},
            ],
            "score_type": "video_pro",
            "review_bias_factor": 1.1,
        },

        # =========================
        # 🎞️ アニメ
        # =========================
        "digital_anime": {
            "axes": [
                {"key": "visual", "label": "作画・クオリティ", "weight": 0.6},
                {"key": "fetish", "label": "フェチ性", "weight": 0.4},
            ],
            "score_type": "anime",
            "review_bias_factor": 1.0,
        },

        # =========================
        # 📚 同人誌
        # =========================
        "doujin_digital_doujin": {
            "axes": [
                {"key": "fetish", "label": "刺さり度（フェチ）", "weight": 0.7},
                {"key": "uniqueness", "label": "独自性", "weight": 0.3},
            ],
            "score_type": "doujin",
            "review_bias_factor": 0.9,  # レビュー少ないので弱め
        },

        # =========================
        # 📚 コミック
        # =========================
        "ebook_comic": {
            "axes": [
                {"key": "visual", "label": "作画・エロさ", "weight": 0.6},
                {"key": "story", "label": "ストーリー", "weight": 0.4},
            ],
            "score_type": "comic",
            "review_bias_factor": 1.0,
        },

        # =========================
        # 📖 官能小説
        # =========================
        "ebook_novel": {
            "axes": [
                {"key": "immersion", "label": "没入感", "weight": 0.7},
                {"key": "readability", "label": "読みやすさ", "weight": 0.3},
            ],
            "score_type": "novel",
            "review_bias_factor": 1.0,
        },

        # =========================
        # 📸 写真集（将来用）
        # =========================
        "ebook_photo": {
            "axes": [
                {"key": "visual", "label": "ビジュアル完成度", "weight": 0.7},
                {"key": "erotic", "label": "色気", "weight": 0.3},
            ],
            "score_type": "photo",
            "review_bias_factor": 1.1,
        },

        # =========================
        # 🎮 PCゲーム（将来用）
        # =========================
        "pcgame_digital_pcgame": {
            "axes": [
                {"key": "story", "label": "シナリオ", "weight": 0.5},
                {"key": "gameplay", "label": "ゲーム性", "weight": 0.5},
            ],
            "score_type": "game",
            "review_bias_factor": 1.0,
        },
    }

    return switcher.get(genre_type, default_config)


def build_review_insights_system_prompt(framework: str = "aidma") -> str:
    """採点ルールと AIDMA の Portal コピーの書き方を含む system プロンプト。"""
    del framework
    field = "portal_copy_aidma"
    return f"""
あなたはエンタメ作品のレビュー編集者兼スコアアナリストです。

【採点フィールド】content_score, emotion_score, attraction_score, genre_axis1_score, genre_axis2_score
・各項目100点満点の整数（0〜100）のみ出力
・あらすじとレビューの内容のみを根拠に、魅力が伝わるよう採点する
・レビューで繰り返し好評な点は、その強さを点数に反映する
・複数レビューで共通する明確な不満があるときだけ、その分を控えめに反映する（件数への言及は不要）
・市場平均や減点を前提にしない
・文体ルールは採点フィールドには適用しない

【テキストフィールド】review_digest, {field}, reader_types, warning_points
review_digest: 350〜450文字。AIDMA法（Attention→Interest→Desire→Memory→Action）で作品の魅力を要約する（分析・スコア用。Portal コピーとは別）。
  冒頭フック → 興味 → 欲求 → 覚えやすい一言 → 次に取る行動。
  好評点を先に書き、欠点の列挙で締めない。
  体言止め・評論調・論文調は禁止。「あなた」と語りかけてよい（「読者」は使わない）。
{field}: FANZA Portal 向け紹介文（280〜380文字）。下記 AIDMA ルールを適用。
reader_types: この作品に合う読者像を2〜3件、具体的な短文で列挙する。
warning_points: 購入判断に必要な具体的な条件だけ。レビューに明確な不満や前提があるときのみ0〜2件。なければ空配列。軽い好みの差や、レビューにない欠点は書かない。

【執筆原則（意見 × ユーザーファースト）】
・スペックやあらすじの再掲だけで終わらせない。「誰に」「何が」「どう刺さるか」の評価スタンスをはっきり書く
・レビューがある場合は、どんな人がどんなふうに感じているかを自分の言葉で要約し、説得力の根拠にする
・架空の視聴体験や、読者の役に立たない自我アピールは禁止（意見は読者の判断材料として出す）
・書き上げたら次を自問し、足りなければ書き直す前提で整える:
  1) 読者に魅力が伝わるか
  2) 読者が知れて嬉しい具体情報か
  3) 自分本位の装飾や冗長さになっていないか

{portal_copy_prompt_section()}

【共通禁止】
・レビュー原文の出力・引用
・JSONオブジェクト以外の出力
・登場人物はすべて18歳以上の成人として扱う
・「件数が少ないため」「レビューが少ない」「口コミが少ない」など、レビュー件数の少なさを理由にした表現
・レビュー件数・サンプルサイズ・データ不足を本文や注意点に書くこと
""".strip()


def generate_review_insights(
    reviews: List[Dict],
    html_summary: str,
    review_avg: float,
    review_count: int,
    genre_type: str,
    *,
    product_context: dict | None = None,
    content_id: str | None = None,
) -> Dict:

    config = getGenreConfig(genre_type)

    axes = config["axes"]
    score_type = config["score_type"]

    axis1 = axes[0]["label"]
    axis2 = axes[1]["label"]

    review_text_block = "レビューなし"
    if reviews:
        review_text_block = "\n".join(
            f"- ({r.get('rating', '-')}) {r.get('text', '')[:500]}"
            for r in reviews[:15]
        )

    summary_for_ai = (html_summary or "")[:SUMMARY_MAX_CHARS_FOR_AI]
    product_block = format_product_context_block(product_context)
    framework, portal_field = assigned_portal_copy_field(content_id)
    system_prompt = build_review_insights_system_prompt(framework)

    prompt = f"""
以下の作品情報を分析し、JSON を出力してください。

【各フィールドの内容】
- review_digest: AIDMA法で作品の魅力を要約（テキストフィールドのルールを適用）
- {portal_field}: Portal 紹介文（280〜380文字。AIDMA法のルールを適用）
- content_score: 内容力（採点ルールを適用）
- emotion_score: 感情インパクト（採点ルールを適用）
- attraction_score: 魅力（採点ルールを適用）
- genre_axis1_score: {axis1}（{score_type}型のジャンル特性を反映して採点）
- genre_axis2_score: {axis2}（{score_type}型のジャンル特性を反映して採点）
- reader_types: この作品に合う読者像を2〜3件（テキストフィールドのルールを適用）
- warning_points: レビューに明確な注意点があるときだけ0〜2件。なければ空配列（テキストフィールドのルールを適用）

【作品メタ（Portal コピー用）】
{product_block}

【分析コンテキスト】
ジャンル: {genre_type}（評価タイプ: {score_type}）
レビュー平均: {review_avg} / 件数: {review_count}

【あらすじ】
{summary_for_ai}

【レビュー】
{review_text_block}

【出力スキーマ】
{{
  "review_digest": "...",
  "{portal_field}": "...",
  "content_score": 0,
  "emotion_score": 0,
  "attraction_score": 0,
  "genre_axis1_score": 0,
  "genre_axis2_score": 0,
  "reader_types": ["...", "..."],
  "warning_points": []
}}
"""
    try:
        response = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt}
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=4096,
        )
        log_openai_usage(
            response,
            purpose="review_insights",
            content_id=content_id,
        )

        import json
        result = json.loads(response.choices[0].message.content)
        result.pop("portal_copy_beaf", None)

        # =========================
        # 🔥 レビュー補正適用
        # =========================
        for key in [
            "content_score",
            "emotion_score",
            "attraction_score",
            "genre_axis1_score",
            "genre_axis2_score"
        ]:
            result[key] = adjust_score(
                result.get(key, 70),
                review_avg,
                review_count
            )

        # =========================
        # 📊 総合スコア算出
        # =========================
        result["total_score"] = calculate_total_score(result)

        # =========================
        # 📈 レーダーチャート用データ
        # =========================
        result["radar_chart"] = {
            "labels": [
                "内容力",
                "感情インパクト",
                "魅力",
                axis1,
                axis2
            ],
            "values": [
                result["content_score"],
                result["emotion_score"],
                result["attraction_score"],
                result["genre_axis1_score"],
                result["genre_axis2_score"]
            ]
        }

        return result

    except Exception as e:
        logging.warning(f"[AI Error] {e}")
        return {}