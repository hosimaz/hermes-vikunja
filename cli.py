"""``hermes vikunja …``: this profile's Vikunja account, from a shell.

For the operator (``setup``, ``status``) and for the agent's terminal and the
coding sub-agents it starts (Claude Code, Codex, …). It runs inside Hermes, so
the account is the one of the profile it runs under (``hermes -p <profile>
vikunja …``, or the profile whose terminal runs it), read the same way the tools
read it. The credential never appears on a command line, in output or in errors.
Long text (descriptions, comments) goes in through files.

Exit codes: 0 ok · 1 Vikunja/API error · 2 usage · 3 the task changed since you
read it · 4 not allowed by this agent's settings · 5 not configured.
"""
from __future__ import annotations

import argparse
import getpass
import json
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import account
from .client import VERSION, VikunjaError
from .ops import IF_EXISTS, ConflictError, PolicyError, Vikunja

EXIT_ERROR, EXIT_USAGE, EXIT_CONFLICT, EXIT_POLICY, EXIT_CONFIG = 1, 2, 3, 4, 5
PLUGIN_DIR = Path(__file__).resolve().parent
SUBAGENT_SKILL_DIR = PLUGIN_DIR / "subagent-skills" / "vikunja"
SUBAGENT_SKILL_NAME = "vikunja-tasks"
_MARKER = "source: hermes-vikunja"


def _emit(data: Any) -> None:
    sys.stdout.write(json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n")


def _text(path: Optional[str]) -> Optional[str]:
    if path is None:
        return None
    return sys.stdin.read() if path == "-" else Path(path).expanduser().read_text(encoding="utf-8")


def build_parser(p: Optional[argparse.ArgumentParser] = None) -> argparse.ArgumentParser:
    """The ``hermes vikunja`` command tree (on ``p``, or a standalone parser for tests)."""
    p = p or argparse.ArgumentParser(prog="hermes vikunja")
    p.description = "Vikunja tasks for this Hermes profile. Use `hermes -p <profile> vikunja …` for another profile."
    p.epilog = "Exit codes: 0 ok, 1 error, 2 usage, 3 changed since read, 4 not allowed, 5 not configured."
    sub = p.add_subparsers(dest="vikunja_command")

    sub.add_parser("setup", help="configure this profile's Vikunja account")
    s = sub.add_parser("install-subagent-skill", help="copy the sub-agent skill for Claude Code / Codex")
    s.add_argument("--dest", action="append", help="skills folder (repeatable; default ~/.claude/skills)")
    s.add_argument("--force", action="store_true", help="replace a vikunja-tasks skill this plugin did not install")
    s = sub.add_parser("status", help="server, user, projects and warnings")
    s.add_argument("--json", action="store_true")
    sub.add_parser("version")

    sub.add_parser("projects", help="projects this agent may read")
    s = sub.add_parser("board", help="a project's kanban board")
    s.add_argument("project")
    s.add_argument("--view")
    s = sub.add_parser("tasks", help="find tasks")
    s.add_argument("--query", default="")
    s.add_argument("--project")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--open", action="store_true")
    g.add_argument("--done", action="store_true")
    s.add_argument("--limit", type=int, default=50)
    s = sub.add_parser("task", help="one task in full (its `updated` is needed to change it)")
    s.add_argument("id")

    s = sub.add_parser("create", help="create a task")
    s.add_argument("--project", required=True)
    s.add_argument("--title", required=True)
    s.add_argument("--description-file", help="Markdown file ('-' = stdin)")
    s.add_argument("--priority", type=int)
    s.add_argument("--due")
    s.add_argument("--column")
    s.add_argument("--label", action="append")
    s.add_argument("--assignee", action="append")
    s.add_argument("--if-exists", choices=IF_EXISTS, default="error")

    s = sub.add_parser("update", help="change a task (needs the `updated` you read)")
    s.add_argument("id")
    s.add_argument("--base-updated", required=True)
    s.add_argument("--title")
    s.add_argument("--description-file", help="Markdown file ('-' = stdin); replaces the description")
    s.add_argument("--priority", type=int)
    s.add_argument("--due", help="YYYY-MM-DD, RFC 3339, or '' to clear")
    g = s.add_mutually_exclusive_group()
    g.add_argument("--done", action="store_true")
    g.add_argument("--reopen", action="store_true")
    for flag in ("--add-label", "--remove-label", "--add-assignee", "--remove-assignee"):
        s.add_argument(flag, action="append")

    s = sub.add_parser("move", help="move a task to another board column")
    s.add_argument("id")
    s.add_argument("--column", required=True)
    s.add_argument("--view")
    s = sub.add_parser("comment", help="comment on a task")
    s.add_argument("id")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--text")
    g.add_argument("--file", help="Markdown file ('-' = stdin)")
    return p


def run_args(args: argparse.Namespace) -> int:
    cmd = getattr(args, "vikunja_command", None) or "status"
    if cmd == "version":
        print(VERSION)
        return 0
    if cmd == "setup":
        return cmd_setup()
    if cmd == "install-subagent-skill":
        dests = [Path(d) for d in (args.dest or [str(Path.home() / ".claude" / "skills")])]
        return cmd_install_subagent_skill(dests, force=args.force)
    try:
        v = Vikunja(account.require(), via="cli")
        return _dispatch(v, cmd, args)
    except account.ConfigError as exc:
        print(f"hermes vikunja: {exc}", file=sys.stderr)
        return EXIT_CONFIG
    except PolicyError as exc:
        print(f"hermes vikunja: not allowed: {exc}", file=sys.stderr)
        return EXIT_POLICY
    except ConflictError as exc:
        print(f"hermes vikunja: {exc}", file=sys.stderr)
        return EXIT_CONFLICT
    except (VikunjaError, OSError) as exc:
        print(f"hermes vikunja: {exc}", file=sys.stderr)
        return EXIT_ERROR


def run(argv: Optional[List[str]] = None) -> int:
    """Parse and run (tests)."""
    return run_args(build_parser().parse_args(argv))


def handle(args: argparse.Namespace) -> None:
    """``hermes vikunja`` entry point. Hermes ignores a command's return value, so exit with it."""
    rc = run_args(args)
    if rc:
        sys.exit(rc)


def _dispatch(v: Vikunja, cmd: str, a: argparse.Namespace) -> int:
    if cmd == "status":
        st = v.status()
        if getattr(a, "json", False):
            _emit(st)
        else:
            for k, val in st.items():
                if isinstance(val, list):
                    val = "\n" + "\n".join(f"  - {i}" for i in val) if k == "warnings" else ", ".join(map(str, val))
                print(f"{k + ':':20} {val}")
    elif cmd == "projects":
        _emit(v.list_projects())
    elif cmd == "board":
        _emit(v.board(a.project, a.view))
    elif cmd == "tasks":
        _emit(v.search(a.query, a.project, True if a.done else (False if a.open else None), a.limit))
    elif cmd == "task":
        _emit(v.get_task(a.id))
    elif cmd == "create":
        _emit(v.create_task(a.project, a.title, _text(a.description_file) or "", a.priority, a.due, a.column,
                            a.label or [], a.assignee or [], a.if_exists))
    elif cmd == "update":
        _emit(v.update_task(a.id, a.base_updated, title=a.title, description=_text(a.description_file),
                            priority=a.priority, due_date=a.due, done=True if a.done else (False if a.reopen else None),
                            add_labels=a.add_label, remove_labels=a.remove_label, add_assignees=a.add_assignee,
                            remove_assignees=a.remove_assignee))
    elif cmd == "move":
        _emit(v.move_task(a.id, a.column, a.view))
    elif cmd == "comment":
        _emit(v.comment(a.id, a.text if a.text is not None else (_text(a.file) or "")))
    else:  # pragma: no cover - argparse rejects unknown commands
        return EXIT_USAGE
    return 0


# --------------------------------------------------------------------------- #
# setup
# --------------------------------------------------------------------------- #
def _save_secret(name: str, value: str) -> bool:
    """Store a secret in the active profile's .env with Hermes' own writer."""
    try:
        from hermes_cli.config import save_env_value
    except Exception:
        return False
    try:
        save_env_value(name, value)
        return True
    except Exception as exc:
        print(f"could not save {name}: {exc}", file=sys.stderr)
        return False


def cmd_setup() -> int:
    ctx = account._CTX
    if ctx is None or not callable(getattr(ctx, "set_config", None)):
        print("hermes vikunja setup must run inside Hermes (`hermes [-p <profile>] vikunja setup`).", file=sys.stderr)
        return EXIT_CONFIG
    print(f"Vikunja account for the Hermes profile '{account.profile_name()}'")
    print("Use a Vikunja user of the agent's own, with only the projects it needs shared with it. Best: an API")
    print("token of that user (Settings -> API Tokens) with only the permissions the agent needs.\n")
    url = input("Vikunja URL (e.g. https://tasks.example.com): ").strip().rstrip("/")
    if not url.startswith(("https://", "http://")):
        print("The URL must start with https://", file=sys.stderr)
        return EXIT_USAGE
    how = (input("Sign in with an API token or a password? [token/password] (token): ").strip().lower() or "token")
    secrets: Dict[str, str] = {}
    if how.startswith("p"):
        username = input("Username: ").strip()
        password = getpass.getpass("Password (hidden): ").strip()
        if not username or not password:
            print("A username and a password are required.", file=sys.stderr)
            return EXIT_USAGE
        ctx.set_config("username", username)
        secrets[account.PASSWORD_ENV] = password
    else:
        ctx.set_config("username", "")
        token = getpass.getpass("API token (hidden; empty keeps the current one): ").strip()
        if token:
            secrets[account.KEY_ENV] = token
    projects = input("Projects it may read (titles or ids, comma-separated; empty = all its user can see): ").strip()
    ctx.set_config("url", url)
    ctx.set_config("projects", projects)
    for name, value in secrets.items():
        if not _save_secret(name, value):
            print(f"\nSet {name} in this profile's .env yourself (or in the Desktop app's plugin settings); it was "
                  "not saved.", file=sys.stderr)
            return EXIT_CONFIG
    acct = account.resolve()
    if acct is None or not acct.has_credentials:
        print(f"No credential yet: set {account.KEY_ENV} (or the username plus {account.PASSWORD_ENV}).",
              file=sys.stderr)
        return EXIT_CONFIG
    print("\nSaved: settings in plugins.entries.vikunja.settings, the credential in this profile's .env.")
    print("To let it change only some of those projects:  hermes config set plugins.entries.vikunja.settings."
          "write_projects \"<titles>\"")
    print("Read only:  hermes config set plugins.entries.vikunja.settings.tools read")
    print("Testing...\n")
    return run(["status"])


def cmd_install_subagent_skill(dests: List[Path], force: bool = False) -> int:
    for dest in dests:
        target = dest.expanduser() / SUBAGENT_SKILL_NAME
        if target.exists():
            skill = target / "SKILL.md"
            ours = skill.exists() and _MARKER in skill.read_text(encoding="utf-8", errors="replace")
            if not ours and not force:
                print(f"{target} exists and was not installed by this plugin; leaving it alone "
                      "(re-run with --force to replace it)", file=sys.stderr)
                return EXIT_ERROR
            shutil.rmtree(target)
        shutil.copytree(SUBAGENT_SKILL_DIR, target)
        print(f"installed {target}")
    return 0
