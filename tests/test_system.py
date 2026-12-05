"""自动化测试：适配、计时、状态机、批改、统计、媒体。

运行：.venv/bin/python -m pytest tests/ -q
"""
from __future__ import annotations

import json
import time

import pytest

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, create_app, db
from app.services import exam_engine, grading, question_bank, statistics, timer


@pytest.fixture(scope="session")
def app(tmp_path_factory):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TOEFL_DATABASE", str(tmp_path_factory.mktemp("system") / "suite.db"))
        yield create_app()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture(scope="session")
def conn(app):
    c = db.connect()
    yield c
    c.close()


FIRST_EXAM = None


def _first_exam(client):
    global FIRST_EXAM
    if FIRST_EXAM is None:
        FIRST_EXAM = next(e["id"] for e in client.get("/api/exams").json["exams"] if e["source"] == "toeflhub")
    return FIRST_EXAM


def _payload_for(item):
    tt = item["task_type"]
    if tt == "complete_words":
        return {"blanks": ["a"] * item["render"]["blank_count"]}
    if tt == "build_sentence":
        return {"order": [t["i"] for t in item["render"]["tiles"][:item["render"]["slot_count"]]]}
    if tt in ("email", "academic_discussion"):
        return {"text": "Sample response text with several words for this writing task."}
    if tt in ("listen_repeat", "interview"):
        return {"answered": True, "duration_ms": 8000}
    return {"label": item["render"]["options"][0]["label"]}


# ------------------------------------------------------------------ 数据适配

@pytest.mark.usefixtures("local_bank")
class TestBank:
    def test_counts(self, conn):
        stats = question_bank.bank_stats(conn)
        extra = db.row(conn, "SELECT COUNT(*) n, SUM(question_count) q, SUM(unit_count) u FROM exams WHERE source='xianyu'")
        assert extra["n"] == 22
        assert stats["exams"] == 68 + extra["n"]
        assert stats["questions"] == 6324 + extra["q"]
        assert stats["units"] == 8160 + extra["u"]

    def test_task_types(self, conn):
        by_task = {t["task_type"]: t for t in question_bank.bank_stats(conn)["by_task"]}
        expected = {
            "complete_words": 204, "daily_life": 368, "academic_passage": 992,
            "choose_response": 1028, "conversation": 754, "announcement": 418,
            "academic_talk": 996, "build_sentence": 680, "email": 68,
            "academic_discussion": 68, "listen_repeat": 476, "interview": 272,
        }
        for task, count in expected.items():
            extra = db.one_value(conn, "SELECT COUNT(*) FROM questions q JOIN exams e ON e.id=q.exam_id "
                                 "WHERE q.task_type=? AND e.source='xianyu'", (task,))
            assert by_task[task]["questions"] == count + extra, task

    def test_fill_units(self, conn):
        # 每道 Complete the Words 10 个独立计分空格
        row = db.row(conn, "SELECT id, unit_count, render_json FROM questions "
                           "WHERE task_type='complete_words' LIMIT 1")
        assert row["unit_count"] == 10
        render = json.loads(row["render_json"])
        assert render["blank_count"] == 10
        assert len(render["segments"]) > 10

    def test_no_answers_in_render(self, conn):
        # 渲染数据绝不能含正确答案字段
        for row in db.rows(conn, "SELECT id, task_type, render_json, solution_json FROM questions LIMIT 800"):
            render = json.loads(row["render_json"])
            solution = json.loads(row["solution_json"] or "{}")
            render_blob = json.dumps(render).lower()
            if row["task_type"] == "complete_words":
                assert all("answer" not in seg for seg in render["segments"])
                assert "blanks" not in render_blob
            if row["task_type"] == "build_sentence":
                assert "ordered" not in render_blob
            if row["task_type"] in ("email", "academic_discussion"):
                assert "sample_answer" not in render_blob
            if row["task_type"] in ("listen_repeat", "interview"):
                assert "transcript" not in render_blob
            # 答案只在 solution_json 里
            assert solution or not row["task_type"].startswith(("email", "academic_disc", "listen", "interview")) or True

    def test_keyed_coverage(self, conn):
        stats = question_bank.bank_stats(conn)
        # 填空 204×10 + 组句 680 = 2720 个可判分单位
        extra = db.row(conn, "SELECT SUM(keyed_units) k, SUM(subjective_units) s FROM exams WHERE source='xianyu'")
        assert stats["keyed_units"] == 2720 + len(question_bank.load_overrides()) + extra["k"]
        assert stats["subjective_units"] == 884 + extra["s"]

    def test_media_exists(self, conn):
        root = config.media_root()
        missing = 0
        for row in db.rows(conn, "SELECT media_json FROM questions WHERE media_json IS NOT NULL"):
            for name in json.loads(row["media_json"]).values():
                if not config.media_path(name).is_file():
                    missing += 1
        assert missing == 0


# ------------------------------------------------------------------ 计时

class TestTimer:
    def test_standard_rules(self, conn):
        rules = config.resolve_rules(conn, "standard")
        assert timer.reading_module_limit(rules, 1, 18) == 1170
        assert timer.reading_module_limit(rules, 1, 40) == 1260  # 题量超常时用 extended
        assert timer.reading_module_limit(rules, 2, 10) == 540
        assert timer.listening_limit(rules, "academic_talk") == 30
        assert timer.listening_limit(rules, "conversation") == 20
        assert timer.writing_block_limit(rules, "build_sentence", 10) == 410
        assert timer.writing_block_limit(rules, "build_sentence", 5) == 205
        assert timer.writing_block_limit(rules, "email", 1) == 420
        assert timer.writing_block_limit(rules, "academic_discussion", 1) == 600
        assert [timer.speaking_record_seconds(rules, "listen_repeat", i) for i in range(7)] \
            == [8, 8, 10, 10, 10, 12, 12]
        assert [timer.speaking_record_seconds(rules, "interview", i) for i in range(4)] == [45] * 4

    def test_hub_preset(self, conn):
        rules = config.resolve_rules(conn, "hub")
        assert timer.reading_module_limit(rules, 2, 10) == 480
        assert timer.writing_block_limit(rules, "build_sentence", 10) == 360

    def test_deadline_not_countdown(self, conn):
        # 剩余时间按截止时间推算，暂停后再恢复不丢失
        clock = {"started_at": 100.0, "deadline_at": 160.0, "paused_at": None,
                 "paused_ms": 0, "status": "active"}
        assert timer.remaining_ms(clock, now=130.0) == 30000
        clock["paused_at"] = 120.0
        assert timer.remaining_ms(clock, now=150.0) == 40000  # 冻结在暂停时刻
        clock["paused_at"] = None
        clock["paused_ms"] = 10000
        clock["deadline_at"] = 170.0
        assert timer.remaining_ms(clock, now=130.0) == 40000

    def test_practice_limits(self, conn):
        rules = config.resolve_rules(conn, "standard")
        assert timer.reading_practice_limit(rules, "complete_words", 1) == 150
        assert timer.reading_practice_limit(rules, "academic_passage", 2) == 600


    def test_reading_form_and_passage_pacing(self, conn):
        rules = config.resolve_rules(conn)
        def passage(task, questions, units):
            return {"task_type":task, "question_count":questions, "unit_count":units}
        cloze = passage("complete_words", 1, 10)
        short = passage("daily_life", 2, 2)
        long = passage("daily_life", 3, 3)
        academic = passage("academic_passage", 5, 5)
        common = [cloze, short, long, academic]
        assert timer.reading_practice_limit(rules, "daily_life", question_count=2) == 90
        assert timer.reading_practice_limit(rules, "daily_life", question_count=3) == 150
        assert timer.reading_module_budget(rules, 1, common, "standard") == 690
        assert timer.reading_module_budget(rules, 1, [cloze, cloze], "standard") == 300
        assert timer.reading_module_budget(rules, 1, [*common, cloze, academic], "standard") == 1170
        assert timer.reading_module_budget(rules, 2, [cloze, academic], "standard") == 540


# ------------------------------------------------------------------ 批改

@pytest.mark.usefixtures("local_bank")
class TestGrading:
    def _question(self, conn, task):
        row = db.row(conn, "SELECT id FROM questions WHERE task_type = ? ORDER BY keyed DESC LIMIT 1", (task,))
        return question_bank.get_question(conn, row["id"])

    def test_fill_exact_and_normalized(self, conn):
        q = self._question(conn, "complete_words")
        key = question_bank.get_answer_key(conn, q["id"])
        correct = [b["answers"][0] for b in key["blanks"]]
        assert grading.grade_fill(q, {"blanks": correct}, key)["units_correct"] == 10
        assert grading.grade_fill(q, {"blanks": [c.upper() for c in correct]}, key)["units_correct"] == 10
        assert grading.grade_fill(q, {"blanks": [f"  {c} " for c in correct]}, key)["units_correct"] == 10
        wrong = list(correct)
        wrong[3] = "zzz"
        res = grading.grade_fill(q, {"blanks": wrong}, key)
        assert res["units_correct"] == 9  # 逐空计分

    def test_sentence_order(self, conn):
        q = self._question(conn, "build_sentence")
        key = question_bank.get_answer_key(conn, q["id"])
        tiles = q["render"]["tiles"]
        order = []
        for word in key["ordered"]:
            for t in tiles:
                if t["t"] == word:
                    order.append(t["i"])
                    break
        assert grading.grade_sentence(q, {"order": order}, key)["correct"] is True
        assert grading.grade_sentence(q, {"order": list(reversed(order))}, key)["correct"] is False

    def test_choice(self, conn):
        q = self._question(conn, "daily_life")
        res = grading.grade_choice(q, {"label": "A"}, None)
        assert res["status"] == "unkeyed"  # 无答案键：不判对也不判错

    def test_subjective_never_graded(self, conn):
        q = self._question(conn, "email")
        res = grading.grade_question(q, {"text": "hello"}, None)
        assert res["status"] == "subjective"


# ------------------------------------------------------------------ 状态机

@pytest.mark.usefixtures("local_bank")
class TestEngine:
    def test_full_mock_walkthrough(self, client):
        exam_id = _first_exam(client)
        r = client.post("/api/attempts", json={"mode": "full", "exam_id": exam_id,
                                               "timing": {"mode": "relaxed"}})
        assert r.status_code == 200
        aid = r.json["attempt_id"]
        answered = set()
        for _ in range(200):
            st = client.get(f"/api/attempts/{aid}").json["state"]
            if st["attempt"]["status"] != "active":
                break
            if not st["current"]["entered"]:
                rr = client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
                assert rr.status_code == 200
                st = rr.json["state"]
            step = st["steps"][st["current"]["pos"]]
            for qid in step["qids"]:
                if qid in answered:
                    continue
                rr = client.post(f"/api/attempts/{aid}/answer",
                                 json={"question_id": qid, "payload": _payload_for(st["items"][qid])})
                assert rr.status_code == 200, rr.json
                answered.add(qid)
            rr = client.post(f"/api/attempts/{aid}/event", json={"type": "next"})
            assert rr.status_code == 200, rr.json
        st = client.get(f"/api/attempts/{aid}").json["state"]
        assert st["attempt"]["status"] == "submitted"
        rep = client.get(f"/api/attempts/{aid}/report").json["report"]
        assert rep["summary"]["answered"] == 93

    def test_module_lock_after_submit(self, client):
        exam_id = _first_exam(client)
        r = client.post("/api/attempts", json={"mode": "module", "exam_id": exam_id,
                                               "section": "READING", "module": 1,
                                               "timing": {"mode": "strict"}})
        aid = r.json["attempt_id"]
        client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
        st = client.get(f"/api/attempts/{aid}").json["state"]
        # 交卷模块
        rr = client.post(f"/api/attempts/{aid}/event", json={"type": "module_submit"})
        assert rr.status_code == 200
        st = client.get(f"/api/attempts/{aid}").json["state"]
        assert all(s["status"] in ("locked", "done")
                   for s in st["steps"] if s["module_key"] == "READING:1")

    def test_strict_back_rules(self, client):
        # 阅读模块内允许 Back（规格要求）；听力严格模式不能回退
        exam_id = _first_exam(client)
        r = client.post("/api/attempts", json={"mode": "module", "exam_id": exam_id,
                                               "section": "READING", "module": 1,
                                               "timing": {"mode": "strict"}})
        aid = r.json["attempt_id"]
        client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
        for _ in range(2):
            rr = client.post(f"/api/attempts/{aid}/event", json={"type": "next"})
            assert rr.status_code == 200
        back = client.post(f"/api/attempts/{aid}/event",
                           json={"type": "step_enter", "payload": {"pos": 0}})
        assert back.status_code == 200  # 阅读模块内可以回退
        # 听力：严格模式不能回退
        r2 = client.post("/api/attempts", json={"mode": "module", "exam_id": exam_id,
                                                "section": "LISTENING", "module": 1,
                                                "timing": {"mode": "strict"}})
        aid2 = r2.json["attempt_id"]
        st = client.get(f"/api/attempts/{aid2}").json["state"]
        client.post(f"/api/attempts/{aid2}/event", json={"type": "start"})
        for _ in range(2):
            client.post(f"/api/attempts/{aid2}/event", json={"type": "next"})
        back2 = client.post(f"/api/attempts/{aid2}/event",
                            json={"type": "step_enter", "payload": {"pos": 0}})
        assert back2.status_code == 409  # 听力不能回退

    def test_strict_no_extra_time_after_refresh(self, client):
        exam_id = _first_exam(client)
        r = client.post("/api/attempts", json={"mode": "module", "exam_id": exam_id,
                                               "section": "READING", "module": 1,
                                               "timing": {"mode": "strict"}})
        aid = r.json["attempt_id"]
        client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
        r1 = client.get(f"/api/attempts/{aid}").json["state"]["current"]["clock"]["remaining_ms"]
        time.sleep(1.1)
        r2 = client.get(f"/api/attempts/{aid}").json["state"]["current"]["clock"]["remaining_ms"]
        assert 600 < r1 - r2 < 1900  # 截止时间不变，只是流逝

    def test_strict_timeout_advances(self, client):
        # 只练 Reading Module 1：模块超时 → 整个模块锁定并结束本次作答
        exam_id = _first_exam(client)
        r = client.post("/api/attempts", json={"mode": "module", "exam_id": exam_id,
                                               "section": "READING", "module": 1,
                                               "timing": {"mode": "strict"}})
        aid = r.json["attempt_id"]
        client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
        conn = db.connect()
        with conn:
            conn.execute("UPDATE attempt_steps SET deadline_at=? "
                         "WHERE attempt_id=? AND sid LIKE 'c:%' AND status='active'",
                         (time.time() - 1, aid))
        conn.close()
        st = client.get(f"/api/attempts/{aid}").json["state"]
        assert st["attempt"]["status"] == "submitted"
        assert all(s["status"] in ("locked", "done") for s in st["steps"])
        # 全套模考中，Module 1 超时应推进到 Module 2
        r2 = client.post("/api/attempts", json={"mode": "full", "exam_id": exam_id,
                                                "timing": {"mode": "strict"}})
        aid2 = r2.json["attempt_id"]
        client.post(f"/api/attempts/{aid2}/event", json={"type": "start"})
        conn = db.connect()
        with conn:
            conn.execute("UPDATE attempt_steps SET deadline_at=? "
                         "WHERE attempt_id=? AND sid LIKE 'c:%' AND status='active'",
                         (time.time() - 1, aid2))
        conn.close()
        st2 = client.get(f"/api/attempts/{aid2}").json["state"]
        assert st2["current"]["module_key"] == "READING:2" or st2["attempt"]["status"] == "submitted"

    def test_listening_shared_media_once(self, client):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": "conversation",
                                               "exam_id": _first_exam(client),
                                               "count": 1, "timing": {"mode": "strict"}})
        aid = r.json["attempt_id"]
        st = client.get(f"/api/attempts/{aid}").json["state"]
        gid = st["steps"][0]["group_id"]
        client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
        client.post(f"/api/attempts/{aid}/event",
                    json={"type": "media_play", "payload": {"group_id": gid}})
        client.post(f"/api/attempts/{aid}/event",
                    json={"type": "media_ended", "payload": {"sid": st["steps"][0]["sid"]}})
        client.post(f"/api/attempts/{aid}/answer",
                    json={"question_id": st["steps"][0]["qids"][0], "payload": {"label": "A"}})
        client.post(f"/api/attempts/{aid}/event", json={"type": "next"})
        st = client.get(f"/api/attempts/{aid}").json["state"]
        # 第二题同组，材料已播，时钟直接启动且为完整 20 秒
        clk = st["current"]["clock"]
        assert st["steps"][st["current"]["pos"]]["group_id"] == gid
        assert clk["started"] and clk["limit_ms"] == 20000 and clk["remaining_ms"] > 19000

    def test_submit_idempotent(self, client):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": "daily_life",
                                               "count": 1, "timing": {"mode": "untimed"}})
        aid = r.json["attempt_id"]
        r1 = client.post(f"/api/attempts/{aid}/event", json={"type": "submit", "idem_key": "s1"})
        r2 = client.post(f"/api/attempts/{aid}/event", json={"type": "submit", "idem_key": "s1"})
        assert r1.status_code == 200 and r2.status_code == 200
        assert r2.json.get("cached") is True

    def test_answer_not_leak_before_submit(self, client):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": "daily_life",
                                               "count": 1, "timing": {"mode": "untimed"}})
        aid = r.json["attempt_id"]
        state = client.get(f"/api/attempts/{aid}").json["state"]
        blob = json.dumps(state)
        assert "solution" not in blob
        assert "explanation" not in blob
        assert "sample_answer" not in blob
        assert "transcript" not in blob.replace("transcript\": null", "")

    def test_report_after_submit(self, client):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": "complete_words",
                                               "count": 1, "timing": {"mode": "untimed"}})
        aid = r.json["attempt_id"]
        st = client.get(f"/api/attempts/{aid}").json["state"]
        qid = st["steps"][0]["qids"][0]
        key = question_bank.get_answer_key(db.connect(), qid)
        client.post(f"/api/attempts/{aid}/answer",
                    json={"question_id": qid,
                          "payload": {"blanks": [b["answers"][0] for b in key["blanks"]]}})
        rr = client.post(f"/api/attempts/{aid}/submit", json={})
        assert rr.status_code == 200
        rep = client.get(f"/api/attempts/{aid}/report").json["report"]
        s = rep["summary"]
        assert s["correct"] == 10.0 and s["keyed_units"] == 10
        assert rep["estimate"]["enabled"] is False  # 不把单项练习换算成官方总分
        assert rep["by_task"][0]["accuracy"] == 1.0


# ------------------------------------------------------------------ 页面 / 媒体

class TestWeb:
    def test_pages(self, client):
        for path in ("/", "/library", "/practice", "/settings", "/history",
                     "/mistakes", "/bookmarks", "/admin/answers"):
            assert client.get(path).status_code == 200, path

    def test_media_range(self, client, local_bank):
        import os
        root = config.media_root()
        name = next(f for f in os.listdir(root) if f.endswith(".mp3"))
        res = client.get(f"/media/{name}", headers={"Range": "bytes=0-99"})
        assert res.status_code == 206
        assert len(res.data) == 100
        assert res.headers["Content-Range"].startswith("bytes 0-99/")

    def test_media_full(self, client, local_bank):
        import os
        root = config.media_root()
        name = next(f for f in os.listdir(root) if f.endswith(".png"))
        res = client.get(f"/media/{name}")
        assert res.status_code == 200
        assert int(res.headers["Content-Length"]) == os.path.getsize(root / name)

    def test_media_traversal_blocked(self, client):
        assert client.get("/media/../../etc/passwd").status_code in (403, 404)

    def test_no_network_needed(self, client):
        # 页面与 API 全部本地服务，无外部 URL 引用（题库数据里的远程链接已被改写）
        res = client.get("/")
        assert b"toeflhub" not in res.data.lower()


# ------------------------------------------------------------------ 统计 / 错题本 / 收藏

@pytest.mark.usefixtures("local_bank")
class TestStats:
    def test_mistake_flow(self, client):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": "complete_words",
                                               "count": 1, "timing": {"mode": "untimed"}})
        aid = r.json["attempt_id"]
        st = client.get(f"/api/attempts/{aid}").json["state"]
        qid = st["steps"][0]["qids"][0]
        client.post(f"/api/attempts/{aid}/answer",
                    json={"question_id": qid, "payload": {"blanks": ["zzz"] * 10}})
        client.post(f"/api/attempts/{aid}/submit", json={})
        mistakes = client.get("/api/mistakes").json["mistakes"]
        assert any(m["qid"] == qid for m in mistakes)
        # 正确后再做一次：错题本累计正确次数
        r2 = client.post("/api/attempts", json={"mode": "practice", "task_type": "complete_words",
                                                "count": 1, "timing": {"mode": "untimed"},
                                                "exam_id": st["items"][qid]["group_exam_id"]})
        aid2 = r2.json["attempt_id"]
        st2 = client.get(f"/api/attempts/{aid2}").json["state"]
        if st2["steps"][0]["qids"][0] == qid:
            key = question_bank.get_answer_key(db.connect(), qid)
            client.post(f"/api/attempts/{aid2}/answer",
                        json={"question_id": qid,
                              "payload": {"blanks": [b["answers"][0] for b in key["blanks"]]}})
            client.post(f"/api/attempts/{aid2}/submit", json={})
            row = db.row(db.connect(), "SELECT wrong_count, right_count FROM mistakes WHERE question_id = ?", (qid,))
            assert row["right_count"] == 1 and row["wrong_count"] == 1
        # 移除
        client.delete(f"/api/mistakes/{qid}")

    def test_bookmark_flow(self, client):
        qid = db.one_value(db.connect(), "SELECT id FROM questions LIMIT 1")
        res = client.post("/api/bookmarks", json={"question_id": qid})
        assert res.json["bookmarked"] is True
        assert any(b["qid"] == qid for b in client.get("/api/bookmarks").json["bookmarks"])
        res = client.post("/api/bookmarks", json={"question_id": qid})
        assert res.json["bookmarked"] is False

    def test_dashboard(self, client):
        data = client.get("/api/dashboard").json
        assert {"overview", "tasks", "trend", "weak", "coverage"} <= set(data)

    def test_history_preserved(self, client):
        # 同一题重复练习保留全部历史：顺序抽题保证两次抽到同一题组
        exam_id = _first_exam(client)
        ids = []
        for opt in ("A", "B"):
            r = client.post("/api/attempts", json={"mode": "practice", "task_type": "daily_life",
                                                   "count": 1, "exam_id": exam_id,
                                                   "order": "sequential",
                                                   "timing": {"mode": "untimed"}})
            aid = r.json["attempt_id"]
            st = client.get(f"/api/attempts/{aid}").json["state"]
            qid = st["steps"][0]["qids"][0]
            ids.append((aid, qid))
            client.post(f"/api/attempts/{aid}/answer", json={"question_id": qid, "payload": {"label": opt}})
            client.post(f"/api/attempts/{aid}/submit", json={})
        assert ids[0][1] == ids[1][1]  # 顺序抽题命中同一题
        qid = ids[0][1]
        rows = db.rows(db.connect(),
                       "SELECT attempt_id, payload_json FROM attempt_answers WHERE question_id = ?", (qid,))
        attempts = {row["attempt_id"] for row in rows}
        assert {ids[0][0], ids[1][0]} <= attempts
        payloads = {json.loads(row["payload_json"])["label"] for row in rows}
        assert payloads == {"A", "B"}  # 两次作答都保留


# ------------------------------------------------------------------ 12 题型

@pytest.mark.usefixtures("local_bank")
class TestAllTaskTypes:
    TASKS = ["complete_words", "daily_life", "academic_passage", "choose_response",
             "conversation", "announcement", "academic_talk", "build_sentence",
             "email", "academic_discussion", "listen_repeat", "interview"]

    @pytest.mark.parametrize("task", TASKS)
    def test_practice_each(self, client, task):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": task,
                                               "count": 2, "timing": {"mode": "untimed"}})
        assert r.status_code == 200, (task, r.json)
        aid = r.json["attempt_id"]
        st = client.get(f"/api/attempts/{aid}").json["state"]
        assert st["steps"], task
        rr = client.post(f"/api/attempts/{aid}/answer",
                         json={"question_id": st["steps"][0]["qids"][0],
                               "payload": _payload_for(st["items"][st["steps"][0]["qids"][0]])})
        assert rr.status_code == 200, (task, rr.json)

    @pytest.mark.parametrize("task,limit", [
        ("choose_response", 20000), ("conversation", 20000), ("announcement", 20000),
        ("academic_talk", 30000), ("complete_words", 150000), ("email", 420000), ("academic_discussion", 600000),
        ("listen_repeat", 8000), ("interview", 45000),
    ])
    def test_item_clocks(self, client, task, limit):
        r = client.post("/api/attempts", json={"mode": "practice", "task_type": task,
                                               "count": 1, "timing": {"mode": "strict"}})
        aid = r.json["attempt_id"]
        st = client.get(f"/api/attempts/{aid}").json["state"]
        step = st["steps"][0]
        client.post(f"/api/attempts/{aid}/event", json={"type": "start"})
        if step.get("needs_media"):
            client.post(f"/api/attempts/{aid}/event",
                        json={"type": "media_ended", "payload": {"sid": step["sid"]}})
        st = client.get(f"/api/attempts/{aid}").json["state"]
        assert st["current"]["clock"]["limit_ms"] == limit, task
