# Development

```sh
uv sync --all-extras      # set up the environment
bruvtab install --tests   # native manifest for the unpacked Chromium extension
just test-all             # all tests
```

The suites also run on their own:

```sh
just unit-test
just smoke-test
just integration-test     # needs Docker
```

[AGENTS.md](../AGENTS.md) describes the architecture and the release steps.
