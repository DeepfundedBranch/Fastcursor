"""One-time measurement: cost of the dialog conditions. Deleted after the run."""
import os
import statistics
import subprocess
import sys
import threading
import time

from fastcursor.win import create_desktop
from fastcursor.win import uia as u

threading.Timer(60, os._exit, (0,)).start()
desktop = create_desktop()
desktop.start()
new = desktop.uia
subprocess.Popen(["notepad.exe"])
subprocess.Popen(["explorer.exe", "C:\\Windows"])
time.sleep(5)


def old():
    """The same object with the conditions and properties from before."""
    me = object.__new__(u.Uia)
    me.__dict__.update(new.__dict__)
    read = u._READ
    u._READ = (*u._READ_FAST, u._VALUE, u._IS_DIALOG)
    me._cache = me._cache_request(u._READ)
    u._READ = read
    dialog = me._is(u._IS_DIALOG, True)
    actionable = me._any(*(me._is(u._TYPE, u.CONTROL_TYPES[r]) for r in sorted(u.INTERACTIVE)), me._is(u._FOCUSABLE, True), me._is(u._CAN_INVOKE, True))
    me._listed = me._all(me._visible, me._any(actionable, dialog))
    return me


before = old()
new_check = u._marks_dialog
for window in desktop.windows():
    if window.app not in ("notepad.exe", "explorer.exe"):
        continue
    desktop.activate(window)
    time.sleep(0.5)
    times = {"old": [], "new": []}
    for _ in range(30):
        for name, reader in (("old", before), ("new", new)):
            u._marks_dialog = new_check if name == "new" else (lambda p: p.GetCachedPropertyValue(u._IS_DIALOG))
            s = time.perf_counter()
            found = reader.elements(window, desktop._layers(window), False)
            times[name].append((time.perf_counter() - s) * 1000)
    print(window.app, len(found), "elements", {k: (round(statistics.median(v), 1), round(max(v), 1)) for k, v in times.items()}, flush=True)
sys.stdout.flush()
os._exit(0)
