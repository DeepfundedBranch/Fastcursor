import pytest
from fakes import element

from fastcursor.errors import Blocked
from fastcursor.model import Step, Target, WindowInfo
from fastcursor.safety import check, is_global

NOTEPAD = WindowInfo(1, "Untitled - Notepad", "notepad.exe")
EXPLORER = WindowInfo(1, "Documents - File Explorer", "explorer.exe")
OUTLOOK = WindowInfo(1, "Hello - Message (HTML)", "outlook.exe")
CHROME = WindowInfo(1, "Page - Google Chrome", "chrome.exe")
SETTINGS = WindowInfo(1, "Settings", "systemsettings.exe")
TERMINAL = WindowInfo(1, "Windows PowerShell", "windowsterminal.exe")
RUN = WindowInfo(1, "Run", "explorer.exe")
SEARCH = WindowInfo(1, "Search", "searchhost.exe")


def ask(action, text="", element=None, window=NOTEPAD, url="", source="route", **kw):
    if action in ("click", "type"):
        kw.setdefault("target", Target("button", "x"))
    return check(Step(action, text=text, **kw), element, window, url, source)


def click(name, role="button", **kw):
    return ask("click", element=element(role, name), **kw)


# Clicks


@pytest.mark.parametrize(
    "kind, names",
    {
        "Send": "Send|Send now|Reply|Reply all|Post|Publish|Submit|Tweet|Comment|Wyślij|Odpowiedz|Opublikuj"
        "|Senden|Antworten|Veröffentlichen|Envoyer|Répondre|Publier|Enviar|Responder|Publicar",
        "Delete": "Delete|Delete account|Remove|Move to trash|Empty Recycle Bin|Don't save|Don’t save|Usuń"
        "|Opróżnij kosz|Löschen|Entfernen|Papierkorb leeren|Supprimer|Vider la corbeille|Eliminar|Borrar",
        "Buy or subscribe": "Pay|Pay $5.00|Buy now|Place order|Place your order|Checkout|Proceed to checkout|Subscribe"
        "|Confirm purchase|Submit order|Start free trial|Kup teraz|Kupuję i płacę|Zapłać|Jetzt kaufen"
        "|Zahlungspflichtig bestellen|Zur Kasse|Acheter|Passer la commande|S'abonner|Comprar|Pagar|Realizar pedido",
        "Install or uninstall": "Install|Uninstall|Update now|Add extension|Add to Chrome|Get|Run anyway|Zainstaluj"
        "|Odinstaluj|Dodaj do Chrome|Installieren|Deinstallieren|Installer|Désinstaller|Ajouter à Chrome|Instalar"
        "|Desinstalar|Añadir a Chrome",
        "Shut down": "Shut down|Herunterfahren",
    }.items(),
)
def test_risky_buttons_ask(kind, names):
    for name in names.split("|"):
        for source in ("route", "claude", "builtin"):
            assert (click(name, source=source) or "").startswith(f"{kind}?"), name


@pytest.mark.parametrize(
    "name",
    "Sender|Sent items|Sent|Undelete|Deleted items|Installed|Payment methods|Buyer|Subscriptions|Subscribed"
    "|Unsubscribe|Post Malone|View post|1 reply|Poster settings|OK|Save|Cancel|Search|Next|Purchase history|Updates"
    "|Gesendet|Gelöschte Elemente|Envoyés|Enviados|Elementy wysłane|Kosz|Forward|Get started|Check out our shop"
    "|Format|".split("|"),
)
def test_harmless_buttons_do_not_ask(name):
    assert click(name) is None


def test_question_names_the_action_and_the_place():
    assert click("Send", window=WindowInfo(1, "Mail", "olk.exe")) == 'Send? Click button "Send" in Mail.'
    assert click("Pay", url="https://shop.example/cart") == 'Buy or subscribe? Click button "Pay" in shop.example.'
    assert click("Delete", amount=2).startswith('Delete? Click button "Delete" in Notepad')


def test_icon_button_without_a_name_is_known_by_its_id():
    assert ask("click", element=element("button", "", automation_id="SendButton")).startswith("Send?")
    assert ask("click", element=element("button", "", automation_id="btn-delete")).startswith("Delete?")


def test_only_short_names_count_for_links_and_rows():
    assert click("Delete account", "link")
    assert click("How to delete a file that Windows keeps open", "link") is None
    assert click("How to delete a file that Windows keeps open", "button")


def test_click_into_a_text_field_and_a_context_menu_do_not_ask():
    assert click("Reply to Anna", "edit") is None
    assert click("Send", button="right") is None


# Keys


def test_ctrl_enter_asks_everywhere():
    assert ask("key", "ctrl+enter").startswith("Send?")
    assert ask("key", "Control+Return").startswith("Send?")


@pytest.mark.parametrize("app", ["outlook.exe", "thunderbird.exe", "slack.exe", "ms-teams.exe", "discord.exe",
                                 "whatsapp.exe", "telegram.exe", "signal.exe", "messenger.exe"])  # fmt: skip
def test_enter_asks_in_chat_programs(app):
    assert ask("key", "enter", window=WindowInfo(1, "Chat", app)) == "Send? Press enter in Chat."
    assert ask("key", "shift+enter", window=WindowInfo(1, "Chat", app)) is None


@pytest.mark.parametrize("host", ["mail.google.com", "outlook.live.com", "outlook.office.com", "web.whatsapp.com",
                                  "web.telegram.org", "discord.com", "app.slack.com", "teams.microsoft.com", "x.com",
                                  "www.instagram.com", "www.facebook.com", "poczta.onet.pl"])  # fmt: skip
def test_enter_asks_on_chat_sites(host):
    assert ask("key", "enter", window=CHROME, url=f"https://{host}/a?b") == f"Send? Press enter in {host}."


@pytest.mark.parametrize("url", ["https://www.google.com/", "https://netflix.com/", "https://notx.com/",
                                 "https://example.com/?u=discord.com"])  # fmt: skip
def test_enter_does_not_ask_on_other_sites(url):
    assert ask("key", "enter", element("edit", "Search"), window=CHROME, url=url) is None


def test_enter_asks_in_another_browser_by_its_title():
    for title in ("Inbox (3) - Gmail - Mozilla Firefox", "Home / X - Mozilla Firefox", "WhatsApp — Mozilla Firefox"):
        assert ask("key", "enter", window=WindowInfo(1, title, "firefox.exe"))
    assert ask("key", "enter", window=WindowInfo(1, "News - Mozilla Firefox", "firefox.exe")) is None


def test_enter_asks_in_a_message_field_anywhere():
    assert ask("key", "enter", element("edit", "Send a message")).startswith("Send?")
    assert ask("key", "enter", element("textbox", "Message #general")).startswith("Send?")
    assert ask("key", "space", element("edit", "Send a message")) is None


def test_enter_and_space_on_a_risky_button_ask():
    for keys in ("enter", "space"):
        assert ask("key", keys, element("button", "Delete")) == f'Delete? Press {keys} on button "Delete" in Notepad.'
        assert ask("key", keys, element("button", "OK")) is None
        assert ask("key", keys) is None


def test_delete_asks_for_files_and_mail_but_not_in_text():
    assert ask("key", "delete", window=EXPLORER).startswith("Delete?")
    assert ask("key", "shift+delete", element("listitem", "a.txt"), window=EXPLORER).startswith("Delete?")
    assert ask("key", "delete", element("edit", "Name"), window=EXPLORER) is None
    assert ask("key", "delete", window=OUTLOOK).startswith("Delete?")
    assert ask("key", "delete") is None


def test_alt_f4_and_closing_a_window_do_not_ask():
    assert ask("key", "alt+f4") is None
    assert ask("key", "alt+f4", window=SETTINGS) is None
    assert ask("window", "close") is None


@pytest.mark.parametrize("keys", ["ctrl+alt+delete", "ctrl+alt+del", "win+l"])
def test_keys_that_never_happen(keys):
    with pytest.raises(Blocked):
        ask("key", keys)


def test_global_keys():
    assert is_global("win+d") and is_global("Mute") and is_global("escape")
    assert not is_global("win+r") and not is_global("ctrl+c") and not is_global("enter")


# System settings


@pytest.mark.parametrize("app", ["systemsettings.exe", "control.exe", "mmc.exe", "regedit.exe", "msiexec.exe",
                                 "vscodeusersetup-x64.exe", "unins000.exe", "someinstaller.exe"])  # fmt: skip
def test_settings_programs_ask_for_everything(app):
    window = WindowInfo(1, "Tool", app)
    assert click("Next", window=window) == 'Change system settings? Click button "Next" in Tool.'
    assert ask("type", "abc", element("edit", "Value"), window=window).startswith("Change system settings?")
    assert ask("key", "enter", window=window).startswith("Change system settings?")
    assert ask("scroll", "down", window=window) is None


def test_chrome_settings_pages_ask():
    assert click("Clear", window=CHROME, url="chrome://settings/privacy").startswith("Change system settings?")
    assert click("Details", window=CHROME, url="chrome://extensions/").startswith("Change system settings?")
    assert click("Clear", window=CHROME, url="chrome://newtab/") is None


# Command lines


@pytest.mark.parametrize(
    "app", ["cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "wt.exe"]
)
def test_command_lines(app):
    window = WindowInfo(1, "Shell", app)
    for action, text in (("type", "dir"), ("key", "enter"), ("key", "ctrl+v")):
        assert ask(action, text, window=window).startswith("Use a command line?")
        with pytest.raises(Blocked):
            ask(action, text, window=window, source="claude")
    assert click("New tab", window=window) is None
    with pytest.raises(Blocked):  # a right click pastes
        click("", "document", window=window, source="claude", button="right")
    assert ask("key", "win+d", window=window, source="claude") is None


@pytest.mark.parametrize("keys", ["win+r", "win+x"])
def test_the_run_dialog_keys(keys):
    assert ask("key", keys) == f"Use a command line? Press {keys} in Notepad."
    with pytest.raises(Blocked):
        ask("key", keys, source="claude")


@pytest.mark.parametrize(
    "window, field, text",
    [
        (RUN, element("edit", "Open:"), "notepad"),
        (WindowInfo(1, "Uruchamianie", "explorer.exe"), None, "notepad"),
        (EXPLORER, element("edit", "Address Bar"), "cmd"),
        (EXPLORER, element("edit", "Pasek adresu"), "cmd"),
        (WindowInfo(1, "main.py - Visual Studio Code", "code.exe"), element("edit", "Terminal 1, pwsh"), "dir"),
        (SEARCH, element("edit", "Search box"), "powershell -c calc"),
    ],
)
def test_other_places_that_run_commands(window, field, text):
    assert ask("type", text, field, window=window).startswith("Use a command line?")
    with pytest.raises(Blocked):
        ask("type", text, field, window=window, source="claude")


def test_the_start_menu_can_find_an_app():
    assert ask("type", "visual studio code", element("edit", "Search box"), window=SEARCH, source="claude") is None


# Text and addresses


def test_password_fields_are_blocked():
    field = element("edit", "Password", password=True)
    for step in (("type", "abc"), ("key", "a"), ("key", "shift+a"), ("key", "space")):
        with pytest.raises(Blocked, match="password"):
            ask(*step, field)
    assert ask("key", "enter", field) is None
    assert ask("key", "tab", field) is None


def test_a_line_break_in_the_text_counts_as_enter():
    assert ask("type", "hello\nthere", window=OUTLOOK) == "Send? Type 11 characters in Message (HTML)."
    assert ask("type", "hello", window=OUTLOOK) is None
    assert ask("type", "hello\nthere") is None


def test_text_that_would_press_a_focused_button():
    assert ask("type", "a b", element("button", "Delete")).startswith("Delete?")
    assert ask("type", "ab", element("button", "Delete")) is None


def test_the_question_does_not_hold_the_typed_text():
    assert "secret" not in ask("type", "secret", window=TERMINAL)


@pytest.mark.parametrize("url", ["file:///c:/a.txt", "javascript:alert(1)", "chrome://settings", "data:text/html,x",
                                 "example.com", "ms-settings:about", "https:", "http://[bad", ""])  # fmt: skip
def test_only_web_addresses(url):
    with pytest.raises(Blocked):
        ask("navigate", url)


def test_web_addresses_are_fine():
    assert ask("navigate", "https://example.com/a?b=c") is None
    assert ask("navigate", " HTTP://example.com") is None


def test_steps_without_risk():
    for action, text in (("open_app", "Notepad"), ("switch_window", "Mail"), ("scroll", "down"), ("wait_for", "")):
        assert ask(action, text, window=SETTINGS) is None
    assert ask("key", "ctrl+c", window=None) is None
    assert ask("click", element=None) is None
