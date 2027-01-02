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
- **Every user has their own login, and Claude is optional.** Anthropic does not permit developers to offer claude.ai login
  in their apps. Its pages do not say how this applies to public code that each person runs with their own Claude Code
  login. So the app contains no login and no key, never passes one on, and works without Claude. The README says this.
- **Thinking cannot be turned off** on Haiku 5.5, Sonnet 5.6 or Opus 5.6 (Claude Code model documentation).
  fastcursor uses the lowest effort level instead.
- **Claude gets no tools at all in the SDK.** It answers with a few short lines such as `click 12` (at most 5 actions, or
  20 in a drawing), and the app parses them into its own click, type, scroll, key and draw actions. This is stricter than an allow list, because no shell or file
  tool exists in that session, and it saves one model call per batch, because no tool result has to be sent back.
- **Three more verbs**: open an app, go to a web address, switch window. They are the app's own built-in actions and are
  much faster than letting Claude click through the Start menu. The same safety rules apply.
- **Fresh conversation per command.** One started session always waits in the background. After a command it is
  replaced, so old screens do not fill the context.
- **Effort is low for all three models.** The Python SDK has no public way to change it in a running session.
- **Calls stop at 99 %** of the 5-hour or 7-day limit when usage credits are not known to be off, and at once when a reply
  says that credits are in use.
- **A screenshot of the window in front goes with every question.** You asked for this, for accuracy. The list of elements
  still goes with it, because a click on a known element is safer than one at a point. The price is privacy and plan usage:
  a picture of 1568 pixels costs up to about 1,800 tokens. `always_look = false` sends one only when Claude asks
  (`look`), when a program tells nothing about its elements, after a step that failed, and for a plan. A picture of
  every monitor comes only when Claude asks for that (`look screen`). The panel says each time that a picture is sent.
- **At most 3 predicted steps.** Of the 5 lines in an answer, at most 3 may be keys, text into the focus, scrolling or
  points. An element is looked up again right before a click, but a key goes wherever the focus is. Three are enough for
  the common case: a shortcut, a text, Enter. A drawing may still have 20 lines, because it changes only the canvas.
- **`look` waits up to 1.5 s for a change**, because Claude asks for it mostly when a program is still busy. The same
  picture again would cost a whole call. A blinking cursor does not count as a change.
- **Size:** 1568 pixels on the longer side for the fastest model, because a smaller picture is quicker. The two larger
  models come when the first one has failed, and get 2576 pixels, the most that Anthropic's documentation names. More
  pixels cost more of the plan and more time.
- **fastcursor's own windows are not in these pictures.** They cover other things, and they show Claude its own work. You
  still see them. A picture of the page in the dedicated Chrome never had them.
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
- **Only games count, not anti-cheat software or launchers.** You asked for this: Vanguard, for example, runs from the
  start of Windows, and after closing it Valorant needs a restart of the PC. So Vanguard, FACEIT, EasyAntiCheat, BattlEye,
  the Riot Client and Steam may run next to fastcursor. An old list loses these names once, and your own lines stay.
- **Games still end fastcursor.** EasyAntiCheat and BattlEye used to stand for all games that use them. Now some common
  ones are in the list by name. Any other one has to be added by hand.
- **fastcursor hides nothing from anti-cheat software and does not touch it.** It never acts in the windows of such a
  program, also because closing one by mistake would cost a restart.
- An unknown full-screen Direct3D program also blocks every action, and ends a recording.
- **When fastcursor closes**, the process ends at once. It does not wait for calls that hang in another program, because a
  game may be starting.
- **After "open app"** the next step waits up to 10 s for its target, because programs such as Discord show a small window
  first. A program that has a window already gets 0.5 s to open a new one.
- **Firefox** describes a page only after the first question, which took 3 to 6.5 s in the cloud, once per Firefox
  window. fastcursor waits up to 8 s for it. Text is typed there, because Firefox changes a text that is set only later.
  It does not mark message boxes as dialogs, so they are recognised by their web role or type name. The type name depends
  on the language of Firefox: boxes that a website draws itself are only recognised where it is "dialog".
- **Text fields of Chromium programs** (Discord, Slack, Spotify) get real key input. They ignore a text that is set
  through UI Automation, and would send nothing.
- **Menus of classic, Windows Forms and Qt programs** get a real click. There, a click through UI Automation did not
  open the menu, or Windows could not read the dialog that it opened. Buttons of Windows Forms get a posted message.
- When a dialog does not tell which button Enter presses, the safety rules expect the button that confirms.
- The list of installed programs loads at startup, and once more when a command names an unknown program.
- **An element that Claude chose** must still have the same name, role and check mark right before the action. A label with
  a live counter counts as changed, and then Claude looks again.
- After a restart, fastcursor connects to its own Chrome again when that is still open.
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

## Voice

- **Speech recognition runs on the PC**, with NVIDIA Parakeet v2 on the processor. It is free, no sound leaves the PC, and
  it needs no key. A command of 2 seconds took about 0.15 s on a cloud computer with 4 processors. An online
  service would get the sound and usually needs a paid key.
- **English only.** The first model, v3, knows 25 languages and guesses one for each command. A short name such as
  "WizTree" could come back in Russian. v2 is trained on English and heard "open WizTree" correctly in every test. Its
  word list still has some Russian, Greek and accented letters, so fastcursor removes them from the choice. v2 often
  writes short texts with capitals: "type hello world" types "Hello World".
- Half a second of noise can sound like "okay" or "mm-hmm" to the model. Such words alone are no command.
- **One shortcut for speaking and typing.** Holding Ctrl+Shift+Space speaks. A press shorter than 0.3 s opens the command
  box, so the box opens when the keys come up and not when they go down. With two different shortcuts, or without voice
  commands, it opens at once.
- When Ctrl or Shift comes up before Space, the held Space would go on as text or press a button. So Space, Ctrl+Space and
  Shift+Space are hotkeys without a function while the shortcut is held. A command starts when all keys are up, at the
  latest after 1 s, because Ctrl or Shift opens the safe mode of some programs at their start.
- **Hold a key to speak.** This needs no wake word, and it stays the surest way in a loud room. No hook is needed: the
  hotkey tells when the key goes down, and then its state is read every 10 ms. For listening without a key, see the next
  part. With `hands_free = false` the microphone runs only while the key is down or after a tap.
- Recording goes on until the sound from the moment of the release has arrived, at most 0.5 s. Otherwise the last word
  would be cut.
- **While a command runs**, only "stop", "pause" and "continue" work by voice, and the answers to a question.
- The words are not written to the log.
- The model files have a fixed revision, and no Hugging Face login is read.
- "open youtube" and a few other names open the website, unless an app has this name.

## Use without hands

- **Listening without a key is on after the installation.** You asked for it to work by itself. It means an open
  microphone, so HOME.md says it first, `doctor` shows it, and one sentence or one click in the tray menu ends it.
- **The wake word is found by the same speech model**, not by a second one. This needs no more storage and allows any
  English word. Sound that is not louder than the room is not looked at. During longer talk without the wake word only the
  last 1.5 s are looked at, so a film costs little.
- **The wake word is "Hey Jarvis"**, as you chose. "Jarvis" alone also counts, because the short "hey" is easily lost.
  Spellings such as "Jervis" or "Jarwis" count too: the speech model writes names as it hears them.
- **It counts at the start of a sentence only.** "I have seen Jarvis" is no command.
- **Questions can be answered by voice.** This changes an earlier decision, because someone who cannot use a mouse or
  keyboard could not go on. "Yes" counts only with the wake word or the key, only as the whole sentence, only when it began
  after the question appeared, and not while the app reads aloud. "No", "cancel" and "stop" always count, because a wrong
  one does no harm.
- **Dictation is a mode that is off after every start**, so it is not in `settings.toml`. Otherwise everything that is said
  near the PC would be typed right after the login, into any window.
- **Dictated words are only text.** They can start no command, except with the wake word. Only "stop" and "stop dictation"
  count without it, because ending it does no harm. They go only into text fields, because letters are shortcuts in many
  programs and on many pages. "New line" presses Shift+Enter, because Enter alone sends a message in many programs.
- **What the app reads aloud can never be a command.** Its own microphone hears it, and a page could contain "Hey
  Jarvis, open ...". So meanwhile only "stop" and "no" count, and the wake word is taken out of every text before it is spoken.
  Any other command ends the reading, so it has to be said twice, but nobody has to wait for the end of a long answer.
- The voice belongs to Windows and works offline. It gets every text as plain text: with its markup, a web page could play
  sound files.
- **After a spoken command the form for saving a route does not open.** It would stand in front of the next command. "Save
  this command" opens it.
- **Numbers** use the same list of elements as Claude, with the same safety questions before a click. They go away as soon
  as the window moves, because a number at a wrong place is worse than none.
- Text size and reading time come from the accessibility settings of Windows. The size stops growing where the largest
  window would no longer fit on the monitor.
- "Done." is spoken only with a screen reader or `read_aloud = "on"`. The others see the panel.

## The real mouse

- **Direct first.** Pressing a button through UI Automation or DevTools is faster than the mouse and does not depend on
  what covers the button. So `visible_mouse` is off by default. When it is on, the pointer glides to the target in 80 to
  200 ms and clicks there. When something covers the target, the direct way is still used.
- **Dragging always uses the real mouse**, also on pages in Chrome. One way for all programs is easier to trust, and
  Chrome handles it like a drag by hand. It takes about 0.45 s: programs and browsers need to see the pointer move
  before they start a drag. The button goes up only after the program, and for Chrome also the page, has handled the
  movement. When it does not answer within 2 s, nothing is dropped and the step fails.
- **Stop, pause, a moved mouse or closing the app during a drag:** the pointer returns to the start, and only then the
  button goes up. After Resume the drag starts again.
- **Only within one window.** For a drag between two programs both must be visible, and the check of what lies under the
  pointer would have to trust a window that is not in front.
- **Safety:** what lies under the end of the drag decides about a question. The bin and a "Delete" or "Send" button ask.
- **Sliders:** the place for a level such as 70 % is calculated from the size of the slider, so it can be off by a few
  percent.
- **Recording does not learn a drag.** It keeps only the click at its start. A drag that was typed or spoken can be part
  of a route.

## Drawing and clicking on a picture

- **Why:** programs such as Paint or Blender tell Windows nothing about what is on their canvas. Claude then only has a
  picture. It can send up to 20 clicks, strokes and keys at once, and gets a new picture afterwards. `done` in the same
  answer does not count, because nobody has looked at the result yet.
- **One question per window and command** instead of one per click: "Allow Claude to draw and click in ...?". It comes
  before a stroke, before several clicks in one answer, and before the second single click. It covers only what
  fastcursor cannot recognise. A known button such as Delete or Send, a settings window and a command line keep their
  own rules.
- **Limits:** 40 calls instead of 15 after your Yes. The window must have the same place and size as on the picture,
  otherwise the rest of the answer is not run.
- **The stroke** uses the real mouse, at most 3000 pixels per second. The pointer waits at every step until the program
  has seen it, so a slow program does not cut the corners. When you stop or move the mouse, the button goes up where the
  pointer is. After Resume the stroke starts again.
- A stroke must not begin on a button or a list row. That would drag it, and dragging has its own checks.
- Drawings can be saved as a route. The points are percent of the window, so the window should have the same size.
- **No scripts for Blender or other programs.** That would be a shell for Claude, which the specification excludes.

## Marks on the screen

- `circle`, `highlight` and `note` press nothing, so they need no question. They are no steps of a route.
- The marks are two windows on top of all others that the mouse does not see: every click goes to the program below.
- Every text has the same frame and the heading "Claude". A page could try to make Claude show a false warning, and nobody
  should take that for a message from Windows. The text is at most 200 characters.
- **They go away** at the next action (a note without a place stays), at the next command, at Stop, when the window in
  front changes or moves, and after 9 seconds plus the time for reading. fastcursor does not notice when you scroll:
  a mark can then point at the wrong place until it goes away.

## Matching and safety

- A fuzzy match runs directly only when every important word is there, nothing is left over, all values are filled and it
  leads the next route by 8 points. Otherwise the app asks.
- A typo is one letter too many, one too few, or two swapped, in a word of four or more letters, never the first letter.
  Any other difference counts as another word: "Marcin" is not "Martin", and "2025-11" is not "2025-12". Names on the
  screen that are one word, or contain a name such as "@Martin", must match exactly. "Unmute" is never "Mute".
- Known risk: a route with a fixed name, such as "message marina {text}", also runs for "message martina hi", because
  that looks like a typo. Use {name} instead of a fixed name. The question before sending still comes.
- Built-in commands come before routes, as specified. A route with the same words as a built-in command would never run,
  so the form that saves a route refuses it.
- When a command shares important words with routes but fits none of them, the app shows up to three, best success first.
  "Ask Claude" is the last choice. This costs one key press now and then, and saves a Claude call when a route was meant.
- Typos are corrected in harmless first words only, such as "opne notepad", never in "press" or "click".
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
- The panel is always on top at the bottom right. When it covers the target of a real click, it moves to another corner.
  If that takes longer than 0.2 s, the click is refused, never sent to the panel.
- In the form that saves a route, typed text that is part of the command becomes a parameter. The first Save shows this
  proposal, the second one saves. Clearing the check mark puts your text back.
- The form that saves a route can stay open while you give the next command. Stop does not close it.
- fastcursor's own hotkeys are left out of recordings. Drags are recorded as clicks.

## Tests

- The Windows workflow runs only when a commit message contains `[windows]`, to save minutes.
- The GitHub runner is Windows Server 2025 with one 1024x768 monitor, an administrator account and the classic Notepad.
  It is not Windows 11, and it has no second monitor.

## Later, not now

- **More for use without hands:** corrections by voice in a dictation, a grid for places that are no button, and
  reading a selected text aloud without Claude.
- **Chained commands across apps**, for example "open YouTube, open Discord, right-click on a person, mute them". The core
  comes first. It already leaves room for this: every step names its own app and window, so one route can go through
  several programs, and a command with several parts goes to Claude as a whole instead of being cut at the first part.
