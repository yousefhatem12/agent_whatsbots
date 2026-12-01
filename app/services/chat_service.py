from __future__ import annotations

import json
import re

from openai import OpenAI

from app.core.config import (
    DEEPSEEK_THINKING,
    LLM_API_KEY,
    LLM_BASE_URL,
    LLM_MODEL,
    LLM_PROVIDER,
    logger,
)
from app.db.database import (
    get_offers_and_deals,
    log_chat_turn,
    search_products,
)
from app.db.seed_data import get_config
from app.services.apartment_types import detect_type
from app.services.prompts import WELCOME_MESSAGE, get_system_prompt, get_tools

_client_kwargs = {"api_key": LLM_API_KEY}
if LLM_BASE_URL:
    _client_kwargs["base_url"] = LLM_BASE_URL
client = OpenAI(**_client_kwargs)

_EMOJI_RE = re.compile(
    r"[\U0001F000-\U0001FAFF\u2600-\u27BF\u2300-\u23FF\u2B00-\u2BFF"
    r"\u20E3\uFE0E\uFE0F\u200D\uD800-\uDFFF]+"
)


def _strip_emojis(text: str) -> str:
    """Remove emoji characters while preserving normal Arabic/WhatsApp text."""
    cleaned = _EMOJI_RE.sub("", str(text))
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return cleaned.strip()


def _extract_property(tool_result: dict) -> dict | None:
    """Return the product/property currently shown by a tool result, if any."""
    for key in ("product", "property"):
        item = tool_result.get(key)
        if isinstance(item, dict):
            return item

    for list_key in ("products", "properties"):
        items = tool_result.get(list_key)
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict):
                    return item
    return None


def _reply_mentions_property(reply: str, property_data: dict) -> bool:
    """Check whether the reply mentions the current product/property."""
    normalised_reply = re.sub(r"\s+", " ", reply).strip().lower()
    for key in ("title", "name", "brand_name", "category_name", "building_name"):
        value = str(property_data.get(key) or "").strip().lower()
        if len(value) >= 3 and value in normalised_reply:
            return True
    return False


def _prepare_customer_reply(reply: str, property_data: dict | None = None) -> str:
    """Clean customer output and guarantee the current item's website link."""
    if "حياكم الله في شقردي" in reply:
        return reply.strip()
    cleaned = _strip_emojis(reply)
    # Normalize accidental Markdown bold (**text**) to WhatsApp bold (*text*)
    cleaned = re.sub(r"\*\*(.+?)\*\*", r"*\1*", cleaned)
    # Unwrap accidental Markdown links [label](https://...) into raw URLs
    cleaned = re.sub(r"\[[^\]]*\]\((https?://[^\s)]+)\)", r"\1", cleaned)
    if not property_data or not _reply_mentions_property(cleaned, property_data):
        return cleaned

    canonical_url = str(property_data.get("canonical_url") or "").strip()
    if not canonical_url or canonical_url in cleaned:
        return cleaned

    is_product = "/product/" in canonical_url or "shgarde.com" in canonical_url
    intro = (
        "تقدر تشوف تفاصيل المنتج وتطلبه مباشرة من موقعنا من هنا:"
        if is_product
        else "تقدر تشوف كل تفاصيل الشقة على موقعنا من هنا:"
    )
    return f"{cleaned}\n\n{intro}\n{canonical_url}".strip()


def filter_properties(properties: list[dict], apartment_type: str | None) -> list[dict]:
    if not apartment_type or apartment_type == "any":
        return properties
    return [
        p for p in properties
        if detect_type(p.get("title"), p.get("description"), p.get("rooms_count")) == apartment_type
    ]


# Process-memory sessions: phone -> list of chat messages
SESSIONS: dict[str, list[dict]] = {}

# Separate store for search result state: phone -> {"results": [...], "index": int}
SEARCH_STATE: dict[str, dict] = {}

# Keep extracted search slots per phone
CRITERIA: dict[str, dict] = {}

_DIRECTION_AREAS = {
    "شمال": ("العارض", "العقيق", "النرجس"),
    "شرق": ("المونسية",),
    "غرب": ("العريجاء",),
    "وسط": ("الملز",),
    "جنوب": ("منفوحة",),
}


def _normalise_arabic(value: str) -> str:
    return re.sub(r"[\u064b-\u0652ـ]", "", value.lower()).translate(
        str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه"})
    )


def _update_criteria(phone: str, message: str) -> dict:
    """Extract deterministic search slots from the customer message."""
    criteria = CRITERIA.setdefault(phone, {})
    text = _normalise_arabic(message.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")))
    config = get_config()

    # Check brand match
    brands = config.get("brands", [])
    normalised_brands = {_normalise_arabic(b): b for b in brands}
    matched_brands = [b for k, b in normalised_brands.items() if k and k in text]
    if matched_brands:
        criteria["brand"] = matched_brands[0]

    # Check category match
    categories = config.get("categories", [])
    normalised_cats = {_normalise_arabic(c): c for c in categories}
    matched_cats = [c for k, c in normalised_cats.items() if k and k in text]
    if matched_cats:
        criteria["category"] = matched_cats[0]

    # Backward-compatible real-estate slot extraction for unit tests
    areas = config.get("neighborhood_groups", [])
    normalised_areas = {_normalise_arabic(area): area for area in areas}
    if "غرفتين" in text or re.search(r"(?<!\d)2\s*غرف", text):
        criteria["apartment_type"] = "two_bedroom"
    elif any(x in text for x in ("استوديو", "استديو", "ستوديو", "ستديو", "studio")):
        criteria["apartment_type"] = "studio"
    elif ("غرفه" in text or "اوضه" in text or re.search(r"(?<!\d)1\s*غرف", text)) and "صاله" in text:
        criteria["apartment_type"] = "one_bedroom"

    selected_areas = [area for key, area in normalised_areas.items() if key and key in text]
    if selected_areas:
        criteria["neighborhood"] = ",".join(dict.fromkeys(selected_areas))

    if any(x in text for x in ("اغلي", "اعلي سعر", "بسعر اعلي")):
        criteria["sort_order"] = "desc"
        SEARCH_STATE.pop(phone, None)
    elif any(x in text for x in ("ارخص", "اوفرا", "اوفر", "اقل سعر")):
        criteria["sort_order"] = "asc"
        SEARCH_STATE.pop(phone, None)

    budget_text = re.sub(r"(?<=\d)[,٬](?=\d{3}\b)", "", text)
    budget_text = re.sub(r"(?:\+?966|00966|05|965)\d{7,9}", "", budget_text)
    budget_text = re.sub(
        r"(?<!\d)[1-9]\s*(?:غرف\w*|حمام\w*|دور|طابق|اشخاص|ايام|يوم|شهور|شهر)|"
        r"(?:غرف\w*|شقه|عماره|مبني|دور)\s*[1-9](?!\d)",
        "",
        budget_text,
    )
    for area_key in normalised_areas:
        budget_text = re.sub(rf"{re.escape(area_key)}\s+\d+(?!\d)", area_key, budget_text)
    numbers = [int(n) for n in re.findall(r"\d+", budget_text) if 100 <= int(n) <= 500000]
    if numbers:
        amount = numbers[-1]
        criteria["min_budget"], criteria["max_budget"] = (
            (amount, 999999)
            if any(x in text for x in ("فوق", "اكثر", "اعلي", "اعلى"))
            else (0, amount)
        )
        criteria["budget_source"] = "explicit"

    return criteria


def reset_session(phone: str) -> None:
    """Clear conversation history, search results, and criteria for a phone number."""
    SESSIONS.pop(phone, None)
    SEARCH_STATE.pop(phone, None)
    CRITERIA.pop(phone, None)


def get_session(
    phone: str,
    apartment_type: str | None = None,
    neighborhood: str | None = None,
) -> list[dict]:
    if phone not in SESSIONS:
        SESSIONS[phone] = [{
            "role": "system",
            "content": get_system_prompt(apartment_type, neighborhood),
        }]
    else:
        SESSIONS[phone] = [
            msg for msg in SESSIONS[phone]
            if not (
                msg.get("role") == "system"
                and str(msg.get("content", "")).startswith("INTERNAL CONFIRMED SEARCH STATE")
            )
        ]
        for msg in SESSIONS[phone]:
            if msg["role"] == "system":
                msg["content"] = get_system_prompt(apartment_type, neighborhood)
                break
        # Keep conversation window bounded so long WhatsApp threads stay fast
        if len(SESSIONS[phone]) > 25:
            SESSIONS[phone] = [SESSIONS[phone][0]] + SESSIONS[phone][-20:]
    return SESSIONS[phone]


_GREETING_WORDS = {
    "سلام", "السلام", "عليكم", "ورحمه", "الله", "وبركاته", "وعليكم",
    "مرحبا", "مرحبتين", "مراحب", "اهلا", "اهلين", "وسهلا", "هلا", "والله", "يا",
    "صباح", "مساء", "الخير", "النور", "الفل", "الورد",
    "هاي", "هلو", "الو", "hello", "hi", "hey", "start", "ابدا", "ابدأ",
    "اخوي", "اختي", "ياغالي", "غالي", "كابتن", "باشا",
}

_GREETING_PHRASES = {
    "اود الاستفسار عن منتجات متجر شقردي",
    "استفسار عن منتجات متجر شقردي",
    "استفسار عن منتجات شقردي",
    "اود الاستفسار عن متجر شقردي",
    "استفسار عن متجر شقردي",
    "معلومات عن المتجر",
    "متجر شقردي",
    "شقردي",
    "من انتم",
    "مين انتم",
    "من انت",
    "مين انت",
    "شنو متجركم",
    "وش متجركم",
}


def is_greeting(message: str) -> bool:
    """Return True if message is purely a greeting, pleasantry, or store introduction request."""
    raw = (message or "").strip()
    if not raw:
        return True
    norm = _normalise_arabic(raw)
    norm = re.sub(r"[^\w\s]", " ", norm)
    norm = re.sub(r"\s+", " ", norm).strip()
    if not norm:
        return True
    if norm in _GREETING_PHRASES:
        return True
    words = norm.split()
    return bool(words and all(w in _GREETING_WORDS for w in words))


def process_message(phone: str, message: str) -> tuple[str, list[str]]:
    """Reply to every incoming message with WELCOME_MESSAGE only."""
    log_chat_turn(phone, message, WELCOME_MESSAGE)
    return (WELCOME_MESSAGE, [])
