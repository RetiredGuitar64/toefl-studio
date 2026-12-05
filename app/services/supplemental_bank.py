"""Load normalized, source-labelled practice sets alongside the original bank."""
import hashlib
import json
from collections import Counter

from .. import config, db


def dumps(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def sync(conn, force=False):
    from .question_bank import SECTION_ORDER, OBJECTIVE_TASKS, TASK_TYPE_MAP, refresh_key_counts, validated_key

    directory = config.xianyu_dir()
    files = [(s, directory / (s.lower() + ".json")) for s in SECTION_ORDER]
    contents = {s: path.read_bytes() for s, path in files if path.exists()}
    if not contents:
        return
    signature = hashlib.sha256(b"".join(s.encode() + bytes(1) + b for s, b in contents.items())).hexdigest()
    if not force and signature == config.get_setting(conn, "xianyu_index_v2"):
        return
    by_exam = {}
    for section, content in contents.items():
        for date, groups in json.loads(content).items():
            if groups:
                by_exam.setdefault(date, {})[section] = groups
    for date, sections in by_exam.items():
        exam_id = "xianyu-" + date
        for table in ("questions", "question_groups", "sections"):
            conn.execute(f"DELETE FROM {table} WHERE exam_id=?", (exam_id,))
        title = date + " 场次题集"
        conn.execute("""INSERT INTO exams(id,title,status,section_order,source) VALUES(?,?,'published',?,'xianyu')
            ON CONFLICT(id) DO UPDATE SET title=excluded.title,section_order=excluded.section_order""",
            (exam_id, title, dumps(list(sections))))
        for sec_index, (section, groups) in enumerate(sections.items()):
            sid = exam_id + "-" + section.lower()
            conn.execute("INSERT INTO sections(id,exam_id,type,title,order_index) VALUES(?,?,?,?,?)",
                         (sid, exam_id, section, section.title(), sec_index))
            identities = Counter()
            for gi, group in enumerate(groups, 1):
                task = group["task_type"]
                if TASK_TYPE_MAP[task]["section"] != section:
                    raise ValueError(f"{date}: unexpected {task} in {section}")
                # Regenerated documents can reorder items. Keep saved answers
                # attached to the prompt and the recording actually presented.
                qids = []
                for question in group["questions"]:
                    identity = [task, group.get("stimulus"), question["render"], question.get("media")]
                    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()[:20]
                    identities[digest] += 1
                    qids.append(f"{sid}-{digest}-{identities[digest]}")
                gid = "g-" + qids[0]
                module = int(group.get("module") or 1)
                unit_total = 0
                questions = group["questions"]
                for qi, question in enumerate(questions, 1):
                    render = question["render"]
                    qid = qids[qi - 1]
                    obj = task in OBJECTIVE_TASKS
                    units = render["blank_count"] if task == "complete_words" else 1
                    unit_total += units
                    key = question.get("key")
                    if key is not None:
                        try:
                            key = validated_key({"objective":obj, "task_type":task, "render":render}, key)
                        except ValueError as exc:
                            raise ValueError(f"{qid}: {exc}") from exc
                        conn.execute("""INSERT INTO answer_keys(question_id,key_json,source,updated_at) VALUES(?,?,'xianyu',?)
                            ON CONFLICT(question_id) DO UPDATE SET key_json=excluded.key_json,updated_at=excluded.updated_at
                            WHERE answer_keys.source='xianyu'""", (qid, dumps(key), db.now()))
                    else:
                        conn.execute("DELETE FROM answer_keys WHERE question_id=? AND source='xianyu'", (qid,))
                    solution = dict(question.get("solution") or {})
                    if task in ("complete_words", "build_sentence") and isinstance(key, dict):
                        solution.update(key)
                    conn.execute("""INSERT INTO questions(id,group_id,exam_id,section_id,section_type,client_type,task_type,
                        module_index,order_index,render_json,solution_json,media_json,unit_count,objective)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (qid, gid, exam_id, sid, section, task, task,
                        module, qi, dumps(render), dumps(solution),
                        dumps(question.get("media") or {}), units, obj))
                conn.execute("""INSERT INTO question_groups(id,exam_id,section_id,section_type,client_type,task_type,
                    module_index,order_index,stimulus_json,intro_json,solution_json,question_count,unit_count)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (gid, exam_id, sid, section, task, task, module, gi,
                    dumps(group.get("stimulus") or {}), dumps(group.get("intro") or {}),
                    dumps(group.get("solution") or {}), len(questions), unit_total))
    conn.execute("""DELETE FROM answer_keys WHERE source='xianyu'
                    AND NOT EXISTS (SELECT 1 FROM questions WHERE id=answer_keys.question_id)""")
    refresh_key_counts(conn)
    config.set_setting(conn, "xianyu_index_v2", signature)
