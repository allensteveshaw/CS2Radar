"""Only the current Windows user can decrypt this local PowerShell PSCredential."""
import os
import sys
from pathlib import Path


def saved_credential():
    if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
        return None
    import ctypes as ct
    from ctypes import wintypes
    import xml.etree.ElementTree as ET
    path = Path(os.environ["LOCALAPPDATA"]) / "CS2Radar" / "ai-user.xml"
    if not path.is_file():
        return None

    class Blob(ct.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ct.c_void_p)]

    try:
        if path.stat().st_size > 32768:
            return None
        root = ET.parse(path)
        provider = root.findtext(".//{*}S[@N='UserName']")
        if provider == "token-plan":
            return "token-plan", None
        if provider not in ("deepseek", "dashscope"):
            return None
        raw = bytes.fromhex(root.findtext(".//{*}SS[@N='Password']") or "")
        buf = ct.create_string_buffer(raw)
        src = Blob(len(raw), ct.addressof(buf))
        out = Blob()
        if not ct.windll.crypt32.CryptUnprotectData(ct.byref(src), None, None, None, None, 1, ct.byref(out)):
            return None
        try:
            secret = ct.string_at(out.data, out.size).decode('utf-16-le').strip()
            if secret.startswith(("sk-sp-", "sk-cp-")):
                return "token-plan", None
            return (provider, secret) if secret.startswith("sk-") else None
        finally:
            ct.memset(out.data, 0, out.size)
            ct.windll.kernel32.LocalFree(ct.c_void_p(out.data))
    except (OSError, ValueError, ET.ParseError):
        return None


def credential():
    if getattr(sys, "frozen", False):
        from desktop_keys import keys
        return keys.get("provider", "dashscope"), keys.get("ai")
    for provider, var in (("deepseek", "DEEPSEEK_API_KEY"), ("dashscope", "DASHSCOPE_API_KEY")):
        key = os.environ.get(var, "").strip()
        if key.startswith(("sk-sp-", "sk-cp-")):
            return "token-plan", None
        if key:
            return provider, key
    return saved_credential() or ("dashscope", None)
