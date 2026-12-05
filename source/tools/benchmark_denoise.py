"""Compare the denoisers on repeatable 16 kHz speech mixtures."""

import argparse
import time
from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfilt

from dspstudio import SR
from dspstudio.audio import read_audio
from dspstudio.automatic import enhance_recording as wiener
from dspstudio.denoise import enhance_recording as gtcrn
from dspstudio.diagnostics import si_sdr


def mixtures(clean, seed):
    rng = np.random.default_rng(seed)
    white = rng.standard_normal(len(clean))
    t = np.arange(len(clean)) / SR
    fan = sosfilt(butter(3, 700, fs=SR, output="sos"), white)
    fan += 0.16 * np.sin(2 * np.pi * 100 * t) + 0.10 * np.sin(2 * np.pi * 200 * t)
    bursts = (0.08 + 0.92 * (np.sin(2 * np.pi * 1.4 * t) > 0.55)) * white
    for name, noise, db in (("white", white, 5), ("fan-like", fan, 0), ("bursts", bursts, 0)):
        yield name, *mix_at_snr(clean, noise, db)


def mix_at_snr(clean, noise, db):
    length = min(len(clean), len(noise))
    clean, noise = clean[:length], noise[:length]
    gain = np.linalg.norm(clean) / (np.linalg.norm(noise) * 10 ** (db / 20))
    mixed = clean + gain * noise
    scale = min(1, 0.95 / np.max(np.abs(mixed)))
    return (mixed * scale).astype(np.float32), (clean * scale).astype(np.float32)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", type=Path, nargs="+")
    parser.add_argument("--recorded-noise", type=Path, action="append", default=[])
    args = parser.parse_args()
    print("file,case,input_si_sdr_db,wiener_si_sdr_db,gtcrn_si_sdr_db,gtcrn_seconds")
    noise_recordings = [(path.stem, read_audio(path)) for path in args.recorded_noise]
    for index, path in enumerate(args.files):
        clip = read_audio(path)[:10 * SR]
        cases = ([(name, *mix_at_snr(clip, noise, 0)) for name, noise in noise_recordings]
                 if noise_recordings else mixtures(clip, seed=445 + index))
        for name, mixed, clean in cases:
            start = time.perf_counter()
            enhanced = gtcrn(mixed)
            elapsed = time.perf_counter() - start
            print(f"{path.stem},{name},{si_sdr(clean, mixed):.2f},{si_sdr(clean, wiener(mixed)):.2f},"
                  f"{si_sdr(clean, enhanced):.2f},{elapsed:.2f}")
        print(f"{path.stem},clean,,{si_sdr(clip, wiener(clip)):.2f},{si_sdr(clip, gtcrn(clip)):.2f},")


if __name__ == "__main__":
    main()
