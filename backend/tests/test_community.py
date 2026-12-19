import httpx
import pytest

from cs2radar.inventory import community

URL = "/api/inventory/steam"
ID = ("7656119" + "0" * 9 + "1")


def page(*ids):
    return {
        "success": 1, "total_inventory_count": len(ids),
        "assets": [{"appid": 730, "contextid": "2", "assetid": str(i), "amount": "1",
                    "classid": "22", "instanceid": "0"} for i in ids],
        "descriptions": [{"appid": 730, "classid": "22", "instanceid": "0",
                          "tradable": 1, "market_hash_name": "AK-47 | Case Hardened (Field-Tested)"}],
    }


def preview(client, *ids):
    response = client.post(URL + "/preview", json={"profile": ID, "snapshot": page(*ids)})
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, body):
    return client.post(URL + "/confirm", json={"token": body["token"]})


def test_snapshot_preserves_manual_costs_and_local_items(make_app_client):
    client, svc = make_app_client()
    initial = preview(client, 1, 2)
    assert not svc._load_holdings()
    assert confirm(client, initial).status_code == 200
    assert confirm(client, initial).status_code == 409
    assert client.get(URL).json()["steam_id"] == ID
    assert client.post("/api/inventory/items", json={"market_hash_name":"Other", "quantity":1}).is_success
    stale = preview(client, 1, 3)
    svc.db.conn.execute("UPDATE holdings SET acquired_price_cents=12001 WHERE asset_id='1'")
    assert confirm(client, stale).status_code == 409
    change = preview(client, 1, 3)
    assert change["summary"]["removed"] == 1
    assert change["summary"]["unchanged"] == 1
    assert confirm(client, change).is_success
    holdings = {h["asset_id"]: h for h in svc._load_holdings()}
    assert len(holdings) == 3 and "2" not in holdings
    assert holdings["1"]["acquired_price_cents"] == 12001
    assert preview(client, 1, 3)["summary"]["unchanged"] == 2
    assert client.post(URL + "/preview",json={"profile":("7656119" + "0" * 9 + "2"),"snapshot":page(4)}).status_code == 422


@pytest.mark.parametrize("snapshot", [page(), page(1,1), dict(page(1),more_items=1),
    dict(page(1),total_inventory_count=2),dict(page(1),descriptions=[]),{"success":0}])
def test_keep_last_good(prod_client,snapshot):
    assert confirm(prod_client, preview(prod_client, 3)).is_success
    assert prod_client.post(URL + "/preview",json={"profile":ID,"snapshot":snapshot}).status_code == 422
    assert prod_client.get("/api/holdings").json()["total"] == 1


@pytest.mark.asyncio
async def test_pages():
    def respond(request):
        assert request.url.host == "steamcommunity.com"
        if request.url.path == "/id/test/":
            return httpx.Response(200,text='var g_rgProfileData = {"steamid":"' + ID + '"};')
        if "start_assetid" in request.url.params:
            assert request.url.params["start_assetid"] == "12"
            return httpx.Response(200,json=dict(page(13),total_inventory_count=2))
        return httpx.Response(200,json=dict(page(12),total_inventory_count=2,more_items=1,last_assetid="12"))
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        assert await community.resolve_profile(client, community.HOST + "/id/test/") == ID
        assert len(await community.read_inventory(client, ID)) == 2


def test_rate_limit(prod_client,monkeypatch):
    calls = []
    async def limited(*args):
        calls.append(1)
        raise community.InventoryError("限流",429,600)
    monkeypatch.setattr(community,"read_inventory",limited)
    for _ in range(2):
        assert prod_client.post(URL + "/preview",json={"profile":ID}).status_code == 429
    assert calls == [1]
    assert prod_client.get(URL).json()["retry_after"] > 500
    assert prod_client.post(URL + "/preview",json={"profile":"https://example.com/id/test"}).status_code == 422


def test_crossed_bid(make_app_client):
    _, svc = make_app_client()
    name = "AK-47 | Case Hardened (Field-Tested)"
    svc._store_quotes([{"market_hash_name":name,"platform":"youshu","currency":"CNY",
                        "bid_price":"5860","sell_price":"1147.99"}],svc.clock.now_iso())
    row = svc._quote_rows([name])[name][0]
    assert row["sell_price_cents"] == 114799
    assert row["excluded_bid_cents"] == 586000
    assert row["bid_price_cents"] is None
    assert svc._bid_series(name) == []


def test_rollback_after_snapshot_failure(make_app_client, monkeypatch):
    client, svc = make_app_client()
    body = preview(client, 11)
    def fail(*args, **kwargs):
        raise RuntimeError("snapshot failed")
    monkeypatch.setattr(svc, "record_holdings_snapshot", fail)
    with pytest.raises(RuntimeError):
        confirm(client, body)
    assert not svc._load_holdings()
    assert not client.get(URL).json()["last_import"]


def test_detail_refresh(make_app_client, monkeypatch):
    import asyncio
    client, svc = make_app_client()
    assert confirm(client, preview(client, 123)).is_success
    name = svc._load_holdings()[0]["market_hash_name"]
    async def avg(subject):
        return {"avg_price":"1227.19","market_hash_name":subject,"currency":"CNY"}
    monkeypatch.setattr(svc.steam, "get_item_average_price_7d", avg)
    svc.enqueue_scope("item_detail", market_hash_name=name)
    assert {"kline", "avg", "price_batch"} <= {t.kind for t in svc.scheduler._pending}
    task = next(t for t in svc.scheduler._pending if t.kind == "avg")
    asyncio.run(svc.run_task(task))
    svc._store_kline(name, [{"time":"2026-12-19T00:00:00Z","close":"1100"}], svc.clock.now_iso())
    item = client.get("/api/holdings/123").json()
    assert item["average_7d"]["price_cents"] == 122719
    assert item["daily_bars"][0]["close"] == "1100"
    lookup = client.get("/api/market/item").json()
    assert lookup["name"] == name
    assert lookup["average_7d"] == item["average_7d"]
    assert lookup["daily_bars"] == item["daily_bars"]


def test_mixed_tradability_and_order_depth(make_app_client):
    client, svc = make_app_client()
    assert confirm(client, preview(client, 1, 2, 3)).is_success
    svc.db.conn.execute("UPDATE holdings SET tradable=0 WHERE asset_id='1'")
    name = svc._load_holdings()[0]["market_hash_name"]
    svc._store_quotes([{"market_hash_name":name,"platform":"buff","currency":"CNY",
                        "update_time":svc.clock.now_iso(),"bid_price":"1100","sell_price":"1147.99",
                        "bid_count":1}],svc.clock.now_iso())
    dashboard = client.get("/api/dashboard").json()
    assert dashboard["quick_sale"]["known_quantity"] == 1
    assert dashboard["quick_sale"]["restricted_quantity"] == 1
    assert sum(p["quick_sale_total_cents"] or 0 for p in dashboard["positions"]) == 110000
    assert dashboard["positions"][0]["quick_sale_total_cents"] is None


def test_demo_isolation(demo_client):
    assert demo_client.post(URL + "/preview",json={"profile": ID,"snapshot":page(1)}).status_code == 409


def test_buff_reconcile_preserves_cost(make_app_client):
    client, svc = make_app_client()
    name = page(1)["descriptions"][0]["market_hash_name"]
    assert confirm(client, preview(client, 1)).is_success
    for notes in ("[BUFF待匹配] cost", "private manual"):
        assert client.post("/api/inventory/items",json={"market_hash_name":name,
            "acquired_price_cny":"36.78", "notes":notes, "quantity":1, "tradable":False}).is_success
    assert preview(client, 1)["matches"] == []
    incoming = preview(client, 1, 2)
    assert incoming["matches"] == [{"name":name,"asset":"2"}]
    assert not incoming["added"] and not incoming["removed"]
    assert confirm(client,incoming).is_success
    assert len(svc._load_holdings()) == 3
    item = next(h for h in svc._load_holdings() if h["asset_id"]=="2")
    assert item["acquired_price_cents"] == 3678 and item["tradable"] and not item["local_only"]
    assert preview(client, 1, 2)["summary"]["unchanged"] == 2


def test_buff_identical_partial_match(make_app_client):
    client, svc = make_app_client()
    name = page(1)["descriptions"][0]["market_hash_name"]
    for _ in range(3):
        assert client.post("/api/inventory/items",json={"market_hash_name":name,
            "notes":"[BUFF待匹配] identical", "quantity":1, "tradable":False}).is_success
    for n in [1, 2, 3]:
        assert confirm(client,preview(client, *range(1,n+1))).is_success
        assert len(svc._load_holdings()) == 3
        assert client.get('/api/bootstrap').json()['buff_pending'] == 3 - n


def test_image_guard(prod_client):
    assert prod_client.get("/api/item-images/not-an-image").status_code == 404
    assert prod_client.get("/api/item-images/"+"0"*64).status_code == 404


def test_next_window_prioritizes_unquoted_holdings(make_app_client, monkeypatch):
    client, svc = make_app_client()
    names = [f"Item {i:03}" for i in range(101)]
    svc._store_quotes([{"market_hash_name":names[0],"platform":"buff","currency":"CNY",
                        "sell_price":"1.50"}], svc.clock.now_iso())
    assert client.post("/api/inventory/items", json={"market_hash_name":names[0], "quantity":1}).is_success
    monkeypatch.setattr(svc, "_load_holdings", lambda: [{"market_hash_name": n} for n in names])
    tasks = []
    monkeypatch.setattr(svc.scheduler, "enqueue", tasks.append)
    svc.enqueue_scope("holdings")
    chunks = [t.payload["names"] for t in tasks if t.kind == "price_batch"]
    assert chunks == [names[1:], names[:1]]


def test_partial_incremental_then_complete(make_app_client):
    client, svc = make_app_client()
    assert confirm(client, preview(client, 1, 2)).is_success
    svc.db.conn.execute("UPDATE holdings SET acquired_price_cents=3456 WHERE asset_id='1'")
    data = {"profile": ID, "allow_partial": True, "snapshot": dict(page(2, 3), total_inventory_count=4)}
    for count in (1, 0):
        body = client.post(URL + "/preview", json=data).json()
        assert body["summary"]["removed"] == 0 and body["summary"]["added"] == count
        assert confirm(client, body).json()["count"] == 2
        assert len(svc._load_holdings()) == 3
        assert client.get("/api/bootstrap").json()["steam_coverage"] == {"reported":4, "visible":2, "missing":2}
    assert next(h for h in svc._load_holdings() if h["asset_id"] == "1")["acquired_price_cents"] == 3456
    full = preview(client, 2, 3, 4)
    assert full["summary"]["removed"] == 1
    assert confirm(client, full).is_success
    assert client.get(URL).json()["coverage"]["missing"] == 0


@pytest.mark.parametrize("bad", [page(), page(1,1), dict(page(1),more_items=1),
    dict(page(1,2),total_inventory_count=1),dict(page(1),descriptions=[])])
def test_partial_reject_invalid(prod_client, bad):
    assert prod_client.post(URL + "/preview", json={"profile":ID,"allow_partial":True,"snapshot":bad}).status_code == 422
