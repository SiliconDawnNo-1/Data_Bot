"""L3 / Stage C 里程碑大考：[P2] 认证技能经 FastAPI HTTP/SSE 端到端接管与回落。

- 命中认证技能（≥ 0.75）→ ``skill_slot_card`` 帧 + FSM ``CLARIFYING``；
- 普通查数 / 可回答的“下降了多少”/ 受保护澄清（阈值、跨域）/ 高管泛问绝不被技能劫持；
- 技能会话：认证指标可编译执行；未认证指标技能显式 503，绝不假装 READY；
- 真实 Core 引擎执行剧本子查询（Doris 实机），并验证选中指标生效；
- 关闭 P2 开关时诊断类问题平滑回落核心主干（FAIL_OPEN 零阻断）。
"""

from __future__ import annotations

from datetime import date

import httpx
import pytest
from services.core.api.app import create_app
from services.core.query_engine import CoreQueryEngine
from services.core.sandbox import SandboxRunner
from services.core.semantic_compiler import SemanticCompiler, default_catalog
from services.extensions.ext_guided_skills import GuidedSkillsService, PlaybookExecutor
from services.runtime import build_services

from tests.support import parse_sse_frames, scoped_user

pytestmark = [pytest.mark.cambrix, pytest.mark.l3]

REFERENCE_DATE = "2026-11-15"
REVENUE_SKILL = "skill://sales/revenue_drop_diagnosis@v1"
MARGIN_SKILL = "skill://finance/margin_bridge_review@v1"
PAYMENT = "metric://sales/payment_collected@v1"


def _headers(user: str, trace_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer dev:{user}",
        "X-Tenant-Id": "default",
        "X-Request-Id": trace_id,
        "Idempotency-Key": f"idem-{trace_id}",
    }


async def _runtime(flags=None):
    services, gateway, pool, redis, resolved_flags, _ = await build_services(
        use_llm=False, flags=flags
    )
    await gateway.cache.clear_namespace()
    app = create_app(services)
    transport = httpx.ASGITransport(app=app)
    client = httpx.AsyncClient(transport=transport, base_url="http://test", timeout=120)
    return client, gateway, pool, redis, resolved_flags


async def _close(client, gateway, pool, redis) -> None:
    await client.aclose()
    await gateway.aclose()
    await redis.aclose()
    await pool.close()


async def _chat(client, *, user: str, query: str, trace_id: str) -> list[tuple[str, dict]]:
    response = await client.post(
        "/api/v1/chat/queries",
        headers=_headers(user, trace_id),
        json={"query": query, "session_id": f"session-{trace_id}", "reference_date": REFERENCE_DATE},
    )
    assert response.status_code == 200, response.text
    return parse_sse_frames(response.text)


async def test_diagnostic_question_routes_to_skill_slot_card() -> None:
    client, gateway, pool, redis, flags = await _runtime()
    assert flags.extension("ext_guided_skills").enabled is True
    try:
        frames = await _chat(
            client, user="u_sales_east", query="华东最近营收怎么掉了？", trace_id="rt-w3-skill-01"
        )
        names = [name for name, _ in frames]
        assert "skill_slot_card" in names
        card = next(data for name, data in frames if name == "skill_slot_card")
        assert card["skill_uri"] == REVENUE_SKILL
        assert card["suggested_defaults"]["target_metric"] == "metric://sales/net_revenue@v1"
        assert "table_payload" not in names
        done = next(data for name, data in frames if name == "done")
        assert done["fsm_final_state"] == "CLARIFYING"
    finally:
        await _close(client, gateway, pool, redis)


async def test_answerable_or_protected_questions_are_not_hijacked() -> None:
    client, gateway, pool, redis, _ = await _runtime()
    try:
        # AUTO_LOCKED 的可回答问题必须直接出数，哪怕含“下降了多少”线索词
        answerable = await _chat(
            client,
            user="u_sales_east",
            query="2026年10月华东净收入下降了多少",
            trace_id="rt-w3-skill-02a",
        )
        names = [name for name, _ in answerable]
        assert "skill_slot_card" not in names
        assert "table_payload" in names and "data_receipt" in names

        # RT-09 未定义阈值澄清绝不能被技能接管
        protected = await _chat(
            client,
            user="u_sales_east",
            query="净收入为什么跌破及格线",
            trace_id="rt-w3-skill-02b",
        )
        names = [name for name, _ in protected]
        assert "skill_slot_card" not in names
        assert "clarification_card" in names

        # 高管全域账号的泛问没有明确域线索：先澄清口径，不让 YAML 顺序默认到 sales
        exec_frames = await _chat(
            client,
            user="u_exec_ceo",
            query="收入异常，帮我看下哪个部门",
            trace_id="rt-w3-skill-02c",
        )
        assert "skill_slot_card" not in [name for name, _ in exec_frames]

        # 未认证/不可执行的技能绝不弹卡进入死胡同
        margin_frames = await _chat(
            client,
            user="u_fin_analyst",
            query="毛利率为什么下降了？",
            trace_id="rt-w3-skill-02d",
        )
        assert "skill_slot_card" not in [name for name, _ in margin_frames]

        # 多域对比：绝不能被静默收窄到单域技能
        multi_frames = await _chat(
            client,
            user="u_sales_east",
            query="三部门收入为什么下降",
            trace_id="rt-w3-skill-02e",
        )
        assert "skill_slot_card" not in [name for name, _ in multi_frames]

        # 显式他域提示：技能域与 hint 不一致时不接管
        hint_mismatch = await _chat(
            client,
            user="u_exec_ceo",
            query="财务的收入为什么下降",
            trace_id="rt-w3-skill-02f",
        )
        assert "skill_slot_card" not in [name for name, _ in hint_mismatch]

        # “哪个部门”式跨部门追问：先澄清，不收窄到 sales 技能
        cross_dept = await _chat(
            client,
            user="u_sales_east",
            query="收入异常，帮我看下哪个部门",
            trace_id="rt-w3-skill-02g",
        )
        cross_names = [name for name, _ in cross_dept]
        assert "skill_slot_card" not in cross_names
        assert "clarification_card" in cross_names

        # 同义跨部门问法（各/每/全部/事业部/团队）同样不得被收窄
        for offset, variant in enumerate(
            (
                "各个部门收入为什么下降",
                "每个部门收入为什么下降",
                "全部部门收入为什么下降",
                "哪个事业部收入异常",
                "各团队收入为什么下降",
                "所有的部门收入为什么下降",
                "每个业务部门收入为什么下降",
                "各业务部门收入为什么下降",
                "各个业务部门收入为什么下降",
                "分部门收入为什么下降",
                "按部门收入为什么下降",
                "部门维度收入为什么下降",
                "分团队收入为什么下降",
                "部门层面收入为什么下降",
            )
        ):
            frames = await _chat(
                client,
                user="u_sales_east",
                query=variant,
                trace_id=f"rt-w3-skill-02h-{offset}",
            )
            assert "skill_slot_card" not in [name for name, _ in frames], variant
    finally:
        await _close(client, gateway, pool, redis)


async def test_plain_metric_query_still_goes_through_core() -> None:
    client, gateway, pool, redis, _ = await _runtime()
    try:
        frames = await _chat(
            client,
            user="u_sales_east",
            query="2026年10月各销售大区的净收入",
            trace_id="rt-w3-skill-03",
        )
        names = [name for name, _ in frames]
        assert "skill_slot_card" not in names
        assert "table_payload" in names and "data_receipt" in names
    finally:
        await _close(client, gateway, pool, redis)


async def test_certified_skill_session_fills_slots_then_compiles() -> None:
    client, gateway, pool, redis, _ = await _runtime()
    try:
        listing = await client.get(
            "/api/v1/skills", headers=_headers("u_sales_east", "rt-w3-skill-04")
        )
        assert listing.status_code == 200
        skills = listing.json()["skills"]
        assert [item["skill_uri"] for item in skills] == [REVENUE_SKILL]
        assert skills[0]["executable"] is True

        started = await client.post(
            "/api/v1/skills/sales/revenue_drop_diagnosis@v1/sessions",
            headers=_headers("u_sales_east", "rt-w3-skill-05"),
            json={},
        )
        assert started.status_code == 200, started.text
        session = started.json()
        assert session["status"] == "NEED_SLOTS"
        assert session["missing_slots"] == []

        ready = await client.post(
            f"/api/v1/skills/sessions/{session['session_id']}/slots",
            headers=_headers("u_sales_east", "rt-w3-skill-06"),
            json={"slots": {}, "reference_date": REFERENCE_DATE},
        )
        assert ready.status_code == 200, ready.text
        payload = ready.json()
        assert payload["status"] == "READY"
        assert len(payload["plan"]["sub_plans"]) == 2
        # reference_date 必须生效：近 7 天 = 2026-11-09..2026-11-15
        assert payload["plan"]["sub_plans"][1]["per_metric_time"][0]["start_date"] == "2026-11-09"

        executed = await client.post(
            f"/api/v1/skills/sessions/{session['session_id']}/execute",
            headers=_headers("u_sales_east", "rt-w3-skill-06-exec"),
            json={},
        )
        assert executed.status_code == 200, executed.text
        execution = executed.json()
        assert execution["session_id"] == session["session_id"]
        assert len(execution["results"]) == 2
        assert all(result["receipt"]["status"] == "DELIVERED" for result in execution["results"])
        assert all(result["rows"] for result in execution["results"])

        attributed = await client.post(
            f"/api/v1/skills/sessions/{session['session_id']}/attribute",
            headers=_headers("u_sales_east", "rt-w3-skill-06-attr"),
            json={
                "baseline_rows": [
                    {"dimension_value": "CN_EAST", "value": 100.0},
                    {"dimension_value": "CN_SOUTH", "value": 90.0},
                ],
                "current_rows": [
                    {"dimension_value": "CN_EAST", "value": 80.0},
                    {"dimension_value": "CN_SOUTH", "value": 88.0},
                ],
                "group_key": "dimension_value",
                "top_k": 2,
            },
        )
        assert attributed.status_code == 200, attributed.text
        attribution = attributed.json()
        assert attribution["operator"] == "adtributor_surprise"
        assert attribution["certification_level"] == "EXPLORATORY"
        assert attribution["root_causes"][0]["code"].startswith("SLICE_SURPRISE:")
        assert attribution["payload"]["baseline_total"] == 190.0

        unexecuted = await client.post(
            "/api/v1/skills/sales/revenue_drop_diagnosis@v1/sessions",
            headers=_headers("u_sales_east", "rt-w3-skill-06-new"),
            json={},
        )
        not_ready = await client.post(
            f"/api/v1/skills/sessions/{unexecuted.json()['session_id']}/execute",
            headers=_headers("u_sales_east", "rt-w3-skill-06-new-exec"),
            json={},
        )
        assert not_ready.status_code == 409
        assert not_ready.json()["error_code"] == "ERR_SKILL_SESSION_NOT_READY"
    finally:
        await _close(client, gateway, pool, redis)


async def test_uncertified_skill_is_explicitly_unavailable() -> None:
    client, gateway, pool, redis, _ = await _runtime()
    try:
        listing = await client.get(
            "/api/v1/skills", headers=_headers("u_fin_analyst", "rt-w3-skill-07")
        )
        assert listing.status_code == 200
        skills = listing.json()["skills"]
        assert [item["skill_uri"] for item in skills] == [MARGIN_SKILL]
        assert skills[0]["executable"] is False

        started = await client.post(
            "/api/v1/skills/finance/margin_bridge_review@v1/sessions",
            headers=_headers("u_fin_analyst", "rt-w3-skill-08"),
            json={},
        )
        assert started.status_code == 503
        assert started.json()["error_code"] == "ERR_SKILL_METRIC_NOT_CERTIFIED"
    finally:
        await _close(client, gateway, pool, redis)


async def test_skill_playbook_executes_real_doris_with_selected_metric() -> None:
    client, gateway, pool, redis, _ = await _runtime()
    catalog = default_catalog()
    engine = CoreQueryEngine(compiler=SemanticCompiler(catalog=catalog), gateway=gateway, catalog=catalog)
    service = GuidedSkillsService(
        runner=SandboxRunner(),
        metric_catalog=catalog,
        executor=PlaybookExecutor(engine, deadline_ms=15_000),
        clock=lambda: date(2026, 11, 15),
    )
    try:
        results = await service.execute_playbook(
            REVENUE_SKILL,
            {
                "target_metric": PAYMENT,
                "time_window": {
                    "start_date": "2026-10-16",
                    "end_date": "2026-10-31",
                    "comparison_start_date": "2026-10-01",
                    "comparison_end_date": "2026-10-15",
                },
            },
            scoped_user(),
            trace_id="rt-w3-skill-09",
        )
        assert len(results) == 2
        assert all(result.receipt.status == "DELIVERED" for result in results)
        assert all(
            result.receipt.spec_hash == catalog.combined_spec_hash((PAYMENT,))
            for result in results
        )
        # 两期都必须有真实数值（空基期不得以“执行成功”蒙混过关）
        values = [
            row[result.columns.index("value_0")]
            for result in results
            for row in result.rows
        ]
        assert len(values) == 2
        assert all(value is not None and float(value) > 0 for value in values)
    finally:
        await _close(client, gateway, pool, redis)
