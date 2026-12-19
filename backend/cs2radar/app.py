"""FastAPI application: loopback-only single-user local service.

- Host allow-list (127.0.0.1 / localhost / [::1] with optional port)
- Write-request Origin / Sec-Fetch-Site same-origin checks
- Serves the built frontend (web/dist) and /api
- SPA fallback for client-side routes
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import urllib.parse
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from starlette.datastructures import UploadFile as StarletteUploadFile

from . import config
from .clock import Clock
from .inventory import csv_import as inv_csv
from .inventory.community import CommunityImport, InventoryError
from .service import AppService

MAX_BODY_BYTES = 3 * 1024 * 1024
MAX_CSV_BYTES = 2 * 1024 * 1024


def _parse_multipart(content_type: str, body: bytes) -> tuple[dict[str, str], dict[str, bytes]]:
    """Minimal multipart/form-data parser using stdlib email (no python-multipart dependency)."""
    from email.parser import BytesParser
    from email.policy import HTTP

    fields: dict[str, str] = {}
    files: dict[str, bytes] = {}
    if "boundary=" not in content_type:
        raise ValueError("multipart 缺少 boundary")
    head = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8")
    msg = BytesParser(policy=HTTP).parsebytes(head + body)
    if not msg.is_multipart():
        raise ValueError("multipart 格式错误")
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if not name:
            continue
        payload = part.get_payload(decode=True) or b""
        filename = part.get_filename()
        if filename is not None:
            files[str(name)] = payload
        else:
            charset = part.get_content_charset() or "utf-8"
            try:
                fields[str(name)] = payload.decode(charset, errors="strict")
            except Exception:
                fields[str(name)] = payload.decode("utf-8", errors="replace")
    return fields, files
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]", "testserver", "testclient"}


def _error(status: int, code: str, message: str, detail: Any = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message}}
    if detail is not None:
        body["error"]["detail"] = detail
    return JSONResponse(body, status_code=status)


def _host_name(host_header: str | None) -> str:
    if not host_header:
        return ""
    h = host_header.strip().lower()
    if h.startswith("["):
        end = h.find("]")
        return h[: end + 1] if end != -1 else h
    return h.split(":")[0]


def create_app(settings: config.Settings | None = None, *, clock: Clock | None = None,
               steam_client=None, run_loop: bool | None = None, tick_interval: float = 1.0,
               refresh_intervals: dict[str, int] | None = None) -> FastAPI:
    settings = settings or config.Settings.default()
    svc = AppService(settings, clock or Clock(), steam_client=steam_client,
                     run_loop=True if run_loop is None else run_loop, tick_interval=tick_interval,
                     refresh_intervals=refresh_intervals)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.loop = asyncio.get_running_loop()
        await svc.startup()
        try:
            yield
        finally:
            await svc.shutdown()

    app = FastAPI(title="CS2Radar", version=config.VERSION, docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.service = svc
    app.state.settings = settings

    # ------------------------------------------------------------------ middleware
    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = _host_name(request.headers.get("host"))
        if host not in ALLOWED_HOSTS:
            return _error(403, "host_not_allowed", "仅允许通过 127.0.0.1 / localhost 访问")
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin:
                try:
                    port = os.environ.get("CS2RADAR_PORT") or str(settings.port)
                    allowed_origins = {f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://127.0.0.1", f"http://localhost"}
                    if origin not in allowed_origins:
                        return _error(403, "origin_not_allowed", "跨站写请求已拒绝")
                except Exception:
                    return _error(403, "origin_not_allowed", "跨站写请求已拒绝")
            sfs = (request.headers.get("sec-fetch-site") or "").lower()
            if sfs and sfs not in ("same-origin", "same-site", "none"):
                return _error(403, "cross_site_write_blocked", "跨站写请求已拒绝")
        # body size limit for API requests
        if request.url.path.startswith("/api/") and request.method in ("POST", "PUT", "PATCH", "DELETE"):
            cl = request.headers.get("content-length")
            if cl:
                try:
                    if int(cl) > MAX_BODY_BYTES:
                        return _error(413, "payload_too_large", "请求体超过大小限制")
                except ValueError:
                    pass
        resp = await call_next(request)
        if svc.demo and request.url.path.startswith("/api/"):
            resp.headers["X-CSR-Demo"] = "1"
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        return resp

    async def read_json(request: Request) -> dict[str, Any]:
        raw = await request.body()
        if len(raw) > MAX_BODY_BYTES:
            raise ValueError("payload_too_large")
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as e:
            raise ValueError(f"invalid_json") from e
        if not isinstance(data, dict):
            raise ValueError("invalid_json")
        return data

    def _with_demo(payload: dict[str, Any]) -> dict[str, Any]:
        if isinstance(payload, dict):
            payload.setdefault("demo", svc.demo)
        return payload

    # ------------------------------------------------------------------ health & bootstrap
    @app.get("/api/health")
    async def health():
        try:
            svc.db.conn.execute("SELECT 1").fetchone()
            db_ok = True
        except Exception:
            db_ok = False
        return {"status": "ok" if db_ok else "degraded", "version": config.VERSION, "time": svc.clock.now_iso(),
                "db": "ok" if db_ok else "error", "demo": svc.demo, "running": svc._loop_task is not None and not svc._loop_task.done(),  # noqa: SLF001
                "last_tick": svc._last_tick}  # noqa: SLF001

    @app.get("/api/bootstrap")
    async def bootstrap():
        result = svc.bootstrap()
        result["guide"] = {"desktop": callable(getattr(app.state, "request_dialog", None)),
                           "dismissed": (config.DATA_DIR / ".intro-seen").exists(),
                           "catalog": len(display_items)}
        return _with_demo(result)

    @app.post("/api/guide/{action}")
    async def guide_action(action: str, request: Request):
        # Only open the native editor. This endpoint never accepts credentials.
        if request.headers.get("origin") != str(request.base_url).rstrip("/") or request.headers.get("x-cs2radar") != "guide":
            return _error(403, "origin", "请在本机看板中操作")
        if await request.body():
            return _error(400, "unexpected_body", "此操作不接收填写内容")
        if action == "dismiss":
            (config.DATA_DIR / ".intro-seen").touch()
        elif action in ("steamdt", "ai") and callable(getattr(app.state, "request_dialog", None)):
            if svc.demo:
                return _error(409, "demo", "请先退出演示")
            app.state.request_dialog(action)
        else:
            return _error(404, "unsupported", "请在桌面版中打开")
        return {"ok": True}

    @app.get("/api/live")
    async def live():
        return svc.live_snapshot()

    @app.get("/api/events")
    async def events(request: Request):
        async def gen():
            q = svc.subscribe()
            try:
                yield "retry: 3000\n\n"
                init = svc.live_snapshot()
                yield f"event: snapshot\ndata: {json.dumps(init, ensure_ascii=False)}\n\n"
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        payload = await asyncio.wait_for(q.get(), timeout=15.0)
                        yield f"event: snapshot\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
            finally:
                svc.unsubscribe(q)

        return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    # ------------------------------------------------------------------ dashboard / holdings / inventory
    @app.get("/api/dashboard")
    async def dashboard(range: str = "7d"):
        if svc._last_dashboard is None or range != "7d":  # noqa: SLF001
            dash = await asyncio.to_thread(svc.compute_dashboard, range)
        else:
            dash = svc._last_dashboard  # noqa: SLF001
        return dash

    @app.get("/api/holdings")
    async def holdings():
        items = await asyncio.to_thread(svc.holdings_list)
        return {"items": items, "total": len(items), "demo": svc.demo}

    catalog_file = config.DATA_DIR / "item-catalog.json"
    display_items = {}
    for source in (config.PROJECT_DIR / "public-items.json", catalog_file):
        try:
            items = json.loads(source.read_bytes())
            if isinstance(items, dict):
                display_items.update({k:v for k,v in items.items() if isinstance(v,dict) and isinstance(v.get("zh"),str)})
        except (OSError, ValueError):
            pass

    def terms(text):
        return re.sub(r"[\s|·.（）()★™_\-]+", "", text.casefold())

    search_index = [(name,terms(name),terms(item["zh"])) for name,item in display_items.items()]

    @app.get("/api/market/search")
    async def search_items(q: str = ""):
        words = [terms(word) for word in q.strip()[:180].split() if terms(word)]
        if not words:
            return {"items":[]}
        def find():
            query = "".join(words)
            found = []
            for name,en,zh in search_index:
                if all(w in en or w in zh for w in words):
                    rank = 0 if query in (en,zh) else 1 if en.startswith(query) or zh.startswith(query) else 2
                    found.append((rank,len(name),name))
            return {"total":len(found), "items":[{"name":n, **display_items[n]} for _,_,n in sorted(found)[:30]]}
        return await asyncio.to_thread(find)

    @app.get("/api/market/research")
    async def research_item(name: str):
        if not name.strip() or len(name)>200:
            return _error(422,"invalid_name","请指定单个饰品")
        info = await asyncio.to_thread(svc.research_item, name)
        info["display"] = display_items.get(name)
        return info

    @app.get("/api/item-display")
    async def item_display():
        names = {h["market_hash_name"] for h in svc._load_holdings()}
        names.update(row[0] for row in svc.db.conn.execute("SELECT market_hash_name FROM watchlist"))
        names.update(row[0] for row in svc.db.conn.execute("SELECT DISTINCT market_hash_name FROM quotes"))
        return {name: display_items[name] for name in names if name in display_items}

    @app.get("/api/item-images/{key}")
    async def item_image(key: str):
        if re.fullmatch("[0-9a-f]{64}", key):
            path = config.DATA_DIR / "item-images" / (key + ".png")
            if path.is_file() and not path.is_symlink():
                return FileResponse(path, media_type="image/png", headers={"Cache-Control":"private, max-age=604800"})
        return _error(404, "image_missing", "没有对应的饰品图片")

    @app.get("/api/holdings/{item_id}")
    async def holding_detail(item_id: str):
        d = await asyncio.to_thread(svc.holdings_detail, item_id)
        if d is None:
            return _error(404, "not_found", "未找到该持仓")
        return _with_demo(d)

    @app.get("/api/inventory/items")
    async def inventory_items(search: str | None = None, sort: str | None = None, tradable: str | None = None, has_cost: str | None = None):
        items = await asyncio.to_thread(svc.holdings_list)
        if search:
            q = search.lower()
            items = [i for i in items if q in i["market_hash_name"].lower() or q in (i.get("asset_id") or "").lower() or q in (i.get("notes") or "").lower()]
        if tradable in ("true", "false", "unknown"):
            if tradable == "unknown":
                items = [i for i in items if i.get("tradable") is None]
            else:
                want = tradable == "true"
                items = [i for i in items if i.get("tradable") is want]
        if has_cost in ("true", "false"):
            want = has_cost == "true"
            items = [i for i in items if (i.get("acquired_price_cents") is not None) is want]
        keymap = {
            "mv_desc": lambda i: -(i.get("market_value_cents") or -1),
            "mv_asc": lambda i: (i.get("market_value_cents") is None, i.get("market_value_cents") or 0),
            "pnl_desc": lambda i: -(i.get("pnl_cents") if i.get("pnl_cents") is not None else -10**15),
            "pnl_asc": lambda i: (i.get("pnl_cents") is None, i.get("pnl_cents") or 0),
            "name": lambda i: i["market_hash_name"].lower(),
            "qty_desc": lambda i: -int(i["quantity"]),
        }
        if sort in keymap:
            items = sorted(items, key=keymap[sort])
        return {"items": items, "total": len(items), "demo": svc.demo}

    @app.get("/api/inventory/items/{item_id}")
    async def inventory_item(item_id: str):
        d = await asyncio.to_thread(svc.holdings_detail, item_id)
        if d is None:
            return _error(404, "not_found", "未找到该持仓")
        return _with_demo(d)

    community = CommunityImport(svc)

    @app.exception_handler(InventoryError)
    async def inventory_error(request: Request, exc: InventoryError):
        return _error(exc.status, "steam_inventory", str(exc))

    @app.get("/api/inventory/steam")
    async def steam_status():
        return community.status()

    @app.post("/api/inventory/steam/preview")
    async def steam_preview(request: Request):
        try:
            return await community.preview(await read_json(request))
        except ValueError:
            return _error(400, "invalid_input", "请检查 Steam 主页或库存文件格式。")

    @app.post("/api/inventory/steam/confirm")
    async def steam_confirm(request: Request):
        try:
            body = await read_json(request)
        except ValueError:
            return _error(400, "invalid_input", "请先预览库存。")
        return community.confirm(body.get("token"))

    @app.get("/api/inventory/template")
    async def inventory_template():
        return PlainTextResponse("\ufeff" + inv_csv.csv_template().lstrip("\ufeff"), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": 'attachment; filename="cs2radar-inventory-template.csv"'})

    @app.post("/api/inventory/import/preview")
    async def import_preview(request: Request):
        try:
            ct = request.headers.get("content-type") or ""
            mode = "snapshot"
            csv_text = ""
            if "multipart/form-data" in ct:
                # 不依赖 python-multipart：使用标准库 email 解析 multipart（单文件字段 file + 普通字段 mode）
                raw_body = await request.body()
                if len(raw_body) > MAX_CSV_BYTES + 65536:
                    return _error(413, "csv_too_large", "CSV 超过 2MB 限制")
                fields, files = _parse_multipart(request.headers.get("content-type") or ct, raw_body)
                raw = files.get("file", b"")
                mode = str(fields.get("mode") or "snapshot")
                csv_text = raw.decode("utf-8-sig", errors="strict") if raw else ""
            else:
                body = await read_json(request)
                csv_text = str(body.get("csv") or "")
                mode = str(body.get("mode") or "snapshot")
            if mode not in ("snapshot", "incremental"):
                return _error(400, "invalid_mode", "mode 只能为 snapshot 或 incremental")
            if len(csv_text.encode("utf-8")) > MAX_CSV_BYTES:
                return _error(413, "csv_too_large", "CSV 超过 2MB 限制")
            existing = svc._load_holdings()  # noqa: SLF001
            parsed = await asyncio.to_thread(inv_csv.parse_csv, csv_text)
            preview = await asyncio.to_thread(inv_csv.preview_import, existing, parsed, mode)
            return _with_demo({"preview": preview, "parsed_rows": len(parsed.get("rows") or []), "errors": parsed.get("errors") or [],
                               "warnings": parsed.get("warnings") or []})
        except UnicodeDecodeError:
            return _error(400, "invalid_encoding", "CSV 必须为 UTF-8 编码")
        except ValueError as e:
            return _error(400, "invalid_request", "请求格式错误")
        except Exception as e:  # noqa: BLE001
            return _error(500, "preview_failed", f"预览失败: {type(e).__name__}")

    @app.post("/api/inventory/import/confirm")
    async def import_confirm(request: Request):
        try:
            body = await read_json(request)
            csv_text = str(body.get("csv") or "")
            mode = str(body.get("mode") or "snapshot")
            confirm = bool(body.get("confirm", False))
            confirm_clear = bool(body.get("confirm_clear", False))
            request_id = body.get("request_id")
            if mode not in ("snapshot", "incremental"):
                return _error(400, "invalid_mode", "mode 只能为 snapshot 或 incremental")
            if len(csv_text.encode("utf-8")) > MAX_CSV_BYTES:
                return _error(413, "csv_too_large", "CSV 超过 2MB 限制")
            if not confirm:
                return _error(400, "confirmation_required", "请先预览并确认导入 (confirm=true)")
            existing = svc._load_holdings()  # noqa: SLF001
            now_iso = svc.clock.now_iso()
            res = await asyncio.to_thread(
                lambda: inv_csv.apply_import(svc.db.conn, existing, csv_text, mode=mode, confirm=confirm,
                                             confirm_clear=confirm_clear, now=now_iso, request_id=request_id)
            )
            if res.get("applied"):
                svc.record_holdings_snapshot(f"import:{mode}:{request_id or 'auto'}", now_iso=now_iso)
                svc.fill_tracking_bases(now_iso)
                if svc.demo:
                    # in demo mode, new names get simulated quotes lazily from demo seed only if name known; no network.
                    pass
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")
        except Exception as e:  # noqa: BLE001
            return _error(500, "import_failed", f"导入失败，未生效: {type(e).__name__}")

    @app.post("/api/inventory/items")
    async def manual_add(request: Request):
        try:
            body = await read_json(request)
            name = str(body.get("market_hash_name") or "").strip()
            if not name or len(name) > 200:
                return _error(422, "invalid_name", "market_hash_name 必填且不超过 200 字符")
            raw_qty = body.get("quantity")
            if raw_qty is None or raw_qty == "":
                qty = 1
            else:
                if isinstance(raw_qty, bool) or isinstance(raw_qty, float) and not float(raw_qty).is_integer():
                    return _error(422, "invalid_quantity", "quantity 必须为正整数")
                try:
                    qty = int(raw_qty)
                except Exception:
                    return _error(422, "invalid_quantity", "quantity 必须为正整数")
            if qty < 1 or qty > 100000:
                return _error(422, "invalid_quantity", "quantity 必须为正整数")
            asset_id = body.get("asset_id")
            asset_id = str(asset_id).strip() if asset_id not in (None, "") else None
            tradable = body.get("tradable")
            if not isinstance(tradable, bool):
                tradable = None
            adate = body.get("acquired_date") or None
            if adate is not None:
                ok, err = inv_csv._parse_date(str(adate))  # noqa: SLF001
                if err:
                    return _error(422, "invalid_date", err)
            price_raw = body.get("acquired_price_cny")
            if price_raw in (None, ""):
                price_cents = None
            else:
                price_cents, err = inv_csv.parse_price_cny_to_cents(str(price_raw))
                if err:
                    return _error(422, "invalid_price", err)
            now_iso = svc.clock.now_iso()
            with svc.db.tx():
                existing_ids = {r["item_id"] for r in svc.db.conn.execute("SELECT item_id FROM holdings").fetchall()}
                existing = inv_csv.load_holdings(svc.db.conn)
                if asset_id and any(h["asset_id"] == asset_id and h["market_hash_name"] != name for h in existing):
                    return _error(409, "asset_id_conflict", "该资产标识已关联其他市场名称，无法仅凭名称改动")
                if asset_id and asset_id in existing_ids:
                    return _error(409, "duplicate_asset", "该资产标识已存在；如需修改数量/成本请编辑或使用增量导入")
                if asset_id:
                    item_id = asset_id
                    local_only = False
                else:
                    item_id = inv_csv.make_local_id(name, adate, price_cents, 0)
                    n = 0
                    base_id = item_id
                    while item_id in existing_ids:
                        n += 1
                        item_id = inv_csv.make_local_id(name, adate, price_cents, n)
                    local_only = True
                svc.db.conn.execute(
                    "INSERT INTO holdings(item_id, asset_id, market_hash_name, quantity, tradable, locked_until, acquired_date, acquired_price_cents, "
                    "tracking_base_price_cents, tracking_base_at, local_only, needs_manual_match, notes, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (item_id, asset_id, name, qty, None if tradable is None else (1 if tradable else 0), None, adate, price_cents,
                     None, None, 1 if local_only else 0, 0, (str(body.get("notes"))[:200] if body.get("notes") else None), now_iso),
                )
                svc.db.conn.execute(
                    "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) VALUES (?,?,?,?,?,?,?,?)",
                    (now_iso, "added", item_id, asset_id, name, qty, price_cents, json.dumps({"source": "manual"}, ensure_ascii=False)),
                )
            svc.record_holdings_snapshot("manual_add", now_iso=now_iso)
            if not svc.demo:
                svc.enqueue_scope("item", priority=2, market_hash_name=name)
            return _with_demo({"item_id": item_id, "market_hash_name": name, "quantity": qty, "created": True})
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.put("/api/inventory/items/{item_id}/cost")
    async def edit_item_cost(item_id: str, request: Request):
        try:
            body = await read_json(request)
            price_raw = body.get("acquired_price_cny")
            if price_raw in (None, ""):
                price_str = None
            else:
                price_str = str(price_raw)
            date_raw = body.get("acquired_date")
            date_str = str(date_raw) if date_raw not in (None, "") else None
            now_iso = svc.clock.now_iso()
            try:
                item = await asyncio.to_thread(inv_csv.apply_cost_edit, svc.db.conn, item_id, price_str, date_str, now_iso)
            except KeyError:
                return _error(404, "not_found", "未找到该持仓")
            except ValueError as e:
                return _error(422, "invalid_cost", str(e))
            svc.record_holdings_snapshot("cost_edit", now_iso=now_iso)
            return _with_demo({"item": item})
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.delete("/api/inventory/items/{item_id}")
    async def remove_item(item_id: str):
        now_iso = svc.clock.now_iso()
        with svc.db.tx():
            row = svc.db.conn.execute("SELECT * FROM holdings WHERE item_id=?", (item_id,)).fetchone()
            if not row:
                return _error(404, "not_found", "未找到该持仓")
            svc.db.conn.execute("DELETE FROM holdings WHERE item_id=?", (item_id,))
            svc.db.conn.execute(
                "INSERT INTO inventory_events(at, event_type, item_id, asset_id, market_hash_name, quantity, price_cents, details_json) VALUES (?,?,?,?,?,?,?,?)",
                (now_iso, "removed", item_id, row["asset_id"], row["market_hash_name"], row["quantity"], row["acquired_price_cents"],
                 json.dumps({"source": "manual_delete"}, ensure_ascii=False)),
            )
        svc.record_holdings_snapshot("manual_remove", now_iso=now_iso)
        return _with_demo({"removed": True, "item_id": item_id})

    # ------------------------------------------------------------------ market / watchlist / discover / signals
    @app.get("/api/market/item")
    async def market_item(name: str = ""):
        if len(name) > 200:
            return _error(422, "invalid_name", "饰品名称过长")
        return _with_demo(svc.market_item(name.strip()))

    @app.get("/api/market")
    async def market(range: str = "7d"):
        return await asyncio.to_thread(svc.market_view, range)

    @app.get("/api/watchlist")
    async def watchlist():
        items = await asyncio.to_thread(svc.watchlist_list)
        return {"items": items, "total": len(items), "demo": svc.demo}

    @app.post("/api/watchlist")
    async def watchlist_add(request: Request):
        try:
            body = await read_json(request)
            try:
                res = svc.watchlist_add(str(body.get("market_hash_name") or ""), body.get("target_price_cny"))
            except ValueError as e:
                return _error(422, "invalid_watchlist", str(e))
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.delete("/api/watchlist/{wid}")
    async def watchlist_delete(wid: str):
        with svc.db.tx():
            cur = svc.db.conn.execute("DELETE FROM watchlist WHERE id=?", (wid,))
        if cur.rowcount == 0:
            return _error(404, "not_found", "未找到该自选")
        return _with_demo({"deleted": True, "id": wid})

    @app.patch("/api/watchlist/{wid}")
    async def watchlist_patch(wid: str, request: Request):
        try:
            body = await read_json(request)
            target = body.get("target_price_cny")
            cents = None
            if target not in (None, ""):
                try:
                    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

                    if isinstance(target, bool):
                        raise InvalidOperation("bool")
                    dec = Decimal(str(target))
                    if not dec.is_finite():
                        raise InvalidOperation("non-finite")
                    cents = int((dec * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
                except Exception:
                    return _error(422, "invalid_price", "目标价格式不正确")
                if cents <= 0:
                    return _error(422, "invalid_price", "目标价必须为正数")
            with svc.db.tx():
                cur = svc.db.conn.execute("UPDATE watchlist SET target_price_cents=? WHERE id=?", (cents, wid))
            if cur.rowcount == 0:
                return _error(404, "not_found", "未找到该自选")
            return _with_demo({"id": wid, "target_price_cents": cents})
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.get("/api/discover")
    async def discover(budget_max_cny: str | None = None, category: str | None = None, min_coverage: str | None = None,
                       spread: str | None = None, has_price: str | None = None, offset: int = 0, limit: int = 50):
        budget_cents = None
        if budget_max_cny not in (None, ""):
            try:
                from decimal import Decimal, ROUND_HALF_UP

                budget_cents = int((Decimal(str(budget_max_cny)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
            except Exception:
                return _error(422, "invalid_budget", "预算格式不正确")
        res = await asyncio.to_thread(
            lambda: svc.discover(budget_max_cents=budget_cents, category=category or None, min_coverage=min_coverage or None,
                                 spread=spread in ("1", "true", "yes"), has_price=has_price in ("1", "true"), offset=max(0, offset), limit=limit)
        )
        return _with_demo(res)

    @app.get("/api/signals")
    async def signals(type: str | None = None, direction: str | None = None, include_history: str | None = None, limit: int = 200):
        items = await asyncio.to_thread(lambda: svc.signals_list(signal_type=type or None, direction=direction or None,
                                                                 include_history=include_history in ("1", "true"), limit=limit))
        return {"items": items, "total": len(items), "demo": svc.demo}

    @app.get("/api/signals/{sid}")
    async def signal_detail(sid: str):
        d = await asyncio.to_thread(svc.signal_detail, sid)
        if d is None:
            return _error(404, "not_found", "未找到该信号")
        return _with_demo(d)

    @app.post("/api/signals/replay")
    async def signal_replay(request: Request):
        try:
            body = await read_json(request)
            res = await asyncio.to_thread(svc.signal_replay, params=body.get("params") or None, as_of=body.get("as_of") or None)
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    # ------------------------------------------------------------------ notifications / reports / AI
    @app.get("/api/notifications")
    async def notifications(unread: str | None = None, limit: int = 100):
        items = svc.notify.list(unread_only=unread in ("1", "true"), limit=limit)
        return {"items": items, "total": len(items), "unread": svc.notify.unread_count(), "demo": svc.demo}

    @app.post("/api/notifications/{nid}/read")
    async def notification_read(nid: str):
        ok = svc.notify.mark_read(nid)
        if not ok:
            row = svc.db.conn.execute("SELECT id FROM notifications WHERE id=?", (nid,)).fetchone()
            if not row:
                return _error(404, "not_found", "未找到该通知")
        return _with_demo({"ok": True, "id": nid})

    @app.post("/api/notifications/read-all")
    async def notifications_read_all():
        n = svc.notify.mark_all_read()
        return _with_demo({"updated": n})

    @app.get("/api/reports")
    async def reports():
        items = svc.digest.list_reports(60)
        return {"items": items, "total": len(items), "demo": svc.demo}

    @app.get("/api/reports/{business_date}")
    async def report_detail(business_date: str):
        r = await asyncio.to_thread(svc.digest.get_report, business_date)
        if r is None:
            return _error(404, "not_found", "当日日报尚未生成")
        return _with_demo(r)

    @app.post("/api/reports/generate")
    async def report_generate(request: Request):
        try:
            body = await read_json(request)
            day = body.get("business_date")
            if day is not None and not (isinstance(day, str) and len(day) == 10 and day[4] == "-" and day[7] == "-"):
                return _error(422, "invalid_date", "business_date 格式应为 YYYY-MM-DD")
            res = await asyncio.to_thread(svc.ai_digest, business_date=day, request_id=body.get("request_id"))
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")
        except Exception as e:  # noqa: BLE001
            return _error(500, "report_failed", f"日报生成失败: {type(e).__name__}")

    @app.post("/api/ai/digest")
    async def ai_digest(request: Request):
        try:
            body = await read_json(request)
            res = await asyncio.to_thread(svc.ai_digest, business_date=body.get("business_date"), request_id=body.get("request_id"))
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.post("/api/ai/analyze")
    async def ai_analyze(request: Request):
        try:
            body = await read_json(request)
            res = await asyncio.to_thread(svc.ai_analyze, subject=body.get("subject"), request_id=body.get("request_id"))
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.get("/api/ai/usage")
    async def ai_usage():
        return _with_demo(svc.ai_usage_view())

    # ------------------------------------------------------------------ settings / sync / demo / backup
    @app.get("/api/settings")
    async def settings_get():
        return _with_demo(svc.settings_view())

    @app.patch("/api/settings")
    async def settings_patch(request: Request):
        try:
            body = await read_json(request)
            try:
                res = svc.settings_patch(body)
            except ValueError as e:
                return _error(422, "invalid_settings", str(e))
            return _with_demo(res)
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.post("/api/sync/refresh")
    async def sync_refresh(request: Request):
        try:
            body = await read_json(request)
            scope = str(body.get("scope") or "all")
            if scope not in ("all", "market", "holdings", "watchlist", "discover", "item", "item_detail", "catalog", "research"):
                return _error(422, "invalid_scope", "scope 不合法")
            name = body.get("market_hash_name")
            if scope in ("item_detail","research") and (not isinstance(name, str) or not name.strip() or len(name) > 200):
                return _error(422, "missing_name", "请指定饰品名称")
            if svc.demo:
                return _with_demo({"queued": 0, "note": "演示模式不发起外部刷新，仅使用模拟数据", "scheduler": svc.scheduler.state(svc.clock.now_utc())})
            st = svc.scheduler.state(svc.clock.now_utc())
            if st.get("auth_disabled"):
                return _error(409, "auth_disabled", "SteamDT 已停用（凭证被拒绝或未配置），请在本机核对后恢复")
            if not config.steamdt_key():
                return _error(409, "not_configured", "未在本机配置 STEAMDT_API_KEY，无法发起外部刷新")
            n = svc.enqueue_scope(scope, priority=2 if scope in ("item", "catalog") else 2, market_hash_name=str(name) if name else None)
            return _with_demo({"queued": n, "scheduler": svc.scheduler.state(svc.clock.now_utc())})
        except ValueError:
            return _error(400, "invalid_request", "请求格式错误")

    @app.post("/api/sync/catalog")
    async def sync_catalog():
        if svc.demo:
            return _with_demo({"queued": 0, "note": "演示模式不发起外部刷新"})
        if not config.steamdt_key():
            return _error(409, "not_configured", "未在本机配置 STEAMDT_API_KEY")
        n = svc.enqueue_scope("catalog", priority=2)
        return _with_demo({"queued": n, "note": "名录每日最多一次，是否可执行由调度器窗口决定"})

    @app.post("/api/sync/resume")
    async def sync_resume():
        svc.scheduler.resume()
        return _with_demo({"resumed": True, "scheduler": svc.scheduler.state(svc.clock.now_utc())})

    @app.post("/api/demo/start")
    async def demo_start():
        if svc.demo:
            return _with_demo({"demo": True, "note": "已在演示模式"})
        try:
            res = svc.switch_demo(True)
            return {"demo": True, **res}
        except Exception as e:  # noqa: BLE001
            return _error(500, "demo_switch_failed", f"切换演示模式失败: {type(e).__name__}")

    @app.post("/api/demo/stop")
    async def demo_stop():
        if not svc.demo:
            return {"demo": False, "note": "当前已是正式库"}
        try:
            res = svc.switch_demo(False)
            return {"demo": False, **res}
        except Exception as e:  # noqa: BLE001
            return _error(500, "demo_switch_failed", f"退出演示模式失败: {type(e).__name__}")

    @app.post("/api/backup")
    async def backup():
        try:
            return _with_demo(await asyncio.to_thread(svc.backup))
        except Exception as e:  # noqa: BLE001
            return _error(500, "backup_failed", f"备份失败: {type(e).__name__}")

    @app.get("/api/backup/list")
    async def backup_list():
        return _with_demo({"items": svc.list_backups()})

    @app.post("/api/shutdown")
    async def shutdown(request: Request):
        # loopback + same-origin is enforced by middleware; only stops this project's process.
        import threading

        def _stop():
            import os as _os
            import signal as _signal
            import time as _time

            _time.sleep(0.4)
            pid_file = config.DATA_DIR / "run" / "server.json"
            try:
                if pid_file.exists():
                    data = json.loads(pid_file.read_text(encoding="utf-8"))
                    if int(data.get("pid", -1)) == _os.getpid():
                        pid_file.unlink()
            except Exception:
                pass
            try:
                _os.kill(_os.getpid(), _signal.SIGTERM)
            except Exception:
                _os._exit(0)  # noqa: SLF001

        threading.Thread(target=_stop, daemon=True).start()
        return {"ok": True, "stopping": True}

    # ------------------------------------------------------------------ static frontend
    dist = config.WEB_DIST

    def _index() -> HTMLResponse:
        idx = dist / "index.html"
        if idx.exists():
            return HTMLResponse(idx.read_text(encoding="utf-8"))
        return HTMLResponse(
            "<!doctype html><html lang='zh-CN'><meta charset='utf-8'><title>CS2Radar</title>"
            "<body style='background:#0e1116;color:#e7ecf2;font-family:sans-serif;padding:32px'>"
            "<h2>CS2Radar 前端尚未构建</h2><p>请在项目根运行 scripts\\install.bat 或 <code>cd web && npm run build</code> 后刷新。</p>"
            "<p>API 健康检查：<a style='color:#4f9cf9' href='/api/health'>/api/health</a></p></body></html>",
            status_code=200,
        )

    @app.get("/{full_path:path}")
    async def spa(full_path: str):
        if full_path.startswith("api/") or full_path == "api":
            return _error(404, "not_found", "接口不存在")
        # static asset lookup, guard path traversal
        dist_resolved = dist.resolve()
        candidate = (dist / full_path).resolve()
        try:
            candidate.relative_to(dist_resolved)
        except ValueError:
            return _error(404, "not_found", "资源不存在")
        if full_path and candidate.is_file():
            return FileResponse(candidate)
        if "." in full_path.split("/")[-1]:
            return _error(404, "not_found", "资源不存在")
        return _index()

    return app


def main() -> None:
    import uvicorn

    settings = config.Settings.default()
    port = int(os.environ.get("CS2RADAR_PORT", settings.port) or 8765)
    host = os.environ.get("CS2RADAR_HOST", "127.0.0.1")
    if host not in ("127.0.0.1", "localhost"):
        host = "127.0.0.1"
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    run_dir = config.DATA_DIR / "run"
    run_dir.mkdir(parents=True, exist_ok=True)
    pid_file = run_dir / "server.json"
    settings.port = port
    settings.host = host
    app = create_app(settings)
    # write pid file for scripts (merged with existing content if launcher wrote it)
    try:
        data = {}
        if pid_file.exists():
            try:
                data = json.loads(pid_file.read_text(encoding="utf-8"))
            except Exception:
                data = {}
        data.update({"pid": os.getpid(), "port": port, "project_dir": str(config.PROJECT_DIR),
                     "db_path": str(settings.db_path), "demo": bool(settings.demo), "module": "cs2radar.app"})
        from .clock import to_iso as _to_iso
        from datetime import datetime as _dt, timezone as _tz

        data.setdefault("started_at_utc", _to_iso(_dt.now(_tz.utc)))
        pid_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass
    try:
        uvicorn.run(app, host=host, port=port, log_level="warning", access_log=False, timeout_graceful_shutdown=5)
    finally:
        try:
            if pid_file.exists():
                d = json.loads(pid_file.read_text(encoding="utf-8"))
                if int(d.get("pid", -1)) == os.getpid():
                    pid_file.unlink()
        except Exception:
            pass


app = None  # uvicorn factory via main(); tests build via create_app

if __name__ == "__main__":
    main()
