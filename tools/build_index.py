#!/usr/bin/env python3
"""构建 / 重建题库索引（把 JSON 归一化写入 SQLite）。

用法：
    .venv/bin/python tools/build_index.py            # 首次构建（已有则跳过）
    .venv/bin/python tools/build_index.py --force    # 强制重建
    .venv/bin/python tools/build_index.py --stats    # 只看统计
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import config, db  # noqa: E402
from app.services import question_bank, statistics  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="构建托福本地题库索引")
    parser.add_argument("--force", action="store_true", help="强制重建")
    parser.add_argument("--stats", action="store_true", help="只输出统计")
    parser.add_argument("--source", default=None, help="指定题库 JSON 路径")
    args = parser.parse_args()

    db.ensure_dirs()
    conn = db.connect()
    db.init_db(conn)
    if not args.stats:
        stats = question_bank.import_bank(conn, source=Path(args.source) if args.source else None,
                                          force=args.force)
        print(json.dumps(stats, ensure_ascii=False, indent=2))
    print(json.dumps(question_bank.bank_stats(conn), ensure_ascii=False, indent=2))
    print(json.dumps(statistics.answer_key_coverage(conn), ensure_ascii=False, indent=2))
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())