"""A measurement, not a test: which speech model hears commands and names of programs better."""

import sys
import time
from pathlib import Path

import pytest

pytestmark = [pytest.mark.windows, pytest.mark.timeout(600)]
if sys.platform != "win32":
    pytest.skip("needs Windows", allow_module_level=True)

from fastcursor import voice
from fastcursor.win.speech import speak

SAID = [
    "open wiz tree", "wiz tree", "open wiztree", "open discord", "discord", "open spotify", "open firefox", "open steam",
    "open obs studio", "open obsidian", "open visual studio code", "open notepad", "scroll down three times", "stop",
    "pause", "continue", "press control shift t", "press alt f 4", "quit fastcursor", "search for lofi music on youtube",
    "drag volume to seventy percent", "right click on sam and mute him", "type hello world", "close the window",
]  # fmt: skip


def test_probe(show, tmp_path):
    import numpy as np
    import onnx_asr
    from huggingface_hub import HfApi, snapshot_download

    models = {}
    for version in ("v2", "v3"):
        repo = f"istupakov/parakeet-tdt-0.6b-{version}-onnx"
        info = HfApi().model_info(repo, files_metadata=True, token=False)
        show(f"PROBE {repo} {info.sha} {info.last_modified} {info.card_data.license} {info.card_data.language}")
        for file in info.siblings:
            show(f"PROBE   {file.rfilename} {file.size}")
        folder = Path("D:/probe") / version
        snapshot_download(repo, revision=info.sha, local_dir=folder, allow_patterns=list(voice.FILES), token=False)
        start = time.perf_counter()
        models[version] = onnx_asr.load_model(f"nemo-parakeet-tdt-0.6b-{version}", folder, quantization="int8")
        show(f"PROBE   loaded in {time.perf_counter() - start:.1f} s")
    rng = np.random.default_rng(1)
    for text in SAID:
        clear = speak(text)
        noisy = (clear + rng.normal(0, 0.02, len(clear))).astype(np.float32)
        quiet = (clear * 0.05 + rng.normal(0, 0.002, len(clear))).astype(np.float32)
        cut = clear[: int(len(clear) * 0.85)]
        heard = {v: [m.recognize(s) for s in (clear, noisy, quiet, cut)] for v, m in models.items()}
        show(f"PROBE {text!r}: v2 {heard['v2']} | v3 {heard['v3']}")
    for seconds in (0.5, 2.0):
        for volume in (0.0, 0.002, 0.02, 0.1):
            noise = (
                rng.normal(0, volume, int(voice.RATE * seconds)).astype(np.float32)
                if volume
                else np.zeros(int(voice.RATE * seconds), np.float32)
            )
            show(
                f"PROBE noise {seconds} s {volume}: "
                + " | ".join(f"{v} {m.recognize(noise)!r}" for v, m in models.items())
            )
