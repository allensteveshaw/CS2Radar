"""可插拔库存数据源。

Steam IInventoryService/GetInventory 需要 Steamworks publisher key（Economy 权限）。
Steam 用户协议（SSA）第 4.C 节禁止未经授权的脚本/自动化交互。
普通账号不启用自动同步；默认走 CSV/手工更新。
本模块不发起任何网络调用。
"""

from __future__ import annotations

from typing import Any, Callable, Protocol, runtime_checkable


class InventorySourceUnavailable(Exception):
    """库存源不可用（未授权、未实测或禁止联网）。"""


@runtime_checkable
class InventorySource(Protocol):
    name: str

    def status(self) -> dict[str, Any]:
        """返回 {available, mode, reason, verified}。"""

    async def fetch_full(self, steam_id: str) -> dict[str, Any]:
        """拉取完整库存快照。"""


class SteamInventorySource:
    """Steam 库存源。

    GetInventory 需要 publisher key；无明确授权时 available=False、verified=False。
    fetch_full 不联网，直接抛出 InventorySourceUnavailable。
    """

    name = "steam"

    def __init__(self, *, enabled: bool = False) -> None:
        self._enabled = bool(enabled)

    def status(self) -> dict[str, Any]:
        if not self._enabled:
            return {
                "available": False,
                "mode": "csv",
                "reason": "requires_publisher_key_and_explicit_license",
                "verified": False,
            }
        return {
            "available": False,
            "mode": "steam_web_api",
            "reason": "unverified_not_tested",
            "verified": False,
        }

    async def fetch_full(self, steam_id: str) -> dict[str, Any]:
        raise InventorySourceUnavailable(
            "Steam GetInventory requires a publisher key and explicit license; "
            "automatic sync is unavailable and this source does not perform network calls."
        )


class CsvSource:
    """CSV/手工导入源，默认可用。"""

    name = "csv"

    def status(self) -> dict[str, Any]:
        return {
            "available": True,
            "mode": "csv",
            "reason": "csv_manual_import",
            "verified": True,
        }

    async def fetch_full(self, steam_id: str) -> dict[str, Any]:
        raise InventorySourceUnavailable(
            "CSV source does not fetch remote inventory; import a CSV or enter items manually."
        )


SourceFactory = Callable[..., InventorySource]

_REGISTRY: dict[str, SourceFactory] = {}


def register_source(name: str, factory: SourceFactory) -> None:
    """注册可插拔库存源工厂。"""
    if not name or not callable(factory):
        raise ValueError("register_source requires a name and callable factory")
    _REGISTRY[name] = factory


def get_registered_source(name: str) -> SourceFactory | None:
    return _REGISTRY.get(name)


def create_source(
    steam_id: str | None,
    publisher_key_present: bool,
    *,
    allow_steam_auto: bool = False,
) -> InventorySource:
    """仅当显式 allow_steam_auto=True 且 publisher_key_present 时返回 Steam 源。

    即使返回 Steam 源，也标记 verified=False（未实测），且 fetch_full 不联网。
    其余情况一律返回 CsvSource。steam_id 仅作调用方标识，不触发网络。
    """
    _ = steam_id
    if allow_steam_auto and publisher_key_present:
        factory = _REGISTRY.get("steam")
        if factory is not None:
            return factory(enabled=True)
        return SteamInventorySource(enabled=True)
    factory = _REGISTRY.get("csv")
    if factory is not None:
        return factory()
    return CsvSource()


register_source("csv", lambda **_kwargs: CsvSource())
register_source("steam", lambda **kwargs: SteamInventorySource(enabled=bool(kwargs.get("enabled"))))
