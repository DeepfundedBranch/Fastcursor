"""Settings and folders. Everything is read once at startup and then stays in RAM."""

from __future__ import annotations

import json
import os
import re
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import keys
from .errors import FastcursorError

GAMES_FILE = "protected_games.txt"
SETTINGS_FILE = "settings.toml"

DEFAULT_GAMES = """\
# Protected games. One process name per line, as Task Manager shows it on the Details tab.
# When one of these starts, fastcursor removes its hooks and exits. Start it again yourself afterwards.
# Lines that start with # are ignored.

# Counter-Strike
cs2.exe
csgo.exe

# Riot games
league of legends.exe
leagueclient.exe
leagueclientux.exe
leagueclientuxrender.exe
valorant.exe
valorant-win64-shipping.exe

# Other games with an anti-cheat
fortniteclient-win64-shipping.exe
r5apex.exe
r5apex_dx12.exe
rustclient.exe
tslgame.exe
escapefromtarkov.exe
rainbowsix.exe
destiny2.exe
dayz_x64.exe
overwatch.exe
cod.exe
gta5.exe
gta5_enhanced.exe

# Launchers and anti-cheat software do not count, because they can run all day. Only the game itself ends fastcursor.
# So these are not in the list: vgc, vgtray, riotclientservices, faceit, easyanticheat, beservice, steam
"""

# These were in the list of older versions, and kept fastcursor closed without any game.
_NO_GAMES = frozenset(
    "faceit.exe,faceitclient.exe,faceit_ac.exe,riotclientservices.exe,riotclientux.exe,riot client.exe,"
    "easyanticheat.exe,easyanticheat_eos.exe,beservice.exe".split(",")
)
_OLD_NOTES = frozenset(
    """\
# FACEIT
# Games with their own anti-cheat start one of these
# Not listed on purpose, because they run all day and would keep fastcursor closed:
# steam.exe
# vgtray.exe
# vgc.exe
# faceitservice.exe""".splitlines()
)
_NEW_GAMES = DEFAULT_GAMES[DEFAULT_GAMES.index("# Other games") :]  # its last lines show that a file is up to date
# fastcursor may run next to these, but never acts in their windows.
ANTI_CHEATS = frozenset(
    "vgc.exe vgtray.exe faceitclient.exe faceit_ac.exe faceitservice.exe easyanticheat.exe easyanticheat_eos.exe "
    "beservice.exe".split()
)

DEFAULT_SETTINGS = """\
# fastcursor settings. Restart fastcursor after a change.

# Folder inside your Obsidian vault that holds the route files. Empty means the "routes" folder next to this file.
vault_dir = ""

# Hotkeys. Use ctrl, alt, shift, win and one key, joined with +.
hotkey = "ctrl+shift+space"
stop_hotkey = "ctrl+alt+end"

# Hold these keys while you speak a command. When this is the same as hotkey, a tap opens the command box.
# Empty means no voice commands.
voice_hotkey = "ctrl+shift+space"

# true: speak without any key. Say the wake word first: "Hey Jarvis, open notepad". The sound stays on this computer,
# and words without the wake word are forgotten at once. The microphone is on all the time. false: only with the keys.
hands_free = true

# One or more phrases for this, separated by commas. Choose something that you rarely say.
wake_word = "Hey Jarvis, Jarvis"

# A pause of this many seconds ends a command without keys. Take 1.5 or 2 if you speak slowly.
speech_pause = 0.8

# Read questions, answers and errors aloud. "auto": after a spoken command, and always while a screen reader runs.
# "on": always. "off": never.
read_aloud = "auto"

# Size of the text in fastcursor's own windows, in percent, from 100 to 225. 0: the same as in Windows
# (Settings, Accessibility, Text size).
text_size = 0

# true: Claude gets a picture of the window in front with every question to it. It makes fewer mistakes, but everything
# that this window shows goes to Anthropic, and each command uses more of your plan. false: only when it needs one.
always_look = true

# Full path of claude.exe. Empty means: search PATH, then use the copy inside the Agent SDK.
claude_path = ""

# Full path of chrome.exe. Empty means: find the installed Chrome.
chrome_path = ""

# Wait after each action: quiet time and limit, in milliseconds.
quiet_ms = 50
settle_limit_ms = 2000

# Pause when the mouse moves this many pixels during a command. 0: never pause, for a head mouse or eye tracker.
mouse_pause_px = 12

# true: the mouse pointer moves visibly to every target and clicks there. Slower, but you see what happens.
visible_mouse = false
"""

# Files from the time when F9 was the key for voice commands.
_OLD_VOICE = """\
# Hold this key while you speak a command. Empty means no voice commands.
voice_hotkey = "f9"
"""
_NEW_VOICE = DEFAULT_SETTINGS[DEFAULT_SETTINGS.index("# Hold these keys") :].partition("\n\n")[0] + "\n"
# And from the time when "computer" was the wake word. The comment makes sure that this happens only once.
_OLD_WAKE = """\
# One or more words for this, separated by commas. Choose something that you rarely say: "hey claude, jarvis".
wake_word = "computer"
"""
_NEW_WAKE = DEFAULT_SETTINGS[DEFAULT_SETTINGS.index("# One or more phrases") :].partition("\n\n")[0] + "\n"
_REPLACED = {_OLD_VOICE: _NEW_VOICE, _OLD_WAKE: _NEW_WAKE, '"computer, open notepad"': '"Hey Jarvis, open notepad"'}


@dataclass(slots=True)
class Settings:
    data_dir: Path
    vault_dir: str = ""
    hotkey: str = "ctrl+shift+space"
    stop_hotkey: str = "ctrl+alt+end"
    voice_hotkey: str = "ctrl+shift+space"
    hands_free: bool = True
    wake_word: str = "Hey Jarvis, Jarvis"
    speech_pause: float = 0.8
    read_aloud: str = "auto"
    text_size: int = 0
    always_look: bool = True
    claude_path: str = ""
    chrome_path: str = ""
    quiet_ms: int = 50
    settle_limit_ms: int = 2000
    mouse_pause_px: int = 12
    visible_mouse: bool = False
    games: frozenset[str] = field(default_factory=frozenset)

    def change(self, name: str, value: bool | int | str) -> None:
        """Change one setting now and in the file. The rest of the file, with all comments, stays as it is."""
        setattr(self, name, value)
        path = self.data_dir / SETTINGS_FILE
        text, line = path.read_text(encoding="utf-8-sig"), f"{name} = {json.dumps(value)}"
        text, found = re.subn(rf"(?m)^[ \t]*{name}[ \t]*=[^\r\n]*", lambda _: line, text, count=1)
        path.write_text(text if found else f"{line}\n{text}", encoding="utf-8")

    @property
    def one_hotkey(self) -> bool:
        """The same shortcut opens the command box and starts to listen."""
        return bool(self.voice_hotkey) and keys.normal(self.voice_hotkey) == keys.normal(self.hotkey)

    @property
    def routes_dir(self) -> Path:
        return Path(self.vault_dir).expanduser() if self.vault_dir else self.data_dir / "routes"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def chrome_profile(self) -> Path:
        return self.data_dir / "chrome-profile"

    @property
    def speech_model(self) -> Path:
        return self.data_dir / "speech-model-en"

    @property
    def stats_file(self) -> Path:
        return self.data_dir / "stats.json"

    @property
    def usage_file(self) -> Path:
        return self.data_dir / "usage.json"


def default_data_dir() -> Path:
    """FASTCURSOR_DATA, else "data" next to the virtual environment, so it stays on the install drive."""
    if env := os.environ.get("FASTCURSOR_DATA"):
        return Path(env)
    return Path(sys.prefix).parent / "data"


def parse_games(text: str) -> frozenset[str]:
    lines = (line.split("#")[0].strip().casefold() for line in text.splitlines())
    return frozenset(line for line in lines if line)


def _without_launchers(text: str) -> str:
    """The list of an older version loses the launchers and the anti-cheat software, once. Own lines stay."""
    note = _NEW_GAMES.partition("\n\n")[2]
    if note in text or not parse_games(text) & _NO_GAMES:
        return text
    kept = [line for line in text.splitlines() if line not in _OLD_NOTES and not parse_games(line) & _NO_GAMES]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()
    text = text.replace("# Protected games and launchers.", "# Protected games.")
    text = text.replace("# League of Legends and other Riot games", "# Riot games")
    return f"{text}\n\n{_NEW_GAMES}"


def _with_new_settings(text: str) -> str:
    """The file of an older version gets the settings that came later, each with its explanation."""
    for old, new in _REPLACED.items():
        text = text.replace(old, new)
    for part in DEFAULT_SETTINGS.split("\n\n"):
        names = re.findall(r"(?m)^(\w+) =", part)
        if names and not any(re.search(rf"(?m)^[ \t#]*{name}[ \t]*=", text) for name in names):
            text = f"{text.rstrip()}\n\n{part.strip()}\n"
    return text


def load(data_dir: Path | None = None) -> Settings:
    """Read the settings. Creates the folder and the two editable files on first use."""
    data_dir = Path(data_dir or default_data_dir())
    data_dir.mkdir(parents=True, exist_ok=True)
    for name, text in ((SETTINGS_FILE, DEFAULT_SETTINGS), (GAMES_FILE, DEFAULT_GAMES)):
        if not (data_dir / name).exists():
            (data_dir / name).write_text(text, encoding="utf-8")

    path = data_dir / SETTINGS_FILE
    text = path.read_text(encoding="utf-8-sig")
    new = _with_new_settings(text)
    try:
        raw = tomllib.loads(text)  # the text of the user first, so that a message names the right line
        raw = tomllib.loads(new)
    except tomllib.TOMLDecodeError as e:
        raise FastcursorError(f"{path} is not valid: {e}") from e
    settings = Settings(data_dir=data_dir)
    allowed = {f.name: f for f in fields(Settings) if f.name not in ("data_dir", "games")}
    for key, value in raw.items():
        if key not in allowed:
            raise FastcursorError(f"{path}: unknown setting {key!r}")
        kind = type(getattr(settings, key))
        if type(value) is int and kind is float:
            value = float(value)
        if type(value) is not kind:
            raise FastcursorError(f"{path}: {key} must be a {kind.__name__}")
        setattr(settings, key, value)
    for key in ("hotkey", "stop_hotkey", "voice_hotkey"):
        try:
            if getattr(settings, key) or key != "voice_hotkey":
                keys.parse(getattr(settings, key))
        except ValueError as e:
            raise FastcursorError(f"{path}: {key}: {e}") from None
    if settings.hands_free and not re.search(r"\w", settings.wake_word):
        raise FastcursorError(f"{path}: wake_word: without a key, every command needs a word in front of it")
    if not 0.3 <= settings.speech_pause <= 5:
        raise FastcursorError(f"{path}: speech_pause must be from 0.3 to 5 seconds")
    if settings.read_aloud not in ("auto", "on", "off"):
        raise FastcursorError(f'{path}: read_aloud must be "auto", "on" or "off"')
    if settings.text_size and not 100 <= settings.text_size <= 225:
        raise FastcursorError(f"{path}: text_size must be 0, or from 100 to 225")
    if new != text:
        path.write_text(new, encoding="utf-8")
    path = data_dir / GAMES_FILE
    text = path.read_text(encoding="utf-8-sig")
    if (new := _without_launchers(text)) != text:
        path.write_text(new, encoding="utf-8")
    settings.games = parse_games(new)
    return settings
