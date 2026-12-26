# fastcursor

Controls the mouse and keyboard of one Windows 11 PC from typed commands, as fast as possible. For personal use.

A hotkey opens a command box. For each command, fastcursor tries in this order:

1. a **built-in command** (open an app, switch window, scroll, shortcuts),
2. a **saved route**, for example `search {query} on youtube`,
3. **Claude**, through your own Claude Code login. After a success you can save the steps as a route, so the next time
   needs no Claude call.

- [HOME.md](HOME.md): set it up on your PC
- [docs/ROUTES.md](docs/ROUTES.md): the route file format
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it is built
- [DECISIONS.md](DECISIONS.md): decisions and assumptions

## Development

```
uv venv --managed-python --python 3.13 && uv pip install -e .[dev]
pytest                    # on Linux: shared logic, Chrome and the interface (needs a display, for example xvfb-run)
```

The Windows tests run in GitHub Actions, only for commits whose message contains `[windows]`.
