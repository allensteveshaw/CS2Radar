"""Build local CS2 display cache. Source: ByMykel/CSGO-API, Steam Community.
Run from the repository root with .venv/Scripts/python scripts/build_item_catalog.py [inventory.json]
"""
import argparse
import hashlib
import json
import re
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import httpx

DATA = Path(__file__).resolve().parents[1] / "data"
CATEGORIES = "skins_not_grouped stickers graffiti crates agents keychains collectibles music_kits sticker_slabs patches".split()
BASE = "https://community.fastly.steamstatic.com/economy/image/"


def icon_url(key):
    if not re.fullmatch(r"[A-Za-z0-9_-]{10,1024}", key):
        return None
    return BASE + key + "/360fx270f"


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("inventory", type=Path, nargs="?")
    parser.add_argument("--extra", type=Path, help="JSON map of additional market names to phase or empty string")
    args = parser.parse_args(argv)
    folder = DATA / "catalog"
    images = DATA / "item-images"
    folder.mkdir(exist_ok=True, parents=True)
    images.mkdir(exist_ok=True)
    inv = json.loads(args.inventory.read_bytes()) if args.inventory else {"descriptions": []}
    extra = json.loads(args.extra.read_bytes()) if args.extra else {}
    catalog = {}
    for group in CATEGORIES:
        file = folder / (group + ".json")
        if not file.exists():
            r = httpx.get("https://raw.githubusercontent.com/ByMykel/CSGO-API/main/public/api/zh-CN/" + file.name, timeout=60)
            r.raise_for_status()
            if not isinstance(r.json(), list):
                raise ValueError(group)
            file.write_bytes(r.content)
        for item in json.loads(file.read_bytes()):
            name = item.get("market_hash_name")
            if not name:
                continue
            if extra.get(name) and item.get("phase") != extra[name]:
                continue
            image = item.get("image") or ""
            url = icon_url(image.split("/")[-1]) if image.startswith("https://community.akamai.steamstatic.com/economy/image/") else None
            color = (item.get("rarity") or {}).get("color")
            if item.get("phase") and name not in extra:
                url = None
            catalog[name] = {"zh": item["name"], "image":url, "color":color}
    wanted = set(extra)
    for d in inv["descriptions"]:
        name = d["market_hash_name"]
        wanted.add(name)
        entry = catalog.setdefault(name, {"zh": name})
        entry.update(image=icon_url(d.get("icon_url","")), color="#" + d.get("name_color",""))
    urls = {catalog[n]["image"] for n in wanted if catalog.get(n,{}).get("image")}

    def cache(url):
        key = hashlib.sha256(url.encode()).hexdigest()
        file = images / (key + ".png")
        if not file.exists():
            try:
                r = client.get(url)
                if r.status_code != 200 or not r.content.startswith(b"\x89PNG\r\n\x1a\n"):
                    return None
                file.write_bytes(r.content)
            except httpx.HTTPError:
                return None
        return "/api/item-images/" + key

    with httpx.Client(timeout=20) as client, ThreadPoolExecutor(5) as pool:
        cached = dict(zip(urls, pool.map(cache, urls)))
    for entry in catalog.values():
        url = entry.get("image")
        entry["image"] = cached.get(url) or url
    tmp = DATA / "item-catalog.tmp"
    tmp.write_text(json.dumps(catalog, ensure_ascii=False, separators=(",",":")), encoding="utf8")
    tmp.replace(DATA / "item-catalog.json")
    print("catalog",len(catalog),"wanted",len(wanted),"local",sum((catalog.get(n,{}).get("image") or "").startswith("/") for n in wanted))
    print("untranslated count",sum(catalog.get(n,{}).get("zh",n)==n for n in wanted))


if __name__ == "__main__":
    main()
