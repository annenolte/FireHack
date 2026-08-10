# akira: staged build plan

Nine stages. Each one ends in something you can run and see working. Do not start a stage
until the previous stage's acceptance test passes on a real phone call.

Time estimates assume a 24 to 36 hour hackathon and one or two people on the voice path.
The critical path is Stages 1 through 5. Everything after that is score, not survival.

**Total to a demoable core: roughly 8 to 11 hours. Budget the rest for the phone tree
problem (Stage 6), which is the part people underestimate.**

---

## Stage 0: Accounts and tunnel

**Time: 30 min**

Nothing here is code, but a blocked account at hour 14 kills the project.

- Twilio account, buy a phone number with Voice capability.
- Confirm the account is out of trial, or verify the destination number. Trial accounts
  prepend a message to every call and only dial verified numbers.
- OpenAI API key with Realtime access. Check the model is reachable before building around it.
- `ngrok http 8000`. Note the HTTPS URL. Twilio needs a public `wss://` endpoint and will
  not connect to `ws://`.
- A second phone you control to receive test calls.

**Acceptance:** `curl` the OpenAI models endpoint and confirm `gpt-realtime-2.1` is listed.
Twilio console shows a number you own.

**Trap:** ngrok free tier gives you a new URL on every restart. Every restart means updating
the TwiML webhook. Consider a static domain or a reserved subdomain if you have one.

---

## Stage 1: Place a call that plays static TwiML

**Time: 45 min**

Proves credentials, webhook reachability, and the tunnel. No audio pipeline yet.

Build:
- `POST /calls` endpoint. Takes a destination number, uses the Twilio REST client to create
  a call with `url` pointing at your TwiML webhook.
- `POST /twiml/voice` returning a hardcoded `<Response><Say>Testing</Say></Response>`.
- `POST /twiml/status` to log status callbacks (`initiated`, `ringing`, `answered`,
  `completed`). Register it via `status_callback` on the call create.

**Acceptance:** your phone rings, a robotic voice says "Testing", and your server logs show
the full status callback sequence.

**Trap:** if the webhook 500s, Twilio hangs up with a generic error and the logs on your side
may be empty. Check the Twilio console call log for the actual HTTP response it received.

---

## Stage 2: Media stream connects and echoes

**Time: 1 hr**

Proves the audio path in both directions with zero AI involved. If this stage is solid,
later audio bugs are almost always in the OpenAI half.

Swap the TwiML to:

```xml
<Response>
  <Connect>
    <Stream url="wss://{PUBLIC_HOST}/ws/twilio">
      <Parameter name="call_id" value="{internal_id}" />
    </Stream>
  </Connect>
</Response>
```

Build `/ws/twilio` to handle the four inbound frame types:

| Frame | Action |
|---|---|
| `connected` | Log the protocol version |
| `start` | Store `start.streamSid`, `start.callSid`, `start.customParameters.call_id` |
| `media` | `media.payload` is base64 mu-law. Echo it straight back. |
| `stop` | Tear down |

Echo back with `{"event": "media", "streamSid": sid, "media": {"payload": same_payload}}`.

**Acceptance:** you speak into the phone and hear yourself back with a short delay.

**Traps:**
- `streamSid` is required on every outbound frame. Omitting it fails silently.
- Twilio's format is fixed at `audio/x-mulaw`, 8000 Hz, 1 channel. Do not resample.
- Never include audio file header bytes in the payload. Raw samples only.
- Custom parameters are how you tie the socket back to your call record. Use them instead of
  trying to parse a query string.

---

## Stage 3: OpenAI session connects and speaks one line

**Time: 1.5 hr**

Still no conversation. Just proving the model can push audio into a live call.

Build `realtime/session.py`:
- Connect to `wss://api.openai.com/v1/realtime?model=gpt-realtime-2.1` with the auth header.
- On `session.created`, send `session.update` using the nested GA shape with
  `audio.input.format` and `audio.output.format` both set to `{"type": "audio/pcmu"}`.
- Send `response.create` to make the model speak first.
- On `response.output_audio.delta`, forward the base64 delta as a Twilio media frame.

**Acceptance:** you answer the phone and the model greets you unprompted, in a voice that
sounds clean and not chipmunked or robotic.

**Traps:**
- The flat `input_audio_format` / `modalities` keys from beta-era tutorials are rejected by
  the GA API. Use the nested `session.audio.*` object.
- The event is `response.output_audio.delta`. `response.audio.delta` is the old name and
  never fires.
- `response.done` contains transcripts, not audio bytes. Only the delta events carry audio.
- Set `voice` before the first audio output. It is locked for the session after that.
- Garbled or fast audio means a format mismatch. Confirm `audio/pcmu` on both sides.

---

## Stage 4: Full duplex conversation

**Time: 1 hr**

Connect the other direction. Forward inbound Twilio media into
`input_audio_buffer.append` as the `audio` field. Leave `turn_detection` on
(`semantic_vad`) so the model decides when you have stopped talking.

Also subscribe to transcript events and log them:
- `response.output_audio_transcript.delta` for what akira says
- `conversation.item.input_audio_transcription.completed` for what the other person says

**Acceptance:** a genuine back-and-forth conversation over the phone with no manual
intervention, and both sides of the transcript appearing in your logs.

**Traps:**
- Do not `await` anything slow inside the audio forwarding loop. A single blocking call
  produces audible stutter.
- Run the Twilio relay and the OpenAI relay as concurrent tasks under `asyncio.gather`, and
  cancel both if either dies.
- Tune `semantic_vad` if the model cuts people off or waits too long. This is worth ten
  minutes and no more.

---

## Stage 5: Barge-in and truncation

**Time: 1.5 hr**

This is the difference between a demo that feels real and one that feels broken. Twilio
buffers everything you send it, so when the rep interrupts, akira keeps talking into their ear
for several seconds unless you handle it.

On `input_audio_buffer.speech_started` from OpenAI:

1. Send `{"event": "clear", "streamSid": sid}` to Twilio to drop buffered audio.
2. Send `conversation.item.truncate` to OpenAI with the current item id and `audio_end_ms`
   set to how much audio actually played.
3. Reset your playback counter.

For step 2 you need to know how much played. Two options:

- **Byte counting (fast, approximate):** mu-law at 8kHz is 8 bytes per millisecond. Track
  bytes forwarded since the response started.
- **Mark events (accurate, more work):** send a `mark` after each media frame. Twilio returns
  a matching `mark` when that audio finishes playing, and also returns pending marks when you
  send `clear`. Counting completed marks gives you real playback position.

Start with byte counting. Upgrade to marks only if truncation is visibly wrong.

**Acceptance:** interrupt akira mid-sentence. It stops within roughly half a second, and its
next reply acknowledges only what it actually said, not the part it was cut off from.

**Trap:** skipping the truncate step is the subtle failure. Audio stops, so it looks fixed,
but the model believes it finished the sentence and the conversation quietly desyncs.

---

## Stage 6: Phone tree navigation

**Time: 2 to 4 hr. This is the risky one.**

Real companies answer with an IVR, not a human. "Press 1 for billing." akira has to get
through it or the demo never reaches a person.

**The constraint:** on a bidirectional `<Connect><Stream>`, the only frames you can send back
to Twilio are `media`, `mark`, and `clear`. There is no outbound DTMF event. You cannot ask
Twilio to press a key for you over the stream.

Three ways around it, in order of how I'd try them:

1. **Synthesize DTMF tones as audio.** Generate the dual-tone signal for each digit, encode
   as mu-law 8kHz, send as `media` payloads. Fully self-contained, works inside the existing
   pipeline, roughly 30 lines of numpy. Some IVRs are picky about tone duration; 100ms tone
   plus 50ms gap is a reasonable start.
2. **Speak the option.** Many modern IVRs accept voice input. Give the model an instruction to
   say the menu option aloud. Zero new code, but coverage is inconsistent.
3. **Pre-dial the extension.** If you know the path, pass digits in the initial call so Twilio
   sends them before connecting the stream. Only works for a known, fixed menu.

Expose a `press_digits(digits)` tool so the model decides when to use it, rather than trying
to detect menus with keyword matching.

**Acceptance:** akira reaches a human (or a hold queue) on a real IVR without you touching
anything.

**Cut line:** if this is eating your time, demo against a number you control that answers
directly, and describe IVR navigation as the next step. Do not let this sink Stages 7 to 9.

---

## Stage 7: Dashboard

**Time: 2 hr**

Build `/ws/dashboard/{call_id}` as a fan-out socket. Every interesting event that passes
through the relay gets pushed to any connected dashboard clients.

Push: transcript deltas both directions, call status changes, current phase, tool calls, and
errors.

Frontend:
- Goal input and a launch button
- Live two-column transcript
- Phase indicator
- Tool call feed
- Kill switch

**The kill switch must route through the Twilio REST API,** updating the call status to
`completed`. Closing your own socket does not end the call, and on a bidirectional stream the
only way to stop it is to end the call. Target under one second.

**Acceptance:** open the dashboard on a laptop, call from your phone, watch the transcript
appear live. Hit kill. The phone hangs up.

**Trap:** do not block the audio relay on dashboard writes. Push to an `asyncio.Queue` and let
a separate task drain it. A slow browser must not cause stuttering audio.

---

## Stage 8: Phases and tools

**Time: 2 hr**

Three phases with distinct instructions, swapped mid-call via `session.update`. Most session
properties can be updated at any time, so this works cleanly. `voice` is the exception.

| Phase | Goal |
|---|---|
| `opening` | Reach a human, state the ask, anchor high |
| `midgame` | Deploy researched leverage, resist the first offer |
| `endgame` | Lock a concrete commitment and a confirmation number |

Tools:
- `advance_phase(phase, reason)`
- `press_digits(digits)` from Stage 6
- `lookup_competitor_offer(service_type)`
- `record_concession(description, value)`
- `end_call(outcome, summary)`

Tool call flow: watch `response.done` for `output[0].type == "function_call"`, grab `call_id`
and `arguments`, execute, then send a `conversation.item.create` with type
`function_call_output` and the matching `call_id`, then `response.create`.

Push every tool call to the dashboard. Since speech-to-speech has no separate visible planning
step, the tool stream *is* your "watch it think" panel.

**Acceptance:** the model advances its own phases during a call and you can see each
transition and tool call on the dashboard.

**Trap:** a phase change should not interrupt mid-sentence. Apply the `session.update` when
the model is not speaking.

---

## Stage 9: Research and post-call report

**Time: 1.5 hr**

**Pre-call:** hit Perplexity or Bright Data for competitor rates and known retention offers.
Compress to under roughly 400 words and inject into the opening `instructions`. Runs before
the call is placed, never during. Long instructions raise time-to-first-token, and dead air
on a phone call is worse than slightly weaker leverage.

**Post-call:** feed the full transcript plus recorded concessions to a text model and generate
tactics used, concessions won, outcome, and recommended next step. This can be a plain
Responses API call. It does not need to be Realtime.

**Acceptance:** end to end run from goal input through to a rendered report.

---

## Things that will bite you

- **60 minute session cap.** Realtime sessions max out at 60 minutes. Hold music eats this.
  Detect long silence and either warn or reconnect.
- **ngrok URL churn.** Every restart invalidates your webhook config.
- **Twilio trial restrictions.** Verified numbers only, plus a prepended message.
- **Audio format mismatch** is the single most common failure. Symptoms: chipmunk pitch,
  static, or silence. Always check `audio/pcmu` on both ends first.
- **Cost.** Roughly $1.15 per hour of audio input and $4.61 per hour of output. Testing a
  voice agent means dozens of calls. Set a spend limit.
- **Session state races.** Use one `asyncio.Lock` per call around shared mutation. Race
  conditions here produce garbled audio, which cannot be debugged live on stage.

## Disclosure, not optional

akira's first turn must identify it as an automated assistant calling on behalf of the account
holder. Several states require two-party consent for recording, judges will ask, and a prompt
engineered to pass as human turns a good project into a liability. Build it in at Stage 3 so
it is never an afterthought.

## Demo ordering

If you are short on time, demo in this order: live call with barge-in, dashboard transcript,
phase transitions, then the report. The live call is the whole pitch. Everything else is
supporting evidence.
