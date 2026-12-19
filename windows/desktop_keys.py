"""Process-local credentials for the standalone app. No environment or source fallback."""
import json
from pathlib import Path

import win32crypt

keys: dict[str, str] = {}


def read(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    _, plain = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)
    data = json.loads(plain)
    if not isinstance(data, dict) or data.get("provider", "dashscope") not in ("dashscope", "deepseek"):
        raise ValueError("Invalid provider")
    return data


def save(path: Path, data: dict[str, str]):
    raw = json.dumps(data).encode("utf-8")
    encrypted = win32crypt.CryptProtectData(raw, "CS2Radar Desktop", None, None, None, 1)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(encrypted)
    tmp.replace(path)
