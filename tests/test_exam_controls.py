"""Timing and navigation regressions, exercised through normal attempt endpoints."""
import json

import pytest

from app import config, create_app, db
from app.services import question_bank


@pytest.fixture(scope="module")
def test_db(tmp_path_factory, local_bank):
    path = tmp_path_factory.mktemp("exam-controls") / "bank.sqlite3"
    with db.connect(str(path)) as conn:
        db.init_db(conn)
        question_bank.import_bank(conn)
    return path


@pytest.fixture
def client(test_db, monkeypatch):
    monkeypatch.setattr(config, "database_path", lambda: test_db)
    return create_app(init_bank=False).test_client()


def attempt(client, **spec):
    response = client.post("/api/attempts", json=spec)
    assert response.status_code == 200, response.json
    return "/api/attempts/" + response.json["attempt_id"]


def event(client, path, kind, **payload):
    response = client.post(path + "/event", json={"type": kind, "payload": payload})
    assert response.status_code == 200, response.json
    return response.json["state"]


def first_exam(client):
    return next(e["id"] for e in client.get("/api/exams").json["exams"] if e["source"] == "toeflhub")


@pytest.mark.parametrize("task", ["listen_repeat", "interview"])
def test_unseen_speaking_uses_oral_progress_without_recordings(client, monkeypatch, task):
    spec = {"mode": "practice", "exam_id": first_exam(client), "task_type": task,
            "count": 1, "scope": "unseen", "timing": {"mode": "strict"}}

    def preview():
        groups = client.post("/api/practice/preview", json=spec).json["focus"]
        return [qid for group in groups for qid in group["question_ids"]]

    def remaining():
        tasks = client.get("/api/practice/catalog").json["tasks"]
        return next(t["unseen"] for t in tasks if t["slug"] == task)

    now = [1000.0]
    monkeypatch.setattr(db, "now", lambda: now[0])
    original, count = preview(), remaining()
    path = attempt(client, **spec)
    event(client, path, "start")
    assert preview() == original
    state = event(client, path, "next")
    event(client, path, "media_ended", sid=state["current"]["sid"])
    now[0] += state["steps"][1]["record_seconds"] + 1
    event(client, path, "item_timeout", sid=state["current"]["sid"])
    event(client, path, "module_submit")
    assert remaining() == count - 2
    assert preview() == original[2:]
    retry = attempt(client, **spec)
    assert [s["qids"][0] for s in client.get(retry).json["state"]["steps"]] == original[2:]
    assert client.delete(retry).status_code == 200
    assert client.delete(path).status_code == 200
    assert preview() == original and remaining() == count


def test_sequential_practice_prefers_eligible_xianyu_questions(client):
    with db.connect() as conn:
        qids = [conn.execute("""
            SELECT q.id FROM questions q JOIN exams e ON e.id = q.exam_id
            WHERE q.task_type = 'email' AND e.source = ? ORDER BY q.id LIMIT 1
        """, (source,)).fetchone()[0] for source in ("xianyu", "toeflhub")]
    for qid in qids:
        client.post("/api/bookmarks", json={"question_id": qid})
    spec = {"mode": "practice", "task_type": "email", "count": 2, "bookmarked": True, "scope": "unseen"}
    preview = client.post("/api/practice/preview", json=spec).json
    assert [qid for g in preview["focus"] for qid in g["question_ids"]] == qids
    path = attempt(client, **spec)
    state = event(client, path, "start")
    assert [s["qids"][0] for s in state["steps"]] == qids
    assert client.post(path + "/answer", json={"question_id": qids[0], "payload": {"text": "My reply"}}).status_code == 200
    preview = client.post("/api/practice/preview", json={**spec, "order": "sequential"}).json
    assert [qid for g in preview["focus"] for qid in g["question_ids"]] == qids[1:]
    for qid in qids:
        client.post("/api/bookmarks", json={"question_id": qid})


def test_retry_keeps_source_module_and_cloze_range_in_history(client):
    with db.connect() as conn:
        q = conn.execute("""
            SELECT q.id, e.id AS exam_id, e.title, q.unit_count
            FROM questions q JOIN exams e ON e.id=q.exam_id
            JOIN question_groups g ON g.id=q.group_id
            WHERE e.source='toeflhub' AND q.task_type='complete_words' AND q.module_index=2
              AND g.order_index=0 AND q.order_index=0 LIMIT 1
        """).fetchone()
    path = attempt(client, mode="practice", question_id=q["id"], task_type="complete_words")
    state = event(client, path, "start")
    origin = state["items"][q["id"]]["origin"]
    assert origin == {"source_label": "toeflhub", "exam_id": q["exam_id"], "exam_title": q["title"].strip(),
                      "section": "Reading", "module": 2, "first": 1, "last": q["unit_count"]}
    assert client.post(path + "/submit").status_code == 200
    assert client.get(path + "/report").json["report"]["items"][0]["origin"] == origin
    history = client.get("/api/attempts?status=submitted").json["attempts"]
    assert next(a for a in history if path.endswith(a["id"]))["origins"] == [origin]


def test_switch_freeze_and_restore_budget(client, monkeypatch):
    now = [1000.]
    monkeypatch.setattr(db, "now", lambda: now[0])
    path = attempt(client, mode="practice", task_type="email", count=1,
                   timing={"mode": "untimed", "pause_allowed": True})
    event(client, path, "start")
    now[0] += 1800
    clock = event(client, path, "timing", mode="strict")["current"]["clock"]
    assert clock["remaining_ms"] == 420000
    now[0] += 9
    event(client, path, "timing", mode="untimed")
    now[0] += 8000
    state = event(client, path, "timing", mode="relaxed", show_clock=False)
    assert state["current"]["clock"]["remaining_ms"] == 411000
    assert state["timing"]["show_clock"] is False
    event(client, path, "pause")
    now[0] += 10
    assert client.get(path).json["state"]["current"]["clock"]["remaining_ms"] == 411000
    assert client.post(path + "/event", json={"type": "next"}).status_code == 409
    clock = event(client, path, "resume")["current"]["clock"]
    assert clock["remaining_ms"] == 411000
    now[0] += 1
    event(client, path, "submit")
    assert client.get(path).json["state"]["attempt"]["elapsed_ms"] == (1800 + 9 + 8000 + 1) * 1000


def test_legacy_untimed_plan_can_enable_timer(client):
    path = attempt(client, mode="practice", task_type="email", count=1, timing={"mode": "untimed"})
    aid = path.split("/")[-1]
    with db.connect() as conn:
        plan = json.loads(conn.execute("SELECT plan_json FROM attempts WHERE id=?", (aid,)).fetchone()[0])
        for c in plan["clocks"].values():
            c["limit"] = None
        conn.execute("UPDATE attempts SET plan_json=? WHERE id=?", (json.dumps(plan), aid))
    event(client, path, "start")
    clock = event(client, path, "timing", mode="strict")["current"]["clock"]
    assert 419000 <= clock["remaining_ms"] <= 420000


def test_module_and_block_navigation(client):
    path = attempt(client, mode="full", exam_id=first_exam(client), timing={"mode": "untimed"})
    state = event(client, path, "start")
    other = next(s for s in state["steps"] if s["module_key"] != state["current"]["module_key"])
    assert not other["can_jump"]
    assert client.post(path + "/event", json={"type": "step_enter", "payload": {"pos": other["pos"]}}).status_code == 409
    state = event(client, path, "next")
    state = event(client, path, "step_enter", pos=0)
    assert state["current"]["entered"]
    event(client, path, "mark", sid=state["current"]["sid"])
    assert state["current"]["sid"] in client.get(path).json["state"]["marks"]
    first_qid = state["steps"][0]["qids"][0]
    state = event(client, path, "module_submit")
    assert not state["current"]["entered"]
    assert client.post(path + "/answer", json={"question_id": first_qid, "payload": {}}).status_code == 409


def test_timeout_server_authority_and_feedback(client, monkeypatch):
    now = [1000.]
    monkeypatch.setattr(db, "now", lambda: now[0])
    path = attempt(client, mode="module", exam_id=first_exam(client), section="READING", module=1,
                   timing={"mode": "strict", "show_clock": False, "instant_feedback": True})
    state = event(client, path, "start")
    assert not state["timing"]["instant_feedback"]
    assert event(client, path, "item_timeout")["current"]["pos"] == 0
    limit = state["current"]["clock"]["remaining_ms"]
    now[0] += limit / 1000 + 1
    assert event(client, path, "timing", mode="untimed")["attempt"]["status"] == "submitted"


def test_empty_responses_not_graded(client):
    path = attempt(client, mode="practice", task_type="complete_words", count=1,
                   timing={"mode": "untimed", "instant_feedback": True})
    state = event(client, path, "start")
    qid = state["steps"][0]["qids"][0]
    reply = client.post(path + "/answer", json={"question_id": qid, "payload": {"blanks": []}}).json
    assert reply["status"] == "empty" and not reply["graded"] and "correct" not in reply


def test_defaults_and_count_validation(client):
    assert client.post("/api/attempts", json={"mode": "practice", "task_type": "email", "count": 101}).status_code == 400
    assert client.post("/api/attempts", json={"mode": "practice", "task_type": "email", "count": "bad"}).status_code == 400
    with db.connect() as conn:
        conn.execute("DELETE FROM settings WHERE key IN ('timing_mode','pause_allowed','strict_mode')")
    path = attempt(client, mode="practice", task_type="email", count=1)
    timing = client.get(path).json["state"]["timing"]
    assert timing["mode"] == "untimed" and timing["pause_allowed"]


def test_xianyu_sources_and_recording_clock(client):
    exams = client.get("/api/exams").json["exams"]
    assert {exam["source_label"] for exam in exams} == {"toeflhub", "闲鱼真题"}
    archive = client.get("/library/xianyu?date=01-21")
    assert archive.status_code == 200 and b"1.mp4" in archive.data
    path = attempt(client, mode="section", exam_id="xianyu-07-04", section="LISTENING",
                   timing={"mode":"strict"})
    first = event(client, path, "start")
    step = first["steps"][0]
    assert not first["groups"][step["group_id"]]["stimulus"].get("audio")
    clip = first["items"][step["qids"][0]]["media"]["audio"]
    response = client.get("/media/" + clip, headers={"Range": "bytes=32-39"})
    assert response.status_code == 206 and len(response.data) == 8
    assert not first["current"]["clock"]["started"]
    heard = event(client, path, "media_ended", sid=step["sid"])
    assert heard["current"]["clock"]["started"]
    second = event(client, path, "next")
    second_qid = second["steps"][second["current"]["pos"]]["qids"][0]
    assert second["items"][second_qid]["media"]["audio"] != clip
    assert not second["current"]["clock"]["started"]

    conversation = attempt(client, mode="practice", exam_id="xianyu-07-04", task_type="conversation",
                           count=1, timing={"mode": "strict"})
    state = event(client, conversation, "start")
    group_id = state["steps"][0]["group_id"]
    shared = state["groups"][group_id]["stimulus"]
    assert shared["audio"] != clip and "audio_scope" not in shared
    assert client.get("/media/" + shared["audio"], headers={"Range": "bytes=0-7"}).status_code == 206
    event(client, conversation, "media_ended", sid=state["current"]["sid"])
    following = event(client, conversation, "next")
    assert following["steps"][following["current"]["pos"]]["group_id"] == group_id
    assert following["current"]["clock"]["started"]
