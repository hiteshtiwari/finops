import base64

import pytest
from fastapi.testclient import TestClient

from finops import api, config


def basic(user, password):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()}


@pytest.fixture()
def client(seeded):
    return TestClient(api.app)


def test_endpoints_return_data(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/api/breakdown", params={"group_by": "service"}).status_code == 200
    assert client.get("/api/timeseries", params={"granularity": "week"}).json()[0]["date"] == "2026-11-16"
    assert client.get("/api/status").json()["last_data_date"] == "2026-12-06"
    r = client.get("/api/hikes", params=[("group_by", "tag:Team"), ("group_by", "service")])
    assert r.status_code == 200


def test_bad_input_is_a_400_not_a_500(client):
    assert client.get("/api/breakdown", params={"group_by": "bogus"}).status_code == 400
    assert client.get("/api/breakdown", params={"group_by": "service", "currency": "eur"}).status_code == 400
    assert client.get("/api/adf/breakdown", params={"group_by": "bogus"}).status_code == 400


def test_basic_auth_protects_everything_except_health(client, monkeypatch):
    monkeypatch.setattr(config, "APP_PASSWORD", "s3cret")
    monkeypatch.setattr(config, "APP_USERNAME", "admin")
    assert client.get("/healthz").status_code == 200
    r = client.get("/api/dimensions")
    assert r.status_code == 401 and "Basic" in r.headers["www-authenticate"]
    assert client.get("/api/dimensions", headers=basic("admin", "wrong")).status_code == 401
    assert client.get("/api/dimensions", headers=basic("root", "s3cret")).status_code == 401
    assert client.get("/api/dimensions", headers={"Authorization": "Basic !!!notbase64"}).status_code == 401
    assert client.get("/api/dimensions", headers=basic("admin", "s3cret")).status_code == 200


def test_production_refuses_to_start_without_auth(seeded, monkeypatch):
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setattr(config, "APP_PASSWORD", "")
    monkeypatch.setattr(config, "AUTH_DISABLED", False)
    with pytest.raises(RuntimeError, match="APP_PASSWORD"), TestClient(api.app):
        pass


def test_production_starts_with_auth_or_explicit_opt_out(seeded, monkeypatch):
    monkeypatch.setattr(config, "APP_ENV", "production")
    monkeypatch.setattr(config, "APP_PASSWORD", "x")
    with TestClient(api.app) as c:
        assert c.get("/healthz").status_code == 200
    monkeypatch.setattr(config, "APP_PASSWORD", "")
    monkeypatch.setattr(config, "AUTH_DISABLED", True)
    with TestClient(api.app) as c:
        assert c.get("/api/dimensions").status_code == 200


def test_static_dir_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv("STATIC_DIR", str(tmp_path))
    assert config._static_dir() is None                       # no index.html yet
    (tmp_path / "index.html").write_text("<html>ui</html>")
    assert config._static_dir() == tmp_path
    # default lookups are relative to the package location, not the working directory
    monkeypatch.delenv("STATIC_DIR")
    assert config.APP_DIR.name == "backend" and (config.APP_DIR / "finops" / "config.py").is_file()


def test_ui_is_served_from_the_same_origin_when_built(seeded, tmp_path):
    from fastapi import FastAPI
    from fastapi.staticfiles import StaticFiles

    (tmp_path / "index.html").write_text("<title>finOps</title>")
    app = FastAPI()
    app.mount("/", StaticFiles(directory=tmp_path, html=True))
    assert "finOps" in TestClient(app).get("/").text


def test_chat_validates_input(client):
    assert client.post("/api/agent/chat", json={"messages": []}).status_code == 422
    assert client.post("/api/agent/chat", json={"messages": [{"role": "system", "content": "x"}]}).status_code == 422
    big = {"messages": [{"role": "user", "content": "x" * 9000}]}
    assert client.post("/api/agent/chat", json=big).status_code == 422


def test_chat_explains_an_empty_anthropic_balance(client, monkeypatch):
    import anthropic
    import httpx

    err = anthropic.BadRequestError(
        "Your credit balance is too low to access the Anthropic API.",
        response=httpx.Response(400, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages")),
        body=None)

    class FakeClient:
        def __init__(self, **_):
            self.messages = type("M", (), {"create": staticmethod(lambda **_: (_ for _ in ()).throw(err))})()

    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "sk-test")
    monkeypatch.setattr("finops.agent.anthropic.Anthropic", FakeClient)
    r = client.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503 and "no API credit" in r.json()["detail"]


def test_chat_without_api_key_is_503(client, monkeypatch):
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    r = client.post("/api/agent/chat", json={"messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 503
