"""Offline 16 kHz speech enhancement using the original GTCRN ONNX model."""

from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy.fft import irfft, rfft
from scipy.signal.windows import hann

from .dsp import mono_audio, safe_output

FFT_SIZE = 512
HOP = 256
WINDOW = np.sqrt(hann(FFT_SIZE, sym=False)).astype(np.float32)
MODEL = Path(__file__).resolve().parent / "models" / "gtcrn_simple.onnx"
CACHES = {
    "conv_cache": (2, 1, 16, 16, 33),
    "tra_cache": (2, 3, 1, 1, 16),
    "inter_cache": (2, 1, 33, 16),
}


@lru_cache(maxsize=1)
def _session():
    import onnxruntime as ort

    if not MODEL.is_file():
        raise RuntimeError("缺少 GTCRN 降噪模型，请重新安装完整程序。")
    options = ort.SessionOptions()
    options.intra_op_num_threads = 1
    options.inter_op_num_threads = 1
    return ort.InferenceSession(str(MODEL), options, providers=["CPUExecutionProvider"])


def enhance_recording(audio, strength=1.0, progress=None):
    """Run stateful spectral inference, then blend with the aligned original."""
    x = mono_audio(audio)
    if not 0 <= strength <= 1:
        raise ValueError("降噪强度应在 0～1 之间")
    if strength == 0 or len(x) < 2 or not np.any(x):
        return x.copy()

    excess = (-len(x)) % HOP
    padded = np.pad(x, (HOP, HOP + excess), mode="reflect")
    session = _session()
    # Reset recurrent state between recordings, while retaining it between frames.
    caches = {name: np.zeros(shape, dtype=np.float32) for name, shape in CACHES.items()}
    output = np.zeros_like(padded)
    overlap = np.zeros_like(padded)
    squared_window = WINDOW ** 2
    model_input = np.empty((1, FFT_SIZE // 2 + 1, 1, 2), dtype=np.float32)
    for offset in range(0, len(padded) - FFT_SIZE + 1, HOP):
        section = slice(offset, offset + FFT_SIZE)
        spectrum = rfft(padded[section] * WINDOW)
        model_input[0, :, 0, 0] = spectrum.real
        model_input[0, :, 0, 1] = spectrum.imag
        enhanced, *updated = session.run(None, {"mix": model_input, **caches})
        caches = dict(zip(CACHES, updated))
        bins = enhanced[0, :, 0]
        output[section] += irfft(bins[:, 0] + 1j * bins[:, 1], n=FFT_SIZE) * WINDOW
        overlap[section] += squared_window
        if progress and offset % (32 * HOP) == 0:
            progress(offset * 100 // (len(padded) - HOP))
    keep = slice(HOP, HOP + len(x))
    restored = output[keep] / overlap[keep]
    if progress:
        progress(100)
    return safe_output(x + strength * (restored - x))
