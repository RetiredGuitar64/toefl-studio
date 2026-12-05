"""HTML 页面路由（管理/学习界面中文，考试界面英文）。"""
from __future__ import annotations

import json

from flask import Blueprint, abort, render_template, request

from .. import config
from ..services import exam_engine, question_bank, statistics
from .. import get_conn

bp = Blueprint("pages", __name__)


@bp.route("/")
def index():
    conn = get_conn()
    return render_template(
        "index.html",
        has_cover=(config.PROJECT_ROOT / "app/static/img/library.jpg").is_file(),
        overview=statistics.overview(conn),
        active=exam_engine.active_attempt(conn),
        weak=statistics.weak_types(conn),
        bank=question_bank.bank_stats(conn),
        recent=exam_engine.list_attempts(conn, limit=3, status="submitted"),
    )


@bp.route("/library")
def library():
    return render_template("library.html", has_materials=(config.xianyu_dir() / "materials.json").is_file())


@bp.get("/library/xianyu")
def source_materials():
    manifest = config.xianyu_dir() / "materials.json"
    if not manifest.is_file():
        abort(404)
    collections = json.loads(manifest.read_text(encoding="utf-8"))
    selected = request.args.get("date") or next(iter(collections))
    if selected not in collections:
        abort(404)
    return render_template("source_materials.html", collections=collections, selected=selected,
                           collection=collections[selected])


@bp.route("/practice")
def practice():
    conn = get_conn()
    return render_template(
        "practice.html",
        bank=question_bank.bank_stats(conn),
        tasks=question_bank.TASK_TYPES,
        presets=config.timing_presets(),
    )


@bp.route("/settings")
def settings():
    conn = get_conn()
    return render_template("settings.html", presets=config.timing_presets(),
                           bank=question_bank.bank_stats(conn))


@bp.route("/history")
def history():
    return render_template("history.html")


@bp.route("/mistakes")
def mistakes():
    return render_template("mistakes.html")


@bp.route("/bookmarks")
def bookmarks():
    return render_template("bookmarks.html")


@bp.route("/exam/<attempt_id>")
def exam(attempt_id: str):
    conn = get_conn()
    try:
        state = exam_engine.get_state(conn, attempt_id)
    except exam_engine.EngineError:
        abort(404)
    return render_template("exam.html", attempt_id=attempt_id, mode=state["attempt"]["mode"],
                           title=state["attempt"]["title"])


@bp.route("/report/<attempt_id>")
def report(attempt_id: str):
    conn = get_conn()
    try:
        data = exam_engine.get_report(conn, attempt_id)
    except exam_engine.EngineError as exc:
        if exc.status == 404:
            abort(404)
        return render_template("report_pending.html", attempt_id=attempt_id, message=exc.message), 409
    return render_template("report.html", attempt_id=attempt_id, summary=data["summary"],
                           title=data["attempt"]["title"])


@bp.route("/admin/answers")
def admin_answers():
    conn = get_conn()
    return render_template("admin_answers.html", coverage=statistics.answer_key_coverage(conn),
                           tasks=question_bank.TASK_TYPES)