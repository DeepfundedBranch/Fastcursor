"""The rules that decide when to ask the user first and what never happens. Pure functions, no I/O.

The rules look at what is on the screen now, never at what a route file or Claude says about it.
So the same questions come for spoken and typed commands, saved routes and Claude.
"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

from .errors import Blocked
from .keys import NAMED, normal, parse
from .locate import norm, stable_id
from .model import CHROME, Element, Step, WindowInfo, drag_end

CLAUDE = "claude"  # the source name of steps that Claude chose
BUILTIN = "builtin"  # and of steps that the user typed as a command, such as "press enter"

# Button words, and infinitives for the text of dialogs. The regexes match whole words, so "Sender", "Sent items",
# "Undelete", "Installed" and "Subscriptions" do not count. A leading ^ is for words that are harmless inside a
# longer name ("View post"). The first category that matches gives the question, so "Submit order" counts as buying.
_RISKY = {
    "Buy or subscribe": r"""
        buy | pay | purchase(?!\ history) | checkout | ^check\ out$ | proceed\ to\ check\ ?out | subscribe | donate
        | (place|submit|complete|confirm)\ (your\ |my\ |the\ )?(order|purchase|payment|booking|bid|transfer)
        | order\ now | book\ now | rent\ now | upgrade\ now | start\ (your\ |my\ )?(free\ )?trial
        | kup | kupić | kupuję | zapłać | zapłacić | płacę | zamów | zamawiam | złóż\ zamówienie
        | potwierdź\ (zakup|płatność|zamówienie) | subskrybuj | do\ kasy | wykonaj\ przelew
        | (jetzt\ |kostenpflichtig\ )?(kaufen|bestellen) | bezahlen | jetzt\ zahlen | abonnieren
        | zur\ kasse | überweisen
        | acheter | payer | commander | (passer|valider)\ (la\ |ma\ )?commande | s'abonner
        | comprar | pagar | (realizar|tramitar|confirmar)\ (el\ )?(pedido|pago) | (finalizar|confirmar)\ (la\ )?compra
        | suscribirse | suscribirme
        """,
    "Install or uninstall": r"""
        (re|un)?install | update\ now | update\ and\ restart | restart\ now | run\ anyway | ^get$
        | add\ extension | add\ to\ (chrome|edge|firefox)
        | (za|od)?instaluj | (za|od)instalować | zaktualizuj | aktualizuj\ teraz | dodaj\ rozszerzenie
        | dodaj\ do\ chrome | uruchom\ mimo\ to
        | (de)?installieren | jetzt\ aktualisieren | erweiterung\ hinzufügen | (zu\ )?chrome\ hinzufügen
        | trotzdem\ ausführen
        | (dés)?installer | mettre\ à\ jour\ maintenant | ajouter\ (à\ chrome|l'extension) | exécuter\ quand\ même
        | (des)?instalar | actualizar\ ahora | (añadir|agregar)\ (a\ chrome|extensión)
        | ejecutar\ de\ todas\ formas
        """,
    "Delete": r"""
        (permanently\ )?delete | remove | erase | discard | move\ to\ (the\ )?(trash|bin|recycle\ bin)
        | empty\ (the\ )?(trash|bin|recycle\ bin) | clear\ (browsing\ )?(data|history) | don't\ save
        | usuń | usunąć | skasuj | skasować | opróżnij\ kosz | przenieś\ do\ kosza | nie\ zapisuj
        | löschen | entfernen | verwerfen | papierkorb\ leeren | in\ den\ papierkorb | nicht\ speichern
        | supprimer | effacer | vider\ la\ corbeille | (mettre|placer)\ (à|dans)\ la\ corbeille | ne\ pas\ enregistrer
        | eliminar | borrar | suprimir | vaciar\ (la\ )?papelera | mover\ a\ la\ papelera | no\ guardar
        """,
    "Send": r"""
        send | submit | publish | ^reply | ^(re)?(post|tweet)(\ (now|all|reply|comment))?$ | ^comment$ | share\ now
        | wyślij | wysłać | prześlij | opublikuj | opublikować | odpowiedz | skomentuj
        | senden | absenden | abschicken | antworten | veröffentlichen | posten | einreichen | kommentieren
        | envoyer | répondre | publier | soumettre | commenter
        | enviar | responder | publicar | comentar
        """,
    "Shut down": r"""
        shut\ down | reboot | ^restart$ | restart\ (windows|(the\ |this\ |your\ )?(computer|pc|device))
        | reset\ this\ pc | factory\ reset
        | zamknij\ system | zamykanie\ systemu | uruchom\ ponownie | herunterfahren | neu\ starten
        | arrêter\ l'ordinateur | arrêt\ de\ windows | redémarrer | apagar | cerrar\ windows | reiniciar
        """,
}
_RISKY_RE = {kind: re.compile(rf"\b(?:{words})\b", re.VERBOSE) for kind, words in _RISKY.items()}
# How a dialog says that something is lost, when it does not use a word from above.
_FINAL = re.compile(
    r"\b(?:be (?:permanently )?(?:deleted|erased|removed|lost)|(?:cannot|can't) be undone|gelöscht|unwiderruflich"
    r"|zostan\w* usunięt\w*|usunięt\w* trwale|nieodwracaln\w*|nie można cofnąć|supprimée?s?|définitivement"
    r"|irréversible|eliminará\w*|permanentemente)\b"
)
# Dropping something here deletes it.
_BIN = re.compile(
    r"\b(?:trash|(?:recycle )?bin|deleted(?: items| messages)?|kosz|(?:elementy )?usunięte|papierkorb"
    r"|gelöschte(?: elemente| objekte)?|corbeille|éléments supprimés|papelera|elementos eliminados)\b"
)
# Buttons that mean what the text of their dialog says.
_CONFIRM = re.compile(
    r"(?:ok|okay|yes|confirm|continue|proceed|apply|finish|i understand|tak|potwierdź|potwierdzam|kontynuuj|dalej"
    r"|zastosuj|ja|bestätigen|fortfahren|weiter|übernehmen|oui|confirmer|continuer|valider|d'accord|sí|si|confirmar"
    r"|continuar|aceptar|vale)\b"
)
_MESSAGE_FIELD = re.compile(r"\b(?:message|wiadomoś\w*|nachricht\w*|mensaje)\b")

_SEARCH_FIELD = re.compile(
    r"\b(?:search|find|quick switch(?:er)?|szukaj|wyszukaj|wyszukiwanie|znajdź|szybki\w* przełącz\w*|suchen?|finden"
    r"|schnellwechsler|recherche|rechercher|trouver|sélecteur rapide|buscar|búsqueda|selector rápido)\b"
)

BUTTONS = frozenset({"button", "splitbutton", "togglebutton", "menuitem"})
_TEXT_FIELDS = {"edit", "textbox", "searchbox", "combobox", "document"}
_MAX_WORDS = 5  # the name of a link or a list row can be a whole headline, which is not a button

_CHAT_APPS = frozenset(
    "outlook.exe olk.exe hxoutlook.exe thunderbird.exe slack.exe teams.exe ms-teams.exe msteams.exe discord.exe "
    "discordptb.exe discordcanary.exe whatsapp.exe whatsapp.root.exe telegram.exe signal.exe messenger.exe "
    "skype.exe viber.exe zoom.exe".split()
)
_CHAT_HOSTS = (
    "outlook.live.com outlook.office.com outlook.office365.com outlook.cloud.microsoft teams.microsoft.com "
    "teams.live.com teams.cloud.microsoft web.whatsapp.com web.telegram.org discord.com slack.com messenger.com "
    "facebook.com instagram.com x.com twitter.com linkedin.com chat.google.com messages.google.com threads.com "
    "threads.net bsky.app"
).split()
_MAIL_HOST = re.compile(r"^(?:web)?mail\.|^poczta\.")
# Another browser, or a Store app inside its frame, shows only a title.
_TITLE_ONLY_APPS = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "vivaldi.exe", "applicationframehost.exe",
}  # fmt: skip
_CHAT_TITLE = re.compile(
    r"\b(?:mail|poczta|gmail|outlook|whatsapp|telegram|messenger|discord|slack|microsoft teams|instagram|facebook"
    r"|linkedin|proton mail)\b|/ x\b"
)

# The two shell hosts show the quick settings (Win+A).
_SETTINGS_APPS = frozenset(
    "systemsettings.exe control.exe mmc.exe regedit.exe msiexec.exe taskschd.exe rundll32.exe msconfig.exe "
    "optionalfeatures.exe netplwiz.exe useraccountcontrolsettings.exe sechealthui.exe "
    "shellexperiencehost.exe shellhost.exe".split()
)
# Buttons of the Microsoft Store that install something, but are harmless words elsewhere.
_STORE_BUTTON = re.compile(
    r"(?:get updates|update|pobierz|zaktualizuj|aktualizuj|uaktualnij|(?:alle )?aktualisieren|updates abrufen|abrufen"
    r"|herunterladen|(?:tout )?mettre à jour|obtenir|télécharger|actualizar|obtener|descargar)\b"
)
_SETUP_APP = re.compile(r"setup|install|^unins|^systemproperties")
# In a settings program these only lead to another page. Everything else can change a setting.
_PLACES = {
    "edit",
    "textbox",
    "searchbox",
    "document",
    "link",
    "tab",
    "listitem",
    "treeitem",
    "row",
    "dataitem",
    "headeritem",
}
_LEAVES = re.compile(
    r"(?:back|cancel|close|wstecz|anuluj|zamknij|zurück|abbrechen|schliessen|retour|annuler|fermer|atrás|cancelar|cerrar)"
)
_MOVE_KEYS = {"up", "down", "left", "right", "pageup", "pagedown", "home", "end"}
_ARROWS_CHANGE = {"slider", "spinner", "combobox", "radio"}
_SETTINGS_PAGES = ("chrome://settings", "chrome://extensions", "chrome://flags", "chrome://password-manager")

_SHELLS = frozenset(
    "cmd.exe powershell.exe powershell_ise.exe pwsh.exe windowsterminal.exe openconsole.exe conhost.exe wt.exe "
    "bash.exe wsl.exe wslhost.exe ubuntu.exe debian.exe mintty.exe git-bash.exe git-cmd.exe alacritty.exe "
    "wezterm-gui.exe putty.exe kitty.exe conemu.exe conemu64.exe conemuc.exe conemuc64.exe cmder.exe hyper.exe "
    "tabby.exe warp.exe rio.exe nu.exe mobaxterm.exe termius.exe ssh.exe python.exe pythonw.exe py.exe node.exe".split()
)
_RUN_TITLES = {"run", "uruchamianie", "uruchom", "ausführen", "exécuter", "ejecutar"}
_START_MENU = {"searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe"}
_ADDRESS_BAR = re.compile(r"\b(?:address|adres\w*|direcciones|direcci[oó]n)\b")

UNKNOWN = "Unknown target"
_FORBIDDEN = {"ctrl+alt+delete", "win+l"}
_LAUNCHERS = {"win+r", "win+x"}
_PASTE_KEYS = {"ctrl+v", "ctrl+shift+v", "shift+insert"}
MEDIA_KEYS = frozenset("playpause nexttrack prevtrack volumeup volumedown volumemute".split())
_GLOBAL_KEYS = MEDIA_KEYS | {"esc", "alt+f4", "alt+tab", "alt+shift+tab", "ctrl+shift+esc", "printscreen"}


def check(
    step: Step, element: Element | None, window: WindowInfo | None, url: str, source: str, free: bool = False
) -> str | None:
    """The question to ask before this step, or None. Raises Blocked when the step must not happen.

    `element` is what the step acts on: for keys the focused element. `window` is the window in front.
    `url` is the page address when the step acts on the dedicated Chrome, else "".
    `free`: the user has allowed targets in this window that nobody can recognise.
    """
    if step.action == "navigate" and not _is_web(step.text):
        raise Blocked("Only http and https addresses can be opened.")
    keys = normal(step.text) if step.action == "key" else ""
    if _is_desktop(window) and (keys == "alt+f4" or (step.action, step.text) == ("window", "close")):
        return "Shut down? This opens the Windows shutdown dialog."
    if step.action not in ("click", "type", "key"):
        return None
    if keys in _FORBIDDEN:
        raise Blocked(f"{keys} is not allowed.")
    if element and element.password and (step.action == "type" or _character(keys) or keys in _PASTE_KEYS):
        raise Blocked("This is a password field. Type passwords yourself.")
    if keys and is_global(keys):
        return None

    if _reaches_shell(step, keys, element, window):
        if source == CLAUDE:
            raise Blocked("Claude must not use a command line.")
        kind = "Use a command line" if step.action != "click" else None
    elif _is_settings(window, url) and _changes_setting(step, keys, element):
        kind = "Change system settings"
    elif step.action == "click":
        kind = _press_risk(element, window, source) if step.button == "left" else None
        if element is None and source == CLAUDE:  # Claude saw it on a screenshot, the rules see nothing there
            kind = UNKNOWN
    elif step.action == "type":
        kind = _text_risk(step.text, element, window, url, source)
    else:
        kind = _key_risk(keys, element, window, url, source)
    if free and kind == UNKNOWN:
        return None
    return f"{kind}? {_describe(step, keys, element)}{_place(window, url)}." if kind else None


def check_drag(
    step: Step, element: Element, under: list[Element], window: WindowInfo | None, url: str, source: str
) -> str | None:
    """The same for a drag. `under` is everything that lies where the button goes up."""
    if any(e.password for e in (element, *under)):
        raise Blocked("This is a password field.")
    if window and window.app in _SHELLS:  # dropping a file types its path
        if source == CLAUDE:
            raise Blocked("Claude must not use a command line.")
        kind = "Use a command line"
    elif _is_settings(window, url):
        kind = "Change system settings"
    elif element.role == "slider":
        kind = _risk(label(element))  # "Slide to pay"
    else:
        kind = next(filter(None, (_drop_risk(e, window, source) for e in under)), None)
    if not kind:
        return None
    end = f"onto {_name(under[0])}" if step.onto and under else drag_end(step.text)
    return f"{kind}? Drag {_name(element)} {end}{_place(window, url)}."


def check_stroke(
    step: Step, under: list[Element], window: WindowInfo | None, url: str, source: str, free: bool
) -> str | None:
    """The same for a line that is drawn. `under` is everything that lies where the button goes up."""
    if window and window.app in _SHELLS:
        if source == CLAUDE:
            raise Blocked("Claude must not use a command line.")
        kind = "Use a command line"
    elif _is_settings(window, url):
        kind = "Change system settings"
    else:
        risks = (_drop_risk(e, window, source) for e in under)
        kind = next((risk for risk in risks if risk and risk != UNKNOWN), None)
        if not kind and source == CLAUDE and not free:
            kind = UNKNOWN
    return f"{kind}? {step.describe()}{_place(window, url)}." if kind else None


def _drop_risk(element: Element, window: WindowInfo | None, source: str) -> str | None:
    name = label(element)
    if not name:
        return UNKNOWN if source == CLAUDE else None
    if _BIN.search(name) and len(name.split()) <= _MAX_WORDS:
        return "Delete"
    return _button_risk(name, element, window, element.role in BUTTONS)


def is_global(keys: str) -> bool:
    """True for keys that go to Windows, not to the program in front, and for keys that only cancel."""
    keys = normal(keys)
    return keys in _GLOBAL_KEYS or ("win" in keys.split("+") and keys not in _LAUNCHERS)


def presses(keys: str) -> bool:
    """True for Enter and Space, with or without Shift and the like: they press the focused button."""
    return bool(keys) and parse(keys)[1] in ("enter", "space")


def label(element: Element) -> str:
    """The name that the rules read. "" when nothing says what the element is.

    An icon button can have no name but an ID such as "SendButton".
    """
    return _clean(element.name) or _clean(re.sub(r"(?<=[a-z])(?=[A-Z])|[_-]", " ", stable_id(element.automation_id)))


def _clean(text: str) -> str:
    """Without the tricks that make a word look the same and compare differently, such as soft hyphens."""
    visible = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return norm(unicodedata.normalize("NFKC", visible).replace("’", "'"))


def _is_web(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _character(keys: str) -> str:
    """The character that these keys type, else ""."""
    if not keys:
        return ""
    mods, key = parse(keys)
    if set(mods) <= {"shift"} and (key not in NAMED or key == "space"):
        return " " if key == "space" else key
    return ""


def _is_desktop(window: WindowInfo | None) -> bool:
    """The desktop and the taskbar: there Alt+F4 means shutting down Windows."""
    return window is not None and window.app == "explorer.exe" and window.title in ("", "Program Manager")


def _reaches_shell(step: Step, keys: str, element: Element | None, window: WindowInfo | None) -> bool:
    """True when the step's text or keys would arrive where Windows runs commands."""
    app, title = (window.app, _clean(window.title)) if window else ("", "")
    name, is_field = (_clean(element.name), element.role in _TEXT_FIELDS) if element else ("", False)
    if keys in _LAUNCHERS or app in _SHELLS:
        return True
    if is_field and name.startswith("terminal"):  # the terminal inside an editor
        return True
    if step.action == "click":
        return False
    if app == "explorer.exe":  # the Run dialog, and the address bar, which runs commands too
        return title in _RUN_TITLES or (is_field and bool(_ADDRESS_BAR.search(name)))
    if app not in _START_MENU:
        return False
    # Plain words in the Start menu find an app. A command needs a sign such as / - . or \
    typed = step.text if step.action == "type" else _character(keys)
    before = element.value if element and (typed or presses(keys)) else ""
    return bool(re.search(r"[^\w\s]", before + typed))


def takes_text(element: Element | None, window: WindowInfo | None) -> bool:
    """For a dictation: letters outside a text field are shortcuts in many programs and on many pages."""
    if element is None or element.role not in _TEXT_FIELDS:
        return False
    return element.role != "document" or window is None or window.app not in _TITLE_ONLY_APPS  # it is a page


def _is_settings(window: WindowInfo | None, url: str) -> bool:
    app = window.app if window else ""
    return url.startswith(_SETTINGS_PAGES) or app in _SETTINGS_APPS or bool(_SETUP_APP.search(app))


def _is_store(window: WindowInfo | None) -> bool:
    """The Microsoft Store. For a moment its window can belong to the frame process of all Store apps."""
    if window is None:
        return False
    framed = window.app == "applicationframehost.exe" and _clean(window.title) == "microsoft store"
    return framed or window.app == "winstore.app.exe"


def _changes_setting(step: Step, keys: str, element: Element | None) -> bool:
    """False for what only moves around in a settings program."""
    role = element.role if element else ""
    leads_on = role in _PLACES or (element is not None and bool(_LEAVES.fullmatch(label(element))))
    if step.action == "click":
        return step.button == "left" and not leads_on
    if _is_search(element):
        return False
    key = parse(keys)[1] if keys else ""
    if key in _MOVE_KEYS:
        return role in _ARROWS_CHANGE
    if presses(keys):
        return not leads_on or role in _TEXT_FIELDS
    return key != "tab"


def _risk(name: str, button: bool = True) -> str | None:
    """The kind of risk that a cleaned name shows. In a link or a row only the first word counts: it can be a title."""
    if not button and len(name.split()) > _MAX_WORDS:
        return None
    return next((kind for kind, words in _RISKY_RE.items() if (words.search if button else words.match)(name)), None)


def _button_risk(name: str, element: Element, window: WindowInfo | None, button: bool = True) -> str | None:
    """The same for a button that can be in the dialog around `element`. There "OK" is as risky as the text above it."""
    if kind := _risk(name, button):
        return kind
    if button and _is_store(window) and _STORE_BUTTON.match(name):
        return "Install or uninstall"
    if not element.dialog or not _CONFIRM.match(name):
        return None
    text = _clean(element.dialog)
    if kind := _risk(text) or ("Delete" if _FINAL.search(text) else None):
        return kind
    return _risk(_clean(window.title)) if window and element.surface != CHROME else None  # a page title says nothing


def _press_risk(element: Element | None, window: WindowInfo | None, source: str) -> str | None:
    """The risk of a click on the element. A click into a text field is never one."""
    if element is None or element.role in _TEXT_FIELDS:
        return None
    is_button, name = element.role in BUTTONS, label(element)
    if is_button and not name:
        return UNKNOWN if source == CLAUDE else None
    return _button_risk(name, element, window, is_button)


def _submit_risk(element: Element | None, window: WindowInfo | None) -> str | None:
    """Enter in a field presses the default button of its form or dialog."""
    if element is None or element.role in BUTTONS:
        return None
    # Not every program says which button that is. Then it can be the one that confirms.
    name = element.submits or ("OK" if element.dialog and element.surface != CHROME else "")
    return _button_risk(_clean(name), element, window) if name else None


def _text_risk(text: str, element: Element | None, window: WindowInfo | None, url: str, source: str) -> str | None:
    """A space or a line break in the text can press the focused button, or work like the Enter key."""
    if re.search(r"[ \r\n]", text) and (kind := _press_risk(element, window, source)):
        return kind
    if not re.search(r"[\r\n]", text):
        return None
    if kind := _submit_risk(element, window) or ("Send" if _enter_sends(element, window, url) else None):
        return kind
    return UNKNOWN if element is None and source != BUILTIN else None


def _key_risk(keys: str, element: Element | None, window: WindowInfo | None, url: str, source: str) -> str | None:
    key = parse(keys)[1]
    in_field = element is not None and element.role in _TEXT_FIELDS
    if key == "delete" and not in_field:
        return "Delete"
    if keys == "ctrl+d" and not in_field and window and window.app == "explorer.exe":
        return "Delete"
    if keys in ("#", "shift+3") and not in_field and urlsplit(url).hostname == "mail.google.com":
        return "Delete"
    if element and element.role == "menuitem" and _character(keys) and label(element).startswith(key):
        return _press_risk(element, window, source)  # a letter chooses an entry of an open menu
    if presses(keys) and (kind := _press_risk(element, window, source)):
        return kind
    if keys in ("ctrl+enter", "ctrl+shift+enter") or (keys == "alt+s" and _is_chat(window, url)):
        return "Send"
    if key == "enter" and (kind := _submit_risk(element, window)):
        return kind
    if keys == "enter" and _enter_sends(element, window, url):
        return "Send"
    # Nobody knows what gets this key. The user who typed "press enter" does.
    return UNKNOWN if presses(keys) and element is None and source != BUILTIN else None


def _enter_sends(element: Element | None, window: WindowInfo | None, url: str) -> bool:
    if element and element.role in _TEXT_FIELDS:
        name = _clean(element.name)
        if _MESSAGE_FIELD.search(name) or _RISKY_RE["Send"].search(name):  # "Message #search" is no search field
            return True
    return _is_chat(window, url) and not _is_search(element)


def _is_search(element: Element | None) -> bool:
    if element is None or element.role not in _TEXT_FIELDS:
        return False
    return element.role == "searchbox" or bool(_SEARCH_FIELD.search(_clean(element.name)))


def _is_chat(window: WindowInfo | None, url: str) -> bool:
    if url:
        host = urlsplit(url).hostname or ""
        return bool(_MAIL_HOST.search(host)) or any(host == h or host.endswith("." + h) for h in _CHAT_HOSTS)
    if window is None:
        return False
    return window.app in _CHAT_APPS or (
        window.app in _TITLE_ONLY_APPS and bool(_CHAT_TITLE.search(window.title.casefold()))
    )


def _describe(step: Step, keys: str, element: Element | None) -> str:
    """The action in plain words. Never the typed text: the caller shows that separately."""
    what = _name(element) if element else ""
    if step.action == "click":
        verb = {"right": "Right-click", "middle": "Middle-click"}.get(step.button, "Click")
        return f"{verb} {what or 'a point'}"
    if step.action == "type":
        return f"Type {len(step.text)} characters" + (f" into {what}" if what else "")
    return f"Press {keys}" + (f" on {what}" if what else "")


def _name(element: Element) -> str:
    name = _short(element.name or element.automation_id)
    return f'{element.role} "{name}"' if name else f"a {element.role} without a name"


def _place(window: WindowInfo | None, url: str) -> str:
    """ " in Outlook": the site, or the program name that most window titles end with."""
    if url:
        place = urlsplit(url).hostname or url
    else:
        place = re.split(r" [-–—] ", window.title)[-1] or window.app if window else ""
    return f" in {_short(place)}" if place else ""


def _short(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:59] + "…"
