import numpy as np
import pytest
from scipy.signal import fftconvolve

from dspstudio import SR
from dspstudio.automatic import enhance_recording, suppress_room_reverb
from dspstudio.diagnostics import synthetic_voice
from dspstudio.voiceprint import VoiceprintStore


def test_automatic_noise_estimation_with_speech_from_first_sample():
    clean = synthetic_voice(seconds=5)
    noise = np.random.default_rng(22).normal(0, 0.045, len(clean)).astype(np.float32)
    mixed = clean + noise
    enhanced = enhance_recording(mixed)
    assert enhanced.shape == mixed.shape
    assert np.mean((enhanced - clean) ** 2) < 0.7 * np.mean(noise ** 2)
    np.testing.assert_array_equal(enhance_recording(mixed, strength=0), mixed)


def test_blind_dereverberation_reduces_late_reflection_energy():
    dry = synthetic_voice(seconds=4) * np.tile(
        np.r_[np.ones(SR // 4), np.zeros(SR // 4)], 8
    )
    response = np.zeros(SR // 4)
    response[[0, 640, 1120, 1760, 2240]] = [1, -0.37, 0.40, -0.27, 0.21]
    wet = fftconvolve(dry, response)[:len(dry)].astype(np.float32)
    progress = []
    result = suppress_room_reverb(wet, progress=progress.append)
    tail = (dry == 0)
    assert len(result) == len(wet)
    assert progress[-1] == 100
    assert np.mean(result[tail] ** 2) < 0.75 * np.mean(wet[tail] ** 2)
    assert np.max(np.abs(suppress_room_reverb(np.zeros(SR)))) == 0
    np.testing.assert_array_equal(suppress_room_reverb(wet, strength=0), wet)


class TestEncoder:
    __test__ = False

    def embed(self, audio):
        from scipy.signal import correlate

        center = len(audio) - 1
        repeat = correlate(audio, audio, method="fft")[center + 60:center + 160]
        return np.eye(2, dtype=np.float32)[int(repeat.argmax() + 60 < 110)]


def test_one_recording_replaces_template_and_survives_restart(tmp_path):
    store = VoiceprintStore(tmp_path, TestEncoder())
    with pytest.raises(ValueError, match="有效语音"):
        store.enroll("甲", np.zeros(6 * SR))
    store.enroll("甲", synthetic_voice(0, 15, seconds=7))
    store.enroll("乙", synthetic_voice(1, 20, seconds=7))
    old = store.entries[0]["file"]
    store.enroll("甲", synthetic_voice(0, 30, seconds=7))
    assert len(store.entries) == 2
    assert not (tmp_path / old).exists()
    restored = VoiceprintStore(tmp_path, TestEncoder())
    assert restored.identify(synthetic_voice(1, 99))["name"] == "乙"
    restored.remove("乙")
    assert restored.members() == ["甲"]
