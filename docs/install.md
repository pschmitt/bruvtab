# Install

BruvTab needs three parts: the command-line client, a native messaging manifest
that tells the browser where the client is, and the browser extension.

## Command-line client

```sh
uv tool install bruvtab
```

`pipx install bruvtab` works too. For Nix, see [nix.md](nix.md).

## Native messaging manifests

```sh
bruvtab install                     # Chrome (default)
bruvtab install --browser firefox   # or chromium, brave
bruvtab install --browser all       # every supported browser
```

On macOS, Chrome and Brave share one manifest.

## Browser extension

- **Firefox**:
  [Mozilla Add-ons](https://addons.mozilla.org/en-US/firefox/addon/469b5c80160a48cda84c/),
  or the signed XPI attached to each
  [GitHub release](https://github.com/pschmitt/bruvtab/releases).
- **Chrome, Chromium, Brave**:
  [Chrome Web Store](https://chromewebstore.google.com/detail/bruvtab/bkifkhiemhgpnomgdcbcbkifekkecnhk),
  or the CRX and ZIP files attached to each GitHub release, which also carries
  an update manifest for self-hosted installs.

Check the connection with `bruvtab clients`.

## Shell completions

Completions for bash and zsh come from `argcomplete`:

```sh
eval "$(register-python-argcomplete --shell bash bruvtab)"   # in ~/.bashrc
eval "$(register-python-argcomplete --shell zsh bruvtab)"    # in ~/.zshrc
```

The Nix package installs them as `share/bash-completion/completions/bruvtab` and
`share/zsh/site-functions/_bruvtab`.
