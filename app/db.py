"""SQLite 访问层：连接管理、schema、事务与通用查询辅助。"""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from typing import Any, Iterable, List, Optional

from . import config

SCHEMA = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS exams (
    id              TEXT PRIMARY KEY,
    title           TEXT NOT NULL,
    description     TEXT,
    source          TEXT NOT NULL DEFAULT 'toeflhub',
    status          TEXT,
    version         INTEGER,
    created_at      TEXT,
    updated_at      TEXT,
    section_order   TEXT,
    question_count  INTEGER NOT NULL DEFAULT 0,
    unit_count      INTEGER NOT NULL DEFAULT 0,
    objective_units INTEGER NOT NULL DEFAULT 0,
    keyed_units     INTEGER NOT NULL DEFAULT 0,
    subjective_units INTEGER NOT NULL DEFAULT 0,
    meta_json       TEXT
);

CREATE TABLE IF NOT EXISTS sections (
    id          TEXT PRIMARY KEY,
    exam_id     TEXT NOT NULL,
    type        TEXT NOT NULL,
    title       TEXT,
    duration    INTEGER,
    order_index INTEGER,
    config_json TEXT
);

CREATE TABLE IF NOT EXISTS question_groups (
    id             TEXT PRIMARY KEY,
    exam_id        TEXT NOT NULL,
    section_id     TEXT,
    section_type   TEXT NOT NULL,
    group_type     TEXT,
    client_type    TEXT NOT NULL,
    task_type      TEXT NOT NULL,
    module_index   INTEGER NOT NULL DEFAULT 1,
    order_index    INTEGER NOT NULL DEFAULT 0,
    stimulus_json  TEXT,
    intro_json     TEXT,
    solution_json  TEXT,
    timer_json     TEXT,
    question_count INTEGER NOT NULL DEFAULT 0,
    unit_count     INTEGER NOT NULL DEFAULT 0,
    keyed_count    INTEGER NOT NULL DEFAULT 0,
    meta_json      TEXT
);

CREATE TABLE IF NOT EXISTS questions (
    id            TEXT PRIMARY KEY,
    group_id      TEXT NOT NULL,
    exam_id       TEXT NOT NULL,
    section_id    TEXT,
    section_type  TEXT NOT NULL,
    client_type   TEXT NOT NULL,
    task_type     TEXT NOT NULL,
    question_type TEXT,
    answer_type   TEXT,
    module_index  INTEGER NOT NULL DEFAULT 1,
    order_index   INTEGER NOT NULL DEFAULT 0,
    render_json   TEXT NOT NULL,
    solution_json TEXT,
    media_json    TEXT,
    unit_count    INTEGER NOT NULL DEFAULT 1,
    keyed         INTEGER NOT NULL DEFAULT 0,
    objective     INTEGER NOT NULL DEFAULT 1,
    meta_json     TEXT
);

CREATE TABLE IF NOT EXISTS answer_keys (
    question_id TEXT PRIMARY KEY,
    key_json    TEXT NOT NULL,
    source      TEXT,
    updated_at  REAL
);

CREATE TABLE IF NOT EXISTS attempts (
    id              TEXT PRIMARY KEY,
    mode            TEXT NOT NULL,
    exam_id         TEXT,
    title           TEXT,
    section_type    TEXT,
    plan_json       TEXT NOT NULL,
    rules_json      TEXT NOT NULL,
    timing_json     TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'active',
    current_json    TEXT,
    started_at      REAL NOT NULL,
    updated_at      REAL NOT NULL,
    submitted_at    REAL,
    total_units     INTEGER NOT NULL DEFAULT 0,
    objective_units INTEGER NOT NULL DEFAULT 0,
    keyed_units     INTEGER NOT NULL DEFAULT 0,
    correct_units   REAL NOT NULL DEFAULT 0,
    elapsed_ms      INTEGER NOT NULL DEFAULT 0,
    meta_json       TEXT
);

CREATE TABLE IF NOT EXISTS attempt_steps (
    attempt_id  TEXT NOT NULL,
    sid         TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',
    started_at  REAL,
    deadline_at REAL,
    paused_at   REAL,
    paused_ms   INTEGER NOT NULL DEFAULT 0,
    ended_at    REAL,
    elapsed_ms  INTEGER NOT NULL DEFAULT 0,
    media_played INTEGER NOT NULL DEFAULT 0,
    extra_json  TEXT,
    PRIMARY KEY (attempt_id, sid)
);

CREATE TABLE IF NOT EXISTS attempt_answers (
    attempt_id   TEXT NOT NULL,
    question_id  TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    seq          INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'answered',
    graded       INTEGER NOT NULL DEFAULT 0,
    is_correct   INTEGER,
    units_total  INTEGER NOT NULL DEFAULT 1,
    units_correct REAL NOT NULL DEFAULT 0,
    detail_json  TEXT,
    time_spent_ms INTEGER NOT NULL DEFAULT 0,
    answered_at  REAL NOT NULL,
    updated_at   REAL NOT NULL,
    PRIMARY KEY (attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS recordings (
    attempt_id TEXT NOT NULL REFERENCES attempts(id) ON DELETE CASCADE,
    question_id TEXT NOT NULL,
    mime TEXT NOT NULL,
    audio BLOB NOT NULL,
    PRIMARY KEY (attempt_id, question_id)
);

CREATE TABLE IF NOT EXISTS attempt_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    attempt_id  TEXT NOT NULL,
    idem_key    TEXT NOT NULL,
    type        TEXT NOT NULL,
    payload_json TEXT,
    result_json TEXT,
    ts          REAL NOT NULL,
    UNIQUE (attempt_id, idem_key)
);

CREATE TABLE IF NOT EXISTS bookmarks (
    question_id TEXT PRIMARY KEY,
    note        TEXT,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS mistakes (
    question_id       TEXT PRIMARY KEY,
    wrong_count       INTEGER NOT NULL DEFAULT 0,
    right_count       INTEGER NOT NULL DEFAULT 0,
    last_practiced_at REAL,
    last_answer_json  TEXT,
    last_correct_json TEXT,
    created_at        REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE INDEX IF NOT EXISTS idx_groups_exam    ON question_groups(exam_id, section_type, module_index, order_index);
CREATE INDEX IF NOT EXISTS idx_groups_task    ON question_groups(task_type, exam_id);
CREATE INDEX IF NOT EXISTS idx_questions_group ON questions(group_id, order_index);
CREATE INDEX IF NOT EXISTS idx_questions_task ON questions(task_type, keyed, exam_id);
CREATE INDEX IF NOT EXISTS idx_questions_exam ON questions(exam_id, section_type, module_index, order_index);
CREATE INDEX IF NOT EXISTS idx_answers_q      ON attempt_answers(question_id);
CREATE INDEX IF NOT EXISTS idx_answers_attempt ON attempt_answers(attempt_id);
CREATE INDEX IF NOT EXISTS idx_attempts_status ON attempts(status, started_at DESC);
"""


def connect(path: Optional[str] = None) -> sqlite3.Connection:
    db_path = path or str(config.database_path())
    conn = sqlite3.connect(db_path, timeout=30, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    with transaction(conn):
        if "source" not in {row[1] for row in conn.execute("PRAGMA table_info(exams)")}:
            conn.execute("ALTER TABLE exams ADD COLUMN source TEXT NOT NULL DEFAULT 'toeflhub'")


@contextmanager
def transaction(conn: sqlite3.Connection):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except Exception:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def rows(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> List[sqlite3.Row]:
    return list(conn.execute(sql, tuple(params)).fetchall())


def row(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = ()) -> Optional[sqlite3.Row]:
    return conn.execute(sql, tuple(params)).fetchone()


def one_value(conn: sqlite3.Connection, sql: str, params: Iterable[Any] = (), default: Any = None) -> Any:
    r = conn.execute(sql, tuple(params)).fetchone()
    if r is None:
        return default
    return r[0] if r[0] is not None else default


def now() -> float:
    return time.time()


def ensure_dirs() -> None:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    config.database_path().parent.mkdir(parents=True, exist_ok=True)