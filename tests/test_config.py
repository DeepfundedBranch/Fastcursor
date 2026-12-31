import pytest

from fastcursor import config
from fastcursor.errors import FastcursorError


def test_first_start_creates_editable_files_that_match_the_defaults(tmp_path):
    settings = config.load(tmp_path / "data")
    assert (tmp_path / "data" / config.SETTINGS_FILE).exists()
    plain = config.Settings(data_dir=settings.data_dir, games=settings.games)
    assert settings == plain
    assert {"cs2.exe", "valorant-win64-shipping.exe", "league of legends.exe", "r5apex.exe"} <= settings.games
    assert not settings.games & (config.ANTI_CHEATS | config._NO_GAMES | {"steam.exe"})


def test_user_settings_and_byte_order_mark(tmp_path):
    (tmp_path / config.SETTINGS_FILE).write_text("vault_dir = 'D:\\Vault\\routes'\nquiet_ms = 80\n", "utf-8-sig")
    (tmp_path / config.GAMES_FILE).write_text("# mine\nMyGame.exe  # note\n\n", "utf-8")
    settings = config.load(tmp_path)
    assert settings.vault_dir == "D:\\Vault\\routes" and settings.quiet_ms == 80
    assert settings.games == {"mygame.exe"}


OLD_GAMES = """\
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


def test_an_old_list_loses_the_launchers_and_the_anti_cheats_once(tmp_path):
    path = tmp_path / config.GAMES_FILE
    path.write_text(OLD_GAMES + "\n# mine\nMyGame.exe  # note\n", "utf-8")
    assert config.load(tmp_path).games == config.parse_games(config.DEFAULT_GAMES) | {"mygame.exe"}
    new = path.read_text("utf-8")
    assert "# mine\nMyGame.exe  # note\n" in new and "FACEIT\n" not in new and "\n\n\n" not in new
    assert "start one of these" not in new and new.startswith(config.DEFAULT_GAMES.partition("# Other games")[0])
    path.write_text(f"{new}riotclientservices.exe\n", "utf-8")
    assert "riotclientservices.exe" in config.load(tmp_path).games  # the user wants it


@pytest.mark.parametrize(
    "text, message",
    [
        ("quiet_ms = 'x'", "quiet_ms"),
        ("nope = 1", "nope"),
        ("a = ", "not valid"),
        ("hotkey = 'ctrl+foo'", "hotkey"),
        ("hotkey = ''", "hotkey"),
        ("voice_hotkey = 'f99'", "voice_hotkey"),
    ],
)
def test_mistakes_are_explained(tmp_path, text, message):
    (tmp_path / config.SETTINGS_FILE).write_text(text, "utf-8")
    with pytest.raises(FastcursorError, match=message):
        config.load(tmp_path)


def test_visible_mouse(tmp_path):
    assert config.load(tmp_path).visible_mouse is False
    (tmp_path / config.SETTINGS_FILE).write_text("visible_mouse = true", "utf-8")
    assert config.load(tmp_path).visible_mouse is True


def test_voice_can_be_turned_off(tmp_path):
    settings = config.load(tmp_path)
    assert settings.voice_hotkey == settings.hotkey == "ctrl+shift+space" and settings.one_hotkey
    (tmp_path / config.SETTINGS_FILE).write_text("voice_hotkey = ''", "utf-8")
    settings = config.load(tmp_path)
    assert settings.voice_hotkey == "" and not settings.one_hotkey


def test_the_old_voice_key_is_replaced_once(tmp_path):
    path = tmp_path / config.SETTINGS_FILE
    old = 'vault_dir = "D:\\\\Zażółć"\n\n' + config._OLD_VOICE + "\nquiet_ms = 60\n"
    path.write_text(old, "utf-8")
    settings = config.load(tmp_path)
    assert settings.one_hotkey and settings.quiet_ms == 60 and settings.vault_dir == "D:\\Zażółć"
    new = path.read_text("utf-8")
    assert new.startswith(old.replace(config._OLD_VOICE, config._NEW_VOICE).rstrip())
    assert config._NEW_VOICE in config.DEFAULT_SETTINGS
    path.write_text(new.replace('voice_hotkey = "ctrl+shift+space"', 'voice_hotkey = "f9"'), "utf-8")
    assert config.load(tmp_path).voice_hotkey == "f9"  # the user wants it


def test_the_old_wake_word_is_replaced_once(tmp_path):
    path = tmp_path / config.SETTINGS_FILE
    path.write_text("quiet_ms = 60\n\n" + config._OLD_WAKE, "utf-8")
    assert config.load(tmp_path).wake_word == "Hey Jarvis, Jarvis"
    new = path.read_text("utf-8")
    assert "quiet_ms = 60" in new and '"computer' not in new and new.count("wake_word =") == 1
    path.write_text(new.replace('"Hey Jarvis, Jarvis"', '"computer"'), "utf-8")
    assert config.load(tmp_path).wake_word == "computer"  # the user wants it
    path.write_text(config._OLD_WAKE.replace('= "computer"', '= "friday"'), "utf-8")
    assert config.load(tmp_path).wake_word == "friday"


def test_an_old_file_gets_the_new_settings_once(tmp_path):
    path = tmp_path / config.SETTINGS_FILE
    path.write_text("# mine\nquiet_ms = 70  # slow PC\nhands_free = false\n", "utf-8")
    settings = config.load(tmp_path)
    text = path.read_text("utf-8")
    assert not settings.hands_free and settings.quiet_ms == 70
    assert text.startswith("# mine\nquiet_ms = 70  # slow PC\nhands_free = false\n\n")
    assert text.count("hands_free =") == text.count("quiet_ms =") == text.count("wake_word =") == 1
    assert "Use 1.5" not in text and "Take 1.5 or 2 if you speak slowly." in text
    config.load(tmp_path)
    assert path.read_text("utf-8") == text


def test_a_setting_changes_in_the_file(tmp_path):
    settings = config.load(tmp_path)
    before = (tmp_path / config.SETTINGS_FILE).read_text("utf-8")
    settings.change("hands_free", False)
    settings.change("text_size", 125)
    after = (tmp_path / config.SETTINGS_FILE).read_text("utf-8")
    assert after == before.replace("hands_free = true", "hands_free = false").replace(
        "text_size = 0", "text_size = 125"
    )
    again = config.load(tmp_path)
    assert (again.hands_free, again.text_size) == (False, 125) == (settings.hands_free, settings.text_size)


@pytest.mark.parametrize(
    "text", ["wake_word = ' '", "speech_pause = 0", "speech_pause = 9", "read_aloud = 'loud'", "text_size = 20"]
)
def test_accessibility_settings_are_checked(tmp_path, text):
    (tmp_path / config.SETTINGS_FILE).write_text(text, "utf-8")
    with pytest.raises(FastcursorError, match=text.split()[0]):
        config.load(tmp_path)


def test_a_whole_number_of_seconds(tmp_path):
    (tmp_path / config.SETTINGS_FILE).write_text("speech_pause = 2\nwake_word = ''\nhands_free = false", "utf-8")
    assert config.load(tmp_path).speech_pause == 2.0
