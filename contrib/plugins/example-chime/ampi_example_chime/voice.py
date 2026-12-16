"""The speech output: a two-tone chime as a WAV file, made with the standard library only.

AMPI creates the class without arguments for every announcement and awaits ``synthesize(cfg, text)``. ``cfg`` is
the section ``tts.example-chime`` with the fields from plugin.json; ``text`` is the announcement, which a chime does
not need. Return the audio and its media type, or None to let the browser speak.
"""

import io
import math
import struct
import wave

RATE = 22050
TONE_S = 0.45


def _tone(frequency: float, seconds: float) -> bytes:
    frames = int(RATE * seconds)
    samples = (math.sin(2 * math.pi * frequency * n / RATE) * math.exp(-4.0 * n / frames) for n in range(frames))
    return b"".join(struct.pack("<h", int(sample * 0.6 * 32767)) for sample in samples)


class Chime:
    async def synthesize(self, cfg: dict, text: str) -> tuple[bytes, str] | None:
        try:
            pitch = float(cfg.get("pitch") or 880)
        except (TypeError, ValueError):
            pitch = 880.0
        pitch = min(max(pitch, 200.0), 2000.0)
        buffer = io.BytesIO()
        with wave.open(buffer, "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(RATE)
            out.writeframes(_tone(pitch, TONE_S) + _tone(pitch * 0.75, TONE_S))     # a falling fourth
        return buffer.getvalue(), "audio/wav"
