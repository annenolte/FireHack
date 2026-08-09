"""DTMF tone synthesis, and the G.711 mu-law codec it needs.

On a bidirectional <Connect><Stream> the only frames we may send Twilio are media, mark
and clear. There is no outbound DTMF event, so "pressing 1" means generating the actual
dual-tone signal, encoding it as mu-law, and sending it as ordinary audio.
"""

import base64
import math

# Row and column frequencies, straight off the DTMF keypad.
_ROW_HZ = {"1": 697, "2": 697, "3": 697, "A": 697,
           "4": 770, "5": 770, "6": 770, "B": 770,
           "7": 852, "8": 852, "9": 852, "C": 852,
           "*": 941, "0": 941, "#": 941, "D": 941}

_COL_HZ = {"1": 1209, "4": 1209, "7": 1209, "*": 1209,
           "2": 1336, "5": 1336, "8": 1336, "0": 1336,
           "3": 1477, "6": 1477, "9": 1477, "#": 1477,
           "A": 1633, "B": 1633, "C": 1633, "D": 1633}

VALID_DIGITS = set(_ROW_HZ)

SAMPLE_RATE = 8000
FRAME_MS = 20
SAMPLES_PER_FRAME = SAMPLE_RATE * FRAME_MS // 1000

# 100ms of tone with a 50ms gap is a reasonable default. Some IVRs are picky about
# duration; if digits are being missed, lengthen the tone before anything else.
TONE_MS = 100
GAP_MS = 50

# Well below full scale. Two summed sine waves clip easily, and a clipped DTMF tone
# fails detection.
AMPLITUDE = 8000

_SEG_END = (0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF, 0x3FFF, 0x7FFF)


def linear_to_mulaw(sample: int) -> int:
    """Encode one 16-bit signed PCM sample to a G.711 mu-law byte."""
    BIAS, CLIP = 0x84, 32635

    sign = 0x80 if sample < 0 else 0x00
    if sample < 0:
        sample = -sample
    if sample > CLIP:
        sample = CLIP
    sample += BIAS

    exponent = 7
    for index, seg_end in enumerate(_SEG_END):
        if sample <= seg_end:
            exponent = index
            break

    mantissa = (sample >> (exponent + 3)) & 0x0F
    return ~(sign | (exponent << 4) | mantissa) & 0xFF


def mulaw_to_linear(byte: int) -> int:
    """Decode a mu-law byte back to 16-bit signed PCM. Used by tests."""
    byte = ~byte & 0xFF
    sign = byte & 0x80
    exponent = (byte >> 4) & 0x07
    mantissa = byte & 0x0F
    sample = ((mantissa << 3) + 0x84) << exponent
    sample -= 0x84
    return -sample if sign else sample


def _pcm_tone(digit: str, duration_ms: int) -> list[int]:
    row, col = _ROW_HZ[digit], _COL_HZ[digit]
    count = SAMPLE_RATE * duration_ms // 1000
    return [
        int(
            AMPLITUDE
            * (
                math.sin(2 * math.pi * row * n / SAMPLE_RATE)
                + math.sin(2 * math.pi * col * n / SAMPLE_RATE)
            )
            / 2
        )
        for n in range(count)
    ]


def digits_to_mulaw(digits: str, tone_ms: int = TONE_MS, gap_ms: int = GAP_MS) -> bytes:
    """Raw mu-law bytes for a digit string, each tone followed by a gap."""
    silence_byte = linear_to_mulaw(0)
    gap = bytes([silence_byte]) * (SAMPLE_RATE * gap_ms // 1000)

    out = bytearray()
    for digit in digits:
        digit = digit.upper()
        if digit not in VALID_DIGITS:
            continue  # skip spaces, dashes, anything else in a typed string
        out.extend(linear_to_mulaw(s) for s in _pcm_tone(digit, tone_ms))
        out.extend(gap)
    return bytes(out)


def digits_to_frames(digits: str, **kwargs) -> list[str]:
    """Base64 payloads sized like Twilio's own 20ms frames, ready to send as media."""
    audio = digits_to_mulaw(digits, **kwargs)
    return [
        base64.b64encode(audio[i : i + SAMPLES_PER_FRAME]).decode()
        for i in range(0, len(audio), SAMPLES_PER_FRAME)
    ]
