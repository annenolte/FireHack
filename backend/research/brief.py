"""Pre-call research.

Runs before the Twilio call is placed, never during. Any network call inside the audio
path is a bug. Output is deliberately compact: long instructions raise time-to-first-
token, and dead air on a phone call is worse than slightly weaker leverage.
"""

import json
import logging
import re

import httpx

from backend import config

log = logging.getLogger("akira.research")

# gpt-5-search-api is not supported on the Responses API; gpt-5 with the web_search
# tool is. Verified against the live API.
RESEARCH_MODEL = "gpt-5"
TIMEOUT = 90.0

SCHEMA_HINT = """Return ONLY a JSON object, no prose, with these keys:
{
  "company": "official company name, or null if you cannot tell",
  "phone": "main customer service number in E.164 like +18005551234, or null",
  "phone_source": "where the number came from",
  "ivr_hint": "how their phone menu works and which option reaches a human, or null",
  "leverage": ["3-5 short factual bullets: competitor pricing, known retention offers, typical fee waiver policy"]
}"""


async def research(goal: str) -> dict:
    """Look up who to call and what leverage exists. Never raises."""
    prompt = (
        f"A customer wants to accomplish this by phone: {goal!r}\n\n"
        "Identify which company they need to call. Find that company's main customer "
        "service phone number for existing customers in the United States. Then find "
        "concrete negotiation leverage: what competitors currently charge for the "
        "equivalent service, any retention or loyalty offers that company is known to "
        "give, and their typical policy on waiving fees.\n\n"
        "Keep every bullet under 20 words and factual. No advice, no filler.\n\n"
        f"{SCHEMA_HINT}"
    )

    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            response = await client.post(
                "https://api.openai.com/v1/responses",
                headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
                json={
                    "model": RESEARCH_MODEL,
                    "input": prompt,
                    "tools": [{"type": "web_search"}],
                    # This is a lookup, not a reasoning problem. High effort roughly
                    # triples the wait before the phone even rings.
                    "reasoning": {"effort": "low"},
                },
            )
        response.raise_for_status()
        data = response.json()
    except Exception as exc:
        log.warning("research failed, continuing without a brief: %r", exc)
        return {"ok": False, "error": repr(exc)}

    text = _extract_text(data)
    parsed = _extract_json(text)
    if parsed is None:
        log.warning("research returned unparseable output")
        return {"ok": False, "error": "could not parse research output", "raw": text[:500]}

    parsed["ok"] = True
    log.info(
        "research: company=%s phone=%s leverage=%d bullets",
        parsed.get("company"),
        parsed.get("phone"),
        len(parsed.get("leverage") or []),
    )
    return parsed


def _extract_text(data: dict) -> str:
    """Pull the assistant text out of a Responses API payload."""
    if isinstance(data.get("output_text"), str):
        return data["output_text"]

    chunks: list[str] = []
    for item in data.get("output", []) or []:
        for part in item.get("content", []) or []:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                chunks.append(part["text"])
    return "\n".join(chunks)


def _extract_json(text: str) -> dict | None:
    """Tolerate fenced code blocks and stray prose around the JSON."""
    if not text:
        return None
    candidate = text.strip()
    if "```" in candidate:
        candidate = candidate.split("```")[1]
        candidate = candidate.removeprefix("json").strip()

    start, end = candidate.find("{"), candidate.rfind("}")
    if start == -1 or end == -1:
        return None
    try:
        return json.loads(candidate[start : end + 1])
    except json.JSONDecodeError:
        return None


_CITATION = re.compile(r"\(?\[[^\]]*\]\([^)]*\)\)?")
_BARE_URL = re.compile(r"https?://\S+")


def _clean(text: str) -> str:
    """Strip citations and URLs.

    The search model annotates every claim with markdown links. Left in, the voice
    model reads them out loud -- "espanol dot verizon dot com" mid-negotiation.
    """
    text = _CITATION.sub("", text)
    text = _BARE_URL.sub("", text)
    return " ".join(text.split()).strip(" .,;") or ""


def to_prompt_block(brief: dict) -> str:
    """Compact leverage text for injection into the opening instructions."""
    if not brief.get("ok"):
        return ""

    lines: list[str] = []
    if brief.get("company"):
        lines.append(f"You are calling {_clean(brief['company'])}.")
    if brief.get("ivr_hint"):
        lines.append(f"Their phone menu: {_clean(brief['ivr_hint'])}")

    leverage = [_clean(b) for b in (brief.get("leverage") or [])]
    leverage = [b for b in leverage if b][:5]
    if leverage:
        lines.append(
            "Facts you can cite if useful. Say them like a person quoting a price, "
            "never read a source or a link:"
        )
        lines.extend(f"- {bullet}" for bullet in leverage)

    return "\n".join(lines)
