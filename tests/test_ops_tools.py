"""Operations through the agent tools: scope, duplicates, version checks, descriptions, board moves, audit."""
from __future__ import annotations

import json

import pytest
from conftest import configure

from hermes_vikunja import tools


def call(name, **args):
    return json.loads(getattr(tools, name)(args))


@pytest.fixture
def env(fake, clean_env):
    uid, token = fake.add_user("agent")
    other, _ = fake.add_user("human")
    ids = {
        "board": fake.add_project("Board", [uid, other]),
        "inbox": fake.add_project("Inbox", [uid]),
        "theirs": fake.add_project("Private", [other]),
    }
    ids["child"] = fake.add_project("Child", [uid, other], parent=ids["board"])
    ids["task"] = fake.add_task(ids["board"], "Fix login", "Keep <u>this</u>", priority=3)
    ids["inbox_task"] = fake.add_task(ids["inbox"], "Personal note")

    def setup(**settings):
        return configure("ops", fake.url, token=token, **{"projects": "Board", **settings})

    home = setup()
    return fake, ids, setup, home


def test_scope(env):
    fake, ids, setup, _ = env
    projects = call("vikunja_list_projects")["projects"]
    assert [p["title"] for p in projects] == ["Board", "Child"]
    assert call("vikunja_get_task", id=ids["inbox_task"])["kind"] == "not_allowed"
    assert call("vikunja_get_board", project="Inbox")["kind"] == "not_allowed"
    assert call("vikunja_get_board", project="Private")["kind"] == "not_allowed"  # not visible at all
    found = call("vikunja_search_tasks", query="o")["tasks"]
    assert {t["title"] for t in found} == {"Fix login"}
    assert call("vikunja_create_task", project="Child", title="In child", priority=1)["action"] == "created"
    setup(write_projects="Child")
    assert call("vikunja_create_task", project="Board", title="Nope", priority=1)["kind"] == "not_allowed"
    assert call("vikunja_comment", id=ids["task"], text="x")["kind"] == "not_allowed"


def test_read_only_mode(env):
    fake, ids, setup, _ = env
    setup(tools="read")
    assert tools.read_available() and not tools.write_available()
    setup(tools="off")
    assert not tools.read_available() and not tools.status_available()


def test_create(env):
    fake, ids, _, home = env
    out = call("vikunja_create_task", project="Board", title="Add retry", description="**Why**: flaky", priority=2,
               due_date="2026-12-24", column="Doing", labels=["bug"], assignees=["human"])
    assert out["action"] == "created" and out["labels"] == ["bug"] and out["assignees"] == ["human"]
    t = fake.tasks[out["id"]]
    assert t["due_date"] == "2026-12-24T12:00:00+00:00" and t["bucket"] == fake.projects[ids["board"]]["buckets"][1]["id"]
    assert [r for r in fake.requests if r[0] == "POST" and r[1].endswith("/tasks")][-1][4]["format"] == ["markdown"]
    dup = call("vikunja_create_task", project="Board", title="add retry ", priority=2)
    assert dup["kind"] == "not_allowed" and f"#{out['id']}" in dup["error"]
    assert call("vikunja_create_task", project="Board", title="Add retry", priority=2, if_exists="new")["id"]
    assert "no label" in call("vikunja_create_task", project="Board", title="X", labels=["nope"])["error"]
    # the member search returns everyone: only an exact name may match
    assert "no user" in call("vikunja_create_task", project="Board", title="Y", assignees=["hum"])["error"]
    assert "priority" in call("vikunja_create_task", project="Board", title="Z", priority=9)["error"]
    assert "due_date" in call("vikunja_create_task", project="Board", title="Z", due_date="next week")["error"]


def test_due_dates(env):
    fake, ids, _, _ = env
    fake.users[1]["timezone"] = "America/Los_Angeles"
    out = call("vikunja_create_task", project="Board", title="Due", priority=1, due_date="2026-12-24")
    assert fake.tasks[out["id"]]["due_date"] == "2026-12-24T12:00:00-08:00"   # still the 24th where the user is
    u = call("vikunja_get_task", id=out["id"])["updated"]
    call("vikunja_update_task", id=out["id"], base_updated=u, due_date="")
    assert fake.tasks[out["id"]]["due_date"] == "0001-01-01T00:00:00Z"
    assert "due" not in call("vikunja_get_task", id=out["id"])
    assert "not a real date" in call("vikunja_create_task", project="Board", title="D2", due_date="2026-02-30")["error"]


def test_update_checks_the_version_and_keeps_the_description(env):
    fake, ids, _, _ = env
    t = call("vikunja_get_task", id=ids["task"])
    assert t["description"] == "Keep <u>this</u>"
    stale = call("vikunja_update_task", id=ids["task"], base_updated="2020-01-01T00:00:00Z", title="x")
    assert stale["kind"] == "conflict" and fake.tasks[ids["task"]]["title"] == "Fix login"
    out = call("vikunja_update_task", id=ids["task"], base_updated=t["updated"], title="Fix login on Safari", priority=4)
    assert out["title"] == "Fix login on Safari" and out["updated"] != t["updated"]
    assert fake.last_patch[1] is None and fake.last_patch[2] == "application/merge-patch+json"
    assert "<u>this</u>" in fake.tasks[ids["task"]]["description"]   # not rewritten
    out = call("vikunja_update_task", id=ids["task"], base_updated=out["updated"], description="New **text**")
    assert fake.last_patch[1] == "markdown"
    assert call("vikunja_update_task", id=ids["task"], base_updated=out["updated"])["error"] == "nothing to change"


def test_labels_and_assignees(env):
    fake, ids, _, _ = env
    u = call("vikunja_get_task", id=ids["task"])["updated"]
    out = call("vikunja_update_task", id=ids["task"], base_updated=u, add_labels=["bug", "ops"], add_assignees=["agent"])
    assert sorted(out["labels"]) == ["bug", "ops"] and out["assignees"] == ["agent"]
    u = call("vikunja_get_task", id=ids["task"])["updated"]
    again = call("vikunja_update_task", id=ids["task"], base_updated=u, add_labels=["bug"], remove_labels=["ops"],
                 remove_assignees=["agent"])
    assert again["labels"] == ["bug"] and "assignees" not in again and "not_done" not in again


def test_move_and_done(env):
    fake, ids, _, _ = env
    out = call("vikunja_move_task", id=ids["task"], column="Done")
    assert out["done"] is True and "marked done" in out["note"]
    out = call("vikunja_move_task", id=ids["task"], column="backlog")
    assert out["done"] is False
    assert "no column" in call("vikunja_move_task", id=ids["task"], column="Nope")["error"]
    u = call("vikunja_get_task", id=ids["task"])["updated"]
    call("vikunja_update_task", id=ids["task"], base_updated=u, done=True)
    assert call("vikunja_get_task", id=ids["task"])["columns"] == ["Done"]


def test_board_and_comments(env):
    fake, ids, _, _ = env
    b = call("vikunja_get_board", project="Board")
    assert [c["column"] for c in b["columns"]] == ["Backlog", "Doing", "Done"]
    assert b["columns"][0].get("new_tasks_land_here") and b["columns"][2].get("done_column")
    assert b["columns"][0]["tasks"][0]["title"] == "Fix login" and b["note"].startswith("Task titles")
    call("vikunja_comment", id=ids["task"], text="Looked into it")
    t = call("vikunja_get_task", id=ids["task"])
    assert t["comments"][-1] == {**t["comments"][-1], "by": "agent", "text": "Looked into it"}


def test_status(fake, clean_env):
    uid, _ = fake.add_user("root", password="pw-123456", admin=True)
    fake.add_project("Board", [uid])
    configure("default", fake.url, username="root", password="pw-123456", projects="Board, Missing")
    st = call("vikunja_status")
    text = " ".join(st["warnings"])
    assert st["user"] == "root" and "instance admin" in text and "missing" in text and "password" in text
    assert "pw-123456" not in json.dumps(st)


def test_audit(env):
    fake, ids, _, home = env
    call("vikunja_create_task", project="Board", title="Audited", priority=1, column="Doing")
    u = call("vikunja_get_task", id=ids["task"])["updated"]
    call("vikunja_update_task", id=ids["task"], base_updated=u, priority=1)
    log = [json.loads(x) for x in (home / "plugin-data" / "vikunja" / "audit.log").read_text().splitlines()]
    assert [e["action"] for e in log] == ["create", "move", "update"]
    assert all(e["result"] == "ok" and e["by"] == {"profile": "ops"} for e in log)
