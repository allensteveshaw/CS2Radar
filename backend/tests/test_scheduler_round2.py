"""Round-2 scheduler quota, split, and kind-scoped dedup tests. No network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from cs2radar.adapters.scheduler import (
    DEFAULT_LIMITS,
    MemoryQuotaStore,
    Scheduler,
    Task,
)

ITEM = "Example"
OTHER = "Other Item"


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 12, 19, 4, 0, 0, tzinfo=timezone.utc)

    def now_utc(self) -> datetime:
        return self._now

    def now_cn(self) -> datetime:
        return self._now.astimezone(timezone(timedelta(hours=8)))

    def today_cn(self) -> str:
        return self.now_cn().date().isoformat()

    def to_iso(self, dt: datetime) -> str:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def parse_iso(self, value: str) -> datetime:
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    def advance(self, seconds: int) -> None:
        self._now = self._now + timedelta(seconds=seconds)


class Err:
    def __init__(self, kind: str, message: str = "", retry_after_s: int | None = None) -> None:
        self.kind = kind
        self.message = message
        self.retry_after_s = retry_after_s


def _iso(clock: FakeClock) -> str:
    return clock.to_iso(clock.now_utc())


def _task(
    tid: str,
    kind: str,
    key: str | None,
    priority: int,
    clock: FakeClock,
    payload: dict | None = None,
) -> Task:
    return Task(
        id=tid,
        kind=kind,
        key=key,
        priority=priority,
        payload=dict(payload or {}),
        requested_at=_iso(clock),
    )


def _names(n: int, prefix: str = "n") -> list[str]:
    return [f"{prefix}{i}" for i in range(n)]


def _batch(tid: str, names: list[str], clock: FakeClock, key: str | None = "_holdings", priority: int = 0) -> Task:
    return _task(tid, "price_batch", key, priority, clock, {"names": list(names)})


def _sched(clock: FakeClock, store: MemoryQuotaStore | None = None) -> tuple[Scheduler, MemoryQuotaStore]:
    store = store or MemoryQuotaStore()
    return Scheduler(store, DEFAULT_LIMITS, clock), store


def _pending_ids(sched: Scheduler) -> set[str]:
    return {t.id for t in sched._pending}


def test_101_names_split_then_second_chunk_after_60s():
    clock = FakeClock()
    sched, _ = _sched(clock)
    names = _names(101)
    assert sched.enqueue(_batch("b101", names, clock)) is True
    first = sched.next_due()
    assert first is not None
    assert first.kind == "price_batch"
    assert len(first.payload.get("names") or []) == 100
    assert first.id == "b101_0"
    st0 = sched.state()
    assert st0["kinds"]["price_batch"]["remaining"] == 0
    assert st0["kinds"]["price_batch"]["used"] == 1
    assert sched.next_due() is None
    clock.advance(59)
    assert sched.next_due() is None
    assert sched.has_capacity("price_batch") is False
    clock.advance(1)
    second = sched.next_due()
    assert second is not None
    assert second.id == "b101_1"
    assert second.payload.get("names") == ["n100"]
    assert sched.state()["kinds"]["price_batch"]["remaining"] == 0
    assert sched.next_due() is None


def test_201_names_three_windows_other_kinds_not_blocked():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("b201", _names(201), clock)) is True
    assert sched.enqueue(_task("k1", "kline", "k-item", 0, clock, {"market_hash_name": "k-item"})) is True
    assert sched.enqueue(_task("bi1", "broad_index", None, 0, clock)) is True

    t0_batch = sched.next_due()
    assert t0_batch is not None
    assert t0_batch.kind == "price_batch"
    assert len(t0_batch.payload["names"]) == 100
    sched.mark_success(t0_batch)

    dispatched_other = []
    for _ in range(2):
        other = sched.next_due()
        assert other is not None
        assert other.kind in {"kline", "broad_index"}
        dispatched_other.append(other.kind)
        sched.mark_success(other)
    assert set(dispatched_other) == {"kline", "broad_index"}
    assert sched.next_due() is None

    clock.advance(59)
    assert sched.next_due() is None
    clock.advance(1)
    t60 = sched.next_due()
    assert t60 is not None
    assert t60.kind == "price_batch"
    assert len(t60.payload["names"]) == 100
    sched.mark_success(t60)
    assert sched.next_due() is None

    clock.advance(59)
    assert sched.next_due() is None
    clock.advance(1)
    t120 = sched.next_due()
    assert t120 is not None
    assert t120.kind == "price_batch"
    assert t120.payload["names"] == ["n200"]
    sched.mark_success(t120)
    assert sched.next_due() is None


def test_duplicate_enqueue_same_batch_key_before_and_after_split():
    clock = FakeClock()
    sched, _ = _sched(clock)
    names = _names(101)
    assert sched.enqueue(_batch("dup1", names, clock, key="_holdings")) is True
    assert sched.enqueue(_batch("dup2", names, clock, key="_holdings")) is False
    assert sched.state()["pending"] == 1

    first = sched.next_due()
    assert first is not None
    assert first.id == "dup1_0"
    sched.mark_success(first)
    assert sched.state()["pending"] == 1
    assert sched.enqueue(_batch("dup3", names, clock, key="_holdings")) is False
    assert sched.state()["pending"] == 1
    clock.advance(60)
    second = sched.next_due()
    assert second is not None
    assert second.id == "dup1_1"
    assert sched.next_due() is None


def test_kind_scoped_dedup_quote_and_kline_coexist():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_task("pb", "price_batch", ITEM, 1, clock, {"names": [ITEM]})) is True
    assert sched.enqueue(_task("kl", "kline", ITEM, 0, clock, {"market_hash_name": ITEM})) is True
    assert sched.state()["pending"] == 2
    assert sched.enqueue(_task("pb2", "price_batch", ITEM, 0, clock, {"names": [ITEM]})) is False
    assert sched.enqueue(_task("kl2", "kline", ITEM, 0, clock, {"market_hash_name": ITEM})) is False
    assert sched.enqueue(_task("kl3", "kline", OTHER, 1, clock, {"market_hash_name": OTHER})) is True
    assert sched.enqueue(_task("sg", "single", ITEM, 2, clock)) is True
    assert sched.state()["pending"] == 4

    bumped = [t for t in sched._pending if t.id == "pb"][0]
    assert bumped.priority == 0

    ids = []
    for _ in range(4):
        task = sched.next_due()
        assert task is not None
        ids.append(task.id)
        sched.mark_success(task)
    assert set(ids) == {"pb", "kl", "kl3", "sg"}


def test_manual_refresh_sources_share_batch_quota():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("h", _names(3, "h"), clock, key="_holdings", priority=0)) is True
    assert sched.enqueue(
        _task("m", "price_batch", ITEM, 2, clock, {"names": [ITEM], "scope_exact": True})
    ) is True
    assert sched.enqueue(_batch("w", _names(2, "w"), clock, key="_watchlist", priority=1)) is True
    assert sched.enqueue(_batch("d", _names(2, "d"), clock, key="_discover", priority=3)) is True
    assert sched.state()["pending"] == 4

    first = sched.next_due()
    assert first is not None
    assert first.kind == "price_batch"
    sched.mark_success(first)
    assert sched.next_due() is None
    clock.advance(59)
    assert sched.next_due() is None

    seen = {first.id}
    for step in range(3):
        clock.advance(1 if step == 0 else 60)
        nxt = sched.next_due()
        assert nxt is not None
        assert nxt.id not in seen
        seen.add(nxt.id)
        sched.mark_success(nxt)
        assert sched.next_due() is None
    assert seen == {"h", "m", "w", "d"}


def test_quota_429_cools_kind_and_release_unconsumed_refunds():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("q201", _names(201), clock)) is True
    assert sched.enqueue(_task("qk", "kline", "keep-kline", 0, clock)) is True

    first = sched.next_due()
    assert first is not None and first.id == "q201_0"
    sched.mark_success(first)
    kline = sched.next_due()
    assert kline is not None and kline.kind == "kline"
    sched.mark_success(kline)

    clock.advance(60)
    second = sched.next_due()
    assert second is not None and second.id == "q201_1"
    sched.mark_failure(second, Err("quota", "http_429", retry_after_s=60))
    assert "q201_1" not in _pending_ids(sched)
    assert sched.has_capacity("price_batch") is False
    assert sched.next_due() is None

    assert sched.enqueue(_task("qk2", "kline", "other-kline", 0, clock)) is True
    other = sched.next_due()
    assert other is not None and other.kind == "kline"
    sched.mark_success(other)

    clock.advance(59)
    assert sched.next_due() is None
    clock.advance(1)
    third = sched.next_due()
    assert third is not None
    assert third.id == "q201_2"
    sched.mark_success(third)

    clock.advance(60)
    assert sched.enqueue(_task("rel", "single", "rel-item", 0, clock)) is True
    taken = sched.next_due()
    assert taken is not None and taken.id == "rel"
    before = sched.state()["kinds"]["single"]["remaining"]
    sched.release_unconsumed(taken)
    after = sched.state()["kinds"]["single"]["remaining"]
    assert after == before + 1
    assert "rel" in _pending_ids(sched)
    sched.release_unconsumed(taken)
    assert sched.state()["kinds"]["single"]["remaining"] == after
    again = sched.next_due()
    assert again is not None and again.id == "rel"


def test_partial_success_quota_drops_failed_chunk_without_retry():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("p101", _names(101), clock)) is True
    first = sched.next_due()
    assert first is not None and first.id == "p101_0"
    sched.mark_success(first)
    clock.advance(60)
    second = sched.next_due()
    assert second is not None and second.id == "p101_1"
    used_before_fail = sched.state()["kinds"]["price_batch"]["used"]
    sched.mark_failure(second, Err("quota", "quota", retry_after_s=60))
    st = sched.state()
    assert "p101_1" not in _pending_ids(sched)
    assert st["pending"] == 0
    assert st["kinds"]["price_batch"]["used"] == used_before_fail
    assert st["kinds"]["price_batch"]["cooling"] is True
    assert sched.next_due() is None
    clock.advance(60)
    assert sched.next_due() is None
    assert sched.state()["kinds"]["price_batch"]["remaining"] == 1


def test_restart_restores_split_pending_usage_and_cooldown():
    clock = FakeClock()
    store = MemoryQuotaStore()
    sched, _ = _sched(clock, store)
    assert sched.enqueue(_batch("r101", _names(101), clock, key="_holdings")) is True
    first = sched.next_due()
    assert first is not None and first.id == "r101_0"
    sched.mark_success(first)
    assert sched.state()["pending"] == 1
    assert sched.state()["kinds"]["price_batch"]["remaining"] == 0

    clock.advance(60)
    second = sched.next_due()
    assert second is not None and second.id == "r101_1"
    sched.mark_failure(second, Err("quota", "http_429", retry_after_s=90))

    restored = Scheduler(store, DEFAULT_LIMITS, clock)
    st = restored.state()
    assert st["kinds"]["price_batch"]["cooling"] is True
    assert st["kinds"]["price_batch"]["remaining"] == 0
    assert restored.next_due() is None
    assert restored.enqueue(_batch("r101b", _names(101), clock, key="_holdings")) is True
    assert restored.enqueue(_batch("r101c", _names(101), clock, key="_holdings")) is False
    clock.advance(89)
    assert restored.next_due() is None
    clock.advance(1)
    due = restored.next_due()
    assert due is not None
    assert due.kind == "price_batch"
    names = due.payload.get("names") or []
    assert len(names) == 100


def test_restart_keeps_unsplit_child_and_dedups_same_key():
    clock = FakeClock()
    store = MemoryQuotaStore()
    sched, _ = _sched(clock, store)
    assert sched.enqueue(_batch("keep", _names(101), clock, key="_watchlist")) is True
    first = sched.next_due()
    assert first is not None
    sched.mark_success(first)
    restored = Scheduler(store, DEFAULT_LIMITS, clock)
    assert restored.state()["pending"] == 1
    child = restored._pending[0]
    assert child.id == "keep_1"
    assert child.payload.get("_part") == 1
    assert restored.state()["kinds"]["price_batch"]["used"] == 1
    assert restored.enqueue(_batch("keep2", _names(101), clock, key="_watchlist")) is False
    assert restored.state()["pending"] == 1
    clock.advance(60)
    second = restored.next_due()
    assert second is not None
    assert second.id == "keep_1"
    assert second.payload.get("names") == ["n100"]


def test_auth_failure_blocks_capacity_until_resume():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_task("a1", "single", ITEM, 0, clock)) is True
    task = sched.next_due()
    assert task is not None
    sched.mark_failure(task, Err("auth", "open platform rejected"))
    assert sched.state()["auth_disabled"] is True
    assert sched.next_due() is None
    assert sched.has_capacity("single") is False
    assert sched.has_capacity("kline") is False
    sched.resume()
    assert sched.state()["auth_disabled"] is False
    assert sched.has_capacity("single") is True
    resumed = sched.next_due()
    assert resumed is not None
    assert resumed.id == "a1"


def test_split_task_keeps_small_batch_and_next_window_at():
    clock = FakeClock()
    sched, _ = _sched(clock)
    small = _batch("s1", _names(3), clock, key="_holdings")
    assert sched.enqueue(small) is True
    pending = sched._pending[0]
    assert sched.split_task(pending) == 1
    assert sched.state()["pending"] == 1
    assert sched._pending[0].id == "s1"
    assert sched.has_capacity("price_batch") is True
    assert sched.next_window_at("price_batch") is None
    due = sched.next_due()
    assert due is not None and due.id == "s1"
    assert sched.has_capacity("price_batch") is False
    nxt = sched.next_window_at("price_batch")
    assert nxt == clock.to_iso(clock.now_utc() + timedelta(seconds=60))


def test_same_name_single_and_kline_are_independent():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_task("d1", "single", ITEM, 1, clock)) is True
    assert sched.enqueue(_task("d2", "kline", ITEM, 0, clock)) is True
    assert sched.state()["pending"] == 2
    first = sched.next_due()
    second = sched.next_due()
    assert {first.id, second.id} == {"d1", "d2"}
    assert first.priority == 0


def test_201_names_dispatch_parts_in_order():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("ord201", _names(201), clock)) is True

    first = sched.next_due()
    assert first is not None
    assert first.id == "ord201_0"
    assert first.payload.get("_part") == 0
    assert len(first.payload.get("names") or []) == 100
    sched.mark_success(first)
    clock.advance(59)
    assert sched.next_due() is None

    clock.advance(1)
    second = sched.next_due()
    assert second is not None
    assert second.id == "ord201_1"
    assert second.payload.get("_part") == 1
    assert len(second.payload.get("names") or []) == 100
    sched.mark_success(second)
    clock.advance(59)
    assert sched.next_due() is None

    clock.advance(1)
    third = sched.next_due()
    assert third is not None
    assert third.id == "ord201_2"
    assert third.payload.get("_part") == 2
    assert third.payload.get("names") == ["n200"]
    sched.mark_success(third)
    assert sched.next_due() is None


def test_quota_on_first_chunk_then_sibling_after_cooldown():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("sib101", _names(101), clock)) is True
    first = sched.next_due()
    assert first is not None
    assert first.id == "sib101_0"
    assert first.payload.get("_part") == 0
    sched.mark_failure(first, Err("quota", "http_429", retry_after_s=60))
    assert "sib101_0" not in _pending_ids(sched)
    assert "sib101_1" in _pending_ids(sched)
    clock.advance(30)
    assert sched.next_due() is None
    clock.advance(30)
    second = sched.next_due()
    assert second is not None
    assert second.id == "sib101_1"
    assert second.payload.get("_part") == 1
    assert second.payload.get("names") == ["n100"]
    sched.mark_success(second)
    assert sched.next_due() is None
    clock.advance(60)
    assert sched.next_due() is None


def test_next_due_skip_not_before_excludes_id_without_consuming():
    clock = FakeClock()
    sched, _ = _sched(clock)
    assert sched.enqueue(_batch("big101", _names(101), clock, key="_holdings")) is True
    assert sched.enqueue(_task("klskip", "kline", "k-skip", 1, clock, {"market_hash_name": "k-skip"})) is True

    skipped = sched.next_due(skip_not_before={"big101"})
    assert skipped is not None
    assert skipped.id == "klskip"
    assert skipped.kind == "kline"
    assert "big101" in _pending_ids(sched)
    assert "big101_0" not in _pending_ids(sched)
    st = sched.state()
    assert st["kinds"]["price_batch"]["remaining"] == 1
    assert st["kinds"]["price_batch"]["used"] == 0
    assert st["kinds"]["kline"]["used"] == 1
    sched.mark_success(skipped)

    empty = sched.next_due(skip_not_before=set())
    assert empty is not None
    assert empty.id == "big101_0"
    assert empty.payload.get("_part") == 0
    assert sched.state()["kinds"]["price_batch"]["used"] == 1

    none_skip = sched.next_due(skip_not_before=None)
    assert none_skip is None


def test_next_due_skip_not_before_ignores_ready_not_before():
    clock = FakeClock()
    sched, _ = _sched(clock)
    ready = _task("ready1", "single", "ready-item", 0, clock)
    ready.not_before = None
    assert sched.enqueue(ready) is True
    assert sched.enqueue(_task("otherk", "kline", "k-other", 0, clock)) is True
    due = sched.next_due(skip_not_before=frozenset({"ready1"}))
    assert due is not None
    assert due.id == "otherk"
    assert "ready1" in _pending_ids(sched)
    assert sched.state()["kinds"]["single"]["used"] == 0
    later = sched.next_due()
    assert later is not None
    assert later.id == "ready1"


def test_network_backoff_not_before_blocks_same_tick_now():
    clock = FakeClock()
    sched, _ = _sched(clock)
    tick_now = clock.now_utc()
    assert sched.enqueue(_task("nb1", "single", "nb-item", 0, clock)) is True
    assert sched.enqueue(_task("nbk", "kline", "nb-k", 1, clock)) is True
    first = sched.next_due(tick_now)
    assert first is not None and first.id == "nb1"
    sched.mark_failure(first, Err("network", "timeout"), tick_now)
    pending = [t for t in sched._pending if t.id == "nb1"][0]
    assert pending.not_before is not None
    assert clock.parse_iso(pending.not_before) > tick_now
    nxt = sched.next_due(tick_now)
    assert nxt is not None
    assert nxt.id == "nbk"
    assert sched.state()["next_due_at"] is not None
    skipped = sched.next_due(tick_now, skip_not_before={"nb1"})
    assert skipped is None
    assert "nb1" in _pending_ids(sched)
