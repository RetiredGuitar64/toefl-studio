"""客观题自动批改：逐空、选项 ID、词块序列。

原则
----
* 只做「精确匹配 + 允许的大小写/首尾空白归一化」，不做模糊匹配。
* 没有可用答案键的题目返回 ``unkeyed``，既不判对也不判错，且不计入正确率。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

SUBJECTIVE_TASKS = {"email", "academic_discussion", "listen_repeat", "interview"}


def normalize_text(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip().casefold()


def normalize_blank(value: Any) -> str:
    """填空只归一化大小写与首尾空白。"""
    return normalize_text(value)


def coerce_blank_list(payload: Any) -> List[str]:
    if isinstance(payload, dict):
        raw = payload.get("blanks")
        if isinstance(raw, dict):
            try:
                return [str(raw.get(str(i), raw.get(i, "")) or "") for i in range(len(raw))]
            except Exception:  # pragma: no cover
                return [str(v or "") for v in raw.values()]
        if isinstance(raw, list):
            return [("" if v is None else str(v)) for v in raw]
        if isinstance(raw, str):
            return [payload.get("value") or ""]
        return []
    if isinstance(payload, list):
        return [("" if v is None else str(v)) for v in payload]
    if isinstance(payload, str):
        return [payload]
    return []


def _key_labels(key: Any) -> List[str]:
    if key is None:
        return []
    if isinstance(key, str):
        return [key.strip().upper()]
    if isinstance(key, (list, tuple)):
        return [str(k).strip().upper() for k in key if str(k).strip()]
    if isinstance(key, dict):
        for field in ("label", "labels", "answer", "answers", "key", "correct"):
            if field in key:
                return _key_labels(key[field])
    return []


def grade_fill(question: Dict[str, Any], payload: Any, key: Dict[str, Any]) -> Dict[str, Any]:
    blanks: List[Dict[str, Any]] = list((key or {}).get("blanks") or [])
    provided = coerce_blank_list(payload)
    correct = 0
    detail = []
    for idx, blank in enumerate(blanks):
        expected = [normalize_blank(a) for a in (blank.get("answers") or [])]
        got = normalize_blank(provided[idx] if idx < len(provided) else "")
        ok = bool(got) and got in expected
        correct += 1 if ok else 0
        detail.append({"i": blank.get("i", idx), "ok": ok, "given": provided[idx] if idx < len(provided) else ""})
    total = len(blanks) or int(question.get("unit_count") or 1)
    answered = sum(1 for v in provided if normalize_blank(v))
    return {
        "status": "graded" if blanks else "unkeyed",
        "correct": correct == total and total > 0,
        "units_total": total,
        "units_correct": correct,
        "answered_units": answered,
        "detail": detail,
    }


def grade_choice(question: Dict[str, Any], payload: Any, key: Any) -> Dict[str, Any]:
    labels = _key_labels(key)
    given: List[str] = []
    if isinstance(payload, dict):
        if payload.get("label"):
            given = [str(payload["label"]).strip().upper()]
        elif payload.get("labels"):
            given = [str(x).strip().upper() for x in payload["labels"]]
        elif payload.get("value"):
            given = [str(payload["value"]).strip().upper()]
    elif isinstance(payload, str):
        given = [payload.strip().upper()]
    total = int(question.get("unit_count") or 1)
    if not labels:
        return {"status": "unkeyed", "correct": None, "units_total": total,
                "units_correct": 0, "answered_units": 1 if given else 0,
                "detail": {"given": given}}
    ok = len(given) == 1 and given[0] in labels
    return {"status": "graded", "correct": ok, "units_total": total,
            "units_correct": total if ok else 0,
            "answered_units": 1 if given else 0,
            "detail": {"given": given, "expected": labels}}


def decode_tiles(question: Dict[str, Any], payload: Any) -> List[str]:
    tiles = {int(t["i"]): t["t"] for t in (question.get("render") or {}).get("tiles") or []}
    order = []
    if isinstance(payload, dict):
        order = payload.get("order") or payload.get("tiles") or []
    elif isinstance(payload, list):
        order = payload
    out: List[str] = []
    for item in order:
        if isinstance(item, dict):
            out.append(str(item.get("text") or ""))
            continue
        try:
            out.append(tiles.get(int(item), f"<unknown:{item}>"))
        except (TypeError, ValueError):
            out.append(str(item))
    return out


def grade_sentence(question: Dict[str, Any], payload: Any, key: Dict[str, Any]) -> Dict[str, Any]:
    expected = [normalize_text(w) for w in ((key or {}).get("ordered") or [])]
    given = [normalize_text(w) for w in decode_tiles(question, payload)]
    total = int(question.get("unit_count") or 1) or 1
    if not expected:
        return {"status": "unkeyed", "correct": None, "units_total": total,
                "units_correct": 0, "answered_units": 1 if given else 0,
                "detail": {"given": given}}
    ok = given == expected
    answered = 1 if any(given) else 0
    return {"status": "graded", "correct": ok, "units_total": 1,
            "units_correct": 1 if ok else 0, "answered_units": answered,
            "detail": {"given": given, "expected": expected}}


def grade_question(question: Dict[str, Any], payload: Any, key: Any) -> Dict[str, Any]:
    """统一入口。question 为 question_bank 的行字典，key 为 answer_keys 内容。"""
    task = question.get("task_type")
    if task in SUBJECTIVE_TASKS:
        return {"status": "subjective", "correct": None,
                "units_total": int(question.get("unit_count") or 1),
                "units_correct": 0, "answered_units": 0, "detail": {}}
    if task == "complete_words":
        return grade_fill(question, payload, key or {})
    if task == "build_sentence":
        return grade_sentence(question, payload, key or {})
    return grade_choice(question, payload, key)


def is_answered(task: str, payload: Any) -> bool:
    if not payload:
        return False
    if task == "complete_words":
        return any(normalize_blank(v) for v in coerce_blank_list(payload))
    if task == "build_sentence":
        order = payload.get("order") if isinstance(payload, dict) else payload
        return bool(order)
    if task in ("email", "academic_discussion"):
        text = payload.get("text") if isinstance(payload, dict) else ""
        return bool((text or "").strip())
    if task in ("listen_repeat", "interview"):
        return bool(payload.get("answered") or payload.get("recording_id") or payload.get("duration_ms"))
    if isinstance(payload, dict):
        return bool(payload.get("label") or payload.get("labels") or payload.get("value"))
    return False


def word_count(text: str) -> int:
    return len([w for w in (text or "").replace("\n", " ").split(" ") if w.strip()])