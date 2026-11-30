"""四级 CBO 车道判定（L0 / L1 / L2 / L3）+ MySQL OLTP 点查红线（纯函数）。

阈值 100% 来自 ``config/guardrails.yaml``（SSOT）；本模块不定义任何常量。
- Doris：行/字节/时延超 L1 上限 → L2；超 L3 触发线 → **同步拦截**并返回缩窗引导卡片；
- MySQL：只允许主键/RawKey 点查，分析型 GroupBy / 大 join / 超扫描行数一律硬拒绝；
- 估算未知（``UNKNOWN``）时按 L1 标准车道执行（保守但可用），绝不因缺统计误杀。
"""

from __future__ import annotations

from typing import Any

from services.core.config import Guardrails, guardrails

from .models import EngineKind, LaneDecision, QueryEstimate


def classify_lane(
    estimate: QueryEstimate | None,
    *,
    engine: EngineKind,
    is_analytics_groupby: bool = False,
    is_point_lookup: bool = True,
    is_large_join: bool = False,
    config: Guardrails | None = None,
) -> LaneDecision:
    cfg = config or guardrails()
    est = estimate or QueryEstimate()

    if engine == "mysql":
        return _classify_mysql(cfg, est, is_analytics_groupby=is_analytics_groupby,
                               is_point_lookup=is_point_lookup, is_large_join=is_large_join)
    return _classify_olap(cfg, est)


def _classify_mysql(
    cfg: Guardrails,
    est: QueryEstimate,
    *,
    is_analytics_groupby: bool,
    is_point_lookup: bool,
    is_large_join: bool,
) -> LaneDecision:
    redline: dict[str, Any] = cfg.engine_redlines.get("mysql", {})
    max_scan_rows = redline.get("max_scan_rows")
    forbid_groupby = redline.get("forbid_analytics_groupby", True)
    forbid_large_join = redline.get("forbid_multi_table_large_join", True)

    if forbid_groupby and is_analytics_groupby:
        return LaneDecision(
            lane="L0_CACHE_KV",
            intercepted=True,
            reason="MySQL OLTP 禁止分析型 GroupBy",
            guard_codes=("ERR_OLTP_ANALYTICS_FORBIDDEN",),
            estimate=est,
        )
    if forbid_large_join and is_large_join:
        return LaneDecision(
            lane="L0_CACHE_KV",
            intercepted=True,
            reason="MySQL OLTP 禁止多表大 join",
            guard_codes=("ERR_OLTP_LARGE_JOIN_FORBIDDEN",),
            estimate=est,
        )
    if max_scan_rows is not None and est.scan_rows is not None and est.scan_rows > max_scan_rows:
        return LaneDecision(
            lane="L0_CACHE_KV",
            intercepted=True,
            reason=f"MySQL 点查扫描行数 {est.scan_rows} 超过上限 {max_scan_rows}",
            guard_codes=("ERR_OLTP_SCAN_LIMIT_EXCEEDED",),
            estimate=est,
        )
    if not is_point_lookup:
        return LaneDecision(
            lane="L0_CACHE_KV",
            intercepted=True,
            reason="MySQL 仅允许主键/RowKey 精确点查",
            guard_codes=("ERR_OLTP_NON_POINT_LOOKUP",),
            estimate=est,
        )
    return LaneDecision(lane="L0_CACHE_KV", reason="OLTP 主键点查", estimate=est)


def _classify_olap(cfg: Guardrails, est: QueryEstimate) -> LaneDecision:
    l1 = cfg.l1
    l3 = cfg.l3

    l3_rows = getattr(l3, "trigger_scan_rows_gt", None)
    l3_bytes = getattr(l3, "trigger_scan_bytes_gb_gt", None)
    l3_latency = getattr(l3, "trigger_est_latency_sec_gt", None)

    triggers: list[str] = []
    if l3_rows is not None and est.scan_rows is not None and est.scan_rows > l3_rows:
        triggers.append(f"scan_rows>{l3_rows}")
    if l3_bytes is not None and est.scan_bytes_gb is not None and est.scan_bytes_gb > l3_bytes:
        triggers.append(f"scan_bytes_gb>{l3_bytes}")
    if l3_latency is not None and est.est_latency_sec is not None and est.est_latency_sec > l3_latency:
        triggers.append(f"est_latency_sec>{l3_latency}")

    if triggers:
        offer = {
            "offered_lane": "L3_ASYNC_BATCH",
            "action": "L3_ASYNC_OFFER",
            "message": "查询规模超同步阈值，已转异步批处理引导",
            "triggers": triggers,
            "estimated_scan_rows": est.scan_rows,
            "estimated_scan_bytes_gb": est.scan_bytes_gb,
            "narrowing_guidance": [
                "缩小时间窗口（例如按周/单月）",
                "增加销售大区或行业过滤条件",
                "降低下钻维度数量",
            ],
        }
        return LaneDecision(
            lane="L3_ASYNC_BATCH",
            intercepted=True,
            reason="超 L3 同步执行阈值：" + ", ".join(triggers),
            guard_codes=("L3_ASYNC_OFFERED",),
            offer_card=offer,
            estimate=est,
        )

    heavy: list[str] = []
    if l1.max_scan_rows is not None and est.scan_rows is not None and est.scan_rows > l1.max_scan_rows:
        heavy.append(f"scan_rows>{l1.max_scan_rows}")
    if l1.max_scan_bytes_gb is not None and est.scan_bytes_gb is not None and est.scan_bytes_gb > l1.max_scan_bytes_gb:
        heavy.append(f"scan_bytes_gb>{l1.max_scan_bytes_gb}")
    if l1.estimated_latency_max_sec is not None and est.est_latency_sec is not None and est.est_latency_sec > l1.estimated_latency_max_sec:
        heavy.append(f"est_latency_sec>{l1.estimated_latency_max_sec}")

    if heavy:
        return LaneDecision(
            lane="L2_HEAVY_FEDERATED",
            reason="超 L1 快速车道：" + ", ".join(heavy),
            estimate=est,
        )

    if est.source == "UNKNOWN":
        return LaneDecision(lane="L1_FAST_OLAP", reason="缺少统计估算，按 L1 标准车道执行", estimate=est)
    return LaneDecision(lane="L1_FAST_OLAP", reason="L1 快速 OLAP 车道", estimate=est)


__all__ = ["classify_lane"]
