"""Fixtures: the plugin bound as ``hermes_vikunja``, a stand-in for Hermes, and a fake Vikunja.

The fake models behaviour verified on real Vikunja 2.7.1 (API v2): API tokens
and password sign-in with short-lived JWT sessions; sign-ins limited per
address (HTTP 429 with Retry-After); ``If-Match`` ignored; descriptions stored
as HTML and rewritten when a PATCH carries the Markdown header; a project's
member search that returns every member whatever the search text; adding a
label twice answering 400; moving into the done column marking a task done;
paginated lists with ``items`` and ``total_pages``.

No network and no Hermes install needed. This directory has no ``__init__.py``
on purpose, so it can never shadow the plugin package.
"""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest

ROOT = Path(__file__).resolve().parent.parent
PKG = "hermes_vikunja"


def _bind():
    if PKG in sys.modules:
        return sys.modules[PKG]
    spec = importlib.util.spec_from_file_location(PKG, ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    mod = importlib.util.module_from_spec(spec)
    sys.modules[PKG] = mod
    spec.loader.exec_module(mod)
    return mod


_bind()


def jwt(user_id, ttl=600):
    payload = base64.urlsafe_b64encode(json.dumps({"id": user_id, "exp": time.time() + ttl}).encode()).decode()
    return f"eyJhbGciOiJIUzI1NiJ9.{payload.rstrip('=')}.sig{uuid.uuid4().hex[:8]}"


class FakeVikunja:
    def __init__(self):
        self.url = ""
        self.users = {}        # id -> {"username", "password", "is_admin"}
        self.tokens = {}       # token -> user id
        self.sessions = {}     # jwt -> user id
        self.projects = {}
        self.tasks = {}
        self.labels = [{"id": 1, "title": "bug"}, {"id": 2, "title": "ops"}]
        self.task_labels = {}  # task id -> set(label ids)
        self.comments = {}     # task id -> list
        self.requests = []
        self.logins = 0
        self.login_limit = None   # (allowed, retry_after)
        self.fail = {}
        self.redirect_to = None
        self._clock = 0

    def stamp(self):
        self._clock += 1
        return f"2026-12-05T10:{self._clock // 60:02d}:{self._clock % 60:02d}Z"

    def add_user(self, name, password=None, admin=False):
        uid = len(self.users) + 1
        self.users[uid] = {"id": uid, "username": name, "password": password, "is_admin": admin}
        token = f"tk_{name}_{uuid.uuid4().hex[:16]}"
        self.tokens[token] = uid
        return uid, token

    def add_project(self, title, members, parent=0, archived=False):
        pid = len(self.projects) + 1
        kanban = {"id": 100 + pid, "title": "Kanban", "view_kind": "kanban", "default_bucket_id": pid * 10 + 1,
                  "done_bucket_id": pid * 10 + 3}
        self.projects[pid] = {"id": pid, "title": title, "parent_project_id": parent, "is_archived": archived,
                              "members": set(members), "views": [{"id": 200 + pid, "view_kind": "list"}, kanban],
                              "buckets": [{"id": pid * 10 + 1, "title": "Backlog"}, {"id": pid * 10 + 2, "title": "Doing"},
                                          {"id": pid * 10 + 3, "title": "Done"}]}
        return pid

    def add_task(self, pid, title, description="", priority=0, done=False):
        tid = len(self.tasks) + 1
        self.tasks[tid] = {"id": tid, "identifier": f"#{tid}", "title": title, "description": f"<p>{description}</p>",
                           "priority": priority, "done": done, "due_date": "0001-01-01T00:00:00Z",
                           "project_id": pid, "bucket": self.projects[pid]["buckets"][2 if done else 0]["id"],
                           "assignees": [], "updated": self.stamp(), "created_by": {"username": "human"}}
        return tid

    def view(self, t, markdown):
        out = {k: v for k, v in t.items() if k != "bucket"}
        if markdown:
            out["description"] = t["description"].replace("<p>", "").replace("</p>", "")
        out["labels"] = [x for x in self.labels if x["id"] in self.task_labels.get(t["id"], set())]
        out["buckets"] = [b for b in self.projects[t["project_id"]]["buckets"] if b["id"] == t["bucket"]]
        return out

    def user_of(self, headers):
        auth = headers.get("Authorization") or ""
        token = auth.replace("Bearer ", "")
        if token in self.tokens:
            return self.users[self.tokens[token]]
        if token in self.sessions:
            return self.users[self.sessions[token]]
        return None

    @staticmethod
    def page(items, query):
        per = int((query.get("per_page") or ["50"])[0])
        page = int((query.get("page") or ["1"])[0])
        total = max(1, -(-len(items) // per))
        return {"items": items[(page - 1) * per: page * per], "total": len(items), "page": page, "per_page": per,
                "total_pages": total}

    def handle(self, method, raw_path, headers, body):
        parsed = urlparse(raw_path)
        path, query = parsed.path, parse_qs(parsed.query)
        self.requests.append((method, path, dict(headers), body, query))
        if self.redirect_to:
            return 302, {"Location": self.redirect_to}, None
        rule = self.fail.get((method, path))
        if rule and rule[1] > 0:
            rule[1] -= 1
            return rule[0], {}, {"title": "Unavailable", "status": rule[0], "detail": "temporarily unavailable"}
        assert path.startswith("/api/v2/"), path
        parts = [p for p in path[len("/api/v2/"):].split("/") if p]
        if parts == ["info"]:
            return 200, {}, {"version": "v2.7.1"}
        if parts == ["login"]:
            self.logins += 1
            if self.login_limit is not None:
                allowed, retry = self.login_limit
                if self.logins > allowed:
                    return 429, {"Retry-After": str(retry)}, {"title": "Too Many Requests", "status": 429,
                                                              "detail": "rate limit"}
            data = json.loads(body or b"{}")
            user = next((u for u in self.users.values() if u["username"] == data.get("username")), None)
            if not user or user["password"] != data.get("password"):
                return 412, {}, {"title": "Precondition Failed", "status": 412, "detail": "Wrong username or password."}
            token = jwt(user["id"])
            self.sessions[token] = user["id"]
            return 200, {}, {"token": token}
        user = self.user_of(headers)
        if user is None:
            return 401, {}, {"title": "Unauthorized", "status": 401, "detail": "missing, malformed, expired or otherwise invalid token provided"}
        return self.route(method, parts, query, json.loads(body) if body else None, headers, user)

    def _project(self, pid, user):
        p = self.projects.get(int(pid))
        if not p:
            return None, (404, {}, {"title": "Not Found", "status": 404, "detail": "This project does not exist."})
        if user["id"] not in p["members"]:
            return None, (403, {}, {"title": "Forbidden", "status": 403, "detail": "You don't have the permission to see this project."})
        return p, None

    def _task(self, tid, user):
        t = self.tasks.get(int(tid))
        if not t:
            return None, (404, {}, {"title": "Not Found", "status": 404, "detail": "This task does not exist", "code": 4002})
        _, err = self._project(t["project_id"], user)
        return (None, err) if err else (t, None)

    def _match(self, t, query):
        q = (query.get("q") or [""])[0].lower()
        f = (query.get("filter") or [""])[0]
        if q and q not in t["title"].lower() and q not in t["description"].lower():
            return False
        if "done = false" in f and t["done"]:
            return False
        if "done = true" in f and not t["done"]:
            return False
        return True

    def route(self, method, parts, query, data, headers, user):
        md = (query.get("format") or [""])[0] == "markdown"
        if parts == ["user"]:
            return 200, {}, {"id": user["id"], "username": user["username"], "is_admin": user["is_admin"],
                             "settings": {"timezone": user.get("timezone", "GMT")}}
        if parts == ["projects"] and method == "GET":
            items = [{"id": p["id"], "title": p["title"], "parent_project_id": p["parent_project_id"],
                      "is_archived": p["is_archived"], "max_permission": None}
                     for p in self.projects.values() if user["id"] in p["members"]]
            return 200, {}, self.page(items, query)
        if parts[0] == "projects" and len(parts) >= 2:
            p, err = self._project(parts[1], user)
            if err:
                return err
            rest = parts[2:]
            if not rest:
                return 200, {}, {"id": p["id"], "title": p["title"], "max_permission": 1}
            if rest == ["views"]:
                return 200, {}, {"items": p["views"]}
            if rest[0] == "views" and rest[2:] == ["buckets"]:
                return 200, {}, {"items": p["buckets"]}
            if rest[0] == "views" and rest[2:] == ["buckets", "tasks"]:
                cols = [dict(b, tasks=[self.view(t, False) for t in self.tasks.values() if t["bucket"] == b["id"]],
                             count=sum(1 for t in self.tasks.values() if t["bucket"] == b["id"])) for b in p["buckets"]]
                return 200, {}, {"items": cols}
            if rest[0] == "views" and len(rest) == 5 and rest[2] == "buckets" and rest[4] == "tasks" and method == "PUT":
                t = self.tasks[int(data["task_id"])]
                t["bucket"] = int(rest[3])
                t["done"] = t["bucket"] == p["buckets"][2]["id"]
                t["updated"] = self.stamp()
                return 200, {}, {"bucket_id": t["bucket"]}
            if rest == ["tasks"] and method == "GET":
                items = [self.view(t, md) for t in self.tasks.values() if t["project_id"] == p["id"] and self._match(t, query)]
                return 200, {}, self.page(items, query)
            if rest == ["tasks"] and method == "POST":
                tid = self.add_task(p["id"], data["title"], data.get("description", ""), data.get("priority", 0))
                if data.get("due_date"):
                    self.tasks[tid]["due_date"] = data["due_date"]
                self.last_create = data
                return 201, {}, self.view(self.tasks[tid], md)
            if rest == ["users", "search"]:
                return 200, {}, {"items": [{"id": u, "username": self.users[u]["username"], "name": ""}
                                           for u in sorted(p["members"])]}
        if parts == ["tasks"] and method == "GET":
            items = [self.view(t, md) for t in self.tasks.values()
                     if user["id"] in self.projects[t["project_id"]]["members"] and self._match(t, query)]
            return 200, {}, self.page(items, query)
        if parts[0] == "tasks" and len(parts) >= 2:
            t, err = self._task(parts[1], user)
            if err:
                return err
            rest = parts[2:]
            if not rest and method == "GET":
                return 200, {"ETag": '"x"'}, self.view(t, md)
            if not rest and method == "PATCH":
                if headers.get("X-Vikunja-Format") == "markdown" and "description" not in data:
                    t["description"] = t["description"].replace("<u>", "").replace("</u>", "")  # the lossy round trip
                for k, v in data.items():
                    t[k] = f"<p>{v}</p>" if k == "description" else v
                if data.get("done") is True:
                    t["bucket"] = self.projects[t["project_id"]]["buckets"][2]["id"]
                t["updated"] = self.stamp()
                self.last_patch = (data, headers.get("X-Vikunja-Format"), headers.get("Content-Type"))
                return 200, {}, self.view(t, False)
            if rest == ["labels"] and method == "POST":
                have = self.task_labels.setdefault(t["id"], set())
                if data["label_id"] in have:
                    return 400, {}, {"title": "Bad Request", "status": 400, "detail": "This label already exists on the task."}
                have.add(data["label_id"])
                return 201, {}, {"label_id": data["label_id"]}
            if len(rest) == 2 and rest[0] == "labels" and method == "DELETE":
                self.task_labels.get(t["id"], set()).discard(int(rest[1]))
                return 200, {}, {}
            if rest == ["assignees"] and method == "POST":
                t["assignees"].append({"id": data["user_id"], "username": self.users[data["user_id"]]["username"]})
                return 201, {}, {"user_id": data["user_id"]}
            if len(rest) == 2 and rest[0] == "assignees" and method == "DELETE":
                t["assignees"] = [a for a in t["assignees"] if a["id"] != int(rest[1])]
                return 200, {}, {}
            if rest == ["comments"] and method == "GET":
                return 200, {}, self.page(self.comments.get(t["id"], []), query)
            if rest == ["comments"] and method == "POST":
                c = {"id": sum(len(v) for v in self.comments.values()) + 1, "comment": data["comment"],
                     "author": {"username": user["username"]}, "created": self.stamp()}
                self.comments.setdefault(t["id"], []).append(c)
                return 201, {}, c
        if parts == ["labels"]:
            s = (query.get("s") or [""])[0].lower()
            return 200, {}, {"items": [x for x in self.labels if s in x["title"].lower()]}
        return 404, {}, {"title": "Not Found", "status": 404, "detail": "no such route"}


@pytest.fixture
def fake():
    state = FakeVikunja()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _do(self, method):
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            status, headers, payload = state.handle(method, self.path, self.headers, body)
            raw = b"" if payload is None else json.dumps(payload).encode()
            self.send_response(status)
            for k, v in {"Content-Type": "application/json", **headers}.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            self._do("GET")

        def do_POST(self):
            self._do("POST")

        def do_PUT(self):
            self._do("PUT")

        def do_PATCH(self):
            self._do("PATCH")

        def do_DELETE(self):
            self._do("DELETE")

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state.url = f"http://127.0.0.1:{httpd.server_address[1]}"
    yield state
    httpd.shutdown()


@pytest.fixture(autouse=True)
def no_backoff(monkeypatch):
    from hermes_vikunja import client

    monkeypatch.setattr(client.time, "sleep", lambda s: None)
    client.forget_sessions()
    yield
    client.forget_sessions()


class FakeHermes:
    """Stands in for Hermes: per-profile settings (``plugins.entries.vikunja.settings``),
    per-profile secrets (``.env``), plugin data folders, and which profile is being served."""

    def __init__(self, root: Path):
        self.root = root
        self.settings = {}
        self.secrets = {}
        self.active = "default"

    @property
    def profile_name(self):
        return self.active

    def home(self, name):
        return self.root / ".hermes" if name == "default" else self.root / ".hermes" / "profiles" / name

    def get_config(self, key, default=None):
        return self.settings.get(self.active, {}).get(key, default)

    def set_config(self, key, value):
        self.settings.setdefault(self.active, {})[key] = value

    def get_secret(self, name):
        return self.secrets.get(self.active, {}).get(name)

    def data_dir(self):
        path = self.home(self.active) / "plugin-data" / "vikunja"
        path.mkdir(parents=True, exist_ok=True)
        return path


def hermes() -> FakeHermes:
    from hermes_vikunja import account

    return account._CTX


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    for key in list(os.environ):
        if key.startswith("VIKUNJA_") or key == "HERMES_HOME" or key.startswith("HERMES_SESSION_"):
            monkeypatch.delenv(key, raising=False)
    home = tmp_path / "home"
    (home / ".hermes").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    from hermes_vikunja import account

    account.bind(FakeHermes(home))
    monkeypatch.setattr(account, "get_secret", lambda name: account._CTX.get_secret(name))
    monkeypatch.setattr(account, "data_dir", lambda: account._CTX.data_dir())
    yield home
    account.bind(None)


def configure(name, url, *, token=None, username=None, password=None, **settings):
    """Configure profile ``name`` and serve it."""
    h = hermes()
    h.settings[name] = {"url": url, **({"username": username} if username else {}), **settings}
    secrets = {}
    if token:
        secrets["VIKUNJA_API_TOKEN"] = token
    if password:
        secrets["VIKUNJA_PASSWORD"] = password
    h.secrets[name] = secrets
    h.active = name
    return h.home(name)


def use(name):
    hermes().active = name
