import numpy as np

from dspstudio.denoise import enhance_recording
from dspstudio.diagnostics import denoise_test_mixture, si_sdr
from dspstudio.automatic import enhance_recording as wiener


def test_gtcrn_reduces_burst_noise_without_a_noise_prefix():
    clean, noisy = denoise_test_mixture()
    progress = []
    result = enhance_recording(noisy, progress=progress.append)
    old_score = si_sdr(clean, wiener(noisy))
    assert si_sdr(clean, result) > old_score + 4
    assert si_sdr(clean, enhance_recording(clean)) > 18
    assert result.shape == noisy.shape
    assert progress == sorted(progress) and progress[-1] == 100


def test_denoise_state_resets_and_blend_preserves_alignment():
    _, noisy = denoise_test_mixture()
    # Make the input deliberately non-divisible by the processing hop length.
    clip = noisy[:8011]
    full = enhance_recording(clip)
    half = enhance_recording(clip, strength=0.5)
    assert full.shape == clip.shape and np.isfinite(full).all()
    np.testing.assert_allclose(half, (full + clip) / 2, atol=1e-6, rtol=1e-5)
    np.testing.assert_array_equal(enhance_recording(clip, strength=0), clip)
    np.testing.assert_array_equal(enhance_recording(np.zeros(1001)), np.zeros(1001))
