"""Простой TTL-кэш для данных новой главной панели."""

from __future__ import annotations

import time
from typing import Any


class DashboardCache:
    """Хранит DashboardData с TTL 60 с; сбрасывается вручную или по истечении TTL."""

    def __init__(self, ttl_seconds: float = 60.0) -> None:
        self._ttl = float(ttl_seconds)
        self._store: dict[tuple, tuple[float, Any]] = {}

    def get(self, key: tuple) -> Any | None:
        entry = self._store.get(key)
        if entry is None:
            return None
        ts, val = entry
        if (time.monotonic() - ts) > self._ttl:
            self._store.pop(key, None)
            return None
        return val

    def put(self, key: tuple, value: Any) -> None:
        self._store[key] = (time.monotonic(), value)

    def invalidate(self) -> None:
        self._store.clear()

    def is_stale(self, key: tuple) -> bool:
        return self.get(key) is None
