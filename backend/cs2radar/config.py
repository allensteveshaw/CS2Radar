"""Central configuration (paths, ports, env var *names* only)."""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else BACKEND_DIR.parent
DATA_DIR = Path(os.environ.get("CS2RADAR_DATA_DIR", str(PROJECT_DIR / "data")))
WEB_DIST = PROJECT_DIR / "web" / "dist"
BACKUP_DIR = PROJECT_DIR / "backups"
TEMPLATES_DIR = PROJECT_DIR / "templates"

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
APP_NAME = "CS2Radar"
VERSION = "1.1.0"
AI_MODEL_DEFAULT = "deepseek-v4.1-flash-1214"
AI_BASE_URL_DEFAULT = "https://dashscope.aliyuncs.com/compatible-mode/v1"

# 只保存环境变量名，绝不在此读取值。
ENV_STEAMDT_KEY = "STEAMDT_API_KEY"
ENV_DASHSCOPE_KEY = "DASHSCOPE_API_KEY"

DB_PROD_NAME = "cs2radar.db"
DB_DEMO_NAME = "demo.db"
DEMO_FLAG_NAME = ".demo_active"


@dataclass
class Settings:
    db_path: Path
    demo: bool = False
    port: int = DEFAULT_PORT
    host: str = DEFAULT_HOST

    @classmethod
    def default(cls) -> "Settings":
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        demo_flag = (DATA_DIR / DEMO_FLAG_NAME).exists() or os.environ.get("CS2RADAR_DEMO") == "1"
        demo = bool(demo_flag)
        env_db = os.environ.get("CS2RADAR_DB")
        if env_db:
            db = Path(env_db)
            demo = bool(env_db.endswith("demo.db"))
        else:
            db = DATA_DIR / (DB_DEMO_NAME if demo_flag else DB_PROD_NAME)
        port = int(os.environ.get("CS2RADAR_PORT", DEFAULT_PORT))
        host = os.environ.get("CS2RADAR_HOST", DEFAULT_HOST)
        return cls(db_path=db, demo=demo, port=port, host=host)


def steamdt_key() -> str | None:
    """Runtime-only read of the SteamDT key from the OS user environment."""
    if getattr(sys, "frozen", False):
        from desktop_keys import keys
        return keys.get("steamdt")
    v = os.environ.get(ENV_STEAMDT_KEY, "").strip()
    return v or None


def dashscope_key() -> str | None:
    v = os.environ.get(ENV_DASHSCOPE_KEY, "").strip()
    return v or None


def ai_model() -> str:
    from .ai_key import credential
    if credential()[0] == 'token-plan':
        return 'deepseek-v4.1-flash-1214'
    if credential()[0] == 'deepseek':
        return 'deepseek-flash'
    # 固定模型，不暗换更贵模型。
    return os.environ.get("CS2RADAR_AI_MODEL", AI_MODEL_DEFAULT).strip() or AI_MODEL_DEFAULT


def ai_base_url() -> str:
    from .ai_key import credential
    if credential()[0] == 'deepseek':
        return 'https://api.deepseek.com'
    return os.environ.get("CS2RADAR_AI_BASE_URL", AI_BASE_URL_DEFAULT).rstrip("/")
