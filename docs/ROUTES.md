# Route files

A route is one saved command. It is one Markdown file in the route folder, so you can read, edit, rename and delete it
in Obsidian. fastcursor sees a change at the next command. The file name is the name of the route.

Example, `search youtube.md`:

````markdown
---
command: search {query} on youtube
also:
  - youtube {query}
tags: [fastcursor]
---

Opens the results page directly. You can write anything here.

## Steps

```yaml
- navigate: https://www.youtube.com
- click: {role: edit, name: Search, in: chrome}
- type: "{query}"
  into: {role: edit, name: Search, in: chrome}
  replace: true
- key: enter
- wait_for: {role: link, name: Filters, in: chrome}
```
````

## Top of the file

| Line | Meaning |
|---|---|
| `command` | What you type. A word in braces such as `{query}` is a parameter: small letters, digits and `_`, once per command |
| `also` | Optional. More ways to say the same. Each one needs every parameter that the steps use |

All other properties are yours. (`aliases` belongs to Obsidian, so fastcursor does not use it.)
A note without `command` is ignored, and so are folders and files that start with a dot.

## Steps

The heading `## Steps` and one `yaml` block below it. Each step has one action.

| Action | Example | More keys |
|---|---|---|
| `open_app` | `open_app: Notepad` | |
| `switch_window` | `switch_window: Notepad` | |
| `navigate` | `navigate: https://example.com/?q={query}` | |
| `click` | `click: {role: button, name: Save}` | `button: right` or `middle`, `amount: 2` for a double click |
| `drag` | `drag: {role: listitem, name: a.txt}` | `to`: another element, a level of a slider such as `70%`, or a way in pixels such as `right 200` |
| `draw` | `draw: line 10 20, 60 20, 60 70` or `draw: curve ...` | `into: {window: Paint, app: mspaint.exe}`, required |
| `type` | `type: "{query}"` | `into: {...}` the field, `replace: true` clears the field first, `in` |
| `key` | `key: ctrl+shift+t` | `in` |
| `scroll` | `scroll: down` (`up`, `left`, `right`) | `amount: 5`, `into: {...}` the list or area to scroll, `in` |
| `wait_for` | `wait_for: {role: button, name: Done}` | |
| `window` | `window: close` (`minimize`, `maximize`, `restore`) | |

`in: chrome` means the page in the dedicated Chrome, `in: windows` means a Windows program. Without it, `type`, `key`
and `scroll` go to whatever is active. So start with `switch_window` or `open_app` when a route begins with one of them.
`key` has no `into`: put a `click` on the field before it.

`draw` holds the left mouse button along 2 to 60 points. Each point is two numbers in percent of the window: from the left
and from the top. `line` is straight between them, `curve` is smooth. The window should have the same size as when the
route was saved.

`click`, `drag`, `to`, `wait_for` and `into` describe an element with one or more of these keys:

| Key | Meaning |
|---|---|
| `role` | `button`, `edit`, `link`, `checkbox`, `listitem`, `menuitem`, `tab`, ... |
| `name` | The text of the button, or the label of the field. Can hold a parameter |
| `id` | The technical ID. The most reliable one when it exists |
| `window`, `app` | Window title and program, for example `notepad.exe`. `window` can hold a parameter |
| `in` | `chrome` for a page. Without it: a Windows program |
| `point` | `[0.5, 0.25]`: 50% from the left and 25% from the top of the window. Last resort, only for `click` and `into` |

## Good to know

- Put double quotes around text that starts with a brace or holds `: ` or ` #`, and between `{` and `}` also around text
  with a comma or a brace. Inside double quotes, write `\n` for a new line, `\"` for a quote and `\\` for a backslash.
- A literal `{word}` in small letters cannot be written, because it always means a parameter.
- Limits: 200 steps, 10,000 characters per text, `amount` from 1 to 100, only `http` and `https` addresses.
- A file with a mistake is not used. fastcursor names the file and the problem at startup, and at the next command
  after you changed the file.
- When you save a route again, fastcursor changes only `command`, `also` and the steps. Comments inside the steps block
  are lost, everything else stays.
