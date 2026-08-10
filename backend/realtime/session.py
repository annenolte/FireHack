"""OpenAI Realtime WebSocket session.

Connect, configure with the nested GA session shape, and hand back a stream of parsed
server events. Knows nothing about Twilio -- the bridge wires the two together.
"""

import json
import logging
from typing import Any, AsyncIterator

import websockets

from backend import config
from backend.realtime import tools

log = logging.getLogger("akira.realtime")

REALTIME_URL = "wss://api.openai.com/v1/realtime"


def build_session_update(instructions: str, voice: str = config.REALTIME_VOICE) -> dict:
    """The nested GA session shape. The flat beta keys (`input_audio_format`,
    `modalities`) are rejected outright by the GA API.

    scripts/check_realtime.py sends whatever this returns, so the preflight check and
    the live call can never drift apart.
    """
    return {
        "type": "session.update",
        "session": {
            "type": "realtime",
            "model": config.REALTIME_MODEL,
            "output_modalities": ["audio"],
            "audio": {
                "input": {
                    "format": {"type": "audio/pcmu"},
                    # eagerness low: the model waits longer before deciding the caller
                    # has started talking. At the default ("auto") a cough, a line
                    # click, or its own echo on speakerphone triggers an interrupt, and
                    # a greeting that keeps getting cut restarts from the top forever.
                    "turn_detection": {"type": "semantic_vad", "eagerness": "low"},
                    # Without this the model still hears the caller, but
                    # conversation.item.input_audio_transcription.completed never fires
                    # and their half of the transcript stays empty.
                    # gpt-4o-transcribe is markedly better than whisper-1 on noisy
                    # 8kHz phone audio, which is all we ever get here.
                    "transcription": {"model": "gpt-4o-transcribe"},
                },
                "output": {
                    "format": {"type": "audio/pcmu"},
                    "voice": voice,
                },
            },
            "instructions": instructions,
            "tools": tools.SCHEMAS,
            "tool_choice": "auto",
        },
    }


class RealtimeSession:
    """One Realtime WebSocket. Use as an async context manager."""

    def __init__(self, instructions: str, voice: str = config.REALTIME_VOICE):
        self.instructions = instructions
        # voice is locked once the model emits audio, so it is set up front and never
        # touched again. Everything else in the session can be updated mid-call.
        self.voice = voice
        self.ws: Any = None

    async def __aenter__(self) -> "RealtimeSession":
        url = f"{REALTIME_URL}?model={config.REALTIME_MODEL}"
        self.ws = await websockets.connect(
            url,
            additional_headers={"Authorization": f"Bearer {config.OPENAI_API_KEY}"},
            max_size=None,  # audio deltas get large
        )
        log.info("realtime socket open (model=%s)", config.REALTIME_MODEL)
        return self

    async def __aexit__(self, *exc: Any) -> None:
        if self.ws:
            await self.ws.close()
            log.info("realtime socket closed")

    async def send(self, event: dict) -> None:
        await self.ws.send(json.dumps(event))

    async def configure(self) -> None:
        await self.send(build_session_update(self.instructions, self.voice))

    async def request_response(self, instructions: str | None = None) -> None:
        """Ask the model to speak. Pass instructions to steer just this one turn."""
        event: dict[str, Any] = {"type": "response.create"}
        if instructions:
            event["response"] = {"instructions": instructions}
        await self.send(event)

    async def events(self) -> AsyncIterator[dict]:
        """Parsed server events. Every type is logged at debug level -- when the demo
        breaks, this log is the only way to find out why."""
        async for raw in self.ws:
            event = json.loads(raw)
            kind = event.get("type", "?")

            if kind == "error":
                err = event.get("error", {})
                log.error(
                    "realtime error event_id=%s type=%s message=%s param=%s",
                    event.get("event_id"),
                    err.get("type"),
                    err.get("message"),
                    err.get("param"),
                )
            elif kind not in ("response.output_audio.delta",):
                # Audio deltas arrive every 20ms or so; logging each one drowns the log.
                log.debug("realtime event: %s", kind)

            yield event
