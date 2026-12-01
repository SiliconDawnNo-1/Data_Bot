"""组合根（Composition Root）：C1 API + C2 意图 + C3 编译器 + C5 网关 + Host FSM + 7 大插件。

这里是**唯一**允许同时 import ``services.core.*`` 与 ``services.extensions.*`` 的地方
（DIP 静态检查只禁止 ``services/core/**`` 反向依赖扩展；组合根位于 ``services/`` 根目录，
属于应用装配层）。插件实现始终通过 ``ExtensionRegistry`` 以 SPI 协议注入 Core，
其自带 REST 路由由本组合根装配后注入 ``ApiServices.extension_routers``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import asyncpg
from fastapi import FastAPI
from redis.asyncio import Redis

from services.core.api.app import ApiServices, create_app
from services.core.api.auth import (
    Authenticator,
    DevPrefixTokenVerifier,
    PgUserDirectory,
    TokenVerifier,
)
from services.core.api.feedback import PgFeedbackWriter
from services.core.api.orchestrator import QueryOrchestrator
from services.core.config import (
    FeatureFlags,
    Guardrails,
    active_profile_name,
    feature_flags,
    guardrails,
)
from services.core.execution_gateway import ExecutionGateway
from services.core.host_fsm import (
    CancelRegistry,
    PgExecutionStore,
    RedisSlotLedger,
    RedisStreamPublisher,
    RedisThreadBlackboard,
)
from services.core.identity import PgSecurityContextProvider
from services.core.intent_engine import IntentEngine, OpenAiCompatibleSlotLlm
from services.core.query_engine import CoreQueryEngine
from services.core.runtime_settings import RuntimeSettings, runtime_settings
from services.core.sandbox import SandboxRunner
from services.core.semantic_compiler import SemanticCompiler, default_catalog
from services.core.spi.registry import ExtensionRegistry
from services.extensions.ext_correction_gov import (
    CorrectionGovernor,
    PgApprovalRepository,
    PgAuditRepository,
    PgRuleRepository,
)
from services.extensions.ext_correction_gov import build_router as build_correction_router
from services.extensions.ext_guided_skills import GuidedSkillsService, PlaybookExecutor
from services.extensions.ext_guided_skills import build_router as build_skills_router
from services.extensions.ext_kpi_launchpad import KpiLaunchpad, PgKpiCardRepository
from services.extensions.ext_kpi_launchpad import build_router as build_kpi_router
from services.extensions.ext_kpi_scheduler import (
    AiomysqlDorisSnapshotSink,
    KpiScheduler,
    PgSnapshotRepository,
    PgSubscriptionRepository,
)
from services.extensions.ext_kpi_scheduler import build_router as build_scheduler_router
from services.extensions.ext_proactive_insights import (
    AntiFatigueConfig,
    InMemoryDeliveryLedger,
    InMemorySeriesRepository,
    InMemoryUsageRepository,
    ProactiveInsights,
)
from services.extensions.ext_user_memory import PgMemoryRepository, UserMemoryProvider
from services.extensions.ext_user_memory import build_router as build_memory_router
from services.extensions.ext_viz_trace import VizTraceCompiler

LOCAL_PROFILES: frozenset[str] = frozenset({"local_lite", "local_doris"})


def _limit(flags: FeatureFlags, name: str, key: str, default: int) -> int:
    extra = flags.extension(name).model_extra or {}
    limits = extra.get("limits") or {}
    value = limits.get(key, default)
    return int(value) if isinstance(value, (int, float)) else default


def _anti_fatigue_config(flags: FeatureFlags) -> AntiFatigueConfig:
    extra = flags.extension("ext_proactive_insights").model_extra or {}
    limits = extra.get("anti_fatigue") or {}

    def get(key: str, default: float) -> float:
        value = limits.get(key, default)
        return float(value) if isinstance(value, (int, float)) else default

    return AntiFatigueConfig(
        min_history_points=int(get("min_history_points", 30)),
        max_p_value=get("max_p_value", 0.01),
        max_daily_digest=int(get("max_daily_digest_per_user", 1)),
        max_weekly_push=int(get("max_weekly_push_per_user", 3)),
        dedup_hours=int(get("dedup_same_root_hours", 72)),
    )


def select_token_verifier(*, profile: str, override: TokenVerifier | None = None) -> TokenVerifier:
    """认证实现的唯一装配点。

    ``dev:<user_id>`` 静态令牌只允许本地 Profile；生产 Profile 必须显式注入 IAM
    验签实现，否则拒绝启动保存证零信任链路不被静默弱化。
    """
    if override is not None:
        return override
    if profile not in LOCAL_PROFILES:
        raise RuntimeError(
            f"Profile {profile!r} 禁止 DevPrefixTokenVerifier；必须注入 IAM TokenVerifier 实现"
        )
    return DevPrefixTokenVerifier()


@dataclass
class EngineRuntime:
    services: ApiServices
    app: FastAPI
    gateway: ExecutionGateway
    pool: asyncpg.Pool
    redis: Redis
    flags: FeatureFlags
    config: Guardrails
    _closed: bool = field(default=False, repr=False)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        await self.gateway.aclose()
        await self.pool.close()
        await self.redis.aclose()


async def build_services(
    *,
    settings: RuntimeSettings | None = None,
    use_llm: bool | None = None,
    register_extensions: bool = True,
    flags: FeatureFlags | None = None,
    verifier: TokenVerifier | None = None,
) -> tuple[ApiServices, ExecutionGateway, asyncpg.Pool, Redis, FeatureFlags, Guardrails]:
    settings = settings or runtime_settings()
    flags = flags or feature_flags()
    config = guardrails()
    token_verifier = select_token_verifier(profile=active_profile_name(), override=verifier)

    pool = await asyncpg.create_pool(settings.postgres_dsn, min_size=1, max_size=5)
    redis: Redis = Redis.from_url(
        settings.redis_url,
        decode_responses=True,
        socket_timeout=settings.redis_socket_timeout_s,
        socket_connect_timeout=settings.redis_socket_connect_timeout_s,
    )

    registry = ExtensionRegistry(flags)
    catalog = default_catalog()
    compiler = SemanticCompiler(catalog=catalog)
    gateway = ExecutionGateway(catalog=catalog, config=config)
    query_engine = CoreQueryEngine(compiler=compiler, gateway=gateway, catalog=catalog)
    security_provider = PgSecurityContextProvider(pool)

    extension_routers: list[Any] = []
    if register_extensions:
        # 注册与开关解耦：开关打开即生效，关闭时 ExtensionRegistry 直接跳过调用
        registry.register("ext_viz_trace", VizTraceCompiler())

        memory = UserMemoryProvider(
            PgMemoryRepository(pool),
            query_engine,
            half_life_days=_limit(flags, "ext_user_memory", "half_life_days", 14),
            max_context_tokens=_limit(flags, "ext_user_memory", "max_context_pack_tokens", 400),
            watch_min_hits=_limit(flags, "ext_user_memory", "watch_template_min_hits_14d", 3),
            prewarm_max_templates=_limit(flags, "ext_user_memory", "prewarm_max_templates_per_user", 5),
            prewarm_concurrency=_limit(flags, "ext_user_memory", "prewarm_global_concurrency", 2),
        )
        registry.register("ext_user_memory", memory)
        extension_routers.append(build_memory_router(memory))

        launchpad = KpiLaunchpad(PgKpiCardRepository(pool), query_engine)
        registry.register("ext_kpi_launchpad", launchpad)
        extension_routers.append(build_kpi_router(launchpad))

        scheduler = KpiScheduler(
            PgSubscriptionRepository(pool),
            PgSnapshotRepository(pool),
            query_engine,
            security_provider,
            sink=AiomysqlDorisSnapshotSink(
                host=settings.doris_host,
                port=settings.doris_port,
                user=settings.doris_user,
                password=settings.doris_password,
            ),
            max_backfill_days=_limit(flags, "ext_kpi_scheduler", "max_backfill_days", 30),
        )
        registry.register("ext_kpi_scheduler", scheduler)
        extension_routers.append(build_scheduler_router(scheduler))

        governor = CorrectionGovernor(
            PgRuleRepository(pool), PgApprovalRepository(pool), PgAuditRepository(pool)
        )
        registry.register("ext_correction_gov", governor)
        extension_routers.append(build_correction_router(governor))

        skills = GuidedSkillsService(
            runner=SandboxRunner(),
            metric_catalog=catalog,
            executor=PlaybookExecutor(
                query_engine,
                max_user_concurrency=config.loop_and_budget_caps.user_max_concurrent_slots,
                deadline_ms=int(
                    (config.lanes["L2_RCA_SKILL"].model_extra or {}).get(
                        "v1_local_deadline_ms", 15000
                    )
                ),
            ),
            clock=lambda: datetime.now(ZoneInfo(config.calendar.timezone)).date(),
        )
        registry.register("ext_guided_skills", skills)
        extension_routers.append(build_skills_router(skills))

        # [P5] 纯异步 worker：v1 本地只注册 SPI 能力与反疲劳内核；
        # 序列/用量数据源与 PG 触达账本由 Stage C 运维接入后再启动定时巡检。
        # 任何没有确定性 Top-K 归因的候选都会被内核丢弃，绝不产生裸告警。
        registry.register(
            "ext_proactive_insights",
            ProactiveInsights(
                series=InMemorySeriesRepository(),
                usage=InMemoryUsageRepository(),
                ledger=InMemoryDeliveryLedger(),
                attribution=lambda metric_uri, points: None,
                audience=lambda tenant_id, domain_id: (),
                config=_anti_fatigue_config(flags),
            ),
        )

    llm_enabled = bool(settings.llm_api_key) if use_llm is None else use_llm
    intent_engine = IntentEngine(
        use_llm=llm_enabled,
        slot_llm=OpenAiCompatibleSlotLlm() if llm_enabled else None,
    )
    store = PgExecutionStore(pool)
    cancel_registry = CancelRegistry()
    orchestrator = QueryOrchestrator(
        intent_engine=intent_engine,
        gateway=gateway,
        registry=registry,
        store=store,
        blackboard=RedisThreadBlackboard(redis),
        slots=RedisSlotLedger(redis),
        events=RedisStreamPublisher(redis),
        cancel_registry=cancel_registry,
        compiler=compiler,
        catalog=catalog,
        flags=flags,
        config=config,
    )
    services = ApiServices(
        authenticator=Authenticator(
            verifier=token_verifier,
            directory=PgUserDirectory(pool),
        ),
        orchestrator=orchestrator,
        store=store,
        cancel_registry=cancel_registry,
        feedback=PgFeedbackWriter(pool),
        flags=flags,
        profile=settings.profile,
        extension_routers=tuple(extension_routers),
    )
    return services, gateway, pool, redis, flags, config


async def build_runtime(
    *,
    settings: RuntimeSettings | None = None,
    use_llm: bool | None = None,
    register_extensions: bool = True,
    app: FastAPI | None = None,
) -> EngineRuntime:
    services, gateway, pool, redis, flags, config = await build_services(
        settings=settings,
        use_llm=use_llm,
        register_extensions=register_extensions,
    )
    if app is None:
        app = create_app(services)
    else:
        app.state.services = services
        # ``python -m services`` 的 lifespan 路径在 app 创建后才装配服务；
        # 扩展路由必须在这里补挂，否则真实运行下 KPI/技能/纠偏等全部 404。
        if not getattr(app.state, "extension_routers_mounted", False):
            for router in services.extension_routers:
                app.include_router(router)
            app.state.extension_routers_mounted = True
    return EngineRuntime(
        services=services,
        app=app,
        gateway=gateway,
        pool=pool,
        redis=redis,
        flags=flags,
        config=config,
    )


__all__ = ["LOCAL_PROFILES", "EngineRuntime", "build_runtime", "build_services", "select_token_verifier"]
