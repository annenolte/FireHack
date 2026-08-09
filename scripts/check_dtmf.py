"""Verify synthesized DTMF actually decodes back to the digits we asked for.

Runs a Goertzel detector over the generated audio, which is roughly what an IVR does.
If this passes, the tones are well formed; if an IVR still misses them, the problem is
tone duration or level, not the synthesis.

    .venv/bin/python scripts/check_dtmf.py
"""

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.realtime import dtmf  # noqa: E402

ROW_FREQS = (697, 770, 852, 941)
COL_FREQS = (1209, 1336, 1477, 1633)

KEYPAD = {
    (697, 1209): "1", (697, 1336): "2", (697, 1477): "3", (697, 1633): "A",
    (770, 1209): "4", (770, 1336): "5", (770, 1477): "6", (770, 1633): "B",
    (852, 1209): "7", (852, 1336): "8", (852, 1477): "9", (852, 1633): "C",
    (941, 1209): "*", (941, 1336): "0", (941, 1477): "#", (941, 1633): "D",
}


def goertzel(samples: list[int], target_hz: float, rate: int = 8000) -> float:
    """Energy at one frequency."""
    n = len(samples)
    k = int(0.5 + n * target_hz / rate)
    omega = 2 * math.pi * k / n
    coeff = 2 * math.cos(omega)
    s1 = s2 = 0.0
    for sample in samples:
        s0 = sample + coeff * s1 - s2
        s2, s1 = s1, s0
    return s1 * s1 + s2 * s2 - coeff * s1 * s2


def decode(samples: list[int]) -> str:
    row = max(ROW_FREQS, key=lambda f: goertzel(samples, f))
    col = max(COL_FREQS, key=lambda f: goertzel(samples, f))
    return KEYPAD.get((row, col), "?")


def main() -> int:
    # Codec round-trip first: a broken encoder would fail everything downstream.
    worst = 0
    for value in range(-32000, 32000, 97):
        back = dtmf.mulaw_to_linear(dtmf.linear_to_mulaw(value))
        worst = max(worst, abs(back - value) / 32768 * 100)
    print(f"mu-law round-trip worst error: {worst:.2f}% of full scale")
    if worst > 10:
        print("FAIL: codec error too high")
        return 1

    target = "0123456789*#"
    print(f"\nsynthesizing: {target}")

    tone_samples = dtmf.SAMPLE_RATE * dtmf.TONE_MS // 1000
    gap_samples = dtmf.SAMPLE_RATE * dtmf.GAP_MS // 1000
    stride = tone_samples + gap_samples

    audio = dtmf.digits_to_mulaw(target)
    pcm = [dtmf.mulaw_to_linear(b) for b in audio]

    decoded = ""
    for index in range(len(target)):
        start = index * stride
        decoded += decode(pcm[start : start + tone_samples])

    print(f"decoded     : {decoded}")

    frames = dtmf.digits_to_frames(target)
    expected_ms = len(target) * (dtmf.TONE_MS + dtmf.GAP_MS)
    print(f"\n{len(frames)} frames, {len(audio) / 8:.0f} ms audio (expected {expected_ms} ms)")

    ok = decoded == target
    print("\nPASS: every digit decodes correctly" if ok else f"\nFAIL: got {decoded!r}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
