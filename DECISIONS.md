# Decisions and assumptions

Written while building, without asking. Each one can be changed.

## Language and libraries

- **Python 3.12+** (developed and tested on 3.13). The slow parts are other processes: UI Automation calls, Chrome,
  the Claude service and the 50 ms quiet time. Python itself adds a few milliseconds per step.
- Few dependencies: `comtypes` (UI Automation), `websockets` (DevTools), `rapidfuzz`, `pyyaml`, `pillow`
  (screenshots) and `claude-agent-sdk`. Hotkeys, tray, input and hooks use `ctypes`. The interface uses `tkinter`.

## Claude

- **Plan usage.** The help article "Use the Claude Agent SDK with your Claude plan" says that Agent SDK and
  `claude -p` usage with a plan login draws from the plan limits. An API key means API billing. So fastcursor refuses
  to call Claude when `ANTHROPIC_API_KEY` or another paid credential is set, and `doctor` checks this.
- **Personal use.** Anthropic does not allow developers to offer claude.ai login in products for others. This app is
  only for its owner with the owner's own login. Do not distribute it with this login method.
- **Thinking cannot be turned off** on Haiku 5.5, Sonnet 5.6 or Opus 5.6 (Claude Code model documentation).
  fastcursor uses the lowest effort level instead.
- **Claude gets no tools at all in the SDK.** It answers with 1 to 5 short lines such as `click 12`, and the app parses
  them into its own click, type, scroll and key actions. This is stricter than an allow list, because no shell or file
  tool exists in that session, and it saves one model call per batch, because no tool result has to be sent back.
- **Three more verbs**: open an app, go to a web address, switch window. They are the app's own built-in actions and are
  much faster than letting Claude click through the Start menu. The same safety rules apply.
- **Fresh conversation per command.** One started session always waits in the background. After a command it is
  replaced, so old screens do not fill the context.
- **Effort is low for all three models.** The Python SDK has no public way to change it in a running session.
- **Calls stop at 99 %** of the 5-hour or 7-day limit when usage credits are not known to be off, and at once when a reply
  says that credits are in use.
- **Screenshots:** Claude can ask for one when the list is not enough, and may then click a point on it. If the app does not
  know what is at that point, it asks you first.
- **One undocumented switch** (`CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO`) saves about 350 tokens per conversation. If it
  disappears, requests only get longer.
- **Paid usage** can only be excluded completely in the account: turn usage credits off at claude.ai, Settings, Usage.
  The app also stops calling Claude when the service reports the limit or paid overage.

## Windows

- **Settling** uses accessibility events (`SetWinEventHook`, out of context), only while a command runs. This is not an
  input hook and puts no code into other programs. The low-level input hooks exist only while recording.
- **Pause when the mouse moves** compares the pointer position every 15 ms while a command runs. No hook is used.
- **Finding a target** repeats until the target appears, with the same 2 s limit. New pages, new windows and `wait_for`
  steps have a limit of 10 to 15 s, because they wait for an event that can really take that long.
- **Game detection** reads the process list once a second and before each action. It uses names only and never opens a
  handle to a process, so it does not touch protected programs.
- **Not in the default game list:** `steam.exe`, `vgc.exe`, `vgtray.exe` and `faceitservice.exe`. They can run all day,
  and then fastcursor could never start. Remove the `#` to protect them too.
- An unknown full-screen Direct3D program also blocks every action.
- **Hotkeys:** Ctrl+Shift+Space opens the command box and Ctrl+Alt+End stops. Ctrl+Alt with a letter was avoided,
  because AltGr types letters on many keyboard layouts.
- Automatic start with Windows is off by default (`install.ps1 -Autostart`). After a game, start fastcursor yourself.

## Chrome

- Chrome 136 and later refuses remote debugging on the normal profile, so a dedicated profile is required. You must log
  in to websites once in that profile.
- DevTools listens on a random port on 127.0.0.1. Other programs of the same user could connect to it while this Chrome
  is open. Use this profile only for what fastcursor should reach.

## Routes

- One Markdown file per route. The success statistics are in `data/stats.json`, not in the vault, so that running a
  route does not change your notes or trigger a sync.
- Typed characters are never recorded. The recorder reads the text of the field before and after typing instead, and
  skips password fields completely.
- A saved route gets the same safety questions as Claude. A route file cannot turn them off.

## Matching and safety

- A fuzzy match runs directly only when every important word is there, nothing is left over, all values are filled and it
  leads the next route by 8 points. Otherwise the app asks.
- A typo is one letter too many, one too few, or two swapped, in a word of four or more letters, never the first letter.
  Any other difference counts as another word: "Marcin" is not "Martin", and "2025-11" is not "2025-12". Names on the
  screen that are one word, or contain a name such as "@Martin", must match exactly. "Unmute" is never "Mute".
- Known risk: a route with a fixed name, such as "message marina {text}", also runs for "message martina hi", because
  that looks like a typo. Use {name} instead of a fixed name. The question before sending still comes.
- Built-in commands come before routes, as specified. A route with the same words as a built-in command never runs.
- The safety questions depend on button words in English, Polish, German, French and Spanish, and on lists of programs and
  websites in `safety.py`. In other languages some questions will be missing.
- Extra questions: "Don't save", "Shut down", "Run anyway", Enter in chat and mail programs, and command lines. Claude may
  not type into a command line at all.
- After a question or a pause, the window and the target are checked again. If the screen changed, the step fails.
- Claude needs your Yes before it opens a website that you did not name, except for well-known search sites. A page
  could otherwise talk it into an address that carries your data. It can still type into the page that is open.
- Look-alike letters from other alphabets, such as a Cyrillic "е" in "Delete", are not recognised.
- After Yes or Resume, the mouse pauses the command again once it has been still for 0.3 s, or after 1.5 s.
- Logs hold the length of typed text, never the text. Files older than 30 days are deleted.

## Interface

- In questions, No is preselected, and keys and clicks in the first 300 ms are ignored, because you may still be typing.
- While a command runs, the hotkey only shows a message. The box would take the focus from the program in use.
- The panel is always on top at the bottom right. A click target below it is refused, never clicked by accident.
- The form that saves a route can stay open while you give the next command. Stop does not close it.
- fastcursor's own hotkeys are left out of recordings. Drags are recorded as clicks.

## Tests

- The Windows workflow runs only when a commit message contains `[windows]`, to save minutes.
- The GitHub runner is Windows Server 2025 with one 1024x768 monitor, an administrator account and the classic Notepad.
  It is not Windows 11, and it has no second monitor.

## Later, not now

- **Chained commands across apps**, for example "open YouTube, open Discord, right-click on a person, mute them". The core
  comes first. It already leaves room for this: every step names its own app and window, so one route can go through
  several programs, and a command with several parts goes to Claude as a whole instead of being cut at the first part.
