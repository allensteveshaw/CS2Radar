"""Shared MCP / Open Platform quota scheduler.

MCP and Open Platform consume the same per-kind budget. Auth failures
disable dispatch until ``resume()`` or a key-fingerprint change. Quota
failures cool the kind down and never switch channels.

Each ``next_due`` dispatch consumes quota for exactly one external request.
``price_batch`` tasks with more than ``MAX_BATCH_NAMES`` names are split into
chunks before dispatch; remaining chunks stay pending for later windows.
"""

from __future__ import annotations

import copy
import hashlib
import threading
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Protocol, TypedDict

MAX_BATCH_NAMES = 100
# China Standard Time is UTC+8 year-round; avoid ZoneInfo/tzdata on Windows.
CN_TZ = timezone(timedelta(hours=8))
HIGH_PRIORITIES = {0, 1, 2}
LOW_PRIORITY = 3
STARVATION_LIMIT = 4
NETWORK_BACKOFF_START_S = 30
SERVICE_BACKOFF_START_S = 60
BACKOFF_CAP_S = 600
PROTOCOL_BACKOFF_S = 60

KIND_ALIASES = {
    "base": "base",
    "open_base": "base",
    "catalog": "base",
    "price_batch": "price_batch",
    "open_price_batch": "price_batch",
    "batch": "price_batch",
    "single": "single",
    "price_single": "single",
    "open_price_single": "single",
    "get_item_prices": "single",
    "prices": "single",
    "avg": "avg",
    "open_avg_7d": "avg",
    "get_item_average_price_7d": "avg",
    "kline": "kline",
    "open_kline": "kline",
    "get_item_kline": "kline",
    "broad_index": "broad_index",
    "open_broad_index": "broad_index",
    "get_broad_index": "broad_index",
    "broad_kline": "broad_kline",
    "open_broad_kline": "broad_kline",
    "get_broad_kline": "broad_kline",
}

BATCH_KINDS = {"price_batch"}
DAY_WINDOW_KINDS = {"base"}


class LimitSpec(TypedDict):
    limit: int
    window_s: int


class QuotaLimits(TypedDict, total=False):
    base: LimitSpec
    price_batch: LimitSpec
    single: LimitSpec
    avg: LimitSpec
    kline: LimitSpec
    broad_index: LimitSpec
    broad_kline: LimitSpec


DEFAULT_LIMITS: dict[str, dict[str, int]] = {
    "base": {"limit": 1, "window_s": 86400},
    "price_batch": {"limit": 1, "window_s": 60},
    "single": {"limit": 60, "window_s": 60},
    "avg": {"limit": 60, "window_s": 60},
    "kline": {"limit": 120, "window_s": 60},
    "broad_index": {"limit": 60, "window_s": 60},
    "broad_kline": {"limit": 60, "window_s": 60},
}


class QuotaStore(Protocol):
    def load_pending(self) -> list[dict]: ...
    def save_pending(self, tasks: list[dict]) -> None: ...
    def load_state(self) -> dict: ...
    def save_state(self, state: dict) -> None: ...


class MemoryQuotaStore:
    """In-memory store for tests and process-local defaults."""

    def __init__(self) -> None:
        self._pending: list[dict] = []
        self._state: dict = {}

    def load_pending(self) -> list[dict]:
        return copy.deepcopy(self._pending)

    def save_pending(self, tasks: list[dict]) -> None:
        self._pending = copy.deepcopy(list(tasks))

    def load_state(self) -> dict:
        return copy.deepcopy(self._state)

    def save_state(self, state: dict) -> None:
        self._state = copy.deepcopy(dict(state))


@dataclass
class Task:
    id: str
    kind: str
    key: str | None
    priority: int
    payload: dict = field(default_factory=dict)
    requested_at: str = ""
    not_before: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Task":
        return cls(
            id=str(data.get("id") or ""),
            kind=str(data.get("kind") or ""),
            key=data.get("key"),
            priority=int(data.get("priority", 3)),
            payload=dict(data.get("payload") or {}),
            requested_at=str(data.get("requested_at") or ""),
            not_before=data.get("not_before"),
        )


def canonical_kind(kind: str) -> str:
    return KIND_ALIASES.get(kind, kind)


def merge_key_default(task: Task) -> str:
    """Dedup identity is kind + key so quote and kline of the same name coexist."""
    kind = canonical_kind(task.kind)
    return f"{kind}:{task.key or ''}"


def auth_key_fingerprint(key: str | None) -> str:
    raw = "" if key is None else str(key)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]


def split_batch(names: list[str]) -> list[list[str]]:
    seen: set[str] = set()
    unique: list[str] = []
    for name in names:
        if name in seen:
            continue
        seen.add(name)
        unique.append(name)
    if not unique:
        return []
    return [unique[i : i + MAX_BATCH_NAMES] for i in range(0, len(unique), MAX_BATCH_NAMES)]


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_split_child(task: Task) -> bool:
    payload = task.payload or {}
    return "_part" in payload or "_split_from" in payload


def _batch_family(task: Task) -> str:
    payload = task.payload or {}
    if "_orig_key" in payload:
        orig = payload.get("_orig_key")
        return "" if orig is None else str(orig)
    return "" if task.key is None else str(task.key)


def _task_order_key(task: Task) -> tuple:
    payload = task.payload or {}
    part = payload.get("_part")
    try:
        part_i = int(part) if part is not None else -1
    except (TypeError, ValueError):
        part_i = -1
    return (task.priority, task.requested_at or "", part_i, task.id)


class Scheduler:
    def __init__(
        self,
        store: QuotaStore,
        limits: dict | None,
        clock: Any,
        *,
        merge_key: Callable[[Task], str] | None = None,
    ) -> None:
        self.store = store
        self.limits = copy.deepcopy(limits or DEFAULT_LIMITS)
        self.clock = clock
        self.merge_key = merge_key or merge_key_default
        self.quota_lock = threading.RLock()
        self._pending: list[Task] = [Task.from_dict(x) for x in store.load_pending()]
        self._state: dict = store.load_state() or {}
        self._state.setdefault("auth_disabled", False)
        self._state.setdefault("disabled_at", None)
        self._state.setdefault("disabled_fp", None)
        self._state.setdefault("last_key_fp", None)
        self._state.setdefault("kinds", {})
        self._state.setdefault("consecutive_high", 0)
        self._state.setdefault("last_success_by_kind", {})
        self._state.setdefault("fail_counts", {})
        self._state.setdefault("last_consume", {})

    def split_batch(self, names: list[str]) -> list[list[str]]:
        return split_batch(names)

    def auth_key_fingerprint(self, key: str | None) -> str:
        return auth_key_fingerprint(key)

    def set_key_fingerprint(self, fingerprint: str | None) -> None:
        with self.quota_lock:
            self._state["last_key_fp"] = fingerprint
            self._persist()

    def _now(self, now: Any = None) -> datetime:
        if now is None:
            current = self.clock.now_utc()
            return _ensure_utc(current)
        if isinstance(now, datetime):
            return _ensure_utc(now)
        if isinstance(now, str):
            parsed = None
            if hasattr(self.clock, "parse_iso"):
                parsed = self.clock.parse_iso(now)
            if parsed is None:
                parsed = _parse_iso(now)
            if parsed is None:
                raise ValueError("invalid_now")
            return _ensure_utc(parsed)
        raise TypeError("now_must_be_datetime_or_iso")

    def _iso(self, dt: datetime) -> str:
        if hasattr(self.clock, "to_iso"):
            try:
                return self.clock.to_iso(dt)
            except Exception:
                pass
        return _to_iso(dt)

    def _cn_date(self, dt: datetime) -> str:
        return _ensure_utc(dt).astimezone(CN_TZ).date().isoformat()

    def _kind_bucket(self, kind: str) -> dict:
        kinds = self._state.setdefault("kinds", {})
        bucket = kinds.setdefault(
            kind,
            {
                "usage": [],
                "cooldown_until": None,
                "day": None,
                "day_used": 0,
            },
        )
        bucket.setdefault("usage", [])
        bucket.setdefault("cooldown_until", None)
        bucket.setdefault("day", None)
        bucket.setdefault("day_used", 0)
        return bucket

    def _limit_for(self, kind: str) -> dict[str, int]:
        spec = self.limits.get(kind) or DEFAULT_LIMITS.get(kind) or {"limit": 60, "window_s": 60}
        return {"limit": int(spec["limit"]), "window_s": int(spec["window_s"])}

    def _is_day_window(self, kind: str) -> bool:
        spec = self._limit_for(kind)
        return kind in DAY_WINDOW_KINDS or spec["window_s"] >= 86400

    def _prune_usage(self, kind: str, now: datetime) -> None:
        bucket = self._kind_bucket(kind)
        spec = self._limit_for(kind)
        if self._is_day_window(kind):
            today = self._cn_date(now)
            if bucket.get("day") != today:
                bucket["day"] = today
                bucket["day_used"] = 0
                bucket["usage"] = []
            return
        window_s = spec["window_s"]
        kept = []
        for stamp in bucket.get("usage") or []:
            parsed = _parse_iso(stamp) if isinstance(stamp, str) else None
            if parsed is None:
                continue
            if (now - parsed).total_seconds() < window_s:
                kept.append(stamp if isinstance(stamp, str) else _to_iso(parsed))
        bucket["usage"] = kept

    def _window_remaining(self, kind: str, now: datetime) -> int:
        self._prune_usage(kind, now)
        spec = self._limit_for(kind)
        bucket = self._kind_bucket(kind)
        if self._is_day_window(kind):
            used = int(bucket.get("day_used") or 0)
        else:
            used = len(bucket.get("usage") or [])
        return max(0, spec["limit"] - used)

    def _cooldown_active(self, kind: str, now: datetime) -> bool:
        bucket = self._kind_bucket(kind)
        until = _parse_iso(bucket.get("cooldown_until"))
        return until is not None and until > now

    def _consume(self, kind: str, now: datetime, task_id: str) -> str:
        self._prune_usage(kind, now)
        bucket = self._kind_bucket(kind)
        stamp = self._iso(now)
        if self._is_day_window(kind):
            bucket["day"] = self._cn_date(now)
            bucket["day_used"] = int(bucket.get("day_used") or 0) + 1
        bucket.setdefault("usage", []).append(stamp)
        last = self._state.setdefault("last_consume", {})
        last[kind] = {"stamp": stamp, "task_id": task_id}
        return stamp

    def _persist(self) -> None:
        self.store.save_pending([t.to_dict() for t in self._pending])
        self.store.save_state(self._state)

    def _task_ready(self, task: Task, now: datetime) -> bool:
        kind = canonical_kind(task.kind)
        if self._state.get("auth_disabled"):
            return False
        if self._cooldown_active(kind, now):
            return False
        if self._window_remaining(kind, now) <= 0:
            return False
        nb = _parse_iso(task.not_before)
        if nb is not None and nb > now:
            return False
        return True

    def _should_merge(self, existing: Task, incoming: Task) -> bool:
        if self.merge_key(existing) == self.merge_key(incoming):
            return True
        exist_kind = canonical_kind(existing.kind)
        incom_kind = canonical_kind(incoming.kind)
        if exist_kind != "price_batch" or incom_kind != "price_batch":
            return False
        exist_split = _is_split_child(existing)
        incom_split = _is_split_child(incoming)
        if exist_split and incom_split:
            return False
        if exist_split or incom_split:
            return _batch_family(existing) == _batch_family(incoming)
        return False

    def _enqueue_core(self, incoming: Task) -> bool:
        incoming.kind = canonical_kind(incoming.kind)
        matched = [existing for existing in self._pending if self._should_merge(existing, incoming)]
        if matched:
            bumped = False
            for existing in matched:
                if incoming.priority < existing.priority:
                    existing.priority = incoming.priority
                    if not _is_split_child(existing):
                        existing.payload = dict(incoming.payload or existing.payload)
                    bumped = True
            if bumped:
                self._persist()
            return False
        self._pending.append(incoming)
        return True

    def enqueue(self, task: Task) -> bool:
        with self.quota_lock:
            incoming = Task.from_dict(task.to_dict() if isinstance(task, Task) else dict(task))
            added = self._enqueue_core(incoming)
            if added:
                self._persist()
            return added

    def _pending_by_id(self, task_id: str) -> Task | None:
        for task in self._pending:
            if task.id == task_id:
                return task
        return None

    def _batch_names(self, task: Task) -> list[str]:
        payload = task.payload or {}
        raw = payload.get("names")
        if raw:
            return [str(x) for x in list(raw)]
        if task.key:
            return [str(task.key)]
        return []

    def split_task(self, task: Task) -> int:
        """Split a pending price_batch into <=100-name chunks. Does not consume quota."""
        with self.quota_lock:
            return self._split_task_unlocked(task)

    def fanout(self, task: Task) -> int:
        return self.split_task(task)

    def _split_task_unlocked(self, task: Task) -> int:
        current = self._pending_by_id(task.id)
        if current is None:
            return 1
        kind = canonical_kind(current.kind)
        if kind not in BATCH_KINDS:
            return 1
        chunks = split_batch(self._batch_names(current))
        if len(chunks) <= 1:
            return 1
        orig_id = current.id
        orig_key = current.key
        orig_priority = current.priority
        orig_requested = current.requested_at
        orig_not_before = current.not_before
        orig_payload = dict(current.payload or {})
        self._pending = [t for t in self._pending if t.id != orig_id]
        for i, chunk in enumerate(chunks):
            if orig_key:
                child_key = f"{orig_key}:{i}"
            else:
                child_key = f"price_batch:{orig_id}:{i}"
            child = Task(
                id=f"{orig_id}_{i}",
                kind="price_batch",
                key=child_key,
                priority=orig_priority,
                payload={
                    **orig_payload,
                    "names": list(chunk),
                    "_split_from": orig_id,
                    "_part": i,
                    "_orig_key": orig_key,
                },
                requested_at=orig_requested,
                not_before=orig_not_before,
            )
            self._enqueue_core(child)
        self._persist()
        return len(chunks)

    def next_due(
        self,
        now: Any = None,
        *,
        skip_not_before: set[str] | frozenset[str] | None = None,
    ) -> Task | None:
        with self.quota_lock:
            current = self._now(now)
            skip_ids = set(skip_not_before or ())
            if self._state.get("auth_disabled"):
                return None
            ready = [
                t
                for t in self._pending
                if t.id not in skip_ids and self._task_ready(t, current)
            ]
            if not ready:
                return None
            consecutive = int(self._state.get("consecutive_high") or 0)
            chosen: Task | None = None
            if consecutive >= STARVATION_LIMIT:
                lows = [t for t in ready if t.priority == LOW_PRIORITY]
                if lows:
                    lows.sort(key=lambda t: (t.requested_at, t.id))
                    chosen = lows[0]
            if chosen is None:
                ready.sort(key=_task_order_key)
                chosen = ready[0]
            split_n = self._split_task_unlocked(chosen)
            dispatched: Task | None
            if split_n > 1:
                children = [
                    t
                    for t in self._pending
                    if (t.payload or {}).get("_split_from") == chosen.id
                    and t.id not in skip_ids
                ]
                if not children:
                    return None
                children.sort(key=_task_order_key)
                dispatched = children[0]
            else:
                dispatched = self._pending_by_id(chosen.id)
            if dispatched is None or dispatched.id in skip_ids:
                return None
            if not self._task_ready(dispatched, current):
                return None
            self._pending = [t for t in self._pending if t.id != dispatched.id]
            kind = canonical_kind(dispatched.kind)
            self._consume(kind, current, dispatched.id)
            if dispatched.priority in HIGH_PRIORITIES:
                self._state["consecutive_high"] = consecutive + 1
            else:
                self._state["consecutive_high"] = 0
            self._state["last_dispatch_at"] = self._iso(current)
            self._persist()
            return dispatched

    def mark_success(self, task: Task, now: Any = None) -> None:
        with self.quota_lock:
            current = self._now(now)
            kind = canonical_kind(task.kind)
            self._pending = [t for t in self._pending if t.id != task.id]
            last = self._state.setdefault("last_success_by_kind", {})
            last[kind] = self._iso(current)
            fails = self._state.setdefault("fail_counts", {})
            fails[kind] = 0
            self._persist()

    def _requeue(self, task: Task, not_before: datetime | None) -> None:
        restored = Task.from_dict(task.to_dict())
        restored.kind = canonical_kind(restored.kind)
        if not_before is not None:
            restored.not_before = self._iso(not_before)
        if not any(t.id == restored.id for t in self._pending):
            self._pending.append(restored)

    def mark_failure(self, task: Task, err: Any, now: Any = None) -> None:
        with self.quota_lock:
            current = self._now(now)
            kind = canonical_kind(task.kind)
            err_kind = getattr(err, "kind", None) or "service"
            retry_after = getattr(err, "retry_after_s", None)
            message = str(getattr(err, "message", err) or "")
            if "开放平台拒绝了凭证" in message:
                err_kind = "auth"
            if "该接口已达到配额上限" in message:
                err_kind = "quota"
            bucket = self._kind_bucket(kind)
            fails = self._state.setdefault("fail_counts", {})
            if err_kind == "auth":
                self._state["auth_disabled"] = True
                self._state["disabled_at"] = self._iso(current)
                self._state["disabled_fp"] = self._state.get("last_key_fp")
                self._requeue(task, current)
            elif err_kind == "quota":
                wait_s = retry_after
                if wait_s is None:
                    spec = self._limit_for(kind)
                    wait_s = spec["window_s"]
                    if self._is_day_window(kind):
                        # Cool until next Shanghai midnight if no hint.
                        cn = current.astimezone(CN_TZ)
                        nxt = (cn + timedelta(days=1)).replace(
                            hour=0, minute=0, second=0, microsecond=0
                        )
                        wait_s = max(1, int((nxt.astimezone(timezone.utc) - current).total_seconds()))
                until = current + timedelta(seconds=int(wait_s))
                bucket["cooldown_until"] = self._iso(until)
                # Drop the failed request: do not requeue for immediate retry.
                # Sibling split chunks stay pending and wait for cooldown/window.
                self._pending = [t for t in self._pending if t.id != task.id]
            elif err_kind in {"network", "service"}:
                count = int(fails.get(kind) or 0) + 1
                fails[kind] = count
                start = NETWORK_BACKOFF_START_S if err_kind == "network" else SERVICE_BACKOFF_START_S
                delay = min(BACKOFF_CAP_S, start * (2 ** (count - 1)))
                until = current + timedelta(seconds=delay)
                bucket["cooldown_until"] = self._iso(until)
                self._requeue(task, until)
            else:
                count = int(fails.get(kind) or 0) + 1
                fails[kind] = count
                until = current + timedelta(seconds=PROTOCOL_BACKOFF_S)
                bucket["cooldown_until"] = self._iso(until)
                self._requeue(task, until)
            self._persist()

    def release_unconsumed(
        self,
        task: Task,
        now: Any = None,
        *,
        keep_pending: bool = True,
    ) -> None:
        """Refund the latest matching consume and optionally restore the task.

        Used when a dispatched task is abandoned before any external request
        (no remaining quota, cooldown, or auth stop). Repeat calls are no-ops.
        """
        with self.quota_lock:
            current = self._now(now)
            kind = canonical_kind(task.kind)
            last_map = self._state.setdefault("last_consume", {})
            last = last_map.get(kind) or {}
            stamp = last.get("stamp")
            if last.get("task_id") != task.id or not stamp:
                return
            bucket = self._kind_bucket(kind)
            usage = list(bucket.get("usage") or [])
            refunded = False
            if usage and usage[-1] == stamp:
                usage.pop()
                bucket["usage"] = usage
                if self._is_day_window(kind):
                    bucket["day_used"] = max(0, int(bucket.get("day_used") or 0) - 1)
                refunded = True
            elif stamp not in usage:
                # Window already pruned this stamp; remaining is already restored.
                refunded = True
            if not refunded:
                return
            last_map.pop(kind, None)
            if keep_pending:
                restored = Task.from_dict(task.to_dict())
                restored.kind = kind
                cd = _parse_iso(bucket.get("cooldown_until"))
                if cd is not None and cd > current:
                    restored.not_before = self._iso(cd)
                if not any(t.id == restored.id for t in self._pending):
                    self._pending.append(restored)
            self._persist()

    def has_capacity(self, kind: str, now: Any = None) -> bool:
        with self.quota_lock:
            current = self._now(now)
            if self._state.get("auth_disabled"):
                return False
            canon = canonical_kind(kind)
            if self._cooldown_active(canon, current):
                return False
            return self._window_remaining(canon, current) > 0

    def next_window_at(self, kind: str, now: Any = None) -> str | None:
        with self.quota_lock:
            current = self._now(now)
            canon = canonical_kind(kind)
            if self._state.get("auth_disabled"):
                return None
            cooling = self._cooldown_active(canon, current)
            remaining = self._window_remaining(canon, current)
            if not cooling and remaining > 0:
                return None
            candidates: list[datetime] = []
            bucket = self._kind_bucket(canon)
            cd = _parse_iso(bucket.get("cooldown_until"))
            if cd is not None and cd > current:
                candidates.append(cd)
            if remaining <= 0:
                spec = self._limit_for(canon)
                if self._is_day_window(canon):
                    cn = current.astimezone(CN_TZ)
                    nxt = (cn + timedelta(days=1)).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                    candidates.append(nxt.astimezone(timezone.utc))
                else:
                    parsed = [_parse_iso(x) for x in (bucket.get("usage") or [])]
                    parsed = [x for x in parsed if x is not None]
                    if parsed:
                        oldest = min(parsed)
                        candidates.append(oldest + timedelta(seconds=spec["window_s"]))
            if not candidates:
                return None
            return self._iso(max(candidates))

    def maybe_resume_on_key_change(self, new_fp: str, now: Any = None) -> bool:
        with self.quota_lock:
            current = self._now(now)
            self._state["last_key_fp"] = new_fp
            if not self._state.get("auth_disabled"):
                self._persist()
                return False
            disabled_fp = self._state.get("disabled_fp")
            if disabled_fp is None:
                self._state["disabled_fp"] = new_fp
                self._persist()
                return False
            if new_fp != disabled_fp:
                self._state["auth_disabled"] = False
                self._state["disabled_at"] = None
                self._state["disabled_fp"] = None
                for kind in list((self._state.get("kinds") or {}).keys()):
                    self._kind_bucket(kind)["cooldown_until"] = None
                self._state["resumed_at"] = self._iso(current)
                self._persist()
                return True
            self._persist()
            return False

    def resume(self) -> None:
        with self.quota_lock:
            self._state["auth_disabled"] = False
            self._state["disabled_at"] = None
            self._state["disabled_fp"] = None
            for kind in list((self._state.get("kinds") or {}).keys()):
                self._kind_bucket(kind)["cooldown_until"] = None
            self._persist()

    def _next_due_at(self, now: datetime) -> str | None:
        if self._state.get("auth_disabled") or not self._pending:
            return None
        candidates: list[datetime] = []
        for task in self._pending:
            kind = canonical_kind(task.kind)
            stamps: list[datetime] = [now]
            nb = _parse_iso(task.not_before)
            if nb is not None:
                stamps.append(nb)
            cd = _parse_iso(self._kind_bucket(kind).get("cooldown_until"))
            if cd is not None:
                stamps.append(cd)
            ready_at = max(stamps)
            if self._window_remaining(kind, ready_at) <= 0:
                spec = self._limit_for(kind)
                if self._is_day_window(kind):
                    cn = ready_at.astimezone(CN_TZ)
                    nxt = (cn + timedelta(days=1)).replace(
                        hour=0, minute=0, second=0, microsecond=0
                    )
                    ready_at = nxt.astimezone(timezone.utc)
                else:
                    usage = self._kind_bucket(kind).get("usage") or []
                    parsed = [_parse_iso(x) for x in usage]
                    parsed = [x for x in parsed if x is not None]
                    if parsed:
                        oldest = min(parsed)
                        ready_at = oldest + timedelta(seconds=spec["window_s"])
            candidates.append(ready_at)
        if not candidates:
            return None
        return self._iso(min(candidates))

    def state(self, now: Any = None) -> dict:
        with self.quota_lock:
            current = self._now(now)
            kinds_out: dict[str, dict] = {}
            for kind, spec in self.limits.items():
                canon = canonical_kind(kind)
                remaining = self._window_remaining(canon, current)
                bucket = self._kind_bucket(canon)
                kinds_out[canon] = {
                    "limit": int(spec["limit"]),
                    "window_s": int(spec["window_s"]),
                    "remaining": remaining,
                    "used": int(spec["limit"]) - remaining,
                    "cooldown_until": bucket.get("cooldown_until"),
                    "cooling": self._cooldown_active(canon, current),
                }
            return {
                "kinds": kinds_out,
                "auth_disabled": bool(self._state.get("auth_disabled")),
                "disabled_at": self._state.get("disabled_at"),
                "pending": len(self._pending),
                "pending_count": len(self._pending),
                "queue_length": len(self._pending),
                "next_due_at": self._next_due_at(current),
                "last_success_by_kind": dict(self._state.get("last_success_by_kind") or {}),
                "consecutive_high": int(self._state.get("consecutive_high") or 0),
            }
