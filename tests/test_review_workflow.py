"""Exercise scoring, retry, and recording durability through the public endpoints."""
import pytest

from app import create_app, db
from app.services import question_bank


@pytest.fixture(scope="module")
def client(tmp_path_factory, local_bank):
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("TOEFL_DATABASE", str(tmp_path_factory.mktemp("review") / "bank.db"))
        yield create_app().test_client()


def retry(client, task, qid):
    response = client.post("/api/attempts", json={
        "mode":"practice", "task_type":task, "question_id":qid, "count":1,
        "timing":{"mode":"untimed", "instant_feedback":True}
    })
    state = response.json["state"]
    assert [q for step in state["steps"] for q in step["qids"]] == [qid]
    path = "/api/attempts/" + response.json["attempt_id"]
    assert client.post(path+"/event", json={"type":"start"}).status_code == 200
    return path


def test_review_snapshots_reference_and_manual_priority(client):
    conn = db.connect()
    qid = conn.execute("select id from questions where task_type='daily_life' and keyed=1 limit 1").fetchone()[0]
    q = question_bank.get_question(conn, qid)
    original = question_bank.get_answer_key(conn, qid)
    given = question_bank.validated_key(q, original)[0]
    path = retry(client, "daily_life", qid)
    assert client.post(path+"/answer", json={"question_id":qid, "payload":{"label":given}}).json["correct"]
    assert client.post(path+"/submit").status_code == 200
    alternative = next(o["label"] for o in q["render"]["options"] if o["label"] != given)
    assert client.post("/api/admin/answer-keys",json={"question_id":qid,"key":alternative}).status_code == 200
    question_bank.import_bank(conn)
    assert question_bank.get_answer_key(conn,qid) == [alternative]
    report = client.get(path+"/report").json["report"]
    assert report["items"][0]["answer_key"] == original
    assert report["summary"]["accuracy"] == 1
    conn.close()


def test_recording_replay_and_cascade(client):
    conn = db.connect()
    qid = conn.execute("select id from questions where task_type='interview' limit 1").fetchone()[0]
    conn.close()
    path = retry(client, "interview", qid)
    endpoint = path+"/recordings/"+qid
    assert client.post(endpoint+"?duration_ms=250", data=b"", content_type="audio/webm").status_code == 400
    assert client.post(endpoint+"?duration_ms=250", data=b"local audio", content_type="audio/webm").status_code == 200
    client.post(path+"/submit")
    report = client.get(path+"/report").json["report"]
    assert report["items"][0]["payload"]["recording_id"] == qid
    assert report["summary"]["answered"] == 1 and report["summary"]["accuracy"] is None
    assert client.get(endpoint).data == b"local audio"
    assert client.post(endpoint+"?duration_ms=250",data=b"changed",content_type="audio/webm").status_code == 409
    assert client.delete(path).status_code == 200
    assert client.get(endpoint).status_code == 404
