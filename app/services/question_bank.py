"""题库适配层：把 TOEFLHUB_exams_LOCALIZED.json 归一化成可渲染 / 可判分的结构。

设计要点
--------
* 原始 JSON 只读，不修改；所有归一化结果写入 SQLite（exams / sections /
  question_groups / questions / answer_keys）。
* 严格区分三种数量：题目对象数（questions）、页面数（steps，由 exam_engine
  组装）、评分单位数（unit_count，例如 Complete the Words 一题 10 个单位）。
* ``render_json`` 只包含渲染所需内容，绝不含正确答案；答案、解析、听力原文、
  范文放在 ``solution_json``，只在交卷/复盘接口返回。
* 媒体一律转为本地文件名，并校验 assets 目录中是否真实存在。
"""
from __future__ import annotations

import hashlib
import json
import random
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .. import config, db
from . import supplemental_bank

# --------------------------------------------------------------------------- 题型

TASK_TYPES: List[Dict[str, str]] = [
    {"slug": "complete_words", "section": "READING", "en": "Complete the Words", "zh": "单词补全", "page": "passage_blanks"},
    {"slug": "daily_life", "section": "READING", "en": "Read in Daily Life", "zh": "日常阅读", "page": "split"},
    {"slug": "academic_passage", "section": "READING", "en": "Read an Academic Passage", "zh": "学术阅读", "page": "split"},
    {"slug": "choose_response", "section": "LISTENING", "en": "Listen and Choose a Response", "zh": "听音选答", "page": "single"},
    {"slug": "conversation", "section": "LISTENING", "en": "Listen to a Conversation", "zh": "听力对话", "page": "audio_group"},
    {"slug": "announcement", "section": "LISTENING", "en": "Listen to an Announcement", "zh": "校园公告", "page": "audio_group"},
    {"slug": "academic_talk", "section": "LISTENING", "en": "Listen to an Academic Talk", "zh": "学术讲座", "page": "audio_group"},
    {"slug": "build_sentence", "section": "WRITING", "en": "Build a Sentence", "zh": "组句", "page": "single"},
    {"slug": "email", "section": "WRITING", "en": "Write an Email", "zh": "邮件写作", "page": "split_editor"},
    {"slug": "academic_discussion", "section": "WRITING", "en": "Write for an Academic Discussion", "zh": "学术讨论", "page": "split_editor"},
    {"slug": "listen_repeat", "section": "SPEAKING", "en": "Listen and Repeat", "zh": "听音复述", "page": "record"},
    {"slug": "interview", "section": "SPEAKING", "en": "Take an Interview", "zh": "虚拟面试", "page": "record"},
]
TASK_TYPE_MAP: Dict[str, Dict[str, str]] = {t["slug"]: t for t in TASK_TYPES}

SECTION_LABELS = {
    "READING": "Reading",
    "LISTENING": "Listening",
    "WRITING": "Writing",
    "SPEAKING": "Speaking",
}
SECTION_ORDER = ["READING", "LISTENING", "WRITING", "SPEAKING"]

SUBJECTIVE_TASKS = {"email", "academic_discussion", "listen_repeat", "interview"}
OBJECTIVE_TASKS = {"complete_words", "daily_life", "academic_passage", "choose_response",
                   "conversation", "announcement", "academic_talk", "build_sentence"}

# --------------------------------------------------------------------- 媒体工具

_MEDIA_CACHE: Dict[str, Optional[str]] = {}
_MEDIA_ROOT: Optional[Path] = None


def _media_root() -> Path:
    global _MEDIA_ROOT
    if _MEDIA_ROOT is None:
        _MEDIA_ROOT = config.media_root()
    return _MEDIA_ROOT


def reset_media_cache() -> None:
    global _MEDIA_ROOT
    _MEDIA_CACHE.clear()
    _MEDIA_ROOT = None


def _sanitize_url(url: str) -> str:
    base = url.split("?")[0].split("#")[0]
    return base.replace("https://", "https:__").replace("http://", "http:__").replace("/", "_")


def locate_media(value: Optional[str]) -> Optional[Dict[str, Any]]:
    """把 JSON 里的媒体引用解析为本地文件信息；找不到返回 None。"""
    if not value or not isinstance(value, str):
        return None
    key = value
    if key in _MEDIA_CACHE:
        return _MEDIA_CACHE[key]  # type: ignore[return-value]

    candidates: List[str] = []
    if value.startswith("http://") or value.startswith("https://"):
        candidates.append(_sanitize_url(value))
    raw = value.split("?")[0]
    if raw.startswith("assets/"):
        candidates.append(raw[len("assets/"):])
    candidates.append(raw)
    candidates.append(Path(raw).name)

    root = _media_root()
    found: Optional[Dict[str, Any]] = None
    for cand in candidates:
        if not cand:
            continue
        p = root / cand
        if p.is_file() and p.stat().st_size > 0:
            kind = "video" if p.suffix.lower() in (".mp4", ".webm", ".mov") else (
                "audio" if p.suffix.lower() in (".mp3", ".m4a", ".wav", ".ogg") else "image")
            found = {"file": cand, "name": p.name, "kind": kind, "size": p.stat().st_size}
            break
    _MEDIA_CACHE[key] = found
    return found


_IMG_RE = re.compile(r"<img\b[^>]*>", re.I)
_SRC_RE = re.compile(r'src\s*=\s*"([^"]+)"', re.I)
_AHREF_RE = re.compile(r'(<a\b[^>]*?)href\s*=\s*"(https?://[^"]+)"', re.I)


_NBSP_RE = re.compile(r"&nbsp;|&#160;|&#xa0;|\\u00a0", re.I)


def rewrite_html(html: Optional[str]) -> str:
    """把富文本里的远程图片改成本地地址；找不到本地文件的图移除（离线可用）。"""
    if not html:
        return ""
    html = str(html)
    # 题库用 &nbsp; 连接每个单词，会导致整段不可换行、横向溢出
    html = html.replace("\u00a0", " ")
    html = _NBSP_RE.sub(" ", html)

    def _img(match):
        tag = match.group(0)
        src = _SRC_RE.search(tag)
        if not src:
            return ""
        local = locate_media(src.group(1))
        if local and local["kind"] == "image":
            return f'<img src="/media/{local["file"]}" alt="illustration" loading="lazy">'
        alt = re.search(r'alt\s*=\s*"([^"]*)"', tag, re.I)
        label = (alt.group(1) if alt else "").strip()
        return f'<span class="img-missing">{_escape(label or "image unavailable offline")}</span>'

    html = _IMG_RE.sub(_img, html)
    html = _AHREF_RE.sub(r'\1href="#"', html)
    return html


def _escape(text: str) -> str:
    return (text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;"))


def _clean(text: Optional[str]) -> str:
    return (text or "").replace("\u00a0", " ").strip()


# ------------------------------------------------------------------ 结构归一化

def _task_type(group: Dict[str, Any]) -> str:
    ct = group.get("clientQuestionType") or ""
    if ct == "FILL_IN_BLANK":
        return "complete_words"
    if ct == "DAILY_READING":
        return "daily_life"
    if ct == "ACADEMIC_READING":
        return "academic_passage"
    if ct == "SITUATIONAL_RESPONSE":
        return "choose_response"
    if ct == "CAMPUS_ANNOUNCEMENT":
        return "announcement"
    if ct == "DIALOGUE_LECTURE":
        return "academic_talk" if _is_talk(group) else "conversation"
    if ct == "SENTENCE_BUILDING":
        return "build_sentence"
    if ct == "EMAIL_WRITING":
        return "email"
    if ct == "ACADEMIC_DISCUSSION":
        return "academic_discussion"
    if ct == "LISTEN_REPEAT":
        return "listen_repeat"
    if ct == "VIRTUAL_INTERVIEW":
        return "interview"
    raise ValueError(f"未知题型 clientQuestionType={ct!r}")


def _is_talk(group: Dict[str, Any]) -> bool:
    title = _clean((group.get("introPage") or {}).get("title"))
    if title:
        low = title.lower()
        if low.startswith("conversation") or "conversation" in low:
            return False
        if "talk" in low or "lecture" in low:
            return True
    transcript = ((group.get("stimulus") or {}).get("audioTranscript") or "")
    speakers = set(m.lower() for m in re.findall(r"^\s*([A-Za-z][A-Za-z ]{1,20}):", transcript, re.M))
    if speakers & {"professor", "narrator", "instructor", "teacher", "host"}:
        return True
    return False


def parse_fill_text(text: str) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """把 "tog{ether}" 解析成 [{'t':'text','v':'tog'}, {'t':'blank','i':0,'len':5}]。"""
    segments: List[Dict[str, Any]] = []
    blanks: List[Dict[str, Any]] = []
    pos = 0
    for m in re.finditer(r"\{([^{}]*)\}", text or ""):
        if m.start() > pos:
            segments.append({"t": "text", "v": text[pos:m.start()]})
        word = m.group(1)
        idx = len(blanks)
        blanks.append({"i": idx, "len": len(word), "answer": word})
        segments.append({"t": "blank", "i": idx, "len": len(word)})
        pos = m.end()
    if pos < len(text or ""):
        segments.append({"t": "text", "v": text[pos:]})
    return segments, blanks


def _stable_tiles(words: List[str], seed: str) -> List[Dict[str, Any]]:
    seed_int = int(hashlib.sha1(seed.encode("utf-8")).hexdigest()[:12], 16)
    rnd = random.Random(seed_int)
    order = list(range(len(words)))
    rnd.shuffle(order)
    return [{"i": i, "t": words[i]} for i in order]


def _split_sentence_template(content: Dict[str, Any]) -> Tuple[str, str, List[str]]:
    """返回 (固定前缀, 固定后缀, 正确词块序列)。"""
    ordered = [_clean(w) for w in (content.get("correctOrderedWords") or [])]
    template = content.get("templateText2") or ""
    if template and "{" in template:
        first = template.find("{")
        last = template.rfind("}")
        prefix = template[:first].replace("{", "")
        suffix = template[last + 1:]
        return prefix.rstrip(), suffix.lstrip() if suffix.strip() else "", ordered
    # 少数数据没有 templateText2，用 correctSentence 反推固定部分
    sentence = _clean(content.get("correctSentence"))
    if not ordered or not sentence:
        return "", "", ordered
    start = sentence.find(ordered[0])
    end = sentence.rfind(ordered[-1])
    if start < 0 or end < 0:
        return "", "", ordered
    prefix = sentence[:start]
    suffix = sentence[end + len(ordered[-1]):]
    return prefix, suffix, ordered


def _sentence_parts(content: Dict[str, Any], prefix: str, suffix: str, slots: int) -> List[Optional[str]]:
    """Public template. None represents one movable tile, strings are printed on the page."""
    parts = content.get("sentenceTemplate")
    if isinstance(parts, list) and parts.count(None) == slots and all(
        p is None or isinstance(p, str) for p in parts
    ):
        return parts
    marked = content.get("templateText2") or ""
    gaps = list(re.finditer(r"\{[^{}]*\}", marked))
    if gaps and len(gaps) == slots:
        parts, end = [], 0
        for gap in gaps:
            if fixed := marked[end:gap.start()].strip():
                parts.append(fixed)
            parts.append(None)
            end = gap.end()
        if fixed := marked[end:].strip():
            parts.append(fixed)
        return parts
    return ([prefix] if prefix else []) + [None] * slots + ([suffix] if suffix else [])


# ------------------------------------------------------------------ 题目渲染

def option_text(text):
    return re.sub(r"\s*[✓✔✅]\ufe0f?\s*$", "", _clean(text))


def build_question(question: Dict[str, Any], group: Dict[str, Any], task_type: str) -> Dict[str, Any]:
    content = question.get("content") or {}
    render: Dict[str, Any] = {}
    solution: Dict[str, Any] = {}
    media: Dict[str, Any] = {}
    keyed = False
    units = 1

    if task_type == "complete_words":
        text = content.get("text") or ""
        segments, blanks = parse_fill_text(text)
        units = max(1, len(blanks))
        render = {
            "segments": segments,
            "blank_count": len(blanks),
            "direction": rewrite_html(content.get("direction") or ""),
        }
        solution = {"blanks": [{"i": b["i"], "answers": [b["answer"]]} for b in blanks]}
        keyed = bool(blanks)

    elif task_type in ("daily_life", "academic_passage", "choose_response",
                       "conversation", "announcement", "academic_talk"):
        options = [{"label": str(o.get("label") or ""), "text": option_text(o.get("text"))}
                   for o in (content.get("options") or []) if isinstance(o, dict)]
        render = {"question": _clean(content.get("questionText")), "options": options}
        if task_type == "choose_response":
            for field in ("audioUrl", "imageUrl"):
                asset = locate_media(content.get(field))
                if asset:
                    media[asset["kind"]] = asset["file"]
            solution["transcript"] = _clean(content.get("transcript"))

    elif task_type == "build_sentence":
        prefix, suffix, ordered = _split_sentence_template(content)
        words = [_clean(w) for w in (content.get("words") or [])]
        section = SECTION_LABELS.get("WRITING")
        render = {
            "prompt": _clean(content.get("prompt")),
            "prefix": prefix,
            "suffix": suffix,
            "sentence_template": _sentence_parts(content, prefix, suffix, len(ordered)),
            "tiles": _stable_tiles(words, question["id"]),
            "slot_count": len(ordered),
            "context": _sentence_context(content.get("context")),
            "section_label": section,
        }
        solution = {
            "ordered": ordered,
            "sentence": _clean(content.get("correctSentence")),
            "explanation": rewrite_html(content.get("explanation") or ""),
        }
        keyed = bool(ordered)

    elif task_type in ("email", "academic_discussion"):
        render = {
            "prompt_html": rewrite_html(content.get("prompt") or ""),
            "response_header_html": rewrite_html(content.get("responseHeader") or ""),
            "min_words": content.get("minWords") or 100,
            "topic": content.get("topic") or "",
            "sub_type": content.get("subType") or "",
            "direction_html": rewrite_html(content.get("direction") or ""),
        }
        solution = {
            "sample_answer": rewrite_html(content.get("sampleAnswer") or ""),
            "min_words": content.get("minWords") or 100,
        }

    elif task_type in ("listen_repeat", "interview"):
        audio = locate_media(content.get("audioUrl"))
        image = locate_media(content.get("imageUrl"))
        prompt = _clean(content.get("prompt"))
        if audio:
            media["video" if audio["kind"] == "video" else "audio"] = audio["file"]
        if image and image["kind"] == "image":
            media["image"] = image["file"]
        render = {"prompt": prompt, "prompt_hidden": True}
        solution = {
            "transcript": _clean(content.get("transcript")),
            "sample_answer": _clean(content.get("sampleAnswer")),
        }

    else:  # pragma: no cover - 兜底
        render = {"raw": True}

    return {
        "render": render,
        "solution": solution,
        "media": media,
        "keyed": keyed,
        "units": units,
        "objective": 1 if task_type in OBJECTIVE_TASKS else 0,
        "question_type": question.get("type"),
        "answer_type": question.get("answerType"),
        "meta": {"version": question.get("version"), "display_label": question.get("displayLabel")},
    }


def _sentence_context(context: Any) -> Dict[str, Any]:
    if not isinstance(context, dict):
        return {}
    out = {}
    for key in ("speaker1", "speaker2"):
        spk = context.get(key)
        if isinstance(spk, dict):
            out[key] = {
                "name": _clean(spk.get("name")),
                "text": _clean(spk.get("text")),
                "avatar": (locate_media(spk.get("avatar")) or {}).get("file") if locate_media(spk.get("avatar")) else None,
            }
    return out


def build_group_stimulus(group: Dict[str, Any], task_type: str) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """归一化材料区（左栏）与材料相关答案（听力原文等，仅复盘可见）。"""
    stimulus = group.get("stimulus") or {}
    intro = group.get("introPage") or {}
    kind = stimulus.get("type")
    render: Dict[str, Any] = {"kind": "none"}
    solution: Dict[str, Any] = {}

    if kind == "passage":
        render = {
            "kind": "passage",
            "title": _clean(stimulus.get("title")),
            "html": rewrite_html(stimulus.get("passage") or ""),
        }
    elif kind == "social_post":
        post = stimulus.get("socialPost") or {}
        render = {
            "kind": "social_post",
            "headline": _clean(post.get("headline")),
            "author": _clean(post.get("author")),
            "handle": _clean(post.get("handle")),
            "timestamp": _clean(post.get("timestamp")),
            "body": _clean(post.get("body")),
            "comments": [{"author": _clean(c.get("author")), "text": _clean(c.get("text"))}
                         for c in (post.get("comments") or []) if isinstance(c, dict)],
        }
    elif kind == "email":
        mail = stimulus.get("email") or {}
        render = {
            "kind": "email",
            "from": _clean(mail.get("from")),
            "to": _clean(mail.get("to")),
            "subject": _clean(mail.get("subject")),
            "date": _clean(mail.get("date")),
            "body": _clean(mail.get("body")),
        }
    elif kind == "text_chain":
        render = {
            "kind": "messages",
            "messages": [{"sender": _clean(m.get("sender")), "text": _clean(m.get("text")),
                          "time": _clean(m.get("time"))}
                         for m in (stimulus.get("textMessages") or []) if isinstance(m, dict)],
        }
    elif kind == "audio_scene":
        audio = locate_media(stimulus.get("audioUrl"))
        image = locate_media(stimulus.get("imageUrl"))
        render = {
            "kind": "audio_scene",
            "audio": audio["file"] if audio and audio["kind"] == "audio" else None,
            "video": audio["file"] if audio and audio["kind"] == "video" else None,
            "image": image["file"] if image and image["kind"] == "image" else None,
        }
        solution = {"transcript": _clean(stimulus.get("audioTranscript"))}
    elif kind:
        render = {"kind": "unknown", "raw_type": kind}

    intro_render: Dict[str, Any] = {"title": "", "audio": None, "image": None,
                                    "auto_play": bool(intro.get("autoPlay")),
                                    "wait_for_audio": bool(intro.get("waitForAudio")),
                                    "paragraphs": []}
    if intro:
        if intro.get("title"):
            intro_render["title"] = _clean(intro.get("title"))
        intro_audio = locate_media(intro.get("audioUrl"))
        if intro_audio:
            intro_render["audio"] = intro_audio["file"]
        intro_image = locate_media(intro.get("imageUrl"))
        if intro_image:
            intro_render["image"] = intro_image["file"]
            intro_render["image_kind"] = intro_image["kind"]
        intro_render["paragraphs"] = [rewrite_html(p) for p in (intro.get("paragraphs") or [])]

    if stimulus.get("narrationAudioUrl"):
        narr = locate_media(stimulus.get("narrationAudioUrl"))
        if narr:
            intro_render["narration"] = narr["file"]
            intro_render["narration_kind"] = narr["kind"]

    return {"stimulus": render, "intro": intro_render}, solution


# --------------------------------------------------------------------- 导入

def _module_map(groups: List[Dict[str, Any]]) -> Dict[str, int]:
    values = {g.get("moduleIndex") for g in groups if isinstance(g.get("moduleIndex"), int)}
    mapping: Dict[str, int] = {}
    if not values:
        return {g["id"]: 1 for g in groups}
    low, high = min(values), max(values)
    both = len(values) > 1
    for g in groups:
        idx = g.get("moduleIndex")
        idx = idx if isinstance(idx, int) else low
        if not both:
            mapping[g["id"]] = 1
        elif low == 1:
            mapping[g["id"]] = max(1, idx)
        else:
            mapping[g["id"]] = max(1, idx + 1)
    return mapping


def load_overrides() -> Dict[str, Any]:
    path = config.resolve_path(config.app_config().get("answer_key_overrides") or "config/answer_key_overrides.json")
    keys = {}
    for file in (*sorted(config.CONFIG_DIR.glob("listening_*.json")), path):
        if file.is_file():
            data = json.loads(file.read_text(encoding="utf-8"))
            keys.update(data.get("keys", data))
    return keys


def snapshot_keys(conn, plan):
    ids = [qid for step in plan["steps"] for qid in step["qids"]]
    rows = conn.execute("SELECT k.question_id,k.key_json,q.unit_count FROM answer_keys k "
                        "JOIN questions q ON q.id=k.question_id WHERE q.objective=1 "
                        "AND k.question_id IN (SELECT value FROM json_each(?))", (json.dumps(ids),))
    keys, units = {}, 0
    for row in rows:
        keys[row["question_id"]] = json.loads(row["key_json"])
        units += row["unit_count"]
    return keys, units


def preserve_submitted_keys(conn):
    for row in db.rows(conn, "SELECT id,plan_json,meta_json FROM attempts WHERE status='submitted' "
                       "AND json_extract(meta_json,'$.scoring_keys') IS NULL"):
        meta = json.loads(row["meta_json"] or "{}")
        meta["scoring_keys"], _ = snapshot_keys(conn, json.loads(row["plan_json"]))
        conn.execute("UPDATE attempts SET meta_json=? WHERE id=?", (json.dumps(meta), row["id"]))


def sync_reference_keys(conn, overrides):
    changed = False
    for qid, key in overrides.items():
        result = conn.execute("""
            INSERT INTO answer_keys(question_id, key_json, source, updated_at)
            SELECT id, ?, 'override', ? FROM questions WHERE id=? AND objective=1
            ON CONFLICT(question_id) DO UPDATE SET key_json=excluded.key_json,
                source=excluded.source, updated_at=excluded.updated_at
            WHERE answer_keys.source IN ('derived','override') AND answer_keys.key_json != excluded.key_json
        """, (json.dumps(key, ensure_ascii=False), db.now(), qid))
        changed |= result.rowcount > 0
    if changed:
        refresh_key_counts(conn)


def refresh_key_counts(conn):
    conn.execute("UPDATE questions SET keyed=1 WHERE keyed=0 AND objective=1 "
                 "AND EXISTS (SELECT 1 FROM answer_keys WHERE question_id=questions.id)")
    conn.execute("UPDATE question_groups SET keyed_count=(SELECT COUNT(*) FROM questions "
                 "WHERE group_id=question_groups.id AND keyed=1)")
    _recount_exams(conn)


def _upgrade_listening_media(conn, source):
    if config.get_setting(conn, "quick_listening_media_v1"):
        return
    for exam in json.loads(source.read_text(encoding="utf-8")):
        for sec in exam.get("sections", []):
            if sec["type"] != "LISTENING":
                continue
            for group in sec.get("questionGroups", []):
                if _task_type(group) != "choose_response":
                    continue
                for question in group.get("questions", []):
                    data = build_question(question, group, "choose_response")
                    conn.execute("UPDATE questions SET media_json=?, solution_json=? WHERE id=?",
                                 (json.dumps(data["media"]), json.dumps(data["solution"]), question["id"]))
    config.set_setting(conn, "quick_listening_media_v1", True)


def _remove_option_annotations(conn):
    marked = db.rows(conn, "SELECT id,render_json FROM questions WHERE render_json GLOB '*[✓✔✅]*'")
    for row in marked:
        render = json.loads(row["render_json"])
        options = render.get("options", [])
        if options:
            for option in options:
                option["text"] = option_text(option["text"])
            conn.execute("UPDATE questions SET render_json=? WHERE id=?",
                         (json.dumps(render, ensure_ascii=False), row["id"]))


def sync_writing_samples(conn):
    path = config.CONFIG_DIR / "writing_samples.json"
    if not path.is_file():
        return
    for qid, sample in json.loads(path.read_text(encoding="utf-8")).items():
        conn.execute("UPDATE questions SET solution_json=json_set(solution_json, '$.sample_answer', ?) "
                     "WHERE id=? AND task_type IN ('email','academic_discussion') "
                     "AND coalesce(json_extract(solution_json,'$.sample_answer'),'')=''", (sample, qid))


def _upgrade_sentence_templates(conn, source):
    missing = {row["id"] for row in db.rows(conn, """
        SELECT id FROM questions WHERE task_type='build_sentence'
        AND json_type(render_json, '$.sentence_template') IS NULL
    """)}
    if not missing or not source.is_file():
        return
    for exam in json.loads(source.read_text(encoding="utf-8")):
        for section in exam.get("sections", []):
            for group in section.get("questionGroups", []):
                if group.get("clientQuestionType") != "SENTENCE_BUILDING":
                    continue
                for question in group.get("questions", []):
                    if question["id"] not in missing:
                        continue
                    content = question.get("content") or {}
                    prefix, suffix, ordered = _split_sentence_template(content)
                    parts = _sentence_parts(content, prefix, suffix, len(ordered))
                    conn.execute("UPDATE questions SET render_json = "
                                 "json_set(render_json, '$.sentence_template', json(?)) WHERE id=?",
                                 (json.dumps(parts, ensure_ascii=False), question["id"]))


def import_bank(conn, source: Optional[Path] = None, force: bool = False,
                progress=None) -> Dict[str, Any]:
    """把题库 JSON 导入 SQLite。返回统计信息。"""
    using_default = source is None
    source = Path(source) if source else config.bank_source()
    include_xianyu = source.resolve() == config.bank_source().resolve()
    if using_default and not force and not source.is_file():
        with db.transaction(conn):
            preserve_submitted_keys(conn)
            supplemental_bank.sync(conn)
        return {"skipped": True, "questions": db.one_value(conn, "SELECT COUNT(*) FROM questions")}
    existing = db.one_value(conn, "SELECT EXISTS(SELECT 1 FROM exams WHERE source='toeflhub')")
    if existing and not force:
        with db.transaction(conn):
            preserve_submitted_keys(conn)
            _upgrade_listening_media(conn, source)
            _upgrade_sentence_templates(conn, source)
            _remove_option_annotations(conn)
            sync_reference_keys(conn, load_overrides())
            sync_writing_samples(conn)
            if include_xianyu:
                supplemental_bank.sync(conn)
        return {"skipped": True, "questions": db.one_value(conn, "SELECT COUNT(*) FROM questions")}

    with open(source, "r", encoding="utf-8") as fh:
        exams = json.load(fh)

    overrides = load_overrides()
    stats = {"exams": 0, "sections": 0, "groups": 0, "questions": 0,
             "units": 0, "keyed_units": 0, "objective_units": 0,
             "subjective_units": 0, "media_missing": 0, "source": str(source)}

    with db.transaction(conn):
        if force:
            preserve_submitted_keys(conn)
            for table in ("questions", "question_groups", "sections", "exams"):
                conn.execute(f"DELETE FROM {table}")

        for exam in exams:
            _import_exam(conn, exam, overrides, stats)
            stats["exams"] += 1
            if progress and stats["exams"] % 10 == 0:
                progress(stats["exams"], len(exams))

        sync_reference_keys(conn, overrides)
        sync_writing_samples(conn)
        refresh_key_counts(conn)
        config.set_setting(conn, "quick_listening_media_v1", True)
        if include_xianyu:
            supplemental_bank.sync(conn, force=True)
            for label, table in (("exams","exams"),("sections","sections"),("groups","question_groups"),("questions","questions")):
                stats[label] = db.one_value(conn, f"SELECT COUNT(*) FROM {table}")
            for label, column in (("units","unit_count"),("objective_units","objective_units"),("subjective_units","subjective_units")):
                stats[label] = db.one_value(conn, f"SELECT SUM({column}) FROM exams", default=0)
        stats["keyed_units"] = db.one_value(conn, "SELECT SUM(keyed_units) FROM exams", default=0)
    return stats


def _import_exam(conn, exam: Dict[str, Any], overrides: Dict[str, Any], stats: Dict[str, Any]) -> None:
    exam_id = exam["id"]
    section_order: List[str] = []
    exam_units = 0
    exam_questions = 0

    for section in sorted(exam.get("sections") or [], key=lambda s: s.get("order") or 0):
        section_id = section["id"]
        section_type = section["type"]
        section_order.append(section_type)
        conn.execute(
            "INSERT INTO sections(id, exam_id, type, title, duration, order_index, config_json) "
            "VALUES(?,?,?,?,?,?,?)",
            (section_id, exam_id, section_type, section.get("title"), section.get("duration"),
             section.get("order"), json.dumps(section.get("config"), ensure_ascii=False)),
        )
        stats["sections"] += 1

        groups = [g for g in (section.get("questionGroups") or [])
                  if (g.get("questions") or [])]
        module_map = _module_map(groups)
        for group in groups:
            task_type = _task_type(group)
            module_index = module_map.get(group["id"], 1)
            rendered, group_solution = build_group_stimulus(group, task_type)
            intro = rendered["intro"]
            group_units = 0
            keyed_count = 0
            questions = sorted(group.get("questions") or [], key=lambda q: q.get("order") or 0)

            conn.execute(
                "INSERT INTO question_groups(id, exam_id, section_id, section_type, group_type, "
                "client_type, task_type, module_index, order_index, stimulus_json, intro_json, "
                "solution_json, timer_json, question_count, unit_count, keyed_count, meta_json) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (group["id"], exam_id, section_id, section_type, group.get("type"),
                 group.get("clientQuestionType"), task_type, module_index,
                 group.get("order") or 0,
                 json.dumps(rendered["stimulus"], ensure_ascii=False),
                 json.dumps(intro, ensure_ascii=False),
                 json.dumps(group_solution, ensure_ascii=False),
                 json.dumps(group.get("timerConfig") or {}, ensure_ascii=False),
                 0, 0, 0, None),
            )
            stats["groups"] += 1

            for question in questions:
                built = build_question(question, group, task_type)
                qid = question["id"]
                if qid in overrides:
                    built["keyed"] = True
                conn.execute(
                    "INSERT INTO questions(id, group_id, exam_id, section_id, section_type, client_type, "
                    "task_type, question_type, answer_type, module_index, order_index, render_json, "
                    "solution_json, media_json, unit_count, keyed, objective, meta_json) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (qid, group["id"], exam_id, section_id, section_type, group.get("clientQuestionType"),
                     task_type, built["question_type"], built["answer_type"], module_index,
                     question.get("order") or 0,
                     json.dumps(built["render"], ensure_ascii=False),
                     json.dumps(built["solution"], ensure_ascii=False),
                     json.dumps(built["media"], ensure_ascii=False),
                     built["units"], 1 if built["keyed"] else 0, built["objective"],
                     json.dumps(built["meta"], ensure_ascii=False)),
                )
                if built["keyed"] and task_type in ("complete_words", "build_sentence"):
                    key_payload = built["solution"] if task_type == "complete_words" else {
                        "ordered": built["solution"].get("ordered", [])}
                    conn.execute(
                        "INSERT INTO answer_keys(question_id, key_json, source, updated_at) VALUES(?,?,?,?) "
                        "ON CONFLICT(question_id) DO UPDATE SET key_json=excluded.key_json, "
                        "source=excluded.source, updated_at=excluded.updated_at WHERE answer_keys.source='derived'",
                        (qid, json.dumps(key_payload, ensure_ascii=False), "derived", db.now()),
                    )
                group_units += built["units"]
                keyed_count += 1 if built["keyed"] else 0
                exam_units += built["units"]
                exam_questions += 1
                stats["questions"] += 1
                stats["units"] += built["units"]
                if built["objective"]:
                    stats["objective_units"] += built["units"]
                    if built["keyed"]:
                        stats["keyed_units"] += built["units"]
                else:
                    stats["subjective_units"] += built["units"]

            conn.execute("UPDATE question_groups SET question_count=?, unit_count=?, keyed_count=? WHERE id=?",
                         (len(questions), group_units, keyed_count, group["id"]))

    conn.execute(
        "INSERT INTO exams(id, title, description, status, version, created_at, updated_at, "
        "section_order, question_count, unit_count, meta_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        (exam_id, exam.get("title"), exam.get("description"), exam.get("status"), exam.get("version"),
         exam.get("createdAt"), exam.get("updatedAt"), json.dumps(section_order),
         exam_questions, exam_units, json.dumps(exam.get("systemSetup") or {}, ensure_ascii=False)),
    )


def _recount_exams(conn) -> None:
    conn.execute("""
        UPDATE exams SET
          question_count = (SELECT COUNT(*) FROM questions q WHERE q.exam_id = exams.id),
          unit_count = (SELECT COALESCE(SUM(unit_count),0) FROM questions q WHERE q.exam_id = exams.id),
          objective_units = (SELECT COALESCE(SUM(unit_count),0) FROM questions q
                             WHERE q.exam_id = exams.id AND objective = 1),
          keyed_units = (SELECT COALESCE(SUM(unit_count),0) FROM questions q
                         WHERE q.exam_id = exams.id AND objective = 1 AND keyed = 1),
          subjective_units = (SELECT COALESCE(SUM(unit_count),0) FROM questions q
                              WHERE q.exam_id = exams.id AND objective = 0)
    """)


# --------------------------------------------------------------------- 查询

def list_exams(conn, query: str = "", section: str = "", limit: int = 100) -> List[Dict[str, Any]]:
    sql = ["SELECT * FROM exams"]
    params: List[Any] = []
    where = []
    if query:
        where.append("(title LIKE ? OR id LIKE ?)")
        params += [f"%{query}%", f"%{query}%"]
    if section:
        where.append("section_order LIKE ?")
        params.append(f"%{section}%")
    if where:
        sql.append("WHERE " + " AND ".join(where))
    sql.append("ORDER BY title LIMIT ?")
    params.append(limit)
    out = []
    for row in db.rows(conn, " ".join(sql), params):
        out.append(_exam_row_to_dict(row))
    return out


def _source_label(source):
    return "闲鱼真题" if source == "xianyu" else source


def question_origins(conn, qids):
    """Locate items in their complete source module, including all blanks in a cloze."""
    wanted = list(set(qids))
    if not wanted:
        return {}
    rows = conn.execute("""
        WITH wanted(id) AS (SELECT value FROM json_each(?)),
        modules AS (
            SELECT DISTINCT exam_id, section_type, module_index
            FROM questions WHERE id IN wanted
        ), numbered AS (
            SELECT q.id, q.exam_id, q.section_type, q.module_index, q.unit_count,
                   SUM(q.unit_count) OVER (
                       PARTITION BY q.exam_id, q.section_type, q.module_index
                       ORDER BY g.order_index, g.id, q.order_index, q.id
                       ROWS UNBOUNDED PRECEDING
                   ) AS last_number
            FROM modules m JOIN questions q USING (exam_id, section_type, module_index)
            JOIN question_groups g ON g.id = q.group_id
        )
        SELECT n.*, e.title, e.source FROM numbered n JOIN exams e ON e.id = n.exam_id
        WHERE n.id IN wanted
        """, (json.dumps(wanted),))
    return {r["id"]: {
        "exam_id": r["exam_id"], "exam_title": r["title"].strip(), "source_label": _source_label(r["source"]),
        "section": r["section_type"].title(), "module": r["module_index"],
        "first": r["last_number"] - r["unit_count"] + 1, "last": r["last_number"],
    } for r in rows}


def _exam_row_to_dict(row) -> Dict[str, Any]:
    return {
        "id": row["id"], "title": row["title"].strip(), "description": row["description"],
        "source": row["source"], "source_label": _source_label(row["source"]),
        "status": row["status"], "section_order": json.loads(row["section_order"] or "[]"),
        "question_count": row["question_count"], "unit_count": row["unit_count"],
        "objective_units": row["objective_units"], "keyed_units": row["keyed_units"],
        "subjective_units": row["subjective_units"],
        "created_at": row["created_at"], "updated_at": row["updated_at"],
    }


def get_exam(conn, exam_id: str) -> Optional[Dict[str, Any]]:
    row = db.row(conn, "SELECT * FROM exams WHERE id = ?", (exam_id,))
    if not row:
        return None
    exam = _exam_row_to_dict(row)
    exam["sections"] = []
    for srow in db.rows(conn, "SELECT * FROM sections WHERE exam_id = ? ORDER BY order_index", (exam_id,)):
        groups = []
        for grow in db.rows(
                conn,
                "SELECT id, task_type, client_type, module_index, question_count, unit_count, keyed_count "
                "FROM question_groups WHERE section_id = ? ORDER BY module_index, order_index",
                (srow["id"],)):
            groups.append({
                "id": grow["id"], "task_type": grow["task_type"], "client_type": grow["client_type"],
                "module_index": grow["module_index"], "question_count": grow["question_count"],
                "unit_count": grow["unit_count"], "keyed_count": grow["keyed_count"],
            })
        exam["sections"].append({
            "id": srow["id"], "type": srow["type"], "title": srow["title"],
            "duration": srow["duration"], "order": srow["order_index"],
            "config": json.loads(srow["config_json"] or "{}"), "groups": groups,
        })
    return exam


def get_question(conn, question_id: str) -> Optional[Dict[str, Any]]:
    row = db.row(conn, "SELECT * FROM questions WHERE id = ?", (question_id,))
    return _question_row_to_dict(row) if row else None


def _question_row_to_dict(row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "group_id": row["group_id"],
        "exam_id": row["exam_id"],
        "section_type": row["section_type"],
        "client_type": row["client_type"],
        "task_type": row["task_type"],
        "module_index": row["module_index"],
        "order_index": row["order_index"],
        "render": json.loads(row["render_json"] or "{}"),
        "solution": json.loads(row["solution_json"] or "{}"),
        "media": json.loads(row["media_json"] or "{}"),
        "unit_count": row["unit_count"],
        "keyed": bool(row["keyed"]),
        "objective": bool(row["objective"]),
        "meta": json.loads(row["meta_json"] or "{}"),
    }


def get_group(conn, group_id: str) -> Optional[Dict[str, Any]]:
    row = db.row(conn, "SELECT * FROM question_groups WHERE id = ?", (group_id,))
    if not row:
        return None
    return {
        "id": row["id"], "exam_id": row["exam_id"], "section_id": row["section_id"],
        "section_type": row["section_type"], "group_type": row["group_type"],
        "client_type": row["client_type"], "task_type": row["task_type"],
        "module_index": row["module_index"], "order_index": row["order_index"],
        "stimulus": json.loads(row["stimulus_json"] or "{}"),
        "intro": json.loads(row["intro_json"] or "{}"),
        "solution": json.loads(row["solution_json"] or "{}"),
        "timer": json.loads(row["timer_json"] or "{}"),
        "question_count": row["question_count"], "unit_count": row["unit_count"],
        "keyed_count": row["keyed_count"],
    }


def group_questions(conn, group_id: str) -> List[Dict[str, Any]]:
    return [_question_row_to_dict(r) for r in db.rows(
        conn, "SELECT * FROM questions WHERE group_id = ? ORDER BY order_index", (group_id,))]


def validated_key(q, key):
    """Validate imported keys against the slots and choices actually shown."""
    if not q or not q["objective"]:
        raise ValueError("请选择客观题")
    if q["task_type"] == "complete_words":
        blanks = key.get("blanks") if isinstance(key, dict) else None
        lengths = [seg["len"] for seg in q["render"]["segments"] if seg["t"] == "blank"]
        if not isinstance(blanks, list) or len(blanks) != len(lengths):
            raise ValueError("答案空格数与题目不符")
        for i, blank in enumerate(blanks):
            values = blank.get("answers") if isinstance(blank, dict) else None
            if not isinstance(values, list) or not values or not all(
                    isinstance(v, str) and len(v) == lengths[i] and v.isalpha() for v in values):
                raise ValueError("请按每个空位的字母数填写参考答案")
        return {"blanks": [{"i": i, "answers": b["answers"]} for i, b in enumerate(blanks)]}
    if q["task_type"] == "build_sentence":
        words = key.get("ordered") if isinstance(key, dict) else None
        tiles = [tile["t"] for tile in q["render"]["tiles"]]
        if not isinstance(words, list) or len(words) != q["render"]["slot_count"]:
            raise ValueError("词块数量与空位数不符")
        for word in words:
            if word not in tiles:
                raise ValueError("答案包含题面没有的词块")
            tiles.remove(word)
        return {"ordered": words}
    raw = key.get("labels", key.get("label")) if isinstance(key, dict) else key
    labels = [raw] if isinstance(raw, str) else raw
    if not isinstance(labels, list) or not labels or not all(isinstance(v, str) for v in labels):
        raise ValueError("请输入题面上的选项字母")
    labels = [v.strip().upper() for v in labels]
    available = [opt["label"] for opt in q["render"]["options"]]
    if not all(available.count(v) == 1 for v in labels):
        raise ValueError("有选项不存在或题面含重复标签")
    if isinstance(key, dict) and isinstance(key.get("explanation"), str):
        return {"labels": labels, "explanation": key["explanation"]}
    return labels


def get_answer_key(conn, question_id: str) -> Optional[Any]:
    row = db.row(conn, "SELECT key_json FROM answer_keys WHERE question_id = ?", (question_id,))
    if not row:
        return None
    try:
        return json.loads(row["key_json"])
    except (TypeError, ValueError):
        return None


def bank_stats(conn) -> Dict[str, Any]:
    total = db.one_value(conn, "SELECT COUNT(*) FROM questions", default=0)
    out = {
        "exams": db.one_value(conn, "SELECT COUNT(*) FROM exams", default=0),
        "groups": db.one_value(conn, "SELECT COUNT(*) FROM question_groups", default=0),
        "questions": total,
        "units": db.one_value(conn, "SELECT COALESCE(SUM(unit_count),0) FROM questions", default=0),
        "objective_units": db.one_value(conn, "SELECT COALESCE(SUM(unit_count),0) FROM questions WHERE objective=1", default=0),
        "keyed_units": db.one_value(conn, "SELECT COALESCE(SUM(unit_count),0) FROM questions WHERE objective=1 AND keyed=1", default=0),
        "subjective_units": db.one_value(conn, "SELECT COALESCE(SUM(unit_count),0) FROM questions WHERE objective=0", default=0),
        "by_task": [],
    }
    for row in db.rows(conn,
                       "SELECT task_type, COUNT(*) n, COALESCE(SUM(unit_count),0) units, "
                       "SUM(CASE WHEN keyed=1 THEN 1 ELSE 0 END) keyed, "
                       "SUM(CASE WHEN objective=0 THEN 1 ELSE 0 END) subjective "
                       "FROM questions GROUP BY task_type ORDER BY task_type"):
        meta = TASK_TYPE_MAP.get(row["task_type"], {})
        out["by_task"].append({
            "task_type": row["task_type"], "label_en": meta.get("en", row["task_type"]),
            "label_zh": meta.get("zh", ""), "section": meta.get("section", ""),
            "questions": row["n"], "units": row["units"], "keyed": row["keyed"],
            "subjective": row["subjective"],
        })
    return out


def task_counts(conn) -> Dict[str, int]:
    return {row["task_type"]: row["n"] for row in db.rows(
        conn, "SELECT task_type, COUNT(DISTINCT group_id) n FROM questions GROUP BY task_type")}


def _unseen_filter(task_type: str) -> str:
    seen = "SELECT question_id FROM attempt_answers"
    if task_type in ("listen_repeat", "interview"):
        # Oral-only practice can advance without ever posting an answer. Look
        # at the actual step and response clock; submitting also locks unopened
        # steps, so a lock alone is not evidence of practice.
        seen += """
            UNION ALL
            SELECT json_extract(step.value, '$.qids[0]')
            FROM attempts a CROSS JOIN json_each(a.plan_json, '$.steps') step
            WHERE json_extract(step.value, '$.clock_kind') = 'record'
              AND (EXISTS (SELECT 1 FROM attempt_steps clock WHERE clock.attempt_id = a.id
                           AND clock.sid = 'c:' || json_extract(step.value, '$.clock_id')
                           AND clock.started_at IS NOT NULL)
                OR EXISTS (SELECT 1 FROM attempt_steps progress WHERE progress.attempt_id = a.id
                           AND progress.sid = 's:' || json_extract(step.value, '$.sid')
                           AND progress.status = 'done'))
        """
    return f"q.id NOT IN ({seen})"


def select_groups(conn, task_type: str, limit_questions: int, order: Optional[str] = None,
                  exam_id: str = "", module_index: Optional[int] = None,
                  scope: str = "all", bookmarked_only: bool = False) -> List[Dict[str, Any]]:
    """按题型跨卷抽题：以“完整题组”为单位抽取，直到题目数达到目标。

    scope: all | unseen | wrong
    """
    where = ["g.task_type = ?"]
    params: List[Any] = [task_type]
    if exam_id:
        where.append("g.exam_id = ?")
        params.append(exam_id)
    if module_index:
        where.append("g.module_index = ?")
        params.append(module_index)

    if scope == "keyed":
        where.append("q.objective = 1 AND q.keyed = 1")
    elif scope == "unseen":
        where.append(_unseen_filter(task_type))
    elif scope == "wrong":
        where.append("EXISTS (SELECT 1 FROM mistakes m WHERE m.question_id = q.id)")
    if bookmarked_only:
        where.append("EXISTS (SELECT 1 FROM bookmarks b WHERE b.question_id = q.id)")

    sql = (f"SELECT g.id gid, g.exam_id, g.module_index, g.order_index, q.id qid "
           f"FROM question_groups g JOIN questions q ON q.group_id = g.id JOIN exams e ON e.id = g.exam_id "
           f"WHERE {' AND '.join(where)} "
           "ORDER BY CASE WHEN e.source = 'xianyu' THEN 0 ELSE 1 END, "
           "g.exam_id, g.module_index, g.order_index, g.id, q.order_index, q.id")
    group_order: List[str] = []
    questions: Dict[str, List[str]] = {}
    info: Dict[str, Dict[str, Any]] = {}
    for row in db.rows(conn, sql, params):
        gid = row["gid"]
        if gid not in questions:
            questions[gid] = []
            group_order.append(gid)
            info[gid] = {"exam_id": row["exam_id"], "module_index": row["module_index"],
                         "order_index": row["order_index"]}
        questions[gid].append(row["qid"])

    if order == "random":
        rnd = random.Random()  # 每次抽题不同
        rnd.shuffle(group_order)

    picked: List[Dict[str, Any]] = []
    total = 0
    for gid in group_order:
        if total >= limit_questions:
            break
        picked.append({"group_id": gid, "question_ids": questions[gid], **info[gid]})
        total += len(questions[gid])
    return picked


def available_count(conn, task_type: str, exam_id: str = "", module_index: Optional[int] = None,
                    scope: str = "all") -> int:
    params: List[Any] = [task_type]
    sql = "SELECT COUNT(*) FROM questions q WHERE task_type = ?"
    if exam_id:
        sql += " AND exam_id = ?"
        params.append(exam_id)
    if module_index:
        sql += " AND module_index = ?"
        params.append(module_index)
    if scope == "keyed":
        sql += " AND objective=1 AND keyed=1"
    elif scope == "unseen":
        sql += " AND " + _unseen_filter(task_type)
    elif scope == "wrong":
        sql += " AND id IN (SELECT question_id FROM mistakes)"
    return int(db.one_value(conn, sql, params, default=0))


def task_type_label(task_type: str) -> Dict[str, str]:
    meta = TASK_TYPE_MAP.get(task_type, {})
    return {"task_type": task_type, "label_en": meta.get("en", task_type),
            "label_zh": meta.get("zh", ""), "section": meta.get("section", "")}
