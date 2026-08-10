"""Twilio Media Stream socket.

Dispatches on the `mode` custom parameter set in the TwiML:
  echo -- bounce inbound audio straight back out, no AI    (Stage 2)
  ai   -- hand the socket to the Realtime bridge           (Stage 3+)

The echo path is kept because it isolates the Twilio half. If audio breaks later,
re-running a call in echo mode says immediately which side is at fault.
"""

import json
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from backend import state
from backend.realtime import bridge

log = logging.getLogger("akira.twilio_ws")
router = APIRouter()


async def send_media(ws: WebSocket, stream_sid: str, payload_b64: str) -> None:
    """Outbound audio. streamSid is required or the frame is dropped silently."""
    await ws.send_text(
        json.dumps({"event": "media", "streamSid": stream_sid, "media": {"payload": payload_b64}})
    )


async def send_clear(ws: WebSocket, stream_sid: str) -> None:
    """Drop whatever Twilio still has buffered. Used for barge-in in Stage 5."""
    await ws.send_text(json.dumps({"event": "clear", "streamSid": stream_sid}))


async def _echo_loop(ws: WebSocket, stream_sid: str) -> int:
    frames = 0
    while True:
        msg = json.loads(await ws.receive_text())
        event = msg.get("event")
        if event == "media":
            await send_media(ws, stream_sid, msg["media"]["payload"])
            frames += 1
            if frames % 250 == 0:  # ~5s of audio at 20ms/frame
                log.debug("echoed %d frames", frames)
        elif event == "stop":
            return frames


@router.websocket("/ws/twilio")
async def twilio_stream(ws: WebSocket):
    await ws.accept()
    session: state.CallSession | None = None
    stream_sid: str | None = None
    mode = "echo"

    try:
        # Frames before `start` carry no audio. Read until we know who this is.
        while stream_sid is None:
            msg = json.loads(await ws.receive_text())
            event = msg.get("event")

            if event == "connected":
                log.info("twilio stream connected, protocol=%s", msg.get("protocol"))

            elif event == "start":
                start = msg.get("start", {})
                params = start.get("customParameters") or {}
                stream_sid = start.get("streamSid")
                call_sid = start.get("callSid")
                call_id = params.get("call_id", "")
                mode = params.get("mode", "echo")
                session = state.get(call_id) or (state.get_by_sid(call_sid) if call_sid else None)
                log.info(
                    "stream start streamSid=%s callSid=%s call_id=%s mode=%s matched=%s",
                    stream_sid,
                    call_sid,
                    call_id,
                    mode,
                    bool(session),
                )
                if session:
                    async with session.lock:
                        session.stream_sid = stream_sid
                        if call_sid:
                            state.bind_sid(session, call_sid)
                        session.status = "streaming"
                        session.log("stream_start", stream_sid=stream_sid, mode=mode)

            elif event == "stop":
                log.info("stream stopped before start frame")
                return

        if mode == "ai":
            if session is None:
                # Without a session we have no goal and nowhere to record the call.
                log.error("ai mode but no matching call session; falling back to echo")
            else:
                await bridge.run(ws, session, stream_sid)
                return

        frames = await _echo_loop(ws, stream_sid)
        log.info("stream stop after %d frames", frames)

    except WebSocketDisconnect:
        log.info("twilio socket disconnected")
    except Exception:
        log.exception("twilio socket error")
    finally:
        if session:
            async with session.lock:
                session.status = "stream_closed"
                session.log("stream_stop")
