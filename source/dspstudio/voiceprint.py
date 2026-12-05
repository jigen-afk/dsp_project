"""One recording per member with an offline SpeechBrain ECAPA-TDNN encoder."""

import logging
import uuid
from pathlib import Path

from . import SR
from .speaker import SpeakerStore

MODEL = Path(__file__).resolve().parent / "models" / "ecapa.onnx"
MIN_SIMILARITY = 0.30
MIN_MARGIN = 0.08


def _unit(vector):
    import numpy as np

    norm = np.linalg.norm(vector)
    if not np.isfinite(norm) or norm < 1e-8:
        raise ValueError("无法提取有效声纹")
    return np.asarray(vector / norm, dtype=np.float32)


def _speech_chunks(audio, enrollment):
    import numpy as np
    from .dsp import mono_audio

    audio = mono_audio(audio)
    frame = SR // 50
    frames = audio[:len(audio) // frame * frame].reshape(-1, frame)
    if not len(frames):
        raise ValueError("语音太短")
    power = np.mean(frames ** 2, axis=1)
    peak = np.quantile(power, 0.90)
    background = np.quantile(power, 0.20)
    gate = max(0.0015 ** 2, 0.015 * peak, min(3 * background, 0.30 * peak))
    loud = power >= gate
    minimum = 5 if enrollment else 2
    # At least some active frames should have harmonic/formant structure.
    spectrum = np.abs(np.fft.rfft(frames[loud] * np.hanning(frame), axis=1)) ** 2 + 1e-12
    flatness = np.exp(np.mean(np.log(spectrum), axis=1)) / np.mean(spectrum, axis=1)
    if np.sum(loud) * frame < minimum * SR or np.sum(flatness < 0.24) < 25:
        raise ValueError(f"需要至少 {minimum} 秒清晰的有效语音")
    # Keep short pauses and transitions adjacent to voiced frames.
    padded = np.convolve(loud, np.ones(7), mode="same") > 0
    speech = frames[padded].reshape(-1)
    count = min(8, max(1, round(len(speech) / (4 * SR))))
    if len(speech) > 38 * SR:
        starts = np.linspace(0, len(speech) - 4 * SR, count, dtype=int)
        return [speech[start:start + 4 * SR] for start in starts]
    return np.array_split(speech, count)


class EcapaEncoder:
    def __init__(self, model=MODEL):
        self.model = Path(model)
        self.session = None

    def embed(self, audio):
        import numpy as np

        if self.session is None:
            if not self.model.is_file():
                raise RuntimeError("缺少 ECAPA-TDNN 模型，请重新安装完整程序。")
            import onnxruntime as ort

            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            self.session = ort.InferenceSession(str(self.model), options, providers=["CPUExecutionProvider"])
        waveform = np.ascontiguousarray(audio[None, :], dtype=np.float32)
        return _unit(self.session.run(["embedding"], {"audio": waveform})[0][0])


class VoiceprintStore(SpeakerStore):
    """Store one ECAPA template per name in a directory separate from legacy MFCCs."""

    def __init__(self, root, encoder=None):
        super().__init__(root)
        self.encoder = EcapaEncoder() if encoder is None else encoder

    def _template(self, audio, enrollment):
        import numpy as np

        embeddings = [self.encoder.embed(chunk) for chunk in _speech_chunks(audio, enrollment)]
        return _unit(np.mean(embeddings, axis=0))

    def enroll(self, name, audio):
        import numpy as np

        name = name.strip()
        if not 1 <= len(name) <= 30:
            raise ValueError("姓名需要 1～30 个字符")
        embedding = self._template(audio, enrollment=True)
        entry = {"name": name, "file": uuid.uuid4().hex + ".npz", "seconds": round(len(audio) / SR, 2)}
        path = self._path(entry)
        np.savez_compressed(path, embedding=embedding)
        previous = self.entries
        self.entries = [old for old in previous if old["name"] != name] + [entry]
        try:
            self.save()
        except Exception:
            self.entries = previous
            path.unlink(missing_ok=True)
            raise
        for old in previous:
            if old["name"] == name:
                try:
                    self._path(old).unlink(missing_ok=True)
                except OSError:
                    logging.warning("Unable to delete replaced voiceprint", exc_info=True)
        return entry

    def identify(self, audio):
        import numpy as np

        if len(self.members()) < 2:
            raise ValueError("请先注册至少两名成员")
        query = self._template(audio, enrollment=False)
        scores = []
        for entry in self.entries:
            with np.load(self._path(entry), allow_pickle=False) as saved:
                embedding = saved["embedding"]
            if embedding.shape != query.shape:
                raise ValueError(f"{entry['name']} 的声纹格式有误，请重新注册")
            scores.append((entry["name"], float(np.clip(query @ _unit(embedding), -1, 1))))
        scores.sort(key=lambda pair: pair[1], reverse=True)
        candidate, best = scores[0]
        margin = best - scores[1][1]
        uncertain = best < MIN_SIMILARITY or margin < MIN_MARGIN
        return {"name": "待确认" if uncertain else candidate, "candidate": candidate,
                "scores": scores, "margin": margin, "uncertain": uncertain}
