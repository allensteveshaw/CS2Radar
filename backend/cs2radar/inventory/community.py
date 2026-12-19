"""On-demand, anonymous Steam Community inventory snapshots for one local account."""
import csv
import io
import json
import math
import re
import secrets
import time
from collections import defaultdict
from urllib.parse import urlsplit

import httpx

from ..db import get_kv, set_kv
from . import csv_import

HOST = "https://steamcommunity.com"
MAX_ITEMS = 4900
MAX_BYTES = 32 * 1024 * 1024


class InventoryError(Exception):
    def __init__(self, message, status=422, retry=0):
        super().__init__(message)
        self.status = status
        self.retry = retry


def profile_path(value):
    text = str(value).strip()
    if re.fullmatch(r"7656119\d{10}", text, re.ASCII):
        return "/profiles/" + text
    url = urlsplit(text)
    if url.scheme != "https" or url.netloc.lower() != "steamcommunity.com" or url.query or url.fragment:
        raise InventoryError("请输入 Steam 个人主页 HTTPS 地址或 SteamID64。")
    if not re.fullmatch(r"/(?:id/[a-zA-Z0-9_-]{2,64}|profiles/7656119[0-9]{10})/?", url.path):
        raise InventoryError("请使用 Steam 主页的 /id/ 或 /profiles/ 链接。")
    return url.path.rstrip("/")


async def read_public(client, path, params=None):
    async with client.stream("GET", HOST + path, params=params) as resp:
        if resp.status_code == 429:
            delay = resp.headers.get("Retry-After", "")
            seconds = max(300, int(delay)) if delay.isdigit() and len(delay) < 9 else 600
            raise InventoryError("Steam 正在限流，请稍后再读取，或导入已保存的库存 JSON。", 429, seconds)
        if resp.status_code in (401, 403):
            raise InventoryError("Steam 拒绝访问，请检查库存的公开范围。", 403)
        if resp.status_code != 200:
            raise InventoryError(f"Steam 返回 HTTP {resp.status_code}，请稍后再试。", 502)
        data = bytearray()
        async for chunk in resp.aiter_bytes():
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise InventoryError("Steam 返回的数据过大，请改用 CSV。")
        return data.decode("utf-8")


async def resolve_profile(client, profile):
    path = profile_path(profile)
    if path.startswith("/profiles/"):
        return path.split("/")[-1]
    html = await read_public(client, path + "/")
    match = re.search(r'\bg_rgProfileData\s*=\s*\{[^}]*?"steamid"\s*:\s*"(7656119[0-9]{10})"', html)
    if not match:
        raise InventoryError("无法解析 Steam 主页，请输入 17 位 SteamID64。")
    return match[1]


def parse_pages(pages, allow_partial=False):
    assets, descriptions = {}, {}
    total = None
    for i, page in enumerate(pages):
        if not isinstance(page, dict) or page.get("success") != 1:
            raise InventoryError("Steam 未返回可用的库存，请检查库存是否公开。")
        count = int(page.get("total_inventory_count", -1))
        if not 0 < count <= MAX_ITEMS or total not in (None, count):
            raise InventoryError("库存为空、数量变化或超出上限，已保留原仓库。")
        total = count
        if bool(page.get("more_items")) != (i < len(pages) - 1):
            raise InventoryError("库存分页不完整，请重新读取。")
        for desc in page["descriptions"]:
            key = (str(desc["classid"]), str(desc.get("instanceid", "0")))
            if int(desc["appid"]) != 730:
                raise InventoryError("库存包含其他游戏的物品。")
            name = desc.get("market_hash_name")
            if not isinstance(name, str) or not name.strip() or "\n" in name or "\r" in name:
                raise InventoryError("缺少市场名称，库存暂未更新。")
            tradable = desc.get("tradable")
            value = (name, str(int(tradable)) if tradable in (0, 1, "0", "1") else "")
            if descriptions.setdefault(key, value) != value:
                raise InventoryError("同一物品描述冲突，请重新读取。")
        for item in page["assets"]:
            aid = str(item["assetid"])
            if (str(item["appid"]) != "730" or str(item["contextid"]) != "2"
                    or not re.fullmatch(r"[1-9][0-9]{0,19}", aid) or aid in assets):
                raise InventoryError("资产重复或游戏不匹配，已保留原仓库。")
            key = (str(item["classid"]), str(item.get("instanceid", "0")))
            amount = str(item["amount"])
            if not re.fullmatch(r"[1-9][0-9]{0,8}", amount):
                raise InventoryError("资产数量无效，已保留原仓库。")
            assets[aid] = (key, int(amount))
    if not assets or len(assets) > total or (len(assets) < total and not allow_partial):
        raise InventoryError("库存数量和明细不一致，已保留原仓库。")
    rows = [(aid, descriptions[key][0], qty, descriptions[key][1]) for aid, (key, qty) in assets.items()]
    return (rows, total) if allow_partial else rows


async def read_inventory(client, steam_id, allow_partial=False):
    pages = []
    params = {"l": "english", "count": 2000}
    for _ in range(10):
        raw = await read_public(client, f"/inventory/{steam_id}/730/2", params)
        page = json.loads(raw)
        pages.append(page)
        if not page.get("more_items"):
            return parse_pages(pages, allow_partial)
        cursor = str(page.get("last_assetid", ""))
        if not cursor.isdigit() or cursor == params.get("start_assetid"):
            break
        params["start_assetid"] = cursor
    raise InventoryError("分页异常，已停止读取并保留上次库存。")


def build_snapshot(rows, existing, previous):
    by_asset = {h["asset_id"]: h for h in existing if h.get("asset_id")}
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(["asset_id", "market_hash_name", "quantity", "tradable", "acquired_date", "acquired_price_cny", "notes"])
    for aid, name, quantity, tradable in rows:
        old = by_asset.get(aid, {})
        if old and old["market_hash_name"] != name:
            raise InventoryError("同一资产的名称发生变化，请核对库存。")
        cents = old.get("acquired_price_cents")
        price = "" if cents is None else f"{cents // 100}.{cents % 100:02d}"
        writer.writerow([aid, name, quantity, tradable, old.get("acquired_date"), price, old.get("notes")])
    # Limit the replacement set to previously imported Steam assets plus exact ID matches.
    managed = set(previous) | {row[0] for row in rows}
    before = [h for h in existing if h["asset_id"] in managed]
    content = buffer.getvalue()
    preview = csv_import.preview_import(before, csv_import.parse_csv(content), "snapshot")
    if not preview["can_confirm"] or preview["needs_clear_confirm"]:
        raise InventoryError("库存字段校验失败，已保留原仓库。")
    return before, content, preview


def match_buff(rows, existing):
    """Only reconcile explicitly flagged, single-unit local placeholders on preview."""
    owned = {h['asset_id'] for h in existing}
    candidates = defaultdict(list)
    incoming = defaultdict(list)
    for old in existing:
        if (old['local_only'] and not old['asset_id'] and old['quantity'] == 1
                and (old.get('notes') or '').startswith("[BUFF待匹配]")):
            candidates[old['market_hash_name']].append(old)
    for aid, name, quantity, _ in rows:
        if aid not in owned and quantity == 1 and name in candidates:
            incoming[name].append(aid)
    matches = {}
    for name, aids in incoming.items():
        pending = candidates[name]
        if (len({(x['acquired_price_cents'],x['acquired_date'],x['notes']) for x in pending}) > 1
                or (len(aids)>len(pending) and any(x['acquired_price_cents'] is not None for x in pending))):
            raise InventoryError("同名 BUFF 记录有多种匹配可能，请先核对：" + name)
        for old, aid in zip(pending, sorted(aids)):
            matches[old['item_id']] = aid
    projected = []
    for old in existing:
        aid = matches.get(old['item_id'])
        if aid:
            old = dict(old, item_id=aid, asset_id=aid, local_only=False, needs_manual_match=False,
                       notes=old['notes'].replace("[BUFF待匹配]", "[BUFF已关联]", 1))
        projected.append(old)
    return projected, matches


class CommunityImport:
    def __init__(self, service):
        self.service = service
        self.pending = None
        self.busy = False

    def status(self):
        svc = self.service
        state = get_kv(svc.db.conn, "steam_profile", {})
        return {"demo": svc.demo, "steam_id": state.get("steam_id") or get_kv(svc.db.conn, "steam_default_id"), "last_import": state.get("at"),
                "coverage": state.get("coverage"),
                "retry_after": max(0, math.ceil(get_kv(svc.db.conn, "steam_retry", 0) - time.time()))}

    async def preview(self, body):
        svc = self.service
        if svc.demo or self.busy:
            raise InventoryError("请退出演示模式或等待当前读取完成。", 409)
        conn = svc.db.conn
        profile = body.get("profile", "")
        path = profile_path(profile)
        saved = get_kv(conn, "steam_profile", {})
        offline = "snapshot" in body
        allow_partial = body.get("allow_partial") is True
        if not offline and self.status()["retry_after"]:
            raise InventoryError("Steam 读取冷却中，请稍后再试。", 429)
        self.busy = True
        self.pending = None
        try:
            if offline:
                if not path.startswith("/profiles/"):
                    raise InventoryError("导入 JSON 请填写对应的 SteamID64。")
                steam_id = path.split("/")[-1]
                parsed = parse_pages([body["snapshot"]], allow_partial)
            else:
                set_kv(conn, "steam_retry", time.time() + 60)
                async with httpx.AsyncClient(timeout=18, follow_redirects=False) as client:
                    steam_id = await resolve_profile(client, profile)
                    if saved and saved["steam_id"] != steam_id:
                        raise InventoryError("当前仓库已绑定另一个账号。")
                    parsed = await read_inventory(client, steam_id, allow_partial)
            rows, total = parsed if allow_partial else (parsed, len(parsed))
            partial = len(rows) < total
            coverage = {"visible": len(rows), "reported": total, "missing": total - len(rows)}
            if saved and saved["steam_id"] != steam_id:
                raise InventoryError("当前仓库已绑定另一个账号。")
            if svc.demo or conn is not svc.db.conn:
                raise InventoryError("数据库已切换，请重新预览。", 409)
            previous = saved.get("assets", [])
            # A smaller public response is never evidence of a sale or removal.
            original = svc._load_holdings()
            projected, matches = match_buff(rows, original)
            before, content, diff = build_snapshot(rows, projected, [] if partial else previous)
            token = secrets.token_urlsafe(24)
            ids = [row[0] for row in rows]
            managed = sorted(set(previous).union(ids)) if partial else ids
            self.pending = (token, time.monotonic() + 600, conn, steam_id, managed, before, content, coverage, original, matches)
            return {"token": token, "steam_id": steam_id, "count": len(ids), "summary": diff["summary"],
                    "coverage": coverage, "matches": [{"name":h["market_hash_name"], "asset":matches[h["item_id"]]}
                                                      for h in original if h["item_id"] in matches],
                    "added": diff["added"], "removed": diff["removed"], "changed": diff["changed"]}
        except InventoryError as exc:
            if exc.retry and conn is svc.db.conn:
                set_kv(conn, "steam_retry", time.time() + exc.retry)
            raise
        except httpx.HTTPError as exc:
            raise InventoryError("Steam 网络连接失败，原仓库已保留。", 502) from exc
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError) as exc:
            raise InventoryError("库存格式异常或缺少物品描述，原仓库已保留。") from exc
        finally:
            self.busy = False

    def confirm(self, token):
        svc = self.service
        if svc.demo or not self.pending or not token or token != self.pending[0]:
            raise InventoryError("请先预览当前账号的库存。", 409)
        _, expiry, conn, steam_id, ids, before, content, coverage, original, matches = self.pending
        if time.monotonic() > expiry or conn is not svc.db.conn:
            raise InventoryError("预览已失效，请重新读取。", 409)
        now = svc.clock.now_iso()
        conn.execute("BEGIN IMMEDIATE")
        try:
            if svc._load_holdings() != original:
                raise InventoryError("预览后仓库已有变动，请重新核对。", 409)
            for local_id, aid in matches.items():
                conn.execute("""UPDATE holdings SET asset_id=?, item_id=?, local_only=0, needs_manual_match=0,
                             notes=replace(notes,'[BUFF待匹配]','[BUFF已关联]'),updated_at=? WHERE item_id=?""",
                             (aid, aid, now, local_id))
                conn.execute("UPDATE inventory_events SET item_id=? WHERE item_id=?", (aid,local_id))
            result = csv_import.apply_import(conn, before, content, mode="snapshot", confirm=True,
                                             confirm_clear=False, now=now, request_id="steam_" + token)
            if not result["applied"]:
                raise InventoryError("库存校验失败。")
            set_kv(conn, "steam_profile", {"steam_id": steam_id, "at": now, "assets": ids, "coverage": coverage})
            svc.record_holdings_snapshot("steam", now_iso=now)
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        self.pending = None
        svc.enqueue_scope("holdings")
        return {"count": coverage["visible"], "coverage": coverage, "at": now, "summary": result["summary"]}
