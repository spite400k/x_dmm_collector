"""BL/TL サイト用 Supabase クライアント（プロジェクト URL がデフォルトと異なる）"""

from supabase import create_client, Client
from supabase.lib.client_options import SyncClientOptions as ClientOptions
import os
from dotenv import load_dotenv

from db.supabase_http import create_supabase_httpx_client

load_dotenv()

# BL/TL production の Supabase（必要なら BLTL_SUPABASE_URL / SUPABASE_URL2 で上書き）
DEFAULT_BLTL_SUPABASE_URL = "https://hrlgpdyffhgtwtaibxfa.supabase.co"

BLTL_SUPABASE_URL = (
    os.getenv("BLTL_SUPABASE_URL")
    or os.getenv("SUPABASE_URL2")
    or DEFAULT_BLTL_SUPABASE_URL
)
# バッチ書き込みは RLS をバイパスする service_role を優先（anon だと INSERT が拒否される）
BLTL_SUPABASE_KEY = (
    os.getenv("BLTL_SUPABASE_SERVICE_ROLE_KEY")
    or os.getenv("BLTL_SUPABASE_KEY")
    or os.getenv("SUPABASE_SERVICE_ROLE_KEY2")
    or os.getenv("SUPABASE_KEY2")
)

if not BLTL_SUPABASE_KEY:
    raise RuntimeError(
        "BLTL_SUPABASE_SERVICE_ROLE_KEY / SUPABASE_SERVICE_ROLE_KEY2 "
        "または BLTL_SUPABASE_KEY / SUPABASE_KEY2 が未設定です。"
        "バッチ（AIレビュー・週次ランキング等）では service_role キーを .env に設定してください。"
    )

_options = ClientOptions(httpx_client=create_supabase_httpx_client())
supabase: Client = create_client(BLTL_SUPABASE_URL, BLTL_SUPABASE_KEY, options=_options)
