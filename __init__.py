"""Vikunja plugin for Hermes Agent: registration.

Gives each Hermes profile its own Vikunja account: agent tools to read boards
and tasks and to create, change, move and comment on tasks under a project
allowlist, with edits checked against the version read, descriptions kept
intact, no duplicates and no deletes, and an audit log; and ``hermes vikunja …``
for the operator and the agent's coding sub-agents.

Modules (standard library only):
  * ``schemas``   — what the model reads about each tool
  * ``tools``     — the tool handlers
  * ``ops``       — operations with the plugin's rules (shared by tools and CLI)
  * ``client``    — the HTTP client (API token or session, no redirects)
  * ``account``   — the active profile's settings and credential, through Hermes
  * ``cli``       — ``hermes vikunja …``
  * ``env_scrub`` — keeps the credential out of the agent's shell
  * ``old_instructions`` — points the agent here when an older skill uses that key
"""
from __future__ import annotations

import functools
import logging
from pathlib import Path
from typing import Any, Callable

try:  # keep the credential out of the agent's shell; never block loading
    from . import env_scrub as _env_scrub  # noqa: F401
except Exception:  # pragma: no cover
    pass

from . import account, cli, old_instructions, ops  # noqa: E402
from .schemas import SCHEMAS  # noqa: E402
from .tools import TOOLS, TOOLSET  # noqa: E402

logger = logging.getLogger(__name__)

PLUGIN_DIR = Path(__file__).resolve().parent
SKILL_PATH = PLUGIN_DIR / "skills" / "vikunja" / "SKILL.md"


def _with_session(handler: Callable[..., str]) -> Callable[..., str]:
    """Record the Hermes session of each call for the audit log."""

    @functools.wraps(handler)
    def call(args: Any, **kwargs: Any) -> str:
        token = ops.set_session(str(kwargs.get("session_id") or ""))
        try:
            return handler(args, **kwargs)
        finally:
            ops._SESSION.reset(token)

    return call


def register(ctx: Any) -> None:
    account.bind(ctx)
    try:
        old_instructions.register(ctx)
    except Exception:  # a missing note must not cost the tools
        logger.warning("vikunja: could not register the note for older skills", exc_info=True)
    for name, handler, available, emoji in TOOLS:
        schema = SCHEMAS[name]
        try:
            ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=_with_session(handler),
                              check_fn=available, description=schema["description"], emoji=emoji)
        except Exception:  # one tool failing must not take the others down
            logger.warning("vikunja: could not register %s", name, exc_info=True)
    if SKILL_PATH.exists():
        ctx.register_skill("vikunja", SKILL_PATH,
                           description="Work the team's Vikunja task board: triage, create, update and move tasks.")
    ctx.register_cli_command(
        name="vikunja", help="This profile's Vikunja account: setup, status, and task commands for sub-agents",
        setup_fn=cli.build_parser, handler_fn=cli.handle,
        description="Each Hermes profile has its own Vikunja account. Use `hermes -p <profile> vikunja …` for "
                    "a named profile.")


__all__ = ["register"]
