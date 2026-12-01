"""SPI 注册表：超时/异常隔离、FAIL_OPEN/FAIL_CLOSED 语义与核心独立运行。"""

from __future__ import annotations

import asyncio

import pytest
from contracts.extension_dto import PersonalContextPack
from contracts.security import RlsOrgScope, UserSecurityContext
from services.core.config import feature_flags
from services.core.spi.protocols import MemoryProvider
from services.core.spi.registry import ExtensionFailure, ExtensionRegistry


def _ctx() -> UserSecurityContext:
    return UserSecurityContext.build(
        tenant_id="default",
        user_id="u_sales_east",
        primary_dept_id="dept_sales_east",
        primary_domain_id="sales",
        sensitivity_clearance=2,
        rls_org_scope=RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",)),
    )


class _FakeMemory:
    def __init__(self, *, delay: float = 0.0, boom: bool = False) -> None:
        self.delay = delay
        self.boom = boom

    async def fetch_context_pack(self, ctx, *, max_tokens: int = 400) -> PersonalContextPack:
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.boom:
            raise RuntimeError("memory backend down")
        return PersonalContextPack(user_id=ctx.user_id, rls_scope_hash=ctx.rls_scope_hash)

    async def record_query_signal(self, event: dict) -> None: ...

    async def invalidate_user_scope(self, user_id: str, old_rls_scope_hash: str) -> int:
        return 0


class _FakeCorrection:
    def __init__(self, *, boom: bool = True) -> None:
        self.boom = boom

    async def apply_personal_correction(self, trace_id, req, ctx):
        if self.boom:
            raise PermissionError("safety boundary")
        return None

    async def fetch_active_rules(self, ctx, domain_id):
        if self.boom:
            raise RuntimeError("pg read timeout")
        return ()


def _flags_with(name: str, enabled: bool):
    flags = feature_flags()
    ext = flags.extension(name)
    return flags.model_copy(update={"extensions": {**flags.extensions, name: ext.model_copy(update={"enabled": enabled})}})


@pytest.mark.asyncio
async def test_disabled_extension_is_skipped() -> None:
    # Wave 2 已交付默认开启；本用例显式关闭以验证注册表门控语义。
    registry = ExtensionRegistry(_flags_with("ext_user_memory", False))
    registry.register("ext_user_memory", _FakeMemory())
    result = await registry.call("ext_user_memory", "fetch_context_pack", _ctx())
    assert result.called is False
    assert result.degraded is False
    assert result.value is None


@pytest.mark.asyncio
async def test_timeout_is_isolated_with_degradation_code() -> None:
    registry = ExtensionRegistry(feature_flags())
    registry.register("ext_viz_trace", _FakeMemory(delay=0.5))
    result = await registry.call("ext_viz_trace", "fetch_context_pack", _ctx(), fallback={"table": True})
    assert result.called is True
    assert result.degraded is True
    assert result.degradation_code == "VIZ_FALLBACK_TABLE_ONLY"
    assert result.value == {"table": True}
    assert 90 <= result.elapsed_ms < 500


@pytest.mark.asyncio
async def test_exception_fail_open_returns_fallback() -> None:
    registry = ExtensionRegistry(feature_flags())
    registry.register("ext_viz_trace", _FakeMemory(boom=True))
    result = await registry.call("ext_viz_trace", "fetch_context_pack", _ctx(), fallback="TABLE_ONLY")
    assert result.degraded is True
    assert result.value == "TABLE_ONLY"


@pytest.mark.asyncio
async def test_fail_closed_write_raises() -> None:
    flags = _flags_with("ext_correction_gov", True)
    registry = ExtensionRegistry(flags)
    registry.register("ext_correction_gov", _FakeCorrection(boom=True))
    with pytest.raises(ExtensionFailure) as exc:
        await registry.call("ext_correction_gov", "apply_personal_correction", "tr_1", {}, _ctx())
    assert exc.value.code == "PERSONAL_CORRECTIONS_SKIPPED"


@pytest.mark.asyncio
async def test_default_policy_for_read_write_split_is_fail_closed() -> None:
    """P7 未显式指定策略时默认走写路径（FAIL_CLOSED），防止安全边界被漏传绕过。"""
    flags = _flags_with("ext_correction_gov", True)
    registry = ExtensionRegistry(flags)
    registry.register("ext_correction_gov", _FakeCorrection(boom=True))
    with pytest.raises(ExtensionFailure):
        await registry.call("ext_correction_gov", "apply_personal_correction", "tr_1", {}, _ctx())


@pytest.mark.asyncio
async def test_fail_open_read_path_degrades_instead_of_raising() -> None:
    flags = _flags_with("ext_correction_gov", True)
    registry = ExtensionRegistry(flags)
    registry.register("ext_correction_gov", _FakeCorrection(boom=True))
    result = await registry.call(
        "ext_correction_gov", "fetch_active_rules", _ctx(), "sales", policy="read", fallback=()
    )
    assert result.degraded is True
    assert result.value == ()


@pytest.mark.asyncio
async def test_core_only_flags_disable_every_extension() -> None:
    registry = ExtensionRegistry(feature_flags().reset_to_core_only())
    assert registry.enabled_names() == ()
    result = await registry.call("ext_viz_trace", "compile", None, None)
    assert result.called is False


def test_register_unknown_extension_is_rejected() -> None:
    registry = ExtensionRegistry(feature_flags())
    with pytest.raises(KeyError):
        registry.register("ext_not_exists", object())


def test_fake_memory_satisfies_protocol() -> None:
    assert isinstance(_FakeMemory(), MemoryProvider)
