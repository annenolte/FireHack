# Akira

AI phone agent that calls companies and negotiates on your behalf. See `CLAUDE.md` for
architecture and `BUILD_STAGES.md` for the staged build plan.

## Status

| Stage | What | State |
|---|---|---|
| 0 | Accounts + tunnel | **done** — Twilio full account + voice number, OpenAI key, `gpt-realtime-2.1` reachable, GA session shape accepted, ngrok authenticated |
| 1 | Place a call, static TwiML | **done, verified on a real call** — full `initiated → ringing → in-progress → completed` sequence, audio heard |
| 2 | Media stream echo | **done, verified on a real call** — 7402 frames echoed over 149s, caller heard their own voice |
| 3 | OpenAI speaks into the call | **done, verified on a real call** — model greeted with disclosure, clean audio, zero errors |
| 4 | Full duplex conversation | **done, verified on a real call** — real back-and-forth, both transcript directions logged |
| 5 | Barge-in and truncation | **done, verified on a real call** — 5 clean truncations from 140ms to 1860ms, zero errors |
| 6 | Phone tree navigation | **done**, with one caveat — see below |
| 7 | Dashboard | built, verified against a simulated call — not yet against a real one |
| 8 | Phases and tools | partial — `press_digits` works; phase switching not built |
| 9 | Pre-call research | **done, verified on a real call** — goal only, no number: finds the company, their real support line, and live competitor pricing |
| 9 | Post-call report | not started (transcripts auto-write to `call_logs/`) |

### Calling by goal alone

`POST /calls` with just a goal. akira researches which company to call and looks up their
number, then dials.

```bash
curl -X POST localhost:8001/calls -H 'content-type: application/json' \
  -d '{"goal":"lower my T-Mobile phone bill by $20 a month"}'
```

`FORCE_TO_NUMBER` in `.env` redirects every call to a test phone regardless of what
research found, so a lookup can never dial a real company by accident. Both numbers are
logged. **Unset it only when you intend to call the real number.**

Research takes 45-75s and runs before the phone rings, never during the call.

Stage 6 caveat: the model chooses `press_digits` correctly and the tones go down the
line, verified on a real call. The tones are verified as well-formed DTMF offline by
`scripts/check_dtmf.py`, which Goertzel-decodes all 12 digits — the same detection an
IVR performs. What has *not* been tested is a real IVR consuming them, because
CLAUDE.md forbids dialing a real company. `POST /twiml/test-ivr` is a `<Gather>` menu
built for exactly that test: point the Twilio number's voice webhook at it and dial
your own number, and Twilio reports the digit it actually detected.

Playback position uses Twilio's inbound media timestamps as the clock, capped by bytes
actually sent. Byte counting alone runs ahead of real playback because Twilio buffers;
the wall-clock delta does not. See `Playback` in `backend/realtime/bridge.py`.

### Known issues

- Speakerphone causes a feedback loop: the model hears its own voice, `semantic_vad`
  fires, and it interrupts itself mid-greeting. Use the handset or headphones when
  testing. This is not a bug in the relay.

Kill switch measured at 0.261s round-trip (target: under 1s).

## Preflight

Both run without a phone call and without Twilio:

```bash
.venv/bin/python scripts/check_realtime.py   # OpenAI key + nested GA session shape
.venv/bin/python scripts/fake_twilio.py --url ws://localhost:8001/ws/twilio
```

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env      # then fill it in
```

## Run

Port 8000 is occupied on this machine by an unrelated service, so dev uses 8001.

```bash
.venv/bin/uvicorn backend.main:app --port 8001 --reload
ngrok http 8001           # put the host (no scheme) in PUBLIC_HOST
cd frontend && npm run dev -- --port 3001
```

Ports 8000 and 3000 are occupied by unrelated services on this machine, hence 8001/3001.
The frontend reads `NEXT_PUBLIC_API` from `frontend/.env.local`.

`GET /health` reports which settings are still missing.

## Place a call

```bash
# Stage 1: static TwiML, proves credentials and tunnel
curl -X POST localhost:8001/calls -H 'content-type: application/json' \
  -d '{"to":"+1555...","mode":"say"}'

# Stage 2+: connect the media stream
curl -X POST localhost:8001/calls -H 'content-type: application/json' \
  -d '{"to":"+1555...","goal":"lower my internet bill","mode":"stream"}'

curl localhost:8001/calls/<call_id>              # status + recent events
curl -X POST localhost:8001/calls/<call_id>/hangup   # kill switch
```

Test numbers only. Do not point this at a real company's support line.

## Test without burning a call

`scripts/fake_twilio.py` impersonates a Twilio Media Stream — it sends the same
`connected` / `start` / `media` / `stop` frames and checks what comes back.

```bash
.venv/bin/python scripts/fake_twilio.py --url ws://localhost:8001/ws/twilio
```
