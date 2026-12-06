import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

"""
BL/TL サイト用: 週間ランキングを作成する。

接続先は BL/TL 用 Supabase Postgres（BLTL_DB_* または SUPABASE_URL2 からホストを導出）。
環境変数:
  - BLTL_DB_PASSWORD: 必須（BL/TL DB の postgres パスワード）。BLTL_DB_URL（Session pooler）推奨
  - BLTL_DB_HOST: 任意（省略時は BLTL_SUPABASE_URL / SUPABASE_URL2 から導出）
  - BLTL_DB_NAME / BLTL_DB_USER / BLTL_DB_PORT: 任意
"""
from datetime import date
import os
from urllib.parse import urlparse
from psycopg2.extras import RealDictCursor
from dotenv import load_dotenv
import logging
from db.postgres_connect import connect_from_env
from openai_api.client import get_client
from openai_api.config import OPENAI_MODEL
from utils.logger import setup_logger
from utils.weekly_ranking_selection import (
    completed_iso_year_week,
    fetch_weekly_ranking_rows,
    previous_completed_iso_year_week,
)

# BL/TL も候補が少ないため、発売日下限なし（配信済み全件）を対象にする
BLTL_RANKING_RELEASE_WINDOW_DAYS = 0

DEFAULT_BLTL_SUPABASE_URL = "https://hrlgpdyffhgtwtaibxfa.supabase.co"

load_dotenv()

client = get_client()

# ----------------------------------------------------
# 設定
# ----------------------------------------------------
setup_logger()


def _bltl_db_host() -> str:
    explicit = os.getenv("BLTL_DB_HOST")
    if explicit:
        return explicit
    url = (
        os.getenv("BLTL_SUPABASE_URL")
        or os.getenv("SUPABASE_URL2")
        or DEFAULT_BLTL_SUPABASE_URL
    )
    ref = urlparse(url).hostname.split(".")[0]
    return f"db.{ref}.supabase.co"


def get_connection():
    password = os.getenv("BLTL_DB_PASSWORD")
    if not password and not os.getenv("BLTL_DB_URL"):
        raise RuntimeError(
            "BLTL_DB_PASSWORD または BLTL_DB_URL が未設定です。"
            "BL/TL 用 Supabase の Database password / Session pooler URI を .env に設定してください。"
        )
    # BLTL_DB_URL（Session pooler）推奨。直結は IPv6 のみ。
    return connect_from_env(
        "BLTL_DB",
        host_fallback=_bltl_db_host,
        label="BLTL_DB",
    )


# ----------------------------------------------------
# ユーティリティ関数
# ----------------------------------------------------
def get_year_week(target_date=None):
    return completed_iso_year_week(target_date)


def get_previous_year_week(target_date=None):
    return previous_completed_iso_year_week(target_date)


def generate_ai_summary(service, floor, year, week, rows):
    try:
        ranking_text = []

        for row in rows[:10]:
            change = ""
            if row["is_new"]:
                change = "（初登場）"
            elif row["rank_diff"] is not None:
                if row["rank_diff"] > 0:
                    change = f"（先週比 +{row['rank_diff']}）"
                elif row["rank_diff"] < 0:
                    change = f"（先週比 {row['rank_diff']}）"
                else:
                    change = "（順位変動なし）"

            ranking_text.append(
                f"{row['rank']}位: {row['title']} "
                f"レビュー{row['review_count']}件 "
                f"平均評価{row['avg_rating']} "
                f"{change}"
            )

        prompt = f"""
あなたは日本の電子書籍市場に詳しいSEOライターです。

{year}年第{week}週の{service}/{floor}ジャンル人気ランキングTOP20の総評を書いてください。

▼ランキング上位データ
{chr(10).join(ranking_text)}

▼条件
・300〜500文字
・自然で読みやすい日本語
・順位変動や初登場作品を分析
・レビュー数や評価傾向も分析
・市場トレンド視点を含める
・SEOを意識
・過激な表現は避け、一般向けに読みやすい表現にする
"""

        response = client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=[
                {"role": "system", "content": "あなたはプロのランキング分析ライターです。"},
                {"role": "user", "content": prompt},
            ],
        )

        return response.choices[0].message.content.strip()

    except Exception:
        logging.exception("AI summary generation failed")
        return None


# ----------------------------------------------------
# 週次ランキング生成
# ----------------------------------------------------
def generate_weekly_ranking(conn, service, floor, *, force: bool = False):
    year, week = get_year_week()

    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            slug = f"{service}-{floor}-{year}-week{week:02d}"

            cur.execute(
                """
                SELECT 1
                FROM dmm_weekly_rankings
                WHERE slug = %s
                LIMIT 1
            """,
                (slug,),
            )

            if cur.fetchone():
                if not force:
                    logging.info(f"Already exists: {service}/{floor}")
                    return
                logging.info(f"Force regenerate: deleting existing {slug}")
                cur.execute("DELETE FROM dmm_weekly_rankings WHERE slug = %s", (slug,))
                cur.execute(
                    "DELETE FROM dmm_weekly_ranking_pages WHERE slug = %s",
                    (slug,),
                )

            cur.execute(
                "SELECT MAX(snapshot_date) AS snapshot_date FROM trn_dmm_score_history"
            )
            snapshot_row = cur.fetchone()

            if not snapshot_row["snapshot_date"]:
                logging.warning("snapshot_dateが存在しません")
                return

            snapshot_date = snapshot_row["snapshot_date"]
            if snapshot_date is None:
                snapshot_date = date.today()

            rows = fetch_weekly_ranking_rows(
                cur,
                service,
                floor,
                release_window_days=BLTL_RANKING_RELEASE_WINDOW_DAYS,
            )

            if not rows:
                logging.warning(f"No ranking data for {service}/{floor}")
                return

            prev_year, prev_week = get_previous_year_week()

            cur.execute(
                """
                SELECT content_id, rank
                FROM dmm_weekly_rankings
                WHERE service = %s
                AND floor = %s
                AND year = %s
                AND week = %s
            """,
                (service, floor, prev_year, prev_week),
            )

            prev_rows = cur.fetchall()
            prev_rank_map = {r["content_id"]: r["rank"] for r in prev_rows}
            for idx, row in enumerate(rows):
                current_rank = idx + 1
                prev_rank = prev_rank_map.get(row["content_id"])

                if prev_rank:
                    rank_diff = prev_rank - current_rank
                else:
                    rank_diff = None

                row["rank"] = current_rank
                row["prev_rank"] = prev_rank
                row["rank_diff"] = rank_diff
                row["is_new"] = prev_rank is None

            summary_text = generate_ai_summary(service, floor, year, week, rows)

            if summary_text:
                cur.execute(
                    """
                    INSERT INTO dmm_weekly_ranking_pages
                    (slug, service, floor, year, week, summary)
                    VALUES (%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (slug) DO NOTHING
                """,
                    (slug, service, floor, year, week, summary_text),
                )

            for idx, row in enumerate(rows):
                rank = idx + 1

                cur.execute(
                    """
                    INSERT INTO dmm_weekly_rankings
                    (slug, service, floor, year, week, rank,
                    content_id, final_score,
                    review_count, avg_rating,
                    snapshot_date, is_new, rank_diff)
                    VALUES (%s,%s,%s,%s,%s,%s,
                            %s,%s,
                            %s,%s,
                            %s,%s,%s)
                """,
                    (
                        slug,
                        service,
                        floor,
                        year,
                        week,
                        rank,
                        row["content_id"],
                        row["final_score"],
                        row["review_count"],
                        row["avg_rating"],
                        snapshot_date,
                        row["is_new"],
                        row["rank_diff"],
                    ),
                )

            logging.info(f"Generated: {service}/{floor}")

    except Exception:
        logging.exception("Ranking generation failed")
        raise


def run_all_rankings(conn, *, force: bool = False):
    categories = [
        ("doujin", "digital_doujin_bl"),
        ("doujin", "digital_doujin_tl"),
        ("ebook", "tl"),
        ("ebook", "bl"),
    ]
    for service, floor in categories:
        generate_weekly_ranking(conn, service, floor, force=force)


# ----------------------------------------------------
# メイン
# ----------------------------------------------------
def main():
    import argparse

    parser = argparse.ArgumentParser(description="BL/TL 週次ランキング生成")
    parser.add_argument(
        "--force",
        action="store_true",
        help="同一週の既存行を削除して再生成する",
    )
    args = parser.parse_args()

    logging.info("=== BL/TL: 週次ランキング生成開始 ===")

    conn = None
    try:
        conn = get_connection()
        run_all_rankings(conn, force=args.force)
        conn.commit()
        logging.info("=== BL/TL: 週次ランキング生成完了 ===")

    except Exception:
        if conn:
            conn.rollback()
        logging.exception("BL/TL: 週次ランキング生成失敗")

    finally:
        if conn:
            conn.close()


if __name__ == "__main__":
    main()
