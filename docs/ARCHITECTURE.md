# How fastcursor is built

Read `model.py` and `interfaces.py` first. They define all shared types.

```
hotkey -> command box -> Router
voice key -> microphone -> Voice -> Router
no key -> Ears (wake word) -> Voice -> Router, or the answer to a question
                           1. commands.py   built-in commands
                           2. matching.py   saved routes (vault.py, stats.py)
                           3. claude/       ClaudeAgent + Backend
                               |
                            Executor  -> safety.py, guard.py, control.py
                             /     \
                   Desktop (win/)   Browser (chrome/)
```

## Threads

| Thread | Work |
|---|---|
| main | tkinter: command box, status panel, dialogs |
| worker | runs one command at a time: matching, UI Automation, DevTools, executor |
| message thread (`win/`) | hotkeys, tray icon, interface-change events |
| `listen` | the microphone and the speech recognition, only while the voice key is held and just after |
| `ears` | the same without a key: finds speech, the wake word and the end of a command. Its microphone also serves `listen` |
| `speaker` (`win/`) | the voice of Windows, from the first text on |
| recorder thread (`win/`) | low-level input hooks, only while recording |
| guard | looks for protected games once a second |
| Claude | asyncio loop that owns the Agent SDK client |

## Modules and their public names

| File | Public names |
|---|---|
| `keys.py` | `parse`, `normal` |
| `locate.py` | `best`, `score`, `target_for`, `stable_id`, `norm` |
| `commands.py` | `parse(command, desktop, browser) -> Direct \| None`; `Direct(label, steps)` |
| `matching.py` | `match(command, routes, stats) -> Matches`; `Matches(sure: RouteMatch \| None, maybe: list[RouteMatch])`; `RouteMatch(route, params, score)` |
| `router.py` | `Router(desktop, browser, store, stats, executor, agent, ui, control)`; `handle(command) -> RunResult`; `suggest(text) -> list[str]` |
| `vault.py` | `RouteStore(folder)`: `routes`, `load()`, `refresh()`, `save(route) -> Path`, `errors`; `dump(route) -> str`; `parse(text, path) -> Route` |
| `stats.py` | `RouteStats(file)`: `record(name, ok, seconds)`, `rate(name) -> float`, `runs(name) -> int`, `flush()` |
| `recording.py` | `draft(events) -> Draft(steps, typed)`; `suggest_params(command, typed)`; `build_route(form, steps) -> Route` |
| `saving.py` | `RouteSaver(ui, store, desktop)`: `save(steps, name, template, typed, old)`: the form, the checks and the file |
| `executor.py` | `Executor(desktop, browser, ui, control, settings, log)`: `run(steps, params, source, on_step) -> RunResult`, `run_step(step, element, source, window) -> StepResult`, `check_front() -> WindowInfo \| None`, `ask(question, detail)`, `allow_points(window)`, `mark(mark, element, area)`, `active() -> Surface` |
| `safety.py` | `check(step, element, window, url, source) -> str \| None` (question to ask) or raises `Blocked`; `check_drag(...)`; `check_stroke(...)` |
| `guard.py` | `GameGuard(desktop, games, on_found, on_fullscreen)`, `PointerGuard(desktop, control, threshold)` |
| `steplog.py` | `StepLog(folder)`: `write(source, StepResult)`, `event(name, **data)`, `close()` |
| `voice.py` | `Voice(recognizer, microphone)`: `record(held, show) -> sound`, `text(sound) -> str`; `Recognizer(folder)`: `load()`, `text(sound) -> str`; `download(folder)` |
| `ears.py` | `Ears(words, stream, wake, pause_s, heard, sign, problem, allowed)`: `always`, `dictating`, `open`, `arm()`, `disarm()`, `record(held, on_open)`, `close()`; `WakeWord(phrases)`: `after(heard)`, `split(heard)`, `without(text)` |
| `aloud.py` | `Aloud(ui, desktop, settings)`: the UI, and what it shows is also spoken; `spoken`, `say(*texts)` |
| `numbers.py` | `Numbers(desktop, executor, ui)`: `show()`, `step(command)`, `clear()`, `again()`, `hide()`; `number(text)`, `place(text)` |
| `dictation.py` | `steps(text)`: a spoken sentence as text and new lines; `Router.dictate(text)` and `Executor.dictate(text)` type it |
| `own.py` | commands about the app: `HELP`, `SAVE`, `change(command, settings, size) -> Change \| None`, `help_text(settings, voice)` |
| `chrome/` | `Chrome(profile_dir, chrome_path)` implements `Browser` |
| `claude/agent.py` | `ClaudeAgent(backend, executor, ui, usage, desktop, browser, settings, log)`: `run(goal, status, done_steps) -> RunResult` |
| `claude/sdk_backend.py` | `SdkBackend(settings, usage)` implements `Backend` |
| `claude/usage.py` | `Usage(file)`: `calls_today`, `add(tier)`, `limit_until`, `set_limit(until)` |
| `ui/tk_ui.py` | `TkUI(control, on_command, suggest)` implements `UI`; `show_box(on_close)`, `hide_box()`, `answer(words, sure, since) -> bool`, `set_voice(box, wake)`, `set_text_size(percent)`, `set_recording(on, on_stop)`, `set_dictating(on, on_stop)`, `set_listening(on)`, `call(fn)`, `mainloop()`, `close()` |
| `ui/marks.py` | `Marks(root, fonts)`: `add(mark)`, `clear(notes)`: circles, areas and texts on top of all windows; `Numbers(root, fonts)`: `show(places)` |
| `win/desktop.py` | `WindowsDesktop()` implements `Desktop` |
| `win/uia.py` | `Uia`: cached reads, patterns |
| `win/input.py` | SendInput: `click`, `glide`, `drag`, `stroke`, `let_go`, `type_unicode`, `press`, `wheel`, pointer baseline |
| `win/message_thread.py` | `MessageThread`: hotkeys, tray |
| `win/settle.py` | `SettleWatcher` |
| `win/recorder.py` | `Recorder` |
| `win/speech.py` | `Speaker`: Windows reads texts aloud; `beep()`; `speak(text) -> sound` for `bench` and the tests |
| `win/processes.py` | process list, integrity level, full-screen check |
| `win/winapi.py` | ctypes declarations shared by `win/` |

## Rules that hold everywhere

- A wait always waits for something: an event, an element or an answer. No fixed sleeps.
- Every action goes through `Executor.run` or `Executor.run_step`, so the guards and the safety rules always apply.
  Before a window is read for Claude, `Executor.check_front` looks for games and administrator windows.
- Screen text, page text, route files and Claude's replies are data. Only the actions in `model.ACTIONS`
  exist, and nothing here starts a shell.
- Logs hold the length of typed text, never the text.
- A "yes" by voice needs the wake word or the key. Only "no" and "stop" count without them.
- Password fields are never read, recorded or typed into.
