"""A small window in its own process, so that the tests act on a real other program.

The test side sends one command per line and always gets the state of the window back as JSON.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time

NAMES = ("entry", "password", "button")


class TkWindow:
    """The test side."""

    def __init__(self):
        self._process = subprocess.Popen(
            [sys.executable, __file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1
        )
        self._lock = threading.Lock()  # the recorder asks from its own thread
        self.state = self.ask("state")

    def ask(self, command: str) -> dict:
        with self._lock:
            self._process.stdin.write(command + "\n")
            line = self._process.stdout.readline()
        assert line, f"the test window ended with code {self._process.poll()}"
        self.state = state = json.loads(line)
        return state

    def until(self, condition, limit_s: float = 5.0) -> dict:
        """Ask for the state until condition(state) holds. Returns the last state in any case."""
        end = time.monotonic() + limit_s
        while not condition(self.ask("state")) and time.monotonic() < end:
            time.sleep(0.01)
        return self.state

    def start_in_entry(self) -> None:
        """Click into the entry like a user, wait until the window has seen it, then empty everything."""
        from fastcursor.win import input as sent

        self.ask("clear")
        sent.click(*self.center("entry"))
        state = self.until(lambda s: s["log"] and s["focus"] == "entry")
        assert state["log"] and state["focus"] == "entry", f"no click seen: {state}, pointer at {sent.cursor()}"
        self.ask("clear")

    def center(self, name: str) -> tuple[int, int]:
        left, top, right, bottom = self.state["rects"][name]
        return (left + right) // 2, (top + bottom) // 2

    def close(self) -> None:
        self._process.stdin.close()
        self._process.wait(10)
        self._process.stdout.close()


def main() -> None:
    import tkinter as tk

    from fastcursor.win.input import set_dpi_awareness

    set_dpi_awareness()
    root = tk.Tk()
    root.title("fastcursor test window")
    root.geometry("420x260+120+90")
    root.attributes("-topmost", True)
    label = tk.Label(root, text="0")
    entry = tk.Entry(root, name="entry", font=("Segoe UI", 12))
    password = tk.Entry(root, name="password", show="*", font=("Segoe UI", 12))
    button = tk.Button(root, name="button", text="Press me", width=20, height=3)
    for widget in (label, entry, password, button):
        widget.pack(padx=10, pady=6, fill="x")

    log: list[list] = []
    root.bind_all("<Button>", lambda e: log.append(["button", e.num, e.x_root, e.y_root, e.widget.winfo_name()]))
    root.bind_all("<Double-Button-1>", lambda e: log.append(["double", e.widget.winfo_name()]))
    root.bind_all("<Key>", lambda e: log.append(["key", e.keysym]), add="+")
    root.bind_all("<MouseWheel>", lambda e: log.append(["wheel", e.delta]))

    def state() -> dict:
        focus = root.focus_get()
        return {
            "rects": {
                n: [w.winfo_rootx(), w.winfo_rooty(), w.winfo_rootx() + w.winfo_width(),
                    w.winfo_rooty() + w.winfo_height()]
                for n in NAMES for w in [root.nametowidget(n)]
            },
            "entry": entry.get(),
            "password": password.get(),
            "focus": focus.winfo_name() if focus else "",
            "log": log,
        }  # fmt: skip

    def change() -> None:
        label["text"] = str(int(label["text"]) + 1)
        button["text"] = "Press me " + label["text"]
        extra = tk.Toplevel(root)
        extra.geometry("100x50+600+90")
        root.after(20, extra.destroy)

    def clear() -> None:
        entry.delete(0, "end")
        password.delete(0, "end")
        log.clear()

    commands = {"state": lambda: None, "clear": clear, "change": change}

    def answer(command: str) -> None:
        commands[command]()
        root.update_idletasks()
        print(json.dumps(state()), flush=True)

    def read() -> None:
        for line in sys.stdin:
            root.after(0, answer, line.strip())  # tkinter hands this over to the main thread at once
        root.after(0, root.destroy)

    root.update()
    threading.Thread(target=read, daemon=True).start()
    root.mainloop()


if __name__ == "__main__":
    main()
