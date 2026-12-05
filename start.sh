#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ! -x .venv/bin/python ]]; then
  "${PYTHON_BIN:-python3}" -m venv .venv
fi
if ! .venv/bin/python -c 'from importlib.metadata import version; import flask; assert version("flask").split(".")[0] == "3"' 2>/dev/null; then
  .venv/bin/python -m pip install -r requirements.txt
fi
exec .venv/bin/python run.py --host "${TOEFL_HOST:-127.0.0.1}" --port "${TOEFL_PORT:-8080}"
