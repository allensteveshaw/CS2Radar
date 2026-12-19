import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from cs2radar.analytics import research
from cs2radar.ai import deepseek
from cs2radar.adapters.steamdt import SteamDTClient, SteamDTError

NOW = "2026-12-19T10:00:00Z"

def bars(values):
    now = datetime.fromisoformat(NOW.replace("Z", "+00:00"))
    return [{"time": (now - timedelta(days=len(values)-i)).isoformat(), "close": value}
            for i, value in enumerate(values)]

def valuation(p):
    return dict(median_sell_price_cents=p*100, quick_sale_gross_per_item_cents=p*95,
                platform_quotes=[dict(platform=name, included_in_median=True, update_time=NOW,
                                      sell_price_cents=p*100, bid_price_cents=p*95, bid_count=3)
                                 for name in ("buff","c5")])

def check(values,p,held=False,**kw):
    return research.setup(bars(values),bars([100]*90),valuation(p),NOW,held=held,**kw)

def test_reversal_requires_stabilization_and_confirmed_data():
    v=[110]*80+[99]*7+[96,97,98]
    assert check(v,99)["action"]=="buy"
    assert check(v,99,locked=True)["action"]=="wait"
    assert check(v,99,special=True)["action"]=="wait"
    assert check(v[:-3]+[98,97,96],96)["action"]=="wait"
    assert check(v[-19:],99)["blockers"]
    assert research.setup(bars(v),[],valuation(99),NOW)["action"]=="wait"
    for bad in ["bid_count","update_time"]:
        val=valuation(99)
        for q in val["platform_quotes"]:
            q[bad]=0 if bad=="bid_count" else "2025-01-01T00:00:00Z"
        assert research.setup(bars(v),bars([100]*90),val,NOW)["blockers"]

def test_reduce_only_on_holdings():
    v=[100]*86+[95,94,92,89]
    assert check(v,87,True)["action"]=="reduce"
    assert check(v,87)["action"]=="wait"
    v=[90]*85+[109,110,112,110,108]
    assert check(v,105,True)["action"]=="trim"
    assert check(v,105)["action"]=="wait"

def test_calendar_continuity_and_latest_sample():
    v=bars([100]*90)
    duplicate=[dict(v[-1],close=250,time="2026-12-18T11:00:00Z")]
    values=research.series(duplicate+v+[dict(time=NOW,close='nan')])
    assert len(values)==90 and values[-1]['close']==250
    del v[-9]
    assert research.setup(v,bars([100]*90),valuation(100),NOW)["metrics"]["days"]==8

def test_review_includes_units_and_excludes_invented_age():
    result=check([100]*90,101)
    result["metrics"]["fresh"]=4
    prompt=research.review_prompt(result)
    assert "4个平台" in prompt and "101.00元" in prompt and "fresh" not in prompt
    assert not research.valid_review(prompt,"数据新鲜度仅4天")
    assert not research.valid_review(prompt,"现价约¥191.35")
    assert research.valid_review(prompt,"24小时内4个平台可用，现价101元，90日分位较高。")
    assert research.valid_review(prompt,"最新7日涨跌持平，4个平台数据可用。")
    assert not research.valid_review(prompt,"在售中位价为1元。")

@pytest.mark.parametrize("mismatch",[False,True])
def test_flat_single_platform_quotes(monkeypatch,mismatch):
    c=SteamDTClient(lambda: None, allow_network=False)
    async def fake(*args,**kw):
        row=dict(platform="BUFF",sellPrice=5,sellCount=6,biddingPrice=4,biddingCount=7,updateTime=1797698823)
        if mismatch:
            row["marketHashName"]="other"
        return {"success":True,"data":[row]}
    monkeypatch.setattr(c,"_open_json",fake)
    if mismatch:
        with pytest.raises(SteamDTError):
            asyncio.run(c.open_price_single("target"))
    else:
        result=asyncio.run(c.open_price_single("target"))
        assert result[0]["market_hash_name"]=="target" and float(result[0]["sell_price"])==5

def test_plan_key_never_reaches_transport(monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY","sk-sp-fake")
    def fail(*args):
        pytest.fail("must not send a plan key")
    assert deepseek.call_deepseek("hello",transport=fail)["status"]=="not_configured"

def test_research_endpoint_missing_data_and_redaction(prod_client,monkeypatch):
    monkeypatch.setenv("DASHSCOPE_API_KEY","sk-sp-fake")
    name="do not send my private notes"
    item=prod_client.get("/api/market/research",params={"name":name}).json()
    assert name not in item["prompt"]
    assert item["advice"]["blockers"] and not item["ai_enabled"] and item["token_plan"]
    res=prod_client.post("/api/ai/analyze",json={"subject":name}).json()
    assert res["mode"]=="rules" and name not in res["copyable_summary"]
    assert prod_client.get("/api/market/research",params={"name":" "}).status_code==422

@pytest.mark.parametrize("env,domain,model",[
    ("DEEPSEEK_API_KEY","https://api.deepseek.com/","deepseek-flash"),
    ("DASHSCOPE_API_KEY","https://dashscope.aliyuncs.com/","deepseek-v4.1-flash-1214")])
def test_standard_endpoints(monkeypatch,env,domain,model):
    monkeypatch.setenv(env,"sk-fake-test-only")
    def transport(url,h,b,t):
        assert url.startswith(domain) and json.loads(b)["model"]==model
        return 200,json.dumps({"choices":[{"message":{"content":"行情依据仍然不足，建议继续观察。"}}]})
    assert deepseek.call_deepseek('test',transport=transport)["ok"]


def test_paid_analysis_reuse_and_expiration(make_app_client, monkeypatch):
    client, svc = make_app_client()
    monkeypatch.setenv("DASHSCOPE_API_KEY", "sk-test-only")
    svc.ai_budget.set_enabled(True)
    calls = []
    def fake(*args, **kwargs):
        calls.append(kwargs["prompt"])
        return deepseek.AIResult(True, "ai", "低位未确认，等待更多承接证据。", "ok")
    monkeypatch.setattr("cs2radar.service.call_with_budget", fake)
    monkeypatch.setattr("cs2radar.service.val_mod.estimate_valuation", lambda *a, **kw: valuation(100))
    monkeypatch.setattr(svc, "market_item", lambda name: {"name":name, "quotes":[], "daily_bars":bars([100]*90)})
    monkeypatch.setattr(svc, "broad_history", lambda: bars([100]*90))
    def analyze():
        return client.post("/api/ai/analyze",json={"subject":"AK-47 | test"}).json()
    assert analyze()["cached"] is False
    svc.clock.advance(minutes=14)
    assert analyze()["cached"] and len(calls)==1
    svc.clock.advance(minutes=1)
    assert not analyze()["cached"] and len(calls)==2
    svc.ai_budget.set_paused(True)
    assert analyze()["mode"]=="rules" and len(calls)==2
    assert client.post("/api/ai/analyze", json={"subject":""}).status_code==400
