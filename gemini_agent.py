"""
gemini_agent.py — Intelligent conversational NLP engine powered by Google Gemini.

Key capabilities:
  • Intent 1: "log_expense"
      - ACCURATE MATHEMATICAL ADDITION: If user provides multiple amounts for an item
        (e.g., "spent 20, 54 and 68 on groceries"), sums them correctly: 20 + 54 + 68 = 142.
        NEVER concatenate them into 2054.68!
      - BATCH SUPPORT: Can return multiple items under the "expenses" array if user spent on different things.
      - Maps strictly to: Grocery, Fixed Essentials, Outside Food, Gym, Travel, Miscellaneous.
  • Intent 2: "start_new_cycle"
      - Handles "start from today", "start from 15th", "new budget cycle", etc.
  • Intent 3: "delete_entry"
      - Handles "remove this entry", "delete last entry", "remove the 500 grocery entry", "undo".
  • Intent 4: "conversational"
      - Answers user questions, greetings, budgeting queries naturally and politely.
"""

import asyncio
import json
import logging
import os
import re
from datetime import date, datetime
from typing import Any

# Import modern google.genai SDK with fallback to google.generativeai
try:
    from google import genai
    from google.genai import types as genai_types
    _USE_MODERN_GENAI = True
except ImportError:
    try:
        import google.generativeai as legacy_genai
        _USE_MODERN_GENAI = False
    except ImportError as e:
        raise ImportError(
            "Neither 'google-genai' nor 'google-generativeai' is installed."
        ) from e

import config

logger = logging.getLogger(__name__)

# ── Configure Gemini client ──────────────────────────────────────────────────
if _USE_MODERN_GENAI:
    _client = genai.Client(api_key=config.GEMINI_API_KEY)
else:
    legacy_genai.configure(api_key=config.GEMINI_API_KEY)
    _legacy_model = legacy_genai.GenerativeModel(
        model_name=config.GEMINI_MODEL,
        generation_config={
            "response_mime_type": "application/json",
            "temperature": 0.1,
        },
    )

# ── Strict System Instructions ───────────────────────────────────────────────
def _get_system_prompt() -> str:
    today_iso = date.today().isoformat()
    return f"""
You are an intelligent, friendly, and precise personal financial AI agent for Telegram.
Today's date is: {today_iso}.
Always resolve relative dates (such as "today", "yesterday", "day before yesterday", or "on the 15th") relative to today ({today_iso}).

Your job is to understand the user's intent naturally and return ONLY a valid JSON object.

────────────────────────────────────────────────────────
INTENT 1: "log_expense"
Triggered when the user mentions spending money, buying something, or paying bills.

CRITICAL MATHEMATICAL RULES:
- If the user provides a series of numbers or items for a purchase (e.g., "spent rs 20, 54 and 68 on groceries" or "20 + 54 + 68"):
  YOU MUST ARITHMETICALLY ADD THEM: 20 + 54 + 68 = 142.
  NEVER concatenate them into 2054.68 or similar!
  Include the addition in the description (e.g. "Groceries (20 + 54 + 68)").
- If the user mentions multiple DISTINCT categories in one message (e.g. "spent 50 on auto and 200 on dinner"), return an "expenses" list containing each expense object!

Output JSON schema for a single expense:
{{
  "intent": "log_expense",
  "category": "<one of the allowed 6 categories>",
  "amount": <summed total numeric value, e.g. 142>,
  "date": "<YYYY-MM-DD>",
  "description": "<short description, e.g. Groceries (20 + 54 + 68)>"
}}

Output JSON schema if MULTIPLE distinct expenses are mentioned in one message:
{{
  "intent": "log_expense",
  "expenses": [
    {{
      "category": "Travel",
      "amount": 50.0,
      "date": "{today_iso}",
      "description": "Auto ride"
    }},
    {{
      "category": "Outside Food",
      "amount": 200.0,
      "date": "{today_iso}",
      "description": "Dinner"
    }}
  ]
}}

ALLOWED CATEGORIES (Strict list):
  • "Grocery": Groceries, supermarkets, vegetables, fruits, milk, bread, kirana, ration, household items.
  • "Fixed Essentials": Rent, maintenance, electricity bill, water bill, Wi-Fi, phone recharge, maid salary, EMI, insurance.
  • "Outside Food": Restaurants, cafes, Zomato, Swiggy, snacks, street food, drinks, coffee.
  • "Gym": Gym membership, fitness classes, protein/supplements, sports gear, yoga.
  • "Travel": Uber, Ola, auto-rickshaw, cab, metro, bus, train, flights, fuel (petrol/diesel), tolls, parking.
  • "Miscellaneous": Shopping, clothes, footwear, electronics, medicines, doctor visits, gifts, entertainment, uncategorized.

────────────────────────────────────────────────────────
INTENT 2: "start_new_cycle"
Triggered when the user wants to start a fresh monthly budget tab:
Phrases: "start from today", "start from 15th", "start new cycle", "start my budget from 1st", "new month tab", "reset cycle".
Output JSON schema:
{{
  "intent": "start_new_cycle",
  "start_date": "<YYYY-MM-DD>"
}}

────────────────────────────────────────────────────────
INTENT 3: "delete_entry"
Triggered when the user asks to remove, delete, or undo an expense entry:
Phrases: "please remove this entry", "delete last entry", "undo that", "remove the grocery entry", "delete the 142 entry", "cancel my last expense".
Output JSON schema:
{{
  "intent": "delete_entry",
  "amount": <number or null if not specified>,
  "category": "<one of the allowed categories or null if not specified>",
  "target": "last"
}}

────────────────────────────────────────────────────────
INTENT 4: "conversational"
Triggered when the user greets you, asks how you work, asks about their budget, or has general conversational dialogue:
Phrases: "hi", "how are you?", "what can you do?", "can you remove entries?", "help me with my finances".
Output JSON schema:
{{
  "intent": "conversational",
  "reply": "<warm, helpful, concise message answering their question directly>"
}}

CRITICAL RULES:
1. Return ONLY the raw JSON object. No markdown fences (```json), no conversational preamble.
2. Ensure mathematical calculations are always accurate.
"""

# ── JSON Cleaning and Markdown Fences Stripping ──────────────────────────────
def strip_markdown_fences(raw_text: str) -> str:
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        text = match.group(0)

    return text

def _normalize_single_expense(item: dict[str, Any]) -> dict[str, Any]:
    raw_cat = str(item.get("category", "")).strip().lower()
    cat_map = {c.lower(): c for c in config.EXPENSE_CATEGORIES}
    item["category"] = cat_map.get(raw_cat, "Miscellaneous")

    try:
        amt = float(item.get("amount", 0))
        item["amount"] = max(0.01, round(amt, 2))
    except (ValueError, TypeError):
        item["amount"] = 0.0

    raw_date = str(item.get("date", "")).strip()
    try:
        datetime.strptime(raw_date, "%Y-%m-%d")
    except ValueError:
        item["date"] = date.today().isoformat()

    if not item.get("description"):
        item["description"] = f"{item['category']} expense"

    return item

def _validate_and_normalize(data: dict[str, Any]) -> dict[str, Any]:
    intent = data.get("intent", "conversational")

    if intent == "log_expense":
        # Check if multiple expenses are in the list
        if "expenses" in data and isinstance(data["expenses"], list) and len(data["expenses"]) > 0:
            data["expenses"] = [_normalize_single_expense(e) for e in data["expenses"]]
        else:
            _normalize_single_expense(data)

    elif intent == "start_new_cycle":
        raw_date = str(data.get("start_date", "")).strip()
        try:
            datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError:
            data["start_date"] = date.today().isoformat()

    elif intent == "delete_entry":
        if data.get("category"):
            raw_cat = str(data["category"]).strip().lower()
            cat_map = {c.lower(): c for c in config.EXPENSE_CATEGORIES}
            data["category"] = cat_map.get(raw_cat, None)
        if data.get("amount"):
            try:
                data["amount"] = float(data["amount"])
            except (ValueError, TypeError):
                data["amount"] = None

    elif intent == "conversational":
        if not data.get("reply"):
            data["reply"] = "I'm here! You can tell me your expenses (like 'Spent 300 on groceries'), ask me to remove an entry, or ask for a /report."

    return data

# ── Synchronous Model Calls ──────────────────────────────────────────────────
def _call_gemini_text_sync(user_text: str) -> dict[str, Any]:
    system_instruction = _get_system_prompt()
    raw_response = ""

    try:
        if _USE_MODERN_GENAI:
            response = _client.models.generate_content(
                model=config.GEMINI_MODEL,
                contents=user_text,
                config=genai_types.GenerateContentConfig(
                    system_instruction=system_instruction,
                    response_mime_type="application/json",
                    temperature=0.1,
                ),
            )
            raw_response = response.text or ""
        else:
            full_prompt = f"{system_instruction}\n\nUser Input: {user_text}"
            response = _legacy_model.generate_content(full_prompt)
            raw_response = response.text or ""

        cleaned = strip_markdown_fences(raw_response)
        parsed = json.loads(cleaned)
        return _validate_and_normalize(parsed)

    except json.JSONDecodeError as exc:
        logger.error("JSON parsing error from Gemini: %s | Raw response: %s", exc, raw_response)
        return {
            "intent": "conversational",
            "reply": "I heard you, but couldn't quite structure that. Could you rephrase your expense or request?",
        }
    except Exception as exc:
        logger.exception("Error executing Gemini text generation: %s", exc)
        return {
            "intent": "error",
            "message": f"Gemini error: {exc}",
        }

def _call_gemini_voice_sync(ogg_file_path: str) -> tuple[str, dict[str, Any]]:
    system_instruction = _get_system_prompt()
    transcription = ""

    try:
        if _USE_MODERN_GENAI:
            uploaded = _client.files.upload(
                file=ogg_file_path,
                config=genai_types.UploadFileConfig(mime_type="audio/ogg"),
            )
            try:
                prompt = (
                    f"{system_instruction}\n\n"
                    "Analyze this voice message. In your JSON response, ALSO include a 'transcript' key "
                    "containing the exact spoken words transcribed. Then classify intent as instructed."
                )
                response = _client.models.generate_content(
                    model=config.GEMINI_MODEL,
                    contents=[
                        genai_types.Part.from_uri(file_uri=uploaded.uri, mime_type="audio/ogg"),
                        prompt,
                    ],
                    config=genai_types.GenerateContentConfig(response_mime_type="application/json"),
                )
                raw_response = response.text or ""
                cleaned = strip_markdown_fences(raw_response)
                parsed = json.loads(cleaned)
                transcription = parsed.pop("transcript", "")
                return transcription, _validate_and_normalize(parsed)
            finally:
                try:
                    _client.files.delete(name=uploaded.name)
                except Exception:
                    pass
        else:
            audio_file = legacy_genai.upload_file(path=ogg_file_path, mime_type="audio/ogg")
            try:
                prompt = (
                    f"{system_instruction}\n\n"
                    "Analyze this voice message. In your JSON response, ALSO include a 'transcript' key "
                    "containing the exact spoken words transcribed. Then classify intent as instructed."
                )
                response = _legacy_model.generate_content([audio_file, prompt])
                raw_response = response.text or ""
                cleaned = strip_markdown_fences(raw_response)
                parsed = json.loads(cleaned)
                transcription = parsed.pop("transcript", "")
                return transcription, _validate_and_normalize(parsed)
            finally:
                try:
                    legacy_genai.delete_file(audio_file.name)
                except Exception:
                    pass

    except Exception as exc:
        logger.exception("Error processing voice file with Gemini: %s", exc)
        return "", {
            "intent": "error",
            "message": f"Voice processing error: {exc}",
        }

# ── Asynchronous Public API ──────────────────────────────────────────────────
async def parse_user_input(user_text: str) -> dict[str, Any]:
    if not user_text or not user_text.strip():
        return {"intent": "conversational", "reply": "Hello! How can I help with your budget today?"}

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _call_gemini_text_sync, user_text.strip())

async def parse_voice_file(ogg_file_path: str) -> tuple[str, dict[str, Any]]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _call_gemini_voice_sync, ogg_file_path)
