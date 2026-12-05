"""Settings, sign-in, and the HTTP client's safety rules."""
from __future__ import annotations

import json
import time

import pytest
from conftest import configure, jwt, use

from hermes_vikunja import account, env_scrub
from hermes_vikunja.client import VikunjaClient, VikunjaError


def test_unconfigured_profile(clean_env):
    use("ops")
    assert account.resolve() is None
    with pytest.raises(account.ConfigError, match="not configured for the Hermes profile 'ops'"):
        account.require()


def test_outside_hermes_there_is_no_secret(monkeypatch):
    monkeypatch.undo()
    monkeypatch.setenv("VIKUNJA_API_TOKEN", "tk_ambient")
    assert account.get_secret("VIKUNJA_API_TOKEN") is None


def test_a_named_username_means_password_sign_in(clean_env):
    configure("a", "https://t.example.com", token="tk_123456", username="bot", password="pw123456")
    assert account.require().credentials() == {"username": "bot", "password": "pw123456"}
    configure("k", "https://t.example.com", token="tk_123456")
    assert account.require().credentials() == {"api_token": "tk_123456"}
    configure("n", "https://t.example.com", token="tk_123456", username="bot")
    with pytest.raises(account.ConfigError, match="VIKUNJA_PASSWORD"):
        account.require().credentials()


@pytest.mark.parametrize("url,extra,ok", [
    ("https://t.example.com", {}, True), ("http://t.internal", {}, False),
    ("http://t.internal", {"allow_http": True}, True), ("http://127.0.0.1:3456", {}, True),
    ("https://t.example.com", {"ca_file": "certs/ca.pem"}, False),
])
def test_url_and_ca_rules(clean_env, url, extra, ok):
    configure("a", url, token="tk_" + "x" * 10, **extra)
    if ok:
        account.require()
    else:
        with pytest.raises(account.ConfigError):
            account.require()


def test_project_settings(clean_env):
    configure("a", "https://t.example.com", token="tk_x123456", projects="Board, 7", tools="READ")
    acct = account.require()
    assert acct.read_projects == ["Board", "7"] and acct.write_projects == ["Board", "7"] and acct.tool_mode == "read"


def test_env_scrub_covers_the_secrets(monkeypatch):
    import sys
    assert {"VIKUNJA_API_TOKEN", "VIKUNJA_PASSWORD"} <= env_scrub.SECRET_ENV_KEYS
    fake = type(sys)("tools.environments.local_env_policy")
    fake._ALWAYS_STRIP_KEYS = frozenset({"GH_TOKEN"})
    monkeypatch.setitem(sys.modules, "tools", type(sys)("tools"))
    monkeypatch.setitem(sys.modules, "tools.environments.local_env_policy", fake)
    monkeypatch.setenv(env_scrub.SWITCH_ENV, "off")
    assert env_scrub.install() is False and fake._ALWAYS_STRIP_KEYS == frozenset({"GH_TOKEN"})
    monkeypatch.delenv(env_scrub.SWITCH_ENV)
    assert env_scrub.install() is True and env_scrub.SECRET_ENV_KEYS <= fake._ALWAYS_STRIP_KEYS


# --------------------------------------------------------------------------- client
def test_redirects_are_not_followed(fake):
    _, token = fake.add_user("bot")
    fake.redirect_to = "http://127.0.0.1:9/steal"
    with pytest.raises(VikunjaError, match="redirect"):
        VikunjaClient(fake.url, {"api_token": token}).call("GET", "/info")


def test_credential_never_in_errors(fake):
    _, token = fake.add_user("bot")
    c = VikunjaClient(fake.url, {"api_token": token})
    c.url = "http://127.0.0.1:9/" + token
    with pytest.raises(VikunjaError) as info:
        c.call("GET", "/info")
    assert token not in str(info.value)


def test_reads_retry_changes_do_not(fake):
    uid, token = fake.add_user("bot")
    pid = fake.add_project("Board", [uid])
    c = VikunjaClient(fake.url, {"api_token": token})
    fake.fail[("GET", "/api/v2/info")] = [503, 2]
    assert c.call("GET", "/info")["version"]
    fake.fail[("POST", f"/api/v2/projects/{pid}/tasks")] = [502, 1]
    with pytest.raises(VikunjaError) as info:
        c.call("POST", f"/projects/{pid}/tasks", body={"title": "x"})
    assert info.value.maybe_applied and "may or may not" in str(info.value) and not fake.tasks
    fake.fail[("POST", f"/api/v2/projects/{pid}/tasks")] = [429, 1]
    c.call("POST", f"/projects/{pid}/tasks", body={"title": "x"})
    assert len(fake.tasks) == 1


def test_wrong_password_is_not_retried(fake):
    fake.add_user("bot", password="right-pass")
    with pytest.raises(VikunjaError, match="wrong username or password"):
        VikunjaClient(fake.url, {"username": "bot", "password": "wrong-pass"}).call("GET", "/user")
    assert fake.logins == 1


def test_sign_in_rate_limit_waits_once(fake, monkeypatch):
    from hermes_vikunja import client
    waits = []
    monkeypatch.setattr(client.time, "sleep", waits.append)
    fake.add_user("bot", password="pw-123456")
    fake.login_limit = (0, 7)
    with pytest.raises(VikunjaError, match="rate limit"):
        VikunjaClient(fake.url, {"username": "bot", "password": "pw-123456"}).call("GET", "/user")
    assert fake.logins == 2 and waits == [7.0]


def test_sessions_are_reused_across_processes_through_the_file(fake, tmp_path):
    fake.add_user("bot", password="pw-123456")
    f = tmp_path / "session.json"
    creds = {"username": "bot", "password": "pw-123456"}
    VikunjaClient(fake.url, creds, session_file=f).call("GET", "/user")
    from hermes_vikunja import client
    client.forget_sessions()  # a new process
    VikunjaClient(fake.url, creds, session_file=f).call("GET", "/user")
    assert fake.logins == 1 and oct(f.stat().st_mode & 0o777) == "0o600"
    assert "pw-123456" not in f.read_text()
    client.forget_sessions()  # another password: the saved session is not used
    fake.users[1]["password"] = "pw-changed"
    VikunjaClient(fake.url, {"username": "bot", "password": "pw-changed"}, session_file=f).call("GET", "/user")
    assert fake.logins == 2


def test_an_expired_saved_session_is_not_used(fake, tmp_path):
    fake.add_user("bot", password="pw-123456")
    f = tmp_path / "session.json"
    c = VikunjaClient(fake.url, {"username": "bot", "password": "pw-123456"}, session_file=f)
    f.write_text(json.dumps({"key": c._file_key(), "token": jwt(1, ttl=-5)}))
    c.call("GET", "/user")
    assert fake.logins == 1


def test_a_rejected_session_signs_in_again_once(fake):
    fake.add_user("bot", password="pw-123456")
    c = VikunjaClient(fake.url, {"username": "bot", "password": "pw-123456"})
    c.call("GET", "/user")
    fake.sessions.clear()  # the server forgot it
    c.call("GET", "/user")
    assert fake.logins == 2


def test_token_errors_explain_401(fake):
    with pytest.raises(VikunjaError, match="lacks the permission"):
        VikunjaClient(fake.url, {"api_token": "tk_unknown_123"}).call("GET", "/user")
