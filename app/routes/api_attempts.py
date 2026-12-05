"""作答（考试 / 练习）相关 API。"""
from __future__ import annotations

from typing import Any, Dict

from flask import Blueprint, request

from .. import config, db, json_error, ok
from ..services import exam_engine, grading, question_bank
from .. import get_conn

bp = Blueprint("api_attempts", __name__, url_prefix="/api/attempts")

def _resolve_timing(conn, body: Dict[str, Any]) -> Dict[str, Any]:
    timing = dict(body.get("timing") or {})
    stored_mode = config.get_setting(conn, "strict_mode")
    practice = body.get("mode", "practice") == "practice"
    default_mode = "untimed" if practice else "strict"
    if stored_mode is not None:
        default_mode = "strict" if stored_mode else "relaxed"
    timing.setdefault("mode", config.get_setting(conn, "timing_mode") or default_mode)
    show = config.get_setting(conn, "show_clock")
    timing.setdefault("show_clock", True if show is None else bool(show))
    pause = config.get_setting(conn, "pause_allowed")
    timing.setdefault("pause_allowed", practice if pause is None else bool(pause))
    instant = config.get_setting(conn, "instant_feedback")
    timing.setdefault("instant_feedback", False if instant is None else bool(instant))
    timing.setdefault("preset", config.get_setting(conn, "timing_preset", "standard") or "standard")
    return timing


@bp.post("")
def create():
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    mode = body.get("mode") or "practice"
    if mode not in ("full", "section", "module", "practice"):
        return json_error("模式非法")
    spec: Dict[str, Any] = {
        "mode": mode,
        "exam_id": body.get("exam_id"),
        "section": body.get("section"),
        "module": body.get("module"),
        "task_type": body.get("task_type"),
        "question_id": body.get("question_id"),
        "count": body.get("count"),
        "order": body.get("order") or "random",
        "scope": body.get("scope") or "all",
        "bookmarked": bool(body.get("bookmarked")),
        "custom_overrides": body.get("custom_overrides") or None,
    }
    if mode == "practice":
        if spec["task_type"] not in question_bank.TASK_TYPE_MAP:
            return json_error("专项练习必须指定题型")
        spec["exam_id"] = spec.get("exam_id") or None
        count = spec["count"] if spec["count"] is not None else 10
        if isinstance(count, bool) or not str(count).isdigit() or not 1 <= int(count) <= 100:
            return json_error("练习数量必须是 1 至 100 的整数")
        spec["count"] = int(count)
    else:
        if not spec["exam_id"]:
            return json_error("模考必须指定试卷")
        if mode == "section" and not spec["section"]:
            return json_error("单科模考必须指定科目")
        if mode == "module" and not (spec["section"] and spec["module"]):
            return json_error("模块模考必须指定科目与模块")
    spec["timing"] = _resolve_timing(conn, body)
    try:
        state = exam_engine.create_attempt(conn, spec)
    except exam_engine.EngineError as exc:
        return json_error(exc.message, exc.status)
    return ok({"attempt_id": state["attempt"]["id"], "state": state})


@bp.get("")
def list_attempts():
    conn = get_conn()
    status = request.args.get("status", "")
    return ok({"attempts": exam_engine.list_attempts(conn, limit=int(request.args.get("limit", 100)),
                                                     status=status)})


@bp.get("/<attempt_id>")
def get_state(attempt_id: str):
    return _state_response(get_conn(), attempt_id)


def _state_response(conn, attempt_id: str):
    try:
        state = exam_engine.get_state(conn, attempt_id)
    except exam_engine.EngineError as exc:
        return json_error(exc.message, exc.status)
    return ok({"state": state})


@bp.post("/<attempt_id>/answer")
def answer(attempt_id: str):
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    qid = body.get("question_id")
    if not qid:
        return json_error("缺少 question_id")
    try:
        result = exam_engine.save_answer(
            conn, attempt_id, qid, body.get("payload") or {},
            seq=int(body.get("seq") or 0), idem_key=body.get("idem_key"))
    except exam_engine.EngineError as exc:
        return json_error(exc.message, exc.status)
    if body.get("include_state", True):
        result["state"] = exam_engine.get_state(conn, attempt_id)
    return ok(result)


@bp.post("/<attempt_id>/event")
def event(attempt_id: str):
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    etype = body.get("type")
    if not etype:
        return json_error("缺少事件类型")
    try:
        out = exam_engine.dispatch_event(conn, attempt_id, etype, body.get("payload") or {},
                                         body.get("idem_key"))
    except exam_engine.EngineError as exc:
        return json_error(exc.message, exc.status)
    return ok(out)


@bp.post("/<attempt_id>/submit")
def submit(attempt_id: str):
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    try:
        out = exam_engine.dispatch_event(conn, attempt_id, "submit",
                                         {"reason": body.get("reason") or "manual"},
                                         body.get("idem_key"))
    except exam_engine.EngineError as exc:
        return json_error(exc.message, exc.status)
    report = None
    try:
        data = exam_engine.get_report(conn, attempt_id)
        report = {"summary": data["summary"], "estimate": data["estimate"]}
    except exam_engine.EngineError:
        pass
    return ok({"submitted": True, "result": out.get("result"), "report": report,
               "state": out.get("state")})


@bp.get("/<attempt_id>/report")
def report(attempt_id: str):
    conn = get_conn()
    try:
        data = exam_engine.get_report(conn, attempt_id)
    except exam_engine.EngineError as exc:
        return json_error(exc.message, exc.status)
    return ok({"report": data})


@bp.delete("/<attempt_id>")
def delete(attempt_id: str):
    conn = get_conn()
    exam_engine.delete_attempt(conn, attempt_id)
    return ok({"deleted": True})
