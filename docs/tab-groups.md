# Tab groups

`bruvtab group` manages the browser's native tab groups. The extension needs the
`tabGroups` permission for it; Chromium may ask you to accept that permission
when the extension updates.

```sh
bruvtab group create --title Reading --color blue a.123.456 a.123.789
bruvtab group list --json
bruvtab group update a.123.42 --collapsed
bruvtab group ungroup a.123.456 a.123.789
```

Use tab IDs from `bruvtab list` or `bruvtab query`, and use group IDs from
`bruvtab group list`. `group create` and `group ungroup` also accept tab IDs
from stdin. Specify `--per-window` for input spanning multiple windows.

```sh
bruvtab query -url 'https://chatgpt.com/*' | cut -f1 | \
  bruvtab group create --title ChatGPT --per-window --dry-run
```

Each group is created within its own window. Creation protects pinned tabs,
split views, and tabs already in a group. Select a tab outside a group
before collapsing it. If naming fails after creation, use the reported
group ID with `group update` to finish the operation.
