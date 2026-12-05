"""Export the pinned SpeechBrain ECAPA checkpoint to waveform-input ONNX.

Conversion requires PyTorch, SpeechBrain and ONNX. The app only needs ONNX Runtime.
"""

import argparse
from pathlib import Path

import numpy as np
import onnxruntime
import torch
from speechbrain.lobes.features import Fbank
from speechbrain.lobes.models.ECAPA_TDNN import ECAPA_TDNN
from torch import nn
from torch.nn import functional as F


class WaveformEncoder(nn.Module):
    def __init__(self, checkpoint):
        super().__init__()
        features = Fbank(n_mels=80)
        self.filterbank = features.compute_fbanks
        self.encoder = ECAPA_TDNN(
            input_size=80, channels=[1024, 1024, 1024, 1024, 3072],
            kernel_sizes=[5, 3, 3, 3, 1], dilations=[1, 2, 3, 4, 1],
            attention_channels=128, lin_neurons=192,
        )
        self.encoder.load_state_dict(torch.load(checkpoint, map_location="cpu", weights_only=True))
        # ONNX Runtime can evaluate a fixed Fourier bank using a real convolution.
        sample = torch.arange(400, dtype=torch.float64)
        phase = (2 * torch.pi / 400) * torch.arange(201, dtype=torch.float64)[:, None] * sample
        kernel = torch.cat((phase.cos(), -phase.sin())) * features.compute_STFT.window
        self.register_buffer("fourier", kernel[:, None, :].float())

    def forward(self, audio):
        spectrum = F.conv1d(audio[:, None, :], self.fourier, stride=160, padding=200)
        power = spectrum[:, :201].square() + spectrum[:, 201:].square()
        mel = self.filterbank(power.transpose(1, 2))
        return self.encoder(mel - mel.mean(dim=1, keepdim=True))[:, 0, :]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    torch.set_num_threads(2)
    torch.manual_seed(123)
    model = WaveformEncoder(args.checkpoint).eval()
    probe = torch.randn(1, 32000) * 0.1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with torch.inference_mode():
        torch.onnx.export(model, probe, str(args.output), opset_version=17, dynamo=False,
                          input_names=["audio"], output_names=["embedding"],
                          dynamic_axes={"audio": {1: "samples"}})
        session = onnxruntime.InferenceSession(str(args.output), providers=["CPUExecutionProvider"])
        fbank = Fbank(n_mels=80).eval()
        for samples in (32000, 71360):
            audio = torch.randn(1, samples) * 0.1
            features = fbank(audio)
            expected = model.encoder(features - features.mean(dim=1, keepdim=True))[:, 0, :].numpy()
            actual = session.run(None, {"audio": audio.numpy()})[0]
            np.testing.assert_allclose(actual, expected, atol=2e-4, rtol=1e-3)


if __name__ == "__main__":
    main()
