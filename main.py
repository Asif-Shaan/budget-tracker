"""
main.py — Entry point for the Agentic AI Telegram Budget Tracker.

Architecture:
  • Startup validation: Explicitly verifies that both '.env' and 'credentials.json'
    exist in the root directory before running.
  • Telegram Bot (python-telegram-bot v20+): Async handlers for text and voice notes.
  • Voice Pipeline: Downloads voice .ogg files and passes them to Gemini for speech-to-intent parsing.
  • Google Sheets Database: Autonomous monthly tab rollover & yearly file rollover.
  • APScheduler: Automated 30-day rolling analytics report with visual charts.
"""

import asyncio
import logging
import os
import sys
import uuid
from datetime import datetime
from pathlib import Path

# ─────────────────────────────────────────────────────────────────────────────
# 1. ROOT STARTUP CHECKS: Verify .env and credentials before initializing
# ─────────────────────────────────────────────────────────────────────────────
ROOT_DIR: str = os.path.dirname(os.path.abspath(__file__))
ENV_FILE: str = os.path.join(ROOT_DIR, ".env")
CREDS_FILE: str = os.path.join(ROOT_DIR, "credentials.json")

has_env_vars = bool(os.getenv("TELEGRAM_TOKEN"))
has_file_creds = os.path.exists(CREDS_FILE)
has_env_creds = bool(os.getenv("GOOGLE_CREDENTIALS_JSON", "").strip())

missing_files = []
if not os.path.exists(ENV_FILE) and not has_env_vars:
    missing_files.append(f"  • Missing: .env file (or TELEGRAM_TOKEN environment variable)")
if not has_file_creds and not has_env_creds:
    missing_files.append(f"  • Missing: credentials.json (or GOOGLE_CREDENTIALS_JSON environment variable)")

if missing_files:
    print("\n" + "=" * 74, file=sys.stderr)
    print("  🚨 STARTUP VALIDATION FAILED: Required files are missing!", file=sys.stderr)
    print("=" * 74, file=sys.stderr)
    for err in missing_files:
        print(err, file=sys.stderr)
    print("\nPlease ensure '.env' and 'credentials.json' (or cloud env vars) are configured.", file=sys.stderr)
    print("=" * 74 + "\n", file=sys.stderr)
    sys.exit(1)

# Import local configuration and modules
import config
import analytics
import gemini_agent
import sheets_db

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from telegram import Update, InputFile
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

# ── Logging Configuration ────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-8s | %(name)-18s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.INFO)
logger = logging.getLogger("BudgetTracker")

# Target Chat ID for automated reports
_chat_id_lock = asyncio.Lock()
_primary_chat_id: int | None = int(config.TELEGRAM_CHAT_ID) if config.TELEGRAM_CHAT_ID else None


async def _record_chat_id(chat_id: int) -> None:
    """Remembers the user's chat ID so background scheduler can deliver reports."""
    global _primary_chat_id
    async with _chat_id_lock:
        if _primary_chat_id != chat_id:
            _primary_chat_id = chat_id
            logger.info("Registered active chat ID for notifications: %s", chat_id)


# ─────────────────────────────────────────────────────────────────────────────
# MESSAGE FORMATTERS
# ─────────────────────────────────────────────────────────────────────────────
def _format_expense_reply(data: dict) -> str:
    category = data.get("category", "Miscellaneous")
    amount = float(data.get("amount", 0.0))
    date_str = data.get("date", datetime.now().strftime("%Y-%m-%d"))
    description = data.get("description", "Expense")

    icons = {
        "Grocery": "🛒",
        "Fixed Essentials": "🏠",
        "Outside Food": "🍔",
        "Gym": "💪",
        "Travel": "🚗",
        "Miscellaneous": "🗂",
    }
    icon = icons.get(category, "💳")

    return (
        f"✅ *Expense Logged!*\n\n"
        f"{icon} *Category:* {category}\n"
        f"💰 *Amount:* ₹{amount:,.2f}\n"
        f"📅 *Date:* {date_str}\n"
        f"📝 *Description:* {description}\n\n"
        f"_Saved to Google Sheets tab._"
    )


def _format_cycle_reply(start_date: str, tab_title: str) -> str:
    return (
        f"🔄 *New Budget Cycle Initialized!*\n\n"
        f"📅 *Effective Start Date:* `{start_date}`\n"
        f"📋 *Active Worksheet Tab:* `{tab_title}`\n\n"
        f"✨ _All previous cycle tabs remain preserved in Google Sheets._\n"
        f"Start sending expenses for this new cycle!"
    )


def _format_report_caption(report: dict) -> str:
    stats = report["summary"]
    lines = [
        f"📊 *30-Day Budget & Spending Report*",
        f"📋 *Active Tab:* `{report['tab_name']}`",
        f"",
        f"💰 *Total Spent:* ₹{stats['total_spend']:,.2f}",
        f"🧾 *Total Transactions:* {stats['transaction_count']}",
        f"🏆 *Highest Spending Category:* {stats['top_category']}",
        f"",
        f"*Category Breakdown:*",
    ]

    for cat, amt in sorted(stats["category_breakdown"].items(), key=lambda x: -x[1]):
        lines.append(f"  • {cat}: ₹{amt:,.2f}")

    start_d, end_d = stats["date_range"]
    if start_d != "N/A":
        lines.append(f"\n📆 *Period:* {start_d} → {end_d}")

    return "\n".join(lines)


# ─────────────────────────────────────────────────────────────────────────────
# SHARED INTENT EXECUTION PIPELINE
# ─────────────────────────────────────────────────────────────────────────────
async def _execute_intent(intent_data: dict, update: Update, prefix_note: str = "") -> None:
    """Routes classified intent to Google Sheets and notifies user."""
    intent = intent_data.get("intent", "conversational")

    if intent == "log_expense":
        loop = asyncio.get_running_loop()
        try:
            # Handle multiple expenses if user listed several items
            if "expenses" in intent_data and isinstance(intent_data["expenses"], list) and len(intent_data["expenses"]) > 0:
                logged_items = []
                for item in intent_data["expenses"]:
                    await loop.run_in_executor(None, sheets_db.append_expense, item)
                    logged_items.append(f"• *{item.get('category')}:* ₹{item.get('amount', 0):,.2f} — _{item.get('description')}_")
                
                reply_text = "✅ *Multiple Expenses Logged!*\n\n" + "\n".join(logged_items) + "\n\n_Saved to Google Sheets tab._"
            else:
                await loop.run_in_executor(None, sheets_db.append_expense, intent_data)
                reply_text = _format_expense_reply(intent_data)

            if prefix_note:
                reply_text = f"{prefix_note}\n\n{reply_text}"
            await update.message.reply_text(reply_text, parse_mode="Markdown")
        except Exception as exc:
            logger.exception("Failed to write expense to Google Sheets: %s", exc)
            await update.message.reply_text(
                f"⚠️ Expense was parsed but could not be written to Google Sheets.\n"
                f"Error: `{exc}`\nPlease verify your Google Sheets permissions.",
                parse_mode="Markdown",
            )

    elif intent == "delete_entry":
        loop = asyncio.get_running_loop()
        try:
            amt_filter = intent_data.get("amount")
            cat_filter = intent_data.get("category")
            deleted = await loop.run_in_executor(None, sheets_db.delete_expense, amt_filter, cat_filter)

            if deleted:
                msg = (
                    f"🗑️ *Entry Removed!*\n\n"
                    f"🏷 *Category:* {deleted['category']}\n"
                    f"💰 *Amount:* ₹{deleted['amount']:,.2f}\n"
                    f"📝 *Description:* {deleted['description']}\n\n"
                    f"_The row has been deleted from your active Google Sheet._"
                )
            else:
                msg = "ℹ️ No matching expenses found in the active tab to delete."

            if prefix_note:
                msg = f"{prefix_note}\n\n{msg}"
            await update.message.reply_text(msg, parse_mode="Markdown")
        except Exception as exc:
            logger.exception("Failed to delete expense: %s", exc)
            await update.message.reply_text(
                f"⚠️ Could not delete entry.\nError: `{exc}`",
                parse_mode="Markdown",
            )

    elif intent == "start_new_cycle":
        start_date = intent_data.get("start_date", datetime.now().strftime("%Y-%m-%d"))
        loop = asyncio.get_running_loop()
        try:
            worksheet = await loop.run_in_executor(None, sheets_db.start_new_cycle, start_date)
            reply_text = _format_cycle_reply(start_date, worksheet.title)
            if prefix_note:
                reply_text = f"{prefix_note}\n\n{reply_text}"
            await update.message.reply_text(reply_text, parse_mode="Markdown")
        except Exception as exc:
            logger.exception("Failed to create new monthly cycle tab: %s", exc)
            await update.message.reply_text(
                f"⚠️ Could not create a new cycle tab in Google Sheets.\nError: `{exc}`",
                parse_mode="Markdown",
            )

    elif intent == "conversational":
        reply = intent_data.get("reply", "I'm here! You can tell me what you spent, ask me to delete an entry, or ask for a /report.")
        if prefix_note:
            reply = f"{prefix_note}\n\n{reply}"
        await update.message.reply_text(reply, parse_mode="Markdown")

    else:
        err_msg = intent_data.get("message", "I didn't quite catch that. You can tell me what you spent or ask to remove an entry.")
        await update.message.reply_text(f"🤔 {err_msg}")


# ─────────────────────────────────────────────────────────────────────────────
# TELEGRAM HANDLERS
# ─────────────────────────────────────────────────────────────────────────────
async def handle_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Welcomes the user and explains capabilities."""
    await _record_chat_id(update.effective_chat.id)
    welcome_text = (
        "👋 *Welcome to your Agentic AI Budget Tracker!*\n\n"
        "Powered by **Google Gemini** & **Google Sheets**.\n\n"
        "💬 *How to log expenses:*\n"
        "Just type or send a voice message naturally:\n"
        "  • _\"Spent 500 on groceries today\"_\n"
        "  • _\"Had lunch at cafe for 320\"_\n"
        "  • _\"Uber ride 250\"_\n\n"
        "🔄 *How to start a new cycle:*\n"
        "  • _\"Start my new budget from today\"_\n"
        "  • _\"Start from 1st\"_ or _\"Start from 15th\"_\n\n"
        "📊 *Reports:*\n"
        "Use /report anytime for visual charts, or /status for current numbers.\n\n"
        "🎙 *You can also record and send voice notes!*"
    )
    await update.message.reply_text(welcome_text, parse_mode="Markdown")


async def handle_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Displays command list and allowed categories."""
    await _record_chat_id(update.effective_chat.id)
    help_text = (
        "📖 *Budget Tracker — Reference Guide*\n\n"
        "*Commands:*\n"
        "• /report — Generate 30-day visual charts & summary\n"
        "• /status — Check active cycle tab and current spend\n"
        "• /help   — Show this guide\n\n"
        "*Strict Expense Categories:*\n"
        "🛒 *Grocery* — Supermarkets, kirana, veggies, milk\n"
        "🏠 *Fixed Essentials* — Rent, electricity, Wi-Fi, EMIs\n"
        "🍔 *Outside Food* — Cafes, restaurants, Zomato, Swiggy\n"
        "💪 *Gym* — Memberships, supplements, sports\n"
        "🚗 *Travel* — Cabs, metro, fuel, bus, flights\n"
        "🗂 *Miscellaneous* — Shopping, medical, gifts, etc.\n\n"
        "*Autonomous Rollovers:*\n"
        "• *Monthly:* Old tabs freeze; new tabs are created.\n"
        "• *Yearly:* Automatic new Google Sheets file created for each new year."
    )
    await update.message.reply_text(help_text, parse_mode="Markdown")


async def handle_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Checks the active tab and current cycle numbers."""
    await _record_chat_id(update.effective_chat.id)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)

    loop = asyncio.get_running_loop()
    try:
        report = await loop.run_in_executor(None, analytics.build_full_report)
        stats = report["summary"]
        msg = (
            f"📋 *Active Sheet Tab:* `{report['tab_name']}`\n"
            f"💰 *30-Day Total:* ₹{stats['total_spend']:,.2f}\n"
            f"🧾 *Logged Entries:* {stats['transaction_count']}\n"
            f"🏆 *Top Category:* {stats['top_category']}"
        )
        await update.message.reply_text(msg, parse_mode="Markdown")
    except Exception as exc:
        logger.exception("Failed to retrieve status: %s", exc)
        await update.message.reply_text(f"⚠️ Could not load status.\nError: `{exc}`", parse_mode="Markdown")


async def handle_report(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Generates and delivers on-demand visual spending report."""
    await _record_chat_id(update.effective_chat.id)
    await _send_visual_report(update.effective_chat.id, context.bot)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Receives natural language text and processes via Gemini NLP."""
    if not update.message or not update.message.text:
        return

    await _record_chat_id(update.effective_chat.id)
    user_text = update.message.text.strip()

    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.TYPING)
    logger.info("Processing text input from user: '%s'", user_text[:80])

    # Classify intent with Gemini
    intent_data = await gemini_agent.parse_user_input(user_text)

    # Route and execute intent
    await _execute_intent(intent_data, update)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Downloads voice note .ogg file, passes it to Gemini for multimodal understanding,
    and logs the extracted expense.
    """
    if not update.message or not update.message.voice:
        return

    await _record_chat_id(update.effective_chat.id)
    await context.bot.send_chat_action(chat_id=update.effective_chat.id, action=ChatAction.RECORD_VOICE)

    # Download voice file locally
    temp_filename = f"voice_{uuid.uuid4().hex[:8]}.ogg"
    temp_filepath = config.VOICE_CACHE_DIR / temp_filename

    try:
        voice_file = await context.bot.get_file(update.message.voice.file_id)
        await voice_file.download_to_drive(custom_path=temp_filepath)
        logger.info("Downloaded voice message to: %s", temp_filepath)

        # Process with Gemini
        transcription, intent_data = await gemini_agent.parse_voice_file(str(temp_filepath))

        note = f"🎙 *Heard:* _\"{transcription}\"_" if transcription else ""
        await _execute_intent(intent_data, update, prefix_note=note)

    except Exception as exc:
        logger.exception("Error processing voice message: %s", exc)
        await update.message.reply_text(
            f"⚠️ Could not process your voice note.\nError: `{exc}`",
            parse_mode="Markdown",
        )
    finally:
        # Clean up temporary audio file from disk
        try:
            if temp_filepath.exists():
                temp_filepath.unlink()
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# VISUAL REPORT DISPATCHER (Used by /report & APScheduler)
# ─────────────────────────────────────────────────────────────────────────────
async def _send_visual_report(chat_id: int, bot) -> None:
    """Builds and sends charts and summary to Telegram."""
    try:
        await bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_PHOTO)

        loop = asyncio.get_running_loop()
        report = await loop.run_in_executor(None, analytics.build_full_report)

        caption_text = _format_report_caption(report)

        # 1. Send Pie Chart
        report["pie_chart"].seek(0)
        await bot.send_photo(
            chat_id=chat_id,
            photo=InputFile(report["pie_chart"], filename="category_distribution.png"),
            caption="🥧 *Category Spending Breakdown*",
            parse_mode="Markdown",
        )

        # 2. Send Bar Chart
        report["bar_chart"].seek(0)
        await bot.send_photo(
            chat_id=chat_id,
            photo=InputFile(report["bar_chart"], filename="daily_trend.png"),
            caption="📈 *Daily Spending Trend*",
            parse_mode="Markdown",
        )

        # 3. Send Text Summary
        await bot.send_message(
            chat_id=chat_id,
            text=caption_text,
            parse_mode="Markdown",
        )
        logger.info("Delivered visual report to chat_id=%s", chat_id)

    except Exception as exc:
        logger.exception("Failed to dispatch visual report: %s", exc)
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=f"⚠️ Failed to generate report.\nError: `{exc}`",
                parse_mode="Markdown",
            )
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
# APSCHEDULER: 30-Day Rolling Cycle Job (Integrated via PTB post_init hook)
# ─────────────────────────────────────────────────────────────────────────────
async def _on_startup(app: Application) -> None:
    """Runs after the asyncio event loop is active."""
    scheduler = AsyncIOScheduler(timezone="Asia/Kolkata")

    async def _recurring_report_task():
        if _primary_chat_id is None:
            logger.warning("Scheduled report triggered but no user chat_id is known yet.")
            return
        logger.info("APScheduler: Triggering 30-day budget report for chat_id=%s", _primary_chat_id)
        await _send_visual_report(_primary_chat_id, app.bot)

    scheduler.add_job(
        _recurring_report_task,
        trigger="interval",
        days=config.REPORT_CYCLE_DAYS,
        id="rolling_30_day_report",
        name="30-Day Budget Visual Report",
        misfire_grace_time=3600,
    )

    scheduler.start()
    app.bot_data["scheduler"] = scheduler
    logger.info("APScheduler started: Visual report scheduled every %d days.", config.REPORT_CYCLE_DAYS)


async def _on_shutdown(app: Application) -> None:
    """Runs cleanly during application shutdown."""
    scheduler = app.bot_data.get("scheduler")
    if scheduler:
        scheduler.shutdown(wait=False)
        logger.info("Background scheduler shut down.")


# ─────────────────────────────────────────────────────────────────────────────
# APPLICATION LIFECYCLE
# ─────────────────────────────────────────────────────────────────────────────
def main() -> None:
    logger.info("=" * 64)
    logger.info("  🚀 Launching Agentic AI Telegram Budget Tracker")
    logger.info("=" * 64)

    # 0. Ensure an active event loop exists in MainThread (required for Python 3.12+)
    try:
        loop = asyncio.get_event_loop()
        if loop.is_closed():
            raise RuntimeError
    except RuntimeError:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)

    # 1. Authenticate and initialize Google Sheets layer
    logger.info("Checking Google Sheets and Drive connectivity...")
    try:
        yearly_file = sheets_db.get_or_create_yearly_file()
        active_tab = sheets_db.get_or_create_active_worksheet()
        logger.info("Connected to file: '%s' | Tab: '%s'", yearly_file.title, active_tab.title)
    except Exception as exc:
        logger.critical(
            "\n[main.py] FATAL: Could not establish Google Sheets connection.\n"
            "  • Verify that 'credentials.json' (or GOOGLE_CREDENTIALS_JSON) is valid.\n"
            "  • Ensure the Google Drive folder has been shared with the service account.\n"
            "  Error: %s\n",
            exc,
        )
        sys.exit(1)

    # 2. Build python-telegram-bot application with async startup hooks
    application = (
        Application.builder()
        .token(config.TELEGRAM_TOKEN)
        .post_init(_on_startup)
        .post_shutdown(_on_shutdown)
        .build()
    )

    # Register command handlers
    application.add_handler(CommandHandler("start", handle_start))
    application.add_handler(CommandHandler("help", handle_help))
    application.add_handler(CommandHandler("status", handle_status))
    application.add_handler(CommandHandler("report", handle_report))

    # Register message handlers (text and voice)
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    application.add_handler(MessageHandler(filters.VOICE, handle_voice))

    # 3. Start listening (Webhook mode if in cloud, otherwise Polling mode)
    if config.WEBHOOK_URL:
        webhook_path = f"/telegram/{config.WEBHOOK_SECRET_TOKEN}"
        full_webhook_url = f"{config.WEBHOOK_URL.rstrip('/')}{webhook_path}"
        logger.info("🌐 Running in 24/7 CLOUD WEBHOOK mode on port %d", config.PORT)
        logger.info("📡 Webhook URL configured: %s", full_webhook_url)
        application.run_webhook(
            listen="0.0.0.0",
            port=config.PORT,
            url_path=webhook_path,
            webhook_url=full_webhook_url,
            secret_token=config.WEBHOOK_SECRET_TOKEN,
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )
    else:
        logger.info("💻 Running in LOCAL POLLING mode. Waiting for messages... (Press Ctrl+C to stop)")
        application.run_polling(
            allowed_updates=Update.ALL_TYPES,
            drop_pending_updates=True,
        )


if __name__ == "__main__":
    main()
