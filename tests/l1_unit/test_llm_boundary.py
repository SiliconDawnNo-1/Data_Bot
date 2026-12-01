"""LLM 槽位边界契约：密钥、网关会话头、JSON Schema 枚举与确定性合并。

这里用 httpx.MockTransport 验证客户端真实发出的请求，不依赖外网或真实密钥。
"""

from __future__ import annotations

import json

import httpx
import pytest
from services.core.intent_engine import OpenAiCompatibleSlotLlm
from services.core.intent_engine.llm_client import _slot_json_schema
from services.core.intent_engine.ontology_index import default_index
from services.core.intent_engine.step2 import llm_first_extract

_SLOTS = {
    "primary_intent": "METRIC_QUERY",
    "domain_intent": "SINGLE_DOMAIN",
    "explicit_domain_hint": None,
    "raw_metric_mentions": [],
    "raw_dimension_mentions": [],
    "raw_segment_mentions": [],
    "raw_filter_mentions": [],
    "raw_having_mentions": [],
    "raw_weight_adjustments": [],
}


class _FakeLlm:
    def __init__(self, payload: dict) -> None:
        self.payload = payload
        self.calls = 0

    async def extract_slots(self, query: str, *, hints: dict):
        self.calls += 1
        return self.payload


def _transport(payload: dict, seen: dict[str, str | None]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["session"] = request.headers.get("x-opencode-session")
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]},
        )

    return httpx.MockTransport(handler)


@pytest.mark.asyncio
async def test_client_sends_session_header_and_explicit_key() -> None:
    seen: dict[str, str | None] = {}
    client = OpenAiCompatibleSlotLlm(
        api_key="test-key",
        base_url="https://example.test/v1",
        model="test-model",
        timeout_ms=1000,
        transport=_transport(_SLOTS, seen),
        session_id="sess-1",
    )
    result = await client.extract_slots("2026年10月销售净收入", hints={})
    assert result == _SLOTS
    assert seen["session"] == "sess-1"
    assert seen["auth"] == "Bearer test-key"


@pytest.mark.asyncio
async def test_client_reads_key_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABOT_LLM_API_KEY", "env-key")
    seen: dict[str, str | None] = {}
    client = OpenAiCompatibleSlotLlm(
        base_url="https://example.test/v1",
        model="test-model",
        timeout_ms=1000,
        transport=_transport(_SLOTS, seen),
        session_id="sess-env",
    )
    await client.extract_slots("2026年10月销售净收入", hints={})
    assert seen["auth"] == "Bearer env-key"


@pytest.mark.asyncio
async def test_client_without_key_makes_no_request() -> None:
    seen: dict[str, str | None] = {}
    client = OpenAiCompatibleSlotLlm(
        api_key="",
        base_url="https://example.test/v1",
        model="test-model",
        timeout_ms=1000,
        transport=_transport(_SLOTS, seen),
        session_id="sess-none",
    )
    assert await client.extract_slots("2026年10月销售净收入", hints={}) is None
    assert seen == {}


def test_slot_schema_constrains_enum_slots() -> None:
    schema = _slot_json_schema()
    domain = schema["properties"]["domain_intent"]
    assert domain.get("enum") == [
        "SINGLE_DOMAIN",
        "COMPANY_WIDE",
        "MULTI_DOMAIN_COMPARE",
        "EXPLICIT_DOMAIN",
    ]
    explicit = schema["properties"]["explicit_domain_hint"]
    assert explicit.get("anyOf") is not None
    assert "sales" in explicit["anyOf"][0]["enum"]


@pytest.mark.asyncio
async def test_llm_union_merge_keeps_rule_detected_metric() -> None:
    slots = await llm_first_extract(
        "2026年10月销售净收入",
        index=default_index(),
        llm=_FakeLlm(_SLOTS),
    )
    assert "净收入" in slots.raw_metric_mentions


@pytest.mark.asyncio
async def test_llm_cannot_guess_domain_or_invent_filter() -> None:
    payload = dict(
        _SLOTS,
        explicit_domain_hint="finance",
        raw_filter_mentions=[
            {"field_hint": "region_code", "operator": "EQ", "raw_value": "CN_EAST"}
        ],
    )
    slots = await llm_first_extract(
        "2026年10月净收入是多少",
        index=default_index(),
        llm=_FakeLlm(payload),
    )
    assert slots.domain_intent == "SINGLE_DOMAIN"
    assert slots.explicit_domain_hint is None
    assert slots.raw_filter_mentions == ()


@pytest.mark.asyncio
async def test_llm_cannot_invent_time_or_unknown_filter_fields() -> None:
    time_payload = dict(
        _SLOTS,
        raw_filter_mentions=[
            {"field_hint": "stat_month", "operator": "EQ", "raw_value": "2026年11月"}
        ],
    )
    slots = await llm_first_extract(
        "2026年11月财务净收入",
        index=default_index(),
        llm=_FakeLlm(time_payload),
    )
    assert slots.raw_filter_mentions == ()

    guess_payload = dict(
        _SLOTS,
        raw_filter_mentions=[{"field_hint": "财务", "operator": "EQ", "raw_value": "财务"}],
    )
    slots = await llm_first_extract(
        "财务净收入",
        index=default_index(),
        llm=_FakeLlm(guess_payload),
    )
    assert slots.raw_filter_mentions == ()


@pytest.mark.asyncio
async def test_llm_cannot_invent_segment_or_dimension_terms() -> None:
    payload = dict(
        _SLOTS,
        raw_segment_mentions=["财务口径"],
        raw_dimension_mentions=["财务口径"],
        raw_metric_mentions=["非认证指标"],
    )
    slots = await llm_first_extract(
        "2026年11月财务口径净收入",
        index=default_index(),
        llm=_FakeLlm(payload),
    )
    assert slots.raw_segment_mentions == ()
    assert slots.raw_dimension_mentions == ()
    assert "非认证指标" not in slots.raw_metric_mentions


@pytest.mark.asyncio
async def test_llm_grounded_ontology_filter_is_kept() -> None:
    payload = dict(
        _SLOTS,
        raw_filter_mentions=[
            {"field_hint": "region_code", "operator": "EQ", "raw_value": "华东"}
        ],
    )
    slots = await llm_first_extract(
        "华东销售净收入",
        index=default_index(),
        llm=_FakeLlm(payload),
    )
    assert any(item.field_hint == "region_code" for item in slots.raw_filter_mentions)


@pytest.mark.asyncio
async def test_invalid_llm_payload_falls_back_to_rule_slots() -> None:
    invalid = dict(_SLOTS, domain_intent="sales")
    slots = await llm_first_extract(
        "2026年10月销售净收入",
        index=default_index(),
        llm=_FakeLlm(invalid),
    )
    assert slots.domain_intent == "EXPLICIT_DOMAIN"
    assert slots.explicit_domain_hint == "sales"
    assert "净收入" in slots.raw_metric_mentions
