"""沙箱执行器：白名单门控 + 超时隔离 + ``EXPLORATORY`` 认证标记。

任何归因调用必须经过 :meth:`SandboxRunner.run`：

- 函数名必须同时出现在 ``config/guardrails.yaml → lanes.L2_RCA_SKILL.sandbox_whitelist_functions``
  与内置实现注册表中，否则 ``ERR_SANDBOX_FUNCTION_NOT_WHITELISTED``；
- 无网策略必须为 ``True``（``sandbox_network_disabled``），否则拒绝运行；
- 超过 ``sandbox_timeout_ms`` 抛 ``ERR_SANDBOX_TIMEOUT``（工作线程为守护线程，
  输入已由纯函数做上界校验，不会放大为无界计算）；
- 输出统一带 ``certification_level = "EXPLORATORY"``（探索型归因绝不冒充认证数值）。
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from contracts.sandbox import SandboxExecution

from services.core.config import guardrails

from .statistics import (
    adtributor_surprise,
    cohort_curve_drift,
    mix_vs_rate_shift,
    waterfall_bridge,
)

SandboxFunction = Callable[..., Any]

#: 内置白名单函数注册表（名称即 guardrails 中声明的函数名）。
SANDBOX_FUNCTIONS: dict[str, SandboxFunction] = {
    "adtributor_surprise": adtributor_surprise,
    "mix_vs_rate_shift": mix_vs_rate_shift,
    "cohort_curve_drift": cohort_curve_drift,
    "waterfall_bridge": waterfall_bridge,
}

#: 沙箱函数均为纯 CPU 有界计算；每次调用使用独立守护线程，
#: 超时线程不会污染固定线程池导致后续毫秒级调用排队饿死。


class SandboxExecutionError(RuntimeError):
    """执行器层面的稳定错误（白名单/网络策略/超时）。"""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message


@dataclass(frozen=True)
class SandboxPolicy:
    whitelist: frozenset[str]
    timeout_ms: int
    network_disabled: bool


def sandbox_policy() -> SandboxPolicy:
    """从 ``guardrails.yaml`` 读取 L2_RCA_SKILL 沙箱策略（唯一真源，零硬编码）。"""

    lane = guardrails().lanes["L2_RCA_SKILL"]
    extra: Mapping[str, Any] = lane.model_extra or {}
    whitelist = frozenset(str(name) for name in extra.get("sandbox_whitelist_functions") or ())
    return SandboxPolicy(
        whitelist=whitelist,
        timeout_ms=int(extra.get("sandbox_timeout_ms", 3000)),
        network_disabled=bool(extra.get("sandbox_network_disabled", True)),
    )


class SandboxRunner:
    """白名单 + 超时 + 认证标记的唯一执行入口。"""

    def __init__(
        self,
        policy: SandboxPolicy | None = None,
        functions: Mapping[str, SandboxFunction] | None = None,
    ) -> None:
        self._policy = policy or sandbox_policy()
        self._functions = dict(functions or SANDBOX_FUNCTIONS)

    @property
    def policy(self) -> SandboxPolicy:
        return self._policy

    def whitelisted(self) -> tuple[str, ...]:
        return tuple(sorted(self._policy.whitelist))

    def run(self, function_name: str, *args: Any, **kwargs: Any) -> SandboxExecution:
        if not self._policy.network_disabled:
            raise SandboxExecutionError(
                "ERR_SANDBOX_NETWORK_POLICY_INVALID",
                "无网白名单沙箱必须启用 sandbox_network_disabled",
            )
        function = self._functions.get(function_name)
        if function_name not in self._policy.whitelist or function is None:
            raise SandboxExecutionError(
                "ERR_SANDBOX_FUNCTION_NOT_WHITELISTED",
                f"函数 {function_name!r} 不在白名单 {sorted(self._policy.whitelist)} 中",
            )
        started = time.perf_counter()
        outcome: dict[str, Any] = {}

        def _target() -> None:
            try:
                outcome["value"] = function(*args, **kwargs)
            except BaseException as exc:  # noqa: BLE001 - 原样回传给调用线程
                outcome["error"] = exc

        worker = threading.Thread(
            target=_target, name=f"databot-sandbox-{function_name}", daemon=True
        )
        worker.start()
        worker.join(timeout=self._policy.timeout_ms / 1000)
        if worker.is_alive():
            raise SandboxExecutionError(
                "ERR_SANDBOX_TIMEOUT",
                f"沙箱函数 {function_name} 超过 {self._policy.timeout_ms}ms",
            )
        if "error" in outcome:
            raise outcome["error"]
        elapsed_ms = int((time.perf_counter() - started) * 1000)
        return SandboxExecution(
            function_name=function_name, value=outcome.get("value"), elapsed_ms=elapsed_ms
        )


__all__ = [
    "SANDBOX_FUNCTIONS",
    "SandboxExecutionError",
    "SandboxPolicy",
    "SandboxRunner",
    "sandbox_policy",
]
