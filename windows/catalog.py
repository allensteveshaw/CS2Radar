"""Build the desktop search index from a pinned, public catalog only."""
import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT.parent / "scripts"))
import build_item_catalog as catalog

REVISION = "6f469548677f3746f28145cd862437b8b836eff1"
BASE = "https://raw.githubusercontent.com/ByMykel/CSGO-API/" + REVISION + "/"


def fetch(group):
    target = catalog.DATA / "catalog" / (group + ".json")
    if target.exists() and isinstance(json.loads(target.read_bytes()), list):
        return
    r = httpx.get(BASE + "public/api/zh-CN/" + target.name, timeout=120)
    r.raise_for_status()
    if not isinstance(r.json(), list):
        raise ValueError(group)
    target.write_bytes(r.content)
    print("Downloaded", group, flush=True)


if __name__ == "__main__":
    catalog.DATA = ROOT / "build" / REVISION
    (catalog.DATA / "catalog").mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(fetch, catalog.CATEGORIES))
    catalog.main([])
    index = json.loads((catalog.DATA / "item-catalog.json").read_bytes())
    if len(index) < 10000 or any(item.get("image") and not item["image"].startswith(catalog.BASE)
                                for item in index.values()):
        raise RuntimeError("Unexpected catalog format")
    (ROOT / "build" / "public-items.json").write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
