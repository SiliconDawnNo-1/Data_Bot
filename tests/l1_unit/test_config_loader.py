"""配置真源加载与架构不变量单测（无 DB / 无 LLM）。"""

from __future__ import annotations

import copy

import pytest
import yaml
from pydantic import ValidationError
from services.core import config as cfg


def test_guardrails_loads_and_exposes_lanes() -> None:
    g = cfg.guardrails()
    assert g.schema_version == "3.0"
    assert g.l1.global_sla_timeout_ms == 15_000
    assert g.l3.sync_execution_forbidden is True
    assert g.degradation_code("LLM_PROVIDER_503_OR_TIMEOUT") == "LLM_DEGRADED_PRECOMPUTED_ONLY"


def test_safe_result_key_has_seven_components() -> None:
    keys = cfg.guardrails().security_keys
    assert len(keys.safe_result_key_components) == 7
    assert "rls_scope_hash" in keys.safe_result_key_components
    assert keys.inheritance_keys == frozenset({"user_id", "rls_scope_hash"})


def test_privacy_k_levels_and_four_gates() -> None:
    g = cfg.guardrails()
    assert g.privacy_and_authz.default_min_k_anonymity == 5
    assert g.privacy_and_authz.high_sensitivity_min_k_anonymity == 10
    assert g.materialization_pruning.mandatory_gates == (
        "spec_hash_eq",
        "additivity_compatible",
        "watermark_ok",
        "dqc_status_eq_PASSED",
    )


def test_guardrails_reject_unknown_top_level_section(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = yaml.safe_load((cfg.repo_root() / "config" / "guardrails.yaml").read_text(encoding="utf-8"))
    mutated = copy.deepcopy(raw)
    mutated["not_a_real_section"] = {"x": 1}
    with pytest.raises(ValidationError):
        cfg.Guardrails.model_validate(mutated)


def test_guardrails_reject_gate4_backtrack(monkeypatch: pytest.MonkeyPatch) -> None:
    raw = yaml.safe_load((cfg.repo_root() / "config" / "guardrails.yaml").read_text(encoding="utf-8"))
    mutated = copy.deepcopy(raw)
    mutated["loop_and_budget_caps"]["max_gate4_backtrack"] = 1
    with pytest.raises(ValidationError):
        cfg.Guardrails.model_validate(mutated)


def test_feature_flags_cover_seven_extensions() -> None:
    flags = cfg.feature_flags()
    assert len(flags.extensions) == 7
    assert {e.spi_protocol for e in flags.extensions.values()} == cfg.SPI_PROTOCOLS
    assert flags.extension("ext_viz_trace").enabled is True
    assert flags.intent_surface.allow_silent_fallback_to_raw_sql is False


def test_reset_to_core_only_disables_every_extension() -> None:
    core_only = cfg.feature_flags().reset_to_core_only()
    assert core_only.enabled_extensions() == ()
    assert len(core_only.extensions) == 7


def test_extension_rejects_unknown_protocol_and_write_policy() -> None:
    base = cfg.feature_flags().extension("ext_correction_gov").model_dump()
    bad_protocol = {**base, "spi_protocol": "TotallyNotAProtocol"}
    with pytest.raises(ValidationError):
        cfg.ExtensionConfig.model_validate(bad_protocol)
    bad_write = {**base, "failure_policy_write": "FAIL_OPEN"}
    with pytest.raises(ValidationError):
        cfg.ExtensionConfig.model_validate(bad_write)


def test_local_profile_is_doris_first() -> None:
    profile = cfg.active_profile("local_lite")
    assert profile.olap_engine == "doris_fe_be_single"
    assert profile.enable_dsh_gateway_shell is False


def test_every_profile_declares_olap_engine() -> None:
    for name, profile in cfg.feature_flags().runtime_profiles.items():
        if profile.enable_dsh_gateway_shell:  # 纯接入壳 Profile，不承载 OLAP 引擎
            continue
        assert profile.olap_engine, f"Profile {name} 未声明 olap_engine"
        assert "clickhouse" not in (profile.olap_engine or "").lower()


def test_llm_routing_is_pinned_and_key_only_via_env() -> None:
    llm = cfg.feature_flags().llm
    assert llm.provider == "OPENAI_COMPATIBLE"
    assert llm.structured_output_mode == "JSON_SCHEMA_STRICT"
    assert llm.forbid_llm_arithmetic is True
    assert {llm.models.stage_a_slot_extraction,
            llm.models.stage_b_conditional_binding,
            llm.models.business_narrative} == {"deepseek-v4.1-flash"}
    assert llm.api_key_env == "DATABOT_LLM_API_KEY"
