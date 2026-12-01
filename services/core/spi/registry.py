"""扩展插件注册表与统一故障隔离调用器。

所有插件调用必须经过 :meth:`ExtensionRegistry.call`，由它统一执行：

- Feature Flag 门控（关闭 ⇒ 不调用、不记降级）；
- ``asyncio.wait_for(timeout_ms)`` 超时隔离；
- ``failure_policy`` 语义：``FAIL_OPEN`` / ``ISOLATED`` / ``ASYNC_ISOLATED`` 降级返回兜底值，
  ``FAIL_CLOSED`` 抛出 :class:`ExtensionFailure` 阻断写路径；
- 降级码写入调用结果，供 ``receipt.degradations[]`` 汇总（零静默降级）。
"""

from __future__ import annotations

import asyncio
import inspect
import time
from dataclasses import dataclass
from typing import Any, Literal

from services.core.config import ExtensionConfig, FeatureFlags, feature_flags

PolicyName = Literal["default", "read", "write"]


class ExtensionFailure(RuntimeError):
    """FAIL_CLOSED 插件调用失败（写路径安全边界，必须向上抛出）。"""

    def __init__(self, extension: str, method: str, code: str, cause: BaseException) -> None:
        super().__init__(f"[{extension}.{method}] {code}: {cause!r}")
        self.extension = extension
        self.method = method
        self.code = code


@dataclass(frozen=True)
class ExtensionCallResult[T]:
    value: T | None
    called: bool
    degraded: bool
    degradation_code: str | None
    elapsed_ms: int


class ExtensionRegistry:
    def __init__(self, flags: FeatureFlags | None = None) -> None:
        self._flags = flags or feature_flags()
        self._impls: dict[str, Any] = {}

    # -- 注册与查询 --------------------------------------------------------
    def register(self, name: str, impl: Any) -> None:
        self._flags.extension(name)  # 未在 feature_flags 中声明的插件禁止注册
        self._impls[name] = impl

    def get(self, name: str) -> Any | None:
        return self._impls.get(name)

    def is_enabled(self, name: str) -> bool:
        return self._flags.extension(name).enabled

    def enabled_names(self) -> tuple[str, ...]:
        return tuple(n for n, ext in self._flags.extensions.items() if ext.enabled)

    def _resolve_policy(self, ext: ExtensionConfig, policy: PolicyName) -> str:
        if policy == "read" and ext.failure_policy_read:
            return ext.failure_policy_read
        if policy == "write":
            return ext.failure_policy_write or "FAIL_CLOSED"
        # 默认取最保守策略：读写分离插件（如 P7）默认按写路径 FAIL_CLOSED，
        # 读路径必须显式传 policy="read"，避免漏传导致安全边界被绕过。
        return ext.failure_policy or ext.failure_policy_write or ext.failure_policy_read or "FAIL_CLOSED"

    # -- 统一调用 ----------------------------------------------------------
    async def call(
        self,
        name: str,
        method: str,
        *args: Any,
        fallback: Any = None,
        policy: PolicyName = "default",
        **kwargs: Any,
    ) -> ExtensionCallResult[Any]:
        ext = self._flags.extension(name)
        if not ext.enabled:
            return ExtensionCallResult(value=None, called=False, degraded=False,
                                       degradation_code=None, elapsed_ms=0)
        impl = self.get(name)
        if impl is None:
            raise LookupError(f"扩展 {name} 已启用但未注册实现")

        fn = getattr(impl, method, None)
        if fn is None:
            raise AttributeError(f"扩展 {name} 缺少方法 {method}")

        resolved_policy = self._resolve_policy(ext, policy)
        started = time.perf_counter()

        async def _invoke() -> Any:
            # 同步实现（如 [P3] VizCompiler 纯函数）放入线程池：wait_for 才能真正抢占超时，
            # 且插件内的同步阻塞不会卡死事件循环（failure_policy 才能按 100ms 生效）。
            if inspect.iscoroutinefunction(fn):
                return await fn(*args, **kwargs)
            result = await asyncio.to_thread(fn, *args, **kwargs)
            if asyncio.iscoroutine(result):
                return await result
            return result

        try:
            if ext.timeout_ms > 0:
                value = await asyncio.wait_for(_invoke(), timeout=ext.timeout_ms / 1000)
            else:
                value = await _invoke()
        except Exception as exc:  # noqa: BLE001 - 统一故障隔离入口
            elapsed = int((time.perf_counter() - started) * 1000)
            if resolved_policy == "FAIL_CLOSED":
                raise ExtensionFailure(name, method, ext.degradation_code, exc) from exc
            return ExtensionCallResult(value=fallback, called=True, degraded=True,
                                       degradation_code=ext.degradation_code, elapsed_ms=elapsed)

        elapsed = int((time.perf_counter() - started) * 1000)
        return ExtensionCallResult(value=value, called=True, degraded=False,
                                   degradation_code=None, elapsed_ms=elapsed)


__all__ = ["ExtensionCallResult", "ExtensionFailure", "ExtensionRegistry"]
