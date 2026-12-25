"""One-time measurement: how to find the dialog around an element. Deleted after the run."""
import subprocess
import time

from fastcursor.win import create_desktop, windows
from fastcursor.win import uia as u

desktop = create_desktop()
desktop.start()
api = desktop.uia._api
small = desktop.uia._cache_request((u._NAME, u._TYPE, u._HWND, u._IS_DIALOG))
big = desktop.uia._dialog_cache
is_dialog = api.CreatePropertyCondition(u._IS_DIALOG, True)
raw = api.RawViewWalker


def show(what, fn):
    start = time.perf_counter()
    try:
        e = fn()
        ms = (time.perf_counter() - start) * 1000
        if not e:
            text = f"nothing {e!r}"
        else:
            text = f"name {e.CurrentName!r} type {e.CurrentControlType} hwnd {e.CurrentNativeWindowHandle} dialog {e.GetCurrentPropertyValue(u._IS_DIALOG)}"
    except Exception as error:
        ms, text = (time.perf_counter() - start) * 1000, f"{type(error).__name__} {error}"
    print(f"  {what:<44} {ms:7.2f} ms  {text}", flush=True)


def parents(e):
    for _ in range(40):
        if not e or e.GetCurrentPropertyValue(u._IS_DIALOG):
            return e
        e = raw.GetParentElementBuildCache(e, small)
    return e


def look(title, element, hwnd):
    print(title, element.CurrentName, element.CurrentControlType)
    either = api.CreateOrCondition(is_dialog, api.CreatePropertyCondition(u._HWND, hwnd))
    walk, walk_either = api.CreateTreeWalker(is_dialog), api.CreateTreeWalker(either)
    for _ in range(2):
        show("NormalizeElement", lambda: walk.NormalizeElement(element))
        show("NormalizeElementBuildCache small", lambda: walk.NormalizeElementBuildCache(element, small))
        show("NormalizeElementBuildCache big", lambda: walk.NormalizeElementBuildCache(element, big))
        show("GetParentElement dialog walker", lambda: walk.GetParentElement(element))
        show("either NormalizeElement", lambda: walk_either.NormalizeElement(element))
        show("either NormalizeElementBuildCache small", lambda: walk_either.NormalizeElementBuildCache(element, small))
        show("either NormalizeElementBuildCache big", lambda: walk_either.NormalizeElementBuildCache(element, big))
        show("raw parents one by one", lambda: parents(element))


FORM = """
Add-Type -AssemblyName System.Windows.Forms
$owner = New-Object Windows.Forms.Form; $owner.Text = 'owner'; $owner.TopMost = $true
$owner.Add_Shown({ $f = New-Object Windows.Forms.Form; $f.Text = 'modal form'; $b = New-Object Windows.Forms.Button
$b.Text = 'OK'; $f.Controls.Add($b); $f.AcceptButton = $b; $f.TopMost = $true; $f.ShowDialog($owner) })
[Windows.Forms.Application]::Run($owner)
"""


def wait(find, what):
    end = time.monotonic() + 20
    while time.monotonic() < end:
        if found := find():
            return found
        time.sleep(0.05)
    raise SystemExit(f"no {what}: {desktop.windows()}")


programs = [subprocess.Popen(["notepad.exe"])]
try:
    notepad = wait(lambda: next((w for w in desktop.windows() if w.app == "notepad.exe"), None), "notepad")
    desktop.activate(notepad)
    time.sleep(0.5)
    look("NOTEPAD EDITOR", api.GetFocusedElement(), notepad.handle)
    desktop.press("ctrl+o")
    front = wait(lambda: (f := desktop.foreground()) and f.title == "Open" and f, "open dialog")
    time.sleep(0.5)
    look("FILE DIALOG FIELD", api.GetFocusedElement(), front.handle)
    desktop.press("esc")
    programs.append(subprocess.Popen(["powershell", "-NoProfile", "-Command", FORM]))
    form = wait(lambda: next((w for w in desktop.windows() if w.title == "modal form"), None), "form")
    desktop.activate(form)
    time.sleep(0.5)
    print("class", windows.class_name(form.handle))
    look("WINFORMS MODAL BUTTON", api.GetFocusedElement(), form.handle)
finally:
    for p in programs:
        p.kill()
    desktop.close()
