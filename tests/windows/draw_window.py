"""A small drawing program in its own process. It is slow on purpose, and prints each stroke as a line of JSON."""

from __future__ import annotations

import json
import sys
import time
import tkinter as tk

from fastcursor.win.input import set_dpi_awareness


def main(delay: float) -> None:
    set_dpi_awareness()
    root = tk.Tk()
    root.title("fastcursor drawing")
    root.geometry("700x500+100+80")
    canvas = tk.Canvas(root, bg="white", highlightthickness=0)
    canvas.pack(fill="both", expand=True)
    points: list[tuple[int, int]] = []

    def begin(event) -> None:
        points[:] = [(event.x_root, event.y_root)]

    def move(event) -> None:
        points.append((event.x_root, event.y_root))
        time.sleep(delay)
        places = [(x - canvas.winfo_rootx(), y - canvas.winfo_rooty()) for x, y in points[-2:]]
        canvas.create_line(places, width=3)

    canvas.bind("<Button-1>", begin)
    canvas.bind("<B1-Motion>", move)
    canvas.bind("<ButtonRelease-1>", lambda event: print(json.dumps(points), flush=True))
    root.mainloop()


if __name__ == "__main__":
    main(float(sys.argv[1]))
