"""Tool schemas and handlers.

The model decides when to use these. Do not try to detect IVR menus with keyword
matching on the transcript -- give the model the tool and let it choose.

Tool calls double as the dashboard's reasoning display: speech-to-speech has no visible
planning step, so the tool stream is how a human watches the agent think.
"""

import json
import logging
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from fastapi import WebSocket

from backend import state
from backend.realtime import dtmf

log = logging.getLogger("akira.tools")


@dataclass
class ToolContext:
    """Everything a handler might need to act on the live call."""

    twilio_ws: WebSocket
    stream_sid: str
    call: state.CallSession


SCHEMAS: list[dict] = [
    {
        "type": "function",
        "name": "press_digits",
        "description": (
            "Press keypad digits on the phone, for navigating an automated phone menu "
            "(IVR). Use this when a recorded menu asks you to press a number. Pass only "
            "the digits to press, for example '2' or '1#'. Do not use this to talk to a "
            "human."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "digits": {
                    "type": "string",
                    "description": "Digits to press, e.g. '0', '2', '1#'. 0-9, * and # only.",
                },
                "reason": {
                    "type": "string",
                    "description": "Why these digits, e.g. 'menu said press 2 for billing'.",
                },
            },
            "required": ["digits"],
        },
    },
]


async def _press_digits(args: dict, ctx: ToolContext) -> dict:
    digits = str(args.get("digits", ""))
    reason = args.get("reason", "")

    clean = "".join(d for d in digits.upper() if d in dtmf.VALID_DIGITS)
    if not clean:
        return {"ok": False, "error": f"no valid digits in {digits!r}"}

    frames = dtmf.digits_to_frames(clean)
    for payload in frames:
        await ctx.twilio_ws.send_text(
            json.dumps(
                {
                    "event": "media",
                    "streamSid": ctx.stream_sid,
                    "media": {"payload": payload},
                }
            )
        )

    log.info("pressed %s (%d frames) -- %s", clean, len(frames), reason)
    ctx.call.log("press_digits", digits=clean, reason=reason)
    return {"ok": True, "pressed": clean}


HANDLERS: dict[str, Callable[[dict, ToolContext], Awaitable[dict]]] = {
    "press_digits": _press_digits,
}


async def dispatch(name: str, arguments: str, ctx: ToolContext) -> dict:
    """Run a tool call. Never raises -- the model gets the error as its result."""
    handler = HANDLERS.get(name)
    if handler is None:
        log.warning("model called unknown tool %s", name)
        return {"ok": False, "error": f"unknown tool {name}"}

    try:
        args: dict[str, Any] = json.loads(arguments) if arguments else {}
    except json.JSONDecodeError:
        return {"ok": False, "error": "arguments were not valid JSON"}

    try:
        return await handler(args, ctx)
    except Exception as exc:  # a tool failure must not kill the call
        log.exception("tool %s failed", name)
        return {"ok": False, "error": repr(exc)}
