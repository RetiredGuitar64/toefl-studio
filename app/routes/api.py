"""题库、练习范围、计时规则、统计、错题本、收藏夹、答案键维护 API。"""
from __future__ import annotations

import json
import re

from flask import Blueprint, request

from .. import config, db, json_error, ok
from ..services import exam_engine, question_bank, statistics, timer
from .. import get_conn

bp = Blueprint("api", __name__, url_prefix="/api")


# ------------------------------------------------------------------ 题库

@bp.get("/health")
def health():
    return ok({"service": "toefl-mock", "status": "ready"})


@bp.get("/bank/stats")
def bank_stats():
    conn = get_conn()
    return ok({"stats": question_bank.bank_stats(conn),
               "coverage": statistics.answer_key_coverage(conn)})


@bp.get("/exams")
def exams():
    conn = get_conn()
    query = request.args.get("q", "").strip()
    section = request.args.get("section", "").strip()
    items = question_bank.list_exams(conn, query=query, section=section, limit=200)
    items.sort(key=lambda item: [int(v) if v.isdigit() else v for v in re.split(r"(\d+)", item["title"])])
    progress = {row["id"]: row for row in statistics.exam_progress(conn)}
    modules = {}
    for row in conn.execute("SELECT DISTINCT exam_id,section_type,module_index FROM question_groups ORDER BY module_index"):
        modules.setdefault(row["exam_id"], {}).setdefault(row["section_type"], []).append(row["module_index"])
    for item in items:
        item["modules"] = modules.get(item["id"], {})
        p = progress.get(item["id"], {})
        item["progress"] = {
            "attempts": p.get("attempts", 0),
            "completed": p.get("completed", False),
            "last_attempt_id": p.get("last_attempt_id"),
            "last_status": p.get("last_status"),
            "best_accuracy": p.get("best_accuracy"),
        }
    return ok({"exams": items})


@bp.get("/exams/<exam_id>")
def exam_detail(exam_id: str):
    conn = get_conn()
    exam = question_bank.get_exam(conn, exam_id)
    if not exam:
        return json_error("试卷不存在", 404)
    return ok({"exam": exam})


@bp.get("/practice/catalog")
def practice_catalog():
    conn = get_conn()
    out = []
    for task in question_bank.TASK_TYPES:
        slug = task["slug"]
        out.append({
            **task,
            "label_en": task["en"], "label_zh": task["zh"],
            "keyed": question_bank.available_count(conn, slug, scope="keyed"),
            "available": question_bank.available_count(conn, slug),
            "unseen": question_bank.available_count(conn, slug, scope="unseen"),
            "wrong": question_bank.available_count(conn, slug, scope="wrong"),
        })
    return ok({"tasks": out})


@bp.post("/practice/preview")
def practice_preview():
    conn = get_conn()
    data = request.get_json(silent=True) or {}
    task_type = data.get("task_type")
    if task_type not in question_bank.TASK_TYPE_MAP:
        return json_error("未知题型")
    try:
        count = int(data.get("count", 10))
    except (ValueError, TypeError):
        return json_error("请输入 1 至 100 的题数")
    if not 1 <= count <= 100:
        return json_error("请输入 1 至 100 的题数")
    picked = question_bank.select_groups(
        conn, task_type, count,
        order=data.get("order") or "random",
        exam_id=data.get("exam_id") or "",
        module_index=data.get("module"),
        scope=data.get("scope") or "all",
        bookmarked_only=bool(data.get("bookmarked")),
    )
    total_q = sum(len(p["question_ids"]) for p in picked)
    timing = data.get("timing") or {}
    rules = config.resolve_rules(conn, timing.get("preset") or "standard", data.get("custom_overrides"))
    limit = None
    if question_bank.TASK_TYPE_MAP[task_type]["section"] == "READING":
        limit = sum(timer.reading_practice_limit(rules, task_type, question_count=len(p["question_ids"]))
                    for p in picked)
    elif task_type == "build_sentence":
        limit = timer.writing_block_limit(rules, task_type, total_q)
    elif task_type in ("email", "academic_discussion"):
        limit = timer.writing_block_limit(rules, task_type, 1) * len(picked)
    return ok({"groups": len(picked), "questions": total_q, "estimated_seconds": limit,
               "focus": picked[:20]})


# ------------------------------------------------------------------ 规则 / 设置

@bp.get("/rules")
def get_rules():
    conn = get_conn()
    preset = config.get_setting(conn, "timing_preset", "standard") or "standard"
    return ok({
        "presets": config.timing_presets(),
        "preset": preset,
        "flat": config.flatten(config.base_rules()),
        "custom": config.get_setting(conn, "custom_rules") or {},
        "resolved": config.resolve_rules(conn, preset),
    })


@bp.post("/rules")
def save_rules():
    conn = get_conn()
    data = request.get_json(silent=True) or {}
    if "preset" in data:
        preset = data["preset"]
        if preset not in ("standard", "hub", "custom"):
            return json_error("预设非法")
        config.set_setting(conn, "timing_preset", preset)
    if "custom" in data:
        flat = data["custom"] or {}
        try:
            rules = config.apply_overrides(config.base_rules(), flat)
            config._validate_rules(rules)
        except ValueError as exc:
            return json_error(str(exc))
        config.set_setting(conn, "custom_rules", config.flatten(rules))
    conn.commit()
    preset = config.get_setting(conn, "timing_preset", "standard")
    return ok({"preset": preset, "resolved": config.resolve_rules(conn, preset)})


@bp.get("/settings")
def get_settings():
    conn = get_conn()
    keys = ["theme", "font_scale", "timing_preset", "timing_mode", "strict_mode", "show_clock",
            "pause_allowed", "instant_feedback"]
    return ok({"settings": {k: config.get_setting(conn, k) for k in keys}})


@bp.post("/settings")
def save_settings():
    conn = get_conn()
    data = request.get_json(silent=True) or {}
    allowed = {"theme", "font_scale", "timing_preset", "timing_mode", "strict_mode", "show_clock",
               "pause_allowed", "instant_feedback"}
    for key, value in data.items():
        if key in allowed:
            config.set_setting(conn, key, value)
    conn.commit()
    return ok({"saved": sorted(k for k in data if k in allowed)})


# ------------------------------------------------------------------ 统计

@bp.get("/dashboard")
def dashboard():
    conn = get_conn()
    return ok({
        "overview": statistics.overview(conn),
        "tasks": statistics.task_breakdown(conn),
        "trend": statistics.recent_trend(conn, 12),
        "weak": statistics.weak_types(conn),
        "active": exam_engine.active_attempt(conn),
        "coverage": statistics.answer_key_coverage(conn),
    })


@bp.get("/stats/overview")
def stats_overview():
    return ok({"overview": statistics.overview(get_conn())})


@bp.get("/stats/tasks")
def stats_tasks():
    return ok({"tasks": statistics.task_breakdown(get_conn())})


@bp.get("/stats/trend")
def stats_trend():
    conn = get_conn()
    return ok({"trend": statistics.recent_trend(conn, int(request.args.get("limit", 20)))})


@bp.get("/stats/exams")
def stats_exams():
    return ok({"exams": statistics.exam_progress(get_conn())})


# ------------------------------------------------------------------ 错题本 / 收藏夹

@bp.get("/mistakes")
def mistakes():
    conn = get_conn()
    items = statistics.mistake_list(
        conn, section=request.args.get("section", ""), task_type=request.args.get("task_type", ""),
        exam_id=request.args.get("exam_id", ""), limit=int(request.args.get("limit", 200)))
    return ok({"mistakes": items})


@bp.delete("/mistakes/<question_id>")
def delete_mistake(question_id: str):
    return ok(statistics.remove_mistake(get_conn(), question_id))


@bp.get("/bookmarks")
def bookmarks():
    conn = get_conn()
    items = statistics.bookmark_list(conn, section=request.args.get("section", ""),
                                     task_type=request.args.get("task_type", ""),
                                     limit=int(request.args.get("limit", 200)))
    return ok({"bookmarks": items})


@bp.post("/bookmarks")
def toggle_bookmark():
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    qid = body.get("question_id")
    if not qid:
        return json_error("缺少 question_id")
    if not question_bank.get_question(conn, qid):
        return json_error("题目不存在", 404)
    return ok(statistics.toggle_bookmark(conn, qid, body.get("note") or ""))


@bp.get("/questions/<question_id>")
def question_detail(question_id: str):
    conn = get_conn()
    q = question_bank.get_question(conn, question_id)
    if not q:
        return json_error("题目不存在", 404)
    g = question_bank.get_group(conn, q["group_id"]) or {}
    return ok({"question": q,
               "group": {"id": g.get("id"), "stimulus": g.get("stimulus"), "intro": g.get("intro"),
                         "transcript": g.get("solution", {}).get("transcript", "")}})


# ------------------------------------------------------------------ 答案键维护

@bp.get("/admin/coverage")
def coverage():
    return ok({"coverage": statistics.answer_key_coverage(get_conn())})


@bp.get("/admin/answer-keys")
def list_keys():
    conn = get_conn()
    task_type = request.args.get("task_type", "")
    exam_id = request.args.get("exam_id", "")
    only_missing = request.args.get("only_missing", "1") in ("1", "true", "yes")
    limit = min(int(request.args.get("limit", 50)), 200)
    offset = max(int(request.args.get("offset", 0)), 0)

    where = ["q.objective = 1"]
    params: list = []
    if task_type:
        where.append("q.task_type = ?")
        params.append(task_type)
    if exam_id:
        where.append("q.exam_id = ?")
        params.append(exam_id)
    if only_missing:
        where.append("q.keyed = 0")
    clause = " AND ".join(where)
    total = db.one_value(conn, f"SELECT COUNT(*) FROM questions q WHERE {clause}", params, 0)
    rows = db.rows(conn, f"""
        SELECT q.id, q.task_type, q.section_type, q.exam_id, q.render_json, q.unit_count, q.keyed,
               e.title exam_title,
               (SELECT key_json FROM answer_keys k WHERE k.question_id = q.id) key_json
        FROM questions q LEFT JOIN exams e ON e.id = q.exam_id
        WHERE {clause} ORDER BY q.task_type, q.exam_id, q.order_index LIMIT ? OFFSET ?
    """, params + [limit, offset])
    items = []
    for row in rows:
        render = json.loads(row["render_json"] or "{}")
        items.append({
            "question_id": row["id"], "task_type": row["task_type"], "section": row["section_type"],
            "exam_id": row["exam_id"], "exam_title": row["exam_title"], "keyed": bool(row["keyed"]),
            "unit_count": row["unit_count"],
            "question": render.get("question") or render.get("prompt") or "",
            "options": render.get("options") or [],
            "key": json.loads(row["key_json"]) if row["key_json"] else None,
        })
    return ok({"total": total, "offset": offset, "limit": limit, "items": items})


@bp.post("/admin/answer-keys")
def set_key():
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    qid = body.get("question_id")
    key = body.get("key")
    if not qid:
        return json_error("缺少 question_id")
    if key in (None, "", []):
        return json_error("答案键不能为空")
    q = question_bank.get_question(conn, qid)
    if not q:
        return json_error("题目不存在", 404)
    try:
        value = question_bank.validated_key(q, key)
    except ValueError as exc:
        return json_error(str(exc))
    with db.transaction(conn):
        conn.execute(
            "INSERT INTO answer_keys(question_id, key_json, source, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(question_id) DO UPDATE SET key_json=excluded.key_json, source=excluded.source, "
            "updated_at=excluded.updated_at",
            (qid, json.dumps(value, ensure_ascii=False), "manual", db.now()))
        question_bank.refresh_key_counts(conn)
    return ok({"saved": True, "question_id": qid, "key": value})


@bp.post("/admin/import-keys")
def import_keys():
    conn = get_conn()
    body = request.get_json(silent=True) or {}
    data = body.get("keys") or body
    if not isinstance(data, dict):
        return json_error("格式非法")
    saved, skipped = 0, 0
    with db.transaction(conn):
        for qid, key in data.items():
            q = question_bank.get_question(conn, qid)
            try:
                key = question_bank.validated_key(q, key)
            except ValueError:
                skipped += 1
                continue
            conn.execute(
                "INSERT INTO answer_keys(question_id, key_json, source, updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(question_id) DO UPDATE SET key_json=excluded.key_json, source=excluded.source, "
                "updated_at=excluded.updated_at",
                (qid, json.dumps(key, ensure_ascii=False), "import", db.now()))
            conn.execute("UPDATE questions SET keyed = 1 WHERE id = ?", (qid,))
            saved += 1
        question_bank.refresh_key_counts(conn)
    return ok({"saved": saved, "skipped": skipped})