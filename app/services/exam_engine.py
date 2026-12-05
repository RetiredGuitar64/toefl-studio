"""考试引擎：计划编排、状态机、导航约束、幂等事件、断点恢复。

状态机
------
attempt:  active -> submitted(-> 复盘)  / abandoned
step:     pending -> active -> done | locked(超时/交卷)
clock:    pending -> active -> stopped（暂停通过平移 deadline 实现）

导航
----
* Reading：模块内 Back / Next / Review 自由跳转；模块提交后锁定，不能回到上一模块。
* Listening：只能前进；每题独立倒计时；题组音频只播一次（``m:<group>`` 播放标记）。
* Writing：Build a Sentence 内部可回改；进入 Email 后锁定组句；Email -> Discussion 单向。
* Speaking：只能前进；每题独立录音窗口。
* 专项练习（practice）：开放回退、重播、暂停（由 timing 决定）。
"""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .. import config, db
from . import grading, question_bank, timer

SECTION_ORDER = question_bank.SECTION_ORDER
SECTION_LABELS = question_bank.SECTION_LABELS


class EngineError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


# --------------------------------------------------------------------- 计划编排

def _step_sid(section: str, module: int, idx: int) -> str:
    return f"{section}:{module}:{idx}"


def _new_clock(plan: Dict[str, Any], clock_id: str, limit: Optional[int], kind: str) -> str:
    plan["clocks"][clock_id] = {"limit": limit, "kind": kind}
    return clock_id


def _build_step(section: str, module: int, idx: int, task_type: str, group_id: str,
                qids: List[str], clock_id: str, clock_kind: str, limit: Optional[int],
                practice: bool, needs_media: bool) -> Dict[str, Any]:
    nav_back = True
    if section == "LISTENING" or section == "SPEAKING":
        nav_back = practice
    if section == "WRITING" and task_type in ("email", "academic_discussion"):
        nav_back = practice
    return {
        "sid": _step_sid(section, module, idx),
        "section": section,
        "module": module,
        "module_key": f"{section}:{module}",
        "task_type": task_type,
        "group_id": group_id,
        "qids": list(qids),
        "clock_id": clock_id,
        "clock_kind": clock_kind,
        "limit": limit,
        "nav_back": nav_back,
        "nav_jump": nav_back,
        "needs_media": needs_media,
    }


def _group_questions(conn, group_id: str) -> List[Dict[str, Any]]:
    return question_bank.group_questions(conn, group_id)


def _section_groups(conn, exam_id: str, section: str, module: Optional[int] = None) -> List[Dict[str, Any]]:
    sql = ("SELECT * FROM question_groups WHERE exam_id = ? AND section_type = ?")
    params: List[Any] = [exam_id, section]
    if module:
        sql += " AND module_index = ?"
        params.append(module)
    sql += " ORDER BY module_index, order_index, id"
    return [question_bank.get_group(conn, row["id"]) for row in db.rows(conn, sql, params)]


def _exam_modules(conn, exam_id: str, section: str) -> List[int]:
    vals = [r["module_index"] for r in db.rows(
        conn, "SELECT DISTINCT module_index FROM question_groups WHERE exam_id = ? AND section_type = ? "
              "ORDER BY module_index", (exam_id, section))]
    return vals or [1]


def build_plan(conn, spec: Dict[str, Any], rules: Dict[str, Any]) -> Dict[str, Any]:
    mode = spec.get("mode") or "full"
    plan: Dict[str, Any] = {
        "mode": mode,
        "title": spec.get("title") or "",
        "exam_id": spec.get("exam_id"),
        "sections": [],
        "steps": [],
        "clocks": {},
        "practice": mode == "practice",
    }
    if mode == "practice":
        _build_practice(conn, spec, rules, plan)
    else:
        _build_exam(conn, spec, rules, plan)
    if not plan["steps"]:
        raise EngineError("该范围没有可用的题目")
    listening_groups = {s["group_id"] for s in plan["steps"] if s["section"] == "LISTENING"}
    individual_audio = set()
    if listening_groups:
        placeholders = ",".join("?" for _ in listening_groups)
        for group in conn.execute(f"SELECT id,task_type,question_count,stimulus_json FROM question_groups "
                                  f"WHERE id IN ({placeholders})", tuple(listening_groups)):
            stimulus = json.loads(group["stimulus_json"] or "{}")
            if stimulus.get("audio_scope") == "full_recording" or (group["task_type"] == "choose_response" and group["question_count"] > 1):
                individual_audio.add(group["id"])
    last_key = None
    for i, step in enumerate(plan["steps"]):
        if step["group_id"] in individual_audio:
            step["media_key"] = step["qids"][0]
        step["pos"] = i
        step["first_in_module"] = step["module_key"] != last_key
        last_key = step["module_key"]
        if step.get("needs_media") is None:
            step["needs_media"] = step["section"] == "LISTENING"
    plan["total_steps"] = len(plan["steps"])
    return plan


def _build_exam(conn, spec: Dict[str, Any], rules: Dict[str, Any], plan: Dict[str, Any]) -> None:
    exam_id = spec.get("exam_id")
    exam = question_bank.get_exam(conn, exam_id) if exam_id else None
    if not exam:
        raise EngineError("试卷不存在", 404)
    plan["title"] = exam["title"]
    wanted = spec.get("section")
    wanted_module = spec.get("module")
    sections = [s for s in exam["sections"] if s["type"] in SECTION_ORDER]
    sections.sort(key=lambda s: SECTION_ORDER.index(s["type"]))
    if wanted:
        sections = [s for s in sections if s["type"] == wanted]
    if not sections:
        raise EngineError("该试卷没有所选科目")

    for section in sections:
        stype = section["type"]
        modules = _exam_modules(conn, exam_id, stype)
        if wanted_module:
            modules = [m for m in modules if m == int(wanted_module)]
            if not modules:
                raise EngineError("该科目没有所选模块", 404)
        section_out = {"type": stype, "label": SECTION_LABELS.get(stype, stype),
                       "intro": section.get("config") or {}, "modules": []}
        for module in modules:
            groups = _section_groups(conn, exam_id, stype, module)
            if not groups:
                continue
            module_out = {"index": module, "label": f"Module {module}", "key": f"{stype}:{module}",
                          "steps": [], "limit": None, "clock_kind": None}
            _append_module_steps(conn, plan, module_out, stype, module, groups, rules, practice=False,
                                 spec=spec)
            plan["steps"].extend(module_out["steps"])
            section_out["modules"].append(module_out)
        if section_out["modules"]:
            plan["sections"].append(section_out)


def _append_module_steps(conn, plan: Dict[str, Any], module_out: Dict[str, Any], stype: str,
                         module: int, groups: List[Dict[str, Any]], rules: Dict[str, Any],
                         practice: bool, spec: Dict[str, Any]) -> None:
    idx = 0
    if stype == "READING":
        preset = (spec.get("timing") or {}).get("preset", "standard")
        limit = timer.reading_module_budget(rules, module, groups, preset)
        clock_id = _new_clock(plan, f"R:{module}", limit, "module")
        module_out["limit"] = limit
        module_out["clock_kind"] = "module"
        for group in groups:
            qs = _group_questions(conn, group["id"])
            step = _build_step(stype, module, idx, group["task_type"], group["id"],
                               [q["id"] for q in qs], clock_id, "module", limit, practice, False)
            module_out["steps"].append(step)
            idx += 1

    elif stype == "LISTENING":
        for group in groups:
            qs = _group_questions(conn, group["id"])
            per = timer.listening_limit(rules, group["task_type"])
            for q_index, q in enumerate(qs):
                limit = per
                clock_id = _new_clock(plan, f"L:{group['id']}:{q['id']}", limit, "item")
                step = _build_step(stype, module, idx, group["task_type"], group["id"], [q["id"]],
                                   clock_id, "item", limit, practice, True)
                step["first_in_group"] = q_index == 0
                step["question_total"] = len(qs)
                step["question_index"] = q_index
                module_out["steps"].append(step)
                idx += 1
        module_out["clock_kind"] = "item"

    elif stype == "WRITING":
        sentence_groups = [g for g in groups if g["task_type"] == "build_sentence"]
        task_groups = [g for g in groups if g["task_type"] in ("email", "academic_discussion")]
        sentence_count = sum(g["question_count"] for g in sentence_groups)
        block_limit = timer.writing_block_limit(
            rules, "build_sentence", sentence_count) if sentence_count else None
        if sentence_groups:
            clock_id = _new_clock(plan, f"W:bs:{module}", block_limit, "block")
            module_out["limit"] = block_limit
            module_out["clock_kind"] = "block"
            for group in sentence_groups:
                for q in _group_questions(conn, group["id"]):
                    step = _build_step(stype, module, idx, group["task_type"], group["id"], [q["id"]],
                                       clock_id, "block", block_limit, practice, False)
                    step["block"] = "build_sentence"
                    step["block_key"] = clock_id
                    module_out["steps"].append(step)
                    idx += 1
        for group in task_groups:
            task = group["task_type"]
            limit = timer.writing_block_limit(rules, task, 1)
            clock_id = _new_clock(plan, f"W:{task}:{group['id']}", limit, "task")
            for q in _group_questions(conn, group["id"]):
                step = _build_step(stype, module, idx, task, group["id"], [q["id"]],
                                   clock_id, "task", limit, practice, False)
                step["block"] = task
                step["block_key"] = clock_id
                module_out["steps"].append(step)
                idx += 1
        if module_out["clock_kind"] is None:
            module_out["clock_kind"] = "block"

    elif stype == "SPEAKING":
        seq_pos = 0
        for group in groups:
            qs = _group_questions(conn, group["id"])
            for q_index, q in enumerate(qs):
                seconds = timer.speaking_record_seconds(rules, group["task_type"], seq_pos)
                limit = seconds
                clock_id = _new_clock(plan, f"S:{q['id']}", limit, "record")
                step = _build_step(stype, module, idx, group["task_type"], group["id"], [q["id"]],
                                   clock_id, "record", limit, practice, True)
                step["record_seconds"] = seconds
                step["first_in_group"] = q_index == 0
                step["question_index"] = q_index
                step["question_total"] = len(qs)
                module_out["steps"].append(step)
                idx += 1
                seq_pos += 1
        module_out["clock_kind"] = "record"


def _build_practice(conn, spec: Dict[str, Any], rules: Dict[str, Any], plan: Dict[str, Any]) -> None:
    task_type = spec.get("task_type")
    if not task_type or task_type not in question_bank.TASK_TYPE_MAP:
        raise EngineError("未知题型")
    meta = question_bank.TASK_TYPE_MAP[task_type]
    section = meta["section"]
    plan["title"] = f"专项练习 · {meta['en']}"
    count = int(spec.get("count") or 10)
    if spec.get("question_id"):
        question = question_bank.get_question(conn, spec["question_id"])
        if not question or question["task_type"] != task_type:
            raise EngineError("找不到这道练习题", 404)
        picked = [{"group_id": question["group_id"], "question_ids": [question["id"]]}]
    else:
        picked = question_bank.select_groups(
            conn, task_type, count,
            order=spec.get("order") or "random",
            exam_id=spec.get("exam_id") or "",
            module_index=spec.get("module"),
            scope=spec.get("scope") or "all",
            bookmarked_only=bool(spec.get("bookmarked")),
        )
    if not picked:
        raise EngineError("没有符合条件的题目")

    module_out = {"index": 1, "label": meta["en"], "key": f"{section}:1", "steps": [],
                  "limit": None, "clock_kind": None}
    idx = 0
    if task_type == "build_sentence":
        qids = [qid for item in picked for qid in item["question_ids"]]
        limit = timer.writing_block_limit(rules, "build_sentence", len(qids))
        clock_id = _new_clock(plan, "P:bs", limit, "block")
        module_out["limit"] = limit
        module_out["clock_kind"] = "block"
        for gid, qid in [(i["group_id"], q) for i in picked for q in i["question_ids"]]:
            step = _build_step(section, 1, idx, task_type, gid, [qid], clock_id, "block", limit,
                               True, False)
            step["block"] = "build_sentence"
            step["block_key"] = clock_id
            module_out["steps"].append(step)
            idx += 1

    elif task_type in ("email", "academic_discussion"):
        limit = timer.writing_block_limit(rules, task_type, 1)
        for item in picked:
            for qid in item["question_ids"]:
                clock_id = _new_clock(plan, f"P:{qid}", limit, "task")
                step = _build_step(section, 1, idx, task_type, item["group_id"], [qid], clock_id,
                                   "task", limit, True, False)
                module_out["steps"].append(step)
                idx += 1

    elif task_type in ("conversation", "announcement", "academic_talk"):
        per = timer.listening_limit(rules, task_type)
        for item in picked:
            qs = item["question_ids"]
            for q_index, qid in enumerate(qs):
                limit = per
                clock_id = _new_clock(plan, f"P:{qid}", limit, "item")
                step = _build_step(section, 1, idx, task_type, item["group_id"], [qid], clock_id,
                                   "item", limit, True, True)
                step["first_in_group"] = q_index == 0
                step["question_total"] = len(qs)
                step["question_index"] = q_index
                module_out["steps"].append(step)
                idx += 1

    elif task_type in ("listen_repeat", "interview"):
        for item in picked:
            qs = item["question_ids"]
            for q_index, qid in enumerate(qs):
                seconds = timer.speaking_record_seconds(rules, task_type, idx)
                limit = seconds
                clock_id = _new_clock(plan, f"P:{qid}", limit, "record")
                step = _build_step(section, 1, idx, task_type, item["group_id"], [qid], clock_id,
                                   "record", limit, True, True)
                step["record_seconds"] = seconds
                step["first_in_group"] = q_index == 0
                step["question_index"] = q_index
                step["question_total"] = len(qs)
                module_out["steps"].append(step)
                idx += 1

    else:  # complete_words / daily_life / academic_passage / choose_response
        for item in picked:
            qs = item["question_ids"]
            if task_type == "complete_words":
                groups_for_step = [(item["group_id"], qs)]
            elif task_type == "choose_response":
                groups_for_step = [(item["group_id"], [qid]) for qid in qs]
            else:
                groups_for_step = [(item["group_id"], qs)]
            for gid, step_qids in groups_for_step:
                if task_type == "choose_response":
                    limit = timer.listening_limit(rules, task_type)
                    clock_id = _new_clock(plan, f"P:{step_qids[0]}", limit, "item")
                    step = _build_step(section, 1, idx, task_type, gid, step_qids, clock_id, "item",
                                       limit, True, True)
                else:
                    limit = timer.reading_practice_limit(rules, task_type, question_count=len(step_qids))
                    clock_id = _new_clock(plan, f"P:{gid}", limit, "item")
                    step = _build_step(section, 1, idx, task_type, gid, step_qids, clock_id, "item",
                                       limit, True, False)
                module_out["steps"].append(step)
                idx += 1

    plan["steps"].extend(module_out["steps"])
    plan["sections"].append({"type": section, "label": SECTION_LABELS.get(section, section),
                             "intro": {}, "modules": [module_out], "practice": True})


# --------------------------------------------------------------------- 创建

def create_attempt(conn, spec: Dict[str, Any]) -> Dict[str, Any]:
    timing = {
        "mode": spec.get("timing", {}).get("mode") or "strict",
        "show_clock": spec.get("timing", {}).get("show_clock", True),
        "pause_allowed": bool(spec.get("timing", {}).get("pause_allowed", False)),
        "preset": spec.get("timing", {}).get("preset") or "standard",
        "instant_feedback": bool(spec.get("timing", {}).get("instant_feedback", False)),
    }
    if timing["mode"] not in ("strict", "relaxed", "untimed"):
        raise EngineError("计时模式非法")
    if spec.get("mode") != "practice":
        timing["instant_feedback"] = False
    if timing["pause_allowed"] and spec.get("mode") != "practice":
        timing["pause_allowed"] = False

    rules = config.resolve_rules(conn, timing["preset"], spec.get("custom_overrides"))
    spec = dict(spec)
    spec["timing"] = timing
    plan = build_plan(conn, spec, rules)

    attempt_id = uuid.uuid4().hex
    now = db.now()
    objective_units = 0
    keyed_units = 0
    total_units = 0
    for qid in _plan_qids(plan):
        q = question_bank.get_question(conn, qid)
        if not q:
            continue
        total_units += q["unit_count"]
        if q["objective"]:
            objective_units += q["unit_count"]
            if q["keyed"]:
                keyed_units += q["unit_count"]

    with db.transaction(conn):
        conn.execute(
            "INSERT INTO attempts(id, mode, exam_id, title, section_type, plan_json, rules_json, "
            "timing_json, status, current_json, started_at, updated_at, total_units, objective_units, "
            "keyed_units, meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (attempt_id, plan["mode"], spec.get("exam_id"), plan["title"],
             (plan["sections"][0]["type"] if plan["sections"] else None),
             json.dumps(plan, ensure_ascii=False), json.dumps(rules, ensure_ascii=False),
             json.dumps(timing, ensure_ascii=False), "active",
             json.dumps({"pos": 0, "entered": False}), now, now,
             total_units, objective_units, keyed_units,
             json.dumps({"spec": spec}, ensure_ascii=False)),
        )
    return get_state(conn, attempt_id)


def _plan_qids(plan: Dict[str, Any]) -> List[str]:
    out: List[str] = []
    for step in plan["steps"]:
        out.extend(step["qids"])
    return out


# --------------------------------------------------------------------- 读取

def _attempt_row(conn, attempt_id: str):
    row = db.row(conn, "SELECT * FROM attempts WHERE id = ?", (attempt_id,))
    if not row:
        raise EngineError("作答记录不存在", 404)
    return row


def _load(conn, attempt_id: str) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    row = _attempt_row(conn, attempt_id)
    return (dict(row), json.loads(row["plan_json"]), json.loads(row["timing_json"]))


def _step_progress(conn, attempt_id: str) -> Dict[str, Dict[str, Any]]:
    out = {}
    for row in db.rows(conn, "SELECT * FROM attempt_steps WHERE attempt_id = ? AND sid LIKE 's:%'",
                       (attempt_id,)):
        out[row["sid"][2:]] = dict(row)
    return out


def _clocks(conn, attempt_id: str) -> Dict[str, Dict[str, Any]]:
    out = {}
    for row in db.rows(conn, "SELECT * FROM attempt_steps WHERE attempt_id = ? AND sid LIKE 'c:%'",
                       (attempt_id,)):
        out[row["sid"][2:]] = dict(row)
    return out


def _media_flags(conn, attempt_id: str) -> Dict[str, bool]:
    return {row["sid"][2:]: bool(row["media_played"]) for row in db.rows(
        conn, "SELECT sid, media_played FROM attempt_steps WHERE attempt_id = ? AND sid LIKE 'm:%'",
        (attempt_id,))}


def get_state(conn, attempt_id: str) -> Dict[str, Any]:
    attempt, plan, timing = _load(conn, attempt_id)
    if attempt["status"] == "active":
        _enforce_timeouts(conn, attempt, plan, timing)
        attempt, plan, timing = _load(conn, attempt_id)

    current = json.loads(attempt["current_json"] or "{}")
    pos = int(current.get("pos") or 0)
    pos = max(0, min(pos, plan["total_steps"] - 1))
    step = plan["steps"][pos]
    clocks = _clocks(conn, attempt_id)
    progress = _step_progress(conn, attempt_id)
    media = _media_flags(conn, attempt_id)

    now = db.now()
    steps_out = []
    for s in plan["steps"]:
        entry = {k: s[k] for k in ("sid", "section", "module", "module_key", "task_type", "group_id",
                                   "qids", "clock_id", "clock_kind", "limit", "nav_back", "nav_jump",
                                   "needs_media", "pos")}
        for extra in ("first_in_group", "question_index", "question_total", "record_seconds", "block", "media_key"):
            if extra in s:
                entry[extra] = s[extra]
        row = progress.get(s["sid"])
        entry["status"] = (row or {}).get("status", "pending")
        entry["can_jump"] = _can_jump(plan, step, s, progress)
        steps_out.append(entry)

    entered_modules = {s["module_key"] for s in plan["steps"]
                       if (progress.get(s["sid"]) or {}).get("status") in ("active", "done", "locked")}
    current_module = step["module_key"]
    entered_modules.add(current_module)

    items: Dict[str, Any] = {}
    groups: Dict[str, Any] = {}
    for s in plan["steps"]:
        if s["module_key"] not in entered_modules and s["sid"] != step["sid"]:
            continue
        for qid in s["qids"]:
            q = question_bank.get_question(conn, qid)
            if not q:
                continue
            items[qid] = _public_item(q, practice=plan.get("practice", False))
            if s["group_id"] not in groups:
                g = question_bank.get_group(conn, s["group_id"])
                if g:
                    g.pop("solution", None)
                    groups[s["group_id"]] = g

    for qid, origin in question_bank.question_origins(conn, items).items():
        items[qid]["origin"] = origin

    answers = {}
    reveal = bool(plan.get("practice") and timing.get("instant_feedback"))
    for row in db.rows(conn, "SELECT question_id, payload_json, status, is_correct, units_correct, "
                             "units_total, detail_json, updated_at FROM attempt_answers "
                             "WHERE attempt_id = ?", (attempt_id,)):
        entry = {
            "payload": json.loads(row["payload_json"]),
            "status": row["status"],
            "units_total": row["units_total"],
            "updated_at": row["updated_at"],
        }
        if reveal and row["detail_json"]:
            entry.update(graded=True, correct=bool(row["is_correct"]),
                         units_correct=row["units_correct"], detail=json.loads(row["detail_json"]))
        answers[row["question_id"]] = entry

    return {
        "attempt": {
            "id": attempt["id"], "mode": attempt["mode"], "status": attempt["status"],
            "title": attempt["title"], "exam_id": attempt["exam_id"],
            "started_at": attempt["started_at"], "submitted_at": attempt["submitted_at"],
            "elapsed_ms": attempt["elapsed_ms"],
            "total_units": attempt["total_units"], "objective_units": attempt["objective_units"],
            "keyed_units": attempt["keyed_units"],
        },
        "timing": timing,
        "practice": plan.get("practice", False),
        "sections": [{"type": s["type"], "label": s["label"], "intro": s.get("intro") or {},
                      "modules": [{"index": m["index"], "label": m["label"], "key": m["key"],
                                   "limit": m.get("limit"), "clock_kind": m.get("clock_kind"),
                                   "steps": [st["sid"] for st in m["steps"]]}
                                  for m in s["modules"]]}
                     for s in plan["sections"]],
        "steps": steps_out,
        "current": {
            "pos": pos,
            "sid": step["sid"],
            "section": step["section"],
            "module": step["module"],
            "module_key": step["module_key"],
            "entered": bool(current.get("entered")),
            "clock": {**timer.clock_payload(clocks.get(step["clock_id"]), now),
                      "limit_ms": step["limit"] * 1000 if timing["mode"] != "untimed" and step["limit"] else None},
            "server_ms": int(now * 1000),
        },
        "items": items,
        "groups": groups,
        "answers": answers,
        "media_played": media,
        "marks": json.loads(attempt["meta_json"] or "{}").get("marks") or [],
        "counts": {
            "steps": plan["total_steps"],
            "answered": sum(1 for a in answers.values() if a["status"] != "empty"),
        },
    }


def _public_item(q: Dict[str, Any], practice: bool) -> Dict[str, Any]:
    item = {
        "qid": q["id"], "group_id": q["group_id"], "task_type": q["task_type"],
        "section": q["section_type"], "module": q["module_index"], "order": q["order_index"],
        "render": q["render"], "media": q["media"], "unit_count": q["unit_count"],
        "keyed": q["keyed"], "objective": q["objective"],
        "group_exam_id": q["exam_id"],
    }
    if practice and not q["keyed"] and q["objective"]:
        item["key_missing"] = True
    return item


# --------------------------------------------------------------------- 事件

def _log_event(conn, attempt_id: str, idem_key: str, etype: str, payload: Any,
               result: Any) -> None:
    conn.execute(
        "INSERT OR IGNORE INTO attempt_events(attempt_id, idem_key, type, payload_json, result_json, ts) "
        "VALUES(?,?,?,?,?,?)",
        (attempt_id, idem_key, etype, json.dumps(payload, ensure_ascii=False),
         json.dumps(result, ensure_ascii=False), db.now()),
    )


def _cached_event(conn, attempt_id: str, idem_key: str) -> Optional[Any]:
    row = db.row(conn, "SELECT result_json FROM attempt_events WHERE attempt_id = ? AND idem_key = ?",
                 (attempt_id, idem_key))
    if not row:
        return None
    return json.loads(row["result_json"]) if row["result_json"] else {}


def dispatch_event(conn, attempt_id: str, etype: str, payload: Dict[str, Any],
                   idem_key: Optional[str] = None) -> Dict[str, Any]:
    idem_key = idem_key or f"{etype}:{uuid.uuid4().hex}"
    with db.transaction(conn):
        cached = _cached_event(conn, attempt_id, idem_key)
        if cached is not None:
            result = cached
        else:
            result = _apply_event(conn, attempt_id, etype, payload, idem_key)
    return {"cached": cached is not None, "state": get_state(conn, attempt_id), "result": result}


def _apply_event(conn, attempt_id, etype, payload, idem_key):
    attempt, plan, timing = _load(conn, attempt_id)
    if attempt["status"] != "active":
        raise EngineError("本次作答已结束", 409)
    handler = _EVENTS.get(etype)
    if not handler:
        raise EngineError(f"未知事件 {etype}")
    _, step = _current_step(attempt, plan)
    if payload.get("expected_sid", step["sid"]) != step["sid"]:
        return {"ignored": True, "reason": "stale_step"}
    clock = timer.get_clock(conn, attempt_id, step["clock_id"])
    if timing["mode"] == "strict" and clock and clock["status"] == "active" and timer.is_expired(clock):
        result = _resolve_expiry(conn, attempt, plan, timing, step["sid"])
    elif clock and clock.get("paused_at") and etype not in ("resume", "submit", "timing"):
        raise EngineError("请先恢复作答", 409)
    else:
        result = handler(conn, attempt, plan, timing, payload)
    _log_event(conn, attempt_id, idem_key, etype, payload, result)
    conn.execute("UPDATE attempts SET updated_at = ? WHERE id = ?", (db.now(), attempt_id))
    return result


def _current_step(attempt: Dict[str, Any], plan: Dict[str, Any]) -> Tuple[int, Dict[str, Any]]:
    current = json.loads(attempt["current_json"] or "{}")
    pos = int(current.get("pos") or 0)
    pos = max(0, min(pos, plan["total_steps"] - 1))
    return pos, plan["steps"][pos]


def _set_pos(conn, attempt_id: str, pos: int, entered: bool = True) -> None:
    conn.execute("UPDATE attempts SET current_json = ?, updated_at = ? WHERE id = ?",
                 (json.dumps({"pos": pos, "entered": entered}), db.now(), attempt_id))


def _step_row(conn, attempt_id: str, sid: str) -> Optional[Dict[str, Any]]:
    row = db.row(conn, "SELECT * FROM attempt_steps WHERE attempt_id = ? AND sid = ?",
                 (attempt_id, timer.step_sid(sid)))
    return dict(row) if row else None


def _touch_step(conn, attempt_id: str, sid: str, status: str = "active",
                now: Optional[float] = None) -> Dict[str, Any]:
    now = db.now() if now is None else now
    row = _step_row(conn, attempt_id, sid)
    if row is None:
        conn.execute(
            "INSERT INTO attempt_steps(attempt_id, sid, status, started_at, elapsed_ms) VALUES(?,?,?,?,0)",
            (attempt_id, timer.step_sid(sid), status, now),
        )
    elif status == "active" and row["status"] == "pending":
        conn.execute("UPDATE attempt_steps SET status='active', started_at=? WHERE attempt_id=? AND sid=?",
                     (now, attempt_id, timer.step_sid(sid)))
    elif status == "done" and row["status"] != "locked":
        elapsed = 0
        if row.get("started_at"):
            elapsed = int((now - row["started_at"]) * 1000)
        conn.execute(
            "UPDATE attempt_steps SET status='done', ended_at=?, elapsed_ms=? WHERE attempt_id=? AND sid=?",
            (now, max(0, elapsed), attempt_id, timer.step_sid(sid)))
    elif status == "locked":
        conn.execute("UPDATE attempt_steps SET status='locked', ended_at=? WHERE attempt_id=? AND sid=?",
                     (now, attempt_id, timer.step_sid(sid)))
    return _step_row(conn, attempt_id, sid) or {}


def _start_step_clock(conn, attempt, plan, timing, step, autostart):
    limit = None if timing["mode"] == "untimed" else plan["clocks"][step["clock_id"]]["limit"]
    timer.ensure_clock(conn, attempt["id"], step["clock_id"], limit, autostart=autostart)


def _ev_start(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    current = json.loads(attempt["current_json"] or "{}")
    if current.get("entered"):
        return {"entered": True, "pos": pos}
    _touch_step(conn, attempt["id"], step["sid"], "active")
    autostart = not step.get("needs_media") and step["clock_kind"] != "record"
    _start_step_clock(conn, attempt, plan, timing, step, autostart)
    _set_pos(conn, attempt["id"], pos, True)
    return {"entered": True, "pos": pos, "clock_started": autostart}


def _ev_step_enter(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    target = payload.get("pos")
    if target is not None:
        target = int(target)
        if target < 0 or target >= plan["total_steps"]:
            raise EngineError("目标位置非法")
        if not _can_jump(plan, step, plan["steps"][target], _step_progress(conn, attempt["id"])):
            raise EngineError("该题位于已锁定的范围，或当前题型要求顺序作答", 409)
        _go_to(conn, attempt, plan, timing, target)
        return {"pos": target}
    _touch_step(conn, attempt["id"], step["sid"], "active")
    autostart = not step.get("needs_media") and step["clock_kind"] != "record"
    _start_step_clock(conn, attempt, plan, timing, step, autostart)
    _set_pos(conn, attempt["id"], pos, True)
    return {"pos": pos, "clock_started": autostart}


def _can_jump(plan, current, target, progress):
    if current["module_key"] != target["module_key"]:
        return False
    if (progress.get(target["sid"]) or {}).get("status") == "locked":
        return False
    return (current["sid"] == target["sid"] or plan["practice"]
            or current["section"] == "READING"
            or (current.get("block") == "build_sentence" and current["clock_id"] == target["clock_id"]))


def _go_to(conn, attempt, plan, timing, target_pos):
    pos, step = _current_step(attempt, plan)
    target = plan["steps"][target_pos]
    if pos != target_pos:
        if (_step_row(conn, attempt["id"], step["sid"]) or {}).get("status") != "locked":
            _touch_step(conn, attempt["id"], step["sid"], "done")
        if step["clock_id"] != target["clock_id"]:
            if plan["practice"]:
                timer.pause_clock(conn, attempt["id"], step["clock_id"])
            else:
                timer.stop_clock(conn, attempt["id"], step["clock_id"])
    if target["module_key"] != step["module_key"]:
        _set_pos(conn, attempt["id"], target_pos, False)
        return {"pos": target_pos, "intro": True}
    _touch_step(conn, attempt["id"], target["sid"], "active")
    played = _media_flags(conn, attempt["id"])
    shared_finished = target["section"] == "LISTENING" and played.get(target.get("media_key", target["group_id"]))
    autostart = not target["needs_media"] or shared_finished
    _start_step_clock(conn, attempt, plan, timing, target, autostart)
    timer.resume_clock(conn, attempt["id"], target["clock_id"])
    _set_pos(conn, attempt["id"], target_pos, True)
    return {"pos": target_pos}


def _next_pos(conn, attempt, plan, pos):
    progress = _step_progress(conn, attempt["id"]) if plan["practice"] else {}
    return next((s["pos"] for s in plan["steps"][pos + 1:]
                 if (progress.get(s["sid"]) or {}).get("status") != "locked"), None)


def _ev_next(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    nxt_pos = _next_pos(conn, attempt, plan, pos)
    if nxt_pos is None:
        _touch_step(conn, attempt["id"], step["sid"], "done")
        return submit_attempt(conn, attempt["id"], reason="finished", _in_tx=True)
    nxt = plan["steps"][nxt_pos]
    if nxt["module_key"] != step["module_key"]:
        # 当前是模块最后一步：先提交模块再进入下一模块说明页
        return _ev_module_submit(conn, attempt, plan, timing, {"module_key": step["module_key"]})
    _go_to(conn, attempt, plan, timing, nxt_pos)
    return {"pos": nxt_pos}


def _ev_media_play(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    gid = step.get("media_key", step["group_id"])
    conn.execute(
        "INSERT INTO attempt_steps(attempt_id, sid, status, media_played, elapsed_ms) VALUES(?,?,?,?,0) "
        "ON CONFLICT(attempt_id, sid) DO UPDATE SET media_played = 1",
        (attempt["id"], "m:" + gid, "active", 1),
    )
    return {"group_id": gid, "played": True}


def _ev_media_ended(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    sid = payload.get("sid") or step["sid"]
    if sid != step["sid"]:
        return {"ignored": True, "reason": "stale_step"}
    _start_step_clock(conn, attempt, plan, timing, step, True)
    _touch_step(conn, attempt["id"], step["sid"], "active")
    if step["section"] == "LISTENING":
        _ev_media_play(conn, attempt, plan, timing, {"group_id": step["group_id"]})
    return {"clock_started": True, "pos": pos}


def _ev_recording_start(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    sid = payload.get("sid") or step["sid"]
    if sid != step["sid"]:
        return {"ignored": True, "reason": "stale_step"}
    _start_step_clock(conn, attempt, plan, timing, step, True)
    return {"clock_started": True, "pos": pos, "record_seconds": step.get("record_seconds")}


def _ev_item_timeout(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    # Expiry is checked against the server clock before every event.
    return {"ignored": True, "reason": "time_remaining"}


def _resolve_expiry(conn, attempt, plan, timing, sid: Optional[str] = None) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    if sid and sid != step["sid"]:
        return {"ignored": True, "reason": "stale_step"}
    _touch_step(conn, attempt["id"], step["sid"], "locked")
    clock = timer.get_clock(conn, attempt["id"], step["clock_id"])
    timer.stop_clock(conn, attempt["id"], step["clock_id"], now=clock["deadline_at"])
    if step["clock_kind"] == "module":
        return _ev_module_submit(conn, attempt, plan, timing, {"module_key": step["module_key"]})
    if step["clock_kind"] == "block":
        # 组句/任务时间到：锁定整块（同 block_key 的所有步），进入下一块或下一题
        for s in plan["steps"]:
            if s.get("block_key") == step.get("block_key") and s["pos"] != step["pos"]:
                row = _step_row(conn, attempt["id"], s["sid"])
                if not row or row["status"] in ("pending", "active"):
                    _touch_step(conn, attempt["id"], s["sid"], "locked")
                timer.stop_clock(conn, attempt["id"], s["clock_id"])
        return _advance_after_block(conn, attempt, plan, timing, step)
    nxt = _next_pos(conn, attempt, plan, pos)
    if nxt is None:
        return submit_attempt(conn, attempt["id"], reason="timeout", _in_tx=True)
    _go_to(conn, attempt, plan, timing, nxt)
    return {"pos": nxt, "timeout": True}


def _advance_after_block(conn, attempt, plan, timing, step) -> Dict[str, Any]:
    # 进入本块之后的下一步（跳过同块的其余锁定步骤）
    nxt = None
    for s in plan["steps"]:
        if s["pos"] > step["pos"] and s.get("block_key") != step.get("block_key"):
            nxt = s
            break
    if nxt is None:
        return submit_attempt(conn, attempt["id"], reason="timeout", _in_tx=True)
    _go_to(conn, attempt, plan, timing, nxt["pos"])
    return {"pos": nxt["pos"], "timeout": True}


def _ev_module_submit(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    pos, step = _current_step(attempt, plan)
    module_key = payload.get("module_key") or step["module_key"]
    if module_key != step["module_key"]:
        raise EngineError("只能提交当前模块", 409)
    for s in plan["steps"]:
        if s["module_key"] == module_key:
            row = _step_row(conn, attempt["id"], s["sid"])
            if not row or row["status"] in ("pending", "active"):
                _touch_step(conn, attempt["id"], s["sid"], "locked")
            timer.stop_clock(conn, attempt["id"], s["clock_id"])
    # 跳到当前模块之后第一个其它模块的第一步（不能回绕到已完成模块）
    nxt = None
    for s in plan["steps"]:
        if s["module_key"] != module_key and s["pos"] > step["pos"]:
            nxt = s
            break
    if nxt is None:
        return submit_attempt(conn, attempt["id"], reason="section_finished", _in_tx=True)
    _go_to(conn, attempt, plan, timing, nxt["pos"])
    return {"pos": nxt["pos"], "module_submitted": module_key}


def _ev_pause(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    if not timing.get("pause_allowed"):
        raise EngineError("当前模式不允许暂停", 409)
    pos, step = _current_step(attempt, plan)
    timer.pause_clock(conn, attempt["id"], step["clock_id"])
    return {"paused": True}


def _ev_resume(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    if not timing.get("pause_allowed"):
        raise EngineError("当前模式不允许暂停", 409)
    pos, step = _current_step(attempt, plan)
    timer.resume_clock(conn, attempt["id"], step["clock_id"])
    return {"paused": False}


def _restore_plan_limits(plan, rules):
    """Old untimed plans omitted the limits. Reconstruct them from their saved rules."""
    for section in plan["sections"]:
        for module in section["modules"]:
            steps = module["steps"]
            for step in steps:
                cid = step["clock_id"]
                limit = plan["clocks"][cid]["limit"]
                if limit is None:
                    task = step["task_type"]
                    if step["section"] == "READING":
                        limit = (timer.reading_practice_limit(rules, task, question_count=len(step["qids"])) if plan["practice"] else
                                 timer.reading_module_limit(rules, module["index"], sum(len(s["qids"]) for s in steps)))
                    elif step["section"] == "LISTENING":
                        limit = timer.listening_limit(rules, task)
                    elif step["section"] == "WRITING":
                        limit = timer.writing_block_limit(rules, task, sum(s["clock_id"] == cid for s in steps))
                    else:
                        limit = step["record_seconds"]
                    plan["clocks"][cid]["limit"] = limit
                step["limit"] = limit
            if steps and steps[0]["clock_kind"] in ("module", "block"):
                module["limit"] = steps[0]["limit"]
    for step in plan["steps"]:
        step["limit"] = plan["clocks"][step["clock_id"]]["limit"]


def _ev_timing(conn, attempt, plan, timing, payload):
    mode = payload.get("mode", timing["mode"])
    if mode not in ("strict", "relaxed", "untimed"):
        raise EngineError("请选择有效的计时模式")
    if mode != timing["mode"]:
        if any(c["limit"] is None for c in plan["clocks"].values()):
            _restore_plan_limits(plan, json.loads(attempt["rules_json"]))
            conn.execute("UPDATE attempts SET plan_json=? WHERE id=?",
                         (json.dumps(plan, ensure_ascii=False), attempt["id"]))
        if "untimed" in (mode, timing["mode"]):
            for cid, clock in _clocks(conn, attempt["id"]).items():
                if clock["status"] == "active":
                    timer.switch_limit(conn, attempt["id"], cid, clock,
                                       None if mode == "untimed" else plan["clocks"][cid]["limit"])
        timing["mode"] = mode
    if "show_clock" in payload:
        timing["show_clock"] = bool(payload["show_clock"])
    conn.execute("UPDATE attempts SET timing_json=? WHERE id=?", (json.dumps(timing), attempt["id"]))
    return {"mode": mode}


def _ev_submit(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    return submit_attempt(conn, attempt["id"], reason=payload.get("reason") or "manual", _in_tx=True)


def _ev_mark(conn, attempt, plan, timing, payload) -> Dict[str, Any]:
    """标记/取消标记（Review 用），存于 attempt_steps.extra_json 的 markers。"""
    sid = payload.get("sid")
    if sid != _current_step(attempt, plan)[1]["sid"]:
        raise EngineError("只能标记当前题组", 409)
    meta = json.loads(attempt["meta_json"] or "{}")
    marks = set(meta.get("marks") or [])
    if sid in marks:
        marks.discard(sid)
        flag = False
    else:
        marks.add(sid)
        flag = True
    meta["marks"] = sorted(marks)
    conn.execute("UPDATE attempts SET meta_json = ? WHERE id = ?",
                 (json.dumps(meta, ensure_ascii=False), attempt["id"]))
    return {"marked": flag, "marks": meta["marks"]}


_EVENTS = {
    "start": _ev_start,
    "step_enter": _ev_step_enter,
    "next": _ev_next,
    "media_play": _ev_media_play,
    "media_ended": _ev_media_ended,
    "recording_start": _ev_recording_start,
    "item_timeout": _ev_item_timeout,
    "module_submit": _ev_module_submit,
    "pause": _ev_pause,
    "resume": _ev_resume,
    "submit": _ev_submit,
    "mark": _ev_mark,
    "timing": _ev_timing,
}


def _enforce_timeouts(conn, attempt, plan, timing) -> None:
    if timing.get("mode") != "strict":
        return
    _, step = _current_step(attempt, plan)
    if not timer.is_expired(timer.get_clock(conn, attempt["id"], step["clock_id"])):
        return
    with db.transaction(conn):
        attempt, plan, timing = _load(conn, attempt["id"])
        _, step = _current_step(attempt, plan)
        clock = timer.get_clock(conn, attempt["id"], step["clock_id"])
        if (attempt["status"] == "active" and timing["mode"] == "strict" and clock
                and clock["status"] == "active" and timer.is_expired(clock)):
            _resolve_expiry(conn, attempt, plan, timing, step["sid"])


# --------------------------------------------------------------------- 作答

def save_answer(conn, attempt_id: str, question_id: str, payload: Dict[str, Any],
                seq: int = 0, idem_key: Optional[str] = None) -> Dict[str, Any]:
    with db.transaction(conn):
        attempt, plan, timing = _load(conn, attempt_id)
        if attempt["status"] != "active":
            raise EngineError("本次作答已结束", 409)

        sid = _find_step_for(plan, question_id)
        if sid is None:
            raise EngineError("该题不属于本次作答", 400)
        step = next(s for s in plan["steps"] if s["sid"] == sid)
        if step["sid"] != _current_step(attempt, plan)[1]["sid"]:
            raise EngineError("只能保存当前题目的作答", 409)
        clock = timer.get_clock(conn, attempt_id, step["clock_id"])
        if clock and clock.get("paused_at"):
            raise EngineError("请先恢复作答", 409)
        if timing.get("mode") == "strict":
            if timer.is_expired(clock):
                raise EngineError("作答时间已结束", 409)

        q = question_bank.get_question(conn, question_id)
        if not q:
            raise EngineError("题目不存在", 404)
        key = question_bank.get_answer_key(conn, question_id)
        result = grading.grade_question(q, payload, key)
        answered = grading.is_answered(q["task_type"], payload)
        graded = answered and result["status"] == "graded"
        status = "empty" if not answered else (
            "unkeyed" if result["status"] == "unkeyed" else (
                "subjective" if result["status"] == "subjective" else "answered"))
        clock = timer.get_clock(conn, attempt_id, step["clock_id"])
        spent = timer.elapsed_ms(clock) if step["clock_kind"] in ("item", "record", "task") else 0

        now = db.now()
        conn.execute(
            "INSERT INTO attempt_answers(attempt_id, question_id, payload_json, seq, status, graded, "
            "is_correct, units_total, units_correct, detail_json, time_spent_ms, answered_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(attempt_id, question_id) DO UPDATE SET payload_json=excluded.payload_json, "
            "seq=excluded.seq, status=excluded.status, graded=excluded.graded, "
            "is_correct=excluded.is_correct, units_correct=excluded.units_correct, "
            "detail_json=excluded.detail_json, "
            "time_spent_ms=excluded.time_spent_ms, updated_at=excluded.updated_at "
            "WHERE excluded.seq=0 OR excluded.seq >= attempt_answers.seq",
            (attempt_id, question_id, json.dumps(payload, ensure_ascii=False), int(seq), status,
             int(graded),
             (1 if result.get("correct") else 0) if graded else None,
             result["units_total"], result["units_correct"],
             json.dumps(result.get("detail"), ensure_ascii=False) if graded else None,
             int(max(spent, 0)), now, now),
        )
        if idem_key:
            _log_event(conn, attempt_id, "answer:" + idem_key, "answer",
                       {"question_id": question_id}, {"saved": True})
        conn.execute("UPDATE attempts SET updated_at = ? WHERE id = ?", (now, attempt_id))

    out = {"saved": True, "status": status, "graded": graded}
    if plan["practice"] and timing.get("instant_feedback") and graded:
        out["correct"] = bool(result.get("correct"))
        out["units_correct"] = result["units_correct"]
        out["units_total"] = result["units_total"]
        out["detail"] = result.get("detail")
        reference = key if isinstance(key, dict) else {"answer": key}
        out["solution"] = {**(q["solution"] or {}), **reference}
    return out


def _find_step_for(plan: Dict[str, Any], question_id: str) -> Optional[str]:
    for step in plan["steps"]:
        if question_id in step["qids"]:
            return step["sid"]
    return None


# --------------------------------------------------------------------- 交卷 / 报告

def submit_attempt(conn, attempt_id: str, reason: str = "manual",
                   _in_tx: bool = False) -> Dict[str, Any]:
    attempt = dict(_attempt_row(conn, attempt_id))
    if attempt["status"] == "submitted":
        return {"already_submitted": True, "attempt_id": attempt_id}

    def _do() -> Dict[str, Any]:
        now = db.now()
        rows = db.rows(conn, "SELECT * FROM attempt_answers WHERE attempt_id = ?", (attempt_id,))
        keys, keyed_units = question_bank.snapshot_keys(conn, json.loads(attempt["plan_json"]))
        correct_units = 0
        for row in rows:
            qid = row["question_id"]
            if qid not in keys or row["status"] == "empty":
                continue
            q = question_bank.get_question(conn, qid)
            grade = grading.grade_question(q, json.loads(row["payload_json"]), keys[qid])
            correct_units += grade["units_correct"]
            conn.execute("UPDATE attempt_answers SET status='answered',graded=1,is_correct=?,"
                         "units_correct=?,units_total=?,detail_json=? WHERE attempt_id=? AND question_id=?",
                         (int(grade["correct"]), grade["units_correct"], grade["units_total"],
                          json.dumps(grade["detail"]), attempt_id, qid))
        for row in db.rows(conn, "SELECT sid FROM attempt_steps WHERE attempt_id = ? AND sid LIKE 'c:%' "
                                 "AND status = 'active'", (attempt_id,)):
            timer.stop_clock(conn, attempt_id, row["sid"][2:], now)
        elapsed = timer.total_elapsed_ms(conn, attempt_id)
        conn.execute(
            "UPDATE attempts SET status='submitted', submitted_at=?, updated_at=?, correct_units=?, "
            "elapsed_ms=?, keyed_units=?, meta_json=? WHERE id = ? AND status='active'",
            (now, now, correct_units, elapsed, keyed_units,
             json.dumps(_merge_meta(attempt["meta_json"], {"submit_reason": reason, "scoring_keys": keys}),
                        ensure_ascii=False), attempt_id),
        )
        _record_mistakes(conn, attempt_id)
        return {"submitted": True, "attempt_id": attempt_id, "reason": reason}

    if _in_tx:
        return _do()
    with db.transaction(conn):
        return _do()


def _merge_meta(raw: Optional[str], patch: Dict[str, Any]) -> Dict[str, Any]:
    meta = json.loads(raw or "{}")
    meta.update(patch)
    return meta


def _record_mistakes(conn, attempt_id: str) -> None:
    attempt = dict(_attempt_row(conn, attempt_id))
    meta = json.loads(attempt["meta_json"] or "{}")
    if meta.get("mistakes_recorded"):
        return
    now = db.now()
    for row in db.rows(conn, "SELECT * FROM attempt_answers WHERE attempt_id = ? AND graded = 1 AND status != 'empty'",
                       (attempt_id,)):
        q = question_bank.get_question(conn, row["question_id"])
        if not q or not q["objective"] or not q["keyed"]:
            continue
        qid = row["question_id"]
        existing = db.row(conn, "SELECT * FROM mistakes WHERE question_id = ?", (qid,))
        if row["is_correct"]:
            if existing:
                conn.execute(
                    "UPDATE mistakes SET right_count = right_count + 1, last_practiced_at = ? WHERE question_id = ?",
                    (now, qid))
        else:
            if existing:
                conn.execute(
                    "UPDATE mistakes SET wrong_count = wrong_count + 1, last_practiced_at = ?, "
                    "last_answer_json = ? WHERE question_id = ?",
                    (now, row["payload_json"], qid))
            else:
                conn.execute(
                    "INSERT INTO mistakes(question_id, wrong_count, right_count, last_practiced_at, "
                    "last_answer_json, created_at) VALUES(?,?,?,?,?,?)",
                    (qid, 1, 0, now, row["payload_json"], now))
    conn.execute("UPDATE attempts SET meta_json = ? WHERE id = ?",
                 (json.dumps(_merge_meta(attempt["meta_json"], {"mistakes_recorded": True}),
                             ensure_ascii=False), attempt_id))


def get_report(conn, attempt_id: str) -> Dict[str, Any]:
    attempt = dict(_attempt_row(conn, attempt_id))
    plan = json.loads(attempt["plan_json"])
    rules = json.loads(attempt["rules_json"])
    timing = json.loads(attempt["timing_json"])
    if attempt["status"] != "submitted":
        raise EngineError("尚未交卷，无法生成成绩报告", 409)

    answers = {row["question_id"]: dict(row) for row in db.rows(
        conn, "SELECT * FROM attempt_answers WHERE attempt_id = ?", (attempt_id,))}
    meta = json.loads(attempt["meta_json"] or "{}")
    marks = set(meta.get("marks") or [])
    keys = meta.get("scoring_keys")
    if keys is None:
        keys, _ = question_bank.snapshot_keys(conn, plan)
    items, by_task, by_section = [], {}, {}
    totals = {"units": 0, "objective_units": 0, "keyed_units": 0, "subjective_units": 0,
              "answered": 0, "objective_answered": 0, "correct": 0, "wrong": 0,
              "unanswered": 0, "unkeyed": 0, "flat_correct": 0, "flat_wrong": 0,
              "flat_unkeyed": 0, "flat_unanswered": 0}
    origins = question_bank.question_origins(conn, (qid for step in plan["steps"] for qid in step["qids"]))
    for step in plan["steps"]:
        for qid in step["qids"]:
            q = question_bank.get_question(conn, qid)
            if not q:
                continue
            ans = answers.get(qid)
            key = keys.get(qid)
            unit_total = q["unit_count"]
            is_obj = q["objective"]
            keyed = key is not None
            payload = json.loads(ans["payload_json"]) if ans else None
            answered = bool(ans and ans["status"] != "empty")
            correct_units = ans["units_correct"] if answered and ans["graded"] and keyed else 0
            missed = unit_total - correct_units if keyed and answered else 0
            totals["units"] += unit_total
            totals["answered"] += int(answered)
            totals["flat_unanswered"] += int(not answered)
            totals["unanswered"] += unit_total if not answered else 0
            totals["objective_units" if is_obj else "subjective_units"] += unit_total
            totals["objective_answered"] += int(is_obj and answered)
            totals["keyed_units"] += unit_total if keyed else 0
            totals["correct"] += correct_units
            totals["wrong"] += missed
            totals["unkeyed"] += unit_total if is_obj and not keyed else 0
            totals["flat_unkeyed"] += int(is_obj and not keyed)
            if answered and keyed:
                totals["flat_correct" if correct_units == unit_total else "flat_wrong"] += 1

            task = q["task_type"]
            section = q["section_type"]
            task_bucket = by_task.setdefault(task, question_bank.task_type_label(task))
            section_bucket = by_section.setdefault(section, {"section": section, "label": SECTION_LABELS[section]})
            for bucket in (task_bucket, section_bucket):
                increments = {
                    "questions": 1, "units": unit_total, "answered": int(answered),
                    "objective_units": unit_total if is_obj else 0, "keyed_units": unit_total if keyed else 0,
                    "unkeyed_units": unit_total if is_obj and not keyed else 0,
                    "subjective_units": 0 if is_obj else unit_total, "subjective": int(not is_obj),
                    "keyed": int(keyed), "correct_units": correct_units, "wrong_units": missed,
                    "unanswered_units": 0 if answered else unit_total, "time_ms": ans["time_spent_ms"] if ans else 0,
                }
                for field, value in increments.items():
                    bucket[field] = bucket.get(field, 0) + value

            items.append({
                "qid": qid, "task_type": q["task_type"], "origin": origins.get(qid),
                "bookmarked": bool(db.row(conn,"SELECT 1 FROM bookmarks WHERE question_id=?", (qid,))),
                "label_en": question_bank.TASK_TYPE_MAP.get(q["task_type"], {}).get("en", ""),
                "section": q["section_type"], "module": q["module_index"],
                "sid": step["sid"], "marked": step["sid"] in marks,
                "render": q["render"], "media": q["media"], "solution": q["solution"],
                "group_id": q["group_id"], "group": _group_public(conn, q["group_id"]),
                "unit_total": unit_total, "objective": is_obj, "keyed": keyed,
                "payload": payload, "answered": answered,
                "correct": (bool(ans["is_correct"]) if ans and ans["is_correct"] is not None else None),
                "units_correct": correct_units,
                "status": (ans["status"] if ans else "empty"),
                "time_ms": int(ans["time_spent_ms"] or 0) if ans else 0,
                "answer_key": _public_key(key, q),
            })

    for bucket in by_task.values():
        denom = bucket["keyed_units"]
        bucket["accuracy"] = (bucket["correct_units"] / denom) if denom else None
        bucket["avg_time_ms"] = int(bucket["time_ms"] / bucket["questions"]) if bucket["questions"] else 0
    for sec in by_section.values():
        denom = sec["keyed_units"]
        sec["accuracy"] = (sec["correct_units"] / denom) if denom else None

    denom = totals["keyed_units"]
    totals["accuracy"] = (totals["correct"] / denom) if denom else None
    totals["question_count"] = len(items)
    totals["elapsed_ms"] = attempt["elapsed_ms"]
    totals["avg_time_ms"] = int(attempt["elapsed_ms"] / max(1, totals["answered"]))

    return {
        "attempt": {
            "id": attempt["id"], "mode": attempt["mode"], "title": attempt["title"],
            "exam_id": attempt["exam_id"], "status": attempt["status"],
            "started_at": attempt["started_at"], "submitted_at": attempt["submitted_at"],
            "elapsed_ms": attempt["elapsed_ms"], "timing": timing,
        },
        "summary": totals,
        "by_section": sorted(by_section.values(), key=lambda x: SECTION_ORDER.index(x["section"])
                             if x["section"] in SECTION_ORDER else 99),
        "by_task": sorted(by_task.values(), key=lambda x: (x["section"], x["task_type"])),
        "items": items,
        "sections": [{"type": s["type"], "label": s["label"]} for s in plan["sections"]],
        "estimate": _estimate(totals, by_section, attempt),
        "rules_used": rules,
    }


def _group_public(conn, group_id: str) -> Dict[str, Any]:
    g = question_bank.get_group(conn, group_id)
    if not g:
        return {}
    return {"id": g["id"], "stimulus": g["stimulus"], "intro": g["intro"],
            "solution": g["solution"], "task_type": g["task_type"]}


def _public_key(key: Any, q: Dict[str, Any]) -> Any:
    """把答案键转成可读形式返回给复盘页。"""
    if not key:
        return None
    task = q["task_type"]
    if task == "complete_words":
        return {"blanks": [{"i": b["i"], "answers": b.get("answers") or []}
                           for b in key.get("blanks") or []]}
    if task == "build_sentence":
        return {"ordered": key.get("ordered") or []}
    return key


def _estimate(totals: Dict[str, Any], by_section: List[Dict[str, Any]], attempt: Dict[str, Any]) -> Dict[str, Any]:
    cfg = config.app_config().get("estimate_scale") or {}
    if not cfg.get("enabled", True):
        return {"enabled": False}
    accuracy = totals.get("accuracy")
    if accuracy is None:
        return {"enabled": True, "value": None, "note": "无有效客观题作答，无法估分"}
    bands = cfg.get("bands") or []
    value = 1.0
    for threshold, band in bands:
        if accuracy < threshold:
            value = float(band)
            break
    else:
        value = float(bands[-1][1]) if bands else 1.0
    return {
        "enabled": True,
        "value": value,
        "accuracy": round(accuracy, 4),
        "basis": "objective_accuracy",
        "note": cfg.get("note", ""),
    }


# --------------------------------------------------------------------- 历史

def list_attempts(conn, limit: int = 50, status: str = "") -> List[Dict[str, Any]]:
    sql = "SELECT * FROM attempts"
    params: List[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY started_at DESC LIMIT ?"
    params.append(limit)
    qids_by_attempt = {}
    out = []
    for row in db.rows(conn, sql, params):
        plan = json.loads(row["plan_json"])
        qids_by_attempt[row["id"]] = [qid for step in plan["steps"] for qid in step["qids"]]
        out.append({
            "id": row["id"], "mode": row["mode"], "title": row["title"],
            "exam_id": row["exam_id"], "status": row["status"],
            "started_at": row["started_at"], "submitted_at": row["submitted_at"],
            "elapsed_ms": row["elapsed_ms"], "total_units": row["total_units"],
            "objective_units": row["objective_units"], "keyed_units": row["keyed_units"],
            "correct_units": row["correct_units"],
            "task_types": sorted({s["task_type"] for s in plan["steps"]}),
            "accuracy": (row["correct_units"] / row["keyed_units"]) if row["keyed_units"] else None,
        })
    origins = question_bank.question_origins(conn, (qid for qids in qids_by_attempt.values() for qid in qids))
    def module_key(loc):
        return loc["exam_id"], loc["section"], loc["module"]

    for attempt in out:
        ranges = []
        locations = [origins[qid] for qid in qids_by_attempt[attempt["id"]] if qid in origins]
        for loc in sorted(locations, key=lambda loc: (*module_key(loc), loc["first"])):
            if ranges and module_key(ranges[-1]) == module_key(loc) and loc["first"] <= ranges[-1]["last"] + 1:
                ranges[-1]["last"] = max(ranges[-1]["last"], loc["last"])
            else:
                ranges.append(loc.copy())
        attempt["origins"] = ranges
    return out


def delete_attempt(conn, attempt_id: str) -> None:
    with db.transaction(conn):
        for table in ("attempt_answers", "attempt_steps", "attempt_events"):
            conn.execute(f"DELETE FROM {table} WHERE attempt_id = ?", (attempt_id,))
        conn.execute("DELETE FROM attempts WHERE id = ?", (attempt_id,))


def resume_attempt(conn, attempt_id: str) -> Dict[str, Any]:
    attempt = dict(_attempt_row(conn, attempt_id))
    if attempt["status"] != "active":
        raise EngineError("该记录已结束", 409)
    return get_state(conn, attempt_id)


def active_attempt(conn) -> Optional[Dict[str, Any]]:
    row = db.row(conn, "SELECT id, title, mode, started_at, plan_json FROM attempts "
                       "WHERE status = 'active' ORDER BY updated_at DESC LIMIT 1")
    if not row:
        return None
    plan = json.loads(row["plan_json"])
    current = db.row(conn, "SELECT current_json FROM attempts WHERE id = ?", (row["id"],))
    pos = int(json.loads(current["current_json"] or "{}").get("pos") or 0) if current else 0
    return {"id": row["id"], "title": row["title"], "mode": row["mode"],
            "started_at": row["started_at"], "step": pos + 1, "steps": plan["total_steps"]}
