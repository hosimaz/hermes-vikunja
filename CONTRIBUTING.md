# Contributing

Thanks for helping. Bug reports, fixes and well-scoped features are welcome.

## Before you start

- For anything larger than a small fix, open an issue first so we can agree on
  the approach.
- **Nothing is deleted, nothing is overwritten.** No path deletes anything in
  Vikunja; every change to a task checks the version the agent read; a
  description is sent only when the agent changes it.
- **Zero core edits, documented routes only.** The plugin talks to Hermes through
  the plugin API (`ctx.register_tool`, `ctx.register_skill`,
  `ctx.register_cli_command`, `ctx.get_config`/`ctx.set_config`), reads its
  credential with `agent.secret_scope.get_secret` and keeps data in
  `plugin_data_dir()`. It never reads `.env` or other credential files itself.
  The one exception is `env_scrub.py` (see its docstring), which must stay a
  silent no-op when Hermes changes.
- **The credential stays out of everything.** No tool result, log line, error,
  command-line argument or child environment may carry it.
- **Standard library only.** Add no dependencies.
- **One account per profile.** Settings come from `ctx.get_config` and the
  credential from `get_secret`, at call time. Never cache them across calls
  (password sessions are cached per server, user and password only, in memory and in the profile's plugin-data folder).

## Running the tests

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
```

The suite never touches the network: `tests/conftest.py` runs a fake Vikunja
that models behaviour verified on real servers (2.4.0, 2.7.1, 2.8.0). When you change how
the plugin talks to Vikunja, check the real behaviour first and update the fake
to match.

Before a release, also run Hermes' own checks against a Hermes install:

```bash
hermes plugins validate /path/to/hermes-vikunja
hermes plugins doctor /path/to/hermes-vikunja --ci
```

Every behaviour change needs a test. A bug fix starts with a test that fails
without it.
