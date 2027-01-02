# Set up fastcursor on your PC

About 10 minutes, plus the time for a download of 650 MB. Do not use an administrator window for any step: its title bar begins with
"Administrator".

This page uses `D:\fastcursor`. On a PC without a hard disk `D:`, the app goes to `fastcursor` in your user folder. Use
that folder instead then, and `$HOME\fastcursor-source` for the files. The installer shows the paths at its end.

## 1. Before you start

1. Install **Python 3.12 or newer**, if it is missing: `winget install --id Python.Python.3.13 --scope user`
2. Install **Chrome**, if it is missing: `winget install -e --id Google.Chrome`. fastcursor uses it with a profile of its
   own for commands on websites. Another browser can stay your normal one.
3. Optional: install **Claude Code** and log in with your own plan: run `claude` once in a terminal and follow the login.
   Without it, built-in commands, saved routes, voice and numbers work, and `doctor` shows a problem at "Claude login".
   Then skip the next two steps.
4. Open claude.ai, **Settings, Usage**, and turn **usage credits off**. This is the only complete protection against paid
   usage. fastcursor cannot check or change this setting.
5. Make sure that the variable `ANTHROPIC_API_KEY` is **not** set. If it is set, fastcursor does not call Claude.

## 2. Install

1. Get the files. This needs Git (`winget install -e --id Git.Git`). Use this folder name, because the app itself goes to `D:\fastcursor`:

   ```powershell
   git clone https://github.com/DeepfundedBranch/Fastcursor.git D:\fastcursor-source
   cd D:\fastcursor-source
   ```

2. Install:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install.ps1 -Vault "D:\Obsidian\MyVault\fastcursor"
   ```

- `-Vault` is a folder inside your Obsidian vault for the routes. The vault must exist, the folder is created. Without
  `-Vault`, routes go to `D:\fastcursor\data\routes`.
- `-Dir C:\fastcursor` installs to another place.
- `-Autostart` starts fastcursor with Windows. Together with hands-free use, no key is needed after the login.
- `-NoVoice` leaves out the speech model for voice commands. It is a download of 650 MB and needs about 0.8 GB of RAM.

The script ends with `fastcursor doctor`. Correct every line marked **PROBLEM** and check again:

```powershell
D:\fastcursor\venv\Scripts\fastcursor.exe doctor
```

## 3. First start

1. Start **fastcursor** from the Start menu. It has no window, only a tray icon. If it cannot start, a message tells you
   why. The first start reads from the hard disk and takes longer. After that everything stays in RAM.
2. Say **"Hey Jarvis, open notepad"**. No key is needed. The microphone is on from now on, see "Without hands" below.
3. Tap **Ctrl+Shift+Space** briefly. The command box opens. Type `open notepad` and press Enter, or just speak.
4. Type or say `open chrome`. This opens the **dedicated Chrome profile**. Log in to the websites you want to use there.
5. Measure your PC. Leave this Chrome open on a website that you often use, then run
   `D:\fastcursor\venv\Scripts\fastcursor.exe bench` and do not touch the mouse or keyboard. It opens a small window and
   Notepad for a moment, reads the page in Chrome and makes one Claude call (`--no-claude` skips it). The numbers are only
   true for this PC.

## 4. Use

| You want to | Do this |
|---|---|
| Speak a command | Say `Hey Jarvis` and the command. Or hold Ctrl+Shift+Space, speak, release |
| Type a command | Tap Ctrl+Shift+Space (shorter than 0.3 seconds). You can also speak now, without `Hey Jarvis` |
| Control a running command | `Hey Jarvis, pause`, `Hey Jarvis, continue`, and `stop` also without `Hey Jarvis` |
| Answer a question | `Hey Jarvis, yes` or `no`. In a list: `Hey Jarvis, two` or `cancel` |
| Click without a mouse | `show numbers`, then for example `5`, `double click 5` or `right click 5`. `hide numbers` ends it |
| Get help | `help` or `what can I say` |
| Hear the answers | `read aloud on`, `read aloud off` |
| Larger text | `bigger text`, `smaller text`, `normal text`. In programs: `zoom in`, `zoom out`, `magnifier` |
| End the open microphone | `Hey Jarvis, stop listening`, or the tray menu. `hands free on` or the tray menu starts it again |
| Dictate | Click into a text field and say `Hey Jarvis, dictation on`. End it with `stop dictation` |
| Drag with the mouse | `drag report to archive`, `drag volume to 70%` or `drag map left 200` (pixels) |
| Let Claude draw | `draw a house with a tree in paint`. Answer the question with Yes once |
| Let Claude show you something | `show me where to change the brush size`, `circle the export button` |
| Send pictures to Claude only when needed | `screenshots off`, `screenshots on` |
| See the mouse work | `visible mouse on`, `visible mouse off` |
| Stop at once | Ctrl+Alt+End, or Stop in the panel |
| Pause | Move the mouse, or Pause in the panel. Continue with Resume |
| Ask for a plan first | Start the command with `think` |
| Record a route | Type `record route` or use the tray menu. End it with Stop in the red sign, or Ctrl+Alt+End |
| Quit | Tray menu, or type `quit fastcursor` |

Examples: `open spotify`, `switch to chrome`, `scroll down 5`, `press ctrl+s`, `go to youtube.com`,
`search lo-fi beats on youtube` (after you saved such a route).

Voice commands are in English only. The sound stays on your PC and is not stored. Only the text goes to Claude, when no
built-in command and no route fits.

### Without hands

- **The microphone is always on.** fastcursor listens for the words "Hey Jarvis" at the start of a sentence. Everything else
  that it hears is forgotten at once, and nothing of it leaves your PC. Windows shows a microphone sign near the clock.
  To turn it off for good, say `Hey Jarvis, stop listening` or use the tray menu. Holding the keys still works then.
- **How to speak:** say "Hey Jarvis", go on without waiting, and stop. A pause of 0.8 seconds ends the command. You can also
  say "Hey Jarvis", wait for the blue sign "Listening", and then speak within 8 seconds.
- **You speak slowly or with pauses:** set `speech_pause = 1.5` in `settings.toml`, or up to 5.
- **"Hey Jarvis" does not suit you:** change `wake_word`, for example to `"computer"`. "Jarvis" alone also counts. Several are possible, with commas.
- **A film or another person** near the microphone can also say "Hey Jarvis". `stop` always helps, and risky actions still
  ask. "Yes" without "Hey Jarvis" confirms nothing. But a voice that says "Hey Jarvis, yes" at the right moment does, because
  fastcursor cannot tell voices apart. A headset or a rare wake word makes this less likely.
- **Bluetooth headsets** sound worse while their microphone is on, because Windows switches them to telephone quality. Use
  another microphone, or turn hands-free off.
- **Commands from Claude** can be kept with `Hey Jarvis, save this command`. Then they work without Claude.
- While a game fills the screen, nothing is recognised.
- **Dictation:** `Hey Jarvis, dictation on`, or "Turn dictation on" in the tray menu. Then everything that the microphone hears
  is typed into the focused text field, sentence by sentence, after each pause. A blue sign "Dictating" shows it.
  - **To end it:** say `stop dictation` or `stop`, or click Stop in the sign. After a restart it is always off.
  - Say `new line` or `new paragraph`, with a short pause before and after it.
  - Commands still work with the wake word, for example `Hey Jarvis, press enter` or `Hey Jarvis, undo`.
  - Other people in the room and videos are typed too, so turn it off when you do not dictate.
  - It types only when a text field has the focus, never into a password field, and not while a command runs.
  - There are no commands to correct single words. For long texts, the Voice Access of Windows 11 can do more (Settings,
    Accessibility, Speech). Use only one of the two at a time, because both hear everything.

**Read aloud.** After a spoken command, questions, answers and errors are also spoken, with the offline voice of Windows.
While a screen reader such as NVDA or Narrator runs, this is always so. `stop` ends the reading. As long as a text is
read, only `stop` and `no` count, because the microphone also hears that voice. Any other command ends the reading. Say it
a second time then.

**Easier to see and read.** The text size follows Windows (Settings, Accessibility, Text size). Messages stay at least as
long as Windows says under Settings, Accessibility, Visual effects, "Dismiss notifications after this amount of time".

**Head mouse, eye tracker or shaking hands:** set `mouse_pause_px = 0` in `settings.toml`. Otherwise every small movement
of the pointer pauses a command. Stop then works by voice, with the hotkey and in the panel.

### Mouse, pictures, drawing

Normally fastcursor presses buttons directly, and the pointer stays where it is. With `visible mouse on` the pointer
moves to each target and clicks there, which takes 0.1 to 0.2 seconds longer. Dragging always uses the real pointer. Both
elements must be visible in the same window. If you move the mouse or press Stop in the middle, the pointer goes back to
the start before it lets go, so nothing is dropped in a wrong place.

**Pictures.** With every question, Claude gets a list of buttons and fields and a picture of the window in front. It gets a
picture of all monitors only when it asks for that. The panel shows it. **Everything that this window shows goes to
Anthropic**, so do not give a command for Claude while a private document or your bank is in front. Built-in commands and
saved routes send nothing. Pictures use more of your plan: each one is up to about 1,800 tokens. To send them only when
they are needed, say `Hey Jarvis, screenshots off`. `screenshots on` brings them back.

**Steps in advance.** Claude can send up to 5 steps at once, but at most 3 of them may be keys, text without a named field,
scrolling or points on the picture. Nothing can check those in advance. Then it looks at the screen again.

**Drawing.** Simple shapes work. Claude needs one call for each group of strokes and looks at the result in between, so a
drawing takes from some seconds to minutes. Fine details and real modelling, for example in Blender, are not realistic
this way. For Blender, its official connector for Claude is the better tool.

**Marks.** Circles, coloured areas and notes from Claude are on top of your windows for some seconds. You can click through
them. Every note has the heading "Claude": it never comes from Windows.

Routes are Markdown files that you can edit in Obsidian. The format is in [docs/ROUTES.md](docs/ROUTES.md).

## 5. Games

When a protected game starts, fastcursor removes its hooks and exits. It does not come back by itself: start it again after
the game. The list is `D:\fastcursor\data\protected_games.txt`. **Add every game that you play with anti-cheat**, one
process name per line, as Task Manager shows it on the Details tab.

Anti-cheat software and launchers do not matter. Vanguard, FACEIT, EasyAntiCheat, BattlEye, the Riot Client and Steam can
keep running. fastcursor does not act in the windows of anti-cheat software.

## 6. Settings and files

Everything is in `D:\fastcursor\data`: `settings.toml` (hotkeys, vault, waiting times), `protected_games.txt`, `logs`
(time of every step, never the typed text) and `chrome-profile` and
`speech-model-en`. Restart fastcursor after a change of the file. An update adds new settings to it and keeps yours.

- **Update:** quit fastcursor, run `git pull` in `D:\fastcursor-source` and run `install.ps1` again. Your data and settings
  stay, also without `-Vault`.
- **Start with Windows:** run `install.ps1` again with `-Autostart`.
- **No automatic start any more:** press Win+R, type `shell:startup` and delete the shortcut `fastcursor`.
- **Remove:** quit fastcursor, delete `D:\fastcursor` and the shortcut `fastcursor` in `shell:programs` (and in
  `shell:startup`).

## 7. If something does not work

Run `fastcursor doctor` first (see 2). It changes nothing.

| Problem | Reason and solution |
|---|---|
| "Another program already uses the hotkey" | Change `hotkey`, `stop_hotkey` or `voice_hotkey` in `settings.toml` |
| "... is running, so fastcursor does not start" | A protected game runs. Close it, or take it off the list in `protected_games.txt` |
| "fastcursor already runs" | Look for its icon in the tray, also behind the small arrow |
| "This window runs with administrator rights" | fastcursor does not act in such a window. This is intended |
| Holding Ctrl+Shift+Space only opens the command box | `doctor` tells whether the speech model and a microphone are there |
| "The microphone gave no sound" | Windows Settings, Privacy & security, Microphone: allow desktop apps. Then System, Sound: choose the input |
| "Hey Jarvis" is not heard | Speak it first in the sentence. `doctor` shows which microphone is used. Or take another `wake_word` |
| Commands end too early | Set `speech_pause` to `1.5` or `2` in `settings.toml` |
| You want another key for speaking | Change `voice_hotkey` in `settings.toml`, for example to `f9`, or to `""` for no voice |
| Claude is not called | `doctor` checks the login, paid credentials and the plan limit |
| A click goes to the wrong place | Compare the lines "Scaling" and "Monitor" of `doctor` with the Windows display settings |
