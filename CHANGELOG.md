# Changelog

Versions follow [SemVer](https://semver.org): a new tool or setting is a minor
version, a fix is a patch.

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
