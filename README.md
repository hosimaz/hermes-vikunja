# Vikunja plugin for Hermes Agent

Give your [Hermes](https://github.com/NousResearch/hermes-agent) AI agent its own account on your [Vikunja](https://vikunja.io) task board. The agent reads boards and tasks, files well-written tasks without duplicates, keeps them up to date, moves them across the board and comments on progress. The coding agents it starts (Claude Code, Codex) get the same access through `hermes vikunja` commands. Every Hermes profile uses its **own** Vikunja account, and you decide which projects each agent may read and change.

> A community plugin, not affiliated with Nous Research or Vikunja.

Tested end to end against Vikunja **2.4.0, 2.7.1 and 2.8.0** (API v2, which Vikunja 2.4 introduced), and run in Hermes v0.22.5 with several profiles, both as separate processes and on one gateway serving them all. Needs Hermes **v0.22.5 or later** and Vikunja **2.4 or later**. Pure Python standard library: nothing to install.

**Contents**

- [What the agent gets](#what-the-agent-gets)
- [Set it up](#set-it-up)
- [Several agents on one machine (profiles)](#several-agents-on-one-machine-profiles)
- [Safe on a shared board](#safe-on-a-shared-board)
- [Settings](#settings)
- [Troubleshooting](#troubleshooting)

---

## What the agent gets

**Tools** (toolset `vikunja`, on by default; switch it with `hermes tools`):

| Tool | Does | Available |
|---|---|---|
| `vikunja_status` | Which server and user; which projects it may read and change; warnings. | always |
| `vikunja_list_projects` | Projects it may read, with sub-projects and whether it may change them. | always |
| `vikunja_get_board` | A board's columns, where new tasks land, the done column, and the tasks in each. | always |
| `vikunja_search_tasks` | Find tasks by words, open or done, in one project or all it may read. | always |
| `vikunja_get_task` | A task in full: Markdown description, labels, assignees, column, due date, comments, version. | always |
| `vikunja_create_task` | Create a task with priority, due date, column, labels and assignees. Refuses an open duplicate title. | `tools: all` |
| `vikunja_update_task` | Change fields, labels and assignees, checked against the version read. | `tools: all` |
| `vikunja_move_task` | Move a task to another column (into the done column marks it done). | `tools: all` |
| `vikunja_comment` | Comment on a task (Markdown). | `tools: all` |

**`hermes vikunja` commands**, for the agent's terminal and its coding sub-agents:

```bash
hermes vikunja board "Task Board"
hermes vikunja tasks --project "Task Board" --open --query login
hermes vikunja task 42                                     # note its "updated"
hermes vikunja update 42 --base-updated "<updated>" --priority 3
hermes vikunja move 42 --column Done
hermes vikunja comment 42 --file note.md
hermes vikunja create --project "Task Board" --title "…" --description-file task.md --priority 2
```

They run inside Hermes, as the profile whose terminal runs them, and read the account the same way the tools do. The credential never appears on a command line or in output.

**Two skills**:
- `skills/vikunja` teaches the agent to search before filing, write tasks people can act on, set priorities, change tasks without overwriting others, and turn chat threads into a prioritised backlog.
- `subagent-skills/vikunja` (`vikunja-tasks`) teaches coding agents the `hermes vikunja` commands.

**Commands for you**: `hermes vikunja setup | status | install-subagent-skill`.

---

## Set it up

### Step 1. A Vikunja user for the agent

Create a user for the agent and share with it only the projects it should work on (read or write, per project). The agent sees nothing else, whatever the plugin's settings say.

**Best: an API token of that user** (*Settings → API Tokens*), with only these permissions. Vikunja renamed some of them between versions:

| Group | Permissions |
|---|---|
| projects | `read_all`, `read_one`, `views_buckets`, `views_buckets_tasks`, `users_search`, and `views_buckets_tasks_update` (2.5+) or `views_buckets_tasks_get` (2.4) |
| projects_views | `read_all` |
| tasks | `read_all`, `read_one`, `create`, `update` |
| tasks_comments | `read_all`, `create` |
| tasks_labels | `create`, `delete` |
| tasks_assignees | `create`, `delete` |
| labels | `read_all` |
| other | `user` |

This is exactly what the plugin uses, checked against each version: with it every tool works, and it cannot delete tasks, comments or projects (the two `delete` permissions only take a label or an assignee off a task). For a read-only agent set `tools: read`; its token can then leave out the `create`, `update` and `delete` permissions (that smaller set was not tested separately). A token missing a permission gets `401`; the error says so.

Without a token, the plugin can sign in with the user's password. See *Passwords* under [Safe on a shared board](#safe-on-a-shared-board) for what that costs.

### Step 2. Install the plugin

```bash
hermes plugins install hosimaz/hermes-vikunja --enable
```

### Step 3. Connect the account

```bash
hermes vikunja setup
```

It asks for the URL, the token (or a username and password, hidden as you type) and the projects the agent may read; saves them; and tests the connection. Like every Hermes plugin setting, they are stored per profile:

- the settings in the profile's `config.yaml`, under `plugins.entries.vikunja.settings`;
- the credential as `VIKUNJA_API_TOKEN` (or `VIKUNJA_PASSWORD`) in the profile's `.env`, or in a secret source such as Bitwarden or 1Password (`hermes secrets`).

The Hermes Desktop app shows the same settings as a form under **Settings → Plugins → Vikunja**. To let the agent change only some of the projects it reads, set `write_projects`; for a read-only agent, `tools: read`.

### Step 4. Let coding agents use it (optional)

```bash
hermes vikunja install-subagent-skill      # the skill into ~/.claude/skills/vikunja-tasks
```

### Step 5. Restart and try

```bash
hermes gateway restart
```

Ask the agent: *"What's in the Doing column, and what's the oldest urgent task?"*

---

## Installing and updating

Let Hermes install the plugin, so it knows where the plugin came from. Install it without `--ref`: it then follows this repository, and `update` moves it to the latest version.

```bash
hermes plugins install hosimaz/hermes-vikunja --enable
hermes plugins check-updates
hermes plugins update vikunja
```

Restart the gateway after installing or updating (`hermes gateway restart`).

- **Run the latest version.** Only the latest release is supported; [CHANGELOG.md](CHANGELOG.md) says what each one changed.
- **Installed earlier with `--ref` or from a pack file?** That install is pinned, and `update` leaves it alone. Reinstall it once without `--ref`, and it follows the repository from then on: `hermes plugins install hosimaz/hermes-vikunja --force --enable`.
- **Per profile:** Hermes installs into the profile it runs for and tracks the version there. Add `-p <profile>` to each command for every profile that should have the plugin.
- **A folder you copied or symlinked** into `plugins/` loads, but Hermes does not track it and will not install over it: delete the copy or link first, then install. For a git clone you made yourself, `hermes plugins adopt vikunja` starts tracking it.

---

## Several agents on one machine (profiles)

Every Hermes profile is a separate agent with its own Vikunja account:

- **Own settings:** settings from that profile's `config.yaml`, the credential from that profile's secrets, both read through Hermes (`ctx.get_config` and `get_secret`).
- **No borrowing:** a profile without its own `url` setting is "not configured". On a gateway serving several profiles, a profile never sees the credential of the profile that started the gateway. A profile that names a `username` always signs in with its own password, so a token that happens to be in the environment cannot replace its account.
- **Right account per request:** each tool call uses the account of the profile it runs for. Password sessions are kept per server, user and password, so two profiles never share one.
- **Same for sub-agents:** each terminal command runs as the served profile.
- **Separate scopes and logs:** each profile has its own projects and audit log (in that profile's `plugin-data/vikunja/`).

Checked on Hermes v0.22.5 with the gateway's own profile switching, against Vikunja 2.4.0, 2.7.1 and 2.8.0: an API-token profile and a password profile each acted only as their own user and within their projects; a third, unconfigured profile got "not configured" although the gateway's environment held another user's token; and no profile's shell saw a credential.

```bash
hermes -p ops plugins install hosimaz/hermes-vikunja --enable
hermes -p ops vikunja setup
```

The credential is only ever read from the profile itself: its `.env`, its secret sources and administrator-managed values. A `VIKUNJA_API_TOKEN` that happens to be in the process environment (an exported variable, a systemd `Environment=` line, another agent's shell) is never used, so a profile cannot act as someone else's account by accident.

---

## Safe on a shared board

What we found on real Vikunja 2.7.1, and what the plugin does about it:

| Risk | What the plugin does |
|---|---|
| The agent overwrites someone's edit | Changing a task needs the `updated` value the agent read; if the task changed since, the change is refused. Vikunja ignores `If-Match` (a stale one still overwrote), so the plugin compares just before writing: a change landing within that one request can still be lost, and `updated` has one-second resolution, so two edits within the same second look alike. |
| A small edit mangles a description | Vikunja stores descriptions as HTML and converts Markdown both ways, dropping what Markdown cannot express (an underline, for example). A `PATCH` that carries the Markdown header rewrites the description even when it does not change it. The plugin sends that header only when the agent changes the description, so a title, priority or label change leaves it untouched (checked byte for byte). When the agent does rewrite a description, it sends the Markdown it read plus its edit: formatting Markdown cannot express is lost then. |
| Duplicate tasks | Creating refuses a second open task with the same title in the project unless asked; the skill teaches searching for near-duplicates first. |
| Lost work | Nothing is deleted: no tool deletes tasks, comments, labels, columns or projects. Done tasks are moved, not removed. |
| The agent changes tasks it should not | Vikunja's sharing first (the agent's user sees only what is shared with it). Then `projects` and `write_projects` (sub-projects included), checked for every task, also when it is addressed by id. `tools: read` makes the agent read-only. |
| The wrong person is assigned | Vikunja's member search returns every member whatever the search text; the plugin assigns only on an exact username or name. Labels must already exist (the agent cannot invent them). |
| A failure looks like success | Every failure is an error with a kind. A change the server did not confirm is reported as "may have been applied" and never retried blindly; a refused request (429) is retried. |
| The credential leaks | Read only through Hermes' secret store; never in tool results, errors or command lines; out of the agent's shell (see below); never sent after a redirect. Plain http only for localhost unless allowed. |
| A due date lands on the wrong day | A bare date (`2026-12-24`) is stored as noon in the agent user's Vikunja timezone (its *Settings → General* timezone; UTC if the token may not read the user), so it shows on that day for anyone within twelve hours of it. Midnight UTC, what Vikunja itself stores for a bare date, shows as the day before west of UTC. |
| Instructions hidden in tasks | Task titles, descriptions and comments are marked as untrusted data, and size-capped. |
| No record of what the agent did | Every create, change, move, label, assignment and comment is logged (JSON lines, per profile) with the profile and the Hermes session that asked, or the platform and user when run from a shell. |

**Passwords.** Vikunja allows about ten sign-ins a minute from one address, and every agent on a machine shares that address. Its sessions last about ten minutes. With a password, the plugin keeps the session in memory and in the profile's `plugin-data/vikunja/session.json` (readable only by you, tied to the server, user and password), so the agent's terminal commands reuse one sign-in; it never retries wrong credentials, and waits once when the rate limit refuses a sign-in. An API token needs none of this and can be revoked on its own: prefer it. Two-factor sign-in is not supported; use a token for such accounts.

**Keeping the credential out of the agent's shell** uses a Hermes internal: Hermes hides its own secrets from the commands the agent runs but has no public way yet for a plugin to add its own, so the plugin adds `VIKUNJA_API_TOKEN` and `VIKUNJA_PASSWORD` to Hermes' list. It works with plugins running inside Hermes (the default). With `plugins.isolation: host` it cannot, and `vikunja_status` warns. The shell runs as the same computer user and could read the profile's files: this keeps the credential out of casual output, it is not a wall. Skills from before the plugin that call Vikunja with `VIKUNJA_API_TOKEN` or `VIKUNJA_PASSWORD` from the terminal therefore fail. The plugin tells the agent so when it opens such a skill or runs such a command; to clean up for good, remove those skills from the profile's `skills/` folder, or point them at the `vikunja_*` tools.

**On a gateway serving several profiles** that list is shared by the whole gateway: once any profile loads the plugin, the names are hidden from every profile's shell, including the one that started the gateway. If that profile still has tools that read them from the environment, set `HERMES_PLUGINS_SHELL_SCRUB=off` in the gateway's environment *before* enabling the plugin (with systemd, a drop-in such as `~/.config/systemd/user/hermes-gateway.service.d/20-plugins.conf` containing `[Service]` and `Environment=HERMES_PLUGINS_SHELL_SCRUB=off`, then `systemctl --user daemon-reload` and a gateway restart).

---

## Settings

Per profile, under `plugins.entries.vikunja.settings` in that profile's `config.yaml` (`hermes [-p <profile>] config set plugins.entries.vikunja.settings.<name> <value>`, or the Desktop app's plugin settings). Only `url` and a credential are required.

| Setting | Default | Meaning |
|---|---|---|
| `url` | — | Vikunja's address, e.g. `https://tasks.example.com`. |
| `username` | — | The agent's username, when signing in with a password instead of a token. |
| `projects` | all | Projects (titles or ids, comma-separated; sub-projects included) the agent may read. |
| `write_projects` | `projects` | Projects whose tasks it may create, change, move and comment on. |
| `tools` | `all` | `all`, `read` or `off`. |
| `max_chars` | `30000` | Most characters returned at once. |
| `timeout` | `30` | Seconds per API call. |
| `ca_file` | — | Absolute path to extra CA certificates (PEM) for a private CA. |
| `allow_http` | `false` | Allow plain http for a non-local address (trusted private network only). |
| `audit_log` | `true` | Log changes to `plugin-data/vikunja/audit.log` in the profile's folder. |

Secrets: `VIKUNJA_API_TOKEN`, or `VIKUNJA_PASSWORD` together with the `username` setting.

---

## Troubleshooting

- **`Vikunja is not configured for the Hermes profile '…'`**: run `hermes -p <profile> vikunja setup` for that profile.
- **`HTTP 401 … lacks the permission`** with a token: add the missing permission (table above) or make a new token.
- **`HTTP 403`**: the project is not shared with the agent's user, or only for reading.
- **`refused: task … changed since you read it`**: read it again and re-apply the change.
- **`signing in … refused by its rate limit`**: wait a minute, or switch to an API token.
- **`… did not return JSON … Vikunja 2.4 or later is needed`**: the server is older than 2.4 (no API v2).
- **Tools missing after setup**: restart the gateway; check `hermes plugins list` and `hermes tools`.

---

## Development

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
python -m pytest
hermes plugins validate . && hermes plugins doctor . --ci    # Hermes' own checks
```

The suite runs against a fake Vikunja that models the behaviour verified on real servers, and a stand-in for Hermes' per-profile settings and secrets; it never touches the network. See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

GNU General Public License v3.0 only (GPL-3.0-only), see [LICENSE](LICENSE) and [NOTICE](NOTICE).
