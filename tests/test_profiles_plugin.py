"""Profiles, registration, the manifest and `hermes vikunja`."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import conftest
import pytest
import yaml
from conftest import configure, use

import hermes_vikunja
from hermes_vikunja import account, cli, tools

ROOT = Path(__file__).resolve().parent.parent


def tokens_used(fake):
    return {dict((k.lower(), v) for k, v in h.items()).get("authorization", "").replace("Bearer ", "")
            for _, _, h, _, _ in fake.requests} - {""}


def test_each_profile_uses_its_own_account(fake, monkeypatch, clean_env):
    ua, ta = fake.add_user("alpha")
    ub, tb = fake.add_user("beta")
    fake.add_project("Alpha board", [ua])
    fake.add_project("Beta board", [ub])
    _, boss = fake.add_user("boss", admin=True)
    monkeypatch.setenv("VIKUNJA_API_TOKEN", boss)  # process environment: never read by the plugin
    configure("alpha", fake.url, token=ta)
    configure("beta", fake.url, token=tb)
    for name, token, board in (("alpha", ta, "Alpha board"), ("beta", tb, "Beta board")):
        use(name)
        fake.requests.clear()
        assert [p["title"] for p in json.loads(tools.vikunja_list_projects({}))["projects"]] == [board]
        assert tokens_used(fake) == {token}
    use("gamma")
    fake.requests.clear()
    out = json.loads(tools.vikunja_list_projects({}))
    assert out["kind"] == "not_configured" and "'gamma'" in out["error"] and fake.requests == []
    assert not tools.read_available() and not tools.status_available()


def test_a_profile_with_a_url_but_no_credential(fake, clean_env):
    configure("half", fake.url)
    assert tools.status_available() and not tools.read_available()
    assert "VIKUNJA_API_TOKEN" in json.loads(tools.vikunja_status({}))["error"]


def run_cli(capsys, *args):
    rc = cli.run(list(args))
    out = capsys.readouterr()
    return rc, out.out, out.err


def test_cli(fake, clean_env, tmp_path, capsys, monkeypatch):
    uid, token = fake.add_user("alpha")
    fake.add_project("Board", [uid])
    home = configure("alpha", fake.url, token=token)
    monkeypatch.setenv("HERMES_SESSION_PLATFORM", "rocketchat")
    desc = tmp_path / "d.md"
    desc.write_text("Some **detail**")
    rc, out, err = run_cli(capsys, "create", "--project", "Board", "--title", "From CLI", "--description-file",
                           str(desc), "--priority", "2", "--column", "Doing")
    assert rc == 0, err
    tid = json.loads(out)["id"]
    assert run_cli(capsys, "create", "--project", "Board", "--title", "From CLI")[0] == 4
    rc, out, _ = run_cli(capsys, "task", str(tid))
    updated = json.loads(out)["updated"]
    assert run_cli(capsys, "update", str(tid), "--base-updated", "2000-01-01", "--priority", "3")[0] == 3
    assert run_cli(capsys, "update", str(tid), "--base-updated", updated, "--priority", "3")[0] == 0
    assert run_cli(capsys, "move", str(tid), "--column", "Done")[0] == 0
    assert run_cli(capsys, "comment", str(tid), "--text", "done")[0] == 0
    rc, out, err = run_cli(capsys, "tasks", "--project", "Board", "--done")
    assert [t["id"] for t in json.loads(out)["tasks"]] == [tid] and token not in out + err
    log = [json.loads(x) for x in (home / "plugin-data" / "vikunja" / "audit.log").read_text().splitlines()]
    assert {e["via"] for e in log} == {"cli"} and log[-1]["by"] == {"profile": "alpha", "platform": "rocketchat"}
    use("nobody")
    with pytest.raises(SystemExit) as info:
        cli.handle(cli.build_parser().parse_args(["projects"]))
    assert info.value.code == 5


class Ctx(conftest.FakeHermes):
    def __init__(self, root):
        super().__init__(root)
        self.tools, self.skills, self.cli = {}, {}, {}

    def register_tool(self, **kw):
        self.tools[kw["name"]] = kw

    def register_skill(self, name, path, description=""):
        self.skills[name] = Path(path)

    def register_cli_command(self, **kw):
        self.cli[kw["name"]] = kw


def test_register_and_manifest(tmp_path):
    ctx = Ctx(tmp_path)
    hermes_vikunja.register(ctx)
    manifest = yaml.safe_load((ROOT / "plugin.yaml").read_text())
    assert manifest["name"] == "vikunja" and manifest["kind"] == "standalone"
    assert manifest["manifest_version"] == 2 and manifest["requires_hermes"].startswith(">=")
    assert sorted(manifest["provides_tools"]) == sorted(ctx.tools)
    assert manifest["config_schema"] == account.SETTINGS
    assert not any(spec.get("required") for spec in account.SETTINGS.values() if spec["type"] == "secret")
    assert all(kw["toolset"] == "vikunja" and kw["schema"]["name"] == n for n, kw in ctx.tools.items())
    assert ctx.skills["vikunja"].is_file() and "vikunja" in ctx.cli
    assert (ROOT / "subagent-skills" / "vikunja" / "SKILL.md").read_text().startswith("---\nname: vikunja-tasks\n")
    parser = argparse.ArgumentParser()
    ctx.cli["vikunja"]["setup_fn"](parser)
    assert parser.parse_args(["move", "4", "--column", "Done"]).vikunja_command == "move"


def test_handlers_record_the_session(fake, clean_env):
    fake_hermes = conftest.hermes()
    ctx = Ctx(clean_env)
    hermes_vikunja.register(ctx)
    account.bind(fake_hermes)
    uid, token = fake.add_user("u")
    fake.add_project("Board", [uid])
    home = configure("ops", fake.url, token=token)
    out = json.loads(ctx.tools["vikunja_create_task"]["handler"]({"project": "Board", "title": "T", "priority": 1},
                                                                task_id="t", session_id="sess-42"))
    assert out["action"] == "created", out
    entry = json.loads((home / "plugin-data" / "vikunja" / "audit.log").read_text().splitlines()[-1])
    assert entry["by"] == {"profile": "ops", "session": "sess-42"}


@pytest.mark.parametrize("how", ["token", "password"])
def test_setup(fake, clean_env, capsys, monkeypatch, how):
    uid, token = fake.add_user("u", password="pw-123456")
    use("new")
    answers = iter([fake.url, how] + (["u"] if how == "password" else []) + ["Board"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt="": token if how == "token" else "pw-123456")
    saved = {}

    def save(name, value):
        saved[name] = value
        conftest.hermes().secrets.setdefault("new", {})[name] = value
        return True

    monkeypatch.setattr(cli, "_save_secret", save)
    assert cli.cmd_setup() == 0
    settings = conftest.hermes().settings["new"]
    assert settings["url"] == fake.url and settings["projects"] == "Board"
    assert saved == ({"VIKUNJA_API_TOKEN": token} if how == "token" else {"VIKUNJA_PASSWORD": "pw-123456"})
    assert token not in capsys.readouterr().out


def test_install_subagent_skill(tmp_path):
    assert cli.cmd_install_subagent_skill([tmp_path / "skills"]) == 0
    assert (tmp_path / "skills" / "vikunja-tasks" / "SKILL.md").is_file()
    assert cli.cmd_install_subagent_skill([tmp_path / "skills"]) == 0
    other = tmp_path / "other" / "vikunja-tasks"
    other.mkdir(parents=True)
    (other / "SKILL.md").write_text("---\nname: vikunja-tasks\n---\nsomeone else's\n")
    assert cli.cmd_install_subagent_skill([tmp_path / "other"]) == 1
