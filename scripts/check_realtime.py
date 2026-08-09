"""Stage 0 sanity check for the Realtime API.

Connects, sends the nested GA session.update, and reports whether the server accepted
it. No Twilio, no phone call. Run this whenever the session payload gets rejected and
you need to know if it's our shape or something else.

    .venv/bin/python scripts/check_realtime.py
"""

import asyncio
import json
import sys
from pathlib import Path

import websockets

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend import config  # noqa: E402
from backend.realtime.session import build_session_update  # noqa: E402

# Deliberately the real payload, not a copy of it.
SESSION_UPDATE = build_session_update("You are a connectivity check.")


async def main() -> int:
    url = f"wss://api.openai.com/v1/realtime?model={config.REALTIME_MODEL}"
    headers = {"Authorization": f"Bearer {config.OPENAI_API_KEY}"}
    print(f"connecting to {url}")

    try:
        async with websockets.connect(url, additional_headers=headers) as ws:
            print("websocket open")
            sent = False
            deadline = asyncio.get_event_loop().time() + 15

            while asyncio.get_event_loop().time() < deadline:
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=5)
                except asyncio.TimeoutError:
                    break

                event = json.loads(raw)
                kind = event.get("type", "?")

                if kind == "session.created":
                    print("session.created")
                    await ws.send(json.dumps(SESSION_UPDATE))
                    sent = True
                    print("sent nested GA session.update")

                elif kind == "session.updated":
                    audio = event.get("session", {}).get("audio", {})
                    print("session.updated -- ACCEPTED")
                    print("  input format :", audio.get("input", {}).get("format"))
                    print("  output format:", audio.get("output", {}).get("format"))
                    print("  voice        :", audio.get("output", {}).get("voice"))
                    print("  transcription:", audio.get("input", {}).get("transcription"))
                    print("  turn detect  :", audio.get("input", {}).get("turn_detection"))
                    print("\nPASS: nested GA shape accepted")
                    return 0

                elif kind == "error":
                    err = event.get("error", {})
                    print("ERROR event")
                    print("  event_id:", event.get("event_id"))
                    print("  message :", err.get("message"))
                    print("  param   :", err.get("param"))
                    print("\nFAIL: server rejected the payload")
                    return 1

                else:
                    print(f"  (ignored {kind})")

            print(f"\nFAIL: timed out (session.update sent={sent})")
            return 1

    except Exception as exc:
        print(f"FAIL: {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
