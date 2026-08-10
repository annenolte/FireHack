"""Audio relay between the Twilio media stream and the Realtime session.

Two tasks run concurrently under asyncio.gather. If either dies, both are torn down and
the call is marked failed. Nothing slow may be awaited inside either loop -- a single
blocking call produces audible stutter.
"""

import asyncio
import base64
import json
import logging

from fastapi import WebSocket

from backend import state, transcript
from backend.realtime import prompts, tools
from backend.research import brief
from backend.realtime.session import RealtimeSession

log = logging.getLogger("akira.bridge")

# G.711 mu-law at 8kHz: 8 bytes per millisecond of audio.
BYTES_PER_MS = 8
# Twilio's own media frames are 20ms. Match them.
FRAME_BYTES = BYTES_PER_MS * 20


class Playback:
    """Tracks how much of the current response has actually reached the caller's ear.

    Twilio buffers whatever we send it, so bytes-forwarded runs ahead of bytes-played.
    Inbound media frames carry a timestamp that advances in real time, so the delta
    between the timestamp when the response started and the latest one is a good proxy
    for playback position. That is capped by the audio we have actually sent, because
    truncating past the end of the real audio is an API error.
    """

    def __init__(self) -> None:
        self.latest_media_ts = 0  # ms, from Twilio inbound frames
        self.response_start_ts: int | None = None
        self.item_id: str | None = None
        self.sent_bytes = 0

    @property
    def speaking(self) -> bool:
        return self.item_id is not None and self.response_start_ts is not None

    def on_outbound_delta(self, item_id: str, payload_b64: str) -> None:
        if self.response_start_ts is None:
            self.response_start_ts = self.latest_media_ts
            self.item_id = item_id
        self.sent_bytes += len(base64.b64decode(payload_b64))

    def played_ms(self) -> int:
        if self.response_start_ts is None:
            return 0
        elapsed = self.latest_media_ts - self.response_start_ts
        sent_ms = self.sent_bytes // BYTES_PER_MS
        return max(0, min(elapsed, sent_ms))

    def reset(self) -> None:
        self.response_start_ts = None
        self.item_id = None
        self.sent_bytes = 0


async def _twilio_to_openai(
    twilio_ws: WebSocket,
    realtime: RealtimeSession,
    call: state.CallSession,
    playback: Playback,
    forward_input: bool,
) -> None:
    """Inbound audio, straight into the model's input buffer.

    Nothing slow may be awaited in here. A single blocking call is audible as stutter.
    """
    frames = 0
    while True:
        msg = json.loads(await twilio_ws.receive_text())
        event = msg.get("event")

        if event == "media":
            frames += 1
            # Drives the playback clock used for truncation.
            playback.latest_media_ts = int(msg["media"]["timestamp"])
            if forward_input:
                # Base64 mu-law passes straight through. No decode, no resample.
                await realtime.send(
                    {
                        "type": "input_audio_buffer.append",
                        "audio": msg["media"]["payload"],
                    }
                )
        elif event == "stop":
            log.info("twilio stop after %d inbound frames", frames)
            return
        elif event == "mark":
            log.debug("mark completed: %s", msg.get("mark", {}).get("name"))


async def _handle_barge_in(
    twilio_ws: WebSocket,
    realtime: RealtimeSession,
    call: state.CallSession,
    stream_sid: str,
    playback: Playback,
) -> None:
    """The rep started talking over us. Order matters.

    Skipping the truncate is the subtle failure: audio stops so it looks fixed, but the
    model still believes it said the whole sentence and the conversation quietly drifts.
    """
    if not playback.speaking:
        # Normal and correct: the caller spoke while we were silent, or interrupted in
        # the gap between a response starting and its first audio delta. Nothing was
        # buffered and nothing played, so there is nothing to clear or truncate.
        # Logged anyway -- an unexplained silent skip looks identical to a broken one.
        log.debug("speech_started while not speaking; no truncation needed")
        return

    played = playback.played_ms()

    # 1. Drop whatever Twilio still has buffered, so we stop talking into their ear.
    await twilio_ws.send_text(json.dumps({"event": "clear", "streamSid": stream_sid}))

    # 2. Tell the model how much of that item the caller actually heard.
    await realtime.send(
        {
            "type": "conversation.item.truncate",
            "item_id": playback.item_id,
            "content_index": 0,
            "audio_end_ms": played,
        }
    )

    log.info("barge-in: cleared buffer, truncated item %s at %dms", playback.item_id, played)
    call.log("barge_in", item_id=playback.item_id, audio_end_ms=played)

    # 3. Reset local tracking.
    playback.reset()


async def _run_tool_calls(
    response_done: dict,
    twilio_ws: WebSocket,
    realtime: RealtimeSession,
    call: state.CallSession,
    stream_sid: str,
) -> None:
    """Execute any function calls in a finished response, then let the model continue.

    A response can hold more than one output item, so every item is checked rather than
    just output[0].
    """
    outputs = response_done.get("response", {}).get("output", []) or []
    calls = [item for item in outputs if item.get("type") == "function_call"]
    if not calls:
        return

    ctx = tools.ToolContext(twilio_ws=twilio_ws, stream_sid=stream_sid, call=call)

    for item in calls:
        name = item.get("name", "")
        arguments = item.get("arguments", "") or "{}"
        log.info("tool call: %s(%s)", name, arguments)
        call.log("tool_call", name=name, arguments=arguments)

        result = await tools.dispatch(name, arguments, ctx)
        call.log("tool_result", name=name, result=result)

        # call_id ties the output back to the call. Mismatch and the model ignores it.
        await realtime.send(
            {
                "type": "conversation.item.create",
                "item": {
                    "type": "function_call_output",
                    "call_id": item.get("call_id"),
                    "output": json.dumps(result),
                },
            }
        )

    # The model is waiting on the result before it speaks again.
    await realtime.request_response()


async def _openai_to_twilio(
    twilio_ws: WebSocket,
    realtime: RealtimeSession,
    call: state.CallSession,
    stream_sid: str,
    playback: Playback,
) -> None:
    """Outbound audio plus transcripts."""
    audio_frames = 0

    async for event in realtime.events():
        kind = event.get("type")

        if kind == "session.created":
            await realtime.configure()

        elif kind == "session.updated":
            log.info("session configured, requesting greeting")
            await realtime.request_response(prompts.greeting_instructions(call.goal))

        elif kind == "input_audio_buffer.speech_started":
            await _handle_barge_in(twilio_ws, realtime, call, stream_sid, playback)

        elif kind == "response.output_audio.delta":
            # The only event that carries audio bytes. The model emits big chunks
            # (~400ms); Twilio's own stream is 20ms frames. Sending blobs makes
            # playback lumpy, so re-slice to frame size before forwarding.
            audio = base64.b64decode(event["delta"])
            for i in range(0, len(audio), FRAME_BYTES):
                await twilio_ws.send_text(
                    json.dumps(
                        {
                            "event": "media",
                            "streamSid": stream_sid,
                            "media": {
                                "payload": base64.b64encode(audio[i : i + FRAME_BYTES]).decode()
                            },
                        }
                    )
                )
            playback.on_outbound_delta(event.get("item_id", ""), event["delta"])
            audio_frames += 1

        elif kind == "response.output_audio_transcript.delta":
            # Streamed to dashboards but deliberately not stored: the .done event below
            # records the whole turn, and keeping every delta would bloat the log.
            call.publish("agent_delta", text=event.get("delta", ""))

        elif kind == "response.output_audio_transcript.done":
            text = event.get("transcript", "")
            log.info("akira said: %s", text)
            call.log("agent_said", text=text)

        elif kind == "input_audio_buffer.committed":
            # Reserve the rep's place in the transcript NOW. Transcription completes
            # asynchronously and often lands after akira has already replied, which
            # renders their line below the answer to it.
            call.publish("rep_pending", item_id=event.get("item_id", ""))

        elif kind == "conversation.item.input_audio_transcription.completed":
            text = event.get("transcript", "")
            log.info("rep said: %s", text)
            call.log("rep_said", text=text, item_id=event.get("item_id", ""))

        elif kind == "response.done":
            log.info("response done (%d audio deltas forwarded so far)", audio_frames)
            # The turn is over, so there is nothing left to truncate.
            playback.reset()
            await _run_tool_calls(event, twilio_ws, realtime, call, stream_sid)

        elif kind == "error":
            call.log("realtime_error", message=event.get("error", {}).get("message"))


async def run(
    twilio_ws: WebSocket,
    call: state.CallSession,
    stream_sid: str,
    forward_input: bool = True,
) -> None:
    """Own the call for its lifetime. Returns when either side hangs up.

    forward_input=False reverts to Stage 3 behaviour (model speaks, hears nothing),
    which isolates the outbound path if audio ever breaks.
    """
    instructions = prompts.opening_instructions(call.goal, brief.to_prompt_block(call.brief))

    async with RealtimeSession(instructions) as realtime:
        async with call.lock:
            call.status = "ai_connected"
            call.log("realtime_connected")

        playback = Playback()

        tasks = [
            asyncio.create_task(
                _twilio_to_openai(twilio_ws, realtime, call, playback, forward_input),
                name="twilio->openai",
            ),
            asyncio.create_task(
                _openai_to_twilio(twilio_ws, realtime, call, stream_sid, playback),
                name="openai->twilio",
            ),
        ]

        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)

        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

        # The call is over, so this cannot affect audio. Written before the exception
        # check below so a crashed call still leaves a transcript to debug from.
        path = transcript.write(call)
        if path:
            call.publish("transcript_written", text=path.name)

        # Surface whichever task ended the call, so a crash is never silent.
        for task in done:
            exc = task.exception()
            if exc:
                log.error("bridge task %s failed: %r", task.get_name(), exc)
                async with call.lock:
                    call.status = "failed"
                    call.log("bridge_failed", task=task.get_name(), error=repr(exc))
                raise exc
