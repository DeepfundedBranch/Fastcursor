# fastcursor

Controls the mouse and keyboard of a Windows 11 PC from spoken or typed commands, as fast as possible. A personal project.

Say "Hey Jarvis, open notepad", hold a key and speak, or type into the command box that a hotkey opens. Speech becomes text
on the PC itself. It can be used without hands: questions are answered by voice, and "show numbers" makes everything
clickable by its number. For each command, fastcursor tries in this order:

1. a **built-in command** (open an app, switch window, scroll, shortcuts),
2. a **saved route**, for example `search {query} on youtube`,
3. **Claude**, through your own Claude Code login. After a success you can save the steps as a route, so the next time
   needs no Claude call.

## Try it

You need Windows 11, about 2 GB of space, your own Claude subscription (Pro is enough), and 10 minutes plus a download of
650 MB.

1. Open PowerShell, but **not** as administrator, and install what is missing:

   ```powershell
   winget install --id Python.Python.3.13 --scope user
   winget install -e --id Google.Chrome
   winget install -e --id Anthropic.ClaudeCode
   ```

2. Open a new PowerShell window, run `claude`, and log in with **your own** subscription in the browser. Then close it. On
   claude.ai, turn off **usage credits** under Settings, Usage, so that nothing can cost extra.
3. On this page, click **Code**, then **Download ZIP**, and extract the file.
4. Open the extracted folder that contains `install.ps1`. Click the address bar of the Explorer, type `powershell` and press
   Enter. Then run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1
   ```

5. Start **fastcursor** from the Start menu. It has only a tray icon. Say "Hey Jarvis, open notepad", or tap Ctrl+Shift+Space
   and type `open notepad`. "Hey Jarvis, help" shows what else works.

If the installer reports a **PROBLEM**, [HOME.md](HOME.md) explains it.

**Read this first**

- It moves your mouse and presses keys. `stop` ends a command, and moving the mouse pauses it. It can make mistakes, and there
  is no guarantee.
- The microphone is on while it runs. Speech is recognised on the PC and is not sent anywhere as sound. "Hey Jarvis, stop
  listening" turns it off.
- **Pictures go to Anthropic.** When a command needs Claude, its text, a list of what is on the screen, and a picture of the
  window in front are sent. "Hey Jarvis, screenshots off" sends pictures only when they are needed. Built-in commands and
  saved routes send nothing.
- Everybody uses their own Claude Code login and their own plan limit. This project contains no key and no login. Without
  Claude, built-in commands, saved routes, voice and numbers still work. Anthropic
  [does not permit developers to offer claude.ai login in their apps](https://code.claude.com/docs/en/legal-and-compliance).
  That page does not say how this applies to code that each person runs with their own login, so decide for yourself.
- Quit it before you play a game with an anti-cheat. See "Games" in [HOME.md](HOME.md).

To remove it, quit it in the tray, then delete the folder that the installer showed and the shortcut in `shell:programs`.

## More

- [HOME.md](HOME.md): all settings, commands and problems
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
