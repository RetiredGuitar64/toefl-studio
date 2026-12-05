"""计时：服务端以「绝对截止时间 + 服务器时钟」为权威，客户端用单调时钟推算剩余时间。

* 所有截止时间持久化在 attempt_steps（sid 前缀 ``c:``），刷新/切标签页不会重置。
* 暂停/恢复通过平移 deadline 实现，暂停时长单独累计。
* 计算剩余时间一律用 ``deadline_at - now``，不做「每秒减一」。
"""
from __future__ import annotations

import json

from typing import Any, Dict, List, Optional

from .. import db

CLOCK_PREFIX = "c:"
STEP_PREFIX = "s:"


def clock_sid(clock_id: str) -> str:
    return CLOCK_PREFIX + clock_id


def step_sid(step_id: str) -> str:
    return STEP_PREFIX + step_id


# ----------------------------------------------------------------- 规则解析

def reading_module_limit(rules: Dict[str, Any], module_index: int, question_count: int) -> int:
    reading = rules.get("reading", {})
    if module_index == 1:
        extended = int(reading.get("module_1_extended") or reading.get("module_1") or 1080)
        base = int(reading.get("module_1") or 1080)
        # 题量明显超过常规 Module 1 时使用 extended 值
        return extended if question_count > 25 else base
    return int(reading.get("module_2") or 540)


def listening_limit(rules: Dict[str, Any], task_type: str) -> int:
    return int(rules.get("listening", {}).get(task_type) or 20)


def writing_block_limit(rules: Dict[str, Any], task_type: str, count: int) -> int:
    writing = rules.get("writing", {})
    if task_type == "build_sentence":
        full = int(writing.get("build_sentence") or 410)
        per = int(writing.get("build_sentence_count") or 10)
        if count >= per:
            return full
        return max(1, round(full / per * count))
    if task_type == "email":
        return int(writing.get("email") or 420)
    if task_type == "academic_discussion":
        return int(writing.get("academic_discussion") or 600)
    return 600


def speaking_record_seconds(rules: Dict[str, Any], task_type: str, index: int) -> int:
    speaking = rules.get("speaking", {})
    seq = speaking.get("listen_repeat") if task_type == "listen_repeat" else speaking.get("interview")
    if not seq:
        seq = [45]
    return int(seq[index % len(seq)])


def reading_practice_limit(rules: Dict[str, Any], task_type: str, group_count: int = 1,
                           *, question_count: Optional[int] = None) -> int:
    reading = rules["reading"]
    key = task_type + "_recommended"
    if (task_type == "daily_life" and question_count is not None and question_count <= 2
            and "daily_life_short_recommended" in reading):
        key = "daily_life_short_recommended"
    return int(reading[key]) * max(1, group_count)


def reading_module_budget(rules, module_index, groups, preset):
    """Count the ten blanks individually when identifying a reading test form."""
    reading = rules["reading"]
    units = sum(g["unit_count"] for g in groups)
    tasks = sorted((g["task_type"], g["unit_count"]) for g in groups)
    short_form = [("academic_passage", 5), ("complete_words", 10), ("daily_life", 2), ("daily_life", 3)]
    if module_index == 1 and tasks == short_form:
        return int(reading["module_1_short"])
    if module_index == 1 and units == 35:
        return int(reading["module_1"])
    if module_index == 2 and units == 15:
        return int(reading["module_2"])
    if preset != "standard":
        return reading_module_limit(rules, module_index, units)
    # A dated source can contain several alternate passages or just one task type.
    return sum(reading_practice_limit(rules, g["task_type"], question_count=g["question_count"])
               for g in groups)


# ----------------------------------------------------------------- 行操作

def ensure_clock(conn, attempt_id: str, clock_id: str, limit: Optional[int],
                 autostart: bool = True) -> Dict[str, Any]:
    sid = clock_sid(clock_id)
    row = conn.execute("SELECT * FROM attempt_steps WHERE attempt_id = ? AND sid = ?",
                       (attempt_id, sid)).fetchone()
    now = db.now()
    if row is None:
        started = now if autostart else None
        deadline = (started + limit) if (started and limit) else None
        conn.execute(
            "INSERT INTO attempt_steps(attempt_id, sid, status, started_at, deadline_at, paused_ms, elapsed_ms) "
            "VALUES(?,?,?,?,?,0,0)",
            (attempt_id, sid, "active" if autostart else "pending", started, deadline),
        )
    elif autostart and row["status"] == "pending" and not row["started_at"]:
        # 材料播放/录音开始后才启动已登记但尚未计时的时钟
        deadline = (now + limit) if limit else None
        conn.execute(
            "UPDATE attempt_steps SET status='active', started_at=?, deadline_at=? "
            "WHERE attempt_id = ? AND sid = ?",
            (now, deadline, attempt_id, sid),
        )
    row = conn.execute("SELECT * FROM attempt_steps WHERE attempt_id = ? AND sid = ?",
                       (attempt_id, sid)).fetchone()
    return dict(row)


def get_clock(conn, attempt_id: str, clock_id: str) -> Optional[Dict[str, Any]]:
    row = conn.execute("SELECT * FROM attempt_steps WHERE attempt_id = ? AND sid = ?",
                       (attempt_id, clock_sid(clock_id))).fetchone()
    return dict(row) if row else None


def remaining_ms(clock: Optional[Dict[str, Any]], now: Optional[float] = None) -> Optional[int]:
    if not clock or not clock.get("deadline_at"):
        return None
    now = db.now() if now is None else now
    if clock.get("paused_at"):
        # 暂停期间剩余时间冻结
        return int(round((clock["deadline_at"] - clock["paused_at"]) * 1000))
    return int(round((clock["deadline_at"] - now) * 1000))


def elapsed_ms(clock: Optional[Dict[str, Any]], now: Optional[float] = None) -> int:
    if not clock or not clock.get("started_at"):
        return 0
    now = db.now() if now is None else now
    end = clock["paused_at"] or clock.get("ended_at") or now
    ms = int(round((end - clock["started_at"]) * 1000)) - int(clock.get("paused_ms") or 0)
    return max(0, ms)


def is_expired(clock: Optional[Dict[str, Any]], now: Optional[float] = None) -> bool:
    rem = remaining_ms(clock, now)
    return rem is not None and rem <= 0


def pause_clock(conn, attempt_id: str, clock_id: str) -> Dict[str, Any]:
    clock = get_clock(conn, attempt_id, clock_id)
    if not clock or clock.get("paused_at") or clock.get("status") != "active":
        return clock or {}
    now = db.now()
    conn.execute("UPDATE attempt_steps SET paused_at = ? WHERE attempt_id = ? AND sid = ?",
                 (now, attempt_id, clock_sid(clock_id)))
    return get_clock(conn, attempt_id, clock_id) or {}


def resume_clock(conn, attempt_id: str, clock_id: str) -> Dict[str, Any]:
    clock = get_clock(conn, attempt_id, clock_id)
    if not clock or not clock.get("paused_at"):
        return clock or {}
    now = db.now()
    paused_for = now - clock["paused_at"]
    deadline = clock["deadline_at"] + paused_for if clock.get("deadline_at") else None
    conn.execute(
        "UPDATE attempt_steps SET paused_at = NULL, paused_ms = paused_ms + ?, deadline_at = ? "
        "WHERE attempt_id = ? AND sid = ?",
        (int(paused_for * 1000), deadline, attempt_id, clock_sid(clock_id)),
    )
    return get_clock(conn, attempt_id, clock_id) or {}


def stop_clock(conn, attempt_id: str, clock_id: str, now: Optional[float] = None) -> Dict[str, Any]:
    clock = get_clock(conn, attempt_id, clock_id)
    if not clock or clock.get("status") == "stopped":
        return clock or {}
    now = db.now() if now is None else now
    if clock.get("paused_at"):
        paused_for = now - clock["paused_at"]
        paused_ms = int(clock.get("paused_ms") or 0) + int(paused_for * 1000)
    else:
        paused_ms = int(clock.get("paused_ms") or 0)
    elapsed = 0
    if clock.get("started_at"):
        elapsed = max(0, int(round((now - clock["started_at"]) * 1000)) - paused_ms)
    conn.execute(
        "UPDATE attempt_steps SET status='stopped', ended_at=?, paused_at=NULL, paused_ms=?, elapsed_ms=? "
        "WHERE attempt_id = ? AND sid = ?",
        (now, paused_ms, elapsed, attempt_id, clock_sid(clock_id)),
    )
    return get_clock(conn, attempt_id, clock_id) or {}


def extend_clock(conn, attempt_id: str, clock_id: str, delta_ms: int) -> Dict[str, Any]:
    clock = get_clock(conn, attempt_id, clock_id)
    if not clock or not clock.get("deadline_at"):
        return clock or {}
    conn.execute("UPDATE attempt_steps SET deadline_at = deadline_at + ? WHERE attempt_id = ? AND sid = ?",
                 (delta_ms / 1000.0, attempt_id, clock_sid(clock_id)))
    return get_clock(conn, attempt_id, clock_id) or {}


def switch_limit(conn, attempt_id, clock_id, clock, limit):
    """Remember the unused budget independently of the time spent working untimed."""
    now = db.now()
    extra = json.loads(clock.get("extra_json") or "{}")
    if limit is None:
        extra["remaining_ms"] = remaining_ms(clock, now)
        deadline = None
    else:
        remaining = extra.pop("remaining_ms", None)
        anchor = clock.get("paused_at") or now
        deadline = anchor + (limit if remaining is None else remaining / 1000)
    conn.execute("UPDATE attempt_steps SET deadline_at=?, extra_json=? WHERE attempt_id=? AND sid=?",
                 (deadline, json.dumps(extra), attempt_id, clock_sid(clock_id)))


def total_elapsed_ms(conn, attempt_id: str) -> int:
    row = conn.execute(
        "SELECT COALESCE(SUM(elapsed_ms),0) v FROM attempt_steps WHERE attempt_id = ? AND sid LIKE 'c:%'",
        (attempt_id,)).fetchone()
    return int(row["v"] or 0)


def clock_payload(clock: Optional[Dict[str, Any]], now: Optional[float] = None) -> Dict[str, Any]:
    """返回给前端的计时快照（含服务器时间，客户端据此用单调时钟推算）。"""
    now = db.now() if now is None else now
    if not clock:
        return {"started": False, "limit_ms": None, "remaining_ms": None,
                "deadline_ms": None, "paused": False, "server_ms": int(now * 1000)}
    return {
        "started": clock.get("status") == "active",
        "status": clock.get("status"),
        "limit_ms": (int(round((clock["deadline_at"] - clock["started_at"]) * 1000))
                     if clock.get("deadline_at") and clock.get("started_at") else None),
        "remaining_ms": remaining_ms(clock, now),
        "deadline_ms": int(clock["deadline_at"] * 1000) if clock.get("deadline_at") else None,
        "paused": bool(clock.get("paused_at")),
        "elapsed_ms": elapsed_ms(clock, now),
        "server_ms": int(now * 1000),
    }