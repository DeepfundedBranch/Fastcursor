"""One-time measurement: local speech recognition with computer speech. Deleted after the run."""
import ctypes
import os
import threading
import time
import wave
from pathlib import Path

threading.Timer(200, os._exit, (0,)).start()
os.environ["HF_HUB_DISABLE_TELEMETRY"] = "1"
clock = time.perf_counter


def memory():
    class C(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_ulong), ("pf", ctypes.c_ulong)] + [(n, ctypes.c_size_t) for n in "peak now a b c d e f".split()]
    c = C(cb=ctypes.sizeof(C))
    k = ctypes.WinDLL("kernel32")
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.K32GetProcessMemoryInfo(ctypes.c_void_p(k.GetCurrentProcess()), ctypes.byref(c), c.cb)
    return f"{c.now / 1e6:.0f} MB, peak {c.peak / 1e6:.0f} MB"


from huggingface_hub import HfApi, snapshot_download

REPO = "istupakov/parakeet-tdt-0.6b-v3-onnx"
info = HfApi(token=False).model_info(REPO, files_metadata=True)
print("revision", info.sha, info.last_modified, info.card_data and info.card_data.get("license"))
for f in info.siblings:
    print("  ", f.rfilename, f.size, f.lfs and f.lfs.sha256)
s = clock()
FILES = ["config.json", "vocab.txt", "encoder-model.int8.onnx", "decoder_joint-model.int8.onnx"]
path = Path("model")
snapshot_download(REPO, revision=info.sha, local_dir=path, allow_patterns=FILES, token=False)
print("download", round(clock() - s, 1), "s", sorted((p.name, p.stat().st_size) for p in path.iterdir()), flush=True)
s = clock()
import numpy as np
import onnx_asr
import onnxruntime as rt

print("imports", round(clock() - s, 2), "s", memory())
options = rt.SessionOptions()
options.add_session_config_entry("session.intra_op.allow_spinning", "0")
s = clock()
model = onnx_asr.load_model("nemo-parakeet-tdt-0.6b-v3", path, quantization="int8", sess_options=options)
print("load", round(clock() - s, 2), "s", memory())
s = clock()
print("first, silence", repr(model.recognize(np.zeros(16000, np.float32))), round((clock() - s) * 1000), "ms", memory(), flush=True)

import comtypes.client

voice = comtypes.client.CreateObject("SAPI.SpVoice")
voices = voice.GetVoices()
names = [voices.Item(i).GetDescription() for i in range(voices.Count)]
print("voices", names)


def speak(text, number=0):
    stream = comtypes.client.CreateObject("SAPI.SpFileStream")
    stream.Format.Type = 18  # 16 kHz, 16 bit, mono
    stream.Open("speech.wav", 3)
    voice.Voice = voices.Item(number)
    voice.AudioOutputStream = stream
    voice.Speak(text)
    stream.Close()
    with wave.open("speech.wav") as f:
        assert (f.getframerate(), f.getnchannels()) == (16000, 1)
        return np.frombuffer(f.readframes(f.getnframes()), np.int16).astype(np.float32) / 32768


TEXTS = [
    "open notepad", "open discord", "open youtube", "search for lofi music on youtube", "switch to spotify", "scroll down", "scroll down three times",
    "press control s", "press control shift t", "press enter", "press alt f 4", "close the window", "minimize the window", "volume up", "mute", "play", "next song",
    "go to github dot com", "type hello world", "type I will be there at ten thirty", "stop", "pause", "continue", "think about how to sort my downloads",
    "right click on Anna and mute her", "open task manager", "open file explorer", "undo", "copy", "new tab", "go back", "yes", "no", "record a route", "quit fastcursor",
]
total = []
for text in TEXTS:
    for number in range(min(2, len(names))):
        audio = speak(text, number)
        s = clock()
        heard = model.recognize(audio)
        ms = (clock() - s) * 1000
        total.append(ms / (len(audio) / 16))
        print(f"  {number} {len(audio) / 16000:.1f} s {ms:4.0f} ms  {text!r} -> {heard!r}", flush=True)
print("part of real time", round(float(np.median(total)), 3), memory(), os.cpu_count(), "processors")
audio = speak("open notepad")
for cut in (0.1, 0.3):
    print("very short", cut, repr(model.recognize(audio[: int(cut * 16000)])))
print("noise", repr(model.recognize(np.random.default_rng(1).normal(0, 0.05, 32000).astype(np.float32))))
import sounddevice as sd

print("sound", sd.query_hostapis())
for what in (lambda: sd.query_devices(kind="input"), lambda: sd.InputStream(samplerate=16000, channels=1)):
    try:
        print(what())
    except Exception as e:
        print(type(e).__name__, type(e).__mro__, e)
os._exit(0)
