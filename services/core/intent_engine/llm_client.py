"""Stage A 槽位抽取的 LLM 适配器（OpenAI 兼容网关 + 严格 JSON Schema + 录制回放）。

纪律（feature_flags.yaml → llm）：
- 密钥只从环境变量读取，绝不落盘/打印；
- 严禁 LLM 口算任何统计数值；
- 无 API Key / 回放模式下 100% 走确定性规则，CI 完全可重放。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Protocol

import httpx

from services.core.config import feature_flags


class SlotLlm(Protocol):
    async def extract_slots(self, query: str, *, hints: dict[str, Any]) -> dict[str, Any] | None: ...


class OpenAiCompatibleSlotLlm:
    def __init__(
        self,
        *,
        fixture_dir: str | os.PathLike[str] | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_ms: int | None = None,
    ) -> None:
        llm = feature_flags().llm
        self.fixture_dir = Path(fixture_dir) if fixture_dir else None
        self.api_key = api_key if api_key is not None else os.environ.get(llm.api_key_env, "")
        self.base_url = (base_url or llm.base_url).rstrip("/")
        self.model = model or llm.models.stage_a_slot_extraction
        self.timeout_ms = timeout_ms or llm.timeout_ms
        self._schema = _slot_json_schema()

    async def extract_slots(self, query: str, *, hints: dict[str, Any]) -> dict[str, Any] | None:
        if self.fixture_dir is not None:
            return self._read_fixture(query)
        if not self.api_key:
            return None
        payload = {
            "model": self.model,
            "temperature": 0,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "你是数据问数意图抽取器。只输出符合给定 JSON Schema 的槽位对象；"
                        "禁止编造指标、枚举或任何统计数值；日期只做自然语言保留，由下游确定性代码解析。"
                    ),
                },
                {"role": "user", "content": json.dumps({"query": query, "hints": hints}, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_schema", "json_schema": {"name": "intent_slots", "strict": True, "schema": self._schema}},
        }
        async with httpx.AsyncClient(timeout=self.timeout_ms / 1000.0, trust_env=False) as client:
            response = await client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json=payload,
            )
            if response.status_code >= 500:
                return None
            response.raise_for_status()
            body = response.json()
        content = body["choices"][0]["message"]["content"]
        return json.loads(content)

    def _read_fixture(self, query: str) -> dict[str, Any] | None:
        assert self.fixture_dir is not None
        digest = hashlib.sha256(query.encode("utf-8")).hexdigest()
        path = self.fixture_dir / f"{digest}.json"
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))


def _slot_json_schema() -> dict[str, Any]:
    """Stage A 严格输出契约（只允许槽位，不允许 SQL/数值）。"""
    string_array = {"type": "array", "items": {"type": "string"}}
    return {
        "type": "object",
        "additionalProperties": False,
        "required": [
            "primary_intent",
            "domain_intent",
            "raw_metric_mentions",
            "raw_dimension_mentions",
            "raw_segment_mentions",
            "raw_filter_mentions",
            "raw_having_mentions",
            "raw_weight_adjustments",
        ],
        "properties": {
            "primary_intent": {"type": "string"},
            "domain_intent": {"type": "string"},
            "explicit_domain_hint": {"type": ["string", "null"]},
            "raw_metric_mentions": string_array,
            "raw_dimension_mentions": string_array,
            "raw_segment_mentions": string_array,
            "raw_filter_mentions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["field_hint", "operator", "raw_value"],
                    "properties": {
                        "field_hint": {"type": "string"},
                        "operator": {"type": "string"},
                        "raw_value": {"type": ["string", "number", "boolean", "null"]},
                    },
                },
            },
            "raw_having_mentions": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["metric_hint", "operator", "raw_threshold_phrase", "is_defined_numeric_literal", "numeric_literal"],
                    "properties": {
                        "metric_hint": {"type": "string"},
                        "operator": {"type": "string"},
                        "raw_threshold_phrase": {"type": "string"},
                        "is_defined_numeric_literal": {"type": "boolean"},
                        "numeric_literal": {"type": ["number", "null"]},
                    },
                },
            },
            "raw_weight_adjustments": {
                "type": "array",
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["target_submetric_phrase", "target_value"],
                    "properties": {
                        "target_submetric_phrase": {"type": "string"},
                        "target_value": {"type": "number"},
                    },
                },
            },
        },
    }


__all__ = ["OpenAiCompatibleSlotLlm", "SlotLlm"]
