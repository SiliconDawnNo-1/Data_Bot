"""组合根（Composition Root）：C1 API + C2 意图 + C3 编译器 + C5 网关 + Host FSM + [P3]。

这里是**唯一**允许同时 import ``services.core.*`` 与 ``services.extensions.*`` 的地方
（DIP 静态检查只禁止 ``services/core/**`` 反向依赖扩展；组合根位于 ``services/`` 根目录，
属于应用装配层）。插件实现始终通过 ``ExtensionRegistry`` 以 SPI 协议注入 Core。
"""

from __future__ import annotations

from dataclasses import dataclass, field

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
from services.core.intent_engine import IntentEngine, OpenAiCompatibleSlotLlm
from services.core.runtime_settings import RuntimeSettings, runtime_settings
from services.core.semantic_compiler import SemanticCompiler, default_catalog
from services.core.spi.registry import ExtensionRegistry
from services.extensions.ext_viz_trace import VizTraceCompiler

LOCAL_PROFILES: frozenset[str] = frozenset({"local_lite", "local_doris"})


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
    if register_extensions:
        # 注册与开关解耦：开关打开即生效，关闭时 ExtensionRegistry 直接跳过调用
        registry.register("ext_viz_trace", VizTraceCompiler())

    llm_enabled = bool(settings.llm_api_key) if use_llm is None else use_llm
    intent_engine = IntentEngine(
        use_llm=llm_enabled,
        slot_llm=OpenAiCompatibleSlotLlm() if llm_enabled else None,
    )
    gateway = ExecutionGateway(catalog=default_catalog(), config=config)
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
        compiler=SemanticCompiler(catalog=default_catalog()),
        catalog=default_catalog(),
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
