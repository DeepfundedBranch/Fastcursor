# fastcursor

Controls the mouse and keyboard of one Windows 11 PC from spoken or typed commands, as fast as possible. For personal use.

Say "Hey Jarvis, open notepad", hold a key and speak, or type into the command box that a hotkey opens. Speech becomes text
on the PC itself. It can be used without hands: questions are answered by voice, and "show numbers" makes everything
clickable by its number. For each command, fastcursor tries in this order:

1. a **built-in command** (open an app, switch window, scroll, shortcuts),
2. a **saved route**, for example `search {query} on youtube`,
3. **Claude**, through your own Claude Code login. After a success you can save the steps as a route, so the next time
   needs no Claude call.

- [HOME.md](HOME.md): set it up on your PC
- [docs/ROUTES.md](docs/ROUTES.md): the route file format
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it is built
- [DECISIONS.md](DECISIONS.md): decisions and assumptions

Voice commands use the model [Parakeet TDT 0.6B v2](https://huggingface.co/nvidia/parakeet-tdt-0.6b-v2) by NVIDIA
(CC BY 4.0), in the [ONNX version](https://huggingface.co/istupakov/parakeet-tdt-0.6b-v2-onnx) by istupakov.

## Development

```
uv venv --managed-python --python 3.13 && uv pip install -e .[dev]
pytest                    # on Linux: shared logic, Chrome and the interface (needs a display, for example xvfb-run)
```

The Windows tests run in GitHub Actions, only for commits whose message contains `[windows]`.
