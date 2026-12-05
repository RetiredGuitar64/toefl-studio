"""Keep the speaking recording and its response together in local storage."""
import io
import json

from flask import Blueprint, request, send_file

from .. import db, get_conn, json_error, ok

bp = Blueprint("recordings", __name__, url_prefix="/api/attempts")
TYPES = {"audio/webm", "audio/ogg", "audio/mp4", "audio/wav", "audio/x-wav"}
MAX_BYTES = 12 * 1024 * 1024


@bp.route("/<attempt_id>/recordings/<qid>", methods=["POST", "GET"])
def recording(attempt_id, qid):
    conn = get_conn()
    if request.method == "GET":
        clip = db.row(conn, "SELECT mime, audio FROM recordings WHERE attempt_id=? AND question_id=?",
                      (attempt_id, qid))
        if clip is None:
            return json_error("没有这道题的录音", 404)
        response = send_file(io.BytesIO(clip["audio"]), mimetype=clip["mime"], conditional=True)
        response.headers["Cache-Control"] = "private, no-store"
        return response

    if request.mimetype not in TYPES:
        return json_error("不支持的录音格式", 415)
    if request.content_length and request.content_length > MAX_BYTES:
        return json_error("录音超过 12 MB，请缩短作答", 413)
    audio = request.stream.read(MAX_BYTES + 1)
    if len(audio) > MAX_BYTES:
        return json_error("录音超过 12 MB，请缩短作答", 413)
    duration = request.args.get("duration_ms", type=int)
    if not audio or duration is None or duration < 1:
        return json_error("录音为空或缺少时长")
    with db.transaction(conn):
        attempt = db.row(conn, "SELECT status,plan_json,current_json FROM attempts WHERE id=?", (attempt_id,))
        if not attempt:
            return json_error("找不到这次练习", 404)
        current = json.loads(attempt["current_json"])
        step = json.loads(attempt["plan_json"])["steps"][current["pos"]]
        if (attempt["status"] != "active" or not current["entered"] or qid not in step["qids"]
                or step["section"] != "SPEAKING"):
            return json_error("只能为当前口语题保存录音", 409)
        payload = {"answered": True, "recording_id": qid, "duration_ms": duration}
        now = db.now()
        conn.execute("""
            INSERT INTO recordings(attempt_id, question_id, mime, audio) VALUES (?,?,?,?)
            ON CONFLICT(attempt_id,question_id) DO UPDATE SET mime=excluded.mime, audio=excluded.audio
        """, (attempt_id, qid, request.mimetype, audio))
        conn.execute("""
            INSERT INTO attempt_answers(attempt_id,question_id,payload_json,status,time_spent_ms,answered_at,updated_at)
            VALUES(?,?,?,'subjective',?,?,?)
            ON CONFLICT(attempt_id,question_id) DO UPDATE SET payload_json=excluded.payload_json,
                status=excluded.status,time_spent_ms=excluded.time_spent_ms,updated_at=excluded.updated_at
        """, (attempt_id, qid, json.dumps(payload), duration, now, now))
        conn.execute("UPDATE attempts SET updated_at=? WHERE id=?", (now, attempt_id))
    return ok({"payload": payload})
