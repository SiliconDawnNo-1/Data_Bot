"""全局唯一运行时配置真源的强类型加载器。

SSOT 铁律（见 README 第一节）：代码中严禁硬编码或另定义阈值，
所有模块必须通过本模块加载：

- ``config/guardrails.yaml``      —— 车道阈值 / SLA / 预算 / 隐私 / 引擎红线 / 降级矩阵
- ``config/feature_flags.yaml``   —— 运行时 Profile / 意图面门控 / 7 个插件开关

设计取舍（KISS × SDD）：
- 被 Core 直接消费的段落建模为 frozen Pydantic 模型，拼写错误在加载期直接暴露；
- Phase 3+ 才会用到的段落（engine_redlines / value_linking / degradation_matrix）
  保留为只读映射，避免提前建模（YAGNI），但类型上仍是 ``Mapping`` 而非 ``Any``；
- 顶层 ``extra="forbid"``：新增配置段落必须同步更新本模块，防止配置静默失效。
"""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

# --------------------------------------------------------------------------
# 路径与通用加载
# --------------------------------------------------------------------------


def repo_root() -> Path:
    """定位仓库根目录：优先环境变量，其次按本文件位置向上查找 ``config/`` 目录。"""
    override = os.environ.get("DATABOT_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    for candidate in Path(__file__).resolve().parents:
        if (candidate / "config" / "guardrails.yaml").is_file():
            return candidate
    raise RuntimeError("无法定位 Data_Bot 仓库根目录（config/guardrails.yaml 不存在）")


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(f"配置真源缺失: {path}")
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"配置真源必须是 YAML 映射: {path}")
    return data


class _StrictModel(BaseModel):
    """只读 + 拒绝未知字段的基类。"""

    model_config = ConfigDict(frozen=True, extra="forbid")


# --------------------------------------------------------------------------
# guardrails.yaml
# --------------------------------------------------------------------------


class SpillStoreConfig(_StrictModel):
    backend: str
    require_post_masking_only: bool
    ttl_minutes: int
    require_hmac_binding: tuple[str, ...]


class SecurityKeys(_StrictModel):
    rls_scope_hash_algo: str
    safe_result_key_components: tuple[str, ...]
    forbid_cross_user_llm_batching: bool
    forbid_blind_thread_sticky: bool
    require_blackboard_inheritance_match: tuple[str, ...]
    spill_store: SpillStoreConfig

    @model_validator(mode="after")
    def _check_composite_key(self) -> SecurityKeys:
        required = {
            "tenant_id",
            "canonical_dsl_hash",
            "rls_scope_hash",
            "sensitivity_clearance",
            "metric_spec_hash",
            "data_watermark",
            "engine_id",
        }
        missing = required - set(self.safe_result_key_components)
        if missing:
            raise ValueError(f"safe_result_key 缺少必需分量: {sorted(missing)}")
        return self

    @property
    def inheritance_keys(self) -> frozenset[str]:
        return frozenset(self.require_blackboard_inheritance_match)


class LaneConfig(_StrictModel):
    """车道配置按 Lane 差异化建模，未列出的字段允许存在但必须显式访问。"""

    model_config = ConfigDict(frozen=True, extra="allow")

    description: str
    max_llm_calls: int | None = None
    global_sla_timeout_ms: int | None = None
    p95_target_ms: int | None = None
    kpi_card_p95_target_ms: int | None = None
    daily_snapshot_p95_target_ms: int | None = None
    hard_timeout_ms: int | None = None
    max_qps: int | None = None
    max_scan_rows: int | None = None
    max_scan_bytes_gb: float | None = None
    estimated_latency_max_sec: int | None = None
    doris_workload_group: str | None = None
    exec_mem_limit_gb: int | None = None
    engine_query_timeout_ms: int | None = None
    max_concurrent_global: int | None = None
    max_concurrent_per_dept: int | None = None
    sync_execution_forbidden: bool | None = None
    cache_ttl_seconds: int | None = None
    singleflight_refcount_ttl_seconds: int | None = None


class CalendarConfig(_StrictModel):
    """确定性企业日历（Step 1 时间解析唯一真源）。"""

    timezone: str
    fiscal_year_start_month: int = Field(ge=1, le=12)
    week_start_day: Literal["MONDAY", "SUNDAY"]


class CboEstimation(_StrictModel):
    primary_mode: str
    explain_gray_zone_enabled: bool
    explain_gray_zone_timeout_ms: int
    explain_max_qps: int


class CancellationPolicy(_StrictModel):
    propagate_trace_id_as_query_id: bool
    mandatory_physical_kill_query: bool
    kill_ack_sla_ms: int
    singleflight_refcount_cancel: bool


class LoopAndBudgetCaps(_StrictModel):
    max_clarify_turns: int
    max_ast_repair_retry: int
    max_gate4_backtrack: int
    user_max_concurrent_slots: int
    hitl_ticket_dedup_window_hours: int
    hitl_first_response_sla_minutes: int
    cbo_estimation: CboEstimation
    cancellation: CancellationPolicy

    @model_validator(mode="after")
    def _no_gate4_backtrack(self) -> LoopAndBudgetCaps:
        # 红线：Gate 4 0 行严禁触发隐藏回溯重查死循环
        if self.max_gate4_backtrack != 0:
            raise ValueError("max_gate4_backtrack 必须为 0（架构不变量）")
        return self


class Disambiguation(_StrictModel):
    w1_dept_match: float
    w2_explicit_domain: float
    w3_dim_cooccurrence: float
    auto_lock_min_delta: float
    forbid_w1_autolock_on_company_wide: bool
    forbid_prev_turn_domain_sticky_in_w3: bool
    allow_executive_default_domain_preference: bool


class MaterializationPruning(_StrictModel):
    mandatory_gates: tuple[str, ...]
    forbid_cross_grain_rollup_aggs: tuple[str, ...]
    on_gate_miss: str

    @model_validator(mode="after")
    def _check_four_gates(self) -> MaterializationPruning:
        expected = {
            "spec_hash_eq",
            "additivity_compatible",
            "watermark_ok",
            "dqc_status_eq_PASSED",
        }
        if set(self.mandatory_gates) != expected:
            raise ValueError(f"物化四重门禁必须恰为 {sorted(expected)}")
        return self


class PrivacyAndAuthz(_StrictModel):
    online_authz_mode: str
    forbid_outer_where_right_table_rls: bool
    policy_conflict_resolution: str
    default_min_k_anonymity: int
    high_sensitivity_min_k_anonymity: int
    dominance_top1_max_ratio: float
    require_safe_slice_whitelist_for_l3_l4: bool
    session_bitmap_differencing_removed: Literal[True]

    @model_validator(mode="after")
    def _check_k_levels(self) -> PrivacyAndAuthz:
        if self.high_sensitivity_min_k_anonymity < self.default_min_k_anonymity:
            raise ValueError("高敏 k-匿名阈值不得低于默认阈值")
        if not 0.5 <= self.dominance_top1_max_ratio < 1.0:
            raise ValueError("dominance_top1_max_ratio 应在 [0.5, 1.0) 区间")
        return self


class NumericTolerances(_StrictModel):
    integer_count: Literal["EXACT_EQUAL"]
    currency_amount_rel: float
    ratio_and_attribution_abs: float
    null_equals_zero_forbidden: Literal[True]


class VerificationAndAccuracy(_StrictModel):
    tier_a_target_wilson_95_lower_bound: float
    tier_a_sprint_target_range: tuple[float, float]
    expected_clarify_or_abstain_budget_range: tuple[float, float]
    gate3_backtrans_max_summary_tokens: int
    gate4_cold_start_min_history_points: int
    reconciliation_bridge_max_residual_ratio: float
    numeric_tolerances: NumericTolerances

    @model_validator(mode="after")
    def _check_accuracy_floor(self) -> VerificationAndAccuracy:
        low = self.tier_a_target_wilson_95_lower_bound
        if not 0.0 < low <= 1.0:
            raise ValueError("TIER_A Wilson 下界必须在 (0, 1] 区间")
        sprint_lo, sprint_hi = self.tier_a_sprint_target_range
        if sprint_lo < low or sprint_hi < sprint_lo:
            raise ValueError("冲刺目标区间必须包含且不劣于硬门禁")
        return self


class DegradationEntry(_StrictModel):
    model_config = ConfigDict(frozen=True, extra="allow")

    fault_type: str
    impact: str
    action: str
    receipt_code: str
    alert_severity: str


class Guardrails(_StrictModel):
    schema_version: str
    effective_date: str
    security_keys: SecurityKeys
    calendar: CalendarConfig
    lanes: dict[str, LaneConfig]
    loop_and_budget_caps: LoopAndBudgetCaps
    disambiguation: Disambiguation
    materialization_pruning: MaterializationPruning
    privacy_and_authz: PrivacyAndAuthz
    engine_redlines: dict[str, dict[str, Any]]
    value_linking_and_federation: dict[str, Any]
    verification_and_accuracy: VerificationAndAccuracy
    degradation_matrix: tuple[DegradationEntry, ...]

    @model_validator(mode="after")
    def _check_lanes(self) -> Guardrails:
        required = {"L0_CACHE_KV", "L1_FAST_OLAP", "L2_HEAVY_FEDERATED", "L3_ASYNC_BATCH"}
        missing = required - set(self.lanes)
        if missing:
            raise ValueError(f"缺少车道定义: {sorted(missing)}")
        if self.lanes["L3_ASYNC_BATCH"].sync_execution_forbidden is not True:
            raise ValueError("L3 车道必须禁止同步执行")
        l0 = self.lanes["L0_CACHE_KV"]
        if not l0.cache_ttl_seconds or l0.cache_ttl_seconds <= 0:
            raise ValueError("L0 cache_ttl_seconds 必须为正整数")
        if not l0.singleflight_refcount_ttl_seconds or l0.singleflight_refcount_ttl_seconds <= 0:
            raise ValueError("L0 singleflight_refcount_ttl_seconds 必须为正整数")
        return self

    @property
    def l0(self) -> LaneConfig:
        return self.lanes["L0_CACHE_KV"]

    @property
    def l1(self) -> LaneConfig:
        return self.lanes["L1_FAST_OLAP"]

    @property
    def l2(self) -> LaneConfig:
        return self.lanes["L2_HEAVY_FEDERATED"]

    @property
    def l3(self) -> LaneConfig:
        return self.lanes["L3_ASYNC_BATCH"]

    def degradation_code(self, fault_type: str) -> str:
        for entry in self.degradation_matrix:
            if entry.fault_type == fault_type:
                return entry.receipt_code
        raise KeyError(f"未登记的故障类型: {fault_type}")


# --------------------------------------------------------------------------
# feature_flags.yaml
# --------------------------------------------------------------------------

SPI_PROTOCOLS: frozenset[str] = frozenset(
    {
        "MemoryProvider",
        "SkillRegistry",
        "VizCompiler",
        "KpiLaunchpadService",
        "InsightClusterer",
        "SnapshotScheduler",
        "CorrectionApprover",
    }
)

FAILURE_POLICIES: frozenset[str] = frozenset(
    {"FAIL_OPEN", "FAIL_CLOSED", "ISOLATED", "ASYNC_ISOLATED"}
)


class RuntimeProfile(_StrictModel):
    model_config = ConfigDict(frozen=True, extra="allow")

    description: str
    olap_engine: str | None = None
    enable_dsh_gateway_shell: bool = False
    kv_adapter: str | None = None
    graph_adapter: str | None = None
    scheduler_adapter: str | None = None


class IntentSurface(_StrictModel):
    v1_enabled_intents: tuple[str, ...]
    phase2_plus_intents: tuple[str, ...] = ()
    phase3_plus_intents: tuple[str, ...] = ()
    allow_silent_fallback_to_raw_sql: bool

    @model_validator(mode="after")
    def _no_silent_raw_sql(self) -> IntentSurface:
        if self.allow_silent_fallback_to_raw_sql:
            raise ValueError("绝对禁止静默降级裸 SQL（架构不变量）")
        if not self.v1_enabled_intents:
            raise ValueError("v1 意图面不得为空")
        return self


class ExtensionConfig(_StrictModel):
    model_config = ConfigDict(frozen=True, extra="allow")

    plugin_id: str
    spi_protocol: str
    wave: int = Field(ge=1, le=3)
    enabled: bool
    mount_points: tuple[str, ...]
    timeout_ms: int = Field(ge=0)
    failure_policy: str | None = None
    failure_policy_read: str | None = None
    failure_policy_write: str | None = None
    degradation_code: str

    @model_validator(mode="after")
    def _check_protocol_and_policy(self) -> ExtensionConfig:
        if self.spi_protocol not in SPI_PROTOCOLS:
            raise ValueError(f"未知 SPI Protocol: {self.spi_protocol}")
        policies = {self.failure_policy, self.failure_policy_read, self.failure_policy_write}
        policies.discard(None)
        if not policies:
            raise ValueError(f"{self.plugin_id} 未声明 failure_policy")
        unknown = policies - FAILURE_POLICIES
        if unknown:
            raise ValueError(f"{self.plugin_id} 非法 failure_policy: {sorted(unknown)}")
        if self.failure_policy_write is not None and self.failure_policy_write != "FAIL_CLOSED":
            raise ValueError(f"{self.plugin_id} 写路径必须 FAIL_CLOSED")
        return self


class LlmModels(_StrictModel):
    stage_a_slot_extraction: str
    stage_b_conditional_binding: str
    business_narrative: str


class LlmConfig(_StrictModel):
    """LLM 路由配置：只存网关与模型名，密钥永远经环境变量注入。"""

    provider: Literal["OPENAI_COMPATIBLE"]
    base_url: str
    api_key_env: str
    models: LlmModels
    structured_output_mode: Literal["JSON_SCHEMA_STRICT"]
    forbid_llm_arithmetic: Literal[True]
    forbid_cross_user_batching: Literal[True]
    timeout_ms: int = Field(gt=0)

    @model_validator(mode="after")
    def _key_never_inline(self) -> LlmConfig:
        if not self.api_key_env.isupper() or "KEY" not in self.api_key_env:
            raise ValueError("api_key_env 必须是形如 DATABOT_LLM_API_KEY 的环境变量名")
        if not self.base_url.startswith(("http://", "https://")):
            raise ValueError("base_url 必须是 HTTP(S) 网关地址")
        return self


class FeatureFlags(_StrictModel):
    schema_version: str
    runtime_profiles: dict[str, RuntimeProfile]
    intent_surface: IntentSurface
    extensions: dict[str, ExtensionConfig]
    llm: LlmConfig

    @model_validator(mode="after")
    def _check_extensions(self) -> FeatureFlags:
        if len(self.extensions) != 7:
            raise ValueError(f"必须恰有 7 个可插拔扩展，实际 {len(self.extensions)}")
        seen_protocols = {ext.spi_protocol for ext in self.extensions.values()}
        if seen_protocols != SPI_PROTOCOLS:
            missing = SPI_PROTOCOLS - seen_protocols
            raise ValueError(f"SPI Protocol 未全部覆盖: {sorted(missing)}")
        waves = {ext.wave for ext in self.extensions.values()}
        if not waves <= {1, 2, 3}:
            raise ValueError("插件波次必须在 Wave 1~3")
        return self

    def extension(self, name: str) -> ExtensionConfig:
        try:
            return self.extensions[name]
        except KeyError as exc:
            raise KeyError(f"未注册的扩展插件: {name}") from exc

    def enabled_extensions(self) -> tuple[ExtensionConfig, ...]:
        return tuple(ext for ext in self.extensions.values() if ext.enabled)

    def reset_to_core_only(self) -> FeatureFlags:
        """模拟“关闭全部 7 个扩展开关”，用于核心主干独立性验证。"""
        disabled = {
            name: ext.model_copy(update={"enabled": False}) for name, ext in self.extensions.items()
        }
        return self.model_copy(update={"extensions": disabled})


# --------------------------------------------------------------------------
# 加载入口
# --------------------------------------------------------------------------


def _resolve_path(env_var: str, default: str) -> Path:
    override = os.environ.get(env_var)
    return Path(override).expanduser() if override else repo_root() / default


@lru_cache(maxsize=1)
def guardrails() -> Guardrails:
    path = _resolve_path("DATABOT_GUARDRAILS_PATH", "config/guardrails.yaml")
    return Guardrails.model_validate(_read_yaml(path))


@lru_cache(maxsize=1)
def feature_flags() -> FeatureFlags:
    path = _resolve_path("DATABOT_FEATURE_FLAGS_PATH", "config/feature_flags.yaml")
    return FeatureFlags.model_validate(_read_yaml(path))


def active_profile_name(default: str = "local_lite") -> str:
    return os.environ.get("DATABOT_PROFILE", default)


def calendar_config() -> CalendarConfig:
    """确定性企业日历（Step 1 时间解析唯一真源）。"""
    return guardrails().calendar


def active_profile(name: str | None = None) -> RuntimeProfile:
    profile_name = name or active_profile_name()
    profiles = feature_flags().runtime_profiles
    try:
        return profiles[profile_name]
    except KeyError as exc:
        raise KeyError(f"未定义的运行时 Profile: {profile_name}，可选 {sorted(profiles)}") from exc


__all__ = [
    "Guardrails",
    "FeatureFlags",
    "CalendarConfig",
    "ExtensionConfig",
    "RuntimeProfile",
    "LaneConfig",
    "active_profile",
    "active_profile_name",
    "calendar_config",
    "feature_flags",
    "guardrails",
    "repo_root",
]
