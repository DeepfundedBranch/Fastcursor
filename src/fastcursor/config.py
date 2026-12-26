"""Settings and folders. Everything is read once at startup and then stays in RAM."""

from __future__ import annotations

import os
import sys
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

from . import keys
from .errors import FastcursorError

GAMES_FILE = "protected_games.txt"
SETTINGS_FILE = "settings.toml"

DEFAULT_GAMES = """\
# Protected games and launchers. One process name per line, as Task Manager shows it on the Details tab.
# When one of these starts, fastcursor removes its hooks and exits. Start it again yourself afterwards.
# Lines that start with # are ignored.

# Counter-Strike
cs2.exe
csgo.exe

# FACEIT
faceit.exe
faceitclient.exe
faceit_ac.exe

# League of Legends and other Riot games
league of legends.exe
leagueclient.exe
leagueclientux.exe
leagueclientuxrender.exe
riotclientservices.exe
riotclientux.exe
riot client.exe
valorant.exe
valorant-win64-shipping.exe

# Games with their own anti-cheat start one of these
easyanticheat.exe
easyanticheat_eos.exe
beservice.exe

# Not listed on purpose, because they run all day and would keep fastcursor closed:
# steam.exe
# vgtray.exe
# vgc.exe
# faceitservice.exe
"""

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

# Full path of claude.exe. Empty means: search PATH, then use the copy inside the Agent SDK.
claude_path = ""

# Full path of chrome.exe. Empty means: find the installed Chrome.
chrome_path = ""

# Wait after each action: quiet time and limit, in milliseconds.
quiet_ms = 50
settle_limit_ms = 2000

# Pause when the mouse moves this many pixels during a command.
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


@dataclass(slots=True)
class Settings:
    data_dir: Path
    vault_dir: str = ""
    hotkey: str = "ctrl+shift+space"
    stop_hotkey: str = "ctrl+alt+end"
    voice_hotkey: str = "ctrl+shift+space"
    claude_path: str = ""
    chrome_path: str = ""
    quiet_ms: int = 50
    settle_limit_ms: int = 2000
    mouse_pause_px: int = 12
    visible_mouse: bool = False
    games: frozenset[str] = field(default_factory=frozenset)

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


def load(data_dir: Path | None = None) -> Settings:
    """Read the settings. Creates the folder and the two editable files on first use."""
    data_dir = Path(data_dir or default_data_dir())
    data_dir.mkdir(parents=True, exist_ok=True)
    for name, text in ((SETTINGS_FILE, DEFAULT_SETTINGS), (GAMES_FILE, DEFAULT_GAMES)):
        if not (data_dir / name).exists():
            (data_dir / name).write_text(text, encoding="utf-8")

    path = data_dir / SETTINGS_FILE
    text = path.read_text(encoding="utf-8-sig")
    if _OLD_VOICE in text:
        text = text.replace(_OLD_VOICE, _NEW_VOICE)
        path.write_text(text, encoding="utf-8")
    try:
        raw = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise FastcursorError(f"{path} is not valid: {e}") from e
    settings = Settings(data_dir=data_dir)
    allowed = {f.name: f for f in fields(Settings) if f.name not in ("data_dir", "games")}
    for key, value in raw.items():
        if key not in allowed:
            raise FastcursorError(f"{path}: unknown setting {key!r}")
        if type(value) is not type(getattr(settings, key)):
            raise FastcursorError(f"{path}: {key} must be a {type(getattr(settings, key)).__name__}")
        setattr(settings, key, value)
    for key in ("hotkey", "stop_hotkey", "voice_hotkey"):
        try:
            if getattr(settings, key) or key != "voice_hotkey":
                keys.parse(getattr(settings, key))
        except ValueError as e:
            raise FastcursorError(f"{path}: {key}: {e}") from None
    settings.games = parse_games((data_dir / GAMES_FILE).read_text(encoding="utf-8-sig"))
    return settings
