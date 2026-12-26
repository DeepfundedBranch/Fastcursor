import pytest
from fakes import element

from fastcursor.errors import Blocked
from fastcursor.model import Step, Target, WindowInfo
from fastcursor.safety import check, check_drag, check_stroke, is_global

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


def click(name, role="button", dialog="", **kw):
    return ask("click", element=element(role, name, dialog=dialog), **kw)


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
        "Shut down": "Shut down|Herunterfahren|Restart|Restart your PC|Uruchom ponownie|Neu starten",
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


def test_only_short_names_that_start_with_the_word_count_for_links_and_rows():
    for name in ("Delete account", "Permanently delete", "Proceed to checkout", "Jetzt kaufen"):
        assert click(name, "link"), name
    assert click("Delete files that Windows keeps open", "link") is None
    for name, role in (("How to install Linux", "link"), ("Please send invoice", "listitem")):
        assert click(name, role) is None
    assert click("How to delete a file that Windows keeps open", "button")


@pytest.mark.parametrize(
    "name",
    ["Dele\u200bte", "Be\u00adstellen", "Ｄｅｌｅｔｅ", "Usun\u0301", "Wys\u0301lij", "Send\u200e", "Buy\u00a0now"],
)
def test_names_that_only_look_the_same(name):
    assert click(name)
    assert ask("key", "enter", element("edit", "Code", submits=name))


DELETE_PHOTOS = "Permanently delete 214 photos?"


@pytest.mark.parametrize(
    "name", ["OK", "Yes", "Confirm", "Continue", "Yes, I'm sure", "Tak", "Ja", "Oui", "Sí", "Aceptar"]
)
def test_ok_in_a_dialog_is_as_risky_as_its_text(name):
    assert click(name, dialog=DELETE_PHOTOS).startswith("Delete?")
    assert click(name, dialog="Czy na pewno chcesz usunąć te pliki?").startswith("Delete?")
    assert click(name, dialog="This cannot be undone.").startswith("Delete?")
    assert click(name, dialog="Do you want to pay 20 zł?").startswith("Buy or subscribe?")
    assert click(name, dialog="The file was saved.") is None
    assert ask("key", "enter", element("button", name, dialog=DELETE_PHOTOS)).startswith("Delete?")


def test_other_buttons_and_the_title_of_a_dialog():
    assert click("Cancel", dialog=DELETE_PHOTOS) is None
    dialog = {"dialog": "What do you want the computer to do?", "window": "Shut Down Windows"}
    window = WindowInfo(1, "Shut Down Windows", "explorer.exe")
    assert ask("click", element=element("button", "OK", **dialog), window=window).startswith("Shut down?")
    choice = element("combobox", "", submits="OK", **dialog)
    assert ask("key", "enter", choice, window=window).startswith("Shut down?")
    page = WindowInfo(1, "How to delete a file - Google Chrome", "chrome.exe")
    cookies = element("button", "OK", dialog="We use cookies.", surface="chrome")
    assert ask("click", element=cookies, window=page, url="https://example.com/") is None


def test_enter_in_a_dialog_that_does_not_tell_its_default_button():
    assert ask("key", "enter", element("edit", "Note", dialog=DELETE_PHOTOS)).startswith("Delete?")
    assert ask("key", "enter", element("edit", "Note", dialog="Name of the new list")) is None
    assert ask("key", "enter", element("button", "Cancel", dialog=DELETE_PHOTOS)) is None
    page = element("edit", "Note", dialog=DELETE_PHOTOS, surface="chrome")  # there, "" means that Enter submits nothing
    assert ask("key", "enter", page, url="https://example.com/") is None


def test_a_button_that_nothing_describes():
    for button in (element("button", ""), element("button", "", automation_id=":r12:")):
        assert ask("click", element=button, source="claude").startswith("Unknown target?")
        assert ask("key", "enter", button, source="claude").startswith("Unknown target?")
        assert ask("click", element=button) is None
    assert ask("click", element=element("button", ""), source="claude") == (
        "Unknown target? Click a button without a name in Notepad."
    )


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
    field = element("edit", "Text")
    assert ask("key", "enter", field, window=WindowInfo(1, "Chat", app)).startswith("Send?")
    assert ask("key", "shift+enter", field, window=WindowInfo(1, "Chat", app)) is None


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
    news = WindowInfo(1, "News - Mozilla Firefox", "firefox.exe")
    assert ask("key", "enter", element("edit", "Search"), window=news) is None


def test_enter_in_a_search_field_does_not_ask():
    discord = WindowInfo(1, "#general - Discord", "discord.exe")
    for name in ("Quick switcher", "Search", "Szukaj w Discordzie", "Suche"):
        assert ask("key", "enter", element("combobox", name), window=discord) is None
    search = element("edit", "Search Facebook")
    assert ask("key", "enter", search, window=CHROME, url="https://www.facebook.com/") is None
    assert ask("key", "enter", element("edit", "Message #search"), window=discord).startswith("Send?")


def test_enter_asks_in_a_message_field_anywhere():
    assert ask("key", "enter", element("edit", "Send a message")).startswith("Send?")
    assert ask("key", "enter", element("textbox", "Message #general")).startswith("Send?")
    assert ask("key", "space", element("edit", "Send a message")) is None


@pytest.mark.parametrize("keys", ["enter", "space", "shift+enter", "shift+space", "ctrl+space", "ctrl+enter"])
def test_enter_and_space_on_a_risky_button_ask(keys):
    assert ask("key", keys, element("button", "Delete")) == f'Delete? Press {keys} on button "Delete" in Notepad.'
    if keys != "ctrl+enter":
        assert ask("key", keys, element("button", "OK")) is None


def test_enter_presses_the_default_button_of_the_form():
    field = element("edit", "Security code", submits="Place order")
    for step in (("key", "enter"), ("key", "shift+enter"), ("type", "123\n")):
        assert ask(*step, field).startswith("Buy or subscribe?")
    assert ask("key", "tab", field) is None
    assert ask("type", "123", field) is None
    assert ask("key", "enter", element("edit", "Name", submits="Search")) is None
    box = element("checkbox", "Also delete the files", submits="OK", dialog="Delete 3 files?")
    assert ask("key", "enter", box).startswith("Delete?")


def test_enter_and_space_without_a_known_focus():
    for source in ("route", "claude"):
        for keys in ("enter", "space", "shift+enter"):
            assert ask("key", keys, source=source) == f"Unknown target? Press {keys} in Notepad."
        assert ask("type", "a\nb", source=source).startswith("Unknown target?")
        assert ask("type", "a b", source=source) is None
    assert ask("key", "enter", source="builtin") is None
    assert ask("key", "enter", source="builtin", window=OUTLOOK).startswith("Send?")
    assert ask("key", "tab") is None


def test_a_letter_chooses_a_menu_item():
    delete = element("menuitem", "Delete")
    assert ask("key", "d", delete, window=EXPLORER) == 'Delete? Press d on menuitem "Delete" in File Explorer.'
    assert ask("key", "c", delete) is None
    assert ask("key", "d", element("edit", "Delete")) is None


def test_delete_asks_for_files_and_mail_but_not_in_text():
    assert ask("key", "delete", window=EXPLORER).startswith("Delete?")
    assert ask("key", "shift+delete", element("listitem", "a.txt"), window=EXPLORER).startswith("Delete?")
    assert ask("key", "delete", element("edit", "Name"), window=EXPLORER) is None
    assert ask("key", "delete", window=OUTLOOK).startswith("Delete?")
    assert ask("key", "delete", element("edit", "Text")) is None
    for window in (NOTEPAD, WindowInfo(1, "Photos", "photos.exe")):
        assert ask("key", "delete", element("listitem", "a.jpg"), window=window).startswith("Delete?")
    row = element("row", "Report.docx")
    assert ask("key", "delete", row, window=CHROME, url="https://drive.google.com/x").startswith("Delete?")
    for keys in ("#", "shift+3"):
        assert ask("key", keys, row, window=CHROME, url="https://mail.google.com/mail/").startswith("Delete?")
        assert ask("key", keys, element("edit", "To"), window=CHROME, url="https://mail.google.com/mail/") is None
    assert ask("key", "ctrl+d", window=EXPLORER).startswith("Delete?")
    assert ask("key", "ctrl+d", window=CHROME, url="https://example.com/") is None


def test_alt_f4_on_the_desktop_shuts_down():
    desktop = WindowInfo(1, "Program Manager", "explorer.exe")
    assert ask("key", "alt+f4", window=desktop).startswith("Shut down?")
    assert ask("window", "close", window=desktop).startswith("Shut down?")
    assert ask("window", "minimize", window=desktop) is None
    assert ask("key", "alt+f4", window=EXPLORER) is None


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
def test_settings_programs_ask_before_a_change(app):
    window = WindowInfo(1, "Tool", app)
    assert click("Next", window=window) == 'Change system settings? Click button "Next" in Tool.'
    for role in ("checkbox", "radio", "combobox", "switch", "slider"):
        assert click("Bluetooth", role, window=window).startswith("Change system settings?")
    assert ask("type", "abc", element("edit", "Value"), window=window).startswith("Change system settings?")
    assert ask("key", "enter", element("edit", "Value"), window=window).startswith("Change system settings?")
    assert ask("key", "space", element("checkbox", "Bluetooth"), window=window).startswith("Change system settings?")
    assert ask("key", "down", element("slider", "Volume"), window=window).startswith("Change system settings?")
    assert ask("key", "ctrl+s", window=window).startswith("Change system settings?")


def test_moving_around_in_settings_does_not_ask():
    search, page = element("edit", "Find a setting"), element("listitem", "Bluetooth & devices")
    for step in (("click", "", search), ("type", "bluetooth", search), ("key", "enter", search), ("key", "enter", page),
                 ("click", "", page), ("click", "", element("link", "Display")),
                 ("click", "", element("tab", "General")), ("click", "", element("edit", "Value")),
                 ("click", "", element("button", "Back")),
                 ("key", "tab"), ("key", "down"), ("key", "pagedown"), ("key", "esc"), ("scroll", "down")):  # fmt: skip
        assert ask(*step, window=SETTINGS) is None, step
    assert click("Uninstall", "link", window=SETTINGS).startswith("Install or uninstall?")


@pytest.mark.parametrize("app", ["shellexperiencehost.exe", "shellhost.exe"])
def test_quick_settings_ask(app):
    window = WindowInfo(1, "Quick settings", app)
    for name in ("Wi-Fi", "Bluetooth", "Airplane mode"):
        assert click(name, "togglebutton", window=window).startswith("Change system settings?")
        assert ask("key", "space", element("togglebutton", name), window=window).startswith("Change system settings?")
    assert ask("key", "right", element("togglebutton", "Wi-Fi"), window=window) is None


@pytest.mark.parametrize("app", ["winstore.app.exe", "applicationframehost.exe"])
def test_updates_in_the_store_ask(app):
    store = WindowInfo(1, "Microsoft Store", app)
    for name in ("Update", "Update all", "Get updates", "Zaktualizuj wszystko", "Alle aktualisieren", "Pobierz"):
        assert click(name, window=store).startswith("Install or uninstall?"), name
    assert click("Updates & downloads", window=store) is None
    for window in (NOTEPAD, WindowInfo(1, "Clock", "applicationframehost.exe")):
        assert click("Update", window=window) is None
    assert click("Library", window=store) is None


def test_chrome_settings_pages_ask():
    assert click("Clear", window=CHROME, url="chrome://settings/privacy").startswith("Change system settings?")
    assert click("Details", window=CHROME, url="chrome://extensions/").startswith("Change system settings?")
    assert click("Clear", window=CHROME, url="chrome://newtab/") is None


# Command lines


@pytest.mark.parametrize(
    "app", ["cmd.exe", "powershell.exe", "pwsh.exe", "windowsterminal.exe", "conhost.exe", "wt.exe"]
)
def test_command_lines(app):
    check_command_line(app)


@pytest.mark.parametrize(
    "app", ["conemu64.exe", "hyper.exe", "tabby.exe", "kitty.exe", "nu.exe", "python.exe", "node.exe"]
)
def test_more_command_lines(app):
    check_command_line(app)


def check_command_line(app):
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


def test_a_command_typed_in_pieces_into_the_start_menu():
    empty, box = element("edit", "Search box"), element("edit", "Search box", value="shutdown /s")
    for step in (("key", "/", empty), ("key", "enter", box), ("type", "x", box)):
        with pytest.raises(Blocked, match="command line"):
            ask(*step, window=SEARCH, source="claude")
        assert ask(*step, window=SEARCH).startswith("Use a command line?")
    assert ask("key", "enter", element("edit", "Search box", value="notepad"), window=SEARCH, source="claude") is None
    assert ask("key", "s", empty, window=SEARCH, source="claude") is None


def test_the_start_menu_can_find_an_app():
    assert ask("type", "visual studio code", element("edit", "Search box"), window=SEARCH, source="claude") is None


# Text and addresses


def test_password_fields_are_blocked():
    field = element("edit", "Password", password=True)
    for step in (("type", "abc"), ("key", "a"), ("key", "shift+a"), ("key", "space"), ("key", "ctrl+v")):
        with pytest.raises(Blocked, match="password"):
            ask(*step, field)
    assert ask("key", "enter", field) is None
    assert ask("key", "tab", field) is None


def test_a_line_break_in_the_text_counts_as_enter():
    assert ask("type", "hello\nthere", window=OUTLOOK) == "Send? Type 11 characters in Message (HTML)."
    assert ask("type", "hello", window=OUTLOOK) is None
    assert ask("type", "hello\nthere", element("document", "Text")) is None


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


# Dragging


def drag(what, *under, text="", window=EXPLORER, url="", source="route"):
    onto = None if text else Target("listitem", "x")
    return check_drag(Step("drag", Target(), text, onto=onto), what, list(under), window, url, source)


FILE = element("listitem", "a.txt")


def test_a_drag_onto_a_folder_does_not_ask_and_the_bin_does():
    assert drag(FILE, element("listitem", "Documents")) is None
    assert drag(FILE, element("listitem", "How to empty the trash and the bin in ten steps")) is None
    question = drag(FILE, element("listitem", "Recycle Bin"))
    assert question == 'Delete? Drag listitem "a.txt" onto listitem "Recycle Bin" in File Explorer.'
    for name in ("Trash", "Deleted Items", "Kosz", "Elementy usunięte", "Papierkorb", "Corbeille", "Papelera"):
        assert drag(FILE, element("treeitem", name)).startswith("Delete?"), name


def test_what_really_lies_under_the_end_counts():
    assert drag(FILE, element("listitem", "Box"), element("button", "Delete")).startswith("Delete?")
    question = drag(FILE, element("listitem", "Recycle Bin"), text="left 90")
    assert question == 'Delete? Drag listitem "a.txt" left 90 pixels in File Explorer.'
    assert drag(element("button", "Send"), element("button", "Send"), text="right 3").startswith("Send?")
    assert drag(FILE, text="left 90") is None


def test_sliders():
    volume, pay = element("slider", "Volume"), element("slider", "Slide to pay")
    assert drag(volume, volume, text="70%") is None
    assert drag(pay, pay, text="100%").startswith("Buy or subscribe? Drag slider")
    assert drag(volume, volume, text="70%", window=SETTINGS).startswith("Change system settings?")


def test_places_where_nothing_may_be_dropped():
    with pytest.raises(Blocked, match="password"):
        drag(FILE, element("edit", "PIN", password=True))
    with pytest.raises(Blocked, match="command line"):
        drag(FILE, element("document", "Text"), window=TERMINAL, source="claude")
    assert drag(FILE, window=TERMINAL, text="left 9").startswith("Use a command line?")
    unknown = element("listitem", "")
    assert drag(FILE, unknown, source="claude").startswith("Unknown target?") and drag(FILE, unknown) is None


# Drawing


def draw(*under, window=NOTEPAD, url="", source="claude", free=False):
    return check_stroke(Step("draw", Target(point=(0, 0)), "line 0 0, 5 5"), list(under), window, url, source, free)


def test_drawing_asks_for_what_is_unknown_and_for_known_risks():
    assert draw() == "Unknown target? Draw a line in Notepad."
    assert draw(free=True) is None and draw(source="route") is None
    canvas = element("pane", "")
    assert draw(canvas) and draw(canvas, free=True) is None
    for free in (True, False):
        assert draw(canvas, element("button", "Send"), free=free).startswith("Send?")
        assert draw(window=SETTINGS, free=free).startswith("Change system settings?")
        with pytest.raises(Blocked):
            draw(window=TERMINAL, free=free)


def test_a_window_for_drawing_only_saves_the_question_about_the_unknown():
    def click(what, free):
        return check(Step("click", Target(point=(0, 0))), what, NOTEPAD, "", "claude", free)

    assert click(None, False).startswith("Unknown target?") and click(None, True) is None
    assert click(element("button", "Delete"), True).startswith("Delete?")
    with pytest.raises(Blocked):
        check(Step("type", Target(), "x"), element("edit", "", password=True), NOTEPAD, "", "claude", True)
