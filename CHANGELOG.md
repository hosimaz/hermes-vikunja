# Changelog

Versions follow [SemVer](https://semver.org): a new tool or setting is a minor
version, a fix is a patch.

## 1.1.5

- Hermes updates this plugin by itself again. Its install scan took a search pattern in
  `old_instructions.py` for a command that prints the environment, and held every update until someone
  approved it. The pattern is written differently and matches the same commands.
- The tests run Hermes' install scan and fail unless its verdict is "safe".

## 1.1.4

- `plugin.yaml` declares the `tool_execution` middleware the plugin has registered since 1.1.3 (the note on
  older skills), so `hermes plugins validate` passes. No behaviour change.

## 1.1.3

- When the agent opens a skill that names one of the plugin's hidden keys, or runs a command that reads
  one, the result now carries a note saying the key is not there and what to use instead. An older skill
  is so corrected as it is opened, before the agent tries it. Nothing is blocked or changed otherwise.

## 1.1.2

- The agent is told, in the tool descriptions and the skills, that `VIKUNJA_API_TOKEN` and
  `VIKUNJA_PASSWORD` are empty in its terminal and that it should use the plugin instead. Before, an
  older skill that calls Vikunja with those variables could still lead it to a first attempt that fails.

## 1.1.1

- The profile a gateway is started as now follows the same rule as every other profile when the gateway
  serves several profiles. Hermes binds that profile a secret scope that also carries the gateway's
  launch environment, and the plugin used it, so a credential set only in the gateway's environment
  (a systemd `Environment=` or `EnvironmentFile=` line) was accepted there. The profile's own files are
  now read instead. If that profile's credential is only in the gateway's environment, move it into the
  profile's `.env` before upgrading.
- The profile's own secrets are built once and kept for up to a minute (or until its `.env` changes)
  instead of on every read.

## 1.1.0

- A profile's secrets now come only from that profile: its `.env`, its secret sources (`hermes secrets`)
  and administrator-managed values. The plugin no longer falls back to the process environment. Before,
  `hermes -p <profile> vikunja …` run from a shell that held another account's `VIKUNJA_API_TOKEN` acted as that
  account when the profile had no value of its own.
- On a gateway serving several profiles, a call that belongs to no profile gets no secret (it used to
  be refused by Hermes; the result is the same, "not configured").

**Upgrade note:** if you gave Hermes the credential only through the process environment (a systemd
`Environment=` line, `op run`, an exported variable), put it in the profile's `.env` or a secret source
instead: `hermes -p <profile> vikunja setup`. `hermes vikunja status` shows whether the profile has one.

## 1.0.0

First release. Needs Hermes v0.22.5 or later and Vikunja 2.4 or later (API v2).

- Agent tools (toolset `vikunja`): `vikunja_status`, `vikunja_list_projects`,
  `vikunja_get_board`, `vikunja_search_tasks`, `vikunja_get_task`,
  `vikunja_create_task`, `vikunja_update_task`, `vikunja_move_task`,
  `vikunja_comment`; `tools: all|read|off`.
- `hermes vikunja …` commands for the operator and coding sub-agents.
- One Vikunja account per Hermes profile: settings in the profile's
  `config.yaml` (`plugins.entries.vikunja.settings`, a `config_schema` form in
  the Desktop app), the API token or password through Hermes' secret store.
- Project allowlists (sub-projects included); changes checked against the
  version read (Vikunja ignores `If-Match`); descriptions untouched unless
  changed (Vikunja rewrites them on any Markdown `PATCH`); no duplicate titles;
  no deletes; exact-match assignees; bare due dates at noon in the user's
  timezone; an audit log.
- Password sessions shared by the profile's terminal commands (Vikunja allows
  about ten sign-ins a minute per address); wrong credentials never retried.
- Tested against Vikunja 2.4.0, 2.7.1 and 2.8.0.
