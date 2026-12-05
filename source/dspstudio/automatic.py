"""Blind single-channel processing for the recording workflow."""

import numpy as np
from scipy.ndimage import gaussian_filter, percentile_filter, uniform_filter1d
from scipy.signal import istft, stft

from . import SR
from .dsp import mono_audio, safe_output

WINDOW = 512
HOP = 128


def _spectrum(audio):
    return stft(audio, fs=SR, nperseg=WINDOW, noverlap=WINDOW - HOP)[2]


def _waveform(spectrum, length):
    return istft(spectrum, fs=SR, nperseg=WINDOW, noverlap=WINDOW - HOP)[1][:length]


def enhance_recording(audio, strength=1.2):
    """Track a low spectral percentile and update it conservatively under speech."""
    audio = mono_audio(audio)
    if not 0 <= strength <= 3:
        raise ValueError("降噪强度应在 0～3 之间")
    if strength == 0 or len(audio) < WINDOW:
        return audio.copy()

    spectrum = _spectrum(audio)
    power = np.abs(spectrum) ** 2
    smoothed = uniform_filter1d(power, size=5, axis=1)
    low = np.quantile(smoothed, 0.18, axis=1) * 1.45
    # Persistent harmonics can stay loud even at their temporal minimum.
    # Cap narrow spectral peaks using nearby low-energy frequency bands.
    baseline = percentile_filter(low, 30, size=21)
    ceiling = np.maximum(2.5 * baseline, 1e-12)
    noise = np.clip(low, 1e-12, ceiling)
    gain = np.empty_like(power)
    for index, frame in enumerate(smoothed.T):
        ratio = frame / noise
        speech = np.clip((ratio - 1.4) / 2.6, 0, 1)
        rate = 0.08 * (1 - speech) + 0.001 * speech
        noise = np.clip(noise + rate * (np.minimum(frame, 2 * noise) - noise), 1e-12, ceiling)
        posterior = power[:, index] / noise
        gain[:, index] = np.sqrt(np.maximum(1 - strength / (posterior + 1e-12), 0.04))
    return safe_output(_waveform(spectrum * gaussian_filter(gain, (0.6, 1.1)), len(audio)))


def suppress_echo(audio, strength=1.0, generated_echo=None, progress=None):
    """Invert the current generated echo when its channel is known; otherwise WPE."""
    audio = mono_audio(audio)
    if not 0 <= strength <= 1:
        raise ValueError("回声抑制强度应在 0～1 之间")
    if strength == 0:
        return audio.copy()
    if generated_echo is None:
        return suppress_room_reverb(audio, strength, progress)

    from .dsp import undo_echo

    restored = undo_echo(audio, generated_echo["config"], generated_echo["scale"])
    mixed = audio + strength * (restored - audio)
    if strength == 1:
        mixed = mixed[:generated_echo["length"]]
    if progress:
        progress(100)
    return safe_output(mixed)


def suppress_room_reverb(audio, strength=0.85, progress=None):
    """Single-channel WPE with regularized variance-weighted STFT prediction."""
    audio = mono_audio(audio)
    if not 0 <= strength <= 1:
        raise ValueError("回响抑制强度应在 0～1 之间")
    if strength == 0 or len(audio) < SR:
        return audio.copy()

    spectrum = _spectrum(audio)
    output = spectrum.copy()
    delay, taps = 4, 16
    history = delay + taps - 1
    # Independent frequency bins. Chunk time to bound memory for long clips.
    block_frames = 750
    context = 110
    for start in range(0, spectrum.shape[1], block_frames):
        stop = min(start + block_frames, spectrum.shape[1])
        begin = max(0, start - context)
        end = min(spectrum.shape[1], stop + context)
        block = spectrum[:, begin:end]
        if block.shape[1] <= history + taps:
            continue
        target = block[:, history:]
        predictors = np.stack([
            block[:, history - delay - lag : block.shape[1] - delay - lag]
            for lag in range(taps)
        ], axis=2)
        estimate = target.copy()
        floor = np.maximum(np.mean(np.abs(target) ** 2, axis=1, keepdims=True) * 1e-3, 1e-12)
        for _ in range(3):
            variance = uniform_filter1d(np.abs(estimate) ** 2, size=5, axis=1)
            weights = 1.0 / np.maximum(variance, floor)
            weighted_h = (predictors * weights[:, :, None]).conj().swapaxes(1, 2)
            correlation = weighted_h @ predictors
            diagonal = np.arange(taps)
            ridge = np.maximum(np.trace(correlation, axis1=1, axis2=2).real / taps * 0.005, 1e-7)
            correlation[:, diagonal, diagonal] += ridge[:, None]
            coefficients = np.linalg.solve(correlation, weighted_h @ target[:, :, None])
            estimate = target - (predictors @ coefficients)[:, :, 0]
        first = max(start, begin + history)
        local = first - begin - history
        output[:, first:stop] = (1 - strength) * target[:, local:local + stop - first]
        output[:, first:stop] += strength * estimate[:, local:local + stop - first]
        if progress:
            progress(round(100 * stop / spectrum.shape[1]))
    return safe_output(_waveform(output, len(audio)))
