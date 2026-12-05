#!/usr/bin/env python3
"""开发/生产启动入口：python run.py --port 8080"""
from __future__ import annotations

import argparse
import logging

from app import create_app
from app import config


def main() -> None:
    parser = argparse.ArgumentParser(description="TOEFL iBT 本地模考系统")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-bank-init", action="store_true", help="跳过题库导入（索引已存在时）")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = config.app_config()
    host = args.host or cfg.get("host", "127.0.0.1")
    port = args.port or int(cfg.get("port", 8080))

    app = create_app(init_bank=not args.no_bank_init)
    print(f"TOEFL 本地模考系统: http://{host}:{port}", flush=True)
    app.run(host=host, port=port, debug=False, threaded=True, use_reloader=False)


if __name__ == "__main__":
    main()