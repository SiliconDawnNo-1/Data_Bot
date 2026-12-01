"""[P2] 认证技能 REST 路由（引导式槽位表单）。

- ``GET  /api/v1/skills``                                   —— 当前账号可见技能
- ``POST /api/v1/skills/{skill_id:path}/sessions``          —— 发起技能会话（预填默认槽位）
- ``POST /api/v1/skills/sessions/{session_id}/slots``       —— 提交/补充槽位，就绪即编译剧本

``skill_id`` 是去协议前缀的技能标识（如 ``sales/revenue_drop_diagnosis@v1``）。
所有写接口要求 ``Idempotency-Key``；鉴权与安全上下文由组合根注入的 Authenticator 提供。
"""

from __future__ import annotations

from datetime import date
from typing import Any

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

    return router


__all__ = ["build_router"]
