"""进程内运行中查询的取消句柄注册表（v1 单进程）。

取消语义：
- 键为 ``(tenant_id, trace_id)``，跨租户同名 trace 互不可见；
- 每次 ``begin`` 生成唯一 run token 注册 ``asyncio.Event``；重复的 ``X-Request-Id``
  （客户端重试/重放）各自持有独立句柄，互不串扰；
- ``POST /executions/{trace_id}/cancel`` 对同一租户同一 trace 的**所有活跃 run** 置位；
- 执行结束（无论成败）按 token 注销，先结束者不会切断仍在运行的同类 trace；
- 执行器监听事件后 1s 内下发物理 ``KILL QUERY``。
"""

from __future__ import annotations

import asyncio
import uuid

_SEP = "\x1f"


def _key(tenant_id: str, trace_id: str) -> str:
    return f"{tenant_id}{_SEP}{trace_id}"


class CancelRegistry:
    def __init__(self) -> None:
        self._events: dict[str, dict[str, asyncio.Event]] = {}

    def register(self, *, tenant_id: str, trace_id: str) -> tuple[str, asyncio.Event]:
        token = uuid.uuid4().hex
        event = asyncio.Event()
        self._events.setdefault(_key(tenant_id, trace_id), {})[token] = event
        return token, event

    def unregister(self, *, tenant_id: str, trace_id: str, token: str) -> None:
        key = _key(tenant_id, trace_id)
        events = self._events.get(key)
        if not events:
            return
        events.pop(token, None)
        if not events:
            self._events.pop(key, None)

    def cancel(self, *, tenant_id: str, trace_id: str) -> bool:
        events = self._events.get(_key(tenant_id, trace_id))
        if not events:
            return False
        for event in events.values():
            event.set()
        return True

    def is_running(self, *, tenant_id: str, trace_id: str) -> bool:
        return bool(self._events.get(_key(tenant_id, trace_id)))

    def active_traces(self) -> tuple[str, ...]:
        return tuple(self._events)


__all__ = ["CancelRegistry"]
