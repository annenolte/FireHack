"""Environment config. Loaded once at import."""

import os

from dotenv import load_dotenv

load_dotenv()


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


OPENAI_API_KEY = _get("OPENAI_API_KEY")

TWILIO_ACCOUNT_SID = _get("TWILIO_ACCOUNT_SID")
TWILIO_AUTH_TOKEN = _get("TWILIO_AUTH_TOKEN")
TWILIO_PHONE_NUMBER = _get("TWILIO_PHONE_NUMBER")

# Host only, no scheme. Webhooks are built as https://{PUBLIC_HOST}/...
PUBLIC_HOST = _get("PUBLIC_HOST").removeprefix("https://").removeprefix("http://").rstrip("/")

PERPLEXITY_API_KEY = _get("PERPLEXITY_API_KEY")
BRIGHTDATA_API_KEY = _get("BRIGHTDATA_API_KEY")

REALTIME_MODEL = _get("REALTIME_MODEL", "gpt-realtime-2.1")

# marin and cedar are the two highest quality voices. Locked once the model emits audio,
# so it cannot be swapped mid-call -- restart the server to change it.
REALTIME_VOICE = _get("REALTIME_VOICE", "cedar")

# Safety valve for development. When set, every call is redirected here no matter what
# research turned up, so a lookup can never dial a real company by accident.
# Unset it only when you intend to call the number research found.
FORCE_TO_NUMBER = _get("FORCE_TO_NUMBER")


def https_url(path: str) -> str:
    return f"https://{PUBLIC_HOST}{path}"


def wss_url(path: str) -> str:
    return f"wss://{PUBLIC_HOST}{path}"


def missing_twilio() -> list[str]:
    """Names of unset Twilio settings. Empty list means we can place a call."""
    required = {
        "TWILIO_ACCOUNT_SID": TWILIO_ACCOUNT_SID,
        "TWILIO_AUTH_TOKEN": TWILIO_AUTH_TOKEN,
        "TWILIO_PHONE_NUMBER": TWILIO_PHONE_NUMBER,
        "PUBLIC_HOST": PUBLIC_HOST,
    }
    return [name for name, value in required.items() if not value]
