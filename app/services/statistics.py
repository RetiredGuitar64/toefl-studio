"""学习统计：练习量、正确率、题型分布、趋势、薄弱项、错题本、收藏夹。"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from .. import db
from . import question_bank


def _accuracy(correct: float, denom: float) -> Optional[float]:
    return round(correct / denom, 4) if denom else None


def overview(conn) -> Dict[str, Any]:
    attempts = db.one_value(conn, "SELECT COUNT(*) FROM attempts", default=0)
    submitted = db.one_value(conn, "SELECT COUNT(*) FROM attempts WHERE status='submitted'", default=0)
    answers = db.one_value(conn, "SELECT COUNT(*) FROM attempt_answers WHERE status != 'empty'", default=0)
    graded = db.rows(conn, """
        SELECT COALESCE(SUM(units_correct),0) c, COALESCE(SUM(units_total),0) t
        FROM attempt_answers a JOIN questions q ON q.id = a.question_id
        WHERE a.graded = 1 AND a.status != 'empty' AND q.objective = 1
    """)
    correct = float(graded[0]["c"]) if graded else 0.0
    total = float(graded[0]["t"]) if graded else 0.0
    time_ms = int(db.one_value(conn, "SELECT COALESCE(SUM(elapsed_ms),0) FROM attempts", default=0))
    return {
        "attempts": attempts,
        "submitted_attempts": submitted,
        "answers": answers,
        "graded_units_correct": correct,
        "graded_units_total": total,
        "accuracy": _accuracy(correct, total),
        "total_time_ms": time_ms,
        "mistakes": db.one_value(conn, "SELECT COUNT(*) FROM mistakes WHERE wrong_count > 0", default=0),
        "bookmarks": db.one_value(conn, "SELECT COUNT(*) FROM bookmarks", default=0),
    }


def task_breakdown(conn) -> List[Dict[str, Any]]:
    rows = db.rows(conn, """
        SELECT q.task_type task_type,
               COUNT(*) attempts,
               SUM(CASE WHEN a.status != 'empty' THEN 1 ELSE 0 END) answered,
               COALESCE(SUM(a.units_total),0) units,
               COALESCE(SUM(a.units_correct),0) correct_units,
               SUM(CASE WHEN a.graded = 1 THEN a.units_total ELSE 0 END) graded_units,
               COALESCE(SUM(a.time_spent_ms),0) time_ms
        FROM attempt_answers a JOIN questions q ON q.id = a.question_id
        GROUP BY q.task_type
    """)
    out = []
    for row in rows:
        meta = question_bank.task_type_label(row["task_type"])
        graded_units = float(row["graded_units"] or 0)
        out.append({
            **meta,
            "answered": row["answered"],
            "units": row["units"],
            "graded_units": graded_units,
            "correct_units": float(row["correct_units"] or 0),
            "accuracy": _accuracy(float(row["correct_units"] or 0), graded_units),
            "avg_time_ms": int(row["time_ms"] / row["answered"]) if row["answered"] else 0,
            "total_time_ms": int(row["time_ms"] or 0),
        })
    out.sort(key=lambda x: (x["section"], x["task_type"]))
    return out


def recent_trend(conn, limit: int = 20) -> List[Dict[str, Any]]:
    rows = db.rows(conn, """
        SELECT id, title, mode, started_at, submitted_at, correct_units, keyed_units, elapsed_ms
        FROM attempts WHERE status='submitted' ORDER BY submitted_at DESC LIMIT ?
    """, (limit,))
    out = []
    for row in reversed(rows):
        out.append({
            "attempt_id": row["id"], "title": row["title"], "mode": row["mode"],
            "submitted_at": row["submitted_at"],
            "accuracy": _accuracy(row["correct_units"], row["keyed_units"]),
            "correct_units": row["correct_units"], "keyed_units": row["keyed_units"],
            "elapsed_ms": row["elapsed_ms"],
        })
    return out


def weak_types(conn, min_answers: int = 5) -> List[Dict[str, Any]]:
    items = [t for t in task_breakdown(conn) if t["graded_units"] >= min_answers]
    items.sort(key=lambda x: (x["accuracy"] if x["accuracy"] is not None else 1.0))
    return items[:5]


def exam_progress(conn) -> List[Dict[str, Any]]:
    exams = question_bank.list_exams(conn, limit=200)
    out = []
    for exam in exams:
        rows = db.rows(conn, """
            SELECT id, status, submitted_at, started_at, correct_units, keyed_units
            FROM attempts WHERE exam_id = ? ORDER BY started_at DESC
        """, (exam["id"],))
        completed = any(r["status"] == "submitted" for r in rows)
        last = rows[0] if rows else None
        best = None
        for r in rows:
            if r["status"] == "submitted" and r["keyed_units"]:
                acc = r["correct_units"] / r["keyed_units"]
                best = acc if best is None else max(best, acc)
        out.append({
            **exam,
            "attempts": len(rows),
            "completed": completed,
            "last_attempt_id": last["id"] if last else None,
            "last_status": last["status"] if last else None,
            "last_at": (last["submitted_at"] or last["started_at"]) if last else None,
            "best_accuracy": round(best, 4) if best is not None else None,
        })
    return out


def history(conn, limit: int = 100) -> List[Dict[str, Any]]:
    from . import exam_engine
    return exam_engine.list_attempts(conn, limit=limit)


# ------------------------------------------------------------------ 题目摘要

def question_preview(conn, qid: str) -> Dict[str, Any]:
    q = question_bank.get_question(conn, qid)
    if not q:
        return {"qid": qid, "missing": True}
    render = q["render"]
    snippet = ""
    if q["task_type"] == "complete_words":
        parts = []
        for seg in (render.get("segments") or [])[:6]:
            parts.append(seg.get("v", "") if seg.get("t") == "text" else "_" * int(seg.get("len") or 1))
        snippet = "".join(parts)
    elif q["task_type"] == "build_sentence":
        snippet = f"{render.get('prefix','')} … {render.get('suffix','')}".strip()
    elif q["task_type"] in ("email", "academic_discussion"):
        snippet = _strip_tags(render.get("prompt_html") or "")[:160]
    elif q["task_type"] in ("listen_repeat", "interview"):
        snippet = render.get("prompt") or ""
    else:
        snippet = render.get("question") or ""
    exam_title = db.one_value(conn, "SELECT title FROM exams WHERE id = ?", (q["exam_id"],), "")
    return {
        "qid": qid,
        "task_type": q["task_type"],
        **question_bank.task_type_label(q["task_type"]),
        "section": q["section_type"],
        "module": q["module_index"],
        "exam_id": q["exam_id"],
        "exam_title": exam_title,
        "unit_count": q["unit_count"],
        "keyed": q["keyed"],
        "objective": q["objective"],
        "snippet": snippet,
    }


def _strip_tags(html: str) -> str:
    out, depth = [], 0
    for ch in html:
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            out.append(ch)
    return " ".join("".join(out).split())


def mistake_list(conn, section: str = "", task_type: str = "", exam_id: str = "",
                 limit: int = 200) -> List[Dict[str, Any]]:
    sql = ("SELECT m.* FROM mistakes m JOIN questions q ON q.id = m.question_id WHERE m.wrong_count > 0")
    params: List[Any] = []
    if section:
        sql += " AND q.section_type = ?"
        params.append(section)
    if task_type:
        sql += " AND q.task_type = ?"
        params.append(task_type)
    if exam_id:
        sql += " AND q.exam_id = ?"
        params.append(exam_id)
    sql += " ORDER BY m.last_practiced_at DESC LIMIT ?"
    params.append(limit)
    out = []
    for row in db.rows(conn, sql, params):
        preview = question_preview(conn, row["question_id"])
        preview.update({
            "wrong_count": row["wrong_count"], "right_count": row["right_count"],
            "last_practiced_at": row["last_practiced_at"],
            "last_answer": json.loads(row["last_answer_json"] or "null"),
        })
        out.append(preview)
    return out


def bookmark_list(conn, section: str = "", task_type: str = "", limit: int = 200) -> List[Dict[str, Any]]:
    sql = "SELECT b.* FROM bookmarks b JOIN questions q ON q.id = b.question_id WHERE 1=1"
    params: List[Any] = []
    if section:
        sql += " AND q.section_type = ?"
        params.append(section)
    if task_type:
        sql += " AND q.task_type = ?"
        params.append(task_type)
    sql += " ORDER BY b.created_at DESC LIMIT ?"
    params.append(limit)
    out = []
    for row in db.rows(conn, sql, params):
        preview = question_preview(conn, row["question_id"])
        preview.update({"created_at": row["created_at"], "note": row["note"]})
        out.append(preview)
    return out


def toggle_bookmark(conn, question_id: str, note: str = "") -> Dict[str, Any]:
    existing = db.row(conn, "SELECT * FROM bookmarks WHERE question_id = ?", (question_id,))
    with db.transaction(conn):
        if existing:
            conn.execute("DELETE FROM bookmarks WHERE question_id = ?", (question_id,))
            return {"bookmarked": False}
        conn.execute("INSERT INTO bookmarks(question_id, note, created_at) VALUES(?,?,?)",
                     (question_id, note, db.now()))
    return {"bookmarked": True}


def remove_mistake(conn, question_id: str) -> Dict[str, Any]:
    with db.transaction(conn):
        conn.execute("DELETE FROM mistakes WHERE question_id = ?", (question_id,))
    return {"removed": True}


def answer_key_coverage(conn) -> Dict[str, Any]:
    total = db.one_value(conn, "SELECT COUNT(*) FROM questions WHERE objective = 1", default=0)
    keyed = db.one_value(conn, "SELECT COUNT(*) FROM questions WHERE objective = 1 AND keyed = 1", default=0)
    rows = db.rows(conn, """
        SELECT task_type, COUNT(*) n, SUM(CASE WHEN keyed=1 THEN 1 ELSE 0 END) k
        FROM questions WHERE objective = 1 GROUP BY task_type ORDER BY task_type
    """)
    by_task = [{"task_type": r["task_type"], **question_bank.task_type_label(r["task_type"]),
                "questions": r["n"], "keyed": r["k"]} for r in rows]
    return {"objective_questions": total, "keyed_questions": keyed,
            "coverage": round(keyed / total, 4) if total else 0, "by_task": by_task}