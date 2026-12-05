"""Reproducible self checks for both source and frozen distributions."""
import json
import platform
import tempfile
import time
from pathlib import Path
import numpy as np
from scipy import signal
from .dsp import SR, rms, safe_output, EchoConfig, add_echo, undo_echo
from .automatic import enhance_recording as wiener, suppress_room_reverb
from .denoise import MODEL as DENOISE_MODEL, enhance_recording
from .audio import AudioEngine, read_audio, write_audio
from .voiceprint import EcapaEncoder, VoiceprintStore


def synthetic_voice(identity=0, seed=1, seconds=4):
    rng = np.random.default_rng(seed)
    t = np.arange(round(seconds*SR))/SR
    f0 = (110 if identity==0 else 205)+4*np.sin(2*np.pi*1.3*t)+rng.uniform(-3,3)
    phase = np.cumsum(f0)/SR
    source = sum(np.sin(2*np.pi*k*phase)/k for k in range(1,25))
    formants = (550,1400,2400) if identity==0 else (850,2100,3300)
    shaped = np.zeros(len(t))
    for f in formants:
        b,a = signal.iirpeak(f,6,fs=SR)
        shaped += signal.lfilter(b,a,source)
    shaped *= .5+.4*np.sin(2*np.pi*3.1*t+rng.uniform(0,1))**2
    shaped += rng.normal(0,.0001,len(t))
    return safe_output(shaped/max(rms(shaped),1e-8)*.12)


def si_sdr(reference, estimate):
    target = reference.astype(np.float64) - np.mean(reference)
    value = estimate.astype(np.float64) - np.mean(estimate)
    aligned = target * (np.dot(value, target) / np.dot(target, target))
    return float(10 * np.log10(np.sum(aligned ** 2) / max(np.sum((value - aligned) ** 2), 1e-15)))


def denoise_test_mixture():
    clean = read_audio(DENOISE_MODEL.with_name("denoise_test_speech.flac"))
    noise = np.random.default_rng(99).standard_normal(len(clean))
    t = np.arange(len(clean)) / SR
    noise *= 0.08 + 0.92 * (np.sin(2 * np.pi * 1.4 * t) > 0.55)
    noise *= np.linalg.norm(clean) / np.linalg.norm(noise)
    mixed = clean + noise
    scale = min(1, 0.95 / np.max(np.abs(mixed)))
    return (clean * scale).astype(np.float32), (mixed * scale).astype(np.float32)


def run_checks(hardware=False, demo_dir=None):
    report = {"software":"DSP Studio 1.0.0", "platform":platform.platform(),
              "test_material":"Public-domain text read by a LibriSpeech speaker with seeded noise, plus synthetic signals. No real-member accuracy evaluation.",
              "checks":{},"passed":False}
    clean = synthetic_voice()
    speech, noisy = denoise_test_mixture()
    enhanced = enhance_recording(noisy)
    before, after = si_sdr(speech, noisy), si_sdr(speech, enhanced)
    baseline = si_sdr(speech, wiener(noisy))
    dry_score = si_sdr(speech, enhance_recording(speech))
    report["checks"]["enhancement"] = {
        "model": "GTCRN", "input_si_sdr_db": before, "wiener_si_sdr_db": baseline,
        "output_si_sdr_db": after, "clean_si_sdr_db": dry_score,
        "passed": after > max(before, baseline) + 4 and dry_score > 18,
    }
    echoed,scale = add_echo(clean,EchoConfig())
    restored = undo_echo(echoed,EchoConfig(),scale,len(clean))
    max_error = float(np.max(abs(restored-clean)))
    report["checks"]["known_echo_inverse"]={"max_absolute_error":max_error,"passed":max_error<2e-6}
    envelope = np.tile(np.r_[np.ones(SR // 4), np.zeros(SR // 4)], 8)
    dry = np.asarray(clean * envelope, dtype=np.float32)
    response = np.zeros(SR // 4)
    response[[0, 640, 1120, 1760, 2240]] = [1, -0.37, 0.40, -0.27, 0.21]
    wet = signal.fftconvolve(dry, response)[:len(dry)].astype(np.float32)
    recovered = suppress_room_reverb(wet)
    tail = envelope == 0
    suppression = float(20 * np.log10(rms(wet[tail]) / rms(recovered[tail])))
    report["checks"]["blind_dereverb"] = {"tail_reduction_db": suppression, "passed": suppression > 1.2}
    with tempfile.TemporaryDirectory(prefix="dsp_check_") as temp:
        encoder = EcapaEncoder()
        root = Path(temp) / "speakers"
        store = VoiceprintStore(root, encoder)
        store.enroll("合成测试甲", synthetic_voice(0, 10, seconds=6))
        store.enroll("合成测试乙", synthetic_voice(1, 20, seconds=6))
        reloaded = VoiceprintStore(root, encoder)
        match = reloaded.identify(synthetic_voice(1, 98))
        persisted = len(reloaded.entries) == 2 and len(match["scores"]) == 2
        report["checks"]["speaker_pipeline"] = {"restart_persistence": persisted, "passed": persisted,
            "note": "Offline ECAPA inference and persistent single-recording templates on synthetic input."}
        path=Path(temp)/"中文路径.wav"
        write_audio(path,clean)
        error=float(np.max(abs(read_audio(path)-clean)))
        report["checks"]["wav_io"]={"max_pcm16_error":error,"passed":error<4e-5}
    # Loading algorithms alone misses failures in the frozen Qt dependency chain.
    from PySide6.QtWidgets import QApplication,QWidget
    from PySide6.QtCore import qVersion
    from sounddevice import get_portaudio_version

    audio_version, audio_version_text = get_portaudio_version()
    report["checks"]["portaudio_runtime"] = {"version": audio_version_text, "passed": audio_version > 0}
    qt_app=QApplication.instance() or QApplication(["DSPSelfCheck","-platform","offscreen"])
    widget=QWidget()
    widget.resize(320,160)
    rendered=not widget.grab().isNull()
    report["checks"]["qt_runtime"]={"qt_version":qVersion(),"widget_rendered":rendered,"passed":rendered}
    widget.close()
    qt_app.processEvents()
    if demo_dir:
        folder=Path(demo_dir)
        folder.mkdir(parents=True,exist_ok=True)
        for filename,data in [("01_公开朗读原音.wav",speech),("02_公开朗读叠加噪声.wav",noisy),
                              ("03_公开朗读GTCRN降噪.wav",enhanced),("04_合成测试回声.wav",echoed),
                              ("05_去混响测试干声_合成.wav",dry),("06_房间混响输入_合成.wav",wet),
                              ("07_回响抑制结果_合成.wav",recovered)]:
            write_audio(folder/filename,data)
        (folder/"样例说明.txt").write_text(
            "01–03 使用 LibriSpeech 3436-172162-0000 的前 4 秒。朗读者 Anders Lankford，文字 Thomas Bulfinch。\n"
            "录音许可 CC BY 4.0 https://creativecommons.org/licenses/by/4.0/ 。来源 https://www.openslr.org/12/ 。\n"
            "原录音重采样为 16 kHz 并截取 4 秒。02 叠加间歇噪声，03 是 GTCRN 结果。04–07 为合成信号。\n"
            "房间回响抑制演示：只导入 06，点击抑制房间回响。05 是用于对比的合成干声。\n"
            "本组说话人识别请通过麦克风录制每位实际成员的语音并注册。\n",encoding="utf-8")
    if hardware:
        engine=AudioEngine()
        try:
            devices=engine.devices()
            engine.start_recording()
            time.sleep(1.2)
            capture=engine.stop_recording()
            t=np.arange(SR//2)/SR
            tone=(.025*np.sin(2*np.pi*440*t)*np.sin(np.pi*np.arange(len(t))/len(t))**2).astype(np.float32)
            engine.play(tone,volume=.5)
            time.sleep(.7)
            engine.start_acoustic(np.tile(tone,4),volume=.3)
            started=time.monotonic()
            while not engine.done and time.monotonic()-started<8:
                time.sleep(.05)
            duplex=engine.stop_recording()
            report["checks"]["hardware"]={"device_count":len(devices),"captured_samples":len(capture),
                "capture_rms":rms(capture),"input_stream_opened":True,"output_stream_opened":True,
                "duplex_samples":len(duplex),"duplex_reference_samples":len(engine.reference),
                "passed":len(capture)>SR//2 and len(duplex)>SR*2,
                "note":"Device access verified. Does not prove audibility or real-speaker accuracy; captured audio is not saved."}
        except Exception as exc:
            report["checks"]["hardware"]={"passed":False,"error":str(exc)}
        finally:
            engine.close()
    report["passed"]=all(c["passed"] for c in report["checks"].values())
    return report


def main(args):
    import argparse
    parser=argparse.ArgumentParser(description="DSP Studio 自检（不会保存麦克风录音）")
    parser.add_argument("--report",default="self_check.json")
    parser.add_argument("--hardware",action="store_true")
    parser.add_argument("--make-demo")
    options=parser.parse_args(args)
    try:
        result=run_checks(options.hardware,options.make_demo)
    except Exception as exc:
        import traceback
        result={"passed":False,"error":str(exc),"traceback":traceback.format_exc()}
    report_path=Path(options.report)
    report_path.parent.mkdir(parents=True,exist_ok=True)
    report_path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    return 0 if result["passed"] else 1
