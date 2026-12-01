"""[P2] 认证技能 REST 路由（引导式槽位表单）。

- ``GET  /api/v1/skills``                                   —— 当前账号可见技能
- ``POST /api/v1/skills/{skill_id:path}/sessions``          —— 发起技能会话（预填默认槽位）
- ``POST /api/v1/skills/sessions/{session_id}/slots``       —— 提交/补充槽位，就绪即编译剧本

``skill_id`` 是去协议前缀的技能标识（如 ``sales/revenue_drop_diagnosis@v1``）。
所有写接口要求 ``Idempotency-Key``；鉴权与安全上下文由组合根注入的 Authenticator 提供。
"""

from __future__ import annotations

import asyncio
from datetime import date
from typing import Any

from contracts.receipt import to_jsonable
from contracts.sandbox import CohortCurve
from fastapi import APIRouter, Request

from services.extensions._http import (
    authenticate,
    disabled_response,
    error_response,
    extension_enabled,
    read_json,
)

from .service import GuidedSkillsService, SkillError, SkillSession

_EXTENSION = "ext_guided_skills"
_MAX_ATTRIBUTION_ROWS = 100_000


def _session_payload(session: SkillSession) -> dict[str, Any]:
    return {
        "session_id": session.session_id,
        "skill_uri": session.skill_uri,
        "status": session.status,
        "missing_slots": list(session.missing_slots),
        "errors": list(session.errors),
        "prefilled_slots": session.prefilled_slots,
        "plan": session.plan.model_dump(mode="json") if session.plan is not None else None,
    }


def _rows(body: dict[str, Any], key: str) -> tuple[list[dict[str, Any]] | None, Any]:
    value = body.get(key, [])
    if not isinstance(value, list) or any(not isinstance(row, dict) for row in value):
        return None, error_response(
            "ERR_INVALID_REQUEST_BODY", f"{key} 必须是对象数组", status=422
        )
    return value, None


def _curves(body: dict[str, Any]) -> tuple[list[CohortCurve] | None, Any]:
    raw = body.get("curves", [])
    if not isinstance(raw, list):
        return None, error_response("ERR_INVALID_REQUEST_BODY", "curves 必须是数组", status=422)
    curves: list[CohortCurve] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            return None, error_response(
                "ERR_INVALID_REQUEST_BODY", f"curves[{index}] 必须是对象", status=422
            )
        cohort_id = item.get("cohort_id") or item.get("curve_id")
        retention = item.get("retention")
        if not isinstance(cohort_id, str) or not isinstance(retention, (list, tuple)):
            return None, error_response(
                "ERR_INVALID_REQUEST_BODY",
                f"curves[{index}] 需要 cohort_id（或 curve_id）与 retention 数组",
                status=422,
            )
        try:
            curves.append(
                CohortCurve(
                    curve_id=cohort_id,
                    retention=tuple(None if value is None else float(value) for value in retention),
                    segment=item.get("segment"),
                )
            )
        except (TypeError, ValueError):
            return None, error_response(
                "ERR_INVALID_REQUEST_BODY", f"curves[{index}] retention 必须是数值/ null 数组", status=422
            )
    return curves, None


def build_router(service: GuidedSkillsService):
    router = APIRouter(tags=["ext_guided_skills"])

    @router.get("/api/v1/skills")
    async def list_skills(request: Request) -> Any:
        if not extension_enabled(request, _EXTENSION):
            return disabled_response(_EXTENSION)
        auth = await authenticate(request, require_idempotency=False)
        return {"skills": list(service.list_skills(auth.security))}

    @router.post("/api/v1/skills/{skill_id:path}/sessions")
    async def start_session(skill_id: str, request: Request) -> Any:
        if not extension_enabled(request, _EXTENSION):
            return disabled_response(_EXTENSION)
        auth = await authenticate(request, require_idempotency=True)
        skill_uri = skill_id if "://" in skill_id else f"skill://{skill_id}"
        try:
            session = service.start_session(skill_uri, auth.security)
        except SkillError as exc:
            return error_response(
                exc.code, exc.message, status=exc.http_status, details=exc.guidance
            )
        return _session_payload(session)

    @router.post("/api/v1/skills/sessions/{session_id}/slots")
    async def submit_slots(session_id: str, request: Request) -> Any:
        if not extension_enabled(request, _EXTENSION):
            return disabled_response(_EXTENSION)
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        if body is None:
            return error_response("ERR_INVALID_REQUEST_BODY", "请求体必须是 JSON 对象", status=422)
        slots = body.get("slots", {})
        if not isinstance(slots, dict):
            return error_response("ERR_INVALID_REQUEST_BODY", "slots 必须是 JSON 对象", status=422)
        reference_date: date | None = None
        raw_reference = body.get("reference_date")
        if raw_reference is not None:
            try:
                reference_date = date.fromisoformat(str(raw_reference))
            except ValueError:
                return error_response(
                    "ERR_INVALID_REQUEST_BODY", "reference_date 必须是 YYYY-MM-DD", status=422
                )
        try:
            session = service.submit_slots(
                session_id, slots, auth.security, reference_date=reference_date
            )
        except SkillError as exc:
            return error_response(
                exc.code, exc.message, status=exc.http_status, details=exc.guidance
            )
        return _session_payload(session)

    @router.post("/api/v1/skills/sessions/{session_id}/execute")
    async def execute_session(session_id: str, request: Request) -> Any:
        """执行已就绪会话：真实 Doris 子计划执行（复用 Core 编译 / Gate / QCRG）。"""
        if not extension_enabled(request, _EXTENSION):
            return disabled_response(_EXTENSION)
        auth = await authenticate(request, require_idempotency=True)
        body, err = await read_json(request)
        if err is not None:
            return err
        if body is None:
            return error_response("ERR_INVALID_REQUEST_BODY", "请求体必须是 JSON 对象", status=422)
        reference_date, err = _reference_date(body)
        if err is not None:
            return err
        try:
            results = await service.execute_session(
                session_id,
                auth.security,
                trace_id=auth.trace_id,
                reference_date=reference_date,
            )
        except SkillError as exc:
            return error_response(
                exc.code, exc.message, status=exc.http_status, details=exc.guidance
            )
        return {
            "session_id": session_id,
            "trace_id": auth.trace_id,
            "results": [
                {
                    "receipt": result.receipt.model_dump(mode="json"),
                    "columns": list(result.columns),
                    "rows": to_jsonable(result.rows),
                }
                for result in results
            ],
        }

    @router.post("/api/v1/skills/sessions/{session_id}/attribute")
    async def attribute_session(session_id: str, request: Request) -> Any:
        """白名单沙箱归因：只允许 4 个认证算子，输出强制 EXPLORATORY。"""
        if not extension_enabled(request, _EXTENSION):
            return disabled_response(_EXTENSION)
        auth = await authenticate(request, require_idempotency=False)
        body, err = await read_json(request)
        if err is not None:
            return err
        if body is None:
            return error_response("ERR_INVALID_REQUEST_BODY", "请求体必须是 JSON 对象", status=422)
        baseline_rows, err = _rows(body, "baseline_rows")
        if err is not None:
            return err
        current_rows, err = _rows(body, "current_rows")
        if err is not None:
            return err
        curves, err = _curves(body)
        if err is not None:
            return err
        if baseline_rows is None or current_rows is None or curves is None:
            return error_response("ERR_INVALID_REQUEST_BODY", "请求体字段不完整", status=422)
        if len(baseline_rows) + len(current_rows) > _MAX_ATTRIBUTION_ROWS:
            return error_response(
                "ERR_ATTRIBUTION_TOO_LARGE",
                f"归因行数超过 {_MAX_ATTRIBUTION_ROWS} 上限",
                status=413,
            )
        group_key = body.get("group_key")
        if group_key is not None and not isinstance(group_key, str):
            return error_response("ERR_INVALID_REQUEST_BODY", "group_key 必须是字符串", status=422)
        top_k = body.get("top_k", 3)
        if not isinstance(top_k, int) or not 1 <= top_k <= 10:
            return error_response("ERR_INVALID_REQUEST_BODY", "top_k 必须是 1..10 的整数", status=422)
        try:
            # 沙箱归因是 CPU 型纯函数（3s 预算），必须离开事件循环线程
            outcome = await asyncio.to_thread(
                service.attribute_session,
                session_id,
                auth.security,
                baseline_rows=baseline_rows,
                current_rows=current_rows,
                curves=curves,
                group_key=group_key,
                top_k=top_k,
            )
        except SkillError as exc:
            return error_response(
                exc.code, exc.message, status=exc.http_status, details=exc.guidance
            )
        return {
            "session_id": session_id,
            "skill_uri": outcome.skill_uri,
            "operator": outcome.operator,
            "certification_level": outcome.certification_level,
            "summary": outcome.summary,
            "root_causes": to_jsonable(outcome.root_causes),
            "payload": to_jsonable(outcome.payload),
        }

    return router


def _reference_date(body: dict[str, Any]) -> tuple[date | None, Any]:
    raw = body.get("reference_date")
    if raw is None:
        return None, None
    try:
        return date.fromisoformat(str(raw)), None
    except ValueError:
        return None, error_response(
            "ERR_INVALID_REQUEST_BODY", "reference_date 必须是 YYYY-MM-DD", status=422
        )


__all__ = ["build_router"]
