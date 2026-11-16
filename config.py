"""
config.py — Centralised configuration and startup validator for the Budget Tracker.

Responsibilities:
  • Startup validation: Explicitly verifies that both '.env' and 'credentials.json'
    exist in the root directory using the 'os' module before proceeding.
  • Loads environment variables via python-dotenv.
  • Exposes typed constants consumed by gemini_agent, sheets_db, analytics, and main.
"""

import os
import sys
from pathlib import Path
from dotenv import load_dotenv

# ── Root directory resolution ────────────────────────────────────────────────
ROOT_DIR: str = os.path.dirname(os.path.abspath(__file__))

# ── Required file paths ──────────────────────────────────────────────────────
ENV_PATH: str = os.path.join(ROOT_DIR, ".env")
CREDS_PATH: str = os.path.join(ROOT_DIR, "credentials.json")

# ─────────────────────────────────────────────────────────────────────────────
# STARTUP VALIDATION: Verify .env and credentials exist (file or env var)
# ─────────────────────────────────────────────────────────────────────────────
# 1. Load .env file if it exists locally
if os.path.exists(ENV_PATH):
    load_dotenv(dotenv_path=ENV_PATH)

# In cloud deployments, secrets can be provided directly via environment variables
GOOGLE_CREDENTIALS_JSON: str = os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip()

_missing_files = []

# If not running in a cloud container with direct env variables, check for .env
if not os.path.exists(ENV_PATH) and not os.getenv("TELEGRAM_TOKEN"):
    _missing_files.append(
        f"  ✗ Missing .env file at: {ENV_PATH}\n"
        "     → Please copy '.env.example' to '.env' and provide your API keys."
    )

# Check credentials: either credentials.json file exists OR GOOGLE_CREDENTIALS_JSON is set
if not os.path.exists(CREDS_PATH) and not GOOGLE_CREDENTIALS_JSON:
    _missing_files.append(
        f"  ✗ Missing credentials at: {CREDS_PATH}\n"
        "     → Place 'credentials.json' in the root folder, or set the GOOGLE_CREDENTIALS_JSON environment variable."
    )

if _missing_files:
    print("\n" + "=" * 76, file=sys.stderr)
    print("  🚨 STARTUP CHECK FAILED: Required configuration files are missing!", file=sys.stderr)
    print("=" * 76, file=sys.stderr)
    for err in _missing_files:
        print(err, file=sys.stderr)
    print("=" * 76 + "\n", file=sys.stderr)
    sys.exit(1)

# ─────────────────────────────────────────────────────────────────────────────
# ENVIRONMENT VARIABLES LOADING & VALIDATION
# ─────────────────────────────────────────────────────────────────────────────
def _require_env(var_name: str) -> str:
    val = os.getenv(var_name, "").strip()
    if not val:
        print(
            f"\n[config.py] FATAL ERROR: Environment variable '{var_name}' is empty or missing in {ENV_PATH}.\n"
            f"  → Please open '{ENV_PATH}' and set {var_name}=<your_value>\n",
            file=sys.stderr,
        )
        sys.exit(1)
    return val

# Required credentials
TELEGRAM_TOKEN: str = _require_env("TELEGRAM_TOKEN")
GEMINI_API_KEY: str = _require_env("GEMINI_API_KEY")

# Google Drive folder ID or Sheet ID fallback
GOOGLE_DRIVE_FOLDER_ID: str = os.getenv("GOOGLE_DRIVE_FOLDER_ID", "").strip()
GOOGLE_SHEET_ID: str = os.getenv("GOOGLE_SHEET_ID", "").strip()

if not GOOGLE_DRIVE_FOLDER_ID and not GOOGLE_SHEET_ID:
    print(
        f"\n[config.py] FATAL ERROR: Neither 'GOOGLE_DRIVE_FOLDER_ID' nor 'GOOGLE_SHEET_ID' is set in {ENV_PATH}.\n"
        "  → Please provide GOOGLE_DRIVE_FOLDER_ID (recommended) or GOOGLE_SHEET_ID in your .env file.\n",
        file=sys.stderr,
    )
    sys.exit(1)

# Optional Telegram Chat ID (auto-discovered on first user message if omitted)
TELEGRAM_CHAT_ID: str | None = os.getenv("TELEGRAM_CHAT_ID", "").strip() or None

# Webhook deployment settings (used for 24/7 cloud serverless hosting)
# Supports manual WEBHOOK_URL or Render.com's auto-injected RENDER_EXTERNAL_URL
WEBHOOK_URL: str = os.getenv("WEBHOOK_URL", "").strip() or os.getenv("RENDER_EXTERNAL_URL", "").strip()
PORT: int = int(os.getenv("PORT", "8080"))
WEBHOOK_SECRET_TOKEN: str = os.getenv("WEBHOOK_SECRET_TOKEN", "kharche_budget_secret_token")

# Gemini Model name (gemini-3.5-flash-lite is fast, active, and cost-effective)
GEMINI_MODEL: str = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")

# ─────────────────────────────────────────────────────────────────────────────
# DOMAIN CONSTANTS
# ─────────────────────────────────────────────────────────────────────────────
# Strict Expense Categories
EXPENSE_CATEGORIES: list[str] = [
    "Grocery",
    "Fixed Essentials",
    "Outside Food",
    "Gym",
    "Travel",
    "Miscellaneous",
]

# Sheet header columns
SHEET_HEADERS: list[str] = [
    "Date",
    "Category",
    "Amount (₹)",
    "Description",
    "Logged At",
]

# Naming conventions
CYCLE_TAB_PREFIX: str = "Cycle"
YEARLY_FILE_PREFIX: str = "Budget"

# 30-day reporting cycle duration
REPORT_CYCLE_DAYS: int = 30

# Temporary cache paths
VOICE_CACHE_DIR: Path = Path(ROOT_DIR) / ".voice_cache"
VOICE_CACHE_DIR.mkdir(parents=True, exist_ok=True)

CHART_CACHE_DIR: Path = Path(ROOT_DIR) / ".chart_cache"
CHART_CACHE_DIR.mkdir(parents=True, exist_ok=True)

# Google API Scopes for Sheets and Drive
GSPREAD_SCOPES: list[str] = [
    "https://spreadsheets.google.com/feeds",
    "https://www.googleapis.com/auth/drive",
]
