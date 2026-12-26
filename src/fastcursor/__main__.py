"""Command line: fastcursor [run | doctor | bench | get-voice]."""

from __future__ import annotations

import argparse
import logging
import os
import shutil
import sys
import traceback

from . import __version__
from .config import Settings, load
from .errors import FastcursorError

LOCK_FILE = "fastcursor.lock"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fastcursor", description="Control Windows from spoken or typed commands.")
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run", help="start in the tray (default)")
    commands.add_parser("doctor", help="check permissions, scaling, Chrome and the Claude login")
    bench = commands.add_parser("bench", help="measure this computer")
    bench.add_argument("--no-claude", action="store_true", help="skip the one Claude call")
    commands.add_parser("get-voice", help="download the speech model for voice commands (650 MB)")
    args = parser.parse_args(argv)
    if sys.stdout:
        sys.stdout.reconfigure(errors="replace")  # a window title can hold characters that a pipe cannot take
    try:
        settings = load()
        if args.command == "doctor":
            from .doctor import run_doctor

            return run_doctor(settings)
        if args.command == "bench":
            from .bench import run_bench

            return run_bench(settings, claude=not args.no_claude)
        if args.command == "get-voice":
            return _get_voice(settings)
        return _run(settings)
    except FastcursorError as e:
        _show_error(str(e))
    except Exception:
        if sys.stderr:
            raise
        _show_error(traceback.format_exc())  # without a console nobody would see the reason
    return 1


def _run(settings: Settings) -> int:
    from .app import SingleInstance, build

    lock = SingleInstance(settings.data_dir / LOCK_FILE)
    try:
        app = build(settings)
        try:
            app.start()
        except BaseException:
            app.close()
            raise
        app.run()
    finally:
        lock.release()
    _end_now()
    return 0


def _get_voice(settings: Settings) -> int:
    from .voice import download, installed

    if not installed(settings.speech_model):
        print(f"Downloading the speech model to {settings.speech_model} (650 MB)")
        try:
            download(settings.speech_model)
        except OSError as e:  # no connection, or no space
            raise FastcursorError(f"The download failed: {e}") from e
    shutil.rmtree(settings.data_dir / "speech-model", ignore_errors=True)  # the older one with 25 languages
    print("The speech model is ready.")
    return 0


def _end_now() -> None:
    """Python would first wait for calls that hang in other programs, up to 30 s, perhaps next to a game."""
    logging.shutdown()
    os._exit(0)


def _show_error(text: str) -> None:
    """The Start menu starts fastcursor without a console, so there the message needs a window."""
    if sys.stderr:
        print(text, file=sys.stderr)
        return
    from tkinter import Tk, messagebox

    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    messagebox.showerror("fastcursor", text, parent=root)
    root.destroy()


if __name__ == "__main__":
    sys.exit(main())
