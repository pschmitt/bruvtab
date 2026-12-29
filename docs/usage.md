# Usage

`bruvtab --help` lists all commands, `bruvtab COMMAND --help` the options of one.

## Tab IDs and output

A tab ID is `<client>.<window>.<tab>`, such as `a.123.456`. The client letter
stands for one connected browser; `bruvtab clients` shows them.

`list`, `active`, `clients` and `windows` print a table in a terminal and
tab-separated lines in a pipe, or JSON with `--json`. `query` always prints
tab-separated lines. The tab ID is the first column.

Limit a command to one browser with `--firefox`, `--chrome`, `--chromium`,
`--brave` or `--client PREFIX`.

## Commands

| Command | |
| --- | --- |
| `list` | List tabs, optionally matching title or URL fragments |
| `query` | List tabs that match filters |
| `active` | Show the active tab of each window |
| `activate` | Switch to a tab; `--focused` also raises the browser |
| `open`, `new` | Open URLs, or a Google search in a new tab |
| `navigate`, `update` | Change a tab's URL or state (pinned, muted, ...) |
| `move` | Edit the tab list in your editor to reorder, move or close tabs |
| `close` | Close tabs by ID or by filter |
| `group` | Manage native tab groups, see [tab-groups.md](tab-groups.md) |
| `text`, `html`, `words` | Print the content of tabs |
| `index`, `search` | Index tab text in SQLite and search it |
| `screenshot`, `pdf` | Capture a tab |
| `console`, `network` | Stream events of a tab |
| `clients`, `windows` | List connected browsers and their windows |

## Filters

`query` and `close` share the same filters. `+flag` matches tabs with a state,
`-flag` tabs without it:

```sh
bruvtab query +audible                         # tabs playing sound
bruvtab query -pinned -url '*.example.com'     # unpinned tabs of a site
bruvtab close --playing -url example.com       # noisy tabs of a site
```

`-url` takes a
[match pattern](https://developer.chrome.com/docs/extensions/develop/concepts/match-patterns)
and can be repeated. Scheme and path are optional: `example.com` matches every
http and https page on that host, `*.example.com` its subdomains too. In a
script, quote patterns that contain `*`.

If one of several browsers refuses a query, BruvTab prints a warning and goes on
with the others.

## Closing tabs that ask for confirmation

In Chromium-based browsers BruvTab closes tabs that show a leave-site dialog
through the extension's debugger access. Unsaved changes in such a tab are lost.
Elsewhere it warns about tabs whose closing it could not confirm.

## Page content and search

```sh
bruvtab text a.123.456        # text of a tab
bruvtab index                 # index the text of all tabs
bruvtab search 'release'      # search the index
```

## Screenshots and PDFs

```sh
bruvtab screenshot --raw > page.png                         # visible tab
bruvtab screenshot a.123.456 --full-page --raw > page.png   # Chromium only
bruvtab pdf a.123.456 -o page.pdf                           # Chromium only
```

## Console and network events

`bruvtab console TAB` and `bruvtab network TAB` print events as JSON lines until
Ctrl-C, or for `--duration SECONDS`. They need a Chromium-based browser and the
extension's debugger permission. Network events can contain credentials, such as
cookies in request headers.
