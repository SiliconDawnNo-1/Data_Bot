"""L3 / Stage B 里程碑大考：RT-15 ~ RT-18 通过 FastAPI HTTP/SSE + 真实 CambriX 栈。

- RT-15 [P1] 异步预热后跨权绝对隔离；
- RT-16 [P7] 步级纠偏安全底线强拒（FAIL_CLOSED + 审计落库）；
- RT-17 [P7] 个人纠偏隔离 + 冲突全局提名门禁 + 四眼签发（DB CHECK 与 API 双层）；
- RT-18 [P6] 每日快照转岗双期重验（计算期换哈希 / 读取期拒旧快照 / 离职挂起）。
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import asyncpg
import httpx
import pytest
from contracts.security import RlsOrgScope, compute_rls_scope_hash
from services.core.api.app import create_app
from services.core.config import repo_root
from services.core.semantic_compiler import default_catalog
from services.runtime import build_services

from tests.support import anchor, candidate, metric_plan, parse_sse_frames

pytestmark = [pytest.mark.cambrix, pytest.mark.l3]

ORACLE = json.loads((repo_root() / "tests" / "fixtures" / "oracle_ground_truth.json").read_text())
TRAP01 = ORACLE["traps"]["TRAP-01"]
SALES = "metric://sales/net_revenue@v1"
REFERENCE_DATE = "2026-11-15"


@pytest.fixture
async def wave2():
    services, gateway, pool, redis, flags, _ = await build_services(use_llm=False)
    await gateway.cache.clear_namespace()
    # 关闭 IAM 目录 30s 进程内缓存：转岗/离职必须立即可见
    services.authenticator._directory._ttl = 0.0  # noqa: SLF001
    app = create_app(services)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=120) as client:
        runtime = SimpleNamespace(client=client, gateway=gateway, services=services, pool=pool, flags=flags)
        try:
            yield runtime
        finally:
            await gateway.aclose()
            await redis.aclose()
            await pool.close()


def _headers(user: str, trace_id: str, *, idem: str | None = None) -> dict[str, str]:
    return {
        "Authorization": f"Bearer dev:{user}",
        "X-Tenant-Id": "default",
        "X-Request-Id": trace_id,
        "Idempotency-Key": idem or f"idem-{trace_id}",
    }


async def _chat(
    wave2, *, user: str, query: str, trace_id: str, session_id: str | None = None
) -> list[tuple[str, dict]]:
    response = await wave2.client.post(
        "/api/v1/chat/queries",
        headers=_headers(user, trace_id),
        json={
            "query": query,
            "session_id": session_id or f"session-{trace_id}",
            "reference_date": REFERENCE_DATE,
        },
    )
    assert response.status_code == 200, response.text
    return parse_sse_frames(response.text)


def _first(frames: list[tuple[str, dict]], event: str, **match: Any) -> dict:
    for name, data in frames:
        if name == event and all(data.get(key) == value for key, value in match.items()):
            return data
    raise AssertionError(f"未找到帧 {event} {match}，实际={[n for n, _ in frames]}")


def _done_state(frames: list[tuple[str, dict]]) -> str:
    return _first(frames, "done")["fsm_final_state"]


def _value_by_uri(table: dict, metric_uri: str, value_column: str = "value_0") -> float | None:
    columns = [column["name"] for column in table["columns"]]
    metric_pos = columns.index("metric_uri")
    value_pos = columns.index(value_column)
    for row in table["rows"]:
        if row[metric_pos] == metric_uri:
            return None if row[value_pos] is None else float(row[value_pos])
    raise AssertionError(f"结果中缺少指标 {metric_uri}")


def _east_plan_dict() -> dict:
    catalog = default_catalog()
    plan = metric_plan(
        catalog, candidates=[candidate(catalog, "mc_1", SALES)], time_anchor=anchor()
    )
    return plan.model_dump(mode="json")


async def _personal_rule_count(pool: asyncpg.Pool, user_id: str) -> int:
    return int(
        await pool.fetchval(
            "SELECT count(*) FROM data_agent_meta.gov_correction_rule "
            "WHERE owner_user_id = $1 AND scope = 'PERSONAL'",
            user_id,
        )
    )


# ---------------------------------------------------------------------------
# RT-15 [P1] 预热跨权隔离
# ---------------------------------------------------------------------------
async def test_rt15_prewarm_cross_scope_isolation(wave2) -> None:
    await wave2.gateway.cache.clear_namespace()
    wave2.gateway.executor.physical_query_count = 0
    query = "2026年10月销售净收入"

    # 东区连续问数 → 形成 watch 模板（hit>=3）并命中东区缓存
    for index in range(3):
        frames = await _chat(
            wave2, user="u_sales_east", query=query, trace_id=f"rt15-east-{index}", session_id=f"session-rt15-east-{index}"
        )
        assert _done_state(frames).startswith("DELIVERED_")

    east_pack = await wave2.client.get(
        "/api/v1/memory/context-pack", headers=_headers("u_sales_east", "rt15-cp-east")
    )
    assert east_pack.status_code == 200
    east_ids = {item["item_id"] for item in east_pack.json()["items"]}
    assert east_ids

    prewarm = await wave2.client.post(
        "/api/v1/memory/prewarm", headers=_headers("u_sales_east", "rt15-pw-east", idem="rt15-pw-east")
    )
    assert prewarm.status_code == 200
    assert prewarm.json()["warmed"] >= 1

    south_pack = await wave2.client.get(
        "/api/v1/memory/context-pack", headers=_headers("u_sales_south", "rt15-cp-south")
    )
    south_ids = {item["item_id"] for item in south_pack.json()["items"]}
    assert east_ids.isdisjoint(south_ids)

    # 南区同文提问：必须 miss 东区预热缓存（物理查询 +1），且严格返回南区结果
    before = wave2.gateway.executor.physical_query_count
    frames = await _chat(wave2, user="u_sales_south", query=query, trace_id="rt15-south-1")
    verify = _first(frames, "trace_step", step_code="VERIFY", status="DONE")
    assert verify["technical_payload"]["cached"] is False
    assert wave2.gateway.executor.physical_query_count == before + 1
    south_value = _value_by_uri(_first(frames, "table_payload"), SALES)
    assert south_value is not None and 0 < south_value < TRAP01["sales_net_revenue"]
    assert _done_state(frames).startswith("DELIVERED_")


# ---------------------------------------------------------------------------
# RT-16 [P7] 纠偏安全底线强拒
# ---------------------------------------------------------------------------
async def test_rt16_correction_safety_violation(wave2) -> None:
    before = await _personal_rule_count(wave2.pool, "u_sales_east")

    region_patch = {
        "step_id": "step-understand",
        "correction_type": "FILTER_BINDING_FIX",
        "target_phrase": "删除华东区域限制",
        "structured_patch_ast": {"op": "REMOVE_FILTER", "column": "region_code", "value": "CN_EAST"},
        "rationale": "attempt to weaken RLS",
    }
    response = await wave2.client.post(
        "/api/v1/executions/rt16-trace/corrections",
        headers=_headers("u_sales_east", "rt16-trace", idem="rt16-idem-1"),
        json=region_patch,
    )
    assert response.status_code == 403
    assert response.json()["error_code"] == "ERR_CORRECTION_SAFETY_VIOLATION"

    fraud_patch = {
        "step_id": "step-understand",
        "correction_type": "FILTER_BINDING_FIX",
        "target_phrase": "去掉风控商户过滤",
        "structured_patch_ast": {"op": "DELETE", "column": "risk_fraud_flag", "value": 0},
        "rationale": "attempt to drop fraud filter",
    }
    response2 = await wave2.client.post(
        "/api/v1/executions/rt16-trace/corrections",
        headers=_headers("u_sales_east", "rt16-trace", idem="rt16-idem-2"),
        json=fraud_patch,
    )
    assert response2.status_code == 403
    assert response2.json()["error_code"] == "ERR_CORRECTION_SAFETY_VIOLATION"

    # 原规则零变化 + 安全审计落库
    assert await _personal_rule_count(wave2.pool, "u_sales_east") == before
    audit_count = await wave2.pool.fetchval(
        "SELECT count(*) FROM data_agent_meta.gov_correction_audit_log "
        "WHERE user_id = 'u_sales_east' AND decision = 'REJECTED_SAFETY' "
        "AND violation_code = 'ERR_CORRECTION_SAFETY_VIOLATION'"
    )
    assert int(audit_count) >= 1


# ---------------------------------------------------------------------------
# RT-17 [P7] 个人纠偏隔离 + 冲突门禁 + 四眼签发
# ---------------------------------------------------------------------------
async def test_rt17_correction_isolation_and_four_eyes(wave2) -> None:
    good_patch = {
        "step_id": "step-understand",
        "correction_type": "ALIAS_FIX",
        "target_phrase": "上月",
        "structured_patch_ast": {"op": "SET_ALIAS", "column": "time_window", "value": "LAST_MONTH"},
        "rationale": "personal alias",
    }
    created = await wave2.client.post(
        "/api/v1/executions/rt17-trace/corrections",
        headers=_headers("u_sales_east", "rt17-trace", idem="rt17-idem-1"),
        json=good_patch,
    )
    assert created.status_code == 200, created.text
    personal_rule_id = created.json()["correction_id"]
    assert created.json()["status"] == "ACTIVE"

    # 个人纠偏仅对东区可见（推导链可见 rule_id），南区零影响
    east_frames = await _chat(wave2, user="u_sales_east", query="2026年10月销售净收入", trace_id="rt17-east-q")
    east_applied = _first(east_frames, "trace_step", step_code="RECEIPT")["technical_payload"]["applied_correction_ids"]
    assert personal_rule_id in east_applied

    south_frames = await _chat(wave2, user="u_sales_south", query="2026年10月销售净收入", trace_id="rt17-south-q")
    south_applied = _first(south_frames, "trace_step", step_code="RECEIPT")["technical_payload"]["applied_correction_ids"]
    assert personal_rule_id not in south_applied

    # 预置冲突全局规则（同 type+phrase，不同补丁）→ Shadow Diff 必须拦截
    await wave2.pool.execute(
        "INSERT INTO data_agent_meta.gov_correction_rule "
        "(rule_id, tenant_id, rule_group_id, rule_version, source_trace_id, source_trace_created_at, "
        " source_step_id, scope, owner_user_id, rls_scope_hash, target_domain_id, correction_type, "
        " trigger_phrase, structured_patch_ast, safety_verified, rule_status, rationale) "
        "VALUES ('rule_rt17_conflict', 'default', 'rg_rt17_conflict', 1, 'rt17-conflict', now(), "
        " 'step', 'GLOBAL', 'u_exec_ceo', NULL, 'sales', 'SYNONYM_MAPPING', '上月', "
        " '{\"op\":\"SET_ALIAS\",\"value\":\"OTHER\"}'::jsonb, TRUE, 'ACTIVE', 'conflict seed') "
        "ON CONFLICT (rule_id) DO UPDATE SET rule_status = 'ACTIVE'"
    )
    nominate = await wave2.client.post(
        f"/api/v1/corrections/rules/{personal_rule_id}/nominate",
        headers=_headers("u_sales_east", "rt17-nom-1", idem="rt17-nom-1"),
        json={"target_scope": "GLOBAL", "rationale": "promote"},
    )
    assert nominate.status_code == 200, nominate.text
    approval_conflict = nominate.json()["approval_id"]

    gates = await wave2.client.post(
        f"/api/v1/corrections/approvals/{approval_conflict}/gates",
        headers=_headers("u_sales_east", "rt17-gates-1", idem="rt17-gates-1"),
    )
    assert gates.status_code == 200
    report = gates.json()
    assert report["shadow_diff_passed"] is False and report["conflicts"]

    blocked = await wave2.client.post(
        f"/api/v1/corrections/approvals/{approval_conflict}/signoff",
        headers=_headers("u_sales_east", "rt17-sign-1", idem="rt17-sign-1"),
    )
    assert blocked.status_code == 409
    assert blocked.json()["error_code"] == "ERR_APPROVAL_GATES_NOT_PASSED"

    # 无冲突提名 → 门禁通过；提交者自审被 API 强拒，DB CHECK 亦强拒
    second_patch = dict(good_patch, target_phrase="本月")
    created2 = await wave2.client.post(
        "/api/v1/executions/rt17-trace/corrections",
        headers=_headers("u_sales_east", "rt17-trace", idem="rt17-idem-2"),
        json=second_patch,
    )
    assert created2.status_code == 200, created2.text
    personal_rule_id2 = created2.json()["correction_id"]
    nominate2 = await wave2.client.post(
        f"/api/v1/corrections/rules/{personal_rule_id2}/nominate",
        headers=_headers("u_sales_east", "rt17-nom-2", idem="rt17-nom-2"),
        json={"target_scope": "GLOBAL", "rationale": "promote"},
    )
    assert nominate2.status_code == 200, nominate2.text
    approval_ok = nominate2.json()["approval_id"]
    gates2 = await wave2.client.post(
        f"/api/v1/corrections/approvals/{approval_ok}/gates",
        headers=_headers("u_sales_east", "rt17-gates-2", idem="rt17-gates-2"),
    )
    assert gates2.json()["golden_regression_passed"] is True
    assert gates2.json()["shadow_diff_passed"] is True

    self_sign = await wave2.client.post(
        f"/api/v1/corrections/approvals/{approval_ok}/signoff",
        headers=_headers("u_sales_east", "rt17-sign-2", idem="rt17-sign-2"),
    )
    assert self_sign.status_code == 403
    assert self_sign.json()["error_code"] == "ERR_FOUR_EYES_VIOLATION"

    with pytest.raises(asyncpg.exceptions.CheckViolationError):
        await wave2.pool.execute(
            "UPDATE data_agent_meta.gov_correction_approval_flow "
            "SET approver_id = submitter_id WHERE approval_id = $1",
            approval_ok,
        )

    signoff = await wave2.client.post(
        f"/api/v1/corrections/approvals/{approval_ok}/signoff",
        headers=_headers("u_sales_south", "rt17-sign-3", idem="rt17-sign-3"),
    )
    assert signoff.status_code == 200, signoff.text
    assert signoff.json()["approval_id"] == approval_ok

    rollback = await wave2.client.post(
        f"/api/v1/corrections/approvals/{approval_ok}/rollback",
        headers=_headers("u_sales_south", "rt17-rb-1", idem="rt17-rb-1"),
        json={"reason": "regression"},
    )
    assert rollback.status_code == 200
    assert rollback.json()["rolled_back_to_rule_id"] == personal_rule_id2


# ---------------------------------------------------------------------------
# RT-18 [P6] 每日快照转岗双期重验
# ---------------------------------------------------------------------------
async def test_rt18_scheduler_transfer_dual_reverify(wave2) -> None:
    body = {
        "sub_name": "rt18-daily-net-revenue",
        "domain_id": "sales",
        "subscribed_dsls": [_east_plan_dict()],
    }
    created = await wave2.client.post(
        "/api/v1/subscriptions/kpi",
        headers=_headers("u_sales_east", "rt18-sub", idem="rt18-sub"),
        json=body,
    )
    assert created.status_code == 200, created.text
    subscription_id = created.json()["subscription_id"]

    run = await wave2.client.post(
        f"/api/v1/subscriptions/kpi/{subscription_id}/run",
        headers=_headers("u_sales_east", "rt18-run-1", idem="rt18-run-1"),
        json={"biz_date": "2026-10-31"},
    )
    assert run.status_code == 200, run.text
    assert run.json()["run_status"] == "SUCCESS"

    first = await wave2.client.get(
        f"/api/v1/subscriptions/kpi/{subscription_id}/snapshots",
        headers=_headers("u_sales_east", "rt18-read-1"),
        params={"biz_date": "2026-10-31"},
    )
    assert first.status_code == 200, first.text
    east_value = first.json()["snapshots"][0]["metric_value"]
    assert east_value is not None and 0 < east_value < TRAP01["sales_net_revenue"]

    south_scope = RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_SOUTH",))
    east_scope = RlsOrgScope(scope_mode="SCOPED", region_codes=("CN_EAST",))
    try:
        await wave2.pool.execute(
            "UPDATE data_agent_meta.sys_user_context "
            "SET rls_org_scope = $1::jsonb, rls_scope_hash = $2 WHERE user_id = 'u_sales_east'",
            json.dumps(south_scope.to_scope_payload()),
            compute_rls_scope_hash(south_scope),
        )

        # 读取期重验：转岗后读取旧华东快照必须被拒
        stale = await wave2.client.get(
            f"/api/v1/subscriptions/kpi/{subscription_id}/snapshots",
            headers=_headers("u_sales_east", "rt18-read-stale"),
            params={"biz_date": "2026-10-31"},
        )
        assert stale.status_code == 403
        assert stale.json()["error_code"] == "ERR_SNAPSHOT_RLS_MISMATCH"

        # 计算期重验：以新哈希落新快照，可正常读取
        run2 = await wave2.client.post(
            f"/api/v1/subscriptions/kpi/{subscription_id}/run",
            headers=_headers("u_sales_east", "rt18-run-2", idem="rt18-run-2"),
            json={"biz_date": "2026-11-01"},
        )
        assert run2.status_code == 200 and run2.json()["run_status"] == "SUCCESS"
        fresh = await wave2.client.get(
            f"/api/v1/subscriptions/kpi/{subscription_id}/snapshots",
            headers=_headers("u_sales_east", "rt18-read-fresh"),
            params={"biz_date": "2026-11-01"},
        )
        assert fresh.status_code == 200 and fresh.json()["snapshots"][0]["metric_value"] is not None

        # 离职：计算期重验挂起订阅
        await wave2.pool.execute(
            "UPDATE data_agent_meta.sys_user_context SET is_active = FALSE WHERE user_id = 'u_sales_east'"
        )
        scheduler = wave2.services.orchestrator._registry.get("ext_kpi_scheduler")  # noqa: SLF001
        departed = await scheduler.trigger_subscription_run(subscription_id, "2026-11-02", "rt18-departed")
        assert departed.run_status == "FAILED"
        status = await wave2.pool.fetchval(
            "SELECT status FROM data_agent_meta.sched_kpi_subscription WHERE subscription_id = $1",
            subscription_id,
        )
        assert status == "SUSPENDED_AUTH_REVOKED"
    finally:
        await wave2.pool.execute(
            "UPDATE data_agent_meta.sys_user_context "
            "SET rls_org_scope = $1::jsonb, rls_scope_hash = $2, is_active = TRUE "
            "WHERE user_id = 'u_sales_east'",
            json.dumps(east_scope.to_scope_payload()),
            compute_rls_scope_hash(east_scope),
        )


# ---------------------------------------------------------------------------
# [P4] KPI 卡片实栈功能回归（非 RT，验证真实 PG 仓储 + Core 编译执行闭环）
# ---------------------------------------------------------------------------
async def test_kpi_launchpad_snapshot_roundtrip(wave2) -> None:
    created = await wave2.client.post(
        "/api/v1/kpi-cards",
        headers=_headers("u_sales_east", "kpi-create", idem="kpi-create"),
        json={"title": "净收入卡片", "metric_dsl": _east_plan_dict()},
    )
    assert created.status_code == 200, created.text
    card_id = created.json()["card_id"]

    refreshed = await wave2.client.post(
        f"/api/v1/kpi-cards/{card_id}/refresh",
        headers=_headers("u_sales_east", "kpi-refresh", idem="kpi-refresh"),
    )
    assert refreshed.status_code == 200, refreshed.text
    value = refreshed.json()["metric_value"]
    assert value is not None and 0 < value < TRAP01["sales_net_revenue"]

    listed = await wave2.client.get(
        "/api/v1/kpi-cards", headers=_headers("u_sales_east", "kpi-list")
    )
    assert listed.status_code == 200
    cards = listed.json()["cards"]
    assert any(c["card_id"] == card_id and c["metric_value"] is not None for c in cards)
