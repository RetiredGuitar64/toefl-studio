#!/usr/bin/env python3
"""题库完整性与可运行性校验。

检查内容
--------
1. 原始 JSON 结构：试卷/科目/题组/题目数量、题型映射、未知题型。
2. 索引一致性：题目渲染产物、评分单位、答案键覆盖率。
3. 媒体文件：audio / image / video 是否都存在于本地 assets 目录。
4. 计划编排：每套试卷的全套 / 单科 / 单模块计划能否生成，听力题组是否只播一次。
5. 计时参数：阅读模块、听力逐题、写作、口语限额是否符合配置。

用法：.venv/bin/python tools/validate_bank.py [--json]
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, db  # noqa: E402
from app.services import exam_engine, question_bank, timer  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="只输出 JSON 结果")
    args = parser.parse_args()

    db.ensure_dirs()
    conn = db.connect()
    db.init_db(conn)
    question_bank.import_bank(conn)
    report: dict = {"errors": [], "warnings": [], "info": {}}

    source = config.bank_source()
    report["info"]["source"] = str(source)
    raw = json.loads(source.read_text(encoding="utf-8")) if source.is_file() else []
    report["info"]["exams_in_json"] = len(raw)

    # 1. 原始结构
    counts = Counter()
    unknown = Counter()
    for exam in raw:
        for section in exam.get("sections") or []:
            for group in section.get("questionGroups") or []:
                counts[(section["type"], group.get("clientQuestionType"))] += 1
                try:
                    question_bank._task_type(group)
                except ValueError:
                    unknown[group.get("clientQuestionType")] += 1
    report["info"]["group_types"] = {f"{k[0]}/{k[1]}": v for k, v in sorted(counts.items())}
    if unknown:
        report["errors"].append(f"未知题型: {dict(unknown)}")

    # 2. 索引一致性
    stats = question_bank.bank_stats(conn)
    report["info"]["db"] = stats
    bad_render = db.rows(conn, "SELECT id, task_type FROM questions WHERE render_json IS NULL "
                              "OR render_json = '{}' OR render_json = 'null'")
    if bad_render:
        report["errors"].append(f"渲染为空的题目 {len(bad_render)} 道，例如 {bad_render[0]['id']}")

    for row in db.rows(conn, "SELECT id, render_json, solution_json, unit_count FROM questions "
                             "WHERE task_type = 'complete_words'"):
        render = json.loads(row["render_json"])
        solution = json.loads(row["solution_json"] or "{}")
        blanks = render.get("blank_count") or 0
        if blanks != len(solution.get("blanks") or []) or blanks != row["unit_count"]:
            report["errors"].append(f"填空单位不一致 {row['id']}: blanks={blanks} units={row['unit_count']}")
            break

    for row in db.rows(conn, "SELECT id, render_json, solution_json FROM questions "
                             "WHERE task_type = 'build_sentence'"):
        render = json.loads(row["render_json"])
        solution = json.loads(row["solution_json"] or "{}")
        if render.get("slot_count") != len(solution.get("ordered") or []):
            report["errors"].append(f"组句槽位与答案不一致 {row['id']}")
            break
        if not render.get("tiles"):
            report["errors"].append(f"组句缺少词块 {row['id']}")
            break

    coverage = {
        "objective_questions": db.one_value(conn, "SELECT COUNT(*) FROM questions WHERE objective=1", default=0),
        "keyed_questions": db.one_value(conn, "SELECT COUNT(*) FROM questions WHERE objective=1 AND keyed=1", default=0),
    }
    report["info"]["coverage"] = coverage
    if coverage["keyed_questions"] < coverage["objective_questions"]:
        report["warnings"].append(
            f"有 {coverage['objective_questions'] - coverage['keyed_questions']} 道客观题缺少答案键"
            f"（可到 /admin/answers 核对或补录）")

    # 3. 媒体
    missing_media = []
    root = config.media_root()
    report["info"]["media_root"] = str(root)
    for row in db.rows(conn, "SELECT id, media_json FROM questions WHERE media_json IS NOT NULL"):
        media = json.loads(row["media_json"] or "{}")
        for kind, name in media.items():
            if not config.media_path(name).is_file():
                missing_media.append((row["id"], kind, name))
    for row in db.rows(conn, "SELECT id, stimulus_json, intro_json FROM question_groups"):
        stim = json.loads(row["stimulus_json"] or "{}")
        intro = json.loads(row["intro_json"] or "{}")
        for name in [stim.get("audio"), stim.get("video"), stim.get("image"),
                     intro.get("audio"), intro.get("image"), intro.get("narration")]:
            if name and not config.media_path(name).is_file():
                missing_media.append((row["id"], "group", name))
    if missing_media:
        report["warnings"].append(f"缺失媒体 {len(missing_media)} 处，例如 {missing_media[:3]}")
    report["info"]["missing_media"] = len(missing_media)

    # 4. 计划编排
    rules = config.resolve_rules(conn, "standard")
    plan_errors = 0
    plan_stats = Counter()
    for exam in db.rows(conn, "SELECT id, title FROM exams ORDER BY title"):
        try:
            plan = exam_engine.build_plan(conn, {"mode": "full", "exam_id": exam["id"],
                                                 "timing": {"mode": "strict"}}, rules)
        except exam_engine.EngineError as exc:
            report["errors"].append(f"整卷计划失败 {exam['title']}: {exc.message}")
            plan_errors += 1
            continue
        plan_stats["full_steps"] += plan["total_steps"]
        for section in plan["sections"]:
            for module in section["modules"]:
                plan_stats["modules"] += 1
                for step in module["steps"]:
                    plan_stats[f"step:{step['task_type']}"] += 1
            # 听力题组只播一次：一个题组应只出现一个 first_in_group 标记
            firsts = defaultdict(int)
            for step in [s for s in plan["steps"] if s["section"] == "LISTENING"]:
                if step.get("first_in_group"):
                    firsts[step["group_id"]] += 1
            dup = {g: c for g, c in firsts.items() if c > 1}
            if dup:
                report["errors"].append(f"听力题组重复首次播放 {exam['title']}: {list(dup)[:3]}")

        for section in plan["sections"]:
            section_type = section["type"]
            scopes = [("section", None)]
            if section_type in ("READING", "LISTENING"):
                scopes.extend(("module", module["index"]) for module in section["modules"])
            for mode, module in scopes:
                try:
                    exam_engine.build_plan(conn, {"mode": mode, "exam_id": exam["id"], "section": section_type,
                                                   "module": module, "timing": {"mode": "strict"}}, rules)
                except exam_engine.EngineError as exc:
                    report["errors"].append(f"计划失败 {exam['title']}/{section_type}/{module}: {exc.message}")
        plan_stats["exams_checked"] += 1
    report["info"]["plan_stats"] = dict(plan_stats)

    # 5. 计时参数
    reading_limits = {}
    for idx, name in ((1, "module_1"), (2, "module_2")):
        reading_limits[idx] = timer.reading_module_limit(rules, idx, 18)
    report["info"]["timing"] = {
        "reading_module_limits": reading_limits,
        "listening": {k: timer.listening_limit(rules, k) for k in
                      ("choose_response", "conversation", "announcement", "academic_talk")},
        "writing": {k: timer.writing_block_limit(rules, k, 10) for k in
                    ("build_sentence", "email", "academic_discussion")},
        "speaking": {k: [timer.speaking_record_seconds(rules, k, i) for i in range(7)]
                     for k in ("listen_repeat", "interview")},
    }
    expected = {
        "reading_module_limits": {1: 1170, 2: 540},
        "listening": {"choose_response": 20, "conversation": 20, "announcement": 20, "academic_talk": 30},
        "writing": {"build_sentence": 410, "email": 420, "academic_discussion": 600},
    }
    for key, value in expected.items():
        if report["info"]["timing"][key] != value:
            report["errors"].append(f"计时参数与配置不符 {key}: {report['info']['timing'][key]} != {value}")
    if report["info"]["timing"]["speaking"]["listen_repeat"][:7] != [8, 8, 10, 10, 10, 12, 12]:
        report["errors"].append("听音复述录音时长不符合配置")
    if report["info"]["timing"]["speaking"]["interview"][:4] != [45, 45, 45, 45]:
        report["errors"].append("面试录音时长不符合配置")

    conn.close()
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print("=" * 70)
        print(f"题库来源: {report['info']['source']}")
        print(f"试卷: {stats['exams']}  题组: {stats['groups']}  题目: {stats['questions']}  "
              f"评分单位: {stats['units']}")
        print(f"客观题单位: {stats['objective_units']}  可判分单位: {stats['keyed_units']}  "
              f"主观题单位: {stats['subjective_units']}")
        print(f"答案键覆盖: {coverage['keyed_questions']}/{coverage['objective_questions']} 道客观题")
        print(f"媒体缺失: {report['info']['missing_media']} 处（root={report['info']['media_root']}）")
        print(f"计划编排: {report['info']['plan_stats']}")
        print("-" * 70)
        if report["warnings"]:
            print("提示:")
            for w in report["warnings"]:
                print("  ! " + w)
        if report["errors"]:
            print("错误:")
            for e in report["errors"]:
                print("  x " + e)
            return 1
        print("校验通过：无错误")
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())