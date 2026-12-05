"""Vikunja operations with the plugin's rules. Shared by the agent tools and ``hermes vikunja``.

* **Scope.** Vikunja's own permissions come first (the agent's user sees only
  projects shared with it). On top of them, ``projects`` limits which projects
  the agent may read and ``write_projects`` (default: the same) which it may
  change; sub-projects are included. Every task is checked against its own
  project, also when it is addressed by id.
* **No lost edits.** Changing a task needs the ``updated`` value the agent read;
  if the task changed since, the change is refused. Vikunja ignores ``If-Match``
  (checked on 2.7.1), so the plugin compares just before writing: a change
  landing within that one request can still be lost.
* **Descriptions stay intact.** Vikunja stores descriptions as HTML and converts
  Markdown both ways, losing what Markdown cannot express. The Markdown header is
  sent only when the agent changes the description, so a title or priority change
  never rewrites it.
* **No duplicates, no deletes.** Creating refuses a second open task with the
  same title in the project unless asked; labels must already exist; nothing is
  ever deleted (done tasks are moved, not removed).
* **Audit.** Every change is logged (JSON lines, in the profile's plugin-data
  folder) with the profile and session.
"""
from __future__ import annotations

import contextvars
import datetime as _dt
import json
import os
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Set

from . import account as _account
from . import env_scrub
from .account import Account, ConfigError, profile_name
from .client import VikunjaClient, VikunjaError

IF_EXISTS = ("error", "new")
_ZERO_DATE = "0001-01-01T00:00:00Z"
_LIST_CAP = 100
_PER_BUCKET = 25
_DESC_CHARS = 20_000
_COMMENTS = 20
_COMMENT_CHARS = 3_000


class PolicyError(Exception):
    """The plugin's settings or rules do not allow this. Safe to show."""


class ConflictError(Exception):
    """The task changed since it was read."""


_SESSION: contextvars.ContextVar[str] = contextvars.ContextVar("vikunja_session", default="")


def set_session(session_id: str) -> contextvars.Token:
    """The Hermes session a tool call belongs to (tool handlers receive it as ``session_id``)."""
    return _SESSION.set(session_id or "")


def requester() -> Dict[str, str]:
    """Who asked: the profile and the Hermes session (its transcript names the person).
    From a shell, Hermes also exports the session's platform and user."""
    out: Dict[str, str] = {"profile": profile_name()}
    session = _SESSION.get()
    if session:
        out["session"] = session
    for name in ("HERMES_SESSION_PLATFORM", "HERMES_SESSION_USER_NAME", "HERMES_SESSION_USER_ID",
                 "HERMES_SESSION_CHAT_ID", "HERMES_SESSION_ID"):
        value = os.environ.get(name, "")
        if value:
            out[name.replace("HERMES_SESSION_", "").lower() or "session"] = value
    return out


def _now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds")


def _date(value: Any) -> Optional[str]:
    """Vikunja's zero date means "none"."""
    if not value or str(value).startswith("0001-01-01"):
        return None
    return str(value)


def parse_due(value: Any, timezone: str = "") -> str:
    """``YYYY-MM-DD`` or an RFC 3339 time; "" or "none" clears it.

    A bare date is stored as noon in ``timezone`` (the user's Vikunja timezone):
    midnight UTC would show as the previous day to anyone west of UTC."""
    text = "" if value is None else str(value).strip()
    if text.lower() in ("", "none", "null", "clear"):
        return _ZERO_DATE
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        try:
            day = _dt.date.fromisoformat(text)
        except ValueError:
            raise PolicyError(f"due_date {text!r} is not a real date") from None
        tz: Any = _dt.timezone.utc
        if timezone and timezone.upper() not in ("UTC", "GMT"):
            try:
                from zoneinfo import ZoneInfo
                tz = ZoneInfo(timezone)
            except Exception:
                tz = _dt.timezone.utc
        return _dt.datetime(day.year, day.month, day.day, 12, 0, tzinfo=tz).isoformat()
    try:
        _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise PolicyError(f"due_date must be a date (YYYY-MM-DD) or a date and time (RFC 3339), got {text!r}") from None
    return text


def _priority(value: Any) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = -1
    if not 0 <= number <= 5:
        raise PolicyError("priority must be 0 (unset), 1 low, 2 medium, 3 high, 4 urgent or 5 do now")
    return number


def _cut(text: Any, limit: int) -> str:
    text = "" if text is None else str(text)
    return text if len(text) <= limit else text[:limit] + f"\n… [cut: {len(text) - limit} more characters]"


def _lower(items: Iterable[Any]) -> Set[str]:
    return {str(i).strip().lower() for i in items if str(i).strip()}


class Vikunja:
    def __init__(self, acct: Account, client: Optional[VikunjaClient] = None, *, via: str = "tool"):
        self.acct = acct
        folder = _account.data_dir()
        self.client = client or VikunjaClient(acct.url, acct.credentials(), timeout=acct.timeout,
                                              ca_file=acct.ca_file,
                                              session_file=folder / "session.json" if folder else None)
        self.via = via
        self._projects: Optional[Dict[int, Dict[str, Any]]] = None
        self._tz: Optional[str] = None

    # ------------------------------------------------------------------ scope
    def projects(self) -> Dict[int, Dict[str, Any]]:
        """Every project this Vikunja user can see, archived ones included (cached for this call)."""
        if self._projects is None:
            items = self.client.pages("/projects", {"is_archived": "true"})
            self._projects = {p["id"]: p for p in items if isinstance(p.get("id"), int) and p["id"] > 0}
        return self._projects

    def _ids(self, refs: List[str]) -> Optional[Set[int]]:
        """Project ids named by ``refs`` (titles or ids) and all their sub-projects; None = no limit."""
        if not refs:
            return None
        wanted = _lower(refs)
        found = {pid for pid, p in self.projects().items()
                 if str(pid) in wanted or str(p.get("title", "")).strip().lower() in wanted}
        children: Dict[int, List[int]] = {}
        for pid, p in self.projects().items():
            children.setdefault(int(p.get("parent_project_id") or 0), []).append(pid)
        stack = list(found)
        while stack:
            for child in children.get(stack.pop(), []):
                if child not in found:
                    found.add(child)
                    stack.append(child)
        return found

    def _allowed(self, project_id: Any, write: bool) -> bool:
        ids = self._ids(self.acct.write_projects if write else self.acct.read_projects)
        return ids is None or int(project_id or 0) in ids

    def _scope_note(self, write: bool) -> str:
        refs = self.acct.write_projects if write else self.acct.read_projects
        return ("write_projects: " if write else "projects: ") + ", ".join(refs)

    def project(self, ref: Any, write: bool = False) -> Dict[str, Any]:
        text = str(ref or "").strip()
        if not text:
            raise PolicyError("project is required (a title or an id; see vikunja_list_projects)")
        matches = [p for pid, p in self.projects().items()
                   if text == str(pid) or text.lower() == str(p.get("title", "")).strip().lower()]
        if not matches:
            raise PolicyError(f"no project {text!r} visible to this Vikunja user (see vikunja_list_projects)")
        if len(matches) > 1:
            raise PolicyError(f"{len(matches)} projects are called {text!r}: use the id ("
                              + ", ".join(str(p["id"]) for p in matches) + ")")
        p = matches[0]
        if not self._allowed(p["id"], write):
            what = "change" if write else "read"
            raise PolicyError(f"project {p.get('title')!r} is not one this agent may {what} ({self._scope_note(write)})")
        return p

    def _check_task(self, task: Dict[str, Any], write: bool) -> None:
        if not self._allowed(task.get("project_id"), write):
            what = "change" if write else "read"
            raise PolicyError(f"task {task.get('id')} is in a project this agent may not {what} "
                              f"({self._scope_note(write)})")

    def _task(self, task_id: Any, write: bool = False, markdown: bool = True) -> Dict[str, Any]:
        tid = _int_id(task_id)
        task = self.client.call("GET", f"/tasks/{tid}",
                                query={"format": "markdown" if markdown else "html", "expand": ["buckets"]})
        self._check_task(task, write)
        return task

    # ------------------------------------------------------------------ helpers
    def _timezone(self) -> str:
        """The user's Vikunja timezone ("" when the user cannot be read, e.g. a token without other → user)."""
        if self._tz is None:
            try:
                self._tz = str(((self.client.call("GET", "/user") or {}).get("settings") or {}).get("timezone") or "")
            except VikunjaError:
                self._tz = ""
        return self._tz

    def _due(self, value: Any) -> str:
        text = "" if value is None else str(value).strip()
        return parse_due(text, self._timezone() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text) else "")

    def _compact(self, t: Dict[str, Any]) -> Dict[str, Any]:
        out: Dict[str, Any] = {"id": t.get("id"), "ref": t.get("identifier"), "title": t.get("title"),
                               "priority": t.get("priority"), "done": bool(t.get("done"))}
        if _date(t.get("due_date")):
            out["due"] = _date(t.get("due_date"))
        if t.get("labels"):
            out["labels"] = [x.get("title") for x in t["labels"]]
        if t.get("assignees"):
            out["assignees"] = [x.get("username") for x in t["assignees"]]
        return out

    def _kanban(self, project_id: int, view: Any = None) -> Dict[str, Any]:
        data = self.client.call("GET", f"/projects/{project_id}/views")
        views = data.get("items") if isinstance(data, dict) else data
        boards = [v for v in views or [] if v.get("view_kind") == "kanban"]
        if view not in (None, ""):
            text = str(view).strip().lower()
            boards = [v for v in boards if text in (str(v.get("id")), str(v.get("title", "")).strip().lower())]
        if not boards:
            raise PolicyError("this project has no kanban view" + (f" called {view!r}" if view else ""))
        return boards[0]

    def _buckets(self, project_id: int, view_id: int) -> List[Dict[str, Any]]:
        data = self.client.call("GET", f"/projects/{project_id}/views/{view_id}/buckets")
        return (data.get("items") if isinstance(data, dict) else data) or []

    def _bucket(self, project_id: int, kanban: Dict[str, Any], ref: Any) -> Dict[str, Any]:
        buckets = self._buckets(project_id, kanban["id"])
        text = str(ref).strip().lower()
        for b in buckets:
            if text in (str(b.get("id")), str(b.get("title", "")).strip().lower()):
                return b
        raise PolicyError(f"no column {ref!r} on this board; it has: " + ", ".join(str(b.get("title")) for b in buckets))

    def _labels(self, names: List[str]) -> List[Dict[str, Any]]:
        out = []
        for name in names:
            data = self.client.call("GET", "/labels", query={"s": name})
            items = (data.get("items") if isinstance(data, dict) else data) or []
            match = [x for x in items if str(x.get("title", "")).strip().lower() == str(name).strip().lower()]
            if not match:
                raise PolicyError(f"no label {name!r} (labels are not created by the agent; "
                                  f"close matches: {', '.join(x.get('title', '') for x in items[:8]) or 'none'})")
            out.append(match[0])
        return out

    def _users(self, project_id: int, names: List[str]) -> List[Dict[str, Any]]:
        out = []
        for name in names:
            data = self.client.call("GET", f"/projects/{project_id}/users/search", query={"s": name})
            items = (data.get("items") if isinstance(data, dict) else data) or []
            key = str(name).strip().lstrip("@").lower()
            match = [u for u in items if key in (str(u.get("username", "")).lower(), str(u.get("name", "")).lower())]
            if not match:
                raise PolicyError(f"no user {name!r} in this project's members (exact username or name)")
            out.append(match[0])
        return out

    # ------------------------------------------------------------------ reads
    def list_projects(self) -> List[Dict[str, Any]]:
        titles = {pid: p.get("title") for pid, p in self.projects().items()}
        readable = [(pid, p) for pid, p in sorted(self.projects().items()) if self._allowed(pid, False)]
        out = []
        for pid, p in readable:
            permission = p.get("max_permission")
            if permission is None and len(readable) <= 30:  # lists leave it out; a single read has it
                permission = (self.client.call("GET", f"/projects/{pid}") or {}).get("max_permission")
            entry: Dict[str, Any] = {"id": pid, "title": p.get("title")}
            if permission is not None:
                entry["your_permission"] = {0: "read", 1: "write", 2: "admin"}.get(int(permission), permission)
            entry["can_change"] = (self._allowed(pid, True) and not p.get("is_archived")
                                   and (permission is None or int(permission) >= 1))
            if p.get("parent_project_id"):
                entry["parent"] = titles.get(p["parent_project_id"], p["parent_project_id"])
            if p.get("is_archived"):
                entry["archived"] = True
            out.append(entry)
        return out

    def board(self, ref: Any, view: Any = None) -> Dict[str, Any]:
        p = self.project(ref)
        kanban = self._kanban(p["id"], view)
        data = self.client.call("GET", f"/projects/{p['id']}/views/{kanban['id']}/buckets/tasks",
                                query={"per_page": 50})
        columns = []
        for b in (data.get("items") if isinstance(data, dict) else data) or []:
            tasks = [self._compact(t) for t in b.get("tasks") or []]
            col: Dict[str, Any] = {"column": b.get("title"), "id": b.get("id"), "tasks": tasks[:_PER_BUCKET]}
            if b.get("id") == kanban.get("default_bucket_id"):
                col["new_tasks_land_here"] = True
            if b.get("id") == kanban.get("done_bucket_id"):
                col["done_column"] = True
            total = int(b.get("count") or len(tasks))
            if total > len(col["tasks"]):
                col["more"] = f"{total - len(col['tasks'])} more; use vikunja_search_tasks"
            columns.append(col)
        return {"project": p.get("title"), "project_id": p["id"], "view": kanban.get("title"), "columns": columns,
                "url": f"{self.acct.url}/projects/{p['id']}/{kanban['id']}"}

    def search(self, query: str = "", project: Any = None, done: Optional[bool] = None,
               limit: int = 50) -> Dict[str, Any]:
        limit = max(1, min(int(limit or 50), _LIST_CAP))
        q: Dict[str, Any] = {"q": query or None}
        if done is not None:
            q["filter"] = f"done = {'true' if done else 'false'}"
        path = "/tasks"
        if project not in (None, ""):
            path = f"/projects/{self.project(project)['id']}/tasks"
        titles = {pid: p.get("title") for pid, p in self.projects().items()}
        out = []
        for t in self.client.pages(path, q, max_items=2000):
            if not self._allowed(t.get("project_id"), False):
                continue
            item = self._compact(t)
            item["project"] = titles.get(t.get("project_id"), t.get("project_id"))
            out.append(item)
            if len(out) > limit:
                break
        result: Dict[str, Any] = {"tasks": out[:limit], "count": min(len(out), limit)}
        if len(out) > limit:
            result["truncated"] = f"more than {limit} match; narrow the search"
        return result

    def get_task(self, task_id: Any) -> Dict[str, Any]:
        t = self._task(task_id)
        titles = {pid: p.get("title") for pid, p in self.projects().items()}
        out = self._compact(t)
        out.update({"project": titles.get(t.get("project_id"), t.get("project_id")), "project_id": t.get("project_id"),
                    "description": _cut(t.get("description"), _DESC_CHARS),
                    "created_by": (t.get("created_by") or {}).get("username"), "created": t.get("created"),
                    "updated": t.get("updated"),
                    "version_note": "pass `updated` as base_updated to change this task",
                    "url": f"{self.acct.url}/tasks/{t.get('id')}"})
        if t.get("buckets"):
            out["columns"] = [b.get("title") for b in t["buckets"]]
        comments = list(self.client.pages(f"/tasks/{t['id']}/comments", {"format": "markdown"}, max_items=500))
        out["comments"] = [{"id": c.get("id"), "by": (c.get("author") or {}).get("username"),
                            "at": c.get("created"), "text": _cut(c.get("comment"), _COMMENT_CHARS)}
                           for c in comments[-_COMMENTS:]]
        if len(comments) > _COMMENTS:
            out["earlier_comments"] = len(comments) - _COMMENTS
        return out

    # ------------------------------------------------------------------ writes
    def _need_write(self) -> None:
        if self.acct.tool_mode != "all":
            raise PolicyError("changing tasks is turned off for this agent (the vikunja plugin's tools setting is "
                              f"{self.acct.tool_mode!r})")

    def create_task(self, project: Any, title: str, description: str = "", priority: Any = None,
                    due_date: Any = None, column: Any = None, labels: Optional[List[str]] = None,
                    assignees: Optional[List[str]] = None, if_exists: str = "error") -> Dict[str, Any]:
        self._need_write()
        title = (title or "").strip()
        if not title:
            raise PolicyError("title is required")
        if len(title) > 250:
            raise PolicyError("title is longer than 250 characters")
        if if_exists not in IF_EXISTS:
            raise PolicyError(f"if_exists must be one of {', '.join(IF_EXISTS)}")
        p = self.project(project, write=True)
        body: Dict[str, Any] = {"title": title, "description": description or ""}
        if priority not in (None, ""):
            body["priority"] = _priority(priority)
        if due_date not in (None, ""):
            body["due_date"] = self._due(due_date)
        label_objs = self._labels(labels or [])
        user_objs = self._users(p["id"], assignees or [])
        kanban = bucket = None
        if column not in (None, ""):
            kanban = self._kanban(p["id"])
            bucket = self._bucket(p["id"], kanban, column)
        if if_exists == "error":
            for t in self.client.pages(f"/projects/{p['id']}/tasks", {"q": title, "filter": "done = false"},
                                       max_items=500):
                if str(t.get("title", "")).strip().lower() == title.lower():
                    raise PolicyError(f"an open task with this title already exists in {p.get('title')!r}: "
                                      f"#{t.get('id')}. Update that one, or pass if_exists='new' for a second one")
        made = self._write("create", "POST", f"/projects/{p['id']}/tasks", body,
                           {"project": p.get("title"), "title": title}, query={"format": "markdown"})
        tid = made.get("id")
        problems = self._after_create(p, tid, kanban, bucket, label_objs, user_objs)
        out = self._compact(self.client.call("GET", f"/tasks/{tid}"))
        out.update({"action": "created", "project": p.get("title"), "url": f"{self.acct.url}/tasks/{tid}"})
        if problems:
            out["not_done"] = problems
        return out

    def _after_create(self, p, tid, kanban, bucket, label_objs, user_objs) -> List[str]:
        problems = []
        steps: List[Callable[[], Any]] = []
        if bucket is not None:
            steps.append(lambda: self._write("move", "PUT", f"/projects/{p['id']}/views/{kanban['id']}/buckets/"
                                             f"{bucket['id']}/tasks", {"task_id": tid},
                                             {"task": tid, "column": bucket.get("title")}))
        for lab in label_objs:
            steps.append(lambda lab=lab: self._add_label(tid, lab))
        for user in user_objs:
            steps.append(lambda user=user: self._write("assign", "POST", f"/tasks/{tid}/assignees",
                                                       {"user_id": user["id"]},
                                                       {"task": tid, "user": user.get("username")}))
        for step in steps:
            try:
                step()
            except (VikunjaError, PolicyError) as exc:
                problems.append(str(exc))
        return problems

    def _add_label(self, tid: int, lab: Dict[str, Any]) -> None:
        try:
            self._write("label", "POST", f"/tasks/{tid}/labels", {"label_id": lab["id"]},
                        {"task": tid, "label": lab.get("title")})
        except VikunjaError as exc:
            if exc.status == 400 and "already" in exc.detail.lower():
                return
            raise

    def update_task(self, task_id: Any, base_updated: str, *, title: Optional[str] = None,
                    description: Optional[str] = None, priority: Any = None, due_date: Any = None,
                    done: Optional[bool] = None, add_labels: Optional[List[str]] = None,
                    remove_labels: Optional[List[str]] = None, add_assignees: Optional[List[str]] = None,
                    remove_assignees: Optional[List[str]] = None) -> Dict[str, Any]:
        self._need_write()
        if not str(base_updated or "").strip():
            raise PolicyError("base_updated is required: the `updated` value you read with vikunja_get_task")
        t = self._task(task_id, write=True, markdown=False)
        if str(t.get("updated")) != str(base_updated).strip():
            raise ConflictError(f"refused: task {t.get('id')} changed since you read it (updated {t.get('updated')}, "
                                f"you read {base_updated}). Read it again and re-apply your change.")
        patch: Dict[str, Any] = {}
        if title is not None:
            if not title.strip():
                raise PolicyError("title cannot be empty")
            patch["title"] = title.strip()
        if description is not None:
            patch["description"] = description
        if priority not in (None, ""):
            patch["priority"] = _priority(priority)
        if due_date is not None:
            patch["due_date"] = self._due(due_date)
        if done is not None:
            patch["done"] = bool(done)
        add_l, rem_l = self._labels(add_labels or []), self._labels(remove_labels or [])
        add_u = self._users(t["project_id"], add_assignees or [])
        rem_u = self._users(t["project_id"], remove_assignees or [])
        if not (patch or add_l or rem_l or add_u or rem_u):
            raise PolicyError("nothing to change")
        tid = t["id"]
        if patch:
            headers = {"X-Vikunja-Format": "markdown"} if "description" in patch else None
            self._write("update", "PATCH", f"/tasks/{tid}", patch, {"task": tid, "fields": sorted(patch)},
                        headers=headers, content_type="application/merge-patch+json")
        problems = []
        for lab in add_l:
            try:
                self._add_label(tid, lab)
            except VikunjaError as exc:
                problems.append(str(exc))
        current_labels = {x.get("id") for x in t.get("labels") or []}
        for lab in rem_l:
            if lab["id"] in current_labels:
                try:
                    self._write("unlabel", "DELETE", f"/tasks/{tid}/labels/{lab['id']}", None,
                                {"task": tid, "label": lab.get("title")})
                except VikunjaError as exc:
                    problems.append(str(exc))
        current_users = {x.get("id") for x in t.get("assignees") or []}
        for user in add_u:
            if user["id"] not in current_users:
                try:
                    self._write("assign", "POST", f"/tasks/{tid}/assignees", {"user_id": user["id"]},
                                {"task": tid, "user": user.get("username")})
                except VikunjaError as exc:
                    problems.append(str(exc))
        for user in rem_u:
            if user["id"] in current_users:
                try:
                    self._write("unassign", "DELETE", f"/tasks/{tid}/assignees/{user['id']}", None,
                                {"task": tid, "user": user.get("username")})
                except VikunjaError as exc:
                    problems.append(str(exc))
        after = self.client.call("GET", f"/tasks/{tid}")
        out = self._compact(after)
        out.update({"action": "updated", "updated": after.get("updated")})
        if problems:
            out["not_done"] = problems
        return out

    def move_task(self, task_id: Any, column: Any, view: Any = None) -> Dict[str, Any]:
        self._need_write()
        t = self._task(task_id, write=True, markdown=False)
        kanban = self._kanban(t["project_id"], view)
        bucket = self._bucket(t["project_id"], kanban, column)
        self._write("move", "PUT", f"/projects/{t['project_id']}/views/{kanban['id']}/buckets/{bucket['id']}/tasks",
                    {"task_id": t["id"]}, {"task": t["id"], "column": bucket.get("title")})
        after = self.client.call("GET", f"/tasks/{t['id']}")
        out = self._compact(after)
        out.update({"action": "moved", "column": bucket.get("title"), "updated": after.get("updated")})
        if bucket.get("id") == kanban.get("done_bucket_id"):
            out["note"] = "moved into the board's done column, so the task is marked done"
        return out

    def comment(self, task_id: Any, text: str) -> Dict[str, Any]:
        self._need_write()
        if not (text or "").strip():
            raise PolicyError("the comment is empty")
        t = self._task(task_id, write=True, markdown=False)
        made = self._write("comment", "POST", f"/tasks/{t['id']}/comments", {"comment": text},
                           {"task": t["id"]}, query={"format": "markdown"})
        return {"action": "commented", "task": t["id"], "comment_id": made.get("id"),
                "url": f"{self.acct.url}/tasks/{t['id']}"}

    # ------------------------------------------------------------------ status
    def status(self) -> Dict[str, Any]:
        acct = self.acct
        out: Dict[str, Any] = {"server": acct.url, "profile": acct.profile,
                               "settings": "plugins.entries.vikunja.settings in this profile's config.yaml",
                               "signs_in_with": "API token" if self.client.uses_token else f"password of "
                                                                                          f"{acct.username}"}
        warnings: List[str] = []
        info = self.client.call("GET", "/info") or {}
        out["version"] = info.get("version")
        try:
            me = self.client.call("GET", "/user") or {}
            out["user"] = me.get("username")
            if me.get("is_admin"):
                warnings.append("this Vikunja user is an instance admin. Use a user of its own for the agent, with "
                                "only the projects it needs shared with it.")
        except VikunjaError as exc:
            if exc.status != 401 or not self.client.uses_token:
                raise
            out["user"] = "unknown (the API token may not read its own user: give it the other → user permission)"
        visible = self.projects()
        out["projects_visible"] = len(visible)
        out["projects_readable"] = sum(1 for pid in visible if self._allowed(pid, False))
        out["projects_writable"] = sum(1 for pid in visible if self._allowed(pid, True))
        named = _lower(acct.read_projects) | _lower(acct.write_projects)
        known = {str(pid) for pid in visible} | {str(p.get("title", "")).strip().lower() for p in visible.values()}
        missing = sorted(named - known)
        if missing:
            warnings.append(f"project(s) {', '.join(missing)} are not visible to this Vikunja user")
        out["read_projects"] = acct.read_projects or "all its user can see"
        out["write_projects"] = acct.write_projects or "all its user can see"
        out["tools"] = acct.tool_mode
        if not self.client.uses_token:
            warnings.append("signing in with a password opens a new Vikunja session for each Hermes process; an API "
                            "token with only the permissions the agent needs is simpler and can be revoked on its own")
        if env_scrub.covered() is False:
            warnings.append(f"the credential is not hidden from the agent's shell ({env_scrub.reason()}): commands "
                            "the agent runs may see it")
        out["audit_log"] = str(acct.audit_path) if acct.audit_path else "off"
        if warnings:
            out["warnings"] = warnings
        return out

    # ------------------------------------------------------------------ audit
    def _write(self, action: str, method: str, path: str, body: Any, detail: Dict[str, Any], *,
               query: Optional[Dict[str, Any]] = None, headers: Optional[Dict[str, str]] = None,
               content_type: str = "application/json") -> Dict[str, Any]:
        entry: Dict[str, Any] = {"ts": _now(), "action": action, "via": self.via, **detail, "by": requester()}
        try:
            data = self.client.call(method, path, query=query, body=body, headers=headers, content_type=content_type)
        except Exception as exc:
            entry["result"] = "may-have-been-applied" if getattr(exc, "maybe_applied", False) else "failed"
            entry["error"] = str(exc)[:300]
            self._audit(entry)
            raise
        entry["result"] = "ok"
        if isinstance(data, dict) and data.get("id") and action in ("create", "comment"):
            entry["id"] = data.get("id")
        self._audit(entry)
        return data if isinstance(data, dict) else {}

    def _audit(self, entry: Dict[str, Any]) -> None:
        path = self.acct.audit_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass  # auditing must never break the change it records


def _int_id(value: Any) -> int:
    text = str(value or "").strip().lstrip("#")
    try:
        return int(text)
    except ValueError:
        raise PolicyError(f"task id must be a number, got {value!r}") from None


__all__ = ["Vikunja", "PolicyError", "ConflictError", "ConfigError", "VikunjaError", "IF_EXISTS", "requester",
           "parse_due"]
