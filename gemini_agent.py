"""
gemini_agent.py — NLP engine powered by Google Gemini.

Responsibilities:
  • Accepts user input (text or audio voice note) and performs intent classification:
      - Intent 1 ("log_expense"): Extracts Category, Amount, Date, and Description.
        Strictly categorises into: Grocery, Fixed Essentials, Outside Food, Gym, Travel, Miscellaneous.
      - Intent 2 ("start_new_cycle"): Extracts requested start date (e.g. from "start from today", "start from 15th").
  • Strips markdown code block wrappers (```json ... ```).
  • Asynchronous execution via thread pool to keep the Telegram event loop responsive.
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
            "Neither 'google-genai' nor 'google-generativeai' is installed. "
            "Please run: pip install google-genai"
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
You are an intelligent, strict personal financial tracker assistant.
Today's date is: {today_iso}.
Always resolve relative dates (such as "today", "yesterday", "day before yesterday", or "on the 15th") relative to today ({today_iso}).

Your task is to classify the user's message into one of two intents, or "unknown".
You MUST return ONLY a valid, raw JSON object without any markdown code fences, commentary, or explanations.

────────────────────────────────────────────────────────
INTENT 1: "log_expense"
Triggered when the user mentions an expense, spending money, buying something, paying bills, etc.
Output JSON schema:
{{
  "intent": "log_expense",
  "category": "<one of the allowed 6 categories below>",
  "amount": <number, float or integer, without currency symbol>,
  "date": "<YYYY-MM-DD>",
  "description": "<concise summary of the transaction, 3 to 8 words>"
}}

ALLOWED CATEGORIES (Strict list — map faithfully):
  • "Grocery": Groceries, supermarkets, vegetables, fruits, milk, bread, kirana, ration, household supplies.
  • "Fixed Essentials": House rent, maintenance, electricity bill, water bill, Wi-Fi, phone recharge, maid salary, EMI, insurance, regular subscriptions.
  • "Outside Food": Restaurants, cafes, Zomato, Swiggy, fast food, street food, drinks, coffee, snacks.
  • "Gym": Gym membership, fitness classes, protein/supplements, sports gear, yoga.
  • "Travel": Uber, Ola, auto-rickshaw, cab, metro, bus, train, flights, fuel (petrol/diesel), tolls, parking.
  • "Miscellaneous": Shopping, clothes, footwear, electronics, medicines, doctor visits, gifts, entertainment, uncategorized expenses.

────────────────────────────────────────────────────────
INTENT 2: "start_new_cycle"
Triggered when the user wants to start a fresh monthly budget tab, using phrases such as:
"start from today", "start from 15th", "start new cycle", "start my budget from 1st", "new month tab", "reset cycle".
Output JSON schema:
{{
  "intent": "start_new_cycle",
  "start_date": "<YYYY-MM-DD>"
}}
If the user specifies a day (e.g. "start from 15th" or "start from 1st"), use that day for the current month and year.
If no day is specified (e.g. "start from today" or "start new cycle"), set "start_date" to {today_iso}.

────────────────────────────────────────────────────────
OTHER INPUTS:
If the user's input is a greeting, irrelevant, or cannot be understood:
{{
  "intent": "unknown",
  "message": "I could not identify an expense or cycle request. You can say 'Spent 300 on groceries' or 'Start new cycle from today'."
}}

CRITICAL RULES:
1. Output MUST be strictly valid JSON.
2. The "amount" MUST be a positive number without currency signs (e.g. 500, not ₹500 or $500).
3. The "category" MUST be one of the exact 6 strings listed above.
4. The "date" MUST follow the ISO YYYY-MM-DD format.
"""

# ── JSON Cleaning and Markdown Fences Stripping ──────────────────────────────
def strip_markdown_fences(raw_text: str) -> str:
    """
    Strips markdown code blocks (e.g. ```json ... ```) and extracts pure JSON.
    """
    text = raw_text.strip()
    text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\s*```$", "", text)
    text = text.strip()

    match = re.search(r"\{.*\}", text, re.DOTALL)
    if match:
        text = match.group(0)

    return text

def _validate_and_normalize(data: dict[str, Any]) -> dict[str, Any]:
    """
    Normalises category casing, validates dates and amounts.
    """
    intent = data.get("intent", "unknown")

    if intent == "log_expense":
        raw_cat = str(data.get("category", "")).strip().lower()
        cat_map = {c.lower(): c for c in config.EXPENSE_CATEGORIES}
        data["category"] = cat_map.get(raw_cat, "Miscellaneous")

        try:
            amt = float(data.get("amount", 0))
            data["amount"] = max(0.01, round(amt, 2))
        except (ValueError, TypeError):
            data["amount"] = 0.0

        raw_date = str(data.get("date", "")).strip()
        try:
            datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError:
            data["date"] = date.today().isoformat()

        if not data.get("description"):
            data["description"] = f"{data['category']} expense"

    elif intent == "start_new_cycle":
        raw_date = str(data.get("start_date", "")).strip()
        try:
            datetime.strptime(raw_date, "%Y-%m-%d")
        except ValueError:
            data["start_date"] = date.today().isoformat()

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
            "intent": "unknown",
            "message": "I couldn't quite extract the details. Please try rephrasing your expense.",
        }
    except Exception as exc:
        logger.exception("Error executing Gemini text generation: %s", exc)
        return {
            "intent": "error",
            "message": f"Gemini error: {exc}",
        }

def _call_gemini_voice_sync(ogg_file_path: str) -> tuple[str, dict[str, Any]]:
    """
    Passes the downloaded voice .ogg file to Gemini.
    Returns (transcription, parsed_json_intent).
    """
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
        return {"intent": "unknown", "message": "Message was empty."}

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _call_gemini_text_sync, user_text.strip())

async def parse_voice_file(ogg_file_path: str) -> tuple[str, dict[str, Any]]:
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _call_gemini_voice_sync, ogg_file_path)
