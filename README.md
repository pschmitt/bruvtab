<p align="center">
  <img src="https://raw.githubusercontent.com/pschmitt/bruvtab/main/.github/logo.png" width="160" alt="BruvTab">
</p>

<p align="center">
  <a href="https://build.brkn.lol/badge/bruvtab"><img src="https://build.brkn.lol/badge/bruvtab.svg" alt="circus"></a>
  <a href="https://pypi.org/project/bruvtab/"><img src="https://img.shields.io/pypi/v/bruvtab" alt="PyPI"></a>
  <a href="https://addons.mozilla.org/en-US/firefox/addon/469b5c80160a48cda84c/"><img src="https://img.shields.io/amo/v/469b5c80160a48cda84c" alt="Mozilla Add-on"></a>
  <a href="https://chromewebstore.google.com/detail/bruvtab/bkifkhiemhgpnomgdcbcbkifekkecnhk"><img src="https://img.shields.io/chrome-web-store/v/bkifkhiemhgpnomgdcbcbkifekkecnhk" alt="Chrome Web Store"></a>
</p>

<h1 align="center">BruvTab</h1>

<p align="center">
  Control your browser's tabs from the terminal, in Firefox, Chrome, Chromium
  and Brave.
</p>

BruvTab is a command-line tool plus a browser extension. The two talk through
the browser's native messaging, so tab data stays on your machine. It is a fork
of [brotab](https://github.com/balta2ar/brotab) by Yuri Bochkarev.

## Features

- **One list for all browsers**: every tab has an ID such as `a.123.456`
  (client, window, tab) that the other commands accept.
- **Filters** by title, URL pattern and state (audible, muted, pinned, ...) for
  `query` and `close`. See [docs/usage.md](docs/usage.md).
- **Script-friendly output**: `list` prints a table in a terminal, tab-separated
  lines in a pipe and JSON with `--json`. [shell/](shell/) has `fzf` and `rofi`
  examples.
- **Bulk editing**: `bruvtab move` opens the tab list in your editor to reorder,
  move or close tabs.
- **Tab groups**: create, list, update and dissolve the browser's native groups.
  See [docs/tab-groups.md](docs/tab-groups.md).
- **Page content**: get the text, HTML or words of a tab, and search indexed
  tabs with SQLite FTS5.
- **Screenshots** of the visible tab, plus full-page screenshots and PDFs in
  Chromium-based browsers.
- **Console and network events** of a tab as JSON lines, in Chromium-based
  browsers.

## Install

```sh
uv tool install bruvtab
bruvtab install --browser all   # register BruvTab with your browsers
```

Then add the extension from
[Mozilla Add-ons](https://addons.mozilla.org/en-US/firefox/addon/469b5c80160a48cda84c/)
or the
[Chrome Web Store](https://chromewebstore.google.com/detail/bruvtab/bkifkhiemhgpnomgdcbcbkifekkecnhk).

Single browsers, signed downloads and shell completions are covered in
[docs/install.md](docs/install.md), NixOS and Home Manager in
[docs/nix.md](docs/nix.md).

## Quick start

```sh
bruvtab clients                            # connected browsers
bruvtab list                               # all tabs
bruvtab list github                        # tabs with "github" in title or URL
bruvtab activate --focused a.123.456       # switch to a tab
bruvtab open https://example.com           # open a URL
bruvtab query -url example.com             # tabs of one site
bruvtab close -url example.com             # close them
bruvtab screenshot --raw > page.png        # capture the visible tab
```

Run `bruvtab COMMAND --help` for all options of a command.

## Documentation

| Topic | |
| --- | --- |
| [Install](docs/install.md) | Native manifests, extension downloads, shell completions |
| [NixOS and Home Manager](docs/nix.md) | Flake packages and extension setup |
| [Usage](docs/usage.md) | Commands, tab IDs, filters, page content, screenshots, debugging |
| [Tab groups](docs/tab-groups.md) | Create and manage native tab groups |
| [Development](docs/development.md) | Setup and tests |
| [Privacy](PRIVACY.md) | What the extension reads and where it goes |
| [Changelog](CHANGELOG.md) | Release notes |

## Related projects

- [TabFS](https://github.com/osnr/TabFS): mounts tabs as a filesystem using FUSE
- [dudetab](https://github.com/CRImier/dudetab): collection of useful scripts on top of bruvtab
- [ulauncher-bruvtab](https://github.com/brpaz/ulauncher-bruvtab): Ulauncher extension for bruvtab
- [cmp-bruvtab](https://github.com/pschmitt/cmp-bruvtab): bruvtab completion for nvim-cmp

## License

[MIT](LICENSE)
