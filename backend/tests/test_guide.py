import asyncio
import sys
from types import SimpleNamespace

from cs2radar import config

HEADERS = {"Origin":"http://127.0.0.1:8765", "X-CS2Radar":"guide"}


def test_native_dialog_origin_and_fixed_actions(prod_client):
    c = prod_client
    called = []
    c.app.state.request_dialog = called.append
    assert c.get("/api/bootstrap").json()["guide"]["desktop"]
    for name in ("steamdt","ai"):
        path = "/api/guide/" + name
        assert c.post(path).status_code == 403
        assert c.post(path,headers={"Origin":"https://example.com","X-CS2Radar":"guide"}).status_code == 403
        assert c.post(path,headers=HEADERS,json={"credential":"no"}).status_code == 400
        assert c.post(path,headers=HEADERS).status_code == 200
    assert called == ["steamdt","ai"]
    assert c.post("/api/guide/anything",headers=HEADERS).status_code == 404
    assert c.post("/api/demo/start",json={}).status_code == 200
    assert c.post("/api/guide/steamdt",headers=HEADERS).status_code == 409
    assert len(called) == 2


def test_skipping_survives_demo_without_creating_items(prod_client):
    c = prod_client
    def boot():
        return c.get("/api/bootstrap").json()
    assert not boot()["guide"]["dismissed"]
    assert not boot()["guide"]["desktop"]
    assert c.post("/api/guide/ai",headers=HEADERS).status_code == 404
    assert c.post("/api/guide/dismiss",headers=HEADERS).status_code == 200
    assert c.post("/api/demo/start",json={}).json()["demo"]
    assert not c.post("/api/demo/stop",json={}).json()["demo"]
    assert boot()["guide"]["dismissed"] and boot()["first_run"]


def test_credential_changes_no_network_or_paid_analysis(make_app_client, monkeypatch):
    client, svc = make_app_client()
    fake = SimpleNamespace(keys={})
    monkeypatch.setitem(sys.modules, "desktop_keys", fake)
    monkeypatch.setattr(config, "steamdt_key", lambda:fake.keys.get("steamdt"))
    monkeypatch.setattr("cs2radar.ai.deepseek.credential",lambda:("dashscope",fake.keys.get("ai")))
    asyncio.run(svc.tick())
    assert svc.scheduler.state()["pending"] == 0
    hidden = "local-test-placeholder"
    asyncio.run(svc.apply_desktop_settings({"steamdt":hidden, "ai":hidden,"provider":"dashscope"}))
    state = client.get("/api/bootstrap").json()
    assert hidden not in str(state)
    assert state["steamdt"]["configured"] and not state["steamdt"]["last_success_at"]
    assert not state["ai"]["enabled"]
    svc.ai_budget.set_enabled(True)
    asyncio.run(svc.apply_desktop_settings({}))
    assert not svc.ai_budget._settings().get("enabled")
    assert not client.get("/api/bootstrap").json()["steamdt"]["configured"]
