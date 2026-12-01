"""可验证数据凭证（Verifiable Data Receipt）与结果指纹。

分级严格对齐 ``ADR-0003`` 与 ``config/guardrails.yaml``：

- ``CERTIFIED``          —— Gate 4 统计基线健康且全指标分区就绪；
- ``EXPLORATORY``        —— 冷启动（历史 < 30 点）或 Gate 4 检出漂移，可交付但标注探索态；
- ``PARTIAL_NOT_READY``  —— 至少一个指标 ``DATA_NOT_READY``（未锁账/水位未就绪）。

铁律：任何降级都必须落入 ``degradations``（零静默降级，见 guardrails §10）。
"""

from __future__ import annotations

import base64
import hashlib
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from contracts.security import canonical_json_ordered

CertificationLevel = Literal["CERTIFIED", "EXPLORATORY", "PARTIAL_NOT_READY"]
ReceiptStatus = Literal["DELIVERED", "TIMEOUT", "CANCELLED", "L3_ASYNC_OFFERED"]
ReceiptLane = Literal["L0_CACHE_KV", "L1_FAST_OLAP", "L2_HEAVY_FEDERATED", "L3_ASYNC_BATCH"]


class _Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class PerMetricWatermarkInfo(_Model):
    metric_uri: str
    watermark: str
    dqc_status: Literal["PASSED", "FAILED", "PENDING"] = "PENDING"


class Gate4Summary(_Model):
    """Gate 4 分层统计基线体检摘要（``MAX_BACKTRACK=0``：只降级不回溯重查）。"""

    passed: bool
    certification: Literal["CERTIFIED", "EXPLORATORY"]
    checked_metrics: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()

    @property
    def exploratory(self) -> bool:
        return self.certification == "EXPLORATORY"


class VerifiableDataReceipt(_Model):
    schema_version: Literal["1.0"] = "1.0"
    receipt_id: str
    trace_id: str
    tenant_id: str
    user_id: str
    status: ReceiptStatus
    certification_level: CertificationLevel
    lane: ReceiptLane
    cached: bool = False
    spec_hash: str
    result_hash: str
    per_metric_watermarks: tuple[PerMetricWatermarkInfo, ...] = ()
    applied_rls_summary: str
    applied_correction_ids: tuple[str, ...] = ()
    degradations: tuple[str, ...] = ()
    engine_id: str
    engine_query_id: str | None = None
    latency_ms: int = Field(ge=0)
    kill_ack_ms: int | None = Field(default=None, ge=0)
    row_count: int = Field(ge=0)
    safe_result_key: str
    gate4: Gate4Summary | None = None
    l3_offer: dict[str, Any] | None = None

    def with_degradation(self, *codes: str) -> VerifiableDataReceipt:
        merged = tuple(dict.fromkeys((*self.degradations, *codes)))
        return self.model_copy(update={"degradations": merged})


def to_jsonable(value: Any) -> Any:
    """把 DB 驱动标量转换为确定性 JSON 可编码形式（Decimal→float, 时间→ISO）。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, bytes):
        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (list, tuple)):
        return [to_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {key: to_jsonable(item) for key, item in value.items()}
    return value


def result_fingerprint(rows: Any) -> str:
    """结果集确定性指纹：与缓存键、凭证、审计日志共用同一实现（DRY）。

    保序：行内列顺序与行顺序都必须参与指纹，防止列交换/结果篡改仍命中同一凭证。
    """
    return hashlib.sha256(canonical_json_ordered(to_jsonable(rows)).encode("utf-8")).hexdigest()


def derive_certification(
    *,
    has_not_ready_metrics: bool,
    gate4: Gate4Summary | None,
    status: ReceiptStatus,
) -> CertificationLevel:
    """认证等级的唯一判定入口。"""
    if status != "DELIVERED":
        return "EXPLORATORY"
    if has_not_ready_metrics:
        return "PARTIAL_NOT_READY"
    if gate4 is not None and gate4.exploratory:
        return "EXPLORATORY"
    return "CERTIFIED"


def make_receipt_id(*, trace_id: str, safe_result_key: str, result_hash: str) -> str:
    payload = f"{trace_id}\x1f{safe_result_key}\x1f{result_hash}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


__all__ = [
    "CertificationLevel",
    "Gate4Summary",
    "PerMetricWatermarkInfo",
    "ReceiptLane",
    "ReceiptStatus",
    "VerifiableDataReceipt",
    "derive_certification",
    "make_receipt_id",
    "result_fingerprint",
    "to_jsonable",
]
