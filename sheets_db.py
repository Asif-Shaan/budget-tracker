"""
sheets_db.py — Google Sheets and Google Drive persistence layer.

Responsibilities:
  • Startup validation: Explicitly verifies via the 'os' module that 'credentials.json'
    exists in the root directory BEFORE attempting authentication.
  • Authenticates via Google Service Account key.
  • get_or_create_yearly_file(year): Finds or autonomously creates "Budget_YYYY"
    in the designated Google Drive folder.
  • start_new_cycle(date_str): Creates a new monthly tab "Cycle_Mon_YYYY", freezes headers,
    and preserves old cycle tabs.
  • append_expense(data): Appends parsed expense JSON to the active worksheet tab.
  • get_active_worksheet_data(): Fetches current data for pandas analytics.
"""

import logging
import os
import sys
from datetime import datetime, timezone
from typing import Any

# ─────────────────────────────────────────────────────────────────────────────
# STARTUP VALIDATION: Check credentials via file or environment variable
# ─────────────────────────────────────────────────────────────────────────────
ROOT_DIR: str = os.path.dirname(os.path.abspath(__file__))
CREDS_FILE_PATH: str = os.path.join(ROOT_DIR, "credentials.json")

has_file_creds = os.path.exists(CREDS_FILE_PATH)
has_env_creds = bool(os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip())

if not has_file_creds and not has_env_creds:
    print("\n" + "=" * 76, file=sys.stderr)
    print("  🚨 STARTUP CHECK FAILED: Google credentials are missing!", file=sys.stderr)
    print("=" * 76, file=sys.stderr)
    print(f"  ✗ 'credentials.json' not found at: {CREDS_FILE_PATH}", file=sys.stderr)
    print("  ✗ GOOGLE_CREDENTIALS_JSON environment variable is not set.", file=sys.stderr)
    print("  → Please place 'credentials.json' in the root directory or configure", file=sys.stderr)
    print("    GOOGLE_CREDENTIALS_JSON in your cloud environment variables.", file=sys.stderr)
    print("=" * 76 + "\n", file=sys.stderr)
    sys.exit(1)

import json
import gspread
from google.oauth2.service_account import Credentials
from googleapiclient.discovery import build

import config

logger = logging.getLogger(__name__)

# ── Module Singletons ────────────────────────────────────────────────────────
_gspread_client: gspread.Client | None = None
_drive_service: Any = None
_active_spreadsheet: gspread.Spreadsheet | None = None
_active_worksheet: gspread.Worksheet | None = None
_discovered_folder_id: str | None = None


# ─────────────────────────────────────────────────────────────────────────────
# AUTHENTICATION
# ─────────────────────────────────────────────────────────────────────────────
def _get_credentials() -> Credentials:
    # 1. Prefer environment variable if available (ideal for cloud containers)
    raw_env_json = config.GOOGLE_CREDENTIALS_JSON or os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip()
    if raw_env_json:
        try:
            info = json.loads(raw_env_json)
            return Credentials.from_service_account_info(info, scopes=config.GSPREAD_SCOPES)
        except Exception as exc:
            logger.warning("Could not parse GOOGLE_CREDENTIALS_JSON as JSON: %s. Falling back to file.", exc)

    # 2. Fall back to local credentials.json file
    return Credentials.from_service_account_file(
        CREDS_FILE_PATH,
        scopes=config.GSPREAD_SCOPES,
    )

def _get_gspread() -> gspread.Client:
    global _gspread_client
    if _gspread_client is None:
        creds = _get_credentials()
        _gspread_client = gspread.authorize(creds)
        logger.info("gspread client successfully authenticated.")
    return _gspread_client

def _get_drive():
    global _drive_service
    if _drive_service is None:
        creds = _get_credentials()
        _drive_service = build("drive", "v3", credentials=creds, cache_discovery=False)
        logger.info("Google Drive v3 service successfully initialized.")
    return _drive_service


# ─────────────────────────────────────────────────────────────────────────────
# YEARLY FILE & DRIVE FOLDER MANAGEMENT
# ─────────────────────────────────────────────────────────────────────────────
def _resolve_folder_id() -> str:
    """
    Returns the target Google Drive Folder ID.
    If GOOGLE_DRIVE_FOLDER_ID was set, uses it directly.
    If not, attempts to inspect the parent folder of GOOGLE_SHEET_ID.
    """
    global _discovered_folder_id
    if _discovered_folder_id:
        return _discovered_folder_id

    if config.GOOGLE_DRIVE_FOLDER_ID:
        _discovered_folder_id = config.GOOGLE_DRIVE_FOLDER_ID
        return _discovered_folder_id

    # Fallback: check parents of GOOGLE_SHEET_ID
    if config.GOOGLE_SHEET_ID:
        try:
            drive = _get_drive()
            file_meta = drive.files().get(fileId=config.GOOGLE_SHEET_ID, fields="parents").execute()
            parents = file_meta.get("parents", [])
            if parents:
                _discovered_folder_id = parents[0]
                logger.info("Discovered Drive Folder ID from existing sheet: %s", _discovered_folder_id)
                return _discovered_folder_id
        except Exception as exc:
            logger.warning("Could not discover parent folder of GOOGLE_SHEET_ID: %s", exc)

    return ""


def get_or_create_yearly_file(year: int | None = None) -> gspread.Spreadsheet:
    """
    Checks the target Google Drive folder for 'Budget_YYYY'.
    If it is a new year and does not exist, autonomously creates it.
    Preserves all previous year files permanently.
    """
    global _active_spreadsheet

    target_year = year or datetime.now().year
    target_filename = f"{config.YEARLY_FILE_PREFIX}_{target_year}"

    # Return cached spreadsheet if already open for this year
    if _active_spreadsheet and _active_spreadsheet.title == target_filename:
        return _active_spreadsheet

    gc = _get_gspread()
    drive = _get_drive()
    folder_id = _resolve_folder_id()

    # 1. If GOOGLE_SHEET_ID is provided and no folder_id is set, use the provided sheet directly
    if config.GOOGLE_SHEET_ID and not folder_id:
        try:
            sheet = gc.open_by_key(config.GOOGLE_SHEET_ID)
            logger.info("Using configured spreadsheet '%s' (ID: %s).", sheet.title, config.GOOGLE_SHEET_ID)
            _active_spreadsheet = sheet
            return _active_spreadsheet
        except Exception as exc:
            logger.warning("Could not open sheet by GOOGLE_SHEET_ID: %s", exc)

    # 2. Search Google Drive folder for an existing spreadsheet named Budget_YYYY
    if folder_id:
        query = (
            f"name='{target_filename}' "
            f"and '{folder_id}' in parents "
            f"and mimeType='application/vnd.google-apps.spreadsheet' "
            f"and trashed=false"
        )
        try:
            response = drive.files().list(q=query, fields="files(id, name)").execute()
            files = response.get("files", [])

            if files:
                file_id = files[0]["id"]
                logger.info("Found existing yearly file '%s' (ID: %s).", target_filename, file_id)
                _active_spreadsheet = gc.open_by_key(file_id)
                return _active_spreadsheet
        except Exception as exc:
            logger.warning("Drive search for '%s' encountered an issue: %s", target_filename, exc)

        # 3. Create a brand NEW yearly file inside the shared Drive folder
        logger.info("Autonomous Yearly Rollover: Creating new file '%s' in folder '%s'...", target_filename, folder_id)
        file_metadata: dict[str, Any] = {
            "name": target_filename,
            "mimeType": "application/vnd.google-apps.spreadsheet",
            "parents": [folder_id],
        }

        created_file = drive.files().create(body=file_metadata, fields="id").execute()
        new_id = created_file["id"]
        logger.info("Created new yearly spreadsheet '%s' (ID: %s).", target_filename, new_id)

        _active_spreadsheet = gc.open_by_key(new_id)
        return _active_spreadsheet

    # 4. Fallback if neither folder_id nor GOOGLE_SHEET_ID worked
    if config.GOOGLE_SHEET_ID:
        _active_spreadsheet = gc.open_by_key(config.GOOGLE_SHEET_ID)
        return _active_spreadsheet

    raise RuntimeError(
        "Cannot create Google Sheets file without a shared GOOGLE_DRIVE_FOLDER_ID.\n"
        "Service Accounts have no personal Drive quota. Please create a folder in your Google Drive,\n"
        "share it with your Service Account email as Editor, and put its ID in GOOGLE_DRIVE_FOLDER_ID in .env."
    )


# ─────────────────────────────────────────────────────────────────────────────
# MONTHLY CYCLE TAB MANAGEMENT
# ─────────────────────────────────────────────────────────────────────────────
def _format_tab_name(date_str: str) -> str:
    """e.g. '2026-11-16' -> 'Cycle_Nov_2026'"""
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    return f"{config.CYCLE_TAB_PREFIX}_{dt.strftime('%b_%Y')}"


def start_new_cycle(date_str: str) -> gspread.Worksheet:
    """
    Monthly Rollover:
      1. Determines the corresponding yearly file (handles yearly rollover if date crosses year).
      2. Freezes the previous worksheet tab's header row.
      3. Creates a new worksheet tab named 'Cycle_Mon_YYYY' and populates header row.
      4. Never deletes any historical data.
    """
    global _active_worksheet

    dt = datetime.strptime(date_str, "%Y-%m-%d")
    spreadsheet = get_or_create_yearly_file(dt.year)
    tab_name = _format_tab_name(date_str)

    # Freeze old active worksheet if present
    if _active_worksheet is not None:
        try:
            _active_worksheet.freeze(rows=1)
            logger.info("Frozen header on previous tab: '%s'.", _active_worksheet.title)
        except Exception as exc:
            logger.debug("Could not freeze old tab: %s", exc)

    # Check if tab already exists (idempotency)
    existing_tabs = {ws.title: ws for ws in spreadsheet.worksheets()}
    if tab_name in existing_tabs:
        logger.info("Cycle tab '%s' already exists. Reconnecting.", tab_name)
        _active_worksheet = existing_tabs[tab_name]
        return _active_worksheet

    # Create new tab
    worksheet = spreadsheet.add_worksheet(
        title=tab_name,
        rows=1000,
        cols=len(config.SHEET_HEADERS),
    )

    # Populate headers and freeze row 1
    worksheet.append_row(config.SHEET_HEADERS, value_input_option="USER_ENTERED")
    try:
        worksheet.freeze(rows=1)
    except Exception as exc:
        logger.debug("Worksheet freeze row 1 ignored: %s", exc)

    logger.info("Created new monthly cycle tab '%s' in '%s'.", tab_name, spreadsheet.title)
    _active_worksheet = worksheet
    return worksheet


def get_or_create_active_worksheet() -> gspread.Worksheet:
    """
    Returns the currently active worksheet tab.
    If none cached, looks for the most recent 'Cycle_*' tab in the current year's file.
    If no cycle tab exists, automatically creates one for today.
    """
    global _active_worksheet

    if _active_worksheet is not None:
        return _active_worksheet

    spreadsheet = get_or_create_yearly_file()
    all_tabs = spreadsheet.worksheets()

    # Find tabs matching 'Cycle_'
    cycle_tabs = [ws for ws in all_tabs if ws.title.startswith(config.CYCLE_TAB_PREFIX)]

    if cycle_tabs:
        # Pick the most recently added cycle tab
        _active_worksheet = cycle_tabs[-1]
        logger.info("Active cycle tab selected: '%s'.", _active_worksheet.title)
    else:
        # Initialize first cycle for today
        today_iso = datetime.now().strftime("%Y-%m-%d")
        logger.info("No cycle tabs found. Initializing first cycle for today (%s).", today_iso)
        _active_worksheet = start_new_cycle(today_iso)

    return _active_worksheet


# ─────────────────────────────────────────────────────────────────────────────
# EXPENSE LOGGING & DELETION
# ─────────────────────────────────────────────────────────────────────────────
def append_expense(data: dict[str, Any]) -> None:
    """
    Appends the parsed JSON expense to the currently active worksheet tab.
    Columns: Date | Category | Amount (₹) | Description | Logged At
    """
    worksheet = get_or_create_active_worksheet()
    timestamp_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

    row = [
        data.get("date", datetime.now().strftime("%Y-%m-%d")),
        data.get("category", "Miscellaneous"),
        data.get("amount", 0.0),
        data.get("description", ""),
        timestamp_utc,
    ]

    worksheet.append_row(row, value_input_option="USER_ENTERED")
    logger.info(
        "Logged expense to '%s': ₹%.2f | %s | %s",
        worksheet.title,
        data.get("amount", 0),
        data.get("category"),
        data.get("description"),
    )


def delete_expense(amount: float | None = None, category: str | None = None) -> dict[str, Any] | None:
    """
    Deletes an entry from the active cycle tab.
    If amount or category is specified, searches bottom-up for the matching entry.
    Otherwise, removes the very last logged entry.
    Returns the deleted entry details dict, or None if the sheet has no data.
    """
    worksheet = get_or_create_active_worksheet()
    rows = worksheet.get_all_values()

    # Need at least 1 row after header
    if len(rows) <= 1:
        logger.warning("No expenses available to delete in '%s'.", worksheet.title)
        return None

    target_idx = len(rows)  # 1-indexed for gspread
    target_row = rows[-1]

    # Search bottom-up if search filters were provided
    if amount is not None or category is not None:
        for idx in range(len(rows) - 1, 0, -1):
            curr_row = rows[idx]
            cat_val = curr_row[1] if len(curr_row) > 1 else ""
            try:
                amt_val = float(curr_row[2]) if len(curr_row) > 2 else 0.0
            except (ValueError, TypeError):
                amt_val = 0.0

            amt_match = (amount is None or abs(amt_val - amount) < 0.05)
            cat_match = (category is None or cat_val.lower() == category.lower())

            if amt_match and cat_match:
                target_idx = idx + 1
                target_row = curr_row
                break

    try:
        amt = float(target_row[2]) if len(target_row) > 2 else 0.0
    except (ValueError, TypeError):
        amt = 0.0

    deleted_info = {
        "date": target_row[0] if len(target_row) > 0 else "",
        "category": target_row[1] if len(target_row) > 1 else "Miscellaneous",
        "amount": amt,
        "description": target_row[3] if len(target_row) > 3 else "Expense",
    }

    worksheet.delete_rows(target_idx)
    logger.info("Deleted row %d from '%s': %s", target_idx, worksheet.title, deleted_info)
    return deleted_info


# ─────────────────────────────────────────────────────────────────────────────
# DATA RETRIEVAL (Analytics)
# ─────────────────────────────────────────────────────────────────────────────
def get_active_worksheet_data() -> tuple[gspread.Worksheet, list[list[str]]]:
    """
    Fetches all cell values from the active cycle worksheet.
    Returns (worksheet_object, rows_as_strings).
    """
    ws = get_or_create_active_worksheet()
    rows = ws.get_all_values()
    return ws, rows
