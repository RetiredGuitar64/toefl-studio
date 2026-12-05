"""Fixed words between movable tiles must survive import, grading and index upgrades."""
import json

import pytest

from app import db
from app.services import grading, question_bank


PARTS = ["The studio", None, "when", None, "."]
CONTENT = {
    "sentenceTemplate": PARTS,
    "templateText2": "The studio {opens} when {class ends}.",
    "correctSentence": "The studio opens when class ends.",
    "correctOrderedWords": ["opens", "class ends"],
    "words": ["class ends", "opens", "open"],
}


@pytest.mark.parametrize("raw_template", [PARTS, None, [None]])
def test_sentence_template_retains_internal_fixed_word(raw_template):
    question = {"id": "q", "content": {**CONTENT, "sentenceTemplate": raw_template}}
    built = question_bank.build_question(question, {}, "build_sentence")
    assert built["render"]["sentence_template"] == PARTS
    assert built["render"]["slot_count"] == 2
    assert "ordered" not in built["render"]
    assert grading.grade_sentence(built, {"order": [1, 0]}, built["solution"])["correct"]
    partial = grading.grade_sentence(built, {"order": [None, 0]}, built["solution"])
    assert partial["answered_units"] == 1 and not partial["correct"]
    assert not grading.is_answered("build_sentence", {"order": []})


def test_existing_index_upgrades_only_missing_template(tmp_path, monkeypatch):
    group = {"id": "group", "clientQuestionType": "SENTENCE_BUILDING",
             "questions": [{"id": "q", "content": CONTENT}]}
    section = {"id": "section", "type": "WRITING", "order": 1, "questionGroups": [group]}
    source = tmp_path / "bank.json"
    source.write_text(json.dumps([{"id": "exam", "title": "Mock", "sections": [section]}]),
                      encoding="utf-8")
    monkeypatch.setattr(question_bank, "load_overrides", lambda: {})
    conn = db.connect(":memory:")
    try:
        db.init_db(conn)
        question_bank.import_bank(conn, source)
        conn.execute("""UPDATE questions SET render_json=json_set(
                     json_remove(render_json, '$.sentence_template'), '$.saved_field', 'keep')""")
        conn.execute("UPDATE answer_keys SET source='manual' WHERE question_id='q'")
        conn.commit()
        assert question_bank.import_bank(conn, source)["skipped"]
        upgraded = question_bank.get_question(conn, "q")
        assert upgraded["render"]["sentence_template"] == PARTS
        assert upgraded["render"]["saved_field"] == "keep"
        assert db.one_value(conn, "SELECT source FROM answer_keys WHERE question_id='q'") == "manual"
        assert question_bank.get_answer_key(conn, "q") == {"ordered": CONTENT["correctOrderedWords"]}
        assert question_bank.import_bank(conn, source)["skipped"]
        assert question_bank.get_question(conn, "q") == upgraded
    finally:
        conn.close()
