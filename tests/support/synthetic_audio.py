import io

import numpy as np
import soundfile as sf

SAMPLE_RATE = 16000

VOICED = [(0.0, 2.0), (5.0, 7.0), (10.0, 12.0)]

TONE = 440


def synthetic_audio(fmt: str = "WAV", voiced=VOICED, length: float | None = None) -> bytes:
    samples = np.zeros(int(max(voiced[-1][1], length or 0.0) * SAMPLE_RATE), dtype=np.float32)
    for start, end, *tone in voiced:
        t = np.arange(int((end - start) * SAMPLE_RATE)) / SAMPLE_RATE
        frequency = tone[0] if tone else TONE
        samples[int(start * SAMPLE_RATE):int(end * SAMPLE_RATE)] = (
            0.3 * np.sin(2 * np.pi * frequency * t))
    buffer = io.BytesIO()
    sf.write(buffer, samples, SAMPLE_RATE, format=fmt)
    return buffer.getvalue()
