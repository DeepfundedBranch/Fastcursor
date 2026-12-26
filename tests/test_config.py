import pytest

from fastcursor import config
from fastcursor.errors import FastcursorError


def test_first_start_creates_editable_files_that_match_the_defaults(tmp_path):
    settings = config.load(tmp_path / "data")
    assert (tmp_path / "data" / config.SETTINGS_FILE).exists()
    plain = config.Settings(data_dir=settings.data_dir, games=settings.games)
    assert settings == plain
    assert {"cs2.exe", "faceit.exe", "leagueclient.exe", "league of legends.exe"} <= settings.games
    assert "steam.exe" not in settings.games


def test_user_settings_and_byte_order_mark(tmp_path):
    (tmp_path / config.SETTINGS_FILE).write_text("vault_dir = 'D:\\Vault\\routes'\nquiet_ms = 80\n", "utf-8-sig")
    (tmp_path / config.GAMES_FILE).write_text("# mine\nMyGame.exe  # note\n\n", "utf-8")
    settings = config.load(tmp_path)
    assert settings.vault_dir == "D:\\Vault\\routes" and settings.quiet_ms == 80
    assert settings.games == {"mygame.exe"}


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
    assert new == old.replace(config._OLD_VOICE, config._NEW_VOICE) and config._NEW_VOICE in config.DEFAULT_SETTINGS
    path.write_text(new.replace('voice_hotkey = "ctrl+shift+space"', 'voice_hotkey = "f9"'), "utf-8")
    assert config.load(tmp_path).voice_hotkey == "f9"  # the user wants it
