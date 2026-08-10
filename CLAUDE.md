# Akira

An AI phone agent that calls companies and negotiates on the user's behalf (lower a bill,
waive a fee, cancel a service). The user states a goal, akira researches the company, places
a real outbound call, negotiates live with a human rep, and produces a post-call breakdown.

Hackathon project. Optimize for a working live demo over architectural purity.

---

## Architecture

```
Browser (Next.js)
    | WebSocket  /ws/dashboard/{call_id}
    v
FastAPI backend  <----- REST -----> Twilio REST API (place call)
    ^                                        |
    | WebSocket  /ws/twilio  <---------------+  (Twilio Media Stream, bidirectional)
    |
    +-- WebSocket  wss://api.openai.com/v1/realtime  (GPT Realtime, speech-to-speech)
```

The backend is a relay sitting between two WebSockets. Twilio audio in, OpenAI audio out,
and everything interesting gets forked to the dashboard socket as it passes through.

There is **no** separate STT or TTS service. The Realtime model does speech-to-speech in one
session. Do not add Deepgram, Whisper, or ElevenLabs to this pipeline.

### Stack

- Backend: Python 3.11+, FastAPI, `uvicorn`, `websockets`, `twilio` SDK
- Frontend: Next.js (App Router), TypeScript, Tailwind
- Voice: OpenAI Realtime API, model `gpt-realtime-2.1`
- Telephony: Twilio Programmable Voice + Media Streams
- Research: Perplexity API and/or Bright Data, called before dial
- Tunnel for local dev: ngrok (Twilio must reach a public HTTPS/WSS URL)

---

## Critical API details

These are the things that break builds. Read this section before writing any voice code.

### GPT Realtime session config uses the NESTED GA shape

The old beta format with flat `input_audio_format` / `output_audio_format` / `modalities`
keys is **rejected** by the GA API. Most blog tutorials online still show the old shape.
Use this:

```python
{
  "type": "session.update",
  "session": {
    "type": "realtime",
    "model": "gpt-realtime-2.1",
    "output_modalities": ["audio"],
    "audio": {
      "input": {
        "format": {"type": "audio/pcmu"},
        "turn_detection": {"type": "semantic_vad"}
      },
      "output": {
        "format": {"type": "audio/pcmu"},
        "voice": "marin"
      }
    },
    "instructions": "<negotiation system prompt>",
    "tools": [...],
    "tool_choice": "auto"
  }
}
```

Verified against the live API on 2026-08-09 via `scripts/check_realtime.py`. The server
accepted this payload and echoed back `semantic_vad` filled out with its defaults:
`{"type": "semantic_vad", "eagerness": "auto", "create_response": true,
"interrupt_response": true}`. Those three are the knobs to reach for if the model cuts
people off or waits too long.

- `audio/pcmu` is G.711 mu-law, which is what Twilio media streams carry (8kHz). Use it on
  both input and output so no transcoding is needed in either direction.
- `voice` cannot be changed once the model has emitted audio in a session. Set it up front.
  `marin` and `cedar` are the highest quality options.
- Everything else in the session **can** be updated mid-call via another `session.update`.
  This is how phase switching works (see below).

### Realtime server events we care about

| Event | What to do |
|---|---|
| `session.created` | Send our `session.update`, then `response.create` to speak first |
| `response.output_audio.delta` | Base64 audio chunk. Forward to Twilio immediately. |
| `response.output_audio_transcript.delta` | What akira is saying. Push to dashboard. |
| `conversation.item.input_audio_transcription.completed` | What the rep said. Push to dashboard. |
| `input_audio_buffer.speech_started` | Rep interrupted. Barge-in handling (see below). |
| `response.done` | Check `response.output[0].type == "function_call"` for tool calls. |
| `error` | Log with `event_id` and surface to dashboard. Do not silently swallow. |

Note the `output_audio` naming. `response.audio.delta` is the old beta event name and will
never fire.

Audio bytes only arrive in `response.output_audio.delta`. The `.done` and `response.done`
events contain transcripts, not audio.

### Twilio Media Stream protocol

TwiML returned from the call webhook:

```xml
<Response>
  <Connect>
    <Stream url="wss://{PUBLIC_HOST}/ws/twilio" />
  </Connect>
</Response>
```

Inbound frames from Twilio are JSON with an `event` field: `connected`, `start`, `media`,
`stop`. Capture `streamSid` from the `start` frame. It is required on every outbound frame.

- Inbound audio: `msg["media"]["payload"]` is base64 mu-law. Forward directly as the `audio`
  field of `input_audio_buffer.append`. No decoding, no resampling.
- Outbound audio: `{"event": "media", "streamSid": sid, "media": {"payload": b64}}`
- To flush queued playback (barge-in): `{"event": "clear", "streamSid": sid}`

### Barge-in is the single most demo-critical piece

Twilio buffers audio we send it. When the rep starts talking over akira, three things must
happen in this order:

1. Send `{"event": "clear", "streamSid": sid}` to Twilio so it drops buffered audio.
2. Send `conversation.item.truncate` to OpenAI with the item id and `audio_end_ms` set to
   how much audio actually played. Without this, the model believes it said the whole
   sentence and the conversation drifts.
3. Reset local playback tracking.

Track played milliseconds by counting bytes forwarded to Twilio. Mu-law at 8kHz is 8 bytes
per millisecond. Alternatively use Twilio `mark` events for exact playback position, which
is more accurate but adds a round trip.

### Other constraints

- Max Realtime session length is **60 minutes**. Hold music can eat this. Have a plan.
- Realtime session context is 128K, so a long call fits without compaction.
- `gpt-realtime-2.1` specifically improved alphanumeric recognition, which matters here
  because reps read account numbers and confirmation codes aloud.

---

## Negotiation design

### Phase-based instructions

The agent runs three phases. Do not put all three in one static prompt. Swap `instructions`
via `session.update` when the phase advances.

| Phase | Goal | Posture |
|---|---|---|
| `opening` | Get to a human, state the ask, anchor high | Polite, specific, unhurried |
| `midgame` | Deploy leverage, resist the first offer | Firm, cites competitor pricing |
| `endgame` | Lock in a concrete commitment, get a confirmation number | Cooperative, closing |

Phase transitions are driven by a `advance_phase` tool the model calls itself, plus a
fallback timer. Do not try to detect phases with regex on the transcript.

### Tools exposed to the model

- `advance_phase(phase, reason)`
- `lookup_competitor_offer(service_type)` returns pre-researched pricing
- `record_concession(description, value)` marks a win for the post-call report
- `escalate_request()` for asking to be transferred to retention or a supervisor
- `end_call(outcome, summary)`

Tool calls double as the dashboard's reasoning display. Since speech-to-speech has no
separate visible planning step, rendering the tool call stream is how the user sees the
agent "thinking". Push every `function_call` to the dashboard socket.

### Pre-call research

Runs before the Twilio call is placed, not during. Output is a compact brief (competitor
rates, known retention offers, typical fee waiver policy) injected into the opening
`instructions`. Keep it under roughly 400 words. Long instructions raise time-to-first-token
and dead air on a phone call is worse than slightly weaker leverage.

---

## Repo layout

```
backend/
  main.py                 FastAPI app, route registration
  routes/
    calls.py              POST /calls, GET /calls/{id}, TwiML webhook, status callbacks
    ws_twilio.py          Twilio media stream socket
    ws_dashboard.py       Dashboard fan-out socket
  realtime/
    session.py            OpenAI WS connect, session.update, event loop
    bridge.py             Audio relay + barge-in + playback tracking
    prompts.py            Phase instruction templates
    tools.py              Tool schemas + handlers
  research/
    brief.py              Perplexity / Bright Data pre-call research
  state.py                CallSession dataclass, in-memory registry
frontend/
  app/
    page.tsx              Goal input + call launcher
    calls/[id]/page.tsx   Live transcript, phase indicator, tool feed, kill switch
  lib/ws.ts               Dashboard socket client
```

---

## Conventions

- All I/O is `async`. Never block the event loop. Any research or DB call inside the audio
  path is a bug.
- One `CallSession` object per call, held in an in-memory dict keyed by `call_sid`. No
  database. This is a hackathon.
- Guard shared session mutation with an `asyncio.Lock` per call. Concurrency bugs here show
  up as garbled audio, which is unfixable on stage.
- The Twilio relay task and the OpenAI relay task run concurrently under
  `asyncio.gather`. If either raises, tear down both and mark the call failed.
- Log every OpenAI event type at debug level. When the demo breaks, the event log is the
  only way to find out why.
- Secrets in `.env`, never committed: `OPENAI_API_KEY`, `TWILIO_ACCOUNT_SID`,
  `TWILIO_AUTH_TOKEN`, `TWILIO_PHONE_NUMBER`, `PUBLIC_HOST`, `PERPLEXITY_API_KEY`,
  `BRIGHTDATA_API_KEY`.

---

## Non-negotiable behavior

**Disclosure.** The agent must identify itself as an automated assistant calling on behalf
of the account holder in its first turn. This is not optional and it is not a nice-to-have
for the pitch. Judges will ask, and several states require two-party consent for recording.
Do not write a prompt that instructs the model to pass as human.

**Kill switch.** The dashboard kill button must hang up within one second. Route it through
the Twilio REST API call update to `status=completed`, not just by closing our socket.

**Test numbers only.** During development, call a phone we control. Do not point the agent
at a real company's support line to test.

---

## Verification workflow

Build in this order. Each stage should be demoable on its own.

1. Twilio places a call and plays static TwiML. Proves credentials and tunnel.
2. Media stream connects and echoes inbound audio back out. Proves the audio path.
3. OpenAI session connects and the model speaks a fixed greeting into the call.
4. Full duplex conversation with VAD. Proves the core.
5. Barge-in and truncation.
6. Dashboard transcript streaming.
7. Phase switching and tools.
8. Pre-call research and post-call report.

Do not move to the next stage until the current one works on a real call.

## When docs and this file disagree

The Realtime API shape has changed twice recently. If a payload gets rejected, check
`https://developers.openai.com/api/docs/guides/realtime-conversations` before guessing, and
update this file with what actually worked.
