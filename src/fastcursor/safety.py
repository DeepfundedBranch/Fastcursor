"""The rules that decide when to ask the user first and what never happens. Pure functions, no I/O.

The rules look at what is on the screen now, never at what a route file or Claude says about it.
So the same questions come for typed commands, saved routes and Claude.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from .errors import Blocked
from .keys import NAMED, normal, parse
from .locate import norm
from .model import Element, Step, WindowInfo

CLAUDE = "claude"  # the source name of steps that Claude chose

# Button words. The regexes match whole words, so "Sender", "Sent items", "Undelete", "Installed" and
# "Subscriptions" do not count. A leading ^ is for words that are harmless inside a longer name ("View post").
# The first category that matches gives the question, so "Submit order" counts as buying.
_RISKY = {
    "Buy or subscribe": r"""
        buy | pay | purchase(?!\ history) | checkout | ^check\ out$ | proceed\ to\ check\ out | subscribe | donate
        | (place|submit|complete|confirm)\ (your\ |my\ |the\ )?(order|purchase|payment|booking|bid|transfer)
        | order\ now | book\ now | rent\ now | upgrade\ now | start\ (your\ |my\ )?(free\ )?trial
        | kup | kupuję | zapłać | płacę | zamów | zamawiam | złóż\ zamówienie | potwierdź\ (zakup|płatność|zamówienie)
        | subskrybuj | do\ kasy | wykonaj\ przelew
        | kaufen | bezahlen | jetzt\ zahlen | bestellen | abonnieren | zur\ kasse | überweisen
        | acheter | payer | commander | (passer|valider)\ (la\ |ma\ )?commande | s'abonner
        | comprar | pagar | (realizar|tramitar|confirmar)\ (el\ )?(pedido|pago) | (finalizar|confirmar)\ (la\ )?compra
        | suscribirse | suscribirme
        """,
    "Install or uninstall": r"""
        (re|un)?install | update\ now | update\ and\ restart | restart\ now | run\ anyway | ^get$
        | add\ extension | add\ to\ (chrome|edge|firefox)
        | (za|od)?instaluj | zaktualizuj | aktualizuj\ teraz | dodaj\ rozszerzenie | dodaj\ do\ chrome
        | uruchom\ mimo\ to
        | (de)?installieren | jetzt\ aktualisieren | erweiterung\ hinzufügen | (zu\ )?chrome\ hinzufügen
        | trotzdem\ ausführen
        | (dés)?installer | mettre\ à\ jour\ maintenant | ajouter\ (à\ chrome|l'extension) | exécuter\ quand\ même
        | (des)?instalar | actualizar\ ahora | (añadir|agregar)\ (a\ chrome|extensión)
        | ejecutar\ de\ todas\ formas
        """,
    "Delete": r"""
        delete | remove | erase | discard | move\ to\ (the\ )?(trash|bin|recycle\ bin)
        | empty\ (the\ )?(trash|bin|recycle\ bin) | clear\ (browsing\ )?(data|history) | don't\ save
        | usuń | skasuj | opróżnij\ kosz | przenieś\ do\ kosza | nie\ zapisuj
        | löschen | entfernen | verwerfen | papierkorb\ leeren | in\ den\ papierkorb | nicht\ speichern
        | supprimer | effacer | vider\ la\ corbeille | (mettre|placer)\ (à|dans)\ la\ corbeille | ne\ pas\ enregistrer
        | eliminar | borrar | suprimir | vaciar\ (la\ )?papelera | mover\ a\ la\ papelera | no\ guardar
        """,
    "Send": r"""
        send | submit | publish | ^reply | ^(re)?(post|tweet)(\ (now|all|reply|comment))?$ | ^comment$ | share\ now
        | wyślij | prześlij | opublikuj | odpowiedz | skomentuj
        | senden | absenden | abschicken | antworten | veröffentlichen | posten | einreichen | kommentieren
        | envoyer | répondre | publier | soumettre | commenter
        | enviar | responder | publicar | comentar
        """,
    "Shut down": r"""
        shut\ down | reset\ this\ pc | factory\ reset
        | zamknij\ system | herunterfahren | arrêter\ l'ordinateur | apagar
        """,
}
_RISKY_RE = {kind: re.compile(rf"\b(?:{words})\b", re.VERBOSE) for kind, words in _RISKY.items()}
_MESSAGE_FIELD = re.compile(r"\b(?:message|wiadomoś\w*|nachricht\w*|mensaje)\b")

_BUTTONS = {"button", "splitbutton", "togglebutton", "menuitem"}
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

_SETTINGS_APPS = frozenset(
    "systemsettings.exe control.exe mmc.exe regedit.exe msiexec.exe taskschd.exe rundll32.exe msconfig.exe "
    "optionalfeatures.exe netplwiz.exe useraccountcontrolsettings.exe sechealthui.exe".split()
)
_SETUP_APP = re.compile(r"setup|install|^unins|^systemproperties")
_SETTINGS_PAGES = ("chrome://settings", "chrome://extensions", "chrome://flags", "chrome://password-manager")

_SHELLS = frozenset(
    "cmd.exe powershell.exe powershell_ise.exe pwsh.exe windowsterminal.exe openconsole.exe conhost.exe wt.exe "
    "bash.exe wsl.exe ubuntu.exe mintty.exe alacritty.exe wezterm-gui.exe putty.exe".split()
)
_RUN_TITLES = {"run", "uruchamianie", "uruchom", "ausführen", "exécuter", "ejecutar"}
_START_MENU = {"searchhost.exe", "searchapp.exe", "startmenuexperiencehost.exe"}
_ADDRESS_BAR = re.compile(r"\b(?:address|adres\w*|direcciones|direcci[oó]n)\b")

_FORBIDDEN = {"ctrl+alt+delete", "win+l"}
_LAUNCHERS = {"win+r", "win+x"}
_DELETE_KEYS = {"delete", "shift+delete", "ctrl+d"}
_GLOBAL_KEYS = frozenset(
    "esc alt+f4 alt+tab alt+shift+tab ctrl+shift+esc printscreen playpause nexttrack prevtrack "
    "volumeup volumedown volumemute".split()
)


def check(step: Step, element: Element | None, window: WindowInfo | None, url: str, source: str) -> str | None:
    """The question to ask before this step, or None. Raises Blocked when the step must not happen.

    `element` is what the step acts on: for keys the focused element. `window` is the window in front.
    `url` is the page address when the step acts on the dedicated Chrome, else "".
    """
    if step.action == "navigate" and not _is_web(step.text):
        raise Blocked("Only http and https addresses can be opened.")
    if step.action not in ("click", "type", "key"):
        return None
    keys = normal(step.text) if step.action == "key" else ""
    if keys in _FORBIDDEN:
        raise Blocked(f"{keys} is not allowed.")
    if element and element.password and (step.action == "type" or _types_character(keys)):
        raise Blocked("This is a password field. Type passwords yourself.")
    if keys and is_global(keys):
        return None

    if _reaches_shell(step, keys, element, window):
        if source == CLAUDE:
            raise Blocked("Claude must not use a command line.")
        kind = "Use a command line" if step.action != "click" else None
    elif _is_settings(window, url):
        kind = "Change system settings"
    elif step.action == "click":
        kind = _risk(element) if step.button == "left" else None
        if element is None and source == CLAUDE:  # Claude saw it on a screenshot, the rules see nothing there
            kind = "Unknown target"
    elif step.action == "type":
        kind = _text_risk(step.text, element, window, url)
    else:
        kind = _key_risk(keys, element, window, url)
    return f"{kind}? {_describe(step, keys, element)}{_place(window, url)}." if kind else None


def is_global(keys: str) -> bool:
    """True for keys that go to Windows, not to the program in front, and for keys that only cancel."""
    keys = normal(keys)
    return keys in _GLOBAL_KEYS or ("win" in keys.split("+") and keys not in _LAUNCHERS)


def _is_web(url: str) -> bool:
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return False
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _types_character(keys: str) -> bool:
    if not keys:
        return False
    mods, key = parse(keys)
    return set(mods) <= {"shift"} and (key not in NAMED or key == "space")


def _reaches_shell(step: Step, keys: str, element: Element | None, window: WindowInfo | None) -> bool:
    """True when the step's text or keys would arrive where Windows runs commands."""
    app, title = (window.app, norm(window.title)) if window else ("", "")
    name, is_field = (norm(element.name), element.role in _TEXT_FIELDS) if element else ("", False)
    if keys in _LAUNCHERS or app in _SHELLS:
        return True
    if is_field and name.startswith("terminal"):  # the terminal inside an editor
        return True
    if step.action == "click":
        return False
    if app == "explorer.exe":  # the Run dialog, and the address bar, which runs commands too
        return title in _RUN_TITLES or (is_field and bool(_ADDRESS_BAR.search(name)))
    # Plain words in the Start menu find an app. A command needs a sign such as / - . or \
    return app in _START_MENU and step.action == "type" and bool(re.search(r"[^\w\s]", step.text))


def _is_settings(window: WindowInfo | None, url: str) -> bool:
    app = window.app if window else ""
    return url.startswith(_SETTINGS_PAGES) or app in _SETTINGS_APPS or bool(_SETUP_APP.search(app))


def _risk(element: Element | None) -> str | None:
    """The kind of risk that the element's name shows. A click into a text field is never one."""
    if element is None or element.role in _TEXT_FIELDS:
        return None
    # An icon button can have no name but an ID such as "SendButton".
    label = element.name or re.sub(r"(?<=[a-z])(?=[A-Z])|[_-]", " ", element.automation_id)
    label = norm(label.replace("’", "'"))
    if element.role not in _BUTTONS and len(label.split()) > _MAX_WORDS:
        return None
    return next((kind for kind, words in _RISKY_RE.items() if words.search(label)), None)


def _text_risk(text: str, element: Element | None, window: WindowInfo | None, url: str) -> str | None:
    """A space or a line break in the text can press the focused button, or work like the Enter key."""
    if re.search(r"[ \r\n]", text) and (risk := _risk(element)):
        return risk
    return "Send" if re.search(r"[\r\n]", text) and _enter_sends(element, window, url) else None


def _key_risk(keys: str, element: Element | None, window: WindowInfo | None, url: str) -> str | None:
    in_field = element is not None and element.role in _TEXT_FIELDS
    chat = _is_chat(window, url)
    if keys in ("ctrl+enter", "ctrl+shift+enter") or (keys == "alt+s" and chat):
        return "Send"
    if keys in _DELETE_KEYS and not in_field and (chat or (window and window.app == "explorer.exe")):
        return "Delete"
    if keys in ("enter", "space") and (risk := _risk(element)):
        return risk
    return "Send" if keys == "enter" and _enter_sends(element, window, url) else None


def _enter_sends(element: Element | None, window: WindowInfo | None, url: str) -> bool:
    if _is_chat(window, url):
        return True
    if element is None or element.role not in _TEXT_FIELDS:
        return False
    name = norm(element.name)
    return bool(_MESSAGE_FIELD.search(name) or _RISKY_RE["Send"].search(name))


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
    what = f'{element.role} "{_short(element.name or element.automation_id)}"' if element else ""
    if step.action == "click":
        verb = {"right": "Right-click", "middle": "Middle-click"}.get(step.button, "Click")
        return f"{verb} {what or 'a point'}"
    if step.action == "type":
        return f"Type {len(step.text)} characters" + (f" into {what}" if what else "")
    return f"Press {keys}" + (f" on {what}" if what else "")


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
