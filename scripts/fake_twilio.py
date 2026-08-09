"""Impersonate a Twilio Media Stream against a local server.

Lets you exercise /ws/twilio without burning a real call. Sends the same four frame
types Twilio sends, then reports what came back.

    .venv/bin/python scripts/fake_twilio.py [--url ws://localhost:8000/ws/twilio] [--call-id X]
"""

import argparse
import asyncio
import base64
import json
import math
import struct
import sys

import websockets

FRAME_MS = 20
SAMPLES_PER_FRAME = 8 * FRAME_MS  # 8kHz mu-law -> 8 samples per ms


def linear_to_mulaw(sample: int) -> int:
    """Standard G.711 mu-law encode of a 16-bit signed sample."""
    BIAS, CLIP = 0x84, 32635
    sign = 0x80 if sample < 0 else 0x00
    sample = min(abs(sample), CLIP) + BIAS
    exponent = 7
    for exp in range(7, -1, -1):
        if sample >= (1 << (exp + 7)):
            exponent = exp
            break
    else:
        exponent = 0
    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def tone_frames(seconds: float = 1.0, hz: float = 440.0) -> list[str]:
    """A sine wave chopped into 20ms base64 mu-law frames."""
    total = int(8000 * seconds)
    pcm = [int(12000 * math.sin(2 * math.pi * hz * n / 8000)) for n in range(total)]
    mulaw = bytes(linear_to_mulaw(s) for s in pcm)
    return [
        base64.b64encode(mulaw[i : i + SAMPLES_PER_FRAME]).decode()
        for i in range(0, len(mulaw), SAMPLES_PER_FRAME)
    ]


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://localhost:8000/ws/twilio")
    ap.add_argument("--call-id", default="fake-call-id")
    ap.add_argument("--seconds", type=float, default=1.0)
    ap.add_argument("--mode", default="echo", choices=["echo", "ai"])
    args = ap.parse_args()

    frames = tone_frames(args.seconds)
    print(f"connecting to {args.url}")

    async with websockets.connect(args.url) as ws:
        await ws.send(json.dumps({"event": "connected", "protocol": "Call", "version": "1.0.0"}))
        await ws.send(
            json.dumps(
                {
                    "event": "start",
                    "sequenceNumber": "1",
                    "streamSid": "MZfakestream",
                    "start": {
                        "streamSid": "MZfakestream",
                        "accountSid": "ACfake",
                        "callSid": "CAfake",
                        "customParameters": {"call_id": args.call_id, "mode": args.mode},
                        "mediaFormat": {
                            "encoding": "audio/x-mulaw",
                            "sampleRate": 8000,
                            "channels": 1,
                        },
                    },
                }
            )
        )

        received: list[dict] = []

        async def drain():
            try:
                async for raw in ws:
                    received.append(json.loads(raw))
            except Exception:
                pass

        reader = asyncio.create_task(drain())

        for i, payload in enumerate(frames):
            await ws.send(
                json.dumps(
                    {
                        "event": "media",
                        "sequenceNumber": str(i + 2),
                        "streamSid": "MZfakestream",
                        "media": {
                            "track": "inbound",
                            "chunk": str(i + 1),
                            "timestamp": str(i * FRAME_MS),
                            "payload": payload,
                        },
                    }
                )
            )
            await asyncio.sleep(FRAME_MS / 1000)  # real time, like a real call

        await asyncio.sleep(0.5)
        await ws.send(json.dumps({"event": "stop", "streamSid": "MZfakestream"}))
        await asyncio.sleep(0.2)
        reader.cancel()

    media_back = [m for m in received if m.get("event") == "media"]
    print(f"sent {len(frames)} media frames, got {len(media_back)} back")

    if not media_back:
        print("FAIL: nothing came back")
        return 1
    bad_sid = [m for m in media_back if m.get("streamSid") != "MZfakestream"]
    if bad_sid:
        print(f"FAIL: {len(bad_sid)} frames missing/incorrect streamSid")
        return 1

    if args.mode == "ai":
        # The model generates its own audio, so it should NOT match what we sent.
        audio_ms = sum(len(base64.b64decode(m["media"]["payload"])) for m in media_back) / 8
        print(f"model audio received: {audio_ms:.0f} ms across {len(media_back)} frames")
        print("PASS: model spoke into the stream")
        return 0

    identical = sum(1 for sent, got in zip(frames, media_back) if got["media"]["payload"] == sent)
    print(f"payloads matching what we sent: {identical}/{len(media_back)}")
    ok = identical == len(media_back) == len(frames)
    print("PASS: echo path is clean" if ok else "FAIL: echo mismatch")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
