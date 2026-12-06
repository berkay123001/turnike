"""The inference lock: one model call at a time, /v1/decide first (security review 2026-10-15, M2).

A plain `threading.Lock` is not fair: a /v1/score_batch loop that releases the lock after one item and
takes it again for the next one usually wins against a /v1/decide thread that is already waiting, so a
CI decision could wait for most of a batch. `PriorityLock` counts waiting priority callers; a normal
caller (batch item, pointer experiment) only takes the lock when it is free AND no priority caller is
waiting, so a waiting decide runs right after the item in progress. Priority callers among themselves
are served in arrival order (tickets). Normal callers can starve only while decides keep arriving,
which the per-key request limits bound.
"""
from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Iterator


class PriorityLock:
    """Mutual exclusion where `hold(priority=True)` goes before every waiting `hold()`."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._held = False
        self._next_ticket = 0
        self._serving = 0

    def _priority_waiting(self) -> bool:
        return self._serving < self._next_ticket

    def acquire(self, priority: bool = False) -> None:
        with self._cond:
            if priority:
                ticket = self._next_ticket
                self._next_ticket += 1
                self._cond.wait_for(lambda: not self._held and self._serving == ticket)
                self._serving += 1
            else:
                self._cond.wait_for(lambda: not self._held and not self._priority_waiting())
            self._held = True

    def locked(self) -> bool:
        with self._cond:
            return self._held

    def release(self) -> None:
        with self._cond:
            if not self._held:
                raise RuntimeError("release of an unheld PriorityLock")
            self._held = False
            self._cond.notify_all()

    @contextmanager
    def hold(self, priority: bool = False) -> Iterator[None]:
        self.acquire(priority)
        try:
            yield
        finally:
            self.release()
