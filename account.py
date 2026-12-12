"""Which Vikunja account the active Hermes profile uses, and its settings.

Every Hermes profile has its own Vikunja account, read only through Hermes:

* **Settings** live in the profile's ``config.yaml`` under
  ``plugins.entries.vikunja.settings``. ``plugin.yaml`` declares them as
  ``config_schema``, so the Desktop app shows them as a form. The plugin reads
  them with ``ctx.get_config``, which resolves the profile being served on every
  call, also on a gateway that serves several profiles.
* **The credential** is a secret in the profile's ``.env`` (or a secret source
  such as a vault), read with ``agent.secret_scope.get_secret``: an API token
  ``VIKUNJA_API_TOKEN`` (``tk_…``, with only the permissions the agent needs), or
  the ``username`` setting plus ``VIKUNJA_PASSWORD``. A profile that names a
  username always signs in with its password, so a token inherited from a
  process environment cannot replace its own account.

Set them with ``hermes -p <profile> vikunja setup``, or by hand::

    hermes -p ops config set plugins.entries.vikunja.settings.url https://tasks.example.com
    hermes -p ops config set plugins.entries.vikunja.settings.projects "Task Board"
    # and VIKUNJA_API_TOKEN in that profile's .env

A profile without its own ``url`` setting is "not configured".
"""
from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

PLUGIN_ID = "vikunja"
KEY_ENV = "VIKUNJA_API_TOKEN"
PASSWORD_ENV = "VIKUNJA_PASSWORD"
TOOL_MODES = ("all", "read", "off")
_TRUE = ("1", "true", "yes", "on")

# Mirrors plugin.yaml's config_schema (a test keeps the two identical).
SETTINGS: Dict[str, Dict[str, Any]] = {
    "url": {"type": "str", "default": "", "label": "Vikunja URL", "required": True,
            "description": "Base URL of the Vikunja server (2.4 or later), e.g. https://tasks.example.com"},
    "username": {"type": "str", "default": "", "label": "Username",
                 "description": "The agent's Vikunja username, when signing in with a password instead of an API "
                                "token."},
    "projects": {"type": "str", "default": "", "label": "Projects",
                 "description": "Projects (titles or ids, comma-separated; sub-projects included) the agent may "
                                "read. Empty: every project its Vikunja user can see."},
    "write_projects": {"type": "str", "default": "", "label": "Writable projects",
                       "description": "Projects whose tasks the agent may create, change, move and comment on. "
                                      "Empty: the readable projects."},
    "tools": {"type": "str", "default": "all", "choices": list(TOOL_MODES), "label": "Agent tools",
              "description": "all: read and change tasks; read: read only; off: no tools."},
    "max_chars": {"type": "int", "default": 30000, "label": "Max characters",
                  "description": "Most characters returned to the agent at once."},
    "timeout": {"type": "int", "default": 30, "label": "Timeout (seconds)", "description": "Seconds per API call."},
    "ca_file": {"type": "str", "default": "", "label": "CA file",
                "description": "Absolute path to extra CA certificates (PEM) for a server with a private CA."},
    "allow_http": {"type": "bool", "default": False, "label": "Allow plain http",
                   "description": "Allow a plain-http URL that is not localhost (trusted private networks only)."},
    "audit_log": {"type": "bool", "default": True, "label": "Audit log",
                  "description": "Log every change the agent makes in the profile's plugin-data folder."},
    "api_token": {"type": "secret", "env": KEY_ENV, "label": "API token",
                  "description": "A Vikunja API token (tk_…) of the agent's user, with only the permissions it "
                                 "needs."},
    "password": {"type": "secret", "env": PASSWORD_ENV, "label": "Password",
                 "description": "Password of the username above, if not using an API token."},
}


class ConfigError(Exception):
    """The profile's Vikunja settings are missing or invalid. Safe to show."""


# --------------------------------------------------------------------------- #
# Hermes routes (bound in register(); replaceable in tests)
# --------------------------------------------------------------------------- #
_CTX: Any = None


def bind(ctx: Any) -> None:
    """Remember the plugin context, whose ``get_config`` reads this plugin's settings."""
    global _CTX
    _CTX = ctx


def _get_config(key: str) -> Any:
    getter = getattr(_CTX, "get_config", None)
    if not callable(getter):
        return None
    try:
        return getter(key, default=None)
    except Exception:  # pragma: no cover - defensive
        logger.debug("vikunja: could not read setting %s", key, exc_info=True)
        return None


_OWN_SCOPES: Dict[str, Any] = {}
_OWN_SCOPE_TTL = 60.0  # seconds; a secret source can change without ``.env`` changing


def _routed_scope(secret_scope) -> Optional[Any]:
    """The scope Hermes bound, when it belongs to a profile OTHER than the process's own; else None.

    Hermes builds a routed profile's scope from that profile's files alone, so it is the answer. The
    scope it binds for the process's own (launch) profile on a gateway serving several profiles also
    carries the launch environment, so that profile's files are read directly instead. A Hermes that
    cannot say whose scope it is keeps the scope as the answer.
    """
    scope = secret_scope.current_secret_scope()
    if scope is None:
        return None
    try:
        import hermes_constants
        stamped = secret_scope.current_secret_scope_home()
        if not stamped:
            return None
        if Path(stamped).resolve() == Path(hermes_constants.get_process_hermes_home()).resolve():
            return None
    except Exception:
        pass
    return scope


def _own_scope(secret_scope, home: Path) -> Any:
    """``home``'s own secrets (``.env``, secret sources, managed values), built by Hermes and kept for a
    short time, or until its ``.env`` changes, so a tool call does not rebuild it for every read."""
    import time
    try:
        stat = (home / ".env").stat()
        stamp = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        stamp = (-1, -1)
    now = time.monotonic()
    cached = _OWN_SCOPES.get(str(home))
    if cached is not None and cached[0] == stamp and now - cached[1] < _OWN_SCOPE_TTL:
        return cached[2]
    scope = secret_scope.build_profile_secret_scope(home)
    _OWN_SCOPES[str(home)] = (stamp, now, scope)
    return scope


def get_secret(name: str) -> Optional[str]:
    """The active profile's OWN secret, through Hermes: its ``.env``, secret sources and managed values.

    Never the process environment. Hermes' ``get_secret`` falls back to ``os.environ`` for the profile a
    process serves as its own, so ``hermes -p echo vikunja …`` run from a shell holding someone else's
    ``VIKUNJA_API_TOKEN`` would act as that account. A profile must never act as another account, so the
    plugin reads the profile's secret mapping itself: the scope Hermes installed for a routed profile, or, with
    none installed (a single-profile process such as ``hermes vikunja`` in a terminal), a fresh build of
    the profile's own scope.

    On a gateway serving several profiles, a call with no scope installed belongs to no profile:
    like Hermes' own ``get_secret`` (which raises there), it gets nothing, unless a profile home is
    explicitly bound to the current context.
    """
    try:
        from agent import secret_scope
    except Exception:  # not running inside Hermes
        return None
    try:
        scope = _routed_scope(secret_scope)
        if scope is None:
            import hermes_constants
            if secret_scope.is_multiplex_active():
                home = hermes_constants.get_hermes_home_override()
                if not home:
                    return None  # no profile to speak for: never the gateway's default profile
            else:
                home = hermes_constants.get_hermes_home()
            scope = _own_scope(secret_scope, Path(home))
        value = scope.get(name)
    except Exception:  # pragma: no cover - defensive: no secret is better than a wrong one
        logger.debug("vikunja: could not read the profile's secrets", exc_info=True)
        return None
    value = None if value is None else str(value).strip()
    return value or None


def profile_name() -> str:
    try:
        return str(getattr(_CTX, "profile_name", "") or "default")
    except Exception:  # pragma: no cover - defensive
        return "default"


def data_dir() -> Optional[Path]:
    """This plugin's data folder in the active profile (survives updates and removal)."""
    try:
        from plugins.plugin_storage import plugin_data_dir
    except Exception:
        return None
    try:
        return Path(plugin_data_dir(PLUGIN_ID))
    except Exception:  # pragma: no cover - defensive
        logger.debug("vikunja: no plugin data dir", exc_info=True)
        return None


# --------------------------------------------------------------------------- #
# The account
# --------------------------------------------------------------------------- #
@dataclass
class Account:
    profile: str
    values: Dict[str, Any] = field(default_factory=dict)
    secret: Callable[[str], Optional[str]] = field(default=lambda name: get_secret(name))

    def get(self, key: str) -> str:
        value = self.values.get(key)
        if value is None:
            value = SETTINGS.get(key, {}).get("default", "")
        if isinstance(value, (list, tuple)):
            return ",".join(str(v) for v in value)
        return str(value).strip()

    def flag(self, key: str) -> bool:
        value = self.values.get(key)
        if value is None:
            return bool(SETTINGS[key]["default"])
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in _TRUE

    @property
    def url(self) -> str:
        return self.get("url").rstrip("/")

    @property
    def username(self) -> str:
        return self.get("username")

    @property
    def read_projects(self) -> List[str]:
        return _csv(self.get("projects"))

    @property
    def write_projects(self) -> List[str]:
        return _csv(self.get("write_projects")) or self.read_projects

    @property
    def tool_mode(self) -> str:
        mode = self.get("tools").lower()
        return mode if mode in TOOL_MODES else "all"

    @property
    def max_chars(self) -> int:
        return _int(self.get("max_chars"), 30_000, 2_000, 1_000_000)

    @property
    def timeout(self) -> float:
        return float(_int(self.get("timeout"), 30, 5, 300))

    @property
    def audit_path(self) -> Optional[Path]:
        if not self.flag("audit_log"):
            return None
        folder = data_dir()
        return folder / "audit.log" if folder is not None else None

    @property
    def ca_file(self) -> Optional[str]:
        value = self.get("ca_file")
        return os.path.expanduser(value) if value else None

    @property
    def auth_kind(self) -> str:
        """``password`` when the profile names a username (an explicit choice, so an API key found in
        the environment of the process cannot override it), else ``api-token``; or ``missing``."""
        if self.username:
            return "password" if self.secret(PASSWORD_ENV) else "missing"
        return "api-token" if self.secret(KEY_ENV) else "missing"

    @property
    def has_credentials(self) -> bool:
        return self.auth_kind != "missing"

    def credentials(self) -> Dict[str, str]:
        """``{"api_token": …}`` or ``{"username": …, "password": …}``."""
        if self.username:
            password = self.secret(PASSWORD_ENV)
            if password:
                return {"username": self.username, "password": password}
        else:
            key = self.secret(KEY_ENV)
            if key:
                return {"api_token": key}
        raise ConfigError(
            f"no Vikunja credential for the Hermes profile '{self.profile}': "
            + (f"the username setting is {self.username!r}, so set {PASSWORD_ENV} in that profile's secrets"
               if self.username else f"set {KEY_ENV} in that profile's secrets (or the username setting plus "
                                     f"{PASSWORD_ENV})") + " (`hermes vikunja setup`)")

    def validate(self) -> None:
        parsed = urlparse(self.url)
        if parsed.scheme not in ("https", "http") or not parsed.hostname:
            raise ConfigError(f"the Vikunja url setting must be an http(s) URL, got {self.url!r}")
        if parsed.scheme == "http" and not (_is_local(parsed.hostname) or self.flag("allow_http")):
            raise ConfigError(
                "the Vikunja url setting uses plain http, which would send data and credentials unencrypted. "
                "Use https, or turn on allow_http for a trusted private network.")
        ca = self.ca_file
        if ca and not os.path.isabs(ca):
            raise ConfigError(f"the Vikunja ca_file setting must be an absolute path, got {ca!r}")


def _is_local(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _csv(value: str) -> List[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _int(value: str, default: int, lo: int, hi: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def resolve() -> Optional[Account]:
    """The active profile's account, or None when this profile has no Vikunja URL."""
    values = {key: _get_config(key) for key, spec in SETTINGS.items() if spec["type"] != "secret"}
    values = {k: v for k, v in values.items() if v is not None}
    if not str(values.get("url") or "").strip():
        return None
    return Account(profile_name(), values)


def require() -> Account:
    acct = resolve()
    if acct is None:
        raise ConfigError(not_configured_message())
    acct.validate()
    return acct


def not_configured_message() -> str:
    return (f"Vikunja is not configured for the Hermes profile '{profile_name()}'. Run `hermes vikunja setup` "
            f"in that profile (or set plugins.entries.vikunja.settings.url and {KEY_ENV}).")
