"""One-time measurement: which clicks make a program silent while the dialog they open is there. Deleted after the run."""
import ctypes
import subprocess
import sys
import threading
import time
from ctypes import wintypes

from comtypes import CLSCTX_INPROC_SERVER, CoCreateInstance, CoInitializeEx

from fastcursor.win import create_desktop, windows
from fastcursor.win import input as sent
from fastcursor.win import uia as u

CLIENT = """
import sys, time
from fastcursor.win import create_desktop
d = create_desktop(); d.start()
t = time.perf_counter()
try: print("%.0f ms" % 0, d.uia._api.ElementFromHandle(int(sys.argv[1])).CurrentName, "%.0f ms" % ((time.perf_counter() - t) * 1000))
except Exception as e: print(type(e).__name__, e, "%.0f ms" % ((time.perf_counter() - t) * 1000))
import os; os._exit(0)
"""
FORMS = """
Add-Type -AssemblyName System.Windows.Forms
$f = New-Object Windows.Forms.Form; $f.Text = 'main winforms'; $f.TopMost = $true
$b = New-Object Windows.Forms.Button; $b.Text = 'Ask'; $b.SetBounds(10, 60, 100, 30); $f.Controls.Add($b)
$bar = New-Object Windows.Forms.MenuStrip; $m = $bar.Items.Add('Menu'); $f.Controls.Add($bar)
$say = { [Windows.Forms.MessageBox]::Show($f, 'Sure?', 'Question', 'OKCancel') }
$b.Add_Click($say); $m.Add_Click($say)
[Windows.Forms.Application]::Run($f)
"""
QT = """
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QMainWindow, QMessageBox, QPushButton
app = QApplication([]); w = QMainWindow(); w.setWindowTitle('main qt'); w.setWindowFlag(Qt.WindowStaysOnTopHint)
say = lambda *a: QMessageBox.question(w, 'Question', 'Sure?', QMessageBox.Ok | QMessageBox.Cancel)
b = QPushButton('Ask'); b.clicked.connect(say); w.setCentralWidget(b)
a = w.menuBar().addAction('Menu'); a.triggered.connect(say)
w.resize(300, 200); w.show(); app.exec()
"""
WPF = """
Add-Type -AssemblyName PresentationFramework
$w = New-Object Windows.Window; $w.Title = 'main wpf'; $w.Width = 300; $w.Height = 200; $w.Topmost = $true
$p = New-Object Windows.Controls.StackPanel; $w.Content = $p
$say = { [Windows.MessageBox]::Show($w, 'Sure?', 'Question', 'OKCancel') }
$b = New-Object Windows.Controls.Button; $b.Content = 'Ask'; $b.Add_Click($say); $p.Children.Add($b)
[void]$w.ShowDialog()
"""
oleacc = ctypes.WinDLL("oleacc")
desktop = create_desktop()
desktop.start()
uia = desktop.uia
api = uia._api


def timed(what, fn):
    start = time.perf_counter()
    try:
        text = fn()
    except Exception as e:
        text = f"{type(e).__name__} {e}"
    print(f"    {what:<34} {(time.perf_counter() - start) * 1000:7.1f} ms  {text}", flush=True)


def wait(title, limit=20):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if found := next((w for w in desktop.windows() if w.title == title), None):
            return found
        time.sleep(0.02)
    return None


def dialog_in_front(limit=4):
    end = time.monotonic() + limit
    while time.monotonic() < end:
        if (front := desktop.foreground()) and front.title == "Question":
            return front
        time.sleep(0.01)
    return None


def act(element, how):
    pointer = element.handle.BuildUpdatedCache(uia._click_cache)
    if how == "mouse":
        action = lambda: sent.click(*element.rect.center)
    else:
        name, method = {"expand": ("ExpandCollapse", "Expand"), "invoke": ("Invoke", "Invoke"),
                        "default": ("LegacyIAccessible", "DoDefaultAction")}[how]
        pattern = uia._pattern(pointer.GetCachedPattern, name)
        if not pattern:
            return "no pattern"
        action = getattr(pattern, method)
    done = []

    def run():
        CoInitializeEx(0)
        start = time.perf_counter()
        try:
            action()
            done.append(f"returned {(time.perf_counter() - start) * 1000:.0f}")
        except Exception as e:
            done.append(f"{type(e).__name__} {e} {(time.perf_counter() - start) * 1000:.0f}")

    threading.Thread(target=run, daemon=True).start()
    return done


def until(fn, limit=2.5):
    start = time.perf_counter()
    while time.perf_counter() - start < limit:
        if fn():
            return f"{(time.perf_counter() - start) * 1000:.0f} ms"
        time.sleep(0.002)
    return "NEVER"


def notepad_menus():
    from fastcursor.model import Target
    program = subprocess.Popen(["notepad.exe"])
    programs.append(program)
    window = None
    while not window:
        window = next((w for w in desktop.windows() if w.pid == program.pid), None)
    print("  activate", desktop.activate(window),)
    time.sleep(0.5)
    item = lambda name: desktop.find(Target(role="menuitem", name=name))
    for context in ("fresh", "after typing", "after typing again"):
        if context != "fresh":
            desktop.type_text("abc")
            time.sleep(0.2)
        for how in ("invoke", "expand", "default", "mouse"):
            edit = item("Edit")
            if not edit:
                print("  no Edit menu", desktop.foreground())
                break
            done = act(edit, how)
            opened = until(lambda: windows.popups(window.handle))
            text = f"  {context:<20} Edit by {how:<8} open after {opened} {done}"
            if opened != "NEVER":
                start = time.perf_counter()
                entry = item("Select All")
                text += f" | find {(time.perf_counter() - start) * 1000:.0f} ms"
                if entry:
                    done2 = act(entry, how if how != "expand" else "invoke")
                    text += f" | gone after {until(lambda: not windows.popups(window.handle))} {done2}"
                    start = time.perf_counter()
                    desktop.elements()
                    text += f" | read {(time.perf_counter() - start) * 1000:.0f} ms"
            print(text, flush=True)
            time.sleep(0.3)
            for _ in range(3):
                if windows.popups(window.handle):
                    desktop.press("esc")
                    time.sleep(0.1)


def fresh_client():
    CoInitializeEx(0)
    own = CoCreateInstance(api.__class__ and uia._types.CUIAutomation8._reg_clsid_, interface=uia._types.IUIAutomation2, clsctx=CLSCTX_INPROC_SERVER)
    own.ConnectionTimeout = own.TransactionTimeout = 2000
    return own


def msaa(hwnd):
    from comtypes import GUID
    from comtypes.client import GetModule
    acc = GetModule("oleacc.dll")
    pointer = ctypes.POINTER(acc.IAccessible)()
    iid = GUID("{618736E0-3C3D-11CF-810C-00AA00389B71}")
    code = oleacc.AccessibleObjectFromWindow(wintypes.HWND(hwnd), wintypes.DWORD(0xFFFFFFFC), ctypes.byref(iid), ctypes.byref(pointer))
    return f"code {code} name {pointer.accName[0]!r} children {pointer.accChildCount}"


def case(main, name, how):
    window = wait(main.title, 1)
    desktop.activate(window)
    time.sleep(0.3)
    element = next((e for e in desktop.elements() if e.name == name and e.role in ('button', 'menuitem')), None)
    if not element:
        print("  no element", name, [e.name for e in desktop.elements()])
        return
    pointer = element.handle.BuildUpdatedCache(uia._click_cache)
    hwnd = pointer.CachedNativeWindowHandle
    print(f"  {main.title} / {element.role} {name} / {how}  framework {pointer.GetCachedPropertyValue(u._FRAMEWORK)!r} hwnd {hwnd} class {windows.class_name(hwnd) if hwnd else ''!r}")
    if how == "bm_click":
        if not hwnd:
            return
        action = lambda: windows.PostMessageW(hwnd, 0xF5, 0, 0)
    elif how == "mouse":
        action = lambda: sent.click(*element.rect.center)
    else:
        pattern = uia._pattern(pointer.GetCachedPattern, "Invoke" if how == "invoke" else "LegacyIAccessible")
        if not pattern:
            print("    has no such pattern")
            return
        action = pattern.Invoke if how == "invoke" else pattern.DoDefaultAction
    start = time.perf_counter()

    def run():
        CoInitializeEx(0)
        try:
            action()
            text = "returned"
        except Exception as e:
            text = f"{type(e).__name__} {e}"
        print(f"    (the click {text} after {(time.perf_counter() - start) * 1000:.0f} ms)", flush=True)

    threading.Thread(target=run, daemon=True).start()
    dialog = dialog_in_front()
    if not dialog:
        print("    NO DIALOG")
        return
    timed("ElementFromHandle", lambda: api.ElementFromHandle(dialog.handle).CurrentName)
    timed("elements()", lambda: [e.name for e in desktop.elements()])
    timed("main window", lambda: api.ElementFromHandle(window.handle).CurrentName)
    if how == "invoke":
        timed("fresh client object", lambda: fresh_client().ElementFromHandle(dialog.handle).CurrentName)
        timed("msaa", lambda: msaa(dialog.handle))
        timed("other process", lambda: subprocess.run([sys.executable, "-c", CLIENT, str(dialog.handle)], capture_output=True, text=True, timeout=20).stdout.strip())
    windows.PostMessageW(dialog.handle, 0x10, 0, 0)
    time.sleep(0.5)
    if dialog_in_front(0.05):
        print("    the dialog did not close")
    timed("main window afterwards", lambda: api.ElementFromHandle(window.handle).CurrentName)


programs = []


def stop():
    print("time is over", flush=True)
    for p in programs:
        p.kill()
    import os
    os._exit(0)


clock = threading.Timer(140, stop)
clock.daemon = True
clock.start()
try:
    for title, command in {
        "main winforms": ["powershell.exe", "-NoProfile", "-STA", "-Command", FORMS],
        "main wpf": ["powershell.exe", "-NoProfile", "-STA", "-Command", WPF],
        "main qt": [sys.executable, "-c", QT],
    }.items():
        programs.append(subprocess.Popen(command))
        main = wait(title)
        print(title, bool(main), flush=True)
        if main:
            for name in ("Ask", "Menu"):
                for how in ("bm_click", "mouse", "default_action", "invoke"):
                    try:
                        case(main, name, how)
                    except Exception as e:
                        print("    ERROR", type(e).__name__, e, flush=True)
        programs[-1].kill()
    notepad_menus()
finally:
    for p in programs:
        p.kill()
    import os

    sys.stdout.flush()
    os._exit(0)
